"""Nothing in the dashboard loads the visual editor's browser script (#1545).

The dashboard opens the visual editor on a site's own page, and gives each
site the tag that loads the script there; it never loads the script itself.
This reads the
dashboard's source files, both profiles' (``frontend/src`` and, where present,
``modules/frontend/src``), outside the tests, and finds the script's file name
in one module only: the one that writes a visual experiment's site tag as text
for a person to copy. That module is TypeScript, names neither the npm package
nor anything that loads a script (``document``, ``createElement``, ``import(``,
``next/script``), and no other source names the file or the package. It reads
files only (no git), so it runs the same in ``scripts/core_build.sh``'s copy,
which has no ``modules/``.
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
#: The one source that may name the script's file: it writes the site tag as text.
TAG_MODULE = "frontend/src/utils/siteTag.ts"
#: What that module must never hold: the package, or a way to load a script.
NOT_IN_THE_TAG_MODULE = (
    "@controlvar/visual",
    "document",
    "createElement",
    "import(",
    "next/script",
)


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


def _loading(path: Path) -> List[str]:
    """What the tag module holds that it must not, or that it is not TypeScript."""
    text = path.read_text(encoding="utf-8", errors="replace")
    found = [form for form in NOT_IN_THE_TAG_MODULE if form in text]
    if path.suffix != ".ts":
        found.append(f"a {path.suffix} file")
    return found


def test_a_tag_module_that_loads_the_script_is_found(tmp_path):
    clean = tmp_path / "siteTag.ts"
    clean.write_text(
        'export const tag = (o: string) => `<script src="${o}/controlvar-visual.js"></script>`;',
        encoding="utf-8",
    )
    assert _loading(clean) == []
    for line, form in (
        ("const s = document.createElement('script');", "document"),
        ("const s = createElement('script');", "createElement"),
        ("void import('/controlvar-visual.js');", "import("),
        ("import Script from 'next/script';", "next/script"),
        ("import { start } from '@controlvar/visual';", "@controlvar/visual"),
    ):
        planted = tmp_path / f"planted-{len(line)}.ts"
        planted.write_text(
            clean.read_text(encoding="utf-8") + "\n" + line, encoding="utf-8"
        )
        assert form in _loading(planted), line
    as_tsx = tmp_path / "siteTag.tsx"
    as_tsx.write_text(clean.read_text(encoding="utf-8"), encoding="utf-8")
    assert _loading(as_tsx) == ["a .tsx file"]


def test_no_dashboard_source_loads_the_visual_script():
    found = [
        Path(path).relative_to(REPO_ROOT).as_posix() for path in _references(_sources())
    ]
    others = [path for path in found if path != TAG_MODULE]
    assert not others, f"these load the visual editor's script: {others}"
    assert found == [TAG_MODULE], f"the tag module is not where it was: {found}"
    problems = _loading(REPO_ROOT / TAG_MODULE)
    assert not problems, f"the tag module loads or imports the script: {problems}"
