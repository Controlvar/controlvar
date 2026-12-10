"""What the guardrails table adds to the code (#2218), for the tests that copy
this tree and take it out to stand for the release before it.

``t2218_guardrails``'s file, the model module ``guardrail.py`` and its entry in
``CORE_MODEL_MODULES``; and ``services/experiment_guardrails.py``, through which
every other module reads and writes an experiment metric's guardrail. The copy
loses the first three and gets, in place of the last, ``STAND_IN``: a module
with the same names that reads and writes nothing, as the release before them
did (no guardrail is stored, answered, hashed or checked). So the copy names
neither the table nor the model. Each pattern is a whole statement and is
found exactly once; if one is not found, the test that uses this says so
rather than testing the wrong tree. No git: a copy made by
``scripts/core_build.sh`` has no ``.git``.
"""

from __future__ import annotations

import re
from pathlib import Path

REVISION = "t2218_guardrails"

#: The model module the copy loses.
MODEL = ("models", "guardrail.py")

#: The module the copy's other modules reach the table through.
SERVICE = ("services", "experiment_guardrails.py")

#: What the copy has in its place: the names the other modules import.
STAND_IN = '''"""The release before guardrails: nothing is read or written."""

from types import SimpleNamespace

DEFINITION_FIELDS = ("max_harm_percent", "action", "min_users")


def guardrails_of(db, metric_ids):
    return {}


def stored_guardrails(experiments):
    return {}


def add_guardrails(db, metrics):
    return None


def guardrail_response(row):
    return None


def run_guardrail_pass(db, current_time, **kwargs):
    return SimpleNamespace(failed=0, changed_ids=[], paused_ids=[], alerts=[])
'''

#: The file under ``backend/app``: what is removed from it.
ADDED = {
    ("models", "__init__.py"): (re.compile(r'(?m)^    "guardrail",\n'),),
}


def without_the_guardrails(tree: Path) -> None:
    """Remove the revision, the model and its registry entry from the copy at
    *tree*, and put ``STAND_IN`` in place of the guardrail service."""
    app = tree / "backend" / "app"
    (revision_file,) = (app / "db" / "migrations" / "versions").glob(f"{REVISION}_*.py")
    revision_file.unlink()
    app.joinpath(*MODEL).unlink()
    service = app.joinpath(*SERVICE)
    assert service.is_file(), f"{service} is gone: update SERVICE"
    service.write_text(STAND_IN, encoding="utf-8")
    for parts, additions in ADDED.items():
        module = app.joinpath(*parts)
        source = module.read_text(encoding="utf-8")
        for addition in additions:
            source, found = addition.subn("", source)
            assert found == 1, f"{found} matches of {addition.pattern}: update it"
        module.write_text(source, encoding="utf-8")
