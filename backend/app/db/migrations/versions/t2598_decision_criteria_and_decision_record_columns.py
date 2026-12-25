"""Decision criteria: how each experiment is judged, and the decision recorded on it

Adds, for #2598, and nothing else:

* ``experiments.decision_criteria`` (``jsonb``, nullable): how the experiment is
  to be judged, a target effect and a minimum runtime;
* ``experiments.decision_record`` (``jsonb``, nullable): the decision last
  recorded on the experiment.

No default, no check and no index on either. The same names and types as the
model (``Experiment.decision_criteria`` and ``Experiment.decision_record`` in
``backend/app/models/experiment.py``), so autogenerate stays empty.

**Storage only, and expand only.** No data step: both columns are NULL on every
row, and adding a nullable column with no default rewrites no row. Nothing
reads or writes either yet. The previous release names neither, so its inserts
store NULL and its updates keep what is stored. Each column is added only when
it is absent: a schema built by ``db/bootstrap.py``'s ``create_all`` already
has both, and the transition tests rewind such a schema's ``alembic_version``
and replay the chain from there. The existence checks read ``pg_catalog``
only, before the bound is set.

**One bounded wait.** Adding the first column takes ACCESS EXCLUSIVE on
``experiments``, behind any session that has read that table and not ended its
transaction; the second is added under the lock the first took and waits for
nothing more. So the block has one wait: ``SET LOCAL lock_timeout`` at
``_LOCK_TIMEOUT`` (500 ms) straight before it and ``SET LOCAL lock_timeout TO
DEFAULT`` straight after, so no later revision inherits the bound. 0.5 s is
this revision's entry in ``backend/tests/unit/db/test_upgrade_lock_budget.py``.
Every SDK assignment reads ``experiments``, so new assignments queue behind the
lock while it is waited for and held, until the upgrade commits.

A lock timeout (SQLSTATE 55P03) or a deadlock (40P01) refuses the upgrade with
``_lock_refusal()``, which names the table and the bound. ``upgrade heads``
runs every pending revision in one transaction (``env.py`` sets no
``transaction_per_migration``), so the refusal rolls back every revision of
that run: nothing is applied, and running the upgrade again is the whole
remedy. Any other error is raised as it was.

**The downgrade drops both columns**: every experiment's decision criteria and
every recorded decision. Every experiment stays, with every other column. It
does not refuse over data, and nothing restores what it drops: an upgrade
afterwards adds both columns empty. It takes ACCESS EXCLUSIVE on
``experiments``, each column dropped by name and only when present, under the
same bound; a lock timeout or a deadlock refuses it with
``_downgrade_lock_refusal()``: nothing is changed, and it is run again. The
dropped columns are named in ``downgrade()`` itself, so
``test_documented_downgrade_targets.py``, which reads ``drop_column`` calls
there, sees this downgrade.

**Offline mode is refused** in both directions: each reads the catalog before
it changes anything, so neither can be emitted as SQL.

No application import: a migration stays what it was the day it was written.

Core chain, extending the core head ``t2213_metric_library`` (#2213). Nothing
here touches a module table, so a full checkout still has exactly two heads:
this revision and the modules branch's head
(``modules_0007_sso_client_secret``).

Revision ID: t2598_decision_criteria
Revises: t2213_metric_library
Create Date: 2026-12-19
"""

import os
from typing import Callable, Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "t2598_decision_criteria"
down_revision: Union[str, None] = "t2213_metric_library"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# The schema name comes from the deployment's own environment, never from a
# request.
_SCHEMA = os.environ.get("POSTGRES_SCHEMA", "experimentation")

_TABLE = "experiments"
#: The two columns, in the order the upgrade adds them; the downgrade drops
#: them in the reverse order.
_CRITERIA = "decision_criteria"
_RECORD = "decision_record"
_COLUMNS = (_CRITERIA, _RECORD)

#: The bound on the wait, in both directions. Never "0": PostgreSQL reads 0 as
#: no timeout at all.
_LOCK_TIMEOUT = "500ms"

#: What ends a wait for a lock, in both directions: a lock timeout (55P03) or a
#: deadlock (40P01).
_LOCK_REFUSED = ("55P03", "40P01")

_OFFLINE_REFUSAL = (
    "t2598_decision_criteria reads the catalog before it adds or drops "
    "anything, so it cannot be emitted as SQL; run it online (without --sql)."
)


def _pgcode(exc: BaseException) -> Union[str, None]:
    return getattr(getattr(exc, "orig", None), "pgcode", None)


def _lock_refusal() -> str:
    return "\n".join(
        [
            f"Refusing to upgrade schema {_SCHEMA}: t2598_decision_criteria "
            f"could not take the lock it needs on {_SCHEMA}.{_TABLE} to add the "
            f"columns {_CRITERIA} and {_RECORD}, because another session held it "
            f"(this step's bound is {_LOCK_TIMEOUT}).",
            "Nothing was applied: every revision of this upgrade was rolled "
            "back, and the database is still at the revisions it had before. "
            "Run the upgrade again.",
        ]
    )


def _downgrade_lock_refusal() -> str:
    return "\n".join(
        [
            f"Refusing to downgrade schema {_SCHEMA}: t2598_decision_criteria "
            f"could not take the lock it needs on {_SCHEMA}.{_TABLE} to drop the "
            f"columns {_RECORD} and {_CRITERIA}, because another session held it "
            f"(this step's bound is {_LOCK_TIMEOUT}).",
            "Nothing was changed: every revision of this downgrade was rolled "
            "back, and the database is still at the revisions it had before. "
            "Run the downgrade again.",
        ]
    )


def _column_exists(column: str) -> bool:
    """Whether ``experiments`` has *column*, from the catalog."""
    found = op.get_bind().execute(
        sa.text(
            "SELECT 1 FROM pg_catalog.pg_attribute a "
            "JOIN pg_catalog.pg_class c ON c.oid = a.attrelid "
            "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = :schema AND c.relname = :table "
            "AND a.attname = :column AND a.attnum > 0 AND NOT a.attisdropped"
        ),
        {"schema": _SCHEMA, "table": _TABLE, "column": column},
    )
    return found.first() is not None


def _bounded(steps: Callable[[], None], refusal: str) -> None:
    """Run *steps* with ``lock_timeout`` at the bound, then put it back.

    A lock timeout or a deadlock becomes *refusal*; any other error is raised
    as it was.
    """
    bind = op.get_bind()
    bind.execute(sa.text(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'"))  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text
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
    absent = [column for column in _COLUMNS if not _column_exists(column)]
    if not absent:
        return

    def add() -> None:
        for column in absent:
            op.add_column(
                _TABLE,
                sa.Column(column, postgresql.JSONB(), nullable=True),
                schema=_SCHEMA,
            )

    _bounded(add, _lock_refusal())


def downgrade() -> None:
    """Drops ``experiments.decision_record``, every recorded decision, then
    ``experiments.decision_criteria``, every experiment's decision criteria.
    Every experiment stays. Does not refuse over data; nothing restores what it
    drops. A lock it cannot take refuses it, with nothing changed."""
    if op.get_context().as_sql:
        raise RuntimeError(_OFFLINE_REFUSAL)
    drop_record = _column_exists(_RECORD)
    drop_criteria = _column_exists(_CRITERIA)
    if not (drop_record or drop_criteria):
        return

    def drop() -> None:
        if drop_record:
            op.drop_column(_TABLE, _RECORD, schema=_SCHEMA)
        if drop_criteria:
            op.drop_column(_TABLE, _CRITERIA, schema=_SCHEMA)

    _bounded(drop, _downgrade_lock_refusal())
