"""Approvals for flag changes in protected environments (#2013): the two tables.

* ``flag_environment_policies``: whether an environment requires approval for
  flag changes, and which role approves there. At most one row per
  environment (``uq_flag_environment_policy``); no row means the environment
  does not require approval, which is every environment after the upgrade.
  ``updated_by`` is the superuser who last changed the row.
* ``flag_approval_requests``: a change to one flag's settings in one
  environment, waiting for an approver or decided. ``changes`` holds the
  settings the requester asked for and ``base`` the environment's settings
  when the request was made; ``source_environment`` is set only for a
  promotion. A request is ``pending`` until it is ``applied``, ``failed``,
  ``rejected`` or ``cancelled``, all four final, and ``decided_at`` is set
  exactly when it is no longer pending (``check_flag_approval_request_decided``).
  At most one request per flag and environment is pending
  (``uq_flag_approval_request_pending``, a partial unique index).

Every flag change route that a policy can refuse or hold reads the policy on
each request (``backend/app/api/flag_approval_gate.py``); the environment PUT
and a promotion file requests, and ``/approval-requests`` decides them. Only
a superuser's ``PUT /environments/{environment}`` writes a policy row; it
never removes one. Deleting a flag deletes its requests (``ON
DELETE CASCADE``; no ORM relationship, so nothing loads them first); deleting
a user keeps the rows and empties the reference (``ON DELETE SET NULL``), as
``audit_logs.user_id`` does.

Revision ``t2013_flag_approvals`` creates both tables with these names; the
revision spells the same names and conditions as its own literals, because a
migration imports nothing from the application. Downgrading below it drops
both tables: every environment then requires no approval, and every request,
pending ones included, is lost.
"""

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    false,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.ext.declarative import declared_attr

from backend.app.core.database_config import get_schema_name

from .base import Base, BaseModel

#: The environments a policy or a request names.
ENVIRONMENTS = ("production", "staging", "development")
#: Who may approve under a policy, besides superusers.
APPROVER_ROLES = ("ADMIN", "DEVELOPER")
#: A request's statuses; every one but ``pending`` is final.
REQUEST_STATUSES = ("pending", "applied", "failed", "rejected", "cancelled")

POLICY_ENVIRONMENT_CHECK = "check_flag_environment_policy_name"
POLICY_ENVIRONMENT_CHECK_SQL = "environment IN ('production', 'staging', 'development')"
POLICY_APPROVER_CHECK = "check_flag_environment_policy_approver"
POLICY_APPROVER_CHECK_SQL = "approver_role IN ('ADMIN', 'DEVELOPER')"
POLICY_UNIQUE = "uq_flag_environment_policy"

REQUEST_ENVIRONMENT_CHECK = "check_flag_approval_request_environment"
REQUEST_ENVIRONMENT_CHECK_SQL = (
    "environment IN ('production', 'staging', 'development')"
)
REQUEST_SOURCE_CHECK = "check_flag_approval_request_source"
REQUEST_SOURCE_CHECK_SQL = (
    "source_environment IS NULL OR "
    "source_environment IN ('production', 'staging', 'development')"
)
REQUEST_STATUS_CHECK = "check_flag_approval_request_status"
REQUEST_STATUS_CHECK_SQL = (
    "status IN ('pending', 'applied', 'failed', 'rejected', 'cancelled')"
)
REQUEST_DECIDED_CHECK = "check_flag_approval_request_decided"
REQUEST_DECIDED_CHECK_SQL = "(status = 'pending') = (decided_at IS NULL)"
REQUEST_FLAG_INDEX = "ix_flag_approval_requests_feature_flag_id"
REQUEST_PENDING_INDEX = "uq_flag_approval_request_pending"
REQUEST_PENDING_WHERE = "status = 'pending'"


def _users_id() -> str:
    return f"{get_schema_name()}.users.id"


class FlagEnvironmentPolicy(Base, BaseModel):
    """Whether one environment requires approval for flag changes."""

    __tablename__ = "flag_environment_policies"

    environment = Column(String(32), nullable=False)
    # ``server_default`` is load-bearing: a row written naming only the
    # environment requires nothing, and admins approve.
    requires_approval = Column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    approver_role = Column(
        String(32), nullable=False, default="ADMIN", server_default=text("'ADMIN'")
    )
    updated_by = Column(
        UUID(as_uuid=True),
        ForeignKey(_users_id(), ondelete="SET NULL"),
        nullable=True,
    )

    @declared_attr
    def __table_args__(cls):
        return (
            CheckConstraint(
                POLICY_ENVIRONMENT_CHECK_SQL, name=POLICY_ENVIRONMENT_CHECK
            ),
            CheckConstraint(POLICY_APPROVER_CHECK_SQL, name=POLICY_APPROVER_CHECK),
            UniqueConstraint("environment", name=POLICY_UNIQUE),
            {"schema": get_schema_name()},
        )

    def __repr__(self):
        return f"<FlagEnvironmentPolicy {self.environment}>"


class FlagApprovalRequest(Base, BaseModel):
    """A change to one flag in one environment that waits for an approver.

    ``created_at`` is when it was requested.
    """

    __tablename__ = "flag_approval_requests"

    feature_flag_id = Column(
        UUID(as_uuid=True),
        ForeignKey(f"{get_schema_name()}.feature_flags.id", ondelete="CASCADE"),
        nullable=False,
    )
    environment = Column(String(32), nullable=False)
    source_environment = Column(String(32), nullable=True)
    changes = Column(JSONB, nullable=False)
    base = Column(JSONB, nullable=False)
    status = Column(
        String(32), nullable=False, default="pending", server_default=text("'pending'")
    )
    requested_by = Column(
        UUID(as_uuid=True),
        ForeignKey(_users_id(), ondelete="SET NULL"),
        nullable=True,
    )
    decided_by = Column(
        UUID(as_uuid=True),
        ForeignKey(_users_id(), ondelete="SET NULL"),
        nullable=True,
    )
    decided_at = Column(DateTime, nullable=True)
    decision_comment = Column(Text, nullable=True)

    @declared_attr
    def __table_args__(cls):
        return (
            CheckConstraint(
                REQUEST_ENVIRONMENT_CHECK_SQL, name=REQUEST_ENVIRONMENT_CHECK
            ),
            CheckConstraint(REQUEST_SOURCE_CHECK_SQL, name=REQUEST_SOURCE_CHECK),
            CheckConstraint(REQUEST_STATUS_CHECK_SQL, name=REQUEST_STATUS_CHECK),
            CheckConstraint(REQUEST_DECIDED_CHECK_SQL, name=REQUEST_DECIDED_CHECK),
            Index(REQUEST_FLAG_INDEX, "feature_flag_id"),
            Index(
                REQUEST_PENDING_INDEX,
                "feature_flag_id",
                "environment",
                unique=True,
                postgresql_where=text(REQUEST_PENDING_WHERE),
            ),
            {"schema": get_schema_name()},
        )

    def __repr__(self):
        return (
            f"<FlagApprovalRequest {self.feature_flag_id}:{self.environment} "
            f"{self.status}>"
        )
