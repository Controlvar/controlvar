"""The sequential early-stop advice keeps its error rate at a large
``tau_squared`` (#2514).

``GET /results/{id}/sequential`` (and the ``sequential_testing`` block of the
results) says when an experiment can stop early: ``can_stop`` and
``recommended_action``, from the mSPRT, with the confidence sequence that
inverts it.  Its mixing parameter, ``sequential_testing_config.tau_squared``,
is stored on the experiment, above 0 and at most 1.  The stopping boundary on
``|Z|`` is lowest, about 3.04, where the variance of the difference is about
0.12 times ``tau_squared``: at the default, 0.001, that is thousands of users
per arm at a 50% rate, and at 1 the first few, where the normal approximation
does not hold.  Read often, A/A experiments with a stored ``tau_squared`` of
0.1 or 1 were told to stop far more often than alpha allows, and so were A/A
experiments on a mean metric at 1.

Since #2514 the analysis applies at most ``CONVERSION_TAU_SQUARED_LIMIT``
(0.01) of a conversion metric's stored ``tau_squared``, and at most
``MEAN_TAU_SQUARED_LIMIT`` (0.001, the default) of any other metric's
(``analysed_tau_squared``, at both ``run_*`` entry points).  At or below its
limit a stored value gives the answer it always gave.

Each cell simulates 2,000 experiments with ``test_sequential_many_looks.py``'s
``Cell`` and ``_cumulative_counts``, unchanged, at this module's seed, and
reads every path at every look through ``run_sequential_analysis`` with the
cell's stored ``tau_squared`` in the config, as the route passes it (the mean
cell through ``run_mean_sequential_analysis``, each user's 0 or 1 as their
value).  A path stops the first time ``can_stop`` is true, "up" when the
interval is above 0 (the treatment higher) and "down" when below; it misses
when, at any look, the interval leaves out the true difference.

The bands, from Binomial(2,000, .), as ``test_sequential_many_looks.py`` draws
them:

* A/A: at most 131 paths stop, and at most 73 in either direction;
* power: at least ``binom.ppf(0.001, 2000, c / 2000)`` paths stop in the right
  direction, where c is the lowest count over eight streams of that design
  (``LOWEST_OF_EIGHT_STREAMS``), so a change in numpy's stream re-pins the
  exact count and does not trip the floor.  A rule that never stops at a
  large ``tau_squared`` fails it.

Measured at the pinned streams (up / down, of 2,000; read 1,344 times, the
60-user cell after every user).  The "stored" column (``STORED_APPLIED``) was
measured once, with the stored value applied (``analysed_tau_squared``
planted to return it):

=====================================  ======  ==========  ==========
cell                                   tau^2   stored      the limit
=====================================  ======  ==========  ==========
A/A 1:1, 50%, 2,000 users              0.1     89 / 98     30 / 32
A/A 99:1, 10%, 20,000 users            1       106 / 0     1 / 3
A/A 9:1, 10%, 2,000 users              1       128 / 1     2 / 6
A/A 1:1, 50%, 2,000 users              0.03    48 / 47     22 / 30
A/A 9:1, 10%, 2,000 users, a mean      1       167 / 0     0 / 0
50% against 80%, 1:1, 60 users         1       996 / 23    392 / 0
50% against 60%, 1:1, 2,000 users      0.1     1,818 / 40  1,914 / 0
=====================================  ======  ==========  ==========

The first three are the issue's cells.  At 0.03 the stored value stays within
the band, which at 2,000 paths cannot tell its error rate in this design
(5.55% over 40,000 paths, measured once) from 5%; the cell pins the limit's
counts.  Above the limit a larger ``tau_squared`` no
longer speeds up a very large effect in a small experiment: 50% against 80% at
60 users stops for the effect in 392 paths where the stored 1 stopped in 996
(and 23 the wrong way).  In a larger one the limit stops more: 50% against
60% at 2,000 users, 1,914 against 1,818.

The draws come from one ``numpy`` Generator per cell with a committed seed and
stream, so every count is the same on every run.  Each test asserts its band
before its exact counts: a change in numpy's random stream (a numpy bump) or
in floating point on another platform reads as an exact mismatch with the
band holding, and a change in the method as the band failing.  Re-pin the
exact counts, never the bands or the floors: moving one is a change to the
plan, not a fix.  The exact counts were measured on macOS arm64 with numpy
1.26.4.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import Decimal, localcontext
from fractions import Fraction
from functools import lru_cache
from typing import Dict, List, Tuple

import numpy as np
import pytest
from scipy.stats import binom

from backend.app.api.v1.endpoints import results as results_module
from backend.app.models.experiment import MetricType
from backend.app.services.mean_arms import prepared_for_tests
from backend.app.services.sequential_testing_service import (
    CONVERSION_TAU_SQUARED_LIMIT,
    MEAN_TAU_SQUARED_LIMIT,
    SequentialTestingService,
)
from backend.app.services.sufficient_stats_analysis import BinomialVariant
from backend.tests.unit.services import mean_metrics_harness as harness
from backend.tests.unit.stats_validation import test_sequential_many_looks as many

pytestmark = [pytest.mark.unit, pytest.mark.regression]

SEED = 2514
PATHS = many.PATHS
ALPHA = 0.05
MAX_EITHER = many.MAX_EITHER
MAX_ONE_SIDED = many.MAX_ONE_SIDED

CONTROL = BinomialVariant("c", "Control", True)
TREATMENT = BinomialVariant("t", "Treatment", False)

#: The cells, each with its own stream.  The first three are the issue's.
CELLS: Dict[str, many.Cell] = {
    "aa_1to1_50pct_2k_users": many.Cell(
        stream=0,
        users=2_000,
        looks=1_344,
        small_share=0.5,
        p_control=0.5,
        p_treatment=0.5,
        small_arm="treatment",
    ),
    "aa_99to1_10pct_20k_users": many.Cell(
        stream=1,
        users=20_000,
        looks=1_344,
        small_share=0.01,
        p_control=0.10,
        p_treatment=0.10,
        small_arm="treatment",
    ),
    "aa_9to1_10pct_2k_users": many.Cell(
        stream=2,
        users=2_000,
        looks=1_344,
        small_share=0.1,
        p_control=0.10,
        p_treatment=0.10,
        small_arm="treatment",
    ),
    "aa_1to1_50pct_2k_users_tau_0_03": many.Cell(
        stream=3,
        users=2_000,
        looks=1_344,
        small_share=0.5,
        p_control=0.5,
        p_treatment=0.5,
        small_arm="treatment",
    ),
    "aa_mean_9to1_10pct_2k_users": many.Cell(
        stream=4,
        users=2_000,
        looks=1_344,
        small_share=0.1,
        p_control=0.10,
        p_treatment=0.10,
        small_arm="treatment",
    ),
    # Read after every user: one user arrives at each of the 60 looks.
    "power_1to1_50_to_80_60_users": many.Cell(
        stream=30,
        users=60,
        looks=60,
        small_share=0.5,
        p_control=0.5,
        p_treatment=0.8,
        small_arm="treatment",
    ),
    "power_1to1_50_to_60_2k_users": many.Cell(
        stream=31,
        users=2_000,
        looks=1_344,
        small_share=0.5,
        p_control=0.5,
        p_treatment=0.6,
        small_arm="treatment",
    ),
}

#: The ``tau_squared`` each cell's experiment stores.
STORED: Dict[str, float] = {
    "aa_1to1_50pct_2k_users": 0.1,
    "aa_99to1_10pct_20k_users": 1.0,
    "aa_9to1_10pct_2k_users": 1.0,
    "aa_1to1_50pct_2k_users_tau_0_03": 0.03,
    "aa_mean_9to1_10pct_2k_users": 1.0,
    "power_1to1_50_to_80_60_users": 1.0,
    "power_1to1_50_to_60_2k_users": 0.1,
}

#: The cells read as a mean metric.
MEAN_CELLS = ("aa_mean_9to1_10pct_2k_users",)

#: (up, down, missed, looks where can_stop and the interval disagree), as
#: measured at ``SEED`` and each cell's stream.
EXACT: Dict[str, Tuple[int, int, int, int]] = {
    "aa_1to1_50pct_2k_users": (30, 32, 62, 0),
    "aa_99to1_10pct_20k_users": (1, 3, 4, 0),
    "aa_9to1_10pct_2k_users": (2, 6, 8, 0),
    "aa_1to1_50pct_2k_users_tau_0_03": (22, 30, 52, 0),
    "aa_mean_9to1_10pct_2k_users": (0, 0, 0, 0),
    "power_1to1_50_to_80_60_users": (392, 0, 19, 0),
    "power_1to1_50_to_60_2k_users": (1_914, 0, 48, 0),
}

#: (up, down) with the stored value applied, measured once at each cell's
#: stream with ``analysed_tau_squared`` planted to return the stored value:
#: the "stored" column above.  docs/api/stability.md quotes some of them
#: (``test_docs_sequential_stability_row.py`` holds the row to them).
#: Measurements, not bands: re-measure them only with that plant, never edit
#: them to make a test pass.
STORED_APPLIED: Dict[str, Tuple[int, int]] = {
    "aa_1to1_50pct_2k_users": (89, 98),
    "aa_99to1_10pct_20k_users": (106, 0),
    "aa_9to1_10pct_2k_users": (128, 1),
    "aa_1to1_50pct_2k_users_tau_0_03": (48, 47),
    "aa_mean_9to1_10pct_2k_users": (167, 0),
    "power_1to1_50_to_80_60_users": (996, 23),
    "power_1to1_50_to_60_2k_users": (1_818, 40),
}

#: The lowest count in the right direction ("up") the limit gave for each
#: power design over seed 2514, streams 30 to 37 (the pinned stream among
#: them).  50% against 80% at 60 users: 392, 348, 346, 350, 372, 362, 373,
#: 353.  50% against 60% at 2,000 users: 1,919, 1,914, 1,932, 1,909, 1,933,
#: 1,912, 1,926, 1,923.  Measurements, not bands: re-measure them over the
#: same streams (after a numpy bump, say), never edit them to make a test
#: pass.
LOWEST_OF_EIGHT_STREAMS: Dict[str, int] = {
    "power_1to1_50_to_80_60_users": 346,
    "power_1to1_50_to_60_2k_users": 1_909,
}

#: The power floors: a band, frozen like the A/A ones.
POWER_FLOOR: Dict[str, int] = {
    name: int(binom.ppf(0.001, PATHS, lowest / PATHS))
    for name, lowest in LOWEST_OF_EIGHT_STREAMS.items()
}


@dataclass(frozen=True)
class CellResult:
    paths: int
    looks: int
    up: int
    down: int
    missed: int
    identity_violations: int


def _zero_one_arms(xc: int, nc: int, xt: int, nt: int):
    """The two arms of a mean metric whose users' values are 0 or 1."""
    return prepared_for_tests(
        [(CONTROL, nc, xc, [1.0] * xc), (TREATMENT, nt, xt, [1.0] * xt)]
    )


def run_cell(name: str, stream: int = -1) -> CellResult:
    """Every path of *name* read at every look, at the cell's stream or at
    *stream* (the floors' streams)."""
    cell = CELLS[name]
    stream = cell.stream if stream < 0 else stream
    x_c, n_c, x_t, n_t = many._cumulative_counts(
        cell, np.random.default_rng([SEED, stream])
    )
    truth = cell.p_treatment - cell.p_control
    config = {"tau_squared": STORED[name], "alpha": ALPHA}
    as_mean = name in MEAN_CELLS
    service = SequentialTestingService()
    up = down = missed = looks = violations = 0
    for i in range(PATHS):
        xc, nc = x_c[i].tolist(), n_c[i].tolist()
        xt, nt = x_t[i].tolist(), n_t[i].tolist()
        stopped = 0
        miss = False
        for k in range(cell.looks):
            if as_mean:
                analysis = service.run_mean_sequential_analysis(
                    _zero_one_arms(xc[k], nc[k], xt[k], nt[k]), config
                )
            else:
                analysis = service.run_sequential_analysis(
                    xc[k], nc[k], xt[k], nt[k], config
                )
            can_stop = analysis.msprt_result.can_stop
            interval = analysis.confidence_sequence
            # A mean measures nothing below 2 users an arm: no interval.
            lower, upper = (
                (interval.lower, interval.upper) if interval else (-math.inf, math.inf)
            )
            looks += 1
            if can_stop != (not (lower <= 0.0 <= upper)):
                violations += 1
            if can_stop and not stopped:
                stopped = 1 if lower > 0.0 else -1
            miss |= not (lower <= truth <= upper)
        up += stopped == 1
        down += stopped == -1
        missed += miss
    return CellResult(PATHS, looks, up, down, missed, violations)


@lru_cache(maxsize=None)
def result(name: str) -> CellResult:
    return run_cell(name)


def _exact(name: str, measured: CellResult) -> None:
    got = (measured.up, measured.down, measured.missed, measured.identity_violations)
    assert got == EXACT[name], f"{name}: measured {got}, pinned {EXACT[name]}"


def test_the_limits_and_the_bands():
    assert (CONVERSION_TAU_SQUARED_LIMIT, MEAN_TAU_SQUARED_LIMIT) == (0.01, 0.001)
    assert (MAX_EITHER, MAX_ONE_SIDED) == (131, 73)
    assert POWER_FLOOR == {
        "power_1to1_50_to_80_60_users": 295,
        "power_1to1_50_to_60_2k_users": 1_879,
    }


@pytest.mark.parametrize("name", [n for n in CELLS if n.startswith("aa_")])
def test_aa_experiments_at_a_large_tau_squared_stop_within_alpha(name):
    """The band first, then the exact counts, then ``can_stop`` against the
    interval at every look."""
    measured = result(name)
    assert (measured.paths, measured.looks) == (PATHS, PATHS * CELLS[name].looks)
    assert measured.up + measured.down <= MAX_EITHER, (name, measured)
    assert measured.up <= MAX_ONE_SIDED, (name, measured)
    assert measured.down <= MAX_ONE_SIDED, (name, measured)
    _exact(name, measured)
    assert measured.identity_violations == 0, (name, measured)


@pytest.mark.parametrize("name", sorted(LOWEST_OF_EIGHT_STREAMS))
def test_power_at_a_large_tau_squared_is_not_bought_by_never_stopping(name):
    measured = result(name)
    assert measured.up >= POWER_FLOOR[name], (name, measured, POWER_FLOOR[name])
    _exact(name, measured)
    assert measured.identity_violations == 0, (name, measured)


# ---------------------------------------------------------------------------
# The limit's value, at single counts (written out with exact arithmetic)
# ---------------------------------------------------------------------------


def conversion_variance(cs: int, cn: int, ts: int, tn: int) -> Fraction:
    """V of the difference in rates since #2513, exactly: the larger of the
    Agresti-Caffo and the pooled variance (pooled only above 2 users)."""
    pc, pt = Fraction(cs + 1, cn + 2), Fraction(ts + 1, tn + 2)
    agresti_caffo = pc * (1 - pc) / (cn + 2) + pt * (1 - pt) / (tn + 2)
    if cn + tn <= 2:
        return agresti_caffo
    within = Fraction(cs * (cn - cs), cn) + Fraction(ts * (tn - ts), tn)
    pooled = within / (cn + tn - 2) * (Fraction(1, cn) + Fraction(1, tn))
    return max(agresti_caffo, pooled)


def mixture_lambda(variance: Fraction, delta: Fraction, mixing: str) -> Decimal:
    """``sqrt(V / (V + m)) * exp(m * delta**2 / (2 V (V + m)))`` to 50 digits,
    for the mixing variance *m* written as a decimal string."""
    with localcontext() as ctx:
        ctx.prec = 50
        v = Decimal(variance.numerator) / Decimal(variance.denominator)
        d = Decimal(delta.numerator) / Decimal(delta.denominator)
        m = Decimal(mixing)
        return (v / (v + m)).sqrt() * (m * d * d / (2 * v * (v + m))).exp()


def conversion_lambda(counts: Tuple[int, int, int, int], tau_squared: str) -> Decimal:
    cs, cn, ts, tn = counts
    delta = Fraction(ts, tn) - Fraction(cs, cn)
    return mixture_lambda(conversion_variance(*counts), delta, tau_squared)


def _close(value: float, exact: Decimal) -> bool:
    return math.isclose(value, float(exact), rel_tol=1e-12)


#: 0 of 4 against 4 of 4: V = 5/108.  At a stored 0.03 Lambda is 54.42, a
#: stop; at the limit, 6.18.
EVERY_TREATMENT_USER = (0, 4, 4, 4)

#: Stopping states of A/A paths read after every user or two at a large
#: ``tau_squared``, with the stored value: Lambda 21.96, 22.98 and 20.49.
STOPPING_STATES = (
    ((0, 3, 1, 1), 1.0, "1"),
    ((0, 3, 2, 2), 0.1, "0.1"),
    ((4, 43, 1, 1), 1.0, "1"),
)


def _run(counts: Tuple[int, int, int, int], stored: float):
    return SequentialTestingService().run_sequential_analysis(
        *counts, {"tau_squared": stored, "alpha": ALPHA}
    )


def test_a_stored_0_03_is_analysed_at_0_01():
    """0 of 4 against 4 of 4: the stored 0.03 gives Lambda 54.42 and a stop;
    the limit gives 6.18 and ``continue``."""
    assert conversion_lambda(EVERY_TREATMENT_USER, "0.03") >= 20  # not vacuous
    analysis = _run(EVERY_TREATMENT_USER, 0.03)
    assert _close(
        analysis.msprt_result.lambda_ratio,
        conversion_lambda(EVERY_TREATMENT_USER, "0.01"),
    )
    assert round(analysis.msprt_result.lambda_ratio, 2) == 6.18
    assert analysis.msprt_result.can_stop is False
    assert analysis.recommended_action == "continue"
    interval = analysis.confidence_sequence
    assert interval.lower <= 0.0 <= interval.upper


def test_at_the_conversion_limit_the_stored_value_is_used_and_above_it_the_limit():
    exact = conversion_lambda(EVERY_TREATMENT_USER, "0.01")
    assert _close(_run(EVERY_TREATMENT_USER, 0.01).msprt_result.lambda_ratio, exact)
    just_above = _run(EVERY_TREATMENT_USER, 0.0100001).msprt_result.lambda_ratio
    assert _close(just_above, exact)
    # Not vacuous: the stored value itself gives another Lambda.
    assert not _close(
        float(conversion_lambda(EVERY_TREATMENT_USER, "0.0100001")), exact
    )


@pytest.mark.parametrize("counts, stored, written", STOPPING_STATES)
def test_the_stopping_states_of_a_large_tau_squared_continue(counts, stored, written):
    assert conversion_lambda(counts, written) >= 20  # a stop with the stored value
    analysis = _run(counts, stored)
    assert _close(analysis.msprt_result.lambda_ratio, conversion_lambda(counts, "0.01"))
    assert analysis.recommended_action == "continue"


#: A mean metric's two arms: 8 control users, two of them with a value, and 8
#: treatment users, five of them with one.
MEAN_CONTROL = (8, [4.0, 6.0])
MEAN_TREATMENT = (8, [5.0, 7.0, 9.0, 3.0, 8.0])


def mean_lambda(tau_squared: str) -> Decimal:
    """Lambda of ``MEAN_CONTROL`` against ``MEAN_TREATMENT``, written out: the
    variance pooled over both arms, ``V = s2p (1/n_c + 1/n_t)``, and the
    mixing variance ``tau_squared * s2p``."""
    (n_c, values_c), (n_t, values_t) = MEAN_CONTROL, MEAN_TREATMENT
    sums = []
    for n, values in ((n_c, values_c), (n_t, values_t)):
        total = sum(Fraction(v) for v in values)
        squares = sum(Fraction(v) ** 2 for v in values)
        sums.append((n, total, squares - total * total / n))
    within = sums[0][2] + sums[1][2]
    pooled = within / (n_c + n_t - 2)
    variance = pooled * (Fraction(1, n_c) + Fraction(1, n_t))
    delta = sums[1][1] / n_t - sums[0][1] / n_c
    with localcontext() as ctx:
        ctx.prec = 50
        mixing = Decimal(tau_squared) * (
            Decimal(pooled.numerator) / Decimal(pooled.denominator)
        )
    return mixture_lambda(variance, delta, str(mixing))


def _run_mean(stored: float):
    return SequentialTestingService().run_mean_sequential_analysis(
        prepared_for_tests(
            [
                (CONTROL, MEAN_CONTROL[0], len(MEAN_CONTROL[1]), MEAN_CONTROL[1]),
                (
                    TREATMENT,
                    MEAN_TREATMENT[0],
                    len(MEAN_TREATMENT[1]),
                    MEAN_TREATMENT[1],
                ),
            ]
        ),
        {"tau_squared": stored, "alpha": ALPHA},
    )


def test_at_the_mean_limit_the_stored_value_is_used_and_above_it_the_limit():
    exact = mean_lambda("0.001")
    assert _close(_run_mean(0.001).msprt_result.lambda_ratio, exact)
    assert _close(_run_mean(0.0010001).msprt_result.lambda_ratio, exact)
    assert _close(_run_mean(1.0).msprt_result.lambda_ratio, exact)
    # Not vacuous: the stored values themselves give other Lambdas.
    assert not _close(float(mean_lambda("0.0010001")), exact)
    assert not _close(float(mean_lambda("0.01")), exact)


# ---------------------------------------------------------------------------
# At or below the limit every answer is the stored value's
# ---------------------------------------------------------------------------

#: log of the largest finite double, where the evidence ratio is capped.
LOG_FLOAT_MAX = math.log(1.7976931348623157e308)

Answer = Tuple[float, float, bool, str, float, float]


def _evidence(lambda_ratio: float, boundary: float) -> str:
    if lambda_ratio >= boundary:
        return "strong_for_effect"
    if lambda_ratio >= boundary / 3.0:
        return "moderate_for_effect"
    if lambda_ratio <= 1.0 / boundary:
        return "strong_for_null"
    if lambda_ratio <= 3.0 / boundary:
        return "moderate_for_null"
    return "inconclusive"


def _mixture(
    delta: float, variance: float, mixing: float, alpha: float
) -> Tuple[float, float, bool, str, float]:
    """Lambda, p, can_stop, the label and the half-width at the variance and
    mixing variance given, in the service's order of operations."""
    boundary = 1.0 / alpha
    z = delta / math.sqrt(variance)
    log_lambda = 0.5 * math.log(variance / (variance + mixing)) + mixing * z**2 / (
        2.0 * (variance + mixing)
    )
    lambda_ratio = math.exp(min(log_lambda, LOG_FLOAT_MAX))
    v_plus_tau = variance + mixing
    half_width = math.sqrt(
        variance
        * v_plus_tau
        / mixing
        * (2.0 * math.log(1.0 / alpha) + math.log(v_plus_tau / variance))
    )
    return (
        lambda_ratio,
        min(1.0, 1.0 / lambda_ratio),
        lambda_ratio >= boundary,
        _evidence(lambda_ratio, boundary),
        half_width,
    )


def conversion_rule(
    cs: int, cn: int, ts: int, tn: int, tau_squared: float, alpha: float
) -> Answer:
    """The conversion analysis with the stored ``tau_squared`` applied as it
    is, as every engine before #2514 answered: written out here, not taken
    from the service (both arms have users)."""
    pc, pt = (cs + 1) / (cn + 2), (ts + 1) / (tn + 2)
    variance = pc * (1 - pc) / (cn + 2) + pt * (1 - pt) / (tn + 2)
    if cn + tn > 2:
        within = cs * (cn - cs) / cn + ts * (tn - ts) / tn
        variance = max(variance, within / (cn + tn - 2) * (1 / cn + 1 / tn))
    delta = ts / tn - cs / cn
    lam, p, stop, label, half = _mixture(delta, variance, tau_squared, alpha)
    return lam, p, stop, label, max(delta - half, -1.0), min(delta + half, 1.0)


def mean_rule(
    cs: int, cn: int, ts: int, tn: int, tau_squared: float, alpha: float
) -> Answer:
    """The mean analysis of users' 0s and 1s with the stored ``tau_squared``
    applied as it is, written out here; None-like (1, 1, False, inconclusive,
    -inf, inf) when nothing is measured."""
    nothing = (1.0, 1.0, False, "inconclusive", -math.inf, math.inf)
    if cn < 2 or tn < 2:
        return nothing
    within = 0.0
    for n, total in ((cn, float(cs)), (tn, float(ts))):
        deviations = total - total * total / n
        within += 0.0 if deviations <= 1e-12 * total else deviations
    pooled = within / (cn + tn - 2)
    variance = pooled * (1.0 / cn + 1.0 / tn)
    if variance <= 0.0:
        return nothing
    delta = ts / tn - cs / cn
    lam, p, stop, label, half = _mixture(delta, variance, tau_squared * pooled, alpha)
    return lam, p, stop, label, delta - half, delta + half


def _answer(analysis) -> Answer:
    msprt, interval = analysis.msprt_result, analysis.confidence_sequence
    lower, upper = (
        (interval.lower, interval.upper) if interval else (-math.inf, math.inf)
    )
    return (
        msprt.lambda_ratio,
        msprt.always_valid_p_value,
        msprt.can_stop,
        msprt.evidence_strength.value,
        lower,
        upper,
    )


@dataclass
class Moved:
    """How the answers above the limit differ from the stored value's."""

    sets: int = 0
    continue_to_stop: int = 0
    stop_to_continue: int = 0
    label: int = 0
    p_fell: int = 0
    p_rose: int = 0

    def add(self, new: Answer, old: Answer) -> None:
        self.sets += 1
        self.continue_to_stop += new[2] and not old[2]
        self.stop_to_continue += old[2] and not new[2]
        self.label += new[3] != old[3]
        self.p_fell += new[1] < old[1]
        self.p_rose += new[1] > old[1]

    def counts(self) -> Tuple[int, ...]:
        return (
            self.sets,
            self.continue_to_stop,
            self.stop_to_continue,
            self.label,
            self.p_fell,
            self.p_rose,
        )


#: Over ``many._random_count_sets()`` with a stored ``tau_squared`` above
#: 0.01, through ``run_sequential_analysis``: (sets, continue to stop, stop to
#: continue, evidence label changed, p fell, p rose).
CONVERSION_MOVED = (50_077, 678, 155, 13_420, 15_006, 3_459)

#: The same, for the sets with at most ``MEAN_SET_USERS`` users in each arm
#: read as a mean of 0s and 1s, above 0.001.
MEAN_MOVED = (24_129, 0, 454, 2_329, 1_934, 5_389)

#: Arms above this size are left out of the mean comparison: each user's 0
#: or 1 is a value, and the random sets reach 99,999 users an arm.
MEAN_SET_USERS = 1_000


def test_at_or_below_the_conversion_limit_every_answer_is_the_stored_values():
    """Over 100,000 random count sets: at a stored ``tau_squared`` at or
    below 0.01 every field equals the written-out answer with the stored value
    applied; above it, the answers that moved are counted; 0 is outside the
    interval exactly when ``can_stop`` is true on every set."""
    service = SequentialTestingService()
    mismatched: List[tuple] = []
    disagree: List[tuple] = []
    moved = Moved()
    below = 0
    for cs, cn, ts, tn, tau_squared, alpha in many._random_count_sets():
        new = _answer(
            service.run_sequential_analysis(
                cs, cn, ts, tn, {"tau_squared": tau_squared, "alpha": alpha}
            )
        )
        old = conversion_rule(cs, cn, ts, tn, tau_squared, alpha)
        if new[2] == (new[4] <= 0.0 <= new[5]):
            disagree.append((cs, cn, ts, tn, tau_squared, alpha))
        if tau_squared <= 0.01:
            below += 1
            if new != old:
                mismatched.append((cs, cn, ts, tn, tau_squared, alpha))
        else:
            moved.add(new, old)
    assert mismatched == [], mismatched[:3]
    assert disagree == [], disagree[:3]
    assert below + moved.sets == many.RANDOM_COUNTS and below > 40_000, below
    assert moved.counts() == CONVERSION_MOVED


def test_at_or_below_the_mean_limit_every_answer_is_the_stored_values():
    """The same for a mean metric, each user's 0 or 1 as their value, on the
    random sets with at most ``MEAN_SET_USERS`` users an arm, at the limit
    0.001."""
    service = SequentialTestingService()
    mismatched: List[tuple] = []
    disagree: List[tuple] = []
    moved = Moved()
    below = 0
    for cs, cn, ts, tn, tau_squared, alpha in many._random_count_sets():
        if cn > MEAN_SET_USERS or tn > MEAN_SET_USERS:
            continue
        new = _answer(
            service.run_mean_sequential_analysis(
                _zero_one_arms(cs, cn, ts, tn),
                {"tau_squared": tau_squared, "alpha": alpha},
            )
        )
        old = mean_rule(cs, cn, ts, tn, tau_squared, alpha)
        if new[2] == (new[4] <= 0.0 <= new[5]):
            disagree.append((cs, cn, ts, tn, tau_squared, alpha))
        if tau_squared <= 0.001:
            below += 1
            if new != old:
                mismatched.append((cs, cn, ts, tn, tau_squared, alpha))
        else:
            moved.add(new, old)
    assert mismatched == [], mismatched[:3]
    assert disagree == [], disagree[:3]
    assert below > 5_000, below
    assert moved.counts() == MEAN_MOVED


# ---------------------------------------------------------------------------
# A mean metric's notice, through the route
# ---------------------------------------------------------------------------


def _mean_route(monkeypatch, config):
    session = harness.ViewsSession(harness.experiment())
    session.experiment.metric_definitions[0].metric_type = MetricType.REVENUE
    session.experiment.sequential_testing_config = config
    harness.install(session, monkeypatch)
    response = results_module._compute_sequential_response(
        session.experiment, session, alpha=None
    )
    assert session.unexpected == [], session.unexpected
    return response


def test_a_mean_metrics_notice_names_the_stored_and_the_analysed_value(monkeypatch):
    above = _mean_route(monkeypatch, {"tau_squared": 0.01})
    assert above.analysis == "mean"
    assert (
        "The stored mixing parameter (tau²) is 0.01; the analysis used 0.001, "
        "the most it applies to this metric." in above.analysis_notice
    )
    at_limit = _mean_route(monkeypatch, {"tau_squared": 0.001})
    assert "mixing parameter" not in at_limit.analysis_notice
    # The stored value is analysed at the limit: the same answer as at 0.001.
    assert above.msprt_result == at_limit.msprt_result
