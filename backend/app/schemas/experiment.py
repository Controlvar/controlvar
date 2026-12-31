"""
Experiment schema models for validation and serialization.

This module defines Pydantic models for experiment-related data structures.
These models are used for request/response validation and documentation.
"""

from datetime import datetime, timedelta, timezone, tzinfo
from enum import Enum
from functools import lru_cache
from typing import Annotated, Any, Dict, List, Literal, Optional, Tuple, Union
from uuid import UUID
from zoneinfo import ZoneInfo, available_timezones

from pydantic import (
    UUID4,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictInt,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_core import InitErrorDetails, PydanticCustomError, PydanticKnownError

from backend.app.core.balanced_blocks import balance_problem
from backend.app.core.targeting_adapter import (
    TargetingRulesError,
    validate_experiment_targeting,
)
from backend.app.models.event import RESERVED_EVENT_NAME_PREFIX
from backend.app.models.experiment import (
    MAX_CONVERSION_WINDOW_HOURS,
    MAX_COVERAGE_PERCENTAGE,
)
from backend.app.schemas.balance_within import BalanceWithin
from backend.app.schemas.bandit import OptimizationType
from backend.app.schemas.bayesian import BayesianConfig
from backend.app.schemas.decision_criteria import (
    DECISION_CRITERIA_DESCRIPTION,
    DecisionCriteria,
)
from backend.app.schemas.finite_number import FiniteFloat
from backend.app.schemas.results import CorrectionMethod
from backend.app.schemas.split_url_config import (
    SPLIT_URL_CONFIG_ERROR,
    SplitUrlConfig,
    find_split_url_config_problem,
)
from backend.app.schemas.storable_text import (
    contains_unstorable_text,
    unstorable_text_message,
)
from backend.app.schemas.variance_reduction import VarianceReductionConfig
from backend.app.schemas.visual import (
    VisualChanges,
    VisualConfig,
    visual_write_error,
    visual_write_problem,
)

#: What ``balance_within`` takes on a create and an update (#448).
BALANCE_WITHIN_DESCRIPTION = (
    "Beta. Balance the split within groups of users as they are assigned: "
    '`{"attribute": "tier", "values": ["gold", "silver"]}` puts each new '
    "user in the group of their `context.tier` (a top-level key, matched "
    "exactly; any other value is `other`, no value is `unknown`), and each "
    "group gets the experiment's split among its own users. "
    '`{"segments": ["<segment id>", ...]}` (1 to 10 active saved segments) '
    "puts each new user in the group of the first listed segment they belong "
    "to, and in `other` when they belong to none. Every share must be a "
    "multiple of 5; a bandit or a split URL experiment cannot balance. Null "
    "balances nothing."
)


def balance_within_error(message: str) -> PydanticCustomError:
    """A refusal of ``balance_within`` judged with the rest of the experiment."""
    return PydanticCustomError("value_error", message)


class ExperimentStatus(str, Enum):
    """Experiment status enum."""

    DRAFT = "draft"
    ACTIVE = "active"
    PAUSED = "paused"
    COMPLETED = "completed"
    ARCHIVED = "archived"


class ExperimentType(str, Enum):
    """Types of experiments."""

    A_B = "a_b"  # Simple A/B test
    MULTIVARIATE = "mv"  # Test with multiple variants
    SPLIT_URL = "split_url"  # Split test with different URLs
    BANDIT = "bandit"  # Multi-armed bandit


class MetricType(str, Enum):
    """Types of metrics."""

    CONVERSION = "conversion"  # Binary conversion event
    REVENUE = "revenue"  # Revenue/monetary value
    COUNT = "count"  # Event count
    DURATION = "duration"  # Time duration
    CUSTOM = "custom"  # Custom metric
    # #2599: stored as a conversion with kind "retention" (metric_definition)
    RETENTION = "retention"
    # #2599: stored as a count with kind "ratio" and its definition
    RATIO = "ratio"
    # #2599: stored as a conversion with kind "funnel" and its definition
    FUNNEL = "funnel"


#: The largest value a 32-bit ``INTEGER`` column holds. An integer field stored
#: in one carries ``le=INT32_MAX``, so a larger value answers 422 instead of
#: reaching the database (#559).
INT32_MAX = 2**31 - 1

#: What a metric's type means to the analysis (#439).  The same words on the
#: request (``MetricBase``) and the response (``MetricResponse``).
METRIC_TYPE_DESCRIPTION = (
    "What the metric measures.  conversion: the share of assigned users who "
    "sent event_name.  count: the number of event_name events per assigned "
    "user; their value is not read.  revenue, duration and custom: the total "
    "value of a user's event_name events, per assigned user.  In each mean a "
    "user with none counts as 0.  retention (beta): the share of users who "
    "sent event_name inside a window that starts delay_hours after their "
    "assignment and lasts conversion_window_hours, both required, among the "
    "users whose window has closed.  ratio (beta): the total of definition's "
    "numerator over the total of its denominator, per variant (revenue per "
    "order, say); event_name is the numerator's event.  funnel (beta): the "
    "share of assigned users who sent the events of definition's steps in "
    "order; event_name is the first step's event."
)
#: A ratio's or a funnel's definition (#2599, beta), on the request and the
#: response.
METRIC_DEFINITION_DESCRIPTION = (
    "Beta.  What a ratio or a funnel metric counts, required with those two "
    "types and refused with any other.  For metric_type ratio, its numerator "
    "and denominator: each an event_name "
    "and a value, count (the number of the user's events) or sum (the total "
    "of their values within the event value bound).  The two must differ, "
    "and event_name must be the numerator's.  The ratio is the total of the "
    "numerator over the total of the denominator across a variant's users; "
    "a user with no denominator event still counts as one of its users.  For "
    "metric_type funnel, its steps: 2 to 6 event names in order, none the same "
    "as the one before it, and event_name must be the first.  A user did a "
    "step when they sent its event at or after the event that did the step "
    "before, all inside the metric's window and none before their assignment. "
    " On a draft's PUT a ratio or a funnel sent without it keeps the "
    "definition of the stored metric of the same name and type.  null for "
    "every other type in a response."
)
#: How many steps a funnel has.
FUNNEL_MIN_STEPS = 2
FUNNEL_MAX_STEPS = 6
FUNNEL_STEPS_DESCRIPTION = (
    "The event name of each step, in order: 2 to 6, none the same as the one before it."
)
FUNNEL_STEP_REPEATED = "steps must not have the same event name twice in a row."
RATIO_SIDE_DESCRIPTION = (
    "One side of a ratio: the event it counts and what it totals per user."
)
RATIO_VALUE_DESCRIPTION = (
    "count: the number of the user's events; sum: the total of their values, "
    "each with an absolute value within the event value bound."
)
#: A metric's delay and lookback (#2599, beta), on the request
#: (``MetricBase``) and the response (``MetricResponse``).
DELAY_DESCRIPTION = (
    "Beta.  How long after each user's assignment the metric starts counting, "
    f"in hours: a whole number from 1 to {MAX_CONVERSION_WINDOW_HOURS}.  With "
    "one, a user's events count from the start of the second they were "
    "assigned in plus this many hours, up to and not including the assignment "
    "time plus the delay plus conversion_window_hours (no upper bound without "
    "a window).  Hours are elapsed time, never calendar days in a time zone.  "
    "Required for a retention metric (N days is N x 24 hours); not on a metric "
    "with a guardrail.  null means no delay.  On a draft's PUT, a metric sent "
    "without it keeps the delay of the stored metric of the same name, and "
    "null clears it.  It cannot be changed once the experiment leaves draft."
)
LOOKBACK_DESCRIPTION = (
    "Beta.  Counts only the events in this many hours before the experiment's "
    "counting stopped (the time the results are computed at while it is a "
    "draft or active, its end_date once it has ended): a whole number from 1 "
    f"to {MAX_CONVERSION_WINDOW_HOURS}.  Not with conversion_window_hours, a "
    "guardrail or a retention metric.  While the experiment is paused, or "
    "archived without an end_date, the metric is not computed "
    "(unavailable_reason metric_window_not_computed).  null means no lookback. "
    " On a draft's PUT, a metric sent without it keeps the lookback of the "
    "stored metric of the same name, and null clears it.  It cannot be "
    "changed once the experiment leaves draft."
)
#: Why a stored metric cannot be analysed, on the response.
METRIC_UNAVAILABLE_DESCRIPTION = (
    "Beta.  null for a metric that can be analysed.  metric_definition_lost: "
    "an older version of the server saved or cloned this metric without its "
    "definition, so it has no event to count (event_name is then empty); its "
    "results say so and the experiment cannot be started until the metric is "
    "edited again."
)
#: The 422 for an event name that starts with the tracking API's reserved
#: prefix: no tracked event can carry it, so a metric on it would count
#: nothing (#2599).
RESERVED_EVENT_NAME_REFUSED = (
    f"event_name must not start with the reserved prefix "
    f"'{RESERVED_EVENT_NAME_PREFIX}'."
)


#: The same, for the experiment's activation event.
RESERVED_ACTIVATION_EVENT_REFUSED = (
    f"activation_event_name must not start with the reserved prefix "
    f"'{RESERVED_EVENT_NAME_PREFIX}'."
)
#: An experiment's activation event (#2599, beta), on the request and the
#: response.
ACTIVATION_EVENT_DESCRIPTION = (
    "Beta.  The experiment's activation event: an event name of 1 to 100 "
    "characters.  With one, the results count only the assigned users who "
    "sent it, each from their first one at or after their assignment: events "
    "before it do not count, and a metric's delay and conversion window start "
    "there.  The sample-ratio check runs on the assigned and on the activated "
    "users.  Guardrails still read every assigned user, and segments, "
    "breakdowns, balanced groups and interactions refuse the experiment "
    "(unavailable_reason activation_event_not_applied).  It must be sent "
    "before a user can see what the variants change: when a variant changes "
    "who sends it, the activated users of the variants are no longer alike.  "
    "It cannot be an event one of the experiment's metrics counts, start with "
    "the reserved prefix, or be set on a bandit experiment, and it cannot be "
    "changed once the experiment leaves draft."
)


def _checked_activation_event(value: Any, info: ValidationInfo) -> Any:
    """An activation event the database cannot store, or with the tracking
    API's reserved prefix, which no tracked event can carry, answers 422 at
    the field."""
    value = _refuse_unstorable_text(value, info)
    if isinstance(value, str) and value.startswith(RESERVED_EVENT_NAME_PREFIX):
        raise PydanticCustomError("value_error", RESERVED_ACTIVATION_EVENT_REFUSED)
    return value


def refuse_reserved_event_name(value: Any) -> Any:
    """A metric's event name that starts with the reserved prefix answers 422
    at the field (``RESERVED_EVENT_NAME_REFUSED``)."""
    if isinstance(value, str) and value.startswith(RESERVED_EVENT_NAME_PREFIX):
        raise PydanticCustomError("value_error", RESERVED_EVENT_NAME_REFUSED)
    return value


GUARDRAIL_RETENTION_REFUSED = "A retention metric cannot have a guardrail for now."
GUARDRAIL_RATIO_REFUSED = "A ratio metric cannot have a guardrail for now."
GUARDRAIL_FUNNEL_REFUSED = "A funnel metric cannot have a guardrail for now."

#: ``aggregation_method`` and ``event_value_path`` are accepted, stored and
#: returned, and no analysis reads them (#439).  Their descriptions say so.
AGGREGATION_METHOD_DESCRIPTION = (
    "Not read: the analysis does not use it, and how a metric is analysed "
    "follows from metric_type (see analysis in the results).  Stored and "
    "returned as sent."
)
EVENT_VALUE_PATH_DESCRIPTION = (
    "Not read: the analysis does not use it.  A revenue, duration or custom "
    "metric adds up each event's top-level value; a count or conversion "
    "metric does not read value, and values inside an event's properties are "
    "never read.  Stored and returned as sent."
)
#: A metric's conversion window (#1934), on the request (``MetricBase``) and
#: the response (``MetricResponse``).
CONVERSION_WINDOW_DESCRIPTION = (
    "Beta.  The metric's conversion window, in hours: a whole number from 1 "
    f"to {MAX_CONVERSION_WINDOW_HOURS} (365 days).  With one, the metric "
    "counts a user's events only within that many elapsed hours from their "
    "assignment: from the start of the second they were assigned in, up to "
    "and not including the assignment time plus the window, by each event's "
    "timestamp (the time it was received when it was sent without one).  "
    "null, or left out, means no window: every event the metric matches "
    "counts.  Any metric type.  It cannot be changed once the experiment "
    "leaves draft; a PUT that sends metrics replaces them, so a metric sent "
    "without it no longer has one."
)
#: A metric's link to the library metric it was copied from (#2213), on the
#: request (``MetricBase``) and the response (``MetricResponse``).
LIBRARY_METRIC_ID_DESCRIPTION = (
    "Beta. The library metric this was copied from, or null. A record only: "
    "changing the library metric never alters this one. Must name a library "
    "metric, archived ones included (422 otherwise). A PUT that leaves it out "
    "clears it."
)


#: A metric's guardrail (#2218): the refusals, each one fixed sentence.
GUARDRAIL_ROLL_BACK_REFUSED = (
    "An experiment's guardrail can alert or pause; roll_back is a rollout schedule's."
)
GUARDRAIL_MEAN_METRIC_ALERT_ONLY = (
    "A guardrail on a revenue, count, duration or custom metric can only alert for now."
)
GUARDRAIL_ON_BANDIT_REFUSED = "A bandit experiment cannot have a guardrail."
#: ``min_users`` when a guardrail is sent without it: the guardrails table's
#: server default and ``guardrail_check.MIN_USERS_DEFAULT`` (a test holds the
#: three equal; this module cannot import the check, which imports it).
GUARDRAIL_MIN_USERS_DEFAULT = 1000
#: The keys a metric's guardrail answers with that a request does not set.
#: A body read back from GET and sent again carries them; they are dropped,
#: and any other key a request does not set is refused.
GUARDRAIL_RESPONSE_ONLY_KEYS = (
    "state",
    "reason",
    "checked_at",
    "reading",
    "acted_at",
    "action_result",
)
GUARDRAIL_DESCRIPTION = (
    "Beta.  A harm threshold on this metric, checked by the experiment "
    "scheduler while the experiment is active (each run, every 15 minutes by "
    "default).  `max_harm_percent`: how much worse than the control a "
    "treatment may be, as a percentage of the control's value per user, a "
    "number from 0 to 100; worse is higher when the metric's "
    "`lower_is_better` is true, lower otherwise.  `action`: `alert` (the "
    "default) or `pause`; `alert` records an audit entry and sends the "
    "configured Slack and webhook alerts; `pause` also pauses the whole "
    "experiment once.  A revenue, count, duration or custom metric's "
    "guardrail can only alert for now.  `min_users`: the users every variant "
    "needs before the guardrail is measured, a whole number from 100 to "
    "1,000,000, 1000 by default.  null, or left out, means no guardrail.  It "
    "cannot be changed once the experiment leaves draft; a PUT that sends "
    "metrics replaces them, so a metric sent without it no longer has one.  "
    "A bandit experiment cannot have one."
)
GUARDRAIL_STATE_DESCRIPTION = (
    "Beta.  The metric's guardrail as set, and its last check: `state` "
    "(`not_measured`, `no_breach` or `breached`); `reason`, why it is not "
    "measured (`not_checked_yet`, `too_few_users`, `no_recent_events`, "
    "`no_comparison_group`, `control_is_zero`, `no_variance` or "
    "`check_failed`), null when measured; `checked_at`; `reading`, the "
    "numbers the check read (null before the first check and after a failed "
    "one); `acted_at` and `action_result` (`paused`) once it has paused the "
    "experiment.  null when the metric has no guardrail."
)


def _guardrail_checks():
    """``backend.app.services.guardrail_check``, imported when a request is
    validated: it imports this module, through the services package."""
    from backend.app.services import guardrail_check

    return guardrail_check


def _guardrail_range(check: str, value: Any) -> Any:
    """``value`` through the guardrail check's own range check named *check*.
    Its message is cut before the value it quotes, so a refusal never repeats
    what was sent."""
    try:
        return getattr(_guardrail_checks(), check)(value)
    except ValueError as error:
        raise ValueError(str(error).split(", not ", 1)[0]) from None


class GuardrailSettings(BaseModel):
    """A metric's guardrail as a request sets it (#2218, beta)."""

    model_config = ConfigDict(extra="forbid")

    max_harm_percent: FiniteFloat = Field(
        ...,
        description=(
            "How much worse than the control a treatment may be, as a "
            "percentage of the control's value per user: a number from 0 to "
            "100."
        ),
    )
    action: Literal["alert", "pause"] = Field(
        "alert",
        description=(
            "`alert`: an audit entry and the configured alerts. `pause`: "
            "also pause the experiment, once."
        ),
    )
    min_users: int = Field(
        GUARDRAIL_MIN_USERS_DEFAULT,
        description=(
            "The users every variant needs before the guardrail is measured: "
            "a whole number from 100 to 1,000,000."
        ),
    )

    @model_validator(mode="before")
    @classmethod
    def drop_response_only_keys(cls, data: Any) -> Any:
        """A guardrail read back from GET can be sent again as it is: the
        keys only a response carries are dropped here."""
        if isinstance(data, dict):
            return {
                key: value
                for key, value in data.items()
                if key not in GUARDRAIL_RESPONSE_ONLY_KEYS
            }
        return data

    @field_validator("max_harm_percent", mode="before")
    @classmethod
    def refuse_a_bool(cls, value: Any) -> Any:
        """``true`` is not a number here, as pydantic would read it (1.0)."""
        if isinstance(value, bool):
            return _guardrail_range("check_max_harm_percent", value)
        return value

    @field_validator("max_harm_percent")
    @classmethod
    def check_max_harm_percent(cls, value: float) -> float:
        """The range, as the check holds it. A number sent as a string is read
        as the number, as every number field reads it; one that is not finite
        has already answered ``finite_number``."""
        return _guardrail_range("check_max_harm_percent", value)

    @field_validator("min_users", mode="before")
    @classmethod
    def check_min_users(cls, value: Any) -> Any:
        return _guardrail_range("check_min_users", value)

    @field_validator("action", mode="before")
    @classmethod
    def refuse_roll_back(cls, value: Any) -> Any:
        if value == "roll_back":
            raise ValueError(GUARDRAIL_ROLL_BACK_REFUSED)
        return value


class GuardrailResponse(BaseModel):
    """A metric's guardrail and its last check (#2218, beta)."""

    max_harm_percent: float
    action: str
    min_users: int
    state: str
    reason: Optional[str] = None
    checked_at: Optional[datetime] = None
    reading: Optional[Dict[str, Any]] = None
    acted_at: Optional[datetime] = None
    action_result: Optional[str] = None


#: The message for a ``time_zone`` that is not a known IANA zone name. Fixed:
#: it names the field and never repeats the submitted value (#483).
TIME_ZONE_ERROR = (
    "time_zone must be an IANA time zone name, such as UTC or America/Los_Angeles"
)


@lru_cache(maxsize=1)
def _known_time_zones() -> frozenset:
    """Every IANA zone name the interpreter can load (from ``tzdata``, which
    the runtime lock pins, or the system zone files).

    Membership, not ``ZoneInfo(name)`` alone, decides: on a case-insensitive
    file system ``ZoneInfo("utc")`` loads, so a bare load would accept a name
    on a laptop that the Linux image refuses.
    """
    return frozenset(available_timezones())


def _zone(name: str) -> tzinfo:
    """The zone *name* names. ``UTC`` always resolves, even with no zone data."""
    if name == "UTC":
        return timezone.utc
    return ZoneInfo(name)


def _refuse_unstorable_text(value: Any, info: ValidationInfo) -> Any:
    """Refuse NUL and unpaired surrogates anywhere in a request field's value,
    keys included: the database cannot store them, and the save failed (#2180).
    Called from a ``mode="before"`` validator of each request model below, so
    no other check of the field reads the value first; the message names the
    field, never the value."""
    if contains_unstorable_text(value):
        raise ValueError(unstorable_text_message(info.field_name))
    return value


class RatioSide(BaseModel):
    """One side of a ratio metric's definition (#2599, beta): the event it
    counts and what it totals per user. Any other key answers 422."""

    model_config = ConfigDict(extra="forbid")

    event_name: str = Field(
        ..., min_length=1, max_length=100, description="The event this side counts."
    )
    value: Literal["count", "sum"] = Field(..., description=RATIO_VALUE_DESCRIPTION)

    @field_validator("event_name", mode="before")
    @classmethod
    def refuse_unstorable_text(cls, value: Any, info: ValidationInfo) -> Any:
        """Text the database cannot store answers 422 at the field."""
        return _refuse_unstorable_text(value, info)

    @field_validator("event_name")
    @classmethod
    def refuse_a_reserved_side_name(cls, value: str) -> str:
        """No event name with the tracking API's reserved prefix, as a
        metric's ``event_name``."""
        return refuse_reserved_event_name(value)


class RatioDefinition(BaseModel):
    """A ratio metric's numerator and denominator (#2599, beta). Any other
    key answers 422; whether it goes with the metric's type and its
    ``event_name`` is the service's (``metric_definition.definition_problem``),
    after a draft's PUT carries a stored one over."""

    model_config = ConfigDict(extra="forbid")

    numerator: RatioSide = Field(..., description=RATIO_SIDE_DESCRIPTION)
    denominator: RatioSide = Field(..., description=RATIO_SIDE_DESCRIPTION)


class FunnelDefinition(BaseModel):
    """A funnel metric's steps (#2599, beta): 2 to 6 event names in order. Any
    other key answers 422; whether it goes with the metric's type and its
    ``event_name`` is the service's, as a ratio's is."""

    model_config = ConfigDict(extra="forbid")

    steps: List[Annotated[str, Field(min_length=1, max_length=100)]] = Field(
        ...,
        min_length=FUNNEL_MIN_STEPS,
        max_length=FUNNEL_MAX_STEPS,
        description=FUNNEL_STEPS_DESCRIPTION,
    )

    @field_validator("steps", mode="before")
    @classmethod
    def refuse_unstorable_text(cls, value: Any, info: ValidationInfo) -> Any:
        """Text the database cannot store answers 422 at the field."""
        return _refuse_unstorable_text(value, info)

    @field_validator("steps")
    @classmethod
    def refuse_steps_that_count_nothing(cls, value: List[str]) -> List[str]:
        """No step with the tracking API's reserved prefix, as a metric's
        ``event_name``, and none the same as the one before it."""
        for step in value:
            refuse_reserved_event_name(step)
        if any(step == before for before, step in zip(value, value[1:])):
            raise PydanticCustomError("value_error", FUNNEL_STEP_REPEATED)
        return value


def _definition_by_its_keys(value: Any) -> Any:
    """A sent definition read as a funnel's when it has ``steps``, else as a
    ratio's: the 422 then names the field inside it, never each shape's."""
    if value is None or isinstance(value, (RatioDefinition, FunnelDefinition)):
        return value
    if isinstance(value, dict) and "steps" in value:
        return FunnelDefinition.model_validate(value)
    return RatioDefinition.model_validate(value)


#: A ratio's or a funnel's definition, on a metric and a library metric.
MetricDefinition = Annotated[
    Optional[Union[RatioDefinition, FunnelDefinition]],
    BeforeValidator(_definition_by_its_keys),
]


class ScheduleConfig(BaseModel):
    """Configuration for experiment scheduling.

    ``time_zone`` is how a date written without a UTC offset is read: such a
    date is taken as wall-clock time in that zone and converted to UTC. A date
    that carries an offset (``Z``, ``+02:00``) means exactly that instant and
    the zone does not change it. Dates are stored in UTC; the zone itself is
    not stored.
    """

    start_date: Optional[datetime] = Field(
        None, description="Date and time when experiment should automatically start"
    )
    end_date: Optional[datetime] = Field(
        None, description="Date and time when experiment should automatically complete"
    )
    time_zone: str = Field(
        "UTC",
        max_length=64,
        description=(
            "IANA time zone name (for example America/Los_Angeles) for a date "
            "given without a UTC offset; a date with an offset keeps it. "
            "Dates are stored in UTC. Default UTC."
        ),
    )

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "start_date": "2023-12-01T00:00:00Z",
                "end_date": "2023-12-31T23:59:59Z",
                "time_zone": "UTC",
            }
        }
    )

    @field_validator("start_date")
    @classmethod
    def validate_start_date(cls, v: Optional[datetime]) -> Optional[datetime]:
        """Validate that start_date is in the future if provided.

        A date without an offset is checked in ``validate_dates``, once it has
        been read in ``time_zone``.
        """
        if (
            v
            and v.tzinfo is not None
            and v < datetime.now(timezone.utc) - timedelta(minutes=10)
        ):  # Allow small buffer
            raise ValueError("Start date must be in the future")
        return v

    @field_validator("time_zone")
    @classmethod
    def validate_time_zone(cls, v: str) -> str:
        """Refuse a name that is not an IANA zone, with a fixed message (#483)."""
        if v != "UTC" and v not in _known_time_zones():
            raise ValueError(TIME_ZONE_ERROR)
        return v

    @model_validator(mode="after")
    def validate_dates(self) -> "ScheduleConfig":
        """Read offset-less dates in ``time_zone``, then check them.

        The conversion happens before any comparison, so a date without an
        offset is compared as the instant it names rather than raising on a
        naive/aware comparison.
        """
        zone = _zone(self.time_zone)
        naive_start = self.start_date is not None and self.start_date.tzinfo is None
        for name in ("start_date", "end_date"):
            value = getattr(self, name)
            if value is not None and value.tzinfo is None:
                # Only a field the request carried can be naive, so this
                # assignment does not mark an omitted field as set.
                setattr(self, name, value.replace(tzinfo=zone).astimezone(timezone.utc))

        if naive_start and self.start_date < datetime.now(timezone.utc) - timedelta(
            minutes=10
        ):  # Allow small buffer
            raise ValueError("Start date must be in the future")

        if self.start_date and self.end_date and self.end_date <= self.start_date:
            raise ValueError("End date must be after start date")

        # Minimum duration check
        if self.start_date and self.end_date:
            min_duration = timedelta(hours=1)
            if self.end_date - self.start_date < min_duration:
                raise ValueError(f"Experiment must run for at least {min_duration}")

        return self


class MetricBase(BaseModel):
    """Base model for metric data."""

    name: str = Field(..., min_length=1, max_length=100, description="Metric name")
    description: Optional[str] = Field(None, description="Metric description")
    event_name: str = Field(
        ..., min_length=1, max_length=100, description="Event name to track"
    )
    metric_type: MetricType = Field(
        MetricType.CONVERSION, description=METRIC_TYPE_DESCRIPTION
    )
    is_primary: bool = Field(False, description="Whether this is the primary metric")
    aggregation_method: str = Field(
        "average", max_length=50, description=AGGREGATION_METHOD_DESCRIPTION
    )
    minimum_sample_size: int = Field(
        100,
        ge=10,
        le=INT32_MAX,
        description="Minimum sample size for statistical significance",
    )
    expected_effect: Optional[FiniteFloat] = Field(
        None,
        description=(
            "The minimum detectable effect the results page plans the sample "
            "for, when this is the primary metric: a relative change as a "
            "fraction (0.10 means 5% -> 5.5%). Used only when above 0 and "
            "below 1; otherwise the plan uses 0.05."
        ),
    )
    event_value_path: Optional[str] = Field(
        None,
        max_length=100,
        description=EVENT_VALUE_PATH_DESCRIPTION,
    )
    lower_is_better: bool = Field(False, description="Whether lower values are better")
    # Strict: "24", 24.0 and true are refused, as the warehouse analysis's
    # field of the same name refuses them, rather than read as 24 or 1.
    conversion_window_hours: Optional[StrictInt] = Field(
        None,
        ge=1,
        le=MAX_CONVERSION_WINDOW_HOURS,
        description=CONVERSION_WINDOW_DESCRIPTION,
    )
    # #2599, strict as the window is. Their rules with each other, the window,
    # the type and a guardrail are the service's (metric_definition), after a
    # draft's PUT carries them over.
    delay_hours: Optional[StrictInt] = Field(
        None, ge=1, le=MAX_CONVERSION_WINDOW_HOURS, description=DELAY_DESCRIPTION
    )
    lookback_hours: Optional[StrictInt] = Field(
        None, ge=1, le=MAX_CONVERSION_WINDOW_HOURS, description=LOOKBACK_DESCRIPTION
    )
    # #2599: a ratio's numerator and denominator, or a funnel's steps. Its
    # rules with the type and the event name are the service's
    # (metric_definition), after a draft's PUT carries a stored one over.
    definition: MetricDefinition = Field(
        None, description=METRIC_DEFINITION_DESCRIPTION
    )
    # Declared after metric_type, which its check reads.
    guardrail: Optional[GuardrailSettings] = Field(
        None, description=GUARDRAIL_DESCRIPTION
    )
    library_metric_id: Optional[UUID] = Field(
        None, description=LIBRARY_METRIC_ID_DESCRIPTION
    )

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "name": "Purchase Conversion",
                "description": "Percentage of users who complete a purchase",
                "event_name": "purchase_completed",
                "metric_type": "conversion",
                "is_primary": True,
                "minimum_sample_size": 200,
                "expected_effect": 0.05,
                "lower_is_better": False,
            }
        }
    )

    @field_validator(
        "name",
        "description",
        "event_name",
        "aggregation_method",
        "event_value_path",
        mode="before",
    )
    @classmethod
    def refuse_unstorable_text(cls, value: Any, info: ValidationInfo) -> Any:
        """A metric's text the database cannot store answers 422 at the field."""
        return _refuse_unstorable_text(value, info)

    @field_validator("event_name")
    @classmethod
    def refuse_reserved_prefix(cls, value: str) -> str:
        """An event name with the tracking API's reserved prefix answers 422:
        no tracked event can carry it, and it is how a stored metric marks
        that its event is in its definition (#2599)."""
        return refuse_reserved_event_name(value)

    @field_validator("guardrail")
    @classmethod
    def mean_metric_guardrail_alerts_only(
        cls, value: Optional[GuardrailSettings], info: ValidationInfo
    ) -> Optional[GuardrailSettings]:
        """A guardrail on a revenue, count, duration or custom metric is
        ``alert`` only, and a retention, a ratio or a funnel metric has none
        (#2599): anything else answers 422 at the guardrail. The type has
        passed ``MetricType``, so ``kind_of_type`` knows it."""
        from backend.app.services.metric_kinds import (
            FUNNEL,
            MEAN,
            RATIO,
            RETENTION,
            kind_of_type,
        )

        metric_type = info.data.get("metric_type")
        kind = (
            None
            if metric_type is None
            else kind_of_type(getattr(metric_type, "value", metric_type))
        )
        if value is not None and kind == RETENTION:
            raise ValueError(GUARDRAIL_RETENTION_REFUSED)
        if value is not None and kind == RATIO:
            raise ValueError(GUARDRAIL_RATIO_REFUSED)
        if value is not None and kind == FUNNEL:
            raise ValueError(GUARDRAIL_FUNNEL_REFUSED)
        if value is not None and kind == MEAN and value.action != "alert":
            raise ValueError(GUARDRAIL_MEAN_METRIC_ALERT_ONLY)
        return value


#: The 422 message for a metric name that repeats in one request (#1461). It
#: gives the 0-based positions of the first repeated pair and never a name, so
#: nothing from the request is echoed.
DUPLICATE_METRIC_MESSAGE = (
    "duplicate metric name; each name may appear once per experiment "
    "(first seen at metrics[{first}], repeated at metrics[{second}])"
)

#: What ``metrics`` takes on a create and an update, in their descriptions.
METRIC_NAMES_DESCRIPTION = (
    "Each name may appear once: names are compared exactly, so case and spaces "
    "count (`Revenue` and `revenue` are two metrics), and a repeated name is "
    "refused with 422."
)


def refuse_duplicate_metric_names(
    metrics: Optional[List[MetricBase]],
) -> Optional[List[MetricBase]]:
    """Refuse a metric list in which a name repeats (#1461).

    Names are compared exactly, as the unique index on (experiment, name)
    compares them: nothing is trimmed or case-folded, so a pair the database
    stores side by side (``Revenue`` and ``revenue``) is still accepted.

    The error is ``value_error`` with :data:`DUPLICATE_METRIC_MESSAGE` filled
    in for the first name that repeats, scanning in order: the position where
    it was first seen and the position where it repeats.

    Pure: it reads the list and returns it unchanged, so a second run over the
    same list gives the same answer. The create route builds
    ``ExperimentCreate`` twice. ``None`` (an update that leaves the metrics as they are) passes.
    """
    if metrics is None:
        return None
    first_seen: Dict[str, int] = {}
    for position, metric in enumerate(metrics):
        first = first_seen.setdefault(metric.name, position)
        if first != position:
            raise PydanticCustomError(
                "value_error",
                DUPLICATE_METRIC_MESSAGE.format(first=first, second=position),
            )
    return metrics


class VariantBase(BaseModel):
    """Base model for variant data."""

    name: str = Field(..., min_length=1, max_length=100, description="Variant name")
    description: Optional[str] = Field(None, description="Variant description")
    is_control: bool = Field(False, description="Whether this is the control variant")
    traffic_allocation: int = Field(
        50,
        ge=0,
        le=100,
        description="Percentage of traffic to allocate to this variant",
    )
    configuration: Optional[Dict[str, Any]] = Field(
        None, description="Variant-specific configuration"
    )
    visual_changes: Optional[VisualChanges] = Field(
        None,
        description=(
            "A visual experiment's page changes for this variant (#1545): "
            '{"version": 1, "changes": [...]}, at most 100 changes and 64 KiB. '
            "Only on a non-control variant of an experiment with visual_config. "
            "On an update, a variant sent without this field keeps the changes "
            "stored for the variant of the same name; null removes them. Stored "
            "and returned; nothing applies them to a page yet."
        ),
    )

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "name": "Treatment A",
                "description": "New button design",
                "is_control": False,
                "traffic_allocation": 50,
                "configuration": {"button_color": "blue", "button_text": "Buy Now"},
            }
        }
    )

    @field_validator("name", "description", "configuration", mode="before")
    @classmethod
    def refuse_unstorable_text(cls, value: Any, info: ValidationInfo) -> Any:
        """A variant's text the database cannot store answers 422 at the
        field. ``visual_changes`` refuses it in its own models."""
        return _refuse_unstorable_text(value, info)

    @field_validator("traffic_allocation")
    @classmethod
    def validate_traffic_allocation(cls, v: int) -> int:
        """Validate traffic allocation percentage."""
        if v < 0 or v > 100:
            raise ValueError("Traffic allocation must be between 0 and 100")
        return v


def _checked_targeting_rules(
    value: Optional[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Validate experiment ``targeting_rules`` on create and update.

    The value is returned as given (never rewritten), so running this twice
    gives the same result. The error text is fixed and never carries the
    submitted rules (see ``validate_experiment_targeting``).
    """
    try:
        validate_experiment_targeting(value)
    except TargetingRulesError as err:
        raise ValueError(str(err)) from None
    return value


def split_url_config_error(
    title: str, loc: Tuple[Union[str, int], ...], message: str
) -> ValidationError:
    """A refusal of ``split_url_config`` at *loc* inside it, raised from its
    field validator so the 422 names the rule's place (#393)."""
    return ValidationError.from_exception_data(
        title,
        [
            InitErrorDetails(
                type=PydanticCustomError(SPLIT_URL_CONFIG_ERROR, message),
                loc=loc,
                input=None,
            )
        ],
    )


class ExperimentBase(BaseModel):
    """Base model for experiment data."""

    name: str = Field(..., min_length=1, max_length=100, description="Experiment name")
    key: Optional[str] = Field(
        None,
        min_length=1,
        max_length=100,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$",
        description="Stable identifier used by SDKs (generated from the name when omitted)",
    )
    description: Optional[str] = Field(
        None, max_length=2000, description="Experiment description"
    )
    hypothesis: Optional[str] = Field(
        None, max_length=2000, description="Experiment hypothesis"
    )
    experiment_type: ExperimentType = Field(
        ExperimentType.A_B, description="Type of experiment"
    )
    targeting_rules: Optional[Dict[str, Any]] = Field(
        None, description="Rules for targeting users"
    )
    tags: Optional[List[str]] = Field(None, description="Tags for categorization")

    @field_validator(
        "name", "description", "hypothesis", "targeting_rules", "tags", mode="before"
    )
    @classmethod
    def refuse_unstorable_text(cls, value: Any, info: ValidationInfo) -> Any:
        """Text the database cannot store answers 422 at the field, before the
        rules are read. ``key`` already answers 422 for both characters."""
        return _refuse_unstorable_text(value, info)


class SequentialTestingConfigInput(BaseModel):
    """Configuration for enabling sequential testing on an experiment."""

    method: str = Field(
        default="msprt",
        pattern="^(msprt|always_valid)$",
        description=(
            "Sequential testing method: 'msprt'. 'always_valid' is accepted as "
            "an alias of it; the analysis reports 'msprt'."
        ),
    )
    alpha: FiniteFloat = Field(
        default=0.05,
        gt=0.0,
        le=0.2,
        description=(
            "Significance level of the mSPRT, above 0 and at most 0.2; the "
            "stopping boundary is 1/alpha."
        ),
    )
    tau_squared: FiniteFloat = Field(
        default=0.001,
        gt=0.0,
        le=1.0,
        description=(
            "mSPRT mixing parameter. For a conversion metric, the variance of "
            "the mixing distribution of the difference in proportions; for a "
            "revenue, count, duration or custom metric, a multiple of the "
            "per-user variance (the mixing variance is tau_squared times the "
            "variance per user pooled over both arms). The analysis uses at "
            "most 0.01 of it for a conversion metric and at most 0.001 for any "
            "other metric; a larger value is stored as it is."
        ),
    )
    spending_function: str = Field(
        default="obrien_fleming",
        pattern="^(obrien_fleming|pocock)$",
        description=(
            "Alpha spending function. Accepted and stored, but no "
            "alpha-spending table is computed yet."
        ),
    )
    planned_looks: int = Field(
        default=10,
        ge=1,
        le=100,
        description=(
            "Number of planned interim analyses. Accepted and stored, but no "
            "alpha-spending table is computed yet."
        ),
    )


#: The descriptions of the two stored analysis settings (#580).
CORRECTION_METHOD_DESCRIPTION = (
    "Multiple-comparison correction the results apply across the treatments "
    "of each metric, and across a funnel metric's steps: none, bonferroni or "
    "benjamini_hochberg (default). A "
    "request to the results may name another for that request only. Locked "
    "once the experiment leaves draft."
)
CONFIDENCE_LEVEL_DESCRIPTION = (
    "Confidence level the results use for significance and intervals, from "
    "0.80 to 0.99 (default 0.95). A request to the results may name another "
    "for that request only. Locked once the experiment leaves draft. CUPED "
    "follows it; sequential analysis does not."
)

#: ``visual_config`` on a create and an update (#1545).
VISUAL_CONFIG_DESCRIPTION = (
    "Makes this a visual experiment (#1545): "
    '{"version": 1, "editor_url": ..., "pages": [{"match": "exact"|"prefix", '
    '"url": ...}], "goals": [...]}, with 1 to 10 pages and 0 to 10 goals; each '
    "goal's event_name is the event_name of one of the metrics. Not on a split "
    "URL experiment. Cannot change once the experiment leaves draft. A visual draft "
    "keeps it (null is refused with 422), cannot be given a scheduled start, "
    "and starts only with POST /api/v1/experiments/{id}/start carrying its "
    "design_etag. Stored and returned; nothing applies it to a page yet."
)

#: The smallest traffic coverage (#1932). The largest is the model's
#: ``MAX_COVERAGE_PERCENTAGE``, 100, which enrols every eligible user.
MIN_COVERAGE_PERCENTAGE = 1

#: ``coverage_percentage`` on a create, an update and the response (#1932).
COVERAGE_DESCRIPTION = (
    "Beta. Traffic coverage: the share of eligible users the experiment "
    "enrols, a whole number from 1 to 100 (default 100). A new user who "
    "passes the global holdout, the exclusion group and the targeting rules "
    "is enrolled when a hash of their id and the experiment's key falls "
    "inside it; anyone else gets the control with `assigned: false` and "
    "reason `coverage`, and no assignment is recorded for them. Raising it "
    "enrols more users and moves nobody already in."
)
#: Ends the update's description of ``coverage_percentage``: when it may change.
COVERAGE_CHANGE_RULE = (
    " On a draft it may change with other fields. On an active or paused "
    "experiment it may only be raised (an equal value is accepted), and only "
    "when it is the one field sent. It cannot change once the experiment is "
    "completed or archived, and cannot be null."
)
#: The 422 message for a coverage that is not a whole number from 1 to 100.
COVERAGE_ERROR = "Coverage must be a whole number from 1 to 100."
#: The 422 message for a coverage below 1.
COVERAGE_BELOW_ONE_ERROR = (
    "Coverage must be at least 1. To stop enrolling users, pause the experiment."
)


def checked_coverage(value: Any) -> Any:
    """Refuse a ``coverage_percentage`` that is not a whole number from 1 to
    100, in the field's own words (#1932). Called from a ``mode="before"``
    validator, so it sees the raw value: 10.0, "10", true and null are
    refused as ``int_type``, never read as 10 or 1, and so is NaN given to
    the model directly. Over HTTP a NaN never gets here: the application's
    check of every JSON body (``finite_json``) refuses it first, as
    ``finite_number`` at the same place. A value below 1 is
    ``greater_than_equal`` and one above 100 ``less_than_equal``. Nothing in
    a message comes from the value."""
    if type(value) is not int:  # bool is an int subclass, and is refused
        raise PydanticCustomError("int_type", COVERAGE_ERROR)
    if value < MIN_COVERAGE_PERCENTAGE:
        raise PydanticCustomError("greater_than_equal", COVERAGE_BELOW_ONE_ERROR)
    if value > MAX_COVERAGE_PERCENTAGE:
        raise PydanticCustomError("less_than_equal", COVERAGE_ERROR)
    return value


class ExperimentCreate(ExperimentBase):
    """Model for creating a new experiment."""

    status: ExperimentStatus = Field(
        ExperimentStatus.DRAFT,
        description=(
            "Always `draft`: a new experiment is created as a draft, and any "
            "other value is refused with 422. Start it with "
            "`POST /api/v1/experiments/{id}/start`."
        ),
    )
    # #1545. Declared before `variants` and `metrics`, whose validators read it.
    visual_config: Optional[VisualConfig] = Field(
        default=None, description=VISUAL_CONFIG_DESCRIPTION
    )
    variants: List[VariantBase] = Field(
        ..., min_length=1, description="Experiment variants"
    )
    metrics: List[MetricBase] = Field(
        ...,
        description=(
            "Metrics to track: at least one, except on an experiment created "
            "with visual_config, which may have none until it starts (start "
            "still refuses an experiment without a metric). " + METRIC_NAMES_DESCRIPTION
        ),
    )

    # EP-021: Sequential testing
    sequential_testing_enabled: bool = Field(
        default=False, description="Enable sequential testing (mSPRT early stopping)."
    )
    sequential_testing_config: Optional[SequentialTestingConfigInput] = Field(
        default=None,
        description="Sequential testing configuration.",
    )

    # Issue #21: CUPED variance reduction
    variance_reduction_config: Optional[VarianceReductionConfig] = Field(
        default=None,
        description="CUPED / Winsorization variance-reduction configuration.",
    )

    # EP-035: Bayesian analysis (#216)
    bayesian_enabled: bool = Field(
        default=False,
        description=(
            "Compute Bayesian results for this experiment. When true and "
            "bayesian_config is omitted, the default BayesianConfig is stored."
        ),
    )
    bayesian_config: Optional[BayesianConfig] = Field(
        default=None,
        description="Bayesian analysis configuration (priors, loss threshold, ROPE).",
    )

    # Issue #22: MAB optimization type
    optimization_type: OptimizationType = Field(
        default=OptimizationType.FIXED,
        description="Traffic optimization algorithm (default: fixed A/B split).",
    )

    # EP-036: Split URL testing configuration. Declared after `variants` and
    # `experiment_type`, which its validator reads.
    split_url_config: Optional[SplitUrlConfig] = Field(
        default=None,
        description="Split URL experiment configuration (required when experiment_type=split_url).",
    )

    # #448: declared after `variants`, `experiment_type` and
    # `optimization_type`, which its validator reads.
    balance_within: Optional[BalanceWithin] = Field(
        default=None, description=BALANCE_WITHIN_DESCRIPTION
    )

    # #580: how the results judge this experiment
    correction_method: CorrectionMethod = Field(
        default=CorrectionMethod.BENJAMINI_HOCHBERG,
        description=CORRECTION_METHOD_DESCRIPTION,
    )
    confidence_level: FiniteFloat = Field(
        default=0.95,
        ge=0.80,
        le=0.99,
        description=CONFIDENCE_LEVEL_DESCRIPTION,
    )

    # #1932: not Optional, so null is refused as a value of the wrong type.
    coverage_percentage: StrictInt = Field(
        default=MAX_COVERAGE_PERCENTAGE,
        ge=MIN_COVERAGE_PERCENTAGE,
        le=MAX_COVERAGE_PERCENTAGE,
        description=COVERAGE_DESCRIPTION,
    )

    # #2598: how the results judge this experiment. Left out or null, the
    # experiment has none and nothing is stored. The create route refuses
    # them beside a bandit, and an absolute target above 1 for a conversion
    # lead metric, since those read other fields.
    decision_criteria: Optional[DecisionCriteria] = Field(
        default=None,
        description=DECISION_CRITERIA_DESCRIPTION
        + " Left out or null: the experiment has none, and its results answer "
        "as they do without them.",
    )

    # #2599: whom the results count. The create route refuses it beside a
    # bandit or a metric that counts the same event.
    activation_event_name: Optional[str] = Field(
        default=None,
        min_length=1,
        max_length=100,
        description=ACTIVATION_EVENT_DESCRIPTION
        + "  Left out or null: the results count every assigned user.",
    )

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "name": "Button Color Test",
                "description": "Testing different button colors on the checkout page",
                "hypothesis": "Changing the button color to blue will increase conversion rates",
                "experiment_type": "a_b",
                "status": "draft",
                "targeting_rules": {
                    "logical_operator": "AND",
                    "groups": [
                        {
                            "logical_operator": "AND",
                            "conditions": [
                                {
                                    "attribute": "country",
                                    "operator": "in",
                                    "value": ["US", "CA"],
                                },
                                {
                                    "attribute": "device",
                                    "operator": "in",
                                    "value": ["desktop", "mobile"],
                                },
                            ],
                        }
                    ],
                },
                "tags": ["checkout", "ui", "conversion"],
                "variants": [
                    {
                        "name": "Control",
                        "description": "Current green button",
                        "is_control": True,
                        "traffic_allocation": 50,
                        "configuration": {"button_color": "green"},
                    },
                    {
                        "name": "Treatment",
                        "description": "New blue button",
                        "is_control": False,
                        "traffic_allocation": 50,
                        "configuration": {"button_color": "blue"},
                    },
                ],
                "metrics": [
                    {
                        "name": "Conversion Rate",
                        "description": "Percentage of users who complete a purchase",
                        "event_name": "purchase",
                        "metric_type": "conversion",
                        "is_primary": True,
                    },
                    {
                        "name": "Revenue per user",
                        "description": (
                            "Each user's purchase values added up, averaged "
                            "over every assigned user"
                        ),
                        "event_name": "purchase",
                        "metric_type": "revenue",
                        "is_primary": False,
                    },
                ],
            }
        }
    )

    @field_validator("activation_event_name", mode="before")
    @classmethod
    def refuse_an_activation_event_that_cannot_be(
        cls, value: Any, info: ValidationInfo
    ) -> Any:
        """``_checked_activation_event`` (#2599)."""
        return _checked_activation_event(value, info)

    @field_validator("targeting_rules")
    @classmethod
    def validate_targeting_rules(
        cls, value: Optional[Dict[str, Any]]
    ) -> Optional[Dict[str, Any]]:
        """Refuse rules assignment would not apply as they read.

        Idempotent: the create route builds ``ExperimentCreate`` a second time
        from the first one's dump, and the value is returned unchanged.
        """
        return _checked_targeting_rules(value)

    @field_validator("coverage_percentage", mode="before")
    @classmethod
    def refuse_coverage_outside_1_to_100(cls, value: Any) -> Any:
        """A coverage that is not a whole number from 1 to 100 answers 422 at
        the field, in its own words (#1932); null included."""
        return checked_coverage(value)

    @field_validator("metrics")
    @classmethod
    def validate_metric_names(
        cls, value: List[MetricBase], info: ValidationInfo
    ) -> List[MetricBase]:
        """Refuse a repeated metric name (#1461); the list is returned as is.

        An empty list is refused with the ``too_short`` error a ``min_length``
        of 1 gives, unless the experiment is created with ``visual_config``
        (S2', #1545): a visual experiment's metrics are chosen in its editor.
        """
        if not value and info.data.get("visual_config") is None:
            raise PydanticKnownError(
                "too_short", {"field_type": "List", "min_length": 1, "actual_length": 0}
            )
        return refuse_duplicate_metric_names(value)

    @field_validator("split_url_config")
    @classmethod
    def validate_split_url_config(
        cls, config: Optional[SplitUrlConfig], info: ValidationInfo
    ) -> Optional[SplitUrlConfig]:
        """A split_url experiment's URL variants match its variants (#393).

        The 422 is at the rule's place inside ``split_url_config``. When
        ``variants`` was refused on its own there is nothing to compare.
        """
        experiment_type = info.data.get("experiment_type")
        variants = info.data.get("variants")
        if (
            config is None
            or variants is None
            or getattr(experiment_type, "value", experiment_type) != "split_url"
        ):
            return config
        problem = find_split_url_config_problem(config, variants)
        if problem is not None:
            raise split_url_config_error(cls.__name__, problem.loc, problem.message)
        return config

    @field_validator("balance_within")
    @classmethod
    def validate_balance_within(
        cls, value: Optional[BalanceWithin], info: ValidationInfo
    ) -> Optional[BalanceWithin]:
        """A bandit, a split URL experiment or a split not in steps of 5 cannot
        balance (#448). When ``variants`` was refused on its own there is no
        split to judge. Idempotent: the value is returned as given."""
        variants = info.data.get("variants")
        if value is None or variants is None:
            return value
        problem = balance_problem(
            value,
            optimization_type=info.data.get("optimization_type"),
            experiment_type=info.data.get("experiment_type"),
            allocations=[variant.traffic_allocation for variant in variants],
        )
        if problem is not None:
            raise balance_within_error(problem)
        return value

    @model_validator(mode="after")
    def default_bayesian_config(self):
        """Turning Bayesian analysis on without a config stores the defaults."""
        if self.bayesian_enabled and self.bayesian_config is None:
            self.bayesian_config = BayesianConfig()
        return self

    @model_validator(mode="after")
    def validate_variants(self):
        """Validate that there is at least one control variant."""
        if not any(variant.is_control for variant in self.variants):
            raise ValueError("At least one variant must be marked as control")

        # Check that traffic allocations sum to 100
        total_allocation = sum(variant.traffic_allocation for variant in self.variants)
        if total_allocation != 100:
            raise ValueError(
                f"Traffic allocations must sum to 100% (currently {total_allocation}%)"
            )

        return self

    @model_validator(mode="after")
    def validate_visual_design(self):
        """A visual experiment's rules across fields (#1545): no visual
        settings on a split URL experiment, page changes only beside
        ``visual_config`` and never on the control, and every goal's
        event name one of the metrics'. The 422 is at the rule's place."""
        problem = visual_write_problem(
            self.experiment_type, self.visual_config, self.variants, self.metrics
        )
        if problem is not None:
            raise visual_write_error(type(self).__name__, problem)
        return self


#: ``ExperimentUpdate`` fields stored in a NOT NULL column. An update may leave
#: any of them out, but may not set one to null (#541).
NOT_NULL_UPDATE_FIELDS = (
    "name",
    "status",
    "experiment_type",
    "sequential_testing_enabled",
    "optimization_type",
    "correction_method",
    "confidence_level",
    "coverage_percentage",
)


#: Ends the description of each analysis setting an update may change only on
#: a draft (#848), as #580's two say it.
ANALYSIS_SETTING_DRAFT_ONLY = "Changeable only while the experiment is a draft."


#: The one message for a ``schedule`` sent to ``PUT /experiments/{id}`` (#595).
SCHEDULE_ON_UPDATE_REFUSED = (
    "schedule is not applied by this endpoint; use "
    "PUT /api/v1/experiments/{experiment_id}/schedule"
)


class ExperimentUpdate(BaseModel):
    """Model for updating an experiment.

    Every field is optional: a field left out is not changed. `name`,
    `status`, `experiment_type`, `sequential_testing_enabled`,
    `optimization_type`, `correction_method`, `confidence_level` and
    `coverage_percentage` cannot be set to null; a request that does is
    refused with 422.
    """

    # The NOT_NULL_UPDATE_FIELDS default to None only to mean "not sent":
    # pydantic does not validate a default, so leaving one out is accepted,
    # while an explicit null reaches ``refuse_null`` below.
    name: str = Field(None, min_length=1, max_length=100, description="Experiment name")
    description: Optional[str] = Field(
        None, max_length=2000, description="Experiment description"
    )
    hypothesis: Optional[str] = Field(
        None, max_length=2000, description="Experiment hypothesis"
    )
    status: ExperimentStatus = Field(
        None,
        description=(
            "Not changed by an update. A value equal to the current status is "
            "accepted and changes nothing; any other value is refused with 422. "
            "Status changes through `POST /api/v1/experiments/{id}/start`, "
            "`/pause`, `/complete` or `/archive`."
        ),
    )
    experiment_type: ExperimentType = Field(None, description="Type of experiment")
    targeting_rules: Optional[Dict[str, Any]] = Field(
        None, description="Rules for targeting users"
    )
    tags: Optional[List[str]] = Field(None, description="Tags for categorization")
    variants: Optional[List[VariantBase]] = Field(
        None, description="Experiment variants"
    )
    metrics: Optional[List[MetricBase]] = Field(
        None,
        min_length=1,
        description=(
            "Metrics to track, replacing the stored ones: at least one, so an "
            "empty list is refused with 422. "
            + METRIC_NAMES_DESCRIPTION
            + " Left out or null, the metrics are not changed. Changeable only "
            "while the experiment is a draft."
        ),
    )
    # Declared only so a request carrying it is refused (#595). Without the
    # declaration pydantic's default ``extra="ignore"`` would drop the key and
    # answer 200, which is the defect: the update never applied a schedule.
    schedule: Optional[ScheduleConfig] = Field(
        None,
        description=(
            "Not accepted. A request that contains `schedule`, with any value "
            "including null, is refused with 422. Schedule an experiment with "
            "`PUT /api/v1/experiments/{experiment_id}/schedule`."
        ),
        json_schema_extra={"deprecated": True},
    )

    # EP-021: Sequential testing. #848: this and the analysis settings below
    # are refused outside draft, like #580's two.
    sequential_testing_enabled: bool = Field(
        default=None,
        description=(
            "Enable or disable sequential testing. " + ANALYSIS_SETTING_DRAFT_ONLY
        ),
    )
    sequential_testing_config: Optional[SequentialTestingConfigInput] = Field(
        default=None,
        description="Sequential testing configuration. " + ANALYSIS_SETTING_DRAFT_ONLY,
    )

    # Issue #21: CUPED variance reduction
    variance_reduction_config: Optional[VarianceReductionConfig] = Field(
        default=None,
        description=(
            "CUPED / Winsorization variance-reduction configuration. "
            + ANALYSIS_SETTING_DRAFT_ONLY
        ),
    )

    # EP-035: Bayesian analysis (#216). bayesian_decision is not accepted:
    # it is computed by the analysis, never set by a client.
    bayesian_enabled: Optional[bool] = Field(
        default=None,
        description=(
            "Turn Bayesian analysis on or off. Turning it on with no stored or "
            "supplied bayesian_config stores the default BayesianConfig. "
            + ANALYSIS_SETTING_DRAFT_ONLY
        ),
    )
    bayesian_config: Optional[BayesianConfig] = Field(
        default=None,
        description=(
            "Bayesian analysis configuration (priors, loss threshold, ROPE). "
            + ANALYSIS_SETTING_DRAFT_ONLY
        ),
    )

    # Issue #22: MAB optimization type; draft only (#2532)
    optimization_type: OptimizationType = Field(
        default=None,
        description="Traffic optimization algorithm."
        " Changeable only while the experiment is a draft.",
    )

    # EP-036: Split URL testing configuration
    split_url_config: Optional[SplitUrlConfig] = Field(
        default=None,
        description="Split URL experiment configuration.",
    )

    # #448: draft only, judged with the rest of the experiment as it would be
    # stored (the update route).
    balance_within: Optional[BalanceWithin] = Field(
        default=None,
        description=BALANCE_WITHIN_DESCRIPTION
        + " Changeable only while the experiment is a draft.",
    )

    # #1545: a visual experiment's pages, editor page and goals; draft only.
    visual_config: Optional[VisualConfig] = Field(
        default=None,
        description=VISUAL_CONFIG_DESCRIPTION
        + " Refused with 422 on a draft that has a scheduled start.",
    )

    # #580: how the results judge this experiment; draft only
    correction_method: CorrectionMethod = Field(
        default=None,
        description=CORRECTION_METHOD_DESCRIPTION
        + " Changeable only while the experiment is a draft; cannot be null.",
    )
    confidence_level: FiniteFloat = Field(
        default=None,
        ge=0.80,
        le=0.99,
        description=CONFIDENCE_LEVEL_DESCRIPTION
        + " Changeable only while the experiment is a draft; cannot be null.",
    )

    # #1932: who may change it and when is the update route's rule
    # (``_refuse_coverage_change``); the schema holds the value to 1-100.
    coverage_percentage: StrictInt = Field(
        default=None,
        ge=MIN_COVERAGE_PERCENTAGE,
        le=MAX_COVERAGE_PERCENTAGE,
        description=COVERAGE_DESCRIPTION + COVERAGE_CHANGE_RULE,
    )

    # #2598: draft only (FIXED_AFTER_DRAFT); null removes them. The update
    # route judges them with the experiment as it would be stored.
    decision_criteria: Optional[DecisionCriteria] = Field(
        default=None,
        description=DECISION_CRITERIA_DESCRIPTION
        + " Left out, they are not changed; null removes them. Changeable only "
        "while the experiment is a draft.",
    )

    # #2599: draft only (FIXED_AFTER_DRAFT); null removes it. The update route
    # judges it with the experiment as it would be stored.
    activation_event_name: Optional[str] = Field(
        default=None,
        min_length=1,
        max_length=100,
        description=ACTIVATION_EVENT_DESCRIPTION
        + "  Left out, it is not changed; null removes it.",
    )

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "name": "Updated Button Color Test",
                "description": "Testing different button colors with updated hypothesis",
                "hypothesis": "Changing the button color to dark blue will increase conversion rates",
                "tags": ["checkout", "ui", "conversion", "updated"],
            }
        }
    )

    @field_validator(*NOT_NULL_UPDATE_FIELDS, mode="before")
    @classmethod
    def refuse_null(cls, value: Any, info: ValidationInfo) -> Any:
        """Refuse an explicit null for a field stored in a NOT NULL column."""
        if value is None:
            raise PydanticCustomError(
                "null_not_allowed", f"{info.field_name} cannot be null"
            )
        return value

    @field_validator("coverage_percentage", mode="before")
    @classmethod
    def refuse_coverage_outside_1_to_100(cls, value: Any) -> Any:
        """As on a create (#1932); null is left to ``refuse_null``, so it is
        ``null_not_allowed`` whichever of the two runs first."""
        if value is None:
            return value
        return checked_coverage(value)

    @field_validator("activation_event_name", mode="before")
    @classmethod
    def refuse_an_activation_event_that_cannot_be(
        cls, value: Any, info: ValidationInfo
    ) -> Any:
        """As on a create (#2599)."""
        return _checked_activation_event(value, info)

    @field_validator("schedule", mode="before")
    @classmethod
    def refuse_schedule(cls, value: Any) -> Any:
        """Refuse ``schedule`` on presence, whatever its value (#595).

        A ``before`` validator runs before ``ScheduleConfig`` is validated, so
        a valid schedule, an invalid one, ``{}`` and null all get this one
        message, and nothing in it comes from the value. It does not run when
        the key is absent: pydantic does not validate a default.
        """
        raise PydanticCustomError("value_error", SCHEDULE_ON_UPDATE_REFUSED)

    @field_validator(
        "name", "description", "hypothesis", "targeting_rules", "tags", mode="before"
    )
    @classmethod
    def refuse_unstorable_text(cls, value: Any, info: ValidationInfo) -> Any:
        """Text the database cannot store answers 422 at the field, as on a
        create."""
        return _refuse_unstorable_text(value, info)

    @field_validator("targeting_rules")
    @classmethod
    def validate_targeting_rules(
        cls, value: Optional[Dict[str, Any]]
    ) -> Optional[Dict[str, Any]]:
        """Refuse rules assignment would not apply as they read."""
        return _checked_targeting_rules(value)

    @field_validator("metrics")
    @classmethod
    def validate_metric_names(
        cls, value: Optional[List[MetricBase]]
    ) -> Optional[List[MetricBase]]:
        """Refuse a repeated metric name (#1461), as a create does.

        Runs after ``min_length``, so an empty list keeps the ``too_short``
        error a create gives it; null passes and changes nothing.
        """
        return refuse_duplicate_metric_names(value)

    @model_validator(mode="after")
    def validate_variants(self):
        """Validate variants if provided."""
        if self.variants is not None:
            if not any(variant.is_control for variant in self.variants):
                raise ValueError("At least one variant must be marked as control")

            # Check that traffic allocations sum to 100
            total_allocation = sum(
                variant.traffic_allocation for variant in self.variants
            )
            if total_allocation != 100:
                raise ValueError(
                    f"Traffic allocations must sum to 100% (currently {total_allocation}%)"
                )

        return self


class VariantResponse(BaseModel):
    """Model for variant response data."""

    id: UUID4
    name: str
    description: Optional[str] = None
    is_control: bool
    traffic_allocation: int
    configuration: Optional[Dict[str, Any]] = None
    visual_changes: Optional[Dict[str, Any]] = Field(
        None,
        description="The variant's page changes, as stored (#1545); null when none.",
    )
    experiment_id: UUID4
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class MetricResponse(BaseModel):
    """Model for metric response data."""

    id: UUID4
    name: str
    description: Optional[str] = None
    event_name: str
    metric_type: str = Field(..., description=METRIC_TYPE_DESCRIPTION)
    is_primary: bool
    aggregation_method: str = Field(..., description=AGGREGATION_METHOD_DESCRIPTION)
    minimum_sample_size: int
    expected_effect: Optional[float] = None
    event_value_path: Optional[str] = Field(
        None, description=EVENT_VALUE_PATH_DESCRIPTION
    )
    lower_is_better: bool
    conversion_window_hours: Optional[int] = Field(
        None, description=CONVERSION_WINDOW_DESCRIPTION
    )
    delay_hours: Optional[int] = Field(None, description=DELAY_DESCRIPTION)
    lookback_hours: Optional[int] = Field(None, description=LOOKBACK_DESCRIPTION)
    unavailable_reason: Optional[Literal["metric_definition_lost"]] = Field(
        None, description=METRIC_UNAVAILABLE_DESCRIPTION
    )
    definition: MetricDefinition = Field(
        None, description=METRIC_DEFINITION_DESCRIPTION
    )
    guardrail: Optional[GuardrailResponse] = Field(
        None, description=GUARDRAIL_STATE_DESCRIPTION
    )
    library_metric_id: Optional[UUID] = Field(
        None, description=LIBRARY_METRIC_ID_DESCRIPTION
    )
    experiment_id: UUID4
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ExperimentResponse(BaseModel):
    """Model for experiment response data."""

    id: UUID4
    name: str
    key: Optional[str] = None
    description: Optional[str] = None
    hypothesis: Optional[str] = None
    experiment_type: str
    status: str
    targeting_rules: Optional[Dict[str, Any]] = None
    tags: Optional[List[str]] = None
    # Null once the creator's account has been removed (the column is
    # ON DELETE SET NULL): such an experiment still reads and lists, with
    # `owner_id: null`.
    owner_id: Optional[UUID4] = None
    start_date: Optional[datetime] = None
    end_date: Optional[datetime] = None
    resume_at: Optional[datetime] = Field(
        None,
        description=(
            "When a PAUSED experiment is scheduled to resume, set by PUT "
            "/experiments/{id}/schedule on a paused experiment. Null when no "
            "resume is scheduled; any change of status clears it."
        ),
    )
    created_at: datetime
    updated_at: datetime
    variants: List[VariantResponse]
    metrics: List[MetricResponse]

    # EP-021: Sequential testing
    sequential_testing_enabled: bool = False
    sequential_testing_method: Optional[str] = None
    sequential_testing_config: Optional[Dict[str, Any]] = None

    # EP-022: Mutual exclusion group
    mutual_exclusion_group_id: Optional[UUID4] = None

    # Issue #21: CUPED variance reduction
    variance_reduction_config: Optional[Dict[str, Any]] = None

    # EP-035: Bayesian analysis (#216)
    bayesian_enabled: bool = False
    bayesian_config: Optional[Dict[str, Any]] = None
    bayesian_decision: Optional[str] = Field(
        None,
        description=(
            "The latest Bayesian stopping recommendation (CONTINUE, STOP_WINNER, "
            "STOP_EQUIVALENT or STOP_FUTILE), computed by the analysis. Read-only: "
            "nothing stops the experiment on it."
        ),
    )

    # Issue #22: MAB optimization type
    optimization_type: OptimizationType = OptimizationType.FIXED

    # Free-form notes/insights (POST /experiments/{id}/metadata)
    experiment_metadata: Optional[Dict[str, Any]] = None

    # EP-036: Split URL testing configuration
    split_url_config: Optional[Dict[str, Any]] = None

    # #448: echoed, so a client learns whether the server stored it (an older
    # server ignores the field and answers 200 without it).
    balance_within: Optional[Dict[str, Any]] = Field(
        None,
        description=(
            "Beta. What the experiment balances its split within: "
            '`{"attribute": ..., "values": [...]}`, `{"segments": [...]}`, or '
            "null when it balances nothing."
        ),
    )

    # #1545: a visual experiment's settings, and the version of its design.
    visual_config: Optional[Dict[str, Any]] = Field(
        None,
        description=(
            "The experiment's visual settings, as stored (#1545); null for an "
            "experiment that is not visual."
        ),
    )
    design_etag: Optional[str] = Field(
        None,
        description=(
            "A visual experiment's design version (#1545): the SHA-256 hex of "
            "its targeting rules, exclusion group, balance_within (when set), "
            "visual_config and every field of every variant and metric. Any "
            "change to one of them "
            "changes it. Starting a visual draft sends it in the body of POST "
            "/api/v1/experiments/{id}/start, and a different value answers 409. "
            "Null for an experiment that is not visual."
        ),
    )

    # #580: how the results judge this experiment. The defaults are what the
    # migration backfilled; ExperimentService._experiment_to_dict copies the
    # stored values, so a response never reports a default over a choice.
    correction_method: CorrectionMethod = Field(
        default=CorrectionMethod.BENJAMINI_HOCHBERG,
        description=CORRECTION_METHOD_DESCRIPTION,
    )
    confidence_level: float = Field(
        default=0.95, description=CONFIDENCE_LEVEL_DESCRIPTION
    )

    # #1932: the default is what every row read before the field existed
    # holds (the migration's server default), so a detail cached by an
    # earlier release still reads. _experiment_to_dict copies the stored
    # value, never this default.
    coverage_percentage: int = Field(
        default=MAX_COVERAGE_PERCENTAGE, description=COVERAGE_DESCRIPTION
    )

    # #2598: echoed as stored, so a client can tell whether the server kept
    # what it sent (an older server ignores the field). A plain object, not
    # the request's model: a stored value is answered, never re-judged here.
    decision_criteria: Optional[Dict[str, Any]] = Field(
        None,
        description=(
            "Beta. How the results judge this experiment, as stored: "
            '`{"target_effect": null | {"kind", "value"}, "min_runtime_days"}`, '
            "or null when it has none."
        ),
    )

    # #2599: echoed as stored, for the same reason.
    activation_event_name: Optional[str] = Field(
        None,
        description=ACTIVATION_EVENT_DESCRIPTION
        + "  null when the experiment has none.",
    )

    model_config = ConfigDict(from_attributes=True)

    @field_validator("status", "experiment_type", mode="before")
    @classmethod
    def convert_enum_to_string(cls, value):
        """Convert enum values to strings before validation."""
        if hasattr(value, "value"):
            return value.value
        return value


class ExperimentStartRequest(BaseModel):
    """The optional body of ``POST /api/v1/experiments/{id}/start`` (#1545).

    No body, ``null`` and ``{}`` all start as before. An unknown key is
    ignored, as on ``PUT /experiments/{id}`` (#595).
    """

    model_config = ConfigDict(extra="ignore")

    design_etag: Optional[str] = Field(
        None,
        max_length=128,
        description=(
            "Required to start a visual draft: the design_etag of the version "
            "being started, as GET /api/v1/experiments/{id} returned it. "
            "Missing answers 400; different from the experiment's current one "
            "answers 409 and nothing is started. Ignored for any other "
            "experiment and on a resume."
        ),
    )


class ExperimentDetailResponse(ExperimentResponse):
    """The answer of ``GET /api/v1/experiments/{experiment_id}`` (#921).

    ``ExperimentResponse`` plus the owner's display name. Only that read
    carries it: the list and every other experiment route answer with
    ``ExperimentResponse``.
    """

    owner_name: Optional[str] = Field(
        None,
        description=(
            "The display name of the user who created the experiment: their "
            "full name, else their username when it contains no '@', else "
            "null. Never their email. Null when the experiment has no owner. "
            "Looked up on every read."
        ),
    )


class ExperimentListResponse(BaseModel):
    """Model for paginated experiment list response."""

    items: List[ExperimentResponse]
    total: int
    skip: int
    limit: int

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "items": [
                    {
                        "id": "123e4567-e89b-12d3-a456-426614174000",
                        "name": "Button Color Test",
                        "description": "Testing different button colors",
                        "status": "active",
                        "total_users": 1000,
                        "created_at": "2023-01-01T00:00:00Z",
                    }
                ],
                "total": 1,
                "skip": 0,
                "limit": 100,
            }
        }
    )


class ExperimentResultMetric(BaseModel):
    """Model for experiment result metric data."""

    name: str
    control_value: float
    variant_values: Dict[str, float]
    differences: Dict[str, float]  # Difference from control
    p_values: Dict[str, float]  # Statistical significance
    significant: Dict[str, bool]  # Is the difference statistically significant
    confidence_intervals: Dict[str, List[float]]  # 95% confidence intervals

    model_config = ConfigDict(from_attributes=True)


class ExperimentResults(BaseModel):
    """Model for experiment results."""

    experiment_id: UUID4
    experiment_name: str
    status: str
    start_date: Optional[datetime]
    end_date: Optional[datetime]
    metrics: List[ExperimentResultMetric]
    sample_sizes: Dict[str, int]
    conclusion: Optional[str] = None
    recommended_variant: Optional[str] = None

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "experiment_id": "123e4567-e89b-12d3-a456-426614174000",
                "experiment_name": "Button Color Test",
                "status": "completed",
                "start_date": "2023-01-01T00:00:00Z",
                "end_date": "2023-01-15T00:00:00Z",
                "metrics": [
                    {
                        "name": "Conversion Rate",
                        "control_value": 0.10,
                        "variant_values": {"Treatment": 0.12},
                        "differences": {"Treatment": 0.02},
                        "p_values": {"Treatment": 0.03},
                        "significant": {"Treatment": True},
                        "confidence_intervals": {"Treatment": [0.01, 0.03]},
                    }
                ],
                "sample_sizes": {"Control": 5000, "Treatment": 5000},
                "conclusion": "The blue button significantly improved conversion rates by 20%",
                "recommended_variant": "Treatment",
            }
        }
    )
