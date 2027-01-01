"""``metric_definition``: how a metric's definition is stored, answered and
copied (#2599).

* One mapping from a public type to its stored label and kind, the API's
  types exactly (``test_the_mapping_is_the_api_s_types``).
* A metric with a kind, a delay or a lookback stores the placeholder, built
  from the row's own id, with its event in its definition; any other stores
  its event and no definition.
* The answer never returns the placeholder and never raises: the
  definition's event, or ``""`` beside ``metric_definition_lost`` when the
  definition is gone.
* A copy carries the definition as stored and builds the placeholder again
  from the copy's id; a lost definition stays lost.
* A draft's save keeps the windows a metric leaves out, from the stored
  metric of the same name, and null clears them.
* The window rules, each with its field.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from backend.app.models.event import RESERVED_EVENT_NAME_PREFIX
from backend.app.models.experiment import MetricType
from backend.app.schemas.experiment import MetricType as ApiMetricType
from backend.app.services import metric_definition as md

pytestmark = pytest.mark.unit


def _row(**fields):
    values = {
        "id": uuid.uuid4(),
        "event_name": "purchase",
        "metric_type": MetricType.CONVERSION,
        "kind": None,
        "definition": None,
        "delay_hours": None,
        "lookback_hours": None,
        "conversion_window_hours": None,
    }
    values.update(fields)
    return SimpleNamespace(**values)


@pytest.mark.regression
def test_the_mapping_is_the_api_s_types():
    """Every public type has one entry, and retention and a ratio (#2599)
    are the only ones with a kind: stored as a conversion and a count, so no
    enum label is added."""
    assert set(md.PUBLIC_TYPES) == {member.value for member in ApiMetricType}
    kinds = {name: kind for name, (_, kind) in md.PUBLIC_TYPES.items() if kind}
    assert kinds == {"retention": "retention", "ratio": "ratio"}
    assert md.stored_as("retention") == (MetricType.CONVERSION, "retention")
    assert md.stored_as(ApiMetricType.RETENTION) == (MetricType.CONVERSION, "retention")
    assert md.stored_as("ratio") == (MetricType.COUNT, "ratio")
    assert md.stored_as(ApiMetricType.RATIO) == (MetricType.COUNT, "ratio")
    assert md.stored_as("REVENUE") == (MetricType.REVENUE, None)
    assert md.stored_as(None) == (MetricType.CONVERSION, None)
    assert md.stored_as("funnel") is None
    for label, _ in md.PUBLIC_TYPES.values():
        assert label in MetricType


@pytest.mark.regression
@pytest.mark.parametrize(
    "kind,delay,lookback",
    [("retention", 24, None), (None, 48, None), (None, None, 168)],
)
def test_a_new_setting_stores_the_placeholder_from_the_row_s_own_id(
    kind, delay, lookback
):
    row = _row(id=None, event_name=None)
    md.store(row, kind=kind, event_name="visit", delay=delay, lookback=lookback)
    assert row.id is not None
    assert row.event_name == f"{RESERVED_EVENT_NAME_PREFIX}metric:{row.id}"
    assert len(row.event_name) <= 100
    assert row.definition == {"event_name": "visit"}
    assert (row.kind, row.delay_hours, row.lookback_hours) == (kind, delay, lookback)
    assert md.public_event(row) == "visit"
    assert not md.definition_lost(row)


def test_no_new_setting_stores_the_event_and_no_definition():
    row = _row(event_name=None, definition={"event_name": "stale"})
    md.store(row, kind=None, event_name="visit", delay=None, lookback=None)
    assert (row.event_name, row.definition) == ("visit", None)
    assert md.public_event(row) == "visit"


@pytest.mark.regression
def test_the_answer_never_returns_the_placeholder():
    """The public event of a placeholder is the definition's first event
    (``event_name``, a numerator's, a funnel's first step), ``""`` when it
    names none or the definition is gone; the public type is the kind."""
    placeholder = md.placeholder(uuid.uuid4())
    for definition, event in (
        ({"event_name": "visit"}, "visit"),
        ({"numerator": {"event_name": "order"}, "denominator": "visit"}, "order"),
        ({"numerator": "order", "denominator": "visit"}, "order"),
        ({"steps": ["view", "cart", "buy"]}, "view"),
        ({"steps": [{"event_name": "view"}]}, "view"),
        ({}, md.LOST_EVENT_NAME),
        (None, md.LOST_EVENT_NAME),
    ):
        row = _row(event_name=placeholder, definition=definition)
        assert md.public_event(row) == event, definition
        assert not md.public_event(row).startswith(RESERVED_EVENT_NAME_PREFIX)
    lost = _row(event_name=placeholder)
    assert md.definition_lost(lost)
    assert md.answer_fields(lost)["unavailable_reason"] == md.DEFINITION_LOST
    retention = _row(event_name=placeholder, kind="retention", definition={})
    assert md.public_type(retention) == "retention"
    assert md.public_type(_row(metric_type=MetricType.COUNT)) == "count"
    assert md.public_type({"metric_type": "revenue"}) == "revenue"


def test_a_lost_definition_is_keyed_on_the_placeholder_never_on_kind():
    """A delayed conversion has no kind and is not lost; a row with a kind
    and its real event name is not lost either."""
    delayed = _row(
        event_name=md.placeholder(uuid.uuid4()),
        definition={"event_name": "purchase"},
        delay_hours=24,
    )
    assert not md.definition_lost(delayed)
    assert not md.definition_lost(_row(kind="retention"))


@pytest.mark.regression
def test_a_copy_carries_the_definition_and_builds_its_own_placeholder():
    source = _row(
        event_name=md.placeholder(uuid.uuid4()),
        kind="retention",
        definition={"event_name": "visit"},
        delay_hours=168,
        conversion_window_hours=24,
    )
    target = SimpleNamespace(id=uuid.uuid4())
    md.copy_definition(source, target)
    assert target.event_name == md.placeholder(target.id) != source.event_name
    assert (target.kind, target.definition, target.delay_hours) == (
        "retention",
        {"event_name": "visit"},
        168,
    )
    assert target.definition is not source.definition
    plain = SimpleNamespace(id=uuid.uuid4())
    md.copy_definition(_row(), plain)
    assert (plain.event_name, plain.kind, plain.definition) == ("purchase", None, None)
    lost = SimpleNamespace(id=uuid.uuid4())
    md.copy_definition(_row(event_name=md.placeholder(uuid.uuid4())), lost)
    assert md.definition_lost(lost)


@pytest.mark.regression
def test_a_draft_save_keeps_the_windows_it_leaves_out_and_null_clears_them():
    stored = _row(delay_hours=24, lookback_hours=None)
    assert md.carried_over({"name": "m"}, stored)["delay_hours"] == 24
    assert (
        md.carried_over({"name": "m", "delay_hours": None}, stored)["delay_hours"]
        is None
    )
    assert (
        md.carried_over({"name": "m", "delay_hours": 48}, stored)["delay_hours"] == 48
    )
    assert "delay_hours" not in md.carried_over({"name": "m"}, None)


@pytest.mark.parametrize(
    "data,kind,guardrail,expected",
    [
        ({}, "retention", False, ("delay_hours", md.RETENTION_NEEDS_DELAY)),
        (
            {"delay_hours": 24},
            "retention",
            False,
            ("conversion_window_hours", md.RETENTION_NEEDS_WINDOW),
        ),
        (
            {"delay_hours": 24, "conversion_window_hours": 24, "lookback_hours": 1},
            "retention",
            False,
            ("lookback_hours", md.RETENTION_NO_LOOKBACK),
        ),
        (
            {"lookback_hours": 24, "conversion_window_hours": 24},
            None,
            False,
            ("lookback_hours", md.LOOKBACK_WITH_WINDOW),
        ),
        ({"delay_hours": 24}, None, True, ("guardrail", md.GUARDRAIL_WITH_WINDOWS)),
        ({"lookback_hours": 24}, None, True, ("guardrail", md.GUARDRAIL_WITH_WINDOWS)),
        ({"delay_hours": 24, "conversion_window_hours": 24}, "retention", False, None),
        ({"delay_hours": 24, "conversion_window_hours": 24}, None, False, None),
        ({"lookback_hours": 168}, None, False, None),
        ({}, None, True, None),
    ],
)
def test_the_window_rules(data, kind, guardrail, expected):
    assert md.window_problem(data, kind, guardrail) == expected


def test_the_open_window_span():
    assert md.open_window_hours(_row()) is None
    assert md.open_window_hours(_row(conversion_window_hours=24)) == 24
    assert md.open_window_hours(_row(delay_hours=48)) == 48
    assert md.open_window_hours(_row(delay_hours=48, conversion_window_hours=24)) == 72
    assert md.open_window_hours(_row(lookback_hours=24)) is None


# ---------------------------------------------------------------------------
# A ratio's definition (#2599)
# ---------------------------------------------------------------------------

REVENUE_PER_ORDER = {
    "numerator": {"event_name": "purchase", "value": "sum"},
    "denominator": {"event_name": "purchase", "value": "count"},
}


@pytest.mark.regression
def test_a_ratio_stores_its_sides_and_the_placeholder_and_answers_its_numerator():
    """A ratio is stored as a count with its kind, its numerator and
    denominator as its definition, and the placeholder from its own id; it
    answers the numerator's event, its public type and its definition, never
    the placeholder (the response function, C2)."""
    row = _row(id=None, event_name=None, metric_type=MetricType.COUNT)
    md.store(
        row,
        kind="ratio",
        event_name="purchase",
        delay=None,
        lookback=None,
        definition=REVENUE_PER_ORDER,
    )
    assert row.event_name == md.placeholder(row.id)
    assert row.definition == REVENUE_PER_ORDER
    assert row.definition is not REVENUE_PER_ORDER
    assert md.public_event(row) == "purchase"
    assert md.public_type(row) == "ratio"
    assert md.public_definition(row) == REVENUE_PER_ORDER
    assert md.ratio_sides(row) == (("purchase", "sum"), ("purchase", "count"))
    assert md.answer_fields(row)["definition"] == REVENUE_PER_ORDER
    # Every other type answers no definition, its stored one included.
    delayed = _row(
        event_name=md.placeholder(uuid.uuid4()),
        definition={"event_name": "visit"},
        delay_hours=24,
    )
    assert md.public_definition(delayed) is None
    assert md.answer_fields(delayed)["definition"] is None


def test_a_copy_carries_a_ratio_s_definition_unresolved():
    source = _row(
        event_name=md.placeholder(uuid.uuid4()),
        metric_type=MetricType.COUNT,
        kind="ratio",
        definition=REVENUE_PER_ORDER,
    )
    target = _row(event_name=None)
    md.copy_definition(source, target)
    assert target.kind == "ratio"
    assert target.definition == REVENUE_PER_ORDER
    assert target.definition is not source.definition
    assert target.event_name == md.placeholder(target.id)


@pytest.mark.regression
def test_a_draft_save_carries_a_ratio_s_definition_only_while_it_stays_a_ratio():
    """A ratio sent without its definition keeps the stored ratio's (the
    type unchanged); a definition sent wins; a type change carries nothing,
    and a single-event metric never takes one over (#2599, C3)."""
    stored = _row(
        event_name=md.placeholder(uuid.uuid4()),
        metric_type=MetricType.COUNT,
        kind="ratio",
        definition=REVENUE_PER_ORDER,
    )
    sent = {"name": "RPO", "metric_type": "ratio", "event_name": "purchase"}
    assert md.carried_over(sent, stored)["definition"] == REVENUE_PER_ORDER
    other = {
        "numerator": {"event_name": "refund", "value": "sum"},
        "denominator": {"event_name": "purchase", "value": "count"},
    }
    assert md.carried_over({**sent, "definition": other}, stored)["definition"] == (
        other
    )
    assert "definition" not in md.carried_over({**sent, "metric_type": "count"}, stored)
    assert "definition" not in md.carried_over(sent, _row())
    assert md.carried_over({**sent, "definition": None}, stored)["definition"] is None


@pytest.mark.regression
@pytest.mark.parametrize(
    "data,kind,expected",
    [
        (
            {"event_name": "purchase", "definition": REVENUE_PER_ORDER},
            "ratio",
            None,
        ),
        ({"event_name": "purchase"}, "ratio", ("definition", None)),
        (
            {"event_name": "purchase", "definition": None},
            "ratio",
            ("definition", None),
        ),
        (
            {
                "event_name": "purchase",
                "definition": {
                    "numerator": {"event_name": "purchase", "value": "sum"},
                    "denominator": {"event_name": "purchase", "value": "sum"},
                },
            },
            "ratio",
            ("definition", md.RATIO_SIDES_EQUAL),
        ),
        (
            {"event_name": "order", "definition": REVENUE_PER_ORDER},
            "ratio",
            ("event_name", md.RATIO_EVENT_MISMATCH),
        ),
        (
            {"event_name": "purchase", "definition": REVENUE_PER_ORDER},
            None,
            ("definition", md.DEFINITION_ONLY_FOR_RATIO),
        ),
        (
            {"event_name": "purchase", "definition": REVENUE_PER_ORDER},
            "retention",
            ("definition", md.DEFINITION_ONLY_FOR_RATIO),
        ),
        ({"event_name": "purchase"}, None, None),
        ({"event_name": "purchase", "definition": None}, "retention", None),
    ],
)
def test_the_definition_rules(data, kind, expected):
    """A ratio needs two sides that differ and sends its numerator's event;
    no other type sends a definition."""
    if expected is not None and expected[1] is None:
        expected = (expected[0], md.RATIO_NEEDS_DEFINITION)
    assert md.definition_problem(data, kind) == expected


def test_a_ratio_side_with_a_placeholder_or_an_unknown_value_is_no_side():
    for side in (
        {"event_name": md.placeholder(uuid.uuid4()), "value": "count"},
        {"event_name": "purchase", "value": "mean"},
        {"event_name": "", "value": "count"},
        "purchase",
    ):
        row = _row(
            kind="ratio",
            definition={
                "numerator": side,
                "denominator": REVENUE_PER_ORDER["numerator"],
            },
        )
        assert md.ratio_sides(row) is None, side
        assert md.public_definition(row) is None, side


@pytest.mark.regression
@pytest.mark.parametrize(
    "lead, expected",
    [
        # As a request sends the lead.
        ({"metric_type": "conversion"}, False),
        ({"metric_type": "conversion", "delay_hours": 24}, True),
        ({"metric_type": "conversion", "lookback_hours": 24}, True),
        ({"metric_type": "retention", "delay_hours": 168}, True),
        ({"metric_type": "ratio", "definition": REVENUE_PER_ORDER}, False),
        ({"metric_type": "ratio", "delay_hours": 24}, True),
        ({"metric_type": "ratio", "lookback_hours": 24}, True),
        # As a row stores it.
        (_row(metric_type=MetricType.COUNT, kind="ratio"), False),
        (_row(metric_type=MetricType.COUNT, kind="ratio", delay_hours=24), True),
        (_row(metric_type=MetricType.COUNT, kind="ratio", lookback_hours=24), True),
        (_row(kind="retention", delay_hours=168), True),
        (_row(delay_hours=24), True),
        (_row(), False),
    ],
)
def test_a_ratio_s_kind_alone_does_not_hold_a_new_setting(lead, expected):
    """The predicate behind the absolute target's and the ROPE's refusals:
    a ratio's kind alone is not a new setting (an earlier release reads a
    ratio as a count, zero with no spread, which neither meets), but its
    delay or lookback is, as a retention metric and any delay or lookback
    are (#2599)."""
    assert md.holds_a_new_setting(lead) is expected
