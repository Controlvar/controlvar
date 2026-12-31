"""
The statistics engine's output fingerprint, pinned per ``ENGINE_VERSION``.

``ENGINE_VERSION`` is stamped on persisted snapshots, bandit state and every
Bayesian/CUPED response, and it is part of the ``/results`` cache key.  It only
means something if it moves whenever the numbers move.  This test runs a fixed
dataset through every analysis path, hashes the outputs, and compares the hash
with the one pinned for the current version.

When this test fails, the engine's output changed.  The rule: an
engine-changing PR bumps ``ENGINE_VERSION`` to the next minor and appends it to
``RELEASED_ENGINE_VERSIONS`` ("frozen on main") in the same change.  A frozen
version's entries are never edited, and no key is ever added under one.  A PR
is engine-changing when, for the same database rows and request, it adds,
removes or changes any number, decision (winner, recommendation, Bayesian
decision, ``can_stop``) or allocation weight that a path stamping
``engine_version`` returns, caches or persists: results and its snapshots,
Bayesian, CUPED, sequential, and the bandit's state, history and status.  A
revert of an engine-changing PR bumps again.

So bump ``ENGINE_VERSION`` in ``backend/app/core/stats_engine.py`` (both
OpenAPI snapshots follow it), append it to ``RELEASED_ENGINE_VERSIONS`` in
``test_sufficient_stats_fingerprint.py``, add the new version's hash here and
in every other pin table, and add its digest to ``FROZEN_DIGESTS`` in
``test_engine_versions_frozen.py``.  Never edit an existing entry.
"""

import dataclasses
import enum
import hashlib
import json
import math
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Dict
from unittest.mock import MagicMock

import numpy as np
import pytest

from backend.app.core.stats_engine import ENGINE_VERSION
from backend.app.services import bayesian_service
from backend.app.services.analysis_service import AnalysisService
from backend.app.services.balanced_groups_estimate import (
    Arm,
    GroupCounts,
    balanced_overall,
)
from backend.app.services.bayesian_service import BayesianService
from backend.app.services.cuped_service import CupedService
from backend.app.services.decision import (
    Criteria,
    DecisionInputs,
    SequentialInterval,
    Target,
    decide,
)
from backend.app.services.dimensional_analysis_service import (
    DimensionalAnalysisService,
)
from backend.app.services.mean_arms import prepared_for_tests
from backend.app.services.sequential_testing_service import SequentialTestingService
from backend.app.services.sufficient_stats_analysis import (
    BinomialVariant,
    binomial_metric_result,
)

pytestmark = pytest.mark.unit

#: sha256 of the canonical outputs below, per engine version.  1.0.0 was never
#: fingerprinted; 1.1.0 is the first version this test pins.  1.2.0 carries
#: two changes released together: #454 moved the proportion path's interval
#: multiplier and significance level (pinned by
#: ``test_sufficient_stats_fingerprint.py``, not by this dataset), and #231
#: replaced the sequential confidence sequence with the inverted mSPRT, which
#: moves the ``cs`` and ``analysis`` outputs below.  #231 also clips that
#: interval to [-1, 1]; the interval of this dataset lies inside that range,
#: so the clip leaves the 1.2.0 fingerprint as it was.  #242, in the same
#: version, made STOP_WINNER need a probability to be best of 0.975: the
#: ``bayesian`` case (0.97465) and the added ``bayesian_aa`` case both
#: answered STOP_WINNER before it and CONTINUE after.  The 1.1.0 entry is kept
#: as released; it predates the ``bayesian_aa`` case.
ENGINE_FINGERPRINTS: Dict[str, str] = {
    "1.1.0": "2feed80e7e305c3c8d0b183e1f2905799e8af73b34aa674cd358fa5948d2f089",
    "1.2.0": "4860dd07b1052f1f47329d61cc5fa72f58a1721177f07bb1e912d00754a0a2c3",
    # 1.3.0 is #217: CUPED's covariate and estimator moved to
    # ``cuped_metric_result`` (pinned in test_sufficient_stats_fingerprint.py).
    # ``CupedService``, the path this dataset runs, is unchanged.
    "1.3.0": "4860dd07b1052f1f47329d61cc5fa72f58a1721177f07bb1e912d00754a0a2c3",
    # 1.4.0 is #854: the sequential mSPRT and confidence sequence use the
    # Agresti-Caffo variance of the difference instead of the plug-in one,
    # which moves the ``msprt``, ``cs`` and ``analysis`` outputs below.
    "1.4.0": "003234aa770b7f48e4d42ee0e718895523371c24251dadb6e46dc8355b7e346c",
    # 1.5.0 is #1377: the winner, the recommendation and the Bayesian
    # decision read lower_is_better.  This dataset is higher-is-better
    # throughout, so its output is 1.4.0's.
    "1.5.0": "003234aa770b7f48e4d42ee0e718895523371c24251dadb6e46dc8355b7e346c",
    # 1.6.0 is #1385: a lower-is-better bandit's weights, regret and history
    # alpha/beta.  This dataset runs no bandit, so its output is 1.5.0's.
    "1.6.0": "003234aa770b7f48e4d42ee0e718895523371c24251dadb6e46dc8355b7e346c",
    # 1.7.0 is #439: count, duration and custom metrics are means in
    # /results.  This dataset has none, so its output is 1.6.0's.
    "1.7.0": "003234aa770b7f48e4d42ee0e718895523371c24251dadb6e46dc8355b7e346c",
    # 1.8.0 is #1496: the difference fields are added to the results' metric
    # results, which this fingerprint does not hash: 1.7.0's.
    "1.8.0": "003234aa770b7f48e4d42ee0e718895523371c24251dadb6e46dc8355b7e346c",
    # 1.9.0 is #1776: each segment's p-value is Fisher's exact test against
    # the control, which moves the breakdown's p-values below.
    "1.9.0": "aaa346cd662b90fd6251edbbffad936d6d0237df68ef7ffd98bc0f9288fa57b5",
    # 1.10.0 is #448: the dataset gains the balanced-groups estimate (the
    # ``balanced_groups`` output below), which no earlier version returns.
    "1.10.0": "11f01afb88c2d4f930234b60a8c4004a733743f4dbd9af81132c4349ffb52c23",
    # 1.11.0: a significant treatment against a control with no conversions
    # is the winner.  This dataset has no such control: 1.10.0's.
    "1.11.0": "11f01afb88c2d4f930234b60a8c4004a733743f4dbd9af81132c4349ffb52c23",
    # 1.12.0 is #1969: the breakdown's heterogeneity flag is a test of equal
    # percentage-point differences at the given alpha.  This dataset's flag
    # goes from True (lifts of both signs) to False (p 0.061), and the
    # dataset gains the walk data of #1969 (``breakdown_walk``, p 0.23).
    "1.12.0": "99d7a3cc572e1181cf24400c893b7fbe6889425247dc2f1a759171ca5db39f84",
    # 1.13.0 (#2041) changes a mean metric's p-value only; this dataset has
    # no mean metric: 1.12.0's.
    "1.13.0": "99d7a3cc572e1181cf24400c893b7fbe6889425247dc2f1a759171ca5db39f84",
    # 1.14.0 (#1934): a metric's conversion window; no fixture here has one,
    # so 1.13.0's entries.
    "1.14.0": "99d7a3cc572e1181cf24400c893b7fbe6889425247dc2f1a759171ca5db39f84",
    # 1.15.0: a revenue, count, duration or custom metric's sequential
    # analysis compares means, which no fixture here runs: 1.14.0's entries.
    "1.15.0": "99d7a3cc572e1181cf24400c893b7fbe6889425247dc2f1a759171ca5db39f84",
    # 1.16.0: a revenue, count, duration or custom metric's Bayesian
    # analysis compares means, which no fixture here runs: 1.15.0's entries.
    "1.16.0": "99d7a3cc572e1181cf24400c893b7fbe6889425247dc2f1a759171ca5db39f84",
    # 1.17.0 (#2383) changes only which metric an experiment with no
    # primary metric, or several, is analysed on: 1.16.0's entries.
    "1.17.0": "99d7a3cc572e1181cf24400c893b7fbe6889425247dc2f1a759171ca5db39f84",
    # 1.18.0: a revenue, count, duration or custom metric's sample-size
    # plan and daily series read its values, which no fixture here runs:
    # 1.17.0's entries.
    "1.18.0": "99d7a3cc572e1181cf24400c893b7fbe6889425247dc2f1a759171ca5db39f84",
    # 1.19.0: a revenue, count, duration or custom metric's live stream and
    # breakdown read its values, which no fixture here runs: 1.18.0's
    # entries.
    "1.19.0": "99d7a3cc572e1181cf24400c893b7fbe6889425247dc2f1a759171ca5db39f84",
    # 1.20.0: winsorization caps a revenue, count, duration or custom
    # metric's values when the experiment stores it, which no fixture here
    # runs: 1.19.0's entries.
    "1.20.0": "99d7a3cc572e1181cf24400c893b7fbe6889425247dc2f1a759171ca5db39f84",
    # 1.21.0: CUPED compares a revenue, count, duration or custom metric,
    # which no fixture here runs: 1.20.0's entries.
    "1.21.0": "99d7a3cc572e1181cf24400c893b7fbe6889425247dc2f1a759171ca5db39f84",
    # 1.22.0: a completed or archived experiment is INCONCLUSIVE where it was
    # CONTINUE_TESTING; no fixture here is one, so 1.21.0's entries.
    "1.22.0": "99d7a3cc572e1181cf24400c893b7fbe6889425247dc2f1a759171ca5db39f84",
    # 1.23.0 (#2513): a conversion metric's sequential analysis takes the
    # larger of the Agresti-Caffo and the pooled variance.  The dataset gains
    # an uneven-split case (``msprt_uneven``, ``cs_uneven``) that this moves;
    # without it the dataset still gives 1.22.0's 99d7a3cc.
    "1.23.0": "4b2e2353c7cdecf8045e248015c451888b64e8089b62b105cc9f6a3486db9a64",
    # 1.24.0 (#2514): the sequential analysis applies at most 0.01 of a
    # conversion metric's stored tau^2 and 0.001 of a mean's.  The dataset
    # gains a stored tau^2 of 1 through each entry point
    # (``analysis_stored_tau_1``, ``mean_analysis_stored_tau_1``), which this
    # moves; without them the dataset still gives 1.23.0's 4b2e2353.
    "1.24.0": "08e8bc2a1249b5e148ac1e266ab440909df2afa39c7bcd7ac400c35fcaee178e",
    # 1.25.0 (#2598): an experiment with decision criteria is decided from
    # them.  The dataset gains ``decide``'s answers on fixed inputs
    # (``decision``), and each confidence sequence here carries the observed
    # difference it is centred on (``point``); no number of the earlier
    # outputs moves.
    "1.25.0": "8d9740209f2a2579bae1f1638cbdaafb24f96914862d4ad5015e38a33d2a9b1e",
    # 1.26.0 (#2627): the sequential analysis and the live stream count an
    # experiment's days to its end date once it has passed; the routes count
    # them, and this dataset hands the analysis its days: 1.25.0's.
    "1.26.0": "8d9740209f2a2579bae1f1638cbdaafb24f96914862d4ad5015e38a33d2a9b1e",
    # 1.27.0 (#2599): a metric's delay and lookback, and retention metrics;
    # a metric with none of them is analysed as before, and no entry here
    # moves, so 1.26.0's entries.
    "1.27.0": "8d9740209f2a2579bae1f1638cbdaafb24f96914862d4ad5015e38a33d2a9b1e",
    # 1.28.0 (#2599): ratio metrics; a metric that is not a ratio is analysed
    # as before, and no entry here moves, so 1.27.0's entries.
    "1.28.0": "8d9740209f2a2579bae1f1638cbdaafb24f96914862d4ad5015e38a33d2a9b1e",
    # 1.29.0 (#2719): a conversion metric's Bayesian decision waits for 10 of
    # each outcome in every variant.  ``analyze`` returns ``decision_reason``
    # (None in ``bayesian`` and ``bayesian_aa``), and the dataset gains the
    # cases under the minimum (``bayesian_under_the_minimum``); without both
    # it still gives 1.28.0's 8d974020.
    "1.29.0": "493ff62f1788a5f5bf137566049274c55734884892793fd235f8e7de690a5518",
    # 1.30.0 (#2599): funnel metrics; a metric that is not a funnel is analysed
    # as before, and no entry here moves, so 1.29.0's entries.
    "1.30.0": "493ff62f1788a5f5bf137566049274c55734884892793fd235f8e7de690a5518",
    # 1.31.0 (#2599): the activation event; an experiment without one is
    # analysed as before, and no entry here moves, so 1.30.0's entries.
    "1.31.0": "493ff62f1788a5f5bf137566049274c55734884892793fd235f8e7de690a5518",
}

# Two ids where the control sorts AFTER the treatment, so an engine that
# guesses the control from the smaller id produces a different fingerprint.
_CONTROL = "ffffffff-0000-4000-8000-000000000002"
_TREATMENT = "00000000-0000-4000-8000-000000000001"
_SECOND_TREATMENT = "00000000-0000-4000-8000-000000000003"


def _canonical(value: Any) -> Any:
    """Reduce an output to JSON with floats at 10 significant digits.

    The rounding absorbs last-bit differences between BLAS/libm builds (the
    developer's laptop and the CI runner), and nothing an operator would see.
    """
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return _canonical(dataclasses.asdict(value))
    if isinstance(value, enum.Enum):
        return _canonical(value.value)
    if isinstance(value, dict):
        return {str(k): _canonical(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_canonical(v) for v in value]
    if isinstance(value, np.ndarray):
        return [_canonical(v) for v in value.tolist()]
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if isinstance(value, (int, np.integer)):
        return int(value)
    if isinstance(value, (float, np.floating)):
        f = float(value)
        if math.isnan(f) or math.isinf(f):
            return repr(f)
        return float(f"{f:.10g}")
    return value


#: The cases 1.29.0 added (#2719), under this output key: (variants as
#: (conversions, users), lower_is_better).  Each is far from the probability
#: threshold, so its decision before the minimum does not depend on the seed.
UNDER_THE_MINIMUM = "bayesian_under_the_minimum"
UNDER_THE_MINIMUM_CASES: Dict[str, Any] = {
    "empty_variant": (((0, 0), (50, 5000)), False),
    "one_conversion": (((1, 10), (10, 990)), False),
    "one_conversion_lower_is_better": (((1, 10), (10, 990)), True),
    "no_conversions": (((0, 20), (0, 980)), False),
}


def _bayesian_without_version(counts: Any, lower_is_better: bool) -> Dict[str, Any]:
    result = BayesianService().analyze(
        [{"conversions": c, "total": n} for c, n in counts],
        n_samples=20_000,
        seed=20260926,
        lower_is_better=lower_is_better,
    )
    result.pop("engine_version", None)
    return result


def _engine_outputs() -> Dict[str, Any]:
    """Run the fixed dataset through each analysis path."""
    outputs: Dict[str, Any] = {}

    # Frequentist helpers behind /results.
    analysis = AnalysisService(MagicMock())
    outputs["frequentist"] = {
        "z_test": analysis.z_test_proportions(120, 1000, 150, 1000),
        "welch": analysis.welch_t_test(
            [1.0, 2.5, 3.1, 4.8, 2.2, 3.3], [2.0, 3.5, 4.1, 5.2, 3.9, 4.4]
        ),
        "cohens_h": analysis.cohens_h(0.12, 0.15),
        "cohens_d": analysis.cohens_d(
            [1.0, 2.5, 3.1, 4.8, 2.2, 3.3], [2.0, 3.5, 4.1, 5.2, 3.9, 4.4]
        ),
        "wilson": analysis.wilson_confidence_interval(120, 1000, 0.95),
        "bonferroni": analysis.apply_bonferroni_correction(0.02, 3),
        "required_n": analysis.calculate_required_sample_size(0.12, 0.02),
        "bh": AnalysisService._adjusted_p_values(
            [0.01, 0.04, None, 0.03], "benjamini_hochberg"
        ),
    }

    # Dimensional breakdown (?breakdown=), control flagged on the larger id.
    dim = DimensionalAnalysisService()
    segments = {
        "desktop": {
            _TREATMENT: {
                "variant_name": "treatment",
                "is_control": False,
                "total": 400,
                "conversions": 70,
            },
            _CONTROL: {
                "variant_name": "control",
                "is_control": True,
                "total": 410,
                "conversions": 50,
            },
        },
        "mobile": {
            _TREATMENT: {
                "variant_name": "treatment",
                "is_control": False,
                "total": 300,
                "conversions": 30,
            },
            _CONTROL: {
                "variant_name": "control",
                "is_control": True,
                "total": 290,
                "conversions": 33,
            },
        },
    }
    segment_results = dim.compute_segment_results(segments, base_alpha=0.05)
    outputs["breakdown"] = {
        "segments": segment_results,
        "has_hte": dim.detect_hte(segment_results, alpha=0.05),
    }

    # The walk data of #1969 (1.12.0): the same lift in every platform, the
    # unknown segment below the heterogeneity test's floor.
    walk = {
        platform: {
            _TREATMENT: {
                "variant_name": "treatment",
                "is_control": False,
                "total": treatment[0],
                "conversions": treatment[1],
            },
            _CONTROL: {
                "variant_name": "control",
                "is_control": True,
                "total": control[0],
                "conversions": control[1],
            },
        }
        for platform, control, treatment in (
            ("web", (90, 7), (89, 16)),
            ("android", (88, 12), (88, 15)),
            ("ios", (84, 6), (84, 20)),
            ("unknown", (31, 1), (32, 4)),
        )
    }
    walk_results = dim.compute_segment_results(walk, base_alpha=0.05)
    outputs["breakdown_walk"] = {
        "segments": walk_results,
        "has_hte": dim.detect_hte(walk_results, alpha=0.05),
    }

    # Bayesian (/results bayesian_results, /bayesian), fixed seed.
    bayes = BayesianService().analyze(
        [{"conversions": 120, "total": 1000}, {"conversions": 150, "total": 1000}],
        n_samples=20_000,
        seed=20260926,
    )
    bayes.pop("engine_version", None)
    outputs["bayesian"] = bayes

    # Two identical 1% arms at 5,000 users each (#242): the expected loss is
    # below the default 0.001, so the pre-#242 rule answered STOP_WINNER; the
    # probability to be best is about 0.5, so the current rule answers CONTINUE.
    bayes_aa = BayesianService().analyze(
        [{"conversions": 50, "total": 5000}, {"conversions": 50, "total": 5000}],
        n_samples=20_000,
        seed=20260926,
    )
    bayes_aa.pop("engine_version", None)
    outputs["bayesian_aa"] = bayes_aa

    # A variant under the minimum of 10 of each outcome (1.29.0, #2719): each
    # case read STOP_WINNER before it and reads CONTINUE with
    # ``decision_reason`` too_little_data; no number moves.
    outputs[UNDER_THE_MINIMUM] = {
        name: _bayesian_without_version(counts, lower_is_better)
        for name, (counts, lower_is_better) in UNDER_THE_MINIMUM_CASES.items()
    }

    # Sequential (/sequential).
    seq = SequentialTestingService()
    outputs["sequential"] = {
        "msprt": seq.compute_msprt(120, 1000, 150, 1000),
        "cs": seq.compute_always_valid_ci(120, 1000, 150, 1000),
        # An uneven split whose small arm has no conversion yet (1.23.0,
        # #2513): the pooled variance is the larger, so Agresti-Caffo's alone
        # gives another lambda and interval.  120/1000 against 150/1000 does
        # not move between the two.
        "msprt_uneven": seq.compute_msprt(42, 408, 0, 38),
        "cs_uneven": seq.compute_always_valid_ci(42, 408, 0, 38),
        # The full analysis at a non-default alpha, 45 days into a 14-day
        # plan: pins the 1/alpha boundary, the empty alpha_spending (#232)
        # and the time-based case answering "continue", not futility.
        "analysis": seq.run_sequential_analysis(
            120,
            1000,
            150,
            1000,
            {
                "alpha": 0.01,
                "actual_days": 45,
                "expected_days": 14,
                "required_sample_size": 10000,
            },
        ),
        # A stored tau^2 of 1, through both entry points (1.24.0, #2514):
        # each analyses it at its limit, 0.01 for a conversion and 0.001 for
        # a mean.  0 of 3 against 1 of 1 stopped at 1 (Lambda 21.96).
        "analysis_stored_tau_1": seq.run_sequential_analysis(
            0, 3, 1, 1, {"tau_squared": 1.0}
        ),
        "mean_analysis_stored_tau_1": seq.run_mean_sequential_analysis(
            prepared_for_tests(
                [
                    (BinomialVariant(_CONTROL, "control", True), 8, 2, [4.0, 6.0]),
                    (
                        BinomialVariant(_TREATMENT, "treatment", False),
                        8,
                        5,
                        [5.0, 7.0, 9.0, 3.0, 8.0],
                    ),
                ]
            ),
            {"tau_squared": 1.0},
        ),
    }

    # CUPED (/cuped), deterministic covariates.
    rng = np.random.default_rng(7)
    cx = rng.normal(10.0, 2.0, 200)
    tx = rng.normal(10.0, 2.0, 200)
    cy = 0.8 * cx + rng.normal(0.0, 1.0, 200)
    ty = 0.8 * tx + 0.3 + rng.normal(0.0, 1.0, 200)
    outputs["cuped"] = CupedService.compute_cuped_effect(cy, cx, ty, tx)

    # The size-weighted estimate over balanced groups (/balanced-groups,
    # 1.10.0): three variants, one group small enough to be merged.
    arms = (
        Arm(_CONTROL, "control", True),
        Arm(_TREATMENT, "treatment", False),
        Arm(_SECOND_TREATMENT, "treatment b", False),
    )
    groups = [
        GroupCounts(
            "ios",
            {_CONTROL: (210, 21), _TREATMENT: (205, 31), _SECOND_TREATMENT: (208, 25)},
        ),
        GroupCounts(
            "web",
            {_CONTROL: (120, 30), _TREATMENT: (118, 33), _SECOND_TREATMENT: (121, 29)},
        ),
        GroupCounts(
            "other", {_CONTROL: (1, 0), _TREATMENT: (2, 1), _SECOND_TREATMENT: (3, 1)}
        ),
    ]
    outputs["balanced_groups"] = balanced_overall(
        groups,
        arms,
        confidence_level=0.95,
        correction_method="benjamini_hochberg",
    )

    # The verdict of an experiment with decision criteria (1.25.0, #2598):
    # 1,000 of 10,000 against 1,300 of 10,000, a 7-day minimum, started
    # 2026-11-01, against a target below the interval (ship), above it
    # (keep), and inside it (not yet); read early (not yet: the runtime);
    # completed on day 3 (inconclusive); and sequential, on the counts of a
    # 2,027/1,973 split, against a relative target of 0.25 (ship).
    outputs["decision"] = _decision_outputs(seq)

    return outputs


def _decision_outputs(seq: SequentialTestingService) -> Dict[str, Any]:
    """``decide``'s answers on fixed inputs, each time as text."""
    start = datetime(2026, 11, 1, tzinfo=timezone.utc)
    read_at = datetime(2026, 11, 9, tzinfo=timezone.utc)
    metric = SimpleNamespace(
        id="dddddddd-0000-4000-8000-000000000002",
        name="Purchase",
        is_primary=True,
        lower_is_better=False,
        metric_type="conversion",
    )

    def lead_of(control: tuple, treatment: tuple) -> Dict[str, Any]:
        return binomial_metric_result(
            [
                (BinomialVariant(_CONTROL, "control", True), *control),
                (BinomialVariant(_TREATMENT, "treatment", False), *treatment),
            ],
            0.05,
            "benjamini_hochberg",
            metric=metric,
        )

    lead = lead_of((10000, 1000), (10000, 1300))

    def run(criteria: Criteria, **fields: Any) -> Dict[str, Any]:
        values: Dict[str, Any] = {
            "criteria": criteria,
            "status": "active",
            "start_date": start,
            "end_date": None,
            "now": read_at,
            "total_users": 20000,
            "metrics": [lead],
            "sample_size_adequate": True,
            "minimum_sample_size": 100,
            "srm": {"p_value": 0.5, "warning": False},
        }
        values.update(fields)
        decision = decide(DecisionInputs(**values))
        return json.loads(
            json.dumps(
                decision.block(criteria, read_at) | {"sentence": decision.sentence},
                default=lambda value: value.isoformat(),
            )
        )

    def absolute(value: float) -> Criteria:
        return Criteria(Target("absolute", value), 7)

    sequence = seq.run_sequential_analysis(237, 2027, 303, 1973, {})
    interval = sequence.confidence_sequence
    return {
        "ship": run(absolute(0.005)),
        "keep": run(absolute(0.06)),
        "not_yet": run(absolute(0.035)),
        "early": run(absolute(0.005), now=start + timedelta(days=4, hours=12)),
        "ended": run(
            absolute(0.005), status="completed", end_date=start + timedelta(days=3)
        ),
        "sequential": run(
            Criteria(Target("relative", 0.25), 7),
            total_users=4000,
            metrics=[lead_of((2027, 237), (1973, 303))],
            sequential=True,
            interval=SequentialInterval(
                _TREATMENT, interval.lower, interval.upper, interval.point
            ),
        ),
    }


def _digest(outputs: Dict[str, Any]) -> str:
    payload = json.dumps(_canonical(outputs), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def engine_fingerprint() -> str:
    """sha256 of the canonical JSON of every analysis output."""
    return _digest(_engine_outputs())


def fingerprint_without_the_minimums_outputs() -> str:
    """The dataset without what 1.29.0 added (#2719): the cases under the
    minimum, and ``decision_reason`` in every ``BayesianService.analyze``
    output (1.28.0's ``analyze`` returned no such key)."""
    outputs = _engine_outputs()
    outputs.pop(UNDER_THE_MINIMUM)
    for key in ("bayesian", "bayesian_aa"):
        assert outputs[key].pop("decision_reason") is None
    return _digest(outputs)


def test_engine_output_matches_the_fingerprint_for_this_version():
    assert ENGINE_VERSION in ENGINE_FINGERPRINTS, (
        f"ENGINE_VERSION {ENGINE_VERSION} has no pinned fingerprint; add "
        f"{engine_fingerprint()!r} for it (see this module's docstring)."
    )
    actual = engine_fingerprint()
    assert actual == ENGINE_FINGERPRINTS[ENGINE_VERSION], (
        f"The statistics engine's output changed under ENGINE_VERSION "
        f"{ENGINE_VERSION} (fingerprint {actual}). An engine-changing PR "
        "bumps ENGINE_VERSION to the next minor and appends it to "
        "RELEASED_ENGINE_VERSIONS; never edit this version's fingerprint. "
        "See this module's docstring."
    )


def test_fingerprint_is_stable_within_a_process():
    assert engine_fingerprint() == engine_fingerprint()


def test_without_the_minimums_outputs_the_dataset_gives_1_28_0s_fingerprint():
    """1.29.0 (#2719) moves only what the minimum adds: without the cases
    under it, and without ``decision_reason``, the rest of the dataset hashes
    as 1.28.0 pinned it."""
    assert fingerprint_without_the_minimums_outputs() == ENGINE_FINGERPRINTS["1.28.0"]


def test_each_case_under_the_minimum_stopped_without_it(monkeypatch):
    """The cases 1.29.0 added tell the minimum apart: each reads CONTINUE
    with too_little_data, and STOP_WINNER with the minimum at 0 (the earlier
    rule), where the dataset no longer gives 1.29.0's fingerprint."""
    for name, (counts, lower) in UNDER_THE_MINIMUM_CASES.items():
        result = _bayesian_without_version(counts, lower)
        assert (result["decision"].value, result["decision_reason"]) == (
            "CONTINUE",
            "too_little_data",
        ), name
    monkeypatch.setattr(bayesian_service, "MIN_OUTCOME_COUNT", 0)
    for name, (counts, lower) in UNDER_THE_MINIMUM_CASES.items():
        result = _bayesian_without_version(counts, lower)
        assert (result["decision"].value, result["decision_reason"]) == (
            "STOP_WINNER",
            None,
        ), name
    assert engine_fingerprint() != ENGINE_FINGERPRINTS["1.29.0"]
