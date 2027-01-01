"""GD-5 for a funnel metric: each step's interval recovers the known difference
at the stated rate (#2599).

A funnel of three steps, 3,000 users per arm. Each user goes as far as their
own steps take them, so a user who did a later step did the ones before it,
and the steps' counts are dependent, as real ones are. The true shares of
assigned users are 0.50, 0.25 and 0.10 in the control and 0.53, 0.28 and 0.12
in the treatment. The battery simulates 2,000 experiments, computes each with
the server's own functions (``funnel_arms`` and ``funnel_metric_result``), at
0.95, and counts, per step, the experiments whose interval for the difference
contains the true difference: 1,868 to 1,932 of 2,000 (95% plus or minus 3.29
standard deviations of Binomial(2,000, 0.95)). Measured: 1,913, 1,895 and
1,885.

One ``numpy`` Generator with a committed seed: the test asserts the band
before the exact counts, so a change of numpy's stream reads as an exact
mismatch with the band holding.
"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from backend.app.services.funnel_analysis import (
    FunnelArm,
    FunnelArms,
    funnel_metric_result,
)
from backend.app.services.sufficient_stats_analysis import BinomialVariant

pytestmark = [pytest.mark.unit, pytest.mark.regression]

SEED = 2599
RUNS = 2_000
USERS = 3_000
LOW, HIGH = 1868, 1932
STEPS = ("view_item", "add_to_cart", "purchase")
CONTROL = (0.50, 0.25, 0.10)
TREATMENT = (0.53, 0.28, 0.12)
#: Covered, per step.
MEASURED = (1913, 1895, 1885)

METRIC = SimpleNamespace(
    id="0c5b5f6e-0000-4000-8000-000000000001",
    name="Checkout",
    metric_type="conversion",
    is_primary=True,
    lower_is_better=False,
)


def _arm(rng: np.random.Generator, name: str, shares) -> FunnelArm:
    """One arm's counts: how many users stop after 0, 1, 2 or 3 steps."""
    stops = [1 - shares[0], shares[0] - shares[1], shares[1] - shares[2], shares[2]]
    users = rng.multinomial(USERS, stops)
    reached = tuple(int(users[step:].sum()) for step in (1, 2, 3))
    return FunnelArm(BinomialVariant(name, name, name == "control"), USERS, reached)


def coverage(seed: int):
    """Per step, the experiments whose interval holds the true difference."""
    rng = np.random.default_rng(seed)
    truth = [t - c for t, c in zip(TREATMENT, CONTROL)]
    covered = [0, 0, 0]
    for _ in range(RUNS):
        arms = FunnelArms(
            STEPS,
            (_arm(rng, "control", CONTROL), _arm(rng, "treatment", TREATMENT)),
        )
        result = funnel_metric_result(arms, 0.05, "none", metric=METRIC)
        for step, entry in enumerate(result["funnel_steps"]):
            low, high = entry["variants"][1]["absolute_difference_ci"]
            covered[step] += low <= truth[step] <= high
    return tuple(covered)


def test_each_step_recovers_its_known_difference_at_the_stated_rate():
    measured = coverage(SEED)
    for step, count in enumerate(measured, start=1):
        assert LOW <= count <= HIGH, f"step {step} covered {count} of {RUNS}"
    assert measured == MEASURED, measured
