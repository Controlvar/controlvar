"""Metric kinds: a kind, definition, delay and lookback per metric, and an activation event

Adds, for #2599, and nothing else:

* ``experiments.activation_event_name`` (``varchar(100)``, nullable);
* on ``metrics`` and on ``library_metrics``, each:

  - ``kind`` (``varchar(20)``, nullable): NULL means the stored
    ``metric_type``, as today;
  - ``definition`` (``jsonb``, nullable);
  - ``delay_hours`` and ``lookback_hours`` (``integer``, nullable);
  - three checks: ``delay_hours`` is NULL or a whole number of hours from 1 to
    8760, ``lookback_hours`` likewise, and a lookback is never stored with a
    conversion window (``lookback_hours IS NULL OR conversion_window_hours IS
    NULL``). On ``metrics`` they are ``check_metric_delay``,
    ``check_metric_lookback`` and
    ``check_metric_lookback_without_conversion_window``; on
    ``library_metrics``, ``check_library_metric_delay``,
    ``check_library_metric_lookback`` and
    ``check_library_metric_lookback_without_conversion_window``. 8760 hours
    (365 days) is the conversion window's own bound.

No default and no index on any of them, no enum label (``metric_type`` keeps
the labels it has) and no change to an existing check. The same names, types
and conditions as the models (``Experiment.activation_event_name`` and the
four columns and three checks of ``Metric`` in
``backend/app/models/experiment.py`` and of ``LibraryMetric`` in
``backend/app/models/library_metric.py``), so autogenerate stays empty.

**Storage only, and expand only.** No data step: every new column is NULL on
every row, and adding a nullable column with no default rewrites no row. Each
check holds on every existing row and is validated as it is added, which reads
the table once under the lock its statement already holds. Nothing reads or
writes any of the columns yet. The previous release names none of them, so
its inserts store NULL and its updates keep what is stored. Each column and
each check is added only when it is absent: a schema built by
``db/bootstrap.py``'s ``create_all`` already has every one, and the transition
tests rewind such a schema's ``alembic_version`` and replay the chain from
there. The existence checks read ``pg_catalog`` only, every one of them before
the first bound is set.

**Three bounded waits, one block for each table, in this order:**

1. ``experiments``, at ``_EXPERIMENTS_LOCK_TIMEOUT`` (``'500ms'``);
2. ``metrics``, at ``_METRICS_LOCK_TIMEOUT`` (``'500ms'``);
3. ``library_metrics``, at ``_LIBRARY_METRICS_LOCK_TIMEOUT`` (``'250ms'``).

Each block is one ``ALTER TABLE`` (every column and check that table lacks)
between ``SET LOCAL lock_timeout`` at its bound and ``SET LOCAL lock_timeout TO
DEFAULT``, so no later revision inherits a bound. Each takes ACCESS EXCLUSIVE
on its table, behind any session that has read it and not ended its
transaction. ``experiments`` comes before ``metrics``, the order the results
routes read them in. The declared bound, 1.25 s, is the three bounds' sum:
this revision's entry in ``backend/tests/unit/db/test_upgrade_lock_budget.py``.

**The waits run inside ``t2598_decision_criteria``'s hold.** 0.53.0's
``upgrade heads`` runs ``t2598_decision_criteria`` and then this revision in
one transaction (``env.py`` sets no ``transaction_per_migration``).
``t2598_decision_criteria`` takes ACCESS EXCLUSIVE on ``experiments`` and keeps
it until the run commits, so this revision's first block waits for nothing,
and its other two wait while ``experiments`` stays held. A read of
``experiments``, each assignment's first, can so wait through
``t2598_decision_criteria``'s 0.5 s and then this revision's 0.5 s on
``metrics`` and 0.25 s on ``library_metrics``: 1.25 s in all. From a database
already at ``t2598_decision_criteria`` the first block is the wait for
``experiments``, and the most is the same 1.25 s.

A lock timeout (SQLSTATE 55P03) or a deadlock (40P01) in any block refuses the
upgrade with ``_lock_refusal()``, which names the table, the columns and the
bound. The run is one transaction, so the refusal rolls back every revision of
that run, ``t2598_decision_criteria`` among them: nothing is applied, and
running the upgrade again is the whole remedy. Any other error is raised as it
was.

**The downgrade drops every column this revision adds, and every value stored
in them**: each experiment's activation event, and each metric's and library
metric's kind, definition, delay and lookback. Dropping a column drops the
checks on it. Every experiment, metric and library metric stays, with every
other column. It does not refuse over data, and nothing restores what it
drops: an upgrade afterwards adds every column empty. It takes the three
tables in the same order under the same bounds, each column dropped by name
and only when present; a lock timeout or a deadlock refuses it with
``_downgrade_lock_refusal()``: nothing is changed, and it is run again. The
dropped columns are named in ``downgrade()`` itself, so
``test_documented_downgrade_targets.py``, which reads ``drop_column`` calls
there, sees this downgrade.

**Offline mode is refused** in both directions: each reads the catalog before
it changes anything, so neither can be emitted as SQL.

No application import: a migration stays what it was the day it was written.

Core chain, extending the core head ``t2598_decision_criteria`` (#2598).
Nothing here touches a module table, so a full checkout still has exactly two
heads: this revision and the modules branch's head
(``modules_0007_sso_client_secret``).

Revision ID: t2599_metric_kinds
Revises: t2598_decision_criteria
Create Date: 2026-12-22
"""

import os
from typing import Callable, Dict, List, Sequence, Tuple, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "t2599_metric_kinds"
down_revision: Union[str, None] = "t2598_decision_criteria"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# The schema name comes from the deployment's own environment, never from a
# request.
_SCHEMA = os.environ.get("POSTGRES_SCHEMA", "experimentation")

_EXPERIMENTS = "experiments"
_METRICS = "metrics"
_LIBRARY_METRICS = "library_metrics"
#: The tables, in the order both directions take them.
_TABLES = (_EXPERIMENTS, _METRICS, _LIBRARY_METRICS)

#: The bound on each table's wait, in both directions. Never "0": PostgreSQL
#: reads 0 as no timeout at all.
_EXPERIMENTS_LOCK_TIMEOUT = "500ms"
_METRICS_LOCK_TIMEOUT = "500ms"
_LIBRARY_METRICS_LOCK_TIMEOUT = "250ms"
_BOUNDS = {
    _EXPERIMENTS: _EXPERIMENTS_LOCK_TIMEOUT,
    _METRICS: _METRICS_LOCK_TIMEOUT,
    _LIBRARY_METRICS: _LIBRARY_METRICS_LOCK_TIMEOUT,
}

_ACTIVATION = "activation_event_name"
#: A metric's four columns, the same on both tables, with their types, in the
#: order the upgrade adds them; the downgrade drops them in the reverse order.
_METRIC_COLUMNS = (
    ("kind", "VARCHAR(20)"),
    ("definition", "JSONB"),
    ("delay_hours", "INTEGER"),
    ("lookback_hours", "INTEGER"),
)
_COLUMNS: Dict[str, Tuple[Tuple[str, str], ...]] = {
    _EXPERIMENTS: ((_ACTIVATION, "VARCHAR(100)"),),
    _METRICS: _METRIC_COLUMNS,
    _LIBRARY_METRICS: _METRIC_COLUMNS,
}

#: The checks, as the models write them. 8760 hours is 365 days, the
#: conversion window's own bound.
_DELAY_SQL = "delay_hours IS NULL OR delay_hours BETWEEN 1 AND 8760"
_LOOKBACK_SQL = "lookback_hours IS NULL OR lookback_hours BETWEEN 1 AND 8760"
_LOOKBACK_WITHOUT_WINDOW_SQL = (
    "lookback_hours IS NULL OR conversion_window_hours IS NULL"
)
_CHECKS: Dict[str, Tuple[Tuple[str, str], ...]] = {
    _EXPERIMENTS: (),
    _METRICS: (
        ("check_metric_delay", _DELAY_SQL),
        ("check_metric_lookback", _LOOKBACK_SQL),
        (
            "check_metric_lookback_without_conversion_window",
            _LOOKBACK_WITHOUT_WINDOW_SQL,
        ),
    ),
    _LIBRARY_METRICS: (
        ("check_library_metric_delay", _DELAY_SQL),
        ("check_library_metric_lookback", _LOOKBACK_SQL),
        (
            "check_library_metric_lookback_without_conversion_window",
            _LOOKBACK_WITHOUT_WINDOW_SQL,
        ),
    ),
}

#: What ends a wait for a lock, in every block of both directions: a lock
#: timeout (55P03) or a deadlock (40P01).
_LOCK_REFUSED = ("55P03", "40P01")

_OFFLINE_REFUSAL = (
    "t2599_metric_kinds reads the catalog before it adds or drops anything, so "
    "it cannot be emitted as SQL; run it online (without --sql)."
)

#: What each block's refusal says could not be done, keyed by the table it
#: waits for. ``{schema}`` is filled in when the refusal is raised.
_UPGRADE_WAITS = {
    _EXPERIMENTS: (
        f"the lock it needs on {{schema}}.{_EXPERIMENTS} to add the column "
        f"{_ACTIVATION}"
    ),
    _METRICS: (
        f"the lock it needs on {{schema}}.{_METRICS} to add the columns kind, "
        "definition, delay_hours and lookback_hours and their checks"
    ),
    _LIBRARY_METRICS: (
        f"the lock it needs on {{schema}}.{_LIBRARY_METRICS} to add the columns "
        "kind, definition, delay_hours and lookback_hours and their checks"
    ),
}
_DOWNGRADE_WAITS = {
    _EXPERIMENTS: (
        f"the lock it needs on {{schema}}.{_EXPERIMENTS} to drop the column "
        f"{_ACTIVATION}"
    ),
    _METRICS: (
        f"the lock it needs on {{schema}}.{_METRICS} to drop the columns "
        "lookback_hours, delay_hours, definition and kind"
    ),
    _LIBRARY_METRICS: (
        f"the lock it needs on {{schema}}.{_LIBRARY_METRICS} to drop the columns "
        "lookback_hours, delay_hours, definition and kind"
    ),
}


def _pgcode(exc: BaseException) -> Union[str, None]:
    return getattr(getattr(exc, "orig", None), "pgcode", None)


def _lock_refusal(table: str) -> str:
    return "\n".join(
        [
            f"Refusing to upgrade schema {_SCHEMA}: t2599_metric_kinds could not "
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
            f"Refusing to downgrade schema {_SCHEMA}: t2599_metric_kinds could not "
            f"take {_DOWNGRADE_WAITS[table].format(schema=_SCHEMA)}, because "
            f"another session held it (this step's bound is {_BOUNDS[table]}).",
            "Nothing was changed: every revision of this downgrade was rolled "
            "back, and the database is still at the revisions it had before. "
            "Run the downgrade again.",
        ]
    )


def _column_exists(table: str, column: str) -> bool:
    """Whether *table* has *column*, from the catalog."""
    found = op.get_bind().execute(
        sa.text(
            "SELECT 1 FROM pg_catalog.pg_attribute a "
            "JOIN pg_catalog.pg_class c ON c.oid = a.attrelid "
            "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = :schema AND c.relname = :table "
            "AND a.attname = :column AND a.attnum > 0 AND NOT a.attisdropped"
        ),
        {"schema": _SCHEMA, "table": table, "column": column},
    )
    return found.first() is not None


def _check_exists(table: str, check: str) -> bool:
    """Whether *table* has the check *check*, from the catalog."""
    found = op.get_bind().execute(
        sa.text(
            "SELECT 1 FROM pg_catalog.pg_constraint k "
            "JOIN pg_catalog.pg_class c ON c.oid = k.conrelid "
            "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = :schema AND c.relname = :table "
            "AND k.conname = :check AND k.contype = 'c'"
        ),
        {"schema": _SCHEMA, "table": table, "check": check},
    )
    return found.first() is not None


def _qualified(table: str) -> str:
    """*table* in the schema, each name quoted as PostgreSQL quotes it."""
    preparer = op.get_bind().dialect.identifier_preparer
    return f"{preparer.quote_schema(_SCHEMA)}.{preparer.quote(table)}"


def _additions(table: str) -> List[str]:
    """The ``ALTER TABLE`` clauses for what *table* lacks: its columns, then
    its checks, each only when the catalog does not have it."""
    clauses = [
        f"ADD COLUMN {column} {sql_type}"
        for column, sql_type in _COLUMNS[table]
        if not _column_exists(table, column)
    ]
    clauses += [
        f"ADD CONSTRAINT {check} CHECK ({condition})"
        for check, condition in _CHECKS[table]
        if not _check_exists(table, check)
    ]
    return clauses


def _alter(table: str, clauses: List[str]) -> Callable[[], None]:
    """One ``ALTER TABLE`` on *table* with every one of *clauses*."""
    statement = f"ALTER TABLE {_qualified(table)} {', '.join(clauses)}"

    def run() -> None:
        op.get_bind().execute(sa.text(statement))  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text

    return run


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
    # Every catalog read before the first bound is set.
    planned = [(table, _additions(table)) for table in _TABLES]
    for table, clauses in planned:
        if clauses:
            _bounded(table, _alter(table, clauses), _lock_refusal(table))


def downgrade() -> None:
    """Drops ``experiments.activation_event_name``, every experiment's
    activation event, then ``lookback_hours``, ``delay_hours``, ``definition``
    and ``kind`` from ``metrics`` and then from ``library_metrics``, every
    metric's and library metric's lookback, delay, definition and kind, and
    with them the three checks on each table. Every experiment, metric and
    library metric stays. Does not refuse over data; nothing restores what it
    drops. A lock it cannot take refuses it, with nothing changed."""
    if op.get_context().as_sql:
        raise RuntimeError(_OFFLINE_REFUSAL)
    present = {
        table: [
            column
            for column, _ in reversed(_COLUMNS[table])
            if _column_exists(table, column)
        ]
        for table in _TABLES
    }
    for table in _TABLES:
        columns = present[table]
        if not columns:
            continue

        def drop(table: str = table, columns: List[str] = columns) -> None:
            for column in columns:
                op.drop_column(table, column, schema=_SCHEMA)

        _bounded(table, drop, _downgrade_lock_refusal(table))
