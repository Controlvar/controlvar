"""
A rollout schedule's guardrails (#2218, beta): how they are answered, and the
rollout scheduler's check of them.

**Stored.** A schedule's guardrails are rows of ``guardrails`` keyed by the
schedule's id, each naming its own conversion metric (``name``,
``event_name``, ``metric_type``, ``lower_is_better``). ``RolloutService``
writes them with the schedule; a PUT that sends ``guardrails`` (a draft or
paused schedule only) replaces them with new rows, each not checked yet.
:func:`guardrails_by_schedule` reads them for any number of schedules in one
query.

**Checked.** :func:`run_rollout_guardrail_pass` runs in each rollout
scheduler tick, before its schedule loop, with the tick's session and nothing
pending, in this order:

1. reconcile: a guardrail that is ``breached``, set to ``roll_back`` and has
   not acted, on a schedule of any status, whose own rollback record exists
   (``trigger_type`` ``guardrail``, its flag, a ``trigger_reason`` that
   starts ``guardrail <id> ``) is marked ``rolled_back``: the rollback
   committed and the mark did not. One transaction each;
2. the due guardrails, those of the active schedules the loop processes, the
   oldest ``checked_at`` first (never checked first), one at a time until
   ``PASS_BUDGET`` seconds have gone; a guardrail not reached keeps its last
   check, which the gate reads as not measured in this tick;
3. each one is a transaction of its own, under ``statement_timeout``
   ``STATEMENT_TIMEOUT``. The stage measured is :func:`measured_stage`'s;
   none started: ``not_measured`` / ``not_checked_yet``. Its window runs from
   the stage's start to the tick's time. Any evaluation of the flag in it
   that names no user (counts an SDK or relay reported): ``not_measured`` /
   ``evaluated_locally``. Otherwise the users compared are those whose
   evaluation in the window carries a value (the percentage rollout decided
   it): on if any of them was 1.0, off otherwise. A user converted when an
   event matching the guardrail's event name (``conversion_event_filter``)
   was received (``updated_at``) at or after their first evaluation in the
   window and at or before the tick's time. The groups go to
   ``guardrail_check.check_conversion_arms``, the off group as the control.
   ``state``, ``reason``, ``reading``, ``measured_stage_id`` and
   ``checked_at`` (the tick's own time) are written. A check that raises is
   rolled back and recorded as ``check_failed``, with no reading, in a
   transaction of its own;
4. a guardrail that is ``breached``, set to ``roll_back``, has not acted and
   is on a conversion metric acts, after that commit: the flag, the schedule
   and the guardrail are locked and read again (a lock wait is bounded by
   ``LOCK_TIMEOUT``); a schedule no longer active, or a guardrail that has
   acted, changes nothing. With automatic rollbacks off the schedule is
   paused (``automatic_rollbacks_off``); with nothing to lower
   (``safety_service.rollback_change``) too (``nothing_to_roll_back``);
   otherwise ``SafetyService.execute_rollback`` rolls the flag back to its
   safety configuration's ``rollback_percentage`` (trigger ``guardrail``, by
   the rollout scheduler), which also pauses the schedule, and a new
   transaction marks it ``rolled_back``. A rollback that fails, or a lock not
   taken in time, is ``failed`` and is tried again at the next check. A
   pause is written with its audit entry and the guardrail's mark, together;
5. an alert goes out once each time ``state:reason`` changes, claimed by an
   update of ``alerted`` that must change one row: ``breached`` and every
   not-measured reason but ``not_checked_yet`` write one
   ``guardrail_breached`` or ``guardrail_not_measured`` audit entry on the
   flag and one notification; ``no_breach`` sends nothing and is recorded so
   that the next breach alerts again. The act's own claim on ``acted_at``
   sends its notification too, so a rollback that succeeds after one that
   failed is announced. A notification that fails is not sent again.

The scheduler sends the notifications after these commits, then processes
its schedules; a metric-based stage there starts or completes only when
``rollout_scheduler.metric_gate_open`` finds every guardrail of its schedule
measured in this tick, on the same stage, with no breach.

``reading`` holds counts, rates and interval bounds only: never a user id or
an event id. Its keys are the experiment guardrail's (``READING_KEYS`` and,
for the one group compared with the control, ``TREATMENT_READING_KEYS``):
the control is the users the flag was off for, and the treatment, named
``on``, those it was on for.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import and_, case, func, text
from sqlalchemy.orm import Session

from backend.app.core.rollout_scheduler import measured_stage, stage_started_at
from backend.app.core.safety_scheduler import _rollback_target_percentage
from backend.app.models.audit_log import ActionType, EntityType
from backend.app.models.event import Event
from backend.app.models.feature_flag import FeatureFlag
from backend.app.models.guardrail import Guardrail
from backend.app.models.metrics.metric import MetricType, RawMetric
from backend.app.models.rollout_schedule import (
    RolloutSchedule,
    RolloutScheduleStatus,
    RolloutStage,
)
from backend.app.models.safety import RollbackTriggerType, SafetyRollbackRecord
from backend.app.schemas.rollout_schedule import ROLLOUT_GUARDRAIL_METRIC_TYPES
from backend.app.services.audit_service import (
    SYSTEM_ROLLOUT_SCHEDULER,
    AuditService,
    audit_changes,
    audit_snapshot,
)
from backend.app.services.event_matching import conversion_event_filter
from backend.app.services.experiment_guardrails import (
    _alerts,
    _claim,
    _not_measured_sentence,
    _percent,
    _users,
    episode,
    reading_of,
)
from backend.app.services.guardrail_check import (
    BREACHED,
    CHECK_FAILED,
    EVALUATED_LOCALLY,
    NOT_CHECKED_YET,
    NOT_MEASURED,
    check_conversion_arms,
)
from backend.app.services.rollout_service import RolloutService
from backend.app.services.safety_service import SafetyService, rollback_change
from backend.app.services.stale_flags import naive_utc
from backend.app.services.sufficient_stats_analysis import BinomialVariant

logger = logging.getLogger(__name__)

#: How long one tick's pass may check guardrails, in seconds.
PASS_BUDGET = 60.0
#: The statement timeout each guardrail's check runs under.
STATEMENT_TIMEOUT = "20s"
#: How long an act waits for another transaction's lock on the flag, the
#: schedule or the guardrail before it is ``failed`` and tried again.
LOCK_TIMEOUT = "5s"
#: The action that rolls the flag back.
ROLL_BACK = "roll_back"
#: ``action_result``: what an act did. Each pauses the schedule but
#: ``failed``, which changes nothing and is tried again at the next check.
ROLLED_BACK = "rolled_back"
NOTHING_TO_ROLL_BACK = "nothing_to_roll_back"
AUTOMATIC_ROLLBACKS_OFF = "automatic_rollbacks_off"
FAILED = "failed"
#: The two groups compared: the users the flag was off for (the control) and
#: those it was on for.
OFF = "off"
ON = "on"


# --- answered with the schedule -------------------------------------------------


def guardrails_by_schedule(
    db: Session, schedule_ids: Iterable[Any]
) -> Dict[Any, List[Guardrail]]:
    """Each schedule's guardrails, by name, keyed by schedule id, for
    *schedule_ids*: one query, none when there is no id."""
    ids = [schedule_id for schedule_id in schedule_ids if schedule_id is not None]
    if not ids:
        return {}
    rows = (
        db.query(Guardrail)
        .filter(Guardrail.rollout_schedule_id.in_(ids))
        .order_by(Guardrail.name, Guardrail.id)
        .all()
    )
    found: Dict[Any, List[Guardrail]] = {}
    for row in rows:
        found.setdefault(row.rollout_schedule_id, []).append(row)
    return found


# --- what a check reads -----------------------------------------------------------


def evaluated_locally(
    db: Session, flag_id: Any, start: datetime, end: datetime
) -> bool:
    """Whether any evaluation of the flag from *start* to *end* names no user:
    counts an SDK or a relay reported for flags evaluated in the app. The
    times are compared as the naive UTC the column holds."""
    row = (
        db.query(RawMetric.id)
        .filter(
            RawMetric.feature_flag_id == flag_id,
            RawMetric.metric_type == MetricType.FLAG_EVALUATION.value,
            RawMetric.user_id.is_(None),
            RawMetric.timestamp >= naive_utc(start),
            RawMetric.timestamp <= naive_utc(end),
        )
        .limit(1)
        .first()
    )
    return row is not None


def read_groups(
    db: Session, flag_id: Any, event_name: str, start: datetime, end: datetime
) -> Tuple[Dict[str, Tuple[int, int]], Optional[datetime]]:
    """The users the percentage rollout served the flag to (``on``) and not
    (``off``) from *start* to *end*, each ``(users, converted)``, and when
    the newest of their conversions was received (aware UTC, at most *end*),
    in one statement.

    A user is in the window when an evaluation of theirs in it carries a
    value: on when any of them is 1.0. They converted when an event
    matching *event_name* was received at or after their first such
    evaluation and at or before *end*. Every time is compared as the naive
    UTC the columns hold, so the session's time zone changes nothing.
    """
    low, high = naive_utc(start), naive_utc(end)
    cohort = (
        db.query(
            RawMetric.user_id.label("user_id"),
            func.min(RawMetric.timestamp).label("first_at"),
            func.max(case((RawMetric.value == 1.0, 1), else_=0)).label("is_on"),
        )
        .filter(
            RawMetric.feature_flag_id == flag_id,
            RawMetric.metric_type == MetricType.FLAG_EVALUATION.value,
            RawMetric.user_id.isnot(None),
            RawMetric.value.isnot(None),
            RawMetric.timestamp >= low,
            RawMetric.timestamp <= high,
        )
        .group_by(RawMetric.user_id)
        .subquery("cohort")
    )
    # Each user once, with their newest conversion in the window or NULL:
    # the cohort is read once, and each user's events through the index on
    # events.user_id.
    per_user = (
        db.query(
            cohort.c.is_on.label("is_on"),
            func.max(Event.updated_at).label("converted_at"),
        )
        .select_from(cohort)
        .outerjoin(
            Event,
            and_(
                Event.user_id == cohort.c.user_id,
                conversion_event_filter(event_name),
                Event.updated_at >= cohort.c.first_at,
                Event.updated_at <= high,
            ),
        )
        .group_by(cohort.c.user_id, cohort.c.is_on)
        .subquery("per_user")
    )
    rows = (
        db.query(
            per_user.c.is_on,
            func.count(),
            func.count(per_user.c.converted_at),
            func.max(per_user.c.converted_at),
        )
        .group_by(per_user.c.is_on)
        .all()
    )
    groups = {OFF: (0, 0), ON: (0, 0)}
    newest: Optional[datetime] = None
    for is_on, users, conversions, received in rows:
        groups[ON if is_on else OFF] = (int(users), int(conversions))
        if received is not None and (newest is None or received > newest):
            newest = received
    if newest is not None:
        if newest.tzinfo is None:
            newest = newest.replace(tzinfo=timezone.utc)
        newest = min(newest, end)
    return groups, newest


# --- the alert -----------------------------------------------------------------


def ending(
    action_result: Optional[str],
    *,
    flag_key: str,
    schedule_name: str,
    previous_percentage: Optional[int] = None,
    new_percentage: Optional[int] = None,
    deactivated: bool = False,
) -> str:
    """The alert's last sentence: what the check did."""
    if action_result == ROLLED_BACK:
        if deactivated:
            return (
                f"Flag “{flag_key}” turned off and rolled back from "
                f"{previous_percentage}% to 0%; schedule “{schedule_name}” paused."
            )
        return (
            f"Flag “{flag_key}” rolled back from {previous_percentage}% to "
            f"{new_percentage}%; schedule “{schedule_name}” paused."
        )
    if action_result == AUTOMATIC_ROLLBACKS_OFF:
        return (
            "Automatic rollbacks are off (Admin → Safety), so the flag was not "
            f"rolled back; schedule “{schedule_name}” paused."
        )
    if action_result == NOTHING_TO_ROLL_BACK:
        return (
            "The flag was already at or below its rollback percentage; "
            f"schedule “{schedule_name}” paused."
        )
    if action_result == FAILED:
        return "The rollback failed; it is tried again at the next check."
    return "Nothing was changed."


#: The ``evaluated_locally`` sentence.
EVALUATED_LOCALLY_SENTENCE = (
    "This flag is evaluated in your app (local evaluation or a relay), which "
    "reports counts without user ids, so users with and without it cannot be "
    "compared."
)


def alert_text(
    *,
    guardrail_name: str,
    schedule_name: str,
    flag_key: str,
    event_name: str,
    state: str,
    reason: Optional[str],
    reading: Optional[Dict[str, Any]],
    max_harm_percent: float,
    min_users: int,
    closing: str,
) -> str:
    """The alert for one rollout guardrail check, as Slack and the webhook
    show it; *closing* is :func:`ending`'s sentence."""
    where = (
        f"“{guardrail_name}” on rollout schedule “{schedule_name}” of flag “{flag_key}”"
    )
    if state == BREACHED:
        reading = reading or {}
        harmed = next(
            (t for t in reading.get("treatments") or [] if t.get("breached")), {}
        )
        difference = harmed.get("difference") or 0.0
        relative = harmed.get("relative_difference_percent")
        fewest = min(
            (u for u in (reading.get("control_users"), harmed.get("users")) if u),
            default=None,
        )
        said = (
            f"Guardrail breached: {where}: "
            f"{_percent(None if relative is None else abs(relative))} "
            f"{'lower' if difference < 0 else 'higher'} with the flag on than "
            f"off (threshold {max_harm_percent:g}%), {_users(fewest)} users per "
            "group."
        )
    elif reason == EVALUATED_LOCALLY:
        said = f"Guardrail not measured: {where}: {EVALUATED_LOCALLY_SENTENCE}"
    else:
        said = f"Guardrail not measured: {where}: " + _not_measured_sentence(
            reason, reading, event_name, min_users
        )
    return f"{said} {closing}"


# --- the scheduler's pass -------------------------------------------------------


def _monotonic() -> float:
    return time.monotonic()


@dataclass
class RolloutGuardrailPass:
    """What one pass did. ``alerts`` are the notifications to send, each the
    keyword arguments of ``NotificationService.notify_rollout_guardrail``."""

    checked: int = 0
    failed: int = 0
    unreached: int = 0
    reconciled: int = 0
    acted: int = 0
    alerts: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class _Context:
    """What the alert and the act name, read in the check's transaction."""

    guardrail_id: Any
    guardrail_name: str
    event_name: str
    action: str
    max_harm_percent: float
    min_users: int
    schedule_id: Any
    schedule_name: str
    flag_id: Any
    flag_key: str
    flag_name: str


@dataclass
class _Outcome:
    alert: Optional[Dict[str, Any]]
    acts: bool
    context: _Context


def _end(db: Session) -> None:
    """Roll ``db`` back; a failure to do so never hides the error at hand."""
    try:
        db.rollback()
    except Exception:
        logger.exception("Rolling back a rollout guardrail's transaction failed")


def due_guardrails(db: Session, current_time: datetime) -> List[Any]:
    """The ids of the guardrails to check: of the active schedules the
    scheduler processes in this tick (no end, or one after *current_time*),
    the oldest ``checked_at`` first, never checked first."""
    rows = (
        db.query(Guardrail.id)
        .join(RolloutSchedule, RolloutSchedule.id == Guardrail.rollout_schedule_id)
        .filter(
            RolloutSchedule.status == RolloutScheduleStatus.ACTIVE,
            (RolloutSchedule.end_date.is_(None))
            | (RolloutSchedule.end_date > current_time),
        )
        .order_by(Guardrail.checked_at.asc().nulls_first(), Guardrail.id)
        .all()
    )
    return [row[0] for row in rows]


def run_rollout_guardrail_pass(
    db: Session,
    current_time: datetime,
    *,
    budget: float = PASS_BUDGET,
    clock: Optional[Callable[[], float]] = None,
) -> RolloutGuardrailPass:
    """Reconcile, then check the due guardrails and act (see the module
    docstring) with *db*, which has nothing pending. *current_time* is the
    tick's own time, written as each ``checked_at``; *clock* measures the
    budget (``time.monotonic``). Raises only when reading the due
    guardrails fails; the scheduler then rolls back and goes on."""
    clock = clock or _monotonic
    work = RolloutGuardrailPass()
    try:
        _reconcile(db, current_time, work)
    except Exception as error:
        _end(db)
        logger.error("Reconciling rollout guardrails failed (%s)", type(error).__name__)
    ids = due_guardrails(db, current_time)
    # The read ends here; each guardrail is a transaction of its own.
    db.rollback()
    started = clock()
    for index, guardrail_id in enumerate(ids):
        if clock() - started >= budget:
            work.unreached = len(ids) - index
            logger.warning(
                "Rollout guardrail pass stopped at its %ss budget; %d guardrails "
                "wait for the next tick",
                budget,
                work.unreached,
            )
            break
        _check_one(db, guardrail_id, current_time, work)
    return work


def _set_statement_timeout(db: Session) -> None:
    # The value is the module constant above, never request data.
    db.execute(text(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'"))  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text  # fmt: skip


def _set_lock_timeout(db: Session) -> None:
    db.execute(
        text("SELECT set_config('lock_timeout', :timeout, true)"),
        {"timeout": LOCK_TIMEOUT},
    )


def _read(
    db: Session, guardrail_id: Any
) -> Tuple[
    Optional[Guardrail],
    Optional[RolloutSchedule],
    Optional[FeatureFlag],
    List[RolloutStage],
]:
    """The guardrail, its schedule, the schedule's flag and its stages, read
    from the database (``populate_existing``)."""
    guardrail = (
        db.query(Guardrail)
        .filter(Guardrail.id == guardrail_id)
        .populate_existing()
        .one_or_none()
    )
    if guardrail is None or guardrail.rollout_schedule_id is None:
        return None, None, None, []
    schedule = (
        db.query(RolloutSchedule)
        .filter(RolloutSchedule.id == guardrail.rollout_schedule_id)
        .populate_existing()
        .one_or_none()
    )
    if schedule is None:
        return guardrail, None, None, []
    flag = (
        db.query(FeatureFlag)
        .filter(FeatureFlag.id == schedule.feature_flag_id)
        .populate_existing()
        .one_or_none()
    )
    stages = (
        db.query(RolloutStage)
        .filter(RolloutStage.rollout_schedule_id == schedule.id)
        .populate_existing()
        .all()
    )
    return guardrail, schedule, flag, stages


def _checkable(
    schedule: Optional[RolloutSchedule],
    flag: Optional[FeatureFlag],
    current_time: datetime,
) -> bool:
    """An active schedule the loop processes in this tick, with its flag."""
    if schedule is None or flag is None:
        return False
    if schedule.status != RolloutScheduleStatus.ACTIVE:
        return False
    end = schedule.end_date
    if end is not None:
        if end.tzinfo is None:
            end = end.replace(tzinfo=timezone.utc)
        if end <= current_time:
            return False
    return True


def _context(
    guardrail: Guardrail, schedule: RolloutSchedule, flag: FeatureFlag
) -> _Context:
    return _Context(
        guardrail_id=guardrail.id,
        guardrail_name=guardrail.name or "",
        event_name=guardrail.event_name or "",
        action=guardrail.action,
        max_harm_percent=guardrail.max_harm_percent,
        min_users=guardrail.min_users,
        schedule_id=schedule.id,
        schedule_name=schedule.name,
        flag_id=flag.id,
        flag_key=flag.key,
        flag_name=flag.name or flag.key,
    )


def _check_one(
    db: Session, guardrail_id: Any, current_time: datetime, work: RolloutGuardrailPass
) -> None:
    """One guardrail, in a transaction of its own; then its act, if any."""
    try:
        outcome = _check_and_record(db, guardrail_id, current_time)
        db.commit()
    except Exception as error:
        _end(db)
        work.failed += 1
        logger.warning(
            "Rollout guardrail %s could not be checked (%s); recorded as check_failed",
            guardrail_id,
            type(error).__name__,
        )
        try:
            outcome = _record_failure(db, guardrail_id, current_time)
            db.commit()
        except Exception as again:
            _end(db)
            logger.error(
                "Rollout guardrail %s: check_failed could not be recorded (%s)",
                guardrail_id,
                type(again).__name__,
            )
            return
    if outcome is None:
        return
    work.checked += 1
    if outcome.alert is not None:
        work.alerts.append(outcome.alert)
    if outcome.acts:
        alert = _act(db, outcome.context, current_time)
        if alert is not None:
            work.acted += 1
            work.alerts.append(alert)


def _check_and_record(
    db: Session, guardrail_id: Any, current_time: datetime
) -> Optional[_Outcome]:
    """Step 3 of the module docstring, in the caller's transaction."""
    _set_statement_timeout(db)
    guardrail, schedule, flag, stages = _read(db, guardrail_id)
    if guardrail is None or not _checkable(schedule, flag, current_time):
        return None
    context = _context(guardrail, schedule, flag)
    measured = measured_stage(stages)
    start = stage_started_at(measured) if measured is not None else None
    if guardrail.metric_type not in ROLLOUT_GUARDRAIL_METRIC_TYPES:
        # Stored by a hand or an older release: never measured, never acts.
        return _record(
            db,
            guardrail,
            context,
            current_time,
            state=NOT_MEASURED,
            reason=CHECK_FAILED,
            reading=None,
            measured_stage_id=measured.id if measured is not None else None,
            acts=False,
        )
    if measured is None or start is None:
        return _record(
            db,
            guardrail,
            context,
            current_time,
            state=NOT_MEASURED,
            reason=NOT_CHECKED_YET,
            reading=None,
            measured_stage_id=None,
            acts=False,
        )
    if evaluated_locally(db, flag.id, start, current_time):
        return _record(
            db,
            guardrail,
            context,
            current_time,
            state=NOT_MEASURED,
            reason=EVALUATED_LOCALLY,
            reading=None,
            measured_stage_id=measured.id,
            acts=False,
        )
    groups, newest = read_groups(db, flag.id, guardrail.event_name, start, current_time)
    check = check_conversion_arms(
        [
            (BinomialVariant(OFF, OFF, True), *groups[OFF]),
            (BinomialVariant(ON, ON, False), *groups[ON]),
        ],
        lower_is_better=bool(guardrail.lower_is_better),
        max_harm_percent=guardrail.max_harm_percent,
        min_users=guardrail.min_users,
        newest_event_at=newest,
        now=current_time,
    )
    acts = (
        check.state == BREACHED
        and guardrail.action == ROLL_BACK
        and guardrail.acted_at is None
        and guardrail.metric_type in ROLLOUT_GUARDRAIL_METRIC_TYPES
    )
    return _record(
        db,
        guardrail,
        context,
        current_time,
        state=check.state,
        reason=check.reason,
        reading=reading_of(check, newest),
        measured_stage_id=measured.id,
        acts=acts,
    )


def _record_failure(
    db: Session, guardrail_id: Any, current_time: datetime
) -> Optional[_Outcome]:
    """``not_measured``, ``check_failed``, with no reading, after a check
    that raised and was rolled back."""
    _set_statement_timeout(db)
    guardrail, schedule, flag, stages = _read(db, guardrail_id)
    if guardrail is None or not _checkable(schedule, flag, current_time):
        return None
    measured = measured_stage(stages)
    return _record(
        db,
        guardrail,
        _context(guardrail, schedule, flag),
        current_time,
        state=NOT_MEASURED,
        reason=CHECK_FAILED,
        reading=None,
        measured_stage_id=measured.id if measured is not None else None,
        acts=False,
    )


def _record(
    db: Session,
    guardrail: Guardrail,
    context: _Context,
    current_time: datetime,
    *,
    state: str,
    reason: Optional[str],
    reading: Optional[Dict[str, Any]],
    measured_stage_id: Any,
    acts: bool,
) -> _Outcome:
    """Write the check; alert now unless it acts (the act claims it)."""
    guardrail.state = state
    guardrail.reason = reason
    guardrail.reading = reading
    guardrail.checked_at = current_time
    guardrail.measured_stage_id = measured_stage_id
    if guardrail.acted_at is None:
        # A ``failed`` act is tried again at this check, or no longer due.
        guardrail.action_result = None
    db.flush()
    alert = None
    if not acts:
        alert = _alert(db, context, state=state, reason=reason, reading=reading)
    return _Outcome(alert=alert, acts=acts, context=context)


def _alert(
    db: Session,
    context: _Context,
    *,
    state: str,
    reason: Optional[str],
    reading: Optional[Dict[str, Any]],
    action_result: Optional[str] = None,
    acted: bool = False,
    previous_percentage: Optional[int] = None,
    new_percentage: Optional[int] = None,
    deactivated: bool = False,
    rollback_reason: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Claim the alert for ``state:reason`` and, when it is claimed and
    alerted, write its audit entry on the flag. The notification's keyword
    arguments when the claim alerts or *acted* (the act's own claim on
    ``acted_at`` succeeded), else None."""
    now = episode(state, reason)
    claimed = _claim(
        db,
        context.guardrail_id,
        Guardrail.alerted.is_distinct_from(now),
        alerted=now,
    ) and _alerts(state, reason)
    if claimed:
        entry = {
            "actor": SYSTEM_ROLLOUT_SCHEDULER,
            "entity_type": EntityType.FEATURE_FLAG,
            "entity_id": context.flag_id,
            "entity_name": context.flag_name,
            "after": {
                "guardrail_id": str(context.guardrail_id),
                "rollout_schedule_id": str(context.schedule_id),
                "state": state,
                "reason": reason,
            },
            "reason": (
                f"guardrail {context.guardrail_id} “{context.guardrail_name}” "
                f"on rollout schedule “{context.schedule_name}”: "
                + (state if reason is None else f"{state} ({reason})")
            ),
        }
        if state == BREACHED:
            AuditService.record_in_savepoint(
                db, action=ActionType.GUARDRAIL_BREACHED, **entry
            )
        else:
            AuditService.record_in_savepoint(
                db, action=ActionType.GUARDRAIL_NOT_MEASURED, **entry
            )
    if not (claimed or acted):
        return None
    return {
        "feature_flag_id": str(context.flag_id),
        "feature_flag_key": context.flag_key,
        "rollout_schedule_id": str(context.schedule_id),
        "rollout_schedule_name": context.schedule_name,
        "guardrail_id": str(context.guardrail_id),
        "guardrail_name": context.guardrail_name,
        "event_name": context.event_name,
        "state": state,
        "reason": reason,
        "action": context.action,
        "action_result": action_result,
        "reading": reading,
        "message": alert_text(
            guardrail_name=context.guardrail_name,
            schedule_name=context.schedule_name,
            flag_key=context.flag_key,
            event_name=context.event_name,
            state=state,
            reason=reason,
            reading=reading,
            max_harm_percent=context.max_harm_percent,
            min_users=context.min_users,
            closing=ending(
                action_result,
                flag_key=context.flag_key,
                schedule_name=context.schedule_name,
                previous_percentage=previous_percentage,
                new_percentage=new_percentage,
                deactivated=deactivated,
            ),
        ),
        "rollback_reason": rollback_reason,
    }


# --- acting -------------------------------------------------------------------


def rollback_reason(context: _Context) -> str:
    """The rollback record's ``trigger_reason`` and its audit entry's reason.
    It starts ``guardrail <id> ``, which is how the reconcile finds it."""
    return (
        f"guardrail {context.guardrail_id} “{context.guardrail_name}” breached "
        f"on rollout schedule “{context.schedule_name}”"
    )


def _locked(
    db: Session, context: _Context
) -> Tuple[Optional[FeatureFlag], Optional[RolloutSchedule], Optional[Guardrail]]:
    """The flag, then the schedule, then the guardrail, each locked and read
    again (``populate_existing``): the order every other writer takes the
    flag and the schedule in."""
    flag = (
        db.query(FeatureFlag)
        .filter(FeatureFlag.id == context.flag_id)
        .populate_existing()
        .with_for_update()
        .one_or_none()
    )
    schedule = (
        db.query(RolloutSchedule)
        .filter(RolloutSchedule.id == context.schedule_id)
        .populate_existing()
        .with_for_update()
        .one_or_none()
    )
    guardrail = (
        db.query(Guardrail)
        .filter(Guardrail.id == context.guardrail_id)
        .populate_existing()
        .with_for_update()
        .one_or_none()
    )
    return flag, schedule, guardrail


def _act(db: Session, context: _Context, current_time: datetime) -> Optional[dict]:
    """Step 4 of the module docstring. The notification for it, or None."""
    try:
        db.commit()
        _set_lock_timeout(db)
        flag, schedule, guardrail = _locked(db, context)
        if (
            flag is None
            or schedule is None
            or guardrail is None
            or schedule.status != RolloutScheduleStatus.ACTIVE
            or guardrail.acted_at is not None
            or guardrail.state != BREACHED
            or guardrail.action != ROLL_BACK
            or guardrail.metric_type not in ROLLOUT_GUARDRAIL_METRIC_TYPES
        ):
            # Paused, re-armed or acted while the check ran: nothing is
            # written over that.
            _end(db)
            return None
        reading = guardrail.reading
        settings = SafetyService.get_safety_settings_record(db)
        if settings is None or not settings.enable_automatic_rollbacks:
            return _pause(
                db, context, flag, reading, AUTOMATIC_ROLLBACKS_OFF, current_time
            )
        target = _rollback_target_percentage(
            SafetyService.get_feature_flag_safety_config_record(db, flag.id)
        )
        if rollback_change(flag, target) is None:
            return _pause(
                db, context, flag, reading, NOTHING_TO_ROLL_BACK, current_time
            )
        reason = rollback_reason(context)
        result = SafetyService(db).execute_rollback(
            db,
            flag.id,
            reason=reason,
            trigger_type=RollbackTriggerType.GUARDRAIL,
            target_percentage=target,
            actor=SYSTEM_ROLLOUT_SCHEDULER,
        )
    except Exception as error:
        _end(db)
        logger.warning(
            "Rollout guardrail %s could not act (%s); tried again at the next check",
            context.guardrail_id,
            type(error).__name__,
        )
        return _record_failed(db, context, current_time)
    if not result.success:
        return _record_failed(db, context, current_time)
    details = result.details or {}
    return _mark_rolled_back(
        db,
        context,
        current_time,
        previous_percentage=result.previous_percentage,
        new_percentage=result.new_percentage,
        deactivated=bool(details.get("deactivated")),
        rollback_reason_=reason,
    )


def _pause(
    db: Session,
    context: _Context,
    flag: FeatureFlag,
    reading: Optional[Dict[str, Any]],
    action_result: str,
    current_time: datetime,
) -> Optional[dict]:
    """Pause the schedule, with its audit entry and the guardrail's mark, in
    one commit (``pause_rollout_schedule``'s ``record``)."""
    before = audit_snapshot(EntityType.FEATURE_FLAG, flag)
    said: Dict[str, Any] = {}

    def record() -> None:
        with AuditService.audit_with_change(
            db,
            action=ActionType.FEATURE_FLAG_UPDATE,
            entity_type=EntityType.FEATURE_FLAG,
            entity_id=context.flag_id,
        ):
            after = audit_snapshot(EntityType.FEATURE_FLAG, flag)
            old_value, new_value = audit_changes(before, after)
            AuditService.record(
                db,
                actor=SYSTEM_ROLLOUT_SCHEDULER,
                action=ActionType.FEATURE_FLAG_UPDATE,
                entity_type=EntityType.FEATURE_FLAG,
                entity_id=context.flag_id,
                entity_name=context.flag_name,
                before=old_value,
                after=new_value,
                reason=(
                    f"rollout schedule paused by guardrail {context.guardrail_id} "
                    f"“{context.guardrail_name}”: {action_result}"
                ),
            )
        if not _claim(
            db,
            context.guardrail_id,
            Guardrail.acted_at.is_(None),
            acted_at=current_time,
            action_result=action_result,
        ):
            raise RuntimeError("the guardrail has acted")
        said["alert"] = _alert(
            db,
            context,
            state=BREACHED,
            reason=None,
            reading=reading,
            action_result=action_result,
            acted=True,
        )

    try:
        RolloutService.pause_rollout_schedule(db, context.schedule_id, record=record)
    except Exception as error:
        _end(db)
        logger.warning(
            "Rollout guardrail %s could not pause its schedule (%s); tried "
            "again at the next check",
            context.guardrail_id,
            type(error).__name__,
        )
        return _record_failed(db, context, current_time)
    return said.get("alert")


def _mark_rolled_back(
    db: Session,
    context: _Context,
    current_time: datetime,
    *,
    previous_percentage: Optional[int],
    new_percentage: Optional[int],
    deactivated: bool,
    rollback_reason_: str,
) -> Optional[dict]:
    """After the rollback committed: claim ``acted_at`` and
    ``rolled_back``, then the alert, in a transaction of their own."""
    try:
        if not _claim(
            db,
            context.guardrail_id,
            Guardrail.acted_at.is_(None),
            acted_at=current_time,
            action_result=ROLLED_BACK,
        ):
            _end(db)
            return None
        guardrail = (
            db.query(Guardrail)
            .filter(Guardrail.id == context.guardrail_id)
            .populate_existing()
            .one()
        )
        alert = _alert(
            db,
            context,
            state=BREACHED,
            reason=None,
            reading=guardrail.reading,
            action_result=ROLLED_BACK,
            acted=True,
            previous_percentage=previous_percentage,
            new_percentage=new_percentage,
            deactivated=deactivated,
            rollback_reason=rollback_reason_,
        )
        db.commit()
        return alert
    except Exception as error:
        _end(db)
        logger.error(
            "Rollout guardrail %s rolled its flag back and could not be marked "
            "(%s); the next check marks it",
            context.guardrail_id,
            type(error).__name__,
        )
        return None


def _record_failed(
    db: Session, context: _Context, current_time: datetime
) -> Optional[dict]:
    """``failed`` in a transaction of its own: nothing changed and
    ``acted_at`` stays empty, so the next check tries again. Alerts once."""
    try:
        guardrail = (
            db.query(Guardrail)
            .filter(Guardrail.id == context.guardrail_id)
            .populate_existing()
            .one_or_none()
        )
        if guardrail is None or guardrail.acted_at is not None:
            _end(db)
            return None
        guardrail.action_result = FAILED
        db.flush()
        alert = _alert(
            db,
            context,
            state=BREACHED,
            reason=None,
            reading=guardrail.reading,
            action_result=FAILED,
        )
        db.commit()
        return alert
    except Exception as error:
        _end(db)
        logger.error(
            "Rollout guardrail %s: failed could not be recorded (%s)",
            context.guardrail_id,
            type(error).__name__,
        )
        return None


# --- reconcile -----------------------------------------------------------------


def _reconcile(db: Session, current_time: datetime, work: RolloutGuardrailPass) -> None:
    """Step 1 of the module docstring: a guardrail whose rollback committed
    and whose mark did not is marked from its own rollback record, so a
    re-activated schedule does not roll the flag back twice."""
    rows = (
        db.query(Guardrail.id)
        .filter(
            Guardrail.rollout_schedule_id.isnot(None),
            Guardrail.state == BREACHED,
            Guardrail.action == ROLL_BACK,
            Guardrail.acted_at.is_(None),
        )
        .all()
    )
    db.rollback()
    for (guardrail_id,) in rows:
        try:
            guardrail, schedule, flag, _ = _read(db, guardrail_id)
            if guardrail is None or schedule is None or flag is None:
                _end(db)
                continue
            record = (
                db.query(SafetyRollbackRecord)
                .filter(
                    SafetyRollbackRecord.trigger_type
                    == RollbackTriggerType.GUARDRAIL.value,
                    SafetyRollbackRecord.feature_flag_id == flag.id,
                    SafetyRollbackRecord.trigger_reason.startswith(
                        f"guardrail {guardrail_id} ", autoescape=True
                    ),
                )
                .order_by(SafetyRollbackRecord.created_at.desc())
                .first()
            )
            if record is None:
                _end(db)
                continue
            context = _context(guardrail, schedule, flag)
            alert = _mark_rolled_back(
                db,
                context,
                current_time,
                previous_percentage=record.previous_percentage,
                new_percentage=record.target_percentage,
                deactivated=record.target_percentage == 0,
                rollback_reason_=record.trigger_reason,
            )
            if alert is not None:
                work.reconciled += 1
                work.alerts.append(alert)
        except Exception as error:
            _end(db)
            logger.error(
                "Rollout guardrail %s could not be reconciled (%s)",
                guardrail_id,
                type(error).__name__,
            )
