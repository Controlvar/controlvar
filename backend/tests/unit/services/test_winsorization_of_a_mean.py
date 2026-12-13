"""Winsorization caps each user's total of a mean metric (#2214, #1735).

An experiment whose ``variance_reduction_config.method`` is
``winsorization`` has each user's total of a revenue, count, duration or
custom metric capped at ``c``, the stored ``winsorization_percentile`` of
every assigned user's total in the variants a view reads (linear
interpolation, ``np.percentile``'s default), a user with none counted as 0.
A total above ``c`` becomes ``c``; one equal to it, below it or negative is
unchanged.  It is not applied with fewer than 2 users, when ``c`` is below
every positive total (or none is positive), or when the stored config does
not validate.  ``mean_arms`` does it, so every view reads the same capped
values; each says what was done in ``winsorization``.

Before, the method was stored and capped nothing.  Every other method, and
a conversion metric, gives the numbers it gave before: the last tests here
hash every view's answer, and every pinned mean output, without the new key
to the previous engine version's digests.

The references are numpy on the same per-user lists, users with no value as
0.  ``mean_metrics_harness.SHARE_IS_NOT_THE_MEAN`` (2,000 users per arm, 200
buyers each, spending 40 or 60 and 52 or 78) gives at the 95th percentile a
cap of 52.4: the 100 control buyers at 60 and the 100 treatment buyers at 78
are capped, so the means 5.0 and 6.5 become 4.62 and 5.22.  At the 90th the
cap is 4.0, below every buyer's total, and nothing is capped.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any, Dict, List, Mapping, Optional, Sequence

import numpy as np
import pytest

from backend.app.api.v1.endpoints import results as results_module
from backend.app.models.experiment import MetricType
from backend.app.schemas.variance_reduction import WinsorizationReason
from backend.app.services import mean_arms
from backend.app.services.analysis_service import AnalysisService
from backend.app.services.mean_arms import PreparedMeanArms, prepare_mean_arms
from backend.app.services.results_streaming_service import ResultsStreamingService
from backend.app.services.sufficient_stats_analysis import (
    per_user_mean_metric_result,
)
from backend.tests.unit.services import mean_metrics_harness as harness
from backend.tests.unit.services import test_mean_views_engine_bump as mean_views
from backend.tests.unit.services import test_revenue_per_user_routing as routing
from backend.tests.unit.services import test_sufficient_stats_fingerprint as sufficient
from backend.tests.unit.services import test_value_metrics_per_user as value_metrics

pytestmark = [pytest.mark.unit]

CONTROL = "ffffffff-0000-4000-8000-0000000000c0"
TREATMENT = "00000000-0000-4000-8000-0000000000a1"
EXPERIMENT_ID = "6f1e0b5a-3c2d-4e8f-9a01-00000000e0f6"

#: The engine version before winsorization capped anything.
BEFORE = "1.19.0"

#: The seed of the zero-inflated revenue below, committed before it was run.
SEED = 20261130


def _winsorize(percentile: float) -> Dict[str, Any]:
    return {"method": "winsorization", "winsorization_percentile": percentile}


def _metric(metric_type: MetricType = MetricType.REVENUE) -> SimpleNamespace:
    return SimpleNamespace(
        id="6f1e0b5a-3c2d-4e8f-9a01-00000000a0f6",
        name="Revenue per user",
        event_name="purchase",
        metric_type=metric_type,
        is_primary=True,
        lower_is_better=False,
        conversion_window_hours=None,
    )


class _Reader:
    """Each variant's values, as ``value_totals`` and ``event_counts`` give
    them: one per user who has one."""

    def __init__(self, values: Mapping[str, Sequence[float]]) -> None:
        self.values = values

    def value_totals(self, _experiment_id, variant_id, _events) -> List[float]:
        return list(self.values[str(variant_id)])

    event_counts = value_totals


def _prepare(
    values: Mapping[str, Sequence[float]],
    users: Mapping[str, int],
    config: Any,
    metric_type: MetricType = MetricType.REVENUE,
    experiment_id: str = EXPERIMENT_ID,
) -> PreparedMeanArms:
    """``prepare_mean_arms`` on a control and a treatment of ``users`` users
    each, ``values`` being the values the reader returns."""
    experiment = SimpleNamespace(id=experiment_id, variance_reduction_config=config)
    counts = [
        {
            "variant_id": variant_id,
            "variant_name": name,
            "is_control": variant_id == CONTROL,
            "sample_size": users[variant_id],
            "conversions": len(values[variant_id]),
        }
        for variant_id, name in ((CONTROL, "Control"), (TREATMENT, "Treatment"))
    ]
    return prepare_mean_arms(_Reader(values), experiment, _metric(metric_type), counts)


def _values_of(prepared: PreparedMeanArms) -> Dict[str, List[float]]:
    return {str(variant.id): list(values) for variant, _, _, values in prepared.arms}


def _clipped(prepared: PreparedMeanArms) -> Dict[str, int]:
    assert prepared.winsorization is not None
    return {
        variant_id: clipped
        for variant_id, _, clipped in prepared.winsorization.variants
    }


def _pool(
    values: Mapping[str, Sequence[float]], users: Mapping[str, int]
) -> np.ndarray:
    """Every assigned user's value, 0 for each without one."""
    pool: List[float] = []
    for variant_id, n in users.items():
        pool.extend(values[variant_id])
        pool.extend([0.0] * (n - len(values[variant_id])))
    return np.asarray(pool, dtype=float)


# ---------------------------------------------------------------------------
# The cap
# ---------------------------------------------------------------------------


@pytest.mark.regression
def test_winsorization_caps_the_top_percent_of_zero_inflated_revenue():
    """Zero-inflated, right-skewed revenue (5% of users buy), 20,000 users,
    the 99th percentile: exactly 200 users are capped, at numpy's
    percentile of every user's total with the non-buyers as 0, and the mean
    per user is the mean of the capped totals.  Before, nothing was capped
    and the mean was the uncapped one."""
    rng = np.random.default_rng(SEED)
    users = {CONTROL: 10_000, TREATMENT: 10_000}
    values = {
        variant_id: harness.ZERO_INFLATED_REVENUE(rng, n)[1]
        for variant_id, n in users.items()
    }
    cap = float(np.percentile(_pool(values, users), 99.0, method="linear"))

    prepared = _prepare(values, users, _winsorize(99.0))
    result = per_user_mean_metric_result(prepared, 0.05, "none", metric=_metric())
    state = result.get("winsorization") or {}
    assert sum(v["clipped_users"] for v in state.get("variants", [])) == 200
    assert state["applied"] is True and state["reason"] is None
    assert abs(state["cap"] - cap) <= 1e-12
    assert {v["variant_id"]: v["users_with_value"] for v in state["variants"]} == {
        variant_id: len(values[variant_id]) for variant_id in users
    }
    means = {v["variant_id"]: v["mean"] for v in result["variants"]}
    for variant_id, n in users.items():
        capped = [min(value, cap) for value in values[variant_id]]
        assert means[variant_id] == pytest.approx(sum(capped) / n, rel=1e-12)


def test_the_cap_counts_users_with_no_value_as_0():
    """80 users with none and 20 with 1..20, at the 90th percentile: 10.1,
    with 10 users capped (the percentile of the 20 values alone is 18.1)."""
    values = {
        CONTROL: [float(v) for v in range(1, 11)],
        TREATMENT: [float(v) for v in range(11, 21)],
    }
    prepared = _prepare(values, {CONTROL: 50, TREATMENT: 50}, _winsorize(90.0))
    state = prepared.winsorization
    assert state is not None and state.applied
    assert state.cap == pytest.approx(10.1, abs=1e-12)
    assert _clipped(prepared) == {CONTROL: 0, TREATMENT: 10}
    assert _values_of(prepared)[TREATMENT] == [state.cap] * 10


def test_the_percentile_is_interpolated_between_the_two_nearest_users():
    """1..100 at the 95th percentile is 95.05 (linear), not 95 or 96."""
    values = {
        CONTROL: [float(v) for v in range(1, 51)],
        TREATMENT: [float(v) for v in range(51, 101)],
    }
    prepared = _prepare(values, {CONTROL: 50, TREATMENT: 50}, _winsorize(95.0))
    assert prepared.winsorization.cap == pytest.approx(95.05, abs=1e-12)
    assert _clipped(prepared) == {CONTROL: 0, TREATMENT: 5}


def test_a_total_equal_to_the_cap_is_not_capped():
    values = {CONTROL: [1.0, 2.0, 3.0], TREATMENT: [3.0, 10.0]}
    prepared = _prepare(values, {CONTROL: 3, TREATMENT: 2}, _winsorize(75.0))
    assert prepared.winsorization.cap == 3.0
    assert _values_of(prepared) == {CONTROL: [1.0, 2.0, 3.0], TREATMENT: [3.0, 3.0]}
    assert _clipped(prepared) == {CONTROL: 0, TREATMENT: 1}


def test_a_negative_total_is_never_capped():
    """A refund counts in the percentile and is left as it is."""
    values = {
        CONTROL: [-50.0, 1.0, 2.0, 3.0, 4.0],
        TREATMENT: [5.0, 6.0, 7.0, 8.0, 1000.0],
    }
    prepared = _prepare(values, {CONTROL: 5, TREATMENT: 5}, _winsorize(90.0))
    assert prepared.winsorization.cap == pytest.approx(107.2, abs=1e-12)
    assert _values_of(prepared)[CONTROL] == values[CONTROL]
    assert _values_of(prepared)[TREATMENT][-1] == prepared.winsorization.cap
    assert _clipped(prepared) == {CONTROL: 0, TREATMENT: 1}


def test_the_100th_percentile_caps_nothing():
    values = {CONTROL: [1.0, 7.5], TREATMENT: [3.0, 1000.0]}
    prepared = _prepare(values, {CONTROL: 10, TREATMENT: 10}, _winsorize(100.0))
    state = prepared.winsorization
    assert state.applied and state.cap == 1000.0
    assert _values_of(prepared) == values
    assert _clipped(prepared) == {CONTROL: 0, TREATMENT: 0}


def test_ties_at_the_cap_are_applied_with_none_clipped():
    """Three users with none and seven at 5, the 50th percentile: the cap is
    5, so it is used (applied) and no total is above it."""
    values = {CONTROL: [5.0] * 4, TREATMENT: [5.0] * 3}
    prepared = _prepare(values, {CONTROL: 5, TREATMENT: 5}, _winsorize(50.0))
    state = prepared.winsorization
    assert (state.applied, state.cap, state.reason) == (True, 5.0, None)
    assert _clipped(prepared) == {CONTROL: 0, TREATMENT: 0}
    assert _values_of(prepared) == values


def test_a_count_metric_is_capped_too():
    """A count metric's value is its number of events per user."""
    values = {CONTROL: [1.0, 2.0, 3.0, 40.0], TREATMENT: [1.0, 1.0, 2.0, 2.0]}
    prepared = _prepare(
        values, {CONTROL: 10, TREATMENT: 10}, _winsorize(95.0), MetricType.COUNT
    )
    assert prepared.winsorization.cap == pytest.approx(4.85, abs=1e-12)
    assert _values_of(prepared)[CONTROL] == [1.0, 2.0, 3.0, prepared.winsorization.cap]
    assert _clipped(prepared) == {CONTROL: 1, TREATMENT: 0}


# ---------------------------------------------------------------------------
# When it is not applied
# ---------------------------------------------------------------------------


def _not_applied(
    prepared: PreparedMeanArms, values, reason: WinsorizationReason
) -> None:
    state = prepared.winsorization
    assert state is not None
    assert state.applied is False and state.reason == reason
    assert _values_of(prepared) == {k: list(v) for k, v in values.items()}
    assert set(_clipped(prepared).values()) == {0}


def test_a_cap_below_every_buyer_is_not_applied():
    """990 users with none and 10 with 1..10 at the 99th percentile: the cap
    is 0.01, below every buyer's total, so capping would set all ten to one
    value.  Nothing is capped, and the reason says why."""
    values = {CONTROL: [1.0, 2.0, 3.0, 4.0, 5.0], TREATMENT: [6.0, 7.0, 8.0, 9.0, 10.0]}
    prepared = _prepare(values, {CONTROL: 500, TREATMENT: 500}, _winsorize(99.0))
    _not_applied(prepared, values, "cap_below_every_positive_value")
    assert prepared.winsorization.cap == pytest.approx(0.01, abs=1e-12)
    assert prepared.winsorization.percentile == 99.0


def test_five_more_buyers_make_it_applied():
    """985 users with none and 15 with 1..15: the cap is 5.01, and the 10
    buyers above it are capped."""
    values = {
        CONTROL: [float(v) for v in range(1, 9)],
        TREATMENT: [float(v) for v in range(9, 16)],
    }
    prepared = _prepare(values, {CONTROL: 500, TREATMENT: 500}, _winsorize(99.0))
    state = prepared.winsorization
    assert state.applied and state.cap == pytest.approx(5.01, abs=1e-12)
    assert _clipped(prepared) == {CONTROL: 3, TREATMENT: 7}
    assert sum(users for _, users, _ in state.variants) == 15


def test_no_buyer_yet_is_not_applied_with_a_cap_of_0():
    values: Dict[str, List[float]] = {CONTROL: [], TREATMENT: []}
    prepared = _prepare(values, {CONTROL: 10, TREATMENT: 10}, _winsorize(99.0))
    _not_applied(prepared, values, "cap_below_every_positive_value")
    assert prepared.winsorization.cap == 0.0


def test_fewer_than_2_users_all_variants_together_is_not_applied():
    values = {CONTROL: [5.0], TREATMENT: []}
    prepared = _prepare(values, {CONTROL: 1, TREATMENT: 0}, _winsorize(99.0))
    _not_applied(prepared, values, "fewer_than_2_users")
    assert prepared.winsorization.cap is None
    assert prepared.winsorization.percentile == 99.0


@pytest.mark.parametrize(
    "config",
    [
        {"method": "winsorization", "winsorization_percentile": 120.0},
        {"method": "winsorization", "covariate_lookback_days": 0},
        '{"method": "winsorization", "winsorization_percentile": 10}',
    ],
)
def test_a_stored_config_that_does_not_validate_is_not_applied_and_logged(
    config, caplog
):
    values = {CONTROL: [1.0, 2.0], TREATMENT: [3.0, 1000.0]}
    with caplog.at_level(logging.WARNING, logger=mean_arms.__name__):
        prepared = _prepare(values, {CONTROL: 10, TREATMENT: 10}, config)
    _not_applied(prepared, values, "config_invalid")
    assert prepared.winsorization.percentile is None
    assert prepared.winsorization.cap is None
    logged = [r for r in caplog.records if r.name == mean_arms.__name__]
    assert len(logged) == 1 and EXPERIMENT_ID in logged[0].getMessage()


@pytest.mark.parametrize(
    "config",
    [
        None,
        {},
        {"method": "none", "winsorization_percentile": 99.0},
        {"method": "cuped", "winsorization_percentile": 99.0},
        {"method": "cuped_plus", "winsorization_percentile": 50.0},
        "not json",
    ],
)
def test_only_the_method_turns_it_on(config):
    """Every stored config carries a winsorization_percentile (99.0 by
    default): it caps nothing unless the method is winsorization."""
    values = {CONTROL: [1.0, 2.0], TREATMENT: [3.0, 1000.0]}
    prepared = _prepare(values, {CONTROL: 10, TREATMENT: 10}, config)
    assert prepared.winsorization is None
    assert _values_of(prepared) == values


def test_the_reasons_are_the_schemas():
    from typing import get_args

    assert set(get_args(WinsorizationReason)) == {
        mean_arms.FEWER_THAN_2_USERS,
        mean_arms.CAP_BELOW_EVERY_POSITIVE_VALUE,
        mean_arms.CONFIG_INVALID,
    }


# ---------------------------------------------------------------------------
# Every view reads the same capped values
# ---------------------------------------------------------------------------

#: The dataset's winsorization at the 95th percentile, in every view.
CAPPED = {
    "applied": True,
    "percentile": 95.0,
    "cap": pytest.approx(52.4, abs=1e-9),
    "reason": None,
    "variants": [
        {
            "variant_id": harness.CONTROL_ID,
            "users_with_value": 200,
            "clipped_users": 100,
        },
        {
            "variant_id": harness.TREATMENT_ID,
            "users_with_value": 200,
            "clipped_users": 100,
        },
    ],
}

#: At the 90th percentile: the cap is 4.0, below every buyer's 40 or more.
NOT_CAPPED = {
    "applied": False,
    "percentile": 90.0,
    "cap": pytest.approx(4.0, abs=1e-9),
    "reason": "cap_below_every_positive_value",
    "variants": [
        {"variant_id": harness.CONTROL_ID, "users_with_value": 200, "clipped_users": 0},
        {
            "variant_id": harness.TREATMENT_ID,
            "users_with_value": 200,
            "clipped_users": 0,
        },
    ],
}


def _means(view: str, output: Any) -> Dict[str, float]:
    """Each variant's mean per user in ``view``'s answer, by variant id."""
    ids = {"Control": harness.CONTROL_ID, "Treatment": harness.TREATMENT_ID}
    if view == "bayesian":
        return {
            ids[r["variant_key"]]: r["posterior"]["mean"]
            for r in output["variant_results"]
        }
    if view == "live":
        return {ids[v["name"]]: v["mean"] for v in output["variants"]}
    if view == "daily":
        return {s["variant_id"]: s["cumulative"][-1]["mean"] for s in output["series"]}
    if view == "breakdown":
        totals: Dict[str, List[float]] = {}
        for segment in output["segments"]:
            for v in segment["variants"]:
                seen = totals.setdefault(v["variant_id"], [0.0, 0.0])
                seen[0] += v["mean"] * v["sample_size"]
                seen[1] += v["sample_size"]
        return {k: total / users for k, (total, users) in totals.items()}
    if view == "sample_size":
        return {harness.CONTROL_ID: output["baseline_mean"]}
    if view == "sequential":
        sequence = output["confidence_sequence"]
        return {"difference": (sequence["lower"] + sequence["upper"]) / 2}
    raise ValueError(view)


def _expected_means(control: float, treatment: float, view: str) -> Dict[str, Any]:
    if view == "sample_size":
        return {harness.CONTROL_ID: pytest.approx(control, abs=1e-9)}
    if view == "sequential":
        return {"difference": pytest.approx(treatment - control, abs=1e-9)}
    return {
        harness.CONTROL_ID: pytest.approx(control, abs=1e-9),
        harness.TREATMENT_ID: pytest.approx(treatment, abs=1e-9),
    }


def _state(output: Any) -> Optional[Dict[str, Any]]:
    state = output["winsorization"]
    if state is not None:
        state = dict(
            state,
            variants=sorted(
                state["variants"], key=lambda v: v["variant_id"] != harness.CONTROL_ID
            ),
        )
    return state


@pytest.mark.regression
@pytest.mark.parametrize("view", harness.VIEWS)
def test_every_view_reads_the_capped_values(view, monkeypatch):
    """At the 95th percentile every view reads the means 4.62 and 5.22 and
    carries the same winsorization.  Before, each read 5.0 and 6.5."""
    output = harness.run_view(
        view, monkeypatch, variance_reduction_config=_winsorize(95.0)
    )
    assert _means(view, output) == _expected_means(4.62, 5.22, view)
    assert _state(output) == CAPPED


@pytest.mark.parametrize("view", harness.VIEWS)
def test_a_cap_below_every_buyer_leaves_every_view_as_it_was(view, monkeypatch):
    output = harness.run_view(
        view, monkeypatch, variance_reduction_config=_winsorize(90.0)
    )
    assert _means(view, output) == _expected_means(5.0, 6.5, view)
    assert _state(output) == NOT_CAPPED


def test_the_results_read_the_capped_values():
    """``/results``' statistic on the dataset's own lists at the 95th."""
    values = {
        variant_id: [
            float(user.value)
            for user in harness.SHARE_IS_NOT_THE_MEAN
            if user.variant_id == variant_id and user.value is not None
        ]
        for variant_id in (harness.CONTROL_ID, harness.TREATMENT_ID)
    }
    experiment = SimpleNamespace(
        id=harness.EXPERIMENT_ID, variance_reduction_config=_winsorize(95.0)
    )
    counts = [
        {
            "variant_id": variant_id,
            "variant_name": name,
            "is_control": variant_id == harness.CONTROL_ID,
            "sample_size": harness.USERS_PER_ARM,
            "conversions": len(values[variant_id]),
        }
        for variant_id, name in (
            (harness.CONTROL_ID, "Control"),
            (harness.TREATMENT_ID, "Treatment"),
        )
    ]
    metric = harness.experiment().metric_definitions[0]
    result = per_user_mean_metric_result(
        prepare_mean_arms(_Reader(values), experiment, metric, counts),
        0.05,
        "none",
        metric=metric,
    )
    assert {v["variant_id"]: v["mean"] for v in result["variants"]} == {
        harness.CONTROL_ID: pytest.approx(4.62, abs=1e-12),
        harness.TREATMENT_ID: pytest.approx(5.22, abs=1e-12),
    }
    assert _state(result) == CAPPED


# ---------------------------------------------------------------------------
# No number moves without the method
# ---------------------------------------------------------------------------


def _without_the_key(value: Any) -> Any:
    """``value`` with every ``winsorization`` key removed; each must be None."""
    if isinstance(value, dict):
        if "winsorization" in value:
            assert value["winsorization"] is None, value["winsorization"]
        return {
            k: _without_the_key(v) for k, v in value.items() if k != "winsorization"
        }
    if isinstance(value, (list, tuple)):
        return [_without_the_key(v) for v in value]
    return value


@pytest.mark.parametrize(
    "config",
    [
        None,
        {"method": "none", "winsorization_percentile": 99.0},
        {
            "method": "cuped",
            "covariate_lookback_days": 7,
            "winsorization_percentile": 99.0,
        },
    ],
    ids=["none_stored", "none", "cuped"],
)
@pytest.mark.parametrize("view", harness.VIEWS)
def test_without_the_method_every_view_gives_the_previous_engines_answer(
    view, config, monkeypatch
):
    """Without the key, each view hashes to its answer pinned under the
    engine before winsorization capped anything."""
    output = harness.run_view(view, monkeypatch, variance_reduction_config=config)
    assert output["winsorization"] is None
    digest, _ = mean_views.digest_of(_without_the_key(output))
    assert digest == mean_views.MEAN_VIEW_PINS[BEFORE][view]


def test_without_the_method_the_mean_results_are_the_previous_engines():
    """Every pinned output of the statistic moves only by its key, null."""
    outputs = _without_the_key(sufficient._per_user_mean_outputs())
    assert (
        sufficient._fingerprint(outputs)
        == (
            sufficient.SUFFICIENT_STATS_FINGERPRINTS[BEFORE][
                "per_user_mean_metric_result"
            ]
        )
    )
    assert {name: sufficient._digest(case) for name, case in outputs.items()} == (
        sufficient.PER_USER_MEAN_CASE_DIGESTS[BEFORE]
    )


def test_without_the_method_the_revenue_and_value_results_are_the_previous_engines(
    monkeypatch,
):
    revenue = routing._results(
        [
            routing._metric(MetricType.REVENUE, is_primary=True),
            routing._metric(MetricType.CONVERSION),
        ],
        monkeypatch,
    )
    assert (
        routing._fingerprint(_without_the_key(revenue))
        == (routing.REVENUE_RESULTS_FINGERPRINTS[BEFORE])
    )
    values = value_metrics._value_metrics_output(monkeypatch)
    assert (
        routing._fingerprint(_without_the_key(values))
        == (value_metrics.VALUE_RESULTS_FINGERPRINTS[BEFORE])
    )


# ---------------------------------------------------------------------------
# Too few users: the object is there, and says so
# ---------------------------------------------------------------------------

#: A view that reads no variant, of an experiment that stores the method.
NO_VARIANT_READ = {
    "applied": False,
    "percentile": 95.0,
    "cap": None,
    "reason": "fewer_than_2_users",
    "variants": [],
}


def _session(monkeypatch, *, config: Any = None, control: bool = True, treatment=True):
    """The dataset's experiment storing ``config``, its variants trimmed:
    ``control=False`` leaves no variant the control, ``treatment=False``
    keeps the control alone."""
    session = harness.ViewsSession(harness.experiment())
    exp = session.experiment
    exp.variance_reduction_config = _winsorize(95.0) if config is None else config
    if not control:
        for variant in exp.variants:
            variant.is_control = False
    if not treatment:
        exp.variants = [v for v in exp.variants if v.is_control]
    harness.install(session, monkeypatch)
    return session


@pytest.mark.regression
def test_with_no_control_the_bayesian_view_says_fewer_than_2_users(monkeypatch):
    session = _session(monkeypatch, control=False)
    answer = AnalysisService(session).compute_bayesian_results(
        session.experiment, as_of=harness.AS_OF
    )
    assert answer.variant_results == []
    assert answer.model_dump(mode="json")["winsorization"] == NO_VARIANT_READ


def test_with_no_treatment_the_sequential_view_says_fewer_than_2_users(monkeypatch):
    session = _session(monkeypatch, treatment=False)
    answer = results_module._compute_sequential_response(
        session.experiment, session, alpha=None
    )
    assert answer.model_dump(mode="json")["winsorization"] == NO_VARIANT_READ


def test_a_breakdown_with_no_rows_says_fewer_than_2_users(monkeypatch):
    session = _session(monkeypatch)
    monkeypatch.setattr(results_module, "segment_rows", lambda *_a, **_k: [])
    answer = results_module._compute_dimensional_breakdown(
        session.experiment.id, harness.DIMENSION, session, 0.05
    )
    assert answer.segments == []
    assert answer.model_dump(mode="json")["winsorization"] == NO_VARIANT_READ


def test_with_no_control_the_live_stream_says_fewer_than_2_users(monkeypatch):
    session = _session(monkeypatch, control=False)
    snapshot = ResultsStreamingService(lambda: session)._compute_snapshot(
        session.experiment.id, session, harness.AS_OF.isoformat()
    )
    assert snapshot["analysis"] == "mean"
    assert snapshot["winsorization"] == NO_VARIANT_READ


def test_with_no_control_the_sample_size_plan_says_fewer_than_2_users(monkeypatch):
    session = _session(monkeypatch, control=False)
    plan = harness.sample_size_plan(session)
    assert plan.unavailable_reason == "no_control_data"
    assert plan.model_dump(mode="json")["winsorization"] == NO_VARIANT_READ


@pytest.mark.regression
def test_a_daily_series_with_no_day_says_fewer_than_2_users(monkeypatch):
    """An experiment never started has no day: ``/daily`` still carries the
    object, as ``/results`` and ``/sample-size`` do, and null without the
    method."""
    session = _session(monkeypatch)
    assert session.experiment.start_date is None

    def daily(experiment_id):
        return results_module.get_experiment_daily_results(
            experiment_id,
            metric_id=None,
            start_date=None,
            end_date=None,
            db=session,
            current_user=None,
        )

    answer = daily(session.experiment.id)
    assert answer.series == []
    assert answer.model_dump(mode="json")["winsorization"] == NO_VARIANT_READ
    session.experiment.variance_reduction_config = {"method": "none"}
    assert daily(session.experiment.id).winsorization is None


def test_a_plan_from_a_sent_baseline_reads_no_total_and_is_null(monkeypatch):
    session = _session(monkeypatch)
    plan = harness.sample_size_plan(session, baseline_mean=5.0, baseline_std_dev=15.0)
    assert plan.baseline_source == "request"
    assert plan.winsorization is None


def test_with_no_variant_read_an_invalid_config_still_says_so(monkeypatch):
    session = _session(
        monkeypatch,
        config={"method": "winsorization", "winsorization_percentile": 120},
        control=False,
    )
    answer = AnalysisService(session).compute_bayesian_results(
        session.experiment, as_of=harness.AS_OF
    )
    assert answer.model_dump(mode="json")["winsorization"] == {
        **NO_VARIANT_READ,
        "percentile": None,
        "reason": "config_invalid",
    }


def test_with_no_control_and_no_method_the_object_is_null(monkeypatch):
    session = _session(monkeypatch, config={"method": "none"}, control=False)
    answer = AnalysisService(session).compute_bayesian_results(
        session.experiment, as_of=harness.AS_OF
    )
    assert answer.winsorization is None
