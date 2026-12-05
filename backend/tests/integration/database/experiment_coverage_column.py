"""What traffic coverage adds to the code (#1932), for the tests that copy this
tree and take it out to stand for a release without it.

Removed: ``t1932_experiment_coverage``'s file; in ``Experiment`` the column and
its check; the eligibility check, the clone's keyword, the design etag's loop
and the split URL crawler branch's check, which read it; and the field on
``ExperimentCreate`` with its validator, the field on ``ExperimentResponse``,
and its entry in ``_experiment_to_dict``, so a create sends nothing for it and
no answer carries it. The copy's model has no attribute for the column, so no
SQL statement the copy issues names it, and it enrols every eligible user, as
the release before them did: its inserts store the server default, 100.

What stays: ``ExperimentUpdate``'s field, its validator and its entry in
``NOT_NULL_UPDATE_FIELDS``, and the update route's rule, which reads the
stored value only when a request sends the field (no test sends it to the
copy); ``audit_service``'s field name, read with a default of None;
``DESIGN_EXPERIMENT_FIELDS_UNLESS``, whose loop is removed;
``consistent_hash.in_coverage``, which nothing in the copy calls; and
comments, docstrings and messages. Each pattern is a whole statement and is
found exactly once; if one is not found, the test that uses this says so
rather than testing the wrong tree.
"""

from __future__ import annotations

import re
from pathlib import Path

REVISION = "t1932_experiment_coverage"

#: The file, from the tree's root: ``(what is removed, what replaces it)``.
COLUMN = {
    ("backend", "app", "models", "experiment.py"): (
        (
            re.compile(
                r"(?ms)^    # #1932: traffic coverage, the whole-number share.*?"
                r"^    coverage_percentage = Column\(\n.*?^    \)\n\n"
            ),
            "",
        ),
        (
            re.compile(
                r"(?ms)^            # #1932: the same name and SQL as migration "
                r"t1932_experiment_coverage\.\n"
                r"            CheckConstraint\(\n.*?"
                r'^                name="ck_experiments_coverage_percentage",\n'
                r"^            \),\n"
            ),
            "",
        ),
    ),
    ("backend", "app", "services", "assignment_service.py"): (
        (
            re.compile(
                r"(?ms)^        # 4\. Traffic coverage \(#1932\)\..*?"
                r"^                \),\n^            \}\n\n"
            ),
            "",
        ),
    ),
    ("backend", "app", "services", "experiment_service.py"): (
        (
            re.compile(
                r"(?m)^            # #1932: a clone enrols the same share of its "
                r"eligible users\.\n"
                r"^            coverage_percentage=experiment\.coverage_percentage,\n"
            ),
            "",
        ),
        (
            re.compile(
                r"(?m)^            # #1932: the stored traffic coverage \(see Issue #197 "
                r"above\)\.\n"
                r'^            "coverage_percentage": experiment\.coverage_percentage,\n'
            ),
            "",
        ),
    ),
    ("backend", "app", "schemas", "experiment.py"): (
        (
            re.compile(
                r"(?ms)^    # #1932: not Optional, so null is refused as a value of "
                r"the wrong type\.\n"
                r"^    coverage_percentage: StrictInt = Field\(\n.*?^    \)\n\n"
            ),
            "",
        ),
        (
            re.compile(
                r'(?ms)^    @field_validator\("coverage_percentage", mode="before"\)\n'
                r"^    @classmethod\n"
                r"^    def refuse_coverage_outside_1_to_100\(cls, value: Any\) -> Any:\n"
                r'^        """A coverage that is not a whole number from 1 to 100 '
                r"answers 422 at\n.*?^        return checked_coverage\(value\)\n\n"
            ),
            "",
        ),
        (
            re.compile(
                r"(?ms)^    # #1932: the default is what every row read before the "
                r"field existed\n.*?"
                r"^    coverage_percentage: int = Field\(\n.*?^    \)\n\n"
            ),
            "",
        ),
    ),
    ("backend", "app", "services", "visual.py"): (
        (
            re.compile(
                r"(?ms)^    for field, before in DESIGN_EXPERIMENT_FIELDS_UNLESS"
                r"\.items\(\):\n.*?^            document\[field\] = _plain\(value\)\n"
            ),
            "",
        ),
    ),
    ("modules", "backend", "app", "api", "v1", "endpoints", "split_url_routing.py"): (
        (
            re.compile(
                r"(?ms)^        # A crawler outside the experiment's traffic coverage"
                r".*?^            variant = split_url_service\.new_visitor_variant\(\n"
                r"^                db, experiment, request\.user_id\n^            \)\n"
            ),
            "        variant = split_url_service.new_visitor_variant("
            "db, experiment, request.user_id)\n",
        ),
    ),
}


def without_the_experiment_coverage(tree: Path) -> None:
    """Remove the revision, the model's column and check, and every read of
    the column from the copy at *tree* (the split URL module's only where the
    copy has ``modules/``)."""
    versions = tree / "backend" / "app" / "db" / "migrations" / "versions"
    (revision_file,) = versions.glob(f"{REVISION}_*.py")
    revision_file.unlink()
    for parts, edits in COLUMN.items():
        module = tree.joinpath(*parts)
        if parts[0] == "modules" and not (tree / "modules").is_dir():
            continue
        source = module.read_text(encoding="utf-8")
        for pattern, replacement in edits:
            source, found = pattern.subn(replacement, source)
            assert found == 1, f"{found} matches of {pattern.pattern}: update it"
        module.write_text(source, encoding="utf-8")
