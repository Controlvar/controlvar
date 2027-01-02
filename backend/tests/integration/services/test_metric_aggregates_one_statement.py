"""An aggregation writes its period in one statement (#2796).

What it stores is compared here with the aggregates of the raw rows computed
in Python, for all six periods and with NULL flag, rule and segment keys. Each
test empties both tables in a transaction that is rolled back.
"""

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from itertools import product

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlalchemy.orm import sessionmaker

from backend.app.api import deps
from backend.app.core import metrics_scheduler as scheduler_module
from backend.app.main import app
from backend.app.models.feature_flag import FeatureFlag
from backend.app.models.metrics.metric import (
    AggregatedMetric,
    AggregationPeriod,
    RawMetric,
)
from backend.app.models.segment import Segment
from backend.app.services.metrics_service import (
    TOTAL_PERIOD_START,
    MetricsService,
    _bucket_start,
)

pytestmark = pytest.mark.integration

NOW = datetime(2026, 10, 14, 12, 30)
KEYS = ("metric_type", "feature_flag_id", "targeting_rule_id", "segment_id")
VALUES = ("count", "sum_value", "min_value", "max_value", "distinct_users")


@pytest.fixture
def factory(db_session):
    connection = db_session.get_bind().connect()
    outer = connection.begin()
    made = sessionmaker(
        bind=connection, autoflush=False, join_transaction_mode="create_savepoint"
    )
    with made() as db:
        db.query(AggregatedMetric).delete()
        db.query(RawMetric).delete()
        db.commit()
    yield made
    outer.rollback()
    connection.close()


@pytest.fixture
def groups(factory) -> list[dict]:
    """Every mix of two metrics, two flags or none, a rule, an empty one or
    none and a segment or none: 36 groups."""
    with factory() as db:
        rows = [FeatureFlag(key=f"c2796-{n}", name="c2796") for n in "ab"]
        rows.append(Segment(name="c2796", rules={}))
        db.add_all(rows)
        db.commit()
        a, b, segment = [row.id for row in rows]
    metrics, rules = ("flag_evaluation", "latency"), ("rule", "", None)
    mixes = product(metrics, (a, b, None), rules, (segment, None))
    return [dict(zip(KEYS, mix, strict=True)) for mix in mixes]


def _raw(factory, groups, value, minutes_ago=5) -> None:
    """One raw row a group, each with a value and a count of its own."""
    when = NOW - timedelta(minutes=minutes_ago)
    with factory() as db:
        for n, group in enumerate(groups):
            row = {"value": value + n, "count": n + 1, "user_id": f"{value}-{n % 5}"}
            db.add(RawMetric(**group, **row, timestamp=when))
        db.commit()


def _expected(factory) -> dict:
    """(period, start, *KEYS) -> VALUES, from the raw rows, in Python."""
    grouped = defaultdict(list)
    with factory() as db:
        for raw in db.query(RawMetric):
            key = tuple(getattr(raw, name) for name in KEYS)
            for period in AggregationPeriod:
                start = TOTAL_PERIOD_START
                if period != AggregationPeriod.TOTAL:
                    start = _bucket_start(period, raw.timestamp)
                row = (raw.count, raw.value, raw.user_id)
                grouped[(period.value, start, *key)].append(row)
    return {
        key: (
            sum(count for count, _, _ in rows),
            sum(count * value for count, value, _ in rows),
            min(value for _, value, _ in rows),
            max(value for _, value, _ in rows),
            len({user for _, _, user in rows}),
        )
        for key, rows in grouped.items()
    }


def _stored(factory) -> tuple[dict, dict]:
    """The rows as ``_expected`` gives them, and the id and times of each."""
    values, ids = {}, {}
    with factory() as db:
        for row in db.query(AggregatedMetric):
            key = (row.period, row.period_start, *(getattr(row, k) for k in KEYS))
            assert key not in ids, "a group is stored twice"
            values[key] = tuple(getattr(row, name) for name in VALUES)
            ids[key] = (row.id, row.created_at, row.updated_at)
    return values, ids


@pytest.fixture
def tick(factory, monkeypatch):
    class _Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.replace(tzinfo=timezone.utc)

    monkeypatch.setattr(scheduler_module, "datetime", _Frozen)
    monkeypatch.setattr(scheduler_module, "SessionLocal", factory)
    monkeypatch.setattr(
        "backend.app.services.analysis_snapshot_service.purge_expired_history",
        lambda: None,
    )
    return scheduler_module.MetricsScheduler._aggregate_sync


def test_an_aggregation_of_known_rows(factory, groups):
    """The third stored row has no raw row left (its users erased): it stays."""
    hour = NOW.replace(minute=0)
    with factory() as db:
        db.add(AggregatedMetric(**groups[2], period="hour", period_start=hour, count=7))
        db.commit()
    _raw(factory, groups[:2], value=40)
    _raw(factory, groups[:1], value=50)
    window = (NOW - timedelta(hours=1), NOW, groups[0]["feature_flag_id"])
    with factory() as db:
        assert (
            MetricsService.aggregate_metrics(db, AggregationPeriod.HOUR, *window) == 2
        )
    rows = [(2, 90, 40, 50, 2), (2, 82, 41, 41, 1), (7, None, None, None, None)]
    keys = [("hour", hour, *group.values()) for group in groups[:3]]
    assert _stored(factory)[0] == dict(zip(keys, rows, strict=True))


def test_two_ticks_store_every_group_once_in_all_six_periods(factory, groups, tick):
    _raw(factory, groups[1:], value=10)
    assert tick() == {"items_processed": 35 * 6, "items_failed": 0}
    values, ids = _stored(factory)
    assert values == _expected(factory)

    # Two stored groups change, and one group is new.
    _raw(factory, groups[:3], value=3)
    assert tick() == {"items_processed": 6, "items_failed": 0}
    values, later_ids = _stored(factory)
    assert values == _expected(factory)
    changed = [tuple(group.values()) for group in groups[1:3]]
    for key, (row_id, created, updated) in ids.items():
        assert later_ids[key][:2] == (row_id, created), "a stored row was replaced"
        assert (later_ids[key][2] > updated) == (key[2:] in changed)


@pytest.mark.parametrize("period", ["hour", "total"])
@pytest.mark.parametrize("scope", [(), KEYS[:1], KEYS[1:2], KEYS[:2]])
@pytest.mark.parametrize("start", [None, NOW - timedelta(minutes=10)])
def test_the_endpoint_rewrites_the_rows_of_its_scope_only(
    factory, groups, tick, admin_user, scope, period, start
):
    _raw(factory, groups, value=10)
    _raw(factory, groups, value=20, minutes_ago=180)
    tick()
    before, ids = _stored(factory)
    _raw(factory, groups, value=3)
    _raw(factory, groups, value=3, minutes_ago=180)
    wanted = {name: groups[0][name] for name in scope}
    in_scope = {
        key
        for key in before
        if key[0] == period
        and wanted.items() <= dict(zip(KEYS, key[2:], strict=True)).items()
        and (period == "total" or start is None or key[1] == NOW.replace(minute=0))
    }
    read = []

    def loaded(row, _context):
        read.append(row.id)

    params = {"period": period, "end_time": NOW.isoformat(), **wanted}
    if start:
        params["start_time"] = start.isoformat()
    with factory() as db, TestClient(app) as client:
        app.dependency_overrides[deps.get_db] = lambda: db
        app.dependency_overrides[deps.get_current_superuser] = lambda: admin_user
        event.listen(AggregatedMetric, "load", loaded)
        try:
            response = client.post("/api/v1/metrics/aggregate", params=params)
        finally:
            event.remove(AggregatedMetric, "load", loaded)
            app.dependency_overrides.clear()

    assert response.status_code == 200, response.text
    assert response.json()["aggregated_records"] == 0
    assert read == [], "a stored row was fetched"
    rebuilt = _expected(factory)
    after = {key: rebuilt[key] if key in in_scope else before[key] for key in before}
    stored, later_ids = _stored(factory)
    assert stored == after
    assert {key for key in ids if later_ids[key] != ids[key]} == in_scope


def _run(db, period, **scope) -> tuple[int, list]:
    """The return value of an aggregation, and the statements it sent."""
    sent = []

    def record(_conn, _cursor, statement, parameters, *_):
        sent.append((statement, parameters))

    event.listen(db.get_bind(), "before_cursor_execute", record)
    try:
        return MetricsService.aggregate_metrics(db, period, **scope), sent
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", record)


@pytest.mark.regression
def test_more_groups_add_no_statement(factory):
    def statements(groups: int) -> list[int]:
        """Of a run that stores the groups, and of one that finds them stored."""
        rules = [{"targeting_rule_id": str(n)} for n in range(groups)]
        _raw(factory, [{"metric_type": "latency", **rule} for rule in rules], 10)
        with factory() as db:
            runs = [_run(db, AggregationPeriod.HOUR) for _ in range(2)]
            assert [made for made, _ in runs] == [groups, 0]
            db.query(AggregatedMetric).delete()
            db.query(RawMetric).delete()
            db.commit()
        return [len(sent) for _, sent in runs]

    assert statements(100) == statements(1000)


@pytest.mark.parametrize("period", ["hour", "total"])
def test_the_statement_reads_the_stored_rows_of_its_scope_once(
    factory, groups, tick, period
):
    """From PostgreSQL's plan: the results are the same when it reads more."""
    _raw(factory, groups, value=10)
    _raw(factory, groups, value=10, minutes_ago=180)
    tick()
    scope = {name: groups[0][name] for name in KEYS[:2]}
    window = {"start_time": NOW - timedelta(minutes=10), "end_time": NOW}
    with factory() as db:
        _, sent = _run(db, AggregationPeriod(period), **window, **scope)
        assert not [x for x, _ in sent if x.startswith("SELECT")], "rows fetched"
        ((statement, parameters),) = [x for x in sent if "INSERT INTO" in x[0]]
        # Out of reach: a later hour, and a total under another zone's key
        for other, start in (("hour", NOW.replace(hour=15, minute=0)), ("total", NOW)):
            db.add(AggregatedMetric(**groups[0], period=other, period_start=start))
        db.commit()
        # With a hash join ruled out, a join that may read a row twice does
        db.execute(text("SET LOCAL enable_hashjoin = off"))
        explain = "EXPLAIN (ANALYZE, FORMAT JSON) " + statement
        plan = db.connection().exec_driver_sql(explain, parameters).scalar()
        db.rollback()

    def under(node):
        return [node, *(x for child in node.get("Plans", ()) for x in under(child))]

    def tables(node):
        return {x.get("Relation Name") for x in under(node)} - {None}

    (join,) = [x for x in under(plan[0]["Plan"]) if "Join Type" in x]
    (side,) = [x for x in join["Plans"] if tables(x) == {"aggregated_metrics"}]
    nodes = [x for x in under(side) if x["Node Type"] != "Bitmap Index Scan"]
    in_scope = [group for group in groups if scope.items() <= group.items()]
    reads = {(x["Actual Rows"], x["Actual Loops"]) for x in nodes}
    assert reads == {(len(in_scope), 1)}

    # Two runs at once overwrite the rows they share in one order
    (write,) = [x for x in under(plan[0]["Plan"]) if x["Node Type"] == "ModifyTable"]
    orders = [x["Sort Key"] for x in under(write) if x["Node Type"] == "Sort"]
    order = [key.split(".")[-1] for keys in orders for key in keys]
    assert order == ["stored_id"], "the rows are written in any order"


def test_a_change_of_the_users_or_from_null_alone_is_stored(factory):
    with factory() as db:
        for _ in range(2):
            row = {"metric_type": "latency", "user_id": "a", "count": 1}
            db.add(RawMetric(**row, timestamp=NOW))
        db.commit()
        stored = []
        for change in ({}, {"user_id": "b"}, {"value": 5}):
            one = db.query(RawMetric).filter_by(user_id="a").first()
            for name, value in change.items():
                setattr(one, name, value)
            db.commit()
            MetricsService.aggregate_metrics(db, AggregationPeriod.HOUR)
            stored += _stored(factory)[0].values()
    nothing = (None, None, None)
    assert stored == [(2, *nothing, 1), (2, *nothing, 2), (2, 5, 5, 5, 2)]


def test_a_group_stored_twice_has_both_rows_overwritten(factory):
    """The unique index accepts it when the flag, rule or segment is NULL."""
    hour = NOW.replace(minute=0)
    twin = {"metric_type": "latency", "period": "hour", "period_start": hour}
    with factory() as db:
        db.add_all([AggregatedMetric(**twin, count=77) for _ in range(2)])
        db.commit()
    _raw(factory, [{"metric_type": "latency"}], value=10)
    with factory() as db:
        assert MetricsService.aggregate_metrics(db, AggregationPeriod.HOUR) == 0
        counts = [row.count for row in db.query(AggregatedMetric)]
    assert counts == [1, 1]
