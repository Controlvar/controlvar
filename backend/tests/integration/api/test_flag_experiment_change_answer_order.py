"""Changing a flag or an experiment refuses a role that may not first.

``PUT /api/v1/feature-flags/{flag_id}``,
``PUT /api/v1/feature-flags/{flag_id}/environments/{environment}``,
``PUT /api/v1/feature-flags/{flag_id}/prerequisites`` (#2014),
``POST /api/v1/experiments/`` and ``PUT /api/v1/experiments/{experiment_id}``
check the caller's permission in a route dependency, as
``POST /api/v1/feature-flags/`` does, so a role that may not make the change
answers 403 before the path, the body and the flag or experiment are checked,
with the sentence the route answered before. A role that may make the change
gets the answers it got before: 422 for the path or the body, then 404, then
the change.

Every caller here is a real user signing in with a real local token, a
superuser only where a test says so; the only dependency override is the
database session.
"""

from __future__ import annotations

import uuid
from typing import Any, Dict, List, Tuple

import pytest
from sqlalchemy import text

from backend.app.core.config import settings
from backend.app.core.permissions import FEATURE_FLAG_SCOPE, Action, Scope
from backend.app.models.audit_log import AuditLog
from backend.app.models.experiment import Experiment
from backend.app.models.feature_flag import FeatureFlag
from backend.app.models.user import User, UserRole
from backend.tests.integration.api.route_helpers import (
    api_client,
    auth,
    create_experiment,
    local_sign_in,
    make_user,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.regression]

TAG = "chorder"
FLAGS = "/api/v1/feature-flags"
EXPERIMENTS = "/api/v1/experiments"

#: The 403 each route answered before its dependency, and answers now.
FLAG_UPDATE_REFUSED = "Not enough permissions to update this feature flag"
REFUSED = {
    "flag": FLAG_UPDATE_REFUSED,
    "flag-environment": FLAG_UPDATE_REFUSED,
    "flag-prerequisites": FLAG_UPDATE_REFUSED,
    "experiment-create": "You don't have permission to create experiments",
    "experiment-update": "You don't have permission to update experiments",
}

#: The callers of the matrix: each built-in role, none a superuser, and a
#: superuser whose role may not make the change, by role and superuser flag.
ACTORS = {
    "viewer": (UserRole.VIEWER, False),
    "analyst": (UserRole.ANALYST, False),
    "developer": (UserRole.DEVELOPER, False),
    "admin": (UserRole.ADMIN, False),
    "superuser": (UserRole.VIEWER, True),
}
MAY_CHANGE = ("developer", "admin", "superuser")


def _errors(*pairs: Tuple[str, List[Any]]) -> List[List[Any]]:
    return [[kind, loc] for kind, loc in pairs]


#: What a role that may make the change gets, per route and case. A body
#: refused here is refused for a field the role check has nothing to do with.
ADMITTED = {
    ("flag", "unknown id"): (404, "Feature flag not found"),
    ("flag", "valid body"): (200, "ok"),
    ("flag", "invalid body"): (
        422,
        _errors(("less_than_equal", ["body", "rollout_percentage"])),
    ),
    ("flag", "id not a UUID"): (422, _errors(("uuid_parsing", ["path", "flag_id"]))),
    ("flag", "no body"): (422, _errors(("missing", ["body"]))),
    ("flag-environment", "unknown id"): (404, "Feature flag not found"),
    ("flag-environment", "valid body"): (200, "ok"),
    ("flag-environment", "invalid body"): (
        422,
        _errors(("less_than_equal", ["body", "rollout_percentage"])),
    ),
    ("flag-environment", "id not a UUID"): (
        422,
        _errors(("uuid_parsing", ["path", "flag_id"])),
    ),
    ("flag-environment", "unknown environment"): (
        422,
        _errors(("literal_error", ["path", "environment"])),
    ),
    ("flag-environment", "no body"): (422, _errors(("missing", ["body"]))),
    ("flag-prerequisites", "unknown id"): (404, "Feature flag not found"),
    ("flag-prerequisites", "valid body"): (200, "ok"),
    ("flag-prerequisites", "invalid body"): (
        422,
        _errors(("list_type", ["body", "prerequisites"])),
    ),
    ("flag-prerequisites", "id not a UUID"): (
        422,
        _errors(("uuid_parsing", ["path", "flag_id"])),
    ),
    ("flag-prerequisites", "no body"): (422, _errors(("missing", ["body"]))),
    ("experiment-create", "valid body"): (201, "ok"),
    ("experiment-create", "invalid body"): (
        422,
        _errors(("string_too_short", ["body", "name"])),
    ),
    ("experiment-create", "no body"): (422, _errors(("missing", ["body"]))),
    ("experiment-update", "unknown id"): (404, "Experiment not found"),
    ("experiment-update", "valid body"): (200, "ok"),
    ("experiment-update", "invalid body"): (
        422,
        _errors(("string_too_short", ["body", "name"])),
    ),
    ("experiment-update", "id not a UUID"): (
        422,
        _errors(("uuid_parsing", ["path", "experiment_id"])),
    ),
    ("experiment-update", "no body"): (422, _errors(("missing", ["body"]))),
}


def _expected() -> Dict[Tuple[str, str, str], Tuple[int, Any]]:
    return {
        (route, case, actor): (
            ADMITTED[(route, case)] if actor in MAY_CHANGE else (403, REFUSED[route])
        )
        for route, case in ADMITTED
        for actor in ACTORS
    }


# --- fixtures -----------------------------------------------------------------


@pytest.fixture(autouse=True)
def _sign_in(monkeypatch):
    local_sign_in(monkeypatch)
    monkeypatch.setattr(settings, "CACHE_ENABLED", False)


@pytest.fixture
def client(db_session):
    with api_client(db_session) as c:
        yield c


@pytest.fixture(autouse=True)
def _cleanup(db_session):
    """Leave nothing behind: other suites list flags and experiments."""
    yield
    s = db_session
    s.rollback()
    user_ids = [r.id for r in s.query(User.id).filter(User.username.like(f"{TAG}_%"))]
    s.query(Experiment).filter(Experiment.owner_id.in_(user_ids)).delete(
        synchronize_session=False
    )
    s.query(FeatureFlag).filter(FeatureFlag.key.like(f"{TAG}-%")).delete(
        synchronize_session=False
    )
    s.query(AuditLog).filter(AuditLog.user_id.in_(user_ids)).delete(
        synchronize_session=False
    )
    s.query(User).filter(User.id.in_(user_ids)).delete(synchronize_session=False)
    s.commit()


# --- helpers ------------------------------------------------------------------


def _flag(client, owner: User) -> str:
    """A flag created through the API, so *owner* is its owner."""
    response = client.post(
        f"{FLAGS}/",
        json={"key": f"{TAG}-{uuid.uuid4().hex[:10]}", "name": f"{TAG} flag"},
        headers=auth(owner),
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _experiment_body() -> Dict[str, Any]:
    suffix = uuid.uuid4().hex[:8]
    return {
        "name": f"{TAG} {suffix}",
        "key": f"{TAG}-{suffix}",
        "hypothesis": "the answers keep their order",
        "experiment_type": "a_b",
        "variants": [
            {"name": "control", "is_control": True, "traffic_allocation": 50},
            {"name": "treatment", "is_control": False, "traffic_allocation": 50},
        ],
        "metrics": [
            {
                "name": "Purchase",
                "event_name": f"purchase_{suffix}",
                "metric_type": "conversion",
                "is_primary": True,
            }
        ],
    }


def _summary(response) -> Tuple[int, Any]:
    """The status and what identifies the answer: ``ok`` for a change made,
    the sentence of a 403 or 404, the type and place of each 422 error."""
    if response.status_code < 300:
        return response.status_code, "ok"
    detail = response.json()["detail"]
    if isinstance(detail, list):
        return response.status_code, [[e["type"], e["loc"]] for e in detail]
    return response.status_code, detail


def _send(client, method: str, path: str, user: User, body: Any = None):
    headers = auth(user)
    if body is None:
        return client.request(method, path, headers=headers)
    return client.request(method, path, json=body, headers=headers)


def _requests(flag_id: str, experiment_id: str) -> Dict[Tuple[str, str], tuple]:
    """(method, path, body) per route and case; a body of None sends none."""
    unknown = str(uuid.uuid4())
    staging = f"{FLAGS}/{flag_id}/environments/staging"
    prerequisites = f"{FLAGS}/{flag_id}/prerequisites"
    return {
        ("flag", "unknown id"): ("PUT", f"{FLAGS}/{unknown}", {"description": "d"}),
        ("flag", "valid body"): ("PUT", f"{FLAGS}/{flag_id}", {"description": "d"}),
        ("flag", "invalid body"): (
            "PUT",
            f"{FLAGS}/{flag_id}",
            {"rollout_percentage": 101},
        ),
        ("flag", "id not a UUID"): ("PUT", f"{FLAGS}/abc", {"description": "d"}),
        ("flag", "no body"): ("PUT", f"{FLAGS}/{flag_id}", None),
        ("flag-environment", "unknown id"): (
            "PUT",
            f"{FLAGS}/{unknown}/environments/staging",
            {"rollout_percentage": 30},
        ),
        ("flag-environment", "valid body"): (
            "PUT",
            staging,
            {"rollout_percentage": 30},
        ),
        ("flag-environment", "invalid body"): (
            "PUT",
            staging,
            {"rollout_percentage": 101},
        ),
        ("flag-environment", "id not a UUID"): (
            "PUT",
            f"{FLAGS}/abc/environments/staging",
            {"rollout_percentage": 30},
        ),
        ("flag-environment", "unknown environment"): (
            "PUT",
            f"{FLAGS}/{flag_id}/environments/qa",
            {"rollout_percentage": 30},
        ),
        ("flag-environment", "no body"): ("PUT", staging, None),
        ("flag-prerequisites", "unknown id"): (
            "PUT",
            f"{FLAGS}/{unknown}/prerequisites",
            {"prerequisites": []},
        ),
        ("flag-prerequisites", "valid body"): (
            "PUT",
            prerequisites,
            {"prerequisites": []},
        ),
        ("flag-prerequisites", "invalid body"): (
            "PUT",
            prerequisites,
            {"prerequisites": "none"},
        ),
        ("flag-prerequisites", "id not a UUID"): (
            "PUT",
            f"{FLAGS}/abc/prerequisites",
            {"prerequisites": []},
        ),
        ("flag-prerequisites", "no body"): ("PUT", prerequisites, None),
        ("experiment-create", "valid body"): ("POST", f"{EXPERIMENTS}/", "new"),
        ("experiment-create", "invalid body"): (
            "POST",
            f"{EXPERIMENTS}/",
            {**_experiment_body(), "name": ""},
        ),
        ("experiment-create", "no body"): ("POST", f"{EXPERIMENTS}/", None),
        ("experiment-update", "unknown id"): (
            "PUT",
            f"{EXPERIMENTS}/{unknown}",
            {"description": "d"},
        ),
        ("experiment-update", "valid body"): (
            "PUT",
            f"{EXPERIMENTS}/{experiment_id}",
            {"description": "d"},
        ),
        ("experiment-update", "invalid body"): (
            "PUT",
            f"{EXPERIMENTS}/{experiment_id}",
            {"name": ""},
        ),
        ("experiment-update", "id not a UUID"): (
            "PUT",
            f"{EXPERIMENTS}/abc",
            {"description": "d"},
        ),
        ("experiment-update", "no body"): (
            "PUT",
            f"{EXPERIMENTS}/{experiment_id}",
            None,
        ),
    }


# --- the order of the answers -------------------------------------------------


def test_a_role_that_may_not_make_the_change_gets_403_before_404_and_422(
    client, db_session
):
    """Every role on every case of the five routes, compared as one dict.

    The roles that may make the change are the control: their 404s and 422s
    show that each case is one the route answers before the change, so a 403
    in the same case is the role check answering first. A superuser gets the
    same answers as they do, whatever its role."""
    owner = make_user(db_session, UserRole.DEVELOPER, tag=TAG)
    flag_id = _flag(client, owner)
    experiment_id = create_experiment(
        client, owner, name=f"{TAG} draft", key=f"{TAG}-{uuid.uuid4().hex[:8]}"
    )["id"]
    requests = _requests(flag_id, experiment_id)
    users = {
        actor: make_user(db_session, role, superuser=superuser, tag=TAG)
        for actor, (role, superuser) in ACTORS.items()
    }

    answers = {}
    for (route, case), (method, path, body) in requests.items():
        for actor, user in users.items():
            sent = _experiment_body() if body == "new" else body
            response = _send(client, method, path, user, sent)
            answers[(route, case, actor)] = _summary(response)

    assert set(requests) == set(ADMITTED)
    assert answers == _expected()


def test_a_body_that_is_not_json_answers_422_first_and_then_authentication_401(
    client, db_session
):
    """Before the role: a body that is not JSON answers 422 to every caller,
    signed in or not, and otherwise a caller who is not signed in gets 401."""
    owner = make_user(db_session, UserRole.DEVELOPER, tag=TAG)
    refused_role = make_user(db_session, UserRole.ANALYST, tag=TAG)
    flag_id = _flag(client, owner)
    experiment_id = create_experiment(
        client, owner, name=f"{TAG} draft", key=f"{TAG}-{uuid.uuid4().hex[:8]}"
    )["id"]
    routes = {
        "flag": ("PUT", f"{FLAGS}/{flag_id}"),
        "flag-environment": ("PUT", f"{FLAGS}/{flag_id}/environments/staging"),
        "flag-prerequisites": ("PUT", f"{FLAGS}/{flag_id}/prerequisites"),
        "experiment-create": ("POST", f"{EXPERIMENTS}/"),
        "experiment-update": ("PUT", f"{EXPERIMENTS}/{experiment_id}"),
    }
    json_header = {"Content-Type": "application/json"}
    callers = {
        "not signed in": json_header,
        "signed in": {**json_header, **auth(refused_role)},
    }

    answers = {}
    for route, (method, path) in routes.items():
        for caller, headers in callers.items():
            for case, content in (("not JSON", b"{"), ("an object", b"{}")):
                response = client.request(
                    method, path, content=content, headers=headers
                )
                answers[(route, caller, case)] = response.status_code

    assert answers == {
        (route, caller, case): (
            422 if case == "not JSON" else 401 if caller == "not signed in" else 403
        )
        for route in routes
        for caller in callers
        for case in ("not JSON", "an object")
    }


def test_the_flag_routes_still_apply_the_flag_scope_once_the_flag_is_loaded(
    client, db_session, monkeypatch
):
    """The role check comes first, and the routes still ask
    ``can_act_on_feature_flag`` about the flag itself: with UPDATE scoped to
    a DEVELOPER's own flags, another DEVELOPER is refused and the owner is
    not."""
    owner = make_user(db_session, UserRole.DEVELOPER, tag=TAG)
    other = make_user(db_session, UserRole.DEVELOPER, tag=TAG)
    flag_id = _flag(client, owner)
    paths = {
        "flag": (f"{FLAGS}/{flag_id}", {"description": "d"}),
        "flag-environment": (
            f"{FLAGS}/{flag_id}/environments/staging",
            {"rollout_percentage": 30},
        ),
        "flag-prerequisites": (
            f"{FLAGS}/{flag_id}/prerequisites",
            {"prerequisites": []},
        ),
    }
    changed = dict.fromkeys(paths, (200, "ok"))

    def answers(user: User) -> Dict[str, Tuple[int, Any]]:
        return {
            route: _summary(_send(client, "PUT", path, user, body))
            for route, (path, body) in paths.items()
        }

    # The control: with the shipped table, any DEVELOPER may change any flag.
    assert answers(other) == changed

    monkeypatch.setitem(
        FEATURE_FLAG_SCOPE[UserRole.DEVELOPER], Action.UPDATE, Scope.OWN
    )

    assert answers(other) == dict.fromkeys(paths, (403, FLAG_UPDATE_REFUSED))
    assert answers(owner) == changed


def test_an_experiment_update_by_a_user_without_a_role_gets_the_read_refusal_first(
    client, db_session
):
    """A user whose role is empty holds neither READ nor UPDATE on
    experiments: the update answers the READ sentence, as it always did, for
    a valid body and an invalid one alike."""
    owner = make_user(db_session, UserRole.DEVELOPER, tag=TAG)
    experiment_id = create_experiment(
        client, owner, name=f"{TAG} draft", key=f"{TAG}-{uuid.uuid4().hex[:8]}"
    )["id"]
    user = make_user(db_session, UserRole.VIEWER, tag=TAG)
    db_session.execute(
        text("UPDATE users SET role = NULL WHERE id = :id"), {"id": user.id}
    )
    db_session.commit()
    db_session.refresh(user)
    assert user.role is None

    sent = {
        "valid body": {"description": "d"},
        "invalid body": {"name": ""},
    }
    answers = {
        case: _summary(
            _send(client, "PUT", f"{EXPERIMENTS}/{experiment_id}", user, body)
        )
        for case, body in sent.items()
    }

    assert answers == {
        "valid body": (403, "You don't have permission to view experiments"),
        "invalid body": (403, "You don't have permission to view experiments"),
    }
