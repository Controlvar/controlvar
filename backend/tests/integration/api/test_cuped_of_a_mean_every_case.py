"""CUPED of a revenue, count, duration or custom metric, through the app (#2214).

``GET /api/v1/results/{id}/cuped`` against PostgreSQL, beside
``GET /api/v1/results/{id}``:

* the shared dataset (``mean_metrics_harness.SHARE_IS_NOT_THE_MEAN``: means
  5.0 and 6.5 per user, the share of buyers 0.10 in both arms) as database
  rows, with each fifth user's history before assignment
  (``harness.history_of``).  Under ``none`` the difference is exactly 1.5 with
  ``/results``' users; under ``winsorization`` at p95 the rows are
  unadjusted on the capped values with ``/results``' object; under ``cuped``
  theta, the effect and both means are statsmodels' OLS, and with a covariate
  nobody has, theta is 0 and the effect 1.5.  Every number equals the one
  the in-memory harness gives for the same method.
* each arm's values, before they are centred, are those ``/results`` reads:
  for a metric with a conversion window (``metric_window_world``, in UTC and
  in Los Angeles), and for ids linked as one person, whose events are stored
  under the holder.

Rows created here are deleted in teardown: the shared test database is not
truncated between tests.
"""

from __future__ import annotations

import math
import uuid
from datetime import timedelta, timezone
from typing import Dict, Iterator

import numpy as np
import pandas as pd
import pytest
import statsmodels.formula.api as smf
from sqlalchemy import create_engine, text
from sqlalchemy import event as sa_event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from backend.app.api.v1.endpoints import results as results_module
from backend.app.main import app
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
from backend.app.services.analysis_service import AnalysisService
from backend.app.services.mean_arms import prepare_mean_arms
from backend.tests.integration import identity_alias_world
from backend.tests.integration import metric_window_world as mw
from backend.tests.integration.conftest import make_client_for_user
from backend.tests.unit.services import mean_metrics_harness as harness

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

ZONES = ("UTC", "America/Los_Angeles")


def _spy(monkeypatch) -> list:
    """The ``PreparedMeanArms`` each ``/cuped`` request reads, in order."""
    seen = []
    real = results_module.prepare_cuped_mean_arms

    def spy(*args, **kwargs):
        prepared = real(*args, **kwargs)
        seen.append(prepared)
        return prepared

    monkeypatch.setattr(results_module, "prepare_cuped_mean_arms", spy)
    return seen


def _by_arm(arms) -> Dict[str, tuple]:
    """Per variant id: its users, the total of its values, and the values."""
    return {
        str(variant.id): (n, math.fsum(values), sorted(values))
        for variant, n, _, values in arms
    }


def _headline(db, exp, metric) -> Dict[str, tuple]:
    """``_by_arm`` of the arms ``/results`` reads for ``metric``."""
    service = AnalysisService(db)
    counts = service.calculate_metric_results(exp, metric)["variant_results"]
    return _by_arm(prepare_mean_arms(service, exp, metric, counts).arms)


# ---------------------------------------------------------------------------
# The shared dataset as rows
# ---------------------------------------------------------------------------


@pytest.fixture
def dataset(db_session, make_experiment):
    """``SHARE_IS_NOT_THE_MEAN`` stored: its users assigned, each buyer's
    purchase an hour later tagged with their variant, and each fifth user's
    history (``harness.history_of``) a day before, untagged and received
    then.  A second metric, ``Signup``, has no events at all."""
    suffix = uuid.uuid4().hex[:8]
    exp = make_experiment(
        name=f"CUPED of a mean {suffix}",
        key=f"cuped-mean-{suffix}",
        status=ExperimentStatus.ACTIVE,
        experiment_type=ExperimentType.A_B,
        start_date=harness.FIRST_DAY.replace(tzinfo=None) - timedelta(days=1),
        confidence_level=0.95,
        correction_method="benjamini_hochberg",
    )
    variants = {
        harness.CONTROL_ID: Variant(
            experiment_id=exp.id, name="Control", is_control=True, traffic_allocation=50
        ),
        harness.TREATMENT_ID: Variant(
            experiment_id=exp.id,
            name="Treatment",
            is_control=False,
            traffic_allocation=50,
        ),
    }
    db_session.add_all(variants.values())
    db_session.add_all(
        [
            Metric(
                experiment_id=exp.id,
                name="Revenue per user",
                event_name=harness.EVENT,
                metric_type=MetricType.REVENUE,
                is_primary=True,
            ),
            Metric(
                experiment_id=exp.id,
                name="Signup",
                event_name="signup",
                metric_type=MetricType.CONVERSION,
                is_primary=False,
            ),
        ]
    )
    db_session.commit()
    rows = []
    for user in harness.SHARE_IS_NOT_THE_MEAN:
        user_id = f"{suffix}-{user.user_id}"
        variant = variants[user.variant_id]
        assigned = user.assigned_at.astimezone(timezone.utc).replace(tzinfo=None)
        rows.append(
            Assignment(
                experiment_id=exp.id,
                variant_id=variant.id,
                user_id=user_id,
                created_at=assigned,
            )
        )
        if user.value is not None:
            bought = assigned + timedelta(hours=1)
            rows.append(
                Event(
                    event_type=harness.EVENT,
                    event_name=harness.EVENT,
                    user_id=user_id,
                    experiment_id=exp.id,
                    variant_id=variant.id,
                    value=user.value,
                    created_at=bought.isoformat(),
                    updated_at=bought,
                )
            )
        history = harness.history_of(user)
        if history is not None:
            events, total = history
            before = assigned - timedelta(days=1)
            for k in range(events):
                value = total - 8.0 * (events - 1) if k == 0 else 8.0
                happened = before - timedelta(minutes=k)
                rows.append(
                    Event(
                        event_type=harness.EVENT,
                        event_name=harness.EVENT,
                        user_id=user_id,
                        value=value,
                        created_at=happened.isoformat(),
                        updated_at=happened,
                    )
                )
    db_session.add_all(rows)
    db_session.commit()
    db_session.refresh(exp)
    yield exp
    db_session.rollback()
    users = (
        db_session.query(Assignment.user_id)
        .filter(Assignment.experiment_id == exp.id)
        .subquery()
    )
    db_session.query(Event).filter(Event.user_id.in_(users)).delete(
        synchronize_session=False
    )
    for model in (AnalysisSnapshot, Assignment):
        db_session.query(model).filter(model.experiment_id == exp.id).delete(
            synchronize_session=False
        )
    db_session.commit()


def _store(db_session, exp, **config):
    exp.variance_reduction_config = config
    db_session.commit()


def _cuped(client, exp) -> dict:
    response = client.get(f"/api/v1/results/{exp.id}/cuped")
    assert response.status_code == 200, response.text
    return response.json()


def _revenue(body) -> dict:
    (row,) = [r for r in body["metrics"] if r["metric_name"] == "Revenue per user"]
    return row


def _headline_metric(client, exp) -> dict:
    response = client.get(f"/api/v1/results/{exp.id}", params={"use_cache": "false"})
    assert response.status_code == 200, response.text
    (metric,) = [
        m for m in response.json()["metrics"] if m["metric_name"] == "Revenue per user"
    ]
    return metric


#: The keys of a row that are numbers.
NUMBERS = (
    "control_sample_size",
    "treatment_sample_size",
    "adjusted_control_mean",
    "adjusted_treatment_mean",
    "adjusted_effect",
    "adjusted_se",
    "adjusted_p_value",
    "adjusted_ci_lower",
    "adjusted_ci_upper",
    "unadjusted_effect",
    "unadjusted_se",
    "variance_reduction_pct",
    "theta",
    "covariate_coverage_pct",
)


def _same_numbers(row: dict, other: dict) -> None:
    for key in NUMBERS:
        if other[key] is None:
            assert row[key] is None, key
        else:
            assert row[key] == pytest.approx(other[key], rel=1e-12, abs=1e-15), key


@pytest.mark.regression
def test_none_is_the_difference_in_means_with_the_results_users(
    admin_client, db_session, dataset, monkeypatch
):
    _store(db_session, dataset, method="none")

    row = _revenue(_cuped(admin_client, dataset))
    headline = _headline_metric(admin_client, dataset)

    sizes = {v["variant_name"]: v["sample_size"] for v in headline["variants"]}
    assert (row["control_sample_size"], row["treatment_sample_size"]) == (
        sizes["Control"],
        sizes["Treatment"],
    )
    assert (row["adjusted_control_mean"], row["adjusted_treatment_mean"]) == (5.0, 6.5)
    assert row["adjusted_effect"] == row["unadjusted_effect"] == 1.5
    assert (row["theta"], row["variance_reduction_pct"]) == (0.0, 0.0)
    assert (row["analysis"], row["winsorization"]) == ("mean", None)
    _same_numbers(row, harness.run_cuped("none", monkeypatch)["metrics"][0])


@pytest.mark.regression
def test_winsorization_is_unadjusted_on_the_values_results_caps(
    admin_client, db_session, dataset, monkeypatch
):
    _store(db_session, dataset, method="winsorization", winsorization_percentile=95.0)

    row = _revenue(_cuped(admin_client, dataset))
    headline = _headline_metric(admin_client, dataset)

    assert row["winsorization"] == headline["winsorization"]
    assert row["winsorization"]["cap"] == pytest.approx(52.4, rel=1e-12)
    assert [v["clipped_users"] for v in row["winsorization"]["variants"]] == [100, 100]
    means = {v["variant_name"]: v["mean"] for v in headline["variants"]}
    assert row["adjusted_control_mean"] == pytest.approx(means["Control"], rel=1e-12)
    assert row["adjusted_treatment_mean"] == pytest.approx(
        means["Treatment"], rel=1e-12
    )
    assert row["adjusted_control_mean"] == pytest.approx(4.62, rel=1e-12)
    assert row["adjusted_treatment_mean"] == pytest.approx(5.22, rel=1e-12)
    assert (row["theta"], row["method"]) == (0.0, "winsorization")
    (signup,) = [
        r
        for r in _cuped(admin_client, dataset)["metrics"]
        if r["metric_name"] == "Signup"
    ]
    assert signup["unavailable_reason"] == "winsorization_needs_mean_metric"
    assert signup["winsorization"] is None
    _same_numbers(row, harness.run_cuped("winsorization", monkeypatch)["metrics"][0])


@pytest.mark.regression
def test_cuped_with_no_history_leaves_the_difference_as_it_is(
    admin_client, db_session, dataset
):
    """The covariate is ``Signup``, which nobody sent: theta 0, no variance
    removed, no coverage, the difference 1.5."""
    signup = next(m for m in dataset.metric_definitions if m.name == "Signup")
    _store(db_session, dataset, method="cuped", covariate_metric_id=str(signup.id))

    row = _revenue(_cuped(admin_client, dataset))

    assert (row["theta"], row["variance_reduction_pct"]) == (0.0, 0.0)
    assert row["covariate_coverage_pct"] == 0.0
    assert row["adjusted_effect"] == pytest.approx(1.5, rel=1e-12)
    assert row["covariate_event_name"] == "signup"


@pytest.mark.regression
def test_cuped_is_ols_on_each_users_history(
    admin_client, db_session, dataset, monkeypatch
):
    """Each fifth user's history, worth 8 per event plus 12 or 6 for a buyer:
    theta, the effect and both means are statsmodels' ``y ~ C(arm) + x``."""
    _store(db_session, dataset, method="cuped")

    row = _revenue(_cuped(admin_client, dataset))

    frame = pd.DataFrame(
        {
            "y": [u.value or 0.0 for u in harness.SHARE_IS_NOT_THE_MEAN],
            "x": [
                (harness.history_of(u) or (0, 0.0))[1]
                for u in harness.SHARE_IS_NOT_THE_MEAN
            ],
            "arm": [
                "control" if u.variant_id == harness.CONTROL_ID else "treatment"
                for u in harness.SHARE_IS_NOT_THE_MEAN
            ],
        }
    )
    fit = smf.ols("y ~ C(arm, Treatment('control')) + x", data=frame).fit()
    term = "C(arm, Treatment('control'))[T.treatment]"
    control_mean = fit.params["Intercept"] + fit.params["x"] * frame["x"].mean()
    assert row["theta"] == pytest.approx(fit.params["x"], rel=1e-9)
    assert row["adjusted_effect"] == pytest.approx(fit.params[term], rel=1e-9)
    assert row["adjusted_control_mean"] == pytest.approx(control_mean, rel=1e-9)
    assert row["adjusted_treatment_mean"] == pytest.approx(
        control_mean + fit.params[term], rel=1e-9
    )
    assert row["covariate_coverage_pct"] == 20.0
    assert row["variance_reduction_pct"] > 50.0
    _same_numbers(row, harness.run_cuped("cuped", monkeypatch)["metrics"][0])
    assert np.isclose(row["adjusted_effect"], 1.5)


# ---------------------------------------------------------------------------
# Each arm's values are the ones /results reads
# ---------------------------------------------------------------------------


@pytest.fixture(params=ZONES)
def zoned(request, db_session) -> Iterator[Session]:
    """A session whose connections run in ``TimeZone`` = the parameter."""
    engine = create_engine(
        db_session.get_bind().url,
        poolclass=NullPool,
        connect_args={"options": f"-c TimeZone={request.param}"},
    )

    @sa_event.listens_for(engine, "connect")
    def _schema(dbapi_conn, _record):
        cursor = dbapi_conn.cursor()
        cursor.execute("SET search_path TO test_experimentation")
        cursor.close()

    session = sessionmaker(
        bind=engine, autocommit=False, autoflush=False, expire_on_commit=False
    )()
    assert session.execute(text("SHOW TimeZone")).scalar() == request.param
    try:
        yield session
    finally:
        session.rollback()
        session.close()
        engine.dispose()


@pytest.fixture
def client(zoned, admin_user):
    """The admin's client, its requests on ``zoned``'s engine."""
    yield make_client_for_user(zoned, admin_user)
    app.dependency_overrides.clear()


@pytest.fixture
def worlds(zoned) -> Iterator[list]:
    made: list = []
    yield made
    mw.remove(zoned, [w.experiment.id for w in made])


@pytest.mark.regression
def test_a_windowed_metric_is_read_inside_its_window(
    zoned, client, admin_user, worlds, monkeypatch
):
    """``metric_window_world``'s rows with a 24-hour revenue primary: the
    means are 70 / 12 and 40 / 11, and each arm's users and total are what
    ``/results`` reads, the values outside the window left out."""
    world = mw.build(zoned, admin_user.id, metrics=[mw.REVENUE_IN_A_DAY])
    worlds.append(world)
    exp = world.experiment
    seen = _spy(monkeypatch)

    (row,) = _cuped(client, exp)["metrics"]

    assert row["adjusted_control_mean"] == pytest.approx(
        mw.REVENUE_MEANS["control"], rel=1e-12
    )
    assert row["adjusted_treatment_mean"] == pytest.approx(
        mw.REVENUE_MEANS["treatment"], rel=1e-12
    )
    (prepared,) = seen
    assert _by_arm(prepared.arms) == _headline(zoned, exp, exp.metric_definitions[0])
    assert {n for n, _, _ in _by_arm(prepared.arms).values()} == {12, 11}


@pytest.mark.regression
def test_linked_ids_are_read_under_their_holder(
    zoned, client, admin_user, worlds, monkeypatch
):
    """a (control, assigned at S) and b (treatment, at S + 20 h) are linked;
    b's purchase, sent after the link, is stored under a, the holder, tagged
    with the control.  CUPED reads it as a's value, as ``/results`` does."""
    world = mw.build(
        zoned,
        admin_user.id,
        rows=(),
        metrics=[
            mw.metric(
                "Order value",
                hours=None,
                metric_type=MetricType.REVENUE,
                is_primary=True,
            )
        ],
    )
    worlds.append(world)
    exp = world.experiment
    suffix = uuid.uuid4().hex[:8]
    first, second, third = (f"cm-link-{suffix}-{n}" for n in "abc")
    for user_id, variant, at in (
        (first, world.control, mw.S),
        (second, world.treatment, mw.S + 20 * mw.HOUR),
        (third, world.control, mw.S),
    ):
        zoned.add(
            Assignment(
                experiment_id=exp.id,
                variant_id=variant.id,
                user_id=user_id,
                created_at=at,
                updated_at=at,
            )
        )
    zoned.commit()
    ids = identity_alias_world.World(zoned, None)
    try:
        assert ids.link(first, second)
        for user_id, value in ((second, 25.0), (third, 10.0)):
            response = client.post(
                "/api/v1/tracking/track",
                json={
                    "event_type": "purchase",
                    "event_name": "purchase",
                    "user_id": user_id,
                    "experiment_key": exp.key,
                    "value": value,
                },
            )
            assert response.status_code == 200, response.text
        seen = _spy(monkeypatch)

        _cuped(client, exp)

        (prepared,) = seen
        arms = _by_arm(prepared.arms)
        stored = ids.events(exp, [first, second, third], "purchase")
        assert sorted((e.user_id, str(e.variant_id), e.value) for e in stored) == [
            (first, str(world.control.id), 25.0),
            (third, str(world.control.id), 10.0),
        ]
        assert arms == _headline(zoned, exp, exp.metric_definitions[0])
        assert arms[str(world.control.id)] == (2, 35.0, [10.0, 25.0])
        assert arms[str(world.treatment.id)] == (1, 0.0, [])
    finally:
        ids.close()
