"""A rollback decides on the flag as the database holds it when it is locked.

``execute_rollback`` locks the flag row and decides from it whether to lower
the percentage, turn the flag off, or change nothing. The caller's session may
already hold that flag, read before another transaction changed it: the
safety monitor reads every ACTIVE flag at the start of its cycle and keeps
them while it checks each one. The lock re-reads the row, so the decision, the
record and the answer follow the committed values, not the copy the session
held. The flag's ACTIVE rollout schedules are re-read the same way.
"""

from __future__ import annotations

import asyncio
import uuid
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import text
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
from backend.app.models.user import UserRole
from backend.app.services.safety_service import SafetyService
from backend.tests.integration.api.route_helpers import (
    api_client,
    auth,
    local_sign_in,
    make_user,
)

pytestmark = [pytest.mark.integration, pytest.mark.regression]

PREFIX = "lockread-"
SCHEMA = "test_experimentation"
ACTIVE = FeatureFlagStatus.ACTIVE
INACTIVE = FeatureFlagStatus.INACTIVE
ARCHIVED = FeatureFlagStatus.ARCHIVED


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
    db_session.commit()


def _flag(db_session, rollout: int) -> FeatureFlag:
    row = FeatureFlag(
        key=f"{PREFIX}{uuid.uuid4().hex[:10]}",
        name="lock read",
        status=ACTIVE,
        rollout_percentage=rollout,
    )
    db_session.add(row)
    db_session.commit()
    db_session.refresh(row)
    return row


def _schedule(
    db_session, flag, status: RolloutScheduleStatus = RolloutScheduleStatus.ACTIVE
) -> RolloutSchedule:
    row = RolloutSchedule(
        name=f"{PREFIX}{uuid.uuid4().hex[:6]}",
        feature_flag_id=flag.id,
        status=status,
        max_percentage=100,
        min_stage_duration=0,
    )
    db_session.add(row)
    db_session.commit()
    db_session.refresh(row)
    return row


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
            ErrorLog(feature_flag_id=flag.id, error_type="crash", message=f"lock {i}")
        )
    db_session.commit()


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


def _stored(db_session, model, row_id):
    db_session.expire_all()
    return db_session.query(model).filter(model.id == row_id).one()


def _records(db_session, flag) -> list[SafetyRollbackRecord]:
    db_session.expire_all()
    return (
        db_session.query(SafetyRollbackRecord)
        .filter(SafetyRollbackRecord.feature_flag_id == flag.id)
        .all()
    )


def test_a_rollback_lowers_the_percentage_committed_after_the_session_read_the_flag(
    db_session, session_factory
):
    flag = _flag(db_session, rollout=5)
    schedule = _schedule(db_session, flag)

    session = session_factory()
    try:
        held = session.query(FeatureFlag).filter(FeatureFlag.id == flag.id).one()
        assert held.rollout_percentage == 5
        # A stage raises the flag in another transaction.
        _commit_elsewhere(session_factory, FeatureFlag, flag.id, rollout_percentage=80)

        result = SafetyService(session).execute_rollback(
            session, flag.id, reason="lock read", target_percentage=10
        )
    finally:
        session.close()

    assert result.success is True, result.message
    assert (result.previous_percentage, result.new_percentage) == (80, 10)
    assert result.details["paused_schedules"] == [str(schedule.id)]
    stored = _stored(db_session, FeatureFlag, flag.id)
    assert (stored.status, stored.rollout_percentage) == (ACTIVE, 10)
    assert (
        _stored(db_session, RolloutSchedule, schedule.id).status
        == RolloutScheduleStatus.PAUSED
    )
    (record,) = _records(db_session, flag)
    assert (record.previous_percentage, record.target_percentage) == (80, 10)


@pytest.mark.parametrize(
    ("committed", "target", "success", "message", "stored", "recorded"),
    [
        (
            {"rollout_percentage": 5},
            10,
            False,
            "is already at 5% (target 10%)",
            (ACTIVE, 5),
            None,
        ),
        (
            {"rollout_percentage": 5},
            0,
            True,
            "rolled back from 5% to 0%",
            (INACTIVE, 0),
            5,
        ),
        ({"status": INACTIVE}, 10, False, "is already off", (INACTIVE, 90), None),
        ({"status": INACTIVE}, 0, False, "is already off", (INACTIVE, 90), None),
        ({"status": ARCHIVED}, 10, False, "is archived", (ARCHIVED, 90), None),
        ({"status": ARCHIVED}, 0, False, "is archived", (ARCHIVED, 90), None),
    ],
    ids=[
        "lowered-target-10",
        "lowered-target-0",
        "off-target-10",
        "off-target-0",
        "archived-target-10",
        "archived-target-0",
    ],
)
def test_a_rollback_decides_on_the_flag_committed_after_the_session_read_it(
    db_session, session_factory, committed, target, success, message, stored, recorded
):
    flag = _flag(db_session, rollout=90)

    session = session_factory()
    try:
        held = session.query(FeatureFlag).filter(FeatureFlag.id == flag.id).one()
        assert (held.status, held.rollout_percentage) == (ACTIVE, 90)
        _commit_elsewhere(session_factory, FeatureFlag, flag.id, **committed)

        result = SafetyService(session).execute_rollback(
            session, flag.id, reason="lock read", target_percentage=target
        )
    finally:
        session.close()

    assert result.success is success, result.message
    assert message in result.message
    row = _stored(db_session, FeatureFlag, flag.id)
    assert (row.status, row.rollout_percentage) == stored
    records = _records(db_session, flag)
    if recorded is None:
        assert records == []
    else:
        (record,) = records
        assert (record.previous_percentage, record.target_percentage) == (
            recorded,
            target,
        )


def test_a_rollback_pauses_a_schedule_resumed_after_the_session_read_it(
    db_session, session_factory
):
    flag = _flag(db_session, rollout=50)
    schedule = _schedule(db_session, flag, status=RolloutScheduleStatus.PAUSED)

    session = session_factory()
    try:
        held = (
            session.query(RolloutSchedule)
            .filter(RolloutSchedule.id == schedule.id)
            .one()
        )
        assert held.status == RolloutScheduleStatus.PAUSED
        # Someone resumes the schedule in another transaction.
        _commit_elsewhere(
            session_factory,
            RolloutSchedule,
            schedule.id,
            status=RolloutScheduleStatus.ACTIVE,
        )

        result = SafetyService(session).execute_rollback(
            session, flag.id, reason="lock read", target_percentage=10
        )
    finally:
        session.close()

    assert result.success is True, result.message
    assert result.details["paused_schedules"] == [str(schedule.id)]
    assert (
        _stored(db_session, RolloutSchedule, schedule.id).status
        == RolloutScheduleStatus.PAUSED
    )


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
def test_the_safety_monitor_decides_on_the_flag_committed_after_its_cycle_read_it(
    db_session, session_factory, committed, target, stored
):
    from backend.app.core.safety_scheduler import SafetyScheduler

    flag = _flag(db_session, rollout=90)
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

    row = _stored(db_session, FeatureFlag, flag.id)
    assert (row.status, row.rollout_percentage) == stored
    assert _records(db_session, flag) == []
    notifications.notify_safety_rollback.assert_not_called()


def test_the_rollback_route_lowers_the_percentage_committed_after_it_read_the_flag(
    db_session, session_factory, monkeypatch
):
    """Pins the route's answer; this case is not red without the re-read.

    The route reads the flag first (404 for an unknown id) and keeps no
    reference to it, so CPython frees the unreferenced object, the session's
    identity map drops it, and the lock reads a fresh row even without
    ``populate_existing``. The cases above are the ones that fail without it.
    """
    local_sign_in(monkeypatch)
    admin = make_user(db_session, UserRole.ADMIN, superuser=True, tag="lockread")
    flag = _flag(db_session, rollout=5)
    schedule = _schedule(db_session, flag)

    read_flag = SafetyService._require_flag
    held = []

    def read_then_raise(self, feature_flag_id):
        row = read_flag(self, feature_flag_id)
        held.append(row.rollout_percentage)
        # A stage raises the flag in another transaction after the route read it.
        _commit_elsewhere(
            session_factory, FeatureFlag, feature_flag_id, rollout_percentage=80
        )
        return row

    monkeypatch.setattr(SafetyService, "_require_flag", read_then_raise)
    with api_client(db_session) as client:
        resp = client.post(
            f"/api/v1/safety/feature-flags/{flag.id}/rollback",
            params={"percentage": 10, "reason": "lock read"},
            headers=auth(admin),
        )

    assert held == [5]
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["success"] is True, body["message"]
    assert (body["previous_percentage"], body["new_percentage"]) == (80, 10)
    assert body["details"]["paused_schedules"] == [str(schedule.id)]
    stored = _stored(db_session, FeatureFlag, flag.id)
    assert (stored.status, stored.rollout_percentage) == (ACTIVE, 10)
    (record,) = _records(db_session, flag)
    assert (record.previous_percentage, record.target_percentage) == (80, 10)
    assert record.executed_by_user_id == admin.id
