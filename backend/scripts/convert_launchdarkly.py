"""
LaunchDarkly's SDK data as a flag document (format 1, beta; #2216).

The input is what LaunchDarkly's server-side SDKs read: one environment's
``latest-all`` answer, ``{"flags": {...}, "segments": {...}}``, parsed. The
output is a flag document that ``POST /api/v1/feature-flags/import`` reads,
with what was not converted, and what was converted with a difference, in its
``conversion``. Pure: no file, no network, no database.
``backend.scripts.convert_flags`` reads the files, applies the caps and writes
the result.

* Keys are never rewritten: a flag whose key is not a Controlvar key is not
  converted. A flag's name is its key (the SDK data has no names).
* A deleted flag or segment is skipped and counted.
* A flag is converted only when it is in every file given, with the same
  variations, off variation and prerequisites in each.
* Targets, and a rule that matches the user key (``key in [...]``), become
  ID-list segments placed first; Controlvar's rules cannot match the user id.
* Every rule becomes a native rule (``{"rules": [...]}``), in order, with its
  own value or percentage; the fallthrough becomes the environment's
  percentage, or a split.
* What has no equivalent with the same meaning is refused with a sentence
  (:data:`REFUSALS`); a setting Controlvar has no use for is dropped and
  warned. A field this converter does not read refuses the item that holds
  it: LaunchDarkly calls the format subject to change.
* A segment's id is a UUID made from the ``--source`` project, the
  environment and the key (:func:`segment_id`), so re-runs give the same ids
  and two projects never share one.

The document is checked with ``validate_document`` before it is returned:
an entry it refuses is moved to ``not_converted`` with the reason codes, with
every flag that requires it or uses it, and the check repeats.

A note names an item by its key, cut to 100 characters, with every character
outside printable ASCII escaped (:func:`shown`). A note never holds a
variation value, a clause value or a user key.
"""

from __future__ import annotations

import dataclasses
import json
import math
import re
import uuid
from collections import Counter
from collections.abc import Mapping
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from backend.app.core.flag_prerequisites import MAX_PREREQUISITES
from backend.app.core.flag_values import (
    BOOLEAN,
    JSON,
    MAX_SPLIT_ENTRIES,
    MIN_SPLIT_ENTRIES,
    NUMBER,
    SPLIT_TOTAL,
    STRING,
)
from backend.app.core.targeting_adapter import (
    MAX_LIST_ITEMS,
    MAX_REFERENCED_SEGMENTS,
    MAX_SEGMENT_CONDITIONS,
    MAX_SEGMENT_GROUPS,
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

#: ``source.tool`` of a converted document.
TOOL = "launchdarkly"
#: The document's ``bucketing``: LaunchDarkly's own functions, so an import
#: always warns that percentages and splits place users differently.
BUCKETING = {"rollout": "launchdarkly", "split": "launchdarkly"}
#: The namespace of every segment id this converter makes (:func:`segment_id`).
NAMESPACE = uuid.UUID("0cf90063-d5d4-4dea-b059-f2fe5f10abde")
#: The environments, in the order the options name them.
ENVIRONMENTS = ("production", "staging", "development")

#: A LaunchDarkly weight is out of 100,000; a Controlvar percentage is whole.
WEIGHT_TOTAL = 100_000
WEIGHT_PER_PERCENT = WEIGHT_TOTAL // SPLIT_TOTAL

#: The most entries of each list read; past one, the item is not converted.
#: Each fits Controlvar's own: a clause's values are one list condition
#: (``MAX_LIST_ITEMS``), a segment's rules are dashboard groups.
MAX_VARIATIONS = 100
MAX_RULES = 100
MAX_CLAUSES = 100
MAX_CLAUSE_VALUES = MAX_LIST_ITEMS
MAX_TARGETS = 100
MAX_ROLLOUT_ENTRIES = 100
MAX_SEGMENT_RULES = MAX_SEGMENT_GROUPS
#: The most prerequisites a flag may list (Controlvar's own).
MAX_FLAG_PREREQUISITES = MAX_PREREQUISITES
#: The most values of ``matches`` clauses across the files, flags' rules and
#: segments' together: each becomes one regular expression. It equals the
#: import's bound on the patterns of one flag document.
MAX_COPIED_PATTERNS = 500

#: How many characters of a key a note keeps.
NOTE_KEY_LENGTH = 100
#: The most characters of a segment's name.
SEGMENT_NAME_LENGTH = 128

#: ``--source``: a LaunchDarkly project key.
SOURCE_PATTERN = re.compile(r"[A-Za-z0-9._-]{1,100}")
#: A segment key that can go into a segment id: LaunchDarkly's own key
#: characters, no ``/``.
SEGMENT_KEY_PATTERN = re.compile(r"[A-Za-z0-9._-]{1,256}")
#: A rule id that may go into a segment id; any other is named by its index.
RULE_ID_PATTERN = re.compile(r"[A-Za-z0-9._-]{1,64}")
#: A field or operator name a note may repeat.
WORD_PATTERN = re.compile(r"[A-Za-z]{1,40}")
#: A version LaunchDarkly reads: semantic versioning, or ``m`` or ``m.n``.
_LOOSE_VERSION = re.compile(
    r"(0|[1-9][0-9]*)(?:\.(0|[1-9][0-9]*))?(?:\.(0|[1-9][0-9]*))?"
    r"((?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?)"
)

# The fields each LaunchDarkly object has (go-server-sdk-evaluation's
# ldmodel at 86ea09e0, model_unmarshal.go). Any other refuses the item.
FLAG_FIELDS = frozenset(
    {
        "key",
        "on",
        "prerequisites",
        "targets",
        "contextTargets",
        "rules",
        "fallthrough",
        "offVariation",
        "variations",
        "clientSide",
        "clientSideAvailability",
        "salt",
        "trackEvents",
        "trackEventsFallthrough",
        "debugEventsUntilDate",
        "version",
        "deleted",
        "migration",
        "samplingRatio",
        "excludeFromSummaries",
    }
)
RULE_FIELDS = frozenset({"id", "clauses", "variation", "rollout", "trackEvents"})
VARIATION_OR_ROLLOUT_FIELDS = frozenset({"variation", "rollout"})
ROLLOUT_FIELDS = frozenset({"kind", "contextKind", "variations", "bucketBy", "seed"})
WEIGHTED_FIELDS = frozenset({"variation", "weight", "untracked"})
CLAUSE_FIELDS = frozenset({"contextKind", "attribute", "op", "values", "negate"})
TARGET_FIELDS = frozenset({"contextKind", "values", "variation"})
PREREQUISITE_FIELDS = frozenset({"key", "variation"})
SEGMENT_FIELDS = frozenset(
    {
        "key",
        "included",
        "excluded",
        "includedContexts",
        "excludedContexts",
        "salt",
        "rules",
        "unbounded",
        "unboundedContextKind",
        "version",
        "generation",
        "deleted",
    }
)
SEGMENT_RULE_FIELDS = frozenset(
    {"id", "clauses", "weight", "bucketBy", "rolloutContextKind"}
)
SEGMENT_TARGET_FIELDS = frozenset({"contextKind", "values"})
CLIENT_SIDE_FIELDS = frozenset({"usingMobileKey", "usingEnvironmentId"})
MIGRATION_FIELDS = frozenset({"checkRatio"})

#: LaunchDarkly's operators, and Controlvar's dashboard words for them.
_POSITIVE = {
    "in": "in",
    "contains": "contains",
    "startsWith": "starts_with",
    "endsWith": "ends_with",
    "matches": "regex",
    "lessThan": "less_than",
    "lessThanOrEqual": "less_than_or_equal",
    "greaterThan": "greater_than",
    "greaterThanOrEqual": "greater_than_or_equal",
    "semVerEqual": "semver_eq",
    "semVerLessThan": "semver_lt",
    "semVerGreaterThan": "semver_gt",
    "segmentMatch": "in_segment",
}
#: The negated operators with an exact Controlvar form. Negating another
#: operator (a prefix, a suffix, a pattern, a number or a version) is refused.
_NEGATED = {
    "in": "not_in",
    "contains": "not_contains",
    "segmentMatch": "not_in_segment",
}
_DATE_OPERATORS = frozenset({"before", "after"})
_TEXT_OPERATORS = frozenset({"contains", "startsWith", "endsWith", "matches"})
_NUMBER_OPERATORS = frozenset(
    {"lessThan", "lessThanOrEqual", "greaterThan", "greaterThanOrEqual"}
)
_VERSION_OPERATORS = frozenset({"semVerEqual", "semVerLessThan", "semVerGreaterThan"})
#: Every operator this converter knows, as a note may name it.
KNOWN_OPERATORS = frozenset(_POSITIVE) | _DATE_OPERATORS

#: The dashboard words as the native shape spells them, and a version's
#: comparison.
_NATIVE = {
    "in": ("in", None),
    "not_in": ("not_in", None),
    "contains": ("contains", None),
    "not_contains": ("not_contains", None),
    "starts_with": ("starts_with", None),
    "ends_with": ("ends_with", None),
    "regex": ("match_regex", None),
    "greater_than": ("gt", None),
    "greater_than_or_equal": ("gte", None),
    "less_than": ("lt", None),
    "less_than_or_equal": ("lte", None),
    "semver_eq": ("semantic_version", "eq"),
    "semver_lt": ("semantic_version", "lt"),
    "semver_gt": ("semantic_version", "gt"),
    "in_segment": ("in_segment", None),
    "not_in_segment": ("not_in_segment", None),
}

#: The attribute a segment's rules match the user's id by: a rules segment
#: is evaluated with ``user_id`` set to the user's id
#: (``segment_membership.segment_context``), which a context cannot change.
USER_ID_ATTRIBUTE = "user_id"
_SHADOWED_IN_SEGMENTS = frozenset({"user_id", "user.user_id"})

# ---------------------------------------------------------------------------
# The fixed sentences
# ---------------------------------------------------------------------------

#: The fourth kind of condition that can answer differently: Controlvar's
#: rules read a context through ``targeting_adapter.expand_context``.
NESTED_ATTRIBUTES = (
    "Controlvar also finds an attribute inside a nested object or under a "
    "`user.`, `device.` or `app.` prefix, so a rule on `country` matches "
    '`{"user": {"country": "us"}}`; LaunchDarkly reads only the attribute named.'
)

#: The first warning of every document (``conversion.warnings[0]``, keyed by
#: the source project) and the first line on stderr.
FIXED_WARNING = (
    "LaunchDarkly's SDK data holds no names, descriptions, tags or scheduled "
    "changes: each flag's name is its key, and nothing else of those is "
    "converted. Percentages and splits place users differently than "
    "LaunchDarkly did. Three kinds of condition can answer differently than in "
    "LaunchDarkly: an attribute whose value is a list (a condition matches one "
    "of its items there, not here); a value of another type than the rule's "
    "(text against a number, a number against text, or true against 1); and a "
    "version written with fewer than three parts or with a v before it (2, 2.1 "
    "or v2.0.0). " + NESTED_ATTRIBUTES
)

ENVIRONMENT_NOT_GIVEN = (
    "No {environment} file was given: every flag is off in {environment}."
)
EXTRA_TOP_LEVEL = (
    "The {environment} file has top-level fields besides flags and segments; "
    "they are not read."
)
EVERY_FLAG_HAS_FIELD = (
    "Every flag has a field this converter does not read{named}: LaunchDarkly's "
    "format has changed. Check for a newer Controlvar release."
)

#: The reasons an item is not converted, by name. Each is fixed text; the
#: placeholders take validated things only: an environment, a rule's number,
#: a count, a known operator or field name, a flag key that passes the key
#: rule.
REFUSALS = {
    "not_an_object": "it is not a JSON object",
    "field_type": "its {field} is not {kind}",
    "unknown_field": "it has a field this converter does not read{named}",
    "key_rule": (
        "its key is not a Controlvar key (lowercase letters, digits, hyphens and "
        "underscores, starting with a letter or a digit, at most 100 characters). "
        "Your code calls the flag by its key: rename it in LaunchDarkly and in "
        "your code, then convert again"
    ),
    "segment_key": (
        "its key holds characters a LaunchDarkly key does not (letters, digits, "
        "dots, hyphens and underscores, at most 256)"
    ),
    "key_differs": "its key field differs from the key it is filed under",
    "missing_in": (
        "it is not in the {environment} file. Fetch every environment's file at "
        "the same time, then convert again"
    ),
    "variations_differ": (
        "its variations or its off variation differ between environments; "
        "Controlvar's values are the same in every environment"
    ),
    "prerequisites_differ": (
        "its prerequisites differ between environments; Controlvar's are the "
        "same in every environment"
    ),
    "mixed_types": (
        "its variations are not all of one type (true and false; text; numbers; "
        "or JSON objects and arrays)"
    ),
    "one_value": "it has fewer than two different values",
    "off_absent": "it has no off variation. Set one in LaunchDarkly, then convert again",
    "boolean_off": "a boolean flag's off value is false in Controlvar, and this one's is not",
    "variation_index": "{where} names a variation the flag does not have",
    "neither": "{where} has neither a variation nor a rollout",
    "context_kind": "{where} targets a context kind other than user",
    "kind_attribute": "{where} matches the context kind",
    "anonymous": (
        "{where} reads anonymous, which LaunchDarkly sets for every user (false "
        "when it is not sent) and Controlvar reads only when it is sent"
    ),
    "dates": (
        "{where} compares dates (before or after), which Controlvar has no "
        "equivalent for with the same meaning"
    ),
    "unknown_operator": (
        "{where} uses LaunchDarkly's operator{named}, which Controlvar has no "
        "equivalent for with the same meaning"
    ),
    "negated": (
        "{where} negates an operator ({operator}) that Controlvar has no negated "
        "form of with the same meaning"
    ),
    "no_attribute": "{where} names no attribute",
    "attribute_reference": (
        "{where} reads an attribute by a reference (/a/b), which Controlvar cannot"
    ),
    "attribute_name": (
        "{where} reads an attribute whose name Controlvar does not accept "
        "(letters, digits, underscores and dots, at most 100 characters)"
    ),
    "user_id_attribute": (
        "{where} reads an attribute named user_id, which a Controlvar segment "
        "sets to the user's id"
    ),
    "key_operator": (
        "{where} compares the user key with an operator other than in; a "
        "Controlvar rule matches the user's id only through an ID-list segment"
    ),
    "key_not_text": "{where} lists a user key that is not text",
    "not_text": "{where} compares text with a value that is not text",
    "not_a_number": "{where} compares numbers with a value that is not a number",
    "not_a_version": "{where} compares versions with a value that is not a version",
    "segment_missing": "{where} names a segment that is not in the {environment} file",
    "segment_not_converted": "{where} uses a segment that is not converted",
    "nested_segment": "{where} uses another segment, which a Controlvar segment cannot",
    "too_many_segments": (
        "it uses more than {limit} segments in {environment}; a Controlvar flag "
        "uses at most {limit} in each environment"
    ),
    "weights": "{where} has weights that are not whole percentages",
    "negative_weight": "{where} has a weight below zero",
    "rule_rollout": (
        "{where} rolls out several values; a Controlvar rule serves one value to "
        "a percentage of the users it matches"
    ),
    "too_many_values": (
        "its fallthrough in {environment} serves more than {limit} values; a "
        "Controlvar split has at most {limit}"
    ),
    "rollout_kind": "{where} has a rollout of a kind this converter does not read",
    "prerequisite_off": (
        "it requires another flag's off variation, or false, which Controlvar "
        "cannot require"
    ),
    "prerequisite_ambiguous": (
        "it requires a variation whose value another variation of that flag also holds"
    ),
    "prerequisite_missing": "it requires {flag}, which is not converted",
    "too_many_prerequisites": (
        "it has more than {limit} prerequisites; a Controlvar flag has at most {limit}"
    ),
    "member_length": (
        "{where} lists a user key that is empty or longer than "
        f"{MAX_MEMBER_ID_LENGTH} characters"
    ),
    "too_many": "its {field} has more than {limit} entries",
    "excluded": "it excludes users, which a Controlvar segment cannot",
    "mixed_segment": "it has both included users and rules; a Controlvar segment has one",
    "rule_weight": (
        "{where} includes only a percentage of the users it matches, which a "
        "Controlvar segment cannot"
    ),
    "unbounded": "it is a big segment, whose users are not in the SDK data",
    "segment_too_large": (
        "its rules need more than {groups} groups or {conditions} conditions; a "
        "Controlvar segment has at most those"
    ),
    "refused_by_controlvar": "Controlvar would refuse it ({codes})",
}

#: A dropped setting, as a warning: Controlvar has none.
DROPPED = "{setting} is not converted: Controlvar has none. The rest of the flag is."
DROPPED_SETTINGS = {
    "trackEvents": "Event tracking (trackEvents)",
    "trackEventsFallthrough": "Event tracking (trackEventsFallthrough)",
    "clientSide": "Client-side availability (clientSide)",
    "clientSideAvailability": "Client-side availability (clientSideAvailability)",
    "samplingRatio": "Event sampling (samplingRatio)",
    "migration": "A migration setting (migration)",
    "excludeFromSummaries": "Summary exclusion (excludeFromSummaries)",
    "debugEventsUntilDate": "Debug events (debugEventsUntilDate)",
}
BUCKET_BY = (
    "It places users in a percentage by another attribute (bucketBy); Controlvar "
    "places them by user id."
)
SEED = "Its percentage rollout has a seed; Controlvar places users with its own hash."
EXPERIMENT = (
    "It runs an experiment rollout; Controlvar converts it as a percentage "
    "rollout and records no experiment."
)
PATTERN = (
    "A rule matches a regular expression; Controlvar reads it as RE2, and "
    "LaunchDarkly's syntax can differ: check it with a user you know. Controlvar "
    "does not evaluate a regular expression against a value longer than 256 "
    "characters; such a request gets the flag disabled, with reason error, "
    "unless a rule before it matches."
)
#: A segment's membership is decided before any of a flag's rules, so its
#: pattern's warning ends otherwise.
SEGMENT_PATTERN = (
    "A segment's rule matches a regular expression; Controlvar reads it as RE2, "
    "and LaunchDarkly's syntax can differ: check it with a user you know. "
    "Controlvar does not evaluate a regular expression against a value longer "
    "than 256 characters; such a request gets every flag that uses the segment "
    "disabled, with reason error, whatever the order of the rules."
)


class Refused(Exception):
    """An item is not converted, for the reason given (a fixed sentence)."""

    def __init__(self, name: str, **values: Any) -> None:
        super().__init__(name)
        self.values = values
        self.reason = REFUSALS[name].format(**values)


class Unreadable(Exception):
    """A file is not LaunchDarkly's SDK data (exit 2)."""


class Bounded(Exception):
    """The document would pass a bound (exit 3)."""


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def shown(text: Any) -> str:
    """*text* as a note shows it: cut to :data:`NOTE_KEY_LENGTH` characters,
    then every character outside printable ASCII, and the backslash, escaped
    (``\\x1b``, ``\\u202e``). Never a control character, a lone surrogate or
    NUL."""
    if not isinstance(text, str):
        return "?"
    out = []
    for char in text[:NOTE_KEY_LENGTH]:
        code = ord(char)
        if char == "\\":
            out.append("\\\\")
        elif 0x20 <= code < 0x7F:
            out.append(char)
        elif code < 0x100:
            out.append(f"\\x{code:02x}")
        elif code < 0x10000:
            out.append(f"\\u{code:04x}")
        else:
            out.append(f"\\U{code:08x}")
    return "".join(out)


def _named(word: Any) -> str:
    """`` (word)`` when *word* may be repeated in a note, else nothing."""
    if isinstance(word, str) and WORD_PATTERN.fullmatch(word):
        return f" ({word})"
    return ""


def segment_id(source: str, environment: str, *path: str) -> str:
    """A converted segment's id: ``uuid5(NAMESPACE,
    "launchdarkly/<source>/<environment>/<path...>")``. A LaunchDarkly
    segment's path is ``segment/<key>``; a flag's own lists are
    ``flag/<key>/targets/<variation>`` and
    ``flag/<key>/rule/<rule id or index>/clause/<index>``."""
    name = "/".join((TOOL, source, environment, *path))
    return str(uuid.uuid5(NAMESPACE, name))


def _int(value: Any) -> Optional[int]:
    """*value* as an index or a weight: an integer (a float with no fraction
    too, as LaunchDarkly reads it), never a boolean."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(value)
    return None


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _fields(raw: Any, known: frozenset) -> Mapping[str, Any]:
    """*raw* as an object whose fields are all *known*: the field count is
    read before any field, so an object with a million fields costs one
    refusal."""
    if not isinstance(raw, Mapping):
        raise Refused("not_an_object")
    if len(raw) > len(known):
        raise Refused("unknown_field", named="")
    for name in raw:
        if name not in known:
            raise Refused("unknown_field", named=_named(name))
    return raw


def _optional(raw: Mapping[str, Any], name: str, kind: type, words: str) -> Any:
    """A field that may be absent or null (LaunchDarkly reads both alike)."""
    value = raw.get(name)
    if value is None:
        return None
    if kind is bool and not isinstance(value, bool):
        raise Refused("field_type", field=name, kind=words)
    if kind is not bool and not isinstance(value, kind):
        raise Refused("field_type", field=name, kind=words)
    return value


def _list(raw: Mapping[str, Any], name: str, cap: int) -> List[Any]:
    """A list field, absent or null as empty, checked against *cap* before
    it is walked."""
    value = _optional(raw, name, list, "a list")
    if value is None:
        return []
    if len(value) > cap:
        raise Refused("too_many", field=name, limit=f"{cap:,}")
    return value


def _attribute_ok(name: str) -> bool:
    """Controlvar's attribute rule (``targeting_rule.Condition``): letters,
    digits, underscores and dots, at most 100 characters."""
    return (
        0 < len(name) <= 100
        and name.replace("_", "").replace(".", "").isalnum()
        and name.isprintable()
    )


def _version(value: Any) -> Optional[str]:
    """*value* as LaunchDarkly reads a version, written out in full (``2`` is
    ``2.0.0``), or ``None``."""
    if not isinstance(value, str):
        return None
    found = _LOOSE_VERSION.fullmatch(value)
    if found is None:
        return None
    major, minor, patch, rest = found.groups()
    return f"{major}.{minor or 0}.{patch or 0}{rest}"


# ---------------------------------------------------------------------------
# The result
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class Note:
    """A line of stderr: a document's warning, or an item not converted
    (*refused*) or converted with a difference."""

    kind: str  # "flag" | "segment" | "document"
    key: str  # as :func:`shown` shows it
    text: str
    refused: bool = False


@dataclasses.dataclass
class Tally:
    """Each source item's outcome: converted, converted with a warning, or
    not converted. The kinds are flags, segments, rules, clauses and targets."""

    counts: Counter = dataclasses.field(default_factory=Counter)

    def add(self, kind: str, outcome: str, count: int = 1) -> None:
        if count:
            self.counts[(kind, outcome)] += count

    def of(self, kind: str) -> Dict[str, int]:
        return {
            outcome: self.counts[(kind, outcome)]
            for outcome in ("converted", "warned", "not_converted")
        }


@dataclasses.dataclass
class Items:
    """One flag's or segment's own items, by kind: how many there are, and
    how many of them carry a warning."""

    total: Counter = dataclasses.field(default_factory=Counter)
    warned: Counter = dataclasses.field(default_factory=Counter)

    def add(self, kind: str, warned: bool = False) -> None:
        self.total[kind] += 1
        if warned:
            self.warned[kind] += 1

    def into(self, tally: Tally, converted: bool) -> None:
        for kind, count in self.total.items():
            if converted:
                tally.add(kind, "warned", self.warned[kind])
                tally.add(kind, "converted", count - self.warned[kind])
            else:
                tally.add(kind, "not_converted", count)


@dataclasses.dataclass
class Conversion:
    """What :func:`convert` gives: the document, the notes (for stderr, in
    the document's order), each item's outcome, and the deleted items
    skipped."""

    document: Dict[str, Any]
    notes: List[Note]
    tally: Tally
    deleted: Counter
    every_flag_field: Optional[str]


def source_items(raw_flag: Any) -> Items:
    """A flag's rules, clauses and targets in one file, counted as they are
    (lists capped), whatever happens to them."""
    items = Items()
    if not isinstance(raw_flag, Mapping):
        return items
    for name in ("targets", "contextTargets"):
        value = raw_flag.get(name)
        if isinstance(value, list):
            for _ in value[: MAX_TARGETS + 1]:
                items.add("target")
    rules = raw_flag.get("rules")
    if isinstance(rules, list):
        for rule in rules[: MAX_RULES + 1]:
            items.add("rule")
            clauses = rule.get("clauses") if isinstance(rule, Mapping) else None
            if isinstance(clauses, list):
                for _ in clauses[: MAX_CLAUSES + 1]:
                    items.add("clause")
    return items


def segment_source_items(raw_segment: Any) -> Items:
    items = Items()
    if not isinstance(raw_segment, Mapping):
        return items
    rules = raw_segment.get("rules")
    if isinstance(rules, list):
        for rule in rules[: MAX_SEGMENT_RULES + 1]:
            items.add("rule")
            clauses = rule.get("clauses") if isinstance(rule, Mapping) else None
            if isinstance(clauses, list):
                for _ in clauses[: MAX_CLAUSES + 1]:
                    items.add("clause")
    return items


# ---------------------------------------------------------------------------
# The bounds, on the raw files, before any entry is converted
# ---------------------------------------------------------------------------


def _live(entries: Mapping[str, Any]) -> List[Tuple[str, Any]]:
    """The entries that are not deleted, as given."""
    return [
        (key, raw)
        for key, raw in entries.items()
        if not (isinstance(raw, Mapping) and raw.get("deleted") is True)
    ]


def _string_count(value: Any) -> int:
    return len(value) if isinstance(value, list) else 0


def _pattern_count(rules: Any) -> int:
    """The values of the ``matches`` clauses of a flag's or a segment's
    *rules*, as given."""
    count = 0
    for rule in rules if isinstance(rules, list) else ():
        clauses = rule.get("clauses") if isinstance(rule, Mapping) else None
        for clause in clauses if isinstance(clauses, list) else ():
            if isinstance(clause, Mapping) and clause.get("op") == "matches":
                count += _string_count(clause.get("values"))
    return count


def check_bounds(files: Mapping[str, Mapping[str, Any]]) -> Optional[str]:
    """Why the files would give a document past a bound if every item were
    converted, or ``None``. Read off the raw objects: the flags of each file,
    the segments of every file together, the user keys listed in targets and
    segments together, and the values of their ``matches`` clauses."""
    for environment, data in files.items():
        flags = len(_live(data["flags"]))
        if flags > MAX_FLAGS:
            return (
                f"The {environment} file has {flags:,} flags; a flag document "
                f"holds at most {MAX_FLAGS:,}."
            )
    segments = 0
    members = 0
    patterns = 0
    for data in files.values():
        for _, raw in _live(data["segments"]):
            segments += 1
            if isinstance(raw, Mapping):
                patterns += _pattern_count(raw.get("rules"))
                members += _string_count(raw.get("included"))
                contexts = raw.get("includedContexts")
                if isinstance(contexts, list):
                    for entry in contexts:
                        if isinstance(entry, Mapping):
                            members += _string_count(entry.get("values"))
        for _, raw in _live(data["flags"]):
            if not isinstance(raw, Mapping):
                continue
            patterns += _pattern_count(raw.get("rules"))
            for name in ("targets", "contextTargets"):
                lists = raw.get(name)
                if isinstance(lists, list):
                    for entry in lists:
                        if isinstance(entry, Mapping):
                            values = _string_count(entry.get("values"))
                            members += values
                            segments += 1 if values else 0
    if segments > MAX_SEGMENTS:
        return (
            f"The files have {segments:,} segments and target lists together; a "
            f"flag document holds at most {MAX_SEGMENTS:,} segments."
        )
    if members > MAX_MEMBERS:
        return (
            f"The files list {members:,} user keys in targets and segments "
            f"together; a flag document holds at most {MAX_MEMBERS:,}."
        )
    if patterns > MAX_COPIED_PATTERNS:
        return (
            f"The files' rules hold {patterns:,} regular expressions (values of "
            f"matches clauses), flags' and segments' together; a flag document "
            f"holds at most {MAX_COPIED_PATTERNS:,}."
        )
    return None


# ---------------------------------------------------------------------------
# Clauses
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class Clause:
    """One clause, converted: conditions that must all hold, or a group of
    which one must (``any_of``); or the user-key list it becomes."""

    all_of: List[Tuple[str, str, Any]] = dataclasses.field(default_factory=list)
    any_of: Optional[List[Tuple[str, str, Any]]] = None
    key_list: Optional[List[str]] = None
    key_negated: bool = False
    segments: List[str] = dataclasses.field(default_factory=list)
    pattern: bool = False


def _clause(
    raw: Any,
    where: str,
    segment_keys: Mapping[str, Optional[str]],
    environment: str,
    in_segment: bool,
) -> Clause:
    """*raw* as a :class:`Clause`. *segment_keys* maps this environment's
    LaunchDarkly segment keys to their converted ids (``None``: not
    converted). In a segment's rules (*in_segment*) the user key is the
    ``user_id`` attribute and another segment is refused."""
    clause = _fields(raw, CLAUSE_FIELDS)
    op = _optional(clause, "op", str, "text")
    negate = _optional(clause, "negate", bool, "true or false") or False
    kind = _optional(clause, "contextKind", str, "text") or ""
    attribute = _optional(clause, "attribute", str, "text") or ""
    values = _list(clause, "values", MAX_CLAUSE_VALUES)

    if op in _DATE_OPERATORS:
        raise Refused("dates", where=where)
    if op not in _POSITIVE:
        named = f' "{op}"' if isinstance(op, str) and WORD_PATTERN.fullmatch(op) else ""
        raise Refused("unknown_operator", where=where, named=named)
    if negate and op not in _NEGATED:
        raise Refused("negated", where=where, operator=op)
    word = _NEGATED[op] if negate else _POSITIVE[op]

    if op == "segmentMatch":
        if in_segment:
            raise Refused("nested_segment", where=where)
        if not values:
            # No segment: it matches no user (negated: every user), as an
            # empty ID-list segment does.
            return Clause(key_list=[], key_negated=negate)
        out = Clause()
        conditions = []
        for value in values:
            if not isinstance(value, str) or value not in segment_keys:
                raise Refused("segment_missing", where=where, environment=environment)
            sid = segment_keys[value]
            if sid is None:
                raise Refused("segment_not_converted", where=where)
            out.segments.append(value)
            conditions.append((SEGMENT_ATTRIBUTE, word, sid))
        if negate or len(conditions) == 1:
            # Negated: in none of them, so out of each one.
            out.all_of = conditions
        else:
            out.any_of = conditions
        return out

    if kind not in ("", "user"):
        raise Refused("context_kind", where=where)
    if attribute == "":
        raise Refused("no_attribute", where=where)
    if kind and attribute.startswith("/"):
        # A reference: one plain component is that attribute's name.
        name = attribute[1:]
        if "/" in name or "~" in name or not name:
            raise Refused("attribute_reference", where=where)
        attribute = name
    if attribute == "kind":
        raise Refused("kind_attribute", where=where)
    if attribute == "anonymous":
        raise Refused("anonymous", where=where)

    if attribute == "key" and not in_segment:
        if op != "in":
            raise Refused("key_operator", where=where)
        keys = []
        for value in values:
            if not isinstance(value, str):
                raise Refused("key_not_text", where=where)
            if not 1 <= len(value) <= MAX_MEMBER_ID_LENGTH:
                raise Refused("member_length", where=where)
            keys.append(value)
        return Clause(key_list=keys, key_negated=negate)
    if attribute == "key":
        attribute = USER_ID_ATTRIBUTE
    elif in_segment and attribute in _SHADOWED_IN_SEGMENTS:
        raise Refused("user_id_attribute", where=where)
    if not _attribute_ok(attribute):
        raise Refused("attribute_name", where=where)

    out = Clause(pattern=op == "matches")
    if not values:
        # LaunchDarkly: no value matches (negated: every value does, for a
        # user who has the attribute). An empty list says exactly that.
        out.all_of.append((attribute, "not_in" if negate else "in", []))
        return out
    if op == "in":
        out.all_of.append((attribute, word, list(values)))
        return out
    conditions = []
    for value in values:
        if op in _TEXT_OPERATORS and not isinstance(value, str):
            raise Refused("not_text", where=where)
        if op in _NUMBER_OPERATORS and not _is_number(value):
            raise Refused("not_a_number", where=where)
        if op in _VERSION_OPERATORS:
            value = _version(value)
            if value is None:
                raise Refused("not_a_version", where=where)
        conditions.append((attribute, word, value))
    if negate or len(conditions) == 1:
        # A negated clause matches no value: each one fails.
        out.all_of.extend(conditions)
    else:
        out.any_of = conditions
    return out


def _native(condition: Tuple[str, str, Any]) -> Dict[str, Any]:
    attribute, word, value = condition
    operator, comparison = _NATIVE[word]
    native = {"attribute": attribute, "operator": operator, "value": value}
    if comparison is not None:
        native["additional_value"] = comparison
    return native


def _dashboard(condition: Tuple[str, str, Any]) -> Dict[str, Any]:
    attribute, word, value = condition
    return {"attribute": attribute, "operator": word, "value": value}


# ---------------------------------------------------------------------------
# Segments
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class SegmentOut:
    entry: Dict[str, Any]
    key: str  # the LaunchDarkly key, or the owning flag's key
    environment: str
    owner: Optional[str] = None  # the flag whose own list it is
    warnings: List[str] = dataclasses.field(default_factory=list)
    items: Items = dataclasses.field(default_factory=Items)


def _members(values: Sequence[Any], where: str) -> List[str]:
    members = []
    for value in values:
        if not isinstance(value, str):
            raise Refused("key_not_text", where=where)
        if not 1 <= len(value) <= MAX_MEMBER_ID_LENGTH:
            raise Refused("member_length", where=where)
        members.append(value)
    return sorted(set(members))


def _segment_name(key: str, environment: str) -> str:
    return f"{key} ({environment})"[:SEGMENT_NAME_LENGTH]


def id_list_entry(sid: str, name: str, members: Sequence[str]) -> Dict[str, Any]:
    return {
        "id": sid,
        "name": name,
        "description": None,
        "kind": "id_list",
        "status": "active",
        "members": sorted(set(members)),
    }


def _segment(
    key: str, raw: Any, environment: str, source: str
) -> Tuple[SegmentOut, Items]:
    """One LaunchDarkly segment as a Controlvar segment. Raises
    :class:`Refused`."""
    segment = _fields(raw, SEGMENT_FIELDS)
    if not SEGMENT_KEY_PATTERN.fullmatch(key):
        raise Refused("segment_key")
    inner_key = _optional(segment, "key", str, "text")
    if inner_key is not None and inner_key != key:
        raise Refused("key_differs")
    if _optional(segment, "unbounded", bool, "true or false"):
        raise Refused("unbounded")
    _optional(segment, "unboundedContextKind", str, "text")
    _optional(segment, "salt", str, "text")
    if _list(segment, "excluded", MAX_MEMBERS):
        raise Refused("excluded")
    included = list(_list(segment, "included", MAX_MEMBERS))
    for name, adds in (("includedContexts", True), ("excludedContexts", False)):
        for entry in _list(segment, name, MAX_TARGETS):
            target = _fields(entry, SEGMENT_TARGET_FIELDS)
            kind = _optional(target, "contextKind", str, "text") or ""
            values = _list(target, "values", MAX_MEMBERS)
            if not values:
                continue
            if not adds:
                raise Refused("excluded")
            if kind not in ("", "user"):
                raise Refused("context_kind", where="its included contexts")
            included.extend(values)
    rules = _list(segment, "rules", MAX_SEGMENT_RULES)
    if included and rules:
        raise Refused("mixed_segment")

    sid = segment_id(source, environment, "segment", key)
    name = _segment_name(key, environment)
    items = Items()
    if not rules:
        members = _members(included, "it")
        return SegmentOut(id_list_entry(sid, name, members), key, environment), items

    groups: List[List[Dict[str, Any]]] = []
    for index, raw_rule in enumerate(rules):
        where = f"rule {index + 1}"
        rule = _fields(raw_rule, SEGMENT_RULE_FIELDS)
        if _optional(rule, "weight", (int, float), "a number") is not None:
            raise Refused("rule_weight", where=where)
        _optional(rule, "id", str, "text")
        _optional(rule, "bucketBy", str, "text")
        _optional(rule, "rolloutContextKind", str, "text")
        alternatives: List[List[Tuple[str, str, Any]]] = [[]]
        rule_warned = False
        for c_index, raw_clause in enumerate(_list(rule, "clauses", MAX_CLAUSES)):
            clause = _clause(
                raw_clause,
                f"rule {index + 1}, clause {c_index + 1},",
                {},
                environment,
                in_segment=True,
            )
            items.add("clause", warned=clause.pattern)
            rule_warned = rule_warned or clause.pattern
            options = [[c] for c in clause.any_of] if clause.any_of else [[]]
            alternatives = [
                [*chosen, *clause.all_of, *option]
                for chosen in alternatives
                for option in options
            ]
            if len(alternatives) > MAX_SEGMENT_GROUPS:
                raise Refused(
                    "segment_too_large",
                    groups=MAX_SEGMENT_GROUPS,
                    conditions=MAX_SEGMENT_CONDITIONS,
                )
        items.add("rule")
        for conditions in alternatives:
            if not conditions:
                # A rule with no clause matches every user: LaunchDarkly
                # includes them all. Controlvar's segment needs a condition.
                raise Refused("segment_too_large", groups=0, conditions=0)
            groups.append([_dashboard(c) for c in conditions])
    conditions = sum(len(group) for group in groups)
    if len(groups) > MAX_SEGMENT_GROUPS or conditions > MAX_SEGMENT_CONDITIONS:
        raise Refused(
            "segment_too_large",
            groups=MAX_SEGMENT_GROUPS,
            conditions=MAX_SEGMENT_CONDITIONS,
        )
    entry = {
        "id": sid,
        "name": name,
        "description": None,
        "kind": "rules",
        "status": "active",
        "rules": {
            "logical_operator": "OR",
            "groups": [
                {"logical_operator": "AND", "conditions": group} for group in groups
            ],
        },
    }
    out = SegmentOut(entry, key, environment)
    if any(c.get("operator") == "regex" for group in groups for c in group):
        out.warnings.append(SEGMENT_PATTERN)
    return out, items


# ---------------------------------------------------------------------------
# Flags
# ---------------------------------------------------------------------------


def _comparable(value: Any) -> Any:
    """*value* with each whole number written one way (``3.0`` as ``3``)."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, dict):
        return {name: _comparable(item) for name, item in value.items()}
    if isinstance(value, list):
        return [_comparable(item) for item in value]
    return value


def comparison_key(value: Any) -> str:
    """Text two values share exactly when they are equal as Controlvar
    compares values (``flag_values.values_equal``, PostgreSQL's ``jsonb``):
    ``3`` and ``3.0`` alike, ``true`` and ``1`` not, objects whatever their
    keys' order. Each variation's is computed once, so comparing variations
    costs a string comparison, not a walk of both values."""
    return json.dumps(_comparable(value), sort_keys=True, separators=(",", ":"))


@dataclasses.dataclass
class Values:
    """A flag's values: its type, each variation (and its comparison key),
    the off and on values."""

    value_type: str
    variations: List[Any]
    keys: List[str]
    off: int
    on_value: Any
    off_value: Any

    def __post_init__(self) -> None:
        self.first: Dict[str, int] = {}
        for index, key in enumerate(self.keys):
            self.first.setdefault(key, index)
        self.counts = Counter(self.keys)
        self.off_key = self.keys[self.off]
        self.on_key = comparison_key(self.on_value)

    def same(self, a: int, b: int) -> bool:
        return self.keys[a] == self.keys[b]

    def is_off(self, index: int) -> bool:
        return self.keys[index] == self.off_key

    def is_on(self, index: int) -> bool:
        return self.keys[index] == self.on_key

    def first_index(self, index: int) -> int:
        """The first variation with the value of variation *index*."""
        return self.first[self.keys[index]]


def _type_of(value: Any) -> Optional[str]:
    if isinstance(value, bool):
        return BOOLEAN
    if isinstance(value, str):
        return STRING
    if _is_number(value):
        return NUMBER
    if isinstance(value, (dict, list)):
        return JSON
    return None


def _values(flag: Mapping[str, Any]) -> Tuple[List[Any], Optional[int]]:
    variations = _list(flag, "variations", MAX_VARIATIONS)
    off = flag.get("offVariation")
    if off is None:
        return variations, None
    index = _int(off)
    if index is None:
        raise Refused("field_type", field="offVariation", kind="a whole number")
    return variations, index


def _flag_values(variations: List[Any], keys: List[str], off: Optional[int]) -> Values:
    if off is None:
        raise Refused("off_absent")
    if not 0 <= off < len(variations):
        raise Refused("variation_index", where="its off variation")
    types = {_type_of(value) for value in variations}
    if len(types) != 1 or None in types:
        raise Refused("mixed_types")
    (value_type,) = types
    off_value = variations[off]
    if value_type == BOOLEAN:
        if off_value is not False:
            raise Refused("boolean_off")
        return Values(BOOLEAN, variations, keys, off, True, False)
    others = [v for v, k in zip(variations, keys) if k != keys[off]]
    if not others:
        raise Refused("one_value")
    return Values(value_type, variations, keys, off, others[0], off_value)


def _distribution(
    raw: Any, values: Values, where: str, warnings: Set[str]
) -> List[int]:
    """A variation-or-rollout as whole percentages per variation index (they
    add up to 100), as LaunchDarkly places a user: a bucket past the weights
    falls in the last entry."""
    vr = _fields(raw, VARIATION_OR_ROLLOUT_FIELDS) if raw is not None else {}
    return _served(vr, values, where, warnings)


def _served(
    holder: Mapping[str, Any], values: Values, where: str, warnings: Set[str]
) -> List[int]:
    percents = [0] * len(values.variations)
    variation = holder.get("variation")
    if variation is not None:
        index = _int(variation)
        if index is None or not 0 <= index < len(values.variations):
            raise Refused("variation_index", where=where)
        percents[index] = SPLIT_TOTAL
        return percents
    rollout = holder.get("rollout")
    if rollout is None:
        raise Refused("neither", where=where)
    rollout = _fields(rollout, ROLLOUT_FIELDS)
    kind = _optional(rollout, "kind", str, "text") or "rollout"
    if kind not in ("rollout", "experiment"):
        raise Refused("rollout_kind", where=where)
    if kind == "experiment":
        warnings.add(EXPERIMENT)
    if (_optional(rollout, "contextKind", str, "text") or "") not in ("", "user"):
        raise Refused("context_kind", where=where)
    if (_optional(rollout, "bucketBy", str, "text") or "key") != "key":
        warnings.add(BUCKET_BY)
    if rollout.get("seed") is not None:
        if _int(rollout.get("seed")) is None:
            raise Refused("field_type", field="seed", kind="a whole number")
        warnings.add(SEED)
    entries = _list(rollout, "variations", MAX_ROLLOUT_ENTRIES)
    if not entries:
        raise Refused("neither", where=where)
    weights = [0] * len(values.variations)
    reached = 0
    last = None
    for entry in entries:
        weighted = _fields(entry, WEIGHTED_FIELDS)
        index = _int(weighted.get("variation"))
        weight = _int(weighted.get("weight"))
        _optional(weighted, "untracked", bool, "true or false")
        if index is None or not 0 <= index < len(values.variations):
            raise Refused("variation_index", where=where)
        if weight is None:
            raise Refused("field_type", field="weight", kind="a whole number")
        if weight < 0:
            raise Refused("negative_weight", where=where)
        upto = min(reached + weight, WEIGHT_TOTAL)
        weights[index] += upto - reached
        reached = upto
        last = index
    weights[last] += WEIGHT_TOTAL - reached
    if any(weight % WEIGHT_PER_PERCENT for weight in weights):
        raise Refused("weights", where=where)
    return [weight // WEIGHT_PER_PERCENT for weight in weights]


def _by_value(percents: List[int], values: Values) -> List[Tuple[int, int]]:
    """``(index, percent)`` per distinct value served, the first index of
    each value, in index order; equal values' percentages added."""
    merged: Dict[int, int] = {}
    for index, percent in enumerate(percents):
        if percent:
            first = values.first_index(index)
            merged[first] = merged.get(first, 0) + percent
    return sorted(merged.items())


def _fallthrough(
    percents: List[int], values: Values, environment: str
) -> Tuple[int, Optional[List[Dict[str, Any]]]]:
    """The environment's ``rollout_percentage`` and ``split`` for users no
    rule matches."""
    served = _by_value(percents, values)
    if values.value_type == BOOLEAN:
        on = sum(p for i, p in served if values.variations[i] is True)
        return on, None
    on = sum(p for i, p in served if values.is_on(i))
    if all(values.is_on(i) or values.is_off(i) for i, _ in served):
        return on, None
    entries = [{"value": values.variations[i], "weight": p} for i, p in served]
    taken = {values.keys[i] for i, _ in served}
    for index, variation in enumerate(values.variations):
        if len(entries) >= MIN_SPLIT_ENTRIES:
            break
        if values.keys[index] in taken:
            continue
        entries.append({"value": variation, "weight": 0})
        taken.add(values.keys[index])
    if len(entries) > MAX_SPLIT_ENTRIES:
        raise Refused(
            "too_many_values", environment=environment, limit=MAX_SPLIT_ENTRIES
        )
    return SPLIT_TOTAL, entries


def _rule_serving(
    percents: List[int], values: Values, where: str
) -> Tuple[int, Optional[Tuple[Any]]]:
    """A rule's ``rollout_percentage`` and its own value (``(value,)``, or
    ``None`` for none): one value to a percentage of the users it matches,
    the rest off."""
    served = [(i, p) for i, p in _by_value(percents, values) if not values.is_off(i)]
    if len(served) > 1:
        raise Refused("rule_rollout", where=where)
    if not served:
        return 0, None
    index, percent = served[0]
    if values.value_type == BOOLEAN:
        return percent, None
    return percent, (values.variations[index],)


@dataclasses.dataclass
class FlagOut:
    entry: Dict[str, Any]
    key: str
    prerequisites: List[Tuple[str, int]]  # (flag key, variation index), sorted
    owned: List[SegmentOut]
    segments_used: Dict[str, Set[str]]  # environment -> LaunchDarkly segment keys
    warnings: Set[str]
    items: Items
    values: Values


def _rule_id(raw_id: Any, index: int, taken: Set[str]) -> str:
    if (
        isinstance(raw_id, str)
        and RULE_ID_PATTERN.fullmatch(raw_id)
        and raw_id not in taken
    ):
        return raw_id
    return str(index)


def _environment(
    key: str,
    flag: Mapping[str, Any],
    values: Values,
    environment: str,
    source: str,
    segment_keys: Mapping[str, Optional[str]],
    out: FlagOut,
) -> Dict[str, Any]:
    """What the flag serves in one environment."""
    rules: List[Dict[str, Any]] = []
    used: Set[str] = set()
    referenced: Set[str] = set()

    def add_rule(rule_id: str, rule: Dict[str, Any], serving: Tuple[int, Any]) -> None:
        percent, own = serving
        native = {
            "id": rule_id,
            "priority": len(rules),
            "rollout_percentage": percent,
            "rule": rule,
        }
        if own is not None:
            native["value"] = own[0]
        rules.append(native)

    # Targets first: the first list that holds a user's key decides, so a key
    # is kept only in the first list that holds it, and the lists of one
    # variation become one ID-list segment.
    targets = _list(flag, "targets", MAX_TARGETS)
    context_targets = _list(flag, "contextTargets", MAX_TARGETS)
    for _ in (*targets, *context_targets):
        out.items.add("target")
    plain = []
    for index, raw in enumerate(targets):
        target = _fields(raw, TARGET_FIELDS)
        kind = _optional(target, "contextKind", str, "text") or ""
        if kind not in ("", "user"):
            raise Refused("context_kind", where=f"target list {index + 1}")
        plain.append(target)
    ordered = []
    if context_targets:
        for index, raw in enumerate(context_targets):
            target = _fields(raw, TARGET_FIELDS)
            kind = _optional(target, "contextKind", str, "text") or ""
            values_listed = _list(target, "values", MAX_MEMBERS)
            if kind not in ("", "user"):
                if values_listed:
                    raise Refused("context_kind", where=f"target list {index + 1}")
                continue
            if not values_listed:
                variation = _int(target.get("variation"))
                for other in plain:
                    if _int(other.get("variation")) == variation:
                        ordered.append(other)
                        break
                continue
            ordered.append(target)
    else:
        ordered = plain
    seen: Set[str] = set()
    by_variation: Dict[int, List[str]] = {}
    order: List[int] = []
    for index, target in enumerate(ordered):
        variation = _int(target.get("variation"))
        if variation is None or not 0 <= variation < len(values.variations):
            raise Refused("variation_index", where=f"target list {index + 1}")
        keys = _members(
            _list(target, "values", MAX_MEMBERS), f"target list {index + 1}"
        )
        fresh = [k for k in keys if k not in seen]
        seen.update(fresh)
        first = values.first_index(variation)
        if first not in by_variation:
            by_variation[first] = []
            order.append(first)
        by_variation[first].extend(fresh)
    for variation in order:
        sid = segment_id(source, environment, "flag", key, "targets", str(variation))
        referenced.add(sid)
        out.owned.append(
            SegmentOut(
                id_list_entry(
                    sid,
                    _segment_name(f"{key} targets {variation}", environment),
                    by_variation[variation],
                ),
                key,
                environment,
                owner=key,
            )
        )
        percents = [0] * len(values.variations)
        percents[variation] = SPLIT_TOTAL
        condition = (SEGMENT_ATTRIBUTE, "in_segment", sid)
        add_rule(
            f"targets-{variation}",
            {"operator": "and", "conditions": [_native(condition)], "groups": []},
            _rule_serving(percents, values, "a target list"),
        )

    raw_rules = _list(flag, "rules", MAX_RULES)
    ids = [r.get("id") if isinstance(r, Mapping) else None for r in raw_rules]
    repeated = {i for i in ids if isinstance(i, str) and ids.count(i) > 1}
    taken: Set[str] = set(repeated)
    for index, raw_rule in enumerate(raw_rules):
        where = f"rule {index + 1}"
        rule = _fields(raw_rule, RULE_FIELDS)
        rule_warned = bool(_optional(rule, "trackEvents", bool, "true or false"))
        if rule_warned:
            out.warnings.add(DROPPED.format(setting=DROPPED_SETTINGS["trackEvents"]))
        _optional(rule, "id", str, "text")
        rule_id = _rule_id(rule.get("id"), index, taken)
        taken.add(rule_id)
        before = set(out.warnings)
        serving = _rule_serving(
            _served(rule, values, where, out.warnings), values, where
        )
        rule_warned = rule_warned or out.warnings != before
        conditions: List[Dict[str, Any]] = []
        groups: List[Dict[str, Any]] = []
        for c_index, raw_clause in enumerate(_list(rule, "clauses", MAX_CLAUSES)):
            clause = _clause(
                raw_clause,
                f"rule {index + 1}, clause {c_index + 1},",
                segment_keys,
                environment,
                in_segment=False,
            )
            out.items.add("clause", warned=clause.pattern)
            if clause.pattern:
                out.warnings.add(PATTERN)
            used.update(clause.segments)
            for condition in [*clause.all_of, *(clause.any_of or [])]:
                if condition[1] in ("in_segment", "not_in_segment"):
                    referenced.add(condition[2])
            if clause.key_list is not None:
                sid = segment_id(
                    source,
                    environment,
                    "flag",
                    key,
                    "rule",
                    rule_id,
                    "clause",
                    str(c_index),
                )
                referenced.add(sid)
                out.owned.append(
                    SegmentOut(
                        id_list_entry(
                            sid,
                            _segment_name(
                                f"{key} rule {index + 1} clause {c_index + 1}",
                                environment,
                            ),
                            clause.key_list,
                        ),
                        key,
                        environment,
                        owner=key,
                    )
                )
                word = "not_in_segment" if clause.key_negated else "in_segment"
                conditions.append(_native((SEGMENT_ATTRIBUTE, word, sid)))
                continue
            conditions.extend(_native(c) for c in clause.all_of)
            if clause.any_of:
                groups.append(
                    {
                        "operator": "or",
                        "conditions": [_native(c) for c in clause.any_of],
                        "groups": [],
                    }
                )
        out.items.add("rule", warned=rule_warned)
        add_rule(
            f"rule-{rule_id}",
            {"operator": "and", "conditions": conditions, "groups": groups},
            serving,
        )
    if len(referenced) > MAX_REFERENCED_SEGMENTS:
        raise Refused(
            "too_many_segments", limit=MAX_REFERENCED_SEGMENTS, environment=environment
        )
    out.segments_used[environment] = used

    percent, split = _fallthrough(
        _distribution(flag.get("fallthrough"), values, "its fallthrough", out.warnings),
        values,
        environment,
    )
    return {
        "is_active": bool(_optional(flag, "on", bool, "true or false")),
        "rollout_percentage": percent,
        "targeting_rules": {"rules": rules} if rules else None,
        "split": split,
    }


def _dropped(flag: Mapping[str, Any], warnings: Set[str]) -> None:
    """The settings Controlvar has no use for, warned when they are set."""
    for name in (
        "trackEvents",
        "trackEventsFallthrough",
        "clientSide",
        "excludeFromSummaries",
    ):
        if _optional(flag, name, bool, "true or false"):
            warnings.add(DROPPED.format(setting=DROPPED_SETTINGS[name]))
    availability = _optional(flag, "clientSideAvailability", Mapping, "an object")
    if availability is not None:
        _fields(availability, CLIENT_SIDE_FIELDS)
        if any(
            _optional(availability, name, bool, "true or false")
            for name in CLIENT_SIDE_FIELDS
        ):
            warnings.add(
                DROPPED.format(setting=DROPPED_SETTINGS["clientSideAvailability"])
            )
    ratio = flag.get("samplingRatio")
    if ratio is not None:
        if _int(ratio) is None:
            raise Refused("field_type", field="samplingRatio", kind="a whole number")
        if _int(ratio) != 1:
            warnings.add(DROPPED.format(setting=DROPPED_SETTINGS["samplingRatio"]))
    migration = _optional(flag, "migration", Mapping, "an object")
    if migration is not None:
        _fields(migration, MIGRATION_FIELDS)
        warnings.add(DROPPED.format(setting=DROPPED_SETTINGS["migration"]))
    debug = flag.get("debugEventsUntilDate")
    if debug is not None:
        if not _is_number(debug):
            raise Refused("field_type", field="debugEventsUntilDate", kind="a number")
        warnings.add(DROPPED.format(setting=DROPPED_SETTINGS["debugEventsUntilDate"]))
    _optional(flag, "salt", str, "text")
    if flag.get("version") is not None and _int(flag.get("version")) is None:
        raise Refused("field_type", field="version", kind="a whole number")


def _prerequisite_list(flag: Mapping[str, Any]) -> List[Tuple[str, int]]:
    found = []
    for raw in _list(flag, "prerequisites", MAX_FLAG_PREREQUISITES):
        entry = _fields(raw, PREREQUISITE_FIELDS)
        key = _optional(entry, "key", str, "text")
        variation = _int(entry.get("variation"))
        if key is None or variation is None:
            raise Refused(
                "field_type", field="prerequisites", kind="a list of key and variation"
            )
        found.append((key, variation))
    return sorted(found)


def _flag(
    key: str,
    raws: Mapping[str, Mapping[str, Any]],
    source: str,
    segment_keys: Mapping[str, Mapping[str, Optional[str]]],
) -> FlagOut:
    """One flag, from each environment's file (*raws*). Raises
    :class:`Refused`."""
    flags = {}
    for environment, raw in raws.items():
        flags[environment] = _fields(raw, FLAG_FIELDS)
    if named_key(key) != key or not 1 <= len(key) <= 100:
        raise Refused("key_rule")
    for flag in flags.values():
        inner = _optional(flag, "key", str, "text")
        if inner is not None and inner != key:
            raise Refused("key_differs")

    production = flags["production"]
    variations, off = _values(production)
    keys = [comparison_key(value) for value in variations]
    prerequisites = _prerequisite_list(production)
    for environment, flag in flags.items():
        if environment == "production":
            continue
        other_variations, other_off = _values(flag)
        if (
            other_off != off
            or len(other_variations) != len(variations)
            or [comparison_key(value) for value in other_variations] != keys
        ):
            raise Refused("variations_differ")
        if _prerequisite_list(flag) != prerequisites:
            raise Refused("prerequisites_differ")
    values = _flag_values(variations, keys, off)

    out = FlagOut(
        entry={},
        key=key,
        prerequisites=prerequisites,
        owned=[],
        segments_used={},
        warnings=set(),
        items=Items(),
        values=values,
    )
    environments = {}
    for environment in ENVIRONMENTS:
        flag = flags.get(environment)
        if flag is None:
            environments[environment] = {
                "is_active": False,
                "rollout_percentage": 0,
                "targeting_rules": None,
                "split": None,
            }
            continue
        _dropped(flag, out.warnings)
        if _optional(flag, "trackEventsFallthrough", bool, "true or false"):
            out.warnings.add(
                DROPPED.format(setting=DROPPED_SETTINGS["trackEventsFallthrough"])
            )
        environments[environment] = _environment(
            key, flag, values, environment, source, segment_keys[environment], out
        )
    out.entry = {
        "key": key,
        "name": key,
        "description": None,
        "tags": None,
        "value_type": values.value_type,
        "on_value": values.on_value,
        "off_value": values.off_value,
        "archived": False,
        "prerequisites": [],
        "environments": environments,
    }
    return out


def _requirement(target: FlagOut, variation: int) -> Dict[str, Any]:
    """A prerequisite on *target*'s *variation*, as Controlvar writes it."""
    values = target.values
    if not 0 <= variation < len(values.variations):
        raise Refused("variation_index", where="a prerequisite")
    required = values.variations[variation]
    if values.value_type == BOOLEAN:
        if required is not True:
            raise Refused("prerequisite_off")
        return {"key": target.key, "is": "on"}
    if values.is_off(variation):
        raise Refused("prerequisite_off")
    if values.counts[values.keys[variation]] > 1:
        raise Refused("prerequisite_ambiguous")
    return {"key": target.key, "value": required}


# ---------------------------------------------------------------------------
# The whole conversion
# ---------------------------------------------------------------------------


def convert(
    files: Mapping[str, Mapping[str, Any]], source: str, version: str
) -> Conversion:
    """*files* (environment name to parsed ``latest-all``; production always
    there, each holding a ``flags`` and a ``segments`` object) as a flag
    document. Raises :class:`Bounded` past a bound."""
    tally = Tally()
    deleted: Counter = Counter()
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
        elif set(files[environment]) - {"flags", "segments"}:
            document_warnings.append(
                {
                    "key": source,
                    "warning": EXTRA_TOP_LEVEL.format(environment=environment),
                }
            )

    refused_segments: Dict[Tuple[str, str], str] = {}
    segments: List[SegmentOut] = []
    segment_keys: Dict[str, Dict[str, Optional[str]]] = {}
    for environment in ENVIRONMENTS:
        if environment not in files:
            continue
        keys: Dict[str, Optional[str]] = {}
        for key, raw in files[environment]["segments"].items():
            if isinstance(raw, Mapping) and raw.get("deleted") is True:
                deleted["segment"] += 1
                continue
            try:
                converted, items = _segment(key, raw, environment, source)
            except Refused as refusal:
                segment_source_items(raw).into(tally, converted=False)
                tally.add("segment", "not_converted")
                refused_segments[(environment, key)] = refusal.reason
                keys[key] = None
                continue
            converted.items = items
            keys[key] = converted.entry["id"]
            segments.append(converted)
        segment_keys[environment] = keys

    unknown_fields: Counter = Counter()
    flags: Dict[str, FlagOut] = {}
    refused_flags: Dict[str, str] = {}
    flag_items: Dict[str, Items] = {}
    production_keys = []
    for key, raw in files["production"]["flags"].items():
        if isinstance(raw, Mapping) and raw.get("deleted") is True:
            deleted["flag"] += 1
            continue
        production_keys.append(key)
    for environment in ENVIRONMENTS[1:]:
        if environment in files:
            for key, raw in files[environment]["flags"].items():
                if isinstance(raw, Mapping) and raw.get("deleted") is True:
                    deleted["flag"] += 1

    for key in production_keys:
        raws = {}
        items = Items()
        missing = None
        for environment in ENVIRONMENTS:
            if environment not in files:
                continue
            raw = files[environment]["flags"].get(key)
            if raw is None or (isinstance(raw, Mapping) and raw.get("deleted") is True):
                missing = missing or environment
                continue
            raws[environment] = raw
            found = source_items(raw)
            items.total.update(found.total)
        flag_items[key] = items
        try:
            if missing is not None:
                raise Refused("missing_in", environment=missing)
            flags[key] = _flag(key, raws, source, segment_keys)
        except Refused as refusal:
            refused_flags[key] = refusal.reason
            if refusal.args[0] == "unknown_field":
                unknown_fields[refusal.values.get("named", "")] += 1
    # Flags in another file only are not converted either.
    for environment in ENVIRONMENTS[1:]:
        if environment not in files:
            continue
        for key, raw in files[environment]["flags"].items():
            if key in flag_items or (
                isinstance(raw, Mapping) and raw.get("deleted") is True
            ):
                continue
            flag_items[key] = source_items(raw)
            refused_flags[key] = REFUSALS["missing_in"].format(environment="production")

    every_flag_field = None
    if len(unknown_fields) == 1 and flag_items:
        ((named, count),) = unknown_fields.items()
        if count == len(flag_items):
            every_flag_field = named

    # Prerequisites, and the segments each flag uses: a flag whose
    # prerequisite or segment is not converted is not converted either.
    changed = True
    while changed:
        changed = False
        for key in sorted(flags):
            flag = flags[key]
            try:
                for environment, used in flag.segments_used.items():
                    for name in sorted(used):
                        if segment_keys[environment].get(name) is None:
                            raise Refused("segment_not_converted", where="a rule")
                required = []
                for target_key, variation in flag.prerequisites:
                    target = flags.get(target_key)
                    if target is None:
                        raise Refused(
                            "prerequisite_missing",
                            flag=named_key(target_key)
                            if named_key(target_key) != "?"
                            else "a flag",
                        )
                    required.append(_requirement(target, variation))
                flag.entry["prerequisites"] = sorted(required, key=lambda r: r["key"])
            except Refused as refusal:
                refused_flags[key] = refusal.reason
                del flags[key]
                changed = True

    document, notes, kept_flags, kept_segments = _checked(
        source,
        version,
        flags,
        segments,
        refused_flags,
        refused_segments,
        document_warnings,
        segment_keys,
    )

    # Each source item's outcome. A flag that is not converted has its items
    # counted from its files; a converted one, as its conversion walked them,
    # so an item it passed over without a word is missing from the count.
    for key in sorted(flag_items):
        if key not in kept_flags:
            tally.add("flag", "not_converted")
            flag_items[key].into(tally, converted=False)
            continue
        kept = flags[key]
        tally.add("flag", "warned" if kept.warnings else "converted")
        kept.items.into(tally, converted=True)
    for segment in segments:
        kept = segment.entry["id"] in kept_segments
        if kept:
            tally.add("segment", "warned" if segment.warnings else "converted")
        else:
            tally.add("segment", "not_converted")
        segment.items.into(tally, converted=kept)
    return Conversion(document, notes, tally, deleted, every_flag_field)


def _checked(
    source: str,
    version: str,
    flags: Dict[str, FlagOut],
    segments: List[SegmentOut],
    refused_flags: Dict[str, str],
    refused_segments: Dict[Tuple[str, str], str],
    document_warnings: List[Dict[str, str]],
    segment_keys: Mapping[str, Mapping[str, Optional[str]]],
) -> Tuple[Dict[str, Any], List[Note], Set[str], Set[str]]:
    """The document, checked by ``validate_document`` until it refuses
    nothing: each refused entry leaves with every flag that requires it or
    uses it."""
    kept_flags = dict(flags)
    kept_segments = {s.entry["id"]: s for s in segments}
    for flag in kept_flags.values():
        for owned in flag.owned:
            kept_segments[owned.entry["id"]] = owned

    def remove_flag(key: str, reason: str) -> None:
        flag = kept_flags.pop(key, None)
        if flag is None:
            return
        refused_flags[key] = reason
        for owned in flag.owned:
            kept_segments.pop(owned.entry["id"], None)

    while True:
        # A flag whose prerequisite or segment has left goes with it.
        moved = True
        while moved:
            moved = False
            for key in sorted(kept_flags):
                flag = kept_flags[key]
                gone_prerequisite = next(
                    (
                        p["key"]
                        for p in flag.entry["prerequisites"]
                        if p["key"] not in kept_flags
                    ),
                    None,
                )
                if gone_prerequisite is not None:
                    remove_flag(
                        key,
                        REFUSALS["prerequisite_missing"].format(flag=gone_prerequisite),
                    )
                    moved = True
                    continue
                for environment, used in flag.segments_used.items():
                    if any(
                        segment_keys[environment].get(name) not in kept_segments
                        for name in used
                    ):
                        remove_flag(
                            key,
                            REFUSALS["segment_not_converted"].format(where="a rule"),
                        )
                        moved = True
                        break
        document = _document(source, version, kept_flags, kept_segments, [])
        problems = validate_document(document, known_flags=())
        removed = False
        for problem in problems:
            codes = ", ".join(sorted({r["code"] for r in problem.get("reasons", ())}))
            if problem["kind"] == "document":
                bound = {
                    TOO_MANY_FLAGS,
                    TOO_MANY_SEGMENTS,
                    TOO_MANY_MEMBERS,
                    TOO_MANY_PATTERNS,
                }
                if any(r["code"] in bound for r in problem.get("reasons", ())):
                    raise Bounded("The document would pass a bound of a flag document.")
                raise RuntimeError("the converted document's envelope is refused")
            reason = REFUSALS["refused_by_controlvar"].format(codes=codes or "invalid")
            if problem["kind"] == "flag":
                key = problem.get("key")
                if key is None:
                    key = document["flags"][_position(problem)]["key"]
                remove_flag(key, reason)
            else:
                sid = problem.get("id")
                if sid is None:
                    sid = document["segments"][_position(problem)]["id"]
                segment = kept_segments.pop(sid, None)
                if segment is not None and segment.owner is not None:
                    remove_flag(segment.owner, reason)
                elif segment is not None:
                    refused_segments[(segment.environment, segment.key)] = reason
            removed = True
        if not removed:
            break

    not_converted = []
    for key in sorted(refused_flags):
        reason = refused_flags[key]
        reason = reason[0].upper() + reason[1:] + "."
        not_converted.append({"kind": "flag", "key": shown(key), "reason": reason})
    for environment, key in sorted(refused_segments):
        reason = f"In {environment}: {refused_segments[(environment, key)]}."
        not_converted.append({"kind": "segment", "key": shown(key), "reason": reason})
    not_converted.sort(key=lambda n: (n["kind"], n["key"], n["reason"]))
    # (kind, key, text): flags first, then segments, each by key.
    warned: List[Tuple[str, str, str]] = []
    for key in sorted(kept_flags):
        for text in sorted(kept_flags[key].warnings):
            warned.append(("flag", key, text))
    for sid in sorted(kept_segments):
        segment = kept_segments[sid]
        for text in segment.warnings:
            warned.append(
                ("segment", shown(segment.key), f"In {segment.environment}: {text}")
            )
    warned.sort()
    warnings = [{"key": key, "warning": text} for _, key, text in warned]
    document = _document(
        source, version, kept_flags, kept_segments, [*document_warnings, *warnings]
    )
    document["conversion"]["not_converted"] = not_converted
    notes = [
        Note("document", entry["key"], entry["warning"]) for entry in document_warnings
    ]
    notes += [
        Note(entry["kind"], entry["key"], entry["reason"], refused=True)
        for entry in not_converted
    ]
    notes += [Note(kind, key, text) for kind, key, text in warned]
    return document, notes, set(kept_flags), set(kept_segments)


def _position(problem: Mapping[str, Any]) -> int:
    text = problem["position"]
    return int(text[text.index("[") + 1 : text.index("]")])


def _document(
    source: str,
    version: str,
    flags: Mapping[str, FlagOut],
    segments: Mapping[str, SegmentOut],
    warnings: List[Dict[str, str]],
) -> Dict[str, Any]:
    return {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "source": {"tool": TOOL, "version": version},
        "bucketing": dict(BUCKETING),
        "conversion": {"not_converted": [], "warnings": warnings},
        "segments": [segments[sid].entry for sid in sorted(segments)],
        "flags": [flags[key].entry for key in sorted(flags)],
    }
