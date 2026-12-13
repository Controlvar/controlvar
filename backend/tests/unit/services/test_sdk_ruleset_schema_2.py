"""
The ruleset builder's schema 2 (``build_ruleset(..., schema=2)``), without a
database: which flags it lists as local entries, what each carries, and every
reason one stays remote. The answers those entries give are
``test_sdk_ruleset_vectors_2.py``'s; the route is
``backend/tests/unit/api/test_sdk_ruleset_schema_parameter.py``'s.
"""

from __future__ import annotations

import json
import uuid

import pytest

from backend.app.core.flag_prerequisites import (
    MAX_DEPTH,
    MAX_REACH,
    NO_PREREQUISITES,
    ON,
    VALUE,
    PrerequisiteGraph,
    Requirement,
)
from backend.app.models import register_core_models
from backend.app.models.feature_flag import FeatureFlag, FeatureFlagStatus
from backend.app.services.sdk_ruleset import (
    RULESET_SCHEMA_2,
    SPLIT_BUCKETING,
    build_entries_2,
    build_flag_entry,
    build_ruleset,
    canonical_json,
)

pytestmark = pytest.mark.unit

register_core_models()

NAMESPACE = uuid.UUID("5e9a1c00-0000-4000-8000-000000002212")


def _flag(key, rules=None, rollout=100, status=FeatureFlagStatus.ACTIVE, **extra):
    return FeatureFlag(
        id=uuid.uuid5(NAMESPACE, key),
        key=key,
        name=key,
        status=status,
        rollout_percentage=rollout,
        targeting_rules=rules,
        **extra,
    )


def _string(key, **extra):
    return _flag(key, value_type="string", on_value="on", off_value="off", **extra)


def _on(key):
    return Requirement(uuid.uuid5(NAMESPACE, key), ON)


def _value(key, value):
    return Requirement(uuid.uuid5(NAMESPACE, key), VALUE, value)


def _graph(lists):
    """``{flag key: [Requirement]}`` as the edges' one read gives them."""
    return PrerequisiteGraph(
        requirements={
            uuid.uuid5(NAMESPACE, key): tuple(requirements)
            for key, requirements in lists.items()
        },
        served={},
    )


def _entries(flags, lists=None):
    graph = _graph(lists or {})
    return {e["key"]: e for e in build_entries_2(flags, graph)}


def _kind(entry):
    if not entry["active"]:
        return "inactive"
    return entry["evaluation"]


def _pro(value=None, rule_id="pro", priority=0):
    rule = {
        "id": rule_id,
        "priority": priority,
        "rollout_percentage": 100,
        "rule": {
            "operator": "and",
            "conditions": [{"attribute": "plan", "operator": "eq", "value": "pro"}],
        },
    }
    if value is not None:
        rule["value"] = value
    return rule


SPLIT = [
    {"value": "red", "weight": 50},
    {"value": "green", "weight": 0},
    {"value": "blue", "weight": 50},
]

#: A pattern rule (dashboard shape), which only the server evaluates.
PATTERN = {
    "logical_operator": "AND",
    "groups": [
        {
            "logical_operator": "AND",
            "conditions": [{"attribute": "email", "operator": "regex", "value": "^ab"}],
        }
    ],
}


# ---------------------------------------------------------------------------
# The document
# ---------------------------------------------------------------------------


def test_the_header_names_both_bucketing_functions():
    document = build_ruleset([_flag("a")], schema=2, prerequisites=NO_PREREQUISITES)
    assert {k: v for k, v in document.items() if k not in ("flags", "version")} == {
        "schema": 2,
        "bucketing": "md5-mod100-v1",
        "split_bucketing": "md5-mod100-split-v1",
    }
    assert SPLIT_BUCKETING == "md5-mod100-split-v1" and RULESET_SCHEMA_2 == 2


@pytest.mark.regression
def test_schema_1_is_the_document_it_was():
    """No schema 2 field reaches schema 1, whatever the flags carry."""
    flags = [
        _string("split", split=SPLIT),
        _string("ruled", rules={"rules": [_pro("pro-copy")]}),
        _flag("plain", rollout=30),
    ]
    document = build_ruleset(flags)
    assert set(document) == {"schema", "version", "bucketing", "flags"}
    assert document["schema"] == 1
    for entry in document["flags"]:
        assert not {"split", "prerequisites"} & set(entry), entry
        for rule in entry.get("rules") or []:
            assert "value" not in rule
    assert build_ruleset(flags) == build_ruleset(flags, frozenset(), schema=1)


@pytest.mark.regression
def test_the_two_formats_of_the_same_flags_never_share_a_version():
    """Boolean flags only, so every entry is the same in both: the version is
    over the header too, and a schema 1 ETag never answers a schema 2 poll."""
    flags = [_flag("a", rollout=30), _flag("b", status=FeatureFlagStatus.INACTIVE)]
    one = build_ruleset(flags)
    two = build_ruleset(flags, schema=2, prerequisites=NO_PREREQUISITES)
    assert one["flags"] == two["flags"]
    assert one["version"] != two["version"]


def test_schema_2_is_built_only_with_the_prerequisites():
    with pytest.raises(ValueError, match="prerequisites"):
        build_ruleset([_flag("a")], schema=2)
    with pytest.raises(ValueError, match="no ruleset schema 3"):
        build_ruleset([_flag("a")], schema=3)


# ---------------------------------------------------------------------------
# Splits and rules' own values
# ---------------------------------------------------------------------------


@pytest.mark.regression
def test_a_split_flag_is_local_with_its_split_in_stored_order():
    flag = _string("split", rollout=30, split=SPLIT)
    (entry,) = build_entries_2([flag], NO_PREREQUISITES)
    assert build_flag_entry(flag)["evaluation"] == "remote"
    assert entry == {
        "key": "split",
        "active": True,
        "evaluation": "local",
        "rollout_percentage": 30,
        "rules": [],
        "default_rule": None,
        "value_type": "string",
        "on_value": "on",
        "off_value": "off",
        "split": SPLIT,
    }


@pytest.mark.regression
def test_a_weight_is_written_as_a_whole_number():
    """A weight stored as 50.0 is written 50, as the server reads it."""
    stored = [
        {"value": v, "weight": float(w)} for v, w in (("a", 50), ("b", 0), ("c", 50))
    ]
    (entry,) = build_entries_2([_string("split", split=stored)], NO_PREREQUISITES)
    assert canonical_json(entry["split"]) == (
        '[{"value":"a","weight":50},{"value":"b","weight":0},{"value":"c","weight":50}]'
    )


@pytest.mark.regression
def test_a_rule_value_is_found_by_the_rules_id_not_its_place():
    """Stored first, tried second: the value goes to the rule it belongs to."""
    rules = {
        "rules": [
            _pro(5, rule_id="late", priority=5),
            {
                **_pro(rule_id="early", priority=1),
                "rule": {"operator": "and", "conditions": []},
            },
        ],
        "default_rule": {**_pro(7, rule_id="rest"), "rollout_percentage": 40},
    }
    (entry,) = build_entries_2(
        [_flag("ruled", rules=rules, value_type="number", on_value=1, off_value=2)],
        NO_PREREQUISITES,
    )
    assert [rule["id"] for rule in entry["rules"]] == ["early", "late"]
    assert "value" not in entry["rules"][0]
    assert entry["rules"][1]["value"] == 5
    assert entry["default_rule"] == {"id": "rest", "rollout_percentage": 40, "value": 7}


@pytest.mark.regression
@pytest.mark.parametrize(
    "value_type, on_value, off_value, value",
    [
        ("number", 1, 2, 0),
        ("string", "on", "off", ""),
        ("json", {"a": 1}, ["off"], []),
        ("json", {"a": 1}, ["off"], {}),
    ],
    ids=["zero", "empty-string", "empty-list", "empty-object"],
)
def test_a_value_that_reads_as_false_is_still_a_value(
    value_type, on_value, off_value, value
):
    flag = _flag(
        "ruled",
        rules={"rules": [_pro(value)]},
        value_type=value_type,
        on_value=on_value,
        off_value=off_value,
    )
    (entry,) = build_entries_2([flag], NO_PREREQUISITES)
    assert entry["evaluation"] == "local"
    assert "value" in entry["rules"][0]
    assert json.dumps(entry["rules"][0]["value"]) == json.dumps(value)


def test_a_dashboard_rule_value_is_its_one_rule():
    rules = {
        "logical_operator": "AND",
        "groups": [
            {
                "logical_operator": "AND",
                "conditions": [
                    {"attribute": "plan", "operator": "equals", "value": "pro"}
                ],
            }
        ],
        "value": "pro-copy",
    }
    (entry,) = build_entries_2([_string("ruled", rules=rules)], NO_PREREQUISITES)
    assert entry["rules"][0]["id"] == "dashboard"
    assert entry["rules"][0]["value"] == "pro-copy"


@pytest.mark.parametrize(
    "status", [FeatureFlagStatus.ACTIVE, FeatureFlagStatus.INACTIVE]
)
def test_a_boolean_flag_never_carries_a_split_or_a_rule_value(status):
    """Only a direct database write leaves either on a boolean flag, and the
    server reads neither: its entry is schema 1's."""
    flag = _flag("bool", rules={"rules": [_pro("x")]}, status=status, split=SPLIT)
    (entry,) = build_entries_2([flag], NO_PREREQUISITES)
    assert entry == build_flag_entry(flag)


def test_a_split_outside_the_rules_is_still_remote():
    flag = _string("split", split=SPLIT[:2])
    (entry,) = build_entries_2([flag], NO_PREREQUISITES)
    assert entry == {"key": "split", "active": True, "evaluation": "remote"}


def test_an_inactive_split_flag_is_the_entry_schema_1_gives_it():
    flag = _string("split", split=SPLIT, status=FeatureFlagStatus.ARCHIVED)
    (entry,) = build_entries_2([flag], NO_PREREQUISITES)
    assert (
        entry
        == build_flag_entry(flag)
        == {
            "key": "split",
            "active": False,
            "value_type": "string",
            "off_value": "off",
        }
    )


def test_a_pattern_flag_with_a_split_is_still_remote():
    (entry,) = build_entries_2(
        [_string("p", rules=PATTERN, split=SPLIT)], NO_PREREQUISITES
    )
    assert entry == {"key": "p", "active": True, "evaluation": "remote"}


# ---------------------------------------------------------------------------
# Prerequisites
# ---------------------------------------------------------------------------


@pytest.mark.regression
def test_a_flag_that_requires_others_is_local_with_them_sorted_by_key():
    flags = [
        _flag("needs"),
        _flag("b-req"),
        _string("a-req"),
        _flag("c-off", status=FeatureFlagStatus.INACTIVE),
    ]
    entries = _entries(
        flags, {"needs": [_on("c-off"), _value("a-req", "on"), _on("b-req")]}
    )
    assert entries["needs"]["evaluation"] == "local"
    assert entries["needs"]["prerequisites"] == [
        {"key": "a-req", "value": "on"},
        {"key": "b-req", "is": "on"},
        {"key": "c-off", "is": "on"},
    ]
    assert build_flag_entry(flags[0], True)["evaluation"] == "remote"


@pytest.mark.regression
def test_the_version_does_not_move_with_the_order_the_rows_are_read():
    flags = [_flag("needs"), _flag("x"), _flag("y"), _flag("z")]
    orders = [["x", "y", "z"], ["z", "x", "y"], ["y", "z", "x"]]
    versions = {
        build_ruleset(
            flags,
            schema=2,
            prerequisites=_graph({"needs": [_on(k) for k in order]}),
        )["version"]
        for order in orders
    }
    assert len(versions) == 1


@pytest.mark.regression
def test_prerequisites_beside_a_split_and_a_rule_value_keep_all_three():
    flag = _string("both", split=SPLIT, rules={"rules": [_pro("pro-copy")]})
    entries = _entries([flag, _flag("gate")], {"both": [_on("gate")]})
    entry = entries["both"]
    assert entry["evaluation"] == "local"
    assert entry["split"] == SPLIT
    assert entry["rules"][0]["value"] == "pro-copy"
    assert entry["prerequisites"] == [{"key": "gate", "is": "on"}]


@pytest.mark.regression
def test_a_field_is_there_only_when_the_flag_has_one():
    """Never an empty list: a flag without prerequisites or a split has no
    such key, and an inactive flag with prerequisites is schema 1's entry."""
    flags = [
        _flag("plain"),
        _string("valued"),
        _flag("off", status=FeatureFlagStatus.INACTIVE),
        _flag("gate"),
    ]
    entries = _entries(flags, {"off": [_on("gate")]})
    for key in ("plain", "valued", "gate"):
        assert not {"split", "prerequisites"} & set(entries[key]), entries[key]
        assert all("value" not in rule for rule in entries[key]["rules"])
    assert entries["off"] == {"key": "off", "active": False}


@pytest.mark.regression
def test_a_cycle_is_remote():
    flags = [_flag("a"), _flag("b"), _flag("c")]
    entries = _entries(flags, {"a": [_on("b")], "b": [_on("a")], "c": [_on("a")]})
    assert {key: _kind(e) for key, e in entries.items()} == {
        "a": "remote",
        "b": "remote",
        "c": "remote",
    }


@pytest.mark.regression
def test_a_chain_longer_than_the_limit_is_remote():
    """Three links are local; four are not, and only the first flag of the
    four is remote."""
    keys = [f"f{index}" for index in range(MAX_DEPTH + 2)]
    lists = {keys[i]: [_on(keys[i + 1])] for i in range(len(keys) - 1)}
    entries = _entries([_flag(k) for k in keys], lists)
    assert [_kind(entries[k]) for k in keys] == [
        "remote",
        "local",
        "local",
        "local",
        "local",
    ]


@pytest.mark.regression
def test_more_flags_reached_than_the_limit_is_remote():
    leaves = [f"leaf-{index:02d}" for index in range(MAX_REACH + 1)]
    flags = [_flag(k) for k in leaves] + [_flag("twenty"), _flag("twenty-one")]
    entries = _entries(
        flags,
        {
            "twenty": [_on(k) for k in leaves[:MAX_REACH]],
            "twenty-one": [_on(k) for k in leaves],
        },
    )
    assert _kind(entries["twenty"]) == "local"
    assert len(entries["twenty"]["prerequisites"]) == MAX_REACH
    assert entries["twenty-one"] == {
        "key": "twenty-one",
        "active": True,
        "evaluation": "remote",
    }


@pytest.mark.regression
def test_a_boolean_flag_required_by_value_is_left_to_the_server():
    entries = _entries(
        [_flag("needs"), _flag("bool")], {"needs": [_value("bool", True)]}
    )
    assert _kind(entries["needs"]) == "remote"


@pytest.mark.regression
@pytest.mark.parametrize(
    "requirement",
    [
        Requirement(uuid.uuid5(NAMESPACE, "req"), "not-a-kind"),
        Requirement(uuid.uuid5(NAMESPACE, "req"), VALUE, None),
        Requirement(uuid.uuid5(NAMESPACE, "req"), VALUE, 5),
        Requirement(uuid.uuid5(NAMESPACE, "req"), VALUE, 10**400),
        Requirement(uuid.uuid5(NAMESPACE, "req"), VALUE, float("inf")),
    ],
    ids=["unknown-kind", "null", "wrong-type", "huge", "infinite"],
)
def test_a_requirement_a_local_sdk_cannot_answer_as_the_server_is_remote(requirement):
    flags = [_flag("needs"), _string("req")]
    graph = PrerequisiteGraph(
        requirements={uuid.uuid5(NAMESPACE, "needs"): (requirement,)}, served={}
    )
    entries = {e["key"]: e for e in build_entries_2(flags, graph)}
    assert entries["needs"] == {"key": "needs", "active": True, "evaluation": "remote"}
    # The document still serialises: no value outside the rules reaches it.
    canonical_json(build_ruleset(flags, schema=2, prerequisites=graph))


@pytest.mark.regression
def test_a_flag_that_is_not_in_the_document_is_remote():
    entries = _entries([_flag("needs")], {"needs": [_on("gone")]})
    assert _kind(entries["needs"]) == "remote"


@pytest.mark.regression
def test_a_remote_prerequisite_makes_every_flag_above_it_remote():
    flags = [
        _flag("pattern", rules=PATTERN),
        _flag("above"),
        _flag("top"),
        _flag("beside"),
    ]
    entries = _entries(
        flags,
        {"above": [_on("pattern")], "top": [_on("above")], "beside": [_on("top")]},
    )
    assert [_kind(entries[k]) for k in ("pattern", "above", "top", "beside")] == [
        "remote",
        "remote",
        "remote",
        "remote",
    ]


def test_an_off_prerequisite_is_followed_no_further():
    """An inactive flag answers off whatever it requires, as the server
    answers it: what it requires does not make its dependents remote."""
    flags = [_flag("needs"), _flag("off", status=FeatureFlagStatus.INACTIVE)]
    entries = _entries(flags, {"needs": [_on("off")], "off": [_on("gone")]})
    assert _kind(entries["needs"]) == "local"
    assert entries["off"] == {"key": "off", "active": False}


@pytest.mark.regression
def test_a_long_chain_written_by_sql_is_bounded():
    """2,000 flags, each requiring the next: the builder neither recurses nor
    reads the whole chain for each flag. The last four (three links and the
    flag at the end) are local; every other one is past the limit."""
    count = 2000
    keys = [f"chain-{index:04d}" for index in range(count)]
    lists = {keys[i]: [_on(keys[i + 1])] for i in range(count - 1)}
    entries = _entries([_flag(k) for k in keys], lists)
    kinds = [_kind(entries[k]) for k in keys]
    assert kinds[-(MAX_DEPTH + 1) :] == ["local"] * (MAX_DEPTH + 1)
    assert set(kinds[: -(MAX_DEPTH + 1)]) == {"remote"}
    # A cycle through all of them: every one is remote.
    lists[keys[-1]] = [_on(keys[0])]
    entries = _entries([_flag(k) for k in keys], lists)
    assert {_kind(e) for e in entries.values()} == {"remote"}
