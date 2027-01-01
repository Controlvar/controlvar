"""How often a ratio metric names a variant that is no better, at uneven
splits, at a fixed horizon and under sequential testing; and the sequential
test's power (#2599).

The world is ``test_false_winner_unequal_split.py``'s, read as a ratio:
revenue per order. Each user buys with probability 0.05, orders again after
each order with probability 0.3, and each order is worth lognormal(3, 1); a
user's numerator is their revenue and their denominator their orders, and a
non-buyer has neither and stays in ``n``. Every experiment here is an A/A
experiment unless it says otherwise, so every SHIP_VARIANT is a false winner.

**Fixed horizon.** 2,000 experiments per cell, each computed as
``/results`` computes a ratio (``ratio_metric_result``: the permutation
p-value, alpha 0.05, the default Benjamini-Hochberg correction) and decided
by ``AnalysisService._summarise_decision`` with every arm above its minimum
sample. Counted: SHIP_VARIANT and KEEP_CONTROL, each within 29 to 74 of
2,000 (the central 99.9% of Binomial(2,000, 0.025), one direction at alpha
0.05). Measured at 600/5,400, 5,400/600 and 2,000/18,000: see ``FIXED``.
With the analytic delta-method p-value in place of the permutation p-value
(``2 * (1 - Phi(|T|))``), the larger arm is named far beyond the band:
SHIP_VARIANT 193 at 600/5,400, KEEP_CONTROL 198 at 5,400/600, SHIP_VARIANT
121 at 2,000/18,000.

**Same ratio, different spreads.** An A/A cell cannot see whether the
statistic is studentized: with the raw difference of the ratios in its place
every band above holds. So one cell gives the treatment's buyers more orders
(the same ratio, a wider spread) at 600/5,400: there the raw difference names
a variant in both directions far beyond the band, and the studentized one
does not (``test_the_statistic_is_studentized_under_equal_ratios``).

**Sequential.** 2,000 A/A paths per cell, each read 20 times at equal shares
of its users, by the ratio's own always-valid test
(``sequential_testing_service._ratio_msprt``, ``tau_squared`` 0.001, alpha
0.05: the variance of each user's linearised value pooled over both arms).
Counted: the paths whose first stop is up (the sequence above 0: the
treatment would ship) and down; each at most 74 of 2,000, both together at
most 133. Measured: see ``SEQUENTIAL``. With each arm's own delta-method
variance in place of the pooled one: 248 up at 600/5,400, 285 down at
5,400/600 and 255 up at 2,000/18,000.

**Power.** An A/A battery also passes a test that never stops, so the
sequential test must ship a real lift: 1,000 paths at 20,000 users per arm,
the treatment's order values +20%, read 20 times; at least 740 stop up.
Measured: 822. At seeds 2599, 1, 2 and 3 this harness ships 822, 772, 806
and 831 (about 808 on average, a standard deviation of about 12.5 for 1,000
paths), so the floor is about 5 standard deviations below the power and a
change of numpy's stream fails only the exact count; a test that never
stops ships 0.

Run ``r`` of a battery with seed ``s`` gives its metric and variants the ids
``uuid5(UUID(int=s), f"{r}/{role}")``, as the mean battery does: the
permutation test's seed is built from them. One ``numpy`` Generator per
battery with a committed seed; each test asserts its band before the exact
counts, so a change of numpy's stream reads as an exact mismatch with the
band holding.
"""

from __future__ import annotations

import uuid
from functools import lru_cache
from types import SimpleNamespace
from typing import Tuple

import numpy as np
import pytest

from backend.app.services.analysis_service import AnalysisService
from backend.app.services.ratio_analysis import (
    RatioArmSums,
    ratio_arms_for_tests,
    ratio_metric_result,
)
from backend.app.services.sequential_testing_service import _ratio_msprt
from backend.app.services.sufficient_stats_analysis import BinomialVariant

pytestmark = [pytest.mark.unit, pytest.mark.regression]

SIMS = 2_000
POWER_SIMS = 1_000
LOOKS = 20
TAU_SQUARED = 0.001
ALPHA = 0.05
CORRECTION_METHOD = "benjamini_hochberg"
MIN_ONE_SIDED, MAX_ONE_SIDED = 29, 74
MAX_EITHER = 133

#: Each cell: (control users, treatment users), its fixed-horizon seed, its
#: sequential seed.
CELLS = {
    "600/5,400": ((600, 5_400), 2_599_101, 2_599_201),
    "5,400/600": ((5_400, 600), 2_599_102, 2_599_202),
    "2,000/18,000": ((2_000, 18_000), 2_599_103, 2_599_203),
}
#: (SHIP_VARIANT, KEEP_CONTROL) at a fixed horizon, as measured.
FIXED = {
    "600/5,400": (62, 29),
    "5,400/600": (50, 60),
    "2,000/18,000": (47, 51),
}
#: (first stop up, first stop down) under sequential testing, as measured.
SEQUENTIAL = {
    "600/5,400": (0, 13),
    "5,400/600": (14, 0),
    "2,000/18,000": (0, 12),
}
POWER_MEASURED = 822
#: The power's floor: about 5 standard deviations below the 808 the harness
#: gives on average over seeds 2599, 1, 2 and 3 (the module's docstring).
POWER_FLOOR = 740
#: The same-ratio cell (the module's docstring): its users, its seed (fixed
#: before the run), the treatment buyers' probability of stopping after each
#: order (the control's is 0.7), and (SHIP_VARIANT, KEEP_CONTROL) as measured.
SAME_RATIO_USERS = (600, 5_400)
SAME_RATIO_SEED = 2_599_104
SAME_RATIO_STOP = 0.4
SAME_RATIO_MEASURED = (80, 36)

EXPERIMENT = SimpleNamespace(
    metric_definitions=[
        SimpleNamespace(id="m", is_primary=True, minimum_sample_size=None)
    ]
)


def _draw(rng: np.random.Generator, users: int, scale: float = 1.0, stop: float = 0.7):
    """The listed users' ``(x, y)`` of one arm: each buyer's revenue and
    orders (a buyer stops ordering after each order with probability
    ``stop``)."""
    buyers = int(rng.binomial(users, 0.05))
    orders = rng.geometric(stop, size=buyers)
    values = rng.lognormal(3.0, 1.0, size=int(orders.sum())) * scale
    owner = np.repeat(np.arange(buyers), orders)
    revenue = np.bincount(owner, weights=values, minlength=buyers)
    return revenue, orders.astype(float)


def _ids(seed: int, run: int):
    namespace = uuid.UUID(int=seed)
    return [str(uuid.uuid5(namespace, f"{run}/{r}")) for r in ("metric", "c", "t1")]


@lru_cache(maxsize=None)
def fixed(cell: str) -> Tuple[int, int, frozenset]:
    """(SHIP_VARIANT, KEEP_CONTROL, the tests behind the p-values) over
    SIMS A/A experiments of ``cell``."""
    (control_users, treatment_users), seed, _ = CELLS[cell]
    return _decided(control_users, treatment_users, seed)


@lru_cache(maxsize=None)
def same_ratio() -> Tuple[int, int, frozenset]:
    """``fixed``'s counts for the same-ratio cell: the treatment's buyers
    stop ordering with probability ``SAME_RATIO_STOP``."""
    (control_users, treatment_users), seed = SAME_RATIO_USERS, SAME_RATIO_SEED
    return _decided(control_users, treatment_users, seed, SAME_RATIO_STOP)


def _decided(
    control_users: int, treatment_users: int, seed: int, treatment_stop: float = 0.7
) -> Tuple[int, int, frozenset]:
    """(SHIP_VARIANT, KEEP_CONTROL, the tests behind the p-values) over SIMS
    experiments of these arms, each computed and decided as ``/results``
    does."""
    rng = np.random.default_rng(seed)
    adequate = AnalysisService._sample_size_adequate(
        EXPERIMENT,
        [
            {
                "metric_id": "m",
                "variant_results": [
                    {"sample_size": control_users},
                    {"sample_size": treatment_users},
                ],
            }
        ],
    )
    ship = keep = 0
    tests = set()
    for run in range(SIMS):
        metric_id, control_id, treatment_id = _ids(seed, run)
        xc, yc = _draw(rng, control_users)
        xt, yt = _draw(rng, treatment_users, stop=treatment_stop)
        rows = [
            (
                BinomialVariant(control_id, "control", True),
                control_users,
                len(xc),
                xc,
                yc,
            ),
            (
                BinomialVariant(treatment_id, "t1", False),
                treatment_users,
                len(xt),
                xt,
                yt,
            ),
        ]
        metric = SimpleNamespace(
            id=metric_id,
            name="Revenue per order",
            is_primary=True,
            minimum_sample_size=None,
            lower_is_better=False,
        )
        result = ratio_metric_result(
            ratio_arms_for_tests(rows), ALPHA, CORRECTION_METHOD, metric=metric
        )
        tests.update(
            v["statistical_test_used"]
            for v in result["variants"]
            if not v["is_control"]
        )
        decision = AnalysisService._summarise_decision(EXPERIMENT, [result], adequate)
        ship += decision["recommendation"] == "SHIP_VARIANT"
        keep += decision["recommendation"] == "KEEP_CONTROL"
    return ship, keep, frozenset(tests)


def _path(rng: np.random.Generator, users: int, scale: float = 1.0):
    """One arm's users in the order they arrive: the cumulative sums of x,
    y, x**2, y**2 and x*y after each user."""
    x = np.zeros(users)
    y = np.zeros(users)
    revenue, orders = _draw(rng, users, scale)
    positions = rng.choice(users, size=revenue.size, replace=False)
    x[positions] = revenue
    y[positions] = orders
    return tuple(np.cumsum(a) for a in (x, y, x * x, y * y, x * y))


def first_stop(control, treatment, users: Tuple[int, int]) -> str:
    """Where a path first stops when read LOOKS times: ``up`` (the always-
    valid sequence above 0), ``down`` (below 0) or ``none``."""
    for look in range(1, LOOKS + 1):
        sums = []
        for path, n in zip((control, treatment), users):
            m = int(round(look * n / LOOKS))
            sums.append(RatioArmSums(m, *(float(a[m - 1]) for a in path)))
        _, sequence = _ratio_msprt(
            sums[0], sums[1], tau_squared=TAU_SQUARED, alpha=ALPHA
        )
        if sequence is None:
            continue
        if sequence.lower > 0:
            return "up"
        if sequence.upper < 0:
            return "down"
    return "none"


@lru_cache(maxsize=None)
def sequential(cell: str) -> Tuple[int, int]:
    (control_users, treatment_users), _, seed = CELLS[cell]
    rng = np.random.default_rng(seed)
    up = down = 0
    for _ in range(SIMS):
        control = _path(rng, control_users)
        treatment = _path(rng, treatment_users)
        stop = first_stop(control, treatment, (control_users, treatment_users))
        up += stop == "up"
        down += stop == "down"
    return up, down


@pytest.mark.parametrize("cell", list(CELLS))
def test_a_fixed_horizon_names_a_false_winner_no_more_often_than_alpha(cell):
    ship, keep, tests = fixed(cell)
    assert tests == {"permutation_ratio_test"}, (cell, sorted(tests))
    for direction, count in (("SHIP_VARIANT", ship), ("KEEP_CONTROL", keep)):
        assert MIN_ONE_SIDED <= count <= MAX_ONE_SIDED, (
            f"{direction} in {count} of {SIMS} A/A experiments at {cell}; the "
            f"band is {MIN_ONE_SIDED} to {MAX_ONE_SIDED}"
        )
    assert (ship, keep) == FIXED[cell], (
        f"{cell}: measured {(ship, keep)}, pinned {FIXED[cell]}; the band holds"
    )


def test_the_statistic_is_studentized_under_equal_ratios():
    """Equal ratios with different spreads, the ratio's counterpart of the mean
    battery's ``test_the_statistic_is_studentized_under_equal_means``: the
    treatment's buyers order again after each order with probability 0.6
    (the control's 0.3), each order worth the same lognormal(3, 1), so revenue
    per order is exp(3.5) in both arms, at 600/5,400 (seed 2,599,104, fixed
    before the run; 2,000 runs). The A/A cells above cannot see the
    studentization: with the raw difference of the ratios as the statistic
    every band there holds. Here it names a variant in both directions far
    beyond the band (measured: SHIP_VARIANT 127, KEEP_CONTROL 117).

    The guarantee is for identical distributions, and the test is not
    symmetric when spreads differ: SHIP_VARIANT runs above the one-sided band
    here (58 to 80 at seeds 2,599,104, 1, 2 and 3; KEEP_CONTROL 35 to 44). So
    this holds KEEP_CONTROL to the one-sided band, both together to the
    two-sided one, and the measured counts. Measured: SHIP_VARIANT 80,
    KEEP_CONTROL 36."""
    ship, keep, tests = same_ratio()
    assert tests == {"permutation_ratio_test"}, sorted(tests)
    assert keep <= MAX_ONE_SIDED, (
        f"KEEP_CONTROL in {keep} of {SIMS} equal-ratio experiments at "
        f"600/5,400; the band's top is {MAX_ONE_SIDED}"
    )
    assert ship + keep <= MAX_EITHER, (
        f"SHIP_VARIANT and KEEP_CONTROL in {ship + keep} of {SIMS} equal-ratio "
        f"experiments at 600/5,400; the top is {MAX_EITHER}"
    )
    assert (ship, keep) == SAME_RATIO_MEASURED, (
        f"measured {(ship, keep)}, pinned {SAME_RATIO_MEASURED}; the bands hold"
    )


@pytest.mark.parametrize("cell", list(CELLS))
def test_the_sequential_test_stops_an_aa_path_no_more_often_than_alpha(cell):
    up, down = sequential(cell)
    assert up <= MAX_ONE_SIDED and down <= MAX_ONE_SIDED, (cell, up, down)
    assert up + down <= MAX_EITHER, (cell, up, down)
    assert (up, down) == SEQUENTIAL[cell], (
        f"{cell}: measured {(up, down)}, pinned {SEQUENTIAL[cell]}; the band holds"
    )


def test_the_sequential_test_ships_a_real_lift():
    rng = np.random.default_rng(2599)
    users = 20_000
    shipped = 0
    for _ in range(POWER_SIMS):
        control = _path(rng, users)
        treatment = _path(rng, users, 1.2)
        shipped += first_stop(control, treatment, (users, users)) == "up"
    assert shipped >= POWER_FLOOR, shipped
    assert shipped == POWER_MEASURED, shipped
