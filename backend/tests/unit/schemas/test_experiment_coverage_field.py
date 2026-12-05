"""``coverage_percentage`` on a create, an update and the response (#1932).

A whole number from 1 to 100, 100 when a create leaves it out. Anything else
is refused at the field in its own words: 0 (and below) with
``COVERAGE_BELOW_ONE_ERROR``, which says to pause instead, and 101, 10.5,
10.0, "10", true and NaN with ``COVERAGE_ERROR``. Null is ``int_type`` with
that text on a create and ``null_not_allowed`` on an update. Values are read
with ``json.loads``, as the API reads a body, so 10.0 and NaN reach the schema
as JSON gives them. The descriptions start with "Beta.", as
``balance_within``'s do.

Who may change it and when is the update route's rule:
``backend/tests/integration/api/test_experiment_coverage_changes.py``.
"""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from backend.app.main import app
from backend.app.schemas.experiment import (
    COVERAGE_BELOW_ONE_ERROR,
    COVERAGE_ERROR,
    ExperimentCreate,
    ExperimentDetailResponse,
    ExperimentResponse,
    ExperimentUpdate,
)

pytestmark = [pytest.mark.unit]

#: The smallest valid create body; the field under test is added to it.
CREATE = {
    "name": "Coverage",
    "variants": [
        {"name": "control", "is_control": True, "traffic_allocation": 50},
        {"name": "treatment", "is_control": False, "traffic_allocation": 50},
    ],
    "metrics": [{"name": "Buy", "event_name": "buy"}],
}

#: (the value as JSON text, the error type, the message)
REFUSED = [
    ("0", "greater_than_equal", COVERAGE_BELOW_ONE_ERROR),
    ("-1", "greater_than_equal", COVERAGE_BELOW_ONE_ERROR),
    ("101", "less_than_equal", COVERAGE_ERROR),
    ("10.5", "int_type", COVERAGE_ERROR),
    ("10.0", "int_type", COVERAGE_ERROR),
    ('"10"', "int_type", COVERAGE_ERROR),
    ("true", "int_type", COVERAGE_ERROR),
    ("NaN", "int_type", COVERAGE_ERROR),
    ("{}", "int_type", COVERAGE_ERROR),
    ("[]", "int_type", COVERAGE_ERROR),
]
IDS = [raw for raw, _type, _msg in REFUSED]


def _create(raw: str):
    body = json.dumps({**CREATE, "coverage_percentage": "@"}).replace('"@"', raw)
    return ExperimentCreate.model_validate(json.loads(body))


def _update(raw: str):
    return ExperimentUpdate.model_validate(
        json.loads('{"coverage_percentage": %s}' % raw)
    )


def _errors(caught):
    return [
        (e["type"], e["loc"], e["msg"]) for e in caught.value.errors(include_url=False)
    ]


def test_a_create_without_it_stores_100():
    created = ExperimentCreate.model_validate(CREATE)

    assert created.coverage_percentage == 100
    assert ExperimentCreate.model_fields["coverage_percentage"].default == 100


@pytest.mark.parametrize("value", [1, 10, 37, 100])
def test_a_whole_number_from_1_to_100_is_kept(value):
    assert _create(str(value)).coverage_percentage == value
    assert _update(str(value)).coverage_percentage == value
    assert _update(str(value)).model_dump(exclude_unset=True) == {
        "coverage_percentage": value
    }


@pytest.mark.regression
@pytest.mark.parametrize("raw, error_type, message", REFUSED, ids=IDS)
def test_a_create_refuses_every_other_value_in_the_fields_words(
    raw, error_type, message
):
    with pytest.raises(ValidationError) as caught:
        _create(raw)

    assert _errors(caught) == [(error_type, ("coverage_percentage",), message)]


@pytest.mark.regression
@pytest.mark.parametrize("raw, error_type, message", REFUSED, ids=IDS)
def test_an_update_refuses_every_other_value_in_the_fields_words(
    raw, error_type, message
):
    with pytest.raises(ValidationError) as caught:
        _update(raw)

    assert _errors(caught) == [(error_type, ("coverage_percentage",), message)]


def test_zero_says_to_pause_instead():
    assert COVERAGE_BELOW_ONE_ERROR == (
        "Coverage must be at least 1. To stop enrolling users, pause the experiment."
    )
    assert COVERAGE_ERROR == "Coverage must be a whole number from 1 to 100."


@pytest.mark.regression
def test_null_is_int_type_on_a_create_and_null_not_allowed_on_an_update():
    with pytest.raises(ValidationError) as on_create:
        _create("null")
    with pytest.raises(ValidationError) as on_update:
        _update("null")

    assert _errors(on_create) == [
        ("int_type", ("coverage_percentage",), COVERAGE_ERROR)
    ]
    assert _errors(on_update) == [
        (
            "null_not_allowed",
            ("coverage_percentage",),
            "coverage_percentage cannot be null",
        )
    ]


def test_an_update_that_leaves_it_out_does_not_send_it():
    update = ExperimentUpdate.model_validate({"name": "n"})

    assert "coverage_percentage" not in update.model_fields_set
    assert "coverage_percentage" not in update.model_dump(exclude_unset=True)


@pytest.mark.regression
def test_a_response_without_it_reads_100_and_a_stored_value_is_kept():
    """A detail cached before the field existed has no such key: it still
    reads, as 100, which every row held then. A stored value is never
    replaced by the default."""
    detail = {
        "id": "8a6e0804-2bd0-4672-b79d-d97027f9071a",
        "name": "Cached",
        "experiment_type": "a_b",
        "status": "active",
        "created_at": "2026-12-01T00:00:00Z",
        "updated_at": "2026-12-01T00:00:00Z",
        "variants": [],
        "metrics": [],
    }

    cached = ExperimentDetailResponse.model_validate_json(json.dumps(detail))
    stored = ExperimentResponse.model_validate({**detail, "coverage_percentage": 37})

    assert cached.coverage_percentage == 100
    assert stored.coverage_percentage == 37


@pytest.mark.parametrize(
    "model", [ExperimentCreate, ExperimentUpdate, ExperimentResponse]
)
def test_the_description_says_beta_first(model):
    description = model.model_fields["coverage_percentage"].description

    assert description.startswith("Beta. Traffic coverage: ")
    assert "`coverage`" in description


def test_the_openapi_schema_is_a_whole_number_from_1_to_100():
    schemas = app.openapi()["components"]["schemas"]
    create = schemas["ExperimentCreate"]["properties"]["coverage_percentage"]
    update = schemas["ExperimentUpdate"]["properties"]["coverage_percentage"]
    response = schemas["ExperimentResponse"]["properties"]["coverage_percentage"]

    for prop in (create, update):
        assert (prop["type"], prop["minimum"], prop["maximum"]) == ("integer", 1, 100)
        assert "anyOf" not in prop
    assert create["default"] == 100
    assert (response["type"], response["default"]) == ("integer", 100)
    assert "coverage_percentage" not in schemas["ExperimentResponse"].get(
        "required", []
    )
    for prop in (create, update, response):
        assert prop["description"].startswith("Beta. ")
    assert "only when it is the one field sent" in update["description"]
