"""
The Breakdowns view of a revenue metric shows revenue per user in each
segment, and so does the Breakdowns view of a count, duration or custom
metric, which ``/results`` analyses as a mean too (#2214): the test runs for
each of ``MEAN_METRIC_TYPES``.

``GET /api/v1/results/{id}?breakdown=<dimension>`` gives, per segment and
variant, the users in the segment, the users among them who sent the primary
metric's event (``conversions``), and their ``mean`` per assigned user of the
metric's values, from the values the headline reads; each treatment is
compared with the control by Welch's t-test.  So per variant the rows' users
times their means add up to the headline's total, here with one segment the
headline itself.  ``GET /api/v1/experiments/{id}/segmented-results/<dimension>``
gives the same ``mean``.  The breakdown names its metric (``metric_id``) and
says ``analysis: "mean"``.

The dataset is one segment, ``country = US``, 4 users per arm, every event
carrying the segment in its metadata:

* control: users 0 and 1 buy (100 and 300); users 2 and 3 only add to cart;
* treatment: users 0, 1 and 2 buy (1000 each); user 3 only adds to cart.

Share of buyers: control 2 of 4 = 0.5, treatment 3 of 4 = 0.75.  Revenue per
user: 100 and 750 (a duration or custom metric the same; a count metric
counts one event per buyer, 0.5 and 0.75).

Rows created here are deleted in fixture teardown because the shared test
database is not truncated between tests.
"""

from __future__ import annotations

import statistics
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from scipy import stats

from backend.app.models.analysis_snapshot import AnalysisSnapshot
from backend.app.models.assignment import Assignment
from backend.app.models.event import Event
from backend.app.models.experiment import (
    ExperimentStatus,
    ExperimentType,
    Metric,
    MetricType,
    Variant,
)
from backend.app.services.sufficient_stats_analysis import MEAN_METRIC_TYPES

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

USERS = 4
#: (arm, user index, event name, value)
EVENTS = [
    ("control", 0, "purchase", 100.0),
    ("control", 1, "purchase", 300.0),
    ("control", 2, "add_to_cart", None),
    ("control", 3, "add_to_cart", None),
    ("treatment", 0, "purchase", 1000.0),
    ("treatment", 1, "purchase", 1000.0),
    ("treatment", 2, "purchase", 1000.0),
    ("treatment", 3, "add_to_cart", None),
]


def _user(exp, arm, i):
    return f"rbs-{exp.key}-{arm}-{i}"


@pytest.fixture(params=MEAN_METRIC_TYPES)
def experiment(request, db_session, make_experiment):
    suffix = uuid.uuid4().hex[:8]
    exp = make_experiment(
        name=f"Breakdown revenue {suffix}",
        key=f"breakdown-revenue-{suffix}",
        status=ExperimentStatus.ACTIVE,
        experiment_type=ExperimentType.A_B,
        start_date=datetime.now(timezone.utc) - timedelta(days=2),
    )
    db_session.add_all(
        [
            Variant(
                experiment_id=exp.id,
                name="control",
                is_control=True,
                traffic_allocation=50,
            ),
            Variant(
                experiment_id=exp.id,
                name="treatment",
                is_control=False,
                traffic_allocation=50,
            ),
            Metric(
                experiment_id=exp.id,
                name="Order value",
                event_name="purchase",
                metric_type=MetricType(request.param),
                is_primary=True,
                minimum_sample_size=1,
            ),
        ]
    )
    db_session.commit()
    db_session.refresh(exp)
    ids = {v.name: v.id for v in exp.variants}
    db_session.add_all(
        Assignment(
            experiment_id=exp.id,
            variant_id=ids[arm],
            user_id=_user(exp, arm, i),
        )
        for arm in ids
        for i in range(USERS)
    )
    at = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    db_session.add_all(
        Event(
            event_type=name,
            event_name=name,
            user_id=_user(exp, arm, i),
            experiment_id=exp.id,
            variant_id=ids[arm],
            value=value,
            event_metadata={"country": "US"},
            created_at=at,
        )
        for arm, i, name, value in EVENTS
    )
    db_session.commit()
    db_session.refresh(exp)
    yield exp
    db_session.rollback()
    for model in (AnalysisSnapshot, Event, Assignment):
        db_session.query(model).filter(model.experiment_id == exp.id).delete(
            synchronize_session=False
        )
    db_session.commit()


#: Each arm's per-user values (users with none as 0), by whether the metric
#: counts events.
PER_USER = {
    False: {"control": [100.0, 300.0, 0.0, 0.0], "treatment": [1000.0] * 3 + [0.0]},
    True: {"control": [1.0, 1.0, 0.0, 0.0], "treatment": [1.0] * 3 + [0.0]},
}


@pytest.mark.regression
def test_a_revenue_metric_breakdown_is_its_mean_per_user(admin_client, experiment):
    response = admin_client.get(
        f"/api/v1/results/{experiment.id}",
        params={"use_cache": "false", "breakdown": "country"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    [metric] = body["metrics"]
    values = PER_USER[metric["metric_type"] == MetricType.COUNT.value]

    # The breakdown of the same experiment is its mean per assigned user ...
    breakdown = body["breakdown"]
    [segment] = breakdown["segments"]
    assert segment["segment_value"] == "US"
    arms = {v["variant_name"]: v for v in segment["variants"]}
    assert arms["control"]["mean"] == pytest.approx(statistics.fmean(values["control"]))
    assert arms["treatment"]["mean"] == pytest.approx(
        statistics.fmean(values["treatment"])
    )
    assert (breakdown["analysis"], breakdown["metric_id"]) == (
        "mean",
        metric["metric_id"],
    )

    # ... the headline's, as one segment holds every user ...
    assert metric["analysis"] == "mean"
    headline = {v["variant_name"]: v for v in metric["variants"]}
    for name in ("control", "treatment"):
        assert arms[name]["sample_size"] == headline[name]["sample_size"]
        assert arms[name]["mean"] == pytest.approx(headline[name]["mean"], rel=1e-12)

    # ... compared by Welch's t-test, while conversions stay the buyers.
    expected = stats.ttest_ind(
        values["treatment"], values["control"], equal_var=False
    ).pvalue
    assert arms["treatment"]["p_value"] == pytest.approx(expected, rel=1e-9)
    assert arms["control"]["p_value"] is None
    assert (arms["control"]["sample_size"], arms["control"]["conversions"]) == (4, 2)
    assert (arms["treatment"]["sample_size"], arms["treatment"]["conversions"]) == (
        4,
        3,
    )


def test_segmented_results_give_the_same_mean_per_user(admin_client, experiment):
    response = admin_client.get(
        f"/api/v1/experiments/{experiment.id}/segmented-results/country"
    )
    assert response.status_code == 200, response.text
    [segment] = response.json()["segments"]
    [metric] = segment["metrics"]
    assert metric["analysis"] == "mean"
    arms = {v["variant_name"]: v for v in metric["variants"]}
    values = PER_USER[experiment.metric_definitions[0].metric_type == MetricType.COUNT]
    assert arms["control"]["mean"] == pytest.approx(statistics.fmean(values["control"]))
    assert arms["treatment"]["mean"] == pytest.approx(
        statistics.fmean(values["treatment"])
    )
    # The share stays a percentage of the segment's users, with no test.
    assert (
        arms["control"]["conversion_rate"],
        arms["treatment"]["conversion_rate"],
    ) == (
        50.0,
        75.0,
    )
