"""The routes docs/getting-started/modules.md lists as absent from a core deployment exist.

The page names URL prefixes that a core deployment does not mount. A prefix the
full API does not serve either (``/api/v1/sso/*`` for the real
``/api/v1/auth/sso/*``) tells the reader nothing, so each one must be a prefix
of a path in the full API snapshot. Reads files only.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[4]
PAGE = ROOT / "docs" / "getting-started" / "modules.md"
FULL = ROOT / "docs" / "api" / "openapi-v1.full.json"


def _prefixes() -> list[str]:
    text = PAGE.read_text(encoding="utf-8")
    start = text.index('what "not installed" looks like')
    section = re.sub(r"\s+", " ", text[start : text.index("Three URLs", start)])
    return [
        found.rstrip("*").rstrip("/")
        for found in re.findall(r"`(/api/v1/[^`\s]+)`", section)
    ]


@pytest.mark.regression
def test_the_listed_absent_prefixes_are_served_by_the_full_api():
    paths = list(json.loads(FULL.read_text(encoding="utf-8"))["paths"])
    prefixes = _prefixes()
    assert len(prefixes) >= 5, prefixes
    for prefix in prefixes:
        assert any(path.startswith(prefix) for path in paths), prefix
