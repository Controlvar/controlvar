"""
Pydantic v2 schemas for dimensional analysis / segment breakdown — Issue #28.

Used by GET /api/v1/results/{experiment_id}?breakdown=<dimension>.
"""

from typing import List, Literal, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field

from backend.app.schemas.variance_reduction import (
    WINSORIZATION_FIELD_DESCRIPTION,
    WinsorizationResult,
)


class SegmentVariantResult(BaseModel):
    """Per-variant statistics within a single segment."""

    model_config = ConfigDict(from_attributes=True)

    variant_id: str = Field(..., description="Unique identifier of the variant.")
    variant_name: str = Field(..., description="Human-readable name of the variant.")
    is_control: bool = Field(..., description="True when this is the control variant.")
    sample_size: int = Field(
        ...,
        ge=0,
        description="Number of users in this variant within the segment.",
    )
    conversions: Optional[int] = Field(
        None,
        description=(
            "Number of users in this variant within the segment with at least "
            "one conversion event; a user who converts several times counts once."
        ),
    )
    mean: float = Field(
        ...,
        description=(
            "When the breakdown's analysis is 'proportion', the share of this "
            "variant's users in the segment who converted, in [0, 1]. When it "
            "is 'mean', the mean per assigned user of the metric's values over "
            "this variant's users in the segment, a user with no value "
            "counting 0: per variant, the rows' sample_size times mean add up "
            "to the results' total."
        ),
    )
    confidence_interval: Optional[Tuple[float, float]] = Field(
        None,
        description=(
            "Two-sided confidence interval of mean as (lower, upper), at the "
            "breakdown's adjusted_alpha: Wilson's for a proportion, the t "
            "interval for a mean (null with fewer than 2 users or when no "
            "value differs)."
        ),
    )
    p_value: Optional[float] = Field(
        None,
        description=(
            "Two-sided p-value against the control, unadjusted: Fisher's exact "
            "test when the analysis is 'proportion', the test the headline "
            "uses for a conversion rate; Welch's t-test when it is 'mean' "
            "(null with fewer than 2 users in either variant or when no value "
            "differs). None for the control variant itself."
        ),
    )
    is_significant: bool = Field(
        ...,
        description=(
            "True when p_value < adjusted_alpha (Bonferroni-corrected significance "
            "threshold for this breakdown)."
        ),
    )


class SegmentBreakdown(BaseModel):
    """Aggregated statistics for one segment value (e.g. 'ios', 'US', 'premium')."""

    model_config = ConfigDict(from_attributes=True)

    segment_value: str = Field(
        ...,
        description="The value of the breakdown dimension for this segment.",
    )
    sample_size: int = Field(
        ...,
        ge=0,
        description="Total number of users across all variants in this segment.",
    )
    variants: List[SegmentVariantResult] = Field(
        ...,
        description="Per-variant statistics for this segment.",
    )


class DimensionalBreakdownResponse(BaseModel):
    """
    Top-level response for a dimensional breakdown of experiment results.

    Returned as the ``breakdown`` field on ExperimentResultsResponse when the
    ``breakdown`` query parameter is supplied.
    """

    model_config = ConfigDict(from_attributes=True)

    dimension: str = Field(
        ...,
        description=(
            "The dimension used for segmentation (e.g. 'platform', 'country', "
            "'user_tier')."
        ),
    )
    metric_id: Optional[str] = Field(
        None,
        description=(
            "The metric the rows read: the experiment's primary metric, else "
            "the first the results list. Null when the experiment has no "
            "metric."
        ),
    )
    analysis: Literal["proportion", "mean"] = Field(
        "proportion",
        description=(
            "How each segment's variants are compared, as in the results' "
            "metrics. 'proportion' for a conversion metric: each mean is the "
            "share of users who converted. 'mean' for a revenue, count, "
            "duration or custom metric: each mean is the mean per assigned "
            "user, compared by Welch's t-test. Older servers compared every "
            "metric as a proportion and do not send this field."
        ),
    )
    winsorization: Optional[WinsorizationResult] = Field(
        None,
        description=(
            WINSORIZATION_FIELD_DESCRIPTION + " Every segment is capped at the "
            "experiment's cap, so per variant the rows add up to the capped "
            "headline; the counts are the experiment's."
        ),
    )
    is_exploratory: bool = Field(
        default=True,
        description=(
            "Always True.  Dimensional breakdowns are exploratory analyses and "
            "should not be used as primary decision criteria."
        ),
    )
    adjusted_alpha: float = Field(
        ...,
        gt=0.0,
        le=1.0,
        description=(
            "Bonferroni-corrected significance threshold: base_alpha / num_segments. "
            "Used when evaluating is_significant within each segment."
        ),
    )
    has_heterogeneous_effects: bool = Field(
        ...,
        description=(
            "True when a test that the first treatment's difference from the "
            "control is the same in every tested segment rejects at 1 minus "
            "the confidence level the results were computed at. The first "
            "treatment is the non-control variant whose name sorts first. For "
            "a proportion the difference is in percentage points, and a "
            "segment is tested only when, in both the control and that "
            "treatment, its users times the pooled conversion rate, and times "
            "one minus that rate, are each at least 10. For a mean the test is "
            "Cochran's Q over the differences of the means per user, each "
            "weighted by one over Welch's variance, and a segment is tested "
            "only when at least 20 of its users in each of the two variants "
            "have a value. With fewer than two tested segments it is false. "
            "An exploratory signal, not a confirmed finding."
        ),
    )
    hte_warning: Optional[str] = Field(
        None,
        description=(
            "Human-readable warning message displayed when has_heterogeneous_effects "
            "is True.  None when no HTE is detected."
        ),
    )
    segments: List[SegmentBreakdown] = Field(
        ...,
        description=(
            "Per-segment results: the 20 values with the most users, then "
            "`other` and `unknown`, each listed only when it has users."
        ),
    )
