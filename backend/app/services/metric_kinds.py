"""
How each metric is analysed: its kind, decided in one place (#2599).

``analysis_kind(metric)`` reads the metric's stored ``metric_type`` and
answers one of five kinds, each a disjoint set of type names
(``KIND_TYPES``):

* ``proportion``: ``conversion``, the share of users who converted;
* ``mean``: ``MEAN_METRIC_TYPES`` (``revenue``, ``count``, ``duration``,
  ``custom``), the mean per assigned user;
* ``ratio``, ``funnel`` and ``retention``: named here so that every site has
  to say what it does with them. A metric of one of them stores an existing
  ``metric_type`` label and its ``kind`` (``metric_definition``), and its
  kind is what it is analysed as: a retention metric is stored as a
  conversion with ``kind`` ``retention``, a ratio as a count with ``kind``
  ``ratio``, a funnel as a conversion with ``kind`` ``funnel`` (#2599).

A metric with no type, and no metric at all, is the legacy conversion events
(``event_matching``): a proportion. Anything else is refused by default:
``analysis_kind`` raises ``MetricKindRefused``, never answers a proportion. So
is a metric whose definition an earlier release lost
(``metric_definition.definition_lost``), with its own reason.

The results (``AnalysisService.get_experiment_results``, behind ``/results``,
the export and the report) answer per metric: ``results_kind`` admits a
proportion, a mean, a retention metric, a ratio and a funnel, and a metric it
refuses answers in its own entry with the refusal's reason while every other
metric is answered. The sequential and Bayesian views read a ratio lead with its
own statistics (``ratio_analysis``). Every other view answers for the lead
metric or compares a mean or a proportion, and refuses with a 422. The
decision criteria are read with ``analysed_as_share``: a retention or a funnel
lead is a share of users, as a conversion lead is; a ratio lead is not, as a
mean's is not.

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

from backend.app.services.metric_definition import (
    DEFINITION_LOST,
    DEFINITION_LOST_SENTENCE,
    definition_lost,
    public_event,
    stored_kind,
)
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

#: The kinds a row may store in ``kind`` (the others are its label's).
STORED_KINDS: Tuple[str, ...] = (RATIO, FUNNEL, RETENTION)

#: The kinds the results compute (``results_kind``).
RESULTS_KINDS: Tuple[str, ...] = (PROPORTION, MEAN, RETENTION, RATIO, FUNNEL)

#: The kinds whose decision criteria are a share of users
#: (``analysed_as_share``): an absolute target is at most 1.
SHARE_KINDS: Tuple[str, ...] = (PROPORTION, RETENTION, FUNNEL)
#: The kinds whose decision criteria are in their own unit, not a share: an
#: absolute target is at most ``decision.MAX_ABSOLUTE_TARGET``.
UNIT_KINDS: Tuple[str, ...] = (MEAN, RATIO)

#: The ``unavailable_reason`` of a metric a view does not analyse.
KIND_NOT_ANALYSED = "metric_kind_not_analysed"
#: The ``unavailable_reason`` of a metric with a lookback, or a retention
#: metric, while its experiment is paused, or archived without an end date:
#: when counting stopped is not recorded, so its window cannot be placed.
WINDOW_NOT_COMPUTED = "metric_window_not_computed"
WINDOW_NOT_COMPUTED_SENTENCE = (
    "This metric's lookback or retention window is not computed while the "
    "experiment is paused, or archived without an end date: when counting "
    "stopped is not recorded."
)
#: The ``unavailable_reason`` of a view that does not apply an experiment's
#: activation event (``event_matching.refuse_activation``): it would count
#: every assigned user beside results that count the activated ones.
ACTIVATION_NOT_APPLIED = "activation_event_not_applied"
ACTIVATION_NOT_APPLIED_SENTENCE = (
    "This experiment has an activation event, and this view does not apply it: "
    "it would count every assigned user, where the results count the users who "
    "sent the event."
)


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
    """A metric a view does not analyse: the view answers its
    ``unavailable_reason`` with ``sentence``, never a 500 and never a
    proportion. The results answer it in that metric's own entry; every
    other view answers 422.

    ``kind`` is the metric's kind, or ``None`` for a type this version does
    not know (whose name is not repeated: it is stored text). The reason is
    ``KIND_NOT_ANALYSED`` unless another is given: ``DEFINITION_LOST``
    (``lost``), ``WINDOW_NOT_COMPUTED`` (``window_not_computed``) or
    ``ACTIVATION_NOT_APPLIED`` (``activation_not_applied``), which is about
    the experiment rather than the metric.
    """

    def __init__(
        self,
        kind: Optional[str],
        reason: str = KIND_NOT_ANALYSED,
        sentence: Optional[str] = None,
    ) -> None:
        self.kind = kind
        self.unavailable_reason = reason
        if sentence is not None:
            self.sentence = sentence
        elif kind is None:
            self.sentence = (
                "This metric's type is not one this version of the server analyses."
            )
        else:
            self.sentence = f"This view does not analyse a {kind} metric."
        super().__init__(self.sentence)

    @classmethod
    def lost(cls) -> "MetricKindRefused":
        """The refusal of a metric whose definition was lost."""
        return cls(None, DEFINITION_LOST, DEFINITION_LOST_SENTENCE)

    @classmethod
    def window_not_computed(cls, kind: Optional[str]) -> "MetricKindRefused":
        """The refusal of a lookback or a retention window with no end to
        place it at (``event_matching.metric_events``)."""
        return cls(kind, WINDOW_NOT_COMPUTED, WINDOW_NOT_COMPUTED_SENTENCE)

    @classmethod
    def activation_not_applied(cls) -> "MetricKindRefused":
        """The refusal of a view that does not apply the experiment's
        activation event (``event_matching.refuse_activation``)."""
        return cls(None, ACTIVATION_NOT_APPLIED, ACTIVATION_NOT_APPLIED_SENTENCE)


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


def _stored_kind_of(metric: Any) -> Tuple[bool, Optional[str]]:
    """``(has a kind, the kind)``: a row's stored ``kind`` decides over its
    label; a stored kind this version does not know is ``(True, None)``."""
    kind = stored_kind(metric) if metric is not None else None
    if kind is None:
        return False, None
    return True, (kind if kind in STORED_KINDS else None)


def analysis_kind(metric: Any) -> str:
    """How ``metric`` is analysed: one of ``KINDS``. Its stored ``kind`` when
    it has one, else its type's.

    Raises:
        MetricKindRefused: its definition was lost (``DEFINITION_LOST``), or
            its kind or type is in no kind (refuse by default).
    """
    if metric is not None and definition_lost(metric):
        raise MetricKindRefused.lost()
    has_kind, kind = _stored_kind_of(metric)
    if has_kind:
        if kind is None:
            raise MetricKindRefused(None)
        return kind
    return kind_of_type(stored_type_name(metric))


def known_kind(metric: Any) -> Optional[str]:
    """``analysis_kind``, or ``None`` for a type in no kind or a lost
    definition: for a check that admits some kinds and refuses everything
    else, which ``None`` never is."""
    if metric is not None and definition_lost(metric):
        return None
    has_kind, kind = _stored_kind_of(metric)
    if has_kind:
        return kind
    return _kind_of(stored_type_name(metric))


def results_kind(metric: Any) -> str:
    """How the results compute ``metric``: ``PROPORTION``, ``MEAN``,
    ``RETENTION`` (a share of users, counted inside a window that starts
    after a delay, among the users whose window has closed), ``RATIO``
    (the total of the numerator over the total of the denominator, per
    arm) or ``FUNNEL`` (the share of users who did each step in order).

    Raises:
        MetricKindRefused: any other kind, a type in no kind, or a lost
            definition; the results answer it in the metric's own entry.
    """
    kind = analysis_kind(metric)
    if kind not in RESULTS_KINDS:
        raise MetricKindRefused(kind)
    return kind


def analysed_as_share(metric: Any) -> bool:
    """Whether decision criteria read with ``metric`` as the lead are a share
    of users (True: a proportion, a retention metric or a funnel, whose
    absolute target is at most 1) or in the lead's own unit (False: a mean, or a ratio,
    #2599; also False for no metric, which has no such bound to read).

    Raises:
        MetricKindRefused: any other kind, which the criteria are not read
            with.
    """
    if metric is None:
        return False
    kind = analysis_kind(metric)
    if kind in SHARE_KINDS:
        return True
    if kind in UNIT_KINDS:
        return False
    raise MetricKindRefused(kind)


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
    """The event name an analysis of ``metric`` reads: the event of a
    single-event kind (``None`` for no metric, or for one without a name: the
    legacy events). For a metric that stores a placeholder, the event of its
    definition (``metric_definition.public_event``), never the placeholder.

    Raises:
        MultiEventMetricRead: a ratio or a funnel.
        MetricKindRefused: a type in no kind, or a lost definition.
    """
    if metric is None:
        return None
    kind = analysis_kind(metric)
    if kind in MULTI_EVENT_KINDS:
        raise MultiEventMetricRead(kind)
    return public_event(metric)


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
