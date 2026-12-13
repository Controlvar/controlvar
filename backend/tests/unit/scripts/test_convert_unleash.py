"""
``python -m backend.scripts.convert_flags unleash`` (#2216, beta).

The fixtures (``fixtures/unleash/{production,staging}.json``) are answers of
Unleash's client API written for these tests: one feature for each way a
feature is converted, warned or not converted. Production names its segments
by id; staging has them copied into its strategies, as the server sends them
to an SDK that does not read segments. Most tests run the command in this
process; the ones about what a shell sees run it as a subprocess.
"""

from __future__ import annotations

import copy
import json
import socket
import uuid
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock

import pytest

from backend.app.core.pattern_match import MAX_REGEX_INPUT
from backend.app.core.targeting_adapter import MAX_REGEX_CONDITIONS
from backend.app.services.flag_document import validate_document
from backend.scripts import convert_flags, convert_unleash
from backend.scripts.convert_unleash import FIXED_WARNING, segment_id, user_ids
from backend.tests.unit.scripts.test_convert_flags import (
    BIDI,
    Converted,
    Counting,
    _bare_environment,
    _measured,
    invoke,
    invoke_process,
    write,
)

FIXTURES = Path(__file__).parent / "fixtures" / "unleash"
PRODUCTION = FIXTURES / "production.json"
STAGING = FIXTURES / "staging.json"
SOURCE = "demo-unleash"
ARGS = [
    "unleash",
    "--source",
    SOURCE,
    "--production",
    str(PRODUCTION),
    "--staging",
    str(STAGING),
]


def answer(
    features: List[Any], segments: Optional[List[Any]] = None, **more: Any
) -> Dict[str, Any]:
    """A client API answer."""
    found: Dict[str, Any] = {"version": 2, "features": features, **more}
    if segments is not None:
        found["segments"] = segments
    return found


def feature(name: str = "f", strategies: Optional[List[Any]] = None, **fields: Any):
    return {
        "name": name,
        "enabled": True,
        "strategies": [{"name": "default"}] if strategies is None else strategies,
        **fields,
    }


def strategy(name: str = "default", *constraints: Any, **fields: Any):
    found = {"name": name, "constraints": list(constraints), **fields}
    return found


def constraint(context: str, operator: str, *values: str, **fields: Any):
    return {
        "contextName": context,
        "operator": operator,
        "values": list(values),
        **fields,
    }


def single(context: str, operator: str, value: str, **fields: Any):
    return {"contextName": context, "operator": operator, "value": value, **fields}


def run(
    tmp_path: Path, data: Dict[str, Any], source: str = "p"
) -> Tuple[int, Dict[str, Any], str]:
    """The command on one production file: its exit code, the document (or
    ``{}``) and stderr."""
    path = write(tmp_path / f"{source}.json", data)
    code, out, err = invoke(["unleash", "--source", source, "--production", path])
    return code, (json.loads(out) if out else {}), err


def refused(document: Dict[str, Any]) -> Dict[str, str]:
    return {
        note["key"]: note["reason"]
        for note in document["conversion"]["not_converted"]
        if note["kind"] == "flag"
    }


def by_key(document: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {flag["key"]: flag for flag in document["flags"]}


@pytest.fixture(scope="module")
def converted() -> Dict[str, Any]:
    code, out, err = invoke(ARGS)
    assert code == 0, err
    return {"document": json.loads(out), "bytes": out, "stderr": err}


# --- the fixtures, converted ------------------------------------------------

#: The fixtures' features, by outcome.
CONVERTED = {
    "beta-users",
    "country-gate",
    "default-on",
    "everyone-on",
    "half-rollout",
    "needs-default",
    "not-blocked",
    "not-free",
    "not-staff",
    "numbers",
    "rollout-then-everyone",
    "segment-dedupe",
    "segment-gate",
    "staff-ids",
    "sticky-tenant",
    "strings",
    "switched-off",
    "targeted-rollout",
    "versions",
    "zero-only",
    "zero-then-default",
}
WARNED = {
    "impressions",
    "pattern-gate",
    "random-rollout",
    "tenant-rollout",
    "with-disabled",
}
NOT_CONVERTED = {
    "Checkout.V2",
    "all-disabled",
    "bad-number",
    "bad-rollout",
    "bad-version",
    "blank-value",
    "case-insensitive",
    "cidr-gate",
    "date-gate",
    "depends-chain",
    "depends-differ",
    "depends-missing",
    "depends-off",
    "depends-variant",
    "environment-field",
    "future-field",
    "inverted-prefix",
    "legacy-rollout",
    "listed-twice",
    "lookbehind-pattern",
    "missing-segment",
    "no-strategies",
    "partial-first",
    "production-only",
    "remote-address",
    "session-sticky",
    "staging-only",
    "strategy-variants",
    "unknown-operator",
    "user-pattern",
    "with-variants",
}
#: Each kind of source item's outcomes: flags, strategies and their own
#: constraints.
OUTCOMES = {
    "flag": {"converted": 21, "warned": 5, "dropped": 0, "not_converted": 31},
    "strategy": {"converted": 44, "warned": 6, "dropped": 7, "not_converted": 61},
    "constraint": {"converted": 34, "warned": 2, "dropped": 5, "not_converted": 26},
}


def test_the_fixtures_convert_to_a_document_the_import_reads(converted):
    document = converted["document"]
    assert validate_document(document, known_flags=()) == []
    assert document["format"] == "controlvar-flags"
    assert document["format_version"] == 1
    assert document["source"]["tool"] == "unleash"
    assert document["bucketing"] == {"rollout": "unleash", "split": "unleash"}
    for flag in document["flags"]:
        assert (flag["value_type"], flag["on_value"], flag["off_value"]) == (
            "boolean",
            True,
            False,
        )


def test_every_flag_is_converted_warned_or_noted(converted):
    document = converted["document"]
    warned = {w["key"] for w in document["conversion"]["warnings"][1:]}
    assert set(by_key(document)) == CONVERTED | WARNED
    assert warned - {SOURCE} == WARNED
    assert set(refused(document)) == NOT_CONVERTED


def _source_counts(*files: Path) -> Counter:
    """Each kind of item in the files: features by name, every strategy and
    every strategy's own constraints."""
    counts: Counter = Counter()
    names = set()
    for path in files:
        for raw in json.loads(path.read_text(encoding="utf-8"))["features"]:
            names.add(raw["name"])
            for found in raw.get("strategies", []):
                counts["strategy"] += 1
                counts["constraint"] += len(found.get("constraints", []))
    counts["flag"] = len(names)
    return counts


def test_every_item_is_counted_once(monkeypatch):
    """Each feature, strategy and constraint of the fixtures is converted,
    converted with a warning, dropped or not converted: once."""
    seen = {}
    real = convert_unleash.convert

    def spy(*args, **kwargs):
        seen["conversion"] = real(*args, **kwargs)
        return seen["conversion"]

    monkeypatch.setattr(convert_unleash, "convert", spy)
    code, _, err = invoke(ARGS)
    assert code == 0, err
    tally = seen["conversion"].tally
    source = _source_counts(PRODUCTION, STAGING)
    for kind, outcomes in OUTCOMES.items():
        found = {
            outcome: tally.counts[(kind, outcome)]
            for outcome in ("converted", "warned", "dropped", "not_converted")
        }
        assert found == outcomes, kind
        assert sum(found.values()) == source[kind], kind


def test_a_name_is_never_rewritten(converted):
    document = converted["document"]
    assert "Checkout.V2" in refused(document)
    assert "rename it in Unleash" in refused(document)["Checkout.V2"]
    assert "no dots or capitals" in refused(document)["Checkout.V2"]
    assert not any(
        flag["key"].lower().replace(".", "-") == "checkout-v2"
        for flag in document["flags"]
    )


def test_a_flag_is_named_by_its_key(converted):
    for flag in converted["document"]["flags"]:
        assert flag["name"] == flag["key"]
        assert flag["description"] is None and flag["tags"] is None


def test_the_fixed_warning_comes_first(converted):
    warnings = converted["document"]["conversion"]["warnings"]
    assert warnings[0] == {"key": SOURCE, "warning": FIXED_WARNING}
    assert converted["stderr"].splitlines()[0] == FIXED_WARNING
    for words in (
        "no descriptions or tags",
        "name is its key",
        "Percentages place users differently than Unleash did",
        "a list, a number, or true or false",
        "a v before it (v1.2.3)",
        "fewer than three parts, such as 2.1, is read by neither",
        "0x10, 1_000 or inf",
        "with a user, device or app prefix",
        "or the same name in properties",
    ):
        assert words in FIXED_WARNING
    assert "No development file was given" in converted["stderr"]


def test_an_environment_comes_from_its_option(tmp_path):
    """A file is the environment its option names, whatever it is called."""
    on = answer([feature("x")])
    off = answer([feature("x", enabled=False)])
    named_staging = write(tmp_path / "staging.json", on)
    named_production = write(tmp_path / "production.json", off)
    code, out, err = invoke(
        [
            "unleash",
            "--source",
            "p",
            "--production",
            named_staging,
            "--staging",
            named_production,
        ]
    )
    assert code == 0, err
    environments = json.loads(out)["flags"][0]["environments"]
    assert environments["production"]["is_active"] is True
    assert environments["staging"]["is_active"] is False
    assert environments["development"]["is_active"] is False


def test_list_ids_name_the_source(tmp_path):
    """Two Unleash instances with the same features never share a list's
    id; one converted twice keeps them. The ids, recomputed, are pinned for
    each form of segments."""
    data = answer([feature("x", [strategy("userWithId", parameters={"userIds": "a"})])])
    first = run(tmp_path, data, "one")[1]["segments"][0]["id"]
    again = run(tmp_path, data, "one")[1]["segments"][0]["id"]
    other = run(tmp_path, data, "two")[1]["segments"][0]["id"]
    assert first == again != other
    assert first == segment_id(
        "one", "production", "flag", "x", "strategy", "0", "user-ids"
    )
    # A list's id names its strategy's place: reordering gives new ids.
    users = strategy("userWithId", parameters={"userIds": "a"})
    reordered = answer(
        [feature("x", [strategy("default", constraint("p", "IN", "q")), users])]
    )
    moved = run(tmp_path, reordered, "one")[1]["segments"][0]["id"]
    assert moved == segment_id(
        "one", "production", "flag", "x", "strategy", "1", "user-ids"
    )
    assert moved != first


def test_the_list_ids_are_the_recipe(converted):
    ids = {segment["id"] for segment in converted["document"]["segments"]}
    namespace = uuid.UUID("0cf90063-d5d4-4dea-b059-f2fe5f10abde")
    for name, pinned in (
        (
            "unleash/demo-unleash/production/flag/beta-users/strategy/0/user-ids",
            "bea4c830-730e-5389-8d3a-e173afc87a11",
        ),
        (
            # The segments named by id: userId's list comes from segment 2.
            "unleash/demo-unleash/production/flag/segment-gate/strategy/0/constraint/0",
            "eaca6a8c-74bd-569b-8d9f-a6b392f02cf0",
        ),
        (
            # The segments copied into the strategy, in another order.
            "unleash/demo-unleash/staging/flag/segment-gate/strategy/0/constraint/0",
            "04e6c889-2579-5465-a045-517d48d2448e",
        ),
    ):
        assert str(uuid.uuid5(namespace, name)) == pinned
        assert pinned in ids


def _copied_into_strategies(data: Dict[str, Any]) -> Dict[str, Any]:
    """*data* as Unleash's server sends it to an SDK that does not read
    segments: each named segment's constraints copied after the strategy's
    own, in the opposite order, one of them twice, and no segments list."""
    inline = copy.deepcopy(data)
    segments = {s["id"]: s["constraints"] for s in inline.pop("segments")}
    for found in inline["features"]:
        for raw in found.get("strategies", []):
            named = raw.pop("segments", [])
            if not named:
                continue
            missing = [sid for sid in named if sid not in segments]
            if missing:
                # The server sends a segment it holds; keep the reference.
                raw["segments"] = missing
                continue
            copied = [c for sid in reversed(named) for c in reversed(segments[sid])]
            raw["constraints"] = [*raw.get("constraints", []), *copied, copied[0]]
    return inline


def test_both_forms_of_segments_give_the_same_document(tmp_path):
    """Segments named by id, or copied into each strategy in any order:
    the same document, byte for byte."""
    by_id = json.loads(PRODUCTION.read_text(encoding="utf-8"))
    copied = write(tmp_path / "copied.json", _copied_into_strategies(by_id))
    first = invoke(["unleash", "--source", "p", "--production", str(PRODUCTION)])
    second = invoke(["unleash", "--source", "p", "--production", copied])
    assert first[0] == second[0] == 0
    assert first[1] == second[1]


# --- what the converted flags serve -----------------------------------------

#: ``(flag, user id, context, what Unleash serves)``: each converted flag in
#: production, asked as an Unleash SDK would be. A flag placing users by a
#: percentage from 1 to 99 is left out, except for a user its 100% rule
#: serves first.
MAPPING = [
    ("everyone-on", "anyone", {}, True),
    ("default-on", "anyone", {}, True),
    ("switched-off", "anyone", {}, False),
    ("zero-then-default", "anyone", {}, True),
    ("zero-only", "anyone", {"plan": "pro"}, False),
    ("beta-users", "u-2", {}, True),
    ("beta-users", "u-3", {}, True),
    ("beta-users", "u-5", {}, False),
    ("country-gate", "anyone", {"country": "SE"}, True),
    ("country-gate", "anyone", {"country": "DK"}, False),
    ("country-gate", "anyone", {"country": ""}, False),
    ("country-gate", "anyone", {}, False),
    ("not-blocked", "anyone", {}, True),
    ("not-blocked", "anyone", {"plan": "blocked"}, False),
    ("not-blocked", "anyone", {"plan": "pro"}, True),
    ("not-free", "anyone", {}, True),
    ("not-free", "anyone", {"plan": "free"}, False),
    ("not-free", "anyone", {"plan": "pro"}, True),
    ("staff-ids", "s-1", {}, True),
    ("staff-ids", "u-1", {}, False),
    ("not-staff", "s-1", {}, False),
    ("not-staff", "u-1", {}, True),
    ("targeted-rollout", "vip-1", {}, True),
    ("segment-gate", "t-1", {"plan": "pro", "version": "2.1.0"}, True),
    ("segment-gate", "t-1", {"plan": "pro", "version": "1.9.0"}, False),
    ("segment-gate", "u-1", {"plan": "pro", "version": "2.1.0"}, False),
    ("segment-gate", "t-2", {"plan": "free", "version": "2.0.0"}, False),
    ("segment-dedupe", "anyone", {"plan": "team", "version": "2.0.0"}, True),
    ("segment-dedupe", "anyone", {"plan": "team"}, False),
    ("numbers", "anyone", {"seats": "3", "score": "10"}, True),
    ("numbers", "anyone", {"seats": "3.0", "score": "1"}, True),
    ("numbers", "anyone", {"seats": "4", "score": "1"}, False),
    ("numbers", "anyone", {"seats": "3", "score": "10.5"}, False),
    (
        "strings",
        "anyone",
        {"email": "a@example.com", "name": "bob", "tag": "xyz", "note": "hi"},
        True,
    ),
    (
        "strings",
        "anyone",
        {"email": "a@example.com", "name": "bob", "tag": "xyz", "note": "buy ads"},
        False,
    ),
    ("strings", "anyone", {"email": "a@example.com", "name": "bob", "tag": "x"}, True),
    (
        "strings",
        "anyone",
        {"email": "a@example.com", "name": "carl", "tag": "xyz"},
        False,
    ),
    ("strings", "anyone", {"email": "a@example.com", "name": "ann"}, False),
    ("versions", "anyone", {"version": "2.9.9"}, True),
    ("versions", "anyone", {"version": "3.0.0-rc.1"}, True),
    ("versions", "anyone", {"version": "3.0.0"}, False),
    ("needs-default", "anyone", {}, True),
    ("sticky-tenant", "anyone", {"tenant": "acme"}, True),
    ("sticky-tenant", "anyone", {}, False),
    ("rollout-then-everyone", "anyone", {}, True),
    ("pattern-gate", "anyone", {"email": "ann@example.com"}, True),
    ("pattern-gate", "anyone", {"email": "Ann@example.com"}, False),
    ("impressions", "anyone", {}, True),
    ("with-disabled", "u-9", {}, True),
    ("with-disabled", "u-1", {"plan": "pro"}, False),
]


def test_the_fixture_serves_what_unleash_serves(converted):
    flags = Converted(converted["document"])
    for key, user_id, context, expected in MAPPING:
        assert flags.value(key, user_id, context) is expected, (key, context)
    assert {row[0] for row in MAPPING} == (CONVERTED | WARNED) - {
        "half-rollout",
        "random-rollout",
        "tenant-rollout",
    }


def test_a_flag_placing_users_is_placed(converted):
    flags = Converted(converted["document"])
    for key in ("half-rollout", "random-rollout", "tenant-rollout", "targeted-rollout"):
        assert flags.placed(key), key
    environments = by_key(converted["document"])["half-rollout"]["environments"]
    assert environments["production"]["rollout_percentage"] == 50
    assert environments["staging"]["rollout_percentage"] == 10


def test_what_is_warned(converted):
    warnings = {
        (w["key"], w["warning"])
        for w in converted["document"]["conversion"]["warnings"][1:]
        if w["key"] != SOURCE
    }
    assert warnings == {
        ("impressions", convert_unleash.IMPRESSION_DATA),
        ("pattern-gate", convert_unleash.PATTERN),
        ("random-rollout", convert_unleash.RANDOM),
        ("tenant-rollout", convert_unleash.FIELD_STICKINESS),
        ("with-disabled", convert_unleash.DISABLED),
    }


#: Why each fixture feature is not converted: a fragment of its sentence.
WHY = {
    "Checkout.V2": "is not a Controlvar key",
    "all-disabled": "one of its strategies in production is disabled",
    "bad-number": "not a plain decimal number",
    "bad-rollout": "not a whole number from 0 to 100",
    "bad-version": "not a full version (major.minor.patch, no v)",
    "blank-value": "a value of spaces only",
    "case-insensitive": "ignores case (caseInsensitive)",
    "cidr-gate": "compares IP addresses (IN_CIDR)",
    "date-gate": "compares dates (DATE_AFTER or DATE_BEFORE)",
    "depends-chain": "depends on needs-default, which has dependencies of its own",
    "depends-differ": "dependencies differ between environments",
    "depends-missing": "depends on no-such-flag, which is not converted",
    "depends-off": "depends on another flag being off",
    "depends-variant": "depends on another flag's variants",
    "environment-field": "reads environment, which an Unleash SDK fills in itself",
    "future-field": "a field this converter does not read (futureField)",
    "inverted-prefix": "inverts an operator (STR_STARTS_WITH)",
    "legacy-rollout": "an older gradual rollout",
    "listed-twice": "in the production file twice",
    "lookbehind-pattern": "Controlvar would refuse it (invalid)",
    "missing-segment": "names a segment that is not in the file",
    "no-strategies": "no list of strategies in production",
    "partial-first": "is not the last strategy",
    "production-only": "not in the staging file",
    "remote-address": "of a kind (remoteAddress)",
    "session-sticky": "stickiness sessionId",
    "staging-only": "not in the production file",
    "strategy-variants": "Strategy 1 in production has variants",
    "unknown-operator": 'operator "MAGIC"',
    "user-pattern": "compares userId with an operator other than IN or NOT_IN",
    "with-variants": "It has variants",
}


def test_what_is_not_converted_and_why(converted):
    notes = refused(converted["document"])
    assert set(WHY) == NOT_CONVERTED
    for key, fragment in WHY.items():
        assert fragment in notes[key], key
        assert notes[key].endswith("."), key


# --- strategies ---------------------------------------------------------------


def test_a_partial_strategy_before_another_is_refused(tmp_path):
    """Unleash tries the next strategy for the users a partial one leaves
    out; Controlvar's first matching rule decides. A partial strategy that
    is last converts; one followed only by strategies that serve no one is
    last."""
    partial = strategy(
        "flexibleRollout",
        constraint("country", "IN", "NO"),
        parameters={"rollout": "50", "stickiness": "default", "groupId": "g"},
    )
    nobody = strategy("flexibleRollout", parameters={"rollout": "0"})
    data = answer(
        [
            feature(
                "first", [partial, strategy("default", constraint("plan", "IN", "pro"))]
            ),
            feature(
                "last", [strategy("default", constraint("plan", "IN", "pro")), partial]
            ),
            feature("then-nobody", [partial, nobody]),
        ]
    )
    code, document, err = run(tmp_path, data)
    assert code == 0, err
    assert "is not the last strategy" in refused(document)["first"]
    rules = by_key(document)["last"]["environments"]["production"]["targeting_rules"]
    assert [r["rollout_percentage"] for r in rules["rules"]] == [100, 50]
    assert set(by_key(document)) == {"last", "then-nobody"}


def test_strategies_empty_missing_dropped_or_disabled(tmp_path):
    """An empty list serves everyone; no list, or every strategy disabled,
    is refused; every strategy at 0% serves no one."""
    nobody = strategy("flexibleRollout", parameters={"rollout": "0"})
    disabled = strategy("default", disabled=True)
    missing = feature("no-list")
    del missing["strategies"]
    data = answer(
        [
            feature("empty", []),
            missing,
            feature("not-a-list", {"name": "default"}),
            feature("all-zero", [nobody, nobody]),
            feature("all-disabled", [disabled, disabled]),
            feature("one-disabled", [disabled, strategy("default")]),
        ]
    )
    code, document, err = run(tmp_path, data)
    assert code == 0, err
    flags = by_key(document)
    production = {k: f["environments"]["production"] for k, f in flags.items()}
    assert production["empty"]["rollout_percentage"] == 100
    assert production["all-zero"]["rollout_percentage"] == 0
    assert production["all-zero"]["targeting_rules"] is None
    assert production["one-disabled"]["rollout_percentage"] == 100
    notes = refused(document)
    assert "no list of strategies" in notes["no-list"]
    assert "no list of strategies" in notes["not-a-list"]
    assert notes["all-disabled"] == (
        "Every one of its strategies in production is disabled."
    )
    served = Converted(document)
    assert served.value("empty", "u", {}) is True
    assert served.value("all-zero", "u", {}) is False


def test_stickiness_by_a_field_serves_only_users_who_send_it(tmp_path):
    """Unleash serves no one without the field, even at 100%: the rule
    requires it. Stickiness by session is refused."""

    def rollout(stickiness: str, percent: str) -> Dict[str, Any]:
        return strategy(
            "flexibleRollout",
            parameters={"rollout": percent, "stickiness": stickiness, "groupId": "g"},
        )

    data = answer(
        [
            feature("tenant-all", [rollout("tenant", "100")]),
            feature("user-all", [rollout("userId", "100")]),
            feature("random-all", [rollout("random", "100")]),
            feature("session", [rollout("sessionId", "100")]),
            feature("app", [rollout("appName", "100")]),
        ]
    )
    code, document, err = run(tmp_path, data)
    assert code == 0, err
    flags = by_key(document)
    tenant = flags["tenant-all"]["environments"]["production"]
    assert tenant["rollout_percentage"] == 0
    (rule,) = tenant["targeting_rules"]["rules"]
    assert rule["rule"]["conditions"] == [
        {"attribute": "tenant", "operator": "is_not_null", "value": None}
    ]
    for key in ("user-all", "random-all"):
        assert flags[key]["environments"]["production"]["rollout_percentage"] == 100
    served = Converted(document)
    assert served.value("tenant-all", "u", {"tenant": "acme"}) is True
    assert served.value("tenant-all", "u", {}) is False
    notes = refused(document)
    assert "stickiness sessionId" in notes["session"]
    assert "reads appName" in notes["app"]


def test_the_rollout_and_percentage_are_whole_numbers(tmp_path):
    data = answer(
        [
            feature(
                f"r{index}",
                [strategy("flexibleRollout", parameters={"rollout": value})],
            )
            for index, value in enumerate(["50.5", "101", "-1", "", " 5", "1e2", None])
        ]
        + [feature("number", [strategy("flexibleRollout", parameters={"rollout": 40})])]
    )
    code, document, err = run(tmp_path, data)
    assert code == 0, err
    assert set(refused(document)) == {f"r{index}" for index in range(7)}
    flag = by_key(document)["number"]["environments"]["production"]
    assert flag["rollout_percentage"] == 40


# --- constraints --------------------------------------------------------------


def test_an_absent_attribute_matches_a_not_in_or_an_inverted_condition(tmp_path):
    """Unleash turns the answer of an inverted or a NOT_IN constraint for a
    field it does not find into true; so does the converted rule."""
    data = answer(
        [
            feature("not-in", [strategy("default", constraint("plan", "NOT_IN", "x"))]),
            feature(
                "inverted-in",
                [strategy("default", constraint("plan", "IN", "x", inverted=True))],
            ),
            feature(
                "inverted-contains",
                [
                    strategy(
                        "default",
                        constraint("plan", "STR_CONTAINS", "x", "y", inverted=True),
                    )
                ],
            ),
            feature(
                "inverted-not-in",
                [strategy("default", constraint("plan", "NOT_IN", "x", inverted=True))],
            ),
        ]
    )
    code, document, err = run(tmp_path, data)
    assert code == 0, err
    served = Converted(document)
    for key in ("not-in", "inverted-in", "inverted-contains"):
        assert served.value(key, "u", {}) is True, key
        assert served.value(key, "u", {"plan": ""}) is True, key
        assert served.value(key, "u", {"plan": "x"}) is False, key
        assert served.value(key, "u", {"plan": "z"}) is True, key
    assert served.value("inverted-contains", "u", {"plan": "ay"}) is False
    # Inverted NOT_IN is IN: an absent field does not match.
    assert served.value("inverted-not-in", "u", {}) is False
    assert served.value("inverted-not-in", "u", {"plan": "x"}) is True


def test_values_are_trimmed_and_a_blank_one_is_refused(tmp_path):
    """Unleash drops an empty value and trims the rest; a value that only
    trimming empties is refused, since it would match an empty field."""
    data = answer(
        [
            feature(
                "trimmed",
                [strategy("default", constraint("plan", "IN", " pro ", "", "\tteam"))],
            ),
            feature("blank", [strategy("default", constraint("plan", "IN", " "))]),
            feature(
                "blank-not-in",
                [strategy("default", constraint("plan", "NOT_IN", "x", "\xa0"))],
            ),
            feature(
                "not-text",
                [
                    strategy(
                        "default",
                        {"contextName": "plan", "operator": "IN", "values": [1]},
                    )
                ],
            ),
        ]
    )
    code, document, err = run(tmp_path, data)
    assert code == 0, err
    served = Converted(document)
    assert served.value("trimmed", "u", {"plan": "pro"}) is True
    assert served.value("trimmed", "u", {"plan": "team"}) is True
    assert served.value("trimmed", "u", {"plan": ""}) is False
    notes = refused(document)
    assert set(notes) == {"blank", "blank-not-in", "not-text"}
    assert "a value of spaces only" in notes["blank"]
    assert "lists a value that is not text" in notes["not-text"]


def test_the_spaces_trimmed_are_javascripts():
    """``trim`` and ``\\s`` in JavaScript: 25 characters, most of them
    invisible, so the module names them by code point and holds none."""
    expected = set(
        "\t\n\x0b\x0c\r \N{NO-BREAK SPACE}\N{OGHAM SPACE MARK}"
        "\N{EN QUAD}\N{EM QUAD}\N{EN SPACE}\N{EM SPACE}\N{THREE-PER-EM SPACE}"
        "\N{FOUR-PER-EM SPACE}\N{SIX-PER-EM SPACE}\N{FIGURE SPACE}"
        "\N{PUNCTUATION SPACE}\N{THIN SPACE}\N{HAIR SPACE}\N{LINE SEPARATOR}"
        "\N{PARAGRAPH SEPARATOR}\N{NARROW NO-BREAK SPACE}"
        "\N{MEDIUM MATHEMATICAL SPACE}\N{IDEOGRAPHIC SPACE}"
        "\N{ZERO WIDTH NO-BREAK SPACE}"
    )
    assert len(expected) == 25
    assert len(convert_unleash.JS_SPACE) == 25
    assert set(convert_unleash.JS_SPACE) == expected
    assert Path(convert_unleash.__file__).read_bytes().isascii()


def test_user_ids_are_split_as_unleash_splits_them():
    """On commas, with the spaces around each comma removed and empty ones
    dropped; spaces at either end of the text are kept, as Unleash keeps
    them."""
    assert user_ids("123, 222, 88") == ["123", "222", "88"]
    assert user_ids("a ,b\t,\xa0c,,") == ["a", "b", "c"]
    assert user_ids(" a, b ") == [" a", "b "]
    assert user_ids("") == []
    assert user_ids(",,, ,") == []


def test_numbers_and_versions_are_read_strictly(tmp_path):
    """A rule's number is a plain decimal, its version a full semantic
    version with no v: Unleash refuses the rest, and Python reads some of
    them otherwise."""
    numbers = ["1e3", "1_0", "inf", "nan", "0x10", "", " 3", "+3", "1.", ".5"]
    versions = ["2.1", "2", "v1.0.0", "1.0.0 ", "01.0.0", "1.0.0-01", "x"]
    data = answer(
        [
            feature(f"n{i}", [strategy("default", single("seats", "NUM_GT", v))])
            for i, v in enumerate(numbers)
        ]
        + [
            feature(f"v{i}", [strategy("default", single("app", "SEMVER_EQ", v))])
            for i, v in enumerate(versions)
        ]
        + [
            feature(
                "number", [strategy("default", single("seats", "NUM_GTE", "-2.5"))]
            ),
            feature(
                "version",
                [strategy("default", single("app", "SEMVER_EQ", "1.0.0-rc.1+b.2"))],
            ),
            feature("no-value", [strategy("default", constraint("seats", "NUM_GT"))]),
        ]
    )
    code, document, err = run(tmp_path, data)
    assert code == 0, err
    notes = refused(document)
    for index in range(len(numbers)):
        assert "not a plain decimal number" in notes[f"n{index}"], numbers[index]
    for index in range(len(versions)):
        assert "not a full version" in notes[f"v{index}"], versions[index]
    assert "not a plain decimal number" in notes["no-value"]
    served = Converted(document)
    assert served.value("number", "u", {"seats": "-2"}) is True
    assert served.value("number", "u", {"seats": "-3"}) is False
    assert served.value("version", "u", {"app": "1.0.0-rc.1"}) is True


def test_a_version_part_has_at_most_15_digits(tmp_path):
    """Above 15 digits a part may pass 2 ** 53 - 1, which Unleash's semver
    refuses."""
    fifteen = "9" * 15
    data = answer(
        [
            feature(
                "fifteen",
                [strategy("default", single("app", "SEMVER_GT", f"{fifteen}.0.0"))],
            ),
            feature(
                "sixteen",
                [strategy("default", single("app", "SEMVER_GT", f"1{fifteen}.0.0"))],
            ),
            feature(
                "sixteen-patch",
                [strategy("default", single("app", "SEMVER_GT", f"1.0.1{fifteen}"))],
            ),
        ]
    )
    code, document, err = run(tmp_path, data)
    assert code == 0, err
    assert set(by_key(document)) == {"fifteen"}
    for key in ("sixteen", "sixteen-patch"):
        assert "not a full version" in refused(document)[key]


def test_a_constraint_whose_operator_is_not_text_refuses_its_flag(tmp_path):
    """An operator that is a list or an object, on userId or on another
    field, in a strategy or in a segment, refuses its flag only."""
    listed = {"contextName": "userId", "operator": ["IN"], "values": ["a"]}
    data = answer(
        [
            feature("user-list", [strategy("default", listed)]),
            feature(
                "user-object",
                [strategy("default", {**listed, "operator": {"IN": 1}})],
            ),
            feature(
                "plan-list",
                [strategy("default", {**listed, "contextName": "plan"})],
            ),
            feature("in-segment", [strategy("default", segments=[1])]),
            feature("fine"),
        ],
        [{"id": 1, "constraints": [listed]}],
    )
    code, document, err = run(tmp_path, data)
    assert code == 0, err
    assert set(by_key(document)) == {"fine"}
    notes = refused(document)
    for key in ("user-list", "user-object", "plan-list", "in-segment"):
        assert notes[key] == "Its operator is not text.", key


#: ``(name, constraint, context, what Unleash serves, what Controlvar
#: serves)``: one case of each kind of difference the fixed warning names.
#: Unleash's context values are text; each case sends Controlvar what an
#: application might send, and Unleash the same value as text.
DIFFERENCES = [
    (
        "a list attribute",
        constraint("groups", "NOT_IN", "blocked"),
        {"groups": ["blocked"]},
        False,
        True,
    ),
    (
        "a value that is not text",
        constraint("plan", "IN", "1"),
        {"plan": True},
        False,
        True,
    ),
    (
        "a version with a v",
        single("version", "SEMVER_EQ", "2.1.0"),
        {"version": "v2.1.0"},
        False,
        True,
    ),
    (
        "a number left empty",
        single("size", "NUM_LT", "1"),
        {"size": ""},
        True,
        False,
    ),
    (
        "a number with an underscore",
        single("size", "NUM_GTE", "3"),
        {"size": "1_0"},
        False,
        True,
    ),
    (
        "an attribute in a nested object",
        constraint("country", "IN", "us"),
        {"user": {"country": "us"}},
        False,
        True,
    ),
    (
        "an attribute with a prefix",
        constraint("country", "IN", "us"),
        {"user.country": "us"},
        False,
        True,
    ),
]


@pytest.mark.parametrize(
    "name,raw,context,unleash,controlvar",
    DIFFERENCES,
    ids=[d[0] for d in DIFFERENCES],
)
def test_the_named_differences(tmp_path, name, raw, context, unleash, controlvar):
    code, document, err = run(
        tmp_path, answer([feature("case", [strategy("default", raw)])])
    )
    assert code == 0, err
    served = Converted(document).value("case", "u", context)
    assert served is controlvar
    assert served is not unleash


def test_a_pattern_is_not_evaluated_against_a_value_longer_than_256_characters(
    tmp_path,
):
    """Unleash matches any length; Controlvar evaluates no pattern against a
    value past ``MAX_REGEX_INPUT`` and turns the flag off for that request,
    unless an earlier strategy matched first. The warning says so, with the
    engine's own number."""
    pattern = single("email", "REGEX", "^a")
    pro = constraint("plan", "IN", "pro")
    data = answer(
        [
            feature("pattern", [strategy("default", pattern)]),
            feature(
                "pattern-first",
                [strategy("default", pattern), strategy("default", pro)],
            ),
            feature(
                "match-first",
                [strategy("default", pro), strategy("default", pattern)],
            ),
        ]
    )
    code, document, err = run(tmp_path, data)
    assert code == 0, err
    served = Converted(document)
    # (flag, characters, plan, what Unleash serves, what Controlvar serves)
    for key, length, plan, unleash, controlvar in (
        ("pattern", 256, "free", True, True),
        ("pattern", 257, "free", True, False),
        ("pattern-first", 257, "pro", True, False),
        ("match-first", 257, "pro", True, True),
        ("match-first", 257, "free", True, False),
    ):
        context = {"plan": plan, "email": "a" * length}
        assert served.value(key, "u", context) is controlvar, (key, length, plan)
        assert unleash is True  # Unleash evaluates the pattern at any length
    assert f"longer than {MAX_REGEX_INPUT} characters" in convert_unleash.PATTERN
    assert "unless a strategy before it matches" in convert_unleash.PATTERN


def test_a_version_with_fewer_than_three_parts_is_read_by_neither(tmp_path):
    """Unleash's semver refuses 2.1, and so does Controlvar: the same
    answer, named in the warning so that no one expects 2.1 to match."""
    raw = single("version", "SEMVER_GTE", "2.0.0")
    code, document, err = run(
        tmp_path, answer([feature("case", [strategy("default", raw)])])
    )
    assert code == 0, err
    served = Converted(document)
    assert served.value("case", "u", {"version": "2.1"}) is False
    assert served.value("case", "u", {"version": "2.1.0"}) is True


@pytest.mark.parametrize(
    "raw,fragment",
    [
        (
            constraint("email", "STR_ENDS_WITH", "x", caseInsensitive=True),
            "ignores case",
        ),
        (constraint("plan", "IN", "x", caseInsensitive=True), "ignores case"),
        (single("when", "DATE_BEFORE", "2026-01-01T00:00:00Z"), "compares dates"),
        (constraint("ip", "IN_CIDR", "192.0.2.0/24"), "compares IP addresses"),
        (constraint("plan", "SOMETHING_NEW", "x"), 'operator "SOMETHING_NEW"'),
        (constraint("plan", "lower", "x"), "uses Unleash's operator, which"),
        (constraint("name", "STR_ENDS_WITH", "a", inverted=True), "(STR_ENDS_WITH)"),
        (single("n", "NUM_EQ", "1", inverted=True), "(NUM_EQ)"),
        (single("v", "SEMVER_GT", "1.0.0", inverted=True), "(SEMVER_GT)"),
        (single("e", "REGEX", "a", inverted=True), "(REGEX)"),
        (constraint("currentTime", "IN", "x"), "reads currentTime"),
        (constraint("remoteAddress", "IN", "x"), "reads remoteAddress"),
        (constraint("sessionId", "IN", "x"), "reads sessionId"),
        (constraint("appName", "IN", "x"), "reads appName"),
        (constraint("a b", "IN", "x"), "whose name Controlvar does not accept"),
        (constraint("userId", "STR_CONTAINS", "x"), "compares userId"),
        (constraint("userId", "IN", "x" * 256), "longer than 255"),
        ({"contextName": "e", "operator": "REGEX"}, "does not give"),
        ({"contextName": "e", "operator": "IN", "values": [], "extra": 1}, "(extra)"),
    ],
)
def test_a_constraint_without_an_equivalent_is_refused(tmp_path, raw, fragment):
    code, document, err = run(
        tmp_path, answer([feature("case", [strategy("default", raw)])])
    )
    assert code == 0, err
    assert document["flags"] == []
    assert fragment in refused(document)["case"]


def test_segments_missing_or_unreadable_refuse_the_flag(tmp_path):
    """Unleash's strategy naming a segment it does not have serves no one;
    the flag is refused, as with a segment in the file twice or one this
    converter cannot read."""
    segments = [
        {"id": 1, "constraints": [constraint("plan", "IN", "pro")]},
        {"id": 2, "constraints": []},
        {"id": 2, "constraints": []},
        {"id": 3, "constraints": [], "extra": True},
    ]
    data = answer(
        [
            feature("missing", [strategy("default", segments=[404])]),
            feature("twice", [strategy("default", segments=[2])]),
            feature("unreadable", [strategy("default", segments=[3])]),
            feature("found", [strategy("default", segments=[1])]),
        ],
        segments,
    )
    code, document, err = run(tmp_path, data)
    assert code == 0, err
    notes = refused(document)
    assert "names a segment that is not in the file" in notes["missing"]
    assert "in the file twice" in notes["twice"]
    assert "in the file twice" in notes["unreadable"]
    assert set(by_key(document)) == {"found"}
    no_list = answer([feature("x", [strategy("default", segments=[1])])])
    code, document, err = run(tmp_path, no_list)
    assert "names a segment that is not in the file" in refused(document)["x"]


def test_a_strategy_and_its_segments_hold_at_most_100_constraints(tmp_path):
    many = [constraint("plan", "IN", str(i)) for i in range(60)]
    segments = [{"id": 1, "constraints": many}, {"id": 2, "constraints": many[:40]}]
    data = answer(
        [
            feature("over", [strategy("default", *many[:41], segments=[1])]),
            feature("at", [strategy("default", *many[:40], segments=[1])]),
            # The same constraint from the strategy and a segment: merged.
            feature("merged", [strategy("default", *many[:40], segments=[2])]),
        ],
        segments,
    )
    code, document, err = run(tmp_path, data)
    assert code == 0, err
    assert "more than 100 constraints, a segment's counted" in refused(document)["over"]
    assert {"at", "merged"} <= set(by_key(document))
    rule = by_key(document)["merged"]["environments"]["production"]["targeting_rules"]
    assert len(rule["rules"][0]["rule"]["conditions"]) == 40


def test_a_flag_using_more_than_10_lists_is_refused(tmp_path):
    lists = [
        strategy("default", constraint("userId", "IN", f"u{i}")) for i in range(11)
    ]
    code, document, err = run(tmp_path, answer([feature("many", lists)]))
    assert code == 0, err
    assert "more than 10 ID lists in production" in refused(document)["many"]


# --- dependencies -------------------------------------------------------------


def test_a_dependency_becomes_a_prerequisite(converted):
    flag = by_key(converted["document"])["needs-default"]
    assert flag["prerequisites"] == [{"key": "default-on", "is": "on"}]


def test_a_dependency_cycle_or_chain_is_refused(tmp_path):
    data = answer(
        [
            feature("a", dependencies=[{"feature": "b"}]),
            feature("b", dependencies=[{"feature": "a"}]),
            feature("self", dependencies=[{"feature": "self"}]),
            feature("parent"),
            feature("child", dependencies=[{"feature": "parent"}]),
            feature("grandchild", dependencies=[{"feature": "child"}]),
            feature("on-refused", dependencies=[{"feature": "refused"}]),
            feature("refused", [strategy("remoteAddress")]),
        ]
    )
    code, document, err = run(tmp_path, data)
    assert code == 0, err
    notes = refused(document)
    assert set(by_key(document)) == {"parent", "child"}
    for key in ("a", "b", "self", "grandchild"):
        assert "has dependencies of its own" in notes[key], key
    assert "depends on refused, which is not converted" in notes["on-refused"]


# --- reading -------------------------------------------------------------------


@pytest.mark.parametrize(
    "data",
    [
        [],
        {"features": []},
        {"version": 2},
        {"version": 2, "features": {}},
        {"version": 3, "features": []},
        {"version": "2", "features": []},
        {"version": True, "features": []},
        {"version": 2.0, "features": []},
        {"version": 2, "features": [], "segments": {}},
        {"flags": {}, "segments": {}},
    ],
)
def test_a_file_that_is_not_a_client_api_answer_exits_2(tmp_path, data):
    path = write(tmp_path / "p.json", data)
    code, out, err = invoke(["unleash", "--source", "p", "--production", path])
    assert (code, out) == (2, b"")
    assert err == convert_flags.NOT_CLIENT_API.format(option="--production") + "\n"


def test_version_1_and_no_segments_are_read(tmp_path):
    for data in (
        {"version": 1, "features": [feature("x")]},
        {"version": 2, "features": [feature("x")], "segments": None},
    ):
        code, document, err = run(tmp_path, data)
        assert code == 0, err
        assert set(by_key(document)) == {"x"}


def test_more_top_level_fields_are_warned_and_query_and_meta_are_not(tmp_path):
    quiet = answer([feature("x")], [], query={}, meta={})
    code, document, _ = run(tmp_path, quiet)
    assert code == 0
    assert [w["warning"] for w in document["conversion"]["warnings"]][3:] == []
    code, document, _ = run(tmp_path, {**quiet, "extra": 1})
    assert code == 0
    assert any(
        "top-level fields besides version, features, segments, query and meta"
        in w["warning"]
        for w in document["conversion"]["warnings"]
    )


def test_a_file_past_the_cap_is_not_parsed(tmp_path, monkeypatch):
    monkeypatch.setattr(convert_flags, "MAX_INPUT_BYTES", 1000)
    path = tmp_path / "big.json"
    path.write_bytes(b'{"version": 2, "features": []}' + b" " * 1000)
    spy = Counting()
    monkeypatch.setattr(convert_flags, "_open", spy)
    parse = mock.Mock(side_effect=AssertionError("parsed"))
    monkeypatch.setattr(convert_flags.json, "loads", parse)
    code, out, err = invoke(["unleash", "--source", "p", "--production", str(path)])
    assert (code, out) == (2, b"")
    assert "most 1,000" in err
    assert spy.read == 0 and not parse.called


@pytest.mark.parametrize(
    "text,sentence",
    [
        ('{"version": 2, "features": [{"name": NaN}]}', "not finite"),
        ('{"version": 2, "features": [{"name": 1e400}]}', "not finite"),
        ('{"version": 2, "features": [{"name": "a", "name": "b"}]}', "same key twice"),
        (
            '{"version": 2, "features": [' + "[" * 900 + "]" * 900 + "]}",
            "deeper than 64",
        ),
        ("{not json", "not JSON"),
    ],
    ids=["NaN", "1e400", "duplicate", "900 deep", "not JSON"],
)
def test_a_file_that_is_not_json_exits_2(tmp_path, text, sentence):
    path = tmp_path / "bad.json"
    path.write_text(text, encoding="utf-8")
    code, out, err = invoke(["unleash", "--source", "p", "--production", str(path)])
    assert (code, out) == (2, b"")
    assert sentence in err and "Traceback" not in err


def test_the_bounds_come_before_any_flag_is_converted(tmp_path, monkeypatch):
    spy = mock.Mock(wraps=convert_unleash._flag)
    monkeypatch.setattr(convert_unleash, "_flag", spy)
    code, document, err = run(tmp_path, answer([feature(f"f{i}") for i in range(1001)]))
    assert (code, document) == (3, {})
    assert "1,001 features" in err
    assert spy.call_count == 0


def test_user_ids_are_counted_before_they_are_split(tmp_path, monkeypatch):
    """One ``userIds`` text of a million commas: its commas are counted, it
    is never split."""
    spy = mock.Mock(wraps=convert_unleash.user_ids)
    monkeypatch.setattr(convert_unleash, "user_ids", spy)
    text = "," * 1_000_001
    data = answer(
        [feature("x", [strategy("userWithId", parameters={"userIds": text})])]
    )
    code, document, err = run(tmp_path, data)
    assert (code, document) == (3, {})
    assert "1,000,002 user ids" in err
    assert spy.call_count == 0


@pytest.mark.parametrize(
    "data,words",
    [
        (
            answer(
                [
                    feature(
                        f"f{i}",
                        [strategy("default", constraint("userId", "IN", "a"))],
                    )
                    for i in range(201)
                ]
            ),
            "201 ID-list segments",
        ),
        (
            answer(
                [
                    feature(
                        "x",
                        [
                            strategy(
                                "default",
                                constraint("userId", "IN", *map(str, range(100_001))),
                            )
                        ],
                    )
                ]
            ),
            "100,001 user ids",
        ),
        (
            answer(
                [
                    feature(f"f{i}", [strategy("default", segments=[1])] * 100)
                    for i in range(11)
                ],
                [{"id": 1, "constraints": [constraint("plan", "IN", "x")] * 100}],
            ),
            "110,000 constraints",
        ),
        (
            answer(
                [
                    feature(f"f{i}", [strategy("default", segments=[1])] * 100)
                    for i in range(3)
                ],
                [{"id": 1, "constraints": [constraint("plan", "IN", *["v"] * 1000)]}],
            ),
            "300,000 values",
        ),
        (
            answer(
                [feature("f", [strategy("default", segments=[1])] * 100)],
                [{"id": 1, "constraints": [constraint("plan", "IN", "x" * 60_000)]}],
            ),
            "6,000,000 characters of values",
        ),
        (
            answer(
                [
                    feature(f"f{i}", [strategy("default", segments=[1])] * 100)
                    for i in range(5)
                ]
                + [feature("f5", [strategy("default", segments=[1])])],
                [{"id": 1, "constraints": [single("email", "REGEX", "a")]}],
            ),
            "501 regular expressions",
        ),
    ],
    ids=[
        "lists",
        "user ids",
        "copied constraints",
        "copied values",
        "copied text",
        "patterns",
    ],
)
def test_a_bound_past_exits_3_before_any_flag_is_converted(
    tmp_path, monkeypatch, data, words
):
    spy = mock.Mock(wraps=convert_unleash._flag)
    monkeypatch.setattr(convert_unleash, "_flag", spy)
    code, document, err = run(tmp_path, data)
    assert (code, document) == (3, {})
    assert words in err
    assert spy.call_count == 0


def test_500_regular_expressions_convert():
    """The cap on regular expressions is the import's bound on one flag
    document's patterns (500): at the cap the files convert."""
    # The import's document bound; the literal stands in for its constant.
    assert convert_unleash.MAX_COPIED_PATTERNS == 500
    # Ten to a flag: a flag's rules hold at most 10 regular expressions.
    data = answer(
        [feature(f"f{i}", [strategy("default", segments=[1])] * 10) for i in range(50)],
        [{"id": 1, "constraints": [single("email", "REGEX", "a")]}],
    )
    assert convert_unleash.check_bounds({"production": data}) is None
    conversion = convert_unleash.convert({"production": data}, "p", "test")
    assert len(conversion.document["flags"]) == 50


def test_the_documents_own_pattern_bound_exits_3_too(tmp_path, monkeypatch):
    """The document is checked against the import's bounds before it is
    written: with the files' count out of the way, 501 regular expressions
    still exit 3, with nothing written."""
    monkeypatch.setattr(convert_unleash, "check_bounds", lambda files: None)
    data = answer(
        [feature(f"f{i}", [strategy("default", segments=[1])] * 10) for i in range(50)]
        + [feature("f50", [strategy("default", segments=[1])])],
        [{"id": 1, "constraints": [single("email", "REGEX", "a")]}],
    )
    code, document, err = run(tmp_path, data)
    assert (code, document) == (3, {}), err


@pytest.mark.parametrize("patterns", [10, 11])
def test_a_strategy_converts_with_at_most_the_regex_conditions_a_flag_holds(
    tmp_path, patterns
):
    """A flag's rules hold at most 10 regex conditions in Controlvar
    (``MAX_REGEX_CONDITIONS``): a strategy with that many regular expressions
    converts, and with one more the flag is not converted, with a sentence."""
    constraints = [single("email", "REGEX", f"^a{n}") for n in range(patterns)]
    data = answer([feature("f", [strategy("default", *constraints)])])
    code, document, err = run(tmp_path, data)
    assert code == 0, err
    if patterns == 10:
        assert set(by_key(document)) == {"f"}
        assert refused(document) == {}
    else:
        assert by_key(document) == {}
        assert set(refused(document)) == {"f"}
        assert refused(document)["f"].startswith("Controlvar would refuse it")
    # The literal stands for the import's cap.
    assert MAX_REGEX_CONDITIONS == 10


def test_an_unknown_field_refuses_its_feature(tmp_path):
    data = answer(
        [
            feature("named", futureField=1),
            feature("crowded", **{f"field{i}": 1 for i in range(12)}),
            feature("in-strategy", [strategy("default", sortOrder=1)]),
            feature(
                "in-parameters",
                [strategy("flexibleRollout", parameters={"rollout": "100", "x": "1"})],
            ),
            feature(
                "in-constraint", [strategy("default", constraint("a", "IN", "x", x=1))]
            ),
            feature("in-dependency", dependencies=[{"feature": "named", "x": 1}]),
        ]
    )
    code, document, err = run(tmp_path, data)
    assert code == 0, err
    notes = refused(document)
    assert (
        notes["named"] == "It has a field this converter does not read (futureField)."
    )
    assert notes["crowded"] == "It has a field this converter does not read."
    assert "(sortOrder)" in notes["in-strategy"]
    assert "(x)" in notes["in-parameters"] and "(x)" in notes["in-constraint"]
    assert "(x)" in notes["in-dependency"]
    assert document["flags"] == []


def test_a_field_every_flag_has_is_said_once(tmp_path):
    data = answer([feature(f"f{i}", newField=1) for i in range(3)])
    code, _, err = run(tmp_path, data)
    assert code == 0
    assert "Every flag has a field this converter does not read (newField)" in err


def test_what_controlvar_refuses_is_left_out_with_its_codes(converted):
    """The document is checked before it is written: a pattern RE2 does not
    read is not in it, and the note gives the reason codes."""
    assert refused(converted["document"])["lookbehind-pattern"] == (
        "Controlvar would refuse it (invalid)."
    )


# --- what the command repeats -------------------------------------------------


def test_notes_repeat_no_value_user_id_or_parameter(tmp_path):
    """A note holds fixed text and the feature's name, escaped; never a
    constraint value, a parameter or a user id."""
    sentinel = "SENTINEL-71a3"
    data = answer(
        [
            feature(
                "sentinel-flag",
                [
                    strategy("userWithId", parameters={"userIds": sentinel + "-user"}),
                    strategy(
                        "default",
                        single("when", "DATE_AFTER", sentinel + "-value"),
                        constraint("plan", "IN", sentinel + "-in"),
                    ),
                ],
            ),
            feature(
                "sentinel-param",
                [strategy("remoteAddress", parameters={"IPs": sentinel + "-ip"})],
            ),
            feature(
                "sentinel-operator",
                [strategy("default", constraint("plan", sentinel, "x"))],
            ),
            feature("\x1b[2Jscreen"),
            feature(BIDI + "flipped"),
        ]
    )
    code, document, err = run(tmp_path, data)
    assert code == 0, err
    notes = json.dumps(document["conversion"])
    for text in (notes, err):
        assert sentinel not in text
        assert "\x1b" not in text and BIDI not in text
    # The document's keys are escaped too, not only the JSON that holds them.
    assert {n["key"] for n in document["conversion"]["not_converted"]} >= {
        "\\x1b[2Jscreen",
        "\\u202eflipped",
    }
    assert 'Flag "\\x1b[2Jscreen" is not converted' in err
    assert 'Flag "\\u202eflipped" is not converted' in err


def test_a_name_with_a_lone_surrogate_is_written_escaped(tmp_path):
    path = tmp_path / "p.json"
    path.write_text(
        '{"version": 2, "features": [{"name": "\\ud800bad", "enabled": true, "strategies": []}]}',
        encoding="utf-8",
    )
    code, out, err = invoke(["unleash", "--source", "p", "--production", str(path)])
    assert code == 0, err
    document = json.loads(out.decode("utf-8", errors="strict"))
    assert {n["key"] for n in document["conversion"]["not_converted"]} == {"\\ud800bad"}
    err.encode("ascii")


def test_a_feature_with_no_name_is_noted(tmp_path):
    code, document, err = run(
        tmp_path, answer([{"enabled": True}, "text", feature("x")])
    )
    assert code == 0, err
    reasons = sorted(n["reason"] for n in document["conversion"]["not_converted"])
    assert reasons == ["It has no name.", "It is not a JSON object."]
    assert set(by_key(document)) == {"x"}


# --- where it runs --------------------------------------------------------------


def test_converting_makes_no_network_call(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a network call")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    code, out, err = invoke(ARGS)
    assert code == 0 and out, err


def test_stdout_is_the_document_and_two_runs_are_equal(converted):
    first = invoke_process(ARGS, _bare_environment(PYTHONHASHSEED="1"))
    second = invoke_process(ARGS, _bare_environment(PYTHONHASHSEED="2"))
    assert first.returncode == 0, first.stderr
    assert first.stdout == second.stdout == converted["bytes"]
    assert b"Traceback" not in first.stderr
    assert first.stderr.decode("ascii") == converted["stderr"]


def test_settings_that_cannot_load_exit_2():
    result = invoke_process(ARGS, _bare_environment(ENVIRONMENT="production"))
    assert (result.returncode, result.stdout) == (2, b"")
    assert result.stderr.decode() == convert_flags.NO_SETTINGS + "\n"


def test_the_summary_names_no_deleted_items(converted):
    assert converted["stderr"].splitlines()[-1] == (
        "Converted 26 flags and 12 segments; 31 items not converted, 6 warnings."
    )


# --- the measured worst cases (printed, never timed) ----------------------------


def _worst_cases(folder: Path) -> Dict[str, Tuple[List[str], int]]:
    """Each case's file and the exit code it must give."""
    cap = convert_flags.MAX_INPUT_BYTES
    cases = {}

    def file(name: str, data: bytes) -> str:
        assert len(data) <= cap + 1, name
        path = folder / name
        path.write_bytes(data)
        return str(path)

    def features(items: List[bytes]) -> bytes:
        return b'{"version": 2, "features": [' + b",".join(items) + b"]}"

    head = (
        b'{"version": 2, "features": [{"name": "f", "enabled": true, "strategies": '
        b'[{"name": "userWithId", "parameters": {"userIds": "'
    )
    tail = b'"}}]}]}'
    ids = []
    size = len(head) + len(tail)
    index = 0
    while size + 10 <= cap:
        ids.append(b"u%08d" % index)
        size += 10
        index += 1
    body = head + b",".join(ids) + tail
    full = body + b" " * (cap - len(body))
    cases["the cap, one list of user ids"] = (file("ids.json", full), 3)
    cases["the cap and one byte"] = (file("over.json", full + b" "), 2)
    cases["100,000 deep"] = (file("deep.json", b"[" * 100_000 + b"]" * 100_000), 2)
    deep = b"[" * 900 + b"]" * 900
    cases["900 deep in a constraint's values"] = (
        file(
            "deep-values.json",
            features(
                [
                    b'{"name": "f", "enabled": true, "strategies": [{"name": "default", '
                    b'"constraints": [{"contextName": "a", "operator": "IN", "values": '
                    + deep
                    + b"}]}]}"
                ]
            ),
        ),
        2,
    )
    cases["900 deep in parameters"] = (
        file(
            "deep-parameters.json",
            features(
                [
                    b'{"name": "f", "enabled": true, "strategies": [{"name": "default", '
                    b'"parameters": {"x": ' + deep + b"}}]}"
                ]
            ),
        ),
        2,
    )
    values = json.dumps([f"v{i}" for i in range(5)]).encode()
    five = [
        b'{"contextName": "a%d", "operator": "IN", "values": %s}' % (i, values)
        for i in range(5)
    ]
    strategy_text = b'{"name": "default", "constraints": [' + b", ".join(five) + b"]}"
    cases["1,000 features of 10 strategies of 5 constraints of 5 values"] = (
        file(
            "wide.json",
            features(
                [
                    b'{"name": "f%d", "enabled": true, "strategies": [' % i
                    + b", ".join([strategy_text] * 10)
                    + b"]}"
                    for i in range(1000)
                ]
            ),
        ),
        3,
    )
    cases["1,000,001 features"] = (
        file("many.json", features([b"{}"] * 1_000_001)),
        3,
    )
    cases["NaN at depth 3"] = (file("nan.json", features([b'{"name": NaN}'])), 2)
    cases["1e400 at depth 3"] = (file("big.json", features([b'{"name": 1e400}'])), 2)
    cases["a key twice at depth 3"] = (
        file("twice.json", features([b'{"name": "a", "name": "b"}'])),
        2,
    )
    head = b'{"version": 2, "features": [{"name": "f", "enabled": true, "variants": ['
    tail = b'], "strategies": []}]}'
    count = (cap - len(head) - len(tail)) // len(b'{"a":0},')
    cases["the cap of small objects"] = (
        file("small.json", head + b",".join([b'{"a":0}'] * count) + tail),
        0,
    )
    cases["one list of a million commas"] = (
        file(
            "commas.json",
            features(
                [
                    b'{"name": "f", "enabled": true, "strategies": [{"name": '
                    b'"userWithId", "parameters": {"userIds": "'
                    + b"," * 1_000_001
                    + b'"}}]}'
                ]
            ),
        ),
        3,
    )
    segment = (
        b'"segments": [{"id": 1, "constraints": ['
        + b", ".join(
            b'{"contextName": "c%d", "operator": "IN", "values": ["v"]}' % i
            for i in range(100)
        )
        + b"]}]"
    )
    named = b'{"name": "default", "segments": [1]}'
    cases["one segment at the cap, named by every strategy"] = (
        file(
            "segment-everywhere.json",
            b'{"version": 2, '
            + segment
            + b', "features": ['
            + b",".join(
                b'{"name": "f%d", "enabled": true, "strategies": [' % i
                + b",".join([named] * 100)
                + b"]}"
                for i in range(1000)
            )
            + b"]}",
        ),
        3,
    )
    cases["one segment at the cap, named by 1,000 strategies"] = (
        file(
            "segment-thousand.json",
            b'{"version": 2, '
            + segment
            + b', "features": ['
            + b",".join(
                b'{"name": "f%d", "enabled": true, "strategies": [%s]}' % (i, named)
                for i in range(1000)
            )
            + b"]}",
        ),
        3,
    )
    same = b'{"contextName": "a", "operator": "IN", "values": ["v"]}'
    identical = (
        b'{"name": "default", "constraints": [' + b",".join([same] * 100) + b"]}"
    )
    cases["identical constraints, past the copy bound"] = (
        file(
            "identical.json",
            features(
                [
                    b'{"name": "f%d", "enabled": true, "strategies": [' % i
                    + b",".join([identical] * 2)
                    + b"]}"
                    for i in range(1000)
                ]
            ),
        ),
        3,
    )
    cases["identical constraints, at the copy bound"] = (
        file(
            "identical-at.json",
            features(
                [
                    b'{"name": "f%d", "enabled": true, "strategies": [%s]}'
                    % (i, identical)
                    for i in range(1000)
                ]
            ),
        ),
        0,
    )
    long_value = b'"' + b"v" * 150_000 + b'"'
    long_segment = (
        b'"segments": [{"id": 1, "constraints": ['
        + b", ".join(
            b'{"contextName": "c%d", "operator": "IN", "values": [%s]}'
            % (i, long_value)
            for i in range(100)
        )
        + b"]}]"
    )
    cases["one segment of 100 values of 150 KB, named by 1,000 strategies"] = (
        file(
            "long-values.json",
            b'{"version": 2, '
            + long_segment
            + b', "features": ['
            + b",".join(
                b'{"name": "f%d", "enabled": true, "strategies": [%s]}' % (i, named)
                for i in range(1000)
            )
            + b"]}",
        ),
        3,
    )

    def patterns(features: int, each: int, pattern: bytes) -> bytes:
        """Distinct patterns, *each* in each of *features* features: the
        pattern then the pattern's number."""
        made = []
        for i in range(features):
            constraints = b", ".join(
                b'{"contextName": "e", "operator": "REGEX", "value": "%s%d"}'
                % (pattern, i * each + j)
                for j in range(each)
            )
            made.append(
                b'{"name": "f%d", "enabled": true, "strategies": [{"name": '
                b'"default", "constraints": [%s]}]}' % (i, constraints)
            )
        return features_of(made)

    features_of = features
    too_large = b"\\\\pL{1000}" * 10
    valid = b"^[a-z0-9._-]{1,64}@example\\\\.com/"
    cases["5,000 patterns RE2 refuses"] = (
        file("patterns.json", patterns(1000, 5, too_large)),
        3,
    )
    cases["500 patterns RE2 refuses"] = (
        file("patterns-refused.json", patterns(500, 1, too_large)),
        0,
    )
    cases["500 valid patterns"] = (
        file("patterns-valid.json", patterns(500, 1, valid)),
        0,
    )
    return {name: ([path], code) for name, (path, code) in cases.items()}


@pytest.mark.slow
def test_the_worst_cases(tmp_path):
    """No traceback, stderr under 64 KiB, and nothing on stdout but a
    document. Times and memory are printed for the record, not asserted."""
    rows = []
    for name, (paths, expected) in _worst_cases(tmp_path).items():
        argv = ["unleash", "--source", "w", "--production", *paths]
        code, out, err, seconds, peak = _measured(argv)
        rows.append(
            f"{name}: exit {code}, stdout {out:,} B, stderr {err:,} B, "
            f"{seconds:.2f} s, {peak / 2**20:,.0f} MiB"
        )
        assert code == expected, name
        assert err < 64 * 1024, name
        assert (out > 0) == (code == 0), name
    print("\n" + "\n".join(rows))
