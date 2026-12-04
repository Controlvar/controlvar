"""``t2014_flag_prerequisites``, read without a database (#2014).

* Its id fits ``alembic_version.version_num`` (32 characters), its
  ``down_revision`` is the literal ``t2013_flag_approvals``, and its only
  child is ``t1932_experiment_coverage`` (#1932).
* The migration creates the model's table (columns, types, lengths,
  nullability, the named checks, the unique constraint, the foreign keys with
  their ``ON DELETE``, and the indexes), and the requirement check lists
  exactly the model's values.
* The bound: ``_LOCK_TIMEOUT`` is ``500ms``, written once and never a zero
  form; one upgrade block makes the budget map's declared 0.5 s.
* The upgrade is one block between ``SET LOCAL lock_timeout`` and the reset.
  The downgrade is one block too: it locks ``feature_flags`` and then the
  table, reads the flags that require another, and drops the table only when
  there are none; otherwise it refuses, naming at most ten of them, and drops
  nothing.
* In both directions a lock timeout (55P03) or a deadlock (40P01) becomes that
  direction's refusal; any other error is raised as it was.
* Offline mode is refused in both directions.
* Each step runs only when its object is absent (upgrade) or present
  (downgrade).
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

from backend.app.models import flag_prerequisite
from backend.app.models.flag_prerequisite import FlagPrerequisite
from backend.tests.unit.db.test_upgrade_lock_budget import _script, release

pytestmark = [pytest.mark.unit, pytest.mark.regression]

REVISION = "t2014_flag_prerequisites"
REPO_ROOT = Path(__file__).resolve().parents[4]
#: What a test schema is called while these tests import the models.
SCHEMA = FlagPrerequisite.__table__.schema

TABLE = "flag_prerequisites"
FLAGS = "feature_flags"


def _path() -> Path:
    return Path(_script().get_revision(REVISION).path)


def _module():
    spec = importlib.util.spec_from_file_location("flag_prerequisites_rev", _path())
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # The models are built for the test schema; so is the revision here.
    module._SCHEMA = SCHEMA
    module._CREATED_INDEX = f"ix_{SCHEMA}_{TABLE}_created_at"
    return module


def test_it_extends_t2013_flag_approvals_and_fits_the_version_table():
    revision = _script().get_revision(REVISION)
    # Kept literal on purpose. A re-point changes this line, every CORE_HEAD
    # pin, the NAMED_DOWNGRADES lists in test_db_migrate_target_graph.py, the
    # sentences that give this revision's down_revision (the migrations page,
    # the rollback runbook, db-migrate.yml's help text) and the migration's own
    # docstring, together.
    assert revision.down_revision == "t2013_flag_approvals"
    assert revision.revision == REVISION
    assert len(revision.revision) <= 32


def test_this_revision_is_extended_by_t1932_experiment_coverage_and_nothing_else():
    """``t1932_experiment_coverage`` (#1932) is its only child, and the heads
    test is the core head's now (``test_experiment_coverage_revision.py``)."""
    script = _script()
    children = [
        r.revision
        for r in script.walk_revisions()
        if r.down_revision == REVISION
        or (isinstance(r.down_revision, tuple) and REVISION in r.down_revision)
    ]
    assert children == ["t1932_experiment_coverage"]
    assert REVISION not in script.get_heads()


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return list(self._rows)

    def first(self):
        return self._rows[0] if self._rows else None


class _Recorder:
    """Stands in for ``alembic.op``: records each call, in order. A LOCK or a
    SELECT is recorded under its first word."""

    def __init__(self, as_sql: bool = False, flags=(), total=None) -> None:
        self.calls: list = []
        self._as_sql = as_sql
        #: What the read of the flags that require another answers.
        total = len(flags) if total is None else total
        self._rows = [SimpleNamespace(key=key, total=total) for key in flags]

    def _record(self, name, *args, **kwargs):
        self.calls.append((name, args, kwargs))

    def get_context(self):
        return SimpleNamespace(as_sql=self._as_sql)

    def get_bind(self):
        return SimpleNamespace(execute=self._execute, dialect=postgresql.dialect())

    def _execute(self, clause, *a):
        statement = " ".join(str(clause).split())
        word = statement.split(" ", 1)[0]
        self._record(word if word in ("LOCK", "SELECT") else "execute", statement)
        return _Result(self._rows if word == "SELECT" else [])

    def create_table(self, name, *items, **kwargs):
        self._record("create_table", name, *items, **kwargs)

    def create_index(self, name, table, columns, **kwargs):
        self._record("create_index", name, table, columns, **kwargs)

    def drop_table(self, name, **kwargs):
        self._record("drop_table", name, **kwargs)

    def names(self) -> list:
        return [name for name, _, _ in self.calls]

    def statements(self, *words) -> list:
        return [args[0] for name, args, _ in self.calls if name in words]


def _run(monkeypatch, recorder: _Recorder, direction: str, present: bool):
    """Run *direction* with every existence check answering *present*."""
    module = _module()
    monkeypatch.setattr(module, "op", recorder)
    monkeypatch.setattr(module, "_relation_exists", lambda *a: present)
    getattr(module, direction)()
    return module


def _default_sql(column):
    default = column.server_default
    return None if default is None else str(getattr(default, "arg", default))


def _checks(table) -> set:
    return {
        (c.name, str(c.sqltext))
        for c in table.constraints
        if isinstance(c, sa.CheckConstraint)
    }


def _uniques(table) -> set:
    return {
        (c.name, tuple(col.name for col in c.columns))
        for c in table.constraints
        if isinstance(c, sa.UniqueConstraint)
    }


def _foreign_keys(table) -> set:
    return {
        (fk.parent.name, fk.target_fullname, fk.ondelete) for fk in table.foreign_keys
    }


# ---------------------------------------------------------------------------
# The model's table
# ---------------------------------------------------------------------------
#: The table's columns, in the model's order (its own, then BaseModel's).
COLUMNS = [
    "feature_flag_id",
    "prerequisite_flag_id",
    "requirement",
    "required_value",
    "id",
    "created_at",
    "updated_at",
]
CHECKS = {
    ("check_flag_prerequisite_requirement", "requirement IN ('on', 'value')"),
    (
        "check_flag_prerequisite_value",
        "(requirement = 'value') = (required_value IS NOT NULL)",
    ),
    ("check_flag_prerequisite_not_itself", "feature_flag_id <> prerequisite_flag_id"),
}
FOREIGN_KEYS = {
    ("feature_flag_id", f"{SCHEMA}.feature_flags.id", "CASCADE"),
    ("prerequisite_flag_id", f"{SCHEMA}.feature_flags.id", "RESTRICT"),
}


def test_the_migration_creates_the_models_table(monkeypatch):
    recorder = _Recorder()
    _run(monkeypatch, recorder, "upgrade", present=False)
    ((name, *items), kwargs) = [
        (args, kwargs) for n, args, kwargs in recorder.calls if n == "create_table"
    ][0]
    model = FlagPrerequisite.__table__
    assert name == model.name == TABLE
    made = sa.Table(name, sa.MetaData(), *items, schema=kwargs["schema"])
    assert made.schema == model.schema == SCHEMA
    assert list(made.columns.keys()) == list(model.columns.keys()) == COLUMNS
    for column in model.columns:
        created = made.columns[column.name]
        assert type(created.type).__name__ == type(column.type).__name__, column.name
        assert getattr(created.type, "length", None) == getattr(
            column.type, "length", None
        ), column.name
        assert created.nullable == column.nullable, column.name
        assert _default_sql(created) == _default_sql(column) is None, column.name
    assert list(made.primary_key.columns.keys()) == ["id"]
    assert _checks(made) == _checks(model) == CHECKS
    assert _foreign_keys(made) == _foreign_keys(model) == FOREIGN_KEYS
    assert (
        _uniques(made)
        == _uniques(model)
        == {("uq_flag_prerequisite", ("feature_flag_id", "prerequisite_flag_id"))}
    )


def test_the_migration_creates_the_models_indexes(monkeypatch):
    recorder = _Recorder()
    _run(monkeypatch, recorder, "upgrade", present=False)
    made = {
        args[0]: (args[1], args[2], bool(kwargs.get("unique")), kwargs["schema"])
        for name, args, kwargs in recorder.calls
        if name == "create_index"
    }
    expected = {
        index.name: (TABLE, [c.name for c in index.columns], bool(index.unique), SCHEMA)
        for index in FlagPrerequisite.__table__.indexes
    }
    assert (
        made
        == expected
        == {
            f"ix_{SCHEMA}_{TABLE}_created_at": (TABLE, ["created_at"], False, SCHEMA),
            "ix_flag_prerequisites_prerequisite_flag_id": (
                TABLE,
                ["prerequisite_flag_id"],
                False,
                SCHEMA,
            ),
        }
    )


def test_the_requirement_check_lists_exactly_the_models_values():
    condition = flag_prerequisite.REQUIREMENT_CHECK_SQL
    listed = condition[condition.rindex("IN (") + 4 : condition.rindex(")")]
    assert listed == ", ".join(f"'{v}'" for v in flag_prerequisite.REQUIREMENTS)


# ---------------------------------------------------------------------------
# The bound, and the order of the steps
# ---------------------------------------------------------------------------
def test_the_bound_is_half_a_second_and_one_block_makes_the_declared_bound():
    module = _module()
    assert module._LOCK_TIMEOUT == "500ms"
    assert int(module._LOCK_TIMEOUT[:-2]) / 1000 == 0.5
    assert release("0.50.0").declared[REVISION] == 0.5


def test_the_bound_lives_in_one_constant():
    """Nobody retypes it: the literal is written once, as the constant's
    value, which is no zero form, and every ``SET`` is built from it."""
    source = _path().read_text(encoding="utf-8")
    assert source.count('"500ms"') == 1
    assert source.count("'500ms'") == 0
    assert "lock_timeout = '{_LOCK_TIMEOUT}'" in source
    tree = ast.parse(source)
    (assigned,) = [
        node
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(
            isinstance(t, ast.Name) and t.id == "_LOCK_TIMEOUT" for t in node.targets
        )
    ]
    assert assigned.value.value not in {"0", "0ms", "0s", ""}


SET = "SET LOCAL lock_timeout = '500ms'"
RESET = "SET LOCAL lock_timeout TO DEFAULT"


def _qualified(table: str) -> str:
    preparer = postgresql.dialect().identifier_preparer
    return f"{preparer.quote_schema(SCHEMA)}.{preparer.quote(table)}"


def _lock(table: str) -> str:
    return f"LOCK TABLE {_qualified(table)} IN ACCESS EXCLUSIVE MODE"


def test_the_upgrade_is_one_block(monkeypatch):
    recorder = _Recorder()
    _run(monkeypatch, recorder, "upgrade", present=False)
    assert [
        (name, args[0] if name != "execute" else None)
        for name, args, _ in recorder.calls
    ] == [
        ("execute", None),
        ("create_table", TABLE),
        ("create_index", f"ix_{SCHEMA}_{TABLE}_created_at"),
        ("create_index", "ix_flag_prerequisites_prerequisite_flag_id"),
        ("execute", None),
    ]
    assert recorder.statements("execute") == [SET, RESET]


def test_an_empty_table_is_dropped_in_one_block_after_both_locks(monkeypatch):
    recorder = _Recorder()
    _run(monkeypatch, recorder, "downgrade", present=True)
    assert recorder.names() == [
        "execute",
        "LOCK",
        "LOCK",
        "SELECT",
        "drop_table",
        "execute",
    ]
    assert recorder.statements("execute") == [SET, RESET]
    assert recorder.statements("LOCK") == [_lock(FLAGS), _lock(TABLE)]
    (select,) = recorder.statements("SELECT")
    assert f"FROM {_qualified(FLAGS)} AS flag" in select
    assert f"FROM {_qualified(TABLE)} AS requirement" in select
    assert select.endswith("ORDER BY flag.key LIMIT 10")
    assert [
        (args, kwargs) for name, args, kwargs in recorder.calls if name == "drop_table"
    ] == [((TABLE,), {"schema": SCHEMA})]


def test_the_downgrade_names_the_drop_inside_its_own_body():
    """A reader of ``downgrade()``'s body finds the ``drop_table`` call
    there, nested functions included."""
    tree = ast.parse(_path().read_text(encoding="utf-8"))
    (downgrade,) = [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "downgrade"
    ]
    dropped = [
        call.args[0].id
        for call in ast.walk(downgrade)
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Attribute)
        and call.func.attr == "drop_table"
    ]
    assert dropped == ["_TABLE"]


@pytest.mark.parametrize("direction", ["upgrade", "downgrade"])
def test_each_step_runs_only_when_its_object_is_absent_or_present(
    monkeypatch, direction
):
    """An upgrade over objects already there, and a downgrade over a table
    already gone, change nothing: only the bound and its reset run."""
    recorder = _Recorder()
    _run(monkeypatch, recorder, direction, present=(direction == "upgrade"))
    assert recorder.names() == ["execute"] * 2
    assert recorder.statements("execute") == [SET, RESET]


# ---------------------------------------------------------------------------
# The refusals
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "flags, total, named",
    [
        (["a"], None, "a"),
        (
            [f"f{n:02d}" for n in range(10)],
            None,
            ", ".join(f"f{n:02d}" for n in range(10)),
        ),
        (
            [f"f{n:02d}" for n in range(10)],
            13,
            ", ".join(f"f{n:02d}" for n in range(10)) + " and 3 more",
        ),
    ],
)
def test_the_downgrade_refuses_while_any_flag_requires_another(
    monkeypatch, flags, total, named
):
    recorder = _Recorder(flags=flags, total=total)
    with pytest.raises(RuntimeError) as raised:
        _run(monkeypatch, recorder, "downgrade", present=True)
    count = len(flags) if total is None else total
    message = str(raised.value)
    assert message == _module()._in_use_refusal(flags, count)
    assert f"found {count} feature flag(s) that require another flag: {named}." in (
        message
    )
    assert "drop_table" not in recorder.names()
    # The reset after a refused block never runs: the run is rolled back.
    assert recorder.statements("execute") == [SET]


def test_the_in_use_refusal_says_what_to_do_and_nothing_false():
    message = _module()._in_use_refusal(["checkout-v2"], 1)
    assert message.startswith(f"Refusing to downgrade schema {SCHEMA}: ")
    assert "t2014_flag_prerequisites found 1 feature flag(s)" in message
    assert f"drops {SCHEMA}.{TABLE}" in message
    assert "serves those flags without their prerequisites" in message
    assert (
        'PUT /api/v1/feature-flags/<id>/prerequisites and the body {"prerequisites": []}'
    ) in message
    assert message.endswith("Nothing was changed.")
    # #238: never alembic_version; and no SQL to run by hand.
    for word in ("alembic_version", "DELETE", "TRUNCATE", "psql", "SQL"):
        assert word not in message, word


def _operational_error(pgcode: str) -> sa.exc.OperationalError:
    return sa.exc.OperationalError("LOCK", {}, SimpleNamespace(pgcode=pgcode))


class _FailOn(_Recorder):
    """Fails the first call of one kind: ``create_table`` upgrading, a LOCK
    downgrading."""

    def __init__(self, call: str, error, nth: int = 1) -> None:
        super().__init__()
        self._call = call
        self._error = error
        self._left = nth

    def _record(self, name, *args, **kwargs):
        if name == self._call:
            self._left -= 1
            if self._left == 0:
                raise self._error
        super()._record(name, *args, **kwargs)


#: (direction, the call that fails, which one of its kind).
FAILING = [
    ("upgrade", "create_table", 1),
    ("downgrade", "LOCK", 1),
    ("downgrade", "LOCK", 2),
]


@pytest.mark.parametrize("code", ["55P03", "40P01"])
@pytest.mark.parametrize("direction, call, nth", FAILING)
def test_a_lock_timeout_or_a_deadlock_refuses_with_that_directions_text(
    monkeypatch, direction, call, nth, code
):
    recorder = _FailOn(call, _operational_error(code), nth)
    with pytest.raises(RuntimeError) as raised:
        _run(monkeypatch, recorder, direction, present=(direction == "downgrade"))
    module = _module()
    refusal = (
        module._lock_refusal
        if direction == "upgrade"
        else module._downgrade_lock_refusal
    )
    assert str(raised.value) == refusal()
    assert f"{SCHEMA}.{FLAGS}" in str(raised.value)
    assert raised.value.__cause__ is None and raised.value.__suppress_context__
    assert recorder.statements("execute")[-1] == SET


@pytest.mark.parametrize("direction, call, nth", FAILING)
def test_any_other_error_is_raised_as_it_was(monkeypatch, direction, call, nth):
    error = _operational_error("57014")
    recorder = _FailOn(call, error, nth)
    with pytest.raises(sa.exc.OperationalError) as raised:
        _run(monkeypatch, recorder, direction, present=(direction == "downgrade"))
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
    assert first == (
        f"Refusing to upgrade schema {SCHEMA}: t2014_flag_prerequisites could not "
        f"take the lock it needs on {SCHEMA}.{FLAGS} to create {SCHEMA}.{TABLE}, "
        "which references it, because another session held it (this step's "
        "bound is 500ms)."
    )
    assert "Nothing was applied" in last
    assert "every revision of this upgrade was rolled back" in last
    assert last.endswith("Run the upgrade again.")
    assert "alembic_version" not in message


def test_the_downgrade_refusal_says_downgrade_and_nothing_false():
    message = _module()._downgrade_lock_refusal()
    first, last = message.splitlines()
    assert first.startswith(f"Refusing to downgrade schema {SCHEMA}: ")
    assert "500ms" in first
    for table in (FLAGS, TABLE):
        assert f"{SCHEMA}.{table}" in first, table
    assert "Nothing was changed" in last
    assert last.endswith("Run the downgrade again.")
    assert "Refusing to upgrade" not in message
    assert "alembic_version" not in message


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
    "backend/tests/integration/database/test_flag_prerequisites_migration.py": 25,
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
