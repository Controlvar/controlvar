"""``POST /api/v1/metrics/aggregate`` rebuilds whole buckets, and repairs stored ones (#2294).

``MetricsService.aggregate_metrics`` takes its bounds as naive UTC and widens
them to whole buckets, so a ``start_time`` or ``end_time`` inside a bucket
rebuilds that bucket from all of its rows, whatever the database session's
time zone. It used to count only the rows on its side of the bound, and to
compare an aware bound in the session's zone.

* A mid-bucket ``start_time`` (and ``end_time``) sent with ``Z`` gives the
  bucket whole, under UTC, ``America/Los_Angeles`` and ``Asia/Kolkata``.
* The repair: stored minute, hour, day and week rows that are wrong or missing
  (as the old code left them) equal a fresh ``GROUP BY`` of the raw rows after
  one superuser call per period with no ``start_time``, and so does the
  summary read from them. The answer's ``aggregated_records`` counts the
  buckets the call created, and a second pass creates none and leaves the rows
  as they were. The same holds for a repair split in two at an instant inside
  a bucket of every period, run in either order, and ``GET
  /api/v1/metrics/aggregated`` then returns those stored, complete rows.
* ``period=total`` takes no bounds: a mid-history ``start_time`` still gives
  one row over all of the flag's rows, keyed ``1970-01-01 00:00`` in every
  zone (#2533).

Every database session the route uses runs in the zone under test (set on each
transaction), and each call to the service is checked to have run in it.
"""

import uuid
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, func, text
from sqlalchemy.orm import sessionmaker

from backend.app.api import deps
from backend.app.core.config import settings
from backend.app.core.security import create_local_access_token
from backend.app.main import app
from backend.app.models.metrics.metric import (
    AggregatedMetric,
    AggregationPeriod,
    ErrorLog,
    MetricType,
    RawMetric,
)
from backend.app.services.metrics_service import TOTAL_PERIOD_START, MetricsService

pytestmark = [pytest.mark.integration, pytest.mark.regression]

SCHEMA = "test_experimentation"
AGGREGATE_URL = "/api/v1/metrics/aggregate"
AGGREGATED_URL = "/api/v1/metrics/aggregated"
SUMMARY_URL = "/api/v1/metrics/summary"
ZONES = ("UTC", "America/Los_Angeles", "Asia/Kolkata")

#: The four periods the scheduler aggregates over a window, which the repair
#: covers. MONTH and TOTAL are rebuilt from every row on every tick.
REPAIRED = (
    AggregationPeriod.MINUTE,
    AggregationPeriod.HOUR,
    AggregationPeriod.DAY,
    AggregationPeriod.WEEK,
)

#: The seeded history: from Monday 3 March 2025, 100 evaluations 5 h 17 min
#: 13 s apart, 5 more in the minute of ``SPLIT``, 10 latency samples 2 days
#: 3 hours apart (12.5 ms, 12.75 ms, ... 14.75 ms) and 21 counted errors.
HISTORY_START = datetime(2025, 3, 3)
EVALUATIONS = 105
MEAN_LATENCY = 13.625
ERRORS = 21

#: Inside a minute, an hour, a day (Wednesday) and a week of the history.
SPLIT = datetime(2025, 3, 12, 13, 37, 30, 500000)


@pytest.fixture(autouse=True)
def _local_auth(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_PROVIDER", "local")
    monkeypatch.setattr(settings, "DEV_AUTH_BYPASS", False)
    monkeypatch.setattr(settings, "ENVIRONMENT", "test")


@pytest.fixture(params=ZONES)
def zone(request) -> str:
    return request.param


@pytest.fixture
def service_zones(monkeypatch) -> list[str]:
    """The zone of the session each ``aggregate_metrics`` call runs in."""
    seen: list[str] = []
    original = MetricsService.aggregate_metrics

    def _recording(*args, **kwargs):
        seen.append(kwargs["db"].execute(text("SHOW TimeZone")).scalar())
        return original(*args, **kwargs)

    monkeypatch.setattr(MetricsService, "aggregate_metrics", staticmethod(_recording))
    return seen


@pytest.fixture
def client(db_session, zone, service_zones):
    factory = sessionmaker(bind=db_session.get_bind(), autoflush=False)

    def override_get_db():
        session = factory()

        @event.listens_for(session, "after_begin")
        def _in_zone(session, transaction, connection) -> None:
            connection.exec_driver_sql(f"SET search_path TO {SCHEMA}")
            connection.exec_driver_sql(f"SET TIME ZONE '{zone}'")

        try:
            yield session
        finally:
            # SET TIME ZONE is session-level: put the server's own zone back.
            session.rollback()
            session.execute(text("RESET TIME ZONE"))
            session.commit()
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
    value = f"m2294-{uuid.uuid4().hex[:12]}"
    yield value
    db_session.rollback()
    for model in (AggregatedMetric, RawMetric):
        db_session.query(model).filter(model.targeting_rule_id == value).delete(
            synchronize_session=False
        )
    db_session.commit()


def _headers(user) -> dict:
    return {"Authorization": f"Bearer {create_local_access_token(user)}"}


def _z(value: datetime) -> str:
    return value.isoformat() + "Z"


def _aggregate(client, superuser, period: str, **bounds) -> int:
    params = {"period": period, **{k: _z(v) for k, v in bounds.items()}}
    resp = client.post(AGGREGATE_URL, params=params, headers=_headers(superuser))
    assert resp.status_code == 200, resp.text
    return resp.json()["aggregated_records"]


def _summary(client, superuser, flag, period: AggregationPeriod) -> tuple:
    params = {
        "feature_flag_id": str(flag.id),
        "period": period.value,
        "start_date": _z(HISTORY_START),
        "end_date": _z(HISTORY_START + timedelta(days=28)),
    }
    resp = client.get(SUMMARY_URL, params=params, headers=_headers(superuser))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    return body["total_evaluations"], body["avg_latency"], body["error_rate"]


def _raw(
    tag, when, user, metric_type=MetricType.FLAG_EVALUATION, value=None, flag=None
):
    return RawMetric(
        metric_type=metric_type.value,
        timestamp=when,
        feature_flag_id=flag.id if flag is not None else None,
        targeting_rule_id=tag,
        user_id=f"{tag}-{user}",
        value=value,
        count=1,
    )


def _stored(db_session, tag: str, period: AggregationPeriod) -> list[tuple]:
    """The tag's stored rows of ``period``, as (id, key and values)."""
    db_session.expire_all()
    rows = (
        db_session.query(
            AggregatedMetric.id,
            AggregatedMetric.metric_type,
            AggregatedMetric.period_start,
            AggregatedMetric.count,
            AggregatedMetric.sum_value,
            AggregatedMetric.min_value,
            AggregatedMetric.max_value,
            AggregatedMetric.distinct_users,
        )
        .filter(
            AggregatedMetric.targeting_rule_id == tag,
            AggregatedMetric.period == period.value,
        )
        .all()
    )
    return sorted((tuple(r) for r in rows), key=lambda r: (r[1], r[2]))


def _values(stored: list[tuple]) -> list[tuple]:
    return [r[1:] for r in stored]


def _fresh(db_session, tag: str, period: AggregationPeriod) -> list[tuple]:
    """What the tag's raw rows give for ``period``, grouped here from scratch."""
    rows = db_session.execute(
        text(
            """
            SELECT metric_type, date_trunc(:unit, timestamp) AS period_start,
                   sum(count), sum(value * count), min(value), max(value),
                   count(DISTINCT user_id)
            FROM raw_metrics
            WHERE targeting_rule_id = :tag
            GROUP BY metric_type, date_trunc(:unit, timestamp)
            ORDER BY metric_type, period_start
            """
        ),
        {"unit": period.value, "tag": tag},
    ).all()
    return [tuple(r) for r in rows]


def _all_rows(db_session) -> int:
    return db_session.query(func.count(AggregatedMetric.id)).scalar()


@pytest.mark.parametrize("with_end", [False, True], ids=["start", "start-and-end"])
def test_a_mid_bucket_bound_sent_with_z_rebuilds_the_bucket_whole(
    client, db_session, superuser, tag, zone, service_zones, with_end
):
    bucket = datetime(2025, 6, 18, 14, 0)
    for n, second in enumerate((30, 1200, 2400, 3570)):
        db_session.add(_raw(tag, bucket + timedelta(seconds=second), f"in-{n}"))
    # A second before the bucket, and its first instant after it.
    db_session.add(_raw(tag, bucket - timedelta(seconds=1), "before"))
    db_session.add(_raw(tag, bucket + timedelta(hours=1), "after"))
    db_session.commit()

    bounds = {"start_time": bucket + timedelta(minutes=30)}
    if with_end:
        bounds["end_time"] = bucket + timedelta(minutes=45)
        expected = [(bucket, 4, 4)]
    else:
        # With no end the call reaches now, so the hour after is rebuilt too.
        expected = [(bucket, 4, 4), (bucket + timedelta(hours=1), 1, 1)]

    created = _aggregate(client, superuser, "hour", **bounds)

    assert service_zones == [zone]
    stored = _stored(db_session, tag, AggregationPeriod.HOUR)
    assert [(r[2], r[3], r[7]) for r in stored] == expected, stored
    assert created >= len(expected)


def _seed_history(db_session, tag: str, flag) -> None:
    step = timedelta(hours=5, minutes=17, seconds=13)
    for n in range(100):
        when = HISTORY_START + n * step
        db_session.add(_raw(tag, when, f"user-{n % 37}", flag=flag))
    minute = SPLIT.replace(second=0, microsecond=0)
    for n, second in enumerate((5, 20, 30, 45, 59)):
        when = minute + timedelta(seconds=second)
        db_session.add(_raw(tag, when, f"near-{n}", flag=flag))
    for n in range(10):
        when = HISTORY_START + n * timedelta(days=2, hours=3)
        latency = 12.5 + n * 0.25
        db_session.add(
            _raw(tag, when, f"user-{n}", MetricType.LATENCY, latency, flag=flag)
        )
    for n in range(ERRORS):
        db_session.add(
            ErrorLog(
                error_type="failed_evaluation",
                feature_flag_id=flag.id,
                message=f"{tag}-error-{n}",
                request_data={"context": {}},
                timestamp=HISTORY_START + n * timedelta(hours=23),
            )
        )
    db_session.commit()


def _damage(db_session, tag: str, flag) -> dict:
    """Stored rows as the old code could leave them: every other bucket of
    each period stored with part of its count, the rest missing. Returns how
    many buckets of each period are missing."""
    missing = {}
    for period in REPAIRED:
        fresh = _fresh(db_session, tag, period)
        for n, (kind, start, count, total, low, high, users) in enumerate(fresh):
            if n % 2:
                continue
            db_session.add(
                AggregatedMetric(
                    metric_type=kind,
                    period=period.value,
                    period_start=start,
                    feature_flag_id=flag.id,
                    targeting_rule_id=tag,
                    count=count // 2,
                    sum_value=None if total is None else total / 2,
                    min_value=low,
                    max_value=high,
                    distinct_users=users // 2,
                )
            )
        missing[period] = len(fresh) // 2
        assert missing[period] > 0, period
    db_session.commit()
    for period in REPAIRED:
        stored = _values(_stored(db_session, tag, period))
        assert stored != _fresh(db_session, tag, period), period
    return missing


def test_a_repair_per_period_with_no_start_restores_every_bucket(
    client, db_session, superuser, make_feature_flag, tag, zone, service_zones
):
    flag = make_feature_flag()
    _seed_history(db_session, tag, flag)
    missing = _damage(db_session, tag, flag)
    before = {p: {r[0] for r in _stored(db_session, tag, p)} for p in REPAIRED}
    for period in REPAIRED:
        assert _summary(client, superuser, flag, period)[0] != EVALUATIONS, period

    created = {p: _aggregate(client, superuser, p.value) for p in REPAIRED}

    for period in REPAIRED:
        stored = _stored(db_session, tag, period)
        assert _values(stored) == _fresh(db_session, tag, period), period
        # The rows that were there are overwritten in place, and the call
        # counted the ones it created: the missing buckets (and any bucket of
        # other rows in the database that had none).
        ids = {r[0] for r in stored}
        assert before[period] <= ids, period
        assert len(ids - before[period]) == missing[period], period
        assert created[period] >= missing[period], (period, created)
        # The summary reads the repaired rows: every evaluation, the mean
        # latency, and the 21 errors over 105 evaluations.
        total, latency, error_rate = _summary(client, superuser, flag, period)
        assert total == EVALUATIONS, period
        assert latency == pytest.approx(MEAN_LATENCY), period
        assert error_rate == pytest.approx(100 * ERRORS / EVALUATIONS), period

    # A second pass creates nothing and changes nothing.
    repaired = {p: _stored(db_session, tag, p) for p in REPAIRED}
    rows = _all_rows(db_session)
    again = {p: _aggregate(client, superuser, p.value) for p in REPAIRED}
    assert again == dict.fromkeys(REPAIRED, 0), again
    assert _all_rows(db_session) == rows
    assert {p: _stored(db_session, tag, p) for p in REPAIRED} == repaired
    assert service_zones == [zone] * (2 * len(REPAIRED))


@pytest.mark.parametrize("order", ["earlier-first", "later-first"])
def test_a_repair_split_inside_a_bucket_restores_every_bucket(
    client, db_session, superuser, make_feature_flag, tag, zone, service_zones, order
):
    flag = make_feature_flag()
    _seed_history(db_session, tag, flag)
    _damage(db_session, tag, flag)

    halves = [{"end_time": SPLIT}, {"start_time": SPLIT}]
    if order == "later-first":
        halves.reverse()
    for period in REPAIRED:
        for bounds in halves:
            _aggregate(client, superuser, period.value, **bounds)

    for period in REPAIRED:
        stored = _values(_stored(db_session, tag, period))
        assert stored == _fresh(db_session, tag, period), period
    assert service_zones == [zone] * (2 * len(REPAIRED))


def test_aggregated_returns_the_stored_complete_rows(
    client, db_session, superuser, make_feature_flag, tag, zone, service_zones
):
    flag = make_feature_flag()
    _seed_history(db_session, tag, flag)
    _damage(db_session, tag, flag)
    for period in REPAIRED:
        for bounds in ({"end_time": SPLIT}, {"start_time": SPLIT}):
            _aggregate(client, superuser, period.value, **bounds)

    for period in REPAIRED:
        params = {"targeting_rule_id": tag, "period": period.value, "limit": 1000}
        resp = client.get(AGGREGATED_URL, params=params, headers=_headers(superuser))
        assert resp.status_code == 200, resp.text
        returned = sorted(
            (
                row["id"],
                row["metric_type"],
                datetime.fromisoformat(row["period_start"]),
                row["count"],
                row["sum_value"],
                row["min_value"],
                row["max_value"],
                row["distinct_users"],
            )
            for row in resp.json()
        )
        stored = sorted((str(r[0]), *r[1:]) for r in _stored(db_session, tag, period))
        assert returned == stored, period
        assert sorted(r[1:] for r in returned) == _fresh(db_session, tag, period)
    assert service_zones == [zone] * (2 * len(REPAIRED))


def test_period_total_ignores_a_mid_history_start_time(
    client, db_session, superuser, make_feature_flag, tag, zone, service_zones
):
    flag = make_feature_flag()
    _seed_history(db_session, tag, flag)

    params = {
        "period": "total",
        "start_time": _z(SPLIT),
        "feature_flag_id": str(flag.id),
    }
    resp = client.post(AGGREGATE_URL, params=params, headers=_headers(superuser))
    assert resp.status_code == 200, resp.text

    stored = _values(_stored(db_session, tag, AggregationPeriod.TOTAL))
    every_row = db_session.execute(
        text(
            """
            SELECT metric_type, sum(count), sum(value * count), min(value),
                   max(value), count(DISTINCT user_id)
            FROM raw_metrics
            WHERE targeting_rule_id = :tag
            GROUP BY metric_type
            ORDER BY metric_type
            """
        ),
        {"tag": tag},
    ).all()
    # One row per metric over every row of the flag, before SPLIT too, keyed
    # 1970-01-01 00:00 in every zone (#2533).
    assert [(r[0], *r[2:]) for r in stored] == [tuple(r) for r in every_row]
    assert [r[0] for r in stored] == [
        MetricType.FLAG_EVALUATION.value,
        MetricType.LATENCY.value,
    ]
    assert [r[1] for r in stored] == [TOTAL_PERIOD_START] * 2
    assert TOTAL_PERIOD_START == datetime(1970, 1, 1)
    assert stored[0][2] == EVALUATIONS
    assert service_zones == [zone]
