"""Deleting ended experiments' rows by age: the rules that need no database.

The run itself is pinned on a database by
``backend/tests/integration/database/test_experiment_retention.py``; nothing
in the application calls it yet (``test_documented_limits.py`` pins that).
"""

from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from sqlalchemy.dialects import postgresql

from backend.app.core.database_config import get_schema_name
from backend.app.schemas.variance_reduction import VarianceReductionConfig
from backend.app.services import experiment_retention as retention

pytestmark = [pytest.mark.unit, pytest.mark.regression]

ROOT = Path(__file__).resolve().parents[4]


def test_a_run_ends_one_of_seven_ways_and_three_are_complete():
    assert retention.OUTCOMES == (
        "nothing_due",
        "held",
        "complete",
        "blocked",
        "out_of_budget",
        "stopped",
        "failed",
    )
    assert retention.COMPLETE_OUTCOMES == {"nothing_due", "held", "complete"}
    assert [retention.RetentionRun(o).complete for o in retention.OUTCOMES] == [
        True,
        True,
        True,
        False,
        False,
        False,
        False,
    ]


@pytest.mark.parametrize("days", [89, 3651, 0, -1, True, 90.0, "365", None])
def test_days_outside_90_to_3650_are_refused_before_anything_runs(monkeypatch, days):
    opened = MagicMock(side_effect=AssertionError("a session was opened"))
    monkeypatch.setattr(retention, "SessionLocal", opened)
    with pytest.raises(ValueError, match="from 90 to 3650"):
        retention.purge_ended_experiments(days, keep_going=lambda: True)
    opened.assert_not_called()


@pytest.mark.parametrize("days", [90, 3650])
def test_90_and_3650_days_are_accepted(monkeypatch, days):
    """Accepted: the run opens its session (here one that fails, so the run
    ends ``failed`` and deletes nothing)."""
    session = MagicMock()
    session.execute.side_effect = RuntimeError("no database here")
    monkeypatch.setattr(retention, "SessionLocal", lambda: session)
    run = retention.purge_ended_experiments(days, keep_going=lambda: True)
    assert (run.outcome, run.complete) == (retention.FAILED, False)
    session.close.assert_called_once_with()


@pytest.mark.parametrize(
    "now",
    [
        datetime(2026, 12, 9, 3, 0, tzinfo=timezone.utc),
        datetime(2026, 12, 9, 23, 59, 59, 999999, tzinfo=timezone.utc),
        datetime(2026, 12, 8, 20, 0, tzinfo=timezone(timedelta(hours=-8))),
        datetime(2026, 12, 9, 3, 0),
    ],
)
def test_the_cutoff_is_midnight_utc_days_plus_one_before_today(now):
    assert retention.cutoff_for(365, now) == datetime(2025, 12, 8)


def test_the_cuped_hold_reaches_past_the_longest_lookback_a_config_accepts():
    """CUPED reads ``covariate_lookback_days`` (at most the schema's ``le``)
    before each assignment, and no assignment is earlier than a day before
    ``LEAST(created_at, start_date)``."""
    (bound,) = [
        m.le
        for m in VarianceReductionConfig.model_fields[
            "covariate_lookback_days"
        ].metadata
        if hasattr(m, "le")
    ]
    assert retention.CUPED_FLOOR >= timedelta(days=bound + 1)


def _callers(name: str) -> set:
    """``(file, function)`` of every reference to ``name`` in the
    application code, imports and its own ``def`` aside."""
    found = set()
    roots = [ROOT / "backend" / "app", ROOT / "modules" / "backend" / "app"]
    for root in roots:
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*.py")):
            rel = path.relative_to(ROOT).as_posix()
            tree = ast.parse(path.read_text(encoding="utf-8"))
            stack: list = []

            class V(ast.NodeVisitor):
                def visit_FunctionDef(self, node):
                    stack.append(node.name)
                    self.generic_visit(node)
                    stack.pop()

                visit_AsyncFunctionDef = visit_ClassDef = visit_FunctionDef

                def visit_Name(self, node):
                    if node.id == name:
                        found.add((rel, ".".join(stack) or "<module>"))

                def visit_Attribute(self, node):
                    if node.attr == name:
                        found.add((rel, ".".join(stack) or "<module>"))
                    self.generic_visit(node)

            V().visit(tree)
    return found


def test_the_one_reader_of_history_before_assignment_is_the_cuped_results():
    """The CUPED hold keeps what ``covariate_history`` can read: a user's
    events of the covariate's name, with their values, before an assignment,
    whatever experiment they are tagged with. A second reader of history
    before assignment (another results view) must be checked against the
    hold before it is added here. ``covariate_user_ids`` reads through
    ``covariate_history`` and nothing in the application calls it."""
    assert _callers("covariate_history") == {
        ("backend/app/api/v1/endpoints/results.py", "_cuped_rows"),
        ("backend/app/services/event_matching.py", "covariate_user_ids"),
    }
    assert _callers("covariate_user_ids") == set()


def _sql(statement) -> str:
    """The statement's SQL on one line, with the schema name left out."""
    sql = str(statement.compile(dialect=postgresql.dialect()))
    return " ".join(sql.replace(f"{get_schema_name()}.", "").split())


@pytest.mark.parametrize(
    "name",
    ["ASSIGNMENTS_CHUNK", "EVENTS_CHUNK", "ASSIGNMENTS_LEFT", "EVENTS_LEFT"],
)
def test_each_statement_names_its_experiment_by_the_row_comparison(name):
    """``experiment_id = :e`` positions at the experiment's first index entry
    whatever the cursor, so each chunk would cost more the further it goes."""
    sql = _sql(getattr(retention, name))
    table = "assignments" if name.startswith("ASSIGNMENTS") else "events"
    column = "user_id" if table == "assignments" else "created_at"
    assert f"({table}.experiment_id, {table}.{column}) >= (" in sql
    assert f"{table}.experiment_id <= %(e)s" in sql
    assert f"{table}.experiment_id = " not in sql
    assert f"ORDER BY {table}.experiment_id, {table}.{column}" in sql


@pytest.mark.parametrize("name", ["ASSIGNMENTS_CHUNK", "EVENTS_CHUNK"])
def test_a_chunk_skips_rows_another_transaction_holds(name):
    sql = _sql(getattr(retention, name))
    table = "assignments" if name.startswith("ASSIGNMENTS") else "events"
    assert sql.startswith(f"DELETE FROM {table} WHERE {table}.id IN (SELECT ")
    assert " LIMIT %(param_1)s FOR UPDATE SKIP LOCKED) RETURNING " in sql
