"""Who reads and writes #2599's new columns (#2599).

``t2599_metric_kinds`` adds ``kind``, ``definition``, ``delay_hours`` and
``lookback_hours`` to ``metrics`` and to ``library_metrics``, and
``activation_event_name`` to ``experiments``; ``Metric``, ``LibraryMetric``
and ``Experiment`` declare them.

**The activation event is read in one place**
(``event_matching.activation_event``): the files that name it are in
``ACTIVATION_READERS``, each with its reason, and every analysis asks that
function. The assignment and tracking paths leave it out of every experiment
row they load (``assignment_service.WITHOUT_DECISION_COLUMNS``, and the same
options in ``mutual_exclusion_service``), so those two files may name it only
inside ``defer(Experiment.activation_event_name, raiseload=True)``. A read of
the column there raises instead of loading it.

**The four metric columns are read and written in one place**
(``services/metric_definition.py``): every other file that names them is in
``READERS``, each with its reason (a request or response field, a column list,
the library metric's change), and a new one fails until it is classified here.
Every analysis reads them through ``metric_definition`` (the kind, the
placeholder's definition, the windows), never by name.

How each name is matched, reading text:

* ``delay_hours``, ``lookback_hours`` and ``activation_event_name`` are named
  nowhere else, so any mention is a reader (``delay_?hours`` and the rest, in
  any case, so ``DelayHours`` counts too);
* ``kind`` and ``definition`` are words other code uses (a segment's,
  a visual token's and a warehouse source's ``kind``), so what is matched is
  how a metric's would be read or written: the model's column
  (``Metric.kind``, ``LibraryMetric.definition``), an attribute of a name
  that says metric (``metric.kind``, ``library_metric.definition``, ``m.kind``),
  a metric dict's key (``metric["kind"]``, ``metric_data.get("definition")``),
  either name through ``getattr``, ``setattr``, ``hasattr`` or ``delattr``,
  and the string ``"definition"`` anywhere. A keyword argument of a
  ``Metric(...)`` or ``LibraryMetric(...)`` call naming any of the five is
  found from the syntax tree.

``KNOWN_OTHER`` holds the one line those forms match that is not a metric's:
a warehouse source held in a variable called ``metric``.

It reads text, so it does not see a name built at run time, a generic copy of
every column (``BaseModel.to_dict``), or SQL that names a column bare
(``SELECT kind FROM metrics``); nothing here builds or writes those for these
columns. ``test_the_request_and_response_fields_are_exactly_these`` holds
which schemas carry a field of these names.
"""

from __future__ import annotations

import ast
import re
import typing
from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.regression]

REPO_ROOT = Path(__file__).resolve().parents[4]
#: The five columns' names.
COLUMNS = (
    "kind",
    "definition",
    "delay_hours",
    "lookback_hours",
    "activation_event_name",
)
#: The four of a metric (#2599's P1 reads and writes them).
METRIC_COLUMNS = COLUMNS[:4]
#: The three names nothing else uses: any mention.
DISTINCT = re.compile(r"delay_?hours|lookback_?hours|activation_?event_?name", re.I)
#: The activation event alone.
ACTIVATION = re.compile(r"activation_?event_?name", re.I)
#: How a metric's ``kind`` or ``definition`` would be read or written.
SHARED = re.compile(
    r"\b(?:Library)?Metric\s*\.\s*(?:kind|definition)\b"
    r"|\b\w*metric\w*\s*\.\s*(?:kind|definition)\b"
    r"|\bm\s*\.\s*(?:kind|definition)\b"
    r"|\b\w*metric\w*\s*(?:\[\s*|\.get\(\s*)[\"'](?:kind|definition)[\"']"
    r"|\b(?:get|set|has|del)attr\(\s*[^,()]+,\s*[\"'](?:kind|definition)[\"']"
    r"|[\"']definition[\"']",
    re.I,
)
SCANNED = ("backend/app", "backend/lambda", "backend/scripts")
#: Scanned too where the tree has ``modules/`` (a core tree has none). Built
#: from parts: a single string literal spelling a path under the modules is a
#: core -> module crossing for ``backend/tests/smoke/test_core_boundary.py``.
MODULES_APP = "/".join(("modules", "backend", "app"))
SUFFIXES = {".py", ".json", ".sql"}
#: The files that declare the columns: the two models and the revision.
ALLOWED = {
    "backend/app/models/experiment.py",
    "backend/app/models/library_metric.py",
    "backend/app/db/migrations/versions/"
    "t2599_metric_kinds_delay_lookback_and_activation_event.py",
}
#: The files besides ``ALLOWED`` that name the activation event, and why. No
#: file of the warehouse analysis is one: it does not apply the event.
ACTIVATION_READERS = {
    "backend/app/services/event_matching.py": (
        "activation_event, the one place an analysis reads it"
    ),
    "backend/app/schemas/experiment.py": "the request's and the response's field",
    "backend/app/api/v1/endpoints/experiments.py": (
        "fixed after draft, its refusals, and the cleared cached results"
    ),
    "backend/app/services/experiment_service.py": (
        "the fields a clone copies, and the response's"
    ),
    "backend/app/services/audit_service.py": "recorded as a value",
}
#: The files besides ``ALLOWED`` that name one of the four metric columns,
#: and why.
READERS = {
    "backend/app/services/metric_definition.py": (
        "the one place that reads and writes them"
    ),
    "backend/app/schemas/experiment.py": (
        "the request's and the response's delay_hours and lookback_hours"
    ),
    "backend/app/schemas/library_metric.py": (
        "the library metric's request and response fields, and the copied fields"
    ),
    "backend/app/schemas/results.py": "a metric result's delay_hours and lookback_hours",
    "backend/app/services/audit_service.py": (
        "the audit lists: a library metric's windows as values, an experiment "
        "metric's four columns compared by name"
    ),
    "backend/app/services/library_metric_service.py": (
        "a library metric's change: the windows it would have (read through "
        "metric_definition.windows), and a ratio's or a funnel's definition "
        "(#2599, read through metric_definition.public_definition)"
    ),
    "backend/app/services/experiment_service.py": (
        "a request's ratio or funnel definition (#2599), handed to "
        "metric_definition.store rather than set on the row"
    ),
}
#: Files that may name the activation event only to leave it out of a row
#: they load, in exactly this form; with that taken out, the rest of the file
#: must name none of the five.
DEFER_ONLY = {
    "backend/app/services/assignment_service.py",
    "backend/app/services/mutual_exclusion_service.py",
}
DEFERRED = re.compile(
    r"(?<![\w.])defer\(Experiment\.activation_event_name, raiseload=True\)"
)
#: Lines the forms match that are not a metric's column, each with its count:
#: a warehouse source held in a variable called ``metric``.
KNOWN_OTHER = {
    (
        "/".join((MODULES_APP, "api", "v1", "endpoints", "warehouse_analysis.py")),
        'if metric.kind != "metric" or metric.connection_id != connection.id:',
    ): 1,
}
#: Files a reader or a writer would most likely be added to, which the scan
#: must read: the results routes and the analysis (the windows, the kinds and
#: activation), the experiment service and schemas (create, update, clone),
#: the metric library's service, schemas and routes, the export, event
#: matching and, in a full tree, the warehouse analysis's SQL.
MUST_READ = {
    "backend/app/api/v1/endpoints/results.py",
    "backend/app/api/v1/endpoints/experiments.py",
    "backend/app/api/v1/endpoints/metric_library.py",
    "backend/app/services/analysis_service.py",
    "backend/app/services/event_matching.py",
    "backend/app/services/experiment_service.py",
    "backend/app/services/library_metric_service.py",
    "backend/app/services/export_service.py",
    "backend/app/schemas/experiment.py",
    "backend/app/schemas/library_metric.py",
    "/".join((MODULES_APP, "services", "warehouse_query_builder.py")),
}


def _roots() -> tuple:
    if (REPO_ROOT / "modules").is_dir():
        return (*SCANNED, MODULES_APP)
    return SCANNED


def scanned_files(roots=None) -> set[str]:
    """Every file the scan reads under *roots*."""
    found = set()
    for root in roots or _roots():
        for path in (REPO_ROOT / root).rglob("*"):
            if path.is_file() and path.suffix in SUFFIXES:
                found.add(path.relative_to(REPO_ROOT).as_posix())
    return found


def _text(name: str) -> str:
    return (REPO_ROOT / name).read_text(encoding="utf-8", errors="replace")


def _without_known_other(name: str, text: str) -> str:
    for (path, line), _ in KNOWN_OTHER.items():
        if path == name:
            text = text.replace(line, "")
    return text


def _named(name: str, text: str) -> bool:
    """Whether *text*, file *name*'s, names a column outside what that file
    is allowed."""
    if name in DEFER_ONLY:
        text = DEFERRED.sub("", text)
    text = _without_known_other(name, text)
    return bool(DISTINCT.search(text) or SHARED.search(text))


def _names_the_activation_event(name: str, text: str) -> bool:
    if name in DEFER_ONLY:
        text = DEFERRED.sub("", text)
    return bool(ACTIVATION.search(text))


def _constructs_with_a_column(text: str) -> bool:
    """Whether *text* calls ``Metric(...)``, ``LibraryMetric(...)`` or
    ``Experiment(...)`` with one of the five as a keyword."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return False
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        called = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
        if called in {"Metric", "LibraryMetric", "Experiment"} and any(
            keyword.arg in COLUMNS for keyword in node.keywords
        ):
            return True
    return False


def naming_the_columns(roots=None) -> set[str]:
    """The scanned files that name a column (in a ``DEFER_ONLY`` file,
    outside its deferral), by the forms above or as a constructor's
    keyword."""
    found = set()
    for name in scanned_files(roots):
        text = _text(name)
        if _named(name, text) or (
            name.endswith(".py") and _constructs_with_a_column(text)
        ):
            found.add(name)
    return found


def test_the_columns_are_named_only_by_the_models_the_revision_and_the_readers():
    """Every file that names one of the five is a declaration (``ALLOWED``)
    or a classified reader of the four metric columns (``READERS``) or of the
    activation event (``ACTIVATION_READERS``); a new one fails until it is
    classified."""
    assert naming_the_columns() == ALLOWED | set(READERS) | set(ACTIVATION_READERS)


def test_the_activation_event_is_named_only_by_its_readers():
    """A view that read the column itself, rather than ask
    ``event_matching``, could count another population: it fails here."""
    named = {
        name
        for name in scanned_files()
        if _names_the_activation_event(name, _text(name))
    }
    declared = ALLOWED - {"backend/app/models/library_metric.py"}
    assert named == declared | set(ACTIVATION_READERS)


def test_the_hot_path_files_defer_the_activation_event_and_name_it_nowhere_else():
    """Each ``DEFER_ONLY`` file defers ``activation_event_name`` with
    ``raiseload`` exactly once (so the allowance is in use, and no reader can
    stand in for it), and, with that deferral taken out, names none of the
    five."""
    for name in DEFER_ONLY:
        text = _text(name)
        deferred = [m.group(0) for m in DEFERRED.finditer(text)]
        assert deferred == [
            "defer(Experiment.activation_event_name, raiseload=True)"
        ], (name, deferred)
        assert not _named(name, text), name
    assert DEFER_ONLY <= scanned_files()


def test_both_hot_path_deferrals_leave_out_the_same_columns():
    """``assignment_service.WITHOUT_DECISION_COLUMNS`` and its hand copy in
    ``mutual_exclusion_service`` defer the same columns of ``Experiment``, each
    with ``raiseload``, the activation event among them: a column left out of
    one is a 500 for the assignments that path serves while a downgraded
    database meets this release."""
    from backend.app.services.assignment_service import WITHOUT_DECISION_COLUMNS
    from backend.app.services.mutual_exclusion_service import (
        _WITHOUT_DECISION_COLUMNS,
    )

    def deferred(options) -> dict:
        found = {}
        for option in options:
            (element,) = option.context
            assert element.path[0].class_.__name__ == "Experiment", element.path
            found[element.path[-1].key] = dict(element.strategy)
        return found

    here, there = (
        deferred(WITHOUT_DECISION_COLUMNS),
        deferred(_WITHOUT_DECISION_COLUMNS),
    )
    assert here == there, (sorted(here), sorted(there))
    assert sorted(here) == [
        "activation_event_name",
        "decision_criteria",
        "decision_record",
    ]
    for strategy in here.values():
        assert strategy == {"deferred": True, "instrument": True, "raiseload": True}


@pytest.mark.parametrize(
    "read",
    [
        "metric.delay_hours",
        "LibraryMetric.lookback_hours",
        "getattr(experiment, 'activation_event_name')",
        "metric.kind",
        "Metric.kind",
        "library_metric.definition",
        "m.definition",
        "self.metric.kind",
        'metric_data["kind"]',
        "metric.get('definition')",
        "getattr(row, 'kind', None)",
        'body["definition"]',
        "undefer(Experiment.activation_event_name)",
        "defer(Experiment.activation_event_name)",
        "defer(Experiment.activation_event_name, raiseload=False)",
    ],
)
def test_a_read_is_found_and_in_a_hot_path_file_too(read):
    """Each form is a reader anywhere, a hot path file included: only the
    exact deferral is taken out there."""
    assert _named("backend/app/services/results_batch.py", read), read
    deferral = "defer(Experiment.activation_event_name, raiseload=True)"
    for name in DEFER_ONLY:
        assert not _named(name, deferral)
        assert _named(name, f"{deferral}\n{read}\n"), (name, read)


@pytest.mark.parametrize(
    "write",
    [
        "Metric(name='m', kind='ratio')",
        "models.LibraryMetric(definition={})",
        "Experiment(activation_event_name='signup')",
    ],
)
def test_a_constructor_keyword_is_found(write):
    assert _constructs_with_a_column(write), write


@pytest.mark.parametrize(
    "other",
    [
        "VisualToken.kind == PREVIEW",
        "segment.kind",
        'if body.kind == "metric":',
        "the metric's definition and its kind",
        "Metric(name='m', metric_type='count')",
        "target.kind == ABSOLUTE",
        "metric_definition.definition_lost(row)",
    ],
)
def test_another_kind_is_not_a_metrics(other):
    """The ``kind`` of a segment, a visual token, a warehouse source or a
    decision target, the words in prose, and the stored definition module's
    own names, are not a metric's column."""
    assert not _named("backend/app/services/results_batch.py", other), other
    assert not _constructs_with_a_column(other)


def test_each_known_other_line_is_there_exactly_as_counted():
    """An allowance that no longer matches its line hides nothing and must
    go; one matched more often than counted hides a reader."""
    for (path, line), count in KNOWN_OTHER.items():
        if path.startswith("modules/") and not (REPO_ROOT / "modules").is_dir():
            continue
        assert _text(path).count(line) == count, (path, line)
        assert SHARED.search(line), line


def test_the_scan_reads_the_files_it_must():
    """Without this, a scan that read nothing, or skipped the files a reader
    would be added to, would pass."""
    read = scanned_files()
    assert ALLOWED | set(READERS) <= naming_the_columns()
    for name in ALLOWED | DEFER_ONLY | set(READERS):
        assert (REPO_ROOT / name).is_file(), name
    must = {
        name
        for name in MUST_READ
        if not name.startswith("modules/") or (REPO_ROOT / "modules").is_dir()
    }
    assert must <= read, sorted(must - read)


#: Every schema field of these names, by its schema: the windows on a
#: metric's request and response, a library metric's, and a metric result's;
#: and a ratio's or a funnel's definition (#2599) on a metric's and a library
#: metric's request and response, as its public numerator and denominator or
#: its steps.
WINDOW_FIELDS_OF = {
    "backend.app.schemas.experiment.MetricBase": {
        "delay_hours",
        "lookback_hours",
        "definition",
    },
    "backend.app.schemas.experiment.MetricResponse": {
        "delay_hours",
        "lookback_hours",
        "definition",
    },
    "backend.app.schemas.library_metric.LibraryMetricCreate": {
        "delay_hours",
        "lookback_hours",
        "definition",
    },
    "backend.app.schemas.library_metric.LibraryMetricUpdate": {
        "delay_hours",
        "lookback_hours",
        "definition",
    },
    "backend.app.schemas.library_metric.LibraryMetricResponse": {
        "delay_hours",
        "lookback_hours",
        "definition",
    },
    "backend.app.schemas.results.MetricResult": {"delay_hours", "lookback_hours"},
    # Not a metric's: a decision target's kind (absolute or relative, #2598).
    "backend.app.schemas.results.DecisionTargetEffect": {"kind"},
}

#: The schemas a ``definition`` field takes: a ratio's numerator and
#: denominator or a funnel's steps, never the stored column's own shape (a
#: single-event metric's ``{"event_name": ...}`` is answered as
#: ``event_name``).
DEFINITION_SCHEMAS = ("RatioDefinition", "FunnelDefinition")


#: The schemas with an experiment's activation event.
ACTIVATION_FIELDS_OF = {
    f"backend.app.schemas.experiment.{name}"
    for name in (
        "ExperimentCreate",
        "ExperimentUpdate",
        "ExperimentResponse",
        "ExperimentDetailResponse",
    )
}


def test_the_request_and_response_fields_are_exactly_these():
    """No schema carries a metric's kind (it is a public metric_type); the
    activation event is a field of exactly the experiment's create, update and
    two answers (``ACTIVATION_FIELDS_OF``); a ``definition`` is a ratio's public
    numerator and denominator or a funnel's steps (``DEFINITION_SCHEMAS``),
    never the stored column, which for a single-event metric is answered as event_name; the
    windows are fields of exactly the schemas in ``WINDOW_FIELDS_OF``."""
    from backend.app.schemas import experiment, library_metric, results

    models = {
        f"{module.__name__}.{value.__name__}": value
        for module in (experiment, library_metric, results)
        for value in vars(module).values()
        if isinstance(value, type)
        and hasattr(value, "model_fields")
        and value.__module__ == module.__name__
    }
    assert len(models) > 10, len(models)
    carrying = {
        name: {field for field in model.model_fields if field in COLUMNS}
        for name, model in models.items()
    }
    activation = {n for n, f in carrying.items() if "activation_event_name" in f}
    assert activation == ACTIVATION_FIELDS_OF
    carrying = {n: f - {"activation_event_name"} for n, f in carrying.items()}
    carrying = {name: fields for name, fields in carrying.items() if fields}
    assert carrying == WINDOW_FIELDS_OF
    for name, fields in carrying.items():
        if "definition" not in fields:
            continue
        annotation = models[name].model_fields["definition"].annotation
        taken = {arg.__name__ for arg in typing.get_args(annotation)}
        assert taken == {*DEFINITION_SCHEMAS, "NoneType"}, (name, annotation)
