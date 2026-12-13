"""The breakdown of a revenue, count, duration or custom metric reads its
values per user (#2214).

``GET /results/{id}?breakdown=<dimension>`` gave such a metric, in each
segment, the share of users who sent its event (Fisher's exact test, and a
binomial heterogeneity test).  Each segment's ``mean`` is now its users' mean
per assigned user, from the values ``/results`` reads
(``mean_arms.prepare_segment_mean_arms``), with the t interval of the mean
at the Bonferroni threshold; each treatment is compared with the segment's
control by Welch's t-test (``mean_arms.welch_arms``), and the heterogeneity
flag is Cochran's Q over the first treatment's per-segment differences
(``dimensional_analysis_service.mean_heterogeneity_test``).

The dataset is ``mean_metrics_harness.SHARE_IS_NOT_THE_MEAN``: every ``ios``
buyer spends the high amount and every ``web`` buyer the low one, so the
segments' means are 6.0 and 7.8 (ios) and 4.0 and 5.2 (web), and weighted by
their users they are the headline's 5.0 and 6.5.  The references are scipy
and numpy on the same per-user lists, users with no value as 0.
"""

from __future__ import annotations

from typing import Dict, List, Tuple

import numpy as np
import pytest
from scipy import stats

from backend.app.api.v1.endpoints import results as results_module
from backend.app.services import mean_arms
from backend.app.services.dimensional_analysis_service import (
    MEAN_HTE_MIN_USERS_WITH_VALUE,
    mean_heterogeneity_test,
)
from backend.app.services.mean_arms import prepared_for_tests, welch_arms
from backend.app.services.sufficient_stats_analysis import BinomialVariant
from backend.tests.unit.services import mean_metrics_harness as harness

pytestmark = [pytest.mark.unit]

CONTROL = BinomialVariant(harness.CONTROL_ID, "Control", True)
TREATMENT = BinomialVariant(harness.TREATMENT_ID, "Treatment", False)


def _segment_values(platform: str, variant_id: str) -> List[float]:
    """Each assigned user's value in the segment and arm, 0.0 for none."""
    return [
        user.value if user.value is not None else 0.0
        for user in harness.SHARE_IS_NOT_THE_MEAN
        if user.variant_id == variant_id and user.platform == platform
    ]


def _rows(breakdown) -> Dict[Tuple[str, str], dict]:
    return {
        (segment["segment_value"], variant["variant_name"]): variant
        for segment in breakdown["segments"]
        for variant in segment["variants"]
    }


@pytest.mark.regression
def test_each_segment_reads_its_users_values(monkeypatch):
    breakdown = harness.run_view("breakdown", monkeypatch)
    rows = _rows(breakdown)

    assert rows["ios", "Control"]["mean"] == 6.0
    assert rows["ios", "Treatment"]["mean"] == 7.8
    assert rows["web", "Control"]["mean"] == 4.0
    assert rows["web", "Treatment"]["mean"] == 5.2
    assert breakdown["analysis"] == "mean"
    assert breakdown["metric_id"] == harness.METRIC_ID

    # Per variant the rows' users times their means add up to the headline.
    reference = harness.reference()
    for name, variant_id in (
        ("Control", harness.CONTROL_ID),
        ("Treatment", harness.TREATMENT_ID),
    ):
        users = sum(rows[p, name]["sample_size"] for p in harness.PLATFORMS)
        total = sum(
            rows[p, name]["sample_size"] * rows[p, name]["mean"]
            for p in harness.PLATFORMS
        )
        assert users == reference.users[variant_id]
        assert total / users == float(reference.means[variant_id])

    # The share of buyers is the same everywhere, and stays the conversions.
    for row in rows.values():
        assert (row["sample_size"], row["conversions"]) == (1000, 100)


def test_each_treatment_is_welchs_t_test_against_its_segment_control(monkeypatch):
    breakdown = harness.run_view("breakdown", monkeypatch)
    rows = _rows(breakdown)
    alpha = breakdown["adjusted_alpha"]
    assert alpha == 0.025
    for platform in harness.PLATFORMS:
        control = _segment_values(platform, harness.CONTROL_ID)
        treatment = _segment_values(platform, harness.TREATMENT_ID)
        expected = stats.ttest_ind(treatment, control, equal_var=False).pvalue
        row = rows[platform, "Treatment"]
        assert abs(row["p_value"] - expected) <= 1e-12, (
            platform,
            row["p_value"],
            expected,
        )
        assert row["is_significant"] is bool(expected < alpha)
        assert rows[platform, "Control"]["p_value"] is None
        for name, values in (("Control", control), ("Treatment", treatment)):
            interval = stats.t.interval(
                1 - alpha,
                len(values) - 1,
                loc=np.mean(values),
                scale=stats.sem(values),
            )
            lower, upper = rows[platform, name]["confidence_interval"]
            assert abs(lower - interval[0]) <= 1e-9 and abs(upper - interval[1]) <= 1e-9


def _arms(platform: str):
    return welch_arms(
        prepared_for_tests(
            [
                (
                    CONTROL,
                    1000,
                    100,
                    [v for v in _segment_values(platform, harness.CONTROL_ID) if v],
                ),
                (
                    TREATMENT,
                    1000,
                    100,
                    [v for v in _segment_values(platform, harness.TREATMENT_ID) if v],
                ),
            ]
        ),
        0.025,
    )


def _cochran_q(segments: List[Tuple[List[float], List[float]]]) -> Tuple[float, float]:
    """Cochran's Q and its chi-squared p-value, from numpy and scipy alone."""
    d, w = [], []
    for control, treatment in segments:
        d.append(np.mean(treatment) - np.mean(control))
        w.append(
            1.0
            / (
                np.var(treatment, ddof=1) / len(treatment)
                + np.var(control, ddof=1) / len(control)
            )
        )
    d, w = np.array(d), np.array(w)
    centre = (w * d).sum() / w.sum()
    q = float((w * (d - centre) ** 2).sum())
    return q, float(stats.chi2.sf(q, len(d) - 1))


def test_cochrans_q_on_the_segments_equals_the_reference():
    result = mean_heterogeneity_test([_arms(p) for p in harness.PLATFORMS])
    assert result is not None
    q, df, p = result
    expected_q, expected_p = _cochran_q(
        [
            (
                _segment_values(p, harness.CONTROL_ID),
                _segment_values(p, harness.TREATMENT_ID),
            )
            for p in harness.PLATFORMS
        ]
    )
    assert df == 1
    assert abs(q - expected_q) <= 1e-12 * max(1.0, expected_q), (q, expected_q)
    assert abs(p - expected_p) <= 1e-12, (p, expected_p)


@pytest.mark.regression
def test_the_flag_is_cochrans_q_on_the_means_not_a_test_of_the_shares(monkeypatch):
    """The same share of buyers in every segment and arm, but the treatment's
    ios buyers spend 300 where its web buyers keep the dataset's 52 and 78:
    the difference is not the same in both segments, which Cochran's Q
    finds and a test of the converting users cannot."""
    session = harness.ViewsSession(harness.experiment())
    harness.install(session, monkeypatch)

    def value_map(_db, experiment_id, variant_id, metric):
        out = {}
        for user in harness.SHARE_IS_NOT_THE_MEAN:
            if user.variant_id != str(variant_id) or user.value is None:
                continue
            treated_ios = (
                user.variant_id == harness.TREATMENT_ID and user.platform == "ios"
            )
            out[user.user_id] = 300.0 if treated_ios else float(user.value)
        return out

    monkeypatch.setattr(mean_arms, "_value_map", value_map)
    breakdown = results_module._compute_dimensional_breakdown(
        harness.EXPERIMENT_ID, harness.DIMENSION, session, 0.05
    ).model_dump(mode="json")
    assert session.unexpected == []
    assert breakdown["has_heterogeneous_effects"] is True
    assert breakdown["hte_warning"]


def test_a_segment_below_the_floor_is_not_tested():
    """Two segments, one with 19 users with a value in the treatment: only one
    segment is tested, so there is no test."""

    def arms(buyers: int, spend: float):
        return welch_arms(
            prepared_for_tests(
                [
                    (CONTROL, 400, 25, [10.0 + i for i in range(25)]),
                    (TREATMENT, 400, buyers, [spend + i for i in range(buyers)]),
                ]
            ),
            0.05,
        )

    assert MEAN_HTE_MIN_USERS_WITH_VALUE == 20
    assert mean_heterogeneity_test([arms(20, 50.0), arms(20, 10.0)]) is not None
    assert mean_heterogeneity_test([arms(19, 50.0), arms(20, 10.0)]) is None


def test_saved_segments_keep_reading_their_members_values(monkeypatch):
    """The members' reader is the breakdown's, keyed by user: a saved
    segment's arm still holds exactly its members' values."""
    session = harness.ViewsSession(harness.experiment())
    harness.install(session, monkeypatch)
    members = {f"{harness.CONTROL_ID[:8]}-{i:04d}" for i in (0, 10, 20, 1)}
    values = mean_arms._member_values(
        session,
        harness.EXPERIMENT_ID,
        harness.CONTROL_ID,
        session.experiment.metric_definitions[0],
        members,
    )
    assert sorted(values) == [40.0, 40.0, 60.0]
