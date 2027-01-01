"""``modules_0008_databricks`` across the databases it can meet (#1605).

The revision widens one CHECK constraint of ``warehouse_connections``,
``ck_warehouse_connections_type``, so a connection may be a Databricks one
(``databricks``).  No column, index or row changes.  Each transition runs as
the deployment runs it -- raw ``alembic upgrade heads`` or ``downgrade``, or
the bootstrap, in a subprocess -- and prints the ``alembic_version`` rows and
the type constraint after it.  A full database has two origins:

* **migrated**: a core bootstrap, then the full image's migrations, so the
  constraint comes from ``modules_0002_warehouse_analysis``,
  ``modules_0005_redshift`` and this revision's replacement;
* **bootstrapped**: a fresh full bootstrap, so the constraint comes from the
  model's ``create_all`` and this revision is only stamped.

What is pinned:

1. a database at 0.53.0's start heads (0.52.0's: ``t2213_metric_library`` and
   ``modules_0007_sso_client_secret``), holding a connection of each of the
   four older types, upgrades in one ``upgrade heads`` run that applies this
   revision first, then ``t2598_decision_criteria`` and
   ``t2599_metric_kinds``: every row is kept, the constraint is the model's,
   and autogenerate is empty;
2. ``warehouse_connections`` on a migrated database is what a fresh full
   bootstrap builds, constraint text included;
3. a core database opened by the full image gets the widened constraint;
4. a full database opened by the core image is left as it is, its Databricks
   connection included;
5. on both origins the database accepts a Databricks row with a secret, no
   external id and no byte cap, and every row the previous release writes;
6. on both origins it refuses a Databricks row with an external id or a byte
   cap (constraints this revision leaves alone);
7. ``downgrade modules_0007_sso_client_secret`` refuses while a Databricks
   row is stored and changes nothing;
8. with none stored it narrows the constraint back to the previous release's
   text on both origins and keeps every row, and an upgrade afterwards widens
   it again;
9. the previous release refuses the upgraded database and names the modules
   head it records, and starts once the database is downgraded to
   ``modules_0007_sso_client_secret``, with every row still there.
"""

from __future__ import annotations

import re
import uuid
from typing import Optional

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from backend.app.db import bootstrap
from backend.tests.integration.database import tree_profiles
from backend.tests.integration.database.tree_profiles import CORE, FULL
from backend.tests.unit.db.test_upgrade_lock_budget import release

pytestmark = [pytest.mark.integration, pytest.mark.modules]

CORE_HEAD = tree_profiles.CORE_HEAD
#: The modules head of the previous full release, and this revision's parent.
PREVIOUS_MODULES_HEAD = "modules_0007_sso_client_secret"
#: This revision.
MODULES_0008 = "modules_0008_databricks"
#: The modules branch's head: this revision until a later one extends it.
#: ``upgrade heads`` runs on to the head, and a downgrade to
#: :data:`PREVIOUS_MODULES_HEAD` unapplies this revision and every later one.
MODULES_HEAD = tree_profiles.MODULES_HEAD
PREVIOUS_FULL_HEADS = {CORE_HEAD, PREVIOUS_MODULES_HEAD}
FULL_HEADS = {CORE_HEAD, MODULES_HEAD}
#: 0.53.0's start: 0.52.0's heads, from the lock map.
RELEASE = release("0.53.0")

CONNECTIONS = "warehouse_connections"
TYPE_CONSTRAINT = "ck_warehouse_connections_type"

MIGRATED = "migrated"
BOOTSTRAPPED = "bootstrapped"
ORIGINS = pytest.mark.parametrize("origin", [MIGRATED, BOOTSTRAPPED])

#: The columns the previous release's model gives the table, as its INSERTs
#: name them.  A literal list, so a model change cannot move it.
PREVIOUS_RELEASE_COLUMNS = (
    "id",
    "name",
    "warehouse_type",
    "parameters",
    "credentials_ciphertext",
    "pending_credentials_ciphertext",
    "public_key_fingerprint",
    "pending_public_key_fingerprint",
    "external_id",
    "query_timeout_seconds",
    "max_bytes_per_query",
    "max_runs_per_day",
    "created_by",
    "created_at",
    "updated_at",
)

#: A stand-in for a Fernet token: the constraints read only whether it is there.
TOKEN = b"gAAAAA-not-a-real-token"
BYTE_CAP = 10_000_000


def _external_id() -> str:
    return f"exp-{uuid.uuid4().hex}"


#: One row of each type the previous release writes, as it writes them.
PREVIOUS_RELEASE_ROWS = {
    "snowflake": {
        "parameters": '{"account": "MYORG-MYACCOUNT", "key_slot": "1"}',
        "credentials_ciphertext": TOKEN,
        "public_key_fingerprint": "SHA256:abc=",
    },
    "bigquery": {
        "parameters": '{"billing_project": "acme-analytics", "location": "US"}',
        "credentials_ciphertext": TOKEN,
        "max_bytes_per_query": BYTE_CAP,
    },
    "athena": {
        "parameters": '{"region": "eu-west-1", "workgroup": "primary"}',
        "max_bytes_per_query": BYTE_CAP,
        "external_id": _external_id,
    },
    "redshift": {
        "parameters": '{"region": "eu-west-1", "workgroup_name": "analytics"}',
        "external_id": _external_id,
    },
}

#: A Databricks row the widened constraint accepts: a secret, no external id
#: and no byte cap.
DATABRICKS = {
    "parameters": (
        '{"workspace_host": "dbc-0a1b2c3d-4e5f.cloud.databricks.com", '
        '"warehouse_id": "0a1b2c3d4e5f6a7b", '
        '"client_id": "0a1b2c3d-4e5f-4a7b-8c9d-0e1f2a3b4c5d"}'
    ),
    "credentials_ciphertext": TOKEN,
}

#: An upgrade's own lines, in the order alembic ran them.
_RUNNING = re.compile(r"Running upgrade (\S+) -> (\S+),")
#: The older image's refusal, as the bootstrap words it.
_REFUSAL = re.compile(r"Schema \S+ records migration\(s\) [^\n]*?whatever it records\.")


# ---------------------------------------------------------------------------
# Fixtures and helpers
# ---------------------------------------------------------------------------
@pytest.fixture
def scratch_schema(test_db):
    schema = f"dbx0008_{uuid.uuid4().hex[:8]}"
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


def _ok(result) -> None:
    assert result.returncode == 0, (result.stdout[-2000:], result.stderr[-3000:])


def _rows(engine, schema: str) -> set[str]:
    return bootstrap.recorded_revisions(engine, schema)


def _constraints(engine, schema: str) -> dict[str, str]:
    """Every constraint of the table, by name, as the catalogue prints it."""
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conrelid = CAST(:rel AS regclass) ORDER BY conname"
            ),
            {"rel": f'"{schema}"."{CONNECTIONS}"'},
        ).all()
    return {name: definition.replace(schema, "<schema>") for name, definition in rows}


def _report(label: str, engine, schema: str) -> None:
    print(f"{label}: alembic_version={sorted(_rows(engine, schema))}")
    print(f"{label}: {TYPE_CONSTRAINT}={_constraints(engine, schema)[TYPE_CONSTRAINT]}")


def _at_previous_release(engine, schema: str, core_tree, full_tree) -> None:
    """A database built by migrations up to ``modules_0007_sso_client_secret``:
    what the previous full release left, with this tree's core chain."""
    _ok(tree_profiles.bootstrap_schema(core_tree, schema))
    _ok(tree_profiles.alembic(full_tree, schema, "upgrade", PREVIOUS_MODULES_HEAD))
    assert _rows(engine, schema) == PREVIOUS_FULL_HEADS


def _at_head(origin: str, engine, schema: str, core_tree, full_tree) -> None:
    """A full database at this tree's heads, built the *origin* way."""
    if origin == MIGRATED:
        _ok(tree_profiles.bootstrap_schema(core_tree, schema))
        _ok(tree_profiles.alembic(full_tree, schema, "upgrade", "heads"))
    else:
        _ok(tree_profiles.bootstrap_schema(full_tree, schema))
    assert _rows(engine, schema) == FULL_HEADS
    _report(f"[{origin}] at the heads", engine, schema)


def _insert(engine, schema: str, warehouse_type: str, **values) -> str:
    """One connection, written with the previous release's column list only."""
    row = dict.fromkeys(PREVIOUS_RELEASE_COLUMNS)
    row.update(
        id=str(uuid.uuid4()),
        name=f"{warehouse_type}-{uuid.uuid4().hex[:8]}",
        warehouse_type=warehouse_type,
        parameters="{}",
        query_timeout_seconds=300,
        max_runs_per_day=20,
    )
    for name, value in values.items():
        row[name] = value() if callable(value) else value
    placeholders = []
    for name in PREVIOUS_RELEASE_COLUMNS:
        if name in ("created_at", "updated_at"):
            placeholders.append("now()")
        elif name == "parameters":
            placeholders.append("CAST(:parameters AS jsonb)")
        else:
            placeholders.append(f":{name}")
    with engine.begin() as conn:
        conn.execute(
            text(
                f'INSERT INTO "{schema}".{CONNECTIONS} '
                f"({', '.join(PREVIOUS_RELEASE_COLUMNS)}) "
                f"VALUES ({', '.join(placeholders)})"
            ),
            {k: v for k, v in row.items() if k not in ("created_at", "updated_at")},
        )
    return row["id"]


def _insert_previous_release_rows(engine, schema: str) -> None:
    for warehouse_type, values in PREVIOUS_RELEASE_ROWS.items():
        _insert(engine, schema, warehouse_type, **values)


def _stored(engine, schema: str) -> set[tuple]:
    """Every row, the previous release's columns only, as text."""
    listed = ", ".join(f"CAST({name} AS text)" for name in PREVIOUS_RELEASE_COLUMNS)
    with engine.connect() as conn:
        return {
            tuple(row)
            for row in conn.execute(
                text(f'SELECT {listed} FROM "{schema}".{CONNECTIONS}')
            )
        }


def _types(engine, schema: str) -> list[str]:
    with engine.connect() as conn:
        return sorted(
            conn.execute(
                text(f'SELECT warehouse_type FROM "{schema}".{CONNECTIONS}')
            ).scalars()
        )


def _refused(engine, schema: str, **values) -> Optional[str]:
    """The constraint that refused a Databricks row, or None when it was stored."""
    try:
        _insert(engine, schema, "databricks", **{**DATABRICKS, **values})
    except IntegrityError as refusal:
        return getattr(refusal.orig.diag, "constraint_name", None) or "refused"
    return None


# ---------------------------------------------------------------------------
# 1. 0.52.0's database, upgraded by 0.53.0's run
# ---------------------------------------------------------------------------
@pytest.mark.regression
def test_a_0_52_0_database_upgrades_in_one_run_that_applies_this_revision_first(
    test_db, scratch_schema, core_tree, full_tree, tmp_path
):
    """0.52.0's heads, by migrations: a core bootstrap taken back to
    ``t2213_metric_library``, then the modules branch up to
    ``modules_0007_sso_client_secret``.  One raw ``upgrade heads`` applies
    this revision, then the core chain's two revisions; every row is kept."""
    start = set(RELEASE.start_heads)
    _ok(tree_profiles.bootstrap_schema(core_tree, scratch_schema))
    (core_start,) = [head for head in start if not head.startswith("modules_")]
    _ok(tree_profiles.alembic(core_tree, scratch_schema, "downgrade", core_start))
    _ok(
        tree_profiles.alembic(
            full_tree, scratch_schema, "upgrade", PREVIOUS_MODULES_HEAD
        )
    )
    assert _rows(test_db, scratch_schema) == start
    _report("0.52.0's heads", test_db, scratch_schema)
    _insert_previous_release_rows(test_db, scratch_schema)
    before = _stored(test_db, scratch_schema)
    previous = _constraints(test_db, scratch_schema)
    assert "databricks" not in previous[TYPE_CONSTRAINT]

    upgrade = tree_profiles.alembic(full_tree, scratch_schema, "upgrade", "heads")
    _ok(upgrade)
    _report("after 0.53.0's run", test_db, scratch_schema)

    ran = [target for _source, target in _RUNNING.findall(upgrade.stderr)]
    assert ran == [MODULES_0008, "t2598_decision_criteria", "t2599_metric_kinds"], (
        upgrade.stderr[-3000:]
    )
    assert _rows(test_db, scratch_schema) == FULL_HEADS
    assert _stored(test_db, scratch_schema) == before
    after = _constraints(test_db, scratch_schema)
    assert set(after) == set(previous)
    assert {name for name in after if after[name] != previous[name]} == {
        TYPE_CONSTRAINT
    }
    assert "databricks" in after[TYPE_CONSTRAINT]
    autogenerated = tree_profiles.autogenerate(
        full_tree, scratch_schema, tmp_path, head="modules@head"
    )
    assert autogenerated.body is not None, autogenerated.describe()
    assert autogenerated.operations == [], autogenerated.describe()


# ---------------------------------------------------------------------------
# 2. The model's constraint
# ---------------------------------------------------------------------------
@pytest.mark.regression
def test_the_migrated_table_has_the_models_constraints(
    test_db, scratch_schema, core_tree, full_tree
):
    """The migrated table against what a fresh full bootstrap -- the model --
    builds.  autogenerate compares no CHECK constraint, so a model and a
    migration that disagree on one would pass everything else."""
    _at_head(MIGRATED, test_db, scratch_schema, core_tree, full_tree)
    reference = f"{scratch_schema}_ref"
    _ok(tree_profiles.bootstrap_schema(full_tree, reference))

    migrated = _constraints(test_db, scratch_schema)
    built = {
        name: definition.replace(reference, "<schema>")
        for name, definition in _constraints(test_db, reference).items()
    }
    assert migrated == built
    assert "databricks" in migrated[TYPE_CONSTRAINT]


# ---------------------------------------------------------------------------
# 3, 4. The other profile's image
# ---------------------------------------------------------------------------
@pytest.mark.regression
def test_a_core_database_opened_by_the_full_image_admits_databricks(
    test_db, scratch_schema, core_tree, full_tree
):
    _ok(tree_profiles.bootstrap_schema(core_tree, scratch_schema))
    assert _rows(test_db, scratch_schema) == {CORE_HEAD}

    _ok(tree_profiles.alembic(full_tree, scratch_schema, "upgrade", "heads"))
    _report("core database, full image", test_db, scratch_schema)

    assert _rows(test_db, scratch_schema) == FULL_HEADS
    assert _refused(test_db, scratch_schema) is None
    _insert_previous_release_rows(test_db, scratch_schema)
    assert _types(test_db, scratch_schema) == [
        "athena",
        "bigquery",
        "databricks",
        "redshift",
        "snowflake",
    ]


@pytest.mark.regression
@ORIGINS
def test_a_full_database_opened_by_the_core_image_is_left_as_it_is(
    test_db, scratch_schema, core_tree, full_tree, origin
):
    _at_head(origin, test_db, scratch_schema, core_tree, full_tree)
    _insert(test_db, scratch_schema, "databricks", **DATABRICKS)
    before = _stored(test_db, scratch_schema)
    constraints = _constraints(test_db, scratch_schema)

    _ok(tree_profiles.bootstrap_schema(core_tree, scratch_schema))
    _report(f"[{origin}] full database, core image", test_db, scratch_schema)

    assert _rows(test_db, scratch_schema) == FULL_HEADS
    assert _stored(test_db, scratch_schema) == before
    assert _constraints(test_db, scratch_schema) == constraints


# ---------------------------------------------------------------------------
# 5, 6. What a Databricks row may and may not be, and the previous writes
# ---------------------------------------------------------------------------
@pytest.mark.regression
@ORIGINS
def test_the_database_accepts_a_databricks_row_and_every_previous_type(
    test_db, scratch_schema, core_tree, full_tree, origin
):
    """During a deploy, and after an image-only rollback, the previous release
    keeps saving its four types; this release saves a Databricks one."""
    _at_head(origin, test_db, scratch_schema, core_tree, full_tree)

    assert _refused(test_db, scratch_schema) is None
    _insert_previous_release_rows(test_db, scratch_schema)

    assert _types(test_db, scratch_schema) == [
        "athena",
        "bigquery",
        "databricks",
        "redshift",
        "snowflake",
    ]


@pytest.mark.regression
@ORIGINS
@pytest.mark.parametrize(
    ("values", "constraint"),
    [
        (
            {"external_id": "exp-" + "4" * 32},
            "ck_warehouse_connections_external_id",
        ),
        (
            {"max_bytes_per_query": BYTE_CAP},
            "ck_warehouse_connections_byte_cap_type",
        ),
    ],
    ids=["with-an-external-id", "with-a-byte-cap"],
)
def test_the_database_refuses_a_databricks_row_that_breaks_a_rule(
    test_db, scratch_schema, core_tree, full_tree, origin, values, constraint
):
    _at_head(origin, test_db, scratch_schema, core_tree, full_tree)

    assert _refused(test_db, scratch_schema, **values) == constraint
    assert _stored(test_db, scratch_schema) == set()


# ---------------------------------------------------------------------------
# 7, 8. Downgrade to the previous modules revision, and back
# ---------------------------------------------------------------------------
@pytest.mark.regression
@ORIGINS
def test_downgrade_refuses_while_a_databricks_connection_is_stored(
    test_db, scratch_schema, core_tree, full_tree, origin
):
    """The refusal names the connection, and nothing changes: the version
    table, the rows and the widened constraint are as they were."""
    _at_head(origin, test_db, scratch_schema, core_tree, full_tree)
    _insert_previous_release_rows(test_db, scratch_schema)
    databricks = _insert(test_db, scratch_schema, "databricks", **DATABRICKS)
    before = _stored(test_db, scratch_schema)
    constraints = _constraints(test_db, scratch_schema)

    down = tree_profiles.alembic(
        full_tree, scratch_schema, "downgrade", PREVIOUS_MODULES_HEAD
    )
    _report(f"[{origin}] after the refused downgrade", test_db, scratch_schema)

    assert down.returncode != 0, down.stdout[-2000:]
    assert (
        "modules_0008_databricks: refusing to downgrade: 1 warehouse connection(s) "
        f"are Databricks connections ({databricks})."
    ) in down.stderr, down.stderr[-3000:]
    assert "Nothing was changed." in down.stderr
    assert "alembic_version" not in down.stderr.split("refusing to downgrade")[-1]
    assert _rows(test_db, scratch_schema) == FULL_HEADS
    assert _stored(test_db, scratch_schema) == before
    assert _constraints(test_db, scratch_schema) == constraints


@pytest.mark.regression
@ORIGINS
def test_downgrade_narrows_the_type_and_keeps_every_row(
    test_db, scratch_schema, core_tree, full_tree, origin
):
    """With no Databricks row stored, the downgrade puts back the constraint
    of a database the previous release migrated, keeps every row, and an
    upgrade afterwards widens it again."""
    reference = f"{scratch_schema}_ref"
    _at_previous_release(test_db, reference, core_tree, full_tree)
    previous = {
        name: definition.replace(reference, "<schema>")
        for name, definition in _constraints(test_db, reference).items()
    }
    _at_head(origin, test_db, scratch_schema, core_tree, full_tree)
    widened = _constraints(test_db, scratch_schema)
    _insert_previous_release_rows(test_db, scratch_schema)
    before = _stored(test_db, scratch_schema)

    _ok(
        tree_profiles.alembic(
            full_tree, scratch_schema, "downgrade", PREVIOUS_MODULES_HEAD
        )
    )
    _report(f"[{origin}] after the downgrade", test_db, scratch_schema)

    assert _rows(test_db, scratch_schema) == PREVIOUS_FULL_HEADS
    assert _constraints(test_db, scratch_schema) == previous
    assert _stored(test_db, scratch_schema) == before
    assert _refused(test_db, scratch_schema) == TYPE_CONSTRAINT

    _ok(tree_profiles.alembic(full_tree, scratch_schema, "upgrade", "heads"))
    _report(f"[{origin}] upgraded again", test_db, scratch_schema)

    assert _rows(test_db, scratch_schema) == FULL_HEADS
    assert _constraints(test_db, scratch_schema) == widened
    assert _stored(test_db, scratch_schema) == before


# ---------------------------------------------------------------------------
# 9. The previous release, put back
# ---------------------------------------------------------------------------
def _previous_full_release(tmp_path):
    """The previous full release's migrations: this tree without this revision
    and every one added after it, read from ``tree_profiles.MODULES_CHAIN``.

    Built from parts, as ``tree_profiles`` builds its paths: a string literal
    naming a path under the modules would be a core -> module crossing.
    """
    tree = tree_profiles.full_tree(tmp_path / "previous-full-release")
    chain = tree_profiles.MODULES_CHAIN
    for revision in chain[chain.index(MODULES_0008) :]:
        tree.joinpath(
            "modules",
            "backend",
            "app",
            "db",
            "migrations",
            "versions",
            f"{revision}.py",
        ).unlink()
    return tree


@pytest.mark.regression
def test_the_previous_release_refuses_the_database_until_it_is_downgraded(
    test_db, scratch_schema, core_tree, full_tree, tmp_path
):
    """The previous image against the upgraded database refuses by both
    documented paths and names the modules head the database records; the
    modules downgrade to ``modules_0007_sso_client_secret`` is the way back,
    and after it that image starts with every row in place.  No message tells
    an operator to delete a version row."""
    _at_head(MIGRATED, test_db, scratch_schema, core_tree, full_tree)
    _insert_previous_release_rows(test_db, scratch_schema)
    before = _stored(test_db, scratch_schema)
    previous = _previous_full_release(tmp_path)

    for result in (
        tree_profiles.bootstrap_schema(previous, scratch_schema),
        tree_profiles.alembic(previous, scratch_schema, "upgrade", "heads"),
    ):
        assert result.returncode != 0, result.stdout[-2000:]
        assert "migrated by a newer Controlvar release" in result.stderr
        assert MODULES_HEAD in result.stderr
        (refusal,) = set(_REFUSAL.findall(result.stderr))
        assert "Leave alembic_version as it is" in refusal
        assert not re.search(r"\b(delete|remove|truncate|drop)\b", refusal, re.I)
    assert _rows(test_db, scratch_schema) == FULL_HEADS

    _ok(
        tree_profiles.alembic(
            full_tree, scratch_schema, "downgrade", PREVIOUS_MODULES_HEAD
        )
    )
    _ok(tree_profiles.bootstrap_schema(previous, scratch_schema))
    _report("the previous release, after the downgrade", test_db, scratch_schema)

    assert _rows(test_db, scratch_schema) == PREVIOUS_FULL_HEADS
    assert _stored(test_db, scratch_schema) == before
