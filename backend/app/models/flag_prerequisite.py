"""Flag prerequisites (#2014): the flags each flag requires.

``flag_prerequisites`` holds one row per requirement: the flag
(``feature_flag_id``) is on only when the flag it requires
(``prerequisite_flag_id``) is, either on (``requirement = 'on'``) or serving
``required_value`` (``requirement = 'value'``). The list belongs to the flag
and applies in every environment; each requirement is evaluated in the
caller's environment.

* ``check_flag_prerequisite_requirement``: ``requirement`` is ``on`` or
  ``value``, so the state "on" and the string value ``"on"`` are never the
  same row;
* ``check_flag_prerequisite_value``: ``required_value`` is set exactly when
  the requirement is a value;
* ``check_flag_prerequisite_not_itself``: a flag never requires itself;
* ``uq_flag_prerequisite``: a flag requires another flag at most once.

Deleting a flag deletes the requirements it has (``ON DELETE CASCADE``);
deleting a flag that another flag requires is refused by the database
(``ON DELETE RESTRICT``), so it can never turn its dependents on. No ORM
relationship: nothing loads the rows first.

Every flag evaluation reads this table, and so do the SDK ruleset and the
stale-flag advice (``backend/app/services/flag_environment_reads.py``).
``PUT /api/v1/feature-flags/{flag_id}/prerequisites`` is its one writer, and
a flag delete answers 409 while another flag requires the flag. Revision
``t2014_flag_prerequisites`` creates it with these names; the revision spells
the same names and conditions as its own literals, because a migration
imports nothing from the application. Downgrading below it refuses while any
row exists.
"""

from sqlalchemy import (
    CheckConstraint,
    Column,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.ext.declarative import declared_attr

from backend.app.core.database_config import get_schema_name

from .base import Base, BaseModel

#: The two kinds of requirement.
REQUIREMENTS = ("on", "value")

REQUIREMENT_CHECK = "check_flag_prerequisite_requirement"
REQUIREMENT_CHECK_SQL = "requirement IN ('on', 'value')"
VALUE_CHECK = "check_flag_prerequisite_value"
VALUE_CHECK_SQL = "(requirement = 'value') = (required_value IS NOT NULL)"
NOT_ITSELF_CHECK = "check_flag_prerequisite_not_itself"
NOT_ITSELF_CHECK_SQL = "feature_flag_id <> prerequisite_flag_id"
UNIQUE = "uq_flag_prerequisite"
PREREQUISITE_INDEX = "ix_flag_prerequisites_prerequisite_flag_id"


def _flags_id() -> str:
    return f"{get_schema_name()}.feature_flags.id"


class FlagPrerequisite(Base, BaseModel):
    """One flag that another flag requires."""

    __tablename__ = "flag_prerequisites"

    feature_flag_id = Column(
        UUID(as_uuid=True),
        ForeignKey(_flags_id(), ondelete="CASCADE"),
        nullable=False,
    )
    prerequisite_flag_id = Column(
        UUID(as_uuid=True),
        ForeignKey(_flags_id(), ondelete="RESTRICT"),
        nullable=False,
    )
    requirement = Column(String(16), nullable=False)
    # ``none_as_null``: Python ``None`` is stored as SQL NULL (an "on"
    # requirement), never as JSON ``null``.
    required_value = Column(JSONB(none_as_null=True), nullable=True)

    @declared_attr
    def __table_args__(cls):
        return (
            CheckConstraint(REQUIREMENT_CHECK_SQL, name=REQUIREMENT_CHECK),
            CheckConstraint(VALUE_CHECK_SQL, name=VALUE_CHECK),
            CheckConstraint(NOT_ITSELF_CHECK_SQL, name=NOT_ITSELF_CHECK),
            UniqueConstraint("feature_flag_id", "prerequisite_flag_id", name=UNIQUE),
            Index(PREREQUISITE_INDEX, "prerequisite_flag_id"),
            {"schema": get_schema_name()},
        )

    def __repr__(self):
        return (
            f"<FlagPrerequisite {self.feature_flag_id} requires "
            f"{self.prerequisite_flag_id}>"
        )
