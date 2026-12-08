"""
Generate ``tests/sdk-contract/ruleset-vectors.json``: the differential corpus
for SDK-local flag evaluation (#226).

Every answer in the file comes from the server. For each corpus flag the
generator builds the ruleset entry with
:mod:`backend.app.services.sdk_ruleset` (what ``GET /api/v1/sdk/ruleset``
serves), and for each case it runs the flag service's own
``FeatureFlagService.evaluate_flag_detailed`` -- the body of
``/feature-flags/evaluate/{key}`` -- on the same stored flag, user and
context. Nothing in the file is written by hand.

What the SDKs check against it (in their own jobs):

* the ``ruleset`` document loads, and ``local_operators`` equals the SDK's own
  operator list;
* for **every** case the SDK either defers to the server or gives exactly
  ``expected`` (``{enabled, reason}``);
* for every case marked ``must_local`` it answers locally, with exactly
  ``expected``; ``counts.must_local`` is the number of such cases, so an SDK
  that defers everything fails;
* a case of a string, number or json flag (#1497) also carries
  ``expected_value``: the value ``/feature-flags/evaluate/{key}`` answers in
  ``value``. It is a key of its own, beside ``expected``, so an SDK that does
  not read values compares ``expected`` exactly as before; one that does
  gives exactly that value, compared as JSON, whenever it answers locally.
  The corpus holds every such type as an active local flag, an active remote
  flag, an inactive flag and an archived flag;
* a flag with a split, or with a targeting rule that has a value of its own
  (#2012), is a remote entry while it is active: an SDK asks the server for
  every one of its cases, and ``expected_value`` is the split's value or the
  rule's. Its ``stored_flags`` line has the ``split``; no other flag's does;
* a flag that requires another flag (#2014) is a remote entry while it is
  active, and none of its cases is ``must_local``. Its ``stored_flags`` line
  has ``prerequisites``, each ``{"key", "is": "on"}`` or ``{"key", "value"}``;
  no other flag's does. The server answers it from every flag in the file.

``must_local`` is the domain rule of the local evaluator, applied on the
server side: the flag is ``evaluation: "local"`` (or inactive), ``user_id``
and every context key and string are well-formed Unicode, and every condition
of every rule the server tries -- in priority order, up to and including the
first that matches -- is in its operator's domain for this context:

* an absent attribute: always (false, except ``is_null``: true);
* an explicit null: always (``is_null`` true, ``neq`` true, everything else
  false);
* ``is_null``/``is_not_null``: any value, except a string containing one of
  ``whitespace_code_points``;
* string operators, and ``eq``/``neq``/``in``/``not_in`` against strings: a
  string;
* numeric operators, and ``eq``/``neq``/``in``/``not_in`` against numbers: a
  number that is not a bool and whose magnitude is at most
  ``max_safe_integer``.

A condition out of its domain defers the whole evaluation, even when a sibling
has already decided the group: the server evaluates every condition of a rule
it tries, and one it cannot evaluate turns the answer into ``reason: error``.

Usage (from the repository root, venv active):

    python -m backend.scripts.generate_ruleset_vectors          # rewrite the file
    python -m backend.scripts.generate_ruleset_vectors --check  # exit 1 on drift

``backend/tests/unit/services/test_sdk_ruleset_vectors.py`` runs the same
comparison as ``--check`` in every backend job (it needs no database and no
``.git``, so it also runs in ``scripts/core_build.sh``'s copy). A change to
the rules engine, the targeting adapter or the flag service that moves any
answer fails it until the file is regenerated -- and then the SDK jobs fail
until the SDKs agree.

``--schema 2`` writes (or, with ``--check``, compares)
``tests/sdk-contract/ruleset-vectors-2.json``: the same corpus plus flags only
schema 2 needs (a cycle, a chain of four links, 21 prerequisites, a missing
and a remote prerequisite, a boolean flag required by value, values that
``==`` and ``jsonb`` compare differently, prerequisites beside a split or a
rule's own value), with the schema 2 ruleset
(``GET /api/v1/sdk/ruleset?schema=2``) and every case answered by the server
as above. ``must_local`` there is the schema 2 procedure not deferring: the
entry is local; its prerequisites, in document order, are each evaluated by
the same procedure for the same user and context, stopping at the first one
unmet; then its rules, as above. ``ruleset-vectors.json`` is not changed by
it. ``backend/tests/unit/services/test_sdk_ruleset_vectors_2.py`` is its
drift test.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import os
import sys
import uuid
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]

if __name__ == "__main__":  # pragma: no cover - run as a script
    # The evaluator needs settings; generate under the test settings, as the
    # drift test does. (Imported by the test suite, this changes nothing.)
    os.environ.setdefault("APP_ENV", "test")
    os.environ.setdefault("TESTING", "true")
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))

from backend.app.core.flag_prerequisites import (
    ON,
    VALUE,
    PrerequisiteGraph,
    Requirement,
    requirement_met,
)
from backend.app.core.flag_values import (
    BOOLEAN,
    JSON,
    MAX_SAFE_INTEGER,
    NUMBER,
    STRING,
    VALUE_TYPES,
    is_portable_number,
    serve,
)
from backend.app.core.rules_engine import evaluate_rule
from backend.app.core.targeting_adapter import (
    expand_context,
    normalise_targeting_rules,
)
from backend.app.models import register_core_models
from backend.app.models.feature_flag import (
    FeatureFlag,
    FeatureFlagStatus,
)
from backend.app.schemas.targeting_rule import Condition, RuleGroup
from backend.app.services import feature_flag_service
from backend.app.services.feature_flag_service import (
    FeatureFlagService,
)
from backend.app.services.metrics_service import MetricsService
from backend.app.services.sdk_ruleset import (
    BUCKETING,
    EQUALITY_OPERATORS,
    LIST_OPERATORS,
    LOCAL_OPERATORS,
    NUMERIC_OPERATORS,
    PRESENCE_OPERATORS,
    RULESET_SCHEMA,
    RULESET_SCHEMA_2,
    SPLIT_BUCKETING,
    STRING_OPERATORS,
    WHITESPACE_CODE_POINTS,
    build_flag_entry,
    build_ruleset,
    canonical_json,
)
from backend.app.services.segment_membership import SegmentMemberships

VECTORS_PATH = REPO_ROOT / "tests" / "sdk-contract" / "ruleset-vectors.json"
VECTORS_2_PATH = REPO_ROOT / "tests" / "sdk-contract" / "ruleset-vectors-2.json"

#: A context that does not carry the attribute under test.
ABSENT = {"other": "x"}

#: The user every targeting case evaluates for (flag rollout 0, rule 100, so
#: the answer is the match).
USER = "user-1"

_WHITESPACE = frozenset(WHITESPACE_CODE_POINTS)

# ---------------------------------------------------------------------------
# Context batteries
# ---------------------------------------------------------------------------

STRINGS = [
    "",
    "x",
    "abc",
    "ab",
    "b",
    "xabcx",
    "ABC",
    "a b",
    "日本",
    "é",
    "\U0001f600",
    "true",
    "5",
    "10",
    " x ",
    "﻿abc",
]
NUMBERS = [
    0,
    1,
    5,
    5.0,
    5.5,
    10,
    -1,
    -0.0,
    0.1,
    MAX_SAFE_INTEGER,
    -MAX_SAFE_INTEGER,
    MAX_SAFE_INTEGER + 1,
    MAX_SAFE_INTEGER + 2,
    -(MAX_SAFE_INTEGER + 2),
    10**400,
    1e308,
]
NUMERIC_STRINGS = ["10", " 10 ", "1_0", "inf", "1e3", "٣", "0x10"]
OTHER_TYPES = [None, True, False, [], {}, ["x"], [5], {"k": 1}]
PRESENCE_VALUES = (
    [None, "", "x", " x ", "x y", "\t\n", 0, 0.0, False, True, [], {}, ["x"]]
    + [{"k": None}, 10**400]
    + [chr(code) for code in WHITESPACE_CODE_POINTS]
)
USERS = [f"user-{index}" for index in range(20)] + [
    "ユーザー",
    "user:with:colons",
    "\U0001f642",
    " spaced ",
    "a" * 300,
]


def _string_battery() -> List[Any]:
    return STRINGS + [None, True, 5, [], {"k": 1}, " "]


def _number_battery() -> List[Any]:
    return NUMBERS + [None, True, False, "10", "x", "5", [], [5]]


# ---------------------------------------------------------------------------
# The corpus
# ---------------------------------------------------------------------------


class Corpus:
    """Flags (as stored) and the cases evaluated against them."""

    def __init__(self) -> None:
        self.flags: Dict[str, Dict[str, Any]] = {}
        self.cases: List[Tuple[str, str, Optional[Dict[str, Any]]]] = []

    def flag(
        self,
        key: str,
        targeting_rules: Any,
        rollout_percentage: int = 0,
        status: str = "ACTIVE",
        values: Optional[Tuple[str, Any, Any]] = None,
        split: Optional[List[Dict[str, Any]]] = None,
        prerequisites: Optional[List[Dict[str, Any]]] = None,
    ) -> str:
        """A stored flag. *values* is ``(value_type, on_value, off_value)`` for
        a string, number or json flag; a boolean flag stores none, as its row
        does, and its line in the file is the one it had before #1497. A flag
        with no *split* names none, as its line did before #2012, and one with
        no *prerequisites* none, as before #2014."""
        assert key not in self.flags, key
        self.flags[key] = {
            "key": key,
            "status": status,
            "rollout_percentage": rollout_percentage,
            "targeting_rules": targeting_rules,
        }
        if values is not None:
            value_type, on_value, off_value = values
            assert value_type != BOOLEAN, key
            self.flags[key].update(
                value_type=value_type, on_value=on_value, off_value=off_value
            )
        if split is not None:
            assert values is not None, key
            self.flags[key]["split"] = split
        if prerequisites is not None:
            for entry in prerequisites:
                assert entry["key"] in self.flags, (key, entry)
            self.flags[key]["prerequisites"] = prerequisites
        return key

    def case(self, key: str, user_id: str, context: Optional[Dict[str, Any]]) -> None:
        self.cases.append((key, user_id, context))

    def values(self, key: str, attribute: str, values: List[Any]) -> None:
        """The attribute absent, then set to each value once (by JSON form)."""
        self.case(key, USER, ABSENT)
        seen = set()
        for value in values:
            form = json.dumps(value)
            if form not in seen:
                seen.add(form)
                self.case(key, USER, {attribute: value})


def dashboard(*conditions: Dict[str, Any], logical: str = "AND", rollout=None):
    rule: Dict[str, Any] = {
        "logical_operator": logical,
        "groups": [{"logical_operator": "AND", "conditions": list(conditions)}],
    }
    if rollout is not None:
        rule["rollout_percentage"] = rollout
    return rule


def cond(
    attribute: str, operator: str, value: Any = None, additional_value: Any = None
) -> Dict[str, Any]:
    out = {"attribute": attribute, "operator": operator, "value": value}
    if additional_value is not None:
        out["additional_value"] = additional_value
    return out


def native(*rules: Dict[str, Any], default_rule: Optional[Dict[str, Any]] = None):
    out: Dict[str, Any] = {"rules": list(rules)}
    if default_rule is not None:
        out["default_rule"] = default_rule
    return out


def nrule(rule_id: str, group: Dict[str, Any], rollout=100, priority=0):
    return {
        "id": rule_id,
        "rule": group,
        "rollout_percentage": rollout,
        "priority": priority,
    }


def group(op: str, *conditions: Dict[str, Any], groups=()) -> Dict[str, Any]:
    return {"operator": op, "conditions": list(conditions), "groups": list(groups)}


def build_corpus() -> Corpus:
    corpus = Corpus()
    _single_condition_flags(corpus)
    _presence_flags(corpus)
    _rule_value_domain_flags(corpus)
    _rollout_flags(corpus)
    _structure_flags(corpus)
    _context_shape_flags(corpus)
    _unicode_flags(corpus)
    _remote_flags(corpus)
    _segment_flags(corpus)
    _value_flags(corpus)
    _multi_way_flags(corpus)
    _prerequisite_flags(corpus)
    return corpus


def _single_condition_flags(corpus: Corpus) -> None:
    """Each local operator against each in-domain rule value type."""
    string_ops = {
        "contains": ["b", "ab", ""],
        "not_contains": ["b", ""],
        "starts_with": ["ab", "x"],
        "ends_with": ["bc", "x"],
    }
    for op, rule_values in string_ops.items():
        for index, rule_value in enumerate(rule_values):
            # Hyphens, not the operator's underscore: gitleaks' generic-api-key
            # rule read two of the underscore keys as credentials (#1497). A
            # false positive in this generated file is fixed here, never with a
            # line pin in .gitleaksignore, which would mask whatever the next
            # regeneration puts on that line. core_build.sh's secrets step
            # scans tests/sdk-contract with no ignore file to keep it so.
            key = corpus.flag(
                f"str-{op.replace('_', '-')}-{index}",
                dashboard(cond("a", op, rule_value)),
            )
            corpus.values(key, "a", _string_battery())

    for op, dashboard_op in (("eq", "equals"), ("neq", "not_equals")):
        for index, rule_value in enumerate(["abc", "", "5", "true", " x "]):
            key = corpus.flag(
                f"{op}-str-{index}", dashboard(cond("a", dashboard_op, rule_value))
            )
            corpus.values(key, "a", _string_battery())
        for index, rule_value in enumerate([5, 5.0, 5.5, 0, -1, MAX_SAFE_INTEGER]):
            key = corpus.flag(
                f"{op}-num-{index}", dashboard(cond("a", dashboard_op, rule_value))
            )
            corpus.values(key, "a", _number_battery())

    for op in ("in", "not_in"):
        for index, rule_value in enumerate([["abc", "x"], "abc, x", "5, 10"]):
            key = corpus.flag(f"{op}-str-{index}", dashboard(cond("a", op, rule_value)))
            corpus.values(key, "a", _string_battery())
        for index, rule_value in enumerate([[5, 10], [5.5, -1]]):
            key = corpus.flag(f"{op}-num-{index}", dashboard(cond("a", op, rule_value)))
            corpus.values(key, "a", _number_battery())

    numeric_ops = {
        "greater_than": "gt",
        "greater_than_or_equal": "gte",
        "less_than": "lt",
        "less_than_or_equal": "lte",
    }
    for dashboard_op, short in numeric_ops.items():
        # "10" and "1e3" are coerced to numbers by the dashboard adapter.
        for index, rule_value in enumerate([5, 5.5, 0, "10", "1e3"]):
            key = corpus.flag(
                f"{short}-{index}", dashboard(cond("a", dashboard_op, rule_value))
            )
            corpus.values(key, "a", _number_battery() + NUMERIC_STRINGS)


def _presence_flags(corpus: Corpus) -> None:
    for op in ("is_null", "is_not_null"):
        key = corpus.flag(f"presence-{op}", dashboard(cond("a", op)))
        corpus.values(key, "a", PRESENCE_VALUES)
        corpus.case(key, USER, None)
        corpus.case(key, USER, {})


def _rule_value_domain_flags(corpus: Corpus) -> None:
    """Rule values outside their operator's domain: the flag is remote."""
    remote_values = [
        ("rv-eq-true", group("and", cond("a", "eq", True))),
        ("rv-eq-false", group("and", cond("a", "eq", False))),
        ("rv-eq-null", group("and", cond("a", "eq", None))),
        ("rv-neq-null", group("and", cond("a", "neq", None))),
        ("rv-eq-list", group("and", cond("a", "eq", ["x"]))),
        ("rv-eq-object", group("and", cond("a", "eq", {"k": 1}))),
        ("rv-eq-unsafe", group("and", cond("a", "eq", MAX_SAFE_INTEGER + 1))),
        ("rv-eq-huge", group("and", cond("a", "eq", 10**400))),
        ("rv-contains-int", group("and", cond("a", "contains", 5))),
        ("rv-contains-float", group("and", cond("a", "contains", 5.0))),
        ("rv-contains-bool", group("and", cond("a", "contains", True))),
        ("rv-contains-null", group("and", cond("a", "contains", None))),
        ("rv-starts-list", group("and", cond("a", "starts_with", ["x"]))),
        ("rv-gt-string", group("and", cond("a", "gt", "10"))),
        ("rv-gt-underscore", group("and", cond("a", "gt", "1_0"))),
        ("rv-gt-bool", group("and", cond("a", "gt", True))),
        ("rv-gt-unsafe", group("and", cond("a", "gt", -(MAX_SAFE_INTEGER + 2)))),
        ("rv-in-mixed", group("and", cond("a", "in", ["x", 5]))),
        ("rv-in-bool", group("and", cond("a", "in", [True]))),
        ("rv-in-null", group("and", cond("a", "in", [None]))),
        ("rv-in-empty", group("and", cond("a", "in", []))),
        ("rv-in-unsafe", group("and", cond("a", "in", [5, MAX_SAFE_INTEGER + 2]))),
        ("rv-not-in-nested", group("and", cond("a", "not_in", [["x"]]))),
    ]
    for key, rule_group in remote_values:
        corpus.flag(key, native(nrule("r1", rule_group)))
        corpus.values(key, "a", ["x", 10, True, None])


def _rollout_flags(corpus: Corpus) -> None:
    for percentage in (0, 1, 25, 50, 99, 100):
        key = corpus.flag(f"rollout-{percentage}", {}, rollout_percentage=percentage)
        for user in USERS:
            corpus.case(key, user, None)
    key = corpus.flag("drapeau-été", None, rollout_percentage=50)
    for user in USERS[:10]:
        corpus.case(key, user, {"country": "FR"})
    # A rule's own rollout, beside the flag's.
    key = corpus.flag(
        "rule-rollout",
        dashboard(cond("user.plan", "equals", "pro"), rollout=30),
        rollout_percentage=70,
    )
    for user in USERS[:12]:
        corpus.case(key, user, {"plan": "pro"})
        corpus.case(key, user, {"plan": "free"})


def _structure_flags(corpus: Corpus) -> None:
    targeted = dashboard(cond("country", "equals", "US"))
    for status in ("INACTIVE", "ARCHIVED"):
        key = corpus.flag(f"status-{status.lower()}", targeted, 100, status=status)
        corpus.case(key, USER, {"country": "US"})
        corpus.case(key, USER, None)
        corpus.case(key, "user-\ud800", {"country": "US"})

    key = corpus.flag(
        "priority",
        native(
            nrule("late", group("and", cond("plan", "eq", "pro")), 100, priority=5),
            nrule("early", group("and", cond("country", "eq", "US")), 0, priority=1),
        ),
        rollout_percentage=100,
    )
    for context in ({"plan": "pro", "country": "US"}, {"plan": "pro"}, {}):
        corpus.case(key, USER, context)

    key = corpus.flag(
        "priority-tie",
        native(
            nrule("first", group("and", cond("plan", "eq", "pro")), 0),
            nrule("second", group("and", cond("plan", "eq", "pro")), 100),
        ),
        rollout_percentage=100,
    )
    corpus.case(key, USER, {"plan": "pro"})
    corpus.case(key, USER, {"plan": "free"})

    # default_rule: returned without evaluating its conditions, so a remote
    # operator there does not make the flag remote.
    key = corpus.flag(
        "default-rule",
        native(
            nrule("pro", group("and", cond("plan", "eq", "pro"))),
            default_rule=nrule(
                "fallback",
                group("and", cond("v", "semantic_version", "1.0.0", "gte")),
                40,
            ),
        ),
    )
    for user in USERS[:12]:
        corpus.case(key, user, {"plan": "free"})
    corpus.case(key, USER, {"plan": "pro"})
    key = corpus.flag(
        "default-only",
        native(default_rule=nrule("everyone", group("and"), 60)),
    )
    for user in USERS[:10]:
        corpus.case(key, user, None)

    groups = {
        "group-not-one": group("not", cond("country", "eq", "US")),
        "group-not-many": group(
            "not", cond("country", "eq", "US"), cond("plan", "eq", "pro")
        ),
        "group-or": group("or", cond("country", "eq", "US"), cond("plan", "eq", "pro")),
        "group-nested": group(
            "and",
            groups=[
                group("or", cond("country", "eq", "US"), cond("country", "eq", "CA")),
                group("not", cond("plan", "eq", "free")),
            ],
        ),
        "group-empty": group("and"),
    }
    contexts = [
        {},
        {"country": "US"},
        {"country": "CA", "plan": "pro"},
        {"country": "US", "plan": "free"},
        {"country": "DE", "plan": "pro"},
        {"country": "US", "plan": "pro"},
    ]
    for key, rule_group in groups.items():
        corpus.flag(key, native(nrule("r", rule_group)))
        for context in contexts:
            corpus.case(key, USER, context)

    # No short-circuit: a condition the SDK cannot evaluate defers the whole
    # evaluation even when a sibling decided the group; the server answers
    # these with reason "error".
    huge = 10**400
    key = corpus.flag(
        "no-short-circuit-and",
        native(nrule("r", group("and", cond("b", "eq", "no"), cond("a", "gt", 5)))),
    )
    for context in (
        {"b": "yes", "a": huge},
        {"b": "yes", "a": 10},
        {"b": "no", "a": 10},
    ):
        corpus.case(key, USER, context)
    key = corpus.flag(
        "no-short-circuit-or",
        native(nrule("r", group("or", cond("b", "eq", "yes"), cond("a", "gt", 5)))),
    )
    for context in ({"b": "yes", "a": huge}, {"b": "yes", "a": 1}, {"b": "no", "a": 1}):
        corpus.case(key, USER, context)
    # ...but a rule after the first match is never evaluated.
    key = corpus.flag(
        "later-rule-not-evaluated",
        native(
            nrule("first", group("and", cond("b", "eq", "yes")), priority=0),
            nrule("second", group("and", cond("a", "gt", 5)), priority=1),
        ),
    )
    for context in (
        {"b": "yes", "a": huge},
        {"b": "no", "a": huge},
        {"b": "no", "a": 9},
    ):
        corpus.case(key, USER, context)

    # Rules the adapter cannot convert: the server falls back to the rollout.
    for key, rules in (
        ("unconvertible-operator", dashboard(cond("a", "no_such_operator", "x"))),
        ("unconvertible-attribute", dashboard(cond("bad attr!", "equals", "x"))),
        ("unconvertible-number", dashboard(cond("a", "greater_than", "1_0"))),
        ("empty-object", {}),
        ("empty-list", []),
        ("no-rules", None),
    ):
        corpus.flag(key, rules, rollout_percentage=50)
        for user in USERS[:6]:
            corpus.case(key, user, {"a": "x"})


def _context_shape_flags(corpus: Corpus) -> None:
    """expand_context: aliases, nesting, first-writer-wins, prototype names."""
    shapes = [
        ("alias-user", "user.country", "US", [{"country": "US"}, {"country": "DE"}]),
        (
            "alias-device",
            "device.os",
            "ios",
            [{"os": "ios"}, {"device": {"os": "ios"}}],
        ),
        (
            "alias-reverse",
            "plan",
            "pro",
            [{"user": {"plan": "pro"}}, {"user.plan": "pro"}],
        ),
        (
            "alias-explicit-wins",
            "user.country",
            "DE",
            [{"country": "US", "user": {"country": "DE"}}, {"country": "DE"}],
        ),
        (
            "nested",
            "app.version",
            "3.2.1",
            [{"app": {"version": "3.2.1"}}, {"app": "x"}],
        ),
        ("deep", "a.b.c", "x", [{"a": {"b": {"c": "x"}}}, {"a": {"b": "x"}}]),
        (
            "first-writer",
            "a.b",
            "first",
            [{"a.b": "first", "a": {"b": "second"}}, {"a": {"b": "first"}, "a.b": "x"}],
        ),
        ("no-deep-reverse", "tier", "x", [{"user": {"plan": {"tier": "x"}}}]),
        ("proto-constructor", "constructor", "x", [{}, {"constructor": "x"}]),
        ("proto-dunder", "__proto__", "x", [{}, {"__proto__": "x"}]),
        ("proto-tostring", "toString", "x", [{}, {"toString": "y"}]),
    ]
    for key, attribute, value, contexts in shapes:
        corpus.flag(key, dashboard(cond(attribute, "equals", value)))
        for context in contexts:
            corpus.case(key, USER, context)
    for attribute in ("constructor", "__proto__", "hasOwnProperty", "valueOf"):
        key = corpus.flag(
            f"proto-is-null-{attribute}", dashboard(cond(attribute, "is_null"))
        )
        corpus.case(key, USER, {})
        corpus.case(key, USER, {attribute: "x"})


def _unicode_flags(corpus: Corpus) -> None:
    """Ill-formed Unicode anywhere defers; well-formed non-ASCII is local."""
    key = corpus.flag(
        "unicode", dashboard(cond("name", "starts_with", "é")), rollout_percentage=50
    )
    for context in (
        {"name": "été"},
        {"name": "\U0001f600é"},
        {"name": "\ud800"},
        {"name": "é\udc00"},
        {"name": "été", "\ud800": "x"},
        {"name": "été", "list": ["\udfff"]},
        {"name": "été", "nested": {"k": "\ud83d"}},
    ):
        corpus.case(key, USER, context)
    for user in ("user-\ud800", "\udc00", "ok-\U0001f600"):
        corpus.case(key, user, {"name": "été"})
        corpus.case("rollout-50", user, None)


def _remote_flags(corpus: Corpus) -> None:
    """Operators the SDKs never evaluate, and the legacy list shape."""
    remote = [
        ("op-semver", dashboard(cond("v", "semver_gte", "1.2"))),
        ("op-regex", dashboard(cond("email", "regex", "^ab"))),
        ("op-array-contains", dashboard(cond("tags", "array_contains", ["a"]))),
        ("op-array-intersects", dashboard(cond("tags", "array_intersects", ["a"]))),
        ("op-geo", dashboard(cond("loc", "geo_within_radius", "40.7,-74.0,10"))),
        (
            "op-time-window",
            dashboard(cond("t", "time_window", {"start": "09:00", "end": "17:00"})),
        ),
        (
            "op-before",
            native(nrule("r", group("and", cond("d", "before", "2030-01-01")))),
        ),
        (
            "op-after",
            native(nrule("r", group("and", cond("d", "after", "2020-01-01")))),
        ),
        (
            "op-array-length",
            native(nrule("r", group("and", cond("tags", "array_length", 2)))),
        ),
        (
            "op-array-length-gt",
            native(nrule("r", group("and", cond("tags", "array_length", 2, "gt")))),
        ),
        (
            "op-array-length-between",
            native(
                nrule(
                    "r",
                    group(
                        "and",
                        cond("tags", "array_length", {"min": 1, "max": 2}, "between"),
                    ),
                )
            ),
        ),
        (
            "op-json-path",
            native(nrule("r", group("and", cond("doc", "json_path", "$.a")))),
        ),
        (
            "op-percentage-bucket",
            native(nrule("r", group("and", cond("uid", "percentage_bucket", 50)))),
        ),
        (
            "remote-in-later-rule",
            native(
                nrule("first", group("and", cond("plan", "eq", "pro"))),
                nrule(
                    "second",
                    group("and", cond("v", "semantic_version", "1.0.0", "gte")),
                ),
            ),
        ),
        ("legacy-user-ids", [{"type": "user_id", "user_ids": ["user-1"]}]),
        (
            "legacy-context",
            [{"type": "context", "conditions": [cond("plan", "eq", "pro")]}],
        ),
    ]
    for key, rules in remote:
        corpus.flag(key, rules, rollout_percentage=30)
        # Only contexts whose server answer does not depend on the clock or
        # the time zone: the attribute is absent.
        corpus.case(key, USER, None)
        corpus.case(key, "user-7", {"plan": "pro"})
    corpus.case("op-semver", USER, {"v": "1.2.99999999999999999999"})
    corpus.case("op-regex", USER, {"email": "abc"})
    corpus.case("op-array-contains", USER, {"tags": ["a", "b"]})
    # array_length with the attribute sent: the length of text too, and each
    # comparison, matched and not (#1159).
    corpus.case("op-array-length", USER, {"tags": "ab"})
    corpus.case("op-array-length", USER, {"tags": ["a", "b", "c"]})
    corpus.case("op-array-length-gt", USER, {"tags": ["a", "b", "c"]})
    corpus.case("op-array-length-gt", USER, {"tags": ["a", "b"]})
    corpus.case("op-array-length-between", USER, {"tags": ["a", "b"]})
    corpus.case("op-array-length-between", USER, {"tags": ["a", "b", "c"]})


#: The segment the segment flags name, and who is a member of it. Membership
#: lives on the server (#440), so the generator answers it from this table
#: through :func:`stub_memberships`, never from a database.
VECTOR_SEGMENT = "5e9a1c00-0000-4000-8000-000000000440"
VECTOR_SEGMENT_MEMBERS = {VECTOR_SEGMENT: frozenset({USER})}
#: A segment id the table does not know: membership is unavailable.
VECTOR_UNKNOWN_SEGMENT = "5e9a1c00-0000-4000-8000-00000000dead"


def _segment_flags(corpus: Corpus) -> None:
    """Flags that use a segment: always remote, the SDKs ask the server."""
    flags = [
        ("segment-in", dashboard(cond("segment", "in_segment", VECTOR_SEGMENT))),
        (
            "segment-not-in",
            dashboard(cond("segment", "not_in_segment", VECTOR_SEGMENT)),
        ),
        (
            "segment-unknown",
            dashboard(cond("segment", "in_segment", VECTOR_UNKNOWN_SEGMENT)),
        ),
    ]
    for key, rules in flags:
        corpus.flag(key, rules)
        # USER is a member; user-7 is not, whatever its context says.
        corpus.case(key, USER, None)
        corpus.case(key, "user-7", None)
        corpus.case(key, "user-7", {"$segments": [VECTOR_SEGMENT]})


def stub_memberships(db, user_id, context, segment_ids) -> SegmentMemberships:
    """The resolver's answer from :data:`VECTOR_SEGMENT_MEMBERS`.

    Stands in for ``resolve_segment_memberships`` explicitly: the generator
    has no database, and must not rely on what a resolver given none does.
    """
    asked = frozenset(segment_ids)
    known = asked & frozenset(VECTOR_SEGMENT_MEMBERS)
    return SegmentMemberships(
        members=frozenset(s for s in known if user_id in VECTOR_SEGMENT_MEMBERS[s]),
        evaluated=asked,
        unavailable=asked - known,
    )


#: The two values of each value type the corpus serves (#1497): plain words
#: and small numbers, so nothing in the file reads as a credential to the
#: leak scan (PE-8). An integer and a fraction; an object and an array.
VALUE_PAIRS: Dict[str, Tuple[Any, Any]] = {
    STRING: ("on-copy", "off-copy"),
    NUMBER: (10, 2.5),
    JSON: ({"color": "blue"}, ["fallback"]),
}

#: How a value flag reaches an SDK, each with its own flag per value type.
VALUE_CLASSES = ("local", "remote", "inactive", "archived")


def value_flag_key(value_type: str, value_class: str) -> str:
    return f"value-{value_type}-{value_class}"


def _value_flags(corpus: Corpus) -> None:
    """Every value type but boolean, as each class of ruleset entry.

    * ``local``: a rule (``plan`` equals ``pro``, 100%) and a 50% rollout, so
      one flag serves its on value by the rule and by the rollout and its off
      value outside the rollout; a ``plan`` that is not a string is outside
      the local domain, and the SDK asks the server.
    * ``remote``: a semantic-version rule, which only the server evaluates.
    * ``inactive`` and ``archived``: the off value for everyone.
    """
    local_rules = dashboard(cond("plan", "equals", "pro"))
    remote_rules = dashboard(cond("v", "semver_gte", "1.2"))
    for value_type in VALUE_TYPES:
        if value_type == BOOLEAN:
            continue
        values = (value_type, *VALUE_PAIRS[value_type])
        key = corpus.flag(
            value_flag_key(value_type, "local"),
            local_rules,
            rollout_percentage=50,
            values=values,
        )
        corpus.case(key, USER, {"plan": "pro"})
        for user in USERS[:8]:
            corpus.case(key, user, {"plan": "free"})
        corpus.case(key, USER, {"plan": 5})
        key = corpus.flag(
            value_flag_key(value_type, "remote"),
            remote_rules,
            rollout_percentage=30,
            values=values,
        )
        corpus.case(key, USER, {"v": "1.3.0"})
        corpus.case(key, USER, None)
        corpus.case(key, "user-7", None)
        for status in ("INACTIVE", "ARCHIVED"):
            key = corpus.flag(
                value_flag_key(value_type, status.lower()),
                local_rules,
                rollout_percentage=100,
                status=status,
                values=values,
            )
            corpus.case(key, USER, {"plan": "pro"})
            corpus.case(key, USER, None)


#: The split of each value type the corpus serves (#2012): three values that
#: are neither the type's on value nor its off value, so what a case expects
#: says where it came from.
SPLITS: Dict[str, List[Dict[str, Any]]] = {
    STRING: [
        {"value": "red", "weight": 34},
        {"value": "green", "weight": 33},
        {"value": "blue", "weight": 33},
    ],
    NUMBER: [
        {"value": 1, "weight": 34},
        {"value": 20, "weight": 33},
        {"value": 30.5, "weight": 33},
    ],
    JSON: [
        {"value": {"color": "red"}, "weight": 34},
        {"value": {"color": "green", "size": 2}, "weight": 33},
        {"value": ["plain"], "weight": 33},
    ],
}
#: A split whose middle value has no weight: it takes no bucket.
SPLIT_WITH_A_ZERO: List[Dict[str, Any]] = [
    {"value": "red", "weight": 50},
    {"value": "green", "weight": 0},
    {"value": "blue", "weight": 50},
]


def _multi_way_flags(corpus: Corpus) -> None:
    """Flags with a split, and flags with a rule's own value (#2012).

    Active, each is a remote entry: an SDK asks the server, so every case
    carries the server's value and none is ``must_local``. Inactive and
    archived, the split's flag is the entry of any other string flag.
    """
    pro = cond("plan", "equals", "pro")
    users = [f"user-{index}" for index in range(12)]

    def split_flag(key: str, value_type: str = STRING, rules=None, **fields) -> str:
        fields.setdefault("split", SPLITS[value_type])
        values = (value_type, *VALUE_PAIRS[value_type])
        return corpus.flag(key, rules, values=values, **fields)

    # On for everyone: the split decides, for the odd ids too.
    key = split_flag("split-string", rollout_percentage=100)
    for user in [*USERS, "user-123"]:
        corpus.case(key, user, None)
    # On for some: every value still reaches some of them.
    key = split_flag("split-string-30", rollout_percentage=30)
    for index in range(40):
        corpus.case(key, f"user-{index}", None)
    for status in ("INACTIVE", "ARCHIVED"):
        key = split_flag(
            f"split-string-{status.lower()}", rollout_percentage=100, status=status
        )
        corpus.case(key, USER, {"plan": "pro"})
        corpus.case(key, USER, None)
    # A rule without a value: the users it matches get the split's.
    key = split_flag("split-rule", rules=dashboard(pro))
    for user in users:
        corpus.case(key, user, {"plan": "pro"})
    corpus.case(key, USER, {"plan": "free"})
    key = split_flag(
        "split-zero-weight", split=SPLIT_WITH_A_ZERO, rollout_percentage=100
    )
    for user in users:
        corpus.case(key, user, None)
    for value_type in (NUMBER, JSON):
        key = split_flag(f"split-{value_type}", value_type, rollout_percentage=100)
        for user in users:
            corpus.case(key, user, None)

    # A rule's own value, and no split: the rollout serves the two values.
    key = corpus.flag(
        "rule-value",
        {**dashboard(pro), "value": "pro-copy"},
        rollout_percentage=50,
        values=(STRING, *VALUE_PAIRS[STRING]),
    )
    for user in users[:2]:
        corpus.case(key, user, {"plan": "pro"})
    for user in users:
        corpus.case(key, user, {"plan": "free"})
    # A rule's own value wins over the split; a rule without one, and the
    # rollout, serve the split's.
    key = split_flag(
        "rule-value-split",
        NUMBER,
        native(
            {**nrule("pro", group("and", cond("plan", "eq", "pro"))), "value": 99},
            nrule("team", group("and", cond("plan", "eq", "team"))),
        ),
        rollout_percentage=100,
    )
    for plan in ("pro", "team", "free"):
        for user in users[:6]:
            corpus.case(key, user, {"plan": plan})
    # A rule at 50% serves its own value to the users inside, and the off value
    # to those it matched outside; the default rule has a value of its own.
    key = corpus.flag(
        "rule-value-half",
        native(
            {
                **nrule("half", group("and", cond("plan", "eq", "pro")), rollout=50),
                "value": {"tier": "pro"},
            },
            default_rule={
                **nrule("everyone", group("and", cond("plan", "eq", "pro"))),
                "value": ["everyone"],
            },
        ),
        values=(JSON, *VALUE_PAIRS[JSON]),
    )
    for user in users:
        corpus.case(key, user, {"plan": "pro"})
    corpus.case(key, USER, {"plan": "free"})


def requires_on(key: str) -> Dict[str, Any]:
    return {"key": key, "is": "on"}


def requires_value(key: str, value: Any) -> Dict[str, Any]:
    return {"key": key, "value": value}


def _prerequisite_flags(corpus: Corpus) -> None:
    """Flags that require another flag (#2014).

    Active, each is a remote entry: no release evaluates a prerequisite, so an
    SDK asks the server about every case, and none is ``must_local``. The
    flags they require are flags above, whose lines, entries and cases do not
    change, or flags of this group. A requirement is met when the flag it
    names is on for the user (``is: "on"``), or on and serving the value
    (``value``): its off value never meets one. Each user here is one of the
    flag it requires' own cases, so each answer can be read off the file.
    """
    users = USERS[:20]
    pro, free = {"plan": "pro"}, {"plan": "free"}

    def flag(key: str, prerequisites, rules=None, rollout=100, **fields) -> str:
        return corpus.flag(
            key,
            rules,
            rollout_percentage=rollout,
            prerequisites=prerequisites,
            **fields,
        )

    # "on": on for exactly the users the flag it requires is on for.
    key = flag("prereq-on", [requires_on("rollout-50")])
    for user in users:
        corpus.case(key, user, None)
    # Active at 0%, or inactive: off for everyone.
    key = flag("prereq-on-zero", [requires_on("rollout-0")])
    for user in users[:5]:
        corpus.case(key, user, None)
    key = flag("prereq-on-inactive", [requires_on("value-string-inactive")])
    corpus.case(key, USER, pro)
    corpus.case(key, USER, None)
    # Every requirement must be met.
    key = flag("prereq-two", [requires_on("rollout-50"), requires_on("rollout-25")])
    for user in users:
        corpus.case(key, user, None)

    # A value: on for exactly the users the flag it requires serves it to.
    key = flag("prereq-value-split", [requires_value("split-string", "blue")])
    for user in users:
        corpus.case(key, user, None)
    # Compared as JSON: 20.0 is 20.
    key = flag("prereq-value-number", [requires_value("split-number", 20.0)])
    for user in users[:12]:
        corpus.case(key, user, None)
    # The context reaches the flag it requires: its rule or its rollout.
    key = flag("prereq-value-rule", [requires_value("value-string-local", "on-copy")])
    corpus.case(key, USER, pro)
    for user in users[:8]:
        corpus.case(key, user, free)
    # Its off value never meets a requirement: not while it is inactive,
    # archived, or on and leaving the user out.
    for required in ("inactive", "archived"):
        key = flag(
            f"prereq-off-value-{required}",
            [requires_value(value_flag_key(STRING, required), "off-copy")],
        )
        corpus.case(key, USER, pro)
        corpus.case(key, USER, None)
    key = flag(
        "prereq-off-value-rollout",
        [requires_value(value_flag_key(STRING, "local"), "off-copy")],
    )
    corpus.case(key, USER, pro)
    for user in users[:8]:
        corpus.case(key, user, free)

    # Prerequisites come before the rules: met, the rule decides.
    key = flag(
        "prereq-rules",
        [requires_on(value_flag_key(STRING, "local"))],
        rules=dashboard(cond("plan", "equals", "pro")),
        rollout=0,
    )
    corpus.case(key, USER, pro)
    for user in users[:8]:
        corpus.case(key, user, free)
    # Unmet, a string flag serves its off value.
    key = flag(
        "prereq-string",
        [requires_on("rollout-50")],
        values=(STRING, *VALUE_PAIRS[STRING]),
    )
    for user in users[:10]:
        corpus.case(key, user, None)

    # Three links, the most a chain may have, and a flag reached twice.
    chain_c = flag("prereq-chain-c", [requires_on("rollout-50")])
    chain_b = flag("prereq-chain-b", [requires_on(chain_c)])
    chain_a = flag("prereq-chain-a", [requires_on(chain_b)])
    for key in (chain_c, chain_b, chain_a):
        for user in users[:10]:
            corpus.case(key, user, None)
    key = flag("prereq-diamond", [requires_on(chain_c), requires_on("prereq-on")])
    for user in users[:10]:
        corpus.case(key, user, None)


# ---------------------------------------------------------------------------
# Schema 2 only (``--schema 2``): flags ruleset-vectors.json does not hold
# ---------------------------------------------------------------------------

#: A key no flag of the corpus has: the flag requiring it requires a flag the
#: server cannot find (only a race between two reads leaves one).
MISSING_KEY = "s2-gone"


def build_corpus_2() -> Corpus:
    """The corpus of ``ruleset-vectors-2.json``: :func:`build_corpus`'s, then
    :func:`_schema_2_flags`. ``ruleset-vectors.json`` never holds the latter."""
    corpus = build_corpus()
    _schema_2_flags(corpus)
    return corpus


def _schema_2_flags(corpus: Corpus) -> None:
    """What schema 2 lists as remote, and the shapes it lists as local that
    the corpus above does not hold. Most of these graphs only a direct
    database write can leave."""
    users = USERS[:20]
    pro, free = {"plan": "pro"}, {"plan": "free"}

    def each_user(key: str, count: int = 10, context=None) -> None:
        for user in users[:count]:
            corpus.case(key, user, context)

    # A cycle of two flags (a flag never requires itself), and a flag that
    # requires one of them: the server answers each "error".
    cycle_a = corpus.flag("s2-cycle-a", None, rollout_percentage=100)
    cycle_b = corpus.flag(
        "s2-cycle-b", None, rollout_percentage=100, prerequisites=[requires_on(cycle_a)]
    )
    corpus.flags[cycle_a]["prerequisites"] = [requires_on(cycle_b)]
    below = corpus.flag(
        "s2-requires-cycle",
        None,
        rollout_percentage=100,
        prerequisites=[requires_on(cycle_a)],
    )
    for key in (cycle_a, cycle_b, below):
        each_user(key, 4)

    # Four links: one more than a chain may have. Its last three are local.
    depth_d = corpus.flag(
        "s2-depth-d",
        None,
        rollout_percentage=100,
        prerequisites=[requires_on("rollout-50")],
    )
    depth_c = corpus.flag(
        "s2-depth-c", None, rollout_percentage=100, prerequisites=[requires_on(depth_d)]
    )
    depth_b = corpus.flag(
        "s2-depth-b", None, rollout_percentage=100, prerequisites=[requires_on(depth_c)]
    )
    depth_a = corpus.flag(
        "s2-depth-a", None, rollout_percentage=100, prerequisites=[requires_on(depth_b)]
    )
    for key in (depth_a, depth_b, depth_c, depth_d):
        each_user(key)

    # 21 flags required directly: one more than a flag may reach. 20 is local.
    leaves = [
        corpus.flag(f"s2-leaf-{index:02d}", None, rollout_percentage=100)
        for index in range(1, 22)
    ]
    corpus.case(leaves[0], USER, None)
    for count in (20, 21):
        key = corpus.flag(
            f"s2-reach-{count}",
            None,
            rollout_percentage=100,
            prerequisites=[requires_on(leaf) for leaf in leaves[:count]],
        )
        each_user(key, 4)

    # A boolean flag required by value: the server's alone.
    key = corpus.flag(
        "s2-bool-by-value",
        None,
        rollout_percentage=100,
        prerequisites=[requires_value("rollout-50", True)],
    )
    each_user(key)

    # A flag that is not there: off, so never met.
    key = corpus.flag("s2-missing", None, rollout_percentage=100)
    corpus.flags[key]["prerequisites"] = [requires_on(MISSING_KEY)]
    each_user(key, 4)

    # A remote flag required: its dependent is remote, and so is the flag
    # that requires the dependent.
    remote = corpus.flag(
        "s2-requires-regex",
        None,
        rollout_percentage=100,
        prerequisites=[requires_on("op-regex")],
    )
    corpus.case(remote, USER, {"email": "abc"})
    corpus.case(remote, USER, {"email": "xyz"})
    key = corpus.flag(
        "s2-requires-remote-chain",
        None,
        rollout_percentage=100,
        prerequisites=[requires_on(remote)],
    )
    corpus.case(key, USER, {"email": "abc"})

    # A string flag that serves the text "on" to the users it is on for, and
    # "other" to the ones its rule matches: "is on" and the value "on" are
    # two requirements, met for different users.
    serves_on = corpus.flag(
        "s2-serves-on",
        {**dashboard(cond("plan", "equals", "pro")), "value": "other"},
        rollout_percentage=50,
        values=(STRING, "on", "off"),
    )
    on_by_value = corpus.flag(
        "s2-value-on",
        None,
        rollout_percentage=100,
        prerequisites=[requires_value(serves_on, "on")],
    )
    on_by_state = corpus.flag(
        "s2-is-on", None, rollout_percentage=100, prerequisites=[requires_on(serves_on)]
    )
    for key in (serves_on, on_by_value, on_by_state):
        each_user(key, 10, free)
        each_user(key, 3, pro)

    # Values Python's == holds equal and jsonb does not: [true] is not [1],
    # while [1.0] is [1].
    json_one = corpus.flag(
        "s2-json-one", None, rollout_percentage=100, values=(JSON, [1], ["no"])
    )
    each_user(json_one, 3)
    for key, value in (("s2-requires-true", [True]), ("s2-requires-one", [1.0])):
        key = corpus.flag(
            key,
            None,
            rollout_percentage=100,
            prerequisites=[requires_value(json_one, value)],
        )
        each_user(key, 6)

    # A split on for 40% of the users, with 0 among its values and its
    # weights stored as fractions: every value still reaches some of them.
    key = corpus.flag(
        "s2-split-number-40",
        None,
        rollout_percentage=40,
        values=(NUMBER, 10, 2.5),
        split=[
            {"value": 0, "weight": 40.0},
            {"value": 7, "weight": 30.0},
            {"value": -3.5, "weight": 30.0},
        ],
    )
    for index in range(40):
        corpus.case(key, f"user-{index}", None)

    # Prerequisites beside a split, and beside rules' own values: 0, "", []
    # and {} are values like any other.
    key = corpus.flag(
        "s2-prereq-split",
        None,
        rollout_percentage=100,
        values=(STRING, *VALUE_PAIRS[STRING]),
        split=SPLITS[STRING],
        prerequisites=[requires_on("rollout-50")],
    )
    each_user(key, 20)
    key = corpus.flag(
        "s2-prereq-json-rule",
        native(
            {**nrule("pro", group("and", cond("plan", "eq", "pro"))), "value": []},
            default_rule={**nrule("rest", group("and"), 60), "value": {}},
        ),
        values=(JSON, *VALUE_PAIRS[JSON]),
        prerequisites=[requires_on("rollout-50")],
    )
    each_user(key, 12, free)
    each_user(key, 6, pro)
    key = corpus.flag(
        "s2-number-rule-zero",
        {**dashboard(cond("plan", "equals", "pro")), "value": 0},
        rollout_percentage=50,
        values=(NUMBER, *VALUE_PAIRS[NUMBER]),
    )
    each_user(key, 4, pro)
    each_user(key, 6, free)
    # A rule's value belongs to the rule with its id: stored first and tried
    # second, so its place in the stored list is not its place in the entry.
    key = corpus.flag(
        "s2-rule-value-by-id",
        native(
            {
                **nrule("late", group("and", cond("plan", "eq", "pro")), priority=5),
                "value": 5,
            },
            nrule("early", group("and", cond("country", "eq", "US")), priority=1),
        ),
        values=(NUMBER, *VALUE_PAIRS[NUMBER]),
    )
    for context in (
        {"plan": "pro"},
        {"country": "US"},
        {"plan": "pro", "country": "US"},
    ):
        corpus.case(key, USER, context)
    key = corpus.flag(
        "s2-string-rule-empty",
        {**dashboard(cond("plan", "equals", "pro")), "value": ""},
        values=(STRING, *VALUE_PAIRS[STRING]),
        prerequisites=[requires_on("rollout-25")],
    )
    each_user(key, 8, pro)
    corpus.case(key, USER, free)

    # A flag whose prerequisite's rule cannot be answered locally for some
    # contexts: the dependent's own rules are in domain, the case is not.
    key = corpus.flag(
        "s2-requires-gt",
        None,
        rollout_percentage=100,
        prerequisites=[requires_on("gt-0")],
    )
    for context in ({"a": 10}, {"a": 1}, {"a": "10"}, {"a": 10**400}, {"a": True}):
        corpus.case(key, USER, context)

    # Off, it is the entry any other inactive flag is: no prerequisites.
    key = corpus.flag(
        "s2-inactive-dependent",
        None,
        rollout_percentage=100,
        status="INACTIVE",
        values=(STRING, *VALUE_PAIRS[STRING]),
        prerequisites=[requires_on("rollout-50")],
    )
    each_user(key, 3)


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------

#: The ids the generator gives its flags: a stored flag has one, and a
#: prerequisite names a flag by it.
FLAG_IDS = uuid.UUID("5e9a1c00-0000-4000-8000-000000002014")


def flag_id(key: str) -> uuid.UUID:
    return uuid.uuid5(FLAG_IDS, key)


def _roundtrip(value: Any) -> Any:
    """What the file (and the server's JSON parser) turns *value* into."""
    return json.loads(json.dumps(value))


def stored_flag(spec: Dict[str, Any]) -> FeatureFlag:
    """A transient ``FeatureFlag`` carrying exactly what the database would.

    A boolean flag's ``value_type`` is ``boolean`` and its two value columns
    NULL, as the ``check_flag_values`` constraint requires. Never saved.
    """
    return FeatureFlag(
        id=flag_id(spec["key"]),
        key=spec["key"],
        name=spec["key"],
        status=FeatureFlagStatus[spec["status"]],
        rollout_percentage=spec["rollout_percentage"],
        targeting_rules=_roundtrip(spec["targeting_rules"]),
        value_type=spec.get("value_type", BOOLEAN),
        on_value=_roundtrip(spec.get("on_value")),
        off_value=_roundtrip(spec.get("off_value")),
        split=_roundtrip(spec.get("split")),
    )


def prerequisite_graph(
    specs: Dict[str, Dict[str, Any]], flags: Dict[str, FeatureFlag]
) -> PrerequisiteGraph:
    """Every stored flag's prerequisites, and every flag as production serves
    it: what the server reads before it evaluates a flag (#2014). Given to
    the flag service explicitly: it has no database to read them from."""
    requirements: Dict[Any, List[Requirement]] = {}
    for key, spec in specs.items():
        for entry in spec.get("prerequisites", ()):
            required = flag_id(entry["key"])
            if "is" in entry:
                assert entry["is"] == ON, (key, entry)
                requirement = Requirement(required, ON)
            else:
                requirement = Requirement(required, VALUE, _roundtrip(entry["value"]))
            requirements.setdefault(flag_id(key), []).append(requirement)
    return PrerequisiteGraph(
        requirements={key: tuple(value) for key, value in requirements.items()},
        served={flag.id: flag for flag in flags.values()},
    )


def server_evaluation(
    flag: FeatureFlag,
    user_id: str,
    context: Optional[Dict[str, Any]],
    prerequisites: Optional[PrerequisiteGraph] = None,
) -> Dict[str, Any]:
    """The flag service's evaluation, with metrics recording switched off."""
    with (
        mock.patch.object(MetricsService, "record_flag_evaluation"),
        mock.patch.object(MetricsService, "log_error"),
        mock.patch.object(
            feature_flag_service, "resolve_segment_memberships", stub_memberships
        ),
    ):
        return FeatureFlagService(db=None).evaluate_flag_detailed(
            flag, user_id, context, prerequisites=prerequisites
        )


def expected_answer(evaluation: Dict[str, Any]) -> Dict[str, Any]:
    """What a case expects of the flag service's *evaluation*."""
    return {"enabled": bool(evaluation["enabled"]), "reason": evaluation["reason"]}


def server_answer(
    flag: FeatureFlag, user_id: str, context: Optional[Dict[str, Any]]
) -> Dict[str, Any]:
    return expected_answer(server_evaluation(flag, user_id, context))


def server_value(flag: FeatureFlag, evaluation: Dict[str, Any], user_id: str) -> Any:
    """The ``value`` ``/feature-flags/evaluate/{key}`` answers *user_id* with
    *evaluation*.

    The route's own ``serve``. Every corpus value is within the value rules, so
    every value flag here has one to serve.
    """
    servable, value = serve(flag, evaluation, user_id)
    assert servable, flag.key
    return value


def _well_formed(text: str) -> bool:
    return not any(0xD800 <= ord(ch) <= 0xDFFF for ch in text)


def _strings_well_formed(value: Any) -> bool:
    if isinstance(value, str):
        return _well_formed(value)
    if isinstance(value, list):
        return all(_strings_well_formed(item) for item in value)
    if isinstance(value, dict):
        return all(
            _well_formed(key) and _strings_well_formed(item)
            for key, item in value.items()
        )
    return True


def condition_in_domain(condition: Condition, flat: Dict[str, Any]) -> bool:
    """Whether an SDK can answer *condition* for this flattened context."""
    operator = (
        condition.operator.value
        if hasattr(condition.operator, "value")
        else condition.operator
    )
    if condition.attribute not in flat:
        return True
    value = flat[condition.attribute]
    if operator in PRESENCE_OPERATORS:
        if isinstance(value, str):
            return not any(ord(ch) in _WHITESPACE for ch in value)
        return True
    if value is None:
        return True
    rule_value = condition.value
    if operator in STRING_OPERATORS:
        return isinstance(value, str)
    if operator in EQUALITY_OPERATORS:
        if isinstance(rule_value, str):
            return isinstance(value, str)
        return is_portable_number(value)
    if operator in LIST_OPERATORS:
        if isinstance(rule_value[0], str):
            return isinstance(value, str)
        return is_portable_number(value)
    if operator in NUMERIC_OPERATORS:
        return is_portable_number(value)
    raise AssertionError(f"not a local operator: {operator}")


def group_in_domain(rule_group: RuleGroup, flat: Dict[str, Any]) -> bool:
    return all(condition_in_domain(c, flat) for c in rule_group.conditions) and all(
        group_in_domain(g, flat) for g in rule_group.groups or []
    )


def must_answer_locally(
    spec: Dict[str, Any],
    entry: Dict[str, Any],
    user_id: str,
    context: Optional[Dict[str, Any]],
) -> bool:
    """The local evaluator's domain, applied to one case (module docstring)."""
    if not _well_formed(user_id) or not _strings_well_formed(context):
        return False
    if not entry["active"]:
        return True
    if entry["evaluation"] != "local":
        return False
    return rules_in_domain(spec, context)


def rules_in_domain(spec: Dict[str, Any], context: Optional[Dict[str, Any]]) -> bool:
    """Whether every condition of every rule the server tries for *context*
    -- in priority order, up to and including the first that matches -- is in
    its operator's domain (module docstring)."""
    stored = _roundtrip(spec["targeting_rules"])
    rules = (
        normalise_targeting_rules(stored, owner=f"flag:{spec['key']}")
        if stored
        else None
    )
    if rules is None:
        return True
    flat = expand_context(context or {})
    for rule in sorted(rules.rules, key=lambda r: r.priority):
        if not group_in_domain(rule.rule, flat):
            return False
        if evaluate_rule(rule, flat):
            return True
    return True


def with_prerequisites(corpus: Corpus) -> frozenset:
    """The ids of the corpus flags that require another flag."""
    return frozenset(
        flag_id(key) for key, spec in corpus.flags.items() if "prerequisites" in spec
    )


def iter_cases(corpus: Corpus) -> Iterator[Dict[str, Any]]:
    counters: Dict[str, int] = {}
    flags = {key: stored_flag(spec) for key, spec in corpus.flags.items()}
    graph = prerequisite_graph(corpus.flags, flags)
    dependents = with_prerequisites(corpus)
    entries = {
        key: build_flag_entry(flag, flag.id in dependents)
        for key, flag in flags.items()
    }
    for key, user_id, context in corpus.cases:
        context = _roundtrip(context)
        counters[key] = counters.get(key, 0) + 1
        evaluation = server_evaluation(flags[key], user_id, context, graph)
        case: Dict[str, Any] = {
            "id": f"{key}#{counters[key]}",
            "flag": key,
            "user_id": user_id,
            "context": context,
            "expected": expected_answer(evaluation),
        }
        if "value_type" in corpus.flags[key]:
            case["expected_value"] = server_value(flags[key], evaluation, user_id)
        case["must_local"] = must_answer_locally(
            corpus.flags[key], entries[key], user_id, context
        )
        yield case


@contextlib.contextmanager
def _quiet_logs() -> Iterator[None]:
    """Silence the evaluator's logging: the corpus provokes its error paths."""
    previous = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        yield
    finally:
        logging.disable(previous)


def build_vectors() -> Dict[str, Any]:
    """The whole vectors document."""
    register_core_models()
    corpus = build_corpus()
    with _quiet_logs():
        ruleset = build_ruleset(
            (stored_flag(spec) for spec in corpus.flags.values()),
            with_prerequisites(corpus),
        )
        cases = list(iter_cases(corpus))
    return {
        "about": (
            "Differential corpus for SDK-local flag evaluation (#226). Generated by "
            "backend/scripts/generate_ruleset_vectors.py from the server's own ruleset "
            "builder and flag evaluator; do not edit by hand. For every case an SDK "
            "either defers to the server or returns exactly `expected`; for every "
            "case with `must_local` it answers locally with exactly `expected`."
        ),
        "schema": RULESET_SCHEMA,
        "bucketing": BUCKETING,
        "local_operators": list(LOCAL_OPERATORS),
        "max_safe_integer": MAX_SAFE_INTEGER,
        "whitespace_code_points": list(WHITESPACE_CODE_POINTS),
        "counts": {
            "flags": len(corpus.flags),
            "cases": len(cases),
            "must_local": sum(1 for case in cases if case["must_local"]),
        },
        "ruleset": ruleset,
        "stored_flags": [corpus.flags[key] for key in sorted(corpus.flags)],
        "cases": cases,
    }


# ---------------------------------------------------------------------------
# Schema 2 (``--schema 2``)
# ---------------------------------------------------------------------------


def must_answer_locally_2(
    specs: Dict[str, Dict[str, Any]],
    entries: Dict[str, Dict[str, Any]],
    flags: Dict[str, FeatureFlag],
    graph: PrerequisiteGraph,
    key: str,
    user_id: str,
    context: Optional[Dict[str, Any]],
) -> bool:
    """Whether the schema 2 procedure answers this case without deferring
    (module docstring): every entry it reaches is local or inactive, and
    every rule it tries is in its operator's domain."""
    if not _well_formed(user_id) or not _strings_well_formed(context):
        return False
    return _reaches_only_local(specs, entries, flags, graph, key, user_id, context)


def _reaches_only_local(specs, entries, flags, graph, key, user_id, context) -> bool:
    entry = entries[key]
    if not entry["active"]:
        return True
    if entry["evaluation"] != "local":
        return False
    # A local entry's prerequisites are at most three links deep (the builder
    # lists any deeper as remote), so this recursion is too.
    for requirement in entry.get("prerequisites", ()):
        required = requirement["key"]
        if not _reaches_only_local(
            specs, entries, flags, graph, required, user_id, context
        ):
            return False
        # Answered locally, the flag it requires answers as the server does:
        # whether this requirement is met is the server's to say.
        evaluation = server_evaluation(flags[required], user_id, context, graph)
        _, served = serve(flags[required], evaluation, user_id)
        if "is" in requirement:
            met = requirement_met(ON, None, evaluation["enabled"], served)
        else:
            met = requirement_met(
                VALUE, requirement["value"], evaluation["enabled"], served
            )
        if not met:
            # The first unmet one answers; nothing after it is read.
            return True
    return rules_in_domain(specs[key], context)


def iter_cases_2(
    corpus: Corpus, ruleset: Dict[str, Any], graph: PrerequisiteGraph
) -> Iterator[Dict[str, Any]]:
    counters: Dict[str, int] = {}
    flags = {key: stored_flag(spec) for key, spec in corpus.flags.items()}
    entries = {entry["key"]: entry for entry in ruleset["flags"]}
    for key, user_id, context in corpus.cases:
        context = _roundtrip(context)
        counters[key] = counters.get(key, 0) + 1
        evaluation = server_evaluation(flags[key], user_id, context, graph)
        case: Dict[str, Any] = {
            "id": f"{key}#{counters[key]}",
            "flag": key,
            "user_id": user_id,
            "context": context,
            "expected": expected_answer(evaluation),
        }
        if "value_type" in corpus.flags[key]:
            case["expected_value"] = server_value(flags[key], evaluation, user_id)
        case["must_local"] = must_answer_locally_2(
            corpus.flags, entries, flags, graph, key, user_id, context
        )
        yield case


def build_vectors_2() -> Dict[str, Any]:
    """The whole ``ruleset-vectors-2.json`` document."""
    register_core_models()
    corpus = build_corpus_2()
    with _quiet_logs():
        flags = {key: stored_flag(spec) for key, spec in corpus.flags.items()}
        graph = prerequisite_graph(corpus.flags, flags)
        ruleset = build_ruleset(
            flags.values(), schema=RULESET_SCHEMA_2, prerequisites=graph
        )
        cases = list(iter_cases_2(corpus, ruleset, graph))
    return {
        "about": (
            "Differential corpus for SDK-local flag evaluation of ruleset schema 2 "
            "(GET /api/v1/sdk/ruleset?schema=2, beta). Generated by "
            "backend/scripts/generate_ruleset_vectors.py --schema 2 from the server's "
            "own ruleset builder and flag evaluator; do not edit by hand. For every "
            "case an evaluator either defers to the server or returns exactly "
            "`expected` (and `expected_value`, where there is one); for every case "
            "with `must_local` it answers locally."
        ),
        "schema": RULESET_SCHEMA_2,
        "bucketing": BUCKETING,
        "split_bucketing": SPLIT_BUCKETING,
        "local_operators": list(LOCAL_OPERATORS),
        "max_safe_integer": MAX_SAFE_INTEGER,
        "whitespace_code_points": list(WHITESPACE_CODE_POINTS),
        "counts": {
            "flags": len(corpus.flags),
            "cases": len(cases),
            "must_local": sum(1 for case in cases if case["must_local"]),
        },
        "ruleset": ruleset,
        "stored_flags": [corpus.flags[key] for key in sorted(corpus.flags)],
        "cases": cases,
    }


# ---------------------------------------------------------------------------
# Serialisation: one flag or case per line, so a drift is a readable diff
# ---------------------------------------------------------------------------

_LINE_KEYS = ("stored_flags", "cases")


def ordered_json(value: Any) -> str:
    """Compact, ASCII-only, and in insertion order.

    Cases keep their contexts' key order: the server flattens a context
    first-writer-wins, so ``{"a.b": 1, "a": {"b": 2}}`` and its reverse give
    ``a.b`` different values. (A JavaScript object moves integer-like keys to
    the front, so no context here relies on the order of such keys.)
    """
    return json.dumps(value, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def render(vectors: Dict[str, Any]) -> str:
    lines = ["{"]
    keys = list(vectors)
    for index, key in enumerate(keys):
        comma = "," if index < len(keys) - 1 else ""
        value = vectors[key]
        if key in _LINE_KEYS or key == "ruleset":
            items = value["flags"] if key == "ruleset" else value
            lines.append(f"{json.dumps(key)}: " + ("{" if key == "ruleset" else "["))
            if key == "ruleset":
                # split_bucketing is schema 2's: a schema 1 file has no line for it.
                for field in ("schema", "version", "bucketing", "split_bucketing"):
                    if field not in value:
                        continue
                    lines.append(
                        f"  {json.dumps(field)}: {canonical_json(value[field])},"
                    )
                lines.append('  "flags": [')
            encode = canonical_json if key == "ruleset" else ordered_json
            for position, item in enumerate(items):
                tail = "," if position < len(items) - 1 else ""
                lines.append(f"  {encode(item)}{tail}")
            lines.append("  ]" + "}" + comma if key == "ruleset" else "]" + comma)
        else:
            lines.append(f"{json.dumps(key)}: {canonical_json(value)}{comma}")
    lines.append("}")
    return "\n".join(lines) + "\n"


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--check",
        action="store_true",
        help="compare with the committed file and exit 1 if it differs",
    )
    parser.add_argument(
        "--schema",
        type=int,
        choices=(RULESET_SCHEMA, RULESET_SCHEMA_2),
        default=RULESET_SCHEMA,
        help="1: ruleset-vectors.json (the default); 2: ruleset-vectors-2.json",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="the file to write or compare (default: the one --schema names)",
    )
    args = parser.parse_args(argv)

    if args.schema == RULESET_SCHEMA_2:
        output = args.output or VECTORS_2_PATH
        text = render(build_vectors_2())
        command = "`python -m backend.scripts.generate_ruleset_vectors --schema 2`"
    else:
        output = args.output or VECTORS_PATH
        text = render(build_vectors())
        command = "`python -m backend.scripts.generate_ruleset_vectors`"
    if args.check:
        current = output.read_text(encoding="utf-8") if output.exists() else ""
        if current != text:
            print(f"{output} is out of date: run {command}", file=sys.stderr)
            return 1
        print(f"{output} is current")
        return 0
    output.write_text(text, encoding="utf-8")
    counts = json.loads(text)["counts"]
    print(f"wrote {output}: {counts}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
