"""
Each arm's per-user totals of a ratio metric, read in one place (#2599).

A ratio metric's statistics (``ratio_analysis``) take only the
``PreparedRatioArms`` that ``prepare_ratio_arms`` returns, as a mean's take
the ``PreparedMeanArms`` of ``mean_arms.prepare_mean_arms``. Its events are
``event_matching.ratio_events``: the numerator's and the denominator's, each
with the metric's windows. For each variant, each side's total per user is
read keyed by user (``user_totals``), by the rules a mean's readers apply to
one event: a ``count`` side counts the user's events tagged with the variant
they are assigned to, whatever their value; a ``sum`` side adds their values
with ``abs(value) <= VALUE_BOUND``; with a window, only the events inside it
count (``event_matching.windowed_users``). A user is listed when either side
has a total for them; every other assigned user is ``(0, 0)``, and a user
with no denominator event stays one of the arm's users.

A ratio experiment is computed with its own reads in the export too
(``results_batch``: an experiment with a metric that is not a mean or a
proportion is never batched), so nothing here has a batched form.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, Mapping, Optional, Sequence

from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.app.models.event import Event
from backend.app.schemas.tracking import VALUE_BOUND
from backend.app.services.event_matching import (
    MetricEvents,
    RatioEvents,
    _assigned_pairs,
    count_converting_users,
    metric_event_filter,
    ratio_events,
    windowed,
    windowed_users,
)
from backend.app.services.ratio_analysis import PreparedRatioArms, RatioArm
from backend.app.services.sufficient_stats_analysis import BinomialVariant


def user_totals(
    db: Session,
    experiment_id: Any,
    variant_id: Any,
    events: MetricEvents,
    value: str,
) -> Dict[str, float]:
    """``user_id -> total`` of one side of a ratio for the users of
    ``variant_id`` who sent one of its events, tagged with that variant, and
    are assigned to it: their number of events (``value`` ``count``) or the
    total of their values with ``abs(value) <= VALUE_BOUND`` (``sum``; a
    user whose every value is outside it has no total). With a window, only
    the events inside it (``windowed_users``)."""
    if windowed(events):
        rows = windowed_users(db, experiment_id, variant_id, events)
        if value == "count":
            return {user: float(row.events) for (_, user), row in rows.items()}
        return {user: float(row.value) for (_, user), row in rows.items() if row.valued}
    if value == "count":
        query = db.query(Event.user_id, func.count(Event.id)).filter(
            Event.experiment_id == experiment_id,
            Event.variant_id == variant_id,
            metric_event_filter(events),
        )
    else:
        query = db.query(Event.user_id, func.sum(Event.value)).filter(
            Event.experiment_id == experiment_id,
            Event.variant_id == variant_id,
            metric_event_filter(events),
            func.abs(Event.value) <= VALUE_BOUND,
        )
    rows = query.group_by(Event.user_id).all()
    pairs = _assigned_pairs(db, experiment_id, (str(user_id) for user_id, _ in rows))
    variant = str(variant_id)
    return {
        str(user_id): float(total)
        for user_id, total in rows
        if (variant, str(user_id)) in pairs
    }


def _arm(
    db: Session,
    experiment_id: Any,
    row: Mapping[str, Any],
    events: RatioEvents,
) -> RatioArm:
    variant_id = row["variant_id"]
    numerator = user_totals(
        db, experiment_id, variant_id, events.numerator, events.numerator_value
    )
    denominator = user_totals(
        db, experiment_id, variant_id, events.denominator, events.denominator_value
    )
    users = sorted(set(numerator) | set(denominator))
    return RatioArm(
        BinomialVariant(variant_id, row["variant_name"], row["is_control"]),
        int(row["sample_size"]),
        count_converting_users(db, experiment_id, variant_id, events.numerator),
        tuple(numerator.get(user, 0.0) for user in users),
        tuple(denominator.get(user, 0.0) for user in users),
    )


def prepare_ratio_arms(
    db: Session,
    experiment: Any,
    metric: Any,
    counts: Sequence[Mapping[str, Any]],
    *,
    at: Optional[datetime] = None,
) -> PreparedRatioArms:
    """Read each arm's per-user totals of a ratio metric.

    ``counts`` holds one row per variant (``variant_id``, ``variant_name``,
    ``is_control``, ``sample_size``: its assigned users). ``at`` is the
    instant a lookback is placed against (``ratio_events``; now when None).

    Raises:
        MetricKindRefused: the metric is not a ratio, its definition is not
            one, or its lookback has no end to place it at.
        ValueError: no row is the control's.
    """
    events = ratio_events(metric, at)
    rows = list(counts)
    if not any(row["is_control"] for row in rows):
        raise ValueError("No variant is the control")
    return PreparedRatioArms(
        tuple(_arm(db, experiment.id, row, events) for row in rows)
    )
