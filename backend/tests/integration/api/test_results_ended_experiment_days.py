"""An ended experiment's sequential analysis and Live snapshot count its days
to its end date (#2627), read through the database.

Completed, started 45 days before ``NOW`` and ended 10 days before, and read
a day after ``NOW``: 35 days, where both read 46. Its stored sequential
configuration expects 30 days and requires 8 users, which it has, so only the
duration rule can flag it: 46 days is more than 1.5 times 30, and 35 is not.

The experiment is written as the conversion-window world writes them
(``metric_window_world``) and read through the integration ``admin_client``,
which opens a fresh session per request, and the Live snapshot through
``ResultsStreamingService`` on a fresh session of its own, so the dates come
back from the database naive, as production reads them. A naive end compared
with an aware now raises inside ``days_run``, which answers None, and the
sequential analysis takes None as 0 days: the long-running risk would be
hidden, not wrong, so the test reads the number as well as the flag.
"""

from __future__ import annotations

import importlib
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterator

import pytest
from freezegun import freeze_time
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from backend.app.models.experiment import ExperimentStatus
from backend.app.services.results_streaming_service import ResultsStreamingService
from backend.tests.integration import metric_window_world as mw

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

NOW = datetime(2026, 11, 20, 12, 0, 0)
D = timedelta(days=1)
START = NOW - 45 * D
END = NOW - 10 * D
#: A day after ``NOW``: 46 days after the start, 11 after the end.
READ = NOW + D
#: Expected 30 days; the 8 users below are all it requires.
SEQUENTIAL_CONFIG = {
    "method": "msprt",
    "expected_duration_days": 30,
    "required_sample_size": 8,
}
#: Eight users assigned during the run, at ``mw.S`` plus n hours (between
#: ``START`` and ``END``); the first four purchase an hour after.
ROWS = tuple(
    mw.Row(
        f"u{n:02d}",
        "control" if n % 2 else "treatment",
        (mw.Sent(timedelta(hours=n + 1)),) if n <= 4 else (),
        n <= 4,
        "assigned during the run",
        assigned=timedelta(hours=n),
    )
    for n in range(1, 9)
)


@pytest.fixture
def ended(db_session, admin_user) -> Iterator[uuid.UUID]:
    """The completed experiment's id; its rows removed after."""
    made = mw.build(
        db_session,
        admin_user.id,
        rows=ROWS,
        start_date=START,
        end_date=END,
        status=ExperimentStatus.COMPLETED,
        sequential_testing_enabled=True,
        sequential_testing_config=SEQUENTIAL_CONFIG,
        bayesian_enabled=False,
    )
    yield made.experiment.id
    mw.remove(db_session, [made.experiment.id])


@pytest.fixture(autouse=True)
def _imported():
    # Importing statsmodels (and pandas) under a frozen clock does not finish.
    importlib.import_module("statsmodels.stats.power")


def _at(moment: datetime):
    return freeze_time(moment.replace(tzinfo=timezone.utc), real_asyncio=True)


def _ok(response) -> Dict[str, Any]:
    assert response.status_code == 200, response.text
    return response.json()


def _live(db_session, experiment_id: uuid.UUID) -> Dict[str, Any]:
    """The Live snapshot, computed on a fresh session as the stream does."""
    factory = sessionmaker(bind=db_session.get_bind())

    def session():
        fresh = factory()
        fresh.execute(text("SET search_path TO test_experimentation"))
        return fresh

    service = ResultsStreamingService(session)
    return service._snapshot(str(experiment_id), datetime.now(timezone.utc).isoformat())


@pytest.mark.regression
def test_an_ended_experiment_counts_its_days_to_its_end_date(
    admin_client, db_session, ended
):
    """``/results`` (and its alias) embed a sequential block reading 35 days,
    not at risk, the block ``/sequential`` serves; the Live snapshot reads 35,
    and so does the summary."""
    with _at(READ):
        results = _ok(
            admin_client.get(f"/api/v1/results/{ended}", params={"use_cache": "false"})
        )
        alias = _ok(admin_client.get(f"/api/v1/experiments/{ended}/results"))
        served = _ok(admin_client.get(f"/api/v1/results/{ended}/sequential"))
        live = _live(db_session, ended)

    block = results["sequential_testing"]
    risk = block["long_running_risk"]
    assert (risk["actual_duration_days"], block["at_risk"]) == (35, False)
    assert risk["is_at_risk"] is False
    assert risk["expected_duration_days"] == 30
    assert risk["recommendation"] == "Experiment is on track. No action needed."
    # The users the analysis read: what the slow-collection rule compares.
    assert block["confidence_sequence"]["sample_size"] == 8
    assert alias["sequential_testing"] == block
    assert served == block
    assert live["status"] == "completed"
    assert live["days_running"] == 35
    assert results["summary"]["duration_days"] == 35
