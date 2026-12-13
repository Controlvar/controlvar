"""
API routes for managing feature flag rollout schedules.

This module provides endpoints for creating, updating, and monitoring
feature flag rollout schedules.
"""

from typing import Any, List, Optional, Sequence
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from fastapi.exceptions import RequestValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.api import deps
from backend.app.api.flag_approval_gate import (
    ALWAYS,
    IF_ACTIVE,
    NEVER,
    refuse_rollout_change,
)
from backend.app.api.off_loop_route import OffLoopRoute
from backend.app.api.query_params import MAX_OFFSET, describe_as_int64
from backend.app.core.logging import get_logger
from backend.app.core.permissions import Action, can_act_on_feature_flag
from backend.app.models.audit_log import ActionType, EntityType
from backend.app.models.feature_flag import FeatureFlag
from backend.app.models.rollout_schedule import (
    RolloutSchedule,
    RolloutScheduleStatus,
    RolloutStage,
)
from backend.app.models.user import User
from backend.app.schemas.rollout_schedule import (
    END_DATE_AFTER_START,
    RolloutGuardrailResponse,
    RolloutScheduleCreate,
    RolloutScheduleListResponse,
    RolloutScheduleResponse,
    RolloutScheduleUpdate,
    RolloutStageCreate,
    RolloutStageResponse,
    RolloutStageUpdate,
)
from backend.app.services.audit_service import (
    AuditService,
    audit_changes,
    audit_snapshot,
)
from backend.app.services.rollout_guardrails import guardrails_by_schedule
from backend.app.services.rollout_service import (
    MetricStageRefused,
    RolloutRuleConflict,
    RolloutService,
)

logger = get_logger(__name__)

router = APIRouter(route_class=OffLoopRoute)

#: The database's rule that a schedule's end is after its start (#962).
SCHEDULE_DATES_CONSTRAINT = "check_rollout_schedule_dates"


def _violated_constraint(error: IntegrityError) -> Optional[str]:
    """The name of the constraint the database refused the write on, or None.

    psycopg2 reports it as ``diag.constraint_name``; a NOT NULL violation, for
    one, names none. Matched by name only, never by the message's text.
    """
    diag = getattr(error.orig, "diag", None)
    return getattr(diag, "constraint_name", None)


def _schedule_dates_refused() -> RequestValidationError:
    """The 422 for a schedule whose end would not be after its start.

    The same ``type``, ``loc`` and ``msg`` as the request model's own refusal,
    for the case only the database can judge: a PUT that sends one date,
    compared with the stored other one. Nothing in it comes from the request.
    """
    return RequestValidationError(
        [
            {
                "type": "value_error",
                "loc": ("body",),
                "msg": f"Value error, {END_DATE_AFTER_START}",
            }
        ]
    )


def _answers(
    db: Session, schedules: Sequence[RolloutSchedule]
) -> List[RolloutScheduleResponse]:
    """Each schedule as the routes answer it, with its guardrails (#2218):
    read for every schedule of the answer in one query."""
    by_schedule = guardrails_by_schedule(db, [schedule.id for schedule in schedules])
    return [
        RolloutScheduleResponse.model_validate(schedule).model_copy(
            update={
                "guardrails": [
                    RolloutGuardrailResponse.model_validate(row)
                    for row in by_schedule.get(schedule.id, [])
                ]
            }
        )
        for schedule in schedules
    ]


def _answer(db: Session, schedule: RolloutSchedule) -> RolloutScheduleResponse:
    return _answers(db, [schedule])[0]


def _metric_stage_refused(error: MetricStageRefused) -> HTTPException:
    """The 422 for a metric-based stage the guardrails could not decide: its
    one fixed sentence, which comes from no request text."""
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(error)
    )


def _require_update_on_flag(
    db: Session,
    user: User,
    protected: str,
    *,
    flag_id: Optional[UUID] = None,
    schedule_id: Optional[UUID] = None,
    stage_id: Optional[UUID] = None,
) -> FeatureFlag:
    """Refuse unless *user* may change the feature flag this request would move.

    A schedule changes its flag's rollout percentage, so every change to a
    schedule or a stage needs UPDATE on that flag.  The flag is reached from
    whichever id the route has: the flag itself (create), the schedule, or the
    stage (stage -> schedule -> flag).  Called before each route's ``try``, whose
    ``except Exception`` would otherwise turn these 404s and 403s into 500s.
    Each route's ``deps.require_feature_flag_update`` has already refused a
    caller without UPDATE on flags; this check is the one that reads the
    flag's owner, for ``FEATURE_FLAG_SCOPE``.

    *protected* says when the change is refused while production requires
    approval for flag changes (#2013; schedules write production only):
    ``ALWAYS`` (activate, resume, a manual advance), ``IF_ACTIVE`` (a change
    to the schedule or its stages while the schedule is active) or ``NEVER``.
    Each route passes exactly one; there is no default.
    """
    schedule = None
    if stage_id is not None:
        stage = db.query(RolloutStage).filter(RolloutStage.id == stage_id).first()
        if stage is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Rollout stage not found with ID: {stage_id}",
            )
        schedule_id = stage.rollout_schedule_id
    if schedule_id is not None:
        schedule = (
            db.query(RolloutSchedule).filter(RolloutSchedule.id == schedule_id).first()
        )
        if schedule is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Rollout schedule not found with ID: {schedule_id}",
            )
        flag_id = schedule.feature_flag_id
    flag = db.query(FeatureFlag).filter(FeatureFlag.id == flag_id).first()
    if flag is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Feature flag not found with ID: {flag_id}",
        )
    if not can_act_on_feature_flag(user, flag.owner_id, Action.UPDATE):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not enough permissions to change this feature flag's rollout",
        )
    refuse_rollout_change(db, protected, schedule)
    return flag


def _record_rollout(
    db: Session, user: User, flag_id: UUID, before: dict, verb: str
) -> None:
    """The audit entry for a schedule or stage change: a
    ``feature_flag_update`` on the schedule's flag, with the reason
    "rollout schedule <verb>". Passed to the service as ``record`` and called
    before its commit, so the change and the entry are committed together or
    not at all (#1042): if the entry cannot be written, ``AuditWriteFailed``
    is raised and nothing is saved.
    """
    with AuditService.audit_with_change(
        db,
        action=ActionType.FEATURE_FLAG_UPDATE,
        entity_type=EntityType.FEATURE_FLAG,
        entity_id=flag_id,
    ):
        flag = db.query(FeatureFlag).filter(FeatureFlag.id == flag_id).first()
        after = audit_snapshot(EntityType.FEATURE_FLAG, flag) if flag else before
        old_value, new_value = audit_changes(before, after)
        AuditService.record(
            db,
            actor=user,
            action=ActionType.FEATURE_FLAG_UPDATE,
            entity_type=EntityType.FEATURE_FLAG,
            entity_id=flag_id,
            entity_name=after.get("name") or str(flag_id),
            before=old_value,
            after=new_value,
            reason=f"rollout schedule {verb}",
        )


@router.post(
    "/",
    response_model=RolloutScheduleResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new rollout schedule",
)
def create_rollout_schedule(
    *,
    db: Session = Depends(deps.get_db),
    data: RolloutScheduleCreate,
    current_user: User = Depends(deps.get_current_active_user),
    _: User = Depends(deps.require_feature_flag_update),
) -> Any:
    """
    Create a new rollout schedule for a feature flag.

    This endpoint allows users to create a gradual rollout schedule for a feature flag.
    A schedule consists of multiple stages with defined criteria for progression.
    """
    flag_id = data.feature_flag_id
    flag = _require_update_on_flag(db, current_user, NEVER, flag_id=flag_id)
    before = audit_snapshot(EntityType.FEATURE_FLAG, flag)
    try:
        schedule = RolloutService.create_rollout_schedule(
            db=db,
            data=data,
            owner_id=current_user.id,
            record=lambda: _record_rollout(
                db, current_user, flag.id, before, "created"
            ),
        )
        return _answer(db, schedule)
    except MetricStageRefused as e:
        raise _metric_stage_refused(e) from None
    except RolloutRuleConflict as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except IntegrityError as e:
        if _violated_constraint(e) == SCHEDULE_DATES_CONSTRAINT:
            db.rollback()
            raise _schedule_dates_refused() from None
        # Every other constraint keeps the answer and the log line of the
        # ``except Exception`` below. Not a bare ``raise``: an exception
        # leaving this handler does not reach that one.
        logger.error(f"Error creating rollout schedule: {e!s}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while creating the rollout schedule",
        )
    except Exception as e:
        logger.error(f"Error creating rollout schedule: {e!s}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while creating the rollout schedule",
        )


@router.get(
    "/",
    response_model=RolloutScheduleListResponse,
    summary="Get list of rollout schedules",
)
def get_rollout_schedules(
    *,
    db: Session = Depends(deps.get_db),
    feature_flag_id: Optional[UUID] = Query(
        None, description="Filter by feature flag ID"
    ),
    # `status` in the URL only: a Python parameter called `status` hid the
    # `fastapi.status` module in this body, so the `except` below raised
    # AttributeError instead of its 500.
    status_filter: Optional[RolloutScheduleStatus] = Query(
        None, alias="status", description="Filter by status"
    ),
    skip: int = Query(
        0,
        ge=0,
        le=MAX_OFFSET,
        description="Number of records to skip",
        json_schema_extra=describe_as_int64,
    ),
    limit: int = Query(
        100, ge=1, le=1000, description="Maximum number of records to return"
    ),
    current_user: User = Depends(deps.get_current_active_user),
) -> Any:
    """
    Get a list of rollout schedules with optional filtering.

    This endpoint returns a paginated list of rollout schedules.
    The results can be filtered by feature flag ID and status.
    """
    try:
        schedules, total = RolloutService.get_rollout_schedules(
            db=db,
            feature_flag_id=feature_flag_id,
            owner_id=None,  # Don't filter by owner - allow viewing all schedules
            status=status_filter,
            skip=skip,
            limit=limit,
        )

        return {
            "items": _answers(db, schedules),
            "total": total,
            "skip": skip,
            "limit": limit,
        }
    except Exception as e:
        logger.error(f"Error getting rollout schedules: {e!s}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while retrieving rollout schedules",
        )


@router.get(
    "/{schedule_id}",
    response_model=RolloutScheduleResponse,
    summary="Get a specific rollout schedule",
)
def get_rollout_schedule(
    *,
    db: Session = Depends(deps.get_db),
    schedule_id: UUID = Path(..., description="The ID of the rollout schedule"),
    current_user: User = Depends(deps.get_current_active_user),
) -> Any:
    """
    Get a specific rollout schedule by ID.

    This endpoint returns detailed information about a rollout schedule,
    including all its stages and current status.
    """
    schedule = RolloutService.get_rollout_schedule(db=db, schedule_id=schedule_id)

    if not schedule:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Rollout schedule not found with ID: {schedule_id}",
        )

    return _answer(db, schedule)


@router.put(
    "/{schedule_id}",
    response_model=RolloutScheduleResponse,
    summary="Update a rollout schedule",
)
def update_rollout_schedule(
    *,
    db: Session = Depends(deps.get_db),
    schedule_id: UUID = Path(..., description="The ID of the rollout schedule"),
    data: RolloutScheduleUpdate,
    current_user: User = Depends(deps.get_current_active_user),
    _: User = Depends(deps.require_feature_flag_update),
) -> Any:
    """
    Update an existing rollout schedule.

    This endpoint updates the properties of a rollout schedule. It does not
    take `stages`: a request that contains it answers 422. Add a stage with
    `POST /api/v1/rollout-schedules/{schedule_id}/stages` and change one with
    `PUT /api/v1/rollout-schedules/stages/{stage_id}`.

    `guardrails` (beta), when sent, replaces the schedule's guardrails, each
    with a fresh state; only a draft or paused schedule takes it (400
    otherwise), and `[]` on a schedule with a metric-based stage answers 422.
    """
    flag = _require_update_on_flag(db, current_user, IF_ACTIVE, schedule_id=schedule_id)
    before = audit_snapshot(EntityType.FEATURE_FLAG, flag)
    try:
        schedule = RolloutService.update_rollout_schedule(
            db=db,
            schedule_id=schedule_id,
            data=data,
            record=lambda: _record_rollout(
                db, current_user, flag.id, before, "updated"
            ),
        )

        if not schedule:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Rollout schedule not found with ID: {schedule_id}",
            )

        return _answer(db, schedule)
    except MetricStageRefused as e:
        raise _metric_stage_refused(e) from None
    except RolloutRuleConflict as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except HTTPException:
        raise  # this route's own 404: not an unexpected failure
    except IntegrityError as e:
        if _violated_constraint(e) == SCHEDULE_DATES_CONSTRAINT:
            db.rollback()
            raise _schedule_dates_refused() from None
        # Every other constraint keeps the answer and the log line of the
        # ``except Exception`` below. Not a bare ``raise``: an exception
        # leaving this handler does not reach that one.
        logger.error(f"Error updating rollout schedule: {e!s}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while updating the rollout schedule",
        )
    except Exception as e:
        logger.error(f"Error updating rollout schedule: {e!s}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while updating the rollout schedule",
        )


@router.delete(
    "/{schedule_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a rollout schedule",
)
def delete_rollout_schedule(
    *,
    db: Session = Depends(deps.get_db),
    schedule_id: UUID = Path(..., description="The ID of the rollout schedule"),
    current_user: User = Depends(deps.get_current_active_user),
    _: User = Depends(deps.require_feature_flag_update),
) -> None:
    """
    Delete a rollout schedule.

    This endpoint allows deletion of a rollout schedule. Active schedules
    cannot be deleted and must be paused or cancelled first.
    """
    flag = _require_update_on_flag(db, current_user, NEVER, schedule_id=schedule_id)
    before = audit_snapshot(EntityType.FEATURE_FLAG, flag)
    try:
        success = RolloutService.delete_rollout_schedule(
            db=db,
            schedule_id=schedule_id,
            record=lambda: _record_rollout(
                db, current_user, flag.id, before, "deleted"
            ),
        )

        if not success:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Rollout schedule not found with ID: {schedule_id}",
            )

    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        logger.error(f"Error deleting rollout schedule: {e!s}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while deleting the rollout schedule",
        )


@router.post(
    "/{schedule_id}/activate",
    response_model=RolloutScheduleResponse,
    summary="Activate a rollout schedule",
)
def activate_rollout_schedule(
    *,
    db: Session = Depends(deps.get_db),
    schedule_id: UUID = Path(..., description="The ID of the rollout schedule"),
    current_user: User = Depends(deps.get_current_active_user),
    _: User = Depends(deps.require_feature_flag_update),
) -> Any:
    """
    Activate a rollout schedule.

    This endpoint transitions a schedule from DRAFT or PAUSED to ACTIVE status,
    which enables its automatic processing by the scheduler. A schedule with
    a metric-based stage and no guardrail, or with a metric-based first
    stage, answers 422.
    """
    flag = _require_update_on_flag(db, current_user, ALWAYS, schedule_id=schedule_id)
    before = audit_snapshot(EntityType.FEATURE_FLAG, flag)
    try:
        schedule = RolloutService.activate_rollout_schedule(
            db=db,
            schedule_id=schedule_id,
            record=lambda: _record_rollout(
                db, current_user, flag.id, before, "activated"
            ),
        )

        if not schedule:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Rollout schedule not found with ID: {schedule_id}",
            )

        return _answer(db, schedule)
    except MetricStageRefused as e:
        raise _metric_stage_refused(e) from None
    except RolloutRuleConflict as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except HTTPException:
        raise  # this route's own 404: not an unexpected failure
    except Exception as e:
        logger.error(f"Error activating rollout schedule: {e!s}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while activating the rollout schedule",
        )


@router.post(
    "/{schedule_id}/pause",
    response_model=RolloutScheduleResponse,
    summary="Pause a rollout schedule",
)
def pause_rollout_schedule(
    *,
    db: Session = Depends(deps.get_db),
    schedule_id: UUID = Path(..., description="The ID of the rollout schedule"),
    current_user: User = Depends(deps.get_current_active_user),
    _: User = Depends(deps.require_feature_flag_update),
) -> Any:
    """
    Pause an active rollout schedule.

    This endpoint transitions a schedule from ACTIVE to PAUSED status,
    which temporarily suspends its processing by the scheduler.
    """
    flag = _require_update_on_flag(db, current_user, NEVER, schedule_id=schedule_id)
    before = audit_snapshot(EntityType.FEATURE_FLAG, flag)
    try:
        schedule = RolloutService.pause_rollout_schedule(
            db=db,
            schedule_id=schedule_id,
            record=lambda: _record_rollout(db, current_user, flag.id, before, "paused"),
        )

        if not schedule:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Rollout schedule not found with ID: {schedule_id}",
            )

        return _answer(db, schedule)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        logger.error(f"Error pausing rollout schedule: {e!s}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while pausing the rollout schedule",
        )


@router.post(
    "/{schedule_id}/cancel",
    response_model=RolloutScheduleResponse,
    summary="Cancel a rollout schedule",
)
def cancel_rollout_schedule(
    *,
    db: Session = Depends(deps.get_db),
    schedule_id: UUID = Path(..., description="The ID of the rollout schedule"),
    current_user: User = Depends(deps.get_current_active_user),
    _: User = Depends(deps.require_feature_flag_update),
) -> Any:
    """
    Cancel a rollout schedule.

    This endpoint transitions a schedule to CANCELLED status,
    which permanently stops its processing by the scheduler.
    """
    flag = _require_update_on_flag(db, current_user, NEVER, schedule_id=schedule_id)
    before = audit_snapshot(EntityType.FEATURE_FLAG, flag)
    try:
        schedule = RolloutService.cancel_rollout_schedule(
            db=db,
            schedule_id=schedule_id,
            record=lambda: _record_rollout(
                db, current_user, flag.id, before, "cancelled"
            ),
        )

        if not schedule:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Rollout schedule not found with ID: {schedule_id}",
            )

        return _answer(db, schedule)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        logger.error(f"Error cancelling rollout schedule: {e!s}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while cancelling the rollout schedule",
        )


@router.post(
    "/{schedule_id}/stages",
    response_model=RolloutStageResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Add a stage to a rollout schedule",
)
def add_rollout_stage(
    *,
    db: Session = Depends(deps.get_db),
    schedule_id: UUID = Path(..., description="The ID of the rollout schedule"),
    data: RolloutStageCreate,
    current_user: User = Depends(deps.get_current_active_user),
    _: User = Depends(deps.require_feature_flag_update),
) -> Any:
    """
    Add a new stage to a rollout schedule.

    This endpoint allows adding a new stage to an existing rollout schedule.
    The stage defines a target percentage and criteria for activation.
    """
    flag = _require_update_on_flag(db, current_user, IF_ACTIVE, schedule_id=schedule_id)
    before = audit_snapshot(EntityType.FEATURE_FLAG, flag)
    try:
        stage = RolloutService.add_rollout_stage(
            db=db,
            schedule_id=schedule_id,
            data=data,
            record=lambda: _record_rollout(
                db, current_user, flag.id, before, "stage added"
            ),
        )

        if not stage:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Rollout schedule not found with ID: {schedule_id}",
            )

        return stage
    except MetricStageRefused as e:
        raise _metric_stage_refused(e) from None
    except RolloutRuleConflict as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except HTTPException:
        raise  # this route's own 404: not an unexpected failure
    except Exception as e:
        logger.error(f"Error adding rollout stage: {e!s}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while adding the rollout stage",
        )


@router.put(
    "/stages/{stage_id}",
    response_model=RolloutStageResponse,
    summary="Update a rollout stage",
)
def update_rollout_stage(
    *,
    db: Session = Depends(deps.get_db),
    stage_id: UUID = Path(..., description="The ID of the rollout stage"),
    data: RolloutStageUpdate,
    current_user: User = Depends(deps.get_current_active_user),
    _: User = Depends(deps.require_feature_flag_update),
) -> Any:
    """
    Update an existing rollout stage.

    This endpoint allows updating the properties of a rollout stage,
    including its target percentage and trigger criteria.
    """
    flag = _require_update_on_flag(db, current_user, IF_ACTIVE, stage_id=stage_id)
    before = audit_snapshot(EntityType.FEATURE_FLAG, flag)
    try:
        stage = RolloutService.update_rollout_stage(
            db=db,
            stage_id=stage_id,
            data=data,
            record=lambda: _record_rollout(
                db, current_user, flag.id, before, "stage updated"
            ),
        )

        if not stage:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Rollout stage not found with ID: {stage_id}",
            )

        return stage
    except MetricStageRefused as e:
        raise _metric_stage_refused(e) from None
    except RolloutRuleConflict as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except HTTPException:
        raise  # this route's own 404: not an unexpected failure
    except Exception as e:
        logger.error(f"Error updating rollout stage: {e!s}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while updating the rollout stage",
        )


@router.delete(
    "/stages/{stage_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a rollout stage",
)
def delete_rollout_stage(
    *,
    db: Session = Depends(deps.get_db),
    stage_id: UUID = Path(..., description="The ID of the rollout stage"),
    current_user: User = Depends(deps.get_current_active_user),
    _: User = Depends(deps.require_feature_flag_update),
) -> None:
    """
    Delete a rollout stage.

    This endpoint allows deletion of a pending rollout stage.
    Stages that are already in progress or completed cannot be deleted.
    """
    flag = _require_update_on_flag(db, current_user, NEVER, stage_id=stage_id)
    before = audit_snapshot(EntityType.FEATURE_FLAG, flag)
    try:
        success = RolloutService.delete_rollout_stage(
            db=db,
            stage_id=stage_id,
            record=lambda: _record_rollout(
                db, current_user, flag.id, before, "stage deleted"
            ),
        )

        if not success:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Rollout stage not found with ID: {stage_id}",
            )

    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        logger.error(f"Error deleting rollout stage: {e!s}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while deleting the rollout stage",
        )


@router.post(
    "/stages/{stage_id}/advance",
    response_model=RolloutStageResponse,
    summary="Manually advance a stage",
)
def manually_advance_stage(
    *,
    db: Session = Depends(deps.get_db),
    stage_id: UUID = Path(..., description="The ID of the rollout stage"),
    current_user: User = Depends(deps.get_current_active_user),
    _: User = Depends(deps.require_feature_flag_update),
) -> Any:
    """
    Manually advance a stage with manual trigger type.

    This endpoint allows manually triggering a stage transition
    for stages with manual trigger types. Completing a stage starts the next
    one, unless that one is metric-based: it stays pending until the
    scheduler finds the schedule's guardrails show no breach.
    """
    flag = _require_update_on_flag(db, current_user, ALWAYS, stage_id=stage_id)
    before = audit_snapshot(EntityType.FEATURE_FLAG, flag)
    try:
        stage = RolloutService.manually_advance_stage(
            db=db,
            stage_id=stage_id,
            record=lambda: _record_rollout(
                db, current_user, flag.id, before, "stage advanced"
            ),
        )

        if not stage:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Rollout stage not found with ID: {stage_id}",
            )

        return stage
    except RolloutRuleConflict as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except HTTPException:
        raise  # this route's own 404: not an unexpected failure
    except Exception as e:
        logger.error(f"Error advancing rollout stage: {e!s}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while advancing the rollout stage",
        )
