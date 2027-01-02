"""
Shared identity for the statistics engine: version and seeded randomness.

Every Monte Carlo computation on the platform (Bayesian PtBB / expected loss /
ROPE, Thompson-sampling bandit weights) draws from
``numpy.random.default_rng(seed)`` where ``seed`` is a deterministic function
of the inputs, so two calls with identical inputs return byte-identical
sample arrays and can be audited later.

Seed derivation
---------------
``seed = blake2b(f"{experiment_id}|{as_of_bucket}|{n_samples}", digest_size=8)``
interpreted as a big-endian unsigned integer with the top bit cleared
(63 bits), so it is stable across processes/machines, fits a signed
PostgreSQL ``BIGINT`` and never overflows ``numpy`` seeding.

``as_of_bucket`` is the UTC calendar day (``YYYY-MM-DD``) of the analysis.
The day is the coarsest bucket that is still meaningful for a daily-updated
posterior: every call made on the same day for the same experiment and
sample count reuses the same seed, so dashboards, API consumers and the
persisted ``analysis_snapshots`` agree.

``derive_test_seed(key)`` is the same construction over a key alone, with no
day: a mean metric's permutation test (``services/permutation_test.py``)
keys it on the comparison's identity, so the same rows give the same p-value
on every day.

This module lives in ``core`` (not ``services``) so that Pydantic schemas can
import ``ENGINE_VERSION`` without creating an import cycle through
``backend.app.services``.
"""

from __future__ import annotations

import hashlib
from datetime import date, datetime, timezone
from typing import Optional, Union

import numpy as np

#: Bumped whenever a change alters numbers a client could have persisted
#: (sampling strategy, estimator, default priors, thresholds).  1.5.0: the
#: winner, the recommendation and the Bayesian decision read the metric's
#: ``lower_is_better``, and ``/results`` analyses a revenue metric as its mean
#: per assigned user.
#: 1.6.0 (#1385): a bandit whose primary metric is lower-is-better counts a
#: user who did not convert as the success, so its weights, regret estimate
#: and history alpha/beta favour the variant with fewer conversions; the
#: stored and reported counts stay the converting users.
#: 1.7.0 (#439): ``/results`` analyses a count, duration or custom metric as
#: its mean per assigned user (a count metric's per-user value is its number of
#: events), as a revenue metric is, where it was the share of users who sent
#: the event.
#: 1.8.0 (#1496): each treatment of every metric carries an interval on its
#: difference from the control, an interval on its relative change and the
#: incremental impact; a proportion treatment's ``absolute_difference`` and its
#: interval, null before, are filled.
#: 1.9.0 (#1776): a segment breakdown puts each assigned user in one segment
#: and counts their conversions there, lists the 20 values with the most users
#: and counts the rest under ``other``, and tests each segment's treatment
#: against the control with Fisher's exact test instead of a pooled z-test.
#: 1.10.0 (#448): ``GET /results/{id}/balanced-groups`` returns, for an
#: experiment that balances its split within groups, one size-weighted
#: estimate per treatment over the groups
#: (``backend/app/services/balanced_groups_estimate.py``).
#: 1.11.0: a proportion treatment that is significant against a control with
#: no conversions is the winner: which side of the control a treatment is on
#: is the sign of its ``absolute_difference``, not of
#: ``relative_improvement_pct``, which is None there.  The summary's
#: KEEP_CONTROL reads the absolute difference where the relative change is
#: None, so treatments all significantly worse than a control at 0 (for a
#: proportion, only when lower is better) are no longer "no significant
#: difference".
#: 1.12.0 (#1969): a breakdown's ``has_heterogeneous_effects`` is true only
#: when a test that the first treatment's difference from the control, in
#: percentage points, is the same in every tested segment rejects at 1 minus
#: the confidence level (``DimensionalAnalysisService.detect_hte``).  It no
#: longer fires on a spread or a change of sign of the lifts, nor on a
#: chi-squared test of the converting users alone at a fixed 0.05; the
#: ``hte_warning`` text changes with it.
#: 1.13.0 (#2041): a revenue, count, duration or custom metric's p-value in
#: ``/results`` comes from a permutation test of Welch's t on each user's
#: value (``backend/app/services/permutation_test.py``), named
#: ``permutation_t_test``, instead of Welch's t-test, so ``p_value``,
#: ``adjusted_p_value``, ``is_significant``, the winner and the
#: recommendation can change; a mean's ``is_significant`` no longer follows
#: its ``absolute_difference_ci``, which is still Welch's.  A mean computed
#: from sums alone (a warehouse run) keeps Welch's t-test.
#: 1.14.0 (#1934): a metric with a conversion window
#: (``Metric.conversion_window_hours``) counts only the events within that many
#: hours of each user's assignment (``event_matching.windowed_users``), in every
#: result that reads the metric, and results carry
#: ``metrics[].conversion_window_hours`` and
#: ``metrics[].variants[].open_window_users``.  A metric without a window gives
#: 1.13.0's numbers.
#: 1.15.0 (#2214): the sequential analysis (``/sequential`` and the results'
#: ``sequential_testing`` block) of a revenue, count, duration or custom
#: metric compares the mean per assigned user, on the values ``/results``
#: reads, with the per-user variance pooled over both arms and the mixing
#: variance ``tau_squared`` times it, instead of the share of users who sent
#: the event; the response carries ``metric_id`` and ``analysis``.  A
#: conversion metric gives 1.14.0's numbers.
#: 1.16.0 (#2214): the Bayesian analysis (``/bayesian`` and the results'
#: ``bayesian_results``) of a revenue, count, duration or custom metric
#: compares the mean per assigned user, on the values ``/results`` reads, with
#: a Student-t posterior per variant whose variance is pooled over every variant,
#: and ``loss_threshold`` and ``rope`` read as fractions of the control's
#: mean, instead of a Beta posterior over the share of users who sent the
#: event; the response carries ``metric_id``, ``analysis`` and
#: ``decision_reason``, and each posterior its ``family``.  A conversion
#: metric gives 1.15.0's numbers.
#: 1.17.0 (#2383): for an experiment with no metric marked primary, or with
#: several, the bandit, the sequential and Bayesian analyses and the live
#: results stream read the metric ``/results`` lists first
#: (``AnalysisService.lead_metric``: the primary, else the first by name in
#: code-point order, and with several primaries the first of them by that
#: order), where they read the first metric, or the first primary, the
#: database returned.  The minimum sample size behind the recommendation is
#: that metric's too: with no primary its own ``minimum_sample_size``, where
#: it was 100.  An experiment with exactly one primary gives 1.16.0's numbers.
#: 1.18.0 (#2214): the sample-size plan (``/sample-size``) of a revenue,
#: count, duration or custom metric is a two-sample z-test on the mean per
#: assigned user, from the control's mean and standard deviation over the
#: values ``/results`` reads (or ``baseline_mean`` and ``baseline_std_dev``),
#: with ``analysed_as`` ``mean``; its daily series (``/daily`` and
#: ``/daily-results``) gives the mean per assigned user by day from those
#: values, instead of the share of users who sent the event, and carries
#: ``analysis``.  A conversion metric gives 1.17.0's numbers.
#: 1.19.0 (#2214): the live results stream of a revenue, count, duration or
#: custom metric gives each variant's ``mean`` per assigned user, on the
#: values ``/results`` reads, and its ``relative_lift`` and ``p_value`` on the
#: means by Welch's t-test, instead of on the share of users who sent the
#: event; the snapshot carries ``metric_name`` and ``analysis``.  Its
#: breakdowns (``/results?breakdown=`` and ``/balanced-groups``' groups) give
#: each segment's mean per assigned user with a t interval, each treatment
#: against the control by Welch's t-test, and the heterogeneity flag by
#: Cochran's Q; the breakdown carries ``metric_id`` and ``analysis``, and
#: ``/segmented-results`` a ``mean`` per variant.  A conversion metric gives
#: 1.18.0's numbers.
#: 1.20.0 (#2214): for an experiment whose ``variance_reduction_config.method``
#: is ``winsorization``, every view of a revenue, count, duration or custom
#: metric caps each user's total at the stored ``winsorization_percentile`` of
#: every assigned user's total (users with none counted as 0), unless that cap
#: is below every positive total; each such view carries ``winsorization``.
#: Before, the method was stored and capped nothing.  Under any other method,
#: and for a conversion metric, the numbers are 1.19.0's.
#: 1.21.0 (#2214): CUPED (``/cuped``) compares a revenue, count, duration or
#: custom metric's mean per assigned user, on the values ``/results`` reads,
#: with each user's history read by the covariate metric's type (its number
#: of events for a count metric, their value total for a revenue, duration
#: or custom metric, 1 or 0 for a conversion metric), where it listed such a
#: metric without numbers; under ``winsorization`` its rows are unadjusted, on
#: the values the other views cap.  Each row carries ``analysis`` and
#: ``winsorization``.  A conversion metric gives 1.20.0's numbers.
#: 1.22.0: a completed or archived experiment has the recommendation
#: ``INCONCLUSIVE`` where it had ``CONTINUE_TESTING``: with no assignments
#: stored (none were made, or they have been deleted), with no significant
#: difference, or with a significantly better variant before every variant
#: reached the minimum sample size, each with a reason that says so.  Every
#: other answer is 1.21.0's.
#: 1.23.0: a conversion metric's sequential analysis (``/sequential`` and the
#: results' ``sequential_testing``) takes the larger of the Agresti-Caffo and
#: the pooled variance of the difference, where it took Agresti-Caffo's alone
#: (#2513): ``lambda_ratio``, ``always_valid_p_value``, ``evidence_strength``
#: and the confidence sequence move where the pooled one is the larger, and
#: some ``can_stop: true`` answers become ``false``, never the reverse.  A mean
#: metric's numbers, and every other answer, are 1.22.0's.
#: 1.24.0 (#2514): the sequential analysis (``/sequential`` and the results'
#: ``sequential_testing``) applies at most 0.01 of a conversion metric's
#: stored ``tau_squared`` and at most 0.001 of any other metric's, where it
#: applied the stored value up to 1: above the limit every number of the
#: analysis is the limit's, and ``can_stop`` can move either way.  At or
#: below it, and every other answer, are 1.23.0's.
#: 1.25.0 (#2598): an experiment with decision criteria is decided from them
#: (``services/decision.py``): the results' ``summary.recommendation`` and
#: ``recommendation_reason`` are the verdict, and ``summary.decision`` says how
#: it was reached.  Without criteria ``summary.decision`` is null and every
#: other answer is 1.24.0's; no number moves.  The internal confidence
#: sequence carries the observed difference it is centred on (``point``).
#: 1.26.0 (#2627): the sequential analysis (``/sequential`` and the results'
#: ``sequential_testing``) counts an experiment's days as
#: ``summary.duration_days`` does (``days_run``), to its end date once that
#: has passed, where it counted to now whatever the end date: the
#: ``long_running_risk`` (``actual_duration_days``, ``risk_ratio``,
#: ``is_at_risk``, ``recommendation``) and ``at_risk`` of an experiment whose
#: end date has passed stop moving at it.  The live results stream's
#: ``days_running`` counts the same days.  Every other answer is 1.25.0's.
#: 1.27.0 (#2599): a metric's delay and lookback windows, and retention
#: metrics: a metric with a delay counts a user's events from that many hours
#: after the assignment, one with a lookback only those in that many hours
#: before the experiment's counting stopped, and a retention metric is a share
#: of the users whose window has closed.  The results answer per metric: a
#: metric they cannot analyse (a kind this version does not know, a lost
#: definition, a window with no end to place it at) answers its own entry with
#: ``unavailable_reason`` and no variants, where the whole answer was refused.
#: Each metric result gains its delay and its lookback, in hours (null for
#: none); a metric with neither, on an experiment holding only such metrics,
#: is answered as 1.26.0 answered it, every number included.
#: 1.28.0 (#2599): ratio metrics. A ratio is the total of its numerator over
#: the total of its denominator in each variant, over every assigned user;
#: its interval is the per-arm delta-method interval, its p-value a
#: permutation test of the difference over its standard error
#: (``permutation_ratio_test``), its sequential test an always-valid one with
#: the linearised variance pooled over both arms, and its Bayesian posterior
#: Normal(ratio, se**2). Where 1.27.0 answered a ratio as a metric it does
#: not analyse, 1.28.0 computes it. Each variant of every metric result
#: gains ``numerator_total`` and ``denominator_total``, null for a metric
#: that is not a ratio, whose numbers are otherwise 1.27.0's; a decision
#: reason on a ratio lead reads ``unit`` ``ratio``.
#: 1.29.0 (#2719): a conversion metric's Bayesian decision is ``CONTINUE``,
#: with ``decision_reason`` ``too_little_data``, while any variant has fewer
#: than 10 users who converted or fewer than 10 who did not
#: (``bayesian_service.MIN_OUTCOME_COUNT``), for both stopping rules, and
#: ``decision_reason`` stays null otherwise.  At or above the minimum the
#: decision, and every number of the analysis (posteriors, intervals,
#: probabilities to be best, expected losses), are 1.28.0's.  A mean metric's
#: and a ratio metric's Bayesian analysis, and every other answer, are
#: 1.28.0's.
#:
#: 1.30.0 (#2599): funnel metrics. Each step of a funnel is the share of
#: the variant's assigned users who did it and every step before it, in
#: order, with a conversion's intervals and p-value on those counts; the
#: metric's own variants are its last step's, and a correction adjusts
#: every step and every treatment together. Where 1.29.0 answered a funnel
#: as a metric it does not analyse, 1.30.0 computes it. Each metric result
#: gains ``funnel_steps``, null for a metric that is not a funnel, whose
#: numbers are otherwise 1.29.0's.
#:
#: 1.31.0 (#2599): the activation event. An experiment that has one
#: analyses the assigned users who sent it, each from their first at or
#: after their assignment; the sample-ratio check runs on the assigned
#: and on the activated users, and either failing is inconclusive. The
#: results gain ``activation`` and the check ``population``, both null
#: without the event, when every number is 1.30.0's.
#:
#: The rule: an engine-changing PR bumps ``ENGINE_VERSION`` to the next minor
#: and appends it to ``RELEASED_ENGINE_VERSIONS`` ("frozen on main", in
#: ``backend/tests/unit/services/test_sufficient_stats_fingerprint.py``) in the
#: same change.  A frozen version's entries are never edited, and no key is
#: ever added under one.  A PR is engine-changing when, for the same database
#: rows and request, it adds, removes or changes any number, decision (winner,
#: recommendation, Bayesian decision, ``can_stop``) or allocation weight that a
#: path stamping ``engine_version`` returns, caches or persists: results and
#: its snapshots, Bayesian, CUPED, sequential, and the bandit's state, history
#: and status.  A revert of an engine-changing PR bumps again.
ENGINE_VERSION: str = "1.31.0"

#: Mask that keeps the derived seed inside the signed 64-bit range.
_SEED_MASK = (1 << 63) - 1


def as_of_bucket(as_of: Optional[Union[datetime, date]] = None) -> str:
    """Return the reproducibility bucket for an analysis time.

    Args:
        as_of: Time the analysis is "as of".  Naive datetimes are assumed
            UTC; aware datetimes are converted to UTC.  ``None`` means now.

    Returns:
        ISO calendar day, e.g. ``"2026-09-11"``.
    """
    if as_of is None:
        as_of = datetime.now(timezone.utc)
    if isinstance(as_of, datetime):
        if as_of.tzinfo is not None:
            as_of = as_of.astimezone(timezone.utc)
        return as_of.date().isoformat()
    return as_of.isoformat()


def derive_seed(experiment_id: object, bucket: str, n_samples: int) -> int:
    """Derive the deterministic RNG seed for a Monte Carlo computation.

    Args:
        experiment_id: Experiment identifier (UUID or string); ``str()`` is used.
        bucket: Reproducibility bucket from :func:`as_of_bucket`.
        n_samples: Number of Monte Carlo samples the computation will draw.

    Returns:
        A non-negative integer below 2**63.
    """
    key = f"{experiment_id}|{bucket}|{int(n_samples)}".encode("utf-8")
    digest = hashlib.blake2b(key, digest_size=8).digest()
    return int.from_bytes(digest, "big") & _SEED_MASK


def derive_test_seed(key: str) -> int:
    """Derive the RNG seed of a computation identified by ``key`` alone.

    The same construction as :func:`derive_seed` (blake2b, 8 bytes,
    big-endian, top bit cleared) with no day bucket, so the same key gives
    the same seed on every day, in every process and on every machine.  A
    mean metric's permutation test (#2041) keys it on the comparison's
    identity (``backend.app.services.permutation_test``).

    Args:
        key: The computation's identity, encoded as UTF-8.

    Returns:
        A non-negative integer below 2**63.
    """
    digest = hashlib.blake2b(key.encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "big") & _SEED_MASK


def make_rng(seed: int) -> np.random.Generator:
    """Return the platform's RNG for a seed (always ``default_rng``)."""
    return np.random.default_rng(int(seed))
