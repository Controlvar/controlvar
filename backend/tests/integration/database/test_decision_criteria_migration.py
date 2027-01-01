"""``t2598_decision_criteria``: each experiment's decision criteria and recorded decision, through the transitions (#2598).

The revision adds ``experiments.decision_criteria`` and
``experiments.decision_record`` (``jsonb``, nullable, no default), each only
when absent, and nothing else. A schema built by ``create_all`` already has
both, so the tests that start from before it take a bootstrapped schema with
every column of ``experiments`` that 0.52.0 did not have DROPPED (the two, and
any other a bootstrap of this tree made: ``COLUMNS_AT_THE_START``) and
``alembic_version`` at 0.53.0's start heads (read
from the lock map's 0.53.0 entry: this revision's parent and, in a full tree,
the modules head), in each profile, and run the documented commands. Then:

1. ``alembic upgrade heads``: the ``alembic_version`` rows are this release's
   (printed, with the two columns), both columns are NULL on every experiment,
   nothing else of ``experiments`` changes, and autogenerate is empty;
2. an upgraded database and a bootstrapped one have the same ``experiments``,
   compared by name: its columns, constraints and indexes;
3. the previous release's code (this tree without the revision and the two
   columns, ``decision_criteria_tree.py``) creates, reads, lists, changes,
   clones and starts experiments, assigns users and reads results on this
   schema; what it creates stores NULL in both, and what is stored stays
   through its changes;
4. the previous release's ``bootstrap`` and ``alembic upgrade heads`` refuse a
   database this revision migrated, name this revision, and tell nobody to
   remove a row of ``alembic_version``; nothing is recorded or changed;
5. the statements each direction runs, captured online: the upgrade's two
   ALTERs straight between the bound and the reset, the downgrade's two; and
   what the run's own backend holds before its commit (``pg_locks``): exactly
   ``experiments`` in ACCESS EXCLUSIVE, and alembic's bookkeeping;
6. the waits, each leg naming its revision, never ``heads``: a session reading
   ``experiments`` ends the upgrade at its bound with the refusal, applying
   nothing, and the next run goes through; a deadlock ends it with the same
   refusal; a session reading ``experiments`` ends the downgrade with its
   refusal, changing nothing; while the upgrade waits for ``experiments``, a
   new read of it waits with it and is answered once the run ends; one
   downgrade run to ``t2217_alert_hooks`` takes ``experiments`` first and
   keeps it while ``t2213_metric_library``'s downgrade waits for ``metrics``;
7. the downgrade drops both columns, every value stored in them, and nothing
   else; after it the previous release's bootstrap and ``upgrade heads`` run,
   and an upgrade afterwards adds both columns empty;
8. offline (``--sql``), both directions refuse and emit no DDL;
9. this release, still running against the downgraded schema, in each
   profile, answers 500 to what loads every column of an experiment (the
   experiment routes, recording a decision among them, both results routes,
   a user's assignments, an error report that names an experiment and, in a
   full-profile image, split URL assignment), and assigning users (one, a batch, a new user placed through
   a mutual exclusion group), event tracking (one event, a batch), flag
   evaluation and the ruleset are still answered, whether the run undoes this
   revision alone or ``t2213_metric_library`` too;
10. ``alembic heads`` names exactly the tree's core head (since #2599,
    ``t2599_metric_kinds``) and the modules head.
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

from backend.tests.integration.database import lock_capture, tree_profiles
from backend.tests.integration.database.decision_criteria_tree import (
    without_the_decision_columns,
)
from backend.tests.integration.database.lock_capture import until_the_pid_waits
from backend.tests.integration.database.metric_kinds_tree import (
    without_the_metric_kinds,
)
from backend.tests.integration.database.test_flag_environments_migration import (
    _captured,
    _columns,
    _constraints,
    _deadlocks,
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
from backend.tests.integration.database.test_flag_split_migration import (
    PROCESS_SECONDS,
    _answers,
    _counted_a_deadlock,
    _evaluate,
    _in_the_background,
    _insert_flag,
    _leg,
    _reading,
    _refusal,
    _table_lock,
)
from backend.tests.integration.database.tree_profiles import CORE, FULL
from backend.tests.unit.db.test_upgrade_lock_budget import release

pytestmark = [pytest.mark.integration]

REVISION = "t2598_decision_criteria"
#: The core revision this one extends: one constant, so a re-point changes
#: this line.
PARENT = "t2213_metric_library"
#: The revision below the parent: a downgrade to it runs this revision's
#: downgrade first, then the parent's.
BELOW_THE_PARENT = "t2217_alert_hooks"
#: The core head of this tree.
CORE_HEAD = "t2599_metric_kinds"
MODULES_HEAD = tree_profiles.MODULES_HEAD
#: 0.53.0's entry in the lock map: its start heads, 0.52.0's, and the
#: revisions one run of it applies.
RELEASE = release("0.53.0")
#: The revision after this one in 0.53.0's run (#2599): ``upgrade heads`` runs
#: it next, and what it adds is dropped at the start with this revision's.
LATER = "t2599_metric_kinds"
#: What ``t2599_metric_kinds`` adds to ``metrics`` and to ``library_metrics``
#: (its checks go with the columns); its column on ``experiments`` is not one
#: of 0.52.0's, so the start drops it with this revision's.
LATER_METRIC_COLUMNS = ("kind", "definition", "delay_hours", "lookback_hours")
LATER_EXPERIMENT_COLUMN = "activation_event_name"
#: The modules revision 0.53.0's run applies first in a full tree (#1605): it
#: widens ``ck_warehouse_connections_type``, which the start narrows back.
DATABRICKS_REVISION = "modules_0008_databricks"
#: The modules row of 0.53.0's start, from the lock map: what a full database
#: at 0.52.0's heads records, and still records after an upgrade to this
#: revision alone.
(START_MODULES_ROW,) = [h for h in RELEASE.start_heads if h.startswith("modules_")]

PARENT_ROWS = {CORE: {PARENT}, FULL: {PARENT, MODULES_HEAD}}
BELOW_THE_PARENT_ROWS = {
    CORE: {BELOW_THE_PARENT},
    FULL: {BELOW_THE_PARENT, MODULES_HEAD},
}
ROWS = {CORE: {CORE_HEAD}, FULL: {CORE_HEAD, MODULES_HEAD}}
#: Where every downgrade leg starts: this revision's own rows, whatever later
#: revision the tree's head is.
REVISION_ROWS = {CORE: {REVISION}, FULL: {REVISION, MODULES_HEAD}}
#: 0.53.0's start upgraded to this revision and no further: its modules row
#: is the start's, as ``upgrade t2598_decision_criteria`` applies no modules
#: revision.
UPGRADED_TO_REVISION_ROWS = {CORE: {REVISION}, FULL: {REVISION, START_MODULES_ROW}}

TABLE = "experiments"
CRITERIA = "decision_criteria"
RECORD = "decision_record"
COLUMNS = (CRITERIA, RECORD)
#: Each column after either path: (``format_type``, NOT NULL, default).
EXPECTED_COLUMN = ("jsonb", False, None)
#: What the revision locks among the tables that exist before it runs.
DECLARED = {TABLE: {"AccessExclusiveLock"}}
#: The parent's downgrade's first wait, on ``metrics``.
METRICS = "metrics"

#: The full-profile case needs a ``modules/`` directory; the core one builds
#: its own sealed tree and runs in either checkout.
BOTH_PROFILES = [CORE, pytest.param(FULL, marks=pytest.mark.modules)]

UPGRADED = "upgraded"
BOOTSTRAPPED = "bootstrapped"


@pytest.fixture
def scratch_schema(test_db):
    yield from _scratch(test_db, "decision")


@pytest.fixture
def reference_schema(test_db):
    yield from _scratch(test_db, "decisionref")


# ---------------------------------------------------------------------------
# Reading the catalog and the rows
# ---------------------------------------------------------------------------
def _decision_columns(engine, schema: str) -> dict:
    """Each of the two columns present: name -> (``format_type``, NOT NULL,
    default)."""
    return {
        row[0]: row[1:] for row in _columns(engine, schema, TABLE) if row[0] in COLUMNS
    }


def _definition(engine, schema: str) -> tuple:
    """``experiments``' columns by name, constraints and indexes, schema-neutral."""
    return (
        {row[0]: row[1:] for row in _columns(engine, schema, TABLE)},
        _constraints(engine, schema, TABLE),
        _indexes(engine, schema, TABLE),
    )


def _decisions(engine, schema: str) -> dict:
    """Each experiment's key -> (its criteria, its record), as stored."""
    with engine.connect() as conn:
        rows = conn.execute(
            text(f'SELECT key, {CRITERIA}, {RECORD} FROM "{schema}".{TABLE}')
        ).all()
    return {key: (criteria, record) for key, criteria, record in rows}


def _stored(engine, schema: str) -> list[str]:
    """Every row of ``experiments``, every column but the two and the
    activation event that ``t2599_metric_kinds`` adds after them in the same
    run (its own test holds that column), as JSON text."""
    with engine.connect() as conn:
        return sorted(
            json.dumps(row, sort_keys=True)
            for row in conn.execute(
                text(
                    f"SELECT to_jsonb(e) - '{CRITERIA}' - '{RECORD}' "
                    f"- '{LATER_EXPERIMENT_COLUMN}' "
                    f'FROM "{schema}".{TABLE} e'
                )
            ).scalars()
        )


def _report(profile, label, engine, schema) -> None:
    print(f"[{profile}] {label}: alembic_version={sorted(_rows(engine, schema))}")
    print(f"[{profile}] {label}: {TABLE} {_decision_columns(engine, schema)}")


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


def _start_rows(profile: str) -> set:
    """0.53.0's start heads this profile has."""
    if profile == CORE:
        return {h for h in RELEASE.start_heads if not h.startswith("modules_")}
    return set(RELEASE.start_heads)


#: ``experiments``' columns as 0.52.0 left them, written out. The start drops
#: every other column a bootstrap of this tree made, these two and any other,
#: so a model column that no revision adds is missing after the upgrade:
#: autogenerate then proposes it, and the upgraded table differs from a
#: bootstrapped one.
COLUMNS_AT_THE_START = frozenset(
    {
        "balance_seed",
        "balance_within",
        "bayesian_config",
        "bayesian_decision",
        "bayesian_enabled",
        "confidence_level",
        "correction_method",
        "coverage_percentage",
        "created_at",
        "description",
        "end_date",
        "experiment_metadata",
        "experiment_type",
        "hypothesis",
        "id",
        "key",
        "metrics",
        "mutual_exclusion_group_id",
        "name",
        "optimization_type",
        "owner_id",
        "resume_at",
        "sequential_testing_config",
        "sequential_testing_enabled",
        "sequential_testing_method",
        "split_url_config",
        "start_date",
        "status",
        "tags",
        "targeting_rules",
        "updated_at",
        "variance_reduction_config",
        "visual_config",
        "workspace_id",
    }
)


def _to_the_start(engine, profile, schema) -> None:
    """Turn a bootstrapped *schema* into what 0.52.0 left: ``experiments``
    with 0.52.0's columns and no other, 0.53.0's start heads."""
    assert set(RELEASE.declared) == {REVISION, LATER, DATABRICKS_REVISION}, (
        f"0.53.0's run now applies {sorted(RELEASE.declared)}: drop what each of "
        "them adds, here, before the start is stamped"
    )
    if profile == FULL:
        # ``modules_0008_databricks``' widened type list, which the same run
        # applies first: back to 0.52.0's.
        tree_profiles.warehouse_types_at_0_52_0(engine, schema)
    assert PARENT in RELEASE.start_heads
    assert len(COLUMNS_AT_THE_START) == 34
    assert not set(COLUMNS) & COLUMNS_AT_THE_START
    assert LATER_EXPERIMENT_COLUMN not in COLUMNS_AT_THE_START
    present = {row[0] for row in _columns(engine, schema, TABLE)}
    with engine.begin() as conn:
        for column in sorted(present - COLUMNS_AT_THE_START):
            conn.execute(
                text(f'ALTER TABLE "{schema}".{TABLE} DROP COLUMN IF EXISTS {column}')
            )
        # ``t2599_metric_kinds``' columns on the two metric tables, which the
        # same run adds after this revision; their checks go with them.
        for table in ("metrics", "library_metrics"):
            for column in LATER_METRIC_COLUMNS:
                conn.execute(
                    text(
                        f'ALTER TABLE "{schema}".{table} DROP COLUMN IF EXISTS {column}'
                    )
                )
    _stamp(engine, schema, _start_rows(profile))
    assert {row[0] for row in _columns(engine, schema, TABLE)} == COLUMNS_AT_THE_START
    assert _decision_columns(engine, schema) == {}


def _at_the_start(test_db, profile, schema, tmp_path, tree=None):
    """A schema at 0.53.0's start, and the tree to upgrade it with."""
    tree = _bootstrapped(profile, schema, tmp_path, tree)
    _to_the_start(test_db, profile, schema)
    return tree


def _at_this_revision(test_db, profile, schema, tmp_path):
    """A schema whose ``alembic_version`` is this revision's, named: a
    downgrade from here runs this revision's downgrade first."""
    tree = _bootstrapped(profile, schema, tmp_path)
    _stamp(test_db, schema, REVISION_ROWS[profile])
    assert _decision_columns(test_db, schema) == dict.fromkeys(COLUMNS, EXPECTED_COLUMN)
    return tree


def _upgrade(tree, schema: str):
    return tree_profiles.alembic(tree, schema, "upgrade", "heads")


def _at_head(test_db, profile, built_by, schema, tmp_path):
    if built_by == UPGRADED:
        tree = _at_the_start(test_db, profile, schema, tmp_path)
        upgrade = _upgrade(tree, schema)
        assert upgrade.returncode == 0, upgrade.stderr[-3000:]
        return tree
    return _bootstrapped(profile, schema, tmp_path)


def _insert_experiment(engine, schema: str, status="DRAFT", **decisions) -> str:
    """An experiment written with SQL, each decision column only where one is
    given (*decisions*: column -> a JSON-able value), so it can be written
    before the columns exist too. Returns its key."""
    suffix = uuid.uuid4().hex[:8]
    with engine.begin() as conn:
        owner = conn.execute(
            text(
                f'INSERT INTO "{schema}".users (id, username, email, hashed_password, '
                "is_active, is_superuser, role, created_at, updated_at) VALUES "
                "(gen_random_uuid(), :u, :e, 'x', true, false, 'ADMIN', now(), now()) "
                "RETURNING id"
            ),
            {"u": f"decision_{suffix}", "e": f"decision_{suffix}@decision.test"},
        ).scalar()
        columns = {
            "id": str(uuid.uuid4()),
            "name": f"Decision {suffix}",
            "key": f"decision-{suffix}",
            "status": status,
            "experiment_type": "A_B",
            "optimization_type": "fixed",
            "sequential_testing_enabled": False,
            "bayesian_enabled": False,
            "owner_id": owner,
        }
        names = [*columns, "created_at", "updated_at"]
        values = [*(f":{c}" for c in columns), "now()", "now()"]
        for column, value in decisions.items():
            assert column in COLUMNS, column
            names.append(column)
            values.append(f"CAST(:{column} AS jsonb)")
            columns[column] = json.dumps(value)
        conn.execute(
            text(
                f'INSERT INTO "{schema}".{TABLE} ({", ".join(names)}) '
                f"VALUES ({', '.join(values)})"
            ),
            columns,
        )
    return columns["key"]


#: What a later change stores, written here with SQL: the shapes the plan
#: gives, never read by this release.
STORED_CRITERIA = {
    "target_effect": {"kind": "relative", "value": 0.05},
    "min_runtime_days": 7,
}
STORED_RECORD = {"choice": "keep_control", "note": "stored with SQL"}


# ---------------------------------------------------------------------------
# 1-2. The upgrade and the definitions
# ---------------------------------------------------------------------------
@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_an_earlier_database_gains_both_columns_and_no_data(
    profile, test_db, scratch_schema, tmp_path
):
    """Existing experiments are unchanged: both columns are NULL on each, every
    other column of every row is what it was, and autogenerate finds nothing to
    add. This revision runs, and then ``t2599_metric_kinds``, the rest of
    0.53.0's run."""
    tree = _at_the_start(test_db, profile, scratch_schema, tmp_path)
    keys = [
        _insert_experiment(test_db, scratch_schema, status=status)
        for status in ("DRAFT", "ACTIVE", "PAUSED", "COMPLETED", "ARCHIVED")
    ]
    before = _stored(test_db, scratch_schema)
    _report(profile, "0.53.0's start, before", test_db, scratch_schema)

    upgrade = _upgrade(tree, scratch_schema)
    assert upgrade.returncode == 0, upgrade.stderr[-3000:]
    _report(profile, "after upgrade heads", test_db, scratch_schema)
    expected = [(PARENT, REVISION), (REVISION, LATER)]
    if profile == FULL:
        # alembic applies the modules branch's revision of the run first.
        expected = [(START_MODULES_ROW, DATABRICKS_REVISION), *expected]
    assert re.findall(r"Running upgrade (\S+) -> (\S+),", upgrade.stderr) == expected
    assert _rows(test_db, scratch_schema) == ROWS[profile]
    assert _decision_columns(test_db, scratch_schema) == dict.fromkeys(
        COLUMNS, EXPECTED_COLUMN
    )
    assert _decisions(test_db, scratch_schema) == dict.fromkeys(keys, (None, None))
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
    """Compared by name: an upgraded table has the two columns last, a
    bootstrapped one before ``workspace_id``, ``id``, ``created_at`` and
    ``updated_at``. Neither has a check or an index on them."""
    tree = _at_the_start(test_db, profile, scratch_schema, tmp_path)
    upgrade = _upgrade(tree, scratch_schema)
    assert upgrade.returncode == 0, upgrade.stderr[-3000:]
    _bootstrapped(profile, reference_schema, tmp_path / "reference")
    upgraded = _definition(test_db, scratch_schema)
    bootstrapped = _definition(test_db, reference_schema)
    assert upgraded == bootstrapped
    for column in COLUMNS:
        assert upgraded[0][column] == EXPECTED_COLUMN
        assert not [c for c in upgraded[1] if column in c[2]], column
        assert not [i for i in upgraded[2] if column in i], column


# ---------------------------------------------------------------------------
# 3-4. The previous release on this schema
# ---------------------------------------------------------------------------
def _previous_release(profile: str, tmp_path) -> Path:
    """Release N-1, 0.52.0: a copy of this tree without the revision and the
    two columns, and without ``t2599_metric_kinds`` and its columns, which
    0.53.0 adds after them."""
    destination = tmp_path / "release-n-minus-1"
    if profile == FULL:
        tree = tree_profiles.full_tree(destination)
    else:
        tree = tree_profiles.core_tree(destination)
    without_the_metric_kinds(tree)
    without_the_decision_columns(tree)
    return tree


def _upgraded_to_this_revision(test_db, profile, schema, tmp_path):
    """A schema that 0.53.0's start upgraded to this revision and no further:
    ``alembic_version`` names this revision, as the previous release is to
    find it."""
    tree = _at_the_start(test_db, profile, schema, tmp_path)
    upgrade = tree_profiles.alembic(tree, schema, "upgrade", REVISION)
    assert upgrade.returncode == 0, upgrade.stderr[-3000:]
    assert _rows(test_db, schema) == UPGRADED_TO_REVISION_ROWS[profile]
    return tree


def _experiment_body(suffix: str) -> dict:
    return {
        "name": f"Decision {suffix}",
        "key": f"decision-{suffix}",
        "hypothesis": "the previous release ignores the decision columns",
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


def _set_decisions(engine, schema: str, key: str) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                f'UPDATE "{schema}".{TABLE} SET {CRITERIA} = CAST(:c AS jsonb), '
                f"{RECORD} = CAST(:r AS jsonb) WHERE key = :k"
            ),
            {
                "c": json.dumps(STORED_CRITERIA),
                "r": json.dumps(STORED_RECORD),
                "k": key,
            },
        )


@pytest.mark.regression
@pytest.mark.parametrize("built_by", [UPGRADED, BOOTSTRAPPED])
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_the_previous_release_writes_and_reads_experiments_on_this_schema(
    profile, built_by, test_db, scratch_schema, tmp_path
):
    """It names neither column in any statement: an experiment it creates, and
    a clone it makes, store NULL in both; values stored with SQL stay through
    its change and its start; and it reads, lists, assigns and computes
    results as before. No answer carries either column."""
    _at_head(test_db, profile, built_by, scratch_schema, tmp_path)
    release_n_minus_1 = _previous_release(profile, tmp_path)
    user = _user(test_db, scratch_schema)
    headers = {"Authorization": f"Bearer {_token(user)}"}
    _, api_key = _insert_key(test_db, scratch_schema, user.id, "production")
    created = {}
    for name in ("plain", "judged"):
        body = _experiment_body(f"{name}-{uuid.uuid4().hex[:6]}")
        ((status, made, _),) = _answers(
            release_n_minus_1,
            scratch_schema,
            tmp_path,
            [["POST", "/api/v1/experiments/", headers, body]],
        )
        assert status in (200, 201), made
        created[name] = (made["id"], body["key"])
    judged_id, judged_key = created["judged"]
    _set_decisions(test_db, scratch_schema, judged_key)
    judged = f"/api/v1/experiments/{judged_id}"
    asked = [
        ["PUT", judged, headers, {"description": "changed by the previous release"}],
        ["POST", f"{judged}/clone", headers, None],
        ["POST", f"{judged}/start", headers, None],
        ["GET", judged, headers, None],
        ["GET", "/api/v1/experiments/", headers, None],
        ["GET", f"/api/v1/results/{judged_id}?use_cache=false", headers, None],
    ]
    asked += [
        [
            "POST",
            "/api/v1/tracking/assign",
            {"X-API-Key": api_key},
            {"experiment_key": judged_key, "user_id": f"n1-{n}"},
        ]
        for n in range(3)
    ]
    answered = _answers(release_n_minus_1, scratch_schema, tmp_path, asked)
    statuses = [answer[0] for answer in answered]
    print(f"[{profile}/{built_by}] the previous release answered {statuses}")
    assert statuses[0] == 200 and statuses[1] in (200, 201), answered[:2]
    assert statuses[2:] == [200] * (len(asked) - 2), answered
    clone_key = answered[1][1]["key"]
    for answer in answered:
        assert "decision_" not in json.dumps(answer[1]), answer
    assert _decisions(test_db, scratch_schema) == {
        created["plain"][1]: (None, None),
        judged_key: (STORED_CRITERIA, STORED_RECORD),
        clone_key: (None, None),
    }


#: Any advice to remove rows from the version table, however it is phrased.
_REMOVE_ROWS_ADVICE = re.compile(r"\b(delete|remove|truncate)\b", re.IGNORECASE)


@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_the_previous_release_refuses_to_migrate_this_database_and_names_the_revision(
    profile, test_db, scratch_schema, tmp_path
):
    """An older image meeting this release's database (``may_run_alembic``):
    its bootstrap and its raw ``alembic upgrade heads`` each exit non-zero,
    name this revision as one it has no file for, say to leave
    ``alembic_version`` as it is, and advise removing no row. Nothing is
    recorded or changed. The database is at this revision, so that it is this
    revision the refusal names (``test_metric_kinds_migration.py`` holds the
    same for the next one)."""
    _upgraded_to_this_revision(test_db, profile, scratch_schema, tmp_path)
    key = _insert_experiment(test_db, scratch_schema)
    _set_decisions(test_db, scratch_schema, key)
    release_n_minus_1 = _previous_release(profile, tmp_path)
    before = (
        _rows(test_db, scratch_schema),
        _definition(test_db, scratch_schema),
        _decisions(test_db, scratch_schema),
    )
    for name, result in (
        (
            "bootstrap",
            tree_profiles.bootstrap_schema(release_n_minus_1, scratch_schema),
        ),
        (
            "upgrade heads",
            tree_profiles.alembic(
                release_n_minus_1, scratch_schema, "upgrade", "heads"
            ),
        ),
    ):
        print(f"[{profile}] the previous release's {name}: exit {result.returncode}")
        assert result.returncode != 0, result.stdout[-2000:]
        refusal = result.stderr[result.stderr.rindex("RuntimeError") :]
        print(f"[{profile}] {refusal[:600]}")
        assert "migrated by a newer Controlvar release" in refusal, refusal
        assert f"({REVISION})" in refusal, refusal
        assert "Leave alembic_version as it is" in refusal, refusal
        advice = _REMOVE_ROWS_ADVICE.search(refusal)
        assert advice is None, f"removal advice {advice.group(0)!r}: {refusal}"
    assert (
        _rows(test_db, scratch_schema),
        _definition(test_db, scratch_schema),
        _decisions(test_db, scratch_schema),
    ) == before


# ---------------------------------------------------------------------------
# 5. The statements each direction runs, and what the run holds
# ---------------------------------------------------------------------------
SET = "SET LOCAL lock_timeout = '500ms'"
RESET = "SET LOCAL lock_timeout TO DEFAULT"


def _added(schema: str) -> list[str]:
    return [
        SET,
        f"ALTER TABLE {schema}.{TABLE} ADD COLUMN {CRITERIA} JSONB",
        f"ALTER TABLE {schema}.{TABLE} ADD COLUMN {RECORD} JSONB",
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
    tree = _at_the_start(test_db, profile, scratch_schema, tmp_path)
    captured = _captured(tree, scratch_schema, tmp_path, "upgrade", REVISION)
    for statement in captured:
        print(f"[{profile}] captured: {statement[:200]}")
    assert _rows(test_db, scratch_schema) == UPGRADED_TO_REVISION_ROWS[profile]
    assert _set_aside(captured) == _added(scratch_schema)
    first = captured.index(_added(scratch_schema)[1])
    assert captured[first - 1 : first + 3] == _added(scratch_schema)


@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_the_downgrade_runs_exactly_its_statements(
    profile, test_db, scratch_schema, tmp_path
):
    tree = _at_this_revision(test_db, profile, scratch_schema, tmp_path)
    captured = _captured(tree, scratch_schema, tmp_path, "downgrade", PARENT)
    for statement in captured:
        print(f"[{profile}] captured: {statement[:200]}")
    assert _rows(test_db, scratch_schema) == PARENT_ROWS[profile]
    assert _set_aside(captured) == [
        SET,
        f"ALTER TABLE {scratch_schema}.{TABLE} DROP COLUMN {RECORD}",
        f"ALTER TABLE {scratch_schema}.{TABLE} DROP COLUMN {CRITERIA}",
        RESET,
    ]


@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_the_upgrade_holds_exactly_experiments_before_its_commit(
    profile, test_db, scratch_schema, tmp_path
):
    """``pg_locks`` for the run's own backend, read while it is held before
    its commit: ``experiments`` in ACCESS EXCLUSIVE (both columns under the
    one lock) and alembic's two modes on ``alembic_version``, nothing else."""
    tree = _at_the_start(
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
    assert _rows(test_db, scratch_schema) == UPGRADED_TO_REVISION_ROWS[profile]


# ---------------------------------------------------------------------------
# 6. The waits
# ---------------------------------------------------------------------------
def _nothing_applied(test_db, schema: str) -> None:
    """The schema is what 0.52.0 left: no revision of the run stayed."""
    assert _rows(test_db, schema) == _start_rows(CORE)
    assert _decision_columns(test_db, schema) == {}


@pytest.mark.regression
def test_a_session_reading_experiments_ends_the_upgrade_with_the_refusal(
    test_db, scratch_schema, tmp_path
):
    """The first ``ALTER TABLE`` waits for every session that has read
    ``experiments`` and not ended its transaction, an assignment among them.
    The bound ends the wait (SQLSTATE 55P03) with the refusal, and nothing is
    applied; once the session is gone, the same command runs through. Without
    the ``SET`` only the leg's own ``statement_timeout`` ends it (57014), and
    this fails."""
    tree = _at_the_start(test_db, CORE, scratch_schema, tmp_path)
    expected = _load_revision(scratch_schema)._lock_refusal()
    started = time.monotonic()
    with _holding(test_db, _reading(scratch_schema, TABLE)):
        upgrade = _leg(tree, scratch_schema, "upgrade", REVISION)
    print(f"refused after {time.monotonic() - started:.3f} s (the whole leg)")
    print(f"upgrade stderr tail:\n{upgrade.stderr[-1500:]}")
    assert upgrade.returncode != 0
    assert _refusal(upgrade.stderr) == expected
    assert "500ms" in expected and f"{scratch_schema}.{TABLE}" in expected
    assert "statement timeout" not in upgrade.stderr
    _nothing_applied(test_db, scratch_schema)
    again = _leg(tree, scratch_schema, "upgrade", REVISION)
    assert again.returncode == 0, again.stderr[-3000:]
    assert _rows(test_db, scratch_schema) == REVISION_ROWS[CORE]
    assert _decision_columns(test_db, scratch_schema) == dict.fromkeys(
        COLUMNS, EXPECTED_COLUMN
    )


#: The migration session's own deadlock check, in the leg that meets one: below
#: the 500 ms bound, so the deadlock is found before the bound ends the wait,
#: and long enough for the other session to be waiting by then.
DEADLOCK_OPTIONS = "-c statement_timeout=10s -c deadlock_timeout=300ms"


@pytest.mark.regression
def test_a_deadlock_ends_the_upgrade_with_the_refusal_and_applies_nothing(
    test_db, scratch_schema, tmp_path
):
    """The run has read ``alembic_version`` and waits for ``experiments``. A
    session that read the experiments and then wants ``alembic_version`` to
    itself waits for the run, and the run for it: PostgreSQL ends the run with
    40P01, and it refuses with the same text as a lock timeout, applying
    nothing; the session's lock is then granted. A lock timeout gives the same
    text, so this counts the deadlocks."""
    tree = _at_the_start(test_db, CORE, scratch_schema, tmp_path)
    expected = _load_revision(scratch_schema)._lock_refusal()
    before = _deadlocks(test_db)
    outcome: dict = {}
    with test_db.connect() as session:
        transaction = session.begin()
        session.execute(text("SET LOCAL statement_timeout = '60s'"))
        session.execute(text("SET LOCAL deadlock_timeout = '30s'"))
        pid = session.execute(text("SELECT pg_backend_pid()")).scalar()
        session.execute(text(_reading(scratch_schema, TABLE)))

        def take_the_version_table() -> None:
            try:
                session.execute(
                    text(
                        f'LOCK TABLE "{scratch_schema}".alembic_version '
                        "IN ACCESS EXCLUSIVE MODE"
                    )
                )
                outcome["locked"] = True
            except Exception as exc:  # reported by the assertion below
                outcome["error"] = exc

        with _in_the_background(
            tree, scratch_schema, "upgrade", REVISION, options=DEADLOCK_OPTIONS
        ) as (process, name):
            _until_waiting_for(
                test_db, process, name, _table_lock(scratch_schema, TABLE)
            )
            locking = threading.Thread(target=take_the_version_table)
            locking.start()
            waited_for = until_the_pid_waits(test_db, pid)
            stderr = process.communicate(timeout=PROCESS_SECONDS)[1]
            locking.join(timeout=PROCESS_SECONDS)
        transaction.rollback()
    assert waited_for == f"{scratch_schema}.alembic_version", waited_for
    print(f"upgrade stderr tail:\n{stderr[-1500:]}")
    assert process.returncode != 0
    assert expected in stderr, stderr[-3000:]
    assert "statement timeout" not in stderr
    assert outcome == {"locked": True}, outcome
    _counted_a_deadlock(test_db, before)
    _nothing_applied(test_db, scratch_schema)


@pytest.mark.regression
def test_a_session_reading_experiments_ends_the_downgrade_with_its_refusal(
    test_db, scratch_schema, tmp_path
):
    """The first ``DROP COLUMN`` waits behind an assignment's read of
    ``experiments``. The bound ends the wait with the downgrade's refusal, and
    nothing is changed, the stored values included. Once the session is gone,
    the same command runs through."""
    tree = _at_this_revision(test_db, CORE, scratch_schema, tmp_path)
    key = _insert_experiment(test_db, scratch_schema, decision_criteria=STORED_CRITERIA)
    before = (_definition(test_db, scratch_schema), _decisions(test_db, scratch_schema))
    expected = _load_revision(scratch_schema)._downgrade_lock_refusal()
    with _holding(test_db, _reading(scratch_schema, TABLE)):
        down = _leg(tree, scratch_schema, "downgrade", PARENT)
    print(f"downgrade stderr tail:\n{down.stderr[-1500:]}")
    assert down.returncode != 0
    assert _refusal(down.stderr) == expected
    assert "Refusing to upgrade" not in down.stderr
    assert "statement timeout" not in down.stderr
    assert _rows(test_db, scratch_schema) == REVISION_ROWS[CORE]
    assert (
        _definition(test_db, scratch_schema),
        _decisions(test_db, scratch_schema),
    ) == before
    assert _decisions(test_db, scratch_schema)[key] == (STORED_CRITERIA, None)
    again = _leg(tree, scratch_schema, "downgrade", PARENT)
    assert again.returncode == 0, again.stderr[-3000:]
    assert _rows(test_db, scratch_schema) == PARENT_ROWS[CORE]
    assert _decision_columns(test_db, scratch_schema) == {}


@pytest.mark.regression
def test_a_new_read_of_experiments_waits_with_the_run_and_is_answered_once_it_ends(
    test_db, scratch_schema, tmp_path
):
    """While the upgrade waits for ``experiments`` (here held for longer than
    the bound), a new read of it, which every assignment makes first, queues
    behind the upgrade's request; the bound ends the run and the read is
    answered. So the most this revision adds to such a read's wait is its
    bound. The wait is printed, not asserted."""
    tree = _at_the_start(test_db, CORE, scratch_schema, tmp_path)
    outcome: dict = {}
    with _holding(test_db, _reading(scratch_schema, TABLE)):
        with test_db.connect() as reader:
            transaction = reader.begin()
            reader.execute(text("SET LOCAL statement_timeout = '60s'"))
            pid = reader.execute(text("SELECT pg_backend_pid()")).scalar()

            def read_an_experiment() -> None:
                started = time.monotonic()
                try:
                    reader.execute(text(_reading(scratch_schema, TABLE)))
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
    print(f"the new read of experiments waited {outcome.get('waited', 0):.3f} s")
    assert waited_for == f"{scratch_schema}.{TABLE}", waited_for
    assert process.returncode != 0
    assert _refusal(stderr) == _load_revision(scratch_schema)._lock_refusal()
    assert outcome["read"] is True, outcome
    _nothing_applied(test_db, scratch_schema)


@pytest.mark.regression
def test_a_read_of_experiments_waits_through_a_later_wait_of_one_downgrade_run(
    test_db, scratch_schema, tmp_path
):
    """One run from this revision to ``t2217_alert_hooks`` takes
    ``experiments`` first, for this revision, and keeps it while
    ``t2213_metric_library``'s downgrade waits for ``metrics`` (here behind a
    session that read the metrics). By order, never by time: ``pg_locks`` shows
    the run waiting for ``metrics`` and, at the same moment, a new read of
    ``experiments`` queued for that table and not answered, with
    ``alembic_version`` still this revision's; once the session lets go the
    run commits, and the read's answer has neither column, so it was given
    after the commit. A downgrade that did not take ``experiments`` would leave
    the read with nothing to wait for, and this fails."""
    tree = _at_this_revision(test_db, CORE, scratch_schema, tmp_path)
    s = scratch_schema
    _insert_experiment(test_db, s, decision_criteria=STORED_CRITERIA)
    later = _table_lock(s, METRICS)
    outcome: dict = {}
    seen: dict = {}
    holder = test_db.connect()
    transaction = holder.begin()
    holder.execute(text(_reading(s, METRICS)))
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

            with _in_the_background(tree, s, "downgrade", BELOW_THE_PARENT) as (
                process,
                name,
            ):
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
    print(f"while the run waited for metrics: {seen}")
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
    assert not set(COLUMNS) & set(outcome["columns"])
    assert _rows(test_db, s) == BELOW_THE_PARENT_ROWS[CORE]
    assert "library_metrics" not in _tables(test_db, s)


# ---------------------------------------------------------------------------
# 7. The downgrade
# ---------------------------------------------------------------------------
@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_the_downgrade_drops_both_columns_and_every_value_and_nothing_else(
    profile, test_db, scratch_schema, tmp_path
):
    """It does not refuse while values are stored: they go with the columns,
    and every other column, constraint and index of ``experiments``, and every
    row, is what it was. The previous release's bootstrap and ``upgrade
    heads`` then run with nothing to apply. An upgrade afterwards adds both
    columns back empty: the values are lost."""
    tree = _at_this_revision(test_db, profile, scratch_schema, tmp_path)
    keys = [
        _insert_experiment(
            test_db,
            scratch_schema,
            decision_criteria=STORED_CRITERIA,
            decision_record=STORED_RECORD,
        ),
        _insert_experiment(test_db, scratch_schema, decision_criteria=STORED_CRITERIA),
        _insert_experiment(test_db, scratch_schema),
    ]
    columns, constraints, indexes = _definition(test_db, scratch_schema)
    rows = _stored(test_db, scratch_schema)
    tables = _tables(test_db, scratch_schema)
    _report(profile, "before the downgrade", test_db, scratch_schema)
    down = tree_profiles.alembic(tree, scratch_schema, "downgrade", PARENT)
    assert down.returncode == 0, down.stderr[-3000:]
    _report(profile, "after the downgrade", test_db, scratch_schema)
    assert re.findall(r"Running downgrade (\S+) -> (\S+),", down.stderr) == [
        (REVISION, PARENT)
    ]
    assert _rows(test_db, scratch_schema) == PARENT_ROWS[profile]
    assert _tables(test_db, scratch_schema) == tables
    assert _definition(test_db, scratch_schema) == (
        {name: column for name, column in columns.items() if name not in COLUMNS},
        constraints,
        indexes,
    )
    assert _stored(test_db, scratch_schema) == rows

    release_n_minus_1 = _previous_release(profile, tmp_path)
    for name, result in (
        (
            "bootstrap",
            tree_profiles.bootstrap_schema(release_n_minus_1, scratch_schema),
        ),
        (
            "upgrade heads",
            tree_profiles.alembic(
                release_n_minus_1, scratch_schema, "upgrade", "heads"
            ),
        ),
    ):
        print(f"[{profile}] the previous release's {name}: exit {result.returncode}")
        assert result.returncode == 0, result.stderr[-3000:]
        assert "Running upgrade" not in result.stderr, result.stderr[-3000:]
    assert _rows(test_db, scratch_schema) == PARENT_ROWS[profile]

    again = _upgrade(tree, scratch_schema)
    assert again.returncode == 0, again.stderr[-3000:]
    _report(profile, "after upgrade heads again", test_db, scratch_schema)
    assert _rows(test_db, scratch_schema) == ROWS[profile]
    assert _decisions(test_db, scratch_schema) == dict.fromkeys(keys, (None, None))
    assert _stored(test_db, scratch_schema) == rows


# ---------------------------------------------------------------------------
# 8. Offline mode
# ---------------------------------------------------------------------------
@pytest.mark.regression
def test_offline_mode_is_refused_in_both_directions_and_emits_nothing(
    test_db, scratch_schema, tmp_path
):
    tree = _at_this_revision(test_db, CORE, scratch_schema, tmp_path)
    expected = _load_revision(scratch_schema)._OFFLINE_REFUSAL
    for argv in (
        ("downgrade", f"{REVISION}:{PARENT}", "--sql"),
        ("upgrade", f"{PARENT}:{REVISION}", "--sql"),
    ):
        done = tree_profiles.alembic(tree, scratch_schema, *argv)
        assert done.returncode != 0, argv
        assert expected in done.stderr, done.stderr[-3000:]
        assert "ALTER TABLE" not in done.stdout, done.stdout[-3000:]
    assert _rows(test_db, scratch_schema) == REVISION_ROWS[CORE]
    assert _decision_columns(test_db, scratch_schema) == dict.fromkeys(
        COLUMNS, EXPECTED_COLUMN
    )


# ---------------------------------------------------------------------------
# 9. This release on the downgraded schema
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


#: The split URL experiment's control page, and its other variant's.
SPLIT_HOST = "decision.example.com"
SPLIT_PATH = "/original"


def _started_split_url_experiment(tree, schema: str, tmp_path, headers: dict) -> str:
    """A full-profile image's split URL experiment, created and started
    through the API. Returns its key."""
    body = _experiment_body(f"split-{uuid.uuid4().hex[:8]}")
    body["experiment_type"] = "split_url"
    body["split_url_config"] = {
        "variants": [
            {
                "name": "control",
                "url": f"https://{SPLIT_HOST}{SPLIT_PATH}",
                "traffic_allocation": 50,
            },
            {
                "name": "treatment",
                "url": f"https://{SPLIT_HOST}/changed",
                "traffic_allocation": 50,
            },
        ]
    }
    ((status, created, _),) = _answers(
        tree, schema, tmp_path, [["POST", "/api/v1/experiments/", headers, body]]
    )
    assert status in (200, 201), created
    ((status, started, _),) = _answers(
        tree,
        schema,
        tmp_path,
        [["POST", f"/api/v1/experiments/{created['id']}/start", headers, None]],
    )
    assert status == 200, started
    return body["key"]


#: What this release answers ``500`` to on the downgraded schema, in either
#: profile: what loads every column of an experiment, the dropped columns
#: among them. The rollback sections name these as failing, and no other
#: route: they tell the operator to plan for every request that reads an
#: experiment to fail.
FAILING = [
    "the experiments",
    "one experiment",
    "its results",
    "its results through the experiment",
    "create an experiment",
    "change it",
    "pause it",
    "clone it",
    # #2598: recording a decision loads the full row, and writes a dropped
    # column.
    "record a decision",
    # ``AssignmentService.get_user_assignments`` loads each experiment's full
    # row for its name.
    "a user's assignments",
    # ``client_errors._resolve_targets`` loads the full row for its id.
    "an error report that names an experiment",
]
#: And, in a full-profile image, split URL assignment: the module's route
#: loads the full row, with its variants, before it assigns.
FAILING_IN_FULL = ["split URL assignment"]
#: What each request answered before the downgrade, where that is not 200.
BEFORE_THE_DOWNGRADE = {"an error report that names an experiment": 201}
#: And what it still answers: assignment and event tracking leave both columns
#: out of every experiment row they load (``WITHOUT_DECISION_COLUMNS``), the
#: rows a new user's place in a mutual exclusion group is chosen from
#: included; flag evaluation and the ruleset load none. The rollback sections
#: name these as still answered, and no other.
ANSWERED = [
    "assign",
    "track",
    "track a batch",
    "assign a new user in its group",
    "assign a batch",
    "evaluate",
    "ruleset",
]


def _in_a_group(engine, schema: str, experiment_id: str) -> None:
    """Put the experiment alone in an active mutual exclusion group that takes
    every user, so a new user's assignment reads the group's experiments
    (``MutualExclusionService``) before it places the user in this one."""
    group_id = str(uuid.uuid4())
    with engine.begin() as conn:
        conn.execute(
            text(
                f'INSERT INTO "{schema}".mutual_exclusion_groups (id, name, '
                "traffic_allocation, status, created_at, updated_at) VALUES "
                "(:id, :name, 1.0, 'ACTIVE', now(), now())"
            ),
            {"id": group_id, "name": f"decision-group-{group_id[:8]}"},
        )
        conn.execute(
            text(
                f'UPDATE "{schema}".{TABLE} SET mutual_exclusion_group_id = '
                ":group_id WHERE id = :id"
            ),
            {"group_id": group_id, "id": experiment_id},
        )


@pytest.mark.regression
@pytest.mark.parametrize("target", [PARENT, BELOW_THE_PARENT])
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_the_experiment_routes_answer_500_and_the_sdk_routes_are_answered_on_the_downgraded_schema(
    profile, target, test_db, scratch_schema, tmp_path
):
    """Why the database-first rollback's paragraphs name what fails, and what
    does not: until every task of this release is replaced, every statement
    that loads every column of an experiment selects the columns the downgrade
    dropped: the experiment routes, both results routes, a user's assignments,
    an error report that names an experiment and, in a full-profile image,
    split URL assignment. Each answered before the downgrade. Assigning users
    and event tracking load the experiment without them, on every path asked
    here: one user (a sticky answer after the downgrade), a new user placed
    through the experiment's mutual exclusion group, a batch of new users, one
    event and a batch of events. Flag evaluation and the ruleset load none.
    All of those are answered. The same holds for a run to
    ``t2217_alert_hooks``, which also undoes ``t2213_metric_library``: the
    sentence its sections carry for a release that carries this revision."""
    tree = _at_this_revision(test_db, profile, scratch_schema, tmp_path)
    user = _user(test_db, scratch_schema)
    signed_in = {"Authorization": f"Bearer {_token(user)}"}
    _, key = _insert_key(test_db, scratch_schema, user.id, "production", "sdk:ruleset")
    sdk = {"X-API-Key": key}
    _insert_flag(test_db, scratch_schema, "decision-flag")
    running = _started_experiment(tree, scratch_schema, tmp_path, signed_in)
    _in_a_group(test_db, scratch_schema, running["id"])
    experiment = f"/api/v1/experiments/{running['id']}"
    event = {
        "experiment_key": running["key"],
        "user_id": "u1",
        "event_type": running["event"],
    }
    failing = [*FAILING, *(FAILING_IN_FULL if profile == FULL else [])]
    requests = {
        "the experiments": ["GET", "/api/v1/experiments/", signed_in, None],
        "one experiment": ["GET", experiment, signed_in, None],
        "its results": [
            "GET",
            f"/api/v1/results/{running['id']}?use_cache=false",
            signed_in,
            None,
        ],
        # The cache is not reached here (no Redis): this pins the row read
        # before it, not a cached answer.
        "its results through the experiment": [
            "GET",
            f"{experiment}/results",
            signed_in,
            None,
        ],
        # #2598: the record it writes before the downgrade is dropped with
        # the column, and is read by nothing else asked here.
        "record a decision": [
            "POST",
            f"{experiment}/decision",
            signed_in,
            {"choice": "keep_control"},
        ],
        "assign": [
            "POST",
            "/api/v1/tracking/assign",
            sdk,
            {"experiment_key": running["key"], "user_id": "u1"},
        ],
        # After ``assign``: u1 then holds an assignment, whose experiment it
        # reads.
        "a user's assignments": ["GET", "/api/v1/tracking/assignments/u1", sdk, None],
        "an error report that names an experiment": [
            "POST",
            "/api/v1/tracking/errors",
            sdk,
            {
                "experiment_key": running["key"],
                "user_id": "u1",
                "error_type": "crash",
                "message": "reported while the decision columns are rolled back",
            },
        ],
        "track": ["POST", "/api/v1/tracking/track", sdk, event],
        "track a batch": ["POST", "/api/v1/tracking/batch", sdk, {"events": [event]}],
        "evaluate": _evaluate("decision-flag", "u1", key),
        "ruleset": ["GET", "/api/v1/sdk/ruleset", sdk, None],
    }
    if profile == FULL:
        split_key = _started_split_url_experiment(
            tree, scratch_schema, tmp_path, signed_in
        )
        requests["split URL assignment"] = [
            "POST",
            "/api/v1/tracking/split-url/assign",
            sdk,
            {
                "experiment_key": split_key,
                "user_id": "u1",
                "host": SPLIT_HOST,
                "path": SPLIT_PATH,
            },
        ]
    # Asked after the downgrade only: each would change what the others ask.
    once = {
        "assign a new user in its group": [
            "POST",
            "/api/v1/tracking/assign",
            sdk,
            {"experiment_key": running["key"], "user_id": "u2"},
        ],
        "assign a batch": [
            "POST",
            "/api/v1/tracking/assign/batch",
            sdk,
            {"experiment_key": running["key"], "users": [{"user_id": "u3"}]},
        ],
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
    assert {name: a[0] for name, a in before.items()} == {
        **dict.fromkeys(requests, 200),
        **BEFORE_THE_DOWNGRADE,
    }, before
    # Each failing read had an experiment to read before the downgrade.
    listed = {a["experiment_id"] for a in before["a user's assignments"][1]}
    assert running["id"] in listed, before["a user's assignments"]
    reported = before["an error report that names an experiment"][1]
    assert reported["experiment_id"] == running["id"], reported
    if profile == FULL:
        routed = before["split URL assignment"][1]
        assert (routed["assigned"], routed["reason"]) == (True, "assigned"), routed
    down = tree_profiles.alembic(tree, scratch_schema, "downgrade", target)
    assert down.returncode == 0, down.stderr[-3000:]
    undone = re.findall(r"Running downgrade (\S+) -> (\S+),", down.stderr)
    assert undone[0] == (REVISION, PARENT), undone
    assert _decision_columns(test_db, scratch_schema) == {}
    after = answers({**requests, **once})
    measured = {name: answer[0] for name, answer in after.items()}
    print(f"[{profile}] on the schema downgraded to {target} ({undone}): {measured}")
    assert sorted(measured) == sorted([*failing, *ANSWERED])
    assert measured == {
        **dict.fromkeys(failing, 500),
        **dict.fromkeys(ANSWERED, 200),
    }
    # A batch lists an event it could not store and still answers 200.
    for asked in (before, after):
        batch = asked["track a batch"][1]
        assert (batch["success_count"], batch["failure_count"]) == (1, 0), batch
    # Each new user is placed: the group's experiments were read for them.
    placed = after["assign a new user in its group"][1]
    assert (placed["assigned"], placed["reason"]) == (True, "assigned"), placed
    (placed,) = after["assign a batch"][1]["assignments"]
    assert (placed["assigned"], placed["reason"]) == (True, "assigned"), placed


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
    assert RELEASE.declared[REVISION] == 0.5
