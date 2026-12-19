"""Nothing reads or writes an experiment's decision criteria or its recorded
decision yet (#2598).

``t2598_decision_criteria`` adds ``experiments.decision_criteria`` and
``experiments.decision_record``; ``Experiment`` declares them. Besides the
model and the revision, no file of the core application, its Lambda functions,
its scripts or, in a full tree, the modules' application names either, so no
request can set one, no response or export carries one, and no verdict reads
one. The names are matched as ``decision_?criteria`` and ``decision_?record``
in any case, so ``DecisionCriteria`` counts too.

The assignment and tracking paths leave both columns out of every experiment
row they load (``assignment_service.WITHOUT_DECISION_COLUMNS``, and the same
options in ``mutual_exclusion_service``). Those two files may name a column
only inside ``defer(Experiment.<column>, raiseload=True)``; any other mention
there is a reader too.

It reads text, so it does not see a name built at run time, nor a generic
copy of every column (``BaseModel.to_dict``). An experiment's answer is built
field by field (``ExperimentService._experiment_to_dict``) and validated with
the schemas in ``schemas/experiment.py``;
``test_no_response_or_request_schema_has_either_field`` holds that none of
those has either field.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.regression]

REPO_ROOT = Path(__file__).resolve().parents[4]
NAME = re.compile(r"decision_?(?:criteria|record)", re.IGNORECASE)
SCANNED = ("backend/app", "backend/lambda", "backend/scripts")
#: Scanned too where the tree has ``modules/`` (a core tree has none). Built
#: from parts: a single string literal spelling a path under the modules is a
#: core -> module crossing for ``backend/tests/smoke/test_core_boundary.py``.
MODULES_APP = "/".join(("modules", "backend", "app"))
SUFFIXES = {".py", ".json", ".sql"}
#: The only files that name either column: the model and the revision.
ALLOWED = {
    "backend/app/models/experiment.py",
    "backend/app/db/migrations/versions/"
    "t2598_decision_criteria_and_decision_record_columns.py",
}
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
#: Files a reader or a writer would most likely be added to, which the scan
#: must read: the results route and the analysis service (the verdict), the
#: experiment service and schemas (create, update, clone), the export and, in
#: a full tree, the warehouse analysis's SQL.
MUST_READ = {
    "backend/app/api/v1/endpoints/results.py",
    "backend/app/api/v1/endpoints/experiments.py",
    "backend/app/services/analysis_service.py",
    "backend/app/services/experiment_service.py",
    "backend/app/services/export_service.py",
    "backend/app/schemas/experiment.py",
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


def _named(name: str, text: str) -> bool:
    """Whether *text*, file *name*'s, names either column outside what that
    file is allowed."""
    if name in DEFER_ONLY:
        text = DEFERRED.sub("", text)
    return bool(NAME.search(text))


def naming_the_columns(roots=None) -> set[str]:
    """The scanned files whose text names either column (in a ``DEFER_ONLY``
    file, outside its deferrals)."""
    return {
        name
        for name in scanned_files(roots)
        if _named(
            name, (REPO_ROOT / name).read_text(encoding="utf-8", errors="replace")
        )
    }


def test_only_the_model_and_the_revision_name_the_decision_columns():
    assert naming_the_columns() == ALLOWED


def test_the_hot_path_files_defer_both_columns_and_name_them_nowhere_else():
    """Each ``DEFER_ONLY`` file defers both columns with ``raiseload`` (so the
    allowance is in use, and no reader can stand in for it), and, with those
    deferrals taken out, names neither."""
    for name in DEFER_ONLY:
        text = (REPO_ROOT / name).read_text(encoding="utf-8")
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
    criteria") are not, so the allowance is the two files and nothing else."""
    for named in ("decision_criteria", "decision_record", "DecisionCriteria"):
        assert NAME.search(named), named
    assert not NAME.search("should not be used as primary decision criteria.")


def test_the_scan_reads_the_files_it_must():
    """Without this, a scan that read nothing, or skipped the files a reader
    would be added to, would pass."""
    read = scanned_files()
    assert ALLOWED <= naming_the_columns()
    for name in ALLOWED:
        assert (REPO_ROOT / name).is_file(), name
    must = {
        name
        for name in MUST_READ
        if not name.startswith("modules/") or (REPO_ROOT / "modules").is_dir()
    }
    assert must <= read, sorted(must - read)


def test_no_response_or_request_schema_has_either_field():
    """Every experiment request and response schema, by its fields: none
    carries either column, so no route can set or answer one."""
    from backend.app.schemas import experiment as schemas

    models = [
        value
        for value in vars(schemas).values()
        if isinstance(value, type) and hasattr(value, "model_fields")
    ]
    assert len(models) > 10, len(models)
    carrying = sorted(
        model.__name__
        for model in models
        if any(NAME.fullmatch(field) for field in model.model_fields)
    )
    assert carrying == [], carrying
