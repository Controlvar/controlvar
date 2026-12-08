"""What the guardrails table adds to the code (#2218), for the tests that copy
this tree and take it out to stand for the release before it.

``t2218_guardrails``'s file, the model module ``guardrail.py`` and its entry in
``CORE_MODEL_MODULES``. Nothing else names the table, so without them the copy
names neither the table nor the model, as the release before them did. Each
pattern is a whole statement and is found exactly once; if one is not found,
the test that uses this says so rather than testing the wrong tree. No git: a
copy made by ``scripts/core_build.sh`` has no ``.git``.
"""

from __future__ import annotations

import re
from pathlib import Path

REVISION = "t2218_guardrails"

#: The model module the copy loses.
MODEL = ("models", "guardrail.py")

#: The file under ``backend/app``: what is removed from it.
ADDED = {
    ("models", "__init__.py"): (re.compile(r'(?m)^    "guardrail",\n'),),
}


def without_the_guardrails(tree: Path) -> None:
    """Remove the revision, the model and its registry entry from the copy at
    *tree*."""
    app = tree / "backend" / "app"
    (revision_file,) = (app / "db" / "migrations" / "versions").glob(f"{REVISION}_*.py")
    revision_file.unlink()
    app.joinpath(*MODEL).unlink()
    for parts, additions in ADDED.items():
        module = app.joinpath(*parts)
        source = module.read_text(encoding="utf-8")
        for addition in additions:
            source, found = addition.subn("", source)
            assert found == 1, f"{found} matches of {addition.pattern}: update it"
        module.write_text(source, encoding="utf-8")
