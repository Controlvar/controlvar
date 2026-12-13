"""The rollout scheduler checks each rollout schedule's guardrails (#2218, beta).

Real rows on PostgreSQL through the real tick
(``RolloutScheduler.process_rollout_schedules``), with the real
``NotificationService`` and ``SlackNotifier`` sending through a recording
Slack client and webhook. Each flag, schedule, stage and guardrail is written
as rows; evaluations are written as ``flag_evaluation`` rows shaped as a
production evaluation writes them (``test_metrics_service.py`` pins that
shape), and conversions as events.

What is held, each with the defect that fails it:

* a planted conversion harm (5% off, 4% on) rolls the flag back to its safety
  configuration's percentage and pauses the schedule; the rollback record
  and its entry name the guardrail and the rollout scheduler; one Slack
  message, a ``guardrail_breached`` and a ``safety_rollback`` event with
  ``source`` (the percentage set directly: ``ACTIVE != PAUSED``);
* with nothing to lower the schedule is still paused, with the guardrail's
  own entry, and with automatic rollbacks off it is paused and the flag
  kept (relying on the rollback's own pause: the guardrail ``failed`` and
  the rollback's entry ``rollout schedule paused:`` in place of its own;
  the rollback called anyway: the flag lowered);
* while Production requires approval the rollback and the pause still go
  ahead at once, and no approval request is filed (the act refused while
  approval is required: the flag kept at 20%, the schedule active);
* an alert hook (#2217) acting on a flag whose schedule has a guardrail: the
  next tick leaves the flag the alert rolled back where it is, and with
  automatic rollbacks off the alert pauses that schedule and it stays paused
  (the tick resuming it: ``20 != 5``; the alert's pause skipping a schedule
  with a guardrail: ``'unchanged' != 'paused'``);
* the rollback runs in its own transaction: one schedule rolled back and
  another advanced in the same tick, under a 2 s lock timeout (a second
  session inside the tick: ``LockNotAvailable``); a guardrail whose act
  raises leaves the one checked before it as it was written (one transaction
  for both: lost);
* a crash after the rollback and before the mark is reconciled at the next
  tick, and a re-activated schedule rolls nothing back twice (no reconcile:
  ``2 != 1``); two breached guardrails of one schedule make one rollback;
* a schedule paused while it is checked is not acted on (the status not read
  again under the lock: the flag lowered); a held flag lock ends ``failed``
  and the tick still starts another schedule's due stage (no lock timeout:
  the tick waits); a pass that raises still leaves the stages processed;
* a rollback that fails and then succeeds is announced when it succeeds
  (announcing on the episode alone: ``0 != 1``); four ticks of one breach
  act and alert once (no claim: ``4 != 1``);
* a metric-based stage moves only on a check of this tick, on its own
  stage, with no breach: count-only evaluations, no guardrail, too few
  users and a stale check each hold it for three ticks (``state !=
  breached`` taken as passing; ``all([])``; ``checked_at`` a second before
  the tick); with no breach a pending one starts and an in-progress one
  completes;
* on and off are what each user was served: users moved by a 10% -> 50%
  advance count in the new stage, users a targeting rule matched are not
  compared, and an A/A in which they convert differently reads no breach
  (on and off from the current percentage; rule-matched users counted);
* a revenue guardrail stored by SQL with ``roll_back`` reads ``check_failed``
  and changes nothing (the stored-type guard removed: the flag lowered);
* ``reading`` has exactly its keys for each reason, ``checked_at`` is the
  tick's own time, the pass stops at its budget, and the window and the
  reconcile read the same rows in UTC, Europe/Berlin and America/Los_Angeles.

The database is shared with other tests, so each test reads only the rows it
made, and the tick is narrowed to them.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from backend.app.core.config import settings
from backend.app.core.rollout_scheduler import RolloutScheduler
from backend.app.models.audit_log import AuditLog
from backend.app.models.feature_flag import FeatureFlag, FeatureFlagStatus
from backend.app.models.flag_approval import FlagApprovalRequest, FlagEnvironmentPolicy
from backend.app.models.guardrail import Guardrail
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
from backend.app.services import alert_hook_service
from backend.app.services import rollout_guardrails as rg
from backend.app.services import slack_notifier as slack_module
from backend.app.services.notification_service import NotificationService

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

PREFIX = "rg2218t-"
SCHEMA = "test_experimentation"
SCHEDULER = "system:rollout-scheduler"
READING_KEYS = {
    "margin",
    "control_users",
    "control_mean",
    "control_largest_user_share",
    "newest_event_at",
    "treatments",
}
TREATMENT_KEYS = {
    "variant_name",
    "users",
    "mean",
    "difference",
    "lower",
    "upper",
    "relative_difference_percent",
    "breached",
    "largest_user_share",
}


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    monkeypatch.setattr(settings, "CACHE_ENABLED", False)


def _factory(db_session, *, zone: Optional[str] = None, lock_timeout=None):
    """Sessions on the test database. With *zone* or *lock_timeout* every
    connection is opened with that setting (a ``SET`` in a transaction would
    be undone by the first rollback, and the test engine opens a new
    connection after each transaction)."""
    bind = db_session.get_bind()
    if zone is not None or lock_timeout is not None:
        options = [f"-c search_path={SCHEMA}"]
        if zone is not None:
            options.append(f"-c timezone={zone}")
        if lock_timeout is not None:
            options.append(f"-c lock_timeout={lock_timeout}")
        bind = create_engine(
            bind.url.render_as_string(hide_password=False),
            poolclass=NullPool,
            connect_args={"options": " ".join(options)},
        )
    factory = sessionmaker(bind=bind, autoflush=False)

    def session():
        s = factory()
        s.execute(text(f"SET search_path TO {SCHEMA}"))
        return s

    return session


@pytest.fixture
def sessions(db_session):
    return _factory(db_session)


@pytest.fixture(autouse=True)
def _remove_what_the_tests_made(db_session):
    yield
    session = _factory(db_session)()
    try:
        ids = [
            row[0]
            for row in session.execute(
                text("SELECT id FROM feature_flags WHERE key LIKE :p"),
                {"p": f"{PREFIX}%"},
            )
        ]
        session.execute(
            text("DELETE FROM events WHERE user_id LIKE :p"), {"p": f"{PREFIX}%"}
        )
        if ids:
            session.execute(
                text("DELETE FROM audit_logs WHERE entity_id = ANY(:ids)"),
                {"ids": ids},
            )
            session.execute(
                text("DELETE FROM feature_flags WHERE id = ANY(:ids)"), {"ids": ids}
            )
        session.commit()
    finally:
        session.close()


@pytest.fixture
def automatic_rollbacks(db_session):
    """Set the global switch for one test; put it back after."""
    session = _factory(db_session)()
    row = session.query(SafetySettings).first()
    created = row is None
    before = None if created else row.enable_automatic_rollbacks
    session.close()

    def set_switch(on: bool) -> None:
        s = _factory(db_session)()
        try:
            current = s.query(SafetySettings).first()
            if current is None:
                current = SafetySettings(enable_automatic_rollbacks=on)
                s.add(current)
            current.enable_automatic_rollbacks = on
            s.commit()
        finally:
            s.close()

    yield set_switch
    s = _factory(db_session)()
    try:
        current = s.query(SafetySettings).first()
        if created and current is not None:
            s.delete(current)
        elif current is not None:
            current.enable_automatic_rollbacks = before
        s.commit()
    finally:
        s.close()


@pytest.fixture
def production_requires_approval(db_session):
    """Production requires approval for flag changes (the policy row written
    directly); the row as it was is put back after."""
    session = _factory(db_session)()
    try:
        row = (
            session.query(FlagEnvironmentPolicy)
            .filter(FlagEnvironmentPolicy.environment == "production")
            .one_or_none()
        )
        created = row is None
        before = None if created else (row.requires_approval, row.approver_role)
        if created:
            row = FlagEnvironmentPolicy(environment="production")
            session.add(row)
        row.requires_approval = True
        row.approver_role = "ADMIN"
        session.commit()
    finally:
        session.close()
    yield
    session = _factory(db_session)()
    try:
        row = (
            session.query(FlagEnvironmentPolicy)
            .filter(FlagEnvironmentPolicy.environment == "production")
            .one_or_none()
        )
        if row is not None:
            if created:
                session.delete(row)
            else:
                row.requires_approval, row.approver_role = before
        session.commit()
    finally:
        session.close()


def _approval_requests(sessions, world) -> int:
    session = sessions()
    try:
        return (
            session.query(FlagApprovalRequest)
            .filter(FlagApprovalRequest.feature_flag_id == world["flag"])
            .count()
        )
    finally:
        session.close()


@pytest.fixture
def no_safety_settings(db_session):
    """No global safety settings row, as on a fresh database; the rows that
    were there are put back after."""
    columns = [attr.key for attr in sa_inspect(SafetySettings).column_attrs]
    session = _factory(db_session)()
    try:
        saved = [
            {key: getattr(row, key) for key in columns}
            for row in session.query(SafetySettings).all()
        ]
        session.query(SafetySettings).delete()
        session.commit()
        assert session.query(SafetySettings).count() == 0
    finally:
        session.close()
    yield
    s = _factory(db_session)()
    try:
        s.query(SafetySettings).delete()
        for values in saved:
            s.add(SafetySettings(**values))
        s.commit()
    finally:
        s.close()


class Recording:
    """Slack's client and the webhook's POST, recording what they send."""

    def __init__(self) -> None:
        self.slack: List[Dict[str, Any]] = []
        self.webhook: List[Dict[str, Any]] = []
        recording = self

        class Client:
            def __init__(self, token=None, **kwargs):
                pass

            def chat_postMessage(self, **kwargs):
                recording.slack.append(kwargs)
                return {"ok": True}

        class Response:
            status_code = 200

        def post(url, json=None, timeout=None):
            recording.webhook.append(json)
            return Response()

        self.client = Client
        self.post = post

    def about(self, needle: str) -> List[Dict[str, Any]]:
        return [m for m in self.slack if needle in m["text"]]

    def events(self, flag_id: Any) -> List[Dict[str, Any]]:
        return [e for e in self.webhook if e.get("feature_flag_id") == str(flag_id)]


@pytest.fixture
def recording(monkeypatch) -> Recording:
    recorded = Recording()
    monkeypatch.setattr(settings, "SLACK_ENABLED", True)
    monkeypatch.setattr(settings, "SLACK_BOT_TOKEN", "token-for-tests")
    monkeypatch.setattr(
        settings, "NOTIFICATION_WEBHOOK_URL", "http://127.0.0.1:59579/hook"
    )
    monkeypatch.setattr(slack_module, "WebClient", recorded.client)
    monkeypatch.setattr(slack_module, "SLACK_SDK_AVAILABLE", True)
    monkeypatch.setattr(
        "backend.app.services.notification_service.httpx.post", recorded.post
    )
    return recorded


# --- the world ---------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _naive(moment: datetime) -> datetime:
    return moment.astimezone(timezone.utc).replace(tzinfo=None)


def _world(
    sessions,
    *,
    percentage: int = 20,
    stages: Optional[List[Dict[str, Any]]] = None,
    guardrails: Optional[List[Dict[str, Any]]] = None,
    rollback_percentage: Optional[int] = None,
    flag_status: FeatureFlagStatus = FeatureFlagStatus.ACTIVE,
) -> Dict[str, Any]:
    """A flag at *percentage*, an ACTIVE schedule with *stages* (default: one
    time-based stage in progress for an hour, at *percentage*, then one
    pending at 50% due a day from now) and *guardrails* (default: one
    ``roll_back`` guardrail on ``purchase``)."""
    suffix = uuid.uuid4().hex[:10]
    if stages is None:
        stages = [
            {"percentage": percentage, "status": RolloutStageStatus.IN_PROGRESS},
            {
                "percentage": 50,
                "status": RolloutStageStatus.PENDING,
                "start_date": _now() + timedelta(days=1),
            },
        ]
    if guardrails is None:
        guardrails = [{"name": "Checkout", "action": "roll_back"}]
    session = sessions()
    try:
        flag = FeatureFlag(
            key=f"{PREFIX}{suffix}",
            name=f"Guarded {suffix}",
            status=flag_status,
            rollout_percentage=percentage,
        )
        session.add(flag)
        session.flush()
        if rollback_percentage is not None:
            session.add(
                FeatureFlagSafetyConfig(
                    feature_flag_id=flag.id,
                    enabled=True,
                    metrics={},
                    rollback_percentage=rollback_percentage,
                )
            )
        schedule = RolloutSchedule(
            name=f"Rollout {suffix}",
            feature_flag_id=flag.id,
            status=RolloutScheduleStatus.ACTIVE,
        )
        session.add(schedule)
        session.flush()
        stage_ids = []
        for order, spec in enumerate(stages, start=1):
            status = spec["status"]
            started = spec.get(
                "started_at",
                _now() - timedelta(hours=1)
                if status != RolloutStageStatus.PENDING
                else None,
            )
            stage = RolloutStage(
                rollout_schedule_id=schedule.id,
                name=f"stage {order}",
                stage_order=order,
                target_percentage=spec["percentage"],
                status=status,
                trigger_type=spec.get("trigger", TriggerType.TIME_BASED),
                trigger_configuration={"duration": spec.get("duration", 24)},
                start_date=spec.get("start_date"),
                started_at=started,
                updated_at=started or _now(),
            )
            session.add(stage)
            session.flush()
            stage_ids.append(stage.id)
        guardrail_ids = []
        for spec in guardrails:
            row = Guardrail(
                rollout_schedule_id=schedule.id,
                name=spec["name"],
                event_name=spec.get("event_name", "purchase"),
                metric_type=spec.get("metric_type", "conversion"),
                lower_is_better=spec.get("lower_is_better", False),
                max_harm_percent=spec.get("max_harm_percent", 1.0),
                action=spec.get("action", "alert"),
                min_users=spec.get("min_users", 1000),
            )
            session.add(row)
            session.flush()
            guardrail_ids.append(row.id)
        session.commit()
        return {
            "flag": flag.id,
            "key": flag.key,
            "schedule": schedule.id,
            "schedule_name": schedule.name,
            "stages": stage_ids,
            "guardrails": guardrail_ids,
            "users": f"{PREFIX}{suffix}-",
        }
    finally:
        session.close()


def _evaluate(
    sessions,
    world: Dict[str, Any],
    group: str,
    users: int,
    *,
    value: Optional[float],
    at: Optional[datetime] = None,
    first: int = 1,
) -> None:
    """*users* evaluations of the flag, one per user ``<users><group>-<n>``,
    with *value* (1.0 on, 0.0 off, None: not decided by the rollout), as a
    production evaluation writes them."""
    session = sessions()
    try:
        session.execute(
            text(
                "INSERT INTO raw_metrics (id, created_at, updated_at, metric_type, "
                "timestamp, feature_flag_id, user_id, value, count) "
                "SELECT gen_random_uuid(), :at, :at, 'flag_evaluation', :at, :f, "
                ":u || g, CAST(:v AS double precision), 1 "
                "FROM generate_series(:first, :last) g"
            ),
            {
                "at": _naive(at or _now() - timedelta(minutes=20)),
                "f": world["flag"],
                "u": f"{world['users']}{group}-",
                "v": value,
                "first": first,
                "last": first + users - 1,
            },
        )
        session.commit()
    finally:
        session.close()


def _convert(
    sessions,
    world: Dict[str, Any],
    group: str,
    users: int,
    *,
    event_name: str = "purchase",
    received: Optional[datetime] = None,
    first: int = 1,
) -> None:
    """One *event_name* event each from users ``first`` to ``first + users -
    1`` of *group*, received at *received* (ten minutes ago by default)."""
    if users <= 0:
        return
    received = received or _now() - timedelta(minutes=10)
    session = sessions()
    try:
        session.execute(
            text(
                "INSERT INTO events (id, event_type, event_name, user_id, "
                "created_at, updated_at) SELECT gen_random_uuid(), :n, :n, "
                ":u || g, :stamped, :received FROM generate_series(:first, :last) g"
            ),
            {
                "n": event_name,
                "u": f"{world['users']}{group}-",
                "stamped": received.astimezone(timezone.utc).isoformat(),
                "received": _naive(received),
                "first": first,
                "last": first + users - 1,
            },
        )
        session.commit()
    finally:
        session.close()


def _analyze(sessions) -> None:
    """Statistics on the two tables, as a live database keeps them: a plan
    made without any reads every event once per user."""
    session = sessions()
    try:
        session.execute(text("ANALYZE raw_metrics"))
        session.execute(text("ANALYZE events"))
        session.commit()
    finally:
        session.close()


def _groups(sessions, world, off, on, **kwargs) -> None:
    """``off`` and ``on`` are ``(users, converted)``."""
    _evaluate(sessions, world, "off", off[0], value=0.0)
    _evaluate(sessions, world, "on", on[0], value=1.0)
    _convert(sessions, world, "off", off[1], **kwargs)
    _convert(sessions, world, "on", on[1], **kwargs)
    _analyze(sessions)


def _harm(sessions, world, **kwargs) -> None:
    """A conversion harm: 20% of the off group converts, 5% of the on group."""
    _groups(sessions, world, (1000, 200), (1000, 50), **kwargs)


def _no_harm(sessions, world) -> None:
    _groups(sessions, world, (1000, 200), (1000, 200))


def _tick(sessions, *worlds: Dict[str, Any], scheduler=None) -> Dict[str, Any]:
    """One real tick, narrowed to *worlds*' guardrails and schedules."""
    _analyze(sessions)
    scheduler = scheduler or RolloutScheduler()
    scheduler._notification_service = NotificationService()
    mine_guardrails = {g for w in worlds for g in w["guardrails"]}
    mine_schedules = {w["schedule"] for w in worlds}
    real_due = rg.due_guardrails
    original = RolloutScheduler._process_schedule

    async def only_ours(self, db, schedule, current_time):
        if schedule.id not in mine_schedules:
            return False, 0, []
        return await original(self, db, schedule, current_time)

    with (
        patch("backend.app.core.rollout_scheduler.SessionLocal", sessions),
        patch.object(
            rg,
            "due_guardrails",
            lambda db, now: [g for g in real_due(db, now) if g in mine_guardrails],
        ),
        patch.object(RolloutScheduler, "_process_schedule", only_ours),
    ):
        return asyncio.run(scheduler.process_rollout_schedules())


def _row(sessions, model, row_id):
    session = sessions()
    try:
        row = session.get(model, row_id)
        if row is not None:
            session.expunge(row)
        return row
    finally:
        session.close()


def _guardrail(sessions, world, index: int = 0) -> Guardrail:
    return _row(sessions, Guardrail, world["guardrails"][index])


def _schedule_status(sessions, world) -> RolloutScheduleStatus:
    return _row(sessions, RolloutSchedule, world["schedule"]).status


def _flag(sessions, world) -> FeatureFlag:
    return _row(sessions, FeatureFlag, world["flag"])


def _stage_statuses(sessions, world) -> List[RolloutStageStatus]:
    return [_row(sessions, RolloutStage, s).status for s in world["stages"]]


def _records(sessions, world) -> List[SafetyRollbackRecord]:
    session = sessions()
    try:
        return (
            session.query(SafetyRollbackRecord)
            .filter(SafetyRollbackRecord.feature_flag_id == world["flag"])
            .all()
        )
    finally:
        session.close()


def _entries(sessions, world, action: str) -> List[AuditLog]:
    session = sessions()
    try:
        return (
            session.query(AuditLog)
            .filter(
                AuditLog.entity_id == world["flag"],
                AuditLog.action_type == action,
            )
            .all()
        )
    finally:
        session.close()


def _set(sessions, model, row_id, **values) -> None:
    session = sessions()
    try:
        row = session.get(model, row_id)
        for key, value in values.items():
            setattr(row, key, value)
        session.commit()
    finally:
        session.close()


# --- acting ---------------------------------------------------------------------------


def test_a_breach_rolls_the_flag_back_and_pauses_the_schedule(
    sessions, recording, automatic_rollbacks
):
    automatic_rollbacks(True)
    world = _world(sessions, percentage=20, rollback_percentage=5)
    # The harm the guardrail exists for: 5% of the off group converts, 4% of
    # the on group, 10,000 users each.
    _groups(sessions, world, (10_000, 500), (10_000, 400))

    result = _tick(sessions, world)

    assert result["items_failed"] == 0
    assert _schedule_status(sessions, world) == RolloutScheduleStatus.PAUSED
    flag = _flag(sessions, world)
    assert (flag.status, flag.rollout_percentage) == (FeatureFlagStatus.ACTIVE, 5)
    row = _guardrail(sessions, world)
    assert (row.state, row.reason, row.action_result) == (
        "breached",
        None,
        "rolled_back",
    )
    assert row.acted_at is not None and row.acted_at == row.checked_at
    (record,) = _records(sessions, world)
    assert record.trigger_type == "guardrail"
    assert record.trigger_reason.startswith(f"guardrail {row.id} “Checkout”")
    assert (record.previous_percentage, record.target_percentage) == (20, 5)
    (entry,) = _entries(sessions, world, "safety_rollback")
    assert entry.user_email == SCHEDULER
    assert str(row.id) in entry.reason
    assert json.loads(entry.new_value)["paused_schedules"] == [str(world["schedule"])]
    (breached,) = _entries(sessions, world, "guardrail_breached")
    assert breached.user_email == SCHEDULER and str(row.id) in breached.reason
    (message,) = recording.about("Checkout")
    assert message["text"].startswith(
        f"Guardrail breached: “Checkout” on rollout schedule "
        f"“{world['schedule_name']}” of flag “{world['key']}”: 20% lower with "
        "the flag on than off (threshold 1%), 10,000 users per group."
    )
    assert message["text"].endswith(
        f"Flag “{world['key']}” rolled back from 20% to 5%; schedule "
        f"“{world['schedule_name']}” paused."
    )
    sent = recording.events(world["flag"])
    assert [e["event_type"] for e in sent] == ["guardrail_breached", "safety_rollback"]
    assert sent[0]["metadata"]["action_result"] == "rolled_back"
    assert sent[1]["metadata"]["source"] == "guardrail"
    assert sent[1]["metadata"]["guardrail_id"] == str(row.id)
    assert sent[1]["metadata"]["guardrail_name"] == "Checkout"


def test_a_rollback_to_0_turns_the_flag_off(sessions, recording, automatic_rollbacks):
    automatic_rollbacks(True)
    world = _world(sessions, percentage=20)
    _harm(sessions, world)
    _tick(sessions, world)
    flag = _flag(sessions, world)
    assert (flag.status, flag.rollout_percentage) == (FeatureFlagStatus.INACTIVE, 0)
    (message,) = recording.about("Checkout")
    assert message["text"].endswith(
        f"Flag “{world['key']}” turned off and rolled back from 20% to 0%; "
        f"schedule “{world['schedule_name']}” paused."
    )


@pytest.mark.regression
def test_nothing_to_roll_back_still_pauses_the_schedule(
    sessions, recording, automatic_rollbacks
):
    """The flag is already at its rollback percentage: the guardrail pauses
    the schedule itself, and the stage due next does not start."""
    automatic_rollbacks(True)
    world = _world(
        sessions,
        percentage=10,
        rollback_percentage=10,
        stages=[
            {
                "percentage": 10,
                "status": RolloutStageStatus.IN_PROGRESS,
                "started_at": _now() - timedelta(hours=25),
            },
            {"percentage": 50, "status": RolloutStageStatus.PENDING},
        ],
    )
    _harm(sessions, world)
    _tick(sessions, world)

    assert _schedule_status(sessions, world) == RolloutScheduleStatus.PAUSED
    assert _stage_statuses(sessions, world) == [
        RolloutStageStatus.IN_PROGRESS,
        RolloutStageStatus.PENDING,
    ]
    assert _flag(sessions, world).rollout_percentage == 10
    assert _records(sessions, world) == []
    row = _guardrail(sessions, world)
    assert row.action_result == "nothing_to_roll_back" and row.acted_at is not None
    (paused,) = [
        e
        for e in _entries(sessions, world, "feature_flag_update")
        if e.reason.startswith("rollout schedule paused by guardrail")
    ]
    assert paused.user_email == SCHEDULER and str(row.id) in paused.reason
    (message,) = recording.about("Checkout")
    assert message["text"].endswith(
        "The flag was already at or below its rollback percentage; schedule "
        f"“{world['schedule_name']}” paused."
    )


@pytest.mark.regression
def test_nothing_to_roll_back_writes_the_guardrail_s_entry_not_the_rollback_s(
    sessions, recording, automatic_rollbacks
):
    """With nothing to lower the guardrail pauses its schedule itself and
    never calls the safety rollback, whose own pause would write ``rollout
    schedule paused:``: the flag's one ``feature_flag_update`` is the
    guardrail's, by the rollout scheduler."""
    automatic_rollbacks(True)
    world = _world(sessions, percentage=10, rollback_percentage=10)
    _harm(sessions, world)
    _tick(sessions, world)

    row = _guardrail(sessions, world)
    (entry,) = _entries(sessions, world, "feature_flag_update")
    assert entry.reason == (
        f"rollout schedule paused by guardrail {row.id} “Checkout”: "
        "nothing_to_roll_back"
    )
    assert entry.user_email == SCHEDULER
    assert _schedule_status(sessions, world) == RolloutScheduleStatus.PAUSED
    assert (row.action_result, row.acted_at is not None) == (
        "nothing_to_roll_back",
        True,
    )
    assert _records(sessions, world) == []


def test_with_automatic_rollbacks_off_the_schedule_is_paused_and_the_flag_kept(
    sessions, recording, automatic_rollbacks
):
    automatic_rollbacks(False)
    world = _world(sessions, percentage=20)
    _harm(sessions, world)
    _tick(sessions, world)

    assert _schedule_status(sessions, world) == RolloutScheduleStatus.PAUSED
    flag = _flag(sessions, world)
    assert (flag.status, flag.rollout_percentage) == (FeatureFlagStatus.ACTIVE, 20)
    assert _records(sessions, world) == []
    assert _guardrail(sessions, world).action_result == "automatic_rollbacks_off"
    (message,) = recording.about("Checkout")
    assert message["text"].endswith(
        "Automatic rollbacks are off (Admin → Safety), so the flag was not "
        f"rolled back; schedule “{world['schedule_name']}” paused."
    )


@pytest.mark.regression
def test_with_no_safety_settings_row_automatic_rollbacks_are_off(
    sessions, recording, no_safety_settings
):
    """A fresh database has no settings row: the switch reads off, so a
    breached roll_back guardrail pauses its schedule and keeps the flag."""
    world = _world(sessions, percentage=20)
    _harm(sessions, world)
    _tick(sessions, world)

    assert _schedule_status(sessions, world) == RolloutScheduleStatus.PAUSED
    flag = _flag(sessions, world)
    assert (flag.status, flag.rollout_percentage) == (FeatureFlagStatus.ACTIVE, 20)
    assert _records(sessions, world) == []
    assert _guardrail(sessions, world).action_result == "automatic_rollbacks_off"


def test_a_rollback_goes_ahead_while_production_requires_approval(
    sessions, recording, automatic_rollbacks, production_requires_approval
):
    """Approval for flag changes in Production does not hold a guardrail's
    rollback: the flag is rolled back and the schedule paused at once."""
    automatic_rollbacks(True)
    world = _world(sessions, percentage=20, rollback_percentage=5)
    _groups(sessions, world, (10_000, 500), (10_000, 400))
    _tick(sessions, world)

    flag = _flag(sessions, world)
    assert (flag.status, flag.rollout_percentage) == (FeatureFlagStatus.ACTIVE, 5)
    assert _schedule_status(sessions, world) == RolloutScheduleStatus.PAUSED
    assert _guardrail(sessions, world).action_result == "rolled_back"
    assert len(_records(sessions, world)) == 1
    assert _approval_requests(sessions, world) == 0


def test_a_pause_goes_ahead_while_production_requires_approval(
    sessions, recording, automatic_rollbacks, production_requires_approval
):
    """With automatic rollbacks off, approval for flag changes in Production
    does not hold the guardrail's pause either; the flag is kept."""
    automatic_rollbacks(False)
    world = _world(sessions, percentage=20, rollback_percentage=5)
    _groups(sessions, world, (10_000, 500), (10_000, 400))
    _tick(sessions, world)

    flag = _flag(sessions, world)
    assert (flag.status, flag.rollout_percentage) == (FeatureFlagStatus.ACTIVE, 20)
    assert _schedule_status(sessions, world) == RolloutScheduleStatus.PAUSED
    assert _guardrail(sessions, world).action_result == "automatic_rollbacks_off"
    assert _records(sessions, world) == []
    assert _approval_requests(sessions, world) == 0


def _alert_hook_acts(sessions, world, *, percentage: int, switch: bool, reason: str):
    """An alert hook's act on the world's flag (``act_on_flag``, the
    receiver's step for each covered flag); its outcome."""
    session = sessions()
    try:
        return alert_hook_service.act_on_flag(
            session, world["flag"], world["key"], percentage, switch, reason
        ).outcome
    finally:
        session.close()


@pytest.mark.regression
def test_a_guardrail_does_not_raise_a_flag_an_alert_hook_rolled_back(
    sessions, recording, automatic_rollbacks
):
    """An alert hook rolls back a flag whose schedule has a guardrail showing
    no breach; the next tick leaves the flag where the alert put it and the
    schedule paused."""
    automatic_rollbacks(True)
    world = _world(sessions, percentage=20)
    _no_harm(sessions, world)
    _tick(sessions, world)
    assert _guardrail(sessions, world).state == "no_breach"

    reason = "Alert a-1 from alert hook 'Monitor'"
    outcome = _alert_hook_acts(
        sessions, world, percentage=5, switch=True, reason=reason
    )

    assert outcome == "rolled_back"
    (record,) = _records(sessions, world)
    assert (record.trigger_type, record.trigger_reason) == ("alert_hook", reason)
    assert _schedule_status(sessions, world) == RolloutScheduleStatus.PAUSED
    _tick(sessions, world)
    flag = _flag(sessions, world)
    assert (flag.status, flag.rollout_percentage) == (FeatureFlagStatus.ACTIVE, 5)
    assert _schedule_status(sessions, world) == RolloutScheduleStatus.PAUSED


@pytest.mark.regression
def test_an_alert_hook_pauses_a_guarded_schedule_with_automatic_rollbacks_off(
    sessions, recording, automatic_rollbacks
):
    """With automatic rollbacks off an alert hook rolls nothing back and
    pauses the flag's active schedule, one with a guardrail; the next tick
    keeps it paused and the flag where it was."""
    automatic_rollbacks(False)
    world = _world(sessions, percentage=20)
    _no_harm(sessions, world)
    _tick(sessions, world)
    assert _guardrail(sessions, world).state == "no_breach"

    reason = "Alert a-2 from alert hook 'Monitor'"
    outcome = _alert_hook_acts(
        sessions, world, percentage=5, switch=False, reason=reason
    )

    assert outcome == "paused"
    assert _schedule_status(sessions, world) == RolloutScheduleStatus.PAUSED
    (entry,) = _entries(sessions, world, "feature_flag_update")
    assert entry.user_email == "system:alert-hook"
    assert entry.reason == f"rollout schedule paused: {reason}"
    assert _records(sessions, world) == []
    _tick(sessions, world)
    flag = _flag(sessions, world)
    assert (flag.status, flag.rollout_percentage) == (FeatureFlagStatus.ACTIVE, 20)
    assert _schedule_status(sessions, world) == RolloutScheduleStatus.PAUSED


def test_an_alert_only_guardrail_changes_nothing(
    sessions, recording, automatic_rollbacks
):
    automatic_rollbacks(True)
    world = _world(sessions, guardrails=[{"name": "Checkout", "action": "alert"}])
    _harm(sessions, world)
    _tick(sessions, world)

    assert _schedule_status(sessions, world) == RolloutScheduleStatus.ACTIVE
    assert _flag(sessions, world).rollout_percentage == 20
    row = _guardrail(sessions, world)
    assert (row.state, row.acted_at, row.action_result) == ("breached", None, None)
    (message,) = recording.about("Checkout")
    assert message["text"].endswith("Nothing was changed.")
    (sent,) = recording.events(world["flag"])
    assert sent["event_type"] == "guardrail_breached"
    assert set(sent["metadata"]) == {
        "feature_flag_id",
        "feature_flag_key",
        "rollout_schedule_id",
        "rollout_schedule_name",
        "guardrail_id",
        "guardrail_name",
        "event_name",
        "state",
        "reason",
        "action",
        "action_result",
        "reading",
    }


@pytest.mark.parametrize(
    "action, harm", [("roll_back", True), ("alert", True), ("alert", False)]
)
def test_four_ticks_of_one_episode_act_and_alert_once(
    sessions, recording, automatic_rollbacks, action, harm
):
    automatic_rollbacks(True)
    world = _world(sessions, guardrails=[{"name": "Checkout", "action": action}])
    if harm:
        _harm(sessions, world)
    else:
        _groups(sessions, world, (99, 20), (99, 5))  # too few users
    for _ in range(4):
        if action == "roll_back":
            # Turn the flag back on and resume: the guardrail has acted.
            _set(
                sessions,
                RolloutSchedule,
                world["schedule"],
                status=RolloutScheduleStatus.ACTIVE,
            )
            _set(
                sessions,
                FeatureFlag,
                world["flag"],
                status=FeatureFlagStatus.ACTIVE,
                rollout_percentage=20,
            )
        _tick(sessions, world)
    expected = "guardrail_breached" if harm else "guardrail_not_measured"
    assert len(_entries(sessions, world, expected)) == 1
    assert len(recording.about("Checkout")) == 1
    assert len(_records(sessions, world)) == (1 if action == "roll_back" else 0)


# --- transactions ---------------------------------------------------------------------


def test_one_rolls_back_and_another_advances_in_the_same_tick(
    db_session, recording, automatic_rollbacks
):
    """Each session of the tick waits at most 2 s for a lock: a rollback run
    on a second session inside the tick would wait for the tick's own flag
    lock and fail instead of hanging."""
    automatic_rollbacks(True)
    sessions = _factory(db_session, lock_timeout="2s")
    probe = sessions()
    try:
        probe.rollback()
        assert probe.execute(text("SHOW lock_timeout")).scalar() == "2s"
    finally:
        probe.close()
    breached = _world(sessions)
    advancing = _world(
        sessions,
        percentage=10,
        guardrails=[],
        stages=[
            {
                "percentage": 10,
                "status": RolloutStageStatus.IN_PROGRESS,
                "started_at": _now() - timedelta(hours=25),
            },
            {"percentage": 50, "status": RolloutStageStatus.PENDING},
        ],
    )
    _harm(sessions, breached)
    result = _tick(sessions, breached, advancing)

    assert result["items_failed"] == 0
    assert _guardrail(sessions, breached).action_result == "rolled_back"
    assert _schedule_status(sessions, breached) == RolloutScheduleStatus.PAUSED
    assert _stage_statuses(sessions, advancing) == [
        RolloutStageStatus.COMPLETED,
        RolloutStageStatus.IN_PROGRESS,
    ]
    assert _flag(sessions, advancing).rollout_percentage == 50


def test_a_guardrail_whose_act_raises_leaves_the_one_before_it_as_written(
    sessions, recording, automatic_rollbacks
):
    automatic_rollbacks(True)
    world = _world(
        sessions,
        guardrails=[
            {"name": "Alerting", "action": "alert"},
            {"name": "Acting", "action": "roll_back"},
        ],
    )
    # The acting guardrail is checked second: the oldest check goes first.
    _set(
        sessions,
        Guardrail,
        world["guardrails"][1],
        checked_at=_now() - timedelta(days=1),
    )
    _harm(sessions, world)

    def raising(*args, **kwargs):
        raise RuntimeError("the rollback raised")

    with patch.object(rg.SafetyService, "execute_rollback", raising):
        _tick(sessions, world)

    first = _guardrail(sessions, world, 0)
    assert (first.state, first.alerted) == ("breached", "breached")
    second = _guardrail(sessions, world, 1)
    assert (second.state, second.acted_at, second.action_result) == (
        "breached",
        None,
        "failed",
    )
    assert _schedule_status(sessions, world) == RolloutScheduleStatus.ACTIVE


@pytest.mark.regression
def test_a_crash_after_the_rollback_is_reconciled_and_never_rolls_back_twice(
    sessions, recording, automatic_rollbacks
):
    automatic_rollbacks(True)
    world = _world(sessions, percentage=20)
    _harm(sessions, world)

    def crash(*args, **kwargs):
        raise RuntimeError("the process stopped here")

    with patch.object(rg, "_mark_rolled_back", crash):
        _tick(sessions, world)
    row = _guardrail(sessions, world)
    assert (row.state, row.acted_at) == ("breached", None)
    assert len(_records(sessions, world)) == 1

    _tick(sessions, world)  # the reconcile marks it
    row = _guardrail(sessions, world)
    assert row.action_result == "rolled_back" and row.acted_at is not None
    assert len(recording.about("Checkout")) == 1

    # A person turns the flag back on and resumes the schedule.
    _set(
        sessions,
        FeatureFlag,
        world["flag"],
        status=FeatureFlagStatus.ACTIVE,
        rollout_percentage=20,
    )
    _set(
        sessions,
        RolloutSchedule,
        world["schedule"],
        status=RolloutScheduleStatus.ACTIVE,
    )
    _tick(sessions, world)

    assert len(_records(sessions, world)) == 1
    assert _flag(sessions, world).rollout_percentage == 20
    assert _schedule_status(sessions, world) == RolloutScheduleStatus.ACTIVE


def test_two_breached_roll_back_guardrails_roll_back_once(
    sessions, recording, automatic_rollbacks
):
    automatic_rollbacks(True)
    world = _world(
        sessions,
        guardrails=[
            {"name": "First", "action": "roll_back"},
            {"name": "Second", "action": "roll_back"},
        ],
    )
    _harm(sessions, world)
    _tick(sessions, world)

    assert len(_records(sessions, world)) == 1
    results = sorted(
        (_guardrail(sessions, world, i).action_result for i in range(2)),
        key=str,
    )
    assert results == [None, "rolled_back"] or results == ["rolled_back", None]


def test_a_schedule_paused_while_it_is_checked_is_not_acted_on(
    sessions, recording, automatic_rollbacks
):
    automatic_rollbacks(True)
    world = _world(sessions, percentage=20)
    _harm(sessions, world)
    real = rg.read_groups

    def read_then_pause(*args, **kwargs):
        found = real(*args, **kwargs)
        _set(
            sessions,
            RolloutSchedule,
            world["schedule"],
            status=RolloutScheduleStatus.PAUSED,
        )
        return found

    with patch.object(rg, "read_groups", read_then_pause):
        _tick(sessions, world)

    assert _flag(sessions, world).rollout_percentage == 20
    assert _records(sessions, world) == []
    row = _guardrail(sessions, world)
    assert (row.state, row.acted_at, row.action_result) == ("breached", None, None)


def test_a_guardrail_set_to_alert_while_it_is_checked_is_not_acted_on(
    sessions, recording, automatic_rollbacks
):
    """The action is read again under the lock, as the status is."""
    automatic_rollbacks(True)
    world = _world(sessions, percentage=20)
    _harm(sessions, world)
    real = rg.read_groups

    def read_then_alert(*args, **kwargs):
        found = real(*args, **kwargs)
        _set(sessions, Guardrail, world["guardrails"][0], action="alert")
        return found

    with patch.object(rg, "read_groups", read_then_alert):
        _tick(sessions, world)

    assert _schedule_status(sessions, world) == RolloutScheduleStatus.ACTIVE
    assert _flag(sessions, world).rollout_percentage == 20
    assert _records(sessions, world) == []
    row = _guardrail(sessions, world)
    assert (row.action, row.state, row.acted_at, row.action_result) == (
        "alert",
        "breached",
        None,
        None,
    )


def test_a_held_flag_lock_ends_failed_and_another_schedule_still_advances(
    db_session, recording, automatic_rollbacks, monkeypatch
):
    automatic_rollbacks(True)
    monkeypatch.setattr(rg, "LOCK_TIMEOUT", "500ms")
    sessions = _factory(db_session)
    # The advancing schedule is older, so the loop reaches it first.
    advancing = _world(
        sessions,
        percentage=10,
        guardrails=[],
        stages=[
            {
                "percentage": 10,
                "status": RolloutStageStatus.IN_PROGRESS,
                "started_at": _now() - timedelta(hours=25),
            },
            {"percentage": 50, "status": RolloutStageStatus.PENDING},
        ],
    )
    held = _world(sessions, percentage=20)
    _harm(sessions, held)

    holder = sessions()
    holder.query(FeatureFlag).filter(
        FeatureFlag.id == held["flag"]
    ).with_for_update().one()
    outcome: Dict[str, Any] = {}

    def run():
        try:
            outcome["result"] = _tick(sessions, held, advancing)
        except BaseException as exc:  # reported to the test thread
            outcome["error"] = exc

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    try:
        # The tick then waits on the held flag in its loop, after starting
        # the other schedule's stage: both are seen before the lock goes.
        deadline = time.monotonic() + 20
        failed, advanced = False, None
        while time.monotonic() < deadline:
            failed = _guardrail(sessions, held).action_result == "failed"
            advanced = _stage_statuses(sessions, advancing)
            if failed and advanced == [
                RolloutStageStatus.COMPLETED,
                RolloutStageStatus.IN_PROGRESS,
            ]:
                break
            time.sleep(0.05)
    finally:
        holder.rollback()
        holder.close()
        worker.join(30)
    assert failed, "the act waited on the held lock"
    assert advanced == [RolloutStageStatus.COMPLETED, RolloutStageStatus.IN_PROGRESS]
    assert "error" not in outcome, outcome
    assert _records(sessions, held) == []


def test_a_pass_that_raises_still_leaves_the_stages_processed(sessions, recording):
    advancing = _world(
        sessions,
        percentage=10,
        stages=[
            {
                "percentage": 10,
                "status": RolloutStageStatus.IN_PROGRESS,
                "started_at": _now() - timedelta(hours=25),
            },
            {"percentage": 50, "status": RolloutStageStatus.PENDING},
        ],
    )

    def raising(db, now):
        raise RuntimeError("the due query failed")

    scheduler = RolloutScheduler()
    original = RolloutScheduler._process_schedule

    async def only_ours(self, db, schedule, current_time):
        if schedule.id != advancing["schedule"]:
            return False, 0, []
        return await original(self, db, schedule, current_time)

    scheduler._notification_service = NotificationService()
    with (
        patch("backend.app.core.rollout_scheduler.SessionLocal", sessions),
        patch.object(rg, "due_guardrails", raising),
        patch.object(RolloutScheduler, "_process_schedule", only_ours),
    ):
        result = asyncio.run(scheduler.process_rollout_schedules())

    assert result["items_failed"] == 1
    assert _stage_statuses(sessions, advancing) == [
        RolloutStageStatus.COMPLETED,
        RolloutStageStatus.IN_PROGRESS,
    ]


@pytest.mark.regression
def test_a_rollback_that_fails_then_succeeds_is_announced_when_it_succeeds(
    sessions, recording, automatic_rollbacks
):
    automatic_rollbacks(True)
    world = _world(sessions, percentage=20)
    _harm(sessions, world)
    real = rg.SafetyService.execute_rollback
    calls = {"n": 0}

    def fail_once(self, db, *args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            db.rollback()
            return real(self, db, uuid.uuid4(), *args[1:], **kwargs)
        return real(self, db, *args, **kwargs)

    with patch.object(rg.SafetyService, "execute_rollback", fail_once):
        _tick(sessions, world)
        assert _guardrail(sessions, world).action_result == "failed"
        (failed,) = recording.about("Checkout")
        assert failed["text"].endswith(
            "The rollback failed; it is tried again at the next check."
        )
        _tick(sessions, world)

    assert _guardrail(sessions, world).action_result == "rolled_back"
    messages = recording.about("Checkout")
    assert len(messages) == 2
    assert messages[1]["text"].endswith(f"schedule “{world['schedule_name']}” paused.")
    rollbacks = [
        e
        for e in recording.events(world["flag"])
        if e["event_type"] == "safety_rollback"
    ]
    assert len(rollbacks) == 1


# --- the metric-based gate -------------------------------------------------------------


def _metric_world(sessions, *, guardrails=None, pending=True, **kwargs):
    """Stage 1 (10%) completed an hour ago, stage 2 metric-based at 50%:
    pending (*pending*), or in progress since then, with stage 3 (100%)
    pending."""
    if pending:
        stages = [
            {
                "percentage": 10,
                "status": RolloutStageStatus.COMPLETED,
                "started_at": _now() - timedelta(hours=1),
            },
            {
                "percentage": 50,
                "status": RolloutStageStatus.PENDING,
                "trigger": TriggerType.METRIC_BASED,
            },
        ]
    else:
        stages = [
            {
                "percentage": 10,
                "status": RolloutStageStatus.COMPLETED,
                "started_at": _now() - timedelta(hours=3),
            },
            {
                "percentage": 50,
                "status": RolloutStageStatus.IN_PROGRESS,
                "trigger": TriggerType.METRIC_BASED,
                "started_at": _now() - timedelta(hours=1),
            },
            {
                "percentage": 100,
                "status": RolloutStageStatus.PENDING,
                "trigger": TriggerType.MANUAL,
            },
        ]
    return _world(
        sessions,
        percentage=10 if pending else 50,
        stages=stages,
        guardrails=(
            [{"name": "Checkout", "action": "alert"}]
            if guardrails is None
            else guardrails
        ),
        **kwargs,
    )


@pytest.mark.regression
@pytest.mark.parametrize(
    "case", ["count_only", "no_guardrail", "too_few_users", "stale", "breached"]
)
def test_not_measured_never_moves_a_metric_based_stage(sessions, recording, case):
    world = _metric_world(sessions, guardrails=[] if case == "no_guardrail" else None)
    if case == "count_only":
        _no_harm(sessions, world)
        session = sessions()
        try:
            session.execute(
                text(
                    "INSERT INTO raw_metrics (id, created_at, updated_at, "
                    "metric_type, timestamp, feature_flag_id, user_id, count, "
                    "meta_data) VALUES (gen_random_uuid(), now(), now(), "
                    "'flag_evaluation', :at, :f, NULL, 500, "
                    '\'{"source": "sdk_local"}\')'
                ),
                {"at": _naive(_now() - timedelta(minutes=5)), "f": world["flag"]},
            )
            session.commit()
        finally:
            session.close()
    elif case == "too_few_users":
        _groups(sessions, world, (99, 20), (99, 20))
    elif case == "stale":
        # No breach, on this stage, but found by an earlier tick: this
        # tick's pass does not reach it.
        _no_harm(sessions, world)
        _set(
            sessions,
            Guardrail,
            world["guardrails"][0],
            state="no_breach",
            reason=None,
            measured_stage_id=world["stages"][0],
            checked_at=_now() - timedelta(hours=1),
        )
    elif case == "breached":
        _harm(sessions, world)
    elif case == "no_guardrail":
        _no_harm(sessions, world)

    for _ in range(3):
        if case == "stale":
            with patch.object(rg, "due_guardrails", lambda db, now: []):
                _tick(sessions, world)
        else:
            _tick(sessions, world)

    assert _stage_statuses(sessions, world) == [
        RolloutStageStatus.COMPLETED,
        RolloutStageStatus.PENDING,
    ]
    assert _flag(sessions, world).rollout_percentage == 10


def test_measured_and_not_breached_starts_a_pending_metric_based_stage(
    sessions, recording
):
    world = _metric_world(sessions)
    _no_harm(sessions, world)
    _tick(sessions, world)

    row = _guardrail(sessions, world)
    assert (row.state, row.measured_stage_id) == ("no_breach", world["stages"][0])
    assert _stage_statuses(sessions, world) == [
        RolloutStageStatus.COMPLETED,
        RolloutStageStatus.IN_PROGRESS,
    ]
    assert _flag(sessions, world).rollout_percentage == 50


def test_measured_and_not_breached_completes_a_metric_based_stage_in_progress(
    sessions, recording
):
    world = _metric_world(sessions, pending=False)
    _no_harm(sessions, world)
    _tick(sessions, world)

    assert _guardrail(sessions, world).measured_stage_id == world["stages"][1]
    assert _stage_statuses(sessions, world) == [
        RolloutStageStatus.COMPLETED,
        RolloutStageStatus.COMPLETED,
        RolloutStageStatus.PENDING,
    ]


def test_a_check_from_before_the_tick_holds_the_stage(sessions, recording):
    """``checked_at`` a second before the tick's own time: not this tick's."""
    world = _metric_world(sessions)
    _no_harm(sessions, world)
    real = rg._record

    def a_second_early(db, guardrail, context, current_time, **kwargs):
        return real(
            db, guardrail, context, current_time - timedelta(seconds=1), **kwargs
        )

    with patch.object(rg, "_record", a_second_early):
        _tick(sessions, world)

    assert _guardrail(sessions, world).state == "no_breach"
    assert _stage_statuses(sessions, world)[1] == RolloutStageStatus.PENDING


def test_a_metric_based_first_stage_never_starts(sessions, recording):
    """Stored by SQL (the API refuses it): nothing has run to measure."""
    world = _world(
        sessions,
        percentage=0,
        stages=[
            {
                "percentage": 10,
                "status": RolloutStageStatus.PENDING,
                "trigger": TriggerType.METRIC_BASED,
            }
        ],
        guardrails=[{"name": "Checkout", "action": "alert"}],
    )
    _no_harm(sessions, world)
    for _ in range(3):
        _tick(sessions, world)
    row = _guardrail(sessions, world)
    assert (row.state, row.reason) == ("not_measured", "not_checked_yet")
    assert _stage_statuses(sessions, world) == [RolloutStageStatus.PENDING]


# --- who is compared ------------------------------------------------------------------


def test_users_moved_by_an_advance_count_in_the_new_stage_and_rule_matches_do_not(
    sessions, recording
):
    """Stage 1 (10%) ran until an hour ago; stage 2 (50%) since. The users
    stage 2 moved are on in its window, whatever stage 1 served them. Users a
    targeting rule matched carry no value: they convert at 0% here and, were
    they counted as on, would read as a breach."""
    world = _world(
        sessions,
        percentage=50,
        stages=[
            {
                "percentage": 10,
                "status": RolloutStageStatus.COMPLETED,
                "started_at": _now() - timedelta(hours=3),
            },
            {
                "percentage": 50,
                "status": RolloutStageStatus.IN_PROGRESS,
                "started_at": _now() - timedelta(hours=1),
            },
        ],
        guardrails=[{"name": "Checkout", "action": "alert"}],
    )
    earlier = _now() - timedelta(hours=2)
    # In stage 1 the moved users were off.
    _evaluate(sessions, world, "moved", 1000, value=0.0, at=earlier)
    # In stage 2: the moved users on, the rest off, as served.
    _evaluate(sessions, world, "moved", 1000, value=1.0)
    _evaluate(sessions, world, "off", 1000, value=0.0)
    _convert(sessions, world, "moved", 200)
    _convert(sessions, world, "off", 200)
    # A rule matched these: no value, and they never convert.
    _evaluate(sessions, world, "rule", 3000, value=None)
    # The flag's percentage is no longer what the window served.
    _set(sessions, FeatureFlag, world["flag"], rollout_percentage=5)

    _tick(sessions, world)

    row = _guardrail(sessions, world)
    assert row.state == "no_breach"
    assert row.reading["control_users"] == 1000
    assert row.reading["treatments"][0]["users"] == 1000
    assert row.reading["treatments"][0]["variant_name"] == "on"


@pytest.mark.regression
def test_an_evaluation_from_before_the_stage_started_is_not_counted(
    sessions, recording
):
    """The stage has run for an hour. 1000 users the flag was on for two
    hours ago, and never since, never convert: counted, they would halve the
    on group's rate and read as a breach."""
    world = _world(sessions, guardrails=[{"name": "Checkout", "action": "alert"}])
    _evaluate(sessions, world, "early", 1000, value=1.0, at=_now() - timedelta(hours=2))
    _no_harm(sessions, world)
    _tick(sessions, world)

    row = _guardrail(sessions, world)
    assert (row.state, row.reading["control_users"]) == ("no_breach", 1000)
    assert row.reading["treatments"][0]["users"] == 1000


@pytest.mark.regression
def test_a_conversion_received_before_the_user_s_first_evaluation_is_not_counted(
    sessions, recording
):
    """In the stage's window, 150 users of the on group converted ten
    minutes before the flag was first evaluated for them: the flag cannot
    have caused those, so the on group converts at 5%, not 20%."""
    world = _world(sessions, guardrails=[{"name": "Checkout", "action": "alert"}])
    _evaluate(sessions, world, "off", 1000, value=0.0)
    _evaluate(sessions, world, "on", 1000, value=1.0)
    _convert(sessions, world, "off", 200)
    _convert(sessions, world, "on", 50)
    _convert(
        sessions, world, "on", 150, first=51, received=_now() - timedelta(minutes=30)
    )
    _tick(sessions, world)

    row = _guardrail(sessions, world)
    assert row.reading["control_mean"] == pytest.approx(0.2)
    assert row.reading["treatments"][0]["mean"] == pytest.approx(0.05)
    assert row.state == "breached"


def _count_row(sessions, world: Dict[str, Any], at: datetime) -> None:
    """One count an SDK evaluating the flag in an app reported: no user."""
    session = sessions()
    try:
        session.execute(
            text(
                "INSERT INTO raw_metrics (id, created_at, updated_at, metric_type, "
                "timestamp, feature_flag_id, user_id, count, meta_data) VALUES "
                "(gen_random_uuid(), now(), now(), 'flag_evaluation', :at, :f, "
                'NULL, 1, \'{"source": "sdk_local"}\')'
            ),
            {"at": _naive(at), "f": world["flag"]},
        )
        session.commit()
    finally:
        session.close()


def test_a_locally_evaluated_flag_is_not_measured_and_holds_the_stage(
    sessions, recording
):
    world = _metric_world(sessions)
    _no_harm(sessions, world)
    _count_row(sessions, world, _now() - timedelta(minutes=5))
    _tick(sessions, world)

    row = _guardrail(sessions, world)
    assert (row.state, row.reason, row.reading) == (
        "not_measured",
        "evaluated_locally",
        None,
    )
    assert _stage_statuses(sessions, world)[1] == RolloutStageStatus.PENDING
    (message,) = recording.about("Checkout")
    assert "This flag is evaluated in your app" in message["text"]


@pytest.mark.regression
def test_a_count_from_before_the_measured_stage_does_not_hold_a_later_stage(
    sessions, recording
):
    """The measured stage started an hour ago; the one count with no user is
    from three hours ago. It is outside the window, so the check measures
    the users and the metric-based stage starts."""
    world = _metric_world(sessions)
    _no_harm(sessions, world)
    _count_row(sessions, world, _now() - timedelta(hours=3))
    _tick(sessions, world)

    row = _guardrail(sessions, world)
    assert (row.state, row.reason) == ("no_breach", None)
    assert _stage_statuses(sessions, world) == [
        RolloutStageStatus.COMPLETED,
        RolloutStageStatus.IN_PROGRESS,
    ]


def test_a_stored_revenue_guardrail_never_acts(
    sessions, recording, automatic_rollbacks
):
    automatic_rollbacks(True)
    world = _world(sessions, percentage=20)
    _set(sessions, Guardrail, world["guardrails"][0], metric_type="revenue")
    _harm(sessions, world)
    _tick(sessions, world)

    row = _guardrail(sessions, world)
    assert (row.state, row.reason, row.acted_at) == (
        "not_measured",
        "check_failed",
        None,
    )
    assert _flag(sessions, world).rollout_percentage == 20
    assert _schedule_status(sessions, world) == RolloutScheduleStatus.ACTIVE


# --- what is written ------------------------------------------------------------------


@pytest.mark.parametrize(
    "reason",
    [
        "no_breach",
        "breached",
        "too_few_users",
        "no_recent_events",
        "no_comparison_group",
        "control_is_zero",
        "not_checked_yet",
        "evaluated_locally",
        "check_failed",
    ],
)
def test_reading_has_exactly_its_keys_for_each_reason(sessions, recording, reason):
    world = (
        _metric_world(sessions)
        if reason != "not_checked_yet"
        else _world(
            sessions,
            percentage=0,
            stages=[{"percentage": 10, "status": RolloutStageStatus.PENDING}],
            guardrails=[{"name": "Checkout"}],
        )
    )
    if reason == "no_breach":
        _no_harm(sessions, world)
    elif reason == "breached":
        _harm(sessions, world)
    elif reason == "too_few_users":
        _groups(sessions, world, (99, 20), (99, 20))
    elif reason == "no_recent_events":
        _groups(sessions, world, (1000, 200), (1000, 50), event_name="other")
    elif reason == "no_comparison_group":
        _evaluate(sessions, world, "off", 1000, value=0.0)
        _convert(sessions, world, "off", 200)
    elif reason == "control_is_zero":
        _groups(sessions, world, (1000, 0), (1000, 50))
    elif reason == "evaluated_locally":
        _no_harm(sessions, world)
        _evaluate(sessions, world, "local", 1, value=None)
        session = sessions()
        try:
            session.execute(
                text("UPDATE raw_metrics SET user_id = NULL WHERE user_id = :u"),
                {"u": f"{world['users']}local-1"},
            )
            session.commit()
        finally:
            session.close()
    elif reason == "check_failed":
        _no_harm(sessions, world)

    if reason == "check_failed":
        with patch.object(rg, "read_groups", side_effect=RuntimeError("boom")):
            _tick(sessions, world)
    else:
        _tick(sessions, world)

    row = _guardrail(sessions, world)
    if reason in ("no_breach", "breached"):
        assert row.state == reason and row.reason is None
    else:
        assert (row.state, row.reason) == ("not_measured", reason)
    if reason in ("not_checked_yet", "evaluated_locally", "check_failed"):
        assert row.reading is None
        return
    assert set(row.reading) == READING_KEYS
    for treatment in row.reading["treatments"]:
        assert set(treatment) == TREATMENT_KEYS


def test_checked_at_is_the_tick_s_own_time(sessions, recording):
    world = _metric_world(sessions)
    _no_harm(sessions, world)
    moment = _now() - timedelta(hours=2, minutes=7)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment

    with patch("backend.app.core.rollout_scheduler.datetime", Clock):
        _tick(sessions, world)
    assert _guardrail(sessions, world).checked_at == moment


def test_the_pass_stops_at_its_budget_oldest_first(sessions, recording, monkeypatch):
    world = _world(
        sessions,
        guardrails=[{"name": f"G{i}", "action": "alert"} for i in range(3)],
    )
    _no_harm(sessions, world)
    oldest = world["guardrails"][2]
    _set(sessions, Guardrail, oldest, checked_at=_now() - timedelta(days=2))
    for other in world["guardrails"][:2]:
        _set(sessions, Guardrail, other, checked_at=_now() - timedelta(days=1))
    ticks = iter([0.0, 0.0, 61.0, 61.0, 61.0])
    real = rg.run_rollout_guardrail_pass

    def with_clock(db, now, **kwargs):
        return real(db, now, clock=lambda: next(ticks))

    monkeypatch.setattr(rg, "run_rollout_guardrail_pass", with_clock)
    _tick(sessions, world)

    checked = [_guardrail(sessions, world, i).checked_at for i in range(3)]
    assert checked[2] > _now() - timedelta(minutes=5)
    assert all(c < _now() - timedelta(hours=12) for c in checked[:2])


@pytest.mark.parametrize("zone", ["UTC", "Europe/Berlin", "America/Los_Angeles"])
def test_the_window_and_the_reconcile_read_the_same_rows_in_every_session_zone(
    db_session, recording, automatic_rollbacks, zone
):
    automatic_rollbacks(True)
    sessions = _factory(db_session, zone=zone)
    probe = sessions()
    try:
        probe.rollback()  # every connection of the tick is in the zone
        assert probe.execute(text("SHOW timezone")).scalar() == zone
    finally:
        probe.close()
    world = _world(sessions, percentage=20)
    # The stage started an hour ago; evaluations 10 minutes and events 5
    # minutes before the tick. Read in Berlin's offset (+1 h) they fall before
    # the window, in Los Angeles' (-8 h) after it: only naive UTC on both
    # sides reads them all.
    _evaluate(
        sessions, world, "off", 1000, value=0.0, at=_now() - timedelta(minutes=10)
    )
    _evaluate(sessions, world, "on", 1000, value=1.0, at=_now() - timedelta(minutes=10))
    _convert(sessions, world, "off", 200, received=_now() - timedelta(minutes=5))
    _convert(sessions, world, "on", 50, received=_now() - timedelta(minutes=5))

    def crash(*args, **kwargs):
        raise RuntimeError("the process stopped here")

    with patch.object(rg, "_mark_rolled_back", crash):
        _tick(sessions, world)
    row = _guardrail(sessions, world)
    assert row.state == "breached"
    assert row.reading["control_users"] == 1000
    assert row.reading["treatments"][0]["users"] == 1000
    _tick(sessions, world)
    assert _guardrail(sessions, world).action_result == "rolled_back"
