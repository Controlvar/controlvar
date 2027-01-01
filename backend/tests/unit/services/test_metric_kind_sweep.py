"""Every site that decides how a metric is analysed, run with each kind
(#2599): the sweep's site half.

Each site is run here on in-memory objects, with what the site would do next
replaced by a stand-in that says which branch it reached. Each kind comes in
two shapes:

* ``name``: ``metric_type`` is the kind's own name (``"ratio"``);
* ``label``: as a row stores it (#2599, ``metric_definition``): the existing
  label (``count`` for a ratio, ``conversion`` for a funnel and a retention
  metric) and the kind in ``kind``. A site that decides from the label
  instead of from ``analysis_kind`` takes the label's branch here.

Two more are not kinds but what P1 lets a row hold: ``delayed``, a
conversion metric with a delay (``kind`` null, its event in its definition
behind the placeholder), which every site reaches as a proportion; and
``lost``, a placeholder whose definition an older release dropped, which
every site refuses (``metric_definition_lost``).

For each site:

* a ``conversion`` metric reaches the proportion branch and a ``revenue``
  metric the mean branch, as before;
* a ratio, a funnel, a retention metric and a type in no kind raise
  ``MetricKindRefused`` (or get the site's own refusal, where it has one),
  before any of their events is read: never the proportion branch, never the
  mean branch, never the accessor (``analysis_event_name``) for them. The
  results compute a retention metric (as a share of users) and a funnel
  (#2599, stored with its steps in its definition, in its own branch), and
  the decision criteria read either as a share; both answer every other
  refused metric in its own entry or with their own reason. A ratio (#2599, stored with its
  two sides in its definition) reaches its own branch where a view reads
  one: the results, the Bayesian and the sequential views; the decision
  criteria read a ratio lead in its own unit, as a mean's; every other site
  refuses it before its events are read.

The other half, every route on the kinds a database can hold, is
``backend/tests/integration/api/test_metric_kind_route_sweep.py``. The change
that makes a kind storable extends both with it.
"""

from __future__ import annotations

import sys
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Callable, Dict, List
from unittest.mock import MagicMock

import pytest

from backend.app.api.v1.endpoints import experiments as experiments_route
from backend.app.api.v1.endpoints import results as results_route
from backend.app.core import bandit_scheduler as bandit
from backend.app.models.experiment import ExperimentStatus
from backend.app.schemas import visual as visual_schema
from backend.app.schemas.variance_reduction import VarianceReductionConfig
from backend.app.services import analysis_service as analysis
from backend.app.services import (
    event_matching,
    mean_arms,
    results_batch,
    segment_results,
)
from backend.app.services import experiment_guardrails as guardrails
from backend.app.services import interaction_analysis as ia
from backend.app.services import interaction_detection_service as interactions
from backend.app.services import metric_kinds as mk
from backend.app.services import results_streaming_service as streaming
from backend.app.services.metric_definition import (
    definition_lost,
    placeholder,
    public_event,
    public_type,
)

pytestmark = pytest.mark.unit

#: The type name each kind is reached by, and one in no kind.
TYPE_OF = {
    "proportion": "conversion",
    "mean": "revenue",
    "ratio": "ratio",
    "funnel": "funnel",
    "retention": "retention",
    "unknown": "mystery",
    "delayed": "conversion",
    "lost": "conversion",
}
#: The existing label each kind is stored under in the ``label`` shape.
LABEL_OF = {
    "proportion": "conversion",
    "mean": "revenue",
    "ratio": "count",
    "funnel": "conversion",
    "retention": "conversion",
    "unknown": "conversion",
    "delayed": "conversion",
    "lost": "conversion",
}
#: The kind a row stores in the ``label`` shape (null: its label's).
KIND_OF = {"ratio": "ratio", "funnel": "funnel", "retention": "retention"}
KIND_OF["unknown"] = "mystery"
SHAPES = ("name", "label")
#: A ratio's definition, as a row stores one (#2599).
RATIO_DEFINITION = {
    "numerator": {"event_name": "ratio_event", "value": "sum"},
    "denominator": {"event_name": "order", "value": "count"},
}
#: A funnel's, its first step the event its public answer names (#2599).
FUNNEL_DEFINITION = {"steps": ["funnel_event", "add_to_cart", "purchase"]}


class Reached(BaseException):
    """A stand-in for what a site does next: which branch it took. A
    ``BaseException``, so no ``except Exception`` on the way swallows it."""

    def __init__(self, branch: str) -> None:
        super().__init__(branch)
        self.branch = branch


def _reach(branch: str) -> Callable[..., Any]:
    def stand_in(*args: Any, **kwargs: Any) -> Any:
        raise Reached(branch)

    return stand_in


def _metric(kind: str, shape: str = "name", **fields: Any) -> SimpleNamespace:
    """A metric of ``kind`` in ``shape``. ``built_as`` is the test's own record
    of the kind. A retention metric has its delay and window; a delayed one
    and a lost one store the placeholder, the delayed one with its event in
    its definition."""
    metric_id = uuid.uuid4()
    values: Dict[str, Any] = {
        "id": metric_id,
        "name": f"{kind} metric",
        "built_as": kind,
        "metric_type": TYPE_OF[kind] if shape == "name" else LABEL_OF[kind],
        "kind": KIND_OF.get(kind) if shape == "label" else None,
        "definition": None,
        "event_name": f"{kind}_event",
        "conversion_window_hours": None,
        "delay_hours": None,
        "lookback_hours": None,
        "is_primary": True,
        "lower_is_better": False,
        "minimum_sample_size": 100,
        "expected_effect": None,
    }
    if kind == "retention":
        values.update(delay_hours=24, conversion_window_hours=24)
    if kind == "ratio":
        # As a ratio is stored (#2599): its two sides in its definition.
        values["definition"] = RATIO_DEFINITION
    if kind == "funnel":
        values["definition"] = FUNNEL_DEFINITION
    if kind in ("delayed", "lost"):
        values["event_name"] = placeholder(metric_id)
    if kind == "delayed":
        values.update(delay_hours=24, definition={"event_name": "delayed_event"})
    values.update(fields)
    return SimpleNamespace(**values)


def _experiment(*metrics: Any, **fields: Any) -> SimpleNamespace:
    control = SimpleNamespace(
        id=uuid.uuid4(), name="control", is_control=True, traffic_allocation=50
    )
    treatment = SimpleNamespace(
        id=uuid.uuid4(), name="treatment", is_control=False, traffic_allocation=50
    )
    values: Dict[str, Any] = {
        "id": uuid.uuid4(),
        "name": "experiment",
        "status": ExperimentStatus.ACTIVE,
        "confidence_level": 0.95,
        "correction_method": "none",
        "variants": [control, treatment],
        "metric_definitions": list(metrics),
        "start_date": None,
        "end_date": None,
        "sequential_testing_config": {},
        "sequential_testing_method": None,
        "variance_reduction_config": {},
        "optimization_type": "fixed",
        "metrics": None,
        "decision_criteria": None,
    }
    values.update(fields)
    experiment = SimpleNamespace(**values)
    for metric in metrics:
        metric.experiment = experiment
    return experiment


def _db_returning(experiment: Any) -> MagicMock:
    """A session whose every query chain answers ``experiment``."""
    db = MagicMock()
    query = db.query.return_value
    for chain in (
        query.filter.return_value,
        query.options.return_value.filter.return_value,
    ):
        chain.first.return_value = experiment
        chain.one_or_none.return_value = experiment
        chain.all.return_value = [experiment]
        chain.with_for_update.return_value.populate_existing.return_value.one_or_none.return_value = experiment
    return db


@pytest.fixture
def events_read(monkeypatch) -> List[str]:
    """The kinds whose event names were read through the accessor, from
    wherever it is called: ``metric_events`` and every module that imports
    ``analysis_event_name`` itself (the CUPED covariate,
    ``calculate_metric_results``)."""
    read: List[str] = []
    original = mk.analysis_event_name

    def spy(metric: Any) -> Any:
        if metric is not None:
            read.append(mk.stored_type_name(metric) or "none")
        return original(metric)

    importers = sorted(
        name
        for name, module in list(sys.modules.items())
        if name.startswith("backend.app.")
        and getattr(module, "analysis_event_name", None) is original
    )
    assert {
        "backend.app.services.event_matching",
        "backend.app.services.analysis_service",
        "backend.app.api.v1.endpoints.results",
    } <= set(importers), importers
    for name in importers:
        monkeypatch.setattr(sys.modules[name], "analysis_event_name", spy)
    return read


# ---------------------------------------------------------------------------
# One harness per site: run it with a metric, return the branch it reached.
# ---------------------------------------------------------------------------


def results_service(metric, monkeypatch) -> str:
    """AnalysisService.get_experiment_results' per-metric dispatch
    (``_results_plan``, then ``_metric_result``): a mean's branch, a
    proportion's (a retention metric's too, with its own counts), or the
    metric's own entry with its ``unavailable_reason``, which is answered
    here as the refusal it carries (the results never raise it)."""
    experiment = _experiment(metric)
    service = analysis.AnalysisService(MagicMock())
    monkeypatch.setattr(analysis, "binomial_metric_result", _reach("proportion"))
    monkeypatch.setattr(service, "_per_user_mean_result", _reach("mean"))
    monkeypatch.setattr(analysis, "ratio_metric_result", _reach("ratio"))
    monkeypatch.setattr(analysis, "funnel_metric_result", _reach("funnel"))
    at = datetime.now(timezone.utc)
    plan = service._results_plan(metric, at)
    entry = service._metric_result(
        experiment, metric, {"variant_results": []}, plan, 0.05, "none", at
    )
    assert entry["variants"] == [] and "analysis" not in entry, entry
    raise mk.MetricKindRefused(None, entry["unavailable_reason"])


def decision_lead(metric, monkeypatch) -> str:
    """The decision's proportion_lead: a refused lead fails closed. Only the
    refusal ``_decided`` itself met is raised on, never another failure that
    also ends in the fixed reason."""
    seen: List[bool] = []
    refusals: List[mk.MetricKindRefused] = []
    original = analysis.analysed_as_share

    def parse(raw, *, proportion_lead):
        seen.append(proportion_lead)
        raise Reached("proportion" if proportion_lead else "mean")

    def classify(lead: Any) -> bool:
        try:
            return original(lead)
        except mk.MetricKindRefused as refused:
            refusals.append(refused)
            raise

    service = analysis.AnalysisService(MagicMock())
    monkeypatch.setattr(service, "lead_metric", lambda e: metric)
    monkeypatch.setattr(analysis, "parse_criteria", parse)
    monkeypatch.setattr(analysis, "analysed_as_share", classify)
    answer = service._decided(
        _experiment(metric),
        {"lead": "x"},
        [],
        {"total_users": 0},
        False,
        None,
        datetime.now(timezone.utc),
        False,
        None,
    )
    assert seen == []
    assert (
        answer["recommendation_reason"]
        == analysis.failed_decision(analysis.UNREADABLE_REASON).sentence
    )
    if len(refusals) != 1:
        return f"failed closed without a refusal ({len(refusals)})"
    raise refusals[0]


def criteria_lead(metric, monkeypatch) -> str:
    """experiments._criteria_problem: the decision criteria a create or a
    draft's PUT would store are read with the lead's kind (a proportion's
    absolute target is bounded by 1); a lead of another kind is refused."""

    def parse(raw, *, proportion_lead):
        raise Reached("proportion" if proportion_lead else "mean")

    monkeypatch.setattr(experiments_route, "parse_criteria", parse)
    problem = experiments_route._criteria_problem(
        {"min_runtime_days": 7}, "fixed", [metric]
    )
    assert problem == experiments_route.DECISION_CRITERIA_LEAD_NOT_DECIDED, problem
    return "reason"


def daily_results(metric, monkeypatch) -> str:
    """AnalysisService.get_daily_results: the mean metrics."""
    experiment = _experiment(metric, start_date=datetime(2026, 12, 1))
    service = analysis.AnalysisService(_db_returning(experiment))
    monkeypatch.setattr(service, "_daily_entries", _reach("proportion"))
    monkeypatch.setattr(analysis, "prepare_daily_mean_arms", _reach("mean"))
    service.get_daily_results(experiment.id)
    return "nothing"


def bayesian(metric, monkeypatch) -> str:
    """AnalysisService.compute_bayesian_results."""
    service = analysis.AnalysisService(MagicMock())
    monkeypatch.setattr(service, "_bayesian_primary_metric", lambda e: metric)
    monkeypatch.setattr(service, "_bayesian_observations", lambda e: {})
    monkeypatch.setattr(service, "_compute_bayesian_results", _reach("proportion"))
    monkeypatch.setattr(service, "_compute_bayesian_mean_results", _reach("mean"))
    monkeypatch.setattr(service, "_compute_bayesian_ratio_results", _reach("ratio"))
    service.compute_bayesian_results(_experiment(metric))
    return "nothing"


def choice_of_test(metric, monkeypatch) -> str:
    """AnalysisService.select_statistical_test (fall-through site): the type
    is classified before the size is looked at. It takes a type name, so it
    is given the name the classification reads in either shape."""
    service = analysis.AnalysisService(MagicMock())
    name = public_type(metric)
    if definition_lost(metric):
        raise mk.MetricKindRefused.lost()
    chosen = service.select_statistical_test(name, 10, 10)
    large = service.select_statistical_test(name, 100, 100)
    assert chosen == "fisher_exact"
    return {"z_test": "proportion", "welch_t_test": "mean"}[large]


def segmented(metric, monkeypatch) -> str:
    """AnalysisService.get_segmented_results."""
    experiment = _experiment(metric)
    service = analysis.AnalysisService(_db_returning(experiment))

    def rows(*args, members=False, **kwargs):
        raise Reached("mean" if members else "proportion")

    monkeypatch.setattr(analysis, "segment_rows", rows)
    service.get_segmented_results(experiment.id, "platform")
    return "nothing"


def guardrail_measure(metric, monkeypatch) -> str:
    """experiment_guardrails.measure."""
    monkeypatch.setattr(
        analysis.AnalysisService,
        "calculate_metric_results",
        lambda self, *a, **k: {"variant_results": []},
    )
    monkeypatch.setattr(guardrails, "newest_event_at", lambda *a: None)
    monkeypatch.setattr(guardrails, "prepare_mean_arms", lambda *a, **k: None)
    monkeypatch.setattr(guardrails, "check_mean_arms", _reach("mean"))
    monkeypatch.setattr(guardrails, "check_conversion_arms", _reach("proportion"))
    guardrail = SimpleNamespace(max_harm_percent=5.0, min_users=100)
    guardrails.measure(
        MagicMock(), _experiment(metric), metric, guardrail, datetime.now()
    )
    return "nothing"


def guardrail_pause(metric, monkeypatch) -> str:
    """experiment_guardrails._check_and_record's pause: only a
    proportion's breach pauses."""
    experiment = _experiment(metric)
    guardrail = SimpleNamespace(id=uuid.uuid4(), action="pause", acted_at=None)
    check = SimpleNamespace(state=guardrails.BREACHED, reason=None)
    monkeypatch.setattr(guardrails, "_set_statement_timeout", lambda db: None)
    monkeypatch.setattr(
        guardrails, "_read", lambda db, gid: (guardrail, metric, experiment)
    )
    monkeypatch.setattr(guardrails, "measure", lambda *a: (check, None))
    monkeypatch.setattr(guardrails, "reading_of", lambda *a: None)

    def record(*args, acts, **kwargs):
        raise Reached("proportion" if acts else "mean")

    monkeypatch.setattr(guardrails, "_record", record)
    guardrails._check_and_record(
        _db_returning(experiment), guardrail.id, datetime.now()
    )
    return "nothing"


def segment_members(metric, monkeypatch) -> str:
    """segment_results.segment_results."""
    experiment = _experiment(metric)
    monkeypatch.setattr(
        segment_results,
        "resolve_population",
        lambda *a: SimpleNamespace(by_variant={}, users=lambda: set()),
    )
    monkeypatch.setattr(
        segment_results, "_metric_counts", lambda *a: {"variant_results": []}
    )
    monkeypatch.setattr(segment_results, "prepare_mean_arms", lambda *a, **k: None)
    monkeypatch.setattr(segment_results, "per_user_mean_metric_result", _reach("mean"))
    monkeypatch.setattr(segment_results, "binomial_metric_result", _reach("proportion"))
    segment_results.segment_results(
        _db_returning(experiment), experiment.id, uuid.uuid4()
    )
    return "nothing"


def live_stream(metric, monkeypatch) -> str:
    """ResultsStreamingService._compute_variant_results."""
    experiment = _experiment(metric)
    monkeypatch.setattr(
        analysis.AnalysisService, "lead_metric", staticmethod(lambda e: metric)
    )
    monkeypatch.setattr(event_matching, "count_converting_users", lambda *a: 0)
    service = streaming.ResultsStreamingService(MagicMock())
    monkeypatch.setattr(service, "_mean_variant_results", _reach("mean"))
    monkeypatch.setattr(service, "_proportion_variant_results", _reach("proportion"))
    service._compute_variant_results(str(experiment.id), experiment, MagicMock(), {})
    return "nothing"


def breakdown(metric, monkeypatch) -> str:
    """results._compute_dimensional_breakdown."""
    experiment = _experiment(metric)
    monkeypatch.setattr(results_route, "segment_rows", lambda *a, **k: [])
    monkeypatch.setattr(results_route, "_mean_breakdown", _reach("mean"))
    monkeypatch.setattr(results_route, "_breakdown_response", _reach("proportion"))
    results_route._compute_dimensional_breakdown(
        experiment_id=experiment.id,
        dimension="platform",
        db=_db_returning(experiment),
        base_alpha=0.05,
    )
    return "nothing"


def daily_winsorization(metric, monkeypatch) -> str:
    """results._no_day_winsorization: a mean's object, else None."""
    experiment = _experiment(metric)
    monkeypatch.setattr(results_route, "winsorization_without_arms", _reach("mean"))
    answer = results_route._no_day_winsorization(
        _db_returning(experiment), experiment.id, None
    )
    assert answer is None
    return "proportion"


def sample_size(metric, monkeypatch) -> str:
    """GET /results/{id}/sample-size: a mean baseline is refused (422)
    on a proportion, read on a mean."""
    experiment = _experiment(metric)
    monkeypatch.setattr(results_route, "resolve_analysis_settings", _reach("mean"))
    try:
        results_route.get_sample_size_status(
            experiment.id,
            baseline_conversion_rate=None,
            baseline_mean=5.0,
            baseline_std_dev=1.0,
            mde=None,
            confidence_level=None,
            power_target=0.8,
            correction_method=None,
            db=_db_returning(experiment),
            current_user=None,
        )
    except results_route.HTTPException as exc:
        assert exc.status_code == 422
        assert exc.detail == results_route.MEAN_BASELINE_NEEDS_MEAN_METRIC_MESSAGE
        return "proportion"
    return "nothing"


def sequential(metric, monkeypatch) -> str:
    """results._sequential_analysis."""
    experiment = _experiment(metric)
    monkeypatch.setattr(results_route, "_get_sequential_data", lambda *a: (0, 0, 0, 0))
    monkeypatch.setattr(results_route, "_sequential_mean_arms", _reach("mean"))
    monkeypatch.setattr(results_route, "_sequential_ratio_arms", _reach("ratio"))
    monkeypatch.setattr(
        results_route.SequentialTestingService,
        "run_sequential_analysis",
        _reach("proportion"),
    )
    results_route._sequential_analysis(experiment, MagicMock(), 0.05)
    return "nothing"


def balanced_overall(metric, monkeypatch) -> str:
    """results._metric_is_proportion (fall-through site): the balanced
    groups' overall estimate is a proportion's; any other kind gets its
    reason, a type in no kind is refused."""
    return "proportion" if results_route._metric_is_proportion(metric) else "reason"


def cuped(metric, monkeypatch) -> str:
    """results._cuped_rows, each metric's rows."""
    experiment = _experiment(metric)
    control = experiment.variants[0]
    monkeypatch.setattr(results_route, "assignment_times", lambda *a: {})
    monkeypatch.setattr(results_route, "winsorization_without_arms", lambda e: None)
    monkeypatch.setattr(results_route, "_cuped_mean_rows", _reach("mean"))
    monkeypatch.setattr(results_route, "converting_user_ids", _reach("proportion"))
    results_route._cuped_rows(
        experiment,
        VarianceReductionConfig.model_validate({}),
        SimpleNamespace(confidence_level=0.95, correction_method="none"),
        control,
        MagicMock(),
    )
    return "nothing"


def cuped_slot(metric, monkeypatch) -> str:
    """results.get_cuped_results_data: whether the mean slot is taken."""
    experiment = _experiment(metric)
    monkeypatch.setattr(results_route, "_cuped_rows", lambda *a: [])
    slot = MagicMock()
    slot.acquire.side_effect = _reach("mean")
    monkeypatch.setattr(results_route, "CUPED_MEAN_SLOT", slot)
    results_route.get_cuped_results_data(experiment.id, _db_returning(experiment))
    return "proportion"


def cuped_covariate(metric, monkeypatch) -> str:
    """results._cuped_rows: the covariate is classified before its event is
    read, whatever the outcome's kind."""
    outcome = _metric("proportion")
    experiment = _experiment(outcome, metric)
    config = VarianceReductionConfig.model_validate(
        {"method": "cuped", "covariate_metric_id": str(metric.id)}
    )
    monkeypatch.setattr(results_route, "assignment_times", lambda *a: {})
    monkeypatch.setattr(results_route, "winsorization_without_arms", lambda e: None)
    monkeypatch.setattr(results_route, "covariate_history", _reach("history"))
    monkeypatch.setattr(results_route, "_cuped_mean_rows", _reach("mean"))
    monkeypatch.setattr(results_route, "converting_user_ids", _reach("proportion"))
    try:
        results_route._cuped_rows(
            experiment,
            config,
            SimpleNamespace(confidence_level=0.95, correction_method="none"),
            experiment.variants[0],
            MagicMock(),
        )
    except Reached as reached:
        assert reached.branch == "history"
        return metric.built_as
    return "nothing"


def covariate_values(metric, monkeypatch) -> str:
    """mean_arms._covariate_values: a mean's value, else presence."""
    history = {"u1": event_matching.CovariateHistory(events=3, value=7.5)}
    values = mean_arms._covariate_values(history, metric)
    return {1.0: "proportion", 7.5: "mean"}[values["u1"]]


def mean_reader(metric, monkeypatch) -> str:
    """mean_arms.prepare_mean_arms' own refusal: only a mean is read."""
    monkeypatch.setattr(mean_arms, "_read", _reach("mean"))
    counts = [
        {"variant_id": uuid.uuid4(), "is_control": True, "sample_size": 0},
    ]
    try:
        mean_arms.prepare_mean_arms(
            SimpleNamespace(), _experiment(metric), metric, counts
        )
    except TypeError:
        if metric.built_as in ("proportion", "delayed"):
            return "proportion"
        if metric.built_as == "lost":
            raise mk.MetricKindRefused.lost() from None
        raise mk.MetricKindRefused(None) from None
    return "nothing"


def interaction_pair(metric, monkeypatch) -> str:
    """InteractionDetectionService._rows_for (fall-through site): only a
    proportion is compared; every other kind is not_a_proportion_metric."""
    tested = _experiment(metric)
    other = _experiment(_metric("proportion"))
    service = interactions.InteractionDetectionService()
    monkeypatch.setattr(service, "_shared_converters", _reach("proportion"))
    rows = service._rows_for(MagicMock(), tested, other, 0, {"u1": ("a", "b")}, False)
    assert [row.unavailable_reason for row in rows] == [ia.NOT_A_PROPORTION_METRIC]
    return "reason"


def export_group(metric, monkeypatch) -> str:
    """results_batch.load_group: an experiment with a metric that is not a
    plain mean or proportion is computed alone, by ``AnalysisService``, which
    answers that metric in its own entry; nothing of it is weighed or read
    with the group. A delayed metric is a window, computed alone too."""
    experiment = _experiment(metric)
    db = MagicMock()
    db.query.return_value.options.return_value.filter.return_value.all.return_value = [
        experiment
    ]
    monkeypatch.setattr(results_batch, "experiment_totals", lambda *a: ({}, {}))
    reads = results_batch.load_group(db, [experiment.id])
    assert list(reads.experiments) == [str(experiment.id)]
    if results_batch.computed_alone(experiment):
        assert reads.weight(experiment.id) == 0
        return "alone"
    return metric.built_as


def bandit_lead(metric, monkeypatch) -> str:
    """BanditScheduler._primary_metric_events: the lead is classified before
    its events are read (a refusal keeps the stored state)."""
    monkeypatch.setattr(
        analysis.AnalysisService, "lead_metric", staticmethod(lambda e: metric)
    )
    events = bandit.BanditScheduler._primary_metric_events(_experiment(metric))
    assert events == event_matching.metric_events(metric)
    return metric.built_as


def visual_goal(metric, monkeypatch) -> str:
    """schemas.visual.visual_write_problem: a goal matches a metric with one
    event; a ratio's or a funnel's, or a type in no kind, matches none."""
    config = {"goals": [{"event_name": public_event(metric) or "lost_event"}]}
    problem = visual_schema.visual_write_problem("a_b", config, [], [metric])
    if problem is None:
        return "matched"
    assert problem[1] == visual_schema.GOAL_WITHOUT_METRIC_REFUSED
    return "no goal"


#: Each site, and where it answers other than the rule (a proportion reaches
#: the proportion branch, a mean the mean branch, every other kind is
#: refused): "refused" is MetricKindRefused, "reason" the site's own refusal.
SITES: Dict[str, Any] = {
    # The results compute a retention metric as a share of users, a ratio as
    # its ratio of totals and a funnel as each step's share (#2599); every
    # other refused metric answers its own entry (per metric, #2599).
    "results": (
        results_service,
        {"retention": "proportion", "ratio": "ratio", "funnel": "funnel"},
    ),
    # The decision criteria read a retention and a funnel lead as a share of
    # users, and a ratio lead in its own unit, as a mean's ("mean": not a
    # share).
    "decision lead": (
        decision_lead,
        {"retention": "proportion", "ratio": "mean", "funnel": "proportion"},
    ),
    # A create or a draft's PUT refuses the criteria with its own reason.
    "criteria lead": (
        criteria_lead,
        {
            "retention": "proportion",
            "ratio": "mean",
            "funnel": "proportion",
            **dict.fromkeys(("unknown", "lost"), "reason"),
        },
    ),
    "daily": (daily_results, {}),
    # The Bayesian and the sequential views read a ratio lead with its own
    # statistics (#2599).
    "bayesian": (bayesian, {"ratio": "ratio"}),
    "choice of test": (choice_of_test, {}),
    "segmented": (segmented, {}),
    "guardrail measure": (guardrail_measure, {}),
    "guardrail pause": (guardrail_pause, {}),
    "segment members": (segment_members, {}),
    "live stream": (live_stream, {}),
    "breakdown": (breakdown, {}),
    "daily winsorization": (daily_winsorization, {}),
    "sample size": (sample_size, {}),
    "sequential": (sequential, {"ratio": "ratio"}),
    "cuped": (cuped, {}),
    "cuped slot": (cuped_slot, {}),
    "cuped covariate": (cuped_covariate, {"delayed": "delayed"}),
    "covariate values": (covariate_values, {}),
    "mean reader": (mean_reader, {}),
    # Anything but a plain mean or proportion is computed alone (#2599): a
    # kind or a lost definition, answered per metric, and a delay, a window.
    "export group": (
        export_group,
        dict.fromkeys(
            ("ratio", "funnel", "retention", "unknown", "lost", "delayed"), "alone"
        ),
    ),
    "bandit lead": (bandit_lead, {"delayed": "delayed"}),
    # The overall estimate is a proportion's: a mean, a ratio, a funnel and
    # a retention metric get its reason; a type in no kind is refused.
    "balanced overall": (
        balanced_overall,
        dict.fromkeys(("mean", "ratio", "funnel", "retention"), "reason"),
    ),
    # The pair analysis compares proportions only: every other kind, a type
    # in no kind included, is not_a_proportion_metric.
    "interaction pair": (
        interaction_pair,
        dict.fromkeys(
            ("mean", "ratio", "funnel", "retention", "unknown", "lost"), "reason"
        ),
    ),
    # A goal names one event: a proportion, a mean, a retention metric and a
    # delayed one have one (its public event); a ratio, a funnel, a type in no
    # kind and a lost definition match no goal. Never an error.
    "visual goal": (
        visual_goal,
        {
            "proportion": "matched",
            "mean": "matched",
            "retention": "matched",
            "delayed": "matched",
            "ratio": "no goal",
            "funnel": "no goal",
            "unknown": "no goal",
            "lost": "no goal",
        },
    ),
}


def _expected(site: str, kind: str) -> str:
    if kind == "delayed":
        default = "proportion"
    else:
        default = kind if kind in ("proportion", "mean") else "refused"
    return SITES[site][1].get(kind, default)


def _run(site: str, metric: Any, monkeypatch) -> str:
    try:
        return SITES[site][0](metric, monkeypatch)
    except Reached as reached:
        return reached.branch
    except mk.MetricKindRefused as refused:
        expected = (
            mk.DEFINITION_LOST if metric.built_as == "lost" else mk.KIND_NOT_ANALYSED
        )
        assert refused.unavailable_reason == expected, refused.unavailable_reason
        return "refused"


@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("kind", list(TYPE_OF))
@pytest.mark.parametrize("site", list(SITES))
def test_each_site_handles_its_kinds_and_refuses_the_rest(
    site, kind, shape, monkeypatch, events_read
):
    metric = _metric(kind, shape)
    answer = _run(site, metric, monkeypatch)
    expected = _expected(site, kind)
    assert answer == expected, f"{site}: a {kind} metric ({shape}) reached {answer}"
    if expected == "refused":
        assert events_read == [], f"{site}: a {kind} metric's events were read"


def test_the_label_shape_hides_the_kind_from_the_label():
    """The ``label`` shape is a real test: by its label alone a ratio reads
    as a mean and a funnel or a retention metric as a proportion; with its
    stored kind it reads as its kind."""
    for kind, label in LABEL_OF.items():
        metric = _metric(kind, "label")
        if kind in KIND_OF or kind == "lost":
            assert mk.known_kind(metric) != mk.kind_of_type(label), kind
        metric.kind, metric.definition = None, {"event_name": "x"}
        assert mk.analysis_kind(metric) == mk.kind_of_type(label), kind
