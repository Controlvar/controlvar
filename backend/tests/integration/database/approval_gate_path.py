"""What reading and writing the approval tables adds to the code (#2013), for
the tests that copy this tree and take it out to stand for a release without
it.

Every read and write of ``flag_environment_policies`` and
``flag_approval_requests`` is in three places: the gate
(``backend/app/api/flag_approval_gate.py``), the approval-request routes
(``backend/app/api/v1/endpoints/flag_approvals.py``) and the environment
routes' ``_hold``. The copy has, in their place, a gate under which no
environment requires approval and nothing is read (the names the routes
import, each refusing nothing), no approval-request route, and a ``_hold``
that holds nothing; and the environment routes no longer import the request
model. With that, no module left under ``backend/app`` or
``modules/backend/app`` names the model, which is checked, so the copy serves
and changes flags as the release before approvals did. If a module or a
pattern is not found exactly once, the test that uses this says so rather than
testing the wrong tree.
"""

from __future__ import annotations

import re
import textwrap
from pathlib import Path

#: The model's module, which nothing left in the copy may name.
MODEL = "backend.app.models.flag_approval"

#: The gate, as the copy has it: no environment requires approval.
NOTHING_REQUIRED = textwrap.dedent(
    '''
    """This copy's gate: no environment requires approval, and nothing reads
    the approval tables."""

    NEVER = "never"
    IF_ACTIVE = "active"
    ALWAYS = "always"
    SERVING_ENV_FIELDS = ()
    # The flag document import (#2216) reads these two as well; with no
    # environment protected it refuses nothing, as the routes.
    FLAG_LEVEL_FIELDS = ()


    def policies(db):
        return {}


    def protected_environments(db):
        return ()


    def approver_role(rows, environment):
        return "ADMIN"


    def refuse_status_change(db, flag_id):
        return None


    def refuse_flag_level_change(db):
        return None


    def refuse_turned_on_create(db, is_active):
        return None


    def refuse_stable_update(protected, flag, sent):
        return None


    def bulk_refusal_text(protected, action, flag_id):
        return None


    def refuse_rollout_change(db, when, schedule=None):
        return None


    def _not_in_this_copy(*args, **kwargs):
        raise AssertionError("this copy has no approval requests")


    changed_fields = _not_in_this_copy
    flag_level_refusal_text = _not_in_this_copy
    pending_refusal_text = _not_in_this_copy
    read_requests = _not_in_this_copy
    request_audit = _not_in_this_copy
    '''
)

#: The modules replaced whole, each named with a line of the module it
#: replaces, so a renamed one fails here.
REPLACED = {
    ("api", "flag_approval_gate.py"): (
        "def protected_environments(",
        NOTHING_REQUIRED,
    ),
    ("api", "v1", "endpoints", "flag_approvals.py"): (
        "def approve_approval_request(",
        "from fastapi import APIRouter\n\nrouter = APIRouter()\n",
    ),
}

#: The environment routes: the model's import, and ``_hold`` up to the next
#: function, which the copy has as one that holds nothing.
ENVIRONMENT_ROUTES = ("api", "v1", "endpoints", "flag_environments.py")
REMOVED = (
    (
        re.compile(
            r"(?m)^from backend\.app\.models\.flag_approval import "
            r"(?:\([^)]*\bFlagApprovalRequest\b[^)]*\)"
            r"|[^\n(]*\bFlagApprovalRequest\b[^\n]*)\n"
        ),
        "",
    ),
    (
        re.compile(r"(?ms)^def _hold\(.*?(?=^def )"),
        "def _hold(*args, **kwargs):\n    return None\n\n\n",
    ),
)


def without_the_approval_gate(tree: Path) -> None:
    """Take it out of the copy at *tree*."""
    app = tree / "backend" / "app"
    for parts, (line, replacement) in REPLACED.items():
        module = app.joinpath(*parts)
        assert line in module.read_text(encoding="utf-8"), f"{module}: update it"
        module.write_text(replacement, encoding="utf-8")
    module = app.joinpath(*ENVIRONMENT_ROUTES)
    source = module.read_text(encoding="utf-8")
    for pattern, replacement in REMOVED:
        source, found = pattern.subn(replacement, source)
        assert found == 1, f"{found} matches of {pattern.pattern}: update it"
    module.write_text(source, encoding="utf-8")
    naming = sorted(
        str(path.relative_to(tree))
        for root in (app, tree / "modules" / "backend" / "app")
        if root.is_dir()
        for path in root.rglob("*.py")
        if MODEL in path.read_text(encoding="utf-8")
    )
    assert naming == [], f"{naming} still name {MODEL}: update this"
