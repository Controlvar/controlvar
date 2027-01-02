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

Each arm's values are what the reader returned, and an assigned user who has
none is 0 in the statistic, with one exception: winsorization.  When the
experiment stores ``variance_reduction_config.method`` ``winsorization``, the
cap ``c`` is the stored ``winsorization_percentile`` (``method="linear"``)
of every assigned user's value in the arms read, a user with none counting
0, and a value above ``c`` becomes ``c``; a value equal to ``c``, below it or
negative is unchanged, so at the 100th percentile nothing changes.  It is not
applied, and every value is as read, with fewer than 2 users in those arms
together (``fewer_than_2_users``), when ``c`` is below every positive value
or no value is positive (``cap_below_every_positive_value``: capping would
set every user with a positive total to one value), or when the stored
config does not validate (``config_invalid``, logged once per computation).
What was done is ``PreparedMeanArms.winsorization`` (``WinsorizationOutcome``),
None for an experiment that does not store the method.  ``method`` alone
turns it on: every stored config carries a ``winsorization_percentile``.

``prepare_mean_arms`` caps at the cap of the arms it is given (with
``members``, of those members); ``prepare_segment_mean_arms`` at the cap of
every segment's arms together, which hold every assigned user once, so the
experiment's; ``prepare_daily_mean_arms`` caps each user's total by each day
at the cap of every user's total by the last day.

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

``prepare_segment_mean_arms`` reads the same values once per variant and
splits them by the segments of a breakdown, for its rows: each segment's arms
hold the values of its members only.  ``welch_arms`` compares each arm's mean
with the control's by Welch's t-test, for the live stream and the breakdown's
rows.

``prepare_cuped_mean_arms`` reads the same values keyed by user, for the
variant's assigned users, so that each can be paired with that user's
history (``event_matching.covariate_history``), and sums them for
``cuped_mean_metric_result``, the CUPED comparison: centred on the means over
every assigned user, so sums of values near ``VALUE_BOUND`` keep their
precision.  The batched export's service has no user keys and is refused.
"""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

import numpy as np
from pydantic import ValidationError
from scipy import stats
from sqlalchemy import String, cast, func
from sqlalchemy.orm import Session

from backend.app.models.assignment import Assignment
from backend.app.models.event import Event
from backend.app.models.experiment import Metric
from backend.app.schemas.tracking import VALUE_BOUND
from backend.app.schemas.variance_reduction import (
    VarianceReductionConfig,
    VarianceReductionMethod,
)
from backend.app.services.event_matching import (
    WINDOW_EVENT_BATCH,
    CovariateHistory,
    MetricEvents,
    _event_instant,
    _user_starts,
    activated_starts,
    metric_event_filter,
    metric_events,
    window_rule,
    windowed,
    windowed_users,
)
from backend.app.services.metric_kinds import MEAN, analysed_as_mean, known_kind
from backend.app.services.sufficient_stats_analysis import (
    EVENT_COUNT_METRIC_TYPES,
    MEAN_METRIC_TYPES,
    BinomialVariant,
    PerUserTotals,
    cuped_metric_result,
    metric_type_name,
)

logger = logging.getLogger(__name__)

#: Why a stored winsorization was not applied (``WinsorizationOutcome.reason``).
#: Fewer than 2 users in the arms read, all of them together.
FEWER_THAN_2_USERS = "fewer_than_2_users"
#: The cap is below every user's positive value, or no user has one.
CAP_BELOW_EVERY_POSITIVE_VALUE = "cap_below_every_positive_value"
#: The stored ``variance_reduction_config`` does not validate.
CONFIG_INVALID = "config_invalid"


@dataclass(frozen=True)
class WinsorizationOutcome:
    """What winsorization did to one mean metric's values, for an experiment
    that stores ``variance_reduction_config.method`` ``winsorization``.

    ``applied`` is whether the cap was computed and used: ``cap`` is the
    stored ``percentile`` (None under ``config_invalid``) of every assigned
    user's value in the arms read, users with none counting 0 (None when no
    cap was computed), and ``clipped_users`` counts the values set to it,
    none at the 100th percentile or when no value is above it.  ``reason``
    says why no cap was used (None when one was).
    ``variants`` holds per variant ``(variant_id, users_with_value,
    clipped_users)``: the users the reader returned a value for, whatever it
    is, and those whose value was set to ``cap`` (0 when not applied).
    """

    applied: bool
    percentile: Optional[float]
    cap: Optional[float]
    reason: Optional[str]
    variants: Tuple[Tuple[str, int, int], ...]

    def as_dict(self) -> Dict[str, Any]:
        """The ``winsorization`` object of a results response."""
        return {
            "applied": self.applied,
            "percentile": self.percentile,
            "cap": self.cap,
            "reason": self.reason,
            "variants": [
                {
                    "variant_id": variant_id,
                    "users_with_value": users_with_value,
                    "clipped_users": clipped_users,
                }
                for variant_id, users_with_value, clipped_users in self.variants
            ],
        }


def winsorization_dict(
    outcome: Optional[WinsorizationOutcome],
) -> Optional[Dict[str, Any]]:
    """``outcome``'s ``winsorization`` object, None for None."""
    return None if outcome is None else outcome.as_dict()


def winsorization_without_arms(experiment: Any) -> Optional[WinsorizationOutcome]:
    """What winsorization says for a view that reads no arm (no control, no
    treatment, a breakdown with no row): not applied, ``fewer_than_2_users``
    (or ``config_invalid``), no cap and no variant.  None when the
    experiment does not store the method."""
    return _winsorize(experiment, [])[1]


@dataclass(frozen=True)
class CupedMeanSums:
    """The sums CUPED compares one mean metric on (``prepare_cuped_mean_arms``).

    ``arms`` holds one ``(variant, n, sum_y, sum_x, sum_y2, sum_x2, sum_xy)``
    per variant, the shape ``cuped_metric_result`` takes, over the variant's
    ``n`` assigned users: ``y`` is a user's value (0 for none) and ``x`` their
    history's (0 for none), each with ``y_centre`` and ``x_centre`` taken
    away before it is summed.  The centres are the means of ``y`` and of ``x``
    over every assigned user of every variant, so the sums stay near 0 even
    when the values are near ``VALUE_BOUND``.  Theta, the effects, their
    standard errors and the variance reduction do not depend on the centres;
    an arm's adjusted mean does, and ``cuped_mean_metric_result`` adds
    ``y_centre`` back to it.

    ``with_history`` holds, per variant in the same order, its assigned users
    with at least one event of history.
    """

    arms: Tuple[Tuple[Any, int, float, float, float, float, float], ...]
    y_centre: float
    x_centre: float
    with_history: Tuple[int, ...]


@dataclass(frozen=True)
class PreparedMeanArms:
    """One mean metric's arms, as ``prepare_mean_arms`` read them.

    ``arms`` holds one ``(variant, n, n_converted, values)`` per variant, in
    the order of the counts it was given: the users assigned to the variant,
    how many of them converted, and the value of each assigned user who has
    one, capped when winsorization was applied.  ``window_hours`` is the
    metric's conversion window (None for none), which the values were read
    within.  ``winsorization`` is what winsorization did (the module's
    docstring), None when the experiment does not store the method.
    ``cuped`` is the sums CUPED compares, from ``prepare_cuped_mean_arms``
    only (None otherwise).
    """

    arms: Tuple[PerUserTotals, ...]
    window_hours: Optional[int] = None
    winsorization: Optional[WinsorizationOutcome] = None
    cuped: Optional[CupedMeanSums] = None


def _stored_percentile(
    experiment: Any,
) -> Optional[Tuple[Optional[float], Optional[str]]]:
    """``(percentile, reason)`` of the winsorization ``experiment`` stores:
    ``(its winsorization_percentile, None)``, or ``(None, CONFIG_INVALID)``
    when its ``variance_reduction_config`` names the method but does not
    validate (logged).  None when the config does not name the method:
    ``method`` alone turns it on, never ``winsorization_percentile``."""
    raw = getattr(experiment, "variance_reduction_config", None)
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    if not isinstance(raw, Mapping):
        return None
    method = raw.get("method")
    if getattr(method, "value", method) != VarianceReductionMethod.WINSORIZATION.value:
        return None
    try:
        config = VarianceReductionConfig.model_validate(dict(raw))
    except ValidationError:
        logger.warning(
            "Experiment %s: its variance_reduction_config names winsorization "
            "but does not validate; no value is capped",
            getattr(experiment, "id", None),
        )
        return None, CONFIG_INVALID
    return float(config.winsorization_percentile), None


def _cap(
    percentile: float, arms: Sequence[Tuple[int, Sequence[float]]]
) -> Tuple[Optional[float], Optional[str]]:
    """``(cap, reason)`` for ``arms``' ``(n, values)``: the ``percentile``-th
    percentile (``method="linear"``) of every user's value, ``max(n,
    len(values))`` users per arm and 0 for each without a value, and why it
    is not applied (None when it is).  No cap is computed below 2 users."""
    users = sum(max(int(n), len(values)) for n, values in arms)
    if users < 2:
        return None, FEWER_THAN_2_USERS
    pool = np.zeros(users, dtype=float)
    at = 0
    for _, values in arms:
        pool[at : at + len(values)] = values
        at += len(values)
    cap = float(np.percentile(pool, percentile, method="linear"))
    positive = pool[pool > 0]
    if positive.size == 0 or cap < float(positive.min()):
        return cap, CAP_BELOW_EVERY_POSITIVE_VALUE
    return cap, None


def _capped(values: Sequence[float], cap: float) -> Tuple[List[float], int]:
    """``values`` with each value above ``cap`` set to ``cap``, and how many
    were."""
    clipped = 0
    out: List[float] = []
    for value in values:
        if value > cap:
            out.append(cap)
            clipped += 1
        else:
            out.append(value)
    return out, clipped


def _winsorize(
    experiment: Any, groups: Sequence[Sequence[PerUserTotals]]
) -> Tuple[List[List[PerUserTotals]], Optional[WinsorizationOutcome]]:
    """``groups`` of arms (one group for ``prepare_mean_arms``, one per
    segment for ``prepare_segment_mean_arms``) with each value capped at the
    cap of every group's arms together, and what was done; the groups
    unchanged and None when ``experiment`` does not store winsorization.
    The outcome's ``variants`` add each variant's arms over the groups, in
    the order they are first met."""
    stored = _stored_percentile(experiment)
    if stored is None:
        return [list(group) for group in groups], None
    percentile, reason = stored
    cap: Optional[float] = None
    if reason is None and percentile is not None:
        cap, reason = _cap(
            percentile,
            [(n, values) for group in groups for _, n, _, values in group],
        )
    applied = reason is None and cap is not None
    counts: Dict[str, List[int]] = {}
    out: List[List[PerUserTotals]] = []
    for group in groups:
        arms: List[PerUserTotals] = []
        for variant, n, converted, values in group:
            clipped = 0
            if applied:
                values, clipped = _capped(values, cap)
            arms.append((variant, n, converted, values))
            seen = counts.setdefault(str(variant.id), [0, 0])
            seen[0] += len(values)
            seen[1] += clipped
        out.append(arms)
    return out, WinsorizationOutcome(
        applied=applied,
        percentile=percentile,
        cap=cap,
        reason=reason,
        variants=tuple(
            (variant_id, users, clipped)
            for variant_id, (users, clipped) in counts.items()
        ),
    )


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


def _a_mean_metric(metric: Any) -> bool:
    """Whether ``metric_kinds.analysis_kind`` says ``metric`` is a mean.  A
    type in no kind is not: each reader of a mean's values raises
    ``TypeError`` for anything that is not one."""
    return known_kind(metric) == MEAN


@dataclass(frozen=True)
class WelchArm:
    """One arm of a mean metric as ``welch_arms`` compares it with the control.

    ``n`` is the arm's users (its assigned users, or more if more users have a
    value, as ``per_user_mean_metric_result`` counts them), ``converted`` the
    users who sent the metric's event and ``valued`` the users who have a
    value.  ``mean`` is the mean per user, a user with no value counting 0
    (0.0 with no user), and ``std_dev`` the per-user standard deviation (ddof
    1, 0 when the values are the same to within rounding; None below 2
    users).  ``interval`` is the t interval of the mean at ``1 - alpha``
    (None below 2 users, or when the values do not vary).

    For a treatment, ``difference`` is its mean minus the control's,
    ``difference_variance`` Welch's variance of that difference
    (``s_t^2 / n_t + s_c^2 / n_c``) and ``p_value`` Welch's two-sided t-test
    against the control.  The variance and the p-value are None when either
    arm has fewer than 2 users or neither arm's values vary.  All three are
    None for the control.
    """

    variant: BinomialVariant
    n: int
    converted: int
    valued: int
    mean: float
    std_dev: Optional[float]
    interval: Optional[Tuple[float, float]]
    difference: Optional[float] = None
    difference_variance: Optional[float] = None
    p_value: Optional[float] = None


def welch_arms(prepared: PreparedMeanArms, alpha: float) -> Tuple[WelchArm, ...]:
    """Each arm's mean per user, and each treatment against the control by
    Welch's t-test (unadjusted), from the arms ``prepare_mean_arms`` read.

    The sums are ``mean_arm_sums`` and ``squared_deviations``, as every mean
    statistic built on them reads them.  ``alpha`` is the level of each arm's
    interval only; the p-values do not depend on it.  The arms are returned
    in ``prepared``'s order.

    Raises:
        TypeError: ``prepared`` is not a ``PreparedMeanArms``.
        ValueError: ``alpha`` is not strictly between 0 and 1, or no arm is
            the control's.
    """
    if not isinstance(prepared, PreparedMeanArms):
        raise TypeError(
            "welch_arms takes the PreparedMeanArms that prepare_mean_arms "
            f"reads, not {type(prepared).__name__}"
        )
    if not (isinstance(alpha, (int, float)) and 0.0 < alpha < 1.0):
        raise ValueError(f"alpha must be strictly between 0 and 1, got {alpha!r}")
    summaries = [_arm_summary(arm, alpha) for arm in prepared.arms]
    control = next((arm for arm in summaries if arm.variant.is_control), None)
    if control is None:
        raise ValueError("No variant is the control")
    out: List[WelchArm] = []
    for arm in summaries:
        if arm.variant.is_control:
            out.append(arm)
            continue
        variance, p_value = _welch(control, arm)
        out.append(
            WelchArm(
                variant=arm.variant,
                n=arm.n,
                converted=arm.converted,
                valued=arm.valued,
                mean=arm.mean,
                std_dev=arm.std_dev,
                interval=arm.interval,
                difference=arm.mean - control.mean,
                difference_variance=variance,
                p_value=p_value,
            )
        )
    return tuple(out)


def _arm_summary(arm: PerUserTotals, alpha: float) -> WelchArm:
    """One arm's users, mean, standard deviation and interval (no comparison)."""
    variant, n, converted, values = arm
    n, total, squares = mean_arm_sums(max(int(n), len(values)), values)
    if n == 0:
        return WelchArm(variant, 0, int(converted), len(values), 0.0, None, None)
    mean = total / n
    if n < 2:
        return WelchArm(variant, n, int(converted), len(values), mean, None, None)
    variance = squared_deviations(n, total, squares) / (n - 1)
    interval: Optional[Tuple[float, float]] = None
    if variance > 0:
        half = float(stats.t.ppf(1.0 - alpha / 2.0, n - 1)) * math.sqrt(variance / n)
        interval = (mean - half, mean + half)
    return WelchArm(
        variant,
        n,
        int(converted),
        len(values),
        mean,
        math.sqrt(variance),
        interval,
    )


def _welch(
    control: WelchArm, treatment: WelchArm
) -> Tuple[Optional[float], Optional[float]]:
    """Welch's variance of the difference of two arms' means, and the
    two-sided p-value of Welch's t-test; (None, None) when either arm has
    fewer than 2 users or neither arm's values vary."""
    if control.std_dev is None or treatment.std_dev is None:
        return None, None
    variance = treatment.std_dev**2 / treatment.n + control.std_dev**2 / control.n
    if not variance > 0:
        return None, None
    result = stats.ttest_ind_from_stats(
        treatment.mean,
        treatment.std_dev,
        treatment.n,
        control.mean,
        control.std_dev,
        control.n,
        equal_var=False,
    )
    p_value = float(result.pvalue)
    return variance, (p_value if math.isfinite(p_value) else None)


def prepare_mean_arms(
    reader: Any,
    experiment: Any,
    metric: Any,
    counts: Sequence[Mapping[str, Any]],
    *,
    members: Optional[Mapping[str, Set[str]]] = None,
    at: Optional[datetime] = None,
    all_assigned: bool = False,
) -> PreparedMeanArms:
    """Read each arm's per-user values of a mean metric. ``at`` is the
    instant a lookback is placed against (``metric_events``; now when None).
    ``all_assigned`` reads every assigned user's whatever the experiment's
    activation event, as its guardrails do.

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

    When the experiment stores winsorization, the values are capped at the
    cap of every arm given (the module's docstring), and
    ``winsorization`` says what was done.

    Raises:
        TypeError: the metric is not a mean metric (a conversion metric is a
            proportion, ``binomial_metric_result``).
        ValueError: no row is the control's, or ``members`` is given to the
            batched export's service, whose rows carry no user ids.
    """
    if not _a_mean_metric(metric):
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
    events = metric_events(metric, at, all_assigned=all_assigned)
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
    (capped,), winsorization = _winsorize(experiment, [arms])
    return PreparedMeanArms(
        arms=tuple(capped),
        window_hours=events.window_hours if events else None,
        winsorization=winsorization,
    )


def prepare_segment_mean_arms(
    reader: Any,
    experiment: Any,
    metric: Any,
    segments: Sequence[Tuple[Sequence[Mapping[str, Any]], Mapping[str, Set[str]]]],
) -> Tuple[PreparedMeanArms, ...]:
    """Each segment's arms of a mean metric, for a breakdown's rows.

    ``segments`` holds, per segment, its counts (one row per variant, as
    ``prepare_mean_arms`` takes them: ``variant_id``, ``variant_name``,
    ``is_control``, ``sample_size``, ``conversions``) and its members (each
    variant id's user ids, as text).  Each variant's values are read once,
    with the rule of ``_member_values`` (so of ``event_counts`` and
    ``value_totals``: the conversion window included), and each segment's arm
    holds the values of that variant's members in that segment.  When the
    segments hold every assigned user once, per variant the segments' values
    are the values ``prepare_mean_arms`` reads.

    When the experiment stores winsorization, every value is capped at the
    cap of every segment's arms together: with every assigned user in one
    segment, the experiment's cap, so per variant the rows add up to the
    capped headline.  Each segment's ``winsorization`` is that one outcome,
    its counts added over the segments.

    Returns one ``PreparedMeanArms`` per segment, in ``segments``' order.

    Raises:
        TypeError: the metric is not a mean metric.
        ValueError: a segment has no row for the control, or ``reader`` is the
            batched export's service, whose rows carry no user ids.
    """
    if not _a_mean_metric(metric):
        raise TypeError(
            f"a {metric_type_name(metric)} metric is not analysed as a mean; "
            "prepare_segment_mean_arms reads "
            f"{', '.join(MEAN_METRIC_TYPES)} metrics"
        )
    if _reads_batched_rows(reader):
        raise ValueError(
            "the batched export's rows carry no user ids, so they cannot be "
            "split by segment"
        )
    for counts, _ in segments:
        if not any(row["is_control"] for row in counts):
            raise ValueError("No variant is the control")
    events = metric_events(metric)
    read: Dict[str, Dict[str, float]] = {}
    groups: List[List[PerUserTotals]] = []
    for counts, members in segments:
        arms: List[PerUserTotals] = []
        for row in counts:
            variant_id = str(row["variant_id"])
            if variant_id not in read:
                read[variant_id] = _value_map(
                    reader.db, experiment.id, row["variant_id"], metric
                )
            values_of = read[variant_id]
            arms.append(
                (
                    BinomialVariant(
                        row["variant_id"], row["variant_name"], row["is_control"]
                    ),
                    row["sample_size"],
                    row["conversions"],
                    [
                        values_of[user]
                        for user in members.get(variant_id, ())
                        if user in values_of
                    ],
                )
            )
        groups.append(arms)
    capped, winsorization = _winsorize(experiment, groups)
    return tuple(
        PreparedMeanArms(
            arms=tuple(arms),
            window_hours=events.window_hours if events else None,
            winsorization=winsorization,
        )
        for arms in capped
    )


def prepare_cuped_mean_arms(
    reader: Any,
    experiment: Any,
    metric: Any,
    counts: Sequence[Mapping[str, Any]],
    assigned: Mapping[str, Sequence[str]],
    *,
    history: Optional[Mapping[str, CovariateHistory]] = None,
    covariate_metric: Any = None,
) -> PreparedMeanArms:
    """Each arm's values of a mean metric by user, and the sums CUPED
    compares them on (``cuped_mean_metric_result``).

    Args:
        reader: the service whose session (``reader.db``) is read.
        experiment: the experiment; its ``id`` and
            ``variance_reduction_config`` are read.
        metric: the metric, of a type in ``MEAN_METRIC_TYPES``.
        counts: one row per variant (``variant_id``, ``variant_name``,
            ``is_control``, ``conversions``), one arm each, in report order.
        assigned: each variant id's assigned users (user ids as text); an
            arm's ``n`` is their number.
        history: each user's history (``event_matching.covariate_history``),
            or None to read none: every ``x`` is then 0.
        covariate_metric: the metric whose event ``history`` was read for;
            its type decides ``x``.

    ``y`` is each assigned user's value, read with the rule of
    ``prepare_mean_arms`` (``_value_map``: the events tagged with the
    variant, inside the conversion window when the metric has one) for the
    users assigned to that variant only, and 0 for one with none; per arm its
    ``n`` and the total of its values are ``prepare_mean_arms``'.  When the
    experiment stores winsorization they are capped as there, at the cap of
    every arm given.  ``x`` is the user's history read by the covariate
    metric's type: a count metric's is the number of the history's events,
    a revenue, duration or custom metric's their value total, and a
    conversion metric's 1 (any history) or 0; a covariate of any other kind
    raises ``MetricKindRefused``.  A user with no history is ``x`` 0 and is
    still one of the arm's users.

    ``arms`` holds ``(variant, n, conversions, values)`` per variant, as
    ``prepare_mean_arms`` does, and ``cuped`` the centred sums
    (``CupedMeanSums``).

    Raises:
        TypeError: the metric is not a mean metric.
        ValueError: no row is the control's; ``reader`` is the batched
            export's service, whose rows carry no user ids; or ``history`` is
            given without ``covariate_metric``.
    """
    if not _a_mean_metric(metric):
        raise TypeError(
            f"a {metric_type_name(metric)} metric is not analysed as a mean; "
            "prepare_cuped_mean_arms reads "
            f"{', '.join(MEAN_METRIC_TYPES)} metrics"
        )
    rows = list(counts)
    if not any(row["is_control"] for row in rows):
        raise ValueError("No variant is the control")
    if _reads_batched_rows(reader):
        raise ValueError(
            "the batched export's rows carry no user ids, so they cannot be "
            "read for CUPED"
        )
    if history is not None and covariate_metric is None:
        raise ValueError("history is read by the covariate metric's type")
    events = metric_events(metric)
    users_of: List[List[str]] = []
    valued: List[List[str]] = []
    arms: List[PerUserTotals] = []
    for row in rows:
        users = list(assigned.get(str(row["variant_id"]), ()))
        values_of = _value_map(reader.db, experiment.id, row["variant_id"], metric)
        keys = [user for user in users if user in values_of]
        users_of.append(users)
        valued.append(keys)
        arms.append(
            (
                BinomialVariant(
                    row["variant_id"], row["variant_name"], row["is_control"]
                ),
                len(users),
                row["conversions"],
                [values_of[user] for user in keys],
            )
        )
    (capped,), winsorization = _winsorize(experiment, [arms])
    y_of: Dict[str, float] = {}
    for keys, (_, _, _, values) in zip(valued, capped):
        y_of.update(zip(keys, values))
    x_of = _covariate_values(history, covariate_metric)
    users_total = sum(len(users) for users in users_of)
    y_centre = math.fsum(y_of.values()) / users_total if users_total else 0.0
    x_centre = (
        math.fsum(x_of.get(user, 0.0) for users in users_of for user in users)
        / users_total
        if users_total
        else 0.0
    )
    sums: List[Tuple[Any, int, float, float, float, float, float]] = []
    with_history: List[int] = []
    for (variant, n, _, _), users in zip(capped, users_of):
        ys = [y_of.get(user, 0.0) - y_centre for user in users]
        xs = [x_of.get(user, 0.0) - x_centre for user in users]
        sums.append(
            (
                variant,
                n,
                math.fsum(ys),
                math.fsum(xs),
                math.fsum(y * y for y in ys),
                math.fsum(x * x for x in xs),
                math.fsum(y * x for y, x in zip(ys, xs)),
            )
        )
        with_history.append(
            sum(1 for user in users if history is not None and user in history)
        )
    return PreparedMeanArms(
        arms=tuple(capped),
        window_hours=events.window_hours if events else None,
        winsorization=winsorization,
        cuped=CupedMeanSums(
            arms=tuple(sums),
            y_centre=y_centre,
            x_centre=x_centre,
            with_history=tuple(with_history),
        ),
    )


def _covariate_values(
    history: Optional[Mapping[str, CovariateHistory]], covariate_metric: Any
) -> Dict[str, float]:
    """Each user's ``x``, by the covariate metric's type
    (``prepare_cuped_mean_arms``); a user with no history is absent (0)."""
    if history is None:
        return {}
    # A proportion's x, or no metric's, is the presence of history; any kind
    # but a mean or a proportion is refused (MetricKindRefused).
    if not analysed_as_mean(covariate_metric):
        return dict.fromkeys(history, 1.0)
    if metric_type_name(covariate_metric) in EVENT_COUNT_METRIC_TYPES:
        return {user: float(h.events) for user, h in history.items()}
    return {user: float(h.value) for user, h in history.items()}


def cuped_mean_metric_result(
    prepared: PreparedMeanArms,
    confidence_level: float,
    correction_method: str,
    *,
    metric: Any,
    adjust: bool = True,
) -> List[Dict[str, Any]]:
    """One mean metric's CUPED comparisons, every treatment against the
    control, from the sums ``prepare_cuped_mean_arms`` read.

    ``cuped_metric_result`` on ``prepared.cuped``'s centred sums, with
    ``y_centre`` added back to each arm's adjusted mean, so the means are in
    the metric's own unit per assigned user; every other number is the same
    whatever the centre.  ``adjust`` False (the methods ``none`` and
    ``winsorization``) gives theta 0 and the unadjusted numbers.

    Raises:
        TypeError: ``prepared`` is not a ``PreparedMeanArms``.
        ValueError: ``prepared`` carries no CUPED sums (it was not read by
            ``prepare_cuped_mean_arms``), or as ``cuped_metric_result``.
        SufficientStatsNotComputed, SufficientStatsRefused: as
            ``cuped_metric_result``.
    """
    if not isinstance(prepared, PreparedMeanArms):
        raise TypeError(
            "cuped_mean_metric_result takes the PreparedMeanArms that "
            f"prepare_cuped_mean_arms reads, not {type(prepared).__name__}"
        )
    if prepared.cuped is None:
        raise ValueError("these arms were not read by prepare_cuped_mean_arms")
    rows = cuped_metric_result(
        prepared.cuped.arms,
        confidence_level,
        correction_method,
        metric=metric,
        adjust=adjust,
    )
    for row in rows:
        for key in ("adjusted_control_mean", "adjusted_treatment_mean"):
            if row[key] is not None:
                row[key] = row[key] + prepared.cuped.y_centre
    return rows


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


@dataclass(frozen=True)
class DailyMeanArms:
    """One mean metric day by day, as ``prepare_daily_mean_arms`` read it:
    one ``DailyMeanArm`` per variant, and what winsorization did (None when
    the experiment does not store the method)."""

    arms: Tuple[DailyMeanArm, ...]
    winsorization: Optional[WinsorizationOutcome] = None


def prepare_daily_mean_arms(
    reader: Any, experiment: Any, metric: Any, days: Sequence[str]
) -> DailyMeanArms:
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

    When the experiment stores winsorization, the cap is that of every
    user's total by the last day, over every variant (their values as
    ``prepare_mean_arms`` reads them), and each user's total by each day is
    capped at it: the last total is the capped total ``/results`` reports.

    Args:
        reader: the service whose session (``reader.db``) is read.
        experiment: the experiment; its ``id``, ``variants`` and
            ``variance_reduction_config`` are read.
        metric: the metric, of a type in ``MEAN_METRIC_TYPES``.
        days: the series' days, ``YYYY-MM-DD``, consecutive and in order.

    Returns:
        ``DailyMeanArms``: one ``DailyMeanArm`` per variant, in the order of
        ``experiment.variants``, and what winsorization did.

    Raises:
        TypeError: the metric is not a mean metric.
        ValueError: no day is given.
    """
    if not _a_mean_metric(metric):
        raise TypeError(
            f"a {metric_type_name(metric)} metric is not analysed as a mean; "
            f"prepare_daily_mean_arms reads {', '.join(MEAN_METRIC_TYPES)} metrics"
        )
    if not days:
        raise ValueError("the daily series needs at least one day")
    first = date.fromisoformat(days[0])
    count = len(days)
    events = metric_events(metric)
    activation = events.activation if events is not None else None
    assigned = (
        _daily_assignments(reader.db, experiment.id, first, count)
        if activation is None
        else _daily_activated(reader.db, experiment.id, activation, first, count)
    )
    read = [
        (
            variant,
            tuple(assigned.get(str(variant.id), [0] * count)),
            _daily_values(
                reader.db, experiment.id, variant.id, metric, events, first, count
            ),
        )
        for variant in experiment.variants
    ]
    outcome = _daily_winsorization(experiment, read)
    arms: List[DailyMeanArm] = []
    for variant, assigned_by_day, by_day in read:
        if outcome is not None and outcome.applied and outcome.cap is not None:
            totals = _capped_daily_totals(by_day, outcome.cap)
        else:
            day_totals = [
                math.fsum(value for values in day.values() for value in values)
                for day in by_day
            ]
            totals = tuple(math.fsum(day_totals[: day + 1]) for day in range(count))
        arms.append(
            DailyMeanArm(
                variant=BinomialVariant(variant.id, variant.name, variant.is_control),
                assigned=assigned_by_day,
                totals=totals,
            )
        )
    return DailyMeanArms(arms=tuple(arms), winsorization=outcome)


def _user_totals(by_day: Sequence[Mapping[str, Sequence[float]]]) -> Dict[str, float]:
    """Each user's total over every day of ``_daily_values``' answer."""
    values_of: Dict[str, List[float]] = {}
    for day in by_day:
        for user, values in day.items():
            values_of.setdefault(user, []).extend(values)
    return {user: math.fsum(values) for user, values in values_of.items()}


def _daily_winsorization(
    experiment: Any,
    read: Sequence[
        Tuple[Any, Tuple[int, ...], Sequence[Mapping[str, Sequence[float]]]]
    ],
) -> Optional[WinsorizationOutcome]:
    """What winsorization does to the daily series: the cap of every user's
    total by the last day over every variant (``_cap``), None when the
    experiment does not store the method."""
    stored = _stored_percentile(experiment)
    if stored is None:
        return None
    percentile, reason = stored
    finals = [_user_totals(by_day) for _, _, by_day in read]
    cap: Optional[float] = None
    if reason is None and percentile is not None:
        cap, reason = _cap(
            percentile,
            [
                (sum(assigned_by_day), list(totals.values()))
                for (_, assigned_by_day, _), totals in zip(read, finals)
            ],
        )
    applied = reason is None and cap is not None
    return WinsorizationOutcome(
        applied=applied,
        percentile=percentile,
        cap=cap,
        reason=reason,
        variants=tuple(
            (
                str(variant.id),
                len(totals),
                sum(1 for total in totals.values() if total > cap) if applied else 0,
            )
            for (variant, _, _), totals in zip(read, finals)
        ),
    )


def _capped_daily_totals(
    by_day: Sequence[Mapping[str, Sequence[float]]], cap: float
) -> Tuple[float, ...]:
    """Each day's total of every user's total so far, each capped at ``cap``.

    A user's capped total replaces their previous one by adding it and its
    exact negation, so each day's ``fsum`` is the correctly rounded sum of
    the users' capped totals so far."""
    so_far: Dict[str, List[float]] = {}
    level: Dict[str, float] = {}
    parts: List[float] = []
    totals: List[float] = []
    for day in by_day:
        for user, values in day.items():
            mine = so_far.setdefault(user, [])
            mine.extend(values)
            total = math.fsum(mine)
            capped = cap if total > cap else total
            if user in level:
                parts.append(-level[user])
            parts.append(capped)
            level[user] = capped
        totals.append(math.fsum(parts))
    return tuple(totals)


def _day_index(moment: Optional[Any], first: date, count: int) -> int:
    """The series' day of a date or naive UTC time, clamped into it; None is
    the first day."""
    if moment is None:
        return 0
    day = moment.date() if isinstance(moment, datetime) else moment
    return min(max((day - first).days, 0), count - 1)


def _daily_activated(
    db: Session, experiment_id: Any, activation: str, first: date, count: int
) -> Dict[str, List[int]]:
    """``_daily_assignments`` of an experiment with an activation event: its
    activated users, on the days they activated (``activated_starts``)."""
    out: Dict[str, List[int]] = {}
    for _, variant, start in activated_starts(db, experiment_id, activation).values():
        days = out.setdefault(variant, [0] * count)
        days[_day_index(start, first, count)] += 1
    return out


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
) -> List[Dict[str, List[float]]]:
    """The values of ``variant_id``'s assigned users placed on the series'
    days (``prepare_daily_mean_arms``): per day, each user id (text) with a
    value that day and their values placed on it.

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
    starts = _user_starts(db, experiment_id, events, senders)
    del senders
    rule = window_rule(events) if windowed(events) else None
    counts_events = metric_type_name(metric) in EVENT_COUNT_METRIC_TYPES
    by_day: List[Dict[str, List[float]]] = [{} for _ in range(count)]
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
        if rule is not None and (happened is None or not rule(assigned_at, happened)):
            continue
        if counts_events:
            amount = 1.0
        elif value is not None and abs(value) <= VALUE_BOUND:
            amount = float(value)
        else:
            continue
        day = count - 1 if happened is None else _day_index(happened, first, count)
        placed = by_day[max(day, _day_index(assigned_at, first, count))]
        placed.setdefault(str(user_id), []).append(amount)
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
    values_of = _value_map(db, experiment_id, variant_id, metric)
    return [value for user, value in values_of.items() if user in members]


def _value_map(
    db: Session, experiment_id: Any, variant_id: Any, metric: Metric
) -> Dict[str, float]:
    """``user id (text) -> value`` of each user who has a value for a mean
    metric among the events tagged with ``variant_id``, by the rule of
    ``_member_values``. A user with no such event is absent."""
    events = metric_events(metric)
    if windowed(events):
        found = windowed_users(db, experiment_id, variant_id, events)
        if metric_type_name(metric) in EVENT_COUNT_METRIC_TYPES:
            return {str(u): float(r.events) for (_, u), r in found.items()}
        return {str(u): r.value for (_, u), r in found.items() if r.valued}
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
    return {str(user_id): float(value) for user_id, value in rows}
