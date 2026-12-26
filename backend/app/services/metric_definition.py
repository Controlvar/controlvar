"""How a metric's definition is stored, answered and copied (#2599).

This module is the one place that reads or writes the four columns #2599 adds
to the metrics of experiments and of the metric library: ``kind``, ``definition``,
``delay_hours`` and ``lookback_hours``
(``test_metric_kind_columns_have_no_reader.py`` holds every other file to
naming them only as a request or response field or a column list). It reads
them with a default, so a row without them is a metric as before.

**Storage.** A public metric type is stored as an existing ``metric_type``
label and a ``kind`` (``PUBLIC_TYPES``): ``retention`` is stored as
``conversion`` with ``kind`` ``retention``, and every type an earlier release
knows is stored as itself with ``kind`` null. No enum label is added, so a
release that knows nothing of kinds still reads every row.

**The placeholder.** A metric that uses something an earlier release does not
know (a kind, a delay or a lookback: ``uses_a_new_setting``) stores a
reserved placeholder as its ``event_name``, ``RESERVED_EVENT_NAME_PREFIX``
followed by ``metric:`` and the row's own id, and its real event in
``definition`` (``{"event_name": ...}``). The tracking API refuses an event
name with that prefix, so an earlier release, which counts the stored
``event_name``, finds no event of such a metric, never a count without its
delay. For metrics set up in 0.54.0, an older release shows them as zero,
never an error, and decides nothing from them: a lead metric that holds a new
setting cannot carry an absolute target or a ROPE, and a bandit's lead cannot
have a delay or a lookback (``ABSOLUTE_TARGET_ON_NEW_SETTING``,
``ROPE_ON_NEW_SETTING``, ``BANDIT_LEAD_WITH_WINDOWS``), the settings zero
against zero could meet.

**Answers.** ``public_type`` and ``public_event`` are what a response, the
audit log and the design etag read: the public type, and the real event (the
first of the definition's). They never return the placeholder and never
raise. A metric whose placeholder has no definition (an earlier release's
draft save or clone dropped it: ``definition_lost``) has no public event: its
``event_name`` answers ``""`` (``LOST_EVENT_NAME``), beside
``unavailable_reason`` ``metric_definition_lost``.

**Writes.** ``store`` writes a new row from what a request sent (create, a
draft's save, a library metric's create and change); ``copy_definition``
copies one row's definition onto another (clone) as stored, without resolving
it, and builds the placeholder again from the new row's id.
"""

from __future__ import annotations

import copy
import uuid
from typing import Any, Dict, Mapping, Optional, Tuple

from backend.app.models.event import RESERVED_EVENT_NAME_PREFIX
from backend.app.models.experiment import MetricType

#: What a stored placeholder starts with: the tracking API's reserved prefix,
#: so no tracked event can carry it (#2628).
PLACEHOLDER_PREFIX = f"{RESERVED_EVENT_NAME_PREFIX}metric:"

#: The kind a public type is stored with, beside its label. Retention (#2599)
#: is a conversion counted inside a window that starts after a delay.
RETENTION_KIND = "retention"

#: Each public metric type: the ``metric_type`` label it is stored as, and its
#: ``kind`` (null for a type every release knows). The one mapping, for an
#: experiment's metrics and a library metric's alike.
PUBLIC_TYPES: Dict[str, Tuple[MetricType, Optional[str]]] = {
    "conversion": (MetricType.CONVERSION, None),
    "revenue": (MetricType.REVENUE, None),
    "count": (MetricType.COUNT, None),
    "duration": (MetricType.DURATION, None),
    "custom": (MetricType.CUSTOM, None),
    "retention": (MetricType.CONVERSION, RETENTION_KIND),
}

#: ``unavailable_reason`` of a metric whose definition was lost.
DEFINITION_LOST = "metric_definition_lost"
DEFINITION_LOST_SENTENCE = (
    "This metric's definition was lost by an older version of the server; "
    "edit the metric again."
)
#: What a lost definition's ``event_name`` answers: a metric with no event.
#: A save that sends it back is refused (an event name is 1 to 100
#: characters), which is the "edit it again" the reason asks for.
LOST_EVENT_NAME = ""

#: The window columns, in the order the request and the response list them.
WINDOW_FIELDS = ("delay_hours", "lookback_hours")
#: The four columns, for a column list (the audit log, the design etag).
COLUMNS = ("kind", "definition", "delay_hours", "lookback_hours")
#: The two a row's public type and event are read from, beside its
#: ``metric_type`` and ``event_name``.
STORED_COLUMNS = ("kind", "definition")


def _field(row: Any, name: str) -> Any:
    """A field of a row, a schema or a dict, or ``None`` (also for a row of a
    model that has no such column)."""
    if row is None:
        return None
    if isinstance(row, Mapping):
        return row.get(name)
    return getattr(row, name, None)


def _hours(value: Any) -> Optional[int]:
    """A stored number of hours, or ``None`` for anything that is not one (a
    test double's attribute included)."""
    return value if type(value) is int else None


def stored_kind(row: Any) -> Optional[str]:
    """The row's ``kind`` as stored, or ``None`` (no kind: its type is its
    ``metric_type``)."""
    value = _field(row, "kind")
    return value if isinstance(value, str) and value else None


def stored_definition(row: Any) -> Optional[Dict[str, Any]]:
    """The row's ``definition`` as stored (a dict), or ``None``."""
    value = _field(row, "definition")
    return value if isinstance(value, dict) else None


def windows(row: Any) -> Tuple[Optional[int], Optional[int]]:
    """The row's delay and lookback, in hours, each ``None`` for none."""
    return _hours(_field(row, "delay_hours")), _hours(_field(row, "lookback_hours"))


def is_placeholder(name: Any) -> bool:
    """Whether *name* is a stored placeholder rather than an event's name."""
    return isinstance(name, str) and name.startswith(RESERVED_EVENT_NAME_PREFIX)


def placeholder(row_id: Any) -> str:
    """The placeholder ``event_name`` of the row with id *row_id*."""
    return f"{PLACEHOLDER_PREFIX}{row_id}"


def definition_lost(row: Any) -> bool:
    """Whether the row stores a placeholder with no definition: an earlier
    release's draft save or clone wrote the placeholder back without the
    definition. Keyed on the placeholder, never on ``kind``: a conversion
    with a delay has no kind and is not lost."""
    return is_placeholder(_field(row, "event_name")) and stored_definition(row) is None


def _first_event(definition: Mapping[str, Any]) -> Optional[str]:
    """The first event a definition names: its ``event_name``, its
    numerator's, or its first step's; ``None`` when it names none."""
    for candidate in (
        definition.get("event_name"),
        (definition.get("numerator") or {}).get("event_name")
        if isinstance(definition.get("numerator"), Mapping)
        else definition.get("numerator"),
        (definition.get("steps") or [None])[0]
        if isinstance(definition.get("steps"), list)
        else None,
    ):
        if isinstance(candidate, Mapping):
            candidate = candidate.get("event_name")
        if isinstance(candidate, str) and candidate:
            return candidate
    return None


def public_event(row: Any) -> str:
    """The event a response, the audit log and the design etag show for the
    row: its stored ``event_name``, or, for a placeholder, the first event of
    its definition; ``LOST_EVENT_NAME`` when there is none. Never the
    placeholder, and never raises."""
    name = _field(row, "event_name")
    if not is_placeholder(name):
        return name
    definition = stored_definition(row)
    found = _first_event(definition) if definition is not None else None
    return found if found is not None else LOST_EVENT_NAME


def public_type(row: Any) -> Optional[str]:
    """The type a response shows for the row: its kind when it has one, else
    its stored ``metric_type`` as text. Never raises."""
    kind = stored_kind(row)
    if kind is not None:
        return kind
    value = _field(row, "metric_type")
    if value is None:
        return None
    return value.value if hasattr(value, "value") else str(value)


def unavailable_reason(row: Any) -> Optional[str]:
    """``DEFINITION_LOST`` for a row whose definition was lost, else None."""
    return DEFINITION_LOST if definition_lost(row) else None


def window_keys(row: Any) -> Dict[str, Any]:
    """The row's windows under their response keys, each None for none: what
    a metric's results answer beside its ``conversion_window_hours``."""
    delay, lookback = windows(row)
    return {"delay_hours": delay, "lookback_hours": lookback}


def answer_fields(row: Any) -> Dict[str, Any]:
    """The response fields of the row that #2599 adds: its windows and why it
    cannot be analysed, each None when it has none."""
    return {**window_keys(row), "unavailable_reason": unavailable_reason(row)}


def open_window_hours(row: Any) -> Optional[int]:
    """How long after the assignment a user's window of the row closes, for
    the results' ``open_window_users``: its delay plus its conversion window
    (either alone when the other is null). None without either, and with a
    lookback, whose window is placed at the end of counting, not after each
    assignment."""
    delay, lookback = windows(row)
    window = _hours(_field(row, "conversion_window_hours"))
    if lookback is not None or (delay is None and window is None):
        return None
    return (delay or 0) + (window or 0)


def stored_as(public: Any) -> Optional[Tuple[MetricType, Optional[str]]]:
    """The ``(label, kind)`` a public metric type is stored as, or ``None``
    for a type with no entry. *public* is a member of either ``MetricType``
    or its value, in any case; ``None`` is a conversion (the default)."""
    if public is None:
        return PUBLIC_TYPES["conversion"]
    if isinstance(public, MetricType):
        return public, None
    return PUBLIC_TYPES.get(str(getattr(public, "value", public)).strip().lower())


def uses_a_new_setting(
    kind: Optional[str], delay: Optional[int], lookback: Optional[int]
) -> bool:
    """Whether a metric uses something a release before #2599 does not read
    (a kind, a delay or a lookback): it then stores the placeholder."""
    return kind is not None or delay is not None or lookback is not None


def store(
    row: Any,
    *,
    kind: Optional[str],
    event_name: str,
    delay: Optional[int],
    lookback: Optional[int],
) -> None:
    """Write a metric's definition onto *row* (a new row of an experiment's
    metrics or of the metric library, its ``metric_type`` already the stored
    label): its
    kind, its windows and, when it uses a new setting, the placeholder built
    from the row's own id (given here when the row has none yet) as its
    ``event_name`` with the real event in ``definition``; otherwise the real
    event as its ``event_name`` and no definition. A single-event metric's
    definition is always built from *event_name* here, never carried over."""
    row.kind = kind
    row.delay_hours = delay
    row.lookback_hours = lookback
    if uses_a_new_setting(kind, delay, lookback):
        if getattr(row, "id", None) is None:
            row.id = uuid.uuid4()
        row.definition = {"event_name": event_name}
        row.event_name = placeholder(row.id)
    else:
        row.definition = None
        row.event_name = event_name


def copy_definition(source: Any, target: Any) -> None:
    """Copy *source*'s definition onto *target* (a clone's metric, its id
    already set), as stored and without resolving it: its kind, definition
    and windows; a placeholder is built again from *target*'s own id, and any
    other ``event_name`` is copied. A lost definition stays lost."""
    target.kind = stored_kind(source)
    target.definition = copy.deepcopy(stored_definition(source))
    target.delay_hours, target.lookback_hours = windows(source)
    name = _field(source, "event_name")
    target.event_name = placeholder(target.id) if is_placeholder(name) else name


def carried_over(sent: Dict[str, Any], stored: Any) -> Dict[str, Any]:
    """*sent* (one metric of a draft's save, its unset fields left out) with
    each window it left out taken from *stored*, the metric of the same name
    the save replaces (#1545's rule: left out keeps, null clears). Nothing is
    carried over without a stored metric of that name."""
    carried = dict(sent)
    delay, lookback = windows(stored)
    for field, value in zip(WINDOW_FIELDS, (delay, lookback)):
        # A window the stored metric does not have is left out, which is the
        # same as null.
        if field not in carried and value is not None:
            carried[field] = value
    return carried


def sent_windows(data: Mapping[str, Any]) -> Tuple[Optional[int], Optional[int]]:
    """The delay and lookback a request's metric holds (None when absent)."""
    return _hours(data.get("delay_hours")), _hours(data.get("lookback_hours"))


#: The refusals of a metric's windows (422 at the field named), each one
#: fixed sentence. The bounds of each number (1 to 8760) are the schema's.
RETENTION_NEEDS_DELAY = (
    "A retention metric needs delay_hours: how long after each user's "
    "assignment its window starts (N days is N x 24 hours)."
)
RETENTION_NEEDS_WINDOW = (
    "A retention metric needs conversion_window_hours: how long its window lasts."
)
RETENTION_NO_LOOKBACK = "A retention metric cannot have lookback_hours."
LOOKBACK_WITH_WINDOW = (
    "lookback_hours cannot be set with conversion_window_hours: send one of "
    "them, and null for the other."
)
GUARDRAIL_WITH_WINDOWS = (
    "A guardrail cannot be set on a metric with delay_hours or lookback_hours for now."
)

#: The refusals that keep an earlier release from deciding anything from a
#: metric it reads as zero (#2599): a lead metric that holds a new setting
#: (``holds_a_new_setting``) cannot carry an absolute target or a Bayesian
#: ROPE, which zero against zero can meet, and a bandit cannot allocate by a
#: lead with a delay or a lookback, which it would count as no conversion.
#: Each sentence names what to send instead and promises no version.
ABSOLUTE_TARGET_ON_NEW_SETTING = (
    "decision_criteria cannot have an absolute target_effect when the lead "
    "metric has delay_hours or lookback_hours or is a retention metric: send a "
    "relative target_effect, or none."
)
ROPE_ON_NEW_SETTING = (
    "bayesian_config cannot have a rope when the lead metric has delay_hours "
    "or lookback_hours or is a retention metric: send rope: null."
)
BANDIT_LEAD_WITH_WINDOWS = (
    "A bandit experiment's lead metric cannot have delay_hours or "
    "lookback_hours: send them as null, or keep optimization_type fixed."
)


def holds_a_new_setting(metric: Any) -> bool:
    """Whether *metric* (a stored row, or a request's metric as it will be
    stored) uses a setting a release before #2599 does not read: a kind (a
    retention metric, or a kind stored by a later part), a delay or a
    lookback (``uses_a_new_setting``). Such a metric stores the placeholder,
    and an earlier release reads it as zero in every arm. Never raises."""
    kind = stored_kind(metric)
    if kind is None:
        mapped = stored_as(_field(metric, "metric_type"))
        kind = mapped[1] if mapped is not None else None
    delay, lookback = windows(metric)
    return uses_a_new_setting(kind, delay, lookback)


def as_it_will_be_stored(sent: Any, stored: Any) -> Dict[str, Any]:
    """*sent* (a request's metric: a pydantic model, its unset fields left
    out) as a draft's save will store it: every field it holds, and each
    window it left out carried over from *stored*, the metric of the same
    name (``carried_over``), each window None when neither has one. What a
    check of the metrics an update leaves reads (#2599: judged as stored,
    never as the raw request)."""
    carried = carried_over(sent.model_dump(exclude_unset=True), stored)
    return {
        **sent.model_dump(),
        **{field: carried.get(field) for field in WINDOW_FIELDS},
    }


def window_problem(
    data: Mapping[str, Any], kind: Optional[str], has_guardrail: bool
) -> Optional[Tuple[str, str]]:
    """``(field, sentence)`` of the first rule *data* (a request's metric,
    after a draft's save carried its windows over) breaks, or None: a
    retention metric needs a delay and a conversion window and has no
    lookback; a lookback never goes with a conversion window (the table's own
    check, answered here as a 422 rather than a database error); and a
    guardrail is not set on a metric with a delay or a lookback (a limit of
    this version)."""
    delay, lookback = sent_windows(data)
    window = data.get("conversion_window_hours")
    if kind == RETENTION_KIND:
        if delay is None:
            return "delay_hours", RETENTION_NEEDS_DELAY
        if window is None:
            return "conversion_window_hours", RETENTION_NEEDS_WINDOW
        if lookback is not None:
            return "lookback_hours", RETENTION_NO_LOOKBACK
    if lookback is not None and window is not None:
        return "lookback_hours", LOOKBACK_WITH_WINDOW
    if has_guardrail and (delay is not None or lookback is not None):
        return "guardrail", GUARDRAIL_WITH_WINDOWS
    return None
