"""The ``type`` of each refusal ``AnalysisConfigError`` carries (#2415).

The update route answers ``AnalysisConfigError`` with 422 at
``["body", field]`` and the error's ``error_type`` as the item's ``type``.
Every refusal keeps ``value_error`` but one: a design save that leaves out or
renames the CUPED covariate's metric under ``cuped`` or ``cuped_plus`` is
``covariate_metric_removed``. Under any other method the same save puts a new
config in the update with the covariate null; the stored config is not
changed in place.
"""

from __future__ import annotations

import copy
import uuid
from types import SimpleNamespace

import pytest

from backend.app.services.experiment_service import (
    BAYESIAN_CONFIG_CLEAR_MESSAGE,
    COVARIATE_METRIC_REMOVED,
    COVARIATE_METRIC_REMOVED_MESSAGE,
    UNKNOWN_METRIC_TYPE_MESSAGE,
    AnalysisConfigError,
    _covariate_follows_its_metric,
    _normalise_analysis_configs,
    stored_metric_type,
)

pytestmark = pytest.mark.unit


def _experiment(config):
    """A stand-in experiment with the metrics Alpha, Mid and Zeta and *config*
    as its stored ``variance_reduction_config``."""
    metrics = [
        SimpleNamespace(id=uuid.uuid4(), name=name) for name in ("Alpha", "Mid", "Zeta")
    ]
    return SimpleNamespace(metric_definitions=metrics, variance_reduction_config=config)


def _naming_alpha(**config):
    alpha = uuid.uuid4()
    experiment = _experiment(None)
    experiment.metric_definitions[0].id = alpha
    experiment.variance_reduction_config = {
        "covariate_metric_id": str(alpha),
        "covariate_lookback_days": 14,
        "winsorization_percentile": 95.0,
        **config,
    }
    return experiment


def _without_alpha():
    return {"metrics": [{"name": "Mid"}, {"name": "Zeta"}]}


@pytest.mark.regression
def test_the_type_is_value_error_unless_given():
    assert AnalysisConfigError("f", "m").error_type == "value_error"
    assert AnalysisConfigError("f", "m", "other").error_type == "other"


@pytest.mark.regression
def test_an_unknown_metric_type_keeps_value_error():
    with pytest.raises(AnalysisConfigError) as raised:
        stored_metric_type("nope")

    assert (raised.value.field, raised.value.message, raised.value.error_type) == (
        "metrics",
        UNKNOWN_METRIC_TYPE_MESSAGE,
        "value_error",
    )


@pytest.mark.regression
def test_clearing_the_bayesian_config_keeps_value_error():
    experiment = SimpleNamespace(bayesian_enabled=True, bayesian_config={"alpha": 2.0})

    with pytest.raises(AnalysisConfigError) as raised:
        _normalise_analysis_configs({"bayesian_config": None}, experiment)

    assert (raised.value.field, raised.value.message, raised.value.error_type) == (
        "bayesian_config",
        BAYESIAN_CONFIG_CLEAR_MESSAGE,
        "value_error",
    )


@pytest.mark.regression
@pytest.mark.parametrize("method", ["cuped", "cuped_plus"])
def test_removing_the_covariate_metric_under_cuped_is_its_own_type(method):
    experiment = _naming_alpha(method=method)
    stored = copy.deepcopy(experiment.variance_reduction_config)

    with pytest.raises(AnalysisConfigError) as raised:
        _covariate_follows_its_metric(_without_alpha(), experiment)

    assert (raised.value.field, raised.value.message, raised.value.error_type) == (
        "metrics",
        COVARIATE_METRIC_REMOVED_MESSAGE,
        COVARIATE_METRIC_REMOVED,
    )
    assert experiment.variance_reduction_config == stored


@pytest.mark.regression
@pytest.mark.parametrize("method", ["none", "winsorization", None])
def test_removing_it_under_another_method_puts_a_new_config_with_null(method):
    experiment = _naming_alpha(**({} if method is None else {"method": method}))
    stored = experiment.variance_reduction_config
    before = copy.deepcopy(stored)
    data = _without_alpha()

    _covariate_follows_its_metric(data, experiment)

    assert data["variance_reduction_config"] == {**before, "covariate_metric_id": None}
    assert data["variance_reduction_config"] is not stored
    assert experiment.variance_reduction_config is stored
    assert stored == before
