"""
The analysis of a funnel metric (#2599): the share of assigned users who did
its first ``j`` steps in order, for each step ``j``.

Every step is compared with **exposure**: its share is over the variant's
assigned users, whether or not they did the step before it, so the comparison
is between randomised groups. A step's numbers are a conversion metric's on
the same counts (``sufficient_stats_analysis.binomial_metric_result``: Wilson
and Newcombe intervals, Fisher's exact test). The metric's own ``variants``,
which name the winner and which the recommendation and the decision criteria
read, are its last step's; ``funnel_steps`` lists every step, the last
included.

**One correction family.** With a correction method, a funnel's p-values are
adjusted together over every step and every treatment: 5 steps and 2
treatments are 10 tests, not 2. So the last step's adjusted p-value is the
same in ``variants`` and in ``funnel_steps``.

**Of the previous step.** ``share_of_previous_step`` is the users who did the
step over the users who did the one before it. It is a plain share, with no
interval and no test: who does the step before is itself changed by the
variant, so the comparison is not a randomised one.

``event_matching.funnel_users`` reads which steps each user did;
``funnel_arms`` counts them per variant.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, List, Mapping, Sequence, Tuple

from backend.app.services.metric_kinds import FUNNEL
from backend.app.services.sufficient_stats_analysis import (
    BinomialVariant,
    adjusted_p_values,
    binomial_metric_result,
)


@dataclass(frozen=True)
class FunnelArm:
    """One variant's assigned users (``n``) and how many of them did each
    step in order (``reached``, one count per step, never increasing)."""

    variant: BinomialVariant
    n: int
    reached: Tuple[int, ...]

    @property
    def converted(self) -> int:
        """The users who did every step."""
        return self.reached[-1]


@dataclass(frozen=True)
class FunnelArms:
    """A funnel's step event names, in order, each variant's counts, and the
    users who did every step, in any variant (the experiment's summary counts
    them once across its metrics)."""

    steps: Tuple[str, ...]
    arms: Tuple[FunnelArm, ...]
    completed: FrozenSet[str] = frozenset()


def funnel_arms(
    steps: Sequence[str],
    users: Mapping[Tuple[str, str], int],
    counts: Sequence[Mapping[str, Any]],
) -> FunnelArms:
    """Each variant's counts per step, from the steps each user did
    (``event_matching.funnel_users``) and one row per variant (``variant_id``,
    ``variant_name``, ``is_control``, ``sample_size``: its assigned users)."""
    furthest = Counter(
        (variant, reached) for (variant, _), reached in users.items() if reached
    )
    numbers = range(1, len(steps) + 1)
    return FunnelArms(
        tuple(steps),
        tuple(
            FunnelArm(
                BinomialVariant(
                    row["variant_id"], row["variant_name"], row["is_control"]
                ),
                int(row["sample_size"]),
                tuple(
                    sum(
                        furthest[(str(row["variant_id"]), reached)]
                        for reached in numbers
                        if reached >= step
                    )
                    for step in numbers
                ),
            )
            for row in counts
        ),
        frozenset(
            user for (_, user), reached in users.items() if reached == len(steps)
        ),
    )


def funnel_metric_result(
    prepared: FunnelArms,
    alpha: float,
    correction_method: str,
    *,
    metric: Any,
) -> Dict[str, Any]:
    """One funnel metric's result (``schemas.results.MetricResult``'s shape,
    ``analysis`` ``"funnel"``, with ``funnel_steps``).

    Raises:
        ValueError: no variant is the control, or ``alpha`` is not strictly
            between 0 and 1.
        UnknownCorrectionMethodError: ``correction_method`` is not one.
    """
    steps: List[Dict[str, Any]] = [
        binomial_metric_result(
            [(arm.variant, arm.n, arm.reached[index]) for arm in prepared.arms],
            alpha,
            "none",
            metric=metric,
        )
        for index in range(len(prepared.steps))
    ]
    tested = [
        variant
        for step in steps
        for variant in step["variants"]
        if not variant["is_control"]
    ]
    adjusted = adjusted_p_values([v["p_value"] for v in tested], correction_method)
    for variant, p_value in zip(tested, adjusted):
        if p_value is not None:
            variant["adjusted_p_value"] = p_value
            variant["is_significant"] = bool(p_value < alpha)

    last = steps[-1]
    sign = -1.0 if last["lower_is_better"] else 1.0
    better = [
        v
        for v in last["variants"]
        if v["is_significant"] and (v["absolute_difference"] or 0.0) * sign > 0.0
    ]
    winner = max(better, key=lambda v: v["mean"] * sign) if better else None
    return {
        **last,
        "metric_type": FUNNEL,
        "analysis": FUNNEL,
        "has_significant_result": any(v["is_significant"] for v in last["variants"]),
        "winning_variant_id": winner["variant_id"] if winner else None,
        "funnel_steps": [
            {
                "step": index + 1,
                "event_name": name,
                "variants": [
                    {**variant, "share_of_previous_step": _of_previous(arm, index)}
                    for variant, arm in zip(step["variants"], prepared.arms)
                ],
            }
            for index, (name, step) in enumerate(zip(prepared.steps, steps))
        ],
    }


def _of_previous(arm: FunnelArm, index: int) -> Any:
    """The step's users over the previous step's; None for the first step
    (its share of the assigned users is its ``mean``) and when nobody did the
    previous one."""
    if index == 0 or arm.reached[index - 1] == 0:
        return None
    return arm.reached[index] / arm.reached[index - 1]
