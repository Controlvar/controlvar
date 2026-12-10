# SPDX-FileCopyrightText: 2026 The Controlvar authors
# SPDX-License-Identifier: Apache-2.0
"""``backend/scripts/load_demo_history.py`` loads a history plan as the
tracking routes would have written it.

The database tests run on the test database (``db_session``). Each makes its
own experiments and users, all named with one random tag, and deletes them
afterwards; an active global holdout another test left behind is set aside
for the duration and restored. The guard tests need no database.

The plan's day 0 is Monday 2026-01-05 and it lasts 14 days. With the tests'
``NOW``, Sunday 2026-11-29 14:00 UTC, yesterday is Saturday 2026-11-28, the
plan's last day (Sunday 2026-01-18) moves 44 weeks to Sunday 2026-11-22, six
days before yesterday.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import uuid
from collections import namedtuple
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from backend.app.api import experiment_cache
from backend.app.api.v1.endpoints import results as results_endpoints
from backend.app.api.v1.endpoints.tracking import track_batch_one
from backend.app.models.assignment import Assignment
from backend.app.models.event import Event
from backend.app.models.experiment import Experiment, ExperimentStatus, Variant
from backend.app.models.global_holdout import GlobalHoldout
from backend.app.models.mutual_exclusion_group import (
    MutualExclusionGroup,
    MutualExclusionGroupStatus,
)
from backend.app.schemas.tracking import EventBatchRequest
from backend.app.services.assignment_service import AssignmentService
from backend.app.services.global_holdout_service import holdout_bucket
from backend.app.services.mutual_exclusion_service import MutualExclusionService
from backend.scripts import load_demo_history as loader

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPT = REPO_ROOT / "backend" / "scripts" / "load_demo_history.py"

NOW = datetime(2026, 11, 29, 14, 0, 0, tzinfo=timezone.utc)
DAY0 = date(2026, 1, 5)
DAYS = 14
#: The whole-week move at NOW (see the module docstring).
SHIFT_AT_NOW = timedelta(weeks=44)
CONTEXT = {"country": "US", "device": "mobile", "persona": "casual", "returning": False}
#: Columns that differ between two users by construction.
OWN_COLUMNS = {"id", "user_id", "created_at", "updated_at"}

Exp = namedtuple("Exp", "id key start")


def at(day: int, hour: int = 8, minute: int = 0, second: int = 0) -> str:
    """A plan time on plan day ``day`` (0 is DAY0; negative is before it)."""
    moment = datetime.combine(DAY0, datetime.min.time(), timezone.utc) + timedelta(
        days=day, hours=hour, minutes=minute, seconds=second
    )
    return moment.isoformat()


def moved(text: str, shift: timedelta = SHIFT_AT_NOW) -> datetime:
    """A plan time once moved, as naive UTC (the stored form)."""
    return (datetime.fromisoformat(text) + shift).replace(tzinfo=None)


class PlanText:
    """A history plan, one compact sorted JSON object per line."""

    def __init__(self, day0: date = DAY0, days: int = DAYS) -> None:
        self.start = {
            "v": 1,
            "kind": "start",
            "app": "shoplab",
            "scenario": "baseline",
            "seed": 1,
            "generated_at": "2026-11-29T14:00:00+00:00",
            "day0": day0.isoformat(),
            "days": days,
        }
        self.rows: list[dict] = []

    def assign(self, user, exp, variant, when, context=None):
        self.rows.append(
            {
                "v": 1,
                "kind": "assign",
                "user": user,
                "exp": exp,
                "variant": variant,
                "at": when,
                "context": dict(CONTEXT) if context is None else context,
            }
        )
        return self

    def event(self, user, exp, name, when, value=None):
        self.rows.append(
            {
                "v": 1,
                "kind": "event",
                "user": user,
                "exp": exp,
                "name": name,
                "value": value,
                "at": when,
            }
        )
        return self

    def history_only(self, user):
        self.rows.append({"v": 1, "kind": "history_only", "user": user})
        return self

    def counts(self) -> dict:
        return {
            kind: sum(row["kind"] == kind for row in self.rows)
            for kind in ("assign", "event", "history_only")
        }

    def lines(self, counts: dict | None = None) -> list[str]:
        records = [self.start, *self.rows]
        records.append({"v": 1, "kind": "end", "counts": counts or self.counts()})
        return [
            json.dumps(record, sort_keys=True, separators=(",", ":"))
            for record in records
        ]

    def text(self, counts: dict | None = None) -> str:
        return "\n".join(self.lines(counts)) + "\n"


class World:
    """One test's experiments, users, groups and holdouts, all tagged."""

    def __init__(self, db, tmp_path: Path) -> None:
        self.db = db
        self.tmp_path = tmp_path
        self.tag = uuid.uuid4().hex[:10]
        self.experiment_ids: list = []
        self.group_ids: list = []
        self.holdout_ids: list = []
        self.parked = (
            db.query(GlobalHoldout).filter(GlobalHoldout.is_active.is_(True)).all()
        )
        self.parked_ids = [row.id for row in self.parked]
        for row in self.parked:
            row.is_active = False
        db.commit()

    def user(self, n) -> str:
        return f"ldh-{self.tag}-{n}"

    def experiment(
        self,
        label: str = "a",
        *,
        status: ExperimentStatus = ExperimentStatus.ACTIVE,
        variants=("control", "treatment"),
        **columns,
    ) -> Exp:
        start = (NOW - timedelta(days=14)).replace(tzinfo=None)
        experiment = Experiment(
            name=f"ldh {label} {self.tag}",
            key=f"ldh-{label}-{self.tag}",
            status=status,
            start_date=start,
            end_date=(NOW + timedelta(days=30)).replace(tzinfo=None),
            **columns,
        )
        self.db.add(experiment)
        self.db.flush()
        for index, name in enumerate(variants):
            self.db.add(
                Variant(
                    experiment_id=experiment.id,
                    name=name,
                    is_control=index == 0,
                    traffic_allocation=100 // len(variants),
                    configuration={"arm": name},
                )
            )
        self.db.commit()
        self.experiment_ids.append(experiment.id)
        return Exp(experiment.id, experiment.key, start)

    def group(self, status: MutualExclusionGroupStatus) -> object:
        group = MutualExclusionGroup(
            name=f"ldh-group-{self.tag}-{len(self.group_ids)}",
            traffic_allocation=1.0,
            status=status,
        )
        self.db.add(group)
        self.db.commit()
        self.group_ids.append(group.id)
        return group.id

    def holdout(self, percentage: int) -> GlobalHoldout:
        holdout = GlobalHoldout(
            name=f"ldh-holdout-{self.tag}",
            holdout_percentage=percentage,
            is_active=True,
        )
        self.db.add(holdout)
        self.db.commit()
        self.holdout_ids.append(holdout.id)
        return holdout

    def load(self, text: str, now: datetime = NOW, factory=None) -> int:
        path = self.tmp_path / f"plan-{uuid.uuid4().hex[:6]}.jsonl"
        path.write_text(text, encoding="utf-8")
        return loader.main(
            ["--plan", str(path)],
            session_factory=factory or (lambda: self.db),
            now=now,
        )

    def assignments(self) -> list:
        self.db.expire_all()
        return (
            self.db.query(Assignment)
            .filter(Assignment.experiment_id.in_(self.experiment_ids))
            .all()
        )

    def events(self) -> list:
        self.db.expire_all()
        return (
            self.db.query(Event).filter(Event.user_id.like(f"ldh-{self.tag}-%")).all()
        )

    def start_date(self, exp: Exp):
        self.db.expire_all()
        return self.db.get(Experiment, exp.id).start_date

    def cleanup(self) -> None:
        db = self.db
        db.rollback()
        db.query(Event).filter(Event.user_id.like(f"ldh-{self.tag}-%")).delete(
            synchronize_session=False
        )
        if self.experiment_ids:
            ids = self.experiment_ids
            db.query(Assignment).filter(Assignment.experiment_id.in_(ids)).delete(
                synchronize_session=False
            )
            db.query(Variant).filter(Variant.experiment_id.in_(ids)).delete(
                synchronize_session=False
            )
            db.query(Experiment).filter(Experiment.id.in_(ids)).delete(
                synchronize_session=False
            )
        if self.group_ids:
            db.query(MutualExclusionGroup).filter(
                MutualExclusionGroup.id.in_(self.group_ids)
            ).delete(synchronize_session=False)
        if self.holdout_ids:
            db.query(GlobalHoldout).filter(
                GlobalHoldout.id.in_(self.holdout_ids)
            ).delete(synchronize_session=False)
        db.commit()
        for holdout_id in self.parked_ids:
            db.get(GlobalHoldout, holdout_id).is_active = True
        db.commit()


@pytest.fixture
def world(db_session, tmp_path):
    w = World(db_session, tmp_path)
    try:
        yield w
    finally:
        w.cleanup()


@pytest.fixture(autouse=True)
def calls(monkeypatch):
    """Every cache invalidation the loader asks for, in order."""
    recorded: list = []

    async def drop(ids):
        recorded.append(("drop", sorted(str(i) for i in ids)))

    async def clear(experiment_id):
        recorded.append(("clear", str(experiment_id)))

    monkeypatch.setattr(experiment_cache, "drop_cached_experiment_details", drop)
    monkeypatch.setattr(results_endpoints, "clear_cached_results", clear)
    return recorded


def _row(model_row, model) -> dict:
    return {
        column.name: getattr(model_row, column.name)
        for column in model.__table__.columns
        if column.name not in OWN_COLUMNS
    }


# ---------------------------------------------------------------------------
# The rows
# ---------------------------------------------------------------------------


def test_the_rows_are_the_ones_the_tracking_routes_write(world, db_session):
    """One user through the loader; another through ``assign_user`` and the
    ``/tracking/batch`` handler. Every column is equal but ids, users and times,
    the variant included: the loaded user is put in the variant the route's
    hash gives the other, chosen so that it is not the experiment's first."""
    exp = world.experiment("same")
    experiment = db_session.get(Experiment, exp.id)
    service = AssignmentService(db_session)
    first = experiment.variants[0].id
    routed = next(
        world.user(f"routed{i}")
        for i in range(1000)
        if service._hash_user_to_variant(world.user(f"routed{i}"), experiment) != first
    )
    variant_id = service._hash_user_to_variant(routed, experiment)
    variant = next(v.name for v in experiment.variants if v.id == variant_id)
    loaded = world.user("loaded")
    history_loaded, history_routed = world.user("hl"), world.user("hr")
    plan = (
        PlanText()
        .event(loaded, None, "purchase", at(-2, 7), 12.5)
        .assign(loaded, exp.key, variant, at(2, 8, 14, 9))
        .event(loaded, exp.key, "purchase", at(2, 10), 40.0)
        .event(history_loaded, None, "purchase", at(-1, 7), 12.5)
        .history_only(history_loaded)
    )
    assert world.load(plan.text()) == 0

    result = AssignmentService(db_session).assign_user(
        user_id=routed, experiment_id=str(exp.id), context=dict(CONTEXT)
    )
    assert result["assigned"] is True
    answer = track_batch_one(
        EventBatchRequest(
            events=[
                {
                    "event_type": "purchase",
                    "user_id": routed,
                    "experiment_key": exp.key,
                    "value": 40.0,
                },
                {"event_type": "purchase", "user_id": history_routed, "value": 12.5},
            ]
        ),
        db_session,
    )
    assert (answer.success_count, answer.failure_count) == (2, 0)

    rows = {row.user_id: row for row in world.assignments()}
    assert set(rows) == {loaded, routed}
    assert _row(rows[loaded], Assignment) == _row(rows[routed], Assignment)
    assert rows[loaded].context is None
    assert rows[loaded].variant_id == variant_id != first

    events = world.events()
    assert len(events) == 7

    def one(user, event_type, tagged):
        found = [
            e
            for e in events
            if e.user_id == user
            and e.event_type == event_type
            and (e.experiment_id is not None) is tagged
        ]
        assert len(found) == 1, (event_type, tagged, len(found))
        return found[0]

    for event_type, tagged, loader_user, route_user in (
        ("exposure", True, loaded, routed),
        ("purchase", True, loaded, routed),
        ("purchase", False, history_loaded, history_routed),
    ):
        loaded_row = _row(one(loader_user, event_type, tagged), Event)
        assert loaded_row == _row(one(route_user, event_type, tagged), Event)
    exposure = one(loaded, "exposure", True)
    assert (exposure.event_name, exposure.variant_id) == (
        "variant_exposure",
        variant_id,
    )
    assert exposure.event_metadata == CONTEXT
    purchase = one(loaded, "purchase", True)
    assert (purchase.event_name, purchase.variant_id) == ("purchase", variant_id)


def test_every_row_is_stored_at_its_plan_time_in_whole_seconds(world):
    exp = world.experiment("times")
    u1, u2, u3 = world.user(1), world.user(2), world.user(3)
    plan = (
        PlanText()
        .event(u1, None, "purchase", at(-3, 10, 0, 1), 85.12)
        .assign(u1, exp.key, "control", at(1, 9, 30, 5))
        .event(u1, exp.key, "page_view", at(1, 9, 30, 5))
        .event(u1, exp.key, "purchase", at(2, 12, 0, 0), 40.0)
        .event(u2, None, "purchase", at(-1, 23, 59, 59), 12.5)
        .history_only(u2)
        .assign(u3, exp.key, "treatment", at(13, 23, 59, 59))
    )
    assert world.load(plan.text()) == 0

    expected = sorted(
        [
            (u1, "exposure", at(1, 9, 30, 5)),
            (u1, "page_view", at(1, 9, 30, 5)),
            (u1, "purchase", at(2, 12, 0, 0)),
            (u1, "purchase", at(-3, 10, 0, 1)),
            (u2, "purchase", at(-1, 23, 59, 59)),
            (u3, "exposure", at(13, 23, 59, 59)),
        ]
    )
    found = []
    for event in world.events():
        assert "." not in event.created_at, event.created_at
        assert event.updated_at.microsecond == 0
        assert event.updated_at == datetime.fromisoformat(event.created_at).replace(
            tzinfo=None
        )
        unmoved = datetime.fromisoformat(event.created_at) - SHIFT_AT_NOW
        found.append((event.user_id, event.event_type, unmoved.isoformat()))
    assert sorted(found) == expected

    assignments = {row.user_id: row for row in world.assignments()}
    assert assignments[u1].created_at == moved(at(1, 9, 30, 5))
    assert assignments[u3].created_at == moved(at(13, 23, 59, 59))
    for row in assignments.values():
        assert row.updated_at == row.created_at
        assert row.created_at.microsecond == 0

    history = next(
        e for e in world.events() if e.user_id == u1 and e.experiment_id is None
    )
    assert history.variant_id is None
    assert history.updated_at < assignments[u1].created_at


def test_the_move_is_whole_weeks_and_keeps_every_weekday(world):
    first, second = world.experiment("week1"), world.experiment("week2")
    times = [at(0, 0, 0, 0), at(3, 12, 0, 0), at(6, 18, 30, 0), at(13, 23, 59, 59)]
    later = NOW + timedelta(days=10)

    def plan_for(exp, prefix):
        plan = PlanText()
        for i, when in enumerate(times):
            user = world.user(f"{prefix}{i}")
            plan.assign(user, exp.key, "control", when)
            plan.event(user, exp.key, "click", when)
        return plan

    assert world.load(plan_for(first, "a").text(), now=NOW) == 0
    assert world.load(plan_for(second, "b").text(), now=later) == 0

    by_load = {first.id: [], second.id: []}
    for row in world.assignments():
        by_load[row.experiment_id].append(row.created_at)
    for exp, now in ((first, NOW), (second, later)):
        stored = sorted(by_load[exp.id])
        planned = sorted(datetime.fromisoformat(t).replace(tzinfo=None) for t in times)
        shifts = {s - p for s, p in zip(stored, planned)}
        assert len(shifts) == 1, shifts
        (shift,) = shifts
        assert shift.days % 7 == 0 and shift.seconds == 0, shift
        assert [s.weekday() for s in stored] == [p.weekday() for p in planned]
        yesterday = now.date() - timedelta(days=1)
        last_day = stored[-1].date()
        assert yesterday - timedelta(days=6) <= last_day <= yesterday, last_day
    planned_first = datetime.fromisoformat(times[0]).replace(tzinfo=None)
    assert min(by_load[first.id]) - planned_first == SHIFT_AT_NOW
    assert min(by_load[second.id]) - planned_first == SHIFT_AT_NOW + timedelta(weeks=2)

    def unmoved(exp, prefix, shift):
        """Every row of one load, with its user's number and its times less the move."""
        head = world.user(prefix)
        rows = [
            (
                "assignment",
                row.user_id[len(head) :],
                row.created_at - shift,
                row.updated_at - shift,
            )
            for row in world.assignments()
            if row.experiment_id == exp.id
        ]
        rows += [
            (
                event.event_type,
                event.user_id[len(head) :],
                datetime.fromisoformat(event.created_at).replace(tzinfo=None) - shift,
                event.updated_at - shift,
            )
            for event in world.events()
            if event.experiment_id == exp.id
        ]
        return sorted(rows)

    rows = unmoved(first, "a", SHIFT_AT_NOW)
    assert len(rows) == 3 * len(times)
    assert rows == unmoved(second, "b", SHIFT_AT_NOW + timedelta(weeks=2))


def test_start_date_is_the_earliest_assignment_not_the_earliest_history(world):
    exp = world.experiment("start")
    u1, u2, u3 = world.user(1), world.user(2), world.user(3)
    plan = (
        PlanText()
        .event(u1, None, "purchase", at(-5, 6, 0, 0), 10.0)
        .assign(u1, exp.key, "control", at(2, 7, 0, 0))
        .assign(u2, exp.key, "treatment", at(1, 22, 15, 0))
        .event(u2, None, "purchase", at(-2, 6, 0, 0), 10.0)
        .assign(u3, exp.key, "control", at(3, 1, 0, 0))
    )
    old = world.start_date(exp)
    assert world.load(plan.text()) == 0
    assert world.start_date(exp) == moved(at(1, 22, 15, 0))
    assert world.start_date(exp) != old


# ---------------------------------------------------------------------------
# Refusals
# ---------------------------------------------------------------------------


def _base(world, exp) -> PlanText:
    """Seven lines: start, assign, event, assign, history event, history_only, end."""
    u1, u2, u3 = world.user(1), world.user(2), world.user(3)
    return (
        PlanText()
        .assign(u1, exp.key, "control", at(1))
        .event(u1, exp.key, "page_view", at(1, 9))
        .assign(u2, exp.key, "treatment", at(2))
        .event(u3, None, "purchase", at(-2), 20.0)
        .history_only(u3)
    )


def _assert_refused(world, capsys, calls, rc, line, fragment, exps, assignments=0):
    err = capsys.readouterr().err
    assert rc == 1, err
    assert f"refused: line {line}: {fragment}" in err, err
    assert "Nothing was written." in err
    assert len(world.assignments()) == assignments
    assert world.events() == []
    for exp in exps:
        assert world.start_date(exp) == exp.start
    assert calls == []


def _replace(lines, index, **changes):
    record = json.loads(lines[index])
    record.update(changes)
    lines[index] = json.dumps(record, sort_keys=True, separators=(",", ":"))
    return lines


def _drop_key(lines, index, key):
    record = json.loads(lines[index])
    del record[key]
    lines[index] = json.dumps(record, sort_keys=True, separators=(",", ":"))
    return lines


# Each case: (id, change to the base plan's lines, refused line, message).
FORMAT_CASES = [
    (
        "not-json",
        lambda w, e, lines: lines[:2] + ["{not json"] + lines[3:],
        3,
        "not a JSON object",
    ),
    (
        "nan",
        lambda w, e, lines: (
            lines[:2] + [lines[2].replace('"value":null', '"value":NaN')] + lines[3:]
        ),
        3,
        "NaN, Infinity or a number too large for a double",
    ),
    ("v-not-1", lambda w, e, lines: _replace(lines, 1, v=2), 2, "`v` is not 1"),
    (
        "missing-key",
        lambda w, e, lines: _drop_key(lines, 1, "context"),
        2,
        "not exactly the keys of a `assign` line",
    ),
    (
        "fractional-seconds",
        lambda w, e, lines: _replace(lines, 2, at="2026-01-06T09:00:00.500000+00:00"),
        3,
        "`at` is not written YYYY-MM-DDTHH:MM:SS+00:00",
    ),
    (
        "day0-not-monday",
        lambda w, e, lines: _replace(lines, 0, day0="2026-01-06"),
        1,
        "`day0` is not a Monday",
    ),
    (
        "days-too-large",
        lambda w, e, lines: _replace(lines, 0, days=3_000_000),
        1,
        "`days` is too large: the plan ends past the last date",
    ),
    (
        # Day 0 in the year 9000 moves the plan back about 7,000 years, so
        # the first `at` (in 2026) would land before the year 1.
        "at-moves-past-the-first-date",
        lambda w, e, lines: _replace(lines, 0, day0="9000-01-06"),
        2,
        "`at` moves past the first or last date",
    ),
    (
        "event-named-exposure",
        lambda w, e, lines: _replace(lines, 2, name="exposure"),
        3,
        "an event line names an exposure; the loader writes each assignment's "
        "exposure itself",
    ),
    (
        "event-named-experiment-exposure",
        lambda w, e, lines: _replace(lines, 4, name="experiment_exposure"),
        5,
        "an event line names an exposure",
    ),
    (
        "assignment-before-day0",
        lambda w, e, lines: _replace(lines, 3, at=at(-1)),
        4,
        "an assignment before day 0",
    ),
    (
        "after-the-last-day",
        lambda w, e, lines: _replace(lines, 4, at=at(DAYS, 0, 0, 0)),
        5,
        "`at` is after the plan's last day",
    ),
    (
        "in-the-future",
        lambda w, e, lines: _replace(lines, 2, at=at(400)),
        3,
        "`at` is in the future once moved",
    ),
    (
        "second-assignment",
        lambda w, e, lines: _replace(lines, 3, user=w.user(1)),
        4,
        "a second assignment of a user in one experiment",
    ),
    (
        "event-before-assignment",
        lambda w, e, lines: _replace(lines, 2, at=at(0, 23)),
        3,
        "an event before its user's assignment in that experiment",
    ),
    (
        "event-without-assignment",
        lambda w, e, lines: _replace(lines, 4, exp=e.key),
        5,
        "an event before its user's assignment in that experiment",
    ),
    (
        "history-only-user-assigned",
        lambda w, e, lines: _replace(lines, 5, user=w.user(2)),
        6,
        "a history_only user has an assignment",
    ),
    ("no-end-line", lambda w, e, lines: lines[:-1], 6, "the plan has no end line"),
    (
        "counts-disagree-on-the-last-line",
        lambda w, e, lines: _replace(
            lines, 6, counts={"assign": 3, "event": 2, "history_only": 1}
        ),
        7,
        "`counts` says 3 assign lines, the plan has 2",
    ),
    (
        "line-after-end",
        lambda w, e, lines: lines + [lines[5]],
        8,
        "a line after the end line",
    ),
    (
        "start-not-first",
        lambda w, e, lines: [lines[1], lines[0], *lines[2:]],
        1,
        "the start line must be the first line, once",
    ),
    (
        "assignment-refused-by-the-api",
        lambda w, e, lines: _replace(lines, 3, user="ldh-" + "x" * 300),
        4,
        "the tracking API refuses this assignment (user_id: string_too_long)",
    ),
    (
        "context-refused-by-the-api",
        lambda w, e, lines: _replace(lines, 1, context={"a": [[[[[[[[[[1]]]]]]]]]]}),
        2,
        "the tracking API refuses this context: Targeting context nested more than 10",
    ),
    (
        "event-refused-by-the-api",
        lambda w, e, lines: _replace(lines, 4, value=1e13),
        5,
        "the tracking API refuses this event (value: value_error)",
    ),
    (
        "unknown-experiment-key",
        lambda w, e, lines: _replace(lines, 3, exp=f"ldh-missing-{w.tag}"),
        4,
        "no experiment has this key",
    ),
    (
        "unknown-variant",
        lambda w, e, lines: _replace(lines, 3, variant="purple"),
        4,
        "the experiment has no variant of this name",
    ),
]


@pytest.mark.parametrize(
    "change,line,fragment",
    [case[1:] for case in FORMAT_CASES],
    ids=[case[0] for case in FORMAT_CASES],
)
def test_a_plan_breaking_a_rule_is_refused_and_nothing_is_written(
    world, capsys, calls, change, line, fragment
):
    exp = world.experiment("rule")
    lines = change(world, exp, _base(world, exp).lines())
    rc = world.load("\n".join(lines) + "\n")
    _assert_refused(world, capsys, calls, rc, line, fragment, [exp])


def test_the_future_rule_alone_refuses_a_plan_moved_one_week_too_far(monkeypatch):
    """The day bound is checked on the plan's own times, so only the rule on
    the moved time can catch a move that overshoots by a week."""
    plan = PlanText().assign("ldh-future", "ldh-future-key", "control", at(13, 20))
    loader.read_plan(plan.text(), NOW)
    real_shift = loader._shift

    def one_week_too_far(day0, days, now):
        shift, gap = real_shift(day0, days, now)
        return shift + timedelta(weeks=1), gap - 7

    monkeypatch.setattr(loader, "_shift", one_week_too_far)
    with pytest.raises(loader.Refused) as refused:
        loader.read_plan(plan.text(), NOW)
    assert (refused.value.line, refused.value.rule) == (
        2,
        "`at` is in the future once moved",
    )


def test_an_experiment_that_is_not_active_is_refused(world, capsys, calls):
    exp = world.experiment("draft", status=ExperimentStatus.DRAFT)
    rc = world.load(_base(world, exp).text())
    _assert_refused(world, capsys, calls, rc, 2, "the experiment is not ACTIVE", [exp])


def test_an_experiment_that_balances_within_groups_is_refused(world, capsys, calls):
    exp = world.experiment("balanced", balance_within={"attribute": "device"})
    rc = world.load(_base(world, exp).text())
    _assert_refused(
        world, capsys, calls, rc, 2, "the experiment balances its split", [exp]
    )


def test_an_experiment_that_already_has_assignments_is_refused(
    world, db_session, capsys, calls
):
    exp = world.experiment("existing")
    control = db_session.query(Variant).filter(Variant.experiment_id == exp.id).first()
    db_session.add(
        Assignment(experiment_id=exp.id, variant_id=control.id, user_id="ldh-other")
    )
    db_session.commit()
    rc = world.load(_base(world, exp).text())
    _assert_refused(
        world,
        capsys,
        calls,
        rc,
        2,
        "the experiment already has assignments",
        [exp],
        assignments=1,
    )


def test_a_user_the_global_holdout_holds_out_is_refused(world, capsys, calls):
    exp = world.experiment("holdout")
    holdout = world.holdout(20)
    held = next(
        world.user(f"h{i}")
        for i in range(1000)
        if holdout_bucket(world.user(f"h{i}"), holdout.hash_salt) < 20
    )
    free = next(
        world.user(f"f{i}")
        for i in range(1000)
        if holdout_bucket(world.user(f"f{i}"), holdout.hash_salt) >= 20
    )
    plan = (
        PlanText()
        .assign(free, exp.key, "control", at(1))
        .assign(held, exp.key, "treatment", at(2))
    )
    rc = world.load(plan.text())
    _assert_refused(
        world,
        capsys,
        calls,
        rc,
        3,
        "the active global holdout holds this user out",
        [exp],
    )


def test_a_user_the_exclusion_group_gives_another_experiment_is_refused(
    world, db_session, capsys, calls
):
    group_id = world.group(MutualExclusionGroupStatus.ACTIVE)
    first = world.experiment("meg1", mutual_exclusion_group_id=group_id)
    second = world.experiment("meg2", mutual_exclusion_group_id=group_id)
    selection = MutualExclusionService(db_session)
    mine = next(
        world.user(f"m{i}")
        for i in range(1000)
        if selection.select_experiment_for_user(world.user(f"m{i}"), group_id)
        == first.id
    )
    other = next(
        world.user(f"o{i}")
        for i in range(1000)
        if selection.select_experiment_for_user(world.user(f"o{i}"), group_id)
        == second.id
    )
    plan = (
        PlanText()
        .assign(mine, first.key, "control", at(1))
        .assign(other, first.key, "control", at(2))
    )
    rc = world.load(plan.text())
    _assert_refused(
        world,
        capsys,
        calls,
        rc,
        3,
        "the exclusion group does not give this user this experiment",
        [first, second],
    )


def test_a_user_in_two_experiments_of_one_exclusion_group_is_refused(
    world, capsys, calls
):
    # An archived group no longer selects, so only the two-experiments rule
    # can refuse this plan.
    group_id = world.group(MutualExclusionGroupStatus.ARCHIVED)
    first = world.experiment("two1", mutual_exclusion_group_id=group_id)
    second = world.experiment("two2", mutual_exclusion_group_id=group_id)
    user = world.user(1)
    plan = (
        PlanText()
        .assign(user, first.key, "control", at(1))
        .assign(user, second.key, "control", at(2))
    )
    rc = world.load(plan.text())
    _assert_refused(
        world,
        capsys,
        calls,
        rc,
        3,
        "a user assigned to two experiments of one exclusion group",
        [first, second],
    )


def test_a_failure_while_writing_leaves_nothing_written(
    world, db_session, capsys, calls, monkeypatch
):
    first, second = world.experiment("tx1"), world.experiment("tx2")
    plan = (
        PlanText()
        .assign(world.user(1), first.key, "control", at(1))
        .assign(world.user(2), first.key, "treatment", at(2))
        .assign(world.user(3), second.key, "control", at(3))
        .event(world.user(3), second.key, "click", at(3, 9))
    )
    real_flush = db_session.flush

    def flush(*args, **kwargs):
        if any(
            isinstance(row, Assignment) and row.experiment_id == second.id
            for row in db_session.new
        ):
            raise RuntimeError("the database went away")
        return real_flush(*args, **kwargs)

    monkeypatch.setattr(db_session, "flush", flush)
    rc = world.load(plan.text())
    monkeypatch.setattr(db_session, "flush", real_flush)
    err = capsys.readouterr().err
    assert rc == 1, err
    assert "the load failed (RuntimeError) and was rolled back" in err
    assert world.assignments() == []
    assert world.events() == []
    assert world.start_date(first) == first.start
    assert world.start_date(second) == second.start
    assert calls == []


# ---------------------------------------------------------------------------
# The caches
# ---------------------------------------------------------------------------


def test_both_caches_are_cleared_once_per_experiment_after_the_commit(
    world, db_session, calls, monkeypatch
):
    first, second = world.experiment("cache1"), world.experiment("cache2")
    plan = (
        PlanText()
        .assign(world.user(1), first.key, "control", at(1))
        .assign(world.user(2), second.key, "control", at(2))
        .assign(world.user(3), first.key, "treatment", at(3))
    )
    real_commit = db_session.commit

    def commit():
        calls.append(("commit",))
        real_commit()

    monkeypatch.setattr(db_session, "commit", commit)
    assert world.load(plan.text()) == 0
    monkeypatch.setattr(db_session, "commit", real_commit)
    assert calls == [
        ("commit",),
        ("drop", sorted([str(first.id), str(second.id)])),
        ("clear", str(first.id)),
        ("clear", str(second.id)),
    ]


# ---------------------------------------------------------------------------
# A plan of about a thousand users
# ---------------------------------------------------------------------------


def test_a_plan_of_a_thousand_users_loads(world, capsys):
    exp = world.experiment("thousand")
    plan = PlanText()
    for i in range(1000):
        user = world.user(f"t{i:04d}")
        day = i % DAYS
        when = at(day, 6 + i % 12, i % 60, (i * 7) % 60)
        if i % 5 == 0:
            plan.event(user, None, "purchase", at(day - 3, 9, 0, 0), 30.0 + i % 50)
        plan.assign(user, exp.key, ("control", "treatment")[i % 2], when)
        plan.event(user, exp.key, "page_view", when)
        if i % 3 == 0:
            plan.event(user, exp.key, "purchase", at(day, 20, 0, 0), 50.0 + i % 40)
    for i in range(100):
        user = world.user(f"r{i:04d}")
        plan.event(user, None, "purchase", at(-4, 10, 0, 0), 25.0)
        plan.history_only(user)
    counts = plan.counts()

    started = time.perf_counter()
    assert world.load(plan.text()) == 0
    elapsed = time.perf_counter() - started

    assert len(world.assignments()) == counts["assign"] == 1000
    rows = counts["assign"] * 2 + counts["event"]
    assert len(world.events()) == rows - counts["assign"]
    out = capsys.readouterr().out
    with capsys.disabled():
        print(
            f"\n[load_demo_history] {rows} rows in {elapsed:.2f} s: {rows / elapsed:.0f} rows/s"
        )
    assert (
        "Moved 44 weeks: the plan's last day is 2026-11-22, 6 days before yesterday"
        in out
    )
    assert world.user("t0000") not in out


# ---------------------------------------------------------------------------
# The environment guard
# ---------------------------------------------------------------------------


class _ReachedTheDatabase(Exception):
    """Raised by the stand-in for SessionLocal: main() got past the guard."""


def _no_database(*_args, **_kwargs):
    raise _ReachedTheDatabase()


def _valid_plan(tmp_path: Path) -> str:
    path = tmp_path / "plan.jsonl"
    plan = PlanText().assign("ldh-guard-user", "ldh-guard-key", "control", at(1))
    path.write_text(plan.text(), encoding="utf-8")
    return str(path)


@pytest.mark.parametrize(
    "environment,app_env,shown",
    [
        ("staging", None, "staging"),
        ("production", None, "production"),
        (None, "prod", "prod"),
    ],
)
def test_the_loader_refuses_outside_development_before_any_session(
    monkeypatch, capsys, tmp_path, environment, app_env, shown
):
    monkeypatch.setattr(loader, "SessionLocal", _no_database)
    for name, value in (("ENVIRONMENT", environment), ("APP_ENV", app_env)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)

    with pytest.raises(SystemExit) as exc:
        loader.main(["--plan", _valid_plan(tmp_path)], now=NOW)

    assert exc.value.code == 78
    assert (
        f"[seed] the 'demo-history' seed is for development and is refused when "
        f"ENVIRONMENT={shown}." in capsys.readouterr().err
    )


@pytest.mark.parametrize("environment", ["development", "test"])
def test_the_loader_reaches_the_database_in_development_and_test(
    monkeypatch, tmp_path, environment
):
    monkeypatch.setattr(loader, "SessionLocal", _no_database)
    monkeypatch.setenv("ENVIRONMENT", environment)
    monkeypatch.delenv("APP_ENV", raising=False)

    with pytest.raises(_ReachedTheDatabase):
        loader.main(["--plan", _valid_plan(tmp_path)], now=NOW)


@pytest.mark.parametrize(
    "command",
    [[str(SCRIPT)], ["-m", "backend.scripts.load_demo_history"]],
    ids=["path", "module"],
)
def test_the_loader_run_as_a_program_refuses_production(command):
    """No arguments: the guard runs before argparse, which would exit 2."""
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("AWS_", "POSTGRES_"))
        and key not in ("ENVIRONMENT", "APP_ENV", "TESTING")
    }
    env.update(
        ENVIRONMENT="production",
        # What a production start needs, so that the loader's own guard is
        # what refuses. Not real values: this is not a deployment.
        SECRET_KEY="s" * 64,
        FIRST_SUPERUSER_PASSWORD="Str0ng-first-admin",
        PUBLIC_BASE_URL="https://controlvar.example.com",
        AUDIT_HMAC_KEY="h" * 64,
        POSTGRES_SERVER="127.0.0.1",
        POSTGRES_PORT="1",
        AWS_CONFIG_FILE=os.devnull,
        AWS_SHARED_CREDENTIALS_FILE=os.devnull,
    )
    result = subprocess.run(
        [sys.executable, *command],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 78, result.stderr[-2000:]
    assert "the 'demo-history' seed is for development" in result.stderr
