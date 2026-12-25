"""The Live snapshot's ``days_running`` and the sequential analysis's
``actual_duration_days`` stop at an ended experiment's end date (#2627).

Both counted from the start to now whatever the end date, so an experiment
that had ended kept counting. The demo data's completed experiment, started
45 days before it was seeded and ended 10 days before, read 45 days on the
Live tab beside a summary of 35; from the next day the sequential analysis
read 46 of its 30 expected days, more than 1.5 times, and reported a finished
experiment as at risk of running long. Both now count as
``summary.duration_days`` does (``days_run``): to now, or to the end date once
it has passed; while the start is still ahead, 0; without a start, None on the
Live snapshot and 0 in the sequential analysis.

The two functions run for real under a frozen clock. Only the database reads
are stubbed: the experiment, and the counts the sequential analysis reads,
6,000 users, more than half of the default required sample of 10,000, so the
slow-collection rule flags neither answer and only the duration decides.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Dict, Optional
from unittest.mock import MagicMock, patch

import pytest
from freezegun import freeze_time

from backend.app.api.v1.endpoints import results as results_endpoints
from backend.app.services.analysis_service import days_run
from backend.app.services.results_streaming_service import ResultsStreamingService

pytestmark = pytest.mark.unit

D = timedelta(days=1)
#: When the demo data was seeded: naive UTC, as the database stores dates.
SEEDED = datetime(2026, 11, 20, 12, 0, 0)
START = SEEDED - 45 * D
END = SEEDED - 10 * D
#: A day after the seeding: 46 days after the start, 11 after the end.
READ = SEEDED + D
#: (control converted, control users, treatment converted, treatment users).
COUNTS = (300, 3000, 330, 3000)

#: The two forms a date reaches the functions in: naive from the database,
#: aware from the root client and older paths.
SHAPES = {
    "naive": lambda moment: moment,
    "aware": lambda moment: moment.replace(tzinfo=timezone.utc),
}


def _experiment(
    start: Optional[datetime], end: Optional[datetime], status: str
) -> SimpleNamespace:
    return SimpleNamespace(
        id="ended-experiment",
        status=status,
        start_date=start,
        end_date=end,
        variants=[],
        metric_definitions=[],
        sequential_testing_enabled=True,
        sequential_testing_method=None,
        sequential_testing_config=None,
    )


def _live(experiment: SimpleNamespace) -> Dict[str, Any]:
    """``_compute_snapshot`` on *experiment*, its variant counts stubbed."""
    db = MagicMock()
    db.query.return_value.options.return_value.filter.return_value.first.return_value = experiment
    service = ResultsStreamingService(MagicMock(return_value=db))
    with patch.object(
        ResultsStreamingService,
        "_compute_variant_results",
        return_value=(None, "proportion", []),
    ):
        return service._compute_snapshot(
            experiment.id, db, datetime.now(timezone.utc).isoformat()
        )


def _sequential(experiment: SimpleNamespace) -> Dict[str, Any]:
    """``_compute_sequential_response`` on *experiment*, on ``COUNTS``."""
    with (
        patch.object(results_endpoints, "_get_sequential_data", return_value=COUNTS),
        patch.object(results_endpoints, "_sequential_metric", return_value=None),
    ):
        response = results_endpoints._compute_sequential_response(
            experiment, MagicMock(), None
        )
    return response.model_dump(mode="json")


def _at(moment: datetime):
    return freeze_time(moment.replace(tzinfo=timezone.utc))


@pytest.mark.regression
@pytest.mark.parametrize("shape", SHAPES)
def test_the_live_days_of_an_ended_experiment_stop_at_its_end_date(shape):
    """35, the days from its start to its end, where it read 46."""
    made = SHAPES[shape]
    experiment = _experiment(made(START), made(END), "completed")

    with _at(READ):
        snapshot = _live(experiment)

    assert snapshot["days_running"] == 35


@pytest.mark.regression
@pytest.mark.parametrize("shape", SHAPES)
def test_an_ended_experiment_is_not_at_risk_of_running_long(shape):
    """35 of 30 expected days is not more than 1.5 times: not at risk, on
    track. It read 46 of 30, a risk ratio of 1.53, at risk, "exceeded 1.5x"."""
    made = SHAPES[shape]
    experiment = _experiment(made(START), made(END), "completed")

    with _at(READ):
        body = _sequential(experiment)

    risk = body["long_running_risk"]
    assert (body["at_risk"], risk["is_at_risk"], risk["actual_duration_days"]) == (
        False,
        False,
        35,
    )
    assert risk["risk_ratio"] == pytest.approx(35 / 30)
    assert risk["expected_duration_days"] == 30
    assert risk["recommendation"] == "Experiment is on track. No action needed."
    assert body["recommended_action"] == "continue"


@pytest.mark.regression
@pytest.mark.parametrize(
    "start, end, live, sequential",
    [
        (READ - 10 * D, READ + 4 * D, 10, 10),
        (READ - 10 * D, None, 10, 10),
        (READ - 10 * D, READ - 2 * D, 8, 8),
        (READ - 10 * D, READ, 10, 10),
        (READ + 2 * D, READ + 16 * D, 0, 0),
        (READ + 2 * D, None, 0, 0),
        (None, None, None, 0),
    ],
    ids=[
        "end_ahead",
        "no_end",
        "end_passed",
        "end_now",
        "start_ahead",
        "start_ahead_no_end",
        "no_start",
    ],
)
def test_both_count_the_days_as_the_summary_does(start, end, live, sequential):
    """An active experiment: to now while its end date is ahead or absent, to
    the end date once it has passed (8, where both read 10), 0 while its start
    is ahead; without a start, None on the Live snapshot and 0 in the
    sequential analysis. Each is the summary's own count."""
    experiment = _experiment(start, end, "active")

    with _at(READ):
        snapshot = _live(experiment)
        body = _sequential(experiment)
        summary = days_run(experiment, datetime.now(timezone.utc))

    assert snapshot["days_running"] == live == summary
    assert body["long_running_risk"]["actual_duration_days"] == sequential
