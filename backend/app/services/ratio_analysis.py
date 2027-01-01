"""
A ratio metric's statistics (#2599): the total of one event's count or value
over the total of another's, per arm.

A ratio metric has a numerator and a denominator (``metric_definition``),
each a count of a user's events or the total of their values. For an arm of
``n`` assigned users with numerator totals ``x_i`` and denominator totals
``y_i`` (0 for a user with none of either; a user with no denominator event
stays one of the ``n``), the arm's ratio is ``R = sum(x) / sum(y)``: the
ratio of the totals, never the mean of each user's own ratio. With
``sum(y) = 0`` the arm's ratio is not computed.

**The interval** is the per-arm delta-method interval. Each user's
linearised value is ``(x_i - R * y_i) / ybar`` with ``ybar = sum(y) / n``,
and the arm's standard error is ``se = sqrt(sum((x_i - R * y_i)**2) / ((n -
1) * n * ybar**2))``: the sample variance of the linearised values with ddof
1 over ``n``. The arm's interval is ``R +/- z * se`` and the difference's
``R_t - R_c +/- z * sqrt(se_t**2 + se_c**2)``, ``z`` the normal critical
value at the response's level; the relative change's interval is MOVER-R on
the two arms' intervals (``sufficient_stats_analysis.relative_change_interval``),
so it contains 0 exactly when the difference's does.

**The p-value** is a permutation test of the studentized difference ``T =
(R_t - R_c) / sqrt(se_t**2 + se_c**2)``, as a mean's is of Welch's t (#2041,
``permutation_test.py``): the users of the two arms are reassigned at random
``B`` times, each arm keeping its size and each user keeping their own
``(x_i, y_i)``, ``T`` is computed for every reassignment, and the p-value is
twice the smaller tail, counting the observed assignment. ``is_significant``
follows it, not the interval: at an uneven split the analytic delta-method
p-value names a variant that is no better far more often than alpha allows
(``test_ratio_false_winners.py``).

The permutation procedure is a contract, as the mean's is, and a change to
any step changes p-values and bumps ``ENGINE_VERSION``:

1. **Listed pairs.** A user's total on a side counts as 0 when ``|v| <= 1e-9
   * max(1, M)``, ``M`` the largest ``|v|`` of that side over both arms
   (``permutation_test.ZERO_TOLERANCE``). A user is listed when either total
   is not 0; every other user is ``(0, 0)`` and adds nothing to any sum.
2. **Seed.** ``derive_test_seed(f"perm-ratio|{metric_id}|{control_id}|"
   f"{treatment_id}|{n_c}|{n_t}|{K_c}|{K_t}|{B}")`` with each id canonical
   (``permutation_test.canonical_id``), then ``numpy.random.default_rng``.
3. **Draws.** The listed pairs of both arms, pooled and sorted by ``x`` then
   ``y`` (``numpy.lexsort``). The smaller arm by ``n`` is the treatment when
   ``n_t <= n_c``. ``m = rng.hypergeometric(n_small, n_large, K, size=B)``,
   then for ``b = 0 .. B - 1`` ``rng.choice(K, size=int(m[b]),
   replace=False, shuffle=False)``: the listed pairs in the smaller arm.
4. **Statistic.** ``T`` and every ``T*`` from each arm's sums ``(n, sum x,
   sum y, sum x**2, sum y**2, sum x*y)`` by one function
   (``_studentized``): ``sum((x - R y)**2)`` is ``sxx - 2 R sxy + R**2
   syy``, 0 when within ``1e-12`` of ``sxx + R**2 syy``. An arm whose
   ``sum y`` is 0 has no ratio, and the statistic is 0 (no difference); a
   standard error of 0 gives ``+inf`` or ``-inf`` by the sign of the
   difference, or 0.
5. **p-value.** A ``T*`` within ``1e-9 * max(1, |T|)`` of ``T`` is a tie and
   counts in both tails: ``p = min(1, 2 * min(1 + #{T* >= T}, 1 + #{T* <=
   T}) / (B + 1))``.
6. **B** is ``permutation_test.permutations_for(k, alpha)`` with ``k`` the
   treatments compared.

Pure: numpy and math only, no database. The per-user totals are read by
``ratio_arms.prepare_ratio_arms``; ``ratio_metric_result`` takes only what
it returns.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, List, NamedTuple, Optional, Sequence, Tuple

import numpy as np

from backend.app.core.stats_engine import derive_test_seed
from backend.app.services.permutation_test import (
    TIE_TOLERANCE,
    ZERO_TOLERANCE,
    canonical_id,
    permutations_for,
)
from backend.app.services.sufficient_stats_analysis import (
    DIFFERENCE_FIELDS,
    ArmLimits,
    adjusted_p_values,
    metric_lower_is_better,
    relative_change_interval,
    two_sided_z,
)

#: ``analysis`` of a ratio's result, and the test behind its p-value.
RATIO_ANALYSIS = "ratio"
PERMUTATION_RATIO_TEST = "permutation_ratio_test"

#: ``sum((x - R y)**2)`` within this share of ``sxx + R**2 syy`` of 0 is 0:
#: an arm whose every user has ``x = R y`` has no spread, not a rounding
#: residue of one.
RESIDUAL_ROUNDING = 1e-12


class RatioArmSums(NamedTuple):
    """An arm's sums: its users and, over them, ``sum x``, ``sum y``, ``sum
    x**2``, ``sum y**2`` and ``sum x*y``. Every statistic of a ratio reads
    these (``ratio_arm_sums``)."""

    n: int
    sx: float
    sy: float
    sxx: float
    syy: float
    sxy: float


def ratio_arm_sums(n: int, x: Sequence[float], y: Sequence[float]) -> RatioArmSums:
    """The sums of an arm of ``n`` users whose listed users have the
    numerator totals ``x`` and the denominator totals ``y`` (every other
    user is ``(0, 0)``), each by ``math.fsum``."""
    xs = [float(v) for v in x]
    ys = [float(v) for v in y]
    return RatioArmSums(
        int(n),
        math.fsum(xs),
        math.fsum(ys),
        math.fsum(v * v for v in xs),
        math.fsum(v * v for v in ys),
        math.fsum(a * b for a, b in zip(xs, ys)),
    )


def residual_squares(sums: RatioArmSums, ratio: float) -> float:
    """``sum((x - R y)**2)`` over the arm's users at ``R = ratio``: ``sxx -
    2 R sxy + R**2 syy``, never below 0, and 0 within ``RESIDUAL_ROUNDING``
    of its scale."""
    scale = sums.sxx + ratio * ratio * sums.syy
    value = sums.sxx - 2.0 * ratio * sums.sxy + ratio * ratio * sums.syy
    if value <= RESIDUAL_ROUNDING * scale:
        return 0.0
    return value


class RatioEstimate(NamedTuple):
    """An arm's ratio and its delta-method standard error: ``ratio`` None
    when ``sum y`` is 0; ``se`` None then, and with fewer than 2 users."""

    n: int
    numerator_total: float
    denominator_total: float
    ratio: Optional[float]
    se: Optional[float]


def ratio_estimate(sums: RatioArmSums) -> RatioEstimate:
    """The arm's ratio ``sum x / sum y`` and its per-arm delta-method
    standard error, ``sqrt(sum((x - R y)**2) / ((n - 1) * n * ybar**2))``
    with ``ybar = sum y / n`` (the module's docstring)."""
    n, sx, sy = sums.n, sums.sx, sums.sy
    if sy == 0.0:
        return RatioEstimate(n, sx, sy, None, None)
    ratio = sx / sy
    if n < 2:
        return RatioEstimate(n, sx, sy, ratio, None)
    ybar = sy / n
    variance = residual_squares(sums, ratio) / ((n - 1) * n * ybar * ybar)
    return RatioEstimate(n, sx, sy, ratio, math.sqrt(variance))


def _limits(estimate: RatioEstimate, z: float) -> ArmLimits:
    margin = z * estimate.se
    return ArmLimits(estimate.ratio, estimate.ratio - margin, estimate.ratio + margin)


def ratio_difference(
    treatment: RatioEstimate, control: RatioEstimate, z: float
) -> Dict[str, Any]:
    """A treatment's difference from the control (``DIFFERENCE_FIELDS``),
    each None when either arm has no standard error: ``absolute_difference``
    ``R_t - R_c``, its interval ``+/- z * sqrt(se_t**2 + se_c**2)``, and the
    relative change's interval, MOVER-R on the arms' ``R +/- z * se``. The
    incremental impact is None: a difference of ratios times the users is no
    total of anything."""
    out: Dict[str, Any] = dict.fromkeys(DIFFERENCE_FIELDS)
    if treatment.se is None or control.se is None:
        return out
    difference = treatment.ratio - control.ratio
    half = z * math.sqrt(treatment.se**2 + control.se**2)
    out["absolute_difference"] = difference
    out["absolute_difference_ci"] = (difference - half, difference + half)
    if control.ratio != 0.0:
        out["relative_improvement_pct_ci"] = relative_change_interval(
            _limits(treatment, z), _limits(control, z)
        )
    return out


# ---------------------------------------------------------------------------
# The permutation p-value
# ---------------------------------------------------------------------------


def listed_pairs(
    arms: Sequence[Tuple[Sequence[float], Sequence[float]]],
) -> List[Tuple[np.ndarray, np.ndarray]]:
    """Each arm's listed pairs (step 1), as two float64 arrays: the users
    whose numerator or denominator total does not count as 0, with a total
    that counts as 0 set to 0."""
    xs = [np.asarray(x, dtype=np.float64).reshape(-1) for x, _ in arms]
    ys = [np.asarray(y, dtype=np.float64).reshape(-1) for _, y in arms]
    largest_x = max((float(np.max(np.abs(a))) for a in xs if a.size), default=0.0)
    largest_y = max((float(np.max(np.abs(a))) for a in ys if a.size), default=0.0)
    tol_x = ZERO_TOLERANCE * max(1.0, largest_x)
    tol_y = ZERO_TOLERANCE * max(1.0, largest_y)
    out = []
    for x, y in zip(xs, ys):
        x = np.where(np.abs(x) > tol_x, x, 0.0)
        y = np.where(np.abs(y) > tol_y, y, 0.0)
        keep = (x != 0.0) | (y != 0.0)
        out.append((x[keep], y[keep]))
    return out


def ratio_comparison_seed(
    metric_id: Any,
    control_id: Any,
    treatment_id: Any,
    n_control: int,
    n_treatment: int,
    listed_control: int,
    listed_treatment: int,
    permutations: int,
) -> int:
    """The seed of one treatment's comparison with the control (step 2).

    Raises:
        ComparisonIdentityError: an id is missing or not a UUID.
    """
    key = (
        f"perm-ratio|{canonical_id(metric_id, 'metric')}"
        f"|{canonical_id(control_id, 'control variant')}"
        f"|{canonical_id(treatment_id, 'treatment variant')}"
        f"|{int(n_control)}|{int(n_treatment)}"
        f"|{int(listed_control)}|{int(listed_treatment)}|{int(permutations)}"
    )
    return derive_test_seed(key)


def _features(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Each listed pair's contribution to the sums: ``(x, y, x**2, y**2,
    x*y)``, shape ``[K, 5]``."""
    return np.column_stack((x, y, x * x, y * y, x * y))


def _studentized(
    sums_t: np.ndarray, n_t: int, sums_c: np.ndarray, n_c: int
) -> np.ndarray:
    """``T`` from each arm's sums (step 4), elementwise over the rows of two
    ``[B, 5]`` arrays of ``(sum x, sum y, sum x**2, sum y**2, sum x*y)``."""
    sums_t = np.atleast_2d(np.asarray(sums_t, dtype=np.float64))
    sums_c = np.atleast_2d(np.asarray(sums_c, dtype=np.float64))
    with np.errstate(divide="ignore", invalid="ignore"):
        variances = []
        ratios = []
        defined = np.ones(sums_t.shape[0], dtype=bool)
        for sums, n in ((sums_t, n_t), (sums_c, n_c)):
            sx, sy, sxx, syy, sxy = (sums[:, i] for i in range(5))
            has = sy != 0.0
            ratio = np.where(has, sx / np.where(has, sy, 1.0), 0.0)
            scale = sxx + ratio * ratio * syy
            residual = sxx - 2.0 * ratio * sxy + ratio * ratio * syy
            residual = np.where(residual <= RESIDUAL_ROUNDING * scale, 0.0, residual)
            safe_sy = np.where(has, sy, 1.0)
            variance = residual * n / ((n - 1) * safe_sy * safe_sy)
            variances.append(variance)
            ratios.append(ratio)
            defined &= has
        d = ratios[0] - ratios[1]
        se = np.sqrt(variances[0] + variances[1])
        t = d / se
    zero_se = np.where(d > 0.0, np.inf, np.where(d < 0.0, -np.inf, 0.0))
    t = np.where(se > 0.0, t, zero_se)
    return np.where(defined, t, 0.0)


def ratio_permutation_p_value(
    control: Tuple[int, np.ndarray, np.ndarray],
    treatment: Tuple[int, np.ndarray, np.ndarray],
    *,
    seed: int,
    permutations: int,
) -> float:
    """The equal-tailed permutation p-value of ``T`` (steps 3 to 5).

    Each arm is ``(n, x, y)``: its users and its listed pairs
    (``listed_pairs``); every other user is ``(0, 0)``.

    Raises:
        ValueError: an arm has fewer than 2 users or more listed pairs than
            users, a total is not finite, or ``permutations`` is not a
            positive integer.
    """
    n_c, xc, yc = control
    n_t, xt, yt = treatment
    for n in (n_c, n_t, permutations):
        if isinstance(n, bool) or not isinstance(n, (int, np.integer)):
            raise ValueError(f"expected an integer, got {n!r}")
    n_c, n_t, b_count = int(n_c), int(n_t), int(permutations)
    if n_c < 2 or n_t < 2:
        raise ValueError("each arm needs at least 2 users")
    if b_count < 1:
        raise ValueError("permutations must be at least 1")
    xc, yc = np.asarray(xc, dtype=np.float64), np.asarray(yc, dtype=np.float64)
    xt, yt = np.asarray(xt, dtype=np.float64), np.asarray(yt, dtype=np.float64)
    if xc.size > n_c or xt.size > n_t:
        raise ValueError("an arm has more listed pairs than users")
    if not all(np.all(np.isfinite(a)) for a in (xc, yc, xt, yt)):
        raise ValueError("a total is not finite")

    x = np.concatenate([xc, xt])
    y = np.concatenate([yc, yt])
    order = np.lexsort((y, x))
    pooled = _features(x[order], y[order])
    listed = int(pooled.shape[0])
    total = pooled.sum(axis=0)

    small_is_treatment = n_t <= n_c
    n_small, n_large = (n_t, n_c) if small_is_treatment else (n_c, n_t)
    observed_small = _features(xt, yt) if small_is_treatment else _features(xc, yc)

    def statistic(small: np.ndarray) -> np.ndarray:
        large = total - small
        if small_is_treatment:
            return _studentized(small, n_small, large, n_large)
        return _studentized(large, n_large, small, n_small)

    observed = float(statistic(observed_small.sum(axis=0)[None, :])[0])

    rng = np.random.default_rng(int(seed))
    m_draws = rng.hypergeometric(n_small, n_large, listed, size=b_count)
    sums = np.empty((b_count, 5), dtype=np.float64)
    for b in range(b_count):
        chosen = rng.choice(listed, size=int(m_draws[b]), replace=False, shuffle=False)
        sums[b] = pooled[chosen].sum(axis=0)
    permuted = statistic(sums)

    if math.isfinite(observed):
        tolerance = TIE_TOLERANCE * max(1.0, abs(observed))
        tie = (permuted == observed) | (np.abs(permuted - observed) <= tolerance)
    else:
        tie = permuted == observed
    at_least = int(np.count_nonzero((permuted > observed) | tie))
    at_most = int(np.count_nonzero((permuted < observed) | tie))
    return min(1.0, 2.0 * min(1 + at_least, 1 + at_most) / (b_count + 1))


# ---------------------------------------------------------------------------
# The result
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RatioArm:
    """One arm of a ratio metric: its variant, its assigned users ``n``, the
    users who sent the numerator's event (``converted``), and its listed
    users' numerator and denominator totals (``x``, ``y``, one each, in the
    same order); every other user of the ``n`` is ``(0, 0)``."""

    variant: Any
    n: int
    converted: int
    x: Tuple[float, ...]
    y: Tuple[float, ...]


@dataclass(frozen=True)
class PreparedRatioArms:
    """Each arm of a ratio metric, as ``ratio_arms.prepare_ratio_arms`` reads
    them (``ratio_arms_for_tests`` builds one from values in hand)."""

    arms: Tuple[RatioArm, ...]


def ratio_arms_for_tests(
    rows: Sequence[Tuple[Any, int, int, Sequence[float], Sequence[float]]],
) -> PreparedRatioArms:
    """``PreparedRatioArms`` from ``(variant, n, converted, x, y)`` rows in
    hand: for the statistics' tests, never for a results path, which reads
    its totals with ``ratio_arms.prepare_ratio_arms``."""
    return PreparedRatioArms(
        tuple(
            RatioArm(variant, int(n), int(converted), tuple(x), tuple(y))
            for variant, n, converted, x, y in rows
        )
    )


def arm_sums(arm: RatioArm) -> RatioArmSums:
    """``ratio_arm_sums`` of one prepared arm: its users are at least its
    listed users."""
    return ratio_arm_sums(max(arm.n, len(arm.x)), arm.x, arm.y)


def _entry(arm: RatioArm, estimate: RatioEstimate, z: float) -> Dict[str, Any]:
    """An arm's ratio, spread and interval, with no comparison."""
    ratio = estimate.ratio if estimate.ratio is not None else 0.0
    std_dev = None
    interval = (ratio, ratio)
    if estimate.se is not None:
        std_dev = estimate.se * math.sqrt(estimate.n)
        interval = (ratio - z * estimate.se, ratio + z * estimate.se)
    return {
        "variant_id": str(arm.variant.id),
        "variant_name": arm.variant.name,
        "is_control": arm.variant.is_control,
        "sample_size": estimate.n,
        "conversions": arm.converted,
        "mean": ratio,
        "std_dev": std_dev,
        "confidence_interval": interval,
        "p_value": None,
        "adjusted_p_value": None,
        "is_significant": False,
        "effect_size": None,
        "effect_size_label": None,
        "relative_improvement_pct": None,
        "power": None,
        "statistical_test_used": None,
        **dict.fromkeys(DIFFERENCE_FIELDS),
        "numerator_total": estimate.numerator_total,
        "denominator_total": estimate.denominator_total,
    }


def ratio_metric_result(
    prepared: PreparedRatioArms,
    alpha: float,
    correction_method: str,
    *,
    metric: Any,
) -> Dict[str, Any]:
    """One ratio metric's result (``schemas.results.MetricResult``'s shape,
    ``analysis`` ``"ratio"``), from the arms ``prepare_ratio_arms`` read.

    Per variant: ``sample_size`` its assigned users, ``conversions`` those
    who sent the numerator's event, ``numerator_total`` and
    ``denominator_total`` the arm's totals, ``mean`` their ratio (0.0 when
    the denominator's total is 0, which computes nothing else), ``std_dev``
    the standard deviation of the linearised values (``se * sqrt(n)``), and
    the interval ``R +/- z * se``. Per treatment compared (both arms with a
    standard error): the permutation p-value (``ratio_permutation_p_value``,
    ``statistical_test_used`` ``permutation_ratio_test``), the correction
    across the compared treatments, ``is_significant`` from the adjusted
    p-value (the raw one with no correction), the difference and its
    intervals (``ratio_difference``) and ``relative_improvement_pct``, the
    difference over ``|R_c|`` in percent (None when ``R_c`` is 0). The
    winner is significant and on the good side of the control (the metric's
    ``lower_is_better``), the best ratio among such.

    Raises:
        TypeError: ``prepared`` is not a ``PreparedRatioArms``.
        ValueError: no variant is the control.
        ComparisonIdentityError: the metric or a compared variant has no
            UUID; there is no fallback.
    """
    if not isinstance(prepared, PreparedRatioArms):
        raise TypeError(
            "ratio_metric_result takes the PreparedRatioArms that "
            "ratio_arms.prepare_ratio_arms reads, not "
            f"{type(prepared).__name__}"
        )
    arms = list(prepared.arms)
    control = next((arm for arm in arms if arm.variant.is_control), None)
    if control is None:
        raise ValueError("No variant is the control")
    z = two_sided_z(1.0 - alpha)
    estimates = [ratio_estimate(arm_sums(arm)) for arm in arms]
    control_estimate = estimates[arms.index(control)]
    listed = listed_pairs([(arm.x, arm.y) for arm in arms])

    tested = [
        i
        for i, (arm, estimate) in enumerate(zip(arms, estimates))
        if not arm.variant.is_control
        and estimate.se is not None
        and control_estimate.se is not None
    ]
    p_values: Dict[int, float] = {}
    if tested:
        permutations = permutations_for(len(tested), alpha)
        control_index = arms.index(control)
        cx, cy = listed[control_index]
        for i in tested:
            tx, ty = listed[i]
            seed = ratio_comparison_seed(
                getattr(metric, "id", None),
                control.variant.id,
                arms[i].variant.id,
                control_estimate.n,
                estimates[i].n,
                cx.size,
                tx.size,
                permutations,
            )
            p_values[i] = ratio_permutation_p_value(
                (control_estimate.n, cx, cy),
                (estimates[i].n, tx, ty),
                seed=seed,
                permutations=permutations,
            )
    adjusted = dict(
        zip(tested, adjusted_p_values([p_values[i] for i in tested], correction_method))
    )

    entries: List[Dict[str, Any]] = []
    for i, (arm, estimate) in enumerate(zip(arms, estimates)):
        entry = _entry(arm, estimate, z)
        if i in p_values:
            p_value = p_values[i]
            adj = adjusted.get(i)
            decisive = adj if adj is not None else p_value
            entry.update(ratio_difference(estimate, control_estimate, z))
            entry.update(
                p_value=p_value,
                adjusted_p_value=adj,
                is_significant=bool(decisive < alpha),
                relative_improvement_pct=(
                    entry["absolute_difference"] / abs(control_estimate.ratio) * 100.0
                    if control_estimate.ratio != 0.0
                    else None
                ),
                statistical_test_used=PERMUTATION_RATIO_TEST,
            )
        entries.append(entry)

    lower_is_better = metric_lower_is_better(metric)
    sign = -1.0 if lower_is_better else 1.0
    winners = [
        e
        for e in entries
        if not e["is_control"]
        and e["is_significant"]
        and (e["absolute_difference"] or 0.0) * sign > 0.0
    ]
    winner = max(winners, key=lambda e: e["mean"] * sign) if winners else None
    return {
        "metric_id": str(metric.id),
        "metric_name": metric.name,
        "metric_type": RATIO_ANALYSIS,
        "is_primary": bool(getattr(metric, "is_primary", False)),
        "lower_is_better": lower_is_better,
        "analysis": RATIO_ANALYSIS,
        "variants": entries,
        "has_significant_result": any(e["is_significant"] for e in entries),
        "winning_variant_id": winner["variant_id"] if winner else None,
    }


def arm_estimates(prepared: PreparedRatioArms) -> List[RatioEstimate]:
    """Each prepared arm's ``ratio_estimate``, in order: what the sequential
    and the Bayesian analyses of a ratio read."""
    return [ratio_estimate(arm_sums(arm)) for arm in prepared.arms]
