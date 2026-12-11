"""The live results stream of a revenue, count, duration or custom metric
reads its values per user (#2214).

The stream's snapshot gave such a metric the share of users who sent its
event, compared by a pooled two-proportion z-test.  It now gives each
variant's ``mean`` per assigned user, from the values ``/results`` reads
(``mean_arms.prepare_mean_arms``), and each treatment's ``relative_lift`` and
``p_value`` on the means, by Welch's t-test, unadjusted
(``mean_arms.welch_arms``).  The snapshot names the metric
(``metric_name``) and how it was compared (``analysis``).
``conversion_count`` and ``conversion_rate`` stay the users who sent the
event and their share.

The dataset is ``mean_metrics_harness.SHARE_IS_NOT_THE_MEAN``: the same share
of buyers in both arms, and means of 5.0 and 6.5.  The p-value is checked
against scipy's Welch t-test on the same per-user lists, users with no value
as 0.
"""

from __future__ import annotations

from typing import List

import pytest
from scipy import stats

from backend.app.models.experiment import MetricType
from backend.app.services.mean_arms import prepared_for_tests, welch_arms
from backend.app.services.results_streaming_service import ResultsStreamingService
from backend.app.services.sufficient_stats_analysis import BinomialVariant
from backend.tests.unit.services import mean_metrics_harness as harness

pytestmark = [pytest.mark.unit]

#: The variant keys a conversion metric's snapshot has always carried.
PROPORTION_KEYS = {
    "key",
    "name",
    "participant_count",
    "conversion_count",
    "conversion_rate",
    "relative_lift",
    "p_value",
    "is_control",
}


def _per_user(variant_id: str) -> List[float]:
    """Each assigned user's value in the arm, 0.0 for a user with none."""
    return [
        user.value if user.value is not None else 0.0
        for user in harness.SHARE_IS_NOT_THE_MEAN
        if user.variant_id == variant_id
    ]


def _rows(snapshot):
    return {row["name"]: row for row in snapshot["variants"]}


@pytest.mark.regression
def test_the_live_stream_compares_the_means_per_user(monkeypatch):
    snapshot = harness.run_view("live", monkeypatch)
    rows = _rows(snapshot)
    control, treatment = rows["Control"], rows["Treatment"]
    reference = harness.reference()

    assert treatment["mean"] - control["mean"] == float(reference.difference)
    assert (control["mean"], treatment["mean"]) == (5.0, 6.5)
    assert snapshot["analysis"] == "mean"
    assert snapshot["metric_name"] == "Revenue per user"

    expected = stats.ttest_ind(
        _per_user(harness.TREATMENT_ID), _per_user(harness.CONTROL_ID), equal_var=False
    ).pvalue
    assert abs(treatment["p_value"] - expected) <= 1e-12, (
        treatment["p_value"],
        expected,
    )
    assert treatment["relative_lift"] == 0.3
    assert control["p_value"] is None and control["relative_lift"] == 0.0
    assert snapshot["is_significant"] is True

    # The share of buyers is the same in both arms, and stays the share.
    for row in (control, treatment):
        assert (row["participant_count"], row["conversion_count"]) == (2000, 200)
        assert row["conversion_rate"] == 0.1


def test_a_conversion_metric_keeps_its_z_test_and_its_keys(monkeypatch):
    """A conversion primary metric's snapshot is the share and the pooled
    z-test, as before; it gains only ``metric_name`` and ``analysis``."""
    session = harness.ViewsSession(harness.experiment())
    session.experiment.metric_definitions[0].metric_type = MetricType.CONVERSION
    harness.install(session, monkeypatch)
    snapshot = ResultsStreamingService(lambda: session)._compute_snapshot(
        harness.EXPERIMENT_ID, session, harness.AS_OF.isoformat()
    )
    assert session.unexpected == []
    assert snapshot["analysis"] == "proportion"
    assert snapshot["metric_name"] == "Revenue per user"
    rows = _rows(snapshot)
    for row in rows.values():
        assert set(row) == PROPORTION_KEYS
        assert row["conversion_rate"] == 0.1
    # The same share in both arms: no lift, and the z-test's p of 1.
    assert rows["Treatment"]["relative_lift"] == 0.0
    assert rows["Treatment"]["p_value"] == 1.0
    assert snapshot["is_significant"] is False


def test_a_control_mean_of_zero_gives_no_relative_lift(monkeypatch):
    """With no buyer in the control, the relative lift is 0.0 (the snapshot's
    value for "none", as for a control with no conversions); the p-value is
    still Welch's."""
    session = harness.ViewsSession(harness.experiment())
    harness.install(session, monkeypatch)

    def value_totals(_self, experiment_id, variant_id, events):
        if str(variant_id) == harness.CONTROL_ID:
            return []
        return [
            float(u.value)
            for u in harness.SHARE_IS_NOT_THE_MEAN
            if u.variant_id == str(variant_id) and u.value is not None
        ]

    monkeypatch.setattr(harness.AnalysisService, "value_totals", value_totals)
    snapshot = ResultsStreamingService(lambda: session)._compute_snapshot(
        harness.EXPERIMENT_ID, session, harness.AS_OF.isoformat()
    )
    rows = _rows(snapshot)
    assert rows["Control"]["mean"] == 0.0
    assert rows["Treatment"]["mean"] == 6.5
    assert rows["Treatment"]["relative_lift"] == 0.0
    expected = stats.ttest_ind(
        _per_user(harness.TREATMENT_ID), [0.0] * harness.USERS_PER_ARM, equal_var=False
    ).pvalue
    assert abs(rows["Treatment"]["p_value"] - expected) <= 1e-12


def test_a_negative_control_mean_is_divided_by_its_size(monkeypatch):
    """A custom metric whose control's buyers each net -10 (a refund): the
    control's mean is -1.0, the treatment's 6.5, and the relative lift is the
    difference over the size of the control's mean, +7.5, so a treatment
    above the control reads as a rise, as ``/results`` reads it."""
    session = harness.ViewsSession(harness.experiment())
    harness.install(session, monkeypatch)

    def value_totals(_self, experiment_id, variant_id, events):
        return [
            -10.0 if str(variant_id) == harness.CONTROL_ID else float(u.value)
            for u in harness.SHARE_IS_NOT_THE_MEAN
            if u.variant_id == str(variant_id) and u.value is not None
        ]

    monkeypatch.setattr(harness.AnalysisService, "value_totals", value_totals)
    snapshot = ResultsStreamingService(lambda: session)._compute_snapshot(
        harness.EXPERIMENT_ID, session, harness.AS_OF.isoformat()
    )
    assert session.unexpected == []
    rows = _rows(snapshot)
    assert (rows["Control"]["mean"], rows["Treatment"]["mean"]) == (-1.0, 6.5)
    assert rows["Treatment"]["relative_lift"] == 7.5


@pytest.mark.parametrize(
    ("control", "treatment"),
    [
        # One treatment user: no variance of their mean.
        ((10, [5.0, 7.0]), (1, [9.0])),
        # No value differs from its arm's mean in either arm.
        ((10, []), (10, [])),
        ((2, [3.0, 3.0]), (2, [4.0, 4.0])),
    ],
)
def test_there_is_no_p_value_below_2_users_or_when_no_value_differs(control, treatment):
    """Welch's t-test is undefined there: the treatment's p-value is None,
    and so is the interval of an arm below 2 users or with no spread; the
    means are still each arm's mean per user."""
    arms = welch_arms(
        prepared_for_tests(
            [
                (
                    BinomialVariant("c", "Control", True),
                    control[0],
                    len(control[1]),
                    control[1],
                ),
                (
                    BinomialVariant("t", "Treatment", False),
                    treatment[0],
                    len(treatment[1]),
                    treatment[1],
                ),
            ]
        ),
        0.05,
    )
    by_name = {arm.variant.name: arm for arm in arms}
    assert by_name["Treatment"].p_value is None
    assert by_name["Treatment"].difference_variance is None
    assert by_name["Control"].p_value is None
    assert by_name["Treatment"].mean == sum(treatment[1]) / treatment[0]
    for arm, (n, values) in (
        (by_name["Control"], control),
        (by_name["Treatment"], treatment),
    ):
        if n < 2 or len(set(values + [0.0] * (n - len(values)))) == 1:
            assert arm.interval is None
