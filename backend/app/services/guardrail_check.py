"""
A guardrail's check: is any treatment worse than the control by more than the
guardrail allows (#2218)?

A guardrail on a metric gives the largest harm it allows, ``max_harm_percent``
of the control's mean, and the users each variant needs before it is
measured, ``min_users``.  Its metric's direction is the metric's own:
``lower_is_better`` means a treatment is worse when its mean is higher.

``decide`` reads one ``ArmComparison`` per treatment
(``SequentialTestingService.compare_mean_arms`` or
``compare_conversion_arms``) and answers with a ``GuardrailCheck``.  It goes
through these steps in order, and the first one that holds decides:

1. no comparison, or an arm with no users: ``not_measured``,
   ``no_comparison_group``;
2. an arm, the control or a treatment, with fewer than ``min_users`` users:
   ``not_measured``, ``too_few_users``;
3. no event of the metric, or the newest one more than ``RECENT_EVENTS``
   before ``now``: ``not_measured``, ``no_recent_events``;
4. the control's mean is 0: ``not_measured``, ``control_is_zero``;
5. a comparison with no interval (an arm with fewer than 2 users, or every
   user's value equal to their arm's mean in both arms): ``not_measured``,
   ``no_variance``;
6. otherwise the margin is ``max_harm_percent / 100 * |control mean|``, and a
   treatment is breached when its interval of the difference (treatment minus
   control) lies wholly beyond it on the worse side: its lower bound above
   the margin when lower is better, its upper bound below minus the margin
   otherwise.  ``breached`` if any treatment is, else ``no_breach``.

The interval is the always-valid confidence sequence of the mSPRT for a
difference in means (``sequential_testing_service._mean_msprt``), at
``ALPHA`` and ``TAU_SQUARED`` (a multiple of the pooled per-user variance), so
it may be read at every look.  A conversion is compared as a mean of per-user
values that are each 0 or 1.  The error rate is per guardrail and per
treatment; ``test_guardrail_battery.py`` measures it on generated A/A
experiments read up to 4,032 times each.

``check_mean_arms`` and ``check_conversion_arms`` compare the arms and decide.
``check_mean_arms`` also gives each arm's largest single user's share once
the check is past step 1: the largest absolute value among the arm's users
with a value, over the sum of their absolute values (None for an arm with no
value, or whose values sum to 0). A conversion check has none.
Three reasons are never returned here: ``not_checked_yet``,
``evaluated_locally`` and ``check_failed`` are for the code that runs the
check.

Nothing here reads the database, the clock or the settings.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, NamedTuple, Optional, Sequence, Tuple

from backend.app.services.mean_arms import PreparedMeanArms
from backend.app.services.sequential_testing_service import (
    ArmComparison,
    SequentialTestingService,
)
from backend.app.services.sufficient_stats_analysis import BinomialVariant

# States.
NOT_MEASURED = "not_measured"
NO_BREACH = "no_breach"
BREACHED = "breached"
STATES = (NOT_MEASURED, NO_BREACH, BREACHED)

# Why a check is not measured.
NOT_CHECKED_YET = "not_checked_yet"
TOO_FEW_USERS = "too_few_users"
EVALUATED_LOCALLY = "evaluated_locally"
NO_RECENT_EVENTS = "no_recent_events"
NO_COMPARISON_GROUP = "no_comparison_group"
CONTROL_IS_ZERO = "control_is_zero"
NO_VARIANCE = "no_variance"
CHECK_FAILED = "check_failed"
REASONS = (
    NOT_CHECKED_YET,
    TOO_FEW_USERS,
    EVALUATED_LOCALLY,
    NO_RECENT_EVENTS,
    NO_COMPARISON_GROUP,
    CONTROL_IS_ZERO,
    NO_VARIANCE,
    CHECK_FAILED,
)

#: The check's significance level and mixing variance (a multiple of the
#: pooled per-user variance).
ALPHA = 0.05
TAU_SQUARED = 0.001
#: A check whose newest matching event is older than this is not measured.
RECENT_EVENTS = timedelta(hours=24)

#: ``max_harm_percent``: a finite number from 0 to 100, inclusive.
MAX_HARM_PERCENT_MIN = 0.0
MAX_HARM_PERCENT_MAX = 100.0
#: ``min_users``: an integer from 100 to 1,000,000, inclusive.
MIN_USERS_MIN = 100
MIN_USERS_MAX = 1_000_000
MIN_USERS_DEFAULT = 1000


class TreatmentReading(NamedTuple):
    """One treatment as the check read it.

    ``mean`` and ``difference`` (treatment minus control) are None when the
    check stopped at step 1; ``relative_difference_percent`` (the difference
    as a percentage of the control's absolute mean) when it stopped before
    step 5; ``lower``, ``upper`` (the interval of the difference) and
    ``breached`` unless it reached step 6.  ``largest_user_share`` is set only
    by ``check_mean_arms`` (see the module docstring).
    """

    variant_name: str
    users: int
    mean: Optional[float]
    difference: Optional[float]
    lower: Optional[float]
    upper: Optional[float]
    relative_difference_percent: Optional[float]
    breached: Optional[bool]
    largest_user_share: Optional[float] = None


@dataclass(frozen=True)
class GuardrailCheck:
    """A guardrail's state, why it is not measured, and what was read.

    ``reason`` is None when the check is measured (``no_breach`` or
    ``breached``).  ``margin`` is set only when measured; ``control_users``
    once there is a comparison; ``control_mean`` once every arm has a user.
    ``treatments`` holds one reading per comparison, in their order.
    ``control_largest_user_share`` is set only by ``check_mean_arms``.  No
    user and no per-user value is held.
    """

    state: str
    reason: Optional[str]
    margin: Optional[float]
    control_users: Optional[int]
    control_mean: Optional[float]
    treatments: Tuple[TreatmentReading, ...]
    control_largest_user_share: Optional[float] = None


def check_max_harm_percent(value: Any) -> float:
    """``value`` as a ``max_harm_percent``.

    Raises:
        ValueError: ``value`` is a bool, not a number, not finite, or outside
            ``MAX_HARM_PERCENT_MIN`` to ``MAX_HARM_PERCENT_MAX``.
    """
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or not MAX_HARM_PERCENT_MIN <= value <= MAX_HARM_PERCENT_MAX
    ):
        raise ValueError(
            f"max_harm_percent must be a finite number from "
            f"{MAX_HARM_PERCENT_MIN:g} to {MAX_HARM_PERCENT_MAX:g}, not {value!r}"
        )
    return float(value)


def check_min_users(value: Any) -> int:
    """``value`` as a ``min_users``.

    Raises:
        ValueError: ``value`` is a bool, not an integer, or outside
            ``MIN_USERS_MIN`` to ``MIN_USERS_MAX``.
    """
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not MIN_USERS_MIN <= value <= MIN_USERS_MAX
    ):
        raise ValueError(
            f"min_users must be an integer from {MIN_USERS_MIN:,} to "
            f"{MIN_USERS_MAX:,}, not {value!r}"
        )
    return value


def _check_aware(name: str, value: Any) -> None:
    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise ValueError(f"{name} must be a timezone-aware datetime, not {value!r}")


def decide(
    comparisons: Sequence[ArmComparison],
    *,
    lower_is_better: bool,
    max_harm_percent: float,
    min_users: int,
    newest_event_at: Optional[datetime],
    now: datetime,
) -> GuardrailCheck:
    """The guardrail's state from one comparison per treatment.

    The steps are in the module docstring; the first that holds decides.
    ``newest_event_at`` is when the newest event of the metric was received
    (None for none).

    Raises:
        ValueError: ``max_harm_percent`` or ``min_users`` is out of range
            (``check_max_harm_percent``, ``check_min_users``); ``now``, or a
            ``newest_event_at`` that is not None, is not a timezone-aware
            datetime; or the comparisons are not all against one control.
    """
    harm = check_max_harm_percent(max_harm_percent)
    floor = check_min_users(min_users)
    _check_aware("now", now)
    if newest_event_at is not None:
        _check_aware("newest_event_at", newest_event_at)
    comparisons = tuple(comparisons)
    if not comparisons:
        return GuardrailCheck(NOT_MEASURED, NO_COMPARISON_GROUP, None, None, None, ())
    control = comparisons[0].control
    if any(c.control != control for c in comparisons):
        raise ValueError("the comparisons must all be against one control")
    control_users = control[0]
    names = [c.variant.name for c in comparisons]

    # 1. Something to compare.
    if control_users == 0 or any(c.treatment[0] == 0 for c in comparisons):
        return GuardrailCheck(
            NOT_MEASURED,
            NO_COMPARISON_GROUP,
            None,
            control_users,
            None,
            tuple(
                TreatmentReading(name, c.treatment[0], *(None,) * 6)
                for name, c in zip(names, comparisons)
            ),
        )
    control_mean = control[1] / control_users
    means = [c.treatment[1] / c.treatment[0] for c in comparisons]

    def readings(relative: bool) -> Tuple[TreatmentReading, ...]:
        return tuple(
            TreatmentReading(
                name,
                c.treatment[0],
                mean,
                mean - control_mean,
                None,
                None,
                (mean - control_mean) / abs(control_mean) * 100.0 if relative else None,
                None,
            )
            for name, c, mean in zip(names, comparisons, means)
        )

    def not_measured(reason: str, relative: bool = False) -> GuardrailCheck:
        return GuardrailCheck(
            NOT_MEASURED,
            reason,
            None,
            control_users,
            control_mean,
            readings(relative),
        )

    # 2. Enough users in every arm.
    if control_users < floor or any(c.treatment[0] < floor for c in comparisons):
        return not_measured(TOO_FEW_USERS)
    # 3. Recent events.
    if newest_event_at is None or now - newest_event_at > RECENT_EVENTS:
        return not_measured(NO_RECENT_EVENTS)
    # 4. A control mean to measure the margin from.
    if control_mean == 0.0:
        return not_measured(CONTROL_IS_ZERO)
    # 5. An interval for every comparison.
    if any(c.interval is None for c in comparisons):
        return not_measured(NO_VARIANCE, relative=True)

    # 6. The margin.
    margin = harm / 100.0 * abs(control_mean)
    treatments = []
    for name, c, mean in zip(names, comparisons, means):
        lower, upper = c.interval.lower, c.interval.upper
        breached = lower > margin if lower_is_better else upper < -margin
        difference = mean - control_mean
        treatments.append(
            TreatmentReading(
                name,
                c.treatment[0],
                mean,
                difference,
                lower,
                upper,
                difference / abs(control_mean) * 100.0,
                breached,
            )
        )
    return GuardrailCheck(
        BREACHED if any(t.breached for t in treatments) else NO_BREACH,
        None,
        margin,
        control_users,
        control_mean,
        tuple(treatments),
    )


def check_mean_arms(
    prepared: PreparedMeanArms,
    *,
    lower_is_better: bool,
    max_harm_percent: float,
    min_users: int,
    newest_event_at: Optional[datetime],
    now: datetime,
) -> GuardrailCheck:
    """A guardrail on a mean metric, from the ``PreparedMeanArms`` that
    ``mean_arms.prepare_mean_arms`` read: ``compare_mean_arms`` at ``ALPHA``
    and ``TAU_SQUARED``, then ``decide``, with each arm's largest single
    user's share (``largest_user_share``) added to the readings.

    Raises:
        TypeError: ``prepared`` is not a ``PreparedMeanArms``.
        ValueError: as ``compare_mean_arms`` and ``decide``.
    """
    if not isinstance(prepared, PreparedMeanArms):
        raise TypeError(
            "check_mean_arms takes the PreparedMeanArms that "
            "mean_arms.prepare_mean_arms returns, not "
            f"{type(prepared).__name__}"
        )
    check = decide(
        SequentialTestingService().compare_mean_arms(
            prepared, tau_squared=TAU_SQUARED, alpha=ALPHA
        ),
        lower_is_better=lower_is_better,
        max_harm_percent=max_harm_percent,
        min_users=min_users,
        newest_event_at=newest_event_at,
        now=now,
    )
    if check.control_mean is None:
        # Stopped at step 1: nothing was compared, so no share is given.
        return check
    # The comparisons, and so the readings, follow the treatments in
    # ``prepared.arms`` order (compare_mean_arms).
    control_share = None
    treatment_shares = []
    for variant, _users, _converted, values in prepared.arms:
        share = largest_user_share(values)
        if variant.is_control:
            control_share = share
        else:
            treatment_shares.append(share)
    return GuardrailCheck(
        check.state,
        check.reason,
        check.margin,
        check.control_users,
        check.control_mean,
        tuple(
            TreatmentReading(*reading[:8], largest_user_share=share)
            for reading, share in zip(check.treatments, treatment_shares)
        ),
        control_largest_user_share=control_share,
    )


def largest_user_share(values: Sequence[float]) -> Optional[float]:
    """The largest absolute value in ``values`` over the sum of their
    absolute values: how much of an arm's total its largest single user
    holds.  None for no value, a sum of 0, or a result that is not finite."""
    magnitudes = [abs(value) for value in values]
    if not magnitudes:
        return None
    total = math.fsum(magnitudes)
    if not math.isfinite(total) or total == 0.0:
        return None
    share = max(magnitudes) / total
    return share if math.isfinite(share) else None


def check_conversion_arms(
    arms: Sequence[Tuple[BinomialVariant, int, int]],
    *,
    lower_is_better: bool,
    max_harm_percent: float,
    min_users: int,
    newest_event_at: Optional[datetime],
    now: datetime,
) -> GuardrailCheck:
    """A guardrail on a conversion metric, from each arm's ``(variant, users,
    converted)``: ``compare_conversion_arms`` at ``ALPHA`` and
    ``TAU_SQUARED``, then ``decide``.

    Raises:
        ValueError: as ``compare_conversion_arms`` and ``decide``.
    """
    return decide(
        SequentialTestingService().compare_conversion_arms(
            arms, tau_squared=TAU_SQUARED, alpha=ALPHA
        ),
        lower_is_better=lower_is_better,
        max_harm_percent=max_harm_percent,
        min_users=min_users,
        newest_event_at=newest_event_at,
        now=now,
    )
