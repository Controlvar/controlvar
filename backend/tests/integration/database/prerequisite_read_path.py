"""What reading and setting flag prerequisites adds to the code (#2014), for
the tests that copy this tree and take it out to stand for a release without
it.

Every read of ``flag_prerequisites`` is in the section of
``backend/app/services/flag_environment_reads.py`` that starts at its heading;
the copy keeps the three functions with bodies that read nothing (no flag
requires another), and drops the model import. With that, no statement names
the table, every flag is evaluated without prerequisites, and the ruleset and
the stale-flag advice treat every flag as requiring nothing, as the release
before them does.

Setting them is the routes' module and the write module, the routes' mount in
``api.py``, and the flag delete's check and its answer to the database's
refusal (:func:`without_the_routes`). The copy loses all of them, so its
delete of a flag another flag requires answers what the release before them
answers, and nothing in it imports the write module or the model.

If a heading, an import or a block is not found exactly once, the test that
uses this says so rather than testing the wrong tree.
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


#: The two modules that set prerequisites, removed from the copy.
ROUTES = ("api", "v1", "endpoints", "flag_prerequisites.py")
WRITES = ("services", "flag_prerequisite_writes.py")

#: Each file's blocks that name them, each removed (found exactly once).
ROUTE_BLOCKS = {
    ("api", "api.py"): (
        re.compile(r"(?m)^    flag_prerequisites,\n"),
        re.compile(
            r"(?ms)^    # #2014: the flags a flag requires.*?"
            r"^        flag_prerequisites\.router,[^\n]*\n    \)\n"
        ),
    ),
    ("api", "v1", "endpoints", "feature_flags.py"): (
        re.compile(
            r"(?ms)^from backend\.app\.services\.flag_prerequisite_writes import "
            r"\(\n.*?^\)\n"
        ),
        re.compile(
            r"(?ms)^    # A flag other flags require is not deleted \(#2014\)\..*?"
            r"^        raise HTTPException\(status_code=status\.HTTP_409_CONFLICT, "
            r"detail=required\)\n"
        ),
        re.compile(
            r"(?ms)^    except IntegrityError as e:\n"
            r"        if not is_prerequisite_violation\(e\):\n.*?^        \) from None\n"
        ),
    ),
}

#: The flag document export (#2216) checks prerequisites with the write
#: module's own checks; the release before prerequisites has no such export,
#: so the copy loses its two modules and its section of the export routes.
DOCUMENT = (("services", "flag_document.py"), ("schemas", "flag_document.py"))
DOCUMENT_BLOCKS = (
    re.compile(r"(?m)^from backend\.app\.schemas\.flag_document import [^\n]*\n"),
    re.compile(r"(?ms)^from backend\.app\.services\.flag_document import \(\n.*?^\)\n"),
    re.compile(
        r"(?ms)^\n\n# -+\n# Export: the flag document \(#2216, beta\)\n# -+\n.*\Z"
    ),
)

#: The flag document import (#2216) reads the document with the export's
#: checks and writes prerequisites with the write module; the release before
#: prerequisites has no such import either, so the copy loses its two modules
#: and their mount in ``api.py``.
DOCUMENT_IMPORT = (
    ("services", "flag_document_import.py"),
    ("api", "v1", "endpoints", "flag_import.py"),
)
DOCUMENT_IMPORT_BLOCKS = (
    re.compile(r"(?m)^    flag_import,\n"),
    re.compile(
        r"(?ms)^    # #2216: importing a flag document.*?"
        r"^        flag_import\.router,[^\n]*\n    \)\n"
    ),
)

#: What no module of the copy may still name.
SETTING_NAMES = ("flag_prerequisite_writes", "flag_prerequisites.router")


def without_the_routes(tree: Path) -> None:
    """Take the routes that set prerequisites, and the flag delete's refusal,
    out of the copy at *tree*."""
    app = tree / "backend" / "app"
    for parts in (ROUTES, WRITES):
        app.joinpath(*parts).unlink()
    for parts, blocks in ROUTE_BLOCKS.items():
        module = app.joinpath(*parts)
        source = module.read_text(encoding="utf-8")
        for block in blocks:
            source, found = block.subn("", source)
            assert found == 1, f"{found} matches of {block.pattern}: update it"
        module.write_text(source, encoding="utf-8")
    for parts in DOCUMENT:
        app.joinpath(*parts).unlink()
    module = app.joinpath("api", "v1", "endpoints", "export.py")
    source = module.read_text(encoding="utf-8")
    for block in DOCUMENT_BLOCKS:
        source, found = block.subn("", source)
        assert found == 1, f"{found} matches of {block.pattern}: update it"
    module.write_text(source, encoding="utf-8")
    for parts in DOCUMENT_IMPORT:
        app.joinpath(*parts).unlink()
    module = app.joinpath("api", "api.py")
    source = module.read_text(encoding="utf-8")
    for block in DOCUMENT_IMPORT_BLOCKS:
        source, found = block.subn("", source)
        assert found == 1, f"{found} matches of {block.pattern}: update it"
    module.write_text(source, encoding="utf-8")
    roots = [app, tree / "modules" / "backend" / "app"]
    still = sorted(
        str(path.relative_to(tree))
        for root in roots
        if root.is_dir()
        for path in root.rglob("*.py")
        if any(name in path.read_text(encoding="utf-8") for name in SETTING_NAMES)
    )
    assert not still, f"{still} still name {SETTING_NAMES}"
