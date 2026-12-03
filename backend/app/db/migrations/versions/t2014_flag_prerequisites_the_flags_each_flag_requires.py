"""Flag prerequisites: the flags each flag requires

Downgrade refuses while any flag requires another flag.

Adds, for #2014, and nothing else, the table ``flag_prerequisites``: one row
per flag that another flag requires. The BaseModel columns ``id`` (``uuid``,
the primary key), ``created_at`` and ``updated_at`` (``timestamp``, NOT NULL,
with ``ix_<schema>_flag_prerequisites_created_at``), and

* ``feature_flag_id`` (``uuid``, NOT NULL, referencing ``feature_flags.id``
  ON DELETE CASCADE): the flag that has the requirement;
* ``prerequisite_flag_id`` (``uuid``, NOT NULL, referencing
  ``feature_flags.id`` ON DELETE RESTRICT, with
  ``ix_flag_prerequisites_prerequisite_flag_id``): the flag it requires;
* ``requirement`` (``varchar(16)``, NOT NULL), with
  ``check_flag_prerequisite_requirement``: ``on`` or ``value``;
* ``required_value`` (``jsonb``, nullable), with
  ``check_flag_prerequisite_value``: set exactly when the requirement is
  ``value``;
* ``check_flag_prerequisite_not_itself``: a flag never requires itself;
* ``uq_flag_prerequisite``: UNIQUE ``(feature_flag_id,
  prerequisite_flag_id)``.

The same names, types and conditions as the model (``FlagPrerequisite`` in
``backend/app/models/flag_prerequisite.py``), so autogenerate stays empty.

**Expand only.** No existing table gains or loses a column, and there is no
data step: the table is empty after the upgrade, so no flag requires another
and every flag answers as before. The previous release names the table in no
statement. Each step runs only when its object is absent: a schema built by
``db/bootstrap.py``'s ``create_all`` already has every one, and the transition
tests rewind such a schema's ``alembic_version`` and replay the chain from
there. The existence checks read ``pg_catalog`` only.

**One bounded wait.** Creating a table whose foreign keys reference
``feature_flags`` takes SHARE ROW EXCLUSIVE on ``feature_flags``, and ACCESS
SHARE on it too, which waits only behind ACCESS EXCLUSIVE. It waits behind a
session writing flags (or a vacuum, analyze or schema change of the table)
and makes the next flag writers wait until the upgrade commits; readers of
the flags are not blocked, and nothing scans the table. The block sits
between ``SET LOCAL lock_timeout`` at ``_LOCK_TIMEOUT`` (half a second) and
``SET LOCAL lock_timeout TO DEFAULT``, so no later revision inherits a bound:
the declared bound, 0.5 s, is this revision's entry in
``backend/tests/unit/db/test_upgrade_lock_budget.py``. Upgrading from 0.49.0,
the same run creates ``t2013_flag_approvals``'s requests table first, which
takes the same lock on ``feature_flags``, so this block then waits for
nothing.

A lock timeout (SQLSTATE 55P03) or a deadlock (40P01) refuses the upgrade with
``_lock_refusal()``. ``upgrade heads`` runs every pending revision in one
transaction (``env.py`` sets no ``transaction_per_migration``), so the refusal
rolls back every revision of that run: nothing is applied, and running the
upgrade again is the whole remedy.

**The downgrade drops the table, so it refuses while it holds any row**: the
release rolled back to would serve every flag that requires another without
its requirement. The refusal names up to ``_NAMED_FLAGS`` of those flags and
how many more there are, says to clear each one's prerequisites through the
API while the release that wrote them is still serving, and changes nothing.
An empty table is dropped.

It takes ACCESS EXCLUSIVE on ``feature_flags`` and then on
``flag_prerequisites`` before it looks, in one block under the same bound for
each: a session writing a flag or a requirement when the downgrade starts is
waited for, and what it commits is seen. Flag reads queue behind it until it
commits. The dropped table is named in ``downgrade()`` itself. A lock timeout
or a deadlock refuses it with ``_downgrade_lock_refusal()``: nothing is
changed, and it is run again.

**Offline mode is refused** in both directions: the upgrade reads the catalog
and the downgrade reads the table before either changes anything, so neither
can be emitted as SQL.

No application import: a migration stays what it was the day it was written.

Core chain, extending the core head ``t2013_flag_approvals`` (#2013). Nothing
here touches a module table, so a full checkout still has exactly two heads:
this revision and the modules branch's head (``modules_0006_saml_requests``).

Revision ID: t2014_flag_prerequisites
Revises: t2013_flag_approvals
Create Date: 2026-11-27
"""

import os
from typing import Callable, List, Sequence, Tuple, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "t2014_flag_prerequisites"
down_revision: Union[str, None] = "t2013_flag_approvals"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# The schema name comes from the deployment's own environment, never from a
# request.
_SCHEMA = os.environ.get("POSTGRES_SCHEMA", "experimentation")

_FLAGS = "feature_flags"

_TABLE = "flag_prerequisites"
_CREATED_INDEX = f"ix_{_SCHEMA}_flag_prerequisites_created_at"
_PREREQUISITE_INDEX = "ix_flag_prerequisites_prerequisite_flag_id"
_REQUIREMENT_CHECK = "check_flag_prerequisite_requirement"
_REQUIREMENT_CHECK_SQL = "requirement IN ('on', 'value')"
_VALUE_CHECK = "check_flag_prerequisite_value"
_VALUE_CHECK_SQL = "(requirement = 'value') = (required_value IS NOT NULL)"
_NOT_ITSELF_CHECK = "check_flag_prerequisite_not_itself"
_NOT_ITSELF_CHECK_SQL = "feature_flag_id <> prerequisite_flag_id"
_UNIQUE = "uq_flag_prerequisite"

#: The bound on each wait, in both directions. Never "0": PostgreSQL reads 0
#: as no timeout at all. One upgrade block: the 0.5 s the budget map declares.
_LOCK_TIMEOUT = "500ms"

#: What ends a wait for a lock, in both directions: a lock timeout (55P03) or
#: a deadlock (40P01).
_LOCK_REFUSED = ("55P03", "40P01")

#: How many flags the downgrade's refusal names, at most.
_NAMED_FLAGS = 10

_OFFLINE_REFUSAL = (
    "t2014_flag_prerequisites reads the catalog before it creates anything, and "
    "its downgrade looks for flags that require another flag before it drops "
    "anything, so it cannot be emitted as SQL; run it online (without --sql)."
)


def _pgcode(exc: BaseException) -> Union[str, None]:
    return getattr(getattr(exc, "orig", None), "pgcode", None)


def _lock_refusal() -> str:
    return "\n".join(
        [
            f"Refusing to upgrade schema {_SCHEMA}: t2014_flag_prerequisites could "
            f"not take the lock it needs on {_SCHEMA}.{_FLAGS} to create "
            f"{_SCHEMA}.{_TABLE}, which references it, because another session "
            f"held it (this step's bound is {_LOCK_TIMEOUT}).",
            "Nothing was applied: every revision of this upgrade was rolled "
            "back, and the database is still at the revisions it had before. "
            "Run the upgrade again.",
        ]
    )


def _downgrade_lock_refusal() -> str:
    return "\n".join(
        [
            f"Refusing to downgrade schema {_SCHEMA}: t2014_flag_prerequisites "
            f"could not take a lock it needs to drop {_SCHEMA}.{_TABLE} (on "
            f"{_SCHEMA}.{_FLAGS}, which it references, or on that table), "
            f"because another session held it (this step's bound is "
            f"{_LOCK_TIMEOUT}).",
            "Nothing was changed: every revision of this downgrade was rolled "
            "back, and the database is still at the revisions it had before. "
            "Run the downgrade again.",
        ]
    )


def _in_use_refusal(keys: List[str], total: int) -> str:
    shown = keys[:_NAMED_FLAGS]
    more = total - len(shown)
    named = ", ".join(shown) + (f" and {more} more" if more else "")
    return (
        f"Refusing to downgrade schema {_SCHEMA}: t2014_flag_prerequisites found "
        f"{total} feature flag(s) that require another flag: {named}. This "
        f"downgrade drops {_SCHEMA}.{_TABLE}, and the release it rolls back to "
        "serves those flags without their prerequisites. While the release that "
        "stored them is still serving, clear each one with "
        "PUT /api/v1/feature-flags/<id>/prerequisites and the body "
        '{"prerequisites": []}, then run the downgrade again. Nothing was '
        "changed."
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


def _qualified(table: str) -> str:
    preparer = op.get_bind().dialect.identifier_preparer
    return f"{preparer.quote_schema(_SCHEMA)}.{preparer.quote(table)}"


def _lock(table: str) -> None:
    op.get_bind().execute(
        sa.text(f"LOCK TABLE {_qualified(table)} IN ACCESS EXCLUSIVE MODE")  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text
    )


def _flags_with_prerequisites() -> Tuple[List[str], int]:
    """The keys of the flags that require another flag, sorted, at most
    ``_NAMED_FLAGS`` of them, and how many there are in all."""
    rows = op.get_bind().execute(
        sa.text(  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text
            "SELECT flag.key AS key, count(*) OVER () AS total "  # nosec B608 - table names are dialect-quoted module constants, not user input
            f"FROM {_qualified(_FLAGS)} AS flag "
            "WHERE EXISTS (SELECT 1 "
            f"FROM {_qualified(_TABLE)} AS requirement "
            "WHERE requirement.feature_flag_id = flag.id) "
            f"ORDER BY flag.key LIMIT {_NAMED_FLAGS}"
        )
    ).all()
    return [row.key for row in rows], (rows[0].total if rows else 0)


def _create_absent() -> None:
    """The table and its two indexes."""
    if not _relation_exists(_TABLE, "r"):
        op.create_table(
            _TABLE,
            sa.Column("feature_flag_id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column(
                "prerequisite_flag_id", postgresql.UUID(as_uuid=True), nullable=False
            ),
            sa.Column("requirement", sa.String(length=16), nullable=False),
            sa.Column(
                "required_value",
                postgresql.JSONB(astext_type=sa.Text()),
                nullable=True,
            ),
            sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.CheckConstraint(_REQUIREMENT_CHECK_SQL, name=_REQUIREMENT_CHECK),
            sa.CheckConstraint(_VALUE_CHECK_SQL, name=_VALUE_CHECK),
            sa.CheckConstraint(_NOT_ITSELF_CHECK_SQL, name=_NOT_ITSELF_CHECK),
            sa.ForeignKeyConstraint(
                ["feature_flag_id"], [f"{_SCHEMA}.{_FLAGS}.id"], ondelete="CASCADE"
            ),
            sa.ForeignKeyConstraint(
                ["prerequisite_flag_id"],
                [f"{_SCHEMA}.{_FLAGS}.id"],
                ondelete="RESTRICT",
            ),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint(
                "feature_flag_id", "prerequisite_flag_id", name=_UNIQUE
            ),
            schema=_SCHEMA,
        )
    if not _relation_exists(_CREATED_INDEX, "i"):
        op.create_index(
            _CREATED_INDEX, _TABLE, ["created_at"], unique=False, schema=_SCHEMA
        )
    if not _relation_exists(_PREREQUISITE_INDEX, "i"):
        op.create_index(
            _PREREQUISITE_INDEX,
            _TABLE,
            ["prerequisite_flag_id"],
            unique=False,
            schema=_SCHEMA,
        )


def upgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError(_OFFLINE_REFUSAL)
    _bounded(_create_absent, _lock_refusal())


def downgrade() -> None:
    """Drops ``flag_prerequisites``.

    Refused while any flag requires another flag: the refusal names up to
    ``_NAMED_FLAGS`` of them and changes nothing. A lock it cannot take
    refuses it too, with nothing changed."""
    if op.get_context().as_sql:
        raise RuntimeError(_OFFLINE_REFUSAL)

    def drop_unused() -> None:
        # Both tables are locked before the read, so what is read is what is
        # dropped. Defined inside downgrade() so that a reader of
        # downgrade()'s body (test_flag_prerequisites_revision.py) sees the
        # drop_table call.
        if not _relation_exists(_TABLE, "r"):
            return
        _lock(_FLAGS)
        _lock(_TABLE)
        keys, total = _flags_with_prerequisites()
        if total:
            raise RuntimeError(_in_use_refusal(keys, total))
        op.drop_table(_TABLE, schema=_SCHEMA)

    _bounded(drop_unused, _downgrade_lock_refusal())
