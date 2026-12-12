"""Importing a flag document (#2216, beta): the parts that need no database.

* The round trip of the SDK contract's flags (``tests/sdk-contract/
  ruleset-vectors.json``, read from this file's own path): each through the
  export's entry, the import's checks and the columns its writer stores, then
  evaluated; every case either answers what the file expects or belongs to a
  flag the import refuses, and the refused flags are listed exactly.
* The caps: the bounds are read first, and at most a fixed number of reasons
  is built per entry and per document, however long the lists sent are.
* The whole-document refusal (the route's 422) and what it may repeat.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.app.middleware.rate_limiter import resolve_rate_limit_bucket
from backend.app.models.feature_flag import FeatureFlag
from backend.app.schemas.flag_document import (
    MAX_LISTED_PROBLEMS,
    MAX_LISTED_REASONS,
    MAX_MEMBERS,
    MAX_TOTAL_REASONS,
    FlagDocumentFlag,
)
from backend.app.services import flag_document_import as importer
from backend.app.services.flag_document import (
    REASON_CODES,
    _flag_entry,
    check_flag,
    document_targets,
    read_document,
    validate_document,
)
from backend.app.services.sdk_ruleset import canonical_json
from backend.scripts import generate_ruleset_vectors as generator

pytestmark = [pytest.mark.unit]

#: The SDK contract's vectors, from this file's own place (no git).
VECTORS = (
    Path(__file__).resolve().parents[4]
    / "tests"
    / "sdk-contract"
    / "ruleset-vectors.json"
)

#: The vector flags the import refuses, and why each would be. Their cases are
#: counted, never evaluated.
REFUSED_VECTOR_FLAGS = {
    # Keys a create refuses.
    "drapeau-été",
    "proto-is-null-hasOwnProperty",
    "proto-is-null-valueOf",
    # The legacy list shape of rules.
    "empty-list",
    "legacy-context",
    "legacy-user-ids",
    # Operators flag rules no longer take.
    "op-json-path",
    "op-percentage-bucket",
    # Rules a create refuses.
    "unconvertible-attribute",
    "unconvertible-number",
    "unconvertible-operator",
    # A segment that exists nowhere.
    "segment-unknown",
    # A required value that is the required flag's off value: only a write
    # checks it, and an import is a write.
    "prereq-off-value-archived",
    "prereq-off-value-inactive",
    "prereq-off-value-rollout",
}


def _envelope(**fields):
    return {
        "format": "controlvar-flags",
        "format_version": 1,
        "source": {"tool": "controlvar", "version": "0.51.0"},
        "bucketing": {"rollout": "md5-mod100-v1", "split": "md5-mod100-split-v1"},
        "conversion": None,
        "segments": [],
        "flags": [],
        **fields,
    }


def _flag(key, **production):
    environment = {
        "is_active": False,
        "rollout_percentage": 0,
        "targeting_rules": None,
        "split": None,
    }
    return {
        "key": key,
        "name": f"Flag {key}",
        "description": None,
        "tags": None,
        "value_type": "boolean",
        "on_value": True,
        "off_value": False,
        "archived": False,
        "prerequisites": [],
        "environments": {
            "production": {**environment, **production},
            "staging": dict(environment),
            "development": dict(environment),
        },
    }


def _id_list(index, members):
    return {
        "id": f"00000000-0000-4000-8000-{index:012d}",
        "name": f"List {index}",
        "description": None,
        "kind": "id_list",
        "status": "active",
        "members": members,
    }


# --- the round trip of the SDK contract's flags ------------------------------------


@pytest.fixture(scope="module")
def vectors():
    return json.loads(VECTORS.read_text(encoding="utf-8"))


def round_trip(vectors, columns=None):
    """(cases kept and equal, cases kept and differing, cases refused, the
    refused flags)."""
    columns = columns or importer.flag_columns
    specs = {spec["key"]: spec for spec in vectors["stored_flags"]}
    originals = {key: generator.stored_flag(spec) for key, spec in specs.items()}
    entries = [
        _flag_entry(
            originals[key],
            {},
            sorted(spec.get("prerequisites", ()), key=lambda item: item["key"]),
        )
        for key, spec in sorted(specs.items())
    ]
    document = json.loads(json.dumps(_envelope(flags=entries)))
    check = read_document(document)
    assert not check.broken()
    targets, side_rows, graph = document_targets(check)
    for item in check.flags:
        check_flag(
            item,
            status_by_id={generator.VECTOR_SEGMENT: "active"},
            unusable=set(),
            targets=targets,
            side_rows=side_rows,
            graph=graph,
            resolved=True,
        )
    refused = {
        item.found["key"] for item in check.flags if item.reasons or item.structure
    }
    # A flag that requires a refused flag cannot be stored either.
    while True:
        more = {
            item.found["key"]
            for item in check.flags
            if item.found["key"] not in refused
            and any(p["key"] in refused for p in item.found["prerequisites"])
        }
        if not more:
            break
        refused |= more
    kept = {
        item.found["key"]: importer.desired_flag(item.found)
        for item in check.flags
        if item.found["key"] not in refused
    }
    stored = {
        key: FeatureFlag(id=generator.flag_id(key), key=key, **columns(desired))
        for key, desired in kept.items()
    }
    prerequisites = generator.prerequisite_graph(
        {
            key: {"prerequisites": desired["prerequisites"]}
            for key, desired in kept.items()
        },
        stored,
    )
    equal = differ = refused_cases = 0
    with generator._quiet_logs():
        for case in vectors["cases"]:
            if case["flag"] in refused:
                refused_cases += 1
                continue
            flag = stored[case["flag"]]
            evaluation = generator.server_evaluation(
                flag, case["user_id"], case["context"], prerequisites
            )
            same = generator.expected_answer(evaluation) == case["expected"]
            if same and "expected_value" in case:
                served = generator.server_value(flag, evaluation, case["user_id"])
                same = canonical_json(served) == canonical_json(case["expected_value"])
            if same:
                equal += 1
            else:
                differ += 1
    return equal, differ, refused_cases, refused


@pytest.mark.regression
def test_every_vector_case_survives_the_round_trip_or_its_flag_is_refused(vectors):
    """Kept and refused add up to the file's own count of cases, every kept
    case answers what it expects, and the refused flags are exactly these."""
    equal, differ, refused_cases, refused = round_trip(vectors)
    assert differ == 0
    assert equal + refused_cases == vectors["counts"]["cases"]
    assert refused == REFUSED_VECTOR_FLAGS
    assert equal > refused_cases


@pytest.mark.parametrize(
    "dropped",
    [
        lambda columns: {**columns, "split": None},
        lambda columns: {**columns, "rollout_percentage": 0},
        lambda columns: {**columns, "targeting_rules": None},
    ],
    ids=["split", "rollout", "rules"],
)
def test_the_round_trip_sees_a_column_the_writer_drops(vectors, dropped):
    def columns(found):
        return dropped(importer.flag_columns(found))

    _equal, differ, _refused_cases, _refused = round_trip(vectors, columns)
    assert differ > 0


# --- the caps ------------------------------------------------------------------------


@pytest.mark.regression
def test_bounds_first_past_one_no_entry_is_read():
    """1,300,000 one-character ids in one list: the document's problem alone,
    and only the total, when the segments are past their own bound too."""
    document = _envelope(segments=[_id_list(0, ["a"] * 1_300_000)])
    problems = validate_document(document)
    assert [p["kind"] for p in problems] == ["document"]
    (reason,) = problems[0]["reasons"]
    assert reason["code"] == "too_many_members"
    assert reason["segments"] == [
        {"id": "00000000-0000-4000-8000-000000000000", "members": 1_300_000}
    ]
    many = _envelope(segments=[_id_list(i, ["a"]) for i in range(MAX_MEMBERS + 1)])
    (problem,) = validate_document(many)
    codes = [r["code"] for r in problem["reasons"]]
    assert codes == ["too_many_segments", "too_many_members"]
    assert "segments" not in problem["reasons"][1]
    assert len(json.dumps(problems)) < 64 * 1024


@pytest.mark.regression
def test_one_entry_builds_at_most_its_share_of_reasons():
    """100,000 members, all out of order: one problem, 20 reasons listed, the
    rest counted; the answer stays small."""
    members = [f"{n:08d}" for n in range(MAX_MEMBERS, 0, -1)]
    problems = validate_document(_envelope(segments=[_id_list(0, members)]))
    (problem,) = problems
    assert len(problem["reasons"]) == MAX_LISTED_REASONS
    assert problem["more_reasons"] == MAX_MEMBERS - 1 - MAX_LISTED_REASONS
    assert len(json.dumps(problems)) < 64 * 1024


@pytest.mark.regression
def test_a_document_builds_at_most_its_total_of_reasons():
    """1,000 flags, each refused in all three environments: every flag has its
    row, and no more than the document's total of reasons is built."""
    flags = []
    for index in range(1_000):
        flag = _flag(f"flag-{index:04d}")
        for name in ("production", "staging", "development"):
            flag["environments"][name]["rollout_percentage"] = 101
        flags.append(flag)
    check = read_document(_envelope(flags=flags))
    targets, side_rows, graph = document_targets(check)
    for item in check.flags:
        check_flag(
            item,
            status_by_id={},
            unusable=set(),
            targets=targets,
            side_rows=side_rows,
            graph=graph,
        )
    built = sum(len(item.reasons.listed) for item in check.flags)
    counted = sum(item.reasons.more for item in check.flags)
    assert built == MAX_TOTAL_REASONS
    assert built + counted == 3_000
    assert all(item.reasons for item in check.flags)


@pytest.mark.regression
def test_an_object_with_many_unknown_fields_is_one_refusal():
    """450,000 fields a flag does not have: counted against the model before
    pydantic reads it, so one refusal, not one per field."""
    flag = _flag("wide")
    flag.update({f"f{n}": n for n in range(450_000)})
    check = read_document(_envelope(flags=[flag]))
    (item,) = check.flags
    assert [found.text for found in item.structure.listed] == [
        "a field this object does not have"
    ]
    assert item.structure.more == 0
    nested = _flag("deep")
    nested["environments"]["staging"].update({f"g{n}": n for n in range(1_000)})
    (item,) = read_document(_envelope(flags=[nested])).flags
    assert [found.path for found in item.structure.listed] == [
        ("environments", "staging")
    ]


def _rules_of(patterns):
    return {
        "logical_operator": "OR",
        "groups": [
            {
                "logical_operator": "OR",
                "conditions": [
                    {"attribute": "email", "operator": "regex", "value": pattern}
                    for pattern in patterns
                ],
            }
        ],
    }


def _patterned(total, pattern="^p{:04d}$"):
    """A document whose rules hold *total* ``regex`` conditions, each pattern
    different, at most 10 in one rules value: five rules segments, then each
    flag's three environments."""
    patterns = [pattern.format(n) for n in range(total)]
    chunks = [patterns[start : start + 10] for start in range(0, total, 10)]
    segments = [
        {
            "id": f"00000000-0000-4000-8000-{index:012d}",
            "name": f"Rules {index}",
            "description": None,
            "kind": "rules",
            "status": "active",
            "rules": _rules_of(chunk),
        }
        for index, chunk in enumerate(chunks[:5])
    ]
    flags = []
    rest = chunks[5:]
    for start in range(0, len(rest), 3):
        flag = _flag(f"patterned-{start // 3:03d}")
        for name, chunk in zip(
            ("production", "staging", "development"), rest[start : start + 3]
        ):
            flag["environments"][name]["targeting_rules"] = _rules_of(chunk)
        flags.append(flag)
    return _envelope(segments=segments, flags=flags), patterns


@pytest.fixture
def compiled(monkeypatch):
    """Every pattern the validators compile, in order."""
    from backend.app.core import pattern_match

    seen = []
    real = pattern_match.compile_error

    def spy(pattern):
        seen.append(pattern)
        return real(pattern)

    monkeypatch.setattr(pattern_match, "compile_error", spy)
    return seen


@pytest.mark.regression
def test_past_500_regex_conditions_no_entry_is_read_and_no_pattern_compiled(
    compiled,
):
    """501 patterns RE2 refuses: the document's problem alone, too_many_patterns,
    before any entry is read or any pattern compiled."""
    document, _patterns = _patterned(501, pattern="(?<=p{:04d})")
    check = read_document(document)
    assert check.bounded
    assert (check.segments, check.flags) == ([], [])
    problems = validate_document(document)
    assert problems == [
        {
            "kind": "document",
            "reasons": [
                {
                    "code": "too_many_patterns",
                    "message": (
                        "the document's rules hold 501 regex conditions together; "
                        "at most 500"
                    ),
                }
            ],
        }
    ]
    assert compiled == []


@pytest.mark.regression
def test_500_regex_conditions_are_read_and_each_compiled(compiled):
    """At the bound the entries are read and every pattern is checked: the
    spy above is live."""
    document, patterns = _patterned(500)
    check = read_document(document)
    assert not check.bounded
    assert (len(check.segments), len(check.flags)) == (5, 15)
    assert validate_document(document) == []
    assert set(compiled) == set(patterns)


def test_the_patterns_bound_counts_every_flag_environment_and_segment():
    document, _patterns = _patterned(501)
    entries = _entries(document)
    assert entries == [
        {
            "type": "too_many_patterns",
            "loc": ["body"],
            "msg": (
                "the document's rules hold 501 regex conditions together; at most 500"
            ),
        }
    ]
    # One fewer in any one place is within the bound.
    for where in ("segment", "production", "staging", "development"):
        fewer, _patterns = _patterned(501)
        if where == "segment":
            fewer["segments"][0]["rules"]["groups"][0]["conditions"].pop()
        else:
            environment = fewer["flags"][0]["environments"][where]
            environment["targeting_rules"]["groups"][0]["conditions"].pop()
        assert not read_document(fewer).bounded, where


@pytest.mark.parametrize(
    "rules",
    [
        None,
        [],
        _rules_of(["a", "b"]),
        {"rules": [{"conditions": [{"operator": "match_regex", "value": "x"}]}]},
        {"default_rule": {"operator": " REGEX ", "value": "x"}},
        [{"type": "context", "conditions": [{"operator": "regex", "value": 1}]}],
        {"operator": "regex"},
        {"operator": "regex", "value": {"operator": "match_regex", "value": "y"}},
        {"operator": ["regex"], "value": "x"},
        {"groups": [{"conditions": [{"operator": "equals", "value": "regex"}]}]},
    ],
)
def test_the_count_is_what_iter_rule_patterns_finds(rules):
    from backend.app.core.pattern_match import iter_rule_patterns
    from backend.app.services.flag_document import rule_pattern_count

    assert rule_pattern_count(rules) == len(list(iter_rule_patterns(rules)))


def test_the_count_walks_any_depth_without_recursion():
    from backend.app.services.flag_document import rule_pattern_count

    rules = {"operator": "regex", "value": "x"}
    for _ in range(5_000):
        rules = {"groups": [rules]}
    assert rule_pattern_count(rules) == 1


@pytest.mark.regression
def test_a_long_list_of_wrong_items_stops_at_the_first():
    flag = _flag("tagged")
    flag["tags"] = list(range(1_000_000))
    (item,) = read_document(_envelope(flags=[flag])).flags
    assert item.structure.total() == 1


# --- the whole-document refusal ----------------------------------------------------------


def _entries(document):
    check = read_document(document)
    assert check.broken()
    return importer.whole_document_entries(check, document)


@pytest.mark.regression
def test_an_unknown_value_type_is_refused_whole_and_never_repeated():
    sentinel = "SENTINEL-vt-x121b"
    typed = _flag("typed")
    typed["value_type"] = sentinel
    requiring = _flag("requiring")
    requiring.update(value_type="string", on_value="a", off_value="b")
    requiring["prerequisites"] = [{"key": "typed", "value": "x"}]
    entries = _entries(_envelope(flags=[typed, requiring]))
    assert [entry["loc"] for entry in entries] == [["body", "flags", 0, "value_type"]]
    assert (
        entries[0]["msg"] == "Input should be 'boolean', 'string', 'number' or 'json'"
    )
    assert sentinel not in json.dumps(entries)


def test_the_value_types_are_the_four_the_release_reads():
    from backend.app.core.flag_values import VALUE_TYPES

    schema = FlagDocumentFlag.model_json_schema()["properties"]["value_type"]
    assert tuple(schema["enum"]) == VALUE_TYPES


@pytest.mark.regression
@pytest.mark.parametrize(
    ("version", "kind"),
    [
        (2, "format_version_unknown"),
        (0, "format_version_unknown"),
        ("1", "value_error"),
        (True, "value_error"),
    ],
)
def test_a_format_version_other_than_1(version, kind):
    entries = _entries(_envelope(format_version=version))
    assert [(e["type"], e["loc"]) for e in entries] == [
        (kind, ["body", "format_version"])
    ]
    if kind == "format_version_unknown":
        assert f"format_version {version};" in entries[0]["msg"]
        assert "reads format_version 1" in entries[0]["msg"]


def test_an_unknown_field_is_named_by_its_object_never_by_its_name():
    document = _envelope(flags=[_flag("x")])
    document["flags"][0]["environments"]["staging"]["NAME-SENTINEL"] = 1
    entries = _entries(document)
    assert entries == [
        {
            "type": "extra_forbidden",
            "loc": ["body", "flags", 0, "environments", "staging"],
            "msg": "a field this object does not have",
        }
    ]


@pytest.mark.regression
def test_the_refusal_lists_at_most_its_share_and_counts_the_rest():
    document = _envelope(flags=[{"key": f"k{i}"} for i in range(300)])
    entries = _entries(document)
    assert len(entries) == MAX_LISTED_PROBLEMS + 1
    assert entries[-1]["type"] == "more_problems"
    assert entries[-1]["msg"].endswith(" more")


# --- names and limits ---------------------------------------------------------------------


def test_every_code_is_named_once():
    assert importer.IMPORT_REASON_CODES >= REASON_CODES | {
        "cannot_change",
        "segment_archived",
        "schedule_active",
        "not_permitted",
        "unknown_flag",
        "approval_required",
    }
    assert importer.WARNING_CODES == {
        "rebucketing",
        "turns_on",
        "raises_rollout",
        "pattern",
        "converted",
        "name_exists",
        "used_by_other_flags",
        "members_added",
    }
    assert importer.ACTIONS == ("create", "replace", "unchanged", "skip", "refuse")
    assert importer.MODES == ("dry_run", "apply")


@pytest.mark.regression
def test_the_import_has_its_own_rate_limit():
    path = "/api/v1/feature-flags/import"
    assert resolve_rate_limit_bucket(path) == (path, (10, 60))


@pytest.mark.regression
def test_the_import_is_a_beta_operation_whose_body_is_the_document():
    from backend.app.main import app

    operation = app.openapi()["paths"]["/api/v1/feature-flags/import"]["post"]
    assert operation.get("x-stability") == "beta"
    assert operation["requestBody"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/FlagDocument"
    }
    assert [p["name"] for p in operation["parameters"]] == ["mode", "replace_existing"]
    assert set(operation["responses"]) == {
        "200",
        "401",
        "403",
        "409",
        "413",
        "422",
        "429",
        "500",
    }


def test_equal_means_the_same_json_text_never_python_equality():
    stored = _flag("json")
    stored.update(value_type="json", on_value={"a": 1}, off_value={"a": 0})
    sent = json.loads(json.dumps(stored))
    sent["on_value"] = {"a": True}
    assert stored["on_value"] == sent["on_value"]
    assert canonical_json(importer.desired_flag(stored)) != canonical_json(
        importer.desired_flag(sent)
    )


def test_the_dashboard_neither_exports_nor_imports_a_flag_document():
    """No dashboard source names the two routes; the generated OpenAPI
    fixture is the only file that does. A page that offers them removes this
    test and the limitations row it holds."""
    src = Path(__file__).resolve().parents[4] / "frontend" / "src"
    if not src.is_dir():
        pytest.skip("this tree has no frontend/src")
    fixtures = src / "tests" / "fixtures"
    callers = sorted(
        str(path.relative_to(src))
        for path in src.rglob("*")
        if path.is_file()
        and path.suffix in {".ts", ".tsx", ".js", ".jsx", ".json"}
        and fixtures not in path.parents
        and any(
            route in path.read_text(encoding="utf-8", errors="replace")
            for route in ("/feature-flags/import", "/export/flags")
        )
    )
    assert callers == []


def test_a_row_lists_at_most_its_share_of_warnings():
    from backend.app.services.flag_document import Budget, Entry, Reasons

    item = Entry("flag", 0, {}, "many", {}, Reasons(Budget()), Reasons(Budget()))
    row = importer.Row(item, "create", warnings=[("turns_on", "x")] * 25)
    answer = importer._row_answer(row)
    assert len(answer["warnings"]) == MAX_LISTED_REASONS
    assert answer["more_warnings"] == 5
    assert "more_reasons" not in answer


def test_a_dry_run_session_refuses_a_commit_but_not_a_savepoint():
    with pytest.raises(importer.DryRunCommit):
        importer._refuse_commit(SimpleNamespace(in_nested_transaction=lambda: False))
    importer._refuse_commit(SimpleNamespace(in_nested_transaction=lambda: True))
