"""The flag document, format 1 (#2216, beta): its structure, and
``validate_document``, which is pure.

The golden document, :data:`GOLDEN` below, has every field: all three
environments, both segment kinds, a split, a json flag, an archived flag, both
kinds of prerequisite and a converter's notes. It parses, validates with no
problem and is written back byte for byte. Format 1 cannot change once
released: a renamed field fails here.
"""

from __future__ import annotations

import copy
import hashlib
import json
import uuid
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from backend.app.core.flag_prerequisites import (
    CYCLE,
    DEPTH,
    ON,
    REACH,
    GraphProblem,
)
from backend.app.core.flag_values import split_bucket
from backend.app.middleware.rate_limiter import resolve_rate_limit_bucket
from backend.app.models.feature_flag import FeatureFlag, FeatureFlagStatus
from backend.app.schemas.flag_document import (
    MAX_FLAGS,
    MAX_MEMBERS,
    MAX_SEGMENTS,
    FlagDocument,
)
from backend.app.services import flag_prerequisite_writes
from backend.app.services.flag_document import (
    PREREQUISITE_CYCLE,
    PREREQUISITE_REACH,
    PREREQUISITE_TOO_DEEP,
    REASON_CODES,
    read_flag_document,
    serialise_document,
    validate_document,
)
from backend.app.services.sdk_ruleset import BUCKETING, SPLIT_BUCKETING, canonical_json

pytestmark = [pytest.mark.unit]

LIST = "0b9d6a1e-3c2f-4e5a-8b7c-1d2e3f4a5b6c"
RULES = "7f3e2d1c-4b5a-4968-9786-a5b4c3d2e1f0"
OTHER = "5a5a5a5a-5a5a-4a5a-8a5a-5a5a5a5a5a5a"


#: The golden document, format 1, as the export writes it: sorted keys, a
#: two-space indent, UTF-8 and a final newline. Never reformat it.
# fmt: off
GOLDEN = """{
  "bucketing": {
    "rollout": "md5-mod100-v1",
    "split": "md5-mod100-split-v1"
  },
  "conversion": {
    "not_converted": [
      {
        "key": "old-experiment-flag",
        "kind": "flag",
        "reason": "a scheduled change"
      }
    ],
    "warnings": [
      {
        "key": "dark-mode",
        "warning": "users are placed by another hash"
      }
    ]
  },
  "flags": [
    {
      "archived": false,
      "description": "The checkout button's words",
      "environments": {
        "development": {
          "is_active": false,
          "rollout_percentage": 0,
          "split": null,
          "targeting_rules": null
        },
        "production": {
          "is_active": true,
          "rollout_percentage": 100,
          "split": [
            {
              "value": "Buy now",
              "weight": 50
            },
            {
              "value": "Pay",
              "weight": 30
            },
            {
              "value": "Order",
              "weight": 20
            }
          ],
          "targeting_rules": null
        },
        "staging": {
          "is_active": true,
          "rollout_percentage": 10,
          "split": null,
          "targeting_rules": {
            "groups": [
              {
                "conditions": [
                  {
                    "attribute": "segment",
                    "operator": "in_segment",
                    "value": "0b9d6a1e-3c2f-4e5a-8b7c-1d2e3f4a5b6c"
                  }
                ],
                "logical_operator": "AND"
              }
            ],
            "logical_operator": "AND"
          }
        }
      },
      "key": "checkout-copy",
      "name": "Checkout copy",
      "off_value": "Checkout",
      "on_value": "Buy now",
      "prerequisites": [],
      "tags": [
        "checkout"
      ],
      "value_type": "string"
    },
    {
      "archived": false,
      "description": null,
      "environments": {
        "development": {
          "is_active": true,
          "rollout_percentage": 100,
          "split": null,
          "targeting_rules": null
        },
        "production": {
          "is_active": true,
          "rollout_percentage": 25,
          "split": null,
          "targeting_rules": {
            "groups": [
              {
                "conditions": [
                  {
                    "attribute": "segment",
                    "operator": "in_segment",
                    "value": "7f3e2d1c-4b5a-4968-9786-a5b4c3d2e1f0"
                  }
                ],
                "logical_operator": "AND"
              }
            ],
            "logical_operator": "AND"
          }
        },
        "staging": {
          "is_active": false,
          "rollout_percentage": 0,
          "split": null,
          "targeting_rules": null
        }
      },
      "key": "dark-mode",
      "name": "Dark mode",
      "off_value": false,
      "on_value": true,
      "prerequisites": [
        {
          "key": "checkout-copy",
          "value": "Buy now"
        },
        {
          "is": "on",
          "key": "theme"
        }
      ],
      "tags": null,
      "value_type": "boolean"
    },
    {
      "archived": true,
      "description": null,
      "environments": {
        "development": {
          "is_active": false,
          "rollout_percentage": 0,
          "split": null,
          "targeting_rules": null
        },
        "production": {
          "is_active": false,
          "rollout_percentage": 0,
          "split": null,
          "targeting_rules": null
        },
        "staging": {
          "is_active": false,
          "rollout_percentage": 0,
          "split": null,
          "targeting_rules": null
        }
      },
      "key": "retired-banner",
      "name": "Retired banner",
      "off_value": false,
      "on_value": true,
      "prerequisites": [],
      "tags": [],
      "value_type": "boolean"
    },
    {
      "archived": false,
      "description": "Colours",
      "environments": {
        "development": {
          "is_active": false,
          "rollout_percentage": 0,
          "split": null,
          "targeting_rules": null
        },
        "production": {
          "is_active": true,
          "rollout_percentage": 50,
          "split": null,
          "targeting_rules": null
        },
        "staging": {
          "is_active": false,
          "rollout_percentage": 0,
          "split": null,
          "targeting_rules": null
        }
      },
      "key": "theme",
      "name": "Theme",
      "off_value": {
        "accent": "grey",
        "radius": 2
      },
      "on_value": {
        "accent": "blue",
        "radius": 4
      },
      "prerequisites": [],
      "tags": [
        "ui"
      ],
      "value_type": "json"
    }
  ],
  "format": "controlvar-flags",
  "format_version": 1,
  "segments": [
    {
      "description": null,
      "id": "0b9d6a1e-3c2f-4e5a-8b7c-1d2e3f4a5b6c",
      "kind": "id_list",
      "members": [
        "user-1",
        "user-2",
        "zoë"
      ],
      "name": "Beta testers",
      "status": "active"
    },
    {
      "description": "Users in the United States",
      "id": "7f3e2d1c-4b5a-4968-9786-a5b4c3d2e1f0",
      "kind": "rules",
      "name": "Country US",
      "rules": {
        "groups": [
          {
            "conditions": [
              {
                "attribute": "country",
                "operator": "equals",
                "value": "US"
              }
            ],
            "logical_operator": "AND"
          }
        ],
        "logical_operator": "AND"
      },
      "status": "active"
    }
  ],
  "source": {
    "tool": "controlvar",
    "version": "0.51.0"
  }
}
""".encode("utf-8")
# fmt: on


def golden() -> dict:
    return json.loads(GOLDEN)


def _flag(document: dict, key: str) -> dict:
    (found,) = [flag for flag in document["flags"] if flag["key"] == key]
    return found


def _codes(problems) -> list:
    return [
        (
            problem.get("key") or problem.get("id") or problem.get("position"),
            reason["code"],
        )
        for problem in problems
        for reason in problem["reasons"]
    ]


def _named_flag(key: str, rules=None, **fields) -> dict:
    env = {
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
            "production": {**env, "targeting_rules": rules},
            "staging": dict(env),
            "development": dict(env),
        },
        **fields,
    }


def _naming(segment_id: str) -> dict:
    return {
        "logical_operator": "AND",
        "groups": [
            {
                "logical_operator": "AND",
                "conditions": [
                    {
                        "attribute": "segment",
                        "operator": "in_segment",
                        "value": segment_id,
                    }
                ],
            }
        ],
    }


# --- the golden document --------------------------------------------------------


def test_the_golden_document_parses_validates_and_is_written_back_byte_for_byte():
    raw = GOLDEN
    parsed = FlagDocument.model_validate_json(raw)
    assert validate_document(json.loads(raw)) == []
    written = parsed.model_dump(mode="json", by_alias=True, exclude_unset=True)
    assert serialise_document(written) == raw
    assert canonical_json(written) == canonical_json(json.loads(raw))


def test_the_golden_document_has_every_field_and_both_segment_kinds():
    document = golden()
    assert set(document) == {
        "format",
        "format_version",
        "source",
        "bucketing",
        "conversion",
        "segments",
        "flags",
    }
    assert {segment["kind"] for segment in document["segments"]} == {"rules", "id_list"}
    assert {flag["value_type"] for flag in document["flags"]} >= {"json", "string"}
    assert any(flag["archived"] for flag in document["flags"])
    assert any(
        settings["split"]
        for flag in document["flags"]
        for settings in flag["environments"].values()
    )
    prerequisites = [p for flag in document["flags"] for p in flag["prerequisites"]]
    assert {"is", "value"} <= {key for p in prerequisites for key in p}
    assert (
        document["conversion"]["not_converted"] and document["conversion"]["warnings"]
    )


# --- the structure -------------------------------------------------------------


@pytest.mark.regression
@pytest.mark.parametrize(
    "version", [True, 1.0, "1", 2, 0], ids=["true", "1.0", "string", "2", "0"]
)
def test_format_version_is_the_integer_one_and_nothing_else(version):
    document = golden()
    document["format_version"] = version
    with pytest.raises(ValidationError):
        FlagDocument.model_validate(document)
    with pytest.raises(ValidationError):
        FlagDocument.model_validate_json(json.dumps(document))
    (problem,) = validate_document(document)
    assert problem["kind"] == "document"
    assert [reason["code"] for reason in problem["reasons"]] == ["invalid"]
    assert problem["reasons"][0]["message"].startswith("format_version: ")


def test_a_missing_format_version_is_refused():
    document = golden()
    del document["format_version"]
    with pytest.raises(ValidationError):
        FlagDocument.model_validate(document)
    assert _codes(validate_document(document)) == [(None, "invalid")]


#: Where an unknown field goes, and the place the refusal names.
UNKNOWN_FIELD = {
    "top": (lambda d: d, ""),
    "source": (lambda d: d["source"], "source"),
    "segment": (lambda d: d["segments"][0], ""),
    "flag": (lambda d: d["flags"][0], ""),
    "environments": (lambda d: d["flags"][0]["environments"], "environments"),
    "environment": (
        lambda d: d["flags"][0]["environments"]["staging"],
        "environments.staging",
    ),
    "prerequisite": (lambda d: _flag(d, "dark-mode")["prerequisites"][0], None),
}


@pytest.mark.regression
@pytest.mark.parametrize("level", list(UNKNOWN_FIELD))
def test_a_field_no_level_has_is_refused_at_every_level(level):
    document = golden()
    where, _ = UNKNOWN_FIELD[level]
    where(document)["owner_id"] = "4f9d2c1e-0000-4000-8000-000000000000"
    with pytest.raises(ValidationError) as raised:
        FlagDocument.model_validate(document)
    assert [error["type"] for error in raised.value.errors()] == ["extra_forbidden"]
    problems = validate_document(document)
    messages = [
        reason["message"]
        for p in problems
        for reason in p["reasons"]
        if reason["code"] == "invalid"
    ]
    assert len(messages) == 1, messages
    assert messages[0].endswith("a field this object does not have")
    assert "owner_id" not in json.dumps(problems)


@pytest.mark.parametrize(
    ("segment_kind", "change", "expected"),
    [
        (
            "id_list",
            lambda s: s.pop("members"),
            "members: required for an id_list segment",
        ),
        (
            "id_list",
            lambda s: s.update(rules={}),
            "rules: an id_list segment has no rules",
        ),
        ("rules", lambda s: s.pop("rules"), "rules: required for a rules segment"),
        (
            "rules",
            lambda s: s.update(members=[]),
            "members: only an id_list segment has members",
        ),
        ("rules", lambda s: s.update(status="archived"), "status: Input should be"),
    ],
    ids=["no-members", "list-rules", "no-rules", "rules-members", "archived"],
)
def test_each_segment_kind_has_only_its_own_field(segment_kind, change, expected):
    document = golden()
    (segment,) = [s for s in document["segments"] if s["kind"] == segment_kind]
    change(segment)
    with pytest.raises(ValidationError):
        FlagDocument.model_validate(document)
    problem, *named_by_flags = validate_document(document)
    assert (problem["kind"], problem["id"]) == ("segment", segment["id"])
    assert [r["message"] for r in problem["reasons"]][0].startswith(expected)
    # The flag whose rules name it cannot be imported either.
    assert [r["code"] for p in named_by_flags for r in p["reasons"]] == [
        "segment_not_usable"
    ]


def test_a_flag_has_exactly_the_three_environments():
    document = golden()
    del document["flags"][0]["environments"]["development"]
    (problem,) = validate_document(document)
    assert problem["key"] == document["flags"][0]["key"]
    assert problem["reasons"] == [
        {"code": "invalid", "message": "environments.development: Field required"}
    ]


# --- validate_document -----------------------------------------------------------


@pytest.mark.regression
def test_an_unvalidated_key_is_named_by_its_place_and_never_repeated():
    document = golden()
    document["flags"].append(_named_flag("drapeau-été"))
    problems = validate_document(document)
    assert [(p["kind"], p.get("position")) for p in problems] == [("flag", "flags[4]")]
    assert "drapeau" not in json.dumps(problems, ensure_ascii=False)


@pytest.mark.regression
def test_no_sentinel_from_a_member_id_or_a_rule_value_reaches_a_problem():
    """A refused member id and a refused rule's value hold a sentinel; no
    problem repeats it: a place holds field names and indices only."""
    sentinel = "SENTINEL-7d1f"
    document = golden()
    (id_list,) = [s for s in document["segments"] if s["kind"] == "id_list"]
    id_list["members"] = sorted(id_list["members"] + [sentinel * 30])
    copy_flag = _flag(document, "checkout-copy")
    copy_flag["environments"]["development"]["targeting_rules"] = {
        "groups": [
            {
                "conditions": [
                    {"attribute": sentinel, "operator": sentinel, "value": sentinel}
                ]
            }
        ]
    }
    copy_flag["environments"]["staging"]["split"] = [
        {"value": {sentinel: sentinel}, "weight": 100},
        {"value": sentinel, "weight": 0},
        {"value": sentinel, "weight": 0},
    ]
    copy_flag[sentinel] = sentinel
    problems = validate_document(document)
    assert len(problems) == 2, problems
    assert sentinel not in json.dumps(problems)


@pytest.mark.regression
def test_eleven_prerequisites_are_refused():
    document = golden()
    for index in range(10):
        document["flags"].append(_named_flag(f"gate-{index}"))
    flag = _flag(document, "dark-mode")
    flag["prerequisites"] = [
        {"key": f"gate-{index}", "is": "on"} for index in range(10)
    ]
    assert validate_document(document) == []
    flag["prerequisites"].append({"key": "theme", "is": "on"})
    (problem,) = validate_document(document)
    assert problem["key"] == "dark-mode"
    assert [r["code"] for r in problem["reasons"]] == ["invalid"]
    assert problem["reasons"][0]["message"].startswith("prerequisites: ")


@pytest.mark.regression
def test_the_segments_a_rule_names_are_checked_in_the_document():
    """A rule naming a segment that is not in the document is
    segment_missing; one naming an inactive segment, or one whose own entry is
    refused, segment_not_usable. An archived flag is not exempt."""
    document = golden()
    document["flags"].append(
        _named_flag("names-nothing", rules=_naming(OTHER), archived=True)
    )
    document["flags"].append(
        _named_flag("names-inactive", rules=_naming(RULES), archived=True)
    )
    (rules_segment,) = [s for s in document["segments"] if s["id"] == RULES]
    rules_segment["status"] = "inactive"
    problems = validate_document(document)
    assert _codes(problems) == [
        ("dark-mode", "segment_not_usable"),
        ("names-nothing", "segment_missing"),
        ("names-inactive", "segment_not_usable"),
    ]

    rules_segment["status"] = "active"
    rules_segment["name"] = "x"
    assert _codes(validate_document(document)) == [
        (RULES, "invalid"),
        ("dark-mode", "segment_not_usable"),
        ("names-nothing", "segment_missing"),
        ("names-inactive", "segment_not_usable"),
    ]


def test_each_entry_goes_through_the_validators_a_create_runs():
    document = golden()
    _flag(document, "theme")["environments"]["production"]["rollout_percentage"] = 101
    _flag(document, "checkout-copy")["environments"]["staging"]["split"] = [
        {"value": "Buy now", "weight": 100}
    ]
    _flag(document, "checkout-copy")["off_value"] = "Buy now"
    _flag(document, "retired-banner")["environments"]["development"]["is_active"] = True
    document["segments"][0]["description"] = "d" * 513
    problems = validate_document(document)
    messages = {
        (p.get("key") or p.get("id")): [r["message"] for r in p["reasons"]]
        for p in problems
    }
    assert messages[LIST] == ["description: String should have at most 512 characters"]
    assert messages["theme"] == [
        "environments.production.rollout_percentage: Input should be less than or equal to 100"
    ]
    assert messages["checkout-copy"][0].startswith(
        "off_value: off_value equals on_value"
    )
    assert messages["checkout-copy"][1].startswith("environments.staging.split: ")
    assert messages["retired-banner"] == [
        "environments.development.is_active: an archived flag is off in every environment"
    ]


@pytest.mark.regression
def test_a_required_value_equal_to_the_off_value_is_refused():
    """X4's entry checks run over the document: a value requirement that
    became the required flag's off value (only a write-time check refuses
    it) is named, as a key that is not in the document is not."""
    document = golden()
    _flag(document, "checkout-copy")["off_value"] = "Old"
    _flag(document, "dark-mode")["prerequisites"][0]["value"] = "Old"
    assert _codes(validate_document(document)) == [("dark-mode", "off_value")]
    _flag(document, "dark-mode")["prerequisites"][0] = {"key": "elsewhere", "is": "on"}
    _flag(document, "dark-mode")["prerequisites"].sort(key=lambda item: item["key"])
    assert validate_document(document) == []


def test_the_prerequisite_graph_is_checked_with_the_routes_codes():
    document = golden()
    _flag(document, "theme")["prerequisites"] = [{"key": "dark-mode", "is": "on"}]
    assert _codes(validate_document(document)) == [
        ("dark-mode", PREREQUISITE_CYCLE),
        ("theme", PREREQUISITE_CYCLE),
    ]

    chain = golden()
    keys = [f"chain-{index}" for index in range(5)]
    for index, key in enumerate(keys):
        required = [{"key": keys[index + 1], "is": "on"}] if index < 4 else []
        chain["flags"].append(_named_flag(key, prerequisites=required))
    assert {code for _, code in _codes(validate_document(chain))} == {
        PREREQUISITE_TOO_DEEP
    }

    wide = golden()
    middle = [f"wide-{index}" for index in range(10)]
    leaves = [f"leaf-{index:02d}" for index in range(20)]
    wide["flags"].append(
        _named_flag("wide-top", prerequisites=[{"key": k, "is": "on"} for k in middle])
    )
    for index, key in enumerate(middle):
        required = [{"key": leaves[2 * index + i], "is": "on"} for i in (0, 1)]
        wide["flags"].append(_named_flag(key, prerequisites=required))
    wide["flags"] += [_named_flag(key) for key in leaves]
    # wide-top reaches 30 flags; each flag it requires is refused too, as a
    # PUT of that flag's own list would be.
    assert _codes(validate_document(wide)) == [
        (key, PREREQUISITE_REACH) for key in ["wide-top", *middle]
    ]


def test_the_graph_codes_are_the_prerequisite_routes_own():
    """The 409 codes of ``PUT …/prerequisites``, read from its own answer."""

    class Keys:
        def execute(self, _statement):
            return SimpleNamespace(all=lambda: [("a", "a"), ("b", "b")])

    found = {
        kind: flag_prerequisite_writes._conflict(
            Keys(), GraphProblem(kind, ("a", "b", "a"), 21)
        )["code"]
        for kind in (CYCLE, DEPTH, REACH)
    }
    assert found == {
        CYCLE: PREREQUISITE_CYCLE,
        DEPTH: PREREQUISITE_TOO_DEEP,
        REACH: PREREQUISITE_REACH,
    }


def _stored_flag(key: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        key=key,
        name=f"Flag {key}",
        description=None,
        tags=None,
        status=FeatureFlagStatus.ACTIVE.value,
        value_type="boolean",
        on_value=True,
        off_value=False,
        targeting_rules=None,
        rollout_percentage=100,
        split=None,
    )


def test_a_flags_prerequisites_are_listed_by_key_whatever_order_they_are_stored_in():
    """The prerequisite lists are read with no ORDER BY: rows come back in
    the order they were written, here ``zeta`` before ``alpha``. The document
    lists each flag's prerequisites by key."""
    gate, zeta, alpha = (_stored_flag(key) for key in ("gate", "zeta", "alpha"))

    class Session:
        """The export's reads: the flags, no environment rows and no segments,
        then the prerequisite rows as written, then no members."""

        def __init__(self):
            self.rows = iter(
                [[(gate.id, zeta.id, ON, None), (gate.id, alpha.id, ON, None)], []]
            )

        def query(self, model):
            found = [gate, zeta, alpha] if model is FeatureFlag else []
            return SimpleNamespace(
                all=lambda: found, filter=lambda *_: SimpleNamespace(all=lambda: found)
            )

        def execute(self, _statement):
            found = next(self.rows)
            return SimpleNamespace(all=lambda: found)

    document = read_flag_document(Session())
    assert _flag(document, "gate")["prerequisites"] == [
        {"key": "alpha", "is": ON},
        {"key": "zeta", "is": ON},
    ]
    assert validate_document(document) == []


def test_duplicate_keys_and_ids_are_named_by_their_place():
    document = golden()
    document["flags"].append(copy.deepcopy(document["flags"][0]))
    document["segments"].append(copy.deepcopy(document["segments"][0]))
    assert _codes(validate_document(document)) == [
        ("segments[2]", "duplicate_id"),
        ("flags[4]", "duplicate_key"),
    ]


def test_the_member_rule():
    document = golden()
    (id_list,) = [s for s in document["segments"] if s["kind"] == "id_list"]
    id_list["members"] = ["b", "a", "a", ""]
    problem, flag_naming_it = validate_document(document)
    assert flag_naming_it["key"] == "checkout-copy"
    assert [r["message"] for r in problem["reasons"]] == [
        "members[1]: sorts before the ID before it; members are sorted",
        "members[2]: the same ID as the one before it",
        "members[3]: an ID is 1 to 255 characters",
        "members[3]: sorts before the ID before it; members are sorted",
    ]


@pytest.mark.regression
def test_null_members_are_a_reason_never_an_error():
    """An ID-list segment whose ``members`` is null is refused like one
    without them; validate_document never raises for an entry."""
    document = golden()
    (id_list,) = [s for s in document["segments"] if s["kind"] == "id_list"]
    id_list["members"] = None
    with pytest.raises(ValidationError):
        FlagDocument.model_validate(document)
    problem, flag_naming_it = validate_document(document)
    assert (problem["kind"], problem["id"]) == ("segment", LIST)
    assert problem["reasons"] == [
        {"code": "invalid", "message": "members: required for an id_list segment"}
    ]
    assert flag_naming_it["key"] == "checkout-copy"


@pytest.mark.regression
def test_a_value_type_this_release_does_not_know_is_never_repeated():
    """A flag whose type is not one this release knows is refused for it, and
    no message repeats the type, not even the check of a prerequisite that
    names the flag."""
    sentinel = "SENTINEL-vt-91c2"
    document = golden()
    _flag(document, "checkout-copy")["value_type"] = sentinel
    problems = validate_document(document)
    assert ("checkout-copy", "invalid") in _codes(problems)
    assert sentinel not in json.dumps(problems)


def test_the_bounds():
    document = golden()
    document["flags"] += [_named_flag(f"bulk-{i:04d}") for i in range(MAX_FLAGS)]
    document["segments"] += [
        {
            "id": f"00000000-0000-4000-8000-{i:012d}",
            "name": f"List {i}",
            "description": None,
            "kind": "id_list",
            "status": "active",
            "members": [],
        }
        for i in range(MAX_SEGMENTS)
    ]
    document["segments"][0]["members"] = sorted(
        f"m{i:06d}" for i in range(MAX_MEMBERS + 1)
    )
    problems = validate_document(document)
    # The bounds are read first: past one, the document's problem is the
    # only one.
    (own,) = problems
    assert own["kind"] == "document"
    assert [r["code"] for r in own["reasons"]] == [
        "too_many_flags",
        "too_many_segments",
        "too_many_members",
    ]
    # Past the segments' own bound, the members' total alone.
    assert "segments" not in own["reasons"][2]
    del document["segments"][2:]
    (own,) = validate_document(document)
    counts = own["reasons"][-1]["segments"]
    assert counts[0] == {"id": LIST, "members": MAX_MEMBERS + 1}
    assert len(counts) == 1


def test_every_code_is_in_the_one_constant():
    """Whatever validate_document finds, its code is one of REASON_CODES."""
    corpus = []
    for change in (
        lambda d: d.update(format="other"),
        lambda d: d["flags"].append(_named_flag("x", rules=[{"type": "context"}])),
        lambda d: _flag(d, "theme").update(
            prerequisites=[{"key": "theme", "is": "on"}]
        ),
        lambda d: _flag(d, "theme").update(
            prerequisites=[{"key": "dark-mode", "value": 3}]
        ),
        lambda d: _flag(d, "theme").update(
            prerequisites=[{"key": "checkout-copy", "value": "Never"}]
        ),
        lambda d: _flag(d, "theme").update(
            prerequisites=[{"key": "checkout-copy", "value": 3}]
        ),
        lambda d: _flag(d, "theme").update(
            prerequisites=[{"key": "x1", "is": "on"}, {"key": "x1", "is": "on"}]
        ),
    ):
        document = golden()
        change(document)
        corpus += validate_document(document)
    codes = {reason["code"] for problem in corpus for reason in problem["reasons"]}
    assert codes <= REASON_CODES
    assert {
        "invalid",
        "prerequisite_itself",
        "boolean_prerequisite",
        "value_not_served",
        "listed_twice",
    } <= codes


def test_not_a_document():
    assert _codes(validate_document([])) == [(None, "invalid")]


# --- the names that leave the install ---------------------------------------------


def test_the_bucketing_names_name_the_functions():
    """``md5-mod100-split-v1`` is the md5 of ``<user id>:<flag key>:split``,
    modulo 100; the rollout's name is the SDK ruleset's."""
    assert SPLIT_BUCKETING == "md5-mod100-split-v1"
    assert BUCKETING == "md5-mod100-v1"
    for user, key in (("user-1", "checkout-copy"), ("zoë", "theme")):
        digest = hashlib.md5(f"{user}:{key}:split".encode()).hexdigest()
        assert split_bucket(user, key) == int(digest, 16) % 100


def test_the_export_shares_the_export_counter():
    assert resolve_rate_limit_bucket("/api/v1/export/flags") == ("export", (10, 60))


@pytest.mark.regression
def test_the_export_is_a_beta_operation_with_the_document_as_its_answer():
    from backend.app.main import app

    operation = app.openapi()["paths"]["/api/v1/export/flags"]["get"]
    assert operation.get("x-stability") == "beta"
    assert operation["responses"]["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/FlagDocument"
    }
    assert set(operation["responses"]) == {"200", "403", "409"}


def test_serialised_bytes_are_utf8_with_sorted_keys_and_a_final_newline():
    assert serialise_document({"b": "é", "a": [1, 2]}) == (
        '{\n  "a": [\n    1,\n    2\n  ],\n  "b": "é"\n}\n'
    ).encode("utf-8")
    with pytest.raises(ValueError):
        serialise_document({"a": float("nan")})
