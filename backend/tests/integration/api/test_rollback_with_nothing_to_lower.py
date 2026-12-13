"""A rollback with nothing to lower still pauses the flag's rollout schedules.

A safety rollback that finds nothing to change (the flag is archived or
already off, or, for a target above 0, its global percentage is already at or
below the target) answers ``success: false``, keeps no rollback record and
leaves the flag row as it is. Each ACTIVE rollout schedule of the flag is still
paused, so a later stage cannot raise the flag, with one
``feature_flag_update`` audit entry on the flag naming the paused schedules.
With no ACTIVE schedule the answer is the one it always was and nothing is
written.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from contextlib import contextmanager
from typing import Optional
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import event, text
from sqlalchemy.orm import sessionmaker

from backend.app.models.audit_log import AuditLog
from backend.app.models.feature_flag import FeatureFlag, FeatureFlagStatus
from backend.app.models.metrics.metric import ErrorLog, MetricType, RawMetric
from backend.app.models.rollout_schedule import RolloutSchedule, RolloutScheduleStatus
from backend.app.models.safety import (
    FeatureFlagSafetyConfig,
    SafetyRollbackRecord,
    SafetySettings,
)
from backend.app.models.user import User, UserRole
from backend.app.services.safety_service import SafetyService
from backend.tests.integration.api.route_helpers import (
    api_client,
    auth,
    local_sign_in,
    make_user,
)

pytestmark = [pytest.mark.integration]

PREFIX = "nolower-"
TAG = "nolower"
SCHEMA = "test_experimentation"
REASON = "Checkout errors"
SAFETY_MONITOR = "system:safety-monitor"
ACTIVE = FeatureFlagStatus.ACTIVE
INACTIVE = FeatureFlagStatus.INACTIVE
ARCHIVED = FeatureFlagStatus.ARCHIVED
S = RolloutScheduleStatus

#: (status, rollout, target, what the answer says after the flag's key)
NOTHING_TO_LOWER = [
    pytest.param(
        ACTIVE,
        5,
        10,
        "is already at 5% (target 10%); no rollback needed",
        id="at-or-below",
    ),
    pytest.param(INACTIVE, 50, 0, "is already off; nothing to roll back", id="off"),
    pytest.param(ARCHIVED, 50, 0, "is archived; nothing to roll back", id="archived"),
]


@pytest.fixture
def session_factory(db_session):
    """Sessions configured as ``backend.app.db.session.SessionLocal`` is."""
    factory = sessionmaker(
        bind=db_session.get_bind(), autocommit=False, autoflush=False
    )

    def make():
        session = factory()
        session.execute(text(f"SET search_path TO {SCHEMA}"))
        return session

    return make


@pytest.fixture
def admin(db_session, monkeypatch):
    """A superuser signed in with a real local token."""
    local_sign_in(monkeypatch)
    return make_user(db_session, UserRole.ADMIN, superuser=True, tag=TAG)


@pytest.fixture
def automatic_rollbacks(db_session):
    """Global automatic rollbacks on for the test, restored afterwards."""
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


@pytest.fixture(autouse=True)
def _remove_what_the_test_created(db_session):
    yield
    db_session.rollback()
    flag_ids = [
        row.id
        for row in db_session.query(FeatureFlag.id).filter(
            FeatureFlag.key.like(f"{PREFIX}%")
        )
    ]
    if flag_ids:
        for model in (
            RolloutSchedule,
            SafetyRollbackRecord,
            FeatureFlagSafetyConfig,
            ErrorLog,
            RawMetric,
        ):
            db_session.query(model).filter(model.feature_flag_id.in_(flag_ids)).delete(
                synchronize_session=False
            )
        db_session.query(AuditLog).filter(AuditLog.entity_id.in_(flag_ids)).delete(
            synchronize_session=False
        )
        db_session.query(FeatureFlag).filter(FeatureFlag.id.in_(flag_ids)).delete(
            synchronize_session=False
        )
    db_session.query(User).filter(User.username.like(f"{TAG}_%")).delete(
        synchronize_session=False
    )
    db_session.commit()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _flag(db_session, status: FeatureFlagStatus, rollout: int) -> FeatureFlag:
    row = FeatureFlag(
        key=f"{PREFIX}{uuid.uuid4().hex[:10]}",
        name="nothing to lower",
        status=status,
        rollout_percentage=rollout,
    )
    db_session.add(row)
    db_session.commit()
    db_session.refresh(row)
    return row


def _schedule(
    db_session,
    flag,
    status: RolloutScheduleStatus = S.ACTIVE,
    schedule_id: Optional[uuid.UUID] = None,
) -> RolloutSchedule:
    row = RolloutSchedule(
        name=f"{PREFIX}{uuid.uuid4().hex[:6]}",
        feature_flag_id=flag.id,
        status=status,
        max_percentage=100,
        min_stage_duration=0,
    )
    if schedule_id is not None:
        row.id = schedule_id
    db_session.add(row)
    db_session.commit()
    db_session.refresh(row)
    return row


def _status(db_session, schedule) -> RolloutScheduleStatus:
    db_session.expire_all()
    return db_session.get(RolloutSchedule, schedule.id).status


def _stored(db_session, flag) -> FeatureFlag:
    db_session.expire_all()
    return db_session.get(FeatureFlag, flag.id)


def _records(db_session, flag) -> list:
    db_session.expire_all()
    return (
        db_session.query(SafetyRollbackRecord)
        .filter(SafetyRollbackRecord.feature_flag_id == flag.id)
        .all()
    )


def _entries(db_session, flag) -> list:
    db_session.expire_all()
    return (
        db_session.query(AuditLog)
        .filter(AuditLog.entity_id == flag.id)
        .order_by(AuditLog.timestamp)
        .all()
    )


def _rollback(client, admin, flag, target: int):
    return client.post(
        f"/api/v1/safety/feature-flags/{flag.id}/rollback",
        params={"percentage": target, "reason": REASON},
        headers=auth(admin),
    )


def _commit_elsewhere(session_factory, model, row_id, **values) -> None:
    """Another transaction writes *values* to the row and commits."""
    session = session_factory()
    try:
        session.query(model).filter(model.id == row_id).update(
            values, synchronize_session=False
        )
        session.commit()
    finally:
        session.close()


def _unhealthy(db_session, flag, rollback_percentage: int) -> None:
    """A safety config on the flag and a 20% error rate in the window."""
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
            rollback_percentage=rollback_percentage,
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
            ErrorLog(feature_flag_id=flag.id, error_type="crash", message=f"err {i}")
        )
    db_session.commit()


@contextmanager
def _refuse_audit_entries(db_session, entity_id):
    """Every insert into ``audit_logs`` for *entity_id* raises; the trigger is
    dropped in a ``finally``, however the test ends."""
    db_session.execute(
        text(
            f"CREATE OR REPLACE FUNCTION {SCHEMA}.nolower_refuse_audit() "
            "RETURNS trigger LANGUAGE plpgsql AS "
            "$$ BEGIN RAISE EXCEPTION 'nolower refused'; END $$"
        )
    )
    db_session.execute(
        text(
            f"CREATE TRIGGER nolower_refuse_audit BEFORE INSERT ON {SCHEMA}.audit_logs "
            f"FOR EACH ROW WHEN (NEW.entity_id = '{entity_id}'::uuid) "
            f"EXECUTE FUNCTION {SCHEMA}.nolower_refuse_audit()"
        )
    )
    db_session.commit()
    try:
        yield
    finally:
        db_session.rollback()
        db_session.execute(
            text(f"DROP TRIGGER IF EXISTS nolower_refuse_audit ON {SCHEMA}.audit_logs")
        )
        db_session.execute(
            text(f"DROP FUNCTION IF EXISTS {SCHEMA}.nolower_refuse_audit()")
        )
        db_session.commit()


# ---------------------------------------------------------------------------
# The rollback route: the active schedules are paused, with one entry
# ---------------------------------------------------------------------------


@pytest.mark.regression
@pytest.mark.parametrize(("status", "rollout", "target", "why"), NOTHING_TO_LOWER)
def test_a_rollback_with_nothing_to_lower_pauses_the_active_schedule(
    db_session, admin, status, rollout, target, why
):
    flag = _flag(db_session, status, rollout)
    schedule = _schedule(db_session, flag)
    updated_at = _stored(db_session, flag).updated_at

    with api_client(db_session) as client:
        resp = _rollback(client, admin, flag, target)

    assert _status(db_session, schedule) == S.PAUSED
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["success"] is False, body
    assert body["message"] == (
        f"Feature flag '{flag.key}' {why}. Its active rollout schedule is now paused."
    )
    assert body["previous_percentage"] == body["new_percentage"] == rollout
    assert body["rollback_record_id"] is None
    assert body["details"] == {
        "reason": REASON,
        "paused_schedules": [str(schedule.id)],
    }
    assert _records(db_session, flag) == []
    (entry,) = _entries(db_session, flag)
    assert entry.action_type == "feature_flag_update"
    assert (entry.user_id, entry.user_email) == (admin.id, admin.email)
    assert entry.reason == f"rollout schedule paused: {REASON}"
    assert entry.old_value is None
    assert json.loads(entry.new_value) == {"paused_schedules": [str(schedule.id)]}
    stored = _stored(db_session, flag)
    assert (stored.status, stored.rollout_percentage) == (status, rollout)
    assert stored.updated_at == updated_at


@pytest.mark.regression
def test_every_active_schedule_is_paused_and_named_in_id_order(db_session, admin):
    flag = _flag(db_session, ACTIVE, 5)
    low, high = sorted([uuid.uuid4(), uuid.uuid4()])
    # The larger id goes in first, so only the query's order puts it second.
    second = _schedule(db_session, flag, schedule_id=high)
    first = _schedule(db_session, flag, schedule_id=low)
    left_alone = _schedule(db_session, flag, status=S.DRAFT)

    with api_client(db_session) as client:
        resp = _rollback(client, admin, flag, 10)

    assert (_status(db_session, first), _status(db_session, second)) == (
        S.PAUSED,
        S.PAUSED,
    )
    assert _status(db_session, left_alone) == S.DRAFT
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["success"] is False, body
    assert body["message"] == (
        f"Feature flag '{flag.key}' is already at 5% (target 10%); no rollback "
        "needed. Its 2 active rollout schedules are now paused."
    )
    ids = [str(low), str(high)]
    assert body["details"] == {"reason": REASON, "paused_schedules": ids}
    (entry,) = _entries(db_session, flag)
    assert json.loads(entry.new_value) == {"paused_schedules": ids}
    assert _records(db_session, flag) == []


# ---------------------------------------------------------------------------
# No ACTIVE schedule: the answer is unchanged and nothing commits
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("others", ["none", "not-active"])
@pytest.mark.parametrize(("status", "rollout", "target", "why"), NOTHING_TO_LOWER)
def test_with_no_active_schedule_nothing_is_written(
    db_session, session_factory, status, rollout, target, why, others
):
    flag = _flag(db_session, status, rollout)
    kept = (
        [S.DRAFT, S.PAUSED, S.COMPLETED, S.CANCELLED] if others == "not-active" else []
    )
    schedules = [_schedule(db_session, flag, status=s) for s in kept]

    session = session_factory()
    commits = []

    def count(s):
        # A savepoint's release also fires after_commit; it is not a commit.
        if not s.in_nested_transaction():
            commits.append(1)

    event.listen(session, "after_commit", count)
    try:
        result = SafetyService(session).execute_rollback(
            session, flag.id, reason=REASON, target_percentage=target
        )
    finally:
        session.close()

    assert [_status(db_session, s) for s in schedules] == kept
    assert len(commits) == 0
    assert result.success is False
    assert result.message == f"Feature flag '{flag.key}' {why}"
    assert result.details is None
    assert result.rollback_record_id is None
    assert result.previous_percentage == result.new_percentage == rollout
    assert _entries(db_session, flag) == []
    assert _records(db_session, flag) == []


def test_the_route_answers_as_before_with_no_active_schedule(db_session, admin):
    flag = _flag(db_session, INACTIVE, 50)
    schedule = _schedule(db_session, flag, status=S.PAUSED)

    with api_client(db_session) as client:
        resp = _rollback(client, admin, flag, 0)

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["success"] is False, body
    assert (
        body["message"]
        == f"Feature flag '{flag.key}' is already off; nothing to roll back"
    )
    assert body["details"] is None
    assert body["rollback_record_id"] is None
    assert body["previous_percentage"] == body["new_percentage"] == 50
    assert _status(db_session, schedule) == S.PAUSED
    assert _entries(db_session, flag) == []
    assert _records(db_session, flag) == []


# ---------------------------------------------------------------------------
# The decision is taken under the flag's lock
# ---------------------------------------------------------------------------


def test_a_flag_raised_after_the_route_read_it_is_rolled_back_not_only_paused(
    db_session, admin, session_factory, monkeypatch
):
    flag = _flag(db_session, ACTIVE, 5)
    schedule = _schedule(db_session, flag)

    read_flag = SafetyService._require_flag
    held = []

    def read_then_raise(self, feature_flag_id):
        row = read_flag(self, feature_flag_id)
        # Keep the row itself, so the route's session still holds it at 5%.
        held.append((row, row.rollout_percentage))
        # A stage raises the flag in another transaction after the route read it.
        _commit_elsewhere(
            session_factory, FeatureFlag, feature_flag_id, rollout_percentage=80
        )
        return row

    monkeypatch.setattr(SafetyService, "_require_flag", read_then_raise)
    with api_client(db_session) as client:
        resp = _rollback(client, admin, flag, 10)

    assert [percentage for _, percentage in held] == [5]
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["success"] is True, body["message"]
    assert (body["previous_percentage"], body["new_percentage"]) == (80, 10)
    assert body["details"]["paused_schedules"] == [str(schedule.id)]
    assert _status(db_session, schedule) == S.PAUSED
    stored = _stored(db_session, flag)
    assert (stored.status, stored.rollout_percentage) == (ACTIVE, 10)
    (record,) = _records(db_session, flag)
    assert (record.previous_percentage, record.target_percentage) == (80, 10)
    assert [e.action_type for e in _entries(db_session, flag)] == ["safety_rollback"]


# ---------------------------------------------------------------------------
# Failures
# ---------------------------------------------------------------------------


def test_a_failed_entry_keeps_the_pause(db_session, admin, caplog):
    flag = _flag(db_session, INACTIVE, 50)
    schedule = _schedule(db_session, flag)
    caplog.set_level(logging.INFO)

    with _refuse_audit_entries(db_session, flag.id):
        with api_client(db_session) as client:
            resp = _rollback(client, admin, flag, 0)

    assert _status(db_session, schedule) == S.PAUSED
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["success"] is False, body
    assert body["details"]["paused_schedules"] == [str(schedule.id)]
    assert _entries(db_session, flag) == []
    assert _records(db_session, flag) == []
    errors = [
        r.getMessage()
        for r in caplog.records
        if r.levelno >= logging.ERROR
        and r.getMessage().startswith("Failed to create audit log")
    ]
    assert len(errors) == 1, errors


def test_a_failure_after_the_pause_writes_nothing(
    db_session, session_factory, monkeypatch
):
    flag = _flag(db_session, INACTIVE, 50)
    schedule = _schedule(db_session, flag)

    def fail(*args, **kwargs):
        raise RuntimeError("no actor")

    monkeypatch.setattr(SafetyService, "_rollback_actor", staticmethod(fail))
    session = session_factory()
    try:
        result = SafetyService(session).execute_rollback(
            session, flag.id, reason=REASON, target_percentage=0
        )
    finally:
        session.close()

    assert _status(db_session, schedule) == S.ACTIVE
    assert result.success is False
    assert result.message.startswith("Rollback failed")
    assert _entries(db_session, flag) == []
    assert _records(db_session, flag) == []


# ---------------------------------------------------------------------------
# The safety monitor, when the flag changed after its cycle read it
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("automatic_rollbacks")
@pytest.mark.parametrize(
    ("committed", "target", "stored"),
    [
        ({"rollout_percentage": 5}, 10, (ACTIVE, 5)),
        ({"status": INACTIVE}, 0, (INACTIVE, 90)),
        ({"status": ARCHIVED}, 0, (ARCHIVED, 90)),
    ],
    ids=["lowered", "turned-off", "archived"],
)
def test_the_safety_monitor_pauses_a_flag_changed_after_its_cycle_read_it(
    db_session, session_factory, committed, target, stored
):
    from backend.app.core.safety_scheduler import SafetyScheduler

    flag = _flag(db_session, ACTIVE, 90)
    schedule = _schedule(db_session, flag)
    _unhealthy(db_session, flag, rollback_percentage=target)
    check = SafetyService.check_feature_flag_safety

    async def check_then_change(self, feature_flag_id):
        result = await check(self, feature_flag_id)
        if feature_flag_id == flag.id:
            # A person changes the flag after the cycle read it.
            _commit_elsewhere(session_factory, FeatureFlag, flag.id, **committed)
        return result

    scheduler = SafetyScheduler(interval_minutes=1)
    notifications = MagicMock()
    with (
        patch("backend.app.core.safety_scheduler.SessionLocal", session_factory),
        patch.object(SafetyService, "check_feature_flag_safety", check_then_change),
        patch.object(scheduler, "_notification_service", notifications),
    ):
        asyncio.run(scheduler.check_feature_flags_safety())

    assert _status(db_session, schedule) == S.PAUSED
    (entry,) = _entries(db_session, flag)
    assert entry.action_type == "feature_flag_update"
    assert (entry.user_id, entry.user_email) == (None, SAFETY_MONITOR)
    assert entry.reason.startswith(
        "rollout schedule paused: Automatic rollback due to error_rate "
    )
    assert json.loads(entry.new_value) == {"paused_schedules": [str(schedule.id)]}
    assert _records(db_session, flag) == []
    notifications.notify_safety_rollback.assert_not_called()
    row = _stored(db_session, flag)
    assert (row.status, row.rollout_percentage) == stored
