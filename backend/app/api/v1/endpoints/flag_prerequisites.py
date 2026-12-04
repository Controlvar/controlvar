"""
A feature flag's prerequisites (#2014, beta): the flags it requires.

Mounted under ``/feature-flags`` (``backend/app/api/api.py``):

* ``GET /{flag_id}/prerequisites``: the flag's list and the keys of the flags
  that require it, for anyone who may read the flag;
* ``PUT /{flag_id}/prerequisites``: the whole list, replaced, for anyone who
  may change the flag (``can_act_on_feature_flag``, UPDATE).

A flag is on for a user only while every flag it requires is: on, or serving
the value named. The list belongs to the flag and applies in every
environment; each requirement is evaluated in the caller's environment. The
write is ``flag_prerequisite_writes.replace_prerequisites``.
"""

import logging
import re
from typing import Any, Callable, Dict, List, Literal, Union
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Path, status
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy.orm import Session

from backend.app.api import deps
from backend.app.api.flag_approval_gate import refuse_flag_level_change
from backend.app.api.off_loop_route import OffLoopRoute
from backend.app.core.flag_prerequisites import MAX_PREREQUISITES, ON, VALUE
from backend.app.core.logger import unexpected_failure
from backend.app.core.permissions import Action, can_act_on_feature_flag
from backend.app.models.audit_log import ActionType, EntityType
from backend.app.models.feature_flag import FeatureFlag
from backend.app.models.user import User
from backend.app.services.audit_service import AuditService
from backend.app.services.flag_prerequisite_writes import (
    SentPrerequisite,
    prerequisites_answer,
    replace_prerequisites,
)

#: What the request document says ``value`` accepts: any JSON value but null,
#: as a flag's values. Only the document: the required flag's value rules
#: decide.
_VALUE_SCHEMA = {
    "anyOf": [
        {"type": "boolean"},
        {"type": "string"},
        {"type": "number"},
        {"type": "object"},
        {"type": "array"},
    ]
}

logger = logging.getLogger(__name__)

#: The 422 for an entry with both ``is`` and ``value``, or neither.
ONE_OF = 'send exactly one of "is" and "value"'
#: The 422 for a key that is not a flag key.
NOT_A_KEY = (
    "Key must be lowercase alphanumeric characters, hyphens, or underscores only"
)

_BETA = {"x-stability": "beta"}
_SIGN_IN = {401: {"description": "Authentication failed"}}
_READ = {
    **_SIGN_IN,
    403: {"description": "Not enough permissions to access this feature flag"},
    404: {"description": "No feature flag has this id"},
}
_CHANGE = {
    **_SIGN_IN,
    403: {"description": "Not enough permissions to update this feature flag"},
    404: {"description": "No feature flag has this id"},
    409: {
        "description": (
            "The list would make a cycle, a chain of more than 3 links, or let "
            "a flag reach more than 20 flags through prerequisites; nothing "
            "was changed"
        )
    },
    422: {
        "description": (
            "An entry cannot be stored: listed twice, no flag has the key, the "
            "flag itself, or a value the required flag cannot be required to "
            "serve; nothing was changed"
        )
    },
    500: {
        "description": (
            "The change or its audit entry could not be saved; nothing was changed"
        )
    },
}

router = APIRouter(route_class=OffLoopRoute)


class Prerequisite(BaseModel):
    """One flag the flag requires: on (``"is": "on"``), or serving a value
    (``"value"``). Exactly one of the two."""

    model_config = ConfigDict(extra="forbid")

    key: str = Field(
        ...,
        min_length=1,
        max_length=100,
        description="The key of the flag required",
    )
    # Left out means not sent; a sent null is refused like any value but "on".
    is_: Literal["on"] = Field(
        None,
        alias="is",
        description=(
            "Required to be on for the user. The only requirement a boolean flag takes."
        ),
    )
    value: Any = Field(
        None,
        description=(
            "Required to be on for the user and to serve this value. Not the "
            "flag's off value, and a value it serves while on in some "
            "environment: its on value, a value of its split, or a rule's own "
            "value."
        ),
        json_schema_extra=_VALUE_SCHEMA,
    )

    @field_validator("key")
    @classmethod
    def a_flag_key(cls, value: str) -> str:
        """A flag key's own characters, as a create checks them (and so never
        NUL or an unpaired surrogate)."""
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", value):
            raise ValueError(NOT_A_KEY)
        return value

    @model_validator(mode="after")
    def one_requirement(self) -> "Prerequisite":
        sent = {"is_", "value"} & self.model_fields_set
        if len(sent) != 1:
            raise ValueError(ONE_OF)
        return self


class FlagPrerequisitesUpdate(BaseModel):
    """The body of ``PUT …/prerequisites``: the whole list."""

    model_config = ConfigDict(extra="forbid")

    prerequisites: List[Prerequisite] = Field(
        ...,
        max_length=MAX_PREREQUISITES,
        description=(
            f"The flags this flag requires, at most {MAX_PREREQUISITES}. It "
            "replaces the stored list; [] clears it."
        ),
    )


class PrerequisiteOn(BaseModel):
    """A flag required to be on."""

    model_config = ConfigDict(extra="forbid")

    key: str
    is_: Literal["on"] = Field(..., alias="is")


class PrerequisiteValue(BaseModel):
    """A flag required to be on and to serve ``value``."""

    model_config = ConfigDict(extra="forbid")

    key: str
    value: Any


class FlagPrerequisites(BaseModel):
    """A flag's prerequisites, and the flags that require it."""

    prerequisites: List[Union[PrerequisiteOn, PrerequisiteValue]] = Field(
        ..., description="The flags this flag requires, by key"
    )
    required_by: List[str] = Field(
        ..., description="The keys of the flags that require this flag, sorted"
    )


def _not_found() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND, detail="Feature flag not found"
    )


def _answer(found: Dict[str, Any]) -> FlagPrerequisites:
    return FlagPrerequisites.model_validate(found)


def _record(db: Session, current_user: User) -> Callable[[FeatureFlag, Any, Any], None]:
    """What a change of a flag's prerequisites records, for
    ``replace_prerequisites(record=...)``: one ``feature_flag_update`` entry,
    in the change's own transaction (#1042)."""

    def record(flag: FeatureFlag, old: Any, new: Any) -> None:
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
                before=old,
                after=new,
            )

    return record


@router.get(
    "/{flag_id}/prerequisites",
    response_model=FlagPrerequisites,
    response_model_by_alias=True,
    summary="Get a feature flag's prerequisites (beta)",
    response_description="The flags it requires, and the flags that require it",
    openapi_extra=_BETA,
    responses=_READ,
)
def get_flag_prerequisites(
    flag_id: UUID = Path(..., description="The ID of the feature flag"),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> FlagPrerequisites:
    """
    Get a feature flag's prerequisites (beta).

    `prerequisites` lists the flags this flag requires, by key: `"is": "on"`
    for a flag required to be on, `value` for one required to serve that
    value. `required_by` lists the keys of the flags that require this one.
    Both are sorted by key.

    Raises:
        HTTPException 403: Not enough permissions to read this feature flag
        HTTPException 404: No feature flag has this id
    """
    flag = db.query(FeatureFlag).filter(FeatureFlag.id == flag_id).first()
    if flag is None:
        raise _not_found()
    if not can_act_on_feature_flag(current_user, flag.owner_id, Action.READ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not enough permissions to access this feature flag",
        )
    return _answer(prerequisites_answer(db, flag.id))


@router.put(
    "/{flag_id}/prerequisites",
    response_model=FlagPrerequisites,
    response_model_by_alias=True,
    summary="Set a feature flag's prerequisites (beta)",
    response_description="The flags it requires, as stored, and the flags that require it",
    openapi_extra=_BETA,
    responses=_CHANGE,
)
def update_flag_prerequisites(
    flag_id: UUID = Path(..., description="The ID of the feature flag"),
    body: FlagPrerequisitesUpdate = Body(
        ..., description="The flags this flag requires"
    ),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
    _: User = Depends(deps.require_feature_flag_update),
) -> FlagPrerequisites:
    """
    Set a feature flag's prerequisites (beta).

    The list replaces the stored one; `[]` clears it. A flag is on for a user
    only while every flag it requires is on for that user, and serves the
    value named where there is one; otherwise the user gets its off value
    and `reason: "prerequisite"`. The list applies in every environment, and
    each requirement is checked in the caller's environment.

    Each entry is `{"key": k, "is": "on"}` or `{"key": k, "value": v}`, never
    both. A boolean flag can only be required to be on. A value is checked
    against the required flag's value type, is never its off value, and is
    one it serves while on in some environment now (its on value, a value of
    its split, or a rule's own value). At most 10 entries.

    Refused with 422, each at its entry: a key listed twice, a key no flag
    has, the flag's own key, a value as above. Refused with 409: a cycle, a
    chain of more than 3 links through this flag, or a flag reaching more than
    20 flags through prerequisites. Archived flags may be required: they are
    off everywhere. A list equal to the stored one changes nothing.

    The change and its audit entry are saved together: if the entry cannot be
    written, nothing is changed and the request answers 500.

    **Permissions**: ADMIN and DEVELOPER may change any flag, and in the full
    profile so may anyone whose custom role or direct grant gives
    feature_flag (update); anyone else gets 403. While any environment
    requires approval for flag changes, every request answers 403: a flag's
    prerequisites apply in every environment and cannot be sent for approval
    yet.

    Raises:
        HTTPException 403: If the user doesn't have permission to update this
            feature flag, or an environment requires approval
        HTTPException 404: No feature flag has this id
        HTTPException 409: A cycle, too deep a chain or too wide a reach
        HTTPException 422: The body or an entry is not valid
        HTTPException 500: Nothing was changed
    """
    flag = db.query(FeatureFlag).filter(FeatureFlag.id == flag_id).first()
    if flag is None:
        raise _not_found()
    if not can_act_on_feature_flag(current_user, flag.owner_id, Action.UPDATE):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not enough permissions to update this feature flag",
        )
    # Refused while any environment requires approval (#2013): the list
    # applies in every environment. Decided without comparing, so a list
    # equal to the stored one is refused too.
    refuse_flag_level_change(db)
    sent = [
        SentPrerequisite(item.key, ON)
        if "is_" in item.model_fields_set
        else SentPrerequisite(item.key, VALUE, item.value)
        for item in body.prerequisites
    ]
    try:
        outcome = replace_prerequisites(db, flag.id, sent, _record(db, current_user))
    except Exception as e:
        raise unexpected_failure(
            e,
            "Feature flag prerequisites update",
            "Could not update the feature flag's prerequisites",
            db=db,
            logger=logger,
        )
    if outcome.gone:
        raise _not_found()
    if outcome.refused:
        raise RequestValidationError(
            [
                {"type": kind, "loc": ("body", *where), "msg": message}
                for where, kind, message in outcome.refused
            ]
        )
    if outcome.conflict:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=outcome.conflict
        )
    return _answer(outcome.answer)
