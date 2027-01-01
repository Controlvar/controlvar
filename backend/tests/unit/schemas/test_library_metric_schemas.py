"""What the metric library's bodies take and refuse (#2213), DB-free.

A library metric's fields are copied into an experiment's metric, so each
takes what ``MetricBase``'s field of the same name takes: the conversion
window answers every value of the boundary set exactly as a metric's does,
and every copied column fits the metric's column. The name follows the
library's own rule: 1 to 100 characters, no control character, none of
``<``, ``>`` and ``&``, and not only spaces. The same on PostgreSQL, the
checks compared as the database prints them, is
``backend/tests/integration/api/test_metric_library_copies.py``. A taken
name is the name index's own refusal, told from any other integrity error by
its SQLSTATE and the index's name.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict

import pytest
from pydantic import ValidationError
from sqlalchemy import String
from sqlalchemy.exc import IntegrityError

from backend.app.models.experiment import Metric
from backend.app.models.experiment import MetricType as RowMetricType
from backend.app.models.library_metric import (
    ACTIVE_NAME_INDEX,
    TYPE_CHECK_SQL,
    LibraryMetric,
)
from backend.app.schemas.experiment import MetricBase, MetricType
from backend.app.schemas.library_metric import (
    COPIED_FIELDS,
    NAME_BLANK,
    NAME_REFUSED,
    LibraryMetricCreate,
    LibraryMetricUpdate,
    search_problem,
)
from backend.app.services.library_metric_service import is_name_taken

pytestmark = [pytest.mark.unit, pytest.mark.regression]

WINDOW = "conversion_window_hours"
#: The window's boundary set, sent to a library metric and to a metric.
WINDOWS = [0, 1, 8760, 8761, -1, 1.5, True, "24", None]
BOOKKEEPING = {"id", "created_at", "updated_at", "archived_at"}
#: Definition columns of both tables that no request sends as stored, so they
#: are not copied by name (#2599): the kind is the public type's, and
#: ``metric_type``, which is copied, carries it as answered. The delay, the
#: lookback and the definition are copied, the definition as answered (a
#: ratio's numerator and denominator or a funnel's steps, null for every
#: other type).
NOT_COPIED_YET = {"kind"}


def _body(**fields) -> Dict[str, Any]:
    return {"name": "Revenue", "event_name": "purchase", **fields}


def _answer(model, body):
    """None when *body* is taken, else its errors without input or url."""
    try:
        model.model_validate(body)
    except ValidationError as exc:
        return exc.errors(include_url=False, include_input=False)
    return None


def _messages(model, body):
    return [error["msg"] for error in _answer(model, body) or []]


# --- the copied fields --------------------------------------------------------


def test_the_copied_fields_are_the_library_s_definition_and_a_metric_s_columns():
    library = {c.name for c in LibraryMetric.__table__.columns}
    metric = {c.name for c in Metric.__table__.columns}
    assert set(COPIED_FIELDS) == library - BOOKKEEPING - NOT_COPIED_YET
    assert len(set(COPIED_FIELDS)) == len(COPIED_FIELDS)
    assert set(COPIED_FIELDS) <= metric
    assert set(COPIED_FIELDS) <= set(MetricBase.model_fields)


def test_a_column_not_copied_yet_is_no_field_a_request_sends():
    """A column stays out of ``COPIED_FIELDS`` only while no request can set
    it, on a metric or on a library metric; it is a column of both."""
    library = {c.name for c in LibraryMetric.__table__.columns}
    metric = {c.name for c in Metric.__table__.columns}
    assert NOT_COPIED_YET <= library & metric
    sent = NOT_COPIED_YET & (
        set(MetricBase.model_fields)
        | set(LibraryMetricCreate.model_fields)
        | set(LibraryMetricUpdate.model_fields)
    )
    assert sent == set(), f"a request sets it now, so it is copied: {sorted(sent)}"


@pytest.mark.parametrize("field", ["name", "event_name"])
def test_a_library_text_fits_the_metric_s_column(field):
    library = LibraryMetric.__table__.columns[field].type
    metric = Metric.__table__.columns[field].type
    assert isinstance(library, String) and isinstance(metric, String)
    assert library.length <= metric.length
    for model in (LibraryMetricCreate, LibraryMetricUpdate):
        bound = [
            m.max_length
            for m in model.model_fields[field].metadata
            if hasattr(m, "max_length")
        ]
        assert bound == [metric.length], (model.__name__, field, bound)


def test_the_library_s_types_are_a_metric_s():
    """The check's values and the stored enum's are one set; the request's
    are those, retention, a ratio and a funnel (#2599), each stored under one
    of them
    (``metric_definition.PUBLIC_TYPES``), so the check gains no value."""
    from backend.app.services.metric_definition import PUBLIC_TYPES

    values = {m.value for m in RowMetricType}
    assert {m.value for m in MetricType} == values | {
        "retention",
        "ratio",
        "funnel",
    }
    assert PUBLIC_TYPES["retention"][0].value in values
    assert PUBLIC_TYPES["ratio"][0].value in values
    assert PUBLIC_TYPES["funnel"][0].value in values
    assert all(f"'{value}'" in TYPE_CHECK_SQL for value in values)
    assert TYPE_CHECK_SQL.count("'") == 2 * len(values)


# --- the window: the same answers as a metric's --------------------------------


@pytest.mark.parametrize("value", WINDOWS, ids=repr)
def test_the_window_is_answered_as_a_metric_s(value):
    library = _answer(LibraryMetricCreate, _body(**{WINDOW: value}))
    update = _answer(LibraryMetricUpdate, {WINDOW: value})
    metric = _answer(MetricBase, _body(**{WINDOW: value}))
    assert library == update == metric
    if value in (1, 8760, None) and value is not True:
        assert library is None
    else:
        assert library is not None and library[0]["loc"] == (WINDOW,)


# --- the name ------------------------------------------------------------------


@pytest.mark.parametrize(
    "name, refused",
    [
        ("x" * 100, None),
        (" Revenue per user ", None),
        ("Revenue (EU) / day", None),
        ("x" * 101, "String should have at most 100 characters"),
        ("", "String should have at least 1 character"),
        ("Rev\x1fenue", NAME_REFUSED),
        ("Rev\x7fenue", NAME_REFUSED),
        ("Rev\tenue", NAME_REFUSED),
        ("a < b", NAME_REFUSED),
        ("a > b", NAME_REFUSED),
        ("Sales & returns", NAME_REFUSED),
        ("   ", NAME_BLANK),
    ],
    ids=repr,
)
@pytest.mark.parametrize("model", [LibraryMetricCreate, LibraryMetricUpdate])
def test_the_name_rule(model, name, refused):
    body = _body(name=name) if model is LibraryMetricCreate else {"name": name}
    messages = _messages(model, body)
    if refused is None:
        assert messages == []
    else:
        assert len(messages) == 1 and refused in messages[0], messages


@pytest.mark.parametrize("model", [LibraryMetricCreate, LibraryMetricUpdate])
def test_a_nul_in_a_text_field_is_refused_at_the_field(model):
    for field in ("name", "description", "event_name"):
        body = (
            {**_body(), field: "a\x00b"}
            if model is LibraryMetricCreate
            else {field: "a\x00b"}
        )
        (error,) = _answer(model, body)
        assert error["loc"] == (field,), error


def test_the_name_refusals_are_fixed_sentences():
    """Each refusal is one of two sentences, whatever the name."""
    for name in ("Sales & returns", "Rev\x1fenue", "   ", "<b>"):
        (message,) = _messages(LibraryMetricCreate, _body(name=name))
        assert message in (NAME_REFUSED, NAME_BLANK)


# --- what a body takes ---------------------------------------------------------


@pytest.mark.parametrize(
    "field, value",
    [
        ("event_value_path", "value"),
        ("is_primary", True),
        ("aggregation_method", "sum"),
        ("minimum_sample_size", 100),
        ("expected_effect", 0.1),
        ("library_metric_id", None),
        ("archived", True),
    ],
)
def test_a_field_the_library_does_not_have_answers_422_on_create(field, value):
    (error,) = _answer(LibraryMetricCreate, _body(**{field: value}))
    assert (error["type"], error["loc"]) == ("extra_forbidden", (field,))


def test_create_takes_the_defaults_a_metric_has():
    made = LibraryMetricCreate.model_validate(_body())
    assert made.metric_type == MetricType.CONVERSION
    assert made.lower_is_better is False
    assert made.description is None and made.conversion_window_hours is None
    assert MetricBase.model_fields["metric_type"].default == MetricType.CONVERSION
    assert MetricBase.model_fields["lower_is_better"].default is False


@pytest.mark.parametrize(
    "field", ["name", "event_name", "metric_type", "lower_is_better", "archived"]
)
def test_null_is_refused_where_a_field_has_no_empty_value(field):
    (error,) = _answer(LibraryMetricUpdate, {field: None})
    assert error["loc"] == (field,)
    assert (error["type"], error["msg"]) == ("value_error", f"{field} cannot be null")


@pytest.mark.parametrize(
    "field", ["description", WINDOW, "delay_hours", "lookback_hours", "definition"]
)
def test_null_clears_a_field_that_has_an_empty_value(field):
    change = LibraryMetricUpdate.model_validate({field: None})
    assert change.model_dump(exclude_unset=True) == {field: None}


def test_an_empty_change_sets_nothing():
    assert LibraryMetricUpdate.model_validate({}).model_dump(exclude_unset=True) == {}


def test_update_refuses_a_field_the_library_does_not_have():
    (error,) = _answer(LibraryMetricUpdate, {"is_primary": True})
    assert (error["type"], error["loc"]) == ("extra_forbidden", ("is_primary",))


@pytest.mark.parametrize(
    "search, refused",
    [("rev", False), ("100%_\\", False), ("a\x00b", True), ("a\x1fb", True)],
    ids=repr,
)
def test_search_refuses_a_control_character(search, refused):
    assert (search_problem(search) is not None) == refused


# --- the name index's refusal -------------------------------------------------


def _refusal(pgcode: str, constraint_name: str) -> IntegrityError:
    """An integrity error as the driver raises it: the SQLSTATE and the
    constraint's name on the driver's exception, and no message text."""
    orig = SimpleNamespace(
        pgcode=pgcode, diag=SimpleNamespace(constraint_name=constraint_name)
    )
    return IntegrityError("INSERT INTO library_metrics", {}, orig)


@pytest.mark.parametrize(
    "pgcode, constraint_name, taken",
    [
        # The name index refusing a write: the one taken name.
        ("23505", ACTIVE_NAME_INDEX, True),
        # Another unique constraint (the primary key, say): not a taken name.
        ("23505", "library_metrics_pkey", False),
        # The index's name with another SQLSTATE (a check): not a taken name.
        ("23514", ACTIVE_NAME_INDEX, False),
    ],
)
def test_a_taken_name_is_the_name_index_s_unique_violation_only(
    pgcode, constraint_name, taken
):
    assert is_name_taken(_refusal(pgcode, constraint_name)) is taken
