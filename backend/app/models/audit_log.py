"""
Database model for audit logging.

This module defines the AuditLog model for tracking all user actions and changes
in the experimentation platform. It provides a comprehensive audit trail for
compliance, debugging, and analysis purposes.
"""

import re
from enum import Enum
from typing import Any

from sqlalchemy import Column, DateTime, ForeignKey, Index, String, Text, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.ext.declarative import declared_attr
from sqlalchemy.orm import relationship, validates

from backend.app.core.database_config import get_schema_name

from .base import Base, BaseModel

#: Code points replaced by U+FFFD in audit text.
_REPLACED_TEXT = re.compile("[\x00\ud800-\udfff]")

#: Every String/Text column of ``AuditLog``. A test checks this against the
#: table, so a new text column cannot be left out.
AUDIT_TEXT_COLUMNS = (
    "user_email",
    "action_type",
    "entity_type",
    "entity_name",
    "old_value",
    "new_value",
    "reason",
)


def normalise_audit_text(value: Any) -> Any:
    """Audit text is normalised before it is stored.

    A ``str`` comes back with each code point in ``_REPLACED_TEXT`` replaced
    by U+FFFD; anything else (``None`` included) is returned as is.
    """
    if isinstance(value, str):
        return _REPLACED_TEXT.sub("\ufffd", value)
    return value


class ActionType(str, Enum):
    """Types of actions that can be audited."""

    # Feature Flag Actions
    TOGGLE_ENABLE = "toggle_enable"
    TOGGLE_DISABLE = "toggle_disable"
    FEATURE_FLAG_CREATE = "feature_flag_create"
    FEATURE_FLAG_UPDATE = "feature_flag_update"
    FEATURE_FLAG_DELETE = "feature_flag_delete"
    FEATURE_FLAG_ACTIVATE = "feature_flag_activate"
    FEATURE_FLAG_DEACTIVATE = "feature_flag_deactivate"
    # A flag's settings per environment (#2011): changed in staging or
    # development, and copied from one environment into another.
    FEATURE_FLAG_ENVIRONMENT_UPDATE = "feature_flag_environment_update"
    FEATURE_FLAG_PROMOTE = "feature_flag_promote"
    # Approval requests (#2013): a change filed for approval in an environment
    # that requires it; approved (and applied), rejected, cancelled, or failed
    # when it could not be applied as reviewed.
    APPROVAL_REQUEST_CREATE = "approval_request_create"
    APPROVAL_REQUEST_APPROVE = "approval_request_approve"
    APPROVAL_REQUEST_REJECT = "approval_request_reject"
    APPROVAL_REQUEST_CANCEL = "approval_request_cancel"
    APPROVAL_REQUEST_FAIL = "approval_request_fail"
    # Whether an environment requires approval for flag changes, and who
    # approves there, changed by a superuser (#2013).
    ENVIRONMENT_POLICY_UPDATE = "environment_policy_update"

    # Experiment Actions
    EXPERIMENT_CREATE = "experiment_create"
    EXPERIMENT_UPDATE = "experiment_update"
    EXPERIMENT_DELETE = "experiment_delete"
    EXPERIMENT_START = "experiment_start"
    EXPERIMENT_PAUSE = "experiment_pause"
    EXPERIMENT_COMPLETE = "experiment_complete"
    # A visual experiment's preview links (#1545): one made, or every live one
    # of the experiment ended.
    EXPERIMENT_PREVIEW_LINK_CREATE = "experiment_preview_link_create"
    EXPERIMENT_PREVIEW_LINKS_REVOKE = "experiment_preview_links_revoke"
    # The visual editor's sign-in (#1545): an editor session opened; one
    # closed (opened again, started, link used twice, signed out); an editor
    # link presented again after it was used.
    VISUAL_EDITOR_SESSION_OPENED = "visual_editor_session_opened"
    VISUAL_EDITOR_SESSION_CLOSED = "visual_editor_session_closed"
    VISUAL_EDITOR_TICKET_REUSED = "visual_editor_ticket_reused"
    # A metric's guardrail (#2218), checked by the experiment scheduler: it
    # was breached, or it could not be measured (the reason says why). One
    # entry each time its state and reason change to one of these.
    GUARDRAIL_BREACHED = "guardrail_breached"
    GUARDRAIL_NOT_MEASURED = "guardrail_not_measured"
    # A decision recorded on an experiment (#2598): ship a treatment or keep
    # the control, with the results' verdict at that moment. It changes no
    # status and no traffic.
    EXPERIMENT_DECISION = "experiment_decision"

    # User Actions
    USER_CREATE = "user_create"
    USER_UPDATE = "user_update"
    USER_DELETE = "user_delete"
    USER_LOGIN = "user_login"
    USER_LOGOUT = "user_logout"
    USER_ACTIVATE = "user_activate"
    USER_DEACTIVATE = "user_deactivate"
    # Two-step sign-in (#1812): turned on, turned off, reset by someone else,
    # a recovery code used, and a new set of recovery codes.
    USER_2FA_ENABLE = "user_2fa_enable"
    USER_2FA_DISABLE = "user_2fa_disable"
    USER_2FA_RESET = "user_2fa_reset"
    USER_2FA_RECOVERY_USED = "user_2fa_recovery_used"
    USER_2FA_RECOVERY_REGENERATE = "user_2fa_recovery_regenerate"

    # Permission Actions
    PERMISSION_GRANT = "permission_grant"
    PERMISSION_REVOKE = "permission_revoke"
    ROLE_ASSIGN = "role_assign"
    ROLE_UNASSIGN = "role_unassign"
    # Custom role definitions (the rbac module).
    ROLE_CREATE = "role_create"
    ROLE_UPDATE = "role_update"
    ROLE_DELETE = "role_delete"

    # Safety Actions
    SAFETY_ROLLBACK = "safety_rollback"
    SAFETY_CONFIG_UPDATE = "safety_config_update"
    # Alert hooks (#2217): an outside monitor's way to roll flags back.
    ALERT_HOOK_CREATE = "alert_hook_create"
    ALERT_HOOK_UPDATE = "alert_hook_update"
    ALERT_HOOK_DELETE = "alert_hook_delete"

    # API key Actions
    API_KEY_CREATE = "api_key_create"
    API_KEY_REVOKE = "api_key_revoke"

    # Global holdout Actions
    HOLDOUT_CREATE = "holdout_create"
    HOLDOUT_UPDATE = "holdout_update"
    HOLDOUT_ACTIVATE = "holdout_activate"
    HOLDOUT_DEACTIVATE = "holdout_deactivate"

    # Mutual exclusion group Actions. DELETE archives a group, so the action
    # is ``_archive``.
    MUTUAL_EXCLUSION_GROUP_CREATE = "mutual_exclusion_group_create"
    MUTUAL_EXCLUSION_GROUP_UPDATE = "mutual_exclusion_group_update"
    MUTUAL_EXCLUSION_GROUP_ARCHIVE = "mutual_exclusion_group_archive"

    # Segment Actions. DELETE archives a segment, so the action is ``_archive``.
    SEGMENT_CREATE = "segment_create"
    SEGMENT_UPDATE = "segment_update"
    SEGMENT_ARCHIVE = "segment_archive"

    # The metric library (#2213): a library metric created, changed, archived
    # or restored.
    LIBRARY_METRIC_CREATE = "library_metric_create"
    LIBRARY_METRIC_UPDATE = "library_metric_update"
    LIBRARY_METRIC_ARCHIVE = "library_metric_archive"
    LIBRARY_METRIC_RESTORE = "library_metric_restore"

    # Erasing one app user's data (#2042): one entry when a call starts and
    # one when it finishes, with the same entity_id (the receipt), counts only.
    APP_USER_ERASE_STARTED = "app_user_erase_started"
    APP_USER_ERASED = "app_user_erased"

    # Deleting ended experiments' assignments and events by age (#2042): one
    # entry before a run deletes anything and one when it finishes, with the
    # same entity_id (the run's id), counts only.
    RETENTION_DELETE_STARTED = "retention_delete_started"
    RETENTION_DELETED = "retention_deleted"


class EntityType(str, Enum):
    """Types of entities that can be audited."""

    FEATURE_FLAG = "feature_flag"
    EXPERIMENT = "experiment"
    USER = "user"
    ROLE = "role"
    PERMISSION = "permission"
    SAFETY_CONFIG = "safety_config"
    ROLLOUT_SCHEDULE = "rollout_schedule"
    API_KEY = "api_key"
    HOLDOUT = "holdout"
    MUTUAL_EXCLUSION_GROUP = "mutual_exclusion_group"
    SEGMENT = "segment"
    # A metric of the metric library (#2213).
    LIBRARY_METRIC = "library_metric"
    # An id your app tracks (#2042), not a dashboard account (USER).
    APP_USER = "app_user"
    # A run deleting ended experiments' assignments and events by age (#2042).
    DATA_RETENTION = "data_retention"
    # A flag environment's approval setting (#2013); entity_name is the
    # environment's key.
    ENVIRONMENT = "environment"
    # An alert hook (#2217).
    ALERT_HOOK = "alert_hook"


class AuditLog(Base, BaseModel):
    """Audit log model for tracking all user actions and changes."""

    __tablename__ = "audit_logs"

    # User information
    user_id = Column(
        UUID(as_uuid=True),
        ForeignKey(f"{get_schema_name()}.users.id", ondelete="SET NULL"),
        nullable=True,  # Allow NULL for system actions
    )
    user_email = Column(String(255), nullable=False)

    # Action details
    action_type = Column(String(50), nullable=False)
    entity_type = Column(String(50), nullable=False)
    entity_id = Column(UUID(as_uuid=True), nullable=False)
    entity_name = Column(String(255), nullable=False)

    # Change tracking
    old_value = Column(Text, nullable=True)
    new_value = Column(Text, nullable=True)

    # Additional context
    reason = Column(Text, nullable=True)
    timestamp = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    # Relationships
    user = relationship("User", back_populates="audit_logs")

    @validates(*AUDIT_TEXT_COLUMNS)
    def _normalise_text(self, key: str, value: Any) -> Any:
        """Every writer sets these attributes, so every writer passes here."""
        return normalise_audit_text(value)

    @declared_attr
    def __table_args__(cls):
        schema_name = get_schema_name()
        return (
            # Performance indexes
            Index(
                f"{schema_name}_audit_logs_timestamp_idx",
                "timestamp",
                postgresql_using="btree",
            ),
            Index(f"{schema_name}_audit_logs_user_id_idx", "user_id"),
            Index(f"{schema_name}_audit_logs_entity_idx", "entity_type", "entity_id"),
            Index(f"{schema_name}_audit_logs_action_type_idx", "action_type"),
            # Composite index for common queries
            Index(
                f"{schema_name}_audit_logs_user_timestamp_idx", "user_id", "timestamp"
            ),
            Index(
                f"{schema_name}_audit_logs_entity_timestamp_idx",
                "entity_type",
                "entity_id",
                "timestamp",
            ),
            {"schema": schema_name},
        )

    def __repr__(self) -> str:
        """String representation of the audit log."""
        return (
            f"<AuditLog(id={self.id}, "
            f"action_type={self.action_type}, "
            f"entity_type={self.entity_type}, "
            f"entity_id={self.entity_id}, "
            f"user_email={self.user_email}, "
            f"timestamp={self.timestamp})>"
        )

    @property
    def action_description(self) -> str:
        """Human-readable description of the action."""
        action_descriptions = {
            ActionType.TOGGLE_ENABLE: "enabled",
            ActionType.TOGGLE_DISABLE: "disabled",
            ActionType.FEATURE_FLAG_CREATE: "created",
            ActionType.FEATURE_FLAG_UPDATE: "updated",
            ActionType.FEATURE_FLAG_DELETE: "deleted",
            ActionType.FEATURE_FLAG_ACTIVATE: "activated",
            ActionType.FEATURE_FLAG_DEACTIVATE: "deactivated",
            ActionType.FEATURE_FLAG_ENVIRONMENT_UPDATE: "updated in an environment",
            ActionType.FEATURE_FLAG_PROMOTE: "promoted",
            ActionType.APPROVAL_REQUEST_CREATE: "requested approval for a change",
            ActionType.APPROVAL_REQUEST_APPROVE: "approved a change",
            ActionType.APPROVAL_REQUEST_REJECT: "rejected a change",
            ActionType.APPROVAL_REQUEST_CANCEL: "cancelled a change request",
            ActionType.APPROVAL_REQUEST_FAIL: "failed a change request",
            ActionType.ENVIRONMENT_POLICY_UPDATE: "changed the approval setting",
            ActionType.EXPERIMENT_CREATE: "created",
            ActionType.EXPERIMENT_UPDATE: "updated",
            ActionType.EXPERIMENT_DELETE: "deleted",
            ActionType.EXPERIMENT_START: "started",
            ActionType.EXPERIMENT_PAUSE: "paused",
            ActionType.EXPERIMENT_COMPLETE: "completed",
            ActionType.EXPERIMENT_PREVIEW_LINK_CREATE: "created a preview link",
            ActionType.EXPERIMENT_PREVIEW_LINKS_REVOKE: "revoked the preview links",
            ActionType.VISUAL_EDITOR_SESSION_OPENED: "opened the visual editor",
            ActionType.VISUAL_EDITOR_SESSION_CLOSED: "closed a visual editor session",
            ActionType.VISUAL_EDITOR_TICKET_REUSED: "used a visual editor link twice",
            ActionType.GUARDRAIL_BREACHED: "found a guardrail breached",
            ActionType.GUARDRAIL_NOT_MEASURED: "could not measure a guardrail",
            ActionType.EXPERIMENT_DECISION: "recorded a decision",
            ActionType.USER_CREATE: "created",
            ActionType.USER_UPDATE: "updated",
            ActionType.USER_DELETE: "deleted",
            ActionType.USER_LOGIN: "logged in",
            ActionType.USER_LOGOUT: "logged out",
            ActionType.USER_ACTIVATE: "activated",
            ActionType.USER_DEACTIVATE: "deactivated",
            ActionType.USER_2FA_ENABLE: "turned on two-step sign-in",
            ActionType.USER_2FA_DISABLE: "turned off two-step sign-in",
            ActionType.USER_2FA_RESET: "reset two-step sign-in",
            ActionType.USER_2FA_RECOVERY_USED: "used a recovery code",
            ActionType.USER_2FA_RECOVERY_REGENERATE: "made new recovery codes",
            ActionType.PERMISSION_GRANT: "granted permission",
            ActionType.PERMISSION_REVOKE: "revoked permission",
            ActionType.ROLE_ASSIGN: "assigned role",
            ActionType.ROLE_UNASSIGN: "unassigned role",
            ActionType.ROLE_CREATE: "created role",
            ActionType.ROLE_UPDATE: "updated role",
            ActionType.ROLE_DELETE: "deleted role",
            ActionType.SAFETY_ROLLBACK: "rolled back",
            ActionType.SAFETY_CONFIG_UPDATE: "updated safety config",
            ActionType.ALERT_HOOK_CREATE: "created an alert hook",
            ActionType.ALERT_HOOK_UPDATE: "changed an alert hook",
            ActionType.ALERT_HOOK_DELETE: "deleted an alert hook",
            ActionType.API_KEY_CREATE: "created",
            ActionType.API_KEY_REVOKE: "revoked",
            ActionType.HOLDOUT_CREATE: "created",
            ActionType.HOLDOUT_UPDATE: "updated",
            ActionType.HOLDOUT_ACTIVATE: "activated",
            ActionType.HOLDOUT_DEACTIVATE: "deactivated",
            ActionType.MUTUAL_EXCLUSION_GROUP_CREATE: "created",
            ActionType.MUTUAL_EXCLUSION_GROUP_UPDATE: "updated",
            ActionType.MUTUAL_EXCLUSION_GROUP_ARCHIVE: "archived",
            ActionType.SEGMENT_CREATE: "created",
            ActionType.SEGMENT_UPDATE: "updated",
            ActionType.SEGMENT_ARCHIVE: "archived",
            ActionType.LIBRARY_METRIC_CREATE: "created",
            ActionType.LIBRARY_METRIC_UPDATE: "updated",
            ActionType.LIBRARY_METRIC_ARCHIVE: "archived",
            ActionType.LIBRARY_METRIC_RESTORE: "restored",
            ActionType.APP_USER_ERASE_STARTED: "started erasing an app user's data",
            ActionType.APP_USER_ERASED: "erased an app user's data",
            ActionType.RETENTION_DELETE_STARTED: (
                "started deleting ended experiments' data by age"
            ),
            ActionType.RETENTION_DELETED: "deleted ended experiments' data by age",
        }
        return action_descriptions.get(self.action_type, self.action_type)

    def to_dict(self) -> dict:
        """Convert audit log to dictionary."""
        return {
            "id": str(self.id),
            "timestamp": self.timestamp.isoformat() if self.timestamp else None,
            "user_id": str(self.user_id) if self.user_id else None,
            "user_email": self.user_email,
            "action_type": self.action_type,
            "entity_type": self.entity_type,
            "entity_id": str(self.entity_id),
            "entity_name": self.entity_name,
            "old_value": self.old_value,
            "new_value": self.new_value,
            "reason": self.reason,
            "action_description": self.action_description,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
