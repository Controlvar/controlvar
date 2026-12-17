"""``_whole_buckets`` rounds to the buckets PostgreSQL's ``date_trunc`` makes (#2294).

``MetricsService.aggregate_metrics`` keys a stored aggregate by
``date_trunc(period, raw_metrics.timestamp)`` in SQL, and widens its bounds to
whole buckets in Python (``_whole_buckets``). If the two disagreed on where a
bucket starts (a week from Sunday, say), a bound would be rounded to a point
inside a bucket and that bucket would be counted in part again.

So the expected values are not typed here: every timestamp of a table of edge
cases (month and year ends, leap days, every day around a year's end, years 1
and 9999) and of seeded random ones goes to PostgreSQL, which answers each
bucket's start with ``date_trunc`` and its end with the start plus one bucket
(the value itself when it is a bucket's start). The end of a bucket that ends
after year 9999 is outside Python's dates, and ``_whole_buckets`` must answer
None (no end bound) for exactly those.
"""

import calendar
import random
from datetime import datetime, timedelta

import pytest
from sqlalchemy import text

from backend.app.models.metrics.metric import AggregationPeriod
from backend.app.services.metrics_service import _whole_buckets

pytestmark = [pytest.mark.integration]

ZONES = ("UTC", "America/Los_Angeles", "Asia/Kolkata")

#: ``date_trunc``'s unit and one bucket as a PostgreSQL interval, per period.
PERIODS = {
    AggregationPeriod.MINUTE: "1 minute",
    AggregationPeriod.HOUR: "1 hour",
    AggregationPeriod.DAY: "1 day",
    AggregationPeriod.WEEK: "1 week",
    AggregationPeriod.MONTH: "1 month",
}

YEARS = (1, 2, 4, 100, 400, 1900, 1969, 1970, 1999, 2000, 2024, 2026, 2100)
YEARS += (9998, 9999)
TIMES = (
    (0, 0, 0, 0),
    (0, 0, 0, 1),
    (0, 0, 59, 999999),
    (0, 59, 59, 999999),
    (12, 30, 30, 500000),
    (23, 59, 0, 0),
    (23, 59, 59, 999999),
)


def _edge_timestamps() -> list[datetime]:
    days: list[datetime] = []
    for year in YEARS:
        for month in range(1, 13):
            last = calendar.monthrange(year, month)[1]
            days += [datetime(year, month, d) for d in {1, 2, 28, last - 1, last}]
        # Every day from 24 December to 8 January, across the year's end.
        start = datetime(year, 12, 24)
        days += [start + timedelta(days=n) for n in range(8)]
        if year < 9999:
            days += [start + timedelta(days=n) for n in range(8, 16)]
    stamps = [
        day.replace(hour=h, minute=m, second=s, microsecond=us)
        for day in days
        for h, m, s, us in TIMES
    ]
    stamps += [datetime.min, datetime.max]
    rng = random.Random(2294)
    span = (datetime.max - datetime.min) // timedelta(microseconds=1)
    stamps += [
        datetime.min + timedelta(microseconds=rng.randrange(span)) for _ in range(2000)
    ]
    return sorted(set(stamps))


EDGES = _edge_timestamps()

QUERY = text(
    """
    SELECT t, s, CASE WHEN beyond THEN NULL ELSE e END AS e, beyond
    FROM (
        SELECT i, t, s, e, extract(year FROM e) > 9999 AS beyond
        FROM (
            SELECT i, t, date_trunc(:unit, t) AS s,
                   CASE WHEN date_trunc(:unit, t) = t THEN t
                        ELSE date_trunc(:unit, t) + CAST(:step AS interval)
                   END AS e
            FROM unnest(CAST(:ts AS timestamp[])) WITH ORDINALITY AS u (t, i)
        ) AS bounds
    ) AS checked
    ORDER BY i
    """
)


@pytest.mark.parametrize("zone", ZONES)
@pytest.mark.parametrize("period", list(PERIODS), ids=lambda p: p.value)
def test_a_bucket_starts_and_ends_where_date_trunc_puts_it(db_session, period, zone):
    db_session.execute(text(f"SET LOCAL TIME ZONE '{zone}'"))
    try:
        assert db_session.execute(text("SHOW TimeZone")).scalar() == zone
        answers = db_session.execute(
            QUERY, {"unit": period.value, "step": PERIODS[period], "ts": EDGES}
        ).all()
    finally:
        db_session.rollback()

    assert [t for t, _s, _e, _beyond in answers] == EDGES
    mismatches = []
    for t, start, end, beyond in answers:
        try:
            python = _whole_buckets(period, t, t)
        except Exception as exc:  # a raise is a mismatch too, listed with the rest
            python = repr(exc)
        if python != (start, None if beyond else end):
            mismatches.append((t, python, (start, end, beyond)))
    assert mismatches == [], (len(mismatches), mismatches[:10])

    # The table reaches both ends: an end past year 9999 is "no end bound",
    # and a bucket of year 1 starts no earlier than 1 January of year 1.
    assert any(beyond for _t, _s, _e, beyond in answers)
    assert answers[0][1] == datetime.min


def test_total_takes_no_bounds():
    for start, end in [
        (None, None),
        (datetime(2026, 1, 5, 10, 30), datetime(2026, 1, 5, 11, 30)),
    ]:
        assert _whole_buckets(AggregationPeriod.TOTAL, start, end) == (None, None)


@pytest.mark.parametrize("period", list(PERIODS), ids=lambda p: p.value)
def test_no_bound_stays_no_bound(period):
    assert _whole_buckets(period, None, None) == (None, None)
