"""A flag change's gate admits exactly the callers its route's own check admits (#2453).

Every mutating route that depends on ``deps.require_feature_flag_update`` or
``deps.require_feature_flag_delete`` is read from the application's
dependency graph, with the action its own check asks once the flag is loaded
(``can_act_on_feature_flag``, in the handler or in ``_require_update_on_flag``).
For each built-in role and none, superuser or not, each set of
``feature_flag`` grants (none, update, delete, both) and a flag with no
owner, the caller's own or another user's, the gate admits the caller exactly
when that check does, with the shipped ``FEATURE_FLAG_SCOPE``. A custom role or
direct grant can hold ``feature_flag (delete)`` without ``feature_flag
(update)``, so a delete behind the UPDATE gate would refuse a caller its
route admits.

No database: the grants are planted by replacing ``granted_permissions``, which
both ``check_permission`` and ``can_act_on_feature_flag`` ask.
"""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend.app.api import deps
from backend.app.core import permissions
from backend.app.core.permissions import Action, can_act_on_feature_flag
from backend.app.main import app
from backend.app.models.user import UserRole
from backend.tests.smoke.test_flag_change_routes_guarded import (
    ACTION_GATES,
    _all_mutating_routes,
    _dependency_calls,
    _route_actions,
)

pytestmark = [pytest.mark.unit, pytest.mark.regression]

GRANTS = {
    "no grant": frozenset(),
    "update": frozenset({("feature_flag", "update")}),
    "delete": frozenset({("feature_flag", "delete")}),
    "update and delete": frozenset(
        {("feature_flag", "update"), ("feature_flag", "delete")}
    ),
}
ROLES = [*UserRole, None]
OWNERS = ("no owner", "own", "another user's")


def _gated_routes():
    """Each route with a flag gate, read from the dependency graph: its gate
    and the one action its own check asks."""
    found = {}
    for key, ctx in _all_mutating_routes(app).items():
        gates = [g for g in ACTION_GATES if g in set(_dependency_calls(ctx.dependant))]
        if not gates:
            continue
        actions = _route_actions(ctx.endpoint)
        assert len(gates) == 1 and len(actions) == 1, (key, gates, actions)
        (action,) = actions
        found[key] = (gates[0], Action[action.split(".")[-1]])
    return found


def _gate_admits(gate, user) -> bool:
    try:
        asyncio.run(gate(current_user=user))
    except HTTPException as refused:
        assert refused.status_code == 403
        return False
    return True


def _disagreements(monkeypatch, routes):
    """Every caller and flag for which a route's gate and its own check give
    different answers, with the two answers (gate, route)."""
    found = {}
    for grant, held in GRANTS.items():
        monkeypatch.setattr(permissions, "granted_permissions", lambda _user: held)
        for role in ROLES:
            for superuser in (False, True):
                user = SimpleNamespace(
                    id=uuid.uuid4(), role=role, is_superuser=superuser, is_active=True
                )
                owner_ids = {
                    "no owner": None,
                    "own": user.id,
                    "another user's": uuid.uuid4(),
                }
                for key, (gate, action) in routes.items():
                    gate_says = _gate_admits(gate, user)
                    for owner in OWNERS:
                        route_says = can_act_on_feature_flag(
                            user, owner_ids[owner], action
                        )
                        if gate_says != route_says:
                            case = (key, getattr(role, "value", None), superuser)
                            found[(*case, grant, owner)] = (gate_says, route_says)
    return found


def test_each_gate_admits_exactly_whom_its_route_admits(monkeypatch):
    routes = _gated_routes()
    assert len(routes) == 22
    assert sorted({gate.__name__ for gate, _ in routes.values()}) == [
        "require_feature_flag_delete",
        "require_feature_flag_update",
    ]
    assert _disagreements(monkeypatch, routes) == {}


def test_a_delete_only_grant_passes_the_delete_gate_and_no_other(monkeypatch):
    """The positive control of the comparison above: a VIEWER holding only
    ``feature_flag (delete)`` is admitted by the delete and refused by every
    UPDATE route, by the gate and by the route alike."""
    held = GRANTS["delete"]
    monkeypatch.setattr(permissions, "granted_permissions", lambda _user: held)
    viewer = SimpleNamespace(
        id=uuid.uuid4(), role=UserRole.VIEWER, is_superuser=False, is_active=True
    )
    answers = {
        key: (_gate_admits(gate, viewer), can_act_on_feature_flag(viewer, None, action))
        for key, (gate, action) in _gated_routes().items()
    }
    assert answers.pop(("DELETE", "/api/v1/feature-flags/{flag_id}")) == (True, True)
    assert set(answers.values()) == {(False, False)}


def test_an_update_gate_on_the_delete_would_be_named(monkeypatch):
    """Not vacuous: the UPDATE gate in front of the delete refuses a
    delete-only grant the delete admits, and the comparison names it."""
    key = ("DELETE", "/api/v1/feature-flags/{flag_id}")
    planted = {key: (deps.require_feature_flag_update, Action.DELETE)}
    found = _disagreements(monkeypatch, planted)
    assert (key, "viewer", False, "delete", "another user's") in found
    assert found[(key, "viewer", False, "delete", "another user's")] == (False, True)
