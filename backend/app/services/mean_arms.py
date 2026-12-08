"""
Each arm's per-user values for a mean metric, read in one place (#2214).

A revenue, count, duration or custom metric (``MEAN_METRIC_TYPES``) is
analysed as its mean per assigned user.  The statistic on its per-user
values, ``per_user_mean_metric_result``, takes only the ``PreparedMeanArms``
that ``prepare_mean_arms`` returns: anything else raises ``TypeError``.  So
every path that analyses a mean reads its values through the same readers,
and a rule about which values count (the conversion window today) applies to
all of them alike; a path that reads the values some other way and hands them
to the statistic fails when it runs.

``prepare_mean_arms`` reads through the service it is given, so a service
that overrides the readers is read through its overrides: a count metric's
value is ``event_counts`` (the user's number of the metric's events), every
other mean type's is ``value_totals`` (the total of their events' values).
``AnalysisService`` reads them from the database; the batched export's
service (``results_batch``) answers them from rows it has already read.  With
``members`` (an ID-list segment's members, per variant), each arm's values
are read with ``_member_values`` for those members only (``segment_results``).

Nothing here changes a value: each arm's values are exactly what the reader
returned, and an assigned user who has none is 0 in the statistic.

``prepared_for_tests`` wraps values already in hand, for the tests of the
statistic and the fixture generator in ``backend/scripts``.  It is not for a
results path, which reads its values with ``prepare_mean_arms``.

``mean_arm_sums`` and ``squared_deviations`` are the arm sums every mean
statistic built on them reads (the sequential analysis, the Bayesian analysis
and the sample-size plan's baseline, ``control_mean_and_std_dev``): one
definition, so one rule about rounding.

``prepare_daily_mean_arms`` reads the same values day by day, for the daily
series: each arm's users assigned on each day, and the total of the values of
the users assigned by each day from their events by that day.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from sqlalchemy import String, cast, func
from sqlalchemy.orm import Session

from backend.app.models.assignment import Assignment
from backend.app.models.event import Event
from backend.app.models.experiment import Metric
from backend.app.schemas.tracking import VALUE_BOUND
from backend.app.services.event_matching import (
    WINDOW_EVENT_BATCH,
    MetricEvents,
    _assignment_starts,
    _event_instant,
    metric_event_filter,
    metric_events,
    windowed,
    windowed_users,
)
from backend.app.services.sufficient_stats_analysis import (
    EVENT_COUNT_METRIC_TYPES,
    MEAN_METRIC_TYPES,
    BinomialVariant,
    PerUserTotals,
    metric_type_name,
)


@dataclass(frozen=True)
class PreparedMeanArms:
    """One mean metric's arms, as ``prepare_mean_arms`` read them.

    ``arms`` holds one ``(variant, n, n_converted, values)`` per variant, in
    the order of the counts it was given: the users assigned to the variant,
    how many of them converted, and the value of each assigned user who has
    one.  ``window_hours`` is the metric's conversion window (None for none),
    which the values were read within.
    """

    arms: Tuple[PerUserTotals, ...]
    window_hours: Optional[int] = None


#: One arm of a mean metric as the statistics read it: ``(n, sum of values,
#: sum of squared values)`` over its ``n`` assigned users, 0 for a user with
#: no value.
MeanArmSums = Tuple[int, float, float]


def mean_arm_sums(n: int, values: Sequence[float]) -> MeanArmSums:
    """An arm's ``(n, sum, sum of squares)``: ``n`` assigned users, and the
    value of each who has one (the others are 0 and add nothing)."""
    return (int(n), math.fsum(values), math.fsum(v * v for v in values))


#: An arm's sum of squared deviations, ``sum of squares - sum**2 / n``, at or
#: below this share of its sum of squares is rounding, and counts as 0.  When
#: every user has the same value the exact answer is 0, but a value with no
#: exact binary form (0.1, 9.99) leaves a residue of either sign: unchecked, 5
#: users at 0.1 against 5 at 0 measure a variance, the sequential analysis
#: stops at the largest float and the Bayesian one calls a winner.  Measured
#: with ``mean_arm_sums``'s fsum sums over 341,556 such arms (values 1e-6 to
#: 1e9, 2 to 100,000 users), the residue was at most 4.4e-16 of the sum of
#: squares (two machine epsilons); 1e-12 is over 2,000 times that.
#: For an arm whose values vary, the share is about the square of their
#: coefficient of variation, so only values within about one part in a
#: million of each other read as the same.  It is applied to each arm, so a
#: constant arm of large values cannot hide another arm's spread.
WITHIN_ROUNDING = 1e-12


def squared_deviations(n: int, total: float, squares: float) -> float:
    """An arm's sum of squared deviations from its mean, from its ``n``, sum
    and sum of squares; 0 when what is left is rounding
    (``WITHIN_ROUNDING``)."""
    deviations = squares - total * total / n
    if deviations <= WITHIN_ROUNDING * squares:
        return 0.0
    return deviations


def control_mean_and_std_dev(prepared: PreparedMeanArms) -> Tuple[int, float, float]:
    """The control's users, mean per assigned user and per-user standard
    deviation, from the arms ``prepare_mean_arms`` read: what the sample-size
    plan of a mean metric starts from.

    Every user assigned to the control is one unit and a user with no value
    is 0, as in ``/results``; the users are ``n``, or more if more users have
    a value (as ``per_user_mean_metric_result`` counts them).  The standard
    deviation is ddof 1, from ``mean_arm_sums`` and ``squared_deviations``, so
    it is 0 when the values are the same to within rounding and with fewer
    than 2 users.  With no user the mean is 0.0.

    Raises:
        TypeError: ``prepared`` is not a ``PreparedMeanArms``.
        ValueError: no arm is the control's.
    """
    if not isinstance(prepared, PreparedMeanArms):
        raise TypeError(
            "control_mean_and_std_dev takes the PreparedMeanArms that "
            f"prepare_mean_arms reads, not {type(prepared).__name__}"
        )
    control = next((arm for arm in prepared.arms if arm[0].is_control), None)
    if control is None:
        raise ValueError("No variant is the control")
    _, n, _, values = control
    n, total, squares = mean_arm_sums(max(n, len(values)), values)
    if n == 0:
        return 0, 0.0, 0.0
    deviations = squared_deviations(n, total, squares)
    std_dev = math.sqrt(deviations / (n - 1)) if n >= 2 else 0.0
    return n, total / n, std_dev


def prepare_mean_arms(
    reader: Any,
    experiment: Any,
    metric: Any,
    counts: Sequence[Mapping[str, Any]],
    *,
    members: Optional[Mapping[str, Set[str]]] = None,
) -> PreparedMeanArms:
    """Read each arm's per-user values of a mean metric.

    Args:
        reader: the service whose ``event_counts`` and ``value_totals`` read
            the values: an ``AnalysisService``, or a service that overrides
            them.
        experiment: the experiment; its ``id`` is what the readers are given.
        metric: the metric, of a type in ``MEAN_METRIC_TYPES``; its events and
            conversion window are ``metric_events(metric)``.
        counts: each variant's row of ``calculate_metric_results``'s
            ``variant_results`` (``variant_id``, ``variant_name``,
            ``is_control``, ``sample_size``, ``conversions``), one arm each.
        members: for an ID-list segment, each variant id's members (user ids
            as text): only their values are read, with ``_member_values``.

    Raises:
        TypeError: the metric is not a mean metric (a conversion metric is a
            proportion, ``binomial_metric_result``).
        ValueError: no row is the control's, or ``members`` is given to the
            batched export's service, whose rows carry no user ids.
    """
    if metric_type_name(metric) not in MEAN_METRIC_TYPES:
        raise TypeError(
            f"a {metric_type_name(metric)} metric is not analysed as a mean; "
            f"prepare_mean_arms reads {', '.join(MEAN_METRIC_TYPES)} metrics"
        )
    rows = list(counts)
    if not any(row["is_control"] for row in rows):
        raise ValueError("No variant is the control")
    if members is not None and _reads_batched_rows(reader):
        raise ValueError(
            "the batched export's rows carry no user ids, so they cannot be "
            "read for a segment's members"
        )
    events = metric_events(metric)
    arms: List[PerUserTotals] = []
    for row in rows:
        if members is None:
            values = _read(reader, experiment.id, row["variant_id"], metric, events)
        else:
            values = _member_values(
                reader.db,
                experiment.id,
                row["variant_id"],
                metric,
                members.get(str(row["variant_id"]), set()),
            )
        arms.append(
            (
                BinomialVariant(
                    row["variant_id"], row["variant_name"], row["is_control"]
                ),
                row["sample_size"],
                row["conversions"],
                values,
            )
        )
    return PreparedMeanArms(
        arms=tuple(arms), window_hours=events.window_hours if events else None
    )


def prepared_for_tests(
    variants: Sequence[PerUserTotals], *, window_hours: Optional[int] = None
) -> PreparedMeanArms:
    """``PreparedMeanArms`` around values already in hand, unchanged.

    For the tests of the statistic and ``generate_results_interval_fixtures``:
    each row is ``(variant, n, n_converted, values)`` as ``PreparedMeanArms``
    holds it, and is passed on as it is, so the statistic's own refusals (a
    count that is not a non-negative integer, a value that is not finite) are
    still the statistic's.  It is not for a results path, which reads its
    values with ``prepare_mean_arms``.
    """
    return PreparedMeanArms(arms=tuple(variants), window_hours=window_hours)


@dataclass(frozen=True)
class DailyMeanArm:
    """One arm of a mean metric day by day, as ``prepare_daily_mean_arms``
    read it: ``assigned[d]`` users were assigned to ``variant`` on day ``d``,
    and ``totals[d]`` is the total of the values of the users assigned by day
    ``d``, from their events by day ``d``."""

    variant: BinomialVariant
    assigned: Tuple[int, ...]
    totals: Tuple[float, ...]


def prepare_daily_mean_arms(
    reader: Any, experiment: Any, metric: Any, days: Sequence[str]
) -> Tuple[DailyMeanArm, ...]:
    """Each arm's values of a mean metric day by day, for the daily series.

    The values are those ``prepare_mean_arms`` reads, placed on days: a count
    metric's events count 1 each, any other mean type's add their value when
    ``abs(value) <= VALUE_BOUND``; an event counts only when it is tagged with
    the variant its sender is assigned to, and with a conversion window only
    inside it (the rule of ``windowed_users``).  An event is placed on the
    UTC day it happened, or on its sender's day of assignment if that is
    later, so a user's values count from the day they are assigned.  A day
    before ``days[0]`` counts as ``days[0]`` and one after the last as the
    last, and so does an assignment's, so the last day holds every assigned
    user and every value: the last total over the users assigned is the
    mean ``/results`` reports (to the last digits of a sum of inexact
    values).  Without a window, an event whose time cannot be read is placed
    on the last day; with one, it is not counted, as there.

    Args:
        reader: the service whose session (``reader.db``) is read.
        experiment: the experiment; its ``id`` and ``variants`` are read.
        metric: the metric, of a type in ``MEAN_METRIC_TYPES``.
        days: the series' days, ``YYYY-MM-DD``, consecutive and in order.

    Returns:
        One ``DailyMeanArm`` per variant, in the order of
        ``experiment.variants``.

    Raises:
        TypeError: the metric is not a mean metric.
        ValueError: no day is given.
    """
    if metric_type_name(metric) not in MEAN_METRIC_TYPES:
        raise TypeError(
            f"a {metric_type_name(metric)} metric is not analysed as a mean; "
            f"prepare_daily_mean_arms reads {', '.join(MEAN_METRIC_TYPES)} metrics"
        )
    if not days:
        raise ValueError("the daily series needs at least one day")
    first = date.fromisoformat(days[0])
    count = len(days)
    events = metric_events(metric)
    assigned = _daily_assignments(reader.db, experiment.id, first, count)
    arms: List[DailyMeanArm] = []
    for variant in experiment.variants:
        by_day = _daily_values(
            reader.db, experiment.id, variant.id, metric, events, first, count
        )
        day_totals = [mean_arm_sums(len(values), values)[1] for values in by_day]
        arms.append(
            DailyMeanArm(
                variant=BinomialVariant(variant.id, variant.name, variant.is_control),
                assigned=tuple(assigned.get(str(variant.id), [0] * count)),
                totals=tuple(math.fsum(day_totals[: day + 1]) for day in range(count)),
            )
        )
    return tuple(arms)


def _day_index(moment: Optional[Any], first: date, count: int) -> int:
    """The series' day of a date or naive UTC time, clamped into it; None is
    the first day."""
    if moment is None:
        return 0
    day = moment.date() if isinstance(moment, datetime) else moment
    return min(max((day - first).days, 0), count - 1)


def _daily_assignments(
    db: Session, experiment_id: Any, first: date, count: int
) -> Dict[str, List[int]]:
    """``variant_id -> users assigned on each of the series' days``, the days
    of ``assignments.created_at`` (naive UTC) clamped into the series. One
    aggregate statement."""
    day = func.date(Assignment.created_at)
    rows = (
        db.query(Assignment.variant_id, day, func.count(Assignment.id))
        .filter(Assignment.experiment_id == experiment_id)
        .group_by(Assignment.variant_id, day)
        .all()
    )
    out: Dict[str, List[int]] = {}
    for variant_id, assigned_on, users in rows:
        days = out.setdefault(str(variant_id), [0] * count)
        days[_day_index(assigned_on, first, count)] += int(users)
    return out


def _daily_values(
    db: Session,
    experiment_id: Any,
    variant_id: Any,
    metric: Any,
    events: Optional[MetricEvents],
    first: date,
    count: int,
) -> List[List[float]]:
    """The values of ``variant_id``'s assigned users placed on the series'
    days (``prepare_daily_mean_arms``): one list per day.

    The metric's events are read from ``events`` alone, as
    ``windowed_users`` reads them: the ids of their senders, then those
    senders' assignments by the unique index, then the events,
    ``WINDOW_EVENT_BATCH`` rows at a time."""
    criteria = [
        Event.experiment_id == experiment_id,
        Event.variant_id == variant_id,
        metric_event_filter(events),
    ]
    senders = [
        str(user_id)
        for (user_id,) in db.query(Event.user_id).filter(*criteria).distinct()
    ]
    starts = _assignment_starts(db, experiment_id, senders)
    del senders
    window = timedelta(hours=events.window_hours) if windowed(events) else None
    counts_events = metric_type_name(metric) in EVENT_COUNT_METRIC_TYPES
    by_day: List[List[float]] = [[] for _ in range(count)]
    rows = (
        db.query(
            Event.user_id, cast(Event.variant_id, String), Event.created_at, Event.value
        )
        .filter(*criteria)
        .execution_options(yield_per=WINDOW_EVENT_BATCH)
    )
    for user_id, tagged, created_at, value in rows:
        start = starts.get(str(user_id))
        if start is None:
            continue
        _, assigned_variant, assigned_at = start
        if tagged != assigned_variant:
            continue
        try:
            happened: Optional[datetime] = _event_instant(created_at)
        except (TypeError, ValueError):
            happened = None
        if window is not None and (
            happened is None
            or not assigned_at.replace(microsecond=0) <= happened < assigned_at + window
        ):
            continue
        if counts_events:
            amount = 1.0
        elif value is not None and abs(value) <= VALUE_BOUND:
            amount = float(value)
        else:
            continue
        day = count - 1 if happened is None else _day_index(happened, first, count)
        by_day[max(day, _day_index(assigned_at, first, count))].append(amount)
    return by_day


def _read(
    reader: Any,
    experiment_id: Any,
    variant_id: Any,
    metric: Any,
    events: Optional[MetricEvents],
) -> List[float]:
    """The variant's values through ``reader``: its event counts for a count
    metric, its value totals for any other mean type."""
    read = (
        reader.event_counts
        if metric_type_name(metric) in EVENT_COUNT_METRIC_TYPES
        else reader.value_totals
    )
    return read(experiment_id, variant_id, events)


def _reads_batched_rows(reader: Any) -> bool:
    """Whether ``reader`` is the batched export's service."""
    # Imported here: results_batch imports analysis_service, which imports
    # this module.
    from backend.app.services.results_batch import _BatchedAnalysisService

    return isinstance(reader, _BatchedAnalysisService)


def _member_values(
    db: Session,
    experiment_id: Any,
    variant_id: Any,
    metric: Metric,
    members: Set[str],
) -> List[float]:
    """Each member's value for a mean metric, for those who have one.

    Mirrors ``AnalysisService.event_counts`` (a count metric: the number of the
    metric's events, whatever their value) and ``AnalysisService.value_totals``
    (any other mean metric: the total of the values with ``abs(value) <=
    VALUE_BOUND``): the same events, tagged with the variant, kept for the
    variant's members. A member with no such event is not listed, so their
    value is 0. With a conversion window, only the events inside it count
    (``windowed_users``), as there.
    """
    events = metric_events(metric)
    if windowed(events):
        found = windowed_users(db, experiment_id, variant_id, events)
        if metric_type_name(metric) in EVENT_COUNT_METRIC_TYPES:
            return [float(r.events) for (_, u), r in found.items() if u in members]
        return [r.value for (_, u), r in found.items() if r.valued and u in members]
    if metric_type_name(metric) in EVENT_COUNT_METRIC_TYPES:
        rows = (
            db.query(Event.user_id, func.count(Event.id))
            .filter(
                Event.experiment_id == experiment_id,
                Event.variant_id == variant_id,
                metric_event_filter(metric_events(metric)),
            )
            .group_by(Event.user_id)
            .all()
        )
    else:
        rows = (
            db.query(Event.user_id, func.sum(Event.value))
            .filter(
                Event.experiment_id == experiment_id,
                Event.variant_id == variant_id,
                metric_event_filter(metric_events(metric)),
                func.abs(Event.value) <= VALUE_BOUND,
            )
            .group_by(Event.user_id)
            .all()
        )
    return [float(value) for user_id, value in rows if str(user_id) in members]
