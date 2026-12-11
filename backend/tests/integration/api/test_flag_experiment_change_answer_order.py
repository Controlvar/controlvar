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

Every other flag change does the same (#2453), but for the five
``backend/tests/smoke/test_flag_change_routes_guarded.py`` exempts with their
reasons: the delete, behind a DELETE gate with its own sentence, and the six
status routes, bulk-toggle, promote and the ten rollout-schedule routes,
behind the UPDATE gate with the flag update's sentence. Bulk-toggle refuses
the whole request, where it answered 200 with every flag ``success: false``.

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
from backend.app.main import app
from backend.app.models.audit_log import AuditLog
from backend.app.models.experiment import Experiment
from backend.app.models.feature_flag import FeatureFlag, FeatureFlagStatus
from backend.app.models.rollout_schedule import (
    RolloutSchedule,
    RolloutScheduleStatus,
    RolloutStage,
    RolloutStageStatus,
    TriggerType,
)
from backend.app.models.user import User, UserRole
from backend.tests.integration.api.route_helpers import (
    api_client,
    auth,
    create_experiment,
    local_sign_in,
    make_user,
)
from backend.tests.smoke.test_flag_change_routes_guarded import (
    ACTION_GATES,
    _all_mutating_routes,
    _dependency_calls,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.regression]

TAG = "chorder"
FLAGS = "/api/v1/feature-flags"
EXPERIMENTS = "/api/v1/experiments"
SCHEDULES = "/api/v1/rollout-schedules"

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
    flag_ids = [
        r.id for r in s.query(FeatureFlag.id).filter(FeatureFlag.key.like(f"{TAG}-%"))
    ]
    schedule_ids = [
        r.id
        for r in s.query(RolloutSchedule.id).filter(
            RolloutSchedule.feature_flag_id.in_(flag_ids)
        )
    ]
    s.query(RolloutStage).filter(
        RolloutStage.rollout_schedule_id.in_(schedule_ids)
    ).delete(synchronize_session=False)
    s.query(RolloutSchedule).filter(RolloutSchedule.id.in_(schedule_ids)).delete(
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


# --- every other flag change (#2453) -------------------------------------------

DELETE_REFUSED = "Deleting a feature flag needs the Admin or Developer role"

#: (method, path) of every flag change behind a flag gate, by the name the two
#: matrices give it: the three PUTs above, and the nineteen below.
TEMPLATES = {
    "flag": ("PUT", f"{FLAGS}/{{flag_id}}"),
    "flag-environment": ("PUT", f"{FLAGS}/{{flag_id}}/environments/{{environment}}"),
    "flag-prerequisites": ("PUT", f"{FLAGS}/{{flag_id}}/prerequisites"),
    "flag-delete": ("DELETE", f"{FLAGS}/{{flag_id}}"),
    "flag-activate": ("POST", f"{FLAGS}/{{flag_id}}/activate"),
    "flag-deactivate": ("POST", f"{FLAGS}/{{flag_id}}/deactivate"),
    "flag-unarchive": ("POST", f"{FLAGS}/{{flag_id}}/unarchive"),
    "flag-toggle": ("POST", f"{FLAGS}/{{flag_id}}/toggle"),
    "flag-enable": ("POST", f"{FLAGS}/{{flag_id}}/enable"),
    "flag-disable": ("POST", f"{FLAGS}/{{flag_id}}/disable"),
    "flag-bulk-toggle": ("POST", f"{FLAGS}/bulk-toggle"),
    "flag-promote": ("POST", f"{FLAGS}/{{flag_id}}/environments/{{target}}/promote"),
    "schedule-create": ("POST", f"{SCHEDULES}/"),
    "schedule-update": ("PUT", f"{SCHEDULES}/{{schedule_id}}"),
    "schedule-delete": ("DELETE", f"{SCHEDULES}/{{schedule_id}}"),
    "schedule-activate": ("POST", f"{SCHEDULES}/{{schedule_id}}/activate"),
    "schedule-pause": ("POST", f"{SCHEDULES}/{{schedule_id}}/pause"),
    "schedule-cancel": ("POST", f"{SCHEDULES}/{{schedule_id}}/cancel"),
    "stage-add": ("POST", f"{SCHEDULES}/{{schedule_id}}/stages"),
    "stage-update": ("PUT", f"{SCHEDULES}/stages/{{stage_id}}"),
    "stage-delete": ("DELETE", f"{SCHEDULES}/stages/{{stage_id}}"),
    "stage-advance": ("POST", f"{SCHEDULES}/stages/{{stage_id}}/advance"),
}
CHANGES = [route for route in TEMPLATES if route not in REFUSED]
#: The six routes that take the flag routes' ``skip_cache`` query parameter.
SKIP_CACHE = (
    "flag-delete",
    "flag-activate",
    "flag-deactivate",
    "flag-toggle",
    "flag-enable",
    "flag-disable",
)
#: The status a rollout route's schedule is in for the change to be made.
SCHEDULE_STATUS = {
    "schedule-update": RolloutScheduleStatus.DRAFT,
    "schedule-delete": RolloutScheduleStatus.DRAFT,
    "schedule-activate": RolloutScheduleStatus.DRAFT,
    "schedule-pause": RolloutScheduleStatus.ACTIVE,
    "schedule-cancel": RolloutScheduleStatus.DRAFT,
    "stage-add": RolloutScheduleStatus.DRAFT,
    "stage-update": RolloutScheduleStatus.DRAFT,
    "stage-delete": RolloutScheduleStatus.DRAFT,
    "stage-advance": RolloutScheduleStatus.ACTIVE,
}
STAGE = {
    "name": "s2",
    "stage_order": 2,
    "target_percentage": 100,
    "trigger_type": "manual",
}
VALID_BODY = {
    "flag-toggle": {"reason": "answer order"},
    "flag-enable": {"reason": "answer order"},
    "flag-disable": {"reason": "answer order"},
    "schedule-update": {"name": "renamed"},
    "stage-add": STAGE,
    "stage-update": {"name": "renamed"},
}
#: A body refused for a field the role check has nothing to do with.
INVALID_BODY = {
    "flag-toggle": ({"reason": ["x"]}, ("string_type", ["body", "reason"])),
    "flag-enable": ({"reason": ["x"]}, ("string_type", ["body", "reason"])),
    "flag-disable": ({"reason": ["x"]}, ("string_type", ["body", "reason"])),
    "schedule-update": ({"name": ""}, ("string_too_short", ["body", "name"])),
    "stage-add": ({**STAGE, "name": ""}, ("string_too_short", ["body", "name"])),
    "stage-update": ({"name": ""}, ("string_too_short", ["body", "name"])),
}


def _refused(route: str) -> Tuple[int, str]:
    return 403, DELETE_REFUSED if route == "flag-delete" else FLAG_UPDATE_REFUSED


def _schedule_body(flag_id: str, **fields: Any) -> Dict[str, Any]:
    return {
        "name": f"{TAG} schedule",
        "feature_flag_id": flag_id,
        "max_percentage": 100,
        "stages": [{**STAGE, "stage_order": 1}],
        **fields,
    }


def _change_admitted(unknown: str) -> Dict[Tuple[str, str], Tuple[int, Any]]:
    """What a role that may make the change gets, per route and case."""
    flag_404 = (404, "Feature flag not found")
    no_body = (422, _errors(("missing", ["body"])))
    admitted: Dict[Tuple[str, str], Tuple[int, Any]] = {}
    for route in CHANGES:
        method, path = TEMPLATES[route]
        if route.startswith("flag-") and "{flag_id}" in path:
            admitted[(route, "unknown id")] = flag_404
            admitted[(route, "id not a UUID")] = (
                422,
                _errors(("uuid_parsing", ["path", "flag_id"])),
            )
        elif route.startswith("schedule-") and route != "schedule-create":
            admitted[(route, "unknown id")] = (
                404,
                f"Rollout schedule not found with ID: {unknown}",
            )
            admitted[(route, "id not a UUID")] = (
                422,
                _errors(("uuid_parsing", ["path", "schedule_id"])),
            )
        elif route == "stage-add":
            admitted[(route, "unknown id")] = (
                404,
                f"Rollout schedule not found with ID: {unknown}",
            )
            admitted[(route, "id not a UUID")] = (
                422,
                _errors(("uuid_parsing", ["path", "schedule_id"])),
            )
        elif route.startswith("stage-"):
            admitted[(route, "unknown id")] = (
                404,
                f"Rollout stage not found with ID: {unknown}",
            )
            admitted[(route, "id not a UUID")] = (
                422,
                _errors(("uuid_parsing", ["path", "stage_id"])),
            )
        if route in SKIP_CACHE:
            admitted[(route, "query not a boolean")] = (
                422,
                _errors(("bool_parsing", ["query", "skip_cache"])),
            )
        if route in INVALID_BODY:
            admitted[(route, "invalid body")] = (422, _errors(INVALID_BODY[route][1]))
            admitted[(route, "no body")] = no_body
        created = route in ("schedule-create", "stage-add")
        deleted = method == "DELETE"
        admitted[(route, "valid request")] = (
            201 if created else 204 if deleted else 200,
            "ok",
        )
    admitted.update(
        {
            ("flag-bulk-toggle", "unknown id"): (200, "ok"),
            ("flag-bulk-toggle", "no flag"): (
                422,
                _errors(("too_short", ["body", "flag_ids"])),
            ),
            ("flag-bulk-toggle", "invalid body"): (
                422,
                _errors(("enum", ["body", "action"])),
            ),
            ("flag-bulk-toggle", "no body"): no_body,
            ("flag-promote", "unknown environment"): (
                422,
                _errors(("literal_error", ["path", "target"])),
            ),
            ("flag-promote", "invalid body"): (
                422,
                _errors(("literal_error", ["body", "from"])),
            ),
            ("flag-promote", "same environment"): (
                422,
                _errors(("same_environment", ["body", "from"])),
            ),
            ("flag-promote", "no body"): no_body,
            ("schedule-create", "unknown id"): (
                404,
                f"Feature flag not found with ID: {unknown}",
            ),
            ("schedule-create", "invalid body"): (
                422,
                _errors(("string_too_short", ["body", "name"])),
            ),
            ("schedule-create", "no body"): no_body,
        }
    )
    return admitted


def _change_requests(
    ids: Dict[str, str], own: Dict[str, str], unknown: str
) -> Dict[Tuple[str, str], tuple]:
    """(method, path, body) per route and case for one caller: *ids* for the
    cases answered before any change, the caller's *own* ids for the change.
    A body of None sends none."""
    requests = {}
    for route in CHANGES:
        method, template = TEMPLATES[route]
        key = template[template.find("{") + 1 : template.find("}")]
        key = key if "{" in template else None

        def path(value: str, template: str = template, key: Any = key) -> str:
            filled = {key: value} if key else {}
            if "{target}" in template:
                filled["target"] = "development"
            return template.format(**filled)

        valid = VALID_BODY.get(route)
        if "{" in template:
            requests[(route, "unknown id")] = (method, path(unknown), valid)
            requests[(route, "id not a UUID")] = (method, path("abc"), valid)
        if route in SKIP_CACHE:
            requests[(route, "query not a boolean")] = (
                method,
                f"{path(ids[route])}?skip_cache=maybe",
                valid,
            )
        if route in INVALID_BODY:
            requests[(route, "invalid body")] = (
                method,
                path(ids[route]),
                INVALID_BODY[route][0],
            )
            requests[(route, "no body")] = (method, path(ids[route]), None)
        requests[(route, "valid request")] = (method, path(own[route]), valid)

    promote = f"{FLAGS}/{ids['flag-promote']}/environments"
    bulk = TEMPLATES["flag-bulk-toggle"][1]
    create = TEMPLATES["schedule-create"][1]
    requests.update(
        {
            ("flag-promote", "unknown id"): (
                "POST",
                f"{FLAGS}/{unknown}/environments/development/promote",
                {"from": "staging"},
            ),
            ("flag-promote", "id not a UUID"): (
                "POST",
                f"{FLAGS}/abc/environments/development/promote",
                {"from": "staging"},
            ),
            ("flag-promote", "unknown environment"): (
                "POST",
                f"{promote}/qa/promote",
                {"from": "staging"},
            ),
            ("flag-promote", "invalid body"): (
                "POST",
                f"{promote}/development/promote",
                {"from": "qa"},
            ),
            ("flag-promote", "same environment"): (
                "POST",
                f"{promote}/staging/promote",
                {"from": "staging"},
            ),
            ("flag-promote", "no body"): (
                "POST",
                f"{promote}/development/promote",
                None,
            ),
            ("flag-promote", "valid request"): (
                "POST",
                f"{FLAGS}/{own['flag-promote']}/environments/development/promote",
                {"from": "staging"},
            ),
            ("flag-bulk-toggle", "unknown id"): (
                "POST",
                bulk,
                {"flag_ids": [unknown], "action": "disable"},
            ),
            ("flag-bulk-toggle", "no flag"): (
                "POST",
                bulk,
                {"flag_ids": [], "action": "disable"},
            ),
            ("flag-bulk-toggle", "invalid body"): (
                "POST",
                bulk,
                {"flag_ids": [ids["flag-bulk-toggle"]], "action": "explode"},
            ),
            ("flag-bulk-toggle", "no body"): ("POST", bulk, None),
            ("flag-bulk-toggle", "valid request"): (
                "POST",
                bulk,
                {"flag_ids": [own["flag-bulk-toggle"]], "action": "disable"},
            ),
            ("schedule-create", "unknown id"): (
                "POST",
                create,
                _schedule_body(unknown),
            ),
            ("schedule-create", "invalid body"): (
                "POST",
                create,
                _schedule_body(ids["schedule-create"], name=""),
            ),
            ("schedule-create", "no body"): ("POST", create, None),
            ("schedule-create", "valid request"): (
                "POST",
                create,
                _schedule_body(own["schedule-create"]),
            ),
        }
    )
    return requests


def _new_flag(db_session, owner: User) -> FeatureFlag:
    flag = FeatureFlag(
        key=f"{TAG}-{uuid.uuid4().hex[:10]}",
        name=f"{TAG} flag",
        status=FeatureFlagStatus.INACTIVE,
        owner_id=owner.id,
        rollout_percentage=0,
    )
    db_session.add(flag)
    db_session.commit()
    db_session.refresh(flag)
    return flag


def _new_schedule(db_session, owner: User, status) -> Tuple[str, str]:
    """A schedule of a new flag of *owner*'s, with one pending manual stage:
    the ids of the schedule and of the stage."""
    flag = _new_flag(db_session, owner)
    schedule = RolloutSchedule(
        name=f"{TAG} schedule",
        feature_flag_id=flag.id,
        status=status,
        max_percentage=100,
        min_stage_duration=0,
    )
    db_session.add(schedule)
    db_session.commit()
    stage = RolloutStage(
        rollout_schedule_id=schedule.id,
        name="s1",
        stage_order=1,
        target_percentage=50,
        trigger_type=TriggerType.MANUAL,
        status=RolloutStageStatus.PENDING,
    )
    db_session.add(stage)
    db_session.commit()
    return str(schedule.id), str(stage.id)


def _ids(db_session, owner: User) -> Dict[str, str]:
    """For each route, the id its path or body names: a new flag of
    *owner*'s, or a schedule or a stage of one."""
    ids = {}
    for route in CHANGES:
        if route in SCHEDULE_STATUS:
            schedule_id, stage_id = _new_schedule(
                db_session, owner, SCHEDULE_STATUS[route]
            )
            in_path = TEMPLATES[route][1]
            ids[route] = stage_id if "{stage_id}" in in_path else schedule_id
        else:
            ids[route] = str(_new_flag(db_session, owner).id)
    return ids


def _gated_paths():
    """(method, path) of every mutating route the application puts behind
    the UPDATE or the DELETE gate, read from its dependency graph."""
    return {
        key
        for key, ctx in _all_mutating_routes(app).items()
        if set(ACTION_GATES) & set(_dependency_calls(ctx.dependant))
    }


def test_every_flag_change_refuses_a_role_that_may_not_first(client, db_session):
    """The nineteen other flag changes, every role on every case, compared as
    one dict. Each caller makes its change on ids of its own, so an admitted
    caller's change is the same whichever caller went first."""
    owner = make_user(db_session, UserRole.DEVELOPER, tag=TAG)
    unknown = str(uuid.uuid4())
    ids = _ids(db_session, owner)
    users = {
        actor: make_user(db_session, role, superuser=superuser, tag=TAG)
        for actor, (role, superuser) in ACTORS.items()
    }

    answers = {}
    cases = set()
    for actor, user in users.items():
        requests = _change_requests(ids, _ids(db_session, owner), unknown)
        cases |= set(requests)
        for (route, case), (method, path, body) in requests.items():
            response = _send(client, method, path, user, body)
            answers[(route, case, actor)] = _summary(response)

    admitted = _change_admitted(unknown)
    assert answers == {
        (route, case, actor): (
            admitted[(route, case)] if actor in MAY_CHANGE else _refused(route)
        )
        for route, case in admitted
        for actor in ACTORS
    }
    assert cases == set(admitted)
    # Every route behind a flag gate is run by one of the two matrices.
    assert set(TEMPLATES.values()) == _gated_paths()
    assert len(CHANGES) == 19


def test_a_body_that_is_not_json_answers_422_first_and_then_authentication_401(
    client, db_session
):
    """Before the role: a body that is not JSON, or JSON holding a number that
    is not finite, answers 422 to every caller, signed in or not; otherwise a
    caller who is not signed in gets 401, and an inactive account 400. Every
    route here takes a body; one that takes none reads none."""
    owner = make_user(db_session, UserRole.DEVELOPER, tag=TAG)
    refused_role = make_user(db_session, UserRole.ANALYST, tag=TAG)
    inactive = make_user(db_session, UserRole.ANALYST, tag=TAG)
    inactive.is_active = False
    db_session.commit()
    flag_id = _flag(client, owner)
    experiment_id = create_experiment(
        client, owner, name=f"{TAG} draft", key=f"{TAG}-{uuid.uuid4().hex[:8]}"
    )["id"]
    ids = _ids(db_session, owner)
    routes = {
        "flag": ("PUT", f"{FLAGS}/{flag_id}"),
        "flag-environment": ("PUT", f"{FLAGS}/{flag_id}/environments/staging"),
        "flag-prerequisites": ("PUT", f"{FLAGS}/{flag_id}/prerequisites"),
        "experiment-create": ("POST", f"{EXPERIMENTS}/"),
        "experiment-update": ("PUT", f"{EXPERIMENTS}/{experiment_id}"),
        "flag-toggle": ("POST", f"{FLAGS}/{flag_id}/toggle"),
        "flag-enable": ("POST", f"{FLAGS}/{flag_id}/enable"),
        "flag-disable": ("POST", f"{FLAGS}/{flag_id}/disable"),
        "flag-bulk-toggle": ("POST", f"{FLAGS}/bulk-toggle"),
        "flag-promote": (
            "POST",
            f"{FLAGS}/{flag_id}/environments/development/promote",
        ),
        "schedule-create": ("POST", f"{SCHEDULES}/"),
        "schedule-update": ("PUT", f"{SCHEDULES}/{ids['schedule-update']}"),
        "stage-add": ("POST", f"{SCHEDULES}/{ids['stage-add']}/stages"),
        "stage-update": ("PUT", f"{SCHEDULES}/stages/{ids['stage-update']}"),
    }
    json_header = {"Content-Type": "application/json"}
    callers = {
        "not signed in": json_header,
        "inactive": {**json_header, **auth(inactive)},
        "signed in": {**json_header, **auth(refused_role)},
    }
    contents = {
        "not JSON": b"{",
        "not finite": b'{"reason": NaN}',
        "an object": b"{}",
    }

    answers = {}
    for route, (method, path) in routes.items():
        for caller, headers in callers.items():
            for case, content in contents.items():
                response = client.request(
                    method, path, content=content, headers=headers
                )
                answers[(route, caller, case)] = response.status_code

    after_the_body = {"not signed in": 401, "inactive": 400, "signed in": 403}
    assert answers == {
        (route, caller, case): (422 if case != "an object" else after_the_body[caller])
        for route in routes
        for caller in callers
        for case in contents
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


#: What each of the nineteen answers a DEVELOPER whose UPDATE and DELETE are
#: scoped to their own flags, on another's flag: the route's own check, with
#: its own sentence. Bulk-toggle reports the flag refused, inside a 200.
OWN_CHECK_REFUSED = {
    "flag-delete": (403, "Deleting a feature flag needs the Admin role"),
    **{
        f"flag-{verb}": (403, f"Not enough permissions to {verb} this feature flag")
        for verb in (
            "activate",
            "deactivate",
            "unarchive",
            "toggle",
            "enable",
            "disable",
        )
    },
    "flag-bulk-toggle": (
        200,
        [[False, "Not enough permissions to change this feature flag"]],
    ),
    "flag-promote": (403, FLAG_UPDATE_REFUSED),
    **{
        route: (403, "Not enough permissions to change this feature flag's rollout")
        for route in CHANGES
        if route.startswith(("schedule-", "stage-"))
    },
}


def _scope_summary(response) -> Tuple[int, Any]:
    """``_summary``, with each flag's ``success`` and ``error`` of a bulk
    toggle."""
    body = response.json() if response.content else None
    if response.status_code == 200 and isinstance(body, dict) and "results" in body:
        return 200, [[r["success"], r.get("error")] for r in body["results"]]
    return _summary(response)


def test_the_other_flag_changes_still_apply_the_flag_scope_once_loaded(
    client, db_session, monkeypatch
):
    """The gate admits by role, and each route still asks
    ``can_act_on_feature_flag`` about the flag it loaded: with UPDATE and
    DELETE scoped to a DEVELOPER's own flags, another DEVELOPER is refused by
    the route's own check, and the owner is not."""
    owner = make_user(db_session, UserRole.DEVELOPER, tag=TAG)
    other = make_user(db_session, UserRole.DEVELOPER, tag=TAG)
    unknown = str(uuid.uuid4())
    admitted = _change_admitted(unknown)
    changed = {route: admitted[(route, "valid request")] for route in CHANGES}

    def answers(user: User) -> Dict[str, Tuple[int, Any]]:
        own = _ids(db_session, owner)
        requests = _change_requests(own, own, unknown)
        found = {}
        for route in CHANGES:
            method, path, body = requests[(route, "valid request")]
            found[route] = _summary(_send(client, method, path, user, body))
        return found

    # The control: with the shipped table, any DEVELOPER may change any flag.
    assert answers(other) == changed

    for action in (Action.UPDATE, Action.DELETE):
        monkeypatch.setitem(FEATURE_FLAG_SCOPE[UserRole.DEVELOPER], action, Scope.OWN)

    own = _ids(db_session, owner)
    requests = _change_requests(own, own, unknown)
    refused = {}
    for route in CHANGES:
        method, path, body = requests[(route, "valid request")]
        refused[route] = _scope_summary(_send(client, method, path, other, body))
    assert refused == OWN_CHECK_REFUSED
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
