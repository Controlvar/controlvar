"""
Tests for the PostgreSQL advisory scheduler lock and the shared tick runner.

These tests are database-backed: they use the per-process test database
(``test_db`` engine, NullPool, so every ``engine.connect()`` is a distinct
PostgreSQL session — exactly the multi-replica situation the lock exists for).

Covered:
- a second connection cannot acquire the lock while the first holds it
- the lock is released when the ``with`` block exits (normally or by exception)
- ``run_locked_tick`` skips the tick when the lock is held elsewhere
- ``run_locked_tick`` runs the tick, records the run through
  ``SchedulerHealthService.record_run`` and stamps
  ``scheduler_last_success_timestamp{name}``
- a failing tick is recorded as ``failed`` and the exception is re-raised
- ``once_per_seconds`` runs the work once per interval across replicas; a
  scheduler that does not pass it behaves as before
"""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from prometheus_client import REGISTRY
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from backend.app.core import scheduler_lock as lock_module
from backend.app.core import scheduler_tick as tick_module
from backend.app.core.scheduler_lock import (
    async_scheduler_lock,
    release,
    scheduler_lock,
    try_acquire,
)
from backend.app.core.scheduler_tick import (
    STATUS_FAILED,
    STATUS_PARTIAL,
    STATUS_SKIPPED,
    STATUS_SUCCESS,
    TickResult,
    run_locked_tick,
)
from backend.app.models.scheduler_run import SchedulerRun


def _name() -> str:
    return f"test-{uuid.uuid4().hex[:8]}"


def _gauge(name: str):
    return REGISTRY.get_sample_value("scheduler_last_success_timestamp", {"name": name})


# ---------------------------------------------------------------------------
# scheduler_lock
# ---------------------------------------------------------------------------


class TestSchedulerLock:
    def test_second_connection_cannot_acquire_while_first_holds(self, test_db):
        name = _name()
        with scheduler_lock(name, engine=test_db) as acquired:
            assert acquired is True

            other = test_db.connect()
            try:
                assert try_acquire(other, name) is False
            finally:
                other.close()

    def test_lock_released_after_exit(self, test_db):
        name = _name()
        with scheduler_lock(name, engine=test_db) as acquired:
            assert acquired is True

        other = test_db.connect()
        try:
            assert try_acquire(other, name) is True
            assert release(other, name) is True
        finally:
            other.close()

    def test_lock_released_when_block_raises(self, test_db):
        name = _name()
        with pytest.raises(RuntimeError):
            with scheduler_lock(name, engine=test_db) as acquired:
                assert acquired is True
                raise RuntimeError("boom")

        other = test_db.connect()
        try:
            assert try_acquire(other, name) is True
            release(other, name)
        finally:
            other.close()

    def test_nested_context_on_other_connection_yields_false(self, test_db):
        name = _name()
        with scheduler_lock(name, engine=test_db) as first:
            assert first is True
            # A second replica (new connection from the NullPool engine).
            with scheduler_lock(name, engine=test_db) as second:
                assert second is False
            # The inner block must not have released the outer holder's lock.
            other = test_db.connect()
            try:
                assert try_acquire(other, name) is False
            finally:
                other.close()

    def test_different_names_do_not_conflict(self, test_db):
        with scheduler_lock(_name(), engine=test_db) as a:
            with scheduler_lock(_name(), engine=test_db) as b:
                assert a is True and b is True

    def test_unreachable_database_yields_false(self):
        from sqlalchemy import create_engine

        bad = create_engine(
            "postgresql://nobody:nothing@127.0.0.1:1/nope",
            connect_args={"connect_timeout": 1},
        )
        try:
            with scheduler_lock(_name(), engine=bad) as acquired:
                assert acquired is False
        finally:
            bad.dispose()

    def test_lock_name_is_namespaced(self):
        assert (
            lock_module.lock_name("experiment") == "experimently.scheduler.experiment"
        )

    def test_lock_connection_is_not_idle_in_transaction(self, test_db):
        """A session-level advisory lock needs no transaction; the holder must stay idle."""
        from sqlalchemy import text

        name = _name()
        with scheduler_lock(name, engine=test_db) as acquired:
            assert acquired is True
            with test_db.connect() as probe:
                states = (
                    probe.execute(
                        text(
                            "SELECT state FROM pg_stat_activity "
                            "WHERE datname = current_database() AND pid <> pg_backend_pid() "
                            "AND query LIKE '%pg_try_advisory_lock%'"
                        )
                    )
                    .scalars()
                    .all()
                )
            assert states, "lock holder session not visible"
            assert all(state == "idle" for state in states), states


class TestAsyncSchedulerLock:
    @pytest.mark.asyncio
    async def test_acquires_and_releases(self, test_db):
        name = _name()
        async with async_scheduler_lock(name, engine=test_db) as acquired:
            assert acquired is True
            with scheduler_lock(name, engine=test_db) as other:
                assert other is False
        with scheduler_lock(name, engine=test_db) as again:
            assert again is True

    @pytest.mark.asyncio
    async def test_released_when_block_raises(self, test_db):
        name = _name()
        with pytest.raises(RuntimeError):
            async with async_scheduler_lock(name, engine=test_db) as acquired:
                assert acquired
                raise RuntimeError("boom")
        with scheduler_lock(name, engine=test_db) as again:
            assert again is True

    @pytest.mark.asyncio
    async def test_unreachable_database_does_not_block_the_event_loop(self):
        """Connecting to a dead database must run off-loop: the loop keeps ticking meanwhile."""
        import asyncio

        from sqlalchemy import create_engine

        bad = create_engine(
            "postgresql://nobody:nothing@10.255.255.1:5432/nope",  # non-routable: hangs until connect_timeout
            connect_args={"connect_timeout": 2},
        )
        ticks = 0

        async def heartbeat():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.05)
                ticks += 1

        hb = asyncio.create_task(heartbeat())
        try:
            async with async_scheduler_lock(_name(), engine=bad) as acquired:
                assert acquired is False
        finally:
            hb.cancel()
            bad.dispose()
        # If the connect had blocked the loop, the heartbeat could not have advanced.
        assert ticks >= 5, ticks


# ---------------------------------------------------------------------------
# run_locked_tick
# ---------------------------------------------------------------------------


@pytest.fixture
def record_sessions(test_db, monkeypatch):
    """Point the run-record writer at the test database."""
    import backend.app.db.session as session_module

    factory = sessionmaker(autocommit=False, autoflush=False, bind=test_db)
    monkeypatch.setattr(session_module, "SessionLocal", factory)
    return factory


def _runs(factory, name):
    db = factory()
    try:
        return (
            db.query(SchedulerRun)
            .filter(SchedulerRun.scheduler_name == name)
            .order_by(SchedulerRun.started_at)
            .all()
        )
    finally:
        db.close()


class TestRunLockedTick:
    @pytest.mark.asyncio
    async def test_tick_skipped_when_lock_held_elsewhere(
        self, test_db, record_sessions
    ):
        name = _name()
        calls = []

        async def tick():
            calls.append(1)

        holder = test_db.connect()
        try:
            assert try_acquire(holder, name) is True
            outcome = await run_locked_tick(name, tick, engine=test_db)
        finally:
            release(holder, name)
            holder.close()

        assert calls == []
        assert outcome.acquired is False
        assert outcome.status == STATUS_SKIPPED
        # Skipped-for-lock ticks are not written to the run history.
        assert _runs(record_sessions, name) == []
        assert _gauge(name) is None

    @pytest.mark.asyncio
    async def test_tick_runs_records_run_and_sets_gauge(self, test_db, record_sessions):
        name = _name()

        async def tick():
            return {"items_processed": 3, "items_failed": 0, "metadata": {"k": "v"}}

        outcome = await run_locked_tick(name, tick, engine=test_db)

        assert outcome.acquired is True
        assert outcome.status == STATUS_SUCCESS
        assert outcome.result == TickResult(
            items_processed=3, items_failed=0, metadata={"k": "v"}
        )

        runs = _runs(record_sessions, name)
        assert len(runs) == 1
        run = runs[0]
        assert run.status == "success"
        assert run.items_processed == 3
        assert run.items_failed == 0
        assert run.completed_at is not None
        assert run.metadata_ == {"k": "v"}

        assert _gauge(name) is not None and _gauge(name) > 0

        # The lock is free again for the next tick.
        other = test_db.connect()
        try:
            assert try_acquire(other, name) is True
            release(other, name)
        finally:
            other.close()

    @pytest.mark.asyncio
    async def test_tick_returning_none_is_a_success(self, test_db, record_sessions):
        name = _name()

        async def tick():
            return None

        outcome = await run_locked_tick(name, tick, engine=test_db)
        assert outcome.status == STATUS_SUCCESS
        assert _runs(record_sessions, name)[0].items_processed == 0

    @pytest.mark.asyncio
    async def test_partial_when_some_items_fail(self, test_db, record_sessions):
        name = _name()

        async def tick():
            return {"items_processed": 2, "items_failed": 1}

        outcome = await run_locked_tick(name, tick, engine=test_db)
        assert outcome.status == "partial"
        assert _runs(record_sessions, name)[0].status == "partial"
        # Not a clean success: the success gauge must not be stamped.
        assert _gauge(name) is None

    @pytest.mark.asyncio
    async def test_failing_tick_is_recorded_and_reraised(
        self, test_db, record_sessions
    ):
        name = _name()

        async def tick():
            raise ValueError("tick exploded")

        with pytest.raises(ValueError, match="tick exploded"):
            await run_locked_tick(name, tick, engine=test_db)

        runs = _runs(record_sessions, name)
        assert len(runs) == 1
        assert runs[0].status == STATUS_FAILED
        assert "tick exploded" in (runs[0].error_message or "")
        assert _gauge(name) is None

        # Lock released despite the exception.
        other = test_db.connect()
        try:
            assert try_acquire(other, name) is True
            release(other, name)
        finally:
            other.close()

    @pytest.mark.asyncio
    async def test_record_false_skips_persistence(self, test_db, record_sessions):
        name = _name()

        async def tick():
            return {"items_processed": 1}

        outcome = await run_locked_tick(name, tick, engine=test_db, record=False)
        assert outcome.status == STATUS_SUCCESS
        assert _runs(record_sessions, name) == []


# ---------------------------------------------------------------------------
# run_locked_tick(once_per_seconds=...)
# ---------------------------------------------------------------------------


def _add_run(factory, name, *, age_seconds, status=STATUS_SUCCESS):
    """A recorded run that started *age_seconds* ago by PostgreSQL's clock."""
    db = factory()
    try:
        now = db.execute(text("SELECT clock_timestamp()")).scalar_one()
        started = now - timedelta(seconds=age_seconds)
        db.add(
            SchedulerRun(
                scheduler_name=name,
                started_at=started,
                completed_at=started,
                status=status,
            )
        )
        db.commit()
    finally:
        db.close()


class _Work:
    """A tick that counts its runs."""

    def __init__(self, result=None):
        self.runs = 0
        self.result = result

    async def __call__(self):
        self.runs += 1
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class TestOncePerInterval:
    """Two calls stand for two API processes: each takes its own connection."""

    @pytest.mark.regression
    @pytest.mark.asyncio
    async def test_second_replica_in_the_interval_skips(
        self, test_db, record_sessions, caplog
    ):
        name, work = _name(), _Work()

        first = await run_locked_tick(name, work, engine=test_db, once_per_seconds=300)
        with caplog.at_level(logging.INFO, logger=tick_module.logger.name):
            second = await run_locked_tick(
                name, work, engine=test_db, once_per_seconds=300
            )

        assert first.status == STATUS_SUCCESS
        assert first.due_in_seconds is None
        assert work.runs == 1
        assert second.status == STATUS_SKIPPED
        assert second.acquired is False
        assert 0 < second.due_in_seconds <= 300
        assert f"scheduler {name}: already ran this interval" in caplog.text
        # Like a tick skipped for the lock, it is counted but not recorded.
        assert len(_runs(record_sessions, name)) == 1
        assert (
            REGISTRY.get_sample_value(
                "scheduler_ticks_total", {"name": name, "status": "skipped"}
            )
            == 1
        )

    @pytest.mark.regression
    @pytest.mark.asyncio
    async def test_the_run_is_recorded_before_the_lock_is_released(
        self, test_db, record_sessions, monkeypatch
    ):
        """A replica whose timer fires as the record is being written."""
        name, work = _name(), _Work()
        write = tick_module._persist_run
        others = []

        def while_writing(*args):
            if not others:
                others.append(None)  # the other replica's own write, if any
                others[0] = asyncio.run(
                    run_locked_tick(name, work, engine=test_db, once_per_seconds=300)
                )
            write(*args)

        monkeypatch.setattr(tick_module, "_persist_run", while_writing)
        await run_locked_tick(name, work, engine=test_db, once_per_seconds=300)

        assert others[0].status == STATUS_SKIPPED
        assert work.runs == 1
        assert len(_runs(record_sessions, name)) == 1

    @pytest.mark.asyncio
    async def test_a_failed_run_does_not_use_up_the_interval(
        self, test_db, record_sessions
    ):
        name, broken, work = _name(), _Work(ValueError("no luck")), _Work()

        with pytest.raises(ValueError, match="no luck"):
            await run_locked_tick(name, broken, engine=test_db, once_per_seconds=300)
        outcome = await run_locked_tick(
            name, work, engine=test_db, once_per_seconds=300
        )

        assert outcome.status == STATUS_SUCCESS
        assert work.runs == 1
        assert [r.status for r in _runs(record_sessions, name)] == [
            STATUS_FAILED,
            STATUS_SUCCESS,
        ]

    @pytest.mark.asyncio
    async def test_a_run_with_every_item_failed_does_not_use_up_the_interval(
        self, test_db, record_sessions
    ):
        name, work = _name(), _Work({"items_failed": 2})
        for _ in range(2):
            await run_locked_tick(name, work, engine=test_db, once_per_seconds=300)
        assert work.runs == 2

    @pytest.mark.asyncio
    async def test_a_partial_run_does_use_up_the_interval(
        self, test_db, record_sessions
    ):
        name, work = _name(), _Work({"items_processed": 2, "items_failed": 1})
        for _ in range(2):
            await run_locked_tick(name, work, engine=test_db, once_per_seconds=300)
        assert work.runs == 1
        assert [r.status for r in _runs(record_sessions, name)] == [STATUS_PARTIAL]

    @pytest.mark.asyncio
    async def test_a_replica_that_dies_holding_the_lock_blocks_nobody(
        self, test_db, record_sessions
    ):
        name, work = _name(), _Work()
        dying = test_db.connect()
        try:
            assert try_acquire(dying, name) is True
            pid = dying.execute(text("SELECT pg_backend_pid()")).scalar_one()
            held = await run_locked_tick(
                name, work, engine=test_db, once_per_seconds=300
            )
            assert held.status == STATUS_SKIPPED
            # The lock is held elsewhere: when the next run is due is unknown.
            assert held.due_in_seconds is None

            with test_db.connect() as admin:
                admin.execute(text("SELECT pg_terminate_backend(:p)"), {"p": pid})
                for _ in range(500):
                    if not admin.execute(
                        text("SELECT count(*) FROM pg_stat_activity WHERE pid = :p"),
                        {"p": pid},
                    ).scalar_one():
                        break
                    admin.rollback()  # a fresh pg_stat_activity snapshot
                    await asyncio.sleep(0.01)
        finally:
            dying.invalidate()
            dying.close()

        outcome = await run_locked_tick(
            name, work, engine=test_db, once_per_seconds=300
        )
        assert outcome.status == STATUS_SUCCESS
        assert work.runs == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "age_seconds, interval_seconds, runs",
        [
            (3000, 3000, 1),  # exactly due
            (2985, 3000, 1),  # a moment early (within 1%): still this tick
            (2700, 3000, 0),  # another replica's timer
            (120, 60, 1),  # the interval was shortened from 5 minutes to 1
            (120, 300, 0),  # and lengthened from 1 to 5
            (-3600, 300, 1),  # PostgreSQL's clock was set back an hour
        ],
    )
    async def test_when_the_next_run_is_due(
        self, test_db, record_sessions, age_seconds, interval_seconds, runs
    ):
        name, work = _name(), _Work()
        _add_run(record_sessions, name, age_seconds=age_seconds)

        outcome = await run_locked_tick(
            name, work, engine=test_db, once_per_seconds=interval_seconds
        )

        assert work.runs == runs
        if not runs:
            left = interval_seconds - age_seconds
            assert left - 60 < outcome.due_in_seconds <= left

    @pytest.mark.asyncio
    async def test_a_run_dated_in_the_future_hides_no_later_run(
        self, test_db, record_sessions
    ):
        name, work = _name(), _Work()
        _add_run(record_sessions, name, age_seconds=-3600)
        for _ in range(2):
            await run_locked_tick(name, work, engine=test_db, once_per_seconds=300)
        assert work.runs == 1

    @pytest.mark.asyncio
    async def test_only_postgresqls_clock_decides(
        self, test_db, record_sessions, monkeypatch
    ):
        """A replica whose own clock is a day ahead neither runs early nor
        records a time that stops the others."""

        class DayAhead(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.now(tz) + timedelta(days=1)

        name, work = _name(), _Work()
        monkeypatch.setattr(tick_module, "datetime", DayAhead)
        for _ in range(2):
            await run_locked_tick(name, work, engine=test_db, once_per_seconds=300)

        assert work.runs == 1
        (run,) = _runs(record_sessions, name)
        assert run.started_at < datetime.now(timezone.utc) + timedelta(hours=1)
        assert run.started_at <= run.completed_at

    @pytest.mark.asyncio
    async def test_unreadable_history_runs_the_tick_and_says_so(
        self, test_db, monkeypatch, caplog
    ):
        import backend.app.db.session as session_module

        def refuse():
            raise RuntimeError("no history today")

        monkeypatch.setattr(session_module, "SessionLocal", refuse)
        name, work = _name(), _Work()
        with caplog.at_level(logging.WARNING, logger=tick_module.logger.name):
            await run_locked_tick(name, work, engine=test_db, once_per_seconds=300)

        assert work.runs == 1
        assert f"scheduler {name}: could not read its last run" in caplog.text

    @pytest.mark.asyncio
    async def test_it_needs_the_run_record(self, test_db):
        with pytest.raises(ValueError, match="needs the run record"):
            await run_locked_tick(
                _name(), _Work(), engine=test_db, record=False, once_per_seconds=300
            )

    @pytest.mark.asyncio
    async def test_a_scheduler_that_does_not_ask_for_it_is_unchanged(
        self, test_db, record_sessions, monkeypatch
    ):
        """Runs again within the interval, and records after the release."""
        name, work = _name(), _Work()
        write = tick_module._persist_run
        lock_free = []

        def while_writing(*args):
            with scheduler_lock(name, engine=test_db) as acquired:
                lock_free.append(acquired)
            write(*args)

        def must_not_read(_name):
            raise AssertionError("the run history was read")

        monkeypatch.setattr(tick_module, "_persist_run", while_writing)
        monkeypatch.setattr(tick_module, "_last_completed_run", must_not_read)
        for _ in range(2):
            outcome = await run_locked_tick(name, work, engine=test_db)
            assert outcome.status == STATUS_SUCCESS

        assert work.runs == 2
        assert lock_free == [True, True]
        assert len(_runs(record_sessions, name)) == 2


# ---------------------------------------------------------------------------
# Wiring: every scheduler loop goes through run_locked_tick
# ---------------------------------------------------------------------------


class TestSchedulerWiring:
    @pytest.mark.parametrize(
        "module_name",
        [
            "backend.app.core.scheduler",
            "backend.app.core.rollout_scheduler",
            "backend.app.core.metrics_scheduler",
            "backend.app.core.safety_scheduler",
            "backend.app.core.bandit_scheduler",
        ],
    )
    def test_scheduler_modules_use_run_locked_tick(self, module_name):
        import importlib
        import inspect

        module = importlib.import_module(module_name)
        source = inspect.getsource(module)
        # Formatter-insensitive: the call may wrap after the opening paren.
        assert re.search(r"run_locked_tick\(\s*SCHEDULER_NAME", source), module_name
        assert getattr(module, "SCHEDULER_NAME", None) in {
            "experiment",
            "rollout",
            "metrics",
            "safety",
            "bandit",
        }

    @pytest.mark.parametrize(
        "module_name, once",
        [
            ("backend.app.core.scheduler", False),
            ("backend.app.core.rollout_scheduler", False),
            ("backend.app.core.metrics_scheduler", False),
            ("backend.app.core.safety_scheduler", False),
            ("backend.app.core.bandit_scheduler", True),
        ],
    )
    def test_only_the_bandit_runs_once_per_interval(self, module_name, once):
        import importlib
        import inspect

        source = inspect.getsource(importlib.import_module(module_name))
        assert ("once_per_seconds=" in source) is once
