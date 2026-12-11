"""What the alert hook tests stand on (#2217): flags, schedules, hooks, a
recording Slack and webhook, and the counts an alert must or must not move.

Every row is named with :data:`P`, and the ``cleanup`` fixture deletes them.
Tokens are made by the routes at run time; no token is written in a test.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from backend.app.api import deps
from backend.app.api.v1.endpoints.auth import create_local_access_token
from backend.app.core.config import settings
from backend.app.main import app
from backend.app.models.alert_hook import AlertHook
from backend.app.models.audit_log import AuditLog
from backend.app.models.feature_flag import FeatureFlag, FeatureFlagStatus
from backend.app.models.rollout_schedule import (
    RolloutSchedule,
    RolloutScheduleStatus,
    RolloutStage,
    RolloutStageStatus,
    TriggerType,
)
from backend.app.models.safety import SafetyRollbackRecord, SafetySettings
from backend.app.models.user import User, UserRole
from backend.app.services import notification_service, slack_notifier

SCHEMA = "test_experimentation"
P = "ah2217"
V1 = "/api/v1"
HOOKS = f"{V1}/safety/alert-hooks"
TOKEN_HEADER = "X-Controlvar-Alert-Token"
#: Made at run time: these users sign in with local tokens, never a password.
PASSWORD = uuid.uuid4().hex
NOT_RECOGNISED = b'{"detail":"The alert hook or its token was not recognised."}'
#: Headers two refusals may differ in: one per request, or the limiter's.
PER_REQUEST_HEADERS = ("x-request-id",)


def factory(test_db, **options):
    made = sessionmaker(bind=test_db, autoflush=False, **options)

    def open_session():
        session = made()
        session.execute(text(f"SET search_path TO {SCHEMA}"))
        return session

    return open_session


@pytest.fixture(autouse=True)
def local_auth(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_PROVIDER", "local")
    monkeypatch.setattr(settings, "ENVIRONMENT", "test")
    monkeypatch.setattr(settings, "CACHE_ENABLED", False)


@pytest.fixture
def fresh(test_db):
    return factory(test_db, expire_on_commit=False)


@pytest.fixture
def client(test_db):
    open_session = factory(test_db)

    def override_get_db():
        session = open_session()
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


def make_user(db_session, role: UserRole, *, superuser: bool = False) -> User:
    from backend.app.api.v1.endpoints.users import get_password_hash

    suffix = uuid.uuid4().hex[:8]
    user = User(
        username=f"{P}_{role.name.lower()}_{suffix}",
        email=f"{P}_{suffix}@example.com",
        full_name="Alert Hook User",
        hashed_password=get_password_hash(PASSWORD),
        is_active=True,
        is_superuser=superuser,
        role=role,
    )
    db_session.add(user)
    db_session.commit()
    return user


@pytest.fixture
def superuser(db_session):
    return make_user(db_session, UserRole.ADMIN, superuser=True)


def auth(user: User) -> Dict[str, str]:
    return {"Authorization": f"Bearer {create_local_access_token(user)}"}


@dataclass
class Recorded:
    """What the notifications sent: Slack messages and webhook events."""

    slack: List[Dict[str, Any]] = field(default_factory=list)
    webhook: List[Dict[str, Any]] = field(default_factory=list)


@pytest.fixture
def sent(monkeypatch) -> Recorded:
    """Slack and the webhook switched on, with transports that record."""
    recorded = Recorded()

    class RecordingWebClient:
        def __init__(self, token: str) -> None:
            self.token = token

        def chat_postMessage(self, **message: Any) -> None:
            recorded.slack.append(message)

    class Answer:
        status_code = 200

    def record_webhook(url: str, json: Any = None, timeout: Any = None) -> Answer:
        recorded.webhook.append(json)
        return Answer()

    monkeypatch.setattr(slack_notifier, "WebClient", RecordingWebClient)
    monkeypatch.setattr(slack_notifier, "SLACK_SDK_AVAILABLE", True)
    monkeypatch.setattr(settings, "SLACK_ENABLED", True)
    monkeypatch.setattr(settings, "SLACK_BOT_TOKEN", "recording")
    monkeypatch.setattr(
        settings, "NOTIFICATION_WEBHOOK_URL", "http://127.0.0.1:58809/recorded"
    )
    monkeypatch.setattr(notification_service.httpx, "post", record_webhook)
    return recorded


def set_switch(db_session, enabled: bool) -> None:
    row = db_session.query(SafetySettings).first()
    if row is None:
        row = SafetySettings(enable_automatic_rollbacks=enabled)
        db_session.add(row)
    else:
        row.enable_automatic_rollbacks = enabled
    db_session.commit()


@pytest.fixture
def switch(db_session):
    """Automatic rollbacks on for the test; the row is put back after."""
    row = db_session.query(SafetySettings).first()
    before = None if row is None else row.enable_automatic_rollbacks
    set_switch(db_session, True)
    yield lambda enabled: set_switch(db_session, enabled)
    db_session.rollback()
    row = db_session.query(SafetySettings).first()
    if before is None:
        db_session.query(SafetySettings).delete()
    else:
        row.enable_automatic_rollbacks = before
    db_session.commit()


#: ``make_flag``'s default for ``tags``: the column is not set, so it is SQL
#: NULL. ``tags=None`` stores JSON ``null``.
UNSET = object()


def make_flag(
    db_session,
    *,
    percentage: int = 50,
    status: FeatureFlagStatus = FeatureFlagStatus.ACTIVE,
    key: Optional[str] = None,
    tags: Any = UNSET,
) -> FeatureFlag:
    flag = FeatureFlag(
        key=key or f"{P}-{uuid.uuid4().hex[:10]}",
        name=f"{P} flag",
        status=status,
        rollout_percentage=percentage,
    )
    if tags is not UNSET:
        flag.tags = tags
    db_session.add(flag)
    db_session.commit()
    return flag


def make_schedule(
    db_session,
    flag: FeatureFlag,
    *,
    status: RolloutScheduleStatus = RolloutScheduleStatus.ACTIVE,
    next_target: int = 80,
) -> Tuple[RolloutSchedule, RolloutStage]:
    """A schedule with one manual stage still to run, to ``next_target``."""
    schedule = RolloutSchedule(
        name=f"{P} schedule {uuid.uuid4().hex[:6]}",
        feature_flag_id=flag.id,
        status=status,
    )
    db_session.add(schedule)
    db_session.flush()
    stage = RolloutStage(
        rollout_schedule_id=schedule.id,
        name="next",
        stage_order=1,
        target_percentage=next_target,
        status=RolloutStageStatus.PENDING,
        trigger_type=TriggerType.MANUAL,
        trigger_configuration={},
    )
    db_session.add(stage)
    db_session.commit()
    return schedule, stage


def create_hook(
    client: TestClient,
    user: User,
    flags: Sequence[FeatureFlag],
    *,
    percentage: int = 10,
    active: bool = True,
    name: Optional[str] = None,
    tags: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Create a hook through the route over *flags* by key and, with *tags*,
    by tag; its answer, token included."""
    body: Dict[str, Any] = {
        "name": name or f"{P} hook {uuid.uuid4().hex[:8]}",
        "flag_keys": [flag.key for flag in flags],
        "rollback_percentage": percentage,
        "is_active": active,
    }
    if tags is not None:
        body["tags"] = list(tags)
    response = client.post(HOOKS, json=body, headers=auth(user))
    assert response.status_code == 201, response.text
    return response.json()


def alert(alert_id: Optional[str] = None, status: str = "triggered", **extra) -> dict:
    return {
        "alert_id": alert_id or f"{P}-{uuid.uuid4().hex[:8]}",
        "status": status,
        **extra,
    }


def send(client: TestClient, hook: Dict[str, Any], body: Any, *, token=None, **kw):
    headers = {TOKEN_HEADER: hook["token"] if token is None else token}
    headers.update(kw.pop("headers", {}))
    return client.post(hook["url_path"], json=body, headers=headers, **kw)


@dataclass(frozen=True)
class State:
    """Everything an alert can change, for some flags."""

    flags: Tuple[Tuple[str, int], ...]
    schedules: Tuple[str, ...]
    records: int
    audit: int


def _word(status: Any) -> str:
    """A status as a lowercase word, enum member or stored text alike."""
    return str(getattr(status, "value", status)).lower()


def state(fresh, flag_ids: Iterable[Any]) -> State:
    ids = list(flag_ids)
    session = fresh()
    try:
        flags = tuple(
            (_word(f.status), f.rollout_percentage)
            for f in sorted(
                session.query(FeatureFlag).filter(FeatureFlag.id.in_(ids)),
                key=lambda f: str(f.id),
            )
        )
        schedules = tuple(
            _word(s.status)
            for s in session.query(RolloutSchedule)
            .filter(RolloutSchedule.feature_flag_id.in_(ids))
            .order_by(RolloutSchedule.id)
        )
        records = (
            session.query(SafetyRollbackRecord)
            .filter(SafetyRollbackRecord.feature_flag_id.in_(ids))
            .count()
        )
        audit = session.query(AuditLog).filter(AuditLog.entity_id.in_(ids)).count()
        return State(flags, schedules, records, audit)
    finally:
        session.close()


def records(fresh, flag_id) -> List[SafetyRollbackRecord]:
    session = fresh()
    try:
        return (
            session.query(SafetyRollbackRecord)
            .filter(SafetyRollbackRecord.feature_flag_id == flag_id)
            .all()
        )
    finally:
        session.close()


def entries(fresh, entity_id) -> List[AuditLog]:
    session = fresh()
    try:
        return (
            session.query(AuditLog)
            .filter(AuditLog.entity_id == entity_id)
            .order_by(AuditLog.timestamp)
            .all()
        )
    finally:
        session.close()


def hook_row(fresh, hook_id) -> Optional[AlertHook]:
    session = fresh()
    try:
        return session.get(AlertHook, uuid.UUID(str(hook_id)))
    finally:
        session.close()


@pytest.fixture(autouse=True)
def cleanup(db_session):
    """Delete what the test made: the other suites list flags and users."""
    yield
    s = db_session
    s.rollback()
    flag_ids = [
        r.id for r in s.query(FeatureFlag.id).filter(FeatureFlag.key.like(f"{P}-%"))
    ]
    hook_ids = [
        r.id for r in s.query(AlertHook.id).filter(AlertHook.name.like(f"{P}%"))
    ]
    s.query(SafetyRollbackRecord).filter(
        SafetyRollbackRecord.feature_flag_id.in_(flag_ids)
    ).delete(synchronize_session=False)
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
    s.query(AuditLog).filter(
        AuditLog.entity_id.in_(flag_ids + hook_ids) | AuditLog.user_email.like(f"{P}%")
    ).delete(synchronize_session=False)
    s.query(AlertHook).filter(AlertHook.id.in_(hook_ids)).delete(
        synchronize_session=False
    )
    s.query(FeatureFlag).filter(FeatureFlag.id.in_(flag_ids)).delete(
        synchronize_session=False
    )
    s.query(User).filter(User.username.like(f"{P}_%")).delete(synchronize_session=False)
    s.commit()


def refusals_match(first, second) -> None:
    """Two refusals answer the same: status, body bytes, and every header but
    the request id."""
    assert first.status_code == second.status_code == 401
    assert first.content == second.content == NOT_RECOGNISED

    def headers(response):
        return {
            k.lower(): v
            for k, v in response.headers.items()
            if k.lower() not in PER_REQUEST_HEADERS
            and not k.lower().startswith("x-ratelimit-")
        }

    assert headers(first) == headers(second)
    assert "www-authenticate" not in {k.lower() for k in first.headers}
