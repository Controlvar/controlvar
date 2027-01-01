"""Every route that takes a metric, on each kind a database can hold (#2599):
the sweep's route half.

Each stored type is a proportion (``conversion``) or a mean (``revenue``,
``count``, ``duration``, ``custom``), and every route answers it in that
kind's unit: ``analysis`` names the kind, and the control's number is the
share of users who converted or the mean per assigned user of the dataset
below. The routes were found by following what calls the dispatch
(``metric_kinds.analysed_as_mean`` and ``metric_events``) up to each router:
the results and its breakdown, the daily series, the sample size, the
sequential, CUPED, Bayesian and segment views, the experiment routes the MCP
server and the dashboard call (results, daily, segmented), the export (the
variant rows and the experiment report), the interaction pair, the guardrail
pass and the live stream.

A retention metric, a ratio and a funnel (#2599) are stored as this version
stores them: the per-metric routes and the export compute them, the sequential
and Bayesian views read a ratio lead with its own statistics, and every other
route refuses them. A kind no database holds yet (a type in no kind) is
reached by reading one stored metric's type as that name
(``metric_kinds.stored_type_name``): each route then answers 422 with
``unavailable_reason`` ``metric_kind_not_analysed``, or its own refusal (the
interaction pair's ``not_a_proportion_metric``, the guardrail's
``check_failed``, the export's rows with no results, the stream's error
snapshot); never a 500, and never the accessor's ``MultiEventMetricRead``.

A retention metric, a lost definition and a conversion metric whose lookback
has no end (the experiment paused, or archived without an end date:
``metric_window_not_computed``, which the interaction pair answers in its row
and the decision, with criteria or without, answers ``INCONCLUSIVE``) are
stored for real. The route list is the app's: every route under the results,
export and interaction prefixes is swept or named in ``NOT_SWEPT``.

The site half is ``backend/tests/unit/services/test_metric_kind_sweep.py``;
the visual goal check, the balanced groups' overall estimate and the bandit's
lead are pure or need a setting of their own, and are run there only.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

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
from backend.app.models.guardrail import Guardrail
from backend.app.models.segment import Segment, SegmentMember, SegmentStatus
from backend.app.services import experiment_guardrails
from backend.app.services import metric_definition as md
from backend.app.services import metric_kinds as mk
from backend.app.services.guardrail_check import (
    BREACHED,
    CHECK_FAILED,
    MIN_USERS_MIN,
    NOT_MEASURED,
    TOO_FEW_USERS,
)
from backend.app.services.results_streaming_service import ResultsStreamingService

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

USERS = 8
#: (arm, user index, value or None), one event each.
PURCHASES = [
    ("control", 0, 10.0),
    ("control", 1, 20.0),
    ("control", 1, 5.0),
    ("treatment", 0, 30.0),
    ("treatment", 1, 40.0),
    ("treatment", 2, None),
]
#: The control's number in each stored type's unit: its share of converting
#: users, or its mean per assigned user (a count's is its events per user).
CONTROL = {
    "conversion": 2 / USERS,
    "revenue": 35.0 / USERS,
    "count": 3 / USERS,
    "duration": 35.0 / USERS,
    "custom": 35.0 / USERS,
}
KIND = {t: ("proportion" if t == "conversion" else "mean") for t in CONTROL}
#: Kinds no row of this version holds (a later version's, or none): read as
#: the name. A retention metric, a ratio, a funnel and a lost definition are
#: stored for real
#: (``test_every_route_answers_or_refuses_a_stored_retention_metric``,
#: ``test_every_route_answers_or_refuses_a_stored_ratio_metric``,
#: ``test_every_route_answers_or_refuses_a_stored_funnel_metric``,
#: ``test_every_route_answers_a_lost_definition_with_its_reason``).
REFUSED = ("mystery",)
#: The routes that answer every metric of an experiment in one document: a
#: metric they cannot analyse answers its own entry, the rest are answered
#: (#2599, per metric). Every other route answers for one metric, or compares
#: a mean or a proportion, and refuses with 422.
PER_METRIC = ("results", "experiment results (MCP)")


class _SharedSession:
    """The test session, handed to the streaming service; close() is a no-op."""

    def __init__(self, session):
        self._session = session

    def __getattr__(self, name):
        return getattr(self._session, name)

    def close(self):
        pass


def _make(db_session, make_experiment, metric_type):
    suffix = uuid.uuid4().hex[:8]
    exp = make_experiment(
        name=f"Kind sweep {suffix}",
        key=f"kind-sweep-{suffix}",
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
                name="Purchases",
                event_name="purchase",
                metric_type=MetricType(metric_type),
                is_primary=True,
                minimum_sample_size=5,
            ),
        ]
    )
    db_session.commit()
    db_session.refresh(exp)
    return exp


def _assign_and_buy(db_session, exp, prefix):
    """The same users in every experiment of a world (``prefix``)."""
    variants = {v.name: v for v in exp.variants}
    db_session.add_all(
        Assignment(
            experiment_id=exp.id,
            variant_id=variant.id,
            user_id=f"{prefix}-{name}-{i}",
        )
        for name, variant in variants.items()
        for i in range(USERS)
    )
    at = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    db_session.add_all(
        Event(
            event_type="purchase",
            event_name="purchase",
            user_id=f"{prefix}-{arm}-{i}",
            experiment_id=exp.id,
            variant_id=variants[arm].id,
            value=value,
            created_at=at,
            event_metadata={"platform": "web"},
        )
        for arm, i, value in PURCHASES
    )
    db_session.commit()


def _build(db_session, make_experiment, admin_user, metric_type):
    """An experiment whose one metric is of ``metric_type``, its pair (the
    same users, a conversion metric), an ID-list segment of every user and an
    alerting guardrail on the metric. The guardrail's ``min_users`` is the
    lowest the check accepts, more than an arm has, so a measured check stops
    at ``too_few_users`` with the control's mean read."""
    prefix = f"mks-{uuid.uuid4().hex[:8]}"
    exp = _make(db_session, make_experiment, metric_type)
    _assign_and_buy(db_session, exp, prefix)
    pair = _make(db_session, make_experiment, "conversion")
    _assign_and_buy(db_session, pair, prefix)
    segment = Segment(
        name=f"kind sweep {prefix}",
        kind="id_list",
        status=SegmentStatus.ACTIVE,
        owner_id=admin_user.id,
    )
    db_session.add(segment)
    db_session.flush()
    db_session.add_all(
        SegmentMember(segment_id=segment.id, member_id=f"{prefix}-{arm}-{i}")
        for arm in ("control", "treatment")
        for i in range(USERS)
    )
    db_session.add(
        Guardrail(
            metric_id=exp.metric_definitions[0].id,
            max_harm_percent=50.0,
            action="alert",
            min_users=MIN_USERS_MIN,
        )
    )
    db_session.commit()
    return exp, pair, segment.id


def _cleanup(db_session, experiments, segment_id):
    db_session.rollback()
    for exp in experiments:
        for model in (AnalysisSnapshot, Event, Assignment):
            db_session.query(model).filter(model.experiment_id == exp.id).delete(
                synchronize_session=False
            )
        db_session.query(Guardrail).filter(
            Guardrail.metric_id.in_([m.id for m in exp.metric_definitions])
        ).delete(synchronize_session=False)
    db_session.query(SegmentMember).filter(
        SegmentMember.segment_id == segment_id
    ).delete(synchronize_session=False)
    db_session.query(Segment).filter(Segment.id == segment_id).delete(
        synchronize_session=False
    )
    db_session.commit()


@pytest.fixture(params=list(CONTROL))
def world(request, db_session, make_experiment, admin_user):
    exp, pair, segment_id = _build(
        db_session, make_experiment, admin_user, request.param
    )
    yield request.param, exp, pair, segment_id
    _cleanup(db_session, [exp, pair], segment_id)


@pytest.fixture
def conversion_world(db_session, make_experiment, admin_user):
    exp, pair, segment_id = _build(
        db_session, make_experiment, admin_user, "conversion"
    )
    yield exp, pair, segment_id
    _cleanup(db_session, [exp, pair], segment_id)


def _routes(exp, pair, segment_id):
    """``name -> (path, params)`` of every route that takes the metric."""
    results, experiment = f"/api/v1/results/{exp.id}", f"/api/v1/experiments/{exp.id}"
    fresh = {"use_cache": "false"}
    # The export reads every experiment created since: those of this world.
    since = (exp.created_at - timedelta(seconds=1)).isoformat()
    return {
        "results": (results, fresh),
        "breakdown": (results, {**fresh, "breakdown": "platform"}),
        "daily": (f"{results}/daily", {}),
        "sample size": (f"{results}/sample-size", {}),
        "sequential": (f"{results}/sequential", {}),
        "cuped": (f"{results}/cuped", {}),
        "bayesian": (f"{results}/bayesian", {}),
        "segment": (f"{results}/segments/{segment_id}", {}),
        "experiment results (MCP)": (f"{experiment}/results", {}),
        "experiment daily": (f"{experiment}/daily-results", {}),
        "experiment segmented": (f"{experiment}/segmented-results/platform", {}),
        "export variants": (
            "/api/v1/export/variants",
            {"format": "json", "start_date": since},
        ),
        "export report": (f"/api/v1/export/reports/experiments/{exp.id}", {}),
        "interaction pair": (f"/api/v1/interactions/{exp.id}/{pair.id}", {}),
    }


#: The method and path of each swept route, by its name in ``_routes``.
SWEPT = {
    "results": ("GET", "/api/v1/results/{experiment_id}"),
    "breakdown": ("GET", "/api/v1/results/{experiment_id}"),
    "daily": ("GET", "/api/v1/results/{experiment_id}/daily"),
    "sample size": ("GET", "/api/v1/results/{experiment_id}/sample-size"),
    "sequential": ("GET", "/api/v1/results/{experiment_id}/sequential"),
    "cuped": ("GET", "/api/v1/results/{experiment_id}/cuped"),
    "bayesian": ("GET", "/api/v1/results/{experiment_id}/bayesian"),
    "segment": ("GET", "/api/v1/results/{experiment_id}/segments/{segment_id}"),
    "experiment results (MCP)": ("GET", "/api/v1/experiments/{experiment_id}/results"),
    "experiment daily": ("GET", "/api/v1/experiments/{experiment_id}/daily-results"),
    "experiment segmented": (
        "GET",
        "/api/v1/experiments/{experiment_id}/segmented-results/{segment_by}",
    ),
    "export variants": ("GET", "/api/v1/export/variants"),
    "export report": ("GET", "/api/v1/export/reports/experiments/{experiment_id}"),
    "interaction pair": ("GET", "/api/v1/interactions/{exp_a_id}/{exp_b_id}"),
}
#: Every other route under the results, export and interaction prefixes and
#: the experiment routes the MCP server and the dashboard read results from,
#: with why the sweep does not run it. A new route there fails
#: ``test_every_route_under_the_results_prefixes_is_swept_or_named`` until it
#: is swept or named here (#2599 fix round 1).
NOT_SWEPT = {
    ("POST", "/api/v1/experiments/{experiment_id}/decision"): (
        "records a decision from the results route's answer, which is swept"
    ),
    ("GET", "/api/v1/export/experiments"): (
        "the export's batched results (results_many), as export variants"
    ),
    ("GET", "/api/v1/export/reports/overview"): (
        "the export's batched results (results_many), as export variants"
    ),
    ("GET", "/api/v1/export/feature-flags"): "feature flags: takes no metric",
    ("GET", "/api/v1/export/flags"): "feature flags: takes no metric",
    ("GET", "/api/v1/interactions/scan"): "the overlap of users: takes no metric",
    ("GET", "/api/v1/results/{experiment_id}/balanced-groups"): (
        "its overall estimate is run in the unit sweep (test_metric_kind_sweep.py)"
    ),
    ("POST", "/api/v1/results/{experiment_id}/fdr-correction"): (
        "corrects the p-values its request sends: takes no metric"
    ),
    ("POST", "/api/v1/results/{experiment_id}/invalidate-cache"): (
        "clears the results cache: takes no metric"
    ),
}
#: The paths the two lists above must cover between them.
SWEPT_PREFIXES = re.compile(
    r"^/api/v1/(results/|export/|interactions/|experiments/\{[a-z_]+\}/"
    r"(results|daily-results|segmented-results/\{[a-z_]+\}|decision)$)"
)


@pytest.mark.regression
def test_every_route_under_the_results_prefixes_is_swept_or_named():
    """The sweep's route list is the app's: each swept name's request is
    its route's path, and every route the app serves under the results,
    export and interaction prefixes (and the experiment routes that read
    results) is swept or named in ``NOT_SWEPT`` with its reason."""
    from backend.app.main import app

    exp = SimpleNamespace(id="E", created_at=datetime.now(timezone.utc))
    routes = _routes(exp, SimpleNamespace(id="P"), "S")
    assert set(routes) == set(SWEPT), sorted(set(routes) ^ set(SWEPT))
    ids = {
        "experiment_id": "E",
        "segment_id": "S",
        "segment_by": "platform",
        "exp_a_id": "E",
        "exp_b_id": "P",
    }
    for name, (path, _params) in routes.items():
        assert path == SWEPT[name][1].format(**ids), name
    served = {
        (method.upper(), path)
        for path, operations in app.openapi()["paths"].items()
        if SWEPT_PREFIXES.search(path)
        for method in operations
        if method in ("get", "post", "put", "patch", "delete")
    }
    named = set(SWEPT.values()) | set(NOT_SWEPT)
    assert served == named, (
        f"served but neither swept nor named: {sorted(served - named)}; "
        f"named but not served: {sorted(named - served)}"
    )


def _own_rows(body, exp):
    return [r for r in body["interaction_results"] if r["experiment_id"] == str(exp.id)]


def _control(variants):
    return next(v for v in variants if v["is_control"])


def _check_unit(name, body, exp, metric_type):
    """The route's answer is in the kind's unit, where it carries one."""
    kind = KIND[metric_type]
    number = CONTROL[metric_type]
    if name in ("results", "experiment results (MCP)", "segment", "breakdown"):
        metric = body["metrics"][0]
        assert metric["analysis"] == kind, name
        control = _control(metric["variants"])
        assert control["mean"] == pytest.approx(number, rel=1e-12), name
        if name == "breakdown":
            assert body["breakdown"]["analysis"] == kind
    elif name == "bayesian":
        # A proportion's posterior is a beta over the share of users; a
        # mean's is centred on the mean per assigned user.
        assert body["analysis"] == kind
        posterior = body["variant_results"][0]["posterior"]
        assert body["variant_results"][0]["variant_key"] == "control"
        if kind == "proportion":
            assert posterior["family"] == "beta", posterior
        else:
            assert posterior["family"] != "beta", posterior
            assert posterior["mean"] == pytest.approx(number, rel=1e-12)
    elif name == "experiment daily":
        assert body and all(day["metrics"][0]["analysis"] == kind for day in body)
        days = [_control(day["metrics"][0]["variants"]) for day in body]
        if kind == "proportion":
            # Users whose first conversion falls on each day, in percent of
            # that day's assignments: the days add up to the converting users.
            assert sum(d["conversions"] for d in days) == round(number * USERS)
            assert all("cumulative_mean" not in d for d in days), days
        else:
            assert days[-1]["cumulative_mean"] == pytest.approx(number, rel=1e-12)
    elif name == "experiment segmented":
        metrics = [s["metrics"][0] for s in body["segments"]]
        controls = [_control(m["variants"]) for m in metrics]
        assert sum(c["sample_size"] for c in controls) == USERS, controls
        if kind == "proportion":
            assert all("mean" not in c for c in controls), controls
            assert sum(c["conversions"] for c in controls) == round(number * USERS)
        else:
            assert all(m["analysis"] == kind for m in metrics), metrics
            total = sum(c["mean"] * c["sample_size"] for c in controls)
            assert total == pytest.approx(number * USERS, rel=1e-12)
    elif name == "export report":
        # A proportion's rate is the share of users; a mean has no rate.
        assert body["variants"] and all(
            r["conversions"] is not None for r in body["variants"]
        ), body
        control = _control(body["variants"])
        if kind == "proportion":
            assert control["conversion_rate"] == pytest.approx(number, rel=1e-12)
        else:
            assert control["conversion_rate"] is None, control
    elif name == "cuped":
        assert body["metrics"][0]["analysis"] == kind
    elif name in ("sequential", "daily"):
        assert body["analysis"] == kind, name
    elif name == "sample size":
        assert body["analysed_as"] == ("conversion" if kind == "proportion" else "mean")
    elif name == "interaction pair":
        # A proportion is compared (any reason it has is about its data); a
        # mean is not a proportion.
        reasons = {r["unavailable_reason"] for r in _own_rows(body, exp)}
        assert reasons, body
        if kind == "proportion":
            assert "not_a_proportion_metric" not in reasons, body
        else:
            assert reasons == {"not_a_proportion_metric"}, body
    elif name == "export variants":
        rows = [r for r in body if r["experiment_id"] == str(exp.id)]
        assert rows and all(r["conversions"] is not None for r in rows), rows


def test_every_route_answers_a_stored_kind_in_its_unit(admin_client, world):
    metric_type, exp, pair, segment_id = world
    for name, (path, params) in _routes(exp, pair, segment_id).items():
        response = admin_client.get(path, params=params)
        assert response.status_code == 200, (name, response.text)
        _check_unit(name, response.json(), exp, metric_type)


def test_the_guardrail_pass_and_the_stream_read_a_stored_kind(db_session, world):
    metric_type, exp, _pair, _segment = world
    experiment_guardrails.run_guardrail_pass(db_session, datetime.now(timezone.utc))
    row = (
        db_session.query(Guardrail)
        .filter(Guardrail.metric_id == exp.metric_definitions[0].id)
        .one()
    )
    db_session.refresh(row)
    assert (row.state, row.reason) == (NOT_MEASURED, TOO_FEW_USERS), row.reading
    assert row.reading["control_users"] == USERS
    assert row.reading["control_mean"] == pytest.approx(CONTROL[metric_type], rel=1e-12)
    service = ResultsStreamingService(lambda: _SharedSession(db_session))
    live = asyncio.run(service.get_live_snapshot(str(exp.id)))
    assert live.get("status") != "error", live
    assert live["analysis"] == KIND[metric_type]


@pytest.fixture
def accessor_raises(monkeypatch):
    """Every ``MultiEventMetricRead`` constructed anywhere, by kind."""
    raised = []
    original = mk.MultiEventMetricRead.__init__

    def recording(self, kind):
        raised.append(kind)
        original(self, kind)

    monkeypatch.setattr(mk.MultiEventMetricRead, "__init__", recording)
    return raised


def _read_as(monkeypatch, metric_id, name):
    """Read one stored metric's type as ``name``: a kind no row holds yet."""
    original = mk.stored_type_name

    def stored(metric):
        if str(getattr(metric, "id", "")) == str(metric_id):
            return name
        return original(metric)

    monkeypatch.setattr(mk, "stored_type_name", stored)


#: The export's variant columns that come from the results.
RESULT_COLUMNS = (
    "assignments",
    "conversions",
    "conversion_rate",
    "p_value",
    "is_significant",
    "relative_improvement_pct",
)


def _every_route_refuses(
    client,
    exp,
    pair,
    segment_id,
    reason,
    computes=(),
    pair_reason="not_a_proportion_metric",
):
    """Each route on an experiment whose one metric is refused with *reason*:
    the per-metric routes answer 200 with that metric's entry carrying it (or,
    for a kind in *computes*, compute it); the export lists the rows with no
    results and the reason; the interaction pair answers *pair_reason*
    (``not_a_proportion_metric`` for a metric that is not a conversion
    metric); every other route answers 422 with *reason*. Never a 500."""
    for route, (path, params) in _routes(exp, pair, segment_id).items():
        response = client.get(path, params=params)
        body = response.json()
        if route == "interaction pair":
            assert response.status_code == 200, response.text
            reasons = {r["unavailable_reason"] for r in _own_rows(body, exp)}
            assert reasons == {pair_reason}, (reason, body)
        elif route in PER_METRIC:
            assert response.status_code == 200, (route, response.text)
            (entry,) = body["metrics"]
            if route in computes:
                assert entry["unavailable_reason"] is None, entry
                assert entry["variants"], entry
            else:
                assert entry["unavailable_reason"] == reason, entry
                assert entry["variants"] == [], entry
                assert not entry["has_significant_result"], entry
        elif route in ("export variants", "export report"):
            assert response.status_code == 200, response.text
            rows = (
                body["variants"]
                if route == "export report"
                else [r for r in body if r["experiment_id"] == str(exp.id)]
            )
            if route in computes:
                assert rows and all(r["conversions"] is not None for r in rows)
            else:
                assert rows and all(
                    r[column] is None for r in rows for column in RESULT_COLUMNS
                ), rows
                if route == "export variants":
                    assert {r["unavailable_reason"] for r in rows} == {reason}
        else:
            assert response.status_code == 422, (route, reason, response.text)
            assert body["unavailable_reason"] == expected_refusal(route, reason), (
                route,
                body,
            )


def expected_refusal(route, reason):
    """A retention metric is a kind every route but the per-metric ones and
    the export refuses as one it does not analyse."""
    return "metric_kind_not_analysed" if reason == "retention" else reason


@pytest.mark.regression
def test_every_route_answers_or_refuses_a_stored_retention_metric(
    admin_client, db_session, conversion_world
):
    """A retention metric stored as this version stores one (a conversion
    with its kind, a delay and a window, the placeholder from its own id and
    its event in its definition): the results, their MCP route and the export
    compute it as a share of users; every other route refuses it."""
    exp, pair, segment_id = conversion_world
    metric = exp.metric_definitions[0]
    metric.kind, metric.definition = "retention", {"event_name": "purchase"}
    metric.delay_hours, metric.conversion_window_hours = 1, 1
    metric.event_name = md.placeholder(metric.id)
    db_session.commit()
    computes = (
        "results",
        "experiment results (MCP)",
        "export variants",
        "export report",
    )
    _every_route_refuses(
        admin_client, exp, pair, segment_id, "retention", computes=computes
    )
    results = admin_client.get(
        f"/api/v1/results/{exp.id}", params={"use_cache": "false"}
    ).json()
    (entry,) = results["metrics"]
    assert (entry["metric_type"], entry["analysis"]) == ("retention", "proportion")


#: A ratio on the dataset's purchases: their value total over their count
#: (#2599): revenue per order. The event with no value counts as an order
#: and adds nothing to the revenue.
RATIO_DEFINITION = {
    "numerator": {"event_name": "purchase", "value": "sum"},
    "denominator": {"event_name": "purchase", "value": "count"},
}
#: Each arm's ratio of totals: the control's 35.0 over 3 orders, the
#: treatment's 70.0 over 3.
RATIO_OF = {"control": 35.0 / 3, "treatment": 70.0 / 3}
#: The routes that compute a stored ratio (#2599): the per-metric documents
#: and the export, and the two views that read a ratio lead with its own
#: statistics. Every other route refuses it.
RATIO_COMPUTES = (
    "results",
    "experiment results (MCP)",
    "export variants",
    "export report",
    "sequential",
    "bayesian",
)


@pytest.mark.regression
def test_every_route_answers_or_refuses_a_stored_ratio_metric(
    admin_client, db_session, conversion_world, accessor_raises, caplog
):
    """A ratio stored as this version stores one (a count with its kind, its
    two sides in its definition, the placeholder from its own id): the
    results and their MCP route answer it in its unit, each arm's ratio of
    totals over every assigned user; the export lists its rows, with no
    rate; the sequential and Bayesian views read it with its own
    statistics; every other route refuses it with
    ``metric_kind_not_analysed``, the interaction pair with
    ``not_a_proportion_metric``, the guardrail pass with ``check_failed`` and
    the live stream with its error snapshot. Never a 500, and never the
    accessor's raise."""
    exp, pair, segment_id = conversion_world
    metric = exp.metric_definitions[0]
    metric.metric_type = MetricType.COUNT
    metric.kind, metric.definition = "ratio", RATIO_DEFINITION
    metric.event_name = md.placeholder(metric.id)
    db_session.commit()
    for route, (path, params) in _routes(exp, pair, segment_id).items():
        response = admin_client.get(path, params=params)
        body = response.json()
        if route == "interaction pair":
            assert response.status_code == 200, response.text
            reasons = {r["unavailable_reason"] for r in _own_rows(body, exp)}
            assert reasons == {"not_a_proportion_metric"}, body
        elif route in PER_METRIC:
            assert response.status_code == 200, (route, response.text)
            (entry,) = body["metrics"]
            assert (entry["metric_type"], entry["analysis"]) == ("ratio", "ratio")
            assert entry["unavailable_reason"] is None, entry
            for variant in entry["variants"]:
                name = variant["variant_name"]
                assert variant["sample_size"] == USERS, variant
                assert variant["mean"] == pytest.approx(RATIO_OF[name], rel=1e-12)
                assert variant["denominator_total"] == 3.0, variant
            treatment = next(v for v in entry["variants"] if not v["is_control"])
            assert treatment["statistical_test_used"] == "permutation_ratio_test"
        elif route in ("export variants", "export report"):
            assert response.status_code == 200, response.text
            rows = (
                body["variants"]
                if route == "export report"
                else [r for r in body if r["experiment_id"] == str(exp.id)]
            )
            assert rows and all(r["conversions"] is not None for r in rows), rows
            assert all(r["conversion_rate"] is None for r in rows), rows
        elif route in RATIO_COMPUTES:
            assert response.status_code == 200, (route, response.text)
            assert body["analysis"] == "ratio", (route, body)
            if route == "bayesian":
                posterior = body["variant_results"][0]["posterior"]
                assert posterior["family"] == "normal", posterior
                assert posterior["mean"] == pytest.approx(
                    RATIO_OF["control"], rel=1e-12
                )
        else:
            assert response.status_code == 422, (route, response.text)
            assert body["unavailable_reason"] == "metric_kind_not_analysed", (
                route,
                body,
            )
    caplog.clear()
    experiment_guardrails.run_guardrail_pass(db_session, datetime.now(timezone.utc))
    row = db_session.query(Guardrail).filter(Guardrail.metric_id == metric.id).one()
    db_session.refresh(row)
    assert (row.state, row.reason) == (NOT_MEASURED, CHECK_FAILED)
    assert f"{row.id} could not be checked (MetricKindRefused)" in caplog.text
    service = ResultsStreamingService(lambda: _SharedSession(db_session))
    live = asyncio.run(service.get_live_snapshot(str(exp.id)))
    assert live["status"] == "error", live
    assert accessor_raises == []
    # An experiment holding a ratio answers its numerator's event, never the
    # placeholder.
    got = admin_client.get(f"/api/v1/experiments/{exp.id}").json()
    (answered,) = got["metrics"]
    assert (answered["event_name"], answered["metric_type"]) == ("purchase", "ratio")
    assert answered["definition"] == RATIO_DEFINITION


#: A funnel on the dataset's purchases (#2599), and who did its second step
#: a minute after buying: (arm, user index).
FUNNEL_DEFINITION = {"steps": ["purchase", "review"]}
REVIEWS = [("control", 0), ("treatment", 0), ("treatment", 1)]
#: Each arm's users per step.
REACHED = {"control": [2, 1], "treatment": [3, 2]}


@pytest.mark.regression
def test_every_route_answers_or_refuses_a_stored_funnel_metric(
    admin_client, db_session, conversion_world, accessor_raises, caplog
):
    """A funnel stored as this version stores one (a conversion with its kind,
    its steps in its definition, the placeholder from its own id): the
    results and their MCP route answer each step over every assigned user;
    the export lists its rows with its last step's rate; every other route
    refuses it with ``metric_kind_not_analysed``, the interaction pair with
    ``not_a_proportion_metric``, the guardrail pass with ``check_failed`` and
    the live stream with its error snapshot. Never a 500, and never the
    accessor's raise."""
    exp, pair, segment_id = conversion_world
    metric = exp.metric_definitions[0]
    metric.kind, metric.definition = "funnel", FUNNEL_DEFINITION
    metric.event_name = md.placeholder(metric.id)
    # A step counts from the assignment on: the world's purchases are an
    # hour old.
    db_session.query(Assignment).filter(Assignment.experiment_id == exp.id).update(
        {Assignment.created_at: datetime.now(timezone.utc) - timedelta(hours=2)},
        synchronize_session=False,
    )
    variants = {v.name: v.id for v in exp.variants}
    bought = db_session.query(Event).filter(Event.experiment_id == exp.id).all()
    users = {(e.variant_id, e.user_id[-1]): e.user_id for e in bought}
    db_session.add_all(
        Event(
            event_type="review",
            event_name="review",
            user_id=users[(variants[arm], str(i))],
            experiment_id=exp.id,
            variant_id=variants[arm],
            created_at=datetime.now(timezone.utc).isoformat(),
        )
        for arm, i in REVIEWS
    )
    db_session.commit()
    computes = (
        "results",
        "experiment results (MCP)",
        "export variants",
        "export report",
    )
    _every_route_refuses(
        admin_client,
        exp,
        pair,
        segment_id,
        "metric_kind_not_analysed",
        computes=computes,
    )
    for route in ("results", "experiment results (MCP)"):
        path, params = _routes(exp, pair, segment_id)[route]
        (entry,) = admin_client.get(path, params=params).json()["metrics"]
        assert (entry["metric_type"], entry["analysis"]) == ("funnel", "funnel")
        for index, step in enumerate(entry["funnel_steps"]):
            assert step["event_name"] == FUNNEL_DEFINITION["steps"][index]
            for variant in step["variants"]:
                assert variant["sample_size"] == USERS, variant
                assert (
                    variant["conversions"] == (REACHED[variant["variant_name"]][index])
                ), (route, variant)
        for variant in entry["variants"]:
            last = REACHED[variant["variant_name"]][-1]
            assert variant["mean"] == pytest.approx(last / USERS, rel=1e-12)
    path, params = _routes(exp, pair, segment_id)["export report"]
    control = _control(admin_client.get(path, params=params).json()["variants"])
    assert control["conversion_rate"] == pytest.approx(1 / USERS, rel=1e-12)

    caplog.clear()
    experiment_guardrails.run_guardrail_pass(db_session, datetime.now(timezone.utc))
    row = db_session.query(Guardrail).filter(Guardrail.metric_id == metric.id).one()
    db_session.refresh(row)
    assert (row.state, row.reason) == (NOT_MEASURED, CHECK_FAILED)
    assert f"{row.id} could not be checked (MetricKindRefused)" in caplog.text
    service = ResultsStreamingService(lambda: _SharedSession(db_session))
    live = asyncio.run(service.get_live_snapshot(str(exp.id)))
    assert live["status"] == "error", live
    assert accessor_raises == []
    got = admin_client.get(f"/api/v1/experiments/{exp.id}").json()
    (answered,) = got["metrics"]
    assert (answered["event_name"], answered["metric_type"]) == ("purchase", "funnel")
    assert answered["definition"] == FUNNEL_DEFINITION


@pytest.mark.regression
def test_every_route_answers_a_lost_definition_with_its_reason(
    admin_client, db_session, conversion_world
):
    """A placeholder whose definition an older version dropped: the results
    answer it in its own entry, the export says why its rows are empty, and
    every other route refuses it with ``metric_definition_lost``."""
    exp, pair, segment_id = conversion_world
    metric = exp.metric_definitions[0]
    metric.event_name = md.placeholder(uuid.uuid4())
    db_session.commit()
    _every_route_refuses(admin_client, exp, pair, segment_id, "metric_definition_lost")
    # The recommendation from the primary metric is INCONCLUSIVE: never a
    # ship or a keep.
    summary = admin_client.get(
        f"/api/v1/results/{exp.id}", params={"use_cache": "false"}
    ).json()["summary"]
    assert (summary["recommendation"], summary["has_winner"]) == (
        "INCONCLUSIVE",
        False,
    )


#: Decision criteria a window-not-computed lead must not be decided from: a
#: minimum runtime the experiment has passed and no target, so the criteria
#: alone would answer CONTINUE_TESTING (for too few users) or a runtime.
CRITERIA = {"target_effect": None, "min_runtime_days": 1}


@pytest.mark.regression
@pytest.mark.parametrize("criteria", [None, CRITERIA], ids=["no criteria", "criteria"])
@pytest.mark.parametrize("status", ["paused", "archived"])
def test_every_route_answers_a_window_not_computed_with_its_reason(
    admin_client, db_session, conversion_world, criteria, status
):
    """A conversion metric with a lookback, stored as this version stores one,
    on an experiment paused or archived without an end date: the lookback has
    no end to be placed at. The results, their MCP route and the export answer
    it in its own entry and rows, the interaction pair's row says so, every
    other route refuses it with ``metric_window_not_computed``; never a 500.
    The recommendation from the primary metric is INCONCLUSIVE, with decision
    criteria or without."""
    exp, pair, segment_id = conversion_world
    metric = exp.metric_definitions[0]
    metric.lookback_hours, metric.conversion_window_hours = 24, None
    metric.definition = {"event_name": "purchase"}
    metric.event_name = md.placeholder(metric.id)
    exp.status = ExperimentStatus(status)
    exp.end_date = None
    exp.decision_criteria = criteria
    if criteria is not None:
        # A breached guardrail, which decide() would answer KEEP_CONTROL: an
        # unanalysed lead answers INCONCLUSIVE before the guardrail and
        # sample-ratio rules (AnalysisService._decided).
        guardrail = (
            db_session.query(Guardrail).filter(Guardrail.metric_id == metric.id).one()
        )
        guardrail.state = BREACHED
        guardrail.checked_at = datetime.now(timezone.utc)
        guardrail.reading = {"treatments": [{"breached": True}]}
    db_session.commit()
    _every_route_refuses(
        admin_client,
        exp,
        pair,
        segment_id,
        mk.WINDOW_NOT_COMPUTED,
        pair_reason="metric_window_not_computed",
    )
    summary = admin_client.get(
        f"/api/v1/results/{exp.id}", params={"use_cache": "false"}
    ).json()["summary"]
    assert (summary["recommendation"], summary["has_winner"]) == (
        "INCONCLUSIVE",
        False,
    ), summary
    assert summary["recommendation_reason"] == (
        "Purchases's lookback or retention window is not computed while the "
        "experiment is paused, or archived without an end date, so no "
        "recommendation is made from it."
    )
    if criteria is not None:
        assert summary["decision"]["verdict"] == "INCONCLUSIVE", summary


@pytest.mark.parametrize("name", REFUSED)
def test_every_route_refuses_a_kind_it_does_not_analyse(
    admin_client,
    db_session,
    conversion_world,
    accessor_raises,
    monkeypatch,
    caplog,
    name,
):
    exp, pair, segment_id = conversion_world
    _read_as(monkeypatch, exp.metric_definitions[0].id, name)
    _every_route_refuses(
        admin_client, exp, pair, segment_id, "metric_kind_not_analysed"
    )
    caplog.clear()
    experiment_guardrails.run_guardrail_pass(db_session, datetime.now(timezone.utc))
    row = (
        db_session.query(Guardrail)
        .filter(Guardrail.metric_id == exp.metric_definitions[0].id)
        .one()
    )
    db_session.refresh(row)
    assert (row.state, row.reason) == (NOT_MEASURED, CHECK_FAILED)
    # It failed because the kind was refused, not for some other reason.
    assert f"{row.id} could not be checked (MetricKindRefused)" in caplog.text
    service = ResultsStreamingService(lambda: _SharedSession(db_session))
    live = asyncio.run(service.get_live_snapshot(str(exp.id)))
    assert live["status"] == "error", live
    assert accessor_raises == []
