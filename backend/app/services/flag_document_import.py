"""
Importing a flag document (#2216, beta): ``POST /api/v1/feature-flags/import``.

The document is format 1 (``backend.app.schemas.flag_document``), the file
``GET /api/v1/export/flags`` writes. :func:`run_import` reads it in two steps.

1. **The whole document** (pure, before anything is read or locked):
   :func:`flag_document.read_document`'s bounds, then every level's structure,
   then each id and key once. Any of these refuses the document as a whole:
   :class:`DocumentRefused`, which the route answers 422, listing at most
   :data:`MAX_LISTED_PROBLEMS` places and counting the rest.
2. **Each item**, in one transaction, in this order:

   * ``lock_timeout`` to :data:`LOCK_TIMEOUT`, by ``set_config(..., true)``
     (the value bound; it ends with the transaction, as ``SET LOCAL``);
   * the advisory lock every prerequisite write takes
     (``flag_prerequisite_writes.WRITE_LOCK``), before any row lock;
   * the flags the document names, by key (``BY_KEY``), ``FOR NO KEY
     UPDATE``; its segments, by id, likewise; the segments its rules name
     besides, ``FOR SHARE``; the flags its prerequisites name besides, ``FOR
     KEY SHARE``. Every lock is taken before the first savepoint, and
     everything a decision reads is read after them;
   * which environments require approval for flag changes, read once;
   * each segment, then each flag, decided: ``create``, ``replace``,
     ``unchanged``, ``skip`` or ``refuse``, with the validators a create runs,
     the references against what this installation will hold, the
     prerequisites and the graph over the final lists, the permission for
     that item, and what an environment that requires approval refuses
     (:func:`_approval_reasons`: an import cannot be sent for approval);
   * each item written in its own savepoint, flushed, and its audit entries
     written by the route's ``record`` callbacks in the same transaction; a
     refusal from the database (a key or an id taken meanwhile) refuses that
     item, ``invalid``;
   * every item written read back and compared with the document, as the
     export would write it (:func:`flag_document.canonical_json`): a
     difference answers 500 and nothing is kept;
   * a dry run, or any ``refuse``, rolls back; otherwise it commits.

A dry run and an apply take the same path, so they list the same rows; a dry
run's session refuses to commit (a ``before_commit`` listener). An audit entry
that cannot be written, a deadlock, a lock or statement timeout: each is
raised as it is, and the route answers 500 with nothing changed.

Nothing is deleted or renamed. The owner of a created flag or segment and the
actor of every entry are the caller, never the document. A message names a
field, a validated key or id, or a number; never a value, a member id or a
name from the document.
"""

from __future__ import annotations

import dataclasses
import uuid
from datetime import datetime, timezone
from typing import (
    Any,
    Callable,
    Dict,
    List,
    Mapping,
    Optional,
    Sequence,
    Set,
    Tuple,
)

from sqlalchemy import delete, event, func, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from backend.app.api.flag_approval_gate import (
    FLAG_LEVEL_FIELDS,
    SERVING_ENV_FIELDS,
    flag_level_refusal_text,
    protected_environments,
)
from backend.app.core.flag_environments import (
    FLAG_ENVIRONMENTS,
    NON_PRODUCTION,
    PRODUCTION,
    flag_in_environment,
)
from backend.app.core.flag_prerequisites import ON, VALUE
from backend.app.core.flag_values import stored_values
from backend.app.core.targeting_adapter import (
    TargetingRulesError,
    normalise_targeting_rules,
    validate_segment_rules,
)
from backend.app.models.audit_log import EntityType
from backend.app.models.feature_flag import (
    FeatureFlag,
    FeatureFlagStatus,
    FlagEnvironmentSetting,
    flag_status_name,
)
from backend.app.models.flag_prerequisite import FlagPrerequisite
from backend.app.models.rollout_schedule import RolloutSchedule, RolloutScheduleStatus
from backend.app.models.safety import SafetyRollbackRecord
from backend.app.models.segment import (
    Segment,
    SegmentKind,
    SegmentMember,
    SegmentStatus,
)
from backend.app.schemas.flag_document import (
    MAX_LISTED_PROBLEMS,
    MAX_LISTED_REASONS,
    SOURCE_TOOL,
)
from backend.app.schemas.segment import MAX_MEMBER_ID_LENGTH
from backend.app.schemas.storable_text import contains_unstorable_text
from backend.app.services.audit_service import audit_snapshot, name_only_fingerprint
from backend.app.services.feature_flag_service import (
    JSON_FIELDS,
    _json_text,
    _store_changed_json,
)
from backend.app.services.flag_document import (
    INVALID,
    REASON_CODES,
    Budget,
    DocumentCheck,
    Entry,
    Reasons,
    _flag_entry,
    _segment_entry,
    check_flag,
    named_key,
    read_document,
    segment_entry_reasons,
    segment_ids_named,
    stand_in,
)
from backend.app.services.flag_environment_service import NOT_CONFIGURED, SETTING_FIELDS
from backend.app.services.flag_prerequisite_writes import (
    BY_KEY,
    WRITE_LOCK,
    _audited,
    _same,
    entry,
)
from backend.app.services.sdk_ruleset import BUCKETING, SPLIT_BUCKETING, canonical_json
from backend.app.services.segment_membership import segment_references

# ---------------------------------------------------------------------------
# Names: permanent from the release that ships the import
# ---------------------------------------------------------------------------

DRY_RUN = "dry_run"
APPLY = "apply"
MODES = (DRY_RUN, APPLY)

CREATE = "create"
REPLACE = "replace"
UNCHANGED = "unchanged"
SKIP = "skip"
REFUSE = "refuse"
ACTIONS = (CREATE, REPLACE, UNCHANGED, SKIP, REFUSE)

#: A flag's ``value_type`` or ``archived``, or a segment's ``kind`` or
#: ``status``, differs from the stored one.
CANNOT_CHANGE = "cannot_change"
#: The segment's id is an archived segment's here.
SEGMENT_ARCHIVED = "segment_archived"
#: A replace of a flag with an ACTIVE rollout schedule.
SCHEDULE_ACTIVE = "schedule_active"
#: The caller may not create or change this item.
NOT_PERMITTED = "not_permitted"
#: An environment requires approval for flag changes, and an import cannot be
#: sent for approval (#2013).
APPROVAL_REQUIRED = "approval_required"

#: Every code an import's row can be refused with.
IMPORT_REASON_CODES = REASON_CODES | {
    CANNOT_CHANGE,
    SEGMENT_ARCHIVED,
    SCHEDULE_ACTIVE,
    NOT_PERMITTED,
    APPROVAL_REQUIRED,
}


def import_refusal_text(environment: str, *, stored_on: Optional[bool]) -> str:
    """A created flag on in *environment*, or a replace that changes what it
    serves, while *environment* requires approval. *stored_on* names the case:

    * ``None``, a created flag: it can be imported off, then turned on there
      by request;
    * ``True``, a replace of a flag stored and on there: importing it off
      would change what it serves too, so the change is requested on the
      flag's own route, which holds it for an approver;
    * ``False``, a replace of a flag stored off there, kept off or turned on:
      importing it off does not help, since the replace is refused whenever a
      serving field changes, so the change is requested on that route too."""
    named = environment.capitalize()
    refused = (
        f"{named} requires approval for flag changes, and an import cannot be "
        "sent for approval."
    )
    if stored_on is None:
        return (
            f"{refused} Import the flag off in {named} and request turning it on "
            "there, or ask a superuser to turn approval off for the import."
        )
    if stored_on:
        return (
            f"{refused} The flag is on in {named}: request this change with PUT "
            f"/api/v1/feature-flags/{{flag_id}}/environments/{environment}, which "
            "applies it when an approver approves it, or ask a superuser to turn "
            "approval off for the import."
        )
    return (
        f"{refused} Request this change with PUT "
        f"/api/v1/feature-flags/{{flag_id}}/environments/{environment}, which "
        "applies it when an approver approves it, or ask a superuser to turn "
        "approval off for the import."
    )


def segment_refusal_text(environments: Sequence[str]) -> str:
    """A change to an existing segment, refused while *environments* require
    approval: a segment applies in every environment."""
    return (
        "An import does not change an existing segment while an environment "
        f"requires approval ({', '.join(environments)}): a segment applies in "
        "every environment, and an import cannot send a change for approval. A "
        "superuser can turn approval off. Nothing was changed."
    )


REBUCKETING = "rebucketing"
TURNS_ON = "turns_on"
RAISES_ROLLOUT = "raises_rollout"
PATTERN = "pattern"
CONVERTED = "converted"
NAME_EXISTS = "name_exists"
USED_BY_OTHER_FLAGS = "used_by_other_flags"
MEMBERS_ADDED = "members_added"
WARNING_CODES = frozenset(
    {
        REBUCKETING,
        TURNS_ON,
        RAISES_ROLLOUT,
        PATTERN,
        CONVERTED,
        NAME_EXISTS,
        USED_BY_OTHER_FLAGS,
        MEMBERS_ADDED,
    }
)

#: The 409's ``code``: an apply with a refused row, nothing written.
IMPORT_REFUSED = "import_refused"
IMPORT_REFUSED_MESSAGE = (
    "Nothing was imported: some rows are refused, and an import is applied "
    "whole or not at all. Each refused row says why."
)
#: The whole-document refusal of a ``format_version`` this release does not read.
FORMAT_VERSION_UNKNOWN = "format_version_unknown"
#: The last entry of a whole-document refusal that lists only some places.
MORE_PROBLEMS = "more_problems"

#: How long a lock is waited for, the dry run's included
#: (``experiments.py``'s ``EXPERIMENT_ROW_LOCK_TIMEOUT``).
LOCK_TIMEOUT = "5s"

#: The ``invalid`` sentence of an item the database refused when it was
#: written: a key or an id another request took meanwhile.
TAKEN_MEANWHILE = (
    "another request stored a flag or segment with this key or id while this "
    "import ran; run the import again"
)
#: The ``invalid`` sentence of a flag whose prerequisites could not be stored
#: because a flag they name was refused.
REQUIRES_A_REFUSED_FLAG = (
    "prerequisites: a flag they name is refused, so they cannot be stored"
)


class DocumentRefused(Exception):
    """The document as a whole is refused: the route's 422. ``entries`` are
    in the shape of every 422's ``detail``."""

    def __init__(self, entries: List[Dict[str, Any]]) -> None:
        super().__init__("the document is refused")
        self.entries = entries


class ImportNotStored(Exception):
    """What was written does not read back as the document: nothing is kept,
    and the route answers 500."""

    def __init__(self) -> None:
        super().__init__("an imported item did not read back as written")


class DryRunCommit(Exception):
    """A dry run's session was asked to commit."""

    def __init__(self) -> None:
        super().__init__("a dry run commits nothing")


@dataclasses.dataclass(frozen=True)
class Permissions:
    """The caller's permission for each kind of change, decided by the route
    (``can_act_on_feature_flag``, ``check_permission``)."""

    create_flag: Callable[[], bool]
    change_flag: Callable[[Any], bool]
    create_segment: Callable[[], bool]
    change_segment: Callable[[], bool]


@dataclasses.dataclass(frozen=True)
class Records:
    """The route's audit writers, each in the item's own transaction:

    * ``flag_created(flag)``;
    * ``flag_replaced(flag, before)``, *before* from :func:`flag_snapshot`;
    * ``environment_changed(flag, environment, before, after)``, each from
      ``flag_environment_service.audit_setting``;
    * ``prerequisites_changed(flag, old, new)``, as ``audit_changes`` gives them;
    * ``segment_created(segment, members)``, *members* a count or None;
    * ``segment_replaced(segment, before, members)``, *before* from
      ``audit_snapshot``, *members* ``(before, after)`` counts or None.
    """

    flag_created: Callable[..., None]
    flag_replaced: Callable[..., None]
    environment_changed: Callable[..., None]
    prerequisites_changed: Callable[..., None]
    segment_created: Callable[..., None]
    segment_replaced: Callable[..., None]


@dataclasses.dataclass
class Outcome:
    """What :func:`run_import` did."""

    report: Dict[str, Any]
    #: Whether a row is refused (an apply then answers 409).
    refused: bool


def flag_snapshot(flag: Any) -> Dict[str, Any]:
    """A flag's audit snapshot, with its ``tags`` named only (never stored)."""
    return {
        **audit_snapshot(EntityType.FEATURE_FLAG, flag),
        "#tags": name_only_fingerprint(flag.tags),
    }


# ---------------------------------------------------------------------------
# The whole document: 422
# ---------------------------------------------------------------------------


def _format_version_sentence(version: int) -> str:
    named = f"{version}" if abs(version) < 10**9 else "another"
    return (
        f"This document is format_version {named}; this installation reads "
        "format_version 1. It was written by a later release: upgrade this "
        "installation first."
    )


def _entry_loc(kind: str, index: int, path: Sequence[Any]) -> List[Any]:
    return ["body", f"{kind}s", index, *path]


def whole_document_entries(check: DocumentCheck, document: Any) -> List[Dict[str, Any]]:
    """The 422's ``detail``: each place the document as a whole is refused at,
    ``{"type", "loc", "msg"}``, the document's own first, then each segment's
    and flag's in their order; past :data:`MAX_LISTED_PROBLEMS`, one last
    ``more_problems`` entry counts the rest."""
    entries: List[Dict[str, Any]] = []
    more = 0

    def add(kind: str, loc: List[Any], msg: str) -> None:
        nonlocal more
        if len(entries) < MAX_LISTED_PROBLEMS:
            entries.append({"type": kind, "loc": loc, "msg": msg})
        else:
            more += 1

    version = document.get("format_version") if isinstance(document, Mapping) else None
    for found in check.own.listed:
        if found.code in ("too_many_flags", "too_many_segments", "too_many_members"):
            where = "flags" if found.code == "too_many_flags" else "segments"
            add(found.code, ["body", where], found.text)
        elif found.path[:1] == ("format_version",) and type(version) is int:
            add(
                FORMAT_VERSION_UNKNOWN,
                ["body", "format_version"],
                _format_version_sentence(version),
            )
        else:
            add(found.kind or found.code, ["body", *found.path], found.text)
    more += check.own.more
    for item in check.entries():
        for found in item.structure.listed:
            add(
                found.kind or found.code,
                _entry_loc(item.kind, item.index, found.path),
                found.text,
            )
        more += item.structure.more
        if item.first is not None:
            field = "id" if item.kind == "segment" else "key"
            code = "duplicate_id" if item.kind == "segment" else "duplicate_key"
            add(
                code,
                _entry_loc(item.kind, item.index, [field]),
                f"the same {field} as {item.kind}s[{item.first}]",
            )
    if more:
        entries.append(
            {"type": MORE_PROBLEMS, "loc": ["body"], "msg": f"{more:,} more"}
        )
    return entries


# ---------------------------------------------------------------------------
# What the installation holds: locked, then read
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class Installed:
    """What the decisions read, all of it after the locks."""

    flags: Dict[str, FeatureFlag]  # the document's keys that exist here
    outside: Dict[str, FeatureFlag]  # the flags its prerequisites name besides
    side_rows: Dict[Any, Dict[str, FlagEnvironmentSetting]]  # by flag id
    lists: Dict[Any, List[Dict[str, Any]]]  # by flag id, as stored, by key
    graph: Dict[str, List[str]]  # every stored list, by key
    segments: Dict[str, Segment]  # the document's ids that exist here
    named_segments: Dict[str, Segment]  # the segments its rules name besides
    members: Dict[str, List[str]]  # the stored members of its ID lists, by id
    scheduled: Set[Any]  # flag ids with an ACTIVE rollout schedule
    rollbacks: Dict[Any, Any]  # flag id: its last safety rollback
    segment_names: Set[str]  # the names of segments here that are not archived


def _lock_and_read(db: Session, check: DocumentCheck) -> Installed:
    keys = sorted(item.name for item in check.flags if item.name is not None)
    flags = (
        {
            flag.key: flag
            for flag in db.query(FeatureFlag)
            .filter(FeatureFlag.key.in_(keys))
            .order_by(BY_KEY)
            .populate_existing()
            .with_for_update(key_share=True)
        }
        if keys
        else {}
    )

    ids = sorted(item.name for item in check.segments if item.name is not None)
    segments = (
        {
            str(segment.id): segment
            for segment in db.query(Segment)
            .filter(Segment.id.in_([uuid.UUID(sid) for sid in ids]))
            .order_by(Segment.id)
            .populate_existing()
            .with_for_update(key_share=True)
        }
        if ids
        else {}
    )

    named: Set[str] = set()
    required: Set[str] = set()
    for item in check.flags:
        if item.found is not None:
            named |= segment_ids_named(item.found)
            required |= {sent["key"] for sent in item.found["prerequisites"]}
    named -= set(ids)
    required -= set(keys)
    named_segments = (
        {
            str(segment.id): segment
            for segment in db.query(Segment)
            .filter(Segment.id.in_([uuid.UUID(sid) for sid in sorted(named)]))
            .order_by(Segment.id)
            .populate_existing()
            .with_for_update(read=True)
        }
        if named
        else {}
    )
    outside = (
        {
            flag.key: flag
            for flag in db.query(FeatureFlag)
            .filter(FeatureFlag.key.in_(sorted(required)))
            .order_by(BY_KEY)
            .populate_existing()
            .with_for_update(key_share=True, read=True)
        }
        if required
        else {}
    )

    # Every lock is held; from here on, reads only.
    flag_ids = [flag.id for flag in (*flags.values(), *outside.values())]
    side_rows: Dict[Any, Dict[str, FlagEnvironmentSetting]] = {}
    if flag_ids:
        for row in (
            db.query(FlagEnvironmentSetting)
            .filter(FlagEnvironmentSetting.feature_flag_id.in_(flag_ids))
            .populate_existing()
        ):
            side_rows.setdefault(row.feature_flag_id, {})[row.environment] = row

    key_of = dict(db.execute(select(FeatureFlag.id, FeatureFlag.key)).all())
    graph: Dict[str, List[str]] = {}
    lists: Dict[Any, List[Dict[str, Any]]] = {}
    for flag_id, required_id, requirement, value in db.execute(
        select(
            FlagPrerequisite.feature_flag_id,
            FlagPrerequisite.prerequisite_flag_id,
            FlagPrerequisite.requirement,
            FlagPrerequisite.required_value,
        )
    ):
        graph.setdefault(key_of.get(flag_id), []).append(key_of.get(required_id))
        lists.setdefault(flag_id, []).append(
            entry(key_of.get(required_id), requirement, value)
        )
    for stored in lists.values():
        stored.sort(key=lambda item: str(item["key"]))

    list_ids = [
        segment.id
        for segment in segments.values()
        if segment.kind == SegmentKind.ID_LIST.value
    ]
    members: Dict[str, List[str]] = {}
    if list_ids:
        for segment_id, member_id in db.execute(
            select(SegmentMember.segment_id, SegmentMember.member_id).where(
                SegmentMember.segment_id.in_(list_ids)
            )
        ):
            members.setdefault(str(segment_id), []).append(member_id)

    matched = [flag.id for flag in flags.values()]
    scheduled: Set[Any] = set()
    rollbacks: Dict[Any, Any] = {}
    if matched:
        scheduled = set(
            db.scalars(
                select(RolloutSchedule.feature_flag_id).where(
                    RolloutSchedule.feature_flag_id.in_(matched),
                    RolloutSchedule.status == RolloutScheduleStatus.ACTIVE,
                )
            )
        )
        for record in db.execute(
            select(
                SafetyRollbackRecord.feature_flag_id,
                SafetyRollbackRecord.previous_percentage,
                SafetyRollbackRecord.target_percentage,
                SafetyRollbackRecord.created_at,
            )
            .where(
                SafetyRollbackRecord.feature_flag_id.in_(matched),
                SafetyRollbackRecord.success.is_(True),
            )
            .order_by(
                SafetyRollbackRecord.feature_flag_id,
                SafetyRollbackRecord.created_at.desc(),
            )
        ):
            rollbacks.setdefault(record.feature_flag_id, record)

    # Only names the database can compare: one with NUL or an unpaired
    # surrogate is refused by the segment's own check, never looked up.
    new_names = [
        item.found["name"]
        for item in check.segments
        if item.found is not None
        and item.name not in segments
        and not contains_unstorable_text(item.found["name"])
    ]
    segment_names: Set[str] = set()
    if new_names:
        segment_names = set(
            db.scalars(
                select(Segment.name).where(
                    Segment.name.in_(new_names),
                    Segment.status != SegmentStatus.ARCHIVED,
                )
            )
        )
    return Installed(
        flags=flags,
        outside=outside,
        side_rows=side_rows,
        lists=lists,
        graph=graph,
        segments=segments,
        named_segments=named_segments,
        members=members,
        scheduled=scheduled,
        rollbacks=rollbacks,
        segment_names=segment_names,
    )


# ---------------------------------------------------------------------------
# Deciding
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class Row:
    """One row of the answer, and what writing it needs."""

    item: Entry
    action: str
    stored: Any = None
    desired: Optional[Dict[str, Any]] = None
    changes: List[str] = dataclasses.field(default_factory=list)
    warnings: List[Tuple[str, str]] = dataclasses.field(default_factory=list)
    #: Set once it was written (its new row's id).
    written: bool = False
    #: Why the caller may not write it, when they may not: the row then says
    #: only that (no changes, no warnings, no other reason).
    denied: Optional[str] = None
    #: The reasons that come from what is stored here (archived, a kind,
    #: status, value type or archiving that differs, an active schedule, an
    #: environment that requires approval), built on a budget of their own:
    #: they join the row's reasons, and draw on the document's budget, only
    #: once the row is known not to be denied (:func:`_with_held`).
    held: Reasons = dataclasses.field(default_factory=lambda: Reasons(Budget()))


def _status_text(status: Any) -> str:
    return str(getattr(status, "value", status)).lower()


def desired_flag(found: Mapping[str, Any]) -> Dict[str, Any]:
    """A flag's entry as the export would write it once imported: its
    prerequisites by key, every other field as sent."""
    return {
        **found,
        "prerequisites": sorted(found["prerequisites"], key=lambda item: item["key"]),
    }


def desired_segment(found: Mapping[str, Any]) -> Dict[str, Any]:
    return dict(found)


def _stored_flag_entry(installed: Installed, flag: FeatureFlag) -> Dict[str, Any]:
    side = installed.side_rows.get(flag.id, {})
    by_environment = {(flag.id, name): row for name, row in side.items()}
    return _flag_entry(flag, by_environment, installed.lists.get(flag.id, []))


def _stored_segment_entry(installed: Installed, segment: Segment) -> Dict[str, Any]:
    return _segment_entry(segment, installed.members.get(str(segment.id), ()))


def _differences(stored: Mapping[str, Any], desired: Mapping[str, Any]) -> List[str]:
    """The fields of *desired* that differ from *stored*, by name; an
    environment's by ``environments.<name>.<field>``."""
    changed = []
    for name in sorted(desired):
        if name == "environments":
            for environment in FLAG_ENVIRONMENTS:
                for field in SETTING_FIELDS:
                    old = stored[name][environment][field]
                    new = desired[name][environment][field]
                    if canonical_json(old) != canonical_json(new):
                        changed.append(f"environments.{environment}.{field}")
        elif canonical_json(stored.get(name)) != canonical_json(desired.get(name)):
            changed.append(name)
    return changed


def _is_rebucketed(found: Mapping[str, Any]) -> List[str]:
    """The environments where a flag places users in a percentage (1 to 99,
    of the flag or a rule) or a split."""
    places = []
    for name in FLAG_ENVIRONMENTS:
        settings = found["environments"][name]
        percentages = [
            settings["rollout_percentage"],
            *_rule_percentages(settings["targeting_rules"]),
        ]
        if settings["split"] or any(
            isinstance(p, (int, float)) and 0 < p < 100 for p in percentages
        ):
            places.append(name)
    return places


def _rule_percentages(rules: Any) -> List[Any]:
    if isinstance(rules, list):
        return [rule.get("percentage", 100) for rule in rules if isinstance(rule, dict)]
    try:
        native = normalise_targeting_rules(rules) if isinstance(rules, dict) else None
    except Exception:
        return []
    if native is None:
        return []
    found = [rule.rollout_percentage for rule in native.rules]
    if native.default_rule is not None:
        found.append(native.default_rule.rollout_percentage)
    return found


def _has_pattern(rules: Any) -> bool:
    try:
        native = normalise_targeting_rules(rules) if isinstance(rules, dict) else None
    except Exception:
        return False
    if native is None:
        return False
    roots = [rule.rule for rule in native.rules]
    if native.default_rule is not None:
        roots.append(native.default_rule.rule)
    stack = list(roots)
    while stack:
        group = stack.pop()
        if any(
            getattr(c.operator, "value", c.operator) == "match_regex"
            for c in group.conditions
        ):
            return True
        stack.extend(group.groups or [])
    return False


def _rollback_sentence(record: Any) -> str:
    if record is None:
        return ""
    day = (
        record.created_at.date().isoformat() if record.created_at else "an earlier day"
    )
    return (
        f" The last safety rollback of this flag, on {day}, lowered it from "
        f"{int(record.previous_percentage)}% to {int(record.target_percentage)}%."
    )


def _flag_warnings(
    row: Row, installed: Installed, rebucketed: bool, foreign: bool
) -> None:
    found = row.item.found
    if rebucketed:
        places = _is_rebucketed(found)
        if places:
            row.warnings.append(
                (
                    REBUCKETING,
                    "Not the same users: the document places users in percentages "
                    "and splits with another function than this installation, so "
                    f"in {', '.join(places)} this flag reaches other users than "
                    "where the document was written.",
                )
            )
    if foreign:
        places = [
            name
            for name in FLAG_ENVIRONMENTS
            if _has_pattern(found["environments"][name]["targeting_rules"])
        ]
        if places:
            row.warnings.append(
                (
                    PATTERN,
                    f"A rule in {', '.join(places)} uses a pattern. Controlvar reads "
                    "patterns as RE2, and the tool that wrote the document may not: "
                    "check it with a user you know.",
                )
            )
    if row.action != REPLACE:
        return
    flag = row.stored
    rollback = _rollback_sentence(installed.rollbacks.get(flag.id))
    side = installed.side_rows.get(flag.id, {})
    for name in FLAG_ENVIRONMENTS:
        now = flag_in_environment(
            flag, side.get(name) if name != PRODUCTION else None, name
        )
        was_on = flag_status_name(now.status) == FeatureFlagStatus.ACTIVE.value
        sent = found["environments"][name]
        if sent["is_active"] and not was_on:
            row.warnings.append(
                (
                    TURNS_ON,
                    f"This flag is off in {name} now and the document has it on: "
                    f"the import turns it on for users.{rollback}",
                )
            )
        if not sent["is_active"]:
            continue
        before = [now.rollout_percentage, *_rule_percentages(now.targeting_rules)]
        after = [
            sent["rollout_percentage"],
            *_rule_percentages(sent["targeting_rules"]),
        ]
        raised = [
            (old, new)
            for old, new in zip([*before, *[0] * len(after)], after)
            if isinstance(new, (int, float))
            and isinstance(old, (int, float))
            and new > old
        ]
        if raised:
            old, new = raised[0]
            row.warnings.append(
                (
                    RAISES_ROLLOUT,
                    f"In {name} the import raises a percentage from {int(old)}% to "
                    f"{int(new)}%.{rollback}",
                )
            )


def _segment_warnings(
    row: Row, installed: Installed, document_keys: Set[str], db: Session
) -> None:
    found = row.item.found
    if row.action == CREATE and found["name"] in installed.segment_names:
        row.warnings.append(
            (
                NAME_EXISTS,
                "Another segment here has this name; segments are told apart by id.",
            )
        )
    if row.action != REPLACE:
        return
    users, _experiments = segment_references(db, row.item.name)
    others = [flag["key"] for flag in users if flag["key"] not in document_keys]
    if others:
        named = [named_key(key) for key in others[:MAX_LISTED_REASONS]]
        rest = len(others) - len(named)
        tail = f" and {rest:,} more" if rest else ""
        row.warnings.append(
            (
                USED_BY_OTHER_FLAGS,
                "Flags not in the document use this segment, so the replace changes "
                f"who gets them too: {', '.join(named)}{tail}.",
            )
        )
    if found["kind"] == SegmentKind.ID_LIST.value:
        stored = set(installed.members.get(row.item.name, ()))
        added = sum(1 for member in found["members"] if member not in stored)
        if added:
            row.warnings.append(
                (
                    MEMBERS_ADDED,
                    f"The replace adds {added:,} ID{'' if added == 1 else 's'} to "
                    "this list.",
                )
            )


def _decide_segment(
    item: Entry, installed: Installed, replace_existing: bool, permissions: Permissions
) -> Row:
    found = item.found
    stored = installed.segments.get(item.name) if item.name is not None else None
    desired = desired_segment(found)
    segment_entry_reasons(found, item.reasons)
    if stored is not None and _status_text(stored.status) == "archived":
        row = Row(item, REFUSE, stored, desired)
        row.held.reason(
            SEGMENT_ARCHIVED,
            "id: an archived segment here has this id, and an import does not "
            "change an archived segment",
        )
        if not permissions.change_segment():
            row.denied = NOT_PERMITTED_SEGMENT_UPDATE
        return row
    if stored is None:
        row = Row(item, CREATE, None, desired)
    else:
        current = _stored_segment_entry(installed, stored)
        if canonical_json(current) == canonical_json(desired):
            row = Row(item, UNCHANGED, stored, desired)
        else:
            row = Row(
                item,
                REPLACE if replace_existing else SKIP,
                stored,
                desired,
                changes=_differences(current, desired),
            )
            if replace_existing:
                for field in ("kind", "status"):
                    if current[field] != desired[field]:
                        row.held.reason(
                            CANNOT_CHANGE,
                            f"{field}: a segment's {field} is not changed by an import",
                        )
    if row.action == CREATE and not permissions.create_segment():
        row.denied = NOT_PERMITTED_SEGMENT_CREATE
    elif row.action in (REPLACE, SKIP) and not permissions.change_segment():
        row.denied = NOT_PERMITTED_SEGMENT_UPDATE
    return row


NOT_PERMITTED_FLAG_CREATE = (
    "creating a flag needs the permission to create feature flags"
)
NOT_PERMITTED_FLAG_UPDATE = "replacing this flag needs the permission to change it"
NOT_PERMITTED_SEGMENT_CREATE = (
    "creating a segment needs the permission to create experiments"
)
NOT_PERMITTED_SEGMENT_UPDATE = (
    "replacing a segment needs the permission to change experiments"
)


def _decide_flag(item: Entry, installed: Installed, replace_existing: bool) -> Row:
    found = item.found
    stored = installed.flags.get(item.name) if item.name is not None else None
    desired = desired_flag(found)
    if stored is None:
        return Row(item, CREATE, None, desired)
    current = _stored_flag_entry(installed, stored)
    if canonical_json(current) == canonical_json(desired):
        return Row(item, UNCHANGED, stored, desired)
    row = Row(
        item,
        REPLACE if replace_existing else SKIP,
        stored,
        desired,
        changes=_differences(current, desired),
    )
    if not replace_existing:
        return row
    if current["value_type"] != desired["value_type"]:
        row.held.reason(
            CANNOT_CHANGE, "value_type: a flag's value type is not changed by an import"
        )
    if current["archived"] != desired["archived"]:
        row.held.reason(
            CANNOT_CHANGE,
            "archived: an import does not archive or unarchive a flag",
        )
    if stored.id in installed.scheduled:
        row.held.reason(
            SCHEDULE_ACTIVE,
            "the flag has an active rollout schedule: pause or cancel it first",
        )
    return row


#: A flag's fields that apply in every environment at once: refused while any
#: environment requires approval, as on the flag routes.
_EVERY_ENVIRONMENT = (*FLAG_LEVEL_FIELDS, "archived", "prerequisites")


def _approval_reasons(row: Row, protected: Tuple[str, ...]) -> None:
    """What an environment that requires approval refuses of *row*, into its
    held reasons; an import cannot be sent for approval, so nothing is held:

    * a created flag that is on in a protected environment, and a replace
      that changes what one serves (``SERVING_ENV_FIELDS``);
    * while any environment is protected, a replace that changes a field that
      applies in every environment (``FLAG_LEVEL_FIELDS``, ``archived``, the
      prerequisites), a created flag that requires other flags, and any
      change to an existing segment.

    *protected* is ``protected_environments``, read once in the import's
    transaction; with none, nothing is refused."""
    if not protected or row.action not in (CREATE, REPLACE):
        return
    if row.item.kind == "segment":
        if row.action == REPLACE:
            row.held.reason(APPROVAL_REQUIRED, segment_refusal_text(protected))
        return
    environments = row.desired["environments"]
    changed = set(row.changes)
    if row.action == CREATE:
        serving = [name for name in protected if environments[name]["is_active"]]
        every = bool(row.desired["prerequisites"])
    else:
        serving = [
            name
            for name in protected
            if any(
                f"environments.{name}.{field}" in changed
                for field in SERVING_ENV_FIELDS
            )
        ]
        every = any(name in changed for name in _EVERY_ENVIRONMENT)
    for name in serving:
        # None for a created flag. For a replace, whether it is stored and on
        # there: is_active changed exactly when the document's differs from
        # the stored one.
        stored_on = (
            None
            if row.action == CREATE
            else (
                environments[name]["is_active"]
                != (f"environments.{name}.is_active" in changed)
            )
        )
        row.held.reason(
            APPROVAL_REQUIRED, import_refusal_text(name, stored_on=stored_on)
        )
    if every:
        row.held.reason(APPROVAL_REQUIRED, flag_level_refusal_text(protected))


def _with_held(budget: Budget, row: Row) -> None:
    """*row*'s held reasons joined to its own, on the document's budget, in the
    order they were found: a segment's after its entry's, a flag's before."""
    if not row.held:
        return
    own = row.item.reasons
    budget.left += len(own.listed)
    joined = Reasons(budget)
    first, then = (own, row.held) if row.item.kind == "segment" else (row.held, own)
    for found in (*first.listed, *then.listed):
        joined.add(found)
    joined.skip(first.more + then.more)
    row.item.reasons = joined


def _final_segments(
    rows: Sequence[Row], installed: Installed
) -> Tuple[Dict[str, Optional[str]], Set[str]]:
    """Each segment a rule may name, with the status it will have, and the
    ones whose entries are refused."""
    status_by_id: Dict[str, Optional[str]] = {}
    unusable: Set[str] = set()
    for sid, segment in installed.named_segments.items():
        status = _status_text(segment.status)
        if status == "archived":
            continue
        status_by_id[sid] = status
        if segment.kind != SegmentKind.ID_LIST.value:
            try:
                validate_segment_rules(segment.rules)
            except (TargetingRulesError, Exception):
                unusable.add(sid)
    for row in rows:
        name = row.item.name
        if name is None:
            continue
        if row.action in (CREATE, REPLACE, UNCHANGED):
            status_by_id[name] = row.desired["status"]
        elif row.stored is not None and _status_text(row.stored.status) != "archived":
            status_by_id[name] = _status_text(row.stored.status)
        if (
            row.item.reasons
            or row.held
            or row.action == REFUSE
            or row.denied is not None
        ):
            unusable.add(name)
    return status_by_id, unusable


def _final_flags(
    rows: Sequence[Row], installed: Installed
) -> Tuple[Dict[str, Any], Dict[Any, List[Any]], Dict[str, List[str]]]:
    """Each flag a prerequisite may name, as it will be stored, its side
    rows, and every list as it will be stored, by key."""
    targets: Dict[str, Any] = {}
    side_rows: Dict[Any, List[Any]] = {}
    graph: Dict[str, List[str]] = {
        key: list(required)
        for key, required in installed.graph.items()
        if key is not None
    }
    for key, flag in installed.outside.items():
        targets[key] = flag
        side_rows[flag.id] = list(installed.side_rows.get(flag.id, {}).values())
    for row in rows:
        key = row.item.name
        if key is None:
            continue
        # Read before the entries are checked: a reason here is the import's
        # own (it cannot change the flag), so the stored flag stays.
        keeps_stored = row.stored is not None and (
            row.action == SKIP or bool(row.item.reasons) or bool(row.held)
        )
        if keeps_stored:
            targets[key] = row.stored
            side_rows[row.stored.id] = list(
                installed.side_rows.get(row.stored.id, {}).values()
            )
            graph[key] = [
                item["key"] for item in installed.lists.get(row.stored.id, [])
            ]
        else:
            targets[key], side_rows[key] = stand_in(row.item.found)
            graph[key] = [item["key"] for item in row.item.found["prerequisites"]]
    return targets, side_rows, graph


# ---------------------------------------------------------------------------
# Writing: each item in a savepoint
# ---------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _members_param(ids: List[str]) -> Any:
    from sqlalchemy import bindparam

    return bindparam(
        "member_ids",
        value=ids,
        type_=postgresql.ARRAY(postgresql.VARCHAR(MAX_MEMBER_ID_LENGTH)),
    )


def _insert_members(db: Session, segment_id: Any, ids: List[str]) -> None:
    if not ids:
        return
    from sqlalchemy import literal

    source = select(
        literal(segment_id, type_=postgresql.UUID(as_uuid=True)),
        func.unnest(_members_param(ids)),
    )
    db.execute(
        postgresql.insert(SegmentMember)
        .from_select(["segment_id", "member_id"], source)
        .on_conflict_do_nothing()
    )


def _write_segment(
    db: Session, row: Row, installed: Installed, records: Records, owner_id: Any
) -> None:
    found = row.desired
    if row.action == CREATE:
        segment = Segment(
            id=uuid.UUID(found["id"]),
            name=found["name"],
            description=found["description"],
            kind=found["kind"],
            rules=found.get("rules"),
            status=SegmentStatus(found["status"]),
            owner_id=owner_id,
        )
        db.add(segment)
        db.flush()
        members = None
        if found["kind"] == SegmentKind.ID_LIST.value:
            _insert_members(db, segment.id, list(found["members"]))
            members = len(found["members"])
        records.segment_created(segment, members)
        return
    segment = row.stored
    before = audit_snapshot(EntityType.SEGMENT, segment)
    segment.name = found["name"]
    segment.description = found["description"]
    members = None
    if found["kind"] == SegmentKind.ID_LIST.value:
        stored = installed.members.get(row.item.name, [])
        wanted = set(found["members"])
        removed = [member for member in stored if member not in wanted]
        kept = set(stored)
        added = [member for member in found["members"] if member not in kept]
        if removed:
            db.execute(
                delete(SegmentMember).where(
                    SegmentMember.segment_id == segment.id,
                    SegmentMember.member_id == func.any(_members_param(removed)),
                )
            )
        _insert_members(db, segment.id, added)
        if removed or added:
            members = (len(stored), len(found["members"]))
    else:
        before_rules = _json_text(segment.rules)
        segment.rules = found["rules"]
        if _json_text(segment.rules) != before_rules:
            flag_modified(segment, "rules")
    db.flush()
    records.segment_replaced(segment, before, members)


def flag_columns(found: Mapping[str, Any]) -> Dict[str, Any]:
    """What a flag's row stores for its entry, production's settings
    included: pure, so the SDK contract round trip reads the same columns the
    writer writes. A boolean flag stores neither value."""
    production = found["environments"][PRODUCTION]
    on_value, off_value = stored_values(
        found["value_type"], found["on_value"], found["off_value"]
    )
    if found["archived"]:
        status = FeatureFlagStatus.ARCHIVED
    elif production["is_active"]:
        status = FeatureFlagStatus.ACTIVE
    else:
        status = FeatureFlagStatus.INACTIVE
    return {
        "name": found["name"],
        "description": found["description"],
        "tags": found["tags"],
        "value_type": found["value_type"],
        "on_value": on_value,
        "off_value": off_value,
        "status": status,
        "rollout_percentage": production["rollout_percentage"],
        "targeting_rules": production["targeting_rules"],
        "split": production["split"],
    }


def side_row_columns(found: Mapping[str, Any], environment: str) -> Dict[str, Any]:
    """What a flag's side row in *environment* stores for its entry."""
    settings = found["environments"][environment]
    return {field: settings[field] for field in SETTING_FIELDS}


def _write_flag(
    db: Session, row: Row, installed: Installed, records: Records, owner_id: Any
) -> FeatureFlag:
    """The flag's row, created or replaced, then its staging and development
    rows; each with its entries."""
    found = row.desired
    columns = flag_columns(found)
    status = columns.pop("status")
    value_type = columns.pop("value_type")
    if row.action == CREATE:
        flag = FeatureFlag(
            id=uuid.uuid4(),
            key=found["key"],
            value_type=value_type,
            default_value=False,
            status=status,
            owner_id=owner_id,
            **columns,
        )
        db.add(flag)
        db.flush()
        records.flag_created(flag)
        stored: Dict[str, Any] = {}
    else:
        flag = row.stored
        before = flag_snapshot(flag)
        json_before = {
            field: _json_text(getattr(flag, field, None)) for field in JSON_FIELDS
        }
        for field, value in columns.items():
            setattr(flag, field, value)
        # The value type and archiving are never changed here: a document
        # that differs in either is refused (``cannot_change``).
        flag.status = status
        _store_changed_json(flag, json_before)
        db.flush()
        records.flag_replaced(flag, before)
        stored = installed.side_rows.get(flag.id, {})
    _write_side_rows(db, flag, found, stored, records)
    return flag


def _write_side_rows(
    db: Session,
    flag: FeatureFlag,
    found: Mapping[str, Any],
    stored: Mapping[str, Any],
    records: Records,
) -> None:
    """Staging and development as the document has them, one upsert each
    that differs, with its ``feature_flag_environment_update`` entry. An
    environment nobody configured stays without a row."""
    for name in NON_PRODUCTION:
        wanted = side_row_columns(found, name)
        current = stored.get(name)
        before = (
            None
            if current is None
            else SimpleSetting(
                **{field: getattr(current, field) for field in SETTING_FIELDS}
            )
        )
        now = NOT_CONFIGURED if before is None else dataclasses.asdict(before)
        if canonical_json(now) == canonical_json(wanted):
            continue
        written = db.scalars(
            pg_insert(FlagEnvironmentSetting)
            .values(feature_flag_id=flag.id, environment=name, **wanted)
            .on_conflict_do_update(
                index_elements=["feature_flag_id", "environment"],
                set_={**wanted, "updated_at": _now()},
            )
            .returning(FlagEnvironmentSetting),
            execution_options={"populate_existing": True},
        ).one()
        records.environment_changed(flag, name, before, written)


@dataclasses.dataclass
class SimpleSetting:
    """A side row's settings before a change, for its audit entry."""

    is_active: Any
    targeting_rules: Any
    rollout_percentage: Any
    split: Any


def _write_prerequisites(
    db: Session,
    row: Row,
    flag: FeatureFlag,
    ids_by_key: Mapping[str, Any],
    installed: Installed,
    records: Records,
) -> None:
    found = row.desired
    before = [] if row.action == CREATE else installed.lists.get(flag.id, [])
    after = [
        entry(item["key"], ON if "is" in item else VALUE, item.get("value"))
        for item in found["prerequisites"]
    ]
    if _same(before, after):
        return
    db.execute(
        delete(FlagPrerequisite).where(FlagPrerequisite.feature_flag_id == flag.id)
    )
    for item in after:
        requirement = ON if "is" in item else VALUE
        db.add(
            FlagPrerequisite(
                feature_flag_id=flag.id,
                prerequisite_flag_id=ids_by_key[item["key"]],
                requirement=requirement,
                required_value=item.get("value") if requirement == VALUE else None,
            )
        )
    flag.updated_at = _now()
    db.flush()
    from backend.app.services.audit_service import audit_changes

    old, new = audit_changes(_audited(before), _audited(after))
    records.prerequisites_changed(flag, old, new)


def _in_savepoint(db: Session, item: Entry, write: Callable[[], Any]) -> Any:
    """*write* in a savepoint. A refusal from the database refuses *item*
    (``invalid``) and rolls the savepoint back; anything else propagates."""
    savepoint = db.begin_nested()
    try:
        result = write()
    except IntegrityError:
        savepoint.rollback()
        item.reasons.reason(INVALID, TAKEN_MEANWHILE)
        return None
    except BaseException:
        savepoint.rollback()
        raise
    savepoint.commit()
    return result


# ---------------------------------------------------------------------------
# Reading back
# ---------------------------------------------------------------------------


def _read_back(db: Session, rows: Sequence[Row], segment_rows: Sequence[Row]) -> bool:
    """Whether every written item reads back as the document has it."""
    keys = [row.item.name for row in rows if row.written]
    if keys:
        flags = (
            db.query(FeatureFlag)
            .filter(FeatureFlag.key.in_(keys))
            .populate_existing()
            .all()
        )
        ids = [flag.id for flag in flags]
        side = {
            (row.feature_flag_id, row.environment): row
            for row in db.query(FlagEnvironmentSetting)
            .filter(FlagEnvironmentSetting.feature_flag_id.in_(ids))
            .populate_existing()
        }
        key_of = dict(db.execute(select(FeatureFlag.id, FeatureFlag.key)).all())
        lists: Dict[Any, List[Dict[str, Any]]] = {}
        for flag_id, required_id, requirement, value in db.execute(
            select(
                FlagPrerequisite.feature_flag_id,
                FlagPrerequisite.prerequisite_flag_id,
                FlagPrerequisite.requirement,
                FlagPrerequisite.required_value,
            ).where(FlagPrerequisite.feature_flag_id.in_(ids))
        ):
            lists.setdefault(flag_id, []).append(
                entry(key_of.get(required_id), requirement, value)
            )
        by_key = {flag.key: flag for flag in flags}
        for row in rows:
            if not row.written:
                continue
            flag = by_key.get(row.item.name)
            if flag is None:
                return False
            stored = sorted(lists.get(flag.id, []), key=lambda item: str(item["key"]))
            if canonical_json(_flag_entry(flag, side, stored)) != canonical_json(
                row.desired
            ):
                return False
    written = [row for row in segment_rows if row.written]
    if written:
        ids = [uuid.UUID(row.item.name) for row in written]
        segments = {
            str(segment.id): segment
            for segment in db.query(Segment)
            .filter(Segment.id.in_(ids))
            .populate_existing()
        }
        members: Dict[str, List[str]] = {}
        for segment_id, member_id in db.execute(
            select(SegmentMember.segment_id, SegmentMember.member_id).where(
                SegmentMember.segment_id.in_(ids)
            )
        ):
            members.setdefault(str(segment_id), []).append(member_id)
        for row in written:
            segment = segments.get(row.item.name)
            if segment is None:
                return False
            found = _segment_entry(segment, members.get(row.item.name, ()))
            if canonical_json(found) != canonical_json(row.desired):
                return False
    return True


# ---------------------------------------------------------------------------
# The answer
# ---------------------------------------------------------------------------


def _row_answer(row: Row) -> Dict[str, Any]:
    item = row.item
    named = (
        {item.field: item.name}
        if item.name is not None
        else {"position": item.position}
    )
    answer: Dict[str, Any] = {
        "kind": item.kind,
        **named,
        "action": row.action,
        "changes": row.changes,
        "reasons": [
            {"code": found.code, "message": found.as_reason()["message"]}
            for found in item.reasons.listed
        ],
        "warnings": [
            {"code": code, "message": message}
            for code, message in row.warnings[:MAX_LISTED_REASONS]
        ],
    }
    if item.reasons.more:
        answer["more_reasons"] = item.reasons.more
    if len(row.warnings) > MAX_LISTED_REASONS:
        answer["more_warnings"] = len(row.warnings) - MAX_LISTED_REASONS
    return answer


def _conversion_warnings(document: Mapping[str, Any]) -> List[Dict[str, str]]:
    conversion = document.get("conversion")
    if not isinstance(conversion, Mapping):
        return []
    not_converted = len(conversion.get("not_converted") or [])
    changed = len(conversion.get("warnings") or [])
    if not (not_converted or changed):
        return []
    return [
        {
            "code": CONVERTED,
            "message": (
                f"The tool that converted this document left out {not_converted:,} "
                f"items and converted {changed:,} with a difference; the document's "
                "conversion lists them."
            ),
        }
    ]


# ---------------------------------------------------------------------------
# The import
# ---------------------------------------------------------------------------


def _refuse_commit(session: Session) -> None:
    """A dry run's session commits nothing (a savepoint's release is not a
    commit)."""
    if not session.in_nested_transaction():
        raise DryRunCommit()


def run_import(
    db: Session,
    document: Mapping[str, Any],
    *,
    mode: str,
    replace_existing: bool,
    permissions: Permissions,
    records: Records,
    owner_id: Any,
    import_id: str,
) -> Outcome:
    """Import *document*: a dry run (*mode* ``dry_run``) or an apply, as the
    module docstring orders it. Raises :class:`DocumentRefused` for the
    whole-document refusals; :class:`ImportNotStored`, ``AuditWriteFailed``
    and operational errors propagate with nothing kept."""
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r}")
    check = read_document(document)
    if check.broken():
        raise DocumentRefused(whole_document_entries(check, document))

    dry_run = mode == DRY_RUN
    if dry_run:
        event.listen(db, "before_commit", _refuse_commit)
    try:
        outcome = _in_one_transaction(
            db,
            check,
            document,
            dry_run,
            replace_existing,
            permissions,
            records,
            owner_id,
            import_id,
        )
    except BaseException:
        db.rollback()
        raise
    finally:
        if dry_run:
            event.remove(db, "before_commit", _refuse_commit)
    return outcome


def _in_one_transaction(
    db: Session,
    check: DocumentCheck,
    document: Mapping[str, Any],
    dry_run: bool,
    replace_existing: bool,
    permissions: Permissions,
    records: Records,
    owner_id: Any,
    import_id: str,
) -> Outcome:
    db.execute(select(func.set_config("lock_timeout", LOCK_TIMEOUT, True)))
    db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(WRITE_LOCK, 0))))
    installed = _lock_and_read(db, check)
    # Read once, never cached; a policy that cannot be read raises (a 500).
    protected = protected_environments(db)

    # Decide each segment, then each flag.
    segment_rows = [
        _decide_segment(item, installed, replace_existing, permissions)
        for item in check.segments
    ]
    flag_rows = [
        _decide_flag(item, installed, replace_existing) for item in check.flags
    ]
    for row in (*segment_rows, *flag_rows):
        _approval_reasons(row, protected)
    status_by_id, unusable = _final_segments(segment_rows, installed)
    targets, side_rows, graph = _final_flags(flag_rows, installed)
    for row in flag_rows:
        check_flag(
            row.item,
            status_by_id=status_by_id,
            unusable=unusable,
            targets=targets,
            side_rows=side_rows,
            graph=graph,
            resolved=True,
            written=row.action in (CREATE, REPLACE),
        )
        if row.action == CREATE and not permissions.create_flag():
            row.denied = NOT_PERMITTED_FLAG_CREATE
        elif row.action in (REPLACE, SKIP) and not permissions.change_flag(
            row.stored.owner_id
        ):
            row.denied = NOT_PERMITTED_FLAG_UPDATE
    # A row the caller may not write says so and nothing else: no field it
    # would change, no warning and no other reason, so a dry run tells a
    # caller nothing about an item they may not change.
    # The reasons it discards go back to the document's budget first, so the
    # one it says is listed even when the budget is spent; its held reasons,
    # from what is stored here, never drew on that budget.
    denied = [row for row in (*segment_rows, *flag_rows) if row.denied is not None]
    for row in denied:
        check.budget.left += len(row.item.reasons.listed)
        row.item.reasons = Reasons(check.budget)
    for row in denied:
        row.item.reasons.reason(NOT_PERMITTED, row.denied)
        row.changes = []
    for row in (*segment_rows, *flag_rows):
        if row.denied is None:
            _with_held(check.budget, row)

    bucketing = document.get("bucketing") or {}
    rebucketed = (bucketing.get("rollout"), bucketing.get("split")) != (
        BUCKETING,
        SPLIT_BUCKETING,
    )
    foreign = (document.get("source") or {}).get("tool") != SOURCE_TOOL
    document_keys = {row.item.name for row in flag_rows if row.item.name is not None}
    for row in segment_rows:
        if row.item.reasons:
            row.action = REFUSE
        elif row.action in (CREATE, REPLACE):
            _segment_warnings(row, installed, document_keys, db)
    for row in flag_rows:
        if row.item.reasons:
            row.action = REFUSE
        elif row.action in (CREATE, REPLACE):
            _flag_warnings(row, installed, rebucketed, foreign)

    # Write: segments, then flags, then the prerequisites, each in a savepoint.
    for row in segment_rows:
        if row.action in (CREATE, REPLACE):
            done = _in_savepoint(
                db,
                row.item,
                lambda row=row: (
                    _write_segment(db, row, installed, records, owner_id) or True
                ),
            )
            row.written = bool(done)
            if not row.written:
                row.action = REFUSE
    flags_written: Dict[str, FeatureFlag] = {}
    for row in flag_rows:
        if row.action in (CREATE, REPLACE):
            flag = _in_savepoint(
                db,
                row.item,
                lambda row=row: _write_flag(db, row, installed, records, owner_id),
            )
            if flag is None:
                row.action = REFUSE
            else:
                row.written = True
                flags_written[row.item.name] = flag
    ids_by_key = {key: flag.id for key, flag in installed.outside.items()}
    ids_by_key.update({key: flag.id for key, flag in installed.flags.items()})
    ids_by_key.update({key: flag.id for key, flag in flags_written.items()})
    refused_keys = {row.item.name for row in flag_rows if row.action == REFUSE}
    for row in flag_rows:
        if not row.written:
            continue
        flag = flags_written[row.item.name]
        if any(
            item["key"] in refused_keys or item["key"] not in ids_by_key
            for item in row.desired["prerequisites"]
        ):
            row.item.reasons.reason(INVALID, REQUIRES_A_REFUSED_FLAG)
            row.action = REFUSE
            continue
        done = _in_savepoint(
            db,
            row.item,
            lambda row=row, flag=flag: (
                _write_prerequisites(db, row, flag, ids_by_key, installed, records)
                or True
            ),
        )
        if not done:
            row.action = REFUSE

    refused = any(row.action == REFUSE for row in (*segment_rows, *flag_rows))
    if not refused and not _read_back(db, flag_rows, segment_rows):
        raise ImportNotStored()

    rows = [*segment_rows, *flag_rows]
    summary = dict.fromkeys(ACTIONS, 0)
    for row in rows:
        summary[row.action] += 1
    summary["rebucketed"] = sum(
        1 for row in flag_rows if any(code == REBUCKETING for code, _ in row.warnings)
    )
    applied = not dry_run and not refused
    report = {
        "mode": DRY_RUN if dry_run else APPLY,
        "applied": applied,
        "import_id": import_id if applied else None,
        "summary": summary,
        "warnings": _conversion_warnings(document),
        "items": [_row_answer(row) for row in rows],
    }
    if applied:
        db.commit()
    else:
        db.rollback()
    return Outcome(report=report, refused=refused)
