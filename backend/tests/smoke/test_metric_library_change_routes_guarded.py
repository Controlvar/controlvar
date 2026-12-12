"""Every route that can change the metric library is accounted for (#2213).

The library uses the EXPERIMENT permissions (``metric_library._require_permission``):
every role reads and lists, DEVELOPER and ADMIN create and change. A route that
forgot the call would let any signed-in user repoint a library metric that
later experiments copy, so this pins the exact set of mutating routes under
``/api/v1/metric-library`` and the action each one checks, and the action each
reading route checks. A new route there fails ``test_the_inventory_is_exact``
until it is classified here; there is no DELETE.

Routes are read through ``effective_route_contexts``, as
``test_segment_change_routes_guarded.py`` does: plain ``app.routes`` holds the
included routers lazily.
"""

from __future__ import annotations

import inspect

import pytest
from fastapi.routing import APIRoute

from backend.app.main import app

pytestmark = [pytest.mark.smoke, pytest.mark.regression]

PREFIX = "/api/v1/metric-library"

#: (method, path) -> the ``Action`` member the route passes to
#: ``_require_permission(current_user, Action.<X>)``.
INVENTORY = {
    ("GET", "/api/v1/metric-library"): "LIST",
    ("POST", "/api/v1/metric-library"): "CREATE",
    ("GET", "/api/v1/metric-library/uses"): "READ",
    ("GET", "/api/v1/metric-library/{id}"): "READ",
    ("PATCH", "/api/v1/metric-library/{id}"): "UPDATE",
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


def _routes(application):
    return {
        (method, path): ctx
        for method, path, ctx in _contexts(application)
        if method != "HEAD" and (path == PREFIX or path.startswith(PREFIX + "/"))
    }


def test_the_inventory_is_exact():
    found = set(_routes(app))
    assert found == set(INVENTORY), (
        f"unclassified: {sorted(found - set(INVENTORY))}; "
        f"gone: {sorted(set(INVENTORY) - found)}"
    )
    assert len(INVENTORY) == 5
    assert not any(method == "DELETE" for method, _ in found)


@pytest.mark.parametrize("key", sorted(INVENTORY), ids=lambda k: f"{k[0]} {k[1]}")
def test_each_route_checks_its_action(key):
    source = inspect.getsource(_routes(app)[key].endpoint)
    action = INVENTORY[key]
    calls = [
        line.strip()
        for line in source.splitlines()
        if "_require_permission(" in line and not line.strip().startswith("#")
    ]
    assert calls == [f"_require_permission(current_user, Action.{action})"], calls
