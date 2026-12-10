"""A metric's guardrail is written, read back and cloned with its metric (#2218).

``guardrail`` on an experiment's metric (``MetricBase``) is not a column of
the metric's row: it is one ``guardrails`` row keyed by the metric's id. Each
writer of a metric pops it from the metric's data, adds the metric, flushes
and adds the guardrail row; the service's dict answers it with its last
check; clone copies the definition only. Everything here is DB-free; the
same through the API, on PostgreSQL, is
``backend/tests/integration/api/test_guardrail_writes.py``.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List
from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError

from backend.app.models.experiment import (
    Experiment,
    ExperimentStatus,
    ExperimentType,
    Metric,
    MetricType,
)
from backend.app.models.guardrail import Guardrail
from backend.app.schemas import experiment as schemas
from backend.app.schemas.experiment import (
    ExperimentCreate,
    ExperimentUpdate,
    GuardrailSettings,
    MetricBase,
    MetricResponse,
)
from backend.app.services import experiment_guardrails as eg
from backend.app.services import guardrail_check
from backend.app.services.experiment_service import ExperimentService

pytestmark = pytest.mark.unit

GUARDRAIL = {"max_harm_percent": 2.5, "action": "pause", "min_users": 400}
#: A metric's ``guardrail`` as the API answers it.
RESPONSE_KEYS = [
    "max_harm_percent",
    "action",
    "min_users",
    "state",
    "reason",
    "checked_at",
    "reading",
    "acted_at",
    "action_result",
]


def _metric(**fields) -> Dict[str, Any]:
    return {
        "name": "Checkout",
        "event_name": "purchase",
        "metric_type": "conversion",
        **fields,
    }


def _create_body(*metrics: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "name": "Guarded checkout",
        "experiment_type": "a_b",
        "variants": [
            {"name": "Control", "is_control": True, "traffic_allocation": 50},
            {"name": "Treatment", "is_control": False, "traffic_allocation": 50},
        ],
        "metrics": list(metrics),
    }


def _added(db: MagicMock, kind) -> List[Any]:
    return [c.args[0] for c in db.add.call_args_list if isinstance(c.args[0], kind)]


def _ids_on_flush(db: MagicMock) -> None:
    """Give each added metric an id when the session is flushed, as the
    database does."""

    def flush():
        for row in _added(db, Metric):
            if row.id is None:
                row.id = uuid.uuid4()

    db.flush.side_effect = flush


def _stored_metric(**values) -> Metric:
    now = datetime.now(timezone.utc)
    return Metric(
        id=uuid.uuid4(),
        experiment_id=uuid.uuid4(),
        name="Checkout",
        event_name="purchase",
        metric_type=MetricType.CONVERSION,
        is_primary=True,
        aggregation_method="average",
        minimum_sample_size=100,
        lower_is_better=False,
        created_at=now,
        updated_at=now,
        **values,
    )


def _source(metric: Metric) -> Experiment:
    experiment = Experiment(
        id=uuid.uuid4(),
        name="Guarded checkout",
        experiment_type=ExperimentType.A_B,
        status=ExperimentStatus.DRAFT,
        owner_id=uuid.uuid4(),
    )
    experiment.variants = []
    experiment.metric_definitions = [metric]
    return experiment


def _row(metric_id, **values) -> Guardrail:
    return Guardrail(
        id=uuid.uuid4(),
        metric_id=metric_id,
        **{**GUARDRAIL, **values},
    )


# --- the request ------------------------------------------------------------------


def test_the_field_is_beta_and_its_defaults_are_the_table_s():
    field = MetricBase.model_fields["guardrail"]
    assert field.default is None
    assert field.description.startswith("Beta.")
    assert GuardrailSettings.model_fields["action"].default == "alert"
    default = GuardrailSettings.model_fields["min_users"].default
    assert default == schemas.GUARDRAIL_MIN_USERS_DEFAULT
    assert default == guardrail_check.MIN_USERS_DEFAULT
    assert Guardrail.__table__.c.min_users.server_default.arg.text == str(default)
    assert Guardrail.__table__.c.action.server_default.arg.text == "'alert'"


@pytest.mark.parametrize("schema", [ExperimentCreate, ExperimentUpdate])
def test_create_and_put_take_a_guardrail_and_fill_its_defaults(schema):
    body = (
        _create_body(_metric(guardrail={"max_harm_percent": 2}))
        if schema is ExperimentCreate
        else {"metrics": [_metric(guardrail={"max_harm_percent": 2})]}
    )
    (metric,) = schema.model_validate(body).metrics
    assert metric.guardrail.model_dump() == {
        "max_harm_percent": 2.0,
        "action": "alert",
        "min_users": 1000,
    }


@pytest.mark.parametrize(
    "guardrail, field, message",
    [
        (
            {"max_harm_percent": 2, "action": "roll_back"},
            "action",
            schemas.GUARDRAIL_ROLL_BACK_REFUSED,
        ),
        (
            {"max_harm_percent": -0.5},
            "max_harm_percent",
            "max_harm_percent must be a finite number from 0 to 100",
        ),
        (
            {"max_harm_percent": True},
            "max_harm_percent",
            "max_harm_percent must be a finite number from 0 to 100",
        ),
        (
            {"max_harm_percent": 2, "min_users": 1_000_001},
            "min_users",
            "min_users must be an integer from 100 to 1,000,000",
        ),
        (
            {"max_harm_percent": 2, "min_users": False},
            "min_users",
            "min_users must be an integer from 100 to 1,000,000",
        ),
        (
            {"max_harm_percent": 2, "min_users": 500.0},
            "min_users",
            "min_users must be an integer from 100 to 1,000,000",
        ),
    ],
)
def test_each_refusal_is_its_one_sentence(guardrail, field, message):
    with pytest.raises(ValidationError) as caught:
        MetricBase.model_validate(_metric(guardrail=guardrail))
    (error,) = caught.value.errors()
    assert error["loc"] == ("guardrail", field)
    assert error["msg"] == "Value error, " + message


@pytest.mark.parametrize(
    "value", [float("nan"), float("inf"), float("-inf"), "NaN", "Infinity", "1e400"]
)
def test_a_threshold_that_is_not_finite_is_refused_as_every_number_field(value):
    with pytest.raises(ValidationError) as caught:
        MetricBase.model_validate(_metric(guardrail={"max_harm_percent": value}))
    (error,) = caught.value.errors()
    assert (error["loc"], error["type"]) == (
        ("guardrail", "max_harm_percent"),
        "finite_number",
    )


@pytest.mark.parametrize("metric_type", ["revenue", "count", "duration", "custom"])
def test_a_mean_metric_s_guardrail_only_alerts(metric_type):
    with pytest.raises(ValidationError) as caught:
        MetricBase.model_validate(
            _metric(
                metric_type=metric_type,
                guardrail={"max_harm_percent": 2, "action": "pause"},
            )
        )
    (error,) = caught.value.errors()
    assert error["loc"] == ("guardrail",)
    assert error["msg"] == "Value error, " + schemas.GUARDRAIL_MEAN_METRIC_ALERT_ONLY
    taken = MetricBase.model_validate(
        _metric(metric_type=metric_type, guardrail={"max_harm_percent": 2})
    )
    assert taken.guardrail.action == "alert"


def test_a_guardrail_read_back_is_taken_and_anything_else_is_refused():
    read_back = {
        **GUARDRAIL,
        "state": "breached",
        "reason": None,
        "checked_at": "2026-12-01T00:00:00+00:00",
        "reading": {"margin": 1.0},
        "acted_at": None,
        "action_result": None,
    }
    assert GuardrailSettings.model_validate(read_back).model_dump() == GUARDRAIL
    assert set(schemas.GUARDRAIL_RESPONSE_ONLY_KEYS) == set(RESPONSE_KEYS) - set(
        GUARDRAIL
    )
    for key in ("alerted", "measured_stage_id", "max_harm_pct", "id"):
        with pytest.raises(ValidationError) as caught:
            GuardrailSettings.model_validate({**GUARDRAIL, key: 1})
        assert caught.value.errors()[0]["type"] == "extra_forbidden"


def test_a_refusal_quotes_nothing_that_was_sent():
    sent = "z" * 10_000
    for guardrail in (
        {"max_harm_percent": sent},
        {"max_harm_percent": 2, "min_users": sent},
    ):
        with pytest.raises(ValidationError) as caught:
            GuardrailSettings.model_validate(guardrail)
        (error,) = caught.value.errors()
        assert "zzz" not in error["msg"]


# --- the writers --------------------------------------------------------------------


def test_create_adds_the_guardrail_of_the_metric_that_has_one():
    db = MagicMock()
    _ids_on_flush(db)
    service = ExperimentService(db)
    body = ExperimentCreate.model_validate(
        _create_body(_metric(guardrail=GUARDRAIL), _metric(name="Signup"))
    )
    with patch.object(service, "_experiment_to_dict", return_value={}):
        service.create_experiment(body, uuid.uuid4())
    metrics = {m.name: m for m in _added(db, Metric)}
    (row,) = _added(db, Guardrail)
    assert row.metric_id == metrics["Checkout"].id is not None
    assert {k: getattr(row, k) for k in GUARDRAIL} == GUARDRAIL


@pytest.mark.regression
def test_a_draft_put_adds_the_guardrail_it_was_sent():
    """The update path pops the body's guardrail and writes it: a PUT that
    dropped it would leave the metric with none."""
    db = MagicMock()
    _ids_on_flush(db)
    service = ExperimentService(db)
    experiment = _source(_stored_metric())
    body = ExperimentUpdate.model_validate({"metrics": [_metric(guardrail=GUARDRAIL)]})
    with patch.object(service, "_experiment_to_dict", return_value={}):
        service.update_experiment(experiment, body)
    (metric,) = _added(db, Metric)
    (row,) = _added(db, Guardrail)
    assert row.metric_id == metric.id
    assert {k: getattr(row, k) for k in GUARDRAIL} == GUARDRAIL
    db.delete.assert_called_once_with(experiment.metric_definitions[0])


def test_a_put_without_a_guardrail_adds_none():
    db = MagicMock()
    service = ExperimentService(db)
    experiment = _source(_stored_metric())
    body = ExperimentUpdate.model_validate({"metrics": [_metric()]})
    with patch.object(service, "_experiment_to_dict", return_value={}):
        service.update_experiment(experiment, body)
    assert _added(db, Guardrail) == []


def test_a_clone_copies_the_definition_with_a_fresh_state():
    db = MagicMock()
    _ids_on_flush(db)
    service = ExperimentService(db)
    metric = _stored_metric()
    stored = _row(
        metric.id,
        state="breached",
        reason=None,
        reading={"margin": 1.0},
        alerted="breached",
        acted_at=datetime.now(timezone.utc),
        action_result="paused",
    )
    with (
        patch.object(service, "_experiment_to_dict", return_value={}),
        patch(
            "backend.app.services.experiment_service.guardrails_of",
            return_value={metric.id: stored},
        ),
    ):
        service.clone_experiment(_source(metric), uuid.uuid4())
    (clone,) = _added(db, Metric)
    (row,) = _added(db, Guardrail)
    assert row.metric_id == clone.id != metric.id
    assert {k: getattr(row, k) for k in GUARDRAIL} == GUARDRAIL
    for column in (
        "state",
        "reason",
        "reading",
        "alerted",
        "acted_at",
        "action_result",
    ):
        assert getattr(row, column) is None, column


# --- the answer ----------------------------------------------------------------------


def test_the_service_dict_answers_the_guardrail_and_its_last_check():
    metric = _stored_metric()
    checked = datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc)
    stored = _row(
        metric.id,
        state="not_measured",
        reason="too_few_users",
        checked_at=checked,
        reading={"margin": None},
        alerted="not_measured:too_few_users",
    )
    service = ExperimentService(MagicMock())
    (answered,) = service._experiment_to_dict(_source(metric), {metric.id: stored})[
        "metrics"
    ]
    assert list(answered["guardrail"]) == RESPONSE_KEYS
    assert answered["guardrail"]["checked_at"] == checked.isoformat()
    assert answered["guardrail"]["reason"] == "too_few_users"
    response = MetricResponse.model_validate(answered).model_dump()
    assert list(response["guardrail"]) == RESPONSE_KEYS
    (without,) = service._experiment_to_dict(_source(_stored_metric()), {})["metrics"]
    assert without["guardrail"] is None


def test_the_writers_never_read_a_relationship():
    """No model declares one: the guardrails are read by metric id."""
    assert not hasattr(Metric, "guardrail")
    assert not hasattr(Metric, "guardrails")
    assert eg.guardrails_of(MagicMock(), []) == {}
