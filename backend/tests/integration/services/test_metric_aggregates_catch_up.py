"""The metrics scheduler catches up after a gap, within 7 days (#2294).

The scheduler's four windowed periods call ``MetricsService.aggregate_metrics``
with ``catch_up=True``: the start is
``floor(min(window_start, max(newest_stored, now - CATCH_UP_LIMIT)))``, where
``newest_stored`` is the newest bucket of the period stored at or before the
tick's ``now``. ``test_metric_aggregates_after_their_window.py`` holds the gap
itself (G); this file holds the edges of the catch-up:

* the limit: a gap longer than 7 days is caught up 7 days back and no further;
* the log line: raw rows the limit leaves in no stored bucket are logged once
  per period, naming the period, the limit and the repair of all four
  windowed periods, and an idle gap (no rows in it) logs nothing, nor do rows
  dated after the tick or rows the catch-up or a window still covers;
* an aggregate call during the gap with a later ``start_time``, a
  ``feature_flag_id`` or a ``metric_type`` stores a later bucket, so the
  catch-up stops there and the buckets before it (or the other flags' and
  metrics') wait for the repair;
* a period that fails is rolled back, so the later periods still run.

Every tick is the scheduler's own (``MetricsScheduler._aggregate_sync``) on
PostgreSQL, with its clock frozen in 2090: far from the dates other tests
write, so the newest stored bucket at or before ``now`` is one written here
(each test that depends on it asserts that it is). The catch-up and its
warning read every stored bucket and raw row, so a test's first tick also
sees what other tests left in a shared database: the log tests store a
bucket of each windowed period before their first tick, and run with such
rows in place (``other_tests_rows``).
"""

import logging
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, text
from sqlalchemy.orm import sessionmaker

from backend.app.core import metrics_scheduler as scheduler_module
from backend.app.models.metrics.metric import (
    AggregatedMetric,
    AggregationPeriod,
    MetricType,
    RawMetric,
)
from backend.app.services.metrics_service import CATCH_UP_LIMIT, MetricsService

pytestmark = [pytest.mark.integration, pytest.mark.regression]

SERVICE_LOGGER = "backend.app.services.metrics_service"
#: In the catch-up's warning, and in no other line the service logs.
LEFT_BEHIND = "aggregate, and the catch-up reaches back at most"
#: How the warning ends: the repair of every windowed period, whichever
#: period it is about.
REPAIR = (
    "to repair the stored aggregates, a superuser calls "
    "POST /api/v1/metrics/aggregate?period=<period> with no start_time, once "
    "each for minute, hour, day and week (the #2294 row of docs/api/stability.md)"
)

NOW = datetime(2090, 3, 15, 12, 0, tzinfo=timezone.utc)
NAIVE_NOW = NOW.replace(tzinfo=None)

#: The periods the scheduler runs, in order. The first four are over a window
#: (``catch_up=True``).
PERIODS = (
    AggregationPeriod.MINUTE,
    AggregationPeriod.HOUR,
    AggregationPeriod.DAY,
    AggregationPeriod.WEEK,
    AggregationPeriod.MONTH,
    AggregationPeriod.TOTAL,
)


def _hour(value: datetime) -> datetime:
    return value.replace(minute=0, second=0, microsecond=0)


def _delete_tagged(db_session, value: str) -> None:
    db_session.rollback()
    for model in (AggregatedMetric, RawMetric):
        db_session.query(model).filter(model.targeting_rule_id == value).delete(
            synchronize_session=False
        )
    db_session.commit()


@pytest.fixture
def tag(db_session):
    """A targeting_rule_id unique to the test: every row it writes carries it."""
    value = f"m2294c-{uuid.uuid4().hex[:12]}"
    yield value
    _delete_tagged(db_session, value)


@pytest.fixture
def other_tests_rows(db_session):
    """What another test can leave in a shared database: a minute and an hour
    stored by a repair (which rebuilds every row's buckets), and a raw row
    after them in no stored aggregate. They are older than any window here, so
    a tick that catches up from them warns about that row."""
    value = f"m2294c-other-{uuid.uuid4().hex[:12]}"
    stored = datetime(2089, 1, 1, 10, 30)
    for period, start in (
        (AggregationPeriod.MINUTE, stored),
        (AggregationPeriod.HOUR, _hour(stored)),
    ):
        db_session.add(
            AggregatedMetric(
                metric_type=MetricType.FLAG_EVALUATION.value,
                period=period.value,
                period_start=start,
                targeting_rule_id=value,
                count=1,
                distinct_users=1,
            )
        )
    _write(db_session, value, [stored, stored + timedelta(minutes=45)], prefix="o")
    assert _newest_stored(db_session, AggregationPeriod.MINUTE, NAIVE_NOW) == stored
    yield value
    _delete_tagged(db_session, value)


@pytest.fixture
def tick(db_session, monkeypatch):
    """``tick(at)`` runs the scheduler's tick with its clock frozen at ``at``
    (aware UTC), on sessions of the test database, and returns its result."""
    frozen: list[datetime] = []

    class _FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return frozen[-1].astimezone(tz) if tz else frozen[-1].replace(tzinfo=None)

    monkeypatch.setattr(scheduler_module, "datetime", _FrozenDatetime)
    monkeypatch.setattr(
        scheduler_module,
        "SessionLocal",
        sessionmaker(bind=db_session.get_bind(), autoflush=False),
    )
    monkeypatch.setattr(
        "backend.app.services.analysis_snapshot_service.purge_expired_history",
        lambda *a, **k: {},
    )

    def _tick(at: datetime) -> dict:
        frozen.append(at)
        return scheduler_module.MetricsScheduler._aggregate_sync()

    return _tick


def _raw(tag: str, when: datetime, user: str, flag=None) -> RawMetric:
    return RawMetric(
        metric_type=MetricType.FLAG_EVALUATION.value,
        timestamp=when,
        feature_flag_id=flag.id if flag is not None else None,
        targeting_rule_id=tag,
        user_id=f"{tag}-{user}",
        count=1,
    )


def _write(db_session, tag: str, times, flag=None, prefix: str = "u") -> None:
    for n, when in enumerate(times):
        db_session.add(_raw(tag, when, f"{prefix}-{n}", flag))
    db_session.commit()


def _buckets(db_session, tag: str, period: AggregationPeriod, flag=None) -> dict:
    """The tag's stored ``period`` rows: {period_start: count}."""
    db_session.expire_all()
    query = db_session.query(AggregatedMetric.period_start, AggregatedMetric.count)
    query = query.filter(
        AggregatedMetric.targeting_rule_id == tag,
        AggregatedMetric.period == period.value,
    )
    if flag is not None:
        query = query.filter(AggregatedMetric.feature_flag_id == flag.id)
    return dict(query.all())


def _fresh(db_session, tag: str, period: AggregationPeriod) -> dict:
    """What the tag's raw rows give for ``period``: {period_start: count}."""
    rows = db_session.execute(
        text(
            """
            SELECT date_trunc(:unit, timestamp), sum(count)
            FROM raw_metrics
            WHERE targeting_rule_id = :tag
            GROUP BY date_trunc(:unit, timestamp)
            """
        ),
        {"unit": period.value, "tag": tag},
    ).all()
    return dict(rows)


def _newest_stored(db_session, period: AggregationPeriod, at: datetime):
    """The newest stored ``period`` bucket at or before ``at``, of any row."""
    return (
        db_session.query(func.max(AggregatedMetric.period_start))
        .filter(
            AggregatedMetric.period == period.value,
            AggregatedMetric.period_start <= at,
        )
        .scalar()
    )


def _left_behind(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == SERVICE_LOGGER and LEFT_BEHIND in r.getMessage()
    ]


def _every(start: datetime, step: timedelta, end: datetime) -> list[datetime]:
    times = []
    while start < end:
        times.append(start)
        start += step
    return times


def test_the_limit_is_seven_days():
    assert timedelta(days=7) == CATCH_UP_LIMIT


def test_a_gap_longer_than_the_limit_is_caught_up_seven_days_back(
    db_session, tag, tick, caplog
):
    """The newest stored hour is 30 days old, and rows arrived through the
    gap. The tick rebuilds the hours of the last 7 days only, and logs once
    that the older rows are in no stored hour."""
    old = _hour(NAIVE_NOW - timedelta(days=30))
    _write(db_session, tag, [old + timedelta(minutes=5)], prefix="old")
    db_session.add(
        AggregatedMetric(
            metric_type=MetricType.FLAG_EVALUATION.value,
            period=AggregationPeriod.HOUR.value,
            period_start=old,
            targeting_rule_id=tag,
            count=1,
            distinct_users=1,
        )
    )
    db_session.commit()
    gap = _every(old + timedelta(hours=1, minutes=7), timedelta(hours=6), NAIVE_NOW)
    _write(db_session, tag, gap, prefix="gap")
    assert _newest_stored(db_session, AggregationPeriod.HOUR, NAIVE_NOW) == old

    with caplog.at_level(logging.WARNING, logger=SERVICE_LOGGER):
        result = tick(NOW)

    assert result["items_failed"] == 0, result
    limit = _hour(NAIVE_NOW - CATCH_UP_LIMIT)
    expected = {old: 1}
    expected.update({_hour(t): 1 for t in gap if t >= limit})
    # The 30-day-old hour, then only the hours from 7 days back.
    stored = _buckets(db_session, tag, AggregationPeriod.HOUR)
    assert sorted(stored.items()) == sorted(expected.items())

    hour_lines = [line for line in _left_behind(caplog) if " hour " in line]
    assert hour_lines == [
        f"metrics aggregation: raw rows from {(old + timedelta(hours=1)).isoformat()} "
        f"to {limit.isoformat()} are in no stored hour aggregate, and the catch-up "
        f"reaches back at most 7 days; {REPAIR}"
    ]


def _a_running_install(db_session, tag, tick, at: datetime) -> None:
    """Traffic in the hour before ``at``, and a tick at ``at`` that stores it:
    the state a running install was in when its scheduler stopped.

    Before that tick, each windowed period holds a bucket of this install
    from the Monday on or before the day before ``at`` (a start in all four),
    so the tick catches up from this install's buckets, not another test's."""
    naive = at.replace(tzinfo=None)
    monday = (naive - timedelta(days=1)).replace(hour=0, minute=0, second=0)
    monday -= timedelta(days=monday.weekday())
    for period in PERIODS[:4]:
        db_session.add(
            AggregatedMetric(
                metric_type=MetricType.FLAG_EVALUATION.value,
                period=period.value,
                period_start=monday,
                targeting_rule_id=tag,
                count=1,
                distinct_users=1,
            )
        )
    db_session.commit()
    _write(
        db_session,
        tag,
        _every(naive - timedelta(minutes=50), timedelta(minutes=10), naive),
        prefix="before",
    )
    assert tick(at)["items_failed"] == 0
    for period in PERIODS[:4]:
        newest = _newest_stored(db_session, period, naive)
        assert newest is not None and newest in _buckets(db_session, tag, period)


def test_ten_idle_days_log_nothing(db_session, tag, tick, caplog, other_tests_rows):
    """The scheduler was stopped for 10 days with no traffic: beyond the
    limit, but nothing is missing, so the tick logs nothing."""
    _a_running_install(db_session, tag, tick, NOW - timedelta(days=10))

    with caplog.at_level(logging.WARNING, logger=SERVICE_LOGGER):
        result = tick(NOW)

    assert result["items_failed"] == 0, result
    assert _left_behind(caplog) == []


def test_a_ten_day_gap_with_traffic_logs_once_per_period(
    db_session, tag, tick, caplog, other_tests_rows
):
    """The scheduler was stopped for 10 days while rows arrived. The tick
    logs one line each for minute and hour, whose catch-up stops 7 days back;
    a day's and a week's window covers the gap. The next tick logs nothing."""
    start = NOW - timedelta(days=10)
    _a_running_install(db_session, tag, tick, start)
    naive_start = start.replace(tzinfo=None)
    gap = _every(naive_start + timedelta(hours=1), timedelta(hours=3), NAIVE_NOW)
    _write(db_session, tag, gap, prefix="gap")

    with caplog.at_level(logging.WARNING, logger=SERVICE_LOGGER):
        result = tick(NOW)
        lines = _left_behind(caplog)
        caplog.clear()
        later = tick(NOW + timedelta(minutes=15))

    assert result["items_failed"] == 0, result
    assert later["items_failed"] == 0, later
    assert len(lines) == 2, lines
    minute, hour = lines
    assert " in no stored minute aggregate" in minute
    assert " in no stored hour aggregate" in hour
    for line in lines:
        assert f"reaches back at most 7 days; {REPAIR}" in line
        assert line.endswith(REPAIR)
    assert _left_behind(caplog) == []


@pytest.mark.parametrize("case", ["after-now", "inside", "left-behind"])
def test_the_warning_counts_only_rows_the_catch_up_leaves_behind(
    db_session, tag, tick, caplog, other_tests_rows, case
):
    """The warning counts raw rows from the end of the newest stored bucket to
    the start the limit allows. A row dated after the tick, and rows the
    catch-up or a window still covers, log nothing. A row after the newest
    stored minute, inside the newest stored hour, logs one line, for minute."""
    start = NOW - timedelta(days=10)
    _a_running_install(db_session, tag, tick, start)
    naive_start = start.replace(tzinfo=None)
    limit = NAIVE_NOW - CATCH_UP_LIMIT
    rows = {
        "after-now": [NAIVE_NOW + timedelta(days=1)],
        # In the catch-up (minute and hour), and in the minute's window.
        "inside": [limit + timedelta(hours=1), NAIVE_NOW - timedelta(minutes=10)],
        "left-behind": [naive_start - timedelta(minutes=5)],
    }[case]
    _write(db_session, tag, rows, prefix=case)
    # The install's last row is 10 minutes before its tick.
    newest = naive_start - timedelta(minutes=10)
    assert _newest_stored(db_session, AggregationPeriod.MINUTE, NAIVE_NOW) == newest

    with caplog.at_level(logging.WARNING, logger=SERVICE_LOGGER):
        result = tick(NOW)

    assert result["items_failed"] == 0, result
    expected = []
    if case == "left-behind":
        expected = [
            f"metrics aggregation: raw rows from "
            f"{(newest + timedelta(minutes=1)).isoformat()} to {limit.isoformat()} "
            f"are in no stored minute aggregate, and the catch-up reaches back at "
            f"most 7 days; {REPAIR}"
        ]
    assert _left_behind(caplog) == expected


@pytest.mark.parametrize(
    "call", ["no-call", "start_time", "feature_flag_id", "metric_type"]
)
def test_a_later_or_filtered_aggregate_call_during_a_gap_leaves_buckets_to_the_repair(
    db_session, tag, tick, make_feature_flag, call
):
    """Flag X's evaluations of hour B are stored while B is still filling, and
    the scheduler stops. With no other call, the next tick catches B up. A
    superuser's aggregate call that stores a later hour (one with a later
    start_time and no filter, one for another flag, or one for latency alone)
    makes the next tick catch up only from there, so X's B keeps half its
    rows. The repair (no start_time) rebuilds it."""
    flag_x, flag_y = make_feature_flag(), make_feature_flag()
    b = datetime(2090, 3, 1, 10, 0)
    first = _every(
        b + timedelta(seconds=30), timedelta(minutes=1), b + timedelta(minutes=30)
    )
    _write(db_session, tag, first, flag=flag_x, prefix="x1")
    filling = (b + timedelta(minutes=30)).replace(tzinfo=timezone.utc)
    assert tick(filling)["items_failed"] == 0
    assert _buckets(db_session, tag, AggregationPeriod.HOUR, flag_x) == {b: 30}

    # The scheduler is stopped: the rest of B arrives, and so does later
    # traffic, which a superuser aggregates with one of the three arguments.
    second = [t + timedelta(minutes=30) for t in first]
    _write(db_session, tag, second, flag=flag_x, prefix="x2")
    later = b + timedelta(hours=5)
    arguments = {}
    if call == "start_time":
        _write(db_session, tag, [later + timedelta(minutes=1)], flag_x, prefix="x3")
        arguments = {"start_time": later}
    elif call == "feature_flag_id":
        _write(db_session, tag, [later + timedelta(minutes=1)], flag_y, prefix="y")
        arguments = {"feature_flag_id": flag_y.id}
    elif call == "metric_type":
        db_session.add(
            RawMetric(
                metric_type=MetricType.LATENCY.value,
                timestamp=later + timedelta(minutes=1),
                feature_flag_id=flag_x.id,
                targeting_rule_id=tag,
                user_id=f"{tag}-latency",
                value=12.5,
                count=1,
            )
        )
        db_session.commit()
        arguments = {"metric_type": MetricType.LATENCY}
    if arguments:
        # The end at this test's now during the stop, in 2090.
        MetricsService.aggregate_metrics(
            db=db_session,
            period=AggregationPeriod.HOUR,
            end_time=later + timedelta(hours=1),
            **arguments,
        )
    after_gap = b + timedelta(days=1, minutes=90)
    newest = later if arguments else b
    assert _newest_stored(db_session, AggregationPeriod.HOUR, after_gap) == newest

    assert tick(after_gap.replace(tzinfo=timezone.utc))["items_failed"] == 0
    assert _evaluations(db_session, tag, flag_x, b) == (30 if arguments else 60)

    # The repair: no start_time (and the end at this test's now, in 2090).
    MetricsService.aggregate_metrics(
        db=db_session, period=AggregationPeriod.HOUR, end_time=after_gap
    )
    assert _evaluations(db_session, tag, flag_x, b) == 60


def _evaluations(db_session, tag: str, flag, hour: datetime) -> int:
    """The flag's stored evaluation count for ``hour``."""
    db_session.expire_all()
    return (
        db_session.query(AggregatedMetric.count)
        .filter(
            AggregatedMetric.targeting_rule_id == tag,
            AggregatedMetric.period == AggregationPeriod.HOUR.value,
            AggregatedMetric.metric_type == MetricType.FLAG_EVALUATION.value,
            AggregatedMetric.feature_flag_id == flag.id,
            AggregatedMetric.period_start == hour,
        )
        .scalar()
    )


def test_a_failed_period_is_rolled_back_and_the_later_periods_still_run(
    db_session, tag, tick, monkeypatch
):
    """A database error in MINUTE leaves the tick's transaction failed. It is
    rolled back, so HOUR through TOTAL are still written, and the tick
    records one failed period."""
    times = [NAIVE_NOW - timedelta(minutes=m) for m in (20, 10, 5)]
    _write(db_session, tag, times)
    original = MetricsService.aggregate_metrics

    def _failing_minute(*args, **kwargs):
        if kwargs["period"] == AggregationPeriod.MINUTE:
            kwargs["db"].execute(text("SELECT 1 / 0"))
        return original(*args, **kwargs)

    monkeypatch.setattr(
        MetricsService, "aggregate_metrics", staticmethod(_failing_minute)
    )

    result = tick(NOW)

    assert result["items_failed"] == 1, result
    assert _buckets(db_session, tag, AggregationPeriod.MINUTE) == {}
    for period in PERIODS[1:5]:
        stored = _buckets(db_session, tag, period)
        assert stored == _fresh(db_session, tag, period), period
    assert list(_buckets(db_session, tag, AggregationPeriod.TOTAL).values()) == [3]
