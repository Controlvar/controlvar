"""
Unleash's client API answer as a flag document (format 1, beta; #2216).

The input is what Unleash's server-side SDKs read: one environment's answer
to ``GET /api/client/features``, ``{"version": 2, "features": [...],
"segments": [...]}``, parsed. The output is a flag document that
``POST /api/v1/feature-flags/import`` reads, with what was not converted, and
what was converted with a difference, in its ``conversion``. Pure: no file,
no network, no database. ``backend.scripts.convert_flags`` reads the files,
applies the caps and writes the result.

* Flags are boolean: an Unleash feature is on or off for a user.
* Names are never rewritten: a feature whose name is not a Controlvar key is
  not converted. A flag's name is its key (the answer has no descriptions).
* A feature is converted only when it is in every file given, with the same
  dependencies in each.
* ``enabled`` is the environment's on or off. Strategies are tried in order
  and any one that matches serves the flag: each becomes a native rule
  (``{"rules": [...]}``) serving to its percentage of the users it matches.
  A strategy that serves no one is dropped; one that serves everyone makes
  the environment on for everyone; a last one with no constraint and under
  100% is the environment's percentage.
* A segment's constraints are copied into each strategy that names it, as
  Unleash's server does for an SDK that does not read segments, so both forms
  of one answer give the same document; no Controlvar segment is made from
  an Unleash segment.
* ``userWithId``'s user ids, and a constraint matching ``userId`` with
  ``IN`` or ``NOT_IN``, become ID-list segments; Controlvar's rules cannot
  match the user id.
* Dependencies become prerequisites on the parent being on.
* What has no equivalent with the same meaning is refused with a sentence
  (:data:`REFUSALS`); a setting Controlvar has no use for is dropped and
  warned. A field this converter does not read refuses the item that holds
  it.

The document is checked with ``validate_document`` before it is returned:
an entry it refuses is moved to ``not_converted`` with the reason codes, with
every flag that requires it or uses it, and the check repeats.

A note names an item by its key, cut to 100 characters, with every character
outside printable ASCII escaped (``shown``). A note never holds a constraint
value, a parameter value or a user id.
"""

from __future__ import annotations

import dataclasses
import json
import re
import uuid
from collections import Counter
from collections.abc import Mapping
from typing import Any, Dict, List, Optional, Set, Tuple

from backend.app.core.flag_prerequisites import MAX_PREREQUISITES
from backend.app.core.flag_values import BOOLEAN
from backend.app.core.targeting_adapter import (
    MAX_LIST_ITEMS,
    MAX_REFERENCED_SEGMENTS,
    SEGMENT_ATTRIBUTE,
)
from backend.app.schemas.flag_document import (
    FORMAT,
    FORMAT_VERSION,
    MAX_FLAGS,
    MAX_MEMBERS,
    MAX_SEGMENTS,
)
from backend.app.schemas.segment import MAX_MEMBER_ID_LENGTH
from backend.app.services.flag_document import (
    TOO_MANY_FLAGS,
    TOO_MANY_MEMBERS,
    TOO_MANY_PATTERNS,
    TOO_MANY_SEGMENTS,
    named_key,
    validate_document,
)
from backend.scripts.convert_launchdarkly import (
    DROPPED,
    ENVIRONMENT_NOT_GIVEN,
    ENVIRONMENTS,
    NAMESPACE,
    SEGMENT_NAME_LENGTH,
    WORD_PATTERN,
    Bounded,
    Conversion,
    Note,
    Tally,
    id_list_entry,
    shown,
)

#: ``source.tool`` of a converted document.
TOOL = "unleash"
#: The document's ``bucketing``: Unleash's own functions, so an import always
#: warns that percentages place users differently.
BUCKETING = {"rollout": "unleash", "split": "unleash"}
#: The ``version`` values of the client API's answer this converter reads.
VERSIONS = (1, 2)

#: The most entries of each list read; past one, the item is not converted.
MAX_STRATEGIES = 100
#: A strategy's constraints, its own and those of the segments it names
#: together, counted before any is copied.
MAX_CONSTRAINTS = 100
MAX_STRATEGY_SEGMENTS = 100
#: A constraint's values (one list condition), except a list of user ids.
MAX_VALUES = MAX_LIST_ITEMS
#: The most dependencies a feature may have (Controlvar's prerequisites).
MAX_DEPENDENCIES = MAX_PREREQUISITES
#: Across the files: the constraints of every strategy, a segment's counted
#: in each strategy that names it, and their values. Past either, the
#: document could not fit a request body (a converted condition takes more
#: than 60 bytes of it, and a value more than 20), so the run stops before
#: any is copied.
MAX_COPIED_CONSTRAINTS = 100_000
MAX_COPIED_VALUES = 250_000
#: The same for the characters of their text values: more than a request
#: body holds (``convert_flags.MAX_REQUEST_BODY_SIZE``), so long values copied
#: many times stop the run before any is copied or checked.
MAX_COPIED_TEXT = 5 * 1024 * 1024
#: The most constraints matching a regular expression across the files, a
#: segment's counted in each strategy that names it. It equals the import's
#: bound on the patterns of one flag document.
MAX_COPIED_PATTERNS = 500

#: The last part of the id of ``userWithId``'s ID list (:func:`segment_id`).
USER_IDS_PATH = "user-ids"

# The fields each object of the answer has (Unleash's client API schemas and
# its feature store; ``description``, ``type``, ``project`` and ``stale`` are
# read by no rule). Any other refuses the item.
TOP_LEVEL_FIELDS = frozenset({"version", "features", "segments", "query", "meta"})
FEATURE_FIELDS = frozenset(
    {
        "name",
        "type",
        "description",
        "enabled",
        "stale",
        "impressionData",
        "project",
        "strategies",
        "variants",
        "dependencies",
    }
)
STRATEGY_FIELDS = frozenset(
    {"name", "parameters", "constraints", "segments", "variants", "disabled"}
)
CONSTRAINT_FIELDS = frozenset(
    {"contextName", "operator", "caseInsensitive", "inverted", "values", "value"}
)
SEGMENT_FIELDS = frozenset({"id", "name", "constraints"})
DEPENDENCY_FIELDS = frozenset({"feature", "enabled", "variants"})
#: The strategies this converter reads, and the parameters each has.
LEGACY_ROLLOUTS = frozenset(
    {"gradualRolloutRandom", "gradualRolloutSessionId", "gradualRolloutUserId"}
)
PARAMETERS = {
    "default": frozenset(),
    "userWithId": frozenset({"userIds"}),
    "flexibleRollout": frozenset({"rollout", "stickiness", "groupId"}),
    **{name: frozenset({"percentage", "groupId"}) for name in LEGACY_ROLLOUTS},
}

#: The context fields an Unleash SDK fills in itself. A Controlvar request
#: carries an attribute only when the code sends it, so a rule on one is
#: refused (``userId`` is the user's id, converted through an ID list).
SDK_FIELDS = frozenset(
    {"appName", "environment", "sessionId", "currentTime", "remoteAddress"}
)
USER_ID = "userId"

#: Unleash's operators, and Controlvar's native words for them.
_LISTS = {"IN": False, "NOT_IN": True}  # the value: whether it is negated
_TEXT = {
    "STR_CONTAINS": "contains",
    "STR_STARTS_WITH": "starts_with",
    "STR_ENDS_WITH": "ends_with",
}
_NUMBERS = {
    "NUM_EQ": None,
    "NUM_GT": "gt",
    "NUM_GTE": "gte",
    "NUM_LT": "lt",
    "NUM_LTE": "lte",
}
_VERSIONS = {
    "SEMVER_EQ": "eq",
    "SEMVER_GT": "gt",
    "SEMVER_LT": "lt",
    "SEMVER_GTE": "gte",
    "SEMVER_LTE": "lte",
}
_DATES = frozenset({"DATE_AFTER", "DATE_BEFORE"})
_ADDRESSES = frozenset({"IN_CIDR"})
REGEX = "REGEX"
#: Every operator this converter knows.
KNOWN_OPERATORS = (
    frozenset(_LISTS)
    | frozenset(_TEXT)
    | frozenset(_NUMBERS)
    | frozenset(_VERSIONS)
    | _DATES
    | _ADDRESSES
    | {REGEX}
)

#: An operator name a note may repeat.
OPERATOR_PATTERN = re.compile(r"[A-Z][A-Z_]{0,39}")
#: A rollout or a percentage: a whole number, read as text (Unleash sends
#: every parameter as text).
PERCENT_PATTERN = re.compile(r"[0-9]{1,3}")
#: A number a rule compares with: a plain decimal. Not ``float``, which reads
#: ``1_0``, ``inf`` and ``nan``; at most 15 digits before the point, so a
#: whole number is exact.
DECIMAL_PATTERN = re.compile(r"-?[0-9]{1,15}(?:\.[0-9]{1,15})?")
#: A version a rule compares with: a full semantic version (major, minor and
#: patch, each at most 15 digits, then a pre-release and build metadata), no
#: ``v``. Checked only on a value of at most :data:`VERSION_LENGTH`
#: characters.
VERSION_PATTERN = re.compile(
    r"(?:0|[1-9][0-9]{0,14})\.(?:0|[1-9][0-9]{0,14})\.(?:0|[1-9][0-9]{0,14})"
    r"(?:-([0-9A-Za-z-]{1,64}(?:\.[0-9A-Za-z-]{1,64}){0,15}))?"
    r"(?:\+[0-9A-Za-z-]{1,64}(?:\.[0-9A-Za-z-]{1,64}){0,15})?"
)
VERSION_LENGTH = 256
#: What JavaScript's ``trim`` and ``\\s`` remove: Unleash trims a value, and
#: splits ``userIds`` on commas with these around them. Written as code
#: points: most of them are invisible.
JS_SPACE = "".join(
    chr(code)
    for code in (
        0x09,
        0x0A,
        0x0B,
        0x0C,
        0x0D,
        0x20,
        0xA0,
        0x1680,
        *range(0x2000, 0x200B),
        0x2028,
        0x2029,
        0x202F,
        0x205F,
        0x3000,
        0xFEFF,
    )
)

# ---------------------------------------------------------------------------
# The fixed sentences
# ---------------------------------------------------------------------------

#: The first warning of every document (``conversion.warnings[0]``, keyed by
#: the source) and the first line on stderr.
FIXED_WARNING = (
    "Unleash's client API sends no descriptions or tags: each flag's name is its "
    "key, and neither is converted. Percentages place users differently than "
    "Unleash did. Four kinds of condition can answer differently than in "
    "Unleash, which compares text: an attribute sent as a list, a number, or true "
    "or false; a version with a v before it (v1.2.3), which Controlvar reads and "
    "Unleash does not (a version with fewer than three parts, such as 2.1, is "
    "read by neither); a number written in another way (0x10, 1_000 or inf) or "
    "left empty, which the two read differently; and an attribute inside a "
    "nested object or with a user, device or app prefix, which Controlvar also "
    'finds (a rule on country matches {"user": {"country": "us"}} and '
    "user.country), while Unleash reads only the field named, or the same name "
    "in properties."
)

EXTRA_TOP_LEVEL = (
    "The {environment} file has top-level fields besides version, features, "
    "segments, query and meta; they are not read."
)
EVERY_FLAG_HAS_FIELD = (
    "Every flag has a field this converter does not read{named}: Unleash's "
    "format has changed. Check for a newer Controlvar release."
)

#: The reasons a feature is not converted, by name. Each is fixed text; the
#: placeholders take validated things only: an environment, a strategy's
#: number, a count, a known operator or field name, a key that passes the key
#: rule.
REFUSALS = {
    "not_an_object": "it is not a JSON object",
    "no_name": "it has no name",
    "field_type": "its {field} is not {kind}",
    "unknown_field": "it has a field this converter does not read{named}",
    "key_rule": (
        "its name is not a Controlvar key (lowercase letters, digits, hyphens and "
        "underscores, starting with a letter or a digit, at most 100 characters; "
        "no dots or capitals). Your code calls the flag by its name: rename it in "
        "Unleash and in your code, then convert again"
    ),
    "twice": "it is in the {environment} file twice",
    "missing_in": (
        "it is not in the {environment} file. Fetch every environment's file at "
        "the same time, then convert again"
    ),
    "no_strategies": "it has no list of strategies in {environment}",
    "all_disabled": "every one of its strategies in {environment} is disabled",
    "variants": "it has variants, which a Controlvar boolean flag has none of",
    "strategy_variants": (
        "{where} has variants, which a Controlvar boolean flag has none of"
    ),
    "strategy_kind": (
        "{where} is of a kind{named} that Controlvar has no equivalent for with "
        "the same meaning"
    ),
    "legacy_rollout": (
        "{where} is an older gradual rollout (gradualRolloutRandom, "
        "gradualRolloutSessionId or gradualRolloutUserId) above 0%. Use a "
        "flexible rollout in Unleash, then convert again"
    ),
    "rollout": "{where} has a percentage that is not a whole number from 0 to 100",
    "session_stickiness": (
        "{where} places users by session (stickiness sessionId), which a "
        "Controlvar request does not carry"
    ),
    "partial_not_last": (
        "{where} serves a percentage of the users it matches and is not the last "
        "strategy: Unleash then tries the next strategy for the others, and "
        "Controlvar does not"
    ),
    "too_many": "{where} has more than {limit} {things}",
    "case_insensitive": (
        "{where} ignores case (caseInsensitive), which Controlvar has no "
        "equivalent for with the same meaning"
    ),
    "dates": (
        "{where} compares dates (DATE_AFTER or DATE_BEFORE), which Controlvar has "
        "no equivalent for with the same meaning"
    ),
    "addresses": (
        "{where} compares IP addresses (IN_CIDR), which Controlvar has no "
        "equivalent for with the same meaning"
    ),
    "unknown_operator": (
        "{where} uses Unleash's operator{named}, which Controlvar has no "
        "equivalent for with the same meaning"
    ),
    "inverted": (
        "{where} inverts an operator ({operator}) that Controlvar has no inverted "
        "form of with the same meaning"
    ),
    "sdk_field": (
        "{where} reads {field}, which an Unleash SDK fills in itself and a "
        "Controlvar request carries only when your code sends it"
    ),
    "attribute_name": (
        "{where} reads a field whose name Controlvar does not accept (letters, "
        "digits, underscores and dots, at most 100 characters)"
    ),
    "user_id_operator": (
        "{where} compares userId with an operator other than IN or NOT_IN; a "
        "Controlvar rule matches the user's id only through an ID-list segment"
    ),
    "not_text": "{where} lists a value that is not text",
    "blank_value": (
        "{where} lists a value of spaces only, which Unleash trims to an empty value"
    ),
    "member_length": (
        f"{{where}} lists a user id longer than {MAX_MEMBER_ID_LENGTH} characters"
    ),
    "not_a_number": (
        "{where} compares numbers with a value that is not a plain decimal number"
    ),
    "not_a_version": (
        "{where} compares versions with a value that is not a full version "
        "(major.minor.patch, no v)"
    ),
    "no_pattern": "{where} matches a regular expression it does not give",
    "segment_missing": "{where} names a segment that is not in the file",
    "segment_unreadable": (
        "{where} names a segment that is in the file twice, or that has a field "
        "this converter does not read"
    ),
    "too_many_lists": (
        "it uses more than {limit} ID lists in {environment}; a Controlvar flag "
        "uses at most {limit} segments in each environment"
    ),
    "dependency_off": (
        "it depends on another flag being off, which a Controlvar prerequisite "
        "cannot require"
    ),
    "dependency_variant": (
        "it depends on another flag's variants, which a Controlvar boolean flag "
        "has none of"
    ),
    "dependency_chain": (
        "it depends on {flag}, which has dependencies of its own; Unleash then "
        "serves the flag to no one"
    ),
    "dependency_missing": "it depends on {flag}, which is not converted",
    "dependencies_differ": (
        "its dependencies differ between environments; Controlvar's prerequisites "
        "are the same in every environment"
    ),
    "refused_by_controlvar": "Controlvar would refuse it ({codes})",
}

#: Settings Controlvar has none of, as warnings.
IMPRESSION_DATA = DROPPED.format(setting="Impression data (impressionData)")
DISABLED = (
    "A disabled strategy is not converted; Unleash does not use one either. The "
    "rest of the flag is."
)
RANDOM = (
    "It places users in a percentage at random on each request (stickiness "
    "random); Controlvar places them by user id."
)
FIELD_STICKINESS = (
    "It places users in a percentage by another field (stickiness); Controlvar "
    "places them by user id, among the users who send that field."
)
PATTERN = (
    "A constraint matches a regular expression; Controlvar reads it as RE2, and "
    "Unleash's syntax can differ: check it with a user you know. Controlvar does "
    "not evaluate a regular expression against a value longer than 256 "
    "characters; such a request gets the flag disabled, with reason error, "
    "unless a strategy before it matches."
)


class Refused(Exception):
    """A feature is not converted, for the reason given (a fixed sentence)."""

    def __init__(self, name: str, **values: Any) -> None:
        super().__init__(name)
        self.values = values
        self.reason = REFUSALS[name].format(**values)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _named(word: Any) -> str:
    """`` (word)`` when *word* may be repeated in a note, else nothing."""
    if isinstance(word, str) and WORD_PATTERN.fullmatch(word):
        return f" ({word})"
    return ""


def segment_id(source: str, environment: str, *path: str) -> str:
    """An ID-list segment's id: ``uuid5(NAMESPACE,
    "unleash/<source>/<environment>/<path...>")``, the path being
    ``flag/<key>/strategy/<n>/user-ids`` for ``userWithId``'s user ids and
    ``flag/<key>/strategy/<n>/constraint/<m>`` for a ``userId`` constraint.
    ``n`` is the strategy's place in the answer's list, from 0, before any
    is dropped; ``m`` counts that strategy's ``userId`` constraints only, from
    0, in the order :func:`_combined` sorts them."""
    name = "/".join((TOOL, source, environment, *path))
    return str(uuid.uuid5(NAMESPACE, name))


def _int(value: Any) -> Optional[int]:
    """*value* as a whole number (a float with no fraction too), never a
    boolean."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _fields(raw: Any, known: frozenset) -> Mapping[str, Any]:
    """*raw* as an object whose fields are all *known*: the field count is
    read before any field."""
    if not isinstance(raw, Mapping):
        raise Refused("not_an_object")
    if len(raw) > len(known):
        raise Refused("unknown_field", named="")
    for name in raw:
        if name not in known:
            raise Refused("unknown_field", named=_named(name))
    return raw


def _optional(raw: Mapping[str, Any], name: str, kind: type, words: str) -> Any:
    """A field that may be absent or null."""
    value = raw.get(name)
    if value is None:
        return None
    if kind is bool and not isinstance(value, bool):
        raise Refused("field_type", field=name, kind=words)
    if kind is not bool and not isinstance(value, kind):
        raise Refused("field_type", field=name, kind=words)
    return value


def _list(raw: Mapping[str, Any], name: str) -> List[Any]:
    """A list field, absent or null as empty."""
    value = _optional(raw, name, list, "a list")
    return [] if value is None else value


def _attribute_ok(name: str) -> bool:
    """Controlvar's attribute rule: letters, digits, underscores and dots, at
    most 100 characters."""
    return (
        0 < len(name) <= 100
        and name.replace("_", "").replace(".", "").isalnum()
        and name.isprintable()
    )


def _percent(value: Any) -> Optional[int]:
    """A rollout or a percentage, 0 to 100, as text or a whole number."""
    if isinstance(value, str) and PERCENT_PATTERN.fullmatch(value):
        number = int(value)
    else:
        number = _int(value)
    if number is None or not 0 <= number <= 100:
        return None
    return number


def _number(value: Any) -> Optional[Any]:
    """A rule's number: a plain decimal as text."""
    if not isinstance(value, str) or not DECIMAL_PATTERN.fullmatch(value):
        return None
    return float(value) if "." in value else int(value)


def _full_version(value: Any) -> Optional[str]:
    """A rule's version: a full semantic version as text, else ``None``."""
    if not isinstance(value, str) or len(value) > VERSION_LENGTH:
        return None
    found = VERSION_PATTERN.fullmatch(value)
    if found is None:
        return None
    if found.group(1) is not None:
        for part in found.group(1).split("."):
            if part.isdigit() and len(part) > 1 and part[0] == "0":
                return None
    return value


def user_ids(text: str) -> List[str]:
    """``userWithId``'s ``userIds`` as Unleash reads them: split on commas,
    with the spaces around each comma removed, empty ones dropped. Linear in
    the text's length; :func:`check_bounds` has counted its commas before."""
    pieces = text.split(",")
    last = len(pieces) - 1
    found = []
    for index, piece in enumerate(pieces):
        if index > 0:
            piece = piece.lstrip(JS_SPACE)
        if index < last:
            piece = piece.rstrip(JS_SPACE)
        if piece:
            found.append(piece)
    return found


def _cleaned(values: List[Any], where: str) -> List[str]:
    """A constraint's values as Unleash reads them: an empty one dropped,
    then each trimmed. One that only trimming empties is refused: Unleash
    would compare it as empty, and an empty value is no value here."""
    found = []
    for value in values:
        if not isinstance(value, str):
            raise Refused("not_text", where=where)
        if value == "":
            continue
        trimmed = value.strip(JS_SPACE)
        if trimmed == "":
            raise Refused("blank_value", where=where)
        found.append(trimmed)
    return found


def _key(raw: Any) -> str:
    """One canonical text per constraint: equal constraints, equal texts."""
    return json.dumps(raw, sort_keys=True, ensure_ascii=True, separators=(",", ":"))


def _condition(attribute: str, operator: str, value: Any, extra: Any = None) -> Dict:
    condition = {"attribute": attribute, "operator": operator, "value": value}
    if extra is not None:
        condition["additional_value"] = extra
    return condition


def _group(operator: str, conditions: List[Dict], groups: List[Dict]) -> Dict:
    return {"operator": operator, "conditions": conditions, "groups": groups}


def _any_of(attribute: str, operator: str, values: List[str]) -> Tuple[List, List]:
    """``(conditions, groups)`` matching when one of *values* does; none, no
    user (an empty list, as an ``in []`` condition)."""
    if not values:
        return [_condition(attribute, "in", [])], []
    conditions = [_condition(attribute, operator, value) for value in values]
    if len(conditions) == 1:
        return conditions, []
    return [], [_group("or", conditions, [])]


def _absent_or(attribute: str, conditions: List[Dict]) -> Dict:
    """A group matching a user without *attribute* (or with it empty), or
    one for whom every condition holds: Unleash turns an inverted or a
    ``NOT_IN`` constraint's answer for an absent field into true."""
    absent = _condition(attribute, "is_null", None)
    if len(conditions) == 1:
        return _group("or", [absent, *conditions], [])
    return _group("or", [absent], [_group("and", conditions, [])])


# ---------------------------------------------------------------------------
# The result
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class Part:
    """One constraint, converted: conditions and groups that must all hold;
    or the user-id list it becomes."""

    conditions: List[Dict[str, Any]] = dataclasses.field(default_factory=list)
    groups: List[Dict[str, Any]] = dataclasses.field(default_factory=list)
    user_ids: Optional[List[str]] = None
    negated: bool = False
    pattern: bool = False


@dataclasses.dataclass
class Strategy:
    """One strategy, read: the percentage it serves, its conditions, the ID
    lists it makes, and why it is dropped (``None``: it is not)."""

    index: int
    percent: int
    conditions: List[Dict[str, Any]]
    groups: List[Dict[str, Any]]
    lists: List[Dict[str, Any]]
    warnings: Set[str]
    dropped: Optional[str] = None  # "zero" | "disabled" | "superseded"

    @property
    def everyone(self) -> bool:
        return self.percent == 100 and not self.conditions and not self.groups


@dataclasses.dataclass
class FlagOut:
    entry: Dict[str, Any]
    key: str
    dependencies: List[str]  # parent names, sorted
    owned: List[Dict[str, Any]]  # its ID-list segments
    warnings: Set[str]
    items: Counter  # (kind, outcome) of its strategies and constraints


def source_items(raw_feature: Any) -> Counter:
    """A feature's strategies and their own constraints in one file, counted
    as they are (lists capped), whatever happens to them."""
    items: Counter = Counter()
    if not isinstance(raw_feature, Mapping):
        return items
    strategies = raw_feature.get("strategies")
    if not isinstance(strategies, list):
        return items
    for raw in strategies[: MAX_STRATEGIES + 1]:
        items["strategy"] += 1
        constraints = raw.get("constraints") if isinstance(raw, Mapping) else None
        if isinstance(constraints, list):
            items["constraint"] += len(constraints[: MAX_CONSTRAINTS + 1])
    return items


# ---------------------------------------------------------------------------
# The bounds, on the raw files, before any entry is converted
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class _Copied:
    """What one strategy, or one segment, adds when it is copied."""

    constraints: int = 0
    values: int = 0
    lists: int = 0
    user_ids: int = 0
    #: The characters of the constraints' text values.
    text: int = 0
    #: The constraints matching a regular expression.
    patterns: int = 0

    def add(self, other: "_Copied") -> None:
        self.constraints += other.constraints
        self.values += other.values
        self.lists += other.lists
        self.user_ids += other.user_ids
        self.text += other.text
        self.patterns += other.patterns


def _constraints_copied(constraints: List[Any]) -> _Copied:
    found = _Copied(constraints=len(constraints))
    for raw in constraints:
        if not isinstance(raw, Mapping):
            continue
        operator = raw.get("operator")
        if not isinstance(operator, str):
            operator = None
        values = raw.get("values")
        count = len(values) if isinstance(values, list) else 0
        if count:
            found.text += sum(len(v) for v in values if isinstance(v, str))
        value = raw.get("value")
        if isinstance(value, str):
            found.text += len(value)
        if operator == REGEX:
            found.patterns += 1
        if raw.get("contextName") == USER_ID and operator in _LISTS:
            found.lists += 1
            found.user_ids += count
        else:
            found.values += count
    return found


def _segment_counts(data: Mapping[str, Any]) -> Dict[int, _Copied]:
    """Each readable segment's counts, by id; a segment past the caps is left
    out: no strategy can name it."""
    counts: Dict[int, _Copied] = {}
    segments = data.get("segments")
    for raw in segments if isinstance(segments, list) else ():
        if not isinstance(raw, Mapping):
            continue
        sid = _int(raw.get("id"))
        constraints = raw.get("constraints")
        if sid is None or not isinstance(constraints, list):
            continue
        if len(constraints) <= MAX_CONSTRAINTS:
            counts[sid] = _constraints_copied(constraints)
    return counts


def _strategy_copied(raw: Any, segments: Mapping[int, _Copied]) -> _Copied:
    """What one strategy adds, read off the raw object; nothing for one
    that is disabled or past a cap, which is not converted."""
    if not isinstance(raw, Mapping) or raw.get("disabled") is True:
        return _Copied()
    own = raw.get("constraints")
    own = own if isinstance(own, list) else []
    named = raw.get("segments")
    named = named if isinstance(named, list) else []
    if len(own) > MAX_CONSTRAINTS or len(named) > MAX_STRATEGY_SEGMENTS:
        return _Copied()
    found = _constraints_copied(own)
    for value in named:
        sid = _int(value)
        if sid is not None and sid in segments:
            found.add(segments[sid])
    if found.constraints > MAX_CONSTRAINTS:
        return _Copied()
    parameters = raw.get("parameters")
    if raw.get("name") == "userWithId" and isinstance(parameters, Mapping):
        text = parameters.get("userIds")
        if isinstance(text, str) and text:
            found.lists += 1
            # The commas are counted, the text is not split.
            found.user_ids += text.count(",") + 1
    return found


def check_bounds(files: Mapping[str, Mapping[str, Any]]) -> Optional[str]:
    """Why the files would give a document past a bound if every item were
    converted, or ``None``. Read off the raw objects: the features of each
    file, then, across the files, the ID lists and user ids the strategies
    make and the constraints they hold, each segment's counted in every
    strategy that names it."""
    for environment, data in files.items():
        features = len(data["features"])
        if features > MAX_FLAGS:
            return (
                f"The {environment} file has {features:,} features; a flag "
                f"document holds at most {MAX_FLAGS:,} flags."
            )
    total = _Copied()
    for data in files.values():
        segments = _segment_counts(data)
        for feature in data["features"]:
            if not isinstance(feature, Mapping):
                continue
            strategies = feature.get("strategies")
            if not isinstance(strategies, list) or len(strategies) > MAX_STRATEGIES:
                continue
            for raw in strategies:
                total.add(_strategy_copied(raw, segments))
    if total.lists > MAX_SEGMENTS:
        return (
            f"The files' strategies would make {total.lists:,} ID-list segments "
            f"(userWithId, and userId with IN or NOT_IN); a flag document holds at "
            f"most {MAX_SEGMENTS:,} segments."
        )
    if total.user_ids > MAX_MEMBERS:
        return (
            f"The files list {total.user_ids:,} user ids in strategies and "
            f"constraints together; a flag document holds at most {MAX_MEMBERS:,}."
        )
    if total.constraints > MAX_COPIED_CONSTRAINTS:
        return (
            f"The files' strategies hold {total.constraints:,} constraints, a "
            f"segment's counted in each strategy that names it; a flag document "
            f"holds fewer than {MAX_COPIED_CONSTRAINTS:,}."
        )
    if total.values > MAX_COPIED_VALUES:
        return (
            f"The files' constraints hold {total.values:,} values, a segment's "
            f"counted in each strategy that names it; a flag document holds fewer "
            f"than {MAX_COPIED_VALUES:,}."
        )
    if total.text > MAX_COPIED_TEXT:
        return (
            f"The files' constraints hold {total.text:,} characters of values, a "
            f"segment's counted in each strategy that names it; a flag document "
            f"holds at most {MAX_COPIED_TEXT:,} bytes."
        )
    if total.patterns > MAX_COPIED_PATTERNS:
        return (
            f"The files' constraints hold {total.patterns:,} regular expressions "
            f"(REGEX), a segment's counted in each strategy that names it; a flag "
            f"document holds at most {MAX_COPIED_PATTERNS:,}."
        )
    return None


# ---------------------------------------------------------------------------
# Segments and constraints
# ---------------------------------------------------------------------------

#: A segment that cannot be read: in the file twice, or not one the client
#: API sends.
_UNREADABLE = "unreadable"
#: A segment with more constraints than one strategy may hold.
_TOO_MANY = "too many"

#: A file's segments by id: each one's constraints with their canonical
#: texts, or why it cannot be used.
Segments = Mapping[int, Any]


def segment_map(data: Mapping[str, Any]) -> Dict[int, Any]:
    """The file's segments by id: each one's constraints with their
    canonical texts (made once per constraint, however many strategies name
    it), or :data:`_UNREADABLE` or :data:`_TOO_MANY`. A segment's name is not
    read."""
    found: Dict[int, Any] = {}
    segments = data.get("segments")
    for raw in segments if isinstance(segments, list) else ():
        if not isinstance(raw, Mapping):
            continue
        sid = _int(raw.get("id"))
        if sid is None:
            continue
        if sid in found:
            found[sid] = _UNREADABLE
            continue
        try:
            segment = _fields(raw, SEGMENT_FIELDS)
            constraints = _list(segment, "constraints")
        except Refused:
            found[sid] = _UNREADABLE
            continue
        if len(constraints) > MAX_CONSTRAINTS:
            found[sid] = _TOO_MANY
            continue
        found[sid] = [(_key(c), c) for c in constraints]
    return found


def _too_many_constraints(where: str) -> Refused:
    return Refused(
        "too_many",
        where=where,
        limit=MAX_CONSTRAINTS,
        things="constraints, a segment's counted",
    )


def _combined(raw: Mapping[str, Any], segments: Segments, where: str) -> List[Any]:
    """A strategy's constraints and those of the segments it names: counted
    first, then each one's canonical text made once, equal ones merged, and
    sorted by that text. Unleash's server sends them in either form (its
    segments by id, or copied into the strategy in no set order), and both
    give the same list."""
    own = _list(raw, "constraints")
    named = _list(raw, "segments")
    if len(named) > MAX_STRATEGY_SEGMENTS:
        raise Refused(
            "too_many", where=where, limit=MAX_STRATEGY_SEGMENTS, things="segments"
        )
    copied: List[List[Tuple[str, Any]]] = []
    count = len(own)
    for value in named:
        sid = _int(value)
        if sid is None or sid not in segments:
            raise Refused("segment_missing", where=where)
        constraints = segments[sid]
        if constraints == _UNREADABLE:
            raise Refused("segment_unreadable", where=where)
        if constraints == _TOO_MANY:
            raise _too_many_constraints(where)
        copied.append(constraints)
        count += len(constraints)
    if count > MAX_CONSTRAINTS:
        raise _too_many_constraints(where)
    merged: Dict[str, Any] = {_key(c): c for c in own}
    for constraints in copied:
        for text, constraint in constraints:
            merged.setdefault(text, constraint)
    return [merged[text] for text in sorted(merged)]


def _constraint(raw: Any, where: str) -> Part:
    """One constraint as a :class:`Part`. Raises :class:`Refused`."""
    constraint = _fields(raw, CONSTRAINT_FIELDS)
    name = _optional(constraint, "contextName", str, "text")
    op = _optional(constraint, "operator", str, "text")
    inverted = _optional(constraint, "inverted", bool, "true or false") or False
    if _optional(constraint, "caseInsensitive", bool, "true or false"):
        raise Refused("case_insensitive", where=where)
    values = _list(constraint, "values")
    value = _optional(constraint, "value", str, "text")

    if op in _DATES:
        raise Refused("dates", where=where)
    if op in _ADDRESSES:
        raise Refused("addresses", where=where)
    if op not in KNOWN_OPERATORS:
        named = (
            f' "{op}"' if isinstance(op, str) and OPERATOR_PATTERN.fullmatch(op) else ""
        )
        raise Refused("unknown_operator", where=where, named=named)
    if name is None:
        raise Refused("field_type", field="contextName", kind="text")

    if name == USER_ID:
        if op not in _LISTS:
            raise Refused("user_id_operator", where=where)
        if len(values) > MAX_MEMBERS:
            raise Refused("too_many", where=where, limit=MAX_MEMBERS, things="values")
        ids = _cleaned(values, where)
        if any(len(i) > MAX_MEMBER_ID_LENGTH for i in ids):
            raise Refused("member_length", where=where)
        return Part(user_ids=ids, negated=_LISTS[op] != inverted)
    if name in SDK_FIELDS:
        raise Refused("sdk_field", where=where, field=name)
    if not _attribute_ok(name):
        raise Refused("attribute_name", where=where)
    if len(values) > MAX_VALUES:
        raise Refused("too_many", where=where, limit=MAX_VALUES, things="values")

    if op in _LISTS:
        cleaned = _cleaned(values, where)
        if _LISTS[op] != inverted:
            return Part(
                groups=[_absent_or(name, [_condition(name, "not_in", cleaned)])]
            )
        return Part(conditions=[_condition(name, "in", cleaned)])
    if op in _TEXT:
        cleaned = _cleaned(values, where)
        if inverted and op != "STR_CONTAINS":
            raise Refused("inverted", where=where, operator=op)
        if inverted:
            if not cleaned:
                # Contains none of no value: every user.
                negated = [_condition(name, "not_in", [])]
            else:
                negated = [_condition(name, "not_contains", v) for v in cleaned]
            return Part(groups=[_absent_or(name, negated)])
        conditions, groups = _any_of(name, _TEXT[op], cleaned)
        return Part(conditions=conditions, groups=groups)
    if inverted:
        raise Refused("inverted", where=where, operator=op)
    if op in _NUMBERS:
        number = _number(value)
        if number is None:
            raise Refused("not_a_number", where=where)
        if _NUMBERS[op] is None:
            return Part(
                conditions=[
                    _condition(name, "gte", number),
                    _condition(name, "lte", number),
                ]
            )
        return Part(conditions=[_condition(name, _NUMBERS[op], number)])
    if op in _VERSIONS:
        version = _full_version(value)
        if version is None:
            raise Refused("not_a_version", where=where)
        return Part(
            conditions=[_condition(name, "semantic_version", version, _VERSIONS[op])]
        )
    # REGEX: passed through, never compiled here; Controlvar reads RE2.
    if value is None:
        raise Refused("no_pattern", where=where)
    return Part(conditions=[_condition(name, "match_regex", value)], pattern=True)


# ---------------------------------------------------------------------------
# Strategies and environments
# ---------------------------------------------------------------------------


def _segment_name(text: str, environment: str) -> str:
    return f"{text} ({environment})"[:SEGMENT_NAME_LENGTH]


def _strategy(
    key: str,
    raw: Any,
    index: int,
    environment: str,
    source: str,
    segments: Segments,
) -> Strategy:
    """One strategy. Raises :class:`Refused`."""
    where = f"strategy {index + 1} in {environment}"
    strategy = _fields(raw, STRATEGY_FIELDS)
    name = _optional(strategy, "name", str, "text")
    out = Strategy(index, 100, [], [], [], set())
    if _optional(strategy, "disabled", bool, "true or false"):
        out.dropped = "disabled"
        out.warnings.add(DISABLED)
        return out
    if _list(strategy, "variants"):
        raise Refused("strategy_variants", where=where)
    if name not in PARAMETERS:
        raise Refused("strategy_kind", where=where, named=_named(name))
    parameters = _optional(strategy, "parameters", Mapping, "an object") or {}
    _fields(parameters, PARAMETERS[name])

    path = ("flag", key, "strategy", str(index))
    if name in LEGACY_ROLLOUTS:
        percent = _percent(parameters.get("percentage"))
        if percent is None:
            raise Refused("rollout", where=where)
        if percent:
            raise Refused("legacy_rollout", where=where)
        out.percent = 0
    elif name == "flexibleRollout":
        percent = _percent(parameters.get("rollout"))
        if percent is None:
            raise Refused("rollout", where=where)
        out.percent = percent
        _optional(parameters, "groupId", str, "text")
        stickiness = _optional(parameters, "stickiness", str, "text") or "default"
        if stickiness == "sessionId":
            raise Refused("session_stickiness", where=where)
        if stickiness == "random":
            if 0 < percent < 100:
                out.warnings.add(RANDOM)
        elif stickiness not in ("default", USER_ID):
            if stickiness in SDK_FIELDS:
                raise Refused("sdk_field", where=where, field=stickiness)
            if not _attribute_ok(stickiness):
                raise Refused("attribute_name", where=where)
            # Unleash serves no one without the field, even at 100%.
            out.conditions.append(_condition(stickiness, "is_not_null", None))
            if 0 < percent < 100:
                out.warnings.add(FIELD_STICKINESS)
    elif name == "userWithId":
        text = _optional(parameters, "userIds", str, "text") or ""
        ids = user_ids(text)
        if any(len(i) > MAX_MEMBER_ID_LENGTH for i in ids):
            raise Refused("member_length", where=where)
        sid = segment_id(source, environment, *path, USER_IDS_PATH)
        out.lists.append(
            id_list_entry(
                sid,
                _segment_name(f"{key} strategy {index + 1} users", environment),
                ids,
            )
        )
        out.conditions.append(_condition(SEGMENT_ATTRIBUTE, "in_segment", sid))

    lists = 0
    for constraint in _combined(strategy, segments, where):
        part = _constraint(constraint, f"a constraint of {where}")
        if part.pattern:
            out.warnings.add(PATTERN)
        if part.user_ids is not None:
            sid = segment_id(source, environment, *path, "constraint", str(lists))
            lists += 1
            out.lists.append(
                id_list_entry(
                    sid,
                    _segment_name(
                        f"{key} strategy {index + 1} userId {lists}", environment
                    ),
                    part.user_ids,
                )
            )
            word = "not_in_segment" if part.negated else "in_segment"
            out.conditions.append(_condition(SEGMENT_ATTRIBUTE, word, sid))
            continue
        out.conditions.extend(part.conditions)
        out.groups.extend(part.groups)
    if out.percent == 0:
        out.dropped = "zero"
    return out


def _environment(
    key: str,
    feature: Mapping[str, Any],
    environment: str,
    source: str,
    segments: Segments,
    out: FlagOut,
) -> Dict[str, Any]:
    """What the flag serves in one environment."""
    enabled = _optional(feature, "enabled", bool, "true or false")
    if enabled is None:
        raise Refused("field_type", field="enabled", kind="true or false")
    raw_strategies = feature.get("strategies")
    if not isinstance(raw_strategies, list):
        # Unleash serves a feature with no strategies list to no one; only a
        # list that arrives empty is on for everyone.
        raise Refused("no_strategies", environment=environment)
    if len(raw_strategies) > MAX_STRATEGIES:
        raise Refused("too_many", where="it", limit=MAX_STRATEGIES, things="strategies")
    settings = {
        "is_active": enabled,
        "rollout_percentage": 0,
        "targeting_rules": None,
        "split": None,
    }
    if not raw_strategies:
        settings["rollout_percentage"] = 100
        return settings

    strategies = [
        _strategy(key, raw, index, environment, source, segments)
        for index, raw in enumerate(raw_strategies)
    ]
    if all(s.dropped == "disabled" for s in strategies):
        raise Refused("all_disabled", environment=environment)
    serving = [s for s in strategies if s.dropped is None]
    if any(s.everyone for s in serving):
        # One serves everyone: the others add nothing.
        for s in serving:
            if not s.everyone:
                s.dropped = "superseded"
        settings["rollout_percentage"] = 100
        serving = []
    for place, s in enumerate(serving):
        if s.percent < 100 and place != len(serving) - 1:
            raise Refused(
                "partial_not_last", where=f"strategy {s.index + 1} in {environment}"
            )
    rules = []
    for s in serving:
        if not s.conditions and not s.groups:
            # The last, with no constraint: every user it reaches.
            settings["rollout_percentage"] = s.percent
            continue
        rules.append(
            {
                "id": f"strategy-{s.index}",
                "priority": len(rules),
                "rollout_percentage": s.percent,
                "rule": _group("and", s.conditions, s.groups),
            }
        )
        out.owned.extend(s.lists)
    lists = sum(len(s.lists) for s in serving)
    if lists > MAX_REFERENCED_SEGMENTS:
        raise Refused(
            "too_many_lists", limit=MAX_REFERENCED_SEGMENTS, environment=environment
        )
    if rules:
        settings["targeting_rules"] = {"rules": rules}

    for s in strategies:
        outcome = "dropped" if s.dropped else ("warned" if s.warnings else "converted")
        out.items[("strategy", outcome)] += 1
        out.warnings.update(s.warnings)
        raw = raw_strategies[s.index]
        constraints = raw.get("constraints") if isinstance(raw, Mapping) else None
        for constraint in constraints if isinstance(constraints, list) else ():
            if outcome == "dropped":
                out.items[("constraint", "dropped")] += 1
            elif (
                isinstance(constraint, Mapping) and constraint.get("operator") == REGEX
            ):
                out.items[("constraint", "warned")] += 1
            else:
                out.items[("constraint", "converted")] += 1
    return settings


def _dependencies(feature: Mapping[str, Any]) -> List[str]:
    """The parents a feature depends on being on, sorted. Raises
    :class:`Refused`."""
    raw = _list(feature, "dependencies")
    if len(raw) > MAX_DEPENDENCIES:
        raise Refused(
            "too_many", where="it", limit=MAX_DEPENDENCIES, things="dependencies"
        )
    parents = set()
    for entry in raw:
        dependency = _fields(entry, DEPENDENCY_FIELDS)
        parent = _optional(dependency, "feature", str, "text")
        if parent is None:
            raise Refused("field_type", field="dependencies", kind="a list of features")
        if _optional(dependency, "enabled", bool, "true or false") is False:
            raise Refused("dependency_off")
        if _list(dependency, "variants"):
            raise Refused("dependency_variant")
        parents.add(parent)
    return sorted(parents)


def _flag(
    key: str,
    raws: Mapping[str, Any],
    source: str,
    segments: Mapping[str, Segments],
) -> FlagOut:
    """One feature, from each environment's file (*raws*). Raises
    :class:`Refused`."""
    features = {}
    for environment, raw in raws.items():
        features[environment] = _fields(raw, FEATURE_FIELDS)
    if named_key(key) != key or not 1 <= len(key) <= 100:
        raise Refused("key_rule")
    dependencies = _dependencies(features["production"])
    for feature in features.values():
        if _dependencies(feature) != dependencies:
            raise Refused("dependencies_differ")
        if _list(feature, "variants"):
            raise Refused("variants")

    out = FlagOut(
        entry={},
        key=key,
        dependencies=dependencies,
        owned=[],
        warnings=set(),
        items=Counter(),
    )
    environments = {}
    for environment in ENVIRONMENTS:
        feature = features.get(environment)
        if feature is None:
            environments[environment] = {
                "is_active": False,
                "rollout_percentage": 0,
                "targeting_rules": None,
                "split": None,
            }
            continue
        if _optional(feature, "impressionData", bool, "true or false"):
            out.warnings.add(IMPRESSION_DATA)
        environments[environment] = _environment(
            key, feature, environment, source, segments[environment], out
        )
    out.entry = {
        "key": key,
        "name": key,
        "description": None,
        "tags": None,
        "value_type": BOOLEAN,
        "on_value": True,
        "off_value": False,
        "archived": False,
        "prerequisites": [],
        "environments": environments,
    }
    return out


# ---------------------------------------------------------------------------
# The whole conversion
# ---------------------------------------------------------------------------


def _features(
    data: Mapping[str, Any],
) -> Tuple[Dict[str, Any], Dict[str, List[Any]], List[Any]]:
    """A file's features by name, the later entries of a name it holds more
    than once, and the entries with no name."""
    by_name: Dict[str, Any] = {}
    again: Dict[str, List[Any]] = {}
    nameless: List[Any] = []
    for raw in data["features"]:
        name = raw.get("name") if isinstance(raw, Mapping) else None
        if not isinstance(name, str):
            nameless.append(raw)
        elif name in by_name:
            again.setdefault(name, []).append(raw)
        else:
            by_name[name] = raw
    return by_name, again, nameless


def convert(
    files: Mapping[str, Mapping[str, Any]], source: str, version: str
) -> Conversion:
    """*files* (environment name to a parsed client API answer; production
    always there, each holding a ``features`` list) as a flag document.
    Raises :class:`Bounded` past a bound."""
    tally = Tally()
    document_warnings: List[Dict[str, str]] = [
        {"key": source, "warning": FIXED_WARNING}
    ]
    for environment in ENVIRONMENTS:
        if environment not in files:
            document_warnings.append(
                {
                    "key": source,
                    "warning": ENVIRONMENT_NOT_GIVEN.format(environment=environment),
                }
            )
        elif set(files[environment]) - TOP_LEVEL_FIELDS:
            document_warnings.append(
                {
                    "key": source,
                    "warning": EXTRA_TOP_LEVEL.format(environment=environment),
                }
            )

    segments = {environment: segment_map(data) for environment, data in files.items()}
    by_environment = {}
    refused_flags: Dict[str, str] = {}
    nameless: List[Any] = []
    flag_items: Dict[str, Counter] = {}
    for environment in ENVIRONMENTS:
        if environment not in files:
            continue
        found, again, without = _features(files[environment])
        by_environment[environment] = found
        nameless.extend(without)
        for name, entries in sorted(again.items()):
            refused_flags.setdefault(
                name, REFUSALS["twice"].format(environment=environment)
            )
            items = flag_items.setdefault(name, Counter())
            for raw in entries:
                items.update(source_items(raw))

    # Production's features in its order, then those of another file only.
    names = list(by_environment["production"])
    seen = set(names)
    for environment in ENVIRONMENTS[1:]:
        for name in by_environment.get(environment, {}):
            if name not in seen:
                seen.add(name)
                names.append(name)

    unknown_fields: Counter = Counter()
    flags: Dict[str, FlagOut] = {}
    for name in names:
        items = flag_items.setdefault(name, Counter())
        raws = {}
        missing = None
        for environment in ENVIRONMENTS:
            if environment not in files:
                continue
            raw = by_environment[environment].get(name)
            if raw is None:
                missing = missing or environment
                continue
            raws[environment] = raw
            items.update(source_items(raw))
        if name in refused_flags:
            continue
        try:
            if missing is not None:
                raise Refused("missing_in", environment=missing)
            flags[name] = _flag(name, raws, source, segments)
        except Refused as refusal:
            refused_flags[name] = refusal.reason
            if refusal.args[0] == "unknown_field":
                unknown_fields[refusal.values.get("named", "")] += 1

    every_flag_field = None
    if len(unknown_fields) == 1 and flag_items:
        ((named, count),) = unknown_fields.items()
        if count == len(flag_items):
            every_flag_field = named

    # Dependencies: on a parent with dependencies of its own (a chain, or a
    # cycle), Unleash serves the flag to no one; on a parent that is not
    # converted, it would not be served either.
    with_dependencies = {
        name
        for found in by_environment.values()
        for name, raw in found.items()
        if isinstance(raw, Mapping) and raw.get("dependencies")
    }
    changed = True
    while changed:
        changed = False
        for name in sorted(flags):
            flag = flags[name]
            try:
                for parent in flag.dependencies:
                    shown_parent = named_key(parent)
                    shown_parent = "a flag" if shown_parent == "?" else shown_parent
                    if parent in with_dependencies:
                        raise Refused("dependency_chain", flag=shown_parent)
                    if parent not in flags:
                        raise Refused("dependency_missing", flag=shown_parent)
                flag.entry["prerequisites"] = [
                    {"key": parent, "is": "on"} for parent in flag.dependencies
                ]
            except Refused as refusal:
                refused_flags[name] = refusal.reason
                del flags[name]
                changed = True

    document, notes, kept = _checked(
        source, version, flags, refused_flags, nameless, document_warnings
    )

    for name in sorted(flag_items):
        if name not in kept:
            tally.add("flag", "not_converted")
            for kind, count in flag_items[name].items():
                tally.add(kind, "not_converted", count)
            continue
        flag = flags[name]
        tally.add("flag", "warned" if flag.warnings else "converted")
        for (kind, outcome), count in flag.items.items():
            tally.add(kind, outcome, count)
    for raw in nameless:
        tally.add("flag", "not_converted")
        for kind, count in source_items(raw).items():
            tally.add(kind, "not_converted", count)
    return Conversion(document, notes, tally, None, every_flag_field)


def _checked(
    source: str,
    version: str,
    flags: Dict[str, FlagOut],
    refused_flags: Dict[str, str],
    nameless: List[Any],
    document_warnings: List[Dict[str, str]],
) -> Tuple[Dict[str, Any], List[Note], Set[str]]:
    """The document, checked by ``validate_document`` until it refuses
    nothing: each refused entry leaves with every flag that requires it."""
    kept = dict(flags)

    def remove(key: str, reason: str) -> None:
        if kept.pop(key, None) is not None:
            refused_flags[key] = reason

    while True:
        moved = True
        while moved:
            moved = False
            for key in sorted(kept):
                gone = next(
                    (
                        p["key"]
                        for p in kept[key].entry["prerequisites"]
                        if p["key"] not in kept
                    ),
                    None,
                )
                if gone is not None:
                    remove(key, REFUSALS["dependency_missing"].format(flag=gone))
                    moved = True
        document = _document(source, version, kept, [])
        problems = validate_document(document, known_flags=())
        removed = False
        owners = {
            segment["id"]: key for key, flag in kept.items() for segment in flag.owned
        }
        for problem in problems:
            reasons = problem.get("reasons", ())
            codes = ", ".join(sorted({r["code"] for r in reasons}))
            if problem["kind"] == "document":
                bound = {
                    TOO_MANY_FLAGS,
                    TOO_MANY_SEGMENTS,
                    TOO_MANY_MEMBERS,
                    TOO_MANY_PATTERNS,
                }
                if any(r["code"] in bound for r in reasons):
                    raise Bounded("The document would pass a bound of a flag document.")
                raise RuntimeError("the converted document's envelope is refused")
            reason = REFUSALS["refused_by_controlvar"].format(codes=codes or "invalid")
            if problem["kind"] == "flag":
                key = problem.get("key")
                if key is None:
                    key = document["flags"][_position(problem)]["key"]
            else:
                sid = problem.get("id")
                if sid is None:
                    sid = document["segments"][_position(problem)]["id"]
                key = owners.get(sid)
            if key is not None:
                remove(key, reason)
                removed = True
        if not removed:
            break

    not_converted = []
    for key in sorted(refused_flags):
        reason = refused_flags[key]
        reason = reason[0].upper() + reason[1:] + "."
        not_converted.append({"kind": "flag", "key": shown(key), "reason": reason})
    for raw in nameless:
        reason = REFUSALS[
            "not_an_object" if not isinstance(raw, Mapping) else "no_name"
        ]
        not_converted.append(
            {"kind": "flag", "key": "?", "reason": reason[0].upper() + reason[1:] + "."}
        )
    not_converted.sort(key=lambda n: (n["kind"], n["key"], n["reason"]))
    warned: List[Tuple[str, str]] = []
    for key in sorted(kept):
        for text in sorted(kept[key].warnings):
            warned.append((key, text))
    warnings = [{"key": key, "warning": text} for key, text in warned]
    document = _document(source, version, kept, [*document_warnings, *warnings])
    document["conversion"]["not_converted"] = not_converted
    notes = [
        Note("document", entry["key"], entry["warning"]) for entry in document_warnings
    ]
    notes += [
        Note(entry["kind"], entry["key"], entry["reason"], refused=True)
        for entry in not_converted
    ]
    notes += [Note("flag", key, text) for key, text in warned]
    return document, notes, set(kept)


def _position(problem: Mapping[str, Any]) -> int:
    text = problem["position"]
    return int(text[text.index("[") + 1 : text.index("]")])


def _document(
    source: str,
    version: str,
    flags: Mapping[str, FlagOut],
    warnings: List[Dict[str, str]],
) -> Dict[str, Any]:
    segments = {
        segment["id"]: segment for flag in flags.values() for segment in flag.owned
    }
    return {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "source": {"tool": TOOL, "version": version},
        "bucketing": dict(BUCKETING),
        "conversion": {"not_converted": [], "warnings": warnings},
        "segments": [segments[sid] for sid in sorted(segments)],
        "flags": [flags[key].entry for key in sorted(flags)],
    }
