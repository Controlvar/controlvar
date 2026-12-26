"""``t2599_metric_kinds``: each metric's kind, definition, delay and lookback, and an experiment's activation event, through the transitions (#2599).

The revision adds ``kind``, ``definition``, ``delay_hours`` and
``lookback_hours`` to ``metrics`` and to ``library_metrics``, with three checks
on each of the two (a delay and a lookback from 1 to 8760 hours, never a
lookback with a conversion window), and ``activation_event_name`` to
``experiments``, each only when absent, and nothing else. A schema built by
``create_all`` already has all of it, so the tests that start from before it
take a bootstrapped schema with what was not there DROPPED and
``alembic_version`` stamped there, in each profile, and run the documented
commands. Two starts: 0.53.0's (0.52.0's heads, read from the lock map, where
one ``upgrade heads`` runs ``t2598_decision_criteria`` and then this revision)
and this revision's parent's. Then:

1. ``alembic upgrade heads``: the ``alembic_version`` rows, the new columns and
   the checks after it (printed); every new column NULL on every row, nothing
   else of the three tables changed, and autogenerate empty;
2. an upgraded database and a bootstrapped one have the same schema, compared
   table by table and by name: columns, constraints and indexes;
3. the checks, through SQL inserts on both tables: a delay or a lookback of 0
   or 8761 hours, or a lookback with a conversion window, is refused by its
   named check, and 1 and 8760 are taken;
4. the previous release (this tree without this revision and its columns, and
   without ``t2598_decision_criteria`` too: 0.52.0) creates, reads, lists,
   changes, clones and starts experiments, assigns users, reads results and
   the metric library on this schema; what it creates stores NULL in every new
   column, what is stored stays through its changes, and no answer carries one;
5. an older image's ``bootstrap`` and ``alembic upgrade heads`` (this tree
   without this revision, and 0.52.0) refuse a database at these heads, name
   this revision, and tell nobody to remove a row of ``alembic_version``;
6. the statements each direction runs, captured online: one ALTER for each
   table, ``experiments`` first, each straight between its bound and the
   reset, after ``t2598_decision_criteria``'s block in 0.53.0's run; and what
   the run's own backend holds before its commit (``pg_locks``): exactly
   ``experiments``, ``metrics`` and ``library_metrics`` in ACCESS EXCLUSIVE,
   from 0.53.0's start (the connection already holding ``experiments``) and
   from the parent;
7. the waits, each leg naming its revision or ``heads``, never timing: a
   session holding ``metrics`` ends 0.53.0's whole run with this revision's
   refusal, ``t2598_decision_criteria`` rolled back with it and, in a full
   tree, the modules row unchanged; a session holding each table ends the
   upgrade at that table's bound; a deadlock ends it with the same refusal; a
   session holding ``metrics`` ends the downgrade with its refusal; and a read
   of ``experiments`` waits through this revision's wait for ``metrics``,
   inside ``t2598_decision_criteria``'s hold, and is answered once the run
   commits;
8. the downgrade drops every new column and check, every value stored in them,
   and nothing else; after it the release before runs, and an upgrade
   afterwards adds every column empty;
9. offline (``--sql``), both directions refuse and emit no DDL;
10. this release, still running against the downgraded schema, in each
    profile, answers 500 to exactly what ``t2598_decision_criteria``'s test
    measures failing, and the metric library, and answers exactly what it
    measures answered: assignment and event tracking leave the activation
    event out of every experiment row they load;
11. ``alembic heads`` names exactly this revision and the modules head.
"""

from __future__ import annotations

import importlib.util
import json
import re
import threading
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from backend.tests.integration.database import (
    lock_capture,
    tree_profiles,
)
from backend.tests.integration.database import (
    test_decision_criteria_migration as decision,
)
from backend.tests.integration.database.decision_criteria_tree import (
    without_the_decision_columns,
)
from backend.tests.integration.database.lock_capture import until_the_pid_waits
from backend.tests.integration.database.metric_kinds_tree import (
    without_the_metric_kinds,
)
from backend.tests.integration.database.test_decision_criteria_migration import (
    COLUMNS_AT_THE_START,
    SPLIT_HOST,
    SPLIT_PATH,
    _experiment_body,
    _in_a_group,
    _started_experiment,
    _started_split_url_experiment,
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

REVISION = "t2599_metric_kinds"
#: The core revision this one extends: one constant, so a re-point changes
#: this line.
PARENT = "t2598_decision_criteria"
#: The revision below the parent: a downgrade to it runs this revision's
#: downgrade first, then the parent's.
BELOW_THE_PARENT = "t2213_metric_library"
#: The core head of this tree.
CORE_HEAD = "t2599_metric_kinds"
MODULES_HEAD = tree_profiles.MODULES_HEAD
#: 0.53.0's entry in the lock map: its start heads, 0.52.0's, and the
#: revisions one run of it applies.
RELEASE = release("0.53.0")
#: The modules revision 0.53.0's run applies first in a full tree (#1605): it
#: widens ``ck_warehouse_connections_type``, which 0.53.0's start narrows
#: back.
DATABRICKS_REVISION = "modules_0008_databricks"
#: The modules row of 0.53.0's start, from the lock map.
(START_MODULES_ROW,) = [h for h in RELEASE.start_heads if h.startswith("modules_")]

ROWS = {CORE: {CORE_HEAD}, FULL: {CORE_HEAD, MODULES_HEAD}}
#: Where every downgrade leg starts: this revision's own rows.
REVISION_ROWS = {CORE: {REVISION}, FULL: {REVISION, MODULES_HEAD}}
PARENT_ROWS = {CORE: {PARENT}, FULL: {PARENT, MODULES_HEAD}}
BELOW_THE_PARENT_ROWS = {
    CORE: {BELOW_THE_PARENT},
    FULL: {BELOW_THE_PARENT, MODULES_HEAD},
}

EXPERIMENTS = "experiments"
METRICS = "metrics"
LIBRARY_METRICS = "library_metrics"
TABLES = (EXPERIMENTS, METRICS, LIBRARY_METRICS)
ACTIVATION = "activation_event_name"
METRIC_COLUMNS = ("kind", "definition", "delay_hours", "lookback_hours")
#: Each table's new columns after either path: name -> (``format_type``, NOT
#: NULL, default).
EXPECTED_COLUMNS = {
    EXPERIMENTS: {ACTIVATION: ("character varying(100)", False, None)},
    **{
        table: {
            "kind": ("character varying(20)", False, None),
            "definition": ("jsonb", False, None),
            "delay_hours": ("integer", False, None),
            "lookback_hours": ("integer", False, None),
        }
        for table in (METRICS, LIBRARY_METRICS)
    },
}
#: The three window rules, as ``pg_get_constraintdef`` prints them: a check
#: added NOT VALID would print that too, and differ.
DELAY = (
    "CHECK (((delay_hours IS NULL) OR ((delay_hours >= 1) AND (delay_hours <= 8760))))"
)
LOOKBACK = (
    "CHECK (((lookback_hours IS NULL) OR ((lookback_hours >= 1) AND "
    "(lookback_hours <= 8760))))"
)
WITHOUT_WINDOW = (
    "CHECK (((lookback_hours IS NULL) OR (conversion_window_hours IS NULL)))"
)
EXPECTED_CHECKS = {
    METRICS: {
        "check_metric_delay": DELAY,
        "check_metric_lookback": LOOKBACK,
        "check_metric_lookback_without_conversion_window": WITHOUT_WINDOW,
    },
    LIBRARY_METRICS: {
        "check_library_metric_delay": DELAY,
        "check_library_metric_lookback": LOOKBACK,
        "check_library_metric_lookback_without_conversion_window": WITHOUT_WINDOW,
    },
}
#: ``t2598_decision_criteria``'s columns, which 0.53.0's start does not have.
DECISION_COLUMNS = ("decision_criteria", "decision_record")
#: What the revision locks among the tables that exist before it runs.
DECLARED = {table: {"AccessExclusiveLock"} for table in TABLES}
#: The table the modules revision of 0.53.0's run holds, in a full tree.
WAREHOUSE_CONNECTIONS = "warehouse_connections"

#: The full-profile case needs a ``modules/`` directory; the core one builds
#: its own sealed tree and runs in either checkout.
BOTH_PROFILES = [CORE, pytest.param(FULL, marks=pytest.mark.modules)]

UPGRADED = "upgraded"
BOOTSTRAPPED = "bootstrapped"
#: The two starts: 0.53.0's, where ``upgrade heads`` also runs the parent,
#: and the parent's (an install of the code before this revision).
FROM_0_52_0 = "from-0.52.0"
FROM_THE_PARENT = "from-the-parent"
STARTS = [FROM_0_52_0, FROM_THE_PARENT]


@pytest.fixture
def scratch_schema(test_db):
    yield from _scratch(test_db, "metrickinds")


@pytest.fixture
def reference_schema(test_db):
    # No longer than the scratch schema's name: BaseModel's index names carry
    # the schema, and SQLAlchemy shortens one past PostgreSQL's 63 characters
    # with a hash of the whole (``feature_flag_safety_configs``' with a
    # 23-character schema), which would differ for that reason alone.
    yield from _scratch(test_db, "mkindsref")


# ---------------------------------------------------------------------------
# Reading the catalog and the rows
# ---------------------------------------------------------------------------
def _new_columns(engine, schema: str) -> dict:
    """Each table -> its new columns present: name -> (``format_type``, NOT
    NULL, default)."""
    return {
        table: {
            row[0]: row[1:]
            for row in _columns(engine, schema, table)
            if row[0] in EXPECTED_COLUMNS[table]
        }
        for table in TABLES
    }


def _new_checks(engine, schema: str) -> dict:
    """Each metric table -> its new checks present: name -> definition."""
    return {
        table: {
            name: definition
            for name, _, definition in _constraints(engine, schema, table)
            if name in EXPECTED_CHECKS[table]
        }
        for table in (METRICS, LIBRARY_METRICS)
    }


NONE_PRESENT = {table: {} for table in TABLES}
NO_CHECKS = {METRICS: {}, LIBRARY_METRICS: {}}


def _definition(engine, schema: str, table: str) -> tuple:
    """*table*'s columns by name, constraints and indexes, schema-neutral."""
    return (
        {row[0]: row[1:] for row in _columns(engine, schema, table)},
        _constraints(engine, schema, table),
        _indexes(engine, schema, table),
    )


def _schema_definition(engine, schema: str) -> dict:
    """Every table of *schema*, as :func:`_definition` reads it, with the
    schema's name taken out of constraint names too (a module names one
    ``<schema>_uq_workspace_member``)."""
    found = {}
    for table in _tables(engine, schema):
        columns, constraints, indexes = _definition(engine, schema, table)
        found[table] = (
            columns,
            {(name.replace(schema, "<schema>"), *rest) for name, *rest in constraints},
            indexes,
        )
    return found


def _without_new(definition: tuple, table: str) -> tuple:
    """*definition* (of *table*) with the new columns and checks taken out."""
    columns, constraints, indexes = definition
    return (
        {n: c for n, c in columns.items() if n not in EXPECTED_COLUMNS[table]},
        {c for c in constraints if c[0] not in EXPECTED_CHECKS.get(table, {})},
        indexes,
    )


def _stored(engine, schema: str) -> dict:
    """Every row of the three tables, as JSON text, without the new columns
    and the decision columns (which 0.53.0's start does not have)."""
    found = {}
    with engine.connect() as conn:
        for table in TABLES:
            dropped = [
                *EXPECTED_COLUMNS[table],
                *(DECISION_COLUMNS * (table == EXPERIMENTS)),
            ]
            minus = "".join(f" - '{column}'" for column in dropped)
            found[table] = sorted(
                json.dumps(row, sort_keys=True, default=str)
                for row in conn.execute(
                    text(f'SELECT to_jsonb(t){minus} FROM "{schema}".{table} t')
                ).scalars()
            )
    return found


def _values(engine, schema: str) -> dict:
    """Each table -> its rows' ids -> the new columns' values, as stored."""
    found = {}
    with engine.connect() as conn:
        for table in TABLES:
            columns = ", ".join(EXPECTED_COLUMNS[table])
            found[table] = {
                str(row[0]): tuple(row[1:])
                for row in conn.execute(
                    text(f'SELECT id, {columns} FROM "{schema}".{table}')
                ).all()
            }
    return found


def _all_null(values: dict) -> bool:
    return all(
        value is None
        for rows in values.values()
        for row in rows.values()
        for value in row
    )


def _report(profile, label, engine, schema) -> None:
    print(f"[{profile}] {label}: alembic_version={sorted(_rows(engine, schema))}")
    print(f"[{profile}] {label}: columns {_new_columns(engine, schema)}")
    print(f"[{profile}] {label}: checks {_new_checks(engine, schema)}")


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


#: Each table's columns as the parent left them, written out. The start drops
#: every other column a bootstrap of this tree made, this revision's and any
#: other, so a model column that no revision adds is missing after the
#: upgrade: autogenerate then proposes it, and the upgraded schema differs
#: from a bootstrapped one. 0.53.0's start has ``experiments`` as 0.52.0 left
#: it (``COLUMNS_AT_THE_START``), without the parent's two columns.
COLUMNS_AT_THE_PARENT = {
    EXPERIMENTS: COLUMNS_AT_THE_START | frozenset(DECISION_COLUMNS),
    METRICS: frozenset(
        {
            "aggregation_method",
            "conversion_window_hours",
            "created_at",
            "description",
            "event_name",
            "event_value_path",
            "expected_effect",
            "experiment_id",
            "id",
            "is_primary",
            "library_metric_id",
            "lower_is_better",
            "metric_type",
            "minimum_sample_size",
            "name",
            "updated_at",
        }
    ),
    LIBRARY_METRICS: frozenset(
        {
            "archived_at",
            "conversion_window_hours",
            "created_at",
            "description",
            "event_name",
            "id",
            "lower_is_better",
            "metric_type",
            "name",
            "updated_at",
        }
    ),
}


def _keep_only(engine, schema: str, table: str, columns: frozenset) -> None:
    """Drop every column of *table* but *columns*; checks go with them."""
    present = {row[0] for row in _columns(engine, schema, table)}
    with engine.begin() as conn:
        for column in sorted(present - columns):
            conn.execute(
                text(f'ALTER TABLE "{schema}".{table} DROP COLUMN IF EXISTS {column}')
            )
    left = {row[0] for row in _columns(engine, schema, table)}
    assert left == columns, (table, sorted(left ^ columns))


def _to_the_start(engine, profile, schema, start) -> None:
    """Turn a bootstrapped *schema* into what *start* left."""
    if start == FROM_0_52_0:
        assert set(RELEASE.declared) == {PARENT, REVISION, DATABRICKS_REVISION}, (
            f"0.53.0's run now applies {sorted(RELEASE.declared)}: drop what each "
            "of them adds, here, before the start is stamped"
        )
        if profile == FULL:
            # ``modules_0008_databricks``' widened type list, which the same
            # run applies first: back to 0.52.0's.
            tree_profiles.warehouse_types_at_0_52_0(engine, schema)
    assert not set(EXPECTED_COLUMNS[EXPERIMENTS]) & COLUMNS_AT_THE_PARENT[EXPERIMENTS]
    for table in TABLES:
        columns = COLUMNS_AT_THE_PARENT[table]
        if start == FROM_0_52_0 and table == EXPERIMENTS:
            columns = COLUMNS_AT_THE_START
        _keep_only(engine, schema, table, columns)
    assert _new_columns(engine, schema) == NONE_PRESENT
    assert _new_checks(engine, schema) == NO_CHECKS
    if start == FROM_0_52_0:
        _stamp(engine, schema, _start_rows(profile))
    else:
        _stamp(engine, schema, PARENT_ROWS[profile])


def _at(test_db, profile, schema, tmp_path, start, tree=None):
    """A schema at *start*, and the tree to upgrade it with."""
    tree = _bootstrapped(profile, schema, tmp_path, tree)
    _to_the_start(test_db, profile, schema, start)
    return tree


def _at_this_revision(test_db, profile, schema, tmp_path):
    """A schema whose ``alembic_version`` is this revision's, named."""
    tree = _bootstrapped(profile, schema, tmp_path)
    _stamp(test_db, schema, REVISION_ROWS[profile])
    assert _new_columns(test_db, schema) == EXPECTED_COLUMNS
    return tree


def _upgrade(tree, schema: str):
    return tree_profiles.alembic(tree, schema, "upgrade", "heads")


def _at_head(test_db, profile, built_by, schema, tmp_path):
    if built_by == UPGRADED:
        tree = _at(test_db, profile, schema, tmp_path, FROM_0_52_0)
        upgrade = _upgrade(tree, schema)
        assert upgrade.returncode == 0, upgrade.stderr[-3000:]
        return tree
    return _bootstrapped(profile, schema, tmp_path)


def _owner(conn, schema: str) -> str:
    suffix = uuid.uuid4().hex[:8]
    return conn.execute(
        text(
            f'INSERT INTO "{schema}".users (id, username, email, hashed_password, '
            "is_active, is_superuser, role, created_at, updated_at) VALUES "
            "(gen_random_uuid(), :u, :e, 'x', true, false, 'ADMIN', now(), now()) "
            "RETURNING id"
        ),
        {"u": f"kinds_{suffix}", "e": f"kinds_{suffix}@kinds.test"},
    ).scalar()


def _insert_experiment(engine, schema: str, status="DRAFT", window=None) -> str:
    """An experiment and one metric, written with SQL naming none of the new
    columns, so it can be written before they exist. Returns its id."""
    experiment_id = str(uuid.uuid4())
    suffix = experiment_id[:8]
    with engine.begin() as conn:
        owner = _owner(conn, schema)
        conn.execute(
            text(
                f'INSERT INTO "{schema}".{EXPERIMENTS} (id, name, key, status, '
                "experiment_type, optimization_type, sequential_testing_enabled, "
                "bayesian_enabled, owner_id, created_at, updated_at) VALUES "
                "(:id, :name, :key, :status, 'A_B', 'fixed', false, false, :owner, "
                "now(), now())"
            ),
            {
                "id": experiment_id,
                "name": f"Kinds {suffix}",
                "key": f"kinds-{suffix}",
                "status": status,
                "owner": owner,
            },
        )
        conn.execute(
            text(
                f'INSERT INTO "{schema}".{METRICS} (id, experiment_id, name, '
                "event_name, metric_type, conversion_window_hours, created_at, "
                "updated_at) VALUES (gen_random_uuid(), :id, 'Purchase', :event, "
                "'CONVERSION', :window, now(), now())"
            ),
            {"id": experiment_id, "event": f"purchase_{suffix}", "window": window},
        )
    return experiment_id


def _insert_library_metric(engine, schema: str, **columns) -> str:
    """A library metric, written with SQL; *columns* add to the defaults."""
    values = {
        "id": str(uuid.uuid4()),
        "name": f"Revenue {uuid.uuid4().hex[:8]}",
        "event_name": "purchase",
        "metric_type": "revenue",
        "lower_is_better": False,
        **columns,
    }
    names = ", ".join([*values, "created_at", "updated_at"])
    placeholders = ", ".join(
        [
            *(f"CAST(:{c} AS jsonb)" if c == "definition" else f":{c}" for c in values),
            "now()",
            "now()",
        ]
    )
    with engine.begin() as conn:
        conn.execute(
            text(
                f'INSERT INTO "{schema}".{LIBRARY_METRICS} ({names}) '
                f"VALUES ({placeholders})"
            ),
            values,
        )
    return values["id"]


#: What a later change stores, written here with SQL: never read by this
#: release.
STORED_METRIC = {
    "kind": "ratio",
    "definition": {"numerator": "purchase", "denominator": "visit"},
    "delay_hours": 24,
    "lookback_hours": 168,
}
STORED_ACTIVATION = "signed_up"


def _store(engine, schema: str, experiment_id: str) -> None:
    """Store a value in each new column of the experiment and its metrics."""
    with engine.begin() as conn:
        conn.execute(
            text(
                f'UPDATE "{schema}".{EXPERIMENTS} SET {ACTIVATION} = :a WHERE id = :id'
            ),
            {"a": STORED_ACTIVATION, "id": experiment_id},
        )
        conn.execute(
            text(
                f'UPDATE "{schema}".{METRICS} SET kind = :kind, '
                "definition = CAST(:definition AS jsonb), delay_hours = :delay, "
                "lookback_hours = :lookback, conversion_window_hours = NULL "
                "WHERE experiment_id = :id"
            ),
            {
                "kind": STORED_METRIC["kind"],
                "definition": json.dumps(STORED_METRIC["definition"]),
                "delay": STORED_METRIC["delay_hours"],
                "lookback": STORED_METRIC["lookback_hours"],
                "id": experiment_id,
            },
        )


def _stored_tuple() -> tuple:
    return (
        STORED_METRIC["kind"],
        STORED_METRIC["definition"],
        STORED_METRIC["delay_hours"],
        STORED_METRIC["lookback_hours"],
    )


# ---------------------------------------------------------------------------
# 1-2. The upgrade and the definitions
# ---------------------------------------------------------------------------
@pytest.mark.regression
@pytest.mark.parametrize("start", STARTS)
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_an_earlier_database_gains_the_columns_and_checks_and_no_data(
    profile, start, test_db, scratch_schema, tmp_path
):
    """Existing experiments, metrics and library metrics are unchanged: every
    new column is NULL on each, every other column of every row is what it
    was, the checks are there, validated, and autogenerate finds nothing to
    add. From 0.53.0's start one run applies the parent and then this
    revision; from the parent, this revision alone."""
    tree = _at(test_db, profile, scratch_schema, tmp_path, start)
    for status in ("DRAFT", "ACTIVE", "PAUSED", "COMPLETED", "ARCHIVED"):
        _insert_experiment(test_db, scratch_schema, status=status, window=24)
    _insert_library_metric(test_db, scratch_schema, conversion_window_hours=48)
    _insert_library_metric(test_db, scratch_schema)
    before = _stored(test_db, scratch_schema)
    _report(profile, f"{start}, before", test_db, scratch_schema)

    upgrade = _upgrade(tree, scratch_schema)
    assert upgrade.returncode == 0, upgrade.stderr[-3000:]
    _report(profile, f"{start}, after upgrade heads", test_db, scratch_schema)
    ran = re.findall(r"Running upgrade (\S+) -> (\S+),", upgrade.stderr)
    expected = [(PARENT, REVISION)]
    if start == FROM_0_52_0:
        expected = [(BELOW_THE_PARENT, PARENT), *expected]
        if profile == FULL:
            # alembic applies the modules branch's revision of the run first.
            expected = [(START_MODULES_ROW, DATABRICKS_REVISION), *expected]
    assert ran == expected
    assert _rows(test_db, scratch_schema) == ROWS[profile]
    assert _new_columns(test_db, scratch_schema) == EXPECTED_COLUMNS
    assert _new_checks(test_db, scratch_schema) == EXPECTED_CHECKS
    values = _values(test_db, scratch_schema)
    assert [len(values[t]) for t in TABLES] == [5, 5, 2]
    assert _all_null(values), values
    assert _stored(test_db, scratch_schema) == before

    generated = tree_profiles.autogenerate(
        tree, scratch_schema, tmp_path, head=tree_profiles.CORE_HEAD
    )
    print(f"[{profile}] autogenerate: {generated.operations}")
    assert generated.body is not None, generated.describe()
    assert generated.operations == [], generated.describe()


@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_an_upgraded_database_and_a_bootstrapped_one_have_the_same_schema(
    profile, test_db, scratch_schema, reference_schema, tmp_path
):
    """0.53.0's run from 0.52.0's heads gives the schema a fresh bootstrap of
    this tree gives, table by table, compared by name: the new columns come
    last in an upgraded table and in the models' order in a bootstrapped
    one."""
    tree = _at(test_db, profile, scratch_schema, tmp_path, FROM_0_52_0)
    upgrade = _upgrade(tree, scratch_schema)
    assert upgrade.returncode == 0, upgrade.stderr[-3000:]
    _bootstrapped(profile, reference_schema, tmp_path / "reference")
    upgraded = _schema_definition(test_db, scratch_schema)
    bootstrapped = _schema_definition(test_db, reference_schema)
    assert sorted(upgraded) == sorted(bootstrapped)
    for table in sorted(upgraded):
        assert upgraded[table] == bootstrapped[table], table
    for table in TABLES:
        for column in EXPECTED_COLUMNS[table]:
            assert not [i for i in upgraded[table][2] if column in i], column


# ---------------------------------------------------------------------------
# 3. The checks
# ---------------------------------------------------------------------------
#: (what is inserted, the check that refuses it or None).
INSERTS = [
    ({"delay_hours": 0}, "delay"),
    ({"delay_hours": 8761}, "delay"),
    ({"lookback_hours": 0}, "lookback"),
    ({"lookback_hours": 8761}, "lookback"),
    (
        {"lookback_hours": 24, "conversion_window_hours": 24},
        "lookback_without_conversion_window",
    ),
    ({"delay_hours": 1}, None),
    ({"delay_hours": 8760}, None),
    ({"lookback_hours": 1}, None),
    ({"lookback_hours": 8760}, None),
    ({"delay_hours": 24, "conversion_window_hours": 48}, None),
    ({"conversion_window_hours": 24}, None),
    ({}, None),
]
PREFIX = {METRICS: "check_metric_", LIBRARY_METRICS: "check_library_metric_"}


def _insert_row(engine, schema: str, table: str, experiment_id: str, values: dict):
    """One row of *table* with *values*, written with SQL."""
    if table == LIBRARY_METRICS:
        return _insert_library_metric(engine, schema, **values)
    row = {
        "id": str(uuid.uuid4()),
        "experiment_id": experiment_id,
        "name": f"Row {uuid.uuid4().hex[:8]}",
        "event_name": "purchase",
        "metric_type": "CONVERSION",
        **values,
    }
    names = ", ".join([*row, "created_at", "updated_at"])
    placeholders = ", ".join([*(f":{c}" for c in row), "now()", "now()"])
    with engine.begin() as conn:
        conn.execute(
            text(f'INSERT INTO "{schema}".{table} ({names}) VALUES ({placeholders})'),
            row,
        )
    return row["id"]


@pytest.mark.regression
@pytest.mark.parametrize("built_by", [UPGRADED, BOOTSTRAPPED])
def test_the_window_checks_refuse_and_take_on_both_tables(
    built_by, test_db, scratch_schema, tmp_path
):
    """Through SQL, on ``metrics`` and on ``library_metrics``: a delay or a
    lookback of 0 or 8761 hours, and a lookback with a conversion window, are
    refused, each by its named check (SQLSTATE 23514); 1 and 8760 hours, a
    delay with a window, a window alone and nothing at all are taken."""
    _at_head(test_db, CORE, built_by, scratch_schema, tmp_path)
    experiment_id = _insert_experiment(test_db, scratch_schema)
    outcomes = {}
    for table in (METRICS, LIBRARY_METRICS):
        for values, check in INSERTS:
            label = (table, json.dumps(values, sort_keys=True))
            try:
                _insert_row(test_db, scratch_schema, table, experiment_id, values)
            except IntegrityError as exc:
                outcomes[label] = (exc.orig.pgcode, exc.orig.diag.constraint_name)
            else:
                outcomes[label] = "taken"
    for label, outcome in sorted(outcomes.items()):
        print(f"[{built_by}] {label[0]} {label[1]}: {outcome}")
    assert outcomes == {
        (table, json.dumps(values, sort_keys=True)): (
            ("23514", f"{PREFIX[table]}{check}") if check else "taken"
        )
        for table in (METRICS, LIBRARY_METRICS)
        for values, check in INSERTS
    }


# ---------------------------------------------------------------------------
# 4-5. Older code on this schema
# ---------------------------------------------------------------------------
#: The code before this revision: this tree without it and its columns (the
#: 0.53.0 tree it extends), or without the parent's too (0.52.0).
BEFORE_THIS = "before-t2599"
RELEASE_0_52_0 = "0.52.0"


def _older(profile: str, tmp_path, which: str) -> Path:
    destination = tmp_path / f"older-{which}"
    if profile == FULL:
        tree = tree_profiles.full_tree(destination)
    else:
        tree = tree_profiles.core_tree(destination)
    without_the_metric_kinds(tree)
    if which == RELEASE_0_52_0:
        without_the_decision_columns(tree)
    return tree


def _keys(value) -> set:
    """Every key of every object in an answer."""
    if isinstance(value, dict):
        found = set(value)
        for item in value.values():
            found |= _keys(item)
        return found
    if isinstance(value, list):
        found = set()
        for item in value:
            found |= _keys(item)
        return found
    return set()


#: Keys no answer of the older code may carry. ``kind`` is left out: other
#: answers use the word for other things.
NEW_KEYS = {ACTIVATION, "definition", "delay_hours", "lookback_hours"}


@pytest.mark.regression
@pytest.mark.parametrize("built_by", [UPGRADED, BOOTSTRAPPED])
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_the_previous_release_writes_and_reads_on_this_schema(
    profile, built_by, test_db, scratch_schema, tmp_path
):
    """0.52.0 names none of the new columns: an experiment it creates, a clone
    it makes and a library metric it creates store NULL in every one; values
    stored with SQL stay through its change and its start; and it reads,
    lists, assigns, computes results and lists the metric library as before.
    No answer carries a new column."""
    _at_head(test_db, profile, built_by, scratch_schema, tmp_path)
    older = _older(profile, tmp_path, RELEASE_0_52_0)
    user = _user(test_db, scratch_schema)
    headers = {"Authorization": f"Bearer {_token(user)}"}
    _, api_key = _insert_key(test_db, scratch_schema, user.id, "production")
    created = {}
    for name in ("plain", "stored"):
        body = _experiment_body(f"kinds-{name}-{uuid.uuid4().hex[:6]}")
        ((status, made, _),) = _answers(
            older,
            scratch_schema,
            tmp_path,
            [["POST", "/api/v1/experiments/", headers, body]],
        )
        assert status in (200, 201), made
        created[name] = (made["id"], body["key"])
    plain_id = created["plain"][0]
    stored_id, stored_key = created["stored"]
    _store(test_db, scratch_schema, stored_id)
    stored_library = _insert_library_metric(
        test_db,
        scratch_schema,
        kind=STORED_METRIC["kind"],
        definition=json.dumps(STORED_METRIC["definition"]),
        delay_hours=STORED_METRIC["delay_hours"],
        lookback_hours=STORED_METRIC["lookback_hours"],
    )
    stored = f"/api/v1/experiments/{stored_id}"
    asked = [
        ["PUT", stored, headers, {"description": "changed by the previous release"}],
        ["POST", f"{stored}/clone", headers, None],
        ["POST", f"{stored}/start", headers, None],
        ["GET", stored, headers, None],
        ["GET", "/api/v1/experiments/", headers, None],
        ["GET", f"/api/v1/results/{stored_id}?use_cache=false", headers, None],
        ["GET", "/api/v1/metric-library", headers, None],
        ["GET", f"/api/v1/metric-library/{stored_library}", headers, None],
        [
            "POST",
            "/api/v1/metric-library",
            headers,
            {
                "name": f"Signups {uuid.uuid4().hex[:6]}",
                "event_name": "signup",
                "metric_type": "conversion",
            },
        ],
    ]
    asked += [
        [
            "POST",
            "/api/v1/tracking/assign",
            {"X-API-Key": api_key},
            {"experiment_key": stored_key, "user_id": f"n1-{n}"},
        ]
        for n in range(3)
    ]
    answered = _answers(older, scratch_schema, tmp_path, asked)
    statuses = [answer[0] for answer in answered]
    print(f"[{profile}/{built_by}] the previous release answered {statuses}")
    assert statuses[0] == 200 and statuses[1] in (200, 201), answered[:2]
    assert statuses[2:8] == [200] * 6, answered
    assert statuses[8] in (200, 201), answered[8]
    assert statuses[9:] == [200] * 3, answered[9:]
    for answer in answered:
        assert not _keys(answer[1]) & NEW_KEYS, answer
    clone_id = answered[1][1]["id"]
    created_library = answered[8][1]["id"]
    values = _values(test_db, scratch_schema)
    stored_metrics = {
        metric_id: row
        for metric_id, row in values[METRICS].items()
        if row != (None, None, None, None)
    }
    assert list(stored_metrics.values()) == [_stored_tuple()], values[METRICS]
    assert values[EXPERIMENTS][stored_id] == (STORED_ACTIVATION,)
    assert values[EXPERIMENTS][plain_id] == (None,)
    assert values[EXPERIMENTS][clone_id] == (None,)
    assert values[LIBRARY_METRICS][stored_library] == _stored_tuple()
    assert values[LIBRARY_METRICS][created_library] == (None, None, None, None)


#: Any advice to remove rows from the version table, however it is phrased.
_REMOVE_ROWS_ADVICE = re.compile(r"\b(delete|remove|truncate)\b", re.IGNORECASE)


@pytest.mark.regression
@pytest.mark.parametrize("which", [BEFORE_THIS, RELEASE_0_52_0])
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_older_code_refuses_to_migrate_this_database_and_names_the_revision(
    profile, which, test_db, scratch_schema, tmp_path
):
    """An older image meeting this database (``may_run_alembic``), the code
    just before this revision or 0.52.0: its bootstrap and its raw ``alembic
    upgrade heads`` each exit non-zero, name this revision as one it has no
    file for, say to leave ``alembic_version`` as it is, and advise removing
    no row. Nothing is recorded or changed."""
    _at_head(test_db, profile, UPGRADED, scratch_schema, tmp_path)
    _store(test_db, scratch_schema, _insert_experiment(test_db, scratch_schema))
    older = _older(profile, tmp_path, which)
    before = (
        _rows(test_db, scratch_schema),
        _schema_definition(test_db, scratch_schema),
        _values(test_db, scratch_schema),
    )
    for name, result in (
        ("bootstrap", tree_profiles.bootstrap_schema(older, scratch_schema)),
        (
            "upgrade heads",
            tree_profiles.alembic(older, scratch_schema, "upgrade", "heads"),
        ),
    ):
        print(f"[{profile}/{which}] the older code's {name}: exit {result.returncode}")
        assert result.returncode != 0, result.stdout[-2000:]
        refusal = result.stderr[result.stderr.rindex("RuntimeError") :]
        print(f"[{profile}/{which}] {refusal[:600]}")
        assert "migrated by a newer Controlvar release" in refusal, refusal
        assert f"({REVISION})" in refusal, refusal
        assert "Leave alembic_version as it is" in refusal, refusal
        advice = _REMOVE_ROWS_ADVICE.search(refusal)
        assert advice is None, f"removal advice {advice.group(0)!r}: {refusal}"
    assert (
        _rows(test_db, scratch_schema),
        _schema_definition(test_db, scratch_schema),
        _values(test_db, scratch_schema),
    ) == before


# ---------------------------------------------------------------------------
# 6. The statements each direction runs, and what the run holds
# ---------------------------------------------------------------------------
def _set(bound: str) -> str:
    return f"SET LOCAL lock_timeout = '{bound}'"


RESET = "SET LOCAL lock_timeout TO DEFAULT"


def _checks_clause(table: str) -> str:
    prefix = PREFIX[table]
    return (
        f"ADD CONSTRAINT {prefix}delay CHECK (delay_hours IS NULL OR delay_hours "
        "BETWEEN 1 AND 8760), "
        f"ADD CONSTRAINT {prefix}lookback CHECK (lookback_hours IS NULL OR "
        "lookback_hours BETWEEN 1 AND 8760), "
        f"ADD CONSTRAINT {prefix}lookback_without_conversion_window CHECK "
        "(lookback_hours IS NULL OR conversion_window_hours IS NULL)"
    )


def _added(schema: str) -> list[str]:
    """This revision's upgrade, block by block: ``experiments`` first."""
    columns = (
        "ADD COLUMN kind VARCHAR(20), ADD COLUMN definition JSONB, "
        "ADD COLUMN delay_hours INTEGER, ADD COLUMN lookback_hours INTEGER"
    )
    return [
        _set("500ms"),
        f"ALTER TABLE {schema}.{EXPERIMENTS} ADD COLUMN {ACTIVATION} VARCHAR(100)",
        RESET,
        _set("500ms"),
        f"ALTER TABLE {schema}.{METRICS} {columns}, {_checks_clause(METRICS)}",
        RESET,
        _set("250ms"),
        f"ALTER TABLE {schema}.{LIBRARY_METRICS} {columns}, "
        f"{_checks_clause(LIBRARY_METRICS)}",
        RESET,
    ]


def _parents_block(schema: str) -> list[str]:
    """``t2598_decision_criteria``'s upgrade, which 0.53.0's run applies
    first."""
    return [
        _set("500ms"),
        f"ALTER TABLE {schema}.{EXPERIMENTS} ADD COLUMN decision_criteria JSONB",
        f"ALTER TABLE {schema}.{EXPERIMENTS} ADD COLUMN decision_record JSONB",
        RESET,
    ]


def _databricks_block(schema: str) -> list[str]:
    """``modules_0008_databricks``' upgrade, which 0.53.0's run applies
    before the parent's in a full tree."""
    widened = (
        "warehouse_type IN ('bigquery', 'snowflake', 'athena', 'redshift', "
        "'databricks')"
    )
    return [
        _set("500ms"),
        f"ALTER TABLE {schema}.{WAREHOUSE_CONNECTIONS} DROP CONSTRAINT "
        "ck_warehouse_connections_type",
        f"ALTER TABLE {schema}.{WAREHOUSE_CONNECTIONS} ADD CONSTRAINT "
        f"ck_warehouse_connections_type CHECK ({widened})",
        RESET,
    ]


@pytest.mark.regression
@pytest.mark.parametrize("start", STARTS)
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_the_upgrade_runs_exactly_its_statements_experiments_first(
    profile, start, test_db, scratch_schema, tmp_path
):
    """One ALTER for each table, each straight between its bound and the
    reset, in the order ``experiments``, ``metrics``, ``library_metrics``, and
    no data step. Nothing runs between a ``SET`` and its ALTER, a read
    included: the catalog is read before the first bound is set. In 0.53.0's
    run the parent's block comes first, so this revision's waits run inside
    its hold on ``experiments``."""
    tree = _at(test_db, profile, scratch_schema, tmp_path, start)
    captured = _captured(tree, scratch_schema, tmp_path, "upgrade", "heads")
    for statement in captured:
        print(f"[{profile}/{start}] captured: {statement[:240]}")
    assert _rows(test_db, scratch_schema) == ROWS[profile]
    expected = _added(scratch_schema)
    if start == FROM_0_52_0:
        expected = [*_parents_block(scratch_schema), *expected]
        if profile == FULL:
            # alembic applies the modules branch's revision of the run first.
            expected = [*_databricks_block(scratch_schema), *expected]
    assert _set_aside(captured) == expected
    first = captured.index(_added(scratch_schema)[1])
    assert captured[first - 1 : first + len(_added(scratch_schema)) - 1] == _added(
        scratch_schema
    )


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
    dropped = [f"DROP COLUMN {c}" for c in reversed(METRIC_COLUMNS)]
    assert _set_aside(captured) == [
        _set("500ms"),
        f"ALTER TABLE {scratch_schema}.{EXPERIMENTS} DROP COLUMN {ACTIVATION}",
        RESET,
        _set("500ms"),
        *(f"ALTER TABLE {scratch_schema}.{METRICS} {drop}" for drop in dropped),
        RESET,
        _set("250ms"),
        *(f"ALTER TABLE {scratch_schema}.{LIBRARY_METRICS} {drop}" for drop in dropped),
        RESET,
    ]


@pytest.mark.regression
@pytest.mark.parametrize("start", STARTS)
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_the_run_holds_exactly_experiments_metrics_and_library_metrics_before_its_commit(
    profile, start, test_db, scratch_schema, tmp_path
):
    """``pg_locks`` for the run's own backend, read while it is held before
    its commit: ``experiments``, ``metrics`` and ``library_metrics`` in ACCESS
    EXCLUSIVE and alembic's two modes on ``alembic_version``, nothing else.
    From 0.53.0's start this revision runs on a connection that already holds
    ``experiments`` (the parent took it); from the parent it takes it
    itself."""
    tree = _at(
        test_db,
        profile,
        scratch_schema,
        tmp_path,
        start,
        tree=lock_capture.pausing_tree(profile, tmp_path),
    )
    _insert_experiment(test_db, scratch_schema)
    _insert_library_metric(test_db, scratch_schema)
    with lock_capture.held_before_commit(
        tree, scratch_schema, "upgrade", "heads"
    ) as held:
        found = lock_capture.capture(test_db, held, scratch_schema)
    print(f"[{profile}/{start}] captured: {found}")
    assert held.process.returncode == 0, held.output()[-3000:]
    declared = DECLARED
    if profile == FULL and start == FROM_0_52_0:
        # ``modules_0008_databricks`` runs first in the same run and holds
        # the table whose type list it widens.
        declared = {**DECLARED, WAREHOUSE_CONNECTIONS: {"AccessExclusiveLock"}}
    lock_capture.assert_locks(found, declared)
    assert _rows(test_db, scratch_schema) == ROWS[profile]


# ---------------------------------------------------------------------------
# 7. The waits
# ---------------------------------------------------------------------------
@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_a_session_holding_metrics_refuses_the_whole_0_53_0_run(
    profile, test_db, scratch_schema, tmp_path
):
    """From 0.52.0's heads one ``upgrade heads`` applies the parent and then
    this revision. A session that has read ``metrics`` and not ended its
    transaction ends it at this revision's bound on ``metrics`` with this
    revision's refusal, and the whole run is rolled back: ``alembic_version``
    is 0.52.0's (in a full tree the modules row too), and neither the
    parent's columns nor this revision's are there. Once the session is
    gone, the same command runs through."""
    tree = _at(test_db, profile, scratch_schema, tmp_path, FROM_0_52_0)
    if profile == FULL:
        types_at_the_start = tree_profiles.warehouse_types_check(
            test_db, scratch_schema
        )
    expected = _load_revision(scratch_schema)._lock_refusal(METRICS)
    with _holding(test_db, _reading(scratch_schema, METRICS)):
        upgrade = _leg(tree, scratch_schema, "upgrade", "heads")
    print(f"[{profile}] upgrade stderr tail:\n{upgrade.stderr[-1500:]}")
    assert upgrade.returncode != 0
    assert _refusal(upgrade.stderr) == expected
    assert "statement timeout" not in upgrade.stderr
    _report(profile, "after the refusal", test_db, scratch_schema)
    assert _rows(test_db, scratch_schema) == _start_rows(profile)
    if profile == FULL:
        # The modules revision the run applied first is rolled back with it:
        # the modules row is the start's, and the type list 0.52.0's.
        assert DATABRICKS_REVISION not in _rows(test_db, scratch_schema)
        assert (
            tree_profiles.warehouse_types_check(test_db, scratch_schema)
            == types_at_the_start
        )
        assert "databricks" not in types_at_the_start
    present = {row[0] for row in _columns(test_db, scratch_schema, EXPERIMENTS)}
    assert not set(DECISION_COLUMNS) & present
    assert _new_columns(test_db, scratch_schema) == NONE_PRESENT
    assert _new_checks(test_db, scratch_schema) == NO_CHECKS
    again = _upgrade(tree, scratch_schema)
    assert again.returncode == 0, again.stderr[-3000:]
    assert _rows(test_db, scratch_schema) == ROWS[profile]


@pytest.mark.regression
@pytest.mark.parametrize("table", TABLES)
def test_a_session_reading_a_table_ends_the_upgrade_at_that_tables_bound(
    table, test_db, scratch_schema, tmp_path
):
    """From the parent, each block waits behind a session that has read its
    table: the bound ends the wait (SQLSTATE 55P03) with that table's
    refusal, nothing is applied, and once the session is gone the same
    command runs through. Without the ``SET`` only the leg's own
    ``statement_timeout`` ends it (57014), and this fails."""
    tree = _at(test_db, CORE, scratch_schema, tmp_path, FROM_THE_PARENT)
    expected = _load_revision(scratch_schema)._lock_refusal(table)
    with _holding(test_db, _reading(scratch_schema, table)):
        upgrade = _leg(tree, scratch_schema, "upgrade", REVISION)
    print(f"[{table}] upgrade stderr tail:\n{upgrade.stderr[-1500:]}")
    assert upgrade.returncode != 0
    assert _refusal(upgrade.stderr) == expected
    assert f"{scratch_schema}.{table} " in expected
    assert "statement timeout" not in upgrade.stderr
    assert _rows(test_db, scratch_schema) == PARENT_ROWS[CORE]
    assert _new_columns(test_db, scratch_schema) == NONE_PRESENT
    again = _leg(tree, scratch_schema, "upgrade", REVISION)
    assert again.returncode == 0, again.stderr[-3000:]
    assert _new_columns(test_db, scratch_schema) == EXPECTED_COLUMNS


#: The migration session's own deadlock check, in the leg that meets one: below
#: the 500 ms bound, so the deadlock is found before the bound ends the wait.
DEADLOCK_OPTIONS = "-c statement_timeout=10s -c deadlock_timeout=300ms"


@pytest.mark.regression
def test_a_deadlock_ends_the_upgrade_with_the_refusal_and_applies_nothing(
    test_db, scratch_schema, tmp_path
):
    """The run has read ``alembic_version`` and waits for ``metrics``. A
    session that read the metrics and then wants ``alembic_version`` to itself
    waits for the run, and the run for it: PostgreSQL ends the run with 40P01,
    and it refuses with the same text as a lock timeout, applying nothing;
    the session's lock is then granted."""
    tree = _at(test_db, CORE, scratch_schema, tmp_path, FROM_THE_PARENT)
    expected = _load_revision(scratch_schema)._lock_refusal(METRICS)
    before = _deadlocks(test_db)
    outcome: dict = {}
    with test_db.connect() as session:
        transaction = session.begin()
        session.execute(text("SET LOCAL statement_timeout = '60s'"))
        session.execute(text("SET LOCAL deadlock_timeout = '30s'"))
        pid = session.execute(text("SELECT pg_backend_pid()")).scalar()
        session.execute(text(_reading(scratch_schema, METRICS)))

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
                test_db, process, name, _table_lock(scratch_schema, METRICS)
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
    assert _rows(test_db, scratch_schema) == PARENT_ROWS[CORE]
    assert _new_columns(test_db, scratch_schema) == NONE_PRESENT


@pytest.mark.regression
def test_a_session_reading_metrics_ends_the_downgrade_with_its_refusal(
    test_db, scratch_schema, tmp_path
):
    """The downgrade drops the activation event, then waits behind a session
    that has read ``metrics``. The bound ends the wait with the downgrade's
    refusal, and nothing is changed, the activation event and the stored
    values included. Once the session is gone, the same command runs
    through."""
    tree = _at_this_revision(test_db, CORE, scratch_schema, tmp_path)
    _store(test_db, scratch_schema, _insert_experiment(test_db, scratch_schema))
    before = (
        _schema_definition(test_db, scratch_schema),
        _values(test_db, scratch_schema),
    )
    expected = _load_revision(scratch_schema)._downgrade_lock_refusal(METRICS)
    with _holding(test_db, _reading(scratch_schema, METRICS)):
        down = _leg(tree, scratch_schema, "downgrade", PARENT)
    print(f"downgrade stderr tail:\n{down.stderr[-1500:]}")
    assert down.returncode != 0
    assert _refusal(down.stderr) == expected
    assert "Refusing to upgrade" not in down.stderr
    assert "statement timeout" not in down.stderr
    assert _rows(test_db, scratch_schema) == REVISION_ROWS[CORE]
    assert (
        _schema_definition(test_db, scratch_schema),
        _values(test_db, scratch_schema),
    ) == before
    again = _leg(tree, scratch_schema, "downgrade", PARENT)
    assert again.returncode == 0, again.stderr[-3000:]
    assert _rows(test_db, scratch_schema) == PARENT_ROWS[CORE]
    assert _new_columns(test_db, scratch_schema) == NONE_PRESENT


@pytest.mark.regression
def test_a_read_of_experiments_waits_through_this_revisions_wait_for_metrics(
    test_db, scratch_schema, tmp_path
):
    """0.53.0's run from 0.52.0's heads takes ``experiments`` for the parent,
    and keeps it while this revision waits for ``metrics`` (here behind a
    session that read the metrics). By order, never by time: ``pg_locks``
    shows the run waiting for ``metrics`` and, at the same moment, a new read
    of ``experiments`` (each assignment's first) queued for that table and
    not answered, with ``alembic_version`` still 0.52.0's; once the session
    lets go the run commits, and the read's answer has the parent's and this
    revision's columns, so it was given after the commit. So such a read can
    wait for the parent's bound and then this revision's: what the
    migrations page gives as 1.25 s."""
    tree = _at(test_db, CORE, scratch_schema, tmp_path, FROM_0_52_0)
    s = scratch_schema
    _insert_experiment(test_db, s)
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
                    answer = sdk.execute(
                        text(f'SELECT * FROM "{s}".{EXPERIMENTS} LIMIT 1')
                    )
                    outcome["columns"] = list(answer.keys())
                except Exception as exc:  # reported by the assertion below
                    outcome["error"] = exc

            with _in_the_background(tree, s, "upgrade", "heads") as (process, name):
                _until_waiting_for(test_db, process, name, later)
                reading = threading.Thread(target=read_an_experiment)
                reading.start()
                seen["the read waits for"] = until_the_pid_waits(test_db, pid)
                seen["the run still waits for metrics"] = any(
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
    assert seen == {
        "the read waits for": f"{s}.{EXPERIMENTS}",
        "the run still waits for metrics": True,
        "answered": {},
        "rows": _start_rows(CORE),
    }
    assert process.returncode == 0, stderr[-3000:]
    assert "error" not in outcome, outcome
    assert {"key", ACTIVATION, *DECISION_COLUMNS} <= set(outcome["columns"])
    assert _rows(test_db, s) == ROWS[CORE]


# ---------------------------------------------------------------------------
# 8. The downgrade
# ---------------------------------------------------------------------------
@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_the_downgrade_drops_every_column_and_check_and_nothing_else(
    profile, test_db, scratch_schema, tmp_path
):
    """It does not refuse while values are stored: they go with the columns,
    the checks go with them, and every other column, constraint and index of
    every table, and every row, is what it was. The code before this revision
    then bootstraps and runs ``upgrade heads`` with nothing to apply. An
    upgrade afterwards adds every column back empty: the values are lost."""
    tree = _at_this_revision(test_db, profile, scratch_schema, tmp_path)
    _store(test_db, scratch_schema, _insert_experiment(test_db, scratch_schema))
    _insert_library_metric(test_db, scratch_schema, delay_hours=48)
    definitions = _schema_definition(test_db, scratch_schema)
    rows = _stored(test_db, scratch_schema)
    _report(profile, "before the downgrade", test_db, scratch_schema)
    down = tree_profiles.alembic(tree, scratch_schema, "downgrade", PARENT)
    assert down.returncode == 0, down.stderr[-3000:]
    _report(profile, "after the downgrade", test_db, scratch_schema)
    assert re.findall(r"Running downgrade (\S+) -> (\S+),", down.stderr) == [
        (REVISION, PARENT)
    ]
    assert _rows(test_db, scratch_schema) == PARENT_ROWS[profile]
    assert _new_columns(test_db, scratch_schema) == NONE_PRESENT
    assert _new_checks(test_db, scratch_schema) == NO_CHECKS
    after = _schema_definition(test_db, scratch_schema)
    assert sorted(after) == sorted(definitions)
    for table in sorted(after):
        expected = definitions[table]
        if table in TABLES:
            expected = _without_new(expected, table)
        assert after[table] == expected, table
    assert _stored(test_db, scratch_schema) == rows

    older = _older(profile, tmp_path, BEFORE_THIS)
    for name, result in (
        ("bootstrap", tree_profiles.bootstrap_schema(older, scratch_schema)),
        (
            "upgrade heads",
            tree_profiles.alembic(older, scratch_schema, "upgrade", "heads"),
        ),
    ):
        print(
            f"[{profile}] the code before this revision's {name}: exit {result.returncode}"
        )
        assert result.returncode == 0, result.stderr[-3000:]
        assert "Running upgrade" not in result.stderr, result.stderr[-3000:]
    assert _rows(test_db, scratch_schema) == PARENT_ROWS[profile]

    again = _upgrade(tree, scratch_schema)
    assert again.returncode == 0, again.stderr[-3000:]
    _report(profile, "after upgrade heads again", test_db, scratch_schema)
    assert _rows(test_db, scratch_schema) == ROWS[profile]
    assert _new_checks(test_db, scratch_schema) == EXPECTED_CHECKS
    assert _all_null(_values(test_db, scratch_schema))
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
        ("downgrade", f"{REVISION}:{PARENT}", "--sql"),
        ("upgrade", f"{PARENT}:{REVISION}", "--sql"),
    ):
        done = tree_profiles.alembic(tree, scratch_schema, *argv)
        assert done.returncode != 0, argv
        assert expected in done.stderr, done.stderr[-3000:]
        assert "ALTER TABLE" not in done.stdout, done.stdout[-3000:]
    assert _rows(test_db, scratch_schema) == REVISION_ROWS[CORE]
    assert _new_columns(test_db, scratch_schema) == EXPECTED_COLUMNS


# ---------------------------------------------------------------------------
# 10. This release on the downgraded schema
# ---------------------------------------------------------------------------
#: What this release answers ``500`` to on the downgraded schema, in either
#: profile, and what it still answers: ``t2598_decision_criteria``'s rows,
#: word for word (``test_the_failing_and_answered_rows_are_the_parents``).
#: Assignment and event tracking leave the activation event out of every
#: experiment row they load (``WITHOUT_DECISION_COLUMNS``), the rows a new
#: user's place in a mutual exclusion group is chosen from included; flag
#: evaluation and the ruleset load none.
FAILING = [
    "the experiments",
    "one experiment",
    "its results",
    "its results through the experiment",
    "create an experiment",
    "change it",
    "pause it",
    "clone it",
    "record a decision",
    "a user's assignments",
    "an error report that names an experiment",
]
FAILING_IN_FULL = ["split URL assignment"]
BEFORE_THE_DOWNGRADE = {"an error report that names an experiment": 201}
ANSWERED = [
    "assign",
    "track",
    "track a batch",
    "assign a new user in its group",
    "assign a batch",
    "evaluate",
    "ruleset",
]
#: And, beside those, the metric library, whose rows have this revision's
#: columns: it answers ``500`` too, as the parent's own downgrade leaves it.
FAILING_TOO = ["the metric library"]


def test_the_failing_and_answered_rows_are_the_parents():
    """This revision's rollback adds no failing route and loses no answered
    one: the same rows as ``t2598_decision_criteria``'s."""
    assert FAILING == decision.FAILING
    assert FAILING_IN_FULL == decision.FAILING_IN_FULL
    assert BEFORE_THE_DOWNGRADE == decision.BEFORE_THE_DOWNGRADE
    assert ANSWERED == decision.ANSWERED


@pytest.mark.regression
@pytest.mark.parametrize("target", [PARENT, BELOW_THE_PARENT])
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_the_experiment_routes_answer_500_and_the_sdk_routes_are_answered_on_the_downgraded_schema(
    profile, target, test_db, scratch_schema, tmp_path
):
    """Why the database-first rollback's paragraphs name what fails, and what
    does not: until every task of this release is replaced, every statement
    that loads every column of an experiment or a metric selects the columns
    the downgrade dropped. Assigning users and event tracking load the
    experiment without the activation event, on every path asked here, and
    load no metric; flag evaluation and the ruleset load neither. The same
    holds for a run to ``t2213_metric_library``, which also undoes the
    parent."""
    tree = _at_this_revision(test_db, profile, scratch_schema, tmp_path)
    user = _user(test_db, scratch_schema)
    signed_in = {"Authorization": f"Bearer {_token(user)}"}
    _, key = _insert_key(test_db, scratch_schema, user.id, "production", "sdk:ruleset")
    sdk = {"X-API-Key": key}
    _insert_flag(test_db, scratch_schema, "kinds-flag")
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
        "its results through the experiment": [
            "GET",
            f"{experiment}/results",
            signed_in,
            None,
        ],
        # #2598: it loads the experiment's full row.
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
        "a user's assignments": ["GET", "/api/v1/tracking/assignments/u1", sdk, None],
        "an error report that names an experiment": [
            "POST",
            "/api/v1/tracking/errors",
            sdk,
            {
                "experiment_key": running["key"],
                "user_id": "u1",
                "error_type": "crash",
                "message": "reported while the metric kinds are rolled back",
            },
        ],
        "track": ["POST", "/api/v1/tracking/track", sdk, event],
        "track a batch": ["POST", "/api/v1/tracking/batch", sdk, {"events": [event]}],
        "evaluate": _evaluate("kinds-flag", "u1", key),
        "ruleset": ["GET", "/api/v1/sdk/ruleset", sdk, None],
        "the metric library": ["GET", "/api/v1/metric-library", signed_in, None],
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
    listed = {a["experiment_id"] for a in before["a user's assignments"][1]}
    assert running["id"] in listed, before["a user's assignments"]
    if profile == FULL:
        routed = before["split URL assignment"][1]
        assert (routed["assigned"], routed["reason"]) == (True, "assigned"), routed
    down = tree_profiles.alembic(tree, scratch_schema, "downgrade", target)
    assert down.returncode == 0, down.stderr[-3000:]
    undone = re.findall(r"Running downgrade (\S+) -> (\S+),", down.stderr)
    assert undone[0] == (REVISION, PARENT), undone
    assert _new_columns(test_db, scratch_schema) == NONE_PRESENT
    after = answers({**requests, **once})
    measured = {name: answer[0] for name, answer in after.items()}
    print(f"[{profile}] on the schema downgraded to {target} ({undone}): {measured}")
    assert sorted(measured) == sorted([*failing, *FAILING_TOO, *ANSWERED])
    assert measured == {
        **dict.fromkeys(failing, 500),
        **dict.fromkeys(FAILING_TOO, 500),
        **dict.fromkeys(ANSWERED, 200),
    }
    for asked in (before, after):
        batch = asked["track a batch"][1]
        assert (batch["success_count"], batch["failure_count"]) == (1, 0), batch
    placed = after["assign a new user in its group"][1]
    assert (placed["assigned"], placed["reason"]) == (True, "assigned"), placed
    (placed,) = after["assign a batch"][1]["assignments"]
    assert (placed["assigned"], placed["reason"]) == (True, "assigned"), placed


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
    assert tree_profiles.CORE_HEAD == CORE_HEAD == REVISION
    assert re.fullmatch(r"[a-z0-9_]{1,32}", REVISION)
    assert RELEASE.declared[REVISION] == 1.25
