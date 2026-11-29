"""``t2013_flag_approvals``, read without a database (#2013).

* Its id fits ``alembic_version.version_num`` (32 characters), its
  ``down_revision`` is the literal ``t1934_metric_window``, and its only child
  is ``t2014_flag_prerequisites`` (#2014).
* The migration creates the models' two tables (columns, types, lengths,
  nullability, server defaults, the named checks, the unique constraint, the
  foreign keys with their ``ON DELETE``, and the indexes, the partial one with
  its ``WHERE``), and each check lists exactly the models' values.
* The bound: ``_LOCK_TIMEOUT`` is ``500ms``, written once and never a zero
  form; two upgrade blocks make the budget map's declared 1 s.
* The order: the policies block (``users``), then the requests block
  (``feature_flags``), each between its ``SET LOCAL lock_timeout`` and the
  reset; the downgrade drops the requests table, then the policies table, in
  the same two blocks. The refusal for each block names every table that
  block can wait for.
* In every block of both directions a lock timeout (55P03) or a deadlock
  (40P01) becomes that direction's refusal; any other error is raised as it
  was.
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

from backend.app.models import flag_approval
from backend.app.models.flag_approval import (
    FlagApprovalRequest,
    FlagEnvironmentPolicy,
)
from backend.tests.unit.db.test_upgrade_lock_budget import _script, release

pytestmark = [pytest.mark.unit, pytest.mark.regression]

REVISION = "t2013_flag_approvals"
REPO_ROOT = Path(__file__).resolve().parents[4]
#: What a test schema is called while these tests import the models.
SCHEMA = FlagApprovalRequest.__table__.schema

POLICIES = "flag_environment_policies"
REQUESTS = "flag_approval_requests"


def _path() -> Path:
    return Path(_script().get_revision(REVISION).path)


def _module():
    spec = importlib.util.spec_from_file_location("flag_approvals_revision", _path())
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # The models are built for the test schema; so is the revision here.
    module._SCHEMA = SCHEMA
    module._POLICIES_CREATED_INDEX = f"ix_{SCHEMA}_{POLICIES}_created_at"
    module._REQUESTS_CREATED_INDEX = f"ix_{SCHEMA}_{REQUESTS}_created_at"
    return module


def test_it_extends_t1934_metric_window_and_fits_the_version_table():
    revision = _script().get_revision(REVISION)
    # Kept literal on purpose. A re-point changes this line, every CORE_HEAD
    # pin, the NAMED_DOWNGRADES lists in test_db_migrate_target_graph.py, the
    # sentences that give this revision's down_revision (the migrations page,
    # the rollback runbook, db-migrate.yml's help text) and the migration's own
    # docstring, together.
    assert revision.down_revision == "t1934_metric_window"
    assert revision.revision == REVISION
    assert len(revision.revision) <= 32


def test_this_revision_is_extended_by_t2014_flag_prerequisites_and_nothing_else():
    """``t2014_flag_prerequisites`` (#2014) is its only child, and the heads
    test is the core head's now (``test_flag_prerequisites_revision.py``)."""
    script = _script()
    children = [
        r.revision
        for r in script.walk_revisions()
        if r.down_revision == REVISION
        or (isinstance(r.down_revision, tuple) and REVISION in r.down_revision)
    ]
    assert children == ["t2014_flag_prerequisites"]
    assert REVISION not in script.get_heads()


class _Recorder:
    """Stands in for ``alembic.op``: records each call, in order."""

    def __init__(self, as_sql: bool = False, fail=None) -> None:
        self.calls: list = []
        self._as_sql = as_sql
        #: {call name: exception} raised instead of recording that call.
        self._fail = fail or {}

    def _record(self, name, *args, **kwargs):
        if name in self._fail:
            raise self._fail[name]
        self.calls.append((name, args, kwargs))

    def get_context(self):
        return SimpleNamespace(as_sql=self._as_sql)

    def get_bind(self):
        return SimpleNamespace(
            execute=lambda clause, *a: self._record(
                "execute", " ".join(str(clause).split())
            ),
            dialect=postgresql.dialect(),
        )

    def create_table(self, name, *items, **kwargs):
        self._record("create_table", name, *items, **kwargs)

    def create_index(self, name, table, columns, **kwargs):
        self._record("create_index", name, table, columns, **kwargs)

    def drop_table(self, name, **kwargs):
        self._record("drop_table", name, **kwargs)

    def names(self) -> list:
        return [name for name, _, _ in self.calls]

    def statements(self) -> list:
        return [args[0] for name, args, _ in self.calls if name == "execute"]

    def tables(self) -> dict:
        """``{name: (items, kwargs)}`` of each ``create_table``."""
        return {
            args[0]: (args[1:], kwargs)
            for name, args, kwargs in self.calls
            if name == "create_table"
        }

    def indexes(self) -> dict:
        """``{name: (table, columns, kwargs)}`` of each ``create_index``."""
        return {
            args[0]: (args[1], args[2], kwargs)
            for name, args, kwargs in self.calls
            if name == "create_index"
        }


def _run(monkeypatch, recorder: _Recorder, direction: str, present: bool):
    """Run *direction* with every existence check answering *present*."""
    module = _module()
    monkeypatch.setattr(module, "op", recorder)
    monkeypatch.setattr(module, "_relation_exists", lambda *a: present)
    getattr(module, direction)()
    return module


def _upgraded(monkeypatch, recorder: _Recorder):
    return _run(monkeypatch, recorder, "upgrade", present=False)


def _downgraded(monkeypatch, recorder: _Recorder):
    return _run(monkeypatch, recorder, "downgrade", present=True)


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
# The models' tables
# ---------------------------------------------------------------------------
#: Each table's columns, in the model's order (its own, then BaseModel's).
COLUMNS = {
    POLICIES: [
        "environment",
        "requires_approval",
        "approver_role",
        "updated_by",
        "id",
        "created_at",
        "updated_at",
    ],
    REQUESTS: [
        "feature_flag_id",
        "environment",
        "source_environment",
        "changes",
        "base",
        "status",
        "requested_by",
        "decided_by",
        "decided_at",
        "decision_comment",
        "id",
        "created_at",
        "updated_at",
    ],
}
MODELS = {POLICIES: FlagEnvironmentPolicy, REQUESTS: FlagApprovalRequest}
ENVIRONMENTS_SQL = "('production', 'staging', 'development')"
CHECKS = {
    POLICIES: {
        ("check_flag_environment_policy_name", f"environment IN {ENVIRONMENTS_SQL}"),
        (
            "check_flag_environment_policy_approver",
            "approver_role IN ('ADMIN', 'DEVELOPER')",
        ),
    },
    REQUESTS: {
        (
            "check_flag_approval_request_environment",
            f"environment IN {ENVIRONMENTS_SQL}",
        ),
        (
            "check_flag_approval_request_source",
            f"source_environment IS NULL OR source_environment IN {ENVIRONMENTS_SQL}",
        ),
        (
            "check_flag_approval_request_status",
            "status IN ('pending', 'applied', 'failed', 'rejected', 'cancelled')",
        ),
        (
            "check_flag_approval_request_decided",
            "(status = 'pending') = (decided_at IS NULL)",
        ),
    },
}
FOREIGN_KEYS = {
    POLICIES: {("updated_by", f"{SCHEMA}.users.id", "SET NULL")},
    REQUESTS: {
        ("feature_flag_id", f"{SCHEMA}.feature_flags.id", "CASCADE"),
        ("requested_by", f"{SCHEMA}.users.id", "SET NULL"),
        ("decided_by", f"{SCHEMA}.users.id", "SET NULL"),
    },
}


@pytest.mark.parametrize("name", [POLICIES, REQUESTS])
def test_the_migration_creates_the_models_table(monkeypatch, name):
    recorder = _Recorder()
    _upgraded(monkeypatch, recorder)
    items, kwargs = recorder.tables()[name]
    model = MODELS[name].__table__
    assert model.name == name
    made = sa.Table(name, sa.MetaData(), *items, schema=kwargs["schema"])
    assert made.schema == model.schema == SCHEMA
    assert list(made.columns.keys()) == list(model.columns.keys()) == COLUMNS[name]
    for column in model.columns:
        created = made.columns[column.name]
        assert type(created.type).__name__ == type(column.type).__name__, column.name
        assert getattr(created.type, "length", None) == getattr(
            column.type, "length", None
        ), column.name
        assert created.nullable == column.nullable, column.name
        assert _default_sql(created) == _default_sql(column), column.name
    assert list(made.primary_key.columns.keys()) == ["id"]
    assert _checks(made) == _checks(model) == CHECKS[name]
    assert _foreign_keys(made) == _foreign_keys(model) == FOREIGN_KEYS[name]
    expected_uniques = (
        {("uq_flag_environment_policy", ("environment",))}
        if name == POLICIES
        else set()
    )
    assert _uniques(made) == _uniques(model) == expected_uniques


def test_the_server_defaults_are_the_models():
    """A row written naming only what it must requires no approval, admins
    approve, and a request is pending."""
    policies = FlagEnvironmentPolicy.__table__.columns
    requests = FlagApprovalRequest.__table__.columns
    assert _default_sql(policies["requires_approval"]) == "false"
    assert _default_sql(policies["approver_role"]) == "'ADMIN'"
    assert _default_sql(requests["status"]) == "'pending'"


def _model_indexes(table) -> dict:
    return {
        index.name: (
            [c.name for c in index.columns],
            bool(index.unique),
            index.dialect_options["postgresql"]["where"],
        )
        for index in table.indexes
    }


def test_the_migration_creates_the_models_indexes(monkeypatch):
    recorder = _Recorder()
    _upgraded(monkeypatch, recorder)
    made = {
        name: (table, columns, bool(kw.get("unique")), kw.get("postgresql_where"))
        for name, (table, columns, kw) in recorder.indexes().items()
    }
    expected = {}
    for table_name, model in MODELS.items():
        for name, (columns, unique, where) in _model_indexes(model.__table__).items():
            expected[name] = (table_name, columns, unique, where)
    assert {n: v[:3] for n, v in made.items()} == {
        n: v[:3] for n, v in expected.items()
    }
    assert {n: str(v[3]) for n, v in made.items() if v[3] is not None} == {
        n: str(v[3]) for n, v in expected.items() if v[3] is not None
    }
    assert made == {
        f"ix_{SCHEMA}_{POLICIES}_created_at": (
            POLICIES,
            ["created_at"],
            False,
            None,
        ),
        f"ix_{SCHEMA}_{REQUESTS}_created_at": (
            REQUESTS,
            ["created_at"],
            False,
            None,
        ),
        "ix_flag_approval_requests_feature_flag_id": (
            REQUESTS,
            ["feature_flag_id"],
            False,
            None,
        ),
        "uq_flag_approval_request_pending": (
            REQUESTS,
            ["feature_flag_id", "environment"],
            True,
            made["uq_flag_approval_request_pending"][3],
        ),
    }
    assert str(made["uq_flag_approval_request_pending"][3]) == "status = 'pending'"
    for _, _, kwargs in recorder.indexes().values():
        assert kwargs["schema"] == SCHEMA


@pytest.mark.parametrize(
    "condition, values",
    [
        (flag_approval.POLICY_ENVIRONMENT_CHECK_SQL, flag_approval.ENVIRONMENTS),
        (flag_approval.REQUEST_ENVIRONMENT_CHECK_SQL, flag_approval.ENVIRONMENTS),
        (flag_approval.REQUEST_SOURCE_CHECK_SQL, flag_approval.ENVIRONMENTS),
        (flag_approval.POLICY_APPROVER_CHECK_SQL, flag_approval.APPROVER_ROLES),
        (flag_approval.REQUEST_STATUS_CHECK_SQL, flag_approval.REQUEST_STATUSES),
    ],
)
def test_each_check_lists_exactly_the_models_values(condition, values):
    listed = condition[condition.rindex("IN (") + 4 : condition.rindex(")")]
    assert listed == ", ".join(f"'{value}'" for value in values)


# ---------------------------------------------------------------------------
# The bound, and the order of the blocks
# ---------------------------------------------------------------------------
def test_the_bound_is_half_a_second_and_two_blocks_make_the_declared_second():
    module = _module()
    assert module._LOCK_TIMEOUT == "500ms"
    assert 2 * int(module._LOCK_TIMEOUT[:-2]) / 1000 == 1.0
    assert release("0.50.0").declared[REVISION] == 1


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


def test_the_upgrade_runs_the_policies_block_then_the_requests_block(monkeypatch):
    recorder = _Recorder()
    _upgraded(monkeypatch, recorder)
    assert [
        (name, args[0] if name != "execute" else None)
        for name, args, _ in recorder.calls
    ] == [
        ("execute", None),
        ("create_table", POLICIES),
        ("create_index", f"ix_{SCHEMA}_{POLICIES}_created_at"),
        ("execute", None),
        ("execute", None),
        ("create_table", REQUESTS),
        ("create_index", f"ix_{SCHEMA}_{REQUESTS}_created_at"),
        ("create_index", "ix_flag_approval_requests_feature_flag_id"),
        ("create_index", "uq_flag_approval_request_pending"),
        ("execute", None),
    ]
    assert recorder.statements() == [SET, RESET, SET, RESET]


def test_the_downgrade_drops_the_requests_table_then_the_policies_table(monkeypatch):
    recorder = _Recorder()
    _downgraded(monkeypatch, recorder)
    assert recorder.names() == [
        "execute",
        "drop_table",
        "execute",
        "execute",
        "drop_table",
        "execute",
    ]
    assert recorder.statements() == [SET, RESET, SET, RESET]
    assert [
        (args, kwargs) for name, args, kwargs in recorder.calls if name == "drop_table"
    ] == [((REQUESTS,), {"schema": SCHEMA}), ((POLICIES,), {"schema": SCHEMA})]


def test_the_downgrade_names_both_drops_inside_its_own_body():
    """A reader of ``downgrade()``'s body (``test_flag_approvals_downgrade_docs.py``)
    finds both ``drop_table`` calls there, nested functions included."""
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
    assert dropped == ["_REQUESTS", "_POLICIES"]


@pytest.mark.parametrize("direction", ["upgrade", "downgrade"])
def test_each_step_runs_only_when_its_object_is_absent_or_present(
    monkeypatch, direction
):
    """An upgrade over objects already there, and a downgrade over objects
    already gone, change nothing: only the bounds and their resets run."""
    recorder = _Recorder()
    _run(monkeypatch, recorder, direction, present=(direction == "upgrade"))
    assert recorder.names() == ["execute"] * 4
    assert recorder.statements() == [SET, RESET, SET, RESET]


# ---------------------------------------------------------------------------
# The refusals
# ---------------------------------------------------------------------------
def _operational_error(pgcode: str) -> sa.exc.OperationalError:
    return sa.exc.OperationalError("CREATE TABLE", {}, SimpleNamespace(pgcode=pgcode))


#: (direction, the call that fails, the table name its first ``create_table``
#: or ``drop_table`` names, the key of the block's refusal).
BLOCKS = [
    ("upgrade", POLICIES, "users"),
    ("upgrade", REQUESTS, "feature_flags"),
    ("downgrade", REQUESTS, "feature_flags"),
    ("downgrade", POLICIES, "users"),
]


class _FailOn(_Recorder):
    """Fails the ``create_table`` or ``drop_table`` of one table."""

    def __init__(self, table: str, error) -> None:
        super().__init__()
        self._table = table
        self._error = error

    def create_table(self, name, *items, **kwargs):
        if name == self._table:
            raise self._error
        super().create_table(name, *items, **kwargs)

    def drop_table(self, name, **kwargs):
        if name == self._table:
            raise self._error
        super().drop_table(name, **kwargs)


@pytest.mark.parametrize("code", ["55P03", "40P01"])
@pytest.mark.parametrize("direction, table, block", BLOCKS)
def test_a_lock_timeout_or_a_deadlock_in_any_block_refuses_with_that_blocks_text(
    monkeypatch, direction, table, block, code
):
    recorder = _FailOn(table, _operational_error(code))
    with pytest.raises(RuntimeError) as raised:
        _run(monkeypatch, recorder, direction, present=(direction == "downgrade"))
    module = _module()
    refusal = (
        module._lock_refusal
        if direction == "upgrade"
        else module._downgrade_lock_refusal
    )
    assert str(raised.value) == refusal(block)
    assert f"{SCHEMA}.{block}" in str(raised.value)
    assert raised.value.__cause__ is None and raised.value.__suppress_context__
    # The reset after a refused block never runs: the run is rolled back.
    assert recorder.statements()[-1] == SET


@pytest.mark.parametrize("direction, table, block", BLOCKS)
def test_any_other_error_is_raised_as_it_was(monkeypatch, direction, table, block):
    error = _operational_error("57014")
    recorder = _FailOn(table, error)
    with pytest.raises(sa.exc.OperationalError) as raised:
        _run(monkeypatch, recorder, direction, present=(direction == "downgrade"))
    assert raised.value is error


def test_one_code_set_serves_every_block_in_both_directions():
    module = _module()
    assert module._LOCK_REFUSED == ("55P03", "40P01")
    source = _path().read_text(encoding="utf-8")
    assert source.count('"55P03"') == 1 and source.count('"40P01"') == 1
    assert source.count("_pgcode(exc) in _LOCK_REFUSED") == 1


#: Every table each block's refusal names: every table that block can wait for.
UPGRADE_NAMES = {
    "users": ["users", POLICIES],
    "feature_flags": ["feature_flags", "users", REQUESTS],
}
DOWNGRADE_NAMES = {
    "feature_flags": [REQUESTS, "feature_flags", "users"],
    "users": [POLICIES, "users"],
}


@pytest.mark.parametrize("block", sorted(UPGRADE_NAMES))
def test_the_upgrade_refusal_names_what_it_must_and_nothing_false(block):
    message = _module()._lock_refusal(block)
    first, last = message.splitlines()
    assert first.startswith(f"Refusing to upgrade schema {SCHEMA}: ")
    assert "t2013_flag_approvals" in first and "500ms" in first
    for table in UPGRADE_NAMES[block]:
        assert f"{SCHEMA}.{table}" in first, table
    assert "Nothing was applied" in last
    assert "every revision of this upgrade was rolled back" in last
    assert last.endswith("Run the upgrade again.")
    # #238; and true for a deadlock as well as a timeout.
    assert "alembic_version" not in message
    assert "waited longer than" not in message


@pytest.mark.parametrize("block", sorted(DOWNGRADE_NAMES))
def test_the_downgrade_refusal_says_downgrade_and_nothing_false(block):
    message = _module()._downgrade_lock_refusal(block)
    first, last = message.splitlines()
    assert first.startswith(f"Refusing to downgrade schema {SCHEMA}: ")
    assert "500ms" in first
    for table in DOWNGRADE_NAMES[block]:
        assert f"{SCHEMA}.{table}" in first, table
    assert "Nothing was changed" in last
    assert last.endswith("Run the downgrade again.")
    assert "Refusing to upgrade" not in message
    assert "alembic_version" not in message


def test_the_users_refusal_says_what_the_lock_is_for():
    assert _module()._lock_refusal("users").splitlines()[0] == (
        f"Refusing to upgrade schema {SCHEMA}: t2013_flag_approvals could not "
        f"take the lock it needs on {SCHEMA}.users to create "
        f"{SCHEMA}.{POLICIES}, which references it, because another session "
        "held it (this step's bound is 500ms)."
    )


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
    "backend/tests/integration/database/test_flag_approvals_migration.py": 15,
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
