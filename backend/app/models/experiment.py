# backend/app/models/experiment.py
"""
Experiment-related database models for the experimentation platform.

This module defines models for experiments, variants, and metrics.
"""

import enum
import secrets
import threading
from datetime import datetime, timedelta
from typing import Optional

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
    Text,
    event,
    text,
)
from sqlalchemy import (
    Enum as SQLAEnum,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.ext.declarative import declared_attr
from sqlalchemy.orm import relationship
from sqlalchemy.orm.base import NEVER_SET, NO_VALUE

from backend.app.core.database_config import get_schema_name
from backend.app.models.column_types import UTCDateTime

from .base import Base, BaseModel


class ExperimentStatus(enum.Enum):
    """Experiment status enum."""

    DRAFT = "draft"
    ACTIVE = "active"
    PAUSED = "paused"
    COMPLETED = "completed"
    ARCHIVED = "archived"


class ExperimentType(enum.Enum):
    """Types of experiments."""

    A_B = "a_b"  # Simple A/B test
    MULTIVARIATE = "mv"  # Test with multiple variants
    SPLIT_URL = "split_url"  # Split test with different URLs
    BANDIT = "bandit"  # Multi-armed bandit


class MetricType(enum.Enum):
    """Types of metrics."""

    CONVERSION = "conversion"  # Binary conversion event
    REVENUE = "revenue"  # Revenue/monetary value
    COUNT = "count"  # Event count
    DURATION = "duration"  # Time duration
    CUSTOM = "custom"  # Custom metric


#: What an experiment stores when its creator names no correction method or
#: confidence level (#580), and what the migration backfills.
DEFAULT_CORRECTION_METHOD = "benjamini_hochberg"
DEFAULT_CONFIDENCE_LEVEL = 0.95

#: An experiment's traffic coverage when nothing else is stored (#1932): every
#: eligible user is enrolled. What the migration fills every existing row with.
MAX_COVERAGE_PERCENTAGE = 100


class Experiment(Base, BaseModel):
    """Experiment model for A/B testing."""

    __tablename__ = "experiments"

    name = Column(String(100), nullable=False)
    # Stable, human-readable identifier used by the SDK-facing tracking API
    # (`experiment_key`).  Generated from the name on create when not given.
    key = Column(String(100), unique=True, nullable=True, index=True)
    description = Column(Text)
    hypothesis = Column(Text)
    status = Column(
        SQLAEnum(ExperimentStatus),
        default=ExperimentStatus.DRAFT,
        nullable=False,
        index=True,
    )
    experiment_type = Column(
        SQLAEnum(ExperimentType),
        default=ExperimentType.A_B,
        nullable=False,
    )
    owner_id = Column(
        UUID(as_uuid=True),
        ForeignKey(f"{get_schema_name()}.users.id", ondelete="SET NULL"),
    )
    # UTC, stored without a zone; see UTCDateTime.
    start_date = Column(UTCDateTime)
    end_date = Column(UTCDateTime)
    # When a PAUSED experiment is due to resume (#436).  Only a PAUSED
    # experiment may carry one: ``ck_experiments_resume_only_when_paused``
    # below refuses any other status with a value set.
    resume_at = Column(DateTime(timezone=True), nullable=True)
    targeting_rules = Column(JSONB)  # For user segmentation
    metrics = Column(JSONB)  # Metrics to track
    tags = Column(JSONB)  # For categorization
    # Free-form notes/insights managed via POST /experiments/{id}/metadata.
    # (Named experiment_metadata because `metadata` is reserved by SQLAlchemy.)
    experiment_metadata = Column(JSONB, nullable=True)

    # Issue #22: MAB optimization type
    optimization_type = Column(
        SQLAEnum(
            "fixed",
            "thompson_sampling",
            "ucb1",
            "epsilon_greedy",
            name="optimization_type_enum",
        ),
        nullable=False,
        default="fixed",
    )

    # EP-021: Sequential testing configuration
    sequential_testing_enabled = Column(Boolean, default=False, nullable=False)
    sequential_testing_method = Column(
        SQLAEnum("msprt", "always_valid", name="sequential_testing_method_enum"),
        nullable=True,
    )
    sequential_testing_config = Column(JSONB, nullable=True)

    # Issue #21: CUPED variance reduction configuration
    variance_reduction_config = Column(JSONB, nullable=True)

    # #580: how the frequentist results judge this experiment. The results,
    # the sample-size plan, the export and the report use these unless a
    # request names its own. Both are locked once the experiment leaves draft.
    # The server defaults are what the migration backfills, and what lets an
    # older image that does not know the columns keep inserting experiments.
    correction_method = Column(
        String(32),
        nullable=False,
        default=DEFAULT_CORRECTION_METHOD,
        server_default=text("'benjamini_hochberg'"),
    )
    confidence_level = Column(
        Float,
        nullable=False,
        default=DEFAULT_CONFIDENCE_LEVEL,
        server_default=text("0.95"),
    )

    # EP-022: Mutual exclusion group membership
    mutual_exclusion_group_id = Column(
        UUID(as_uuid=True),
        ForeignKey(
            f"{get_schema_name()}.mutual_exclusion_groups.id",
            ondelete="SET NULL",
        ),
        nullable=True,
    )

    # EP-035: Bayesian experimentation columns
    bayesian_enabled = Column(Boolean, default=False, nullable=False)
    bayesian_config = Column(JSONB, nullable=True)  # BayesianConfig serialized as JSON
    bayesian_decision = Column(String(32), nullable=True)  # BayesianDecision value

    # EP-036: Split URL testing configuration
    # Example: {"variants": [{"url": "https://example.com/a", "traffic_allocation": 50},
    #                         {"url": "https://example.com/b", "traffic_allocation": 50}],
    #           "cookie_name": "split_url_exp_key"}
    split_url_config = Column(JSONB, nullable=True)

    # #448: balance the split within groups as users arrive.
    # ``{"attribute": "<key>", "values": [...]}`` (``values`` left out for a
    # closed ``web_*`` key); null balances nothing. Locked after draft.
    balance_within = Column(JSONB, nullable=True)
    # The key of the block order (64 hex characters). Server-side only: made
    # by the ``_make_balance_seed_*`` mapper listeners below when
    # ``balance_within`` is first set, never in a response, an export or a
    # clone.
    balance_seed = Column(String(64), nullable=True)

    # #1545: a visual experiment's pages, the page its editor opens and its
    # goals (backend/app/schemas/visual.py, VisualConfig). Null on every other
    # experiment. Locked once the experiment leaves draft, and never removed
    # from a visual draft.
    visual_config = Column(JSONB, nullable=True)

    # #1932: traffic coverage, the whole-number share (1 to 100) of the users
    # who pass every other eligibility check that the experiment enrols
    # (``consistent_hash.in_coverage``); 100 enrols all of them. Nothing sets
    # another value yet. The server default is what the migration fills every
    # existing row with, and what lets an older image that does not know the
    # column keep inserting experiments.
    coverage_percentage = Column(
        Integer,
        nullable=False,
        default=MAX_COVERAGE_PERCENTAGE,
        server_default=text("100"),
    )

    # #2598: how the experiment is to be judged (``decision_criteria``: a
    # target effect and a minimum runtime) and the decision last recorded on
    # it (``decision_record``). Both with no default. A create or a draft's
    # update that sends ``decision_criteria`` writes it, and a clone copies
    # it; ``none_as_null``: Python ``None`` (left out, or null sent) is stored
    # as SQL NULL, never as JSON ``null``. The results read it
    # (``services/decision.py`` decides from it). ``POST
    # /api/v1/experiments/{id}/decision`` alone writes ``decision_record``,
    # the latest decision recorded, and nothing reads it.
    # ``t2598_decision_criteria`` adds them.
    decision_criteria = Column(JSONB(none_as_null=True), nullable=True)
    decision_record = Column(JSONB, nullable=True)

    # #2599: the event that is to start counting a user in the results (an
    # activation event), or NULL for none. NULL on every row, with no
    # default: nothing reads or writes it yet. The assignment and tracking
    # paths leave it out of every experiment row they load
    # (``assignment_service.WITHOUT_DECISION_COLUMNS``).
    # ``t2599_metric_kinds`` adds it.
    activation_event_name = Column(String(100), nullable=True)

    # EP-057: Multi-Tenant Workspace isolation (nullable for backwards-compatibility).
    # The seam: a bare indexed UUID, not a ForeignKey. `workspaces` is the
    # workspaces module's table, and a ForeignKey here is the only thing in
    # the core ORM that reaches across the boundary — with it, importing this
    # module without the module's models raises NoReferencedTableError. The
    # constraint is attached from the module's side instead -- see
    # models/workspace.py, which appends it (use_alter, ON DELETE SET NULL)
    # whenever the module's models are loaded; the core leaves the column
    # unconstrained and nothing reads it.
    workspace_id = Column(
        UUID(as_uuid=True),
        nullable=True,
        index=True,
    )

    # Relationships
    owner = relationship("User", back_populates="experiments")
    variants = relationship(
        "Variant",
        back_populates="experiment",
        cascade="all, delete-orphan",
        # Creation order, the id as the tie-breaker, so that "the first
        # treatment" is the same arm on every call (#929). Without an ORDER BY
        # PostgreSQL returns the rows in their physical order, which a row
        # rewritten later in the heap or a plain ANALYZE can change.
        order_by="[Variant.created_at, Variant.id]",
    )
    metric_definitions = relationship(
        "Metric",
        back_populates="experiment",
        cascade="all, delete-orphan",
        # By name in code-point order (COLLATE "C": uppercase before lowercase,
        # as Python sorts strings), the id as the tie-breaker, so that the
        # metrics come in the same order on every read, and with no primary the
        # first is the one GET /results lists first (#2383). The database's
        # own collation could put "alpha" before "Zeta". Without an ORDER BY
        # PostgreSQL returns the rows in their physical order, which a row
        # rewritten later in the heap or a plain ANALYZE can change.
        order_by="[Metric.name.collate('C'), Metric.id]",
    )
    events = relationship(
        "Event", back_populates="experiment", cascade="all, delete-orphan"
    )
    reports = relationship("Report", back_populates="experiment", cascade="all, delete")

    # Add assignments relationship
    assignments = relationship(
        "Assignment", back_populates="experiment", cascade="all, delete-orphan"
    )

    # EP-022: Mutual exclusion group relationship
    mutual_exclusion_group = relationship(
        "MutualExclusionGroup", back_populates="experiments"
    )

    # Issue #22: MAB bandit state (one-to-one)
    bandit_state = relationship(
        "BanditState", back_populates="experiment", uselist=False
    )

    @declared_attr
    def __table_args__(cls):
        schema_name = get_schema_name()
        return (
            # Composite index for finding active experiments within a date range
            Index(
                f"{schema_name}_experiment_status_dates",
                "status",
                "start_date",
                "end_date",
            ),
            # Owner + status index for quickly finding a user's active experiments
            Index(f"{schema_name}_experiment_owner_status", "owner_id", "status"),
            # Ensure end_date is after start_date
            CheckConstraint(
                "end_date IS NULL OR start_date IS NULL OR end_date > start_date",
                name="check_experiment_dates",
            ),
            # A resume time belongs to a paused experiment and to nothing else.
            # The status enum is stored by NAME, hence 'PAUSED'.
            CheckConstraint(
                "resume_at IS NULL OR status = 'PAUSED'",
                name="ck_experiments_resume_only_when_paused",
            ),
            # #580: the same names and SQL as migration 806901fb7735.
            CheckConstraint(
                "correction_method IN ('none', 'bonferroni', 'benjamini_hochberg')",
                name="ck_experiments_correction_method",
            ),
            CheckConstraint(
                "confidence_level >= 0.80 AND confidence_level <= 0.99",
                name="ck_experiments_confidence_level",
            ),
            # #1932: the same name and SQL as migration t1932_experiment_coverage.
            CheckConstraint(
                "coverage_percentage BETWEEN 1 AND 100",
                name="ck_experiments_coverage_percentage",
            ),
            {"schema": schema_name},
        )

    def __repr__(self):
        return f"<Experiment {self.name}>"


_variant_clock_lock = threading.Lock()
_last_variant_created_at: Optional[datetime] = None


def next_variant_created_at() -> datetime:
    """A ``created_at`` strictly later than any this process gave a variant (#1469).

    ``Experiment.variants`` is ordered by ``[created_at, id]``, and create,
    update and clone insert every variant of an experiment in one request. On
    a fast machine two rows can share a microsecond, and the random uuid then
    decides the order: which treatment sequential testing compares with the
    control, and which variant a bucket maps to for a new user. Handing out a
    strictly increasing value makes the order the insertion order.
    """
    global _last_variant_created_at
    with _variant_clock_lock:
        now = datetime.utcnow()
        last = _last_variant_created_at
        if last is not None and now <= last:
            now = last + timedelta(microseconds=1)
        _last_variant_created_at = now
        return now


@event.listens_for(Experiment.status, "set", active_history=True)
def _clear_resume_on_status_change(target, value, oldvalue, initiator):
    """Drop a scheduled resume whenever the status really changes (#436).

    A resume time is scheduled on a PAUSED experiment and means "resume this
    pause at T". Any change of status -- a start, a completion, an archive, a
    new pause after a resume, or the scheduler's own activation -- ends that
    pause, so the resume goes with it. Doing it here covers every writer that
    assigns ``Experiment.status`` through the ORM, present and future.

    ``active_history=True`` loads the previous value when the instance has
    been expired (after a commit), so re-assigning the same status is
    recognised as no change and keeps the resume. A previous value that was
    never loaded or set (a new, unsaved instance) is not a change either.

    A Core ``UPDATE`` never reaches this listener; the
    ``ck_experiments_resume_only_when_paused`` constraint then refuses a
    non-PAUSED row that still carries a resume time.
    """
    if oldvalue is NO_VALUE or oldvalue is NEVER_SET:
        return
    if value == oldvalue:
        return
    target.resume_at = None


def new_balance_seed() -> str:
    """A fresh block-order key for a balanced experiment: 32 random bytes as
    64 hex characters (#448)."""
    return secrets.token_hex(32)


@event.listens_for(Experiment, "before_insert")
def _make_balance_seed_on_insert(mapper, connection, target):
    """Every new experiment that balances gets its own block-order key (#448).

    The one place the key is made, for every writer that inserts an
    experiment through the ORM -- create, clone, a seed script -- so a value
    the writer carried (a body's, or the clone's source's) is never kept. An
    experiment that balances nothing has none.
    """
    target.balance_seed = new_balance_seed() if target.balance_within else None


@event.listens_for(Experiment, "before_update")
def _make_balance_seed_on_update(mapper, connection, target):
    """A draft that starts to balance gets its key in the same write (#448).

    Kept from then on: a key already made is never replaced, so the users a
    group has already placed keep their places.
    """
    if target.balance_within and not target.balance_seed:
        target.balance_seed = new_balance_seed()


class Variant(Base, BaseModel):
    """Variant model for experiment variations."""

    __tablename__ = "variants"

    experiment_id = Column(
        UUID(as_uuid=True),
        ForeignKey(f"{get_schema_name()}.experiments.id", ondelete="CASCADE"),
        nullable=False,
    )
    name = Column(String(100), nullable=False)
    description = Column(Text)
    is_control = Column(Boolean, default=False)
    traffic_allocation = Column(Integer, default=50)  # Percentage of traffic
    configuration = Column(JSONB)  # Settings specific to this variant
    # #1545: a visual experiment's page changes for this variant
    # (backend/app/schemas/visual.py, VisualChanges). Never on the control.
    visual_changes = Column(JSONB, nullable=True)

    # Relationships
    experiment = relationship("Experiment", back_populates="variants")
    assignments = relationship(
        "Assignment", back_populates="variant", cascade="all, delete-orphan"
    )
    # Add events relationship
    events = relationship(
        "Event", back_populates="variant", cascade="all, delete-orphan"
    )

    @declared_attr
    def __table_args__(cls):
        schema_name = get_schema_name()
        return (
            # Composite index for quickly finding variants of an experiment
            Index(f"{schema_name}_variant_experiment", "experiment_id"),
            # Check that traffic allocation is between 0 and 100
            CheckConstraint(
                "traffic_allocation >= 0 AND traffic_allocation <= 100",
                name="check_traffic_allocation",
            ),
            {"schema": schema_name},
        )

    def __repr__(self):
        return f"<Variant {self.name}>"


#: The longest conversion window a metric can have, in hours (365 days): the
#: bound of the warehouse analysis's ``conversion_window_hours`` (#1934).
#: ``t1934_metric_window`` writes the same number into the check.
MAX_CONVERSION_WINDOW_HOURS = 8760

#: The longest a metric's kind can be, in characters (#2599): the length of a
#: library metric's ``metric_type``.
METRIC_KIND_LENGTH = 20
#: #2599's three checks on a metric's windows, which ``LibraryMetric`` has too
#: under its own names: a delay and a lookback are each NULL or a whole number
#: of hours from 1 to the conversion window's bound, and a lookback is never
#: stored with a conversion window. ``t2599_metric_kinds`` writes the same
#: conditions as its own literals.
DELAY_CHECK_SQL = (
    f"delay_hours IS NULL OR delay_hours BETWEEN 1 AND {MAX_CONVERSION_WINDOW_HOURS}"
)
LOOKBACK_CHECK_SQL = (
    "lookback_hours IS NULL OR lookback_hours "
    f"BETWEEN 1 AND {MAX_CONVERSION_WINDOW_HOURS}"
)
LOOKBACK_WITHOUT_WINDOW_CHECK_SQL = (
    "lookback_hours IS NULL OR conversion_window_hours IS NULL"
)


class Metric(Base, BaseModel):
    """Metric model for experiment measurements."""

    __tablename__ = "metrics"

    experiment_id = Column(
        UUID(as_uuid=True),
        ForeignKey(f"{get_schema_name()}.experiments.id", ondelete="CASCADE"),
        nullable=False,
    )
    name = Column(String(100), nullable=False)
    description = Column(Text)
    event_name = Column(String(100), nullable=False, index=True)
    metric_type = Column(
        SQLAEnum(MetricType), default=MetricType.CONVERSION, nullable=False
    )
    is_primary = Column(Boolean, default=False)
    aggregation_method = Column(String(50), default="average")
    minimum_sample_size = Column(Integer, default=100)
    expected_effect = Column(Float)
    event_value_path = Column(String(100))
    lower_is_better = Column(Boolean, default=False)
    # How many hours after a user's assignment the metric counts that user's
    # events (#1934); NULL counts every event. The results read it
    # (event_matching.windowed_users); create and a draft's PUT set it
    # (MetricBase).
    conversion_window_hours = Column(Integer, nullable=True)
    # The library metric this metric was copied from (#2213), or NULL. A record
    # only: no foreign key, no index and no default. Create, a draft's PUT and
    # clone write it (MetricBase); no result or analysis reads it.
    # ``t2213_metric_library`` adds it.
    library_metric_id = Column(UUID(as_uuid=True), nullable=True)
    # #2599, storage only: a metric's kind (``kind``; NULL means its
    # ``metric_type``, as today), the events a kind of more than one event is
    # to read (``definition``), and two windows in hours, each NULL for none:
    # a delay after the assignment (``delay_hours``) and a lookback before the
    # analysis ends (``lookback_hours``). NULL on every row, with no default:
    # nothing reads or writes any of them yet. ``t2599_metric_kinds`` adds
    # them, with the three checks below.
    kind = Column(String(METRIC_KIND_LENGTH), nullable=True)
    definition = Column(JSONB, nullable=True)
    delay_hours = Column(Integer, nullable=True)
    lookback_hours = Column(Integer, nullable=True)

    # Relationships
    experiment = relationship("Experiment", back_populates="metric_definitions")

    @declared_attr
    def __table_args__(cls):
        schema_name = get_schema_name()
        return (
            # Composite index for experiment + event
            Index(
                f"{schema_name}_metric_experiment_event", "experiment_id", "event_name"
            ),
            # NULL, or a whole number of hours from 1 to 8760
            CheckConstraint(
                "conversion_window_hours IS NULL OR conversion_window_hours "
                f"BETWEEN 1 AND {MAX_CONVERSION_WINDOW_HOURS}",
                name="check_metric_conversion_window",
            ),
            # #2599: the delay and the lookback, each NULL or a whole number
            # of hours from 1 to 8760, and never a lookback with a window
            CheckConstraint(DELAY_CHECK_SQL, name="check_metric_delay"),
            CheckConstraint(LOOKBACK_CHECK_SQL, name="check_metric_lookback"),
            CheckConstraint(
                LOOKBACK_WITHOUT_WINDOW_CHECK_SQL,
                name="check_metric_lookback_without_conversion_window",
            ),
            # Ensure unique metric names within an experiment
            Index(
                f"{schema_name}_metric_experiment_name",
                "experiment_id",
                "name",
                unique=True,
            ),
            {"schema": schema_name},
        )

    def __repr__(self):
        return f"<Metric {self.name}>"


@event.listens_for(Variant, "before_insert")
def _order_variants_by_insertion(mapper, connection, target):
    """Stamp a variant that has no ``created_at`` with a strictly later one (#1469).

    Runs per instance in the order the unit of work inserts them, which is the
    order they were added. A ``created_at`` the caller set is kept.
    """
    if target.created_at is None:
        target.created_at = next_variant_created_at()
