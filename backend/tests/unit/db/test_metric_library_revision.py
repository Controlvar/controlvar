"""``t2213_metric_library``, read without a database (#2213).

* Its id fits ``alembic_version.version_num`` (32 characters), its
  ``down_revision`` is the literal :data:`PARENT`, and its only child is
  ``t2598_decision_criteria`` (#2598).
* The migration creates the model's table (``LibraryMetric``), word for word:
  its columns, its two checks, its primary key and its two indexes, the name
  index on ``lower(btrim(name))`` WHERE ``archived_at IS NULL``; and adds the
  model's ``metrics.library_metric_id``: ``uuid``, nullable, no foreign key,
  no index, no default.
* The type check's values are ``MetricType``'s; the window check is a metric's
  own.
* The bounds: ``250ms`` for the table, ``500ms`` for ``metrics``, each written
  once and never a zero form; their sum is the budget map's declared 0.75 s.
* Upgrading, the table block runs first and the ``ALTER`` on ``metrics`` last,
  each straight between its ``SET LOCAL lock_timeout`` and the reset, and only
  for what is absent. Downgrading, the column is dropped by name, then the
  table, each under its own bound, only when present.
* In both directions a lock timeout (55P03) or a deadlock (40P01) becomes that
  block's refusal, naming the table and the bound; any other error is raised
  as it was.
* Offline mode is refused in both directions.
* The database tests of this revision are all collected and none is skipped.
"""

from __future__ import annotations

import ast
import importlib.util
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from backend.app.models.experiment import Metric, MetricType
from backend.app.models.library_metric import LibraryMetric
from backend.tests.unit.db.test_upgrade_lock_budget import _script, release
from backend.tests.unit.docs.test_documented_downgrade_targets import drops_a_column

pytestmark = [pytest.mark.unit, pytest.mark.regression]

REVISION = "t2213_metric_library"
#: The revision this one extends: one constant, so a re-point changes one
#: line here.
PARENT = "t2217_alert_hooks"
REPO_ROOT = Path(__file__).resolve().parents[4]
#: What a test schema is called while these tests import the models.
SCHEMA = LibraryMetric.__table__.schema
TABLE = "library_metrics"
METRICS = "metrics"
COLUMN = "library_metric_id"
TYPE_CHECK = "check_library_metric_type"
WINDOW_CHECK = "check_library_metric_conversion_window"
NAME_INDEX = "uq_library_metrics_active_name"
CREATED_INDEX = f"ix_{SCHEMA}_{TABLE}_created_at"


def _path() -> Path:
    return Path(_script().get_revision(REVISION).path)


def _module():
    spec = importlib.util.spec_from_file_location("metric_library_revision", _path())
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # The models are built for the test schema; so is the revision here.
    module._SCHEMA = SCHEMA
    return module


def test_it_extends_its_parent_and_fits_the_version_table():
    revision = _script().get_revision(REVISION)
    # Kept literal on purpose. A re-point changes PARENT, the revision's
    # down_revision and docstring, every CORE_HEAD pin, NAMED_DOWNGRADES in
    # test_db_migrate_target_graph.py, 0.51.0's entry in
    # test_upgrade_lock_budget.py, the sentences that give this revision's
    # down_revision (the migrations page, the rollback runbook, db-migrate.yml's
    # help text), the previous release's tree (library_metric_tree.py) and the
    # parent of test_metric_library_migration.py, together.
    assert revision.down_revision == PARENT
    assert revision.revision == REVISION
    assert len(revision.revision) <= 32


def test_this_revision_is_extended_by_t2598_decision_criteria_and_nothing_else():
    """``t2598_decision_criteria`` (#2598) is its only child, and the heads
    test is the core head's now (``test_decision_criteria_revision.py``)."""
    script = _script()
    children = [
        r.revision
        for r in script.walk_revisions()
        if r.down_revision == REVISION
        or (isinstance(r.down_revision, tuple) and REVISION in r.down_revision)
    ]
    assert children == ["t2598_decision_criteria"]
    assert REVISION not in script.get_heads()


class _Recorder:
    """Stands in for ``alembic.op``: records each call, in order."""

    def __init__(self, as_sql: bool = False, fail=None) -> None:
        self.calls: list = []
        self._as_sql = as_sql
        #: call name -> the exception raised instead of recording it.
        self._fail = fail or {}

    def _record(self, name, *args, **kwargs):
        failure = self._fail.get(name)
        if failure is not None:
            raise failure
        self.calls.append((name, args, kwargs))

    def get_context(self):
        return SimpleNamespace(as_sql=self._as_sql)

    def get_bind(self):
        return SimpleNamespace(execute=self._execute)

    def _execute(self, clause, *a):
        statement = " ".join(str(clause).split())
        self._record(statement.split(" ", 1)[0], statement)

    def create_table(self, name, *elements, **kwargs):
        self._record("create_table", name, *elements, **kwargs)

    def create_index(self, name, table, columns, **kwargs):
        self._record("create_index", name, table, columns, **kwargs)

    def add_column(self, table, column, **kwargs):
        self._record("add_column", table, column, **kwargs)

    def drop_column(self, table, column, **kwargs):
        self._record("drop_column", table, column, **kwargs)

    def drop_table(self, name, **kwargs):
        self._record("drop_table", name, **kwargs)

    def names(self) -> list:
        return [name for name, _, _ in self.calls]

    def statements(self, *words) -> list:
        return [args[0] for name, args, _ in self.calls if name in words]

    def all(self, name) -> list:
        return [(args, kwargs) for n, args, kwargs in self.calls if n == name]


def _run(monkeypatch, recorder, direction, *, present=()):
    """Run *direction* with the objects named in *present* there: ``table``,
    ``created_index``, ``name_index`` and ``column``."""
    module = _module()
    monkeypatch.setattr(module, "op", recorder)

    def relation_exists(name, kind):
        known = {
            (TABLE, "r"): "table",
            (CREATED_INDEX, "i"): "created_index",
            (NAME_INDEX, "i"): "name_index",
        }
        return known[(name, kind)] in present

    monkeypatch.setattr(module, "_relation_exists", relation_exists)
    monkeypatch.setattr(module, "_column_exists", lambda: "column" in present)
    getattr(module, direction)()
    return module


EVERYTHING = ("table", "created_index", "name_index", "column")
SET_TABLE = "SET LOCAL lock_timeout = '250ms'"
SET_METRICS = "SET LOCAL lock_timeout = '500ms'"
RESET = "SET LOCAL lock_timeout TO DEFAULT"


# ---------------------------------------------------------------------------
# The model's table, indexes and column
# ---------------------------------------------------------------------------
def _ddl(element) -> str:
    return " ".join(str(element.compile(dialect=postgresql.dialect())).split())


def _type(column) -> str:
    return _ddl(column.type)


def _checks(table: sa.Table) -> dict:
    return {
        c.name: str(c.sqltext)
        for c in table.constraints
        if isinstance(c, sa.CheckConstraint)
    }


def _created(monkeypatch) -> sa.Table:
    """The table the revision's ``create_table`` describes."""
    recorder = _Recorder()
    _run(monkeypatch, recorder, "upgrade")
    ((name, *elements), kwargs) = recorder.all("create_table")[0]
    assert (name, kwargs) == (TABLE, {"schema": SCHEMA})
    return sa.Table(name, sa.MetaData(), *elements, schema=SCHEMA)


#: What ``t2599_metric_kinds`` (#2599) adds to the table afterwards: four
#: columns and three checks, which the model declares and this revision does
#: not create (``test_metric_kinds_revision.py`` holds those to the model).
LATER_COLUMNS = ("kind", "definition", "delay_hours", "lookback_hours")
LATER_CHECKS = {
    "check_library_metric_delay",
    "check_library_metric_lookback",
    "check_library_metric_lookback_without_conversion_window",
}


def test_the_migration_creates_the_models_table(monkeypatch):
    made = _created(monkeypatch)
    model = LibraryMetric.__table__
    columns = [c for c in model.columns if c.name not in LATER_COLUMNS]
    assert [c.name for c in model.columns if c.name in LATER_COLUMNS] == list(
        LATER_COLUMNS
    )
    assert list(made.columns.keys()) == [c.name for c in columns]
    for column in columns:
        theirs = made.columns[column.name]
        assert _type(theirs) == _type(column), column.name
        assert theirs.nullable == column.nullable, column.name
        assert theirs.server_default is None and column.server_default is None
        assert not theirs.foreign_keys and not column.foreign_keys, column.name
    assert [c.name for c in made.primary_key] == ["id"]
    assert [c.name for c in model.primary_key] == ["id"]
    # The model's check text, word for word, so a bootstrapped schema and an
    # upgraded one hold the same definition.
    model_checks = {
        name: text for name, text in _checks(model).items() if name not in LATER_CHECKS
    }
    assert _checks(made) == model_checks
    assert set(_checks(model)) == {TYPE_CHECK, WINDOW_CHECK} | LATER_CHECKS
    # References nothing, and no other named constraint.
    assert not made.foreign_key_constraints and not model.foreign_key_constraints
    named = {c.name for c in model.constraints if c.name}
    assert named == {TYPE_CHECK, WINDOW_CHECK} | LATER_CHECKS


def test_the_type_check_takes_metric_types_values_and_the_window_check_is_a_metrics():
    checks = _checks(LibraryMetric.__table__)
    values = ", ".join(f"'{t.value}'" for t in MetricType)
    assert checks[TYPE_CHECK] == f"metric_type IN ({values})"
    assert [t.value for t in MetricType] == [
        "conversion",
        "revenue",
        "count",
        "duration",
        "custom",
    ]
    (metric_window,) = [
        str(c.sqltext)
        for c in Metric.__table__.constraints
        if isinstance(c, sa.CheckConstraint)
        and c.name == "check_metric_conversion_window"
    ]
    assert checks[WINDOW_CHECK] == metric_window
    module = _module()
    assert (module._TYPE_CHECK_SQL, module._WINDOW_CHECK_SQL) == (
        checks[TYPE_CHECK],
        checks[WINDOW_CHECK],
    )


def test_the_migration_creates_the_models_two_indexes(monkeypatch):
    recorder = _Recorder()
    module = _run(monkeypatch, recorder, "upgrade")
    created = {args[0]: (args, kwargs) for args, kwargs in recorder.all("create_index")}
    model = {i.name: i for i in LibraryMetric.__table__.indexes}
    assert set(created) == set(model) == {CREATED_INDEX, NAME_INDEX}

    (_, table, columns), kwargs = created[CREATED_INDEX]
    assert (table, columns) == (TABLE, ["created_at"])
    assert kwargs == {"unique": False, "schema": SCHEMA}
    assert not model[CREATED_INDEX].unique
    assert [c.name for c in model[CREATED_INDEX].columns] == ["created_at"]

    (_, table, (expression,)), kwargs = created[NAME_INDEX]
    assert table == TABLE and kwargs["unique"] is True
    assert kwargs["schema"] == SCHEMA
    assert str(expression) == module._NAME_INDEX_EXPRESSION == "lower(btrim(name))"
    assert str(kwargs["postgresql_where"]) == module._NAME_INDEX_WHERE
    assert module._NAME_INDEX_WHERE == "archived_at IS NULL"
    index = model[NAME_INDEX]
    assert index.unique is True
    (model_expression,) = index.expressions
    rendered = _ddl(model_expression).replace(f"{SCHEMA}.", "")
    assert rendered == "lower(btrim(library_metrics.name))"
    assert str(index.dialect_options["postgresql"]["where"]) == "archived_at IS NULL"


def test_the_migration_adds_the_models_column(monkeypatch):
    recorder = _Recorder()
    _run(monkeypatch, recorder, "upgrade")
    ((table, column), kwargs) = recorder.all("add_column")[0]
    model = Metric.__table__.columns[COLUMN]
    assert table == METRICS and kwargs == {"schema": SCHEMA}
    assert column.name == COLUMN
    assert _type(column) == _type(model) == "UUID"
    assert column.nullable is True and model.nullable is True
    for made in (column, model):
        assert made.server_default is None and made.default is None
        assert made.unique is None and not made.foreign_keys and not made.index
    assert not [i for i in Metric.__table__.indexes if COLUMN in i.columns]


# ---------------------------------------------------------------------------
# The bounds, and the order of the blocks
# ---------------------------------------------------------------------------
def _seconds(bound: str) -> float:
    assert bound.endswith("ms") and bound[:-2].isdigit(), bound
    return int(bound[:-2]) / 1000


def test_the_bounds_sum_to_the_declared_three_quarters_of_a_second():
    module = _module()
    assert module._TABLE_LOCK_TIMEOUT == "250ms"
    assert module._METRICS_LOCK_TIMEOUT == "500ms"
    total = _seconds(module._TABLE_LOCK_TIMEOUT) + _seconds(
        module._METRICS_LOCK_TIMEOUT
    )
    assert total == release("0.51.0").declared[REVISION] == 0.75


def test_each_bound_lives_in_one_constant():
    """Nobody retypes them: each literal is written once, as its constant's
    value, which is no zero form, and the ``SET`` is built from the constants."""
    source = _path().read_text(encoding="utf-8")
    assert source.count('"250ms"') == 1 and source.count('"500ms"') == 1
    assert source.count("lock_timeout = '") == 1
    assert "SET LOCAL lock_timeout = '{_BOUNDS[table]}'" in source
    tree = ast.parse(source)
    values = {
        target.id: node.value.value
        for node in tree.body
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    assert values["_TABLE_LOCK_TIMEOUT"] == "250ms"
    assert values["_METRICS_LOCK_TIMEOUT"] == "500ms"


def test_the_upgrade_creates_the_table_first_and_alters_metrics_last(monkeypatch):
    recorder = _Recorder()
    _run(monkeypatch, recorder, "upgrade")
    assert recorder.names() == [
        "SET",
        "create_table",
        "create_index",
        "create_index",
        "SET",
        "SET",
        "add_column",
        "SET",
    ]
    assert recorder.statements("SET") == [SET_TABLE, RESET, SET_METRICS, RESET]


@pytest.mark.parametrize(
    "present, expected",
    [
        ((), ["create_table", "create_index", "create_index", "add_column"]),
        (("table",), ["create_index", "create_index", "add_column"]),
        (("table", "created_index", "name_index"), ["add_column"]),
        (("column",), ["create_table", "create_index", "create_index"]),
        (("table", "created_index", "column"), ["create_index"]),
        (EVERYTHING, []),
    ],
    ids=[
        "nothing",
        "the-table",
        "the-table-and-indexes",
        "the-column",
        "all-but-the-name-index",
        "everything",
    ],
)
def test_the_upgrade_makes_only_what_is_absent_each_inside_its_bound(
    monkeypatch, present, expected
):
    recorder = _Recorder()
    _run(monkeypatch, recorder, "upgrade", present=present)
    assert [n for n in recorder.names() if n != "SET"] == expected
    sets = []
    if any(n != "add_column" for n in expected):
        sets += [SET_TABLE, RESET]
    if "add_column" in expected:
        sets += [SET_METRICS, RESET]
    # No bound is set for a block with nothing to run.
    assert recorder.statements("SET") == sets


def test_the_downgrade_drops_the_column_then_the_table_by_name(monkeypatch):
    recorder = _Recorder()
    _run(monkeypatch, recorder, "downgrade", present=EVERYTHING)
    assert recorder.names() == ["SET", "drop_column", "SET", "SET", "drop_table", "SET"]
    assert recorder.statements("SET") == [SET_METRICS, RESET, SET_TABLE, RESET]
    assert recorder.all("drop_column") == [((METRICS, COLUMN), {"schema": SCHEMA})]
    assert recorder.all("drop_table") == [((TABLE,), {"schema": SCHEMA})]


@pytest.mark.parametrize(
    "present, expected",
    [
        ((), []),
        (("column",), ["drop_column"]),
        (("table", "created_index", "name_index"), ["drop_table"]),
    ],
    ids=["nothing", "the-column-only", "the-table-only"],
)
def test_the_downgrade_drops_only_what_is_there(monkeypatch, present, expected):
    recorder = _Recorder()
    _run(monkeypatch, recorder, "downgrade", present=present)
    assert [n for n in recorder.names() if n != "SET"] == expected


def test_the_documented_targets_reader_sees_the_downgrades_drop_column():
    """``test_documented_downgrade_targets.py`` holds every documented
    downgrade target that crosses this revision to saying what it drops, but
    only if it finds a ``drop_column`` call inside ``downgrade()`` itself. It
    does not read ``drop_table``: ``test_metric_library_downgrade_docs.py``
    holds the documents to naming the table."""
    assert drops_a_column(str(_path()))


# ---------------------------------------------------------------------------
# The lock refusals
# ---------------------------------------------------------------------------
def _operational_error(pgcode: str) -> sa.exc.OperationalError:
    return sa.exc.OperationalError("DDL", {}, SimpleNamespace(pgcode=pgcode))


#: ``(direction, the call that fails, the table its block waits for)``: each
#: statement of each block.
BLOCKS = [
    ("upgrade", "create_table", TABLE),
    ("upgrade", "create_index", TABLE),
    ("upgrade", "add_column", METRICS),
    ("downgrade", "drop_column", METRICS),
    ("downgrade", "drop_table", TABLE),
]
BOUNDS = {TABLE: "250ms", METRICS: "500ms"}


def _names(message: str, table: str) -> bool:
    """Whether *message* names ``<schema>.<table>`` as a whole name."""
    return re.search(rf"\b{re.escape(SCHEMA)}\.{table}\b", message) is not None


def _refusal(module, direction: str, table: str) -> str:
    if direction == "upgrade":
        return module._lock_refusal(table)
    return module._downgrade_lock_refusal(table)


@pytest.mark.parametrize("code", ["55P03", "40P01"])
@pytest.mark.parametrize("direction, call, table", BLOCKS)
def test_a_lock_timeout_or_a_deadlock_refuses_with_that_blocks_text(
    monkeypatch, direction, call, table, code
):
    recorder = _Recorder(fail={call: _operational_error(code)})
    present = EVERYTHING if direction == "downgrade" else ()
    with pytest.raises(RuntimeError) as raised:
        _run(monkeypatch, recorder, direction, present=present)
    message = str(raised.value)
    assert message == _refusal(_module(), direction, table)
    assert _names(message, table) and BOUNDS[table] in message
    assert raised.value.__cause__ is None and raised.value.__suppress_context__
    # The reset after a refused block never runs: the run is rolled back.
    assert recorder.statements("SET")[-1] != RESET


@pytest.mark.parametrize("direction, call, table", BLOCKS)
def test_any_other_error_is_raised_as_it_was(monkeypatch, direction, call, table):
    error = _operational_error("57014")
    recorder = _Recorder(fail={call: error})
    present = EVERYTHING if direction == "downgrade" else ()
    with pytest.raises(sa.exc.OperationalError) as raised:
        _run(monkeypatch, recorder, direction, present=present)
    assert raised.value is error


def test_one_code_set_serves_every_block():
    module = _module()
    assert module._LOCK_REFUSED == ("55P03", "40P01")
    source = _path().read_text(encoding="utf-8")
    assert source.count('"55P03"') == 1 and source.count('"40P01"') == 1
    assert source.count("_pgcode(exc) in _LOCK_REFUSED") == 1


@pytest.mark.parametrize("table", [TABLE, METRICS])
def test_the_upgrade_refusals_name_what_they_must_and_nothing_false(table):
    message = _module()._lock_refusal(table)
    first, last = message.splitlines()
    assert first.startswith(f"Refusing to upgrade schema {SCHEMA}: ")
    assert REVISION in first and _names(first, table)
    assert f"this step's bound is {BOUNDS[table]}" in first
    if table == METRICS:
        assert f"to add the column {COLUMN}" in first
    assert "Nothing was applied" in last
    assert "every revision of this upgrade was rolled back" in last
    assert last.endswith("Run the upgrade again.")
    # #238; and true for a deadlock as well as a timeout.
    assert "alembic_version" not in message
    assert "waited longer than" not in message


@pytest.mark.parametrize("table", [TABLE, METRICS])
def test_the_downgrade_refusals_say_downgrade_and_nothing_false(table):
    message = _module()._downgrade_lock_refusal(table)
    first, last = message.splitlines()
    assert message.startswith(f"Refusing to downgrade schema {SCHEMA}: ")
    assert REVISION in first and _names(first, table)
    assert f"this step's bound is {BOUNDS[table]}" in first
    if table == METRICS:
        assert f"to drop the column {COLUMN}" in first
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


#: The database test files of this revision, and how many tests each defines.
DATABASE_TESTS = {
    "backend/tests/integration/database/test_metric_library_migration.py": 18,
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
