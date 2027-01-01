"""
Variance Reduction schemas — Issue #21.

Pydantic v2 schemas for CUPED variance-reduction configuration and results.
Supports CUPED, CUPED+, and Winsorization methods.
"""

from enum import Enum
from typing import Any, List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator

from backend.app.core import analysis_status as analysis_table
from backend.app.core.analysis_status import AnalysisStatusValue
from backend.app.core.stats_engine import ENGINE_VERSION
from backend.app.schemas.finite_number import FiniteFloat
from backend.app.schemas.storable_text import (
    contains_unstorable_text,
    unstorable_text_message,
)

# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class VarianceReductionMethod(str, Enum):
    """Method used for variance reduction in experiment analysis."""

    NONE = "none"
    CUPED = "cuped"
    CUPED_PLUS = "cuped_plus"
    WINSORIZATION = "winsorization"


# ---------------------------------------------------------------------------
# Configuration schema
# ---------------------------------------------------------------------------


class VarianceReductionConfig(BaseModel):
    """Configuration for variance reduction on an experiment.

    This config is stored as JSONB in the experiments table. The CUPED
    results view adjusts for each user's history with ``cuped`` and
    ``cuped_plus``; with ``winsorization`` every results view, that one
    included, caps each user's total of a revenue, count, duration or custom
    metric (``mean_arms``).

    Attributes:
        method: Which variance-reduction method to use.
        covariate_metric_id: ID of one of the experiment's metrics whose event is
            the history read as the covariate (CUPED and CUPED_PLUS only). Not
            required: without it, each metric's own event before the user's
            assignment is the history.
        covariate_lookback_days: Number of days of pre-experiment data to use
            when building the covariate (1–90, default 7).
        winsorization_percentile: The percentile each user's total is capped
            at when ``method`` is ``winsorization`` (50–100, default 99.0);
            read only then.
    """

    model_config = ConfigDict(from_attributes=True)

    method: VarianceReductionMethod = Field(
        default=VarianceReductionMethod.NONE,
        description="Variance-reduction method to apply.",
    )
    covariate_metric_id: Optional[str] = Field(
        default=None,
        description=(
            "ID of one of the experiment's metrics whose event is the history "
            "read as the CUPED covariate: the user's events of it in the "
            "covariate_lookback_days before their assignment, read as 1 or 0 "
            "for a conversion metric and by this metric's type for a revenue, "
            "count, duration or custom metric. Used by 'cuped' and "
            "'cuped_plus'. Not required: without it, each metric's own event "
            "before the user's assignment is the history."
        ),
    )
    covariate_lookback_days: int = Field(
        default=7,
        ge=1,
        le=90,
        description=(
            "Number of days of pre-experiment history to use when building the "
            "covariate. Must be between 1 and 90."
        ),
    )
    winsorization_percentile: FiniteFloat = Field(
        default=99.0,
        ge=50.0,
        le=100.0,
        description=(
            "When method is 'winsorization': the percentile (50–100) of every "
            "assigned user's total, users with none counted as 0, that each "
            "user's total of a revenue, count, duration or custom metric is "
            "capped at in the results views. Read only then: with any other "
            "method a metric's numbers are the same whatever this is."
        ),
    )

    @field_validator("covariate_metric_id", mode="before")
    @classmethod
    def refuse_unstorable_text(cls, value: Any, info: ValidationInfo) -> Any:
        """NUL or an unpaired surrogate, which the database cannot store,
        answers 422 at the field (#2180); the message never repeats it."""
        if contains_unstorable_text(value):
            raise ValueError(unstorable_text_message(info.field_name))
        return value


# ---------------------------------------------------------------------------
# Winsorization in the results views
# ---------------------------------------------------------------------------

#: Why a stored winsorization was not applied (``WinsorizationResult.reason``).
WinsorizationReason = Literal[
    "cap_below_every_positive_value",
    "fewer_than_2_users",
    "config_invalid",
]


class WinsorizationVariantResult(BaseModel):
    """One variant's users in a metric's winsorization."""

    model_config = ConfigDict(from_attributes=True)

    variant_id: UUID = Field(..., description="Unique identifier of the variant.")
    users_with_value: int = Field(
        ...,
        ge=0,
        description=(
            "The variant's users with a total for the metric, whatever it is "
            "(0 included); its other assigned users count as 0."
        ),
    )
    clipped_users: int = Field(
        ...,
        ge=0,
        description=(
            "The variant's users whose total was above cap and was set to it. "
            "0 when applied is false."
        ),
    )


class WinsorizationResult(BaseModel):
    """How a revenue, count, duration or custom metric's values were capped.

    Present when the experiment's ``variance_reduction_config.method`` is
    ``winsorization``: the cap is the ``percentile``-th percentile (linear
    interpolation) of every assigned user's total in the variants the view
    reads, users with none counted as 0, and each total above it is set to
    it. A total equal to the cap, below it or negative is unchanged.
    """

    model_config = ConfigDict(from_attributes=True)

    applied: bool = Field(
        ...,
        description=(
            "True when the cap was computed and used; clipped_users counts the "
            "totals set to it (none at the 100th percentile, or when no total is "
            "above it). False when no cap was used; reason says why."
        ),
    )
    percentile: Optional[float] = Field(
        ...,
        description=(
            "The stored winsorization_percentile. Null when reason is config_invalid."
        ),
    )
    cap: Optional[float] = Field(
        ...,
        description=(
            "The percentile of every assigned user's total, users with none "
            "counted as 0, in the metric's own unit. Every role that reads "
            "results sees it, as it sees the mean and std_dev. Null when none "
            "was computed (fewer_than_2_users, config_invalid)."
        ),
    )
    reason: Optional[WinsorizationReason] = Field(
        ...,
        description=(
            "Why no cap was used; null when applied. "
            "cap_below_every_positive_value: the cap is below every user's "
            "positive total, or no user has one yet, so capping would set them "
            "all to one value. fewer_than_2_users: fewer than 2 users in the "
            "variants the view read, all of them together (none when it read "
            "no variant, as with no control). config_invalid: the stored "
            "variance_reduction_config does not validate."
        ),
    )
    variants: List[WinsorizationVariantResult] = Field(
        ...,
        description=(
            "Per variant read: its users with a total, and those capped. Empty "
            "when the view read no variant."
        ),
    )


#: The description of every results view's ``winsorization`` field.
WINSORIZATION_FIELD_DESCRIPTION = (
    "How each user's total was capped, when the experiment's "
    "variance_reduction_config.method is 'winsorization' (see "
    "WinsorizationResult); with too few users it says so "
    "(fewer_than_2_users). Null for a conversion metric and when the "
    "experiment stores another method."
)


# ---------------------------------------------------------------------------
# Per-metric CUPED result
# ---------------------------------------------------------------------------


class CupedMetricResult(BaseModel):
    """CUPED-adjusted comparison of one treatment with the control, on one metric.

    The CUPED results endpoint returns one of these per (metric, treatment).
    A comparison that cannot be computed carries ``unavailable_reason`` and
    null numbers; it is listed, never left out.  A conversion metric's means
    are shares of users (``analysis`` ``proportion``); a revenue, count,
    duration or custom metric's are means per assigned user in the metric's
    own unit (``analysis`` ``mean``).
    """

    model_config = ConfigDict(from_attributes=True)

    metric_id: str = Field(..., description="Unique identifier of the metric.")
    metric_name: str = Field(..., description="Human-readable name of the metric.")
    analysis: Literal["proportion", "mean"] = Field(
        "proportion",
        description=(
            "How the metric is compared, as in the results' metrics. "
            "'proportion' for a conversion metric: each mean is the share of "
            "users who converted, and the covariate is 1 for a user with "
            "history and 0 for one without. 'mean' for a revenue, count, "
            "duration or custom metric: each mean is the mean per assigned "
            "user (0 for a user with no value) and the effect is in the "
            "metric's unit per user; the covariate is the history's number of "
            "events for a count covariate metric, their value total for a "
            "revenue, duration or custom one, and 1 or 0 for a conversion one. "
            "Older servers computed conversion metrics only and do not send "
            "this field."
        ),
    )
    winsorization: Optional[WinsorizationResult] = Field(
        None,
        description=(
            "For a revenue, count, duration or custom metric when the "
            "experiment's variance_reduction_config.method is 'winsorization': "
            "how each user's total was capped before the unadjusted "
            "comparison, the same object the results carry for the metric "
            "(see WinsorizationResult); with no control or no treatment it "
            "says fewer_than_2_users. Null for a conversion metric and under "
            "any other method."
        ),
    )
    variant_id: Optional[str] = Field(
        None,
        description=(
            "The treatment compared with the control. Null only when the "
            "experiment has no control or no treatment."
        ),
    )
    variant_name: Optional[str] = Field(None, description="The treatment's name.")
    control_variant_id: Optional[str] = Field(
        None, description="The control variant the treatment is compared with."
    )
    control_sample_size: Optional[int] = Field(
        None, description="Users assigned to the control."
    )
    treatment_sample_size: Optional[int] = Field(
        None, description="Users assigned to this treatment."
    )
    adjusted_control_mean: Optional[float] = Field(
        None,
        description=(
            "The control's mean (its conversion rate, or its mean per assigned "
            "user; see analysis), adjusted for the covariate."
        ),
    )
    adjusted_treatment_mean: Optional[float] = Field(
        None,
        description=(
            "The treatment's mean (its conversion rate, or its mean per "
            "assigned user; see analysis), adjusted for the covariate."
        ),
    )
    adjusted_effect: Optional[float] = Field(
        None,
        description="adjusted_treatment_mean - adjusted_control_mean.",
    )
    adjusted_se: Optional[float] = Field(
        None, description="Standard error of the adjusted effect."
    )
    adjusted_p_value: Optional[float] = Field(
        None,
        description=(
            "Two-sided p-value of a z-test on the adjusted effect, before any "
            "multiple-comparison correction (in /results, adjusted_p_value is "
            "the corrected one; here that is corrected_p_value)."
        ),
    )
    adjusted_ci_lower: Optional[float] = Field(
        None,
        description="Lower bound of the adjusted effect's interval, at confidence_level.",
    )
    adjusted_ci_upper: Optional[float] = Field(
        None,
        description="Upper bound of the adjusted effect's interval, at confidence_level.",
    )
    unadjusted_effect: Optional[float] = Field(
        None,
        description=(
            "The treatment's mean minus the control's (conversion rates, or "
            "means per assigned user; see analysis), unadjusted."
        ),
    )
    unadjusted_se: Optional[float] = Field(
        None, description="Standard error of the unadjusted effect."
    )
    corrected_p_value: Optional[float] = Field(
        None,
        description=(
            "adjusted_p_value after the experiment's correction_method, applied "
            "across this metric's treatments. Null for the method 'none'."
        ),
    )
    is_significant: bool = Field(
        False,
        description=(
            "corrected_p_value (adjusted_p_value when there is none) is below "
            "1 - confidence_level."
        ),
    )
    variance_reduction_pct: Optional[float] = Field(
        None,
        description=(
            "100 * (1 - variance of the adjusted effect / variance of the "
            "unadjusted effect). Can be below 0: the slope theta is pooled over "
            "every arm, and an arm whose own relation differs can end up noisier."
        ),
    )
    theta: Optional[float] = Field(
        None,
        description=(
            "The slope of the outcome on the covariate, pooled within arms; 0 when "
            "the covariate does not vary within any arm (no user has covariate "
            "events, or every user has the same), and for 'none' and "
            "'winsorization'."
        ),
    )
    covariate_event_name: Optional[str] = Field(
        None,
        description=(
            "The event the covariate counts: the metric's own event_name, or that "
            "of covariate_metric_id. Null when no covariate is read."
        ),
    )
    covariate_coverage_pct: Optional[float] = Field(
        None,
        description=(
            "Share of this comparison's users (control and this treatment), 0-100, "
            "with at least one covariate event in their window before assignment."
        ),
    )
    unavailable_reason: Optional[str] = Field(
        None,
        description=(
            "Null, or why this comparison was not computed: "
            "winsorization_needs_mean_metric, fewer_than_2_units, no_variation, "
            "no_residual_variation, "
            "no_control_variant, no_treatment_variant, covariate_metric_not_found, "
            "metric_has_no_event_name or result_invalid."
        ),
    )
    method: VarianceReductionMethod = Field(
        ...,
        description=(
            "The method actually computed: 'cuped' when 'cuped_plus' is configured."
        ),
    )


# ---------------------------------------------------------------------------
# Top-level CUPED results response
# ---------------------------------------------------------------------------


class CupedResultsResponse(BaseModel):
    """Response schema for the CUPED variance-reduced results endpoint.

    Returned by ``GET /api/v1/results/{experiment_id}/cuped``.
    Contains per-metric CUPED-adjusted results for an experiment.
    """

    model_config = ConfigDict(from_attributes=True)

    experiment_id: str = Field(..., description="Unique identifier of the experiment.")
    method: VarianceReductionMethod = Field(
        ..., description="The experiment's configured variance-reduction method."
    )
    confidence_level: Optional[float] = Field(
        None,
        description="The experiment's stored confidence level, used for every interval.",
    )
    correction_method: Optional[str] = Field(
        None,
        description=(
            "The experiment's stored multiple-comparison correction, behind "
            "corrected_p_value."
        ),
    )
    covariate_lookback_days: Optional[int] = Field(
        None,
        description="Days before each user's assignment the covariate reads.",
    )
    metrics: List[CupedMetricResult] = Field(
        ...,
        description="One comparison per metric and treatment, against the control.",
    )
    computed_at: str = Field(
        ..., description="ISO 8601 UTC timestamp of when the results were computed."
    )
    # CUPED is closed-form (OLS theta); there is no Monte Carlo draw, so the
    # seed and sample count are always null.  They are kept on the schema so
    # every analysis response shares the same provenance block.
    seed: Optional[int] = Field(
        None,
        description="Always null: CUPED is closed-form and draws no random samples.",
    )
    n_samples: Optional[int] = Field(
        None,
        description="Always null: CUPED is closed-form and draws no random samples.",
    )
    engine_version: str = Field(
        default_factory=lambda: ENGINE_VERSION,
        description="Statistics engine version that produced these results.",
    )
    analysis_status: AnalysisStatusValue = Field(
        default_factory=lambda: analysis_table.analysis_status("cuped"),
        description=(
            "'ga' when these numbers are what their names say; 'beta' when part "
            "of the analysis is not computed as described yet (see "
            "analysis_notice).  About the numbers, not the response shape."
        ),
    )
    analysis_notice: Optional[str] = Field(
        default_factory=lambda: analysis_table.analysis_notice("cuped"),
        description=(
            "Present exactly when analysis_status is 'beta': what is not "
            "computed yet, with the issue that tracks it."
        ),
    )
