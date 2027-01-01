"""
Shared runner for background scheduler ticks.

All five schedulers (experiment, rollout, metrics, safety, bandit) run their
periodic work through :func:`run_locked_tick`, which gives every tick the same
three guarantees:

1. **Single runner per tick** — the work runs under the PostgreSQL advisory
   lock from :mod:`backend.app.core.scheduler_lock`; a replica that does not
   get the lock skips the tick. The lock covers one tick, not one interval: a
   replica whose timer fires after the lock is released runs the work again,
   unless the scheduler passes ``once_per_seconds`` (only the bandit does).
2. **Run history** — every executed tick is persisted through
   :meth:`SchedulerHealthService.record_run` (``scheduler_runs`` table), which
   feeds ``GET /api/v1/scheduler/health``. The write runs in a worker thread
   (:func:`run_in_worker`), never on the event loop's thread.
3. **Prometheus signal** — ``scheduler_last_success_timestamp{name}``,
   ``scheduler_tick_duration_seconds{name}`` and
   ``scheduler_ticks_total{name,status}`` from :mod:`backend.app.core.metrics`.

A tick callable may return ``None``, a :class:`TickResult`, or a mapping with
``items_processed`` / ``items_failed`` / ``metadata`` keys; anything else is
treated as "ran, nothing to report". Exceptions raised by the tick are
recorded as a failed run and then **re-raised** so each scheduler loop keeps
its own error handling and back-off.
"""

from __future__ import annotations

import asyncio
import contextvars
import functools
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Mapping, Optional, Tuple

from sqlalchemy.engine import Engine

from backend.app.core import metrics as prom
from backend.app.core.scheduler_lock import async_scheduler_lock

logger = logging.getLogger(__name__)

STATUS_SUCCESS = "success"
STATUS_PARTIAL = "partial"
STATUS_FAILED = "failed"
STATUS_SKIPPED = "skipped"

# ``once_per_seconds``: a run this small a part of the interval early still
# counts as due, so a timer or a clock correction of a moment skips nothing.
INTERVAL_SLACK = 0.01


@dataclass
class TickResult:
    """What a scheduler tick reports back."""

    items_processed: int = 0
    items_failed: int = 0
    metadata: dict = field(default_factory=dict)

    @classmethod
    def coerce(cls, value: Any) -> "TickResult":
        if isinstance(value, TickResult):
            return value
        if isinstance(value, Mapping):
            return cls(
                items_processed=int(value.get("items_processed", 0) or 0),
                items_failed=int(value.get("items_failed", 0) or 0),
                metadata=dict(value.get("metadata") or {}),
            )
        return cls()


@dataclass
class TickOutcome:
    """Summary of one call to :func:`run_locked_tick`."""

    name: str
    status: str
    acquired: bool
    started_at: datetime
    completed_at: datetime
    duration_seconds: float
    result: TickResult
    error: Optional[str] = None
    # Set only when ``once_per_seconds`` skipped the tick: seconds until due.
    due_in_seconds: Optional[float] = None

    @property
    def ran(self) -> bool:
        return self.acquired


def _persist_run(
    name: str,
    started_at: datetime,
    completed_at: datetime,
    status: str,
    result: TickResult,
    error: Optional[str],
) -> None:
    """Best-effort write of the run record; never raises."""
    try:
        from backend.app.db.session import SessionLocal
        from backend.app.services.scheduler_health_service import SchedulerHealthService

        db = SessionLocal()
        try:
            SchedulerHealthService().record_run(
                db=db,
                scheduler_name=name,
                started_at=started_at,
                completed_at=completed_at,
                status=status,
                items_processed=result.items_processed,
                items_failed=result.items_failed,
                error_msg=error,
                metadata=result.metadata or None,
            )
        finally:
            db.close()
    except Exception as exc:  # pragma: no cover - depends on DB availability
        logger.warning("scheduler %s: could not record run (%s)", name, exc)


def _last_completed_run(name: str) -> Tuple[Optional[datetime], Optional[datetime]]:
    """
    PostgreSQL's time now, and the start of *name*'s last run that did its work.

    A failed run is not counted, so the next tick tries again. A partial run
    is: it wrote its results for every item but the failed ones. A start later
    than PostgreSQL's own time (its clock was set back) is ignored, or it would
    stop the scheduler until that time came.

    Never raises: ``(None, None)`` when the history cannot be read, and the
    caller then runs the tick, because an extra run is better than none.
    """
    try:
        from sqlalchemy import func, select

        from backend.app.db.session import SessionLocal
        from backend.app.models.scheduler_run import SchedulerRun

        db = SessionLocal()
        try:
            last_start = (
                select(func.max(SchedulerRun.started_at))
                .where(
                    SchedulerRun.scheduler_name == name,
                    SchedulerRun.status.in_((STATUS_SUCCESS, STATUS_PARTIAL)),
                    SchedulerRun.started_at <= func.clock_timestamp(),
                )
                .scalar_subquery()
            )
            now, last = db.execute(select(func.clock_timestamp(), last_start)).one()
            return now, last
        finally:
            db.close()
    except Exception as exc:
        logger.warning(
            "scheduler %s: could not read its last run, running the tick (%s)",
            name,
            exc,
        )
        return None, None


async def run_locked_tick(
    name: str,
    tick: Callable[[], Awaitable[Any]],
    *,
    engine: Optional[Engine] = None,
    record: bool = True,
    once_per_seconds: Optional[float] = None,
) -> TickOutcome:
    """
    Run one scheduler tick under the advisory lock and record the outcome.

    Args:
        name: Scheduler name (``experiment``, ``rollout``, ``metrics``,
            ``safety``, ``bandit``). Used for the lock key, the run record and
            the metric labels.
        tick: Zero-argument coroutine function doing the work.
        engine: Engine for the lock connection (defaults to the app engine).
        record: Persist the run through ``SchedulerHealthService`` (default).
        once_per_seconds: Run the work once in this many seconds however many
            replicas there are: skip the tick when the run history holds a
            successful or partial run that started less than this long ago, by
            PostgreSQL's clock. The run record is then written before the lock
            is released; written after it, a second replica could take the
            lock, find no record and run again. ``None`` (the default) skips
            only while the lock is held, and records after its release.

    Returns:
        A :class:`TickOutcome`. ``outcome.acquired`` is ``False`` when the tick
        was skipped: another replica holds the lock, or, with
        ``outcome.due_in_seconds`` set, this interval's work is already done.

    Raises:
        Whatever *tick* raised, after the failed run has been recorded.
        ValueError: ``once_per_seconds`` with ``record=False``, which leaves
            nothing for the next replica to read.
    """
    if once_per_seconds is not None and not record:
        raise ValueError("once_per_seconds needs the run record")

    started_at = datetime.now(timezone.utc)
    t0 = time.perf_counter()

    async with async_scheduler_lock(name, engine=engine) as acquired:
        if not acquired:
            completed_at = datetime.now(timezone.utc)
            prom.record_scheduler_tick(name, STATUS_SKIPPED, time.perf_counter() - t0)
            logger.info("scheduler %s: lock held elsewhere, tick skipped", name)
            return TickOutcome(
                name=name,
                status=STATUS_SKIPPED,
                acquired=False,
                started_at=started_at,
                completed_at=completed_at,
                duration_seconds=completed_at.timestamp() - started_at.timestamp(),
                result=TickResult(),
            )

        if once_per_seconds is not None:
            now, last = await run_in_worker(
                functools.partial(_last_completed_run, name),
                label=f"{name} last run",
            )
            if now is not None:
                # The record carries PostgreSQL's time, so that every replica
                # compares it with the clock that wrote it.
                started_at, t0 = now, time.perf_counter()
            if now is not None and last is not None:
                elapsed = (now - last).total_seconds()
                if elapsed < once_per_seconds * (1 - INTERVAL_SLACK):
                    prom.record_scheduler_tick(name, STATUS_SKIPPED, 0.0)
                    logger.info(
                        "scheduler %s: already ran this interval (at %s), tick skipped",
                        name,
                        last.isoformat(),
                    )
                    return TickOutcome(
                        name=name,
                        status=STATUS_SKIPPED,
                        acquired=False,
                        started_at=started_at,
                        completed_at=started_at,
                        duration_seconds=0.0,
                        result=TickResult(),
                        due_in_seconds=once_per_seconds - elapsed,
                    )

        error: Optional[str] = None
        exc_to_raise: Optional[Exception] = None
        result = TickResult()
        try:
            raw = await tick()
            result = TickResult.coerce(raw)
            if result.items_failed and result.items_processed:
                status = STATUS_PARTIAL
            elif result.items_failed and not result.items_processed:
                status = STATUS_FAILED
                error = f"{result.items_failed} item(s) failed"
            else:
                status = STATUS_SUCCESS
        except asyncio.CancelledError:
            # Shutdown: release the lock (context manager) and propagate
            # without recording a bogus "failed" run.
            raise
        except Exception as exc:
            status = STATUS_FAILED
            error = str(exc) or exc.__class__.__name__
            exc_to_raise = exc

        if once_per_seconds is not None:
            # Still under the lock: the next replica to take it must find this.
            duration = time.perf_counter() - t0
            completed_at = started_at + timedelta(seconds=duration)
            await _record_tick(
                name, started_at, completed_at, duration, status, result, error
            )

    if once_per_seconds is None:
        completed_at = datetime.now(timezone.utc)
        duration = time.perf_counter() - t0
        await _record_tick(
            name,
            started_at,
            completed_at,
            duration,
            status,
            result,
            error,
            persist=record,
        )

    if exc_to_raise is not None:
        raise exc_to_raise

    return TickOutcome(
        name=name,
        status=status,
        acquired=True,
        started_at=started_at,
        completed_at=completed_at,
        duration_seconds=duration,
        result=result,
        error=error,
    )


async def _record_tick(
    name: str,
    started_at: datetime,
    completed_at: datetime,
    duration: float,
    status: str,
    result: TickResult,
    error: Optional[str],
    *,
    persist: bool = True,
) -> None:
    """Count an executed tick in the metrics and, by default, the run history."""
    prom.record_scheduler_tick(name, status, duration)
    if status == STATUS_SUCCESS:
        prom.record_scheduler_success(name)

    if persist:
        # In a worker thread, like the tick bodies (#1690): the write checks a
        # connection out of the pool, and when every connection is held by a
        # request waiting for this event loop, a checkout made on the loop's
        # own thread waits the whole pool timeout and stops the API answering
        # for that long -- and then the run record is lost as well.
        await run_in_worker(
            functools.partial(
                _persist_run, name, started_at, completed_at, status, result, error
            ),
            label=f"{name} run record",
        )


async def run_in_worker(work: Callable[[], Any], *, label: str) -> Any:
    """
    Run *work* in a worker thread; the event loop awaits it (#1690).

    For a tick whose body is synchronous (SQLAlchemy queries, HTTP sends): run
    on the event loop, it stops the API answering anything else until it
    finishes. *work* must be a plain callable. A coroutine function cannot be
    handed over as it is -- ``asyncio.to_thread`` on one only creates the
    coroutine and never runs it, and the tick is recorded as a success that
    did nothing -- so wrap it to create and run the coroutine inside the
    thread, on a private event loop: ``lambda: asyncio.run(body())``.

    This coroutine does not return before the thread does, in both ways it
    can be cancelled: when its own task is cancelled (it waits for the
    thread, then re-raises the cancellation), and when the event loop is torn
    down (``asyncio.run`` cancels every task). The second holds because the
    worker is a plain ``Future`` from ``run_in_executor``, not a task, so
    teardown does not cancel it; a task such as
    ``ensure_future(to_thread(...))`` would be cancelled with the rest and
    this coroutine would return at once. :func:`run_locked_tick` releases the
    scheduler's advisory lock when the tick returns, so returning early would
    let another replica's tick run beside a thread that is still running.
    The context copy is what ``asyncio.to_thread`` does.

    Args:
        work: Zero-argument callable, run in the loop's default executor.
        label: What *work* does, for the one ERROR logged when it fails after
            the tick was cancelled (``"<label> failed after the tick was
            cancelled: ..."``).

    Returns:
        What *work* returned; raises what it raised.
    """
    worker = asyncio.get_running_loop().run_in_executor(
        None, functools.partial(contextvars.copy_context().run, work)
    )
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        await _wait_for_worker(worker, label)
        raise


async def _wait_for_worker(worker: "asyncio.Future[Any]", label: str) -> None:
    """
    Wait until *worker* is done, absorbing any further cancellation.

    ``asyncio.wait`` neither cancels *worker* nor raises its exception, so a
    second cancel during shutdown cannot end the wait early either.
    """
    while not worker.done():
        try:
            await asyncio.wait({worker})
        except asyncio.CancelledError:
            continue
    if not worker.cancelled() and worker.exception() is not None:
        logger.error(
            "%s failed after the tick was cancelled: %s", label, worker.exception()
        )


__all__ = [
    "STATUS_FAILED",
    "STATUS_PARTIAL",
    "STATUS_SKIPPED",
    "STATUS_SUCCESS",
    "TickOutcome",
    "TickResult",
    "run_in_worker",
    "run_locked_tick",
]
