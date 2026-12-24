"""``t2014_flag_prerequisites``: the prerequisites table, through the transitions (#2014).

The revision creates ``flag_prerequisites``, each object only when absent, and
nothing else. A schema built by ``create_all`` already has it, so the tests
that start from before it take a bootstrapped schema with the table DROPPED
and ``alembic_version`` at ``t2013_flag_approvals`` (a database already at the
previous revision), or with ``t2013_flag_approvals``' two tables dropped too and
``alembic_version`` at 0.49.0's heads (``t1934_metric_window``), in each
profile, and run the documented commands. Then:

1. ``alembic upgrade heads``: the ``alembic_version`` rows are this release's,
   the table exists and is empty, the flag rows are unchanged, every
   evaluation answer and the ruleset are the ones the previous release gave
   before it, and autogenerate is empty;
2. an upgraded database and a bootstrapped one have the same columns,
   constraints and indexes, compared by name;
3. the constraints hold: one row per pair, never the flag itself, the two
   kinds of requirement with a value exactly for ``value``; deleting a flag
   deletes the requirements it has, and deleting a flag another requires is
   refused by the database;
4. the previous release's code (0.49.0: this tree without this revision,
   ``t2013_flag_approvals``, their models and the reads of this table,
   ``prerequisite_read_path.py``) serves and writes on this schema: it serves
   a flag that requires another without the requirement, deletes it (its row
   goes with it), and answers 500 to deleting a flag another flag requires,
   deleting nothing;
5. the statements each direction runs, captured online;
6. what the upgrade's backend holds before its commit (``lock_capture``):
   exactly ``feature_flags`` in its declared modes, besides
   ``alembic_version``; a planted read of another table is caught; while it
   holds it, flag reads and inserts into a table that references the flags
   pass and flag writes wait, and the revision scans no table; the
   downgrade's backend holds both tables in ACCESS EXCLUSIVE;
7. the waits, each leg naming its revision: a session writing the flags ends
   the upgrade at its bound with the refusal, applying nothing (the measured
   wait is printed); a session reading the flags does not; a session reading
   the flags ends the downgrade with its refusal, changing nothing;
8. the downgrade refuses while any flag requires another, naming at most ten
   of them, and changes nothing; an empty table is dropped and nothing else
   is, and an upgrade afterwards creates it empty; this release, still
   serving once it is dropped, answers 500 to every flag evaluation, flag
   list, bulk flags request and ruleset request, and the other flag routes as
   before; and after a downgrade below ``t2013_flag_approvals``, which undoes
   this revision first, it answers those 500 too;
9. offline (``--sql``), both directions refuse and emit no DDL;
10. ``alembic heads`` names exactly this revision and the modules head;
11. one run from 0.49.0's heads applies ``t2013_flag_approvals``, this
    revision and ``t1932_experiment_coverage`` (#1932), in that order, in one
    transaction (the release walk): each bounded span is printed; before its
    commit the run holds exactly ``users``, ``feature_flags`` and
    ``experiments``; a flag writer released (by a ``pg_locks`` handshake)
    while the run waits lets it apply all three; a flag writer held ends it
    at ``t2013_flag_approvals``' bound with nothing applied; with a writer of
    ``users``, a writer of the flags and a reader of ``experiments`` each let
    go while the run waits for it, a write to ``users``, a flag write and a
    read of ``experiments`` that arrive meanwhile each wait until the run
    commits (each wait is printed); a reader of ``experiments`` held ends the
    run at ``t1932_experiment_coverage``'s bound with nothing applied, and a
    read of ``experiments`` that waited with it is answered;
12. the scratch schema's teardown has a bound (#2635): a session left open
    on the schema fails it within seconds, named, instead of holding it
    until the job's limit, and every session these tests open ends in their
    ``finally``.
"""

from __future__ import annotations

import contextlib
import json
import re
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, OperationalError

from backend.tests.integration.database import lock_capture, tree_profiles
from backend.tests.integration.database.lock_capture import until_the_pid_waits
from backend.tests.integration.database.prerequisite_read_path import (
    without_the_read_path,
    without_the_routes,
)
from backend.tests.integration.database.test_flag_approvals_migration import (
    READS_API_KEYS,
    WRITING,
    _blocked,
    _measured_wait,
    _settled_scans,
    _waiting_on,
    _without_the_approvals,
)
from backend.tests.integration.database.test_flag_environments_migration import (
    _CAPTURE,
    _captured,
    _columns,
    _constraints,
    _holding,
    _indexes,
    _insert_key,
    _rows,
    _stamp,
    _tables,
    _token,
    _until_waiting_for,
    _user,
)
from backend.tests.integration.database.test_flag_split_migration import (
    LEG_STATEMENT_TIMEOUT,
    PROCESS_SECONDS,
    _answers,
    _evaluate,
    _in_the_background,
    _insert_flag,
    _leg,
    _reading,
    _refusal,
    _ruleset,
)
from backend.tests.integration.database.tree_profiles import CORE, FULL

pytestmark = [pytest.mark.integration]

#: This revision, the core revision it extends, and 0.49.0's core head.
REVISION = "t2014_flag_prerequisites"
PREVIOUS_CORE_HEAD = "t2013_flag_approvals"
RELEASED_0_49_0_CORE_HEAD = "t1934_metric_window"
#: 0.50.0's core head, where the release walk ends: the lock map's 0.51.0
#: entry starts there, and a later release's revisions are not part of
#: 0.50.0's run.
RELEASED_0_50_0_CORE_HEAD = "t1932_experiment_coverage"
#: The core head of this tree.
CORE_HEAD = "t2598_decision_criteria"
MODULES_HEAD = tree_profiles.MODULES_HEAD

PREVIOUS_ROWS = {CORE: {PREVIOUS_CORE_HEAD}, FULL: {PREVIOUS_CORE_HEAD, MODULES_HEAD}}
#: 0.49.0's heads, by name: its modules head is not this tree's.
RELEASED_0_49_0_ROWS = {
    CORE: {RELEASED_0_49_0_CORE_HEAD},
    FULL: {RELEASED_0_49_0_CORE_HEAD, "modules_0006_saml_requests"},
}
#: The rows the release walk ends at: 0.50.0's heads.
RELEASED_0_50_0_ROWS = {
    CORE: {RELEASED_0_50_0_CORE_HEAD},
    FULL: {RELEASED_0_50_0_CORE_HEAD, "modules_0006_saml_requests"},
}
ROWS = {CORE: {CORE_HEAD}, FULL: {CORE_HEAD, MODULES_HEAD}}
#: Where every downgrade leg starts: this revision's own rows, whatever later
#: revision the tree's head is.
REVISION_ROWS = {CORE: {REVISION}, FULL: {REVISION, MODULES_HEAD}}

TABLE = "flag_prerequisites"
#: ``t2013_flag_approvals``' two tables: the release walk creates them too.
APPROVAL_TABLES = ("flag_environment_policies", "flag_approval_requests")
#: ``t1932_experiment_coverage`` (#1932), the revision after this one, and the
#: column it adds: the release walk runs it last.
COVERAGE_REVISION = "t1932_experiment_coverage"
COVERAGE_TABLE = "experiments"
COVERAGE_COLUMN = "coverage_percentage"
#: ``t2218_guardrails``' table (#2218), which 0.51.0 adds: no start of these
#: tests has it.
GUARDRAILS_TABLE = "guardrails"
#: ``modules_0007_sso_client_secret``'s column, which 0.51.0 adds to a module
#: table: a full database at 0.49.0's heads does not have it.
SSO_TABLE = "sso_configs"
SSO_SECRET_COLUMN = "client_secret_ciphertext"

#: What the upgrade locks among the tables that exist before it runs: its
#: foreign keys take SHARE ROW EXCLUSIVE on ``feature_flags``, and ACCESS SHARE
#: on it too, which waits only behind ACCESS EXCLUSIVE.
DECLARED = {"feature_flags": {"AccessShareLock", "ShareRowExclusiveLock"}}
#: What one run from 0.49.0's heads locks: ``t2013_flag_approvals``' two
#: blocks and this one, the same two modes on each table, and then
#: ``t1932_experiment_coverage``'s ACCESS EXCLUSIVE on ``experiments``.
WALK_DECLARED = {
    "users": {"AccessShareLock", "ShareRowExclusiveLock"},
    "feature_flags": {"AccessShareLock", "ShareRowExclusiveLock"},
    COVERAGE_TABLE: {"AccessExclusiveLock"},
}
#: What the downgrade locks: ACCESS EXCLUSIVE on ``feature_flags`` and on the
#: table before it reads the table, and the read's own ACCESS SHARE on both.
DOWNGRADE_LOCKS = {
    TABLE: {"AccessExclusiveLock", "AccessShareLock"},
    "feature_flags": {"AccessExclusiveLock", "AccessShareLock"},
}

#: The full-profile case needs a ``modules/`` directory; the core one builds
#: its own sealed tree and runs in either checkout.
BOTH_PROFILES = [CORE, pytest.param(FULL, marks=pytest.mark.modules)]

UPGRADED = "upgraded"
BOOTSTRAPPED = "bootstrapped"

#: Where an upgrade starts: a database at ``t2013_flag_approvals`` (an install
#: from ``main``), where it runs this revision and then
#: ``t1932_experiment_coverage``, and 0.49.0's heads, where one run applies
#: ``t2013_flag_approvals`` before them.
FROM_T2013 = "from-t2013"
FROM_0_49_0 = "from-0.49.0"
STARTS = [FROM_T2013, FROM_0_49_0]


#: The scratch schemas' teardown (#2635): its DROP waits at most
#: ``DROP_LOCK_TIMEOUT`` for any one lock and runs at most
#: ``DROP_STATEMENT_TIMEOUT`` in all, so a session a test left open on the
#: schema fails the teardown, named, instead of holding it until the job's
#: limit. The lock bound is above the longest wait a test here leaves behind
#: on purpose: a killed run's statement, which the leg's own
#: ``statement_timeout`` ends (10 s, ``LEG_STATEMENT_TIMEOUT``).
DROP_LOCK_TIMEOUT = "15s"
DROP_STATEMENT_TIMEOUT = "120s"
#: The pin's watchdog: past this it ends the session the pin left open, so a
#: teardown with no bound (or a bound past it) ends there and fails the pin
#: instead of hanging it.
WATCHDOG_SECONDS = 45

#: The sessions holding anything in a schema (a relation in it, or the schema
#: itself), as the teardown names them when it gives up.
_IN_THE_WAY = """
SELECT DISTINCT a.pid, a.state, a.application_name, left(a.query, 200)
FROM pg_locks l
JOIN pg_stat_activity a ON a.pid = l.pid
LEFT JOIN pg_class c ON l.locktype = 'relation' AND c.oid = l.relation
WHERE l.granted AND l.pid <> pg_backend_pid()
  AND l.database = (SELECT oid FROM pg_database WHERE datname = current_database())
  AND (c.relnamespace = to_regnamespace(:schema)
       OR (l.locktype = 'object' AND l.classid = 'pg_namespace'::regclass
           AND l.objid = to_regnamespace(:schema)))
ORDER BY a.pid
"""


def _drop_scratch(engine, schema: str) -> None:
    """``DROP SCHEMA ... CASCADE`` within the bounds above. At a bound it
    fails naming the sessions in the way: pid, state, application name and
    last statement."""
    try:
        with engine.begin() as conn:
            conn.execute(text(f"SET LOCAL lock_timeout = '{DROP_LOCK_TIMEOUT}'"))
            conn.execute(
                text(f"SET LOCAL statement_timeout = '{DROP_STATEMENT_TIMEOUT}'")
            )
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
    except OperationalError as exc:
        # 55P03: a lock wait reached the bound; 57014: the statement did.
        if getattr(exc.orig, "pgcode", None) not in {"55P03", "57014"}:
            raise
        with engine.connect() as conn:
            in_the_way = [
                tuple(row)
                for row in conn.execute(text(_IN_THE_WAY), {"schema": schema})
            ]
            conn.rollback()
        raise AssertionError(
            f"the teardown could not drop {schema} within its bound (lock_timeout "
            f"{DROP_LOCK_TIMEOUT}, statement_timeout {DROP_STATEMENT_TIMEOUT}); "
            f"sessions holding it: {in_the_way}"
        ) from exc


def _bounded_scratch(test_db, prefix: str):
    schema = f"{prefix}_{uuid.uuid4().hex[:8]}"
    try:
        yield schema
    finally:
        _drop_scratch(test_db, schema)


@pytest.fixture
def scratch_schema(test_db):
    yield from _bounded_scratch(test_db, "prereq")


@pytest.fixture
def reference_schema(test_db):
    yield from _bounded_scratch(test_db, "prereqref")


# ---------------------------------------------------------------------------
# Reading the catalog and the rows
# ---------------------------------------------------------------------------
def _definition(engine, schema: str) -> tuple:
    """The table's columns by name, constraints and indexes, schema-neutral."""
    return (
        {row[0]: row[1:] for row in _columns(engine, schema, TABLE)},
        _constraints(engine, schema, TABLE),
        _indexes(engine, schema, TABLE),
    )


def _count(engine, schema: str, table: str = TABLE) -> int:
    with engine.connect() as conn:
        return conn.execute(text(f'SELECT count(*) FROM "{schema}".{table}')).scalar()


def _stored(engine, schema: str, table: str) -> list[str]:
    """Every row of *table*, as JSON text, sorted."""
    with engine.connect() as conn:
        return sorted(
            json.dumps(row, sort_keys=True, default=str)
            for row in conn.execute(
                text(f'SELECT to_jsonb(t) FROM "{schema}".{table} t')
            ).scalars()
        )


def _everything_else(engine, schema: str) -> dict:
    """Every other table's columns, constraints and indexes, schema-neutral."""
    return {
        table: (
            _columns(engine, schema, table),
            _constraints(engine, schema, table),
            _indexes(engine, schema, table),
        )
        for table in sorted(_tables(engine, schema) - {TABLE})
    }


def _report(profile, label, engine, schema) -> None:
    present = {t: t in _tables(engine, schema) for t in (TABLE, *APPROVAL_TABLES)}
    print(f"[{profile}] {label}: alembic_version={sorted(_rows(engine, schema))}")
    print(f"[{profile}] {label}: tables present={present}")


# ---------------------------------------------------------------------------
# Building the databases
# ---------------------------------------------------------------------------
def _bootstrapped(profile, schema, tmp_path, tree=None):
    tree = tree or tree_profiles.tree_for(profile, tmp_path)
    created = tree_profiles.bootstrap_schema(tree, schema)
    assert created.returncode == 0, created.stderr[-3000:]
    return tree


def _drop(engine, schema: str, *tables: str) -> None:
    with engine.begin() as conn:
        # IF EXISTS: a plant that removes one from the model leaves create_all
        # without it, and the test must reach the assertion that says so.
        for table in tables:
            conn.execute(text(f'DROP TABLE IF EXISTS "{schema}".{table}'))


def _has_coverage(engine, schema: str) -> bool:
    """Whether ``experiments`` has ``t1932_experiment_coverage``'s column."""
    return any(
        row[0] == COVERAGE_COLUMN for row in _columns(engine, schema, COVERAGE_TABLE)
    )


def _has_sso_secret_column(engine, schema: str) -> bool:
    """Whether ``sso_configs`` has ``modules_0007_sso_client_secret``'s column."""
    return any(
        row[0] == SSO_SECRET_COLUMN for row in _columns(engine, schema, SSO_TABLE)
    )


def _starting(test_db, profile, schema, tmp_path, start, tree=None):
    """A schema at *start*, and the tree to upgrade it with. Neither start
    has ``t1932_experiment_coverage``'s column (its check goes with it): the
    revision after this one adds it. Nor ``t2218_guardrails``' table
    (``guardrails``, #2218), which a later release adds. A full database at
    0.49.0's heads has no ``sso_configs.client_secret_ciphertext`` either:
    ``modules_0007_sso_client_secret``, which that start's ``upgrade heads``
    runs, adds it."""
    tree = _bootstrapped(profile, schema, tmp_path, tree)
    with test_db.begin() as conn:
        conn.execute(
            text(
                f'ALTER TABLE "{schema}".{COVERAGE_TABLE} '
                f"DROP COLUMN IF EXISTS {COVERAGE_COLUMN}"
            )
        )
    assert not _has_coverage(test_db, schema)
    _drop(test_db, schema, GUARDRAILS_TABLE)
    assert GUARDRAILS_TABLE not in _tables(test_db, schema)
    if start == FROM_T2013:
        _drop(test_db, schema, TABLE)
        _stamp(test_db, schema, PREVIOUS_ROWS[profile])
    else:
        _drop(test_db, schema, TABLE, *reversed(APPROVAL_TABLES))
        if profile == FULL:
            with test_db.begin() as conn:
                conn.execute(
                    text(
                        f'ALTER TABLE "{schema}".{SSO_TABLE} '
                        f"DROP COLUMN IF EXISTS {SSO_SECRET_COLUMN}"
                    )
                )
        if profile == FULL:
            assert not _has_sso_secret_column(test_db, schema)
        _stamp(test_db, schema, RELEASED_0_49_0_ROWS[profile])
        assert not set(APPROVAL_TABLES) & _tables(test_db, schema)
    assert TABLE not in _tables(test_db, schema)
    return tree


def _at_this_revision(test_db, profile, schema, tmp_path, tree=None):
    """A schema whose ``alembic_version`` is this revision's, named: a
    downgrade from here runs this revision's downgrade first."""
    tree = _bootstrapped(profile, schema, tmp_path, tree)
    _stamp(test_db, schema, REVISION_ROWS[profile])
    assert TABLE in _tables(test_db, schema)
    return tree


def _upgrade(tree, schema: str):
    return tree_profiles.alembic(tree, schema, "upgrade", "heads")


def _at_head(test_db, profile, built_by, schema, tmp_path):
    if built_by == UPGRADED:
        tree = _starting(test_db, profile, schema, tmp_path, FROM_T2013)
        upgrade = _upgrade(tree, schema)
        assert upgrade.returncode == 0, upgrade.stderr[-3000:]
        return tree
    return _bootstrapped(profile, schema, tmp_path)


def _insert_prerequisite(
    engine, schema: str, flag: str, prerequisite: str, requirement="on", value=None
) -> str:
    row = {
        "id": str(uuid.uuid4()),
        "flag": flag,
        "prerequisite": prerequisite,
        "requirement": requirement,
        "value": None if value is None else json.dumps(value),
    }
    with engine.begin() as conn:
        conn.execute(
            text(
                f'INSERT INTO "{schema}".{TABLE} (id, feature_flag_id, '
                "prerequisite_flag_id, requirement, required_value, created_at, "
                "updated_at) VALUES (:id, :flag, :prerequisite, :requirement, "
                "CAST(:value AS jsonb), now(), now())"
            ),
            row,
        )
    return row["id"]


def _sdk_requests(api_key: str) -> list:
    return [_evaluate("prereq-flag", f"user-{n}", api_key) for n in range(20)] + [
        _ruleset(api_key)
    ]


# ---------------------------------------------------------------------------
# 1-3. The upgrade, the definition and the constraints
# ---------------------------------------------------------------------------
@pytest.mark.regression
@pytest.mark.parametrize("start", STARTS)
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_an_earlier_database_gains_the_table_and_no_data(
    profile, start, test_db, scratch_schema, tmp_path
):
    """No flag requires another after the upgrade: the table is empty. The
    flags are what they were, and every evaluation answer and the ruleset's
    ETag are what the previous release, which reads no table this revision
    adds, gave before the upgrade."""
    tree = _starting(test_db, profile, scratch_schema, tmp_path, start)
    _insert_flag(test_db, scratch_schema, "prereq-flag", rollout_percentage=50)
    flags = _stored(test_db, scratch_schema, "feature_flags")
    user = _user(test_db, scratch_schema)
    _, key = _insert_key(test_db, scratch_schema, user.id, "production", "sdk:ruleset")
    release_n_minus_1 = _previous_release(profile, tmp_path)
    answered = _answers(release_n_minus_1, scratch_schema, tmp_path, _sdk_requests(key))
    assert [a[0] for a in answered] == [200] * len(answered), answered
    _report(profile, f"{start}, before", test_db, scratch_schema)

    upgrade = _upgrade(tree, scratch_schema)
    assert upgrade.returncode == 0, upgrade.stderr[-3000:]
    print(f"[{profile}/{start}] upgrade stderr tail:\n{upgrade.stderr[-1500:]}")
    _report(profile, f"{start}, after upgrade heads", test_db, scratch_schema)
    assert f"Running upgrade {PREVIOUS_CORE_HEAD} -> {REVISION}" in upgrade.stderr
    if start == FROM_0_49_0:
        assert (
            f"Running upgrade {RELEASED_0_49_0_CORE_HEAD} -> {PREVIOUS_CORE_HEAD}"
        ) in upgrade.stderr
    if profile == FULL:
        # From 0.49.0's heads the run adds it; the other start kept it.
        assert _has_sso_secret_column(test_db, scratch_schema)
    assert _rows(test_db, scratch_schema) == ROWS[profile]
    assert _count(test_db, scratch_schema) == 0
    assert _stored(test_db, scratch_schema, "feature_flags") == flags
    after = _answers(tree, scratch_schema, tmp_path, _sdk_requests(key))
    assert [a[0] for a in after] == [200] * len(after), after
    assert after == answered

    generated = tree_profiles.autogenerate(
        tree, scratch_schema, tmp_path, head=tree_profiles.CORE_HEAD
    )
    print(f"[{profile}/{start}] autogenerate: {generated.operations}")
    assert generated.body is not None, generated.describe()
    assert generated.operations == [], generated.describe()


@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_an_upgraded_database_and_a_bootstrapped_one_have_the_same_table(
    profile, test_db, scratch_schema, reference_schema, tmp_path
):
    tree = _starting(test_db, profile, scratch_schema, tmp_path, FROM_T2013)
    upgrade = _upgrade(tree, scratch_schema)
    assert upgrade.returncode == 0, upgrade.stderr[-3000:]
    _bootstrapped(profile, reference_schema, tmp_path / "reference")
    upgraded = _definition(test_db, scratch_schema)
    bootstrapped = _definition(test_db, reference_schema)
    print(f"[{profile}] constraints: {sorted(upgraded[1])}")
    print(f"[{profile}] indexes: {sorted(upgraded[2])}")
    assert upgraded == bootstrapped
    names = " ".join(str(c) for c in upgraded[1])
    for name in (
        "check_flag_prerequisite_requirement",
        "check_flag_prerequisite_value",
        "check_flag_prerequisite_not_itself",
        "uq_flag_prerequisite",
    ):
        assert name in names, name
    assert any("ix_flag_prerequisites_prerequisite_flag_id" in i for i in upgraded[2])


@pytest.mark.regression
@pytest.mark.parametrize("built_by", [UPGRADED, BOOTSTRAPPED])
def test_the_constraints_hold(built_by, test_db, scratch_schema, tmp_path):
    _at_head(test_db, CORE, built_by, scratch_schema, tmp_path)
    s = scratch_schema
    dependent = _insert_flag(test_db, s, "dependent")
    gate = _insert_flag(test_db, s, "gate")
    plan = _insert_flag(
        test_db, s, "plan", value_type="string", on_value="pro", off_value="free"
    )
    _insert_prerequisite(test_db, s, dependent, gate)
    # The state "on" and the string value "on" are two different rows.
    _insert_prerequisite(test_db, s, dependent, plan, "value", "on")
    # One row per pair, in the database.
    with pytest.raises(IntegrityError) as raised:
        _insert_prerequisite(test_db, s, dependent, gate, "value", True)
    assert "uq_flag_prerequisite" in str(raised.value)
    # Each row breaks one check only: PostgreSQL names the first it finds.
    for args, check in (
        ((gate, gate), "check_flag_prerequisite_not_itself"),
        ((gate, plan, "maybe"), "check_flag_prerequisite_requirement"),
        ((gate, plan, "value"), "check_flag_prerequisite_value"),
        ((gate, plan, "on", "pro"), "check_flag_prerequisite_value"),
    ):
        with pytest.raises(IntegrityError) as raised:
            _insert_prerequisite(test_db, s, *args)
        assert check in str(raised.value), args
    stored = _stored(test_db, s, TABLE)
    # Deleting a flag another requires is refused, and nothing is deleted.
    with pytest.raises(IntegrityError) as raised:
        with test_db.begin() as conn:
            conn.execute(
                text(f'DELETE FROM "{s}".feature_flags WHERE id = :id'), {"id": gate}
            )
    assert getattr(raised.value.orig, "pgcode", None) == "23503"
    assert "flag_prerequisites_prerequisite_flag_id_fkey" in str(raised.value)
    assert _stored(test_db, s, TABLE) == stored
    # Deleting the flag that has the requirements deletes them, and nothing
    # else.
    with test_db.begin() as conn:
        conn.execute(
            text(f'DELETE FROM "{s}".feature_flags WHERE id = :id'), {"id": dependent}
        )
    assert _count(test_db, s) == 0
    assert _count(test_db, s, "feature_flags") == 2


# ---------------------------------------------------------------------------
# 4. The previous release on this schema
# ---------------------------------------------------------------------------
def _without_the_prerequisites(tree: Path) -> None:
    """Remove the revision, the model, the reads of the table, the routes that
    set it and the flag delete's refusal from the copy at *tree*. The rules
    module stays: it is pure and names no table, and with nothing read it
    changes no answer."""
    app = tree / "backend" / "app"
    (revision_file,) = (app / "db" / "migrations" / "versions").glob(f"{REVISION}_*.py")
    revision_file.unlink()
    (app / "models" / "flag_prerequisite.py").unlink()
    without_the_read_path(tree)
    without_the_routes(tree)
    registry = app / "models" / "__init__.py"
    source = registry.read_text(encoding="utf-8")
    assert source.count('    "flag_prerequisite",\n') == 1
    registry.write_text(
        source.replace('    "flag_prerequisite",\n', ""), encoding="utf-8"
    )


def _previous_release(profile: str, tmp_path) -> Path:
    """Release N-1, 0.49.0: a copy of this tree without this revision,
    ``t2013_flag_approvals`` and their models, which names neither revision's
    tables."""
    destination = tmp_path / "release-n-minus-1"
    if profile == FULL:
        tree = tree_profiles.full_tree(destination)
    else:
        tree = tree_profiles.core_tree(destination)
    _without_the_prerequisites(tree)
    _without_the_approvals(tree)
    return tree


@pytest.mark.regression
@pytest.mark.parametrize("built_by", [UPGRADED, BOOTSTRAPPED])
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_the_previous_release_serves_and_writes_on_this_schema(
    profile, built_by, test_db, scratch_schema, tmp_path
):
    """It names the table nowhere. It creates and changes a flag, and serves
    a flag that requires an inactive one as if it required nothing: the
    exposure of a rollback below this release. Deleting the inactive flag,
    which another requires, answers 500 and deletes nothing: the row is
    intact, so the flag is held again once this release serves. Deleting
    the dependent flag deletes its row."""
    _at_head(test_db, profile, built_by, scratch_schema, tmp_path)
    release_n_minus_1 = _previous_release(profile, tmp_path)
    s = scratch_schema
    admin = _user(test_db, s)
    headers = {"Authorization": f"Bearer {_token(admin)}"}
    _, key = _insert_key(test_db, s, admin.id, "production", "sdk:ruleset")
    gate = _insert_flag(test_db, s, "gate-flag", status="INACTIVE")
    dependent = _insert_flag(test_db, s, "dependent-flag")
    _insert_prerequisite(test_db, s, dependent, gate)
    stored = _stored(test_db, s, TABLE)
    body = {"key": "made-by-n-minus-1", "name": "Made by N-1", "is_active": False}
    ((status, made, _),) = _answers(
        release_n_minus_1,
        s,
        tmp_path,
        [["POST", "/api/v1/feature-flags/", headers, body]],
    )
    assert status in (200, 201), made
    flag = f"/api/v1/feature-flags/{made['id']}"
    asked = [
        ["PUT", flag, headers, {"rollout_percentage": 30, "description": "N-1"}],
        _evaluate("dependent-flag", "u1", key),
        _ruleset(key),
        ["DELETE", f"/api/v1/feature-flags/{gate}", headers, None],
    ]
    answered = _answers(release_n_minus_1, s, tmp_path, asked)
    statuses = [answer[0] for answer in answered]
    print(f"[{profile}/{built_by}] the previous release answered {statuses}")
    print(f"[{profile}/{built_by}] it served dependent-flag {answered[1][1]}")
    assert statuses == [200, 200, 200, 500], answered
    assert answered[1][1]["enabled"] is True
    assert _stored(test_db, s, TABLE) == stored
    assert gate in json.dumps(_stored(test_db, s, "feature_flags"))
    ((deleted, _, _),) = _answers(
        release_n_minus_1,
        s,
        tmp_path,
        [["DELETE", f"/api/v1/feature-flags/{dependent}", headers, None]],
    )
    assert deleted == 204
    assert _count(test_db, s) == 0


# ---------------------------------------------------------------------------
# 5. The statements each direction runs
# ---------------------------------------------------------------------------
SET = "SET LOCAL lock_timeout = '500ms'"
RESET = "SET LOCAL lock_timeout TO DEFAULT"


def _shape(statement: str) -> str:
    """A statement as its verb and its object: the bound and its reset
    whole, ``CREATE TABLE``, ``CREATE INDEX``, ``LOCK TABLE`` and ``DROP
    TABLE`` with the relation's name."""
    if statement.startswith("SET LOCAL"):
        return statement
    found = re.match(
        r"(CREATE TABLE|CREATE (?:UNIQUE )?INDEX|DROP TABLE|LOCK TABLE) (\S+)",
        statement,
    )
    assert found, statement
    return f"{found.group(1)} {found.group(2).split('.')[-1].strip(chr(34))}"


def _without_catalog_reads(captured: list[str]) -> tuple[list[str], list[str]]:
    """The statements with ``alembic_version`` and the catalog reads set
    aside, and the reads of anything else, apart."""
    kept = [s for s in captured if "alembic_version" not in s]
    is_read = [s.split(" ", 1)[0].upper() in {"SELECT", "WITH"} for s in kept]
    reads = [s for s, r in zip(kept, is_read) if r and "pg_catalog." not in s]
    return [s for s, r in zip(kept, is_read) if not r], reads


@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_the_upgrade_and_the_downgrade_run_exactly_their_statements(
    profile, test_db, scratch_schema, tmp_path
):
    """One block each way between the bound and the reset, with only reads
    of the catalog set aside upgrading, and only the one read of the flags
    that require another downgrading. No data step in either direction."""
    tree = _starting(test_db, profile, scratch_schema, tmp_path, FROM_T2013)
    captured = _captured(tree, scratch_schema, tmp_path, "upgrade", REVISION)
    for statement in captured:
        print(f"[{profile}] upgrade captured: {statement[:200]}")
    assert _rows(test_db, scratch_schema) == REVISION_ROWS[profile]
    remaining, reads = _without_catalog_reads(captured)
    assert reads == []
    assert [_shape(s) for s in remaining] == [
        SET,
        f"CREATE TABLE {TABLE}",
        f"CREATE INDEX ix_{scratch_schema}_{TABLE}_created_at",
        "CREATE INDEX ix_flag_prerequisites_prerequisite_flag_id",
        RESET,
    ]

    captured = _captured(
        tree, scratch_schema, tmp_path, "downgrade", PREVIOUS_CORE_HEAD
    )
    for statement in captured:
        print(f"[{profile}] downgrade captured: {statement[:200]}")
    assert _rows(test_db, scratch_schema) == PREVIOUS_ROWS[profile]
    remaining, reads = _without_catalog_reads(captured)
    assert [_shape(s) for s in remaining] == [
        SET,
        "LOCK TABLE feature_flags",
        f"LOCK TABLE {TABLE}",
        f"DROP TABLE {TABLE}",
        RESET,
    ]
    (read,) = reads
    assert read.startswith("SELECT flag.key AS key, count(*) OVER () AS total")
    for statement in remaining + reads:
        verb = statement.split(" ", 1)[0].upper()
        assert verb not in {"INSERT", "UPDATE", "DELETE"}, statement


# ---------------------------------------------------------------------------
# 6. What the run's backend holds before its commit
# ---------------------------------------------------------------------------
def _held(test_db, profile, schema, tmp_path, *alembic_args, plant=None, probes=None):
    """``alembic <alembic_args>`` from a pausing copy, held before its
    commit; the capture, once the run has committed. Each of *probes*
    (``{name: statement}``) is run while the run is held."""
    tree = lock_capture.pausing_tree(profile, tmp_path)
    if alembic_args[0] == "upgrade":
        start = (
            FROM_0_49_0 if alembic_args[1] == RELEASED_0_50_0_CORE_HEAD else FROM_T2013
        )
        _starting(test_db, profile, schema, tmp_path, start, tree=tree)
    else:
        _at_this_revision(test_db, profile, schema, tmp_path, tree=tree)
    if plant:
        lock_capture.plant_after_upgrade(tree, REVISION, plant)
    with lock_capture.held_before_commit(tree, schema, *alembic_args) as held:
        found = lock_capture.capture(test_db, held, schema)
        outcomes = {
            name: _blocked(test_db, statement)
            for name, statement in (probes or {}).items()
        }
    print(f"[{profile}] {' '.join(alembic_args)} captured: {found}; {outcomes}")
    assert held.process.returncode == 0, held.output()[-3000:]
    return (found, outcomes) if probes else found


@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_the_upgrade_holds_exactly_what_it_declares(
    profile, test_db, scratch_schema, tmp_path
):
    found = _held(test_db, profile, scratch_schema, tmp_path, "upgrade", REVISION)
    lock_capture.assert_locks(found, DECLARED)
    assert _rows(test_db, scratch_schema) == REVISION_ROWS[profile]


@pytest.mark.regression
def test_a_table_the_upgrade_does_not_declare_is_caught(
    test_db, scratch_schema, tmp_path
):
    found = _held(
        test_db,
        CORE,
        scratch_schema,
        tmp_path,
        "upgrade",
        REVISION,
        plant=READS_API_KEYS,
    )
    assert found.locks["api_keys"] == {"AccessShareLock"}
    with pytest.raises(AssertionError, match=r"api_keys: \{AccessShareLock\}"):
        lock_capture.assert_locks(found, DECLARED)


@pytest.mark.regression
def test_while_the_upgrade_holds_its_lock_reads_pass_writes_wait_and_nothing_is_scanned(
    test_db, scratch_schema, tmp_path
):
    """A flag read and an insert into a table that references the flags pass
    while the run holds its lock; a flag write waits until it commits. The
    revision scans no table: the scan counts move by the read and the
    insert's foreign-key check alone, and a read made afterwards moves them
    (the control)."""
    tree = lock_capture.pausing_tree(CORE, tmp_path)
    _starting(test_db, CORE, scratch_schema, tmp_path, FROM_T2013, tree=tree)
    s = scratch_schema
    flag = _insert_flag(test_db, s, "held")
    before = _settled_scans(test_db, s, {})
    with lock_capture.held_before_commit(tree, s, "upgrade", REVISION) as held:
        lock_capture.assert_locks(lock_capture.capture(test_db, held, s), DECLARED)
        outcomes = {
            "read flags": _blocked(
                test_db, f'SELECT key FROM "{s}".feature_flags LIMIT 1'
            ),
            "insert a flag setting": _blocked(
                test_db,
                f'INSERT INTO "{s}".flag_environment_settings (id, feature_flag_id, '
                f"environment, created_at, updated_at) VALUES (gen_random_uuid(), "
                f"'{flag}', 'staging', now(), now())",
            ),
            "write flags": _blocked(
                test_db, f'UPDATE "{s}".feature_flags SET name = name WHERE false'
            ),
        }
    assert held.process.returncode == 0, held.output()[-3000:]
    print(f"while held: {outcomes}")
    assert outcomes == {
        "read flags": "passed",
        "insert a flag setting": "passed",
        "write flags": "waited",
    }
    # The read and the insert's foreign-key check each scanned the flags once;
    # nothing else scanned either table.
    expected = {**before, "feature_flags": before["feature_flags"] + 2}
    after_run = _settled_scans(test_db, s, expected)
    print(f"scans before {before}, after the run, one read and one insert {after_run}")
    assert after_run == expected
    with test_db.connect() as conn:
        conn.execute(text(_reading(s, "feature_flags")))
        conn.rollback()
    control = _settled_scans(
        test_db, s, {"feature_flags": expected["feature_flags"] + 1}
    )
    assert control["feature_flags"] == expected["feature_flags"] + 1


@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_the_downgrade_holds_both_tables(profile, test_db, scratch_schema, tmp_path):
    """ACCESS EXCLUSIVE on ``feature_flags`` and on the table until it
    commits: a flag read waits for it."""
    s = scratch_schema
    found, outcomes = _held(
        test_db,
        profile,
        s,
        tmp_path,
        "downgrade",
        PREVIOUS_CORE_HEAD,
        probes={"read flags": f'SELECT key FROM "{s}".feature_flags LIMIT 1'},
    )
    lock_capture.assert_locks(found, DOWNGRADE_LOCKS)
    assert outcomes == {"read flags": "waited"}
    assert _rows(test_db, scratch_schema) == PREVIOUS_ROWS[profile]


# ---------------------------------------------------------------------------
# 7. The waits
# ---------------------------------------------------------------------------
def _load_revision(schema: str, revision: str = REVISION):
    """A revision's module, its schema pointed at *schema*."""
    import importlib.util

    versions = Path(__file__).resolve().parents[3] / "app" / "db" / "migrations"
    (path,) = (versions / "versions").glob(f"{revision}_*.py")
    spec = importlib.util.spec_from_file_location(
        f"_rev_{revision}_{uuid.uuid4().hex[:6]}", path
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module._SCHEMA = schema
    return module


WRITING_FLAGS = 'UPDATE "{schema}".feature_flags SET name = name WHERE id = :id'


@pytest.mark.regression
def test_a_session_writing_the_flags_ends_the_upgrade_with_the_refusal(
    test_db, scratch_schema, tmp_path
):
    """Creating a table that references ``feature_flags`` waits for every
    session writing it. The bound ends the wait (55P03) with the refusal, and
    nothing is applied; once the session is gone, the same command runs
    through. Without the ``SET`` only the leg's own ``statement_timeout`` ends
    it (57014), and this fails."""
    tree = _starting(test_db, CORE, scratch_schema, tmp_path, FROM_T2013)
    row = _insert_flag(test_db, scratch_schema, "written")
    expected = _load_revision(scratch_schema)._lock_refusal()
    statement = WRITING_FLAGS.format(schema=scratch_schema)
    with _holding(test_db, statement, params={"id": row}):
        with _in_the_background(tree, scratch_schema, "upgrade", REVISION) as (
            process,
            name,
        ):
            waited = _measured_wait(
                test_db,
                process,
                name,
                _waiting_on(scratch_schema, "feature_flags", "ShareRowExclusiveLock"),
            )
            stderr = process.communicate(timeout=PROCESS_SECONDS)[1]
    print(f"the upgrade waited {waited:.3f} s for feature_flags, bound 0.5 s")
    print(f"upgrade stderr tail:\n{stderr[-1500:]}")
    assert process.returncode != 0
    assert _refusal(stderr) == expected
    assert "statement timeout" not in stderr
    assert _rows(test_db, scratch_schema) == PREVIOUS_ROWS[CORE]
    assert TABLE not in _tables(test_db, scratch_schema)
    again = _leg(tree, scratch_schema, "upgrade", REVISION)
    assert again.returncode == 0, again.stderr[-3000:]
    assert _rows(test_db, scratch_schema) == REVISION_ROWS[CORE]
    assert TABLE in _tables(test_db, scratch_schema)


@pytest.mark.regression
def test_sessions_reading_the_flags_or_inserting_a_child_do_not_hold_the_upgrade(
    test_db, scratch_schema, tmp_path
):
    """A request reading the flags, and one inserting a row that references a
    flag, each keep their transaction open: the upgrade runs through behind
    both (its duration is printed, never asserted)."""
    tree = _starting(test_db, CORE, scratch_schema, tmp_path, FROM_T2013)
    s = scratch_schema
    flag = _insert_flag(test_db, s, "read")
    child = (
        f'INSERT INTO "{s}".flag_environment_settings (id, feature_flag_id, '
        "environment, created_at, updated_at) VALUES (gen_random_uuid(), :id, "
        "'staging', now(), now())"
    )
    with _holding(test_db, _reading(s, "feature_flags")):
        with _holding(test_db, child, params={"id": flag}):
            started = time.monotonic()
            done = _leg(tree, s, "upgrade", REVISION)
            took = time.monotonic() - started
    print(f"the upgrade ran through in {took:.3f} s behind a reader and a child insert")
    assert done.returncode == 0, done.stderr[-3000:]
    assert _rows(test_db, s) == REVISION_ROWS[CORE]


@pytest.mark.regression
def test_a_session_reading_the_flags_ends_the_downgrade_with_its_refusal(
    test_db, scratch_schema, tmp_path
):
    """The downgrade takes ACCESS EXCLUSIVE on ``feature_flags`` first, so it
    waits behind a request reading the flags. The bound ends the wait with the
    downgrade's refusal and nothing is changed; once the session is gone, the
    same command runs through."""
    tree = _at_this_revision(test_db, CORE, scratch_schema, tmp_path)
    _insert_flag(test_db, scratch_schema, "read")
    expected = _load_revision(scratch_schema)._downgrade_lock_refusal()
    with _holding(test_db, _reading(scratch_schema, "feature_flags")):
        with _in_the_background(
            tree, scratch_schema, "downgrade", PREVIOUS_CORE_HEAD
        ) as (process, name):
            waited = _measured_wait(
                test_db,
                process,
                name,
                _waiting_on(scratch_schema, "feature_flags", "AccessExclusiveLock"),
            )
            stderr = process.communicate(timeout=PROCESS_SECONDS)[1]
    print(f"the downgrade waited {waited:.3f} s for feature_flags, bound 0.5 s")
    assert process.returncode != 0
    assert _refusal(stderr) == expected
    assert "Refusing to upgrade" not in stderr
    assert "statement timeout" not in stderr
    assert _rows(test_db, scratch_schema) == REVISION_ROWS[CORE]
    assert TABLE in _tables(test_db, scratch_schema)
    again = _leg(tree, scratch_schema, "downgrade", PREVIOUS_CORE_HEAD)
    assert again.returncode == 0, again.stderr[-3000:]
    assert _rows(test_db, scratch_schema) == PREVIOUS_ROWS[CORE]


# ---------------------------------------------------------------------------
# 8. The downgrade
# ---------------------------------------------------------------------------
@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_the_downgrade_refuses_while_any_flag_requires_another_and_changes_nothing(
    profile, test_db, scratch_schema, tmp_path
):
    """Twelve flags require ``gate``, one of them twice over: the refusal
    names the first ten keys and the two more, and nothing is changed. A
    downgrade that would also undo ``t2013_flag_approvals`` refuses the same
    way, and nothing of either revision is changed; so does one from the
    head, which undoes ``t1932_experiment_coverage`` first, and the coverage
    column stays. Once the rows are cleared, the same command drops the
    table."""
    tree = _at_this_revision(test_db, profile, scratch_schema, tmp_path)
    s = scratch_schema
    gate = _insert_flag(test_db, s, "gate")
    other = _insert_flag(test_db, s, "other")
    keys = [f"dep-{n:02d}" for n in range(12)]
    for key in keys:
        dependent = _insert_flag(test_db, s, key)
        _insert_prerequisite(test_db, s, dependent, gate)
        if key == "dep-03":
            _insert_prerequisite(test_db, s, dependent, other, "value", True)
    stored = {t: _stored(test_db, s, t) for t in (TABLE, "feature_flags")}
    expected = _load_revision(s)._in_use_refusal(keys[:10], 12)
    for target in (PREVIOUS_CORE_HEAD, RELEASED_0_49_0_CORE_HEAD):
        down = tree_profiles.alembic(tree, s, "downgrade", target)
        print(f"[{profile}] the refused downgrade said: {_refusal(down.stderr)}")
        assert down.returncode != 0, target
        assert _refusal(down.stderr) == expected
        assert _rows(test_db, s) == REVISION_ROWS[profile]
        assert {t: _stored(test_db, s, t) for t in (TABLE, "feature_flags")} == stored
        assert all(_all_tables(test_db, s).values())
    assert "dep-09 and 2 more." in expected

    # From this tree's head, ``t1932_experiment_coverage``'s downgrade runs
    # first, in the same run: this revision's refusal takes it back too, and
    # every experiment keeps its coverage column.
    _stamp(test_db, s, ROWS[profile])
    down = tree_profiles.alembic(tree, s, "downgrade", PREVIOUS_CORE_HEAD)
    assert down.returncode != 0
    assert f"Running downgrade {COVERAGE_REVISION} -> {REVISION}" in down.stderr
    assert _refusal(down.stderr) == expected
    assert _rows(test_db, s) == ROWS[profile]
    assert all(_walk_objects(test_db, s).values())
    assert {t: _stored(test_db, s, t) for t in (TABLE, "feature_flags")} == stored
    _stamp(test_db, s, REVISION_ROWS[profile])

    with test_db.begin() as conn:
        conn.execute(text(f'DELETE FROM "{s}".{TABLE}'))
    again = tree_profiles.alembic(tree, s, "downgrade", PREVIOUS_CORE_HEAD)
    assert again.returncode == 0, again.stderr[-3000:]
    assert _rows(test_db, s) == PREVIOUS_ROWS[profile]
    assert TABLE not in _tables(test_db, s)


@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_an_empty_table_is_dropped_and_nothing_else(
    profile, test_db, scratch_schema, tmp_path
):
    """With flags stored and none requiring another, the downgrade drops the
    table and changes nothing else; an upgrade afterwards creates it empty."""
    tree = _at_this_revision(test_db, profile, scratch_schema, tmp_path)
    s = scratch_schema
    _insert_flag(test_db, s, "kept")
    others = _everything_else(test_db, s)
    flags = _stored(test_db, s, "feature_flags")
    _report(profile, "before the downgrade", test_db, s)
    down = tree_profiles.alembic(tree, s, "downgrade", PREVIOUS_CORE_HEAD)
    assert down.returncode == 0, down.stderr[-3000:]
    _report(profile, "after the downgrade", test_db, s)
    assert f"Running downgrade {REVISION} -> {PREVIOUS_CORE_HEAD}" in down.stderr
    assert _rows(test_db, s) == PREVIOUS_ROWS[profile]
    assert TABLE not in _tables(test_db, s)
    assert _everything_else(test_db, s) == others
    assert _stored(test_db, s, "feature_flags") == flags

    again = tree_profiles.alembic(tree, s, "upgrade", REVISION)
    assert again.returncode == 0, again.stderr[-3000:]
    assert _count(test_db, s) == 0


@pytest.mark.regression
def test_this_release_still_serving_after_the_downgrade_answers_500_to_flag_reads(
    test_db, scratch_schema, tmp_path
):
    """Every flag evaluation, flag list, bulk flags request and ruleset
    request reads the table, so once the downgrade has dropped it the release
    still serving answers each of them 500, never a flag served without its
    prerequisites. So do a flag delete, which reads whether another flag
    requires it, and the two prerequisites routes. The other flag routes
    answer as before. What the downgrade documents say."""
    tree = _at_this_revision(test_db, CORE, scratch_schema, tmp_path)
    s = scratch_schema
    flag_id = _insert_flag(test_db, s, "still-served")
    deleted_id = _insert_flag(test_db, s, "to-delete")
    user = _user(test_db, s)
    _, key = _insert_key(test_db, s, user.id, "production", "sdk:ruleset")
    signed_in = {"Authorization": f"Bearer {_token(user)}"}
    flags_url = "/api/v1/feature-flags/"
    flag = flags_url + flag_id
    requests = {
        "evaluate": _evaluate("still-served", "u1", key),
        "evaluate (POST)": [
            "POST",
            f"{flags_url}evaluate/still-served",
            {"X-API-Key": key},
            {"user_id": "u1"},
        ],
        "a user's flags": ["GET", f"{flags_url}user/u1", {"X-API-Key": key}, None],
        "ruleset": _ruleset(key),
        "the flags": ["GET", flags_url, signed_in, None],
        "an unknown flag": _evaluate("no-such-flag", "u1", key),
        "one flag": ["GET", flag, signed_in, None],
        "change the flag": ["PUT", flag, signed_in, {"rollout_percentage": 90}],
        "turn it off": ["POST", f"{flag}/deactivate", signed_in, None],
        "its prerequisites": ["GET", f"{flag}/prerequisites", signed_in, None],
        "set its prerequisites": [
            "PUT",
            f"{flag}/prerequisites",
            signed_in,
            {"prerequisites": []},
        ],
    }
    before = dict(zip(requests, _answers(tree, s, tmp_path, list(requests.values()))))
    assert {name: a[0] for name, a in before.items()} == {
        **dict.fromkeys(requests, 200),
        "an unknown flag": 404,
    }
    down = tree_profiles.alembic(tree, s, "downgrade", PREVIOUS_CORE_HEAD)
    assert down.returncode == 0, down.stderr[-3000:]
    assert TABLE not in _tables(test_db, s)
    requests["delete a flag"] = ["DELETE", flags_url + deleted_id, signed_in, None]
    after = dict(zip(requests, _answers(tree, s, tmp_path, list(requests.values()))))
    measured = {name: answer[0] for name, answer in after.items()}
    print(f"on the downgraded schema: {measured}")
    assert measured == {
        "evaluate": 500,
        "evaluate (POST)": 500,
        "a user's flags": 500,
        "ruleset": 500,
        "the flags": 500,
        "an unknown flag": 404,
        "one flag": 200,
        "change the flag": 200,
        "turn it off": 200,
        "its prerequisites": 500,
        "set its prerequisites": 500,
        "delete a flag": 500,
    }
    assert "to-delete" in json.dumps(_stored(test_db, s, "feature_flags"))


@pytest.mark.regression
def test_this_release_still_serving_below_t2013_answers_500_to_flag_reads_too(
    test_db, scratch_schema, tmp_path
):
    """A downgrade below ``t2013_flag_approvals`` undoes this revision first,
    in the same run, so once it has committed the release still serving
    answers 500 to every flag evaluation, flag list, bulk flags request and
    ruleset request as well; one flag is still read. What
    ``t2013_flag_approvals``' downgrade documents say."""
    tree = _at_this_revision(test_db, CORE, scratch_schema, tmp_path)
    s = scratch_schema
    flag_id = _insert_flag(test_db, s, "still-served")
    user = _user(test_db, s)
    _, key = _insert_key(test_db, s, user.id, "production", "sdk:ruleset")
    signed_in = {"Authorization": f"Bearer {_token(user)}"}
    flags_url = "/api/v1/feature-flags/"
    requests = {
        "evaluate": _evaluate("still-served", "u1", key),
        "evaluate (POST)": [
            "POST",
            f"{flags_url}evaluate/still-served",
            {"X-API-Key": key},
            {"user_id": "u1"},
        ],
        "a user's flags": ["GET", f"{flags_url}user/u1", {"X-API-Key": key}, None],
        "ruleset": _ruleset(key),
        "the flags": ["GET", flags_url, signed_in, None],
        "an unknown flag": _evaluate("no-such-flag", "u1", key),
        "one flag": ["GET", flags_url + flag_id, signed_in, None],
    }
    before = dict(zip(requests, _answers(tree, s, tmp_path, list(requests.values()))))
    assert {name: a[0] for name, a in before.items()} == {
        **dict.fromkeys(requests, 200),
        "an unknown flag": 404,
    }
    down = tree_profiles.alembic(tree, s, "downgrade", RELEASED_0_49_0_CORE_HEAD)
    assert down.returncode == 0, down.stderr[-3000:]
    first = down.stderr.index(f"Running downgrade {REVISION} -> {PREVIOUS_CORE_HEAD}")
    assert first < down.stderr.index(
        f"Running downgrade {PREVIOUS_CORE_HEAD} -> {RELEASED_0_49_0_CORE_HEAD}"
    )
    assert _rows(test_db, s) == RELEASED_0_49_0_ROWS[CORE]
    assert not any(_all_tables(test_db, s).values())
    after = dict(zip(requests, _answers(tree, s, tmp_path, list(requests.values()))))
    measured = {name: answer[0] for name, answer in after.items()}
    print(f"below {PREVIOUS_CORE_HEAD}: {measured}")
    assert measured == {
        "evaluate": 500,
        "evaluate (POST)": 500,
        "a user's flags": 500,
        "ruleset": 500,
        "the flags": 500,
        "an unknown flag": 404,
        "one flag": 200,
    }


# ---------------------------------------------------------------------------
# 9. Offline mode
# ---------------------------------------------------------------------------
@pytest.mark.regression
def test_offline_mode_is_refused_in_both_directions_and_emits_nothing(
    test_db, scratch_schema, tmp_path
):
    tree = _at_this_revision(test_db, CORE, scratch_schema, tmp_path)
    expected = _load_revision(scratch_schema)._OFFLINE_REFUSAL
    for argv in (
        ("downgrade", f"{REVISION}:{PREVIOUS_CORE_HEAD}", "--sql"),
        ("upgrade", f"{PREVIOUS_CORE_HEAD}:{REVISION}", "--sql"),
    ):
        done = tree_profiles.alembic(tree, scratch_schema, *argv)
        assert done.returncode != 0, argv
        assert expected in done.stderr, done.stderr[-3000:]
        assert "CREATE TABLE" not in done.stdout, done.stdout[-3000:]
        assert "DROP TABLE" not in done.stdout, done.stdout[-3000:]
    assert _rows(test_db, scratch_schema) == REVISION_ROWS[CORE]
    assert TABLE in _tables(test_db, scratch_schema)


# ---------------------------------------------------------------------------
# 10. The heads
# ---------------------------------------------------------------------------
HEADS = {CORE: {CORE_HEAD}, FULL: {CORE_HEAD, MODULES_HEAD}}


@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_alembic_heads_are_this_revision_and_the_modules_head(profile, tmp_path):
    tree = tree_profiles.tree_for(profile, tmp_path)
    heads = tree_profiles.alembic(tree, "public", "heads")
    assert heads.returncode == 0, heads.stderr[-3000:]
    printed = {line.split(" ", 1)[0] for line in heads.stdout.split("\n") if line}
    print(f"[{profile}] alembic heads: {heads.stdout.strip()!r}")
    assert printed == HEADS[profile]


@pytest.mark.regression
def test_the_tree_pins_this_revision_as_the_core_head():
    assert tree_profiles.CORE_HEAD == CORE_HEAD
    assert re.fullmatch(r"[a-z0-9_]{1,32}", REVISION)


# ---------------------------------------------------------------------------
# 11. The release walk: t2013_flag_approvals and this revision in one run
# ---------------------------------------------------------------------------
#: ``_CAPTURE`` with the moment of each statement: the bounded spans are
#: measured from it.
_TIMED_CAPTURE = _CAPTURE.replace(
    "import json\n", "import json\nimport time\n", 1
).replace(
    "statements.append(statement)",
    "statements.append([time.monotonic(), statement])",
    1,
)
assert "time.monotonic()" in _TIMED_CAPTURE


def _spans(timed: list) -> list[tuple[str, float]]:
    """Each ``SET LOCAL lock_timeout`` ... ``TO DEFAULT`` span of a run, named
    by the first table it creates or alters, with its length in seconds."""
    spans, opened, name = [], None, None
    for moment, statement in timed:
        normal = " ".join(statement.split())
        if normal.startswith("SET LOCAL lock_timeout = "):
            opened, name = moment, None
        elif normal == RESET and opened is not None:
            spans.append((name, moment - opened))
            opened = None
        elif opened is not None and name is None:
            found = re.match(r"(?:CREATE|ALTER) TABLE (\S+)", normal)
            if found:
                name = found.group(1).split(".")[-1].strip('"')
    return spans


#: The spans one run from 0.49.0's heads makes, in order: two blocks of
#: ``t2013_flag_approvals``, then this revision's, then
#: ``t1932_experiment_coverage``'s one block on ``experiments``.
WALK_SPANS = [
    "flag_environment_policies",
    "flag_approval_requests",
    TABLE,
    COVERAGE_TABLE,
]


@contextlib.contextmanager
def _timed_in_the_background(tree, schema: str, out: Path, *argv: str):
    """``alembic <argv>`` in another process, each statement's moment
    written to *out*. Yields ``(process, application_name)``."""
    application = f"t2014-{uuid.uuid4().hex[:8]}"
    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            _TIMED_CAPTURE,
            str(out),
            "-c",
            str(tree_profiles.alembic_ini(tree)),
            *argv,
        ],
        cwd=str(tree),
        env=tree_profiles._environment(
            tree,
            schema,
            {"PGAPPNAME": application, "PGOPTIONS": LEG_STATEMENT_TIMEOUT},
        ),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        yield process, application
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()


def _all_tables(engine, schema: str) -> dict:
    present = _tables(engine, schema)
    return {t: t in present for t in (*APPROVAL_TABLES, TABLE)}


def _walk_objects(engine, schema: str) -> dict:
    """What the release walk adds, each present or not: the three tables and
    ``t1932_experiment_coverage``'s column."""
    return {
        **_all_tables(engine, schema),
        f"{COVERAGE_TABLE}.{COVERAGE_COLUMN}": _has_coverage(engine, schema),
    }


@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_one_run_from_0_49_0_applies_the_three_revisions_and_prints_each_span(
    profile, test_db, scratch_schema, tmp_path
):
    """(a) With no session holding anything, ``upgrade heads`` from 0.49.0's
    heads runs ``t2013_flag_approvals``' two blocks, this revision's and
    ``t1932_experiment_coverage``'s, in that order, in one transaction, and
    lands all three tables and the column."""
    tree = _starting(test_db, profile, scratch_schema, tmp_path, FROM_0_49_0)
    out = tmp_path / "walk-a.json"
    with _timed_in_the_background(
        tree, scratch_schema, out, "upgrade", RELEASED_0_50_0_CORE_HEAD
    ) as (
        process,
        _,
    ):
        stderr = process.communicate(timeout=PROCESS_SECONDS)[1]
    assert process.returncode == 0, stderr[-3000:]
    spans = _spans(json.loads(out.read_text(encoding="utf-8")))
    print(f"[{profile}] (a) spans, no holder: {[(n, round(t, 4)) for n, t in spans]}")
    assert [name for name, _ in spans] == WALK_SPANS
    for revision in (PREVIOUS_CORE_HEAD, REVISION, COVERAGE_REVISION):
        assert f" -> {revision}, " in stderr, revision
    assert _rows(test_db, scratch_schema) == RELEASED_0_50_0_ROWS[profile]
    assert all(_walk_objects(test_db, scratch_schema).values())


@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_one_run_from_0_49_0_holds_exactly_its_three_tables_before_its_commit(
    profile, test_db, scratch_schema, tmp_path
):
    """(d) The release walk's backend, held before its commit, holds
    ``users`` and ``feature_flags`` in the modes the two flag revisions
    declare and ``experiments`` in ACCESS EXCLUSIVE, and nothing else besides
    ``alembic_version``."""
    found = _held(
        test_db,
        profile,
        scratch_schema,
        tmp_path,
        "upgrade",
        RELEASED_0_50_0_CORE_HEAD,
    )
    lock_capture.assert_locks(found, WALK_DECLARED)
    assert _rows(test_db, scratch_schema) == RELEASED_0_50_0_ROWS[profile]
    assert all(_walk_objects(test_db, scratch_schema).values())


@pytest.mark.regression
def test_a_flag_writer_released_while_the_run_waits_lets_one_run_apply_all_three(
    test_db, scratch_schema, tmp_path
):
    """(b) A session writing a flag holds the run at ``t2013_flag_approvals``'
    requests block; it is released the moment ``pg_locks`` shows the run
    waiting for ``feature_flags`` (a handshake, never a sleep). The run then
    applies the three revisions; this revision's block waits for nothing,
    because the same transaction already holds the lock. The spans are
    printed, not asserted."""
    tree = _starting(test_db, CORE, scratch_schema, tmp_path, FROM_0_49_0)
    s = scratch_schema
    row = _insert_flag(test_db, s, "written")
    out = tmp_path / "walk-b.json"
    holder = test_db.connect()
    transaction = holder.begin()
    try:
        holder.execute(text(WRITING_FLAGS.format(schema=s)), {"id": row})
        with _timed_in_the_background(
            tree, s, out, "upgrade", RELEASED_0_50_0_CORE_HEAD
        ) as (
            process,
            name,
        ):
            _until_waiting_for(
                test_db,
                process,
                name,
                _waiting_on(s, "feature_flags", "ShareRowExclusiveLock"),
            )
            transaction.rollback()
            stderr = process.communicate(timeout=PROCESS_SECONDS)[1]
    finally:
        if transaction.is_active:
            transaction.rollback()
        holder.close()
    assert process.returncode == 0, stderr[-3000:]
    spans = _spans(json.loads(out.read_text(encoding="utf-8")))
    print(f"(b) spans, writer released: {[(n, round(t, 4)) for n, t in spans]}")
    assert [name for name, _ in spans] == WALK_SPANS
    assert _rows(test_db, s) == RELEASED_0_50_0_ROWS[CORE]
    assert all(_walk_objects(test_db, s).values())


@pytest.mark.regression
def test_a_flag_writer_held_ends_the_run_at_t2013s_bound_and_applies_nothing(
    test_db, scratch_schema, tmp_path
):
    """(c) A session writing a flag that never lets go: the run's first wait
    for ``feature_flags``, ``t2013_flag_approvals``' requests block, ends at
    its bound with that revision's refusal. ``alembic_version`` is still
    0.49.0's, no revision's table exists and ``experiments`` has no coverage
    column."""
    tree = _starting(test_db, CORE, scratch_schema, tmp_path, FROM_0_49_0)
    s = scratch_schema
    row = _insert_flag(test_db, s, "written")
    expected = _load_revision(s, PREVIOUS_CORE_HEAD)._lock_refusal("feature_flags")
    out = tmp_path / "walk-c.json"
    with _holding(test_db, WRITING_FLAGS.format(schema=s), params={"id": row}):
        with _timed_in_the_background(
            tree, s, out, "upgrade", RELEASED_0_50_0_CORE_HEAD
        ) as (
            process,
            _,
        ):
            stderr = process.communicate(timeout=PROCESS_SECONDS)[1]
    spans = _spans(json.loads(out.read_text(encoding="utf-8")))
    print(f"(c) spans, writer held: {[(n, round(t, 4)) for n, t in spans]}")
    print(f"(c) stderr tail:\n{stderr[-1500:]}")
    assert process.returncode != 0
    assert _refusal(stderr) == expected
    assert "statement timeout" not in stderr
    assert _rows(test_db, s) == RELEASED_0_49_0_ROWS[CORE]
    assert not any(_walk_objects(test_db, s).values())


class _Arrival:
    """A request that arrives while the run waits: *statement* in its own
    session and thread. ``waited`` is how long it took to be answered, in
    seconds: printed for the record, never asserted."""

    def __init__(self, engine, statement: str):
        self.engine = engine
        self.conn = engine.connect()
        self.transaction = self.conn.begin()
        self.conn.execute(text("SET LOCAL statement_timeout = '60s'"))
        self.pid = self.conn.execute(text("SELECT pg_backend_pid()")).scalar()
        self.statement = statement
        self.outcome: dict = {}
        self.thread = threading.Thread(target=self._run)

    def _run(self) -> None:
        started = time.monotonic()
        try:
            self.conn.execute(text(self.statement))
            self.outcome["answered"] = True
        except Exception as exc:  # reported by the assertion that reads it
            self.outcome["error"] = exc
        self.outcome["waited"] = time.monotonic() - started

    def start_and_queue(self, engine) -> str:
        """Start it, and return the relation it waits for once it waits."""
        self.thread.start()
        return until_the_pid_waits(engine, self.pid)

    def finish(self) -> dict:
        self.thread.join(timeout=PROCESS_SECONDS)
        self.end()
        return self.outcome

    def end(self) -> None:
        """Roll back and close, whatever state the request is in. The tests'
        ``finally`` calls it too: an arrival left "idle in transaction" by a
        test that failed half-way holds what the schema's DROP needs, and the
        teardown waited for it until the job's limit (#2635). A request still
        waiting is cancelled first, so the rollback does not wait behind it.
        Calling it again does nothing."""
        if self.thread.is_alive():
            with self.engine.connect() as conn:
                conn.execute(text("SELECT pg_cancel_backend(:pid)"), {"pid": self.pid})
                conn.rollback()
            self.thread.join(timeout=PROCESS_SECONDS)
        if self.transaction.is_active:
            self.transaction.rollback()
        self.conn.close()


#: The staged leg, in the order the run takes its locks: the table, the mode
#: the run waits for, what the session in its way ran, what the arriving
#: request runs, and how long the session in the way stays from the moment the
#: run is seen waiting for it: 100 ms of each 500 ms bound and 300 ms of the
#: 1 s one, so every wait ends well inside its bound, and each is long enough
#: to show in the arrivals' waits.
STAGES = (
    (
        "users",
        "ShareRowExclusiveLock",
        WRITING["users"],
        'UPDATE "{schema}".users SET email = email WHERE false',
        0.1,
    ),
    (
        "feature_flags",
        "ShareRowExclusiveLock",
        WRITING["feature_flags"],
        'UPDATE "{schema}".feature_flags SET name = name WHERE false',
        0.1,
    ),
    (
        COVERAGE_TABLE,
        "AccessExclusiveLock",
        'SELECT count(*) FROM "{schema}".experiments',
        'SELECT count(*) FROM "{schema}".experiments',
        0.3,
    ),
)


@pytest.mark.regression
def test_requests_that_arrive_during_one_run_from_0_49_0_wait_until_it_commits(
    test_db, scratch_schema, tmp_path
):
    """(e) The whole run of 0.50.0, each of its three waits met and let go: a
    session writing ``users``, one writing a flag and one that read
    ``experiments`` each stay a while (``STAGES``) once ``pg_locks`` shows the
    run waiting for it, and let go inside that block's bound (the wait for the
    arrival to queue is a handshake; only the rest of the stay is a sleep). A
    write to ``users``, a flag write and a
    read of ``experiments`` arrive at the moment of each wait, queue behind the
    run (``pg_locks`` shows each waiting for its table), and are answered once
    it commits: the first waits through all three of the run's waits, the
    second through two, the read through the last alone. The run applies the
    three revisions. Each wait is printed, not asserted."""
    tree = _starting(test_db, CORE, scratch_schema, tmp_path, FROM_0_49_0)
    s = scratch_schema
    ids = {
        "users": str(_user(test_db, s).id),
        "feature_flags": _insert_flag(test_db, s, "written"),
    }
    out = tmp_path / "walk-e.json"
    holders, arrivals = {}, {}
    try:
        for table, _, held_by, _, _ in STAGES:
            holder = test_db.connect()
            holders[table] = (holder, holder.begin())
            statement = held_by.format(schema=s)
            holder.execute(
                text(statement), {"id": ids[table]} if ":id" in statement else {}
            )
        with _timed_in_the_background(
            tree, s, out, "upgrade", RELEASED_0_50_0_CORE_HEAD
        ) as (
            process,
            name,
        ):
            for table, mode, _, arriving, stays in STAGES:
                _until_waiting_for(test_db, process, name, _waiting_on(s, table, mode))
                seen = time.monotonic()
                arrivals[table] = _Arrival(test_db, arriving.format(schema=s))
                assert arrivals[table].start_and_queue(test_db) == f"{s}.{table}"
                time.sleep(max(0.0, seen + stays - time.monotonic()))
                holders[table][1].rollback()
            stderr = process.communicate(timeout=PROCESS_SECONDS)[1]
        outcomes = {table: arrival.finish() for table, arrival in arrivals.items()}
    finally:
        # Every session this test opened ends here, whatever failed: when the
        # run ended at a bound, the arrivals were left "idle in transaction"
        # and the teardown's DROP waited for them (#2635).
        for arrival in arrivals.values():
            arrival.end()
        for holder, transaction in holders.values():
            if transaction.is_active:
                transaction.rollback()
            holder.close()
    assert process.returncode == 0, stderr[-3000:]
    spans = _spans(json.loads(out.read_text(encoding="utf-8")))
    print(f"(e) spans, each wait let go: {[(n, round(t, 4)) for n, t in spans]}")
    for table, outcome in outcomes.items():
        print(f"(e) a request for {table} waited {outcome.get('waited', 0):.3f} s")
        assert outcome.get("answered") is True, (table, outcome)
    assert [name for name, _ in spans] == WALK_SPANS
    assert _rows(test_db, s) == RELEASED_0_50_0_ROWS[CORE]
    assert all(_walk_objects(test_db, s).values())


@pytest.mark.regression
def test_a_reader_of_experiments_held_ends_the_run_at_t1932s_bound_and_applies_nothing(
    test_db, scratch_schema, tmp_path
):
    """(f) A session that read ``experiments`` and never lets go: the run's
    last wait, ``t1932_experiment_coverage``'s, ends at its bound with that
    revision's refusal, after both flag revisions ran. ``alembic_version`` is
    still 0.49.0's, no revision's table exists and ``experiments`` has no
    coverage column. A read of ``experiments`` that arrived when the run began
    to wait queued behind it and is answered once it ends (its wait is
    printed)."""
    tree = _starting(test_db, CORE, scratch_schema, tmp_path, FROM_0_49_0)
    s = scratch_schema
    expected = _load_revision(s, COVERAGE_REVISION)._lock_refusal()
    out = tmp_path / "walk-f.json"
    reading = _reading(s, COVERAGE_TABLE)
    with _holding(test_db, reading):
        with _timed_in_the_background(
            tree, s, out, "upgrade", RELEASED_0_50_0_CORE_HEAD
        ) as (
            process,
            name,
        ):
            _until_waiting_for(
                test_db,
                process,
                name,
                _waiting_on(s, COVERAGE_TABLE, "AccessExclusiveLock"),
            )
            arrival = _Arrival(test_db, reading)
            try:
                waited_for = arrival.start_and_queue(test_db)
                stderr = process.communicate(timeout=PROCESS_SECONDS)[1]
                outcome = arrival.finish()
            finally:
                arrival.end()
    spans = _spans(json.loads(out.read_text(encoding="utf-8")))
    print(f"(f) spans, reader held: {[(n, round(t, 4)) for n, t in spans]}")
    print(f"(f) a read of experiments waited {outcome.get('waited', 0):.3f} s")
    print(f"(f) stderr tail:\n{stderr[-1500:]}")
    assert waited_for == f"{s}.{COVERAGE_TABLE}", waited_for
    assert process.returncode != 0
    assert _refusal(stderr) == expected
    assert "statement timeout" not in stderr
    assert outcome.get("answered") is True, outcome
    assert _rows(test_db, s) == RELEASED_0_49_0_ROWS[CORE]
    assert not any(_walk_objects(test_db, s).values())


# ---------------------------------------------------------------------------
# 12. The scratch schema's teardown
# ---------------------------------------------------------------------------
def _end_backend(engine, pid: int) -> None:
    with engine.connect() as conn:
        conn.execute(text("SELECT pg_terminate_backend(:pid)"), {"pid": pid})
        conn.commit()


@pytest.mark.regression
def test_the_scratch_teardown_ends_at_its_bound_when_a_session_stays_open(test_db):
    """(#2635) A session left "idle in transaction" on a scratch schema, as
    the release walk's arrivals were once its run ended at a bound: the
    teardown's DROP fails at ``DROP_LOCK_TIMEOUT`` (SQLSTATE 55P03), naming
    that session, instead of waiting for it until the job's limit. A watchdog
    ends the session after ``WATCHDOG_SECONDS``, so a teardown with no bound
    ends there and fails this test rather than hanging it."""
    schema = f"prereqpin_{uuid.uuid4().hex[:8]}"
    with test_db.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        conn.execute(text(f'CREATE TABLE "{schema}".left_open (id integer)'))
    session = test_db.connect()
    session.begin()
    session.execute(text(f'SELECT count(*) FROM "{schema}".left_open'))
    pid = session.execute(text("SELECT pg_backend_pid()")).scalar()
    watchdog = threading.Timer(WATCHDOG_SECONDS, _end_backend, (test_db, pid))
    watchdog.start()
    try:
        started = time.monotonic()
        with pytest.raises(
            AssertionError, match=rf"\({pid}, 'idle in transaction'"
        ) as failed:
            _drop_scratch(test_db, schema)
        print(f"the teardown failed after {time.monotonic() - started:.1f} s:")
        print(failed.value)
        assert getattr(failed.value.__cause__.orig, "pgcode", None) == "55P03"
    finally:
        watchdog.cancel()
        watchdog.join()
        session.invalidate()
        session.close()
        _drop_scratch(test_db, schema)
