"""The metric library (#2213): a metric defined once, to be copied into experiments.

``library_metrics`` holds one row per library metric. Its definition columns
are the ones an experiment's metric (``metrics``) has for the same things:

* ``name`` and ``event_name`` (``varchar(100)``, NOT NULL) and ``description``
  (``text``);
* ``metric_type`` (``varchar(20)``, NOT NULL), with
  ``check_library_metric_type``: one of ``MetricType``'s values, as the API
  spells them (``conversion``, ``revenue``, ``count``, ``duration``,
  ``custom``);
* ``lower_is_better`` (``boolean``, NOT NULL);
* ``conversion_window_hours`` (``integer``), with
  ``check_library_metric_conversion_window``: NULL, or a whole number of hours
  from 1 to ``MAX_CONVERSION_WINDOW_HOURS``, as a metric's own check;
* ``archived_at`` (``timestamptz``): when it was archived, or NULL. A library
  metric is archived, never deleted;
* #2599's ``kind`` (``varchar(20)``), ``definition`` (``jsonb``),
  ``delay_hours`` and ``lookback_hours`` (``integer``), all nullable, with
  ``check_library_metric_delay``, ``check_library_metric_lookback`` and
  ``check_library_metric_lookback_without_conversion_window``: a metric's own
  three checks. Nothing reads or writes them yet.

``uq_library_metrics_active_name`` is a unique index on ``lower(btrim(name))``
over the rows whose ``archived_at`` is NULL: no two library metrics that are not
archived have the same name, ignoring case and the spaces around it.

``metrics.library_metric_id`` (``Metric.library_metric_id``) records which
library metric an experiment's metric was copied from. It has no foreign key,
so nothing done to this table reaches a metric. The table references nothing.

The metric library's routes (``/api/v1/metric-library``, beta) write the
table; an experiment's create, its draft's PUT and its clone write the column,
as sent. No result or analysis reads either: the routes read the column only
to say which metrics name a library metric.

Revision ``t2213_metric_library`` creates the table and adds the column with
these names, and ``t2599_metric_kinds`` adds #2599's four columns and three
checks; each revision spells the same names and conditions as its own
literals, because a migration imports nothing from the application.
"""

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.declarative import declared_attr

from backend.app.core.database_config import get_schema_name
from backend.app.models.experiment import (
    DELAY_CHECK_SQL,
    LOOKBACK_CHECK_SQL,
    LOOKBACK_WITHOUT_WINDOW_CHECK_SQL,
    MAX_CONVERSION_WINDOW_HOURS,
    METRIC_KIND_LENGTH,
    MetricType,
)

from .base import Base, BaseModel

TYPE_CHECK = "check_library_metric_type"
#: ``MetricType``'s values, lowercase, as the API takes them.
TYPE_CHECK_SQL = "metric_type IN ({})".format(
    ", ".join(f"'{metric_type.value}'" for metric_type in MetricType)
)
WINDOW_CHECK = "check_library_metric_conversion_window"
WINDOW_CHECK_SQL = (
    "conversion_window_hours IS NULL OR conversion_window_hours "
    f"BETWEEN 1 AND {MAX_CONVERSION_WINDOW_HOURS}"
)
#: #2599's three checks, a metric's own conditions under this table's names.
DELAY_CHECK = "check_library_metric_delay"
LOOKBACK_CHECK = "check_library_metric_lookback"
LOOKBACK_WITHOUT_WINDOW_CHECK = (
    "check_library_metric_lookback_without_conversion_window"
)
ACTIVE_NAME_INDEX = "uq_library_metrics_active_name"
ACTIVE_NAME_WHERE = "archived_at IS NULL"


class LibraryMetric(Base, BaseModel):
    """A metric defined once, which an experiment's metric can be copied from."""

    __tablename__ = "library_metrics"

    name = Column(String(100), nullable=False)
    description = Column(Text)
    event_name = Column(String(100), nullable=False)
    metric_type = Column(String(20), nullable=False)
    lower_is_better = Column(Boolean, nullable=False)
    conversion_window_hours = Column(Integer, nullable=True)
    archived_at = Column(DateTime(timezone=True), nullable=True)
    # #2599, storage only: the same four columns as an experiment's metric
    # (``Metric.kind``, ``definition``, ``delay_hours`` and
    # ``lookback_hours``), with the same three checks. NULL on every row, with
    # no default: nothing reads or writes any of them yet.
    # ``t2599_metric_kinds`` adds them.
    kind = Column(String(METRIC_KIND_LENGTH), nullable=True)
    definition = Column(JSONB, nullable=True)
    delay_hours = Column(Integer, nullable=True)
    lookback_hours = Column(Integer, nullable=True)

    @declared_attr
    def __table_args__(cls):
        return (
            CheckConstraint(TYPE_CHECK_SQL, name=TYPE_CHECK),
            CheckConstraint(WINDOW_CHECK_SQL, name=WINDOW_CHECK),
            CheckConstraint(DELAY_CHECK_SQL, name=DELAY_CHECK),
            CheckConstraint(LOOKBACK_CHECK_SQL, name=LOOKBACK_CHECK),
            CheckConstraint(
                LOOKBACK_WITHOUT_WINDOW_CHECK_SQL, name=LOOKBACK_WITHOUT_WINDOW_CHECK
            ),
            Index(
                ACTIVE_NAME_INDEX,
                func.lower(func.btrim(cls.name)),
                unique=True,
                postgresql_where=text(ACTIVE_NAME_WHERE),
            ),
            {"schema": get_schema_name()},
        )

    def __repr__(self):
        return f"<LibraryMetric {self.name}>"
