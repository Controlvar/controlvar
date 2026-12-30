"""The metric library's work (#2213, beta): its routes, the uses of each
library metric, and the check that an experiment's metric names one.

A library metric is copied into an experiment: the client sends the copied
fields with ``library_metric_id``, and the experiment stores what it is sent.
Nothing here changes an experiment or a metric. The uses read ``metrics``
only to say which metrics name a library metric and which of their copied
fields no longer match it (``differing_fields``); no result or analysis reads
the library or the link.

A library metric is archived, never deleted. The unique index
``uq_library_metrics_active_name`` alone decides whether a name is taken
(there is no check before the write, which two requests could both pass):
its refusal is ``LibraryMetricNameTaken``, which carries no name.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple
from uuid import UUID, uuid4

from sqlalchemy import distinct, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.core.logger import failure_label
from backend.app.models.experiment import Experiment, Metric
from backend.app.models.library_metric import ACTIVE_NAME_INDEX, LibraryMetric
from backend.app.schemas.library_metric import (
    COPIED_FIELDS,
    LibraryMetricCreate,
    LibraryMetricUpdate,
)
from backend.app.services.metric_definition import (
    STORED_COLUMNS,
    answer_fields,
    definition_problem,
    public_definition,
    public_event,
    public_type,
    sent_windows,
    store,
    stored_as,
    window_problem,
    windows,
)

#: The 409 for a name a library metric that is not archived already has: one
#: fixed sentence, which never repeats the name.
NAME_TAKEN_CODE = "library_metric_name_taken"
NAME_TAKEN_MESSAGE = "A library metric that is not archived already has this name."
#: The 422 message for a metric whose ``library_metric_id`` names no library
#: metric.
UNKNOWN_LINK = "no library metric has this id"
#: The most uses one answer lists; ``total`` counts them all.
USES_MAX = 1000

_UNIQUE_VIOLATION = "23505"

logger = logging.getLogger(__name__)


class LibraryMetricNameTaken(Exception):
    """The name index refused a write: a library metric that is not archived
    has the name. Carries no name and no text of the database's."""


class LibraryMetricNotFound(LookupError):
    """No library metric has the id."""


#: The refusals of a change to a library metric whose stored definition was
#: lost by an older version, or whose type is not one this version stores.
LOST_NEEDS_EVENT = (
    "This library metric's definition was lost by an older version of the "
    "server; send event_name with the change."
)
UNKNOWN_TYPE = "metric_type is not one this version of the server stores."


class LibraryMetricRefused(ValueError):
    """A library metric's windows break a rule (#2599,
    ``metric_definition.window_problem``): 422 at ``field`` with
    ``message``, before anything is written."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field
        self.message = message


def is_name_taken(exc: BaseException) -> bool:
    """True when *exc* is ``uq_library_metrics_active_name`` refusing a write.

    Decided from the driver's diagnostics (the SQLSTATE and the index's name),
    never from the message text; any other integrity error is not this one.
    """
    orig = getattr(exc, "orig", None)
    if getattr(orig, "pgcode", None) != _UNIQUE_VIOLATION:
        return False
    diag = getattr(orig, "diag", None)
    return getattr(diag, "constraint_name", None) == ACTIVE_NAME_INDEX


def _commit(db: Session) -> None:
    """Commit, answering the name index's refusal as ``LibraryMetricNameTaken``
    (create, rename and restore alike). Any other refusal propagates."""
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if is_name_taken(exc):
            # The class names and the SQLSTATE only: the driver's text
            # repeats the name.
            logger.info("Library metric write refused: %s", failure_label(exc))
            raise LibraryMetricNameTaken() from None
        raise


def _type_value(value: Any) -> Any:
    """A metric type as the library stores it: its lowercase value."""
    value = getattr(value, "value", value)
    return value.lower() if isinstance(value, str) else value


def _read(source: Any, field: str) -> Any:
    """A copied field of *source* as it is answered: the public event, type
    and definition (#2599) for ``event_name``, ``metric_type`` and
    ``definition``."""
    if field == "event_name":
        return public_event(source)
    if field == "metric_type":
        return public_type(source)
    if field == "definition":
        return public_definition(source)
    if isinstance(source, dict):
        return source.get(field)
    return getattr(source, field, None)


def differing_fields(metric: Any, library_metric: Any) -> List[str]:
    """The ``COPIED_FIELDS`` whose value *metric* does not share with
    *library_metric*, in ``COPIED_FIELDS``' order. Values are compared, the
    type by its lowercase value, and the event and type as answered (never a
    stored placeholder, which differs with each row's id); no time is
    compared. With no library metric, every field differs."""
    if library_metric is None:
        return list(COPIED_FIELDS)
    found = []
    for field in COPIED_FIELDS:
        mine, theirs = _read(metric, field), _read(library_metric, field)
        if field == "metric_type":
            mine, theirs = _type_value(mine), _type_value(theirs)
        if mine != theirs:
            found.append(field)
    return found


# --- the link on an experiment's metric -------------------------------------


def checked_links(
    db: Session, metrics: Optional[List[Dict[str, Any]]]
) -> Tuple[Optional[List[Dict[str, Any]]], Optional[int]]:
    """*metrics* with each ``library_metric_id`` as a UUID, and the position
    of the first metric whose link names no library metric (an archived one
    names one), or None. One read of ``library_metrics``, none when no metric
    has a link. The same id on two metrics is not refused."""
    if metrics is None:
        return None, None
    checked = []
    for metric in metrics:
        link = metric.get("library_metric_id")
        if link is not None and not isinstance(link, UUID):
            link = UUID(str(link))
        checked.append({**metric, "library_metric_id": link} if link else metric)
    links = {m["library_metric_id"] for m in checked if m.get("library_metric_id")}
    if not links:
        return checked, None
    found = {
        row[0]
        for row in db.query(LibraryMetric.id).filter(LibraryMetric.id.in_(links)).all()
    }
    for position, metric in enumerate(checked):
        link = metric.get("library_metric_id")
        if link is not None and link not in found:
            return checked, position
    return checked, None


# --- the library ---------------------------------------------------------------


def experiment_counts(db: Session, ids: Iterable[UUID]) -> Dict[UUID, int]:
    """For each library metric id, how many experiments (any status) have a
    metric that names it."""
    ids = list(ids)
    if not ids:
        return {}
    rows = (
        db.query(Metric.library_metric_id, func.count(distinct(Metric.experiment_id)))
        .filter(Metric.library_metric_id.in_(ids))
        .group_by(Metric.library_metric_id)
        .all()
    )
    return dict(rows)


def as_answer(library_metric: LibraryMetric, experiment_count: int) -> Dict[str, Any]:
    """A library metric as its routes answer it."""
    return {
        "id": library_metric.id,
        "name": library_metric.name,
        "description": library_metric.description,
        # #2599: the public event and type, never a stored placeholder.
        "event_name": public_event(library_metric),
        "metric_type": public_type(library_metric),
        "lower_is_better": library_metric.lower_is_better,
        "conversion_window_hours": library_metric.conversion_window_hours,
        **answer_fields(library_metric),
        "archived": library_metric.archived_at is not None,
        "archived_at": library_metric.archived_at,
        "experiment_count": experiment_count,
        "created_at": library_metric.created_at,
        "updated_at": library_metric.updated_at,
    }


def list_library_metrics(
    db: Session, *, include_archived: bool, search: Optional[str], limit: int
) -> Tuple[List[LibraryMetric], int]:
    """Library metrics by name (case ignored), then id; and how many match.
    *search* is matched literally anywhere in the name, case ignored."""
    query = db.query(LibraryMetric)
    if not include_archived:
        query = query.filter(LibraryMetric.archived_at.is_(None))
    if search:
        query = query.filter(LibraryMetric.name.icontains(search, autoescape=True))
    total = query.count()
    rows = (
        query.order_by(func.lower(LibraryMetric.name), LibraryMetric.id)
        .limit(limit)
        .all()
    )
    return rows, total


def get_library_metric(db: Session, library_metric_id: UUID) -> LibraryMetric:
    row = db.get(LibraryMetric, library_metric_id)
    if row is None:
        raise LibraryMetricNotFound()
    return row


def create_library_metric(db: Session, data: LibraryMetricCreate) -> LibraryMetric:
    """Store a new library metric. A name taken by one that is not archived
    raises ``LibraryMetricNameTaken`` and stores nothing. Its type is stored
    by the one mapping (``metric_definition.stored_as``: retention as a
    conversion with its kind, #2599), and a metric with a kind, a delay or a
    lookback stores the placeholder built from its own id, its event in its
    definition (``metric_definition.store``).

    Raises:
        LibraryMetricRefused: its windows break a rule; nothing is stored.
    """
    label, kind = stored_as(data.metric_type)
    sent = data.model_dump()
    problem = window_problem(sent, kind, has_guardrail=False) or definition_problem(
        sent, kind
    )
    if problem is not None:
        raise LibraryMetricRefused(*problem)
    row = LibraryMetric(
        name=data.name,
        description=data.description,
        metric_type=label.value,
        lower_is_better=data.lower_is_better,
        conversion_window_hours=data.conversion_window_hours,
    )
    row.id = uuid4()
    delay, lookback = sent_windows(sent)
    store(
        row,
        kind=kind,
        event_name=data.event_name,
        delay=delay,
        lookback=lookback,
        definition=sent.get("definition"),
    )
    db.add(row)
    _commit(db)
    db.refresh(row)
    return row


def _definition_after(row: LibraryMetric, sent: Dict[str, Any]) -> Dict[str, Any]:
    """The public type, event, windows and definition *row* would have after
    a change that sent *sent* (a field left out keeps the row's, null clears
    a window), with its conversion window. A ratio's or a funnel's definition
    is kept only while the type is unchanged (#2599): changed to another type
    without a definition sent, it has none."""
    delay, lookback = windows(row)
    after = {
        "metric_type": public_type(row),
        "event_name": public_event(row),
        "delay_hours": delay,
        "lookback_hours": lookback,
        "conversion_window_hours": row.conversion_window_hours,
        "definition": public_definition(row),
    }
    for field in after:
        if field in sent:
            value = sent[field]
            after[field] = _type_value(value) if field == "metric_type" else value
    if "definition" not in sent and after["metric_type"] != public_type(row):
        after["definition"] = None
    return after


def update_library_metric(
    db: Session, row: LibraryMetric, data: LibraryMetricUpdate
) -> bool:
    """Apply *data* to *row*: each field sent, and ``archived`` (true sets
    ``archived_at``, false clears it). Whether anything changed: a change that
    leaves every value as it was writes nothing. It writes only this row. A
    rename or a restore onto a name taken by one that is not archived raises
    ``LibraryMetricNameTaken`` and changes nothing.

    The type, the event and the windows are compared as answered, and when
    one of them changes the definition is written again through the one
    mapping and ``metric_definition.store`` (#2599), the placeholder built
    from the row's own id.

    Raises:
        LibraryMetricRefused: the windows after the change break a rule;
            nothing is written.
    """
    sent = data.model_dump(exclude_unset=True)
    before = _definition_after(row, {})
    after = _definition_after(row, sent)
    defining = set(after)
    changes: Dict[str, Any] = {}
    for field in COPIED_FIELDS:
        if field not in sent or field in defining:
            continue
        if getattr(row, field) != sent[field]:
            changes[field] = sent[field]
    redefine = after != before
    if redefine:
        if not after["event_name"]:
            # A lost definition (#2599) is written again only with its event.
            raise LibraryMetricRefused("event_name", LOST_NEEDS_EVENT)
        label, kind = stored_as(after["metric_type"]) or (None, None)
        if label is None:
            raise LibraryMetricRefused("metric_type", UNKNOWN_TYPE)
        problem = window_problem(
            after, kind, has_guardrail=False
        ) or definition_problem(after, kind)
        if problem is not None:
            raise LibraryMetricRefused(*problem)
    if "archived" in sent:
        if sent["archived"] and row.archived_at is None:
            changes["archived_at"] = datetime.now(timezone.utc)
        elif not sent["archived"] and row.archived_at is not None:
            changes["archived_at"] = None
    if not changes and not redefine:
        return False
    for field, value in changes.items():
        setattr(row, field, value)
    if redefine:
        row.metric_type = label.value
        row.conversion_window_hours = after["conversion_window_hours"]
        store(
            row,
            kind=kind,
            event_name=after["event_name"],
            delay=after["delay_hours"],
            lookback=after["lookback_hours"],
            definition=after["definition"],
        )
    _commit(db)
    db.refresh(row)
    return True


# --- the uses --------------------------------------------------------------------


def _use_columns() -> tuple:
    """What a use reads of an experiment and its metric: the copied fields,
    then the stored kind and definition its public event and type are read
    from (#2599). Built when a use is read, not when this module is
    imported."""
    return (
        Experiment.id,
        Experiment.name,
        Experiment.status,
        Metric.id,
        Metric.library_metric_id,
        *(getattr(Metric, field) for field in _USE_FIELDS),
    )


#: The metric fields a use reads, in ``_use_columns``' order: the copied
#: fields, then the stored columns its public event, type and definition are
#: read from that are not copied fields already (``definition`` is both).
_USE_FIELDS = COPIED_FIELDS + tuple(
    column for column in STORED_COLUMNS if column not in COPIED_FIELDS
)


def uses(
    db: Session,
    *,
    library_metric_id: Optional[UUID] = None,
    experiment_id: Optional[UUID] = None,
) -> Tuple[List[Dict[str, Any]], int]:
    """The metrics that name a library metric: those that name
    *library_metric_id*, or *experiment_id*'s that name any. At most
    ``USES_MAX``, by experiment name (case ignored), experiment id, metric
    name and metric id; and how many there are."""
    query = (
        db.query(*_use_columns())
        .join(Experiment, Experiment.id == Metric.experiment_id)
        .filter(Metric.library_metric_id.isnot(None))
    )
    if library_metric_id is not None:
        query = query.filter(Metric.library_metric_id == library_metric_id)
    else:
        query = query.filter(Metric.experiment_id == experiment_id)
    total = query.count()
    rows = (
        query.order_by(
            func.lower(Experiment.name), Experiment.id, Metric.name, Metric.id
        )
        .limit(USES_MAX)
        .all()
    )
    links = {row[4] for row in rows}
    library = {
        row.id: row
        for row in (
            db.query(LibraryMetric).filter(LibraryMetric.id.in_(links)).all()
            if links
            else []
        )
    }
    items = []
    for row in rows:
        experiment, name, status, metric_id, link, *read = row
        metric = dict(zip(_USE_FIELDS, read))
        items.append(
            {
                "experiment_id": experiment,
                "experiment_name": name,
                "experiment_status": getattr(status, "value", status),
                "metric_id": metric_id,
                "metric_name": metric["name"],
                "library_metric_id": link,
                "differing_fields": differing_fields(metric, library.get(link)),
            }
        )
    return items, total
