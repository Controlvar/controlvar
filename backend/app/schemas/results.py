"""
Pydantic v2 schemas for the experiment results API (EP-016).

This module defines all request/response schemas for the Analytics &
Experiment Results Engine, including per-variant statistics, metric
aggregations, time-series data, sample-size calculations, and the
top-level experiment results response.
"""

from datetime import datetime
from enum import Enum
from typing import Annotated, Dict, List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.app.schemas.bayesian import BayesianResultsResponse
from backend.app.schemas.dimensional import DimensionalBreakdownResponse
from backend.app.schemas.sequential import SequentialTestingResponse
from backend.app.schemas.variance_reduction import (
    WINSORIZATION_FIELD_DESCRIPTION,
    WinsorizationResult,
)

# ---------------------------------------------------------------------------
# SRMResult (sample-ratio mismatch)
# ---------------------------------------------------------------------------


class SRMResult(BaseModel):
    """Sample-ratio-mismatch check of assignment counts vs. traffic allocation.

    A Pearson chi-square goodness-of-fit test of the observed per-variant
    assignment counts against the counts implied by each variant's
    ``traffic_allocation``.  ``warning`` is ``True`` when ``p_value`` is below
    0.001, in which case the randomisation is suspect and the per-metric
    results should not be trusted.

    Only reported for experiments with a fixed allocation.  A multi-armed
    bandit reallocates traffic deliberately (from ``BanditState`` weights,
    which are never written back to ``traffic_allocation``), so the whole
    block is ``null`` there rather than a permanent false alarm.

    Caveat: an allocation edited while the experiment was running is still
    tested against its *current* split, so the counts accumulated under the
    old split can trip the warning.
    """

    model_config = ConfigDict(from_attributes=True)

    chi2: float = Field(..., ge=0.0, description="Pearson chi-square statistic.")
    p_value: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="Upper-tail probability with (variants - 1) degrees of freedom.",
    )
    warning: bool = Field(
        ...,
        description="True when p_value < 0.001 (the observed split does not match the allocation).",
    )
    expected: Dict[str, float] = Field(
        default_factory=dict,
        description="Expected assignment count per variant id, from traffic_allocation.",
    )
    observed: Dict[str, int] = Field(
        default_factory=dict,
        description="Observed assignment count per variant id.",
    )
    population: Optional[Literal["assigned", "activated"]] = Field(
        None,
        description=(
            "Beta.  For an experiment with an activation event, whose split "
            "this block shows: the check runs on the assigned and on the "
            "activated users, and warning is true when either fails.  "
            "'assigned' when that one fails, or when nobody has activated "
            "yet; else 'activated'.  null without an activation event."
        ),
    )


class ActivationVariant(BaseModel):
    """One variant's users, assigned and activated (#2599, beta)."""

    model_config = ConfigDict(from_attributes=True)

    variant_id: str = Field(..., description="The variant.")
    variant_name: str = Field(..., description="The variant's name.")
    is_control: bool = Field(..., description="Whether it is the control.")
    assigned_users: int = Field(..., ge=0, description="Users assigned to it.")
    activated_users: int = Field(
        ...,
        ge=0,
        description=(
            "Those of them who sent the activation event at or after their "
            "assignment: the variant's sample_size."
        ),
    )


class ActivationResult(BaseModel):
    """Whom the results of an experiment with an activation event count
    (#2599, beta)."""

    model_config = ConfigDict(from_attributes=True)

    event_name: str = Field(..., description="The activation event.")
    assigned_users: int = Field(..., ge=0, description="Users assigned, in all.")
    activated_users: int = Field(
        ...,
        ge=0,
        description=(
            "Users who activated, in all.  The others are left out of every "
            "metric; an experiment guardrail still reads them."
        ),
    )
    variants: List[ActivationVariant] = Field(
        ..., description="The same two counts per variant."
    )


# ---------------------------------------------------------------------------
# Enumerations
# ---------------------------------------------------------------------------


class RecommendationAction(str, Enum):
    """Decision recommendation for an experiment after analysis.

    SHIP_VARIANT    - A treatment variant has won; ship it.
    KEEP_CONTROL    - No variant beat the control; keep the status quo.
    CONTINUE_TESTING - Results are directional but not yet conclusive.
    INCONCLUSIVE    - Results are mixed or otherwise uninterpretable.
    """

    SHIP_VARIANT = "SHIP_VARIANT"
    KEEP_CONTROL = "KEEP_CONTROL"
    CONTINUE_TESTING = "CONTINUE_TESTING"
    INCONCLUSIVE = "INCONCLUSIVE"


class CorrectionMethod(str, Enum):
    """Multiple-comparison correction method applied to p-values.

    NONE               - No correction applied (raw p-values).
    BONFERRONI         - Conservative family-wise error rate control.
    BENJAMINI_HOCHBERG - False discovery rate (FDR) control; less conservative.
    """

    NONE = "none"
    BONFERRONI = "bonferroni"
    BENJAMINI_HOCHBERG = "benjamini_hochberg"


class EffectSizeLabel(str, Enum):
    """Qualitative label for the magnitude of an effect size.

    Based on Cohen's conventional thresholds (h or d):
      NEGLIGIBLE - |d| < 0.2
      SMALL      - 0.2 <= |d| < 0.5
      MEDIUM     - 0.5 <= |d| < 0.8
      LARGE      - |d| >= 0.8
    """

    NEGLIGIBLE = "negligible"
    SMALL = "small"
    MEDIUM = "medium"
    LARGE = "large"


class StatisticalTest(str, Enum):
    """Statistical test used when computing significance for a variant result.

    FISHER_EXACT       - Fisher's exact test (small-sample conversion data).
    Z_TEST_PROPORTIONS - Two-proportion z-test (large-sample conversions).
    WELCH_T_TEST       - Welch's t-test, on per-variant sums alone (a
                         warehouse mean run).
    PERMUTATION_T_TEST - A permutation test of Welch's t statistic on each
                         user's value: a revenue, count, duration or custom
                         metric in /results, from engine 1.13.0.
    PERMUTATION_RATIO_TEST - A permutation test of the difference of two
                         ratios of totals over its delta-method standard
                         error, each user keeping their own numerator and
                         denominator totals: a ratio metric (beta), from
                         engine 1.28.0.
    """

    FISHER_EXACT = "fisher_exact"
    Z_TEST_PROPORTIONS = "z_test_proportions"
    WELCH_T_TEST = "welch_t_test"
    PERMUTATION_T_TEST = "permutation_t_test"
    PERMUTATION_RATIO_TEST = "permutation_ratio_test"


# ---------------------------------------------------------------------------
# VariantResult
# ---------------------------------------------------------------------------


class VariantResult(BaseModel):
    """Statistical results for a single variant on a single metric.

    Contains all per-variant statistics produced by the analysis engine,
    including sample counts, point estimates, confidence intervals,
    significance tests, and effect-size characterisation.

    For the control variant, fields that represent a comparison vs. the
    control (``p_value``, ``adjusted_p_value``, ``relative_improvement_pct``,
    ``effect_size``, ``effect_size_label``, ``power``,
    ``statistical_test_used``, ``absolute_difference`` and its interval,
    ``relative_improvement_pct_ci``, ``incremental_impact`` and its
    interval) are ``None``.

    The metric's ``analysis`` says what ``mean`` is.  For a metric analysed
    as a proportion (a conversion metric) ``mean`` is the share of the
    variant's users who converted, in [0, 1].  For a revenue, count, duration
    or custom metric (``analysis`` ``"mean"``) it is the mean per assigned
    user of each user's value, 0 for a user with none: for a count metric the
    number of the metric's events they sent, otherwise the total of those
    events' value.  ``conversions`` is the number of users who converted
    either way.
    """

    model_config = ConfigDict(from_attributes=True)

    variant_id: UUID = Field(..., description="Unique identifier of the variant.")
    variant_name: str = Field(..., description="Human-readable name of the variant.")
    is_control: bool = Field(
        ...,
        description="True when this is the control (baseline) variant.",
    )
    sample_size: Annotated[int, Field(ge=0)] = Field(
        ...,
        description=(
            "Number of unique users assigned to this variant; with an "
            "activation event (beta), those of them who sent it."
        ),
    )
    conversions: Optional[int] = Field(
        None,
        description=(
            "Number of assigned users (with an activation event, beta, of "
            "activated users) with at least one conversion event; a "
            "user who converts several times counts once, so this never "
            "exceeds sample_size.  For a metric analysed as a mean too: the "
            "users who sent the metric's event, whatever its value."
        ),
    )
    mean: float = Field(
        ...,
        description=(
            "When the metric's analysis is 'proportion': the share of the "
            "variant's users who converted, in [0, 1].  When it is 'mean' (a "
            "revenue, count, duration or custom metric): the mean per "
            "assigned user of each user's value, 0 for a user with none: for "
            "a count metric the number of the metric's events they sent, "
            "otherwise the total of those events' value.  When it is 'ratio' "
            "(beta): numerator_total / denominator_total, the ratio of the "
            "totals (not a mean of each user's own ratio); when "
            "denominator_total is 0 no ratio is computed and this 0 is not "
            "one, so read denominator_total first."
        ),
    )
    std_dev: Optional[float] = Field(
        None,
        description=(
            "Standard deviation of one user's outcome: sqrt(mean * (1 - mean)) "
            "for a proportion, the sample standard deviation of the per-user "
            "values for a mean.  None when the variant has no users, or for "
            "a mean when it has fewer than 2.  For a ratio (beta): the sample "
            "standard deviation (ddof 1) of each user's linearised value, "
            "(numerator - mean * denominator) / (denominator_total / "
            "sample_size), so the ratio's standard error is std_dev / "
            "sqrt(sample_size); None with fewer than 2 users or a "
            "denominator_total of 0."
        ),
    )
    confidence_interval: tuple[float, float] = Field(
        ...,
        description=(
            "Two-sided confidence interval as (lower, upper).  "
            "Its level is the response's confidence_level: the one the "
            "request sent, otherwise the experiment's stored level.  A "
            "variant with too few users for one (none, or fewer than 2 for a "
            "mean) has (mean, mean)."
        ),
    )
    p_value: Optional[float] = Field(
        None,
        description=(
            "Unadjusted p-value from the chosen statistical test "
            "(statistical_test_used).  For a mean, the permutation test's: "
            "twice the smaller tail over the observed assignment and the "
            "permutations, a multiple of 2 / (permutations + 1), so at least "
            "0.001 with one treatment.  None for the control variant."
        ),
    )
    adjusted_p_value: Optional[float] = Field(
        None,
        description=(
            "p-value after applying the experiment-level multiple-comparison "
            "correction method.  None for the control variant or when "
            "correction_method is NONE."
        ),
    )
    is_significant: bool = Field(
        ...,
        description=(
            "True when the adjusted (or raw, if no correction) p-value is "
            "below the significance threshold 1 - confidence_level, the same "
            "level as confidence_interval.  For a mean it follows the "
            "permutation test, not absolute_difference_ci."
        ),
    )
    effect_size: Optional[float] = Field(
        None,
        description=(
            "Standardised effect size: Cohen's h for conversion metrics, "
            "Cohen's d for continuous metrics.  None for the control variant."
        ),
    )
    effect_size_label: Optional[EffectSizeLabel] = Field(
        None,
        description=(
            "Qualitative label derived from the Cohen's convention thresholds.  "
            "None for the control variant."
        ),
    )
    relative_improvement_pct: Optional[float] = Field(
        None,
        description=(
            "Relative change in the metric mean compared with the control, "
            "expressed as a percentage: ((variant_mean - control_mean) / "
            "control_mean) * 100.  The sign is the raw change whatever the "
            "metric's direction: when the metric's lower_is_better is true, a "
            "negative value is the good direction.  None for the control "
            "variant, and for a mean when the control's mean is 0."
        ),
    )
    power: Optional[float] = Field(
        None,
        description=(
            "Achieved statistical power (1 - beta) for detecting the observed "
            "effect at the configured significance level.  None for the control "
            "variant."
        ),
    )
    statistical_test_used: Optional[StatisticalTest] = Field(
        None,
        description=(
            "The statistical test that produced p_value: permutation_t_test "
            "for a mean in /results (welch_t_test before engine 1.13.0, and "
            "for a mean computed from per-variant sums alone, as a warehouse "
            "run is), fisher_exact for a proportion.  None for the control "
            "variant and for a variant that was not compared."
        ),
    )
    absolute_difference: Optional[float] = Field(
        None,
        description=(
            "This variant's mean minus the control's, in the unit of mean.  "
            "When the metric's analysis is 'proportion': the difference of the "
            "shares of users who converted, each computed as conversions / "
            "sample_size (0.012 is 1.2 percentage points).  When it is 'mean': "
            "the difference per assigned user.  None for the control; for a "
            "proportion, when either variant has no users; for a mean, when "
            "either variant has fewer than 2 users."
        ),
    )
    absolute_difference_ci: Optional[tuple[float, float]] = Field(
        None,
        description=(
            "Two-sided confidence interval of absolute_difference as (lower, "
            "upper), at the response's confidence_level and not adjusted for "
            "multiple comparisons.  For a proportion, Newcombe's hybrid score "
            "interval, built from each variant's Wilson score interval; for a "
            "mean, the Welch-Satterthwaite interval; for a ratio (beta), the "
            "difference plus or minus the normal critical value times the "
            "square root of the sum of the two variants' squared delta-method "
            "standard errors, while is_significant follows the permutation "
            "test.  is_significant is "
            "decided by statistical_test_used on adjusted_p_value (p_value "
            "when no correction applies), not by this interval: with two or "
            "more treatments, or a funnel's steps, under a correction the "
            "interval can exclude 0 on "
            "a variant that is not significant; for a proportion near the "
            "threshold the interval and Fisher's exact test can disagree "
            "either way; and for a mean the interval is Welch's while the "
            "test is the permutation test, so they can disagree either way, "
            "most often when the variants' sizes are very different.  "
            "relative_improvement_pct_ci and "
            "incremental_impact_ci, when not None, contain 0 exactly when "
            "this interval does.  None when absolute_difference is None; for "
            "a mean, also when neither variant's per-user values vary.  For a "
            "proportion with users in both variants it is never None: 0 of "
            "20 against 0 of 20 gives (-0.161, 0.161)."
        ),
    )
    relative_improvement_pct_ci: Optional[tuple[float, float]] = Field(
        None,
        description=(
            "Two-sided confidence interval of relative_improvement_pct as "
            "(lower, upper), in percent, at the response's confidence_level "
            "and not adjusted for multiple comparisons.  It is the MOVER-R "
            "interval of the ratio of this variant's mean to the control's, "
            "from the same per-variant limits as absolute_difference_ci "
            "(Wilson score limits for a proportion; for a mean, each mean "
            "plus or minus Welch's critical value times its standard error, "
            "which is Fieller's interval), so it contains 0 exactly when "
            "absolute_difference_ci does.  None for the control and when "
            "absolute_difference_ci is None.  For a proportion the ratio is "
            "taken over values of 0 and above, so the lower end is never "
            "below -100%, and the interval is None only when the control has "
            "no conversions; it can be wide: a treatment with 6 converting "
            "users out of 200 against a control with 2 out of 200 gives -34.2% "
            "to +1,206.3% at 0.95.  For a mean it is also None when the control's mean is 0, "
            "and when the control's mean plus or minus Welch's critical value "
            "times its standard error reaches 0, where Fieller's set of "
            "ratios is unbounded."
        ),
    )
    incremental_impact: Optional[float] = Field(
        None,
        description=(
            "absolute_difference times this variant's sample_size: how much "
            "more (or, when negative, less) this variant's assigned users had "
            "than as many users at the control's mean.  When the metric's "
            "analysis is 'proportion', converting users; when it is 'mean', "
            "the total of the users' values (see mean), in the unit they were "
            "sent in.  A plain number: no currency or unit is read or added, "
            "and nothing is projected beyond this variant's own assigned "
            "users.  None for the control and when absolute_difference is "
            "None, and for a ratio metric, whose difference times the users "
            "is no total."
        ),
    )
    incremental_impact_ci: Optional[tuple[float, float]] = Field(
        None,
        description=(
            "absolute_difference_ci times this variant's sample_size, as "
            "(lower, upper): at the response's confidence_level and not "
            "adjusted for multiple comparisons.  None when "
            "absolute_difference_ci is None."
        ),
    )
    open_window_users: Optional[int] = Field(
        None,
        description=(
            "Beta.  When the metric has a conversion window or a delay: how "
            "many of this variant's assigned users had less than the full "
            "window (its delay included; a retention metric leaves them out of "
            "its sample_size), counted "
            "when the experiment's counting stopped (its end_date once it is "
            "completed, or archived with an end_date no later than "
            "computed_at) or at computed_at while it is a draft or active.  "
            "Their conversions so far are counted.  None when the "
            "metric has no window, and when the experiment is paused or "
            "archived without such an end_date: events sent then are not "
            "counted, and when counting stopped is not recorded."
        ),
    )
    numerator_total: Optional[float] = Field(
        None,
        description=(
            "Beta.  For a ratio metric (analysis 'ratio'): the total of the "
            "numerator over the variant's users, the number of its events or "
            "the total of their values (each within the event value bound); "
            "mean is numerator_total / denominator_total.  None for every "
            "other metric."
        ),
    )
    denominator_total: Optional[float] = Field(
        None,
        description=(
            "Beta.  For a ratio metric: the total of the denominator over the "
            "variant's users, counted as numerator_total is.  When it is 0 the "
            "variant's ratio is not computed: mean is 0, the interval is "
            "(0, 0) and nothing is compared.  None for every other metric."
        ),
    )

    @field_validator("p_value", "adjusted_p_value", mode="before")
    @classmethod
    def validate_p_value_range(cls, v: Optional[float]) -> Optional[float]:
        """Validate that p-values are either None or in [0.0, 1.0]."""
        if v is None:
            return v
        if not (0.0 <= v <= 1.0):
            raise ValueError(f"p-value must be in the range [0.0, 1.0], got {v!r}.")
        return v


# ---------------------------------------------------------------------------
# MetricResult
# ---------------------------------------------------------------------------


class FunnelStepVariantResult(VariantResult):
    """One variant at one step of a funnel (beta): ``mean`` is the share of its
    assigned users who did the step, compared with the control's."""

    share_of_previous_step: Optional[float] = Field(
        None,
        description=(
            "Beta.  The variant's users who did this step over those who did the "
            "step before it.  Not a randomised comparison: the variant also "
            "changes who does the step before, so this has no p-value and no "
            "interval, and it can fall while the step's share of assigned users "
            "rises.  None for the first step, and when nobody did the step "
            "before."
        ),
    )


class FunnelStepResult(BaseModel):
    """One step of a funnel metric (beta), each variant's share of assigned
    users compared with the control's."""

    model_config = ConfigDict(from_attributes=True)

    step: int = Field(..., description="The step's place, from 1.")
    event_name: str = Field(..., description="The step's event.")
    variants: List[FunnelStepVariantResult] = Field(
        ...,
        description=(
            "Per variant: conversions is the assigned users who did this step "
            "and every step before it, in order, and mean their share of "
            "sample_size, the variant's assigned users."
        ),
    )


class MetricResult(BaseModel):
    """Aggregated results for one metric across all experiment variants.

    Holds the per-variant ``VariantResult`` objects together with summary
    flags that indicate whether the experiment produced a statistically
    significant winner for this metric.
    """

    model_config = ConfigDict(from_attributes=True)

    metric_id: UUID = Field(
        ..., description="Unique identifier of the metric definition."
    )
    metric_name: str = Field(..., description="Human-readable name of the metric.")
    metric_type: str = Field(
        ...,
        description=(
            "Metric category: one of 'conversion', 'revenue', 'count', "
            "'duration', 'custom', 'retention' (beta: compared as a share "
            "of users, analysis 'proportion'), 'ratio' (beta: analysis "
            "'ratio') or 'funnel' (beta: analysis 'funnel')."
        ),
    )
    is_primary: bool = Field(
        ...,
        description=(
            "True when this is the primary (decision) metric for the experiment."
        ),
    )
    lower_is_better: bool = Field(
        False,
        description=(
            "The metric definition's lower_is_better: true when a decrease is "
            "the good direction (errors, latency, uninstalls).  "
            "winning_variant_id, and for the primary metric the summary's "
            "recommendation and the Bayesian decision, follow it.  False when "
            "the definition does not set it."
        ),
    )
    analysis: Literal["proportion", "mean", "ratio", "funnel"] = Field(
        "proportion",
        description=(
            "How the variants are compared.  'mean' for a revenue, count, "
            "duration or custom metric: the mean per assigned user (see "
            "VariantResult.mean), compared with a permutation test of Welch's "
            "t statistic (statistical_test_used permutation_t_test; engines "
            "before 1.13.0 used Welch's t-test).  'proportion' "
            "for a conversion metric: the share of users who converted, "
            "compared with Fisher's exact test; and for a retention metric "
            "(beta): the share of users retained, among those whose window "
            "has closed.  'ratio' for a ratio metric (beta): each variant's "
            "numerator_total / denominator_total over every assigned user (a "
            "user with no denominator event counts in sample_size), its "
            "interval the per-arm delta-method interval, compared with a "
            "permutation test of the difference over its standard error "
            "(statistical_test_used permutation_ratio_test); it is not "
            "winsorized, and absolute_difference is in the ratio's unit.  "
            "'funnel' for a funnel metric (beta): the share of assigned users "
            "who did its last step, every step before it done first and in "
            "order, compared as a proportion is; funnel_steps has each step.  A "
            "metric that is not analysed (unavailable_reason) has no "
            "variants: this is 'mean' when its type is a revenue, "
            "count, duration or custom metric, else 'proportion'."
        ),
    )
    unavailable_reason: Optional[
        Literal[
            "metric_kind_not_analysed",
            "metric_definition_lost",
            "metric_window_not_computed",
            "activation_event_not_applied",
        ]
    ] = Field(
        None,
        description=(
            "Beta.  Why this metric is not analysed here, or null: "
            "metric_kind_not_analysed (a kind this version of the server "
            "does not analyse, such as one stored by a newer version), "
            "metric_definition_lost (an older version saved or cloned it "
            "without its definition: edit it again), "
            "metric_window_not_computed (a lookback or retention window while "
            "the experiment is paused, or archived without an end_date), or "
            "activation_event_not_applied (the experiment has an activation "
            "event and this metric names no event to count from it).  Such "
            "a metric has no variants and is never a winner; the other "
            "metrics are answered as usual."
        ),
    )
    winsorization: Optional[WinsorizationResult] = Field(
        None, description=WINSORIZATION_FIELD_DESCRIPTION
    )
    conversion_window_hours: Optional[int] = Field(
        None,
        description=(
            "Beta.  The metric's conversion window, in hours (1 to 8760): only "
            "events within this many hours of each user's assignment are "
            "counted, for conversions and values alike.  None when the metric "
            "has no window, and every event the metric matches is counted."
        ),
    )
    delay_hours: Optional[int] = Field(
        None,
        description=(
            "Beta.  The metric's delay, in hours: its window starts this long "
            "after each user's assignment.  None when it has none."
        ),
    )
    lookback_hours: Optional[int] = Field(
        None,
        description=(
            "Beta.  The metric's lookback, in hours: only the events in this "
            "many hours before the experiment's counting stopped are counted.  "
            "None when it has none."
        ),
    )
    variants: List[VariantResult] = Field(
        ...,
        description="Per-variant statistical results, one entry per variant.",
    )
    funnel_steps: Optional[List[FunnelStepResult]] = Field(
        None,
        description=(
            "Beta.  For a funnel metric (analysis 'funnel'): each of its steps, "
            "in order; the last one's variants are the metric's own.  A "
            "correction method adjusts the p-values of every step and every "
            "treatment together, the metric's own included.  None for every "
            "other metric."
        ),
    )
    has_significant_result: bool = Field(
        ...,
        description=(
            "True when at least one non-control variant has is_significant=True "
            "for this metric."
        ),
    )
    winning_variant_id: Optional[UUID] = Field(
        None,
        description=(
            "ID of the variant with the best significant result in the "
            "metric's direction (the lowest when lower_is_better is true, "
            "else the highest), or None if no variant is significantly better "
            "than the control."
        ),
    )

    @property
    def control_variant(self) -> Optional[VariantResult]:
        """Return the control VariantResult, or None if not present."""
        for variant in self.variants:
            if variant.is_control:
                return variant
        return None


# ---------------------------------------------------------------------------
# The decision of an experiment with decision criteria (#2598)
# ---------------------------------------------------------------------------


class DecisionTargetEffect(BaseModel):
    """The smallest effect worth shipping, in the lead metric's improvement
    direction."""

    model_config = ConfigDict(from_attributes=True)

    kind: Literal["relative", "absolute"] = Field(
        ...,
        description=(
            "relative: a fraction of the control's mean (0.05 is +5%); "
            "absolute: the lead metric's own unit (a share for a conversion "
            "metric, 0.005 is half a percentage point)."
        ),
    )
    value: float = Field(..., gt=0, description="The size, above 0.")


class DecisionCriteriaRead(BaseModel):
    """The criteria the decision was made against, as stored with the
    experiment (``decision_criteria``)."""

    model_config = ConfigDict(from_attributes=True)

    target_effect: Optional[DecisionTargetEffect] = Field(
        None,
        description=(
            "The target effect, or null: then a treatment reaches it by being "
            "significantly better than the control."
        ),
    )
    min_runtime_days: int = Field(
        ...,
        ge=0,
        le=365,
        description="The minimum runtime in calendar days, pauses included.",
    )


class DecisionReason(BaseModel):
    """One check behind the decision.

    ``observed``, ``required`` and ``interval`` are in ``unit``. For
    ``effect`` they are the difference, treatment minus control (with a
    relative target, as a fraction of the control's mean), so for a metric
    where lower is better ``required`` is below 0.
    """

    model_config = ConfigDict(from_attributes=True)

    code: Literal["sample_ratio", "guardrail", "runtime", "sample_size", "effect"] = (
        Field(
            ...,
            description=(
                "sample_ratio: the assignment split; guardrail: one guardrail "
                "of the experiment's metrics; runtime: the minimum runtime; "
                "sample_size: every variant at the lead metric's minimum "
                "sample size; effect: one treatment against the target."
            ),
        )
    )
    status: Literal["met", "not_met", "not_assessed"] = Field(
        ...,
        description=(
            "not_assessed: the check could not be made (an effect that "
            "sequential testing does not compare, or no interval to read)."
        ),
    )
    metric_id: Optional[UUID] = Field(
        None, description="The metric the check reads, where it reads one."
    )
    variant_id: Optional[UUID] = Field(
        None,
        description=(
            "The treatment of an effect, or the variant with the fewest users "
            "for sample_size."
        ),
    )
    observed: Optional[float] = Field(None, description="What was measured.")
    required: Optional[float] = Field(
        None, description="What the check needs, in the same unit."
    )
    missing: Optional[str] = Field(
        None,
        description="What is missing, in words; null when the check is met.",
    )
    unit: Optional[
        Literal["relative", "absolute", "ratio", "days", "users", "p_value", "percent"]
    ] = Field(
        None,
        description=(
            "The unit of observed, required and interval. ratio (beta): the "
            "difference of a ratio lead metric's ratio of totals, in its own "
            "unit, where any other lead's reads absolute."
        ),
    )
    interval: Optional[tuple[float, float]] = Field(
        None,
        description=(
            "An effect's interval of the difference, treatment minus control; "
            "with sequential testing, the results' "
            "sequential_testing.confidence_sequence."
        ),
    )
    interval_source: Optional[Literal["fixed_horizon", "always_valid"]] = Field(
        None,
        description=(
            "fixed_horizon: the metric result's interval; always_valid: the "
            "sequential analysis's confidence sequence."
        ),
    )
    ready_at: Optional[datetime] = Field(
        None,
        description=(
            "runtime: when a running experiment reaches its minimum runtime (UTC)."
        ),
    )
    checked_at: Optional[datetime] = Field(
        None, description="guardrail: when the guardrail was last checked (UTC)."
    )
    sentence: str = Field(..., description="The check in one sentence.")


class DecisionBlock(BaseModel):
    """How an experiment with decision criteria was decided.

    The verdict is the summary's ``recommendation`` and the deciding reason's
    sentence its ``recommendation_reason``. Null for an experiment without
    criteria, whose recommendation is the engine's own.
    """

    model_config = ConfigDict(from_attributes=True)

    criteria: Optional[DecisionCriteriaRead] = Field(
        None,
        description=(
            "The criteria decided against; null when the stored criteria "
            "cannot be read (the verdict is then INCONCLUSIVE)."
        ),
    )
    verdict: RecommendationAction = Field(
        ..., description="Equals the summary's recommendation."
    )
    variant_id: Optional[UUID] = Field(
        None, description="The variant to ship, for SHIP_VARIANT; else null."
    )
    deciding_reason: Optional[int] = Field(
        None,
        ge=0,
        description=(
            "The index in reasons of the check that decided the verdict; null "
            "when the decision could not be made."
        ),
    )
    evaluated_at: datetime = Field(
        ..., description="When the decision was made (UTC): the results' computed_at."
    )
    reasons: List[DecisionReason] = Field(
        default_factory=list,
        description=(
            "Every check, in this order: sample_ratio, each guardrail, runtime, "
            "sample_size, each treatment's effect."
        ),
    )


# ---------------------------------------------------------------------------
# ExperimentSummary
# ---------------------------------------------------------------------------


class ExperimentSummary(BaseModel):
    """High-level summary of an experiment's overall performance.

    Provides aggregate counts and the engine's recommendation, allowing
    consumers to present a quick decision overview without inspecting
    individual metric results.
    """

    model_config = ConfigDict(from_attributes=True)

    total_users: int = Field(
        ...,
        description=(
            "Total unique users enrolled across all variants; with an "
            "activation event (beta), those who sent it."
        ),
    )
    total_events: int = Field(
        ...,
        description=(
            "Total metric-relevant events recorded across all variants, "
            "whoever sent them (an activation event does not change it)."
        ),
    )
    total_conversions: Optional[int] = Field(
        None,
        description=(
            "Number of assigned users, across all variants, with at least one "
            "conversion event on any metric (every step, for a funnel); each "
            "user counts once.  None "
            "when the experiment has no conversion metric."
        ),
    )
    duration_days: Optional[int] = Field(
        None,
        description=(
            "Number of calendar days the experiment has been (or was) running.  "
            "None when start_date is not yet known."
        ),
    )
    has_winner: bool = Field(
        ...,
        description=(
            "True when at least one variant achieved significance on the primary "
            "metric."
        ),
    )
    winning_variant_id: Optional[UUID] = Field(
        None,
        description=(
            "ID of the winning variant on the primary metric, or None if no "
            "winner was found."
        ),
    )
    recommendation: RecommendationAction = Field(
        ...,
        description="The engine's recommended action for this experiment.",
    )
    recommendation_reason: str = Field(
        ...,
        description=("Human-readable explanation of why this recommendation was made."),
    )
    decision: Optional[DecisionBlock] = Field(
        None,
        description=(
            "Beta. For an experiment with decision criteria, how the "
            "recommendation was decided from them. Null without criteria, and "
            "for a segment's results."
        ),
    )


# ---------------------------------------------------------------------------
# ExperimentResultsResponse
# ---------------------------------------------------------------------------


class ExperimentResultsResponse(BaseModel):
    """Top-level response schema for the experiment results endpoint.

    Returned by ``GET /api/v1/experiments/{experiment_id}/results``.
    Contains experiment metadata, analysis configuration, a high-level
    summary, and the full per-metric breakdown.
    """

    model_config = ConfigDict(from_attributes=True)

    experiment_id: UUID = Field(
        ...,
        description="Unique identifier of the experiment.",
    )
    experiment_name: str = Field(
        ...,
        description="Human-readable name of the experiment.",
    )
    status: str = Field(
        ...,
        description=(
            "Current lifecycle status of the experiment: 'draft', 'active', "
            "'paused', 'completed', or 'archived'."
        ),
    )
    start_date: Optional[datetime] = Field(
        None,
        description="UTC timestamp when the experiment started, or None if not yet started.",
    )
    end_date: Optional[datetime] = Field(
        None,
        description="UTC timestamp when the experiment ended, or None if still running.",
    )
    confidence_level: Annotated[float, Field(ge=0.80, le=0.99)] = Field(
        default=0.95,
        description=(
            "Statistical confidence level used for significance testing and "
            "confidence interval construction.  Must be in [0.80, 0.99]."
        ),
    )
    correction_method: CorrectionMethod = Field(
        default=CorrectionMethod.NONE,
        description=(
            "Multiple-comparison correction method applied when there are "
            "multiple metrics or variants."
        ),
    )
    sample_size_adequate: bool = Field(
        ...,
        description=(
            "True when every variant has reached the minimum required sample "
            "size for the configured power and effect size targets."
        ),
    )
    computed_at: datetime = Field(
        ...,
        description="UTC timestamp at which these results were computed.",
    )
    summary: ExperimentSummary = Field(
        ...,
        description="High-level experiment summary and recommendation.",
    )
    metrics: List[MetricResult] = Field(
        ...,
        description="Full per-metric statistical results.",
    )

    # EP-021: Sequential testing (backward compatible — null for non-sequential)
    sequential_testing: Optional[SequentialTestingResponse] = Field(
        None,
        description=(
            "Sequential testing analysis data (mSPRT, confidence sequences, "
            "evidence trajectory). Null when sequential testing is not enabled."
        ),
    )

    # Issue #28: Dimensional breakdown (backward compatible — null when not requested)
    breakdown: Optional[DimensionalBreakdownResponse] = Field(
        None,
        description=(
            "Dimensional breakdown of results by user segment. "
            "Populated only when the ?breakdown=<dimension> query parameter is supplied."
        ),
    )

    # EP-035 Batch 2: Bayesian results (backward compatible — null when not enabled)
    bayesian_results: Optional[BayesianResultsResponse] = Field(
        None,
        description=(
            "Bayesian inference results including posterior distributions, "
            "probability to be best, expected loss, and stopping decision. "
            "Null when bayesian_enabled=False on the experiment."
        ),
    )

    # P0 statistical credibility: sample-ratio mismatch (null when undefined)
    srm: Optional[SRMResult] = Field(
        None,
        description=(
            "Sample-ratio-mismatch chi-square test of assignment counts against "
            "the variants' traffic allocation. Null when the experiment has fewer "
            "than two allocated variants, has no assignments yet, or allocates "
            "traffic adaptively (optimization_type other than 'fixed'), where the "
            "bandit's own weights — not traffic_allocation — decide the split."
        ),
    )

    # #2599: whom these results count (null without an activation event)
    activation: Optional[ActivationResult] = Field(
        None,
        description=(
            "Beta.  The experiment's activation event, and how many of the "
            "assigned users sent it, in all and per variant.  These results "
            "count those users only, each from their first activation.  null "
            "when the experiment has no activation event."
        ),
    )

    @field_validator("confidence_level", mode="before")
    @classmethod
    def validate_confidence_level(cls, v: float) -> float:
        """Validate that confidence_level is in the range [0.80, 0.99]."""
        if not (0.80 <= v <= 0.99):
            raise ValueError(
                f"confidence_level must be between 0.80 and 0.99 inclusive, got {v!r}."
            )
        return v


# ---------------------------------------------------------------------------
# DailyDataPoint
# ---------------------------------------------------------------------------


class DailyDataPoint(BaseModel):
    """A single day's worth of metric observations for one variant.

    Used both for raw daily snapshots (``VariantTimeSeries.values``) and
    for running cumulative totals (``VariantTimeSeries.cumulative``).
    """

    model_config = ConfigDict(from_attributes=True)

    date: str = Field(
        ...,
        description=(
            "Calendar date of this data point in ISO 8601 format: 'YYYY-MM-DD'."
        ),
        pattern=r"^\d{4}-\d{2}-\d{2}$",
    )
    sample_size: int = Field(
        ...,
        description=(
            "Number of users included in this data point.  With an activation "
            "event (beta), the users who activated that day (daily) or by that "
            "day (cumulative); an activation before the first day counts on "
            "the first day and one after the last on the last."
        ),
    )
    conversions: Optional[int] = Field(
        None,
        description=(
            "Number of users whose first conversion (for a revenue, count, "
            "duration or custom metric, first event) falls in this data point "
            "(daily), or users converted so far (cumulative)."
        ),
    )
    mean: float = Field(
        ...,
        description=(
            "For a conversion metric (analysis 'proportion'): the conversion "
            "rate, conversions over sample_size.  For a revenue, count, "
            "duration or custom metric (analysis 'mean'), from each user's "
            "value as GET /results reads it, users with none counted as 0: in "
            "cumulative, the total of the values of the users assigned by "
            "that day, from their events by that day, over those users, so "
            "the last point is the mean GET /results reports; in values, the "
            "day's increase in that total over the users assigned that day "
            "(0 when none were).  For a mean, an assignment or an event before "
            "the first day counts on the first day and one after the last on "
            "the last, and a user's events count from the day they were "
            "assigned."
        ),
    )


# ---------------------------------------------------------------------------
# VariantTimeSeries
# ---------------------------------------------------------------------------


class VariantTimeSeries(BaseModel):
    """Time-series data for a single variant on a single metric.

    Provides both a daily view (``values``) and a running cumulative view
    (``cumulative``) so that consumers can render both chart types without
    additional computation.
    """

    model_config = ConfigDict(from_attributes=True)

    variant_id: UUID = Field(..., description="Unique identifier of the variant.")
    variant_name: str = Field(..., description="Human-readable name of the variant.")
    is_control: bool = Field(
        ...,
        description="True when this is the control (baseline) variant.",
    )
    values: List[DailyDataPoint] = Field(
        ...,
        description=(
            "Ordered list of daily metric observations, one entry per calendar "
            "day the experiment was active."
        ),
    )
    cumulative: List[DailyDataPoint] = Field(
        ...,
        description=(
            "Ordered list of cumulative metric totals, one entry per calendar "
            "day.  Each entry accumulates all observations from experiment start "
            "through that day."
        ),
    )


# ---------------------------------------------------------------------------
# DailyResultsResponse
# ---------------------------------------------------------------------------


class DailyResultsResponse(BaseModel):
    """Response schema for the experiment time-series endpoint.

    Returned by
    ``GET /api/v1/experiments/{experiment_id}/results/daily``.

    When ``metric_id`` is supplied, ``series`` contains data for that
    single metric; when omitted, the endpoint returns data for the primary
    metric (behaviour defined by the endpoint implementation).
    """

    model_config = ConfigDict(from_attributes=True)

    experiment_id: UUID = Field(
        ...,
        description="Unique identifier of the experiment.",
    )
    metric_id: Optional[UUID] = Field(
        None,
        description=(
            "Metric for which time-series data is returned.  None when the "
            "response covers the primary metric and the client did not filter "
            "by metric, except for a revenue, count, duration or custom "
            "metric (analysis 'mean'), whose series always names its metric."
        ),
    )
    analysis: Literal["proportion", "mean"] = Field(
        "proportion",
        description=(
            "How the metric is read, as GET /results names it: 'mean' for a "
            "revenue, count, duration or custom metric, whose points are "
            "means per assigned user (see DailyDataPoint.mean); 'proportion' "
            "for a conversion metric, whose points are conversion rates."
        ),
    )
    winsorization: Optional[WinsorizationResult] = Field(
        None,
        description=(
            WINSORIZATION_FIELD_DESCRIPTION + " Each user's total by each day is "
            "capped at the cap of every user's total by the last day."
        ),
    )
    series: List[VariantTimeSeries] = Field(
        ...,
        description="Per-variant time-series data, one entry per variant.",
    )


# ---------------------------------------------------------------------------
# SampleSizeResult
# ---------------------------------------------------------------------------


#: Why no required sample size could be computed (``unavailable_reason``).
SampleSizeUnavailableReason = Literal[
    "no_metric",
    "no_control_data",
    "no_control_conversions",
    "rate_at_boundary",
    "effect_out_of_range",
    "effect_too_small",
    "control_mean_zero",
    "control_std_dev_zero",
]

#: Why a fixed sample size is only a guide for this experiment.
SampleSizeGuideOnlyReason = Literal[
    "adaptive_allocation",
    "unequal_allocation",
    "sequential_testing",
    "bayesian",
]


class SampleSizeResult(BaseModel):
    """The planned sample size for an experiment, and how far it has got.

    Plans a two-sided test on the primary metric: the users each variant
    needs to detect a relative lift of ``mde`` over the baseline.  The MDE is
    the request's ``mde`` or, without one, the effect saved with the
    experiment (the primary metric's ``expected_effect``), or 0.05 when none
    was saved.  For a conversion metric the test is a two-proportion test,
    and the baseline is the request's ``baseline_conversion_rate`` or,
    without one, the rate observed in the control variant so far.  For a
    revenue, count, duration or custom metric (``analysed_as`` ``mean``) it
    is a two-sample z-test on the mean per assigned user, and the baseline is
    the request's ``baseline_mean`` and ``baseline_std_dev`` or, without
    them, the control's mean and standard deviation per assigned user so far.
    Every input used is returned with where it came from.

    When there is nothing to plan from yet (no metric, no control users, no
    control conversions, a control mean of 0) the answer is still 200: the
    required size and the achieved power are ``null`` and
    ``unavailable_reason`` says why.
    """

    model_config = ConfigDict(from_attributes=True)

    required_sample_size_per_variant: Optional[Annotated[int, Field(ge=1)]] = Field(
        ...,
        description=(
            "Users each variant needs to reach the target power at this MDE and "
            "confidence level. null when it cannot be computed; "
            "unavailable_reason says why."
        ),
    )
    current_sample_size_per_variant: int = Field(
        ...,
        description=(
            "Users assigned so far to the smallest variant (the conservative "
            "reference: every variant has at least this many); with an "
            "activation event (beta), its activated users."
        ),
    )
    is_adequate: bool = Field(
        ...,
        description=(
            "True when current_sample_size_per_variant >= "
            "required_sample_size_per_variant. False when the required size is "
            "null."
        ),
    )
    achieved_power: Optional[float] = Field(
        ...,
        description=(
            "Power (1 - beta) the smallest variant has reached to detect the "
            "planned MDE (not the observed effect). 0.0 with no users; null when "
            "the required size is null."
        ),
    )
    days_to_significance: Optional[int] = Field(
        None,
        description="Not estimated yet: always null.",
    )
    projected_completion_date: Optional[datetime] = Field(
        None,
        description="Not estimated yet: always null.",
    )
    baseline_rate: Optional[float] = Field(
        ...,
        description=(
            "Baseline conversion rate the plan starts from: the request's "
            "baseline_conversion_rate, or the control variant's observed rate. "
            "null when neither is available, and for a mean (analysed_as "
            "'mean'), whose baseline is baseline_mean."
        ),
    )
    mde: float = Field(
        ...,
        description=(
            "Minimum detectable effect planned for, relative to the baseline: "
            "0.05 means 12% -> 12.6%, or for a mean 12.40 -> 13.02. mde_source "
            "says where it came from."
        ),
    )
    mde_source: Literal["request", "experiment", "default"] = Field(
        "default",
        description=(
            "Where mde came from: 'request' (mde was sent), 'experiment' (the "
            "primary metric's expected_effect, saved with the experiment and "
            "above 0 and below 1) or 'default' (0.05: no usable effect was "
            "saved)."
        ),
    )
    confidence_level: float = Field(
        ...,
        description="Confidence level of the test being planned, in [0, 1].",
    )
    power_target: float = Field(
        ...,
        description="Target power (1 - beta) the required size is computed for.",
    )
    baseline_source: Optional[Literal["observed", "request"]] = Field(
        None,
        description=(
            "Where the baseline came from: 'request' (baseline_conversion_rate, "
            "or for a mean baseline_mean and baseline_std_dev, was sent) or "
            "'observed' (the control variant's so far). null when there is no "
            "baseline."
        ),
    )
    baseline_users: Optional[int] = Field(
        None,
        description=(
            "Control users behind an observed baseline, also when they gave "
            "nothing to plan from (unavailable_reason). null when the baseline "
            "was sent, and when there is no metric or no control user."
        ),
    )
    metric_id: Optional[UUID] = Field(
        None, description="The primary metric planned for. null when there is none."
    )
    metric_name: Optional[str] = Field(None, description="Name of that metric.")
    metric_type: Optional[str] = Field(
        None, description="The metric's configured type, e.g. 'conversion'."
    )
    analysed_as: Literal["conversion", "mean"] = Field(
        "conversion",
        description=(
            "The test planned for, as the results analyse the metric: 'mean' "
            "for a revenue, count, duration or custom metric (a two-sample "
            "z-test on the mean per assigned user, from baseline_mean and "
            "baseline_std_dev), 'conversion' for a conversion metric or no "
            "metric (a two-proportion test, from baseline_rate)."
        ),
    )
    baseline_mean: Optional[float] = Field(
        None,
        description=(
            "For analysed_as 'mean': the mean per assigned user the plan "
            "starts from, in the metric's own units, users with none counted "
            "as 0: the request's baseline_mean, or the control's so far, read "
            "as GET /results reads it. null for a conversion plan and when "
            "there is no baseline."
        ),
    )
    baseline_std_dev: Optional[float] = Field(
        None,
        description=(
            "For analysed_as 'mean': the standard deviation of the value per "
            "assigned user the plan starts from (ddof 1, users with none "
            "counted as 0): the request's baseline_std_dev, or the control's "
            "so far. null for a conversion plan and when there is no baseline."
        ),
    )
    winsorization: Optional[WinsorizationResult] = Field(
        None,
        description=(
            WINSORIZATION_FIELD_DESCRIPTION + " An observed baseline reads every "
            "variant, so the cap is the one GET /results uses. Null also for a "
            "plan from a sent baseline, which reads no user's total."
        ),
    )
    alpha: float = Field(
        ...,
        description=(
            "Significance level of each comparison: 1 - confidence_level, "
            "divided by comparisons when a correction is requested."
        ),
    )
    comparisons: int = Field(
        ...,
        ge=1,
        description="Treatment variants compared with the control (variants - 1, at least 1).",
    )
    correction_method: Literal["none", "bonferroni", "benjamini_hochberg"] = Field(
        "none",
        description=(
            "Correction for several comparisons. 'bonferroni' and "
            "'benjamini_hochberg' both plan at alpha / comparisons (Bonferroni is "
            "an upper bound for Benjamini-Hochberg)."
        ),
    )
    mde_absolute: Optional[float] = Field(
        None,
        description=(
            "baseline_rate * mde, in rate units, or for a mean |baseline_mean| "
            "* mde, in the metric's units. null when there is no baseline."
        ),
    )
    unavailable_reason: Optional[SampleSizeUnavailableReason] = Field(
        None,
        description=(
            "Why required_sample_size_per_variant is null: no_metric, "
            "no_control_data (no control variant or no control users yet), "
            "no_control_conversions, rate_at_boundary (every control user "
            "converted), effect_out_of_range (the observed rate raised by the "
            "MDE reaches 100%), effect_too_small (the observed baseline raised "
            "by the MDE changes too little for the size to be a finite "
            "number), control_mean_zero (a mean whose control mean so far is "
            "0, so no effect is relative to it), control_std_dev_zero (a mean "
            "whose control values so far do not vary, or only one control user "
            "so far). null when a size was "
            "computed."
        ),
    )
    guide_only_reasons: List[SampleSizeGuideOnlyReason] = Field(
        default_factory=list,
        description=(
            "Why a fixed sample size is only a guide for this experiment: "
            "adaptive_allocation (a bandit moves traffic), unequal_allocation, "
            "sequential_testing, bayesian. Empty when none applies."
        ),
    )

    @field_validator("required_sample_size_per_variant", mode="before")
    @classmethod
    def validate_required_sample_size(cls, v: Optional[int]) -> Optional[int]:
        """Validate that required_sample_size_per_variant is null or at least 1."""
        if v is None:
            return v
        if v < 1:
            raise ValueError(
                f"required_sample_size_per_variant must be >= 1, got {v!r}."
            )
        return v
