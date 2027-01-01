"""
Tracking schema models for validation and serialization.

This module defines Pydantic models for tracking-related data structures.
These models are used for experiment assignment and event tracking.
"""

import math
from datetime import datetime
from typing import Annotated, Any, Dict, List, Optional

from pydantic import (
    UUID4,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_core import InitErrorDetails, PydanticCustomError

from backend.app.core.context_limits import compact_size, nested_deeper_than
from backend.app.core.finite_json import (
    FINITE_NUMBER_MESSAGE,
    FINITE_NUMBER_TYPE,
    first_non_finite,
)
from backend.app.schemas.storable_text import StorableTextModel

#: The longest ``event_id`` an event may carry (#1543).
EVENT_ID_MAX_LENGTH = 255


def _no_event_id_when_empty(value: Any) -> Any:
    """``""`` means no ``event_id``, as ``null`` and an absent field do."""
    return None if value == "" else value


#: The ``event_id`` an event sent to ``/tracking/track``, ``/tracking/batch``
#: or ``/tracking/events`` may carry (#1543). A JSON string of at most 255
#: characters, compared exactly (case-sensitive, not trimmed). ``""`` becomes
#: ``None``. Anything else -- a number, a longer string, and (through
#: ``StorableTextModel``) NUL or a lone surrogate -- is refused with 422.
EventId = Annotated[
    # The length is the string's own constraint, so it never meets the None
    # that "" becomes.
    Optional[Annotated[str, StringConstraints(max_length=EVENT_ID_MAX_LENGTH)]],
    BeforeValidator(_no_event_id_when_empty),
    Field(
        description=(
            "Names one occurrence of the event. An event sent again with the "
            "same event_id, user, experiment, flag and event name is stored "
            "once: the later one is answered as a duplicate and writes nothing. "
            "At most 255 characters, compared exactly; an empty string or null "
            "means none."
        ),
    ),
]


class EventFields(BaseModel):
    """The fields of an event, with no rule about which keys it names.

    ``EventBase`` adds the rule that an event names an experiment or a flag;
    ``UntaggedEventCreate`` and ``EventResponse`` do not carry it (#217).
    """

    event_name: str = Field(..., min_length=1, max_length=100)
    event_type: str = Field("custom", min_length=1, max_length=100)
    user_id: Optional[str] = Field(None, max_length=255)
    session_id: Optional[str] = Field(None, max_length=255)
    experiment_id: Optional[str] = Field(None, max_length=255)
    feature_flag_id: Optional[str] = Field(None, max_length=255)
    variant_id: Optional[str] = Field(None, max_length=255)
    value: Optional[float] = None
    # Free-form event attributes; ``properties`` is the name used by the
    # tracking endpoints and services, ``metadata`` is kept for callers
    # that already send it.  EventService.build_event accepts either.
    properties: Optional[Dict[str, Any]] = None
    metadata: Optional[Dict[str, Any]] = None
    timestamp: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)

    @field_validator("properties", "metadata", mode="before")
    @classmethod
    def parse_json_string(cls, v: Any, info: ValidationInfo) -> Any:
        """Accept a JSON-encoded string for the free-form attribute fields.

        The decoded value is held to the rule a JSON request body is held to
        (#1630, ``backend/app/core/finite_json.py``): NaN, an infinity or a
        number too large for a double is refused with ``finite_number`` at
        its place inside the field.
        """
        if isinstance(v, str):
            import json

            try:
                decoded = json.loads(v) if v.strip() else None
            except json.JSONDecodeError as exc:
                raise ValueError(f"must be a JSON object: {exc}") from exc
            except RecursionError:
                # Nested past the parser's own limit: far past the depth
                # limit, so the same refusal as any other over-deep value.
                raise ValueError(
                    f"{info.field_name} must not be nested more than "
                    f"{EVENT_METADATA_MAX_DEPTH} levels deep"
                ) from None
            path = first_non_finite(decoded)
            if path is not None:
                raise ValidationError.from_exception_data(
                    cls.__name__,
                    [
                        InitErrorDetails(
                            type=PydanticCustomError(
                                FINITE_NUMBER_TYPE, FINITE_NUMBER_MESSAGE
                            ),
                            loc=path,
                            input=None,
                        )
                    ],
                )
            return decoded
        return v


#: The deepest an event's ``metadata`` / ``properties`` may nest (#1685). Every
#: JSON object and array is a level, the attribute object itself the first, so
#: ``{"a": {"b": 1}}`` is 2 levels. Far above any real attribute set, and far
#: below the ~255 levels at which building the response overflowed the
#: serialiser after the event was already stored.
EVENT_METADATA_MAX_DEPTH = 64

#: The largest an event's ``metadata`` / ``properties`` may be (#1085), in
#: bytes of compact JSON (no spaces, characters not escaped) in UTF-8:
#: ``context_limits.compact_size``, measured on the value as parsed (a
#: JSON-encoded string after it is decoded) and only after the depth check has
#: passed. Each field is held to it on its own. A constant, not a setting, as
#: ``context_limits.MAX_CONTEXT_BYTES`` is.
EVENT_METADATA_MAX_BYTES = 16384


class BoundedEventMetadata(BaseModel):
    """Refuses ``metadata`` / ``properties`` nested deeper than
    ``EVENT_METADATA_MAX_DEPTH`` levels or larger than
    ``EVENT_METADATA_MAX_BYTES`` bytes. Depth is checked first.

    For the schemas an event is built from before it is stored (``EventCreate``
    and ``UntaggedEventCreate``), so the refusal comes before any write. The
    message names the field and the limit, never the value.
    """

    @field_validator("properties", "metadata", mode="after", check_fields=False)
    @classmethod
    def _refuse_deep_metadata(cls, value: Any, info: ValidationInfo) -> Any:
        if nested_deeper_than(value, EVENT_METADATA_MAX_DEPTH):
            raise ValueError(
                f"{info.field_name} must not be nested more than "
                f"{EVENT_METADATA_MAX_DEPTH} levels deep"
            )
        if value is not None and compact_size(value) > EVENT_METADATA_MAX_BYTES:
            raise ValueError(
                f"{info.field_name} must not be larger than "
                f"{EVENT_METADATA_MAX_BYTES} bytes"
            )
        return value


#: The largest size an event ``value`` may have (#1630): an event's value must
#: be between -1e12 and 1e12, both included. One constant, read wherever an
#: event value is bounded (``backend/app/services/analysis_service.py``
#: imports it).
VALUE_BOUND: float = 1e12

#: The message for a value outside that range, or not a finite number.
VALUE_BOUND_MESSAGE = "value must be a finite number between -1e12 and 1e12"


class BoundedEventValue(BaseModel):
    """Refuses an event ``value`` that is not a finite number between -1e12
    and 1e12 (``VALUE_BOUND``, both included). ``null`` and an absent value
    are accepted.

    For the schemas an event is built from before it is stored (``EventCreate``
    and ``UntaggedEventCreate``), so the refusal comes before any write:
    ``/tracking/track`` and ``/tracking/events`` answer 422, and
    ``/tracking/batch`` reports that entry in ``errors`` and stores the others.
    Not on ``EventFields``, because ``EventResponse`` inherits it. The message
    names the field and the range, never the value.
    """

    @field_validator("value", mode="after", check_fields=False)
    @classmethod
    def _refuse_unbounded_value(cls, value: Optional[float]) -> Optional[float]:
        if value is not None and not (
            math.isfinite(value) and abs(value) <= VALUE_BOUND
        ):
            raise ValueError(VALUE_BOUND_MESSAGE)
        return value


class EventBase(EventFields):
    """Base model for event data."""

    @model_validator(mode="after")
    def validate_experiment_or_feature_flag(self) -> "EventBase":
        """Validate that either experiment_id or feature_flag_id is provided."""
        if not self.experiment_id and not self.feature_flag_id:
            raise ValueError("Either experiment_id or feature_flag_id must be provided")
        return self


class EventCreate(
    StorableTextModel, BoundedEventMetadata, BoundedEventValue, EventBase
):
    """Model for creating a new event."""

    event_id: EventId = None


class UntaggedEventCreate(
    StorableTextModel, BoundedEventMetadata, BoundedEventValue, EventFields
):
    """An event that names no experiment and no flag (#217).

    ``/tracking/track`` and ``/tracking/batch`` build this one when the
    request gives neither key. The event is stored as history and counts in
    no experiment's results. Every other caller builds ``EventCreate``, which
    still refuses an event with neither id.
    """

    event_id: EventId = None


class EventResponse(EventFields):
    """An event as stored.

    For an event already stored with the same event_id, user, experiment, flag
    and event name, duplicate is true, id is the stored event's, and every other
    field is this request's or this request's time.
    """

    # For a duplicate (#1543), nothing but ``id`` may come from the stored row:
    # tracking._event_response builds every other field from this request.
    id: str
    created_at: datetime
    updated_at: datetime
    duplicate: bool = Field(
        False,
        description=(
            "True when an event with the same event_id, user, experiment, flag "
            "and event name was already stored: nothing was written, and id is "
            "the stored event's."
        ),
    )
    event_id: Optional[str] = Field(
        None, description="The event_id this request sent, or null."
    )

    model_config = ConfigDict(from_attributes=True)


class AssignmentBase(BaseModel):
    """Base model for assignment data."""

    user_id: Optional[str] = Field(None, max_length=255)
    session_id: Optional[str] = Field(None, max_length=255)
    experiment_id: Optional[str] = Field(None, max_length=255)
    feature_flag_id: Optional[str] = Field(None, max_length=255)
    variant_id: Optional[str] = Field(None, max_length=255)
    metadata: Optional[Dict[str, Any]] = None
    timestamp: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)

    @model_validator(mode="after")
    def validate_experiment_or_feature_flag(self) -> "AssignmentBase":
        """Validate that either experiment_id or feature_flag_id is provided."""
        if not self.experiment_id and not self.feature_flag_id:
            raise ValueError("Either experiment_id or feature_flag_id must be provided")
        return self


class AssignmentCreate(AssignmentBase):
    """Model for creating a new assignment."""


class AssignmentResponse(AssignmentBase):
    """Model for assignment responses."""

    id: str
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ExperimentMetrics(BaseModel):
    """Model for experiment metrics."""

    experiment_id: str
    start_date: datetime
    end_date: datetime
    metrics: List[str]

    model_config = ConfigDict(from_attributes=True)

    @field_validator("end_date")
    @classmethod
    def validate_end_date(cls, v: datetime, values: Dict[str, Any]) -> datetime:
        """Validate that end_date is after start_date."""
        if "start_date" in values and v <= values["start_date"]:
            raise ValueError("end_date must be after start_date")
        return v


class MetricResult(BaseModel):
    """Model for metric results."""

    metric_name: str
    variant_id: str
    value: float
    confidence_interval: Optional[List[float]] = None
    p_value: Optional[float] = None
    sample_size: int

    model_config = ConfigDict(from_attributes=True)


class ExperimentResults(BaseModel):
    """Model for experiment results."""

    experiment_id: str
    start_date: datetime
    end_date: datetime
    metrics: List[MetricResult]

    model_config = ConfigDict(from_attributes=True)


class AssignmentRequest(StorableTextModel):
    """Model for requesting a variant assignment."""

    experiment_key: str = Field(
        ..., min_length=1, max_length=100, description="Experiment identifier"
    )
    user_id: str = Field(
        ..., min_length=1, max_length=255, description="User identifier"
    )
    context: Optional[Dict[str, Any]] = Field(
        None, description="User context for targeting"
    )

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "experiment_key": "button-color-test",
                "user_id": "user-123",
                "context": {
                    "country": "US",
                    "device": "mobile",
                    "browser": "chrome",
                    "is_returning": True,
                },
            }
        }
    )


class VariantAssignmentResponse(BaseModel):
    """Response for POST /tracking/assign: the variant a user was assigned to.

    Users that are not eligible (global holdout, mutual exclusion group,
    targeting rules or traffic coverage), and every user of an experiment that
    is not ACTIVE, still get HTTP 200 with the experiment's control variant so
    SDKs render the default experience; ``assigned`` is ``False`` and
    ``reason`` says why.  No assignment and no view event is recorded for them.
    """

    experiment_key: str
    user_id: str
    variant_id: str
    variant_name: str
    is_control: bool = False
    configuration: Optional[Dict[str, Any]] = None
    assigned: bool = Field(
        True,
        description="False when the user was not enrolled; the control variant is returned",
    )
    reason: str = Field(
        "assigned",
        description=(
            "assigned | holdout | mutual_exclusion | targeting | coverage, or "
            "the status of an experiment that is not ACTIVE: draft | paused | "
            "completed | archived"
        ),
    )

    model_config = ConfigDict(
        from_attributes=True,
        json_schema_extra={
            "example": {
                "experiment_key": "button-color-test",
                "user_id": "user-123",
                "variant_id": "7b0a1a2e-4c3d-4f5e-8a9b-0c1d2e3f4a5b",
                "variant_name": "control",
                "is_control": True,
                "configuration": {"color": "blue"},
                "assigned": False,
                "reason": "holdout",
            }
        },
    )


#: The most users one ``POST /api/v1/tracking/assign/batch`` request may carry.
MAX_BATCH_ASSIGN_USERS = 1000

#: The 422 message for a list longer than :data:`MAX_BATCH_ASSIGN_USERS`.
BATCH_TOO_LONG_MESSAGE = "at most 1,000 users per request; split the list"

#: The 422 message for a repeated ``user_id``; it names positions, never the id.
BATCH_DUPLICATE_MESSAGE = (
    "duplicate user_id; each user may appear once per request "
    "(first seen at users[{first}])"
)


class BatchAssignmentUser(StorableTextModel):
    """One user of ``POST /api/v1/tracking/assign/batch``."""

    user_id: str = Field(
        ..., min_length=1, max_length=255, description="User identifier"
    )
    context: Optional[Dict[str, Any]] = Field(
        None,
        description="This user's attributes, matched against the experiment's "
        "targeting rules as on POST /api/v1/tracking/assign",
    )

    model_config = ConfigDict(extra="forbid")


class AssignmentBatchRequest(StorableTextModel):
    """Assign up to 1,000 users to one ACTIVE experiment.

    ``users`` holds 1 to 1,000 entries with distinct ``user_id`` values.
    Unknown fields are refused, here and in each user, so a misspelt
    ``context`` is a 422 rather than a user with no attributes.
    """

    experiment_key: str = Field(
        ..., min_length=1, max_length=100, description="Experiment identifier"
    )
    users: List[BatchAssignmentUser] = Field(
        ...,
        min_length=1,
        max_length=MAX_BATCH_ASSIGN_USERS,
        description="1 to 1,000 users, each user_id once",
    )

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "experiment_key": "spring-email",
                "users": [
                    {"user_id": "cust-001", "context": {"country": "US"}},
                    {"user_id": "cust-002", "context": {"country": "DE"}},
                ],
            }
        },
    )

    @field_validator("users", mode="before")
    @classmethod
    def _at_most_the_cap(cls, value: Any) -> Any:
        # Before the items are validated, so an oversized list is refused
        # without building a model for every entry.
        if isinstance(value, list) and len(value) > MAX_BATCH_ASSIGN_USERS:
            raise PydanticCustomError("too_long", BATCH_TOO_LONG_MESSAGE)
        return value

    @field_validator("users", mode="after")
    @classmethod
    def _each_user_once(
        cls, value: List[BatchAssignmentUser]
    ) -> List[BatchAssignmentUser]:
        first_seen: Dict[str, int] = {}
        for index, user in enumerate(value):
            first = first_seen.setdefault(user.user_id, index)
            if first != index:
                # The error's location is the repeated entry; ``input`` is
                # dropped from every 422 body (validation_errors.py) and the
                # message carries positions only.
                raise ValidationError.from_exception_data(
                    cls.__name__,
                    [
                        InitErrorDetails(
                            type=PydanticCustomError(
                                "duplicate_user_id",
                                BATCH_DUPLICATE_MESSAGE,
                                {"first": first},
                            ),
                            loc=(index, "user_id"),
                            input=None,
                        )
                    ],
                )
        return value


class BatchVariant(BaseModel):
    """A variant of the experiment, keyed by its id in ``variants``."""

    name: str
    is_control: bool = False
    configuration: Optional[Dict[str, Any]] = None


class BatchAssignment(BaseModel):
    """One user's answer, as ``POST /api/v1/tracking/assign`` would give it."""

    user_id: str
    variant_id: str = Field(
        ..., description="A key of variants; the control when assigned is false"
    )
    assigned: bool = Field(
        ...,
        description="False when the user was not enrolled; no assignment was recorded",
    )
    reason: str = Field(
        ..., description="assigned | holdout | mutual_exclusion | targeting | coverage"
    )


class BatchAssignmentCounts(BaseModel):
    """How many users of the request ended with each ``reason``."""

    assigned: int = 0
    holdout: int = 0
    mutual_exclusion: int = 0
    targeting: int = 0
    coverage: int = 0


class AssignmentBatchResponse(BaseModel):
    """Response for ``POST /api/v1/tracking/assign/batch``.

    ``assignments`` is in request order, one entry per user.
    """

    experiment_key: str
    variants: Dict[str, BatchVariant]
    assignments: List[BatchAssignment]
    counts: BatchAssignmentCounts


#: Ids many visitors share, which a link would join into one person (#449).
#: Compared exactly: ``Anonymous`` or ``anon `` is an id like any other.
SHARED_PLACEHOLDER_IDS = frozenset({"anonymous", "anon"})

#: The 422 message, at the field, for a shared placeholder.
SHARED_PLACEHOLDER_MESSAGE = (
    "must identify one visitor or customer: 'anonymous' and 'anon' are "
    "placeholders shared by many and cannot be linked"
)

#: The 422 message, at the body, for two equal ids.
EQUAL_IDS_MESSAGE = "anonymous_id and user_id must differ."


class AliasRequest(StorableTextModel):
    """Body of ``POST /api/v1/tracking/alias``: link an anonymous id to a
    known user id (#449).

    Each id is 1 to 255 characters of text the database can store, and is
    compared exactly. Refused with a 422 before anything is read or written:
    a missing, empty, over-long or unstorable field; either field exactly
    ``anonymous`` or ``anon``; two equal ids. No message repeats an id.
    """

    anonymous_id: str = Field(
        ...,
        min_length=1,
        max_length=255,
        description="The id the visitor was known by before they were identified",
    )
    user_id: str = Field(
        ...,
        min_length=1,
        max_length=255,
        description="The known user id of the same person",
    )

    model_config = ConfigDict(
        json_schema_extra={
            "example": {"anonymous_id": "visitor-7f3a92", "user_id": "customer-1042"}
        }
    )

    @field_validator("anonymous_id", "user_id")
    @classmethod
    def _not_a_shared_placeholder(cls, value: str) -> str:
        if value in SHARED_PLACEHOLDER_IDS:
            raise PydanticCustomError("shared_placeholder", SHARED_PLACEHOLDER_MESSAGE)
        return value

    @model_validator(mode="after")
    def _two_different_ids(self) -> "AliasRequest":
        if self.anonymous_id == self.user_id:
            raise PydanticCustomError("equal_ids", EQUAL_IDS_MESSAGE)
        return self


class AliasResponse(BaseModel):
    """Response for ``POST /api/v1/tracking/alias``: the two ids as sent, and
    whether this request stored the link (``false`` when it already existed)."""

    anonymous_id: str
    user_id: str
    created: bool


class EventRequest(StorableTextModel):
    """
    Model for tracking an event through the public tracking API.

    Experiments and feature flags are referenced by their human-readable keys
    (the SDKs do not know internal ids); the endpoint resolves them and picks
    up the user's variant assignment automatically.
    """

    event_type: str = Field(..., min_length=1, max_length=100)
    event_name: Optional[str] = Field(None, max_length=255)
    user_id: str = Field(..., min_length=1, max_length=255)
    experiment_key: Optional[str] = Field(None, max_length=100)
    feature_flag_key: Optional[str] = Field(None, max_length=100)
    value: Optional[float] = None
    metadata: Optional[Dict[str, Any]] = None
    timestamp: Optional[datetime] = None
    event_id: EventId = None

    # Both keys are optional (#217). With neither, the endpoint stores the
    # event as history; a key that is given but not found answers 404.

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "event_type": "purchase",
                "user_id": "user-123",
                "experiment_key": "button-color-test",
                "value": 49.99,
                "metadata": {
                    "product_id": "prod-456",
                    "category": "electronics",
                    "currency": "USD",
                },
            }
        }
    )


class EventBatchRequest(BaseModel):
    """Model for batch tracking multiple events."""

    events: List[EventRequest] = Field(
        ..., min_length=1, max_length=100, description="List of events to track"
    )

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "events": [
                    {
                        "event_type": "page_view",
                        "user_id": "user-123",
                        "experiment_key": "button-color-test",
                        "metadata": {
                            "page": "/product/456",
                            "referrer": "/category/electronics",
                        },
                    },
                    {
                        "event_type": "add_to_cart",
                        "user_id": "user-123",
                        "experiment_key": "button-color-test",
                        "value": 49.99,
                        "metadata": {"product_id": "prod-456", "quantity": 1},
                    },
                ]
            }
        }
    )


class EventBatchResponse(BaseModel):
    """Model for batch event tracking response."""

    success_count: int = Field(
        ...,
        description="Number of events stored, or already stored (see duplicate_count)",
    )
    failure_count: int = Field(..., description="Number of events that failed to track")
    duplicate_count: int = Field(
        ...,
        description=(
            "Number of events already stored: an earlier one had the same "
            "event_id, user, experiment, flag and event name. Each is counted "
            "in success_count too, and nothing was written for it."
        ),
    )
    errors: Optional[List[Dict[str, Any]]] = Field(
        None, description="Details of failed events"
    )

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "success_count": 1,
                "failure_count": 1,
                "duplicate_count": 0,
                "errors": [
                    {
                        "index": 1,
                        "event_type": "add_to_cart",
                        "user_id": "user-123",
                        "error": "Invalid experiment key",
                    }
                ],
            }
        }
    )


class EventQueryParams(BaseModel):
    """Model for querying events."""

    experiment_id: Optional[UUID4] = Field(None, description="Filter by experiment ID")
    feature_flag_id: Optional[UUID4] = Field(
        None, description="Filter by feature flag ID"
    )
    user_id: Optional[str] = Field(
        None, max_length=255, description="Filter by user ID"
    )
    event_type: Optional[str] = Field(
        None, max_length=100, description="Filter by event type"
    )
    start_date: Optional[datetime] = Field(
        None, description="Filter events after this date"
    )
    end_date: Optional[datetime] = Field(
        None, description="Filter events before this date"
    )
    limit: int = Field(
        100, ge=1, le=1000, description="Maximum number of events to return"
    )
    offset: int = Field(0, ge=0, description="Number of events to skip")

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "experiment_id": "123e4567-e89b-12d3-a456-426614174000",
                "event_type": "purchase",
                "start_date": "2023-01-01T00:00:00Z",
                "end_date": "2023-01-31T23:59:59Z",
                "limit": 100,
                "offset": 0,
            }
        }
    )

    @field_validator("end_date")
    def validate_date_range(cls, v, values):
        """Validate that end_date is after start_date."""
        start_date = values.get("start_date")
        if start_date and v and v < start_date:
            raise ValueError("end_date must be after start_date")
        return v
