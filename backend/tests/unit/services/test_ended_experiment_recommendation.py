"""
The recommendation for an experiment that has ended.

A completed or archived experiment assigns no more users, so more data will
not come. The results still answered ``CONTINUE_TESTING`` for one in three
cases: with no assignment stored ("No users have been assigned yet."), with
no significant difference ("... yet (N users assigned)."), and with a
significantly better variant before every variant reached the minimum sample
size ("... so keep the experiment running before shipping."). Each now answers
``INCONCLUSIVE``, with a reason of its own:

* no assignment stored, because none were made or because they have been
  deleted: "No assignments are stored for this completed experiment: none
  were made, or they have been deleted." ("archived" for an archived one);
* no significant difference: "No statistically significant difference on
  <metric> (<N> users assigned), and this experiment has ended. Clone it to
  test again.";
* a winner below the minimum: the winner's sentence, unchanged, then "This
  experiment ended before every variant reached the minimum sample size, so
  this result is not enough to ship on. Clone it to test again."
  ``has_winner`` and ``winning_variant_id`` still name the winner.

The rule reads what the computation already has: the status, the summary's
``total_users`` (the distinct users with a stored assignment), its
recommendation and ``has_winner``, and the primary metric's result. No reason
string is read: the winner's sentence comes from ``_winner_sentence``, which
``_summarise_decision`` calls too. The rule runs after ``_summarise_decision``
and before the sample-ratio rule, so ``/results``, the data export and the
report, which all read this method, give the same answer, and a failed
sample-ratio check keeps its own reason. It is not in ``_summarise_decision``,
which the segment results call as well, so a segment's answer is unchanged.

Only the database is replaced, as in
``test_binomial_metric_result_characterisation.py``: the session answers the
experiment and each variant's assignment count, ``count_converting_users``
each variant's converting users, ``_experiment_totals`` the totals, and the
sample-ratio check is ``compute_srm`` on the same counts.

``ENDED_EXPERIMENT_PINS`` pins the whole answer of eight ended cases per engine
version, and is registered in ``test_engine_versions_frozen.PIN_TABLES``. The
answer is new in 1.22.0, so that is its first key. Each case has one metric or
none, so the order of several metrics cannot move a digest. The rules for an
engine-changing change are ``test_engine_fingerprint.py``'s.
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
#: Said after the winner's sentence once the experiment has ended.
ENDED_BELOW_MINIMUM = (
    "This experiment ended before every variant reached the minimum sample "
    "size, so this result is not enough to ship on. Clone it to test again."
)
#: Said after the winner's sentence while the experiment can still run.
RUNNING_BELOW_MINIMUM = (
    "Not every variant has reached the minimum sample size yet, so keep the "
    "experiment running before shipping."
)
NO_USERS_YET = "No users have been assigned yet."
NO_METRICS_YET = "No metrics are defined for this experiment yet."


def flat_reason(metric: str, assigned: int) -> str:
    """The reason for an ended experiment with no significant difference."""
    return (
        f"No statistically significant difference on {metric} ({assigned} users "
        "assigned), and this experiment has ended. Clone it to test again."
    )


_EXPERIMENT = "e0d00000-0000-4000-8000-000000000009"
_CONTROL = "e0d00000-0000-4000-8000-000000000001"
_TREATMENT = "e0d00000-0000-4000-8000-000000000002"
_PURCHASE = "e0d00000-0000-4000-8000-000000000003"
_REFUND = "e0d00000-0000-4000-8000-000000000004"
_START = datetime(2026, 10, 1, tzinfo=timezone.utc)
_END = datetime(2026, 10, 29, tzinfo=timezone.utc)


@dataclasses.dataclass(frozen=True)
class _Counts:
    """Assignments and converting users per variant."""

    units: Dict[str, int]
    converted: Dict[str, int]


def _counts(control: Tuple[int, int], treatment: Tuple[int, int]) -> _Counts:
    """(assigned, converted) for the control and the treatment."""
    return _Counts(
        {_CONTROL: control[0], _TREATMENT: treatment[0]},
        {_CONTROL: control[1], _TREATMENT: treatment[1]},
    )


NONE = _counts((0, 0), (0, 0))
#: 10% in both variants at an even split: no difference, and the check passes.
FLAT = _counts((5000, 500), (5000, 500))
#: 6,000 and 4,000 on a 50/50 allocation: the sample-ratio check fails.
UNEVEN = _counts((6000, 600), (4000, 400))
#: 90 users a variant, under the minimum of 100: the treatment converts more.
BELOW_MINIMUM_UP = _counts((90, 10), (90, 40))
#: The same, the treatment converting less (the good direction for a refund).
BELOW_MINIMUM_DOWN = _counts((90, 40), (90, 10))
#: Above the minimum: the treatment significantly better, and worse.
SHIP = _counts((5000, 500), (5000, 600))
KEEP = _counts((5000, 600), (5000, 500))


def _metric(kind: str) -> SimpleNamespace:
    """The primary conversion metric: "purchase" (higher is better) or
    "refund" (lower is better), each with a minimum of 100 users a variant."""
    if kind == "purchase":
        return SimpleNamespace(
            id=_PURCHASE,
            name="Purchase",
            event_name="purchase",
            metric_type="conversion",
            is_primary=True,
            minimum_sample_size=100,
        )
    assert kind == "refund", kind
    return SimpleNamespace(
        id=_REFUND,
        name="Refund",
        event_name="refund",
        metric_type="conversion",
        is_primary=True,
        minimum_sample_size=100,
        lower_is_better=True,
    )


def _experiment(
    status: ExperimentStatus, metric: Optional[str] = "purchase"
) -> SimpleNamespace:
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
    return SimpleNamespace(
        id=_EXPERIMENT,
        name="Checkout button",
        status=status,
        start_date=_START,
        end_date=_END if status in (COMPLETED, ARCHIVED) else None,
        variants=variants,
        metric_definitions=[] if metric is None else [_metric(metric)],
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
    """``get_experiment_results`` as the export calls it, for a status, counts
    and a metric: the experiment and its answer, less ``computed_at`` and the
    two window keys (null: no metric here has a window)."""

    def run(
        status: ExperimentStatus, counts: _Counts, metric: Optional[str] = "purchase"
    ) -> Tuple[SimpleNamespace, Dict[str, Any]]:
        experiment = _experiment(status, metric)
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


def _assigned(output: Dict[str, Any]) -> int:
    """The primary metric's users, as the flat sentence counts them."""
    return sum(v["sample_size"] for v in output["metrics"][0]["variants"])


def _treatment(output: Dict[str, Any]) -> Dict[str, Any]:
    return next(v for v in output["metrics"][0]["variants"] if not v["is_control"])


def _winner_sentence(output: Dict[str, Any]) -> str:
    """The treatment's sentence, its figures read from the engine's output."""
    treatment = _treatment(output)
    pct = treatment["relative_improvement_pct"]
    p = treatment["adjusted_p_value"]
    if p is None:
        p = treatment["p_value"]
    metric = output["metrics"][0]["metric_name"]
    if output["metrics"][0]["lower_is_better"]:
        return (
            f"treatment shows {abs(pct):.1f}% improvement on {metric} (p={p:.4f}): "
            f"it fell by {abs(pct):.1f}%, and lower is better for this metric."
        )
    return f"treatment shows {pct:.1f}% improvement on {metric} (p={p:.4f})."


_ENDED = pytest.mark.parametrize(
    "status, reason",
    [(COMPLETED, COMPLETED_REASON), (ARCHIVED, ARCHIVED_REASON)],
    ids=["completed", "archived"],
)
_ENDED_STATUS = pytest.mark.parametrize(
    "status", [COMPLETED, ARCHIVED], ids=["completed", "archived"]
)
_BELOW_MINIMUM = pytest.mark.parametrize(
    "counts, metric",
    [(BELOW_MINIMUM_UP, "purchase"), (BELOW_MINIMUM_DOWN, "refund")],
    ids=["higher-is-better", "lower-is-better"],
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
    experiment, output = results(status, NONE, metric=None)
    assert output["metrics"] == []
    assert _decision(_engine_alone(experiment, output)) == (
        "CONTINUE_TESTING",
        NO_METRICS_YET,
    )
    assert _decision(output["summary"]) == ("INCONCLUSIVE", reason)


@_ENDED_STATUS
def test_an_ended_experiment_with_assignments_and_no_metric_keeps_its_answer(
    results, status
):
    """Not one of the three cases: with users stored and no metric, the answer
    stays "No metrics are defined for this experiment yet.", and the rule
    reads no metric result that is not there."""
    experiment, output = results(status, FLAT, metric=None)
    assert output["metrics"] == []
    assert output["summary"]["total_users"] == 10000
    engine = _engine_alone(experiment, output)
    assert {key: output["summary"][key] for key in engine} == engine
    assert _decision(output["summary"]) == ("CONTINUE_TESTING", NO_METRICS_YET)


@pytest.mark.regression
@_ENDED_STATUS
def test_an_ended_experiment_with_no_significant_difference_is_inconclusive(
    results, status
):
    """It was CONTINUE_TESTING, "No statistically significant difference on
    Purchase yet (10000 users assigned).": there is no "yet" once it ended."""
    experiment, output = results(status, FLAT)
    assert _assigned(output) == 10000
    assert _decision(_engine_alone(experiment, output)) == (
        "CONTINUE_TESTING",
        "No statistically significant difference on Purchase yet "
        "(10000 users assigned).",
    )
    summary = output["summary"]
    assert _decision(summary) == ("INCONCLUSIVE", flat_reason("Purchase", 10000))
    assert summary["has_winner"] is False
    assert summary["winning_variant_id"] is None


@pytest.mark.regression
@_ENDED_STATUS
@_BELOW_MINIMUM
def test_an_ended_experiment_with_a_winner_below_the_minimum_is_inconclusive(
    results, status, counts, metric
):
    """It was CONTINUE_TESTING with the winner's sentence and "keep the
    experiment running before shipping". The winner's sentence stays, the
    ended one follows it, and the winner is still named."""
    experiment, output = results(status, counts, metric)
    assert output["sample_size_adequate"] is False
    winner = _winner_sentence(output)
    assert _decision(_engine_alone(experiment, output)) == (
        "CONTINUE_TESTING",
        f"{winner} {RUNNING_BELOW_MINIMUM}",
    )
    summary = output["summary"]
    assert _decision(summary) == ("INCONCLUSIVE", f"{winner} {ENDED_BELOW_MINIMUM}")
    assert summary["has_winner"] is True
    assert summary["winning_variant_id"] == _TREATMENT


def test_a_sample_ratio_failure_keeps_its_reason_and_a_flat_result_gets_its_own(
    results,
):
    """A completed experiment's failed sample-ratio check gives the check's
    reason, never the flat one; a flat result with assignments stored gives
    the flat reason, never the one for no assignments."""
    _, uneven = results(COMPLETED, UNEVEN)
    assert uneven["srm"]["warning"] is True
    assert _decision(uneven["summary"]) == (
        "INCONCLUSIVE",
        "Sample-ratio mismatch: the observed assignment split does not match "
        f"the configured traffic allocation (p = {uneven['srm']['p_value']:.2g}), "
        "so these results cannot be trusted until the cause is found.",
    )

    _, flat = results(COMPLETED, FLAT)
    assert flat["srm"]["warning"] is False
    assert flat["summary"]["total_users"] == 10000
    assert _decision(flat["summary"]) == (
        "INCONCLUSIVE",
        flat_reason("Purchase", _assigned(flat)),
    )


@pytest.mark.parametrize("status", [DRAFT, ACTIVE, PAUSED])
def test_an_experiment_that_has_not_ended_keeps_its_answer_with_no_assignments(
    results, status
):
    """A draft, running or paused experiment can still assign users."""
    experiment, output = results(status, NONE)
    assert _decision(output["summary"]) == ("CONTINUE_TESTING", NO_USERS_YET)
    engine = _engine_alone(experiment, output)
    assert {key: output["summary"][key] for key in engine} == engine


@pytest.mark.parametrize("status", [ACTIVE, PAUSED])
@pytest.mark.parametrize(
    "counts, metric",
    [
        (FLAT, "purchase"),
        (BELOW_MINIMUM_UP, "purchase"),
        (BELOW_MINIMUM_DOWN, "refund"),
    ],
    ids=["flat", "below-minimum-higher-is-better", "below-minimum-lower-is-better"],
)
def test_an_experiment_that_has_not_ended_keeps_its_answer(
    results, status, counts, metric
):
    """A running or paused experiment keeps ``_summarise_decision``'s
    answer, byte for byte."""
    experiment, output = results(status, counts, metric)
    engine = _engine_alone(experiment, output)
    assert engine["recommendation"] == "CONTINUE_TESTING"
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


@pytest.mark.parametrize(
    "counts, recommendation",
    [(SHIP, "SHIP_VARIANT"), (KEEP, "KEEP_CONTROL")],
    ids=["ship", "keep-control"],
)
def test_a_decided_ended_experiment_keeps_its_answer(results, counts, recommendation):
    """A significant answer above the minimum is the engine's, and the same
    as the running experiment's for the same counts."""
    experiment, completed = results(COMPLETED, counts)
    engine = _engine_alone(experiment, completed)
    assert {key: completed["summary"][key] for key in engine} == engine
    _, active = results(ACTIVE, counts)
    assert {key: active["summary"][key] for key in engine} == engine
    if recommendation == "SHIP_VARIANT":
        expected = _winner_sentence(completed)
    else:
        expected = "Every treatment is significantly worse than control on Purchase."
    assert _decision(completed["summary"]) == (recommendation, expected)


class _SegmentQuery:
    """The statements ``segment_results`` sends: the experiment, the members'
    events (none here), and the converting users' event pairs (none)."""

    def __init__(self, experiment: Any) -> None:
        self._experiment = experiment

    def options(self, *_args: Any) -> "_SegmentQuery":
        return self

    def filter(self, *_clauses: Any) -> "_SegmentQuery":
        return self

    def first(self) -> Any:
        return self._experiment

    def scalar(self) -> int:
        return 0

    def distinct(self) -> "_SegmentQuery":
        return self

    def all(self) -> List[Any]:
        return []


class _SegmentSession:
    def __init__(self, experiment: Any) -> None:
        self._experiment = experiment

    def query(self, *_entities: Any) -> _SegmentQuery:
        return _SegmentQuery(self._experiment)


def _members(counts: _Counts) -> Tuple[Dict[str, set], Dict[str, set]]:
    """Each variant's assigned members, and those of them who converted."""
    assigned = {
        variant: {f"{variant[-1]}-{i}" for i in range(n)}
        for variant, n in counts.units.items()
    }
    converted = {
        variant: {f"{variant[-1]}-{i}" for i in range(counts.converted[variant])}
        for variant in counts.units
    }
    return assigned, converted


@_ENDED_STATUS
@pytest.mark.parametrize(
    "members, expected",
    [
        (NONE, NO_USERS_YET),
        (
            _counts((100, 10), (100, 10)),
            "No statistically significant difference on Purchase yet "
            "(200 users assigned).",
        ),
        (BELOW_MINIMUM_UP, RUNNING_BELOW_MINIMUM),
    ],
    ids=["no-member-assigned", "flat", "below-minimum"],
)
def test_a_segment_of_an_ended_experiment_keeps_its_answer(
    monkeypatch, status, members, expected
):
    """The segment results call ``_summarise_decision`` too, and are not
    changed: for an ended experiment whose assignments are stored, a segment
    with no member assigned, with no difference, or with a winner below the
    minimum keeps CONTINUE_TESTING and its "yet"."""
    experiment = _experiment(status)
    assigned, converted = _members(members)
    population = segment_module.Population(
        by_variant={v: users for v, users in assigned.items() if users},
        member_count=sum(len(users) for users in assigned.values()) + 3,
    )
    monkeypatch.setattr(
        segment_module, "resolve_population", lambda _db, _id, _segment: population
    )
    monkeypatch.setattr(
        segment_module,
        "converting_user_ids",
        lambda _db, _id, variant_id, _events: converted[str(variant_id)],
    )
    # The whole experiment: 10,000 users, and a check that passes.
    monkeypatch.setattr(
        segment_module, "sample_ratio_check", lambda _db, _id: _srm(experiment, FLAT)
    )
    monkeypatch.setattr(segment_module, "experiment_users", lambda _db, _id: 10000)

    output = segment_module.segment_results(
        _SegmentSession(experiment), experiment.id, "segment"
    )

    assert output["experiment_users"] == 10000
    assert output["summary"]["total_users"] == sum(members.units.values())
    engine = _engine_alone(experiment, output)
    assert {key: output["summary"][key] for key in engine} == engine
    assert output["summary"]["recommendation"] == "CONTINUE_TESTING"
    assert output["summary"]["recommendation_reason"].endswith(expected)


#: The pinned cases: (status, counts, the primary metric or None).
_PIN_CASES: Dict[str, Tuple[ExperimentStatus, _Counts, Optional[str]]] = {
    "completed-one-metric": (COMPLETED, NONE, "purchase"),
    "completed-no-metrics": (COMPLETED, NONE, None),
    "archived-one-metric": (ARCHIVED, NONE, "purchase"),
    "archived-no-metrics": (ARCHIVED, NONE, None),
    "completed-flat": (COMPLETED, FLAT, "purchase"),
    "archived-below-minimum-lower-is-better": (ARCHIVED, BELOW_MINIMUM_DOWN, "refund"),
    "completed-ship": (COMPLETED, SHIP, "purchase"),
    "completed-keep-control": (COMPLETED, KEEP, "purchase"),
}

#: sha256 of the canonical answer (``characterisation._canonical``) of each
#: ended case, per engine version, less ``computed_at``, ``srm`` and the window
#: keys.  First answered in 1.22.0.  A frozen version's entries are never
#: edited, and no key is ever added under one.
ENDED_EXPERIMENT_PINS: Dict[str, Dict[str, str]] = {
    "1.22.0": {
        "archived-below-minimum-lower-is-better": (
            "ef5791f0a2f3cc963abf1c27f3a461e51536947ebb4088b1f2f5303ebab47893"
        ),
        "archived-no-metrics": "cedf70d4bc29a7a11696ec7c0215522add47d0bf8c5f9fa52620b361bf729f64",
        "archived-one-metric": "e856747f07ba12b58972c97e5dc211a426665cca9acdbc04a6479c3c4a749fb9",
        "completed-flat": "abc7fdcee0906a08963325f2fe24d8c848966b097fe7759ada890cbf28bdd933",
        "completed-keep-control": "d90bd02ba1314ad74581418af4129d378ef16aacf5222869ec3e14aa8306988c",
        "completed-no-metrics": "d8d559c37d2c34a2eab6ad75151b57ef3ce37a677d7104d5e1ff74057e0e1dea",
        "completed-one-metric": "42c38e1a137b61e9efd20128093b4cdcccc4de47673bd638cda378b1ad109f3c",
        "completed-ship": "ef99328e7179fbc9e2bc2d64b97103ce729d8533f9be2a976ab4c44d1408a86d",
    },
    # 1.23.0: a conversion metric's sequential analysis takes the larger of
    # the Agresti-Caffo and the pooled variance (#2513); no fixture here
    # runs it, so 1.22.0's entries.
    "1.23.0": {
        "archived-below-minimum-lower-is-better": (
            "ef5791f0a2f3cc963abf1c27f3a461e51536947ebb4088b1f2f5303ebab47893"
        ),
        "archived-no-metrics": "cedf70d4bc29a7a11696ec7c0215522add47d0bf8c5f9fa52620b361bf729f64",
        "archived-one-metric": "e856747f07ba12b58972c97e5dc211a426665cca9acdbc04a6479c3c4a749fb9",
        "completed-flat": "abc7fdcee0906a08963325f2fe24d8c848966b097fe7759ada890cbf28bdd933",
        "completed-keep-control": "d90bd02ba1314ad74581418af4129d378ef16aacf5222869ec3e14aa8306988c",
        "completed-no-metrics": "d8d559c37d2c34a2eab6ad75151b57ef3ce37a677d7104d5e1ff74057e0e1dea",
        "completed-one-metric": "42c38e1a137b61e9efd20128093b4cdcccc4de47673bd638cda378b1ad109f3c",
        "completed-ship": "ef99328e7179fbc9e2bc2d64b97103ce729d8533f9be2a976ab4c44d1408a86d",
    },
    # 1.24.0: the sequential analysis applies at most 0.01 of a conversion
    # metric's stored tau^2 and 0.001 of a mean's (#2514); no fixture here
    # runs it, so 1.23.0's entries.
    "1.24.0": {
        "archived-below-minimum-lower-is-better": (
            "ef5791f0a2f3cc963abf1c27f3a461e51536947ebb4088b1f2f5303ebab47893"
        ),
        "archived-no-metrics": "cedf70d4bc29a7a11696ec7c0215522add47d0bf8c5f9fa52620b361bf729f64",
        "archived-one-metric": "e856747f07ba12b58972c97e5dc211a426665cca9acdbc04a6479c3c4a749fb9",
        "completed-flat": "abc7fdcee0906a08963325f2fe24d8c848966b097fe7759ada890cbf28bdd933",
        "completed-keep-control": "d90bd02ba1314ad74581418af4129d378ef16aacf5222869ec3e14aa8306988c",
        "completed-no-metrics": "d8d559c37d2c34a2eab6ad75151b57ef3ce37a677d7104d5e1ff74057e0e1dea",
        "completed-one-metric": "42c38e1a137b61e9efd20128093b4cdcccc4de47673bd638cda378b1ad109f3c",
        "completed-ship": "ef99328e7179fbc9e2bc2d64b97103ce729d8533f9be2a976ab4c44d1408a86d",
    },
    # 1.25.0: an experiment with decision criteria is decided from them
    # (#2598); no fixture here has criteria, so 1.24.0's entries.
    "1.25.0": {
        "archived-below-minimum-lower-is-better": (
            "ef5791f0a2f3cc963abf1c27f3a461e51536947ebb4088b1f2f5303ebab47893"
        ),
        "archived-no-metrics": "cedf70d4bc29a7a11696ec7c0215522add47d0bf8c5f9fa52620b361bf729f64",
        "archived-one-metric": "e856747f07ba12b58972c97e5dc211a426665cca9acdbc04a6479c3c4a749fb9",
        "completed-flat": "abc7fdcee0906a08963325f2fe24d8c848966b097fe7759ada890cbf28bdd933",
        "completed-keep-control": "d90bd02ba1314ad74581418af4129d378ef16aacf5222869ec3e14aa8306988c",
        "completed-no-metrics": "d8d559c37d2c34a2eab6ad75151b57ef3ce37a677d7104d5e1ff74057e0e1dea",
        "completed-one-metric": "42c38e1a137b61e9efd20128093b4cdcccc4de47673bd638cda378b1ad109f3c",
        "completed-ship": "ef99328e7179fbc9e2bc2d64b97103ce729d8533f9be2a976ab4c44d1408a86d",
    },
    # 1.26.0: the sequential analysis and the live stream count an
    # experiment's days to its end date once it has passed (#2627); no entry
    # here moves, so 1.25.0's entries.
    "1.26.0": {
        "archived-below-minimum-lower-is-better": (
            "ef5791f0a2f3cc963abf1c27f3a461e51536947ebb4088b1f2f5303ebab47893"
        ),
        "archived-no-metrics": "cedf70d4bc29a7a11696ec7c0215522add47d0bf8c5f9fa52620b361bf729f64",
        "archived-one-metric": "e856747f07ba12b58972c97e5dc211a426665cca9acdbc04a6479c3c4a749fb9",
        "completed-flat": "abc7fdcee0906a08963325f2fe24d8c848966b097fe7759ada890cbf28bdd933",
        "completed-keep-control": "d90bd02ba1314ad74581418af4129d378ef16aacf5222869ec3e14aa8306988c",
        "completed-no-metrics": "d8d559c37d2c34a2eab6ad75151b57ef3ce37a677d7104d5e1ff74057e0e1dea",
        "completed-one-metric": "42c38e1a137b61e9efd20128093b4cdcccc4de47673bd638cda378b1ad109f3c",
        "completed-ship": "ef99328e7179fbc9e2bc2d64b97103ce729d8533f9be2a976ab4c44d1408a86d",
    },
    # 1.27.0 (#2599): a metric's delay and lookback, and retention metrics;
    # a metric with none of them is analysed as before, and no entry here
    # moves, so 1.26.0's entries.
    "1.27.0": {
        "archived-below-minimum-lower-is-better": (
            "ef5791f0a2f3cc963abf1c27f3a461e51536947ebb4088b1f2f5303ebab47893"
        ),
        "archived-no-metrics": "cedf70d4bc29a7a11696ec7c0215522add47d0bf8c5f9fa52620b361bf729f64",
        "archived-one-metric": "e856747f07ba12b58972c97e5dc211a426665cca9acdbc04a6479c3c4a749fb9",
        "completed-flat": "abc7fdcee0906a08963325f2fe24d8c848966b097fe7759ada890cbf28bdd933",
        "completed-keep-control": "d90bd02ba1314ad74581418af4129d378ef16aacf5222869ec3e14aa8306988c",
        "completed-no-metrics": "d8d559c37d2c34a2eab6ad75151b57ef3ce37a677d7104d5e1ff74057e0e1dea",
        "completed-one-metric": "42c38e1a137b61e9efd20128093b4cdcccc4de47673bd638cda378b1ad109f3c",
        "completed-ship": "ef99328e7179fbc9e2bc2d64b97103ce729d8533f9be2a976ab4c44d1408a86d",
    },
    # 1.28.0 (#2599): ratio metrics; a metric that is not a ratio is analysed
    # as before, and no entry here moves, so 1.27.0's entries.
    "1.28.0": {
        "archived-below-minimum-lower-is-better": (
            "ef5791f0a2f3cc963abf1c27f3a461e51536947ebb4088b1f2f5303ebab47893"
        ),
        "archived-no-metrics": "cedf70d4bc29a7a11696ec7c0215522add47d0bf8c5f9fa52620b361bf729f64",
        "archived-one-metric": "e856747f07ba12b58972c97e5dc211a426665cca9acdbc04a6479c3c4a749fb9",
        "completed-flat": "abc7fdcee0906a08963325f2fe24d8c848966b097fe7759ada890cbf28bdd933",
        "completed-keep-control": "d90bd02ba1314ad74581418af4129d378ef16aacf5222869ec3e14aa8306988c",
        "completed-no-metrics": "d8d559c37d2c34a2eab6ad75151b57ef3ce37a677d7104d5e1ff74057e0e1dea",
        "completed-one-metric": "42c38e1a137b61e9efd20128093b4cdcccc4de47673bd638cda378b1ad109f3c",
        "completed-ship": "ef99328e7179fbc9e2bc2d64b97103ce729d8533f9be2a976ab4c44d1408a86d",
    },
    # 1.29.0 (#2719): a conversion metric's Bayesian decision waits for 10
    # of each outcome in every variant; nothing pinned here moves, so
    # 1.28.0's entries.
    "1.29.0": {
        "archived-below-minimum-lower-is-better": (
            "ef5791f0a2f3cc963abf1c27f3a461e51536947ebb4088b1f2f5303ebab47893"
        ),
        "archived-no-metrics": "cedf70d4bc29a7a11696ec7c0215522add47d0bf8c5f9fa52620b361bf729f64",
        "archived-one-metric": "e856747f07ba12b58972c97e5dc211a426665cca9acdbc04a6479c3c4a749fb9",
        "completed-flat": "abc7fdcee0906a08963325f2fe24d8c848966b097fe7759ada890cbf28bdd933",
        "completed-keep-control": "d90bd02ba1314ad74581418af4129d378ef16aacf5222869ec3e14aa8306988c",
        "completed-no-metrics": "d8d559c37d2c34a2eab6ad75151b57ef3ce37a677d7104d5e1ff74057e0e1dea",
        "completed-one-metric": "42c38e1a137b61e9efd20128093b4cdcccc4de47673bd638cda378b1ad109f3c",
        "completed-ship": "ef99328e7179fbc9e2bc2d64b97103ce729d8533f9be2a976ab4c44d1408a86d",
    },
    # 1.30.0 (#2599): funnel metrics; a metric that is not a funnel is analysed
    # as before, and no entry here moves, so 1.29.0's entries.
    "1.30.0": {
        "archived-below-minimum-lower-is-better": (
            "ef5791f0a2f3cc963abf1c27f3a461e51536947ebb4088b1f2f5303ebab47893"
        ),
        "archived-no-metrics": "cedf70d4bc29a7a11696ec7c0215522add47d0bf8c5f9fa52620b361bf729f64",
        "archived-one-metric": "e856747f07ba12b58972c97e5dc211a426665cca9acdbc04a6479c3c4a749fb9",
        "completed-flat": "abc7fdcee0906a08963325f2fe24d8c848966b097fe7759ada890cbf28bdd933",
        "completed-keep-control": "d90bd02ba1314ad74581418af4129d378ef16aacf5222869ec3e14aa8306988c",
        "completed-no-metrics": "d8d559c37d2c34a2eab6ad75151b57ef3ce37a677d7104d5e1ff74057e0e1dea",
        "completed-one-metric": "42c38e1a137b61e9efd20128093b4cdcccc4de47673bd638cda378b1ad109f3c",
        "completed-ship": "ef99328e7179fbc9e2bc2d64b97103ce729d8533f9be2a976ab4c44d1408a86d",
    },
    # 1.31.0 (#2599): the activation event; an experiment without one is
    # analysed as before, and no entry here moves, so 1.30.0's entries.
    "1.31.0": {
        "archived-below-minimum-lower-is-better": (
            "ef5791f0a2f3cc963abf1c27f3a461e51536947ebb4088b1f2f5303ebab47893"
        ),
        "archived-no-metrics": "cedf70d4bc29a7a11696ec7c0215522add47d0bf8c5f9fa52620b361bf729f64",
        "archived-one-metric": "e856747f07ba12b58972c97e5dc211a426665cca9acdbc04a6479c3c4a749fb9",
        "completed-flat": "abc7fdcee0906a08963325f2fe24d8c848966b097fe7759ada890cbf28bdd933",
        "completed-keep-control": "d90bd02ba1314ad74581418af4129d378ef16aacf5222869ec3e14aa8306988c",
        "completed-no-metrics": "d8d559c37d2c34a2eab6ad75151b57ef3ce37a677d7104d5e1ff74057e0e1dea",
        "completed-one-metric": "42c38e1a137b61e9efd20128093b4cdcccc4de47673bd638cda378b1ad109f3c",
        "completed-ship": "ef99328e7179fbc9e2bc2d64b97103ce729d8533f9be2a976ab4c44d1408a86d",
    },
}


def _fingerprint(output: Dict[str, Any]) -> Tuple[str, str]:
    payload = json.dumps(
        characterisation._canonical(output), sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest(), payload


def test_every_version_pins_the_same_cases():
    assert all(set(pins) == set(_PIN_CASES) for pins in ENDED_EXPERIMENT_PINS.values())


@pytest.mark.parametrize("case", sorted(_PIN_CASES))
def test_the_answer_of_an_ended_experiment_is_pinned(results, case):
    assert ENGINE_VERSION in ENDED_EXPERIMENT_PINS, (
        f"ENGINE_VERSION {ENGINE_VERSION} has no pinned answer for an ended "
        "experiment; see this module's docstring."
    )
    status, counts, metric = _PIN_CASES[case]
    _, output = results(status, counts, metric)
    srm = output.pop("srm")
    if counts is NONE:
        assert srm is None
    else:
        assert srm["warning"] is False
    actual, payload = _fingerprint(output)
    assert actual == ENDED_EXPERIMENT_PINS[ENGINE_VERSION][case], (
        f"the answer for {case} changed: {actual}\n{payload}"
    )
