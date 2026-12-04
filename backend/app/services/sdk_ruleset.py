"""
The flag ruleset that server-side SDKs download to evaluate flags locally.

``GET /api/v1/sdk/ruleset`` returns every feature flag in the deployment in
one normalised shape, so a server-side SDK can answer
``/feature-flags/evaluate/{key}`` itself -- or, when it cannot be sure of
giving the server's answer, ask the server as it does today. This module
builds that document; the route only serves it.

The contract (``schema`` 1, beta)::

    {"schema": 1, "version": "<sha256 hex>", "bucketing": "md5-mod100-v1",
     "flags": [
       {"key": "new_search", "active": true, "evaluation": "local",
        "rollout_percentage": 25,
        "rules": [{"id": "dashboard", "rollout_percentage": 100,
                   "match": {"op": "and",
                             "conditions": [{"attribute": "user.country",
                                             "operator": "in",
                                             "value": ["US", "CA"]}],
                             "groups": []}}],
        "default_rule": null},
       {"key": "checkout_label", "active": true, "evaluation": "local",
        "rollout_percentage": 50, "rules": [], "default_rule": null,
        "value_type": "string", "on_value": "Buy now",
        "off_value": "Purchase"},
       {"key": "old_flag", "active": false},
       {"key": "old_label", "active": false, "value_type": "string",
        "off_value": "Purchase"},
       {"key": "semver_flag", "active": true, "evaluation": "remote"}]}

* Stored rules are read through the same
  :func:`~backend.app.core.targeting_adapter.normalise_targeting_rules` the
  flag service evaluates, so the dashboard, native and legacy shapes reach an
  SDK in one form, and rules are listed in the order the server tries them
  (priority, then stored order).
* ``default_rule`` carries only its ``id`` and ``rollout_percentage``: the
  server returns it without evaluating its conditions.
* A flag is ``"evaluation": "remote"`` -- and ships no rules -- when it uses
  the legacy list shape, an operator outside :data:`LOCAL_OPERATORS`, or a
  condition's value outside that operator's portable domain (see
  :func:`condition_is_local`). An SDK asks the server about such a flag.
  Pattern conditions are always remote, because Python and JavaScript regular
  expressions are different dialects; this module classifies them by operator
  name and never compiles or runs a pattern.
* Inactive flags ship as ``{"key", "active": false}``: the server answers
  them ``enabled: false, reason: "inactive"`` whatever their rules say.
* A string, number or json flag (#1497) adds what it serves: a local entry
  ``value_type``, ``on_value`` (to the users it is on for) and ``off_value``
  (to everyone else); an inactive entry ``value_type`` and ``off_value``,
  the value every user gets while it is off. A remote entry carries no value
  (the SDK asks the server), and a boolean flag's entry no value field at
  all, so a deployment with no value flags serves exactly the bytes it served
  before. ``evaluation`` and the rule shapes are unchanged: a release that
  does not read values answers such a flag's ``enabled`` and ``reason``
  locally, as for any other flag.
* An active string, number or json flag with a split, or with a targeting rule
  that has a value of its own (#2012), is
  ``{"key", "active": true, "evaluation": "remote"}``: no release evaluates
  either itself, so every one asks the server, and neither the values nor the
  rules reach the document. Inactive and archived, it is the entry any other
  string, number or json flag is. What that costs, in every release:

  - turning such a flag off (or rolling it back to 0%) reaches a local client
    at its next refresh, as for any other flag, because an SDK reads the entry
    before it reads its cache. Every other change to it while it is on (the
    split's weights, the rollout percentage, a safety rollback to 1-99%, its
    rules) reaches a user the SDK has already cached only when that answer
    expires, up to 300 s by default, not at the next refresh;
  - while one is on, every local ``getAllFlags`` / ``get_all_flags`` call goes
    to the server, one request each and not cached, so a process that makes
    more than 100 of them a second from one address reaches the SDK rate limit
    (6000 a minute by default) and is answered 429.
* An active flag that requires another flag (#2014) is
  ``{"key", "active": true, "evaluation": "remote"}`` too, at the same cost:
  no release evaluates a prerequisite, so every one asks the server, which
  answers the flag with its prerequisites. Inactive and archived, it is the
  entry it would be without them. A deployment where no flag requires another
  serves exactly the bytes it served before.
* A flag whose stored values cannot be served (a type this release does not
  know, or a value, split or rule value outside the value rules, which only a
  direct database write or a release with wider limits leaves:
  :func:`~backend.app.core.flag_values.servable_values`, the evaluate route's
  own test) is ``{"key", "active": true, "evaluation": "remote"}`` whatever
  its status: the SDK asks the server, which answers it without a value. Its
  values never reach the document. The cost is when an inactive such flag
  (a kill switch) reaches a local client: every release answers a remote entry
  from its cache of the server's answer for the same user and flag, kept up to
  300 s by default, and ``getAllFlags`` always asks the server.
* An active flag whose stored rules cannot be read (they raise when read,
  which only a direct database write leaves: #1674) is the same remote entry,
  and the server answers it ``enabled: false``, ``reason: "error"``. The rest
  of the document is built as before. An SDK answers a bulk call locally only
  when every active flag is local, so while such a flag is active every local
  ``getAllFlags`` / ``get_all_flags`` call goes to the server.
* Nothing else about a flag is included: not its name, description, owner,
  tags, variants or workspace.
* ``version`` is the sha256 of the canonical JSON of everything else
  (:func:`canonical_json`); the route serves it as the ETag.
* ``bucketing`` names the server's flag bucketing function:
  ``int(md5(f"{user_id}:{flag_key}").hexdigest(), 16) % 100 < percentage``.
  An SDK that does not know the value, or the ``schema``, evaluates nothing
  locally.

``tests/sdk-contract/ruleset-vectors.json`` (generated from this module and
the server's own evaluator by ``backend/scripts/generate_ruleset_vectors.py``)
pins the operator list, the value domains and the answers the SDKs must give.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Collection, Dict, Iterable, List, Optional

from backend.app.core.flag_values import (
    BOOLEAN,
    flag_value_type,
    has_split_or_rule_value,
    is_portable_number,
    servable_values,
)
from backend.app.core.targeting_adapter import (
    normalise_targeting_rules,
    report_unreadable_rules,
)
from backend.app.models.feature_flag import FeatureFlag, FeatureFlagStatus
from backend.app.schemas.targeting_rule import (
    Condition,
    OperatorType,
    RuleGroup,
    TargetingRule,
)

#: The ruleset document's format. An SDK that does not know it evaluates
#: nothing locally.
RULESET_SCHEMA = 1

#: The server's flag bucketing function, by name (see the module docstring).
BUCKETING = "md5-mod100-v1"

#: Operators an SDK may evaluate itself (the engine's names). Every other
#: operator makes its flag ``evaluation: "remote"``.
LOCAL_OPERATORS = (
    "contains",
    "ends_with",
    "eq",
    "gt",
    "gte",
    "in",
    "is_not_null",
    "is_null",
    "lt",
    "lte",
    "neq",
    "not_contains",
    "not_in",
    "starts_with",
)

#: Code points either language treats as whitespace: Python's ``str.isspace``
#: set plus U+FEFF, which JavaScript's ``\s`` also matches. The server trims
#: strings for ``is_null``/``is_not_null`` and the two languages trim different
#: sets, so an SDK answers those operators on a string only when it contains
#: none of these; otherwise it asks the server. A fixed list, not either
#: language's own test, so both SDKs defer on exactly the same strings.
WHITESPACE_CODE_POINTS = (
    *range(0x0009, 0x000D + 1),
    *range(0x001C, 0x001F + 1),
    0x0020,
    0x0085,
    0x00A0,
    0x1680,
    *range(0x2000, 0x200A + 1),
    0x2028,
    0x2029,
    0x202F,
    0x205F,
    0x3000,
    0xFEFF,
)

STRING_OPERATORS = frozenset({"contains", "not_contains", "starts_with", "ends_with"})
EQUALITY_OPERATORS = frozenset({"eq", "neq"})
LIST_OPERATORS = frozenset({"in", "not_in"})
NUMERIC_OPERATORS = frozenset({"gt", "gte", "lt", "lte"})
PRESENCE_OPERATORS = frozenset({"is_null", "is_not_null"})

EVALUATION_LOCAL = "local"
EVALUATION_REMOTE = "remote"


# ---------------------------------------------------------------------------
# Value domains
# ---------------------------------------------------------------------------
#
# A portable number is ``backend.app.core.flag_values.is_portable_number``:
# not a bool, finite, and of magnitude at most ``MAX_SAFE_INTEGER`` (2**53 - 1,
# the largest integer both Python and JavaScript represent exactly). A number
# of greater magnitude on either side of a comparison is answered by the
# server. One definition, shared with the flag value rules and the vectors
# generator.


def condition_is_local(condition: Condition) -> bool:
    """Whether an SDK may evaluate *condition* itself.

    The operator must be in :data:`LOCAL_OPERATORS` and the rule value in its
    domain:

    * ``contains``/``not_contains``/``starts_with``/``ends_with``: a string;
    * ``eq``/``neq``: a string, or a portable number;
    * ``in``/``not_in``: a non-empty list whose items are all strings, or all
      portable numbers;
    * ``gt``/``gte``/``lt``/``lte``: a portable number;
    * ``is_null``/``is_not_null``: any (the value is not read).

    Anything else -- a bool, null, a list or object where a scalar is
    expected, a numeric string for a numeric operator, a mixed list -- is not.
    """
    operator = _operator_name(condition.operator)
    value = condition.value
    if operator not in LOCAL_OPERATORS:
        return False
    if operator in PRESENCE_OPERATORS:
        return True
    if operator in STRING_OPERATORS:
        return isinstance(value, str)
    if operator in EQUALITY_OPERATORS:
        return isinstance(value, str) or is_portable_number(value)
    if operator in NUMERIC_OPERATORS:
        return is_portable_number(value)
    if operator in LIST_OPERATORS:
        if not isinstance(value, list) or not value:
            return False
        return all(isinstance(item, str) for item in value) or all(
            is_portable_number(item) for item in value
        )
    return False  # pragma: no cover - every local operator is handled above


def _operator_name(operator: Any) -> str:
    return operator.value if isinstance(operator, OperatorType) else str(operator)


# ---------------------------------------------------------------------------
# Flag entries
# ---------------------------------------------------------------------------


def is_active(flag: FeatureFlag) -> bool:
    """The flag service's own test: the enum member or its raw value."""
    return flag.status in (FeatureFlagStatus.ACTIVE, FeatureFlagStatus.ACTIVE.value)


def value_fields(flag: FeatureFlag) -> Optional[Dict[str, Any]]:
    """The value fields of *flag*'s local entry, or ``None`` when it has none.

    ``{}`` for a boolean flag; ``{"value_type", "on_value", "off_value"}`` for
    a string, number or json flag; ``None`` when its stored values cannot be
    served (``servable_values``), which makes the flag a remote entry.
    """
    pair = servable_values(flag)
    if pair is None:
        return None
    value_type = flag_value_type(flag)
    if value_type == BOOLEAN:
        return {}
    return {"value_type": value_type, "on_value": pair[0], "off_value": pair[1]}


def build_flag_entry(
    flag: FeatureFlag, has_prerequisites: bool = False
) -> Dict[str, Any]:
    """The ruleset entry for one flag. *has_prerequisites*: the flag requires
    another flag (#2014)."""
    remote = {"key": flag.key, "active": True, "evaluation": EVALUATION_REMOTE}
    values = value_fields(flag)
    if values is None:
        return remote
    if not is_active(flag):
        inactive: Dict[str, Any] = {"key": flag.key, "active": False}
        if values:
            inactive["value_type"] = values["value_type"]
            inactive["off_value"] = values["off_value"]
        return inactive
    if has_prerequisites:
        # No release evaluates a prerequisite; a local entry would have it
        # answer the flag by its own rules alone.
        return remote
    if has_split_or_rule_value(flag):
        # No release evaluates either itself; a local entry would have it
        # serve the on value in place of the split's or the rule's.
        return remote

    stored = flag.targeting_rules
    if isinstance(stored, list) and stored:
        # The legacy list shape has its own semantics (raw context, strict
        # comparisons); the server keeps evaluating it.
        return remote

    rules: List[Dict[str, Any]] = []
    default_rule: Optional[Dict[str, Any]] = None
    native = None
    if stored:
        owner = f"flag:{flag.key}"
        # Around the pure read only (#1674): rules that raise make this one
        # flag remote, which the server answers false (reason "error").
        try:
            native = normalise_targeting_rules(stored, owner=owner)
        except Exception as exc:
            report_unreadable_rules(owner, exc)
            return remote
    if native is not None:
        for rule in sorted(native.rules, key=lambda r: r.priority):
            match = _group_entry(rule.rule)
            if match is None:
                return remote
            rules.append(
                {
                    "id": rule.id,
                    "rollout_percentage": int(rule.rollout_percentage),
                    "match": match,
                }
            )
        if native.default_rule is not None:
            default_rule = _default_rule_entry(native.default_rule)

    return {
        "key": flag.key,
        "active": True,
        "evaluation": EVALUATION_LOCAL,
        "rollout_percentage": int(flag.rollout_percentage or 0),
        "rules": rules,
        "default_rule": default_rule,
        **values,
    }


def _group_entry(group: RuleGroup) -> Optional[Dict[str, Any]]:
    """A rule group in ruleset form, or ``None`` when any part of it is remote."""
    conditions: List[Dict[str, Any]] = []
    for condition in group.conditions:
        if not condition_is_local(condition):
            return None
        conditions.append(
            {
                "attribute": condition.attribute,
                "operator": _operator_name(condition.operator),
                "value": None
                if _operator_name(condition.operator) in PRESENCE_OPERATORS
                else condition.value,
            }
        )
    groups: List[Dict[str, Any]] = []
    for child in group.groups or []:
        entry = _group_entry(child)
        if entry is None:
            return None
        groups.append(entry)
    return {
        "op": group.operator.value,
        "conditions": conditions,
        "groups": groups,
    }


def _default_rule_entry(rule: TargetingRule) -> Dict[str, Any]:
    return {"id": rule.id, "rollout_percentage": int(rule.rollout_percentage)}


# ---------------------------------------------------------------------------
# The document
# ---------------------------------------------------------------------------


def canonical_json(value: Any) -> str:
    """The one serialisation the version is computed over.

    Sorted keys, no whitespace, ASCII only (``\\uXXXX`` escapes), so the same
    content always hashes the same.
    """
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    )


def ruleset_version(content: Dict[str, Any]) -> str:
    """sha256 hex of the canonical JSON of *content* (without ``version``)."""
    return hashlib.sha256(canonical_json(content).encode("ascii")).hexdigest()


def build_ruleset(
    flags: Iterable[FeatureFlag], with_prerequisites: Collection[Any] = frozenset()
) -> Dict[str, Any]:
    """The whole ruleset document for *flags*, ``version`` included.
    *with_prerequisites*: the ids of the flags that require another flag."""
    entries = sorted(
        (build_flag_entry(flag, flag.id in with_prerequisites) for flag in flags),
        key=lambda e: e["key"],
    )
    content: Dict[str, Any] = {
        "schema": RULESET_SCHEMA,
        "bucketing": BUCKETING,
        "flags": entries,
    }
    return {**content, "version": ruleset_version(content)}
