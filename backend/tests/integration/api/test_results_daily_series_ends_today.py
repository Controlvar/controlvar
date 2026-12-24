"""The daily series of a running experiment ends today.

``GET /api/v1/results/{experiment_id}/daily`` and
``GET /api/v1/experiments/{experiment_id}/daily-results`` list one day per UTC
day from the experiment's start to the UTC day of its end date once that is at
or before now, otherwise to today's. They used to run on to the end date's day
whenever one was set, so an experiment whose end date was still ahead listed
every day up to its scheduled end, each day after today with no assignments:
started three days before ``NOW`` with its end scheduled on its fourteenth
day, it listed 15 days where it had run on 4.

The experiments are written as the conversion-window world writes them
(``metric_window_world``) and read through the integration ``admin_client``,
which opens a fresh session per request, so the dates come back from the
database naive, as production reads them: a naive end compared with an aware
now would raise, and both routes would answer 500.

Every date is relative to ``NOW``, read under a frozen clock, or to the real
UTC now in the one unfrozen test, so none of them turns into a past date and
keeps passing for the wrong reason.
"""

from __future__ import annotations

import importlib
import os
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Dict, Iterator, List, Optional

import pytest
from freezegun import freeze_time

from backend.app.models.event import Event
from backend.app.models.experiment import ExperimentStatus
from backend.tests.integration import metric_window_world as mw

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

NOW = datetime(2026, 11, 20, 12, 0, 0)
H = timedelta(hours=1)
D = 24 * H
START = NOW - 3 * D
SCHEDULED_END = START + 14 * D
#: Read an hour after ``NOW``: on the fourth UTC day of the experiment.
READ = NOW + H
#: The UTC days from ``START``'s to ``READ``'s.
TO_TODAY = ["2026-11-17", "2026-11-18", "2026-11-19", "2026-11-20"]
ARMS = ("control", "treatment")
#: (label, variant, hours before NOW it was assigned); each purchases an hour
#: after, so two users of each variant are assigned and convert, one of each
#: on 2026-11-19 and one on 2026-11-20.
ASSIGNED = (
    ("u01", "control", 30),
    ("u03", "control", 2),
    ("u02", "treatment", 25),
    ("u04", "treatment", 10),
)


def _rows() -> tuple:
    rows = []
    for label, variant, before in ASSIGNED:
        assigned = NOW - mw.S - before * H
        rows.append(
            mw.Row(
                label,
                variant,
                (mw.Sent(assigned + H),),
                True,
                f"assigned {before} h before NOW",
                assigned=assigned,
            )
        )
    return tuple(rows)


Build = Callable[..., uuid.UUID]


@pytest.fixture
def build(db_session, admin_user) -> Iterator[Build]:
    """``build(start_date=..., end_date=..., status=...)`` writes an experiment
    and its users, and answers the experiment's id."""
    experiments = []

    def _build(
        start_date: Optional[datetime],
        end_date: Optional[datetime],
        status: ExperimentStatus = ExperimentStatus.ACTIVE,
    ) -> uuid.UUID:
        made = mw.build(
            db_session,
            admin_user.id,
            rows=_rows(),
            start_date=start_date,
            end_date=end_date,
            status=status,
            sequential_testing_enabled=False,
            bayesian_enabled=False,
        )
        experiments.append(made.experiment.id)
        return made.experiment.id

    yield _build
    mw.remove(db_session, experiments)


@pytest.fixture(autouse=True)
def _imported():
    # Importing statsmodels (and pandas) under a frozen clock does not finish.
    importlib.import_module("statsmodels.stats.power")


def _at(moment: datetime):
    return freeze_time(moment.replace(tzinfo=timezone.utc), real_asyncio=True)


def _ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def _days(client, experiment_id) -> Dict[str, List[str]]:
    """The days each answer lists: ``/daily``'s series and cumulative series
    of each variant, and ``/daily-results``."""
    daily = _ok(client.get(f"/api/v1/results/{experiment_id}/daily"))
    daily_results = _ok(
        client.get(f"/api/v1/experiments/{experiment_id}/daily-results")
    )
    days = {}
    for series in daily["series"]:
        arm = series["variant_name"]
        days[f"/daily {arm}"] = [p["date"] for p in series["values"]]
        days[f"/daily {arm} cumulative"] = [p["date"] for p in series["cumulative"]]
    days["/daily-results"] = [entry["date"] for entry in daily_results]
    # Every answer is there, so none passes by listing nothing.
    assert sorted(days) == sorted(
        ["/daily-results"]
        + [f"/daily {arm}" for arm in ARMS]
        + [f"/daily {arm} cumulative" for arm in ARMS]
    )
    return days


@pytest.mark.regression
@pytest.mark.parametrize("verbs", [(), ("pause",)], ids=["active", "paused"])
def test_the_daily_series_of_a_running_experiment_ends_today(
    admin_client, build, verbs
):
    """Started three days before ``NOW``, its end scheduled on its fourteenth
    day: the four days to today, where it listed 15, to 2026-12-01. Paused an
    hour before ``NOW``, the same four."""
    experiment_id = build(START, SCHEDULED_END)
    with _at(NOW - H):
        for verb in verbs:
            changed = _ok(
                admin_client.post(f"/api/v1/experiments/{experiment_id}/{verb}")
            )
            assert changed["status"] == "paused"

    with _at(READ):
        days = _days(admin_client, experiment_id)

    for answer, listed in days.items():
        assert listed == TO_TODAY, answer


@pytest.mark.regression
def test_the_daily_series_of_an_active_experiment_whose_end_date_has_passed_ends_on_that_day(
    admin_client, build
):
    """Still active 26 hours after its end date (the scheduler has not
    completed it): the days to the end date's, not to today's."""
    experiment_id = build(START, NOW - 26 * H)

    with _at(READ):
        days = _days(admin_client, experiment_id)

    for answer, listed in days.items():
        assert listed == TO_TODAY[:3], answer


def _stamped(db_session, experiment_id) -> List[datetime]:
    """When each of the experiment's events is stamped, naive UTC."""
    stamps = []
    query = db_session.query(Event.created_at).filter(
        Event.experiment_id == experiment_id
    )
    for (value,) in query:
        moment = value if isinstance(value, datetime) else datetime.fromisoformat(value)
        if moment.tzinfo is not None:
            moment = moment.astimezone(timezone.utc).replace(tzinfo=None)
        stamps.append(moment)
    return stamps


@pytest.mark.regression
def test_the_last_cumulative_day_is_today_and_holds_what_the_results_report(
    admin_client, build, db_session
):
    """The last day of the series is today's, and its running totals are the
    users ``/results`` reports, assigned and converting, so no day before
    today is taken for the last one. That holds while no event is stamped
    after now: none is here."""
    experiment_id = build(START, SCHEDULED_END)
    stamps = _stamped(db_session, experiment_id)
    assert stamps and max(stamps) < READ

    with _at(READ):
        daily = _ok(admin_client.get(f"/api/v1/results/{experiment_id}/daily"))
        daily_results = _ok(
            admin_client.get(f"/api/v1/experiments/{experiment_id}/daily-results")
        )
        results = _ok(
            admin_client.get(
                f"/api/v1/results/{experiment_id}", params={"use_cache": "false"}
            )
        )

    reported = {
        v["variant_name"]: (v["sample_size"], v["conversions"])
        for v in results["metrics"][0]["variants"]
    }
    assert reported == dict.fromkeys(ARMS, (2, 2))
    last = {s["variant_name"]: s["cumulative"][-1] for s in daily["series"]}
    assert {
        arm: (point["sample_size"], point["conversions"]) for arm, point in last.items()
    } == reported
    totals = dict.fromkeys(ARMS, (0, 0))
    for entry in daily_results:
        for v in entry["metrics"][0]["variants"]:
            assigned, converted = totals[v["variant_name"]]
            totals[v["variant_name"]] = (
                assigned + v["assignments"],
                converted + v["conversions"],
            )
    assert totals == reported
    assert {arm: point["date"] for arm, point in last.items()} == dict.fromkeys(
        ARMS, TO_TODAY[-1]
    )
    assert daily_results[-1]["date"] == TO_TODAY[-1]


@pytest.fixture
def local_time_zone(request):
    """Run the test with this process in the time zone ``request.param``."""
    zone = request.param
    previous = os.environ.get("TZ")
    os.environ["TZ"] = zone
    time.tzset()
    try:
        # The probe took: the process is not on UTC.
        assert time.localtime().tm_gmtoff != 0, zone
        yield zone
    finally:
        if previous is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = previous
        time.tzset()


@pytest.mark.regression
@pytest.mark.parametrize(
    "local_time_zone",
    ["Pacific/Pago_Pago", "Pacific/Kiritimati"],
    indirect=True,
)
def test_the_daily_series_ends_on_the_utc_today_whatever_the_process_time_zone(
    admin_client, build, local_time_zone
):
    """Not frozen: freezegun's now is UTC in every zone, so a frozen test
    cannot tell a local now from the UTC one. Started three days and four
    hours before the real UTC now, its end eleven days ahead: the last day is
    today's UTC day. A local naive now read as UTC lists yesterday as the
    last day at UTC-11 from 00:00 to 10:59 UTC, and tomorrow at UTC+14 from
    10:00 to 23:59 UTC, so one of the two zones fails at every hour."""
    utc_now = datetime.now(timezone.utc).replace(tzinfo=None)
    start = utc_now - 3 * D - 4 * H
    experiment_id = build(start, utc_now + 11 * D)

    today_before = datetime.now(timezone.utc).date()
    days = _days(admin_client, experiment_id)
    today_after = datetime.now(timezone.utc).date()

    for answer, listed in days.items():
        assert listed[0] == start.date().isoformat(), answer
        last = date.fromisoformat(listed[-1])
        # Today in UTC, read before or after the requests (they differ only
        # when the requests cross midnight UTC).
        assert last in (today_before, today_after), answer
        assert len(listed) == (last - start.date()).days + 1, answer
