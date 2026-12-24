"""``metric_kinds``: one classification, refused by default, and one accessor
(#2599).

* Every type name is in exactly one kind; a name in two is reported as
  ``<name> classified as <other kind>``.
* Every stored type (``MetricType``, the model's and the API's) is a
  proportion or a mean, as the results analysed it before.
* Anything else is refused (``MetricKindRefused``), never a proportion.
* The accessor returns the stored name for a single-event kind, unchanged,
  and raises for a ratio or a funnel; ``metric_events`` reads through it.
* No response path reads through it: an experiment holding a ratio is
  answered with its stored event name, and the serialisers name none of the
  dispatch's functions.
"""

from __future__ import annotations

import ast
import inspect
import textwrap
import uuid
from types import SimpleNamespace

import pytest

from backend.app.models.experiment import Experiment, Metric
from backend.app.models.experiment import MetricType as StoredMetricType
from backend.app.schemas.experiment import MetricType as ApiMetricType
from backend.app.services import metric_kinds as mk
from backend.app.services.audit_service import audit_snapshot
from backend.app.services.event_matching import MetricEvents, metric_events
from backend.app.services.experiment_service import ExperimentService
from backend.app.services.library_metric_service import as_answer
from backend.app.services.visual import design_document

pytestmark = pytest.mark.unit

#: A type name of each kind, and one in no kind.
NAME_OF = {
    mk.PROPORTION: "conversion",
    mk.MEAN: "revenue",
    mk.RATIO: "ratio",
    mk.FUNNEL: "funnel",
    mk.RETENTION: "retention",
}
UNKNOWN_NAMES = ("mystery", "", "Conversion", "RATIO", "proportion", "mean", "None")


def _metric(metric_type, event_name="purchase", **fields):
    """An in-memory metric: nothing stores ratio, funnel or retention yet, so
    those kinds are reached through objects like this one."""
    return SimpleNamespace(
        id=uuid.uuid4(),
        name="m",
        metric_type=metric_type,
        event_name=event_name,
        conversion_window_hours=None,
        **fields,
    )


def test_every_name_is_classified_once():
    problems = []
    for kind, names in mk.KIND_TYPES.items():
        for name in names:
            for other, other_names in mk.KIND_TYPES.items():
                if other != kind and name in other_names:
                    problems.append(f"{name} classified as {other}")
    assert problems == [], "; ".join(sorted(set(problems)))
    assert set(mk.KIND_TYPES) == set(mk.KINDS)


def test_each_kind_is_its_own_name():
    for kind, name in NAME_OF.items():
        assert mk.analysis_kind(_metric(name)) == kind, (
            f"{name} classified as {mk.analysis_kind(_metric(name))}"
        )
    for kind in (mk.RATIO, mk.FUNNEL, mk.RETENTION):
        assert mk.KIND_TYPES[kind] == (kind,)


@pytest.mark.parametrize("enum", [StoredMetricType, ApiMetricType])
def test_every_stored_type_is_a_proportion_or_a_mean(enum):
    kinds = {member.value: mk.analysis_kind(_metric(member)) for member in enum}
    assert kinds == {
        "conversion": mk.PROPORTION,
        "revenue": mk.MEAN,
        "count": mk.MEAN,
        "duration": mk.MEAN,
        "custom": mk.MEAN,
    }
    # The same by name, as a string column or a request would carry it.
    assert {name: mk.kind_of_type(name) for name in kinds} == kinds


@pytest.mark.parametrize("name", UNKNOWN_NAMES)
def test_a_type_in_no_kind_is_refused_never_a_proportion(name):
    with pytest.raises(mk.MetricKindRefused) as refused:
        mk.analysis_kind(_metric(name))
    assert refused.value.kind is None
    assert refused.value.unavailable_reason == mk.KIND_NOT_ANALYSED
    # The stored text is not repeated in what a route answers.
    assert name not in refused.value.sentence or name == ""
    # The check that admits some kinds gets no kind at all, never a proportion.
    assert mk.known_kind(_metric(name)) is None


def test_no_metric_and_no_type_are_the_legacy_conversion_events():
    assert mk.analysis_kind(None) == mk.PROPORTION
    assert mk.analysis_kind(_metric(None)) == mk.PROPORTION
    assert mk.analysis_kind(SimpleNamespace(event_name="x")) == mk.PROPORTION
    assert mk.analysed_as_mean(None) is False


def test_a_name_in_two_kinds_is_refused(monkeypatch):
    monkeypatch.setattr(
        mk, "KIND_TYPES", {**mk.KIND_TYPES, mk.MEAN: ("revenue", "ratio")}
    )
    monkeypatch.setattr(mk, "_KIND_OF_NAME", mk._kind_of_name())
    with pytest.raises(mk.MetricKindRefused):
        mk.analysis_kind(_metric("ratio"))
    assert mk.analysis_kind(_metric("revenue")) == mk.MEAN


@pytest.mark.parametrize("kind", list(NAME_OF))
def test_a_site_comparing_a_mean_or_a_proportion_refuses_every_other_kind(kind):
    metric = _metric(NAME_OF[kind])
    if kind == mk.MEAN:
        assert mk.analysed_as_mean(metric) is True
    elif kind == mk.PROPORTION:
        assert mk.analysed_as_mean(metric) is False
    else:
        with pytest.raises(mk.MetricKindRefused) as refused:
            mk.analysed_as_mean(metric)
        assert refused.value.kind == kind
        assert refused.value.unavailable_reason == "metric_kind_not_analysed"
        assert refused.value.sentence == f"This view does not analyse a {kind} metric."


@pytest.mark.parametrize("kind", [mk.PROPORTION, mk.MEAN, mk.RETENTION])
def test_the_accessor_returns_a_single_event_kind_s_stored_name(kind):
    name = "checkout_completed_" + kind
    metric = _metric(NAME_OF[kind], name)
    assert mk.analysis_event_name(metric) is name
    assert mk.single_event_name(metric) is name
    as_dict = {"metric_type": NAME_OF[kind], "event_name": name}
    assert mk.analysis_event_name(as_dict) is name


@pytest.mark.parametrize("kind", [mk.RATIO, mk.FUNNEL])
def test_the_accessor_raises_for_a_ratio_or_a_funnel(kind):
    metric = _metric(NAME_OF[kind], "orders")
    with pytest.raises(mk.MultiEventMetricRead):
        mk.analysis_event_name(metric)
    # Not answered as the legacy events: metric_events raises too.
    with pytest.raises(mk.MultiEventMetricRead):
        metric_events(metric)
    assert mk.single_event_name(metric) is None


def test_the_accessor_refuses_a_type_in_no_kind():
    with pytest.raises(mk.MetricKindRefused):
        mk.analysis_event_name(_metric("mystery"))
    assert mk.single_event_name(_metric("mystery")) is None


def test_metric_events_reads_the_stored_name_unchanged():
    metric = _metric(StoredMetricType.REVENUE, "purchase")
    metric.conversion_window_hours = 24
    assert metric_events(metric) == MetricEvents("purchase", 24)
    assert metric_events(_metric(StoredMetricType.CONVERSION, "")) is None
    assert metric_events(None) is None


# ---------------------------------------------------------------------------
# No response path reads through the accessor
# ---------------------------------------------------------------------------


def _stored_experiment(metric_type):
    """An experiment row in memory holding one metric of ``metric_type``."""
    experiment = Experiment(id=uuid.uuid4(), name="e", status="draft")
    metric = Metric(
        id=uuid.uuid4(),
        experiment_id=experiment.id,
        name="Orders per session",
        event_name="order_placed",
        metric_type=metric_type,
        is_primary=True,
    )
    experiment.metric_definitions = [metric]
    experiment.variants = []
    return experiment


@pytest.mark.parametrize("metric_type", ["ratio", "funnel", "mystery"])
def test_an_experiment_holding_any_kind_is_answered_with_its_stored_event(
    metric_type,
):
    experiment = _stored_experiment(metric_type)
    answer = ExperimentService(db=None)._experiment_to_dict(experiment, guardrails={})
    assert [m["event_name"] for m in answer["metrics"]] == ["order_placed"]
    assert [m["metric_type"] for m in answer["metrics"]] == [metric_type]
    library = SimpleNamespace(
        id=uuid.uuid4(),
        name="n",
        description=None,
        event_name="order_placed",
        metric_type=metric_type,
        lower_is_better=False,
        conversion_window_hours=None,
        archived_at=None,
        created_at=None,
        updated_at=None,
    )
    assert as_answer(library, 0)["event_name"] == "order_placed"


@pytest.mark.parametrize("metric_type", ["ratio", "mystery"])
def test_the_design_etag_hashes_the_stored_event(metric_type):
    experiment = _stored_experiment(metric_type)
    document = design_document(experiment, guardrails={})
    assert [m["event_name"] for m in document["metrics"]] == ["order_placed"]


#: The serialisers: each returns what is stored.
RESPONSES = (
    ExperimentService._experiment_to_dict,
    as_answer,
    design_document,
    audit_snapshot,
)
#: The dispatch's functions, which no serialiser calls. (The gate,
#: ``test_metric_reads_classified.py``, holds every caller of them.)
DISPATCH_NAMES = {
    "analysis_kind",
    "known_kind",
    "analysed_as_mean",
    "analysis_event_name",
    "single_event_name",
    "kind_of_type",
    "metric_events",
}


@pytest.mark.parametrize("function", RESPONSES, ids=lambda f: f.__qualname__)
def test_no_serialiser_names_the_dispatch(function):
    tree = ast.parse(textwrap.dedent(inspect.getsource(function)))
    called = {
        getattr(node.func, "attr", getattr(node.func, "id", None))
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
    }
    assert called & DISPATCH_NAMES == set()
