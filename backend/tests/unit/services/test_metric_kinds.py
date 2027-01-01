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
from backend.app.services.metric_definition import placeholder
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


STORED_KINDS_OF_LABELS = {
    "conversion": mk.PROPORTION,
    "revenue": mk.MEAN,
    "count": mk.MEAN,
    "duration": mk.MEAN,
    "custom": mk.MEAN,
}


@pytest.mark.parametrize("enum", [StoredMetricType, ApiMetricType])
def test_every_stored_type_is_a_proportion_or_a_mean(enum):
    """Every label is a proportion or a mean; the API's types add retention
    a ratio and a funnel (#2599), each stored as an existing label with its kind,
    never a label of its own."""
    kinds = {member.value: mk.analysis_kind(_metric(member)) for member in enum}
    expected = dict(STORED_KINDS_OF_LABELS)
    if enum is ApiMetricType:
        expected["retention"] = mk.RETENTION
        expected["ratio"] = mk.RATIO
        expected["funnel"] = mk.FUNNEL
    assert kinds == expected
    # The same by name, as a string column or a request would carry it.
    assert {name: mk.kind_of_type(name) for name in kinds} == kinds


@pytest.mark.parametrize("kind", [mk.RATIO, mk.FUNNEL, mk.RETENTION])
def test_a_stored_kind_decides_over_its_label(kind):
    """A row stores an existing label and its kind (#2599): the kind is what
    it is analysed as, whatever the label; a kind this version does not know
    is refused, never its label's."""
    for label in ("conversion", "count"):
        metric = _metric(label, kind=kind, definition={"event_name": "e"})
        assert mk.analysis_kind(metric) == kind
        assert mk.known_kind(metric) == kind
    unknown = _metric("conversion", kind="mystery")
    with pytest.raises(mk.MetricKindRefused) as refused:
        mk.analysis_kind(unknown)
    assert refused.value.unavailable_reason == mk.KIND_NOT_ANALYSED
    assert mk.known_kind(unknown) is None


def test_a_lost_definition_is_refused_with_its_own_reason():
    """A placeholder with no definition (an older release dropped it) is
    refused at every classification, with ``metric_definition_lost``; a
    delayed conversion (kind null, its definition set) is a proportion."""
    lost = _metric("conversion", placeholder(uuid.uuid4()), definition=None)
    with pytest.raises(mk.MetricKindRefused) as refused:
        mk.analysis_kind(lost)
    assert refused.value.unavailable_reason == mk.DEFINITION_LOST
    assert mk.known_kind(lost) is None
    assert mk.single_event_name(lost) is None
    delayed = _metric(
        "conversion",
        placeholder(uuid.uuid4()),
        definition={"event_name": "purchase"},
        delay_hours=24,
    )
    assert mk.analysis_kind(delayed) == mk.PROPORTION
    assert mk.analysis_event_name(delayed) == "purchase"


@pytest.mark.regression
@pytest.mark.parametrize(
    "metric_type, analysis",
    [
        ("revenue", "mean"),
        ("count", "mean"),
        ("duration", "mean"),
        ("custom", "mean"),
        ("conversion", "proportion"),
        ("retention", "proportion"),
        ("ratio", "proportion"),
        ("mystery", "proportion"),
    ],
)
def test_an_entry_the_results_refuse_names_the_kind_its_type_reads_as(
    metric_type, analysis
):
    """A refused metric's entry answers ``analysis`` ``mean`` for a mean type
    (a revenue metric with a lookback on a paused experiment), never the
    schema's default; any other type, a kind not analysed included, carries
    no analysis and answers the default. No variants either way (#2599)."""
    from backend.app.schemas.results import MetricResult
    from backend.app.services.analysis_service import AnalysisService

    metric = _metric(metric_type, is_primary=True, lower_is_better=False)
    refusal = mk.MetricKindRefused.window_not_computed(metric_type)
    entry = AnalysisService._unavailable_result(metric, refusal)
    assert (
        entry["variants"] == []
        and entry["unavailable_reason"] == mk.WINDOW_NOT_COMPUTED
    )
    assert ("analysis" in entry) is (analysis == "mean"), entry
    assert MetricResult.model_fields["analysis"].default == "proportion"
    assert entry.get("analysis", "proportion") == analysis


def test_results_kind_and_the_share_lead():
    """The results compute a proportion, a mean, retention, a ratio and a
    funnel (#2599), and refuse the rest; the criteria read a proportion,
    retention and a funnel as a share, a mean and a ratio in their own unit,
    and refuse any other kind."""
    assert mk.results_kind(_metric("conversion")) == mk.PROPORTION
    assert mk.results_kind(_metric("revenue")) == mk.MEAN
    assert mk.results_kind(_metric("retention")) == mk.RETENTION
    assert mk.results_kind(_metric("ratio")) == mk.RATIO
    assert mk.results_kind(_metric("funnel")) == mk.FUNNEL
    with pytest.raises(mk.MetricKindRefused):
        mk.results_kind(_metric("mystery"))
    assert mk.analysed_as_share(_metric("conversion")) is True
    assert mk.analysed_as_share(_metric("retention")) is True
    assert mk.analysed_as_share(_metric("count")) is False
    assert mk.analysed_as_share(_metric("ratio")) is False
    assert mk.analysed_as_share(_metric("funnel")) is True
    assert mk.analysed_as_share(None) is False
    with pytest.raises(mk.MetricKindRefused):
        mk.analysed_as_share(_metric("mystery"))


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


def test_metric_events_carries_the_windows_and_refuses_an_unplaced_one():
    """A delay and a lookback come with the events (#2599), and a retention
    metric is marked; a lookback or retention whose experiment's counting
    end is not recorded (paused) is refused with ``metric_window_not_computed``
    rather than placed anywhere."""
    running = SimpleNamespace(status="active", end_date=None)
    paused = SimpleNamespace(status="paused", end_date=None)
    delayed = _metric(
        "conversion",
        placeholder(uuid.uuid4()),
        definition={"event_name": "purchase"},
        delay_hours=48,
        experiment=paused,
    )
    assert metric_events(delayed) == MetricEvents("purchase", None, delay=48)
    looked = _metric("count", "open", lookback_hours=168, experiment=running)
    events = metric_events(looked)
    assert (events.lookback, events.until is not None) == (168, True)
    looked.experiment = paused
    with pytest.raises(mk.MetricKindRefused) as refused:
        metric_events(looked)
    assert refused.value.unavailable_reason == mk.WINDOW_NOT_COMPUTED
    retained = _metric(
        "retention",
        "visit",
        delay_hours=168,
        experiment=running,
    )
    retained.conversion_window_hours = 24
    assert metric_events(retained).retention is True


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
    "results_kind",
    "analysed_as_mean",
    "analysed_as_share",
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
