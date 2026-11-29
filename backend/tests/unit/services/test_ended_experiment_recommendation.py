"""
The recommendation for an experiment that has ended with no assignments stored.

A completed or archived experiment assigns no more users. With no assignment
stored, because none were made or because they have been deleted, the results
answered ``CONTINUE_TESTING``, "No users have been assigned yet.": wait for
data that cannot come. ``AnalysisService.get_experiment_results`` now answers
``INCONCLUSIVE``, with a reason that says which status the experiment has and
that no assignments are stored.

The rule reads two things the computation already has: the status, and the
summary's ``total_users`` (the distinct users with a stored assignment). It
runs after ``_summarise_decision`` and before the sample-ratio rule, so
``/results``, the data export and the report, which all read this method, give
the same answer. It is not in ``_summarise_decision``, which the segment
results call as well: a segment with no member assigned keeps today's answer.
With no assignment the sample-ratio check is null, so the two rules never
meet.

Only the database is replaced, as in
``test_binomial_metric_result_characterisation.py``: the session answers the
experiment and each variant's assignment count, ``count_converting_users``
each variant's converting users, ``_experiment_totals`` the totals, and the
sample-ratio check is ``compute_srm`` on the same counts.

``ENDED_NO_ASSIGNMENTS_PINS`` pins the whole answer of the four ended cases per
engine version, and is registered in ``test_engine_versions_frozen.PIN_TABLES``.
The answer is new in 1.15.0, so that is its first key. Each case has one metric
or none, so the order of several metrics cannot move a digest. The rules for
an engine-changing change are ``test_engine_fingerprint.py``'s.
"""

import dataclasses
import hashlib
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

import pytest

from backend.app.core.stats_engine import ENGINE_VERSION
from backend.app.models.experiment import ExperimentStatus
from backend.app.services import analysis_service as analysis_module
from backend.app.services import segment_results as segment_module
from backend.app.services.analysis_service import AnalysisService
from backend.app.services.srm_service import compute_srm
from backend.tests.unit.services import (
    test_binomial_metric_result_characterisation as characterisation,
)

pytestmark = pytest.mark.unit

DRAFT = ExperimentStatus.DRAFT
ACTIVE = ExperimentStatus.ACTIVE
PAUSED = ExperimentStatus.PAUSED
COMPLETED = ExperimentStatus.COMPLETED
ARCHIVED = ExperimentStatus.ARCHIVED

COMPLETED_REASON = (
    "No assignments are stored for this completed experiment: none were made, "
    "or they have been deleted."
)
ARCHIVED_REASON = (
    "No assignments are stored for this archived experiment: none were made, "
    "or they have been deleted."
)
NO_USERS_YET = "No users have been assigned yet."
NO_METRICS_YET = "No metrics are defined for this experiment yet."

_EXPERIMENT = "e0d00000-0000-4000-8000-000000000009"
_CONTROL = "e0d00000-0000-4000-8000-000000000001"
_TREATMENT = "e0d00000-0000-4000-8000-000000000002"
_PURCHASE = "e0d00000-0000-4000-8000-000000000003"
_START = datetime(2026, 10, 1, tzinfo=timezone.utc)
_END = datetime(2026, 10, 29, tzinfo=timezone.utc)


@dataclasses.dataclass(frozen=True)
class _Counts:
    """Assignments and converting users per variant."""

    units: Dict[str, int]
    converted: Dict[str, int]


NONE = _Counts({_CONTROL: 0, _TREATMENT: 0}, {_CONTROL: 0, _TREATMENT: 0})
#: 10% in both variants at an even split: no difference, and the check passes.
FLAT = _Counts({_CONTROL: 5000, _TREATMENT: 5000}, {_CONTROL: 500, _TREATMENT: 500})
#: 6,000 and 4,000 on a 50/50 allocation: the sample-ratio check fails.
UNEVEN = _Counts({_CONTROL: 6000, _TREATMENT: 4000}, {_CONTROL: 600, _TREATMENT: 400})


def _experiment(status: ExperimentStatus, with_metric: bool = True) -> SimpleNamespace:
    """A 50/50 A/B experiment with one primary conversion metric, or none.
    One that has ended has an end date."""
    variants = [
        SimpleNamespace(
            id=_CONTROL, name="control", is_control=True, traffic_allocation=50
        ),
        SimpleNamespace(
            id=_TREATMENT, name="treatment", is_control=False, traffic_allocation=50
        ),
    ]
    metrics = [
        SimpleNamespace(
            id=_PURCHASE,
            name="Purchase",
            event_name="purchase",
            metric_type="conversion",
            is_primary=True,
            minimum_sample_size=100,
        )
    ]
    return SimpleNamespace(
        id=_EXPERIMENT,
        name="Checkout button",
        status=status,
        start_date=_START,
        end_date=_END if status in (COMPLETED, ARCHIVED) else None,
        variants=variants,
        metric_definitions=metrics if with_metric else [],
        optimization_type="fixed",
        confidence_level=0.95,
        correction_method="benjamini_hochberg",
    )


def _srm(experiment: Any, counts: _Counts) -> Optional[Dict[str, Any]]:
    """``sample_ratio_check`` for a fixed allocation, on these counts."""
    allocations = {str(v.id): v.traffic_allocation for v in experiment.variants}
    result = compute_srm(counts.units, allocations)
    return None if result is None else result.to_dict()


@pytest.fixture
def results(monkeypatch: pytest.MonkeyPatch):
    """``get_experiment_results`` as the export calls it, for a status and
    counts: the experiment and its answer, less ``computed_at`` and the two
    window keys (null: no metric here has a window)."""

    def run(
        status: ExperimentStatus, counts: _Counts, with_metric: bool = True
    ) -> Tuple[SimpleNamespace, Dict[str, Any]]:
        experiment = _experiment(status, with_metric)
        monkeypatch.setattr(
            analysis_module,
            "count_converting_users",
            lambda _db, _id, variant_id, _events: counts.converted[str(variant_id)],
        )
        monkeypatch.setattr(
            AnalysisService,
            "_experiment_totals",
            lambda self, _experiment: (sum(counts.units.values()), 0, 0),
        )
        monkeypatch.setattr(
            AnalysisService,
            "_sample_ratio_check",
            lambda self, the_experiment: _srm(the_experiment, counts),
        )
        service = AnalysisService(characterisation._FakeSession(experiment, counts))
        output = service.get_experiment_results(experiment.id, include_bayesian=False)
        output.pop("computed_at")
        return experiment, characterisation.pop_window_keys(output)

    return run


def _decision(summary: Dict[str, Any]) -> Tuple[str, str]:
    return summary["recommendation"], summary["recommendation_reason"]


def _engine_alone(experiment: Any, output: Dict[str, Any]) -> Dict[str, Any]:
    """What ``_summarise_decision`` answers for the same metrics."""
    return AnalysisService._summarise_decision(
        experiment, output["metrics"], output["sample_size_adequate"]
    )


_ENDED = pytest.mark.parametrize(
    "status, reason",
    [(COMPLETED, COMPLETED_REASON), (ARCHIVED, ARCHIVED_REASON)],
    ids=["completed", "archived"],
)


@pytest.mark.regression
@_ENDED
def test_an_ended_experiment_with_no_assignments_stored_is_inconclusive(
    results, status, reason
):
    """It was CONTINUE_TESTING, "No users have been assigned yet." Only the
    recommendation and its reason change: the winner fields and the totals
    are the engine's."""
    experiment, output = results(status, NONE)
    summary = output["summary"]
    assert _decision(summary) == ("INCONCLUSIVE", reason)
    assert _decision(_engine_alone(experiment, output)) == (
        "CONTINUE_TESTING",
        NO_USERS_YET,
    )
    assert output["srm"] is None
    assert summary == {
        "total_users": 0,
        "total_events": 0,
        "total_conversions": 0,
        "start_date": _START,
        "end_date": _END,
        "duration_days": 28,
        "has_winner": False,
        "winning_variant_id": None,
        "recommendation": "INCONCLUSIVE",
        "recommendation_reason": reason,
    }


@pytest.mark.regression
@_ENDED
def test_an_ended_experiment_with_no_metrics_and_no_assignments_is_inconclusive(
    results, status, reason
):
    """The rule reads the stored assignments, not a metric's sample sizes: with
    no metric the engine alone says "No metrics are defined for this
    experiment yet."."""
    experiment, output = results(status, NONE, with_metric=False)
    assert output["metrics"] == []
    assert _decision(_engine_alone(experiment, output)) == (
        "CONTINUE_TESTING",
        NO_METRICS_YET,
    )
    assert _decision(output["summary"]) == ("INCONCLUSIVE", reason)


def test_a_sample_ratio_failure_keeps_its_reason_and_a_flat_result_is_unchanged(
    results,
):
    """A completed experiment with assignments stored is never INCONCLUSIVE for
    want of them: at 6,000/4,000 the sample-ratio reason, as before; at
    5,000/5,000 with no difference, the engine's CONTINUE_TESTING."""
    _, uneven = results(COMPLETED, UNEVEN)
    assert uneven["srm"]["warning"] is True
    assert _decision(uneven["summary"]) == (
        "INCONCLUSIVE",
        "Sample-ratio mismatch: the observed assignment split does not match "
        f"the configured traffic allocation (p = {uneven['srm']['p_value']:.2g}), "
        "so these results cannot be trusted until the cause is found.",
    )

    experiment, flat = results(COMPLETED, FLAT)
    assert flat["srm"]["warning"] is False
    assert flat["summary"]["total_users"] == 10000
    assert _decision(flat["summary"]) == (
        "CONTINUE_TESTING",
        "No statistically significant difference on Purchase yet "
        "(10000 users assigned).",
    )
    engine = _engine_alone(experiment, flat)
    assert {key: flat["summary"][key] for key in engine} == engine


@pytest.mark.parametrize("status", [DRAFT, ACTIVE, PAUSED])
def test_an_experiment_that_has_not_ended_keeps_its_answer_with_no_assignments(
    results, status
):
    """A draft, running or paused experiment can still assign users."""
    experiment, output = results(status, NONE)
    assert _decision(output["summary"]) == ("CONTINUE_TESTING", NO_USERS_YET)
    engine = _engine_alone(experiment, output)
    assert {key: output["summary"][key] for key in engine} == engine


def test_a_running_experiment_s_flat_result_is_unchanged(results):
    experiment, output = results(ACTIVE, FLAT)
    engine = _engine_alone(experiment, output)
    assert {key: output["summary"][key] for key in engine} == engine
    assert engine == {
        "has_winner": False,
        "winning_variant_id": None,
        "recommendation": "CONTINUE_TESTING",
        "recommendation_reason": (
            "No statistically significant difference on Purchase yet "
            "(10000 users assigned)."
        ),
    }


class _SegmentQuery:
    """The two statements ``segment_results`` sends for a segment with no
    member assigned: the experiment, and the converting users' event pairs."""

    def __init__(self, experiment: Any) -> None:
        self._experiment = experiment

    def options(self, *_args: Any) -> "_SegmentQuery":
        return self

    def filter(self, *_clauses: Any) -> "_SegmentQuery":
        return self

    def first(self) -> Any:
        return self._experiment

    def distinct(self) -> "_SegmentQuery":
        return self

    def all(self) -> List[Any]:
        return []


class _SegmentSession:
    def __init__(self, experiment: Any) -> None:
        self._experiment = experiment

    def query(self, *_entities: Any) -> _SegmentQuery:
        return _SegmentQuery(self._experiment)


@pytest.mark.parametrize("status", [COMPLETED, ARCHIVED])
def test_a_segment_with_no_member_assigned_keeps_its_answer(monkeypatch, status):
    """The segment results call ``_summarise_decision`` too. For an ended
    experiment whose assignments are stored, a segment none of whose members
    was assigned still answers "No users have been assigned yet."."""
    experiment = _experiment(status)
    monkeypatch.setattr(
        segment_module,
        "resolve_population",
        lambda _db, _id, _segment: segment_module.Population(member_count=3),
    )
    monkeypatch.setattr(segment_module, "converting_user_ids", lambda *_a: set())
    # The whole experiment: 10,000 users, and a check that passes.
    monkeypatch.setattr(
        segment_module, "sample_ratio_check", lambda _db, _id: _srm(experiment, FLAT)
    )
    monkeypatch.setattr(segment_module, "experiment_users", lambda _db, _id: 10000)

    output = segment_module.segment_results(
        _SegmentSession(experiment), experiment.id, "segment"
    )

    assert output["experiment_users"] == 10000
    assert output["summary"]["total_users"] == 0
    assert output["srm"] is None
    assert _decision(output["summary"]) == ("CONTINUE_TESTING", NO_USERS_YET)


#: The pinned cases: (status, whether the experiment has its metric).
_PIN_CASES: Dict[str, Tuple[ExperimentStatus, bool]] = {
    "completed-one-metric": (COMPLETED, True),
    "completed-no-metrics": (COMPLETED, False),
    "archived-one-metric": (ARCHIVED, True),
    "archived-no-metrics": (ARCHIVED, False),
}

#: sha256 of the canonical answer (``characterisation._canonical``) of each
#: case with no assignments stored, per engine version, less ``computed_at``,
#: ``srm`` (null) and the window keys.  First answered in 1.15.0.  A frozen
#: version's entries are never edited, and no key is ever added under one.
ENDED_NO_ASSIGNMENTS_PINS: Dict[str, Dict[str, str]] = {
    "1.15.0": {
        "archived-no-metrics": "cedf70d4bc29a7a11696ec7c0215522add47d0bf8c5f9fa52620b361bf729f64",
        "archived-one-metric": "e856747f07ba12b58972c97e5dc211a426665cca9acdbc04a6479c3c4a749fb9",
        "completed-no-metrics": "d8d559c37d2c34a2eab6ad75151b57ef3ce37a677d7104d5e1ff74057e0e1dea",
        "completed-one-metric": "42c38e1a137b61e9efd20128093b4cdcccc4de47673bd638cda378b1ad109f3c",
    },
}


def _fingerprint(output: Dict[str, Any]) -> Tuple[str, str]:
    payload = json.dumps(
        characterisation._canonical(output), sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest(), payload


def test_every_version_pins_the_same_cases():
    assert all(
        set(pins) == set(_PIN_CASES) for pins in ENDED_NO_ASSIGNMENTS_PINS.values()
    )


@pytest.mark.parametrize("case", sorted(_PIN_CASES))
def test_the_answer_with_no_assignments_stored_is_pinned(results, case):
    assert ENGINE_VERSION in ENDED_NO_ASSIGNMENTS_PINS, (
        f"ENGINE_VERSION {ENGINE_VERSION} has no pinned answer for an ended "
        "experiment with no assignments stored; see this module's docstring."
    )
    status, with_metric = _PIN_CASES[case]
    _, output = results(status, NONE, with_metric=with_metric)
    assert output.pop("srm") is None
    actual, payload = _fingerprint(output)
    assert actual == ENDED_NO_ASSIGNMENTS_PINS[ENGINE_VERSION][case], (
        f"the answer for {case} changed: {actual}\n{payload}"
    )
