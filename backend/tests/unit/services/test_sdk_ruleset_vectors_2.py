"""
``tests/sdk-contract/ruleset-vectors-2.json``: current, pinned, and coherent.

The corpus of ``ruleset-vectors.json`` plus the flags only ruleset schema 2
needs, with the schema 2 ruleset (``GET /api/v1/sdk/ruleset?schema=2``) and
the server's answer to every case.

* **Drift.** Regenerated in-process (``--schema 2``) and compared byte for
  byte; no shell, no ``.git``.
* **Anti-vacuity.** The counts are pinned, and so are, by hand, the flags
  schema 2 lists as local entries that schema 1 lists as remote ones: a
  builder that keeps one of them remote (as safe as it looks) passes every
  count it generated, and fails here.
* **Coherence.** A reference evaluator, written from the schema 2 contract and
  reading only the ``ruleset`` in the file, answers exactly the ``must_local``
  cases, each with the server's ``{enabled, reason}`` and value.
* **What the first file holds is unchanged here**: every flag and case of
  ``ruleset-vectors.json`` is in this file with the same stored row and the
  same answer. That file's own digests and drift test are
  ``test_sdk_ruleset_vectors.py``'s.
"""

from __future__ import annotations

import difflib
import hashlib
import json
from typing import Any, Dict, Optional

import pytest

from backend.app.services import sdk_ruleset
from backend.scripts import generate_ruleset_vectors as generator
from backend.tests.unit.services.test_sdk_ruleset_vectors import DEFER, Reference

pytestmark = pytest.mark.unit

#: Pinned. A change here is a change to what an evaluator of schema 2 must
#: answer locally: regenerate with ``--schema 2`` and say why.
EXPECTED_COUNTS = {"flags": 236, "cases": 2806, "must_local": 1851}

#: Written from the contract, not read from the generator: the active flags of
#: ``ruleset-vectors.json`` that schema 1 lists as remote only because of a
#: split, a rule's own value or prerequisites, which schema 2 lists as local.
MADE_LOCAL = {
    # A split, or a rule's own value.
    "split-string",
    "split-string-30",
    "split-rule",
    "split-zero-weight",
    "split-number",
    "split-json",
    "rule-value",
    "rule-value-split",
    "rule-value-half",
    # Prerequisites, each reaching only local or inactive flags, at most
    # three links deep.
    "prereq-on",
    "prereq-on-zero",
    "prereq-on-inactive",
    "prereq-two",
    "prereq-value-split",
    "prereq-value-number",
    "prereq-value-rule",
    "prereq-off-value-inactive",
    "prereq-off-value-archived",
    "prereq-off-value-rollout",
    "prereq-rules",
    "prereq-string",
    "prereq-chain-c",
    "prereq-chain-b",
    "prereq-chain-a",
    "prereq-diamond",
}

#: The flags only this file holds, and what schema 2 makes of each: local,
#: remote (with the reason) or inactive. Also from the contract.
SCHEMA_2_ONLY = {
    "s2-cycle-a": "remote",  # a cycle
    "s2-cycle-b": "remote",
    "s2-requires-cycle": "remote",  # a cycle below it
    "s2-depth-a": "remote",  # four links
    "s2-depth-b": "local",
    "s2-depth-c": "local",
    "s2-depth-d": "local",
    "s2-reach-20": "local",
    "s2-reach-21": "remote",  # 21 flags reached
    "s2-bool-by-value": "remote",  # a boolean flag required by value
    "s2-missing": "remote",  # a flag that is not there
    "s2-requires-regex": "remote",  # a remote flag required
    "s2-requires-remote-chain": "remote",  # ...and above it
    "s2-serves-on": "local",
    "s2-value-on": "local",
    "s2-is-on": "local",
    "s2-json-one": "local",
    "s2-requires-true": "local",
    "s2-requires-one": "local",
    "s2-split-number-40": "local",
    "s2-prereq-split": "local",
    "s2-prereq-json-rule": "local",
    "s2-number-rule-zero": "local",
    "s2-rule-value-by-id": "local",
    "s2-string-rule-empty": "local",
    "s2-requires-gt": "local",
    "s2-inactive-dependent": "inactive",
    **{f"s2-leaf-{index:02d}": "local" for index in range(1, 22)},
}


@pytest.fixture(scope="module")
def committed_text() -> str:
    assert generator.VECTORS_2_PATH.exists(), (
        "tests/sdk-contract/ruleset-vectors-2.json is missing; run "
        "`python -m backend.scripts.generate_ruleset_vectors --schema 2`"
    )
    return generator.VECTORS_2_PATH.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def vectors(committed_text) -> Dict[str, Any]:
    return json.loads(committed_text)


@pytest.fixture(scope="module")
def vectors_1() -> Dict[str, Any]:
    return json.loads(generator.VECTORS_PATH.read_text(encoding="utf-8"))


def _entries(document) -> Dict[str, Dict[str, Any]]:
    return {entry["key"]: entry for entry in document["ruleset"]["flags"]}


def _kind(entry: Dict[str, Any]) -> str:
    return entry["evaluation"] if entry["active"] else "inactive"


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True)


# ---------------------------------------------------------------------------
# Drift and pins
# ---------------------------------------------------------------------------


def test_the_committed_vectors_are_what_the_server_generates(committed_text):
    generated = generator.render(generator.build_vectors_2())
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
            "tests/sdk-contract/ruleset-vectors-2.json no longer matches what the "
            "server answers. If the change is intended, run `python -m "
            "backend.scripts.generate_ruleset_vectors --schema 2` and commit the "
            "file.\n" + diff
        )


def test_the_counts_are_pinned(vectors):
    cases = vectors["cases"]
    recount = {
        "flags": len(vectors["stored_flags"]),
        "cases": len(cases),
        "must_local": sum(1 for case in cases if case["must_local"]),
    }
    assert recount == vectors["counts"] == EXPECTED_COUNTS


def test_the_header_names_the_contract(vectors, vectors_1):
    assert vectors["schema"] == sdk_ruleset.RULESET_SCHEMA_2 == 2
    assert vectors["bucketing"] == "md5-mod100-v1"
    assert vectors["split_bucketing"] == sdk_ruleset.SPLIT_BUCKETING
    assert sdk_ruleset.SPLIT_BUCKETING == "md5-mod100-split-v1"
    for field in ("local_operators", "max_safe_integer", "whitespace_code_points"):
        assert vectors[field] == vectors_1[field], field
    ruleset = vectors["ruleset"]
    assert set(ruleset) == {
        "schema",
        "version",
        "bucketing",
        "split_bucketing",
        "flags",
    }
    content = {k: v for k, v in ruleset.items() if k != "version"}
    assert ruleset["version"] == sdk_ruleset.ruleset_version(content)
    assert (ruleset["schema"], ruleset["split_bucketing"]) == (2, "md5-mod100-split-v1")


def test_what_the_first_file_holds_is_unchanged_here(vectors, vectors_1):
    """The same stored rows and the same server answers; only an entry's
    class, and so ``must_local``, may differ."""
    stored = {flag["key"]: flag for flag in vectors["stored_flags"]}
    for flag in vectors_1["stored_flags"]:
        assert stored[flag["key"]] == flag
    cases = {case["id"]: case for case in vectors["cases"]}
    for case in vectors_1["cases"]:
        mine = cases[case["id"]]
        for field in ("flag", "user_id", "context", "expected"):
            assert mine[field] == case[field], (case["id"], field)
        assert _json(mine.get("expected_value")) == _json(case.get("expected_value"))
    assert set(stored) - {f["key"] for f in vectors_1["stored_flags"]} == set(
        SCHEMA_2_ONLY
    )


@pytest.mark.regression
def test_the_flags_schema_2_makes_local_are_these(vectors, vectors_1):
    """From the contract, by hand: remote in schema 1, local in schema 2, and
    every other flag of the first file the very entry it has there."""
    first, second = _entries(vectors_1), _entries(vectors)
    made_local = {
        key
        for key in first
        if _kind(first[key]) == "remote" and _kind(second[key]) == "local"
    }
    assert made_local == MADE_LOCAL
    for key in set(first) - MADE_LOCAL:
        assert second[key] == first[key], key
    assert {key: _kind(second[key]) for key in SCHEMA_2_ONLY} == SCHEMA_2_ONLY


# ---------------------------------------------------------------------------
# What a local entry carries
# ---------------------------------------------------------------------------


@pytest.mark.regression
def test_each_field_is_there_only_when_the_flag_has_one(vectors):
    """A local entry carries ``split`` exactly when its flag has a split (a
    string, number or json flag), ``prerequisites`` exactly when it requires
    another flag, a rule's ``value`` exactly when that rule has one: never an
    empty list. A remote or inactive entry carries none of them."""
    stored = {flag["key"]: flag for flag in vectors["stored_flags"]}
    for entry in vectors["ruleset"]["flags"]:
        flag = stored[entry["key"]]
        local = entry["active"] and entry["evaluation"] == "local"
        assert ("split" in entry) is (local and "split" in flag), entry["key"]
        assert ("prerequisites" in entry) is (local and "prerequisites" in flag), entry[
            "key"
        ]
        for field in ("split", "prerequisites"):
            if field in entry:
                assert entry[field], (entry["key"], field)
        if not local:
            assert not {"split", "prerequisites", "rules"} & set(entry), entry


@pytest.mark.regression
def test_prerequisites_are_sorted_by_key_and_name_one_requirement_each(vectors):
    for entry in vectors["ruleset"]["flags"]:
        prerequisites = entry.get("prerequisites", [])
        keys = [p["key"] for p in prerequisites]
        assert keys == sorted(keys) and len(set(keys)) == len(keys), entry["key"]
        for prerequisite in prerequisites:
            assert set(prerequisite) in ({"key", "is"}, {"key", "value"}), prerequisite
            assert prerequisite.get("is", "on") == "on"


#: Exact entries, written from the contract: weights as whole numbers, rule
#: values by id, and values that read as false.
EXACT = {
    "s2-split-number-40": {
        "split": [
            {"value": 0, "weight": 40},
            {"value": 7, "weight": 30},
            {"value": -3.5, "weight": 30},
        ],
        "rollout_percentage": 40,
    },
    "s2-number-rule-zero": {"rules": [("dashboard", 0)]},
    "s2-string-rule-empty": {
        "rules": [("dashboard", "")],
        "prerequisites": [{"key": "rollout-25", "is": "on"}],
    },
    "s2-prereq-json-rule": {
        "rules": [("pro", [])],
        "default_rule": ("rest", {}),
        "prerequisites": [{"key": "rollout-50", "is": "on"}],
    },
    "s2-rule-value-by-id": {"rules": [("early", None), ("late", 5)]},
    "rule-value-split": {"rules": [("pro", 99), ("team", None)]},
    "rule-value-half": {
        "rules": [("half", {"tier": "pro"})],
        "default_rule": ("everyone", ["everyone"]),
    },
    "s2-requires-true": {"prerequisites": [{"key": "s2-json-one", "value": [True]}]},
    "s2-value-on": {"prerequisites": [{"key": "s2-serves-on", "value": "on"}]},
    "s2-is-on": {"prerequisites": [{"key": "s2-serves-on", "is": "on"}]},
    "prereq-diamond": {
        "prerequisites": [
            {"key": "prereq-chain-c", "is": "on"},
            {"key": "prereq-on", "is": "on"},
        ]
    },
}


def _rule_value(rule):
    return rule["value"] if "value" in rule else None


@pytest.mark.regression
@pytest.mark.parametrize("key", sorted(EXACT))
def test_these_entries_carry_exactly_this(vectors, key):
    entry = _entries(vectors)[key]
    want = EXACT[key]
    if "split" in want:
        # As JSON text: 40 is not 40.0.
        assert json.dumps(entry["split"]) == json.dumps(want["split"])
        assert entry["rollout_percentage"] == want["rollout_percentage"]
    if "rules" in want:
        got = [(rule["id"], _rule_value(rule)) for rule in entry["rules"]]
        assert _json(got) == _json(want["rules"])
        for (rule_id, value), rule in zip(want["rules"], entry["rules"]):
            assert ("value" in rule) is (value is not None), (key, rule_id)
    if "default_rule" in want:
        rule = entry["default_rule"]
        assert _json((rule["id"], rule["value"])) == _json(want["default_rule"])
    if "prerequisites" in want:
        assert _json(entry["prerequisites"]) == _json(want["prerequisites"])


@pytest.mark.regression
def test_every_value_of_a_local_split_reaches_some_user_locally(vectors):
    """Below 100% too: the split's bucket is not the rollout's, so a flag on
    for 30% or 40% of the users still serves each value of weight above 0."""
    stored = {flag["key"]: flag for flag in vectors["stored_flags"]}
    checked = []
    for entry in vectors["ruleset"]["flags"]:
        if "split" not in entry:
            continue
        served = {
            _json(case["expected_value"])
            for case in vectors["cases"]
            if case["flag"] == entry["key"] and case["must_local"]
        }
        wanted = {_json(p["value"]) for p in entry["split"] if p["weight"]}
        assert wanted <= served, (entry["key"], wanted - served)
        if stored[entry["key"]]["rollout_percentage"] < 100:
            checked.append(entry["key"])
    assert sorted(checked) == ["s2-split-number-40", "split-rule", "split-string-30"]


# ---------------------------------------------------------------------------
# A reference evaluator of schema 2, from the contract alone
# ---------------------------------------------------------------------------


def json_equal(a: Any, b: Any) -> bool:
    """Two JSON values equal as PostgreSQL's jsonb holds them: 3 is 3.0, true
    is not 1, objects by keys, arrays in order. Written here, not imported."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a is b
    if isinstance(a, (int, float)) or isinstance(b, (int, float)):
        return isinstance(a, (int, float)) and isinstance(b, (int, float)) and a == b
    if isinstance(a, str) or isinstance(b, str):
        return isinstance(a, str) and isinstance(b, str) and a == b
    if isinstance(a, list) or isinstance(b, list):
        return (
            isinstance(a, list)
            and isinstance(b, list)
            and len(a) == len(b)
            and all(json_equal(x, y) for x, y in zip(a, b))
        )
    if isinstance(a, dict) or isinstance(b, dict):
        return (
            isinstance(a, dict)
            and isinstance(b, dict)
            and a.keys() == b.keys()
            and all(json_equal(a[k], b[k]) for k in a)
        )
    return a is None and b is None


class Reference2(Reference):
    """Schema 2, implemented from the document in the file. Schema 1's
    conditions, groups, context flattening and rollout, plus prerequisites,
    the split and rules' own values. An answer carries its ``value``."""

    #: Links followed at most, as the contract allows.
    MAX_LINKS = 3

    def evaluate(self, key: str, user_id: str, context: Optional[Dict[str, Any]]):
        answer = self.answer(key, user_id, context, 0)
        if answer is DEFER:
            return DEFER
        return {"enabled": answer["enabled"], "reason": answer["reason"]}

    def answer(self, key, user_id, context, links):
        ruleset = self.ruleset
        if (
            ruleset["schema"] != 2
            or ruleset["bucketing"] != "md5-mod100-v1"
            or ruleset.get("split_bucketing") != "md5-mod100-split-v1"
        ):
            return DEFER
        if not self.well_formed(user_id) or not self.well_formed(context):
            return DEFER
        entry = self.flags.get(key)
        if entry is None:
            return DEFER
        if not entry["active"]:
            return self.served(entry, key, user_id, False, "inactive")
        if entry["evaluation"] != "local":
            return DEFER
        for requirement in entry.get("prerequisites", []):
            if links + 1 > self.MAX_LINKS:
                return DEFER
            required = self.answer(requirement["key"], user_id, context, links + 1)
            if required is DEFER:
                return DEFER
            if "is" in requirement:
                met = required["enabled"] is True
            else:
                met = required["enabled"] is True and json_equal(
                    required["value"], requirement["value"]
                )
            if not met:
                return self.served(entry, key, user_id, False, "prerequisite")
        flat = self.flatten(context)
        for rule in entry["rules"]:
            matched = self.group(rule["match"], flat)
            if matched is DEFER:
                return DEFER
            if matched:
                enabled = self.rollout(rule["rollout_percentage"], user_id, key)
                return self.served(entry, key, user_id, enabled, "targeting_rule", rule)
        rule = entry["default_rule"]
        if rule is not None:
            enabled = self.rollout(rule["rollout_percentage"], user_id, key)
            return self.served(entry, key, user_id, enabled, "targeting_rule", rule)
        enabled = self.rollout(entry["rollout_percentage"], user_id, key)
        return self.served(entry, key, user_id, enabled, "rollout")

    def served(self, entry, key, user_id, enabled, reason, rule=None):
        if "value_type" not in entry:
            value = enabled
        elif not enabled:
            value = entry["off_value"]
        elif rule is not None and "value" in rule:
            value = rule["value"]
        elif "split" in entry:
            value = self.split_value(entry["split"], user_id, key)
        else:
            value = entry["on_value"]
        return {"enabled": enabled, "reason": reason, "value": value}

    @staticmethod
    def split_value(split, user_id: str, key: str) -> Any:
        digest = hashlib.md5(f"{user_id}:{key}:split".encode(), usedforsecurity=False)
        bucket = int(digest.hexdigest(), 16) % 100
        below = 0
        for part in split:
            below += part["weight"]
            if bucket < below:
                return part["value"]
        raise AssertionError(f"{key}: the weights add up to {below}")


def test_the_reference_evaluator_answers_exactly_the_must_local_cases(vectors):
    reference = Reference2(vectors)
    wrong, missed, extra = [], [], []
    values = 0
    for case in vectors["cases"]:
        answer = reference.answer(case["flag"], case["user_id"], case["context"], 0)
        if answer is DEFER:
            if case["must_local"]:
                missed.append(case["id"])
            continue
        shown = {"enabled": answer["enabled"], "reason": answer["reason"]}
        if shown != case["expected"]:
            wrong.append((case["id"], shown, case["expected"]))
        if "expected_value" in case:
            values += 1
            if _json(answer["value"]) != _json(case["expected_value"]):
                wrong.append((case["id"], answer["value"], case["expected_value"]))
        if not case["must_local"]:
            extra.append(case["id"])
    assert not wrong, f"{len(wrong)} local answers differ from the server: {wrong[:5]}"
    assert not missed, f"{len(missed)} must_local cases deferred: {missed[:10]}"
    assert not extra, f"{len(extra)} cases answered but not must_local: {extra[:10]}"
    # Every must_local case of a string, number or json flag was answered with
    # its value.
    assert values == sum(
        1
        for case in vectors["cases"]
        if case["must_local"] and "expected_value" in case
    )
    assert values == 332


def test_each_reason_is_answered_locally(vectors):
    reasons = {
        case["expected"]["reason"] for case in vectors["cases"] if case["must_local"]
    }
    assert reasons == {"targeting_rule", "rollout", "inactive", "prerequisite"}


def test_the_reference_compares_values_as_jsonb_does():
    assert json_equal(3, 3.0) and json_equal([1], [1.0])
    assert not json_equal(True, 1) and not json_equal([1], [True])
    assert not json_equal({"a": 1}, {"a": 1, "b": 2}) and not json_equal("1", 1)
    assert json_equal(None, None) and not json_equal(None, 0)
