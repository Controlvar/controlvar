"""
An experiment metric's guardrail (#2218, beta): how it is stored with its
metric, how it is answered, and the experiment scheduler's check of it.

**Stored.** A metric's ``guardrail`` is one row of ``guardrails`` keyed by
the metric's id. The writers of a metric (create, a draft's update, clone,
and the visual editor through the update) add it with :func:`add_guardrails`
once the metric rows are flushed. A draft's update deletes its metric rows
and the database deletes their guardrails with them (ON DELETE CASCADE), so
the guardrail a request sends is what the metric has afterwards. Clone copies
the definition (``max_harm_percent``, ``action``, ``min_users``) with a fresh
state. No model declares a relationship to a guardrail: :func:`guardrails_of`
reads them by metric id, one query for any number of metrics, and
:func:`stored_guardrails` does so in the session that holds the experiments
(an answer, a page of them, the design etag).

**Checked.** :func:`run_guardrail_pass` runs in each experiment scheduler
tick, after its starts and ends are committed. It reads the guardrails of
active experiments that are not bandits, the oldest ``checked_at`` first
(never checked first), and checks them one at a time until ``PASS_BUDGET``
seconds have gone; a guardrail it does not reach keeps its last check. Each
guardrail is one transaction, under ``statement_timeout`` ``STATEMENT_TIMEOUT``:

1. the arms are read as the results read them
   (``AnalysisService.calculate_metric_results``; a mean metric's values by
   ``prepare_mean_arms``) and checked by ``guardrail_check.check_mean_arms``
   or ``check_conversion_arms``. The newest matching event is the newest
   ``updated_at`` (when the server received it) of the experiment's events of
   the metric, and a time after the tick's is read as the tick's;
2. ``state``, ``reason``, ``reading`` and ``checked_at`` (the tick's time)
   are written;
3. ``pause``, ``breached`` and never acted, on a conversion metric (a mean
   metric's guardrail only alerts, whatever its stored action): the
   experiment's row is read again for update; if it is still active,
   ``acted_at`` is claimed (an update that must change one row), the
   experiment is paused and an ``experiment_pause`` audit entry names the
   guardrail. Once acted, a guardrail does not act again: a person's Start
   overrides it;
4. an alert goes out once each time ``state:reason`` changes, claimed by an
   update of ``alerted`` that must change one row: ``breached`` and every
   not-measured reason write one ``guardrail_breached`` or
   ``guardrail_not_measured`` audit entry and, after the commit, one
   notification; ``no_breach`` sends nothing and is recorded so the next
   breach alerts again. A notification that fails is not sent again.

A check that raises (its statement timeout included) is rolled back, and the
guardrail is recorded as ``not_measured``, ``check_failed``, with no reading,
in a transaction of its own.

``reading`` holds counts, means and interval bounds only: never a user id, a
per-user value or an event id. Its keys are ``READING_KEYS`` and, per
treatment, ``TREATMENT_READING_KEYS``.
"""

from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Tuple

from sqlalchemy import func, or_, text, update
from sqlalchemy.orm import Session, object_session
from sqlalchemy.orm.exc import UnmappedInstanceError

from backend.app.models.audit_log import ActionType, EntityType
from backend.app.models.event import Event
from backend.app.models.experiment import Experiment, ExperimentStatus, Metric
from backend.app.models.guardrail import Guardrail
from backend.app.services.analysis_service import AnalysisService
from backend.app.services.audit_service import (
    SYSTEM_EXPERIMENT_SCHEDULER,
    AuditService,
    audit_changes,
    audit_snapshot,
)
from backend.app.services.event_matching import metric_event_filter, metric_events
from backend.app.services.guardrail_check import (
    BREACHED,
    CHECK_FAILED,
    CONTROL_IS_ZERO,
    NO_COMPARISON_GROUP,
    NO_RECENT_EVENTS,
    NO_VARIANCE,
    NOT_CHECKED_YET,
    NOT_MEASURED,
    TOO_FEW_USERS,
    GuardrailCheck,
    check_conversion_arms,
    check_mean_arms,
)
from backend.app.services.mean_arms import prepare_mean_arms
from backend.app.services.metric_kinds import (
    MEAN,
    analysed_as_mean,
    known_kind,
    single_event_name,
)
from backend.app.services.sufficient_stats_analysis import BinomialVariant

logger = logging.getLogger(__name__)

#: How long one tick's pass may check guardrails, in seconds.
PASS_BUDGET = 60.0
#: The statement timeout each guardrail's check runs under.
STATEMENT_TIMEOUT = "20s"
#: ``action_result`` once a guardrail has paused its experiment.
PAUSED = "paused"
#: The three fields a request sets; the rest of a row is its last check.
DEFINITION_FIELDS = ("max_harm_percent", "action", "min_users")

#: ``reading``'s keys, and each treatment's.
READING_KEYS = (
    "margin",
    "control_users",
    "control_mean",
    "control_largest_user_share",
    "newest_event_at",
    "treatments",
)
TREATMENT_READING_KEYS = (
    "variant_name",
    "users",
    "mean",
    "difference",
    "lower",
    "upper",
    "relative_difference_percent",
    "breached",
    "largest_user_share",
)


# --- stored with the metric -----------------------------------------------------


def guardrails_of(db: Session, metric_ids: Iterable[Any]) -> Dict[Any, Guardrail]:
    """Each metric's guardrail, by metric id, for *metric_ids*: one query,
    none when there is no id."""
    ids = [metric_id for metric_id in metric_ids if metric_id is not None]
    if not ids:
        return {}
    rows = db.query(Guardrail).filter(Guardrail.metric_id.in_(ids)).all()
    return {row.metric_id: row for row in rows}


def stored_guardrails(experiments: Iterable[Any]) -> Dict[Any, Guardrail]:
    """The guardrails of every metric of *experiments*, by metric id, read
    with :func:`guardrails_of` in the session that holds them
    (``object_session``): one query for them all, and none for objects that
    no session holds (a row not yet added, a dict)."""
    experiments = list(experiments)
    session = None
    for experiment in experiments:
        try:
            session = object_session(experiment)
        except UnmappedInstanceError:
            session = None
        if session is not None:
            break
    if session is None:
        return {}
    return guardrails_of(
        session,
        [
            metric.id
            for experiment in experiments
            for metric in (getattr(experiment, "metric_definitions", None) or [])
        ],
    )


def definition_of(settings: Any) -> Dict[str, Any]:
    """A guardrail's definition as sent (a dict or a model), with only the
    fields it carries: a field left out takes the column's default."""
    if hasattr(settings, "model_dump"):
        settings = settings.model_dump()
    return {name: settings[name] for name in DEFINITION_FIELDS if name in settings}


def add_guardrails(
    db: Session, metrics: Iterable[Tuple[Metric, Optional[Mapping[str, Any]]]]
) -> None:
    """Add a guardrail row for each ``(metric, settings)`` whose settings are
    not None. The metrics are flushed first, for their ids."""
    pending = [(metric, settings) for metric, settings in metrics if settings]
    if not pending:
        return
    db.flush()
    for metric, settings in pending:
        db.add(Guardrail(metric_id=metric.id, **definition_of(settings)))


def _iso(moment: Optional[datetime]) -> Optional[str]:
    return moment.isoformat() if moment is not None else None


def guardrail_response(row: Optional[Guardrail]) -> Optional[Dict[str, Any]]:
    """A metric's ``guardrail`` as the API answers it, or None."""
    if row is None:
        return None
    return {
        "max_harm_percent": row.max_harm_percent,
        "action": row.action,
        "min_users": row.min_users,
        "state": row.state,
        "reason": row.reason,
        "checked_at": _iso(row.checked_at),
        "reading": row.reading,
        "acted_at": _iso(row.acted_at),
        "action_result": row.action_result,
    }


# --- what a check read ---------------------------------------------------------


def _finite(value: Any) -> Any:
    """A number that is not finite is stored as null."""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def reading_of(
    check: GuardrailCheck, newest_event_at: Optional[datetime]
) -> Dict[str, Any]:
    """What *check* read, as ``reading``: every key of ``READING_KEYS`` and,
    per treatment, of ``TREATMENT_READING_KEYS``, null where the check stopped
    before it."""
    return {
        "margin": _finite(check.margin),
        "control_users": check.control_users,
        "control_mean": _finite(check.control_mean),
        "control_largest_user_share": _finite(check.control_largest_user_share),
        "newest_event_at": _iso(newest_event_at),
        "treatments": [
            {
                "variant_name": t.variant_name,
                "users": t.users,
                "mean": _finite(t.mean),
                "difference": _finite(t.difference),
                "lower": _finite(t.lower),
                "upper": _finite(t.upper),
                "relative_difference_percent": _finite(t.relative_difference_percent),
                "breached": t.breached,
                "largest_user_share": _finite(t.largest_user_share),
            }
            for t in check.treatments
        ],
    }


# --- the alert -----------------------------------------------------------------


def _number(value: Optional[float]) -> str:
    return "unknown" if value is None else f"{value:.4g}"


def _percent(value: Optional[float]) -> str:
    return "unknown" if value is None else f"{value:.3g}%"


def _users(value: Optional[int]) -> str:
    return "unknown" if value is None else f"{value:,}"


def _groups(reading: Mapping[str, Any]) -> List[Tuple[str, Any, Any]]:
    """(name, users, largest share) for the control, then each treatment."""
    return [
        (
            "control",
            reading.get("control_users"),
            reading.get("control_largest_user_share"),
        )
    ] + [
        (t["variant_name"], t["users"], t.get("largest_user_share"))
        for t in reading.get("treatments") or []
    ]


def _fewest_users(reading: Mapping[str, Any]) -> Optional[int]:
    counts = [users for _, users, _ in _groups(reading) if users is not None]
    return min(counts) if counts else None


def _not_measured_sentence(
    reason: Optional[str],
    reading: Optional[Mapping[str, Any]],
    event_name: str,
    min_users: int,
) -> str:
    reading = reading or {}
    if reason == TOO_FEW_USERS:
        return (
            f"{_users(_fewest_users(reading))} of {min_users:,} users in each "
            "group so far."
        )
    if reason == NO_RECENT_EVENTS:
        newest = reading.get("newest_event_at")
        if not newest:
            return f"No “{event_name}” event yet."
        moment = datetime.fromisoformat(newest).astimezone(timezone.utc)
        return f"No “{event_name}” event since {moment:%Y-%m-%d %H:%M} UTC."
    if reason == NO_COMPARISON_GROUP:
        return "There is no control or no treatment with users to compare."
    if reason == CONTROL_IS_ZERO:
        groups = "; ".join(
            f"{t['variant_name']}: {_users(t['users'])} users, value "
            f"{_number(t.get('mean'))}"
            for t in reading.get("treatments") or []
        )
        return (
            "The control's value is 0, and the threshold is a share of it, so "
            "no treatment is compared until the control has some. "
            f"{groups}."
        )
    if reason == NO_VARIANCE:
        return (
            "Every user in a group has the same value, so the groups cannot be "
            "compared yet."
        )
    if reason == CHECK_FAILED:
        return "The last check could not be computed; it runs again at the next check."
    return "The guardrail is not measured."


def alert_text(
    *,
    experiment_name: str,
    metric_name: str,
    event_name: str,
    kind: Optional[str],
    state: str,
    reason: Optional[str],
    reading: Optional[Mapping[str, Any]],
    max_harm_percent: float,
    min_users: int,
    action_result: Optional[str],
) -> str:
    """The alert for one guardrail check, as Slack and the webhook show it.

    ``kind`` is how the metric is analysed (``metric_kinds.known_kind``), not
    its stored label: a metric stored under an existing label with a kind of
    its own (#2599) is described by its kind."""
    if state == BREACHED:
        reading = reading or {}
        breached = next(
            (t for t in reading.get("treatments") or [] if t.get("breached")), {}
        )
        difference = breached.get("difference") or 0.0
        relative = breached.get("relative_difference_percent")
        fewest = min(
            (u for u in (reading.get("control_users"), breached.get("users")) if u),
            default=None,
        )
        text_ = (
            f"Guardrail breached: “{metric_name}” on experiment "
            f"“{experiment_name}”: "
            f"{_percent(None if relative is None else abs(relative))} "
            f"{'lower' if difference < 0 else 'higher'} in "
            f"{breached.get('variant_name', 'a treatment')} than control "
            f"(threshold {max_harm_percent:g}%), {_users(fewest)} users per group."
        )
    else:
        text_ = (
            f"Guardrail not measured: “{metric_name}” on experiment "
            f"“{experiment_name}”: "
            + _not_measured_sentence(reason, reading, event_name, min_users)
        )
    # A reading exists only for a metric the check classified (``measure``).
    if reading and kind == MEAN:
        text_ += (
            " Users, and the largest single user's share of the group's total: "
            + ", ".join(
                f"{name} {_users(users)} "
                f"({'no value' if share is None else _percent(share * 100.0)})"
                for name, users, share in _groups(reading)
            )
            + "."
        )
    ending = (
        "The experiment is paused."
        if action_result == PAUSED
        else ("Nothing was changed.")
    )
    return f"{text_} {ending}"


# --- the scheduler's pass -------------------------------------------------------


def _monotonic() -> float:
    return time.monotonic()


@dataclass
class GuardrailPass:
    """What one pass did. ``changed_ids`` are the experiments one of whose
    guardrails changed ``state:reason`` or acted (their cached detail is
    dropped), ``paused_ids`` those it paused, and ``alerts`` the
    notifications to send, each the keyword arguments of
    ``NotificationService.notify_guardrail``."""

    checked: int = 0
    failed: int = 0
    unreached: int = 0
    changed_ids: List[Any] = field(default_factory=list)
    paused_ids: List[Any] = field(default_factory=list)
    alerts: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class _Outcome:
    experiment_id: Any
    changed: bool
    paused: bool
    alert: Optional[Dict[str, Any]]


def due_guardrails(db: Session) -> List[Any]:
    """The ids of the guardrails to check: on a metric of an active
    experiment that is not a bandit, the oldest ``checked_at`` first, never
    checked first."""
    rows = (
        db.query(Guardrail.id)
        .join(Metric, Metric.id == Guardrail.metric_id)
        .join(Experiment, Experiment.id == Metric.experiment_id)
        .filter(
            Experiment.status == ExperimentStatus.ACTIVE,
            or_(
                Experiment.optimization_type.is_(None),
                Experiment.optimization_type == "fixed",
            ),
        )
        .order_by(Guardrail.checked_at.asc().nulls_first(), Guardrail.id)
        .all()
    )
    return [row[0] for row in rows]


def run_guardrail_pass(
    db: Session,
    current_time: datetime,
    *,
    budget: float = PASS_BUDGET,
    clock: Optional[Callable[[], float]] = None,
) -> GuardrailPass:
    """Check the due guardrails (see the module docstring) with *db*, which
    has nothing pending. *current_time* is the tick's own time, written as
    each ``checked_at``. *clock* measures the budget (``time.monotonic``)."""
    clock = clock or _monotonic
    work = GuardrailPass()
    ids = due_guardrails(db)
    # The read ends here; each guardrail is a transaction of its own.
    db.rollback()
    started = clock()
    for index, guardrail_id in enumerate(ids):
        if clock() - started >= budget:
            work.unreached = len(ids) - index
            logger.warning(
                "Guardrail pass stopped at its %ss budget; %d guardrails wait "
                "for the next tick",
                budget,
                work.unreached,
            )
            break
        _check_one(db, guardrail_id, current_time, work)
    return work


def _check_one(
    db: Session, guardrail_id: Any, current_time: datetime, work: GuardrailPass
) -> None:
    """One guardrail, in a transaction of its own."""
    try:
        outcome = _check_and_record(db, guardrail_id, current_time)
        db.commit()
    except Exception as error:
        db.rollback()
        work.failed += 1
        logger.warning(
            "Guardrail %s could not be checked (%s); recorded as check_failed",
            guardrail_id,
            type(error).__name__,
        )
        try:
            outcome = _record_failure(db, guardrail_id, current_time)
            db.commit()
        except Exception as again:
            db.rollback()
            logger.error(
                "Guardrail %s: check_failed could not be recorded (%s)",
                guardrail_id,
                type(again).__name__,
            )
            return
    if outcome is None:
        return
    work.checked += 1
    if outcome.changed:
        work.changed_ids.append(outcome.experiment_id)
    if outcome.paused:
        work.paused_ids.append(outcome.experiment_id)
    if outcome.alert is not None:
        work.alerts.append(outcome.alert)


def _set_statement_timeout(db: Session) -> None:
    # The value is the module constant above, never request data.
    db.execute(text(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'"))  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text  # fmt: skip


def _read(
    db: Session, guardrail_id: Any
) -> Tuple[Optional[Guardrail], Optional[Metric], Optional[Experiment]]:
    guardrail = (
        db.query(Guardrail)
        .filter(Guardrail.id == guardrail_id)
        .populate_existing()
        .one_or_none()
    )
    if guardrail is None or guardrail.metric_id is None:
        return None, None, None
    metric = (
        db.query(Metric)
        .filter(Metric.id == guardrail.metric_id)
        .populate_existing()
        .one_or_none()
    )
    if metric is None:
        return None, None, None
    experiment = (
        db.query(Experiment)
        .filter(Experiment.id == metric.experiment_id)
        .populate_existing()
        .one_or_none()
    )
    return guardrail, metric, experiment


def _checkable(experiment: Optional[Experiment]) -> bool:
    return (
        experiment is not None
        and experiment.status == ExperimentStatus.ACTIVE
        and (experiment.optimization_type or "fixed") == "fixed"
    )


def newest_event_at(
    db: Session, experiment_id: Any, metric: Metric, current_time: datetime
) -> Optional[datetime]:
    """When the server received the newest of the experiment's events of
    *metric* (its ``updated_at``, naive UTC, read as UTC), or None. A time
    after *current_time* is read as *current_time*."""
    newest = (
        db.query(func.max(Event.updated_at))
        .filter(
            Event.experiment_id == experiment_id,
            metric_event_filter(metric_events(metric, all_assigned=True)),
        )
        .scalar()
    )
    if newest is None:
        return None
    if newest.tzinfo is None:
        newest = newest.replace(tzinfo=timezone.utc)
    return min(newest, current_time)


def measure(
    db: Session,
    experiment: Experiment,
    metric: Metric,
    guardrail: Guardrail,
    current_time: datetime,
) -> Tuple[GuardrailCheck, Optional[datetime]]:
    """The guardrail's check on the arms as the results read them, and the
    newest matching event it was given. The metric is classified before its
    events are read: a kind that is neither a mean nor a proportion raises
    ``MetricKindRefused``, and the pass records it as ``check_failed``.

    Every assigned user is read, also in an experiment with an activation
    event (#2599), whose results count only the users who sent it: a guardrail
    protects everybody assigned."""
    as_mean = analysed_as_mean(metric)
    analysis = AnalysisService(db)
    rows = analysis.calculate_metric_results(experiment, metric, all_assigned=True)[
        "variant_results"
    ]
    newest = newest_event_at(db, experiment.id, metric, current_time)
    settings = {
        "lower_is_better": bool(metric.lower_is_better),
        "max_harm_percent": guardrail.max_harm_percent,
        "min_users": guardrail.min_users,
        "newest_event_at": newest,
        "now": current_time,
    }
    if as_mean:
        check = check_mean_arms(
            prepare_mean_arms(analysis, experiment, metric, rows, all_assigned=True),
            **settings,
        )
    else:
        check = check_conversion_arms(
            [
                (
                    BinomialVariant(
                        row["variant_id"], row["variant_name"], row["is_control"]
                    ),
                    row["sample_size"],
                    row["conversions"],
                )
                for row in rows
            ],
            **settings,
        )
    return check, newest


def episode(state: str, reason: Optional[str]) -> str:
    """``state:reason``, or the state alone when measured."""
    return state if reason is None else f"{state}:{reason}"


def _alerts(state: str, reason: Optional[str]) -> bool:
    """Whether this state and reason are alerted: a breach and every
    not-measured reason but ``not_checked_yet``."""
    return state == BREACHED or (state == NOT_MEASURED and reason != NOT_CHECKED_YET)


def _claim(db: Session, guardrail_id: Any, *conditions: Any, **values: Any) -> bool:
    """An update of one guardrail that must change its row: True when it
    did, False when another check already had."""
    result = db.execute(
        update(Guardrail)
        .where(Guardrail.id == guardrail_id, *conditions)
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


def _check_and_record(
    db: Session, guardrail_id: Any, current_time: datetime
) -> Optional[_Outcome]:
    """Steps 1-4 of the module docstring, in the caller's transaction."""
    _set_statement_timeout(db)
    guardrail, metric, experiment = _read(db, guardrail_id)
    if not _checkable(experiment):
        return None
    check, newest = measure(db, experiment, metric, guardrail, current_time)
    # A mean metric's guardrail only alerts, whatever its stored action: the
    # writers refuse ``pause`` on one, and the pass does not rely on that.
    acts = (
        check.state == BREACHED
        and guardrail.action == "pause"
        and guardrail.acted_at is None
        and not analysed_as_mean(metric)
    )
    if acts:
        # The experiment's row again, for update: a person may have changed
        # it since it was read. Nothing is written over a change of theirs.
        experiment = (
            db.query(Experiment)
            .filter(Experiment.id == experiment.id)
            .with_for_update()
            .populate_existing()
            .one_or_none()
        )
        if experiment is None or experiment.status != ExperimentStatus.ACTIVE:
            return None
    return _record(
        db,
        experiment,
        metric,
        guardrail,
        current_time,
        state=check.state,
        reason=check.reason,
        reading=reading_of(check, newest),
        acts=acts,
    )


def _record_failure(
    db: Session, guardrail_id: Any, current_time: datetime
) -> Optional[_Outcome]:
    """``not_measured``, ``check_failed``, with no reading, after a check
    that raised and was rolled back."""
    _set_statement_timeout(db)
    guardrail, metric, experiment = _read(db, guardrail_id)
    if not _checkable(experiment):
        return None
    return _record(
        db,
        experiment,
        metric,
        guardrail,
        current_time,
        state=NOT_MEASURED,
        reason=CHECK_FAILED,
        reading=None,
        acts=False,
    )


def _record(
    db: Session,
    experiment: Experiment,
    metric: Metric,
    guardrail: Guardrail,
    current_time: datetime,
    *,
    state: str,
    reason: Optional[str],
    reading: Optional[Dict[str, Any]],
    acts: bool,
) -> _Outcome:
    """Write the check; act and alert as the module docstring says."""
    before = episode(guardrail.state, guardrail.reason)
    guardrail.state = state
    guardrail.reason = reason
    guardrail.reading = reading
    guardrail.checked_at = current_time
    db.flush()
    now = episode(state, reason)
    names = (
        f"guardrail {guardrail.id} on metric “{metric.name}”",
        f"{state}" if reason is None else f"{state} ({reason})",
    )

    paused = False
    if acts and _claim(
        db,
        guardrail.id,
        Guardrail.acted_at.is_(None),
        acted_at=current_time,
        action_result=PAUSED,
    ):
        snapshot = audit_snapshot(EntityType.EXPERIMENT, experiment)
        experiment.status = ExperimentStatus.PAUSED
        experiment.updated_at = current_time
        db.flush()
        old_value, new_value = audit_changes(
            snapshot, audit_snapshot(EntityType.EXPERIMENT, experiment)
        )
        AuditService.record_in_savepoint(
            db,
            actor=SYSTEM_EXPERIMENT_SCHEDULER,
            action=ActionType.EXPERIMENT_PAUSE,
            entity_type=EntityType.EXPERIMENT,
            entity_id=experiment.id,
            entity_name=experiment.name,
            before=old_value,
            after=new_value,
            reason=f"{names[0]} breached",
        )
        paused = True

    alert = None
    if _claim(
        db, guardrail.id, Guardrail.alerted.is_distinct_from(now), alerted=now
    ) and _alerts(state, reason):
        entry = {
            "actor": SYSTEM_EXPERIMENT_SCHEDULER,
            "entity_type": EntityType.EXPERIMENT,
            "entity_id": experiment.id,
            "entity_name": experiment.name,
            "after": {
                "guardrail_id": str(guardrail.id),
                "state": state,
                "reason": reason,
            },
            "reason": f"{names[0]}: {names[1]}",
        }
        if state == BREACHED:
            AuditService.record_in_savepoint(
                db, action=ActionType.GUARDRAIL_BREACHED, **entry
            )
        else:
            AuditService.record_in_savepoint(
                db, action=ActionType.GUARDRAIL_NOT_MEASURED, **entry
            )
        action_result = PAUSED if paused else None
        alert = {
            "experiment_id": str(experiment.id),
            "experiment_name": experiment.name,
            "metric_name": metric.name,
            "guardrail_id": str(guardrail.id),
            "state": state,
            "reason": reason,
            "action": guardrail.action,
            "action_result": action_result,
            "reading": reading,
            "message": alert_text(
                experiment_name=experiment.name,
                metric_name=metric.name,
                event_name=single_event_name(metric),
                kind=known_kind(metric),
                state=state,
                reason=reason,
                reading=reading,
                max_harm_percent=guardrail.max_harm_percent,
                min_users=guardrail.min_users,
                action_result=action_result,
            ),
        }
    return _Outcome(
        experiment_id=experiment.id,
        changed=paused or before != now,
        paused=paused,
        alert=alert,
    )
