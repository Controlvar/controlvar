"""Every read of a metric's type or event name is classified (#2599).

How a metric is analysed is decided in one place,
``metric_kinds.analysis_kind``, and the event name an analysis reads comes
from one place, ``metric_kinds.analysis_event_name`` (which raises for a ratio
or a funnel). A read of ``metric_type`` or ``event_name`` anywhere else could
decide how a metric is analysed, or which events it counts, without them. So
this generates, from the source of ``backend/app`` and ``modules/backend/app``
(walking the filesystem, never asking git, so a copy with no ``.git`` and no
``modules/`` scans the same way), every read of either field in these forms:

* ``attribute``: ``x.metric_type`` read (not assigned);
* ``getattr``: ``getattr(x, "metric_type", ...)``;
* ``dict``: ``x["metric_type"]`` read, or ``x.get("metric_type")``;
* ``_get``: ``_get(x, "event_name")`` (``services/visual.py``'s name);
* ``get_field``: ``get_field(x, "event_name")`` (``schemas/visual.py``);
* ``helper``: any other call with the field's name as its second argument
  (``hasattr``, ``metric_kinds._field``, a validator's field list);
* ``list``: the field's name as an item of a tuple, list or set literal, which
  is how a column list is read field by field (``DESIGN_METRIC_COLUMNS``);

and two more that read a type without naming the field:

* ``type_name``: a call of ``metric_type_name`` or ``stored_type_name``;
* ``type_set``: the name ``MEAN_METRIC_TYPES`` or
  ``EVENT_COUNT_METRIC_TYPES``, the sets a type is tested against;

and requires the counts per ``(file::function, field, form)`` to equal
``INVENTORY`` exactly: a new read fails until it is classified here, and a
read that went away fails until its entry goes. Each entry has a class
(``CLASSES``) that says why the read may stay where it is.

What the scan cannot see: an attribute name built at runtime
(``getattr(x, name)`` with ``name`` computed), ``operator.attrgetter("metric_type")``
and any other call with the field's name as its first argument, a ``match``
statement's class or mapping pattern (``case Metric(metric_type=t)``,
``case {"event_name": n}``), a field read through a column list held
somewhere other than a literal, a Pydantic model reading the fields from a
row (``from_attributes``), the revisions under ``db/migrations`` (DDL, which
reads no metric row; left out), the frontend and ``backend/lambda``. None of
these is used on a metric in the tree today. A read the scan sees is
classified; that it is handled is what ``test_metric_kind_sweep.py`` shows
by running each site.

The reads are half of it: a site can also decide a metric's kind, or read
its events, by calling the dispatch. So a second inventory, ``CALLERS``,
holds every use of the dispatch's functions (``DISPATCH_FUNCTIONS``: every
public function of ``metric_kinds`` but its 422 handler, and
``event_matching.metric_events``, ``event_matching.ratio_events``, a ratio's
two sides, and ``event_matching.funnel_events``, a funnel's steps, #2599) per ``(file::function, function)``, with a
class (``CALLER_CLASSES``), and the scan must equal it exactly. A use is any
load of the name: a call, or the function passed on uncalled; a name imported
under an alias counts as the function's own. A response
(``RESPONSES``, and any caller classed ``RESPONSE``) answers what is stored,
so it may use none of the functions that raise for a kind (``RAISING``),
directly or through a function that does.

The indirect check follows one step from a response: a function it calls or
passes on uncalled (``map(helper, ...)``), resolved to the file that defines
it, the response's own file or the one it is imported from by name, and
refused when that function uses a raising one. A function of the same name
in another file is not the callee and is not refused (#2599).

What the callers inventory cannot see: a use through a variable (``f =
analysis_event_name`` in one function, ``f(m)`` in another: only the first is
counted, against the first function), ``getattr(metric_kinds, name)`` with a
computed name, a response reaching a raising function more than one step
away, a callee reached through an object whose class is defined in a third
file (``service.method()`` with ``service`` built elsewhere: resolved only
when ``method`` is defined in the response's own file), a response not named
in ``RESPONSES`` and not classed ``RESPONSE``, and the same trees the read
scan leaves out.

``metric_definition.py`` (#2599) is the stored definition itself: the
placeholder, the public event and type a response shows, and the writes.
Its reads are classed ``DEFINITION``; it never raises, so a response may use
it.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Set, Tuple

import pytest

pytestmark = [pytest.mark.smoke]

REPO_ROOT = Path(__file__).resolve().parents[3]
ROOTS = ("backend/app", "modules/backend/app")
#: DDL only: a revision reads no metric row (see the module docstring).
LEFT_OUT = tuple(f"{root}/db/migrations/" for root in ROOTS)

FIELDS = ("metric_type", "event_name")
TYPE_NAME_CALLS = ("metric_type_name", "stored_type_name")
TYPE_SETS = ("MEAN_METRIC_TYPES", "EVENT_COUNT_METRIC_TYPES")

Key = Tuple[str, str, str]  # ("<path>::<function>", field or name, form)

# The classes.
#: ``metric_kinds.py``: the dispatch and the accessor themselves.
DISPATCH = "the dispatch itself"
#: The stored type reported as text (a result's or an alert's ``metric_type``,
#: an error message), on a metric already classified; it chooses no analysis.
LABEL = "label"
#: Count against value inside the mean kind (``EVENT_COUNT_METRIC_TYPES``),
#: reached only after ``analysis_kind`` said mean.
WITHIN_MEAN = "within the mean kind"
#: ``sufficient_stats_analysis.py`` is frozen until PR-4 merges; its reads
#: are labels and ``metric_type_name`` itself, reached only through callers
#: that classify first.
FROZEN = "frozen file, reached after classification"
#: A response or a serialiser: it returns what is stored, and never reads
#: through the accessor (``test_no_response_path_reads_through_the_accessor``).
RESPONSE = "response returns what is stored"
#: A write, a copy or a request's own validation: what is sent or stored is
#: kept as it is.
WRITE = "write, copy or request validation"
#: The design etag hashes the stored row as stored (``BASE_ETAG`` pins it).
DESIGN = "design etag, the stored row"
#: Not an experiment metric's field: a tracked event's own name
#: (``Event.event_name``), ``MetricEvents.event_name`` (built by the
#: accessor), a raw or aggregated platform metric, a rollout guardrail, a
#: library metric, a visual goal, the power calculator's request, a
#: warehouse source.
OTHER = "not an experiment metric's field"
#: ``metric_definition.py`` (#2599): how a stored row's definition is read
#: (the placeholder, the public event and type) and written. Never raises.
DEFINITION = "the stored definition itself"

CLASSES = (
    DISPATCH,
    LABEL,
    WITHIN_MEAN,
    FROZEN,
    RESPONSE,
    WRITE,
    DESIGN,
    OTHER,
    DEFINITION,
)

_R = "backend/app/api/v1/endpoints/"
_S = "backend/app/services/"
_SC = "backend/app/schemas/"
_M = "backend/app/models/"
_W = "modules/backend/app/"

_MT, _EN = "metric_type", "event_name"
_MEAN, _COUNT = "MEAN_METRIC_TYPES", "EVENT_COUNT_METRIC_TYPES"
_A, _G, _D, _H, _L = "attribute", "getattr", "dict", "helper", "list"
_TN, _TS = "type_name", "type_set"

#: ``(path::function, field or name, form) -> (count, class)``.
INVENTORY: Dict[Key, Tuple[int, str]] = {
    # The dispatch and the accessor.
    (f"{_S}metric_kinds.py::<module>", _MEAN, _TS): (1, DISPATCH),
    (f"{_S}metric_kinds.py::stored_type_name", _MT, _H): (1, DISPATCH),
    (f"{_S}metric_kinds.py::analysis_kind", _MT, _TN): (1, DISPATCH),
    (f"{_S}metric_kinds.py::known_kind", _MT, _TN): (1, DISPATCH),
    # The stored definition (#2599): the placeholder, the public event and
    # type, the copy.
    (f"{_S}metric_definition.py::_first_event", _EN, _D): (3, DEFINITION),
    (f"{_S}metric_definition.py::copy_definition", _EN, _H): (1, DEFINITION),
    (f"{_S}metric_definition.py::definition_lost", _EN, _H): (1, DEFINITION),
    (f"{_S}metric_definition.py::public_event", _EN, _H): (1, DEFINITION),
    (f"{_S}metric_definition.py::public_type", _MT, _H): (1, DEFINITION),
    # Whether a metric holds a setting an earlier release does not read: its
    # stored kind, else the kind its type is stored with (#2599).
    (f"{_S}metric_definition.py::holds_a_new_setting", _MT, _H): (1, DEFINITION),
    # A ratio's definition (#2599): each side's event, the type a draft's
    # save sent (whether a stored ratio's or funnel's definition is carried
    # over), and the event a ratio sends against its numerator's, or a funnel
    # against its first step's.
    (f"{_S}metric_definition.py::_ratio_side", _EN, _D): (1, DEFINITION),
    (f"{_S}metric_definition.py::carried_over", _MT, _D): (1, DEFINITION),
    (f"{_S}metric_definition.py::definition_problem", _EN, _D): (2, DEFINITION),
    (f"{_S}metric_definition.py::definition_problem", _EN, _L): (2, DEFINITION),
    # The frozen file: labels in each result, and metric_type_name itself.
    (f"{_S}sufficient_stats_analysis.py::binomial_metric_result", _MT, _A): (
        3,
        FROZEN,
    ),
    (f"{_S}sufficient_stats_analysis.py::mean_metric_result", _MT, _A): (3, FROZEN),
    (f"{_S}sufficient_stats_analysis.py::metric_type_name", _MT, _A): (1, FROZEN),
    (f"{_S}sufficient_stats_analysis.py::per_user_mean_metric_result", _MT, _TN): (
        1,
        FROZEN,
    ),
    # mean_arms: each reader's refusal message names the type (the refusal
    # itself is analysis_kind's), and count against value inside the mean.
    (f"{_S}mean_arms.py::prepare_mean_arms", _MT, _TN): (1, LABEL),
    (f"{_S}mean_arms.py::prepare_mean_arms", _MEAN, _TS): (1, LABEL),
    (f"{_S}mean_arms.py::prepare_segment_mean_arms", _MT, _TN): (1, LABEL),
    (f"{_S}mean_arms.py::prepare_segment_mean_arms", _MEAN, _TS): (1, LABEL),
    (f"{_S}mean_arms.py::prepare_cuped_mean_arms", _MT, _TN): (1, LABEL),
    (f"{_S}mean_arms.py::prepare_cuped_mean_arms", _MEAN, _TS): (1, LABEL),
    (f"{_S}mean_arms.py::prepare_daily_mean_arms", _MT, _TN): (1, LABEL),
    (f"{_S}mean_arms.py::prepare_daily_mean_arms", _MEAN, _TS): (1, LABEL),
    (f"{_S}mean_arms.py::_covariate_values", _MT, _TN): (1, WITHIN_MEAN),
    (f"{_S}mean_arms.py::_covariate_values", _COUNT, _TS): (1, WITHIN_MEAN),
    (f"{_S}mean_arms.py::_daily_values", _MT, _TN): (1, WITHIN_MEAN),
    (f"{_S}mean_arms.py::_daily_values", _COUNT, _TS): (1, WITHIN_MEAN),
    (f"{_S}mean_arms.py::_read", _MT, _TN): (1, WITHIN_MEAN),
    (f"{_S}mean_arms.py::_read", _COUNT, _TS): (1, WITHIN_MEAN),
    (f"{_S}mean_arms.py::_value_map", _MT, _TN): (2, WITHIN_MEAN),
    (f"{_S}mean_arms.py::_value_map", _COUNT, _TS): (2, WITHIN_MEAN),
    # Labels: the sample size plan's metric_type.
    (f"{_R}results.py::get_sample_size_status", _MT, _G): (1, LABEL),
    # Responses and the audit record: the public event and type
    # (metric_definition), never the accessor. The audit's lists name the
    # fields, read through the public event and type (#2599).
    (f"{_S}audit_service.py::<module>", _EN, _L): (2, RESPONSE),
    (f"{_S}audit_service.py::<module>", _MT, _L): (2, RESPONSE),
    # Writes, copies and a request's own validation.
    (f"{_S}experiment_service.py::ExperimentService.clone_experiment", _MT, _A): (
        1,
        WRITE,
    ),
    (f"{_S}experiment_service.py::_with_stored_metric_types", _MT, _D): (1, WRITE),
    # #2599: the kind a sent type is stored with, and the event a new row's
    # definition is written from (metric_definition.store).
    (f"{_S}experiment_service.py::_stored_kinds", _MT, _D): (1, WRITE),
    (f"{_S}experiment_service.py::_new_metric", _EN, _D): (1, WRITE),
    # A bandit's lead it cannot optimise: the 422's location.
    (f"{_R}experiments.py::_bandit_lead_problem", _MT, _L): (1, WRITE),
    (f"{_S}library_metric_service.py::create_library_metric", _EN, _A): (1, WRITE),
    (f"{_S}library_metric_service.py::create_library_metric", _MT, _A): (1, WRITE),
    # A library metric's change: the public type and event it would have.
    (f"{_S}library_metric_service.py::update_library_metric", _EN, _D): (2, WRITE),
    (f"{_S}library_metric_service.py::update_library_metric", _MT, _D): (1, WRITE),
    # Whether its type is unchanged: a ratio or a funnel then keeps its
    # definition (#2599).
    (f"{_S}library_metric_service.py::_definition_after", _MT, _D): (1, WRITE),
    (f"{_SC}library_metric.py::<module>", _EN, _L): (1, WRITE),
    (f"{_SC}library_metric.py::<module>", _MT, _L): (1, WRITE),
    (f"{_SC}experiment.py::MetricBase.mean_metric_guardrail_alerts_only", _MT, _D): (
        1,
        WRITE,
    ),
    # The design etag.
    (f"{_S}visual.py::<module>", _EN, _L): (1, DESIGN),
    (f"{_S}visual.py::<module>", _MT, _L): (1, DESIGN),
    (f"{_S}visual.py::design_document", _EN, _D): (1, DESIGN),
    # Not an experiment metric's field.
    (f"{_R}power_calculator.py::compute_sample_size", _MT, _A): (2, OTHER),
    (f"{_R}tracking.py::_event_response", _EN, _A): (1, OTHER),
    (f"{_R}tracking.py::track_batch_one", _EN, _A): (1, OTHER),
    (f"{_R}tracking.py::track_one", _EN, _A): (1, OTHER),
    (f"{_M}metrics/metric.py::AggregatedMetric.__repr__", _MT, _A): (1, OTHER),
    (f"{_M}metrics/metric.py::AggregatedMetric.__table_args__", _MT, _H): (1, OTHER),
    (f"{_M}metrics/metric.py::RawMetric.__repr__", _MT, _A): (1, OTHER),
    (f"{_SC}library_metric.py::LibraryMetricUpdate.refuse_null", _EN, _H): (1, OTHER),
    (
        f"{_SC}power_calculator.py::SampleSizeRequest.validate_mean_requires_std",
        _MT,
        _A,
    ): (2, OTHER),
    (
        f"{_SC}power_calculator.py::SampleSizeRequest.validate_proportion_bounds",
        _MT,
        _A,
    ): (1, OTHER),
    (
        f"{_SC}rollout_schedule.py::RolloutGuardrailSettings.refuse_unstorable_text",
        _EN,
        _H,
    ): (1, OTHER),
    (f"{_SC}visual.py::VisualConfig._across", _EN, _A): (2, OTHER),
    (f"{_SC}visual.py::VisualConfig._across", _EN, _L): (1, OTHER),
    (f"{_SC}visual.py::_goal_event_names", _EN, _A): (1, OTHER),
    (f"{_SC}visual.py::_goal_event_names", _EN, "get_field"): (1, OTHER),
    (f"{_SC}visual.py::visual_write_problem", _EN, _L): (1, OTHER),
    (f"{_S}event_matching.py::MetricEvents.__post_init__", _EN, _A): (2, OTHER),
    (f"{_S}event_matching.py::any_conversion_event_filter", _EN, _A): (1, OTHER),
    (f"{_S}event_matching.py::conversion_event_filter", _EN, _A): (1, OTHER),
    (f"{_S}event_matching.py::metric_event_name", _EN, _A): (1, OTHER),
    # A funnel's steps (#2599): the tracked event's own name, and each step's
    # ``MetricEvents.event_name``.
    (f"{_S}event_matching.py::funnel_users", _EN, _A): (1, OTHER),
    (f"{_S}analysis_service.py::AnalysisService._funnel_arms", _EN, _A): (1, OTHER),
    (f"{_S}event_service.py::EventService._serialize", _EN, _A): (1, OTHER),
    (f"{_S}event_service.py::EventService.build_event", _EN, _D): (1, OTHER),
    # The tracked event's own name, paired with the field the reserved-prefix
    # refusal names (#2628).
    (f"{_S}event_service.py::EventService.build_event", _EN, _L): (1, OTHER),
    (f"{_S}event_service.py::EventService.count_events_by_experiment", _EN, _A): (
        1,
        OTHER,
    ),
    (f"{_S}event_service.py::EventService.get_events_by_experiment", _EN, _A): (
        1,
        OTHER,
    ),
    (f"{_S}event_service.py::EventService.get_events_by_user", _EN, _A): (1, OTHER),
    (f"{_S}event_service.py::EventService.track_event_once", _EN, _A): (1, OTHER),
    (f"{_S}metrics_service.py::MetricsService.aggregate_metrics", _MT, _A): (6, OTHER),
    (f"{_S}metrics_service.py::MetricsService.get_aggregated_metrics", _MT, _A): (
        4,
        OTHER,
    ),
    (f"{_S}metrics_service.py::MetricsService.get_metrics_summary", _MT, _A): (
        4,
        OTHER,
    ),
    (f"{_S}metrics_service.py::MetricsService.record_metric", _MT, _A): (1, OTHER),
    (f"{_S}metrics_service.py::_delete_other_total_keys", _MT, _A): (1, OTHER),
    (f"{_S}results_batch.py::_event_names", _EN, _A): (1, OTHER),
    (f"{_S}results_batch.py::load_rows", _EN, _A): (1, OTHER),
    (f"{_S}results_batch.py::metric_rows", _EN, _A): (3, OTHER),
    (f"{_S}rollout_guardrails.py::_act", _MT, _A): (1, OTHER),
    (f"{_S}rollout_guardrails.py::_alert", _EN, _A): (2, OTHER),
    (f"{_S}rollout_guardrails.py::_check_and_record", _EN, _A): (1, OTHER),
    (f"{_S}rollout_guardrails.py::_check_and_record", _MT, _A): (2, OTHER),
    (f"{_S}rollout_guardrails.py::_context", _EN, _A): (1, OTHER),
    (f"{_S}rollout_guardrails.py::evaluated_locally", _MT, _A): (1, OTHER),
    (f"{_S}rollout_guardrails.py::read_groups", _MT, _A): (1, OTHER),
    (f"{_S}rollout_service.py::<module>", _EN, _L): (1, OTHER),
    (f"{_S}rollout_service.py::<module>", _MT, _L): (1, OTHER),
    (f"{_S}safety_service.py::SafetyService.get_error_metrics", _MT, _A): (1, OTHER),
    (f"{_S}safety_service.py::SafetyService.get_latency_metrics", _MT, _A): (
        1,
        OTHER,
    ),
    (f"{_S}stale_flags.py::any_evaluation_since", _MT, _A): (1, OTHER),
    (f"{_S}stale_flags.py::evaluated_flag_ids", _MT, _A): (1, OTHER),
    (f"{_S}visual.py::visual_start_problem", _EN, _A): (2, OTHER),
    # The modules' warehouse sources: their own metric_type, never a Metric's.
    (f"{_W}api/v1/endpoints/warehouse_analysis.py::_apply_source", _MT, _A): (
        1,
        OTHER,
    ),
    (f"{_W}api/v1/endpoints/warehouse_analysis.py::preview_source", _MT, _A): (
        1,
        OTHER,
    ),
    (f"{_W}api/v1/endpoints/warehouse_analysis.py::source_out", _MT, _A): (1, OTHER),
    (f"{_W}api/v1/endpoints/warehouse_analysis.py::start_run", _MT, _A): (1, OTHER),
    (
        f"{_W}schemas/warehouse_sources.py::_MetricSourceBody._value_fits_type",
        _MT,
        _A,
    ): (
        1,
        OTHER,
    ),
    (f"{_W}services/warehouse_query_builder.py::_check_metric", _MT, _A): (2, OTHER),
    (f"{_W}services/warehouse_query_builder.py::_check_metric", _MT, _H): (1, OTHER),
    (f"{_W}services/warehouse_query_builder.py::build_metric_preview_query", _MT, _A): (
        1,
        OTHER,
    ),
    (f"{_W}services/warehouse_query_builder.py::build_metric_query", _MT, _A): (
        1,
        OTHER,
    ),
    (f"{_W}services/warehouse_runner.py::_metric_result", _MT, _A): (2, OTHER),
    (f"{_W}services/warehouse_runner.py::_not_computed", _MT, _A): (1, OTHER),
    (f"{_W}services/warehouse_source_service.py::metric_mapping", _MT, _A): (1, OTHER),
    (f"{_W}services/warehouse_source_service.py::stored_definition", _MT, _A): (
        1,
        OTHER,
    ),
}


def _qualnames(tree: ast.AST) -> Dict[int, str]:
    """``id(node) -> qualified name`` of the innermost def or class holding it."""
    owner: Dict[int, str] = {}

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = f"{prefix}{child.name}"
                for sub in ast.walk(child):
                    owner[id(sub)] = name
                visit(child, f"{name}.")
            else:
                visit(child, prefix)

    visit(tree, "")
    return owner


def _text(node: Optional[ast.AST]) -> Optional[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _called(func: ast.AST) -> Optional[str]:
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return None


def _form(node: ast.AST) -> Optional[Tuple[str, str]]:
    """``(field or name, form)`` when ``node`` is a read in one of the forms."""
    if isinstance(node, ast.Attribute) and node.attr in FIELDS:
        if isinstance(node.ctx, ast.Load):
            return node.attr, "attribute"
        return None
    if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load):
        name = _text(node.slice)
        return (name, "dict") if name in FIELDS else None
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return None
    if (
        isinstance(node, ast.Name)
        and node.id in TYPE_SETS
        and isinstance(node.ctx, ast.Load)
    ):
        return node.id, "type_set"
    if not isinstance(node, ast.Call):
        return None
    called = _called(node.func)
    second = _text(node.args[1]) if len(node.args) >= 2 else None
    if called in TYPE_NAME_CALLS:
        return "metric_type", "type_name"
    if called == "get" and isinstance(node.func, ast.Attribute) and node.args:
        name = _text(node.args[0])
        if name in FIELDS:
            return name, "dict"
    if second in FIELDS:
        if called in ("getattr", "_get", "get_field"):
            return second, called
        return second, "helper"
    return None


def _literal_items(node: ast.AST) -> List[str]:
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return [t for t in (_text(e) for e in node.elts) if t in FIELDS]
    return []


def reads_in(source: str) -> Iterator[Tuple[str, str, str, int]]:
    """``(function, field or name, form, line)`` of each read in ``source``."""
    tree = ast.parse(source)
    owner = _qualnames(tree)
    for node in ast.walk(tree):
        found = _form(node)
        if found is not None:
            yield owner.get(id(node), "<module>"), found[0], found[1], node.lineno
        for item in _literal_items(node):
            yield owner.get(id(node), "<module>"), item, "list", node.lineno


def _sources() -> Dict[str, str]:
    """Display path -> source of every scanned file, from the filesystem."""
    return {
        str(p.relative_to(REPO_ROOT)): p.read_text(encoding="utf-8")
        for root in ROOTS
        if (REPO_ROOT / root).is_dir()
        for p in sorted((REPO_ROOT / root).rglob("*.py"))
        if not str(p.relative_to(REPO_ROOT)).startswith(LEFT_OUT)
    }


def scan(files: Optional[Dict[str, str]] = None) -> Dict[Key, int]:
    """``(path::function, field or name, form) -> count`` over the trees.

    ``files`` maps a display path to source, for the scanner's own test.
    """
    if files is None:
        files = _sources()
    counts: Dict[Key, int] = {}
    for display, source in files.items():
        for function, name, form, _ in reads_in(source):
            key = (f"{display}::{function}", name, form)
            counts[key] = counts.get(key, 0) + 1
    return counts


def _present(key: Key) -> bool:
    return (REPO_ROOT / key[0].split("::", 1)[0]).is_file()


def test_the_scan_reads_the_backend():
    """A copy whose tree is missing or empty must not pass for want of reads."""
    files = list((REPO_ROOT / "backend" / "app").rglob("*.py"))
    assert len(files) > 100, f"backend/app holds {len(files)} files"
    found = scan()
    assert (f"{_S}metric_definition.py::public_event", "event_name", "helper") in (
        found
    )


def test_every_read_of_a_metric_type_or_event_name_is_classified():
    found = scan()
    expected = {key: n for key, (n, _) in INVENTORY.items() if _present(key)}
    unclassified = sorted(f"{k} x{n}" for k, n in found.items() if k not in expected)
    stale = sorted(f"{k} x{n}" for k, n in expected.items() if k not in found)
    moved = sorted(
        f"{k}: {expected[k]} classified, {n} found"
        for k, n in found.items()
        if k in expected and expected[k] != n
    )
    assert unclassified == [], (
        "unclassified read of a metric's type or event name: "
        f"{unclassified}. Dispatch through metric_kinds.analysis_kind, read an "
        "analysed event through metric_kinds.analysis_event_name, or classify "
        "it in INVENTORY with its reason."
    )
    assert moved == [], f"a classified site's reads changed: {moved}"
    assert stale == [], f"classified but no longer read: {stale}"


def test_every_entry_has_a_class():
    assert {why for _, why in INVENTORY.values()} <= set(CLASSES)


def test_the_dispatch_and_the_accessor_are_the_only_dispatch_reads():
    """The accessor reads a metric's event through
    ``metric_definition.public_event`` (#2599), whose reads are the stored
    definition's own (``DEFINITION``), all in that one file."""
    dispatch = {key[0] for key, (_, why) in INVENTORY.items() if why == DISPATCH}
    assert dispatch == {
        f"{_S}metric_kinds.py::stored_type_name",
        f"{_S}metric_kinds.py::analysis_kind",
        f"{_S}metric_kinds.py::known_kind",
        f"{_S}metric_kinds.py::<module>",
    }
    definition = {
        key[0].split("::", 1)[0]
        for key, (_, why) in INVENTORY.items()
        if why == DEFINITION
    }
    assert definition == {f"{_S}metric_definition.py"}


def test_the_scanner_sees_each_form():
    forms = {
        "attribute": "def f(m):\n    return m.metric_type\n",
        "getattr": "def f(m):\n    return getattr(m, 'metric_type', None)\n",
        "dict": "def f(m):\n    return m['metric_type']\n",
        "get": "def f(m):\n    return m.get('event_name')\n",
        "_get": "def f(m):\n    return _get(m, 'event_name')\n",
        "get_field": "def f(m):\n    return get_field(m, 'event_name')\n",
        "helper": "def f(m):\n    return hasattr(m, 'event_name')\n",
        "list": "def f(m):\n    return [getattr(m, c) for c in ('a', 'event_name')]\n",
        "type_name": "def f(m):\n    return metric_type_name(m)\n",
        "type_set": "def f(m):\n    return m in MEAN_METRIC_TYPES\n",
        "event attribute": "def f(m):\n    return m.event_name\n",
    }
    for form, source in forms.items():
        found = scan({"backend/app/services/plant.py": source})
        assert [k[0] for k in found] == ["backend/app/services/plant.py::f"], form
    quiet = (
        "def g(m):\n"
        "    m.metric_type = 1\n"
        "    '''metric_type'''\n"
        "    return {'metric_type': 1}\n"
    )
    assert scan({"backend/app/services/quiet.py": quiet}) == {}


# ---------------------------------------------------------------------------
# The callers inventory: every use of the dispatch's functions
# ---------------------------------------------------------------------------

METRIC_KINDS = f"{_S}metric_kinds.py"
EVENT_MATCHING = f"{_S}event_matching.py"
#: Public functions of metric_kinds that are not the dispatch: the app's 422
#: handler, which ``main.py`` registers and nothing calls.
NOT_DISPATCH = ("metric_kind_refused_handler",)
#: The event readers of event_matching: ``metric_events``, which reads
#: through the accessor, and ``ratio_events`` and ``funnel_events`` (#2599), a
#: ratio's two sides and a funnel's steps from its definition, each refusing
#: every other kind.
EVENT_READERS = ("metric_events", "ratio_events", "funnel_events")
#: Every public function of metric_kinds but ``NOT_DISPATCH``
#: (``test_the_dispatch_functions_are_every_public_one``), and
#: ``EVENT_READERS``.
DISPATCH_FUNCTIONS = (
    "stored_type_name",
    "kind_of_type",
    "analysis_kind",
    "known_kind",
    "results_kind",
    "analysed_as_mean",
    "analysed_as_share",
    "analysis_event_name",
    "single_event_name",
    *EVENT_READERS,
)
#: Those that raise for a kind: ``MetricKindRefused``, or the accessor's
#: ``MultiEventMetricRead`` (``metric_events`` reads through it;
#: ``ratio_events`` refuses every kind but a ratio, ``funnel_events`` every
#: kind but a funnel). A response uses none of
#: them; ``stored_type_name``, ``known_kind`` and ``single_event_name`` never
#: raise.
RAISING = (
    "kind_of_type",
    "analysis_kind",
    "results_kind",
    "analysed_as_mean",
    "analysed_as_share",
    "analysis_event_name",
    *EVENT_READERS,
)

# The callers' classes, besides DISPATCH, LABEL, RESPONSE and WRITE above.
#: An analysis site's own dispatch: it handles each kind it admits and
#: refuses the rest (``test_metric_kind_sweep.py`` runs each site).
CLASSIFY = "an analysis site's dispatch"
#: Reads a metric's events through the accessor, reached only after its
#: caller classified the metric (the sweeps show it).
READ = "reads after its caller classified"
#: Never raises: admits some kinds and answers the rest (``known_kind``), or
#: a name that matches nothing for a multi-event kind (``single_event_name``).
CHECK = "a check that never raises"

CALLER_CLASSES = (DISPATCH, CLASSIFY, READ, CHECK, LABEL, RESPONSE, WRITE)

#: The functions that answer what is stored: each uses no ``RAISING``
#: function, directly or through a function that does.
RESPONSES = (
    f"{_S}experiment_service.py::ExperimentService._experiment_to_dict",
    f"{_S}library_metric_service.py::as_answer",
    f"{_S}visual.py::design_document",
    f"{_S}audit_service.py::audit_snapshot",
)

CallerKey = Tuple[str, str]  # ("<path>::<function>", dispatch function)

_MK, _AM, _AK, _KT = "known_kind", "analysed_as_mean", "analysis_kind", "kind_of_type"
_AE, _ME, _SE, _ST = (
    "analysis_event_name",
    "metric_events",
    "single_event_name",
    "stored_type_name",
)
_RE, _FE = "ratio_events", "funnel_events"

#: ``(path::function, dispatch function) -> (count, class)``.
CALLERS: Dict[CallerKey, Tuple[int, str]] = {
    # The dispatch itself, and metric_events reading through the accessor.
    (f"{METRIC_KINDS}::analysed_as_mean", _AK): (1, DISPATCH),
    (f"{METRIC_KINDS}::analysis_event_name", _AK): (1, DISPATCH),
    (f"{METRIC_KINDS}::analysis_kind", _KT): (1, DISPATCH),
    (f"{METRIC_KINDS}::analysis_kind", _ST): (1, DISPATCH),
    (f"{METRIC_KINDS}::known_kind", _ST): (1, DISPATCH),
    (f"{METRIC_KINDS}::single_event_name", _AE): (1, DISPATCH),
    (f"{METRIC_KINDS}::single_event_name", _AK): (1, DISPATCH),
    (f"{METRIC_KINDS}::results_kind", _AK): (1, DISPATCH),
    (f"{METRIC_KINDS}::analysed_as_share", _AK): (1, DISPATCH),
    (f"{EVENT_MATCHING}::metric_events", _AE): (1, DISPATCH),
    # A retention metric is marked as one (#2599).
    (f"{EVENT_MATCHING}::metric_events", _AK): (1, DISPATCH),
    # Whether metric_events would refuse a window with no end, answered
    # without raising for the interaction pair (#2599 fix round 1).
    (f"{EVENT_MATCHING}::window_end_missing", _MK): (1, CHECK),
    # A ratio's two sides (#2599): every other kind refused first.
    (f"{EVENT_MATCHING}::ratio_events", _AK): (1, DISPATCH),
    # A funnel's steps (#2599), likewise.
    (f"{EVENT_MATCHING}::funnel_events", _AK): (1, DISPATCH),
    # A ratio's per-user totals, read only for a metric its caller classified
    # as a ratio (ratio_events refuses any other).
    (f"{_S}ratio_arms.py::prepare_ratio_arms", _RE): (1, READ),
    # The results routes.
    (f"{_R}results.py::_compute_dimensional_breakdown", _AM): (1, CLASSIFY),
    (f"{_R}results.py::_compute_dimensional_breakdown", _ME): (1, READ),
    (f"{_R}results.py::_cuped_mean_rows", _ME): (1, READ),
    (f"{_R}results.py::_cuped_rows", _AM): (2, CLASSIFY),
    (f"{_R}results.py::_cuped_rows", _AE): (1, READ),
    (f"{_R}results.py::_cuped_rows", _ME): (1, READ),
    (f"{_R}results.py::_get_sequential_data._count_conversions", _ME): (1, READ),
    (f"{_R}results.py::_metric_is_proportion", _AK): (1, CLASSIFY),
    (f"{_R}results.py::_no_day_winsorization", _AM): (1, CLASSIFY),
    (f"{_R}results.py::_sequential_analysis", _AM): (1, CLASSIFY),
    # A ratio lead is read with its own always-valid test (#2599).
    (f"{_R}results.py::_sequential_analysis", _AK): (1, CLASSIFY),
    (f"{_R}results.py::get_cuped_results_data", _AM): (1, CLASSIFY),
    (f"{_R}results.py::get_sample_size_status", _AM): (1, CLASSIFY),
    (f"{_R}results.py::get_sample_size_status", _ME): (2, READ),
    # Decision criteria on a create and a draft's PUT: read with the lead's
    # kind, a share's absolute target bounded by 1 (#2598, #2599).
    (f"{_R}experiments.py::_criteria_problem", "analysed_as_share"): (1, CLASSIFY),
    # A bandit's lead it can optimise (#2599): a proportion or a mean, with
    # no delay and no lookback.
    (f"{_R}experiments.py::_bandit_lead_problem", _MK): (1, CHECK),
    # The bandit's lead.
    (
        "backend/app/core/bandit_scheduler.py::BanditScheduler._primary_metric_events",
        _AM,
    ): (1, CLASSIFY),
    (
        "backend/app/core/bandit_scheduler.py::BanditScheduler._primary_metric_events",
        _ME,
    ): (1, READ),
    # A guardrail request's own type, always one of the stored types.
    (f"{_SC}experiment.py::MetricBase.mean_metric_guardrail_alerts_only", _KT): (
        1,
        WRITE,
    ),
    # Visual goals: a goal's name against a metric's one event.
    (f"{_SC}visual.py::visual_write_problem", _SE): (1, CHECK),
    (f"{_S}visual.py::visual_start_problem", _SE): (1, CHECK),
    # AnalysisService.
    (f"{_S}analysis_service.py::AnalysisService._bayesian_observations", _ME): (
        1,
        READ,
    ),
    (f"{_S}analysis_service.py::AnalysisService._daily_entries", _ME): (1, READ),
    (f"{_S}analysis_service.py::AnalysisService._decided", "analysed_as_share"): (
        1,
        CLASSIFY,
    ),
    # The results, per metric (#2599): each classified, then its window
    # placed, before any event is read; a refused one answers its own entry.
    (f"{_S}analysis_service.py::AnalysisService._results_plan", "results_kind"): (
        1,
        CLASSIFY,
    ),
    (f"{_S}analysis_service.py::AnalysisService._results_plan", _ME): (1, READ),
    # A ratio's window is placed through its own reader (#2599).
    (f"{_S}analysis_service.py::AnalysisService._results_plan", _RE): (1, READ),
    # So is a funnel's, and its counts per step are read for a metric the
    # plan classified as a funnel (#2599).
    (f"{_S}analysis_service.py::AnalysisService._results_plan", _FE): (1, READ),
    (f"{_S}analysis_service.py::AnalysisService._funnel_arms", _FE): (1, READ),
    (f"{_S}analysis_service.py::AnalysisService._unavailable_raw", _SE): (1, CHECK),
    (f"{_S}analysis_service.py::AnalysisService._ratio_raw", _SE): (1, CHECK),
    (f"{_S}analysis_service.py::AnalysisService._experiment_totals", _ME): (1, READ),
    # A refused metric's entry names the kind its type reads as, a mean or
    # the default (#2599 fix round 1); known_kind never raises.
    (f"{_S}analysis_service.py::AnalysisService._unavailable_result", _MK): (
        1,
        CHECK,
    ),
    # A ratio's converting users are its numerator's (#2599).
    (f"{_S}analysis_service.py::AnalysisService._experiment_totals", _RE): (1, READ),
    # A funnel's are the users who did every step (#2599).
    (f"{_S}analysis_service.py::AnalysisService._experiment_totals", _FE): (1, READ),
    # The totals count only the metrics the results analyse (#2599); every
    # other one is left out before its events are read.
    (f"{_S}analysis_service.py::AnalysisService._experiment_totals", _MK): (
        1,
        CHECK,
    ),
    (f"{_S}analysis_service.py::AnalysisService.calculate_metric_results", _AE): (
        1,
        READ,
    ),
    (f"{_S}analysis_service.py::AnalysisService.calculate_metric_results", _ME): (
        1,
        READ,
    ),
    (f"{_S}analysis_service.py::AnalysisService.compute_bayesian_results", _AM): (
        1,
        CLASSIFY,
    ),
    # A ratio lead is read with its own posterior (#2599).
    (f"{_S}analysis_service.py::AnalysisService.compute_bayesian_results", _AK): (
        1,
        CLASSIFY,
    ),
    (f"{_S}analysis_service.py::AnalysisService.get_daily_results", _AM): (
        1,
        CLASSIFY,
    ),
    (f"{_S}analysis_service.py::AnalysisService.get_segmented_results", _AM): (
        1,
        CLASSIFY,
    ),
    (f"{_S}analysis_service.py::AnalysisService.get_segmented_results", _ME): (
        4,
        READ,
    ),
    (f"{_S}analysis_service.py::AnalysisService.select_statistical_test", _KT): (
        1,
        CLASSIFY,
    ),
    # Experiment guardrails. The alert's wording reads the metric's kind
    # (known_kind), never its stored label (#2599).
    (f"{_S}experiment_guardrails.py::_check_and_record", _AM): (1, CLASSIFY),
    (f"{_S}experiment_guardrails.py::measure", _AM): (1, CLASSIFY),
    (f"{_S}experiment_guardrails.py::newest_event_at", _ME): (1, READ),
    (f"{_S}experiment_guardrails.py::_record", _SE): (1, CHECK),
    (f"{_S}experiment_guardrails.py::_record", _MK): (1, CHECK),
    # The interaction pair: proportions only.
    (
        f"{_S}interaction_detection_service.py::InteractionDetectionService._rows_for",
        _ME,
    ): (1, READ),
    (f"{_S}interaction_detection_service.py::_is_proportion", _MK): (1, CHECK),
    # The mean readers: their guard, the CUPED covariate, their reads.
    (f"{_S}mean_arms.py::_a_mean_metric", _MK): (1, CHECK),
    (f"{_S}mean_arms.py::_covariate_values", _AM): (1, CLASSIFY),
    (f"{_S}mean_arms.py::_value_map", _ME): (3, READ),
    (f"{_S}mean_arms.py::prepare_cuped_mean_arms", _ME): (1, READ),
    (f"{_S}mean_arms.py::prepare_daily_mean_arms", _ME): (1, READ),
    (f"{_S}mean_arms.py::prepare_mean_arms", _ME): (1, READ),
    (f"{_S}mean_arms.py::prepare_segment_mean_arms", _ME): (1, READ),
    # The export's batched results: an experiment with a metric that is not
    # a plain mean or proportion is computed alone first (#2599); the rest
    # are read for plain experiments only.
    (f"{_S}results_batch.py::_plain", _MK): (1, CHECK),
    (f"{_S}results_batch.py::_metric_events", _ME): (1, READ),
    (f"{_S}results_batch.py::_reads_legacy", _ME): (1, READ),
    (f"{_S}results_batch.py::_windowed", _ME): (1, READ),
    # The live stream and the segment view.
    (
        f"{_S}results_streaming_service.py::ResultsStreamingService._compute_variant_results",
        _AM,
    ): (2, CLASSIFY),
    (
        f"{_S}results_streaming_service.py::ResultsStreamingService._compute_variant_results",
        _ME,
    ): (1, READ),
    (f"{_S}segment_results.py::segment_results", _AM): (1, CLASSIFY),
    (f"{_S}segment_results.py::_metric_counts", _ME): (1, READ),
    (f"{_S}segment_results.py::_summary", _ME): (1, READ),
}


def _aliases(tree: ast.AST, names: Tuple[str, ...]) -> Dict[str, str]:
    """``local name -> dispatch function`` for each name and each import of
    one under another name (``from ... import known_kind as kk``)."""
    found = {name: name for name in names}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name in names and alias.asname:
                    found[alias.asname] = alias.name
    return found


def uses_in(source: str) -> Iterator[Tuple[str, str, int]]:
    """``(function, dispatch function, line)`` of each use in ``source``: a
    load of the name, called or passed on. Imports and definitions are not
    uses."""
    tree = ast.parse(source)
    owner = _qualnames(tree)
    local = _aliases(tree, DISPATCH_FUNCTIONS)
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            name = local.get(node.id)
        elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
            name = node.attr if node.attr in DISPATCH_FUNCTIONS else None
        else:
            continue
        if name is not None:
            yield owner.get(id(node), "<module>"), name, node.lineno


def scan_callers(files: Optional[Dict[str, str]] = None) -> Dict[CallerKey, int]:
    """``(path::function, dispatch function) -> count`` over the trees."""
    if files is None:
        files = _sources()
    counts: Dict[CallerKey, int] = {}
    for display, source in files.items():
        for function, name, _ in uses_in(source):
            key = (f"{display}::{function}", name)
            counts[key] = counts.get(key, 0) + 1
    return counts


def _function_node(tree: ast.AST, qualname: str) -> Optional[ast.AST]:
    """The def ``qualname`` (``Class.method`` or ``function``) in ``tree``."""
    body = getattr(tree, "body", [])
    node: Optional[ast.AST] = None
    for part in qualname.split("."):
        node = next(
            (
                child
                for child in body
                if isinstance(
                    child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
                )
                and child.name == part
            ),
            None,
        )
        if node is None:
            return None
        body = node.body
    return node


def _imported_from(tree: ast.AST) -> Dict[str, Tuple[Set[str], str]]:
    """``local name -> (display paths it may be imported from, its own
    name)`` for each ``from module import name [as local]``: the module's own
    file (a function or a class of it) and the submodule's (a module imported
    by name)."""
    found: Dict[str, Tuple[Set[str], str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            base = node.module.replace(".", "/")
            for alias in node.names:
                paths = {f"{base}.py", f"{base}/__init__.py", f"{base}/{alias.name}.py"}
                found[alias.asname or alias.name] = (paths, alias.name)
    return found


def _defined_names(tree: ast.AST) -> Set[str]:
    """Every function and method name defined in the file, at any depth."""
    return {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def _base_name(node: ast.AST) -> Optional[str]:
    """The name an attribute chain starts from: ``a`` in ``a.b.c`` and in
    ``a(...).b``; None for anything else."""
    while isinstance(node, (ast.Attribute, ast.Call)):
        node = node.value if isinstance(node, ast.Attribute) else node.func
    return node.id if isinstance(node, ast.Name) else None


def _callees(node: ast.AST, path: str, tree: ast.AST) -> Set[Tuple[str, str]]:
    """``(display path, name)`` of each function ``node`` calls or passes on
    uncalled (a load of its name), resolved to the file that defines it: the
    response's own file when it defines that name, else the file it is
    imported from by name (directly, or as the attribute of a class or module
    imported by name). A name resolved to neither is not counted."""
    imported = _imported_from(tree)
    defined = _defined_names(tree)
    found: Set[Tuple[str, str]] = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load):
            if sub.id in defined:
                found.add((path, sub.id))
            paths, own = imported.get(sub.id, ((), sub.id))
            found.update((candidate, own) for candidate in paths)
        elif isinstance(sub, ast.Attribute) and isinstance(sub.ctx, ast.Load):
            if sub.attr in defined:
                found.add((path, sub.attr))
            base = _base_name(sub.value)
            paths, _ = imported.get(base, ((), None)) if base else ((), None)
            found.update((candidate, sub.attr) for candidate in paths)
    return found


def response_problems(
    found: Dict[CallerKey, int],
    responses: Tuple[str, ...],
    files: Dict[str, str],
) -> List[str]:
    """Each response that uses a raising function, directly or through a
    function that uses one: one it calls or passes on uncalled, resolved to
    the file that defines it (``_callees``), so a function of the same name
    in another file is not taken for it."""
    problems = sorted(
        f"{fn} uses {name}"
        for (fn, name) in found
        if fn in responses and name in RAISING
    )
    raising_users = {
        (fn.split("::", 1)[0], fn.split("::", 1)[1].rsplit(".", 1)[-1])
        for (fn, name) in found
        if name in RAISING and not fn.startswith(f"{METRIC_KINDS}::")
    }
    for response in responses:
        path, qualname = response.split("::", 1)
        if path not in files:
            continue
        tree = ast.parse(files[path])
        node = _function_node(tree, qualname)
        if node is None:
            problems.append(f"{response} is not defined")
            continue
        callees = _callees(node, path, tree)
        through = sorted({callee[1] for callee in callees if callee in raising_users})
        if through:
            problems.append(f"{response} calls {through}, which use a raising function")
    return problems


def test_every_use_of_the_dispatch_is_classified():
    found = scan_callers()
    expected = {key: n for key, (n, _) in CALLERS.items() if _present((key[0], "", ""))}
    unclassified = sorted(f"{k} x{n}" for k, n in found.items() if k not in expected)
    stale = sorted(f"{k} x{n}" for k, n in expected.items() if k not in found)
    moved = sorted(
        f"{k}: {expected[k]} classified, {n} found"
        for k, n in found.items()
        if k in expected and expected[k] != n
    )
    assert unclassified == [], (
        f"unclassified use of the dispatch: {unclassified}. Classify it in "
        "CALLERS with its reason (a response may use no raising function)."
    )
    assert moved == [], f"a classified caller's uses changed: {moved}"
    assert stale == [], f"classified but no longer used: {stale}"


def test_every_caller_has_a_class():
    assert {why for _, why in CALLERS.values()} <= set(CALLER_CLASSES)


def test_the_dispatch_functions_are_every_public_one():
    tree = ast.parse((REPO_ROOT / METRIC_KINDS).read_text(encoding="utf-8"))
    public = {
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and not node.name.startswith("_")
    }
    assert public == (set(DISPATCH_FUNCTIONS) - set(EVENT_READERS)) | set(NOT_DISPATCH)
    assert set(RAISING) < set(DISPATCH_FUNCTIONS)
    matching = ast.parse((REPO_ROOT / EVENT_MATCHING).read_text(encoding="utf-8"))
    for reader in EVENT_READERS:
        assert _function_node(matching, reader) is not None, reader


def test_only_metric_kinds_and_the_event_readers_are_the_dispatch():
    dispatch = {key[0] for key, (_, why) in CALLERS.items() if why == DISPATCH}
    assert all(
        fn.startswith(f"{METRIC_KINDS}::")
        or fn in {f"{EVENT_MATCHING}::{reader}" for reader in EVENT_READERS}
        for fn in dispatch
    ), dispatch


def test_no_response_uses_a_raising_function():
    classed = sorted(
        f"{fn} uses {name}"
        for (fn, name), (_, why) in CALLERS.items()
        if why == RESPONSE and name in RAISING
    )
    assert classed == [], f"a response may use no raising function: {classed}"
    files = _sources()
    responses = tuple(
        sorted(
            set(RESPONSES)
            | {fn for (fn, _), (_, why) in CALLERS.items() if why == RESPONSE}
        )
    )
    problems = response_problems(scan_callers(files), responses, files)
    assert problems == [], (
        f"a response uses a raising function: {problems}. A response answers "
        "what is stored; read the stored field, or single_event_name."
    )


def test_the_callers_scanner_sees_each_use():
    uses = {
        "call": "def f(m):\n    return known_kind(m)\n",
        "attribute": "def f(m):\n    return mk.known_kind(m)\n",
        "passed on": "def f(ms):\n    return list(map(known_kind, ms))\n",
        "alias": (
            "from backend.app.services.metric_kinds import known_kind as kk\n"
            "def f(m):\n    return kk(m)\n"
        ),
    }
    for use, source in uses.items():
        found = scan_callers({"backend/app/services/plant.py": source})
        assert found == {("backend/app/services/plant.py::f", "known_kind"): 1}, use
    quiet = (
        "from backend.app.services.metric_kinds import known_kind\n"
        "def known_kind_label(m):\n"
        "    '''known_kind'''\n"
        "    return m.known_kind_text\n"
    )
    assert scan_callers({"backend/app/services/quiet.py": quiet}) == {}


def test_the_response_check_sees_a_direct_and_an_indirect_use():
    files = {
        "backend/app/services/plant.py": (
            "def answer(m):\n    return analysis_event_name(m)\n"
            "def helper(m):\n    return analysed_as_mean(m)\n"
            "def indirect(m):\n    return helper(m)\n"
            "def fine(m):\n    return single_event_name(m)\n"
        )
    }
    found = scan_callers(files)
    plant = "backend/app/services/plant.py"
    assert response_problems(found, (f"{plant}::answer",), files) == [
        f"{plant}::answer uses analysis_event_name"
    ]
    assert response_problems(found, (f"{plant}::indirect",), files) == [
        f"{plant}::indirect calls ['helper'], which use a raising function"
    ]
    assert response_problems(found, (f"{plant}::fine",), files) == []
    assert response_problems(found, (f"{plant}::gone",), files) == [
        f"{plant}::gone is not defined"
    ]


def test_the_response_check_resolves_the_callee_and_sees_one_passed_uncalled():
    """A harmless function of the same name as a raising user in another
    file is not refused; the raising user imported by name is, under an
    alias too; and one passed on uncalled (``map``) is refused like a call,
    through a class imported by name (#2599, the carried gate items)."""
    other = "backend/app/services/other.py"
    answer = "backend/app/services/answer.py"
    files = {
        other: (
            "def _summary(m):\n    return analysed_as_mean(m)\n"
            "class Service:\n"
            "    def compute(self, m):\n        return metric_events(m)\n"
        ),
        answer: (
            "from backend.app.services.other import Service\n"
            "from backend.app.services.other import _summary as their_summary\n"
            "def _summary(m):\n    return m.name\n"
            "def same_name(m):\n    return _summary(m)\n"
            "def imported(m):\n    return their_summary(m)\n"
            "def passed(ms):\n    return list(map(Service(None).compute, ms))\n"
        ),
    }
    found = scan_callers(files)
    assert response_problems(found, (f"{answer}::same_name",), files) == []
    assert response_problems(found, (f"{answer}::imported",), files) == [
        f"{answer}::imported calls ['_summary'], which use a raising function"
    ]
    assert response_problems(found, (f"{answer}::passed",), files) == [
        f"{answer}::passed calls ['compute'], which use a raising function"
    ]
