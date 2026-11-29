"""Flag approvals: each environment's approval setting, and the approval requests

Adds, for #2013, and nothing else:

* the table ``flag_environment_policies``: whether an environment requires
  approval for flag changes, at most one row per environment. The BaseModel
  columns ``id`` (``uuid``, the primary key), ``created_at`` and ``updated_at``
  (``timestamp``, NOT NULL, with
  ``ix_<schema>_flag_environment_policies_created_at``), and

  - ``environment`` (``varchar(32)``, NOT NULL), with
    ``check_flag_environment_policy_name`` (``production``, ``staging`` or
    ``development``) and ``uq_flag_environment_policy``: UNIQUE
    ``(environment)``;
  - ``requires_approval`` (``boolean``, NOT NULL DEFAULT ``false``);
  - ``approver_role`` (``varchar(32)``, NOT NULL DEFAULT ``'ADMIN'``), with
    ``check_flag_environment_policy_approver``: ``ADMIN`` or ``DEVELOPER``;
  - ``updated_by`` (``uuid``, nullable, referencing ``users.id`` ON DELETE
    SET NULL);

* the table ``flag_approval_requests``: a change to one flag in one
  environment that waits for an approver. The same BaseModel columns (with
  ``ix_<schema>_flag_approval_requests_created_at``), and

  - ``feature_flag_id`` (``uuid``, NOT NULL, referencing ``feature_flags.id``
    ON DELETE CASCADE, with ``ix_flag_approval_requests_feature_flag_id``);
  - ``environment`` (``varchar(32)``, NOT NULL, with
    ``check_flag_approval_request_environment``) and ``source_environment``
    (``varchar(32)``, nullable, with ``check_flag_approval_request_source``);
  - ``changes`` and ``base`` (``jsonb``, NOT NULL);
  - ``status`` (``varchar(32)``, NOT NULL DEFAULT ``'pending'``), with
    ``check_flag_approval_request_status``: ``pending``, ``applied``,
    ``failed``, ``rejected`` or ``cancelled``;
  - ``requested_by`` and ``decided_by`` (``uuid``, nullable, referencing
    ``users.id`` ON DELETE SET NULL), ``decided_at`` (``timestamp``, nullable)
    and ``decision_comment`` (``text``, nullable);
  - ``check_flag_approval_request_decided``: ``decided_at`` is NULL exactly
    while the request is pending;
  - ``uq_flag_approval_request_pending``: a partial UNIQUE index on
    ``(feature_flag_id, environment)`` WHERE ``status = 'pending'``.

The same names, types, defaults and conditions as the models
(``FlagEnvironmentPolicy`` and ``FlagApprovalRequest`` in
``backend/app/models/flag_approval.py``), so autogenerate stays empty.

**Expand only.** No existing table gains or loses a column, and there is no
data step: no row in ``flag_environment_policies`` means the environment does
not require approval, so after the upgrade no environment requires it. The
previous release names neither table. Each step runs only when its object is
absent: a schema built by ``db/bootstrap.py``'s ``create_all`` already has
every one, and the transition tests rewind such a schema's ``alembic_version``
and replay the chain from there. The existence checks read ``pg_catalog``
only.

**Two bounded waits, one per existing table.** Creating a table with a
foreign key takes SHARE ROW EXCLUSIVE on the table it references, and ACCESS
SHARE on it too, which waits only behind ACCESS EXCLUSIVE. The first waits
behind a session writing to that table (or a vacuum, analyze or schema change
of it) and makes the next writers wait until the upgrade commits; readers are
not blocked. Each block sits between ``SET LOCAL lock_timeout``
at ``_LOCK_TIMEOUT`` (half a second) and ``SET LOCAL lock_timeout TO
DEFAULT``, so no later revision inherits a bound:

1. ``flag_environment_policies`` references ``users``: account creation, role
   changes and other writes to ``users`` wait.
2. ``flag_approval_requests`` references ``feature_flags`` and ``users``; the
   first block already holds ``users``, so this one waits for
   ``feature_flags``: flag writes wait.

The declared bound, 1 s, is their sum: this revision's entry in
``backend/tests/unit/db/test_upgrade_lock_budget.py``. A lock timeout
(SQLSTATE 55P03) or a deadlock (40P01) in either block refuses the upgrade
with ``_lock_refusal()``. ``upgrade heads`` runs every pending revision in one
transaction (``env.py`` sets no ``transaction_per_migration``), so the refusal
rolls back every revision of that run: nothing is applied, and running the
upgrade again is the whole remedy.

**The downgrade drops both tables**, with every environment's approval
setting and every approval request, pending ones included: every environment
becomes unprotected and pending approval requests are lost; their audit
entries stay. It does not refuse over data, and nothing restores what it
drops: an upgrade afterwards creates both tables empty. Dropping a table that
references another takes ACCESS EXCLUSIVE on both, so each block can wait for
more than one lock, each at most ``_LOCK_TIMEOUT``: the requests block on
``flag_approval_requests``, ``feature_flags`` and ``users``, then the policies
block on ``flag_environment_policies`` (``users`` is already held). Flag reads
and every read of ``users`` queue behind it until it commits. A lock timeout
or a deadlock refuses it with ``_downgrade_lock_refusal()``, whose text for
each block names every table the block locks: nothing is changed, and it is
run again.

**Offline mode is refused** in both directions: each reads the catalog before
it changes anything, so neither can be emitted as SQL.

No application import: a migration stays what it was the day it was written.

Core chain, extending the core head ``t1934_metric_window`` (#1934). Nothing
here touches a module table, so a full checkout still has exactly two heads:
this revision and the modules branch's head (``modules_0006_saml_requests``).

Revision ID: t2013_flag_approvals
Revises: t1934_metric_window
Create Date: 2026-11-27
"""

import os
from typing import Callable, Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "t2013_flag_approvals"
down_revision: Union[str, None] = "t1934_metric_window"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# The schema name comes from the deployment's own environment, never from a
# request.
_SCHEMA = os.environ.get("POSTGRES_SCHEMA", "experimentation")

_USERS = "users"
_FLAGS = "feature_flags"

_POLICIES = "flag_environment_policies"
_POLICIES_CREATED_INDEX = f"ix_{_SCHEMA}_flag_environment_policies_created_at"
_POLICY_NAME_CHECK = "check_flag_environment_policy_name"
_POLICY_NAME_CHECK_SQL = "environment IN ('production', 'staging', 'development')"
_POLICY_APPROVER_CHECK = "check_flag_environment_policy_approver"
_POLICY_APPROVER_CHECK_SQL = "approver_role IN ('ADMIN', 'DEVELOPER')"
_POLICY_UNIQUE = "uq_flag_environment_policy"

_REQUESTS = "flag_approval_requests"
_REQUESTS_CREATED_INDEX = f"ix_{_SCHEMA}_flag_approval_requests_created_at"
_REQUEST_FLAG_INDEX = "ix_flag_approval_requests_feature_flag_id"
_REQUEST_PENDING_INDEX = "uq_flag_approval_request_pending"
_REQUEST_PENDING_WHERE = "status = 'pending'"
_REQUEST_ENVIRONMENT_CHECK = "check_flag_approval_request_environment"
_REQUEST_ENVIRONMENT_CHECK_SQL = (
    "environment IN ('production', 'staging', 'development')"
)
_REQUEST_SOURCE_CHECK = "check_flag_approval_request_source"
_REQUEST_SOURCE_CHECK_SQL = (
    "source_environment IS NULL OR "
    "source_environment IN ('production', 'staging', 'development')"
)
_REQUEST_STATUS_CHECK = "check_flag_approval_request_status"
_REQUEST_STATUS_CHECK_SQL = (
    "status IN ('pending', 'applied', 'failed', 'rejected', 'cancelled')"
)
_REQUEST_DECIDED_CHECK = "check_flag_approval_request_decided"
_REQUEST_DECIDED_CHECK_SQL = "(status = 'pending') = (decided_at IS NULL)"

#: The bound on each wait, in every block of both directions. Never "0":
#: PostgreSQL reads 0 as no timeout at all. Two upgrade blocks: the 1 s the
#: budget map declares.
_LOCK_TIMEOUT = "500ms"

#: What ends a wait for a lock, in every block of both directions: a lock
#: timeout (55P03) or a deadlock (40P01).
_LOCK_REFUSED = ("55P03", "40P01")

_OFFLINE_REFUSAL = (
    "t2013_flag_approvals reads the catalog before it changes anything, so it "
    "cannot be emitted as SQL; run it online (without --sql)."
)

#: The lock each upgrade block's refusal says could not be taken, keyed by
#: the existing table the block waits for. The requests block names ``users``
#: too: it waits for it when the policies table was already there.
#: ``{schema}`` is filled in when the refusal is raised.
_UPGRADE_WAITS = {
    _USERS: (
        f"the lock it needs on {{schema}}.{_USERS} to create "
        f"{{schema}}.{_POLICIES}, which references it"
    ),
    _FLAGS: (
        f"a lock it needs to create {{schema}}.{_REQUESTS} (on "
        f"{{schema}}.{_FLAGS}, or on {{schema}}.{_USERS}), which references both"
    ),
}
#: The same, downgrading: each block names every table it locks.
_DOWNGRADE_WAITS = {
    _FLAGS: (
        f"a lock it needs to drop {{schema}}.{_REQUESTS} (on that table, or on "
        f"{{schema}}.{_FLAGS} or {{schema}}.{_USERS}, which it references)"
    ),
    _USERS: (
        f"a lock it needs to drop {{schema}}.{_POLICIES} (on that table, or on "
        f"{{schema}}.{_USERS}, which it references)"
    ),
}


def _pgcode(exc: BaseException) -> Union[str, None]:
    return getattr(getattr(exc, "orig", None), "pgcode", None)


def _lock_refusal(table: str) -> str:
    return "\n".join(
        [
            f"Refusing to upgrade schema {_SCHEMA}: t2013_flag_approvals could not "
            f"take {_UPGRADE_WAITS[table].format(schema=_SCHEMA)}, because another "
            f"session held it (this step's bound is {_LOCK_TIMEOUT}).",
            "Nothing was applied: every revision of this upgrade was rolled "
            "back, and the database is still at the revisions it had before. "
            "Run the upgrade again.",
        ]
    )


def _downgrade_lock_refusal(table: str) -> str:
    return "\n".join(
        [
            f"Refusing to downgrade schema {_SCHEMA}: t2013_flag_approvals could "
            f"not take {_DOWNGRADE_WAITS[table].format(schema=_SCHEMA)}, because "
            f"another session held it (this step's bound is {_LOCK_TIMEOUT}).",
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


def _users_fk(column: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        [column], [f"{_SCHEMA}.{_USERS}.id"], ondelete="SET NULL"
    )


def _base_columns() -> list:
    """BaseModel's columns, after the model's own, as the model orders them."""
    return [
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    ]


def _create_absent_policies() -> None:
    """The policies table and its index."""
    if not _relation_exists(_POLICIES, "r"):
        op.create_table(
            _POLICIES,
            sa.Column("environment", sa.String(length=32), nullable=False),
            sa.Column(
                "requires_approval",
                sa.Boolean(),
                server_default=sa.false(),
                nullable=False,
            ),
            sa.Column(
                "approver_role",
                sa.String(length=32),
                server_default=sa.text("'ADMIN'"),
                nullable=False,
            ),
            sa.Column("updated_by", postgresql.UUID(as_uuid=True), nullable=True),
            *_base_columns(),
            sa.CheckConstraint(_POLICY_NAME_CHECK_SQL, name=_POLICY_NAME_CHECK),
            sa.CheckConstraint(_POLICY_APPROVER_CHECK_SQL, name=_POLICY_APPROVER_CHECK),
            _users_fk("updated_by"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("environment", name=_POLICY_UNIQUE),
            schema=_SCHEMA,
        )
    if not _relation_exists(_POLICIES_CREATED_INDEX, "i"):
        op.create_index(
            _POLICIES_CREATED_INDEX,
            _POLICIES,
            ["created_at"],
            unique=False,
            schema=_SCHEMA,
        )


def _create_absent_requests() -> None:
    """The requests table and its three indexes."""
    if not _relation_exists(_REQUESTS, "r"):
        op.create_table(
            _REQUESTS,
            sa.Column("feature_flag_id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("environment", sa.String(length=32), nullable=False),
            sa.Column("source_environment", sa.String(length=32), nullable=True),
            sa.Column(
                "changes", postgresql.JSONB(astext_type=sa.Text()), nullable=False
            ),
            sa.Column("base", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
            sa.Column(
                "status",
                sa.String(length=32),
                server_default=sa.text("'pending'"),
                nullable=False,
            ),
            sa.Column("requested_by", postgresql.UUID(as_uuid=True), nullable=True),
            sa.Column("decided_by", postgresql.UUID(as_uuid=True), nullable=True),
            sa.Column("decided_at", sa.DateTime(), nullable=True),
            sa.Column("decision_comment", sa.Text(), nullable=True),
            *_base_columns(),
            sa.CheckConstraint(
                _REQUEST_ENVIRONMENT_CHECK_SQL, name=_REQUEST_ENVIRONMENT_CHECK
            ),
            sa.CheckConstraint(_REQUEST_SOURCE_CHECK_SQL, name=_REQUEST_SOURCE_CHECK),
            sa.CheckConstraint(_REQUEST_STATUS_CHECK_SQL, name=_REQUEST_STATUS_CHECK),
            sa.CheckConstraint(_REQUEST_DECIDED_CHECK_SQL, name=_REQUEST_DECIDED_CHECK),
            sa.ForeignKeyConstraint(
                ["feature_flag_id"], [f"{_SCHEMA}.{_FLAGS}.id"], ondelete="CASCADE"
            ),
            _users_fk("requested_by"),
            _users_fk("decided_by"),
            sa.PrimaryKeyConstraint("id"),
            schema=_SCHEMA,
        )
    if not _relation_exists(_REQUESTS_CREATED_INDEX, "i"):
        op.create_index(
            _REQUESTS_CREATED_INDEX,
            _REQUESTS,
            ["created_at"],
            unique=False,
            schema=_SCHEMA,
        )
    if not _relation_exists(_REQUEST_FLAG_INDEX, "i"):
        op.create_index(
            _REQUEST_FLAG_INDEX,
            _REQUESTS,
            ["feature_flag_id"],
            unique=False,
            schema=_SCHEMA,
        )
    if not _relation_exists(_REQUEST_PENDING_INDEX, "i"):
        op.create_index(
            _REQUEST_PENDING_INDEX,
            _REQUESTS,
            ["feature_flag_id", "environment"],
            unique=True,
            schema=_SCHEMA,
            postgresql_where=sa.text(_REQUEST_PENDING_WHERE),
        )


def upgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError(_OFFLINE_REFUSAL)
    _bounded(_create_absent_policies, _lock_refusal(_USERS))
    _bounded(_create_absent_requests, _lock_refusal(_FLAGS))


def downgrade() -> None:
    """Drops ``flag_approval_requests``, every approval request (pending ones
    included), then ``flag_environment_policies``, every environment's
    approval setting: every environment becomes unprotected and pending
    approval requests are lost; their audit entries stay. Does not refuse over
    data; nothing restores what it drops. A lock it cannot take refuses it,
    with nothing changed."""
    if op.get_context().as_sql:
        raise RuntimeError(_OFFLINE_REFUSAL)

    def drop_present_requests() -> None:
        # Defined inside downgrade() so that a reader of downgrade()'s body
        # (test_flag_approvals_revision.py) sees both drop_table calls.
        if _relation_exists(_REQUESTS, "r"):
            op.drop_table(_REQUESTS, schema=_SCHEMA)

    def drop_present_policies() -> None:
        if _relation_exists(_POLICIES, "r"):
            op.drop_table(_POLICIES, schema=_SCHEMA)

    _bounded(drop_present_requests, _downgrade_lock_refusal(_FLAGS))
    _bounded(drop_present_policies, _downgrade_lock_refusal(_USERS))
