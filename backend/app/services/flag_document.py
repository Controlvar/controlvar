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
* :func:`validate_document` is pure: no session and no I/O. It reads the
  bounds first, off the lists as sent; then each level's structure, counting
  an object's fields before pydantic reads it; then, for each entry, the
  validators a create runs, and what only the whole document shows: the
  segments a flag's rules name, the prerequisites. It never raises for an
  entry's problem, and it builds at most :data:`MAX_LISTED_REASONS` reasons
  per entry and :data:`MAX_TOTAL_REASONS` per document, counting the rest.
  The import (``flag_document_import``) runs the same steps
  (:func:`read_document`, :func:`check_flag`) against this installation.
* :func:`serialise_document` gives the bytes the export serves: sorted keys,
  two-space indent, UTF-8, a final newline.

A problem names a flag by its key and a segment by its id when that value
passed validation, otherwise by its place (``flags[12]``). A reason's message
holds field names, indices and validated keys only: never a value, a member
id or anything else from the entry.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Mapping
from types import SimpleNamespace
from typing import (
    Any,
    Collection,
    Dict,
    List,
    Optional,
    Sequence,
    Set,
    Tuple,
    Union,
    get_args,
    get_origin,
)

from pydantic import BaseModel, TypeAdapter, ValidationError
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
from backend.app.core.pattern_match import PATTERN_OPERATORS
from backend.app.core.targeting_adapter import (
    _is_dashboard_rules_shape,
    _segment_conditions,
    is_segment_id,
    normalise_targeting_rules,
    segment_ids_in,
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
from backend.app.schemas.feature_flag import FeatureFlagCreate, error_place, read_split
from backend.app.schemas.flag_document import (
    FORMAT,
    FORMAT_VERSION,
    MAX_FLAGS,
    MAX_LISTED_REASONS,
    MAX_MEMBERS,
    MAX_PATTERNS,
    MAX_SEGMENTS,
    MAX_TOTAL_REASONS,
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
TOO_MANY_PATTERNS = "too_many_patterns"
TOO_LARGE = "too_large"
DUPLICATE_KEY = "duplicate_key"
DUPLICATE_ID = "duplicate_id"
#: X4's own code for a prerequisite key that names no flag: given only when
#: the keys were looked up (``validate_document``'s ``known_flags``, the
#: import).
UNKNOWN_FLAG = "unknown_flag"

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
        TOO_MANY_PATTERNS,
        TOO_LARGE,
        DUPLICATE_KEY,
        DUPLICATE_ID,
        UNKNOWN_FLAG,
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
# Reasons, and the caps on how many are built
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


def _placed(path: Sequence[Any], message: str) -> str:
    where = _path(path)
    return f"{where}: {message}" if where else message


def _field_name(part: Any) -> str:
    """A place's field name, or ``?`` for anything that is not one."""
    text = str(part)
    if 0 < len(text) <= 64 and text.isascii() and text.replace("_", "a").isalnum():
        return text
    return "?"


@dataclasses.dataclass
class Found:
    """One reason, before it is written into an answer.

    ``text`` is the validator's own words and ``path`` the place inside the
    entry (field names and indices only), so the export writes
    ``<path>: <text>`` and the import's 422 ``{"type", "loc", "msg"}``.
    ``kind`` is that 422's ``type`` (a structure refusal's own), and
    ``extra`` the export's extra fields (a bound's counts)."""

    code: str
    text: str
    path: Tuple[Any, ...] = ()
    kind: Optional[str] = None
    extra: Dict[str, Any] = dataclasses.field(default_factory=dict)

    def as_reason(self) -> Reason:
        return {
            "code": self.code,
            "message": _placed(self.path, self.text),
            **self.extra,
        }


class Budget:
    """How many more reasons one document may build (:data:`MAX_TOTAL_REASONS`)."""

    def __init__(self, total: int = MAX_TOTAL_REASONS) -> None:
        self.left = total


class Reasons:
    """One entry's reasons: at most :data:`MAX_LISTED_REASONS` are built, and
    only while the document's :class:`Budget` lasts; the rest are counted.

    A caller that would build a message checks :meth:`room` first, so a long
    list of refused items costs a count, not a dict each."""

    def __init__(self, budget: Budget) -> None:
        self.listed: List[Found] = []
        self.more = 0
        self.budget = budget

    def room(self) -> bool:
        return len(self.listed) < MAX_LISTED_REASONS and self.budget.left > 0

    def add(self, found: Found) -> None:
        if self.room():
            self.listed.append(found)
            self.budget.left -= 1
        else:
            self.more += 1

    def reason(self, code: str, text: str, **extra: Any) -> None:
        self.add(Found(code, text, extra=extra))

    def skip(self, count: int = 1) -> None:
        self.more += count

    def __bool__(self) -> bool:
        return bool(self.listed) or self.more > 0

    def total(self) -> int:
        return len(self.listed) + self.more

    def codes(self) -> List[str]:
        return [found.code for found in self.listed]


def _validation_reasons(
    error: ValidationError,
    into: Reasons,
    prefix: Sequence[Any] = (),
    production_fields: Collection[str] = (),
) -> Set[str]:
    """A validator's refusals as :data:`INVALID` reasons: the place, then the
    validator's own words. Never the input: a field the object does not have
    is named by the object it is in, and a place holds only field names and
    indices. A place under one of *production_fields* is put under
    ``environments.production``. At most what *into* has room for is built;
    the rest are counted. Returns the environments whose rules were refused."""
    rules_refused: Set[str] = set()
    details = error.errors(include_input=False, include_url=False)
    for built, detail in enumerate(details):
        loc = list(detail.get("loc") or ())
        where = list(prefix)
        if loc and loc[0] in production_fields:
            where += ["environments", PRODUCTION]
        if "targeting_rules" in [*where, *loc][:4]:
            rules_refused.add(_environment_of_place([*where, *loc]))
        if not into.room():
            into.skip()
            continue
        kind = str(detail.get("type", "value_error"))
        if kind == "extra_forbidden" and loc:
            loc = loc[:-1]
            message = EXTRA_FIELD
        else:
            message = str(detail.get("msg", ""))
            if message.startswith("Value error, "):
                message = message[len("Value error, ") :]
        loc = [part if isinstance(part, int) else _field_name(part) for part in loc]
        into.add(Found(INVALID, message, (*where, *loc), kind))
    return rules_refused


def _environment_of_place(place: Sequence[Any]) -> str:
    """The environment a place under ``environments`` names, else production."""
    if len(place) > 1 and place[0] == "environments":
        return str(place[1])
    return PRODUCTION


def _key_passes(key: Any) -> bool:
    """Whether *key* passes a flag create's key rule."""
    if not isinstance(key, str):
        return False
    try:
        FeatureFlagCreate.model_validate({"key": key, "name": "-"})
    except ValidationError as error:
        return not any(d["loc"][:1] == ("key",) for d in error.errors())
    return True


def named_key(key: Any) -> str:
    """*key* when it passes the key rule, else ``?``: what a message may name
    of a key read from the database."""
    return key if _key_passes(key) else "?"


# ---------------------------------------------------------------------------
# The structure: each level's model, its fields counted first
# ---------------------------------------------------------------------------

#: The message of a field a level of the document does not have. The field's
#: own name is never repeated: it is the sender's text.
EXTRA_FIELD = "a field this object does not have"


def _model_of(annotation: Any) -> Tuple[Optional[type], bool]:
    """The document model a field holds, and whether a list of them."""
    origin = get_origin(annotation)
    if origin is Union:
        for argument in get_args(annotation):
            if argument is not type(None):
                found = _model_of(argument)
                if found[0] is not None:
                    return found
        return None, False
    if origin in (list, List):
        (inner,) = get_args(annotation) or (Any,)
        model, _ = _model_of(inner)
        return model, True
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation, False
    return None, False


def _overfull(model: Any, raw: Any, path: Tuple[Any, ...] = ()) -> Optional[Tuple]:
    """The place of the first object, in *raw* or below it, with more fields
    than its model has: it holds a field the model does not. Read before
    pydantic, so an object with half a million fields it does not have costs
    one refusal, not half a million."""
    if not isinstance(raw, Mapping):
        return None
    if len(raw) > len(model.model_fields):
        return path
    for name, field in model.model_fields.items():
        key = field.alias or name
        if key not in raw:
            continue
        inner, many = _model_of(field.annotation)
        if inner is None:
            continue
        value = raw[key]
        if many:
            if isinstance(value, list):
                for index, item in enumerate(value):
                    found = _overfull(inner, item, (*path, key, index))
                    if found is not None:
                        return found
        else:
            found = _overfull(inner, value, (*path, key))
            if found is not None:
                return found
    return None


def _parsed(model: Any, raw: Any, into: Reasons) -> Optional[Dict[str, Any]]:
    """*raw* through *model*, as plain dicts; ``None``, with the refusals in
    *into*, when its structure does not hold."""
    over = _overfull(model, raw)
    if over is not None:
        place = tuple(p if isinstance(p, int) else _field_name(p) for p in over)
        into.add(Found(INVALID, EXTRA_FIELD, place, "extra_forbidden"))
        return None
    try:
        return model.model_validate(raw).model_dump(by_alias=True, exclude_unset=True)
    except ValidationError as error:
        _validation_reasons(error, into)
        return None


# ---------------------------------------------------------------------------
# Segments
# ---------------------------------------------------------------------------


def _member_reasons(members: Sequence[str], into: Reasons) -> None:
    """The member rule: each id 1 to 255 characters and storable, the list
    sorted (Python's order) and each id once. Each refusal names the id's
    place, never the id; past *into*'s room they are counted, never built."""
    for index, member in enumerate(members):
        if not 1 <= len(member) <= MAX_MEMBER_ID_LENGTH:
            if into.room():
                into.reason(
                    INVALID,
                    f"members[{index}]: an ID is 1 to {MAX_MEMBER_ID_LENGTH} characters",
                )
            else:
                into.skip()
        elif contains_unstorable_text(member):
            if into.room():
                into.reason(
                    INVALID,
                    f"members[{index}]: must not contain NUL or unpaired surrogate "
                    "characters",
                )
            else:
                into.skip()
        if index and member == members[index - 1]:
            if into.room():
                into.reason(
                    INVALID, f"members[{index}]: the same ID as the one before it"
                )
            else:
                into.skip()
        elif index and member < members[index - 1]:
            if into.room():
                into.reason(
                    INVALID,
                    f"members[{index}]: sorts before the ID before it; members are "
                    "sorted",
                )
            else:
                into.skip()


def segment_entry_reasons(found: Dict[str, Any], into: Reasons) -> None:
    """A segment create's validators and the member rule, for a segment whose
    structure holds."""
    if not is_segment_id(found["id"]):
        into.reason(INVALID, "id: not a segment id (a lowercase hyphenated UUID)")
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
        _validation_reasons(error, into)
    if found["kind"] == SegmentKind.ID_LIST.value:
        _member_reasons(found["members"], into)


# ---------------------------------------------------------------------------
# Flags
# ---------------------------------------------------------------------------

#: The fields of a flag create that are production's.
_PRODUCTION_FIELDS = ("is_active", "rollout_percentage", "targeting_rules", "split")


def _flag_create_reasons(found: Dict[str, Any], into: Reasons) -> Set[str]:
    """The flag's own fields and production, through a flag create. Returns
    the environments whose rules were refused."""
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
        return _validation_reasons(error, into, production_fields=_PRODUCTION_FIELDS)
    return set()


def _environment_reasons(found: Dict[str, Any], name: str, into: Reasons) -> Set[str]:
    """Staging or development, through an environment update and the value
    rules of the flag's type, as the environment route checks them. Returns
    the environments whose rules were refused."""
    sent_settings = found["environments"][name]
    prefix = ("environments", name)
    try:
        FlagEnvironmentUpdate.model_validate(sent_settings)
    except ValidationError as error:
        return _validation_reasons(error, into, prefix)
    value_type = found["value_type"]
    if value_type not in VALUE_TYPES:
        return set()
    sent = {
        "split": sent_settings["split"],
        "targeting_rules": sent_settings["targeting_rules"],
    }
    refused: Set[str] = set()
    for where, error in serving_errors(value_type, sent, None):
        place = (*prefix, *error_place(where))
        if "targeting_rules" in place:
            refused.add(name)
        into.add(Found(INVALID, error.message(), place, error.type))
    return refused


def flag_own_reasons(found: Dict[str, Any], into: Reasons) -> Set[str]:
    """What a flag's own entry holds, through the validators a create and the
    environment route run, and the archived rule. Returns the environments
    whose rules were refused."""
    refused = _flag_create_reasons(found, into)
    for name in FLAG_ENVIRONMENTS:
        if name != PRODUCTION:
            refused |= _environment_reasons(found, name, into)
    if found["archived"]:
        for name in FLAG_ENVIRONMENTS:
            if found["environments"][name]["is_active"]:
                into.add(
                    Found(
                        INVALID,
                        ARCHIVED_AND_ON,
                        ("environments", name, "is_active"),
                    )
                )
    return refused


def segment_ids_named(found: Dict[str, Any]) -> Set[str]:
    """The segment ids a flag's rules name, in any environment."""
    ids: Set[str] = set()
    for name in FLAG_ENVIRONMENTS:
        raw = found["environments"][name]["targeting_rules"]
        if not isinstance(raw, dict) or not raw:
            continue
        try:
            rules = normalise_targeting_rules(raw)
        except Exception:
            continue
        ids |= {sid for sid in segment_ids_in(rules) if is_segment_id(sid)}
    return ids


def segment_reference_reasons(
    found: Dict[str, Any],
    refused: Collection[str],
    status_by_id: Mapping[str, Optional[str]],
    unusable: Collection[str],
    into: Reasons,
) -> None:
    """Every segment the flag's rules name, in each environment whose rules
    passed their validator: there (*status_by_id*: in the document, or in
    this installation), active, and its own entry valid. The write-time check
    of ``segment_membership.segment_reference_problem``, applied to the
    document."""
    for name in FLAG_ENVIRONMENTS:
        if name in refused:
            continue
        place = f"environments.{name}.targeting_rules"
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
                into.reason(SEGMENT_MISSING, f"{where}: {SEGMENT_MISSING_MESSAGE}")
            elif status_by_id[sid] != "active" or sid in unusable:
                into.reason(
                    SEGMENT_NOT_USABLE, f"{where}: {SEGMENT_NOT_USABLE_MESSAGE}"
                )


def stand_in(found: Dict[str, Any]) -> Tuple[SimpleNamespace, List[SimpleNamespace]]:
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


#: The message of a value required of a flag whose value type this release
#: does not read (a stored type no route wrote): the type is never repeated.
UNKNOWN_TYPE_REQUIRED = (
    "the flag it names has a value type this release does not read, so no value "
    "can be required of it"
)


def prerequisite_reasons(
    flag: Any,
    found: Dict[str, Any],
    targets: Mapping[str, Any],
    side_rows: Mapping[Any, Sequence[Any]],
    into: Reasons,
    *,
    resolved: bool = False,
    known: Collection[str] = (),
) -> bool:
    """The list's bound, then each entry as ``PUT …/prerequisites`` checks it,
    against *targets* (by key). A key no target has is ``unknown_flag`` when
    *resolved* (the importer looked every key up) and it is not one of
    *known* (keys known to exist that are not read here); otherwise it is not
    checked. Returns whether any entry was refused."""
    try:
        FlagPrerequisitesUpdate.model_validate(
            {"prerequisites": found["prerequisites"]}
        )
    except ValidationError as error:
        _validation_reasons(error, into)
        return True
    sent = [
        SentPrerequisite(item["key"], ON)
        if "is" in item
        else SentPrerequisite(item["key"], VALUE, item.get("value"))
        for item in found["prerequisites"]
    ]
    unknown_type = {
        index
        for index, item in enumerate(sent)
        if item.requirement == VALUE
        and item.key in targets
        and flag_value_type(targets[item.key]) not in VALUE_TYPES
    }
    refused = False
    for where, code, message in entry_errors(flag, sent, targets, side_rows):
        if code == UNKNOWN_FLAG and (not resolved or sent[where[1]].key in known):
            continue
        refused = True
        if len(where) > 1 and where[1] in unknown_type and code not in _ENTRY_CODES:
            code, message = INVALID, UNKNOWN_TYPE_REQUIRED
        into.reason(
            code if code in _ENTRY_CODES or code == UNKNOWN_FLAG else INVALID,
            _placed(where, message),
        )
    return refused


def graph_reason(problem: Any) -> Tuple[str, str]:
    """``check_graph``'s finding, with ``PUT …/prerequisites``'s 409 codes.
    A key that does not pass the key rule is named ``?``."""
    chain = " → ".join(named_key(key) for key in problem.path)
    if problem.kind in (CYCLE, ITSELF):
        return (
            PREREQUISITE_CYCLE,
            f"prerequisites: they make a cycle ({chain}): a flag cannot require "
            "itself, directly or through other flags",
        )
    if problem.kind == DEPTH:
        return (
            PREREQUISITE_TOO_DEEP,
            f"prerequisites: they make a chain of {len(problem.path) - 1} links "
            f"({chain}): a chain of prerequisites has at most {MAX_DEPTH} links",
        )
    return (
        PREREQUISITE_REACH,
        f"prerequisites: they let {named_key(problem.path[0])} reach "
        f"{problem.reached} flags through prerequisites: a flag reaches at most "
        f"{MAX_REACH}",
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


def rule_pattern_count(rules: Any) -> int:
    """How many pattern conditions *rules* holds: the objects
    ``pattern_match.iter_rule_patterns`` yields, in any shape and at any
    depth. Walked with a stack, never recursion, so a value nested as deep as
    the JSON parser reads is counted like any other."""
    count = 0
    stack = [rules]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            operator = node.get("operator")
            if (
                isinstance(operator, str)
                and operator.strip().lower() in PATTERN_OPERATORS
                and "value" in node
            ):
                count += 1
            stack.extend(c for c in node.values() if isinstance(c, (dict, list)))
        elif isinstance(node, list):
            stack.extend(c for c in node if isinstance(c, (dict, list)))
    return count


def document_pattern_count(segments: Sequence[Any], flags: Sequence[Any]) -> int:
    """The pattern conditions in every segment's rules and in each flag's
    rules in its three environments, read off the lists as sent."""
    count = 0
    for raw in segments:
        if isinstance(raw, Mapping):
            count += rule_pattern_count(raw.get("rules"))
    for raw in flags:
        environments = raw.get("environments") if isinstance(raw, Mapping) else None
        if not isinstance(environments, Mapping):
            continue
        for name in FLAG_ENVIRONMENTS:
            setting = environments.get(name)
            if isinstance(setting, Mapping):
                count += rule_pattern_count(setting.get("targeting_rules"))
    return count


def _bound_reasons(
    segments: Sequence[Any], flags: Sequence[Any], into: Reasons
) -> None:
    """The bounds, read off the lists as sent, before any entry is read or
    any pattern compiled. Each ID-list segment's count is listed only while
    the segments are within their own bound; past it, the total alone."""
    if len(flags) > MAX_FLAGS:
        into.add(
            Found(
                TOO_MANY_FLAGS,
                f"the document holds {len(flags):,} flags; at most {MAX_FLAGS:,}",
                kind=TOO_MANY_FLAGS,
            )
        )
    if len(segments) > MAX_SEGMENTS:
        into.add(
            Found(
                TOO_MANY_SEGMENTS,
                f"the document holds {len(segments):,} segments; at most "
                f"{MAX_SEGMENTS:,}",
                kind=TOO_MANY_SEGMENTS,
            )
        )
    total = sum(
        len(raw["members"])
        for raw in segments
        if isinstance(raw, Mapping)
        and raw.get("kind") == SegmentKind.ID_LIST.value
        and isinstance(raw.get("members"), list)
    )
    if total > MAX_MEMBERS:
        extra = {}
        if len(segments) <= MAX_SEGMENTS:
            extra["segments"] = member_counts(segments)
        into.add(
            Found(
                TOO_MANY_MEMBERS,
                f"the document's ID-list segments hold {total:,} members together; "
                f"at most {MAX_MEMBERS:,}",
                kind=TOO_MANY_MEMBERS,
                extra=extra,
            )
        )
    patterns = document_pattern_count(segments, flags)
    if patterns > MAX_PATTERNS:
        into.add(
            Found(
                TOO_MANY_PATTERNS,
                f"the document's rules hold {patterns:,} regex conditions together; "
                f"at most {MAX_PATTERNS:,}",
                kind=TOO_MANY_PATTERNS,
            )
        )


def too_large_reason(size: int, limit: int, document: Mapping[str, Any]) -> Reason:
    """The reason a served document larger than the API reads in a request
    body gets, with each ID-list segment's member count."""
    return {
        "code": TOO_LARGE,
        "message": (
            f"the document is {size:,} bytes; the API reads a request body of at "
            f"most {limit:,} bytes"
        ),
        "segments": member_counts(document.get("segments") or []),
    }


def with_document_reason(problems: List[Problem], reason: Reason) -> List[Problem]:
    """*problems* with *reason* added to the document's own problem, which is
    always the first."""
    if problems and problems[0]["kind"] == "document":
        problems[0]["reasons"].append(reason)
        return problems
    return [{"kind": "document", "reasons": [reason]}, *problems]


@dataclasses.dataclass
class Entry:
    """One segment or flag of a document, as read."""

    kind: str  # "segment" or "flag"
    index: int
    raw: Any
    #: Its id or key: valid, and the first entry with it.
    name: Optional[str]
    #: The entry as plain dicts, when its structure holds.
    found: Optional[Dict[str, Any]]
    #: Structure refusals: a whole-document refusal for an import.
    structure: Reasons
    #: Everything else: the validators a create runs, the references.
    reasons: Reasons
    #: The place of an earlier entry with the same id or key.
    first: Optional[int] = None

    @property
    def position(self) -> str:
        return f"{self.kind}s[{self.index}]"

    @property
    def field(self) -> str:
        return "id" if self.kind == "segment" else "key"


@dataclasses.dataclass
class DocumentCheck:
    """A document, read: its own reasons, then each entry's."""

    budget: Budget
    #: The document's own reasons: not an object, the bounds, the envelope.
    own: Reasons
    #: Whether a bound was passed: then no entry was read.
    bounded: bool
    segments: List[Entry]
    flags: List[Entry]

    def broken(self) -> bool:
        """Whether the document as a whole is refused: not an object, past a
        bound, a structure an entry or the envelope does not have, or an id
        or key twice. An import answers 422 for these."""
        return (
            bool(self.own)
            or any(entry.structure for entry in self.entries())
            or any(entry.first is not None for entry in self.entries())
        )

    def entries(self) -> List[Entry]:
        return [*self.segments, *self.flags]


def read_document(document: Any) -> DocumentCheck:
    """*document*'s bounds and structure, entry by entry: what makes it
    something no installation imports. Pure. The bounds are read first, off
    the lists as sent, and when one is passed no entry is read at all."""
    budget = Budget()
    own = Reasons(budget)
    check = DocumentCheck(budget, own, False, [], [])
    if not isinstance(document, Mapping):
        own.reason(INVALID, "the document is not a JSON object")
        return check
    raw_segments = document.get("segments")
    raw_flags = document.get("flags")
    segments = raw_segments if isinstance(raw_segments, list) else []
    flags = raw_flags if isinstance(raw_flags, list) else []

    _bound_reasons(segments, flags, own)
    if own:
        check.bounded = True
        return check

    # The envelope: its fields, with the two lists read entry by entry below.
    envelope = dict(document)
    if isinstance(raw_segments, list):
        envelope["segments"] = []
    if isinstance(raw_flags, list):
        envelope["flags"] = []
    _parsed(FlagDocument, envelope, own)

    seen: Dict[str, int] = {}
    for index, raw in enumerate(segments):
        entry = Entry(
            "segment", index, raw, None, None, Reasons(budget), Reasons(budget)
        )
        entry.found = _parsed(FlagDocumentSegment, raw, entry.structure)
        sid = raw.get("id") if isinstance(raw, Mapping) else None
        if is_segment_id(sid):
            if sid in seen:
                entry.first = seen[sid]
            else:
                seen[sid] = index
                entry.name = sid
        check.segments.append(entry)

    first_of: Dict[str, int] = {}
    for index, raw in enumerate(flags):
        entry = Entry("flag", index, raw, None, None, Reasons(budget), Reasons(budget))
        entry.found = _parsed(FlagDocumentFlag, raw, entry.structure)
        key = raw.get("key") if isinstance(raw, Mapping) else None
        if isinstance(key, str) and _key_passes(key):
            if key in first_of:
                entry.first = first_of[key]
            else:
                first_of[key] = index
                entry.name = key
        check.flags.append(entry)
    return check


def check_flag(
    entry: Entry,
    *,
    status_by_id: Mapping[str, Optional[str]],
    unusable: Collection[str],
    targets: Mapping[str, Any],
    side_rows: Mapping[Any, Sequence[Any]],
    graph: Mapping[str, List[str]],
    resolved: bool = False,
    known: Collection[str] = (),
    written: bool = True,
) -> None:
    """One flag whose structure holds, into ``entry.reasons``: its own entry
    always; when it is *written*, the segments its rules name, each
    prerequisite against *targets* and the graph its list makes (*graph*, by
    key, is every list as it would be stored)."""
    found = entry.found
    if found is None:
        return
    into = entry.reasons
    refused = flag_own_reasons(found, into)
    if not written:
        return
    segment_reference_reasons(found, refused, status_by_id, unusable, into)
    # Its type is one of the four (the structure's): a stand-in names it.
    flag = stand_in(found)[0]
    entry_refused = prerequisite_reasons(
        flag, found, targets, side_rows, into, resolved=resolved, known=known
    )
    name = entry.name
    if name is not None and graph.get(name) and not entry_refused:
        finding = check_graph(graph, name, graph[name])
        if finding is not None:
            into.reason(*graph_reason(finding))


def document_targets(
    check: DocumentCheck,
) -> Tuple[Dict[str, Any], Dict[Any, List[Any]], Dict[str, List[str]]]:
    """Each flag of the document as a prerequisite's target, its side rows,
    and its list, by key. Only a flag of a type this release knows is a
    target: the entry check's messages name the target's type."""
    targets: Dict[str, Any] = {}
    side_rows: Dict[Any, List[Any]] = {}
    graph: Dict[str, List[str]] = {}
    for item in check.flags:
        if item.name is None or item.found is None:
            continue
        graph[item.name] = [sent["key"] for sent in item.found["prerequisites"]]
        if item.found["value_type"] in VALUE_TYPES:
            targets[item.name], side_rows[item.name] = stand_in(item.found)
    return targets, side_rows, graph


def as_problems(check: DocumentCheck) -> List[Problem]:
    """*check* as the export's problems: the document's own first, then each
    segment and flag with a reason, in their order; structure refusals are
    :data:`INVALID` reasons, a second id or key ``duplicate_id`` or
    ``duplicate_key``. Past the caps a problem says how many more it has."""
    problems: List[Problem] = []
    if check.own:
        problems.append(_problem({"kind": "document"}, [check.own]))
    for item in check.entries():
        duplicate = Reasons(Budget(1))
        if item.first is not None:
            duplicate.reason(*_duplicate(item))
        if not (item.structure or item.reasons or duplicate):
            continue
        named = (
            {"kind": item.kind, item.field: item.name}
            if item.name is not None
            else {"kind": item.kind, "position": item.position}
        )
        problems.append(_problem(named, [item.structure, duplicate, item.reasons]))
    return problems


def _duplicate(item: Entry) -> Tuple[str, str]:
    if item.kind == "segment":
        return DUPLICATE_ID, f"{DUPLICATE_ID_MESSAGE} (segments[{item.first}])"
    return DUPLICATE_KEY, f"{DUPLICATE_KEY_MESSAGE} (flags[{item.first}])"


def _problem(named: Dict[str, Any], parts: Sequence[Reasons]) -> Problem:
    reasons = [found.as_reason() for part in parts for found in part.listed]
    more = sum(part.more for part in parts)
    problem = {**named, "reasons": reasons}
    if more:
        problem["more_reasons"] = more
    return problem


def validate_document(
    document: Any,
    *,
    known_segments: Optional[Mapping[str, str]] = None,
    known_flags: Optional[Collection[str]] = None,
) -> List[Problem]:
    """Every reason another installation would refuse *document*, as problems;
    none when it would import. The document's own problem first, then each
    segment and each flag in their order, each with its reasons in the order
    they were found.

    Pure: no session and no I/O. A problem is ``{"kind": "document" |
    "segment" | "flag", "key" | "id" | "position": ..., "reasons": [{"code",
    "message"}]}``, each code one of :data:`REASON_CODES`, and
    ``"more_reasons": n`` when it has more than are listed. A flag is named by
    its key and a segment by its id when that value passed validation and no
    entry before it has it; otherwise by its place (``flags[12]``).

    The bounds come first: past one, the document's own problem is the only
    one, and no entry is read. At most :data:`MAX_LISTED_REASONS` reasons are
    built per entry and :data:`MAX_TOTAL_REASONS` per document; the rest are
    counted.

    *known_segments* (id to status of this installation's segments that are
    not archived) are segments a rule may name besides the document's, which
    wins for an id in both. *known_flags* are the keys of this installation's
    flags: when given, a prerequisite naming a key in neither is
    ``unknown_flag``; a key in *known_flags* alone is not checked here.
    """
    check = read_document(document)
    if check.bounded or not isinstance(document, Mapping):
        return as_problems(check)
    status_by_id: Dict[str, Optional[str]] = dict(known_segments or {})
    unusable = set()
    for item in check.segments:
        if item.found is not None:
            segment_entry_reasons(item.found, item.reasons)
        if item.name is not None:
            status_by_id[item.name] = (
                None if item.found is None else item.found["status"]
            )
            if item.structure or item.reasons:
                unusable.add(item.name)
    targets, side_rows, graph = document_targets(check)
    for item in check.flags:
        check_flag(
            item,
            status_by_id=status_by_id,
            unusable=unusable,
            targets=targets,
            side_rows=side_rows,
            graph=graph,
            resolved=known_flags is not None,
            known=set(known_flags or ()),
        )
    return as_problems(check)
