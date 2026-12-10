"""
``GET /api/v1/results/{id}`` analyses a revenue metric per assigned user (#439),
through the real routes, a real database and events sent to
``POST /api/v1/tracking/track``.

Each assigned user is one unit worth the total of their purchase values, 0
for a user who bought nothing.  The arms are compared with Welch's t-test, and
each treatment carries its difference from the control per user with the
interval.  The expected numbers come from scipy on the per-user arrays.

The dataset is fixed, 10 users per arm, assigned through the ORM so the arms
are known:

* control: 20 and 35.5, and one purchase sent with no value;
* treatment: a repeat buyer (20, then 40), 60, 35.5 and 12.25.

Events that must count nowhere are added: a purchase from a user with no
assignment, one tagged with the control's variant from a user assigned to the
treatment, one with no variant, another event's value, and an event of a type
in ``EXPOSURE_EVENT_TYPES`` that carries the metric's event name and a value.

A refund, a negative value, is added to its buyer's total: that has its own
small experiment.

Values the tracking routes refuse since #1630 (not finite, or beyond 10^12 in
size) are written by SQL, as events stored before then hold them.

The export and the analyses that stay on the share of buyers are held for
every type ``/results`` analyses as a mean (#439): the same events, with the
metric's type set to each of ``MEAN_METRIC_TYPES``.

Rows created here are deleted in fixture teardown because the shared test
database is not truncated between tests.
"""

from __future__ import annotations

import asyncio
import json
import math
import uuid
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest
from scipy import stats

from backend.app.models.analysis_snapshot import AnalysisSnapshot
from backend.app.models.assignment import Assignment
from backend.app.models.event import Event, EventType
from backend.app.models.experiment import (
    ExperimentStatus,
    ExperimentType,
    Metric,
    MetricType,
    Variant,
)
from backend.app.services.permutation_test import (
    comparison_seed,
    listed_values,
    permutation_t_p_value,
    permutations_for,
)
from backend.app.services.results_streaming_service import ResultsStreamingService
from backend.app.services.sufficient_stats_analysis import MEAN_METRIC_TYPES

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

USERS = 10
#: Purchases sent through the tracking API: (arm, user index, value or None).
PURCHASES = [
    ("control", 0, 20.0),
    ("control", 1, 35.5),
    ("control", 2, None),
    ("treatment", 0, 20.0),
    ("treatment", 0, 40.0),
    ("treatment", 1, 60.0),
    ("treatment", 2, 35.5),
    ("treatment", 3, 12.25),
]
CONTROL_Y = np.array([20.0, 35.5] + [0.0] * 8)
TREATMENT_Y = np.array([60.0, 60.0, 35.5, 12.25] + [0.0] * 6)
#: The same purchases counted per user, for a count metric: every event is 1,
#: the no-value one included.
CONTROL_COUNTS = np.array([1.0, 1.0, 1.0] + [0.0] * 7)
TREATMENT_COUNTS = np.array([2.0, 1.0, 1.0, 1.0] + [0.0] * 6)
#: Each mean type's per-user arrays for the dataset above.
PER_USER = {
    metric_type: (
        (CONTROL_COUNTS, TREATMENT_COUNTS)
        if metric_type == "count"
        else (CONTROL_Y, TREATMENT_Y)
    )
    for metric_type in MEAN_METRIC_TYPES
}


def _cleanup(db_session, exp):
    db_session.rollback()
    for model in (AnalysisSnapshot, Event, Assignment):
        db_session.query(model).filter(model.experiment_id == exp.id).delete(
            synchronize_session=False
        )
    db_session.query(Event).filter(Event.user_id.like(f"rpu-{exp.key}-%")).delete(
        synchronize_session=False
    )
    db_session.commit()


def _user(exp, arm, i):
    return f"rpu-{exp.key}-{arm}-{i}"


def _make(
    db_session,
    make_experiment,
    users,
    metric_type=MetricType.REVENUE,
    variance_reduction_config=None,
):
    suffix = uuid.uuid4().hex[:8]
    extra = (
        {}
        if variance_reduction_config is None
        else {"variance_reduction_config": variance_reduction_config}
    )
    exp = make_experiment(
        **extra,
        name=f"Checkout total {suffix}",
        key=f"checkout-total-{suffix}",
        status=ExperimentStatus.ACTIVE,
        experiment_type=ExperimentType.A_B,
        start_date=datetime.now(timezone.utc) - timedelta(days=2),
        bayesian_enabled=True,
        bayesian_config={"prior_family": "beta", "alpha": 1.0, "beta": 1.0},
        sequential_testing_enabled=True,
        sequential_testing_config={"method": "msprt"},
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
                metric_type=metric_type,
                is_primary=True,
                minimum_sample_size=5,
            ),
        ]
    )
    db_session.commit()
    db_session.refresh(exp)
    db_session.add_all(
        Assignment(
            experiment_id=exp.id,
            variant_id=variant.id,
            user_id=_user(exp, variant.name, i),
        )
        for variant in exp.variants
        for i in range(users)
    )
    db_session.commit()
    db_session.refresh(exp)
    return exp


def _track(client, exp, user_id, value, event="purchase"):
    body = {
        "event_type": event,
        "event_name": event,
        "user_id": user_id,
        "experiment_key": exp.key,
    }
    if value is not None:
        body["value"] = value
    # Python's own encoder, which writes NaN and Infinity as JavaScript does;
    # the test client's refuses them.
    response = client.post(
        "/api/v1/tracking/track",
        content=json.dumps(body),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code in (200, 201), response.text
    return response


def _variant_ids(exp):
    return {v.name: v.id for v in exp.variants}


@pytest.fixture
def experiment(admin_client, db_session, make_experiment):
    yield from _experiment(admin_client, db_session, make_experiment)


@pytest.fixture(params=MEAN_METRIC_TYPES)
def mean_experiment(request, admin_client, db_session, make_experiment):
    """The same experiment with its metric of each type analysed as a mean."""
    yield from _experiment(
        admin_client, db_session, make_experiment, MetricType(request.param)
    )


def _experiment(admin_client, db_session, make_experiment, metric_type=None):
    exp = _make(db_session, make_experiment, USERS, metric_type or MetricType.REVENUE)
    ids = _variant_ids(exp)
    for arm, i, value in PURCHASES:
        _track(admin_client, exp, _user(exp, arm, i), value)
    # Counted nowhere: no assignment (the event has no variant) ...
    _track(admin_client, exp, f"rpu-{exp.key}-stranger", 1000.0)
    # ... another event's value ...
    _track(admin_client, exp, _user(exp, "control", 5), 1000.0, event="add_to_cart")
    at = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    db_session.add_all(
        [
            # ... tagged with the control from a user assigned to the treatment ...
            Event(
                event_type="purchase",
                event_name="purchase",
                user_id=_user(exp, "treatment", 4),
                experiment_id=exp.id,
                variant_id=ids["control"],
                value=1000.0,
                created_at=at,
            ),
            # ... an assigned user's purchase stored with no variant ...
            Event(
                event_type="purchase",
                event_name="purchase",
                user_id=_user(exp, "control", 3),
                experiment_id=exp.id,
                variant_id=None,
                value=1000.0,
                created_at=at,
            ),
            # ... and an EXPOSURE_EVENT_TYPES event with the metric's name and a value.
            Event(
                event_type=EventType.EXPOSURE.value,
                event_name="purchase",
                user_id=_user(exp, "control", 6),
                experiment_id=exp.id,
                variant_id=ids["control"],
                value=1000.0,
                created_at=at,
            ),
        ]
    )
    db_session.commit()
    yield exp
    _cleanup(db_session, exp)


def _results(client, exp, **params):
    response = client.get(
        f"/api/v1/results/{exp.id}", params={"use_cache": "false", **params}
    )
    assert response.status_code == 200, response.text
    # A value the response could not carry as JSON would show here.
    for word in ("NaN", "Infinity"):
        assert word not in response.text
    return response.json()


def _arms(result):
    [metric] = result["metrics"]
    by_name = {v["variant_name"]: v for v in metric["variants"]}
    return metric, by_name["control"], by_name["treatment"]


def _permutation_p(metric, control_y, treatment_y, alpha=0.05):
    """The permutation test's p-value (#2041) for these per-user values,
    zeros included, under this metric's and its variants' ids: what
    ``per_user_mean_metric_result`` gives when the database's totals are
    exactly these values.  The seed comes from the ids the response names."""
    control = next(v for v in metric["variants"] if v["is_control"])
    treatment = next(v for v in metric["variants"] if not v["is_control"])
    listed_c, listed_t = listed_values([control_y, treatment_y])
    permutations = permutations_for(1, alpha)
    seed = comparison_seed(
        metric["metric_id"],
        control["variant_id"],
        treatment["variant_id"],
        len(control_y),
        len(treatment_y),
        listed_c.size,
        listed_t.size,
        permutations,
    )
    return permutation_t_p_value(
        listed_c,
        len(control_y),
        listed_t,
        len(treatment_y),
        seed=seed,
        permutations=permutations,
    )


def test_a_revenue_metric_is_analysed_per_assigned_user(admin_client, experiment):
    metric, control, treatment = _arms(_results(admin_client, experiment))
    welch = stats.ttest_ind(TREATMENT_Y, CONTROL_Y, equal_var=False)

    assert metric["metric_type"] == "revenue"
    assert metric["analysis"] == "mean"
    # Every assigned user is in n, buyers or not; the no-value buyer too.
    assert (control["sample_size"], treatment["sample_size"]) == (USERS, USERS)
    # The buyers: the users who sent the purchase, whatever its value.
    assert (control["conversions"], treatment["conversions"]) == (3, 4)
    # Non-buyers are 0, the repeat buyer is one user of 60, and the 1000s
    # count nowhere.
    assert control["mean"] == pytest.approx(5.55, rel=1e-9)
    assert treatment["mean"] == pytest.approx(16.775, rel=1e-9)
    assert control["std_dev"] == pytest.approx(np.std(CONTROL_Y, ddof=1), rel=1e-9)
    assert treatment["std_dev"] == pytest.approx(np.std(TREATMENT_Y, ddof=1), rel=1e-9)
    for variant, y in ((control, CONTROL_Y), (treatment, TREATMENT_Y)):
        half = stats.t.ppf(0.975, len(y) - 1) * stats.sem(y)
        assert variant["confidence_interval"] == pytest.approx(
            [y.mean() - half, y.mean() + half], rel=1e-9
        )
    assert treatment["statistical_test_used"] == "permutation_t_test"
    assert treatment["p_value"] == _permutation_p(metric, CONTROL_Y, TREATMENT_Y)
    assert treatment["absolute_difference"] == pytest.approx(11.225, rel=1e-9)
    assert treatment["absolute_difference_ci"] == pytest.approx(
        list(welch.confidence_interval(0.95)), rel=1e-9
    )
    assert treatment["relative_improvement_pct"] == pytest.approx(
        (16.775 - 5.55) / 5.55 * 100, rel=1e-9
    )
    assert control["absolute_difference"] is None


def test_the_difference_interval_follows_the_requested_level(admin_client, experiment):
    _, _, treatment = _arms(_results(admin_client, experiment, confidence_level=0.9))
    welch = stats.ttest_ind(TREATMENT_Y, CONTROL_Y, equal_var=False)
    assert treatment["absolute_difference_ci"] == pytest.approx(
        list(welch.confidence_interval(0.9)), rel=1e-9
    )


def test_the_export_leaves_the_rate_empty_for_a_revenue_primary(
    admin_client, mean_experiment
):
    """The export's rows for a primary metric analysed as a mean (a revenue,
    count, duration or custom metric): no rate, the buyers, and the
    permutation test's p-value."""
    experiment = mean_experiment
    metric, _, treatment = _arms(_results(admin_client, experiment))
    assert metric["analysis"] == "mean"
    control_y, treatment_y = PER_USER[metric["metric_type"]]
    response = admin_client.get("/api/v1/export/variants", params={"format": "json"})
    assert response.status_code == 200, response.text
    rows = {
        row["variant_name"]: row
        for row in response.json()
        if row["experiment_id"] == str(experiment.id)
    }
    assert rows["control"]["conversion_rate"] is None
    assert rows["treatment"]["conversion_rate"] is None
    assert (rows["control"]["conversions"], rows["treatment"]["conversions"]) == (3, 4)
    assert rows["control"]["p_value"] is None
    assert rows["treatment"]["p_value"] == pytest.approx(treatment["p_value"])
    assert rows["treatment"]["p_value"] == pytest.approx(
        _permutation_p(metric, control_y, treatment_y), rel=1e-12
    )


class _SharedSession:
    """The test session, handed to the streaming service; close() is a no-op."""

    def __init__(self, session):
        self._session = session

    def __getattr__(self, name):
        return getattr(self._session, name)

    def close(self):
        pass


@pytest.mark.regression
def test_cuped_compares_a_mean_metric_on_the_values_results_reads(
    admin_client, mean_experiment
):
    """CUPED compares a metric analysed as a mean (a revenue, count, duration
    or custom metric) on each assigned user's value, as ``/results`` reads
    it: with the experiment's method ``none``, the same users and the same
    difference in means, unadjusted.  Every other analysis reads its values
    too: ``test_the_sequential_analysis_of_a_mean_metric_compares_its_means``,
    ``test_the_bayesian_analysis_of_a_mean_metric_compares_its_means``,
    ``test_the_sample_size_and_daily_series_of_a_mean_metric_read_its_values``,
    ``test_the_live_stream_of_a_mean_metric_reads_its_values`` and, for the
    breakdowns, ``test_revenue_breakdown_mean_per_user.py``."""
    experiment = mean_experiment
    metric, control, treatment = _arms(_results(admin_client, experiment))
    assert metric["analysis"] == "mean"

    cuped = admin_client.get(f"/api/v1/results/{experiment.id}/cuped")
    assert cuped.status_code == 200, cuped.text
    [row] = cuped.json()["metrics"]
    assert row["unavailable_reason"] is None
    assert (row["analysis"], row["method"], row["theta"]) == ("mean", "none", 0.0)
    assert (row["control_sample_size"], row["treatment_sample_size"]) == (
        control["sample_size"],
        treatment["sample_size"],
    )
    assert row["adjusted_control_mean"] == pytest.approx(control["mean"], rel=1e-12)
    assert row["adjusted_treatment_mean"] == pytest.approx(treatment["mean"], rel=1e-12)
    control_y, treatment_y = PER_USER[metric["metric_type"]]
    assert row["unadjusted_effect"] == pytest.approx(
        treatment_y.mean() - control_y.mean(), rel=1e-12
    )


@pytest.mark.regression
def test_cuped_reads_each_arms_values_as_results_does(
    admin_client, experiment, db_session, monkeypatch
):
    """CUPED's values per arm, before they are centred, are the ones
    ``/results`` reads: the same users and total per arm.  A purchase tagged
    with the control from a user assigned to the treatment, and one tagged
    with the control from a user with no assignment, count in no arm: the
    control's events read by user hold 20, 35.5, 1,000 and 500, its users'
    values only 20 and 35.5."""
    from backend.app.api.v1.endpoints import results as results_module
    from backend.app.services.analysis_service import AnalysisService
    from backend.app.services.mean_arms import _value_map, prepare_mean_arms

    exp = experiment
    ids = _variant_ids(exp)
    db_session.add(
        Event(
            event_type="purchase",
            event_name="purchase",
            user_id=f"rpu-{exp.key}-unassigned",
            experiment_id=exp.id,
            variant_id=ids["control"],
            value=500.0,
            created_at=(datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(),
        )
    )
    db_session.commit()
    seen = []
    real = results_module.prepare_cuped_mean_arms

    def spy(*args, **kwargs):
        prepared = real(*args, **kwargs)
        seen.append(prepared)
        return prepared

    monkeypatch.setattr(results_module, "prepare_cuped_mean_arms", spy)
    response = admin_client.get(f"/api/v1/results/{exp.id}/cuped")
    assert response.status_code == 200, response.text

    [prepared] = seen
    service = AnalysisService(db_session)
    metric = exp.metric_definitions[0]
    counts = service.calculate_metric_results(exp, metric)["variant_results"]
    headline = prepare_mean_arms(service, exp, metric, counts)

    def by_arm(arms):
        return {
            str(variant.id): (n, math.fsum(values), sorted(values))
            for variant, n, _, values in arms
        }

    assert by_arm(prepared.arms) == by_arm(headline.arms)
    assert by_arm(prepared.arms)[str(ids["control"])] == (USERS, 55.5, [20.0, 35.5])
    assert by_arm(prepared.arms)[str(ids["treatment"])] == (
        USERS,
        167.75,
        [12.25, 35.5, 60.0, 60.0],
    )
    read_by_user = _value_map(db_session, exp.id, ids["control"], metric)
    assert sorted(read_by_user.values()) == [20.0, 35.5, 500.0, 1000.0]


@pytest.mark.regression
def test_the_live_stream_of_a_mean_metric_reads_its_values(
    admin_client, db_session, mean_experiment
):
    """The Live tab's snapshot (GET /ws/experiments/{id}/results) gives each
    variant's mean per assigned user, the means ``/results`` reports, and the
    treatment's p-value by Welch's t-test on the same per-user values; its
    ``conversion_count`` and ``conversion_rate`` stay the users who sent the
    event, 3 of 10 in the control and 4 of 10 in the treatment."""
    experiment = mean_experiment
    body = _results(admin_client, experiment)
    metric = body["metrics"][0]
    means = {v["variant_name"]: v["mean"] for v in metric["variants"]}
    control_values, treatment_values = PER_USER[metric["metric_type"]]

    service = ResultsStreamingService(lambda: _SharedSession(db_session))
    live = asyncio.run(service.get_live_snapshot(str(experiment.id)))
    assert live.get("event") == "results_update", live
    assert (live["analysis"], live["metric_name"]) == ("mean", metric["metric_name"])
    rows = {v["name"]: v for v in live["variants"]}
    for name in ("control", "treatment"):
        assert rows[name]["mean"] == pytest.approx(means[name], rel=1e-12)
    expected = stats.ttest_ind(treatment_values, control_values, equal_var=False)
    assert abs(rows["treatment"]["p_value"] - expected.pvalue) <= 1e-12
    assert {
        v["name"]: (v["conversion_count"], v["conversion_rate"])
        for v in live["variants"]
    } == {"control": (3, 0.3), "treatment": (4, 0.4)}


@pytest.mark.regression
def test_the_sample_size_and_daily_series_of_a_mean_metric_read_its_values(
    admin_client, mean_experiment
):
    """The sample-size plan of a metric analysed as a mean is for its mean
    per assigned user, from the control's mean and standard deviation over
    every assigned user (20 and 35.5 among 10 users; for a count, 1, 1 and
    1), and the last points of its daily series are the means ``/results``
    reports.  The daily ``conversions`` still count the users who sent its
    event, 3 and 4."""
    experiment = mean_experiment
    body = _results(admin_client, experiment)
    metric = body["metrics"][0]
    means = {v["variant_name"]: v["mean"] for v in metric["variants"]}
    control_values, _ = PER_USER[metric["metric_type"]]

    plan = admin_client.get(f"/api/v1/results/{experiment.id}/sample-size")
    assert plan.status_code == 200, plan.text
    plan = plan.json()
    assert plan["analysed_as"] == "mean"
    assert (plan["baseline_users"], plan["baseline_rate"]) == (USERS, None)
    assert plan["baseline_mean"] == pytest.approx(control_values.mean(), rel=1e-12)
    assert plan["baseline_std_dev"] == pytest.approx(
        control_values.std(ddof=1), rel=1e-12
    )
    assert plan["baseline_mean"] == pytest.approx(means["control"], rel=1e-12)

    daily = admin_client.get(f"/api/v1/results/{experiment.id}/daily")
    assert daily.status_code == 200, daily.text
    daily = daily.json()
    assert daily["analysis"] == "mean"
    last = {s["variant_name"]: s["cumulative"][-1]["mean"] for s in daily["series"]}
    assert last == pytest.approx(means, rel=1e-12)
    buyers = {
        series["variant_name"]: sum(point["conversions"] for point in series["values"])
        for series in daily["series"]
    }
    assert buyers == {"control": 3, "treatment": 4}


@pytest.mark.regression
def test_the_sequential_analysis_of_a_mean_metric_compares_its_means(
    admin_client, db_session, mean_experiment
):
    """The sequential analysis of a metric analysed as a mean compares its
    mean per assigned user, as the metric's own row does: the middle of its
    confidence sequence is the treatment's mean minus the control's, on every
    assigned user, and it is not the analysis the same experiment gets with
    the metric as a conversion (the share of buyers)."""
    experiment = mean_experiment
    body = _results(admin_client, experiment)
    metric = body["metrics"][0]
    means = {v["variant_name"]: v["mean"] for v in metric["variants"]}
    sequential = body["sequential_testing"]
    assert sequential is not None
    cs = sequential["confidence_sequence"]
    assert (cs["lower"] + cs["upper"]) / 2 == pytest.approx(
        means["treatment"] - means["control"], rel=1e-9
    )
    assert cs["sample_size"] == 20
    assert sequential["analysis"] == "mean"
    assert sequential["metric_id"] == metric["metric_id"]
    route = admin_client.get(f"/api/v1/results/{experiment.id}/sequential")
    assert route.status_code == 200, route.text
    assert route.json()["confidence_sequence"] == cs

    db_session.query(Metric).filter(Metric.experiment_id == experiment.id).update(
        {"metric_type": MetricType.CONVERSION}, synchronize_session=False
    )
    db_session.commit()
    as_conversion = _results(admin_client, experiment)
    assert as_conversion["metrics"][0]["analysis"] == "proportion"
    assert as_conversion["sequential_testing"]["analysis"] == "proportion"
    assert as_conversion["sequential_testing"]["confidence_sequence"] != cs


@pytest.mark.regression
def test_the_bayesian_analysis_of_a_mean_metric_compares_its_means(
    admin_client, db_session, mean_experiment
):
    """The Bayesian analysis of a metric analysed as a mean compares its mean
    per assigned user, as the metric's own row does: each posterior is a
    Student-t centred on the variant's mean on every assigned user, and the
    stored prior is not read.  The same experiment with the metric as a conversion gets a Beta
    over the share of buyers: a Beta(1, 1) prior updated with 3 of 10 and 4
    of 10."""
    experiment = mean_experiment
    body = _results(admin_client, experiment)
    metric = body["metrics"][0]
    means = {v["variant_name"]: v["mean"] for v in metric["variants"]}
    bayesian = body["bayesian_results"]
    assert bayesian["analysis"] == "mean"
    assert bayesian["metric_id"] == metric["metric_id"]
    posteriors = {v["variant_key"]: v["posterior"] for v in bayesian["variant_results"]}
    assert set(posteriors) == set(means) == {"control", "treatment"}
    for name, posterior in posteriors.items():
        assert posterior["mean"] == pytest.approx(means[name], rel=1e-9)
        assert posterior["family"] == "student_t"
        assert (posterior["alpha"], posterior["beta"]) == (None, None)
    route = admin_client.get(f"/api/v1/results/{experiment.id}/bayesian")
    assert route.status_code == 200, route.text
    assert [v["posterior"] for v in route.json()["variant_results"]] == [
        v["posterior"] for v in bayesian["variant_results"]
    ]

    db_session.query(Metric).filter(Metric.experiment_id == experiment.id).update(
        {"metric_type": MetricType.CONVERSION}, synchronize_session=False
    )
    db_session.commit()
    as_conversion = _results(admin_client, experiment)["bayesian_results"]
    assert as_conversion["analysis"] == "proportion"
    shares = {
        v["variant_key"]: v["posterior"] for v in as_conversion["variant_results"]
    }
    assert (shares["control"]["alpha"], shares["control"]["beta"]) == (4, 8)
    assert (shares["treatment"]["alpha"], shares["treatment"]["beta"]) == (5, 7)
    assert shares["control"]["family"] == "beta"


#: Values that add nothing to their user's total; the user still bought.
NOT_COUNTED = [math.nan, math.inf, -math.inf, 1e308, math.nextafter(1e12, math.inf)]


def _stored_by_sql(db_session, exp, arm, i, value):
    """A purchase as ``/track`` stored it, tagged with the user's variant,
    written by SQL: the tracking routes refuse these values now (#1630), and
    events stored before that still hold them."""
    db_session.execute(
        Event.__table__.insert().values(
            id=uuid.uuid4(),
            event_type="purchase",
            event_name="purchase",
            user_id=_user(exp, arm, i),
            experiment_id=exp.id,
            variant_id=_variant_ids(exp)[arm],
            value=value,
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc).replace(tzinfo=None),
        )
    )
    db_session.commit()


def _seed_unusual_values(admin_client, db_session, exp):
    for i, value in enumerate(NOT_COUNTED):
        _stored_by_sql(db_session, exp, "control", i, value)
    # The bound itself counts.
    _track(admin_client, exp, _user(exp, "treatment", 0), 1e12)
    _track(admin_client, exp, _user(exp, "treatment", 1), 10.0)
    _track(admin_client, exp, _user(exp, "treatment", 1), None)


@pytest.fixture
def unusual_values(admin_client, db_session, make_experiment):
    exp = _make(db_session, make_experiment, len(NOT_COUNTED) + 1)
    _seed_unusual_values(admin_client, db_session, exp)
    yield exp
    _cleanup(db_session, exp)


@pytest.fixture
def unusual_values_winsorized(admin_client, db_session, make_experiment):
    """The same experiment, whose stored config asks for winsorization."""
    exp = _make(
        db_session,
        make_experiment,
        len(NOT_COUNTED) + 1,
        variance_reduction_config={
            "method": "winsorization",
            "winsorization_percentile": 50,
        },
    )
    _seed_unusual_values(admin_client, db_session, exp)
    yield exp
    _cleanup(db_session, exp)


@pytest.mark.regression
def test_winsorization_below_every_buyer_caps_nothing_and_says_why(
    admin_client, unusual_values_winsorized
):
    """``winsorization`` at percentile 50 (#1735): 10 of the 12 users have no
    counted value, so the cap is 0, below both of the treatment's buyers
    (10^12 and 10).  Capping would set them both to one value, so nothing is
    capped, the numbers are the ones the unconfigured experiment gets, 10^12
    included, and ``winsorization`` says why.  (It capped nothing before
    either, and said nothing: ``test_winsorization_of_a_mean.py`` and
    ``test_winsorized_mean_every_view.py`` hold what it caps.)
    """
    exp = unusual_values_winsorized
    assert exp.variance_reduction_config["method"] == "winsorization"

    metric, control, treatment = _arms(_results(admin_client, exp))
    users = len(NOT_COUNTED) + 1
    ids = {str(v.id): v.name for v in exp.variants}
    assert metric["winsorization"]["applied"] is False
    assert metric["winsorization"]["reason"] == "cap_below_every_positive_value"
    assert (metric["winsorization"]["percentile"], metric["winsorization"]["cap"]) == (
        50.0,
        0.0,
    )
    assert {
        ids[v["variant_id"]]: (v["users_with_value"], v["clipped_users"])
        for v in metric["winsorization"]["variants"]
    } == {"control": (0, 0), "treatment": (2, 0)}
    assert metric["analysis"] == "mean"
    assert control["conversions"] == len(NOT_COUNTED)
    assert control["mean"] == 0.0
    assert treatment["conversions"] == 2
    assert treatment["mean"] == pytest.approx((1e12 + 10.0) / users, rel=1e-12)
    y = np.array([1e12, 10.0] + [0.0] * (users - 2))
    assert treatment["std_dev"] == pytest.approx(np.std(y, ddof=1), rel=1e-9)
    assert treatment["p_value"] == _permutation_p(metric, np.zeros(users), y)


def test_values_that_are_not_finite_or_too_large_add_nothing(
    admin_client, db_session, unusual_values
):
    exp = unusual_values
    stored = sorted(
        repr(value)
        for (value,) in db_session.query(Event.value).filter(
            Event.experiment_id == exp.id, Event.user_id.like("%-control-%")
        )
    )
    # The values as stored (by SQL, as events stored before #1630 hold them):
    # this is what the analysis reads.
    assert stored == sorted(repr(v) for v in NOT_COUNTED)

    metric, control, treatment = _arms(_results(admin_client, exp))
    users = len(NOT_COUNTED) + 1
    assert metric["analysis"] == "mean"
    # Each of those buyers counts as a buyer and adds 0.
    assert control["conversions"] == len(NOT_COUNTED)
    assert control["mean"] == 0.0
    assert control["std_dev"] == 0.0
    assert treatment["conversions"] == 2
    assert treatment["mean"] == pytest.approx((1e12 + 10.0) / users, rel=1e-12)
    assert treatment["statistical_test_used"] == "permutation_t_test"
    assert treatment["relative_improvement_pct"] is None
    y = np.array([1e12, 10.0] + [0.0] * (users - 2))
    assert treatment["p_value"] == _permutation_p(metric, np.zeros(users), y)

    export = admin_client.get("/api/v1/export/variants", params={"format": "json"})
    assert export.status_code == 200, export.text


@pytest.fixture
def refund(admin_client, db_session, make_experiment):
    exp = _make(db_session, make_experiment, 4)
    # A buyer who pays 30 and is refunded 10, and a buyer of 5.
    _track(admin_client, exp, _user(exp, "control", 0), 30.0)
    _track(admin_client, exp, _user(exp, "control", 0), -10.0)
    _track(admin_client, exp, _user(exp, "control", 1), 5.0)
    _track(admin_client, exp, _user(exp, "treatment", 0), 12.0)
    yield exp
    _cleanup(db_session, exp)


def test_a_refund_is_subtracted_from_its_buyers_total(admin_client, refund):
    control_y = np.array([20.0, 5.0, 0.0, 0.0])
    treatment_y = np.array([12.0, 0.0, 0.0, 0.0])

    metric, control, treatment = _arms(_results(admin_client, refund))

    assert metric["analysis"] == "mean"
    # The refunded buyer is one buyer worth 30 - 10 = 20.
    assert control["conversions"] == 2
    assert control["mean"] == pytest.approx(6.25, rel=1e-12)
    assert control["std_dev"] == pytest.approx(np.std(control_y, ddof=1), rel=1e-9)
    assert treatment["p_value"] == _permutation_p(metric, control_y, treatment_y)
    assert treatment["absolute_difference"] == pytest.approx(3.0 - 6.25, rel=1e-12)
