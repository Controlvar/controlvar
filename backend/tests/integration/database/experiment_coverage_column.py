"""What traffic coverage's column adds to the code (#1932), for the tests that
copy this tree and take it out to stand for a release without it.

``t1932_experiment_coverage``'s file, in ``Experiment`` the column and its
check, and each statement that reads it: the eligibility check, the clone's
keyword, the design etag's loop and the split URL crawler branch's check.
Without them the copy names the column in no statement and enrols every
eligible user, as the release before them did: its inserts store the server
default, 100. ``consistent_hash.in_coverage`` stays: nothing in the copy calls
it. Each pattern is a whole statement and is found exactly once; if one is not
found, the test that uses this says so rather than testing the wrong tree.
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
