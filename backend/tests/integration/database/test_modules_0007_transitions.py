"""``modules_0007_sso_client_secret`` across the databases it can meet.

The revision adds ``sso_configs.client_secret_ciphertext`` when it is absent,
encrypts every stored ``client_secret`` into it and sets ``client_secret`` to
NULL. Each transition runs as the deployment runs it -- raw ``alembic upgrade
heads`` or ``downgrade`` in a subprocess, with the deployment's ``SECRET_KEY``
in its environment -- and every secret here is made when the test runs.

What is pinned:

1. a database the previous full release left at ``modules_0006_saml_requests``
   (its own bootstrap: this tree without the revision and with that release's
   model, so the column is absent), holding five kinds of row, upgrades:
   ``client_secret`` is NULL on every row, each secret opens from its token
   with the application's helper, an empty or absent secret has no token, the
   SAML row and every other column are untouched, the ``alembic_version`` rows
   are this release's and autogenerate is empty;
2. a core database opened by the full image: the revision logs that the table
   is absent and leaves it to the model, and the table then equals a fresh
   full bootstrap's;
3. the migrated table is what a fresh full bootstrap builds, column for
   column, in order;
4. a bootstrapped database rewound to the previous revision replays it: the
   column is already there, a token already stored is left alone, and a value
   the previous release wrote beside an older token is encrypted in its place;
5. the upgrade, held before its commit, locks ``sso_configs`` and
   ``alembic_version`` and no other table, with or without the column to add;
6. another session holding ``sso_configs`` ends the upgrade with the
   revision's refusal, and nothing is applied;
7. ``downgrade modules_0006_saml_requests`` puts every secret back, the
   longest one whole, and drops the column; an upgrade afterwards encrypts
   them again;
   a database error on the write that puts a secret back ends the
   downgrade with the configuration's id and the SQLSTATE, the secret
   nowhere in its output, and nothing changed;
8. with one secret encrypted under another ``SECRET_KEY`` the downgrade
   refuses, names that configuration and what to do, and changes nothing;
   once that secret is stored again under this key it runs;
9. a value the previous release wrote after the upgrade survives the
   downgrade, whatever token lies beside it, and no configuration is named;
10. ``--sql`` is refused in both directions and emits nothing;
11. the previous release refuses the upgraded database and names the modules
    head it records; after the downgrade it starts, its own model matches the
    table again, and the secret it reads is the original.
"""

from __future__ import annotations

import importlib
import importlib.util
import uuid
from pathlib import Path

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session

from backend.app.db import bootstrap
from backend.tests.integration.database import lock_capture, tree_profiles
from backend.tests.integration.database.tree_profiles import CORE, FULL

pytestmark = [pytest.mark.integration, pytest.mark.modules]

CORE_HEAD = tree_profiles.CORE_HEAD
#: The modules head of the previous full release, and this revision's parent.
PREVIOUS_MODULES_HEAD = "modules_0006_saml_requests"
#: This revision.
MODULES_0007 = "modules_0007_sso_client_secret"
#: The modules branch's head: this revision until a later one extends it.
#: ``upgrade heads`` runs on to the head, and a downgrade to
#: :data:`PREVIOUS_MODULES_HEAD` unapplies this revision and every later one.
MODULES_HEAD = tree_profiles.MODULES_HEAD
PREVIOUS_FULL_HEADS = {CORE_HEAD, PREVIOUS_MODULES_HEAD}
#: A full database with this revision applied and nothing after it.
AT_REVISION_HEADS = {CORE_HEAD, MODULES_0007}
FULL_HEADS = {CORE_HEAD, MODULES_HEAD}

TABLE = "sso_configs"
#: The column the previous release reads and writes, and the one this
#: revision adds.
EARLIER = "client_secret"
COLUMN = "client_secret_ciphertext"

#: The deployment's SECRET_KEY for a run of this module, and another one.
#: Made when the module is imported: no key is written down anywhere.
KEY = f"transitions-{uuid.uuid4().hex}{uuid.uuid4().hex[:12]}"
OTHER_KEY = f"another-key-{uuid.uuid4().hex}{uuid.uuid4().hex[:12]}"

#: The two columns as PostgreSQL describes them after either path:
#: (``format_type``, NOT NULL, default).
EXPECTED_SECRET_COLUMNS = {
    EARLIER: ("character varying(1024)", False, None),
    COLUMN: ("text", False, None),
}

#: What the upgrade locks among the tables that exist before it runs
#: (``lock_capture.BOOKKEEPING`` adds alembic's own two modes): the table
#: itself, exclusively, then the reads and writes of its rows.
DECLARED_LOCKS = {
    TABLE: {"AccessExclusiveLock", "AccessShareLock", "RowExclusiveLock"},
}
#: Planted after the revision's own steps: a lock on another table.
LOCKS_ANOTHER_TABLE = (
    "_op.get_bind().exec_driver_sql(\n"
    "    f'LOCK TABLE \"{_schema}\".users IN SHARE MODE'\n"
    ")"
)

#: Each online leg's own bound on any one statement of the upgrade: a wait the
#: revision did not bound ends here (57014), never in a hung test.
LEG_STATEMENT_TIMEOUT = "-c statement_timeout=5s"

MIGRATED = "migrated"
BOOTSTRAPPED = "bootstrapped"
ORIGINS = pytest.mark.parametrize("origin", [MIGRATED, BOOTSTRAPPED])

#: Paths and module names under the modules, built from parts: a string
#: literal naming one would be a core -> module crossing for
#: ``test_core_boundary.py``.
_MODULES_APP = ("modules", "backend", "app")
_VERSIONS = (*_MODULES_APP, "db", "migrations", "versions")
_REVISION_FILE = (*_VERSIONS, f"{MODULES_0007}.py")
_MODEL_FILE = (*_MODULES_APP, "models", "sso_config.py")
_HELPER = ".".join((*_MODULES_APP, "core", "sso_secret"))
_MODEL = ".".join((*_MODULES_APP, "models", "sso_config"))

#: The model as this release declares the two columns, and as the previous
#: release declared the one it had.
_THIS_MODEL_EARLIER = '    client_secret_plaintext = Column("client_secret", String(1024), nullable=True)\n'
_PREVIOUS_MODEL_EARLIER = "    client_secret = Column(String(1024), nullable=True)\n"
_THIS_MODEL_COLUMN = "    client_secret_ciphertext = Column(Text, nullable=True)\n"
_PROPERTY_START = "    @property\n    def client_secret(self)"
_PROPERTY_END = "    def __repr__(self)"


# ---------------------------------------------------------------------------
# Fixtures and helpers
# ---------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def deployment_secret_key(monkeypatch):
    """Every subprocess a test starts inherits the deployment's SECRET_KEY,
    the held run of the lock capture included."""
    monkeypatch.setenv("SECRET_KEY", KEY)


@pytest.fixture
def scratch_schema(test_db):
    schema = f"oidc0007_{uuid.uuid4().hex[:8]}"
    try:
        yield schema
    finally:
        with test_db.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}_ref" CASCADE'))


@pytest.fixture
def full_tree():
    return tree_profiles.tree_for(FULL, None)


@pytest.fixture
def core_tree(tmp_path):
    return tree_profiles.tree_for(CORE, tmp_path)


def _helper():
    """The application's own helper, which opens and makes tokens here so
    that the revision's copy of the key is checked against it, not itself."""
    return importlib.import_module(_HELPER)


def _read_by_this_release(engine, schema: str) -> int:
    """How many configurations this release's own model reads from
    *schema*: the query every single sign-on and configuration route
    starts with."""
    model = importlib.import_module(_MODEL).SSOConfig
    translated = engine.execution_options(
        schema_translate_map={model.__table__.schema: schema}
    )
    with Session(translated) as session:
        return len(session.query(model).all())


def _made_up(length: int = 0) -> str:
    """A client secret for one test, made when it runs; *length* characters
    when given."""
    value = f"made-up-{uuid.uuid4().hex}"
    return (value * (length // len(value) + 1))[:length] if length else value


def _ok(result) -> None:
    assert result.returncode == 0, (result.stdout[-2000:], result.stderr[-3000:])


def _rows(engine, schema: str) -> set[str]:
    return bootstrap.recorded_revisions(engine, schema)


def _report(label: str, engine, schema: str) -> None:
    """The ``alembic_version`` rows after a step, printed for the record."""
    print(f"[{label}] alembic_version: {sorted(_rows(engine, schema))}")


def _stamp(engine, schema: str, rows: set[str]) -> None:
    with engine.begin() as conn:
        conn.execute(text(f'DELETE FROM "{schema}".alembic_version'))
        for revision in sorted(rows):
            conn.execute(
                text(f'INSERT INTO "{schema}".alembic_version VALUES (:rev)'),
                {"rev": revision},
            )


def _columns(engine, schema: str) -> list[tuple]:
    """Every column of the table, in order: name, type, NOT NULL, default."""
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT a.attname, format_type(a.atttypid, a.atttypmod), "
                "a.attnotnull, pg_get_expr(d.adbin, d.adrelid) "
                "FROM pg_attribute a "
                "JOIN pg_class t ON t.oid = a.attrelid "
                "JOIN pg_namespace n ON n.oid = t.relnamespace "
                "LEFT JOIN pg_attrdef d "
                "ON d.adrelid = a.attrelid AND d.adnum = a.attnum "
                "WHERE n.nspname = :s AND t.relname = :t AND a.attnum > 0 "
                "AND NOT a.attisdropped ORDER BY a.attnum"
            ),
            {"s": schema, "t": TABLE},
        ).all()
    return [
        (name, kind.replace(f"{schema}.", "<schema>."), notnull, default)
        for name, kind, notnull, default in rows
    ]


def _has_column(engine, schema: str) -> bool:
    return COLUMN in {name for name, *_ in _columns(engine, schema)}


def _stored(engine, schema: str) -> dict:
    """Every row of the table, whole, by id."""
    with engine.connect() as conn:
        rows = conn.execute(
            text(f'SELECT to_jsonb(t) FROM "{schema}".{TABLE} t')
        ).scalars()
        return {row["id"]: row for row in rows}


def _other_columns(rows: dict) -> dict:
    """*rows* without the two columns the revision writes."""
    return {
        config_id: {k: v for k, v in row.items() if k not in (EARLIER, COLUMN)}
        for config_id, row in rows.items()
    }


def _insert(
    engine,
    schema: str,
    *,
    secret=None,
    token=None,
    provider: str = "OKTA",
    with_token_column: bool = True,
) -> str:
    """One configuration, written by SQL; returns its id."""
    config_id = str(uuid.uuid4())
    columns = (
        "id, org_name, org_domain, provider_type, entity_id, sso_url, "
        f"x509_certificate, role_mapping, is_enforced, is_active, {EARLIER}"
    )
    values = (
        ":id, :name, :domain, :provider, :entity, :url, :certificate, "
        "CAST(:mapping AS jsonb), false, true, :secret"
    )
    if with_token_column:
        columns += f", {COLUMN}"
        values += ", :token"
    saml = provider == "SAML"
    with engine.begin() as conn:
        conn.execute(
            text(f'INSERT INTO "{schema}".{TABLE} ({columns}) VALUES ({values})'),
            {
                "id": config_id,
                "name": f"Organisation {config_id[:8]}",
                "domain": f"{config_id[:8]}.example.com",
                "provider": provider,
                "entity": "https://idp.example.com/entity" if saml else "client-id",
                "url": "https://idp.example.com/sso",
                "certificate": "not-a-certificate" if saml else None,
                "mapping": '{"admins": "admin"}',
                "secret": secret,
                "token": token,
            },
        )
    return config_id


def _set(engine, schema: str, config_id: str, **columns) -> None:
    """A raw UPDATE of one row: what another release, or a test, writes."""
    assignments = ", ".join(f"{name} = :{name}" for name in columns)
    with engine.begin() as conn:
        conn.execute(
            text(f'UPDATE "{schema}".{TABLE} SET {assignments} WHERE id = :id'),
            {**columns, "id": config_id},
        )


def _previous_full_release(tmp_path) -> Path:
    """The previous full release: this tree without this revision and every
    one added after it (each one's ``down_revision`` names the one before
    it), and with the model as that release declared it (one
    ``client_secret`` column, no property), so its bootstrap builds the table
    without the new column."""
    tree = tree_profiles.full_tree(tmp_path / "previous-full-release")
    chain = tree_profiles.MODULES_CHAIN
    for revision in chain[chain.index(MODULES_0007) :]:
        tree.joinpath(*_VERSIONS, f"{revision}.py").unlink()
    model = tree.joinpath(*_MODEL_FILE)
    source = model.read_text(encoding="utf-8")
    for anchor in (
        _THIS_MODEL_EARLIER,
        _THIS_MODEL_COLUMN,
        _PROPERTY_START,
        _PROPERTY_END,
    ):
        assert source.count(anchor) == 1, f"the model moved: {anchor!r}"
    start, end = source.index(_PROPERTY_START), source.index(_PROPERTY_END)
    source = source[:start] + source[end:]
    source = source.replace(_THIS_MODEL_EARLIER, _PREVIOUS_MODEL_EARLIER)
    source = source.replace(_THIS_MODEL_COLUMN, "")
    model.write_text(source, encoding="utf-8")
    return tree


def _at_previous_release(engine, schema: str, tmp_path) -> Path:
    """What the previous full release left: its own bootstrap, at
    ``modules_0006_saml_requests``, the table without the new column."""
    previous = _previous_full_release(tmp_path)
    _ok(tree_profiles.bootstrap_schema(previous, schema))
    assert _rows(engine, schema) == PREVIOUS_FULL_HEADS
    assert not _has_column(engine, schema)
    return previous


def _autogenerate_is_empty(tree, schema: str, tmp_path) -> None:
    autogenerated = tree_profiles.autogenerate(
        tree, schema, tmp_path, head="modules@head"
    )
    assert autogenerated.body is not None, autogenerated.describe()
    assert autogenerated.operations == [], autogenerated.describe()


def _load_revision(schema: str):
    """This revision's module, its schema pointed at *schema*."""
    path = tree_profiles.REPO_ROOT.joinpath(*_REVISION_FILE)
    spec = importlib.util.spec_from_file_location("sso_client_secret_revision", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module._SCHEMA = schema
    return module


def _upgraded_with(engine, schema: str, full_tree, tmp_path, origin: str, secrets):
    """A full database at this tree's heads holding one OIDC configuration
    per secret, built the *origin* way; returns their ids, in order.

    **migrated**: the previous release's database with the secrets in
    ``client_secret``, upgraded. **bootstrapped**: a fresh full bootstrap,
    each secret stored as this release stores it, its token made by the
    application's helper.
    """
    if origin == MIGRATED:
        _at_previous_release(engine, schema, tmp_path)
        ids = [
            _insert(engine, schema, secret=secret, with_token_column=False)
            for secret in secrets
        ]
        _ok(tree_profiles.alembic(full_tree, schema, "upgrade", "heads"))
    else:
        _ok(tree_profiles.bootstrap_schema(full_tree, schema))
        ids = [
            _insert(engine, schema, token=_helper().seal(secret, KEY))
            for secret in secrets
        ]
    assert _rows(engine, schema) == FULL_HEADS
    stored = _stored(engine, schema)
    assert all(stored[config_id][EARLIER] is None for config_id in ids)
    return ids


# ---------------------------------------------------------------------------
# 1. The upgrade every existing full deployment takes
# ---------------------------------------------------------------------------
@pytest.mark.regression
def test_a_database_at_the_previous_release_has_every_secret_encrypted(
    test_db, scratch_schema, full_tree, tmp_path
):
    _at_previous_release(test_db, scratch_schema, tmp_path)
    secret, longest = _made_up(), _made_up(1024)
    kinds = {
        "secret": _insert(
            test_db, scratch_schema, secret=secret, with_token_column=False
        ),
        "empty": _insert(test_db, scratch_schema, secret="", with_token_column=False),
        "none": _insert(test_db, scratch_schema, with_token_column=False),
        "longest": _insert(
            test_db, scratch_schema, secret=longest, with_token_column=False
        ),
        "saml": _insert(
            test_db, scratch_schema, provider="SAML", with_token_column=False
        ),
    }
    before = _stored(test_db, scratch_schema)
    _report("previous release", test_db, scratch_schema)

    _ok(tree_profiles.alembic(full_tree, scratch_schema, "upgrade", "heads"))
    _report("after upgrade heads", test_db, scratch_schema)

    after = _stored(test_db, scratch_schema)
    for kind, config_id in kinds.items():
        row = after[config_id]
        print(
            f"{kind}: client_secret IS NULL = {row[EARLIER] is None}, "
            f"token length = {len(row[COLUMN]) if row[COLUMN] else None}"
        )
    # Nothing is left in the earlier column, on any row.
    assert [row[EARLIER] for row in after.values()] == [None] * 5
    # Each secret opens from its token, with the application's helper.
    opened = _helper().open_secret
    assert opened(after[kinds["secret"]][COLUMN], KEY) == secret
    assert opened(after[kinds["longest"]][COLUMN], KEY) == longest
    assert len(after[kinds["longest"]][COLUMN]) == 1464
    assert secret not in after[kinds["secret"]][COLUMN]
    # No secret, no token.
    for kind in ("empty", "none", "saml"):
        assert after[kinds[kind]][COLUMN] is None, kind
    # The SAML row, and every other column of every row, are as they were.
    assert {k: v for k, v in after[kinds["saml"]].items() if k != COLUMN} == (
        before[kinds["saml"]]
    )
    assert _other_columns(after) == _other_columns(before)

    assert _rows(test_db, scratch_schema) == FULL_HEADS
    _autogenerate_is_empty(full_tree, scratch_schema, tmp_path)


# ---------------------------------------------------------------------------
# 2. A core database opened by the full image
# ---------------------------------------------------------------------------
@pytest.mark.regression
def test_a_core_database_opened_by_the_full_image_gets_the_column_from_the_model(
    test_db, scratch_schema, core_tree, full_tree, tmp_path
):
    """A core database has no ``sso_configs`` while the modules branch runs:
    the revision says so, once, and does nothing; the module-table reconcile
    then creates the table from the model, with the column."""
    _ok(tree_profiles.bootstrap_schema(core_tree, scratch_schema))
    assert _rows(test_db, scratch_schema) == {CORE_HEAD}
    assert TABLE not in set(inspect(test_db).get_table_names(schema=scratch_schema))

    upgrade = tree_profiles.alembic(full_tree, scratch_schema, "upgrade", "heads")
    _ok(upgrade)
    _report("after full upgrade heads", test_db, scratch_schema)

    absent = _load_revision(scratch_schema)._TABLE_ABSENT % scratch_schema
    assert upgrade.stderr.count(absent) == 1, upgrade.stderr[-3000:]
    assert _rows(test_db, scratch_schema) == FULL_HEADS
    reference = f"{scratch_schema}_ref"
    _ok(tree_profiles.bootstrap_schema(full_tree, reference))
    assert _columns(test_db, scratch_schema) == _columns(test_db, reference)
    assert _has_column(test_db, scratch_schema)
    _autogenerate_is_empty(full_tree, scratch_schema, tmp_path)


# ---------------------------------------------------------------------------
# 3. The model's table
# ---------------------------------------------------------------------------
@pytest.mark.regression
def test_the_migrated_table_is_what_a_fresh_full_bootstrap_builds(
    test_db, scratch_schema, full_tree, tmp_path
):
    """Autogenerate compares no column order, so a model and a migration that
    disagree on it would pass everything else."""
    _at_previous_release(test_db, scratch_schema, tmp_path)
    _ok(tree_profiles.alembic(full_tree, scratch_schema, "upgrade", "heads"))
    reference = f"{scratch_schema}_ref"
    _ok(tree_profiles.bootstrap_schema(full_tree, reference))

    migrated = _columns(test_db, scratch_schema)
    assert migrated == _columns(test_db, reference)
    assert migrated[-1][0] == COLUMN
    described = {name: rest for name, *rest in migrated}
    for name, expected in EXPECTED_SECRET_COLUMNS.items():
        assert tuple(described[name]) == expected, name


# ---------------------------------------------------------------------------
# 4. The replay: the column is already there
# ---------------------------------------------------------------------------
@pytest.mark.regression
def test_a_bootstrapped_database_rewound_to_the_previous_revision_replays_it(
    test_db, scratch_schema, full_tree
):
    """A fresh full bootstrap builds the column from the model and stamps the
    head; rewound, the upgrade meets the column and must not add it again. A
    token already stored stays as it is; a value in the earlier column, which
    only the previous release writes, replaces the older token beside it."""
    _ok(tree_profiles.bootstrap_schema(full_tree, scratch_schema))
    kept_secret, newer = _made_up(), _made_up()
    kept = _insert(test_db, scratch_schema, token=_helper().seal(kept_secret, KEY))
    rewritten = _insert(
        test_db,
        scratch_schema,
        secret=newer,
        token=_helper().seal(_made_up(), KEY),
    )
    before = _stored(test_db, scratch_schema)
    _stamp(test_db, scratch_schema, PREVIOUS_FULL_HEADS)

    _ok(tree_profiles.alembic(full_tree, scratch_schema, "upgrade", "heads"))
    _report("after the replay", test_db, scratch_schema)

    assert _rows(test_db, scratch_schema) == FULL_HEADS
    after = _stored(test_db, scratch_schema)
    assert after[kept] == before[kept]
    assert after[rewritten][EARLIER] is None
    assert _helper().open_secret(after[rewritten][COLUMN], KEY) == newer
    assert [name for name, *_ in _columns(test_db, scratch_schema)].count(COLUMN) == 1


# ---------------------------------------------------------------------------
# 5. The locks it takes
# ---------------------------------------------------------------------------
def _held_at_parent(test_db, schema: str, tmp_path, *, with_column: bool):
    """A pausing copy of the full tree, and *schema* at the parent's rows
    with one secret to encrypt: bootstrapped, the column dropped unless
    *with_column* (the replay)."""
    tree = lock_capture.pausing_tree(FULL, tmp_path)
    _ok(tree_profiles.bootstrap_schema(tree, schema))
    if not with_column:
        with test_db.begin() as conn:
            conn.execute(text(f'ALTER TABLE "{schema}".{TABLE} DROP COLUMN {COLUMN}'))
    _insert(test_db, schema, secret=_made_up(), with_token_column=with_column)
    _stamp(test_db, schema, PREVIOUS_FULL_HEADS)
    return tree


def _captured(test_db, tree, schema: str) -> lock_capture.Capture:
    """Run the revision alone, held before its commit. The target is named,
    never ``heads``: a later revision must not join the run."""
    with lock_capture.held_before_commit(tree, schema, "upgrade", MODULES_0007) as held:
        found = lock_capture.capture(test_db, held, schema)
    print(f"captured: {found}")
    assert held.process.returncode == 0, held.output()[-3000:]
    return found


@pytest.mark.regression
@pytest.mark.parametrize("with_column", [False, True], ids=["adds", "replays"])
def test_the_upgrade_locks_sso_configs_and_the_version_table_only(
    test_db, scratch_schema, tmp_path, with_column
):
    tree = _held_at_parent(test_db, scratch_schema, tmp_path, with_column=with_column)

    found = _captured(test_db, tree, scratch_schema)

    lock_capture.assert_locks(found, DECLARED_LOCKS)
    assert set(found.locks) == {TABLE, lock_capture.VERSION_TABLE}
    assert _rows(test_db, scratch_schema) == AT_REVISION_HEADS
    assert [row[EARLIER] for row in _stored(test_db, scratch_schema).values()] == [None]


@pytest.mark.regression
def test_a_lock_on_another_table_would_be_caught(test_db, scratch_schema, tmp_path):
    """The capture's own plant: the same revision locking ``users`` too, and
    the comparison fails naming it."""
    tree = _held_at_parent(test_db, scratch_schema, tmp_path, with_column=False)
    lock_capture.plant_after_upgrade(tree, MODULES_0007, LOCKS_ANOTHER_TABLE)

    found = _captured(test_db, tree, scratch_schema)

    assert "users" in found.locks
    with pytest.raises(AssertionError, match=r"users: \{.*\}.* != declared"):
        lock_capture.assert_locks(found, DECLARED_LOCKS)


# ---------------------------------------------------------------------------
# 6. The one wait, bounded
# ---------------------------------------------------------------------------
@pytest.mark.regression
def test_a_session_holding_sso_configs_ends_the_upgrade_with_the_refusal(
    test_db, scratch_schema, full_tree, tmp_path
):
    """Another session that has read ``sso_configs`` and not ended its
    transaction makes the revision's lock wait. The ``lock_timeout`` ends
    that wait (SQLSTATE 55P03) with this revision's refusal, and nothing is
    applied. Without the ``SET`` only the leg's own ``statement_timeout`` ends
    it (57014), and this fails."""
    _at_previous_release(test_db, scratch_schema, tmp_path)
    _insert(test_db, scratch_schema, secret=_made_up(), with_token_column=False)
    before = _stored(test_db, scratch_schema)
    expected = _load_revision(scratch_schema)._lock_refusal()
    rival = test_db.connect()
    transaction = rival.begin()
    try:
        rival.execute(text(f'SELECT count(*) FROM "{scratch_schema}".{TABLE}'))
        upgrade = tree_profiles.alembic(
            full_tree,
            scratch_schema,
            "upgrade",
            MODULES_0007,
            extra_env={"PGOPTIONS": LEG_STATEMENT_TIMEOUT},
        )
    finally:
        transaction.rollback()
        rival.close()
    print(f"upgrade stderr tail:\n{upgrade.stderr[-1500:]}")
    assert upgrade.returncode != 0
    assert expected in upgrade.stderr, upgrade.stderr[-3000:]
    assert "statement timeout" not in upgrade.stderr
    assert _rows(test_db, scratch_schema) == PREVIOUS_FULL_HEADS
    assert not _has_column(test_db, scratch_schema)
    assert _stored(test_db, scratch_schema) == before


# ---------------------------------------------------------------------------
# 7. Downgrade to the previous modules revision, and back
# ---------------------------------------------------------------------------
@pytest.mark.regression
@ORIGINS
def test_downgrade_puts_every_secret_back_and_drops_the_column(
    test_db, scratch_schema, full_tree, tmp_path, origin
):
    secrets = [_made_up(), _made_up(1024)]
    ids = _upgraded_with(test_db, scratch_schema, full_tree, tmp_path, origin, secrets)
    untouched = _insert(test_db, scratch_schema, provider="SAML")
    before = _stored(test_db, scratch_schema)
    assert _read_by_this_release(test_db, scratch_schema) == 3

    _ok(
        tree_profiles.alembic(
            full_tree, scratch_schema, "downgrade", PREVIOUS_MODULES_HEAD
        )
    )
    _report(f"{origin}: after downgrade", test_db, scratch_schema)

    assert _rows(test_db, scratch_schema) == PREVIOUS_FULL_HEADS
    assert not _has_column(test_db, scratch_schema)
    # Until the API is rolled back, the release still serving cannot read
    # the table: its model selects the column the downgrade dropped.
    with pytest.raises(ProgrammingError, match=COLUMN):
        _read_by_this_release(test_db, scratch_schema)
    after = _stored(test_db, scratch_schema)
    assert [after[config_id][EARLIER] for config_id in ids] == secrets
    assert len(after[ids[1]][EARLIER]) == 1024
    assert after[untouched][EARLIER] is None
    assert _other_columns(after) == _other_columns(before)

    _ok(tree_profiles.alembic(full_tree, scratch_schema, "upgrade", "heads"))
    _report(f"{origin}: after upgrade heads again", test_db, scratch_schema)

    assert _rows(test_db, scratch_schema) == FULL_HEADS
    again = _stored(test_db, scratch_schema)
    assert [again[config_id][EARLIER] for config_id in ids] == [None, None]
    assert [
        _helper().open_secret(again[config_id][COLUMN], KEY) for config_id in ids
    ] == secrets


@pytest.mark.regression
def test_a_database_error_on_the_downgrades_write_shows_no_client_secret(
    test_db, scratch_schema, full_tree, tmp_path
):
    """A trigger refuses every UPDATE of the table, so the write that puts a
    client secret back fails in the database. The downgrade ends with its own
    message, which names the configuration and the SQLSTATE; neither secret
    is anywhere in what the run printed, and nothing changed."""
    secrets = [_made_up(), _made_up(1024)]
    ids = _upgraded_with(
        test_db, scratch_schema, full_tree, tmp_path, BOOTSTRAPPED, secrets
    )
    with test_db.begin() as conn:
        conn.execute(
            text(
                f'CREATE FUNCTION "{scratch_schema}".refuse_update() RETURNS trigger '
                "LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'refused by a test'; "
                "END $$"
            )
        )
        conn.execute(
            text(
                f'CREATE TRIGGER refuse_update BEFORE UPDATE ON "{scratch_schema}".{TABLE} '
                f'FOR EACH ROW EXECUTE FUNCTION "{scratch_schema}".refuse_update()'
            )
        )
    before = _stored(test_db, scratch_schema)

    refused = tree_profiles.alembic(
        full_tree, scratch_schema, "downgrade", PREVIOUS_MODULES_HEAD
    )

    assert refused.returncode != 0
    printed = refused.stdout + refused.stderr
    expected = _load_revision(scratch_schema)._write_refusal(sorted(ids)[0], "P0001")
    # No output in the failure message: it could hold what this test forbids.
    assert expected in refused.stderr, "the downgrade's own message is missing"
    for secret in secrets:
        assert secret not in printed
        assert secret[:24] not in printed
    assert "[parameters:" not in printed
    assert _stored(test_db, scratch_schema) == before
    assert _has_column(test_db, scratch_schema)
    assert _rows(test_db, scratch_schema) == FULL_HEADS


# ---------------------------------------------------------------------------
# 8. A secret this SECRET_KEY cannot open
# ---------------------------------------------------------------------------
@pytest.mark.regression
def test_downgrade_refuses_and_changes_nothing_while_one_secret_cannot_be_opened(
    test_db, scratch_schema, full_tree, tmp_path
):
    secret = _made_up()
    (good, bad) = _upgraded_with(
        test_db, scratch_schema, full_tree, tmp_path, BOOTSTRAPPED, [_made_up(), secret]
    )
    _set(test_db, scratch_schema, bad, **{COLUMN: _helper().seal(secret, OTHER_KEY)})
    before = _stored(test_db, scratch_schema)

    refused = tree_profiles.alembic(
        full_tree, scratch_schema, "downgrade", PREVIOUS_MODULES_HEAD
    )
    print(f"downgrade stderr tail:\n{refused.stderr[-1500:]}")

    assert refused.returncode != 0
    expected = _load_revision(scratch_schema)._unreadable_refusal([bad])
    assert expected in refused.stderr, refused.stderr[-3000:]
    assert "again through the API" in expected and "Nothing was changed." in expected
    assert good not in refused.stderr
    assert "alembic_version" not in expected
    assert before[bad][COLUMN] not in refused.stderr
    # Every row is byte for byte what it was, and so is the schema.
    assert _stored(test_db, scratch_schema) == before
    assert _has_column(test_db, scratch_schema)
    assert _rows(test_db, scratch_schema) == FULL_HEADS

    # The same downgrade under the key that secret was encrypted with is
    # refused over the other row: neither key opens both.
    other = tree_profiles.alembic(
        full_tree,
        scratch_schema,
        "downgrade",
        PREVIOUS_MODULES_HEAD,
        extra_env={"SECRET_KEY": OTHER_KEY},
    )
    assert other.returncode != 0
    assert _load_revision(scratch_schema)._unreadable_refusal([good]) in other.stderr
    assert _stored(test_db, scratch_schema) == before

    # The remedy: the secret entered again, so stored under this key.
    _set(test_db, scratch_schema, bad, **{COLUMN: _helper().seal(secret, KEY)})
    _ok(
        tree_profiles.alembic(
            full_tree, scratch_schema, "downgrade", PREVIOUS_MODULES_HEAD
        )
    )
    assert _stored(test_db, scratch_schema)[bad][EARLIER] == secret
    assert _rows(test_db, scratch_schema) == PREVIOUS_FULL_HEADS


# ---------------------------------------------------------------------------
# 9. A value the previous release wrote after the upgrade
# ---------------------------------------------------------------------------
@pytest.mark.regression
def test_downgrade_keeps_a_value_the_previous_release_wrote_after_the_upgrade(
    test_db, scratch_schema, full_tree, tmp_path
):
    """The previous release, still serving after the upgrade, saves a new
    client secret: it lands in the earlier column, beside the token of the
    older one. The downgrade must leave that newer value, not put the older
    one back over it."""
    older = _made_up()
    (changed, other) = _upgraded_with(
        test_db, scratch_schema, full_tree, tmp_path, MIGRATED, [older, _made_up()]
    )
    newer = _made_up()
    _set(test_db, scratch_schema, changed, **{EARLIER: newer})
    before = _stored(test_db, scratch_schema)
    assert _helper().open_secret(before[changed][COLUMN], KEY) == older

    _ok(
        tree_profiles.alembic(
            full_tree, scratch_schema, "downgrade", PREVIOUS_MODULES_HEAD
        )
    )

    after = _stored(test_db, scratch_schema)
    assert after[changed][EARLIER] == newer
    assert after[other][EARLIER] is not None
    assert _other_columns(after) == _other_columns(before)


@pytest.mark.regression
@pytest.mark.parametrize("empty", [False, True], ids=["value", "empty"])
def test_downgrade_never_opens_the_token_beside_a_value_in_the_earlier_column(
    test_db, scratch_schema, full_tree, tmp_path, empty
):
    """A row with a value in the earlier column and, beside it, a token this
    ``SECRET_KEY`` cannot open: the downgrade succeeds, the value is what it
    was, and no configuration is named."""
    (config_id,) = _upgraded_with(
        test_db, scratch_schema, full_tree, tmp_path, BOOTSTRAPPED, [_made_up()]
    )
    written = "" if empty else _made_up()
    _set(
        test_db,
        scratch_schema,
        config_id,
        **{EARLIER: written, COLUMN: _helper().seal(_made_up(), OTHER_KEY)},
    )

    downgrade = tree_profiles.alembic(
        full_tree, scratch_schema, "downgrade", PREVIOUS_MODULES_HEAD
    )

    _ok(downgrade)
    assert config_id not in downgrade.stderr
    assert "refusing to downgrade" not in downgrade.stderr
    assert _stored(test_db, scratch_schema)[config_id][EARLIER] == written
    assert not _has_column(test_db, scratch_schema)


# ---------------------------------------------------------------------------
# 10. Offline mode
# ---------------------------------------------------------------------------
@pytest.mark.regression
def test_offline_mode_is_refused_in_both_directions_and_emits_nothing(
    test_db, scratch_schema, full_tree
):
    """Both directions read rows, so neither can be emitted as SQL: both
    refuse, emit nothing about the table, and change nothing."""
    _ok(tree_profiles.bootstrap_schema(full_tree, scratch_schema))
    _insert(test_db, scratch_schema, token=_helper().seal(_made_up(), KEY))
    revision = _load_revision(scratch_schema)
    for argv in (
        ("downgrade", f"{MODULES_0007}:{PREVIOUS_MODULES_HEAD}", "--sql"),
        ("upgrade", f"{PREVIOUS_MODULES_HEAD}:{MODULES_0007}", "--sql"),
    ):
        before = (
            _rows(test_db, scratch_schema),
            _columns(test_db, scratch_schema),
            _stored(test_db, scratch_schema),
        )
        offline = tree_profiles.alembic(full_tree, scratch_schema, *argv)
        assert offline.returncode != 0, (argv, offline.stdout[-2000:])
        assert revision._OFFLINE_REFUSAL in offline.stderr, (
            f"refusal text missing from --sql output: {argv} {offline.stderr[-2000:]}"
        )
        for emitted in ("ALTER", "DROP", "LOCK TABLE", TABLE, COLUMN):
            assert emitted not in offline.stdout, f"{emitted} emitted offline: {argv}"
        after = (
            _rows(test_db, scratch_schema),
            _columns(test_db, scratch_schema),
            _stored(test_db, scratch_schema),
        )
        assert after == before, argv


# ---------------------------------------------------------------------------
# 11. The previous release, put back
# ---------------------------------------------------------------------------
@pytest.mark.regression
@ORIGINS
def test_the_previous_release_refuses_the_database_until_it_is_downgraded(
    test_db, scratch_schema, full_tree, tmp_path, origin
):
    """The previous image against the upgraded database refuses by both
    documented paths and names the modules head it records; ``downgrade
    modules_0006_saml_requests``, the documented way back, is enough for that
    image to start, with its own model matching the table again and the
    client secret it reads the one that was stored before the upgrade."""
    secret = _made_up()
    (config_id,) = _upgraded_with(
        test_db, scratch_schema, full_tree, tmp_path, origin, [secret]
    )
    previous = _previous_full_release(tmp_path / "put-back")

    for result in (
        tree_profiles.bootstrap_schema(previous, scratch_schema),
        tree_profiles.alembic(previous, scratch_schema, "upgrade", "heads"),
    ):
        assert result.returncode != 0, result.stdout[-2000:]
        assert "migrated by a newer Controlvar release" in result.stderr
        assert MODULES_HEAD in result.stderr
    assert _rows(test_db, scratch_schema) == FULL_HEADS

    _ok(
        tree_profiles.alembic(
            full_tree, scratch_schema, "downgrade", PREVIOUS_MODULES_HEAD
        )
    )
    _report(f"{origin}: after the documented downgrade", test_db, scratch_schema)
    _ok(tree_profiles.bootstrap_schema(previous, scratch_schema))
    _report(f"{origin}: after the previous release started", test_db, scratch_schema)

    assert _rows(test_db, scratch_schema) == PREVIOUS_FULL_HEADS
    assert not _has_column(test_db, scratch_schema)
    # What the previous release's model reads: the column itself.
    assert _stored(test_db, scratch_schema)[config_id][EARLIER] == secret
    _autogenerate_is_empty(previous, scratch_schema, tmp_path)
