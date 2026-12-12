"""
The flag document (#2216, beta): reading it for the export, and deciding
whether another installation could import it.

* :func:`read_flag_document` builds format 1
  (``backend.app.schemas.flag_document``) from the database in five
  statements, whatever the number of flags: the flags, their staging and
  development rows, every prerequisite list (``prerequisites_of``), the
  segments that are not archived, and the ID-list members. Archived flags
  are in it; archived segments are not. Each value is read as the read
  paths give it (``flag_in_environment``, ``read_values``, ``read_split``).
  Flags are sorted by key, segments by id, prerequisites by key and members
  in Python, never in the database's collation. The caller decides the
  transaction: the export reads one REPEATABLE READ, READ ONLY snapshot.
* :func:`validate_document` is pure: no session and no I/O. It runs, for
  each entry, the validators a create runs, and checks what only the whole
  document shows: the segments a flag's rules name, the prerequisites, and
  the bounds. It never raises for an entry's problem.
* :func:`serialise_document` gives the bytes the export serves: sorted keys,
  two-space indent, UTF-8, a final newline.

A problem names a flag by its key and a segment by its id when that value
passed validation, otherwise by its place (``flags[12]``). A reason's message
holds field names, indices and validated keys only: never a value, a member
id or anything else from the entry.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any, Collection, Dict, List, Optional, Sequence, Tuple

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.api.v1.endpoints.flag_prerequisites import FlagPrerequisitesUpdate
from backend.app.core.config import settings
from backend.app.core.flag_environments import (
    FLAG_ENVIRONMENTS,
    PRODUCTION,
    flag_in_environment,
)
from backend.app.core.flag_prerequisites import (
    CYCLE,
    DEPTH,
    ITSELF,
    MAX_DEPTH,
    MAX_REACH,
    ON,
    VALUE,
    check_graph,
)
from backend.app.core.flag_values import (
    VALUE_TYPES,
    flag_value_type,
    read_values,
    serving_errors,
)
from backend.app.core.targeting_adapter import (
    _is_dashboard_rules_shape,
    _segment_conditions,
    is_segment_id,
    normalise_targeting_rules,
)
from backend.app.models.feature_flag import (
    FeatureFlag,
    FeatureFlagStatus,
    FlagEnvironmentSetting,
    flag_status_name,
)
from backend.app.models.segment import (
    Segment,
    SegmentKind,
    SegmentMember,
    SegmentStatus,
)
from backend.app.schemas.feature_flag import FeatureFlagCreate, read_split
from backend.app.schemas.flag_document import (
    FORMAT,
    FORMAT_VERSION,
    MAX_FLAGS,
    MAX_MEMBERS,
    MAX_SEGMENTS,
    SOURCE_TOOL,
    FlagDocument,
    FlagDocumentFlag,
    FlagDocumentSegment,
)
from backend.app.schemas.flag_environment import FlagEnvironmentUpdate
from backend.app.schemas.segment import MAX_MEMBER_ID_LENGTH, SegmentCreateBody
from backend.app.schemas.storable_text import contains_unstorable_text
from backend.app.services.flag_environment_reads import prerequisites_of
from backend.app.services.flag_prerequisite_writes import (
    SentPrerequisite,
    entry,
    entry_errors,
)
from backend.app.services.sdk_ruleset import BUCKETING, SPLIT_BUCKETING

# ---------------------------------------------------------------------------
# The reason codes: every code a problem can carry, in one constant
# ---------------------------------------------------------------------------

#: A create validator refuses the entry; the message is ``<path>: <why>``.
INVALID = "invalid"
#: A rule names a segment that is not in the document (missing or archived).
SEGMENT_MISSING = "segment_missing"
#: A rule names a segment that is inactive, or whose own entry is refused.
SEGMENT_NOT_USABLE = "segment_not_usable"
#: The prerequisite entry codes ``PUT …/prerequisites`` answers with
#: (``flag_prerequisite_writes.entry_errors``). A key that names no flag in
#: the document is not a problem here: the importer looks it up.
LISTED_TWICE = "listed_twice"
PREREQUISITE_ITSELF = "prerequisite_itself"
BOOLEAN_PREREQUISITE = "boolean_prerequisite"
OFF_VALUE = "off_value"
VALUE_NOT_SERVED = "value_not_served"
#: The graph codes of ``PUT …/prerequisites``'s 409 (``_conflict``).
PREREQUISITE_CYCLE = "prerequisite_cycle"
PREREQUISITE_TOO_DEEP = "prerequisite_too_deep"
PREREQUISITE_REACH = "prerequisite_reach"
#: The bounds.
TOO_MANY_FLAGS = "too_many_flags"
TOO_MANY_SEGMENTS = "too_many_segments"
TOO_MANY_MEMBERS = "too_many_members"
TOO_LARGE = "too_large"
DUPLICATE_KEY = "duplicate_key"
DUPLICATE_ID = "duplicate_id"

REASON_CODES = frozenset(
    {
        INVALID,
        SEGMENT_MISSING,
        SEGMENT_NOT_USABLE,
        LISTED_TWICE,
        PREREQUISITE_ITSELF,
        BOOLEAN_PREREQUISITE,
        OFF_VALUE,
        VALUE_NOT_SERVED,
        PREREQUISITE_CYCLE,
        PREREQUISITE_TOO_DEEP,
        PREREQUISITE_REACH,
        TOO_MANY_FLAGS,
        TOO_MANY_SEGMENTS,
        TOO_MANY_MEMBERS,
        TOO_LARGE,
        DUPLICATE_KEY,
        DUPLICATE_ID,
    }
)

#: ``entry_errors``'s codes that are kept as they are; any other code it gives
#: (the value rules' types) is reported as :data:`INVALID`.
_ENTRY_CODES = frozenset(
    {
        LISTED_TWICE,
        PREREQUISITE_ITSELF,
        BOOLEAN_PREREQUISITE,
        OFF_VALUE,
        VALUE_NOT_SERVED,
    }
)
#: ``entry_errors``'s code for a key that names no flag: not this check's.
_UNKNOWN_FLAG = "unknown_flag"

SEGMENT_MISSING_MESSAGE = (
    "the segment it names is not in the document: it does not exist, or it is archived"
)
SEGMENT_NOT_USABLE_MESSAGE = (
    "the segment it names is inactive, or its own entry cannot be imported"
)
DUPLICATE_KEY_MESSAGE = "a flag earlier in the document has the same key"
DUPLICATE_ID_MESSAGE = "a segment earlier in the document has the same id"
ARCHIVED_AND_ON = "an archived flag is off in every environment"

_SEGMENT_CREATE = TypeAdapter(SegmentCreateBody)

#: A problem, and one of its reasons: plain dicts, as the 409 carries them.
Problem = Dict[str, Any]
Reason = Dict[str, Any]


# ---------------------------------------------------------------------------
# Reading the document
# ---------------------------------------------------------------------------


def _environment(view: Any) -> Dict[str, Any]:
    """What one environment serves, as the document spells it."""
    return {
        "is_active": flag_status_name(view.status) == FeatureFlagStatus.ACTIVE.value,
        "rollout_percentage": view.rollout_percentage,
        "targeting_rules": view.targeting_rules,
        "split": read_split(view.value_type, view.split),
    }


def _flag_entry(
    flag: FeatureFlag,
    side_rows: Mapping[Tuple[Any, str], Any],
    prerequisites: List[Dict[str, Any]],
) -> Dict[str, Any]:
    value_type = flag_value_type(flag)
    on_value, off_value = read_values(value_type, flag.on_value, flag.off_value)
    environments = {}
    for name in FLAG_ENVIRONMENTS:
        setting = None if name == PRODUCTION else side_rows.get((flag.id, name))
        environments[name] = _environment(flag_in_environment(flag, setting, name))
    return {
        "key": flag.key,
        "name": flag.name,
        "description": flag.description,
        "tags": flag.tags,
        "value_type": value_type,
        "on_value": on_value,
        "off_value": off_value,
        "archived": flag_status_name(flag.status) == FeatureFlagStatus.ARCHIVED.value,
        "prerequisites": prerequisites,
        "environments": environments,
    }


def _segment_entry(segment: Segment, members: Sequence[str]) -> Dict[str, Any]:
    found = {
        "id": str(segment.id),
        "name": segment.name,
        "description": segment.description,
        "kind": segment.kind,
        "status": getattr(segment.status, "value", segment.status),
    }
    if segment.kind == SegmentKind.ID_LIST.value:
        found["members"] = sorted(members)
    else:
        found["rules"] = segment.rules
    return found


def read_flag_document(db: Session) -> Dict[str, Any]:
    """The installation's flag document, format 1, as plain dicts.

    Five statements, in this order, whatever the number of flags: the flags,
    the staging and development rows, every prerequisite list, the segments
    that are not archived, and the members of those that are ID lists.
    """
    flags = db.query(FeatureFlag).all()
    side_rows = {
        (row.feature_flag_id, row.environment): row
        for row in db.query(FlagEnvironmentSetting).all()
    }
    graph = prerequisites_of(db, flags)
    segments = db.query(Segment).filter(Segment.status != SegmentStatus.ARCHIVED).all()
    member_rows = db.execute(
        select(SegmentMember.segment_id, SegmentMember.member_id)
        .join(Segment, Segment.id == SegmentMember.segment_id)
        .where(
            Segment.status != SegmentStatus.ARCHIVED,
            Segment.kind == SegmentKind.ID_LIST.value,
        )
    ).all()

    keys = {flag.id: flag.key for flag in flags}
    members: Dict[Any, List[str]] = {}
    for segment_id, member_id in member_rows:
        members.setdefault(segment_id, []).append(member_id)

    flag_entries = []
    for flag in flags:
        required = [
            entry(keys.get(item.prerequisite), item.requirement, item.required_value)
            for item in graph.requirements.get(flag.id, ())
        ]
        required.sort(key=lambda item: str(item["key"]))
        flag_entries.append(_flag_entry(flag, side_rows, required))
    flag_entries.sort(key=lambda item: item["key"])

    segment_entries = [
        _segment_entry(segment, members.get(segment.id, ())) for segment in segments
    ]
    segment_entries.sort(key=lambda item: item["id"])

    return {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "source": {"tool": SOURCE_TOOL, "version": settings.VERSION},
        "bucketing": {"rollout": BUCKETING, "split": SPLIT_BUCKETING},
        "conversion": None,
        "segments": segment_entries,
        "flags": flag_entries,
    }


def serialise_document(document: Any) -> bytes:
    """The bytes the export serves: sorted keys, two-space indent, UTF-8 (no
    ``\\u`` escapes), a final newline. NaN is refused, never written."""
    text = json.dumps(
        document, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False
    )
    return (text + "\n").encode("utf-8")


# ---------------------------------------------------------------------------
# Problems and reasons
# ---------------------------------------------------------------------------


def _path(parts: Sequence[Any]) -> str:
    """``("environments", "staging", "split", 2, "weight")`` as
    ``environments.staging.split[2].weight``."""
    text = ""
    for part in parts:
        if isinstance(part, int):
            text += f"[{part}]"
        else:
            text += f".{part}" if text else str(part)
    return text


def _reason(code: str, message: str, **extra: Any) -> Reason:
    return {"code": code, "message": message, **extra}


def _placed(path: Sequence[Any], message: str) -> str:
    where = _path(path)
    return f"{where}: {message}" if where else message


def _field_name(part: Any) -> str:
    """A place's field name, or ``?`` for anything that is not one."""
    text = str(part)
    if 0 < len(text) <= 64 and text.isascii() and text.replace("_", "a").isalnum():
        return text
    return "?"


def _validation_reasons(
    error: ValidationError,
    prefix: Sequence[Any] = (),
    production_fields: Collection[str] = (),
) -> List[Reason]:
    """A validator's refusals as :data:`INVALID` reasons: the place, then the
    validator's own words. Never the input: a field the object does not have
    is named by the object it is in, and a place holds only field names and
    indices. A place under one of *production_fields* is put under
    ``environments.production``."""
    reasons = []
    for detail in error.errors(include_input=False, include_url=False):
        loc = list(detail.get("loc") or ())
        if detail.get("type") == "extra_forbidden" and loc:
            loc = loc[:-1]
            message = "a field this object does not have"
        else:
            message = str(detail.get("msg", ""))
            if message.startswith("Value error, "):
                message = message[len("Value error, ") :]
        loc = [part if isinstance(part, int) else _field_name(part) for part in loc]
        where = list(prefix)
        if loc and loc[0] in production_fields:
            where += ["environments", PRODUCTION]
        reasons.append(_reason(INVALID, _placed([*where, *loc], message)))
    return reasons


def _key_passes(key: Any) -> bool:
    """Whether *key* passes a flag create's key rule."""
    if not isinstance(key, str):
        return False
    try:
        FeatureFlagCreate.model_validate({"key": key, "name": "-"})
    except ValidationError as error:
        return not any(d["loc"][:1] == ("key",) for d in error.errors())
    return True


# ---------------------------------------------------------------------------
# Segments
# ---------------------------------------------------------------------------


def _member_reasons(members: Sequence[str]) -> List[Reason]:
    """The member rule: each id 1 to 255 characters and storable, the list
    sorted (Python's order) and each id once. Each refusal names the id's
    place, never the id."""
    reasons = []
    for index, member in enumerate(members):
        if not 1 <= len(member) <= MAX_MEMBER_ID_LENGTH:
            reasons.append(
                _reason(
                    INVALID,
                    f"members[{index}]: an ID is 1 to {MAX_MEMBER_ID_LENGTH} characters",
                )
            )
        elif contains_unstorable_text(member):
            reasons.append(
                _reason(
                    INVALID,
                    f"members[{index}]: must not contain NUL or unpaired surrogate "
                    "characters",
                )
            )
        if index and member == members[index - 1]:
            reasons.append(
                _reason(INVALID, f"members[{index}]: the same ID as the one before it")
            )
        elif index and member < members[index - 1]:
            reasons.append(
                _reason(
                    INVALID,
                    f"members[{index}]: sorts before the ID before it; members are "
                    "sorted",
                )
            )
    return reasons


def _segment_reasons(raw: Any) -> Tuple[Optional[Dict[str, Any]], List[Reason]]:
    """The structure, then a segment create and the member rule. Returns the
    entry too when its structure holds."""
    try:
        parsed = FlagDocumentSegment.model_validate(raw)
    except ValidationError as error:
        return None, _validation_reasons(error)
    found = parsed.model_dump(exclude_unset=True)
    reasons: List[Reason] = []
    if not is_segment_id(found["id"]):
        reasons.append(
            _reason(INVALID, "id: not a segment id (a lowercase hyphenated UUID)")
        )
    try:
        _SEGMENT_CREATE.validate_python(
            {
                "name": found["name"],
                "description": found["description"],
                "kind": found["kind"],
                "rules": found.get("rules"),
            }
        )
    except ValidationError as error:
        reasons += _validation_reasons(error)
    if found["kind"] == SegmentKind.ID_LIST.value:
        reasons += _member_reasons(found["members"])
    return found, reasons


# ---------------------------------------------------------------------------
# Flags
# ---------------------------------------------------------------------------

#: The fields of a flag create that are production's.
_PRODUCTION_FIELDS = ("is_active", "rollout_percentage", "targeting_rules", "split")


def _flag_create_reasons(found: Dict[str, Any]) -> List[Reason]:
    """The flag's own fields and production, through a flag create."""
    production = found["environments"][PRODUCTION]
    payload = {
        "key": found["key"],
        "name": found["name"],
        "description": found["description"],
        "tags": found["tags"],
        "value_type": found["value_type"],
        "on_value": found["on_value"],
        "off_value": found["off_value"],
        **{field: production[field] for field in _PRODUCTION_FIELDS},
    }
    try:
        FeatureFlagCreate.model_validate(payload)
    except ValidationError as error:
        return _validation_reasons(error, production_fields=_PRODUCTION_FIELDS)
    return []


def _environment_reasons(found: Dict[str, Any], name: str) -> List[Reason]:
    """Staging or development, through an environment update and the value
    rules of the flag's type, as the environment route checks them."""
    sent_settings = found["environments"][name]
    prefix = ("environments", name)
    try:
        FlagEnvironmentUpdate.model_validate(sent_settings)
    except ValidationError as error:
        return _validation_reasons(error, prefix)
    value_type = found["value_type"]
    if value_type not in VALUE_TYPES:
        return []
    sent = {
        "split": sent_settings["split"],
        "targeting_rules": sent_settings["targeting_rules"],
    }
    return [
        _reason(INVALID, _placed([*prefix, *where], error.message()))
        for where, error in serving_errors(value_type, sent, None)
    ]


def _segment_reference_reasons(
    found: Dict[str, Any],
    refused: Sequence[str],
    status_by_id: Mapping[str, Optional[str]],
    unusable: Collection[str],
) -> List[Reason]:
    """Every segment the flag's rules name, in each environment whose rules
    passed their validator: in the document, active, and its own entry
    valid. The write-time check of
    ``segment_membership.segment_reference_problem``, applied to the
    document."""
    reasons = []
    for name in FLAG_ENVIRONMENTS:
        place = f"environments.{name}.targeting_rules"
        if any(message.startswith(place) for message in refused):
            continue
        raw = found["environments"][name]["targeting_rules"]
        if not isinstance(raw, dict) or not raw:
            continue
        try:
            rules = normalise_targeting_rules(raw)
        except Exception:
            continue
        if rules is None:
            continue
        base = "groups" if _is_dashboard_rules_shape(raw) else None
        for path, condition in _segment_conditions(rules, base):
            where = f"{place}.{path}.value"
            sid = condition.value
            if not isinstance(sid, str) or sid not in status_by_id:
                reasons.append(
                    _reason(SEGMENT_MISSING, f"{where}: {SEGMENT_MISSING_MESSAGE}")
                )
            elif status_by_id[sid] != "active" or sid in unusable:
                reasons.append(
                    _reason(
                        SEGMENT_NOT_USABLE, f"{where}: {SEGMENT_NOT_USABLE_MESSAGE}"
                    )
                )
    return reasons


def _stand_in(found: Dict[str, Any]) -> Tuple[SimpleNamespace, List[SimpleNamespace]]:
    """The flag, and its staging and development rows, as
    ``flag_prerequisite_writes.entry_errors`` reads them: transient objects,
    with the key for the id."""
    production = found["environments"][PRODUCTION]
    if found["archived"]:
        status = FeatureFlagStatus.ARCHIVED.value
    elif production["is_active"]:
        status = FeatureFlagStatus.ACTIVE.value
    else:
        status = FeatureFlagStatus.INACTIVE.value
    flag = SimpleNamespace(
        id=found["key"],
        key=found["key"],
        status=status,
        value_type=found["value_type"],
        on_value=found["on_value"],
        off_value=found["off_value"],
        targeting_rules=production["targeting_rules"],
        rollout_percentage=production["rollout_percentage"],
        split=production["split"],
    )
    rows = [
        SimpleNamespace(
            feature_flag_id=found["key"],
            environment=name,
            **found["environments"][name],
        )
        for name in FLAG_ENVIRONMENTS
        if name != PRODUCTION
    ]
    return flag, rows


def _prerequisite_reasons(
    flag: SimpleNamespace,
    found: Dict[str, Any],
    raw_list: Any,
    targets: Mapping[str, SimpleNamespace],
    side_rows: Mapping[str, List[SimpleNamespace]],
) -> List[Reason]:
    """The list's bound, then each entry as ``PUT …/prerequisites`` checks it,
    against the flags of the document. A key that names no flag in the
    document is not checked here: an importer looks it up."""
    try:
        FlagPrerequisitesUpdate.model_validate({"prerequisites": raw_list})
    except ValidationError as error:
        return _validation_reasons(error)
    sent = [
        SentPrerequisite(item["key"], ON)
        if "is" in item
        else SentPrerequisite(item["key"], VALUE, item.get("value"))
        for item in found["prerequisites"]
    ]
    reasons = []
    for where, code, message in entry_errors(flag, sent, targets, side_rows):
        if code == _UNKNOWN_FLAG:
            continue
        reasons.append(
            _reason(code if code in _ENTRY_CODES else INVALID, _placed(where, message))
        )
    return reasons


def _graph_reason(problem: Any) -> Reason:
    """``check_graph``'s finding, with ``PUT …/prerequisites``'s 409 codes.
    Every key in the chain passed the key rule."""
    chain = " → ".join(str(key) for key in problem.path)
    if problem.kind in (CYCLE, ITSELF):
        return _reason(
            PREREQUISITE_CYCLE,
            f"prerequisites: they make a cycle ({chain}): a flag cannot require "
            "itself, directly or through other flags",
        )
    if problem.kind == DEPTH:
        return _reason(
            PREREQUISITE_TOO_DEEP,
            f"prerequisites: they make a chain of {len(problem.path) - 1} links "
            f"({chain}): a chain of prerequisites has at most {MAX_DEPTH} links",
        )
    return _reason(
        PREREQUISITE_REACH,
        f"prerequisites: they let {problem.path[0]} reach {problem.reached} flags "
        f"through prerequisites: a flag reaches at most {MAX_REACH}",
    )


# ---------------------------------------------------------------------------
# The document
# ---------------------------------------------------------------------------


def member_counts(segments: Sequence[Any]) -> List[Dict[str, Any]]:
    """Each ID-list segment's id (its place when the id is not valid) and how
    many members it lists, in document order."""
    counts = []
    for index, raw in enumerate(segments):
        if not isinstance(raw, Mapping) or raw.get("kind") != SegmentKind.ID_LIST.value:
            continue
        members = raw.get("members")
        if not isinstance(members, list):
            continue
        sid = raw.get("id")
        named = (
            {"id": sid} if is_segment_id(sid) else {"position": f"segments[{index}]"}
        )
        counts.append({**named, "members": len(members)})
    return counts


def _bound_reasons(segments: Sequence[Any], flags: Sequence[Any]) -> List[Reason]:
    reasons = []
    if len(flags) > MAX_FLAGS:
        reasons.append(
            _reason(
                TOO_MANY_FLAGS,
                f"the document holds {len(flags):,} flags; at most {MAX_FLAGS:,}",
            )
        )
    if len(segments) > MAX_SEGMENTS:
        reasons.append(
            _reason(
                TOO_MANY_SEGMENTS,
                f"the document holds {len(segments):,} segments; at most "
                f"{MAX_SEGMENTS:,}",
            )
        )
    counts = member_counts(segments)
    total = sum(item["members"] for item in counts)
    if total > MAX_MEMBERS:
        reasons.append(
            _reason(
                TOO_MANY_MEMBERS,
                f"the document's ID-list segments hold {total:,} members together; "
                f"at most {MAX_MEMBERS:,}",
                segments=counts,
            )
        )
    return reasons


def too_large_reason(size: int, limit: int, document: Mapping[str, Any]) -> Reason:
    """The reason a served document larger than the API reads in a request
    body gets, with each ID-list segment's member count."""
    return _reason(
        TOO_LARGE,
        f"the document is {size:,} bytes; the API reads a request body of at most "
        f"{limit:,} bytes",
        segments=member_counts(document.get("segments") or []),
    )


def with_document_reason(problems: List[Problem], reason: Reason) -> List[Problem]:
    """*problems* with *reason* added to the document's own problem, which is
    always the first."""
    if problems and problems[0]["kind"] == "document":
        problems[0]["reasons"].append(reason)
        return problems
    return [{"kind": "document", "reasons": [reason]}, *problems]


def _named(kind: str, field: str, name: Optional[str], position: str) -> Problem:
    if name is not None:
        return {"kind": kind, field: name, "reasons": []}
    return {"kind": kind, "position": position, "reasons": []}


def validate_document(document: Any) -> List[Problem]:
    """Every reason another installation would refuse *document*, as problems;
    none when it would import. The document's own problem first, then each
    segment and each flag in their order, each with its reasons in the order
    they were found.

    Pure: no session and no I/O. A problem is ``{"kind": "document" |
    "segment" | "flag", "key" | "id" | "position": ..., "reasons": [{"code",
    "message"}]}``, each code one of :data:`REASON_CODES`. A flag is named by
    its key and a segment by its id when that value passed validation and no
    entry before it has it; otherwise by its place (``flags[12]``).
    """
    if not isinstance(document, Mapping):
        return [
            {
                "kind": "document",
                "reasons": [_reason(INVALID, "the document is not a JSON object")],
            }
        ]
    raw_segments = document.get("segments")
    raw_flags = document.get("flags")
    segments = raw_segments if isinstance(raw_segments, list) else []
    flags = raw_flags if isinstance(raw_flags, list) else []

    # The envelope: its fields, with the two lists checked entry by entry below.
    envelope = dict(document)
    if isinstance(raw_segments, list):
        envelope["segments"] = []
    if isinstance(raw_flags, list):
        envelope["flags"] = []
    own: List[Reason] = []
    try:
        FlagDocument.model_validate(envelope)
    except ValidationError as error:
        own += _validation_reasons(error)
    own += _bound_reasons(segments, flags)

    # Segments.
    segment_problems: List[Problem] = []
    status_by_id: Dict[str, Optional[str]] = {}
    unusable = set()
    for index, raw in enumerate(segments):
        found, reasons = _segment_reasons(raw)
        sid = raw.get("id") if isinstance(raw, Mapping) else None
        named = sid if is_segment_id(sid) else None
        if named is not None and named in status_by_id:
            reasons.append(_reason(DUPLICATE_ID, DUPLICATE_ID_MESSAGE))
            named = None
        elif named is not None:
            status_by_id[named] = None if found is None else found["status"]
            if reasons:
                unusable.add(named)
        problem = _named("segment", "id", named, f"segments[{index}]")
        problem["reasons"] = reasons
        segment_problems.append(problem)

    # Flags: every entry's structure first, so each prerequisite can be
    # checked against the flag it names.
    parsed: List[Optional[Dict[str, Any]]] = []
    structure: List[List[Reason]] = []
    for raw in flags:
        try:
            parsed.append(
                FlagDocumentFlag.model_validate(raw).model_dump(
                    by_alias=True, exclude_unset=True
                )
            )
            structure.append([])
        except ValidationError as error:
            parsed.append(None)
            structure.append(_validation_reasons(error))

    first_of: Dict[str, int] = {}
    for index, raw in enumerate(flags):
        key = raw.get("key") if isinstance(raw, Mapping) else None
        if isinstance(key, str) and key not in first_of and _key_passes(key):
            first_of[key] = index
    targets: Dict[str, SimpleNamespace] = {}
    side_rows: Dict[str, List[SimpleNamespace]] = {}
    graph: Dict[str, List[str]] = {}
    for key, index in first_of.items():
        found = parsed[index]
        if found is None:
            continue
        graph[key] = [item["key"] for item in found["prerequisites"]]
        # Only a flag of a type this release knows can be a prerequisite's
        # target here: the entry check's messages name the target's type, and
        # an unknown one is a value from the entry (the flag itself is refused
        # for it).
        if found["value_type"] in VALUE_TYPES:
            targets[key], side_rows[key] = _stand_in(found)

    flag_problems: List[Problem] = []
    for index, raw in enumerate(flags):
        found = parsed[index]
        reasons = list(structure[index])
        key = raw.get("key") if isinstance(raw, Mapping) else None
        named = key if isinstance(key, str) and first_of.get(key) == index else None
        if isinstance(key, str) and key in first_of and named is None:
            reasons.append(_reason(DUPLICATE_KEY, DUPLICATE_KEY_MESSAGE))
        if found is not None:
            reasons += _flag_create_reasons(found)
            for name in FLAG_ENVIRONMENTS:
                if name != PRODUCTION:
                    reasons += _environment_reasons(found, name)
            if found["archived"]:
                reasons += [
                    _reason(
                        INVALID, f"environments.{name}.is_active: {ARCHIVED_AND_ON}"
                    )
                    for name in FLAG_ENVIRONMENTS
                    if found["environments"][name]["is_active"]
                ]
            refused = [r["message"] for r in reasons if r["code"] == INVALID]
            reasons += _segment_reference_reasons(
                found, refused, status_by_id, unusable
            )
            stand_in = targets.get(key) if named is not None else None
            stand_in = stand_in or _stand_in(found)[0]
            entry_reasons = _prerequisite_reasons(
                stand_in, found, raw.get("prerequisites"), targets, side_rows
            )
            reasons += entry_reasons
            if named is not None and graph.get(named) and not entry_reasons:
                finding = check_graph(graph, named, graph[named])
                if finding is not None:
                    reasons.append(_graph_reason(finding))
        problem = _named("flag", "key", named, f"flags[{index}]")
        problem["reasons"] = reasons
        flag_problems.append(problem)

    problems: List[Problem] = []
    if own:
        problems.append({"kind": "document", "reasons": own})
    problems += [problem for problem in segment_problems if problem["reasons"]]
    problems += [problem for problem in flag_problems if problem["reasons"]]
    return problems
