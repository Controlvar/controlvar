"""
Scheduler for metrics aggregation.

This module provides scheduling functionality for automatically
aggregating raw metrics data into summary data for efficient querying.

The same tick deletes ended experiments' assignments and events by age
(#2042, beta) when ``EVENT_AND_ASSIGNMENT_RETENTION_DAYS`` is set, with the
run in ``backend/app/services/experiment_retention.py``:

* **Off** (0, the default): nothing more happens. No query is made and the
  tick's result is exactly the aggregation's.
* **The first hour.** Nothing is deleted in the first hour after this
  module's scheduler was built, which is when the API process starts. Once,
  in that hour, one line says how many ended experiments are due and when
  deleting can start; that hour is the time to unset a mistyped value.
* **A run.** After the aggregation, a second worker thread runs the purge,
  with ``keep_going`` reading ``is_running`` (``stop()`` sets it False
  first, so a run ends after its current chunk) and the purge's own 10 s
  budget. Its counts go in the run record's ``metadata["retention"]``. A run
  that fails, or raises, adds 1 to ``items_failed``, so the run record is
  not ``success``.
* **Once a day.** After a complete run (nothing due, held, or everything due
  deleted) no run starts until the next 00:00 UTC, when the cut-off moves.
  A run that ends blocked, out of budget, stopped or failed is retried at
  the next tick.
"""

import asyncio
import functools
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from backend.app.core.config import settings
from backend.app.core.logging import get_logger
from backend.app.core.scheduler_tick import run_in_worker, run_locked_tick
from backend.app.core.settings_rules import RETENTION_DAYS_SETTING
from backend.app.db.session import SessionLocal
from backend.app.models.metrics.metric import AggregationPeriod
from backend.app.services import experiment_retention as retention
from backend.app.services.metrics_service import MetricsService

logger = get_logger(__name__)

SCHEDULER_NAME = "metrics"

#: Nothing is deleted by age in a process's first hour, in seconds: the time
#: an operator has to read the start line and the due count, and to unset a
#: value typed by mistake, before anything is deleted.
RETENTION_FIRST_HOUR_S = 3600

#: The clocks the retention steps read. Tests replace these names, never
#: ``time.monotonic`` or ``datetime``.
_monotonic = time.monotonic


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def retention_start_line(days: int) -> str:
    """The one line each process logs when it starts (``main.py``), whether
    retention is on (``days``) or off (0)."""
    if days:
        return (
            "Data retention is on: an experiment's assignments and events are "
            "deleted once it has been completed or archived, with no change, "
            f"for more than {days} days ({RETENTION_DAYS_SETTING}). Events "
            "that name no experiment are kept."
        )
    return (
        f"Data retention is off: {RETENTION_DAYS_SETTING} is not set or is 0, "
        "so nothing is deleted by age"
    )


def _count_due(days: int, now: datetime) -> int:
    """How many ended experiments are due and still have a row: the purge's
    own selection (``experiment_retention._due``), holds aside."""
    db = SessionLocal()
    try:
        return len(retention._due(db, retention.cutoff_for(days, now)))
    finally:
        db.close()


def _next_midnight(now: datetime) -> datetime:
    """00:00 UTC after ``now``."""
    day = now.astimezone(timezone.utc).date() + timedelta(days=1)
    return datetime(day.year, day.month, day.day, tzinfo=timezone.utc)


def _with_retention(
    result: Dict[str, Any], entry: Dict[str, Any], failed: bool
) -> Dict[str, Any]:
    """The aggregation's result with the run's counts in its metadata, and
    one more failed item when the run failed."""
    merged = dict(result)
    merged["metadata"] = {**(result.get("metadata") or {}), "retention": entry}
    if failed:
        merged["items_failed"] = int(result.get("items_failed", 0) or 0) + 1
    return merged


class MetricsScheduler:
    """Handles scheduled tasks for metrics aggregation."""

    def __init__(self, interval_minutes: int = 15):
        """
        Initialize the metrics scheduler.

        Args:
            interval_minutes: How often to run metrics aggregation (in minutes)
        """
        self.interval_minutes = interval_minutes
        self.is_running = False
        self.task: Optional[asyncio.Task] = None
        # Data retention: the first hour runs from here (the singleton below
        # is built when the API process imports this module), and after a
        # complete run nothing starts again until the next 00:00 UTC.
        self._built = _monotonic()
        self._first_hour_ends = _utcnow() + timedelta(seconds=RETENTION_FIRST_HOUR_S)
        self._due_line_logged = False
        self._retention_rests_until: Optional[datetime] = None

    async def start(self):
        """Start the scheduler."""
        if self.is_running:
            logger.warning("Metrics scheduler is already running")
            return

        self.is_running = True
        self.task = asyncio.create_task(self._run_scheduler())
        logger.info(
            f"Metrics scheduler started with {self.interval_minutes} minute interval"
        )

    async def stop(self):
        """Stop the scheduler."""
        if not self.is_running:
            return

        self.is_running = False
        if self.task:
            self.task.cancel()
            try:
                # Only await the task if it's a real asyncio Task and not a mock
                from unittest.mock import Mock

                if not isinstance(self.task, Mock):
                    await self.task
            except asyncio.CancelledError:
                pass
            self.task = None
        logger.info("Metrics scheduler stopped")

    async def _run_scheduler(self):
        """Run the scheduler loop."""
        while self.is_running:
            try:
                # One tick under the advisory lock; records the run and
                # skips when another replica holds the lock.
                await run_locked_tick(SCHEDULER_NAME, self.aggregate_metrics)

                # Wait for the next interval
                await asyncio.sleep(self.interval_minutes * 60)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Error in metrics scheduler: {e!s}")
                # Wait a bit before trying again
                await asyncio.sleep(60)

    async def aggregate_metrics(self) -> Dict[str, Any]:
        """
        Aggregate raw metrics into summary data, off the event loop (#1690).

        The work is synchronous SQLAlchemy (the history purge and six GROUP BY
        aggregations over ``raw_metrics``), so it runs in one worker thread
        through ``run_in_worker``; on the loop it would stop the API from
        answering anything else until it finished. ``run_in_worker`` does not
        return before the thread does, when this tick is cancelled and when
        the event loop is torn down, so ``run_locked_tick`` keeps the
        scheduler's advisory lock until the aggregation has stopped.

        Then, only when ``EVENT_AND_ASSIGNMENT_RETENTION_DAYS`` is set, the
        deletion by age (:meth:`_delete_by_age`), in a second worker thread
        under the same lock.

        Returns ``{"items_processed": n, "items_failed": m}`` for the run
        record, with ``metadata["retention"]`` after a deletion run.
        """
        # self._aggregate_sync is read here, at call time: the tests replace
        # it on the instance.
        result = await run_in_worker(
            self._aggregate_sync, label=f"{SCHEDULER_NAME} aggregation"
        )
        days = settings.EVENT_AND_ASSIGNMENT_RETENTION_DAYS
        if not days:
            return result
        return await self._delete_by_age(days, result)

    async def _delete_by_age(self, days: int, result: Dict[str, Any]) -> Dict[str, Any]:
        """One step of data retention: the due line in the first hour, a run
        after it, nothing between a complete run and the next 00:00 UTC."""
        now = _utcnow()
        if _monotonic() - self._built < RETENTION_FIRST_HOUR_S:
            if self._due_line_logged:
                return result
            self._due_line_logged = True
            try:
                due = await run_in_worker(
                    functools.partial(_count_due, days, now),
                    label=f"{SCHEDULER_NAME} data retention count",
                )
            except Exception as exc:
                logger.error(
                    "Data retention could not count the due experiments (%s)",
                    type(exc).__name__,
                )
                return _with_retention(result, {"outcome": retention.FAILED}, True)
            logger.info(
                "Data retention: %d ended experiment%s due; nothing is deleted "
                "before %s UTC",
                due,
                " is" if due == 1 else "s are",
                self._first_hour_ends.strftime("%H:%M"),
            )
            return result
        if (
            self._retention_rests_until is not None
            and now < self._retention_rests_until
        ):
            return result
        try:
            run = await run_in_worker(
                functools.partial(
                    retention.purge_ended_experiments,
                    days,
                    keep_going=lambda: self.is_running,
                ),
                label=f"{SCHEDULER_NAME} data retention",
            )
        except Exception as exc:
            logger.error("Data retention failed (%s)", type(exc).__name__)
            return _with_retention(result, {"outcome": retention.FAILED}, True)
        if run.complete:
            self._retention_rests_until = _next_midnight(now)
        entry = {
            "outcome": run.outcome,
            "complete": run.complete,
            "experiments": run.experiments,
            "deleted": dict(run.deleted),
        }
        return _with_retention(result, entry, run.outcome == retention.FAILED)

    @staticmethod
    def _aggregate_sync() -> Dict[str, int]:
        """
        The tick's synchronous body; runs in a worker thread.

        Opens and closes its own session in that thread. This aggregates data
        at different time periods:
        1. Last hour at minute granularity
        2. Last day at hour granularity
        3. Last month at day granularity
        4. Last year at week granularity
        5. All-time months and totals

        The four windowed periods catch up (``catch_up=True``): each starts no
        later than its newest stored bucket, within the service's
        ``CATCH_UP_LIMIT``, so after the scheduler was stopped a bucket it had
        stored while that bucket was still filling is rebuilt (#2294). A period
        that fails is rolled back, and the later periods still run.
        """
        logger.info("Aggregating metrics")

        # Piggyback the analysis-history purge on this tick: it is the
        # lowest-frequency scheduler that already holds an advisory lock, and
        # retention needs to run somewhere.
        try:
            from backend.app.services.analysis_snapshot_service import (
                purge_expired_history,
            )

            purge_expired_history()
        except Exception as exc:
            logger.warning("analysis history purge skipped: %s", exc)

        total_records = 0
        failed_periods = 0

        # Use a new database session for this task
        db = SessionLocal()
        try:
            current_time = datetime.now(timezone.utc)

            # Define aggregation periods and their lookback windows
            aggregation_tasks = [
                # Minute aggregation for the last hour
                (AggregationPeriod.MINUTE, current_time - timedelta(hours=1)),
                # Hourly aggregation for the last day
                (AggregationPeriod.HOUR, current_time - timedelta(days=1)),
                # Daily aggregation for the last month
                (AggregationPeriod.DAY, current_time - timedelta(days=30)),
                # Weekly aggregation for the last year
                (AggregationPeriod.WEEK, current_time - timedelta(days=365)),
                # Monthly aggregation for all time
                (AggregationPeriod.MONTH, None),
                # Total aggregation (single record for all time)
                (AggregationPeriod.TOTAL, None),
            ]

            # Run each aggregation task
            for period, start_time in aggregation_tasks:
                try:
                    records = MetricsService.aggregate_metrics(
                        db=db,
                        period=period,
                        start_time=start_time,
                        end_time=current_time,
                        # A windowed period also reaches back to its newest
                        # stored bucket, within CATCH_UP_LIMIT (#2294).
                        catch_up=start_time is not None,
                    )
                    total_records += records
                    logger.info(f"Aggregated {records} records for {period} period")
                except Exception as e:
                    failed_periods += 1
                    logger.error(f"Error aggregating {period} metrics: {e!s}")
                    # The session's transaction failed with the period: without
                    # a rollback every later period fails on it too (#2294).
                    db.rollback()

            if total_records > 0:
                logger.info(
                    f"Total of {total_records} aggregated metric records created/updated"
                )
            else:
                logger.info("No metrics required aggregation")

        except Exception as e:
            failed_periods += 1
            logger.error(f"Error processing metrics aggregation: {e!s}")
        finally:
            db.close()

        return {
            "items_processed": int(total_records)
            if isinstance(total_records, int)
            else 0,
            "items_failed": failed_periods,
        }


# Create a singleton instance of the scheduler
metrics_scheduler = MetricsScheduler()
