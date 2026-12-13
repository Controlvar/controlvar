"""Alert hooks: the table through which an outside alert rolls flags back

Adds the table ``alert_hooks`` (#2217), and nothing else:

* ``id`` (``uuid``, the primary key), ``created_at`` and ``updated_at``
  (``timestamp``, NOT NULL), and ``ix_<schema>_alert_hooks_created_at`` on
  ``(created_at)``: the columns every table built on the models' base has;
* ``name`` (``varchar(100)``, NOT NULL), unique: ``uq_alert_hooks_name``;
* ``environment`` (``varchar(32)``, NOT NULL DEFAULT ``'production'``), under
  ``check_alert_hook_environment``: the three flag environment names;
* ``token_hash`` (``varchar(64)``, NOT NULL), under
  ``check_alert_hook_token_hash``: 64 lowercase hexadecimal characters;
* ``flag_ids`` and ``tags`` (``jsonb``, NOT NULL DEFAULT ``'[]'``);
* ``rollback_percentage`` (``integer``, NOT NULL DEFAULT 0), under
  ``check_alert_hook_rollback_percentage``: 0 to 100;
* ``is_active`` (``boolean``, NOT NULL DEFAULT true);
* ``recent_alert_ids`` (``jsonb``, NOT NULL DEFAULT ``'[]'``);
* ``last_received_at`` (``timestamptz``) and ``last_result`` (``jsonb``),
  both nullable.

The same names, types and defaults as the model
(``backend/app/models/alert_hook.py``).

**Expand only, and no lock on an existing table.** No foreign key, no ALTER,
no index on an existing table and no backfill: the table starts empty, and the
previous release never reads it, so it starts against this schema and serves
as before. Each step runs only when its object is absent: a schema built by
``db/bootstrap.py``'s ``create_all`` already has both, and the transition
tests rewind such a schema's ``alembic_version`` and replay the chain from
there. The existence checks read ``pg_catalog`` only.

**The one wait is bounded.** A ``CREATE TABLE`` that references no existing
table takes no lock an SDK request holds, but it still waits behind another
session's uncommitted creation of a table of the same name, or an uncommitted
``DROP SCHEMA``. So the revision opens with ``SET LOCAL lock_timeout =
'250ms'`` (``_LOCK_TIMEOUT``; never 0, which PostgreSQL reads as no timeout)
and ends with ``SET LOCAL lock_timeout TO DEFAULT``, so no later revision
inherits it. A lock timeout (SQLSTATE 55P03) refuses the upgrade with
``_lock_refusal()``. ``upgrade heads`` runs every pending revision in one
transaction (``env.py`` sets no ``transaction_per_migration``), so the refusal
rolls back every revision of that run: nothing is applied, and running the
upgrade again is the whole remedy. The declared bound, 0.25 s, is this
revision's entry in ``backend/tests/unit/db/test_upgrade_lock_budget.py``.

**Offline mode is refused** in both directions: the upgrade reads the catalog
before it creates anything, so it cannot be emitted as SQL.

**The downgrade drops the table, and with it every hook.** No other table is
touched. It does not refuse, and nothing restores the hooks: an upgrade
afterwards creates the table empty. A downgrade to ``t2218_guardrails`` or
below runs it: the self-hosting migrations page, the rollback runbook and the
Database Migration workflow say so where they name such a target.
``test_documented_downgrade_targets.py`` reads only ``drop_column`` calls, so
``test_alert_hooks_downgrade_docs.py`` holds that by this revision's id.

No application import: a migration stays what it was the day it was written.

Core chain, extending the core head ``t2218_guardrails`` (#2218). Nothing
here touches a module table, so a full checkout still has exactly two heads:
this revision and the modules branch's head (``modules_0006_saml_requests``).

Revision ID: t2217_alert_hooks
Revises: t2218_guardrails
Create Date: 2026-11-30
"""

import os
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "t2217_alert_hooks"
down_revision: Union[str, None] = "t2218_guardrails"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# The schema name comes from the deployment's own environment, never from a
# request.
_SCHEMA = os.environ.get("POSTGRES_SCHEMA", "experimentation")

_TABLE = "alert_hooks"
_NAME_UNIQUE = "uq_alert_hooks_name"
_ENVIRONMENT_CHECK = "check_alert_hook_environment"
_ENVIRONMENT_CHECK_SQL = "environment IN ('production', 'staging', 'development')"
_TOKEN_HASH_CHECK = "check_alert_hook_token_hash"
_TOKEN_HASH_CHECK_SQL = "token_hash ~ '^[0-9a-f]{64}$'"
_ROLLBACK_PERCENTAGE_CHECK = "check_alert_hook_rollback_percentage"
_ROLLBACK_PERCENTAGE_CHECK_SQL = (
    "rollback_percentage >= 0 AND rollback_percentage <= 100"
)
#: The index the models' base puts on ``created_at``; SQLAlchemy names it from
#: the schema, the table and the column.
_CREATED_AT_INDEX = f"ix_{_SCHEMA}_alert_hooks_created_at"

#: The bound on this revision's one wait. Never "0": PostgreSQL reads 0 as no
#: timeout at all.
_LOCK_TIMEOUT = "250ms"

_LOCK_NOT_AVAILABLE = "55P03"

_OFFLINE_REFUSAL = (
    "t2217_alert_hooks reads the catalog before it creates anything, so it "
    "cannot be emitted as SQL; run it online (without --sql)."
)


def _pgcode(exc: BaseException) -> Union[str, None]:
    return getattr(getattr(exc, "orig", None), "pgcode", None)


def _lock_refusal() -> str:
    return "\n".join(
        [
            f"Refusing to upgrade schema {_SCHEMA}: t2217_alert_hooks waited "
            f"longer than {_LOCK_TIMEOUT} for a lock it needs to create "
            f"{_SCHEMA}.{_TABLE} (another session is creating a table of that "
            "name, or dropping the schema, and has not committed).",
            "Nothing was applied: every revision of this upgrade was rolled "
            "back, and the database is still at the revisions it had before. "
            "Run the upgrade again.",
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


def _create_absent_objects() -> None:
    if not _relation_exists(_TABLE, "r"):
        op.create_table(
            _TABLE,
            sa.Column("name", sa.String(length=100), nullable=False),
            sa.Column(
                "environment",
                sa.String(length=32),
                server_default=sa.text("'production'"),
                nullable=False,
            ),
            sa.Column("token_hash", sa.String(length=64), nullable=False),
            sa.Column(
                "flag_ids",
                postgresql.JSONB(),
                server_default=sa.text("'[]'::jsonb"),
                nullable=False,
            ),
            sa.Column(
                "tags",
                postgresql.JSONB(),
                server_default=sa.text("'[]'::jsonb"),
                nullable=False,
            ),
            sa.Column(
                "rollback_percentage",
                sa.Integer(),
                server_default=sa.text("0"),
                nullable=False,
            ),
            sa.Column(
                "is_active",
                sa.Boolean(),
                server_default=sa.text("true"),
                nullable=False,
            ),
            sa.Column(
                "recent_alert_ids",
                postgresql.JSONB(),
                server_default=sa.text("'[]'::jsonb"),
                nullable=False,
            ),
            sa.Column("last_received_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_result", postgresql.JSONB(), nullable=True),
            sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("name", name=_NAME_UNIQUE),
            sa.CheckConstraint(_ENVIRONMENT_CHECK_SQL, name=_ENVIRONMENT_CHECK),
            sa.CheckConstraint(_TOKEN_HASH_CHECK_SQL, name=_TOKEN_HASH_CHECK),
            sa.CheckConstraint(
                _ROLLBACK_PERCENTAGE_CHECK_SQL, name=_ROLLBACK_PERCENTAGE_CHECK
            ),
            schema=_SCHEMA,
        )
    if not _relation_exists(_CREATED_AT_INDEX, "i"):
        op.create_index(
            _CREATED_AT_INDEX, _TABLE, ["created_at"], unique=False, schema=_SCHEMA
        )


def upgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError(_OFFLINE_REFUSAL)

    bind = op.get_bind()
    bind.execute(sa.text(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'"))  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text
    try:
        _create_absent_objects()
    except sa.exc.OperationalError as exc:
        if _pgcode(exc) == _LOCK_NOT_AVAILABLE:
            raise RuntimeError(_lock_refusal()) from None
        raise
    bind.execute(sa.text("SET LOCAL lock_timeout TO DEFAULT"))


def downgrade() -> None:
    """Drops alert_hooks: every alert hook. No other table is touched. Does not
    refuse; nothing can restore the hooks, and an upgrade afterwards creates
    the table empty."""
    if op.get_context().as_sql:
        raise RuntimeError(_OFFLINE_REFUSAL)
    op.drop_index(_CREATED_AT_INDEX, table_name=_TABLE, schema=_SCHEMA)
    op.drop_table(_TABLE, schema=_SCHEMA)
