"""Metric library: the library_metrics table, and each metric's link to one

Adds, for #2213, and nothing else:

* the table ``library_metrics``: metrics defined once, to be copied into
  experiments. The BaseModel columns ``id`` (``uuid``, the primary key),
  ``created_at`` and ``updated_at`` (``timestamp``, NOT NULL, with
  ``ix_<schema>_library_metrics_created_at``), and

  - ``name`` and ``event_name`` (``varchar(100)``, NOT NULL), and
    ``description`` (``text``);
  - ``metric_type`` (``varchar(20)``, NOT NULL), with
    ``check_library_metric_type``: ``conversion``, ``revenue``, ``count``,
    ``duration`` or ``custom``;
  - ``lower_is_better`` (``boolean``, NOT NULL);
  - ``conversion_window_hours`` (``integer``), with
    ``check_library_metric_conversion_window``: NULL, or a whole number of
    hours from 1 to 8760, as a metric's own check;
  - ``archived_at`` (``timestamptz``);
  - ``uq_library_metrics_active_name``: a partial UNIQUE index on
    ``lower(btrim(name))`` WHERE ``archived_at IS NULL``.

  It references no table.
* ``metrics.library_metric_id`` (``uuid``, nullable): no foreign key, no
  index and no default.

The same names, types and conditions as the models (``LibraryMetric`` in
``backend/app/models/library_metric.py`` and ``Metric.library_metric_id`` in
``backend/app/models/experiment.py``), so autogenerate stays empty.

**Storage only, and expand only.** No data step: the table is empty and the
column is NULL on every row, and adding a nullable column with no default
rewrites no row. Nothing reads or writes either yet. The previous release names
neither, so its inserts store NULL and its updates keep what is stored. Each
step runs only when its object is absent: a schema built by
``db/bootstrap.py``'s ``create_all`` already has every one, and the transition
tests rewind such a schema's ``alembic_version`` and replay the chain from
there. The existence checks read ``pg_catalog`` only, before either bound is
set.

**Two bounded waits.** Each block sits between ``SET LOCAL lock_timeout`` at
its bound and ``SET LOCAL lock_timeout TO DEFAULT``, so no later revision
inherits a bound:

1. creating the table and its two indexes, at ``_TABLE_LOCK_TIMEOUT``
   (``'250ms'``): the table references nothing, so the only wait is behind
   another session's uncommitted creation of a table of that name;
2. adding the column, at ``_METRICS_LOCK_TIMEOUT`` (``'500ms'``): it takes
   ACCESS EXCLUSIVE on ``metrics``, behind any session that has read that table
   and not ended its transaction, a results request among them. Readers of
   ``metrics`` queue behind it until the upgrade commits. It is the last
   statement, so ``metrics`` is held for as short a time as it can be.

The declared bound, 0.75 s, is their sum: this revision's entry in
``backend/tests/unit/db/test_upgrade_lock_budget.py``. A lock timeout (SQLSTATE
55P03) or a deadlock (40P01) in either block refuses the upgrade with
``_lock_refusal()``, which names the table and the bound. ``upgrade heads``
runs every pending revision in one transaction (``env.py`` sets no
``transaction_per_migration``), so the refusal rolls back every revision of
that run: nothing is applied, and running the upgrade again is the whole
remedy. Any other error is raised as it was.

**The downgrade drops the column, then the table**: every metric's link to a
library metric, then every library metric. Every metric stays, with every
other column. It does not refuse over data, and nothing restores what it
drops: an upgrade afterwards creates the table empty and adds the column
empty. The column is dropped under ``_METRICS_LOCK_TIMEOUT``, the table, with
its checks and indexes, under ``_TABLE_LOCK_TIMEOUT``, each by name and only
when present. A lock timeout or a deadlock refuses it with
``_downgrade_lock_refusal()``: nothing is changed, and it is run again. The
dropped column is named in ``downgrade()`` itself, so
``test_documented_downgrade_targets.py``, which reads ``drop_column`` calls
there, sees this downgrade.

**Offline mode is refused** in both directions: each reads the catalog before
it changes anything, so neither can be emitted as SQL.

No application import: a migration stays what it was the day it was written.

Core chain, extending the core head ``t2217_alert_hooks`` (#2217). Nothing
here touches a module table, so a full checkout still has exactly two heads:
this revision and the modules branch's head (``modules_0006_saml_requests``).

Revision ID: t2213_metric_library
Revises: t2217_alert_hooks
Create Date: 2026-11-30
"""

import os
from typing import Callable, Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "t2213_metric_library"
down_revision: Union[str, None] = "t2217_alert_hooks"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# The schema name comes from the deployment's own environment, never from a
# request.
_SCHEMA = os.environ.get("POSTGRES_SCHEMA", "experimentation")

_TABLE = "library_metrics"
_TYPE_CHECK = "check_library_metric_type"
#: The check, as the model writes it: ``MetricType``'s values, lowercase.
_TYPE_CHECK_SQL = (
    "metric_type IN ('conversion', 'revenue', 'count', 'duration', 'custom')"
)
_WINDOW_CHECK = "check_library_metric_conversion_window"
#: The check, as the model writes it. 8760 hours is 365 days.
_WINDOW_CHECK_SQL = (
    "conversion_window_hours IS NULL OR conversion_window_hours BETWEEN 1 AND 8760"
)
_NAME_INDEX = "uq_library_metrics_active_name"
_NAME_INDEX_EXPRESSION = "lower(btrim(name))"
_NAME_INDEX_WHERE = "archived_at IS NULL"

_METRICS = "metrics"
_COLUMN = "library_metric_id"

#: The bound on each wait for the table, in both directions. Never "0":
#: PostgreSQL reads 0 as no timeout at all.
_TABLE_LOCK_TIMEOUT = "250ms"
#: The bound on each wait for ``metrics``, in both directions.
_METRICS_LOCK_TIMEOUT = "500ms"

#: What ends a wait for a lock, in every block of both directions: a lock
#: timeout (55P03) or a deadlock (40P01).
_LOCK_REFUSED = ("55P03", "40P01")

_OFFLINE_REFUSAL = (
    "t2213_metric_library reads the catalog before it changes anything, so it "
    "cannot be emitted as SQL; run it online (without --sql)."
)


def _created_index() -> str:
    """BaseModel's index on ``created_at``, which names the schema."""
    return f"ix_{_SCHEMA}_{_TABLE}_created_at"


def _pgcode(exc: BaseException) -> Union[str, None]:
    return getattr(getattr(exc, "orig", None), "pgcode", None)


#: What each block's refusal says could not be done, keyed by the table it
#: waits for. ``{schema}`` is filled in when the refusal is raised.
_UPGRADE_WAITS = {
    _TABLE: f"a lock it needs to create {{schema}}.{_TABLE}",
    _METRICS: (
        f"the lock it needs on {{schema}}.{_METRICS} to add the column {_COLUMN}"
    ),
}
_DOWNGRADE_WAITS = {
    _METRICS: (
        f"the lock it needs on {{schema}}.{_METRICS} to drop the column {_COLUMN}"
    ),
    _TABLE: f"the lock it needs on {{schema}}.{_TABLE} to drop that table",
}
#: Each block's bound, keyed the same way.
_BOUNDS = {_TABLE: _TABLE_LOCK_TIMEOUT, _METRICS: _METRICS_LOCK_TIMEOUT}


def _lock_refusal(table: str) -> str:
    return "\n".join(
        [
            f"Refusing to upgrade schema {_SCHEMA}: t2213_metric_library could not "
            f"take {_UPGRADE_WAITS[table].format(schema=_SCHEMA)}, because another "
            f"session held it (this step's bound is {_BOUNDS[table]}).",
            "Nothing was applied: every revision of this upgrade was rolled "
            "back, and the database is still at the revisions it had before. "
            "Run the upgrade again.",
        ]
    )


def _downgrade_lock_refusal(table: str) -> str:
    return "\n".join(
        [
            f"Refusing to downgrade schema {_SCHEMA}: t2213_metric_library could "
            f"not take {_DOWNGRADE_WAITS[table].format(schema=_SCHEMA)}, because "
            f"another session held it (this step's bound is {_BOUNDS[table]}).",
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


def _column_exists() -> bool:
    """Whether ``metrics`` has the column, from the catalog."""
    found = op.get_bind().execute(
        sa.text(
            "SELECT 1 FROM pg_catalog.pg_attribute a "
            "JOIN pg_catalog.pg_class c ON c.oid = a.attrelid "
            "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = :schema AND c.relname = :table "
            "AND a.attname = :column AND a.attnum > 0 AND NOT a.attisdropped"
        ),
        {"schema": _SCHEMA, "table": _METRICS, "column": _COLUMN},
    )
    return found.first() is not None


def _bounded(table: str, steps: Callable[[], None], refusal: str) -> None:
    """Run *steps* with ``lock_timeout`` at *table*'s bound, then put it back.

    A lock timeout or a deadlock becomes *refusal*; any other error is raised
    as it was.
    """
    bind = op.get_bind()
    bind.execute(sa.text(f"SET LOCAL lock_timeout = '{_BOUNDS[table]}'"))  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text
    try:
        steps()
    except sa.exc.OperationalError as exc:
        if _pgcode(exc) in _LOCK_REFUSED:
            raise RuntimeError(refusal) from None
        raise
    bind.execute(sa.text("SET LOCAL lock_timeout TO DEFAULT"))


def upgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError(_OFFLINE_REFUSAL)
    create_table = not _relation_exists(_TABLE, "r")
    create_created_index = not _relation_exists(_created_index(), "i")
    create_name_index = not _relation_exists(_NAME_INDEX, "i")
    add_column = not _column_exists()

    def create() -> None:
        if create_table:
            op.create_table(
                _TABLE,
                sa.Column("name", sa.String(length=100), nullable=False),
                sa.Column("description", sa.Text(), nullable=True),
                sa.Column("event_name", sa.String(length=100), nullable=False),
                sa.Column("metric_type", sa.String(length=20), nullable=False),
                sa.Column("lower_is_better", sa.Boolean(), nullable=False),
                sa.Column("conversion_window_hours", sa.Integer(), nullable=True),
                sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
                # BaseModel's columns, after the model's own, as the model
                # orders them.
                sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
                sa.Column("created_at", sa.DateTime(), nullable=False),
                sa.Column("updated_at", sa.DateTime(), nullable=False),
                sa.CheckConstraint(_TYPE_CHECK_SQL, name=_TYPE_CHECK),
                sa.CheckConstraint(_WINDOW_CHECK_SQL, name=_WINDOW_CHECK),
                sa.PrimaryKeyConstraint("id"),
                schema=_SCHEMA,
            )
        if create_created_index:
            op.create_index(
                _created_index(), _TABLE, ["created_at"], unique=False, schema=_SCHEMA
            )
        if create_name_index:
            op.create_index(
                _NAME_INDEX,
                _TABLE,
                [sa.text(_NAME_INDEX_EXPRESSION)],
                unique=True,
                schema=_SCHEMA,
                postgresql_where=sa.text(_NAME_INDEX_WHERE),
            )

    def add() -> None:
        op.add_column(
            _METRICS,
            sa.Column(_COLUMN, postgresql.UUID(as_uuid=True), nullable=True),
            schema=_SCHEMA,
        )

    if create_table or create_created_index or create_name_index:
        _bounded(_TABLE, create, _lock_refusal(_TABLE))
    if add_column:
        _bounded(_METRICS, add, _lock_refusal(_METRICS))


def downgrade() -> None:
    """Drops ``metrics.library_metric_id``, every metric's link to a library
    metric, then the table ``library_metrics``, every library metric. Every
    metric stays. Does not refuse over data; nothing restores what it drops. A
    lock it cannot take refuses it, with nothing changed."""
    if op.get_context().as_sql:
        raise RuntimeError(_OFFLINE_REFUSAL)
    drop_column = _column_exists()
    drop_table = _relation_exists(_TABLE, "r")
    if drop_column:
        _bounded(
            _METRICS,
            lambda: op.drop_column(_METRICS, _COLUMN, schema=_SCHEMA),
            _downgrade_lock_refusal(_METRICS),
        )
    if drop_table:
        _bounded(
            _TABLE,
            lambda: op.drop_table(_TABLE, schema=_SCHEMA),
            _downgrade_lock_refusal(_TABLE),
        )
