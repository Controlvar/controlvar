"""Pydantic v2 schemas for Bayesian experimentation (EP-035)."""

import enum
from typing import List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.app.core.stats_engine import ENGINE_VERSION
from backend.app.schemas.variance_reduction import (
    WINSORIZATION_FIELD_DESCRIPTION,
    WinsorizationResult,
)


class PriorFamily(str, enum.Enum):
    """Supported conjugate prior families."""

    BETA = "beta"
    NORMAL = "normal"
    GAMMA = "gamma"


class BayesianDecision(str, enum.Enum):
    """Decision recommendation from Bayesian stopping rules."""

    CONTINUE = "CONTINUE"
    STOP_WINNER = "STOP_WINNER"
    STOP_EQUIVALENT = "STOP_EQUIVALENT"
    STOP_FUTILE = "STOP_FUTILE"


class BayesianConfig(BaseModel):
    """Configuration for the Bayesian analysis engine.

    Attributes:
        prior_family: Conjugate prior family (beta, normal, or gamma).
        alpha: Alpha hyperparameter for the prior (must be > 0).  Read for a
            conversion metric only.
        beta: Beta hyperparameter for the prior (must be > 0).  Read for a
            conversion metric only.
        loss_threshold: Expected loss the leading variant must be below for
            STOP_WINNER (must be > 0).  STOP_WINNER also needs that variant's
            probability to be best to be at least 0.975, a fixed threshold
            that is not configurable (#242).  For a conversion metric, a
            difference in conversion rate; for a revenue, count, duration or
            custom metric, a fraction of the control's mean (#2214).
        rope: Region of Practical Equivalence as [lower, upper]; if the
            posterior difference falls inside ROPE, the experiment is deemed
            equivalent and stopped.  In the same unit as ``loss_threshold``.
        credible_level: Credible interval level in (0, 1), default 0.95;
            the interval is equal-tailed.
    """

    # Every number must be finite: the config is stored as JSONB, which cannot
    # hold NaN or an infinity, so those answer 422 rather than reaching the
    # database (#559).
    model_config = ConfigDict(allow_inf_nan=False)

    prior_family: PriorFamily = PriorFamily.BETA
    alpha: float = Field(
        1.0,
        gt=0,
        description=(
            "Prior alpha hyperparameter (> 0). Read for a conversion metric "
            "only: a revenue, count, duration or custom metric's analysis does "
            "not read it."
        ),
    )
    beta: float = Field(
        1.0,
        gt=0,
        description=(
            "Prior beta hyperparameter (> 0). Read for a conversion metric "
            "only: a revenue, count, duration or custom metric's analysis does "
            "not read it."
        ),
    )
    loss_threshold: float = Field(
        0.001,
        gt=0,
        description=(
            "Expected loss the leading variant must be below for STOP_WINNER. "
            "STOP_WINNER also needs that variant's probability to be best to "
            "be at least 0.975, a fixed threshold that is not configurable. "
            "For a conversion metric, a difference in conversion rate; for a "
            "revenue, count, duration or custom metric, a fraction of the "
            "control's mean per user (the threshold is loss_threshold times "
            "the absolute value of the control's mean)."
        ),
    )
    rope: Optional[List[float]] = Field(
        None,
        description=(
            "Region of Practical Equivalence [lower, upper]: for a conversion "
            "metric, on the difference in conversion rate; for a revenue, "
            "count, duration or custom metric, each bound is a fraction of the "
            "control's mean per user (times its absolute value)."
        ),
    )
    credible_level: float = Field(
        0.95,
        gt=0,
        lt=1,
        description="Credible interval level in (0, 1)",
    )

    @field_validator("rope")
    @classmethod
    def validate_rope(cls, v: Optional[List[float]]) -> Optional[List[float]]:
        """Validate ROPE has exactly 2 floats and rope[0] < rope[1]."""
        if v is not None:
            if len(v) != 2:
                raise ValueError("rope must have exactly 2 values: [lower, upper]")
            if v[0] >= v[1]:
                raise ValueError("rope[0] must be strictly less than rope[1]")
        return v


class BayesianPosteriorResult(BaseModel):
    """A variant's posterior: Beta for a conversion metric's rate, Student-t
    for a revenue, count, duration or custom metric's mean per user (#2214).

    Attributes:
        family: ``beta`` or ``student_t``.
        alpha: Posterior alpha (alpha_prior + conversions); None for Student-t.
        beta: Posterior beta (beta_prior + non_conversions); None for
            Student-t.
        mean: Posterior mean: alpha / (alpha + beta), or the variant's mean
            per assigned user.
        credible_interval_lower: Lower bound of the equal-tailed credible
            interval (the (1 - level) / 2 quantile of the posterior).
        credible_interval_upper: Upper bound (the 1 - (1 - level) / 2
            quantile).
    """

    family: Literal["beta", "student_t", "normal"] = Field(
        "beta",
        description=(
            "The posterior's distribution. 'beta' for a conversion metric: "
            "a Beta over the conversion rate. 'student_t' for a revenue, "
            "count, duration or custom metric: a Student-t over the mean per "
            "assigned user, with N - k degrees of freedom (N the users of "
            "every variant, k the variants) and scale sqrt(s2p / n), s2p the "
            "per-user variance pooled over every variant and n the variant's "
            "users; the stored alpha and beta are not read. 'normal' for a "
            "ratio metric (beta): a Normal over the variant's ratio of totals, "
            "with the ratio's delta-method standard error. Older servers "
            "analysed every metric with a Beta and do not send this field."
        ),
    )
    alpha: Optional[float] = Field(
        ...,
        description=(
            "Posterior alpha (prior alpha + conversions). Null when family is "
            "'student_t' or 'normal'."
        ),
    )
    beta: Optional[float] = Field(
        ...,
        description=(
            "Posterior beta (prior beta + users who did not convert). Null "
            "when family is 'student_t' or 'normal'."
        ),
    )
    mean: float = Field(
        ...,
        description=(
            "Posterior mean: the conversion rate, for family 'student_t' the "
            "mean per assigned user, and for 'normal' the ratio of totals, in "
            "the metric's unit."
        ),
    )
    credible_interval_lower: float
    credible_interval_upper: float


class BayesianVariantResult(BaseModel):
    """Full Bayesian analysis result for a single variant.

    Attributes:
        variant_key: Unique identifier/key of this variant.
        posterior: Posterior distribution parameters and credible interval.
        probability_to_be_best: Monte Carlo probability this variant is best.
        expected_loss: Expected regret if this variant is selected.
        bayes_factor: Savage-Dickey Bayes factor (optional).
    """

    variant_key: str
    posterior: BayesianPosteriorResult
    probability_to_be_best: float
    expected_loss: float
    bayes_factor: Optional[float] = None


class BayesianResultsResponse(BaseModel):
    """Top-level response for Bayesian experiment analysis.

    Attributes:
        is_enabled: Whether Bayesian analysis is enabled for this experiment.
        metric_id: The metric analysed: the primary, else the first.
        analysis: ``proportion`` (a conversion metric) or ``mean`` (#2214).
        decision: Stopping decision based on Bayesian stopping rules.
        decision_reason: Why ``decision`` is ``CONTINUE`` whatever the data
            show: ``too_little_data`` (#2719), ``control_mean_zero``, or None.
        variant_results: Per-variant Bayesian results.
        seed: Deterministic RNG seed used for the Monte Carlo draws
            (``blake2b(experiment_id | as_of day | n_samples)``); ``None``
            when no sampling was performed.
        n_samples: Number of Monte Carlo samples drawn per variant.
        engine_version: Version of the statistics engine that produced
            these numbers.
    """

    model_config = ConfigDict(from_attributes=True)

    is_enabled: bool
    metric_id: Optional[UUID] = Field(
        None,
        description=(
            "The metric the analysis read: the experiment's primary metric, "
            "else its first. Null when the analysis is not enabled or the "
            "experiment has no metric."
        ),
    )
    analysis: Literal["proportion", "mean", "ratio"] = Field(
        "proportion",
        description=(
            "How the variants are compared, as in the results' metrics. "
            "'proportion' for a conversion metric: each variant's conversion "
            "rate, with a Beta posterior. 'mean' for a revenue, count, "
            "duration or custom metric: each variant's mean per assigned user "
            "(0 for a user with no value), with a Student-t posterior whose "
            "variance is pooled over every variant; the expected loss and the "
            "credible interval are then in the metric's unit, and "
            "loss_threshold and rope are fractions of the control's mean. "
            "While a variant has fewer than 2 users, or no user's value "
            "differs from their variant's mean, variant_results is empty and "
            "decision is null. 'ratio' (beta) for a ratio metric: each "
            "variant's ratio of totals, with a Normal posterior of its "
            "delta-method standard error; loss_threshold and rope are "
            "fractions of the control's ratio, and while a variant has fewer "
            "than 2 users, a denominator total of 0 or no spread (every "
            "user's numerator the ratio times their denominator, as when "
            "nobody in it has sent the numerator's event yet), "
            "variant_results is empty and decision is null. Older servers "
            "compared every metric "
            "as a proportion and do not send this field."
        ),
    )
    winsorization: Optional[WinsorizationResult] = Field(
        None, description=WINSORIZATION_FIELD_DESCRIPTION
    )
    decision: Optional[BayesianDecision] = None
    decision_reason: Optional[Literal["control_mean_zero", "too_little_data"]] = Field(
        None,
        description=(
            "Why decision is CONTINUE whatever the data show. "
            "too_little_data: analysis is 'proportion' and a variant has fewer "
            "than 10 users who converted or fewer than 10 users who did not; "
            "below that minimum neither stopping rule (STOP_WINNER, nor "
            "STOP_EQUIVALENT under a rope) is applied, whatever "
            "probability_to_be_best and expected_loss say. "
            "control_mean_zero: analysis is 'mean' and the control's mean is "
            "0 (or 'ratio' and the control's ratio is 0), so loss_threshold "
            "and rope, fractions of it, are 0 and neither stopping rule can "
            "fire. Null otherwise."
        ),
    )
    variant_results: List[BayesianVariantResult] = []
    seed: Optional[int] = Field(
        None,
        ge=0,
        description="Deterministic RNG seed used for the Monte Carlo draws.",
    )
    n_samples: Optional[int] = Field(
        None,
        ge=1,
        description="Monte Carlo samples drawn per variant.",
    )
    engine_version: str = Field(
        default_factory=lambda: ENGINE_VERSION,
        description="Statistics engine version that produced these results.",
    )
