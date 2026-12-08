"""Approvals for flag changes in protected environments (#2013): the gate.

A superuser can require approval for flag changes in an environment (a
``flag_environment_policies`` row with ``requires_approval``; no row means
approval is not required). There, a person's change to what the environment
serves -- on or off, the rollout percentage, the targeting rules, the split
(:data:`SERVING_ENV_FIELDS`) -- is filed as an approval request by the beta
environment routes, and refused with 403 by every other route that could make
it:

* the stable flag routes: ``PUT /feature-flags/{id}`` when a sent serving
  field differs from what production stores, and activate, deactivate,
  toggle, enable and disable whatever the flag's status, while production
  requires approval; a create that sends ``is_active: true`` likewise;
* a flag's key, values, prerequisites, archiving and deletion
  (:data:`FLAG_LEVEL_FIELDS`, and ``PUT /feature-flags/{id}/prerequisites``,
  #2014), which apply in every environment, while any environment requires
  approval;
* a rollout schedule's activation (resuming included) and a manual stage
  advance, and changes to an active schedule or its stages, while production
  requires approval: schedules write production only.

Route handlers call this module right after their permission decision and
before their ``try``. Nothing in ``services/`` or in a scheduler calls it, so
the safety monitor, a superuser's rollback and a schedule's automatic stage
advance never wait. ``value_type`` is not gated: a differing one is refused
by the flag update as read-only (422), whatever the policy.

The policy is read from the database on every request and never cached. A
policy that cannot be read is an error, never "not required": with the tables
absent every route that reads it answers 500 and changes nothing.

"Differs" compares JSON text with sorted keys, the comparison the flag update
uses to decide what it writes (``feature_flag_service._json_text``), so
``true`` against ``1`` in a rule is a change, and a change this module calls
equal is one the update would not store.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Tuple

from fastapi import HTTPException, status
from sqlalchemy import bindparam, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Session, load_only

from backend.app.core.flag_environments import FLAG_ENVIRONMENTS, PRODUCTION
from backend.app.core.flag_values import BOOLEAN, VALUE_FIELDS, flag_value_type
from backend.app.core.permissions import (
    Action,
    can_act_on_feature_flag,
    can_approve_flag_change,
    can_cancel_flag_change,
    can_read_all_audit_logs,
)
from backend.app.models.feature_flag import FeatureFlag
from backend.app.models.flag_approval import FlagApprovalRequest, FlagEnvironmentPolicy
from backend.app.models.rollout_schedule import RolloutScheduleStatus
from backend.app.models.user import User
from backend.app.schemas.flag_approval import (
    FlagApprovalChangeSummary,
    FlagApprovalPercentageChange,
    FlagApprovalPresenceChange,
    FlagApprovalRequestItem,
    FlagApprovalRequestRead,
    FlagApprovalSwitchChange,
)
from backend.app.services.feature_flag_service import _json_text
from backend.app.services.flag_environment_service import (
    SETTING_FIELDS,
    effective_settings,
)

#: The fields of a change that decide what one environment serves. A change
#: to one of them in a protected environment waits for an approver.
SERVING_ENV_FIELDS: Tuple[str, ...] = SETTING_FIELDS

#: The fields of a flag update that apply in every environment at once. They
#: cannot be sent for approval yet, so they are refused while any environment
#: requires approval.
FLAG_LEVEL_FIELDS: Tuple[str, ...] = ("key", "on_value", "off_value")

#: When a rollout route is refused while production requires approval
#: (``rollout_schedules._require_update_on_flag(protected=...)``).
NEVER = "never"
IF_ACTIVE = "active"
ALWAYS = "always"
ROLLOUT_WHEN: Tuple[str, ...] = (NEVER, IF_ACTIVE, ALWAYS)

#: The fixed answer to a rollout route refused while production requires
#: approval.
ROLLOUT_REFUSED = (
    "Production requires approval for flag changes, so a rollout schedule cannot "
    "be activated, resumed, advanced by hand or changed while it is active. A "
    "superuser can turn approval off. Nothing was changed."
)

#: The first sentence of every refusal of a production change.
PRODUCTION_REQUIRES_APPROVAL = "Production requires approval for flag changes."


# ---------------------------------------------------------------------------
# The policy
# ---------------------------------------------------------------------------


def policies(db: Session) -> Dict[str, FlagEnvironmentPolicy]:
    """Every environment's stored policy row, by environment; read now."""
    return {row.environment: row for row in db.query(FlagEnvironmentPolicy).all()}


def protected_environments(db: Session) -> Tuple[str, ...]:
    """The environments that require approval for flag changes, in the fixed
    order (production first); read now, never cached."""
    rows = policies(db)
    return tuple(
        name
        for name in FLAG_ENVIRONMENTS
        if name in rows and rows[name].requires_approval
    )


def approver_role(rows: Dict[str, FlagEnvironmentPolicy], environment: str) -> str:
    """The approver role of *environment*'s stored policy, kept when approval
    is turned off; ``ADMIN`` with no row."""
    row = rows.get(environment)
    return DEFAULT_APPROVER_ROLE if row is None else row.approver_role


#: Who approves where no policy row names a role.
DEFAULT_APPROVER_ROLE = "ADMIN"


# ---------------------------------------------------------------------------
# The refusals' words
# ---------------------------------------------------------------------------


def production_refusal_text(flag_id: Any) -> str:
    """A change to production's serving settings, refused on a stable route."""
    return (
        f"{PRODUCTION_REQUIRES_APPROVAL} Request this change with PUT "
        f"/api/v1/feature-flags/{flag_id}/environments/production; it applies "
        "when an approver approves it. Nothing was changed."
    )


def flag_level_refusal_text(environments: Iterable[str]) -> str:
    """A change that applies in every environment, refused while *environments*
    require approval."""
    return (
        "A flag's key, values, prerequisites, archiving and deletion apply in every "
        "environment and cannot be sent for approval yet, so they are refused while an "
        f"environment requires approval ({', '.join(environments)}). A superuser "
        "can turn approval off. Nothing was changed."
    )


def create_refusal_text() -> str:
    """A create that would turn the new flag on in production."""
    return (
        f"{PRODUCTION_REQUIRES_APPROVAL} Create the flag off, then request turning "
        "it on there. Nothing was created."
    )


def pending_refusal_text(environment: str, request_id: Any) -> str:
    """A second change while one waits for approval (409)."""
    return (
        "This flag already has a change waiting for approval in "
        f"{environment} (approval request {request_id}). Nothing was changed."
    )


def approver_refusal_text(environment: str, role: str) -> str:
    """A decision by someone who may not approve in *environment* (403)."""
    who = "the DEVELOPER or ADMIN role" if role == "DEVELOPER" else "the ADMIN role"
    return (
        f"Only an approver for {environment} can approve or reject this change: "
        f"a user with {who}, or a superuser."
    )


#: The requester approving or rejecting their own change (403).
OWN_REQUEST_REFUSED = "You requested this change. Another approver must approve it."

#: Anyone but the requester or a superuser cancelling (403).
CANCEL_REFUSED = (
    "Only the user who requested this change, or a superuser, can cancel it."
)


def stale_refusal_text(environment: str) -> str:
    """An approval of a change whose environment changed since (409)."""
    return (
        f"This flag's settings in {environment} changed after the request was "
        "made, so the request failed and nothing was applied. Request the change "
        "again."
    )


def decided_refusal_text(request_status: str) -> str:
    """A decision on a request that is not pending (409)."""
    return f"This approval request is already {request_status}."


def _refused(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)


# ---------------------------------------------------------------------------
# What differs
# ---------------------------------------------------------------------------


def differs(sent: Any, stored: Any) -> bool:
    """Whether storing *sent* over *stored* changes the stored JSON."""
    return _json_text(sent) != _json_text(stored)


def changed_fields(
    sent: Dict[str, Any], current: Dict[str, Any], fields: Iterable[str]
) -> Tuple[str, ...]:
    """Those of *fields* that *sent* carries with a value other than *current*'s."""
    return tuple(
        name for name in fields if name in sent and differs(sent[name], current[name])
    )


# ---------------------------------------------------------------------------
# The stable routes
# ---------------------------------------------------------------------------


def refuse_status_change(db: Session, flag_id: Any) -> None:
    """activate, deactivate, toggle, enable and disable: refused while
    production requires approval, whatever the flag's status (a no-op too: the
    answer is decided without comparing, so nothing can overtake it)."""
    if PRODUCTION in protected_environments(db):
        raise _refused(production_refusal_text(flag_id))


def refuse_flag_level_change(db: Session) -> None:
    """A change that applies in every environment (a delete): refused while any
    environment requires approval."""
    protected = protected_environments(db)
    if protected:
        raise _refused(flag_level_refusal_text(protected))


def refuse_turned_on_create(db: Session, is_active: Optional[bool]) -> None:
    """A create sent ``is_active: true`` while production requires approval.
    A flag created off serves nothing, so it is created as before."""
    if is_active and PRODUCTION in protected_environments(db):
        raise _refused(create_refusal_text())


def refuse_stable_update(
    protected: Tuple[str, ...], flag: Any, sent: Dict[str, Any]
) -> None:
    """``PUT /feature-flags/{id}`` with *sent* (the fields the request set) on
    *flag*, the row the route locked.

    While any environment requires approval, a differing key or value is
    refused (a boolean flag's values are never written, so they never differ);
    while production does, a differing serving field. A request that mixes
    them with a name, description or tags is refused whole.
    """
    if not protected:
        return
    compared = FLAG_LEVEL_FIELDS
    if flag_value_type(flag) == BOOLEAN:
        compared = tuple(name for name in compared if name not in VALUE_FIELDS)
    stored = {name: getattr(flag, name, None) for name in compared}
    if changed_fields(sent, stored, compared):
        raise _refused(flag_level_refusal_text(protected))
    if PRODUCTION in protected and changed_fields(
        sent, effective_settings(flag, None, PRODUCTION), SERVING_ENV_FIELDS
    ):
        raise _refused(production_refusal_text(flag.id))


# ---------------------------------------------------------------------------
# Bulk toggle and the rollout routes
# ---------------------------------------------------------------------------


def bulk_refusal_text(
    protected: Tuple[str, ...], action: str, flag_id: Any
) -> Optional[str]:
    """The ``error`` of one flag of a bulk toggle, or None when it may proceed:
    enable and disable while production requires approval, archive while any
    environment does."""
    if action == "archive":
        return flag_level_refusal_text(protected) if protected else None
    if PRODUCTION in protected:
        return production_refusal_text(flag_id)
    return None


def refuse_rollout_change(db: Session, when: str, schedule: Any = None) -> None:
    """A rollout route's change, refused while production requires approval:
    always for activate and a manual advance (*when* ``ALWAYS``), and for a
    change to a schedule or its stages while the schedule is active
    (``IF_ACTIVE``). ``NEVER`` reads nothing."""
    if when not in ROLLOUT_WHEN:
        raise ValueError(f"not a rollout gate: {when!r}")
    if when == NEVER:
        return
    if PRODUCTION not in protected_environments(db):
        return
    if when == ALWAYS or _is_active(schedule):
        raise _refused(ROLLOUT_REFUSED)


def _is_active(schedule: Any) -> bool:
    value = getattr(getattr(schedule, "status", None), "value", None)
    if value is None:
        value = getattr(schedule, "status", None)
    return str(value).lower() == RolloutScheduleStatus.ACTIVE.value.lower()


# ---------------------------------------------------------------------------
# Approval requests: what a caller sees, and what an entry records
# ---------------------------------------------------------------------------


#: The fields of a change an audit entry names and never records.
NAMED_ONLY = ("targeting_rules", "split")


def request_audit(request: FlagApprovalRequest) -> Dict[str, Any]:
    """A request as its audit entries record it: its id, the environment (and
    the one a promotion copies from) and what the change sets. The rules and
    the split are named in ``changed_fields``, never recorded, as a setting's
    entry names them (``audit_changes``)."""
    changes: Dict[str, Any] = {}
    named = []
    for name in sorted(request.changes or {}):
        if name in NAMED_ONLY:
            named.append(name)
        else:
            changes[name] = request.changes[name]
    if named:
        changes["changed_fields"] = named
    recorded: Dict[str, Any] = {
        "approval_request": str(request.id),
        "environment": request.environment,
        "changes": changes,
    }
    if request.source_environment is not None:
        recorded["from"] = request.source_environment
    return recorded


def _switch(value: str) -> str:
    """SQL: *value* (a jsonb) as true or false; null for anything else."""
    return (
        f"CASE WHEN {value} = 'true'::jsonb THEN true "
        f"WHEN {value} = 'false'::jsonb THEN false END"
    )


def _percentage(value: str) -> str:
    """SQL: *value* (a jsonb) as a whole number from 0 to 100; null for
    anything else. The inner CASE runs only on a number, so no cast fails."""
    number = f"({value})::numeric"
    return (
        f"CASE WHEN jsonb_typeof({value}) = 'number' THEN "
        f"CASE WHEN {number} BETWEEN 0 AND 100 AND {number} = trunc({number}) "
        f"THEN {number}::integer END END"
    )


def _presence(value: str) -> str:
    """SQL: *value* (a jsonb, or null when absent) as ``none`` -- null, an
    empty list, or an object whose ``groups`` is an empty list -- or ``set``,
    as the dashboard names rules and splits."""
    return (
        f"CASE WHEN {value} IS NULL OR {value} = 'null'::jsonb "
        f"OR {value} = '[]'::jsonb OR {value} -> 'groups' = '[]'::jsonb "
        "THEN 'none' ELSE 'set' END"
    )


#: Each setting a summary covers: how the database reads one side of it, and
#: the summary's part for it.
SUMMARISED: Tuple[Tuple[str, Any, Any], ...] = (
    ("is_active", _switch, FlagApprovalSwitchChange),
    ("rollout_percentage", _percentage, FlagApprovalPercentageChange),
    ("targeting_rules", _presence, FlagApprovalPresenceChange),
    ("split", _presence, FlagApprovalPresenceChange),
)


def _summary_sql() -> str:
    """The statement that summarises requests' changes, by id.

    The inner query reads each row's ``changes`` and ``base`` once: ``#>
    '{}'`` (the whole value) fetches the stored value there, and ``OFFSET 0``
    keeps the planner from copying that expression into every expression of
    the outer query, which then all read the value already fetched. A bare
    column would be fetched again by each expression that reads it. A setting
    is changed when ``changes`` holds it with other JSON text than ``base``
    has (``jsonb`` text is key-sorted, as :func:`differs` compares). Only the
    summary's small values leave the database.
    """
    columns = ["r.id"]
    for name, side, _ in SUMMARISED:
        sent, stored = f"r.c -> '{name}'", f"r.b -> '{name}'"
        columns.append(
            f"(r.c ? '{name}' AND ({sent})::text IS DISTINCT FROM ({stored})::text) "
            f"AS {name}"
        )
        columns.append(f"{side(stored)} AS {name}_before")
        columns.append(f"{side(sent)} AS {name}_after")
    # The table's schema is POSTGRES_SCHEMA (the environment), so it is quoted
    # through the dialect, as the ORM and db/bootstrap.py quote it.
    table = postgresql.dialect().identifier_preparer.format_table(
        FlagApprovalRequest.__table__
    )
    return (
        "SELECT "  # nosec B608 - SUMMARISED's fixed text and the dialect-quoted table; ids are bound
        + ",\n  ".join(columns)
        + "\nFROM (SELECT id, changes #> '{}' AS c, base #> '{}' AS b FROM "  # nosec B608 - the table name is quoted through the dialect; ids are bound
        + table
        + " WHERE id IN :ids OFFSET 0) AS r"
    )


def change_summaries(
    db: Session, request_ids: Iterable[Any]
) -> Dict[str, FlagApprovalChangeSummary]:
    """The summary of each request's change, by its id as text.

    Computed by the database from the stored ``changes`` and ``base``, which
    this statement never fetches: a setting is summarised only when the
    request sends it with a value other than ``base``'s (the rule of
    :func:`changed_fields`), and a stored value of the wrong type reads as
    null.
    """
    ids = [str(request_id) for request_id in request_ids]
    if not ids:
        return {}
    statement = text(_summary_sql()).bindparams(
        bindparam("ids", expanding=True, type_=PG_UUID(as_uuid=False))
    )
    summaries = {}
    for row in db.execute(statement, {"ids": ids}).mappings():
        summaries[str(row["id"])] = FlagApprovalChangeSummary(
            **{
                name: (
                    part(before=row[f"{name}_before"], after=row[f"{name}_after"])
                    if row[name]
                    else None
                )
                for name, _, part in SUMMARISED
            }
        )
    return summaries


def read_requests(
    db: Session,
    requests: List[FlagApprovalRequest],
    caller: Any,
    *,
    listed: bool = False,
) -> List[FlagApprovalRequestItem]:
    """*requests* as *caller* may see them, in the order given: each with the
    summary of its change, and with ``changes`` and ``base`` too unless
    *listed* (as a list shows them; their rows need not have loaded either).

    A requester's id and email are shown to the requester, to whoever may read
    every audit entry (``can_read_all_audit_logs``), and to whoever may approve
    in that environment under its stored policy; a decider's to the decider
    and to whoever may read every audit entry. Everyone else reads null.
    """
    if not requests:
        return []
    flags = {
        flag.id: flag
        # Only what an answer reads of a flag: never its settings.
        for flag in db.query(FeatureFlag)
        .options(load_only(FeatureFlag.key, FeatureFlag.owner_id))
        .filter(FeatureFlag.id.in_({r.feature_flag_id for r in requests}))
    }
    people = {r.requested_by for r in requests} | {r.decided_by for r in requests}
    people.discard(None)
    emails = (
        {
            row.id: row.email
            for row in db.query(User.id, User.email).filter(User.id.in_(people))
        }
        if people
        else {}
    )
    rows = policies(db)
    reads_all = can_read_all_audit_logs(caller)
    summaries = change_summaries(db, [request.id for request in requests])
    return [
        _read(
            request,
            flags[request.feature_flag_id],
            caller,
            rows,
            emails,
            reads_all,
            summaries[str(request.id)],
            listed,
        )
        for request in requests
    ]


def _read(
    request: FlagApprovalRequest,
    flag: FeatureFlag,
    caller: Any,
    rows: Dict[str, FlagEnvironmentPolicy],
    emails: Dict[Any, str],
    reads_all: bool,
    summary: FlagApprovalChangeSummary,
    listed: bool,
) -> FlagApprovalRequestItem:
    role = approver_role(rows, request.environment)
    caller_id = str(getattr(caller, "id", None))

    def is_caller(user_id: Any) -> bool:
        return user_id is not None and str(user_id) == caller_id

    show_requester = (
        reads_all
        or is_caller(request.requested_by)
        or can_approve_flag_change(caller, role, None)
    )
    show_decider = reads_all or is_caller(request.decided_by)
    pending = request.status == "pending"
    if listed:
        model, settings = FlagApprovalRequestItem, {}
    else:
        model = FlagApprovalRequestRead
        settings = {"changes": request.changes, "base": request.base}
    return model(
        id=request.id,
        feature_flag_id=request.feature_flag_id,
        flag_key=flag.key,
        environment=request.environment,
        source_environment=request.source_environment,
        summary=summary,
        **settings,
        status=request.status,
        requested_by=request.requested_by if show_requester else None,
        requested_by_email=emails.get(request.requested_by) if show_requester else None,
        requested_at=request.created_at,
        decided_by=request.decided_by if show_decider else None,
        decided_by_email=emails.get(request.decided_by) if show_decider else None,
        decided_at=request.decided_at,
        decision_comment=request.decision_comment,
        can_approve=pending
        and can_act_on_feature_flag(caller, flag.owner_id, Action.UPDATE)
        and can_approve_flag_change(caller, role, request.requested_by),
        can_cancel=pending and can_cancel_flag_change(caller, request.requested_by),
    )
