"""The procedures the approvals guide gives, run end to end (#2013).

``docs/feature-flags/environments.md`` tells an operator four things to do in
a protected environment. Each is a sequence of calls no other test makes
whole (the pieces are tested alone in ``test_flag_approval_refusals.py``,
``test_flag_approval_requests.py`` and ``test_flag_environment_policy.py``):

* starting a rollout schedule in a protected production: a superuser turns
  approval off, the schedule is activated, approval is turned on again, and
  the schedule's time-based stage then advances by itself while a manual
  advance is still refused;
* a one-person install: a lone superuser's own request cannot be approved by
  that superuser, so approval is turned off for the change and on again;
* turning a flag off at once: the on and off routes refuse everyone, and a
  superuser's rollback to 0% turns it off with no request;
* a segment edit changes what a protected production serves, with no request,
  and so does it for a flag that requires a flag using the segment.

The real routes on Postgres, signed in with local tokens. The policy starts
as rows written through the model; every later change to it is the policy's
own ``PUT``.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from backend.app.api import deps
from backend.app.api import flag_approval_gate as gate
from backend.app.core.config import settings
from backend.app.main import app
from backend.app.models.audit_log import AuditLog
from backend.app.models.feature_flag import FeatureFlag, FeatureFlagStatus
from backend.app.models.flag_approval import FlagEnvironmentPolicy
from backend.app.models.flag_prerequisite import FlagPrerequisite
from backend.app.models.rollout_schedule import (
    RolloutSchedule,
    RolloutScheduleStatus,
    RolloutStage,
    RolloutStageStatus,
    TriggerType,
)
from backend.app.models.segment import Segment, SegmentKind, SegmentStatus
from backend.app.models.user import UserRole
from backend.tests.integration.api.test_flag_approval_refusals import (
    APPROVAL_REQUESTS,
    FLAGS,
    SAFETY,
    SCHEDULES,
    SCHEMA,
    _session_factory,
    auth,
    make_flag,
    make_user,
    protect,
    remove_what_the_test_created,
    requests_of,
    rules,
)
from backend.tests.integration.key_environments import environment_key

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

PREFIX = "fa2013x"
ENVIRONMENTS = "/api/v1/environments"
ACTIVE = FeatureFlagStatus.ACTIVE
INACTIVE = FeatureFlagStatus.INACTIVE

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
    db_session.rollback()
    db_session.query(Segment).filter(Segment.name.like(f"{PREFIX}%")).delete(
        synchronize_session=False
    )
    # A flag another flag requires cannot be deleted while the requirement is
    # stored, and the helper deletes the test's flags in one statement.
    flag_ids = [
        r.id
        for r in db_session.query(FeatureFlag.id).filter(
            FeatureFlag.key.like(f"{PREFIX}%")
        )
    ]
    if flag_ids:
        db_session.query(FlagPrerequisite).filter(
            FlagPrerequisite.feature_flag_id.in_(flag_ids)
        ).delete(synchronize_session=False)
    db_session.commit()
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
        "superuser": make_user(db_session, PREFIX, UserRole.VIEWER, superuser=True),
        "admin": make_user(db_session, PREFIX, UserRole.ADMIN),
        "developer": make_user(db_session, PREFIX, UserRole.DEVELOPER),
    }


# --- helpers ------------------------------------------------------------------


def _set_policy(client, user, environment, body):
    return client.put(f"{ENVIRONMENTS}/{environment}", json=body, headers=auth(user))


def _policy_entries(fresh):
    """The approval setting's audit entries, oldest first, as
    ``(before, after)``."""
    session = fresh()
    try:
        rows = (
            session.query(AuditLog)
            .filter(
                AuditLog.entity_type == "environment",
                AuditLog.action_type == "environment_policy_update",
            )
            .order_by(AuditLog.timestamp)
            .all()
        )
        return [(json.loads(r.old_value), json.loads(r.new_value)) for r in rows]
    finally:
        session.close()


def _stored(fresh, model, row_id):
    session = fresh()
    try:
        return session.get(model, row_id)
    finally:
        session.close()


def _tick(test_db):
    """One pass of the rollout scheduler, over this test's database."""
    from backend.app.core.rollout_scheduler import RolloutScheduler

    scheduler = RolloutScheduler(interval_minutes=1)
    scheduler._notification_service = MagicMock()
    with patch(
        "backend.app.core.rollout_scheduler.SessionLocal", _session_factory(test_db)
    ):
        return asyncio.run(scheduler.process_rollout_schedules())


ON = {"requires_approval": True, "approver_role": "ADMIN"}
OFF = {"requires_approval": False, "approver_role": "ADMIN"}


# --- starting a schedule in a protected production ------------------------------


def test_starting_a_schedule_in_a_protected_production_by_turning_approval_off_and_on(
    client, db_session, fresh, test_db, people
):
    """The guide's procedure, and what it promises of the schedule after it:
    its time-based stage advances by itself and a manual advance is refused.
    The stage is due by its stored start date, so nothing waits."""
    owner = people["developer"]
    flag = make_flag(db_session, PREFIX, owner, ACTIVE, 0)
    schedule = RolloutSchedule(
        name=f"{PREFIX} schedule",
        feature_flag_id=flag.id,
        status=RolloutScheduleStatus.DRAFT,
        max_percentage=100,
        min_stage_duration=0,
        owner_id=owner.id,
    )
    db_session.add(schedule)
    db_session.commit()
    due = RolloutStage(
        rollout_schedule_id=schedule.id,
        name="timed",
        stage_order=1,
        target_percentage=30,
        trigger_type=TriggerType.TIME_BASED,
        trigger_configuration={"duration": 24},
        start_date=datetime.now(timezone.utc) - timedelta(hours=2),
        status=RolloutStageStatus.PENDING,
    )
    by_hand = RolloutStage(
        rollout_schedule_id=schedule.id,
        name="by hand",
        stage_order=2,
        target_percentage=60,
        trigger_type=TriggerType.MANUAL,
        status=RolloutStageStatus.PENDING,
    )
    db_session.add_all([due, by_hand])
    db_session.commit()
    protect(db_session, "production")

    # Where production requires approval the schedule cannot be activated.
    refused = client.post(f"{SCHEDULES}/{schedule.id}/activate", headers=auth(owner))
    assert refused.status_code == 403, refused.text
    assert refused.json() == {"detail": gate.ROLLOUT_REFUSED}

    # A superuser turns approval off: 200, and the entry says before and after.
    off = _set_policy(
        client, people["superuser"], "production", {"requires_approval": False}
    )
    assert off.status_code == 200, off.text
    assert off.json()["requires_approval"] is False
    assert _policy_entries(fresh) == [(ON, OFF)]

    activated = client.post(f"{SCHEDULES}/{schedule.id}/activate", headers=auth(owner))
    assert activated.status_code == 200, activated.text

    on = _set_policy(
        client, people["superuser"], "production", {"requires_approval": True}
    )
    assert on.status_code == 200, on.text
    assert on.json()["requires_approval"] is True
    assert _policy_entries(fresh) == [(ON, OFF), (OFF, ON)]

    # The schedule is active, and its time-based stage advances by itself.
    assert (
        _stored(fresh, RolloutSchedule, schedule.id).status
        == RolloutScheduleStatus.ACTIVE
    )
    _tick(test_db)
    assert _stored(fresh, RolloutStage, due.id).status == RolloutStageStatus.IN_PROGRESS
    assert _stored(fresh, FeatureFlag, flag.id).rollout_percentage == 30
    assert requests_of(fresh, [flag.id]) == []

    # A manual stage cannot be completed while production requires approval.
    advanced = client.post(
        f"{SCHEDULES}/stages/{by_hand.id}/advance", headers=auth(owner)
    )
    assert advanced.status_code == 403, advanced.text
    assert advanced.json() == {"detail": gate.ROLLOUT_REFUSED}
    assert _stored(fresh, RolloutStage, by_hand.id).status == RolloutStageStatus.PENDING
    assert _stored(fresh, FeatureFlag, flag.id).rollout_percentage == 30
    assert requests_of(fresh, [flag.id]) == []


# --- a one-person install ---------------------------------------------------------


def test_a_one_person_install_turns_approval_off_for_the_change_and_on_again(
    client, db_session, fresh, people
):
    """A lone superuser cannot approve their own request: they turn approval
    off, make the change, cancel the request that waited, and turn approval
    on again, each audited."""
    su = people["superuser"]
    flag = make_flag(db_session, PREFIX, su, ACTIVE, 10)
    protect(db_session, "production")
    body = {"rollout_percentage": 40}

    held = client.put(
        f"{FLAGS}/{flag.id}/environments/production", json=body, headers=auth(su)
    )
    assert held.status_code == 202, held.text
    request = held.json()["approval_request"]
    assert request["status"] == "pending"

    own = client.post(f"{APPROVAL_REQUESTS}/{request['id']}/approve", headers=auth(su))
    assert own.status_code == 403, own.text
    assert own.json() == {"detail": gate.OWN_REQUEST_REFUSED}
    assert _stored(fresh, FeatureFlag, flag.id).rollout_percentage == 10

    off = _set_policy(client, su, "production", {"requires_approval": False})
    assert off.status_code == 200, off.text
    again = client.put(
        f"{FLAGS}/{flag.id}/environments/production", json=body, headers=auth(su)
    )
    assert again.status_code == 200, again.text
    assert _stored(fresh, FeatureFlag, flag.id).rollout_percentage == 40

    waiting = requests_of(fresh, [flag.id])
    assert [r.status for r in waiting] == ["pending"], "the request stays pending"
    cancelled = client.post(
        f"{APPROVAL_REQUESTS}/{request['id']}/cancel", headers=auth(su)
    )
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] == "cancelled"

    on = _set_policy(client, su, "production", {"requires_approval": True})
    assert on.status_code == 200, on.text
    assert _policy_entries(fresh) == [(ON, OFF), (OFF, ON)]
    assert [r.status for r in requests_of(fresh, [flag.id])] == ["cancelled"]


# --- turning a flag off at once ------------------------------------------------------


def test_a_superusers_rollback_to_zero_turns_a_flag_off_where_the_routes_refuse(
    client, db_session, fresh, people
):
    flag = make_flag(db_session, PREFIX, people["developer"], ACTIVE, 50)
    protect(db_session, "production")
    refused = gate.production_refusal_text(flag.id)

    for who in ("admin", "superuser"):
        response = client.post(
            f"{FLAGS}/{flag.id}/disable",
            json={"reason": "off at once"},
            headers=auth(people[who]),
        )
        assert response.status_code == 403, f"{who}: {response.text}"
        assert response.json() == {"detail": refused}
        stored = _stored(fresh, FeatureFlag, flag.id)
        assert (stored.status, stored.rollout_percentage) == (ACTIVE, 50)

    rollback = client.post(
        f"{SAFETY}/feature-flags/{flag.id}/rollback",
        params={"percentage": 0, "reason": "off at once"},
        headers=auth(people["superuser"]),
    )
    assert rollback.status_code == 200, rollback.text
    stored = _stored(fresh, FeatureFlag, flag.id)
    assert stored.status == INACTIVE, "the flag is off"
    assert requests_of(fresh, [flag.id]) == []


# --- segment edits ----------------------------------------------------------------------


def test_a_segment_edit_changes_what_a_protected_production_serves_with_no_request(
    client, db_session, fresh, people
):
    su = people["superuser"]
    in_the_us = rules("US")
    segment = Segment(
        name=f"{PREFIX} {uuid.uuid4().hex[:8]}",
        kind=SegmentKind.RULES.value,
        status=SegmentStatus.ACTIVE,
        rules=in_the_us,
        owner_id=su.id,
    )
    db_session.add(segment)
    db_session.commit()
    flag = make_flag(
        db_session,
        PREFIX,
        people["developer"],
        ACTIVE,
        0,
        {
            "groups": [
                {
                    "conditions": [
                        {
                            "attribute": "segment",
                            "operator": "in_segment",
                            "value": str(segment.id),
                        }
                    ]
                }
            ]
        },
    )
    # A flag that requires it (#2014), set before production is protected.
    dependent = make_flag(db_session, PREFIX, people["developer"], ACTIVE, 100)
    required = client.put(
        f"{FLAGS}/{dependent.id}/prerequisites",
        json={"prerequisites": [{"key": flag.key, "is": "on"}]},
        headers=auth(people["developer"]),
    )
    assert required.status_code == 200, required.text
    key = environment_key(db_session, su, "production")
    protect(db_session, "production")

    def served(which=flag):
        response = client.get(
            f"{FLAGS}/evaluate/{which.key}",
            params={"user_id": "user-1", "context": json.dumps({"country": "US"})},
            headers=key,
        )
        assert response.status_code == 200, response.text
        return response.json()["enabled"]

    assert served() is True
    assert served(dependent) is True
    edited = client.put(
        f"/api/v1/segments/{segment.id}",
        json={"rules": rules("CA")},
        headers=auth(su),
    )
    assert edited.status_code == 200, edited.text
    assert served() is False, "the segment's edit reached production"
    assert served(dependent) is False, "it reached the flag that requires that flag"
    assert requests_of(fresh, [flag.id, dependent.id]) == []


# --- an entry that cannot be written ------------------------------------------------

_REFUSE = f"{SCHEMA}.fa2013x_refuse"


@pytest.fixture
def refuse_audit_inserts(db_session):
    """Every insert into ``audit_logs`` raises, until lifted."""
    made = []

    def install():
        db_session.rollback()
        db_session.execute(
            text(
                f"CREATE OR REPLACE FUNCTION {_REFUSE}() RETURNS trigger "
                "LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'refused'; END $$"
            )
        )
        db_session.execute(
            text(
                f"CREATE TRIGGER fa2013x_refuse BEFORE INSERT ON {SCHEMA}.audit_logs "
                f"FOR EACH ROW EXECUTE FUNCTION {_REFUSE}()"
            )
        )
        db_session.commit()
        made.append(True)

    def lift():
        db_session.rollback()
        db_session.execute(
            text(f"DROP TRIGGER IF EXISTS fa2013x_refuse ON {SCHEMA}.audit_logs")
        )
        db_session.execute(text(f"DROP FUNCTION IF EXISTS {_REFUSE}()"))
        db_session.commit()
        made.clear()

    try:
        yield install, lift
    finally:
        if made:
            lift()


@pytest.mark.parametrize("step", ["file", "reject", "cancel"])
def test_a_request_filed_rejected_or_cancelled_with_its_entry_refused_changes_nothing(
    client, db_session, fresh, people, refuse_audit_inserts, step
):
    install, lift = refuse_audit_inserts
    developer, admin = people["developer"], people["admin"]
    flag = make_flag(db_session, PREFIX, developer, ACTIVE, 10)
    protect(db_session, "production")
    url = f"{FLAGS}/{flag.id}/environments/production"
    body = {"rollout_percentage": 40}
    waiting = None
    if step != "file":
        held = client.put(url, json=body, headers=auth(developer))
        assert held.status_code == 202, held.text
        waiting = held.json()["approval_request"]["id"]
    install()
    if step == "file":
        response = client.put(url, json=body, headers=auth(developer))
    elif step == "reject":
        response = client.post(
            f"{APPROVAL_REQUESTS}/{waiting}/reject",
            json={"comment": "no"},
            headers=auth(admin),
        )
    else:
        response = client.post(
            f"{APPROVAL_REQUESTS}/{waiting}/cancel", headers=auth(developer)
        )
    assert response.status_code == 500, response.text
    lift()
    statuses = [r.status for r in requests_of(fresh, [flag.id])]
    assert statuses == ([] if step == "file" else ["pending"]), statuses
    assert _stored(fresh, FeatureFlag, flag.id).rollout_percentage == 10
