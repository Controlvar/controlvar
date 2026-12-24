"""``t2217_alert_hooks``, read without a database (#2217).

* Its id fits ``alembic_version.version_num`` (32 characters), its
  ``down_revision`` is the literal ``t2218_guardrails``, and its only child
  is ``t2213_metric_library`` (#2213).
* The migration creates the model's columns with the model's types, lengths,
  nullability and server defaults, the model's named unique constraint and
  checks (word for word), the index the models' base puts on ``created_at``,
  and no foreign key. The environment check is ``api_keys``' SQL.
* What ``upgrade`` runs, in order: the ``SET`` of the one bound, the table,
  the index, the reset. ``_LOCK_TIMEOUT`` is ``250ms`` (never 0), and the
  budget map declares the same quarter second for 0.51.0.
* A lock timeout (SQLSTATE 55P03) becomes this revision's refusal, which names
  the table and the bound, says nothing was applied and says to run the
  upgrade again; any other error is raised as it was.
* Offline mode is refused in both directions; the downgrade drops the index,
  then the table, and nothing else.
* Only the alert hook routes and their service read and write the table: in
  application code exactly the files ``_ALLOWED`` lists name it, besides the
  revision.
* The database tests of this table are all collected and none is skipped:
  without PostgreSQL they error, so a skip would be the only way to look green
  without running them.
"""

from __future__ import annotations

import ast
import importlib.util
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from backend.app.models.alert_hook import AlertHook
from backend.app.models.api_key import API_KEY_ENVIRONMENT_CHECK_SQL
from backend.tests.unit.db.test_upgrade_lock_budget import _script, release

pytestmark = [pytest.mark.unit, pytest.mark.regression]

REVISION = "t2217_alert_hooks"
REPO_ROOT = Path(__file__).resolve().parents[4]


def _path() -> Path:
    return Path(_script().get_revision(REVISION).path)


def _module():
    spec = importlib.util.spec_from_file_location("alert_hooks_revision", _path())
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_it_extends_t2218_guardrails_and_fits_the_version_table():
    revision = _script().get_revision(REVISION)
    # Kept literal on purpose. A re-point changes this line, every CORE_HEAD
    # pin, the NAMED_DOWNGRADES lists in test_db_migrate_target_graph.py, the
    # sentences that give this revision's down_revision (the migrations page,
    # the rollback runbook, db-migrate.yml's help text), the budget map's start
    # heads and the migration's own docstring, together.
    assert revision.down_revision == "t2218_guardrails"
    assert revision.revision == REVISION
    assert len(revision.revision) <= 32


def test_this_revision_is_extended_by_t2213_metric_library_and_nothing_else():
    """``t2213_metric_library`` (#2213) is its only child, and the heads test
    is the core head's now (``test_decision_criteria_revision.py``)."""
    script = _script()
    children = [
        r.revision
        for r in script.walk_revisions()
        if r.down_revision == REVISION
        or (isinstance(r.down_revision, tuple) and REVISION in r.down_revision)
    ]
    assert children == ["t2213_metric_library"]
    assert REVISION not in script.get_heads()


class _Recorder:
    """Stands in for ``alembic.op``: records every call, in order."""

    def __init__(self, as_sql: bool = False, fail_create=None) -> None:
        self.calls: list = []
        self.tables: list = []
        self.indexes: list = []
        self._as_sql = as_sql
        self._fail_create = fail_create

    def get_context(self):
        return SimpleNamespace(as_sql=self._as_sql)

    def get_bind(self):
        return SimpleNamespace(
            execute=lambda clause, *a: self.calls.append(("execute", str(clause)))
        )

    def create_table(self, name, *items, **kwargs):
        if self._fail_create is not None:
            raise self._fail_create
        self.calls.append(("create_table", name))
        self.tables.append((name, items, kwargs))

    def create_index(self, name, table, columns, **kwargs):
        self.calls.append(("create_index", name))
        self.indexes.append((name, table, columns, kwargs))

    def drop_index(self, name, **kwargs):
        self.calls.append(("drop_index", name, kwargs))

    def drop_table(self, name, **kwargs):
        self.calls.append(("drop_table", name, kwargs))


def _upgraded(monkeypatch, recorder: _Recorder):
    module = _module()
    monkeypatch.setattr(module, "op", recorder)
    monkeypatch.setattr(module, "_relation_exists", lambda name, kind: False)
    module.upgrade()
    return module


def _default_sql(column):
    default = column.server_default
    return None if default is None else str(default.arg)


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


def test_the_migration_creates_the_models_table(monkeypatch):
    recorder = _Recorder()
    module = _upgraded(monkeypatch, recorder)
    ((name, items, kwargs),) = recorder.tables
    assert name == "alert_hooks" == AlertHook.__tablename__
    made = sa.Table(name, sa.MetaData(), *items, schema=kwargs["schema"])
    model = AlertHook.__table__
    assert made.schema == model.schema
    assert list(made.columns.keys()) == list(model.columns.keys())
    for column in model.columns:
        created = made.columns[column.name]
        assert type(created.type).__name__ == type(column.type).__name__, column.name
        assert getattr(created.type, "length", None) == getattr(
            column.type, "length", None
        ), column.name
        assert getattr(created.type, "timezone", None) == getattr(
            column.type, "timezone", None
        ), column.name
        assert created.nullable == column.nullable, column.name
        assert _default_sql(created) == _default_sql(column), column.name
    assert list(made.primary_key.columns.keys()) == ["id"]
    assert list(model.primary_key.columns.keys()) == ["id"]

    assert (
        _checks(made)
        == _checks(model)
        == {
            (
                "check_alert_hook_environment",
                "environment IN ('production', 'staging', 'development')",
            ),
            (
                "check_alert_hook_token_hash",
                "token_hash ~ '^[0-9a-f]{64}$'",
            ),
            (
                "check_alert_hook_rollback_percentage",
                "rollback_percentage >= 0 AND rollback_percentage <= 100",
            ),
        }
    )
    # The environment check is the api_keys check's SQL: the three names.
    assert module._ENVIRONMENT_CHECK_SQL == API_KEY_ENVIRONMENT_CHECK_SQL
    # One named unique constraint on (name), never an unnamed ``unique=True``.
    assert _uniques(made) == _uniques(model) == {("uq_alert_hooks_name", ("name",))}
    assert not any(c.unique for c in made.columns)
    assert not any(c.unique for c in model.columns)

    # No foreign key on either side: creating the table locks no other table.
    assert not made.foreign_keys
    assert not model.foreign_keys

    ((index_name, table, columns, index_kwargs),) = recorder.indexes
    (model_index,) = model.indexes
    assert index_name == model_index.name == f"ix_{model.schema}_alert_hooks_created_at"
    assert table == "alert_hooks"
    assert columns == [c.name for c in model_index.columns] == ["created_at"]
    assert index_kwargs["schema"] == model.schema
    assert not index_kwargs.get("unique") and not model_index.unique


def test_the_bound_is_a_quarter_second_and_the_calls_run_in_order(monkeypatch):
    recorder = _Recorder()
    module = _upgraded(monkeypatch, recorder)
    assert module._LOCK_TIMEOUT == "250ms"
    assert recorder.calls == [
        ("execute", f"SET LOCAL lock_timeout = '{module._LOCK_TIMEOUT}'"),
        ("create_table", "alert_hooks"),
        ("create_index", module._CREATED_AT_INDEX),
        ("execute", "SET LOCAL lock_timeout TO DEFAULT"),
    ]
    assert release("0.51.0").declared[REVISION] == 0.25


def test_the_lock_timeout_literal_lives_in_one_constant():
    """Nobody retypes the bound: the only ``250ms`` in the file is the
    constant's value, and the ``SET`` is built from the constant."""
    source = _path().read_text(encoding="utf-8")
    assert source.count('"250ms"') == 1
    assert "lock_timeout = '{_LOCK_TIMEOUT}'" in source
    tree = ast.parse(source)
    (constant,) = [
        node
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(
            isinstance(t, ast.Name) and t.id == "_LOCK_TIMEOUT" for t in node.targets
        )
    ]
    assert constant.value.value not in {"0", "0ms", "0s", ""}


def _operational_error(pgcode: str) -> sa.exc.OperationalError:
    return sa.exc.OperationalError("CREATE TABLE", {}, SimpleNamespace(pgcode=pgcode))


def test_a_lock_timeout_refuses_with_the_rerun_message(monkeypatch):
    recorder = _Recorder(fail_create=_operational_error("55P03"))
    with pytest.raises(RuntimeError) as raised:
        _upgraded(monkeypatch, recorder)
    message = str(raised.value)
    module = _module()
    assert message == module._lock_refusal()
    assert "alert_hooks" in message
    assert "250ms" in message
    assert "Nothing was applied" in message
    assert message.splitlines()[-1].endswith("Run the upgrade again.")
    # #238: never tell an operator to touch the version table.
    assert "alembic_version" not in message
    assert raised.value.__cause__ is None and raised.value.__suppress_context__


def test_any_other_error_is_raised_as_it_was(monkeypatch):
    error = _operational_error("57014")
    recorder = _Recorder(fail_create=error)
    with pytest.raises(sa.exc.OperationalError) as raised:
        _upgraded(monkeypatch, recorder)
    assert raised.value is error


@pytest.mark.parametrize("direction", ["upgrade", "downgrade"])
def test_offline_mode_is_refused(monkeypatch, direction):
    module = _module()
    recorder = _Recorder(as_sql=True)
    monkeypatch.setattr(module, "op", recorder)
    with pytest.raises(RuntimeError) as raised:
        getattr(module, direction)()
    assert str(raised.value) == module._OFFLINE_REFUSAL
    assert recorder.calls == [] and recorder.tables == []


def test_the_downgrade_drops_the_index_then_the_table_and_nothing_else(monkeypatch):
    module = _module()
    recorder = _Recorder()
    monkeypatch.setattr(module, "op", recorder)
    module.downgrade()
    schema = {"schema": module._SCHEMA}
    assert recorder.calls == [
        (
            "drop_index",
            module._CREATED_AT_INDEX,
            {"table_name": "alert_hooks", **schema},
        ),
        ("drop_table", "alert_hooks", schema),
    ]


#: Where application code lives, and the files that may name the table or its
#: words: the model, its registry entry and the revision; the alert hook
#: routes, their service and the token's module; the router that mounts them;
#: and the two models that name ``alert_hook`` as a rollback trigger and an
#: audit entity. A file not listed here that reads or writes the table fails.
_APPLICATION = ("backend/app", "backend/lambda", "backend/scripts", "modules")
_NAMES = re.compile(r"\balert_hooks?\b|\bAlertHook\b")
_ALLOWED = {
    "backend/app/models/alert_hook.py",
    "backend/app/models/__init__.py",
    "backend/app/api/api.py",
    "backend/app/api/v1/endpoints/alert_hooks.py",
    "backend/app/core/alert_hook_tokens.py",
    "backend/app/services/alert_hook_service.py",
    "backend/app/models/audit_log.py",
    "backend/app/models/safety.py",
}


def test_only_the_alert_hook_modules_name_the_table():
    """In application code exactly these files name the table, besides the
    revision: no other service, route, schema or script reads or writes it."""
    revision = _path().relative_to(REPO_ROOT).as_posix()
    found = set()
    for top in _APPLICATION:
        root = REPO_ROOT / top
        if not root.is_dir():
            continue
        for path in root.rglob("*.py"):
            if _NAMES.search(path.read_text(encoding="utf-8", errors="replace")):
                found.add(path.relative_to(REPO_ROOT).as_posix())
    assert found - {revision} == _ALLOWED, sorted(found)


#: The database test files of this table, and how many tests each defines.
DATABASE_TESTS = {
    "backend/tests/integration/database/test_alert_hooks_migration.py": 12,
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
