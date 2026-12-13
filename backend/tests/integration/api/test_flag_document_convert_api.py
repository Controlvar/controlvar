"""A converted LaunchDarkly file, imported (#2216, beta).

``python -m backend.scripts.convert_flags launchdarkly`` converts the unit
tests' LaunchDarkly fixtures; the document is then sent to
``POST /api/v1/feature-flags/import`` as a user sends it: a dry run, an
apply, and a dry run again. Each request is a real one, with its own session
(the import's own tests' client), on an installation with no flag and no
segment.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from backend.scripts import convert_flags
from backend.tests.integration.api.test_flag_document_export_api import (
    no_flags_or_segments,
    people,
)
from backend.tests.integration.api.test_flag_document_import_api import (
    _client,
    _import,
)

pytestmark = [pytest.mark.integration]

FIXTURES = (
    Path(__file__).resolve().parents[2]
    / "unit"
    / "scripts"
    / "fixtures"
    / "launchdarkly"
)
#: The flags that place users by a percentage or a split, in some environment.
PLACED = {"bucket-flag", "button-color", "new-search"}
#: The flag with a regular expression.
PATTERNED = {"search-ranking"}


@pytest.fixture(scope="module")
def document():
    stdout, stderr = io.BytesIO(), io.StringIO()
    code = convert_flags.main(
        [
            "launchdarkly",
            "--source",
            "demo-project",
            "--production",
            str(FIXTURES / "production.json"),
            "--staging",
            str(FIXTURES / "staging.json"),
        ],
        stdout,
        stderr,
    )
    assert code == 0, stderr.getvalue()
    return json.loads(stdout.getvalue())


@pytest.fixture
def client(test_db):
    with _client(test_db) as client:
        yield client


def _named(item):
    return item.get("key") or item.get("id")


def _flags_warned(answer, code):
    return {
        item["key"]
        for item in answer["items"]
        if item["kind"] == "flag" and code in {w["code"] for w in item["warnings"]}
    }


def test_a_converted_document_dry_runs_applies_and_is_then_unchanged(
    people, client, document
):
    count = len(document["segments"]) + len(document["flags"])
    assert count > 0

    dry = _import(client, people["admin"], document)
    assert dry.status_code == 200, dry.text
    answer = dry.json()
    assert answer["applied"] is False
    assert len(answer["items"]) == count
    assert {item["action"] for item in answer["items"]} == {"create"}
    assert [item["reasons"] for item in answer["items"]] == [[]] * count
    assert _flags_warned(answer, "rebucketing") == PLACED
    assert answer["summary"]["rebucketed"] == len(PLACED)
    assert _flags_warned(answer, "pattern") == PATTERNED
    assert "converted" in {w["code"] for w in answer["warnings"]}

    applied = _import(client, people["admin"], document, query="mode=apply")
    assert applied.status_code == 200, applied.text
    assert applied.json()["applied"] is True

    again = _import(client, people["admin"], document).json()
    assert {item["action"] for item in again["items"]} == {"unchanged"}
    assert len(again["items"]) == count
