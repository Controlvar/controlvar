"""While an environment requires approval, what is refused is refused (#2013).

The real routes on Postgres, signed in with local tokens, the policy written
through the model (the policy's own PUT is test_flag_environment_policy.py's),
read back in a session of the test's own:

* every flag change route behaves as ``APPROVAL_CLASS``
  (``backend/tests/smoke/test_flag_approval_classes.py``) says, parametrized
  over that table: a refused change answers 403 with its sentence (a flag
  document import, 409 with its row refused, ``approval_required``), and the
  flag's rows, 50 users' answers and the ruleset's ETag are byte-identical (a
  poll that sends the ETag back answers 304); a route that applies answers
  what it answers with nothing protected;
* whoever asks, a superuser included;
* per environment: with only staging protected, production's changes apply;
* the five status routes refuse a change that would change nothing, and the
  flag update decides on a row it has locked;
* the safety monitor and a schedule's automatic stage never wait;
* the policy is read on every request, and a policy that cannot be read
  refuses everything that reads it.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event as sa_event
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from backend.app.api import deps
from backend.app.api import flag_approval_gate as gate
from backend.app.api.v1.endpoints import feature_flags as flag_routes
from backend.app.api.v1.endpoints.auth import create_local_access_token
from backend.app.core.alert_hook_tokens import generate_token, hash_token
from backend.app.core.config import settings
from backend.app.main import app
from backend.app.models.alert_hook import AlertHook
from backend.app.models.api_key import APIKey
from backend.app.models.audit_log import AuditLog
from backend.app.models.feature_flag import FeatureFlag, FeatureFlagStatus
from backend.app.models.flag_approval import (
    FlagApprovalRequest,
    FlagEnvironmentPolicy,
)
from backend.app.models.metrics.metric import ErrorLog, MetricType, RawMetric
from backend.app.models.rollout_schedule import (
    RolloutSchedule,
    RolloutScheduleStatus,
    RolloutStage,
    RolloutStageStatus,
    TriggerType,
)
from backend.app.models.safety import (
    FeatureFlagSafetyConfig,
    SafetyRollbackRecord,
    SafetySettings,
)
from backend.app.models.user import User, UserRole
from backend.app.services.flag_document_import import import_refusal_text
from backend.tests.integration.key_environments import configure, environment_key
from backend.tests.smoke.test_flag_approval_classes import (
    ALLOWED,
    API_KEY,
    APPROVAL_CLASS,
    APPROVE,
    BULK,
    FLAG_LEVEL_403,
    GATED_202,
    IMPORT_409,
    NOT_SERVING,
    POLICY,
    REFUSED_403,
    ROLLOUT_403,
    ROLLOUT_403_IF_ACTIVE,
    ROLLOUT_ALLOWED,
    SYSTEM,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

# --- what the approval tests share (the requests file and the modules'
# grant test import these) ----------------------------------------------
#
# The policy is one global table, so every test that protects an environment
# leaves it empty again (``remove_what_the_test_created``). Rows are written
# through the models; the policy's own PUT is test_flag_environment_policy.py's.

SCHEMA = "test_experimentation"
V1 = "/api/v1"
FLAGS = f"{V1}/feature-flags"
SCHEDULES = f"{V1}/rollout-schedules"
SAFETY = f"{V1}/safety"
APPROVAL_REQUESTS = f"{V1}/approval-requests"

#: The users whose answers a held or refused change must leave alone.
USERS = [f"user-{i}" for i in range(50)]


def rules(country: str = "US") -> Dict[str, Any]:
    return {
        "logical_operator": "AND",
        "groups": [
            {
                "logical_operator": "AND",
                "conditions": [
                    {"attribute": "country", "operator": "equals", "value": country}
                ],
            }
        ],
    }


def import_document(key: str) -> Dict[str, Any]:
    """A flag document (#2216) that has the flag *key* on at 100% in
    production, and off elsewhere."""
    environment = {
        "is_active": False,
        "rollout_percentage": 0,
        "targeting_rules": None,
        "split": None,
    }
    return {
        "format": "controlvar-flags",
        "format_version": 1,
        "source": {"tool": "controlvar", "version": "0.51.0"},
        "bucketing": {"rollout": "md5-mod100-v1", "split": "md5-mod100-split-v1"},
        "conversion": None,
        "segments": [],
        "flags": [
            {
                "key": key,
                "name": "Imported",
                "description": None,
                "tags": None,
                "value_type": "boolean",
                "on_value": True,
                "off_value": False,
                "archived": False,
                "prerequisites": [],
                "environments": {
                    "production": {
                        **environment,
                        "is_active": True,
                        "rollout_percentage": 100,
                    },
                    "staging": dict(environment),
                    "development": dict(environment),
                },
            }
        ],
    }


def make_user(db: Session, prefix: str, role: UserRole, superuser=False) -> User:
    suffix = uuid.uuid4().hex[:8]
    user = User(
        username=f"{prefix}_{role.value}_{suffix}",
        email=f"{prefix}_{suffix}@approvals.test",
        full_name="Approvals User",
        hashed_password="unused: this user signs in by token only",
        is_active=True,
        is_superuser=superuser,
        role=role,
    )
    db.add(user)
    db.commit()
    return user


def auth(user: User) -> Dict[str, str]:
    return {"Authorization": f"Bearer {create_local_access_token(user)}"}


def make_flag(
    db: Session,
    prefix: str,
    owner: Optional[User] = None,
    status=FeatureFlagStatus.ACTIVE,
    rollout: int = 10,
    targeting_rules: Any = None,
    **columns: Any,
) -> FeatureFlag:
    flag = FeatureFlag(
        key=f"{prefix}-{uuid.uuid4().hex[:10]}",
        name=f"{prefix} flag",
        status=status,
        rollout_percentage=rollout,
        targeting_rules=targeting_rules,
        owner_id=owner.id if owner else None,
        **columns,
    )
    db.add(flag)
    db.commit()
    return flag


def make_schedule(
    db: Session,
    prefix: str,
    flag: FeatureFlag,
    status: RolloutScheduleStatus,
    owner: Optional[User] = None,
) -> RolloutStage:
    """A schedule of *flag* in *status* with one pending manual stage at 50%;
    returns the stage (its schedule is ``stage.rollout_schedule_id``)."""
    schedule = RolloutSchedule(
        name=f"{prefix} schedule",
        feature_flag_id=flag.id,
        status=status,
        max_percentage=100,
        min_stage_duration=0,
        owner_id=owner.id if owner else None,
    )
    db.add(schedule)
    db.commit()
    stage = RolloutStage(
        rollout_schedule_id=schedule.id,
        name="one",
        stage_order=1,
        target_percentage=50,
        trigger_type=TriggerType.MANUAL,
        status=RolloutStageStatus.PENDING,
    )
    db.add(stage)
    db.commit()
    return stage


def protect(
    db: Session, *environments: str, approver_role: str = "ADMIN", on: bool = True
) -> None:
    """Make each of *environments* require approval (or not, with ``on=False``)."""
    for name in environments:
        row = (
            db.query(FlagEnvironmentPolicy)
            .filter(FlagEnvironmentPolicy.environment == name)
            .one_or_none()
        )
        if row is None:
            row = FlagEnvironmentPolicy(environment=name)
            db.add(row)
        row.requires_approval = on
        row.approver_role = approver_role
    db.commit()


def file_request(
    db: Session,
    flag: FeatureFlag,
    environment: str,
    changes: Dict[str, Any],
    requester: Optional[User],
    source: Optional[str] = None,
) -> FlagApprovalRequest:
    """A pending request for *changes*, made against what *environment* serves
    now, as the environment PUT files one."""
    from backend.app.services.flag_environment_service import (
        effective_settings,
        setting_of,
    )

    db.expire_all()
    stored = db.get(FeatureFlag, flag.id)
    request = FlagApprovalRequest(
        feature_flag_id=flag.id,
        environment=environment,
        source_environment=source,
        changes=changes,
        base=json.loads(
            json.dumps(
                effective_settings(
                    stored, setting_of(db, flag.id, environment), environment
                )
            )
        ),
        status="pending",
        requested_by=requester.id if requester else None,
    )
    db.add(request)
    db.commit()
    return request


def requests_of(fresh, flag_ids: Iterable[Any]) -> List[FlagApprovalRequest]:
    session = fresh()
    try:
        return (
            session.query(FlagApprovalRequest)
            .filter(FlagApprovalRequest.feature_flag_id.in_(list(flag_ids)))
            .order_by(FlagApprovalRequest.created_at)
            .all()
        )
    finally:
        session.close()


def rows(fresh, flag_ids: Iterable[Any]) -> Dict[str, List[str]]:
    """Every stored row of these flags, their side rows, prerequisites,
    schedules and stages, as Postgres's own JSON text: equal exactly when
    nothing was written."""
    ids = [str(i) for i in flag_ids]
    session = fresh()
    try:
        out = {}
        for table, where in (
            ("feature_flags", "id"),
            ("flag_environment_settings", "feature_flag_id"),
            ("flag_prerequisites", "feature_flag_id"),
            ("rollout_schedules", "feature_flag_id"),
            ("flag_approval_requests", "feature_flag_id"),
        ):
            out[table] = [
                r[0]
                for r in session.execute(
                    text(
                        f"SELECT row_to_json(t)::text FROM {SCHEMA}.{table} t "
                        f"WHERE {where}::text = ANY(:ids) ORDER BY id"
                    ),
                    {"ids": ids},
                )
            ]
        out["rollout_stages"] = [
            r[0]
            for r in session.execute(
                text(
                    f"SELECT row_to_json(s)::text FROM {SCHEMA}.rollout_stages s "
                    f"JOIN {SCHEMA}.rollout_schedules r ON r.id = s.rollout_schedule_id "
                    "WHERE r.feature_flag_id::text = ANY(:ids) ORDER BY s.id"
                ),
                {"ids": ids},
            )
        ]
        return out
    finally:
        session.close()


def answers(client, key_headers: Dict[str, str], flag_key: str) -> List[str]:
    """``GET /evaluate`` of *flag_key* for each of :data:`USERS`, as the JSON
    the API answered, in order."""
    out = []
    for user in USERS:
        response = client.get(
            f"{FLAGS}/evaluate/{flag_key}",
            params={"user_id": user, "context": json.dumps({"country": "US"})},
            headers=key_headers,
        )
        assert response.status_code == 200, response.text
        out.append(response.text)
    return out


def ruleset_key(db: Session, user: User) -> Dict[str, str]:
    return environment_key(db, user, "production", scopes="sdk:ruleset")


def remove_what_the_test_created(db: Session, prefix: str) -> None:
    """Every row a test with *prefix* wrote, and every policy row."""
    db.rollback()
    db.query(FlagEnvironmentPolicy).delete(synchronize_session=False)
    db.query(AlertHook).filter(AlertHook.name.like(f"{prefix}%")).delete(
        synchronize_session=False
    )
    flag_ids = [
        r.id
        for r in db.query(FeatureFlag.id).filter(FeatureFlag.key.like(f"{prefix}%"))
    ]
    user_ids = [
        r.id for r in db.query(User.id).filter(User.username.like(f"{prefix}_%"))
    ]
    if flag_ids:
        schedule_ids = [
            r.id
            for r in db.query(RolloutSchedule.id).filter(
                RolloutSchedule.feature_flag_id.in_(flag_ids)
            )
        ]
        if schedule_ids:
            db.query(RolloutStage).filter(
                RolloutStage.rollout_schedule_id.in_(schedule_ids)
            ).delete(synchronize_session=False)
            db.query(RolloutSchedule).filter(
                RolloutSchedule.id.in_(schedule_ids)
            ).delete(synchronize_session=False)
        for model in (
            FlagApprovalRequest,
            SafetyRollbackRecord,
            FeatureFlagSafetyConfig,
            ErrorLog,
            RawMetric,
        ):
            db.query(model).filter(model.feature_flag_id.in_(flag_ids)).delete(
                synchronize_session=False
            )
        db.query(FeatureFlag).filter(FeatureFlag.id.in_(flag_ids)).delete(
            synchronize_session=False
        )
    db.query(AuditLog).filter(
        AuditLog.entity_id.in_(flag_ids or [uuid.uuid4()])
        | AuditLog.user_id.in_(user_ids or [uuid.uuid4()])
    ).delete(synchronize_session=False)
    if user_ids:
        db.query(APIKey).filter(APIKey.user_id.in_(user_ids)).delete(
            synchronize_session=False
        )
        db.query(User).filter(User.id.in_(user_ids)).delete(synchronize_session=False)
    db.commit()


# --- the refusals ------------------------------------------------------------

PREFIX = "fa2013r"
RULESET = "/api/v1/sdk/ruleset"
#: A split a string flag can serve.
SPLIT = [
    {"value": "red", "weight": 40},
    {"value": "blue", "weight": 30},
    {"value": "green", "weight": 30},
]
ACTIVE = FeatureFlagStatus.ACTIVE
INACTIVE = FeatureFlagStatus.INACTIVE
ARCHIVED = FeatureFlagStatus.ARCHIVED

#: The classes whose change is refused, and those whose change applies. The
#: approval setting is refused to everyone but a superuser.
REFUSING = {REFUSED_403, FLAG_LEVEL_403, BULK, ROLLOUT_403, POLICY, IMPORT_409}
APPLYING = {ALLOWED, ROLLOUT_ALLOWED, SYSTEM, NOT_SERVING, API_KEY, APPROVE}
#: Held: answers 202 with an approval request.
HELD = {GATED_202}


# --- fixtures -----------------------------------------------------------------


@pytest.fixture(autouse=True)
def _local_auth(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_PROVIDER", "local")
    monkeypatch.setattr(settings, "ENVIRONMENT", "test")
    monkeypatch.setattr(settings, "CACHE_ENABLED", False)


@pytest.fixture(autouse=True)
def _no_evaluation_metrics(monkeypatch):
    """Each evaluation commits a metrics row; they change no answer."""
    monkeypatch.setattr(
        "backend.app.services.feature_flag_service.MetricsService.record_flag_evaluation",
        lambda *args, **kwargs: None,
    )


@pytest.fixture(autouse=True)
def _cleanup(db_session):
    yield
    remove_what_the_test_created(db_session, PREFIX)


@pytest.fixture
def fresh(test_db):
    factory = sessionmaker(bind=test_db, expire_on_commit=False)

    def open_session():
        session = factory()
        session.execute(text(f"SET search_path TO {SCHEMA}"))
        return session

    return open_session


@pytest.fixture
def client(test_db):
    factory = sessionmaker(bind=test_db, autocommit=False, autoflush=False)

    def override_get_db():
        session = factory()
        session.execute(text(f"SET search_path TO {SCHEMA}"))
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[deps.get_db] = override_get_db
    try:
        with TestClient(app, raise_server_exceptions=False) as c:
            yield c
    finally:
        app.dependency_overrides.pop(deps.get_db, None)


@pytest.fixture
def people(db_session):
    return {
        "developer": make_user(db_session, PREFIX, UserRole.DEVELOPER),
        "admin": make_user(db_session, PREFIX, UserRole.ADMIN),
        "superuser": make_user(db_session, PREFIX, UserRole.VIEWER, superuser=True),
    }


# --- the world each cell starts from -------------------------------------------


class World:
    """A flag on at 10% in production with rules, on in staging; an archived
    flag; a schedule of the first flag in a given status with one pending
    manual stage; a production API key and a ruleset key; an alert hook over
    the first flag, rolling it back to 0%."""

    def __init__(
        self, db, people, schedule_status: RolloutScheduleStatus, waiting=False
    ):
        owner = people["developer"]
        self.flag = make_flag(db, PREFIX, owner, ACTIVE, 10, rules())
        configure(db, self.flag, "staging", rollout_percentage=40)
        #: With *waiting*, a change of production to 20%, requested by the
        #: developer and waiting for approval.
        self.request = (
            file_request(db, self.flag, "production", {"rollout_percentage": 20}, owner)
            if waiting
            else None
        )
        self.archived = make_flag(db, PREFIX, owner, ARCHIVED, 0)
        self.stage = make_schedule(db, PREFIX, self.flag, schedule_status, owner)
        self.schedule_id = self.stage.rollout_schedule_id
        self.key = environment_key(db, owner, "production")
        self.ruleset = ruleset_key(db, owner)
        self.hook_token = generate_token()
        self.hook = AlertHook(
            name=f"{PREFIX} hook {uuid.uuid4().hex[:10]}",
            token_hash=hash_token(self.hook_token),
            flag_ids=[str(self.flag.id)],
        )
        db.add(self.hook)
        db.commit()
        self.new_key = f"{PREFIX}-{uuid.uuid4().hex[:10]}"
        settings_row = db.query(SafetySettings).first()
        self.automatic = (
            True if settings_row is None else settings_row.enable_automatic_rollbacks
        )


#: (method, path) -> (who, build) where build(world) gives (url, json, params).
F = "/api/v1/feature-flags"
R = "/api/v1/rollout-schedules"
S = "/api/v1/safety"
A = "/api/v1/approval-requests"
_STAGE = {
    "name": "two",
    "stage_order": 2,
    "target_percentage": 100,
    "trigger_type": "manual",
}
#: The alert hook receiver.
ALERT = ("POST", f"{S}/alerts/{{hook_id}}")
REQUESTS: Dict[Tuple[str, str], Tuple[str, Callable[[World], Tuple]]] = {
    ("POST", f"{F}/"): (
        "person",
        lambda w: (f"{F}/", {"key": w.new_key, "name": "n", "is_active": True}, None),
    ),
    ("POST", F): (
        "person",
        lambda w: (F, {"key": w.new_key, "name": "n", "is_active": True}, None),
    ),
    ("POST", f"{F}/bulk-toggle"): (
        "person",
        lambda w: (
            f"{F}/bulk-toggle",
            {"flag_ids": [str(w.flag.id)], "action": "enable"},
            None,
        ),
    ),
    ("POST", f"{F}/evaluate/{{flag_key}}"): (
        "api_key",
        lambda w: (f"{F}/evaluate/{w.flag.key}", {"user_id": "user-1"}, None),
    ),
    ("PUT", f"{F}/{{flag_id}}"): (
        "person",
        lambda w: (f"{F}/{w.flag.id}", {"rollout_percentage": 100}, None),
    ),
    ("DELETE", f"{F}/{{flag_id}}"): (
        "person",
        lambda w: (f"{F}/{w.flag.id}", None, None),
    ),
    ("POST", f"{F}/{{flag_id}}/activate"): (
        "person",
        lambda w: (f"{F}/{w.flag.id}/activate", None, None),
    ),
    ("POST", f"{F}/{{flag_id}}/deactivate"): (
        "person",
        lambda w: (f"{F}/{w.flag.id}/deactivate", None, None),
    ),
    ("POST", f"{F}/{{flag_id}}/toggle"): (
        "person",
        lambda w: (f"{F}/{w.flag.id}/toggle", {"reason": "r1"}, None),
    ),
    ("POST", f"{F}/{{flag_id}}/enable"): (
        "person",
        lambda w: (f"{F}/{w.flag.id}/enable", {"reason": "r1"}, None),
    ),
    ("POST", f"{F}/{{flag_id}}/disable"): (
        "person",
        lambda w: (f"{F}/{w.flag.id}/disable", {"reason": "r1"}, None),
    ),
    ("POST", f"{F}/{{flag_id}}/unarchive"): (
        "person",
        lambda w: (f"{F}/{w.archived.id}/unarchive", None, None),
    ),
    ("PUT", f"{F}/{{flag_id}}/environments/{{environment}}"): (
        "person",
        lambda w: (
            f"{F}/{w.flag.id}/environments/production",
            {"rollout_percentage": 100},
            None,
        ),
    ),
    ("POST", f"{F}/{{flag_id}}/environments/{{target}}/promote"): (
        "person",
        lambda w: (
            f"{F}/{w.flag.id}/environments/production/promote",
            {"from": "staging"},
            None,
        ),
    ),
    # Requiring the archived flag would turn the flag off for every user.
    ("PUT", f"{F}/{{flag_id}}/prerequisites"): (
        "person",
        lambda w: (
            f"{F}/{w.flag.id}/prerequisites",
            {"prerequisites": [{"key": w.archived.key, "is": "on"}]},
            None,
        ),
    ),
    ("PUT", "/api/v1/environments/{environment}"): (
        "person",
        lambda w: (
            "/api/v1/environments/production",
            {"requires_approval": False},
            None,
        ),
    ),
    # A flag document (#2216) that replaces the flag at 100% in production.
    ("POST", f"{F}/import"): (
        "person",
        lambda w: (
            f"{F}/import",
            import_document(w.flag.key),
            {"mode": "apply", "replace_existing": "true"},
        ),
    ),
    ("POST", f"{R}/"): (
        "person",
        lambda w: (
            f"{R}/",
            {
                "name": f"{PREFIX} second",
                "feature_flag_id": str(w.flag.id),
                "max_percentage": 100,
                "min_stage_duration": 0,
                "stages": [{**_STAGE, "stage_order": 1}],
            },
            None,
        ),
    ),
    ("PUT", f"{R}/{{schedule_id}}"): (
        "person",
        lambda w: (f"{R}/{w.schedule_id}", {"name": f"{PREFIX} renamed"}, None),
    ),
    ("DELETE", f"{R}/{{schedule_id}}"): (
        "person",
        lambda w: (f"{R}/{w.schedule_id}", None, None),
    ),
    ("POST", f"{R}/{{schedule_id}}/activate"): (
        "person",
        lambda w: (f"{R}/{w.schedule_id}/activate", None, None),
    ),
    ("POST", f"{R}/{{schedule_id}}/pause"): (
        "person",
        lambda w: (f"{R}/{w.schedule_id}/pause", None, None),
    ),
    ("POST", f"{R}/{{schedule_id}}/cancel"): (
        "person",
        lambda w: (f"{R}/{w.schedule_id}/cancel", None, None),
    ),
    ("POST", f"{R}/{{schedule_id}}/stages"): (
        "person",
        lambda w: (f"{R}/{w.schedule_id}/stages", _STAGE, None),
    ),
    ("PUT", f"{R}/stages/{{stage_id}}"): (
        "person",
        lambda w: (f"{R}/stages/{w.stage.id}", {"name": "renamed"}, None),
    ),
    ("DELETE", f"{R}/stages/{{stage_id}}"): (
        "person",
        lambda w: (f"{R}/stages/{w.stage.id}", None, None),
    ),
    ("POST", f"{R}/stages/{{stage_id}}/advance"): (
        "person",
        lambda w: (f"{R}/stages/{w.stage.id}/advance", None, None),
    ),
    ("POST", f"{S}/settings"): (
        "superuser",
        lambda w: (f"{S}/settings", {"enable_automatic_rollbacks": w.automatic}, None),
    ),
    ("POST", f"{S}/feature-flags/{{feature_flag_id}}/config"): (
        "superuser",
        lambda w: (f"{S}/feature-flags/{w.flag.id}/config", {"enabled": False}, None),
    ),
    ("POST", f"{S}/feature-flags/{{feature_flag_id}}/rollback"): (
        "superuser",
        lambda w: (
            f"{S}/feature-flags/{w.flag.id}/rollback",
            None,
            {"percentage": 0, "reason": "r1"},
        ),
    ),
    # An alert for the world's hook, and the routes that manage hooks (#2217).
    ALERT: (
        "alert_hook",
        lambda w: (
            f"{S}/alerts/{w.hook.id}",
            {"status": "triggered", "alert_id": "a1"},
            None,
        ),
    ),
    ("POST", f"{S}/alert-hooks"): (
        "superuser",
        lambda w: (
            f"{S}/alert-hooks",
            {"name": f"{PREFIX} hook {w.new_key}", "flag_keys": [w.flag.key]},
            None,
        ),
    ),
    ("PATCH", f"{S}/alert-hooks/{{hook_id}}"): (
        "superuser",
        lambda w: (f"{S}/alert-hooks/{w.hook.id}", {"is_active": False}, None),
    ),
    ("DELETE", f"{S}/alert-hooks/{{hook_id}}"): (
        "superuser",
        lambda w: (f"{S}/alert-hooks/{w.hook.id}", None, None),
    ),
    ("POST", f"{A}/{{request_id}}/approve"): (
        "approver",
        lambda w: (f"{A}/{w.request.id}/approve", None, None),
    ),
    ("POST", f"{A}/{{request_id}}/reject"): (
        "approver",
        lambda w: (f"{A}/{w.request.id}/reject", {"comment": "no"}, None),
    ),
    ("POST", f"{A}/{{request_id}}/cancel"): (
        "person",
        lambda w: (f"{A}/{w.request.id}/cancel", None, None),
    ),
}


def test_every_classified_route_has_a_request_here():
    assert set(REQUESTS) == set(APPROVAL_CLASS)


def _send(client, world: World, people, key, persona: str):
    method, _ = key
    who, build = REQUESTS[key]
    url, body, params = build(world)
    if who == "api_key":
        headers = world.key
    elif who == "superuser":
        headers = auth(people["superuser"])
    elif who == "alert_hook":
        # No sign-in: the hook's token is the one credential.
        headers = {"X-Controlvar-Alert-Token": world.hook_token}
    elif who == "approver":
        # An ADMIN who is not a superuser, and not the requester.
        headers = auth(people["admin"])
    else:
        headers = auth(people[persona])
    return client.request(method, url, json=body, params=params, headers=headers)


def _served(client, fresh, world: World):
    """What production serves for the world's flag: the rows, 50 users'
    answers, and the ruleset's ETag."""
    poll = client.get(RULESET, headers=world.ruleset)
    assert poll.status_code == 200, poll.text
    return (
        rows(fresh, [world.flag.id, world.archived.id]),
        answers(client, world.key, world.flag.key),
        poll.headers["ETag"],
    )


def _what_changed(old: Dict[str, Any], new: Dict[str, Any]) -> str:
    """The first stored value a change moved, for the failure message."""
    for table in old:
        if old[table] == new[table]:
            continue
        if len(old[table]) != len(new[table]):
            return f"{table}: {len(old[table])} rows -> {len(new[table])}"
        for before, after in zip(old[table], new[table]):
            a, b = json.loads(before), json.loads(after)
            moved = [k for k in a if a[k] != b.get(k) and k != "updated_at"]
            if moved:
                name = moved[0]
                return f"{table}.{name} {a[name]} -> {b[name]}"
    return "updated_at only"


def _expected_refusal(cls: str, key, world: World) -> str:
    if cls == POLICY:
        return "Not enough permissions"
    if cls == IMPORT_409:
        # The world's flag is on in production, so importing it off would be
        # refused too.
        return import_refusal_text("production", stored_on=True)
    if cls == FLAG_LEVEL_403:
        return gate.flag_level_refusal_text(["production"])
    if cls in (ROLLOUT_403, ROLLOUT_403_IF_ACTIVE):
        return gate.ROLLOUT_REFUSED
    if key[1] in (f"{F}/", F):
        return gate.create_refusal_text()
    return gate.production_refusal_text(world.flag.id)


def _cells():
    out = []
    for key, cls in sorted(APPROVAL_CLASS.items()):
        rollout = key[1].startswith(R)
        for status in ("active", "draft", "paused") if rollout else ("active",):
            out.append((key, cls, status))
    return out


def _refused_here(cls: str, status: str) -> bool:
    if cls in REFUSING or cls in HELD:
        return True
    return cls == ROLLOUT_403_IF_ACTIVE and status == "active"


#: R1 runs as a DEVELOPER who is not a superuser; the refused cells also as an
#: ADMIN who is not one, and as a superuser: the gate does not ask who. The
#: approval setting is the superuser's own, so its cell has no superuser.
PERSONA_CELLS = [
    (persona, *cell)
    for cell in _cells()
    for persona in ("developer", "admin", "superuser")
    if persona == "developer"
    or (_refused_here(cell[1], cell[2]) and (cell[1], persona) != (POLICY, "superuser"))
]


@pytest.mark.parametrize(
    "persona, key, cls, status",
    PERSONA_CELLS,
    ids=lambda v: v if isinstance(v, str) else f"{v[0]} {v[1]}",
)
def test_each_route_behaves_as_classified_in_a_protected_production(
    request, client, db_session, fresh, people, persona, key, cls, status
):
    if _refused_here(cls, status) and key[1].startswith(R):
        request.applymarker(pytest.mark.regression)
    schedule_status = RolloutScheduleStatus(status)
    method, path = key
    waiting = path.startswith(A)
    if key == ALERT:
        # With automatic rollbacks on, an alert rolls the flag back.
        request.getfixturevalue("automatic_rollbacks")
    if not _refused_here(cls, status):
        # Applies: what it answers with nothing protected, on a twin world.
        twin = World(db_session, people, schedule_status, waiting)
        unprotected = _send(client, twin, people, key, persona)
        world = World(db_session, people, schedule_status, waiting)
        protect(db_session, "production")
        response = _send(client, world, people, key, persona)
        assert response.status_code == unprotected.status_code, (
            f"{method} {path}: {response.status_code} with production protected, "
            f"{unprotected.status_code} without; {response.text}"
        )
        assert response.status_code != 403 or "approval" not in response.text
        if cls == APPROVE:
            assert response.status_code == 200, response.text
            assert rows(fresh, [world.flag.id])["feature_flags"] != []
            session = fresh()
            try:
                stored = session.get(FeatureFlag, world.flag.id)
                assert stored.rollout_percentage == 20, "the approval applied nothing"
            finally:
                session.close()
        if key == ALERT:
            # Acted on at once, as with nothing protected: the flag is off.
            assert response.status_code == 200, response.text
            acted = [
                (r.json()["outcome"], [f["outcome"] for f in r.json()["flags"]])
                for r in (response, unprotected)
            ]
            assert acted[0] == acted[1] == ("acted", ["rolled_back"])
            session = fresh()
            try:
                stored = session.get(FeatureFlag, world.flag.id)
                assert (stored.status, stored.rollout_percentage) == (INACTIVE, 0)
            finally:
                session.close()
            assert requests_of(fresh, [world.flag.id]) == []
        return

    world = World(db_session, people, schedule_status)
    protect(db_session, "production")
    before = _served(client, fresh, world)
    response = _send(client, world, people, key, persona)
    after = _served(client, fresh, world)

    if cls in HELD:
        # Held: one request waits, and nothing else moved.
        assert response.status_code == 202, (
            f"{method} {path}: expected 202, got {response.status_code} {response.text}"
        )
        held = response.json()["approval_request"]
        assert held["status"] == "pending"
        assert held["requested_by"] == str(people[persona].id)
        assert (held["can_approve"], held["can_cancel"]) == (False, True)
        waiting_now = requests_of(fresh, [world.flag.id])
        assert [(r.status, str(r.id)) for r in waiting_now] == [("pending", held["id"])]
        moved = {k: v for k, v in after[0].items() if k != "flag_approval_requests"}
        kept = {k: v for k, v in before[0].items() if k != "flag_approval_requests"}
        assert moved == kept, (
            f"{method} {path} changed production without approval "
            f"({_what_changed(kept, moved)})"
        )
        assert after[1] == before[1], f"{method} {path} changed what users are served"
        assert after[2] == before[2]
        poll = client.get(
            RULESET, headers={**world.ruleset, "If-None-Match": before[2]}
        )
        assert poll.status_code == 304
        return

    assert after[0] == before[0], (
        f"{method} {path} changed production without approval "
        f"({_what_changed(before[0], after[0])})"
    )
    assert after[1] == before[1], f"{method} {path} changed what users are served"
    expected = _expected_refusal(cls, key, world)
    if cls == BULK:
        assert response.status_code == 200, response.text
        body = response.json()
        assert (body["succeeded"], body["failed"]) == (0, 1), body
        assert body["results"][0]["error"] == expected
        assert body["audit_log_ids"] == []
    elif cls == IMPORT_409:
        # The import holds nothing for approval: the row is refused, and the
        # apply answers 409 with nothing written.
        assert response.status_code == 409, (
            f"{method} {path}: expected 409, got {response.status_code} {response.text}"
        )
        detail = response.json()["detail"]
        assert (detail["code"], detail["applied"]) == ("import_refused", False)
        (row,) = [r for r in detail["items"] if r.get("key") == world.flag.key]
        assert row["action"] == "refuse", row
        assert {"code": "approval_required", "message": expected} in row["reasons"]
    else:
        assert response.status_code == 403, (
            f"{method} {path}: expected 403, got {response.status_code}"
        )
        assert response.json() == {"detail": expected}
    assert after[2] == before[2]
    poll = client.get(RULESET, headers={**world.ruleset, "If-None-Match": before[2]})
    assert poll.status_code == 304
    assert requests_of(fresh, [world.flag.id]) == []
    if cls == POLICY:
        session = fresh()
        try:
            (policy,) = session.query(FlagEnvironmentPolicy).all()
            assert (policy.environment, policy.requires_approval) == (
                "production",
                True,
            ), "approval turned off by a user who is not a superuser"
        finally:
            session.close()
    if key[1] in (f"{F}/", F):
        session = fresh()
        try:
            assert session.query(FeatureFlag).filter_by(key=world.new_key).count() == 0
        finally:
            session.close()


def test_a_flag_created_off_is_created_in_a_protected_production(
    client, db_session, people
):
    protect(db_session, "production")
    key = f"{PREFIX}-{uuid.uuid4().hex[:10]}"
    response = client.post(
        f"{FLAGS}/",
        json={"key": key, "name": "n", "is_active": False},
        headers=auth(people["developer"]),
    )
    assert response.status_code == 201, response.text
    assert response.json()["status"] == "inactive"


@pytest.mark.regression
def test_a_schedule_put_with_status_active_does_not_start_a_draft_schedule(
    client, db_session, fresh, people
):
    """Today the two status enums differ, so this answers 422 or 400; if that
    is ever fixed, the schedule must still not start without ``/activate``."""
    world = World(db_session, people, RolloutScheduleStatus.DRAFT)
    protect(db_session, "production")
    response = client.put(
        f"{SCHEDULES}/{world.schedule_id}",
        json={"status": "active"},
        headers=auth(people["developer"]),
    )
    assert not 200 <= response.status_code < 300, response.text
    session = fresh()
    try:
        stored = session.get(RolloutSchedule, world.schedule_id)
        assert stored.status == RolloutScheduleStatus.DRAFT
    finally:
        session.close()


# --- the fields of the stable update, each as classified -----------------------


def _stable_flag(db_session, people):
    return make_flag(
        db_session,
        PREFIX,
        people["developer"],
        ACTIVE,
        10,
        rules(),
        value_type="string",
        on_value="on",
        off_value="off",
    )


@pytest.mark.parametrize(
    "body",
    [
        {"rollout_percentage": 11},
        {"is_active": False},
        {"targeting_rules": rules("CA")},
        {"targeting_rules": None},
        {"split": SPLIT},
        {"name": "new name", "rollout_percentage": 11},
    ],
    ids=["rollout", "off", "rules", "rules cleared", "split", "mixed with a name"],
)
def test_a_serving_field_that_differs_is_refused_on_the_stable_route(
    client, db_session, fresh, people, body
):
    flag = _stable_flag(db_session, people)
    protect(db_session, "production")
    before = rows(fresh, [flag.id])
    response = client.put(
        f"{FLAGS}/{flag.id}", json=body, headers=auth(people["developer"])
    )
    assert response.status_code == 403, response.text
    assert response.json() == {"detail": gate.production_refusal_text(flag.id)}
    assert rows(fresh, [flag.id]) == before


@pytest.mark.parametrize(
    "body",
    [
        {"key": f"{PREFIX}-renamed"},
        {"on_value": "yes"},
        {"off_value": "no"},
        {"name": "x", "on_value": "yes"},
    ],
    ids=["key", "on value", "off value", "mixed with a name"],
)
@pytest.mark.parametrize("environment", ["production", "staging"])
def test_a_flag_level_field_that_differs_is_refused_while_any_is_protected(
    client, db_session, fresh, people, body, environment
):
    flag = _stable_flag(db_session, people)
    protect(db_session, environment)
    before = rows(fresh, [flag.id])
    response = client.put(
        f"{FLAGS}/{flag.id}", json=body, headers=auth(people["developer"])
    )
    assert response.status_code == 403, response.text
    assert response.json() == {"detail": gate.flag_level_refusal_text([environment])}
    assert rows(fresh, [flag.id]) == before


@pytest.mark.regression
@pytest.mark.parametrize("environment", ["production", "staging", "development"])
@pytest.mark.parametrize("change", ["the stored list", "a new list"])
def test_a_flags_prerequisites_are_refused_while_any_is_protected(
    client, db_session, fresh, people, environment, change
):
    """A flag's prerequisites apply in every environment (#2014): while any
    environment requires approval, a PUT is refused without comparing, so the
    list it already has is refused too, and nothing is written."""
    flag = _stable_flag(db_session, people)
    required = make_flag(db_session, PREFIX, people["developer"], ACTIVE, 100, None)
    entries = [{"key": required.key, "is": "on"}] if change == "a new list" else []
    protect(db_session, environment)
    before = rows(fresh, [flag.id])
    response = client.put(
        f"{FLAGS}/{flag.id}/prerequisites",
        json={"prerequisites": entries},
        headers=auth(people["developer"]),
    )
    assert response.status_code == 403, response.text
    assert response.json() == {"detail": gate.flag_level_refusal_text([environment])}
    assert rows(fresh, [flag.id]) == before


def test_values_and_serving_fields_sent_unchanged_apply(
    client, db_session, fresh, people
):
    """The same values, a boolean flag's own values, a name, a description,
    tags and ``default_value: false`` change nothing a protected environment
    serves, so they apply."""
    flag = _stable_flag(db_session, people)
    boolean = make_flag(db_session, PREFIX, people["developer"], ACTIVE, 10)
    protect(db_session, "production", "staging")
    h = auth(people["developer"])
    same = {
        "key": flag.key,
        "on_value": "on",
        "off_value": "off",
        "is_active": True,
        "rollout_percentage": 10,
        "targeting_rules": rules(),
        "split": None,
        "name": "renamed",
        "description": "d",
        "tags": ["t"],
        "default_value": False,
    }
    response = client.put(f"{FLAGS}/{flag.id}", json=same, headers=h)
    assert response.status_code == 200, response.text
    assert response.json()["name"] == "renamed"
    response = client.put(
        f"{FLAGS}/{boolean.id}",
        json={"on_value": True, "off_value": False, "split": None},
        headers=h,
    )
    assert response.status_code == 200, response.text


def test_the_read_only_and_ignored_fields_keep_their_answers(
    client, db_session, fresh, people
):
    """``value_type`` and ``status`` answer 422 ``read_only`` when they differ,
    whatever the policy; the response fields a GET body carries back are
    accepted and ignored."""
    flag = _stable_flag(db_session, people)
    protect(db_session, "production", "staging")
    h = auth(people["developer"])
    for body in ({"value_type": "number"}, {"status": "inactive"}):
        response = client.put(f"{FLAGS}/{flag.id}", json=body, headers=h)
        assert response.status_code == 422, (body, response.text)
        assert response.json()["detail"][0]["type"] == "read_only", response.text
    before = rows(fresh, [flag.id])
    ignored = {
        "id": str(uuid.uuid4()),
        "owner_id": str(uuid.uuid4()),
        "created_at": "2000-01-01T00:00:00",
        "updated_at": "2000-01-01T00:00:00",
        "stale": True,
        "stale_reasons": ["off_for_everyone"],
    }
    response = client.put(f"{FLAGS}/{flag.id}", json=ignored, headers=h)
    assert response.status_code == 200, response.text
    assert rows(fresh, [flag.id]) == before


@pytest.mark.regression
def test_a_split_change_is_refused_on_the_stable_route(
    client, db_session, fresh, people
):
    """A split is served per environment like a rollout: in a protected
    production the stable route refuses a change to it."""
    flag = _stable_flag(db_session, people)
    protect(db_session, "production")
    before = rows(fresh, [flag.id])
    response = client.put(
        f"{FLAGS}/{flag.id}",
        json={"split": SPLIT},
        headers=auth(people["developer"]),
    )
    assert response.status_code == 403, (
        f"split change applied without approval: {response.status_code} {response.text}"
    )
    assert response.json() == {"detail": gate.production_refusal_text(flag.id)}
    assert rows(fresh, [flag.id]) == before


# --- per environment ------------------------------------------------------------


@pytest.mark.regression
def test_with_only_staging_protected_production_changes_apply(
    client, db_session, fresh, people
):
    flag = make_flag(db_session, PREFIX, people["developer"], ACTIVE, 25)
    stage = make_schedule(
        db_session, PREFIX, flag, RolloutScheduleStatus.DRAFT, people["developer"]
    )
    protect(db_session, "staging")
    h = auth(people["developer"])
    response = client.put(
        f"{FLAGS}/{flag.id}", json={"rollout_percentage": 30}, headers=h
    )
    assert response.status_code == 200, f"PUT production 25->30: {response.status_code}"
    for verb in ("deactivate", "activate"):
        response = client.post(f"{FLAGS}/{flag.id}/{verb}", headers=h)
        assert response.status_code == 200, (verb, response.text)
    response = client.post(
        f"{SCHEDULES}/{stage.rollout_schedule_id}/activate", headers=h
    )
    assert response.status_code == 200, response.text
    response = client.put(
        f"{FLAGS}/{flag.id}", json={"key": f"{PREFIX}-moved"}, headers=h
    )
    assert response.status_code == 403, response.text
    assert response.json() == {"detail": gate.flag_level_refusal_text(["staging"])}
    response = client.delete(f"{FLAGS}/{flag.id}", headers=h)
    assert response.status_code == 403, response.text
    assert response.json() == {"detail": gate.flag_level_refusal_text(["staging"])}
    assert requests_of(fresh, [flag.id]) == []


# --- a change that changes nothing, and the lock --------------------------------


@pytest.mark.parametrize(
    "start, verb",
    [
        (ACTIVE, "enable"),
        (INACTIVE, "disable"),
        (ACTIVE, "activate"),
        (INACTIVE, "deactivate"),
    ],
)
def test_a_status_route_that_would_change_nothing_is_refused(
    client, db_session, fresh, people, start, verb
):
    flag = make_flag(db_session, PREFIX, people["developer"], start, 50)
    protect(db_session, "production")
    before = rows(fresh, [flag.id])
    response = client.post(
        f"{FLAGS}/{flag.id}/{verb}",
        json={"reason": "r1"} if verb in ("enable", "disable") else None,
        headers=auth(people["developer"]),
    )
    assert response.status_code == 403, (
        f"{verb} on an {start.value.lower()} flag in protected production: "
        f"expected 403, got {response.status_code}"
    )
    assert response.json() == {"detail": gate.production_refusal_text(flag.id)}
    assert rows(fresh, [flag.id]) == before
    assert requests_of(fresh, [flag.id]) == []


def test_a_bulk_enable_of_flags_already_on_is_refused(
    client, db_session, fresh, people
):
    flags = [
        make_flag(db_session, PREFIX, people["developer"], ACTIVE, 50) for _ in "ab"
    ]
    protect(db_session, "production")
    before = rows(fresh, [f.id for f in flags])
    response = client.post(
        f"{FLAGS}/bulk-toggle",
        json={"flag_ids": [str(f.id) for f in flags], "action": "enable"},
        headers=auth(people["developer"]),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["succeeded"], body["failed"]) == (0, 2), body
    assert [r["success"] for r in body["results"]] == [False, False]
    assert rows(fresh, [f.id for f in flags]) == before


def _statements(test_db):
    seen = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        seen.append(statement)

    return seen, capture


@pytest.mark.parametrize(
    "body", [{"rollout_percentage": 50}, {"name": "same name"}], ids=["same", "name"]
)
def test_the_stable_update_reads_the_flag_locked_in_a_protected_production(
    client, db_session, test_db, people, body
):
    flag = make_flag(db_session, PREFIX, people["developer"], ACTIVE, 50)
    protect(db_session, "production")
    seen, capture = _statements(test_db)
    sa_event.listen(test_db, "before_cursor_execute", capture)
    try:
        response = client.put(
            f"{FLAGS}/{flag.id}", json=body, headers=auth(people["developer"])
        )
    finally:
        sa_event.remove(test_db, "before_cursor_execute", capture)
    assert response.status_code == 200, response.text
    reads = [
        s for s in seen if s.lstrip().startswith("SELECT") and "feature_flags" in s
    ]
    assert reads and "FOR NO KEY UPDATE" in reads[0], (
        "stable PUT read the flag without FOR UPDATE"
    )


@pytest.mark.parametrize(
    "body", [{"rollout_percentage": 50}, {"name": "same name"}], ids=["same", "name"]
)
def test_a_rollback_waits_for_a_stable_update_in_a_protected_production(
    client, db_session, test_db, monkeypatch, people, body
):
    """While the update runs, a rollback from another connection cannot write
    the flag: it times out on the lock."""
    flag = make_flag(db_session, PREFIX, people["developer"], ACTIVE, 50)
    protect(db_session, "production")
    attempted = []
    real = flag_routes.flag_update_record

    def rollback_from_another_connection(db, locked, user, *args, **kwargs):
        with test_db.connect() as other:
            other.execute(text("SET lock_timeout = '200ms'"))
            try:
                other.execute(
                    text(
                        f"UPDATE {SCHEMA}.feature_flags SET rollout_percentage = 0 "
                        "WHERE id = :id"
                    ),
                    {"id": str(locked.id)},
                )
                other.commit()
                attempted.append("written")
            except OperationalError as error:
                attempted.append(getattr(error.orig, "pgcode", None))
                other.rollback()
        return real(db, locked, user, *args, **kwargs)

    monkeypatch.setattr(
        flag_routes, "flag_update_record", rollback_from_another_connection
    )
    response = client.put(
        f"{FLAGS}/{flag.id}", json=body, headers=auth(people["developer"])
    )
    assert response.status_code == 200, response.text
    assert attempted == ["55P03"], f"the rollback was not held off: {attempted}"


# --- the automatic actors never wait --------------------------------------------


def _session_factory(test_db):
    factory = sessionmaker(bind=test_db)

    def make():
        session = factory()
        session.execute(text(f"SET search_path TO {SCHEMA}"))
        return session

    return make


@pytest.fixture
def automatic_rollbacks(db_session):
    row = db_session.query(SafetySettings).first()
    created = row is None
    if created:
        row = SafetySettings(enable_automatic_rollbacks=True, default_metrics=None)
        db_session.add(row)
        previous = None
    else:
        previous = row.enable_automatic_rollbacks
        row.enable_automatic_rollbacks = True
    db_session.commit()
    yield
    db_session.rollback()
    row = db_session.query(SafetySettings).first()
    if created:
        db_session.delete(row)
    else:
        row.enable_automatic_rollbacks = previous
    db_session.commit()


def _unhealthy(db_session, flag):
    db_session.add(
        FeatureFlagSafetyConfig(
            feature_flag_id=flag.id,
            enabled=True,
            metrics={
                "error_rate": {
                    "critical_threshold": 0.05,
                    "comparison_type": "greater_than",
                }
            },
            rollback_percentage=0,
        )
    )
    for _ in range(100):
        db_session.add(
            RawMetric(
                feature_flag_id=flag.id, metric_type=MetricType.FLAG_EVALUATION.value
            )
        )
    for i in range(20):
        db_session.add(
            ErrorLog(feature_flag_id=flag.id, error_type="crash", message=f"fa {i}")
        )
    db_session.commit()


@pytest.mark.regression
def test_the_safety_monitor_rolls_back_a_protected_production_at_once(
    client, db_session, fresh, test_db, people, automatic_rollbacks
):
    flag = make_flag(db_session, PREFIX, people["developer"], ACTIVE, 50)
    stage = make_schedule(
        db_session, PREFIX, flag, RolloutScheduleStatus.ACTIVE, people["developer"]
    )
    _unhealthy(db_session, flag)
    protect(db_session, "production")

    from backend.app.core.safety_scheduler import SafetyScheduler

    session = fresh()
    try:
        active = session.query(FeatureFlag).filter(FeatureFlag.status == ACTIVE).count()
    finally:
        session.close()
    scheduler = SafetyScheduler(interval_minutes=1)
    with (
        patch(
            "backend.app.core.safety_scheduler.SessionLocal", _session_factory(test_db)
        ),
        patch.object(scheduler, "_notification_service", MagicMock()),
    ):
        counts = asyncio.run(scheduler.check_feature_flags_safety())

    session = fresh()
    try:
        stored = session.get(FeatureFlag, flag.id)
        records = (
            session.query(SafetyRollbackRecord)
            .filter(SafetyRollbackRecord.feature_flag_id == flag.id)
            .all()
        )
        schedule = session.get(RolloutSchedule, stage.rollout_schedule_id)
        entries = (
            session.query(AuditLog)
            .filter(
                AuditLog.entity_id == flag.id, AuditLog.action_type == "safety_rollback"
            )
            .count()
        )
    finally:
        session.close()
    assert (stored.status, stored.rollout_percentage) == (INACTIVE, 0), (
        "automatic rollback waited for approval: rollout still "
        f"{stored.rollout_percentage}, {len(requests_of(fresh, [flag.id]))} pending request"
    )
    assert counts == {
        "items_processed": active,
        "items_failed": 0,
        "metadata": {"rollbacks": 1},
    }, counts
    assert len(records) == 1
    assert schedule.status == RolloutScheduleStatus.PAUSED
    assert entries == 1
    assert requests_of(fresh, [flag.id]) == []


def test_a_superusers_rollback_applies_in_a_protected_production(
    client, db_session, fresh, people
):
    flag = make_flag(db_session, PREFIX, people["developer"], ACTIVE, 50)
    protect(db_session, "production", "staging", "development")
    response = client.post(
        f"{SAFETY}/feature-flags/{flag.id}/rollback",
        params={"percentage": 10, "reason": "r1"},
        headers=auth(people["superuser"]),
    )
    assert response.status_code == 200, response.text
    session = fresh()
    try:
        assert session.get(FeatureFlag, flag.id).rollout_percentage == 10
    finally:
        session.close()
    assert requests_of(fresh, [flag.id]) == []


def test_an_active_schedule_keeps_advancing_in_a_protected_production(
    db_session, fresh, test_db, people
):
    flag = make_flag(db_session, PREFIX, people["developer"], ACTIVE, 0)
    schedule = RolloutSchedule(
        name=f"{PREFIX} schedule",
        feature_flag_id=flag.id,
        status=RolloutScheduleStatus.ACTIVE,
        max_percentage=100,
        min_stage_duration=0,
    )
    db_session.add(schedule)
    db_session.commit()
    stage = RolloutStage(
        rollout_schedule_id=schedule.id,
        name="one",
        stage_order=1,
        target_percentage=50,
        trigger_type=TriggerType.TIME_BASED,
        trigger_configuration={"duration": 24},
        status=RolloutStageStatus.PENDING,
    )
    db_session.add(stage)
    db_session.commit()
    protect(db_session, "production")

    from backend.app.core.rollout_scheduler import RolloutScheduler

    scheduler = RolloutScheduler(interval_minutes=1)
    scheduler._notification_service = MagicMock()
    with patch(
        "backend.app.core.rollout_scheduler.SessionLocal", _session_factory(test_db)
    ):
        asyncio.run(scheduler.process_rollout_schedules())

    session = fresh()
    try:
        stored_stage = session.get(RolloutStage, stage.id)
        stored_flag = session.get(FeatureFlag, flag.id)
    finally:
        session.close()
    assert stored_stage.status == RolloutStageStatus.IN_PROGRESS, (
        f"stage still {stored_stage.status.name} after the tick"
    )
    assert stored_flag.rollout_percentage == 50
    assert requests_of(fresh, [flag.id]) == []


# --- bulk toggle ----------------------------------------------------------------


@pytest.mark.parametrize("action", ["enable", "disable"])
def test_a_bulk_toggle_in_a_protected_production_reports_each_flag(
    client, db_session, fresh, people, action
):
    start = INACTIVE if action == "enable" else ACTIVE
    flags = [
        make_flag(db_session, PREFIX, people["developer"], start, 50) for _ in "ab"
    ]
    protect(db_session, "production")
    before = rows(fresh, [f.id for f in flags])
    response = client.post(
        f"{FLAGS}/bulk-toggle",
        json={"flag_ids": [str(f.id) for f in flags], "action": action},
        headers=auth(people["developer"]),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["succeeded"], body["failed"]) == (0, 2), body
    assert [r["error"] for r in body["results"]] == [
        gate.production_refusal_text(f.id) for f in flags
    ]
    assert rows(fresh, [f.id for f in flags]) == before
    assert requests_of(fresh, [f.id for f in flags]) == []


def test_a_bulk_toggle_with_only_staging_protected(client, db_session, fresh, people):
    flags = [
        make_flag(db_session, PREFIX, people["developer"], INACTIVE, 50) for _ in "ab"
    ]
    protect(db_session, "staging")
    h = auth(people["developer"])
    ids = [str(f.id) for f in flags]
    enabled = client.post(
        f"{FLAGS}/bulk-toggle", json={"flag_ids": ids, "action": "enable"}, headers=h
    ).json()
    assert (enabled["succeeded"], enabled["failed"]) == (2, 0), enabled
    before = rows(fresh, [f.id for f in flags])
    archived = client.post(
        f"{FLAGS}/bulk-toggle", json={"flag_ids": ids, "action": "archive"}, headers=h
    ).json()
    assert (archived["succeeded"], archived["failed"]) == (0, 2), (
        f"archive succeeded with staging protected: {archived}"
    )
    assert {r["error"] for r in archived["results"]} == {
        gate.flag_level_refusal_text(["staging"])
    }
    assert rows(fresh, [f.id for f in flags]) == before


# --- the policy is read fresh, and fails closed ---------------------------------


@pytest.mark.regression
def test_protection_set_by_another_connection_holds_on_the_next_request(
    client, db_session, test_db, people
):
    flag = make_flag(db_session, PREFIX, people["developer"], ACTIVE, 10)
    h = auth(people["developer"])
    first = client.put(f"{FLAGS}/{flag.id}", json={"rollout_percentage": 20}, headers=h)
    assert first.status_code == 200, first.text
    with test_db.connect() as other:
        other.execute(
            text(
                f"INSERT INTO {SCHEMA}.flag_environment_policies "
                "(id, environment, requires_approval, approver_role, created_at, "
                "updated_at) VALUES (:id, 'production', true, 'ADMIN', now(), now())"
            ),
            {"id": str(uuid.uuid4())},
        )
        other.commit()
    second = client.put(
        f"{FLAGS}/{flag.id}", json={"rollout_percentage": 30}, headers=h
    )
    assert second.status_code == 403, (
        f"PUT applied after production was protected: {second.status_code}"
    )


#: The flag changes that read the policy, and the request each sends: what a
#: release still serving answers 500 to once the database is downgraded below
#: the approval tables (the docs' sentence; the environment routes, the
#: approval request routes and the environment list are measured in
#: test_flag_approval_requests.py).
POLICY_READERS = {
    "PUT flag": ("PUT", lambda w: f"{F}/{w.flag.id}", {"name": "renamed"}),
    "DELETE flag": ("DELETE", lambda w: f"{F}/{w.flag.id}", None),
    "activate": ("POST", lambda w: f"{F}/{w.flag.id}/activate", None),
    "deactivate": ("POST", lambda w: f"{F}/{w.flag.id}/deactivate", None),
    "toggle": ("POST", lambda w: f"{F}/{w.flag.id}/toggle", {"reason": "r"}),
    "enable": ("POST", lambda w: f"{F}/{w.flag.id}/enable", {"reason": "r"}),
    "disable": ("POST", lambda w: f"{F}/{w.flag.id}/disable", {"reason": "r"}),
    "prerequisites": (
        "PUT",
        lambda w: f"{F}/{w.flag.id}/prerequisites",
        {"prerequisites": []},
    ),
    "create on": (
        "POST",
        lambda w: f"{F}/",
        {"key": f"{PREFIX}-d4", "name": "n", "is_active": True},
    ),
    "bulk toggle": (
        "POST",
        lambda w: f"{F}/bulk-toggle",
        {"flag_ids": [], "action": "enable"},
    ),
    "schedule activate": ("POST", lambda w: f"{R}/{w.schedule_id}/activate", None),
    "stage advance": ("POST", lambda w: f"{R}/stages/{w.stage.id}/advance", None),
    "schedule change": (
        "PUT",
        lambda w: f"{R}/{w.schedule_id}",
        {"name": f"{PREFIX} renamed"},
    ),
    "stage added": ("POST", lambda w: f"{R}/{w.schedule_id}/stages", _STAGE),
    "stage change": ("PUT", lambda w: f"{R}/stages/{w.stage.id}", {"name": "x"}),
}

#: What such a release still answers: these never read the policy.
STILL_ANSWERED = {
    "evaluate": ("GET", lambda w: f"{F}/evaluate/{w.flag.key}?user_id=u1", None),
    "flag read": ("GET", lambda w: f"{F}/{w.flag.id}", None),
    "flag list": ("GET", lambda w: f"{F}/", None),
    "flag environments": ("GET", lambda w: f"{F}/{w.flag.id}/environments", None),
    "ruleset": ("GET", lambda w: "/api/v1/sdk/ruleset", None),
    "unarchive": ("POST", lambda w: f"{F}/{w.archived.id}/unarchive", None),
    "create off": (
        "POST",
        lambda w: f"{F}/",
        {"key": f"{PREFIX}-d4off", "name": "n", "is_active": False},
    ),
    "rollback": ("POST", lambda w: f"{S}/feature-flags/{w.flag.id}/rollback", None),
    "schedule create": (
        "POST",
        lambda w: f"{R}/",
        lambda w: {
            "name": f"{PREFIX} second",
            "feature_flag_id": str(w.flag.id),
            "max_percentage": 100,
            "min_stage_duration": 0,
            "stages": [{**_STAGE, "stage_order": 1}],
        },
    ),
    "schedule pause": ("POST", lambda w: f"{R}/{w.schedule_id}/pause", None),
    "schedule cancel": ("POST", lambda w: f"{R}/{w.schedule_id}/cancel", None),
    "schedule delete": ("DELETE", lambda w: f"{R}/{w.schedule_id}", None),
    "stage delete": ("DELETE", lambda w: f"{R}/stages/{w.stage.id}", None),
}


@pytest.mark.parametrize("name", sorted(POLICY_READERS))
def test_without_the_policy_table_a_flag_change_answers_500_and_changes_nothing(
    client, db_session, fresh, people, name
):
    world = World(db_session, people, RolloutScheduleStatus.DRAFT)
    method, url, body = POLICY_READERS[name]
    if name == "bulk toggle":
        body = {"flag_ids": [str(world.flag.id)], "action": "disable"}
    session = fresh()
    try:
        before = [
            r[0]
            for r in session.execute(
                text(
                    f"SELECT row_to_json(t)::text FROM {SCHEMA}.feature_flags t "
                    "WHERE id = :id"
                ),
                {"id": str(world.flag.id)},
            )
        ]
    finally:
        session.close()
    renamed = _rename_away(db_session)
    try:
        response = client.request(
            method, url(world), json=body, headers=auth(people["developer"])
        )
    finally:
        _rename_back(db_session, renamed)
    assert response.status_code == 500, (
        f"{name} answered {response.status_code} without the policy table"
    )
    session = fresh()
    try:
        after = [
            r[0]
            for r in session.execute(
                text(
                    f"SELECT row_to_json(t)::text FROM {SCHEMA}.feature_flags t "
                    "WHERE id = :id"
                ),
                {"id": str(world.flag.id)},
            )
        ]
        created = session.query(FeatureFlag).filter_by(key=f"{PREFIX}-d4").count()
    finally:
        session.close()
    assert after == before
    assert created == 0


_AWAY = ("flag_environment_policies", "flag_approval_requests")


def _rename_away(db_session):
    db_session.rollback()
    for name in _AWAY:
        db_session.execute(text(f"ALTER TABLE {SCHEMA}.{name} RENAME TO {name}_away"))
    db_session.commit()
    return _AWAY


def _rename_back(db_session, names):
    db_session.rollback()
    for name in names:
        db_session.execute(text(f"ALTER TABLE {SCHEMA}.{name}_away RENAME TO {name}"))
    db_session.commit()


@pytest.mark.parametrize("name", sorted(STILL_ANSWERED))
def test_without_the_policy_table_the_rest_is_still_answered(
    client, db_session, people, name
):
    world = World(db_session, people, RolloutScheduleStatus.ACTIVE)
    method, url, body = STILL_ANSWERED[name]
    body = body(world) if callable(body) else body
    if name == "evaluate":
        headers = world.key
    elif name == "ruleset":
        headers = world.ruleset
    elif name == "rollback":
        headers = auth(people["superuser"])
    else:
        headers = auth(people["developer"])
    renamed = _rename_away(db_session)
    try:
        response = client.request(method, url(world), json=body, headers=headers)
    finally:
        _rename_back(db_session, renamed)
    # Answered as without approval: an active schedule's delete is its own 400.
    assert response.status_code < 500, (name, response.status_code, response.text)


#: A run that drops the approval tables has dropped ``flag_prerequisites``
#: first (``t2014_flag_prerequisites`` is undone before this revision, #2014),
#: and these read it.
READS_PREREQUISITES = {"evaluate", "flag list", "ruleset"}


@pytest.mark.regression
@pytest.mark.parametrize("name", sorted(STILL_ANSWERED))
def test_without_the_prerequisites_table_too_only_what_reads_it_stops_answering(
    client, db_session, people, name
):
    """With the three tables such a run drops gone, flag evaluation, the flag
    list and the ruleset answer 500, and the rest is answered as before: what
    the downgrade documents say the release still serving answers."""
    world = World(db_session, people, RolloutScheduleStatus.ACTIVE)
    method, url, body = STILL_ANSWERED[name]
    body = body(world) if callable(body) else body
    if name == "evaluate":
        headers = world.key
    elif name == "ruleset":
        headers = world.ruleset
    elif name == "rollback":
        headers = auth(people["superuser"])
    else:
        headers = auth(people["developer"])
    gone = (*_AWAY, "flag_prerequisites")
    db_session.rollback()
    for table in gone:
        db_session.execute(text(f"ALTER TABLE {SCHEMA}.{table} RENAME TO {table}_away"))
    db_session.commit()
    try:
        response = client.request(method, url(world), json=body, headers=headers)
    finally:
        _rename_back(db_session, gone)
    if name in READS_PREREQUISITES:
        assert response.status_code == 500, (name, response.status_code)
    else:
        assert response.status_code < 500, (name, response.status_code, response.text)
