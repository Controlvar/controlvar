"""What the guardrails table adds to the code (#2218), for the tests that copy
this tree and take it out to stand for the release before it.

``t2218_guardrails``'s file, the model module ``guardrail.py`` and its entry in
``CORE_MODEL_MODULES``; ``services/experiment_guardrails.py``, through which
every other module reads and writes an experiment metric's guardrail; and
``services/rollout_guardrails.py``, which checks a rollout schedule's, with the
two modules that read the model for a schedule's guardrails themselves (the
rollout scheduler's gate and the rollout service's writes). The copy loses the
first three and gets, in place of each service, ``STAND_IN`` or
``ROLLOUT_STAND_IN``: a module with the same names that reads and writes
nothing, as the release before them did (no guardrail is stored, answered,
hashed or checked). In the two modules the model's import becomes
``Guardrail = None``; only a schedule with guardrails or a metric-based stage
reaches it, and the tests that use the copy make neither. A schedule's answer
loses its ``guardrails`` field. So the copy names neither the table nor the
model. Each pattern is a whole statement and is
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

#: The module the rollout schedule routes and the rollout scheduler reach a
#: schedule's guardrails through.
ROLLOUT_SERVICE = ("services", "rollout_guardrails.py")

#: What the copy has in its place: the names the other modules import.
ROLLOUT_STAND_IN = '''"""The release before guardrails: nothing is read or written."""

from types import SimpleNamespace


def guardrails_by_schedule(db, schedule_ids):
    return {}


def run_rollout_guardrail_pass(db, current_time, **kwargs):
    return SimpleNamespace(alerts=[])
'''

#: The files under ``backend/app``: what is removed from each. A schedule's
#: answer loses its ``guardrails`` field, which the release before did not serve.
ADDED = {
    ("models", "__init__.py"): (re.compile(r'(?m)^    "guardrail",\n'),),
    ("schemas", "rollout_schedule.py"): (
        re.compile(
            r"(?ms)^    guardrails: List\[RolloutGuardrailResponse\] = Field\(\n"
            r".*?^    \)\n"
        ),
    ),
}

#: The model's import in the modules that read a schedule's guardrails
#: themselves, and what it becomes in the copy.
MODEL_IMPORT = re.compile(
    r"(?m)^from backend\.app\.models\.guardrail import Guardrail\n"
)
NO_MODEL = "Guardrail = None\n"
READ_THE_MODEL = (("core", "rollout_scheduler.py"), ("services", "rollout_service.py"))


def without_the_guardrails(tree: Path) -> None:
    """Remove the revision, the model and its registry entry from the copy at
    *tree*, put ``STAND_IN`` and ``ROLLOUT_STAND_IN`` in place of the two
    guardrail services, and ``NO_MODEL`` in place of the model's import."""
    app = tree / "backend" / "app"
    (revision_file,) = (app / "db" / "migrations" / "versions").glob(f"{REVISION}_*.py")
    revision_file.unlink()
    app.joinpath(*MODEL).unlink()
    for parts, stand_in in ((SERVICE, STAND_IN), (ROLLOUT_SERVICE, ROLLOUT_STAND_IN)):
        service = app.joinpath(*parts)
        assert service.is_file(), f"{service} is gone: update {parts[-1]}'s entry"
        service.write_text(stand_in, encoding="utf-8")
    for parts, additions in ADDED.items():
        module = app.joinpath(*parts)
        source = module.read_text(encoding="utf-8")
        for addition in additions:
            source, found = addition.subn("", source)
            assert found == 1, f"{found} matches of {addition.pattern}: update it"
        module.write_text(source, encoding="utf-8")
    for parts in READ_THE_MODEL:
        module = app.joinpath(*parts)
        source, found = MODEL_IMPORT.subn(NO_MODEL, module.read_text(encoding="utf-8"))
        assert found == 1, f"{found} matches of {MODEL_IMPORT.pattern} in {module}"
        module.write_text(source, encoding="utf-8")
