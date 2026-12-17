"""
SQLAlchemy models for metrics collection and storage.

This module defines the database models for storing metrics data,
including flag evaluations, targeting rule matches, segment coverage,
and error tracking.
"""

from datetime import datetime
from enum import Enum

from sqlalchemy import (
    Column,
    ColumnElement,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    and_,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.ext.declarative import declared_attr
from sqlalchemy.orm import relationship

from backend.app.core.database_config import get_schema_name
from backend.app.models.base import Base, BaseModel


class MetricType(str, Enum):
    """Types of metrics that can be collected."""

    FLAG_EVALUATION = "flag_evaluation"  # Feature flag was evaluated
    RULE_MATCH = "rule_match"  # Targeting rule was matched
    SEGMENT_MATCH = "segment_match"  # User segment was matched
    ERROR = "error"  # An error occurred during evaluation
    LATENCY = "latency"  # Time taken to evaluate a flag


class AggregationPeriod(str, Enum):
    """Time periods for metric aggregation."""

    MINUTE = "minute"
    HOUR = "hour"
    DAY = "day"
    WEEK = "week"
    MONTH = "month"
    TOTAL = "total"  # Aggregate of all time


class RawMetric(Base, BaseModel):
    """
    Raw, unaggregated metrics collected during system operation.

    Used for high-resolution data that will later be aggregated.
    Keep these rows after aggregation: an aggregate bucket is rebuilt from its
    raw rows (``MetricsService.aggregate_metrics``) each time the metrics
    scheduler or ``POST /api/v1/metrics/aggregate`` covers it, and repairing
    stored aggregates (#2294) reads them.
    """

    __tablename__ = "raw_metrics"

    metric_type = Column(String(50), nullable=False, index=True)
    timestamp = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)
    feature_flag_id = Column(
        UUID(as_uuid=True),
        ForeignKey(f"{get_schema_name()}.feature_flags.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    targeting_rule_id = Column(String(255), nullable=True, index=True)
    user_id = Column(String(255), nullable=True, index=True)
    segment_id = Column(
        UUID(as_uuid=True),
        ForeignKey(f"{get_schema_name()}.segments.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    value = Column(Float, nullable=True)  # Numeric value (e.g., latency in ms)
    count = Column(Integer, nullable=False, default=1)  # Number of occurrences
    meta_data = Column(JSONB, nullable=True)  # Additional context data

    # Relationships
    feature_flag = relationship("FeatureFlag", back_populates="raw_metrics")
    segment = relationship("Segment", back_populates="raw_metrics")

    @declared_attr
    def __table_args__(cls):
        schema_name = get_schema_name()
        return (
            # Composite index for time-based queries for a specific flag
            Index(
                f"{schema_name}_raw_metric_flag_time", "feature_flag_id", "timestamp"
            ),
            # Composite index for user + flag evaluations
            Index(f"{schema_name}_raw_metric_user_flag", "user_id", "feature_flag_id"),
            {"schema": schema_name},
        )

    def __repr__(self):
        return f"<RawMetric {self.id}: {self.metric_type} at {self.timestamp}>"


class AggregatedMetric(Base, BaseModel):
    """
    Aggregated metrics for efficient querying and analysis.

    This table stores pre-aggregated metrics based on different time periods
    to enable efficient dashboarding and analysis without scanning large
    amounts of raw data.
    """

    __tablename__ = "aggregated_metrics"

    metric_type = Column(String(50), nullable=False, index=True)
    period = Column(String(10), nullable=False, index=True)  # minute, hour, day, etc.
    period_start = Column(
        DateTime, nullable=False, index=True
    )  # Start of aggregation period
    feature_flag_id = Column(
        UUID(as_uuid=True),
        ForeignKey(f"{get_schema_name()}.feature_flags.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    targeting_rule_id = Column(String(255), nullable=True, index=True)
    segment_id = Column(
        UUID(as_uuid=True),
        ForeignKey(f"{get_schema_name()}.segments.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    count = Column(Integer, nullable=False, default=0)  # Number of occurrences
    sum_value = Column(Float, nullable=True)  # Sum of values (for avg, etc.)
    min_value = Column(Float, nullable=True)  # Minimum value
    max_value = Column(Float, nullable=True)  # Maximum value
    distinct_users = Column(Integer, nullable=True)  # Count of distinct users
    meta_data = Column(JSONB, nullable=True)  # Additional aggregated data

    # Relationships
    feature_flag = relationship("FeatureFlag", back_populates="aggregated_metrics")
    segment = relationship("Segment", back_populates="aggregated_metrics")

    @declared_attr
    def __table_args__(cls):
        schema_name = get_schema_name()
        return (
            # Unique constraint for no duplicate aggregation rows
            Index(
                f"{schema_name}_agg_metric_unique",
                "metric_type",
                "period",
                "period_start",
                "feature_flag_id",
                "targeting_rule_id",
                "segment_id",
                unique=True,
            ),
            # Composite index for time-based queries
            Index(f"{schema_name}_agg_metric_period_time", "period", "period_start"),
            # Composite index for flag-specific queries
            Index(
                f"{schema_name}_agg_metric_flag_period",
                "feature_flag_id",
                "period",
                "period_start",
            ),
            {"schema": schema_name},
        )

    def __repr__(self):
        return f"<AggregatedMetric {self.id}: {self.metric_type} for {self.period} starting {self.period_start}>"


#: ``request_data["source"]`` of an error report sent to
#: ``POST /api/v1/tracking/errors[/batch]`` with a server-side key: a key with
#: the ``sdk:ruleset`` scope whose owner could change feature flags when the
#: report arrived. These reports count toward the flag's error numbers.
REPORT_SOURCE_SERVER = "server"

#: ``request_data["source"]`` of an error report sent with any other key. The
#: row is stored like any other, but safety monitoring does not count it
#: (``SafetyService.get_error_metrics`` reports it as ``uncounted_error_count``).
REPORT_SOURCE_CLIENT = "client"

#: The key of ``request_data`` that names the flag environment of a row written
#: for a staging or development API key (#2011): an error report it sent, or a
#: flag evaluation of its own that failed. A production row has no such key.
REPORT_ENVIRONMENT = "environment"


def production_error_filter() -> ColumnElement[bool]:
    """The ``error_logs`` rows of production: those with no
    :data:`REPORT_ENVIRONMENT`.

    Safety monitoring and the metrics summary measure production only (#2011),
    so this is part of both filters below, and a row of another environment is
    in neither number. ``->>`` is NULL for a row with no such key, and for
    ``request_data`` that is SQL ``NULL``, JSON ``null`` or an array.
    """
    return ErrorLog.request_data[REPORT_ENVIRONMENT].astext.is_(None)


def counted_error_filter() -> ColumnElement[bool]:
    """The ``error_logs`` rows that count toward a flag's error numbers.

    The one rule, shared by the safety check (``SafetyService.get_error_metrics``)
    and the metrics summary (``MetricsService.get_metrics_summary``): every
    production row (:func:`production_error_filter`) except those whose
    ``request_data->>'source'`` is :data:`REPORT_SOURCE_CLIENT`.
    The test is ``IS DISTINCT FROM``, so rows with no ``source`` count: flag
    evaluations that failed on the server (``{"context": ...}``) and rows whose
    ``request_data`` is SQL ``NULL`` or JSON ``null``. A plain ``!=`` would drop
    those, because it is NULL, not true, for them.
    """
    return and_(
        ErrorLog.request_data["source"].astext.is_distinct_from(REPORT_SOURCE_CLIENT),
        production_error_filter(),
    )


def uncounted_error_filter() -> ColumnElement[bool]:
    """The production rows that are stored but do not count: with
    :func:`counted_error_filter`, every production row, reported as
    ``uncounted_error_count``."""
    return and_(
        ErrorLog.request_data["source"].astext == REPORT_SOURCE_CLIENT,
        production_error_filter(),
    )


class ErrorLog(Base, BaseModel):
    """
    Detailed log of errors that occur during flag evaluation.

    This table stores detailed information about errors to enable
    debugging and monitoring of the system.

    Rows come from flag evaluations that fail on the server
    (``request_data = {"context": ...}``) and from error reports
    (``request_data["source"]`` is :data:`REPORT_SOURCE_SERVER` or
    :data:`REPORT_SOURCE_CLIENT`). A row written for a staging or development
    key also names its environment (:data:`REPORT_ENVIRONMENT`). Safety
    monitoring and the metrics summary count every production row except those
    stamped :data:`REPORT_SOURCE_CLIENT` (:func:`counted_error_filter`).
    """

    __tablename__ = "error_logs"

    error_type = Column(String(100), nullable=False, index=True)
    timestamp = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)
    feature_flag_id = Column(
        UUID(as_uuid=True),
        ForeignKey(f"{get_schema_name()}.feature_flags.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    user_id = Column(String(255), nullable=True, index=True)
    message = Column(String(1000), nullable=False)
    stack_trace = Column(String, nullable=True)
    request_data = Column(JSONB, nullable=True)  # Context of the request
    meta_data = Column(JSONB, nullable=True)  # Additional debug data

    # Relationships
    feature_flag = relationship("FeatureFlag", back_populates="error_logs")

    @declared_attr
    def __table_args__(cls):
        schema_name = get_schema_name()
        return (
            # Composite index for querying errors by time and flag
            Index(f"{schema_name}_error_flag_time", "feature_flag_id", "timestamp"),
            {"schema": schema_name},
        )

    def __repr__(self):
        return f"<ErrorLog {self.id}: {self.error_type} at {self.timestamp}>"
