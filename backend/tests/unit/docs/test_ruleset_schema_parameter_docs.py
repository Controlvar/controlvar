"""The ruleset's ``schema`` refusal reads the same in the code and on the pages.

``GET /api/v1/sdk/ruleset`` answers any ``schema`` but exactly one ``1`` or one
``2`` with one sentence (``sdk.SCHEMA_REFUSAL``). The endpoints page quotes the
whole 422 body and the stability page the sentence: one word changed on either
side fails here.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend.app.api.v1.endpoints import sdk

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]
ENDPOINTS = REPO_ROOT / "docs" / "api" / "endpoints.md"
STABILITY = REPO_ROOT / "docs" / "api" / "stability.md"


def _joined(path: Path) -> str:
    """The page with its lines joined, so a sentence wrapped across two
    lines is found."""
    return " ".join(path.read_text(encoding="utf-8").split())


def test_the_endpoints_page_quotes_the_422_body():
    body = json.dumps({"detail": sdk.SCHEMA_REFUSAL})
    assert f"`{body}`" in _joined(ENDPOINTS)


def test_the_stability_page_quotes_the_sentence():
    assert f"`{sdk.SCHEMA_REFUSAL}`" in _joined(STABILITY)


def test_the_sentence_is_the_one_the_route_answers():
    assert sdk.SCHEMA_REFUSAL == "The ruleset schema must be 1 or 2."
