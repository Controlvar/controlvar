"""``t2599_metric_kinds``, read without a database (#2599).

* Its id fits ``alembic_version.version_num`` (32 characters), its
  ``down_revision`` is the literal :data:`PARENT`, and the heads are exactly
  this revision and, in a full tree, the modules head.
* The migration adds the models' columns, word for word:
  ``experiments.activation_event_name`` and, on ``metrics`` and on
  ``library_metrics``, ``kind``, ``definition``, ``delay_hours`` and
  ``lookback_hours``; nullable, no default, no index, no foreign key; and the
  models' three checks on each of those two tables, validated (no ``NOT
  VALID``); and nothing else.
* The blocks: one for each table, in the order ``experiments``, ``metrics``,
  ``library_metrics``, each one ``ALTER TABLE`` straight between ``SET LOCAL
  lock_timeout`` at its bound (``500ms``, ``500ms``, ``250ms``) and the reset,
  with only what is absent; every catalog read comes before the first bound.
  The bounds are each written once, and their sum is the declared 1.25 s,
  0.53.0's entry. Downgrading, each column is dropped by name, only when
  present, under the same bounds in the same order.
* In both directions a lock timeout (55P03) or a deadlock (40P01) in any block
  becomes that direction's refusal for that table, naming the table, the
  columns and the bound; any other error is raised as it was.
* Offline mode is refused in both directions.
* The database tests of this revision are all collected and none is skipped.
"""

from __future__ import annotations

import ast
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from backend.app.models.experiment import Experiment, Metric
from backend.app.models.library_metric import LibraryMetric
from backend.tests.integration.database import tree_profiles
from backend.tests.unit.db.test_upgrade_lock_budget import _script, release
from backend.tests.unit.docs.test_documented_downgrade_targets import drops_a_column

pytestmark = [pytest.mark.unit, pytest.mark.regression]

REVISION = "t2599_metric_kinds"
#: The revision this one extends: one constant, so a re-point changes one
#: line here.
PARENT = "t2598_decision_criteria"
REPO_ROOT = Path(__file__).resolve().parents[4]
#: What a test schema is called while these tests import the models.
SCHEMA = Experiment.__table__.schema

EXPERIMENTS = "experiments"
METRICS = "metrics"
LIBRARY_METRICS = "library_metrics"
#: The order both directions take the tables in.
TABLES = (EXPERIMENTS, METRICS, LIBRARY_METRICS)
MODELS = {EXPERIMENTS: Experiment, METRICS: Metric, LIBRARY_METRICS: LibraryMetric}
METRIC_COLUMNS = ("kind", "definition", "delay_hours", "lookback_hours")
#: Each table's new columns, in the order the upgrade adds them.
COLUMNS = {
    EXPERIMENTS: ("activation_event_name",),
    METRICS: METRIC_COLUMNS,
    LIBRARY_METRICS: METRIC_COLUMNS,
}
#: Each table's new checks, in the order the upgrade adds them.
CHECKS = {
    EXPERIMENTS: (),
    METRICS: (
        "check_metric_delay",
        "check_metric_lookback",
        "check_metric_lookback_without_conversion_window",
    ),
    LIBRARY_METRICS: (
        "check_library_metric_delay",
        "check_library_metric_lookback",
        "check_library_metric_lookback_without_conversion_window",
    ),
}
#: Each table's bound.
BOUNDS = {EXPERIMENTS: "500ms", METRICS: "500ms", LIBRARY_METRICS: "250ms"}


def _path() -> Path:
    return Path(_script().get_revision(REVISION).path)


def _module():
    spec = importlib.util.spec_from_file_location("metric_kinds_revision", _path())
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # The models are built for the test schema; so is the revision here.
    module._SCHEMA = SCHEMA
    return module


def test_it_extends_its_parent_and_fits_the_version_table():
    revision = _script().get_revision(REVISION)
    # Kept literal on purpose. A re-point changes PARENT, the revision's
    # down_revision and docstring, every CORE_HEAD pin, NAMED_DOWNGRADES in
    # test_db_migrate_target_graph.py, 0.53.0's entry and order test in
    # test_upgrade_lock_budget.py, the sentences that give this revision's
    # down_revision (the migrations page, the rollback runbook, db-migrate.yml's
    # help text), the previous release's tree (metric_kinds_tree.py) and the
    # parent of test_metric_kinds_migration.py, together.
    assert revision.down_revision == PARENT
    assert revision.revision == REVISION
    assert len(revision.revision) == 18 <= 32


def test_the_heads_are_this_revision_and_in_a_full_tree_the_modules_head():
    expected = {REVISION}
    if (REPO_ROOT / "modules").is_dir():
        expected.add(tree_profiles.MODULES_HEAD)
    assert set(_script().get_heads()) == expected


class _Recorder:
    """Stands in for ``alembic.op``: records each call, in order. A catalog
    read is recorded as ``("read", table, name)``."""

    def __init__(self, as_sql: bool = False, fail=None) -> None:
        self.calls: list = []
        self._as_sql = as_sql
        #: ``(call name, table)`` -> the exception raised instead of
        #: recording it.
        self._fail = fail or {}

    def _record(self, name, *args, **kwargs):
        self.calls.append((name, args, kwargs))

    def get_context(self):
        return SimpleNamespace(as_sql=self._as_sql)

    def get_bind(self):
        return SimpleNamespace(execute=self._execute, dialect=postgresql.dialect())

    def _execute(self, clause, *a):
        statement = " ".join(str(clause).split())
        verb = statement.split(" ", 1)[0]
        if verb == "ALTER":
            for (call, table), failure in self._fail.items():
                if call == "ALTER" and f".{table} " in statement:
                    raise failure
        self._record(verb, statement)

    def drop_column(self, table, column, **kwargs):
        failure = self._fail.get(("drop_column", table))
        if failure is not None:
            raise failure
        self._record("drop_column", table, column, **kwargs)

    def names(self) -> list:
        return [name for name, _, _ in self.calls]

    def statements(self, *words) -> list:
        return [args[0] for name, args, _ in self.calls if name in words]

    def all(self, name) -> list:
        return [(args, kwargs) for n, args, kwargs in self.calls if n == name]


def _run(monkeypatch, recorder, direction, *, columns=(), checks=()):
    """Run *direction* with the ``(table, column)`` pairs in *columns* and the
    ``(table, check)`` pairs in *checks* there."""
    module = _module()
    monkeypatch.setattr(module, "op", recorder)

    def column_exists(table, column):
        recorder.calls.append(("read", (table, column), {}))
        return (table, column) in columns

    def check_exists(table, check):
        recorder.calls.append(("read", (table, check), {}))
        return (table, check) in checks

    monkeypatch.setattr(module, "_column_exists", column_exists)
    monkeypatch.setattr(module, "_check_exists", check_exists)
    getattr(module, direction)()
    return module


ALL_COLUMNS = tuple((t, c) for t in TABLES for c in COLUMNS[t])
ALL_CHECKS = tuple((t, c) for t in TABLES for c in CHECKS[t])


def _set(bound: str) -> str:
    return f"SET LOCAL lock_timeout = '{bound}'"


RESET = "SET LOCAL lock_timeout TO DEFAULT"


# ---------------------------------------------------------------------------
# The models' columns and checks
# ---------------------------------------------------------------------------
def _type(column) -> str:
    return " ".join(str(column.type.compile(dialect=postgresql.dialect())).split())


def _model_checks(table: str) -> dict:
    """*table*'s model checks that name a new column: name -> condition."""
    found = {}
    for constraint in MODELS[table].__table__.constraints:
        if isinstance(constraint, sa.CheckConstraint) and any(
            column in str(constraint.sqltext) for column in COLUMNS[table]
        ):
            found[constraint.name] = str(constraint.sqltext)
    return found


def _expected_alter(table: str) -> str:
    """The one ``ALTER TABLE`` for *table*, from the model."""
    model = MODELS[table].__table__
    clauses = [
        f"ADD COLUMN {column} {_type(model.columns[column])}"
        for column in COLUMNS[table]
    ]
    checks = _model_checks(table)
    clauses += [
        f"ADD CONSTRAINT {name} CHECK ({checks[name]})" for name in CHECKS[table]
    ]
    return f"ALTER TABLE {SCHEMA}.{table} {', '.join(clauses)}"


def test_the_models_columns_are_nullable_with_no_default_index_or_key():
    for table in TABLES:
        model = MODELS[table].__table__
        for name in COLUMNS[table]:
            column = model.columns[name]
            assert column.nullable is True, (table, name)
            assert column.server_default is None and column.default is None
            assert column.unique is None and not column.foreign_keys
            assert not column.index, (table, name)
        assert not [
            index
            for index in model.indexes
            if set(COLUMNS[table]) & {c.name for c in index.columns}
        ], table
    types = {
        (table, name): _type(MODELS[table].__table__.columns[name])
        for table, name in ALL_COLUMNS
    }
    assert types == {
        (EXPERIMENTS, "activation_event_name"): "VARCHAR(100)",
        **{
            (table, name): sql_type
            for table in (METRICS, LIBRARY_METRICS)
            for name, sql_type in zip(
                METRIC_COLUMNS, ("VARCHAR(20)", "JSONB", "INTEGER", "INTEGER")
            )
        },
    }


def test_the_models_checks_are_the_three_window_rules_on_each_table():
    """The window rules, on both tables, and no other check names a new
    column: 1 to 8760 hours for a delay and a lookback, and never a lookback
    with a conversion window. ``experiments`` gets none."""
    rules = [
        "delay_hours IS NULL OR delay_hours BETWEEN 1 AND 8760",
        "lookback_hours IS NULL OR lookback_hours BETWEEN 1 AND 8760",
        "lookback_hours IS NULL OR conversion_window_hours IS NULL",
    ]
    for table in TABLES:
        checks = _model_checks(table)
        expected = dict(zip(CHECKS[table], rules)) if CHECKS[table] else {}
        assert checks == expected, (table, checks)


def test_the_migration_adds_the_models_columns_and_checks_and_nothing_else(
    monkeypatch,
):
    recorder = _Recorder()
    module = _run(monkeypatch, recorder, "upgrade")
    statements = recorder.statements("SET", "ALTER")
    assert statements == [
        _set("500ms"),
        _expected_alter(EXPERIMENTS),
        RESET,
        _set("500ms"),
        _expected_alter(METRICS),
        RESET,
        _set("250ms"),
        _expected_alter(LIBRARY_METRICS),
        RESET,
    ]
    # Validated as added: no NOT VALID, no later VALIDATE step.
    assert not [s for s in statements if "NOT VALID" in s or "VALIDATE" in s]
    # The revision's own literals equal the models'.
    for table in (METRICS, LIBRARY_METRICS):
        assert dict(module._CHECKS[table]) == _model_checks(table)


# ---------------------------------------------------------------------------
# The bounds, and the order of the blocks
# ---------------------------------------------------------------------------
def test_the_bounds_and_the_declared_one_and_a_quarter_seconds():
    module = _module()
    assert module._BOUNDS == BOUNDS
    assert (
        module._EXPERIMENTS_LOCK_TIMEOUT,
        module._METRICS_LOCK_TIMEOUT,
        module._LIBRARY_METRICS_LOCK_TIMEOUT,
    ) == ("500ms", "500ms", "250ms")
    assert module._TABLES == TABLES
    assert release("0.53.0").declared[REVISION] == 1.25


def test_each_bound_lives_in_one_constant():
    """Nobody retypes one: each literal is written once, as its constant's
    value, which is no zero form, and the ``SET`` is built from the map."""
    source = _path().read_text(encoding="utf-8")
    assert source.count('"500ms"') == 2 and source.count('"250ms"') == 1
    assert source.count("lock_timeout = '") == 1
    assert "SET LOCAL lock_timeout = '{_BOUNDS[table]}'" in source
    tree = ast.parse(source)
    assigned = {
        target.id: node.value.value
        for node in tree.body
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
        for target in node.targets
        if isinstance(target, ast.Name) and target.id.endswith("_LOCK_TIMEOUT")
    }
    assert assigned == {
        "_EXPERIMENTS_LOCK_TIMEOUT": "500ms",
        "_METRICS_LOCK_TIMEOUT": "500ms",
        "_LIBRARY_METRICS_LOCK_TIMEOUT": "250ms",
    }


def test_every_catalog_read_comes_before_the_first_bound(monkeypatch):
    recorder = _Recorder()
    _run(monkeypatch, recorder, "upgrade")
    names = recorder.names()
    first_set = names.index("SET")
    assert "read" not in names[first_set:], names
    assert names[:first_set] == ["read"] * (len(ALL_COLUMNS) + len(ALL_CHECKS))


@pytest.mark.parametrize(
    "columns, checks, expected",
    [
        ((), (), list(TABLES)),
        (ALL_COLUMNS, ALL_CHECKS, []),
        (ALL_COLUMNS, (), [METRICS, LIBRARY_METRICS]),
        (
            tuple(c for c in ALL_COLUMNS if c[0] == EXPERIMENTS),
            (),
            [METRICS, LIBRARY_METRICS],
        ),
        (
            tuple(c for c in ALL_COLUMNS if c[0] != LIBRARY_METRICS),
            tuple(c for c in ALL_CHECKS if c[0] != LIBRARY_METRICS),
            [LIBRARY_METRICS],
        ),
        (((METRICS, "kind"), (LIBRARY_METRICS, "definition")), (), list(TABLES)),
    ],
    ids=[
        "nothing",
        "everything",
        "columns-only",
        "experiments-only",
        "but-library",
        "two",
    ],
)
def test_the_upgrade_adds_only_what_is_absent_one_alter_per_table(
    monkeypatch, columns, checks, expected
):
    recorder = _Recorder()
    _run(monkeypatch, recorder, "upgrade", columns=columns, checks=checks)
    altered = recorder.statements("ALTER")
    assert [s.split(" ")[2].split(".")[-1] for s in altered] == expected
    for statement in altered:
        table = statement.split(" ")[2].split(".")[-1]
        wanted = [
            f"ADD COLUMN {c} " for c in COLUMNS[table] if (table, c) not in columns
        ] + [f"ADD CONSTRAINT {k} " for k in CHECKS[table] if (table, k) not in checks]
        found = [part for part in wanted if part in statement]
        assert found == wanted, statement
        assert statement.count("ADD ") == len(wanted), statement
    # A block for each table altered, and none for a table with nothing to add.
    assert recorder.statements("SET") == [
        line for table in expected for line in (_set(BOUNDS[table]), RESET)
    ]


def test_the_downgrade_drops_every_column_by_name_in_the_same_order(monkeypatch):
    recorder = _Recorder()
    _run(monkeypatch, recorder, "downgrade", columns=ALL_COLUMNS)
    assert recorder.statements("SET") == [
        line for table in TABLES for line in (_set(BOUNDS[table]), RESET)
    ]
    assert recorder.all("drop_column") == [
        ((table, column), {"schema": SCHEMA})
        for table in TABLES
        for column in reversed(COLUMNS[table])
    ]
    calls = [n for n in recorder.names() if n != "read"]
    assert calls == [
        "SET",
        "drop_column",
        "SET",
        "SET",
        *["drop_column"] * 4,
        "SET",
        "SET",
        *["drop_column"] * 4,
        "SET",
    ]


@pytest.mark.parametrize(
    "columns",
    [(), ((METRICS, "kind"),), ((EXPERIMENTS, "activation_event_name"),)],
    ids=["none", "metrics-kind", "experiments-only"],
)
def test_the_downgrade_drops_only_what_is_there(monkeypatch, columns):
    recorder = _Recorder()
    _run(monkeypatch, recorder, "downgrade", columns=columns)
    dropped = [args for args, _ in recorder.all("drop_column")]
    assert dropped == list(columns)
    tables = [table for table, _ in columns]
    assert recorder.statements("SET") == [
        line for table in tables for line in (_set(BOUNDS[table]), RESET)
    ]


def test_the_documented_targets_reader_sees_the_downgrades_drop_column():
    """``test_documented_downgrade_targets.py`` holds every documented
    downgrade target that crosses this revision to saying what it drops, but
    only if it finds a ``drop_column`` call inside ``downgrade()`` itself."""
    assert drops_a_column(str(_path()))


# ---------------------------------------------------------------------------
# The lock refusals
# ---------------------------------------------------------------------------
def _operational_error(pgcode: str) -> sa.exc.OperationalError:
    return sa.exc.OperationalError("ALTER TABLE", {}, SimpleNamespace(pgcode=pgcode))


#: ``(direction, the call that fails)``: each direction's statements.
CALLS = {"upgrade": "ALTER", "downgrade": "drop_column"}


def _refusal(module, direction: str, table: str) -> str:
    if direction == "upgrade":
        return module._lock_refusal(table)
    return module._downgrade_lock_refusal(table)


@pytest.mark.parametrize("code", ["55P03", "40P01"])
@pytest.mark.parametrize("table", TABLES)
@pytest.mark.parametrize("direction", ["upgrade", "downgrade"])
def test_a_lock_timeout_or_a_deadlock_refuses_with_that_blocks_text(
    monkeypatch, direction, table, code
):
    recorder = _Recorder(fail={(CALLS[direction], table): _operational_error(code)})
    columns = ALL_COLUMNS if direction == "downgrade" else ()
    with pytest.raises(RuntimeError) as raised:
        _run(monkeypatch, recorder, direction, columns=columns)
    assert str(raised.value) == _refusal(_module(), direction, table)
    assert f"{SCHEMA}.{table} " in str(raised.value)
    assert f"bound is {BOUNDS[table]})" in str(raised.value)
    assert raised.value.__cause__ is None and raised.value.__suppress_context__
    # The blocks before it ran; the reset after the refused block never runs:
    # the run is rolled back.
    before = list(TABLES[: TABLES.index(table)])
    assert recorder.statements("SET") == [
        *(line for t in before for line in (_set(BOUNDS[t]), RESET)),
        _set(BOUNDS[table]),
    ]


@pytest.mark.parametrize("table", TABLES)
@pytest.mark.parametrize("direction", ["upgrade", "downgrade"])
def test_any_other_error_is_raised_as_it_was(monkeypatch, direction, table):
    error = _operational_error("57014")
    recorder = _Recorder(fail={(CALLS[direction], table): error})
    columns = ALL_COLUMNS if direction == "downgrade" else ()
    with pytest.raises(sa.exc.OperationalError) as raised:
        _run(monkeypatch, recorder, direction, columns=columns)
    assert raised.value is error


def test_one_code_set_serves_both_directions():
    module = _module()
    assert module._LOCK_REFUSED == ("55P03", "40P01")
    source = _path().read_text(encoding="utf-8")
    assert source.count('"55P03"') == 1 and source.count('"40P01"') == 1
    assert source.count("_pgcode(exc) in _LOCK_REFUSED") == 1


@pytest.mark.parametrize("table", TABLES)
def test_the_upgrade_refusal_names_what_it_must_and_nothing_false(table):
    message = _module()._lock_refusal(table)
    first, last = message.splitlines()
    assert first.startswith(f"Refusing to upgrade schema {SCHEMA}: ")
    assert REVISION in first and f"{SCHEMA}.{table} " in first
    assert f"(this step's bound is {BOUNDS[table]})" in first
    for column in COLUMNS[table]:
        assert column in first, column
    if CHECKS[table]:
        assert "and their checks" in first
    assert "Nothing was applied" in last
    assert "every revision of this upgrade was rolled back" in last
    assert last.endswith("Run the upgrade again.")
    # #238; and true for a deadlock as well as a timeout.
    assert "alembic_version" not in message
    assert "waited longer than" not in message


@pytest.mark.parametrize("table", TABLES)
def test_the_downgrade_lock_refusal_says_downgrade_and_nothing_false(table):
    message = _module()._downgrade_lock_refusal(table)
    first, last = message.splitlines()
    assert message.startswith(f"Refusing to downgrade schema {SCHEMA}: ")
    assert REVISION in first and f"{SCHEMA}.{table} " in first
    assert f"(this step's bound is {BOUNDS[table]})" in first
    for column in COLUMNS[table]:
        assert column in first, column
    assert "Nothing was changed" in last
    assert last.endswith("Run the downgrade again.")
    assert "Refusing to upgrade" not in message
    assert "alembic_version" not in message
    assert "waited longer than" not in message


@pytest.mark.parametrize("direction", ["upgrade", "downgrade"])
def test_offline_mode_is_refused(monkeypatch, direction):
    module = _module()
    recorder = _Recorder(as_sql=True)
    monkeypatch.setattr(module, "op", recorder)
    with pytest.raises(RuntimeError) as raised:
        getattr(module, direction)()
    assert str(raised.value) == module._OFFLINE_REFUSAL
    assert recorder.calls == []


def test_the_migration_imports_no_application_code():
    """A migration stays what it was the day it was written."""
    tree = ast.parse(_path().read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
    assert not [name for name in imported if name.startswith("backend")], imported


#: The database test files of this revision, and how many tests each defines.
DATABASE_TESTS = {
    "backend/tests/integration/database/test_metric_kinds_migration.py": 19,
}


@pytest.mark.parametrize("path", sorted(DATABASE_TESTS))
def test_the_database_tests_are_all_collected_and_none_is_skipped(path):
    source = (REPO_ROOT / path).read_text(encoding="utf-8")
    tree = ast.parse(source)
    tests = [
        node.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name.startswith("test_")
    ]
    assert len(tests) == DATABASE_TESTS[path], sorted(tests)
    for word in ("mark.skip", "skipif", "pytest.skip(", "importorskip", "mark.xfail"):
        assert word not in source, f"{path} has {word}"
