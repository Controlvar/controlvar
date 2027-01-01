"""``modules_0007_sso_client_secret``, read without a database.

* Its id fits ``alembic_version.version_num`` (32 characters), its
  ``down_revision`` is the literal ``modules_0006_saml_requests``, and the
  modules branch's head extends it.
* Its key is the committed derivation ``test_sso_secret.py`` pins the helper
  to, and a token either side makes opens on the other.
* Its one application import: ``from backend.app.core.config import
  settings``, inside ``upgrade()`` and ``downgrade()`` only, with
  ``SECRET_KEY`` the only attribute read (:func:`import_problems`, with its
  plants).
* The one bound: ``_LOCK_TIMEOUT`` is ``500ms`` (never 0), typed once; one
  ``SET LOCAL`` of it, the revision's first statement, the reset its last;
  the lock it bounds is ``ACCESS EXCLUSIVE`` on ``sso_configs``; and 0.51.0's
  budget map declares the same half second.
* The upgrade adds the column only when it is absent, encrypts each stored
  value and empties ``client_secret``, and does nothing but log one line when
  ``sso_configs`` is absent.
* The downgrade reads only rows whose ``client_secret`` is NULL, puts those
  back and drops the column with ``op.drop_column``; while one cannot be
  opened it refuses, names the configurations and runs nothing else.
* A lock timeout (SQLSTATE 55P03) becomes the revision's refusal in each
  direction; any other error is raised as it was.
* Offline mode is refused in both directions.
* The database tests of this revision are all collected and none is skipped.
"""

from __future__ import annotations

import ast
import importlib.util
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import List, Optional

import pytest
import sqlalchemy as sa

from backend.app.core.config import settings
from backend.tests.unit.db.test_upgrade_lock_budget import _script, release
from modules.backend.app.core import sso_secret
from modules.backend.app.models.sso_config import SSOConfig
from modules.backend.tests.unit.core.test_sso_secret import (
    EXPECTED_DERIVATION,
    FIXED,
    OTHER,
)

pytestmark = [pytest.mark.unit, pytest.mark.regression]

REVISION = "modules_0007_sso_client_secret"
REPO_ROOT = Path(__file__).resolve().parents[5]


def _path() -> Path:
    return Path(_script().get_revision(REVISION).path)


def _source() -> str:
    return _path().read_text(encoding="utf-8")


def _module():
    spec = importlib.util.spec_from_file_location("sso_client_secret_revision", _path())
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _made_up() -> str:
    return f"made-up-{uuid.uuid4().hex}"


def test_it_extends_modules_0006_saml_requests_and_fits_the_version_table():
    revision = _script().get_revision(REVISION)
    # Kept literal on purpose: a re-point changes this line, every
    # MODULES_HEAD pin and the documented downgrade target together.
    assert revision.down_revision == "modules_0006_saml_requests"
    assert revision.revision == REVISION
    assert len(revision.revision) <= 32


def test_the_modules_branch_head_extends_it():
    # It was the head until modules_0008_databricks extended it.
    script = _script()
    heads = set(script.get_heads())
    assert REVISION not in heads
    assert len(heads) == 2, heads
    child = script.get_revision("modules_0008_databricks")
    assert child.down_revision == REVISION
    (modules_head,) = [h for h in heads if h.startswith("modules_")]
    assert child.revision in {
        r.revision for r in script.walk_revisions("base", modules_head)
    }


# ---------------------------------------------------------------------------
# The key
# ---------------------------------------------------------------------------
def test_the_revisions_key_is_the_committed_derivation():
    module = _module()
    assert module._INFO == b"controlvar-sso-client-secret-v1"
    assert module._derive(FIXED).hex() == EXPECTED_DERIVATION


def test_the_derivation_reads_nothing_but_its_argument(monkeypatch):
    module = _module()
    monkeypatch.setattr(settings, "SECRET_KEY", OTHER)
    assert module._derive(FIXED).hex() == EXPECTED_DERIVATION


def test_the_revision_and_the_helper_open_each_others_tokens():
    module = _module()
    secret = _made_up()
    from_revision = module._fernet(FIXED).encrypt(secret.encode()).decode("ascii")
    assert sso_secret.open_secret(from_revision, FIXED) == secret
    from_helper = sso_secret.seal(secret, FIXED).encode("ascii")
    assert module._fernet(FIXED).decrypt(from_helper) == secret.encode()


# ---------------------------------------------------------------------------
# The one application import
# ---------------------------------------------------------------------------
#: The roots of the application's own packages.
_APPLICATION_ROOTS = ("backend", "modules")
_ALLOWED_IMPORT = ("backend.app.core.config", ("settings",))
_ALLOWED_FUNCTIONS = ("downgrade", "upgrade")
_ALLOWED_ATTRIBUTES = {"SECRET_KEY"}


def _imports(node: ast.AST) -> List[tuple]:
    """Every import under *node* of an application package, as
    ``(module, names)``."""
    found = []
    for child in ast.walk(node):
        if isinstance(child, ast.ImportFrom):
            module = child.module or ""
            if child.level or module.split(".")[0] in _APPLICATION_ROOTS:
                names = tuple(alias.asname or alias.name for alias in child.names)
                found.append((module, names))
        elif isinstance(child, ast.Import):
            for alias in child.names:
                if alias.name.split(".")[0] in _APPLICATION_ROOTS:
                    found.append((alias.name, (alias.asname or alias.name,)))
    return found


def import_problems(source: str) -> List[str]:
    """What breaks the rule in *source*: the revision's only application
    import is ``settings``, inside ``upgrade()`` and ``downgrade()``, and the
    only thing read from it is ``SECRET_KEY``."""
    tree = ast.parse(source)
    problems: List[str] = []
    functions = {
        node.name: node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    inside = []
    for name in _ALLOWED_FUNCTIONS:
        found = _imports(functions[name]) if name in functions else []
        if found != [_ALLOWED_IMPORT]:
            problems.append(f"{name}() imports {found}")
        inside.extend(found)
    everywhere = _imports(tree)
    if len(everywhere) != len(inside):
        problems.append(
            f"application imports outside upgrade() and downgrade(): {everywhere}"
        )
    reads = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Name) and node.id == "settings"
    ]
    attributes = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "settings"
    ]
    named = {node.attr for node in attributes}
    if named != _ALLOWED_ATTRIBUTES:
        problems.append(f"settings attributes read: {sorted(named)}")
    if len(reads) != len(attributes):
        problems.append("settings is used other than by reading an attribute of it")
    for call in ast.walk(tree):
        if (
            isinstance(call, ast.Call)
            and isinstance(call.func, ast.Name)
            and call.func.id in {"__import__", "import_module"}
        ):
            problems.append(f"{call.func.id}() call at line {call.lineno}")
    return problems


def test_settings_secret_key_is_the_revisions_only_application_import():
    assert import_problems(_source()) == []


_IMPORT_LINE = "    from backend.app.core.config import settings\n"
_READ = "_fernet(settings.SECRET_KEY)"


def _replace_first(source: str, old: str, new: str) -> str:
    assert old in source, old
    return source.replace(old, new, 1)


@pytest.mark.parametrize(
    "plant",
    [
        # A module-level import, the two inside the functions left as they are.
        lambda s: _replace_first(
            s, "import base64\n", "import base64\n" + _IMPORT_LINE.lstrip()
        ),
        # A second application import inside upgrade().
        lambda s: _replace_first(
            s,
            _IMPORT_LINE,
            _IMPORT_LINE + "    from backend.app.core import security\n",
        ),
        # The helper, which the revision must never import.
        lambda s: _replace_first(
            s,
            _IMPORT_LINE,
            _IMPORT_LINE + "    from modules.backend.app.core import sso_secret\n",
        ),
        # A second attribute.
        lambda s: _replace_first(
            s, _READ, "_fernet(settings.SECRET_KEY + settings.ALGORITHM)"
        ),
        # Another name for the same object.
        lambda s: _replace_first(s, _READ, "_fernet(str(settings))"),
        # The import gone from one of the two functions.
        lambda s: _replace_first(s, _IMPORT_LINE, ""),
        # A plain import of an application package.
        lambda s: _replace_first(
            s, "import base64\n", "import base64\nimport backend.app.core.config\n"
        ),
    ],
    ids=[
        "module-level",
        "second-import",
        "the-helper",
        "second-attribute",
        "settings-passed-on",
        "import-missing",
        "plain-import",
    ],
)
def test_each_planted_import_or_attribute_is_refused(plant):
    planted = plant(_source())
    assert planted != _source()
    assert import_problems(planted) != []


# ---------------------------------------------------------------------------
# Stand-ins for alembic's op and the connection
# ---------------------------------------------------------------------------
class _Result:
    def __init__(self, rows):
        self._rows = list(rows)

    def all(self):
        return list(self._rows)

    def first(self):
        return self._rows[0] if self._rows else None


class _Recorder:
    """Stands in for ``alembic.op``: records what a direction runs."""

    def __init__(
        self, rows=(), as_sql: bool = False, fail_lock=None, fail_update=None
    ) -> None:
        self.statements: list = []
        self.parameters: list = []
        self.added: list = []
        self.dropped: list = []
        self._rows = rows
        self._as_sql = as_sql
        self._fail_lock = fail_lock
        #: Given a statement and its parameters, the error an UPDATE raises.
        self._fail_update = fail_update

    def get_context(self):
        return SimpleNamespace(as_sql=self._as_sql)

    def get_bind(self):
        return SimpleNamespace(execute=self._execute)

    def _execute(self, clause, parameters=None):
        statement = str(clause)
        if statement.startswith("LOCK TABLE") and self._fail_lock is not None:
            raise self._fail_lock
        if statement.startswith("UPDATE") and self._fail_update is not None:
            raise self._fail_update(statement, parameters)
        self.statements.append(statement)
        self.parameters.append(parameters)
        return _Result(self._rows if statement.startswith("SELECT id") else ())

    def add_column(self, table, column, **kwargs):
        self.statements.append(f"add_column {table}.{column.name}")
        self.parameters.append(None)
        self.added.append((table, column, kwargs))

    def drop_column(self, table, column, **kwargs):
        self.statements.append(f"drop_column {table}.{column}")
        self.parameters.append(None)
        self.dropped.append((table, column, kwargs))


def _run(
    monkeypatch,
    direction: str,
    recorder: _Recorder,
    *,
    table: bool = True,
    column: bool = False,
    secret_key: str = FIXED,
    logged: Optional[list] = None,
):
    module = _module()
    monkeypatch.setattr(module, "op", recorder)
    if logged is not None:
        monkeypatch.setattr(
            module,
            "logger",
            SimpleNamespace(info=lambda text, *args: logged.append(text % args)),
        )
    monkeypatch.setattr(module, "_table_exists", lambda: table)
    monkeypatch.setattr(module, "_column_exists", lambda: column)
    monkeypatch.setattr(settings, "SECRET_KEY", secret_key)
    getattr(module, direction)()
    return module


def _updates(recorder: _Recorder) -> list:
    return [
        (statement, parameters)
        for statement, parameters in zip(recorder.statements, recorder.parameters)
        if statement.startswith("UPDATE")
    ]


# ---------------------------------------------------------------------------
# The bound
# ---------------------------------------------------------------------------
def test_the_bound_is_half_a_second_set_first_and_reset_last(monkeypatch):
    recorder = _Recorder()
    module = _run(monkeypatch, "upgrade", recorder)
    assert module._LOCK_TIMEOUT == "500ms"
    assert recorder.statements[0] == "SET LOCAL lock_timeout = '500ms'"
    assert recorder.statements[1] == (
        f'LOCK TABLE "{module._SCHEMA}"."sso_configs" IN ACCESS EXCLUSIVE MODE'
    )
    assert recorder.statements[-1] == "SET LOCAL lock_timeout TO DEFAULT"
    # One block: the bound is set once in a run, so the declared half second
    # is the whole of what the revision can wait.
    assert [s for s in recorder.statements if "lock_timeout" in s] == [
        recorder.statements[0],
        recorder.statements[-1],
    ]
    assert release("0.51.0").declared[REVISION] == 0.5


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


def _operational_error(pgcode: str) -> sa.exc.OperationalError:
    return sa.exc.OperationalError("LOCK TABLE", {}, SimpleNamespace(pgcode=pgcode))


@pytest.mark.parametrize(
    ("direction", "refusal", "last"),
    [
        ("upgrade", "_lock_refusal", "Run the upgrade again."),
        ("downgrade", "_downgrade_lock_refusal", "Run the downgrade again."),
    ],
)
def test_a_lock_timeout_refuses_with_the_rerun_message(
    monkeypatch, direction, refusal, last
):
    recorder = _Recorder(fail_lock=_operational_error("55P03"))
    with pytest.raises(RuntimeError) as raised:
        _run(monkeypatch, direction, recorder, column=direction == "downgrade")
    message = str(raised.value)
    assert message == getattr(_module(), refusal)()
    assert "sso_configs" in message
    assert "500ms" in message
    assert message.splitlines()[-1].endswith(last)
    # #238: never tell an operator to touch the version table.
    assert "alembic_version" not in message
    assert raised.value.__cause__ is None and raised.value.__suppress_context__
    # Nothing ran after the lock was refused.
    assert recorder.statements == ["SET LOCAL lock_timeout = '500ms'"]


@pytest.mark.parametrize("direction", ["upgrade", "downgrade"])
def test_any_other_error_is_raised_as_it_was(monkeypatch, direction):
    error = _operational_error("57014")
    recorder = _Recorder(fail_lock=error)
    with pytest.raises(sa.exc.OperationalError) as raised:
        _run(monkeypatch, direction, recorder, column=direction == "downgrade")
    assert raised.value is error


# ---------------------------------------------------------------------------
# The upgrade
# ---------------------------------------------------------------------------
def test_the_upgrade_adds_the_models_column_only_when_it_is_absent(monkeypatch):
    absent = _Recorder()
    module = _run(monkeypatch, "upgrade", absent, column=False)
    ((table, column, kwargs),) = absent.added
    model = SSOConfig.__table__.c["client_secret_ciphertext"]
    assert table == "sso_configs" == SSOConfig.__tablename__
    assert column.name == model.name
    assert type(column.type).__name__ == type(model.type).__name__ == "Text"
    assert column.nullable and model.nullable
    assert column.server_default is None and model.server_default is None
    assert kwargs == {"schema": module._SCHEMA}

    present = _Recorder()
    _run(monkeypatch, "upgrade", present, column=True)
    assert present.added == []


def test_the_upgrade_encrypts_each_value_and_empties_the_earlier_column(monkeypatch):
    secret, with_value, emptied = _made_up(), uuid.uuid4(), uuid.uuid4()
    recorder = _Recorder(rows=[(with_value, secret), (emptied, "")])
    module = _run(monkeypatch, "upgrade", recorder)
    table = f'"{module._SCHEMA}"."sso_configs"'
    (select,) = [s for s in recorder.statements if s.startswith("SELECT id")]
    assert select == (
        f"SELECT id, client_secret FROM {table} "
        "WHERE client_secret IS NOT NULL ORDER BY id"
    )
    (first, first_values), (second, second_values) = _updates(recorder)
    assert first == (
        f"UPDATE {table} SET client_secret_ciphertext = :token, "
        "client_secret = NULL WHERE id = :id"
    )
    assert first_values["id"] == with_value
    assert secret not in first_values["token"]
    # Opened by the helper, never by the revision's own copy.
    assert sso_secret.open_secret(first_values["token"], FIXED) == secret
    assert second == f"UPDATE {table} SET client_secret = NULL WHERE id = :id"
    assert second_values == {"id": emptied}


def test_with_the_table_absent_the_upgrade_logs_one_line_and_does_nothing(
    monkeypatch,
):
    recorder, logged = _Recorder(), []
    module = _run(monkeypatch, "upgrade", recorder, table=False, logged=logged)
    assert recorder.statements == [] and recorder.added == []
    assert logged == [module._TABLE_ABSENT % module._SCHEMA]
    assert "sso_configs is absent" in logged[0]
    assert _module().logger.name == "alembic.runtime.migration"


# ---------------------------------------------------------------------------
# The downgrade
# ---------------------------------------------------------------------------
def _token(secret: str, secret_key: str = FIXED) -> str:
    """Encrypted by the helper, never by the revision's own copy."""
    return sso_secret.seal(secret, secret_key)


def test_the_downgrade_puts_each_secret_back_and_drops_the_column(monkeypatch):
    first, second = _made_up(), "s" * 1024
    ids = [uuid.uuid4(), uuid.uuid4()]
    recorder = _Recorder(rows=[(ids[0], _token(first)), (ids[1], _token(second))])
    module = _run(monkeypatch, "downgrade", recorder, column=True)
    table = f'"{module._SCHEMA}"."sso_configs"'
    (select,) = [s for s in recorder.statements if s.startswith("SELECT id")]
    # Only rows whose earlier column is NULL are read at all.
    assert select == (
        f"SELECT id, client_secret_ciphertext FROM {table} WHERE client_secret "
        "IS NULL AND client_secret_ciphertext IS NOT NULL ORDER BY id"
    )
    assert _updates(recorder) == [
        (
            f"UPDATE {table} SET client_secret = :secret WHERE id = :id",
            {"secret": value, "id": config_id},
        )
        for config_id, value in zip(ids, (first, second))
    ]
    # ``op.drop_column``: the call the documented-downgrade reader looks for.
    assert recorder.dropped == [
        ("sso_configs", "client_secret_ciphertext", {"schema": module._SCHEMA})
    ]
    assert recorder.statements[0] == "SET LOCAL lock_timeout = '500ms'"
    assert recorder.statements[-2:] == [
        "drop_column sso_configs.client_secret_ciphertext",
        "SET LOCAL lock_timeout TO DEFAULT",
    ]


@pytest.mark.parametrize(
    "unreadable",
    [
        lambda: _token(_made_up(), OTHER),
        lambda: "not a token",
        # Opens, but is longer than the earlier column holds.
        lambda: _token("s" * 1025),
        # Opens, but holds a character no text column stores.
        lambda: _token("made-up\x00value"),
    ],
    ids=["another-key", "not-a-token", "too-long", "nul"],
)
def test_the_downgrade_refuses_and_runs_nothing_while_one_secret_cannot_be_put_back(
    monkeypatch, unreadable
):
    good, bad = uuid.uuid4(), uuid.uuid4()
    token = unreadable()
    recorder = _Recorder(rows=[(good, _token(_made_up())), (bad, token)])
    with pytest.raises(RuntimeError) as raised:
        _run(monkeypatch, "downgrade", recorder, column=True)
    message = str(raised.value)
    assert message == _module()._unreadable_refusal([str(bad)])
    assert str(bad) in message and str(good) not in message
    assert "again through the API" in message
    assert message.endswith("Nothing was changed.")
    # #238, and nothing of the stored value.
    assert "alembic_version" not in message
    assert token not in message and token[:16] not in message
    assert _updates(recorder) == [] and recorder.dropped == []


def test_the_refusal_names_at_most_twenty_configurations():
    module = _module()
    ids = [str(uuid.uuid4()) for _ in range(23)]
    message = module._unreadable_refusal(ids)
    assert module._NAMED == 20
    assert [i for i in ids if i in message] == ids[:20]
    assert "23 SSO configuration(s)" in message
    assert ", and 3 more)" in message
    assert " more)" not in module._unreadable_refusal(ids[:20])


@pytest.mark.parametrize("missing", ["table", "column"])
def test_the_downgrade_does_nothing_without_the_table_or_the_column(
    monkeypatch, missing
):
    recorder = _Recorder()
    _run(
        monkeypatch,
        "downgrade",
        recorder,
        table=missing != "table",
        column=False,
    )
    assert recorder.statements == [] and recorder.dropped == []


@pytest.mark.parametrize("sqlstate", ["P0001", None], ids=["sqlstate", "none"])
def test_a_database_error_on_the_downgrades_write_names_the_configuration_only(
    monkeypatch, sqlstate
):
    """The statement that puts a client secret back carries it as a
    parameter, and the database's own error prints a statement's parameters.
    The downgrade raises its own instead: the configuration's id and the
    SQLSTATE, with the first error neither chained nor shown."""
    secret, config_id = _made_up(), uuid.uuid4()
    raised_by_the_database = []

    def fail(statement, parameters):
        error = sa.exc.DBAPIError(
            statement, parameters, SimpleNamespace(pgcode=sqlstate)
        )
        raised_by_the_database.append(error)
        return error

    recorder = _Recorder(rows=[(config_id, _token(secret))], fail_update=fail)
    with pytest.raises(RuntimeError) as raised:
        _run(monkeypatch, "downgrade", recorder, column=True)

    # The control: the error this replaces does carry the parameter.
    (first,) = raised_by_the_database
    assert secret in str(first)
    message = str(raised.value)
    assert message == _module()._write_refusal(str(config_id), sqlstate)
    assert str(config_id) in message
    assert f"SQLSTATE {sqlstate or 'unknown'}" in message
    assert secret not in message and secret not in repr(raised.value)
    assert message.endswith("Run the downgrade again.")
    assert "alembic_version" not in message
    # Raised after the handler ended: the first error, which holds the
    # parameter, is neither its cause nor its context.
    assert raised.value.__cause__ is None and raised.value.__context__ is None
    assert recorder.dropped == []


# ---------------------------------------------------------------------------
# Offline mode
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("direction", ["upgrade", "downgrade"])
def test_offline_mode_is_refused(monkeypatch, direction):
    recorder = _Recorder(as_sql=True)
    with pytest.raises(RuntimeError) as raised:
        _run(monkeypatch, direction, recorder, column=True)
    assert str(raised.value) == _module()._OFFLINE_REFUSAL
    assert "without --sql" in str(raised.value)
    assert recorder.statements == []
    assert recorder.added == [] and recorder.dropped == []


#: The database test files of this revision, and how many tests each defines.
DATABASE_TESTS = {
    "backend/tests/integration/database/test_modules_0007_transitions.py": 14,
    "modules/backend/tests/integration/api/test_sso_client_secret_storage.py": 13,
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
