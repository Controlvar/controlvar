"""Alert hooks: an outside monitor rolls feature flags back (#2217).

Mounted under ``/safety``:

* ``POST /api/v1/safety/alerts/{hook_id}``: the receiver. No sign-in and no
  API key: the hook's token, in the ``X-Controlvar-Alert-Token`` header, is
  the only credential read. ``Authorization``, any other header and the query
  string are never read for it. ``hook_id`` is read as text and parsed here,
  so a malformed id is refused like an unknown one. A missing, oversized or
  wrong token, another hook's token, and an unknown, deleted or malformed id
  all get the same 401, with the same body. The token's digest is computed
  before the hook's row is read.
* ``/api/v1/safety/alert-hooks`` (``POST``, ``GET``) and
  ``/api/v1/safety/alert-hooks/{hook_id}`` (``GET``, ``PATCH``, ``DELETE``):
  managing hooks, superuser only (beta).

What an alert does is ``alert_hook_service.receive_alert``'s docstring.
"""

from __future__ import annotations

import logging
from typing import Any, List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Path, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from starlette.responses import Response

from backend.app.api import deps
from backend.app.api.off_loop_route import OffLoopRoute
from backend.app.core.alert_hook_tokens import (
    digest_matches,
    hash_token,
    presented_token,
)
from backend.app.models.alert_hook import AlertHook
from backend.app.models.user import User
from backend.app.schemas.alert_hook import (
    COVERS_NO_FLAG,
    NO_KEYS_OR_TAGS,
    AlertHookAlert,
    AlertHookAnswer,
    AlertHookCreate,
    AlertHookCreated,
    AlertHookResponse,
    AlertHookUpdate,
    name_taken,
    unknown_flag_key,
)
from backend.app.services import alert_hook_service as service

logger = logging.getLogger(__name__)

router = APIRouter(route_class=OffLoopRoute)

#: The one header an alert's token is read from.
ALERT_TOKEN_HEADER = "X-Controlvar-Alert-Token"
#: Every 401 of the receiver: the same words whatever was wrong.
NOT_RECOGNISED = "The alert hook or its token was not recognised."
HOOK_NOT_FOUND = "Alert hook not found"
#: The longest path id read; a canonical UUID is 36 characters.
HOOK_ID_MAX_LENGTH = 64


def _not_recognised() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED, detail=NOT_RECOGNISED
    )


def _hook_uuid(hook_id: str) -> Optional[UUID]:
    """The hook's id, only as ``url_path`` spells it (lower case, hyphens):
    any other spelling ``UUID()`` would read is refused like a wrong id."""
    if len(hook_id) > HOOK_ID_MAX_LENGTH:
        return None
    try:
        parsed = UUID(hook_id)
    except ValueError:
        return None
    return parsed if str(parsed) == hook_id else None


def require_alert_hook(
    hook_id: str = Path(..., description="The alert hook's id, from its `url_path`"),
    alert_token: Optional[str] = Header(
        None,
        alias=ALERT_TOKEN_HEADER,
        description="The hook's token, as its create answer gave it",
    ),
    db: Session = Depends(deps.get_db),
) -> UUID:
    """The id of the hook whose token the request carries, or the 401.

    It only reads: ``OffLoopRoute`` ends the request session's transaction
    before the handler runs. A refusal ends it here, in the worker thread.
    """
    token = presented_token(alert_token)
    digest = hash_token(token if token is not None else "")
    hook_uuid = _hook_uuid(hook_id)
    if token is None or hook_uuid is None:
        raise _not_recognised()
    try:
        stored = (
            db.query(AlertHook.token_hash).filter(AlertHook.id == hook_uuid).scalar()
        )
    finally:
        db.rollback()
    if stored is None:
        raise _not_recognised()
    if not digest_matches(digest, stored):
        logger.warning("Alert hook %s: an alert's token was not recognised", hook_uuid)
        raise _not_recognised()
    return hook_uuid


@router.post(
    "/alerts/{hook_id}",
    response_model=AlertHookAnswer,
    summary="Receive an alert for an alert hook",
    response_description="What the alert did to each flag the hook covers",
    responses={
        401: {"description": NOT_RECOGNISED},
        422: {"description": "The alert is not in the documented form"},
        503: {
            "model": AlertHookAnswer,
            "description": (
                "Some flags could not be changed; the alert was not recorded, "
                "so sending it again finishes the rest"
            ),
        },
    },
)
def receive_alert(
    alert: AlertHookAlert,
    checked_hook: UUID = Depends(require_alert_hook),
    db: Session = Depends(deps.get_db),
) -> Any:
    """
    An outside monitor's alert for one alert hook, with the hook's token in
    the `X-Controlvar-Alert-Token` header.

    `triggered` rolls each flag the hook covers back to the hook's
    percentage (0 turns it off) and pauses its active rollout schedules; with
    automatic rollbacks off it only pauses the schedules. A copy of an alert
    the hook has acted on (the same `alert_id`) changes nothing. `resolved`
    changes nothing. The flags and the percentage are the hook's, never the
    alert's.
    """
    answered = service.receive_alert(db, checked_hook, alert)
    if answered is None:
        raise _not_recognised()
    status_code, answer = answered
    return JSONResponse(status_code=status_code, content=jsonable_encoder(answer))


# --- managing hooks -------------------------------------------------------------


def _unknown_key(error: service.FlagKeyUnknown) -> RequestValidationError:
    return RequestValidationError(
        [
            {
                "type": "value_error",
                "loc": ("body", "flag_keys", error.index),
                "msg": unknown_flag_key(error.key),
            }
        ]
    )


def _no_cover(message: str) -> RequestValidationError:
    return RequestValidationError(
        [{"type": "value_error", "loc": ("body",), "msg": message}]
    )


def _refusal(error: Exception) -> Exception:
    if isinstance(error, service.FlagKeyUnknown):
        return _unknown_key(error)
    if isinstance(error, service.NoKeysOrTags):
        return _no_cover(NO_KEYS_OR_TAGS)
    if isinstance(error, service.CoversNoFlag):
        return _no_cover(COVERS_NO_FLAG)
    if isinstance(error, service.HookNameTaken):
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=name_taken(error.name)
        )
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=HOOK_NOT_FOUND)


_REFUSALS = (
    service.FlagKeyUnknown,
    service.NoKeysOrTags,
    service.CoversNoFlag,
    service.HookNameTaken,
    service.HookNotFound,
)


def _view(db: Session, hook: AlertHook) -> dict:
    view = service.hook_view(db, hook, service.automatic_rollbacks_enabled(db))
    db.rollback()
    return view


@router.post(
    "/alert-hooks",
    status_code=status.HTTP_201_CREATED,
    response_model=AlertHookCreated,
    summary="Create an alert hook (beta)",
    response_description="The hook, with its token: shown this once",
    openapi_extra={"x-stability": "beta"},
    responses={
        403: {"description": "The caller is not a superuser"},
        409: {"description": "Another alert hook has this name"},
        422: {
            "description": (
                "The request is not in the documented form, a key is no flag's, "
                "the hook would cover no flag, or the environment is not "
                "production"
            )
        },
    },
)
def create_alert_hook(
    response: Response,
    data: AlertHookCreate,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_superuser),
) -> Any:
    """
    Create an alert hook over flags given by key, by tag, or both: it must
    cover at least one flag now. The answer carries the hook's token once
    (`Cache-Control: no-store`); only its digest is kept. Send alerts to
    `url_path` with the token in the `X-Controlvar-Alert-Token` header.
    """
    try:
        hook, token = service.create_hook(db, data, current_user)
    except _REFUSALS as error:
        raise _refusal(error) from None
    response.headers["Cache-Control"] = "no-store"
    return {**_view(db, hook), "token": token}


@router.get(
    "/alert-hooks",
    response_model=List[AlertHookResponse],
    summary="List the alert hooks (beta)",
    openapi_extra={"x-stability": "beta"},
    responses={403: {"description": "The caller is not a superuser"}},
)
def list_alert_hooks(
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_superuser),
) -> Any:
    """Every alert hook, by name. No token is ever shown again."""
    hooks = db.query(AlertHook).order_by(AlertHook.name).all()
    switch = service.automatic_rollbacks_enabled(db)
    views = [service.hook_view(db, hook, switch) for hook in hooks]
    db.rollback()
    return views


def _hook(db: Session, hook_id: UUID) -> AlertHook:
    hook = db.query(AlertHook).filter(AlertHook.id == hook_id).first()
    if hook is None:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=HOOK_NOT_FOUND
        )
    return hook


@router.get(
    "/alert-hooks/{hook_id}",
    response_model=AlertHookResponse,
    summary="Get an alert hook (beta)",
    openapi_extra={"x-stability": "beta"},
    responses={
        403: {"description": "The caller is not a superuser"},
        404: {"description": "No such alert hook"},
    },
)
def get_alert_hook(
    hook_id: UUID = Path(..., description="The alert hook"),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_superuser),
) -> Any:
    """One alert hook, with the last alert it received."""
    return _view(db, _hook(db, hook_id))


@router.patch(
    "/alert-hooks/{hook_id}",
    response_model=AlertHookResponse,
    summary="Change an alert hook (beta)",
    openapi_extra={"x-stability": "beta"},
    responses={
        403: {"description": "The caller is not a superuser"},
        404: {"description": "No such alert hook"},
        409: {"description": "Another alert hook has this name"},
        422: {
            "description": (
                "The request is not in the documented form, a key is no flag's, "
                "the hook would cover no flag, or it names the environment"
            )
        },
    },
)
def update_alert_hook(
    data: AlertHookUpdate,
    hook_id: UUID = Path(..., description="The alert hook"),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_superuser),
) -> Any:
    """Change the fields sent: `name`, `flag_keys`, `tags`,
    `rollback_percentage`, `is_active`. When `flag_keys` or `tags` is sent,
    the hook must still cover at least one flag. The environment cannot
    change."""
    try:
        hook = service.update_hook(db, hook_id, data, current_user)
    except _REFUSALS as error:
        raise _refusal(error) from None
    return _view(db, hook)


@router.delete(
    "/alert-hooks/{hook_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete an alert hook (beta)",
    openapi_extra={"x-stability": "beta"},
    responses={
        403: {"description": "The caller is not a superuser"},
        404: {"description": "No such alert hook"},
    },
)
def delete_alert_hook(
    hook_id: UUID = Path(..., description="The alert hook"),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_superuser),
) -> Response:
    """Delete an alert hook: its URL and token answer 401 from then on."""
    try:
        service.delete_hook(db, hook_id, current_user)
    except _REFUSALS as error:
        raise _refusal(error) from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)
