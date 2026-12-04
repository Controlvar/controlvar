"""The visual editor refuses a Spacing below 0 in the API's own words (#1545).

The panel's Changes step checks a Spacing value itself and, for one below 0,
shows a sentence and saves nothing. That sentence is a copy of the API's
refusal (``MARGIN_REFUSED`` in ``backend/app/schemas/visual.py``), so this
holds the two equal: a change to either fails here until the other follows.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from backend.app.schemas.visual import MARGIN_REFUSED

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]
TEXTS = REPO_ROOT / "frontend" / "src" / "visual-editor" / "texts.ts"
PATTERN = re.compile(
    r'^export const SPACING_REFUSED_TEXT = "([^"\n]*)";$', re.MULTILINE
)


def panel_sentence(source: str) -> str:
    """The panel's sentence, read from the source of texts.ts."""
    found = PATTERN.findall(source)
    assert len(found) == 1, f"SPACING_REFUSED_TEXT declared {len(found)} times"
    return found[0]


def test_the_panel_refuses_spacing_below_0_in_the_apis_words():
    assert panel_sentence(TEXTS.read_text(encoding="utf-8")) == MARGIN_REFUSED


def test_a_sentence_that_differs_is_told_apart():
    planted = 'export const SPACING_REFUSED_TEXT = "Spacing must be 0 or more.";\n'
    assert panel_sentence(planted) != MARGIN_REFUSED
    with pytest.raises(AssertionError, match="declared 0 times"):
        panel_sentence("export const OTHER = 1;\n")
