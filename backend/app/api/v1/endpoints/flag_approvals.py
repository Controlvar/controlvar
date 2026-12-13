"""Approval requests for flag changes (#2013, beta), under ``/approval-requests``.

In an environment that requires approval for flag changes, the environment
PUT and a promotion file a change as an approval request instead of applying
it (``flag_environments._hold``). Here a signed-in user lists and reads them,
an approver approves (which applies the change) or rejects one, and its
requester or a superuser cancels one.

* Any signed-in user may read requests, as any may read flags. Who
  requested or decided one is shown only to whom the audit log would show
  it, and to the environment's approvers (``flag_approval_gate.read_requests``).
* Approve and reject need UPDATE on the flag (``can_act_on_feature_flag``)
  and ``can_approve_flag_change``: never the requester, superusers included.
* A request is ``pending`` until it is ``applied``, ``failed``, ``rejected``
  or ``cancelled``; all four are final.
* A list item carries a summary of its change, computed by the database, and
  the list never loads the change's settings; every answer about one request
  carries them as well (``flag_approval_gate.read_requests``).

Approving locks the flag (``lock_flag``), then the request, and applies the
change through ``flag_environments._save`` only while the environment still
has the settings the request was made against (``base``): a rollback, a stage
advance or any other change since fails the request instead, so an approval
never puts back a value that was rolled back. The change, its entries and the
approval's entry are committed together.
"""

import logging
from datetime import datetime, timezone
from typing import Any, Optional
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Path, Query, status
from fastapi.exceptions import RequestValidationError
from sqlalchemy.orm import Session, defer

from backend.app.api import deps
from backend.app.api.flag_approval_gate import (
    CANCEL_REFUSED,
    OWN_REQUEST_REFUSED,
    approver_refusal_text,
    approver_role,
    decided_refusal_text,
    differs,
    policies,
    read_requests,
    request_audit,
    stale_refusal_text,
)
from backend.app.api.off_loop_route import OffLoopRoute
from backend.app.api.segment_rules import refuse_unusable_segments
from backend.app.api.v1.endpoints.flag_environments import (
    _rechecked,
    _refuse_to_turn_an_archived_flag_on,
    _refuse_what_cannot_be_served,
    _save,
)
from backend.app.core.flag_environments import FlagEnvironmentName
from backend.app.core.logger import unexpected_failure
from backend.app.core.permissions import (
    Action,
    can_act_on_feature_flag,
    can_approve_flag_change,
    can_cancel_flag_change,
)
from backend.app.models.audit_log import ActionType, EntityType
from backend.app.models.feature_flag import ARCHIVED_FLAG_DETAIL, FeatureFlag
from backend.app.models.flag_approval import FlagApprovalRequest
from backend.app.models.user import User
from backend.app.schemas.flag_approval import (
    ApprovalDecision,
    ApprovalRequestStatus,
    FlagApprovalRequestList,
    FlagApprovalRequestRead,
    RejectionDecision,
)
from backend.app.services.audit_service import AuditService
from backend.app.services.flag_environment_service import (
    SETTING_FIELDS,
    effective_settings,
    lock_flag,
    setting_of,
)

logger = logging.getLogger(__name__)

router = APIRouter(route_class=OffLoopRoute)

#: The most requests one page may hold.
MAX_LIMIT = 100

#: What a failed request's ``decision_comment`` says when its change is
#: refused at approval: fixed sentences, never the refused values.
FAILED_STALE = (
    "The environment's settings changed after the request was made; nothing was "
    "applied."
)
FAILED_REFUSED = (
    "The change was refused when it was approved: its settings cannot be applied "
    "now. Nothing was applied."
)

_BETA = {"x-stability": "beta"}
_SIGN_IN = {401: {"description": "Authentication failed"}}
_ONE = {**_SIGN_IN, 404: {"description": "No approval request has this id"}}
_DECIDE = {
    **_ONE,
    403: {"description": "The caller may not decide this request"},
    409: {
        "description": (
            "The request is not pending, or (approve) the environment's settings "
            "changed since it was made and it failed"
        )
    },
    500: {"description": "Nothing was changed"},
}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _not_found() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND, detail="Approval request not found"
    )


def _found(db: Session, request_id: UUID) -> FlagApprovalRequest:
    request = (
        db.query(FlagApprovalRequest)
        .filter(FlagApprovalRequest.id == request_id)
        .one_or_none()
    )
    if request is None:
        raise _not_found()
    return request


def _locked(db: Session, request_id: UUID) -> FlagApprovalRequest:
    """The request row, locked until this transaction ends, as stored now."""
    request = (
        db.query(FlagApprovalRequest)
        .filter(FlagApprovalRequest.id == request_id)
        .populate_existing()
        .with_for_update()
        .one_or_none()
    )
    if request is None:
        raise _not_found()
    return request


def _refuse_unless_pending(request: FlagApprovalRequest) -> None:
    if request.status != "pending":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=decided_refusal_text(request.status),
        )


def _refuse_unless_approver(
    db: Session, request: FlagApprovalRequest, current_user: User
) -> FeatureFlag:
    """Refuse unless *current_user* may approve or reject *request*; the flag.

    ``can_approve_flag_change`` alone decides; the requester is told why.
    """
    flag = db.query(FeatureFlag).filter(FeatureFlag.id == request.feature_flag_id).one()
    role = approver_role(policies(db), request.environment)
    refused = approver_refusal_text(request.environment, role)
    if not can_act_on_feature_flag(current_user, flag.owner_id, Action.UPDATE):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=refused)
    if not can_approve_flag_change(current_user, role, request.requested_by):
        own = request.requested_by is not None and str(request.requested_by) == str(
            current_user.id
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=OWN_REQUEST_REFUSED if own else refused,
        )
    return flag


def _decide(
    db: Session,
    request: FlagApprovalRequest,
    flag: FeatureFlag,
    current_user: User,
    new_status: str,
    action: ActionType,
    comment: Optional[str],
) -> None:
    """Set *request*'s final status and add its entry; the caller commits."""
    request.status = new_status
    request.decided_by = current_user.id
    request.decided_at = _utcnow()
    request.decision_comment = comment
    with AuditService.audit_with_change(
        db, action=action, entity_type=EntityType.FEATURE_FLAG, entity_id=flag.id
    ):
        AuditService.record(
            db,
            actor=current_user,
            action=action,
            entity_type=EntityType.FEATURE_FLAG,
            entity_id=flag.id,
            entity_name=flag.name,
            before={"approval_request": str(request.id), "status": "pending"},
            after={**request_audit(request), "status": new_status},
            reason=f"approval request {request.id}",
        )


def _read(db: Session, request: FlagApprovalRequest, caller: User) -> Any:
    db.refresh(request)
    (read,) = read_requests(db, [request], caller)
    return read


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


@router.get(
    "",
    response_model=FlagApprovalRequestList,
    summary="List approval requests (beta)",
    response_description="A page of approval requests, newest first",
    openapi_extra=_BETA,
    responses=_SIGN_IN,
)
def list_approval_requests(
    request_status: ApprovalRequestStatus = Query(
        "pending", alias="status", description="Only requests with this status."
    ),
    environment: Optional[FlagEnvironmentName] = Query(
        None, description="Only requests for this environment."
    ),
    feature_flag_id: Optional[UUID] = Query(
        None, description="Only requests for this feature flag."
    ),
    limit: int = Query(
        50, ge=1, le=MAX_LIMIT, description="At most this many, 1 to 100."
    ),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> FlagApprovalRequestList:
    """
    List approval requests (beta), newest first.

    `status` defaults to `pending`. `total` counts every request that matches
    the filters; the page holds the newest `limit` of them. Any signed-in user may list them; who requested and who
    decided a request is shown to that user, to whoever may read every audit
    entry, and (the requester) to whoever may approve in that environment, and
    is null for everyone else. `can_approve` and `can_cancel` say what the
    caller may do with each.

    Each item carries a summary of its change (`summary`), not the settings
    themselves: reading one request answers its `changes` and `base`.
    """
    query = db.query(FlagApprovalRequest).filter(
        FlagApprovalRequest.status == request_status
    )
    if environment is not None:
        query = query.filter(FlagApprovalRequest.environment == environment)
    if feature_flag_id is not None:
        query = query.filter(FlagApprovalRequest.feature_flag_id == feature_flag_id)
    total = query.count()
    # The page never loads `changes` or `base`: each item's summary is
    # computed by the database (`change_summaries`).
    page = (
        query.options(
            defer(FlagApprovalRequest.changes, raiseload=True),
            defer(FlagApprovalRequest.base, raiseload=True),
        )
        .order_by(FlagApprovalRequest.created_at.desc(), FlagApprovalRequest.id.desc())
        .limit(limit)
        .all()
    )
    return FlagApprovalRequestList(
        items=read_requests(db, page, current_user, listed=True),
        total=total,
        limit=limit,
    )


@router.get(
    "/{request_id}",
    response_model=FlagApprovalRequestRead,
    summary="Get an approval request (beta)",
    response_description="The approval request",
    openapi_extra=_BETA,
    responses=_ONE,
)
def get_approval_request(
    request_id: UUID = Path(..., description="The ID of the approval request"),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> FlagApprovalRequestRead:
    """
    Get one approval request (beta): what the list shows of it, and the
    settings its change sets (`changes`) and was made against (`base`).
    """
    (read,) = read_requests(db, [_found(db, request_id)], current_user)
    return read


# ---------------------------------------------------------------------------
# Decisions
# ---------------------------------------------------------------------------


@router.post(
    "/{request_id}/approve",
    response_model=FlagApprovalRequestRead,
    summary="Approve an approval request (beta)",
    response_description="The request, now applied",
    openapi_extra=_BETA,
    responses={
        **_DECIDE,
        400: {"description": "The flag was archived since; the request failed"},
        422: {
            "description": (
                "The change is refused now (its rules, split or segments); the "
                "request failed"
            )
        },
    },
)
def approve_approval_request(
    request_id: UUID = Path(..., description="The ID of the approval request"),
    decision: Optional[ApprovalDecision] = Body(
        None, description="An optional comment"
    ),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> FlagApprovalRequestRead:
    """
    Approve an approval request (beta): its change is applied now.

    Only an approver for the request's environment may approve: a superuser,
    an ADMIN, or under a `DEVELOPER` policy a DEVELOPER, never the user who
    requested it. The change is applied only while the environment still has
    the settings the request was made against; if they changed (a rollback, a
    stage, another change), the request fails with 409 and nothing is applied.
    A change refused now (an archived flag: 400; rules, a split or a segment
    that cannot be used: 422) fails the request too.

    The change, its audit entries (naming the request, with the approver as
    the actor) and the approval's entry are saved together: if an entry cannot
    be written, nothing is changed, the request stays pending and the answer is
    500.

    Raises:
        HTTPException 403: The caller may not approve this request
        HTTPException 404: No approval request has this id
        HTTPException 409: The request is not pending, or it failed as stale
    """
    found = _found(db, request_id)
    flag = _refuse_unless_approver(db, found, current_user)
    flag = lock_flag(db, flag.id)
    if flag is None:
        raise _not_found()
    request = _locked(db, request_id)
    _refuse_unless_pending(request)
    environment = request.environment
    current = effective_settings(
        flag, setting_of(db, flag.id, environment), environment
    )
    if any(differs(current[name], request.base.get(name)) for name in SETTING_FIELDS):
        _fail(db, request, flag, current_user, FAILED_STALE)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=stale_refusal_text(environment)
        )
    changes = dict(request.changes)
    try:
        _rechecked(changes)
        _refuse_what_cannot_be_served(flag, environment, changes, db)
        if "targeting_rules" in changes:
            refuse_unusable_segments(db, changes["targeting_rules"])
        _refuse_to_turn_an_archived_flag_on(flag, changes)
    except (RequestValidationError, HTTPException) as refused:
        detail = getattr(refused, "detail", None)
        _fail(db, request, flag, current_user, _failed_sentence(detail))
        raise
    comment = decision.comment if decision is not None else None
    requester = _requester_name(db, request)

    def mark_applied() -> None:
        _decide(
            db,
            request,
            flag,
            current_user,
            "applied",
            ActionType.APPROVAL_REQUEST_APPROVE,
            comment,
        )

    _save(
        db,
        current_user,
        flag,
        environment,
        changes,
        promoted_from=request.source_environment,
        on_saved=mark_applied,
        reason=f"approval request {request.id}, requested by {requester}",
    )
    return _read(db, request, current_user)


def _failed_sentence(detail: Any) -> str:
    """The failure's fixed sentence: the archived flag's own, else
    :data:`FAILED_REFUSED`; never a refusal's other text."""
    return ARCHIVED_FLAG_DETAIL if detail == ARCHIVED_FLAG_DETAIL else FAILED_REFUSED


def _requester_name(db: Session, request: FlagApprovalRequest) -> str:
    if request.requested_by is None:
        return "a deleted user"
    email = db.query(User.email).filter(User.id == request.requested_by).scalar()
    return email or str(request.requested_by)


def _fail(
    db: Session,
    request: FlagApprovalRequest,
    flag: FeatureFlag,
    current_user: User,
    sentence: str,
) -> None:
    """Mark *request* failed with its entry, and commit; nothing is applied."""
    try:
        _decide(
            db,
            request,
            flag,
            current_user,
            "failed",
            ActionType.APPROVAL_REQUEST_FAIL,
            sentence,
        )
        db.commit()
    except Exception as e:
        raise unexpected_failure(
            e,
            "Approval request approve",
            "Could not approve the request",
            db=db,
            logger=logger,
        )


@router.post(
    "/{request_id}/reject",
    response_model=FlagApprovalRequestRead,
    summary="Reject an approval request (beta)",
    response_description="The request, now rejected",
    openapi_extra=_BETA,
    responses={**_DECIDE, 422: {"description": "The reason is missing or too long"}},
)
def reject_approval_request(
    decision: RejectionDecision = Body(..., description="Why it is rejected"),
    request_id: UUID = Path(..., description="The ID of the approval request"),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> FlagApprovalRequestRead:
    """
    Reject an approval request (beta), with a reason of 1 to 2000 characters.

    Only an approver for the request's environment may reject it, as for
    approving; nothing is applied. The rejection and its audit entry are saved
    together.

    Raises:
        HTTPException 403: The caller may not reject this request
        HTTPException 404: No approval request has this id
        HTTPException 409: The request is not pending
    """
    found = _found(db, request_id)
    flag = _refuse_unless_approver(db, found, current_user)
    request = _locked(db, request_id)
    _refuse_unless_pending(request)
    try:
        _decide(
            db,
            request,
            flag,
            current_user,
            "rejected",
            ActionType.APPROVAL_REQUEST_REJECT,
            decision.comment,
        )
        db.commit()
    except Exception as e:
        raise unexpected_failure(
            e,
            "Approval request reject",
            "Could not reject the request",
            db=db,
            logger=logger,
        )
    return _read(db, request, current_user)


@router.post(
    "/{request_id}/cancel",
    response_model=FlagApprovalRequestRead,
    summary="Cancel an approval request (beta)",
    response_description="The request, now cancelled",
    openapi_extra=_BETA,
    responses=_DECIDE,
)
def cancel_approval_request(
    request_id: UUID = Path(..., description="The ID of the approval request"),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> FlagApprovalRequestRead:
    """
    Cancel an approval request (beta): its requester or a superuser may.

    Nothing is applied. The cancellation and its audit entry are saved
    together.

    Raises:
        HTTPException 403: The caller is neither the requester nor a superuser
        HTTPException 404: No approval request has this id
        HTTPException 409: The request is not pending
    """
    found = _found(db, request_id)
    if not can_cancel_flag_change(current_user, found.requested_by):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=CANCEL_REFUSED
        )
    flag = db.query(FeatureFlag).filter(FeatureFlag.id == found.feature_flag_id).one()
    request = _locked(db, request_id)
    _refuse_unless_pending(request)
    try:
        _decide(
            db,
            request,
            flag,
            current_user,
            "cancelled",
            ActionType.APPROVAL_REQUEST_CANCEL,
            None,
        )
        db.commit()
    except Exception as e:
        raise unexpected_failure(
            e,
            "Approval request cancel",
            "Could not cancel the request",
            db=db,
            logger=logger,
        )
    return _read(db, request, current_user)
