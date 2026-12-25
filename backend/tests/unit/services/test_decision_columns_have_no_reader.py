"""Who reads and who writes an experiment's decision criteria and its recorded
decision (#2598): the results' verdict reads the criteria; a create, a
draft's update, a clone and the ShopLab demo seed write them; ``POST
/api/v1/experiments/{experiment_id}/decision`` alone writes the recorded
decision, and nothing reads it.

``t2598_decision_criteria`` adds ``experiments.decision_criteria`` and
``experiments.decision_record``; ``Experiment`` declares them. Besides the
model and the revision, the only files of the core application, its Lambda
functions, its scripts or, in a full tree, the modules' application that name
either are:

* ``READERS``: the results computation (``analysis_service.py``), the verdict
  it applies (``decision.py``), the data export's batched results
  (``results_batch.py``) and the results' response schema
  (``schemas/results.py``, which answers the criteria decided against); and
  the audit log (``audit_service.py``), whose ``AUDIT_VALUE_FIELDS`` lists
  them, so an experiment's create, clone and delete entries, and a draft
  update's entry when they change, hold their value. The audit service names
  them nowhere but in that list, at module level (``AUDIT_SERVICE``). None
  of them assigns the criteria (``decision_criteria =``).
* ``WRITERS``: the three routes that write the criteria and what they write
  through. ``POST /api/v1/experiments/`` and ``PUT
  /api/v1/experiments/{experiment_id}`` take them in their request schemas
  (``schemas/experiment.py``, ``schemas/decision_criteria.py``); the routes
  refuse what the schema cannot judge alone and clear the cached results
  (``endpoints/experiments.py``); the experiment service stores them, copies
  them on ``POST /api/v1/experiments/{experiment_id}/clone`` and answers them
  (``experiment_service.py``). The ShopLab demo seed writes them too, on the
  two experiments it gives criteria, validated by the create's schema
  (``backend/scripts/seed_shoplab.py``). In those files the name is pinned to
  the functions and classes that do that (``WRITER_SCOPES``), so a write added
  to another function there (a lifecycle change, say) fails too.
* ``RECORD_WRITERS``: recording a decision. ``POST
  /api/v1/experiments/{experiment_id}/decision`` (``endpoints/experiments.py``)
  takes and answers the schemas of ``schemas/decision_record.py`` and builds
  the record with ``services/decision_record.py``; those three files are the
  only ones besides the model and the revision that name ``decision_record``
  (``RECORD_SCOPES`` names the functions and classes in each), and one
  function in the application assigns it: the route's ``_record_decision``
  (``RECORD_ASSIGNED``). The experiment's responses do not carry it.

The names are matched as ``decision_?criteria`` and ``decision_?record`` in
any case, so ``DecisionCriteria`` and ``DecisionRecord`` count too.

The assignment and tracking paths leave both columns out of every experiment
row they load (``assignment_service.WITHOUT_DECISION_COLUMNS``, and the same
options in ``mutual_exclusion_service``), so no read of either is added there.
Those two files may name a column only inside ``defer(Experiment.<column>,
raiseload=True)``; any other mention there is a reader too. A later revision
that names ``t2598_decision_criteria`` as its parent
(``NAMES_THE_REVISION_ID``, #2599's) is read with that id taken out.

It reads text, so it does not see a name built at run time, nor a generic
write: the update stores each field its request sent (a ``setattr`` loop),
and the clone copies ``CLONED_ANALYSIS_FIELDS``. What can reach those is
pinned by the request bodies themselves:
``test_only_the_create_and_the_update_take_the_criteria_and_nothing_the_record``
reads the application's OpenAPI document, so exactly two operations take
``decision_criteria`` in their body, the clone takes no body, no schema of
any operation has a ``decision_record`` property, and the one operation that
takes a decision to record is ``POST .../decision``.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.regression]

REPO_ROOT = Path(__file__).resolve().parents[4]
NAME = re.compile(r"decision_?(?:criteria|record)", re.IGNORECASE)
RECORD = re.compile(r"decision_?record", re.IGNORECASE)
#: An assignment to the criteria: an attribute set, a keyword or a column
#: value. ``==`` is a comparison, not one.
WRITE = re.compile(r"decision_criteria\s*=(?!=)")
#: The same for the recorded decision.
RECORD_WRITE = re.compile(r"decision_record\s*=(?!=)")
SCANNED = ("backend/app", "backend/lambda", "backend/scripts")
#: Scanned too where the tree has ``modules/`` (a core tree has none). Built
#: from parts: a single string literal spelling a path under the modules is a
#: core -> module crossing for ``backend/tests/smoke/test_core_boundary.py``.
MODULES_APP = "/".join(("modules", "backend", "app"))
SUFFIXES = {".py", ".json", ".sql"}
#: The files that declare both columns: the model and the revision.
ALLOWED = {
    "backend/app/models/experiment.py",
    "backend/app/db/migrations/versions/"
    "t2598_decision_criteria_and_decision_record_columns.py",
}
#: The files that read the criteria, and write nothing: for the results, and
#: for the audit log, which records their value (AUDIT_SERVICE).
READERS = {
    "backend/app/services/analysis_service.py",
    "backend/app/services/decision.py",
    "backend/app/services/results_batch.py",
    "backend/app/schemas/results.py",
    "backend/app/services/audit_service.py",
}
#: The audit service lists the criteria in ``AUDIT_VALUE_FIELDS`` (#2598), so
#: that an entry records their value; every entry reads them through that
#: list, and no function there names them.
AUDIT_SERVICE = "backend/app/services/audit_service.py"
#: The files the create, the draft's update and the clone write through, and
#: in each, the only functions and classes that may name a column
#: (``<module>`` is everything outside them: imports, constants, comments).
WRITER_SCOPES = {
    "backend/app/api/v1/endpoints/experiments.py": {
        # The import of the defaults' schema, FIXED_AFTER_DRAFT and the two
        # refusal texts.
        "<module>",
        "_criteria_problem",
        "_refuse_criteria_create",
        "_refuse_criteria_update",
        "create_experiment",
        "get_decision_defaults",
        "update_experiment",
        # Clears the cached results when the criteria are sent.
        "_apply_experiment_update",
        # Recording a decision (RECORD_SCOPES).
        "record_experiment_decision",
        "_refuse_decision",
        "_record_decision",
    },
    "backend/app/services/experiment_service.py": {
        # The import, the stored form (_ANALYSIS_CONFIG_SCHEMAS) and the
        # clone's copy (CLONED_ANALYSIS_FIELDS).
        "<module>",
        # The answer of every experiment route.
        "ExperimentService._experiment_to_dict",
    },
    "backend/app/schemas/experiment.py": {
        "<module>",
        "ExperimentCreate",
        "ExperimentUpdate",
        "ExperimentResponse",
    },
    "backend/app/schemas/decision_criteria.py": {
        "<module>",
        "DecisionCriteria",
        "DecisionCriteriaDefaults",
        "default_criteria",
    },
    # Recording a decision (RECORD_SCOPES): its request and answer schemas,
    # and what builds the record and its audit entry.
    "backend/app/schemas/decision_record.py": {
        "<module>",
        "DecisionRecordRequest",
        "DecisionRecord",
    },
    "backend/app/services/decision_record.py": {
        "<module>",
        "record_from_results",
        "stored_record",
        "audit_value",
    },
    "backend/scripts/seed_shoplab.py": {
        # The schema's import, and the two criteria in the catalogue.
        "<module>",
        # Each spec's criteria, through the create's schema.
        "_decision_criteria",
        # The experiment row it inserts.
        "seed_experiments",
    },
}
WRITERS = set(WRITER_SCOPES)
#: The files that name the recorded decision, besides the model and the
#: revision, and in each the only functions and classes that may: the route
#: (its handler, its refusals and its work), the request and answer schemas,
#: and what builds the record and its audit entry.
RECORD_SCOPES = {
    "backend/app/api/v1/endpoints/experiments.py": {
        # The import of the two schemas.
        "<module>",
        "record_experiment_decision",
        "_refuse_decision",
        "_record_decision",
    },
    "backend/app/schemas/decision_record.py": {
        "<module>",
        "DecisionRecordRequest",
        "DecisionRecord",
    },
    "backend/app/services/decision_record.py": {
        "<module>",
        "record_from_results",
        "stored_record",
        "audit_value",
    },
}
RECORD_WRITERS = set(RECORD_SCOPES)
#: The one place in the scanned files, besides the model's column, that
#: assigns the recorded decision: (file, function).
RECORD_ASSIGNED = {("backend/app/api/v1/endpoints/experiments.py", "_record_decision")}
#: Files that may name a column only to leave it out of a row they load, in
#: exactly this form; with every such mention taken out, the rest of the file
#: must name neither column.
DEFER_ONLY = {
    "backend/app/services/assignment_service.py",
    "backend/app/services/mutual_exclusion_service.py",
}
DEFERRED = re.compile(
    r"(?<![\w.])defer\(Experiment\.decision_(?:criteria|record), raiseload=True\)"
)
#: Later revisions that name ``t2598_decision_criteria``, the revision's id,
#: as their parent: with the id taken out, they must name neither column.
NAMES_THE_REVISION_ID = {
    "backend/app/db/migrations/versions/"
    "t2599_metric_kinds_delay_lookback_and_activation_event.py",
}
REVISION_ID = "t2598_decision_criteria"
#: Files a reader or a writer would most likely be added to, which the scan
#: must read: the results route and the analysis service (the verdict), the
#: experiment service and schemas (create, update, clone), the export, the
#: experiment scheduler and, in a full tree, the warehouse analysis's SQL.
MUST_READ = {
    "backend/app/api/v1/endpoints/results.py",
    "backend/app/api/v1/endpoints/experiments.py",
    "backend/app/services/analysis_service.py",
    "backend/app/services/experiment_service.py",
    "backend/app/services/export_service.py",
    "backend/app/schemas/experiment.py",
    "backend/app/core/scheduler.py",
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


def _named(name: str, text: str, pattern: re.Pattern = NAME) -> bool:
    """Whether *text*, file *name*'s, names a column (*pattern*) outside what
    that file is allowed."""
    if name in DEFER_ONLY:
        text = DEFERRED.sub("", text)
    if name in NAMES_THE_REVISION_ID:
        text = text.replace(REVISION_ID, "")
    return bool(pattern.search(text))


def naming_the_columns(roots=None, pattern: re.Pattern = NAME) -> set[str]:
    """The scanned files whose text names a column (in a ``DEFER_ONLY`` file,
    outside its deferrals)."""
    return {name for name in scanned_files(roots) if _named(name, _text(name), pattern)}


def scopes_naming(source: str, pattern: re.Pattern = NAME) -> set[str]:
    """The functions (``name``, ``Class.method``) and classes (``Class``, its
    own statements) of *source* whose text, decorators included, matches
    *pattern* (by default: names a column), and ``<module>`` when what is
    outside all of them does."""
    lines = source.splitlines(keepends=True)
    tree = ast.parse(source)
    found: set[str] = set()
    taken: set[int] = set()

    def span(node) -> range:
        first = min([node.lineno, *(d.lineno for d in node.decorator_list)])
        return range(first, node.end_lineno + 1)

    def text_of(numbers) -> str:
        return "".join(lines[n - 1] for n in numbers)

    definitions = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    for node in tree.body:
        if not isinstance(node, definitions):
            continue
        whole = span(node)
        taken.update(whole)
        if isinstance(node, ast.ClassDef):
            inner: set[int] = set()
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    lines_of = span(child)
                    inner.update(lines_of)
                    if pattern.search(text_of(lines_of)):
                        found.add(f"{node.name}.{child.name}")
            if pattern.search(text_of(n for n in whole if n not in inner)):
                found.add(node.name)
        elif pattern.search(text_of(whole)):
            found.add(node.name)
    rest = (n for n in range(1, len(lines) + 1) if n not in taken)
    if pattern.search(text_of(rest)):
        found.add("<module>")
    return found


def assigning_the_record(roots=None) -> set:
    """(file, function) for each function of the scanned files, the model and
    the revision left out, that assigns the recorded decision; a file that is
    not Python counts whole, as ``<file>``."""
    found = set()
    for name in scanned_files(roots) - ALLOWED:
        text = _text(name)
        if not RECORD_WRITE.search(text):
            continue
        if not name.endswith(".py"):
            found.add((name, "<file>"))
            continue
        found |= {(name, scope) for scope in scopes_naming(text, RECORD_WRITE)}
    return found


def test_only_the_readers_and_the_writers_name_the_columns():
    assert naming_the_columns() == ALLOWED | READERS | WRITERS
    assert naming_the_columns(pattern=RECORD) == ALLOWED | RECORD_WRITERS


def test_in_the_writers_only_these_functions_name_the_criteria():
    for name, expected in WRITER_SCOPES.items():
        assert scopes_naming(_text(name)) == expected, name


def test_in_the_record_writers_only_these_functions_name_the_record():
    """Recording a decision is the route and the two modules it uses, and in
    them only these functions and classes name ``decision_record``."""
    for name, expected in RECORD_SCOPES.items():
        assert scopes_naming(_text(name), RECORD) == expected, name


def test_one_function_assigns_the_recorded_decision():
    """The route's ``_record_decision`` is the one writer of the recorded
    decision: a second assignment anywhere in the scanned files (a lifecycle
    route clearing it, a scheduler, a script) fails here."""
    assert assigning_the_record() == RECORD_ASSIGNED


@pytest.mark.parametrize(
    "write",
    [
        "experiment.decision_record = {}",
        "Experiment(decision_record={})",
        "values(decision_record = None)",
    ],
)
def test_a_write_of_the_record_is_found(write):
    assert RECORD_WRITE.search(write), write
    assert not RECORD_WRITE.search("if experiment.decision_record == other:")
    assert scopes_naming(f"def f():\n    {write}\n", RECORD_WRITE) == {"f"}


def test_a_scope_is_found_where_the_name_is():
    """The scope walk, on a made-up file: a method, a class field, a function
    by its decorator, and a comment at module level, each found; a function
    that does not name a column is not."""
    source = (
        "# names decision_record at module level\n"
        "class A:\n"
        "    decision_criteria: int = 0\n"
        "    def m(self):\n"
        "        return self.decision_criteria\n"
        "    def n(self):\n"
        "        return 1\n"
        "@route(model=DecisionCriteriaDefaults)\n"
        "def f():\n"
        "    return 2\n"
        "def g():\n"
        "    return 3\n"
    )
    assert scopes_naming(source) == {"<module>", "A", "A.m", "f"}


def test_no_reader_writes_the_criteria():
    """The readers read: none assigns ``decision_criteria``. (The model's
    column declaration is the one assignment, and it is not a reader.)"""
    writing = sorted(name for name in READERS if WRITE.search(_text(name)))
    assert writing == [], writing


def test_the_audit_service_names_the_criteria_only_in_its_list_of_values():
    """``audit_service.py`` is a reader for one reason: ``AUDIT_VALUE_FIELDS``
    lists the criteria, at module level. A function there that names them
    (a reader of its own) fails here."""
    assert AUDIT_SERVICE in READERS
    assert scopes_naming(_text(AUDIT_SERVICE)) == {"<module>"}


@pytest.mark.parametrize(
    "write",
    [
        "experiment.decision_criteria = {}",
        "Experiment(decision_criteria={})",
        "values(decision_criteria = None)",
    ],
)
def test_a_write_is_found(write):
    assert WRITE.search(write), write
    assert not WRITE.search("if experiment.decision_criteria == other:")


def test_the_hot_path_files_defer_both_columns_and_name_them_nowhere_else():
    """Each ``DEFER_ONLY`` file defers both columns with ``raiseload`` (so the
    allowance is in use, and no reader can stand in for it), and, with those
    deferrals taken out, names neither."""
    for name in DEFER_ONLY:
        text = _text(name)
        deferred = sorted(m.group(0) for m in DEFERRED.finditer(text))
        assert deferred == [
            "defer(Experiment.decision_criteria, raiseload=True)",
            "defer(Experiment.decision_record, raiseload=True)",
        ], (name, deferred)
        assert not _named(name, text), name
    assert DEFER_ONLY <= scanned_files()


@pytest.mark.parametrize(
    "read",
    [
        "experiment.decision_criteria",
        "getattr(experiment, 'decision_record')",
        "defer(Experiment.decision_criteria)",
        "undefer(Experiment.decision_record)",
        "undefer(Experiment.decision_criteria, raiseload=True)",
        "defer(Experiment.decision_record, raiseload=False)",
    ],
)
def test_a_read_in_a_hot_path_file_is_still_a_reader(read):
    """Only the exact deferral is taken out: a read beside it, a deferral
    without ``raiseload`` or an ``undefer`` still names the column."""
    deferral = "defer(Experiment.decision_criteria, raiseload=True)"
    for name in DEFER_ONLY:
        assert not _named(name, deferral)
        assert _named(name, f"{deferral}\n{read}\n"), (name, read)


def test_the_name_is_the_columns_and_not_the_words():
    """``decision_criteria`` and ``DecisionRecord`` are matched; the words with
    a space between them (a sentence elsewhere says "primary decision
    criteria") are not, so the allowance is the files above and nothing
    else."""
    for named in ("decision_criteria", "decision_record", "DecisionCriteria"):
        assert NAME.search(named), named
    assert not NAME.search("should not be used as primary decision criteria.")


def test_the_scan_reads_the_files_it_must():
    """Without this, a scan that read nothing, or skipped the files a reader
    or a writer would be added to, would pass."""
    read = scanned_files()
    assert ALLOWED | READERS | WRITERS | RECORD_WRITERS <= naming_the_columns()
    for name in ALLOWED | READERS | WRITERS | RECORD_WRITERS:
        assert (REPO_ROOT / name).is_file(), name
    must = {
        name
        for name in MUST_READ
        if not name.startswith("modules/") or (REPO_ROOT / "modules").is_dir()
    }
    assert must <= read, sorted(must - read)


def _openapi() -> dict:
    from backend.app.main import app

    return app.openapi()


def test_only_the_create_and_the_update_take_the_criteria_and_nothing_the_record():
    """From the application's own OpenAPI document: the operations whose
    request body has a ``decision_criteria`` property are exactly the create
    and the update; the clone has no body; no schema of any operation has a
    ``decision_record`` property, so no experiment answer carries the
    recorded decision; the one operation whose body is a decision to record
    is ``POST .../decision``; and the experiment answers carry the
    criteria."""
    document = _openapi()
    schemas = document["components"]["schemas"]

    def properties(schema: dict) -> set:
        ref = schema.get("$ref")
        target = schemas[ref.split("/")[-1]] if ref else schema
        return set(target.get("properties", {}))

    taking = set()
    deciding = set()
    for path, item in document["paths"].items():
        for method, operation in item.items():
            body = operation.get("requestBody") or {}
            for media in body.get("content", {}).values():
                schema = media.get("schema", {})
                if "decision_criteria" in properties(schema):
                    taking.add((method.upper(), path))
                if schema.get("$ref", "").endswith("/DecisionRecordRequest"):
                    deciding.add((method.upper(), path))
    assert taking == {
        ("POST", "/api/v1/experiments/"),
        ("PUT", "/api/v1/experiments/{experiment_id}"),
    }
    assert deciding == {("POST", "/api/v1/experiments/{experiment_id}/decision")}
    clone = document["paths"]["/api/v1/experiments/{experiment_id}/clone"]["post"]
    assert "requestBody" not in clone
    with_record = sorted(
        name
        for name, schema in schemas.items()
        if "decision_record" in schema.get("properties", {})
    )
    assert with_record == []
    with_criteria = sorted(
        name
        for name, schema in schemas.items()
        if "decision_criteria" in schema.get("properties", {})
    )
    assert with_criteria == [
        "ExperimentCreate",
        "ExperimentDetailResponse",
        "ExperimentResponse",
        "ExperimentUpdate",
    ]
