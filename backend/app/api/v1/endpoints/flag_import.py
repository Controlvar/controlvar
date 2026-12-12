"""
Importing a flag document (#2216, beta): ``POST /api/v1/feature-flags/import``.

Mounted under ``/feature-flags`` (``backend/app/api/api.py``). The body is
the file ``GET /api/v1/export/flags`` writes (format 1), sent as it is. The
work is ``flag_document_import.run_import``; this module decides who may
call it, reads the query, and writes the audit entries each item records,
in the import's own transaction.

In order: 401 without a sign-in; 403 for a caller who may neither create nor
change flags (a superuser may), for a dry run too; 422 for a query that is
not exactly ``mode`` (``dry_run`` or ``apply``, required) and
``replace_existing`` (``true`` or ``false``), each at most once; 422 for a
body that is not a document; then the rows. Each created or replaced flag
and segment is checked against the caller's own permission for it.
"""

from __future__ import annotations

import dataclasses
import logging
import uuid
from typing import Annotated, Any, Dict, Literal, Optional, Tuple

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from backend.app.api import deps
from backend.app.api.off_loop_route import OffLoopRoute
from backend.app.core.logger import unexpected_failure
from backend.app.core.permissions import (
    Action,
    ResourceType,
    can_act_on_feature_flag,
    check_permission,
)
from backend.app.models.audit_log import ActionType, EntityType
from backend.app.models.compliance_audit_event import AuditAction, AuditOutcome
from backend.app.models.user import User
from backend.app.schemas.flag_document import (
    MAX_FLAGS,
    MAX_LISTED_PROBLEMS,
    MAX_MEMBERS,
    MAX_PATTERNS,
    MAX_SEGMENTS,
    FlagImportRefused,
    FlagImportReport,
)
from backend.app.services.audit_log_service import AuditLogService
from backend.app.services.audit_service import (
    AuditService,
    audit_changes,
    audit_identity,
    audit_snapshot,
)
from backend.app.services.flag_document_import import (
    APPLY,
    IMPORT_REFUSED,
    IMPORT_REFUSED_MESSAGE,
    DocumentRefused,
    Permissions,
    Records,
    flag_snapshot,
    run_import,
)
from backend.app.services.flag_environment_service import audit_setting

logger = logging.getLogger(__name__)

router = APIRouter(route_class=OffLoopRoute)

#: The 403 of a caller who may neither create nor change flags.
IMPORT_FORBIDDEN = (
    "Importing a flag document needs the permission to create or change "
    "feature flags: the ADMIN and DEVELOPER roles, or a custom role or direct "
    "grant of feature_flag (create) or feature_flag (update). Nothing was "
    "imported."
)
#: The 500: nothing was changed.
IMPORT_FAILED = "Could not import the flag document; nothing was changed"

#: The query names the route reads; any other answers 422.
QUERY_NAMES = ("mode", "replace_existing")
#: The 422 of a query name the route does not read.
UNKNOWN_QUERY_NAME = (
    "this route reads only the query parameters mode and replace_existing"
)


def _format_one(schema: Dict[str, Any]) -> None:
    """The body's published schema: format 1's, by reference."""
    schema.clear()
    schema["$ref"] = "#/components/schemas/FlagDocument"


#: The body: any JSON object, read as it is sent, so that every check of the
#: document's structure runs in ``validate_document``'s order and under its
#: caps (the bounds first). The published schema is format 1's.
SentDocument = Annotated[Dict[str, Any], Body(json_schema_extra=_format_one)]


@dataclasses.dataclass(frozen=True)
class ImportQuery:
    mode: str
    replace_existing: bool


async def may_import(
    current_user: User = Depends(deps.get_current_active_user),
) -> User:
    """A superuser, or a caller who may create or change feature flags; the
    same for a dry run. Each item is then checked on its own."""
    if not (
        getattr(current_user, "is_superuser", False)
        or check_permission(current_user, ResourceType.FEATURE_FLAG, Action.CREATE)
        or check_permission(current_user, ResourceType.FEATURE_FLAG, Action.UPDATE)
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=IMPORT_FORBIDDEN
        )
    return current_user


def _query_place(name: str) -> str:
    """A query name as a 422 may name it: a short field-like name, else ``?``."""
    if 0 < len(name) <= 64 and name.isascii() and name.replace("_", "a").isalnum():
        return name
    return "?"


async def import_query(
    request: Request,
    mode: Literal["dry_run", "apply"] = Query(
        ...,
        description=(
            "`dry_run` lists what the import would do and writes nothing; "
            "`apply` imports, all or nothing. Required: there is no default."
        ),
    ),
    replace_existing: Literal["true", "false"] = Query(
        "false",
        description=(
            "`true` replaces a flag or segment that exists here and differs; "
            "`false`, the default, leaves it as it is (`skip`)."
        ),
    ),
) -> ImportQuery:
    """The two query parameters, each at most once, and no other."""
    refused = []
    seen = set()
    for name, _value in request.query_params.multi_items():
        if name not in QUERY_NAMES:
            refused.append(
                {
                    "type": "query_parameter_unknown",
                    "loc": ("query", _query_place(name)),
                    "msg": UNKNOWN_QUERY_NAME,
                }
            )
        elif name in seen:
            refused.append(
                {
                    "type": "query_parameter_repeated",
                    "loc": ("query", name),
                    "msg": f"{name} is sent more than once; send it once",
                }
            )
        seen.add(name)
    if refused:
        raise RequestValidationError(refused)
    return ImportQuery(mode=mode, replace_existing=replace_existing == "true")


def _status_text(snapshot: Dict[str, Any]) -> Optional[str]:
    """A snapshot's status as the compliance trail spells it, lower-cased."""
    status_value = snapshot.get("status")
    return None if status_value is None else str(status_value).lower()


def _records(db: Session, current_user: User, reason: str) -> Records:
    """The entries each item records, in the import's transaction (#1042):
    what the flag, environment, prerequisite and segment routes write, with
    ``reason`` naming the import. Rules, values and tags are named only,
    members counted, never listed."""
    actor_id = str(current_user.id)

    def flag_created(flag: Any) -> None:
        with AuditService.audit_with_change(
            db,
            action=ActionType.FEATURE_FLAG_CREATE,
            entity_type=EntityType.FEATURE_FLAG,
            entity_id=flag.id,
        ):
            snapshot = flag_snapshot(flag)
            AuditLogService(db).log(
                action=AuditAction.CREATE,
                resource_type="feature_flag",
                outcome=AuditOutcome.SUCCESS,
                resource_id=str(flag.id),
                actor_id=actor_id,
                new_value={
                    "key": flag.key,
                    "name": flag.name,
                    "value_type": flag.value_type,
                },
            )
            after = audit_identity(snapshot)
            if flag.tags:
                after["changed_fields"] = ["tags"]
            AuditService.record(
                db,
                actor=current_user,
                action=ActionType.FEATURE_FLAG_CREATE,
                entity_type=EntityType.FEATURE_FLAG,
                entity_id=flag.id,
                entity_name=flag.name,
                after=after,
                reason=reason,
            )

    def flag_replaced(flag: Any, before: Dict[str, Any]) -> None:
        with AuditService.audit_with_change(
            db,
            action=ActionType.FEATURE_FLAG_UPDATE,
            entity_type=EntityType.FEATURE_FLAG,
            entity_id=flag.id,
        ):
            after = flag_snapshot(flag)
            AuditLogService(db).log(
                action=AuditAction.UPDATE,
                resource_type="feature_flag",
                outcome=AuditOutcome.SUCCESS,
                resource_id=str(flag.id),
                actor_id=actor_id,
                # What PUT /feature-flags/{id} records of a flag.
                old_value={
                    "key": before.get("key"),
                    "name": before.get("name"),
                    "status": _status_text(before),
                    "rollout_percentage": before.get("rollout_percentage"),
                    "value_type": before.get("value_type"),
                },
                new_value={
                    "key": after.get("key"),
                    "name": after.get("name"),
                    "status": _status_text(after),
                    "rollout_percentage": after.get("rollout_percentage"),
                    "value_type": after.get("value_type"),
                },
            )
            old, new = audit_changes(before, after)
            AuditService.record(
                db,
                actor=current_user,
                action=ActionType.FEATURE_FLAG_UPDATE,
                entity_type=EntityType.FEATURE_FLAG,
                entity_id=flag.id,
                entity_name=flag.name,
                before=old,
                after=new,
                reason=reason,
            )

    def environment_changed(
        flag: Any, environment: str, before: Any, after: Any
    ) -> None:
        with AuditService.audit_with_change(
            db,
            action=ActionType.FEATURE_FLAG_ENVIRONMENT_UPDATE,
            entity_type=EntityType.FEATURE_FLAG,
            entity_id=flag.id,
        ):
            old, new = audit_changes(
                audit_setting(flag, before, environment),
                audit_setting(flag, after, environment),
            )
            where = {"environment": environment}
            AuditService.record(
                db,
                actor=current_user,
                action=ActionType.FEATURE_FLAG_ENVIRONMENT_UPDATE,
                entity_type=EntityType.FEATURE_FLAG,
                entity_id=flag.id,
                entity_name=flag.name,
                before={**where, **(old or {})},
                after={**where, **(new or {})},
                reason=reason,
            )

    def prerequisites_changed(flag: Any, old: Any, new: Any) -> None:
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
                reason=reason,
            )

    def segment_created(segment: Any, members: Optional[int]) -> None:
        with AuditService.audit_with_change(
            db,
            action=ActionType.SEGMENT_CREATE,
            entity_type=EntityType.SEGMENT,
            entity_id=segment.id,
        ):
            after = audit_identity(_segment_snapshot(segment))
            if members is not None:
                after["members"] = members
            AuditService.record(
                db,
                actor=current_user,
                action=ActionType.SEGMENT_CREATE,
                entity_type=EntityType.SEGMENT,
                entity_id=segment.id,
                entity_name=segment.name or str(segment.id),
                after=after,
                reason=reason,
            )

    def segment_replaced(
        segment: Any, before: Dict[str, Any], members: Optional[Tuple[int, int]]
    ) -> None:
        with AuditService.audit_with_change(
            db,
            action=ActionType.SEGMENT_UPDATE,
            entity_type=EntityType.SEGMENT,
            entity_id=segment.id,
        ):
            old, new = audit_changes(before, _segment_snapshot(segment))
            if members is not None:
                old = {**(old or {}), "members": members[0]}
                new = {**(new or {}), "members": members[1]}
            AuditService.record(
                db,
                actor=current_user,
                action=ActionType.SEGMENT_UPDATE,
                entity_type=EntityType.SEGMENT,
                entity_id=segment.id,
                entity_name=segment.name or str(segment.id),
                before=old,
                after=new,
                reason=reason,
            )

    return Records(
        flag_created=flag_created,
        flag_replaced=flag_replaced,
        environment_changed=environment_changed,
        prerequisites_changed=prerequisites_changed,
        segment_created=segment_created,
        segment_replaced=segment_replaced,
    )


def _segment_snapshot(segment: Any) -> Dict[str, Any]:
    return audit_snapshot(EntityType.SEGMENT, segment)


_DESCRIPTION = (
    "Import a flag document (format 1), the file `GET /api/v1/export/flags` "
    "writes, sent as it is (`--data-binary @controlvar-flags.json`). Run "
    "`mode=dry_run` first: it lists, for each segment and then each flag, "
    "`create`, `replace`, `unchanged`, `skip` or `refuse`, with the fields a "
    "replace sets and any reasons and warnings, and writes nothing. "
    "`mode=apply` imports all of it in one transaction, or nothing: an apply "
    "with a refused row answers 409. A flag or segment that exists here and "
    "differs is left as it is unless `replace_existing=true`. Nothing is ever "
    "deleted or renamed. Needs the permission to create or change feature "
    "flags; each created or replaced item is checked against its own "
    f"permission. At most {MAX_FLAGS:,} flags, {MAX_SEGMENTS:,} segments, "
    f"{MAX_MEMBERS:,} ID-list members and {MAX_PATTERNS:,} `regex` conditions "
    "in all the rules together; a body over 5 MiB answers 413; 10 requests a "
    "minute."
)


@router.post(
    "/import",
    response_model=FlagImportReport,
    summary="Import a flag document, with a dry run first (beta)",
    description=_DESCRIPTION,
    response_description="What the import did, or would do: a row per segment and flag",
    responses={
        401: {"description": "Authentication failed"},
        403: {"description": IMPORT_FORBIDDEN},
        409: {
            "description": (
                "An apply with a refused row: `code` `import_refused`, "
                "`applied: false`, and the rows. Nothing was written."
            ),
            "model": FlagImportRefused,
        },
        413: {"description": "The body is larger than 5 MiB"},
        422: {
            "description": (
                "The query, or the document as a whole: not format 1, a "
                "`format_version` this release does not read, past a bound, "
                "or an id or key twice. At most "
                f"{MAX_LISTED_PROBLEMS} places are listed; a last "
                "`more_problems` entry counts the rest. Nothing was written."
            )
        },
        429: {"description": "More than 10 imports a minute"},
        500: {"description": "Nothing was changed"},
    },
    openapi_extra={"x-stability": "beta"},
)
def import_flag_document(
    document: SentDocument,
    current_user: User = Depends(may_import),
    query: ImportQuery = Depends(import_query),
    db: Session = Depends(deps.get_db),
) -> JSONResponse:
    """
    Import a flag document (beta).

    The caller's role is checked first, then the query, then the document as
    a whole, then each item, the caller's permission for it included. The
    owner of what is created and the actor of every audit entry are the
    caller, never the document.
    """
    import_id = str(uuid.uuid4())
    owner_id = current_user.id
    permissions = Permissions(
        create_flag=lambda: check_permission(
            current_user, ResourceType.FEATURE_FLAG, Action.CREATE
        ),
        change_flag=lambda owner: can_act_on_feature_flag(
            current_user, owner, Action.UPDATE
        ),
        create_segment=lambda: check_permission(
            current_user, ResourceType.EXPERIMENT, Action.CREATE
        ),
        change_segment=lambda: check_permission(
            current_user, ResourceType.EXPERIMENT, Action.UPDATE
        ),
    )
    try:
        outcome = run_import(
            db,
            document,
            mode=query.mode,
            replace_existing=query.replace_existing,
            permissions=permissions,
            records=_records(db, current_user, f"Imported ({import_id})"),
            owner_id=owner_id,
            import_id=import_id,
        )
    except DocumentRefused as refused:
        raise RequestValidationError(refused.entries) from None
    except Exception as e:
        raise unexpected_failure(
            e, "Flag document import", IMPORT_FAILED, db=db, logger=logger
        )
    report = outcome.report
    if outcome.refused and query.mode == APPLY:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": IMPORT_REFUSED,
                "message": IMPORT_REFUSED_MESSAGE,
                "applied": False,
                "summary": report["summary"],
                "warnings": report["warnings"],
                "items": report["items"],
            },
        )
    return JSONResponse(content=report)
