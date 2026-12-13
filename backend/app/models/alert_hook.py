"""An alert hook: an outside monitor's way to roll feature flags back (#2217).

One row per hook, read and written by the alert hook routes
(``backend/app/api/v1/endpoints/alert_hooks.py``) through
``backend/app/services/alert_hook_service.py``. Its schema:

* ``id``, ``created_at``, ``updated_at``: :class:`BaseModel`'s columns;
* ``name`` (at most 100 characters, unique: ``uq_alert_hooks_name``);
* ``environment`` (``production`` by default), one of the three flag
  environment names (``check_alert_hook_environment``, the same SQL as
  ``api_keys``' check);
* ``token_hash``: a SHA-256 hex digest, 64 lowercase hexadecimal
  characters (``check_alert_hook_token_hash``);
* ``flag_ids`` and ``tags``: JSON lists, empty by default;
* ``rollback_percentage``: 0 to 100 (``check_alert_hook_rollback_percentage``),
  0 by default;
* ``is_active``: true by default;
* ``recent_alert_ids``: a JSON list, empty by default;
* ``last_received_at`` and ``last_result``: empty until an alert arrives.

No column references another table: there is no foreign key, so creating the
table takes no lock on any existing table. Every default is declared twice,
for the ORM (``default``) and in the database (``server_default``), with the
same value as the revision.

Revision ``t2217_alert_hooks`` creates the table with these names.
Downgrading below that revision drops the table and every hook in it.
"""

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.declarative import declared_attr

from backend.app.core.database_config import get_schema_name

from .base import Base, BaseModel

#: The constraint names and the checks' SQL. The revision spells the same
#: names and SQL as its own literals: a migration imports nothing from the
#: application.
NAME_UNIQUE = "uq_alert_hooks_name"
ENVIRONMENT_CHECK = "check_alert_hook_environment"
ENVIRONMENT_CHECK_SQL = "environment IN ('production', 'staging', 'development')"
TOKEN_HASH_CHECK = "check_alert_hook_token_hash"
TOKEN_HASH_CHECK_SQL = "token_hash ~ '^[0-9a-f]{64}$'"
ROLLBACK_PERCENTAGE_CHECK = "check_alert_hook_rollback_percentage"
ROLLBACK_PERCENTAGE_CHECK_SQL = (
    "rollback_percentage >= 0 AND rollback_percentage <= 100"
)


class AlertHook(Base, BaseModel):
    """One alert hook."""

    __tablename__ = "alert_hooks"

    name = Column(String(100), nullable=False)
    environment = Column(
        String(32),
        nullable=False,
        default="production",
        server_default=text("'production'"),
    )
    token_hash = Column(String(64), nullable=False)
    flag_ids = Column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    tags = Column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    rollback_percentage = Column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    is_active = Column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    recent_alert_ids = Column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    last_received_at = Column(DateTime(timezone=True), nullable=True)
    # ``none_as_null``: Python ``None`` is stored as SQL NULL, never as JSON
    # ``null``.
    last_result = Column(JSONB(none_as_null=True), nullable=True)

    @declared_attr
    def __table_args__(cls):
        return (
            UniqueConstraint("name", name=NAME_UNIQUE),
            CheckConstraint(ENVIRONMENT_CHECK_SQL, name=ENVIRONMENT_CHECK),
            CheckConstraint(TOKEN_HASH_CHECK_SQL, name=TOKEN_HASH_CHECK),
            CheckConstraint(
                ROLLBACK_PERCENTAGE_CHECK_SQL, name=ROLLBACK_PERCENTAGE_CHECK
            ),
            {"schema": get_schema_name()},
        )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<AlertHook {self.id}>"
