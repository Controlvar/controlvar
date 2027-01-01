"""The metric library's request and answer shapes (#2213, beta).

A library metric is a metric defined once: ``COPIED_FIELDS`` are what an
experiment's metric copies from it when it is picked. The client copies them
and sends the metric with ``library_metric_id`` (``MetricBase``); the server
stores what it is sent, so changing or archiving a library metric changes no
experiment.

Each field takes what ``MetricBase``'s field of the same name takes, so a
library value always fits an experiment's metric. The name also follows the
library's own rule: 1 to 100 characters, no control character and none of
``<``, ``>`` and ``&``, and not only spaces.
"""

from __future__ import annotations

import unicodedata
from datetime import datetime
from typing import Any, List, Literal, Optional
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    ValidationInfo,
    field_validator,
)
from pydantic_core import PydanticCustomError

from backend.app.models.experiment import MAX_CONVERSION_WINDOW_HOURS
from backend.app.schemas.experiment import (
    DELAY_DESCRIPTION,
    LOOKBACK_DESCRIPTION,
    METRIC_DEFINITION_DESCRIPTION,
    METRIC_TYPE_DESCRIPTION,
    METRIC_UNAVAILABLE_DESCRIPTION,
    ExperimentStatus,
    MetricDefinition,
    MetricType,
    _refuse_unstorable_text,
    refuse_reserved_event_name,
)

#: What a metric copies from a library metric when it is picked, and what
#: ``differing_fields`` compares: every definition field of a library metric,
#: each also a field of an experiment's metric. ``event_name`` and
#: ``metric_type`` are the public event and type (#2599), never a stored
#: placeholder or label; ``definition`` is a ratio's numerator and
#: denominator or a funnel's steps, null for every other type.
COPIED_FIELDS = (
    "name",
    "description",
    "event_name",
    "metric_type",
    "lower_is_better",
    "conversion_window_hours",
    "delay_hours",
    "lookback_hours",
    "definition",
)

NAME_MAX_LENGTH = 100
#: Characters a name may not hold, besides control characters.
NAME_REFUSED_CHARACTERS = frozenset("<>&")
NAME_REFUSED = "name must not contain a control character or any of < > &."
#: The index compares names with the spaces around them trimmed, so a name of
#: spaces alone is refused.
NAME_BLANK = "name must not be only spaces."
SEARCH_REFUSED = "search must not contain a control character."
#: The 422 message for a field of a change that cannot be null.
NOT_NULL = "{field} cannot be null"

NAME_DESCRIPTION = (
    "1 to 100 characters, with no control character and none of `<`, `>` "
    "and `&`, and not only spaces. No two library metrics that are not "
    "archived have the same name, ignoring case and the spaces around it "
    "(409 `library_metric_name_taken`)."
)
DESCRIPTION_DESCRIPTION = "What the metric is for. Copied with the rest."
EVENT_NAME_DESCRIPTION = "The event the metric counts, 1 to 100 characters."
LOWER_IS_BETTER_DESCRIPTION = "Whether lower values are better."
WINDOW_DESCRIPTION = (
    "The conversion window, in hours: a whole number from 1 to "
    f"{MAX_CONVERSION_WINDOW_HOURS}, or null for none. The same values as a "
    "metric's conversion_window_hours, which a metric copied from this one "
    "takes."
)
ARCHIVED_DESCRIPTION = (
    "true archives the library metric, false restores it. An archived one "
    "keeps its uses and frees its name; restoring it while a library metric "
    "that is not archived has its name answers 409."
)


def name_problem(value: str) -> Optional[str]:
    """Why *value* is refused as a library metric's name, or None."""
    if any(
        char in NAME_REFUSED_CHARACTERS or unicodedata.category(char) == "Cc"
        for char in value
    ):
        return NAME_REFUSED
    if not value.strip(" "):
        return NAME_BLANK
    return None


def search_problem(value: str) -> Optional[str]:
    """Why *value* is refused as the list's ``search``, or None."""
    if any(unicodedata.category(char) == "Cc" for char in value):
        return SEARCH_REFUSED
    return None


def _check_name(value: Any) -> Any:
    if isinstance(value, str):
        problem = name_problem(value)
        if problem is not None:
            raise PydanticCustomError("value_error", problem)
    return value


class LibraryMetricCreate(BaseModel):
    """A new library metric. A field ``MetricBase`` has and the library does
    not (``is_primary``, ``event_value_path`` and the rest) answers 422."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "name": "Revenue per user",
                "description": "What each user spends",
                "event_name": "purchase",
                "metric_type": "revenue",
                "lower_is_better": False,
                "conversion_window_hours": 168,
            }
        },
    )

    name: str = Field(
        ..., min_length=1, max_length=NAME_MAX_LENGTH, description=NAME_DESCRIPTION
    )
    description: Optional[str] = Field(None, description=DESCRIPTION_DESCRIPTION)
    event_name: str = Field(
        ..., min_length=1, max_length=100, description=EVENT_NAME_DESCRIPTION
    )
    metric_type: MetricType = Field(
        MetricType.CONVERSION, description=METRIC_TYPE_DESCRIPTION
    )
    lower_is_better: bool = Field(False, description=LOWER_IS_BETTER_DESCRIPTION)
    # Strict, as MetricBase's: "24", 24.0 and true are refused.
    conversion_window_hours: Optional[StrictInt] = Field(
        None, ge=1, le=MAX_CONVERSION_WINDOW_HOURS, description=WINDOW_DESCRIPTION
    )
    # #2599: as MetricBase's; their rules are the service's.
    delay_hours: Optional[StrictInt] = Field(
        None, ge=1, le=MAX_CONVERSION_WINDOW_HOURS, description=DELAY_DESCRIPTION
    )
    lookback_hours: Optional[StrictInt] = Field(
        None, ge=1, le=MAX_CONVERSION_WINDOW_HOURS, description=LOOKBACK_DESCRIPTION
    )
    definition: MetricDefinition = Field(
        None, description=METRIC_DEFINITION_DESCRIPTION
    )

    @field_validator("name", "description", "event_name", mode="before")
    @classmethod
    def refuse_unstorable_text(cls, value: Any, info: ValidationInfo) -> Any:
        """Text the database cannot store answers 422 at the field."""
        return _refuse_unstorable_text(value, info)

    @field_validator("event_name")
    @classmethod
    def refuse_reserved_prefix(cls, value: str) -> str:
        """As a metric's: no event name with the reserved prefix (#2599)."""
        return refuse_reserved_event_name(value)

    @field_validator("name")
    @classmethod
    def check_name(cls, value: str) -> str:
        return _check_name(value)


class LibraryMetricUpdate(BaseModel):
    """A change to a library metric: any field of a new one, and ``archived``.
    A field left out is kept; ``null`` clears ``description``,
    ``conversion_window_hours``, ``delay_hours``, ``lookback_hours`` and
    ``definition`` (which a ratio or a funnel cannot be without) and is
    refused for the others. A ratio or a funnel changed to another type
    without ``definition`` drops its definition (#2599)."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"example": {"event_name": "order_completed"}},
    )

    name: Optional[str] = Field(
        None, min_length=1, max_length=NAME_MAX_LENGTH, description=NAME_DESCRIPTION
    )
    description: Optional[str] = Field(None, description=DESCRIPTION_DESCRIPTION)
    event_name: Optional[str] = Field(
        None, min_length=1, max_length=100, description=EVENT_NAME_DESCRIPTION
    )
    metric_type: Optional[MetricType] = Field(None, description=METRIC_TYPE_DESCRIPTION)
    lower_is_better: Optional[bool] = Field(
        None, description=LOWER_IS_BETTER_DESCRIPTION
    )
    conversion_window_hours: Optional[StrictInt] = Field(
        None, ge=1, le=MAX_CONVERSION_WINDOW_HOURS, description=WINDOW_DESCRIPTION
    )
    delay_hours: Optional[StrictInt] = Field(
        None, ge=1, le=MAX_CONVERSION_WINDOW_HOURS, description=DELAY_DESCRIPTION
    )
    lookback_hours: Optional[StrictInt] = Field(
        None, ge=1, le=MAX_CONVERSION_WINDOW_HOURS, description=LOOKBACK_DESCRIPTION
    )
    definition: MetricDefinition = Field(
        None, description=METRIC_DEFINITION_DESCRIPTION
    )
    archived: Optional[bool] = Field(None, description=ARCHIVED_DESCRIPTION)

    @field_validator("name", "description", "event_name", mode="before")
    @classmethod
    def refuse_unstorable_text(cls, value: Any, info: ValidationInfo) -> Any:
        """Text the database cannot store answers 422 at the field."""
        return _refuse_unstorable_text(value, info)

    @field_validator("event_name")
    @classmethod
    def refuse_reserved_prefix(cls, value: Optional[str]) -> Optional[str]:
        """As a metric's: no event name with the reserved prefix (#2599)."""
        return refuse_reserved_event_name(value)

    @field_validator("name", "event_name", "metric_type", "lower_is_better", "archived")
    @classmethod
    def refuse_null(cls, value: Any, info: ValidationInfo) -> Any:
        """Sent as null: these have no empty value. A field left out is not
        validated, so it is kept."""
        if value is None:
            raise PydanticCustomError(
                "value_error", NOT_NULL.format(field=info.field_name)
            )
        return value

    @field_validator("name")
    @classmethod
    def check_name(cls, value: Optional[str]) -> Optional[str]:
        return _check_name(value)


class LibraryMetricResponse(BaseModel):
    """A library metric."""

    id: UUID
    name: str
    description: Optional[str] = None
    event_name: str
    # A string, as MetricResponse's: one of MetricType's values.
    metric_type: str = Field(..., description=METRIC_TYPE_DESCRIPTION)
    lower_is_better: bool
    conversion_window_hours: Optional[int] = Field(None, description=WINDOW_DESCRIPTION)
    delay_hours: Optional[int] = Field(None, description=DELAY_DESCRIPTION)
    lookback_hours: Optional[int] = Field(None, description=LOOKBACK_DESCRIPTION)
    unavailable_reason: Optional[Literal["metric_definition_lost"]] = Field(
        None, description=METRIC_UNAVAILABLE_DESCRIPTION
    )
    definition: MetricDefinition = Field(
        None, description=METRIC_DEFINITION_DESCRIPTION
    )
    archived: bool = Field(..., description="Whether it is archived.")
    archived_at: Optional[datetime] = Field(
        None, description="When it was archived, or null."
    )
    experiment_count: int = Field(
        ...,
        description=(
            "How many experiments, in any status, have a metric copied from it."
        ),
    )
    created_at: datetime
    updated_at: datetime


class LibraryMetricList(BaseModel):
    """A page of library metrics, and how many match."""

    items: List[LibraryMetricResponse]
    total: int


class LibraryMetricUse(BaseModel):
    """An experiment's metric copied from a library metric."""

    experiment_id: UUID
    experiment_name: str
    experiment_status: ExperimentStatus
    metric_id: UUID
    metric_name: str
    library_metric_id: UUID
    differing_fields: List[str] = Field(
        ...,
        description=(
            "The copied fields whose value the metric no longer shares with "
            "the library metric (name, description, event_name, metric_type, "
            "lower_is_better, conversion_window_hours, delay_hours, "
            "lookback_hours, definition), in that order; empty when it is "
            "the same."
        ),
    )


class LibraryMetricUses(BaseModel):
    """The metrics copied from one library metric, or one experiment's metrics
    copied from any: at most 1000, and how many there are."""

    items: List[LibraryMetricUse]
    total: int
