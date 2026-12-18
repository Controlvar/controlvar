"""The sequential early-stop advice keeps its error rate at an uneven split
read often (#2513).

``GET /results/{id}/sequential`` (and the ``sequential_testing`` block of the
results) says when a conversion experiment can stop early: ``can_stop`` and
``recommended_action``, from the mSPRT, with the confidence sequence that
inverts it.  Both use ``SequentialTestingService.difference_variance``.  From
#854 to #2513 that was the Agresti-Caffo variance alone, which falls with the
small arm's rate: read 1,344 times (every 15 minutes for two weeks) at a 9:1
split, A/A experiments were told they could stop far more often than alpha
allows, almost always for the smaller arm when it ran low.  Read 20 times
(``test_sequential_unequal_arms.py``) the same rule is within alpha, which is
why the shipped tests could not see it.  Since #2513 V is the larger of the
Agresti-Caffo and the pooled variance.

Each cell simulates 2,000 experiments, each read at every look through the
service itself (``compute_msprt`` and ``compute_always_valid_ci``).  The
experiment's users arrive evenly over the looks (``users * k // looks`` by
look k); each new user joins the small arm with probability
``small_share`` and converts with its arm's rate.  A path stops the first time
``can_stop`` is true, "up" when the interval is above 0 (the treatment
higher) and "down" when below; a path misses when, at any look, its interval
leaves out the true difference.

The bands, from Binomial(2,000, .), as ``test_sequential_means_battery.py``
draws them:

* A/A: at most 131 paths stop (the 99.9% point at alpha 0.05), and at most 73
  in either direction (the 99.9% point at 0.025);
* with an effect: at most 131 paths miss the true difference;
* power at a 50/50 split: at least 99.5% of the paths the Agresti-Caffo rule
  stopped at the same seed.  Every stop under the larger variance is one
  Agresti-Caffo alone also made (V only grows, and the half-width rises with
  V: ``test_the_larger_variance_only_removes_stops``), so the paths that ever
  stop under Agresti-Caffo alone are a ceiling, and these cells are where the
  plan expects no loss;
* power at 9:1 with the small arm worse (10% against 8%): at least 99.5% of
  the larger variance's own count at this seed, 1,093 of 1,098.  That count is
  below the shipped one: part of what Agresti-Caffo alone found there was its
  over-eager stops when the small arm read low.

Measured at this module's seed, Agresti-Caffo alone planted in
``difference_variance`` against the larger of the two (tau^2 0.001, alpha
0.05):

==============================  ==================  ==================
cell                            Agresti-Caffo       the larger (#2513)
==============================  ==================  ==================
A/A 9:1, small treatment        7 up / 112 down     7 up / 15 down
A/A 9:1, small control          135 up / 14 down    14 up / 14 down
A/A 50/50                       32 up / 26 down     31 up / 26 down
10% to 11.5%, 50/50             1,440 up, 55 miss   1,439 up, 53 miss
10% to 11%, 50/50               686 up, 58 miss     686 up, 58 miss
1% to 3%, 50/50, 20 looks       1,882 up, 24 miss   1,882 up, 24 miss
10% to 8%, 9:1, small worse     1,406 down,         1,098 down,
                                130 miss            15 miss
==============================  ==================  ==================

The cells hold ``tau_squared`` at its default, 0.001.  Every cell measured for
#2513 stayed within the bands up to 0.03, but a band at 2,000 paths cannot
tell an error rate a little over 5% from 5%.  At a large ``tau_squared``, with
a small arm or few users between reads, neither rule holds alpha, so the
analysis applies at most 0.01 of a conversion metric's stored value (#2514,
``test_sequential_large_tau.py``).

The draws come from one ``numpy`` Generator per cell with a committed seed and
stream, so every count is the same on every run.  Each test asserts its band
before its exact counts: a change in numpy's random stream (NEP 19 promises
none across versions, so a numpy bump means re-pinning) or in floating point
on another platform reads as an exact mismatch with the band holding, and a
change in the method as the band failing.  Re-pin the exact counts, never the
bands: moving a band is a change to the plan, not a fix.  The exact counts
were measured on macOS arm64 with numpy 1.26.4.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache
from typing import Dict, Tuple

import numpy as np
import pytest
from scipy.stats import binom

from backend.app.services.sequential_testing_service import SequentialTestingService

pytestmark = [pytest.mark.unit, pytest.mark.regression]

SEED = 2513
PATHS = 2_000
ALPHA = 0.05
TAU_SQUARED = 0.001

#: At most this many of 2,000 A/A paths stop, and miss the truth.
MAX_EITHER = int(binom.ppf(0.999, PATHS, ALPHA))
#: At most this many A/A paths stop in one direction.
MAX_ONE_SIDED = int(binom.ppf(0.999, PATHS, ALPHA / 2))


@dataclass(frozen=True)
class Cell:
    """One simulated design.  ``stream`` is the cell's own random stream, so
    adding or reordering cells never changes another's draws."""

    stream: int
    users: int
    looks: int
    small_share: float
    p_control: float
    p_treatment: float
    small_arm: str  # "treatment" or "control"


CELLS: Dict[str, Cell] = {
    "aa_9to1_small_treatment": Cell(0, 20_000, 1_344, 0.1, 0.10, 0.10, "treatment"),
    "aa_9to1_small_control": Cell(1, 20_000, 1_344, 0.1, 0.10, 0.10, "control"),
    "aa_1to1": Cell(2, 20_000, 1_344, 0.5, 0.10, 0.10, "treatment"),
    "power_1to1_10_to_11_5": Cell(3, 20_000, 1_344, 0.5, 0.10, 0.115, "treatment"),
    "power_1to1_10_to_11": Cell(4, 20_000, 1_344, 0.5, 0.10, 0.11, "treatment"),
    "power_1to1_1_to_3_20_looks": Cell(5, 4_000, 20, 0.5, 0.01, 0.03, "treatment"),
    "power_9to1_10_to_8_small_worse": Cell(
        6, 20_000, 1_344, 0.1, 0.10, 0.08, "treatment"
    ),
}

#: (up, down, missed, looks where can_stop and the interval disagree), as
#: measured at ``SEED``.
EXACT: Dict[str, Tuple[int, int, int, int]] = {
    "aa_9to1_small_treatment": (7, 15, 22, 0),
    "aa_9to1_small_control": (14, 14, 28, 0),
    "aa_1to1": (31, 26, 57, 0),
    "power_1to1_10_to_11_5": (1_439, 1, 53, 0),
    "power_1to1_10_to_11": (686, 4, 58, 0),
    "power_1to1_1_to_3_20_looks": (1_882, 0, 24, 0),
    "power_9to1_10_to_8_small_worse": (0, 1_098, 15, 0),
}

#: Paths that stopped up under Agresti-Caffo alone, at ``SEED``: the ceiling
#: of the larger variance's count.  These are measurements, not bands: re-measure
#: them only with Agresti-Caffo planted in ``difference_variance`` (after a numpy
#: bump, say), and never edit them to make a test pass.
SHIPPED_UP_AT_50_50 = {
    "power_1to1_10_to_11_5": 1_440,
    "power_1to1_10_to_11": 686,
    "power_1to1_1_to_3_20_looks": 1_882,
}
#: The share of a measured power count that must remain: a band, frozen like
#: the A/A bands (a change to it is a change to the plan, not a fix).
KEPT_SHARE = 0.995

#: 10% against 8% at 9:1, the small arm worse: at least 99.5% of the larger
#: variance's own count at ``SEED`` (1,098, pinned in ``EXACT``), rounded up:
#: ceil(0.995 * 1,098) = 1,093.  A band, frozen with ``KEPT_SHARE``; a
#: re-pinned exact count does not move it.  Agresti-Caffo alone stopped 1,406
#: of these paths.
SMALL_ARM_WORSE_FLOOR = 1_093

#: Paths that stopped down (the small arm lower) under Agresti-Caffo alone, at
#: ``SEED``, in the two 9:1 cells docs/api/stability.md quotes for #2513
#: (``test_docs_sequential_stability_row.py`` holds the row to them).
#: Measurements like ``SHIPPED_UP_AT_50_50``: re-measure them only with
#: Agresti-Caffo planted in ``difference_variance``, and never edit them to
#: make a test pass.
SHIPPED_DOWN_AT_9_TO_1 = {
    "aa_9to1_small_treatment": 112,
    "power_9to1_10_to_8_small_worse": 1_406,
}


@dataclass(frozen=True)
class CellResult:
    paths: int
    looks: int
    up: int
    down: int
    missed: int
    identity_violations: int


def _cumulative_counts(
    cell: Cell, rng: np.random.Generator
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Each path's (control conversions, control users, treatment
    conversions, treatment users) at each look, cumulatively."""
    arrived = cell.users * np.arange(cell.looks + 1) // cell.looks
    new_users = np.broadcast_to(np.diff(arrived), (PATHS, cell.looks))
    small = rng.binomial(new_users, cell.small_share)
    large = new_users - small
    if cell.small_arm == "treatment":
        users_t, users_c = small, large
    else:
        users_c, users_t = small, large
    conversions_c = rng.binomial(users_c, cell.p_control)
    conversions_t = rng.binomial(users_t, cell.p_treatment)
    return (
        np.cumsum(conversions_c, axis=1),
        np.cumsum(users_c, axis=1),
        np.cumsum(conversions_t, axis=1),
        np.cumsum(users_t, axis=1),
    )


def cumulative_counts(name: str) -> Tuple[np.ndarray, ...]:
    cell = CELLS[name]
    return _cumulative_counts(cell, np.random.default_rng([SEED, cell.stream]))


def run_cell(name: str) -> CellResult:
    cell = CELLS[name]
    x_c, n_c, x_t, n_t = cumulative_counts(name)
    truth = cell.p_treatment - cell.p_control
    service = SequentialTestingService()
    up = down = missed = looks = violations = 0
    for i in range(PATHS):
        xc, nc = x_c[i].tolist(), n_c[i].tolist()
        xt, nt = x_t[i].tolist(), n_t[i].tolist()
        stopped = 0
        miss = False
        for k in range(cell.looks):
            msprt = service.compute_msprt(
                xc[k], nc[k], xt[k], nt[k], tau_squared=TAU_SQUARED, alpha=ALPHA
            )
            cs = service.compute_always_valid_ci(
                xc[k], nc[k], xt[k], nt[k], alpha=ALPHA, tau_squared=TAU_SQUARED
            )
            looks += 1
            if msprt.can_stop != (not (cs.lower <= 0.0 <= cs.upper)):
                violations += 1
            if msprt.can_stop and not stopped:
                stopped = 1 if cs.lower > 0.0 else -1
            miss |= not (cs.lower <= truth <= cs.upper)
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


def test_the_bands_are_the_binomial_quantiles():
    assert (MAX_EITHER, MAX_ONE_SIDED) == (131, 73)


@pytest.mark.parametrize("name", sorted(CELLS))
def test_every_path_is_read_at_every_look(name):
    """Every look is read, and ``can_stop`` is true exactly when 0 is outside
    the interval, at every one of them."""
    measured = result(name)
    assert (measured.paths, measured.looks) == (PATHS, PATHS * CELLS[name].looks)
    assert measured.identity_violations == 0, name


@pytest.mark.parametrize("name", [n for n in CELLS if n.startswith("aa_")])
def test_aa_experiments_stop_within_alpha_in_each_direction(name):
    measured = result(name)
    assert measured.up + measured.down <= MAX_EITHER, (name, measured)
    assert measured.up <= MAX_ONE_SIDED, (name, measured)
    assert measured.down <= MAX_ONE_SIDED, (name, measured)
    _exact(name, measured)


@pytest.mark.parametrize("name", [n for n in CELLS if n.startswith("power_")])
def test_the_interval_holds_the_true_difference(name):
    measured = result(name)
    assert measured.missed <= MAX_EITHER, (name, measured)
    _exact(name, measured)


@pytest.mark.parametrize("name", sorted(SHIPPED_UP_AT_50_50))
def test_power_at_an_even_split_is_kept(name):
    measured = result(name)
    floor = math.ceil(KEPT_SHARE * SHIPPED_UP_AT_50_50[name])
    assert measured.up >= floor, (name, measured.up, floor)
    _exact(name, measured)


def test_power_at_nine_to_one_when_the_small_arm_is_worse():
    name = "power_9to1_10_to_8_small_worse"
    measured = result(name)
    assert measured.down >= SMALL_ARM_WORSE_FLOOR, (name, measured.down)
    _exact(name, measured)


# ---------------------------------------------------------------------------
# The larger variance only removes stops
# ---------------------------------------------------------------------------

#: Random count sets: each arm 1 to 99,999 users (log-uniform), a control rate
#: anywhere in [0, 1] and a treatment rate near it, every tau^2 and alpha below.
RANDOM_COUNTS = 100_000
RANDOM_TAU_SQUAREDS = (1e-4, 1e-3, 1e-2, 0.03, 0.1, 1.0)
RANDOM_ALPHAS = (0.01, 0.05, 0.1, 0.2)


def _agresti_caffo(cs: int, cn: int, ts: int, tn: int) -> float:
    """The variance of the difference before #2513, written out here."""
    pc = (cs + 1) / (cn + 2)
    pt = (ts + 1) / (tn + 2)
    return pc * (1 - pc) / (cn + 2) + pt * (1 - pt) / (tn + 2)


def _random_count_sets():
    rng = np.random.default_rng([SEED, 100])
    size = RANDOM_COUNTS
    users_c = np.floor(10 ** rng.uniform(0, 5, size)).astype(np.int64)
    users_t = np.floor(10 ** rng.uniform(0, 5, size)).astype(np.int64)
    rate_c = rng.uniform(0, 1, size)
    rate_t = np.clip(rate_c + rng.normal(0, 0.05, size), 0, 1)
    conversions_c = rng.binomial(users_c, rate_c)
    conversions_t = rng.binomial(users_t, rate_t)
    tau_squared = rng.choice(RANDOM_TAU_SQUAREDS, size)
    alpha = rng.choice(RANDOM_ALPHAS, size)
    return list(
        zip(
            conversions_c.tolist(),
            users_c.tolist(),
            conversions_t.tolist(),
            users_t.tolist(),
            tau_squared.tolist(),
            alpha.tolist(),
        )
    )


def test_the_larger_variance_only_removes_stops(monkeypatch):
    """Over 100,000 random count sets, against Agresti-Caffo alone (#2513):

    * V is never below Agresti-Caffo's;
    * every ``can_stop`` is one Agresti-Caffo alone also gave (the half-width
      rises with V, and 0 is outside the interval exactly when ``can_stop``);
    * the always-valid p-value never falls: Lambda rises with V only where it
      is below 1, and there p is 1;
    * 0 is outside the interval exactly when ``can_stop`` is true.
    """
    service = SequentialTestingService()
    sets = _random_count_sets()
    new = []
    for cs, cn, ts, tn, tau_squared, alpha in sets:
        msprt = service.compute_msprt(
            cs, cn, ts, tn, tau_squared=tau_squared, alpha=alpha
        )
        interval = service.compute_always_valid_ci(
            cs, cn, ts, tn, alpha=alpha, tau_squared=tau_squared
        )
        new.append(
            (
                service.difference_variance(cs, cn, ts, tn),
                msprt.can_stop,
                msprt.always_valid_p_value,
                interval.lower <= 0.0 <= interval.upper,
            )
        )
    monkeypatch.setattr(
        SequentialTestingService, "difference_variance", staticmethod(_agresti_caffo)
    )
    old = [
        service.compute_msprt(cs, cn, ts, tn, tau_squared=tau_squared, alpha=alpha)
        for cs, cn, ts, tn, tau_squared, alpha in sets
    ]
    monkeypatch.undo()

    below, new_stops, fell, disagree = [], [], [], []
    turned = 0
    for counts, (variance, can_stop, p_value, holds_zero), before in zip(
        sets, new, old
    ):
        if variance < _agresti_caffo(*counts[:4]):
            below.append(counts)
        if can_stop and not before.can_stop:
            new_stops.append(counts)
        if p_value < before.always_valid_p_value:
            fell.append(counts)
        if can_stop == holds_zero:
            disagree.append(counts)
        turned += before.can_stop and not can_stop
    assert below == [], below[:3]
    assert new_stops == [], new_stops[:3]
    assert fell == [], fell[:3]
    assert disagree == [], disagree[:3]
    # Not vacuous: many sets stop under either rule, and some stops turned to
    # continue.
    stops = sum(before.can_stop for before in old)
    assert stops > 10_000 and turned > 100, (stops, turned)
