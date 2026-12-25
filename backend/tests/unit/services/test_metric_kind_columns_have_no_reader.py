"""Nothing reads or writes #2599's new columns yet (#2599).

``t2599_metric_kinds`` adds ``kind``, ``definition``, ``delay_hours`` and
``lookback_hours`` to ``metrics`` and to ``library_metrics``, and
``activation_event_name`` to ``experiments``; ``Metric``, ``LibraryMetric``
and ``Experiment`` declare them. Besides the two model files and the revision,
no file of the core application, its Lambda functions, its scripts or, in a
full tree, the modules' application names any of them, with one allowance: the
assignment and tracking paths leave the activation event out of every
experiment row they load (``assignment_service.WITHOUT_DECISION_COLUMNS``, and
the same options in ``mutual_exclusion_service``), so those two files may name
``activation_event_name`` only inside ``defer(Experiment.activation_event_name,
raiseload=True)``. A read of the column there raises instead of loading it.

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
  and the string ``"definition"`` anywhere, which nothing uses today. A
  keyword argument of a ``Metric(...)`` or ``LibraryMetric(...)`` call naming
  any of the five is found from the syntax tree.

``KNOWN_OTHER`` holds the one line those forms match that is not a metric's:
a warehouse source held in a variable called ``metric``.

It reads text, so it does not see a name built at run time, a generic copy of
every column (``BaseModel.to_dict``), or SQL that names a column bare
(``SELECT kind FROM metrics``); nothing here builds or writes those for these
columns. ``test_no_request_or_response_schema_has_any_of_the_fields`` holds
that no experiment or metric library schema has a field of these names, so no
route can set or answer one; the OpenAPI snapshots, unchanged, hold the same.
"""

from __future__ import annotations

import ast
import re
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
#: The three names nothing else uses: any mention.
DISTINCT = re.compile(r"delay_?hours|lookback_?hours|activation_?event_?name", re.I)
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


def test_nothing_but_the_models_and_the_revision_names_the_columns():
    assert naming_the_columns() == ALLOWED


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
    ],
)
def test_another_kind_is_not_a_metrics(other):
    """The ``kind`` of a segment, a visual token, a warehouse source or a
    decision target, and the words in prose, are not a metric's column."""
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
    assert ALLOWED <= naming_the_columns()
    for name in ALLOWED | DEFER_ONLY:
        assert (REPO_ROOT / name).is_file(), name
    must = {
        name
        for name in MUST_READ
        if not name.startswith("modules/") or (REPO_ROOT / "modules").is_dir()
    }
    assert must <= read, sorted(must - read)


def test_no_request_or_response_schema_has_any_of_the_fields():
    """Every experiment and metric library request and response schema, by
    its fields: none carries any of the five, so no route can set or answer
    one."""
    from backend.app.schemas import experiment, library_metric

    models = [
        value
        for module in (experiment, library_metric)
        for value in vars(module).values()
        if isinstance(value, type) and hasattr(value, "model_fields")
    ]
    assert len(models) > 10, len(models)
    carrying = sorted(
        f"{model.__module__}.{model.__name__}.{field}"
        for model in models
        for field in model.model_fields
        if field in COLUMNS
    )
    assert carrying == [], carrying
