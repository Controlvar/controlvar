"""Every route that can change a feature flag is accounted for.

The per-flag rule (``can_act_on_feature_flag``) only protects the routes that
call it.  Two of the routes that change flags once called nothing at all, so
this pins the exact set of mutating routes under ``/feature-flags``,
``/environments``, ``/rollout-schedules``, ``/safety`` and
``/approval-requests`` (#2013) and says, for each, what guards it.  A new mutating route there fails ``test_the_inventory_is_exact``
until it is classified here -- that is the point.

Routes are read through ``effective_route_contexts``: FastAPI >= 0.141 keeps
``include_router`` as a lazy entry, so plain ``app.routes`` holds only a handful
of entries and would see none of these (``test_app_routes_alone_would_see_nothing``).

Every one of these routes but five carries a gate (#2453): a role dependency
that refuses a caller who may not make the change before the path and the
body are validated and any flag is looked up. ``GATED`` names each route's
gate and ``EXEMPT`` gives each of the five its reason
(``test_every_flag_change_is_gated_or_exempt``,
``test_each_route_carries_its_gate_and_no_other``). The routes keep their own
check after the gate, and each gate asks the action that check asks
(``test_each_gate_asks_the_action_its_route_asks``). A mutating route outside
the inventory whose module calls a flag check, or which depends on a flag
gate, fails ``test_no_flag_change_is_outside_the_inventory``.

The experiment create and update carry a role dependency too. Every mutating
route whose body is one of the gated operations' models must carry one of the
four gates (``test_each_body_of_a_gated_change_is_gated``),
and every route that saves a segment's model its segment dependency
(``test_a_segment_save_is_role_gated_and_the_preview_is_not``).
"""

from __future__ import annotations

import ast
import importlib.util
import inspect
import sys
import textwrap
import typing

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.routing import APIRoute

from backend.app.api import deps
from backend.app.api.v1.endpoints import alert_hooks, flag_approvals, flag_import
from backend.app.api.v1.endpoints import experiments as experiment_routes
from backend.app.api.v1.endpoints import segments as segment_routes
from backend.app.api.v1.endpoints.flag_prerequisites import FlagPrerequisitesUpdate
from backend.app.main import app
from backend.app.schemas.experiment import ExperimentCreate, ExperimentUpdate
from backend.app.schemas.feature_flag import FeatureFlagCreate, FeatureFlagUpdate
from backend.app.schemas.flag_environment import FlagEnvironmentUpdate
from backend.app.schemas.segment import SegmentCreate, SegmentUpdate

pytestmark = [pytest.mark.smoke, pytest.mark.regression]

PREFIXES = (
    "/api/v1/feature-flags",
    "/api/v1/environments",
    "/api/v1/rollout-schedules",
    "/api/v1/safety",
    # Approval requests for flag changes (#2013): approving applies one.
    "/api/v1/approval-requests",
)
MUTATING = {"POST", "PUT", "PATCH", "DELETE"}

# What each route checks itself, after its gate (GATED) or without one
# (EXEMPT).
FLAG_RULE = "calls can_act_on_feature_flag"
UPDATE_GATE = (
    "role-gated via Depends(require_feature_flag_update), then calls "
    "can_act_on_feature_flag"
)
ROLLOUT_RULE = "calls _require_update_on_flag (UPDATE on the schedule's flag)"
CREATE_GATE = "role-gated via Depends(can_create_feature_flag)"
SUPERUSER = "superuser-only (Depends(get_current_superuser))"
API_KEY = "exempt: an API-key evaluation that changes nothing"
APPROVER = "calls can_approve_flag_change (after UPDATE on the request's flag)"
REQUESTER_OR_SUPERUSER = "calls can_cancel_flag_change (the requester or a superuser)"
ALERT_HOOK_TOKEN = (
    "an alert hook's token (Depends(require_alert_hook)): acts only on the "
    "hook's own flags, as a superuser set them"
)

INVENTORY = {
    ("POST", "/api/v1/feature-flags/"): CREATE_GATE,
    # The no-slash twin of the create route (#94), hidden from the OpenAPI
    # document; the same endpoint function, so the same gate.
    ("POST", "/api/v1/feature-flags"): CREATE_GATE,
    ("POST", "/api/v1/feature-flags/bulk-toggle"): FLAG_RULE,
    ("POST", "/api/v1/feature-flags/evaluate/{flag_key}"): API_KEY,
    ("PUT", "/api/v1/feature-flags/{flag_id}"): UPDATE_GATE,
    ("DELETE", "/api/v1/feature-flags/{flag_id}"): FLAG_RULE,
    ("POST", "/api/v1/feature-flags/{flag_id}/activate"): FLAG_RULE,
    ("POST", "/api/v1/feature-flags/{flag_id}/deactivate"): FLAG_RULE,
    ("POST", "/api/v1/feature-flags/{flag_id}/toggle"): FLAG_RULE,
    ("POST", "/api/v1/feature-flags/{flag_id}/enable"): FLAG_RULE,
    ("POST", "/api/v1/feature-flags/{flag_id}/disable"): FLAG_RULE,
    ("POST", "/api/v1/feature-flags/{flag_id}/unarchive"): FLAG_RULE,
    # A flag's settings per environment (#2011).
    ("PUT", "/api/v1/feature-flags/{flag_id}/environments/{environment}"): UPDATE_GATE,
    (
        "POST",
        "/api/v1/feature-flags/{flag_id}/environments/{target}/promote",
    ): FLAG_RULE,
    # The flags a flag requires (#2014): a change of who gets the flag.
    ("PUT", "/api/v1/feature-flags/{flag_id}/prerequisites"): UPDATE_GATE,
    # Whether an environment requires approval (#2013): a superuser's alone.
    ("PUT", "/api/v1/environments/{environment}"): SUPERUSER,
    # Importing a flag document (#2216): the caller must be able to create or
    # change flags, and each created or replaced flag is checked on its own
    # (test_flag_document_import_api.py proves the per-flag check).
    ("POST", "/api/v1/feature-flags/import"): FLAG_RULE,
    ("POST", "/api/v1/rollout-schedules/"): ROLLOUT_RULE,
    ("PUT", "/api/v1/rollout-schedules/{schedule_id}"): ROLLOUT_RULE,
    ("DELETE", "/api/v1/rollout-schedules/{schedule_id}"): ROLLOUT_RULE,
    ("POST", "/api/v1/rollout-schedules/{schedule_id}/activate"): ROLLOUT_RULE,
    ("POST", "/api/v1/rollout-schedules/{schedule_id}/pause"): ROLLOUT_RULE,
    ("POST", "/api/v1/rollout-schedules/{schedule_id}/cancel"): ROLLOUT_RULE,
    ("POST", "/api/v1/rollout-schedules/{schedule_id}/stages"): ROLLOUT_RULE,
    ("PUT", "/api/v1/rollout-schedules/stages/{stage_id}"): ROLLOUT_RULE,
    ("DELETE", "/api/v1/rollout-schedules/stages/{stage_id}"): ROLLOUT_RULE,
    ("POST", "/api/v1/rollout-schedules/stages/{stage_id}/advance"): ROLLOUT_RULE,
    ("POST", "/api/v1/safety/settings"): SUPERUSER,
    ("POST", "/api/v1/safety/feature-flags/{feature_flag_id}/config"): SUPERUSER,
    ("POST", "/api/v1/safety/feature-flags/{feature_flag_id}/rollback"): SUPERUSER,
    # Approval requests (#2013).
    ("POST", "/api/v1/approval-requests/{request_id}/approve"): APPROVER,
    ("POST", "/api/v1/approval-requests/{request_id}/reject"): APPROVER,
    ("POST", "/api/v1/approval-requests/{request_id}/cancel"): REQUESTER_OR_SUPERUSER,
    # Alert hooks (#2217): the receiver, and the routes that manage hooks.
    ("POST", "/api/v1/safety/alerts/{hook_id}"): ALERT_HOOK_TOKEN,
    ("POST", "/api/v1/safety/alert-hooks"): SUPERUSER,
    ("PATCH", "/api/v1/safety/alert-hooks/{hook_id}"): SUPERUSER,
    ("DELETE", "/api/v1/safety/alert-hooks/{hook_id}"): SUPERUSER,
}

# --- the gates (#2453) ---------------------------------------------------------

_UPDATE = deps.require_feature_flag_update

#: Each gated route's gate: a route dependency, compared by identity.
GATED = {
    ("POST", "/api/v1/feature-flags/"): deps.can_create_feature_flag,
    ("POST", "/api/v1/feature-flags"): deps.can_create_feature_flag,
    ("POST", "/api/v1/feature-flags/bulk-toggle"): _UPDATE,
    ("PUT", "/api/v1/feature-flags/{flag_id}"): _UPDATE,
    ("DELETE", "/api/v1/feature-flags/{flag_id}"): deps.require_feature_flag_delete,
    ("POST", "/api/v1/feature-flags/{flag_id}/activate"): _UPDATE,
    ("POST", "/api/v1/feature-flags/{flag_id}/deactivate"): _UPDATE,
    ("POST", "/api/v1/feature-flags/{flag_id}/toggle"): _UPDATE,
    ("POST", "/api/v1/feature-flags/{flag_id}/enable"): _UPDATE,
    ("POST", "/api/v1/feature-flags/{flag_id}/disable"): _UPDATE,
    ("POST", "/api/v1/feature-flags/{flag_id}/unarchive"): _UPDATE,
    ("PUT", "/api/v1/feature-flags/{flag_id}/environments/{environment}"): _UPDATE,
    ("POST", "/api/v1/feature-flags/{flag_id}/environments/{target}/promote"): _UPDATE,
    ("PUT", "/api/v1/feature-flags/{flag_id}/prerequisites"): _UPDATE,
    ("POST", "/api/v1/rollout-schedules/"): _UPDATE,
    ("PUT", "/api/v1/rollout-schedules/{schedule_id}"): _UPDATE,
    ("DELETE", "/api/v1/rollout-schedules/{schedule_id}"): _UPDATE,
    ("POST", "/api/v1/rollout-schedules/{schedule_id}/activate"): _UPDATE,
    ("POST", "/api/v1/rollout-schedules/{schedule_id}/pause"): _UPDATE,
    ("POST", "/api/v1/rollout-schedules/{schedule_id}/cancel"): _UPDATE,
    ("POST", "/api/v1/rollout-schedules/{schedule_id}/stages"): _UPDATE,
    ("PUT", "/api/v1/rollout-schedules/stages/{stage_id}"): _UPDATE,
    ("DELETE", "/api/v1/rollout-schedules/stages/{stage_id}"): _UPDATE,
    ("POST", "/api/v1/rollout-schedules/stages/{stage_id}/advance"): _UPDATE,
    ("POST", "/api/v1/safety/settings"): deps.get_current_superuser,
    (
        "POST",
        "/api/v1/safety/feature-flags/{feature_flag_id}/config",
    ): deps.get_current_superuser,
    (
        "POST",
        "/api/v1/safety/feature-flags/{feature_flag_id}/rollback",
    ): deps.get_current_superuser,
    ("POST", "/api/v1/safety/alert-hooks"): deps.get_current_superuser,
    ("PATCH", "/api/v1/safety/alert-hooks/{hook_id}"): deps.get_current_superuser,
    ("DELETE", "/api/v1/safety/alert-hooks/{hook_id}"): deps.get_current_superuser,
    ("PUT", "/api/v1/environments/{environment}"): deps.get_current_superuser,
    ("POST", "/api/v1/feature-flags/import"): flag_import.may_import,
}

_APPROVER_REASON = (
    "its 403 names the approver role of the request's environment, so it "
    "needs the loaded request, and the dashboard shows that sentence; UPDATE "
    "on the request's flag is asked first, in _refuse_unless_approver"
)
#: The flag changes without a gate, each with its reason.
EXEMPT = {
    ("POST", "/api/v1/feature-flags/evaluate/{flag_key}"): (
        "an API-key evaluation: it changes nothing, and its caller is a key, "
        "not a user with a role"
    ),
    ("POST", "/api/v1/approval-requests/{request_id}/approve"): _APPROVER_REASON,
    ("POST", "/api/v1/approval-requests/{request_id}/reject"): _APPROVER_REASON,
    ("POST", "/api/v1/approval-requests/{request_id}/cancel"): (
        "the requester or a superuser may cancel, whatever the requester's "
        "role: a gate would stop a requester whose role was lowered after "
        "filing from cancelling"
    ),
    ("POST", "/api/v1/safety/alerts/{hook_id}"): (
        "an alert hook's token, not a user with a role: it acts only on the "
        "hook's own flags, as a superuser set them"
    ),
}

#: The gates of the flag changes.
FLAG_GATES = {
    deps.can_create_feature_flag,
    deps.require_feature_flag_update,
    deps.require_feature_flag_delete,
    deps.get_current_superuser,
    flag_import.may_import,
}
#: The gates that ask ``check_permission`` one action on flags, which the
#: route's own check must ask too.
ACTION_GATES = (deps.require_feature_flag_update, deps.require_feature_flag_delete)
#: The gates that read the caller from ``get_current_active_user``.
ACTIVE_USER_GATES = (*ACTION_GATES, deps.get_current_superuser, flag_import.may_import)
#: What a module that changes flags calls, and the gates it depends on.
FLAG_CHECKS = ("can_act_on_feature_flag(", "_require_update_on_flag(")
CHANGE_GATES = {
    deps.can_create_feature_flag,
    deps.require_feature_flag_update,
    deps.require_feature_flag_delete,
}


def _contexts(application):
    """(method, path, route context) for every HTTP route, flattened."""
    for route in application.routes:
        contexts = getattr(route, "effective_route_contexts", None)
        if contexts is None:
            # A route declared on the app itself (``@app.post``) is a plain
            # APIRoute, with no contexts: it is its own context.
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
        if method in MUTATING and path.startswith(PREFIXES)
    }


def _dependency_calls(dependant):
    for dep in dependant.dependencies:
        yield dep.call
        yield from _dependency_calls(dep)


def test_app_routes_alone_would_see_nothing():
    """Why the flattening: the unflattened list holds none of these routes."""
    plain = {getattr(r, "path", None) for r in app.routes}
    assert not any(p and p.startswith(PREFIXES) for p in plain)


def test_the_inventory_is_exact():
    found = set(_mutating_routes(app))
    assert found == set(INVENTORY), (
        f"unclassified: {sorted(found - set(INVENTORY))}; "
        f"gone: {sorted(set(INVENTORY) - found)}"
    )
    assert len(INVENTORY) == 37


def test_the_alert_receiver_is_under_safety():
    """A receiver under a prefix this walk does not read would pass the
    inventory unseen: its path is pinned here."""
    assert app.url_path_for("receive_alert", hook_id="h") == "/api/v1/safety/alerts/h"


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/feature-flags/{flag_id}/environments/{environment}",
        "/api/v1/environments/{environment}",
        "/api/v1/environments/{environment}/promote",
        "/api/v1/rollout-schedules/{schedule_id}",
        "/api/v1/safety/settings",
        "/api/v1/approval-requests/{request_id}/approve",
        "/api/v1/safety/alerts/{hook_id}",
    ],
)
def test_a_mutating_route_under_each_prefix_is_seen(path):
    """On an application with one such route, the walk finds it."""
    router = APIRouter()
    router.add_api_route(path, lambda: None, methods=["POST"])
    probe = FastAPI()
    probe.include_router(router)
    assert set(_mutating_routes(probe)) == {("POST", path)}


@pytest.mark.parametrize("key", sorted(INVENTORY), ids=lambda k: f"{k[0]} {k[1]}")
def test_each_route_is_guarded_as_classified(key):
    ctx = _mutating_routes(app)[key]
    guard = INVENTORY[key]
    source = inspect.getsource(ctx.endpoint)
    calls = set(_dependency_calls(ctx.dependant))
    if guard == FLAG_RULE:
        assert "can_act_on_feature_flag(" in source
    elif guard == UPDATE_GATE:
        assert deps.require_feature_flag_update in calls
        assert "can_act_on_feature_flag(" in source
    elif guard == ROLLOUT_RULE:
        assert "_require_update_on_flag(db, current_user" in source
    elif guard == CREATE_GATE:
        assert deps.can_create_feature_flag in calls
    elif guard == SUPERUSER:
        assert deps.get_current_superuser in calls
    elif guard == API_KEY:
        assert deps.get_api_key in calls
    elif guard == APPROVER:
        assert "can_approve_flag_change(" in inspect.getsource(
            flag_approvals._refuse_unless_approver
        )
        assert "_refuse_unless_approver(db, found, current_user)" in source
    elif guard == REQUESTER_OR_SUPERUSER:
        assert "can_cancel_flag_change(current_user, found.requested_by)" in source
    elif guard == ALERT_HOOK_TOKEN:
        assert alert_hooks.require_alert_hook in calls
        # No sign-in and no API key: the hook's token is the one credential.
        assert deps.get_current_user not in calls
        assert deps.get_api_key not in calls
    else:  # pragma: no cover - a typo in INVENTORY
        pytest.fail(f"unknown guard {guard!r}")


# --- every flag change is gated, or exempt with its reason (#2453) -------------


def _names(functions):
    return sorted(function.__name__ for function in functions)


def test_every_flag_change_is_gated_or_exempt():
    """Each route is in exactly one of the two maps, and the counts are
    literal: a route moved from one to the other fails here."""
    assert set(GATED) & set(EXEMPT) == set()
    assert set(GATED) | set(EXEMPT) == set(INVENTORY)
    assert (len(INVENTORY), len(GATED), len(EXEMPT)) == (37, 32, 5)
    assert all(reason.strip() for reason in EXEMPT.values())
    per_gate = {gate.__name__: list(GATED.values()).count(gate) for gate in FLAG_GATES}
    assert per_gate == {
        "can_create_feature_flag": 2,
        "require_feature_flag_update": 21,
        "require_feature_flag_delete": 1,
        "get_current_superuser": 7,
        "may_import": 1,
    }


def test_each_route_carries_its_gate_and_no_other():
    """Read from the app's dependency graph, as one dict: a gate dropped,
    swapped for another, or put on an exempt route shows as its route."""
    routes = _mutating_routes(app)
    found = {
        key: _names(FLAG_GATES & set(_dependency_calls(routes[key].dependant)))
        for key in INVENTORY
    }
    assert found == {
        key: [GATED[key].__name__] if key in GATED else [] for key in INVENTORY
    }


def _called(call):
    """The name a call calls: ``f`` of ``f(...)`` and of ``module.f(...)``."""
    if isinstance(call.func, ast.Name):
        return call.func.id
    return getattr(call.func, "attr", None)


def _calls(function, name):
    """The calls of *name* in *function*'s source."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(function)))
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and _called(node) == name
    ]


def _action(call, position):
    """The action a call passes, by keyword or at *position*."""
    for keyword in call.keywords:
        if keyword.arg == "action":
            return ast.unparse(keyword.value)
    return ast.unparse(call.args[position]) if len(call.args) > position else None


def _gate_action(gate):
    """The action *gate* asks ``check_permission`` on feature flags."""
    calls = _calls(gate, "check_permission")
    assert len(calls) == 1, f"{gate.__name__} asks check_permission {len(calls)}x"
    assert ast.unparse(calls[0].args[1]) == "ResourceType.FEATURE_FLAG", gate
    return _action(calls[0], 2)


def _route_actions(endpoint):
    """The actions a route's own check asks ``can_act_on_feature_flag``: in
    its handler, or in the ``_require_update_on_flag`` the handler calls."""
    handler = inspect.unwrap(endpoint)
    actions = {_action(c, 2) for c in _calls(handler, "can_act_on_feature_flag")}
    if _calls(handler, "_require_update_on_flag"):
        helper = handler.__globals__["_require_update_on_flag"]
        actions |= {_action(c, 2) for c in _calls(helper, "can_act_on_feature_flag")}
    return actions


def test_each_gate_asks_the_action_its_route_asks():
    """The action of each route's gate, read from the gate's source, is the
    one action the route's own check asks once the flag is loaded. A route
    whose check asks nothing, or asks another action, is named here: an
    UPDATE gate on a delete would refuse a delete-only grant the route
    admits."""
    routes = _mutating_routes(app)
    checked, wrong = 0, {}
    for key in sorted(INVENTORY):
        ctx = routes[key]
        gates = [g for g in ACTION_GATES if g in set(_dependency_calls(ctx.dependant))]
        if not gates:
            continue
        checked += 1
        want = {_gate_action(gate) for gate in gates}
        got = _route_actions(ctx.endpoint)
        if len(want) != 1 or got != want:
            wrong[key] = (sorted(want), sorted(got))
    assert wrong == {}
    assert checked == 22


@pytest.mark.parametrize(
    "key",
    sorted(key for key, gate in GATED.items() if gate in ACTIVE_USER_GATES),
    ids=lambda k: f"{k[0]} {k[1]}",
)
def test_each_flag_gate_is_async_and_takes_the_active_user(key):
    """An inactive account still answers 400 before the gate's 403, and the
    gate runs on the event loop."""
    gate = GATED[key]
    assert inspect.iscoroutinefunction(gate)
    found = [
        dep
        for dep in _sub_dependants(_mutating_routes(app)[key].dependant)
        if dep.call is gate
    ]
    assert found, f"{gate.__name__} is not a dependency of {key}"
    for dep in found:
        assert [sub.call for sub in dep.dependencies] == [deps.get_current_active_user]


def test_the_active_user_check_covers_30_routes():
    gated = [key for key, gate in GATED.items() if gate in ACTIVE_USER_GATES]
    assert len(gated) == 30


# --- no flag change outside the inventory --------------------------------------


def _outside_the_inventory(application):
    """The mutating routes of *application*, outside the inventory, whose
    module calls a flag check or which depend on a flag gate."""
    sources, found = {}, []
    for key, ctx in _all_mutating_routes(application).items():
        if key in INVENTORY:
            continue
        name = getattr(inspect.unwrap(ctx.endpoint), "__module__", None)
        if name not in sources:
            module = sys.modules.get(name) if name else None
            sources[name] = inspect.getsource(module) if module else None
        if (
            sources[name] is None
            or any(check in sources[name] for check in FLAG_CHECKS)
            or CHANGE_GATES & set(_dependency_calls(ctx.dependant))
        ):
            found.append(key)
    return sorted(found)


def test_no_flag_change_is_outside_the_inventory():
    assert _outside_the_inventory(app) == []


#: Route modules written under ``tmp_path`` by the next test: each mounts one
#: route outside every prefix above.
_PROBES = {
    "calls_the_flag_check": (
        "from backend.app.core.permissions import Action, can_act_on_feature_flag\n"
        "\n"
        "\n"
        "def change(project_id: str) -> bool:\n"
        "    return can_act_on_feature_flag(None, None, Action.UPDATE)\n"
    ),
    "depends_on_a_gate": (
        "from fastapi import Depends\n"
        "\n"
        "from backend.app.api import deps\n"
        "\n"
        "\n"
        "def change(project_id: str, _=Depends(deps.require_feature_flag_delete)):\n"
        "    return None\n"
    ),
    "the_negative_control": ("def change(project_id: str) -> None:\n    return None\n"),
}


@pytest.mark.parametrize("probe", sorted(_PROBES))
def test_the_closure_finds_a_flag_change_in_another_module(
    probe, tmp_path, monkeypatch
):
    """Not vacuous: a route in a module other than this one, which calls the
    flag check or depends on a gate, is found; one that does neither is not."""
    name = f"flag_closure_probe_{probe}"
    path = tmp_path / f"{name}.py"
    path.write_text(_PROBES[probe], encoding="utf-8")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    router = APIRouter()
    router.add_api_route(
        "/api/v1/projects/{project_id}", module.change, methods=["POST"]
    )
    application = FastAPI()
    application.include_router(router)

    found = _outside_the_inventory(application)

    assert module.change.__module__ == name
    if probe == "the_negative_control":
        assert found == []
    else:
        assert found == [("POST", "/api/v1/projects/{project_id}")]


# --- the role dependencies of the flag and experiment changes ----------------

#: Each change refused by a role dependency before its path and body are
#: checked, and that dependency.
ROLE_GATES = {
    ("PUT", "/api/v1/feature-flags/{flag_id}"): deps.require_feature_flag_update,
    (
        "PUT",
        "/api/v1/feature-flags/{flag_id}/environments/{environment}",
    ): deps.require_feature_flag_update,
    (
        "PUT",
        "/api/v1/feature-flags/{flag_id}/prerequisites",
    ): deps.require_feature_flag_update,
    ("POST", "/api/v1/experiments/"): deps.require_experiment_create,
    ("PUT", "/api/v1/experiments/{experiment_id}"): deps.require_experiment_update,
}

#: The experiment twin of UPDATE_GATE: the check each experiment change still
#: makes in its handler, after its role dependency.
EXPERIMENT_HANDLER_CHECKS = {
    ("POST", "/api/v1/experiments/"): (
        experiment_routes.create_experiment,
        "check_permission(current_user, ResourceType.EXPERIMENT, Action.CREATE)",
    ),
    ("PUT", "/api/v1/experiments/{experiment_id}"): (
        experiment_routes._apply_experiment_update,
        "deps.get_experiment_change_access(experiment, current_user)",
    ),
}

#: The request models of a flag create and of the five changes. A route that
#: takes one changes a flag or an experiment, so it carries one of the gates.
GATED_BODIES = {
    FeatureFlagCreate,
    FeatureFlagUpdate,
    FlagEnvironmentUpdate,
    FlagPrerequisitesUpdate,
    ExperimentCreate,
    ExperimentUpdate,
}
GATES = {
    deps.can_create_feature_flag,
    deps.require_feature_flag_update,
    deps.require_experiment_create,
    deps.require_experiment_update,
}
#: The segment models. The two routes that save one carry a role dependency;
#: the preview takes the create's model, saves nothing, and checks the role in
#: the handler.
SEGMENT_BODIES = {SegmentCreate, SegmentUpdate}
SEGMENT_SAVE_GATES = {
    ("POST", "/api/v1/segments"): segment_routes.require_segment_create,
    ("PUT", "/api/v1/segments/{segment_id}"): segment_routes.require_segment_update,
}
HANDLER_GATED = {("POST", "/api/v1/segments/{segment_id}/preview")}


def _all_mutating_routes(application):
    return {
        (method, path): ctx
        for method, path, ctx in _contexts(application)
        if method in MUTATING
    }


def _sub_dependants(dependant):
    for dep in dependant.dependencies:
        yield dep
        yield from _sub_dependants(dep)


def _body_models(dependant):
    for param in dependant.body_params:
        annotation = param.field_info.annotation
        if typing.get_origin(annotation) is typing.Annotated:
            annotation = typing.get_args(annotation)[0]
        yield annotation
    for dep in dependant.dependencies:
        yield from _body_models(dep)


def _routes_taking(models):
    return {
        key: ctx
        for key, ctx in _all_mutating_routes(app).items()
        if set(_body_models(ctx.dependant)) & models
    }


@pytest.mark.parametrize("key", sorted(ROLE_GATES), ids=lambda k: f"{k[0]} {k[1]}")
def test_each_role_dependency_is_async_and_takes_the_active_user(key):
    """The dependency reads the caller from ``get_current_active_user``, so an
    inactive account still answers 400 before the 403; and it is async, as the
    other role dependencies in ``deps.py`` are."""
    gate = ROLE_GATES[key]
    assert inspect.iscoroutinefunction(gate)
    found = [
        dep
        for dep in _sub_dependants(_all_mutating_routes(app)[key].dependant)
        if dep.call is gate
    ]
    assert found, f"{gate.__name__} is not a dependency of {key}"
    for dep in found:
        assert [sub.call for sub in dep.dependencies] == [deps.get_current_active_user]


@pytest.mark.parametrize(
    "key", sorted(EXPERIMENT_HANDLER_CHECKS), ids=lambda k: f"{k[0]} {k[1]}"
)
def test_each_experiment_change_is_role_gated_then_checked_in_the_handler(key):
    ctx = _all_mutating_routes(app)[key]
    function, check = EXPERIMENT_HANDLER_CHECKS[key]
    assert ROLE_GATES[key] in set(_dependency_calls(ctx.dependant))
    assert check in inspect.getsource(function)
    if function is not ctx.endpoint:
        assert f"{function.__name__}(" in inspect.getsource(ctx.endpoint)


def test_each_body_of_a_gated_change_is_gated():
    routes = _routes_taking(GATED_BODIES)
    assert set(routes) == {
        ("POST", "/api/v1/feature-flags/"),
        ("POST", "/api/v1/feature-flags"),
        *ROLE_GATES,
    }
    ungated = sorted(
        key
        for key, ctx in routes.items()
        if not GATES & set(_dependency_calls(ctx.dependant))
    )
    assert ungated == []


def test_a_segment_save_is_role_gated_and_the_preview_is_not():
    routes = _routes_taking(SEGMENT_BODIES)
    assert set(routes) == set(SEGMENT_SAVE_GATES) | HANDLER_GATED
    for key, gate in SEGMENT_SAVE_GATES.items():
        assert gate in set(_dependency_calls(routes[key].dependant)), key
    for key in HANDLER_GATED:
        calls = set(_dependency_calls(routes[key].dependant))
        assert not calls & set(SEGMENT_SAVE_GATES.values()), key
