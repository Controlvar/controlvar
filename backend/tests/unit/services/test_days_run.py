"""``run_until`` and ``days_run``: the days an experiment has run, whatever
shape its dates arrive in.

The database hands the helpers naive UTC datetimes; tests, the root client and
older paths hand them aware datetimes or ISO strings; ``now`` is an aware
``datetime.now(timezone.utc)``, freezegun's stand-in for it, or naive. A naive
value compared with an aware one raises ``TypeError``, which ``days_run``
answers as ``None``, so a helper that normalised only some of its inputs would
read "None days" without failing anywhere loudly. Every combination of six
shapes of the start, the same six of the end or none, and three of ``now``,
one instant each, gives the same answer.

The export's ``duration_days`` is not this count: it stays the days between
the row's own ``start_date`` and ``end_date`` (``docs/api/data-export.md``).
"""

from __future__ import annotations

import inspect
import itertools
import uuid
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from freezegun import freeze_time
from freezegun.api import FakeDatetime

from backend.app.models.experiment import ExperimentStatus, ExperimentType
from backend.app.services.analysis_service import days_run, run_until
from backend.app.services.export_service import ExportService

pytestmark = pytest.mark.unit

D = timedelta(days=1)
H = timedelta(hours=1)
#: Naive UTC, as the database stores them.
START = datetime(2026, 11, 17, 12, 0, 0)
END = START + 14 * D
NOW = START + 3 * D + H

INDIA = timezone(timedelta(hours=5, minutes=30))
PACIFIC = timezone(timedelta(hours=-8))


def _shapes(moment: datetime) -> dict:
    """The six shapes one naive UTC instant reaches the helpers in."""
    aware = moment.replace(tzinfo=timezone.utc)
    return {
        "naive": moment,
        "aware UTC": aware,
        "aware +05:30": aware.astimezone(INDIA),
        "naive text": moment.isoformat(),
        "Z text": moment.isoformat() + "Z",
        "+05:30 text": aware.astimezone(INDIA).isoformat(),
    }


def _nows(moment: datetime) -> dict:
    aware = moment.replace(tzinfo=timezone.utc)
    return {
        "aware UTC": aware,
        "aware -08:00": aware.astimezone(PACIFIC),
        "naive": moment,
    }


STARTS = _shapes(START)
ENDS = {**_shapes(END), "none": None}
NOWS = _nows(NOW)


def _experiment(start, end):
    return SimpleNamespace(start_date=start, end_date=end)


def test_every_shape_of_the_dates_gives_the_same_days():
    """6 starts x 7 ends x 3 nows: 126 combinations, each 3 (the end is still
    ahead, or there is none)."""
    cases = list(itertools.product(STARTS.items(), ENDS.items(), NOWS.items()))
    assert len(cases) == 126
    wrong = [
        (s, e, n, answer)
        for (s, start), (e, end), (n, now) in cases
        if (answer := days_run(_experiment(start, end), now)) != 3
    ]
    assert wrong == [], f"{len(wrong)} of {len(cases)} combinations: {wrong[:4]}"


@pytest.mark.parametrize("ahead", [True, False], ids=["end_ahead", "end_passed"])
def test_run_until_is_naive_utc_for_every_shape(ahead):
    """The end once it is at or before now, otherwise now; always naive UTC."""
    end_at = NOW + H if ahead else NOW - H
    expected = NOW if ahead else end_at
    ends = {
        name: value
        for name, value in _shapes(end_at).items()
        if isinstance(value, datetime)
    }
    wrong = []
    for (e, end), (n, now) in itertools.product(ends.items(), NOWS.items()):
        answer = run_until(end, now)
        if answer != expected or answer.tzinfo is not None:
            wrong.append((e, n, answer))
    for n, now in NOWS.items():
        answer = run_until(None, now)
        if answer != NOW or answer.tzinfo is not None:
            wrong.append(("none", n, answer))
    assert wrong == []


def test_an_end_date_equal_to_now_is_the_end():
    for (n, now), (e, end) in itertools.product(NOWS.items(), _shapes(NOW).items()):
        if isinstance(end, datetime):
            assert run_until(end, now) == NOW, (n, e)
    assert days_run(_experiment(START, NOW), NOWS["aware UTC"]) == 3


@pytest.mark.parametrize(
    "start, end, expected",
    [
        (NOW + 2 * D, None, 0),
        (NOW + 2 * D, NOW + 16 * D, 0),
        (NOW - H, None, 0),
        (NOW - 45 * D, NOW - 10 * D, 35),
        (NOW - 45 * D, NOW - 10 * D - H, 34),
        (NOW - 3 * D + timedelta(minutes=1), NOW + 11 * D, 2),
    ],
    ids=[
        "start_ahead_no_end",
        "start_ahead_end_ahead",
        "first_day",
        "ended_35_days_after_start",
        "floored_not_rounded_at_the_end",
        "floored_not_rounded_at_now",
    ],
)
def test_the_days_at_the_edges(start, end, expected):
    for n, now in NOWS.items():
        assert days_run(_experiment(start, end), now) == expected, n


@pytest.mark.parametrize(
    "start, end",
    [
        (None, END),
        ("", None),
        ("not a date", END),
        (date(2026, 11, 17), END),
        (START, "not a date"),
        (START, date(2026, 12, 1)),
    ],
    ids=[
        "no_start",
        "empty_start",
        "unreadable_start",
        "start_a_date",
        "unreadable_end",
        "end_a_date",
    ],
)
def test_no_start_or_an_unreadable_date_is_none(start, end):
    assert days_run(_experiment(start, end), NOWS["aware UTC"]) is None


def test_under_a_frozen_clock_now_is_freezegun_s():
    with freeze_time(NOW.replace(tzinfo=timezone.utc)):
        now = datetime.now(timezone.utc)
        assert isinstance(now, FakeDatetime)
        for s, start in STARTS.items():
            assert days_run(_experiment(start, END), now) == 3, s


def test_neither_helper_reads_the_clock_itself():
    for helper in (run_until, days_run):
        now = inspect.signature(helper).parameters["now"]
        assert now.default is inspect.Parameter.empty, helper.__name__


def test_the_export_keeps_the_days_between_start_and_end_date():
    """An experiment three days into a fourteen-day schedule: the export's
    ``duration_days`` is 14.0, its scheduled length, where ``/results`` reads
    3. The clock is frozen, so an export that counted to now would read 3."""
    experiment = SimpleNamespace(
        id=uuid.uuid4(),
        name="Checkout",
        status=ExperimentStatus.ACTIVE,
        experiment_type=ExperimentType.A_B,
        start_date=START,
        end_date=END,
        variants=[],
    )
    with freeze_time(NOW.replace(tzinfo=timezone.utc)):
        row = ExportService(MagicMock())._experiment_to_row(experiment)
        assert days_run(experiment, datetime.now(timezone.utc)) == 3
    assert row.duration_days == 14.0
    experiment.end_date = None
    assert (
        ExportService(MagicMock())._experiment_to_row(experiment).duration_days is None
    )
