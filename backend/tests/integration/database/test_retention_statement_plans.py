"""The statements a retention purge would run read an index, and each chunk
costs the same however far into an experiment it starts.

Nothing in the application runs these statements yet; they are written out
here so that every PostgreSQL version CI runs shows their plans first. Each
deletes at most 1,000 rows of one ended experiment, in order, from a cursor
(the last ``created_at`` or ``user_id`` the previous chunk deleted), and
skips rows another transaction holds. Inside every chunk it checks again
that the experiment is still ended and due, and that no measurable holdout
is active or ended at or after the cut-off. An existence check then tells
whether any row of the experiment is left. Each runs in its own transaction
under the settings the purge would use: short statement and lock timeouts,
and sequential scans, sorts and bitmap scans off.

Each statement runs under ``EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)`` in a
transaction that is rolled back, against a database of its own with one
experiment of 21,000 events and assignments and two of 1,000 (one on each
side of it in the index), with fresh statistics and with statistics taken
at 1,000 rows. The checks:

* no node of any plan is a sequential or bitmap scan, the holdout checks'
  subplans included;
* the statement's own scan (the one under the row lock or, for an existence
  check, the first scan) is an index scan of the composite index, named from
  the schema (an index-only scan counts, for the existence checks);
* a chunk that starts 19,000 entries in reads at most twice the buffers of
  one that starts at the first entry. The node name alone cannot tell the
  right statement from one that walks the experiment's entries from its
  start: both are index scans of the same index. The scan's own buffers
  can.

On a plan made with index scans off, the statement's own scan must be
refused. A problem elsewhere in that plan does not count: with index scans
off the holdout checks become sequential scans, which would satisfy a check
on the whole plan by themselves.
"""

from __future__ import annotations

import uuid
from typing import Any, Dict, Iterator, List, Optional

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session

from backend.app.core.database_config import get_schema_name
from backend.app.db.session import Base
from backend.app.models.experiment import Experiment, ExperimentStatus, Variant
from backend.app.models.global_holdout import LEGACY_HOLDOUT_SALT
from backend.app.models.user import User, UserRole

pytestmark = [pytest.mark.integration]

SCHEMA = get_schema_name()
EVENTS_INDEX = f"{SCHEMA}_event_experiment_timestamp"
ASSIGNMENTS_INDEX = f"{SCHEMA}_assignment_experiment_user"

#: The experiment the chunks delete from, and one on each side of it.
BIG = uuid.UUID("00000000-0000-0000-0000-000000000002")
OTHERS = (
    uuid.UUID("00000000-0000-0000-0000-000000000001"),
    uuid.UUID("00000000-0000-0000-0000-000000000003"),
)
BIG_ROWS = 21_000
OTHER_ROWS = 1_000
DEEP = 19_000
MAX_DEEP_TO_SHALLOW = 2.0

#: The settings each chunk runs under.
LOCAL_SETTINGS = (
    "SET LOCAL statement_timeout = 2000",
    "SET LOCAL lock_timeout = 250",
    "SET LOCAL enable_seqscan = off",
    "SET LOCAL enable_sort = off",
    "SET LOCAL enable_incremental_sort = off",
    "SET LOCAL enable_bitmapscan = off",
)

#: The checks' own control: index scans off and every other plan allowed, so
#: the planner has to choose a sequential or bitmap scan. (With the settings
#: above also off, every plan is penalised alike and the index scan wins.)
WITHOUT_INDEX_SCANS = (
    *LOCAL_SETTINGS[:2],
    "SET LOCAL enable_indexscan = off",
    "SET LOCAL enable_indexonlyscan = off",
)

#: The experiment must still be ended and due: rechecked inside every chunk.
_STILL_DUE = f"""
    EXISTS (
        SELECT 1 FROM {SCHEMA}.experiments x
        WHERE x.id = :e AND x.status IN ('COMPLETED', 'ARCHIVED')
          AND x.updated_at < :cutoff
    )
"""

#: No measurable holdout is active, or ended at or after the cut-off:
#: rechecked inside every chunk. Two clauses, each read through the index on
#: ``is_active``; one clause with ``is_active OR deactivated_at >= :cutoff``
#: reads the whole table.
_NO_HOLDOUT = f"""
    NOT EXISTS (
        SELECT 1 FROM {SCHEMA}.global_holdouts h
        WHERE h.is_active
          AND h.hash_salt <> '{LEGACY_HOLDOUT_SALT}' AND h.activated_at IS NOT NULL
    )
    AND NOT EXISTS (
        SELECT 1 FROM {SCHEMA}.global_holdouts h
        WHERE h.is_active = false AND h.deactivated_at >= :cutoff
          AND h.hash_salt <> '{LEGACY_HOLDOUT_SALT}' AND h.activated_at IS NOT NULL
    )
"""

# Every statement names the experiment as ``(experiment_id, <second column>)
# >= or > (:e, <cursor>) AND experiment_id <= :e`` and orders by both index
# columns. Only the composite index can then serve it with sorting off.
# ``experiment_id = :e`` positions at the experiment's first entry whatever
# the cursor, and with ``ORDER BY`` left out, or with ``= :e`` for
# assignments, the planner may take another index on ``experiment_id`` or on
# ``user_id`` and read every entry before the experiment's.
EVENTS_CHUNK = f"""
DELETE FROM {SCHEMA}.events WHERE id IN (
    SELECT id FROM {SCHEMA}.events
    WHERE (experiment_id, created_at) >= (:e, :last) AND experiment_id <= :e
      AND {_STILL_DUE}
      AND {_NO_HOLDOUT}
    ORDER BY experiment_id, created_at
    LIMIT 1000
    FOR UPDATE SKIP LOCKED
) RETURNING created_at
"""

ASSIGNMENTS_CHUNK = f"""
DELETE FROM {SCHEMA}.assignments WHERE id IN (
    SELECT id FROM {SCHEMA}.assignments
    WHERE (experiment_id, user_id) > (:e, :last) AND experiment_id <= :e
      AND {_STILL_DUE}
      AND {_NO_HOLDOUT}
    ORDER BY experiment_id, user_id
    LIMIT 1000
    FOR UPDATE SKIP LOCKED
) RETURNING user_id
"""

EVENTS_LEFT = f"""
SELECT 1 FROM {SCHEMA}.events
WHERE (experiment_id, created_at) >= (:e, '') AND experiment_id <= :e
ORDER BY experiment_id, created_at
LIMIT 1
"""

ASSIGNMENTS_LEFT = f"""
SELECT 1 FROM {SCHEMA}.assignments
WHERE (experiment_id, user_id) >= (:e, '') AND experiment_id <= :e
ORDER BY experiment_id, user_id
LIMIT 1
"""


def _rows(table: str, experiment: uuid.UUID, start: int, count: int) -> str:
    """INSERT ... SELECT of ``count`` rows of ``experiment``, numbered from
    ``start``; ``created_at`` and ``user_id`` rise with the number."""
    if table == "events":
        return f"""
        INSERT INTO {SCHEMA}.events
            (id, event_type, user_id, experiment_id, created_at, updated_at)
        SELECT gen_random_uuid(), 'purchase', 'u' || lpad(g::text, 6, '0'),
               '{experiment}'::uuid,
               to_char(timestamp '2016-01-01' + g * interval '1 second',
                       'YYYY-MM-DD"T"HH24:MI:SS"+00:00"'),
               now()::timestamp
        FROM generate_series({start}, {start + count - 1}) g
        """
    return f"""
    INSERT INTO {SCHEMA}.assignments
        (id, experiment_id, variant_id, user_id, created_at, updated_at)
    SELECT gen_random_uuid(), '{experiment}'::uuid, v.id,
           'u' || lpad(g::text, 6, '0'), now(), now()
    FROM generate_series({start}, {start + count - 1}) g,
         (SELECT id FROM {SCHEMA}.variants WHERE experiment_id = '{experiment}') v
    """


@pytest.fixture(scope="module", params=["fresh", "stale"])
def database(request, test_db) -> Iterator[Any]:
    """A database of its own, with three ended experiments and their rows.

    ``fresh``: analysed after every row is in. ``stale``: analysed at 1,000
    rows per experiment, then 20,000 more rows of the big one added with
    autovacuum off, so the planner still believes the experiment is small.
    """
    name = f"retention_plans_{uuid.uuid4().hex[:12]}"
    admin = create_engine(
        test_db.url.set(database="postgres"), isolation_level="AUTOCOMMIT"
    )
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    engine = create_engine(test_db.url.set(database=name))

    @event.listens_for(engine, "connect")
    def _search_path(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute(f"SET search_path TO {SCHEMA}")
        cursor.close()

    try:
        with engine.begin() as conn:
            conn.execute(text(f"CREATE SCHEMA {SCHEMA}"))
        Base.metadata.create_all(bind=engine)
        with Session(engine) as session:
            owner = User(
                username="plans",
                email="plans@example.com",
                hashed_password="x",
                role=UserRole.ADMIN,
            )
            session.add(owner)
            session.flush()
            for experiment in (BIG, *OTHERS):
                session.add(
                    Experiment(
                        id=experiment,
                        name=f"plans {experiment}",
                        owner_id=owner.id,
                        status=ExperimentStatus.COMPLETED,
                    )
                )
                session.flush()
                session.add(
                    Variant(
                        experiment_id=experiment,
                        name="control",
                        is_control=True,
                        traffic_allocation=100,
                    )
                )
            session.commit()
        with engine.begin() as conn:
            for table in ("events", "assignments"):
                conn.execute(
                    text(f"ALTER TABLE {SCHEMA}.{table} SET (autovacuum_enabled = off)")
                )
                for experiment in (BIG, *OTHERS):
                    conn.execute(text(_rows(table, experiment, 1, OTHER_ROWS)))
            if request.param == "stale":
                conn.execute(text(f"ANALYZE {SCHEMA}.events"))
                conn.execute(text(f"ANALYZE {SCHEMA}.assignments"))
            for table in ("events", "assignments"):
                conn.execute(
                    text(_rows(table, BIG, OTHER_ROWS + 1, BIG_ROWS - OTHER_ROWS))
                )
        if request.param == "fresh":
            with engine.begin() as conn:
                conn.execute(text(f"ANALYZE {SCHEMA}.events"))
                conn.execute(text(f"ANALYZE {SCHEMA}.assignments"))
        yield engine
    finally:
        engine.dispose()
        with admin.connect() as conn:
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :name"
                ),
                {"name": name},
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        admin.dispose()


def _cursor(engine, table: str, offset: int) -> str:
    """The cursor a chunk starts from after ``offset`` rows of the big one."""
    if offset == 0:
        return ""
    column = "created_at" if table == "events" else "user_id"
    with engine.connect() as conn:
        return conn.execute(
            text(
                f"SELECT {column} FROM {SCHEMA}.{table} WHERE experiment_id = :e "
                f"ORDER BY {column} OFFSET :n LIMIT 1"
            ),
            {"e": BIG, "n": offset},
        ).scalar_one()


def _plan(engine, statement: str, last: str, settings=LOCAL_SETTINGS) -> Dict[str, Any]:
    """The JSON plan of ``statement``, run and rolled back."""
    with engine.connect() as conn:
        with conn.begin() as transaction:
            for setting in settings:
                conn.execute(text(setting))
            plan = conn.execute(
                text(f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {statement}"),
                {"e": BIG, "last": last, "cutoff": "2100-01-01"},
            ).scalar_one()
            transaction.rollback()
    return plan[0]["Plan"]


def _nodes(node: Dict[str, Any]) -> Iterator[Dict[str, Any]]:
    yield node
    for child in node.get("Plans", ()):
        yield from _nodes(child)


def _outer(node: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The node's outer child: never one of its InitPlans or SubPlans."""
    return next(
        (n for n in node.get("Plans", ()) if n.get("Parent Relationship") == "Outer"),
        None,
    )


def _scan(plan: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The statement's own scan: the first scan under the row lock, through
    any gating Result (or, in a plan made with sorting on, Sort) node, by
    outer children only, so never a holdout check's subplan; with no row
    lock, the first scan of the plan."""
    for node in _nodes(plan):
        if node["Node Type"] == "LockRows":
            child = _outer(node)
            while child and not child["Node Type"].endswith("Scan"):
                child = _outer(child)
            return child
    return next((n for n in _nodes(plan) if n["Node Type"].endswith("Scan")), None)


def _buffers(node: Dict[str, Any]) -> int:
    return node.get("Shared Hit Blocks", 0) + node.get("Shared Read Blocks", 0)


def _scan_problems(plan: Dict[str, Any], index: str) -> List[str]:
    """What is wrong with the statement's own scan (``_scan``)."""
    scan = _scan(plan)
    if scan is None or scan["Node Type"] not in ("Index Scan", "Index Only Scan"):
        return [f"scan is {scan and scan['Node Type']}, not an index scan"]
    if scan.get("Index Name") != index:
        return [f"scan reads {scan.get('Index Name')}, not {index}"]
    return []


def _problems(plan: Dict[str, Any], index: str) -> List[str]:
    """What is wrong with ``plan``: every bounded-scan rule it breaks."""
    found = []
    for node in _nodes(plan):
        kind = node["Node Type"]
        if "Seq Scan" in kind or "Bitmap" in kind or "Sort" in kind:
            found.append(f"{node['Node Type']} on {node.get('Relation Name')}")
    return found + _scan_problems(plan, index)


def _version(engine) -> str:
    with engine.connect() as conn:
        return conn.execute(text("SHOW server_version")).scalar_one()


CHUNKS = [
    ("events", EVENTS_CHUNK, EVENTS_INDEX),
    ("assignments", ASSIGNMENTS_CHUNK, ASSIGNMENTS_INDEX),
]
CHECKS = [
    ("events", EVENTS_LEFT, EVENTS_INDEX),
    ("assignments", ASSIGNMENTS_LEFT, ASSIGNMENTS_INDEX),
]


@pytest.mark.parametrize("table,statement,index", CHUNKS, ids=[c[0] for c in CHUNKS])
def test_a_chunk_reads_its_index_and_costs_the_same_deep_in(
    database, table, statement, index
):
    version = _version(database)
    shallow = _plan(database, statement, _cursor(database, table, 0))
    deep = _plan(database, statement, _cursor(database, table, DEEP))
    for where, plan in (("first entry", shallow), (f"{DEEP} in", deep)):
        problems = _problems(plan, index)
        assert not problems, f"PostgreSQL {version}, {table} at {where}: {problems}"
        assert _scan(plan)["Actual Rows"] == 1000, (version, table, where)
    ratio = _buffers(_scan(deep)) / max(_buffers(_scan(shallow)), 1)
    assert ratio <= MAX_DEEP_TO_SHALLOW, (
        f"PostgreSQL {version}, {table}: a chunk {DEEP} entries in reads "
        f"{_buffers(_scan(deep))} buffers, {ratio:.1f} times the "
        f"{_buffers(_scan(shallow))} of one at the first entry"
    )


@pytest.mark.parametrize("table,statement,index", CHECKS, ids=[c[0] for c in CHECKS])
def test_the_check_for_rows_left_reads_its_index(database, table, statement, index):
    problems = _problems(_plan(database, statement, ""), index)
    assert not problems, f"PostgreSQL {_version(database)}, {table}: {problems}"


@pytest.mark.parametrize(
    "table,statement,index",
    CHUNKS + CHECKS,
    ids=["chunk-e", "chunk-a", "left-e", "left-a"],
)
def test_the_checks_refuse_a_plan_made_without_index_scans(
    database, table, statement, index
):
    """The statement's own scan is refused, not only some node of the plan:
    with index scans off, the holdout checks' subplans are sequential scans
    whatever the statement's own scan is."""
    plan = _plan(database, statement, "", WITHOUT_INDEX_SCANS)
    scan = _scan(plan)
    assert scan is not None, f"PostgreSQL {_version(database)}: no scan found"
    assert scan.get("Relation Name") == table, (
        f"PostgreSQL {_version(database)}: the scan read is a "
        f"{scan['Node Type']} on {scan.get('Relation Name')}, not on {table}"
    )
    assert _scan_problems(plan, index), (
        f"PostgreSQL {_version(database)}: a plan with index scans off passed"
    )
