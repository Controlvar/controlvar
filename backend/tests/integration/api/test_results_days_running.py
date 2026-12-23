"""An experiment's ``summary.duration_days`` counts the days it has run.

``GET /api/v1/results/{experiment_id}`` and a saved segment's results answer
the whole days from the start date to now, or to the end date once that has
passed, and 0 while the start date is still ahead. They used to count to the
end date whenever one was set, so an experiment whose end date was still ahead
read its scheduled length: started three days before ``NOW`` with its end
scheduled on its fourteenth day, it read 14 where it had run 3; and a start
still ahead with no end date read a negative number.

The experiments are written as the conversion-window world writes them
(``metric_window_world``) and read through the integration ``admin_client``,
which opens a fresh session per request, so the dates come back from the
database naive, as production reads them: a naive end compared with an aware
now would raise, and the summary would quietly read ``None``.

Every date is relative to ``NOW``, read under a frozen clock, or to the real
UTC now in the one unfrozen test, so none of them turns into a past date and
keeps passing for the wrong reason.
"""

from __future__ import annotations

import importlib
import os
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterator, Optional, Tuple

import pytest
from freezegun import freeze_time

from backend.app.models.experiment import ExperimentStatus
from backend.app.models.segment import Segment, SegmentKind, SegmentMember
from backend.tests.integration import metric_window_world as mw

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

NOW = datetime(2026, 11, 20, 12, 0, 0)
H = timedelta(hours=1)
D = 24 * H
START = NOW - 3 * D
SCHEDULED_END = START + 14 * D
#: Read an hour after ``NOW``: three whole days and an hour after ``START``.
READ = NOW + H
#: (label, variant, hours before NOW it was assigned); each purchases an hour
#: after.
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


Build = Callable[..., Tuple[uuid.UUID, uuid.UUID]]


@pytest.fixture
def build(db_session, admin_user) -> Iterator[Build]:
    """``build(start_date=..., end_date=..., status=...)`` writes an experiment
    and its users, and a saved segment holding all of them; it answers the
    experiment's id and the segment's."""
    experiments, segments = [], []

    def _build(
        start_date: Optional[datetime],
        end_date: Optional[datetime],
        status: ExperimentStatus = ExperimentStatus.ACTIVE,
    ) -> Tuple[uuid.UUID, uuid.UUID]:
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
        segment = Segment(
            name=f"Days running {uuid.uuid4().hex[:8]}",
            kind=SegmentKind.ID_LIST.value,
            owner_id=admin_user.id,
        )
        db_session.add(segment)
        db_session.flush()
        segments.append(segment.id)
        for user_id in made.user.values():
            db_session.add(SegmentMember(segment_id=segment.id, member_id=user_id))
        db_session.commit()
        return made.experiment.id, segment.id

    yield _build
    db_session.rollback()
    for segment_id in segments:
        db_session.query(SegmentMember).filter(
            SegmentMember.segment_id == segment_id
        ).delete(synchronize_session=False)
        db_session.query(Segment).filter(Segment.id == segment_id).delete(
            synchronize_session=False
        )
    db_session.commit()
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


def _durations(client, experiment_id, segment_id) -> Tuple[int, int]:
    """``summary.duration_days`` from ``/results`` (computed now, not cached)
    and from the saved segment's results."""
    results = _ok(
        client.get(f"/api/v1/results/{experiment_id}", params={"use_cache": "false"})
    )
    segment = _ok(client.get(f"/api/v1/results/{experiment_id}/segments/{segment_id}"))
    return results["summary"]["duration_days"], segment["summary"]["duration_days"]


@pytest.mark.regression
@pytest.mark.parametrize("verbs", [(), ("pause",)], ids=["active", "paused"])
def test_a_running_experiment_with_a_scheduled_end_reads_the_days_it_has_run(
    admin_client, build, verbs
):
    """Started three days before ``NOW``, its end scheduled on its fourteenth
    day: 3, where it read 14. Paused an hour before ``NOW``, its paused time
    counts (without it, 2)."""
    experiment_id, segment_id = build(START, SCHEDULED_END)
    with _at(NOW - H):
        for verb in verbs:
            _ok(admin_client.post(f"/api/v1/experiments/{experiment_id}/{verb}"))

    with _at(READ):
        results, segment = _durations(admin_client, experiment_id, segment_id)

    assert results == 3
    assert segment == 3


@pytest.mark.regression
def test_an_experiment_with_no_end_date_reads_the_days_to_now(admin_client, build):
    experiment_id, segment_id = build(START, None)

    with _at(READ):
        results, segment = _durations(admin_client, experiment_id, segment_id)

    assert results == 3
    assert segment == 3


@pytest.mark.regression
def test_a_completed_experiment_reads_the_days_to_its_end_date(admin_client, build):
    """Completed at ``NOW`` and read two days later: still 3."""
    experiment_id, segment_id = build(START, SCHEDULED_END)
    with _at(NOW):
        completed = _ok(
            admin_client.post(f"/api/v1/experiments/{experiment_id}/complete")
        )
    assert completed["status"] == "completed"

    with _at(NOW + 49 * H):
        results, segment = _durations(admin_client, experiment_id, segment_id)

    assert results == 3
    assert segment == 3


@pytest.mark.regression
def test_an_active_experiment_whose_end_date_has_passed_reads_to_its_end_date(
    admin_client, build
):
    """Still active 26 hours after its end date (the scheduler has not
    completed it): the days to the end date, 1, not to now."""
    experiment_id, segment_id = build(START, NOW - 26 * H)

    with _at(READ):
        results, segment = _durations(admin_client, experiment_id, segment_id)

    assert results == 1
    assert segment == 1


@pytest.mark.regression
@pytest.mark.parametrize("ends", [True, False], ids=["end_date", "no_end_date"])
def test_a_start_date_still_ahead_reads_0(admin_client, build, ends):
    """A draft scheduled to start in two days reads 0. It read its scheduled
    length, 14, with an end date, and -2 without one."""
    start = NOW + 2 * D
    experiment_id, segment_id = build(
        start, start + 14 * D if ends else None, status=ExperimentStatus.DRAFT
    )

    with _at(READ):
        results, segment = _durations(admin_client, experiment_id, segment_id)

    assert results == 0
    assert segment == 0


@pytest.mark.regression
@pytest.mark.parametrize(
    "end_date", [SCHEDULED_END, None], ids=["end_date_ahead", "no_end_date"]
)
def test_an_experiment_archived_while_running_by_an_earlier_version_reads_to_now(
    admin_client, build, end_date
):
    """Archived while it ran by a version that kept its scheduled end date
    (the row is written as such): the days to now, 3, until that date."""
    experiment_id, segment_id = build(START, end_date, status=ExperimentStatus.ARCHIVED)

    with _at(READ):
        results, segment = _durations(admin_client, experiment_id, segment_id)

    assert results == 3
    assert segment == 3


@pytest.mark.regression
def test_the_days_are_floored(admin_client, build):
    """A minute short of three days is 2, not 3."""
    start = READ - 3 * D + timedelta(minutes=1)
    experiment_id, segment_id = build(start, start + 14 * D)

    with _at(READ):
        results, segment = _durations(admin_client, experiment_id, segment_id)

    assert results == 2
    assert segment == 2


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
def test_now_is_the_utc_now_whatever_the_process_time_zone(
    admin_client, build, local_time_zone
):
    """Not frozen: freezegun's now is UTC in every zone, so a frozen test
    cannot tell a local now from the UTC one. Started three days and four
    hours before the real UTC now, its end eleven days ahead: 3. A local
    naive now read as UTC is eleven hours early at UTC-11 (2)."""
    utc_now = datetime.now(timezone.utc).replace(tzinfo=None)
    start = utc_now - 3 * D - 4 * H
    experiment_id, segment_id = build(start, utc_now + 11 * D)

    results, segment = _durations(admin_client, experiment_id, segment_id)

    assert results == 3
    assert segment == 3
