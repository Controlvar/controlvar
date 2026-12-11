"""Nothing deletes events or assignments by age, read from the database.

The delete inventory in ``backend/tests/unit/api/test_documented_limits.py``
reads source text. It cannot see a statement read from a file, a name built
at run time, or a cascade: deleting an experiment or a variant row deletes
its assignments (``ON DELETE CASCADE``), and through the ORM its events too
(``delete-orphan``), with no delete statement naming either table. Reading
the rows back is the only check that sees those.

So this builds a database of its own with one row ten years old in every
table of the metadata (every date and time column ten years back, but for
the few that ``OVERRIDES`` leaves empty), runs one tick of every scheduler
through its own loop, the run lock and the run record, then the SDK
evaluation counters' prune, and reads every seeded row back:

* the rows that are gone are exactly the analysis history (analysis
  snapshots and bandit-state history) and the SDK evaluation counters, one
  each; the two purges ran, so the check is not vacuous;
* the event and the assignment are left exactly as they were: still there,
  and still naming their experiment and variant;
* every scheduler recorded its run.

A tick can only be seen doing what it does with these rows: a path taken
only for some other state of the data is not exercised here.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import (
    ARRAY,
    JSON,
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Enum,
    Float,
    Integer,
    LargeBinary,
    Numeric,
    String,
    and_,
    create_engine,
    event,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID

from backend.app.core.bandit_scheduler import BanditSchedulerRunner
from backend.app.core.config import settings
from backend.app.core.database_config import get_schema_name
from backend.app.core.metrics_scheduler import MetricsScheduler
from backend.app.core.rollout_scheduler import RolloutScheduler
from backend.app.core.safety_scheduler import SafetyScheduler
from backend.app.core.scheduler import ExperimentScheduler
from backend.app.db import session as session_module
from backend.app.db.session import Base
from backend.app.models.column_types import UTCDateTime
from backend.app.models.event import UTCTimestampString
from backend.app.models.experiment import ExperimentStatus
from backend.app.models.feature_flag import FeatureFlagStatus
from backend.app.models.rollout_schedule import RolloutScheduleStatus
from backend.app.models.scheduler_run import SchedulerRun
from backend.app.services.sdk_evaluation_service import _prune, minute_of

pytestmark = [pytest.mark.integration]

#: Ten years before the test runs: older than any window the product keeps.
OLD = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(days=3650)
LATER = OLD + timedelta(days=1)

#: The only seeded rows that may go: one each, deleted by
#: ``purge_expired_history`` (from the metrics tick) and by the evaluation
#: counters' prune.
EXPECTED_LOST = {
    "analysis_snapshots": 1,
    "bandit_state_history": 1,
    "sdk_evaluation_flag_counts": 1,
    "sdk_evaluation_key_counts": 1,
}

#: Values the generic row would get wrong: a check constraint it would fail,
#: or a state in which a scheduler has nothing to do. The experiment is live
#: and past its end, so the bandit tick updates it and the experiment tick
#: completes it; the flag is on, so the safety tick checks it; the rollout
#: schedule is live with no end, so the rollout tick starts its old stage. A
#: table that is not in this profile is never read.
OVERRIDES: Dict[tuple, Any] = {
    ("api_keys", "environment"): "production",
    ("segments", "kind"): "rules",
    ("feature_flags", "value_type"): "boolean",
    ("feature_flags", "status"): FeatureFlagStatus.ACTIVE,
    ("alert_hooks", "environment"): "staging",
    ("alert_hooks", "token_hash"): "0" * 64,
    ("flag_environment_policies", "environment"): "staging",
    ("flag_environment_policies", "approver_role"): "ADMIN",
    ("flag_environment_policies", "requires_approval"): False,
    ("flag_approval_requests", "environment"): "staging",
    ("flag_approval_requests", "status"): "rejected",
    ("flag_environment_settings", "environment"): "staging",
    ("library_metrics", "metric_type"): "conversion",
    ("flag_prerequisites", "requirement"): "on",
    # One parent only: the metric.
    ("guardrails", "rollout_schedule_id"): None,
    ("experiments", "status"): ExperimentStatus.ACTIVE,
    ("experiments", "optimization_type"): "thompson_sampling",
    ("experiments", "correction_method"): "none",
    ("experiments", "confidence_level"): 0.95,
    ("experiments", "end_date"): LATER,
    ("experiments", "resume_at"): None,
    ("rollout_schedules", "status"): RolloutScheduleStatus.ACTIVE,
    ("rollout_schedules", "end_date"): None,
    ("analysis_snapshots", "kind"): "frequentist",
    ("visual_tokens", "kind"): "preview",
    ("warehouse_connections", "warehouse_type"): "snowflake",
    ("warehouse_connections", "query_timeout_seconds"): 30,
    ("warehouse_sources", "kind"): "assignment",
    ("warehouse_sources", "filters"): [],
    ("warehouse_analysis_runs", "kind"): "preview",
    ("warehouse_analysis_runs", "status"): "queued",
    ("warehouse_analysis_runs", "window_end"): LATER,
}

#: Leave the column to its server-side default (an integer sequence).
_SKIP = object()


def _value(table, column, seeded: Dict[str, Dict[str, Any]]) -> Any:
    """The value of ``column`` in the one old row of ``table``."""
    key = (table.name, column.name)
    if key in OVERRIDES:
        return OVERRIDES[key]
    if column.foreign_keys:
        target = next(iter(column.foreign_keys)).column
        if target.table.name in seeded:
            return seeded[target.table.name][target.name]
        assert column.nullable, f"{key}: no row of {target.table.name} to point at"
        return None
    kind = column.type
    if (
        column.primary_key
        and isinstance(kind, (Integer, BigInteger))
        and column.autoincrement in (True, "auto")
    ):
        return _SKIP
    # Every date and time is ten years old, nullable or not.
    if isinstance(kind, UTCTimestampString):
        return OLD
    if isinstance(kind, (UTCDateTime, DateTime)):
        return OLD if getattr(kind, "timezone", False) else OLD.replace(tzinfo=None)
    if isinstance(kind, Date):
        return OLD.date()
    if column.nullable:
        return None
    if isinstance(kind, Enum):
        return list(kind.enum_class)[0] if kind.enum_class else kind.enums[0]
    if isinstance(kind, PG_UUID):
        return uuid.uuid4()
    if isinstance(kind, Boolean):
        return True
    if isinstance(kind, (Integer, BigInteger)):
        return 1
    if isinstance(kind, (Float, Numeric)):
        return 0.5
    if isinstance(kind, JSON):  # JSONB too
        return {}
    if isinstance(kind, ARRAY):
        return []
    if isinstance(kind, LargeBinary):
        return b"\x00"
    if isinstance(kind, String):  # Text too
        length = getattr(kind, "length", None) or 64
        return column.name[:length]
    raise AssertionError(f"{key}: no old value for {kind!r}; add one here")


def _second_flag(conn, seeded: Dict[str, Dict[str, Any]]) -> uuid.UUID:
    """Insert a copy of the seeded flag, off, under a key of its own."""
    flags = Base.metadata.tables[f"{get_schema_name()}.feature_flags"]
    second = {
        **seeded["feature_flags"],
        "id": uuid.uuid4(),
        "key": "second_flag",
        "status": FeatureFlagStatus.INACTIVE,
    }
    conn.execute(flags.insert().values(second))
    return second["id"]


def _seed(engine) -> Dict[str, Dict[str, Any]]:
    """One old row in every table, parents first; each row as stored."""
    seeded: Dict[str, Dict[str, Any]] = {}
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            values = {}
            for column in table.columns:
                value = _value(table, column, seeded)
                if value is not _SKIP:
                    values[column.name] = value
            if table.name == "flag_prerequisites":
                # A flag cannot require itself: the row needs a second flag,
                # which is not one of the seeded rows and never read back.
                values["prerequisite_flag_id"] = _second_flag(conn, seeded)
            row = conn.execute(
                table.insert().values(values).returning(*table.columns)
            ).one()
            seeded[table.name] = dict(row._mapping)
    return seeded


def _row(conn, name: str, seeded) -> Dict[str, Any] | None:
    """The seeded row of table ``name`` as it is now, or None if it is gone."""
    table = Base.metadata.tables[f"{get_schema_name()}.{name}"]
    match = and_(*(c == seeded[name][c.name] for c in table.primary_key.columns))
    row = conn.execute(select(table).where(match)).one_or_none()
    return None if row is None else dict(row._mapping)


@pytest.fixture
def old_database(test_db, monkeypatch):
    """A database of its own, with the application's ``SessionLocal`` and
    engine pointed at it for the test: the ticks and the purges all reach it
    through those two names."""
    name = f"by_age_{uuid.uuid4().hex[:12]}"
    admin = create_engine(
        test_db.url.set(database="postgres"), isolation_level="AUTOCOMMIT"
    )
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    engine = create_engine(test_db.url.set(database=name))
    schema = get_schema_name()

    @event.listens_for(engine, "connect")
    def _search_path(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute(f"SET search_path TO {schema}")
        cursor.close()

    original_bind = session_module.SessionLocal.kw.get("bind")
    try:
        with engine.begin() as conn:
            conn.execute(text(f"CREATE SCHEMA {schema}"))
        Base.metadata.create_all(bind=engine)
        session_module.SessionLocal.configure(bind=engine)
        monkeypatch.setattr(session_module, "engine", engine)
        monkeypatch.setattr(settings, "CACHE_ENABLED", False)
        monkeypatch.setattr(settings, "ANALYSIS_HISTORY_RETENTION_DAYS", 90)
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


def _one_tick(scheduler) -> None:
    """Drive the scheduler's own loop for one tick: the loop stops at its
    first sleep, after the tick, the run lock and the run record."""

    async def stop(_seconds):
        scheduler.is_running = False

    async def main():
        scheduler.is_running = True
        with patch.object(asyncio, "sleep", stop):
            await scheduler._run_scheduler()

    asyncio.run(main())


def _schedulers():
    """One of each scheduler, in the order they run here: the bandit tick
    while the experiment is still live, the experiment tick last."""
    experiment = ExperimentScheduler()
    rollout = RolloutScheduler(interval_minutes=1)
    safety = SafetyScheduler(interval_minutes=1)
    for scheduler in (experiment, rollout, safety):
        scheduler._notification_service = MagicMock()
    return {
        "bandit": BanditSchedulerRunner(interval_minutes=1, run_in_tests=True),
        "safety": safety,
        "rollout": rollout,
        "metrics": MetricsScheduler(interval_minutes=1),
        "experiment": experiment,
    }


def test_only_analysis_history_and_evaluation_counters_go_when_every_tick_runs(
    old_database,
):
    seeded = _seed(old_database)
    tables = {t.name for t in Base.metadata.sorted_tables}
    assert set(seeded) == tables and len(tables) > 30, "a table has no old row"
    with old_database.connect() as conn:
        before = {name: _row(conn, name, seeded) for name in ("events", "assignments")}
    assert before["events"]["experiment_id"] == seeded["experiments"]["id"]
    assert before["assignments"]["variant_id"] == seeded["variants"]["id"]

    since = datetime.now(timezone.utc)
    schedulers = _schedulers()
    for scheduler in schedulers.values():
        _one_tick(scheduler)
    session = session_module.SessionLocal()
    try:
        _prune(session, minute_of(datetime.now(timezone.utc)))
        session.commit()
        runs = dict(
            session.execute(
                select(SchedulerRun.scheduler_name, SchedulerRun.status).where(
                    SchedulerRun.started_at >= since
                )
            ).all()
        )
    finally:
        session.close()

    with old_database.connect() as conn:
        after = {name: _row(conn, name, seeded) for name in sorted(tables)}
    lost = {name: 1 for name, row in after.items() if row is None}
    assert lost == EXPECTED_LOST, "\n".join(
        f"{name} lost {lost.get(name, 0)} != {EXPECTED_LOST.get(name, 0)}"
        for name in sorted(set(lost) | set(EXPECTED_LOST))
        if lost.get(name, 0) != EXPECTED_LOST.get(name, 0)
    )
    for name in ("events", "assignments"):
        changed = {
            column: (value, after[name][column])
            for column, value in before[name].items()
            if after[name][column] != value
        }
        assert not changed, f"{name} row changed: {changed}"
    assert set(runs) == set(schedulers), f"recorded runs: {runs}"
    assert "failed" not in runs.values(), f"recorded runs: {runs}"
