"""
Feature Flag API endpoints.

This module provides RESTful API endpoints for creating, reading, updating, and deleting
feature flags in the experimentation platform. It implements functionality to toggle and
manage feature flags for gradual rollouts and A/B testing.
"""

import json
import logging
from datetime import datetime
from typing import Annotated, Any, Callable, Dict, Optional
from uuid import UUID

from fastapi import (
    APIRouter,
    Body,
    Depends,
    HTTPException,
    Path,
    Query,
    Request,
    Response,
    status,
)
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from backend.app.api import deps
from backend.app.api.enum_filters import enum_filter
from backend.app.api.error_examples import detail_response, server_error_response
from backend.app.api.flag_approval_gate import (
    protected_environments,
    refuse_flag_level_change,
    refuse_stable_update,
    refuse_status_change,
    refuse_turned_on_create,
)
from backend.app.api.key_environment import presented_environment
from backend.app.api.off_loop_route import OffLoopRoute
from backend.app.api.query_params import MAX_OFFSET, describe_as_int64
from backend.app.api.read_scope import get_current_reader
from backend.app.api.segment_rules import refuse_unusable_segments
from backend.app.core.config import settings
from backend.app.core.context_limits import (
    CONTEXT_TOO_DEEP,
    check_context,
    check_context_text,
)
from backend.app.core.flag_environments import PRODUCTION
from backend.app.core.flag_values import (
    SERVING_FIELDS,
    VALUE_FIELDS,
    flag_value_type,
    serve,
)
from backend.app.core.logger import unexpected_failure
from backend.app.core.metrics import record_flag_evaluation
from backend.app.core.permissions import (
    Action,
    ResourceType,
    can_act_on_feature_flag,
    check_permission,
    feature_flag_roles_for,
)
from backend.app.crud import crud_feature_flag
from backend.app.models.audit_log import ActionType, EntityType
from backend.app.models.compliance_audit_event import AuditAction, AuditOutcome
from backend.app.models.feature_flag import (
    ARCHIVED_FLAG_DETAIL,
    ArchivedFlagError,
    FeatureFlag,
    FeatureFlagStatus,
    flag_status_name,
)
from backend.app.models.user import User
from backend.app.schemas.audit_log import ToggleRequest, ToggleResponse
from backend.app.schemas.feature_flag import (
    STATUS_READ_ONLY,
    FeatureFlagCreate,
    FeatureFlagListItem,
    FeatureFlagListResponse,
    FeatureFlagRead,
    FeatureFlagUpdate,
    error_place,
)
from backend.app.schemas.storable_text import storable_text_param
from backend.app.services.audit_log_service import AuditLogService
from backend.app.services.audit_service import (
    AuditService,
    AuditWriteFailed,
    _as_audit_text,
    audit_changes,
    audit_created,
    audit_identity,
    audit_snapshot,
)
from backend.app.services.feature_flag_service import (
    FeatureFlagService,
    FlagStatusReadOnly,
    FlagValuesRefused,
    FlagVerb,
    transition,
)
from backend.app.services.flag_environment_reads import served_flag
from backend.app.services.flag_environment_service import audit_side_rows
from backend.app.services.flag_prerequisite_writes import (
    flag_is_prerequisite,
    is_prerequisite_violation,
)
from backend.app.services.stale_flags import stale_clock, stale_reasons

# Setup logger
logger = logging.getLogger(__name__)

#: Postgres error code for a unique constraint violation.
_UNIQUE_VIOLATION = "23505"

#: The list's ``status`` filter values, as the flag responses spell them (#955).
FLAG_STATUS_SPELLINGS = ("active", "inactive", "archived")

FLAG_STATUS_FILTER_DESCRIPTION = (
    "Only flags with this status: `active`, `inactive` or `archived`, in any "
    "case. Any other value answers 422; an empty value means no filter."
)

#: The list's ``stale`` filter (#1808).
FLAG_STALE_FILTER_DESCRIPTION = (
    "true returns only stale flags, false the rest; omit for all. Archived "
    "flags are never stale."
)


def _flag_key_taken_detail(key: str) -> str:
    return f"Feature flag with key '{key}' already exists"


def _flag_key_held_by_another(
    db: Session, key: str, exclude_id: Optional[UUID] = None
) -> bool:
    """True when a stored flag other than *exclude_id* has *key*.

    One indexed query on the unique key, so it holds however many flags exist.
    """
    query = db.query(FeatureFlag.id).filter(FeatureFlag.key == key)
    if exclude_id is not None:
        query = query.filter(FeatureFlag.id != exclude_id)
    return query.first() is not None


def _raise_if_key_conflict(
    db: Session, exc: IntegrityError, key: Optional[str], exclude_id: Optional[UUID]
) -> None:
    """Answer 409 when *exc* is a unique violation and *key* is now taken.

    The pre-checks in create and update leave a gap before the commit: another
    request can store the same key in it, and the unique index on ``key`` then
    refuses ours. Decided by rolling back and looking the key up again (as
    users.py does for emails), not by parsing the driver's message or naming
    the index -- its name depends on how the schema was built. Returns without
    raising when the refusal was about something else; the caller re-raises.
    """
    db.rollback()
    orig = getattr(exc, "orig", None)
    code = getattr(orig, "pgcode", None) or getattr(orig, "sqlstate", None)
    if (
        key is not None
        and code == _UNIQUE_VIOLATION
        and _flag_key_held_by_another(db, key, exclude_id)
    ):
        logger.info("Feature flag write refused: key %r already exists", key)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=_flag_key_taken_detail(key)
        ) from None


def _status_text(status: Any) -> Optional[str]:
    """A stored status as the responses spell it: ``active``, lower-cased."""
    status = getattr(status, "value", status)
    return None if status is None else str(status).lower()


def _status_read_only() -> RequestValidationError:
    """The 422 for a sent ``status`` that differs from the flag's (#94).

    The same shape as every other request validation error, through the
    application's handler; nothing in it comes from the request.
    """
    return RequestValidationError(
        [{"type": "read_only", "loc": ("body", "status"), "msg": STATUS_READ_ONLY}]
    )


def _values_refused(refused: FlagValuesRefused) -> RequestValidationError:
    """The 422 for an update whose ``value_type`` or values do not fit (#1497).

    The same shape as every other request validation error: each refusal at
    ``["body", <field>]`` (or below it, ``["body", "split", 2, "weight"]``)
    with its fixed ``type`` and ``msg``, which name the field and never the
    value.
    """
    return RequestValidationError(
        [
            {
                "type": error.type,
                "loc": ("body", *error_place(field)),
                "msg": error.message(),
            }
            for field, error in refused.errors
        ]
    )


def _archived_refusal() -> HTTPException:
    """The 400 for a request that would turn an archived flag on (#631).

    A state refusal answers 400, as elsewhere in the API (409 is for a taken
    key only). The way out is ``POST /feature-flags/{id}/unarchive``.
    """
    return HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST, detail=ARCHIVED_FLAG_DETAIL
    )


#: The documented 400 of every route that can turn a flag on.
_ARCHIVED_400 = {
    status.HTTP_400_BAD_REQUEST: {
        "description": "The flag is archived: unarchive it before turning it on",
    }
}


async def _skip_cache_ignored(skip_cache: bool = False) -> None:
    """Accept the published ``skip_cache`` query parameter, and ignore it.

    The flag routes had an opt-in Redis cache (#100). It is gone (#630): every
    flag read comes from the database, so there is nothing to skip. Nine stable
    operations publish ``skip_cache`` (docs/api/openapi-v1.stable.json), and a
    stable operation does not change shape (docs/api/stability.md), so this
    dependency keeps the parameter with the same name, type and default and
    does nothing with it. Removing the parameter is tracked by #674.
    """
    del skip_cache


# Create router with tag for documentation grouping
router = APIRouter(
    route_class=OffLoopRoute,
    tags=["Feature Flags"],
    responses={
        status.HTTP_401_UNAUTHORIZED: detail_response(
            "Authentication failed",
            "Not authenticated",
        ),
        status.HTTP_403_FORBIDDEN: detail_response(
            "Permission denied",
            "Not enough permissions to access this feature flag",
        ),
        status.HTTP_500_INTERNAL_SERVER_ERROR: server_error_response(
            "Internal server error",
            "Could not update the feature flag (request ID: 3f2b9c1e-5d4a-4e8b-9a61-7c0d2e1f4b8a).",
        ),
    },
)


# The collection answers with and without the trailing slash (#94): without
# the twin, `/feature-flags` was a 307 to `/feature-flags/`, which curl does
# not follow and prints nothing for. Only the slash form is in the OpenAPI
# document. Single-flag URLs (`/{flag_id}/`) keep their 307 -- a `/{flag_id}/`
# twin would capture sibling paths such as `/bulk-toggle/`.
@router.get(
    "/",
    response_model=FeatureFlagListResponse,
    summary="List feature flags",
    response_description="Returns a paginated list of feature flags",
)
@router.get(
    "",
    response_model=FeatureFlagListResponse,
    include_in_schema=False,
)
async def list_feature_flags(
    *,
    db: Session = Depends(deps.get_db),
    # The database's own limit, and no smaller cap: limit=0 stays 200 (#1001).
    skip: int = Query(0, ge=0, le=MAX_OFFSET, json_schema_extra=describe_as_int64),
    limit: int = Query(100, ge=0, le=MAX_OFFSET, json_schema_extra=describe_as_int64),
    # `status` in the URL only: a Python parameter called `status` hid the
    # `fastapi.status` module in this body, so reaching the 403 below raised
    # AttributeError and answered 500.
    status_filter: Optional[str] = Query(
        None, alias="status", description=FLAG_STATUS_FILTER_DESCRIPTION
    ),
    search: Optional[str] = None,
    stale: Optional[bool] = Query(None, description=FLAG_STALE_FILTER_DESCRIPTION),
    # The time the flags are classified at (#1808); tests override it.
    now: datetime = Depends(stale_clock),
    # A sign-in, or an API key with the mcp:read scope (read_scope.py).
    current_user=Depends(get_current_reader),
) -> FeatureFlagListResponse:
    """
    Retrieve feature flags.
    - **skip**: Number of feature flags to skip in pagination
    - **limit**: Maximum number of feature flags to return
    - **status**: Filter by status (`active`, `inactive`, `archived`; any case)
    - **search**: Filter by name or key
    - **stale**: `true` for only the stale flags, `false` for the rest

    Each item says whether the flag looks ready to remove (`stale`) and why
    (`stale_reasons`); `stale_days` and `evaluations_seen` say what that was
    decided with. Listing changes no flag.
    """
    # Check if user has permission to list feature flags
    if not check_permission(current_user, ResourceType.FEATURE_FLAG, Action.LIST):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You don't have permission to list feature flags",
        )

    # After the permission check (#955): a caller who may not list is told
    # nothing about the enum. The member goes to the query, never the text.
    status_member = enum_filter(
        status_filter, FeatureFlagStatus, "status", FLAG_STATUS_SPELLINGS
    )

    # Everyone the LIST check above admitted sees the whole platform.
    #
    # This had a third access model again, different from both the role table
    # and the experiments endpoint: superuser -> all; UPDATE permission
    # (ADMIN, DEVELOPER) -> all; otherwise own rows only. Its comment read
    # "Analyst/Viewer can only see their own", which inverts the role the docs
    # describe -- ANALYST exists to "view all data but not create or modify"
    # so it was the one role guaranteed to be wrong.
    #
    # All four roles carry Action.LIST on feature flags, a deployment is single
    # tenant (founder, 2026-09-21), and tenant isolation belongs to the
    # workspaces module rather than to row ownership. See #83.
    days = settings.STALE_FLAG_DAYS
    if stale is None:
        # The page as before; only its flags are classified.
        flags = crud_feature_flag.get_multi(
            db, skip=skip, limit=limit, status=status_member, search=search
        )
        total = crud_feature_flag.count(db, status=status_member, search=search)
        reasons, evaluations_seen = stale_reasons(db, flags, now=now, days=days)
    else:
        # Every matching flag is classified, so the filter comes before the
        # page: `total` counts the filtered flags, in the list's order.
        matching = crud_feature_flag.get_multi(
            db, skip=0, limit=None, status=status_member, search=search
        )
        reasons, evaluations_seen = stale_reasons(db, matching, now=now, days=days)
        kept = [flag for flag in matching if bool(reasons[flag.id]) is stale]
        total = len(kept)
        flags = kept[skip : skip + limit]

    return FeatureFlagListResponse(
        items=[FeatureFlagListItem.of(flag, reasons[flag.id]) for flag in flags],
        total=total,
        skip=skip,
        limit=limit,
        stale_days=days,
        evaluations_seen=evaluations_seen,
    )


@router.post(
    "/",
    response_model=FeatureFlagRead,
    status_code=status.HTTP_201_CREATED,
    summary="Create feature flag",
    response_description="Returns the created feature flag",
    responses={409: {"description": "A feature flag with this key already exists"}},
)
@router.post(
    "",
    response_model=FeatureFlagRead,
    status_code=status.HTTP_201_CREATED,
    include_in_schema=False,
)
async def create_feature_flag(
    feature_flag_in: FeatureFlagCreate = Body(
        ..., description="Feature flag data to create"
    ),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
    _skip_cache: None = Depends(_skip_cache_ignored),
    _: bool = Depends(deps.can_create_feature_flag),  # Use the permission dependency
) -> FeatureFlagRead:
    """
    Create a new feature flag.

    This endpoint allows users to create a new feature flag. The current user
    is automatically set as the owner of the feature flag.

    The request must include:
    - A unique key for the feature flag
    - A name for the feature flag
    - Optional description
    - Optional targeting rules for specific user segments
    - Optional rollout percentage
    - Optional `value_type` (`boolean` when left out) and, for a `string`,
      `number` or `json` flag, its `on_value` and `off_value`, an optional
      `split` and rules with a `value` of their own

    The flag is created off (INACTIVE) unless the request sends
    `is_active: true`. A field the API does not read answers 422. The read-only
    fields of a flag response (`id`, `owner_id`, `created_at`, `updated_at`,
    `status`) are accepted and ignored, except that a `status` must be the one
    the flag is created with. `targeting_rules` the flag evaluator would not
    apply as written answer 422, with the place and the reason in the message.
    A value that does not fit `value_type` or its limits answers 422 at that
    field, with a message that names the field and never the value: a split's
    at its entry (`["body", "split", 2, "weight"]`), a rule's own value at
    `targeting_rules` with its place in the message.

    Returns:
        FeatureFlagRead: The newly created feature flag

    Raises:
        HTTPException 409: Another flag already has this key
        HTTPException 422: The body is not a valid flag
    """
    # A flag created on, while production requires approval (#2013).
    refuse_turned_on_create(db, feature_flag_in.is_active)

    # Create feature flag service
    feature_flag_service = FeatureFlagService(db)

    # Check if feature flag with the same key already exists
    if _flag_key_held_by_another(db, feature_flag_in.key):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=_flag_key_taken_detail(feature_flag_in.key),
        )

    # Every segment the rules name exists and is active (#440).
    refuse_unusable_segments(db, feature_flag_in.targeting_rules)

    def record(flag: FeatureFlag) -> None:
        # The audit entries, in the create's own transaction (#1042): the
        # service commits the flag and both entries together, or none of them.
        with AuditService.audit_with_change(
            db,
            action=ActionType.FEATURE_FLAG_CREATE,
            entity_type=EntityType.FEATURE_FLAG,
            entity_id=flag.id,
        ):
            created = FeatureFlagRead.model_validate(flag)
            audit = AuditLogService(db)
            audit.log(
                action=AuditAction.CREATE,
                resource_type="feature_flag",
                outcome=AuditOutcome.SUCCESS,
                resource_id=str(created.id),
                actor_id=str(current_user.id) if current_user else None,
                new_value={
                    "key": created.key,
                    "name": created.name,
                    "value_type": created.value_type,
                },
            )
            AuditService.record(
                db,
                actor=current_user,
                action=ActionType.FEATURE_FLAG_CREATE,
                entity_type=EntityType.FEATURE_FLAG,
                entity_id=created.id,
                entity_name=created.name,
                after=audit_created(EntityType.FEATURE_FLAG, flag),
            )

    # Create feature flag
    try:
        # The creator is the owner.  It is set by the service on the stored row,
        # not through the request schema, which has no owner field (and must not:
        # a client could otherwise create a flag in someone else's name).
        feature_flag = feature_flag_service.create_feature_flag(
            flag_data=feature_flag_in, owner_id=current_user.id, record=record
        )
    except FlagStatusReadOnly:
        raise _status_read_only() from None
    except IntegrityError as e:
        # A concurrent create took the key after the pre-check above.
        _raise_if_key_conflict(db, e, feature_flag_in.key, None)
        raise
    except AuditWriteFailed as e:
        raise unexpected_failure(
            e,
            "Feature flag create",
            "Could not create the feature flag",
            db=db,
            logger=logger,
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    # Built outside the ``except ValueError`` above: a ValidationError is a
    # ValueError, and its text would carry stored values into a 400.
    return FeatureFlagRead.model_validate(feature_flag)


@router.get(
    "/{flag_id}",
    response_model=FeatureFlagRead,
    summary="Get feature flag",
    response_description="Returns the feature flag details",
)
async def get_feature_flag(
    flag_id: UUID = Path(..., description="The ID of the feature flag to retrieve"),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
    _skip_cache: None = Depends(_skip_cache_ignored),
) -> FeatureFlagRead:
    """
    Get feature flag by ID.

    Retrieves the detailed information for a specific feature flag.
    Users can only access feature flags they own or have permission to view.

    Returns:
        FeatureFlagRead: The feature flag

    Raises:
        HTTPException 404: If feature flag not found
        HTTPException 403: If user doesn't have access to this feature flag
    """
    # Access is decided on the stored row, before anything is served.
    owner_row = db.query(FeatureFlag.owner_id).filter(FeatureFlag.id == flag_id).first()
    if owner_row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Feature flag not found"
        )
    if not can_act_on_feature_flag(current_user, owner_row.owner_id, Action.READ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not enough permissions to access this feature flag",
        )

    # Create feature flag service
    feature_flag_service = FeatureFlagService(db)

    # Get feature flag
    feature_flag = feature_flag_service.get_feature_flag(flag_id)
    if not feature_flag:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Feature flag not found"
        )

    return feature_flag


def flag_update_record(
    db: Session, flag: FeatureFlag, current_user: Any, reason: Optional[str] = None
) -> Callable[[FeatureFlag], None]:
    """What an update of *flag* records, for ``update_feature_flag(record=...)``.

    Called before the change: the old values are read from *flag* now. The
    returned function writes the two entries of an update, the compliance
    event and ``feature_flag_update``, in the update's own transaction.
    Shared by ``PUT /feature-flags/{id}`` and the routes that change a flag's
    production settings (``flag_environments.py``), so they record the same.
    *reason*, when given, is the ``feature_flag_update`` entry's (an approved
    change names its approval request, #2013).
    """
    flag_id = flag.id
    old_flag_snapshot = {
        "key": flag.key,
        "name": flag.name,
        # The spelling ``FeatureFlagRead`` gives the "after" side, so an
        # update that leaves the status alone records no status change (#2066).
        "status": _status_text(flag.status),
        "rollout_percentage": flag.rollout_percentage,
        "value_type": flag_value_type(flag),
    }
    before_audit = audit_snapshot(EntityType.FEATURE_FLAG, flag)

    def record(updated_row: FeatureFlag) -> None:
        # The audit entries, in the update's own transaction (#1042), read
        # from the row with the change applied.
        with AuditService.audit_with_change(
            db,
            action=ActionType.FEATURE_FLAG_UPDATE,
            entity_type=EntityType.FEATURE_FLAG,
            entity_id=flag_id,
        ):
            updated_flag = FeatureFlagRead.model_validate(updated_row)
            new_flag_snapshot = {
                "key": updated_flag.key,
                "name": updated_flag.name,
                "status": updated_flag.status,
                "rollout_percentage": updated_flag.rollout_percentage,
                "value_type": updated_flag.value_type,
            }
            audit = AuditLogService(db)
            audit.log(
                action=AuditAction.UPDATE,
                resource_type="feature_flag",
                outcome=AuditOutcome.SUCCESS,
                resource_id=str(flag_id),
                actor_id=str(current_user.id) if current_user else None,
                old_value=old_flag_snapshot,
                new_value=new_flag_snapshot,
            )
            old_value, new_value = audit_changes(
                before_audit, audit_snapshot(EntityType.FEATURE_FLAG, updated_row)
            )
            AuditService.record(
                db,
                actor=current_user,
                action=ActionType.FEATURE_FLAG_UPDATE,
                entity_type=EntityType.FEATURE_FLAG,
                entity_id=flag_id,
                entity_name=updated_flag.name,
                before=old_value,
                after=new_value,
                reason=reason,
            )

    return record


@router.put(
    "/{flag_id}",
    response_model=FeatureFlagRead,
    summary="Update feature flag",
    response_description="Returns the updated feature flag",
    responses={
        **_ARCHIVED_400,
        409: {"description": "Another feature flag already has this key"},
    },
)
async def update_feature_flag(
    flag_id: UUID = Path(..., description="The ID of the feature flag to update"),
    feature_flag_in: FeatureFlagUpdate = Body(
        ..., description="Feature flag data to update"
    ),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
    _: User = Depends(deps.require_feature_flag_update),
    _skip_cache: None = Depends(_skip_cache_ignored),
) -> FeatureFlagRead:
    """
    Update a feature flag.

    This endpoint allows users to update an existing feature flag.
    The user must have access to the feature flag (be the owner or have permission).

    Only the fields sent change. They include:
    - Key, name and description
    - `is_active`, which turns the flag on or off. An archived flag sent
      `is_active: false` stays archived; sent `is_active: true` it answers
      400, and nothing is changed: unarchive it first
    - Targeting rules
    - Rollout percentage
    - `on_value` and `off_value`, `split`, which null clears, and the rules'
      own values, for a `string`, `number` or `json` flag

    A field the API does not read answers 422, and so does an explicit null on
    `key`, `name`, `is_active`, `rollout_percentage`, `default_value`,
    `value_type`, `on_value` or `off_value`. The read-only fields of a flag
    response (`id`, `owner_id`, `created_at`, `updated_at`, `status`) are
    accepted and ignored, so a GET body can be sent back unchanged unless its
    `targeting_rules` are ones PUT now refuses (422); omitting the field still
    works. A `status` must equal the flag's, and a `value_type` the flag's type
    (422 `read_only` otherwise). A value is checked against the flag's type,
    and the two values as they will be stored must differ; a boolean flag's
    `on_value: true` and `off_value: false` are accepted and change nothing,
    and so is its `split: null`. A sent `split` and the sent rules' own values
    are checked against the flag's type, as on a create.

    `targeting_rules` the flag evaluator would not apply as written answer 422,
    with the place and the reason in the message. Stored rules and a stored
    split are not re-checked unless they are sent.

    Returns:
        FeatureFlagRead: The updated feature flag

    Raises:
        HTTPException 400: `is_active: true` on an archived flag
        HTTPException 403: If the user doesn't have permission to update this feature flag
        HTTPException 409: Another flag already has the key
        HTTPException 422: The body is not a valid update
    """
    # Create feature flag service
    feature_flag_service = FeatureFlagService(db)

    # Get feature flag. An update that sends a value locks the row until it
    # commits: its values are checked against the stored pair (EMF-5), so the
    # stored pair must be the committed one, and a concurrent update of the
    # same flag waits instead of storing an equal pair (#1514 review R2). A
    # split and rules lock it too: they are counted with the stored split and
    # rules (#2012), which must likewise be the committed ones. The lock is
    # ``FOR NO KEY UPDATE``, the one ``lock_flag`` takes for the environment
    # PUT and a promotion. While an environment requires approval (#2013) it
    # is taken whatever is sent: what is refused is decided on the committed
    # row, and a write this update makes is made under the lock.
    protected = protected_environments(db)
    query = db.query(FeatureFlag).filter(FeatureFlag.id == flag_id)
    if protected or feature_flag_in.model_fields_set & {
        *VALUE_FIELDS,
        *SERVING_FIELDS,
    }:
        query = query.with_for_update(key_share=True)
    flag = query.first()
    if not flag:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Feature flag not found"
        )

    # Check access permission
    if not can_act_on_feature_flag(current_user, flag.owner_id, Action.UPDATE):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not enough permissions to update this feature flag",
        )
    # Refused while an environment requires approval (#2013).
    refuse_stable_update(
        protected, flag, feature_flag_in.model_dump(exclude_unset=True)
    )

    # If key is being updated, check if it conflicts with another feature flag
    # A direct query on the key: scanning a page of flags missed every flag
    # past the first 100, and the unique index then refused the commit (a 500).
    if (
        feature_flag_in.key
        and feature_flag_in.key != flag.key
        and _flag_key_held_by_another(db, feature_flag_in.key, flag_id)
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=_flag_key_taken_detail(feature_flag_in.key),
        )

    # Capture pre-update state for audit trail
    record = flag_update_record(db, flag, current_user)

    # Every segment the rules name exists and is active (#440).
    if "targeting_rules" in feature_flag_in.model_fields_set:
        refuse_unusable_segments(db, feature_flag_in.targeting_rules)

    # Update feature flag
    try:
        updated_row = feature_flag_service.update_feature_flag(
            flag, feature_flag_in, record=record
        )
    except FlagStatusReadOnly:
        raise _status_read_only() from None
    except FlagValuesRefused as refused:
        raise _values_refused(refused) from None
    except ArchivedFlagError:
        raise _archived_refusal() from None
    except IntegrityError as e:
        # A concurrent write took the key after the check above.
        _raise_if_key_conflict(db, e, feature_flag_in.key, flag_id)
        raise
    except AuditWriteFailed as e:
        raise unexpected_failure(
            e,
            "Feature flag update",
            "Could not update the feature flag",
            db=db,
            logger=logger,
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    # Built outside the ``except ValueError`` above (see create).
    return FeatureFlagRead.model_validate(updated_row)


@router.delete(
    "/{flag_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete feature flag",
    response_description="No content, feature flag successfully deleted",
    responses={
        status.HTTP_204_NO_CONTENT: {
            "description": "Feature flag successfully deleted",
        },
        # No example: the 403 names the roles that may delete, and that list
        # depends on the account (custom roles and grants).
        status.HTTP_403_FORBIDDEN: {
            "description": "Not enough permissions to delete this feature flag"
        },
        status.HTTP_404_NOT_FOUND: detail_response(
            "Feature flag not found",
            "Feature flag not found",
        ),
        status.HTTP_409_CONFLICT: {
            "description": (
                "Other flags require this flag (`code`: `flag_is_prerequisite`); "
                "nothing was deleted"
            )
        },
    },
)
async def delete_feature_flag(
    flag_id: UUID = Path(..., description="The ID of the feature flag to delete"),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
    _: User = Depends(deps.require_feature_flag_delete),
    _skip_cache: None = Depends(_skip_cache_ignored),
) -> None:
    """
    Delete a feature flag.

    This endpoint deletes an existing feature flag. Access is by permission,
    not ownership: ADMIN and DEVELOPER may delete any flag, and in the full
    profile so may anyone whose custom role or direct grant gives
    feature_flag (delete); anyone else gets 403.

    Deleting a feature flag has the following effects:
    - The feature flag and its related data are permanently removed, except
      its events: those are kept, with `feature_flag_id` set to null
    - An audit record of the deletion is written with it: if the record cannot
      be written, nothing is deleted and the request answers 500

    A flag that other flags require (their prerequisites) is not deleted: the
    request answers 409 with `code` `flag_is_prerequisite`, a `message`, and
    `feature_flags`, each `{id, key, name, environments}` (the environments
    it is on in). Remove it from their prerequisites first. Archiving it is
    allowed, and keeps those flags off.

    **Note**: This operation cannot be undone. For active feature flags, consider
    changing the status to 'archived' instead.

    Returns:
        None: No content, feature flag was successfully deleted

    Raises:
        HTTPException 403: If the user doesn't have permission to delete this feature flag
        HTTPException 404: If the feature flag doesn't exist
        HTTPException 409: Other flags require this flag; nothing was deleted
        HTTPException 500: The audit record could not be written; nothing was deleted
    """
    # Get feature flag
    flag = db.query(FeatureFlag).filter(FeatureFlag.id == flag_id).first()
    if not flag:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Feature flag not found"
        )

    # Access is by role, not ownership (D11)
    if not can_act_on_feature_flag(current_user, flag.owner_id, Action.DELETE):
        roles = " or ".join(
            role.value.capitalize() for role in feature_flag_roles_for(Action.DELETE)
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Deleting a feature flag needs the {roles} role",
        )
    # Refused while any environment requires approval (#2013).
    refuse_flag_level_change(db)

    # A flag other flags require is not deleted (#2014). The database refuses
    # it too (ON DELETE RESTRICT), for a requirement stored after this read.
    required = flag_is_prerequisite(db, flag.id)
    if required is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=required)

    # Capture flag info before deletion for audit trail
    deleted_flag_snapshot = {
        "key": flag.key,
        "name": flag.name,
        "status": str(flag.status),
    }
    deleted_flag_id = str(flag.id)
    deleted_audit = audit_identity(audit_snapshot(EntityType.FEATURE_FLAG, flag))
    # The staging and development settings the delete takes with it (#2011).
    side_rows = audit_side_rows(db, flag_id)
    if side_rows:
        deleted_audit["environments"] = side_rows
    deleted_flag_name = flag.name

    # Create feature flag service
    feature_flag_service = FeatureFlagService(db)

    def record(_deleted: FeatureFlag) -> None:
        # The audit entries, in the delete's own transaction (#1042), from
        # the snapshots taken above.
        with AuditService.audit_with_change(
            db,
            action=ActionType.FEATURE_FLAG_DELETE,
            entity_type=EntityType.FEATURE_FLAG,
            entity_id=flag_id,
        ):
            audit = AuditLogService(db)
            audit.log(
                action=AuditAction.DELETE,
                resource_type="feature_flag",
                outcome=AuditOutcome.SUCCESS,
                resource_id=deleted_flag_id,
                actor_id=str(current_user.id) if current_user else None,
                old_value=deleted_flag_snapshot,
            )
            AuditService.record(
                db,
                actor=current_user,
                action=ActionType.FEATURE_FLAG_DELETE,
                entity_type=EntityType.FEATURE_FLAG,
                entity_id=flag_id,
                entity_name=deleted_flag_name,
                before=deleted_audit,
            )

    # Delete feature flag
    try:
        feature_flag_service.delete_feature_flag(flag, record=record)
    except AuditWriteFailed as e:
        raise unexpected_failure(
            e,
            "Feature flag delete",
            "Could not delete the feature flag",
            db=db,
            logger=logger,
        )
    except IntegrityError as e:
        if not is_prerequisite_violation(e):
            raise
        # Required since the read above: rolled back, nothing deleted.
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=flag_is_prerequisite(db, flag_id, refused=True),
        ) from None

    # Return 204 No Content
    return Response(status_code=status.HTTP_204_NO_CONTENT)


CONTEXT_QUERY_DESCRIPTION = (
    "Optional targeting context as a URL-encoded JSON object, e.g. "
    '`{"country":"US","os_version":"17.4.0","employee":true}`. Nested objects are '
    "flattened to dotted keys (`app.version`) and top-level keys also answer "
    "`user.<key>`, `device.<key>` and `app.<key>` rule attributes."
)


def _parse_context_param(context: Optional[str]) -> Optional[Dict[str, Any]]:
    """Decode the ``context`` query parameter; 422 when it is not a JSON object."""
    if context is None or context == "":
        return None
    try:
        parsed = json.loads(context)
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Query parameter 'context' must be a URL-encoded JSON object",
        )
    except RecursionError:
        # Nested too deeply for the parser itself: far past the depth limit.
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=CONTEXT_TOO_DEEP,
        )
    if not isinstance(parsed, dict):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Query parameter 'context' must be a JSON object",
        )
    return parsed


#: Longest user id an evaluation accepts: raw_metrics.user_id is String(255).
USER_ID_MAX_LENGTH = 255


class FlagEvaluationRequest(BaseModel):
    """Body for ``POST /feature-flags/evaluate/{flag_key}``."""

    user_id: Annotated[
        str,
        Field(
            min_length=1,
            max_length=USER_ID_MAX_LENGTH,
            description="ID of the user to evaluate the flag for",
        ),
        storable_text_param("user_id"),
    ]
    context: Optional[Dict[str, Any]] = Field(
        None, description="Targeting context (user/device/app attributes)"
    )

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "user_id": "device-42",
                "context": {
                    "os": "iOS",
                    "os_version": "17.4.0",
                    "region": "US",
                    "tier": "premium",
                },
            }
        }
    )


def evaluation_answer(
    flag_key: str, db_flag: Any, evaluation: Dict[str, Any], user_id: str
) -> Dict[str, Any]:
    """The body the evaluate endpoints send *user_id* for *evaluation* of
    *db_flag* for them.

    Pure: no database, no metric. ``backend/scripts/generate_value_vectors.py``
    builds the served half of ``tests/sdk-contract/value-vectors.json`` with it,
    so the bodies the SDKs' typed getters are tested against are this
    function's (#1810).
    """
    answer: Dict[str, Any] = {"key": flag_key, "enabled": evaluation["enabled"]}
    servable, value = serve(db_flag, evaluation, user_id)
    if servable:
        answer["value"] = value
    answer["value_type"] = flag_value_type(db_flag)
    answer["config"] = None
    answer["reason"] = evaluation["reason"]
    return answer


def _evaluate_flag_by_key(
    db: Session,
    flag_key: str,
    user_id: str,
    context: Optional[Dict[str, Any]],
    environment: str,
) -> Dict[str, Any]:
    """Shared body of the GET and POST evaluate endpoints.

    *environment* is the presented key's (#2011). Production is the flag row
    itself. Staging and development answer with what they serve for the flag
    (``served_flag``, one more query; off when nothing configures it there),
    and record no metric: safety monitoring measures production only.

    A flag that exists but is not ACTIVE (disabled with the kill switch,
    archived, ...) evaluates to ``enabled: false`` with ``reason: "inactive"``
    rather than 404: the client should treat it as "off", not as an error.
    Only an unknown key is a 404.

    ``value`` is what the flag serves this user (#1497), by
    ``flag_values.serve``: its ``off_value`` unless ``enabled``, so every way a
    flag is off -- inactive, archived, no match, outside the percentage,
    ``reason: "error"`` -- serves the off value; a boolean flag's ``value`` is
    ``enabled``. When ``enabled`` it is the matched rule's own value or the
    value of the flag's split, where one is set (#2012), and otherwise the
    flag's ``on_value``. A stored value outside
    the value rules is answered with no ``value`` key. ``config`` is always
    ``None``: the value travels in ``value``, never in ``config``.
    """
    db_flag = db.query(FeatureFlag).filter(FeatureFlag.key == flag_key).first()
    if not db_flag:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Feature flag with key '{flag_key}' not found",
        )

    feature_flag_service = FeatureFlagService(db)
    if environment != PRODUCTION:
        served = served_flag(db, db_flag, environment)
        evaluation = feature_flag_service.evaluate_flag_detailed(
            served, user_id, context, record_metrics=False
        )
        return evaluation_answer(flag_key, served, evaluation, user_id)
    evaluation = feature_flag_service.evaluate_flag_detailed(db_flag, user_id, context)
    record_flag_evaluation(flag_key, "enabled" if evaluation["enabled"] else "disabled")
    return evaluation_answer(flag_key, db_flag, evaluation, user_id)


# The two evaluate routes take an API key, not a sign-in token: their 401 is
# the missing-key answer, not the router's.
EVALUATE_RESPONSES = {
    status.HTTP_401_UNAUTHORIZED: detail_response(
        "Authentication failed", "API key missing"
    ),
}


@router.get(
    "/evaluate/{flag_key}",
    response_model=Dict[str, Any],
    summary="Evaluate feature flag for a user",
    response_description="Returns the feature flag evaluation result",
    responses=EVALUATE_RESPONSES,
)
async def evaluate_feature_flag(
    http_request: Request,
    flag_key: Annotated[
        str,
        Path(description="The key of the feature flag to evaluate"),
        storable_text_param("flag_key"),
    ],
    user_id: Annotated[
        str,
        Query(
            min_length=1,
            max_length=USER_ID_MAX_LENGTH,
            description="ID of the user to evaluate the flag for",
        ),
        storable_text_param("user_id"),
    ],
    context: Optional[str] = Query(None, description=CONTEXT_QUERY_DESCRIPTION),
    db: Session = Depends(deps.get_db),
    api_key_info: Dict[str, Any] = Depends(deps.get_api_key),
) -> Dict[str, Any]:
    """
    Evaluate a feature flag for a specific user.

    This endpoint evaluates whether a feature flag is enabled for a specific user
    based on the flag's status, targeting rules, and rollout percentage. Pass the
    user's attributes as ``context=<url-encoded JSON object>`` so targeting rules
    (dashboard or native shape) can be matched.

    This endpoint is intended to be called by client applications to determine
    if a feature should be enabled for a specific user.

    **Authentication**: Requires a valid API key in the X-API-Key header.

    Returns:
        ``{"key", "enabled", "value", "value_type", "config", "reason"}``
        where ``reason`` is one of ``targeting_rule`` (a rule matched and its
        rollout % decided), ``rollout`` (the global rollout % decided),
        ``inactive`` (the flag exists but is not ACTIVE: ``enabled`` is false),
        ``prerequisite`` (the flag is on, but a flag it requires does not give
        this user what it requires: ``enabled`` is false) or ``error``.
        ``value`` is the flag's ``on_value`` when ``enabled`` is
        true and its ``off_value`` otherwise (for a boolean flag, ``value``
        equals ``enabled``); ``value_type`` is the flag's type. ``config`` is
        always null.

    Raises:
        HTTPException 401: If the API key is invalid
        HTTPException 404: If no feature flag has this key. A flag that exists
            but is not ACTIVE is not a 404: it answers 200 with ``enabled: false``
            and ``reason: "inactive"``.
        HTTPException 422: If ``context`` is not valid JSON object
    """
    # Read here, after the key dependency has run; the worker gets the name.
    environment = presented_environment(http_request)
    # Closes ``db`` before it returns: the evaluation runs in a worker thread
    # on the same session, closed again when the work is done.
    db.close()
    return await run_in_threadpool(
        _evaluate_get_in_worker, flag_key, user_id, context, environment, db
    )


def _evaluate_get_in_worker(
    flag_key: str,
    user_id: str,
    context: Optional[str],
    environment: str,
    db: Session,
) -> Dict[str, Any]:
    """:func:`evaluate_get_one` on *db*, in a worker thread; closes *db*."""
    try:
        return evaluate_get_one(flag_key, user_id, context, environment, db)
    finally:
        db.close()


def evaluate_get_one(
    flag_key: str,
    user_id: str,
    context: Optional[str],
    environment: str,
    db: Session,
) -> Dict[str, Any]:
    """``GET /api/v1/feature-flags/evaluate/{flag_key}``'s answer for
    *user_id* in *environment*, with *context* as the query parameter was
    sent, worked out on *db*, which is left open.

    Synchronous: it reads and writes through *db* as it goes, so call it from
    a worker thread, never from a coroutine on the event loop. Raises the
    route's ``HTTPException`` for every refusal, with the route's status codes
    and texts.
    """
    # The limits of backend.app.core.context_limits, outside the evaluation:
    # its answer is the 422, and nothing about the request is recorded.
    check_context_text(context)
    parsed_context = _parse_context_param(context)
    check_context(parsed_context)
    return _evaluate_flag_by_key(db, flag_key, user_id, parsed_context, environment)


@router.post(
    "/evaluate/{flag_key}",
    response_model=Dict[str, Any],
    summary="Evaluate feature flag for a user (with context body)",
    response_description="Returns the feature flag evaluation result",
    responses=EVALUATE_RESPONSES,
)
async def evaluate_feature_flag_post(
    http_request: Request,
    flag_key: Annotated[
        str,
        Path(description="The key of the feature flag to evaluate"),
        storable_text_param("flag_key"),
    ],
    request: FlagEvaluationRequest = Body(
        ..., description="User id and targeting context"
    ),
    db: Session = Depends(deps.get_db),
    api_key_info: Dict[str, Any] = Depends(deps.get_api_key),
) -> Dict[str, Any]:
    """
    Evaluate a feature flag for a specific user, sending the targeting context
    in the request body instead of the query string.

    Body: ``{"user_id": "...", "context": {...}}``. Returns the same
    ``{"key", "enabled", "value", "value_type", "config", "reason"}`` payload
    as the GET variant, with the same ``reason`` values, ``prerequisite``
    included: ``value`` is the flag's ``on_value`` when ``enabled``
    is true and its ``off_value`` otherwise (for a boolean flag, ``value``
    equals ``enabled``); ``value_type`` is the flag's type. ``config`` is
    always null.

    **Authentication**: Requires a valid API key in the X-API-Key header.

    Raises:
        HTTPException 401: If the API key is invalid
        HTTPException 404: If no feature flag has this key. A flag that exists
            but is not ACTIVE is not a 404: it answers 200 with ``enabled: false``
            and ``reason: "inactive"``.
        HTTPException 422: If the body is invalid
    """
    # Read here, after the key dependency has run; the worker gets the name.
    environment = presented_environment(http_request)
    # Closes ``db`` before it returns: the evaluation runs in a worker thread
    # on the same session, closed again when the work is done.
    db.close()
    return await run_in_threadpool(
        _evaluate_post_in_worker, flag_key, request, environment, db
    )


def _evaluate_post_in_worker(
    flag_key: str, request: FlagEvaluationRequest, environment: str, db: Session
) -> Dict[str, Any]:
    """:func:`evaluate_post_one` on *db*, in a worker thread; closes *db*."""
    try:
        return evaluate_post_one(flag_key, request, environment, db)
    finally:
        db.close()


def evaluate_post_one(
    flag_key: str, request: FlagEvaluationRequest, environment: str, db: Session
) -> Dict[str, Any]:
    """``POST /api/v1/feature-flags/evaluate/{flag_key}``'s answer for
    *request* in *environment*, worked out on *db*, which is left open.

    Synchronous: it reads and writes through *db* as it goes, so call it from
    a worker thread, never from a coroutine on the event loop. Raises the
    route's ``HTTPException`` for every refusal, with the route's status codes
    and texts.
    """
    # The limits of backend.app.core.context_limits, outside the evaluation.
    check_context(request.context)
    return _evaluate_flag_by_key(
        db, flag_key, request.user_id, request.context, environment
    )


@router.get(
    # ``:path``: the id is everything after ``/user/``, slashes included, so an
    # id holding "/" (sent as ``%2F``, which the server decodes before routing)
    # is answered as assign and evaluate answer it. ``min_length=1`` refuses
    # the empty id the converter would otherwise take.
    "/user/{user_id:path}",
    response_model=Dict[str, bool],
    summary="Get all feature flags for a user",
    response_description="Returns all feature flags evaluated for a user",
)
async def get_user_flags(
    http_request: Request,
    user_id: Annotated[
        str,
        Path(
            min_length=1,
            max_length=USER_ID_MAX_LENGTH,
            description="ID of the user to get flags for",
        ),
        storable_text_param("user_id"),
    ],
    context: Optional[str] = Query(None, description=CONTEXT_QUERY_DESCRIPTION),
    db: Session = Depends(deps.get_db),
    api_key_info: Dict[str, Any] = Depends(deps.get_api_key),
) -> Dict[str, bool]:
    """
    Get all active feature flags for a specific user.

    This endpoint evaluates all active feature flags for a specific user
    and returns a dictionary mapping flag keys to boolean values indicating
    whether each flag is enabled for the user. Pass the user's attributes as
    ``context=<url-encoded JSON object>`` so targeting rules can be matched.

    This endpoint is intended to be called by client applications to initialize
    feature flags for a user session.

    **Authentication**: Requires a valid API key in the X-API-Key header.

    A flag that requires other flags (its prerequisites) is true only when
    each of them gives this user what it requires, in the key's environment;
    otherwise it is false, as for ``reason: "prerequisite"`` on the evaluate
    routes.

    Returns:
        Dict[str, bool]: Dictionary mapping flag keys to boolean values

    Raises:
        HTTPException 401: If the API key is invalid
        HTTPException 422: If ``context`` is not a valid JSON object
    """
    # Read here, after the key dependency has run; the worker gets the name.
    environment = presented_environment(http_request)
    # Closes ``db`` before it returns: the evaluations run in a worker thread
    # on the same session, closed again when the work is done.
    db.close()
    return await run_in_threadpool(
        _user_flags_in_worker, user_id, context, environment, db
    )


def _user_flags_in_worker(
    user_id: str, context: Optional[str], environment: str, db: Session
) -> Dict[str, bool]:
    """:func:`user_flags_one` on *db*, in a worker thread; closes *db*."""
    try:
        return user_flags_one(user_id, context, environment, db)
    finally:
        db.close()


def user_flags_one(
    user_id: str, context: Optional[str], environment: str, db: Session
) -> Dict[str, bool]:
    """``GET /api/v1/feature-flags/user/{user_id}``'s answer for *user_id* in
    *environment*, with *context* as the query parameter was sent, worked out
    on *db*, which is left open.

    Synchronous: it reads and writes through *db* as it goes, so call it from
    a worker thread, never from a coroutine on the event loop. Raises the
    route's ``HTTPException`` for every refusal, with the route's status codes
    and texts.
    """
    # The limits of backend.app.core.context_limits, outside the evaluation.
    check_context_text(context)
    parsed_context = _parse_context_param(context)
    check_context(parsed_context)

    # Create feature flag service
    feature_flag_service = FeatureFlagService(db)

    # Get all flags for user
    flags = feature_flag_service.get_user_flags(user_id, parsed_context, environment)

    return flags


# The six status routes below come after both evaluate routes on purpose: the
# router takes the first route that matches, so POST /{flag_id}/activate
# registered first took POST /evaluate/activate, the evaluation of a flag keyed
# "activate" (#2413). backend/tests/smoke/test_relay_path_inventory.py fails if
# one of them is placed above the evaluate routes.
@router.post(
    "/{flag_id}/activate",
    response_model=FeatureFlagRead,
    summary="Activate feature flag",
    response_description="Returns the activated feature flag",
    responses=_ARCHIVED_400,
)
async def activate_feature_flag(
    flag_id: UUID = Path(..., description="The ID of the feature flag to activate"),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
    _: User = Depends(deps.require_feature_flag_update),
    _skip_cache: None = Depends(_skip_cache_ignored),
) -> FeatureFlagRead:
    """
    Activate a feature flag.

    This endpoint activates a feature flag, changing its status to ACTIVE.
    Activating a feature flag makes it available for use in applications.
    An archived flag is refused with 400 and left archived: unarchive it
    first (`POST /feature-flags/{id}/unarchive`).

    Returns:
        FeatureFlagRead: The feature flag, now ACTIVE

    Raises:
        HTTPException 400: The flag is archived
        HTTPException 403: If the user doesn't have permission to activate this feature flag
    """
    # Get feature flag
    flag = db.query(FeatureFlag).filter(FeatureFlag.id == flag_id).first()
    if not flag:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Feature flag not found"
        )

    # Check access permission
    if not can_act_on_feature_flag(current_user, flag.owner_id, Action.UPDATE):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not enough permissions to activate this feature flag",
        )
    # Refused while production requires approval, whatever the status (#2013).
    refuse_status_change(db, flag.id)

    try:
        new_status = transition(flag.status, FlagVerb.ON)
    except ArchivedFlagError:
        raise _archived_refusal() from None

    # Check if feature flag is already active
    if flag_status_name(flag.status) == new_status.value:
        return FeatureFlagRead.model_validate(flag)

    before_audit = audit_snapshot(EntityType.FEATURE_FLAG, flag)

    # Create feature flag service
    feature_flag_service = FeatureFlagService(db)

    def record(changed: FeatureFlag) -> None:
        # The entry, in the change's own transaction (#1042).
        with AuditService.audit_with_change(
            db,
            action=ActionType.FEATURE_FLAG_ACTIVATE,
            entity_type=EntityType.FEATURE_FLAG,
            entity_id=flag_id,
        ):
            old_value, new_value = audit_changes(
                before_audit, audit_snapshot(EntityType.FEATURE_FLAG, changed)
            )
            AuditService.record(
                db,
                actor=current_user,
                action=ActionType.FEATURE_FLAG_ACTIVATE,
                entity_type=EntityType.FEATURE_FLAG,
                entity_id=flag_id,
                entity_name=before_audit["name"],
                before=old_value,
                after=new_value,
            )

    # Activate feature flag
    try:
        return feature_flag_service.activate_feature_flag(flag, record=record)
    except AuditWriteFailed as e:
        raise unexpected_failure(
            e,
            "Feature flag activate",
            "Could not activate the feature flag",
            db=db,
            logger=logger,
        )


@router.post(
    "/{flag_id}/deactivate",
    response_model=FeatureFlagRead,
    summary="Deactivate feature flag",
    response_description="Returns the deactivated feature flag",
)
async def deactivate_feature_flag(
    flag_id: UUID = Path(..., description="The ID of the feature flag to deactivate"),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
    _: User = Depends(deps.require_feature_flag_update),
    _skip_cache: None = Depends(_skip_cache_ignored),
) -> FeatureFlagRead:
    """
    Deactivate a feature flag.

    This endpoint deactivates a feature flag, changing its status to INACTIVE.
    Deactivating a feature flag makes it unavailable for use in applications.
    An archived flag is already off: it answers 200 and stays archived.

    Returns:
        FeatureFlagRead: The feature flag, now INACTIVE (or still ARCHIVED)

    Raises:
        HTTPException 403: If the user doesn't have permission to deactivate this feature flag
    """
    # Get feature flag
    flag = db.query(FeatureFlag).filter(FeatureFlag.id == flag_id).first()
    if not flag:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Feature flag not found"
        )

    # Check access permission
    if not can_act_on_feature_flag(current_user, flag.owner_id, Action.UPDATE):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not enough permissions to deactivate this feature flag",
        )
    # Refused while production requires approval, whatever the status (#2013).
    refuse_status_change(db, flag.id)

    # Already inactive, or archived (which stays archived): nothing to change.
    if flag_status_name(flag.status) == transition(flag.status, FlagVerb.OFF).value:
        return FeatureFlagRead.model_validate(flag)

    before_audit = audit_snapshot(EntityType.FEATURE_FLAG, flag)

    # Create feature flag service
    feature_flag_service = FeatureFlagService(db)

    def record(changed: FeatureFlag) -> None:
        # The entry, in the change's own transaction (#1042).
        with AuditService.audit_with_change(
            db,
            action=ActionType.FEATURE_FLAG_DEACTIVATE,
            entity_type=EntityType.FEATURE_FLAG,
            entity_id=flag_id,
        ):
            old_value, new_value = audit_changes(
                before_audit, audit_snapshot(EntityType.FEATURE_FLAG, changed)
            )
            AuditService.record(
                db,
                actor=current_user,
                action=ActionType.FEATURE_FLAG_DEACTIVATE,
                entity_type=EntityType.FEATURE_FLAG,
                entity_id=flag_id,
                entity_name=before_audit["name"],
                before=old_value,
                after=new_value,
            )

    # Deactivate feature flag
    try:
        return feature_flag_service.deactivate_feature_flag(flag, record=record)
    except AuditWriteFailed as e:
        raise unexpected_failure(
            e,
            "Feature flag deactivate",
            "Could not deactivate the feature flag",
            db=db,
            logger=logger,
        )


@router.post(
    "/{flag_id}/unarchive",
    response_model=FeatureFlagRead,
    summary="Unarchive feature flag (beta)",
    response_description="Returns the feature flag, now INACTIVE",
    openapi_extra={"x-stability": "beta"},
)
async def unarchive_feature_flag(
    flag_id: UUID = Path(..., description="The ID of the feature flag to unarchive"),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
    _: User = Depends(deps.require_feature_flag_update),
) -> FeatureFlagRead:
    """
    Unarchive a feature flag (beta).

    An archived flag is retired: it is never served, and every request that
    would turn it on answers 400. This is the way back. The flag becomes
    INACTIVE, never ACTIVE, so turning it on is a separate, deliberate step.

    A flag that is not archived is returned unchanged.

    **Permissions**: ADMIN and DEVELOPER may unarchive any flag, and in the full
    profile so may anyone whose custom role or direct grant gives
    feature_flag (update); anyone else gets 403.

    Returns:
        FeatureFlagRead: The feature flag

    Raises:
        HTTPException 403: If the user doesn't have permission to change this feature flag
        HTTPException 404: If the feature flag doesn't exist
    """
    flag = db.query(FeatureFlag).filter(FeatureFlag.id == flag_id).first()
    if not flag:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Feature flag not found"
        )

    if not can_act_on_feature_flag(current_user, flag.owner_id, Action.UPDATE):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not enough permissions to unarchive this feature flag",
        )

    old_status = flag_status_name(flag.status)
    new_status = transition(old_status, FlagVerb.UNARCHIVE).value
    if new_status == old_status:
        return FeatureFlagRead.model_validate(flag)

    # The change and its entry are committed together, or neither (#1042).
    try:
        flag.status = new_status
        with AuditService.audit_with_change(
            db,
            action=ActionType.FEATURE_FLAG_UPDATE,
            entity_type=EntityType.FEATURE_FLAG,
            entity_id=flag.id,
        ):
            AuditService.record(
                db,
                actor=current_user,
                action=ActionType.FEATURE_FLAG_UPDATE,
                entity_type=EntityType.FEATURE_FLAG,
                entity_id=flag.id,
                entity_name=flag.name,
                before=_as_audit_text(old_status),
                after=_as_audit_text(new_status),
                reason="unarchive",
            )
        db.commit()
        db.refresh(flag)
    except Exception as e:
        raise unexpected_failure(
            e,
            "Feature flag unarchive",
            "Could not unarchive the feature flag",
            db=db,
            logger=logger,
        )

    return FeatureFlagRead.model_validate(flag)


@router.post(
    "/{flag_id}/toggle",
    response_model=ToggleResponse,
    summary="Toggle feature flag",
    response_description="Returns the toggled feature flag with audit log ID",
    responses=_ARCHIVED_400,
)
async def toggle_feature_flag(
    flag_id: UUID = Path(..., description="The ID of the feature flag to toggle"),
    toggle_request: ToggleRequest = Body(
        ..., description="Toggle request with optional reason"
    ),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
    _: User = Depends(deps.require_feature_flag_update),
    _skip_cache: None = Depends(_skip_cache_ignored),
) -> ToggleResponse:
    """
    Toggle a feature flag between enabled and disabled states.

    This endpoint provides a unified way to toggle feature flags, automatically
    determining whether to activate or deactivate based on the current status.

    The toggle operation includes:
    - Status change (ACTIVE ↔ INACTIVE). An archived flag would be turned on,
      so it answers 400 and stays archived: unarchive it first
    - One audit entry with user information and optional reason, saved with
      the change: if the entry cannot be written, nothing is changed and the
      request answers 500
    - Response with new status and audit log ID

    **Authentication**: Requires valid user authentication.
    **Permissions**: ADMIN and DEVELOPER may toggle any flag, and in the full
    profile so may anyone whose custom role or direct grant gives
    feature_flag (update); anyone else gets 403.

    Returns:
        ToggleResponse: Updated feature flag details with audit log ID

    Raises:
        HTTPException 400: The flag is archived
        HTTPException 403: If user doesn't have permission to toggle this feature flag
        HTTPException 404: If feature flag doesn't exist
        HTTPException 500: If toggle operation fails
    """
    # Get feature flag
    flag = db.query(FeatureFlag).filter(FeatureFlag.id == flag_id).first()
    if not flag:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Feature flag not found"
        )

    # Check access permission
    if not can_act_on_feature_flag(current_user, flag.owner_id, Action.UPDATE):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not enough permissions to toggle this feature flag",
        )
    # Refused while production requires approval, whatever the status (#2013).
    refuse_status_change(db, flag.id)

    # Determine new status based on current status. The column loads as
    # FeatureFlagStatus; a writer may have left a plain string. Normalise to
    # the string so the comparison and the audit row agree. Refused before
    # the try below, whose handler would turn the refusal into a 500.
    old_status = flag_status_name(flag.status)
    if old_status == FeatureFlagStatus.ACTIVE.value:
        verb, action_type = FlagVerb.OFF, ActionType.TOGGLE_DISABLE
    else:
        verb, action_type = FlagVerb.ON, ActionType.TOGGLE_ENABLE
    try:
        new_status = transition(old_status, verb).value
    except ArchivedFlagError:
        raise _archived_refusal() from None

    try:
        # Update feature flag status, and write its entry in the same
        # transaction: both are committed, or neither (#1042).
        flag.status = new_status
        with AuditService.audit_with_change(
            db,
            action=action_type,
            entity_type=EntityType.FEATURE_FLAG,
            entity_id=flag.id,
        ):
            audit_log_id = AuditService.record(
                db,
                actor=current_user,
                action=action_type,
                entity_type=EntityType.FEATURE_FLAG,
                entity_id=flag.id,
                entity_name=flag.name,
                before=_as_audit_text(old_status),
                after=_as_audit_text(new_status),
                reason=toggle_request.reason,
            ).id
        db.commit()
        db.refresh(flag)

        return ToggleResponse(
            id=flag.id,
            name=flag.name,
            key=flag.key,
            status=new_status,
            updated_at=flag.updated_at,
            audit_log_id=audit_log_id,
        )

    except Exception as e:
        raise unexpected_failure(
            e,
            "Feature flag toggle",
            "Could not toggle the feature flag",
            db=db,
            logger=logger,
        )


@router.post(
    "/{flag_id}/enable",
    response_model=ToggleResponse,
    summary="Enable feature flag",
    response_description="Returns the enabled feature flag with audit log ID",
    responses=_ARCHIVED_400,
)
async def enable_feature_flag(
    flag_id: UUID = Path(..., description="The ID of the feature flag to enable"),
    toggle_request: ToggleRequest = Body(
        ..., description="Enable request with optional reason"
    ),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
    _: User = Depends(deps.require_feature_flag_update),
    _skip_cache: None = Depends(_skip_cache_ignored),
) -> ToggleResponse:
    """
    Enable a feature flag (set to ACTIVE status).

    This endpoint explicitly enables a feature flag. An archived flag answers
    400 and stays archived: unarchive it first.
    Writes one audit entry with user information and optional reason, also
    when the flag already has that status. The entry is saved with the change:
    if it cannot be written, nothing is changed and the request answers 500.

    **Authentication**: Requires valid user authentication.
    **Permissions**: Needs the feature_flag (update) permission, which ADMIN
    and DEVELOPER hold; in the full profile a custom role or direct grant can
    add it, and a superuser always has it. Anyone else gets 403.

    Returns:
        ToggleResponse: Updated feature flag details with audit log ID

    Raises:
        HTTPException 400: The flag is archived
        HTTPException 403: If user doesn't have permission to enable this feature flag
        HTTPException 404: If feature flag doesn't exist
        HTTPException 500: If enable operation fails
    """
    # Get feature flag
    flag = db.query(FeatureFlag).filter(FeatureFlag.id == flag_id).first()
    if not flag:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Feature flag not found"
        )

    # Check access permission
    if not can_act_on_feature_flag(current_user, flag.owner_id, Action.UPDATE):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not enough permissions to enable this feature flag",
        )
    # Refused while production requires approval, whatever the status (#2013).
    refuse_status_change(db, flag.id)

    # Refused before the try below, whose handler would make it a 500.
    old_status = flag.status
    try:
        new_status = transition(old_status, FlagVerb.ON).value
    except ArchivedFlagError:
        raise _archived_refusal() from None

    try:
        # Update feature flag status, and write its entry in the same
        # transaction: both are committed, or neither (#1042).
        flag.status = new_status
        with AuditService.audit_with_change(
            db,
            action=ActionType.TOGGLE_ENABLE,
            entity_type=EntityType.FEATURE_FLAG,
            entity_id=flag.id,
        ):
            audit_log_id = AuditService.record(
                db,
                actor=current_user,
                action=ActionType.TOGGLE_ENABLE,
                entity_type=EntityType.FEATURE_FLAG,
                entity_id=flag.id,
                entity_name=flag.name,
                before=_as_audit_text(old_status),
                after=_as_audit_text(new_status),
                reason=toggle_request.reason,
            ).id
        db.commit()
        db.refresh(flag)

        return ToggleResponse(
            id=flag.id,
            name=flag.name,
            key=flag.key,
            status=new_status,
            updated_at=flag.updated_at,
            audit_log_id=audit_log_id,
        )

    except Exception as e:
        raise unexpected_failure(
            e,
            "Feature flag enable",
            "Could not enable the feature flag",
            db=db,
            logger=logger,
        )


@router.post(
    "/{flag_id}/disable",
    response_model=ToggleResponse,
    summary="Disable feature flag",
    response_description="Returns the disabled feature flag with audit log ID",
)
async def disable_feature_flag(
    flag_id: UUID = Path(..., description="The ID of the feature flag to disable"),
    toggle_request: ToggleRequest = Body(
        ..., description="Disable request with optional reason"
    ),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
    _: User = Depends(deps.require_feature_flag_update),
    _skip_cache: None = Depends(_skip_cache_ignored),
) -> ToggleResponse:
    """
    Disable a feature flag (set to INACTIVE status).

    This endpoint explicitly disables a feature flag. An archived flag is
    already off: it answers 200 and stays archived.
    Writes one audit entry with user information and optional reason, also
    when the flag already has that status. The entry is saved with the change:
    if it cannot be written, nothing is changed and the request answers 500.

    **Authentication**: Requires valid user authentication.
    **Permissions**: Needs the feature_flag (update) permission, which ADMIN
    and DEVELOPER hold; in the full profile a custom role or direct grant can
    add it, and a superuser always has it. Anyone else gets 403.

    Returns:
        ToggleResponse: Updated feature flag details with audit log ID

    Raises:
        HTTPException 403: If user doesn't have permission to disable this feature flag
        HTTPException 404: If feature flag doesn't exist
        HTTPException 500: If disable operation fails
    """
    # Get feature flag
    flag = db.query(FeatureFlag).filter(FeatureFlag.id == flag_id).first()
    if not flag:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Feature flag not found"
        )

    # Check access permission
    if not can_act_on_feature_flag(current_user, flag.owner_id, Action.UPDATE):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not enough permissions to disable this feature flag",
        )
    # Refused while production requires approval, whatever the status (#2013).
    refuse_status_change(db, flag.id)

    try:
        old_status = flag.status
        new_status = transition(old_status, FlagVerb.OFF).value

        # An archived flag stays archived, and is not written. The entry is
        # written either way, in the change's transaction: both are
        # committed, or neither (#1042).
        if flag_status_name(old_status) != new_status:
            flag.status = new_status
        with AuditService.audit_with_change(
            db,
            action=ActionType.TOGGLE_DISABLE,
            entity_type=EntityType.FEATURE_FLAG,
            entity_id=flag.id,
        ):
            audit_log_id = AuditService.record(
                db,
                actor=current_user,
                action=ActionType.TOGGLE_DISABLE,
                entity_type=EntityType.FEATURE_FLAG,
                entity_id=flag.id,
                entity_name=flag.name,
                before=_as_audit_text(old_status),
                after=_as_audit_text(new_status),
                reason=toggle_request.reason,
            ).id
        db.commit()
        db.refresh(flag)

        return ToggleResponse(
            id=flag.id,
            name=flag.name,
            key=flag.key,
            status=new_status,
            updated_at=flag.updated_at,
            audit_log_id=audit_log_id,
        )

    except Exception as e:
        raise unexpected_failure(
            e,
            "Feature flag disable",
            "Could not disable the feature flag",
            db=db,
            logger=logger,
        )
