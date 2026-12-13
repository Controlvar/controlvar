"""Alert hooks: an outside monitor's alert rolls the hook's flags back (#2217).

Managing hooks
--------------
A superuser creates a hook with a unique name, the flags it covers, the
percentage an alert rolls them back to and whether it is active. It covers
flags by key (``flag_keys``, stored as the flags' ids), by tag (``tags``), or
both, and must cover at least one flag when it is created, and when a change
sends ``flag_keys`` or ``tags``. Its token is made once and only its digest is
stored. Each create, change and delete writes its audit entry
(``alert_hook_create``, ``alert_hook_update``, ``alert_hook_delete``) in the
change's own transaction; no entry holds the token or its digest.

The flags a hook covers (:func:`covered_flags`)
-----------------------------------------------
The flags in ``flag_ids`` that still exist, and every flag whose ``tags`` is a
JSON array holding one of the hook's tags exactly (JSONB containment: case and
spaces count, ``*`` is only the character, and a flag whose tags are NULL, a
string or an object is never covered by tag). Each flag once, by id. A hook
with no tags covers no flag by tag. Create's check, every answer's
``covered_flags`` and an alert all read this one function, so a flag tagged
after the hook was made is covered from the next alert.

Receiving an alert (:func:`receive_alert`)
------------------------------------------
The route has already checked the hook and its token, and the body. Then, in
this order:

* an ``alert_id`` the hook remembers: ``duplicate``, nothing written;
* ``resolved``: only ``last_received_at`` and ``last_result`` are written;
* a hook that covers no flag now (no flag has its keys or tags): ``no_flags``,
  the same;
* an inactive hook: ``inactive``, the same, listing the flags it would act on;
* otherwise each covered flag, in id order, is acted on in transactions of
  its own (:func:`act_on_flag`). With automatic rollbacks on, a flag with
  something to lower is rolled back through
  ``SafetyService.execute_rollback`` (trigger ``alert_hook``, by
  ``system:alert-hook``), which also pauses its active rollout schedules; a
  flag with nothing to lower has each active rollout schedule paused. With
  automatic rollbacks off nothing is rolled back and each active rollout
  schedule is paused.

Every flag done, the alert id goes to the front of the hook's
``recent_alert_ids`` (the last 20), so a copy changes nothing, and the answer
is 200. A flag that could not be changed answers 503 with the id not
remembered: the monitor's retry finishes what is left. Then one Slack alert
and webhook event goes out per flag rolled back.

The alert's ``title`` is kept in ``last_result`` only: never in a reason, an
audit entry, a Slack alert or a log line. The hook's tags are in no reason,
Slack alert, webhook event or log line either: only in its own audit entries
and answers.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple
from uuid import UUID, uuid4

from fastapi import HTTPException, status
from sqlalchemy import or_, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.core.alert_hook_tokens import generate_token, hash_token
from backend.app.core.config import settings
from backend.app.core.logger import failure_detail, failure_label
from backend.app.core.logging import get_logger
from backend.app.models.alert_hook import NAME_UNIQUE, AlertHook
from backend.app.models.audit_log import ActionType, EntityType
from backend.app.models.feature_flag import FeatureFlag
from backend.app.models.rollout_schedule import (
    RolloutSchedule,
    RolloutScheduleStatus,
)
from backend.app.models.safety import RollbackTriggerType
from backend.app.schemas.alert_hook import (
    AlertFlagResult,
    AlertHookAlert,
    AlertHookAnswer,
    AlertHookCreate,
    AlertHookUpdate,
)
from backend.app.services.audit_service import (
    SYSTEM_ALERT_HOOK,
    AuditService,
    audit_changes,
    audit_identity,
    audit_snapshot,
)
from backend.app.services.notification_service import NotificationService
from backend.app.services.rollout_service import RolloutService
from backend.app.services.safety_service import SafetyService, rollback_change

logger = get_logger(__name__)

#: How many alert ids a hook remembers.
RECENT_ALERT_IDS_MAX = 20
#: How long acting on one flag waits for another request's lock on the flag
#: or its schedules before that flag is reported ``failed``.
FLAG_LOCK_TIMEOUT = "5s"
#: What a create or a change answers, with 500, when the database refuses the
#: row for anything but a taken name.
WRITE_FAILED = "Could not save the alert hook"

ACTED = "acted"
DUPLICATE = "duplicate"
RESOLVED = "resolved"
INACTIVE = "inactive"
AUTOMATIC_ROLLBACKS_OFF = "automatic_rollbacks_off"
NO_FLAGS = "no_flags"
PARTIAL = "partial"

ROLLED_BACK = "rolled_back"
PAUSED = "paused"
UNCHANGED = "unchanged"
FAILED = "failed"
SKIPPED = "skipped"

#: The answer's message for each outcome. ``{alert_id}`` is the alert's own
#: id, which its pattern limits to letters, digits and ``._:-``.
MESSAGES = {
    ACTED: "Alert '{alert_id}' acted on every flag this hook covers.",
    DUPLICATE: (
        "Alert '{alert_id}' was already received by this hook; nothing changed."
    ),
    RESOLVED: (
        "A resolved alert changes nothing: turning a flag back on is a person's step."
    ),
    INACTIVE: (
        "This hook is inactive: nothing was changed. Set is_active to true to "
        "act on these flags."
    ),
    AUTOMATIC_ROLLBACKS_OFF: (
        "Automatic rollbacks are off (Admin, Safety), so no flag was rolled "
        "back; the flags' active rollout schedules were paused."
    ),
    NO_FLAGS: "This hook covers no flag now: no flag has its keys or tags.",
    PARTIAL: (
        "Some flags could not be changed. The alert was not recorded as "
        "received: sending it again finishes the rest."
    ),
}


# --- managing hooks -------------------------------------------------------------


class FlagKeyUnknown(Exception):
    """A key in ``flag_keys`` that no flag has."""

    def __init__(self, key: str, index: int) -> None:
        super().__init__("unknown flag key")
        self.key = key
        self.index = index


class HookNameTaken(Exception):
    """Another alert hook has this name."""

    def __init__(self, name: str) -> None:
        super().__init__("alert hook name taken")
        self.name = name


class HookNotFound(Exception):
    """No alert hook has this id."""


class NoKeysOrTags(Exception):
    """The hook would name no flag key and no tag."""


class CoversNoFlag(Exception):
    """No flag has the hook's keys or tags: it would cover no flag."""


def alert_url_path(hook_id: Any) -> str:
    """Where a hook's alerts go, after the API's address."""
    return f"{settings.API_V1_STR}/safety/alerts/{hook_id}"


def automatic_rollbacks_enabled(db: Session) -> bool:
    """Whether the global switch for automatic rollbacks is on (off with no
    settings row, as the safety monitor reads it)."""
    record = SafetyService.get_safety_settings_record(db)
    return bool(record is not None and record.enable_automatic_rollbacks)


def flag_ids_for_keys(db: Session, keys: Sequence[str]) -> List[str]:
    """The ids of the flags with these keys, in the keys' order, each once.

    Raises ``FlagKeyUnknown`` for the first key no flag has.
    """
    rows = db.query(FeatureFlag.id, FeatureFlag.key).filter(
        FeatureFlag.key.in_(list(set(keys)))
    )
    by_key = {row.key: str(row.id) for row in rows}
    ids: List[str] = []
    for index, key in enumerate(keys):
        flag_id = by_key.get(key)
        if flag_id is None:
            raise FlagKeyUnknown(key, index)
        if flag_id not in ids:
            ids.append(flag_id)
    return ids


def _uuids(values: Any) -> List[UUID]:
    found: List[UUID] = []
    for value in values or ():
        try:
            found.append(UUID(str(value)))
        except ValueError:
            continue
    return found


def _tags(values: Any) -> List[str]:
    """A hook's tags as stored: its strings, each once."""
    if not isinstance(values, list):
        return []
    return list(dict.fromkeys(value for value in values if isinstance(value, str)))


def covered_flags(db: Session, flag_ids: Any, tags: Any) -> List[Tuple[UUID, str]]:
    """``(id, key)`` of each flag a hook with these ids and tags covers now:
    each flag in *flag_ids* that still exists, and each flag whose ``tags``
    array holds one of *tags* exactly. Each flag once, by id.

    No tags, no tag clause: an empty ``OR`` would match every flag.
    """
    clauses = []
    ids = _uuids(flag_ids)
    if ids:
        clauses.append(FeatureFlag.id.in_(ids))
    clauses.extend(FeatureFlag.tags.contains([tag]) for tag in _tags(tags))
    if not clauses:
        return []
    rows = (
        db.query(FeatureFlag.id, FeatureFlag.key)
        .filter(or_(*clauses))
        .order_by(FeatureFlag.id)
        .all()
    )
    return [(row.id, row.key) for row in rows]


def check_cover(db: Session, flag_ids: Any, tags: Any) -> None:
    """Refuse a hook that names nothing (``NoKeysOrTags``) or that would cover
    no flag now (``CoversNoFlag``)."""
    if not _uuids(flag_ids) and not _tags(tags):
        raise NoKeysOrTags()
    if not covered_flags(db, flag_ids, tags):
        raise CoversNoFlag()


def hook_view(db: Session, hook: AlertHook, switch: bool) -> Dict[str, Any]:
    """A hook as the routes answer it: never its token or its digest."""
    flags = sorted(
        covered_flags(db, hook.flag_ids, hook.tags), key=lambda flag: flag[1]
    )
    return {
        "id": hook.id,
        "name": hook.name,
        "environment": hook.environment,
        "rollback_percentage": hook.rollback_percentage,
        "is_active": hook.is_active,
        "tags": _tags(hook.tags),
        "covered_flags": [{"id": flag_id, "key": key} for flag_id, key in flags],
        "url_path": alert_url_path(hook.id),
        "automatic_rollbacks_enabled": switch,
        "last_received_at": hook.last_received_at,
        "last_result": hook.last_result,
        "created_at": hook.created_at,
        "updated_at": hook.updated_at,
    }


def _end(db: Session) -> None:
    """Roll ``db`` back; a failure to do so never hides the error at hand."""
    try:
        db.rollback()
    except Exception:
        logger.exception("Rolling back an alert hook change failed")


def _name_taken(db: Session, name: str, other_than: Optional[UUID] = None) -> bool:
    query = db.query(AlertHook.id).filter(AlertHook.name == name)
    if other_than is not None:
        query = query.filter(AlertHook.id != other_than)
    return query.first() is not None


def _is_name_violation(error: IntegrityError) -> bool:
    diag = getattr(error.orig, "diag", None)
    return getattr(diag, "constraint_name", None) == NAME_UNIQUE


def _record_hook_change(
    db: Session,
    actor: Any,
    action: ActionType,
    hook_id: UUID,
    name: str,
    before: Any = None,
    after: Any = None,
) -> None:
    with AuditService.audit_with_change(
        db, action=action, entity_type=EntityType.ALERT_HOOK, entity_id=hook_id
    ):
        AuditService.record(
            db,
            actor=actor,
            action=action,
            entity_type=EntityType.ALERT_HOOK,
            entity_id=hook_id,
            entity_name=name,
            before=before,
            after=after,
        )


def _failed_write(db: Session, error: BaseException, name: str) -> BaseException:
    """End the transaction of a change that failed. A taken name becomes
    ``HookNameTaken``; a row the database refuses for any other constraint
    becomes a 500 with :data:`WRITE_FAILED`, logged by its type and SQLSTATE;
    anything else is raised as it was."""
    if not isinstance(error, IntegrityError):
        _end(db)
        return error
    try:
        db.rollback()
    except Exception as failed:
        logger.error(
            "Rolling back an alert hook change failed (%s)", failure_label(failed)
        )
    if _is_name_violation(error):
        return HookNameTaken(name)
    logger.error("Alert hook write failed (%s)", failure_label(error))
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail=failure_detail(WRITE_FAILED),
    )


def create_hook(
    db: Session, data: AlertHookCreate, actor: Any
) -> Tuple[AlertHook, str]:
    """Create a hook; returns it and its token, which is never stored.

    ``HookNameTaken``, ``FlagKeyUnknown``, ``NoKeysOrTags`` or
    ``CoversNoFlag`` refuse it with nothing written.
    """
    tags = _tags(data.tags)
    try:
        if _name_taken(db, data.name):
            raise HookNameTaken(data.name)
        flag_ids = flag_ids_for_keys(db, data.flag_keys)
        check_cover(db, flag_ids, tags)
    except BaseException:
        _end(db)
        raise
    token = generate_token()
    hook = AlertHook(
        id=uuid4(),
        name=data.name,
        environment=data.environment,
        token_hash=hash_token(token),
        flag_ids=flag_ids,
        tags=tags,
        rollback_percentage=data.rollback_percentage,
        is_active=data.is_active,
        recent_alert_ids=[],
    )

    try:
        db.add(hook)
        _record_hook_change(
            db,
            actor,
            ActionType.ALERT_HOOK_CREATE,
            hook.id,
            hook.name,
            after=audit_identity(audit_snapshot(EntityType.ALERT_HOOK, hook)),
        )
        db.commit()
    except BaseException as error:
        refusal = _failed_write(db, error, data.name)
        if refusal is error:
            raise
        raise refusal from None
    db.refresh(hook)
    return hook, token


def _locked_hook(db: Session, hook_id: UUID) -> AlertHook:
    hook = (
        db.query(AlertHook)
        .filter(AlertHook.id == hook_id)
        .populate_existing()
        .with_for_update()
        .first()
    )
    if hook is None:
        raise HookNotFound()
    return hook


def update_hook(
    db: Session, hook_id: UUID, data: AlertHookUpdate, actor: Any
) -> AlertHook:
    """Change the fields sent; ``HookNotFound``, ``HookNameTaken``,
    ``FlagKeyUnknown``, ``NoKeysOrTags`` or ``CoversNoFlag`` refuse it with
    nothing changed. The cover is checked only when ``flag_keys`` or ``tags``
    is sent, on the hook as it would be after the change."""
    changes = data.model_dump(exclude_unset=True)
    try:
        hook = _locked_hook(db, hook_id)
        before = audit_snapshot(EntityType.ALERT_HOOK, hook)
        name = changes.get("name", hook.name)
        if "name" in changes and _name_taken(db, name, other_than=hook.id):
            raise HookNameTaken(name)
        if "flag_keys" in changes:
            hook.flag_ids = flag_ids_for_keys(db, changes["flag_keys"])
        if "tags" in changes:
            hook.tags = _tags(changes["tags"])
        if "flag_keys" in changes or "tags" in changes:
            check_cover(db, hook.flag_ids, hook.tags)
        if "name" in changes:
            hook.name = changes["name"]
        if "rollback_percentage" in changes:
            hook.rollback_percentage = changes["rollback_percentage"]
        if "is_active" in changes:
            hook.is_active = changes["is_active"]
        old, new = audit_changes(before, audit_snapshot(EntityType.ALERT_HOOK, hook))
    except BaseException:
        _end(db)
        raise

    try:
        db.add(hook)
        _record_hook_change(
            db,
            actor,
            ActionType.ALERT_HOOK_UPDATE,
            hook.id,
            hook.name,
            before=old,
            after=new,
        )
        db.commit()
    except BaseException as error:
        refusal = _failed_write(db, error, name)
        if refusal is error:
            raise
        raise refusal from None
    db.refresh(hook)
    return hook


def delete_hook(db: Session, hook_id: UUID, actor: Any) -> None:
    """Delete a hook; its URL and token answer 401 from then on."""
    try:
        hook = _locked_hook(db, hook_id)
        identity = audit_identity(audit_snapshot(EntityType.ALERT_HOOK, hook))
        name = hook.name
    except BaseException:
        _end(db)
        raise

    try:
        db.delete(hook)
        _record_hook_change(
            db,
            actor,
            ActionType.ALERT_HOOK_DELETE,
            hook_id,
            name,
            before=identity,
        )
        db.commit()
    except BaseException:
        _end(db)
        raise


# --- receiving an alert ---------------------------------------------------------


@dataclass
class FlagOutcome:
    """What acting on one flag did."""

    flag_id: UUID
    key: str
    outcome: str
    paused_schedules: List[str] = field(default_factory=list)

    def result(self) -> AlertFlagResult:
        return AlertFlagResult(
            key=self.key,
            outcome=self.outcome,
            paused_schedules=list(self.paused_schedules),
        )


def _wait_at_most(db: Session) -> None:
    """Bound this transaction's lock waits by ``FLAG_LOCK_TIMEOUT``."""
    db.execute(
        text("SELECT set_config('lock_timeout', :timeout, true)"),
        {"timeout": FLAG_LOCK_TIMEOUT},
    )


def _record_pause(db: Session, flag_id: UUID, before: Dict[str, Any], reason: str):
    """The audit entry for a schedule an alert paused: a
    ``feature_flag_update`` on the flag by ``system:alert-hook``, in the
    pause's own transaction (the rollout routes' shape)."""

    def record() -> None:
        with AuditService.audit_with_change(
            db,
            action=ActionType.FEATURE_FLAG_UPDATE,
            entity_type=EntityType.FEATURE_FLAG,
            entity_id=flag_id,
        ):
            flag = db.query(FeatureFlag).filter(FeatureFlag.id == flag_id).first()
            after = audit_snapshot(EntityType.FEATURE_FLAG, flag) if flag else before
            old_value, new_value = audit_changes(before, after)
            AuditService.record(
                db,
                actor=SYSTEM_ALERT_HOOK,
                action=ActionType.FEATURE_FLAG_UPDATE,
                entity_type=EntityType.FEATURE_FLAG,
                entity_id=flag_id,
                entity_name=after.get("name") or str(flag_id),
                before=old_value,
                after=new_value,
                reason=f"rollout schedule paused: {reason}",
            )

    return record


def act_on_flag(
    db: Session,
    flag_id: UUID,
    key: str,
    percentage: int,
    switch: bool,
    reason: str,
) -> FlagOutcome:
    """Roll one flag back, or pause its active rollout schedules.

    Each transaction starts from a commit and bounds its lock waits by
    ``FLAG_LOCK_TIMEOUT``; the flag row is locked first, then a schedule, the
    order every other writer takes them in. What to do is decided under the
    flag's lock: a stage that raised the flag meanwhile is seen. A flag with
    something to lower (and automatic rollbacks on) goes to
    ``SafetyService.execute_rollback`` in that same transaction. Otherwise one
    active schedule is read again under its lock and paused through
    ``RolloutService.pause_rollout_schedule``, which commits it with its
    audit entry, and the flag is looked at again, until no active schedule
    is left. Any error ends the transaction and reports the flag ``failed``.
    """
    paused: List[str] = []
    try:
        while True:
            db.commit()
            _wait_at_most(db)
            flag = (
                db.query(FeatureFlag)
                .filter(FeatureFlag.id == flag_id)
                .populate_existing()
                .with_for_update()
                .first()
            )
            if flag is None:
                _end(db)
                return FlagOutcome(
                    flag_id, key, PAUSED if paused else UNCHANGED, paused
                )
            key = flag.key
            change = rollback_change(flag, percentage) if switch else None
            if change is not None:
                result = SafetyService(db).execute_rollback(
                    db,
                    flag_id,
                    reason=reason,
                    trigger_type=RollbackTriggerType.ALERT_HOOK,
                    target_percentage=percentage,
                    actor=SYSTEM_ALERT_HOOK,
                )
                if not result.success:
                    return FlagOutcome(flag_id, key, FAILED, paused)
                details = result.details or {}
                return FlagOutcome(
                    flag_id,
                    key,
                    ROLLED_BACK,
                    paused + list(details.get("paused_schedules") or []),
                )
            query = db.query(RolloutSchedule).filter(
                RolloutSchedule.feature_flag_id == flag_id,
                RolloutSchedule.status == RolloutScheduleStatus.ACTIVE,
            )
            if paused:
                query = query.filter(RolloutSchedule.id.notin_(_uuids(paused)))
            schedule = (
                query.order_by(RolloutSchedule.id)
                .populate_existing()
                .with_for_update()
                .first()
            )
            if schedule is None:
                _end(db)
                return FlagOutcome(
                    flag_id, key, PAUSED if paused else UNCHANGED, paused
                )
            before = audit_snapshot(EntityType.FEATURE_FLAG, flag)
            RolloutService.pause_rollout_schedule(
                db, schedule.id, record=_record_pause(db, flag_id, before, reason)
            )
            paused.append(str(schedule.id))
    except Exception as exc:
        _end(db)
        logger.error(
            "Alert hook: flag %s could not be changed (%s)",
            flag_id,
            type(exc).__name__,
        )
        return FlagOutcome(flag_id, key, FAILED, paused)


def _write_last(
    db: Session,
    hook_id: UUID,
    alert: AlertHookAlert,
    outcome: str,
    results: List[AlertFlagResult],
    remember: bool,
) -> None:
    """Write ``last_received_at`` and ``last_result``, and with *remember*
    put the alert id at the front of ``recent_alert_ids``.

    The hook row is read again under its lock (``populate_existing``), so an
    id another request remembered meanwhile is kept.
    """
    db.commit()
    row = (
        db.query(AlertHook)
        .filter(AlertHook.id == hook_id)
        .populate_existing()
        .with_for_update()
        .first()
    )
    if row is None:
        _end(db)
        return
    row.last_received_at = datetime.now(timezone.utc)
    row.last_result = {
        "outcome": outcome,
        "alert_id": alert.alert_id,
        "status": alert.status,
        "title": alert.title,
        "flags": [result.model_dump() for result in results],
    }
    recent = list(row.recent_alert_ids or [])
    if remember and alert.alert_id not in recent:
        row.recent_alert_ids = ([alert.alert_id] + recent)[:RECENT_ALERT_IDS_MAX]
    db.add(row)
    db.commit()


def _answer(outcome: str, alert: AlertHookAlert, results=()) -> AlertHookAnswer:
    return AlertHookAnswer(
        outcome=outcome,
        message=MESSAGES[outcome].format(alert_id=alert.alert_id),
        flags=list(results),
    )


def receive_alert(
    db: Session, hook_id: UUID, alert: AlertHookAlert, notifier: Any = None
) -> Optional[Tuple[int, AlertHookAnswer]]:
    """Act on an alert the route has authenticated; ``(status, answer)``, or
    None when the hook was deleted meanwhile. Ends every transaction it
    starts, in the calling thread. Each flag rolled back is announced as the
    safety monitor announces its own rollbacks (``notify_safety_rollback``)."""
    notifier = notifier if notifier is not None else NotificationService()
    try:
        hook = (
            db.query(AlertHook)
            .filter(AlertHook.id == hook_id)
            .populate_existing()
            .first()
        )
        if hook is None:
            _end(db)
            return None
        name = hook.name
        percentage = hook.rollback_percentage
        if alert.alert_id in (hook.recent_alert_ids or []):
            _end(db)
            return 200, _answer(DUPLICATE, alert)
        if alert.status == RESOLVED:
            _write_last(db, hook_id, alert, RESOLVED, [], remember=False)
            return 200, _answer(RESOLVED, alert)
        flags = covered_flags(db, hook.flag_ids, hook.tags)
        if not flags:
            _write_last(db, hook_id, alert, NO_FLAGS, [], remember=False)
            return 200, _answer(NO_FLAGS, alert)
        if not hook.is_active:
            results = [
                AlertFlagResult(key=key, outcome=SKIPPED) for _flag_id, key in flags
            ]
            _write_last(db, hook_id, alert, INACTIVE, results, remember=False)
            return 200, _answer(INACTIVE, alert, results)
        switch = automatic_rollbacks_enabled(db)
        # Nothing is written before the flags: the read transaction ends here.
        db.commit()

        reason = f"Alert {alert.alert_id} from alert hook '{name}'"
        outcomes = [
            act_on_flag(db, flag_id, key, percentage, switch, reason)
            for flag_id, key in flags
        ]
        results = [outcome.result() for outcome in outcomes]
        failed = any(outcome.outcome == FAILED for outcome in outcomes)
        if failed:
            overall = PARTIAL
        elif switch:
            overall = ACTED
        else:
            overall = AUTOMATIC_ROLLBACKS_OFF
        _write_last(db, hook_id, alert, overall, results, remember=not failed)
        logger.info("Alert hook %s: alert %s, %s", hook_id, alert.alert_id, overall)
    except BaseException:
        _end(db)
        raise

    for outcome in outcomes:
        if outcome.outcome != ROLLED_BACK:
            continue
        try:
            notifier.notify_safety_rollback(
                feature_flag_id=str(outcome.flag_id),
                feature_flag_name=outcome.key,
                reason=reason,
                metric_name=None,
            )
        except Exception as exc:
            logger.warning(
                "Alert hook %s: notification failed (%s)", hook_id, type(exc).__name__
            )
    return (503 if failed else 200), _answer(overall, alert, results)
