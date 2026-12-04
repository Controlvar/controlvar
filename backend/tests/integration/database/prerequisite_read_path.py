"""What reading flag prerequisites adds to the code (#2014), for the tests that
copy this tree and take it out to stand for a release without it.

Every read of ``flag_prerequisites`` is in the section of
``backend/app/services/flag_environment_reads.py`` that starts at its heading;
the copy keeps the three functions with bodies that read nothing (no flag
requires another), and drops the model import. With that, no statement names
the table, every flag is evaluated without prerequisites, and the ruleset and
the stale-flag advice treat every flag as requiring nothing, as the release
before them does. If the heading or the import is not found exactly once, the
test that uses this says so rather than testing the wrong tree.
"""

from __future__ import annotations

import re
from pathlib import Path

READS = ("services", "flag_environment_reads.py")

#: The model import, and the section from its heading to the end of the file.
IMPORT = re.compile(
    r"(?m)^from backend\.app\.models\.flag_prerequisite import FlagPrerequisite\n"
)
SECTION = re.compile(r"(?ms)^# -+\n# Flag prerequisites \(#2014\)\n# -+\n.*\Z")

#: What the copy has in their place.
NOTHING_READ = """# ---------------------------------------------------------------------------
# Flag prerequisites: none are read in this copy
# ---------------------------------------------------------------------------
from backend.app.core.flag_prerequisites import NO_PREREQUISITES  # noqa: E402


def prerequisite_graph(db, flag, environment):
    return NO_PREREQUISITES


def prerequisites_of(db, flags):
    return NO_PREREQUISITES


def flags_with_prerequisites(db, ids=None):
    return frozenset()
"""


def without_the_read_path(tree: Path) -> None:
    """Take it out of the copy at *tree*."""
    module = tree.joinpath("backend", "app", *READS)
    source = module.read_text(encoding="utf-8")
    source, found = IMPORT.subn("", source)
    assert found == 1, f"{found} matches of {IMPORT.pattern}: update it"
    source, found = SECTION.subn(NOTHING_READ, source)
    assert found == 1, f"{found} matches of {SECTION.pattern}: update it"
    module.write_text(source, encoding="utf-8")
