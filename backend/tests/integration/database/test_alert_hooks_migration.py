"""``t2217_alert_hooks``: the alert hooks table, through the transitions (#2217).

The revision adds the table ``alert_hooks`` and its index, each only when
absent, and changes nothing else. A schema built by ``create_all`` already has
both, so the tests that start from the previous core head
(``t2218_guardrails``) take a bootstrapped schema with the table DROPPED
and ``alembic_version`` at the previous heads, in each profile, and run the
documented commands. Then:

1. ``alembic upgrade heads``: the ``alembic_version`` rows are this tree's
   (printed), the table is exactly the one written out below, other data is
   untouched, and autogenerate is EMPTY on that database;
2. the upgraded database and a ``create_all``-bootstrapped one both have
   exactly that table, from the catalog: every column with its type,
   nullability and default, every constraint with its name and SQL, every
   index. Autogenerate compares neither a check, a server default nor a
   constraint's name, so this literal is what holds them;
3. the statements the upgrade from ``t2218_guardrails`` to this revision
   runs, captured online inside alembic's ``run_migrations``: once the
   ``alembic_version`` statements and the catalog reads are set aside, exactly
   the ``SET``, the ``CREATE TABLE`` (no ``REFERENCES``), the ``CREATE INDEX``
   on the new table and the reset, and every read set aside reads only
   ``pg_catalog`` or ``information_schema``;
4. ``--sql`` is refused in both directions and emits no DDL;
5. the upgrade, held before its commit, locks no table that existed before it
   except ``alembic_version`` (``lock_capture.py``), and the same capture
   names ``users`` once a foreign key to it is planted;
6. the upgrade commits beside a session holding the tables the SDK routes
   use and ``users``, and with a session holding an uncommitted
   ``CREATE TABLE`` of the same table it stops with this revision's refusal
   (SQLSTATE 55P03) and changes nothing. Each leg sets its own
   ``statement_timeout`` and asserts no elapsed time;
7. the defaults and the constraints hold on a row;
8. the downgrade drops the table with every hook, and no other table, and an
   upgrade afterwards creates the table empty;
9. ``alembic heads`` names exactly this revision and the modules head.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import secrets
import subprocess
import uuid
from pathlib import Path
from typing import List

import pytest
from sqlalchemy import exc, inspect, text

from backend.app.db import bootstrap
from backend.tests.integration.database import lock_capture, tree_profiles
from backend.tests.integration.database.tree_profiles import CORE, FULL
from backend.tests.unit.db.test_upgrade_lock_budget import release

pytestmark = [pytest.mark.integration]

#: This revision, and the core revision it extends.
REVISION = "t2217_alert_hooks"
PREVIOUS_CORE_HEAD = "t2218_guardrails"
#: The core head of this tree.
CORE_HEAD = "t2213_metric_library"
MODULES_HEAD = "modules_0007_sso_client_secret"

PREVIOUS_ROWS = {
    CORE: {PREVIOUS_CORE_HEAD},
    FULL: {PREVIOUS_CORE_HEAD, MODULES_HEAD},
}
ROWS = {CORE: {CORE_HEAD}, FULL: {CORE_HEAD, MODULES_HEAD}}
#: The rows of a database upgraded to this revision and no further.
REVISION_ROWS = {CORE: {REVISION}, FULL: {REVISION, MODULES_HEAD}}

TABLE = "alert_hooks"
INDEX = "ix_<schema>_alert_hooks_created_at"
VERSIONS = (
    Path(__file__).resolve().parents[3] / "app" / "db" / "migrations" / "versions"
)

#: The table, written out: each column's (``format_type``, NOT NULL,
#: ``pg_get_expr`` of its default), in order.
EXPECTED_COLUMNS = [
    ("name", "character varying(100)", True, None),
    ("environment", "character varying(32)", True, "'production'::character varying"),
    ("token_hash", "character varying(64)", True, None),
    ("flag_ids", "jsonb", True, "'[]'::jsonb"),
    ("tags", "jsonb", True, "'[]'::jsonb"),
    ("rollback_percentage", "integer", True, "0"),
    ("is_active", "boolean", True, "true"),
    ("recent_alert_ids", "jsonb", True, "'[]'::jsonb"),
    ("last_received_at", "timestamp with time zone", False, None),
    ("last_result", "jsonb", False, None),
    ("id", "uuid", True, None),
    ("created_at", "timestamp without time zone", True, None),
    ("updated_at", "timestamp without time zone", True, None),
]
#: Its constraints, by name, kind and SQL: the primary key, the one unique
#: constraint and the three checks. No foreign key.
EXPECTED_CONSTRAINTS = {
    ("alert_hooks_pkey", "p", "PRIMARY KEY (id)"),
    ("uq_alert_hooks_name", "u", "UNIQUE (name)"),
    (
        "check_alert_hook_environment",
        "c",
        "CHECK (((environment)::text = ANY ((ARRAY['production'::character "
        "varying, 'staging'::character varying, 'development'::character "
        "varying])::text[])))",
    ),
    (
        "check_alert_hook_token_hash",
        "c",
        "CHECK (((token_hash)::text ~ '^[0-9a-f]{64}$'::text))",
    ),
    (
        "check_alert_hook_rollback_percentage",
        "c",
        "CHECK (((rollback_percentage >= 0) AND (rollback_percentage <= 100)))",
    ),
}
EXPECTED_INDEXES = {
    "CREATE UNIQUE INDEX alert_hooks_pkey ON <schema>.alert_hooks USING btree (id)",
    "CREATE UNIQUE INDEX uq_alert_hooks_name ON <schema>.alert_hooks "
    "USING btree (name)",
    f"CREATE INDEX {INDEX} ON <schema>.alert_hooks USING btree (created_at)",
}

#: The tables the SDK routes read or write, and ``users``, each in the mode a
#: request in flight holds it: a foreign key to any of them would wait.
HELD_TABLE_MODES = {
    "events": "ROW EXCLUSIVE",
    "assignments": "ROW EXCLUSIVE",
    "holdout_population": "ROW EXCLUSIVE",
    "event_dedup_keys": "ROW EXCLUSIVE",
    "api_keys": "ROW EXCLUSIVE",
    "feature_flags": "ROW EXCLUSIVE",
    "users": "ROW EXCLUSIVE",
}

#: What the upgrade may hold, beyond alembic's own table, on a table that
#: existed before it: nothing.
DECLARED_LOCKS: dict = {}

#: The capture's own plant: a ``created_by`` column with a foreign key to
#: ``users``, added after the revision's own steps in a copy of the tree.
REFERENCES_USERS = (
    "import sqlalchemy as _sa\n"
    "from sqlalchemy.dialects import postgresql as _pg\n"
    "_op.add_column(\n"
    "    'alert_hooks', _sa.Column('created_by', _pg.UUID(as_uuid=True)),\n"
    "    schema=_schema,\n"
    ")\n"
    "_op.create_foreign_key(\n"
    "    'fk_lock_capture_plant', 'alert_hooks', 'users',\n"
    "    ['created_by'], ['id'], source_schema=_schema, referent_schema=_schema,\n"
    ")"
)

#: Each online leg's own bound on any one statement of the upgrade: a wait the
#: revision did not bound ends here (57014), never in a hung test.
LEG_STATEMENT_TIMEOUT = "-c statement_timeout=5s"

BOTH_PROFILES = [CORE, pytest.param(FULL, marks=pytest.mark.modules)]


def _scratch(test_db, prefix: str):
    schema = f"{prefix}_{uuid.uuid4().hex[:8]}"
    try:
        yield schema
    finally:
        with test_db.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))


@pytest.fixture
def scratch_schema(test_db):
    yield from _scratch(test_db, "alerthooks")


@pytest.fixture
def reference_schema(test_db):
    yield from _scratch(test_db, "alerthooksref")


def _rows(engine, schema: str) -> set[str]:
    return bootstrap.recorded_revisions(engine, schema)


def _tables(engine, schema: str) -> set[str]:
    return set(inspect(engine).get_table_names(schema=schema))


def _columns(engine, schema: str) -> list[tuple]:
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
    return [tuple(row) for row in rows]


def _constraints(engine, schema: str) -> set[tuple]:
    """Every constraint on the table, a foreign key included."""
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT c.conname, c.contype, pg_get_constraintdef(c.oid) "
                "FROM pg_constraint c "
                "JOIN pg_class t ON t.oid = c.conrelid "
                "JOIN pg_namespace n ON n.oid = t.relnamespace "
                "WHERE n.nspname = :s AND t.relname = :t"
            ),
            {"s": schema, "t": TABLE},
        ).all()
    return {
        (name, kind, definition.replace(schema, "<schema>"))
        for name, kind, definition in rows
    }


def _indexes(engine, schema: str) -> set[str]:
    """Every index on the table; the schema, which also names the
    ``created_at`` index, written as ``<schema>``."""
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT indexdef FROM pg_indexes WHERE schemaname = :s AND tablename = :t"
            ),
            {"s": schema, "t": TABLE},
        ).scalars()
        return {row.replace(schema, "<schema>") for row in rows}


def _definition(engine, schema: str) -> tuple:
    return (
        _columns(engine, schema),
        _constraints(engine, schema),
        _indexes(engine, schema),
    )


EXPECTED = (EXPECTED_COLUMNS, EXPECTED_CONSTRAINTS, EXPECTED_INDEXES)


def _count(engine, schema: str, table: str) -> int:
    with engine.connect() as conn:
        return conn.execute(text(f'SELECT count(*) FROM "{schema}".{table}')).scalar()


def _stamp(engine, schema: str, rows: set[str]) -> None:
    with engine.begin() as conn:
        conn.execute(text(f'DELETE FROM "{schema}".alembic_version'))
        for revision in sorted(rows):
            conn.execute(
                text(f'INSERT INTO "{schema}".alembic_version VALUES (:rev)'),
                {"rev": revision},
            )


def _ok(result: subprocess.CompletedProcess) -> None:
    assert result.returncode == 0, result.stderr[-3000:]


def _bootstrapped(profile, schema, tmp_path):
    tree = tree_profiles.tree_for(profile, tmp_path)
    _ok(tree_profiles.bootstrap_schema(tree, schema))
    return tree


def _to_previous_heads(test_db, profile, schema) -> None:
    """A bootstrapped schema turned into what the previous core head left: no
    table, its heads."""
    with test_db.begin() as conn:
        # IF EXISTS: a plant that removes the model leaves create_all without it.
        conn.execute(text(f'DROP TABLE IF EXISTS "{schema}".{TABLE}'))
    _stamp(test_db, schema, PREVIOUS_ROWS[profile])
    assert TABLE not in _tables(test_db, schema)


def _at_this_revision(test_db, profile, schema, tmp_path):
    """A schema whose ``alembic_version`` is this revision's, named: a
    downgrade from here runs this revision's downgrade first, whatever later
    revision the tree's head is."""
    tree = _bootstrapped(profile, schema, tmp_path)
    _stamp(test_db, schema, REVISION_ROWS[profile])
    assert _definition(test_db, schema) == EXPECTED
    return tree


def _at_previous_heads(test_db, profile, schema, tmp_path):
    tree = _bootstrapped(profile, schema, tmp_path)
    _to_previous_heads(test_db, profile, schema)
    return tree


def _insert_assignment_and_event(engine, schema: str, user_id: str) -> None:
    """One assignment and one event, as the previous release stores them."""
    experiment_id, variant_id = str(uuid.uuid4()), str(uuid.uuid4())
    with engine.begin() as conn:
        conn.execute(
            text(
                f'INSERT INTO "{schema}".experiments (id, name, key, status, '
                "experiment_type, optimization_type, sequential_testing_enabled, "
                "bayesian_enabled, created_at, updated_at) VALUES (:id, 'Kept', "
                ":key, 'ACTIVE', 'A_B', 'fixed', false, false, now(), now())"
            ),
            {"id": experiment_id, "key": f"kept-{experiment_id[:8]}"},
        )
        conn.execute(
            text(
                f'INSERT INTO "{schema}".variants (id, experiment_id, name, '
                "is_control, traffic_allocation, created_at, updated_at) "
                "VALUES (:id, :e, 'control', true, 100, now(), now())"
            ),
            {"id": variant_id, "e": experiment_id},
        )
        conn.execute(
            text(
                f'INSERT INTO "{schema}".assignments (id, experiment_id, variant_id, '
                "user_id, created_at, updated_at) VALUES (:id, :e, :v, :u, now(), now())"
            ),
            {
                "id": str(uuid.uuid4()),
                "e": experiment_id,
                "v": variant_id,
                "u": user_id,
            },
        )
        conn.execute(
            text(
                f'INSERT INTO "{schema}".events '
                "(id, event_type, event_name, user_id, value, created_at, updated_at) "
                "VALUES (:id, 'purchase', 'purchase', :u, 20.0, :at, now())"
            ),
            {"id": str(uuid.uuid4()), "u": user_id, "at": "2026-11-01T12:00:00+00:00"},
        )


def _kept(engine, schema: str) -> tuple:
    """What the upgrade and the downgrade must leave alone."""
    with engine.connect() as conn:
        assignments = conn.execute(
            text(f'SELECT id::text, user_id FROM "{schema}".assignments ORDER BY 1')
        ).all()
        events = conn.execute(
            text(f'SELECT id::text, user_id, value FROM "{schema}".events ORDER BY 1')
        ).all()
    return [tuple(r) for r in assignments], [tuple(r) for r in events]


def _digest() -> str:
    """A SHA-256 hex digest of random bytes, computed at run time."""
    return hashlib.sha256(uuid.uuid4().bytes).hexdigest()


def _insert_hook(conn, schema: str, name: str, **columns) -> None:
    """One hook naming only what has no default, plus *columns*."""
    values = {
        "id": str(uuid.uuid4()),
        "name": name,
        "token_hash": _digest(),
        **columns,
    }
    names = ", ".join(values)
    params = ", ".join(f":{key}" for key in values)
    conn.execute(
        text(
            f'INSERT INTO "{schema}".{TABLE} ({names}, created_at, updated_at) '
            f"VALUES ({params}, now(), now())"
        ),
        values,
    )


def _report(profile, label, engine, schema) -> None:
    print(f"[{profile}] {label}: alembic_version={sorted(_rows(engine, schema))}")
    print(f"[{profile}] {label}: {TABLE} present={TABLE in _tables(engine, schema)}")


def _load_revision(schema: str):
    """This revision's module, its schema pointed at *schema*."""
    (path,) = VERSIONS.glob(f"{REVISION}_*.py")
    spec = importlib.util.spec_from_file_location(
        f"_rev_{REVISION}_{uuid.uuid4().hex[:6]}", path
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module._SCHEMA = schema
    return module


# ---------------------------------------------------------------------------
# 1. The previous core head, upgraded with `heads`
# ---------------------------------------------------------------------------
@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_a_database_at_the_previous_core_head_gains_the_table(
    profile, test_db, scratch_schema, tmp_path
):
    tree = _at_previous_heads(test_db, profile, scratch_schema, tmp_path)
    _insert_assignment_and_event(test_db, scratch_schema, "previous-release-user")
    kept = _kept(test_db, scratch_schema)
    _report(profile, "at the previous core head", test_db, scratch_schema)

    upgrade = tree_profiles.alembic(tree, scratch_schema, "upgrade", "heads")
    _ok(upgrade)
    _report(profile, "after upgrade heads", test_db, scratch_schema)

    assert _rows(test_db, scratch_schema) == ROWS[profile]
    assert _definition(test_db, scratch_schema) == EXPECTED
    assert inspect(test_db).get_foreign_keys(TABLE, schema=scratch_schema) == []
    assert _count(test_db, scratch_schema, TABLE) == 0
    assert _kept(test_db, scratch_schema) == kept

    result = tree_profiles.autogenerate(
        tree, scratch_schema, tmp_path, head=tree_profiles.CORE_HEAD
    )
    print(f"[{profile}] autogenerate on the upgraded database: {result.operations}")
    assert result.body is not None, result.describe()
    assert result.operations == [], result.describe()


# ---------------------------------------------------------------------------
# 2. Both paths build exactly this table
# ---------------------------------------------------------------------------
@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_an_upgraded_and_a_bootstrapped_database_both_have_exactly_this_table(
    profile, test_db, scratch_schema, reference_schema, tmp_path
):
    """The written-out table, not one copy compared with another: a change
    made the same way to the model and the revision (a constraint left
    unnamed, a column renamed) passes a comparison of the two and fails
    here."""
    tree = _at_previous_heads(test_db, profile, scratch_schema, tmp_path)
    _ok(tree_profiles.alembic(tree, scratch_schema, "upgrade", "heads"))
    _ok(tree_profiles.bootstrap_schema(tree, reference_schema))

    upgraded = _definition(test_db, scratch_schema)
    bootstrapped = _definition(test_db, reference_schema)
    print(f"[{profile}] upgraded:     {upgraded}")
    print(f"[{profile}] bootstrapped: {bootstrapped}")
    assert bootstrapped == EXPECTED
    assert upgraded == EXPECTED


# ---------------------------------------------------------------------------
# 3. Exactly these statements, captured online
# ---------------------------------------------------------------------------
#: Run in a subprocess from the tree: records every statement executed while
#: alembic's ``MigrationContext.run_migrations`` runs (the migration
#: transaction, its revisions and its ``alembic_version`` writes), and none of
#: what ``env.py`` does around it, then runs alembic's own command line.
_CAPTURE = r"""
import json
import sys

import sqlalchemy
from alembic.config import main
from alembic.runtime import migration
from sqlalchemy import event

statements = []
recording = {"on": False}


@event.listens_for(sqlalchemy.engine.Engine, "before_cursor_execute")
def _record(conn, cursor, statement, parameters, context, executemany):
    if recording["on"]:
        statements.append(statement)


_run = migration.MigrationContext.run_migrations


def _run_recorded(self, **kw):
    recording["on"] = True
    try:
        return _run(self, **kw)
    finally:
        recording["on"] = False


migration.MigrationContext.run_migrations = _run_recorded
try:
    main(argv=sys.argv[2:])
finally:
    with open(sys.argv[1], "w", encoding="utf-8") as handle:
        json.dump(statements, handle)
"""

_RELATION = re.compile(r"\b(?:FROM|JOIN)\s+([A-Za-z0-9_\".]{1,200})", re.I)
_CATALOGS = ("pg_catalog.", "information_schema.")


def _normal(statement: str) -> str:
    return " ".join(statement.split())


def _is_version_statement(statement: str) -> bool:
    return "alembic_version" in statement


def _is_read(statement: str) -> bool:
    return statement.lstrip().split(" ", 1)[0].upper() in {"SELECT", "WITH", "SHOW"}


def _non_catalog_relations(statement: str) -> List[str]:
    """Every relation a read names after FROM or JOIN that is not a catalog."""
    return [
        name
        for name in (m.replace('"', "") for m in _RELATION.findall(statement))
        if not name.lower().startswith(_CATALOGS)
    ]


def _captured_upgrade(tree, schema: str, tmp_path) -> List[str]:
    out = tmp_path / f"captured-{uuid.uuid4().hex[:6]}.json"
    done = tree_profiles.run(
        tree,
        [
            "-c",
            _CAPTURE,
            str(out),
            "-c",
            str(tree_profiles.alembic_ini(tree)),
            "upgrade",
            REVISION,
        ],
        schema,
    )
    _ok(done)
    return [_normal(s) for s in json.loads(out.read_text(encoding="utf-8"))]


@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_the_upgrade_from_the_previous_core_head_runs_exactly_its_statements(
    profile, test_db, scratch_schema, tmp_path
):
    tree = _at_previous_heads(test_db, profile, scratch_schema, tmp_path)
    captured = _captured_upgrade(tree, scratch_schema, tmp_path)
    for statement in captured:
        print(f"[{profile}] captured: {statement[:200]}")
    assert _rows(test_db, scratch_schema) == REVISION_ROWS[profile]

    revision = _load_revision(scratch_schema)
    set_statement = f"SET LOCAL lock_timeout = '{revision._LOCK_TIMEOUT}'"
    # The SET's literal is the module constant, the constant is 250 ms, and the
    # budget map declares the same quarter second.
    assert revision._LOCK_TIMEOUT == "250ms"
    assert release("0.51.0").declared[REVISION] == 0.25

    kept = [s for s in captured if not _is_version_statement(s)]
    reads = [s for s in kept if _is_read(s)]
    remaining = [s for s in kept if not _is_read(s)]

    # Every read set aside reads only the catalog.
    outside = {s: _non_catalog_relations(s) for s in reads if _non_catalog_relations(s)}
    assert outside == {}, f"a read set aside reads a table: {outside}"

    for statement in remaining:
        for table in HELD_TABLE_MODES:
            assert not re.search(rf"\b{table}\b", statement), (
                f"statement touches {table}: {statement}"
            )
    creates = [s for s in remaining if s.startswith("CREATE TABLE")]
    for statement in creates:
        assert "REFERENCES" not in statement, (
            f"REFERENCES in the alert hooks table's DDL: {statement}"
        )

    qualified = f"{scratch_schema}.{TABLE}"
    index = INDEX.replace("<schema>", scratch_schema)
    assert len(remaining) == 4, remaining
    assert remaining[0] == set_statement, remaining
    assert remaining[1].startswith(f"CREATE TABLE {qualified} ("), remaining
    assert remaining[2] == f"CREATE INDEX {index} ON {qualified} (created_at)", (
        remaining
    )
    assert remaining[3] == "SET LOCAL lock_timeout TO DEFAULT", remaining


# ---------------------------------------------------------------------------
# 4. Offline mode, refused both ways
# ---------------------------------------------------------------------------
@pytest.mark.regression
def test_the_upgrade_and_the_downgrade_refuse_offline_mode(
    test_db, scratch_schema, tmp_path
):
    tree = _at_previous_heads(test_db, CORE, scratch_schema, tmp_path)
    refusal = _load_revision(scratch_schema)._OFFLINE_REFUSAL
    for argv in (
        ("upgrade", f"{PREVIOUS_CORE_HEAD}:{REVISION}", "--sql"),
        ("downgrade", f"{REVISION}:{PREVIOUS_CORE_HEAD}", "--sql"),
    ):
        offline = tree_profiles.alembic(tree, scratch_schema, *argv)
        assert offline.returncode != 0, (argv, offline.stdout[-2000:])
        assert refusal in offline.stderr, (
            f"refusal text missing from --sql output: {argv} {offline.stderr[-2000:]}"
        )
        for ddl in ("CREATE", "DROP", "ALTER"):
            assert ddl not in offline.stdout, f"{ddl} emitted offline: {argv}"
    assert _rows(test_db, scratch_schema) == PREVIOUS_ROWS[CORE]
    assert TABLE not in _tables(test_db, scratch_schema)


# ---------------------------------------------------------------------------
# 5. The locks it takes, held before its commit
# ---------------------------------------------------------------------------
def _held_at_parent(test_db, profile, schema: str, tmp_path):
    """A pausing copy of the tree, and *schema* at the previous core head."""
    tree = lock_capture.pausing_tree(profile, tmp_path)
    _ok(tree_profiles.bootstrap_schema(tree, schema))
    _to_previous_heads(test_db, profile, schema)
    return tree


def _captured_locks(test_db, tree, schema: str) -> lock_capture.Capture:
    """Run the revision alone, held before its commit. The target is named,
    never ``heads``: a later revision must not join the run."""
    with lock_capture.held_before_commit(tree, schema, "upgrade", REVISION) as held:
        found = lock_capture.capture(test_db, held, schema)
    print(f"captured: {found}")
    assert held.process.returncode == 0, held.output()[-3000:]
    return found


@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_the_upgrade_locks_no_table_that_existed_before_it(
    profile, test_db, scratch_schema, tmp_path
):
    tree = _held_at_parent(test_db, profile, scratch_schema, tmp_path)

    found = _captured_locks(test_db, tree, scratch_schema)

    lock_capture.assert_locks(found, DECLARED_LOCKS)
    assert found.locks == {"alembic_version": {"AccessShareLock", "RowExclusiveLock"}}
    # The table the run created, its index, its key and its unique
    # constraint: invisible to every other session until the commit, so
    # locking them blocks nobody.
    assert found.unseen > 0
    assert _rows(test_db, scratch_schema) == REVISION_ROWS[profile]


@pytest.mark.regression
def test_a_foreign_key_to_users_would_be_caught(test_db, scratch_schema, tmp_path):
    """The capture's own plant: the same revision with a foreign key to
    ``users`` locks that table, and the comparison fails naming it."""
    tree = _held_at_parent(test_db, CORE, scratch_schema, tmp_path)
    lock_capture.plant_after_upgrade(tree, REVISION, REFERENCES_USERS)

    found = _captured_locks(test_db, tree, scratch_schema)

    assert "users" in found.locks
    with pytest.raises(AssertionError, match=r"users: \{.*\}\} != declared"):
        lock_capture.assert_locks(found, DECLARED_LOCKS)


# ---------------------------------------------------------------------------
# 6. The locks it does not wait for, and the one wait it bounds
# ---------------------------------------------------------------------------
def _upgrade_with_its_own_timeout(tree, schema: str) -> subprocess.CompletedProcess:
    """``upgrade`` to this revision, named: what these legs claim is about this
    revision alone, never a later one that ``heads`` would also run."""
    return tree_profiles.alembic(
        tree,
        schema,
        "upgrade",
        REVISION,
        extra_env={"PGOPTIONS": LEG_STATEMENT_TIMEOUT},
    )


@pytest.mark.regression
def test_the_upgrade_commits_beside_sessions_holding_the_sdk_tables_and_users(
    test_db, scratch_schema, tmp_path
):
    """A request in flight holds the SDK tables, and an account change holds
    ``users``. Creating a table that references one of them would wait for
    it; this revision takes no lock on any of them."""
    tree = _at_previous_heads(test_db, CORE, scratch_schema, tmp_path)
    holder = test_db.connect()
    transaction = holder.begin()
    try:
        for table, mode in HELD_TABLE_MODES.items():
            holder.execute(
                text(f'LOCK TABLE "{scratch_schema}".{table} IN {mode} MODE')
            )
        upgrade = _upgrade_with_its_own_timeout(tree, scratch_schema)
    finally:
        transaction.rollback()
        holder.close()
    blocked = [t for t in HELD_TABLE_MODES if t in upgrade.stderr]
    assert upgrade.returncode == 0, (
        f"upgrade blocked by a session holding {blocked or 'a held table'}: "
        f"{upgrade.stderr[-3000:]}"
    )
    assert "55P03" not in upgrade.stderr and "lock timeout" not in upgrade.stderr
    assert _rows(test_db, scratch_schema) == REVISION_ROWS[CORE]
    assert TABLE in _tables(test_db, scratch_schema)


#: Where the 55P03 leg starts: the previous core head, where the upgrade runs
#: this revision alone, and the revision before it, where one upgrade runs
#: ``t2218_guardrails`` and then this one, so the refusal must take back the
#: first revision's table too.
START_POINTS = {
    "from-the-previous-core-head": (PREVIOUS_CORE_HEAD, None),
    "two-revisions": ("t1932_experiment_coverage", "guardrails"),
}


@pytest.mark.regression
@pytest.mark.parametrize("start", sorted(START_POINTS))
def test_a_concurrent_creation_of_the_table_ends_the_upgrade_with_the_refusal(
    start, test_db, scratch_schema, tmp_path
):
    """Why the bound is kept: another session's uncommitted ``CREATE TABLE`` of
    the same name makes this revision's ``CREATE TABLE`` wait. The
    ``lock_timeout`` ends that wait (SQLSTATE 55P03) with this revision's
    refusal, and nothing is applied: no revision of the run, ``alembic_version``
    as it was. Without the ``SET`` only the leg's own ``statement_timeout`` ends
    it (57014), and this fails."""
    tree = _at_previous_heads(test_db, CORE, scratch_schema, tmp_path)
    recorded, earlier_table = START_POINTS[start]
    if earlier_table is not None:
        with test_db.begin() as conn:
            conn.execute(
                text(f'DROP TABLE IF EXISTS "{scratch_schema}".{earlier_table}')
            )
    _stamp(test_db, scratch_schema, {recorded})
    expected = _load_revision(scratch_schema)._lock_refusal()
    rival = test_db.connect()
    transaction = rival.begin()
    try:
        rival.execute(text(f'CREATE TABLE "{scratch_schema}".{TABLE} (rival integer)'))
        upgrade = _upgrade_with_its_own_timeout(tree, scratch_schema)
    finally:
        transaction.rollback()
        rival.close()
    print(f"[{start}] upgrade stderr tail:\n{upgrade.stderr[-1500:]}")
    assert upgrade.returncode != 0
    assert expected in upgrade.stderr, upgrade.stderr[-3000:]
    assert "statement timeout" not in upgrade.stderr
    assert _rows(test_db, scratch_schema) == {recorded}
    assert TABLE not in _tables(test_db, scratch_schema)
    if earlier_table is not None:
        assert earlier_table not in _tables(test_db, scratch_schema), (
            f"{earlier_table} was applied by a refused upgrade"
        )


# ---------------------------------------------------------------------------
# 7. The defaults and the constraints, on a row
# ---------------------------------------------------------------------------
@pytest.mark.regression
def test_the_defaults_and_the_constraints_hold(test_db, scratch_schema, tmp_path):
    """Upgraded from the previous core head: a row naming only what has no
    default gets every default; each check and the unique name refuse."""
    tree = _at_previous_heads(test_db, CORE, scratch_schema, tmp_path)
    _ok(tree_profiles.alembic(tree, scratch_schema, "upgrade", "heads"))

    with test_db.begin() as conn:
        _insert_hook(conn, scratch_schema, "first")
    with test_db.connect() as conn:
        row = (
            conn.execute(
                text(
                    "SELECT environment, flag_ids, tags, rollback_percentage, "
                    "is_active, recent_alert_ids, last_received_at, last_result "
                    f'FROM "{scratch_schema}".{TABLE}'
                )
            )
            .mappings()
            .one()
        )
    assert dict(row) == {
        "environment": "production",
        "flag_ids": [],
        "tags": [],
        "rollback_percentage": 0,
        "is_active": True,
        "recent_alert_ids": [],
        "last_received_at": None,
        "last_result": None,
    }

    refused = {
        "a duplicate name": ("first", {}),
        "another environment name": ("second", {"environment": "qa"}),
        "a percentage above 100": ("third", {"rollback_percentage": 101}),
        "a negative percentage": ("fourth", {"rollback_percentage": -1}),
        "a token hash in capitals": ("fifth", {"token_hash": _digest().upper()}),
        "a token hash one short": ("sixth", {"token_hash": _digest()[:63]}),
        "a token hash that is no digest": (
            "seventh",
            {"token_hash": secrets.token_urlsafe(32)},
        ),
    }
    for label, (name, columns) in refused.items():
        with pytest.raises(exc.IntegrityError):
            with test_db.begin() as conn:
                _insert_hook(conn, scratch_schema, name, **columns)
        print(f"refused: {label}")
    with test_db.begin() as conn:
        for name, percentage, environment in (
            ("edge-0", 0, "staging"),
            ("edge-100", 100, "development"),
        ):
            _insert_hook(
                conn,
                scratch_schema,
                name,
                rollback_percentage=percentage,
                environment=environment,
            )
    assert _count(test_db, scratch_schema, TABLE) == 3


# ---------------------------------------------------------------------------
# 8. Downgrade
# ---------------------------------------------------------------------------
@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_the_downgrade_drops_every_hook_and_no_other_table(
    profile, test_db, scratch_schema, tmp_path
):
    tree = _at_this_revision(test_db, profile, scratch_schema, tmp_path)
    _insert_assignment_and_event(test_db, scratch_schema, "known-user")
    with test_db.begin() as conn:
        _insert_hook(conn, scratch_schema, "kept-until-the-downgrade")
    tables = _tables(test_db, scratch_schema)
    kept = _kept(test_db, scratch_schema)

    down = tree_profiles.alembic(tree, scratch_schema, "downgrade", PREVIOUS_CORE_HEAD)
    _ok(down)
    _report(profile, "after downgrade", test_db, scratch_schema)

    assert _rows(test_db, scratch_schema) == PREVIOUS_ROWS[profile]
    assert _tables(test_db, scratch_schema) == tables - {TABLE}
    assert _kept(test_db, scratch_schema) == kept

    upgrade = tree_profiles.alembic(tree, scratch_schema, "upgrade", "heads")
    _ok(upgrade)
    _report(profile, "after upgrade heads again", test_db, scratch_schema)
    assert _rows(test_db, scratch_schema) == ROWS[profile]
    assert _count(test_db, scratch_schema, TABLE) == 0


# ---------------------------------------------------------------------------
# 9. The heads
# ---------------------------------------------------------------------------
HEADS = {CORE: {CORE_HEAD}, FULL: {CORE_HEAD, MODULES_HEAD}}


@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_alembic_heads_are_this_revision_and_the_modules_head(profile, tmp_path):
    tree = tree_profiles.tree_for(profile, tmp_path)
    heads = tree_profiles.alembic(tree, "public", "heads")
    _ok(heads)
    print(f"[{profile}] alembic heads:\n{heads.stdout}")
    named = {line.split()[0] for line in heads.stdout.splitlines() if line.strip()}
    assert named == HEADS[profile]


@pytest.mark.regression
def test_the_tree_pins_this_revision_as_the_core_head():
    assert tree_profiles.CORE_HEAD == CORE_HEAD
