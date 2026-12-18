"""The all-time (``total``) metric aggregate has one key in every time zone (#2533).

``MetricsService.aggregate_metrics`` keys the one ``total`` bucket of each
metric, flag, rule and segment with ``period_start``. It used to write
``to_timestamp(0)``, a ``timestamptz``, into that ``timestamp without time
zone`` column, so the stored key was the epoch as the database session's
wall-clock time: ``1970-01-01 00:00`` under UTC, ``1969-12-31 16:00`` under
``America/Los_Angeles``, ``1970-01-01 05:30`` under ``Asia/Kolkata``. A
database whose sessions changed zone kept one ``total`` row per zone, each
with the counts of its last run, and ``GET /api/v1/metrics/aggregated``
returned all of them (newest key first, so Kolkata's stale row came first).

The key is now ``TOTAL_PERIOD_START``, ``1970-01-01 00:00`` (naive) in every
zone, and a ``total`` run deletes, in the same transaction, the ``total`` rows
of its scope stored under any other key, logging one INFO line with the
count. The tests:

* B1-B4: one row keyed ``1970-01-01 00:00`` in every zone; runs in three zones
  rewrite that one row; the key is a naive constant; the reader returns one
  row.
* C1-C4: the clean-up keeps the ``1970-01-01 00:00`` row and deletes the
  others under every zone (a predicate written with ``to_timestamp(0)`` or an
  aware key would keep the session zone's row instead); it commits with the
  rebuilt rows or not at all; it touches ``total`` rows only; it logs once
  with the count and then nothing; a run filtered by flag or metric deletes
  only its scope.

Every session the code under test opens runs in the zone under test: a
listener sets it at the start of every transaction (the scheduler commits
after each period), and each ``aggregate_metrics`` call records the zone it
ran in, which every test that aggregates asserts exactly. Rows are counted; no
test relies on the unique index, which accepts a second row with the same key
when the flag, rule or segment is NULL.
"""

import logging
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlalchemy.orm import sessionmaker

from backend.app.api import deps
from backend.app.core import metrics_scheduler as scheduler_module
from backend.app.core.config import settings
from backend.app.core.security import create_local_access_token
from backend.app.main import app
from backend.app.models.metrics.metric import (
    AggregatedMetric,
    AggregationPeriod,
    MetricType,
    RawMetric,
)
from backend.app.services import metrics_service
from backend.app.services.metrics_service import TOTAL_PERIOD_START, MetricsService

pytestmark = [pytest.mark.integration, pytest.mark.regression]

ZONES = ("UTC", "America/Los_Angeles", "Asia/Kolkata")
SERVICE_LOGGER = "backend.app.services.metrics_service"
AGGREGATE_URL = "/api/v1/metrics/aggregate"
AGGREGATED_URL = "/api/v1/metrics/aggregated"

#: The key a run in each zone wrote before #2533: the epoch as that zone's
#: wall-clock time.
OLD_KEYS = {
    "UTC": datetime(1970, 1, 1),
    "America/Los_Angeles": datetime(1969, 12, 31, 16, 0),
    "Asia/Kolkata": datetime(1970, 1, 1, 5, 30),
}
LA_KEY = OLD_KEYS["America/Los_Angeles"]
KOLKATA_KEY = OLD_KEYS["Asia/Kolkata"]

#: Three evaluations in October 2026, one of them after 16:00 UTC.
TIMES = (
    datetime(2026, 10, 14, 0, 0),
    datetime(2026, 10, 14, 17, 30),
    datetime(2026, 10, 15, 3, 0),
)

#: The scheduler's clock: far from every row these tests write, so no
#: windowed period of a tick reaches them. MONTH and TOTAL read every row.
NOW = datetime(2091, 6, 1, 12, 0, tzinfo=timezone.utc)

#: The periods of one scheduler tick, one ``aggregate_metrics`` call each.
TICK_CALLS = 6

#: The INFO line of a run that deleted rows, with the count in place of %d.
DELETED_LINE = (
    "metrics aggregation: deleted {} total aggregate row(s) stored under "
    "another time zone's key; the total row is now keyed 1970-01-01 00:00:00 "
    "in every time zone"
)
DELETED_MARK = "total aggregate row(s) stored under another time zone's key"


@pytest.fixture(autouse=True)
def _local_auth(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_PROVIDER", "local")
    monkeypatch.setattr(settings, "DEV_AUTH_BYPASS", False)
    monkeypatch.setattr(settings, "ENVIRONMENT", "test")


@pytest.fixture
def zone_box() -> dict:
    """The zone every session of ``factory`` runs in; a test changes it."""
    return {"zone": "UTC"}


@pytest.fixture
def factory(db_session, zone_box):
    """Sessions of the test database whose every transaction runs in
    ``zone_box["zone"]``: a transaction-local setting, made again at the start
    of each transaction, so neither a commit nor a new pooled connection can
    drop it."""
    made = sessionmaker(bind=db_session.get_bind(), autoflush=False)

    @event.listens_for(made, "after_begin")
    def _in_zone(session, transaction, connection) -> None:
        connection.execute(
            text("SELECT set_config('TimeZone', :zone, true)"),
            {"zone": zone_box["zone"]},
        )

    return made


@pytest.fixture
def service_zones(monkeypatch) -> list[str]:
    """The zone of the session each ``aggregate_metrics`` call ran in."""
    seen: list[str] = []
    original = MetricsService.aggregate_metrics

    def _recording(*args, **kwargs):
        zone = kwargs["db"].execute(text("SELECT current_setting('TimeZone')"))
        seen.append(zone.scalar())
        return original(*args, **kwargs)

    monkeypatch.setattr(MetricsService, "aggregate_metrics", staticmethod(_recording))
    return seen


@pytest.fixture
def tick(factory, zone_box, monkeypatch):
    """``tick(zone)`` runs the scheduler's tick with its clock frozen at
    ``NOW``, on ``factory``'s sessions in ``zone``, and returns its result."""

    class _FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)

    monkeypatch.setattr(scheduler_module, "datetime", _FrozenDatetime)
    monkeypatch.setattr(scheduler_module, "SessionLocal", factory)
    monkeypatch.setattr(
        "backend.app.services.analysis_snapshot_service.purge_expired_history",
        lambda *a, **k: {},
    )

    def _tick(zone: str) -> dict:
        zone_box["zone"] = zone
        result = scheduler_module.MetricsScheduler._aggregate_sync()
        assert result["items_failed"] == 0, result
        return result

    return _tick


@pytest.fixture
def client(factory, service_zones):
    def override_get_db():
        session = factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[deps.get_db] = override_get_db
    try:
        with TestClient(app, raise_server_exceptions=False) as c:
            yield c
    finally:
        app.dependency_overrides.pop(deps.get_db, None)


@pytest.fixture
def tag(db_session):
    """A targeting_rule_id unique to the test: every row it writes carries it."""
    value = f"m2533-{uuid.uuid4().hex[:12]}"
    yield value
    db_session.rollback()
    for model in (AggregatedMetric, RawMetric):
        db_session.query(model).filter(model.targeting_rule_id == value).delete(
            synchronize_session=False
        )
    db_session.commit()


def _headers(user) -> dict:
    return {"Authorization": f"Bearer {create_local_access_token(user)}"}


def _raw(db_session, tag, times, flag=None, metric=MetricType.FLAG_EVALUATION):
    for n, when in enumerate(times):
        db_session.add(
            RawMetric(
                metric_type=metric.value,
                timestamp=when,
                feature_flag_id=flag.id if flag is not None else None,
                targeting_rule_id=tag,
                user_id=f"{tag}-{metric.value}-{n}",
                value=1.0 if metric == MetricType.LATENCY else None,
                count=1,
            )
        )
    db_session.commit()


def _stored(
    db_session,
    tag,
    key,
    period=AggregationPeriod.TOTAL,
    flag=None,
    metric=MetricType.FLAG_EVALUATION,
    count=1,
) -> uuid.UUID:
    """A stored aggregate row, as a run before #2533 left one; returns its id."""
    row = AggregatedMetric(
        metric_type=metric.value,
        period=period.value,
        period_start=key,
        feature_flag_id=flag.id if flag is not None else None,
        targeting_rule_id=tag,
        count=count,
        distinct_users=count,
    )
    db_session.add(row)
    db_session.commit()
    return row.id


def _totals(db_session, tag) -> list[tuple]:
    """The tag's stored total rows, read in SQL: (id, period as stored,
    metric, flag, key, count), in a fixed order."""
    rows = db_session.execute(
        text(
            """
            SELECT id, period, metric_type, feature_flag_id, period_start, count
            FROM aggregated_metrics
            WHERE targeting_rule_id = :tag AND lower(period) = 'total'
            ORDER BY metric_type, feature_flag_id, period_start
            """
        ),
        {"tag": tag},
    ).all()
    return [tuple(r) for r in rows]


def _keys(db_session, tag) -> list[tuple]:
    """(period, key) of every stored row of the tag, of any period."""
    rows = db_session.execute(
        text(
            """
            SELECT period, period_start FROM aggregated_metrics
            WHERE targeting_rule_id = :tag
            ORDER BY period, period_start
            """
        ),
        {"tag": tag},
    ).all()
    return [tuple(r) for r in rows]


def _deleted_lines(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == SERVICE_LOGGER and DELETED_MARK in r.getMessage()
    ]


# B1-B4 ---------------------------------------------------------------------


@pytest.mark.parametrize("zone", ZONES)
def test_a_tick_stores_one_total_row_keyed_1970_in_every_zone(
    db_session, tag, tick, service_zones, zone
):
    """B1: one row, keyed 1970-01-01 00:00 and stored as 'total', in each zone."""
    _raw(db_session, tag, TIMES)

    tick(zone)

    assert service_zones == [zone] * TICK_CALLS
    [(_, period, metric, flag, key, count)] = _totals(db_session, tag)
    assert (period, metric, flag, key, count) == (
        "total",
        MetricType.FLAG_EVALUATION.value,
        None,
        datetime(1970, 1, 1),
        3,
    )


def test_runs_in_three_zones_rewrite_one_total_row(
    db_session, tag, tick, service_zones
):
    """B2: ticks under UTC, Los Angeles, Kolkata and UTC again keep one row,
    the same row, rewritten with each run's count."""
    runs = ("UTC", "America/Los_Angeles", "Asia/Kolkata", "UTC")
    seen = []
    for n, zone in enumerate(runs):
        # One more evaluation before each run, so each run's count differs.
        _raw(db_session, tag, [TIMES[0] + timedelta(hours=n)])
        tick(zone)
        seen.append([(r[0], r[4], r[5]) for r in _totals(db_session, tag)])

    first_id = seen[0][0][0]
    assert seen == [[(first_id, datetime(1970, 1, 1), n + 1)] for n in range(4)]
    assert service_zones == [z for z in runs for _ in range(TICK_CALLS)]


def test_the_total_key_is_a_naive_constant():
    """B3: an aware key would be sent as timestamptz and compared, and stored,
    through the session's zone."""
    assert TOTAL_PERIOD_START == datetime(1970, 1, 1)
    assert TOTAL_PERIOD_START.tzinfo is None


def test_aggregated_returns_one_total_row_after_runs_in_three_zones(
    client, db_session, superuser, tag, zone_box, service_zones
):
    """B4: POST /metrics/aggregate?period=total under UTC, Los Angeles,
    Kolkata and UTC again, then GET /metrics/aggregated returns one row."""
    _raw(db_session, tag, TIMES)
    runs = ("UTC", "America/Los_Angeles", "Asia/Kolkata", "UTC")
    for zone in runs:
        zone_box["zone"] = zone
        resp = client.post(
            AGGREGATE_URL, params={"period": "total"}, headers=_headers(superuser)
        )
        assert resp.status_code == 200, resp.text

    params = {"targeting_rule_id": tag, "period": "total", "limit": 1000}
    resp = client.get(AGGREGATED_URL, params=params, headers=_headers(superuser))
    assert resp.status_code == 200, resp.text
    returned = [(r["period"], r["period_start"], r["count"]) for r in resp.json()]
    assert returned == [("total", "1970-01-01T00:00:00", 3)]
    assert len(_totals(db_session, tag)) == 1
    assert service_zones == list(runs)


# C1-C4 ---------------------------------------------------------------------


@pytest.mark.parametrize("zone", ZONES)
def test_the_clean_up_keeps_the_1970_row_in_every_zone(
    db_session, tag, tick, service_zones, zone
):
    """C1: total rows under the three zones' old keys; one tick keeps the
    1970-01-01 00:00 row, rewritten in place, and deletes the other two.

    A clean-up compared with to_timestamp(0) or an aware key converts through
    the session's zone: under Los Angeles it keeps 16:00 and deletes 00:00,
    under Kolkata it keeps 05:30."""
    _raw(db_session, tag, TIMES)
    kept = _stored(db_session, tag, OLD_KEYS["UTC"], count=2)
    _stored(db_session, tag, LA_KEY, count=1)
    _stored(db_session, tag, KOLKATA_KEY, count=1)
    assert len(_totals(db_session, tag)) == 3

    tick(zone)

    assert [(r[0], r[4], r[5]) for r in _totals(db_session, tag)] == [
        (kept, datetime(1970, 1, 1), 3)
    ]
    assert service_zones == [zone] * TICK_CALLS


@pytest.mark.parametrize("zone", ("UTC", "America/Los_Angeles"))
def test_the_clean_up_and_the_rebuilt_rows_commit_together(
    db_session, tag, factory, zone_box, service_zones, zone, monkeypatch
):
    """The delete runs in the same transaction as the rebuilt rows: a run
    that fails after its delete leaves every total row as it was, the
    1970-01-01 00:00 row's old count included."""
    original = metrics_service._delete_other_total_keys

    def _delete_then_fail(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("after the delete")

    monkeypatch.setattr(metrics_service, "_delete_other_total_keys", _delete_then_fail)
    _raw(db_session, tag, TIMES)
    _stored(db_session, tag, OLD_KEYS["UTC"], count=2)
    _stored(db_session, tag, LA_KEY, count=1)
    before = _totals(db_session, tag)
    assert len(before) == 2

    zone_box["zone"] = zone
    session = factory()
    try:
        with pytest.raises(RuntimeError, match="after the delete"):
            MetricsService.aggregate_metrics(db=session, period=AggregationPeriod.TOTAL)
        session.rollback()
    finally:
        session.close()

    assert _totals(db_session, tag) == before
    assert service_zones == [zone]


@pytest.mark.parametrize("zone", ZONES)
def test_the_clean_up_deletes_total_rows_only(
    db_session, tag, tick, service_zones, zone
):
    """C2: rows of the other periods, none keyed 1970-01-01 00:00, are all
    still there after the tick that deleted the stale total rows."""
    _raw(db_session, tag, TIMES)
    others = [
        (AggregationPeriod.MINUTE, datetime(2026, 10, 14, 17, 30)),
        (AggregationPeriod.HOUR, datetime(2026, 10, 14, 0, 0)),
        (AggregationPeriod.HOUR, datetime(2026, 10, 14, 17, 0)),
        (AggregationPeriod.DAY, datetime(2026, 10, 14)),
        (AggregationPeriod.DAY, datetime(2026, 10, 15)),
        (AggregationPeriod.WEEK, datetime(2026, 10, 12)),
    ]
    ids = {_stored(db_session, tag, key, period=period) for period, key in others}
    _stored(db_session, tag, LA_KEY)
    _stored(db_session, tag, KOLKATA_KEY)

    tick(zone)

    # The tick's MONTH run (over every row) adds October 2026; its windowed
    # periods are far from these rows and add nothing.
    expected = sorted(
        [(p.value, k) for p, k in others]
        + [("month", datetime(2026, 10, 1)), ("total", datetime(1970, 1, 1))]
    )
    assert _keys(db_session, tag) == expected
    stored_ids = db_session.execute(
        text(
            "SELECT id FROM aggregated_metrics "
            "WHERE targeting_rule_id = :tag AND period IN "
            "('minute', 'hour', 'day', 'week')"
        ),
        {"tag": tag},
    ).scalars()
    assert set(stored_ids) == ids
    assert service_zones == [zone] * TICK_CALLS


@pytest.mark.parametrize("zone", ZONES)
def test_the_clean_up_logs_its_count_once_and_then_nothing(
    db_session, tag, tick, service_zones, zone, caplog
):
    """C3: the first tick after the upgrade logs one INFO line with the
    number of rows it deleted; the next tick deletes nothing and logs nothing."""
    # A tick first, so that the count below is this test's rows alone.
    tick(zone)
    _raw(db_session, tag, TIMES)
    _stored(db_session, tag, LA_KEY)
    _stored(db_session, tag, KOLKATA_KEY)
    assert len(_totals(db_session, tag)) == 2

    with caplog.at_level(logging.INFO, logger=SERVICE_LOGGER):
        caplog.clear()
        tick(zone)
        first = _deleted_lines(caplog)
        caplog.clear()
        tick(zone)
        second = _deleted_lines(caplog)

    assert first == [DELETED_LINE.format(2)]
    assert second == []
    assert [(r[4], r[5]) for r in _totals(db_session, tag)] == [
        (datetime(1970, 1, 1), 3)
    ]
    assert service_zones == [zone] * (3 * TICK_CALLS)


@pytest.mark.parametrize("zone", ZONES)
@pytest.mark.parametrize("scope", ["feature_flag_id", "metric_type", "both"])
def test_a_filtered_run_deletes_only_its_scope(
    client,
    db_session,
    superuser,
    make_feature_flag,
    tag,
    zone_box,
    service_zones,
    zone,
    scope,
    caplog,
):
    """C4: a total run filtered by flag X, by the latency metric, or by both,
    deletes the stale total rows of that scope and keeps the others'."""
    flag_x, flag_y = make_feature_flag(), make_feature_flag()
    stale = {}
    for flag in (flag_x, flag_y):
        for metric in (MetricType.FLAG_EVALUATION, MetricType.LATENCY):
            _raw(db_session, tag, TIMES, flag=flag, metric=metric)
            stale[(flag.id, metric.value)] = _stored(
                db_session, tag, LA_KEY, flag=flag, metric=metric
            )

    params = {"period": "total"}
    if scope in ("feature_flag_id", "both"):
        params["feature_flag_id"] = str(flag_x.id)
    if scope in ("metric_type", "both"):
        params["metric_type"] = MetricType.LATENCY.value
    in_scope = {
        key
        for key in stale
        if (scope == "metric_type" or key[0] == flag_x.id)
        and (scope == "feature_flag_id" or key[1] == MetricType.LATENCY.value)
    }
    assert len(in_scope) == {"feature_flag_id": 2, "metric_type": 2, "both": 1}[scope]

    zone_box["zone"] = zone
    with caplog.at_level(logging.INFO, logger=SERVICE_LOGGER):
        resp = client.post(AGGREGATE_URL, params=params, headers=_headers(superuser))
    assert resp.status_code == 200, resp.text

    rows = _totals(db_session, tag)
    left_stale = {r[0] for r in rows if r[4] == LA_KEY}
    assert left_stale == {stale[k] for k in stale if k not in in_scope}
    # The scope's current rows, rebuilt from every raw row of the scope.
    current = sorted((r[3], r[2], r[5]) for r in rows if r[4] == datetime(1970, 1, 1))
    assert current == sorted((flag, metric, 3) for flag, metric in in_scope)
    assert _deleted_lines(caplog) == [DELETED_LINE.format(len(in_scope))]
    assert service_zones == [zone]
