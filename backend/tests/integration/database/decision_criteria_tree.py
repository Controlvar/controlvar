"""What the decision criteria columns add to the code (#2598), for the tests
that copy this tree and take it out to stand for the release before it.

``t2598_decision_criteria``'s file, and ``Experiment.decision_criteria`` and
``Experiment.decision_record`` with their comment. Without them the copy names
neither column in any statement, as the release before them did. Besides
those, only the assignment and tracking paths' deferrals of the two columns
name them (``WITHOUT_DECISION_COLUMNS`` in ``assignment_service.py``, and
``_WITHOUT_DECISION_COLUMNS`` in ``mutual_exclusion_service.py``;
``test_decision_columns_have_no_reader.py``): each is emptied, so every query
that spreads it takes the options it took before the columns existed.

Each pattern is a whole statement and is found exactly once; if one is not
found, the test that uses this says so rather than testing the wrong tree.
Then the copy's ``backend/app`` is read: no file may name either column but
``LEFT``, the results' verdict, which reads the criteria off the experiment
as ``getattr(experiment, "decision_criteria", None)``: on the copy, whose
``Experiment`` has no such attribute, that is None, an experiment without
criteria, and no statement names the column. No git: a copy made by
``scripts/core_build.sh`` has no ``.git``.
"""

from __future__ import annotations

import re
from pathlib import Path

REVISION = "t2598_decision_criteria"

#: The files under ``backend/app``: what is removed from each.
ADDED = {
    ("models", "experiment.py"): (
        re.compile(
            r"(?ms)^    # #2598: how the experiment is to be judged.*?"
            r"^    decision_criteria = Column\(JSONB, nullable=True\)\n"
            r"    decision_record = Column\(JSONB, nullable=True\)\n\n"
        ),
    ),
}
#: The deferrals: each tuple of two ``defer(..., raiseload=True)`` options
#: becomes an empty tuple, which a query's ``*`` spreads to nothing.
DEFERRED = re.compile(
    r"(?m)^(_?WITHOUT_DECISION_COLUMNS) = \(\n"
    r"    defer\(Experiment\.decision_criteria, raiseload=True\),\n"
    r"    defer\(Experiment\.decision_record, raiseload=True\),\n"
    r"\)\n"
)
DEFERRING = (
    ("services", "assignment_service.py"),
    ("services", "mutual_exclusion_service.py"),
)

#: What names either column, as the no-reader scan reads it.
NAME = re.compile(r"decision_(?:criteria|record)", re.IGNORECASE)
#: The files under ``backend/app`` of the copy that still name a column: the
#: verdict's (#2598). ``READS`` is how the two that read the experiment do it,
#: and they do it no other way.
LEFT: set = {
    "schemas/results.py",
    "services/analysis_service.py",
    "services/decision.py",
    "services/results_batch.py",
}
READS = 'getattr(experiment, "decision_criteria", None)'
READING = ("services/analysis_service.py", "services/results_batch.py")


def _naming(app: Path) -> set:
    return {
        path.relative_to(app).as_posix()
        for path in app.rglob("*")
        if path.is_file()
        and path.suffix in (".py", ".json", ".sql")
        and NAME.search(path.read_text(encoding="utf-8", errors="replace"))
    }


def without_the_decision_columns(tree: Path) -> None:
    """Remove the revision and the two model columns from the copy at *tree*,
    then check that nothing but ``LEFT`` names either column."""
    app = tree / "backend" / "app"
    (revision_file,) = (app / "db" / "migrations" / "versions").glob(f"{REVISION}_*.py")
    revision_file.unlink()
    for parts, additions in ADDED.items():
        module = app.joinpath(*parts)
        source = module.read_text(encoding="utf-8")
        for addition in additions:
            source, found = addition.subn("", source)
            assert found == 1, f"{found} matches of {addition.pattern}: update it"
        module.write_text(source, encoding="utf-8")
    for parts in DEFERRING:
        module = app.joinpath(*parts)
        source, found = DEFERRED.subn(r"\1 = ()\n", module.read_text(encoding="utf-8"))
        assert found == 1, f"{found} deferrals in {module.name}: update the pattern"
        module.write_text(source, encoding="utf-8")
    left = _naming(app)
    assert left == LEFT, f"the copy still names a column in {sorted(left - LEFT)}"
    for name in READING:
        source = (app / name).read_text(encoding="utf-8")
        assert READS in source, name
        assert not re.search(r"\.decision_(?:criteria|record)\b", source), name
