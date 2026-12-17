"""A metric aggregate holds its whole bucket after its window, in every time zone (#2294).

The metrics scheduler re-aggregates each period over a look-back window that
ends at the tick's ``now``: minutes over the last hour, hours over the last day,
days over the last 30 days, weeks over the last 365 days (``_aggregate_sync``).
``MetricsService.aggregate_metrics`` overwrites a bucket's stored row with what
it counts. It used to count only inside the window, so the bucket the window's
start fell inside was overwritten with the part of it after that start, and the
last tick before the bucket left the window left that part stored for good. Its
bounds were also aware datetimes compared with a naive-UTC column (#1795), so
the windows moved with the database session's time zone. The service now takes
the bounds as naive UTC and widens them to whole buckets, and the scheduler's
four windowed periods catch up (``catch_up=True``): each starts no later than
the newest bucket of its period stored at or before ``now``, within the
service's ``CATCH_UP_LIMIT``.

Every case drives the scheduler's own tick (``MetricsScheduler._aggregate_sync``)
on PostgreSQL with its clock frozen, and reads one bucket ``B`` back after every
tick. The whole series is asserted, tick by tick, under UTC,
``America/Los_Angeles`` and ``Asia/Kolkata``, and it is the same in all three:

* ``E-*`` (the window's edge): ``B`` is aggregated whole, then a tick whose
  window starts inside ``B``, then a tick after ``B`` has left the window.
* ``W0-WEEK``: ticks whose week window starts in the week after ``B``, so a
  week rounded down to anything but Monday would reach back into ``B``.
* ``G-HOUR`` and ``G-MINUTE`` (the gap): ``B`` is aggregated while still
  filling, the rest of its rows arrive, and the next tick comes after ``B`` has
  left the window. Rounding the bounds alone does not fix it; the catch-up
  does, because ``B`` is still the newest bucket of its period stored at or
  before that tick's ``now``. A bucket stored after that ``now`` (as a clock
  that ran ahead leaves one) is written before the tick, and must not stop
  the catch-up.

Before every tick one row of current traffic is written outside ``B``, as a
running server always has: a second before the tick, so a later bucket than
``B`` is stored from then on. Only G's first tick is inside ``B``, which is
still filling, so that row goes a second before ``B``. G asserts its own
precondition before its last tick: the newest stored bucket of its period at
or before the frozen ``now``, of any row, is ``B``, and a later one is stored.

Each tick prints ``M2294 <case> <zone> <tick> <count> <distinct_users>``.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

import pytest
from sqlalchemy import event, func, text
from sqlalchemy.orm import Session

from backend.app.core import metrics_scheduler as scheduler_module
from backend.app.models.metrics.metric import (
    AggregatedMetric,
    AggregationPeriod,
    MetricType,
    RawMetric,
)
from backend.app.services.metrics_service import MetricsService

pytestmark = [pytest.mark.integration, pytest.mark.regression]

SCHEMA = "test_experimentation"
ZONES = ("UTC", "America/Los_Angeles", "Asia/Kolkata")

#: The scheduler's look-back per period (``metrics_scheduler.py``), in the
#: order it runs them: one ``aggregate_metrics`` call each per tick.
LOOKBACK = {
    AggregationPeriod.MINUTE: timedelta(hours=1),
    AggregationPeriod.HOUR: timedelta(days=1),
    AggregationPeriod.DAY: timedelta(days=30),
    AggregationPeriod.WEEK: timedelta(days=365),
    AggregationPeriod.MONTH: None,
    AggregationPeriod.TOTAL: None,
}

#: How long one bucket of each period under test is.
BUCKET_LENGTH = {
    AggregationPeriod.MINUTE: timedelta(minutes=1),
    AggregationPeriod.HOUR: timedelta(hours=1),
    AggregationPeriod.DAY: timedelta(days=1),
    AggregationPeriod.WEEK: timedelta(days=7),
}


class PartialBucket(AssertionError):
    """``B``'s stored series is not the one its whole rows give."""


@dataclass(frozen=True)
class Case:
    period: AggregationPeriod
    #: The bucket under test, naive UTC.
    bucket: datetime
    #: ``batches[i]`` is written just before ``ticks[i]``.
    batches: tuple[tuple[datetime, ...], ...]
    #: (label, offset of the tick's ``now`` from ``bucket``, the count and
    #: distinct users ``B`` holds after that tick; None when it has no row)
    ticks: tuple[tuple[str, timedelta, Optional[int]], ...]

    @property
    def expected(self) -> list[tuple]:
        return [(label, n, n) for label, _offset, n in self.ticks]


def _every(start: datetime, step: timedelta, n: int) -> tuple[datetime, ...]:
    return tuple(start + i * step for i in range(n))


HOUR_B = datetime(2026, 1, 5, 10, 0)
MINUTE_B = datetime(2026, 1, 5, 10, 0, 0)
DAY_B = datetime(2026, 1, 5)
WEEK_B = datetime(2026, 1, 5)  # a Monday: date_trunc('week') starts on Monday

CASES = {
    "E-HOUR": Case(
        period=AggregationPeriod.HOUR,
        bucket=HOUR_B,
        batches=(_every(HOUR_B + timedelta(seconds=30), timedelta(minutes=1), 60),),
        ticks=(
            ("whole", timedelta(minutes=61), 60),
            ("edge", timedelta(days=1, minutes=30), 60),
            ("out", timedelta(days=1, minutes=75), 60),
        ),
    ),
    "E-DAY": Case(
        period=AggregationPeriod.DAY,
        bucket=DAY_B,
        batches=(_every(DAY_B + timedelta(minutes=30), timedelta(hours=1), 24),),
        ticks=(
            ("whole", timedelta(hours=25), 24),
            ("edge", timedelta(days=30, hours=12), 24),
            ("out", timedelta(days=31, hours=1), 24),
        ),
    ),
    "E-MINUTE": Case(
        period=AggregationPeriod.MINUTE,
        bucket=MINUTE_B,
        batches=(_every(MINUTE_B, timedelta(seconds=1), 60),),
        ticks=(
            ("whole", timedelta(minutes=2), 60),
            ("edge", timedelta(hours=1, seconds=30), 60),
            ("out", timedelta(hours=1, minutes=2), 60),
        ),
    ),
    "E-WEEK": Case(
        period=AggregationPeriod.WEEK,
        bucket=WEEK_B,
        batches=(_every(WEEK_B + timedelta(hours=12), timedelta(days=1), 7),),
        ticks=(
            ("whole", timedelta(days=8), 7),
            # The window starts on Thursday of B.
            ("edge", timedelta(days=365 + 3, hours=18), 7),
            # The window starts on Tuesday of the week after B.
            ("out", timedelta(days=373), 7),
        ),
    ),
    "W0-WEEK": Case(
        period=AggregationPeriod.WEEK,
        bucket=WEEK_B,
        batches=(_every(WEEK_B + timedelta(hours=12), timedelta(days=1), 7),),
        ticks=(
            ("whole", timedelta(days=8), 7),
            # The window starts at noon on the Monday after B.
            ("monday", timedelta(days=365 + 7, hours=12), 7),
            # The window starts on Thursday of the week after B.
            ("thursday", timedelta(days=365 + 10), 7),
        ),
    ),
    "G-HOUR": Case(
        period=AggregationPeriod.HOUR,
        bucket=HOUR_B,
        batches=(
            _every(HOUR_B + timedelta(seconds=30), timedelta(minutes=1), 30),
            _every(
                HOUR_B + timedelta(minutes=30, seconds=30), timedelta(minutes=1), 30
            ),
        ),
        ticks=(
            ("filling", timedelta(minutes=30), 30),
            ("after-gap", timedelta(days=1, minutes=90), 60),
        ),
    ),
    "G-MINUTE": Case(
        period=AggregationPeriod.MINUTE,
        bucket=MINUTE_B,
        batches=(
            _every(MINUTE_B, timedelta(seconds=1), 30),
            _every(MINUTE_B + timedelta(seconds=30), timedelta(seconds=1), 30),
        ),
        ticks=(
            ("filling", timedelta(seconds=30), 30),
            ("after-gap", timedelta(hours=1, minutes=5), 60),
        ),
    ),
}

RUNS = [
    pytest.param(name, zone, id=f"{name}-{zone}") for name in CASES for zone in ZONES
]


class _ZoneResettingSession(Session):
    """Puts the server's zone back before closing, as the route harness does."""

    def close(self) -> None:
        try:
            self.rollback()
            self.execute(text("RESET TIME ZONE"))
            self.commit()
        finally:
            super().close()


def _session_factory(engine, zone: str):
    """``SessionLocal`` for the scheduler: the test engine, in ``zone``.

    The test engine is a NullPool, so every commit hands back a new connection;
    the zone is set on each transaction's connection, not once per session, or
    the periods after the first would run in the server's zone.
    """

    def factory() -> Session:
        session = _ZoneResettingSession(bind=engine, autoflush=False)

        @event.listens_for(session, "after_begin")
        def _in_zone(session, transaction, connection) -> None:
            connection.exec_driver_sql(f"SET search_path TO {SCHEMA}")
            connection.exec_driver_sql(f"SET TIME ZONE '{zone}'")

        return session

    return factory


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


def _raw(tag: str, when: datetime, user: str) -> RawMetric:
    return RawMetric(
        metric_type=MetricType.FLAG_EVALUATION.value,
        timestamp=when,
        targeting_rule_id=tag,
        user_id=f"{tag}-{user}",
        count=1,
    )


def _bucket_row(db_session, tag: str, case: Case) -> list[tuple]:
    return (
        db_session.query(AggregatedMetric.count, AggregatedMetric.distinct_users)
        .filter(
            AggregatedMetric.targeting_rule_id == tag,
            AggregatedMetric.period == case.period.value,
            AggregatedMetric.period_start == case.bucket,
        )
        .all()
    )


def _a_later_bucket(tag: str, case: Case, now: datetime) -> AggregatedMetric:
    """A stored row of ``case.period`` two buckets after the one ``now`` is in
    (a G case's period: minute or hour)."""
    start = now.replace(second=0, microsecond=0)
    if case.period == AggregationPeriod.HOUR:
        start = start.replace(minute=0)
    return AggregatedMetric(
        metric_type=MetricType.FLAG_EVALUATION.value,
        period=case.period.value,
        period_start=start + 2 * BUCKET_LENGTH[case.period],
        targeting_rule_id=tag,
        count=1,
        distinct_users=1,
    )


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


@pytest.mark.parametrize(("case_name", "zone"), RUNS)
def test_an_aggregate_older_than_its_window_holds_its_whole_bucket(
    db_session, monkeypatch, tag, case_name, zone
):
    case = CASES[case_name]
    bucket_end = case.bucket + BUCKET_LENGTH[case.period]

    # The tick's clock, frozen per tick.
    now_box: list[datetime] = []

    class _FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            frozen = now_box[-1]
            return frozen.astimezone(tz) if tz else frozen.replace(tzinfo=None)

    monkeypatch.setattr(scheduler_module, "datetime", _FrozenDatetime)
    monkeypatch.setattr(
        scheduler_module, "SessionLocal", _session_factory(db_session.get_bind(), zone)
    )
    monkeypatch.setattr(
        "backend.app.services.analysis_snapshot_service.purge_expired_history",
        lambda *a, **k: {},
    )

    # What the tick hands the service, recorded on the way through: each
    # period's bounds, and the zone of the session the call itself runs in.
    calls: list[tuple] = []
    call_zones: list[str] = []
    original = MetricsService.aggregate_metrics

    def _recording(*args, **kwargs):
        calls.append((kwargs["period"], kwargs["start_time"], kwargs["end_time"]))
        call_zones.append(kwargs["db"].execute(text("SHOW TimeZone")).scalar())
        return original(*args, **kwargs)

    monkeypatch.setattr(MetricsService, "aggregate_metrics", staticmethod(_recording))

    written = 0
    series: list[tuple] = []

    for index, (label, offset, _expected) in enumerate(case.ticks):
        now = (case.bucket + offset).replace(tzinfo=timezone.utc)
        naive_now = now.replace(tzinfo=None)

        batch = case.batches[index] if index < len(case.batches) else ()
        for when in batch:
            db_session.add(_raw(tag, when, f"user-{written}"))
            written += 1
        # Current traffic: a second before the tick, or before B while B is
        # the bucket the tick is in.
        traffic = naive_now - timedelta(seconds=1)
        if case.bucket <= traffic < bucket_end:
            traffic = case.bucket - timedelta(seconds=1)
        db_session.add(_raw(tag, traffic, f"traffic-{index}"))
        db_session.commit()

        if index > 0 and case_name.startswith("G-"):
            # A bucket stored after now, as a clock that ran ahead leaves one.
            db_session.add(_a_later_bucket(tag, case, naive_now))
            db_session.commit()
            # The newest stored bucket at or before now is still B, so a tick
            # that started from it would cover B again; a later one is stored.
            assert _newest_stored(db_session, case.period, naive_now) == case.bucket
            assert _newest_stored(db_session, case.period, datetime.max) > naive_now

        now_box.append(now)
        del calls[:]
        del call_zones[:]

        result = scheduler_module.MetricsScheduler._aggregate_sync()

        rows = _bucket_row(db_session, tag, case)
        assert len(rows) <= 1, rows
        count, distinct = rows[0] if rows else (None, None)
        series.append((label, count, distinct))
        print(f"M2294 {case_name} {zone} {label} {count} {distinct}")

        # The tick ran every period without an error the scheduler swallowed.
        assert result["items_failed"] == 0, result

        # Each period's call ran on a session in the zone asked for.
        assert call_zones == [zone] * len(LOOKBACK), call_zones

        # The frozen clock reached the scheduler: each period's bounds are
        # the frozen now and its look-back, as the scheduler sends them.
        assert [(p.value, s, e) for p, s, e in calls] == [
            (p.value, now - back if back else None, now) for p, back in LOOKBACK.items()
        ], calls

    if series != case.expected:
        raise PartialBucket(
            f"{case_name} under {zone}: B={case.bucket} {case.period.value}; "
            f"per tick expected {case.expected}, got {series}"
        )
