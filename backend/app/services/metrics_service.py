"""
Service for collecting and querying metrics.

This module provides functionality for recording metrics during
feature flag evaluation and querying aggregated metrics for analysis.
"""

from datetime import datetime, timedelta, timezone
from typing import List, Optional
from uuid import UUID

from sqlalchemy import Text, and_, cast, desc, func, literal, or_, select, tuple_
from sqlalchemy.dialects.postgresql import array, insert
from sqlalchemy.orm import Query, Session

from backend.app.core.logging import get_logger
from backend.app.models.metrics.metric import (
    AggregatedMetric,
    AggregationPeriod,
    ErrorLog,
    MetricType,
    RawMetric,
    counted_error_filter,
    uncounted_error_filter,
)
from backend.app.schemas.metrics import (
    ErrorLogCreate,
    MetricsFilterParams,
    MetricsSummary,
    RawMetricCreate,
)

logger = get_logger(__name__)

#: The summary's period when no ``start_date`` is given: this long before
#: ``end_date``. ``GET /api/v1/metrics/summary`` computes the same default
#: itself, to refuse an ``end_date`` whose default start falls before year 1.
SUMMARY_DEFAULT_PERIOD = timedelta(days=30)

#: The ``period_start`` of every all-time (``TOTAL``) aggregate row, in every
#: database session time zone (#2533). Naive, like the column
#: (``timestamp without time zone``): psycopg2 sends a naive value as
#: ``timestamp``, which PostgreSQL compares with the column as it is. An aware
#: value is sent as ``timestamptz`` and compared after converting the column
#: through the session's zone, so under ``America/Los_Angeles`` it would match
#: the row keyed ``1969-12-31 16:00`` instead.
TOTAL_PERIOD_START = datetime(1970, 1, 1)


def _total_period_start():
    """``TOTAL_PERIOD_START`` written in SQL: the epoch as a UTC wall-clock
    time. ``to_timestamp(0)`` alone is a ``timestamptz``, and storing it in the
    naive column turned it into the session zone's wall-clock time: one key
    per zone (``1969-12-31 16:00`` under Los Angeles, ``1970-01-01 05:30``
    under Kolkata), so a database whose sessions changed zone held one
    ``TOTAL`` row per zone, each with the counts of its last run."""
    return func.timezone("UTC", func.to_timestamp(0))


def _delete_other_total_keys(
    db: Session,
    feature_flag_id: Optional[UUID],
    metric_type: Optional[MetricType],
) -> int:
    """Delete the ``TOTAL`` rows stored under any key but ``TOTAL_PERIOD_START``,
    in the scope of the run that called it (its ``feature_flag_id`` and
    ``metric_type``, when given), and return how many it deleted.

    Those rows were written under another session time zone's key, before
    #2533. They hold the counts of their last run, and ``GET
    /api/v1/metrics/aggregated`` returned them beside the current row. The
    caller has just rebuilt, in the same transaction and from every raw row,
    the current row of each group of the scope that has raw rows. A group with
    none left (its users' rows erased) loses its stale row with nothing in its
    place. The key is compared with the naive constant, never with
    ``to_timestamp(0)`` or an aware value: either of those is converted
    through the session's zone and would keep that zone's row and delete the
    current one."""
    query = db.query(AggregatedMetric).filter(
        AggregatedMetric.period == AggregationPeriod.TOTAL.value,
        AggregatedMetric.period_start != TOTAL_PERIOD_START,
    )
    if feature_flag_id:
        query = query.filter(AggregatedMetric.feature_flag_id == feature_flag_id)
    if metric_type:
        query = query.filter(AggregatedMetric.metric_type == metric_type)
    return query.delete(synchronize_session=False)


def _naive_utc(value: Optional[datetime]) -> Optional[datetime]:
    """A bound for a naive-UTC column: an aware datetime as naive UTC.

    ``raw_metrics.timestamp``, ``aggregated_metrics.period_start`` and
    ``error_logs.timestamp`` are ``timestamp without time zone`` columns that
    hold UTC. PostgreSQL compares an aware value with such a column after
    converting it to the session's time zone, so on a server whose ``TimeZone``
    is not UTC a window sent with ``Z`` or an offset moved by the server's
    offset (#1795). A naive value already means UTC and is returned as it is.
    """
    if value is not None and value.tzinfo is not None:
        try:
            return value.astimezone(timezone.utc).replace(tzinfo=None)
        except OverflowError:
            # The instant is outside datetime's range, which the database
            # compares without error. A positive offset can only have passed
            # year 1 (clamp to the earliest), a negative one year 9999 (the
            # latest): the bound then holds every row the true one would.
            if value.utcoffset() > timedelta(0):
                return datetime.min
            return datetime.max
    return value


#: The length of one bucket of each period whose buckets have a fixed length.
#: A month's is calendar arithmetic (``_next_bucket``); TOTAL has no buckets.
_FIXED_BUCKET_LENGTH = {
    AggregationPeriod.MINUTE: timedelta(minutes=1),
    AggregationPeriod.HOUR: timedelta(hours=1),
    AggregationPeriod.DAY: timedelta(days=1),
    AggregationPeriod.WEEK: timedelta(weeks=1),
}


def _bucket_start(period: AggregationPeriod, value: datetime) -> datetime:
    """The start of the ``period`` bucket that holds ``value``, a naive UTC time.

    The same value as PostgreSQL's ``date_trunc(period, value)`` on a
    ``timestamp without time zone``, which is how ``aggregate_metrics`` keys a
    bucket: a week starts on Monday, a month on day 1. 1 January of year 1 is
    a Monday, so no start falls before year 1.
    """
    if period == AggregationPeriod.MINUTE:
        return value.replace(second=0, microsecond=0)
    if period == AggregationPeriod.HOUR:
        return value.replace(minute=0, second=0, microsecond=0)
    day = value.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == AggregationPeriod.DAY:
        return day
    if period == AggregationPeriod.WEEK:
        return day - timedelta(days=day.weekday())
    if period == AggregationPeriod.MONTH:
        return day.replace(day=1)
    raise ValueError(f"{period} has no buckets")


def _next_bucket(period: AggregationPeriod, start: datetime) -> Optional[datetime]:
    """The start of the bucket after the one starting at ``start``, or None when
    it is past year 9999 (outside Python's dates)."""
    try:
        if period == AggregationPeriod.MONTH:
            if start.month == 12:
                return start.replace(year=start.year + 1, month=1)
            return start.replace(month=start.month + 1)
        return start + _FIXED_BUCKET_LENGTH[period]
    except (OverflowError, ValueError):
        return None


def _whole_buckets(
    period: AggregationPeriod,
    start: Optional[datetime],
    end: Optional[datetime],
) -> tuple[Optional[datetime], Optional[datetime]]:
    """``[start, end)`` widened to whole ``period`` buckets: naive UTC in and out.

    The start moves back to the start of its bucket and the end forward to the
    end of its bucket (an end already on a bucket's start stays), so a bucket
    the bounds cut is counted from all of its rows. None is no bound, and an
    end whose bucket ends after year 9999 becomes None. TOTAL is one bucket
    over every row, so it takes no bounds: ``(None, None)``.
    """
    if period == AggregationPeriod.TOTAL:
        return None, None
    if start is not None:
        start = _bucket_start(period, start)
    if end is not None:
        end_bucket = _bucket_start(period, end)
        end = end if end_bucket == end else _next_bucket(period, end_bucket)
    return start, end


#: How far before its ``now`` a catching-up aggregation reaches at most
#: (``aggregate_metrics(..., catch_up=True)``, #2294). Stored aggregates older
#: than a longer gap are the repair's job: ``POST /api/v1/metrics/aggregate``
#: with no ``start_time``.
CATCH_UP_LIMIT = timedelta(days=7)


def _catch_up_start(
    db: Session, period: AggregationPeriod, window_start: datetime, now: datetime
) -> tuple[datetime, Optional[datetime]]:
    """Where a catching-up aggregation of ``period`` starts, before rounding.

    ``min(window_start, max(newest, now - CATCH_UP_LIMIT))``, where ``newest``
    is the newest stored ``period`` bucket at or before ``now``, of any flag,
    metric or rule. The scheduler's tick then covers again every bucket since
    the newest one stored, so a bucket stored while it was still filling is
    rebuilt even when the scheduler was stopped until it had left the window.
    A bucket stored after ``now`` (a clock that ran ahead) is not read, or it
    would hide the gap. With nothing stored, the start is ``window_start``; it
    is never later than ``window_start``.

    Returns the start and ``newest`` (None when nothing is stored), naive UTC.
    """
    newest = (
        db.query(func.max(AggregatedMetric.period_start))
        .filter(
            AggregatedMetric.period == period,
            AggregatedMetric.period_start <= now,
        )
        .scalar()
    )
    if newest is None:
        return window_start, None
    return min(window_start, max(newest, now - CATCH_UP_LIMIT)), newest


def _log_rows_left_behind(
    db: Session, period: AggregationPeriod, newest: datetime, start: datetime
) -> None:
    """One warning when raw rows lie between the end of the newest stored
    ``period`` bucket and ``start``, where a catching-up aggregation started
    after rounding: rows in no stored ``period`` aggregate that it did not
    reach, because the gap was longer than ``CATCH_UP_LIMIT`` (or, for a day or
    a week, than the window). A gap with no rows in it logs nothing.

    The warning names the repair for all four windowed periods, not only this
    one: after such a stop, the newest stored bucket of any of them can be
    partial with no rows after it, which this check does not see."""
    newest_end = _next_bucket(period, newest)
    if newest_end is None or newest_end >= start:
        return
    left_behind = (
        db.query(RawMetric.id)
        .filter(RawMetric.timestamp >= newest_end, RawMetric.timestamp < start)
        .first()
    )
    if left_behind is None:
        return
    logger.warning(
        "metrics aggregation: raw rows from %s to %s are in no stored %s "
        "aggregate, and the catch-up reaches back at most %d days; to repair "
        "the stored aggregates, a superuser calls POST /api/v1/metrics/aggregate"
        "?period=<period> with no start_time, once each for minute, hour, day "
        "and week (the #2294 row of docs/api/stability.md)",
        newest_end.isoformat(),
        start.isoformat(),
        period.value,
        CATCH_UP_LIMIT.days,
    )


#: What one stored aggregate of a period stands for, and what it holds.
_GROUP_COLUMNS = (
    "metric_type",
    "period_start",
    "feature_flag_id",
    "targeting_rule_id",
    "segment_id",
)
_VALUE_COLUMNS = ("count", "sum_value", "min_value", "max_value", "distinct_users")


def _store_aggregates(
    db: Session, period: AggregationPeriod, aggregates: Query, stored: Query
) -> int:
    """Write ``aggregates`` (the group and value columns) over the ``stored``
    rows (the same columns and their id), in one statement: PostgreSQL
    overwrites the stored rows whose values changed and inserts the groups that
    have none. Returns how many it inserted.

    The unique index lets a group with a NULL key be stored more than once;
    every such row is overwritten and none is added."""
    fresh, old = aggregates.cte("fresh"), stored.subquery("stored")

    def nullable_keys(row):
        # Two arrays are equal when they hold NULL in the same places, and
        # NULL is not ''. Unlike IS NOT DISTINCT FROM, a join can hash this.
        flag, segment = cast(row.feature_flag_id, Text), cast(row.segment_id, Text)
        return array([flag, row.targeting_rule_id, segment])

    # The statement's only join, and a FULL one, though the stored rows it adds
    # are not used: PostgreSQL has to match it on every key at once. With no or
    # old statistics, other joins read the stored rows again for each group.
    same_group = and_(
        fresh.c.metric_type == old.c.metric_type,
        fresh.c.period_start == old.c.period_start,
        nullable_keys(fresh.c) == nullable_keys(old.c),
    )
    new_values = tuple_(*(fresh.c[name] for name in _VALUE_COLUMNS))
    old_values = tuple_(*(old.c[name] for name in _VALUE_COLUMNS))
    matched = (
        select(
            fresh,
            old.c.id.label("stored_id"),
            new_values.is_distinct_from(old_values).label("changed"),
        )
        .join_from(fresh, old, same_group, full=True)
        .cte("matched")
    )
    is_missing = matched.c.stored_id.is_(None)

    columns, written_at = (*_GROUP_COLUMNS, *_VALUE_COLUMNS), datetime.utcnow()
    rows = (
        select(
            func.coalesce(matched.c.stored_id, func.gen_random_uuid()),
            literal(period.value),
            literal(written_at),
            literal(written_at),
            *(matched.c[name] for name in columns),
        )
        .where(matched.c.metric_type.is_not(None), or_(is_missing, matched.c.changed))
        # One order for every run: two at once that overwrite the same rows in
        # different orders would deadlock.
        .order_by(matched.c.stored_id)
    )
    write = insert(AggregatedMetric.__table__).from_select(
        ["id", "period", "created_at", "updated_at", *columns], rows
    )
    # A changed row carries its stored id, so it overwrites that row
    overwritten = {n: write.excluded[n] for n in ("updated_at", *_VALUE_COLUMNS)}
    write = write.on_conflict_do_update(index_elements=["id"], set_=overwritten)
    inserted = select(func.count()).select_from(matched).where(is_missing)
    return db.execute(inserted.add_cte(write.cte("written"))).scalar_one()


class MetricsService:
    """
    Service for managing metrics collection and querying.

    This service provides methods for:
    - Recording raw metrics during flag evaluation
    - Logging errors during evaluation
    - Aggregating raw metrics into summary data
    - Querying metrics for dashboards and analysis
    """

    @staticmethod
    def _raw_metric(data: RawMetricCreate) -> RawMetric:
        """The ``raw_metrics`` row of *data*, stamped now when it has no time;
        not added to any session."""
        return RawMetric(
            metric_type=data.metric_type,
            timestamp=data.timestamp or datetime.utcnow(),
            feature_flag_id=data.feature_flag_id,
            targeting_rule_id=data.targeting_rule_id,
            user_id=data.user_id,
            segment_id=data.segment_id,
            value=data.value,
            count=data.count,
            meta_data=data.metadata,
        )

    @staticmethod
    def record_flag_evaluation(
        db: Session,
        feature_flag_id: UUID,
        user_id: str,
        targeting_rule_id: Optional[str] = None,
        segment_id: Optional[UUID] = None,
        latency_ms: Optional[float] = None,
        value: Optional[float] = None,
    ) -> None:
        """
        Record a feature flag evaluation: one ``flag_evaluation`` row, plus a
        ``latency``, a ``rule_match`` and a ``segment_match`` row for what was
        given.

        The rows are written in one commit and not read back (#2755), so they
        are stored together or not at all. When the write fails this raises
        and leaves the rollback to the caller, which owns the session.

        The ``flag_evaluation`` row carries no metadata: the targeting
        context the client sent (the user's attributes) is not stored. Its
        ``value`` is the evaluation's result when the percentage rollout
        decided it (1.0 on, 0.0 off), and NULL when anything else did (a
        targeting rule, an inactive flag, an error): a rollout schedule's
        guardrails compare the users the rollout served the flag to with
        those it did not (#2218).

        Args:
            db: Database session
            feature_flag_id: ID of the evaluated feature flag
            user_id: ID of the user
            targeting_rule_id: ID of the matched targeting rule if any
            segment_id: ID of the matched segment if any
            latency_ms: Time taken to evaluate the flag in milliseconds
            value: 1.0 or 0.0 for an answer the percentage rollout decided,
                else None
        """
        records = [
            RawMetricCreate(
                metric_type=MetricType.FLAG_EVALUATION,
                feature_flag_id=feature_flag_id,
                user_id=user_id,
                targeting_rule_id=targeting_rule_id,
                segment_id=segment_id,
                value=value,
            )
        ]

        # If latency was provided, record it as a separate metric
        if latency_ms is not None:
            records.append(
                RawMetricCreate(
                    metric_type=MetricType.LATENCY,
                    feature_flag_id=feature_flag_id,
                    user_id=user_id,
                    value=latency_ms,
                )
            )

        # If a targeting rule was matched, record it
        if targeting_rule_id:
            records.append(
                RawMetricCreate(
                    metric_type=MetricType.RULE_MATCH,
                    feature_flag_id=feature_flag_id,
                    user_id=user_id,
                    targeting_rule_id=targeting_rule_id,
                )
            )

        # If a segment was matched, record it
        if segment_id:
            records.append(
                RawMetricCreate(
                    metric_type=MetricType.SEGMENT_MATCH,
                    feature_flag_id=feature_flag_id,
                    user_id=user_id,
                    segment_id=segment_id,
                )
            )

        db.add_all([MetricsService._raw_metric(record) for record in records])
        db.commit()

    @staticmethod
    def log_error(db: Session, data: ErrorLogCreate) -> ErrorLog:
        """
        Log an error that occurred during flag evaluation.

        Args:
            db: Database session
            data: Error data to log

        Returns:
            The created error log
        """
        # Set timestamp if not provided
        timestamp = data.timestamp or datetime.utcnow()

        # Create the error log
        error_log = ErrorLog(
            error_type=data.error_type,
            timestamp=timestamp,
            feature_flag_id=data.feature_flag_id,
            user_id=data.user_id,
            message=data.message,
            stack_trace=data.stack_trace,
            request_data=data.request_data,
            meta_data=data.metadata,
        )

        db.add(error_log)
        db.commit()
        db.refresh(error_log)

        return error_log

    @staticmethod
    def aggregate_metrics(
        db: Session,
        period: AggregationPeriod,
        start_time: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
        feature_flag_id: Optional[UUID] = None,
        metric_type: Optional[MetricType] = None,
        *,
        catch_up: bool = False,
    ) -> int:
        """
        Aggregate raw metrics into summary data.

        Every ``period`` bucket that overlaps ``[start_time, end_time)`` is
        rebuilt from all of its raw rows, and its stored row is created or
        overwritten with the result: the bounds are taken as naive UTC
        (``_naive_utc``, so the session's time zone does not move them) and
        widened to whole buckets (``_whole_buckets``). A bound that fell inside
        a bucket used to overwrite that bucket with only the rows on its side
        of the bound (#2294). TOTAL takes no bounds.

        TOTAL's one bucket is keyed ``TOTAL_PERIOD_START`` in every session
        time zone. In the same transaction, a TOTAL run deletes the TOTAL rows
        of its scope (``feature_flag_id`` and ``metric_type``, when given)
        stored under any other key, as runs in other zones wrote them before
        #2533, and logs one INFO line with the count when it deletes any.

        With ``catch_up`` (the metrics scheduler's windowed periods), a
        ``start_time`` later than the newest ``period`` bucket stored at or
        before ``end_time`` moves back to that bucket, though to no more than
        ``CATCH_UP_LIMIT`` before ``end_time`` (``_catch_up_start``). So after
        the scheduler was stopped for longer than the window, a bucket it had
        stored while that bucket was still filling is rebuilt. A window longer
        than the limit (a day's, a week's) does not move. Raw rows the limit
        leaves in no stored bucket are logged (``_log_rows_left_behind``).

        Args:
            db: Database session
            period: Aggregation period (minute, hour, day, etc.)
            start_time: Start of time range to aggregate; None is no start
            end_time: End of time range to aggregate; None is now
            feature_flag_id: Optional filter by feature flag ID
            metric_type: Optional filter by metric type
            catch_up: Reach back to the newest stored bucket, as above

        Returns:
            Number of aggregation records created (an existing record that is
            overwritten is not counted)
        """
        now = _naive_utc(end_time) if end_time is not None else datetime.utcnow()
        start = _naive_utc(start_time)
        newest = None
        if catch_up and start is not None and period != AggregationPeriod.TOTAL:
            start, newest = _catch_up_start(db, period, start, now)
        start_time, end_time = _whole_buckets(period, start, now)
        if newest is not None and start_time is not None:
            _log_rows_left_behind(db, period, newest, start_time)

        # Define the SQL truncation function based on the period
        trunc_func = None
        if period == AggregationPeriod.MINUTE:
            trunc_func = func.date_trunc("minute", RawMetric.timestamp)
        elif period == AggregationPeriod.HOUR:
            trunc_func = func.date_trunc("hour", RawMetric.timestamp)
        elif period == AggregationPeriod.DAY:
            trunc_func = func.date_trunc("day", RawMetric.timestamp)
        elif period == AggregationPeriod.WEEK:
            trunc_func = func.date_trunc("week", RawMetric.timestamp)
        elif period == AggregationPeriod.MONTH:
            trunc_func = func.date_trunc("month", RawMetric.timestamp)
        elif period == AggregationPeriod.TOTAL:
            # One key in every session time zone: TOTAL_PERIOD_START (#2533)
            trunc_func = _total_period_start()

        # Build the base query
        query = db.query(
            RawMetric.metric_type,
            trunc_func.label("period_start"),
            RawMetric.feature_flag_id,
            RawMetric.targeting_rule_id,
            RawMetric.segment_id,
            func.sum(RawMetric.count).label("count"),
            func.sum(RawMetric.value * RawMetric.count).label("sum_value"),
            func.min(RawMetric.value).label("min_value"),
            func.max(RawMetric.value).label("max_value"),
            func.count(func.distinct(RawMetric.user_id)).label("distinct_users"),
        ).group_by(
            RawMetric.metric_type,
            "period_start",
            RawMetric.feature_flag_id,
            RawMetric.targeting_rule_id,
            RawMetric.segment_id,
        )

        # Apply filters
        if start_time is not None:
            query = query.filter(RawMetric.timestamp >= start_time)

        if end_time is not None:
            query = query.filter(RawMetric.timestamp < end_time)

        if feature_flag_id:
            query = query.filter(RawMetric.feature_flag_id == feature_flag_id)

        if metric_type:
            query = query.filter(RawMetric.metric_type == metric_type)

        # The rows stored for the same period, window and scope
        stored = db.query(
            AggregatedMetric.id,
            *(getattr(AggregatedMetric, n) for n in (*_GROUP_COLUMNS, *_VALUE_COLUMNS)),
        ).filter(AggregatedMetric.period == period)
        if period == AggregationPeriod.TOTAL:
            stored = stored.filter(AggregatedMetric.period_start == TOTAL_PERIOD_START)
        if start_time is not None:
            stored = stored.filter(AggregatedMetric.period_start >= start_time)
        if end_time is not None:
            stored = stored.filter(AggregatedMetric.period_start < end_time)
        if feature_flag_id:
            stored = stored.filter(AggregatedMetric.feature_flag_id == feature_flag_id)
        if metric_type:
            stored = stored.filter(AggregatedMetric.metric_type == metric_type)

        metrics_created = _store_aggregates(db, period, query, stored)

        if period == AggregationPeriod.TOTAL:
            # In the same transaction as the rows just rebuilt (#2533)
            deleted = _delete_other_total_keys(db, feature_flag_id, metric_type)
            if deleted:
                logger.info(
                    "metrics aggregation: deleted %d total aggregate row(s) "
                    "stored under another time zone's key; the total row is "
                    "now keyed %s in every time zone",
                    deleted,
                    TOTAL_PERIOD_START.isoformat(sep=" "),
                )

        db.commit()

        return metrics_created

    @staticmethod
    def get_metrics_summary(
        db: Session,
        feature_flag_id: Optional[UUID] = None,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        period: AggregationPeriod = AggregationPeriod.DAY,
    ) -> MetricsSummary:
        """
        Get summary statistics for metrics.

        Errors are counted by the safety check's rule
        (``counted_error_filter()``): an error report the check does not count
        is left out of ``error_rate`` and counted in ``uncounted_error_count``
        instead; one sent with a staging or development key (#2011) is in
        neither. ``error_rate`` still differs from the check's in its period
        (``start_date`` to ``end_date`` here, the last 15 minutes there), its
        denominator (the aggregated flag evaluations of ``period`` here, the
        raw evaluations there) and its unit (a percentage here, a fraction
        there).

        Args:
            db: Database session
            feature_flag_id: Optional filter by feature flag ID
            start_date: Optional filter from this date
            end_date: Optional filter until this date
            period: Aggregation period to use

        Returns:
            Summary statistics
        """
        # Set default dates if not provided
        end_date = _naive_utc(end_date) or datetime.utcnow()
        start_date = _naive_utc(start_date) or (end_date - SUMMARY_DEFAULT_PERIOD)

        # Base query for aggregated metrics
        query = db.query(AggregatedMetric).filter(
            AggregatedMetric.period == period,
            AggregatedMetric.period_start >= start_date,
            AggregatedMetric.period_start <= end_date,
        )

        if feature_flag_id:
            query = query.filter(AggregatedMetric.feature_flag_id == feature_flag_id)

        # Get total evaluations
        evaluations_query = query.filter(
            AggregatedMetric.metric_type == MetricType.FLAG_EVALUATION
        )
        total_evaluations = sum(m.count for m in evaluations_query.all())

        # Get unique users
        unique_users = db.query(func.count(func.distinct(RawMetric.user_id))).filter(
            RawMetric.timestamp >= start_date,
            RawMetric.timestamp <= end_date,
            RawMetric.metric_type == MetricType.FLAG_EVALUATION,
        )

        if feature_flag_id:
            unique_users = unique_users.filter(
                RawMetric.feature_flag_id == feature_flag_id
            )

        unique_users = unique_users.scalar() or 0

        # Get average latency
        latency_query = query.filter(AggregatedMetric.metric_type == MetricType.LATENCY)
        latency_metrics = latency_query.all()

        total_latency_count = sum(m.count for m in latency_metrics)
        total_latency_sum = sum(m.sum_value or 0 for m in latency_metrics)

        avg_latency = None
        if total_latency_count > 0:
            avg_latency = total_latency_sum / total_latency_count

        # Get rule match rate
        rule_match_query = query.filter(
            AggregatedMetric.metric_type == MetricType.RULE_MATCH
        )
        rule_match_count = sum(m.count for m in rule_match_query.all())

        rule_match_rate = None
        if total_evaluations > 0:
            rule_match_rate = (rule_match_count / total_evaluations) * 100

        # Get error rate: the errors the safety check counts, by its rule
        error_counts = db.query(
            func.count(ErrorLog.id).filter(counted_error_filter()),
            func.count(ErrorLog.id).filter(uncounted_error_filter()),
        ).filter(ErrorLog.timestamp >= start_date, ErrorLog.timestamp <= end_date)

        if feature_flag_id:
            error_counts = error_counts.filter(
                ErrorLog.feature_flag_id == feature_flag_id
            )

        error_count, uncounted_error_count = (int(n or 0) for n in error_counts.one())

        error_rate = None
        if total_evaluations > 0:
            error_rate = (error_count / total_evaluations) * 100

        # Create and return the summary
        return MetricsSummary(
            total_evaluations=total_evaluations,
            unique_users=unique_users,
            avg_latency=avg_latency,
            rule_match_rate=rule_match_rate,
            error_rate=error_rate,
            uncounted_error_count=uncounted_error_count,
        )

    @staticmethod
    def get_aggregated_metrics(
        db: Session, params: MetricsFilterParams, skip: int = 0, limit: int = 100
    ) -> List[AggregatedMetric]:
        """
        Get aggregated metrics based on filter criteria.

        Args:
            db: Database session
            params: Filter parameters
            skip: Number of records to skip (pagination)
            limit: Maximum number of records to return

        Returns:
            List of aggregated metrics matching the criteria
        """
        query = db.query(AggregatedMetric)

        # Apply filters
        if params.metric_type:
            query = query.filter(AggregatedMetric.metric_type == params.metric_type)

        if params.feature_flag_id:
            query = query.filter(
                AggregatedMetric.feature_flag_id == params.feature_flag_id
            )

        if params.segment_id:
            query = query.filter(AggregatedMetric.segment_id == params.segment_id)

        if params.targeting_rule_id:
            query = query.filter(
                AggregatedMetric.targeting_rule_id == params.targeting_rule_id
            )

        if params.period:
            query = query.filter(AggregatedMetric.period == params.period)

        if params.start_date:
            query = query.filter(
                AggregatedMetric.period_start >= _naive_utc(params.start_date)
            )

        if params.end_date:
            query = query.filter(
                AggregatedMetric.period_start <= _naive_utc(params.end_date)
            )

        # Order by period start (descending) and metric type
        query = query.order_by(
            desc(AggregatedMetric.period_start), AggregatedMetric.metric_type
        )

        # Apply pagination
        return query.offset(skip).limit(limit).all()

    @staticmethod
    def get_error_logs(
        db: Session,
        feature_flag_id: Optional[UUID] = None,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        error_type: Optional[str] = None,
        skip: int = 0,
        limit: int = 100,
    ) -> List[ErrorLog]:
        """
        Get error logs based on filter criteria.

        Args:
            db: Database session
            feature_flag_id: Optional filter by feature flag ID
            start_date: Optional filter from this date
            end_date: Optional filter until this date
            error_type: Optional filter by error type
            skip: Number of records to skip (pagination)
            limit: Maximum number of records to return

        Returns:
            List of error logs matching the criteria
        """
        query = db.query(ErrorLog)

        # Apply filters
        if feature_flag_id:
            query = query.filter(ErrorLog.feature_flag_id == feature_flag_id)

        if start_date:
            query = query.filter(ErrorLog.timestamp >= _naive_utc(start_date))

        if end_date:
            query = query.filter(ErrorLog.timestamp <= _naive_utc(end_date))

        if error_type:
            query = query.filter(ErrorLog.error_type == error_type)

        # Order by timestamp (descending)
        query = query.order_by(desc(ErrorLog.timestamp))

        # Apply pagination
        return query.offset(skip).limit(limit).all()
