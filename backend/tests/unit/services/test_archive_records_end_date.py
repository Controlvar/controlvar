"""Archiving a running experiment records its end date.

``ExperimentService.archive_experiment`` ends an ACTIVE or PAUSED experiment:
its ``end_date`` becomes the moment it is archived, as completing it does,
replacing a scheduled one. Before, archiving kept the end date it had, so an
experiment archived on its third day with an end scheduled on its fourteenth
read as one that ran fourteen days, and unarchive refused it until that day
had passed; one archived with no end date could never come back. A draft and
a completed experiment keep their dates.

No database: the service runs on a MagicMock session, and the clock is frozen
on the third day.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from freezegun import freeze_time

from backend.app.models.experiment import ExperimentStatus
from backend.app.services.experiment_service import (
    ExperimentService,
    unarchive_refusal,
)

pytestmark = [pytest.mark.unit]

DAY = timedelta(days=1)
#: Naive UTC, as the date columns store it.
START = datetime(2026, 12, 1, 9, 0, 0)
SCHEDULED_END = START + 14 * DAY
#: The third day, as the service's clock reads it.
ARCHIVED_AT = datetime(2026, 12, 4, 9, 30, 0, tzinfo=timezone.utc)

RUNNING = [ExperimentStatus.ACTIVE, ExperimentStatus.PAUSED]


def _experiment(status, start=START, end=SCHEDULED_END):
    return SimpleNamespace(
        status=status, start_date=start, end_date=end, id=None, name="archive"
    )


@pytest.fixture
def service(monkeypatch):
    monkeypatch.setattr(ExperimentService, "_experiment_to_dict", lambda self, e: {})
    return ExperimentService(MagicMock())


@pytest.mark.regression
@pytest.mark.parametrize(
    "end", [SCHEDULED_END, None], ids=["scheduled end on day 14", "no end date"]
)
@pytest.mark.parametrize("status", RUNNING, ids=lambda s: s.value)
def test_archiving_a_running_experiment_records_its_end_date(service, status, end):
    experiment = _experiment(status, end=end)

    with freeze_time(ARCHIVED_AT):
        service.archive_experiment(experiment)
        assert experiment.status == ExperimentStatus.ARCHIVED
        assert experiment.end_date == ARCHIVED_AT
        assert unarchive_refusal(experiment, datetime.now(timezone.utc)) is None
        service.unarchive_experiment(experiment)

    assert experiment.status == ExperimentStatus.COMPLETED
    assert (experiment.start_date, experiment.end_date) == (START, ARCHIVED_AT)
    assert service.db.commit.call_count == 2


@pytest.mark.regression
@pytest.mark.parametrize("status", RUNNING, ids=lambda s: s.value)
def test_a_start_date_still_ahead_is_moved_before_the_end_date(service, status):
    """As completing does (#974): an experiment an earlier version started by
    hand before its scheduled start can hold a start date after now, and the
    row refuses an end date that is not after its start date."""
    experiment = _experiment(status, start=datetime(2026, 12, 5, 9, 0, 0))

    with freeze_time(ARCHIVED_AT):
        service.archive_experiment(experiment)

    assert experiment.status == ExperimentStatus.ARCHIVED
    assert experiment.end_date == ARCHIVED_AT
    assert experiment.start_date == ARCHIVED_AT - timedelta(microseconds=1)


#: status -> (start_date, end_date), each a date the status can hold on day 3.
KEPT = {
    ExperimentStatus.DRAFT: (START + 5 * DAY, START + 19 * DAY),
    ExperimentStatus.COMPLETED: (START, START + 2 * DAY),
}


@pytest.mark.parametrize("status", list(KEPT), ids=lambda s: s.value)
def test_a_draft_or_a_completed_experiment_keeps_its_dates(service, status):
    """A draft never ran, and a completed experiment has already ended."""
    start, end = KEPT[status]
    experiment = _experiment(status, start=start, end=end)

    with freeze_time(ARCHIVED_AT):
        service.archive_experiment(experiment)

    assert experiment.status == ExperimentStatus.ARCHIVED
    assert (experiment.start_date, experiment.end_date) == (start, end)
