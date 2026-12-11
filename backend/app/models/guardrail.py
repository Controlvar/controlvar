"""A guardrail: a harm threshold on an experiment metric or a rollout schedule (#2218).

One row per guardrail. An experiment metric's guardrail is written with its
metric (``services/experiment_service.py``) and checked by the experiment
scheduler (``services/experiment_guardrails.py``); a rollout schedule's is
written with its schedule (``services/rollout_service.py``) and checked by the
rollout scheduler (``services/rollout_guardrails.py``). This is its schema:

* ``id``, ``created_at``, ``updated_at``: :class:`BaseModel`'s columns;
* exactly one parent (``check_guardrail_one_parent``): ``metric_id``, an
  experiment metric's guardrail (foreign key ``guardrails_metric_id_fkey``,
  ON DELETE CASCADE, at most one per metric: ``uq_guardrails_metric_id``), or
  ``rollout_schedule_id``, a rollout schedule's (foreign key
  ``guardrails_rollout_schedule_id_fkey``, ON DELETE CASCADE, indexed by
  ``ix_guardrails_rollout_schedule_id``);
* a rollout schedule's guardrail names its own metric: ``name``,
  ``event_name``, ``metric_type`` and ``lower_is_better``, all nullable;
* the definition: ``max_harm_percent``, ``action`` (``alert`` by default) and
  ``min_users`` (1000 by default);
* the last check: ``state`` (``not_measured`` by default), ``reason``
  (``not_checked_yet`` by default), ``checked_at``, ``measured_stage_id``,
  ``reading``, ``alerted``, ``acted_at`` and ``action_result``.

Deleting a metric, an experiment, a rollout schedule or a flag deletes its
guardrails in the database (ON DELETE CASCADE). No model declares a
relationship to this one. Every default is declared twice, for the ORM
(``default``) and in the database (``server_default``), with the same value
as the revision.

Revision ``t2218_guardrails`` creates the table with these names. Downgrading
below that revision drops the table and every guardrail in it.
"""

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.ext.declarative import declared_attr

from backend.app.core.database_config import get_schema_name

from .base import Base, BaseModel

#: The constraint and index names and the check's SQL. The revision spells the
#: same names and SQL as its own literals: a migration imports nothing from the
#: application. The foreign keys carry PostgreSQL's own default names.
METRIC_FOREIGN_KEY = "guardrails_metric_id_fkey"
SCHEDULE_FOREIGN_KEY = "guardrails_rollout_schedule_id_fkey"
METRIC_UNIQUE = "uq_guardrails_metric_id"
SCHEDULE_INDEX = "ix_guardrails_rollout_schedule_id"
ONE_PARENT_CHECK = "check_guardrail_one_parent"
ONE_PARENT_CHECK_SQL = "(metric_id IS NULL) <> (rollout_schedule_id IS NULL)"


class Guardrail(Base, BaseModel):
    """One guardrail."""

    __tablename__ = "guardrails"

    metric_id = Column(
        UUID(as_uuid=True),
        ForeignKey(
            f"{get_schema_name()}.metrics.id",
            ondelete="CASCADE",
            name=METRIC_FOREIGN_KEY,
        ),
        nullable=True,
    )
    rollout_schedule_id = Column(
        UUID(as_uuid=True),
        ForeignKey(
            f"{get_schema_name()}.rollout_schedules.id",
            ondelete="CASCADE",
            name=SCHEDULE_FOREIGN_KEY,
        ),
        nullable=True,
    )
    name = Column(String(100), nullable=True)
    event_name = Column(String(100), nullable=True)
    metric_type = Column(String(20), nullable=True)
    lower_is_better = Column(Boolean, nullable=True)
    max_harm_percent = Column(Float, nullable=False)
    action = Column(
        String(20), nullable=False, default="alert", server_default=text("'alert'")
    )
    min_users = Column(
        Integer, nullable=False, default=1000, server_default=text("1000")
    )
    state = Column(
        String(20),
        nullable=False,
        default="not_measured",
        server_default=text("'not_measured'"),
    )
    reason = Column(
        String(32),
        nullable=True,
        default="not_checked_yet",
        server_default=text("'not_checked_yet'"),
    )
    checked_at = Column(DateTime(timezone=True), nullable=True)
    measured_stage_id = Column(UUID(as_uuid=True), nullable=True)
    # ``none_as_null``: Python ``None`` is stored as SQL NULL, never as JSON
    # ``null``.
    reading = Column(JSONB(none_as_null=True), nullable=True)
    alerted = Column(String(64), nullable=True)
    acted_at = Column(DateTime(timezone=True), nullable=True)
    action_result = Column(String(32), nullable=True)

    @declared_attr
    def __table_args__(cls):
        return (
            UniqueConstraint("metric_id", name=METRIC_UNIQUE),
            CheckConstraint(ONE_PARENT_CHECK_SQL, name=ONE_PARENT_CHECK),
            Index(SCHEDULE_INDEX, "rollout_schedule_id"),
            {"schema": get_schema_name()},
        )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<Guardrail {self.id}>"
