"""CUPED, the variance-reduced comparison ``GET /api/v1/results/{id}/cuped``
must show, computed from each assigned user's outcome and history.

Written from ``docs/api/cuped.md`` ("How It Works", "Response Fields"), not
from the product:

* each user is a row ``(arm, x, y)``: ``y`` is 1 if they converted after
  assignment, ``x`` is 1 if they sent the covariate event in the lookback
  days before it; a user with no history is ``x`` 0 and stays in;
* ``theta`` is the ``x`` coefficient of the regression ``Y ~ arm + X``: the
  slope of ``y`` on ``x`` pooled within arms over every arm of the
  experiment, ``sum S_xy / sum S_xx`` with each sum centred on its own arm's
  means, and 0 when no user (or every user) has history;
* each arm's adjusted rate is ``mean(y) - theta * (mean(x) - overall
  mean(x))``, where the overall mean is the share of all assigned users with
  history;
* the adjusted effect is the treatment's adjusted rate minus the control's;
  its variance is each arm's residual variance over its size, each residual
  variance a sample variance (divided by the arm's users minus 1). The
  residual of a user is ``y - mean(y) - theta * (x - mean(x))`` within their
  arm. The unadjusted effect's variance is the same with ``theta`` 0;
* ``adjusted_p_value`` is the two-sided normal p-value of the adjusted
  effect over its standard error, and the interval the effect plus or minus
  the normal quantile at the confidence level times that standard error;
* ``variance_reduction_pct`` is ``100 * (1 - adjusted / unadjusted
  variance)``; ``covariate_coverage_pct`` the share, 0-100, of the
  comparison's users (control and treatment) with history.

A comparison the page lists with an ``unavailable_reason`` raises
``CupedRefused`` naming it: ``fewer_than_2_units``, ``no_variation`` and
``no_residual_variation``. The sums are ``math.fsum`` over the users one by
one; the quantile is ``statistics.NormalDist``. Standard library only.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from statistics import NormalDist


class CupedRefused(ValueError):
    """A comparison with no numbers; ``reason`` is the page's code for it."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(f"{reason}: {message}")
        self.reason = reason


@dataclass(frozen=True)
class Comparison:
    """One treatment against the control, field for field as the route names
    them. ``corrected_p_value`` and ``is_significant`` depend on the other
    treatments of the metric: ``reference.adjust`` gives them."""

    control_sample_size: int
    treatment_sample_size: int
    theta: float
    adjusted_control_mean: float
    adjusted_treatment_mean: float
    adjusted_effect: float
    adjusted_se: float
    adjusted_p_value: float
    adjusted_ci_lower: float
    adjusted_ci_upper: float
    unadjusted_effect: float
    unadjusted_se: float
    variance_reduction_pct: float
    covariate_coverage_pct: float


@dataclass(frozen=True)
class _Arm:
    n: int
    mean_x: float
    mean_y: float
    sxx: float
    sxy: float
    xs: tuple[float, ...]
    ys: tuple[float, ...]


def _binary(value: object, what: str) -> float:
    if value is True or value == 1:
        return 1.0
    if value is False or value == 0:
        return 0.0
    raise ValueError(f"{what} is 1 or 0, not {value!r}")


def _arms(rows: Iterable[tuple[str, object, object]]) -> dict[str, _Arm]:
    by_arm: dict[str, list[tuple[float, float]]] = {}
    for arm, x, y in rows:
        by_arm.setdefault(arm, []).append((_binary(x, "x"), _binary(y, "y")))
    arms = {}
    for arm, pairs in by_arm.items():
        n = len(pairs)
        xs = tuple(x for x, _ in pairs)
        ys = tuple(y for _, y in pairs)
        mean_x = math.fsum(xs) / n
        mean_y = math.fsum(ys) / n
        arms[arm] = _Arm(
            n=n,
            mean_x=mean_x,
            mean_y=mean_y,
            sxx=math.fsum((x - mean_x) ** 2 for x in xs),
            sxy=math.fsum((x - mean_x) * (y - mean_y) for x, y in pairs),
            xs=xs,
            ys=ys,
        )
    return arms


def theta(rows: Iterable[tuple[str, object, object]]) -> float:
    """The slope of ``y`` on ``x`` pooled within arms; 0 with no spread in
    ``x`` inside any arm."""
    return _theta(_arms(rows))


def _theta(arms: Mapping[str, _Arm]) -> float:
    sxx = math.fsum(a.sxx for a in arms.values())
    if sxx == 0:
        return 0.0
    return math.fsum(a.sxy for a in arms.values()) / sxx


def _residual_variance(arm: _Arm, slope: float) -> float:
    """The arm's sample variance of ``y - mean(y) - slope (x - mean(x))``."""
    return math.fsum(
        ((y - arm.mean_y) - slope * (x - arm.mean_x)) ** 2
        for x, y in zip(arm.xs, arm.ys)
    ) / (arm.n - 1)


def compare(
    rows: Iterable[tuple[str, object, object]],
    control: str,
    treatment: str,
    confidence_level: float,
) -> Comparison:
    """*treatment* against *control*, with ``theta`` and the overall share
    with history taken over every arm in *rows*."""
    if not 0 < confidence_level < 1:
        raise ValueError("the confidence level is strictly between 0 and 1")
    arms = _arms(rows)
    c, t = arms.get(control), arms.get(treatment)
    if c is None or t is None or c.n < 2 or t.n < 2:
        raise CupedRefused(
            "fewer_than_2_units", "the control or the treatment has fewer than 2 users"
        )
    slope = _theta(arms)
    everyone = sum(a.n for a in arms.values())
    overall_x = math.fsum(x for a in arms.values() for x in a.xs) / everyone
    adjusted_c = c.mean_y - slope * (c.mean_x - overall_x)
    adjusted_t = t.mean_y - slope * (t.mean_x - overall_x)
    unadjusted = _residual_variance(t, 0.0) / t.n + _residual_variance(c, 0.0) / c.n
    if unadjusted == 0:
        raise CupedRefused("no_variation", "neither arm's outcome varies")
    adjusted = _residual_variance(t, slope) / t.n + _residual_variance(c, slope) / c.n
    if adjusted == 0:
        raise CupedRefused("no_residual_variation", "history predicts every outcome")
    effect = adjusted_t - adjusted_c
    se = math.sqrt(adjusted)
    z = NormalDist().inv_cdf((1 + confidence_level) / 2)
    covered = math.fsum(c.xs) + math.fsum(t.xs)
    return Comparison(
        control_sample_size=c.n,
        treatment_sample_size=t.n,
        theta=slope,
        adjusted_control_mean=adjusted_c,
        adjusted_treatment_mean=adjusted_t,
        adjusted_effect=effect,
        adjusted_se=se,
        adjusted_p_value=math.erfc(abs(effect) / se / math.sqrt(2)),
        adjusted_ci_lower=effect - z * se,
        adjusted_ci_upper=effect + z * se,
        unadjusted_effect=t.mean_y - c.mean_y,
        unadjusted_se=math.sqrt(unadjusted),
        variance_reduction_pct=100 * (1 - adjusted / unadjusted),
        covariate_coverage_pct=100 * covered / (c.n + t.n),
    )
