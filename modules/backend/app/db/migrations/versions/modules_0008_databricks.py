"""The modules branch, eighth revision: Databricks connections (#1605).

Downgrade refuses while any Databricks connection is stored.

Widens one CHECK constraint of ``warehouse_connections``,
``ck_warehouse_connections_type``, so a connection may name ``databricks``
beside ``bigquery``, ``snowflake``, ``athena`` and ``redshift``. A Databricks
connection stores a secret (the service principal's client secret, encrypted
as every stored credential is) and has no external id and no per-query byte
cap, as a ``snowflake`` row has none, so no other constraint changes. No
column, index or row changes; the parameters stay JSONB.

Every row stored before the upgrade still meets the widened constraint, and
every row the previous release writes (``bigquery``, ``snowflake``,
``athena`` or ``redshift``) is still accepted: the previous release keeps
working against the upgraded schema.
``backend/tests/integration/database/test_modules_0008_transitions.py`` pins
both, on a migrated and on a bootstrapped database.

The constraint is dropped and created again with its new text, in one block
under ``SET LOCAL lock_timeout = '500ms'`` (:data:`_LOCK_TIMEOUT`; never 0,
which PostgreSQL reads as no timeout), which ends with ``SET LOCAL
lock_timeout TO DEFAULT``. Dropping it takes ACCESS EXCLUSIVE on
``warehouse_connections``, behind any session that has read the table and
not ended its transaction; creating it again waits for nothing more. A lock
timeout (SQLSTATE 55P03) or a deadlock (40P01) refuses the upgrade with
``_lock_refusal()``: nothing was applied, and running the upgrade again is the
whole remedy. The declared bound, 0.5 s, is this revision's key in 0.53.0's
entry of ``backend/tests/unit/db/test_upgrade_lock_budget.py``.

**It runs first.** ``upgrade heads`` runs every pending revision in one
transaction (``env.py`` sets no ``transaction_per_migration``), and alembic
applies the modules branch's revisions before the core chain's, so in 0.53.0's
upgrade this revision runs before both of the release's core revisions and
holds ``warehouse_connections`` until the run ends, through the whole core
chain. A
read of ``warehouse_connections`` can wait this revision's bound plus the core
chain's waits, 1.25 s: 1.75 s in all. Only the warehouse analysis routes,
their runs and the credential rotation command read that table; no SDK route
does.

A schema built by ``db/bootstrap.py``'s ``create_all`` already has the new
text (it is on the model); replaying this revision on it, as the transition
tests do, gives the same constraint.

**Downgrade** puts the constraint back as the previous release's model has it,
under the same bound. It refuses while any ``databricks`` row is stored,
naming how many and at most :data:`_NAMED_IDS` of their ids, and changes
nothing: the narrowed constraint could not hold such a row, and dropping it
would lose a connection and its sources. Delete those connections first, or
restore the backup taken before the upgrade. The downgrade counts rows, so it
cannot be emitted as SQL (``--sql``); the upgrade can.

Modules branch, extending ``modules_0007_sso_client_secret`` (written by hand
for ``revision --head modules@head``). Nothing here touches a core table, so
a full checkout still has exactly two heads: this revision and the core head.

Revision ID: modules_0008_databricks
Revises: modules_0007_sso_client_secret
Create Date: 2026-12-22
"""

import os
from typing import Callable, List, Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "modules_0008_databricks"
down_revision: Union[str, None] = "modules_0007_sso_client_secret"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# The schema name comes from the deployment's own environment, never from a
# request.
_SCHEMA = os.environ.get("POSTGRES_SCHEMA", "experimentation")

_TABLE = "warehouse_connections"
_CONSTRAINT = "ck_warehouse_connections_type"

#: The constraint's text after the upgrade, and the text the previous
#: release's model gives it. Literal text, so a later model change cannot move
#: what this revision wrote.
_WIDENED = (
    "warehouse_type IN ('bigquery', 'snowflake', 'athena', 'redshift', 'databricks')"
)
_PREVIOUS = "warehouse_type IN ('bigquery', 'snowflake', 'athena', 'redshift')"

#: The bound on the one wait, in both directions. Never "0": PostgreSQL reads
#: 0 as no timeout at all.
_LOCK_TIMEOUT = "500ms"

#: What ends a wait for the lock: a lock timeout (55P03) or a deadlock (40P01).
_LOCK_REFUSED = ("55P03", "40P01")

#: How many connection ids the downgrade's refusal names, at most.
_NAMED_IDS = 20

_OFFLINE_REFUSAL = (
    "modules_0008_databricks's downgrade counts the Databricks connections "
    "before it changes anything, so it cannot be emitted as SQL; run it online "
    "(without --sql)."
)


def _pgcode(exc: BaseException) -> Union[str, None]:
    return getattr(getattr(exc, "orig", None), "pgcode", None)


def _lock_refusal() -> str:
    return "\n".join(
        [
            f"Refusing to upgrade schema {_SCHEMA}: modules_0008_databricks "
            f"could not take the lock it needs on {_SCHEMA}.{_TABLE}, because "
            f"another session held it (this step's bound is {_LOCK_TIMEOUT}).",
            "Nothing was applied: every revision of this upgrade was rolled "
            "back, and the database is still at the revisions it had before. "
            "Run the upgrade again.",
        ]
    )


def _downgrade_lock_refusal() -> str:
    return "\n".join(
        [
            f"Refusing to downgrade schema {_SCHEMA}: modules_0008_databricks "
            f"could not take the lock it needs on {_SCHEMA}.{_TABLE}, because "
            f"another session held it (this step's bound is {_LOCK_TIMEOUT}).",
            "Nothing was changed: every revision of this downgrade was rolled "
            "back, and the database is still at the revisions it had before. "
            "Run the downgrade again.",
        ]
    )


def _replace(condition: str) -> None:
    op.drop_constraint(_CONSTRAINT, _TABLE, type_="check", schema=_SCHEMA)
    op.create_check_constraint(_CONSTRAINT, _TABLE, condition, schema=_SCHEMA)


def _bounded(steps: Callable[[], None], refusal: str) -> None:
    """Run *steps* with ``lock_timeout`` at the bound, then put it back.

    ``op.execute``, so that ``--sql`` emits both settings with the upgrade. A
    lock timeout or a deadlock becomes *refusal*; any other error is raised as
    it was.
    """
    op.execute(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'")
    try:
        steps()
    except sa.exc.OperationalError as exc:
        if _pgcode(exc) in _LOCK_REFUSED:
            raise RuntimeError(refusal) from None
        raise
    op.execute("SET LOCAL lock_timeout TO DEFAULT")


def _databricks_connections() -> List[str]:
    """The id of every ``databricks`` connection, in id order.

    Built with SQLAlchemy Core: the table and the schema are identifiers,
    never string-formatted into a statement.
    """
    connections = sa.table(
        _TABLE, sa.column("id"), sa.column("warehouse_type"), schema=_SCHEMA
    )
    rows = op.get_bind().execute(
        sa.select(connections.c.id)
        .where(connections.c.warehouse_type == "databricks")
        .order_by(connections.c.id)
    )
    return [str(row.id) for row in rows]


def _refusal(ids: List[str]) -> str:
    named = ", ".join(ids[:_NAMED_IDS])
    more = f" and {len(ids) - _NAMED_IDS} more" if len(ids) > _NAMED_IDS else ""
    return (
        f"modules_0008_databricks: refusing to downgrade: {len(ids)} warehouse "
        f"connection(s) are Databricks connections ({named}{more}). The "
        "previous release's warehouse_connections constraint refuses that type. "
        "Delete those connections, or restore the backup taken before the "
        "upgrade to this release. Nothing was changed."
    )


def upgrade() -> None:
    _bounded(lambda: _replace(_WIDENED), _lock_refusal())


def downgrade() -> None:
    """Puts the previous release's type constraint back.

    Refused while any ``databricks`` connection is stored: the narrowed
    constraint could not hold it. The refusal names the connections and
    changes nothing. A lock it cannot take refuses it too.
    """
    if op.get_context().as_sql:
        raise RuntimeError(_OFFLINE_REFUSAL)
    ids = _databricks_connections()
    if ids:
        raise RuntimeError(_refusal(ids))
    _bounded(lambda: _replace(_PREVIOUS), _downgrade_lock_refusal())
