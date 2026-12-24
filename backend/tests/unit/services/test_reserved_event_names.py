"""Event names that start with ``reserved::`` are refused where every event is built.

``EventService.build_event`` refuses an event whose ``event_type`` or
``event_name``, as it would be stored, starts with the reserved prefix. The
comparison is exact: case-sensitive, not trimmed, and only at the start of the
name. The refusal is a ``ValueError`` with a fixed sentence naming the field,
which the tracking routes answer with (see
``backend/tests/integration/api/test_tracking_reserved_event_names.py``).

The prefix is written out here, not imported, so a change to the constant
fails ``test_the_prefix_is_the_published_one``: the docs and the API
contract name it.
"""

from __future__ import annotations

import uuid

import pytest

from backend.app.models.event import RESERVED_EVENT_NAME_PREFIX, Event, EventType
from backend.app.schemas.tracking import EventFields, EventRequest, UntaggedEventCreate
from backend.app.services.event_matching import EXPOSURE_EVENT_TYPES
from backend.app.services.event_service import EventService

pytestmark = [pytest.mark.unit, pytest.mark.regression]

#: The published prefix, as the docs and the API contract give it.
PREFIX = "reserved::"


def _refusal(field: str) -> str:
    return (
        f"{field} must not start with 'reserved::'; "
        "event names that start with it are reserved"
    )


def _build(event_type, event_name=None):
    return EventService.build_event(
        {"user_id": "u-1", "event_type": event_type, "event_name": event_name},
        allow_untagged=True,
    )


def test_the_prefix_is_the_published_one():
    assert RESERVED_EVENT_NAME_PREFIX == PREFIX


@pytest.mark.parametrize(
    "event_name",
    [f"{PREFIX}{uuid.uuid4()}", PREFIX],
    ids=["prefix-and-uuid", "prefix-alone"],
)
def test_an_event_name_that_starts_with_the_prefix_is_refused(event_name):
    with pytest.raises(ValueError) as refused:
        _build("purchase", event_name)
    # A fixed sentence, so the name sent is not in it.
    assert str(refused.value) == _refusal("event_name")


@pytest.mark.parametrize(
    "event_type",
    [f"{PREFIX}{uuid.uuid4()}", PREFIX],
    ids=["prefix-and-uuid", "prefix-alone"],
)
def test_an_event_type_that_starts_with_the_prefix_is_refused(event_type):
    """With an ordinary ``event_name``, and with none (stored as given)."""
    for event_name in ("purchase", None):
        with pytest.raises(ValueError) as refused:
            _build(event_type, event_name)
        assert str(refused.value) == _refusal("event_type")


def test_the_type_is_named_when_the_type_and_the_name_both_start_with_it():
    """The tracking routes store ``event_name or event_type``: an event sent
    with only a reserved ``event_type`` reaches here with both."""
    name = f"{PREFIX}{uuid.uuid4()}"
    with pytest.raises(ValueError) as refused:
        _build(name, name)
    assert str(refused.value) == _refusal("event_type")


def test_the_tracking_schema_reaches_the_refusal():
    """The model the tracking routes build is refused like a mapping."""
    data = UntaggedEventCreate(
        user_id="u-1", event_type="click", event_name=f"{PREFIX}{uuid.uuid4()}"
    )
    with pytest.raises(ValueError) as refused:
        EventService.build_event(data, allow_untagged=True)
    assert str(refused.value) == _refusal("event_name")


ACCEPTED = [
    pytest.param(f"x{PREFIX}{uuid.uuid4()}", id="prefix-in-the-middle"),
    pytest.param(f"{uuid.uuid4()}{PREFIX}", id="prefix-at-the-end"),
    pytest.param(f"{PREFIX.upper()}{uuid.uuid4()}", id="upper-case"),
    pytest.param(f"Reserved::{uuid.uuid4()}", id="capitalised"),
    pytest.param(f" {PREFIX}{uuid.uuid4()}", id="leading-space"),
    pytest.param(f"reserved:{uuid.uuid4()}", id="one-colon"),
    pytest.param("reserved", id="the-word-alone"),
]


@pytest.mark.parametrize("name", ACCEPTED)
def test_a_name_that_does_not_start_with_the_prefix_is_built_unchanged(name):
    as_name = _build("click", name)
    assert (as_name.event_type, as_name.event_name) == ("click", name)
    as_type = _build(name, name)
    assert (as_type.event_type, as_type.event_name) == (name, name)


@pytest.mark.parametrize(
    "event_type,event_name",
    [(t.value, None) for t in EventType]
    + [
        (EventType.EXPOSURE.value, "variant_exposure"),
        (EventType.CONVERSION.value, "purchase"),
    ]
    + [(t, t) for t in EXPOSURE_EVENT_TYPES],
)
def test_the_servers_own_event_names_are_built(event_type, event_name):
    event = _build(event_type, event_name)
    assert isinstance(event, Event)
    assert (event.event_type, event.event_name) == (event_type, event_name)


def test_an_event_with_no_type_is_built_as_custom():
    assert _build(None).event_type == EventType.CUSTOM.value


def test_the_prefix_and_a_uuid_fit_every_event_name_field():
    """Each column and tracking field that holds an event type or name takes
    the prefix followed by a UUID's 36 characters."""
    longest = len(PREFIX) + len(str(uuid.uuid4()))
    limits = {
        "events.event_type": Event.__table__.c.event_type.type.length,
        "events.event_name": Event.__table__.c.event_name.type.length,
        "EventRequest.event_type": _max_length(EventRequest, "event_type"),
        "EventRequest.event_name": _max_length(EventRequest, "event_name"),
        "EventFields.event_type": _max_length(EventFields, "event_type"),
        "EventFields.event_name": _max_length(EventFields, "event_name"),
    }
    assert all(isinstance(limit, int) for limit in limits.values()), limits
    assert {k: v for k, v in limits.items() if v < longest} == {}


def _max_length(model, field: str):
    for item in model.model_fields[field].metadata:
        if getattr(item, "max_length", None) is not None:
            return item.max_length
    return None
