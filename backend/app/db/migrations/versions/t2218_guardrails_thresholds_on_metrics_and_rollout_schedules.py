"""Guardrails: the table of harm thresholds on experiment metrics and rollout schedules

Adds the table ``guardrails`` (#2218), and nothing else:

* ``id`` (``uuid``, the primary key ``guardrails_pkey``), ``created_at`` and
  ``updated_at`` (``timestamp``, NOT NULL), and
  ``ix_<schema>_guardrails_created_at`` on ``(created_at)``: the columns every
  table built on the models' base has;
* ``metric_id`` (``uuid``, nullable), with ``guardrails_metric_id_fkey``,
  referencing ``metrics.id`` ON DELETE CASCADE, and ``uq_guardrails_metric_id``,
  UNIQUE ``(metric_id)``;
* ``rollout_schedule_id`` (``uuid``, nullable), with
  ``guardrails_rollout_schedule_id_fkey``, referencing ``rollout_schedules.id``
  ON DELETE CASCADE, and ``ix_guardrails_rollout_schedule_id`` on
  ``(rollout_schedule_id)``;
* ``check_guardrail_one_parent``: exactly one of ``metric_id`` and
  ``rollout_schedule_id`` is set;
* ``name`` and ``event_name`` (``varchar(100)``), ``metric_type``
  (``varchar(20)``) and ``lower_is_better`` (``boolean``), all nullable;
* ``max_harm_percent`` (``double precision``, NOT NULL);
* ``action`` (``varchar(20)``, NOT NULL DEFAULT ``'alert'``);
* ``min_users`` (``integer``, NOT NULL DEFAULT ``1000``);
* ``state`` (``varchar(20)``, NOT NULL DEFAULT ``'not_measured'``);
* ``reason`` (``varchar(32)``, DEFAULT ``'not_checked_yet'``);
* ``checked_at`` and ``acted_at`` (``timestamptz``), ``measured_stage_id``
  (``uuid``, no foreign key), ``reading`` (``jsonb``), ``alerted``
  (``varchar(64)``) and ``action_result`` (``varchar(32)``), all nullable.

The same names, types and defaults as the model
(``backend/app/models/guardrail.py``).

**Expand only, and no data step.** No existing table gains or loses a column,
a constraint or an index, and no row is written: the table starts empty and
nothing reads or writes it yet, so the previous release runs against this
schema unchanged. Deleting a metric, an experiment, a rollout schedule or a
flag deletes its guardrails with it (ON DELETE CASCADE), so the previous
release's deletes, and a draft's metrics replaced by a PUT, go through. Each
step runs only when its object is absent: a schema built by
``db/bootstrap.py``'s ``create_all`` already has every one, and the transition
tests rewind such a schema's ``alembic_version`` and replay the chain from
there. The catalog is read, from ``pg_catalog`` only, before each bound is set.

**Two bounded waits, each on one existing table.** The two foreign keys take
SHARE ROW EXCLUSIVE on the table each references, each in its own block of
``SET LOCAL lock_timeout`` ... ``SET LOCAL lock_timeout TO DEFAULT``, so no
later revision inherits a bound:

1. ``_METRICS_LOCK_TIMEOUT`` (500 ms): creating the table, with its foreign
   key to ``metrics``, its unique constraint and its check, then its two
   indexes, which are on the new table only;
2. ``_SCHEDULES_LOCK_TIMEOUT`` (500 ms): adding the foreign key to
   ``rollout_schedules``.

Each waits behind a session writing to its table, or a vacuum, analyze or
schema change of it; reads of either table are not blocked. Each bound is under
PostgreSQL's default ``deadlock_timeout`` (1 s), the wait after which an
autovacuum in the way would be cancelled, so an autovacuum of either table
ends the wait in the refusal, and the upgrade is run again. Validating a new
foreign key scans only the new, empty table. The declared bound, 1 s, is
their sum: this revision's entry in
``backend/tests/unit/db/test_upgrade_lock_budget.py``. Once taken, both locks
are held until the upgrade commits: until then a session writing to
``metrics`` or ``rollout_schedules`` waits, reads go on. ``upgrade heads``
runs every pending revision in one transaction (``env.py`` sets no
``transaction_per_migration``), so this revision, run first, holds them
through every later revision of the same run.

A lock timeout (SQLSTATE 55P03) or a deadlock (40P01) in either block refuses
the upgrade with ``_lock_refusal()``; any other error is raised as it was. The
refusal rolls back every revision of that run: nothing is applied, and
running the upgrade again is the whole remedy.

**The downgrade drops the table, and every guardrail with it**, in two blocks
mirroring the upgrade, each only when its object is present: the foreign key
to ``rollout_schedules`` (``_SCHEDULES_LOCK_TIMEOUT``), then the table
(``_METRICS_LOCK_TIMEOUT``). Each takes ACCESS EXCLUSIVE on the table it
references, as well as on ``guardrails``. It does not refuse over data, and
nothing restores the guardrails: an upgrade afterwards creates the table
empty. A lock timeout or a deadlock refuses it with
``_downgrade_lock_refusal()``, whose text for each block names every table the
block locks: nothing is changed, and it is run again.
``test_documented_downgrade_targets.py`` reads only ``drop_column`` calls, so
``test_guardrails_downgrade_docs.py`` holds the documents to this drop by the
revision's id.

**Offline mode is refused** in both directions: each reads the catalog
before it changes anything, so neither can be emitted as SQL.

No application import: a migration stays what it was the day it was written.

Core chain, extending the core head ``t1932_experiment_coverage`` (#1932). Nothing
here touches a module table, so a full checkout still has exactly two heads:
this revision and the modules branch's head (``modules_0006_saml_requests``).

Revision ID: t2218_guardrails
Revises: t1932_experiment_coverage
Create Date: 2026-11-30
"""

import os
from typing import Callable, Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "t2218_guardrails"
down_revision: Union[str, None] = "t1932_experiment_coverage"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# The schema name comes from the deployment's own environment, never from a
# request.
_SCHEMA = os.environ.get("POSTGRES_SCHEMA", "experimentation")

_TABLE = "guardrails"
_METRICS = "metrics"
_SCHEDULES = "rollout_schedules"
_METRIC_FOREIGN_KEY = "guardrails_metric_id_fkey"
_SCHEDULE_FOREIGN_KEY = "guardrails_rollout_schedule_id_fkey"
_METRIC_UNIQUE = "uq_guardrails_metric_id"
_ONE_PARENT_CHECK = "check_guardrail_one_parent"
_ONE_PARENT_CHECK_SQL = "(metric_id IS NULL) <> (rollout_schedule_id IS NULL)"
_SCHEDULE_INDEX = "ix_guardrails_rollout_schedule_id"
#: The index the models' base puts on ``created_at``; SQLAlchemy names it from
#: the schema, the table and the column.
_CREATED_AT_INDEX = f"ix_{_SCHEMA}_guardrails_created_at"

#: The bound on each wait, per table. Never "0": PostgreSQL reads 0 as no
#: timeout at all. Their sum is the 1 s the budget map declares.
_METRICS_LOCK_TIMEOUT = "500ms"
_SCHEDULES_LOCK_TIMEOUT = "500ms"

#: What ends a wait for a lock, in every block of both directions: a lock
#: timeout (55P03) or a deadlock (40P01).
_LOCK_REFUSED = ("55P03", "40P01")

_OFFLINE_REFUSAL = (
    "t2218_guardrails reads the catalog before it changes anything, so it "
    "cannot be emitted as SQL; run it online (without --sql)."
)

#: (bound, what the lock is for) per table, upgrading. Each block waits for
#: one lock on an existing table.
_UPGRADE_WAITS = {
    _METRICS: (_METRICS_LOCK_TIMEOUT, f"to create {_TABLE}, which references it"),
    _SCHEDULES: (
        _SCHEDULES_LOCK_TIMEOUT,
        f"to add {_SCHEDULE_FOREIGN_KEY}, the foreign key from {_TABLE} to it",
    ),
}
#: (bound, the lock the refusal says could not be taken) per table, and
#: downgrading: dropping the foreign key locks ``guardrails`` and
#: ``rollout_schedules``, and dropping the table locks ``guardrails`` and
#: ``metrics``, so each block's text names both of its tables. ``{schema}`` is
#: filled in when the refusal is raised.
_DOWNGRADE_WAITS = {
    _SCHEDULES: (
        _SCHEDULES_LOCK_TIMEOUT,
        f"a lock it needs to drop {_SCHEDULE_FOREIGN_KEY} (on {{schema}}.{_TABLE}, "
        f"or on {{schema}}.{_SCHEDULES}, which it references)",
    ),
    _METRICS: (
        _METRICS_LOCK_TIMEOUT,
        f"a lock it needs to drop {{schema}}.{_TABLE} (on that table, or on "
        f"{{schema}}.{_METRICS}, which it references)",
    ),
}


def _pgcode(exc: BaseException) -> Union[str, None]:
    return getattr(getattr(exc, "orig", None), "pgcode", None)


def _lock_refusal(table: str) -> str:
    bound, purpose = _UPGRADE_WAITS[table]
    return "\n".join(
        [
            f"Refusing to upgrade schema {_SCHEMA}: t2218_guardrails could not "
            f"take the lock it needs on {_SCHEMA}.{table} {purpose}, because "
            f"another session held it (this step's bound is {bound}).",
            "Nothing was applied: every revision of this upgrade was rolled "
            "back, and the database is still at the revisions it had before. "
            "Run the upgrade again.",
        ]
    )


def _downgrade_lock_refusal(table: str) -> str:
    bound, lock = _DOWNGRADE_WAITS[table]
    return "\n".join(
        [
            f"Refusing to downgrade schema {_SCHEMA}: t2218_guardrails could not "
            f"take {lock.format(schema=_SCHEMA)}, because another session held "
            f"it (this step's bound is {bound}).",
            "Nothing was changed: every revision of this downgrade was rolled "
            "back, and the database is still at the revisions it had before. "
            "Run the downgrade again.",
        ]
    )


def _relation_exists(name: str, kind: str) -> bool:
    """Whether *name* is a relation of *kind* in the schema, from the catalog."""
    found = op.get_bind().execute(
        sa.text(
            "SELECT 1 FROM pg_catalog.pg_class c "
            "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = :schema AND c.relname = :name AND c.relkind = :kind"
        ),
        {"schema": _SCHEMA, "name": name, "kind": kind},
    )
    return found.first() is not None


def _constraint_exists(table: str, name: str) -> bool:
    """Whether *table* has the constraint *name*, from the catalog."""
    found = op.get_bind().execute(
        sa.text(
            "SELECT 1 FROM pg_catalog.pg_constraint k "
            "JOIN pg_catalog.pg_class c ON c.oid = k.conrelid "
            "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = :schema AND c.relname = :table AND k.conname = :name"
        ),
        {"schema": _SCHEMA, "table": table, "name": name},
    )
    return found.first() is not None


def _bounded(bound: str, steps: Callable[[], None], refusal: str) -> None:
    """Run *steps* with ``lock_timeout`` at *bound*, then put it back.

    A lock timeout or a deadlock becomes *refusal*; any other error is raised
    as it was.
    """
    bind = op.get_bind()
    bind.execute(sa.text(f"SET LOCAL lock_timeout = '{bound}'"))  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text
    try:
        steps()
    except sa.exc.OperationalError as exc:
        if _pgcode(exc) in _LOCK_REFUSED:
            raise RuntimeError(refusal) from None
        raise
    bind.execute(sa.text("SET LOCAL lock_timeout TO DEFAULT"))


def _create_table() -> None:
    """The table, with its key, its foreign key to ``metrics``, its unique
    constraint and its check."""
    op.create_table(
        _TABLE,
        sa.Column("metric_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("rollout_schedule_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("name", sa.String(length=100), nullable=True),
        sa.Column("event_name", sa.String(length=100), nullable=True),
        sa.Column("metric_type", sa.String(length=20), nullable=True),
        sa.Column("lower_is_better", sa.Boolean(), nullable=True),
        sa.Column("max_harm_percent", sa.Float(), nullable=False),
        sa.Column(
            "action",
            sa.String(length=20),
            server_default=sa.text("'alert'"),
            nullable=False,
        ),
        sa.Column(
            "min_users", sa.Integer(), server_default=sa.text("1000"), nullable=False
        ),
        sa.Column(
            "state",
            sa.String(length=20),
            server_default=sa.text("'not_measured'"),
            nullable=False,
        ),
        sa.Column(
            "reason",
            sa.String(length=32),
            server_default=sa.text("'not_checked_yet'"),
            nullable=True,
        ),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("measured_stage_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("reading", postgresql.JSONB(), nullable=True),
        sa.Column("alerted", sa.String(length=64), nullable=True),
        sa.Column("acted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("action_result", sa.String(length=32), nullable=True),
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(
            ["metric_id"],
            [f"{_SCHEMA}.{_METRICS}.id"],
            name=_METRIC_FOREIGN_KEY,
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("metric_id", name=_METRIC_UNIQUE),
        sa.CheckConstraint(_ONE_PARENT_CHECK_SQL, name=_ONE_PARENT_CHECK),
        schema=_SCHEMA,
    )


def upgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError(_OFFLINE_REFUSAL)

    create_table = not _relation_exists(_TABLE, "r")
    create_created_at_index = not _relation_exists(_CREATED_AT_INDEX, "i")
    create_schedule_index = not _relation_exists(_SCHEDULE_INDEX, "i")
    if create_table or create_created_at_index or create_schedule_index:

        def create() -> None:
            if create_table:
                _create_table()
            if create_created_at_index:
                op.create_index(
                    _CREATED_AT_INDEX,
                    _TABLE,
                    ["created_at"],
                    unique=False,
                    schema=_SCHEMA,
                )
            if create_schedule_index:
                op.create_index(
                    _SCHEDULE_INDEX,
                    _TABLE,
                    ["rollout_schedule_id"],
                    unique=False,
                    schema=_SCHEMA,
                )

        _bounded(_METRICS_LOCK_TIMEOUT, create, _lock_refusal(_METRICS))

    if not _constraint_exists(_TABLE, _SCHEDULE_FOREIGN_KEY):
        _bounded(
            _SCHEDULES_LOCK_TIMEOUT,
            lambda: op.create_foreign_key(
                _SCHEDULE_FOREIGN_KEY,
                _TABLE,
                _SCHEDULES,
                ["rollout_schedule_id"],
                ["id"],
                source_schema=_SCHEMA,
                referent_schema=_SCHEMA,
                ondelete="CASCADE",
            ),
            _lock_refusal(_SCHEDULES),
        )


def downgrade() -> None:
    """Drops ``guardrails_rollout_schedule_id_fkey``, then the table
    ``guardrails`` and every guardrail in it. No other table loses anything.
    Does not refuse over data; nothing restores the guardrails, and an upgrade
    afterwards creates the table empty. A lock it cannot take refuses it, with
    nothing changed."""
    if op.get_context().as_sql:
        raise RuntimeError(_OFFLINE_REFUSAL)

    if _constraint_exists(_TABLE, _SCHEDULE_FOREIGN_KEY):
        _bounded(
            _SCHEDULES_LOCK_TIMEOUT,
            lambda: op.drop_constraint(
                _SCHEDULE_FOREIGN_KEY, _TABLE, schema=_SCHEMA, type_="foreignkey"
            ),
            _downgrade_lock_refusal(_SCHEDULES),
        )
    if _relation_exists(_TABLE, "r"):
        _bounded(
            _METRICS_LOCK_TIMEOUT,
            lambda: op.drop_table(_TABLE, schema=_SCHEMA),
            _downgrade_lock_refusal(_METRICS),
        )
