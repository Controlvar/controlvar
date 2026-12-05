"""Every route that can change a segment is accounted for (#440).

Segments use the EXPERIMENT permissions (``segments._require_permission``):
ANALYST and VIEWER read, DEVELOPER and ADMIN change. A route that forgot the
call would let any signed-in user change who a segment holds, so this pins the
exact set of mutating routes under ``/api/v1/segments`` and the action each
one checks. A new mutating route there fails ``test_the_inventory_is_exact``
until it is classified here.

Routes are read through ``effective_route_contexts``, as
``test_flag_change_routes_guarded.py`` does: plain ``app.routes`` holds the
included routers lazily.

The create and the update also carry a role dependency, so a role that may
not save a segment is refused before the path and the body are checked; the
routes keep their own check after it. No other route under the prefix
carries one.
"""

from __future__ import annotations

import asyncio
import inspect
import types

import pytest
from fastapi import HTTPException
from fastapi.routing import APIRoute

from backend.app.api import deps
from backend.app.api.v1.endpoints import segments
from backend.app.main import app

pytestmark = [pytest.mark.smoke, pytest.mark.regression]

PREFIX = "/api/v1/segments"
MUTATING = {"POST", "PUT", "PATCH", "DELETE"}

#: (method, path) -> the ``Action`` member the route passes to
#: ``_require_permission(current_user, Action.<X>)``.
INVENTORY = {
    ("POST", "/api/v1/segments"): "CREATE",
    ("PUT", "/api/v1/segments/{segment_id}"): "UPDATE",
    ("DELETE", "/api/v1/segments/{segment_id}"): "DELETE",
    ("POST", "/api/v1/segments/{segment_id}/members"): "UPDATE",
    ("POST", "/api/v1/segments/{segment_id}/members/remove"): "UPDATE",
    # POSTs that only read: any role may call them.
    ("POST", "/api/v1/segments/bulk-evaluate"): "READ",
    ("POST", "/api/v1/segments/{segment_id}/evaluate"): "READ",
    ("POST", "/api/v1/segments/{segment_id}/preview"): "READ",
}


def _contexts(application):
    for route in application.routes:
        contexts = getattr(route, "effective_route_contexts", None)
        if contexts is None:
            if not isinstance(route, APIRoute):
                continue
            contexts = (route,)
        for ctx in contexts() if callable(contexts) else contexts:
            for method in getattr(ctx, "methods", None) or ():
                yield method, ctx.path, ctx


def _mutating_routes(application):
    return {
        (method, path): ctx
        for method, path, ctx in _contexts(application)
        if method in MUTATING and (path == PREFIX or path.startswith(PREFIX + "/"))
    }


def test_the_inventory_is_exact():
    found = set(_mutating_routes(app))
    assert found == set(INVENTORY), (
        f"unclassified: {sorted(found - set(INVENTORY))}; "
        f"gone: {sorted(set(INVENTORY) - found)}"
    )
    assert len(INVENTORY) == 8


@pytest.mark.parametrize("key", sorted(INVENTORY), ids=lambda k: f"{k[0]} {k[1]}")
def test_each_route_checks_its_action(key):
    source = inspect.getsource(_mutating_routes(app)[key].endpoint)
    action = INVENTORY[key]
    calls = [
        line.strip()
        for line in source.splitlines()
        if "_require_permission(" in line and not line.strip().startswith("#")
    ]
    assert calls == [f"_require_permission(current_user, Action.{action})"], calls


# --- the role dependencies of the create and the update ---------------------

#: Each save refused by a role dependency before its path and body are
#: checked, that dependency, and the action it asks about.
ROLE_GATES = {
    ("POST", "/api/v1/segments"): (segments.require_segment_create, "create"),
    ("PUT", "/api/v1/segments/{segment_id}"): (
        segments.require_segment_update,
        "update",
    ),
}


def _sub_dependants(dependant):
    for dep in dependant.dependencies:
        yield dep
        yield from _sub_dependants(dep)


def test_only_the_create_and_the_update_carry_a_segment_role_dependency():
    """Every route under ``/api/v1/segments`` is walked, reads included: the
    create and the update each carry their own dependency, and every other
    route, a new one too, carries neither."""
    routes = {
        (method, path): ctx
        for method, path, ctx in _contexts(app)
        if path == PREFIX or path.startswith(PREFIX + "/")
    }
    assert set(INVENTORY) <= set(routes)
    assert ("GET", PREFIX) in routes
    gates = {gate for gate, _ in ROLE_GATES.values()}
    carried = {
        key: {dep.call for dep in _sub_dependants(ctx.dependant)} & gates
        for key, ctx in routes.items()
    }
    assert carried == {
        key: {ROLE_GATES[key][0]} if key in ROLE_GATES else set() for key in routes
    }


@pytest.mark.parametrize("key", sorted(ROLE_GATES), ids=lambda k: f"{k[0]} {k[1]}")
def test_each_segment_role_dependency_is_async_and_takes_the_active_user(key):
    """The dependency reads the caller from ``get_current_active_user``, so an
    inactive account still answers 400 before the 403; and it is async, as the
    role dependencies in ``deps.py`` are."""
    gate, _ = ROLE_GATES[key]
    assert inspect.iscoroutinefunction(gate)
    found = [
        dep
        for dep in _sub_dependants(_mutating_routes(app)[key].dependant)
        if dep.call is gate
    ]
    assert found, f"{gate.__name__} is not a dependency of {key}"
    for dep in found:
        assert [sub.call for sub in dep.dependencies] == [deps.get_current_active_user]


@pytest.mark.parametrize("allowed", (True, False), ids=("admitted", "refused"))
@pytest.mark.parametrize("key", sorted(ROLE_GATES), ids=lambda k: f"{k[0]} {k[1]}")
def test_each_segment_role_dependency_asks_its_own_action(monkeypatch, key, allowed):
    """Without a database: the dependency asks the permission check about
    experiments and its own action, once, and answers what the check says,
    the caller or the route's 403."""
    gate, action = ROLE_GATES[key]
    asked = []

    def check(user, resource, asked_action):
        asked.append((user, resource.value, asked_action.value))
        return allowed

    monkeypatch.setattr(segments, "check_permission", check)
    caller = types.SimpleNamespace(is_superuser=False, role=None)

    if allowed:
        assert asyncio.run(gate(caller)) is caller
    else:
        with pytest.raises(HTTPException) as refused:
            asyncio.run(gate(caller))
        assert refused.value.status_code == 403
        assert refused.value.detail == (
            "Not enough permissions to perform this action on segments"
        )
    assert asked == [(caller, "experiment", action)]
