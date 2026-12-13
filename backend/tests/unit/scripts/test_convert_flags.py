"""
``python -m backend.scripts.convert_flags launchdarkly`` (#2216, beta).

The fixtures (``fixtures/launchdarkly/{production,staging}.json``) are
LaunchDarkly SDK data written for these tests: one flag or segment for each
way an item is converted, warned or not converted. Most tests run the command
in this process; the ones about what a shell sees (stdout is the document and
nothing else, two runs give the same bytes, the settings cannot be loaded)
run it as a subprocess.
"""

from __future__ import annotations

import ast
import io
import json
import os
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock

import pytest

from backend.app.core.flag_values import serve, values_equal
from backend.app.core.pattern_match import MAX_REGEX_INPUT, PatternUnevaluable
from backend.app.core.targeting_adapter import (
    MAX_REGEX_CONDITIONS,
    match_targeting_rule,
)
from backend.app.models.feature_flag import FeatureFlag
from backend.app.schemas.flag_document import MAX_PATTERNS
from backend.app.services import feature_flag_service
from backend.app.services import flag_document_import as importer
from backend.app.services.feature_flag_service import FeatureFlagService
from backend.app.services.flag_document import (
    read_document,
    serialise_document,
    validate_document,
)
from backend.app.services.metrics_service import MetricsService
from backend.app.services.segment_membership import (
    SegmentMemberships,
    segment_context,
    validate_segment_rules,
)
from backend.scripts import convert_flags, convert_launchdarkly
from backend.scripts import generate_ruleset_vectors as generator
from backend.scripts.convert_launchdarkly import (
    FIXED_WARNING,
    NESTED_ATTRIBUTES,
    segment_id,
)

REPOSITORY = Path(__file__).resolve().parents[4]
FIXTURES = Path(__file__).parent / "fixtures" / "launchdarkly"
PRODUCTION = FIXTURES / "production.json"
STAGING = FIXTURES / "staging.json"
SOURCE = "demo-project"
#: A right-to-left override: it turns the text after it around on screen.
BIDI = chr(0x202E)
ARGS = [
    "launchdarkly",
    "--source",
    SOURCE,
    "--production",
    str(PRODUCTION),
    "--staging",
    str(STAGING),
]


def invoke(argv: List[str]) -> Tuple[int, bytes, str]:
    """The command in this process: its exit code, stdout and stderr."""
    stdout, stderr = io.BytesIO(), io.StringIO()
    code = convert_flags.main(argv, stdout, stderr)
    return code, stdout.getvalue(), stderr.getvalue()


def invoke_process(argv: List[str], env: Dict[str, str]) -> subprocess.CompletedProcess:
    """The command as a shell runs it, with only *env* (as ``env -i``)."""
    return subprocess.run(
        [sys.executable, "-m", "backend.scripts.convert_flags", *argv],
        cwd=REPOSITORY,
        env=env,
        capture_output=True,
        timeout=300,
    )


def write(path: Path, data: Any) -> str:
    path.write_text(json.dumps(data), encoding="utf-8")
    return str(path)


def sdk(flags: Dict[str, Any], segments: Optional[Dict[str, Any]] = None) -> Dict:
    return {"flags": flags, "segments": segments or {}}


def boolean_flag(**fields: Any) -> Dict[str, Any]:
    flag = {
        "on": True,
        "variations": [True, False],
        "offVariation": 1,
        "fallthrough": {"variation": 1},
    }
    flag.update(fields)
    return flag


@pytest.fixture(scope="module")
def converted() -> Dict[str, Any]:
    code, out, err = invoke(ARGS)
    assert code == 0, err
    return {"document": json.loads(out), "bytes": out, "stderr": err}


def by_key(document: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {flag["key"]: flag for flag in document["flags"]}


def refused(document: Dict[str, Any], kind: str = "flag") -> Dict[str, str]:
    return {
        note["key"]: note["reason"]
        for note in document["conversion"]["not_converted"]
        if note["kind"] == kind
    }


# --- evaluating a converted document ----------------------------------------


class Converted:
    """A converted document's production flags, evaluated as
    ``/feature-flags/evaluate`` evaluates them, with each segment's
    membership read from the document."""

    def __init__(self, document: Dict[str, Any]) -> None:
        check = read_document(document)
        assert not check.broken()
        self.found = {item.found["key"]: item.found for item in check.flags}
        self.flags = {
            key: FeatureFlag(
                id=generator.flag_id(key),
                key=key,
                **importer.flag_columns(importer.desired_flag(found)),
            )
            for key, found in self.found.items()
        }
        self.graph = generator.prerequisite_graph(
            {
                key: {"prerequisites": f["prerequisites"]}
                for key, f in self.found.items()
            },
            self.flags,
        )
        self.segments = {s["id"]: s for s in document["segments"]}

    def memberships(self, db, user_id, context, segment_ids) -> SegmentMemberships:
        """As ``resolve_segment_memberships`` decides them, from the document:
        a segment whose pattern cannot be evaluated is unavailable."""
        members = set()
        unavailable = set()
        for sid in segment_ids:
            segment = self.segments[sid]
            if segment["kind"] == "id_list":
                if user_id in segment["members"]:
                    members.add(sid)
                continue
            rules = validate_segment_rules(segment["rules"])
            try:
                if match_targeting_rule(rules, segment_context(context, user_id)):
                    members.add(sid)
            except PatternUnevaluable:
                unavailable.add(sid)
        asked = frozenset(segment_ids)
        return SegmentMemberships(frozenset(members), asked, frozenset(unavailable))

    def value(self, key: str, user_id: str, context: Dict[str, Any]) -> Any:
        return self.evaluated(key, user_id, context)[0]

    def evaluated(
        self, key: str, user_id: str, context: Dict[str, Any]
    ) -> Tuple[Any, str]:
        """What the flag serves *user_id*, and the evaluation's reason."""
        flag = self.flags[key]
        with (
            mock.patch.object(MetricsService, "record_flag_evaluation"),
            mock.patch.object(MetricsService, "log_error"),
            mock.patch.object(
                feature_flag_service, "resolve_segment_memberships", self.memberships
            ),
        ):
            evaluation = FeatureFlagService(db=None).evaluate_flag_detailed(
                flag,
                user_id,
                json.loads(json.dumps(context)),
                prerequisites=self.graph,
            )
        servable, value = serve(flag, evaluation, user_id)
        assert servable, key
        return value, evaluation["reason"]

    def placed(self, key: str) -> bool:
        """Whether the flag, or one it requires, places users by a
        percentage or a split in production."""
        seen, stack = set(), [key]
        while stack:
            name = stack.pop()
            if name in seen:
                continue
            seen.add(name)
            found = self.found[name]
            production = found["environments"]["production"]
            if importer._is_rebucketed(
                {
                    **found,
                    "environments": {
                        "production": production,
                        "staging": production,
                        "development": production,
                    },
                }
            ):
                return True
            stack.extend(p["key"] for p in found["prerequisites"])
        return False


# --- the fixtures, converted ------------------------------------------------

#: The fixtures' flags, by outcome.
CONVERTED = {
    "beta-tools",
    "button-color",
    "checkout-banner",
    "country-gate",
    "premium-features",
}
WARNED = {
    "bucket-flag",
    "client-flag",
    "migration-flag",
    "new-search",
    "search-ranking",
}
NOT_CONVERTED = {
    "Checkout.V2",
    "NewCheckout",
    "attribute-path",
    "date-gate",
    "future-field",
    "mixed-types",
    "no-off",
    "odd-weights",
    "off-is-true",
    "org-gate",
    "prefix-not",
    "production-only",
    "requires-off",
    "requires-refused",
    "rule-many-values",
    "staging-flag",
    "too-deep-value",
    "unknown-operator",
    "uses-excluded",
    "values-differ",
}


def test_the_fixtures_convert_to_a_document_the_import_reads(converted):
    document = converted["document"]
    assert validate_document(document, known_flags=()) == []
    assert document["format"] == "controlvar-flags"
    assert document["format_version"] == 1
    assert document["source"]["tool"] == "launchdarkly"
    # Never Controlvar's own bucketing: the import always warns.
    assert document["bucketing"] == {"rollout": "launchdarkly", "split": "launchdarkly"}
    assert serialise_document(document) == converted["bytes"]


def test_every_flag_is_converted_warned_or_noted(converted):
    document = converted["document"]
    flags = by_key(document)
    warned = {w["key"] for w in document["conversion"]["warnings"]} - {SOURCE}
    assert set(flags) == CONVERTED | WARNED
    assert warned == WARNED
    assert set(refused(document)) == NOT_CONVERTED


def _source_counts(*files: Path) -> Dict[str, int]:
    """Each kind's items in the fixtures, counted from the files."""
    counts = {"flag": 0, "segment": 0, "rule": 0, "clause": 0, "target": 0}
    keys = set()
    for path in files:
        data = json.loads(path.read_text(encoding="utf-8"))
        for key, flag in data["flags"].items():
            if flag.get("deleted"):
                continue
            keys.add(key)
            counts["target"] += len(flag.get("targets") or [])
            counts["target"] += len(flag.get("contextTargets") or [])
            for rule in flag.get("rules") or []:
                counts["rule"] += 1
                counts["clause"] += len(rule.get("clauses") or [])
        for segment in data["segments"].values():
            if segment.get("deleted"):
                continue
            counts["segment"] += 1
            for rule in segment.get("rules") or []:
                counts["rule"] += 1
                counts["clause"] += len(rule.get("clauses") or [])
    counts["flag"] = len(keys)
    return counts


def test_every_item_is_counted_once(monkeypatch):
    """Flags, segments, rules, clauses and targets: converted + warned + not
    converted = what the files hold."""
    files = {
        "production": json.loads(PRODUCTION.read_text(encoding="utf-8")),
        "staging": json.loads(STAGING.read_text(encoding="utf-8")),
    }
    conversion = convert_launchdarkly.convert(files, SOURCE, "test")
    source = _source_counts(PRODUCTION, STAGING)
    for kind, count in source.items():
        outcomes = conversion.tally.of(kind)
        assert sum(outcomes.values()) == count, (kind, outcomes, count)
    assert conversion.tally.of("flag") == {
        "converted": len(CONVERTED),
        "warned": len(WARNED),
        "not_converted": len(NOT_CONVERTED),
    }
    assert conversion.tally.of("clause")["warned"] == 2  # the regex, in each file
    # Counted in each file: old-flag and gone-users are in both.
    assert dict(conversion.deleted) == {"flag": 3, "segment": 2}


def test_a_key_is_never_rewritten(converted):
    """``NewCheckout`` would be a Controlvar key in lowercase, and
    ``Checkout.V2`` with a hyphen: neither is converted under another key."""
    document = converted["document"]
    for key in ("Checkout.V2", "NewCheckout"):
        assert refused(document)[key].startswith("Its key is not a Controlvar key")
    keys = {flag["key"] for flag in document["flags"]}
    assert keys == CONVERTED | WARNED
    assert not keys & {"newcheckout", "checkout-v2", "checkout.v2"}


def test_a_flag_is_named_by_its_key(converted):
    flags = converted["document"]["flags"]
    assert {flag["key"] for flag in flags} == CONVERTED | WARNED
    for flag in flags:
        assert flag["name"] == flag["key"]
        assert (flag["description"], flag["tags"]) == (None, None)


def test_deleted_items_are_skipped_and_counted(converted):
    keys = set(by_key(converted["document"])) | set(refused(converted["document"]))
    assert "old-flag" not in keys and "retired-flag" not in keys
    assert "gone-users" not in refused(converted["document"], "segment")
    assert "5 deleted items skipped" in converted["stderr"]


def test_the_fixed_warning_comes_first(converted):
    warnings = converted["document"]["conversion"]["warnings"]
    assert warnings[0] == {"key": SOURCE, "warning": FIXED_WARNING}
    assert converted["stderr"].splitlines()[0] == FIXED_WARNING
    for words in (
        "no names, descriptions, tags or scheduled changes",
        "place users differently",
        "an attribute whose value is a list",
        "a value of another type than the rule's",
        "fewer than three parts",
    ):
        assert words in FIXED_WARNING
    # The fourth kind, after the three.
    assert FIXED_WARNING.endswith(" " + NESTED_ATTRIBUTES)
    assert NESTED_ATTRIBUTES == (
        "Controlvar also finds an attribute inside a nested object or under a "
        "`user.`, `device.` or `app.` prefix, so a rule on `country` matches "
        '`{"user": {"country": "us"}}`; LaunchDarkly reads only the attribute '
        "named."
    )


def test_an_environment_comes_from_its_option(tmp_path):
    """A file's name is never read for its environment."""
    named_staging = tmp_path / "staging.json"
    named_staging.write_bytes(PRODUCTION.read_bytes())
    code, out, err = invoke(
        ["launchdarkly", "--source", SOURCE, "--production", str(named_staging)]
    )
    assert code == 0, err
    banner = by_key(json.loads(out))["checkout-banner"]["environments"]
    assert banner["production"]["is_active"] is True
    assert banner["staging"] == {
        "is_active": False,
        "rollout_percentage": 0,
        "targeting_rules": None,
        "split": None,
    }
    code, out, err = invoke(
        [
            "launchdarkly",
            "--source",
            SOURCE,
            "--production",
            str(STAGING),
            "--development",
            str(PRODUCTION),
        ]
    )
    banner = by_key(json.loads(out))["checkout-banner"]["environments"]
    assert banner["production"]["is_active"] is False
    assert banner["development"]["is_active"] is True
    assert "No staging file was given: every flag is off in staging." in err


def test_segment_ids_name_the_source_project(tmp_path):
    expected = str(
        uuid.uuid5(
            uuid.UUID("0cf90063-d5d4-4dea-b059-f2fe5f10abde"),
            "launchdarkly/demo-project/production/segment/beta-testers",
        )
    )
    assert (
        segment_id("demo-project", "production", "segment", "beta-testers") == expected
    )
    ids = {}
    for source in ("demo-project", "other-project", "demo-project"):
        argv = ["launchdarkly", "--source", source, "--production", str(PRODUCTION)]
        code, out, _ = invoke(argv)
        assert code == 0
        ids.setdefault(source, []).append(
            {s["id"] for s in json.loads(out)["segments"]}
        )
    first, again = ids["demo-project"]
    assert first == again
    assert expected in first
    assert not first & ids["other-project"][0]


def test_the_mapping(converted):
    flags = by_key(converted["document"])
    production = {
        key: flag["environments"]["production"] for key, flag in flags.items()
    }
    assert production["new-search"]["rollout_percentage"] == 30
    assert production["button-color"]["split"] == [
        {"value": "blue", "weight": 40},
        {"value": "green", "weight": 30},
        {"value": "red", "weight": 30},
    ]
    assert (flags["button-color"]["on_value"], flags["button-color"]["off_value"]) == (
        "blue",
        "grey",
    )
    assert flags["premium-features"]["prerequisites"] == [
        {"key": "checkout-banner", "is": "on"}
    ]
    rules = production["checkout-banner"]["targeting_rules"]["rules"]
    assert [rule["id"] for rule in rules] == ["targets-0", "rule-staff"]
    country = production["country-gate"]["targeting_rules"]["rules"][0]["rule"]
    assert country["conditions"][0] == {
        "attribute": "country",
        "operator": "not_in",
        "value": ["XX", "YY"],
    }
    regex = production["search-ranking"]["targeting_rules"]["rules"][0]
    assert regex["value"] == "experimental"
    assert regex["rule"]["conditions"][0]["operator"] == "match_regex"


def test_the_fixture_serves_what_launchdarkly_serves(converted):
    """Users whose LaunchDarkly answers can be worked out by hand."""
    flags = Converted(converted["document"])
    cases = [
        ("checkout-banner", "user-1", {}, True),  # a target
        ("checkout-banner", "someone", {"email": "a@example.com"}, True),
        ("checkout-banner", "someone", {"email": "a@example.org"}, False),
        ("beta-tools", "user-3", {}, True),  # key in [...]
        ("beta-tools", "user-5", {}, False),
        ("premium-features", "user-1", {"plan": "pro"}, True),
        ("premium-features", "staff-7", {}, False),  # not targeted by banner
        ("premium-features", "user-2", {"plan": "free"}, False),
        ("country-gate", "user-5", {"country": "PT"}, True),
        ("country-gate", "user-5", {"country": "XX"}, False),
        ("country-gate", "user-5", {}, False),  # no attribute: no match
        ("country-gate", "user-7", {"country": "PT"}, False),
        ("search-ranking", "u", {"email": "qa-1@example.com"}, "experimental"),
        ("search-ranking", "u", {"email": "dev@example.com"}, "standard"),
    ]
    for key, user, context, expected in cases:
        assert values_equal(flags.value(key, user, context), expected), (key, user)


def test_a_rule_serves_one_value_to_a_percentage(tmp_path):
    # A quarter of the users the rule matches get "fancy"; the rest the off value.
    rollout = {
        "variations": [
            {"variation": 0, "weight": 75000},
            {"variation": 2, "weight": 25000},
        ]
    }
    flags = {
        "rule-share": {
            "on": True,
            "variations": ["off", "plain", "fancy"],
            "offVariation": 0,
            "fallthrough": {"variation": 1},
            "rules": [
                {"rollout": rollout, "clauses": []},
                {"variation": 0, "clauses": []},
            ],
        },
        "off-share": boolean_flag(
            rules=[
                {
                    "rollout": {
                        "variations": [
                            {"variation": 0, "weight": 25000},
                            {"variation": 1, "weight": 75000},
                        ]
                    },
                    "clauses": [],
                }
            ]
        ),
    }
    path = write(tmp_path / "p.json", sdk(flags))
    code, out, err = invoke(["launchdarkly", "--source", "p", "--production", path])
    assert code == 0, err
    flags = by_key(json.loads(out))
    first, second = flags["rule-share"]["environments"]["production"][
        "targeting_rules"
    ]["rules"]
    assert (first["rollout_percentage"], first["value"]) == (25, "fancy")
    assert second["rollout_percentage"] == 0 and "value" not in second
    (rule,) = flags["off-share"]["environments"]["production"]["targeting_rules"][
        "rules"
    ]
    assert rule["rollout_percentage"] == 25 and "value" not in rule


def test_what_is_warned(converted):
    from backend.scripts.convert_launchdarkly import (
        BUCKET_BY,
        DROPPED,
        DROPPED_SETTINGS,
        EXPERIMENT,
        PATTERN,
        SEED,
    )

    def dropped(*names):
        return {DROPPED.format(setting=DROPPED_SETTINGS[name]) for name in names}

    warned: Dict[str, set] = {}
    for entry in converted["document"]["conversion"]["warnings"][1:]:
        warned.setdefault(entry["key"], set()).add(entry["warning"])
    assert warned == {
        SOURCE: {"No development file was given: every flag is off in development."},
        "bucket-flag": {BUCKET_BY, SEED, EXPERIMENT},
        "client-flag": dropped(
            "clientSideAvailability",
            "samplingRatio",
            "excludeFromSummaries",
            "debugEventsUntilDate",
        ),
        "migration-flag": dropped("migration"),
        "new-search": dropped("trackEvents"),
        "search-ranking": {PATTERN},
    }


#: Why each of the fixtures' flags is not converted: the start of its note.
WHY = {
    "Checkout.V2": "Its key is not a Controlvar key",
    "NewCheckout": "Its key is not a Controlvar key",
    "attribute-path": "Rule 1, clause 1, reads an attribute by a reference",
    "date-gate": "Rule 1, clause 1, compares dates (before or after)",
    "future-field": "It has a field this converter does not read (scheduledChanges)",
    "mixed-types": "Its variations are not all of one type",
    "no-off": "It has no off variation",
    "odd-weights": "Its fallthrough has weights that are not whole percentages",
    "off-is-true": "A boolean flag's off value is false in Controlvar",
    "org-gate": "Rule 1, clause 1, targets a context kind other than user",
    "prefix-not": "Rule 1, clause 1, negates an operator (startsWith)",
    "production-only": "It is not in the staging file",
    "requires-off": "It requires another flag's off variation",
    "requires-refused": "It requires no-off, which is not converted",
    "rule-many-values": "Rule 1 rolls out several values",
    "staging-flag": "It is not in the production file",
    "too-deep-value": "Controlvar would refuse it (invalid)",
    "unknown-operator": 'Rule 1, clause 1, uses LaunchDarkly\'s operator "fancyMatch"',
    "uses-excluded": "Rule 1, clause 1, uses a segment that is not converted",
    "values-differ": "Its variations or its off variation differ between environments",
}
#: And each segment, in both files.
SEGMENTS_WHY = {
    "big-users": "it is a big segment",
    "excluded-users": "it excludes users",
    "weighted-users": "rule 1 includes only a percentage of the users it matches",
}


def test_what_is_not_converted_and_why(converted):
    notes = refused(converted["document"])
    assert set(notes) == set(WHY)
    for key, start in WHY.items():
        assert notes[key].startswith(start), key
    segments = [
        n
        for n in converted["document"]["conversion"]["not_converted"]
        if n["kind"] == "segment"
    ]
    assert len(segments) == 2 * len(SEGMENTS_WHY)
    for note in segments:
        environment, reason = note["reason"].split(": ", 1)
        assert environment in ("In production", "In staging")
        assert reason.startswith(SEGMENTS_WHY[note["key"]]), note


#: A clause, and the start of the note of the flag it is in.
CLAUSES_REFUSED = [
    (
        {"attribute": "kind", "op": "in", "values": ["user"]},
        "Rule 1, clause 1, matches the context kind",
    ),
    (
        {"attribute": "anonymous", "op": "in", "values": [False]},
        "Rule 1, clause 1, reads anonymous",
    ),
    (
        {"attribute": "email", "op": "endsWith", "values": ["x"], "negate": True},
        "Rule 1, clause 1, negates an operator (endsWith)",
    ),
    (
        {"attribute": "email", "op": "matches", "values": ["x"], "negate": True},
        "Rule 1, clause 1, negates an operator (matches)",
    ),
    (
        {"attribute": "age", "op": "lessThan", "values": [3], "negate": True},
        "Rule 1, clause 1, negates an operator (lessThan)",
    ),
    (
        {"attribute": "v", "op": "semVerLessThan", "values": ["1.0.0"], "negate": True},
        "Rule 1, clause 1, negates an operator (semVerLessThan)",
    ),
    (
        {"attribute": "when", "op": "before", "values": [0]},
        "Rule 1, clause 1, compares dates",
    ),
    (
        {"attribute": "key", "op": "startsWith", "values": ["a"]},
        "Rule 1, clause 1, compares the user key",
    ),
    (
        {"attribute": "has space", "op": "in", "values": ["a"]},
        "Rule 1, clause 1, reads an attribute whose name",
    ),
]


@pytest.mark.parametrize(
    "clause,start", CLAUSES_REFUSED, ids=[c[1] for c in CLAUSES_REFUSED]
)
def test_a_clause_without_an_equivalent_is_refused(tmp_path, clause, start):
    flag = boolean_flag(rules=[{"variation": 0, "clauses": [clause]}])
    path = write(tmp_path / "p.json", sdk({"case": flag}))
    code, out, err = invoke(["launchdarkly", "--source", "p", "--production", path])
    assert code == 0, err
    assert refused(json.loads(out))["case"].startswith(start)


def test_a_flag_using_more_than_10_segments_is_refused(tmp_path):
    clauses = [{"attribute": "key", "op": "in", "values": [f"u{i}"]} for i in range(11)]
    rules = [{"variation": 0, "clauses": [clause]} for clause in clauses]
    path = write(tmp_path / "p.json", sdk({"case": boolean_flag(rules=rules)}))
    code, out, _ = invoke(["launchdarkly", "--source", "p", "--production", path])
    assert code == 0
    assert refused(json.loads(out))["case"].startswith(
        "It uses more than 10 segments in production"
    )


def test_a_segment_of_both_users_and_rules_is_refused(tmp_path):
    segment = {
        "included": ["u1"],
        "rules": [{"clauses": [{"attribute": "a", "op": "in", "values": [1]}]}],
    }
    path = write(tmp_path / "p.json", sdk({}, {"both": segment}))
    code, out, _ = invoke(["launchdarkly", "--source", "p", "--production", path])
    assert code == 0
    assert refused(json.loads(out), "segment")["both"].startswith(
        "In production: it has both included users and rules"
    )


def test_a_negated_in_contains_or_segment_match_converts(tmp_path):
    clauses = [
        {"attribute": "country", "op": "in", "values": ["XX"], "negate": True},
        {"attribute": "email", "op": "contains", "values": ["a", "b"], "negate": True},
        {"attribute": "", "op": "segmentMatch", "values": ["listed"], "negate": True},
    ]
    flag = boolean_flag(rules=[{"variation": 0, "clauses": clauses}])
    segments = {"listed": {"included": ["u1"]}}
    path = write(tmp_path / "p.json", sdk({"case": flag}, segments))
    code, out, err = invoke(["launchdarkly", "--source", "p", "--production", path])
    assert code == 0, err
    document = json.loads(out)
    (rule,) = by_key(document)["case"]["environments"]["production"]["targeting_rules"][
        "rules"
    ]
    assert [c["operator"] for c in rule["rule"]["conditions"]] == [
        "not_in",
        "not_contains",
        "not_contains",
        "not_in_segment",
    ]
    flags = Converted(document)
    assert flags.value("case", "u2", {"country": "PT", "email": "c"}) is True
    assert flags.value("case", "u1", {"country": "PT", "email": "c"}) is False
    assert flags.value("case", "u2", {"country": "PT", "email": "b"}) is False


def test_stderr_lists_at_most_100_notes(tmp_path):
    flags = {f"F{i:03d}": boolean_flag() for i in range(150)}
    path = write(tmp_path / "p.json", sdk(flags))
    code, out, err = invoke(["launchdarkly", "--source", "p", "--production", path])
    assert code == 0
    # The fixed warning, then 100 notes (two say which files were not given),
    # then the count of the rest, then the summary.
    lines = err.splitlines()
    assert lines[0] == FIXED_WARNING
    assert lines[101] == "... and 52 more; the document's conversion lists every one."
    assert len(lines) == 103
    assert len(json.loads(out)["conversion"]["not_converted"]) == 150


def test_the_caps():
    assert convert_flags.MAX_INPUT_BYTES == 16 * 1024 * 1024
    assert convert_flags.MAX_DEPTH == 64
    assert convert_flags.MAX_NOTE_LINES == 100


def test_context_targets_set_the_order_of_the_target_lists(tmp_path):
    """With ``contextTargets``, LaunchDarkly takes the lists in their order,
    a user entry with no values standing for the ``targets`` list of its
    variation: here the list of "b" before the list of "a"."""
    flag = {
        "on": True,
        "variations": ["off", "a", "b"],
        "offVariation": 0,
        "fallthrough": {"variation": 0},
        "targets": [
            {"values": ["both", "only-a"], "variation": 1},
            {"values": ["both", "only-b"], "variation": 2},
        ],
        "contextTargets": [
            {"contextKind": "user", "values": [], "variation": 2},
            {"contextKind": "user", "values": [], "variation": 1},
        ],
    }
    path = write(tmp_path / "p.json", sdk({"case": flag}))
    code, out, err = invoke(["launchdarkly", "--source", "p", "--production", path])
    assert code == 0, err
    flags = Converted(json.loads(out))
    assert flags.value("case", "both", {}) == "b"
    assert flags.value("case", "only-a", {}) == "a"
    assert flags.value("case", "only-b", {}) == "b"
    assert flags.value("case", "nobody", {}) == "off"


def test_the_first_list_that_holds_a_key_decides(tmp_path):
    """Lists of one variation become one segment; a key an earlier list of
    another variation holds stays with that one."""
    flag = {
        "on": True,
        "variations": ["off", "a", "b"],
        "offVariation": 0,
        "fallthrough": {"variation": 0},
        "targets": [
            {"values": ["first"], "variation": 1},
            {"values": ["listed-twice"], "variation": 2},
            {"values": ["listed-twice", "last"], "variation": 1},
        ],
    }
    path = write(tmp_path / "p.json", sdk({"case": flag}))
    code, out, err = invoke(["launchdarkly", "--source", "p", "--production", path])
    assert code == 0, err
    flags = Converted(json.loads(out))
    assert flags.value("case", "listed-twice", {}) == "b"
    assert flags.value("case", "first", {}) == "a"
    assert flags.value("case", "last", {}) == "a"


# --- the three kinds of difference, one case each ---------------------------

#: ``(name, clause, context, what LaunchDarkly serves, what Controlvar serves)``.
DIFFERENCES = [
    (
        "a list attribute, in",
        {"attribute": "groups", "op": "in", "values": ["beta"]},
        {"groups": ["beta", "staff"]},
        True,
        False,
    ),
    (
        "a list attribute, negated in",
        {"attribute": "groups", "op": "in", "values": ["blocked"], "negate": True},
        {"groups": ["blocked"]},
        False,
        True,
    ),
    (
        "a value of another type",
        {"attribute": "plan", "op": "in", "values": ["1"]},
        {"plan": 1},
        False,
        True,
    ),
    (
        "a short version",
        {"attribute": "version", "op": "semVerEqual", "values": ["2.0.0"]},
        {"version": "2"},
        True,
        False,
    ),
    (
        "a nested attribute",
        {"attribute": "country", "op": "in", "values": ["us"]},
        {"user": {"country": "us"}},
        False,
        True,
    ),
]


@pytest.mark.parametrize(
    "name,clause,context,launchdarkly,controlvar",
    DIFFERENCES,
    ids=[d[0] for d in DIFFERENCES],
)
def test_the_named_differences(
    tmp_path, name, clause, context, launchdarkly, controlvar
):
    flag = boolean_flag(rules=[{"id": "r", "variation": 0, "clauses": [clause]}])
    path = write(tmp_path / "p.json", sdk({"case": flag}))
    code, out, err = invoke(["launchdarkly", "--source", "p", "--production", path])
    assert code == 0, err
    served = Converted(json.loads(out)).value("case", "user-1", context)
    assert served is controlvar
    assert served is not launchdarkly


def test_a_pattern_is_not_evaluated_against_a_value_longer_than_256_characters(
    tmp_path,
):
    """LaunchDarkly matches a value of any length; Controlvar evaluates no
    pattern against a value past ``MAX_REGEX_INPUT`` and turns the flag off
    for that request, unless an earlier rule matched first. A segment's
    membership is decided before any rule, so a pattern in a segment's rule
    turns off every flag using it, whatever the order of the rules, and every
    group of the segment is evaluated. Each warning says so, with the engine's
    own number."""
    pattern = {"attribute": "email", "op": "matches", "values": ["^a"]}
    pro = {"attribute": "plan", "op": "in", "values": ["pro"]}

    def rule(rule_id, clause):
        return {"id": rule_id, "variation": 0, "clauses": [clause]}

    def in_segment(name):
        return {"attribute": "", "op": "segmentMatch", "values": [name]}

    flags = {
        "pattern": boolean_flag(rules=[rule("p", pattern)]),
        "pattern-first": boolean_flag(rules=[rule("p", pattern), rule("q", pro)]),
        "match-first": boolean_flag(rules=[rule("q", pro), rule("p", pattern)]),
        "segment-after": boolean_flag(
            rules=[rule("q", pro), rule("s", in_segment("S"))]
        ),
        "segment-second-rule": boolean_flag(rules=[rule("s", in_segment("S2"))]),
    }
    segments = {
        "S": {"rules": [{"clauses": [pattern]}]},
        "S2": {"rules": [{"clauses": [pro]}, {"clauses": [pattern]}]},
    }
    path = write(tmp_path / "p.json", sdk(flags, segments))
    code, out, err = invoke(["launchdarkly", "--source", "p", "--production", path])
    assert code == 0, err
    document = json.loads(out)
    served = Converted(document)
    # (flag, characters, plan, what LaunchDarkly serves, what Controlvar serves)
    for key, length, plan, launchdarkly, controlvar in (
        ("pattern", 256, "free", True, True),
        ("pattern", 257, "free", True, False),
        ("pattern-first", 257, "pro", True, False),
        ("match-first", 257, "pro", True, True),
        ("match-first", 257, "free", True, False),
        ("segment-after", 256, "pro", True, True),
        ("segment-after", 257, "pro", True, False),
        ("segment-second-rule", 256, "pro", True, True),
        ("segment-second-rule", 257, "pro", True, False),
    ):
        context = {"plan": plan, "email": "a" * length}
        value, reason = served.evaluated(key, "u", context)
        assert value is controlvar, (key, length, plan)
        if key.startswith("segment-") and length > MAX_REGEX_INPUT:
            assert reason == "error", (key, length, plan, reason)
        assert launchdarkly is True  # LaunchDarkly evaluates it at any length
    assert f"longer than {MAX_REGEX_INPUT} characters" in convert_launchdarkly.PATTERN
    assert "unless a rule before it matches" in convert_launchdarkly.PATTERN
    segment_pattern = convert_launchdarkly.SEGMENT_PATTERN
    assert f"longer than {MAX_REGEX_INPUT} characters" in segment_pattern
    assert segment_pattern.endswith(
        "such a request gets every flag that uses the segment disabled, with "
        "reason error, whatever the order of the rules."
    )
    warned = {
        (entry["key"], entry["warning"])
        for entry in document["conversion"]["warnings"][1:]
    }
    for name in ("S", "S2"):
        assert (name, f"In production: {segment_pattern}") in warned
        assert (name, f"In production: {convert_launchdarkly.PATTERN}") not in warned
    assert ("pattern", convert_launchdarkly.PATTERN) in warned


@pytest.mark.parametrize("segments,code", [(50, 0), (51, 3)])
def test_a_segment_rule_counts_its_pattern_once_for_each_combination(
    tmp_path, segments, code
):
    """A segment's rule becomes one group for each combination of its other
    clauses' values, each with the rule's pattern. The files' count reads one
    pattern a segment; the document's check counts every repeat: 50 segments
    of 10 hold 500 regular expressions and convert, 51 pass the bound and exit
    3 with nothing written."""
    names = [f"n{i}" for i in range(10)]
    rule = {
        "clauses": [
            {"attribute": "email", "op": "matches", "values": ["^a"]},
            {"attribute": "name", "op": "startsWith", "values": names},
        ]
    }
    data = sdk({}, {f"s{i:02d}": {"rules": [rule]} for i in range(segments)})
    assert convert_launchdarkly.check_bounds({"production": data}) is None
    path = write(tmp_path / "p.json", data)
    found, out, err = invoke(["launchdarkly", "--source", "p", "--production", path])
    if code == 3:
        assert (found, out) == (3, b""), err
        return
    assert found == 0, err
    document = json.loads(out)
    assert len(document["segments"]) == segments
    regex = [
        condition
        for segment in document["segments"]
        for group in segment["rules"]["groups"]
        for condition in group["conditions"]
        if condition["operator"] == "regex"
    ]
    assert len(regex) == MAX_PATTERNS == 500
    assert validate_document(document) == []


@pytest.mark.parametrize("patterns", [10, 11])
def test_a_rule_converts_with_at_most_the_regex_conditions_a_flag_holds(
    tmp_path, patterns
):
    """A flag's rules hold at most 10 regex conditions in Controlvar
    (``MAX_REGEX_CONDITIONS``): a rule matching that many regular expressions
    converts, and with one more the flag is not converted, with a sentence."""
    path = write(tmp_path / "p.json", sdk(_patterned(patterns)))
    code, out, err = invoke(["launchdarkly", "--source", "p", "--production", path])
    assert code == 0, err
    document = json.loads(out)
    if patterns == 10:
        assert set(by_key(document)) == {"patterned-000"}
        assert refused(document) == {}
    else:
        assert by_key(document) == {}
        assert set(refused(document)) == {"patterned-000"}
        assert refused(document)["patterned-000"].startswith(
            "Controlvar would refuse it"
        )
    # The literal stands for the import's cap.
    assert MAX_REGEX_CONDITIONS == 10


# --- exit codes and the reading order ---------------------------------------


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["another-tool", "--source", "p", "--production", "x"],
        ["launchdarkly", "--production", "x"],
        ["launchdarkly", "--source", "p"],
        ["launchdarkly", "--source", "p", "--production"],
        ["launchdarkly", "--source", "p", "--production", "x", "--production", "y"],
        ["launchdarkly", "--source", "p", "--production", "x", "--test", "y"],
        ["launchdarkly", "--source", "a/b", "--production", "x"],
        ["launchdarkly", "--source", "", "--production", "x"],
    ],
)
def test_an_option_missing_or_wrong_exits_2(argv):
    code, out, err = invoke(argv)
    assert (code, out) == (2, b"")
    assert "Traceback" not in err


def test_a_defect_exits_1_with_a_sentence_and_no_traceback(monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("SENTINEL-defect")

    monkeypatch.setattr(convert_launchdarkly, "convert", broken)
    code, out, err = invoke(ARGS)
    assert (code, out, err) == (1, b"", convert_flags.FAILED + "\n")


def test_a_value_error_past_the_parse_is_a_defect_too(monkeypatch):
    """Only the parse turns a ValueError into exit 2 (the file is not
    JSON); one raised later is the converter's own."""

    def broken(*args, **kwargs):
        raise ValueError("SENTINEL-defect")

    monkeypatch.setattr(convert_launchdarkly, "convert", broken)
    code, out, err = invoke(ARGS)
    assert (code, out, err) == (1, b"", convert_flags.FAILED + "\n")


def test_a_file_that_cannot_be_read_exits_2(tmp_path):
    code, out, err = invoke(
        ["launchdarkly", "--source", "p", "--production", str(tmp_path / "none.json")]
    )
    assert (code, out, err) == (2, b"", "The --production file cannot be read.\n")


class Counting:
    """``open`` that counts the bytes each read gives."""

    def __init__(self) -> None:
        self.read = 0

    def __call__(self, path, mode):
        handle = open(path, mode)
        spy = self

        class Handle:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                handle.close()

            def read(self, size=-1):
                data = handle.read(size)
                spy.read += len(data)
                return data

        return Handle()


def test_a_file_past_the_cap_is_not_parsed(tmp_path, monkeypatch):
    monkeypatch.setattr(convert_flags, "MAX_INPUT_BYTES", 1000)
    path = tmp_path / "big.json"
    path.write_bytes(b'{"flags": {}, "segments": {}}' + b" " * 1000)
    spy = Counting()
    monkeypatch.setattr(convert_flags, "_open", spy)
    parse = mock.Mock(side_effect=AssertionError("parsed"))
    monkeypatch.setattr(convert_flags.json, "loads", parse)
    code, out, err = invoke(
        ["launchdarkly", "--source", "p", "--production", str(path)]
    )
    assert (code, out) == (2, b"")
    assert "most 1,000" in err
    assert spy.read == 0  # its size is read before it is
    assert not parse.called


def test_a_file_that_grows_is_read_to_the_cap_plus_one(tmp_path, monkeypatch):
    monkeypatch.setattr(convert_flags, "MAX_INPUT_BYTES", 1000)
    path = tmp_path / "growing.json"
    path.write_bytes(b" " * 5000)
    # Its size was read as 2 bytes; it has grown since.
    monkeypatch.setattr(convert_flags, "_stat", lambda p, **k: mock.Mock(st_size=2))
    spy = Counting()
    monkeypatch.setattr(convert_flags, "_open", spy)
    code, _, _ = invoke(["launchdarkly", "--source", "p", "--production", str(path)])
    assert code == 2
    assert spy.read == 1001


def test_the_files_together_are_capped(tmp_path, monkeypatch):
    monkeypatch.setattr(convert_flags, "MAX_INPUT_BYTES", 1000)
    one = write(tmp_path / "one.json", sdk({"a": boolean_flag()}))
    two = tmp_path / "two.json"
    two.write_bytes(b'{"flags": {}, "segments": {}}' + b" " * 990)
    spy = Counting()
    monkeypatch.setattr(convert_flags, "_open", spy)
    code, _, err = invoke(
        ["launchdarkly", "--source", "p", "--production", one, "--staging", str(two)]
    )
    assert code == 2 and spy.read == 0, err


@pytest.mark.parametrize(
    "text,sentence",
    [
        ('{"flags": {"a": {"x": NaN}}, "segments": {}}', "not finite"),
        ('{"flags": {"a": {"x": Infinity}}, "segments": {}}', "not finite"),
        ('{"flags": {"a": {"x": -Infinity}}, "segments": {}}', "not finite"),
        ('{"flags": {"a": {"x": 1e400}}, "segments": {}}', "not finite"),
        ('{"flags": {"a": {"x": 1, "x": 2}}, "segments": {}}', "same key twice"),
        ('{"flags": {}, "segments": {}, "flags": {}}', "same key twice"),
        (
            '{"flags": {"a": {"x": ' + "1" * 5000 + "}}, " + '"segments": {}}',
            "not JSON",
        ),
        ("{not json", "not JSON"),
        ("[" * 100_000 + "]" * 100_000, "deeper than 64"),
        ('{"flags": ' + "[" * 900 + "]" * 900 + ', "segments": {}}', "deeper than 64"),
    ],
    ids=[
        "NaN",
        "Infinity",
        "-Infinity",
        "1e400",
        "duplicate",
        "duplicate at the top",
        "5000 digits",
        "not JSON",
        "100000 deep",
        "900 deep",
    ],
)
def test_a_file_that_is_not_json_exits_2(tmp_path, text, sentence):
    path = tmp_path / "bad.json"
    path.write_text(text, encoding="utf-8")
    code, out, err = invoke(
        ["launchdarkly", "--source", "p", "--production", str(path)]
    )
    assert (code, out) == (2, b"")
    assert sentence in err and "Traceback" not in err


def test_invalid_utf8_exits_2(tmp_path):
    path = tmp_path / "bytes.json"
    path.write_bytes(b'{"flags": {"\xff": {}}, "segments": {}}')
    code, out, err = invoke(
        ["launchdarkly", "--source", "p", "--production", str(path)]
    )
    assert (code, out, "not JSON" in err) == (2, b"", True)


@pytest.mark.parametrize(
    "data",
    [
        [],
        {"flags": {}},
        {"segments": {}},
        {"flags": [], "segments": {}},
        {"flags": {}, "segments": None},
    ],
)
def test_a_file_without_both_objects_exits_2(tmp_path, data):
    path = write(tmp_path / "p.json", data)
    code, out, err = invoke(["launchdarkly", "--source", "p", "--production", path])
    assert (code, out) == (2, b"")
    assert "no flags object or no segments object" in err


def test_more_top_level_fields_are_warned(tmp_path):
    path = write(tmp_path / "p.json", {**sdk({"a": boolean_flag()}), "extra": {}})
    code, out, err = invoke(["launchdarkly", "--source", "p", "--production", path])
    assert code == 0
    warnings = [w["warning"] for w in json.loads(out)["conversion"]["warnings"]]
    assert any("top-level fields besides flags and segments" in w for w in warnings)


def test_the_bounds_come_before_any_flag_is_converted(tmp_path, monkeypatch):
    spy = mock.Mock(wraps=convert_launchdarkly._flag)
    monkeypatch.setattr(convert_launchdarkly, "_flag", spy)
    path = write(tmp_path / "p.json", sdk({f"f{i}": {} for i in range(1001)}))
    code, out, err = invoke(["launchdarkly", "--source", "p", "--production", path])
    assert (code, out) == (3, b"")
    assert "1,001 flags" in err
    assert spy.call_count == 0


def test_too_many_user_ids_exits_3(tmp_path):
    segment = {"included": [f"u{i}" for i in range(100_001)]}
    path = write(tmp_path / "p.json", sdk({}, {"s": segment}))
    code, out, err = invoke(["launchdarkly", "--source", "p", "--production", path])
    assert (code, out) == (3, b"")
    assert "100,001 user keys" in err


def test_too_many_segments_exits_3(tmp_path):
    segments = {f"s{i}": {"included": ["u"]} for i in range(201)}
    path = write(tmp_path / "p.json", sdk({}, segments))
    code, out, err = invoke(["launchdarkly", "--source", "p", "--production", path])
    assert (code, out) == (3, b"")


def _patterned(*counts: int) -> Dict[str, Any]:
    """A flag for each of *counts*, one rule matching that many regular
    expressions, each different."""
    flags = {}
    for index, count in enumerate(counts):
        values = [f"^p{index:03d}-{n}$" for n in range(count)]
        clause = {"attribute": "email", "op": "matches", "values": values}
        flags[f"patterned-{index:03d}"] = boolean_flag(
            rules=[{"id": "r", "variation": 0, "clauses": [clause]}]
        )
    return flags


def test_501_regular_expressions_exit_3_before_any_flag_is_converted(
    tmp_path, monkeypatch
):
    """Flags' and segments' matches clauses together: 490 in flags, 1 more in
    a flag and 10 in a segment's rules are 501, past the cap."""
    spy = mock.Mock(wraps=convert_launchdarkly._flag)
    monkeypatch.setattr(convert_launchdarkly, "_flag", spy)
    values = [f"^s-{n}$" for n in range(10)]
    segment = {
        "rules": [
            {"clauses": [{"attribute": "email", "op": "matches", "values": values}]}
        ]
    }
    data = sdk(_patterned(*[10] * 49, 1), {"patterned": segment})
    path = write(tmp_path / "p.json", data)
    code, out, err = invoke(["launchdarkly", "--source", "p", "--production", path])
    assert (code, out) == (3, b"")
    assert "501 regular expressions" in err
    assert spy.call_count == 0


def test_500_regular_expressions_convert(tmp_path):
    """The cap on regular expressions is the import's bound on one flag
    document's patterns: at the cap the files convert, and the document
    holds 500."""
    assert convert_launchdarkly.MAX_COPIED_PATTERNS == MAX_PATTERNS == 500
    data = sdk(_patterned(*[10] * 50))
    assert convert_launchdarkly.check_bounds({"production": data}) is None
    path = write(tmp_path / "p.json", data)
    code, out, err = invoke(["launchdarkly", "--source", "p", "--production", path])
    assert code == 0, err
    document = json.loads(out)
    assert len(document["flags"]) == 50
    assert validate_document(document) == []


def test_a_variations_comparison_key_is_its_value_not_its_spelling():
    """Variations are compared by one key each, which two values share
    exactly when Controlvar finds them equal: 3 and 3.0, and objects whose
    keys come in another order, alike; true and 1 not."""
    key = convert_launchdarkly.comparison_key
    pairs = [
        (3, 3.0, True),
        ({"a": 1, "b": 2}, {"b": 2, "a": 1}, True),
        ({"a": [1, {"c": 3}]}, {"a": [1, {"c": 3.0}]}, True),
        (True, 1, False),
        ([1, 2], [2, 1], False),
    ]
    for first, second, equal in pairs:
        assert values_equal(first, second) is equal, (first, second)
        assert (key(first) == key(second)) is equal, (first, second)


def test_a_document_larger_than_a_request_body_exits_3_and_writes_nothing(tmp_path):
    members = [f"{i:06d}" + "x" * 94 for i in range(60_000)]
    path = write(tmp_path / "p.json", sdk({}, {"s": {"included": members}}))
    code, out, err = invoke(["launchdarkly", "--source", "p", "--production", path])
    assert (code, out) == (3, b"")
    assert "5,242,880 bytes" in err


def test_an_unknown_field_refuses_its_item(tmp_path):
    flags = {
        "named": boolean_flag(futureField=1),
        "crowded": {f"field{i}": 1 for i in range(25)},
        "long-list": boolean_flag(rules=[{"clauses": []}] * 101),
        "odd-clause": boolean_flag(
            rules=[
                {
                    "variation": 0,
                    "clauses": [{"attribute": "a", "op": "in", "values": [], "x": 1}],
                }
            ]
        ),
    }
    segments = {"seg": {"included": [], "futureField": []}}
    path = write(tmp_path / "p.json", sdk(flags, segments))
    code, out, err = invoke(["launchdarkly", "--source", "p", "--production", path])
    assert code == 0, err
    document = json.loads(out)
    notes = refused(document)
    assert (
        notes["named"] == "It has a field this converter does not read (futureField)."
    )
    assert notes["crowded"] == "It has a field this converter does not read."
    assert notes["long-list"] == "Its rules has more than 100 entries."
    assert notes["odd-clause"] == "It has a field this converter does not read (x)."
    assert "futureField" in refused(document, "segment")["seg"]
    assert document["flags"] == []


def test_a_field_every_flag_has_is_said_once(tmp_path):
    flags = {f"f{i}": boolean_flag(newField=1) for i in range(3)}
    path = write(tmp_path / "p.json", sdk(flags))
    code, _, err = invoke(["launchdarkly", "--source", "p", "--production", path])
    assert code == 0
    assert "Every flag has a field this converter does not read (newField)" in err


def test_what_controlvar_refuses_is_left_out_with_its_codes(converted):
    """The document is checked before it is written: a flag whose value is
    nested too deeply is not in it, and the note gives the reason codes."""
    assert refused(converted["document"])["too-deep-value"] == (
        "Controlvar would refuse it (invalid)."
    )
    assert "too-deep-value" not in by_key(converted["document"])


def test_a_flag_that_requires_a_left_out_flag_leaves_with_it(tmp_path):
    flags = {
        "base": boolean_flag(
            variations=[
                {
                    "a": {
                        "b": {"c": {"d": {"e": {"f": {"g": {"h": {"i": {"j": {}}}}}}}}}
                    }
                },
                {"x": 1},
            ],
            offVariation=1,
        ),
        "needs-base": boolean_flag(prerequisites=[{"key": "base", "variation": 0}]),
        "needs-needs": boolean_flag(
            prerequisites=[{"key": "needs-base", "variation": 0}]
        ),
    }
    path = write(tmp_path / "p.json", sdk(flags))
    code, out, err = invoke(["launchdarkly", "--source", "p", "--production", path])
    assert code == 0, err
    document = json.loads(out)
    assert document["flags"] == []
    assert set(refused(document)) == {"base", "needs-base", "needs-needs"}
    assert validate_document(document, known_flags=()) == []


# --- what the command repeats -----------------------------------------------


def test_notes_repeat_no_value_member_or_clause_value(tmp_path):
    """A note holds fixed text and the item's key, escaped; never a
    variation value, a clause value or a user key."""
    flags = {
        "sentinel-values": {
            "on": True,
            "variations": ["SENTINEL-value-71a2", "plain"],
            "offVariation": 1,
            "fallthrough": {"variation": 0},
            "targets": [{"values": ["SENTINEL-member-71a2"], "variation": 0}],
            "rules": [
                {
                    "variation": 0,
                    "clauses": [
                        {
                            "attribute": "when",
                            "op": "before",
                            "values": ["SENTINEL-clause-71a2"],
                        }
                    ],
                }
            ],
        },
        "\x1b[2Jscreen": boolean_flag(),
        BIDI + "flipped": boolean_flag(),
    }
    segments = {
        "sentinel-segment": {
            "included": ["SENTINEL-member-71a2"],
            "excluded": ["SENTINEL-member-71a2"],
        }
    }
    path = write(tmp_path / "p.json", sdk(flags, segments))
    code, out, err = invoke(["launchdarkly", "--source", "p", "--production", path])
    assert code == 0, err
    notes = json.dumps(json.loads(out)["conversion"])
    for text in (notes, err):
        assert "SENTINEL" not in text.replace("sentinel-values", "").replace(
            "sentinel-segment", ""
        )
        assert "\x1b" not in text and BIDI not in text
    assert '"\\\\x1b[2Jscreen"' in notes
    assert 'Flag "\\x1b[2Jscreen" is not converted' in err
    assert 'Flag "\\u202eflipped" is not converted' in err


def test_a_key_with_a_lone_surrogate_is_written_escaped(tmp_path):
    path = tmp_path / "p.json"
    path.write_text(
        '{"flags": {"\\ud800bad": {"on": true}}, "segments": {"\\udfffseg": {"excluded": ["u"]}}}',
        encoding="utf-8",
    )
    code, out, err = invoke(
        ["launchdarkly", "--source", "p", "--production", str(path)]
    )
    assert code == 0, err
    document = json.loads(out.decode("utf-8", errors="strict"))
    keys = {n["key"] for n in document["conversion"]["not_converted"]}
    assert keys == {"\\ud800bad", "\\udfffseg"}
    err.encode("ascii")


# --- where it runs ------------------------------------------------------------


def _imports(path: Path) -> set:
    found = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            found.add("." * node.level + (node.module or ""))
    return found


#: Everything each file imports. A module that can reach the network, run
#: a process or import by name would be a new line here.
IMPORTS = {
    "convert_flags.py": {
        "__future__",
        "backend.app.core.config",
        "backend.app.services.flag_document",
        "backend.scripts",
        "collections.abc",
        "json",
        "logging",
        "math",
        "os",
        "sys",
        "typing",
    },
    "convert_launchdarkly.py": {
        "__future__",
        "backend.app.core.flag_prerequisites",
        "backend.app.core.flag_values",
        "backend.app.core.targeting_adapter",
        "backend.app.schemas.flag_document",
        "backend.app.schemas.segment",
        "backend.app.services.flag_document",
        "collections",
        "collections.abc",
        "dataclasses",
        "json",
        "math",
        "re",
        "typing",
        "uuid",
    },
    "convert_unleash.py": {
        "__future__",
        "backend.app.core.flag_prerequisites",
        "backend.app.core.flag_values",
        "backend.app.core.targeting_adapter",
        "backend.app.schemas.flag_document",
        "backend.app.schemas.segment",
        "backend.app.services.flag_document",
        "backend.scripts.convert_launchdarkly",
        "collections",
        "collections.abc",
        "dataclasses",
        "json",
        "re",
        "typing",
        "uuid",
    },
}


@pytest.mark.parametrize("name", sorted(IMPORTS))
def test_the_converter_imports_nothing_else(name):
    assert _imports(REPOSITORY / "backend" / "scripts" / name) == IMPORTS[name]


def test_no_module_of_the_api_imports_a_script():
    """Converters run on the user's machine, never in the API."""
    found = []
    for root in ("backend/app", "modules/backend/app"):
        folder = REPOSITORY / root
        if not folder.is_dir():
            continue
        for path in sorted(folder.rglob("*.py")):
            for module in _imports(path):
                if module.startswith("backend.scripts") or "convert_" in module:
                    found.append(f"{path.relative_to(REPOSITORY)}: {module}")
    assert found == []


def test_converting_makes_no_network_call(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a network call")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    code, out, err = invoke(ARGS)
    assert code == 0 and out, err


def test_the_body_limit_is_the_apis():
    from backend.app.main import MAX_REQUEST_BODY_SIZE

    assert convert_flags.MAX_REQUEST_BODY_SIZE == MAX_REQUEST_BODY_SIZE


def _bare_environment(**more: str) -> Dict[str, str]:
    return {"PATH": os.defpath, **more}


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


# --- the measured worst cases (printed, never timed) ----------------------------


def _worst_cases(folder: Path) -> Dict[str, Tuple[List[str], int]]:
    """Each case's arguments and the exit code it must give."""
    cap = convert_flags.MAX_INPUT_BYTES
    cases = {}

    def file(name: str, data: bytes) -> str:
        path = folder / name
        path.write_bytes(data)
        return str(path)

    head = b'{"flags": {}, "segments": {"s": {"included": ['
    tail = b"]}}}"
    ids = []
    size = len(head) + len(tail)
    index = 0
    while size + 12 <= cap:
        item = b'"u%08d"' % index
        ids.append(item)
        size += len(item) + 1
        index += 1
    body = head + b",".join(ids) + tail
    w1 = body + b" " * (cap - len(body))
    cases["the cap, short ids"] = ([file("w1.json", w1)], 3)
    cases["the cap and one byte"] = ([file("w2.json", w1 + b" ")], 2)
    cases["100,000 deep"] = ([file("w3.json", b"[" * 100_000 + b"]" * 100_000)], 2)
    deep = b"[" * 900 + b"]" * 900
    cases["900 deep in a variation"] = (
        [
            file(
                "w3b.json",
                b'{"flags": {"f": {"variations": [' + deep + b']}}, "segments": {}}',
            )
        ],
        2,
    )
    cases["900 deep in a clause value"] = (
        [
            file(
                "w3c.json",
                b'{"flags": {"f": {"rules": [{"clauses": [{"values": ['
                + deep
                + b']}]}]}}, "segments": {}}',
            )
        ],
        2,
    )
    values = json.dumps([f"v{i}" for i in range(5)])
    clause = '{"attribute": "a", "op": "in", "values": %s}' % values
    rule = '{"variation": 0, "clauses": [%s]}' % ", ".join([clause] * 5)
    flag = (
        '{"on": true, "variations": [true, false], "offVariation": 1, '
        '"fallthrough": {"variation": 1}, "rules": [%s]}' % ", ".join([rule] * 10)
    )
    w4 = '{"flags": {%s}, "segments": {}}' % ", ".join(
        f'"f{i}": {flag}' for i in range(1000)
    )
    cases["1,000 flags of 10 rules of 5 clauses of 5 values"] = (
        [file("w4.json", w4.encode())],
        3,
    )
    w5 = (
        b'{"flags": {'
        + b",".join(b'"%d":{}' % i for i in range(1_000_001))
        + b'}, "segments": {}}'
    )
    cases["1,000,001 flags"] = ([file("w5.json", w5)], 3)
    cases["NaN at depth 3"] = (
        [file("w6a.json", b'{"flags": {"f": {"x": NaN}}, "segments": {}}')],
        2,
    )
    cases["1e400 at depth 3"] = (
        [file("w6b.json", b'{"flags": {"f": {"x": 1e400}}, "segments": {}}')],
        2,
    )
    cases["a key twice at depth 3"] = (
        [file("w6c.json", b'{"flags": {"f": {"x": 1, "x": 2}}, "segments": {}}')],
        2,
    )
    head = b'{"segments": {}, "flags": {"f": {"variations": ['
    tail = b"]}}}"
    count = (cap - len(head) - len(tail)) // len(b'{"a":0},')
    w7 = head + b",".join([b'{"a":0}'] * count) + tail
    cases["the cap of small objects"] = ([file("w7.json", w7)], 0)
    # One flag of 100 array values of about 150 KB each, differing only in
    # their last item, each served to 1%: comparing them must cost each
    # value once, not each pair of values.
    item = b"0," * 75_000
    values = b",".join(b"[" + item + b"%d]" % i for i in range(100))
    rollout = b",".join(b'{"variation": %d, "weight": 1000}' % i for i in range(100))
    w8 = (
        b'{"segments": {}, "flags": {"f": {"on": true, "offVariation": 0, '
        b'"variations": [' + values + b'], "fallthrough": {"rollout": '
        b'{"variations": [' + rollout + b"]}}}}}"
    )
    assert len(w8) < cap
    cases["100 large array values in one flag"] = ([file("w8.json", w8)], 0)
    return cases


def _measured(argv: List[str]) -> Tuple[int, int, int, float, int]:
    """Exit code, stdout and stderr bytes, seconds and peak RSS in bytes of
    one run of the command as a subprocess."""
    out = Path(argv[-1]).with_suffix(".out")
    err = Path(argv[-1]).with_suffix(".err")
    started = time.monotonic()
    with open(out, "wb") as stdout, open(err, "wb") as stderr:
        process = subprocess.Popen(
            [sys.executable, "-m", "backend.scripts.convert_flags", *argv],
            cwd=REPOSITORY,
            env=_bare_environment(),
            stdout=stdout,
            stderr=stderr,
        )
        _, status, usage = os.wait4(process.pid, 0)
    seconds = time.monotonic() - started
    process.returncode = os.waitstatus_to_exitcode(status)
    peak = usage.ru_maxrss * (1 if sys.platform == "darwin" else 1024)
    error = err.read_bytes()
    assert b"Traceback" not in error, error[-2000:]
    return process.returncode, out.stat().st_size, len(error), seconds, peak


@pytest.mark.slow
def test_the_worst_cases(tmp_path):
    """Each case: no traceback, stderr under 64 KiB, and nothing on stdout
    but a document. Times and memory are printed for the record, not
    asserted."""
    rows = []
    for name, (paths, expected) in _worst_cases(tmp_path).items():
        argv = ["launchdarkly", "--source", "w", "--production", *paths]
        code, out, err, seconds, peak = _measured(argv)
        rows.append(
            f"{name}: exit {code}, stdout {out:,} B, stderr {err:,} B, {seconds:.2f} s, {peak / 2**20:,.0f} MiB"
        )
        assert code == expected, name
        assert err < 64 * 1024, name
        assert (out > 0) == (code == 0), name
    print("\n" + "\n".join(rows))
