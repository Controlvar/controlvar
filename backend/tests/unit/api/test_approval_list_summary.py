"""An approval request list item carries a summary of its change (#2013).

Read from the document the application serves (``app.openapi()``), with no
database. A list item holds only fixed-size values (uuids, times, enums,
booleans, whole numbers) and three kinds of text, each bounded by the column
or the request field that writes it (pinned here). The change's settings
(``changes`` and ``base``) are in every answer about one request, never in a
list item; the summary names each setting's state on either side, never a
rule, a condition or a split.
"""

from __future__ import annotations

from typing import Any, Dict, List

import pytest

from backend.app.api.v1.endpoints.flag_approvals import FAILED_REFUSED, FAILED_STALE
from backend.app.models.feature_flag import ARCHIVED_FLAG_DETAIL, FeatureFlag
from backend.app.models.user import User
from backend.app.schemas.flag_approval import MAX_COMMENT
from backend.app.services.flag_environment_service import SETTING_FIELDS

pytestmark = pytest.mark.unit

REF = "#/components/schemas/"
LIST_ROUTE = "/api/v1/approval-requests"
ONE_ROUTE = "/api/v1/approval-requests/{request_id}"

ITEM = "FlagApprovalRequestItem"
READ = "FlagApprovalRequestRead"
SUMMARY = "FlagApprovalChangeSummary"
SWITCH = "FlagApprovalSwitchChange"
PERCENTAGE = "FlagApprovalPercentageChange"
PRESENCE = "FlagApprovalPresenceChange"

#: Every field of a list item.
ITEM_FIELDS = {
    "id",
    "feature_flag_id",
    "flag_key",
    "environment",
    "source_environment",
    "summary",
    "status",
    "requested_by",
    "requested_by_email",
    "requested_at",
    "decided_by",
    "decided_by_email",
    "decided_at",
    "decision_comment",
    "can_approve",
    "can_cancel",
}

#: A list item's text fields, each bounded by what writes it
#: (``test_each_text_field_is_bounded_by_what_writes_it``).
BOUNDED_TEXT = {
    "flag_key",
    "requested_by_email",
    "decided_by_email",
    "decision_comment",
}

#: The summary and its parts: the schemas a list item may refer to.
SUMMARY_SCHEMAS = (SUMMARY, SWITCH, PERCENTAGE, PRESENCE)


@pytest.fixture(scope="module")
def document() -> Dict[str, Any]:
    from backend.app.main import app

    return app.openapi()


def _resolve(document: Dict[str, Any], schema: Dict[str, Any]) -> Dict[str, Any]:
    name = schema["$ref"].removeprefix(REF)
    return document["components"]["schemas"][name]


def _answer(document: Dict[str, Any], path: str, method: str, code: str) -> str:
    """The schema name an operation answers with *code*."""
    content = document["paths"][path][method]["responses"][code]["content"]
    return content["application/json"]["schema"]["$ref"].removeprefix(REF)


def _listed_item(document: Dict[str, Any]) -> Dict[str, Any]:
    """The schema of one item of the list's answer, as the list route serves it."""
    page = document["components"]["schemas"][
        _answer(document, LIST_ROUTE, "get", "200")
    ]
    items = page["properties"]["items"]
    assert items["type"] == "array"
    return _resolve(document, items["items"])


#: Keywords that describe a value and constrain nothing.
ANNOTATIONS = {"title", "description", "default"}


def _options(schema: Dict[str, Any]) -> List[Dict[str, Any]]:
    """A property's possible values, null left out, without annotations."""
    options = schema.get("anyOf", [schema])
    bare = [
        {k: v for k, v in option.items() if k not in ANNOTATIONS} for option in options
    ]
    return [option for option in bare if option != {"type": "null"}]


def _unbounded(
    document: Dict[str, Any], name: str, schema: Dict[str, Any]
) -> List[str]:
    """Why *schema* (a list item, the summary, or one of its parts) can hold a
    value whose size is not bounded; empty when it cannot."""
    problems = []
    if "additionalProperties" in schema:
        problems.append(f"{name} accepts other keys")
    properties = schema.get("properties") or {}
    if schema.get("type") != "object" or not properties:
        problems.append(f"{name} is not an object with properties")
    for field, field_schema in properties.items():
        for option in _options(field_schema):
            if "$ref" in option:
                target = option["$ref"].removeprefix(REF)
                if target in SUMMARY_SCHEMAS:
                    problems += _unbounded(document, target, _resolve(document, option))
                    continue
            elif option.get("type") in ("boolean", "integer"):
                continue
            elif "enum" in option and option.get("type") == "string":
                continue
            elif option.get("type") == "string" and option.get("format") in (
                "uuid",
                "date-time",
            ):
                continue
            elif option == {"type": "string"} and field in BOUNDED_TEXT:
                continue
            problems.append(f"unbounded: {field} ({name})")
    return problems


def test_a_list_item_has_exactly_these_fields(document):
    item = _listed_item(document)
    assert set(item["properties"]) == ITEM_FIELDS, sorted(
        set(item["properties"]) ^ ITEM_FIELDS
    )


def test_every_field_of_a_list_item_is_bounded(document):
    """No list item field can hold rules, a split or other settings: each is a
    fixed-size value, a summary part, or bounded text."""
    assert _unbounded(document, "list item", _listed_item(document)) == []


def test_the_list_answers_items_and_one_request_answers_the_whole_request(document):
    page = document["components"]["schemas"][
        _answer(document, LIST_ROUTE, "get", "200")
    ]
    assert page["properties"]["items"]["items"] == {"$ref": REF + ITEM}
    assert _answer(document, ONE_ROUTE, "get", "200") == READ
    for verb in ("approve", "reject", "cancel"):
        assert _answer(document, f"{ONE_ROUTE}/{verb}", "post", "200") == READ, verb
    held = document["components"]["schemas"]["HeldChange"]
    assert held["properties"]["approval_request"] == {"$ref": REF + READ}


def test_one_request_is_the_list_item_with_its_settings(document):
    schemas = document["components"]["schemas"]
    read = schemas[READ]["properties"]
    assert set(read) == ITEM_FIELDS | {"changes", "base"}
    for field in ITEM_FIELDS:
        assert read[field] == schemas[ITEM]["properties"][field], field
    for field in ("changes", "base"):
        assert read[field]["type"] == "object", field


def test_every_field_is_always_answered(document):
    """``required`` names every field, so a client can rely on each key."""
    schemas = document["components"]["schemas"]
    for name in (ITEM, READ, *SUMMARY_SCHEMAS):
        schema = schemas[name]
        assert set(schema["required"]) == set(schema["properties"]), name


def test_the_summary_names_the_four_settings_and_never_their_content(document):
    schemas = document["components"]["schemas"]
    summary = schemas[SUMMARY]["properties"]
    assert set(summary) == set(SETTING_FIELDS)
    part_of = {
        "is_active": SWITCH,
        "rollout_percentage": PERCENTAGE,
        "targeting_rules": PRESENCE,
        "split": PRESENCE,
    }
    for setting, part in part_of.items():
        assert summary[setting]["anyOf"] == [{"$ref": REF + part}, {"type": "null"}]
    switch = schemas[SWITCH]["properties"]
    percentage = schemas[PERCENTAGE]["properties"]
    presence = schemas[PRESENCE]["properties"]
    for side in ("before", "after"):
        assert _options(switch[side]) == [{"type": "boolean"}]
        assert _options(percentage[side]) == [
            {"type": "integer", "minimum": 0, "maximum": 100}
        ]
        assert presence[side]["enum"] == ["none", "set"]
        assert "anyOf" not in presence[side]
    for name in (SWITCH, PERCENTAGE, PRESENCE):
        assert set(schemas[name]["properties"]) == {"before", "after"}, name


def test_each_text_field_is_bounded_by_what_writes_it(document):
    """A list item's text: the flag's key, two users' emails, and a decision's
    comment or one of the server's fixed sentences."""
    assert FeatureFlag.__table__.c.key.type.length == 100
    assert User.__table__.c.email.type.length == 100
    assert MAX_COMMENT == 2000
    schemas = document["components"]["schemas"]
    for body in ("ApprovalDecision", "RejectionDecision"):
        (comment,) = _options(schemas[body]["properties"]["comment"])
        assert comment["maxLength"] == MAX_COMMENT, body
    for sentence in (FAILED_STALE, FAILED_REFUSED, ARCHIVED_FLAG_DETAIL):
        assert len(sentence) <= MAX_COMMENT, sentence
