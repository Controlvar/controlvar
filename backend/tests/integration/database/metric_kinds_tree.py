"""What #2599's metric kind columns add to the code, for the tests that copy
this tree and take it out to stand for the release before it.

``t2599_metric_kinds``' file; ``Experiment.activation_event_name``,
``Metric``'s four columns and three checks, and the constants they are built
from (``METRIC_KIND_LENGTH`` and the three conditions), with their comments, in
``models/experiment.py``; ``LibraryMetric``'s four columns and three checks,
their names, the imports and the docstring's lines in
``models/library_metric.py``. Without them the copy names none of the columns
in any statement, as the release before them did. Besides those, only the
assignment and tracking paths' deferrals name one: each loses its
``defer(Experiment.activation_event_name, raiseload=True)`` line, so every
query that spreads it takes the options it took before the column existed
(``test_metric_kind_columns_have_no_reader.py``).

Each pattern is a whole statement and is found exactly once; if one is not
found, the test that uses this says so rather than testing the wrong tree.
Then the copy's ``backend/app`` is read with the no-reader test's own patterns:
no file may name any of the columns. No git: a copy made by
``scripts/core_build.sh`` has no ``.git``.
"""

from __future__ import annotations

import re
from pathlib import Path

from backend.tests.unit.services.test_metric_kind_columns_have_no_reader import (
    DISTINCT,
    SHARED,
)

REVISION = "t2599_metric_kinds"

#: The files under ``backend/app``: what is removed from each.
ADDED = {
    ("models", "experiment.py"): (
        re.compile(
            r"(?ms)^    # #2599: the event that is to start counting a user.*?"
            r"^    activation_event_name = Column\(String\(100\), nullable=True\)\n\n"
        ),
        re.compile(
            r"(?ms)^#: The longest a metric's kind can be, in characters \(#2599\).*?"
            r"^LOOKBACK_WITHOUT_WINDOW_CHECK_SQL = \(\n[^\n]*\n\)\n\n"
        ),
        re.compile(
            r"(?ms)^    # #2599, storage only: a metric's kind.*?"
            r"^    lookback_hours = Column\(Integer, nullable=True\)\n"
        ),
        re.compile(
            r"(?ms)^            # #2599: the delay and the lookback, each NULL.*?"
            r'^                name="check_metric_lookback_without_conversion_window",\n'
            r"            \),\n"
        ),
    ),
    ("models", "library_metric.py"): (
        re.compile(
            r"(?ms)^  metric is archived, never deleted;\n"
            r"\* #2599's ``kind``.*?three checks\. Nothing reads or writes them yet\.\n"
        ),
        re.compile(
            r"(?m)^these names, and ``t2599_metric_kinds`` adds #2599's four columns and three\n"
            r"checks; each revision spells"
        ),
        re.compile(r"(?m)^from sqlalchemy\.dialects\.postgresql import JSONB\n"),
        re.compile(
            r"(?m)^from backend\.app\.models\.experiment import \(\n"
            r"    DELAY_CHECK_SQL,\n"
            r"    LOOKBACK_CHECK_SQL,\n"
            r"    LOOKBACK_WITHOUT_WINDOW_CHECK_SQL,\n"
            r"    MAX_CONVERSION_WINDOW_HOURS,\n"
            r"    METRIC_KIND_LENGTH,\n"
            r"    MetricType,\n"
            r"\)\n"
        ),
        re.compile(
            r"(?ms)^#: #2599's three checks, a metric's own conditions.*?"
            r'^    "check_library_metric_lookback_without_conversion_window"\n\)\n'
        ),
        re.compile(
            r"(?ms)^    # #2599, storage only: the same four columns.*?"
            r"^    lookback_hours = Column\(Integer, nullable=True\)\n"
        ),
        re.compile(
            r"(?m)^            CheckConstraint\(DELAY_CHECK_SQL, name=DELAY_CHECK\),\n"
            r"            CheckConstraint\(LOOKBACK_CHECK_SQL, name=LOOKBACK_CHECK\),\n"
            r"            CheckConstraint\(\n"
            r"                LOOKBACK_WITHOUT_WINDOW_CHECK_SQL, "
            r"name=LOOKBACK_WITHOUT_WINDOW_CHECK\n"
            r"            \),\n"
        ),
    ),
}
#: What each removal in ``library_metric.py`` leaves in its place, in the
#: order above: the docstring's line as it was, the sentence as it was, and
#: the import as it was. The rest leave nothing.
REPLACEMENTS = {
    ("models", "library_metric.py"): (
        "  metric is archived, never deleted.\n",
        "these names; the revision spells",
        "",
        "from backend.app.models.experiment import MAX_CONVERSION_WINDOW_HOURS, "
        "MetricType\n",
        "",
        "",
        "",
    ),
}
#: The deferral of the activation event, one line of each hot path's tuple.
DEFERRED = re.compile(
    r"(?m)^    defer\(Experiment\.activation_event_name, raiseload=True\),\n"
)
DEFERRING = (
    ("services", "assignment_service.py"),
    ("services", "mutual_exclusion_service.py"),
)


def _naming(app: Path) -> set:
    return {
        path.relative_to(app).as_posix()
        for path in app.rglob("*")
        if path.is_file()
        and path.suffix in (".py", ".json", ".sql")
        and (
            DISTINCT.search(text := path.read_text(encoding="utf-8", errors="replace"))
            or SHARED.search(text)
        )
    }


def without_the_metric_kinds(tree: Path) -> None:
    """Remove the revision, the model columns and checks and the deferral of
    the activation event from the copy at *tree*, then check that nothing
    names any of the columns."""
    app = tree / "backend" / "app"
    (revision_file,) = (app / "db" / "migrations" / "versions").glob(f"{REVISION}_*.py")
    revision_file.unlink()
    for parts, additions in ADDED.items():
        module = app.joinpath(*parts)
        source = module.read_text(encoding="utf-8")
        replacements = REPLACEMENTS.get(parts, ("",) * len(additions))
        for addition, replacement in zip(additions, replacements):
            source, found = addition.subn(lambda _m, r=replacement: r, source)
            assert found == 1, f"{found} matches of {addition.pattern}: update it"
        module.write_text(source, encoding="utf-8")
    for parts in DEFERRING:
        module = app.joinpath(*parts)
        source, found = DEFERRED.subn("", module.read_text(encoding="utf-8"))
        assert found == 1, f"{found} deferrals in {module.name}: update the pattern"
        module.write_text(source, encoding="utf-8")
    left = _naming(app)
    assert left == set(), f"the copy still names a column in {sorted(left)}"
