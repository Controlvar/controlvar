"""``t2598_decision_criteria``, read without a database (#2598).

* Its id fits ``alembic_version.version_num`` (32 characters), its
  ``down_revision`` is the literal :data:`PARENT`, and its only child is
  ``t2599_metric_kinds`` (#2599).
* The migration adds the model's two columns, ``experiments.decision_criteria``
  and ``experiments.decision_record``: ``jsonb``, nullable, no default, no
  check, no index, no foreign key; and nothing else.
* The bound: ``_LOCK_TIMEOUT`` is ``500ms``, written once and never a zero
  form, and it is the budget map's declared 0.5 s, 0.53.0's entry.
* Upgrading, the ``ALTER`` statements run straight between ``SET LOCAL
  lock_timeout`` and the reset, and only for the columns that are absent.
  Downgrading, each column is dropped by name under the same bound, only when
  present.
* In both directions a lock timeout (55P03) or a deadlock (40P01) becomes that
  direction's refusal, naming the table, both columns and the bound; any other
  error is raised as it was.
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

from backend.app.models.experiment import Experiment
from backend.tests.unit.db.test_upgrade_lock_budget import _script, release
from backend.tests.unit.docs.test_documented_downgrade_targets import drops_a_column

pytestmark = [pytest.mark.unit, pytest.mark.regression]

REVISION = "t2598_decision_criteria"
#: The revision this one extends: one constant, so a re-point changes one
#: line here.
PARENT = "t2213_metric_library"
REPO_ROOT = Path(__file__).resolve().parents[4]
#: What a test schema is called while these tests import the models.
SCHEMA = Experiment.__table__.schema
TABLE = "experiments"
CRITERIA = "decision_criteria"
RECORD = "decision_record"
COLUMNS = (CRITERIA, RECORD)


def _path() -> Path:
    return Path(_script().get_revision(REVISION).path)


def _module():
    spec = importlib.util.spec_from_file_location("decision_criteria_revision", _path())
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # The models are built for the test schema; so is the revision here.
    module._SCHEMA = SCHEMA
    return module


def test_it_extends_its_parent_and_fits_the_version_table():
    revision = _script().get_revision(REVISION)
    # Kept literal on purpose. A re-point changes PARENT, the revision's
    # down_revision and docstring, every CORE_HEAD pin, NAMED_DOWNGRADES in
    # test_db_migrate_target_graph.py, 0.53.0's entry in
    # test_upgrade_lock_budget.py, the sentences that give this revision's
    # down_revision (the migrations page, the rollback runbook, db-migrate.yml's
    # help text), the previous release's tree (decision_criteria_tree.py) and
    # the parent of test_decision_criteria_migration.py, together.
    assert revision.down_revision == PARENT
    assert revision.revision == REVISION
    assert len(revision.revision) == 23 <= 32


def test_this_revision_is_extended_by_t2599_metric_kinds_and_nothing_else():
    """``t2599_metric_kinds`` (#2599) is its only child, and the heads test is
    the core head's now (``test_metric_kinds_revision.py``)."""
    script = _script()
    children = [
        r.revision
        for r in script.walk_revisions()
        if r.down_revision == REVISION
        or (isinstance(r.down_revision, tuple) and REVISION in r.down_revision)
    ]
    assert children == ["t2599_metric_kinds"]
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

    def add_column(self, table, column, **kwargs):
        self._record("add_column", table, column, **kwargs)

    def drop_column(self, table, column, **kwargs):
        self._record("drop_column", table, column, **kwargs)

    def names(self) -> list:
        return [name for name, _, _ in self.calls]

    def statements(self, *words) -> list:
        return [args[0] for name, args, _ in self.calls if name in words]

    def all(self, name) -> list:
        return [(args, kwargs) for n, args, kwargs in self.calls if n == name]


def _run(monkeypatch, recorder, direction, *, present=()):
    """Run *direction* with the columns named in *present* there."""
    module = _module()
    monkeypatch.setattr(module, "op", recorder)
    monkeypatch.setattr(module, "_column_exists", lambda column: column in present)
    getattr(module, direction)()
    return module


SET = "SET LOCAL lock_timeout = '500ms'"
RESET = "SET LOCAL lock_timeout TO DEFAULT"


# ---------------------------------------------------------------------------
# The model's columns
# ---------------------------------------------------------------------------
def _type(column) -> str:
    return " ".join(str(column.type.compile(dialect=postgresql.dialect())).split())


def test_the_migration_adds_the_models_two_columns_and_nothing_else(monkeypatch):
    recorder = _Recorder()
    _run(monkeypatch, recorder, "upgrade")
    added = recorder.all("add_column")
    assert [column.name for (_, column), _ in added] == list(COLUMNS)
    for (table, column), kwargs in added:
        model = Experiment.__table__.columns[column.name]
        assert table == TABLE and kwargs == {"schema": SCHEMA}
        assert _type(column) == _type(model) == "JSONB"
        assert column.nullable is True and model.nullable is True
        for made in (column, model):
            assert made.server_default is None and made.default is None
            assert made.unique is None and not made.foreign_keys and not made.index
            assert not made.constraints
    # No check, no index and no data step: two ALTERs inside one bound.
    assert recorder.names() == ["SET", "add_column", "add_column", "SET"]
    table = Experiment.__table__
    assert not [i for i in table.indexes if set(COLUMNS) & {c.name for c in i.columns}]
    assert not [
        c
        for c in table.constraints
        if isinstance(c, sa.CheckConstraint)
        and any(name in str(c.sqltext) for name in COLUMNS)
    ]


# ---------------------------------------------------------------------------
# The bound, and the order of the block
# ---------------------------------------------------------------------------
def test_the_bound_is_half_a_second_and_the_declared_one():
    module = _module()
    assert module._LOCK_TIMEOUT == "500ms"
    assert release("0.53.0").declared[REVISION] == 0.5


def test_the_bound_lives_in_one_constant():
    """Nobody retypes it: the literal is written once, as the constant's value,
    which is no zero form, and the ``SET`` is built from the constant."""
    source = _path().read_text(encoding="utf-8")
    assert source.count('"500ms"') == 1
    assert source.count("lock_timeout = '") == 1
    assert "SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'" in source
    tree = ast.parse(source)
    (assigned,) = [
        node
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(
            isinstance(t, ast.Name) and t.id == "_LOCK_TIMEOUT" for t in node.targets
        )
    ]
    assert assigned.value.value == "500ms"


@pytest.mark.parametrize(
    "present, expected",
    [
        ((), [CRITERIA, RECORD]),
        ((CRITERIA,), [RECORD]),
        ((RECORD,), [CRITERIA]),
        (COLUMNS, []),
    ],
    ids=["neither", "criteria-only", "record-only", "both"],
)
def test_the_upgrade_adds_only_what_is_absent_inside_one_bound(
    monkeypatch, present, expected
):
    recorder = _Recorder()
    _run(monkeypatch, recorder, "upgrade", present=present)
    added = [column.name for (_, column), _ in recorder.all("add_column")]
    assert added == expected
    # No bound is set when nothing runs.
    calls = ["add_column"] * len(expected)
    assert recorder.names() == (["SET", *calls, "SET"] if expected else [])
    assert recorder.statements("SET") == ([SET, RESET] if expected else [])


def test_the_downgrade_drops_both_columns_by_name_inside_one_bound(monkeypatch):
    recorder = _Recorder()
    _run(monkeypatch, recorder, "downgrade", present=COLUMNS)
    assert recorder.names() == ["SET", "drop_column", "drop_column", "SET"]
    assert recorder.statements("SET") == [SET, RESET]
    assert recorder.all("drop_column") == [
        ((TABLE, RECORD), {"schema": SCHEMA}),
        ((TABLE, CRITERIA), {"schema": SCHEMA}),
    ]


@pytest.mark.parametrize(
    "present, expected",
    [((), []), ((CRITERIA,), [CRITERIA]), ((RECORD,), [RECORD])],
    ids=["neither", "criteria-only", "record-only"],
)
def test_the_downgrade_drops_only_what_is_there(monkeypatch, present, expected):
    recorder = _Recorder()
    _run(monkeypatch, recorder, "downgrade", present=present)
    dropped = [column for (_, column), _ in recorder.all("drop_column")]
    assert dropped == expected
    assert recorder.statements("SET") == ([SET, RESET] if expected else [])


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


#: ``(direction, the call that fails)``: each statement of each block.
BLOCKS = [("upgrade", "add_column"), ("downgrade", "drop_column")]


def _refusal(module, direction: str) -> str:
    if direction == "upgrade":
        return module._lock_refusal()
    return module._downgrade_lock_refusal()


@pytest.mark.parametrize("code", ["55P03", "40P01"])
@pytest.mark.parametrize("direction, call", BLOCKS)
def test_a_lock_timeout_or_a_deadlock_refuses_with_that_directions_text(
    monkeypatch, direction, call, code
):
    recorder = _Recorder(fail={call: _operational_error(code)})
    present = COLUMNS if direction == "downgrade" else ()
    with pytest.raises(RuntimeError) as raised:
        _run(monkeypatch, recorder, direction, present=present)
    assert str(raised.value) == _refusal(_module(), direction)
    assert f"{SCHEMA}.{TABLE} " in str(raised.value)
    assert raised.value.__cause__ is None and raised.value.__suppress_context__
    # The reset after a refused block never runs: the run is rolled back.
    assert recorder.statements("SET") == [SET]


@pytest.mark.parametrize("direction, call", BLOCKS)
def test_any_other_error_is_raised_as_it_was(monkeypatch, direction, call):
    error = _operational_error("57014")
    recorder = _Recorder(fail={call: error})
    present = COLUMNS if direction == "downgrade" else ()
    with pytest.raises(sa.exc.OperationalError) as raised:
        _run(monkeypatch, recorder, direction, present=present)
    assert raised.value is error


def test_one_code_set_serves_both_directions():
    module = _module()
    assert module._LOCK_REFUSED == ("55P03", "40P01")
    source = _path().read_text(encoding="utf-8")
    assert source.count('"55P03"') == 1 and source.count('"40P01"') == 1
    assert source.count("_pgcode(exc) in _LOCK_REFUSED") == 1


def test_the_upgrade_refusal_names_what_it_must_and_nothing_false():
    message = _module()._lock_refusal()
    first, last = message.splitlines()
    assert first.startswith(f"Refusing to upgrade schema {SCHEMA}: ")
    assert REVISION in first and f"{SCHEMA}.{TABLE} " in first and "500ms" in first
    assert f"to add the columns {CRITERIA} and {RECORD}" in first
    assert "Nothing was applied" in last
    assert "every revision of this upgrade was rolled back" in last
    assert last.endswith("Run the upgrade again.")
    # #238; and true for a deadlock as well as a timeout.
    assert "alembic_version" not in message
    assert "waited longer than" not in message


def test_the_downgrade_lock_refusal_says_downgrade_and_nothing_false():
    message = _module()._downgrade_lock_refusal()
    first, last = message.splitlines()
    assert message.startswith(f"Refusing to downgrade schema {SCHEMA}: ")
    assert REVISION in first and f"{SCHEMA}.{TABLE} " in first and "500ms" in first
    assert f"to drop the columns {RECORD} and {CRITERIA}" in first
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
    "backend/tests/integration/database/test_decision_criteria_migration.py": 17,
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
