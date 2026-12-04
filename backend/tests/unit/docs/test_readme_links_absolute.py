"""README.md links are absolute, and the repository paths they name exist.

The README is shown outside the repository too (package pages, mirrors), where
a repository-relative link or image does not resolve. So every link is an
absolute URL, and a link into this repository must name a path that is in the
checkout, which a relative link used to guarantee by being resolved on disk.

Reads files only (no git, no network), so it runs in ``scripts/core_build.sh``'s
copy as well.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit]

REPO_ROOT = Path(__file__).resolve().parents[4]
_TARGET = re.compile(r"(?:\]\(|\bhref=\"|\bsrc=\"|\bsrcset=\")([^)\"\s]+)")
_REPO_URL = re.compile(
    r"^https://(?:github\.com/Controlvar/controlvar/(?:blob|tree)|"
    r"raw\.githubusercontent\.com/Controlvar/controlvar)/main/([^#?]+)"
)


def _relative(text: str) -> list[str]:
    return [
        t
        for t in _TARGET.findall(text)
        if not t.startswith(("http://", "https://", "#", "mailto:"))
    ]


def _missing(text: str) -> list[str]:
    paths = [m.group(1) for t in _TARGET.findall(text) if (m := _REPO_URL.match(t))]
    return [p for p in paths if not (REPO_ROOT / p.rstrip("/")).exists()]


def test_the_readme_has_no_repository_relative_link():
    text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert _relative(text) == []


def test_every_repository_url_in_the_readme_names_a_path_in_the_checkout():
    text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "github.com/Controlvar/controlvar/blob/main/" in text
    assert _missing(text) == []


def test_the_checks_fire_on_a_planted_link():
    """The positive controls: a leftover relative link and a missing path."""
    assert _relative("[a](docs/x.md) ![i](img/a.png)") == ["docs/x.md", "img/a.png"]
    assert _relative('<img src="a.png">') == ["a.png"]
    assert _relative("[a](https://x.test/a) [b](#c) [d](mailto:a@b.test)") == []
    planted = "[a](https://github.com/Controlvar/controlvar/blob/main/no/such/file.md)"
    assert _missing(planted) == ["no/such/file.md"]
    raw = "![i](https://raw.githubusercontent.com/Controlvar/controlvar/main/no.webp)"
    assert _missing(raw) == ["no.webp"]
