"""The one window rule (#2599): ``event_matching.in_window``.

An event at ``t`` of a user assigned at ``a`` counts when
``floor_to_second(a) + delay <= t < a + delay + window`` (no upper bound
without a window); with a lookback also ``until - lookback <= t < until``;
and for retention only when the user's window has closed,
``a + delay + window <= until``. Hours are elapsed time on naive UTC
instants: a delay that crosses Los Angeles' summer time end (2026-11-01
09:00 UTC) is still 24 hours, never "the same wall-clock time a day later".
Each row below sits one microsecond on either side of an edge.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from backend.app.services.event_matching import (
    MetricEvents,
    in_window,
    retention_cutoff,
    window_closed,
    windowed,
)

pytestmark = [pytest.mark.unit, pytest.mark.regression]

US = timedelta(microseconds=1)
HOUR = timedelta(hours=1)
#: Assigned at 02:30 Los Angeles summer time on the day before its summer
#: time ends, plus 0.6 s, so the floor to the second is visible.
A = datetime(2026, 10, 31, 9, 30, 0, 600000)
FLOOR = A.replace(microsecond=0)
DELAYED = MetricEvents("visit", 24, delay=24)


@pytest.mark.parametrize(
    "happened,counts,why",
    [
        (FLOOR + 24 * HOUR - US, False, "1 us before the delayed start"),
        (FLOOR + 24 * HOUR, True, "exactly at the delayed start (the floor)"),
        (A + 24 * HOUR - US, True, "before the assignment's own 0.6 s: floored"),
        (A + 48 * HOUR - US, True, "1 us before the end"),
        (A + 48 * HOUR, False, "exactly at the end"),
        (A, False, "at the assignment, before the delay"),
        (
            datetime(2026, 11, 1, 9, 45),
            True,
            "24 h 15 min after: a local calendar day would start at 10:30 UTC",
        ),
    ],
)
def test_a_delay_shifts_the_window_by_elapsed_hours(happened, counts, why):
    assert in_window(DELAYED, A, happened) is counts, why


def test_a_delay_without_a_window_has_no_upper_bound():
    events = MetricEvents("visit", None, delay=24)
    assert windowed(events)
    assert in_window(events, A, A + 24 * HOUR + 400 * 24 * HOUR)
    assert not in_window(events, A, FLOOR + 24 * HOUR - US)


def test_nothing_set_is_not_windowed():
    assert not windowed(MetricEvents("visit", None))


UNTIL = datetime(2026, 12, 1, 0, 0)


@pytest.mark.parametrize(
    "happened,counts",
    [
        (UNTIL - 168 * HOUR - US, False),
        (UNTIL - 168 * HOUR, True),
        (UNTIL - US, True),
        (UNTIL, False),
    ],
)
def test_a_lookback_ends_when_counting_stopped(happened, counts):
    events = MetricEvents("open", None, lookback=168, until=UNTIL)
    assert in_window(events, datetime(2026, 1, 1), happened) is counts


def test_retention_counts_only_a_window_that_has_closed():
    events = MetricEvents("visit", 24, delay=24, retention=True, until=UNTIL)
    closed = UNTIL - 48 * HOUR
    assert window_closed(events, closed)
    assert in_window(events, closed, closed + 24 * HOUR)
    still_open = closed + US
    assert not window_closed(events, still_open)
    assert not in_window(events, still_open, still_open + 24 * HOUR)
    assert retention_cutoff(events) == closed


def test_each_window_is_whole_hours_from_1_to_8760():
    for field in ("delay", "lookback"):
        for bad in (0, 8761, 1.5, True):
            with pytest.raises(ValueError):
                MetricEvents("e", None, until=UNTIL, **{field: bad})
    with pytest.raises(ValueError):
        MetricEvents("e", None, lookback=24)
    with pytest.raises(ValueError):
        MetricEvents("e", 24, retention=True, until=UNTIL)
