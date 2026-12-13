"""Delete ended experiments' assignments and events by age (#2042, beta).

The metrics scheduler's tick (``backend/app/core/metrics_scheduler.py``) calls
this only while the event-and-assignment retention setting is on; it is off by
default. One run takes a number of days, N, from 90 to 3650.

* **Due.** An experiment is due when it is COMPLETED or ARCHIVED and its
  ``updated_at`` is before ``c``, 00:00 UTC today minus N + 1 days
  (:func:`cutoff_for`). The extra day absorbs a session time zone that moved
  ``updated_at``. ``end_date`` is never read, and no row's own time selects
  anything: a due experiment loses every assignment, then every event,
  whatever their dates. ``experiments`` rows are never deleted. The oldest
  ``updated_at`` goes first.
* **Holds.** Nothing is deleted while a measurable global holdout (one with
  ``activated_at`` set and not the legacy salt) is active or was deactivated
  at or after ``c``; every chunk checks that again. A due experiment is kept
  while one of its events is dated in ``[f, now + 1 day)``, compared through
  the column's own type, where ``f`` is :data:`CUPED_FLOOR` before the
  earliest ``LEAST(created_at, start_date)`` of the experiments whose stored
  method is ``cuped`` or ``cuped_plus`` and which are not due themselves:
  CUPED reads at most 90 days of any experiment's events before each of its
  assignments. That is checked again before every chunk. A run whose
  database clock and process clock differ by more than
  :data:`CLOCK_TOLERANCE_S` seconds deletes nothing.
* **Chunks.** For each experiment, its assignments, then (only once none is
  left) its events, at most :data:`CHUNK_ROWS` rows a statement, in index
  order from a cursor: the largest ``user_id`` or ``created_at`` the last
  chunk returned, from ``''``. Rows another transaction holds are skipped.
  Each chunk checks again that its experiment is still due, and is its own
  transaction under :data:`LOCAL_SETTINGS`. After a chunk shorter than
  :data:`CHUNK_ROWS`, one check from ``''`` tells whether any row of that
  table is left; if one is, the run ends ``blocked`` and the next run tries
  again.
* **Outcomes.** :data:`OUTCOMES`. A run that ends with nothing due, or held,
  is complete; one that ends blocked, out of its budget, stopped or failed
  is not. ``keep_going`` and the budget are checked before every chunk.
* **The record.** Two ``audit_logs`` entries per run that deletes, with the
  same ``entity_id`` (the run's id), by ``system:data-retention``. The start
  entry (``retention_delete_started``: ``days``, ``cutoff``,
  ``experiments``) is committed after a check finds rows that are due and
  not held, and before anything is deleted; if it cannot be written, nothing
  is deleted. The finish entry (``retention_deleted``: ``deleted``,
  ``experiments``, ``complete``) is written last; if it cannot be written,
  one ERROR line has the counts and ``audit_write_failures_total`` goes up by
  one. Neither entry, and no log line, holds a user id, a row's value or a
  due experiment's key; the two hold lines name the holdout or the CUPED
  experiment that holds the run, once a UTC day in each process.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Dict, List, Optional, Tuple
from uuid import UUID, uuid4

from sqlalchemy import (
    DateTime,
    String,
    and_,
    bindparam,
    delete,
    exists,
    false,
    func,
    literal_column,
    not_,
    or_,
    select,
    text,
    true,
    tuple_,
    type_coerce,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Session

from backend.app.core.metrics import audit_write_failures_total
from backend.app.db.session import SessionLocal
from backend.app.models.assignment import Assignment
from backend.app.models.audit_log import ActionType, EntityType
from backend.app.models.event import Event
from backend.app.models.experiment import Experiment, ExperimentStatus
from backend.app.models.global_holdout import LEGACY_HOLDOUT_SALT, GlobalHoldout
from backend.app.services.audit_service import SYSTEM_DATA_RETENTION, AuditService

logger = logging.getLogger(__name__)

#: The fewest and most days a run accepts.
MIN_DAYS = 90
MAX_DAYS = 3650
#: Rows deleted per statement.
CHUNK_ROWS = 1000
#: The most one run works for, in seconds, unless the caller gives another.
BUDGET_S = 10.0
#: How far the database's clock and the process's may differ, in seconds.
CLOCK_TOLERANCE_S = 300
#: How far before a CUPED experiment's start its hold reaches: the longest
#: lookback a stored configuration accepts (90 days) and one day more.
CUPED_FLOOR = timedelta(days=91)
#: How far after now the CUPED hold reaches: an event dated later is kept by
#: no hold.
CUPED_AHEAD = timedelta(days=1)
#: The stored methods that read history before each assignment.
CUPED_METHODS = ("cuped", "cuped_plus")
ENDED = (ExperimentStatus.COMPLETED, ExperimentStatus.ARCHIVED)

#: The settings every transaction of a run starts with: short statement and
#: lock timeouts, and sequential scans, sorts and bitmap scans off, so that a
#: chunk reads its composite index whatever the planner's statistics say.
LOCAL_SETTINGS = (
    "SET LOCAL statement_timeout = 2000",
    "SET LOCAL lock_timeout = 250",
    "SET LOCAL enable_seqscan = off",
    "SET LOCAL enable_sort = off",
    "SET LOCAL enable_incremental_sort = off",
    "SET LOCAL enable_bitmapscan = off",
)
#: SQLSTATEs that stop a run early: a statement timeout and a lock timeout.
STOPPED_EARLY = frozenset({"57014", "55P03"})

NOTHING_DUE = "nothing_due"
HELD = "held"
COMPLETE = "complete"
BLOCKED = "blocked"
OUT_OF_BUDGET = "out_of_budget"
STOPPED = "stopped"
FAILED = "failed"
#: How a run can end.
OUTCOMES = (NOTHING_DUE, HELD, COMPLETE, BLOCKED, OUT_OF_BUDGET, STOPPED, FAILED)
#: The outcomes of a complete run: nothing that was due and not held is left.
COMPLETE_OUTCOMES = frozenset({NOTHING_DUE, HELD, COMPLETE})

#: ``entity_name`` of both entries: fixed text.
ENTRY_NAME = "events and assignments"
#: The tables a run deletes rows of, in the order it deletes them.
TABLES = ("assignments", "events")

#: The clock of the budget. Tests replace this name, never ``time.monotonic``.
_clock = time.monotonic
#: The UTC day each hold line was last logged in this process.
_hold_lines_logged: Dict[str, date] = {}

# ---------------------------------------------------------------------------
# The statements, built once. Every keyset bound is a ``String`` parameter:
# ``events.created_at`` binds through ``UTCTimestampString``, which refuses
# ``''`` and a legacy value. Each names its experiment as
# ``(experiment_id, <second column>) >= (:e, :last) AND experiment_id <= :e``
# and orders by both columns of the composite index, so the index positions
# at the cursor; ``experiment_id = :e`` would position at the experiment's
# first entry whatever the cursor.
# ---------------------------------------------------------------------------

_E = bindparam("e", type_=PG_UUID(as_uuid=True))
_LAST = bindparam("last", type_=String)
_FIRST = bindparam("first", "", type_=String)
_CUTOFF = bindparam("cutoff", type_=DateTime)

#: The experiment is still ended and due: checked inside every chunk.
_STILL_DUE = exists().where(
    Experiment.id == _E,
    Experiment.status.in_(ENDED),
    Experiment.updated_at < _CUTOFF,
)
_MEASURABLE = and_(
    GlobalHoldout.hash_salt != LEGACY_HOLDOUT_SALT,
    GlobalHoldout.activated_at.isnot(None),
)
#: No measurable holdout is active, or was deactivated at or after the
#: cut-off: checked inside every chunk. Two clauses, each read through the
#: index on ``is_active``; one with ``is_active OR deactivated_at >= c``
#: would read the whole table.
_NO_HOLDOUT = and_(
    ~exists().where(GlobalHoldout.is_active == true(), _MEASURABLE),
    ~exists().where(
        GlobalHoldout.is_active == false(),
        GlobalHoldout.deactivated_at >= _CUTOFF,
        _MEASURABLE,
    ),
)


def _chosen(model, column):
    """The ids of the next chunk of ``model``'s rows of experiment ``:e``
    from the cursor ``:last``, locked, skipping rows another transaction
    holds."""
    return (
        select(model.id)
        .where(
            tuple_(model.experiment_id, column) >= tuple_(_E, _LAST),
            model.experiment_id <= _E,
            _STILL_DUE,
            _NO_HOLDOUT,
        )
        .order_by(model.experiment_id, column)
        .limit(CHUNK_ROWS)
        .with_for_update(skip_locked=True)
        .correlate(None)
    )


def _left(model, column):
    """One row of ``model`` that names experiment ``:e``, if any, read from
    ``''``."""
    return (
        select(literal_column("1"))
        .select_from(model)
        .where(
            tuple_(model.experiment_id, column) >= tuple_(_E, _FIRST),
            model.experiment_id <= _E,
        )
        .order_by(model.experiment_id, column)
        .limit(1)
    )


ASSIGNMENTS_CHUNK = (
    delete(Assignment)
    .where(Assignment.id.in_(_chosen(Assignment, Assignment.user_id)))
    .returning(type_coerce(Assignment.user_id, String))
)
EVENTS_CHUNK = (
    delete(Event)
    .where(Event.id.in_(_chosen(Event, Event.created_at)))
    .returning(type_coerce(Event.created_at, String))
)
ASSIGNMENTS_LEFT = _left(Assignment, Assignment.user_id)
EVENTS_LEFT = _left(Event, Event.created_at)


@dataclass
class RetentionRun:
    """What one run did: the counts its caller records."""

    outcome: str
    run_id: Optional[UUID] = None
    deleted: Dict[str, int] = field(default_factory=lambda: dict.fromkeys(TABLES, 0))
    #: Experiments the run deleted rows of.
    experiments: int = 0

    @property
    def complete(self) -> bool:
        return self.outcome in COMPLETE_OUTCOMES


def cutoff_for(days: int, now: datetime) -> datetime:
    """``c``: 00:00 UTC on ``now``'s UTC day, minus ``days`` + 1 days, as
    naive UTC (the form ``experiments.updated_at`` stores)."""
    today = _utc(now).replace(tzinfo=None, hour=0, minute=0, second=0, microsecond=0)
    return today - timedelta(days=days + 1)


def _utc(moment: datetime) -> datetime:
    """``moment`` as an aware UTC datetime; a naive one is UTC already."""
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _check_days(days: int) -> None:
    if (
        isinstance(days, bool)
        or not isinstance(days, int)
        or not MIN_DAYS <= days <= MAX_DAYS
    ):
        raise ValueError(f"days must be a whole number from {MIN_DAYS} to {MAX_DAYS}")


def _settings(db: Session) -> None:
    """The run's settings, first in each transaction; they end with it."""
    for setting in LOCAL_SETTINGS:
        db.execute(text(setting))


def delete_chunk(
    db: Session, table: str, experiment_id: UUID, last: str, cutoff: datetime
) -> List[str]:
    """Delete one chunk of ``table``'s rows of ``experiment_id`` from the
    cursor ``last``, in ``db``'s open transaction (after
    :data:`LOCAL_SETTINGS`); the cursor values of the rows deleted."""
    statement = ASSIGNMENTS_CHUNK if table == "assignments" else EVENTS_CHUNK
    params = {"e": experiment_id, "last": last, "cutoff": cutoff}
    return list(db.execute(statement, params).scalars())


def rows_left(db: Session, table: str, experiment_id: UUID) -> bool:
    """Whether any row of ``table`` names ``experiment_id``, read from ``''``."""
    statement = ASSIGNMENTS_LEFT if table == "assignments" else EVENTS_LEFT
    return db.execute(statement, {"e": experiment_id}).first() is not None


def _clocks_differ(db: Session, now: datetime) -> bool:
    database_now = db.execute(select(func.now())).scalar_one()
    return abs((_utc(database_now) - now).total_seconds()) > CLOCK_TOLERANCE_S


def _due(db: Session, cutoff: datetime) -> List[UUID]:
    """The due experiments with a row left, oldest ``updated_at`` first."""
    due = (
        db.execute(
            select(Experiment.id)
            .where(Experiment.status.in_(ENDED), Experiment.updated_at < cutoff)
            .order_by(Experiment.updated_at, Experiment.id)
        )
        .scalars()
        .all()
    )
    return [e for e in due if any(rows_left(db, t, e) for t in TABLES)]


def _holding_holdout(
    db: Session, cutoff: datetime
) -> Optional[Tuple[str, bool, Optional[datetime]]]:
    """``(name, is_active, deactivated_at)`` of a measurable holdout that is
    active or was deactivated at or after ``cutoff``, or None."""
    return db.execute(
        select(
            GlobalHoldout.name, GlobalHoldout.is_active, GlobalHoldout.deactivated_at
        )
        .where(
            GlobalHoldout.hash_salt != LEGACY_HOLDOUT_SALT,
            GlobalHoldout.activated_at.isnot(None),
            or_(
                GlobalHoldout.is_active == true(),
                GlobalHoldout.deactivated_at >= cutoff,
            ),
        )
        .order_by(GlobalHoldout.is_active.desc(), GlobalHoldout.name)
        .limit(1)
    ).first()


def _cuped_holder(db: Session, cutoff: datetime):
    """``(name, status, start)`` of the CUPED experiment, not due itself,
    with the earliest ``LEAST(created_at, start_date)``, or None."""
    start = func.least(Experiment.created_at, Experiment.start_date)
    method = Experiment.variance_reduction_config["method"].astext
    due = and_(Experiment.status.in_(ENDED), Experiment.updated_at < cutoff)
    return db.execute(
        select(func.coalesce(Experiment.key, Experiment.name), Experiment.status, start)
        .where(method.in_(CUPED_METHODS), not_(due))
        .order_by(start, Experiment.id)
        .limit(1)
    ).first()


def _cuped_held(db: Session, experiment_id: UUID, holder, now: datetime) -> bool:
    """Whether CUPED could read one of ``experiment_id``'s events: one dated
    in ``[f, now + 1 day)``, compared through ``events.created_at``'s type."""
    if holder is None:
        return False
    floor = holder[2] - CUPED_FLOOR
    return db.execute(
        select(
            exists().where(
                Event.experiment_id == experiment_id,
                Event.created_at >= floor,
                Event.created_at < now + CUPED_AHEAD,
            )
        )
    ).scalar_one()


def _log_hold_once(kind: str, now: datetime, message: str, *args) -> None:
    """``message`` at INFO, once a UTC day per ``kind`` in this process."""
    day = now.date()
    if _hold_lines_logged.get(kind) == day:
        return
    _hold_lines_logged[kind] = day
    logger.info(message, *args)


def _holdout_line(now: datetime, holdout) -> None:
    name, is_active, deactivated_at = holdout
    if is_active:
        _log_hold_once(
            "holdout",
            now,
            'Data retention deleted nothing: global holdout "%s" is active',
            name,
        )
    else:
        _log_hold_once(
            "holdout",
            now,
            'Data retention deleted nothing: global holdout "%s" ended on %s',
            name,
            deactivated_at.date().isoformat(),
        )


_STATUS_WORDS = {
    ExperimentStatus.DRAFT: "draft",
    ExperimentStatus.ACTIVE: "running",
    ExperimentStatus.PAUSED: "paused",
    ExperimentStatus.COMPLETED: "completed",
    ExperimentStatus.ARCHIVED: "archived",
}


def _cuped_line(now: datetime, kept: int, holder) -> None:
    name, status, _ = holder
    _log_hold_once(
        "cuped",
        now,
        "Data retention kept %d due experiment%s: %s experiment %s uses CUPED",
        kept,
        "" if kept == 1 else "s",
        _STATUS_WORDS[status],
        name,
    )


def _ended_early(exc: BaseException) -> str:
    """The outcome of a run a database error ended, and its one line."""
    cause = getattr(exc, "orig", None) or exc
    if getattr(cause, "pgcode", None) in STOPPED_EARLY:
        logger.warning(
            "Data retention stopped early (%s); the next run continues",
            type(cause).__name__,
        )
        return STOPPED
    logger.error(
        "Data retention stopped early (%s); the next run continues",
        type(cause).__name__,
    )
    return FAILED


def _rollback(db: Session) -> None:
    try:
        db.rollback()
    except Exception:
        logger.warning("Data retention: a rollback also failed")


def _delete_experiment(
    db: Session,
    run: RetentionRun,
    experiment_id: UUID,
    cutoff: datetime,
    now: datetime,
    keep_going: Callable[[], bool],
    deadline: float,
):
    """``experiment_id``'s assignments, then its events, chunk by chunk.

    Returns ``(COMPLETE, None)`` when none of its rows is left, ``(HELD,
    holder)`` when a CUPED hold now keeps it, and ``(outcome, None)`` for an
    outcome that ends the run.
    """
    for table in TABLES:
        last = ""
        while True:
            if not keep_going():
                logger.warning(
                    "Data retention stopped early (the API is shutting down); "
                    "the next run continues"
                )
                return STOPPED, None
            if _clock() >= deadline:
                return OUT_OF_BUDGET, None
            try:
                _settings(db)
                holder = _cuped_holder(db, cutoff)
                if _cuped_held(db, experiment_id, holder, now):
                    db.commit()
                    return HELD, holder
                found = delete_chunk(db, table, experiment_id, last, cutoff)
                left = len(found) < CHUNK_ROWS and rows_left(db, table, experiment_id)
                db.commit()
            except Exception as exc:
                _rollback(db)
                return _ended_early(exc), None
            run.deleted[table] += len(found)
            if found:
                last = max(found)
            if len(found) < CHUNK_ROWS:
                if left:
                    return BLOCKED, None
                break
    return COMPLETE, None


def _delete_rows(
    db: Session,
    run: RetentionRun,
    cutoff: datetime,
    now: datetime,
    experiments: List[UUID],
    keep_going: Callable[[], bool],
    deadline: float,
):
    """Each experiment in turn: ``(outcome, experiments a CUPED hold kept on
    the way, the holder)``."""
    kept, holder = 0, None
    for experiment_id in experiments:
        before = sum(run.deleted.values())
        outcome, held_by = _delete_experiment(
            db, run, experiment_id, cutoff, now, keep_going, deadline
        )
        if sum(run.deleted.values()) > before:
            run.experiments += 1
        if outcome == HELD:
            kept, holder = kept + 1, held_by
        elif outcome != COMPLETE:
            return outcome, kept, holder
    return COMPLETE, kept, holder


def _delete_and_record(
    db: Session,
    days: int,
    cutoff: datetime,
    now: datetime,
    experiments: List[UUID],
    kept: int,
    holder,
    keep_going: Callable[[], bool],
    deadline: float,
) -> RetentionRun:
    """The start entry, the deletes, then the finish entry."""
    run = RetentionRun(COMPLETE, run_id=uuid4())
    try:
        AuditService.record(
            db,
            actor=SYSTEM_DATA_RETENTION,
            action=ActionType.RETENTION_DELETE_STARTED,
            entity_type=EntityType.DATA_RETENTION,
            entity_id=run.run_id,
            entity_name=ENTRY_NAME,
            after={
                "days": days,
                "cutoff": _utc(cutoff).isoformat(),
                "experiments": len(experiments),
            },
        )
        db.commit()
    except Exception as exc:
        _rollback(db)
        logger.error(
            "Data retention did not run: its audit entry could not be written "
            "(%s); nothing was deleted",
            type(exc).__name__,
        )
        return RetentionRun(FAILED)

    outcome, held, held_by = _delete_rows(
        db, run, cutoff, now, experiments, keep_going, deadline
    )
    kept, holder = kept + held, held_by or holder
    run.outcome = HELD if outcome == COMPLETE and kept else outcome
    if kept:
        _cuped_line(now, kept, holder)
    deleted = run.deleted
    try:
        AuditService.record(
            db,
            actor=SYSTEM_DATA_RETENTION,
            action=ActionType.RETENTION_DELETED,
            entity_type=EntityType.DATA_RETENTION,
            entity_id=run.run_id,
            entity_name=ENTRY_NAME,
            after={
                "deleted": dict(deleted),
                "experiments": run.experiments,
                "complete": run.complete,
            },
        )
        db.commit()
    except Exception as exc:
        _rollback(db)
        audit_write_failures_total.inc()
        logger.error(
            "Data retention deleted %d assignments and %d events but could not "
            "write its audit entry (%s)",
            deleted["assignments"],
            deleted["events"],
            type(exc).__name__,
        )
        return run
    logger.info(
        "Data retention deleted %d assignments and %d events of %d ended "
        "experiment%s; complete: %s",
        deleted["assignments"],
        deleted["events"],
        run.experiments,
        "" if run.experiments == 1 else "s",
        "true" if run.complete else "false",
    )
    return run


def purge_ended_experiments(
    days: int,
    *,
    keep_going: Callable[[], bool],
    now: Optional[datetime] = None,
    budget_seconds: float = BUDGET_S,
) -> RetentionRun:
    """One run: every due experiment's rows that no hold keeps, assignments
    first, in its own sessions from ``SessionLocal``.

    ``keep_going()`` is asked before every chunk, and the run stops when it
    answers False or ``budget_seconds`` have passed. ``now`` is the process's
    clock (tests pass it). Raises ``ValueError`` when ``days`` is not a whole
    number from 90 to 3650, and nothing else: every other failure is the
    run's outcome, with one log line.
    """
    _check_days(days)
    now = _utc(now) if now is not None else datetime.now(timezone.utc)
    deadline = _clock() + budget_seconds
    cutoff = cutoff_for(days, now)
    db = SessionLocal()
    try:
        try:
            _settings(db)
            if _clocks_differ(db, now):
                _rollback(db)
                logger.error(
                    "Data retention did not run: the API's clock and the "
                    "database's differ by more than %d minutes",
                    CLOCK_TOLERANCE_S // 60,
                )
                return RetentionRun(FAILED)
            due = _due(db, cutoff)
            holdout = _holding_holdout(db, cutoff) if due else None
            holder = _cuped_holder(db, cutoff) if due and holdout is None else None
            kept = [e for e in due if _cuped_held(db, e, holder, now)]
            db.commit()
        except Exception as exc:
            _rollback(db)
            return RetentionRun(_ended_early(exc))
        if not due:
            return RetentionRun(NOTHING_DUE)
        if holdout is not None:
            _holdout_line(now, holdout)
            return RetentionRun(HELD)
        todo = [e for e in due if e not in kept]
        if not todo:
            _cuped_line(now, len(kept), holder)
            return RetentionRun(HELD)
        return _delete_and_record(
            db, days, cutoff, now, todo, len(kept), holder, keep_going, deadline
        )
    finally:
        db.close()
