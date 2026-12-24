"""
How each metric is analysed: its kind, decided in one place (#2599).

``analysis_kind(metric)`` reads the metric's stored ``metric_type`` and
answers one of five kinds, each a disjoint set of type names
(``KIND_TYPES``):

* ``proportion``: ``conversion``, the share of users who converted;
* ``mean``: ``MEAN_METRIC_TYPES`` (``revenue``, ``count``, ``duration``,
  ``custom``), the mean per assigned user;
* ``ratio``, ``funnel`` and ``retention``: named here so that every site has
  to say what it does with them; no stored metric is one of them yet.

A metric with no type, and no metric at all, is the legacy conversion events
(``event_matching``): a proportion. Anything else is refused by default:
``analysis_kind`` raises ``MetricKindRefused``, never answers a proportion.

Every site that compares a mean or a proportion asks ``analysed_as_mean``,
which answers True or False for those two kinds and raises
``MetricKindRefused`` for every other one, so no other kind reaches either
branch. A route answers the refusal with its ``unavailable_reason``
(``KIND_NOT_ANALYSED``), never a 500: ``metric_kind_refused_handler``, beside
the exception and registered in ``main.py``, answers it 422. A check that
admits some kinds and refuses the rest without raising asks ``known_kind``
(the export, the mean readers' guards, the interaction pair).

``analysis_event_name(metric)`` is the one read of a metric's event name for
analysis (``event_matching.metric_events`` and every analysis path read it
through here). It returns the stored name for a single-event kind and raises
``MultiEventMetricRead`` for a ratio or a funnel, whose events are more than
one name: returning a name or ``None`` there would count the wrong events, and
``None`` selects the legacy ``event_type = 'conversion'`` events. It is a
backstop: every route classifies a metric before it reads the metric's events,
and no response path reads through it (a response returns what is stored).
``single_event_name`` is the same name for a check that compares or shows it
(a visual goal, a guardrail's alert), and ``None`` where there is no one
event; it never raises.

It lives with the services, beside the statistics it dispatches to, and reads
``MEAN_METRIC_TYPES`` from ``sufficient_stats_analysis`` rather than
repeating it.
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

from fastapi import Request
from fastapi.responses import JSONResponse

from backend.app.services.sufficient_stats_analysis import MEAN_METRIC_TYPES

#: The kinds, in the order the results document them.
PROPORTION = "proportion"
MEAN = "mean"
RATIO = "ratio"
FUNNEL = "funnel"
RETENTION = "retention"
KINDS: Tuple[str, ...] = (PROPORTION, MEAN, RATIO, FUNNEL, RETENTION)

#: Each kind and the metric type names analysed as it. The sets are disjoint
#: (``test_metric_kinds.py``): a name in two of them is refused, never
#: analysed as either.
KIND_TYPES: Dict[str, Tuple[str, ...]] = {
    PROPORTION: ("conversion",),
    MEAN: tuple(MEAN_METRIC_TYPES),
    RATIO: ("ratio",),
    FUNNEL: ("funnel",),
    RETENTION: ("retention",),
}

#: The kinds whose events are more than one name (``analysis_event_name``
#: raises for them).
MULTI_EVENT_KINDS: Tuple[str, ...] = (RATIO, FUNNEL)

#: The ``unavailable_reason`` of a metric a view does not analyse.
KIND_NOT_ANALYSED = "metric_kind_not_analysed"


def _kind_of_name() -> Dict[str, str]:
    """Each type name and its kind; a name listed under two kinds is left out,
    so it is refused rather than analysed as whichever came first."""
    seen: Dict[str, list] = {}
    for kind, names in KIND_TYPES.items():
        for name in names:
            seen.setdefault(name, []).append(kind)
    return {name: kinds[0] for name, kinds in seen.items() if len(kinds) == 1}


_KIND_OF_NAME: Dict[str, str] = _kind_of_name()


class MetricKindRefused(Exception):
    """A metric whose kind a view does not analyse: the view answers
    ``unavailable_reason`` ``KIND_NOT_ANALYSED`` with ``sentence``, never a
    500 and never a proportion.

    ``kind`` is the metric's kind, or ``None`` for a type this version does
    not know (whose name is not repeated: it is stored text).
    """

    def __init__(self, kind: Optional[str]) -> None:
        self.kind = kind
        self.unavailable_reason = KIND_NOT_ANALYSED
        if kind is None:
            self.sentence = (
                "This metric's type is not one this version of the server analyses."
            )
        else:
            self.sentence = f"This view does not analyse a {kind} metric."
        super().__init__(self.sentence)


async def metric_kind_refused_handler(
    request: Request, exc: MetricKindRefused
) -> JSONResponse:
    """The app's handler for ``MetricKindRefused`` (``main.py``): 422
    ``{"detail": <sentence>, "unavailable_reason":
    "metric_kind_not_analysed"}``, never a 500 and never a proportion. Each
    route that maps other failures to a 500 lets this one through."""
    return JSONResponse(
        {"detail": exc.sentence, "unavailable_reason": exc.unavailable_reason},
        status_code=422,
    )


class MultiEventMetricRead(RuntimeError):
    """A ratio's or a funnel's event name was read for analysis: a defect.
    Every route classifies a metric before reading its events, so this is
    never reached; it fails loudly rather than count the wrong events."""

    def __init__(self, kind: str) -> None:
        self.kind = kind
        super().__init__(
            f"a {kind} metric's events are more than one name; "
            "they are read from its definition, not its event name"
        )


def _field(metric: Any, name: str) -> Any:
    """A field of a row, a schema or a dict, or ``None``."""
    if isinstance(metric, dict):
        return metric.get(name)
    return getattr(metric, name, None)


def stored_type_name(metric: Any) -> Optional[str]:
    """``metric``'s ``metric_type`` as text (an enum's value), or ``None``
    when there is no metric or it has no type."""
    if metric is None:
        return None
    value = _field(metric, "metric_type")
    if value is None:
        return None
    return value.value if hasattr(value, "value") else str(value)


def _kind_of(name: Optional[str]) -> Optional[str]:
    """The kind of the type ``name``, or ``None`` for a name in no kind (or in
    two). ``None`` for the name (no metric, or no type) is the legacy
    conversion events, a proportion."""
    if name is None:
        return PROPORTION
    return _KIND_OF_NAME.get(name)


def kind_of_type(name: Optional[str]) -> str:
    """The kind of the metric type ``name``.

    ``None`` (no metric, or no type) is the legacy conversion events, a
    proportion. A name in no kind, or in two, raises ``MetricKindRefused``.
    """
    kind = _kind_of(name)
    if kind is None:
        raise MetricKindRefused(None)
    return kind


def analysis_kind(metric: Any) -> str:
    """How ``metric`` is analysed: one of ``KINDS``.

    Raises:
        MetricKindRefused: its type is in no kind (refuse by default).
    """
    return kind_of_type(stored_type_name(metric))


def known_kind(metric: Any) -> Optional[str]:
    """``analysis_kind``, or ``None`` for a type in no kind: for a check that
    admits some kinds and refuses everything else, which ``None`` never is."""
    return _kind_of(stored_type_name(metric))


def analysed_as_mean(metric: Any) -> bool:
    """Whether a site that compares a mean or a proportion analyses
    ``metric`` as its mean per assigned user (True) or as a proportion
    (False; also for no metric, the legacy conversion events).

    Raises:
        MetricKindRefused: any other kind, which such a site does not analyse.
    """
    kind = analysis_kind(metric)
    if kind == MEAN:
        return True
    if kind == PROPORTION:
        return False
    raise MetricKindRefused(kind)


def analysis_event_name(metric: Any) -> Optional[str]:
    """The event name an analysis of ``metric`` reads: the stored
    ``event_name`` of a single-event kind (``None`` for no metric, or for one
    without a name: the legacy events).

    Raises:
        MultiEventMetricRead: a ratio or a funnel.
        MetricKindRefused: a type in no kind.
    """
    if metric is None:
        return None
    kind = analysis_kind(metric)
    if kind in MULTI_EVENT_KINDS:
        raise MultiEventMetricRead(kind)
    return _field(metric, "event_name")


def single_event_name(metric: Any) -> Optional[str]:
    """``analysis_event_name`` for a check that compares a name with a
    metric's (a visual goal) or shows it (a guardrail's alert): the name a
    single-event kind analyses, and ``None`` for a ratio, a funnel or a type
    in no kind, which have no one event and so match nothing. Never raises."""
    if metric is None:
        return None
    try:
        kind = analysis_kind(metric)
    except MetricKindRefused:
        return None
    if kind in MULTI_EVENT_KINDS:
        return None
    return analysis_event_name(metric)
