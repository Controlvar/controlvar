"""Deleting ended experiments' assignments and events by age, on a database.

Every test builds a database of its own, points the application's
``SessionLocal`` at it, and calls the run directly: nothing in the
application calls it yet. Counts are exact. What each test pins:

* which experiments are due, to the microsecond and whatever the session's
  time zone, and that a due experiment keeps nothing whatever its rows'
  dates;
* the order (assignments, then events), the cursor, a tie, an empty
  ``user_id``, a row another transaction holds, a crash, a second runner,
  ``keep_going`` and the budget;
* the holds: a measurable global holdout, and an experiment CUPED could read
  history from, checked again inside or before every chunk;
* the clock check, the record and its failure paths, the log lines, and that
  only ``events`` and ``assignments`` lose rows.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import subprocess
import sys
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

import pytest
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.orm import Session

from backend.app.core.database_config import get_schema_name
from backend.app.core.metrics import audit_write_failures_total
from backend.app.core.scheduler_tick import run_locked_tick
from backend.app.db import session as session_module
from backend.app.db.session import Base
from backend.app.models.audit_log import AuditLog
from backend.app.models.experiment import Experiment, ExperimentStatus, Variant
from backend.app.models.global_holdout import LEGACY_HOLDOUT_SALT, GlobalHoldout
from backend.app.models.holdout_population import HoldoutPopulation
from backend.app.models.user import User, UserRole
from backend.app.services import experiment_retention as retention
from backend.app.services.app_user_erasure import ERASED_TABLES, erase_app_user
from backend.app.services.audit_service import AuditActor, AuditService
from backend.app.services.event_matching import covariate_history, covariate_user_ids
from backend.app.services.holdout_results import holdout_results
from backend.tests.integration.database.test_nothing_deletes_by_age import (
    _row,
    _seed,
)

pytestmark = [pytest.mark.integration, pytest.mark.regression]

SCHEMA = get_schema_name()
REPO_ROOT = Path(__file__).resolve().parents[4]
DAYS = 365
LOGGER = retention.__name__


# --- the database -----------------------------------------------------------


@pytest.fixture
def db(test_db, monkeypatch) -> Iterator[Any]:
    """A database of its own, with ``SessionLocal`` bound to it."""
    name = f"retention_{uuid.uuid4().hex[:12]}"
    admin = create_engine(
        test_db.url.set(database="postgres"), isolation_level="AUTOCOMMIT"
    )
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    engine = create_engine(test_db.url.set(database=name))
    zone = {"name": "UTC"}

    @event.listens_for(engine, "connect")
    def _session(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute(f"SET search_path TO {SCHEMA}")
        cursor.execute(f"SET TIME ZONE '{zone['name']}'")
        cursor.close()

    engine.zone = zone
    original_bind = session_module.SessionLocal.kw.get("bind")
    try:
        with engine.begin() as conn:
            conn.execute(text(f"CREATE SCHEMA {SCHEMA}"))
        Base.metadata.create_all(bind=engine)
        session_module.SessionLocal.configure(bind=engine)
        monkeypatch.setattr(retention, "_hold_lines_logged", {})
        yield engine
    finally:
        session_module.SessionLocal.configure(bind=original_bind)
        engine.dispose()
        with admin.connect() as conn:
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :name"
                ),
                {"name": name},
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        admin.dispose()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _cutoff(now: datetime) -> datetime:
    """00:00 UTC on ``now``'s day, minus ``DAYS`` + 1 days, naive: worked out
    here, not by the module."""
    midnight = datetime.combine(now.astimezone(timezone.utc).date(), time())
    return midnight - timedelta(days=DAYS + 1)


def _due_at(now: datetime) -> datetime:
    """An ``updated_at`` one day before the cut-off: due."""
    return _cutoff(now) - timedelta(days=1)


class World:
    """Rows written for a test, and counts read back."""

    def __init__(self, engine) -> None:
        self.engine = engine
        with Session(engine) as s:
            owner = User(
                username=f"owner-{uuid.uuid4().hex[:8]}",
                email=f"{uuid.uuid4().hex[:8]}@example.com",
                hashed_password="x",
                role=UserRole.ADMIN,
            )
            s.add(owner)
            s.commit()
            self.owner = owner.id

    def experiment(
        self,
        status: ExperimentStatus = ExperimentStatus.COMPLETED,
        *,
        updated_at: datetime,
        key: Optional[str] = None,
        created_at: Optional[datetime] = None,
        start_date: Optional[datetime] = None,
        method: Optional[str] = None,
        lookback: int = 90,
    ) -> Tuple[uuid.UUID, uuid.UUID]:
        """``(experiment id, its control variant's id)``."""
        config = (
            None
            if method is None
            else {"method": method, "covariate_lookback_days": lookback}
        )
        with Session(self.engine) as s:
            experiment = Experiment(
                name=f"x {uuid.uuid4().hex[:8]}",
                key=key or f"x-{uuid.uuid4().hex[:12]}",
                owner_id=self.owner,
                status=status,
                created_at=_naive(created_at or updated_at),
                updated_at=_naive(updated_at),
                start_date=start_date,
                variance_reduction_config=config,
            )
            s.add(experiment)
            s.flush()
            variant = Variant(
                experiment_id=experiment.id,
                name="control",
                is_control=True,
                traffic_allocation=100,
            )
            s.add(variant)
            s.commit()
            return experiment.id, variant.id

    def assignments(
        self,
        experiment: Tuple[uuid.UUID, uuid.UUID],
        n: int,
        *,
        prefix: str = "u",
        start: int = 1,
        created_at: Optional[datetime] = None,
    ) -> None:
        at = _naive(created_at or _now())
        with self.engine.begin() as conn:
            conn.execute(
                text(
                    f"INSERT INTO {SCHEMA}.assignments "
                    "(id, experiment_id, variant_id, user_id, created_at, updated_at) "
                    "SELECT gen_random_uuid(), CAST(:e AS uuid), CAST(:v AS uuid), "
                    ":p || lpad(g::text, 6, '0'), :at, :at "
                    "FROM generate_series(:a, :b) g"
                ),
                {
                    "e": str(experiment[0]),
                    "v": str(experiment[1]),
                    "p": prefix,
                    "at": at,
                    "a": start,
                    "b": start + n - 1,
                },
            )

    def events(
        self,
        experiment: Optional[Tuple[uuid.UUID, uuid.UUID]],
        n: int,
        *,
        created_at: Any = None,
        received_at: Optional[datetime] = None,
        prefix: str = "u",
        start: int = 1,
        spaced: bool = False,
        event_type: str = "purchase",
    ) -> None:
        """``n`` events; ``created_at`` is a datetime (stored as the
        application writes it) or the exact text to store. ``spaced``: one
        second apart from ``created_at``, so every value differs."""
        moment = created_at if created_at is not None else _now() - timedelta(days=500)
        value = (
            moment.astimezone(timezone.utc).isoformat()
            if isinstance(moment, datetime)
            else moment
        )
        created = (
            "to_char(CAST(:c AS timestamptz) AT TIME ZONE 'UTC' "
            "+ g * interval '1 second', 'YYYY-MM-DD\"T\"HH24:MI:SS\"+00:00\"')"
            if spaced
            else ":c"
        )
        with self.engine.begin() as conn:
            conn.execute(
                text(
                    f"INSERT INTO {SCHEMA}.events "
                    "(id, event_type, event_name, user_id, experiment_id, "
                    "created_at, updated_at) "
                    "SELECT gen_random_uuid(), :t, :t, :p || lpad(g::text, 6, '0'), "
                    f"CAST(:e AS uuid), {created}, :r "
                    "FROM generate_series(:a, :b) g"
                ),
                {
                    "t": event_type,
                    "p": prefix,
                    "e": None if experiment is None else str(experiment[0]),
                    "c": value,
                    "r": _naive(received_at or _now()),
                    "a": start,
                    "b": start + n - 1,
                },
            )

    def count(self, table: str, experiment=None) -> int:
        where = "" if experiment is None else " WHERE experiment_id = CAST(:e AS uuid)"
        with self.engine.connect() as conn:
            return conn.execute(
                text(f"SELECT count(*) FROM {SCHEMA}.{table}{where}"),
                {"e": None if experiment is None else str(experiment[0])},
            ).scalar_one()

    def rows(self, experiment) -> Tuple[int, int]:
        return self.count("assignments", experiment), self.count("events", experiment)

    def entries(self) -> List[AuditLog]:
        with Session(self.engine) as s:
            return list(
                s.execute(select(AuditLog).order_by(AuditLog.timestamp)).scalars()
            )

    def set_status(self, experiment, status: ExperimentStatus) -> None:
        with self.engine.begin() as conn:
            conn.execute(
                text(
                    f"UPDATE {SCHEMA}.experiments SET status = :s "
                    "WHERE id = CAST(:e AS uuid)"
                ),
                {"s": status.name, "e": str(experiment[0])},
            )

    def holdout(
        self,
        *,
        active: bool,
        activated_at: Optional[datetime],
        deactivated_at: Optional[datetime] = None,
        legacy: bool = False,
        name: Optional[str] = None,
    ) -> uuid.UUID:
        with Session(self.engine) as s:
            holdout = GlobalHoldout(
                name=name or f"holdout {uuid.uuid4().hex[:8]}",
                holdout_percentage=10,
                is_active=active,
                activated_at=_naive(activated_at) if activated_at else None,
                deactivated_at=_naive(deactivated_at) if deactivated_at else None,
            )
            if legacy:
                holdout.hash_salt = LEGACY_HOLDOUT_SALT
            s.add(holdout)
            s.commit()
            return holdout.id


def _naive(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        return moment
    return moment.astimezone(timezone.utc).replace(tzinfo=None)


def _run(
    keep_going=None, *, days: int = DAYS, now: Optional[datetime] = None, **kw
) -> retention.RetentionRun:
    return retention.purge_ended_experiments(
        days,
        keep_going=keep_going or (lambda: True),
        now=now or _now(),
        **kw,
    )


def _allow(chunks: int, then=None):
    """A ``keep_going`` that answers True ``chunks`` times, then False;
    ``then(i)`` runs before the i-th answer (from 1)."""
    calls = {"n": 0}

    def keep_going() -> bool:
        calls["n"] += 1
        if then is not None:
            then(calls["n"])
        return calls["n"] <= chunks

    keep_going.calls = calls
    return keep_going


_SITE = re.compile(
    r"^\s*(DELETE FROM|SELECT 1\s+FROM|INSERT INTO|UPDATE)\s+(?:\w+\.)?(\w+)", re.I
)


@contextmanager
def _statements(engine) -> Iterator[List[Tuple[str, str, Dict[str, Any]]]]:
    """``(verb, table, parameters)`` of every statement sent through
    ``engine`` while open: ``delete``, ``check`` (``SELECT 1 FROM``),
    ``insert`` or ``update``; other statements are not listed."""
    seen: List[Tuple[str, str, Dict[str, Any]]] = []
    verbs = {"delete from": "delete", "insert into": "insert", "update": "update"}

    def capture(conn, cursor, statement, parameters, context, executemany):
        match = _SITE.match(statement)
        if match:
            verb = verbs.get(match.group(1).lower(), "check")
            seen.append((verb, match.group(2), dict(parameters or {})))

    event.listen(engine, "before_cursor_execute", capture)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", capture)


def _lines(caplog) -> List[Tuple[int, str]]:
    return [(r.levelno, r.getMessage()) for r in caplog.records if r.name == LOGGER]


# --- due ------------------------------------------------------------------------


def test_nothing_of_a_draft_active_or_paused_experiment_is_deleted(db):
    world = World(db)
    now = _now()
    old = now - timedelta(days=3650)
    live = [
        world.experiment(status, updated_at=old)
        for status in (
            ExperimentStatus.DRAFT,
            ExperimentStatus.ACTIVE,
            ExperimentStatus.PAUSED,
        )
    ]
    for experiment in live:
        world.assignments(experiment, 6)
        world.events(experiment, 6, created_at=old)
    run = _run(now=now)
    assert (run.outcome, run.complete) == (retention.NOTHING_DUE, True)
    assert [world.rows(e) for e in live] == [(6, 6)] * 3
    assert world.entries() == []


def test_an_experiment_made_active_after_it_was_picked_loses_nothing(db):
    """The status is checked again inside every chunk, not only when the run
    picks the experiment."""
    world = World(db)
    now = _now()
    ended = world.experiment(updated_at=_due_at(now))
    world.assignments(ended, 12)
    world.events(ended, 12)
    keep_going = _allow(
        10, then=lambda i: i == 1 and world.set_status(ended, ExperimentStatus.ACTIVE)
    )
    run = _run(keep_going, now=now)
    assert world.rows(ended) == (12, 12)
    assert run.outcome == retention.BLOCKED
    assert run.deleted == {"assignments": 0, "events": 0}


@pytest.mark.parametrize("zone", ["UTC", "America/Los_Angeles", "Pacific/Kiritimati"])
def test_the_cutoff_is_midnight_utc_days_plus_one_before_today(db, zone):
    """``updated_at`` one microsecond before the cut-off is due; equal to it
    or after it is not. In each session time zone an experiment written
    there ``DAYS - 1`` days ago is kept and one ``DAYS + 3`` days ago goes."""
    world = World(db)
    now = _now()
    cutoff = _cutoff(now)
    before, at, after = (
        world.experiment(updated_at=cutoff + timedelta(microseconds=delta))
        for delta in (-1, 0, 1)
    )
    recent, older = (world.experiment(updated_at=now) for _ in range(2))
    db.zone["name"] = zone
    db.dispose()
    with db.begin() as conn:
        for experiment, days in ((recent, DAYS - 1), (older, DAYS + 3)):
            conn.execute(
                text(
                    f"UPDATE {SCHEMA}.experiments SET updated_at = "
                    f"now() - interval '{days} days' WHERE id = CAST(:e AS uuid)"
                ),
                {"e": str(experiment[0])},
            )
    for experiment in (before, at, after, recent, older):
        world.assignments(experiment, 3)
        world.events(experiment, 3)
    run = _run(now=now)
    assert run.outcome == retention.COMPLETE
    assert {
        "before": world.rows(before),
        "at": world.rows(at),
        "after": world.rows(after),
        "recent": world.rows(recent),
        "older": world.rows(older),
    } == {
        "before": (0, 0),
        "at": (3, 3),
        "after": (3, 3),
        "recent": (3, 3),
        "older": (0, 0),
    }


def test_a_due_experiment_keeps_nothing_whatever_its_rows_dates(db):
    world = World(db)
    now = _now()
    due = world.experiment(updated_at=_due_at(now))
    kept = world.experiment(updated_at=now)
    dates = [
        "",
        "0",
        "0001-01-01T00:00:00+00:00",
        "9999-12-31T23:59:59+00:00",
        (now + timedelta(days=30)).isoformat(),
        (now - timedelta(days=1)).isoformat(),
    ]
    for experiment in (due, kept):
        for i, created in enumerate(dates):
            world.events(experiment, 1, created_at=created, start=i + 1)
            world.assignments(
                experiment,
                1,
                start=i + 1,
                created_at=now + timedelta(days=30 * (i - 2)),
            )
    run = _run(now=now)
    assert run.outcome == retention.COMPLETE
    assert world.rows(due) == (0, 0)
    assert world.rows(kept) == (6, 6)


# --- order, cursor, ties --------------------------------------------------------


def test_assignments_go_before_events(db):
    """Stopped after every second chunk, the experiment never has its events
    gone while assignments are left: results then show users and no
    conversions. (Each run starts with a chunk of assignments, empty once
    they are gone, so one chunk a run would never reach the events.)"""
    world = World(db)
    now = _now()
    due = world.experiment(updated_at=_due_at(now))
    world.assignments(due, 2500)
    world.events(due, 2500)
    seen = []
    for _ in range(12):
        run = _run(_allow(2), now=now)
        seen.append(world.rows(due))
        if run.outcome == retention.COMPLETE:
            break
    for assignments, events in seen:
        assert assignments == 0 or events == 2500, (
            f"events {events} != 2500 while {assignments} assignments are left"
        )
    assert seen[-1] == (0, 0) and run.outcome == retention.COMPLETE


def test_the_cursor_is_the_largest_value_the_last_chunk_returned(db):
    world = World(db)
    now = _now()
    due = world.experiment(updated_at=_due_at(now))
    start = datetime(2020, 1, 1, tzinfo=timezone.utc)
    world.events(due, 2500, created_at=start, spaced=True)
    with _statements(db) as seen:
        run = _run(now=now)
    assert run.outcome == retention.COMPLETE
    lasts = [
        p["last"] for verb, table, p in seen if (verb, table) == ("delete", "events")
    ]
    expected = [
        "",
        (start + timedelta(seconds=1000)).isoformat(),
        (start + timedelta(seconds=2000)).isoformat(),
    ]
    assert lasts == expected


def test_a_tie_of_3000_equal_dates_is_deleted_whole(db):
    """With ``>=``, every row of a tie goes: four delete statements (three of
    1,000 and one empty) and one check. A strict ``>`` would leave 2,000 for
    ever."""
    world = World(db)
    now = _now()
    due = world.experiment(updated_at=_due_at(now))
    world.events(due, 3000, created_at=datetime(2020, 1, 1, tzinfo=timezone.utc))
    with _statements(db) as seen:
        run = _run(now=now)
    events = [
        verb
        for verb, table, _ in seen
        if table == "events" and verb in ("delete", "check")
    ]
    first = events.index("delete")
    assert world.count("events", due) == 0, f"{world.count('events', due)} != 0 left"
    assert events[first:] == ["delete"] * 4 + ["check"]
    assert run.outcome == retention.COMPLETE
    assert run.deleted == {"assignments": 0, "events": 3000}


def test_an_assignment_with_an_empty_user_id_is_deleted(db):
    """The first chunk of each experiment starts at ``''`` inclusive."""
    world = World(db)
    now = _now()
    due = world.experiment(updated_at=_due_at(now))
    world.assignments(due, 5)
    with db.begin() as conn:
        conn.execute(
            text(
                f"INSERT INTO {SCHEMA}.assignments "
                "(id, experiment_id, variant_id, user_id, created_at, updated_at) "
                "VALUES (gen_random_uuid(), CAST(:e AS uuid), CAST(:v AS uuid), '', "
                "now(), now())"
            ),
            {"e": str(due[0]), "v": str(due[1])},
        )
    run = _run(now=now)
    assert world.count("assignments", due) == 0
    assert (run.outcome, run.complete) == (retention.COMPLETE, True)
    assert run.deleted["assignments"] == 6


# --- the holdout hold -----------------------------------------------------------


HOLDOUT_CASES = {
    # A holdout activated after the cut-off, one activated before it, and one
    # ended after it: each holds the run.
    "active since after the cut-off": {"active": True, "since": -30, "holds": True},
    "active since before the cut-off": {"active": True, "since": -900, "holds": True},
    "ended after the cut-off": {
        "active": False,
        "since": -900,
        "ended": -30,
        "holds": True,
    },
    # Ended before the cut-off, and two that cannot be measured: none holds.
    "ended before the cut-off": {
        "active": False,
        "since": -900,
        "ended": -400,
        "holds": False,
    },
    "never activated": {"active": True, "since": None, "holds": False},
    "legacy salt": {"active": True, "since": -30, "holds": False, "legacy": True},
}


@pytest.mark.parametrize("case", sorted(HOLDOUT_CASES))
def test_a_measurable_holdout_holds_the_run(db, caplog, case):
    """The holdout's results are read before and after: excluding a user
    needs that user's assignments, so deleting them would change it."""
    spec = HOLDOUT_CASES[case]
    world = World(db)
    now = _now()
    first_seen = now - timedelta(days=60)
    since, ended = spec["since"], spec.get("ended")
    holdout_id = world.holdout(
        active=spec["active"],
        activated_at=None if since is None else now + timedelta(days=since),
        deactivated_at=None if ended is None else now + timedelta(days=ended),
        legacy=spec.get("legacy", False),
        name="Q4 holdout",
    )
    due = world.experiment(updated_at=_due_at(now))
    world.assignments(due, 40, created_at=first_seen - timedelta(days=400))
    world.events(due, 40)
    with Session(db) as s:
        for i in range(1, 41):
            s.add(
                HoldoutPopulation(
                    holdout_id=holdout_id,
                    user_id=f"u{i:06d}",
                    in_holdout=i % 2 == 0,
                    first_seen_at=first_seen,
                )
            )
        s.commit()

    def results() -> Dict[str, Any]:
        with Session(db) as s:
            holdout = s.get(GlobalHoldout, holdout_id)
            answer = holdout_results(s, holdout, "purchase", now=_naive(now))
            return {
                k: answer[k] for k in ("excluded_users", "groups", "unavailable_reason")
            }

    before = results()
    caplog.set_level(logging.INFO, logger=LOGGER)
    run = _run(now=now)
    if spec["holds"]:
        assert before["excluded_users"] == 40
        assert (run.outcome, run.complete) == (retention.HELD, True)
        assert world.rows(due) == (40, 40)
        assert results() == before
        state = (
            "is active"
            if spec["active"]
            else f"ended on {(now + timedelta(days=ended)).date().isoformat()}"
        )
        assert _lines(caplog) == [
            (
                logging.INFO,
                f'Data retention deleted nothing: global holdout "Q4 holdout" {state}',
            )
        ]
        assert world.entries() == []
    else:
        assert run.outcome == retention.COMPLETE
        assert world.rows(due) == (0, 0)


def test_a_holdout_activated_during_a_run_stops_the_next_chunk(db):
    """Every chunk checks the holdouts again: an activation between two
    chunks leaves the rest of the experiment as it is."""
    world = World(db)
    now = _now()
    due = world.experiment(updated_at=_due_at(now))
    world.assignments(due, 2500)

    def activate(i: int) -> None:
        if i == 2:
            world.holdout(active=True, activated_at=now)

    run = _run(_allow(10, then=activate), now=now)
    assert world.count("assignments", due) == 1500
    assert run.outcome == retention.BLOCKED
    assert run.deleted == {"assignments": 1000, "events": 0}


@pytest.mark.parametrize("when", ["before the run", "during the run"])
@pytest.mark.parametrize("ended", ["at the cut-off", "1 microsecond before it"])
def test_a_holdout_that_ended_at_the_cutoff_holds_and_one_before_it_does_not(
    db, when, ended
):
    """``deactivated_at`` equal to the cut-off holds; one microsecond earlier
    does not. Before the run, the run's own check reads it; during the run
    (written between two chunks), the check inside each chunk does."""
    world = World(db)
    now = _now()
    cutoff = _cutoff(now)
    deactivated = cutoff - timedelta(microseconds=0 if ended.startswith("at") else 1)
    holds = ended.startswith("at")
    due = world.experiment(updated_at=_due_at(now))
    world.assignments(due, 2500)

    def end_one(i: int = 0) -> None:
        world.holdout(
            active=False,
            activated_at=cutoff - timedelta(days=30),
            deactivated_at=deactivated,
        )

    if when == "before the run":
        end_one()
        run = _run(now=now)
        expected = (retention.HELD, 2500, 0) if holds else (retention.COMPLETE, 0, 2500)
    else:
        run = _run(_allow(10, then=lambda i: i == 2 and end_one()), now=now)
        expected = (
            (retention.BLOCKED, 1500, 1000) if holds else (retention.COMPLETE, 0, 2500)
        )
    assert (
        run.outcome,
        world.count("assignments", due),
        run.deleted["assignments"],
    ) == expected


# --- the CUPED hold -------------------------------------------------------------


CUPED_CASES = [
    (method, status)
    for method in ("cuped", "cuped_plus")
    for status in ("ACTIVE", "PAUSED", "COMPLETED")
]


@pytest.mark.parametrize("method,status", CUPED_CASES)
def test_history_cuped_reads_is_kept(db, caplog, method, status):
    """A CUPED experiment, live or ended and not yet due, with a 90-day
    lookback: two thirds of its users' history is tagged with a due
    experiment, one row of it received after that experiment ended.
    Coverage is exactly 33.35% before and after the run."""
    world = World(db)
    now = _now()
    assigned = now - timedelta(days=5)
    live = world.experiment(
        ExperimentStatus[status],
        updated_at=now,
        key="checkout-v2",
        created_at=assigned,
        start_date=_naive(assigned),
        method=method,
    )
    world.assignments(live, 2000, prefix="c", created_at=assigned)
    due = world.experiment(updated_at=_due_at(now))
    world.events(
        due,
        666,
        prefix="c",
        created_at=assigned - timedelta(days=80),
        received_at=assigned - timedelta(days=80),
    )
    world.events(
        due,
        1,
        prefix="c",
        start=667,
        created_at=assigned - timedelta(days=10),
        received_at=assigned - timedelta(hours=1),
    )

    def coverage() -> float:
        with Session(db) as s:
            times = dict(
                s.execute(
                    text(
                        f"SELECT user_id, created_at FROM {SCHEMA}.assignments "
                        "WHERE experiment_id = CAST(:e AS uuid)"
                    ),
                    {"e": str(live[0])},
                ).all()
            )
            found, _ = covariate_user_ids(s, times, "purchase", 90)
            return round(100 * len(found) / len(times), 2)

    assert coverage() == 33.35
    caplog.set_level(logging.INFO, logger=LOGGER)
    run = _run(now=now)
    assert coverage() == 33.35, "the run deleted history CUPED reads"
    assert world.count("events", due) == 667
    assert (run.outcome, run.complete) == (retention.HELD, True)
    word = {"ACTIVE": "running", "PAUSED": "paused", "COMPLETED": "completed"}[status]
    assert _lines(caplog) == [
        (
            logging.INFO,
            f"Data retention kept 1 due experiment: {word} experiment checkout-v2 "
            "uses CUPED",
        )
    ]


def test_a_revenue_covariates_history_is_kept_with_its_values(db):
    """CUPED reads a revenue, count, duration or custom covariate's history
    as each user's number of events and their value total
    (``covariate_history``). A due experiment's purchases, each with a value,
    are history of a running CUPED experiment's users, dated at the edge of
    its 90-day lookback (the longest a configuration accepts): the run keeps
    them, and the totals CUPED reads are the same after it."""
    world = World(db)
    now = _now()
    assigned = now - timedelta(days=5)
    live = world.experiment(
        ExperimentStatus.ACTIVE,
        updated_at=now,
        key="revenue-history",
        created_at=assigned,
        start_date=_naive(assigned),
        method="cuped",
        lookback=90,
    )
    world.assignments(live, 300, prefix="c", created_at=assigned)
    due = world.experiment(updated_at=_due_at(now))
    world.events(
        due,
        100,
        prefix="c",
        created_at=assigned - timedelta(days=90),
        received_at=assigned - timedelta(days=90),
    )
    with db.begin() as conn:
        conn.execute(
            text(
                f"UPDATE {SCHEMA}.events SET value = 12.5 "
                "WHERE experiment_id = CAST(:e AS uuid)"
            ),
            {"e": str(due[0])},
        )

    def history() -> Tuple[int, int, float]:
        with Session(db) as s:
            times = dict(
                s.execute(
                    text(
                        f"SELECT user_id, created_at FROM {SCHEMA}.assignments "
                        "WHERE experiment_id = CAST(:e AS uuid)"
                    ),
                    {"e": str(live[0])},
                ).all()
            )
            found, _ = covariate_history(s, times, "purchase", 90)
            return (
                len(found),
                sum(h.events for h in found.values()),
                sum(h.value for h in found.values()),
            )

    assert history() == (100, 100, 1250.0)
    run = _run(now=now)
    assert history() == (100, 100, 1250.0), "the run deleted history CUPED reads"
    assert world.count("events", due) == 100
    assert (run.outcome, run.complete) == (retention.HELD, True)


def test_the_cuped_hold_reaches_back_from_the_earlier_of_created_and_start(db):
    """Assignments written three days before the CUPED experiment's row (a
    seeder does this), its start at the first of them: a due experiment's
    event 89 days before that first assignment is read by CUPED, so it is
    kept. A hold counted from ``created_at`` alone would delete it."""
    world = World(db)
    now = _now()
    created = now - timedelta(days=10)
    first = created - timedelta(days=3)
    live = world.experiment(
        ExperimentStatus.ACTIVE,
        updated_at=now,
        created_at=created,
        start_date=_naive(first),
        method="cuped",
    )
    world.assignments(live, 1, created_at=first)
    due = world.experiment(updated_at=_due_at(now))
    history = first - timedelta(days=89)
    world.events(due, 1, created_at=history, received_at=history)

    def covered() -> List[str]:
        with Session(db) as s:
            found, _ = covariate_user_ids(s, {"u000001": _naive(first)}, "purchase", 90)
            return sorted(found)

    assert covered() == ["u000001"]
    run = _run(now=now)
    assert covered() == ["u000001"]
    assert world.count("events", due) == 1
    assert run.outcome == retention.HELD


def test_a_cuped_experiment_started_during_a_run_keeps_the_rest(db, caplog):
    """The CUPED hold is read again before every chunk: an experiment that
    starts using CUPED between two chunks keeps the history that is left."""
    world = World(db)
    now = _now()
    due = world.experiment(updated_at=_due_at(now))
    world.events(due, 2500, created_at=now - timedelta(days=20))

    # Asked before the (empty) assignments chunk, then before each events
    # chunk: the third answer comes between the first and second events
    # chunks.
    def start_one(i: int) -> None:
        if i == 3:
            world.experiment(
                ExperimentStatus.ACTIVE,
                updated_at=now,
                key="started-now",
                created_at=now,
                start_date=_naive(now),
                method="cuped",
            )

    caplog.set_level(logging.INFO, logger=LOGGER)
    run = _run(_allow(10, then=start_one), now=now)
    assert world.count("events", due) == 1500, "history CUPED now reads was deleted"
    assert (run.outcome, run.complete) == (retention.HELD, True)
    assert run.deleted == {"assignments": 0, "events": 1000}
    assert (
        logging.INFO,
        "Data retention kept 1 due experiment: running experiment started-now uses CUPED",
    ) in _lines(caplog)


# --- runners, locks, crashes, stop, budget --------------------------------------


def test_a_second_runner_skips_while_the_first_holds_the_lock(db):
    world = World(db)
    now = _now()
    due = world.experiment(updated_at=_due_at(now))
    world.assignments(due, 1500)
    runs: List[Any] = []

    async def main():
        inside, gate = asyncio.Event(), asyncio.Event()

        async def first():
            inside.set()
            await gate.wait()
            runs.append(await asyncio.to_thread(_run, now=now))

        async def second():
            runs.append(await asyncio.to_thread(_run, now=now))

        held = asyncio.create_task(
            run_locked_tick("metrics", first, engine=db, record=False)
        )
        await inside.wait()
        skipped = await run_locked_tick("metrics", second, engine=db, record=False)
        gate.set()
        return await held, skipped

    ran, skipped = asyncio.run(main())
    assert (ran.acquired, skipped.acquired) == (True, False)
    assert [r.outcome for r in runs] == [retention.COMPLETE]
    assert world.count("assignments", due) == 0


def test_two_runners_and_an_erase_at_once_count_every_row_once(db):
    """Without the lock, two runs and an erase of one user on the same rows:
    each skips the rows another holds, nothing fails, and the counts they
    report add up to the rows that are gone."""
    world = World(db)
    now = _now()
    due = world.experiment(updated_at=_due_at(now))
    world.assignments(due, 3000)
    world.events(due, 3000)
    start = threading.Barrier(3)
    results: Dict[str, Any] = {}
    errors: List[BaseException] = []

    def purge(name: str) -> None:
        try:
            start.wait(timeout=30)
            results[name] = _run(now=now)
        except BaseException as exc:
            errors.append(exc)

    def erase() -> None:
        try:
            start.wait(timeout=30)
            s = session_module.SessionLocal()
            try:
                answer = erase_app_user(
                    s, "u001500", AuditActor(id=None, email="admin@example.com")
                )
                results["erase"] = answer.deleted
            finally:
                s.close()
        except BaseException as exc:
            errors.append(exc)

    threads = [
        threading.Thread(target=purge, args=("a",)),
        threading.Thread(target=purge, args=("b",)),
        threading.Thread(target=erase),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120)
    assert errors == []
    gone_a = 3000 - world.count("assignments", due)
    gone_e = 3000 - world.count("events", due)
    erased = results["erase"]
    assert (
        results["a"].deleted["assignments"]
        + results["b"].deleted["assignments"]
        + erased["assignments"]
    ) == gone_a
    assert (
        results["a"].deleted["events"]
        + results["b"].deleted["events"]
        + erased["events"]
    ) == gone_e
    for name in ("a", "b"):
        assert results[name].outcome in (
            retention.NOTHING_DUE,
            retention.COMPLETE,
            retention.BLOCKED,
        )


@pytest.mark.parametrize("after", [1, 2, 3])
def test_a_failure_inside_a_chunk_loses_only_that_chunk(db, monkeypatch, after):
    """A chunk that fails is rolled back; the chunks before it stay deleted,
    the finish entry says incomplete, and the next run deletes the rest."""
    world = World(db)
    now = _now()
    due = world.experiment(updated_at=_due_at(now))
    world.assignments(due, 3000)
    real = retention.delete_chunk
    calls = {"n": 0}

    def failing(*args, **kwargs):
        found = real(*args, **kwargs)
        calls["n"] += 1
        if calls["n"] == after:
            raise RuntimeError("planted")
        return found

    monkeypatch.setattr(retention, "delete_chunk", failing)
    run = _run(now=now)
    assert (run.outcome, run.complete) == (retention.FAILED, False)
    assert world.count("assignments", due) == 3000 - 1000 * (after - 1)
    assert run.deleted["assignments"] == 1000 * (after - 1)
    monkeypatch.setattr(retention, "delete_chunk", real)
    again = _run(now=now)
    assert again.outcome == retention.COMPLETE
    assert run.deleted["assignments"] + again.deleted["assignments"] == 3000
    finished = [e for e in world.entries() if e.action_type == "retention_deleted"]
    assert [e.new_value for e in finished][0].count('"complete": false') == 1


_CRASH = """
import os, sys
from sqlalchemy import create_engine, event
from backend.app.db import session
from backend.app.services import experiment_retention

engine = create_engine(sys.argv[1])
schema = sys.argv[2]

@event.listens_for(engine, "connect")
def _search_path(dbapi_connection, record):
    cursor = dbapi_connection.cursor()
    cursor.execute("SET search_path TO " + schema)
    cursor.close()

session.SessionLocal.configure(bind=engine)
deletes = []

@event.listens_for(engine, "after_cursor_execute")
def _crash(conn, cursor, statement, parameters, context, executemany):
    if statement.lstrip().upper().startswith("DELETE"):
        deletes.append(1)
        if len(deletes) == 2:
            os._exit(3)

experiment_retention.purge_ended_experiments(int(sys.argv[3]), keep_going=lambda: True)
"""


def test_a_process_killed_inside_a_chunk_loses_only_that_chunk(db):
    """The process ends between a chunk's delete and its commit: exactly the
    first chunk is gone, the start entry has no finish entry, and the next
    run finishes the rest."""
    world = World(db)
    now = _now()
    due = world.experiment(updated_at=_due_at(now))
    world.assignments(due, 2500)
    done = subprocess.run(
        [
            sys.executable,
            "-c",
            _CRASH,
            db.url.render_as_string(hide_password=False),
            SCHEMA,
            str(DAYS),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert done.returncode == 3, done.stderr[-2000:]
    assert world.count("assignments", due) == 1500
    assert [e.action_type for e in world.entries()] == ["retention_delete_started"]
    run = _run(now=now)
    assert run.outcome == retention.COMPLETE
    assert run.deleted["assignments"] == 1500
    assert world.count("assignments", due) == 0


def test_a_row_another_transaction_holds_ends_the_run_blocked(db):
    """The held row is skipped, never waited for; the check finds it and the
    run ends blocked after exactly two deletes and one check."""
    world = World(db)
    now = _now()
    due = world.experiment(updated_at=_due_at(now))
    world.assignments(due, 1500)
    holder = db.connect()
    transaction = holder.begin()
    try:
        holder.execute(
            text(
                f"SELECT 1 FROM {SCHEMA}.assignments WHERE user_id = 'u000500' FOR UPDATE"
            )
        )
        with _statements(db) as seen:
            run = _run(now=now)
    finally:
        transaction.rollback()
        holder.close()
    chunk = [
        verb
        for verb, table, _ in seen
        if table == "assignments" and verb in ("delete", "check")
    ]
    first = chunk.index("delete")
    assert chunk[first:] == ["delete", "delete", "check"]
    assert (run.outcome, run.complete) == (retention.BLOCKED, False)
    assert world.count("assignments", due) == 1
    assert run.deleted == {"assignments": 1499, "events": 0}


def test_keep_going_false_ends_the_run_after_the_current_chunk(db, caplog):
    world = World(db)
    now = _now()
    due = world.experiment(updated_at=_due_at(now))
    world.assignments(due, 2500)
    caplog.set_level(logging.INFO, logger=LOGGER)
    with _statements(db) as seen:
        run = _run(_allow(1), now=now)
    assert [v for v, t, _ in seen if (v, t) == ("delete", "assignments")] == ["delete"]
    assert (run.outcome, run.complete) == (retention.STOPPED, False)
    assert world.count("assignments", due) == 1500
    assert (
        logging.WARNING,
        "Data retention stopped early (the API is shutting down); the next run continues",
    ) in _lines(caplog)


def test_a_run_past_its_budget_stops_before_the_next_chunk(db, monkeypatch):
    world = World(db)
    now = _now()
    due = world.experiment(updated_at=_due_at(now))
    world.assignments(due, 2500)
    ticks = iter([0.0, 0.0, 5.0, 11.0, 12.0, 13.0])
    monkeypatch.setattr(retention, "_clock", lambda: next(ticks))
    run = _run(now=now)
    assert (run.outcome, run.complete) == (retention.OUT_OF_BUDGET, False)
    assert world.count("assignments", due) == 500


def test_a_lock_timeout_stops_the_run_with_one_warning(db, caplog):
    """A chunk that cannot lock its table within the lock timeout is rolled
    back and the run stops; the next one continues."""
    world = World(db)
    now = _now()
    due = world.experiment(updated_at=_due_at(now))
    world.assignments(due, 1500)
    holder = db.connect()
    transaction = holder.begin()

    def lock(i: int) -> None:
        if i == 2:
            holder.execute(
                text(f"LOCK TABLE {SCHEMA}.assignments IN ACCESS EXCLUSIVE MODE")
            )

    caplog.set_level(logging.INFO, logger=LOGGER)
    try:
        run = _run(_allow(10, then=lock), now=now)
    finally:
        transaction.rollback()
        holder.close()
    assert (run.outcome, run.complete) == (retention.STOPPED, False)
    assert world.count("assignments", due) == 500
    assert (
        logging.WARNING,
        "Data retention stopped early (LockNotAvailable); the next run continues",
    ) in _lines(caplog)


# --- the record -----------------------------------------------------------------


def test_nothing_due_writes_no_entry(db):
    world = World(db)
    now = _now()
    world.experiment(updated_at=now)
    run = _run(now=now)
    assert (run.outcome, run.complete) == (retention.NOTHING_DUE, True)
    assert world.entries() == []


def test_a_due_experiment_with_no_row_left_writes_no_entry(db):
    world = World(db)
    now = _now()
    world.experiment(updated_at=_due_at(now))
    assert _run(now=now).outcome == retention.NOTHING_DUE
    assert world.entries() == []


def test_a_run_that_deletes_writes_one_pair_with_its_counts(db, caplog):
    world = World(db)
    now = _now()
    first, second = (world.experiment(updated_at=_due_at(now)) for _ in range(2))
    world.assignments(first, 1200)
    world.events(first, 700)
    world.events(second, 30)
    caplog.set_level(logging.INFO, logger=LOGGER)
    run = _run(now=now)
    entries = world.entries()
    assert [e.action_type for e in entries] == [
        "retention_delete_started",
        "retention_deleted",
    ]
    assert {e.entity_id for e in entries} == {run.run_id}
    assert {
        (e.user_id, e.user_email, e.entity_type, e.entity_name) for e in entries
    } == {(None, "system:data-retention", "data_retention", "events and assignments")}
    assert json.loads(entries[0].new_value) == {
        "days": DAYS,
        "cutoff": _cutoff(now).replace(tzinfo=timezone.utc).isoformat(),
        "experiments": 2,
    }
    assert json.loads(entries[1].new_value) == {
        "deleted": {"assignments": 1200, "events": 730},
        "experiments": 2,
        "complete": True,
    }
    assert _lines(caplog) == [
        (
            logging.INFO,
            "Data retention deleted 1200 assignments and 730 events of 2 ended "
            "experiments; complete: true",
        )
    ]


def test_a_start_entry_that_cannot_be_written_deletes_nothing(db, monkeypatch, caplog):
    world = World(db)
    now = _now()
    due = world.experiment(updated_at=_due_at(now))
    world.assignments(due, 10)
    real = AuditService.record

    def refuse(session, **entry):
        if entry["action"].value == "retention_delete_started":
            raise RuntimeError("planted")
        return real(session, **entry)

    monkeypatch.setattr(AuditService, "record", staticmethod(refuse))
    caplog.set_level(logging.INFO, logger=LOGGER)
    run = _run(now=now)
    assert (run.outcome, run.complete) == (retention.FAILED, False)
    assert world.count("assignments", due) == 10
    assert world.entries() == []
    assert _lines(caplog) == [
        (
            logging.ERROR,
            "Data retention did not run: its audit entry could not be written "
            "(RuntimeError); nothing was deleted",
        )
    ]


def test_a_finish_entry_that_cannot_be_written_is_one_error_and_one_count(
    db, monkeypatch, caplog
):
    world = World(db)
    now = _now()
    due = world.experiment(updated_at=_due_at(now))
    world.assignments(due, 10)
    world.events(due, 4)
    real = AuditService.record

    def refuse(session, **entry):
        if entry["action"].value == "retention_deleted":
            raise RuntimeError("planted")
        return real(session, **entry)

    monkeypatch.setattr(AuditService, "record", staticmethod(refuse))
    failures = audit_write_failures_total._value.get()
    caplog.set_level(logging.INFO, logger=LOGGER)
    run = _run(now=now)
    assert audit_write_failures_total._value.get() == failures + 1
    assert world.rows(due) == (0, 0)
    assert run.outcome == retention.COMPLETE
    assert [e.action_type for e in world.entries()] == ["retention_delete_started"]
    assert _lines(caplog) == [
        (
            logging.ERROR,
            "Data retention deleted 10 assignments and 4 events but could not "
            "write its audit entry (RuntimeError)",
        )
    ]


def test_a_late_event_each_run_makes_one_pair_each_run(db):
    """An event sent with an ended experiment's key is due when it arrives,
    so each run that finds one deletes it and records one pair."""
    world = World(db)
    now = _now()
    due = world.experiment(updated_at=_due_at(now))
    for i in range(3):
        world.events(due, 1, start=i + 1)
        assert _run(now=now).outcome == retention.COMPLETE
    assert world.count("events", due) == 0
    assert [e.action_type for e in world.entries()] == [
        "retention_delete_started",
        "retention_deleted",
    ] * 3


# --- clocks, names in logs, tables ----------------------------------------------


@pytest.mark.parametrize("days", [400, -400])
def test_a_process_clock_far_from_the_databases_deletes_nothing(db, caplog, days):
    world = World(db)
    now = _now()
    due = world.experiment(updated_at=_due_at(now) - timedelta(days=500))
    world.assignments(due, 5)
    world.events(due, 5)
    caplog.set_level(logging.INFO, logger=LOGGER)
    run = _run(now=now + timedelta(days=days))
    assert (run.outcome, run.complete) == (retention.FAILED, False)
    assert world.rows(due) == (5, 5)
    assert world.entries() == []
    assert _lines(caplog) == [
        (
            logging.ERROR,
            "Data retention did not run: the API's clock and the database's "
            "differ by more than 5 minutes",
        )
    ]


def test_no_user_id_or_due_experiments_key_is_in_a_log_line_or_an_entry(db, caplog):
    world = World(db)
    now = _now()
    needle = f"needle-{uuid.uuid4().hex}"
    due = world.experiment(updated_at=_due_at(now), key=f"key-{needle}")
    world.assignments(due, 3, prefix=needle)
    world.events(due, 3, prefix=needle)
    caplog.set_level(logging.DEBUG, logger="backend")
    run = _run(now=now)
    assert run.outcome == retention.COMPLETE
    logged = "\n".join(
        r.getMessage() for r in caplog.records if r.name.startswith("backend")
    )
    assert logged and needle not in logged
    for entry in world.entries():
        assert needle not in " ".join(
            str(v)
            for v in (entry.entity_name, entry.old_value, entry.new_value, entry.reason)
        )


def test_only_the_due_experiments_events_and_assignments_go(db):
    """One old row in every table of the metadata (every table that holds an
    app user's id among them), the experiment due and no holdout in force:
    the run deletes exactly its event and its assignment, and its statements
    delete from ``events`` and ``assignments`` only and write only
    ``audit_logs``."""
    seeded = _seed(db)
    tables = {t.name for t in Base.metadata.sorted_tables}
    assert set(seeded) == tables
    assert {t.name for t in ERASED_TABLES} <= tables
    now = _now()
    with db.begin() as conn:
        conn.execute(
            text(
                f"UPDATE {SCHEMA}.experiments SET status = 'COMPLETED', "
                "updated_at = :at"
            ),
            {"at": _naive(_due_at(now))},
        )
        conn.execute(
            text(
                f"UPDATE {SCHEMA}.global_holdouts SET is_active = false, "
                "deactivated_at = activated_at"
            )
        )
    with _statements(db) as seen:
        run = _run(now=now)
    assert run.outcome == retention.COMPLETE
    with db.connect() as conn:
        lost = {name: 1 for name in sorted(tables) if _row(conn, name, seeded) is None}
    assert lost == {"assignments": 1, "events": 1}
    written = {(verb, table) for verb, table, _ in seen if verb != "check"}
    assert written == {
        ("delete", "assignments"),
        ("delete", "events"),
        ("insert", "audit_logs"),
    }
