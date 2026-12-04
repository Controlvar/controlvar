#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 The Controlvar authors
# SPDX-License-Identifier: Apache-2.0
"""Load a generated history plan into a development database.

A history plan is a JSON Lines file: a ``start`` line, then ``assign``,
``event`` and ``history_only`` lines, then an ``end`` line with the count of
each kind. The plan is made on a calendar of numbered days whose day 0 is a
Monday; this script moves every time by a whole number of weeks, so the
plan's last day becomes the most recent complete day (UTC) and every row
keeps its weekday.

What it writes, in one transaction:

* for each ``assign``: the ``Assignment`` row ``POST /api/v1/tracking/assign``
  writes for a new user (no context on the row) and its exposure event, built
  as ``EventService.track_exposure`` builds it, with the plan's context as the
  event's metadata;
* for each ``event``: the event ``POST /api/v1/tracking/batch`` stores for a
  body whose ``event_type`` is the line's ``name``, tagged with the
  experiment and the user's variant, or untagged history when ``exp`` is
  null;
* every row's ``created_at`` and ``updated_at`` is the line's ``at`` after
  the shift, in whole seconds;
* each experiment's ``start_date`` becomes its earliest assignment.

After the commit, and only then, it clears the experiment detail cache and
the results cache of each experiment, as the experiment scheduler does when
it starts or completes one. Both clears are best effort: a cache that cannot
be reached is logged as a warning and the load still succeeds.

It does not write a ``holdout_population`` row, does not evaluate an
experiment's targeting rules and does not consult identity links. It leaves
``BanditState`` to the bandit scheduler, which reads the new assignments on
its next run.

It refuses, with exit status 1, one line naming the plan line and the rule,
and nothing written:

* a line that is not a JSON object (NaN and Infinity included), a ``v``
  other than 1, a line without exactly its kind's keys, a value of the wrong
  type, an ``at`` not written ``YYYY-MM-DDTHH:MM:SS+00:00``, a ``day0`` that
  is not a Monday, a ``days`` that ends the plan past the last date, a first
  line that is not ``start``, a missing ``end`` or a line after it, and counts
  that disagree with the lines;
* an ``event`` line whose name is an exposure type (``exposure`` or
  ``experiment_exposure``): the loader writes each assignment's exposure;
* an assignment before day 0, any ``at`` after the plan's last day, and an
  ``at`` in the future once moved;
* a second assignment of one user in one experiment, an event before its
  user's assignment in that experiment (only ``exp: null`` history may come
  first), and a ``history_only`` user who has an assignment;
* an assignment, context or event that the tracking API's request rules
  refuse;
* an unknown experiment key or variant name, an experiment that is not
  ACTIVE, one that balances its split within groups, and one that already has
  assignments;
* a user the active global holdout holds out, a user the experiment's
  exclusion group does not give that experiment, and a user assigned to two
  experiments of one exclusion group.

It runs only in development and test (``ENVIRONMENT``, then ``APP_ENV``), and
exits 78 elsewhere.

Usage:
    python backend/scripts/load_demo_history.py --plan FILE
    python -m backend.scripts.load_demo_history --plan FILE
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import re
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import func

from backend.app.api import experiment_cache
from backend.app.api.v1.endpoints import results as results_endpoints
from backend.app.core import balanced_blocks
from backend.app.core.context_limits import check_context
from backend.app.db.session import SessionLocal
from backend.app.models import register_core_models
from backend.app.models.assignment import Assignment
from backend.app.models.event import Event, EventType
from backend.app.models.experiment import Experiment, ExperimentStatus, Variant
from backend.app.schemas.tracking import (
    AssignmentRequest,
    EventCreate,
    UntaggedEventCreate,
)
from backend.app.services.event_matching import EXPOSURE_EVENT_TYPES
from backend.app.services.event_service import EventService
from backend.app.services.global_holdout_service import GlobalHoldoutService
from backend.app.services.mutual_exclusion_service import MutualExclusionService
from backend.scripts.seed_guard import require_development_environment

#: The name the environment guard prints.
GUARD_NAME = "demo-history"
#: Rows added before each flush.
BATCH_SIZE = 1000

#: Every line's keys, by kind.
KEYS: Dict[str, frozenset] = {
    "start": frozenset(
        {"v", "kind", "app", "scenario", "seed", "generated_at", "day0", "days"}
    ),
    "assign": frozenset({"v", "kind", "user", "exp", "variant", "at", "context"}),
    "event": frozenset({"v", "kind", "user", "exp", "name", "value", "at"}),
    "history_only": frozenset({"v", "kind", "user"}),
    "end": frozenset({"v", "kind", "counts"}),
}
#: The kinds ``end.counts`` counts.
COUNTED = ("assign", "event", "history_only")

_AT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\+00:00")
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


class Refused(Exception):
    """A plan the loader will not load: the line number and the rule."""

    def __init__(self, line: int, rule: str) -> None:
        super().__init__(f"line {line}: {rule}")
        self.line = line
        self.rule = rule


class _NotFinite(ValueError):
    pass


class _DuplicateKey(ValueError):
    pass


@dataclass
class AssignLine:
    line: int
    user: str
    exp: str
    variant: str
    at: datetime
    context: Optional[Dict[str, Any]]


@dataclass
class EventLine:
    line: int
    user: str
    exp: Optional[str]
    name: str
    value: Optional[float]
    at: datetime


@dataclass
class Plan:
    app: str
    scenario: str
    seed: int
    day0: date
    days: int
    shift: timedelta
    gap_days: int
    #: The end of the plan's last day (UTC), before the move.
    end: datetime
    assigns: List[AssignLine] = field(default_factory=list)
    events: List[EventLine] = field(default_factory=list)
    history_only: List[Tuple[str, int]] = field(default_factory=list)
    lines: int = 0

    @property
    def last_day(self) -> date:
        """The plan's last day once moved."""
        return self.day0 + timedelta(days=self.days - 1) + self.shift


# ---------------------------------------------------------------------------
# Reading the plan (no database)
# ---------------------------------------------------------------------------


def _refuse_constant(_name: str) -> Any:
    raise _NotFinite()


def _finite_float(text: str) -> float:
    number = float(text)
    if not math.isfinite(number):
        raise _NotFinite()
    return number


def _object(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateKey()
        result[key] = value
    return result


def _parse_line(text: str, line: int) -> Dict[str, Any]:
    try:
        value = json.loads(
            text,
            parse_constant=_refuse_constant,
            parse_float=_finite_float,
            object_pairs_hook=_object,
        )
    except _NotFinite:
        raise Refused(line, "NaN, Infinity or a number too large for a double")
    except _DuplicateKey:
        raise Refused(line, "a key appears twice")
    except ValueError:
        raise Refused(line, "not a JSON object")
    if not isinstance(value, dict):
        raise Refused(line, "not a JSON object")
    return value


def _is_text(value: Any) -> bool:
    return isinstance(value, str) and value != ""


def _is_int(value: Any) -> bool:
    return type(value) is int


def _at(value: Any, line: int) -> datetime:
    if not (isinstance(value, str) and _AT.fullmatch(value)):
        raise Refused(line, "`at` is not written YYYY-MM-DDTHH:MM:SS+00:00")
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        raise Refused(line, "`at` is not a date and time")


def _shift(day0: date, days: int, now: datetime) -> Tuple[timedelta, int]:
    """The whole-week shift that moves the plan's last day to the most recent
    complete day or up to six days before it, and that gap in days."""
    last = day0 + timedelta(days=days - 1)
    yesterday = now.astimezone(timezone.utc).date() - timedelta(days=1)
    weeks = (yesterday - last).days // 7
    shift = timedelta(days=7 * weeks)
    return shift, (yesterday - (last + shift)).days


def _start(record: Dict[str, Any], now: datetime) -> Plan:
    if not (
        _is_text(record["app"])
        and _is_text(record["scenario"])
        and _is_int(record["seed"])
        and _is_text(record["generated_at"])
        and _is_int(record["days"])
        and record["days"] >= 1
        and isinstance(record["day0"], str)
        and _DAY.fullmatch(record["day0"])
    ):
        raise Refused(1, "a start field has the wrong type")
    try:
        day0 = date.fromisoformat(record["day0"])
    except ValueError:
        raise Refused(1, "`day0` is not a date")
    if day0.weekday() != 0:
        raise Refused(1, "`day0` is not a Monday")
    try:
        shift, gap = _shift(day0, record["days"], now)
        end = datetime.combine(
            day0 + timedelta(days=record["days"]), datetime.min.time(), timezone.utc
        )
    except OverflowError:
        raise Refused(1, "`days` is too large: the plan ends past the last date")
    return Plan(
        app=record["app"],
        scenario=record["scenario"],
        seed=record["seed"],
        day0=day0,
        days=record["days"],
        shift=shift,
        gap_days=gap,
        end=end,
    )


def _check_time(plan: Plan, at: datetime, line: int, now: datetime) -> None:
    try:
        moved = at + plan.shift
    except OverflowError:
        raise Refused(line, "`at` moves past the first or last date")
    if moved > now:
        raise Refused(line, "`at` is in the future once moved")
    if at >= plan.end:
        raise Refused(line, "`at` is after the plan's last day")


def _assign(plan: Plan, record: Dict[str, Any], line: int, now: datetime) -> None:
    context = record["context"]
    if not (
        _is_text(record["user"])
        and _is_text(record["exp"])
        and _is_text(record["variant"])
        and (context is None or isinstance(context, dict))
    ):
        raise Refused(line, "an assign field has the wrong type")
    at = _at(record["at"], line)
    _check_time(plan, at, line, now)
    day0 = datetime.combine(plan.day0, datetime.min.time(), timezone.utc)
    if at < day0:
        raise Refused(line, "an assignment before day 0")
    try:
        AssignmentRequest(
            experiment_key=record["exp"], user_id=record["user"], context=context
        )
    except ValidationError as exc:
        raise Refused(line, f"the tracking API refuses this assignment ({_why(exc)})")
    try:
        check_context(context)
    except HTTPException as exc:
        raise Refused(line, f"the tracking API refuses this context: {exc.detail}")
    plan.assigns.append(
        AssignLine(line, record["user"], record["exp"], record["variant"], at, context)
    )


def _event(plan: Plan, record: Dict[str, Any], line: int, now: datetime) -> None:
    value = record["value"]
    if not (
        _is_text(record["user"])
        and (record["exp"] is None or _is_text(record["exp"]))
        and _is_text(record["name"])
        and (
            value is None
            or (isinstance(value, (int, float)) and not isinstance(value, bool))
        )
    ):
        raise Refused(line, "an event field has the wrong type")
    if record["name"] in EXPOSURE_EVENT_TYPES:
        raise Refused(
            line,
            "an event line names an exposure; the loader writes each "
            "assignment's exposure itself",
        )
    at = _at(record["at"], line)
    _check_time(plan, at, line, now)
    plan.events.append(
        EventLine(line, record["user"], record["exp"], record["name"], value, at)
    )


def _counts(plan: Plan, record: Dict[str, Any], line: int) -> None:
    counts = record["counts"]
    if not (
        isinstance(counts, dict)
        and set(counts) <= set(COUNTED)
        and all(_is_int(n) for n in counts.values())
    ):
        raise Refused(line, "`counts` has the wrong shape")
    found = {
        "assign": len(plan.assigns),
        "event": len(plan.events),
        "history_only": len(plan.history_only),
    }
    for kind in COUNTED:
        if counts.get(kind, 0) != found[kind]:
            raise Refused(
                line,
                f"`counts` says {counts.get(kind, 0)} {kind} lines, "
                f"the plan has {found[kind]}",
            )


def _why(exc: ValidationError) -> str:
    """Where and what, never the value."""
    first = exc.errors()[0]
    where = ".".join(str(part) for part in first.get("loc", ())) or "value"
    return f"{where}: {first.get('type', 'invalid')}"


def read_plan(text: str, now: datetime) -> Plan:
    """Every rule that needs no database; raises :class:`Refused`."""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if not lines:
        raise Refused(1, "the plan is empty")
    plan: Optional[Plan] = None
    ended = False
    seen: Dict[Tuple[str, str], AssignLine] = {}
    for number, raw in enumerate(lines, start=1):
        if ended:
            raise Refused(number, "a line after the end line")
        record = _parse_line(raw, number)
        if not (_is_int(record.get("v")) and record.get("v") == 1):
            raise Refused(number, "`v` is not 1")
        kind = record.get("kind")
        if not isinstance(kind, str) or kind not in KEYS:
            raise Refused(number, "unknown `kind`")
        if set(record) != KEYS[kind]:
            raise Refused(number, f"not exactly the keys of a `{kind}` line")
        if (number == 1) != (kind == "start"):
            raise Refused(number, "the start line must be the first line, once")
        if kind == "start":
            plan = _start(record, now)
            continue
        assert plan is not None
        if kind == "assign":
            _assign(plan, record, number, now)
            current = plan.assigns[-1]
            pair = (current.user, current.exp)
            if pair in seen:
                raise Refused(number, "a second assignment of a user in one experiment")
            seen[pair] = current
        elif kind == "event":
            _event(plan, record, number, now)
        elif kind == "history_only":
            if not _is_text(record["user"]):
                raise Refused(number, "a history_only field has the wrong type")
            plan.history_only.append((record["user"], number))
        else:
            _counts(plan, record, number)
            ended = True
    if not ended:
        raise Refused(len(lines), "the plan has no end line")
    assert plan is not None
    plan.lines = len(lines)
    for event in plan.events:
        if event.exp is None:
            continue
        assigned = seen.get((event.user, event.exp))
        if assigned is None or event.at < assigned.at:
            raise Refused(
                event.line,
                "an event before its user's assignment in that experiment "
                "(only `exp: null` history may come first)",
            )
    assigned_users = {a.user for a in plan.assigns}
    for user, number in plan.history_only:
        if user in assigned_users:
            raise Refused(number, "a history_only user has an assignment")
    return plan


# ---------------------------------------------------------------------------
# Checking against the database (reads only)
# ---------------------------------------------------------------------------


@dataclass
class Target:
    experiment: Experiment
    variants: Dict[str, Variant]
    old_start: Optional[datetime]
    new_start: Optional[datetime] = None
    assignments: int = 0
    events: int = 0


def _resolve(db, plan: Plan) -> Dict[str, Target]:
    targets: Dict[str, Target] = {}
    holdouts = GlobalHoldoutService(db)
    holdout = holdouts.get_active_holdout()
    exclusion = MutualExclusionService(db)
    groups_of_user: Dict[Tuple[str, Any], str] = {}
    for assign in plan.assigns:
        target = targets.get(assign.exp)
        if target is None:
            target = _target(db, assign)
            targets[assign.exp] = target
        experiment = target.experiment
        if assign.variant not in target.variants:
            raise Refused(assign.line, "the experiment has no variant of this name")
        if holdouts.is_user_in_holdout(assign.user, holdout=holdout)[0]:
            raise Refused(
                assign.line,
                "the active global holdout holds this user out, so "
                "/tracking/assign would not assign them",
            )
        group_id = experiment.mutual_exclusion_group_id
        if group_id is not None:
            other = groups_of_user.setdefault((assign.user, group_id), assign.exp)
            if other != assign.exp:
                raise Refused(
                    assign.line,
                    "a user assigned to two experiments of one exclusion group",
                )
            if not exclusion.is_user_eligible_for_experiment(
                assign.user, experiment.id
            ):
                raise Refused(
                    assign.line,
                    "the exclusion group does not give this user this experiment, "
                    "so /tracking/assign would not assign them",
                )
    return targets


def _target(db, assign: AssignLine) -> Target:
    experiment = db.query(Experiment).filter(Experiment.key == assign.exp).first()
    if experiment is None:
        raise Refused(assign.line, "no experiment has this key")
    if experiment.status != ExperimentStatus.ACTIVE:
        raise Refused(assign.line, "the experiment is not ACTIVE")
    if balanced_blocks.balance_setting(experiment) is not None:
        raise Refused(
            assign.line,
            "the experiment balances its split within groups, which this "
            "loader does not write",
        )
    existing = (
        db.query(func.count(Assignment.id))
        .filter(Assignment.experiment_id == experiment.id)
        .scalar()
    )
    if existing:
        raise Refused(assign.line, "the experiment already has assignments")
    return Target(
        experiment=experiment,
        variants={variant.name: variant for variant in experiment.variants},
        old_start=experiment.start_date,
    )


# ---------------------------------------------------------------------------
# Building and writing the rows
# ---------------------------------------------------------------------------


def _naive(moment: datetime) -> datetime:
    return moment.astimezone(timezone.utc).replace(tzinfo=None)


def _build(
    plan: Plan, targets: Dict[str, Target]
) -> Tuple[List[Assignment], List[Event], int]:
    assignments: List[Assignment] = []
    events: List[Event] = []
    variant_of: Dict[Tuple[str, str], Variant] = {}
    for assign in plan.assigns:
        target = targets[assign.exp]
        variant = target.variants[assign.variant]
        variant_of[(assign.user, assign.exp)] = variant
        at = assign.at + plan.shift
        assignments.append(
            Assignment(
                user_id=assign.user,
                experiment_id=target.experiment.id,
                variant_id=variant.id,
                created_at=_naive(at),
                updated_at=_naive(at),
            )
        )
        # The dictionary EventService.track_exposure passes, and the time.
        exposure = EventService.build_event(
            {
                "user_id": assign.user,
                "event_type": EventType.EXPOSURE.value,
                "event_name": "variant_exposure",
                "experiment_id": str(target.experiment.id),
                "variant_id": str(variant.id),
                "properties": assign.context or {},
                "timestamp": at,
            }
        )
        exposure.updated_at = _naive(at)
        events.append(exposure)
        target.assignments += 1
        target.events += 1
        if target.new_start is None or at < target.new_start:
            target.new_start = at
    untagged = 0
    for line in plan.events:
        at = line.at + plan.shift
        experiment_id = variant_id = None
        if line.exp is not None:
            target = targets[line.exp]
            experiment_id = str(target.experiment.id)
            variant_id = str(variant_of[(line.user, line.exp)].id)
            target.events += 1
        else:
            untagged += 1
        model = EventCreate if experiment_id else UntaggedEventCreate
        try:
            # What /tracking/batch builds for a body with this event_type.
            data = model(
                user_id=line.user,
                event_type=line.name,
                event_name=line.name,
                experiment_id=experiment_id,
                variant_id=variant_id,
                value=line.value,
                properties=None,
                timestamp=at,
            )
        except ValidationError as exc:
            raise Refused(
                line.line, f"the tracking API refuses this event ({_why(exc)})"
            )
        event = EventService.build_event(data, allow_untagged=True)
        event.updated_at = _naive(at)
        events.append(event)
    return assignments, events, untagged


def _add_in_batches(db, rows: Sequence[Any]) -> None:
    for start in range(0, len(rows), BATCH_SIZE):
        db.add_all(rows[start : start + BATCH_SIZE])
        db.flush()


async def _clear_caches(experiment_ids: List[Any]) -> None:
    """What the experiment scheduler clears after it starts an experiment."""
    await experiment_cache.drop_cached_experiment_details(experiment_ids)
    for experiment_id in experiment_ids:
        await results_endpoints.clear_cached_results(experiment_id)


def _when(moment: Optional[datetime]) -> str:
    if moment is None:
        return "none"
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main(
    argv: Optional[List[str]] = None,
    *,
    session_factory: Optional[Callable[[], Any]] = None,
    now: Optional[datetime] = None,
) -> int:
    """Load ``--plan``; 0 when loaded, 1 when refused or rolled back.

    ``session_factory`` and ``now`` are for tests: the database session
    (``SessionLocal`` otherwise) and the current time (aware).
    """
    require_development_environment(GUARD_NAME)
    parser = argparse.ArgumentParser(
        description="Load a generated history plan into a development database"
    )
    parser.add_argument(
        "--plan", required=True, metavar="FILE", help="The history plan (JSONL)"
    )
    args = parser.parse_args(argv)
    now = now or datetime.now(timezone.utc)

    try:
        text = Path(args.plan).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        print(
            f"refused: the plan cannot be read ({type(exc).__name__})", file=sys.stderr
        )
        return 1
    try:
        plan = read_plan(text, now)
    except Refused as refusal:
        print(f"refused: {refusal}. Nothing was written.", file=sys.stderr)
        return 1

    register_core_models()
    db = (session_factory or SessionLocal)()
    try:
        try:
            targets = _resolve(db, plan)
            assignments, events, untagged = _build(plan, targets)
        except Refused as refusal:
            db.rollback()
            print(f"refused: {refusal}. Nothing was written.", file=sys.stderr)
            return 1
        except Exception as exc:
            db.rollback()
            # The type only: a database error's text repeats the query's values.
            print(
                f"refused: reading the database failed ({type(exc).__name__}). "
                "Nothing was written.",
                file=sys.stderr,
            )
            return 1
        ids = [target.experiment.id for target in targets.values()]
        report = [
            (
                target.experiment.id,
                target.assignments,
                target.events,
                target.old_start,
                target.new_start,
            )
            for target in targets.values()
        ]
        try:
            for target in targets.values():
                target.experiment.start_date = target.new_start
            _add_in_batches(db, assignments)
            _add_in_batches(db, events)
            db.commit()
        except Exception as exc:
            db.rollback()
            # The type only: a database error's text repeats the row's values.
            print(
                f"refused: the load failed ({type(exc).__name__}) and was rolled "
                "back. Nothing was written.",
                file=sys.stderr,
            )
            return 1
    finally:
        db.close()

    asyncio.run(_clear_caches(ids))

    print(
        f"Loaded the {plan.app} plan (scenario {plan.scenario}, seed {plan.seed}): "
        f"{plan.lines} lines."
    )
    print(
        f"Moved {plan.shift.days // 7} weeks: the plan's last day is "
        f"{plan.last_day.isoformat()}, {plan.gap_days} days before yesterday (UTC)."
    )
    for experiment_id, n_assign, n_events, old, new in report:
        print(
            f"  experiment {experiment_id}: {n_assign} assignments, {n_events} events "
            f"(exposures included); start_date {_when(old)} -> {_when(new)}"
        )
    print(f"  untagged history: {untagged} events")
    print(
        "Committed in one transaction, then cleared the experiment and results "
        "caches (best effort: a cache that cannot be reached is logged above)."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
