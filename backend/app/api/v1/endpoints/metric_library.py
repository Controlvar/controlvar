"""The metric library's routes (#2213, beta).

Routes, under ``/api/v1/metric-library``:
    GET    ""        list library metrics (experiment list)
    POST   ""        create one (experiment create)
    GET    /uses     the metrics copied from one, or one experiment's
                     (experiment read)
    GET    /{id}     one library metric (experiment read)
    PATCH  /{id}     change, archive or restore one (experiment update)

There is no DELETE: a library metric is archived, never deleted (405).
Permissions are the experiments' (``_require_permission``), as for segments.
Picking a library metric copies it: the experiment's metric is sent with the
copied fields and ``library_metric_id``, and nothing here changes an
experiment.
"""

import logging
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from sqlalchemy.orm import Session

from backend.app.api import deps
from backend.app.api.off_loop_route import OffLoopRoute
from backend.app.core.permissions import Action, ResourceType, check_permission
from backend.app.models.audit_log import ActionType, EntityType
from backend.app.models.experiment import Experiment
from backend.app.models.user import User
from backend.app.schemas.library_metric import (
    LibraryMetricCreate,
    LibraryMetricList,
    LibraryMetricResponse,
    LibraryMetricUpdate,
    LibraryMetricUses,
    search_problem,
)
from backend.app.services import library_metric_service as library
from backend.app.services.audit_service import (
    AuditService,
    audit_changes,
    audit_identity,
    audit_snapshot,
)

logger = logging.getLogger(__name__)

router = APIRouter(route_class=OffLoopRoute)

BETA = {"x-stability": "beta"}
NOT_FOUND = "No library metric has this id."
EXPERIMENT_NOT_FOUND = "Experiment not found"
ONE_OF = "Give exactly one of library_metric_id or experiment_id."

_NAME_TAKEN = {
    "description": (
        "A library metric that is not archived already has the name, ignoring "
        'case and the spaces around it. `detail` is `{"code": '
        '"library_metric_name_taken", "message"}`, the message one fixed '
        "sentence."
    )
}
_NOT_FOUND = {"description": "No library metric has this id."}


def _require_permission(user: User, action: Action) -> None:
    """403 unless the user holds *action* on experiments: the library is an
    experiment-class resource, as segments are."""
    if not check_permission(user, ResourceType.EXPERIMENT, action):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not enough permissions to perform this action on the metric library",
        )


def _name_taken() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={"code": library.NAME_TAKEN_CODE, "message": library.NAME_TAKEN_MESSAGE},
    )


def _found(db: Session, library_metric_id: UUID):
    try:
        return library.get_library_metric(db, library_metric_id)
    except library.LibraryMetricNotFound:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND
        ) from None


def _answer(db: Session, row) -> LibraryMetricResponse:
    counts = library.experiment_counts(db, [row.id])
    return LibraryMetricResponse(**library.as_answer(row, counts.get(row.id, 0)))


def _record(db: Session, user: User, action: ActionType, row_id, name, **values):
    """The audit entry for a committed change to one library metric (fails
    open)."""
    AuditService.record_after_commit(
        db,
        actor=user,
        action=action,
        entity_type=EntityType.LIBRARY_METRIC,
        entity_id=row_id,
        entity_name=name or str(row_id),
        **values,
    )


def _unprocessable(loc, message: str) -> HTTPException:
    """A 422 in the shape of a request-validation error, at *loc*."""
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail=[{"loc": list(loc), "msg": message, "type": "value_error"}],
    )


@router.get(
    "",
    response_model=LibraryMetricList,
    summary="List library metrics",
    description=(
        "Library metrics by name (case ignored), at most `limit` (1 to 500, "
        "default 100), and `total`, how many match. Archived ones only with "
        "`include_archived=true`. `search` (1 to 100 characters, no control "
        "character) keeps those whose name contains it, case ignored, matched "
        "literally (`%`, `_` and `\\` are not wildcards). Each carries "
        "`experiment_count`. Every role that can list experiments may list "
        "the library."
    ),
    openapi_extra=BETA,
)
def list_library_metrics(
    include_archived: bool = Query(False, description="Also list archived ones."),
    search: Optional[str] = Query(
        None,
        min_length=1,
        max_length=100,
        description="Part of the name, case ignored, matched literally.",
    ),
    limit: int = Query(100, ge=1, le=500, description="The most to answer."),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> LibraryMetricList:
    _require_permission(current_user, Action.LIST)
    problem = search_problem(search) if search is not None else None
    if problem is not None:
        raise _unprocessable(("query", "search"), problem)
    rows, total = library.list_library_metrics(
        db, include_archived=include_archived, search=search, limit=limit
    )
    counts = library.experiment_counts(db, [row.id for row in rows])
    return LibraryMetricList(
        items=[
            LibraryMetricResponse(**library.as_answer(row, counts.get(row.id, 0)))
            for row in rows
        ],
        total=total,
    )


@router.post(
    "",
    response_model=LibraryMetricResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a library metric",
    description=(
        "Define a metric once, to be copied into experiments. A field it does "
        "not have (`is_primary`, `event_value_path`, ...) answers 422. Requires "
        "permission to create experiments: DEVELOPER or ADMIN, or in the full "
        "profile a custom role or direct grant giving experiment (create)."
    ),
    responses={409: _NAME_TAKEN},
    openapi_extra=BETA,
)
def create_library_metric(
    data: LibraryMetricCreate,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> LibraryMetricResponse:
    _require_permission(current_user, Action.CREATE)
    try:
        row = library.create_library_metric(db, data)
    except library.LibraryMetricNameTaken:
        raise _name_taken() from None
    except library.LibraryMetricRefused as refused:
        raise _unprocessable(("body", refused.field), refused.message) from None
    answer = LibraryMetricResponse(**library.as_answer(row, 0))
    _record(
        db,
        current_user,
        ActionType.LIBRARY_METRIC_CREATE,
        answer.id,
        answer.name,
        after=audit_identity(audit_snapshot(EntityType.LIBRARY_METRIC, row)),
    )
    return answer


# Before /{id}, so that "uses" is never read as an id.
@router.get(
    "/uses",
    response_model=LibraryMetricUses,
    summary="List the metrics copied from the library",
    description=(
        "With `library_metric_id`, the experiments' metrics copied from that "
        "library metric; with `experiment_id`, that experiment's metrics "
        "copied from any. Exactly one of the two (422 otherwise); 404 when it "
        "names nothing. Each use names the experiment (id, name and status) "
        "and the metric, and lists `differing_fields`: the copied fields "
        "whose value no longer matches the library metric. At most 1000, by "
        "experiment name, and `total`. Requires permission to read "
        "experiments."
    ),
    responses={404: {"description": "No library metric or experiment has the id."}},
    openapi_extra=BETA,
)
def list_library_metric_uses(
    library_metric_id: Optional[UUID] = Query(
        None, description="The library metric whose uses to list."
    ),
    experiment_id: Optional[UUID] = Query(
        None, description="The experiment whose linked metrics to list."
    ),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> LibraryMetricUses:
    _require_permission(current_user, Action.READ)
    if (library_metric_id is None) == (experiment_id is None):
        raise _unprocessable(("query",), ONE_OF)
    if library_metric_id is not None:
        _found(db, library_metric_id)
    elif db.query(Experiment.id).filter(Experiment.id == experiment_id).first() is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=EXPERIMENT_NOT_FOUND
        )
    items, total = library.uses(
        db, library_metric_id=library_metric_id, experiment_id=experiment_id
    )
    return LibraryMetricUses(items=items, total=total)


@router.get(
    "/{id}",
    response_model=LibraryMetricResponse,
    summary="Get a library metric",
    description="One library metric, archived or not.",
    responses={404: _NOT_FOUND},
    openapi_extra=BETA,
)
def get_library_metric(
    library_metric_id: UUID = Path(..., alias="id", description="Its id."),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> LibraryMetricResponse:
    _require_permission(current_user, Action.READ)
    return _answer(db, _found(db, library_metric_id))


@router.patch(
    "/{id}",
    response_model=LibraryMetricResponse,
    summary="Change, archive or restore a library metric",
    description=(
        "Any field of a new library metric, and `archived` (true archives it, "
        "false restores it). A field left out is kept; null clears "
        "`description` and `conversion_window_hours` and answers 422 for the "
        "others; an empty body changes nothing. It changes no experiment: "
        "each experiment keeps its copy. Requires permission to change "
        "experiments: DEVELOPER or ADMIN, or in the full profile a custom role "
        "or direct grant giving experiment (update)."
    ),
    responses={404: _NOT_FOUND, 409: _NAME_TAKEN},
    openapi_extra=BETA,
)
def update_library_metric(
    data: LibraryMetricUpdate,
    library_metric_id: UUID = Path(..., alias="id", description="Its id."),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> LibraryMetricResponse:
    _require_permission(current_user, Action.UPDATE)
    row = _found(db, library_metric_id)
    before = audit_snapshot(EntityType.LIBRARY_METRIC, row)
    was_archived = row.archived_at is not None
    try:
        changed = library.update_library_metric(db, row, data)
    except library.LibraryMetricNameTaken:
        raise _name_taken() from None
    except library.LibraryMetricRefused as refused:
        raise _unprocessable(("body", refused.field), refused.message) from None
    answer = _answer(db, row)
    if changed:
        old, new = audit_changes(before, audit_snapshot(EntityType.LIBRARY_METRIC, row))
        if not was_archived and answer.archived:
            action = ActionType.LIBRARY_METRIC_ARCHIVE
        elif was_archived and not answer.archived:
            action = ActionType.LIBRARY_METRIC_RESTORE
        else:
            action = ActionType.LIBRARY_METRIC_UPDATE
        _record(db, current_user, action, answer.id, answer.name, before=old, after=new)
    return answer
