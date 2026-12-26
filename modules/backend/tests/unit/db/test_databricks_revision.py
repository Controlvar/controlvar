"""``modules_0008_databricks``, read without a database.

* Its id fits ``alembic_version.version_num`` (32 characters), its
  ``down_revision`` is the literal ``modules_0007_sso_client_secret``, and it
  is the modules branch's head.
* It changes one constraint, ``ck_warehouse_connections_type``: dropped, then
  created with the model's text, which the file holds literally beside the
  previous release's.
* The one bound: ``_LOCK_TIMEOUT`` is ``500ms`` (never 0), typed once; one
  ``SET LOCAL`` of it before the drop and the reset after the create, in each
  direction; and 0.53.0's budget map declares the same half second.
* A lock timeout (SQLSTATE 55P03) or a deadlock (40P01) becomes the
  revision's refusal in each direction; any other error is raised as it was.
* The downgrade refuses while any Databricks connection is stored, names how
  many and at most twenty, and runs nothing else; without one it puts the
  previous text back.
* The upgrade can be emitted as SQL; the downgrade cannot.
* It imports nothing from the application, and ends no transaction.
* The database tests of this revision are all collected and none is skipped.
"""

from __future__ import annotations

import ast
import importlib.util
import re
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from backend.tests.integration.database import tree_profiles
from backend.tests.unit.db.test_upgrade_lock_budget import _script, release
from modules.backend.app.models.warehouse_connection import WarehouseConnection

pytestmark = [pytest.mark.unit, pytest.mark.regression]

REVISION = "modules_0008_databricks"
REPO_ROOT = Path(__file__).resolve().parents[5]

WIDENED = (
    "warehouse_type IN ('bigquery', 'snowflake', 'athena', 'redshift', 'databricks')"
)
PREVIOUS = "warehouse_type IN ('bigquery', 'snowflake', 'athena', 'redshift')"


def _path() -> Path:
    return Path(_script().get_revision(REVISION).path)


def _source() -> str:
    return _path().read_text(encoding="utf-8")


def _module():
    spec = importlib.util.spec_from_file_location("databricks_revision", _path())
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_it_extends_modules_0007_sso_client_secret_and_fits_the_version_table():
    revision = _script().get_revision(REVISION)
    # Kept literal on purpose: a re-point changes this line, the modules
    # chain and the documented downgrade target together.
    assert revision.down_revision == "modules_0007_sso_client_secret"
    assert revision.revision == REVISION
    assert len(revision.revision) == 23 <= 32


def test_it_is_the_modules_branch_head():
    heads = set(_script().get_heads())
    assert REVISION in heads
    assert len(heads) == 2, heads


def test_the_texts_are_the_models_and_the_previous_releases():
    module = _module()
    assert module._CONSTRAINT == "ck_warehouse_connections_type"
    assert module._TABLE == "warehouse_connections"
    assert module._WIDENED == WIDENED
    assert module._PREVIOUS == PREVIOUS
    model = {
        c.name: str(c.sqltext)
        for c in WarehouseConnection.__table__.constraints
        if isinstance(c, sa.CheckConstraint)
    }
    assert model[module._CONSTRAINT] == WIDENED
    # The 0.52.0 text the core lane tests put back at 0.53.0's start.
    assert tree_profiles.WAREHOUSE_TYPES_AT_0_52_0 == module._PREVIOUS


class _Recorder:
    """Stands in for ``alembic.op``: records what a direction runs."""

    def __init__(self, rows=(), as_sql: bool = False, fail_drop=None) -> None:
        self.statements: list = []
        self.selects: int = 0
        self._rows = list(rows)
        self._as_sql = as_sql
        self._fail_drop = fail_drop

    def get_context(self):
        return SimpleNamespace(as_sql=self._as_sql)

    def get_bind(self):
        return SimpleNamespace(execute=self._select)

    def _select(self, clause, parameters=None):
        self.selects += 1
        self.statements.append("select databricks connections")
        return [SimpleNamespace(id=row) for row in self._rows]

    def execute(self, statement):
        self.statements.append(str(statement))

    def drop_constraint(self, name, table, type_=None, schema=None):
        if self._fail_drop is not None:
            raise self._fail_drop
        self.statements.append(f"drop {type_} {name} on {table}")

    def create_check_constraint(self, name, table, condition, schema=None):
        self.statements.append(f"create {name} on {table}: {condition}")


def _run(monkeypatch, direction: str, recorder: _Recorder):
    module = _module()
    monkeypatch.setattr(module, "op", recorder)
    getattr(module, direction)()
    return module


def _expected(text: str) -> list:
    return [
        "SET LOCAL lock_timeout = '500ms'",
        "drop check ck_warehouse_connections_type on warehouse_connections",
        f"create ck_warehouse_connections_type on warehouse_connections: {text}",
        "SET LOCAL lock_timeout TO DEFAULT",
    ]


# ---------------------------------------------------------------------------
# The upgrade, and the bound
# ---------------------------------------------------------------------------
def test_the_upgrade_widens_the_one_constraint_inside_the_bound(monkeypatch):
    recorder = _Recorder()
    module = _run(monkeypatch, "upgrade", recorder)
    assert module._LOCK_TIMEOUT == "500ms"
    assert recorder.statements == _expected(WIDENED)
    assert recorder.selects == 0
    assert release("0.53.0").declared[REVISION] == 0.5


def test_the_upgrade_can_be_emitted_as_sql(monkeypatch):
    recorder = _Recorder(as_sql=True)
    _run(monkeypatch, "upgrade", recorder)
    assert recorder.statements == _expected(WIDENED)


def test_the_lock_timeout_literal_lives_in_one_constant_and_one_set():
    source = _source()
    assert source.count('"500ms"') == 1
    # One SET in the code (the docstring quotes it once more), built from
    # the constant.
    assert source.count("SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'") == 1
    assert source.count("SET LOCAL lock_timeout = ") == 2
    tree = ast.parse(source)
    (constant,) = [
        node
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(
            isinstance(t, ast.Name) and t.id == "_LOCK_TIMEOUT" for t in node.targets
        )
    ]
    assert constant.value.value == "500ms"


def test_it_imports_nothing_from_the_application_and_ends_no_transaction():
    tree = ast.parse(_source())
    roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            roots.add((node.module or "").split(".")[0])
        elif isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
    assert roots.isdisjoint({"backend", "modules"}), roots
    source = _source()
    assert "autocommit_block" not in source
    assert "COMMIT" not in source


def _operational_error(pgcode: str) -> sa.exc.OperationalError:
    return sa.exc.OperationalError("ALTER TABLE", {}, SimpleNamespace(pgcode=pgcode))


@pytest.mark.parametrize("pgcode", ["55P03", "40P01"], ids=["timeout", "deadlock"])
@pytest.mark.parametrize(
    ("direction", "refusal", "last"),
    [
        ("upgrade", "_lock_refusal", "Run the upgrade again."),
        ("downgrade", "_downgrade_lock_refusal", "Run the downgrade again."),
    ],
)
def test_a_lock_it_cannot_take_refuses_with_the_rerun_message(
    monkeypatch, pgcode, direction, refusal, last
):
    recorder = _Recorder(fail_drop=_operational_error(pgcode))
    with pytest.raises(RuntimeError) as raised:
        _run(monkeypatch, direction, recorder)
    message = str(raised.value)
    assert message == getattr(_module(), refusal)()
    assert "warehouse_connections" in message and "500ms" in message
    assert message.splitlines()[-1].endswith(last)
    # #238: never tell an operator to touch the version table.
    assert "alembic_version" not in message
    assert raised.value.__cause__ is None and raised.value.__suppress_context__
    # Nothing ran after the lock was refused.
    assert [s for s in recorder.statements if not s.startswith("select")] == [
        "SET LOCAL lock_timeout = '500ms'"
    ]


@pytest.mark.parametrize("direction", ["upgrade", "downgrade"])
def test_any_other_error_is_raised_as_it_was(monkeypatch, direction):
    error = _operational_error("57014")
    recorder = _Recorder(fail_drop=error)
    with pytest.raises(sa.exc.OperationalError) as raised:
        _run(monkeypatch, direction, recorder)
    assert raised.value is error


# ---------------------------------------------------------------------------
# The downgrade
# ---------------------------------------------------------------------------
def test_without_a_databricks_connection_the_downgrade_puts_the_previous_text_back(
    monkeypatch,
):
    recorder = _Recorder(rows=[])
    _run(monkeypatch, "downgrade", recorder)
    assert recorder.statements == [
        "select databricks connections",
        *_expected(PREVIOUS),
    ]


def test_the_downgrade_refuses_names_the_connections_and_runs_nothing_else(
    monkeypatch,
):
    ids = [str(uuid.uuid4()) for _ in range(3)]
    recorder = _Recorder(rows=ids)
    with pytest.raises(RuntimeError) as raised:
        _run(monkeypatch, "downgrade", recorder)
    message = str(raised.value)
    assert message == _module()._refusal(ids)
    assert message.startswith(
        "modules_0008_databricks: refusing to downgrade: 3 warehouse "
        "connection(s) are Databricks connections ("
    )
    for connection_id in ids:
        assert connection_id in message
    assert "Delete those connections" in message
    assert "restore the backup taken before the upgrade" in message
    assert message.endswith("Nothing was changed.")
    assert "alembic_version" not in message
    assert recorder.statements == ["select databricks connections"]


def test_the_refusal_names_at_most_twenty_connections():
    ids = [f"id-{n:02d}" for n in range(23)]
    message = _module()._refusal(ids)
    assert "23 warehouse connection(s)" in message
    assert "id-19" in message and "id-20" not in message
    assert "and 3 more" in message


def test_the_downgrade_counts_only_databricks_connections():
    """The query the refusal rests on: ids of ``databricks`` rows, in order."""
    captured = []
    module = _module()
    recorder = SimpleNamespace(
        get_bind=lambda: SimpleNamespace(
            execute=lambda clause: captured.append(clause) or []
        )
    )
    original = module.op
    module.op = recorder
    try:
        assert module._databricks_connections() == []
    finally:
        module.op = original
    (clause,) = captured
    compiled = clause.compile(compile_kwargs={"literal_binds": True})
    text = str(compiled)
    assert "warehouse_type = 'databricks'" in text
    assert "ORDER BY" in text and "warehouse_connections" in text


def test_the_downgrade_is_refused_as_sql(monkeypatch):
    recorder = _Recorder(as_sql=True)
    with pytest.raises(RuntimeError) as raised:
        _run(monkeypatch, "downgrade", recorder)
    assert str(raised.value) == _module()._OFFLINE_REFUSAL
    assert "without --sql" in str(raised.value)
    assert recorder.statements == []


def test_only_the_warehouse_analysis_routes_read_warehouse_connections():
    """The table this revision holds through 0.53.0's upgrade is read by no SDK
    route: of every route module, the core's and the modules', only the
    warehouse analysis endpoints name it or its model."""
    roots = (
        REPO_ROOT / "backend" / "app" / "api",
        REPO_ROOT / "modules" / "backend" / "app" / "api",
    )
    pattern = re.compile(r"\bWarehouseConnection\b|\bwarehouse_connections\b")
    naming = sorted(
        path.relative_to(REPO_ROOT).as_posix()
        for root in roots
        for path in root.rglob("*.py")
        if pattern.search(path.read_text(encoding="utf-8"))
    )
    assert naming == ["modules/backend/app/api/v1/endpoints/warehouse_analysis.py"]


#: The database test files of this revision, and how many tests each defines.
DATABASE_TESTS = {
    "backend/tests/integration/database/test_modules_0008_transitions.py": 9,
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
