"""``t2213_metric_library``: the metric library's table and each metric's link to one, through the transitions (#2213).

The revision creates the table ``library_metrics`` (two checks, the primary
key, BaseModel's index on ``created_at`` and the unique index on
``lower(btrim(name))`` over the rows not archived) and adds
``metrics.library_metric_id``, each only when absent, and nothing else. A
schema built by ``create_all`` already has all of it, so the tests that start
from before it take a bootstrapped schema with the table and the column
DROPPED and ``alembic_version`` at the start's rows (0.51.0's start heads, read
from the lock map's 0.51.0 entry, and, when they differ, this revision's
parent), in each profile, and run the documented commands. Then:

1. ``alembic upgrade heads``: the ``alembic_version`` rows are this release's
   (printed, with the table and the column), the table is empty, every
   metric's link is NULL, nothing else of ``metrics`` changes, and
   autogenerate is empty;
2. an upgraded database and a bootstrapped one have the same table, compared
   by name: its columns, its constraints and its indexes as
   ``pg_indexes.indexdef`` prints them, the name index's WHERE included
   (autogenerate does not compare an index's predicate); and the same
   ``metrics``;
3. the checks and the name index hold on both;
4. the previous release's code (this tree without the revision and the
   library's code, ``library_metric_tree.py``) creates, reads, changes and
   starts experiments and reads their results on this schema, stores no link,
   and a stored link stays where it is; a draft whose metrics it saves loses
   their links, every other field as sent;
5. the statements each direction runs, captured online: the table block
   between its bound and the reset, then the ``ALTER`` on ``metrics`` between
   its own, last in the run; the downgrade's two blocks;
6. among the tables that exist before it, the run holds exactly ``metrics`` in
   ACCESS EXCLUSIVE before it commits (``lock_capture.py``);
7. the waits, each leg naming its revision, never ``heads``: a session reading
   ``metrics`` ends the upgrade at its bound with the refusal, applying
   nothing, and the next run goes through; another session creating a table of
   the same name ends it at the table's bound; a deadlock ends it with the
   same refusal as the lock timeout; a session reading ``metrics`` or the
   library ends the downgrade with that block's refusal, changing nothing;
8. while the upgrade waits for ``metrics``, a new read of ``metrics`` waits
   with it and is answered once the run ends;
9. the downgrade drops the column and the table, every link and every library
   metric, and nothing else: every metric stays; a run that goes on past this
   revision's parent into ``t2012_flag_split`` with a split in use refuses
   there and keeps the library and the links;
10. offline (``--sql``), both directions refuse and emit no DDL;
11. this release, still running against the downgraded schema, answers 500 to
    what reads a metric and to the metric library's routes, and SDK requests
    are still answered;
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
from sqlalchemy.exc import IntegrityError

from backend.tests.integration.database import lock_capture, tree_profiles
from backend.tests.integration.database.library_metric_tree import (
    without_the_metric_library,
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
)
from backend.tests.integration.database.test_flag_split_migration import (
    PROCESS_SECONDS,
    SPLIT,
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
from backend.tests.integration.database.test_metric_window_migration import (
    CACHED_ROUTES,
    _results_cache_is_reachable,
)
from backend.tests.integration.database.tree_profiles import CORE, FULL
from backend.tests.unit.db.test_upgrade_lock_budget import release

pytestmark = [pytest.mark.integration]

REVISION = "t2213_metric_library"
#: The core revision this one extends: one constant, so a re-point changes
#: this line.
PARENT = "t2217_alert_hooks"
#: Where a downgrade past the parent runs into ``t2012_flag_split``'s refusal.
FLAG_ENVIRONMENTS = "t2011_flag_environments"
#: The core head of this tree.
CORE_HEAD = "t2599_metric_kinds"
MODULES_HEAD = tree_profiles.MODULES_HEAD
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

TABLE = "library_metrics"
METRICS = "metrics"
COLUMN = "library_metric_id"
TYPE_CHECK = "check_library_metric_type"
WINDOW_CHECK = "check_library_metric_conversion_window"
NAME_INDEX = "uq_library_metrics_active_name"
#: The column after either path: (``format_type``, NOT NULL, default).
EXPECTED_COLUMN = ("uuid", False, None)
#: The table after either path: each column, as (``format_type``, NOT NULL,
#: default).
EXPECTED_TABLE_COLUMNS = {
    "name": ("character varying(100)", True, None),
    "description": ("text", False, None),
    "event_name": ("character varying(100)", True, None),
    "metric_type": ("character varying(20)", True, None),
    "lower_is_better": ("boolean", True, None),
    "conversion_window_hours": ("integer", False, None),
    "archived_at": ("timestamp with time zone", False, None),
    "id": ("uuid", True, None),
    "created_at": ("timestamp without time zone", True, None),
    "updated_at": ("timestamp without time zone", True, None),
}
#: Its constraints, as PostgreSQL prints them: two checks and the key, and no
#: foreign key.
EXPECTED_CONSTRAINTS = {
    (
        TYPE_CHECK,
        "c",
        "CHECK (((metric_type)::text = ANY ((ARRAY['conversion'::character "
        "varying, 'revenue'::character varying, 'count'::character varying, "
        "'duration'::character varying, 'custom'::character varying])::text[])))",
    ),
    (
        WINDOW_CHECK,
        "c",
        "CHECK (((conversion_window_hours IS NULL) OR ((conversion_window_hours "
        ">= 1) AND (conversion_window_hours <= 8760))))",
    ),
    ("library_metrics_pkey", "p", "PRIMARY KEY (id)"),
}
#: What ``upgrade heads`` adds to the table after this revision:
#: ``t2599_metric_kinds``' four columns and three checks (#2599), which that
#: revision's own test holds. The tests here that read the table at the heads
#: set them aside (``_own``).
LATER_COLUMNS = {"kind", "definition", "delay_hours", "lookback_hours"}
LATER_CHECKS = {
    "check_library_metric_delay",
    "check_library_metric_lookback",
    "check_library_metric_lookback_without_conversion_window",
}
#: Its indexes, as ``pg_indexes.indexdef`` prints them, WHERE included.
EXPECTED_INDEXES = {
    "CREATE UNIQUE INDEX library_metrics_pkey ON <schema>.library_metrics "
    "USING btree (id)",
    "CREATE INDEX ix_<schema>_library_metrics_created_at ON "
    "<schema>.library_metrics USING btree (created_at)",
    "CREATE UNIQUE INDEX uq_library_metrics_active_name ON "
    "<schema>.library_metrics USING btree (lower(btrim((name)::text))) "
    "WHERE (archived_at IS NULL)",
}

#: Each online leg's own bound on any one statement: a wait the revision did
#: not bound ends here (57014), never in a hung test.
LEG_STATEMENT_TIMEOUT = "-c statement_timeout=10s"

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
#: The tables the two revisions before this one add in the same 0.51.0 run:
#: ``t2218_guardrails``' (#2218) and ``t2217_alert_hooks``' (#2217).
EARLIER_TABLES = {"guardrails", "alert_hooks"}


@pytest.fixture
def scratch_schema(test_db):
    yield from _scratch(test_db, "metriclib")


@pytest.fixture
def reference_schema(test_db):
    yield from _scratch(test_db, "metriclibref")


# ---------------------------------------------------------------------------
# Reading the catalog and the rows
# ---------------------------------------------------------------------------
def _link_column(engine, schema: str):
    """The column as (``format_type``, NOT NULL, default), or None."""
    found = [row[1:] for row in _columns(engine, schema, METRICS) if row[0] == COLUMN]
    return found[0] if found else None


def _library(engine, schema: str):
    """The table's columns by name, constraints and indexes, schema-neutral;
    None when there is no table."""
    if TABLE not in _tables(engine, schema):
        return None
    return (
        {row[0]: row[1:] for row in _columns(engine, schema, TABLE)},
        _constraints(engine, schema, TABLE),
        _indexes(engine, schema, TABLE),
    )


def _own(library):
    """*library* (``_library``'s answer) with a later revision's columns and
    checks set aside, after checking they are there."""
    columns, constraints, indexes = library
    assert LATER_COLUMNS <= set(columns), sorted(columns)
    assert LATER_CHECKS <= {c[0] for c in constraints}, sorted(constraints)
    return (
        {name: column for name, column in columns.items() if name not in LATER_COLUMNS},
        {c for c in constraints if c[0] not in LATER_CHECKS},
        indexes,
    )


def _metrics_definition(engine, schema: str) -> tuple:
    """``metrics``' columns by name, constraints and indexes, schema-neutral."""
    return (
        {row[0]: row[1:] for row in _columns(engine, schema, METRICS)},
        _constraints(engine, schema, METRICS),
        _indexes(engine, schema, METRICS),
    )


def _links(engine, schema: str, experiments: dict) -> dict:
    """``(label, metric name) -> link`` for *experiments* (label -> id)."""
    labels = {experiment_id: label for label, experiment_id in experiments.items()}
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                f"SELECT experiment_id::text, name, {COLUMN}::text "
                f'FROM "{schema}".{METRICS}'
            )
        ).all()
    return {(labels[e], name): link for e, name, link in rows if e in labels}


def _stored(engine, schema: str) -> list[str]:
    """Every row of ``metrics``, every column but the link, as JSON text."""
    with engine.connect() as conn:
        return sorted(
            json.dumps(row, sort_keys=True)
            for row in conn.execute(
                text(f"SELECT to_jsonb(m) - '{COLUMN}' FROM \"{schema}\".{METRICS} m")
            ).scalars()
        )


def _library_rows(engine, schema: str) -> list[str]:
    with engine.connect() as conn:
        return sorted(
            json.dumps(row, sort_keys=True, default=str)
            for row in conn.execute(
                text(f'SELECT to_jsonb(l) FROM "{schema}".{TABLE} l')
            ).scalars()
        )


def _report(profile, label, engine, schema) -> None:
    print(f"[{profile}] {label}: alembic_version={sorted(_rows(engine, schema))}")
    print(
        f"[{profile}] {label}: {TABLE} present={TABLE in _tables(engine, schema)}, "
        f"{METRICS}.{COLUMN}={_link_column(engine, schema)}"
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
def _bootstrapped(profile, schema, tmp_path):
    tree = tree_profiles.tree_for(profile, tmp_path)
    created = tree_profiles.bootstrap_schema(tree, schema)
    assert created.returncode == 0, created.stderr[-3000:]
    return tree


def _without_this_revisions_objects(engine, schema: str) -> None:
    with engine.begin() as conn:
        # IF EXISTS: a plant that removes them from the model leaves create_all
        # without them, and the test must reach the assertion that says so.
        conn.execute(
            text(f'ALTER TABLE "{schema}".{METRICS} DROP COLUMN IF EXISTS {COLUMN}')
        )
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
            "t2218_guardrails",
            SSO_SECRET_REVISION,
        }, (
            f"0.51.0's run now applies {sorted(RELEASE.declared)}: drop what "
            "each of them adds, here, before the start is stamped"
        )
        with engine.begin() as conn:
            for earlier in sorted(EARLIER_TABLES):
                conn.execute(text(f'DROP TABLE IF EXISTS "{schema}".{earlier}'))
        assert not EARLIER_TABLES & _tables(engine, schema)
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
    _without_this_revisions_objects(engine, schema)
    _stamp(engine, schema, _start_rows(profile, start))
    assert _link_column(engine, schema) is None
    assert _library(engine, schema) is None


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
    assert _link_column(test_db, schema) == EXPECTED_COLUMN
    return tree


def _upgrade(tree, schema: str):
    return tree_profiles.alembic(tree, schema, "upgrade", "heads")


def _at_head(test_db, profile, built_by, schema, tmp_path):
    if built_by == UPGRADED:
        tree = _starting(test_db, profile, schema, tmp_path, FROM_RELEASE)
        upgrade = _upgrade(tree, schema)
        assert upgrade.returncode == 0, upgrade.stderr[-3000:]
        return tree
    return _bootstrapped(profile, schema, tmp_path)


def _insert_library_metric(engine, schema: str, **columns) -> str:
    """A library metric, written with SQL; *columns* override the defaults."""
    values = {
        "id": str(uuid.uuid4()),
        "name": "Revenue",
        "event_name": "purchase",
        "metric_type": "revenue",
        "lower_is_better": False,
        **columns,
    }
    names = ", ".join([*values, "created_at", "updated_at"])
    placeholders = ", ".join([*(f":{c}" for c in values), "now()", "now()"])
    with engine.begin() as conn:
        conn.execute(
            text(f'INSERT INTO "{schema}".{TABLE} ({names}) VALUES ({placeholders})'),
            values,
        )
    return values["id"]


def _insert_experiment(engine, schema: str, links: dict) -> str:
    """A draft experiment with one metric per entry of *links* (name -> link),
    written with SQL: the link only where one is given, so it can be written
    before the column exists too."""
    experiment_id = str(uuid.uuid4())
    suffix = experiment_id[:8]
    with engine.begin() as conn:
        owner = conn.execute(
            text(
                f'INSERT INTO "{schema}".users (id, username, email, hashed_password, '
                "is_active, is_superuser, role, created_at, updated_at) VALUES "
                "(gen_random_uuid(), :u, :e, 'x', true, false, 'ADMIN', now(), now()) "
                "RETURNING id"
            ),
            {"u": f"library_{suffix}", "e": f"library_{suffix}@library.test"},
        ).scalar()
        conn.execute(
            text(
                f'INSERT INTO "{schema}".experiments (id, name, key, status, '
                "experiment_type, optimization_type, sequential_testing_enabled, "
                "bayesian_enabled, owner_id, created_at, updated_at) VALUES "
                "(:id, :name, :key, 'DRAFT', 'A_B', 'fixed', false, false, :owner, "
                "now(), now())"
            ),
            {
                "id": experiment_id,
                "name": f"Library {suffix}",
                "key": f"library-{suffix}",
                "owner": owner,
            },
        )
        for name, link in links.items():
            columns = {
                "id": str(uuid.uuid4()),
                "experiment_id": experiment_id,
                "name": name,
                "event_name": f"{name}_event",
                "metric_type": "CONVERSION",
            }
            if link is not None:
                columns[COLUMN] = link
            names = ", ".join([*columns, "created_at", "updated_at"])
            values = ", ".join([*(f":{c}" for c in columns), "now()", "now()"])
            conn.execute(
                text(f'INSERT INTO "{schema}".{METRICS} ({names}) VALUES ({values})'),
                columns,
            )
    return experiment_id


# ---------------------------------------------------------------------------
# 1-3. The upgrade, the definitions and the constraints
# ---------------------------------------------------------------------------
@pytest.mark.regression
@pytest.mark.parametrize("start", STARTS)
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_an_earlier_database_gains_the_table_and_the_column_and_no_data(
    profile, start, test_db, scratch_schema, tmp_path
):
    tree = _starting(test_db, profile, scratch_schema, tmp_path, start)
    _insert_experiment(test_db, scratch_schema, {"signup": None, "purchase": None})
    before = _stored(test_db, scratch_schema)
    _report(profile, f"{start}, before", test_db, scratch_schema)

    upgrade = _upgrade(tree, scratch_schema)
    assert upgrade.returncode == 0, upgrade.stderr[-3000:]
    print(f"[{profile}/{start}] upgrade stderr tail:\n{upgrade.stderr[-1500:]}")
    _report(profile, f"{start}, after upgrade heads", test_db, scratch_schema)
    assert f"Running upgrade {PARENT} -> {REVISION}" in upgrade.stderr
    assert _rows(test_db, scratch_schema) == ROWS[profile]
    if profile == FULL:
        # The run's modules revision adds it back where the start dropped it.
        assert _has_sso_secret_column(test_db, scratch_schema)
    assert _link_column(test_db, scratch_schema) == EXPECTED_COLUMN
    assert _own(_library(test_db, scratch_schema)) == (
        EXPECTED_TABLE_COLUMNS,
        EXPECTED_CONSTRAINTS,
        EXPECTED_INDEXES,
    )
    assert _library_rows(test_db, scratch_schema) == []
    with test_db.connect() as conn:
        linked = conn.execute(
            text(
                f'SELECT count(*) FROM "{scratch_schema}".{METRICS} '
                f"WHERE {COLUMN} IS NOT NULL"
            )
        ).scalar()
    assert linked == 0
    assert _stored(test_db, scratch_schema) == before

    generated = tree_profiles.autogenerate(
        tree, scratch_schema, tmp_path, head=tree_profiles.CORE_HEAD
    )
    print(f"[{profile}/{start}] autogenerate: {generated.operations}")
    assert generated.body is not None, generated.describe()
    assert generated.operations == [], generated.describe()


@pytest.mark.regression
@pytest.mark.parametrize("start", STARTS)
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_an_upgraded_database_and_a_bootstrapped_one_have_the_same_library_and_metrics(
    profile, start, test_db, scratch_schema, reference_schema, tmp_path
):
    """Compared by name: an upgraded ``metrics`` has the column last, a
    bootstrapped one before ``id``, ``created_at`` and ``updated_at``. The
    indexes are compared as ``pg_indexes.indexdef`` prints them, so a name
    index without its WHERE differs here while autogenerate stays empty."""
    tree = _starting(test_db, profile, scratch_schema, tmp_path, start)
    upgrade = _upgrade(tree, scratch_schema)
    assert upgrade.returncode == 0, upgrade.stderr[-3000:]
    _bootstrapped(profile, reference_schema, tmp_path / "reference")
    upgraded = _library(test_db, scratch_schema)
    bootstrapped = _library(test_db, reference_schema)
    for index in sorted(upgraded[2]):
        print(f"[{profile}/{start}] upgraded index: {index}")
    assert upgraded[2] == bootstrapped[2], "the indexes differ"
    assert upgraded == bootstrapped
    assert _own(upgraded) == (
        EXPECTED_TABLE_COLUMNS,
        EXPECTED_CONSTRAINTS,
        EXPECTED_INDEXES,
    )
    assert _metrics_definition(test_db, scratch_schema) == _metrics_definition(
        test_db, reference_schema
    )
    # The library's window check is a metric's own, as PostgreSQL prints it.
    metric_window = {
        c[2]
        for c in _constraints(test_db, scratch_schema, METRICS)
        if c[0] == "check_metric_conversion_window"
    }
    library_window = {c[2] for c in upgraded[1] if c[0] == WINDOW_CHECK}
    assert library_window == metric_window != set()


@pytest.mark.regression
@pytest.mark.parametrize("built_by", [UPGRADED, BOOTSTRAPPED])
def test_the_checks_and_the_name_index_hold(
    built_by, test_db, scratch_schema, tmp_path
):
    """Each type and NULL, 1 and 8760 hours are stored; another type or an
    upper-case one, and 0, 8761 and -1 hours are refused. Two library metrics
    that are not archived cannot have the same name, ignoring case and the
    spaces around it; an archived one's name is free, and restoring it while
    another holds the name is refused."""
    _at_head(test_db, CORE, built_by, scratch_schema, tmp_path)
    for index, metric_type in enumerate(
        ("conversion", "revenue", "count", "duration", "custom")
    ):
        _insert_library_metric(
            test_db, scratch_schema, name=f"type {index}", metric_type=metric_type
        )
    for index, hours in enumerate((None, 1, 8760)):
        _insert_library_metric(
            test_db,
            scratch_schema,
            name=f"window {index}",
            conversion_window_hours=hours,
        )
    refused = [
        ({"metric_type": "CONVERSION"}, TYPE_CHECK),
        ({"metric_type": "mean"}, TYPE_CHECK),
        ({"conversion_window_hours": 0}, WINDOW_CHECK),
        ({"conversion_window_hours": 8761}, WINDOW_CHECK),
        ({"conversion_window_hours": -1}, WINDOW_CHECK),
        ({"lower_is_better": None}, "lower_is_better"),
    ]
    for columns, named in refused:
        with pytest.raises(IntegrityError) as raised:
            _insert_library_metric(test_db, scratch_schema, name="refused", **columns)
        assert named in str(raised.value), columns

    revenue = _insert_library_metric(test_db, scratch_schema, name="Revenue")
    for taken in (" revenue ", "REVENUE", "Revenue"):
        with pytest.raises(IntegrityError) as raised:
            _insert_library_metric(test_db, scratch_schema, name=taken)
        assert NAME_INDEX in str(raised.value), taken
    with test_db.begin() as conn:
        conn.execute(
            text(
                f'UPDATE "{scratch_schema}".{TABLE} SET archived_at = now() WHERE id = :i'
            ),
            {"i": revenue},
        )
    _insert_library_metric(test_db, scratch_schema, name=" REVENUE")
    with pytest.raises(IntegrityError) as raised:
        with test_db.begin() as conn:
            conn.execute(
                text(
                    f'UPDATE "{scratch_schema}".{TABLE} SET archived_at = NULL '
                    "WHERE id = :i"
                ),
                {"i": revenue},
            )
    assert NAME_INDEX in str(raised.value)


# ---------------------------------------------------------------------------
# 4. The previous release on this schema
# ---------------------------------------------------------------------------
def _previous_release(profile: str, tmp_path) -> Path:
    """Release N-1: a copy of this tree without the revision and the
    library's code, and without ``t2599_metric_kinds`` (#2599), which adds to
    the library's table and names it."""
    destination = tmp_path / "release-n-minus-1"
    if profile == FULL:
        tree = tree_profiles.full_tree(destination)
    else:
        tree = tree_profiles.core_tree(destination)
    without_the_metric_kinds(tree)
    without_the_metric_library(tree)
    return tree


def _experiment_body(suffix: str) -> dict:
    return {
        "name": f"Library {suffix}",
        "key": f"library-{suffix}",
        "hypothesis": "the previous release ignores a metric's library link",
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


@pytest.mark.regression
@pytest.mark.parametrize("built_by", [UPGRADED, BOOTSTRAPPED])
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_the_previous_release_writes_and_reads_metrics_on_this_schema(
    profile, built_by, test_db, scratch_schema, tmp_path
):
    """It names neither the table nor the column: an experiment it creates has
    no link on either metric, it reads, changes and starts experiments and
    reads their results, and a link stored on another experiment's metric
    stays through its reads and a change to that experiment. A linked draft
    whose metrics it saves loses their links (``_resave_a_linked_draft``)."""
    _at_head(test_db, profile, built_by, scratch_schema, tmp_path)
    release_n_minus_1 = _previous_release(profile, tmp_path)
    user = _user(test_db, scratch_schema)
    headers = {"Authorization": f"Bearer {_token(user)}"}
    created = {}
    for name in ("new", "linked"):
        ((status, made, _),) = _answers(
            release_n_minus_1,
            scratch_schema,
            tmp_path,
            [["POST", "/api/v1/experiments/", headers, _experiment_body(name)]],
        )
        assert status in (200, 201), made
        created[name] = made["id"]
    library_metric = _insert_library_metric(test_db, scratch_schema)
    library = _library_rows(test_db, scratch_schema)
    with test_db.begin() as conn:
        conn.execute(
            text(
                f'UPDATE "{scratch_schema}".{METRICS} SET {COLUMN} = :link '
                "WHERE experiment_id = :id AND name = 'Purchase'"
            ),
            {"id": created["linked"], "link": library_metric},
        )
    expected = {
        ("new", "Purchase"): None,
        ("new", "Signup"): None,
        ("linked", "Purchase"): library_metric,
        ("linked", "Signup"): None,
    }
    assert _links(test_db, scratch_schema, created) == expected
    new = f"/api/v1/experiments/{created['new']}"
    linked = f"/api/v1/experiments/{created['linked']}"
    asked = [
        ["GET", new, headers, None],
        ["GET", "/api/v1/experiments/", headers, None],
        ["POST", f"{new}/start", headers, None],
        ["GET", f"/api/v1/results/{created['new']}", headers, None],
        ["GET", linked, headers, None],
        ["PUT", linked, headers, {"description": "changed by the previous release"}],
        ["POST", f"{linked}/start", headers, None],
        ["GET", f"/api/v1/results/{created['linked']}", headers, None],
    ]
    answered = _answers(release_n_minus_1, scratch_schema, tmp_path, asked)
    statuses = [answer[0] for answer in answered]
    print(f"[{profile}/{built_by}] the previous release answered {statuses}")
    assert statuses == [200] * len(asked), answered
    assert sorted(m["name"] for m in answered[0][1]["metrics"]) == [
        "Purchase",
        "Signup",
    ]
    for answer in answered:
        assert not re.search(r"library_?metric", json.dumps(answer[1]), re.I), answer
    assert _links(test_db, scratch_schema, created) == expected
    assert _library_rows(test_db, scratch_schema) == library
    _resave_a_linked_draft(
        release_n_minus_1,
        test_db,
        scratch_schema,
        tmp_path,
        headers,
        library_metric,
        f"{profile}/{built_by}",
    )


#: Every field of a metric a client of this release sends, and its link,
#: which the previous release does not read.
RESENT = [
    {
        "name": "Purchase",
        "description": "resent by a client of this release",
        "event_name": "purchase_resent",
        "metric_type": "revenue",
        "is_primary": True,
        "aggregation_method": "sum",
        "minimum_sample_size": 250,
        "expected_effect": 0.07,
        "event_value_path": "value",
        "lower_is_better": True,
        "conversion_window_hours": 168,
    },
    {
        "name": "Signup",
        "description": None,
        "event_name": "signup_resent",
        "metric_type": "conversion",
        "is_primary": False,
        "aggregation_method": "average",
        "minimum_sample_size": 100,
        "expected_effect": None,
        "event_value_path": None,
        "lower_is_better": False,
        "conversion_window_hours": None,
    },
]


def _metric_rows(engine, schema: str, experiment_id: str) -> dict:
    """name -> every definition column of the experiment's metrics, and the link."""
    columns = [*RESENT[0], COLUMN]
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                f'SELECT {", ".join(columns)} FROM "{schema}".{METRICS} '
                "WHERE experiment_id = :e"
            ),
            {"e": experiment_id},
        ).mappings()
        found = {}
        for row in rows:
            row = dict(row)
            row["metric_type"] = row["metric_type"].lower()
            row[COLUMN] = None if row[COLUMN] is None else str(row[COLUMN])
            found[row["name"]] = row
    return found


def _resave_a_linked_draft(
    release_n_minus_1, test_db, scratch_schema, tmp_path, headers, library_metric, label
) -> None:
    """A draft whose metrics name *library_metric*, saved by the previous
    release with every metric field and the link (as a client of this release
    sends them): the metrics are re-created with every field as sent and no
    link. Drafts only: the metrics of a started experiment cannot be saved."""
    ((status, made, _),) = _answers(
        release_n_minus_1,
        scratch_schema,
        tmp_path,
        [["POST", "/api/v1/experiments/", headers, _experiment_body("resaved")]],
    )
    assert status in (200, 201), made
    with test_db.begin() as conn:
        conn.execute(
            text(
                f'UPDATE "{scratch_schema}".{METRICS} SET {COLUMN} = :link '
                "WHERE experiment_id = :id"
            ),
            {"id": made["id"], "link": library_metric},
        )
    assert {
        name: row[COLUMN]
        for name, row in _metric_rows(test_db, scratch_schema, made["id"]).items()
    } == {"Purchase": library_metric, "Signup": library_metric}
    sent = [{**metric, COLUMN: library_metric} for metric in RESENT]
    ((status, saved, _),) = _answers(
        release_n_minus_1,
        scratch_schema,
        tmp_path,
        [["PUT", f"/api/v1/experiments/{made['id']}", headers, {"metrics": sent}]],
    )
    print(f"[{label}] the previous release's metrics PUT: {status}")
    assert status == 200, saved
    assert _metric_rows(test_db, scratch_schema, made["id"]) == {
        metric["name"]: {**metric, COLUMN: None} for metric in RESENT
    }
    assert not re.search(r"library_?metric", json.dumps(saved), re.I)


# ---------------------------------------------------------------------------
# 5. The statements each direction runs
# ---------------------------------------------------------------------------
SET_TABLE = "SET LOCAL lock_timeout = '250ms'"
SET_METRICS = "SET LOCAL lock_timeout = '500ms'"
RESET = "SET LOCAL lock_timeout TO DEFAULT"


def _added(schema: str) -> list[str]:
    qualified = f"{schema}.{TABLE}"
    return [
        SET_TABLE,
        f"CREATE TABLE {qualified} ( name VARCHAR(100) NOT NULL, description TEXT, "
        "event_name VARCHAR(100) NOT NULL, metric_type VARCHAR(20) NOT NULL, "
        "lower_is_better BOOLEAN NOT NULL, conversion_window_hours INTEGER, "
        "archived_at TIMESTAMP WITH TIME ZONE, id UUID NOT NULL, "
        "created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, "
        "updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, PRIMARY KEY (id), "
        f"CONSTRAINT {TYPE_CHECK} CHECK (metric_type IN ('conversion', 'revenue', "
        "'count', 'duration', 'custom')), "
        f"CONSTRAINT {WINDOW_CHECK} CHECK (conversion_window_hours IS NULL OR "
        "conversion_window_hours BETWEEN 1 AND 8760) )",
        f"CREATE INDEX ix_{schema}_{TABLE}_created_at ON {qualified} (created_at)",
        f"CREATE UNIQUE INDEX {NAME_INDEX} ON {qualified} (lower(btrim(name))) "
        "WHERE archived_at IS NULL",
        RESET,
        SET_METRICS,
        f"ALTER TABLE {schema}.{METRICS} ADD COLUMN {COLUMN} UUID",
        RESET,
    ]


@pytest.mark.regression
@pytest.mark.parametrize("start", STARTS)
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_the_upgrade_runs_exactly_its_statements(
    profile, start, test_db, scratch_schema, tmp_path
):
    """The table block, then the ``ALTER`` on ``metrics``, each straight between
    its bound and the reset, last in the run, and no data step. Nothing runs
    between a ``SET`` and its block's first statement, a read included: the
    catalog is read before either bound is set."""
    tree = _starting(test_db, profile, scratch_schema, tmp_path, start)
    captured = _captured(tree, scratch_schema, tmp_path, "upgrade", REVISION)
    for statement in captured:
        print(f"[{profile}/{start}] captured: {statement[:300]}")
    # The start's own modules row: an upgrade to this revision moves the core
    # row only.
    assert _rows(test_db, scratch_schema) == {REVISION} | {
        row for row in _start_rows(profile, start) if row.startswith("modules_")
    }
    remaining = _set_aside(captured)
    added = _added(scratch_schema)
    assert remaining[-len(added) :] == added, remaining
    if _start_rows(profile, start) == PARENT_ROWS[profile]:
        assert remaining == added, remaining
    for statement in remaining:
        verb = statement.split(" ", 1)[0].upper()
        assert verb not in {"INSERT", "UPDATE", "DELETE"}, f"a data step: {statement}"
    # Adjacent among everything captured, not only among what is left.
    first = captured.index(added[1])
    assert captured[first - 1 : first + len(added) - 1] == added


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
        SET_METRICS,
        f"ALTER TABLE {scratch_schema}.{METRICS} DROP COLUMN {COLUMN}",
        RESET,
        SET_TABLE,
        f"DROP TABLE {scratch_schema}.{TABLE}",
        RESET,
    ]


# ---------------------------------------------------------------------------
# 6. What the run holds before it commits
# ---------------------------------------------------------------------------
#: What the revision locks among the tables that exist before it runs: the
#: modes too, so an index on ``metrics`` (ShareLock) or a foreign key from the
#: column (ShareRowExclusiveLock) is seen.
DECLARED = {METRICS: {"AccessExclusiveLock"}}


@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_the_upgrade_holds_exactly_metrics_in_access_exclusive(
    profile, test_db, scratch_schema, tmp_path
):
    """Run alone from its parent, held before its commit: among the tables
    other sessions can see, exactly ``metrics`` in ACCESS EXCLUSIVE, and
    alembic's own two modes on ``alembic_version``. The new table's locks are
    on relations no other session can see yet."""
    tree = lock_capture.pausing_tree(profile, tmp_path)
    created = tree_profiles.bootstrap_schema(tree, scratch_schema)
    assert created.returncode == 0, created.stderr[-3000:]
    _without_this_revisions_objects(test_db, scratch_schema)
    _stamp(test_db, scratch_schema, PARENT_ROWS[profile])
    with lock_capture.held_before_commit(
        tree, scratch_schema, "upgrade", REVISION
    ) as held:
        found = lock_capture.capture(test_db, held, scratch_schema)
    print(f"[{profile}] captured: {found}")
    assert held.process.returncode == 0, held.output()[-3000:]
    lock_capture.assert_locks(found, DECLARED)
    assert found.locks == {
        "alembic_version": {"AccessShareLock", "RowExclusiveLock"},
        METRICS: {"AccessExclusiveLock"},
    }
    assert found.unseen > 0, "the new table's own locks were not seen at all"
    assert _rows(test_db, scratch_schema) == REVISION_ROWS[profile]


# ---------------------------------------------------------------------------
# 7. The waits
# ---------------------------------------------------------------------------
def _nothing_applied(test_db, schema: str, start: str) -> None:
    """The schema is what it was at *start*: no revision of the run stayed."""
    assert _rows(test_db, schema) == _start_rows(CORE, start)
    assert _link_column(test_db, schema) is None
    assert _library(test_db, schema) is None
    if start == FROM_RELEASE:
        left = EARLIER_TABLES & _tables(test_db, schema)
        assert not left, f"{sorted(left)} was applied by a refused upgrade"


@pytest.mark.regression
@pytest.mark.parametrize("start", STARTS)
def test_a_session_reading_metrics_ends_the_upgrade_with_the_refusal(
    start, test_db, scratch_schema, tmp_path
):
    """The ``ALTER TABLE`` waits for every session that has read ``metrics``
    and not ended its transaction, a results request among them. The bound
    ends the wait (SQLSTATE 55P03) with the refusal, and nothing is applied,
    the table included; once the session is gone, the same command runs
    through. Without the ``SET`` only the leg's own ``statement_timeout`` ends
    it (57014), and this fails."""
    tree = _starting(test_db, CORE, scratch_schema, tmp_path, start)
    expected = _load_revision(scratch_schema)._lock_refusal(METRICS)
    with _holding(test_db, _reading(scratch_schema, METRICS)):
        upgrade = _leg(tree, scratch_schema, "upgrade", REVISION)
    print(f"[{start}] upgrade stderr tail:\n{upgrade.stderr[-1500:]}")
    assert upgrade.returncode != 0
    assert expected in upgrade.stderr, upgrade.stderr[-3000:]
    assert _refusal(upgrade.stderr) == expected
    assert "statement timeout" not in upgrade.stderr
    _nothing_applied(test_db, scratch_schema, start)
    again = _leg(tree, scratch_schema, "upgrade", REVISION)
    assert again.returncode == 0, again.stderr[-3000:]
    assert _rows(test_db, scratch_schema) == REVISION_ROWS[CORE]
    assert _link_column(test_db, scratch_schema) == EXPECTED_COLUMN
    assert _library(test_db, scratch_schema) is not None


@pytest.mark.regression
def test_a_session_creating_the_same_table_ends_the_upgrade_at_the_tables_bound(
    test_db, scratch_schema, tmp_path
):
    """Another session has created a table of the same name and not
    committed: the catalog read does not see it, so the ``CREATE TABLE`` waits
    for that session, at most the table's own bound, and refuses with its own
    text, applying nothing. Once that session has rolled back, the same command
    runs through."""
    tree = _starting(test_db, CORE, scratch_schema, tmp_path, FROM_RELEASE)
    expected = _load_revision(scratch_schema)._lock_refusal(TABLE)
    with _holding(test_db, f'CREATE TABLE "{scratch_schema}".{TABLE} (id integer)'):
        upgrade = _leg(tree, scratch_schema, "upgrade", REVISION)
    print(f"upgrade stderr tail:\n{upgrade.stderr[-1500:]}")
    assert upgrade.returncode != 0
    assert _refusal(upgrade.stderr) == expected
    assert "250ms" in expected and f"{scratch_schema}.{TABLE}" in expected
    assert "statement timeout" not in upgrade.stderr
    _nothing_applied(test_db, scratch_schema, FROM_RELEASE)
    again = _leg(tree, scratch_schema, "upgrade", REVISION)
    assert again.returncode == 0, again.stderr[-3000:]
    assert _library(test_db, scratch_schema) is not None


#: The migration session's own deadlock check, in the leg that meets one: below
#: the 500 ms bound, so the deadlock is found before the bound ends the wait,
#: and long enough for the other session to be waiting by then.
DEADLOCK_OPTIONS = f"{LEG_STATEMENT_TIMEOUT} -c deadlock_timeout=300ms"


@pytest.mark.regression
def test_a_deadlock_ends_the_upgrade_with_the_refusal_and_applies_nothing(
    test_db, scratch_schema, tmp_path
):
    """The run has read ``alembic_version`` and waits for ``metrics``. A
    session that read the metrics and then wants ``alembic_version`` to itself
    waits for the run, and the run for it: PostgreSQL ends the run with 40P01,
    and it refuses with the same text as a lock timeout, applying nothing; the
    session's lock is then granted. A lock timeout gives the same text, so
    this counts the deadlocks."""
    tree = _starting(test_db, CORE, scratch_schema, tmp_path, FROM_RELEASE)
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
    _nothing_applied(test_db, scratch_schema, FROM_RELEASE)


@pytest.mark.regression
@pytest.mark.parametrize("held", [METRICS, TABLE])
def test_a_session_reading_a_table_the_downgrade_locks_ends_it_with_its_refusal(
    held, test_db, scratch_schema, tmp_path
):
    """The column's drop waits behind a request reading ``metrics``, the
    table's drop behind one reading the library. Each block's bound ends its
    wait with that block's refusal, and nothing is changed: when the table's
    drop refuses, the column the same run dropped first is back too. Once the
    session is gone, the same command runs through. Without a block's ``SET``
    only the leg's own ``statement_timeout`` ends it."""
    tree = _at_this_revision(test_db, CORE, scratch_schema, tmp_path)
    library_metric = _insert_library_metric(test_db, scratch_schema)
    _insert_experiment(test_db, scratch_schema, {"linked": library_metric})
    before = (
        _metrics_definition(test_db, scratch_schema),
        _library(test_db, scratch_schema),
        _stored(test_db, scratch_schema),
        _library_rows(test_db, scratch_schema),
    )
    expected = _load_revision(scratch_schema)._downgrade_lock_refusal(held)
    with _holding(test_db, _reading(scratch_schema, held)):
        down = _leg(tree, scratch_schema, "downgrade", PARENT)
    print(f"[{held}] downgrade stderr tail:\n{down.stderr[-1500:]}")
    assert down.returncode != 0
    assert _refusal(down.stderr) == expected
    assert "Refusing to upgrade" not in down.stderr
    assert "statement timeout" not in down.stderr
    assert _rows(test_db, scratch_schema) == REVISION_ROWS[CORE]
    assert (
        _metrics_definition(test_db, scratch_schema),
        _library(test_db, scratch_schema),
        _stored(test_db, scratch_schema),
        _library_rows(test_db, scratch_schema),
    ) == before
    again = _leg(tree, scratch_schema, "downgrade", PARENT)
    assert again.returncode == 0, again.stderr[-3000:]
    assert _rows(test_db, scratch_schema) == PARENT_ROWS[CORE]


# ---------------------------------------------------------------------------
# 8. A reader of metrics during the wait
# ---------------------------------------------------------------------------
@pytest.mark.regression
def test_a_new_read_of_metrics_waits_with_the_run_and_is_answered_once_it_ends(
    test_db, scratch_schema, tmp_path
):
    """While the ``ALTER TABLE`` waits for ``metrics`` (here held for longer
    than the bound), a new read of ``metrics`` -- a results request, an
    experiment read -- queues behind it; the bound ends the run and the read is
    answered. So the most this revision adds to such a read's wait is its
    bound. The wait is printed, not asserted."""
    tree = _starting(test_db, CORE, scratch_schema, tmp_path, FROM_RELEASE)
    outcome: dict = {}
    with _holding(test_db, _reading(scratch_schema, METRICS)):
        with test_db.connect() as reader:
            transaction = reader.begin()
            reader.execute(text("SET LOCAL statement_timeout = '60s'"))
            pid = reader.execute(text("SELECT pg_backend_pid()")).scalar()

            def read_the_metrics() -> None:
                started = time.monotonic()
                try:
                    reader.execute(text(_reading(scratch_schema, METRICS)))
                    outcome["read"] = True
                except Exception as exc:  # reported by the assertion below
                    outcome["error"] = exc
                outcome["waited"] = time.monotonic() - started

            with _in_the_background(tree, scratch_schema, "upgrade", REVISION) as (
                process,
                name,
            ):
                _until_waiting_for(
                    test_db, process, name, _table_lock(scratch_schema, METRICS)
                )
                reading = threading.Thread(target=read_the_metrics)
                reading.start()
                waited_for = until_the_pid_waits(test_db, pid)
                stderr = process.communicate(timeout=PROCESS_SECONDS)[1]
                reading.join(timeout=PROCESS_SECONDS)
            transaction.rollback()
    print(f"the new read of metrics waited {outcome.get('waited', 0):.3f} s")
    assert waited_for == f"{scratch_schema}.{METRICS}", waited_for
    assert process.returncode != 0
    assert _refusal(stderr) == _load_revision(scratch_schema)._lock_refusal(METRICS)
    assert outcome["read"] is True, outcome
    _nothing_applied(test_db, scratch_schema, FROM_RELEASE)


# ---------------------------------------------------------------------------
# 9. The downgrade
# ---------------------------------------------------------------------------
@pytest.mark.regression
@pytest.mark.parametrize("profile", BOTH_PROFILES)
def test_the_downgrade_drops_the_column_and_the_table_and_nothing_else(
    profile, test_db, scratch_schema, tmp_path
):
    """It does not refuse while library metrics and links are stored: they go
    with the table and the column. Every metric stays, with every other
    column, and every other table, constraint and index is what it was."""
    tree = _at_this_revision(test_db, profile, scratch_schema, tmp_path)
    library_metric = _insert_library_metric(test_db, scratch_schema)
    _insert_library_metric(test_db, scratch_schema, name="Signups")
    _insert_experiment(
        test_db, scratch_schema, {"linked": library_metric, "unlinked": None}
    )
    columns, constraints, indexes = _metrics_definition(test_db, scratch_schema)
    rows = _stored(test_db, scratch_schema)
    tables = _tables(test_db, scratch_schema)
    _report(profile, "before the downgrade", test_db, scratch_schema)
    down = tree_profiles.alembic(tree, scratch_schema, "downgrade", PARENT)
    assert down.returncode == 0, down.stderr[-3000:]
    _report(profile, "after the downgrade", test_db, scratch_schema)
    assert f"Running downgrade {REVISION} -> {PARENT}" in down.stderr
    assert _rows(test_db, scratch_schema) == PARENT_ROWS[profile]
    assert _tables(test_db, scratch_schema) == tables - {TABLE}
    assert _metrics_definition(test_db, scratch_schema) == (
        {name: column for name, column in columns.items() if name != COLUMN},
        constraints,
        indexes,
    )
    assert _stored(test_db, scratch_schema) == rows
    assert len(rows) == 2


@pytest.mark.regression
def test_a_run_into_t2012s_refusal_keeps_the_library_and_the_links(
    test_db, scratch_schema, tmp_path
):
    """One run to ``t2011_flag_environments`` undoes this revision first, then
    the ones below it, and ``t2012_flag_split`` refuses while a flag has a
    split: the run is rolled back, so the library and the links stay."""
    tree = _at_this_revision(test_db, CORE, scratch_schema, tmp_path)
    library_metric = _insert_library_metric(test_db, scratch_schema)
    created = {
        "linked": _insert_experiment(test_db, scratch_schema, {"a": library_metric})
    }
    _insert_flag(test_db, scratch_schema, "in-use", split=SPLIT)
    library = _library_rows(test_db, scratch_schema)
    down = tree_profiles.alembic(tree, scratch_schema, "downgrade", FLAG_ENVIRONMENTS)
    print(f"downgrade stderr tail:\n{down.stderr[-1500:]}")
    assert down.returncode != 0
    assert f"Running downgrade {REVISION} -> {PARENT}" in down.stderr
    assert "t2012_flag_split found 1 feature flag(s)" in _refusal(down.stderr)
    assert _rows(test_db, scratch_schema) == REVISION_ROWS[CORE]
    assert _link_column(test_db, scratch_schema) == EXPECTED_COLUMN
    assert _library_rows(test_db, scratch_schema) == library
    assert _links(test_db, scratch_schema, created) == {("linked", "a"): library_metric}


# ---------------------------------------------------------------------------
# 10. Offline mode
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
        for ddl in ("ALTER TABLE", "CREATE TABLE", "DROP TABLE", "CREATE INDEX"):
            assert ddl not in done.stdout, done.stdout[-3000:]
    assert _rows(test_db, scratch_schema) == REVISION_ROWS[CORE]
    assert _link_column(test_db, scratch_schema) == EXPECTED_COLUMN


# ---------------------------------------------------------------------------
# 11. This release on the downgraded schema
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


@pytest.mark.regression
@pytest.mark.parametrize("experiment_cache", ["off", "on"])
def test_this_release_answers_500_where_it_reads_a_metric_on_the_downgraded_schema(
    test_db, scratch_schema, tmp_path, monkeypatch, experiment_cache
):
    """Why the database-first rollback's paragraph names what fails: until
    every task of this release is replaced, every statement that loads a
    metric selects the column the downgrade dropped, and the metric library's
    routes read the table it dropped. The SDK routes read no metric, and are
    answered.

    Computing the results is what fails (``use_cache=false``). An answer the
    results cache took before the downgrade is served from it until it
    expires, by ``/results/{id}`` and by ``/experiments/{id}/results``: with
    the cache reachable (CI's core build runs a Redis), each answers 200 and
    the answer computed before; without one, it is computed, and answers 500.
    With ``CACHE_ENABLED`` on (off by default) and the cache reachable, the
    experiment routes' own cache answers what it holds too, which here is the
    experiment's daily results (``CACHED_ROUTES``)."""
    if experiment_cache == "on":
        # Inherited by the API's subprocess.
        monkeypatch.setenv("CACHE_ENABLED", "true")
    tree = _at_this_revision(test_db, CORE, scratch_schema, tmp_path)
    user = _user(test_db, scratch_schema)
    signed_in = {"Authorization": f"Bearer {_token(user)}"}
    _, key = _insert_key(test_db, scratch_schema, user.id, "production", "sdk:ruleset")
    sdk = {"X-API-Key": key}
    _insert_flag(test_db, scratch_schema, "library-flag")
    running = _started_experiment(tree, scratch_schema, tmp_path, signed_in)
    experiment = f"/api/v1/experiments/{running['id']}"
    results = f"/api/v1/results/{running['id']}"
    assign = {"experiment_key": running["key"], "user_id": "u1"}
    track = {
        "experiment_key": running["key"],
        "user_id": "u1",
        "event_type": running["event"],
    }
    library = (
        f"/api/v1/metric-library/{_insert_library_metric(test_db, scratch_schema)}"
    )
    requests = {
        "the metric library": ["GET", "/api/v1/metric-library", signed_in, None],
        "a library metric": ["GET", library, signed_in, None],
        "its uses": [
            "GET",
            f"/api/v1/metric-library/uses?library_metric_id={library.rsplit('/', 1)[1]}",
            signed_in,
            None,
        ],
        "an experiment's uses": [
            "GET",
            f"/api/v1/metric-library/uses?experiment_id={running['id']}",
            signed_in,
            None,
        ],
        "the experiments": ["GET", "/api/v1/experiments/", signed_in, None],
        "one experiment": ["GET", experiment, signed_in, None],
        "its results": ["GET", f"{results}?use_cache=false", signed_in, None],
        "its results, cached": ["GET", results, signed_in, None],
        "its results under the experiment": [
            "GET",
            f"{experiment}/results",
            signed_in,
            None,
        ],
        "its daily results": ["GET", f"{results}/daily", signed_in, None],
        "its daily results under the experiment": [
            "GET",
            f"{experiment}/daily-results",
            signed_in,
            None,
        ],
        "assign": ["POST", "/api/v1/tracking/assign", sdk, assign],
        "track": ["POST", "/api/v1/tracking/track", sdk, track],
        "evaluate": _evaluate("library-flag", "u1", key),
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
        "create a library metric": [
            "POST",
            "/api/v1/metric-library",
            signed_in,
            {"name": f"Created {uuid.uuid4().hex[:8]}", "event_name": "purchase"},
        ],
        "change a library metric": [
            "PATCH",
            library,
            signed_in,
            {"event_name": "order_completed"},
        ],
    }

    def answers(asked) -> dict[str, tuple]:
        answered = _answers(tree, scratch_schema, tmp_path, list(asked.values()))
        return dict(zip(asked, answered))

    before = answers(requests)
    assert {name: a[0] for name, a in before.items()} == dict.fromkeys(requests, 200)
    down = tree_profiles.alembic(tree, scratch_schema, "downgrade", PARENT)
    assert down.returncode == 0, down.stderr[-3000:]
    after = answers({**requests, **once})
    measured = {name: answer[0] for name, answer in after.items()}
    cached = _results_cache_is_reachable()
    print(
        f"on the downgraded schema (results cache reachable: {cached}, "
        f"CACHE_ENABLED {experiment_cache}): {measured}"
    )
    sdk_routes = ("assign", "track", "evaluate", "ruleset")
    served_cached = ["its results, cached", "its results under the experiment"]
    if experiment_cache == "on":
        served_cached += CACHED_ROUTES
    assert measured == {
        **dict.fromkeys([*requests, *once], 500),
        **dict.fromkeys(sdk_routes, 200),
        **dict.fromkeys(served_cached, 200 if cached else 500),
    }
    if cached:
        for name in served_cached:
            assert after[name][1] == before[name][1], name
        assert after["its results, cached"][1] == before["its results"][1]


# ---------------------------------------------------------------------------
# 12. The heads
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
    assert RELEASE.declared[REVISION] == 0.75
