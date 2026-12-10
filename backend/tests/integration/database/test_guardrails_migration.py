"""``t2218_guardrails``: the guardrails table, through the transitions (#2218).

The revision creates the table ``guardrails`` with its foreign key to
``metrics`` and its two indexes under one bound, then adds its foreign key to
``rollout_schedules`` under a second, each step only when absent, and changes
nothing else. A schema built by ``create_all`` already has all of it, so the
tests that start from before it take a bootstrapped schema with the table
DROPPED and ``alembic_version`` at the start's rows (0.51.0's start heads, read
from the lock map's 0.51.0 entry, and, when they differ, this revision's
parent), in each profile, and run the documented commands. Then:

1. ``alembic upgrade heads``: the ``alembic_version`` rows are this tree's
   (printed, with the table), the table is empty, ``metrics`` and
   ``rollout_schedules`` keep every row, and autogenerate is empty;
2. an upgraded database and a ``create_all``-bootstrapped one both have
   exactly the table written out below, from the catalog: every column with
   its type, nullability and default, every constraint with its name and SQL,
   every index. Autogenerate compares neither a check, a server default nor a
   constraint's name, so this literal is what holds them;
3. the defaults and the constraints hold on a row: one parent, never both or
   neither; one guardrail per metric; each foreign key;
4. the statements each direction runs, captured online: the table block (the
   ``CREATE TABLE`` with one foreign key, to ``metrics``, then the two
   indexes) between its bound and the reset, then the foreign key to
   ``rollout_schedules`` between its own; the downgrade's two blocks;
5. among the tables that exist before it, the run holds exactly ``metrics``
   and ``rollout_schedules``, each with SHARE ROW EXCLUSIVE and nothing
   stronger, before it commits (``lock_capture.py``); a foreign key to
   ``users`` would be caught;
6. while the run is held before its commit, reads of both tables and row
   locks on schedules go on, and writes to either wait until it commits;
7. the waits, each leg naming its revision, never ``heads``: a session
   writing to or analyzing ``metrics`` ends the upgrade at the first block's
   bound with its refusal, the same for ``rollout_schedules`` at the second,
   applying nothing, and the next run goes through; readers of both tables
   and of the SDK tables do not stop it; a deadlock ends it with the same
   refusal; the bound is reset, so the run waits for a held version row; a
   session reading a table the downgrade locks ends the downgrade with that
   block's refusal, changing nothing;
8. the downgrade drops the table with every guardrail, and nothing of
   ``metrics`` or ``rollout_schedules``; an upgrade afterwards creates the
   table empty, and autogenerate is empty again;
9. offline (``--sql``), both directions refuse and emit no DDL;
10. the previous release's code (this tree without the revision and the
    model) reads experiments, schedules and flags that carry guardrails,
    replaces a draft's metrics, deletes a draft, a schedule and a flag, each
    taking its guardrails with it, and reads, computes the results of and
    pauses a running experiment, whose guardrail stays;
11. this release replaces a draft's metrics, and their guardrails go with
    them;
12. ``alembic heads`` names exactly this revision and the modules head.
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
from sqlalchemy.exc import IntegrityError, OperationalError

from backend.app.models.rollout_schedule import (
    RolloutSchedule,
    RolloutScheduleStatus,
)
from backend.tests.integration.database import lock_capture, tree_profiles
from backend.tests.integration.database.guardrail_tree import without_the_guardrails
from backend.tests.integration.database.lock_capture import until_the_pid_waits
from backend.tests.integration.database.test_flag_environments_migration import (
    _captured,
    _columns,
    _constraints,
    _deadlocks,
    _holding,
    _indexes,
    _row_lock,
    _rows,
    _scratch,
    _session,
    _set_aside,
    _stamp,
    _tables,
    _token,
    _until_waiting_for,
    _user,
)
from backend.tests.integration.database.test_flag_split_migration import (
    _CLIENT,
    _CLIENT_ENV,
    PROCESS_SECONDS,
    _counted_a_deadlock,
    _in_the_background,
    _insert_flag,
    _leg,
    _reading,
    _refusal,
)
from backend.tests.integration.database.tree_profiles import CORE, FULL
from backend.tests.unit.db.test_upgrade_lock_budget import release

pytestmark = [pytest.mark.integration]

REVISION = "t2218_guardrails"
#: The core revision this one extends: one constant, so a re-point changes
#: this line.
PARENT = "t1932_experiment_coverage"
#: The core head of this tree.
CORE_HEAD = "t2213_metric_library"
MODULES_HEAD = "modules_0007_sso_client_secret"
#: 0.51.0's entry in the lock map: its start heads, the previous release's,
#: and the revisions one run of it applies.
RELEASE = release("0.51.0")
#: The modules revision 0.51.0's run also applies in a full tree, and the
#: column it adds to a module table.
SSO_SECRET_REVISION = "modules_0007_sso_client_secret"
SSO_TABLE = "sso_configs"
SSO_SECRET_COLUMN = "client_secret_ciphertext"

PARENT_ROWS = {CORE: {PARENT}, FULL: {PARENT, MODULES_HEAD}}
ROWS = {CORE: {CORE_HEAD}, FULL: {CORE_HEAD, MODULES_HEAD}}
#: Where every downgrade leg starts: this revision's own rows, whatever later
#: revision the tree's head is.
REVISION_ROWS = {CORE: {REVISION}, FULL: {REVISION, MODULES_HEAD}}

TABLE = "guardrails"
METRICS = "metrics"
SCHEDULES = "rollout_schedules"
METRIC_FOREIGN_KEY = "guardrails_metric_id_fkey"
SCHEDULE_FOREIGN_KEY = "guardrails_rollout_schedule_id_fkey"
METRIC_UNIQUE = "uq_guardrails_metric_id"
ONE_PARENT_CHECK = "check_guardrail_one_parent"
SCHEDULE_INDEX = "ix_guardrails_rollout_schedule_id"

#: The table, written out: each column's (``format_type``, NOT NULL,
#: ``pg_get_expr`` of its default), in order.
EXPECTED_COLUMNS = [
    ("metric_id", "uuid", False, None),
    ("rollout_schedule_id", "uuid", False, None),
    ("name", "character varying(100)", False, None),
    ("event_name", "character varying(100)", False, None),
    ("metric_type", "character varying(20)", False, None),
    ("lower_is_better", "boolean", False, None),
    ("max_harm_percent", "double precision", True, None),
    ("action", "character varying(20)", True, "'alert'::character varying"),
    ("min_users", "integer", True, "1000"),
    ("state", "character varying(20)", True, "'not_measured'::character varying"),
    (
        "reason",
        "character varying(32)",
        False,
        "'not_checked_yet'::character varying",
    ),
    ("checked_at", "timestamp with time zone", False, None),
    ("measured_stage_id", "uuid", False, None),
    ("reading", "jsonb", False, None),
    ("alerted", "character varying(64)", False, None),
    ("acted_at", "timestamp with time zone", False, None),
    ("action_result", "character varying(32)", False, None),
    ("id", "uuid", True, None),
    ("created_at", "timestamp without time zone", True, None),
    ("updated_at", "timestamp without time zone", True, None),
]
#: Its constraints, by name, kind and SQL: the key, the unique constraint, the
#: one check and the two cascading foreign keys.
EXPECTED_CONSTRAINTS = {
    ("guardrails_pkey", "p", "PRIMARY KEY (id)"),
    (METRIC_UNIQUE, "u", "UNIQUE (metric_id)"),
    (
        ONE_PARENT_CHECK,
        "c",
        "CHECK (((metric_id IS NULL) <> (rollout_schedule_id IS NULL)))",
    ),
    (
        METRIC_FOREIGN_KEY,
        "f",
        "FOREIGN KEY (metric_id) REFERENCES <schema>.metrics(id) ON DELETE CASCADE",
    ),
    (
        SCHEDULE_FOREIGN_KEY,
        "f",
        "FOREIGN KEY (rollout_schedule_id) REFERENCES <schema>.rollout_schedules(id) "
        "ON DELETE CASCADE",
    ),
}
#: Its indexes, as ``pg_indexes.indexdef`` prints them.
EXPECTED_INDEXES = {
    "CREATE UNIQUE INDEX guardrails_pkey ON <schema>.guardrails USING btree (id)",
    f"CREATE UNIQUE INDEX {METRIC_UNIQUE} ON <schema>.guardrails "
    "USING btree (metric_id)",
    "CREATE INDEX ix_<schema>_guardrails_created_at ON <schema>.guardrails "
    "USING btree (created_at)",
    f"CREATE INDEX {SCHEDULE_INDEX} ON <schema>.guardrails "
    "USING btree (rollout_schedule_id)",
}
EXPECTED = (EXPECTED_COLUMNS, EXPECTED_CONSTRAINTS, EXPECTED_INDEXES)

#: What the revision locks among the tables that exist before it runs, written
#: before any run: SHARE ROW EXCLUSIVE on each table a foreign key references,
#: the read of the referenced key, and on ``rollout_schedules`` the share lock
#: that validating the added foreign key takes. Nothing stronger.
DECLARED = {
    METRICS: {"AccessShareLock", "ShareRowExclusiveLock"},
    SCHEDULES: {"AccessShareLock", "RowShareLock", "ShareRowExclusiveLock"},
}

#: The capture's own plant: a ``created_by`` column with a foreign key to
#: ``users``, added after the revision's own steps in a copy of the tree.
REFERENCES_USERS = (
    "import sqlalchemy as _sa\n"
    "from sqlalchemy.dialects import postgresql as _pg\n"
    "_op.add_column(\n"
    "    'guardrails', _sa.Column('created_by', _pg.UUID(as_uuid=True)),\n"
    "    schema=_schema,\n"
    ")\n"
    "_op.create_foreign_key(\n"
    "    'fk_lock_capture_plant', 'guardrails', 'users',\n"
    "    ['created_by'], ['id'], source_schema=_schema, referent_schema=_schema,\n"
    ")"
)

#: The full-profile case needs a ``modules/`` directory; the core one builds
#: its own sealed tree and runs in either checkout.
BOTH_PROFILES = [CORE, pytest.param(FULL, marks=pytest.mark.modules)]

UPGRADED = "upgraded"
BOOTSTRAPPED = "bootstrapped"

#: Where an upgrade starts: 0.51.0's start heads, where one run applies every
#: revision of 0.51.0's entry, and this revision's parent, where it runs
#: alone. While the parent is 0.51.0's core start head the two are one start.
FROM_RELEASE = "from-0.51.0-start"
FROM_PARENT = "from-parent"
STARTS = [FROM_RELEASE] + ([] if PARENT in RELEASE.start_heads else [FROM_PARENT])


@pytest.fixture
def scratch_schema(test_db):
    yield from _scratch(test_db, "guardrails")


@pytest.fixture
def reference_schema(test_db):
    yield from _scratch(test_db, "guardrailsref")


# ---------------------------------------------------------------------------
# Reading the catalog and the rows
# ---------------------------------------------------------------------------
def _definition(engine, schema: str, table: str = TABLE):
    """*table*'s columns in order, constraints and indexes, schema-neutral;
    None when there is no such table."""
    if table not in _tables(engine, schema):
        return None
    return (
        _columns(engine, schema, table),
        _constraints(engine, schema, table),
        _indexes(engine, schema, table),
    )


def _stored(engine, schema: str, table: str) -> list[str]:
    """Every row of *table*, as JSON text, sorted."""
    with engine.connect() as conn:
        return sorted(
            json.dumps(row, sort_keys=True, default=str)
            for row in conn.execute(
                text(f'SELECT to_jsonb(t) FROM "{schema}".{table} t')
            ).scalars()
        )


def _guardrails(engine, schema: str) -> dict[str, str]:
    """``id -> the whole row as JSON text`` for every guardrail."""
    with engine.connect() as conn:
        rows = conn.execute(
            text(f'SELECT id::text, to_jsonb(g) FROM "{schema}".{TABLE} g')
        ).all()
    return {guardrail: json.dumps(row, sort_keys=True) for guardrail, row in rows}


#: The column of ``metrics`` that ``t2213_metric_library`` (#2213) adds, after
#: this revision, in the same 0.51.0 run.
LATER_METRICS_COLUMN = "library_metric_id"


def _parents(engine, schema: str, apart_from: str = "") -> tuple:
    """What the guardrails hang from, unchanged by this revision. *apart_from*
    names one column of ``metrics`` to leave out: of the table's definition
    and of every row."""
    metrics = _definition(engine, schema, METRICS)
    rows = _stored(engine, schema, METRICS)
    if apart_from:
        columns, constraints, indexes = metrics
        metrics = (
            [column for column in columns if column[0] != apart_from],
            constraints,
            indexes,
        )
        rows = sorted(
            json.dumps(
                {k: v for k, v in json.loads(row).items() if k != apart_from},
                sort_keys=True,
                default=str,
            )
            for row in rows
        )
    return (
        metrics,
        _definition(engine, schema, SCHEDULES),
        rows,
        _stored(engine, schema, SCHEDULES),
    )


def _report(profile, label, engine, schema) -> None:
    print(f"[{profile}] {label}: alembic_version={sorted(_rows(engine, schema))}")
    found = _definition(engine, schema)
    if found is None:
        print(f"[{profile}] {label}: {TABLE} absent")
        return
    columns, constraints, indexes = found
    for column in columns:
        print(f"[{profile}] {label}: column {column}")
    for constraint in sorted(constraints):
        print(f"[{profile}] {label}: constraint {constraint}")
    for index in sorted(indexes):
        print(f"[{profile}] {label}: index {index}")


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


def _ok(result) -> None:
    assert result.returncode == 0, result.stderr[-3000:]


# ---------------------------------------------------------------------------
# Building the databases and their rows
# ---------------------------------------------------------------------------
def _bootstrapped(profile, schema, tmp_path):
    tree = tree_profiles.tree_for(profile, tmp_path)
    _ok(tree_profiles.bootstrap_schema(tree, schema))
    return tree


def _without_the_table(engine, schema: str) -> None:
    with engine.begin() as conn:
        # IF EXISTS: a plant that removes the model leaves create_all without
        # it, and the test must reach the assertion that says so.
        conn.execute(text(f'DROP TABLE IF EXISTS "{schema}".{TABLE}'))


def _start_rows(profile: str, start: str) -> set:
    if start == FROM_PARENT:
        return PARENT_ROWS[profile]
    if profile == CORE:
        return {h for h in RELEASE.start_heads if not h.startswith("modules_")}
    return set(RELEASE.start_heads)


def _has_sso_secret_column(engine, schema: str) -> bool:
    """Whether ``sso_configs`` has ``modules_0007_sso_client_secret``'s column."""
    return any(
        row[0] == SSO_SECRET_COLUMN for row in _columns(engine, schema, SSO_TABLE)
    )


def _to_start(engine, profile, schema, start) -> None:
    """Turn a bootstrapped *schema* into what *start* left."""
    if start == FROM_RELEASE:
        # 0.51.0's run applies these; each one's objects must go here.
        assert set(RELEASE.declared) == {
            REVISION,
            "t2217_alert_hooks",
            "t2213_metric_library",
            SSO_SECRET_REVISION,
        }, (
            f"0.51.0's run now applies {sorted(RELEASE.declared)}: drop what "
            "each of them adds, here, before the start is stamped"
        )
        # ``t2217_alert_hooks``' table (#2217), which the same run adds.
        with engine.begin() as conn:
            conn.execute(text(f'DROP TABLE IF EXISTS "{schema}".alert_hooks'))
        assert _definition(engine, schema, "alert_hooks") is None
        # ``t2213_metric_library``'s column and table (#2213), which the same
        # run adds last.
        with engine.begin() as conn:
            conn.execute(
                text(
                    f'ALTER TABLE "{schema}".{METRICS} '
                    f"DROP COLUMN IF EXISTS {LATER_METRICS_COLUMN}"
                )
            )
            conn.execute(text(f'DROP TABLE IF EXISTS "{schema}".library_metrics'))
        assert _definition(engine, schema, "library_metrics") is None
        assert LATER_METRICS_COLUMN not in {
            column[0] for column in _columns(engine, schema, METRICS)
        }
        if profile == FULL:
            # A core tree has neither the modules revision nor its table.
            with engine.begin() as conn:
                conn.execute(
                    text(
                        f'ALTER TABLE "{schema}".{SSO_TABLE} '
                        f"DROP COLUMN IF EXISTS {SSO_SECRET_COLUMN}"
                    )
                )
            assert not _has_sso_secret_column(engine, schema)
    _without_the_table(engine, schema)
    _stamp(engine, schema, _start_rows(profile, start))
    assert _definition(engine, schema) is None


def _to_parent(engine, profile, schema) -> None:
    """A bootstrapped *schema* turned into what this revision's parent left."""
    _without_the_table(engine, schema)
    _stamp(engine, schema, PARENT_ROWS[profile])
    assert _definition(engine, schema) is None


def _starting(test_db, profile, schema, tmp_path, start):
    """A schema at *start*, and the tree to upgrade it with."""
    tree = _bootstrapped(profile, schema, tmp_path)
    _to_start(test_db, profile, schema, start)
    return tree


def _at_this_revision(test_db, profile, schema, tmp_path):
    """A schema whose ``alembic_version`` is this revision's, named: a
    downgrade from here runs this revision's downgrade first."""
    tree = _bootstrapped(profile, schema, tmp_path)
    _stamp(test_db, schema, REVISION_ROWS[profile])
    assert _definition(test_db, schema) == EXPECTED
    return tree


def _upgrade(tree, schema: str):
    return tree_profiles.alembic(tree, schema, "upgrade", "heads")


def _at_head(test_db, profile, built_by, schema, tmp_path):
    if built_by == UPGRADED:
        tree = _starting(test_db, profile, schema, tmp_path, FROM_RELEASE)
        _ok(_upgrade(tree, schema))
        return tree
    return _bootstrapped(profile, schema, tmp_path)


def _insert_experiment(engine, schema: str, status: str = "DRAFT") -> dict:
    """An experiment with two metrics, written with SQL; ``{metric name: id}``
    and its id under ``"experiment"``."""
    experiment_id = str(uuid.uuid4())
    suffix = experiment_id[:8]
    metrics = {"Purchase": str(uuid.uuid4()), "Signup": str(uuid.uuid4())}
    with engine.begin() as conn:
        conn.execute(
            text(
                f'INSERT INTO "{schema}".experiments (id, name, key, status, '
                "experiment_type, optimization_type, sequential_testing_enabled, "
                "bayesian_enabled, created_at, updated_at) VALUES (:id, :name, "
                ":key, :status, 'A_B', 'fixed', false, false, now(), now())"
            ),
            {
                "id": experiment_id,
                "name": f"Guardrails {suffix}",
                "key": f"guardrails-{suffix}",
                "status": status,
            },
        )
        for name, metric_id in metrics.items():
            conn.execute(
                text(
                    f'INSERT INTO "{schema}".{METRICS} (id, experiment_id, name, '
                    "event_name, metric_type, created_at, updated_at) VALUES "
                    "(:id, :e, :name, :event, 'CONVERSION', now(), now())"
                ),
                {
                    "id": metric_id,
                    "e": experiment_id,
                    "name": name,
                    "event": f"{name.lower()}_{suffix}",
                },
            )
    return {"experiment": experiment_id, **metrics}


def _insert_schedule(engine, schema: str, flag_id: str, status) -> str:
    """A rollout schedule of *flag_id*, written through the model."""
    with _session(engine, schema) as db:
        schedule = RolloutSchedule(
            name=f"Schedule {uuid.uuid4().hex[:6]}",
            feature_flag_id=flag_id,
            status=status,
        )
        db.add(schedule)
        db.commit()
        return str(schedule.id)


def _insert_guardrail(engine, schema: str, **columns) -> str:
    """One guardrail naming only what has no default, plus *columns*."""
    values = {"id": str(uuid.uuid4()), "max_harm_percent": 2.0, **columns}
    names = ", ".join([*values, "created_at", "updated_at"])
    placeholders = ", ".join([*(f":{c}" for c in values), "now()", "now()"])
    with engine.begin() as conn:
        conn.execute(
            text(f'INSERT INTO "{schema}".{TABLE} ({names}) VALUES ({placeholders})'),
            values,
        )
    return values["id"]


def _seed_parents(engine, schema: str) -> dict:
    """A draft experiment with its metrics, a flag and a schedule: rows of
    both tables the revision locks."""
    experiment = _insert_experiment(engine, schema)
    flag_id = _insert_flag(engine, schema, f"guarded-{uuid.uuid4().hex[:8]}")
    schedule_id = _insert_schedule(engine, schema, flag_id, RolloutScheduleStatus.DRAFT)
    return {"experiment": experiment, "flag": flag_id, "schedule": schedule_id}


# ---------------------------------------------------------------------------
# 1-3. The upgrade, the written-out table and its constraints
# ---------------------------------------------------------------------------
@pytest.mark.regression
@pytest.mark.parametrize("start", STARTS)
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_an_earlier_database_gains_the_table_and_no_data(
    profile, start, test_db, scratch_schema, tmp_path
):
    tree = _starting(test_db, profile, scratch_schema, tmp_path, start)
    _seed_parents(test_db, scratch_schema)
    before = _parents(test_db, scratch_schema)
    _report(profile, f"{start}, before", test_db, scratch_schema)
    # 0.51.0's start has neither table of its run: the upgrade below creates
    # ``alert_hooks`` (#2217) too, rather than finding it built.
    later = start == FROM_RELEASE
    if later:
        assert _definition(test_db, scratch_schema, "alert_hooks") is None

    upgrade = _upgrade(tree, scratch_schema)
    _ok(upgrade)
    if later:
        assert _definition(test_db, scratch_schema, "alert_hooks") is not None
    print(f"[{profile}/{start}] upgrade stderr tail:\n{upgrade.stderr[-1500:]}")
    _report(profile, f"{start}, after upgrade heads", test_db, scratch_schema)
    assert f"Running upgrade {PARENT} -> {REVISION}" in upgrade.stderr
    assert _rows(test_db, scratch_schema) == ROWS[profile]
    if profile == FULL:
        # The run's modules revision adds it back where the start dropped it.
        assert _has_sso_secret_column(test_db, scratch_schema)
    assert _definition(test_db, scratch_schema) == EXPECTED
    assert _guardrails(test_db, scratch_schema) == {}
    if later:
        # From 0.51.0's start the same run goes on to add
        # ``metrics.library_metric_id`` (#2213): that column, NULL on every
        # row, is the only difference.
        assert LATER_METRICS_COLUMN in {
            column[0] for column in _columns(test_db, scratch_schema, METRICS)
        }
        with test_db.connect() as conn:
            linked = conn.execute(
                text(
                    f'SELECT count(*) FROM "{scratch_schema}".{METRICS} '
                    f"WHERE {LATER_METRICS_COLUMN} IS NOT NULL"
                )
            ).scalar()
        assert linked == 0
        apart = _parents(test_db, scratch_schema, apart_from=LATER_METRICS_COLUMN)
        assert apart == before
    else:
        assert _parents(test_db, scratch_schema) == before

    generated = tree_profiles.autogenerate(
        tree, scratch_schema, tmp_path, head=tree_profiles.CORE_HEAD
    )
    print(f"[{profile}/{start}] autogenerate: {generated.operations}")
    assert generated.body is not None, generated.describe()
    assert generated.operations == [], generated.describe()


@pytest.mark.regression
@pytest.mark.parametrize("start", STARTS)
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_an_upgraded_and_a_bootstrapped_database_both_have_exactly_this_table(
    profile, start, test_db, scratch_schema, reference_schema, tmp_path
):
    """The written-out table, not one copy compared with another: a change
    made the same way to the model and the revision (a constraint left
    unnamed, a column's type changed) passes a comparison of the two and fails
    here. A change to the model alone (a default, the check) fails the
    comparison of the two, which autogenerate does not make."""
    tree = _starting(test_db, profile, scratch_schema, tmp_path, start)
    _ok(_upgrade(tree, scratch_schema))
    _bootstrapped(profile, reference_schema, tmp_path / "reference")

    upgraded = _definition(test_db, scratch_schema)
    bootstrapped = _definition(test_db, reference_schema)
    print(f"[{profile}/{start}] upgraded:     {upgraded}")
    print(f"[{profile}/{start}] bootstrapped: {bootstrapped}")
    assert upgraded == bootstrapped
    assert bootstrapped == EXPECTED
    assert upgraded == EXPECTED


@pytest.mark.regression
@pytest.mark.parametrize("built_by", [UPGRADED, BOOTSTRAPPED])
def test_the_defaults_and_the_constraints_hold(
    built_by, test_db, scratch_schema, tmp_path
):
    """A row naming its parent and its threshold gets every default. Exactly
    one parent: both or neither is refused by the one check; one guardrail per
    metric; each foreign key refuses a parent that does not exist."""
    _at_head(test_db, CORE, built_by, scratch_schema, tmp_path)
    parents = _seed_parents(test_db, scratch_schema)
    metric = parents["experiment"]["Purchase"]
    schedule = parents["schedule"]

    on_metric = _insert_guardrail(test_db, scratch_schema, metric_id=metric)
    _insert_guardrail(test_db, scratch_schema, rollout_schedule_id=schedule)
    _insert_guardrail(test_db, scratch_schema, rollout_schedule_id=schedule)
    with test_db.connect() as conn:
        row = (
            conn.execute(
                text(
                    "SELECT action, min_users, state, reason, name, event_name, "
                    "metric_type, lower_is_better, checked_at, measured_stage_id, "
                    "reading, alerted, acted_at, action_result "
                    f'FROM "{scratch_schema}".{TABLE} WHERE id = :id'
                ),
                {"id": on_metric},
            )
            .mappings()
            .one()
        )
    assert dict(row) == {
        "action": "alert",
        "min_users": 1000,
        "state": "not_measured",
        "reason": "not_checked_yet",
        "name": None,
        "event_name": None,
        "metric_type": None,
        "lower_is_better": None,
        "checked_at": None,
        "measured_stage_id": None,
        "reading": None,
        "alerted": None,
        "acted_at": None,
        "action_result": None,
    }

    refused = {
        "both parents": (
            {
                "metric_id": parents["experiment"]["Signup"],
                "rollout_schedule_id": schedule,
            },
            ONE_PARENT_CHECK,
        ),
        "no parent": ({}, ONE_PARENT_CHECK),
        "a second guardrail on a metric": ({"metric_id": metric}, METRIC_UNIQUE),
        "a metric that does not exist": (
            {"metric_id": str(uuid.uuid4())},
            METRIC_FOREIGN_KEY,
        ),
        "a schedule that does not exist": (
            {"rollout_schedule_id": str(uuid.uuid4())},
            SCHEDULE_FOREIGN_KEY,
        ),
        "no threshold": (
            {"metric_id": parents["experiment"]["Signup"], "max_harm_percent": None},
            "max_harm_percent",
        ),
    }
    for label, (columns, named) in refused.items():
        with pytest.raises(IntegrityError) as raised:
            _insert_guardrail(test_db, scratch_schema, **columns)
        assert named in str(raised.value), label
        print(f"refused: {label}")
    assert len(_guardrails(test_db, scratch_schema)) == 3


# ---------------------------------------------------------------------------
# 4. The statements each direction runs
# ---------------------------------------------------------------------------
SET = "SET LOCAL lock_timeout = '500ms'"
RESET = "SET LOCAL lock_timeout TO DEFAULT"


def _added(schema: str) -> list[str]:
    qualified = f"{schema}.{TABLE}"
    return [
        SET,
        f"CREATE TABLE {qualified} ( metric_id UUID, rollout_schedule_id UUID, "
        "name VARCHAR(100), event_name VARCHAR(100), metric_type VARCHAR(20), "
        "lower_is_better BOOLEAN, max_harm_percent FLOAT NOT NULL, "
        "action VARCHAR(20) DEFAULT 'alert' NOT NULL, "
        "min_users INTEGER DEFAULT 1000 NOT NULL, "
        "state VARCHAR(20) DEFAULT 'not_measured' NOT NULL, "
        "reason VARCHAR(32) DEFAULT 'not_checked_yet', "
        "checked_at TIMESTAMP WITH TIME ZONE, measured_stage_id UUID, "
        "reading JSONB, alerted VARCHAR(64), acted_at TIMESTAMP WITH TIME ZONE, "
        "action_result VARCHAR(32), id UUID NOT NULL, "
        "created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, "
        "updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, PRIMARY KEY (id), "
        f"CONSTRAINT {METRIC_FOREIGN_KEY} FOREIGN KEY(metric_id) REFERENCES "
        f"{schema}.{METRICS} (id) ON DELETE CASCADE, "
        f"CONSTRAINT {METRIC_UNIQUE} UNIQUE (metric_id), "
        f"CONSTRAINT {ONE_PARENT_CHECK} CHECK ((metric_id IS NULL) <> "
        "(rollout_schedule_id IS NULL)) )",
        f"CREATE INDEX ix_{schema}_{TABLE}_created_at ON {qualified} (created_at)",
        f"CREATE INDEX {SCHEDULE_INDEX} ON {qualified} (rollout_schedule_id)",
        RESET,
        SET,
        f"ALTER TABLE {qualified} ADD CONSTRAINT {SCHEDULE_FOREIGN_KEY} "
        f"FOREIGN KEY(rollout_schedule_id) REFERENCES {schema}.{SCHEDULES} (id) "
        "ON DELETE CASCADE",
        RESET,
    ]


@pytest.mark.regression
@pytest.mark.parametrize("start", STARTS)
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_the_upgrade_runs_exactly_its_statements(
    profile, start, test_db, scratch_schema, tmp_path
):
    """The table block, its one foreign key to ``metrics``, then the foreign
    key to ``rollout_schedules``, each straight between its bound and the
    reset, and no data step. Nothing runs between a ``SET`` and its block's
    first statement, a read included: the catalog is read before either bound
    is set."""
    tree = _starting(test_db, profile, scratch_schema, tmp_path, start)
    captured = _captured(tree, scratch_schema, tmp_path, "upgrade", REVISION)
    for statement in captured:
        print(f"[{profile}/{start}] captured: {statement[:300]}")
    # The start's own modules row: an upgrade to this revision moves the core
    # row only.
    assert _rows(test_db, scratch_schema) == (
        _start_rows(profile, start) - {PARENT} | {REVISION}
    )
    remaining = _set_aside(captured)
    added = _added(scratch_schema)
    for statement in remaining:
        verb = statement.split(" ", 1)[0].upper()
        assert verb not in {"INSERT", "UPDATE", "DELETE"}, f"a data step: {statement}"
        # A word, so ``min_users`` is not ``users``.
        assert not re.search(r"\busers\b", statement), (
            f"statement touches users: {statement}"
        )
    creates = [s for s in remaining if s.startswith(f"CREATE TABLE {scratch_schema}.")]
    assert [s.count("REFERENCES") for s in creates] == [1], creates
    assert remaining[-len(added) :] == added, remaining
    if PARENT in _start_rows(profile, start):
        assert remaining == added, remaining
    # Adjacent among everything captured, not only among what is left.
    first = captured.index(added[1])
    assert captured[first - 1 : first + 4] == added[:5]
    alter = captured.index(added[6])
    assert captured[alter - 1 : alter + 2] == added[5:]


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
        f"ALTER TABLE {scratch_schema}.{TABLE} DROP CONSTRAINT {SCHEDULE_FOREIGN_KEY}",
        RESET,
        SET,
        f"DROP TABLE {scratch_schema}.{TABLE}",
        RESET,
    ]


# ---------------------------------------------------------------------------
# 5-6. What the run holds before it commits
# ---------------------------------------------------------------------------
def _held_at_parent(test_db, profile, schema: str, tmp_path):
    """A pausing copy of the tree, and *schema* at this revision's parent, with
    rows in both tables the revision locks."""
    tree = lock_capture.pausing_tree(profile, tmp_path)
    _ok(tree_profiles.bootstrap_schema(tree, schema))
    parents = _seed_parents(test_db, schema)
    _to_parent(test_db, profile, schema)
    return tree, parents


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
def test_the_upgrade_holds_exactly_metrics_and_rollout_schedules_in_share_row_exclusive(
    profile, test_db, scratch_schema, tmp_path
):
    """Run alone from its parent, held before its commit: among the tables
    other sessions can see, exactly ``metrics`` and ``rollout_schedules``, each
    with SHARE ROW EXCLUSIVE and nothing stronger, and alembic's own two modes
    on ``alembic_version``. The new table's locks are on relations no other
    session can see yet: a schema the run skipped would show none."""
    tree, _ = _held_at_parent(test_db, profile, scratch_schema, tmp_path)

    found = _captured_locks(test_db, tree, scratch_schema)

    lock_capture.assert_locks(found, DECLARED)
    assert found.locks == {
        "alembic_version": {"AccessShareLock", "RowExclusiveLock"},
        METRICS: {"AccessShareLock", "ShareRowExclusiveLock"},
        SCHEDULES: {"AccessShareLock", "RowShareLock", "ShareRowExclusiveLock"},
    }
    assert found.unseen > 0, "the new table's own locks were not seen at all"
    assert _rows(test_db, scratch_schema) == REVISION_ROWS[profile]


@pytest.mark.regression
def test_a_foreign_key_to_users_would_be_caught(test_db, scratch_schema, tmp_path):
    """The capture's own plant: the same revision with a foreign key to
    ``users`` locks that table, and the comparison fails naming it."""
    tree, _ = _held_at_parent(test_db, CORE, scratch_schema, tmp_path)
    lock_capture.plant_after_upgrade(tree, REVISION, REFERENCES_USERS)

    found = _captured_locks(test_db, tree, scratch_schema)

    assert "users" in found.locks
    with pytest.raises(AssertionError, match=r"users: \{.*\}.* != declared"):
        lock_capture.assert_locks(found, DECLARED)


#: What another session does while the run is held, and whether it goes on or
#: waits; each runs with its own 300 ms ``lock_timeout``, so "waits" is a lock
#: timeout (55P03) and never a hung test.
PROBES = {
    "read metrics": (f'SELECT count(*) FROM "{{s}}".{METRICS}', "went on"),
    "update metrics": (f'UPDATE "{{s}}".{METRICS} SET name = name', "waited"),
    "insert into metrics": (
        f'INSERT INTO "{{s}}".{METRICS} SELECT * FROM "{{s}}".{METRICS} WHERE false',
        "waited",
    ),
    "delete from metrics": (
        f'DELETE FROM "{{s}}".{METRICS} WHERE false',
        "waited",
    ),
    "read schedules": (f'SELECT count(*) FROM "{{s}}".{SCHEDULES}', "went on"),
    "lock schedule rows": (
        f'SELECT id FROM "{{s}}".{SCHEDULES} FOR UPDATE',
        "went on",
    ),
    "update schedules": (f'UPDATE "{{s}}".{SCHEDULES} SET name = name', "waited"),
    "delete from schedules": (
        f'DELETE FROM "{{s}}".{SCHEDULES} WHERE false',
        "waited",
    ),
}


def _probe(engine, statement: str) -> str:
    with engine.connect() as conn:
        transaction = conn.begin()
        try:
            conn.execute(text("SET LOCAL lock_timeout = '300ms'"))
            conn.execute(text(statement))
            return "went on"
        except OperationalError as exc:
            code = getattr(exc.orig, "pgcode", None)
            return "waited" if code == "55P03" else f"failed with {code}"
        finally:
            transaction.rollback()


@pytest.mark.regression
def test_while_the_run_is_held_reads_go_on_and_writes_wait_until_it_commits(
    test_db, scratch_schema, tmp_path
):
    """The run takes SHARE ROW EXCLUSIVE on both tables and holds it to its
    commit: a read of either, and a row lock on a schedule, go on; an insert,
    an update or a delete of either waits. A writer of each table queued
    while the run is held goes through once it commits."""
    tree, _ = _held_at_parent(test_db, CORE, scratch_schema, tmp_path)
    writers = {
        METRICS: f'UPDATE "{scratch_schema}".{METRICS} SET name = name',
        SCHEDULES: f'UPDATE "{scratch_schema}".{SCHEDULES} SET name = name',
    }
    sessions = {table: test_db.connect() for table in writers}
    outcome: dict = {}
    try:
        pids = {}
        for table, session in sessions.items():
            session.begin()
            session.execute(text("SET LOCAL statement_timeout = '60s'"))
            pids[table] = session.execute(text("SELECT pg_backend_pid()")).scalar()

        def write(table: str) -> None:
            try:
                sessions[table].execute(text(writers[table]))
                outcome[table] = "written"
            except Exception as exc:  # reported by the assertion below
                outcome[table] = repr(exc)

        threads = {t: threading.Thread(target=write, args=(t,)) for t in writers}
        with lock_capture.held_before_commit(
            tree, scratch_schema, "upgrade", REVISION
        ) as held:
            lock_capture.capture(test_db, held, scratch_schema)
            probed = {
                label: _probe(test_db, statement.format(s=scratch_schema))
                for label, (statement, _) in PROBES.items()
            }
            for thread in threads.values():
                thread.start()
            waited_for = {t: until_the_pid_waits(test_db, pids[t]) for t in writers}
            still_waiting = {t: thread.is_alive() for t, thread in threads.items()}
        for thread in threads.values():
            thread.join(timeout=PROCESS_SECONDS)
    finally:
        for session in sessions.values():
            session.rollback()
            session.close()
    print(f"while held: {probed}; writers waited for {waited_for}")
    assert held.process.returncode == 0, held.output()[-3000:]
    assert probed == {label: expected for label, (_, expected) in PROBES.items()}
    assert waited_for == {t: f"{scratch_schema}.{t}" for t in writers}
    assert still_waiting == dict.fromkeys(writers, True)
    assert outcome == dict.fromkeys(writers, "written"), outcome
    assert _rows(test_db, scratch_schema) == REVISION_ROWS[CORE]


# ---------------------------------------------------------------------------
# 7. The waits
# ---------------------------------------------------------------------------
def _writer(schema: str, table: str) -> str:
    """An uncommitted write: what a draft's metrics PUT, or the rollout
    scheduler, holds while it runs."""
    return f'UPDATE "{schema}".{table} SET name = name'


def _analyzer(schema: str, table: str) -> str:
    """An uncommitted ANALYZE: it holds SHARE UPDATE EXCLUSIVE on the table
    until the transaction ends, as VACUUM and autovacuum do while they run."""
    return f'ANALYZE "{schema}".{table}'


HOLDERS = {"writing": _writer, "analyzing": _analyzer}


def _nothing_applied(test_db, schema: str, start: str) -> None:
    """The schema is what it was at *start*: no revision of the run stayed."""
    assert _rows(test_db, schema) == _start_rows(CORE, start)
    assert _definition(test_db, schema) is None


def _refused(stderr: str) -> str:
    """The refusal the run ended with. A run that ended on any other error
    (a lock timeout or a deadlock left unmapped, a statement timeout) fails
    here with its output, rather than on an empty search."""
    assert "RuntimeError: " in stderr, f"no refusal; the run ended:\n{stderr[-3000:]}"
    return _refusal(stderr)


@pytest.mark.regression
@pytest.mark.parametrize("holder", sorted(HOLDERS))
@pytest.mark.parametrize("table", [METRICS, SCHEDULES])
def test_a_session_writing_or_analyzing_a_table_ends_the_upgrade_with_its_refusal(
    table, holder, test_db, scratch_schema, tmp_path
):
    """Each foreign key takes SHARE ROW EXCLUSIVE on the table it references,
    which waits behind an uncommitted write, an ANALYZE or a vacuum of that
    table. The block's 500 ms bound ends the wait (SQLSTATE 55P03) with the
    refusal naming that table, and nothing is applied: no table, no revision
    of the run; once the session is gone, the same command runs through.
    Without the block's ``SET`` only the leg's own ``statement_timeout`` ends
    it (57014), and this fails."""
    tree = _starting(test_db, CORE, scratch_schema, tmp_path, FROM_RELEASE)
    _seed_parents(test_db, scratch_schema)
    expected = _load_revision(scratch_schema)._lock_refusal(table)
    with _holding(test_db, HOLDERS[holder](scratch_schema, table)):
        upgrade = _leg(tree, scratch_schema, "upgrade", REVISION)
    print(f"[{table}/{holder}] upgrade stderr tail:\n{upgrade.stderr[-1500:]}")
    assert upgrade.returncode != 0
    assert _refused(upgrade.stderr) == expected
    assert f"{scratch_schema}.{table} " in expected and "500ms" in expected
    assert "statement timeout" not in upgrade.stderr
    _nothing_applied(test_db, scratch_schema, FROM_RELEASE)
    again = _leg(tree, scratch_schema, "upgrade", REVISION)
    _ok(again)
    assert _rows(test_db, scratch_schema) == REVISION_ROWS[CORE]
    assert _definition(test_db, scratch_schema) == EXPECTED


#: The tables the SDK routes read or write, and ``users``, each in the mode a
#: request in flight holds it, with a read of ``metrics`` and a row lock on a
#: schedule: none of them stops the run.
READERS = {
    "events": "ROW EXCLUSIVE",
    "assignments": "ROW EXCLUSIVE",
    "holdout_population": "ROW EXCLUSIVE",
    "event_dedup_keys": "ROW EXCLUSIVE",
    "sdk_evaluation_flag_counts": "ROW EXCLUSIVE",
    "error_logs": "ROW EXCLUSIVE",
    "identity_aliases": "ROW EXCLUSIVE",
    "api_keys": "ROW EXCLUSIVE",
    "feature_flags": "ROW EXCLUSIVE",
    "users": "ROW EXCLUSIVE",
    "experiments": "ROW EXCLUSIVE",
    METRICS: "ACCESS SHARE",
    SCHEDULES: "ROW SHARE",
}


@pytest.mark.regression
def test_the_upgrade_commits_beside_readers_of_both_tables_and_the_sdk_tables(
    test_db, scratch_schema, tmp_path
):
    """A results request reads ``metrics``; an SDK request writes the tables
    it records into and reads ``api_keys`` and ``feature_flags``; a session
    locks a schedule's row. None conflicts with what the run takes."""
    tree = _starting(test_db, CORE, scratch_schema, tmp_path, FROM_RELEASE)
    parents = _seed_parents(test_db, scratch_schema)
    statements = [
        f'LOCK TABLE "{scratch_schema}".{table} IN {mode} MODE'
        for table, mode in READERS.items()
    ]
    statements.append(_reading(scratch_schema, METRICS))
    statements.append(
        f'SELECT id FROM "{scratch_schema}".{SCHEDULES} WHERE id = :s FOR UPDATE'
    )
    with _holding(test_db, *statements, params={"s": parents["schedule"]}):
        upgrade = _leg(tree, scratch_schema, "upgrade", REVISION)
    assert upgrade.returncode == 0, upgrade.stderr[-3000:]
    assert "55P03" not in upgrade.stderr and "lock timeout" not in upgrade.stderr
    assert _rows(test_db, scratch_schema) == REVISION_ROWS[CORE]
    assert _definition(test_db, scratch_schema) == EXPECTED


#: The migration session's own deadlock check, in the leg that meets one: below
#: the 500 ms bound, so the deadlock is found before the bound ends the wait,
#: and long enough for the other session to be waiting by then.
DEADLOCK_OPTIONS = "-c statement_timeout=10s -c deadlock_timeout=300ms"


def _lock_on(schema: str, table: str, mode: str):
    def wanted(request: tuple) -> bool:
        return request[1:] == (mode, f"{schema}.{table}")

    return wanted


@pytest.mark.regression
def test_a_deadlock_ends_the_upgrade_with_the_refusal_and_applies_nothing(
    test_db, scratch_schema, tmp_path
):
    """The run has read ``alembic_version`` and waits for ``metrics``. A
    session that wrote to the metrics and then wants ``alembic_version`` to
    itself waits for the run, and the run for it: PostgreSQL ends the run with
    40P01, and it refuses with the same text as a lock timeout, applying
    nothing; the session's lock is then granted. A lock timeout gives the
    same text, so this counts the deadlocks."""
    tree = _starting(test_db, CORE, scratch_schema, tmp_path, FROM_RELEASE)
    _seed_parents(test_db, scratch_schema)
    expected = _load_revision(scratch_schema)._lock_refusal(METRICS)
    before = _deadlocks(test_db)
    outcome: dict = {}
    with test_db.connect() as session:
        transaction = session.begin()
        session.execute(text("SET LOCAL statement_timeout = '60s'"))
        session.execute(text("SET LOCAL deadlock_timeout = '30s'"))
        pid = session.execute(text("SELECT pg_backend_pid()")).scalar()
        session.execute(text(_writer(scratch_schema, METRICS)))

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
                test_db,
                process,
                name,
                _lock_on(scratch_schema, METRICS, "ShareRowExclusiveLock"),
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
    assert _refused(stderr) == expected
    assert "statement timeout" not in stderr
    assert outcome == {"locked": True}, outcome
    _counted_a_deadlock(test_db, before)
    _nothing_applied(test_db, scratch_schema, FROM_RELEASE)


#: How long the version-row leg holds the row once the run waits for it: above
#: each block's 500 ms bound, so a bound left set would end the wait first.
HELD_SECONDS = 0.9


@pytest.mark.regression
def test_the_bound_is_reset_so_the_run_waits_for_a_held_version_row(
    test_db, scratch_schema, tmp_path
):
    """Each block puts ``lock_timeout`` back to the default. A session holding
    ``alembic_version``'s row makes the run's own version update wait, after
    both blocks: it waits for as long as the row is held and then commits.
    Without the reset the update ends at the last bound with a lock timeout
    no refusal names, and this fails."""
    tree = _starting(test_db, CORE, scratch_schema, tmp_path, FROM_RELEASE)
    with test_db.connect() as holder:
        transaction = holder.begin()
        holder.execute(
            text(f'SELECT * FROM "{scratch_schema}".alembic_version FOR UPDATE')
        )
        with _in_the_background(tree, scratch_schema, "upgrade", REVISION) as (
            process,
            name,
        ):
            waited = _until_waiting_for(test_db, process, name, _row_lock)
            time.sleep(HELD_SECONDS)
            transaction.rollback()
            stderr = process.communicate(timeout=PROCESS_SECONDS)[1]
    print(f"the run waited for {waited}; stderr tail:\n{stderr[-1500:]}")
    assert process.returncode == 0, stderr[-3000:]
    assert _rows(test_db, scratch_schema) == REVISION_ROWS[CORE]
    assert _definition(test_db, scratch_schema) == EXPECTED


#: Each table the downgrade waits for a lock on, and the table whose block's
#: refusal answers for it: dropping the foreign key locks ``guardrails`` and
#: ``rollout_schedules``, dropping the table locks ``guardrails`` (already
#: held by then) and ``metrics``.
DOWNGRADE_HELD = {
    TABLE: SCHEDULES,
    SCHEDULES: SCHEDULES,
    METRICS: METRICS,
}


@pytest.mark.regression
@pytest.mark.parametrize("held", sorted(DOWNGRADE_HELD))
def test_a_session_reading_a_table_the_downgrade_locks_ends_it_with_its_refusal(
    held, test_db, scratch_schema, tmp_path
):
    """Each block takes ACCESS EXCLUSIVE on ``guardrails`` and on the table it
    references, so it waits behind a request reading either. Each block's
    bound ends the wait with that block's refusal, naming both its tables,
    and nothing is changed: when the table's drop refuses, the foreign key the
    same run dropped first is back too. Once the session is gone, the same
    command runs through. Without a block's ``SET`` only the leg's own
    ``statement_timeout`` ends it."""
    tree = _at_this_revision(test_db, CORE, scratch_schema, tmp_path)
    parents = _seed_parents(test_db, scratch_schema)
    _insert_guardrail(
        test_db, scratch_schema, metric_id=parents["experiment"]["Purchase"]
    )
    _insert_guardrail(test_db, scratch_schema, rollout_schedule_id=parents["schedule"])
    before = (
        _definition(test_db, scratch_schema),
        _guardrails(test_db, scratch_schema),
    )
    expected = _load_revision(scratch_schema)._downgrade_lock_refusal(
        DOWNGRADE_HELD[held]
    )
    with _holding(test_db, _reading(scratch_schema, held)):
        down = _leg(tree, scratch_schema, "downgrade", PARENT)
    print(f"[{held}] downgrade stderr tail:\n{down.stderr[-1500:]}")
    assert down.returncode != 0
    assert _refused(down.stderr) == expected
    # The text names the table this session held, and the guardrails table.
    assert f"{scratch_schema}.{held}" in expected, expected
    assert f"{scratch_schema}.{TABLE}" in expected, expected
    assert "Refusing to upgrade" not in down.stderr
    assert "statement timeout" not in down.stderr
    assert _rows(test_db, scratch_schema) == REVISION_ROWS[CORE]
    after = (_definition(test_db, scratch_schema), _guardrails(test_db, scratch_schema))
    assert after == before
    again = _leg(tree, scratch_schema, "downgrade", PARENT)
    _ok(again)
    assert _rows(test_db, scratch_schema) == PARENT_ROWS[CORE]


# ---------------------------------------------------------------------------
# 8. The downgrade
# ---------------------------------------------------------------------------
@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_the_downgrade_drops_every_guardrail_and_nothing_of_metrics_or_schedules(
    profile, test_db, scratch_schema, tmp_path
):
    """It does not refuse while guardrails are stored: they go with the
    table. Every metric and schedule stays, with every constraint and index;
    every other table is what it was. An upgrade afterwards creates the table
    empty, and autogenerate is empty on that database."""
    tree = _at_this_revision(test_db, profile, scratch_schema, tmp_path)
    parents = _seed_parents(test_db, scratch_schema)
    _insert_guardrail(
        test_db, scratch_schema, metric_id=parents["experiment"]["Purchase"]
    )
    _insert_guardrail(test_db, scratch_schema, rollout_schedule_id=parents["schedule"])
    assert len(_guardrails(test_db, scratch_schema)) == 2
    tables = _tables(test_db, scratch_schema)
    kept = _parents(test_db, scratch_schema)
    _report(profile, "before the downgrade", test_db, scratch_schema)

    down = tree_profiles.alembic(tree, scratch_schema, "downgrade", PARENT)
    _ok(down)
    _report(profile, "after the downgrade", test_db, scratch_schema)
    assert f"Running downgrade {REVISION} -> {PARENT}" in down.stderr
    assert _rows(test_db, scratch_schema) == PARENT_ROWS[profile]
    assert _tables(test_db, scratch_schema) == tables - {TABLE}
    assert _parents(test_db, scratch_schema) == kept

    _ok(_upgrade(tree, scratch_schema))
    _report(profile, "after upgrade heads again", test_db, scratch_schema)
    assert _rows(test_db, scratch_schema) == ROWS[profile]
    assert _definition(test_db, scratch_schema) == EXPECTED
    assert _guardrails(test_db, scratch_schema) == {}
    assert _parents(test_db, scratch_schema) == kept
    generated = tree_profiles.autogenerate(
        tree, scratch_schema, tmp_path, head=tree_profiles.CORE_HEAD
    )
    print(f"[{profile}] autogenerate after the round trip: {generated.operations}")
    assert generated.body is not None, generated.describe()
    assert generated.operations == [], generated.describe()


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
        assert expected in done.stderr, (
            f"refusal text missing from --sql output: {argv} {done.stderr[-2000:]}"
        )
        for ddl in ("ALTER TABLE", "CREATE TABLE", "DROP TABLE", "CREATE INDEX"):
            assert ddl not in done.stdout, done.stdout[-3000:]
    assert _rows(test_db, scratch_schema) == REVISION_ROWS[CORE]
    assert _definition(test_db, scratch_schema) == EXPECTED


# ---------------------------------------------------------------------------
# 10-11. The previous release, and this one, on this schema
# ---------------------------------------------------------------------------
def _previous_release(profile: str, tmp_path) -> Path:
    """Release N-1: a copy of this tree without the revision and the model."""
    destination = tmp_path / "release-n-minus-1"
    if profile == FULL:
        tree = tree_profiles.full_tree(destination)
    else:
        tree = tree_profiles.core_tree(destination)
    without_the_guardrails(tree)
    return tree


#: A terminal colour code, which the log puts inside a constraint's name.
_COLOUR = re.compile(r"\x1b\[[0-9;]{0,16}m")


def _answered(tree, schema: str, tmp_path, requests: list) -> tuple[list, str]:
    """``[status, body, etag]`` for each request, through the tree's own
    routes, and what the process logged: every line naming a violated
    constraint (a 500 logs its database error, the constraint's name
    included), then the end of the log."""
    stem = f"client-{uuid.uuid4().hex[:6]}"
    script, sent, received = (
        tmp_path / f"{stem}{suffix}" for suffix in (".py", ".in.json", ".out.json")
    )
    script.write_text(_CLIENT, encoding="utf-8")
    sent.write_text(json.dumps(requests), encoding="utf-8")
    done = tree_profiles.run(
        tree, [str(script), str(sent), str(received)], schema, _CLIENT_ENV
    )
    output = _COLOUR.sub("", done.stdout + done.stderr)
    violations = [line for line in output.splitlines() if "violates" in line]
    logged = "\n".join([*violations[:20], output[-4000:]])
    assert done.returncode == 0, logged
    return json.loads(received.read_text(encoding="utf-8"))["answers"], logged


def _statuses(answered: list, expected: list, logged: str) -> None:
    statuses = [answer[0] for answer in answered]
    assert statuses == expected, f"{statuses} != {expected}\n{answered}\n{logged}"


def _experiment_body(suffix: str) -> dict:
    return {
        # Neither names the table, so an answer that did would be seen.
        "name": f"Checkout {suffix}",
        "key": f"checkout-{suffix}",
        "hypothesis": "the previous release keeps working on this schema",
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
            },
            {
                "name": "Signup",
                "event_name": f"signup_{suffix}",
                "metric_type": "conversion",
            },
        ],
    }


def _created(tree, schema: str, tmp_path, headers: dict, label: str) -> str:
    suffix = f"{label}-{uuid.uuid4().hex[:6]}"
    answered, logged = _answered(
        tree,
        schema,
        tmp_path,
        [["POST", "/api/v1/experiments/", headers, _experiment_body(suffix)]],
    )
    assert answered[0][0] in (200, 201), f"{answered}\n{logged}"
    return answered[0][1]["id"]


def _metric_ids(engine, schema: str, experiment_id: str) -> dict[str, str]:
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                f'SELECT name, id::text FROM "{schema}".{METRICS} '
                "WHERE experiment_id = :e"
            ),
            {"e": experiment_id},
        ).all()
    return dict(rows)


#: The draft PUT's new metrics: the same names, so each is a new row.
REPLACED_METRICS = {
    "metrics": [
        {
            "name": "Purchase",
            "event_name": "purchase_replaced",
            "metric_type": "conversion",
            "is_primary": True,
        },
        {
            "name": "Signup",
            "event_name": "signup_replaced",
            "metric_type": "conversion",
        },
    ]
}


@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_the_previous_release_reads_changes_and_deletes_what_carries_guardrails(
    profile, test_db, scratch_schema, tmp_path
):
    """It names neither the table nor the model, and the database's cascades
    keep it working: guardrails on a draft's metric, a second draft's metric,
    a running experiment's metric, a draft schedule, a kept schedule and a
    paused schedule of a second flag. It reads each experiment, schedule and
    flag; replaces the draft's metrics; deletes the second draft, the draft
    schedule and the second flag; reads the running experiment's results and
    pauses it. Each parent's guardrails are gone with it, and every other
    guardrail, metric and schedule is as it was. Without ON DELETE CASCADE the
    PUT and the deletes answer 500; with ON DELETE SET NULL the PUT answers
    500 naming the one-parent check."""
    tree = _starting(test_db, profile, scratch_schema, tmp_path, FROM_RELEASE)
    _ok(_upgrade(tree, scratch_schema))
    previous = _previous_release(profile, tmp_path)
    user = _user(test_db, scratch_schema)
    headers = {"Authorization": f"Bearer {_token(user)}"}
    experiments = {
        label: _created(previous, scratch_schema, tmp_path, headers, label)
        for label in ("draft", "deleted", "running")
    }
    running = f"/api/v1/experiments/{experiments['running']}"
    answered, logged = _answered(
        previous,
        scratch_schema,
        tmp_path,
        [["POST", f"{running}/start", headers, None]],
    )
    _statuses(answered, [200], logged)
    kept_flag = _insert_flag(test_db, scratch_schema, f"kept-{uuid.uuid4().hex[:6]}")
    deleted_flag = _insert_flag(
        test_db, scratch_schema, f"deleted-{uuid.uuid4().hex[:6]}"
    )
    schedules = {
        "deleted": _insert_schedule(
            test_db, scratch_schema, kept_flag, RolloutScheduleStatus.DRAFT
        ),
        "kept": _insert_schedule(
            test_db, scratch_schema, kept_flag, RolloutScheduleStatus.DRAFT
        ),
        "of the deleted flag": _insert_schedule(
            test_db, scratch_schema, deleted_flag, RolloutScheduleStatus.PAUSED
        ),
    }
    metrics = {
        label: _metric_ids(test_db, scratch_schema, experiment_id)
        for label, experiment_id in experiments.items()
    }
    guardrails = {
        f"{label} experiment": _insert_guardrail(
            test_db, scratch_schema, metric_id=metrics[label]["Purchase"]
        )
        for label in experiments
    }
    guardrails |= {
        f"{label} schedule": _insert_guardrail(
            test_db,
            scratch_schema,
            rollout_schedule_id=schedule_id,
            name="Revenue per user",
            event_name="purchase",
            metric_type="revenue",
            lower_is_better=False,
        )
        for label, schedule_id in schedules.items()
    }
    with test_db.begin() as conn:
        conn.execute(
            text(
                f"UPDATE \"{scratch_schema}\".{TABLE} SET state = 'no_breach', "
                "reason = NULL, checked_at = now() WHERE id = :id"
            ),
            {"id": guardrails["running experiment"]},
        )
    before = _guardrails(test_db, scratch_schema)
    kept_schedule = _stored(test_db, scratch_schema, SCHEDULES)

    reads = [
        *(
            ["GET", f"/api/v1/experiments/{experiment_id}", headers, None]
            for experiment_id in experiments.values()
        ),
        *(
            ["GET", f"/api/v1/rollout-schedules/{schedule_id}", headers, None]
            for schedule_id in schedules.values()
        ),
        *(
            ["GET", f"/api/v1/feature-flags/{flag_id}", headers, None]
            for flag_id in (kept_flag, deleted_flag)
        ),
    ]
    answered, logged = _answered(previous, scratch_schema, tmp_path, reads)
    print(f"[{profile}] the previous release read: {[a[0] for a in answered]}")
    _statuses(answered, [200] * len(reads), logged)
    for answer in answered:
        assert TABLE not in json.dumps(answer[1]), answer

    acts = [
        [
            "PUT",
            f"/api/v1/experiments/{experiments['draft']}",
            headers,
            REPLACED_METRICS,
        ],
        [
            "DELETE",
            # The route asks for the id again, as experiment_key.
            f"/api/v1/experiments/{experiments['deleted']}"
            f"?experiment_key={experiments['deleted']}",
            headers,
            None,
        ],
        ["DELETE", f"/api/v1/rollout-schedules/{schedules['deleted']}", headers, None],
        ["DELETE", f"/api/v1/feature-flags/{deleted_flag}", headers, None],
        ["GET", running, headers, None],
        ["GET", f"/api/v1/results/{experiments['running']}", headers, None],
        ["POST", f"{running}/pause", headers, None],
    ]
    answered, logged = _answered(previous, scratch_schema, tmp_path, acts)
    print(f"[{profile}] the previous release answered: {[a[0] for a in answered]}")
    _statuses(answered, [200, 204, 204, 204, 200, 200, 200], logged)

    gone = {
        guardrails[label]
        for label in (
            "draft experiment",
            "deleted experiment",
            "deleted schedule",
            "of the deleted flag schedule",
        )
    }
    after = _guardrails(test_db, scratch_schema)
    assert after == {g: row for g, row in before.items() if g not in gone}
    assert set(after) == {
        guardrails["running experiment"],
        guardrails["kept schedule"],
    }
    replaced = _metric_ids(test_db, scratch_schema, experiments["draft"])
    assert set(replaced) == {"Purchase", "Signup"}
    assert not set(replaced.values()) & set(metrics["draft"].values())
    assert _metric_ids(test_db, scratch_schema, experiments["deleted"]) == {}
    running_metrics = _metric_ids(test_db, scratch_schema, experiments["running"])
    assert running_metrics == metrics["running"]
    # Only the kept schedule is left, and its row is as it was.
    left = _stored(test_db, scratch_schema, SCHEDULES)
    assert [json.loads(row)["id"] for row in left] == [schedules["kept"]]
    assert [row for row in kept_schedule if schedules["kept"] in row] == left


@pytest.mark.regression
@pytest.mark.parametrize("built_by", [UPGRADED, BOOTSTRAPPED])
def test_this_release_replaces_a_drafts_metrics_and_their_guardrails_go_with_them(
    built_by, test_db, scratch_schema, tmp_path
):
    """This release's draft PUT deletes every metric through the ORM and
    inserts the new ones. No model declares a relationship to the guardrails,
    so the ORM never touches them and the database's cascade removes the old
    metric's guardrail; a guardrail on another experiment's metric stays. A
    default relationship would null ``metric_id`` first, and the one-parent
    check refuses that: the PUT answers 500, and the log names the check."""
    tree = _at_head(test_db, CORE, built_by, scratch_schema, tmp_path)
    user = _user(test_db, scratch_schema)
    headers = {"Authorization": f"Bearer {_token(user)}"}
    experiments = {
        label: _created(tree, scratch_schema, tmp_path, headers, label)
        for label in ("replaced", "other")
    }
    metrics = {
        label: _metric_ids(test_db, scratch_schema, experiment_id)
        for label, experiment_id in experiments.items()
    }
    guardrails = {
        label: _insert_guardrail(
            test_db, scratch_schema, metric_id=metrics[label]["Purchase"]
        )
        for label in experiments
    }
    before = _guardrails(test_db, scratch_schema)

    answered, logged = _answered(
        tree,
        scratch_schema,
        tmp_path,
        [
            [
                "PUT",
                f"/api/v1/experiments/{experiments['replaced']}",
                headers,
                REPLACED_METRICS,
            ]
        ],
    )
    print(f"[{built_by}] the draft PUT answered {answered[0][0]}")
    _statuses(answered, [200], logged)
    assert _guardrails(test_db, scratch_schema) == {
        guardrails["other"]: before[guardrails["other"]]
    }
    replaced = _metric_ids(test_db, scratch_schema, experiments["replaced"])
    assert set(replaced) == {"Purchase", "Signup"}
    assert not set(replaced.values()) & set(metrics["replaced"].values())


# ---------------------------------------------------------------------------
# 12. The heads
# ---------------------------------------------------------------------------
HEADS = {CORE: {CORE_HEAD}, FULL: {CORE_HEAD, MODULES_HEAD}}


@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_alembic_heads_are_this_revision_and_the_modules_head(profile, tmp_path):
    tree = tree_profiles.tree_for(profile, tmp_path)
    heads = tree_profiles.alembic(tree, "public", "heads")
    _ok(heads)
    printed = {line.split(" ", 1)[0] for line in heads.stdout.split("\n") if line}
    print(f"[{profile}] alembic heads: {heads.stdout.strip()!r}")
    assert printed == HEADS[profile]


@pytest.mark.regression
def test_the_tree_pins_this_revision_as_the_core_head():
    assert tree_profiles.CORE_HEAD == CORE_HEAD
    assert RELEASE.declared[REVISION] == 1
