"""EVENT_AND_ASSIGNMENT_RETENTION_DAYS: its values, Compose, the start line,
and the metrics tick that runs the deletion by age (#2042, beta).

What each part pins:

* **Values.** Unset, empty, only ASCII spaces and ``0`` are off (0); two to
  four digits 0-9, from 90 to 3650, are on; anything else is refused with one
  sentence, the same from the settings and from the start-up check, which
  exits 78.
* **Compose.** ``compose.yml`` passes ``${EVENT_AND_ASSIGNMENT_RETENTION_DAYS:-}``,
  so a ``.env`` without it starts with retention off.
* **The start line.** One line in every process, on or off.
* **The tick** (each test on a database of its own): unset, three ticks
  change no row, send the statements the aggregation alone sends, and
  return and record what it alone returns; set, the tick deletes the due
  rows and records the counts, nothing in the process's first hour but one
  line, nothing again until the next 00:00 UTC after a complete run, ``stop()``
  ends a run after its current chunk, and a run that fails makes the tick's
  record something other than ``success``.
* **The listing.** The SQL the Data Retention page gives lists exactly the
  experiments a run deletes, at N, N + 1 and N + 2 days.
"""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from contextlib import contextmanager
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List

import pytest
import yaml
from pydantic import ValidationError
from sqlalchemy import event, select, text
from sqlalchemy.orm import Session

from backend.app.core import metrics_scheduler as tick_module
from backend.app.core import preflight
from backend.app.core.config import Settings, settings
from backend.app.core.metrics_scheduler import (
    RETENTION_FIRST_HOUR_S,
    SCHEDULER_NAME,
    MetricsScheduler,
    retention_start_line,
)
from backend.app.core.scheduler_tick import (
    STATUS_SUCCESS,
    run_in_worker,
    run_locked_tick,
)
from backend.app.core.settings_rules import ENV_FILES, parse_retention_days
from backend.app.db.session import Base
from backend.app.models.audit_log import AuditLog
from backend.app.models.experiment import ExperimentStatus
from backend.app.models.scheduler_run import SchedulerRun
from backend.app.services import experiment_retention as retention
from backend.tests.integration.database.test_experiment_retention import (
    SCHEMA,
    World,
    _cutoff,
    _due_at,
    _now,
    db,
)
from backend.tests.unit.infrastructure.test_production_compose import (
    COMPOSE,
    _rendered,
)

NAME = "EVENT_AND_ASSIGNMENT_RETENTION_DAYS"
REPO_ROOT = Path(__file__).resolve().parents[4]
DAYS = 365
TICK_LOGGER = tick_module.__name__


def refusal(shown: str) -> str:
    """The refusal, word for word, for the value as typed."""
    return (
        f"{NAME}={shown!r} is not accepted. Write a whole number of days from 90 "
        "to 3650, in digits 0-9, or leave it empty (or 0) to delete nothing by "
        "age. What it deletes cannot be restored without a backup."
    )


# --- values ----------------------------------------------------------------

OFF = ["", " ", "   ", "0"]
ON = [("90", 90), ("365", 365), ("3650", 3650)]
REFUSED = [
    "7",
    "89",
    "3651",
    "+90",
    " 90 ",
    "90 ",
    " 90",
    "9_0",
    "90.0",
    "0090",
    "090",
    "00",
    " 0 ",
    "-90",
    "٩٠",  # Arabic-Indic 90
    "９０",  # fullwidth 90
    "abc",
    "90d",
    "off",
    "\t",
    "90\n",
    "36500",
]


def _settings_with(monkeypatch, value) -> Settings:
    if value is None:
        monkeypatch.delenv(NAME, raising=False)
    else:
        monkeypatch.setenv(NAME, value)
    return Settings()


def _check(environ: Dict[str, str]) -> List[str]:
    return preflight.check(
        {"ENVIRONMENT": "development", **environ},
        full_profile=False,
        root=Path("/nonexistent-preflight-root"),
    )


@pytest.mark.unit
@pytest.mark.regression
class TestValues:
    def test_unset_is_off(self, monkeypatch):
        assert (
            _settings_with(monkeypatch, None).EVENT_AND_ASSIGNMENT_RETENTION_DAYS == 0
        )
        assert _check({}) == []

    @pytest.mark.parametrize("value", OFF, ids=repr)
    def test_empty_only_spaces_or_0_is_off(self, monkeypatch, value):
        assert (
            _settings_with(monkeypatch, value).EVENT_AND_ASSIGNMENT_RETENTION_DAYS == 0
        )
        assert parse_retention_days(value) == 0
        assert _check({NAME: value}) == []

    @pytest.mark.parametrize("value, days", ON, ids=repr)
    def test_90_to_3650_in_digits_is_on(self, monkeypatch, value, days):
        assert (
            _settings_with(monkeypatch, value).EVENT_AND_ASSIGNMENT_RETENTION_DAYS
            == days
        )
        assert _check({NAME: value}) == []

    @pytest.mark.parametrize("value", REFUSED, ids=repr)
    def test_anything_else_is_refused_with_one_sentence_from_both(
        self, monkeypatch, value
    ):
        with pytest.raises(ValidationError) as raised:
            _settings_with(monkeypatch, value)
        errors = [e for e in raised.value.errors() if e["loc"] == (NAME,)]
        assert [e["msg"] for e in errors] == ["Value error, " + refusal(value)]
        assert _check({NAME: value}) == [refusal(value)]

    def test_the_sentence_word_for_word(self):
        assert refusal("7") == (
            "EVENT_AND_ASSIGNMENT_RETENTION_DAYS='7' is not accepted. Write a whole "
            "number of days from 90 to 3650, in digits 0-9, or leave it empty (or "
            "0) to delete nothing by age. What it deletes cannot be restored "
            "without a backup."
        )
        with pytest.raises(ValueError) as raised:
            parse_retention_days("7")
        assert str(raised.value) == refusal("7")

    def test_the_value_shown_is_cut_at_200_characters(self):
        value = "9" * 250
        assert _check({NAME: value}) == [refusal("9" * 200)]

    def test_a_refused_value_stops_the_start_up_check_with_exit_78(self, capsys):
        code = preflight.main({"ENVIRONMENT": "production", NAME: " 90 "})
        assert code == preflight.EX_CONFIG == 78
        assert f"  - {refusal(' 90 ')}\n" in capsys.readouterr().err

    def test_the_start_up_check_reads_the_dotenv_file_as_the_settings_do(
        self, tmp_path
    ):
        dotenv = tmp_path / ENV_FILES["development"]
        dotenv.write_text(f"{NAME}=30\n", encoding="utf-8")
        problems = preflight.check(
            {"ENVIRONMENT": "development"}, full_profile=False, root=tmp_path
        )
        assert problems == [refusal("30")]

    def test_an_integer_is_read_as_its_digits(self):
        assert parse_retention_days(None) == 0
        assert parse_retention_days(0) == 0
        assert parse_retention_days(365) == 365
        for value in (89, 3651, -90, True, 90.0):
            with pytest.raises(ValueError):
                parse_retention_days(value)


# --- Compose -------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.regression
class TestCompose:
    def _passed(self) -> str:
        compose = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
        return compose["services"]["api"]["environment"][NAME]

    def test_the_api_is_passed_the_setting_empty_by_default(self):
        assert self._passed() == "${EVENT_AND_ASSIGNMENT_RETENTION_DAYS:-}"

    def test_a_dotenv_without_it_starts_with_retention_off(self):
        rendered = _rendered(self._passed(), {})
        assert rendered == ""
        assert Settings(**{NAME: rendered}).EVENT_AND_ASSIGNMENT_RETENTION_DAYS == 0
        assert _check({NAME: rendered}) == []

    @pytest.mark.parametrize("typed", ["365", " 365", "30"])
    def test_a_dotenv_with_it_passes_it_as_typed(self, typed):
        rendered = _rendered(self._passed(), {NAME: typed})
        assert rendered == typed
        expected = [] if typed == "365" else [refusal(typed)]
        assert _check({NAME: rendered}) == expected


# --- what reads the setting --------------------------------------------------------


#: The only application files that name the setting: the settings, the rule
#: and the start-up check that apply it, the start line and the tick. A route
#: or a row cannot turn it on: only the process environment or the dotenv
#: file the settings read.
NAMED_IN = {
    "backend/app/core/config.py",
    "backend/app/core/settings_rules.py",
    "backend/app/core/preflight.py",
    "backend/app/core/metrics_scheduler.py",
    "backend/app/main.py",
}


@pytest.mark.unit
def test_only_the_settings_the_start_up_check_and_the_tick_name_the_setting():
    found = set()
    for root in ("backend/app", "modules/backend/app"):
        base = REPO_ROOT / root
        if not base.is_dir():
            continue
        for path in base.rglob("*.py"):
            if NAME in path.read_text(encoding="utf-8", errors="replace"):
                found.add(path.relative_to(REPO_ROOT).as_posix())
    assert found == NAMED_IN


# --- the start line ------------------------------------------------------------------


ON_LINE = (
    "Data retention is on: an experiment's assignments and events are deleted "
    "once it has been completed or archived, with no change, for more than 365 "
    "days (EVENT_AND_ASSIGNMENT_RETENTION_DAYS). Events that name no experiment "
    "are kept."
)
OFF_LINE = (
    "Data retention is off: EVENT_AND_ASSIGNMENT_RETENTION_DAYS is not set or "
    "is 0, so nothing is deleted by age"
)


@pytest.mark.unit
@pytest.mark.regression
@pytest.mark.parametrize(
    "days, line", [(0, OFF_LINE), (365, ON_LINE)], ids=["off", "on"]
)
def test_each_process_logs_one_start_line_on_or_off(monkeypatch, caplog, days, line):
    from backend.app.main import app, lifespan

    assert retention_start_line(days) == line
    monkeypatch.setattr(settings, NAME, days)
    caplog.set_level(logging.INFO)

    async def start() -> None:
        async with lifespan(app):
            pass

    asyncio.run(start())
    lines = [
        r.getMessage()
        for r in caplog.records
        if r.getMessage().startswith("Data retention")
    ]
    assert lines == [line]


# --- the tick, on a database of its own ------------------------------------------


@contextmanager
def _statements(engine) -> Iterator[List[str]]:
    """The text of every statement sent through ``engine`` while open."""
    seen: List[str] = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        seen.append(statement)

    event.listen(engine, "before_cursor_execute", capture)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", capture)


def _counts(engine) -> Dict[str, int]:
    with engine.connect() as conn:
        return {
            table.name: conn.execute(
                text(f"SELECT count(*) FROM {SCHEMA}.{table.name}")
            ).scalar_one()
            for table in Base.metadata.sorted_tables
        }


def _scheduler(*, past_first_hour: bool = True) -> MetricsScheduler:
    scheduler = MetricsScheduler(interval_minutes=1)
    if past_first_hour:
        scheduler._built -= RETENTION_FIRST_HOUR_S + 1
    scheduler.is_running = True
    return scheduler


def _ticks(engine, tick, n: int = 1):
    """``n`` ticks through the run lock and the run record, on ``engine``."""

    async def main():
        return [
            await run_locked_tick(SCHEDULER_NAME, tick, engine=engine) for _ in range(n)
        ]

    return asyncio.run(main())


def _runs(engine) -> List[SchedulerRun]:
    with Session(engine) as s:
        return list(
            s.execute(select(SchedulerRun).order_by(SchedulerRun.started_at)).scalars()
        )


def _entries(engine) -> List[AuditLog]:
    with Session(engine) as s:
        return list(s.execute(select(AuditLog).order_by(AuditLog.timestamp)).scalars())


def _raise(*args, **kwargs):
    raise AssertionError("retention reached while the setting is unset")


@pytest.mark.regression
def test_unset_three_ticks_change_no_row_and_no_answer(db, monkeypatch):
    """Unset: the statements, results and run records of three ticks are those
    of the aggregation alone, and of a tick whose retention entries raise."""
    monkeypatch.setattr(settings, NAME, 0)
    world = World(db)
    now = _now()
    for n in range(2):
        due = world.experiment(updated_at=_due_at(now), key=f"due-{n}")
        world.assignments(due, 10)
        world.events(due, 10)
    before = _counts(db)
    assert (before["assignments"], before["events"]) == (20, 20)

    def body_alone():
        async def tick():
            return await run_in_worker(
                MetricsScheduler._aggregate_sync, label="metrics aggregation"
            )

        return tick

    # One tick first, so that no case pays for a connection's first use.
    _ticks(db, body_alone())
    texts, results = [], []
    for case in ("real", "raising", "alone"):
        scheduler = _scheduler()
        with monkeypatch.context() as patched:
            if case == "raising":
                patched.setattr(retention, "purge_ended_experiments", _raise)
                patched.setattr(retention, "_due", _raise)
            tick = body_alone() if case == "alone" else scheduler.aggregate_metrics
            with _statements(db) as seen:
                outcomes = _ticks(db, tick, 3)
        texts.append(seen)
        results.append([(o.status, o.result) for o in outcomes])

    assert texts[0] == texts[1] == texts[2]
    assert results[0] == results[1] == results[2]
    runs = _runs(db)
    assert len(runs) == 10
    assert {
        (r.status, r.items_processed, r.items_failed, repr(r.metadata_)) for r in runs
    } == {(runs[0].status, 0, 0, repr(runs[0].metadata_))}
    after = _counts(db)
    after["scheduler_runs"] -= 10
    assert after == before
    assert _entries(db) == []


def _due_world(engine, now, *, prefix: str = "u"):
    world = World(engine)
    due = [
        world.experiment(updated_at=_due_at(now), key=f"due-key-{uuid.uuid4().hex[:6]}")
        for _ in range(2)
    ]
    for experiment in due:
        world.assignments(experiment, 10, prefix=prefix)
        world.events(experiment, 10, prefix=prefix)
    kept = world.experiment(updated_at=_cutoff(now) + timedelta(hours=1))
    world.assignments(kept, 5)
    world.events(kept, 5)
    return world, due, kept


@pytest.mark.regression
def test_set_the_tick_deletes_the_due_rows_and_records_the_counts(
    db, monkeypatch, caplog
):
    monkeypatch.setattr(settings, NAME, DAYS)
    now = _now()
    world, due, kept = _due_world(db, now, prefix="needle-user-")
    caplog.set_level(logging.INFO)

    (outcome,) = _ticks(db, _scheduler().aggregate_metrics)

    assert [world.rows(e) for e in due] == [(0, 0), (0, 0)]
    assert world.rows(kept) == (5, 5)
    assert outcome.status == STATUS_SUCCESS
    retention_run = {
        "outcome": "complete",
        "complete": True,
        "experiments": 2,
        "deleted": {"assignments": 20, "events": 20},
    }
    assert outcome.result.metadata == {"retention": retention_run}
    (run,) = _runs(db)
    assert (run.status, run.metadata_) == ("success", {"retention": retention_run})
    entries = _entries(db)
    assert [e.action_type for e in entries] == [
        "retention_delete_started",
        "retention_deleted",
    ]
    # No user id or due experiment's key in a log line or an entry.
    needles = ["needle-user-", "due-key-"]
    messages = [r.getMessage() for r in caplog.records]
    values = [e.new_value or "" for e in entries]
    assert not [m for m in messages + values if any(n in m for n in needles)]


@pytest.mark.unit
def test_the_first_hour_is_3600_seconds():
    assert RETENTION_FIRST_HOUR_S == 3600


@pytest.mark.regression
def test_one_second_before_the_hour_ends_nothing_is_deleted(db, monkeypatch):
    """The scheduler's own monotonic clock, moved: 3,599 seconds after it was
    built nothing is deleted, at 3,600 seconds the run deletes."""
    monkeypatch.setattr(settings, NAME, DAYS)
    clock = {"now": 1000.0}
    monkeypatch.setattr(tick_module, "_monotonic", lambda: clock["now"])
    world, due, kept = _due_world(db, _now())
    scheduler = _scheduler(past_first_hour=False)
    assert scheduler._built == 1000.0

    clock["now"] = 1000.0 + RETENTION_FIRST_HOUR_S - 1
    with _statements(db) as seen:
        _ticks(db, scheduler.aggregate_metrics)
    assert [world.rows(e) for e in due] == [(10, 10), (10, 10)]
    assert not [
        s for s in seen if re.match(r"\s*DELETE FROM \S*(events|assignments)", s)
    ]
    assert _entries(db) == []

    clock["now"] = 1000.0 + RETENTION_FIRST_HOUR_S
    _ticks(db, scheduler.aggregate_metrics)
    assert [world.rows(e) for e in due] == [(0, 0), (0, 0)]
    assert world.rows(kept) == (5, 5)


@pytest.mark.regression
def test_nothing_is_deleted_in_the_first_hour_and_one_line_says_when(
    db, monkeypatch, caplog
):
    monkeypatch.setattr(settings, NAME, DAYS)
    built_at = _now().replace(second=30, microsecond=0)
    monkeypatch.setattr(tick_module, "_utcnow", lambda: built_at)
    now = _now()
    world, due, kept = _due_world(db, now)
    caplog.set_level(logging.INFO, logger=TICK_LOGGER)
    scheduler = _scheduler(past_first_hour=False)

    with _statements(db) as seen:
        outcomes = _ticks(db, scheduler.aggregate_metrics, 2)

    assert [world.rows(e) for e in due] == [(10, 10), (10, 10)]
    assert not [
        s for s in seen if re.match(r"\s*DELETE FROM \S*(events|assignments)", s)
    ]
    assert [o.result.metadata for o in outcomes] == [{}, {}]
    assert _entries(db) == []
    until = (built_at + timedelta(hours=1)).strftime("%H:%M")
    assert [r.getMessage() for r in caplog.records if r.name == TICK_LOGGER].count(
        f"Data retention: 2 ended experiments are due; nothing is deleted before "
        f"{until} UTC"
    ) == 1

    # An hour after the scheduler was built, the next tick deletes.
    scheduler._built -= RETENTION_FIRST_HOUR_S
    _ticks(db, scheduler.aggregate_metrics)
    assert [world.rows(e) for e in due] == [(0, 0), (0, 0)]
    assert world.rows(kept) == (5, 5)


@pytest.mark.regression
def test_after_a_complete_run_nothing_runs_until_the_next_midnight(db, monkeypatch):
    monkeypatch.setattr(settings, NAME, DAYS)
    now = _now()
    world, due, _ = _due_world(db, now)
    scheduler = _scheduler()

    _ticks(db, scheduler.aggregate_metrics)
    assert [world.rows(e) for e in due] == [(0, 0), (0, 0)]
    assert len(_entries(db)) == 2

    # A late event of a due experiment: due on arrival, deleted the next day.
    world.events(due[0], 1)
    with _statements(db) as seen:
        (outcome,) = _ticks(db, scheduler.aggregate_metrics)
    assert world.rows(due[0]) == (0, 1)
    assert outcome.result.metadata == {}
    assert not [s for s in seen if "events" in s and "DELETE" in s.upper()]
    assert len(_entries(db)) == 2

    midnight = datetime.combine(now.date() + timedelta(days=1), time(), timezone.utc)
    monkeypatch.setattr(tick_module, "_utcnow", lambda: midnight + timedelta(seconds=1))
    _ticks(db, scheduler.aggregate_metrics)
    assert world.rows(due[0]) == (0, 0)
    assert len(_entries(db)) == 4


@pytest.mark.unit
@pytest.mark.parametrize(
    "outcome, calls",
    [
        (retention.NOTHING_DUE, 1),
        (retention.HELD, 1),
        (retention.COMPLETE, 1),
        (retention.BLOCKED, 2),
        (retention.OUT_OF_BUDGET, 2),
        (retention.STOPPED, 2),
        (retention.FAILED, 2),
    ],
)
def test_only_a_complete_run_waits_for_the_next_midnight(monkeypatch, outcome, calls):
    monkeypatch.setattr(settings, NAME, DAYS)
    made = []

    def purge(days, *, keep_going):
        made.append((days, keep_going()))
        return retention.RetentionRun(outcome)

    monkeypatch.setattr(retention, "purge_ended_experiments", purge)
    scheduler = _scheduler()
    scheduler._aggregate_sync = lambda: {"items_processed": 0, "items_failed": 0}

    async def two_ticks():
        return [await scheduler.aggregate_metrics() for _ in range(2)]

    results = asyncio.run(two_ticks())
    # The run's own budget, 10 seconds: the tick passes none of its own.
    assert retention.BUDGET_S == 10.0
    assert made == [(DAYS, True)] * calls
    failed = 1 if outcome == retention.FAILED else 0
    assert results[0]["items_failed"] == failed
    assert results[0]["metadata"]["retention"]["outcome"] == outcome


@pytest.mark.regression
def test_stop_ends_a_run_after_its_current_chunk(db, monkeypatch, caplog):
    import threading

    monkeypatch.setattr(settings, NAME, DAYS)
    world = World(db)
    due = world.experiment(updated_at=_due_at(_now()))
    world.assignments(due, 2500)
    started, finish = threading.Event(), threading.Event()
    real = retention.delete_chunk
    chunks = {"n": 0}

    def first_chunk_waits(*args, **kwargs):
        chunks["n"] += 1
        if chunks["n"] == 1:
            started.set()
            finish.wait(60)  # a bound so that a failing test cannot hang a thread
        return real(*args, **kwargs)

    monkeypatch.setattr(retention, "delete_chunk", first_chunk_waits)
    caplog.set_level(logging.INFO)
    scheduler = _scheduler()

    async def main():
        tick = asyncio.create_task(scheduler.aggregate_metrics())
        try:
            assert await asyncio.to_thread(started.wait, 30), "the run never started"
            await scheduler.stop()
        finally:
            finish.set()
        return await tick

    result = asyncio.run(main())
    assert result["metadata"]["retention"]["outcome"] == retention.STOPPED
    assert result["metadata"]["retention"]["deleted"]["assignments"] == 1000
    assert world.count("assignments", due) == 1500
    assert chunks["n"] == 1
    assert (
        "Data retention stopped early (the API is shutting down); the next run "
        "continues"
    ) in [r.getMessage() for r in caplog.records]


@pytest.mark.regression
@pytest.mark.parametrize("failure", ["raises", "fails"])
def test_a_run_that_fails_is_not_a_successful_tick(db, monkeypatch, caplog, failure):
    monkeypatch.setattr(settings, NAME, DAYS)
    world = World(db)
    due = world.experiment(updated_at=_due_at(_now()))
    world.assignments(due, 3)
    if failure == "raises":

        def boom(days, *, keep_going):
            raise RuntimeError("boom")

        monkeypatch.setattr(retention, "purge_ended_experiments", boom)
    else:
        monkeypatch.setattr(retention, "_clocks_differ", lambda db, now: True)
    caplog.set_level(logging.INFO)

    (outcome,) = _ticks(db, _scheduler().aggregate_metrics)

    assert outcome.status != STATUS_SUCCESS
    assert (outcome.result.items_processed, outcome.result.items_failed) == (0, 1)
    assert outcome.result.metadata["retention"]["outcome"] == retention.FAILED
    (run,) = _runs(db)
    assert (run.status, run.items_failed) == ("failed", 1)
    assert world.count("assignments", due) == 3
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    expected = (
        "Data retention failed (RuntimeError)"
        if failure == "raises"
        else "Data retention did not run: the API's clock and the database's "
        "differ by more than 5 minutes"
    )
    assert expected in errors


# --- what is kept, and what readers see afterwards ---------------------------------


def test_events_that_name_no_experiment_are_kept(db):
    world = World(db)
    now = _now()
    due = world.experiment(updated_at=_due_at(now))
    world.events(due, 4)
    world.events(None, 3, created_at=now - timedelta(days=4000), prefix="untagged-")
    run = retention.purge_ended_experiments(DAYS, keep_going=lambda: True, now=now)
    assert run.outcome == retention.COMPLETE
    assert world.count("events", due) == 0
    with db.connect() as conn:
        untagged = conn.execute(
            text(f"SELECT count(*) FROM {SCHEMA}.events WHERE experiment_id IS NULL")
        ).scalar_one()
    assert untagged == 3


def _with_treatment_and_metric(engine, experiment) -> uuid.UUID:
    """A treatment variant and a primary conversion metric on ``purchase``."""
    from backend.app.models.experiment import Metric, MetricType, Variant

    with Session(engine) as s:
        treatment = Variant(
            experiment_id=experiment[0],
            name="treatment",
            is_control=False,
            traffic_allocation=50,
        )
        s.add(treatment)
        s.add(
            Metric(
                experiment_id=experiment[0],
                name="Purchase",
                event_name="purchase",
                metric_type=MetricType.CONVERSION,
                is_primary=True,
            )
        )
        s.commit()
        return treatment.id


@pytest.mark.regression
def test_once_its_rows_are_gone_the_results_show_no_users(db):
    from backend.app.services.analysis_service import AnalysisService

    world = World(db)
    now = _now()
    due = world.experiment(updated_at=_due_at(now))
    treatment = _with_treatment_and_metric(db, due)
    world.assignments(due, 30, prefix="c")
    world.assignments((due[0], treatment), 30, prefix="t")
    world.events(due, 5, prefix="c", created_at=now - timedelta(days=500))

    def summary():
        with Session(db) as s:
            return AnalysisService(s).get_experiment_results(due[0])["summary"]

    gone = (
        "No assignments are stored for this completed experiment: none were "
        "made, or they have been deleted."
    )
    before = summary()
    assert before["recommendation_reason"] != gone
    retention.purge_ended_experiments(DAYS, keep_going=lambda: True, now=now)
    after = summary()
    assert after["total_users"] == 0
    assert (after["recommendation"], after["recommendation_reason"]) == (
        "INCONCLUSIVE",
        gone,
    )


@pytest.mark.regression
def test_active_only_false_no_longer_lists_a_deleted_experiment(db):
    from backend.app.services.assignment_service import AssignmentService

    world = World(db)
    now = _now()
    due = world.experiment(updated_at=_due_at(now))
    kept = world.experiment(updated_at=_cutoff(now) + timedelta(days=1))
    for experiment in (due, kept):
        world.assignments(experiment, 1, prefix="listed-user-")
    user = "listed-user-000001"

    def listed():
        with Session(db) as s:
            return {
                str(a["experiment_id"])
                for a in AssignmentService(s).get_user_assignments(
                    user, active_only=False
                )
            }

    assert listed() == {str(due[0]), str(kept[0])}
    retention.purge_ended_experiments(DAYS, keep_going=lambda: True, now=now)
    assert listed() == {str(kept[0])}


@pytest.mark.unit
def test_a_misspelt_name_reads_as_off(monkeypatch):
    monkeypatch.delenv(NAME, raising=False)
    monkeypatch.setenv("EVENT_AND_ASSIGNMENT_RETENTION_DAY", "365")
    days = Settings().EVENT_AND_ASSIGNMENT_RETENTION_DAYS
    assert days == 0
    assert retention_start_line(days) == OFF_LINE


@pytest.mark.unit
def test_the_aws_cdk_app_and_installer_do_not_pass_it():
    """Helm takes it through api.extraEnv; the CDK app, and the installer
    that deploys it, name it nowhere."""
    roots = [
        REPO_ROOT / "infrastructure",
        REPO_ROOT / "modules" / "infrastructure",
        REPO_ROOT / "deploy" / "aws-installer",
    ]
    scanned, naming = 0, []
    for root in roots:
        if not root.is_dir():
            continue
        for path in root.rglob("*"):
            if not path.is_file() or "node_modules" in path.parts:
                continue
            scanned += 1
            if NAME in path.read_text(encoding="utf-8", errors="replace"):
                naming.append(path.relative_to(REPO_ROOT).as_posix())
    assert scanned > 50, "the scan read almost nothing: it is broken, not clean"
    assert naming == []
    (chart,) = sorted((REPO_ROOT / "charts").glob("*/values.yaml"))
    assert "extraEnv: []" in chart.read_text(encoding="utf-8")


# --- the listing the page gives ----------------------------------------------------

#: The SQL the Data Retention page gives to list what is due, word for word,
#: for 365 days (366 is N + 1). Every experiment it lists has its count of
#: assignments and events.
LISTING_SQL = """\
SELECT e.key, e.status, e.updated_at::date AS last_changed,
  (SELECT count(*) FROM experimentation.assignments a WHERE a.experiment_id = e.id) AS assignments,
  (SELECT count(*) FROM experimentation.events v WHERE v.experiment_id = e.id) AS events
FROM experimentation.experiments e
WHERE e.status IN ('COMPLETED', 'ARCHIVED')
  AND e.updated_at < (now() AT TIME ZONE 'UTC')::date - 366
ORDER BY e.updated_at;
"""


def _listed(engine) -> Dict[str, Any]:
    sql = LISTING_SQL.replace("experimentation.", f"{SCHEMA}.")
    with engine.connect() as conn:
        return {
            row.key: (row.assignments, row.events) for row in conn.execute(text(sql))
        }


def _utc_date(engine):
    with engine.connect() as conn:
        return conn.execute(
            text("SELECT (now() AT TIME ZONE 'UTC')::date")
        ).scalar_one()


@pytest.mark.regression
def test_the_pages_listing_lists_exactly_what_a_run_deletes(db):
    """At N, N + 1 and N + 2 days before today's 00:00 UTC, and one
    microsecond either side of the cut-off. With no hold, the listing and the
    run agree exactly, so the listing never shows less than a run deletes."""
    world = World(db)
    for attempt in range(2):
        today = _utc_date(db)
        midnight = datetime.combine(today, time())
        cutoff = midnight - timedelta(days=DAYS + 1)
        ages = {
            "n-days": (ExperimentStatus.ARCHIVED, midnight - timedelta(days=DAYS)),
            "n-plus-1-days": (
                ExperimentStatus.COMPLETED,
                midnight - timedelta(days=DAYS + 1, hours=-12),
            ),
            "at-the-cutoff": (ExperimentStatus.COMPLETED, cutoff),
            "just-before": (
                ExperimentStatus.COMPLETED,
                cutoff - timedelta(microseconds=1),
            ),
            "n-plus-2-days": (
                ExperimentStatus.ARCHIVED,
                midnight - timedelta(days=DAYS + 2, hours=-12),
            ),
            "running": (ExperimentStatus.ACTIVE, midnight - timedelta(days=4000)),
            "paused": (ExperimentStatus.PAUSED, midnight - timedelta(days=4000)),
        }
        tag = uuid.uuid4().hex[:6]
        made = {}
        for label, (status, updated_at) in ages.items():
            key = f"{label}-{tag}"
            made[key] = world.experiment(status, updated_at=updated_at, key=key)
            world.assignments(made[key], 2)
            world.events(made[key], 3)
        listed = {k: v for k, v in _listed(db).items() if k.endswith(tag)}
        # It ignores the holds: while a holdout is active a run deletes
        # nothing, and the listing is the same.
        holdout = world.holdout(active=True, activated_at=cutoff - timedelta(days=30))
        held = retention.purge_ended_experiments(
            DAYS, keep_going=lambda: True, now=_now()
        )
        assert held.outcome == retention.HELD
        assert {k: v for k, v in _listed(db).items() if k.endswith(tag)} == listed
        with db.begin() as conn:
            conn.execute(
                text(
                    f"UPDATE {SCHEMA}.global_holdouts SET is_active = false, "
                    "deactivated_at = :ended WHERE id = CAST(:h AS uuid)"
                ),
                {"ended": cutoff - timedelta(days=1), "h": str(holdout)},
            )
        retention.purge_ended_experiments(DAYS, keep_going=lambda: True, now=_now())
        deleted = {k for k, e in made.items() if world.rows(e) == (0, 0)}
        if _utc_date(db) == today:
            break
    assert set(listed) == deleted == {f"just-before-{tag}", f"n-plus-2-days-{tag}"}
    assert set(listed.values()) == {(2, 3)}
