"""An aggregation reads the stored rows of its period in one query (#2796).

``MetricsService.aggregate_metrics`` used to look each result group up with a
query of its own. It now reads the rows stored for its period, window and scope
at once and matches them in memory. What is stored is compared here with the
aggregates of the raw rows computed in Python, for all six periods and with
NULL flag, rule and segment keys.

Each test empties both tables inside a transaction that is rolled back, so it
sees no other test's rows and leaves none.
"""

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from itertools import product

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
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
    """Every mix of two metrics, two flags or none, a rule or none and a
    segment or none: 24 groups."""
    with factory() as db:
        rows = [FeatureFlag(key=f"c2796-{n}", name="c2796") for n in "ab"]
        rows.append(Segment(name="c2796", rules={}))
        db.add_all(rows)
        db.commit()
        a, b, segment = [row.id for row in rows]
    mixes = product(
        ("flag_evaluation", "latency"), (a, b, None), ("rule", None), (segment, None)
    )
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
    """The stored rows as ``_expected`` gives them, and the id of each."""
    values, ids = {}, {}
    with factory() as db:
        for row in db.query(AggregatedMetric):
            key = (row.period, row.period_start, *(getattr(row, k) for k in KEYS))
            assert key not in ids, "a group is stored twice"
            values[key] = tuple(getattr(row, name) for name in VALUES)
            ids[key] = row.id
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


def test_two_ticks_store_every_group_once_in_all_six_periods(factory, groups, tick):
    _raw(factory, groups[1:], value=10)
    assert tick() == {"items_processed": 23 * 6, "items_failed": 0}
    values, ids = _stored(factory)
    assert values == _expected(factory)

    # Every stored group changes, and one group is new.
    _raw(factory, groups, value=3)
    assert tick() == {"items_processed": 6, "items_failed": 0}
    values, later_ids = _stored(factory)
    assert values == _expected(factory)
    assert ids.items() <= later_ids.items(), "a stored row was replaced"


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
    assert sorted(read) == sorted(ids[key] for key in in_scope)
    rebuilt = _expected(factory)
    after = {key: rebuilt[key] if key in in_scope else before[key] for key in before}
    assert _stored(factory) == (after, ids)


@pytest.mark.regression
def test_more_groups_add_no_statement(factory):
    def statements(groups: int) -> list[int]:
        """Of a run that stores the groups, and of one that finds them stored."""
        rules = [str(n) for n in range(groups)]
        _raw(
            factory,
            [{"metric_type": "latency", "targeting_rule_id": rule} for rule in rules],
            value=10,
        )
        counts = []
        with factory() as db:
            for created in (groups, 0):
                seen = []

                def count(*args, seen=seen):
                    seen.append(args[2])

                event.listen(db.get_bind(), "before_cursor_execute", count)
                made = MetricsService.aggregate_metrics(db, AggregationPeriod.HOUR)
                event.remove(db.get_bind(), "before_cursor_execute", count)
                assert made == created
                counts.append(len(seen))
            db.query(AggregatedMetric).delete()
            db.query(RawMetric).delete()
            db.commit()
        return counts

    assert statements(100) == statements(1000)


def test_a_group_stored_twice_has_one_row_overwritten(factory):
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
    assert sorted(counts) == [1, 77]
