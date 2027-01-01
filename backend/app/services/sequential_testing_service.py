"""
EP-021 Sequential Testing Service.

Implements continuous monitoring of experiments using sequential statistical
methods that maintain valid error rates even with repeated peeking.

Key methods:
- mSPRT (mixture Sequential Probability Ratio Test)
- Always-valid confidence intervals (confidence sequences)
- Evidence trajectory tracking
- Long-running experiment risk detection (advisory: ``at_risk``)

There is no group-sequential (alpha-spending) mode: ``alpha_spending`` is always
an empty list.  The O'Brien-Fleming and Pocock boundaries this service used to
report did not hold their stated significance level (#232), and nothing counted
the looks they were indexed by.  The stop/continue decision is mSPRT alone,
which stays valid however often the results are read.

A conversion metric is compared as a difference in proportions
(``run_sequential_analysis``).  A revenue, count, duration or custom metric is
compared as a difference in means per assigned user
(``run_mean_sequential_analysis``), on the values ``mean_arms.prepare_mean_arms``
read: see ``_mean_msprt`` for the variance and the mixing variance.  A ratio
metric (#2599) is compared as a difference in ratios of totals
(``run_ratio_sequential_analysis``), on the totals
``ratio_arms.prepare_ratio_arms`` read: see ``_ratio_msprt``.
``compare_mean_arms`` and ``compare_conversion_arms`` compare every treatment
arm with the control by the same statistic, a conversion's users read as 0 or
1 (``guardrail_check`` reads them).

The two ``run_*`` analyses apply a stored ``tau_squared`` of at most
``CONVERSION_TAU_SQUARED_LIMIT`` for a conversion metric and
``MEAN_TAU_SQUARED_LIMIT`` for any other metric (``analysed_tau_squared``,
#2514); the functions below them use the value they are given.
"""

import logging
import math
import numbers
import sys
from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, List, NamedTuple, Optional, Sequence, Tuple

from backend.app.services.mean_arms import (
    MeanArmSums,
    PreparedMeanArms,
    mean_arm_sums,
    squared_deviations,
)
from backend.app.services.ratio_analysis import (
    PreparedRatioArms,
    RatioArmSums,
    arm_sums,
    residual_squares,
)
from backend.app.services.sufficient_stats_analysis import BinomialVariant

logger = logging.getLogger(__name__)

# log of the largest finite double: the mSPRT evidence ratio is capped here so
# it always serialises as a finite JSON number.
_LOG_FLOAT_MAX = math.log(sys.float_info.max)

#: The most ``tau_squared`` the sequential analysis of a conversion metric
#: applies (#2514).  The stopping boundary on ``|Z|`` is lowest where the
#: variance of the difference is about 0.12 times ``tau_squared``; at a large
#: ``tau_squared`` that is the first few users of an arm, where the normal
#: approximation does not hold, and A/A experiments read often were told to
#: stop far more often than alpha allows.  The cells of
#: ``test_sequential_large_tau.py`` stay within the band at this limit.
CONVERSION_TAU_SQUARED_LIMIT = 0.01

#: The most ``tau_squared`` the sequential analysis of a revenue, count,
#: duration or custom metric applies (#2514): the default.  In the cells
#: measured for #2514, A/A experiments at an uneven split stopped more often
#: than alpha allows from 0.01 up on skewed revenue, and at 1 on users' 0s and
#: 1s; at the default they stayed within it.
MEAN_TAU_SQUARED_LIMIT = 0.001


def analysed_tau_squared(stored: Any, *, mean: bool) -> Any:
    """The ``tau_squared`` the sequential analysis uses for a *stored* one:
    the stored value, or the limit when it is above it
    (``MEAN_TAU_SQUARED_LIMIT`` for a mean, else
    ``CONVERSION_TAU_SQUARED_LIMIT``).  At or below the limit the analysis is
    the one the stored value always gave.  The stored value is not changed.

    A stored value that is not a number (a config written some other way:
    the experiments API refuses one) is returned as it is, so the analysis
    fails on it where it always did, once both arms have users, and not
    before.
    """
    limit = MEAN_TAU_SQUARED_LIMIT if mean else CONVERSION_TAU_SQUARED_LIMIT
    if isinstance(stored, numbers.Real) and stored > limit:
        return limit
    return stored


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class SequentialTestingMethod(str, Enum):
    MSPRT = "msprt"
    ALWAYS_VALID = "always_valid"


class SpendingFunction(str, Enum):
    OBRIEN_FLEMING = "obrien_fleming"
    POCOCK = "pocock"


class EvidenceStrength(str, Enum):
    STRONG_FOR_EFFECT = "strong_for_effect"
    MODERATE_FOR_EFFECT = "moderate_for_effect"
    INCONCLUSIVE = "inconclusive"
    MODERATE_FOR_NULL = "moderate_for_null"
    STRONG_FOR_NULL = "strong_for_null"


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass
class MSPRTResult:
    """Result of an mSPRT computation."""

    lambda_ratio: float
    always_valid_p_value: float
    can_stop: bool
    evidence_strength: EvidenceStrength
    boundary: float  # 1/alpha


@dataclass
class ConfidenceSequence:
    """An always-valid confidence interval.

    ``point`` is the observed difference the interval is centred on, before
    any clipping to the range a difference can take; None when no data
    bounds it. Internal only: the responses carry ``lower``, ``upper``,
    ``width`` and ``sample_size``, never it. The decision for an experiment
    with criteria reads it (``services/decision.py``, #2598).
    """

    lower: float
    upper: float
    width: float
    sample_size: int
    point: Optional[float] = None


@dataclass
class AlphaSpendingBoundary:
    """A single boundary in an alpha spending schedule.

    Kept as the element type of ``SequentialAnalysis.alpha_spending``, which is
    always empty until a group-sequential mode exists.
    """

    look_number: int
    cumulative_alpha: float
    boundary_z: float
    boundary_p: float


@dataclass
class EvidencePoint:
    """A single point along the evidence trajectory."""

    sample_size: int
    lambda_ratio: float
    always_valid_p_value: float
    can_stop: bool


@dataclass
class LongRunningRisk:
    """Risk assessment for a long-running experiment."""

    is_at_risk: bool
    expected_duration_days: int
    actual_duration_days: int
    risk_ratio: float
    recommendation: str


@dataclass
class SequentialAnalysis:
    """Full sequential analysis result for an experiment."""

    method: SequentialTestingMethod
    msprt_result: Optional[MSPRTResult]
    confidence_sequence: Optional[ConfidenceSequence]
    evidence_trajectory: List[EvidencePoint]
    alpha_spending: List[AlphaSpendingBoundary]  # always [] (see module docstring)
    long_running_risk: Optional[LongRunningRisk]
    # One of "stop_for_effect", "stop_for_futility", "continue".  This service
    # emits only "stop_for_effect" and "continue": running long is not evidence
    # of no effect, so it is reported as ``at_risk`` instead.
    recommended_action: str

    @property
    def at_risk(self) -> Optional[bool]:
        """Advisory: the experiment is running long or collecting slowly."""
        if self.long_running_risk is None:
            return None
        return self.long_running_risk.is_at_risk


class ArmComparison(NamedTuple):
    """One treatment arm compared with the control, as
    ``SequentialTestingService.compare_mean_arms`` and
    ``compare_conversion_arms`` give it.

    ``variant`` is the treatment's variant; ``control`` and ``treatment`` are
    each arm's ``(n, sum of values, sum of squared values)``; ``interval`` is
    the confidence sequence of the difference in means, treatment minus
    control, that ``_mean_msprt`` gives for the two arms, or None when it
    gives none (an arm with fewer than 2 users, or every user's value equal
    to their arm's mean in both arms).
    """

    variant: Any
    control: MeanArmSums
    treatment: MeanArmSums
    interval: Optional[ConfidenceSequence]


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


class SequentialTestingService:
    """
    Service for sequential testing of A/B experiments.

    Provides early stopping decisions using the mSPRT framework, with
    always-valid confidence intervals alongside.
    """

    def compute_msprt(
        self,
        control_successes: int,
        control_total: int,
        treatment_successes: int,
        treatment_total: int,
        tau_squared: float = 0.001,
        alpha: float = 0.05,
    ) -> MSPRTResult:
        """
        Compute the mixture Sequential Probability Ratio Test (mSPRT).

        The mSPRT uses a Gaussian mixture over possible effect sizes to
        produce an evidence ratio (lambda) that can be monitored continuously.

        Args:
            control_successes: Number of successes in control group.
            control_total: Total observations in control group.
            treatment_successes: Number of successes in treatment group.
            treatment_total: Total observations in treatment group.
            tau_squared: Variance of the Gaussian mixing distribution.
                         Smaller values give more power for small effects.
            alpha: Significance level for the test.

        Returns:
            MSPRTResult with lambda ratio, p-value, and stopping decision.
        """
        boundary = 1.0 / alpha

        # Edge cases: insufficient data
        if control_total == 0 or treatment_total == 0:
            return MSPRTResult(
                lambda_ratio=1.0,
                always_valid_p_value=1.0,
                can_stop=False,
                evidence_strength=EvidenceStrength.INCONCLUSIVE,
                boundary=boundary,
            )

        p_c = control_successes / control_total
        p_t = treatment_successes / treatment_total
        delta = p_t - p_c

        # The larger of the Agresti-Caffo and the pooled variance of the
        # difference (#854, #2513): positive for any counts with n > 0, and
        # the same V the confidence sequence uses.
        V_n = self.difference_variance(
            control_successes, control_total, treatment_successes, treatment_total
        )

        Z_n = delta / math.sqrt(V_n)

        # mSPRT lambda: mixture likelihood ratio with Gaussian(0, tau^2) prior
        # Lambda_n = sqrt(V_n / (V_n + tau^2)) * exp(tau^2 * Z_n^2 / (2*(V_n + tau^2)))
        #
        # Computed in log space and capped at the largest finite double before
        # exp: an overwhelming difference (|Z| above about 38 once V is much
        # smaller than tau^2) would otherwise not fit in a float. The cap cuts
        # nothing that was finite before, and the capped value is still above
        # 1/alpha for any usable alpha, so it can stop.
        ratio = V_n / (V_n + tau_squared)
        log_lambda = 0.5 * math.log(ratio) + tau_squared * Z_n**2 / (
            2.0 * (V_n + tau_squared)
        )
        lambda_ratio = math.exp(min(log_lambda, _LOG_FLOAT_MAX))

        can_stop = lambda_ratio >= boundary
        always_valid_p = min(1.0, 1.0 / lambda_ratio)

        evidence_strength = self._classify_evidence(lambda_ratio, boundary)

        return MSPRTResult(
            lambda_ratio=lambda_ratio,
            always_valid_p_value=always_valid_p,
            can_stop=can_stop,
            evidence_strength=evidence_strength,
            boundary=boundary,
        )

    def compute_always_valid_ci(
        self,
        control_successes: int,
        control_total: int,
        treatment_successes: int,
        treatment_total: int,
        alpha: float = 0.05,
        tau_squared: float = 0.001,
    ) -> ConfidenceSequence:
        """
        Compute an always-valid confidence interval (confidence sequence).

        The interval is the inversion of the same normal-mixture mSPRT that
        ``compute_msprt`` runs (Johari et al. 2017; Howard et al. 2021): it is
        every effect delta for which the mixture likelihood ratio of the data
        against delta stays below 1/alpha.  With the variance V of the
        difference in proportions (``difference_variance``: the larger of the
        Agresti-Caffo and the pooled variance) and the mixing variance tau^2
        that gives

            delta_hat +/- sqrt( V (V + tau^2) / tau^2
                                * (2 ln(1/alpha) + ln((V + tau^2) / V)) )

        Because V and tau^2 are the ones ``compute_msprt`` uses, 0 lies
        outside this interval exactly when Lambda >= 1/alpha, i.e. exactly when
        ``can_stop`` is true.  The half-width falls like sqrt(V log(1/V)), so
        the interval keeps narrowing as data arrives.  The result is
        intersected with [-1, 1], the range of a difference in proportions.

        The centre is the observed difference delta_hat; only the variance
        differs from the plain one.  The plug-in variance p(1-p)/n used before
        #854 is too small when one arm is small and its rate low (it is 0 for
        an arm with no conversions), so the interval was too narrow and A/A
        experiments read 20 times were stopped far more often than alpha at
        unequal splits.  Agresti-Caffo alone (#854 to #2513) fixed that at 20
        looks but not at an uneven split read 1,344 times, where it is too
        small when the small arm runs low; ``difference_variance`` takes the
        larger of it and the pooled variance.  V is positive for any counts,
        so an arm with all 0s or all 1s still gets a finite interval.

        When there is no data in an arm (n = 0), nothing bounds the effect: the
        interval is the whole range a difference in proportions can take,
        [-1, 1].  ``compute_msprt`` reports Lambda = 1 (cannot stop) in the
        same case, so the two still agree.

        Args:
            control_successes: Number of successes in control group.
            control_total: Total observations in control group.
            treatment_successes: Number of successes in treatment group.
            treatment_total: Total observations in treatment group.
            alpha: Confidence level (CI is 1 - alpha).
            tau_squared: Variance of the mixing distribution.

        Returns:
            ConfidenceSequence with lower, upper, width, and sample_size.
        """
        sample_size = control_total + treatment_total
        unbounded = ConfidenceSequence(
            lower=-1.0,
            upper=1.0,
            width=2.0,
            sample_size=sample_size,
        )

        if control_total == 0 or treatment_total == 0:
            return unbounded

        p_c = control_successes / control_total
        p_t = treatment_successes / treatment_total
        delta_hat = p_t - p_c

        V_n = self.difference_variance(
            control_successes, control_total, treatment_successes, treatment_total
        )

        margin = self.confidence_sequence_half_width(V_n, tau_squared, alpha)

        # A difference of proportions lies in [-1, 1], so the interval is
        # intersected with it.  0 and the true delta are always inside
        # [-1, 1], so this changes neither coverage nor the agreement with
        # ``can_stop``; it only stops a small-sample interval being reported
        # as, say, [-7.5, 7.5].
        lower = max(delta_hat - margin, -1.0)
        upper = min(delta_hat + margin, 1.0)
        width = upper - lower

        return ConfidenceSequence(
            lower=lower,
            upper=upper,
            width=width,
            sample_size=sample_size,
            point=delta_hat,
        )

    @staticmethod
    def difference_variance(
        control_successes: int,
        control_total: int,
        treatment_successes: int,
        treatment_total: int,
    ) -> float:
        """The variance V of ``p_t - p_c`` for n > 0 in both arms: the larger
        of the Agresti-Caffo variance and the pooled variance (#2513).

        * Agresti-Caffo (#854): one success and one failure are added to each
          arm, ``p~ = (x + 1) / (n + 2)``, and
          ``V_AC = p~_c (1 - p~_c) / (n_c + 2) + p~_t (1 - p~_t) / (n_t + 2)``,
          which is positive for any counts.
        * Pooled: ``V_pool = (SS_c + SS_t) / (n_c + n_t - 2) * (1 / n_c + 1 /
          n_t)``, with each arm's ``SS = x (n - x) / n`` (``x - x**2 / n``: the
          squared deviations of its users' 0s and 1s from its rate).  It is
          used only when ``n_c + n_t > 2``; with fewer users V is ``V_AC``.

        Read often at an uneven split, each alone is too small on some paths.
        Agresti-Caffo falls with the small arm's rate, so an A/A experiment
        whose small arm ran low was told it could stop far more often than
        alpha allows, almost always for that lower arm (#2513: a 9:1 split
        read 1,344 times).  The pooled variance is too small when a small arm
        at a low base rate runs high.  With the larger of the two, the A/A
        cells of ``test_sequential_many_looks.py`` (``tau_squared`` 0.001)
        stay within alpha in each direction.  At a large ``tau_squared``,
        with a small arm or few users between reads, neither keeps the error
        rate, so the analysis applies at most ``CONVERSION_TAU_SQUARED_LIMIT``
        (#2514, ``test_sequential_large_tau.py``).

        V is never below ``V_AC`` and the half-width rises with V, so the
        interval is never narrower than ``V_AC`` alone gives, and every stop
        is one ``V_AC`` alone would also have made.  ``tau_squared`` is not
        scaled: the mixing variance stays the stored absolute value.
        ``compute_msprt`` and ``compute_always_valid_ci`` both use this V,
        so 0 lies outside the interval exactly when ``can_stop`` is true.
        The global holdout's confidence sequence
        (``holdout_results.always_valid_interval``, #2515) uses it as well and
        reports no engine version, so a change to V moves the holdout's
        ``always_valid_ci_lower`` and ``always_valid_ci_upper`` too.
        """
        p_c = (control_successes + 1) / (control_total + 2)
        p_t = (treatment_successes + 1) / (treatment_total + 2)
        agresti_caffo = p_c * (1 - p_c) / (control_total + 2) + p_t * (1 - p_t) / (
            treatment_total + 2
        )
        users = control_total + treatment_total
        if control_total < 1 or treatment_total < 1 or users <= 2:
            return agresti_caffo
        within = (
            control_successes * (control_total - control_successes) / control_total
            + treatment_successes
            * (treatment_total - treatment_successes)
            / treatment_total
        )
        pooled = within / (users - 2) * (1 / control_total + 1 / treatment_total)
        return max(agresti_caffo, pooled)

    @staticmethod
    def confidence_sequence_half_width(
        variance: float, tau_squared: float, alpha: float
    ) -> float:
        """Half-width of the normal-mixture confidence sequence, for V > 0.

        sqrt( V (V + tau^2) / tau^2 * (2 ln(1/alpha) + ln((V + tau^2) / V)) ).
        """
        v_plus_tau = variance + tau_squared
        return math.sqrt(
            variance
            * v_plus_tau
            / tau_squared
            * (2.0 * math.log(1.0 / alpha) + math.log(v_plus_tau / variance))
        )

    def compute_evidence_trajectory(
        self,
        control_successes_over_time: List[int],
        control_totals_over_time: List[int],
        treatment_successes_over_time: List[int],
        treatment_totals_over_time: List[int],
        tau_squared: float = 0.001,
        alpha: float = 0.05,
    ) -> List[EvidencePoint]:
        """
        Compute the evidence trajectory over sequential data looks.

        Takes parallel lists of cumulative data at each look and returns
        a trajectory of evidence points.

        Args:
            control_successes_over_time: Cumulative control successes at each look.
            control_totals_over_time: Cumulative control totals at each look.
            treatment_successes_over_time: Cumulative treatment successes at each look.
            treatment_totals_over_time: Cumulative treatment totals at each look.
            tau_squared: Mixing distribution variance.
            alpha: Significance level.

        Returns:
            List of EvidencePoint, one per look.
        """
        n_looks = len(control_successes_over_time)
        trajectory: List[EvidencePoint] = []

        for i in range(n_looks):
            msprt = self.compute_msprt(
                control_successes=control_successes_over_time[i],
                control_total=control_totals_over_time[i],
                treatment_successes=treatment_successes_over_time[i],
                treatment_total=treatment_totals_over_time[i],
                tau_squared=tau_squared,
                alpha=alpha,
            )
            sample_size = control_totals_over_time[i] + treatment_totals_over_time[i]
            trajectory.append(
                EvidencePoint(
                    sample_size=sample_size,
                    lambda_ratio=msprt.lambda_ratio,
                    always_valid_p_value=msprt.always_valid_p_value,
                    can_stop=msprt.can_stop,
                )
            )

        return trajectory

    def estimate_long_running_risk(
        self,
        actual_days: int,
        expected_days: int,
        current_sample_size: int,
        required_sample_size: int,
    ) -> LongRunningRisk:
        """
        Assess whether an experiment is at risk of running too long.

        An experiment is flagged at risk if:
        - actual_days > 1.5 * expected_days, OR
        - at 50%+ of expected duration with < 50% of required samples

        Args:
            actual_days: How many days the experiment has been running.
            expected_days: How many days the experiment was expected to run.
            current_sample_size: Current total observations collected.
            required_sample_size: Required total observations.

        Returns:
            LongRunningRisk with risk assessment and recommendation.
        """
        risk_ratio = actual_days / expected_days if expected_days > 0 else 0.0

        duration_exceeded = actual_days > 1.5 * expected_days

        fraction_of_duration = actual_days / expected_days if expected_days > 0 else 0.0
        fraction_of_samples = (
            current_sample_size / required_sample_size
            if required_sample_size > 0
            else 0.0
        )
        slow_collection = fraction_of_duration >= 0.5 and fraction_of_samples < 0.5

        is_at_risk = duration_exceeded or slow_collection

        if duration_exceeded:
            recommendation = (
                "Experiment has exceeded 1.5x its expected duration. Running long "
                "is not evidence of no effect; consider increasing traffic "
                "allocation or revisiting the expected duration."
            )
        elif slow_collection:
            recommendation = (
                "Sample collection is significantly behind schedule. "
                "Consider increasing traffic allocation or extending the expected duration."
            )
        else:
            recommendation = "Experiment is on track. No action needed."

        return LongRunningRisk(
            is_at_risk=is_at_risk,
            expected_duration_days=expected_days,
            actual_duration_days=actual_days,
            risk_ratio=risk_ratio,
            recommendation=recommendation,
        )

    def run_sequential_analysis(
        self,
        control_successes: int,
        control_total: int,
        treatment_successes: int,
        treatment_total: int,
        config: Dict[str, Any],
    ) -> SequentialAnalysis:
        """
        Run a full sequential analysis combining all methods.

        Args:
            control_successes: Number of successes in control group.
            control_total: Total observations in control group.
            treatment_successes: Number of successes in treatment group.
            treatment_total: Total observations in treatment group.
            config: Dictionary with:
                - tau_squared (float): Mixing distribution variance, as
                  stored; the analysis uses at most
                  ``CONVERSION_TAU_SQUARED_LIMIT`` (``analysed_tau_squared``)
                - alpha (float): Significance level; the mSPRT boundary is 1/alpha
                - actual_days (int): Days the experiment has been running
                - expected_days (int): Expected experiment duration in days
                - required_sample_size (int): Total required sample size
                Any other key (``spending_function``, ``planned_looks``,
                ``current_look``) is ignored: no alpha-spending table is computed.

        Returns:
            SequentialAnalysis with all component results and recommendation.
        """
        tau_squared = analysed_tau_squared(config.get("tau_squared", 0.001), mean=False)
        alpha = config.get("alpha", 0.05)
        actual_days = config.get("actual_days", 0)
        expected_days = config.get("expected_days", 14)
        required_sample_size = config.get("required_sample_size", 10000)

        # 1. mSPRT
        msprt_result = self.compute_msprt(
            control_successes=control_successes,
            control_total=control_total,
            treatment_successes=treatment_successes,
            treatment_total=treatment_total,
            tau_squared=tau_squared,
            alpha=alpha,
        )

        # 2. Always-valid confidence interval
        confidence_sequence = self.compute_always_valid_ci(
            control_successes=control_successes,
            control_total=control_total,
            treatment_successes=treatment_successes,
            treatment_total=treatment_total,
            alpha=alpha,
            tau_squared=tau_squared,
        )

        return self._analysis(
            msprt_result,
            confidence_sequence,
            total_sample=control_total + treatment_total,
            actual_days=actual_days,
            expected_days=expected_days,
            required_sample_size=required_sample_size,
        )

    def run_mean_sequential_analysis(
        self,
        prepared: Optional[PreparedMeanArms],
        config: Dict[str, Any],
    ) -> SequentialAnalysis:
        """
        Run the sequential analysis of a mean metric: the difference in the
        mean per assigned user, treatment minus control.

        ``prepared`` is the ``PreparedMeanArms`` that
        ``mean_arms.prepare_mean_arms`` read: the control is its arm whose
        variant ``is_control``, the treatment its first other arm.  Each arm's
        users are its ``n`` assigned users, each with the value read for them
        (0 for a user with none); ``_mean_msprt`` computes the mSPRT and its
        confidence sequence from each arm's ``(n, sum of values, sum of
        squared values)``.  With no treatment arm, or ``prepared`` None (the
        experiment has no control or no treatment variant), an arm with no
        arm to read has no users, and nothing is measured.

        ``config`` is ``run_sequential_analysis``'s.  For a mean,
        ``tau_squared`` is a multiple of the pooled per-user variance (see
        ``_mean_msprt``), with the same default, 0.001, and the analysis uses
        at most ``MEAN_TAU_SQUARED_LIMIT`` (``analysed_tau_squared``).

        Raises:
            TypeError: ``prepared`` is neither a ``PreparedMeanArms`` nor None:
                per-user values are read by ``prepare_mean_arms`` and nowhere
                else.
            ValueError: ``prepared`` has no arm that is the control.
        """
        if prepared is not None and not isinstance(prepared, PreparedMeanArms):
            raise TypeError(
                "run_mean_sequential_analysis takes the PreparedMeanArms that "
                "mean_arms.prepare_mean_arms returns, not "
                f"{type(prepared).__name__}"
            )
        arms = prepared.arms if prepared is not None else ()
        control = next((arm for arm in arms if arm[0].is_control), None)
        if prepared is not None and control is None:
            raise ValueError("No variant is the control")
        treatment = next((arm for arm in arms if not arm[0].is_control), None)
        no_users: MeanArmSums = (0, 0.0, 0.0)
        control_sums = (
            mean_arm_sums(control[1], control[3]) if control is not None else no_users
        )
        treatment_sums = (
            mean_arm_sums(treatment[1], treatment[3])
            if treatment is not None
            else no_users
        )
        msprt_result, confidence_sequence = _mean_msprt(
            control_sums,
            treatment_sums,
            tau_squared=analysed_tau_squared(
                config.get("tau_squared", 0.001), mean=True
            ),
            alpha=config.get("alpha", 0.05),
        )
        return self._analysis(
            msprt_result,
            confidence_sequence,
            total_sample=control_sums[0] + treatment_sums[0],
            actual_days=config.get("actual_days", 0),
            expected_days=config.get("expected_days", 14),
            required_sample_size=config.get("required_sample_size", 10000),
        )

    def run_ratio_sequential_analysis(
        self,
        prepared: Optional[PreparedRatioArms],
        config: Dict[str, Any],
    ) -> SequentialAnalysis:
        """
        Run the sequential analysis of a ratio metric (#2599): the
        difference in the ratio of totals, treatment minus control.

        ``prepared`` is the ``PreparedRatioArms`` that
        ``ratio_arms.prepare_ratio_arms`` read: the control is its arm whose
        variant ``is_control``, the treatment its first other arm, each read
        as ``ratio_analysis.arm_sums``; ``_ratio_msprt`` computes the mSPRT
        and its confidence sequence. With no treatment arm, or ``prepared``
        None, an arm with no arm to read has no users, and nothing is
        measured.

        ``config`` is ``run_sequential_analysis``'s; ``tau_squared`` is a
        multiple of the pooled per-user variance of the linearised values,
        and the analysis uses at most ``MEAN_TAU_SQUARED_LIMIT``, as for a
        mean (``analysed_tau_squared``).

        Raises:
            TypeError: ``prepared`` is neither a ``PreparedRatioArms`` nor
                None.
            ValueError: ``prepared`` has no arm that is the control.
        """
        if prepared is not None and not isinstance(prepared, PreparedRatioArms):
            raise TypeError(
                "run_ratio_sequential_analysis takes the PreparedRatioArms that "
                "ratio_arms.prepare_ratio_arms returns, not "
                f"{type(prepared).__name__}"
            )
        arms = prepared.arms if prepared is not None else ()
        control = next((arm for arm in arms if arm.variant.is_control), None)
        if prepared is not None and control is None:
            raise ValueError("No variant is the control")
        treatment = next((arm for arm in arms if not arm.variant.is_control), None)
        no_users = RatioArmSums(0, 0.0, 0.0, 0.0, 0.0, 0.0)
        control_sums = arm_sums(control) if control is not None else no_users
        treatment_sums = arm_sums(treatment) if treatment is not None else no_users
        msprt_result, confidence_sequence = _ratio_msprt(
            control_sums,
            treatment_sums,
            tau_squared=analysed_tau_squared(
                config.get("tau_squared", 0.001), mean=True
            ),
            alpha=config.get("alpha", 0.05),
        )
        return self._analysis(
            msprt_result,
            confidence_sequence,
            total_sample=control_sums.n + treatment_sums.n,
            actual_days=config.get("actual_days", 0),
            expected_days=config.get("expected_days", 14),
            required_sample_size=config.get("required_sample_size", 10000),
        )

    def compare_mean_arms(
        self,
        prepared: PreparedMeanArms,
        *,
        tau_squared: float,
        alpha: float,
    ) -> Tuple[ArmComparison, ...]:
        """Compare each treatment arm of a mean metric with the control.

        ``prepared`` is the ``PreparedMeanArms`` that
        ``mean_arms.prepare_mean_arms`` read.  The control is its arm whose
        variant ``is_control``; every other arm is compared with it, in the
        order of ``prepared.arms``.  Each arm is read as ``mean_arm_sums(n,
        values)``, and each comparison's interval is the one ``_mean_msprt``
        gives for the two arms (``tau_squared`` is a multiple of the pooled
        per-user variance, as there).

        Raises:
            TypeError: ``prepared`` is not a ``PreparedMeanArms``: per-user
                values are read by ``prepare_mean_arms`` and nowhere else.
            ValueError: no arm, or more than one, is the control.
        """
        if not isinstance(prepared, PreparedMeanArms):
            raise TypeError(
                "compare_mean_arms takes the PreparedMeanArms that "
                "mean_arms.prepare_mean_arms returns, not "
                f"{type(prepared).__name__}"
            )
        controls = [arm for arm in prepared.arms if arm[0].is_control]
        if len(controls) != 1:
            raise ValueError(
                f"exactly one variant must be the control, not {len(controls)}"
            )
        control_sums = mean_arm_sums(controls[0][1], controls[0][3])
        comparisons = []
        for arm in prepared.arms:
            if arm[0].is_control:
                continue
            treatment_sums = mean_arm_sums(arm[1], arm[3])
            _, interval = _mean_msprt(
                control_sums, treatment_sums, tau_squared=tau_squared, alpha=alpha
            )
            comparisons.append(
                ArmComparison(arm[0], control_sums, treatment_sums, interval)
            )
        return tuple(comparisons)

    def compare_conversion_arms(
        self,
        arms: Sequence[Tuple[BinomialVariant, int, int]],
        *,
        tau_squared: float,
        alpha: float,
    ) -> Tuple[ArmComparison, ...]:
        """Compare each treatment arm of a conversion metric with the control,
        as a difference in means of per-user values that are each 0 or 1.

        Each arm is ``(variant, users, converted)``: its assigned users and how
        many of them converted.  A user's value is 1 if they converted and 0
        if not, so an arm's sums are ``(users, converted, converted)``.  The
        control is the arm whose variant ``is_control``; every other arm is
        compared with it, in the order given, with the interval
        ``_mean_msprt`` gives for the two arms, as ``compare_mean_arms`` does.

        Raises:
            ValueError: a count is a bool, is not an integer, or is negative;
                ``converted`` is above ``users``; or not exactly one arm is the
                control.
        """
        summed = []
        for variant, users, converted in arms:
            for name, count in (("users", users), ("converted", converted)):
                if isinstance(count, bool) or not isinstance(count, numbers.Integral):
                    raise ValueError(
                        f"{name} must be an integer, not {type(count).__name__}"
                    )
                if count < 0:
                    raise ValueError(f"{name} must not be negative, not {count}")
            if converted > users:
                raise ValueError(
                    f"converted ({converted}) must not be above users ({users})"
                )
            summed.append((variant, (int(users), float(converted), float(converted))))
        controls = [sums for variant, sums in summed if variant.is_control]
        if len(controls) != 1:
            raise ValueError(
                f"exactly one variant must be the control, not {len(controls)}"
            )
        control_sums = controls[0]
        comparisons = []
        for variant, treatment_sums in summed:
            if variant.is_control:
                continue
            _, interval = _mean_msprt(
                control_sums, treatment_sums, tau_squared=tau_squared, alpha=alpha
            )
            comparisons.append(
                ArmComparison(variant, control_sums, treatment_sums, interval)
            )
        return tuple(comparisons)

    def _analysis(
        self,
        msprt_result: MSPRTResult,
        confidence_sequence: Optional[ConfidenceSequence],
        *,
        total_sample: int,
        actual_days: int,
        expected_days: int,
        required_sample_size: int,
    ) -> SequentialAnalysis:
        """The analysis around an mSPRT result and its confidence sequence:
        the long-running risk, the one-point trajectory and the action."""
        # Long-running risk (advisory; never a stopping rule)
        long_running_risk = self.estimate_long_running_risk(
            actual_days=actual_days,
            expected_days=expected_days,
            current_sample_size=total_sample,
            required_sample_size=required_sample_size,
        )

        # Evidence trajectory (single point for current data)
        evidence_trajectory = [
            EvidencePoint(
                sample_size=total_sample,
                lambda_ratio=msprt_result.lambda_ratio,
                always_valid_p_value=msprt_result.always_valid_p_value,
                can_stop=msprt_result.can_stop,
            )
        ]

        # Determine recommended action (mSPRT alone)
        recommended_action = self._determine_action(msprt_result=msprt_result)

        return SequentialAnalysis(
            method=SequentialTestingMethod.MSPRT,
            msprt_result=msprt_result,
            confidence_sequence=confidence_sequence,
            evidence_trajectory=evidence_trajectory,
            alpha_spending=[],
            long_running_risk=long_running_risk,
            recommended_action=recommended_action,
        )

    # -----------------------------------------------------------------------
    # Private helpers
    # -----------------------------------------------------------------------

    @staticmethod
    def _classify_evidence(
        lambda_ratio: float,
        boundary: float,
    ) -> EvidenceStrength:
        """
        Classify the strength of evidence from a lambda ratio.

        Uses a calibration inspired by Jeffreys' scale for Bayes factors:
        - lambda >= boundary        -> strong for effect
        - lambda >= boundary / 3    -> moderate for effect
        - lambda <= 1 / boundary    -> strong for null
        - lambda <= 3 / boundary    -> moderate for null
        - otherwise                 -> inconclusive
        """
        if lambda_ratio >= boundary:
            return EvidenceStrength.STRONG_FOR_EFFECT
        if lambda_ratio >= boundary / 3.0:
            return EvidenceStrength.MODERATE_FOR_EFFECT
        if lambda_ratio <= 1.0 / boundary:
            return EvidenceStrength.STRONG_FOR_NULL
        if lambda_ratio <= 3.0 / boundary:
            return EvidenceStrength.MODERATE_FOR_NULL
        return EvidenceStrength.INCONCLUSIVE

    @staticmethod
    def _determine_action(msprt_result: MSPRTResult) -> str:
        """
        Determine the recommended action from the mSPRT result.

        - mSPRT crosses its boundary (Lambda >= 1/alpha) -> ``stop_for_effect``
        - otherwise -> ``continue``

        ``stop_for_futility`` stays in the response's value set but is not
        emitted: the mSPRT has no futility boundary, and an experiment that
        runs long is reported through the advisory ``at_risk`` flag instead.
        """
        if msprt_result.can_stop:
            return "stop_for_effect"
        return "continue"


# ---------------------------------------------------------------------------
# A difference in means (#2214)
# ---------------------------------------------------------------------------


def _mean_msprt(
    control: MeanArmSums,
    treatment: MeanArmSums,
    *,
    tau_squared: float,
    alpha: float,
) -> Tuple[MSPRTResult, Optional[ConfidenceSequence]]:
    """The mSPRT and its confidence sequence for a difference in means, from
    each arm's ``(n, sum, sum of squares)`` alone.

    A pure function of its arguments: it reads nothing and holds nothing.
    With each arm's mean ``ybar = sum / n`` and the difference
    ``delta = ybar_t - ybar_c``:

    * ``s2p``, the within-arm variance pooled over both arms:
      ``(SS_c + SS_t) / (n_c + n_t - 2)``, each ``SS = sum of squares -
      sum**2 / n``;
    * ``V = s2p * (1 / n_c + 1 / n_t)``, the variance of ``delta``;
    * the mixing variance ``tau2 = tau_squared * s2p``: the stored
      ``tau_squared`` is a multiple of the per-user variance, so the test
      answers the same whatever unit the values are in;
    * ``Lambda = sqrt(V / (V + tau2)) * exp(tau2 * Z**2 / (2 * (V + tau2)))``
      with ``Z = delta / sqrt(V)``, capped as ``compute_msprt`` caps it, and
      the confidence sequence ``delta +/- confidence_sequence_half_width(V,
      tau2, alpha)``, which excludes 0 exactly when ``Lambda >= 1 / alpha``.
      The interval is not clipped: a difference in means has no fixed range.

    The variance is pooled, not each arm's own (``s2_c / n_c + s2_t / n_t``):
    with a zero-inflated, right-skewed value an arm's own variance moves with
    its mean (an arm that drew few buyers also looks precise), and at an
    uneven split the per-arm variance stops A/A experiments far more often
    than alpha allows, all in one direction
    (``test_sequential_means_battery.py``).

    When either arm has fewer than 2 users, or ``V`` is 0 (in both arms every
    user's value is the arm's mean; an arm's ``SS`` within rounding of 0,
    ``mean_arms.WITHIN_ROUNDING``, is 0), nothing is measured: ``Lambda`` is 1,
    ``can_stop`` false, and there is no confidence sequence (None).
    """
    boundary = 1.0 / alpha
    n_c, sum_c, squares_c = control
    n_t, sum_t, squares_t = treatment
    unmeasured = MSPRTResult(
        lambda_ratio=1.0,
        always_valid_p_value=1.0,
        can_stop=False,
        evidence_strength=EvidenceStrength.INCONCLUSIVE,
        boundary=boundary,
    )
    if n_c < 2 or n_t < 2:
        return unmeasured, None
    within = squared_deviations(n_c, sum_c, squares_c) + squared_deviations(
        n_t, sum_t, squares_t
    )
    pooled = within / (n_c + n_t - 2)
    variance = pooled * (1.0 / n_c + 1.0 / n_t)
    if variance <= 0.0:
        return unmeasured, None
    mixing = tau_squared * pooled
    delta = sum_t / n_t - sum_c / n_c
    z = delta / math.sqrt(variance)
    log_lambda = 0.5 * math.log(variance / (variance + mixing)) + mixing * z**2 / (
        2.0 * (variance + mixing)
    )
    lambda_ratio = math.exp(min(log_lambda, _LOG_FLOAT_MAX))
    msprt = MSPRTResult(
        lambda_ratio=lambda_ratio,
        always_valid_p_value=min(1.0, 1.0 / lambda_ratio),
        can_stop=lambda_ratio >= boundary,
        evidence_strength=SequentialTestingService._classify_evidence(
            lambda_ratio, boundary
        ),
        boundary=boundary,
    )
    half_width = SequentialTestingService.confidence_sequence_half_width(
        variance, mixing, alpha
    )
    lower, upper = delta - half_width, delta + half_width
    return msprt, ConfidenceSequence(
        lower=lower,
        upper=upper,
        width=upper - lower,
        sample_size=n_c + n_t,
        point=delta,
    )


# ---------------------------------------------------------------------------
# A difference in ratios (#2599)
# ---------------------------------------------------------------------------


def _ratio_msprt(
    control: RatioArmSums,
    treatment: RatioArmSums,
    *,
    tau_squared: float,
    alpha: float,
) -> Tuple[MSPRTResult, Optional[ConfidenceSequence]]:
    """The mSPRT and its confidence sequence for a difference in ratios of
    totals, ``R_t - R_c``, from each arm's sums alone
    (``ratio_analysis.RatioArmSums``).

    A pure function of its arguments, ``_mean_msprt``'s counterpart for a
    ratio. Each user's linearised value is ``(x - R y) / ybar``. With each
    arm's ratio ``R = sum x / sum y`` and residual squares ``SS = sum((x - R
    y)**2)`` (``ratio_analysis.residual_squares``), and ``ybar`` the
    denominator's mean per user over both arms:

    * ``s2p = (SS_c + SS_t) / (n_c + n_t - 2) / ybar**2``, the per-user
      variance of the linearised values pooled over both arms;
    * ``V = s2p * (1 / n_c + 1 / n_t)``, the variance of the difference;
    * the mixing variance ``tau2 = tau_squared * s2p``, so the test answers
      the same whatever unit the totals are in;
    * ``Lambda`` and the confidence sequence as ``_mean_msprt`` computes
      them from ``V``, ``tau2`` and ``delta = R_t - R_c``, unclipped.

    The variance is pooled, not each arm's own: at an uneven split each
    arm's own delta-method variance stops A/A experiments far more often
    than alpha allows (``test_ratio_false_winners.py``), as it did for a
    mean (#2214).

    When either arm has fewer than 2 users or a denominator total of 0, or
    ``V`` is 0, nothing is measured: ``Lambda`` is 1, ``can_stop`` false,
    and there is no confidence sequence.
    """
    boundary = 1.0 / alpha
    unmeasured = MSPRTResult(
        lambda_ratio=1.0,
        always_valid_p_value=1.0,
        can_stop=False,
        evidence_strength=EvidenceStrength.INCONCLUSIVE,
        boundary=boundary,
    )
    n_c, n_t = control.n, treatment.n
    if n_c < 2 or n_t < 2 or control.sy == 0.0 or treatment.sy == 0.0:
        return unmeasured, None
    ratio_c = control.sx / control.sy
    ratio_t = treatment.sx / treatment.sy
    ybar = (control.sy + treatment.sy) / (n_c + n_t)
    if ybar == 0.0:
        return unmeasured, None
    within = residual_squares(control, ratio_c) + residual_squares(treatment, ratio_t)
    pooled = within / (n_c + n_t - 2) / (ybar * ybar)
    variance = pooled * (1.0 / n_c + 1.0 / n_t)
    if not variance > 0.0:
        return unmeasured, None
    mixing = tau_squared * pooled
    delta = ratio_t - ratio_c
    z = delta / math.sqrt(variance)
    log_lambda = 0.5 * math.log(variance / (variance + mixing)) + mixing * z**2 / (
        2.0 * (variance + mixing)
    )
    lambda_ratio = math.exp(min(log_lambda, _LOG_FLOAT_MAX))
    msprt = MSPRTResult(
        lambda_ratio=lambda_ratio,
        always_valid_p_value=min(1.0, 1.0 / lambda_ratio),
        can_stop=lambda_ratio >= boundary,
        evidence_strength=SequentialTestingService._classify_evidence(
            lambda_ratio, boundary
        ),
        boundary=boundary,
    )
    half_width = SequentialTestingService.confidence_sequence_half_width(
        variance, mixing, alpha
    )
    lower, upper = delta - half_width, delta + half_width
    return msprt, ConfidenceSequence(
        lower=lower,
        upper=upper,
        width=upper - lower,
        sample_size=n_c + n_t,
        point=delta,
    )
