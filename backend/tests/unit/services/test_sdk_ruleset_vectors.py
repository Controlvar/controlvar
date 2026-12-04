"""
``tests/sdk-contract/ruleset-vectors.json``: current, pinned, and coherent.

* **Drift.** The file is regenerated in-process from the server's ruleset
  builder and flag evaluator and must match byte for byte. It reads the file
  by path and never shells out, so it runs the same in a checkout, in CI and in
  ``scripts/core_build.sh``'s copy (which has no ``.git``).
* **Anti-vacuity.** The case counts, and the number of ``must_local`` cases an
  SDK has to answer itself, are pinned here. A generator that stops marking
  cases ``must_local`` -- or loses a class of them -- fails, and so does an SDK
  that defers everything (its job asserts the same count).
* **What was there before.** The flags with neither a split nor a rule value,
  their entries and their cases are pinned by digest (#2012): a regeneration
  that changes one of them fails even though it matches the server.
* **One operator list.** The builder's local operators equal the list in the
  file and the launch set, literally.
* **Coherence.** A reference local evaluator, written from the ruleset
  contract and reading only the ``ruleset`` document in the file, answers
  exactly the ``must_local`` cases, and gives the server's answer on every one
  of them -- its ``value`` too, for a string, number or json flag. That proves
  each ruleset entry carries what an SDK needs, and that the ``must_local``
  marking and the contract agree.
* **Coverage of values** (#1497). Every value type but boolean is in the file
  as an active local flag, an active remote flag, an inactive flag and an
  archived flag, classified from the file itself, each entry carrying exactly
  the value fields its class carries and each case its ``expected_value``.
* **Splits and rules' own values** (#2012). What those flags add to the counts
  is exact; active, each is exactly a remote entry; every value each of them
  serves is the ``expected_value`` of exactly the stated number of cases; and
  the generator's value is the route's own function's.
* **Prerequisites** (#2014). The 172 flags that require nothing, their entries
  and their cases are pinned by digest, as they were before any flag required
  another; what the flags that do add to the counts is exact, none of their
  cases is answered locally, each is exactly a remote entry, and each answer
  is the one read off the cases of the flags it requires.
"""

from __future__ import annotations

import difflib
import hashlib
import itertools
import json
from typing import Any, Dict, Optional

import pytest

from backend.app.api.v1.endpoints import feature_flags as route
from backend.app.core import flag_values
from backend.app.core.flag_values import BOOLEAN, VALUE_TYPES, rule_values
from backend.app.services import sdk_ruleset
from backend.scripts import generate_ruleset_vectors as generator

pytestmark = pytest.mark.unit

#: Pinned. A change here is a change to what the SDKs must answer locally:
#: regenerate the vectors and say why in the pull request. The same numbers
#: are pinned in sdk/js/__tests__/evaluator.test.ts and
#: sdk/python/tests/test_evaluator.py. #1497 (F5) added the 12 value flags:
#: 51 cases, 39 of them must_local. #2012 added the flags with a split or a
#: rule's own value (MULTI_WAY_COUNTS below): 11, with 164 cases, 4 of them
#: must_local. #2014 added the flags that require another flag
#: (PREREQUISITE_COUNTS below): 16, with 160 cases, none of them must_local.
EXPECTED_COUNTS = {"flags": 188, "cases": 2566, "must_local": 1337}

#: What the flags with a split or a rule's own value add: only an inactive and
#: an archived one are answered locally.
MULTI_WAY_COUNTS = {"flags": 11, "cases": 164, "must_local": 4}

#: What the flags that require another flag add: every one is a remote entry.
PREREQUISITE_COUNTS = {"flags": 16, "cases": 160, "must_local": 0}

#: The launch local-operator set (engine names).
LAUNCH_LOCAL_OPERATORS = {
    "eq",
    "neq",
    "in",
    "not_in",
    "contains",
    "not_contains",
    "starts_with",
    "ends_with",
    "is_null",
    "is_not_null",
    "gt",
    "gte",
    "lt",
    "lte",
}


@pytest.fixture(scope="module")
def committed_text() -> str:
    assert generator.VECTORS_PATH.exists(), (
        "tests/sdk-contract/ruleset-vectors.json is missing; run "
        "`python -m backend.scripts.generate_ruleset_vectors`"
    )
    return generator.VECTORS_PATH.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def vectors(committed_text) -> Dict[str, Any]:
    return json.loads(committed_text)


# ---------------------------------------------------------------------------
# Drift and pins
# ---------------------------------------------------------------------------


def test_the_committed_vectors_are_what_the_server_generates(committed_text):
    generated = generator.render(generator.build_vectors())
    if generated != committed_text:
        diff = "".join(
            list(
                difflib.unified_diff(
                    committed_text.splitlines(keepends=True),
                    generated.splitlines(keepends=True),
                    "committed",
                    "generated",
                    n=0,
                )
            )[:40]
        )
        pytest.fail(
            "tests/sdk-contract/ruleset-vectors.json no longer matches what the "
            "server answers. If the change to the ruleset builder, the rules "
            "engine, the targeting adapter or the flag service is intended, run "
            "`python -m backend.scripts.generate_ruleset_vectors` and commit the "
            "file; the SDK jobs then check the SDKs against it.\n" + diff
        )


def test_the_counts_are_pinned(vectors):
    cases = vectors["cases"]
    recount = {
        "flags": len(vectors["stored_flags"]),
        "cases": len(cases),
        "must_local": sum(1 for case in cases if case["must_local"]),
    }
    assert recount == vectors["counts"]
    assert vectors["counts"] == EXPECTED_COUNTS


def without_split_or_rule_value(vectors: Dict[str, Any]) -> Dict[str, Any]:
    """The part of the file about flags with neither a split nor a rule value,
    nor prerequisites (#2014): their stored rows, their ruleset entries and
    their cases, in file order. What the file was before any flag in it had
    either (#2012)."""
    stored = [
        flag
        for flag in vectors["stored_flags"]
        if "split" not in flag
        and not rule_values(flag["targeting_rules"])
        and "prerequisites" not in flag
    ]
    keys = {flag["key"] for flag in stored}
    return {
        "stored_flags": stored,
        "entries": [e for e in vectors["ruleset"]["flags"] if e["key"] in keys],
        "cases": [case for case in vectors["cases"] if case["flag"] in keys],
    }


@pytest.mark.regression
def test_the_flags_without_a_split_or_a_rule_value_are_what_they_were(vectors):
    """Regenerating the file absorbs a change to every entry already in it, and
    the drift test above then passes. This holds the 161 flags, their entries
    and their 2242 cases, byte for byte, to what they were before any flag had
    a split or a rule value (#2012): adding such flags to the corpus leaves it
    alone, and changing what another flag is sent or answered does not."""
    part = without_split_or_rule_value(vectors)
    sizes = {name: len(items) for name, items in part.items()}
    assert sizes == {"stored_flags": 161, "entries": 161, "cases": 2242}
    text = json.dumps(part, separators=(",", ":"))
    digest = hashlib.sha256(text.encode("ascii")).hexdigest()
    assert digest == "81100959e800f9e25cab996892a66914d283340cd42f0a111a8849dd65b2c10c"


def without_prerequisites(vectors: Dict[str, Any]) -> Dict[str, Any]:
    """The part of the file about flags that require no other flag: their
    stored rows, their ruleset entries and their cases, in file order. What the
    file was before any flag in it required another (#2014)."""
    stored = [flag for flag in vectors["stored_flags"] if "prerequisites" not in flag]
    keys = {flag["key"] for flag in stored}
    return {
        "stored_flags": stored,
        "entries": [e for e in vectors["ruleset"]["flags"] if e["key"] in keys],
        "cases": [case for case in vectors["cases"] if case["flag"] in keys],
    }


@pytest.mark.regression
def test_the_flags_without_prerequisites_are_what_they_were(vectors):
    """As above, for the whole file before #2014: its 172 flags, their entries
    and their 2406 cases, byte for byte. A flag that requires another changes
    no other flag's stored row, entry or answer; an empty ``prerequisites`` on
    a flag that has none would change this digest and the one above."""
    part = without_prerequisites(vectors)
    sizes = {name: len(items) for name, items in part.items()}
    assert sizes == {"stored_flags": 172, "entries": 172, "cases": 2406}
    text = json.dumps(part, separators=(",", ":"))
    digest = hashlib.sha256(text.encode("ascii")).hexdigest()
    assert digest == "22232e945336a094bb442fde5cf947234e924d898dec3fd5b642dbc6cecfc059"


def test_the_local_operator_list_is_one_list(vectors):
    assert list(sdk_ruleset.LOCAL_OPERATORS) == vectors["local_operators"]
    assert set(vectors["local_operators"]) == LAUNCH_LOCAL_OPERATORS
    assert len(vectors["local_operators"]) == len(LAUNCH_LOCAL_OPERATORS)


def test_the_whitespace_list_is_the_union_of_both_languages(vectors):
    python_whitespace = {code for code in range(0x110000) if chr(code).isspace()}
    # Python's set, plus U+FEFF, which JavaScript's \s matches and Python's
    # str.isspace does not.
    assert set(vectors["whitespace_code_points"]) == python_whitespace | {0xFEFF}
    assert len(vectors["whitespace_code_points"]) == 30
    assert vectors["whitespace_code_points"] == list(sdk_ruleset.WHITESPACE_CODE_POINTS)


def test_the_header_names_the_contract(vectors):
    assert vectors["schema"] == sdk_ruleset.RULESET_SCHEMA == 1
    assert vectors["bucketing"] == sdk_ruleset.BUCKETING == "md5-mod100-v1"
    assert vectors["max_safe_integer"] == 2**53 - 1
    ruleset = vectors["ruleset"]
    content = {k: ruleset[k] for k in ("schema", "bucketing", "flags")}
    assert ruleset["version"] == sdk_ruleset.ruleset_version(content)


# ---------------------------------------------------------------------------
# Named cases: each class the corpus exists for, with the answer it must carry
# ---------------------------------------------------------------------------


def _find(vectors, flag: str, context: Any = generator.ABSENT, user: str = "user-1"):
    # By JSON form: 0, 0.0 and False are equal in Python but not in JSON, and
    # a context's key order matters.
    form = json.dumps(context)
    matches = [
        case
        for case in vectors["cases"]
        if case["flag"] == flag
        and case["user_id"] == user
        and json.dumps(case["context"]) == form
    ]
    assert len(matches) == 1, (flag, context, user, len(matches))
    return matches[0]


HUGE = 10**400


@pytest.mark.parametrize(
    "flag, context, user, must_local, expected",
    [
        # no short-circuit: the server evaluates the out-of-domain sibling and fails
        ("no-short-circuit-and", {"b": "yes", "a": HUGE}, "user-1", False, "error"),
        ("no-short-circuit-or", {"b": "yes", "a": HUGE}, "user-1", False, "error"),
        # ...but a rule after the first match is never evaluated
        (
            "later-rule-not-evaluated",
            {"b": "yes", "a": HUGE},
            "user-1",
            True,
            "targeting_rule",
        ),
        ("later-rule-not-evaluated", {"b": "no", "a": HUGE}, "user-1", False, "error"),
        # null rows
        ("not_in-str-0", {"a": None}, "user-1", True, "rollout"),
        ("neq-str-0", {"a": None}, "user-1", True, "targeting_rule"),
        ("presence-is_not_null", {"a": None}, "user-1", True, "rollout"),
        ("presence-is_null", {"a": []}, "user-1", True, "targeting_rule"),
        ("presence-is_null", {"a": {}}, "user-1", True, "targeting_rule"),
        ("presence-is_null", {"a": 0}, "user-1", True, "rollout"),
        ("presence-is_null", {"a": False}, "user-1", True, "rollout"),
        # whitespace: the server strips, the SDKs do not try
        ("presence-is_null", {"a": ""}, "user-1", True, "targeting_rule"),
        ("presence-is_null", {"a": "﻿"}, "user-1", False, "rollout"),
        ("presence-is_null", {"a": "\x1c"}, "user-1", False, "targeting_rule"),
        ("presence-is_null", {"a": "\x85"}, "user-1", False, "targeting_rule"),
        # types: bool before int, magnitude before conversion, no coercion
        ("eq-num-0", {"a": True}, "user-1", False, "rollout"),
        ("gt-0", {"a": HUGE}, "user-1", False, "error"),
        ("gt-0", {"a": 2**53}, "user-1", False, "targeting_rule"),
        ("gt-0", {"a": "10"}, "user-1", False, "targeting_rule"),
        ("eq-str-3", {"a": True}, "user-1", False, "targeting_rule"),
        ("gt-0", {"a": 10}, "user-1", True, "targeting_rule"),
        # prototype names are ordinary attributes
        ("proto-dunder", {"__proto__": "x"}, "user-1", True, "targeting_rule"),
        ("proto-is-null-constructor", {}, "user-1", True, "targeting_rule"),
        # ill-formed Unicode anywhere defers
        ("unicode", {"name": "été", "\ud800": "x"}, "user-1", False, "targeting_rule"),
        ("rollout-50", None, "user-\ud800", False, "error"),
        # default_rule is returned without evaluating its (remote) conditions
        ("default-rule", {"plan": "pro"}, "user-1", True, "targeting_rule"),
        # remote flags
        ("op-regex", {"email": "abc"}, "user-1", False, "targeting_rule"),
        ("legacy-user-ids", None, "user-1", False, "targeting_rule"),
    ],
)
def test_each_class_carries_its_answer(
    vectors, flag, context, user, must_local, expected
):
    case = _find(vectors, flag, context, user)
    assert case["must_local"] is must_local
    assert case["expected"]["reason"] == expected


@pytest.mark.parametrize("flag", ["segment-in", "segment-not-in", "segment-unknown"])
def test_segment_flags_are_remote(vectors, flag):
    """A flag that uses a segment is served remote, with no rules (#440).

    Membership lives on the server, so the ruleset carries neither the rules
    nor the segment id, and every case is one the SDK must ask about.
    """
    entry = next(e for e in vectors["ruleset"]["flags"] if e["key"] == flag)
    assert entry == {"active": True, "evaluation": "remote", "key": flag}
    cases = [case for case in vectors["cases"] if case["flag"] == flag]
    assert len(cases) == 3
    assert not any(case["must_local"] for case in cases)


@pytest.mark.parametrize(
    "flag, user, context, expected",
    [
        ("segment-in", "user-1", None, (True, "targeting_rule")),
        ("segment-in", "user-7", None, (False, "rollout")),
        # A list sent as "$segments" is not membership.
        (
            "segment-in",
            "user-7",
            {"$segments": [generator.VECTOR_SEGMENT]},
            (False, "rollout"),
        ),
        ("segment-not-in", "user-1", None, (False, "rollout")),
        ("segment-not-in", "user-7", None, (True, "targeting_rule")),
        # A segment whose membership is unknown: never "not a member".
        ("segment-unknown", "user-1", None, (False, "error")),
        ("segment-unknown", "user-7", None, (False, "error")),
    ],
)
def test_segment_cases_carry_the_server_answer(vectors, flag, user, context, expected):
    case = _find(vectors, flag, context, user)
    assert (case["expected"]["enabled"], case["expected"]["reason"]) == expected


def test_the_generator_stubs_the_resolver():
    """The generator answers membership from its table, never from a database."""
    flag = generator.stored_flag(
        {
            "key": "segment-probe",
            "status": "ACTIVE",
            "rollout_percentage": 0,
            "targeting_rules": generator.dashboard(
                generator.cond("segment", "in_segment", generator.VECTOR_SEGMENT)
            ),
        }
    )
    assert generator.server_answer(flag, "user-1", None) == {
        "enabled": True,
        "reason": "targeting_rule",
    }


# ---------------------------------------------------------------------------
# Values (#1497): every value type, every way a flag reaches an SDK
# ---------------------------------------------------------------------------

#: Every type with a value of its own (a boolean flag's value is ``enabled``).
VALUED_TYPES = [t for t in VALUE_TYPES if t != BOOLEAN]
#: The ways a flag reaches an SDK, each a class of ruleset entry.
VALUE_CLASSES = ("active-local", "active-remote", "inactive", "archived")
#: The value fields each class of entry carries.
ENTRY_VALUE_FIELDS = {
    "active-local": {"value_type", "on_value", "off_value"},
    "active-remote": set(),
    "inactive": {"value_type", "off_value"},
    "archived": {"value_type", "off_value"},
}
VALUE_FIELDS = {"value_type", "on_value", "off_value"}


def _json(value: Any) -> str:
    """A value as JSON text: ``1`` is not ``true``, and ``10`` is not ``10.0``."""
    return json.dumps(value, sort_keys=True)


def _value_class(stored: Dict[str, Any], entry: Dict[str, Any]) -> str:
    """The class of a stored flag, read from the file: its status and entry."""
    if stored["status"] == "INACTIVE":
        return "inactive"
    if stored["status"] == "ARCHIVED":
        return "archived"
    return f"active-{entry['evaluation']}"


def _has_split_or_rule_value(stored: Dict[str, Any]) -> bool:
    return "split" in stored or bool(rule_values(stored["targeting_rules"]))


def _valued(vectors, multi_way: bool = False):
    """``(stored, entry, cases)`` for every flag of a type with a value: those
    that serve their two values alone, or, with *multi_way*, the others."""
    entries = {entry["key"]: entry for entry in vectors["ruleset"]["flags"]}
    for stored in vectors["stored_flags"]:
        if stored.get("value_type", BOOLEAN) == BOOLEAN:
            continue
        if _has_split_or_rule_value(stored) is not multi_way:
            continue
        cases = [case for case in vectors["cases"] if case["flag"] == stored["key"]]
        yield stored, entries[stored["key"]], cases


def test_every_value_type_reaches_an_sdk_every_way(vectors):
    """The coverage assertion: each value type x each class, from the file.

    Classified from the stored status and the served entry, not from the
    generator's names, so a class the generator stops producing -- or one the
    builder stops serving as it should -- fails here.
    """
    found = {}
    for stored, entry, cases in _valued(vectors):
        value_class = _value_class(stored, entry)
        found.setdefault((stored["value_type"], value_class), []).append(stored["key"])
        assert cases, f"{stored['key']} has no case"
    expected = set(itertools.product(VALUED_TYPES, VALUE_CLASSES))
    missing = sorted(expected - set(found))
    extra = sorted(set(found) - expected)
    assert not missing, f"no vector flag for {missing}"
    assert not extra, f"value flags outside the classes: {extra}"
    assert len(VALUED_TYPES) == 3 and len(expected) == 12


def test_each_value_entry_carries_exactly_its_class_fields(vectors):
    for stored, entry, _ in _valued(vectors):
        value_class = _value_class(stored, entry)
        fields = set(entry) & VALUE_FIELDS
        assert fields == ENTRY_VALUE_FIELDS[value_class], (stored["key"], entry)
        if "value_type" in fields:
            assert entry["value_type"] == stored["value_type"]
        for field in fields - {"value_type"}:
            assert _json(entry[field]) == _json(stored[field]), (stored["key"], field)


def test_a_boolean_flag_entry_and_case_carry_no_value(vectors):
    """A boolean flag's entry is the one it had before #1497, byte for byte."""
    boolean = {
        stored["key"]
        for stored in vectors["stored_flags"]
        if "value_type" not in stored
    }
    # The 12 value flags, the 11 with a split or a rule's own value, and the
    # string flag that requires another flag.
    assert len(boolean) == EXPECTED_COUNTS["flags"] - 24
    for entry in vectors["ruleset"]["flags"]:
        if entry["key"] in boolean:
            assert not set(entry) & VALUE_FIELDS, entry
    for case in vectors["cases"]:
        assert ("expected_value" in case) is (case["flag"] not in boolean), case["id"]


def test_each_value_case_carries_the_value_the_server_serves(vectors):
    """``expected_value`` is the on value exactly when ``expected.enabled``;
    the local class serves both values locally, the remote class none."""
    for stored, entry, cases in _valued(vectors):
        value_class = _value_class(stored, entry)
        served = set()
        for case in cases:
            want = (
                stored["on_value"]
                if case["expected"]["enabled"]
                else stored["off_value"]
            )
            assert _json(case["expected_value"]) == _json(want), case["id"]
            if case["must_local"]:
                served.add(_json(case["expected_value"]))
        on, off = _json(stored["on_value"]), _json(stored["off_value"])
        if value_class == "active-local":
            assert served == {on, off}, (stored["key"], served)
            assert not all(case["must_local"] for case in cases), stored["key"]
        elif value_class == "active-remote":
            assert served == set(), stored["key"]
        else:
            assert served == {off}, (stored["key"], served)


@pytest.mark.parametrize(
    "flag, context, user, must_local, reason, value",
    [
        (
            "value-string-local",
            {"plan": "pro"},
            "user-1",
            True,
            "targeting_rule",
            "on-copy",
        ),
        ("value-string-local", {"plan": "free"}, "user-1", True, "rollout", "off-copy"),
        ("value-number-local", {"plan": "free"}, "user-2", True, "rollout", 2.5),
        (
            "value-json-local",
            {"plan": "pro"},
            "user-1",
            True,
            "targeting_rule",
            {"color": "blue"},
        ),
        # a plan that is not a string: the SDK asks the server
        ("value-number-local", {"plan": 5}, "user-1", False, "rollout", 10),
        ("value-json-remote", None, "user-7", False, "rollout", ["fallback"]),
        (
            "value-string-inactive",
            {"plan": "pro"},
            "user-1",
            True,
            "inactive",
            "off-copy",
        ),
        ("value-json-archived", None, "user-1", True, "inactive", ["fallback"]),
    ],
)
def test_each_value_class_carries_its_answer(
    vectors, flag, context, user, must_local, reason, value
):
    case = _find(vectors, flag, context, user)
    assert case["must_local"] is must_local
    assert case["expected"]["reason"] == reason
    assert _json(case["expected_value"]) == _json(value)


# ---------------------------------------------------------------------------
# Splits and rules' own values (#2012)
# ---------------------------------------------------------------------------


def test_the_counts_move_by_exactly_what_the_multi_way_flags_add(vectors):
    """And no flag that was there before is answered locally less, or more:
    one made remote, or a split's made local, moves one of the two numbers."""
    added = list(_valued(vectors, multi_way=True))
    cases = [case for _, _, flag_cases in added for case in flag_cases]
    local = [case for case in cases if case["must_local"]]
    found = {"flags": len(added), "cases": len(cases), "must_local": len(local)}
    assert found == MULTI_WAY_COUNTS
    assert {case["flag"] for case in local} == {
        "split-string-inactive",
        "split-string-archived",
    }
    before = without_split_or_rule_value(vectors)["cases"]
    assert sum(1 for case in before if case["must_local"]) == 1333
    after = PREREQUISITE_COUNTS["cases"]
    assert len(before) + len(cases) + after == len(vectors["cases"])


def test_a_flag_with_a_split_or_a_rule_value_is_remote_while_it_is_active(vectors):
    """Exactly the entry any other remote flag is: neither the values nor the
    rules are in it. Inactive and archived, exactly a value flag's entry."""
    classes = {}
    for stored, entry, _ in _valued(vectors, multi_way=True):
        value_class = _value_class(stored, entry)
        if stored["status"] == "ACTIVE":
            expected = {"key": stored["key"], "active": True, "evaluation": "remote"}
        else:
            expected = {
                "key": stored["key"],
                "active": False,
                "value_type": stored["value_type"],
                "off_value": stored["off_value"],
            }
        assert entry == expected
        classes[value_class] = classes.get(value_class, 0) + 1
    assert classes == {"active-remote": 9, "inactive": 1, "archived": 1}


#: Each value each flag serves, and to how many of its cases. The split's were
#: worked out by the ground-truth copy (``ground_truth.hashing``), which
#: ``backend/tests/unit/ground_truth/test_hashing.py`` holds to every one of
#: these cases too. A weight of 0 is served to nobody.
SERVED = {
    "split-string": {'"red"': 8, '"green"': 6, '"blue"': 12},
    "split-string-30": {'"red"': 5, '"green"': 2, '"blue"': 1, '"off-copy"': 32},
    "split-string-inactive": {'"off-copy"': 2},
    "split-string-archived": {'"off-copy"': 2},
    "split-rule": {'"red"': 3, '"green"': 3, '"blue"': 6, '"off-copy"': 1},
    "split-zero-weight": {'"red"': 6, '"blue"': 6},
    "split-number": {"1": 4, "20": 5, "30.5": 3},
    "split-json": {
        '{"color": "red"}': 4,
        '{"color": "green", "size": 2}': 4,
        '["plain"]': 4,
    },
    "rule-value": {'"pro-copy"': 2, '"on-copy"': 4, '"off-copy"': 8},
    "rule-value-split": {"99": 6, "1": 6, "20": 2, "30.5": 4},
    "rule-value-half": {
        '{"tier": "pro"}': 7,
        '["everyone"]': 1,
        '["fallback"]': 5,
    },
}


def test_every_value_of_a_flag_with_a_split_or_a_rule_value_is_served(vectors):
    found = {}
    for stored, _, cases in _valued(vectors, multi_way=True):
        served = found.setdefault(stored["key"], {})
        for case in cases:
            value = _json(case["expected_value"])
            served[value] = served.get(value, 0) + 1
    assert found == SERVED
    # Each value of each active flag is served to somebody, so a reader that
    # dropped one, or a generator that dropped the column, is caught: the
    # split's (one of weight 0 to nobody), each rule's own.
    for stored, _, _ in _valued(vectors, multi_way=True):
        if stored["status"] != "ACTIVE":
            continue
        split = stored.get("split", [])
        own = rule_values(stored["targeting_rules"]).values()
        values = [*(e["value"] for e in split if e["weight"]), *own]
        assert values, stored["key"]
        assert {_json(value) for value in values} <= set(found[stored["key"]])
    types = {stored["value_type"] for stored, _, _ in _valued(vectors, multi_way=True)}
    assert types == set(VALUED_TYPES)


# ---------------------------------------------------------------------------
# Prerequisites (#2014)
# ---------------------------------------------------------------------------


def _dependents(vectors):
    """``(stored, entry, cases)`` for every flag that requires another."""
    entries = {entry["key"]: entry for entry in vectors["ruleset"]["flags"]}
    for stored in vectors["stored_flags"]:
        if "prerequisites" not in stored:
            continue
        cases = [case for case in vectors["cases"] if case["flag"] == stored["key"]]
        yield stored, entries[stored["key"]], cases


@pytest.mark.regression
def test_the_counts_move_by_exactly_what_the_flags_with_prerequisites_add(vectors):
    """Each is active and exactly the remote entry; none of its cases is
    answered locally; 100 of the 160 answer ``prerequisite``, and no other
    case does; the cases that answer ``error`` are the 28 there were."""
    added = list(_dependents(vectors))
    cases = [case for _, _, flag_cases in added for case in flag_cases]
    found = {
        "flags": len(added),
        "cases": len(cases),
        "must_local": sum(1 for case in cases if case["must_local"]),
    }
    assert found == PREREQUISITE_COUNTS
    for stored, entry, flag_cases in added:
        assert stored["status"] == "ACTIVE", stored["key"]
        assert entry == {"key": stored["key"], "active": True, "evaluation": "remote"}
        assert flag_cases, f"{stored['key']} has no case"
    reasons = [case["expected"]["reason"] for case in vectors["cases"]]
    assert reasons.count("prerequisite") == 100
    assert sum(1 for c in cases if c["expected"]["reason"] == "prerequisite") == 100
    assert reasons.count("error") == 28


def _met(requirement, answer, value) -> bool:
    """The contract, from the file: ``is: on`` is met when the flag it names is
    on for the user; a value only when it is on AND serves that value, compared
    as PostgreSQL's ``jsonb`` compares (20 is 20.0; true is not 1)."""
    if "is" in requirement:
        return answer["enabled"] is True
    return answer["enabled"] is True and flag_values.values_equal(
        value, requirement["value"]
    )


def test_each_answer_is_the_one_read_off_the_flags_it_requires(vectors):
    """For each case, each flag it requires is read from that flag's own case
    for the same user and context: all met, the flag answers by its own
    rollout and rules; one unmet, ``enabled: false``, ``reason:
    "prerequisite"``, and the off value."""
    by_case = {
        (case["flag"], case["user_id"], json.dumps(case["context"])): case
        for case in vectors["cases"]
    }
    unmet = 0
    for flag, _, cases in _dependents(vectors):
        for case in cases:
            met = True
            for requirement in flag["prerequisites"]:
                required = by_case[
                    (requirement["key"], case["user_id"], json.dumps(case["context"]))
                ]
                value = required.get("expected_value", required["expected"]["enabled"])
                met = met and _met(requirement, required["expected"], value)
            if not met:
                unmet += 1
                assert case["expected"] == {
                    "enabled": False,
                    "reason": "prerequisite",
                }, case["id"]
                if "expected_value" in case:
                    assert case["expected_value"] == flag["off_value"], case["id"]
            else:
                assert case["expected"]["reason"] != "prerequisite", case["id"]
    assert unmet == 100


@pytest.mark.parametrize(
    "flag, required, wanted, enabled",
    [
        # On for exactly the users split-string serves "blue" to.
        ("prereq-value-split", "split-string", '"blue"', 7),
        # 20.0 is 20.
        ("prereq-value-number", "split-number", "20", 5),
    ],
)
def test_a_value_requirement_is_met_for_exactly_the_users_served_it(
    vectors, flag, required, wanted, enabled
):
    cases = [case for case in vectors["cases"] if case["flag"] == flag]
    served = {
        case["user_id"]
        for case in vectors["cases"]
        if case["flag"] == required and _json(case["expected_value"]) == wanted
    }
    on = {case["user_id"] for case in cases if case["expected"]["enabled"]}
    assert on == served & {case["user_id"] for case in cases}
    assert len(on) == enabled


@pytest.mark.parametrize(
    "flag", ["prereq-off-value-inactive", "prereq-off-value-archived"]
)
def test_the_off_value_meets_no_requirement(vectors, flag):
    """The flag it requires serves its off value, the value required, to every
    one of these users, and the flag is still off for each."""
    cases = [case for case in vectors["cases"] if case["flag"] == flag]
    assert cases
    for case in cases:
        assert case["expected"] == {"enabled": False, "reason": "prerequisite"}


def test_the_generator_serves_with_the_routes_own_function():
    """One function: the generator's values cannot differ from the route's."""
    assert generator.serve is flag_values.serve is route.serve


def test_every_local_operator_and_reason_is_exercised_locally(vectors):
    entries = {entry["key"]: entry for entry in vectors["ruleset"]["flags"]}
    operators = set()
    reasons = set()
    enabled = set()
    for case in vectors["cases"]:
        if not case["must_local"]:
            continue
        reasons.add(case["expected"]["reason"])
        enabled.add(case["expected"]["enabled"])
        entry = entries[case["flag"]]
        for rule in entry.get("rules") or []:
            operators |= _operators(rule["match"])
    assert operators == LAUNCH_LOCAL_OPERATORS
    assert reasons == {"targeting_rule", "rollout", "inactive"}
    assert enabled == {True, False}


def _operators(group) -> set:
    found = {condition["operator"] for condition in group["conditions"]}
    for child in group["groups"]:
        found |= _operators(child)
    return found


# ---------------------------------------------------------------------------
# A reference local evaluator, from the contract alone
# ---------------------------------------------------------------------------

DEFER = "DEFER"


class Reference:
    """The ruleset contract, implemented from the document in the file."""

    def __init__(self, vectors: Dict[str, Any]) -> None:
        self.ruleset = vectors["ruleset"]
        self.flags = {entry["key"]: entry for entry in self.ruleset["flags"]}
        self.whitespace = frozenset(vectors["whitespace_code_points"])
        self.max_safe = vectors["max_safe_integer"]
        self.local = frozenset(vectors["local_operators"])

    # -- values ------------------------------------------------------------

    def number(self, value: Any) -> bool:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
        return abs(value) <= self.max_safe  # inf and nan are not <= anything

    @staticmethod
    def well_formed(value: Any) -> bool:
        if isinstance(value, str):
            return not any(0xD800 <= ord(ch) <= 0xDFFF for ch in value)
        if isinstance(value, list):
            return all(Reference.well_formed(item) for item in value)
        if isinstance(value, dict):
            return all(
                Reference.well_formed(k) and Reference.well_formed(v)
                for k, v in value.items()
            )
        return True

    @staticmethod
    def flatten(context: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        flat: Dict[str, Any] = {}
        if not context:
            return flat

        def walk(node: Dict[str, Any], prefix: str) -> None:
            for key, value in node.items():
                full = prefix + key
                flat.setdefault(full, value)
                if isinstance(value, dict):
                    walk(value, full + ".")

        walk(context, "")
        for key, value in list(flat.items()):
            if "." in key or isinstance(value, dict):
                continue
            for prefix in ("user", "device", "app"):
                flat.setdefault(f"{prefix}.{key}", value)
        for key, value in list(flat.items()):
            head, dot, tail = key.partition(".")
            if dot and head in ("user", "device", "app") and tail and "." not in tail:
                flat.setdefault(tail, value)
        return flat

    # -- conditions --------------------------------------------------------

    def condition(self, condition: Dict[str, Any], flat: Dict[str, Any]):
        op = condition["operator"]
        rule = condition["value"]
        if op not in self.local:
            return DEFER
        if condition["attribute"] not in flat:
            return op == "is_null"
        value = flat[condition["attribute"]]
        if op in ("is_null", "is_not_null"):
            if value is None:
                empty = True
            elif isinstance(value, str):
                if any(ord(ch) in self.whitespace for ch in value):
                    return DEFER
                empty = value == ""
            elif isinstance(value, (list, dict)):
                empty = len(value) == 0
            else:
                empty = False
            return empty if op == "is_null" else not empty
        if value is None:
            return op == "neq"
        if op in ("contains", "not_contains", "starts_with", "ends_with"):
            if not isinstance(value, str):
                return DEFER
            return {
                "contains": rule in value,
                "not_contains": rule not in value,
                "starts_with": value.startswith(rule),
                "ends_with": value.endswith(rule),
            }[op]
        if op in ("eq", "neq", "in", "not_in"):
            items = rule if op in ("in", "not_in") else [rule]
            if isinstance(items[0], str):
                if not isinstance(value, str):
                    return DEFER
            elif not self.number(value):
                return DEFER
            hit = any(value == item for item in items)
            return hit if op in ("eq", "in") else not hit
        if not self.number(value):
            return DEFER
        return {
            "gt": value > rule,
            "gte": value >= rule,
            "lt": value < rule,
            "lte": value <= rule,
        }[op]

    def group(self, group: Dict[str, Any], flat: Dict[str, Any]):
        # Every condition and group is evaluated: no short-circuit.
        results = [self.condition(c, flat) for c in group["conditions"]]
        results += [self.group(g, flat) for g in group["groups"]]
        if any(result is DEFER for result in results):
            return DEFER
        if not results:
            return True
        if group["op"] == "and":
            return all(results)
        if group["op"] == "or":
            return any(results)
        return not all(results)

    # -- flags -------------------------------------------------------------

    @staticmethod
    def rollout(percentage: int, user_id: str, key: str) -> bool:
        if percentage <= 0:
            return False
        if percentage >= 100:
            return True
        digest = hashlib.md5(f"{user_id}:{key}".encode(), usedforsecurity=False)
        return int(digest.hexdigest(), 16) % 100 < percentage

    def evaluate(self, key: str, user_id: str, context: Optional[Dict[str, Any]]):
        if self.ruleset["schema"] != 1 or self.ruleset["bucketing"] != "md5-mod100-v1":
            return DEFER
        if not self.well_formed(user_id) or not self.well_formed(context):
            return DEFER
        entry = self.flags.get(key)
        if entry is None:
            return DEFER
        if not entry["active"]:
            return {"enabled": False, "reason": "inactive"}
        if entry["evaluation"] != "local":
            return DEFER
        flat = self.flatten(context)
        for rule in entry["rules"]:
            matched = self.group(rule["match"], flat)
            if matched is DEFER:
                return DEFER
            if matched:
                return {
                    "enabled": self.rollout(rule["rollout_percentage"], user_id, key),
                    "reason": "targeting_rule",
                }
        if entry["default_rule"] is not None:
            percentage = entry["default_rule"]["rollout_percentage"]
            return {
                "enabled": self.rollout(percentage, user_id, key),
                "reason": "targeting_rule",
            }
        return {
            "enabled": self.rollout(entry["rollout_percentage"], user_id, key),
            "reason": "rollout",
        }

    def value(self, key: str, answer: Dict[str, Any]) -> Any:
        """What the flag serves with *answer*, from its entry alone (#1497).

        An entry with no ``value_type`` is a boolean flag: its value is
        ``enabled``. Otherwise the on value when enabled, the off value when
        not -- read from the entry, so an entry missing the field it needs
        fails here.
        """
        entry = self.flags[key]
        if "value_type" not in entry:
            return answer["enabled"]
        return entry["on_value"] if answer["enabled"] else entry["off_value"]


def test_the_reference_evaluator_answers_exactly_the_must_local_cases(vectors):
    reference = Reference(vectors)
    wrong, missed, extra = [], [], []
    values = 0
    for case in vectors["cases"]:
        answer = reference.evaluate(case["flag"], case["user_id"], case["context"])
        if answer is DEFER:
            if case["must_local"]:
                missed.append(case["id"])
            continue
        if answer != case["expected"]:
            wrong.append((case["id"], answer, case["expected"]))
        if "expected_value" in case:
            values += 1
            value = reference.value(case["flag"], answer)
            if _json(value) != _json(case["expected_value"]):
                wrong.append((case["id"], value, case["expected_value"]))
        if not case["must_local"]:
            extra.append(case["id"])
    assert not wrong, f"{len(wrong)} local answers differ from the server: {wrong[:5]}"
    # Every value flag's must_local case was answered with its value: 13 per
    # value type (9 local, 2 inactive, 2 archived), and 4 of a flag with a
    # split (2 inactive, 2 archived).
    assert values == 43
    assert not missed, f"{len(missed)} must_local cases deferred: {missed[:10]}"
    assert not extra, f"{len(extra)} cases answered but not must_local: {extra[:10]}"
