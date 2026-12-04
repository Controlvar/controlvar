"""``t2013_flag_approvals``: the approval tables, through the transitions (#2013).

The revision creates ``flag_environment_policies`` and
``flag_approval_requests``, each object only when absent, and nothing else. A
schema built by ``create_all`` already has both, so the tests that start from
before it take a bootstrapped schema with both tables DROPPED and
``alembic_version`` at 0.49.0's heads (``t1934_metric_window``), or at
0.48.0's with everything 0.49.0 adds dropped too, in each profile, and run the
documented commands. Then:

1. ``alembic upgrade heads``: the ``alembic_version`` rows are this release's,
   both tables exist and are empty (no environment requires approval), the
   flag rows and every evaluation answer and ruleset are unchanged, and
   autogenerate is empty;
2. an upgraded database and a bootstrapped one have the same columns,
   constraints and indexes on both tables, compared by name;
3. the constraints hold on both: one pending request per flag and
   environment, the five statuses, ``decided_at`` set exactly when decided,
   the environments and approver roles; deleting a flag deletes its requests
   and deleting a user empties the references;
4. the previous release's code (this tree without the revision, the models
   and the routes' reads and writes of them, ``approval_gate_path.py``)
   serves and writes on this schema: flags are created, changed,
   evaluated and deleted, a flag with a pending request among them, and a
   user referenced by both tables is deleted;
5. the statements each direction runs, captured online: each block between
   the bound and the reset, and no data step;
6. what the upgrade's backend holds before its commit (``lock_capture``): in
   each profile exactly ``users`` and ``feature_flags`` in their declared
   modes, besides ``alembic_version``; a planted read of another table is
   caught; while it holds them, reads of both pass and writes to both wait,
   and the revision scans neither; the downgrade's backend holds the tables it
   drops and both referenced tables in ACCESS EXCLUSIVE;
7. the waits, each leg naming its revision, never ``heads``: a session
   writing ``users`` ends the upgrade at its bound with the ``users`` refusal,
   and one writing ``feature_flags`` with the ``feature_flags`` refusal, each
   applying nothing (the measured waits are printed); a session reading the
   flags ends the downgrade with its refusal, changing nothing;
8. the downgrade drops both tables with a protected environment and a pending
   request present, never refusing, and nothing else; the audit log is
   unchanged; upgrading again gives no environment that requires approval;
9. offline (``--sql``), both directions refuse and emit no DDL;
10. ``alembic heads`` names exactly this revision and the modules head.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, OperationalError

from backend.tests.integration.database import lock_capture, tree_profiles
from backend.tests.integration.database.approval_gate_path import (
    without_the_approval_gate,
)
from backend.tests.integration.database.test_flag_environments_migration import (
    _captured,
    _columns,
    _constraints,
    _holding,
    _indexes,
    _insert_key,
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

#: This revision, the core revision it extends (0.49.0's core head), and
#: 0.48.0's core head.
REVISION = "t2013_flag_approvals"
PREVIOUS_CORE_HEAD = "t1934_metric_window"
RELEASED_0_48_0_CORE_HEAD = "t449_identity_aliases"
#: The core head of this tree.
CORE_HEAD = "t1932_experiment_coverage"
MODULES_HEAD = "modules_0006_saml_requests"

PREVIOUS_ROWS = {CORE: {PREVIOUS_CORE_HEAD}, FULL: {PREVIOUS_CORE_HEAD, MODULES_HEAD}}
RELEASED_0_48_0_ROWS = {
    CORE: {RELEASED_0_48_0_CORE_HEAD},
    FULL: {RELEASED_0_48_0_CORE_HEAD, MODULES_HEAD},
}
ROWS = {CORE: {CORE_HEAD}, FULL: {CORE_HEAD, MODULES_HEAD}}
#: Where every downgrade leg starts: this revision's own rows, whatever later
#: revision the tree's head is.
REVISION_ROWS = {CORE: {REVISION}, FULL: {REVISION, MODULES_HEAD}}

POLICIES = "flag_environment_policies"
REQUESTS = "flag_approval_requests"
TABLES = (POLICIES, REQUESTS)

#: What the upgrade locks among the tables that exist before it runs: each
#: new table's foreign keys take SHARE ROW EXCLUSIVE on the table referenced,
#: and ACCESS SHARE on it too (measured on PostgreSQL 14: both on the table
#: itself), which waits only behind ACCESS EXCLUSIVE.
DECLARED = {
    "users": {"AccessShareLock", "ShareRowExclusiveLock"},
    "feature_flags": {"AccessShareLock", "ShareRowExclusiveLock"},
}
#: What the downgrade locks: dropping a table takes ACCESS EXCLUSIVE on it and
#: on every table it references.
DOWNGRADE_LOCKS = {
    POLICIES: {"AccessExclusiveLock"},
    REQUESTS: {"AccessExclusiveLock"},
    "users": {"AccessExclusiveLock"},
    "feature_flags": {"AccessExclusiveLock"},
}

#: The full-profile case needs a ``modules/`` directory; the core one builds
#: its own sealed tree and runs in either checkout.
BOTH_PROFILES = [CORE, pytest.param(FULL, marks=pytest.mark.modules)]

UPGRADED = "upgraded"
BOOTSTRAPPED = "bootstrapped"

#: Where an upgrade starts: 0.49.0's heads, where it runs this revision
#: alone, and 0.48.0's, where one run applies 0.49.0's three revisions and
#: then this one.
FROM_0_49_0 = "from-0.49.0"
FROM_0_48_0 = "from-0.48.0"
STARTS = [FROM_0_49_0, FROM_0_48_0]


@pytest.fixture
def scratch_schema(test_db):
    yield from _scratch(test_db, "approvals")


@pytest.fixture
def reference_schema(test_db):
    yield from _scratch(test_db, "approvalsref")


# ---------------------------------------------------------------------------
# Reading the catalog and the rows
# ---------------------------------------------------------------------------
def _definition(engine, schema: str) -> dict:
    """Each table's columns by name, constraints and indexes, schema-neutral."""
    return {
        table: (
            {row[0]: row[1:] for row in _columns(engine, schema, table)},
            _constraints(engine, schema, table),
            _indexes(engine, schema, table),
        )
        for table in TABLES
    }


def _count(engine, schema: str, table: str) -> int:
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


def _report(profile, label, engine, schema) -> None:
    present = {table: table in _tables(engine, schema) for table in TABLES}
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


def _drop_the_tables(engine, schema: str) -> None:
    with engine.begin() as conn:
        # IF EXISTS: a plant that removes them from the model leaves create_all
        # without them, and the test must reach the assertion that says so.
        for table in (REQUESTS, POLICIES):
            conn.execute(text(f'DROP TABLE IF EXISTS "{schema}".{table}'))


def _to_0_49_0(engine, profile, schema) -> None:
    """Turn a bootstrapped *schema* into what 0.49.0 leaves."""
    _drop_the_tables(engine, schema)
    _stamp(engine, schema, PREVIOUS_ROWS[profile])
    assert not set(TABLES) & _tables(engine, schema)


def _starting(test_db, profile, schema, tmp_path, start, tree=None):
    """A schema at *start*, and the tree to upgrade it with."""
    tree = _bootstrapped(profile, schema, tmp_path, tree)
    if start == FROM_0_49_0:
        _to_0_49_0(test_db, profile, schema)
    else:
        _to_0_48_0(test_db, profile, schema)
        # The shared 0.48.0 state leaves this revision's tables in place.
        _drop_the_tables(test_db, schema)
        assert not set(TABLES) & _tables(test_db, schema)
    return tree


def _at_this_revision(test_db, profile, schema, tmp_path, tree=None):
    """A schema whose ``alembic_version`` is this revision's, named: a
    downgrade from here runs this revision's downgrade first."""
    tree = _bootstrapped(profile, schema, tmp_path, tree)
    _stamp(test_db, schema, REVISION_ROWS[profile])
    assert set(TABLES) <= _tables(test_db, schema)
    return tree


def _upgrade(tree, schema: str):
    return tree_profiles.alembic(tree, schema, "upgrade", "heads")


def _at_head(test_db, profile, built_by, schema, tmp_path):
    if built_by == UPGRADED:
        tree = _starting(test_db, profile, schema, tmp_path, FROM_0_49_0)
        upgrade = _upgrade(tree, schema)
        assert upgrade.returncode == 0, upgrade.stderr[-3000:]
        return tree
    return _bootstrapped(profile, schema, tmp_path)


def _insert_user(engine, schema: str) -> str:
    suffix = uuid.uuid4().hex[:8]
    with engine.begin() as conn:
        return str(
            conn.execute(
                text(
                    f'INSERT INTO "{schema}".users (id, username, email, '
                    "hashed_password, is_active, is_superuser, role, created_at, "
                    "updated_at) VALUES (gen_random_uuid(), :u, :e, 'x', true, false, "
                    "'DEVELOPER', now(), now()) RETURNING id"
                ),
                {"u": f"approvals_{suffix}", "e": f"approvals_{suffix}@approvals.test"},
            ).scalar()
        )


def _insert_policy(engine, schema: str, environment: str, **columns) -> str:
    values = {
        "id": str(uuid.uuid4()),
        "environment": environment,
        "requires_approval": True,
        **columns,
    }
    names = ", ".join([*values, "created_at", "updated_at"])
    placeholders = ", ".join([*(f":{name}" for name in values), "now()", "now()"])
    with engine.begin() as conn:
        conn.execute(
            text(
                f'INSERT INTO "{schema}".{POLICIES} ({names}) VALUES ({placeholders})'
            ),
            values,
        )
    return values["id"]


SETTINGS = {
    "is_active": True,
    "rollout_percentage": 10,
    "targeting_rules": None,
    "split": None,
}


def _insert_request(engine, schema: str, flag_id: str, **columns) -> str:
    values = {
        "id": str(uuid.uuid4()),
        "feature_flag_id": flag_id,
        "environment": "production",
        "changes": json.dumps({**SETTINGS, "rollout_percentage": 50}),
        "base": json.dumps(SETTINGS),
        **columns,
    }
    names = list(values)
    placeholders = [
        f"CAST(:{name} AS jsonb)" if name in ("changes", "base") else f":{name}"
        for name in names
    ]
    with engine.begin() as conn:
        conn.execute(
            text(
                f'INSERT INTO "{schema}".{REQUESTS} ({", ".join(names)}, created_at, '
                f"updated_at) VALUES ({', '.join(placeholders)}, now(), now())"
            ),
            values,
        )
    return values["id"]


# ---------------------------------------------------------------------------
# 1-3. The upgrade, the definitions and the constraints
# ---------------------------------------------------------------------------
def _sdk_requests(api_key: str) -> list:
    return [_evaluate("approvals-flag", f"user-{n}", api_key) for n in range(20)] + [
        _ruleset(api_key)
    ]


@pytest.mark.regression
@pytest.mark.parametrize("start", STARTS)
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_an_earlier_database_gains_both_tables_and_no_data(
    profile, start, test_db, scratch_schema, tmp_path
):
    """No environment requires approval after the upgrade: no policy row. The
    flags, every evaluation answer and the ruleset's ETag are what they were.
    The previous release reads neither table, so the answers asked before the
    upgrade are asked with this tree."""
    tree = _starting(test_db, profile, scratch_schema, tmp_path, start)
    _insert_flag(test_db, scratch_schema, "approvals-flag", rollout_percentage=50)
    flags = _stored(test_db, scratch_schema, "feature_flags")
    answered = key = None
    if start == FROM_0_49_0:
        # 0.48.0's api_keys has no environment column for this tree to read.
        user = _insert_user(test_db, scratch_schema)
        _, key = _insert_key(test_db, scratch_schema, user, "production", "sdk:ruleset")
        answered = _answers(tree, scratch_schema, tmp_path, _sdk_requests(key))
    _report(profile, f"{start}, before", test_db, scratch_schema)

    upgrade = _upgrade(tree, scratch_schema)
    assert upgrade.returncode == 0, upgrade.stderr[-3000:]
    print(f"[{profile}/{start}] upgrade stderr tail:\n{upgrade.stderr[-1500:]}")
    _report(profile, f"{start}, after upgrade heads", test_db, scratch_schema)
    assert f"Running upgrade {PREVIOUS_CORE_HEAD} -> {REVISION}" in upgrade.stderr
    if start == FROM_0_48_0:
        assert f"Running upgrade {RELEASED_0_48_0_CORE_HEAD} -> " in upgrade.stderr
    assert _rows(test_db, scratch_schema) == ROWS[profile]
    assert {table: _count(test_db, scratch_schema, table) for table in TABLES} == {
        POLICIES: 0,
        REQUESTS: 0,
    }
    if start == FROM_0_49_0:
        # From 0.48.0 the same run adds feature_flags.split too.
        assert _stored(test_db, scratch_schema, "feature_flags") == flags
    if answered is not None:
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
def test_an_upgraded_database_and_a_bootstrapped_one_have_the_same_two_tables(
    profile, test_db, scratch_schema, reference_schema, tmp_path
):
    tree = _starting(test_db, profile, scratch_schema, tmp_path, FROM_0_49_0)
    upgrade = _upgrade(tree, scratch_schema)
    assert upgrade.returncode == 0, upgrade.stderr[-3000:]
    _bootstrapped(profile, reference_schema, tmp_path / "reference")
    upgraded = _definition(test_db, scratch_schema)
    bootstrapped = _definition(test_db, reference_schema)
    for table in TABLES:
        print(f"[{profile}] {table} indexes: {sorted(upgraded[table][2])}")
    assert upgraded == bootstrapped
    pending = [
        i for i in upgraded[REQUESTS][2] if "uq_flag_approval_request_pending" in i
    ]
    assert pending == [
        "CREATE UNIQUE INDEX uq_flag_approval_request_pending ON "
        "<schema>.flag_approval_requests USING btree (feature_flag_id, environment) "
        "WHERE ((status)::text = 'pending'::text)"
    ]


@pytest.mark.regression
@pytest.mark.parametrize("built_by", [UPGRADED, BOOTSTRAPPED])
def test_the_constraints_hold(built_by, test_db, scratch_schema, tmp_path):
    _at_head(test_db, CORE, built_by, scratch_schema, tmp_path)
    user = _insert_user(test_db, scratch_schema)
    flag = _insert_flag(test_db, scratch_schema, "held")
    other = _insert_flag(test_db, scratch_schema, "other")
    first = _insert_request(test_db, scratch_schema, flag, requested_by=user)
    # One pending request per flag and environment, in the database.
    with pytest.raises(IntegrityError) as raised:
        _insert_request(test_db, scratch_schema, flag)
    assert "uq_flag_approval_request_pending" in str(raised.value)
    # Another environment, another flag, and a decided request are not held.
    _insert_request(test_db, scratch_schema, flag, environment="staging")
    _insert_request(test_db, scratch_schema, other)
    _insert_request(
        test_db,
        scratch_schema,
        flag,
        status="rejected",
        decided_by=user,
        decided_at="2026-01-01",
        decision_comment="not now",
    )
    # Each row breaks one check only: PostgreSQL names the first it finds.
    for columns, check in (
        (
            {"status": "approved", "decided_at": "2026-01-01"},
            "check_flag_approval_request_status",
        ),
        ({"environment": "qa"}, "check_flag_approval_request_environment"),
        ({"source_environment": "qa"}, "check_flag_approval_request_source"),
        ({"status": "applied"}, "check_flag_approval_request_decided"),
        (
            {"environment": "development", "decided_at": "2026-01-01"},
            "check_flag_approval_request_decided",
        ),
    ):
        with pytest.raises(IntegrityError) as raised:
            _insert_request(test_db, scratch_schema, other, **columns)
        assert check in str(raised.value), columns
    _insert_policy(test_db, scratch_schema, "production", updated_by=user)
    with pytest.raises(IntegrityError) as raised:
        _insert_policy(test_db, scratch_schema, "production")
    assert "uq_flag_environment_policy" in str(raised.value)
    for columns, check in (
        ({"environment": "qa"}, "check_flag_environment_policy_name"),
        (
            {"environment": "staging", "approver_role": "ANALYST"},
            "check_flag_environment_policy_approver",
        ),
    ):
        with pytest.raises(IntegrityError) as raised:
            _insert_policy(test_db, scratch_schema, **columns)
        assert check in str(raised.value), columns
    # A row naming only what it must requires nothing, and admins approve.
    with test_db.begin() as conn:
        conn.execute(
            text(
                f'INSERT INTO "{scratch_schema}".{POLICIES} (id, environment, '
                "created_at, updated_at) VALUES (gen_random_uuid(), 'development', "
                "now(), now())"
            )
        )
        defaults = conn.execute(
            text(
                f'SELECT requires_approval, approver_role FROM "{scratch_schema}".'
                f"{POLICIES} WHERE environment = 'development'"
            )
        ).one()
        status = conn.execute(
            text(f'SELECT status FROM "{scratch_schema}".{REQUESTS} WHERE id = :id'),
            {"id": first},
        ).scalar()
    assert tuple(defaults) == (False, "ADMIN")
    assert status == "pending"
    # Deleting a user empties its references; deleting a flag deletes its
    # requests and nothing else.
    with test_db.begin() as conn:
        conn.execute(
            text(f'DELETE FROM "{scratch_schema}".users WHERE id = :id'), {"id": user}
        )
        referenced = conn.execute(
            text(
                f'SELECT count(*) FROM "{scratch_schema}".{REQUESTS} WHERE '
                "requested_by IS NOT NULL OR decided_by IS NOT NULL"
            )
        ).scalar()
        updated_by = conn.execute(
            text(f'SELECT count(updated_by) FROM "{scratch_schema}".{POLICIES}')
        ).scalar()
        conn.execute(
            text(f'DELETE FROM "{scratch_schema}".feature_flags WHERE id = :id'),
            {"id": flag},
        )
    assert (referenced, updated_by) == (0, 0)
    assert _count(test_db, scratch_schema, REQUESTS) == 1
    assert _count(test_db, scratch_schema, POLICIES) == 2


# ---------------------------------------------------------------------------
# 4. The previous release on this schema
# ---------------------------------------------------------------------------
def _without_the_approvals(tree: Path) -> None:
    """Remove the revision, the models and the routes' reads and writes of
    them (``approval_gate_path.py``) from the copy at *tree*: release N-1,
    which names neither table."""
    without_the_approval_gate(tree)
    app = tree / "backend" / "app"
    (revision_file,) = (app / "db" / "migrations" / "versions").glob(f"{REVISION}_*.py")
    revision_file.unlink()
    (app / "models" / "flag_approval.py").unlink()
    registry = app / "models" / "__init__.py"
    source = registry.read_text(encoding="utf-8")
    assert source.count('    "flag_approval",\n') == 1
    registry.write_text(source.replace('    "flag_approval",\n', ""), encoding="utf-8")


def _previous_release(profile: str, tmp_path) -> Path:
    destination = tmp_path / "release-n-minus-1"
    if profile == FULL:
        tree = tree_profiles.full_tree(destination)
    else:
        tree = tree_profiles.core_tree(destination)
    _without_the_approvals(tree)
    return tree


@pytest.mark.regression
@pytest.mark.parametrize("built_by", [UPGRADED, BOOTSTRAPPED])
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_the_previous_release_serves_and_writes_on_this_schema(
    profile, built_by, test_db, scratch_schema, tmp_path
):
    """It names neither table. It creates, changes, toggles, evaluates and
    deletes flags, one of them with a pending request (the request goes with
    it), and deletes a user referenced by a policy and a request (the
    references are emptied)."""
    _at_head(test_db, profile, built_by, scratch_schema, tmp_path)
    release_n_minus_1 = _previous_release(profile, tmp_path)
    admin = _user(test_db, scratch_schema)
    headers = {"Authorization": f"Bearer {_token(admin)}"}
    _, key = _insert_key(test_db, scratch_schema, admin.id, "production", "sdk:ruleset")
    held = _insert_flag(test_db, scratch_schema, "held-flag")
    requester = _insert_user(test_db, scratch_schema)
    _insert_policy(test_db, scratch_schema, "production", updated_by=requester)
    _insert_request(test_db, scratch_schema, held, requested_by=requester)
    body = {"key": "made-by-n-minus-1", "name": "Made by N-1", "is_active": False}
    ((status, made, _),) = _answers(
        release_n_minus_1,
        scratch_schema,
        tmp_path,
        [["POST", "/api/v1/feature-flags/", headers, body]],
    )
    assert status in (200, 201), made
    flag = f"/api/v1/feature-flags/{made['id']}"
    asked = [
        ["PUT", flag, headers, {"rollout_percentage": 30, "description": "N-1"}],
        ["POST", f"{flag}/toggle", headers, {}],
        _evaluate("made-by-n-minus-1", "u1", key),
        _ruleset(key),
        ["DELETE", f"/api/v1/feature-flags/{held}", headers, None],
        ["DELETE", f"/api/v1/users/{requester}", headers, None],
    ]
    answered = _answers(release_n_minus_1, scratch_schema, tmp_path, asked)
    statuses = [answer[0] for answer in answered]
    print(f"[{profile}/{built_by}] the previous release answered {statuses}")
    assert statuses == [200, 200, 200, 200, 204, 204], answered
    assert answered[2][1]["enabled"] in (True, False)
    assert _count(test_db, scratch_schema, REQUESTS) == 0
    assert _stored(test_db, scratch_schema, POLICIES) != []
    with test_db.connect() as conn:
        updated_by = conn.execute(
            text(f'SELECT updated_by FROM "{scratch_schema}".{POLICIES}')
        ).scalar()
    assert updated_by is None


# ---------------------------------------------------------------------------
# 5. The statements each direction runs
# ---------------------------------------------------------------------------
SET = "SET LOCAL lock_timeout = '500ms'"
RESET = "SET LOCAL lock_timeout TO DEFAULT"


def _shape(statement: str) -> str:
    """A statement as its verb and its object: the bound and its reset
    whole, ``CREATE TABLE <table>`` and ``CREATE [UNIQUE] INDEX <name>``."""
    if statement.startswith("SET LOCAL"):
        return statement
    found = re.match(
        r"(CREATE TABLE|CREATE (?:UNIQUE )?INDEX|DROP TABLE) (\S+)", statement
    )
    assert found, statement
    return f"{found.group(1)} {found.group(2).split('.')[-1]}"


def _upgrade_shape(schema: str) -> list[str]:
    return [
        SET,
        f"CREATE TABLE {POLICIES}",
        f"CREATE INDEX ix_{schema}_{POLICIES}_created_at",
        RESET,
        SET,
        f"CREATE TABLE {REQUESTS}",
        f"CREATE INDEX ix_{schema}_{REQUESTS}_created_at",
        "CREATE INDEX ix_flag_approval_requests_feature_flag_id",
        "CREATE UNIQUE INDEX uq_flag_approval_request_pending",
        RESET,
    ]


@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_the_upgrade_and_the_downgrade_run_exactly_their_statements(
    profile, test_db, scratch_schema, tmp_path
):
    """Each block between the bound and the reset, with only reads of the
    catalog (each object's existence) set aside around its statements, and
    no data step in either direction."""
    tree = _starting(test_db, profile, scratch_schema, tmp_path, FROM_0_49_0)
    captured = _captured(tree, scratch_schema, tmp_path, "upgrade", REVISION)
    for statement in captured:
        print(f"[{profile}] upgrade captured: {statement[:200]}")
    assert _rows(test_db, scratch_schema) == REVISION_ROWS[profile]
    # _set_aside fails if a read it sets aside reads anything but the catalog.
    remaining = _set_aside(captured)
    assert [_shape(s) for s in remaining] == _upgrade_shape(scratch_schema)
    assert remaining[8].endswith("WHERE status = 'pending'"), remaining[8]

    captured = _captured(
        tree, scratch_schema, tmp_path, "downgrade", PREVIOUS_CORE_HEAD
    )
    for statement in captured:
        print(f"[{profile}] downgrade captured: {statement[:200]}")
    assert _rows(test_db, scratch_schema) == PREVIOUS_ROWS[profile]
    assert [_shape(s) for s in _set_aside(captured)] == [
        SET,
        f"DROP TABLE {REQUESTS}",
        RESET,
        SET,
        f"DROP TABLE {POLICIES}",
        RESET,
    ]
    for statement in _set_aside(captured):
        verb = statement.split(" ", 1)[0].upper()
        assert verb not in {"INSERT", "UPDATE", "DELETE"}, statement


# ---------------------------------------------------------------------------
# 6. What the run's backend holds before its commit
# ---------------------------------------------------------------------------
def _held(test_db, profile, schema, tmp_path, *alembic_args, plant=None, probes=None):
    """``alembic <alembic_args>`` from a pausing copy, held before its
    commit; the capture, once the run has committed. Each of *probes*
    (``{name: statement}``) is run while the run is held, and what it did is
    returned beside the capture."""
    tree = lock_capture.pausing_tree(profile, tmp_path)
    if alembic_args[0] == "upgrade":
        _starting(test_db, profile, schema, tmp_path, FROM_0_49_0, tree=tree)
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


#: Planted after the revision's own steps: a read of a table it does not
#: declare.
READS_API_KEYS = (
    "_op.get_bind().exec_driver_sql(\n"
    "    f'SELECT count(*) FROM \"{_schema}\".api_keys'\n"
    ")"
)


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


def _scans(engine, schema: str) -> dict:
    """``{table: seq_scan + idx_scan}`` of ``users`` and ``feature_flags``."""
    with engine.connect() as conn:
        conn.execute(text("SELECT pg_stat_clear_snapshot()"))
        rows = conn.execute(
            text(
                "SELECT relname, coalesce(seq_scan, 0) + coalesce(idx_scan, 0) "
                "FROM pg_stat_user_tables WHERE schemaname = :s "
                "AND relname IN ('users', 'feature_flags')"
            ),
            {"s": schema},
        ).all()
    return dict(rows)


def _settled_scans(engine, schema: str, expected_at_least: dict) -> dict:
    """The counts once the statistics have caught up with *expected_at_least*
    (they reach this session a little after the other's transaction ends)."""
    deadline = time.monotonic() + 30
    while True:
        found = _scans(engine, schema)
        if all(found.get(t, 0) >= n for t, n in expected_at_least.items()):
            return found
        assert time.monotonic() < deadline, (found, expected_at_least)
        time.sleep(0.2)


def _blocked(engine, statement: str) -> str:
    """What *statement* does in a session whose lock waits end at 200 ms:
    ``passed``, or ``waited`` when the wait ended (SQLSTATE 55P03)."""
    with engine.connect() as conn:
        transaction = conn.begin()
        conn.execute(text("SET LOCAL lock_timeout = '200ms'"))
        try:
            conn.execute(text(statement))
            outcome = "passed"
        except OperationalError as exc:
            assert getattr(exc.orig, "pgcode", None) == "55P03", exc
            outcome = "waited"
        transaction.rollback()
    return outcome


@pytest.mark.regression
def test_while_the_upgrade_holds_its_locks_reads_pass_writes_wait_and_nothing_is_scanned(
    test_db, scratch_schema, tmp_path
):
    """A flag read and a read of ``users`` pass while the run holds its
    locks; a write to either table waits until it commits. The revision
    scans neither table: their scan counts are unchanged by the run, and a
    read made afterwards moves them (the control)."""
    tree = lock_capture.pausing_tree(CORE, tmp_path)
    _starting(test_db, CORE, scratch_schema, tmp_path, FROM_0_49_0, tree=tree)
    before = _settled_scans(test_db, scratch_schema, {})
    s = scratch_schema
    with lock_capture.held_before_commit(tree, s, "upgrade", REVISION) as held:
        lock_capture.assert_locks(lock_capture.capture(test_db, held, s), DECLARED)
        outcomes = {
            "read flags": _blocked(
                test_db, f'SELECT key FROM "{s}".feature_flags LIMIT 1'
            ),
            "read users": _blocked(test_db, f'SELECT email FROM "{s}".users LIMIT 1'),
            "write flags": _blocked(
                test_db, f'UPDATE "{s}".feature_flags SET name = name WHERE false'
            ),
            "write users": _blocked(
                test_db, f'UPDATE "{s}".users SET email = email WHERE false'
            ),
        }
    assert held.process.returncode == 0, held.output()[-3000:]
    print(f"while held: {outcomes}")
    assert outcomes == {
        "read flags": "passed",
        "read users": "passed",
        "write flags": "waited",
        "write users": "waited",
    }
    # The reads above scanned each table once; nothing else did.
    after_run = _settled_scans(
        test_db, s, {table: n + 1 for table, n in before.items()}
    )
    print(f"scans before {before}, after the run and one read each {after_run}")
    assert after_run == {table: n + 1 for table, n in before.items()}
    with test_db.connect() as conn:
        conn.execute(text(_reading(s, "users")))
        conn.rollback()
    control = _settled_scans(test_db, s, {"users": before["users"] + 2})
    assert control["users"] == before["users"] + 2


@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_the_downgrade_holds_both_tables_and_both_tables_they_reference(
    profile, test_db, scratch_schema, tmp_path
):
    """ACCESS EXCLUSIVE until it commits: a flag read and a read of ``users``
    wait for it."""
    s = scratch_schema
    found, outcomes = _held(
        test_db,
        profile,
        s,
        tmp_path,
        "downgrade",
        PREVIOUS_CORE_HEAD,
        probes={
            "read flags": f'SELECT key FROM "{s}".feature_flags LIMIT 1',
            "read users": f'SELECT email FROM "{s}".users LIMIT 1',
        },
    )
    lock_capture.assert_locks(found, DOWNGRADE_LOCKS)
    assert outcomes == {"read flags": "waited", "read users": "waited"}
    assert _rows(test_db, scratch_schema) == PREVIOUS_ROWS[profile]


# ---------------------------------------------------------------------------
# 7. The waits
# ---------------------------------------------------------------------------
def _load_refusals(schema: str):
    """This revision's module, its schema pointed at *schema*."""
    import importlib.util

    versions = Path(__file__).resolve().parents[3] / "app" / "db" / "migrations"
    (path,) = (versions / "versions").glob(f"{REVISION}_*.py")
    spec = importlib.util.spec_from_file_location(
        f"_rev_{REVISION}_{uuid.uuid4().hex[:6]}", path
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module._SCHEMA = schema
    return module


def _waiting_on(schema: str, table: str, mode: str):
    def wanted(request: tuple) -> bool:
        return request[1:] == (mode, f"{schema}.{table}")

    return wanted


def _measured_wait(test_db, process, application: str, wanted) -> float:
    """From the first poll that sees the run wait for the lock *wanted* picks
    out to the first that sees it waiting no more, in seconds: printed for the
    record, never asserted."""
    _until_waiting_for(test_db, process, application, wanted)
    started = time.monotonic()
    while any(wanted(r) for r in _waiting_for(test_db, application)):
        time.sleep(0.005)
    return time.monotonic() - started


#: The holder per existing table: a request writing that table, its
#: transaction still open.
WRITING = {
    "users": 'UPDATE "{schema}".users SET email = email WHERE id = :id',
    "feature_flags": 'UPDATE "{schema}".feature_flags SET name = name WHERE id = :id',
}


@pytest.mark.regression
@pytest.mark.parametrize("table", ["users", "feature_flags"])
def test_a_session_writing_a_referenced_table_ends_the_upgrade_with_that_refusal(
    table, test_db, scratch_schema, tmp_path
):
    """Creating a table that references ``users`` or ``feature_flags`` waits
    for every session writing it. The bound ends the wait (55P03) with that
    block's refusal, and nothing is applied, the policies table included when
    it is the second block that waits; once the session is gone, the same
    command runs through. Without the ``SET`` only the leg's own
    ``statement_timeout`` ends it (57014), and this fails."""
    tree = _starting(test_db, CORE, scratch_schema, tmp_path, FROM_0_49_0)
    row = (
        _insert_user(test_db, scratch_schema)
        if table == "users"
        else _insert_flag(test_db, scratch_schema, "written")
    )
    expected = _load_refusals(scratch_schema)._lock_refusal(table)
    statement = WRITING[table].format(schema=scratch_schema)
    with _holding(test_db, statement, params={"id": row}):
        with _in_the_background(tree, scratch_schema, "upgrade", REVISION) as (
            process,
            name,
        ):
            waited = _measured_wait(
                test_db,
                process,
                name,
                _waiting_on(scratch_schema, table, "ShareRowExclusiveLock"),
            )
            stderr = process.communicate(timeout=PROCESS_SECONDS)[1]
    print(f"[{table}] the upgrade waited {waited:.3f} s for {table}, bound 0.5 s")
    print(f"[{table}] upgrade stderr tail:\n{stderr[-1500:]}")
    assert process.returncode != 0
    assert _refusal(stderr) == expected
    assert "statement timeout" not in stderr
    assert _rows(test_db, scratch_schema) == PREVIOUS_ROWS[CORE]
    assert not set(TABLES) & _tables(test_db, scratch_schema)
    again = _leg(tree, scratch_schema, "upgrade", REVISION)
    assert again.returncode == 0, again.stderr[-3000:]
    assert _rows(test_db, scratch_schema) == REVISION_ROWS[CORE]
    assert set(TABLES) <= _tables(test_db, scratch_schema)


@pytest.mark.regression
def test_a_session_reading_the_flags_ends_the_downgrade_with_its_refusal(
    test_db, scratch_schema, tmp_path
):
    """Dropping the requests table takes ACCESS EXCLUSIVE on ``feature_flags``,
    so it waits behind a request reading the flags. The bound ends the wait
    with the downgrade's refusal and nothing is changed, the stored policy and
    request included; once the session is gone, the same command runs
    through."""
    tree = _at_this_revision(test_db, CORE, scratch_schema, tmp_path)
    flag = _insert_flag(test_db, scratch_schema, "read")
    _insert_policy(test_db, scratch_schema, "production")
    _insert_request(test_db, scratch_schema, flag)
    before = {table: _stored(test_db, scratch_schema, table) for table in TABLES}
    expected = _load_refusals(scratch_schema)._downgrade_lock_refusal("feature_flags")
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
    assert {
        table: _stored(test_db, scratch_schema, table) for table in TABLES
    } == before
    again = _leg(tree, scratch_schema, "downgrade", PREVIOUS_CORE_HEAD)
    assert again.returncode == 0, again.stderr[-3000:]
    assert _rows(test_db, scratch_schema) == PREVIOUS_ROWS[CORE]


# ---------------------------------------------------------------------------
# 8. The downgrade
# ---------------------------------------------------------------------------
def _audit_rows(engine, schema: str) -> list[str]:
    return _stored(engine, schema, "audit_logs")


def _everything_else(engine, schema: str) -> dict:
    """Every other table's columns, constraints and indexes, schema-neutral."""
    return {
        table: (
            _columns(engine, schema, table),
            _constraints(engine, schema, table),
            _indexes(engine, schema, table),
        )
        for table in sorted(_tables(engine, schema) - set(TABLES))
    }


@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_the_downgrade_drops_both_tables_and_nothing_else(
    profile, test_db, scratch_schema, tmp_path
):
    """With production protected and a request pending it does not refuse:
    every environment becomes unprotected and pending approval requests are
    lost; their audit entries stay. An upgrade afterwards starts with no
    environment that requires approval."""
    tree = _at_this_revision(test_db, profile, scratch_schema, tmp_path)
    admin = _insert_user(test_db, scratch_schema)
    flag = _insert_flag(test_db, scratch_schema, "pending")
    _insert_policy(test_db, scratch_schema, "production", updated_by=admin)
    request = _insert_request(test_db, scratch_schema, flag, requested_by=admin)
    with test_db.begin() as conn:
        conn.execute(
            text(
                f'INSERT INTO "{scratch_schema}".audit_logs (id, user_id, '
                "user_email, action_type, entity_type, entity_id, entity_name, "
                "created_at, updated_at) VALUES (gen_random_uuid(), :user, "
                "'approvals@approvals.test', 'update', 'feature_flag', :flag, "
                "'pending', now(), now())"
            ),
            {"user": admin, "flag": flag},
        )
    others = _everything_else(test_db, scratch_schema)
    audit = _audit_rows(test_db, scratch_schema)
    flags = _stored(test_db, scratch_schema, "feature_flags")
    _report(profile, "before the downgrade", test_db, scratch_schema)
    down = tree_profiles.alembic(tree, scratch_schema, "downgrade", PREVIOUS_CORE_HEAD)
    assert down.returncode == 0, down.stderr[-3000:]
    _report(profile, "after the downgrade", test_db, scratch_schema)
    assert f"Running downgrade {REVISION} -> {PREVIOUS_CORE_HEAD}" in down.stderr
    assert _rows(test_db, scratch_schema) == PREVIOUS_ROWS[profile]
    assert not set(TABLES) & _tables(test_db, scratch_schema)
    assert _everything_else(test_db, scratch_schema) == others
    assert _audit_rows(test_db, scratch_schema) == audit
    assert _stored(test_db, scratch_schema, "feature_flags") == flags
    assert request not in json.dumps(audit)

    again = tree_profiles.alembic(tree, scratch_schema, "upgrade", REVISION)
    assert again.returncode == 0, again.stderr[-3000:]
    assert {table: _count(test_db, scratch_schema, table) for table in TABLES} == {
        POLICIES: 0,
        REQUESTS: 0,
    }


# ---------------------------------------------------------------------------
# 9. Offline mode
# ---------------------------------------------------------------------------
@pytest.mark.regression
def test_offline_mode_is_refused_in_both_directions_and_emits_nothing(
    test_db, scratch_schema, tmp_path
):
    tree = _at_this_revision(test_db, CORE, scratch_schema, tmp_path)
    expected = _load_refusals(scratch_schema)._OFFLINE_REFUSAL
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
    assert set(TABLES) <= _tables(test_db, scratch_schema)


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
