"""``t1932_experiment_coverage``: each experiment's traffic coverage, through the transitions (#1932).

The revision adds ``experiments.coverage_percentage`` (NOT NULL, server default
100) and the check ``ck_experiments_coverage_percentage``, each only when
absent, and nothing else. A schema built by ``create_all`` already has both, so
the tests that start from before it take a bootstrapped schema with the column
DROPPED (the check goes with it) and ``alembic_version`` at the revision it
extends (``t2014_flag_prerequisites``, and the modules head: a database
already at the previous revision), in each profile, and run the documented
commands. One run from 0.49.0's heads, which applies
``t2013_flag_approvals`` and ``t2014_flag_prerequisites`` before this
revision in one transaction, is ``test_flag_prerequisites_migration.py``'s
release walk. Then:

1. ``alembic upgrade heads``: the ``alembic_version`` rows are this release's
   (printed, with the column and the check), every experiment stored before
   reads 100, nothing else of ``experiments`` changes, and autogenerate is
   empty;
2. an upgraded database and a bootstrapped one have the same columns, checks
   and indexes on ``experiments``, compared by name;
3. the check holds on both: 1, 37 and 100 are stored and an insert that names
   no value stores 100; 0, 101 and -1 are refused;
4. the previous release's code (this tree without the revision, the column and
   what reads it) creates, changes, clones and starts experiments on this
   schema: what it creates stores 100, a stored 10 stays through its change,
   and it enrols every eligible user whatever is stored;
5. the statements each direction runs, captured online: the upgrade's two
   ALTERs straight between the bound and the reset, the downgrade's one; and
   what the run's own backend holds before its commit (``pg_locks``): exactly
   ``experiments`` in ACCESS EXCLUSIVE, and alembic's bookkeeping;
6. the waits, each leg naming its revision, never ``heads``: a session reading
   ``experiments`` ends the upgrade at its bound with this revision's refusal,
   applying nothing, and the next run goes through; a deadlock in one run from
   0.48.0 ends it with the same refusal and applies none of the run; a session
   that read ``api_keys`` and then ``experiments`` ends the downgrade to 0.49.0's
   heads (one run, which undoes ``t2014_flag_prerequisites`` and
   ``t2013_flag_approvals`` after this revision) with its refusal, changing
   nothing, or, gone within the bound, lets it run through; while that run
   waits for ``feature_flags``, a later table, a read of ``experiments`` is
   queued behind it, and is answered only once the run has committed;
7. while the upgrade waits for ``experiments``, a new SDK-shaped read of it
   waits with it, and is answered once the run ends; while a session holds
   ``experiments`` in ACCESS EXCLUSIVE, as the upgrade's block does, flag
   evaluation and the ruleset are answered, and the experiment list is not;
8. the downgrade drops the column and every stored value and nothing else, and
   an upgrade afterwards reads 100 everywhere;
9. offline (``--sql``), both directions refuse and emit no DDL;
10. this release, still running against the downgraded schema, answers 500 to
    what reads an experiment row, and flag evaluation and the ruleset are still
    answered; after one run to 0.49.0's heads, which also undoes
    ``t2014_flag_prerequisites``, they answer 500 too;
11. ``alembic heads`` names exactly this revision and the modules head.
"""

from __future__ import annotations

import importlib.util
import json
import re
import threading
import time
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from backend.tests.integration.database import lock_capture, tree_profiles
from backend.tests.integration.database.experiment_coverage_column import (
    without_the_experiment_coverage,
)
from backend.tests.integration.database.lock_capture import until_the_pid_waits
from backend.tests.integration.database.test_flag_environments_migration import (
    _captured,
    _columns,
    _constraints,
    _deadlocks,
    _holding,
    _indexes,
    _insert_key,
    _key_column,
    _rows,
    _scratch,
    _set_aside,
    _stamp,
    _tables,
    _token,
    _until_waiting_for,
    _user,
    _waiting_for,
)
from backend.tests.integration.database.test_flag_environments_migration import (
    _to_previous_release as _to_0_48_0,
)
from backend.tests.integration.database.test_flag_split_migration import (
    _CLIENT,
    _CLIENT_ENV,
    PROCESS_SECONDS,
    _answers,
    _counted_a_deadlock,
    _evaluate,
    _in_the_background,
    _insert_flag,
    _leg,
    _reading,
    _refusal,
    _split_columns,
    _table_lock,
)
from backend.tests.integration.database.tree_profiles import CORE, FULL

pytestmark = [pytest.mark.integration]

#: This revision, the core revision it extends, 0.49.0's core head and
#: 0.48.0's.
REVISION = "t1932_experiment_coverage"
PREVIOUS_CORE_HEAD = "t2014_flag_prerequisites"
RELEASED_0_49_0_CORE_HEAD = "t1934_metric_window"
RELEASED_0_48_0_CORE_HEAD = "t449_identity_aliases"
#: The core head of this tree.
CORE_HEAD = "t1932_experiment_coverage"
MODULES_HEAD = "modules_0006_saml_requests"

#: The revision below this one: where this revision's own upgrade starts, and
#: where the downgrade that undoes it alone ends.
PREVIOUS_ROWS = {
    CORE: {PREVIOUS_CORE_HEAD},
    FULL: {PREVIOUS_CORE_HEAD, MODULES_HEAD},
}
#: 0.49.0's released heads: where the one-run downgrade ends.
RELEASED_0_49_0_ROWS = {
    CORE: {RELEASED_0_49_0_CORE_HEAD},
    FULL: {RELEASED_0_49_0_CORE_HEAD, MODULES_HEAD},
}
#: What that run drops besides the column: the tables of the two revisions
#: between.
FLAG_TABLES = (
    "flag_prerequisites",
    "flag_environment_policies",
    "flag_approval_requests",
)
ROWS = {CORE: {CORE_HEAD}, FULL: {CORE_HEAD, MODULES_HEAD}}
#: Where every downgrade leg starts: this revision's own rows, whatever later
#: revision the tree's head is.
REVISION_ROWS = {CORE: {REVISION}, FULL: {REVISION, MODULES_HEAD}}

TABLE = "experiments"
COLUMN = "coverage_percentage"
CHECK = "ck_experiments_coverage_percentage"
#: The column after either path: (``format_type``, NOT NULL, default).
EXPECTED_COLUMN = ("integer", True, "100")
#: The check after either path, as PostgreSQL prints it.
EXPECTED_CHECK = (
    CHECK,
    "c",
    "CHECK (((coverage_percentage >= 1) AND (coverage_percentage <= 100)))",
)
#: What the revision locks among the tables that exist before it runs.
DECLARED = {TABLE: {"AccessExclusiveLock"}}

#: The full-profile case needs a ``modules/`` directory; the core one builds
#: its own sealed tree and runs in either checkout.
BOTH_PROFILES = [CORE, pytest.param(FULL, marks=pytest.mark.modules)]

UPGRADED = "upgraded"
BOOTSTRAPPED = "bootstrapped"


@pytest.fixture
def scratch_schema(test_db):
    yield from _scratch(test_db, "coverage")


@pytest.fixture
def reference_schema(test_db):
    yield from _scratch(test_db, "coverageref")


# ---------------------------------------------------------------------------
# Reading the catalog and the rows
# ---------------------------------------------------------------------------
def _coverage_column(engine, schema: str):
    """The column as (``format_type``, NOT NULL, default), or None."""
    found = [row[1:] for row in _columns(engine, schema, TABLE) if row[0] == COLUMN]
    return found[0] if found else None


def _check(engine, schema: str):
    found = [c for c in _constraints(engine, schema, TABLE) if c[0] == CHECK]
    return found[0] if found else None


def _definition(engine, schema: str) -> tuple:
    """``experiments``' columns by name, constraints and indexes, schema-neutral."""
    return (
        {row[0]: row[1:] for row in _columns(engine, schema, TABLE)},
        _constraints(engine, schema, TABLE),
        _indexes(engine, schema, TABLE),
    )


def _coverages(engine, schema: str) -> dict[str, int]:
    """Each experiment's key -> its coverage."""
    with engine.connect() as conn:
        rows = conn.execute(
            text(f'SELECT key, {COLUMN} FROM "{schema}".{TABLE} ORDER BY key')
        ).all()
    return dict(rows)


def _stored(engine, schema: str) -> list[str]:
    """Every row of ``experiments``, every column but the coverage, as JSON."""
    with engine.connect() as conn:
        return sorted(
            json.dumps(row, sort_keys=True)
            for row in conn.execute(
                text(f"SELECT to_jsonb(e) - '{COLUMN}' FROM \"{schema}\".{TABLE} e")
            ).scalars()
        )


def _report(profile, label, engine, schema) -> None:
    print(f"[{profile}] {label}: alembic_version={sorted(_rows(engine, schema))}")
    print(
        f"[{profile}] {label}: {TABLE}.{COLUMN}={_coverage_column(engine, schema)}, "
        f"check={_check(engine, schema)}"
    )


VERSIONS = (
    Path(__file__).resolve().parents[3] / "app" / "db" / "migrations" / "versions"
)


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
# Building the databases
# ---------------------------------------------------------------------------
def _bootstrapped(profile, schema, tmp_path, tree=None):
    tree = tree or tree_profiles.tree_for(profile, tmp_path)
    created = tree_profiles.bootstrap_schema(tree, schema)
    assert created.returncode == 0, created.stderr[-3000:]
    return tree


def _to_the_previous_revision(engine, profile, schema) -> None:
    """Turn a bootstrapped *schema* into one at the revision below this one:
    no column, no check, ``t2014_flag_prerequisites``' rows."""
    with engine.begin() as conn:
        # IF EXISTS: a plant that removes it from the model leaves create_all
        # without it, and the test must reach the assertion that says so.
        conn.execute(
            text(f'ALTER TABLE "{schema}".{TABLE} DROP COLUMN IF EXISTS {COLUMN}')
        )
    _stamp(engine, schema, PREVIOUS_ROWS[profile])
    assert _coverage_column(engine, schema) is None
    assert _check(engine, schema) is None


def _at_the_previous_revision(test_db, profile, schema, tmp_path, tree=None):
    """A schema at the revision below this one, and the tree to upgrade it
    with."""
    tree = _bootstrapped(profile, schema, tmp_path, tree)
    _to_the_previous_revision(test_db, profile, schema)
    return tree


def _at_this_revision(test_db, profile, schema, tmp_path):
    """A schema whose ``alembic_version`` is this revision's, named: a
    downgrade from here runs this revision's downgrade first."""
    tree = _bootstrapped(profile, schema, tmp_path)
    _stamp(test_db, schema, REVISION_ROWS[profile])
    assert _coverage_column(test_db, schema) == EXPECTED_COLUMN
    return tree


def _upgrade(tree, schema: str):
    return tree_profiles.alembic(tree, schema, "upgrade", "heads")


def _at_head(test_db, profile, built_by, schema, tmp_path):
    if built_by == UPGRADED:
        tree = _at_the_previous_revision(test_db, profile, schema, tmp_path)
        upgrade = _upgrade(tree, schema)
        assert upgrade.returncode == 0, upgrade.stderr[-3000:]
        return tree
    return _bootstrapped(profile, schema, tmp_path)


def _insert_experiment(engine, schema: str, coverage=None, status="DRAFT") -> str:
    """An experiment written with SQL, its coverage only where one is given, so
    it can be written before the column exists too. Returns its key."""
    suffix = uuid.uuid4().hex[:8]
    with engine.begin() as conn:
        owner = conn.execute(
            text(
                f'INSERT INTO "{schema}".users (id, username, email, hashed_password, '
                "is_active, is_superuser, role, created_at, updated_at) VALUES "
                "(gen_random_uuid(), :u, :e, 'x', true, false, 'ADMIN', now(), now()) "
                "RETURNING id"
            ),
            {"u": f"coverage_{suffix}", "e": f"coverage_{suffix}@coverage.test"},
        ).scalar()
        columns = {
            "id": str(uuid.uuid4()),
            "name": f"Coverage {suffix}",
            "key": f"coverage-{suffix}",
            "status": status,
            "experiment_type": "A_B",
            "optimization_type": "fixed",
            "sequential_testing_enabled": False,
            "bayesian_enabled": False,
            "owner_id": owner,
        }
        if coverage is not None:
            columns[COLUMN] = coverage
        names = ", ".join([*columns, "created_at", "updated_at"])
        values = ", ".join([*(f":{c}" for c in columns), "now()", "now()"])
        conn.execute(
            text(f'INSERT INTO "{schema}".{TABLE} ({names}) VALUES ({values})'),
            columns,
        )
    return columns["key"]


# ---------------------------------------------------------------------------
# 1-3. The upgrade, the definitions and the check
# ---------------------------------------------------------------------------
@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_an_earlier_database_gains_the_column_and_the_check_and_old_rows_read_100(
    profile, test_db, scratch_schema, tmp_path
):
    """Existing experiments are unchanged: each reads 100, every other column
    of every row is what it was, and autogenerate finds nothing to add."""
    tree = _at_the_previous_revision(test_db, profile, scratch_schema, tmp_path)
    keys = [
        _insert_experiment(test_db, scratch_schema, status=status)
        for status in ("DRAFT", "ACTIVE", "PAUSED", "COMPLETED")
    ]
    before = _stored(test_db, scratch_schema)
    _report(profile, "the previous revision, before", test_db, scratch_schema)

    upgrade = _upgrade(tree, scratch_schema)
    assert upgrade.returncode == 0, upgrade.stderr[-3000:]
    _report(profile, "after upgrade heads", test_db, scratch_schema)
    assert f"Running upgrade {PREVIOUS_CORE_HEAD} -> {REVISION}" in upgrade.stderr
    assert _rows(test_db, scratch_schema) == ROWS[profile]
    assert _coverage_column(test_db, scratch_schema) == EXPECTED_COLUMN
    assert _check(test_db, scratch_schema) == EXPECTED_CHECK
    assert _coverages(test_db, scratch_schema) == dict.fromkeys(sorted(keys), 100)
    assert _stored(test_db, scratch_schema) == before

    generated = tree_profiles.autogenerate(
        tree, scratch_schema, tmp_path, head=tree_profiles.CORE_HEAD
    )
    print(f"[{profile}] autogenerate: {generated.operations}")
    assert generated.body is not None, generated.describe()
    assert generated.operations == [], generated.describe()


@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_an_upgraded_database_and_a_bootstrapped_one_have_the_same_experiments_table(
    profile, test_db, scratch_schema, reference_schema, tmp_path
):
    """Compared by name: an upgraded table has the column last, a bootstrapped
    one before ``workspace_id``, ``id``, ``created_at`` and ``updated_at``."""
    tree = _at_the_previous_revision(test_db, profile, scratch_schema, tmp_path)
    upgrade = _upgrade(tree, scratch_schema)
    assert upgrade.returncode == 0, upgrade.stderr[-3000:]
    _bootstrapped(profile, reference_schema, tmp_path / "reference")
    upgraded = _definition(test_db, scratch_schema)
    bootstrapped = _definition(test_db, reference_schema)
    assert upgraded == bootstrapped
    assert upgraded[0][COLUMN] == EXPECTED_COLUMN
    assert EXPECTED_CHECK in upgraded[1]


@pytest.mark.regression
@pytest.mark.parametrize("built_by", [UPGRADED, BOOTSTRAPPED])
def test_the_check_stores_1_to_100_and_refuses_the_rest(
    built_by, test_db, scratch_schema, tmp_path
):
    _at_head(test_db, CORE, built_by, scratch_schema, tmp_path)
    stored = {
        _insert_experiment(test_db, scratch_schema, coverage): coverage
        for coverage in (1, 37, 100)
    }
    stored[_insert_experiment(test_db, scratch_schema)] = 100
    assert _coverages(test_db, scratch_schema) == stored
    for refused in (0, 101, -1):
        with pytest.raises(IntegrityError) as raised:
            _insert_experiment(test_db, scratch_schema, refused)
        assert CHECK in str(raised.value), refused
    assert _coverages(test_db, scratch_schema) == stored


# ---------------------------------------------------------------------------
# 4. The previous release on this schema
# ---------------------------------------------------------------------------
def _previous_release(profile: str, tmp_path) -> Path:
    """Release N-1: a copy of this tree without the revision, the column and
    what reads it."""
    destination = tmp_path / "release-n-minus-1"
    if profile == FULL:
        tree = tree_profiles.full_tree(destination)
    else:
        tree = tree_profiles.core_tree(destination)
    without_the_experiment_coverage(tree)
    return tree


def _experiment_body(suffix: str) -> dict:
    return {
        "name": f"Coverage {suffix}",
        "key": f"coverage-{suffix}",
        "hypothesis": "the previous release ignores traffic coverage",
        "experiment_type": "a_b",
        "variants": [
            {"name": "control", "is_control": True, "traffic_allocation": 50},
            {"name": "treatment", "is_control": False, "traffic_allocation": 50},
        ],
        "metrics": [
            {
                "name": "Purchase",
                "event_name": f"purchase_{suffix}",
                "metric_type": "conversion",
                "is_primary": True,
            }
        ],
    }


def _set_coverage(engine, schema: str, key: str, coverage: int) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(f'UPDATE "{schema}".{TABLE} SET {COLUMN} = :c WHERE key = :k'),
            {"c": coverage, "k": key},
        )


@pytest.mark.regression
@pytest.mark.parametrize("built_by", [UPGRADED, BOOTSTRAPPED])
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_the_previous_release_writes_and_reads_experiments_on_this_schema(
    profile, built_by, test_db, scratch_schema, tmp_path
):
    """It names the column in no statement: an experiment it creates, and a
    clone it makes, store the server default, 100; a stored 10 stays through
    its change and its start; and it enrols every eligible user, so all 40
    users are assigned at 10."""
    _at_head(test_db, profile, built_by, scratch_schema, tmp_path)
    release_n_minus_1 = _previous_release(profile, tmp_path)
    user = _user(test_db, scratch_schema)
    headers = {"Authorization": f"Bearer {_token(user)}"}
    _, api_key = _insert_key(test_db, scratch_schema, user.id, "production")
    created = {}
    for name in ("plain", "covered"):
        body = _experiment_body(f"{name}-{uuid.uuid4().hex[:6]}")
        ((status, made, _),) = _answers(
            release_n_minus_1,
            scratch_schema,
            tmp_path,
            [["POST", "/api/v1/experiments/", headers, body]],
        )
        assert status in (200, 201), made
        created[name] = (made["id"], body["key"])
    covered_id, covered_key = created["covered"]
    _set_coverage(test_db, scratch_schema, covered_key, 10)
    covered = f"/api/v1/experiments/{covered_id}"
    asked = [
        ["PUT", covered, headers, {"description": "changed by the previous release"}],
        ["POST", f"{covered}/clone", headers, None],
        ["POST", f"{covered}/start", headers, None],
        ["GET", covered, headers, None],
        ["GET", "/api/v1/experiments/", headers, None],
    ]
    users = [f"n1-{n}" for n in range(40)]
    asked += [
        [
            "POST",
            "/api/v1/tracking/assign",
            {"X-API-Key": api_key},
            {"experiment_key": covered_key, "user_id": u},
        ]
        for u in users
    ]
    answered = _answers(release_n_minus_1, scratch_schema, tmp_path, asked)
    statuses = [answer[0] for answer in answered]
    print(f"[{profile}/{built_by}] the previous release answered {statuses[:5]}")
    assert statuses[0] == 200 and statuses[1] in (200, 201), answered[:2]
    assert statuses[2:] == [200] * (len(asked) - 2), answered
    clone_key = answered[1][1]["key"]
    assigned = [answer[1] for answer in answered[5:]]
    assert [a["assigned"] for a in assigned] == [True] * len(users)
    assert {a["reason"] for a in assigned} == {"assigned"}
    for answer in answered[:5]:
        assert COLUMN not in json.dumps(answer[1]), answer
    assert _coverages(test_db, scratch_schema) == {
        created["plain"][1]: 100,
        covered_key: 10,
        clone_key: 100,
    }


# ---------------------------------------------------------------------------
# 5. The statements each direction runs, and what the run holds
# ---------------------------------------------------------------------------
SET = "SET LOCAL lock_timeout = '1s'"
RESET = "SET LOCAL lock_timeout TO DEFAULT"


def _added(schema: str) -> list[str]:
    return [
        SET,
        f"ALTER TABLE {schema}.{TABLE} ADD COLUMN {COLUMN} INTEGER DEFAULT 100 NOT NULL",
        f"ALTER TABLE {schema}.{TABLE} ADD CONSTRAINT {CHECK} CHECK "
        f"({COLUMN} BETWEEN 1 AND 100)",
        RESET,
    ]


@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_the_upgrade_runs_exactly_its_statements(
    profile, test_db, scratch_schema, tmp_path
):
    """The two ALTERs straight between the bound and the reset, and no data
    step. Nothing runs between the ``SET`` and the first ALTER, a read
    included: the catalog is read before the bound is set."""
    tree = _at_the_previous_revision(test_db, profile, scratch_schema, tmp_path)
    captured = _captured(tree, scratch_schema, tmp_path, "upgrade", REVISION)
    for statement in captured:
        print(f"[{profile}] captured: {statement[:200]}")
    assert _rows(test_db, scratch_schema) == REVISION_ROWS[profile]
    assert _set_aside(captured) == _added(scratch_schema)
    first = captured.index(_added(scratch_schema)[1])
    assert captured[first - 1 : first + 3] == _added(scratch_schema)


@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_the_downgrade_runs_exactly_its_statements(
    profile, test_db, scratch_schema, tmp_path
):
    tree = _at_this_revision(test_db, profile, scratch_schema, tmp_path)
    captured = _captured(
        tree, scratch_schema, tmp_path, "downgrade", PREVIOUS_CORE_HEAD
    )
    for statement in captured:
        print(f"[{profile}] captured: {statement[:200]}")
    assert _rows(test_db, scratch_schema) == PREVIOUS_ROWS[profile]
    assert _set_aside(captured) == [
        SET,
        f"ALTER TABLE {scratch_schema}.{TABLE} DROP COLUMN {COLUMN}",
        RESET,
    ]


@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_the_upgrade_holds_exactly_experiments_before_its_commit(
    profile, test_db, scratch_schema, tmp_path
):
    """``pg_locks`` for the run's own backend, read while it is held before
    its commit: ``experiments`` in ACCESS EXCLUSIVE (the column, and the check
    that reads every row once to validate it, under the one lock) and
    alembic's two modes on ``alembic_version``, nothing else."""
    tree = _at_the_previous_revision(
        test_db,
        profile,
        scratch_schema,
        tmp_path,
        tree=lock_capture.pausing_tree(profile, tmp_path),
    )
    _insert_experiment(test_db, scratch_schema)
    with lock_capture.held_before_commit(
        tree, scratch_schema, "upgrade", REVISION
    ) as held:
        found = lock_capture.capture(test_db, held, scratch_schema)
    print(f"[{profile}] captured: {found}")
    assert held.process.returncode == 0, held.output()[-3000:]
    lock_capture.assert_locks(found, DECLARED)
    assert _rows(test_db, scratch_schema) == REVISION_ROWS[profile]


# ---------------------------------------------------------------------------
# 6. The waits
# ---------------------------------------------------------------------------
def _nothing_applied(test_db, schema: str, rows: set) -> None:
    """The schema is what it was: no revision of the run stayed."""
    assert _rows(test_db, schema) == rows
    assert _coverage_column(test_db, schema) is None
    assert _check(test_db, schema) is None


@pytest.mark.regression
def test_a_session_reading_experiments_ends_the_upgrade_with_the_refusal(
    test_db, scratch_schema, tmp_path
):
    """The ``ALTER TABLE`` waits for every session that has read
    ``experiments`` and not ended its transaction, an assignment among them.
    The bound ends the wait (SQLSTATE 55P03) with this revision's refusal, and
    nothing is applied; once the session is gone, the same command runs
    through. Without the ``SET`` only the leg's own ``statement_timeout`` ends
    it (57014), and this fails."""
    tree = _at_the_previous_revision(test_db, CORE, scratch_schema, tmp_path)
    expected = _load_revision(scratch_schema)._lock_refusal()
    started = time.monotonic()
    with _holding(test_db, _reading(scratch_schema, TABLE)):
        upgrade = _leg(tree, scratch_schema, "upgrade", REVISION)
    print(f"refused after {time.monotonic() - started:.3f} s (the whole leg)")
    print(f"upgrade stderr tail:\n{upgrade.stderr[-1500:]}")
    assert upgrade.returncode != 0
    assert _refusal(upgrade.stderr) == expected
    assert "statement timeout" not in upgrade.stderr
    _nothing_applied(test_db, scratch_schema, PREVIOUS_ROWS[CORE])
    again = _leg(tree, scratch_schema, "upgrade", REVISION)
    assert again.returncode == 0, again.stderr[-3000:]
    assert _rows(test_db, scratch_schema) == REVISION_ROWS[CORE]
    assert _coverage_column(test_db, scratch_schema) == EXPECTED_COLUMN
    assert _check(test_db, scratch_schema) == EXPECTED_CHECK


#: The migration session's own deadlock check, in the leg that meets one: below
#: the 1 s bound, so the deadlock is found before the bound ends the wait, and
#: long enough for the other session to be waiting by then.
DEADLOCK_OPTIONS = "-c statement_timeout=10s -c deadlock_timeout=300ms"


@pytest.mark.regression
def test_a_deadlock_ends_the_upgrade_with_the_refusal_and_applies_nothing(
    test_db, scratch_schema, tmp_path
):
    """One run from 0.48.0 holds ``metrics`` (``t1934_metric_window``) while
    this revision, the last of the run, waits for ``experiments``. A session that read the
    experiments and then reads the metrics waits for the run, and the run for
    it: PostgreSQL ends the run with 40P01, and it refuses with the same text
    as a lock timeout, applying none of the run; the session's read goes
    through."""
    tree = _bootstrapped(CORE, scratch_schema, tmp_path)
    _to_0_48_0(test_db, CORE, scratch_schema)
    assert _coverage_column(test_db, scratch_schema) is None
    expected = _load_revision(scratch_schema)._lock_refusal()
    before = _deadlocks(test_db)
    outcome: dict = {}
    with test_db.connect() as session:
        transaction = session.begin()
        session.execute(text("SET LOCAL statement_timeout = '60s'"))
        session.execute(text("SET LOCAL deadlock_timeout = '30s'"))
        pid = session.execute(text("SELECT pg_backend_pid()")).scalar()
        session.execute(text(_reading(scratch_schema, TABLE)))

        def read_the_metrics() -> None:
            try:
                session.execute(text(_reading(scratch_schema, "metrics")))
                outcome["read"] = True
            except Exception as exc:  # reported by the assertion below
                outcome["error"] = exc

        with _in_the_background(
            tree, scratch_schema, "upgrade", REVISION, options=DEADLOCK_OPTIONS
        ) as (process, name):
            _until_waiting_for(
                test_db, process, name, _table_lock(scratch_schema, TABLE)
            )
            reading = threading.Thread(target=read_the_metrics)
            reading.start()
            waited_for = until_the_pid_waits(test_db, pid)
            stderr = process.communicate(timeout=PROCESS_SECONDS)[1]
            reading.join(timeout=PROCESS_SECONDS)
        transaction.rollback()
    assert waited_for == f"{scratch_schema}.metrics", waited_for
    print(f"upgrade stderr tail:\n{stderr[-1500:]}")
    assert process.returncode != 0
    assert expected in stderr, stderr[-3000:]
    assert "statement timeout" not in stderr
    assert outcome == {"read": True}, outcome
    _counted_a_deadlock(test_db, before)
    _nothing_applied(test_db, scratch_schema, {RELEASED_0_48_0_CORE_HEAD})
    assert "flag_environment_settings" not in _tables(test_db, scratch_schema)
    assert _key_column(test_db, scratch_schema) is None
    assert _split_columns(test_db, scratch_schema) == {}


#: The holder of the downgrade leg: an SDK request's reads, its key and then
#: the experiment, in one open transaction.
SDK_READS = ("api_keys", TABLE)


@pytest.mark.regression
@pytest.mark.parametrize("held_past_the_bound", [True, False], ids=["held", "let-go"])
def test_a_downgrade_to_0_49_0s_heads_met_by_an_sdk_request_refuses_or_runs_through(
    held_past_the_bound, test_db, scratch_schema, tmp_path
):
    """One run from this revision to 0.49.0's heads, which undoes this
    revision first and then ``t2014_flag_prerequisites`` and
    ``t2013_flag_approvals``, with a session that read
    ``api_keys`` and then ``experiments`` and has not ended its transaction.
    Held past the bound, the run ends with the downgrade's refusal and nothing
    is changed, the stored values included; let go within it (after 0.3 s),
    the same run goes through. It ends in one of the two, never in the leg's
    own ``statement_timeout``."""
    tree = _at_this_revision(test_db, CORE, scratch_schema, tmp_path)
    stored = {
        _insert_experiment(test_db, scratch_schema, coverage): coverage
        for coverage in (10, 37)
    }
    before = (_definition(test_db, scratch_schema), _coverages(test_db, scratch_schema))
    expected = _load_revision(scratch_schema)._downgrade_lock_refusal()
    holder = test_db.connect()
    transaction = holder.begin()
    for table in SDK_READS:
        holder.execute(text(_reading(scratch_schema, table)))
    try:
        with _in_the_background(
            tree, scratch_schema, "downgrade", RELEASED_0_49_0_CORE_HEAD
        ) as (process, name):
            _until_waiting_for(
                test_db, process, name, _table_lock(scratch_schema, TABLE)
            )
            started = time.monotonic()
            if not held_past_the_bound:
                time.sleep(0.3)
                transaction.rollback()
            stderr = process.communicate(timeout=PROCESS_SECONDS)[1]
            ended = time.monotonic() - started
    finally:
        if transaction.is_active:
            transaction.rollback()
        holder.close()
    print(f"[{held_past_the_bound}] the run ended {ended:.3f} s after it waited")
    print(f"downgrade stderr tail:\n{stderr[-1500:]}")
    assert "statement timeout" not in stderr
    if held_past_the_bound:
        assert process.returncode != 0
        assert _refusal(stderr) == expected
        assert "Refusing to upgrade" not in stderr
        assert _rows(test_db, scratch_schema) == REVISION_ROWS[CORE]
        assert (
            _definition(test_db, scratch_schema),
            _coverages(test_db, scratch_schema),
        ) == before
        assert _coverages(test_db, scratch_schema) == stored
        assert set(FLAG_TABLES) <= _tables(test_db, scratch_schema)
        again = _leg(tree, scratch_schema, "downgrade", RELEASED_0_49_0_CORE_HEAD)
        assert again.returncode == 0, again.stderr[-3000:]
    else:
        assert process.returncode == 0, stderr[-3000:]
    assert _rows(test_db, scratch_schema) == RELEASED_0_49_0_ROWS[CORE]
    assert _coverage_column(test_db, scratch_schema) is None
    assert not set(FLAG_TABLES) & _tables(test_db, scratch_schema)


@pytest.mark.regression
def test_a_read_of_experiments_waits_through_a_later_wait_of_one_downgrade_run(
    test_db, scratch_schema, tmp_path
):
    """One run from this revision to 0.49.0's heads takes ``experiments``
    first, for this revision, and keeps it while ``t2014_flag_prerequisites``'
    downgrade waits for ``feature_flags`` (here behind a session that read the
    flags). By order, never by time: ``pg_locks`` shows the run waiting for
    ``feature_flags`` and, at the same moment, a new read of ``experiments``
    queued for that table and not answered, with ``alembic_version`` still
    this revision's; once the session lets go the run commits, and the read's
    answer has no coverage column, so it was given after the commit. A
    downgrade that did not take ``experiments`` would leave the read with
    nothing to wait for, and this fails."""
    tree = _at_this_revision(test_db, CORE, scratch_schema, tmp_path)
    s = scratch_schema
    _insert_experiment(test_db, s, 37)
    later = _table_lock(s, "feature_flags")
    outcome: dict = {}
    seen: dict = {}
    holder = test_db.connect()
    transaction = holder.begin()
    holder.execute(text(_reading(s, "feature_flags")))
    try:
        with test_db.connect() as sdk:
            sdk_transaction = sdk.begin()
            sdk.execute(text("SET LOCAL statement_timeout = '60s'"))
            pid = sdk.execute(text("SELECT pg_backend_pid()")).scalar()

            def read_an_experiment() -> None:
                try:
                    answer = sdk.execute(text(f'SELECT * FROM "{s}".{TABLE} LIMIT 1'))
                    outcome["columns"] = list(answer.keys())
                except Exception as exc:  # reported by the assertion below
                    outcome["error"] = exc

            with _in_the_background(
                tree, s, "downgrade", RELEASED_0_49_0_CORE_HEAD
            ) as (process, name):
                _until_waiting_for(test_db, process, name, later)
                reading = threading.Thread(target=read_an_experiment)
                reading.start()
                seen["the read waits for"] = until_the_pid_waits(test_db, pid)
                seen["the run still waits for the later table"] = any(
                    later(request) for request in _waiting_for(test_db, name)
                )
                seen["answered"] = dict(outcome)
                seen["rows"] = _rows(test_db, s)
                transaction.rollback()
                stderr = process.communicate(timeout=PROCESS_SECONDS)[1]
                reading.join(timeout=PROCESS_SECONDS)
            sdk_transaction.rollback()
    finally:
        if transaction.is_active:
            transaction.rollback()
        holder.close()
    print(f"while the run waited for feature_flags: {seen}")
    print(f"the read was answered with {len(outcome.get('columns', []))} columns")
    assert seen == {
        "the read waits for": f"{s}.{TABLE}",
        "the run still waits for the later table": True,
        "answered": {},
        "rows": REVISION_ROWS[CORE],
    }
    assert process.returncode == 0, stderr[-3000:]
    assert "error" not in outcome, outcome
    assert "key" in outcome["columns"]
    assert COLUMN not in outcome["columns"]
    assert _rows(test_db, s) == RELEASED_0_49_0_ROWS[CORE]
    assert not set(FLAG_TABLES) & _tables(test_db, s)


# ---------------------------------------------------------------------------
# 7. An SDK request during the wait
# ---------------------------------------------------------------------------
@pytest.mark.regression
def test_an_sdk_read_of_experiments_waits_with_the_run_and_is_answered_once_it_ends(
    test_db, scratch_schema, tmp_path
):
    """While the upgrade waits for ``experiments`` (here held for longer than
    the bound), a new read of it, which every assignment makes first, queues
    behind the upgrade's request; the bound ends the run and the read is
    answered. So the most this revision adds to an assignment's wait is its
    bound. The wait is printed, not asserted."""
    tree = _at_the_previous_revision(test_db, CORE, scratch_schema, tmp_path)
    outcome: dict = {}
    with _holding(test_db, _reading(scratch_schema, TABLE)):
        with test_db.connect() as sdk:
            transaction = sdk.begin()
            sdk.execute(text("SET LOCAL statement_timeout = '60s'"))
            pid = sdk.execute(text("SELECT pg_backend_pid()")).scalar()

            def read_an_experiment() -> None:
                started = time.monotonic()
                try:
                    sdk.execute(text(_reading(scratch_schema, TABLE)))
                    outcome["read"] = True
                except Exception as exc:  # reported by the assertion below
                    outcome["error"] = exc
                outcome["waited"] = time.monotonic() - started

            with _in_the_background(tree, scratch_schema, "upgrade", REVISION) as (
                process,
                name,
            ):
                _until_waiting_for(
                    test_db, process, name, _table_lock(scratch_schema, TABLE)
                )
                reading = threading.Thread(target=read_an_experiment)
                reading.start()
                waited_for = until_the_pid_waits(test_db, pid)
                stderr = process.communicate(timeout=PROCESS_SECONDS)[1]
                reading.join(timeout=PROCESS_SECONDS)
            transaction.rollback()
    print(f"the SDK-shaped read waited {outcome.get('waited', 0):.3f} s")
    assert waited_for == f"{scratch_schema}.{TABLE}", waited_for
    assert process.returncode != 0
    assert _refusal(stderr) == _load_revision(scratch_schema)._lock_refusal()
    assert outcome["read"] is True, outcome
    _nothing_applied(test_db, scratch_schema, PREVIOUS_ROWS[CORE])


#: The API's own bound on any lock it waits for in this leg: a route that
#: waited for ``experiments`` ends with 55P03 within 2 s and answers 500, so
#: the leg never hangs and no time is asserted.
CLIENT_LOCK_TIMEOUT = "-c lock_timeout=2s"


@pytest.mark.regression
def test_flag_evaluation_and_the_ruleset_are_answered_while_experiments_is_locked(
    test_db, scratch_schema, tmp_path
):
    """While another session holds ``experiments`` in ACCESS EXCLUSIVE, the
    lock the upgrade's block takes, a flag evaluation and the ruleset each
    answer 200 within the API's 2 s lock bound: neither waits for that table.
    The experiment list, which reads it, is the control: it waits out the
    bound and answers 500 in the same leg."""
    tree = _bootstrapped(CORE, scratch_schema, tmp_path)
    user = _user(test_db, scratch_schema)
    signed_in = {"Authorization": f"Bearer {_token(user)}"}
    _, key = _insert_key(test_db, scratch_schema, user.id, "production", "sdk:ruleset")
    _insert_flag(test_db, scratch_schema, "coverage-lock-flag")
    asked = [
        _evaluate("coverage-lock-flag", "u1", key),
        ["GET", "/api/v1/sdk/ruleset", {"X-API-Key": key}, None],
        ["GET", "/api/v1/experiments/", signed_in, None],
    ]
    lock = f'LOCK TABLE "{scratch_schema}".{TABLE} IN ACCESS EXCLUSIVE MODE'
    with _holding(test_db, lock):
        answered = _answers_with(
            tree, scratch_schema, tmp_path, asked, {"PGOPTIONS": CLIENT_LOCK_TIMEOUT}
        )
    statuses = [answer[0] for answer in answered]
    print(f"with experiments held: evaluate, ruleset, experiment list -> {statuses}")
    assert statuses == [200, 200, 500], answered
    assert answered[0][1]["reason"] in ("rollout", "targeting_rule"), answered[0]


def _answers_with(tree, schema: str, tmp_path, requests: list, extra_env: dict):
    """``_answers``, with *extra_env* added to the API's environment."""
    stem = f"client-{uuid.uuid4().hex[:6]}"
    script, sent, received = (
        tmp_path / f"{stem}{suffix}" for suffix in (".py", ".in.json", ".out.json")
    )
    script.write_text(_CLIENT, encoding="utf-8")
    sent.write_text(json.dumps(requests), encoding="utf-8")
    done = tree_profiles.run(
        tree,
        [str(script), str(sent), str(received)],
        schema,
        {**_CLIENT_ENV, **extra_env},
    )
    assert done.returncode == 0, done.stdout[-2000:] + done.stderr[-4000:]
    return json.loads(received.read_text(encoding="utf-8"))["answers"]


# ---------------------------------------------------------------------------
# 8. The downgrade
# ---------------------------------------------------------------------------
@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_the_downgrade_drops_the_column_and_every_value_and_nothing_else(
    profile, test_db, scratch_schema, tmp_path
):
    """It does not refuse while values below 100 are stored: they go with the
    column, the check with them, and every other column, constraint and index
    of ``experiments``, and every row, is what it was. An upgrade afterwards
    adds the column back at 100 on every row: the values are lost."""
    tree = _at_this_revision(test_db, profile, scratch_schema, tmp_path)
    keys = [_insert_experiment(test_db, scratch_schema, c) for c in (10, 37, 100)]
    columns, constraints, indexes = _definition(test_db, scratch_schema)
    rows = _stored(test_db, scratch_schema)
    _report(profile, "before the downgrade", test_db, scratch_schema)
    down = tree_profiles.alembic(tree, scratch_schema, "downgrade", PREVIOUS_CORE_HEAD)
    assert down.returncode == 0, down.stderr[-3000:]
    _report(profile, "after the downgrade", test_db, scratch_schema)
    assert f"Running downgrade {REVISION} -> {PREVIOUS_CORE_HEAD}" in down.stderr
    assert _rows(test_db, scratch_schema) == PREVIOUS_ROWS[profile]
    assert _definition(test_db, scratch_schema) == (
        {name: column for name, column in columns.items() if name != COLUMN},
        {c for c in constraints if c[0] != CHECK},
        indexes,
    )
    assert _stored(test_db, scratch_schema) == rows

    again = _upgrade(tree, scratch_schema)
    assert again.returncode == 0, again.stderr[-3000:]
    _report(profile, "after upgrade heads again", test_db, scratch_schema)
    assert _rows(test_db, scratch_schema) == ROWS[profile]
    assert _coverages(test_db, scratch_schema) == dict.fromkeys(sorted(keys), 100)
    assert _stored(test_db, scratch_schema) == rows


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
        assert "ALTER TABLE" not in done.stdout, done.stdout[-3000:]
    assert _rows(test_db, scratch_schema) == REVISION_ROWS[CORE]
    assert _coverage_column(test_db, scratch_schema) == EXPECTED_COLUMN


# ---------------------------------------------------------------------------
# 10. This release on the downgraded schema
# ---------------------------------------------------------------------------
def _started_experiment(tree, schema: str, tmp_path, headers: dict) -> dict:
    suffix = uuid.uuid4().hex[:8]
    body = _experiment_body(suffix)
    ((status, created, _),) = _answers(
        tree, schema, tmp_path, [["POST", "/api/v1/experiments/", headers, body]]
    )
    assert status in (200, 201), created
    experiment = f"/api/v1/experiments/{created['id']}"
    ((status, started, _),) = _answers(
        tree, schema, tmp_path, [["POST", f"{experiment}/start", headers, None]]
    )
    assert status == 200, started
    return {"id": created["id"], "key": body["key"], "event": f"purchase_{suffix}"}


#: What this release answers ``500`` to on the downgraded schema: everything
#: that loads an experiment row, which selects the dropped column.
FAILING = [
    "the experiments",
    "one experiment",
    "its results",
    "create an experiment",
    "change it",
    "pause it",
    "clone it",
    "assign",
    "track",
]
#: And what it still answers: nothing it reads is an experiment row.
ANSWERED = ["evaluate", "ruleset"]


@pytest.mark.regression
def test_this_release_answers_500_where_it_reads_an_experiment_on_the_downgraded_schema(
    test_db, scratch_schema, tmp_path
):
    """Why the database-first rollback's paragraphs name what fails: until
    every task of this release is replaced, every statement that loads an
    experiment selects the column the downgrade dropped. That includes the SDK
    routes that read one, assignment and event tracking; flag evaluation and
    the ruleset read none, and are answered."""
    tree = _at_this_revision(test_db, CORE, scratch_schema, tmp_path)
    user = _user(test_db, scratch_schema)
    signed_in = {"Authorization": f"Bearer {_token(user)}"}
    _, key = _insert_key(test_db, scratch_schema, user.id, "production", "sdk:ruleset")
    sdk = {"X-API-Key": key}
    _insert_flag(test_db, scratch_schema, "coverage-flag")
    running = _started_experiment(tree, scratch_schema, tmp_path, signed_in)
    experiment = f"/api/v1/experiments/{running['id']}"
    requests = {
        "the experiments": ["GET", "/api/v1/experiments/", signed_in, None],
        "one experiment": ["GET", experiment, signed_in, None],
        "its results": [
            "GET",
            f"/api/v1/results/{running['id']}?use_cache=false",
            signed_in,
            None,
        ],
        "assign": [
            "POST",
            "/api/v1/tracking/assign",
            sdk,
            {"experiment_key": running["key"], "user_id": "u1"},
        ],
        "track": [
            "POST",
            "/api/v1/tracking/track",
            sdk,
            {
                "experiment_key": running["key"],
                "user_id": "u1",
                "event_type": running["event"],
            },
        ],
        "evaluate": _evaluate("coverage-flag", "u1", key),
        "ruleset": ["GET", "/api/v1/sdk/ruleset", sdk, None],
    }
    # Asked after the downgrade only: each would change what the others ask.
    once = {
        "create an experiment": [
            "POST",
            "/api/v1/experiments/",
            signed_in,
            _experiment_body(uuid.uuid4().hex[:8]),
        ],
        "change it": ["PUT", experiment, signed_in, {"description": "changed"}],
        "pause it": ["POST", f"{experiment}/pause", signed_in, None],
        "clone it": ["POST", f"{experiment}/clone", signed_in, None],
    }

    def answers(asked) -> dict[str, tuple]:
        answered = _answers(tree, scratch_schema, tmp_path, list(asked.values()))
        return dict(zip(asked, answered))

    before = answers(requests)
    assert {name: a[0] for name, a in before.items()} == dict.fromkeys(requests, 200)
    down = tree_profiles.alembic(tree, scratch_schema, "downgrade", PREVIOUS_CORE_HEAD)
    assert down.returncode == 0, down.stderr[-3000:]
    after = answers({**requests, **once})
    measured = {name: answer[0] for name, answer in after.items()}
    print(f"on the downgraded schema: {measured}")
    assert sorted(measured) == sorted([*FAILING, *ANSWERED])
    assert measured == {
        **dict.fromkeys(FAILING, 500),
        **dict.fromkeys(ANSWERED, 200),
    }


@pytest.mark.regression
def test_after_one_run_to_0_49_0s_heads_flag_evaluation_and_the_ruleset_answer_500_too(
    test_db, scratch_schema, tmp_path
):
    """One run from this revision to 0.49.0's heads also undoes
    ``t2014_flag_prerequisites``, whose table this release reads at every flag
    evaluation and for the ruleset (#2014). Once it has committed, they answer
    500 as assignment does: what the documents add after "still answered"."""
    tree = _at_this_revision(test_db, CORE, scratch_schema, tmp_path)
    user = _user(test_db, scratch_schema)
    signed_in = {"Authorization": f"Bearer {_token(user)}"}
    _, key = _insert_key(test_db, scratch_schema, user.id, "production", "sdk:ruleset")
    sdk = {"X-API-Key": key}
    _insert_flag(test_db, scratch_schema, "coverage-flag")
    running = _started_experiment(tree, scratch_schema, tmp_path, signed_in)
    requests = {
        "assign": [
            "POST",
            "/api/v1/tracking/assign",
            sdk,
            {"experiment_key": running["key"], "user_id": "u1"},
        ],
        "evaluate": _evaluate("coverage-flag", "u1", key),
        "ruleset": ["GET", "/api/v1/sdk/ruleset", sdk, None],
    }

    def statuses() -> dict[str, int]:
        answered = _answers(tree, scratch_schema, tmp_path, list(requests.values()))
        return {name: answer[0] for name, answer in zip(requests, answered)}

    assert statuses() == dict.fromkeys(requests, 200)
    down = tree_profiles.alembic(
        tree, scratch_schema, "downgrade", RELEASED_0_49_0_CORE_HEAD
    )
    assert down.returncode == 0, down.stderr[-3000:]
    assert _rows(test_db, scratch_schema) == RELEASED_0_49_0_ROWS[CORE]
    assert _coverage_column(test_db, scratch_schema) is None
    assert not set(FLAG_TABLES) & _tables(test_db, scratch_schema)
    measured = statuses()
    print(f"after one run to 0.49.0's heads: {measured}")
    assert measured == dict.fromkeys(requests, 500)


# ---------------------------------------------------------------------------
# 11. The heads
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
