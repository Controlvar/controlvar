"""The ruleset's second format, schema 2 (beta): how the relay reads it and
answers from it.

``GET /api/v1/sdk/ruleset?schema=2`` (Controlvar 0.51.0 and later) lists three
kinds of active flag as local entries that schema 1 leaves to the server: a
string, number or json flag with a split, one whose rules have values of their
own, and a flag of any type that requires other flags. The document::

    {"schema": 2, "version": "<sha256 hex>", "bucketing": "md5-mod100-v1",
     "split_bucketing": "md5-mod100-split-v1", "flags": [...]}

The Python SDK's evaluator reads schema 1 only, and stays that way. This
module reads schema 2 with that evaluator's public names (its ``__all__``) for
everything schema 1 already has (conditions, groups, the context, the rollout,
the value types) and adds the rest.

**The document** is read only when its keys are exactly those five,
``schema`` is the integer 2, the two bucketing names are these, ``version`` is
text and ``flags`` a list of objects, each with a text ``key`` no other has.
Anything else is a format the relay does not read (:func:`is_supported_format`).

**An entry** is read only when it holds nothing the relay does not know: every
key of the entry, of its rules and default rule, of their groups and
conditions, of its split's parts and of its prerequisites is one listed below
(:data:`ENTRY_KEYS` and the rest; values are data and are never looked into:
``on_value``, ``off_value``, a split part's, a rule's, a requirement's and a
condition's ``value``), and what it holds is well formed:

* an active local entry is schema 1's, checked by the evaluator's own
  ``index_ruleset`` on the entry without its split, prerequisites and rules'
  values;
* ``split`` is a non-empty list of ``{"value", "weight"}``, each weight a whole
  number of at least 0, the weights adding up to 100, each value of the
  entry's ``value_type``;
* a rule's or the default rule's ``value`` is of the entry's ``value_type``;
* a split and rules' values belong to a string, number or json flag only;
* ``prerequisites`` is a non-empty list, each ``{"key", "is": "on"}`` or
  ``{"key", "value"}`` with a value that is not null, no key twice.

An entry the relay does not read is not answered, and neither is a flag that
requires it, directly or through other flags; every other entry still is. So a
field a newer server adds is never passed over: its flag goes to the server.

**A local entry with prerequisites** is answered only when following them
cannot answer differently from the server. That is decided once per entry,
when the document is read (:func:`index_ruleset`), never while a request is
answered:

* every flag it requires, directly or through another active local flag, is in
  the document and read, and each active one is a local entry;
* a boolean flag is required only as ``is: "on"``, and a required value is one
  the flag it names could serve;
* following them is bounded as the server bounds it: no walk of more than
  :data:`MAX_LINKS` links (which is a chain that long or a cycle) and no more
  than :data:`MAX_REACH` flags reached, the flag itself not counted.

**Evaluation** is the server's (:func:`evaluate`):

* an inactive flag: off, ``reason: "inactive"``, its off value;
* each prerequisite in document order, the flag it names evaluated for the
  same user and context in the same way. ``is: "on"`` is met when that flag is
  on; ``value`` only when it is on AND serves the value, compared as
  PostgreSQL's ``jsonb`` compares (:func:`json_equal`: ``3`` is ``3.0``,
  ``true`` is not ``1``, objects by keys, arrays in order). The first one not
  met gives off, ``reason: "prerequisite"``, the off value;
* then schema 1's rules, default rule and rollout;
* the value: ``enabled`` for a boolean flag; the off value when off; when on,
  the matched rule's (or default rule's) own value if it has one, else the
  split's for the user (bucket ``int(md5(f"{user_id}:{flag_key}:split")
  .hexdigest(), 16) % 100``, the parts taking the buckets in order, each as
  many as its weight), else the on value.

Each flag is evaluated at most once per request. A prerequisite evaluated on
the way is not an answer: only the flag asked for is reported.
"""

from __future__ import annotations

import hashlib
from typing import Any, Dict, FrozenSet, List, Mapping, Optional, Set, Union

from controlvar.evaluator import (
    BUCKETING,
    DEFER,
    RULESET_SCHEMA,
    copy_value,
    entry_value_type,
    evaluate_group,
    flatten_context,
    in_rollout,
    is_value_of_type,
    is_well_formed,
    reads_locally,
)
from controlvar.evaluator import (
    index_ruleset as index_schema_1,
)

#: The format this module reads.
SCHEMA = 2
#: The split's bucketing function, by name.
SPLIT_BUCKETING = "md5-mod100-split-v1"
#: Links followed at most from a flag through its prerequisites, and flags
#: reached at most (the flag itself not counted): the server's MAX_DEPTH and
#: MAX_REACH (backend/tests/integration/relay pins them equal by importing both).
MAX_LINKS = 3
MAX_REACH = 20
#: What a split's weights add up to.
SPLIT_TOTAL = 100
#: The one kind of ``is`` requirement.
ON = "on"
LOCAL = "local"
REMOTE = "remote"

#: Every key of each part of the document, exactly as the relay knows them.
DOCUMENT_KEYS = frozenset(
    {"schema", "version", "bucketing", "split_bucketing", "flags"}
)
ENTRY_KEYS = frozenset(
    {
        "key",
        "active",
        "evaluation",
        "rollout_percentage",
        "rules",
        "default_rule",
        "value_type",
        "on_value",
        "off_value",
        "split",
        "prerequisites",
    }
)
RULE_KEYS = frozenset({"id", "match", "rollout_percentage", "value"})
DEFAULT_RULE_KEYS = frozenset({"id", "rollout_percentage", "value"})
GROUP_KEYS = frozenset({"op", "conditions", "groups"})
CONDITION_KEYS = frozenset({"attribute", "operator", "value"})
SPLIT_PART_KEYS = frozenset({"value", "weight"})
#: The two forms of a requirement.
IS_ON_KEYS = frozenset({"key", "is"})
VALUE_KEYS = frozenset({"key", "value"})
#: Group nesting the relay reads at most; schema 1's evaluator reads no deeper.
MAX_GROUP_DEPTH = 64

Answer = Dict[str, Any]


class Ruleset2:
    """A schema 2 document as the relay reads it. Immutable once built.

    ``flags`` holds every entry by key, as the document has it. ``answerable``
    is the keys :func:`evaluate` may answer: the entries read that are
    inactive, or active and local with prerequisites that can be followed.
    ``every_entry_read`` is whether the relay read every entry.
    """

    __slots__ = (
        "schema",
        "bucketing",
        "split_bucketing",
        "version",
        "flags",
        "answerable",
        "every_entry_read",
    )

    def __init__(
        self,
        version: str,
        flags: Dict[str, Dict[str, Any]],
        answerable: FrozenSet[str],
        every_entry_read: bool,
    ) -> None:
        self.schema = SCHEMA
        self.bucketing = BUCKETING
        self.split_bucketing = SPLIT_BUCKETING
        self.version = version
        self.flags = flags
        self.answerable = answerable
        self.every_entry_read = every_entry_read

    def local_flags(self) -> int:
        """Active flags the relay answers itself (health's ``local_flags``)."""
        return sum(1 for key in self.answerable if self.flags[key]["active"] is True)

    def active_flags(self) -> int:
        return sum(1 for entry in self.flags.values() if entry.get("active") is True)


# --------------------------------------------------------------------------- the document


def is_supported_format(document: Any) -> bool:
    """Whether *document* is a schema 2 document the relay reads."""
    if not isinstance(document, dict) or set(document) != DOCUMENT_KEYS:
        return False
    schema = document["schema"]
    if isinstance(schema, bool) or not isinstance(schema, int) or schema != SCHEMA:
        return False
    if (
        document["bucketing"] != BUCKETING
        or document["split_bucketing"] != SPLIT_BUCKETING
        or not isinstance(document["version"], str)
        or not isinstance(document["flags"], list)
    ):
        return False
    seen: Set[str] = set()
    for entry in document["flags"]:
        if not isinstance(entry, dict):
            return False
        key = entry.get("key")
        if not isinstance(key, str) or key in seen:
            return False
        seen.add(key)
    return True


def index_ruleset(document: Any) -> Optional[Ruleset2]:
    """*document* as the relay reads it, or None when it is not a schema 2
    document the relay reads (:func:`is_supported_format`). An entry the relay
    does not read leaves the rest of the document in use."""
    if not is_supported_format(document):
        return None
    flags = {entry["key"]: entry for entry in document["flags"]}
    read = {key: entry for key, entry in flags.items() if _readable(entry)}
    answerable = {key for key, entry in read.items() if entry["active"] is False}
    answerable |= _followable(read)
    return Ruleset2(
        document["version"], flags, frozenset(answerable), len(read) == len(flags)
    )


def _keys_known(entry: Dict[str, Any]) -> bool:
    """Whether every key of *entry*, at every level, is one the relay knows.
    Values are never looked into."""
    if not set(entry) <= ENTRY_KEYS:
        return False
    rules = entry.get("rules")
    if rules is not None:
        if not isinstance(rules, list):
            return False
        for rule in rules:
            if not isinstance(rule, dict) or not set(rule) <= RULE_KEYS:
                return False
            if "match" in rule and not _group_keys_known(rule["match"]):
                return False
    default_rule = entry.get("default_rule")
    if default_rule is not None and (
        not isinstance(default_rule, dict) or not set(default_rule) <= DEFAULT_RULE_KEYS
    ):
        return False
    if "split" in entry:
        split = entry["split"]
        if not isinstance(split, list) or not all(
            isinstance(part, dict) and set(part) <= SPLIT_PART_KEYS for part in split
        ):
            return False
    if "prerequisites" in entry:
        requirements = entry["prerequisites"]
        if not isinstance(requirements, list) or not all(
            isinstance(item, dict)
            and set(item) in (IS_ON_KEYS, VALUE_KEYS)
            and isinstance(item["key"], str)
            for item in requirements
        ):
            return False
    return True


def _group_keys_known(group: Any) -> bool:
    """A rule's ``match``: each group's keys and each condition's. Iterative,
    and no deeper than :data:`MAX_GROUP_DEPTH`."""
    stack = [(group, 0)]
    while stack:
        node, depth = stack.pop()
        if depth > MAX_GROUP_DEPTH or not isinstance(node, dict):
            return False
        if not set(node) <= GROUP_KEYS:
            return False
        conditions = node.get("conditions", [])
        children = node.get("groups", [])
        if not isinstance(conditions, list) or not isinstance(children, list):
            return False
        for condition in conditions:
            if not isinstance(condition, dict) or not set(condition) <= CONDITION_KEYS:
                return False
        stack.extend((child, depth + 1) for child in children)
    return True


def _has_rule_value(entry: Dict[str, Any]) -> bool:
    rules = entry.get("rules") or []
    default_rule = entry.get("default_rule")
    return any("value" in rule for rule in rules) or (
        isinstance(default_rule, dict) and "value" in default_rule
    )


def _readable(entry: Dict[str, Any]) -> bool:
    """Whether the relay reads *entry* (the module docstring)."""
    if not _keys_known(entry):
        return False
    active = entry.get("active")
    if not isinstance(active, bool):
        return False
    if "value_type" not in entry and ("split" in entry or _has_rule_value(entry)):
        return False
    if not active:
        return entry_value_type(entry) is not None
    evaluation = entry.get("evaluation")
    if evaluation == REMOTE:
        return True
    if evaluation != LOCAL:
        return False
    return _local_entry_ok(entry)


def _schema_1_part(entry: Dict[str, Any]) -> Dict[str, Any]:
    """*entry* without what schema 2 adds: its split, its prerequisites and
    its rules' values. A copy: *entry* is not changed."""
    part = {k: v for k, v in entry.items() if k not in ("split", "prerequisites")}
    if isinstance(entry.get("rules"), list):
        part["rules"] = [
            {k: v for k, v in rule.items() if k != "value"} for rule in entry["rules"]
        ]
    if isinstance(entry.get("default_rule"), dict):
        part["default_rule"] = {
            k: v for k, v in entry["default_rule"].items() if k != "value"
        }
    return part


def _local_entry_ok(entry: Dict[str, Any]) -> bool:
    part = _schema_1_part(entry)
    alone = {
        "schema": RULESET_SCHEMA,
        "bucketing": BUCKETING,
        "version": "",
        "flags": [part],
    }
    if index_schema_1(alone) is None or not reads_locally(part):
        return False
    value_type = entry_value_type(part)
    if "split" in entry and not _split_ok(entry["split"], value_type):
        return False
    for rule in [*entry["rules"], entry.get("default_rule")]:
        if (
            rule is not None
            and "value" in rule
            and not is_value_of_type(rule["value"], value_type)
        ):
            return False
    if "prerequisites" in entry and not _requirements_ok(entry["prerequisites"]):
        return False
    return True


def _split_ok(split: Any, value_type: Optional[str]) -> bool:
    if not isinstance(split, list) or not split:
        return False
    total = 0
    for part in split:
        if not isinstance(part, dict) or set(part) != SPLIT_PART_KEYS:
            return False
        weight = part["weight"]
        if isinstance(weight, bool) or not isinstance(weight, int) or weight < 0:
            return False
        if not is_value_of_type(part["value"], value_type):
            return False
        total += weight
    return total == SPLIT_TOTAL


def _requirements_ok(requirements: Any) -> bool:
    if not isinstance(requirements, list) or not requirements:
        return False
    seen: Set[str] = set()
    for item in requirements:
        if not isinstance(item, dict) or not isinstance(item.get("key"), str):
            return False
        if set(item) == IS_ON_KEYS:
            if item["is"] != ON:
                return False
        elif set(item) == VALUE_KEYS:
            if item["value"] is None:
                return False
        else:
            return False
        if item["key"] in seen:
            return False
        seen.add(item["key"])
    return True


# --------------------------------------------------------------------------- prerequisites


def _followable(read: Dict[str, Dict[str, Any]]) -> Set[str]:
    """The active local entries in *read* whose prerequisites, if any, can be
    followed (the module docstring). Each entry is decided on its own, with
    work bounded by the limits whatever the document holds."""
    lists = {
        key: [item["key"] for item in entry["prerequisites"]]
        for key, entry in read.items()
        if entry["active"] is True and "prerequisites" in entry
    }
    followable = set()
    for key, entry in read.items():
        if entry["active"] is not True or entry["evaluation"] != LOCAL:
            continue
        if key not in lists or (
            _within_limits(lists, key) and _every_requirement_local(read, key)
        ):
            followable.add(key)
    return followable


def _within_limits(lists: Mapping[str, List[str]], start: str) -> bool:
    """Whether following *start*'s prerequisites stays within the limits:
    no walk of more than :data:`MAX_LINKS` links, and at most
    :data:`MAX_REACH` flags reached, *start* not counted.

    A walk of ``MAX_LINKS + 1`` links exists exactly when there is a chain that
    long or a cycle within reach, so both are found by following the lists a
    level at a time. A list has no key twice, so one longer than
    :data:`MAX_REACH` reaches too many flags at once; each level is cut as
    soon as the flags reached are too many."""
    reached: Set[str] = set()
    level = {start}
    for _ in range(MAX_LINKS + 1):
        following: Set[str] = set()
        for node in level:
            required = lists.get(node, ())
            if len(required) > MAX_REACH:
                return False
            following.update(required)
        if not following:
            return True
        reached |= following
        reached.discard(start)
        if len(reached) > MAX_REACH:
            return False
        level = following
    return False


def _every_requirement_local(read: Dict[str, Dict[str, Any]], start: str) -> bool:
    """Whether every requirement met on the way from *start* is one the relay
    answers as the server does. A required flag that is off answers off
    whatever it requires, so it is not followed further. Visits at most the
    flags :func:`_within_limits` allowed."""
    seen = {start}
    stack = [start]
    while stack:
        for item in read[stack.pop()].get("prerequisites", ()):
            required = read.get(item["key"])
            if required is None:
                return False
            if "value" in item:
                value_type = entry_value_type(required)
                if value_type in (None, "boolean") or not is_value_of_type(
                    item["value"], value_type
                ):
                    return False
            if not required["active"]:
                continue
            if required["evaluation"] != LOCAL:
                return False
            if item["key"] not in seen:
                seen.add(item["key"])
                stack.append(item["key"])
    return True


# --------------------------------------------------------------------------- values


def json_equal(a: Any, b: Any) -> bool:
    """Whether PostgreSQL's ``jsonb`` holds two JSON values equal: numbers as
    numbers (``3`` is ``3.0``), a boolean never a number (``true`` is not
    ``1``), strings exactly, objects by their keys and values, arrays by
    length and items in order. Iterative."""
    stack = [(a, b)]
    while stack:
        x, y = stack.pop()
        if isinstance(x, bool) or isinstance(y, bool):
            if not (isinstance(x, bool) and isinstance(y, bool) and x is y):
                return False
        elif _is_number(x) or _is_number(y):
            if not (_is_number(x) and _is_number(y) and x == y):
                return False
        elif isinstance(x, str) or isinstance(y, str):
            if not (isinstance(x, str) and isinstance(y, str) and x == y):
                return False
        elif isinstance(x, dict) or isinstance(y, dict):
            if not (isinstance(x, dict) and isinstance(y, dict)):
                return False
            if x.keys() != y.keys():
                return False
            stack.extend((x[key], y[key]) for key in x)
        elif isinstance(x, list) or isinstance(y, list):
            if not (isinstance(x, list) and isinstance(y, list)) or len(x) != len(y):
                return False
            stack.extend(zip(x, y))
        elif not (x is None and y is None):
            return False
    return True


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def split_bucket(user_id: str, flag_key: str) -> int:
    """``md5-mod100-split-v1``: the whole MD5 digest of the UTF-8
    ``"{user_id}:{flag_key}:split"`` as one big-endian number, mod 100. Not
    the rollout's bucket, which hashes ``"{user_id}:{flag_key}"``."""
    text = f"{user_id}:{flag_key}:split".encode("utf-8")
    digest = hashlib.md5(text, usedforsecurity=False)
    return int(digest.hexdigest(), 16) % 100


def _split_value(split: List[Dict[str, Any]], user_id: str, flag_key: str) -> Any:
    """The value *split* serves the user, or DEFER (weights the index has
    already checked add up to 100, so it never does)."""
    bucket = split_bucket(user_id, flag_key)
    below = 0
    for part in split:
        below += part["weight"]
        if bucket < below:
            return part["value"]
    return DEFER


# --------------------------------------------------------------------------- evaluation


class _Request:
    """One request's evaluations: the same user and context throughout, each
    flag evaluated at most once (``memo``)."""

    def __init__(
        self, ruleset: Ruleset2, user_id: str, context: Optional[Mapping[str, Any]]
    ) -> None:
        self.ruleset = ruleset
        self.user_id = user_id
        self.context = context
        self.memo: Dict[str, Union[Answer, Any]] = {}
        self._flat: Optional[Dict[str, Any]] = None
        self._reached = 0

    def flat(self) -> Dict[str, Any]:
        if self._flat is None:
            self._flat = flatten_context(self.context)
        return self._flat

    def answer(self, key: str) -> Union[Answer, Any]:
        """One flag asked for: its answer, or DEFER."""
        self._reached = 0
        return self._answer(key, 0, frozenset())

    def _answer(self, key: str, links: int, path: FrozenSet[str]) -> Union[Answer, Any]:
        if key in self.memo:
            return self.memo[key]
        # Never reached for an entry the index allowed; kept so that no
        # document can make the walk longer.
        if links > MAX_LINKS or key in path:
            return DEFER
        if links:
            self._reached += 1
            if self._reached > MAX_REACH:
                return DEFER
        if key not in self.ruleset.answerable:
            self.memo[key] = DEFER
            return DEFER
        entry = self.ruleset.flags[key]
        if not entry["active"]:
            result = self._served(entry, key, False, "inactive", None)
        else:
            result = self._requirements(entry, key, links, path | {key})
            if result is None:
                result = self._rules(entry, key)
        self.memo[key] = result
        return result

    def _requirements(
        self, entry: Dict[str, Any], key: str, links: int, path: FrozenSet[str]
    ) -> Optional[Union[Answer, Any]]:
        """None when every requirement is met; else DEFER, or the answer of
        the first one not met."""
        for item in entry.get("prerequisites", ()):
            required = self._answer(item["key"], links + 1, path)
            if required is DEFER:
                return DEFER
            met = required["enabled"] is True and (
                "is" in item or json_equal(required["value"], item["value"])
            )
            if not met:
                return self._served(entry, key, False, "prerequisite", None)
        return None

    def _rules(self, entry: Dict[str, Any], key: str) -> Union[Answer, Any]:
        flat = self.flat()
        for rule in entry.get("rules") or []:
            matched = evaluate_group(rule["match"], flat)
            if matched is DEFER:
                return DEFER
            if matched:
                enabled = in_rollout(rule["rollout_percentage"], self.user_id, key)
                return self._served(entry, key, enabled, "targeting_rule", rule)
        default_rule = entry.get("default_rule")
        if default_rule is not None:
            enabled = in_rollout(default_rule["rollout_percentage"], self.user_id, key)
            return self._served(entry, key, enabled, "targeting_rule", default_rule)
        enabled = in_rollout(entry.get("rollout_percentage") or 0, self.user_id, key)
        return self._served(entry, key, enabled, "rollout", None)

    def _served(
        self,
        entry: Dict[str, Any],
        key: str,
        enabled: bool,
        reason: str,
        rule: Optional[Dict[str, Any]],
    ) -> Union[Answer, Any]:
        value_type = entry_value_type(entry)
        if value_type == "boolean":
            value: Any = enabled
        elif not enabled:
            value = entry["off_value"]
        elif rule is not None and "value" in rule:
            value = rule["value"]
        elif "split" in entry:
            value = _split_value(entry["split"], self.user_id, key)
            if value is DEFER:
                return DEFER
        else:
            value = entry["on_value"]
        return {
            "enabled": enabled,
            "reason": reason,
            "value": value,
            "value_type": value_type,
        }


def _inputs_ok(user_id: Any, context: Any) -> bool:
    return (
        isinstance(user_id, str) and is_well_formed(user_id) and is_well_formed(context)
    )


def evaluate(
    ruleset: Ruleset2,
    flag_key: str,
    user_id: str,
    context: Optional[Mapping[str, Any]],
) -> Union[Answer, Any]:
    """One flag: ``{"enabled", "reason", "value", "value_type"}`` as the server
    answers it, or DEFER. *context* is what the server would receive, or None.
    The value is a copy."""
    if (
        not isinstance(flag_key, str)
        or not is_well_formed(flag_key)
        or not _inputs_ok(user_id, context)
    ):
        return DEFER
    result = _Request(ruleset, user_id, context).answer(flag_key)
    if result is DEFER:
        return DEFER
    return {**result, "value": copy_value(result["value"])}


def evaluate_all(
    ruleset: Ruleset2, user_id: str, context: Optional[Mapping[str, Any]]
) -> Optional[Dict[str, bool]]:
    """Every active flag's ``enabled``, inactive ones left out, or None when
    the relay did not read every entry or any active flag defers."""
    if not ruleset.every_entry_read or not _inputs_ok(user_id, context):
        return None
    request = _Request(ruleset, user_id, context)
    flags: Dict[str, bool] = {}
    for key, entry in ruleset.flags.items():
        if not entry["active"]:
            continue
        result = request.answer(key)
        if result is DEFER:
            return None
        flags[key] = result["enabled"]
    return flags
