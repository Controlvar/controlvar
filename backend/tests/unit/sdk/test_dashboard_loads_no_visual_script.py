"""Nothing in the dashboard loads the visual editor's browser script (#1545).

The guide's list of what stays API only says the visual editor is not available
yet and that nothing in the dashboard loads its script. This reads the
dashboard's source files, both profiles' (``frontend/src`` and, where present,
``modules/frontend/src``), outside the tests, and finds no reference to the
script's file name or its npm package. It reads files only (no git), so it
runs the same in ``scripts/core_build.sh``'s copy, which has no ``modules/``.
"""

from __future__ import annotations

from pathlib import Path
from typing import List

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.regression]

REPO_ROOT = Path(__file__).resolve().parents[4]
#: The script's file name and its npm package.
SCRIPT_NAMES = ("controlvar-visual", "@controlvar/visual")
SUFFIXES = {".ts", ".tsx", ".js", ".jsx", ".html", ".json", ".mjs"}


def _sources() -> List[Path]:
    found: List[Path] = []
    for root in (
        REPO_ROOT / "frontend" / "src",
        REPO_ROOT / "frontend" / "public",
        REPO_ROOT / "modules" / "frontend" / "src",
    ):
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            parts = path.relative_to(REPO_ROOT).parts
            if "tests" in parts or "node_modules" in parts or ".next" in parts:
                continue
            if path.is_file() and path.suffix in SUFFIXES:
                found.append(path)
    return found


def _references(files: List[Path]) -> List[str]:
    return [
        path.as_posix()
        for path in files
        if any(
            name in path.read_text(encoding="utf-8", errors="replace")
            for name in SCRIPT_NAMES
        )
    ]


def test_the_scan_reads_the_dashboard_sources():
    files = _sources()
    names = {p.relative_to(REPO_ROOT).as_posix() for p in files}
    assert "frontend/src/pages/experiments/[id].tsx" in names, (
        "the scan did not read the experiment page: it is broken, not clean"
    )
    assert len(files) > 100


def test_a_reference_to_the_script_is_found(tmp_path):
    planted = tmp_path / "Page.tsx"
    planted.write_text('<script src="/controlvar-visual.js" />', encoding="utf-8")
    assert _references([planted]) == [planted.as_posix()]
    imported = tmp_path / "Editor.tsx"
    imported.write_text("import { start } from '@controlvar/visual';", encoding="utf-8")
    assert _references([imported]) == [imported.as_posix()]


def test_no_dashboard_source_loads_the_visual_script():
    found = _references(_sources())
    assert not found, f"these load the visual editor's script: {found}"
