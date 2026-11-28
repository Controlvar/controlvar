"""The dashboard does not open the visual editor yet (#1545).

The API serves the visual editor's sign-in and session, and the limitations
page and the environment guide say the editor is not yet available in the
dashboard. That holds while no dashboard source calls the route that opens
it, making the editor link, and only the editor's own panel calls the
editor's routes. The panel (frontend/src/pages/visual-editor/ and
frontend/src/visual-editor/) is the page the editor shows inside a site, not
a way to open the editor; utils/routes.ts names its path once, to render it
on its own. The change that adds the dashboard's editor button fails this
test, and changes those sentences with it.

Reads files only, with no git, so it runs the same in
``scripts/core_build.sh``'s copy, where ``modules/`` is gone.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterator

import pytest

pytestmark = [pytest.mark.unit]

REPO_ROOT = Path(__file__).resolve().parents[4]
#: The dashboard's source: the core app and, in a full checkout, the modules'.
SOURCE_ROOTS = (
    REPO_ROOT / "frontend" / "src",
    REPO_ROOT / "modules" / "frontend" / "src",
)
SUFFIXES = frozenset({".ts", ".tsx", ".js", ".jsx"})
#: The path that makes the editor link: no scanned file calls it, the panel's included.
LINK_PATH = "/visual/editor-tickets"
#: The editor's own routes: only the panel calls them.
EDITOR_ROUTES = "/visual-editor/"
#: The panel's files.
PANEL_DIRS = (
    REPO_ROOT / "frontend" / "src" / "pages" / "visual-editor",
    REPO_ROOT / "frontend" / "src" / "visual-editor",
)
#: Names the panel's path exactly once, to render it with no provider.
ROUTES_TS = REPO_ROOT / "frontend" / "src" / "utils" / "routes.ts"
PANEL_ROUTE = '"/visual-editor/panel"'


def _sources() -> Iterator[Path]:
    for root in SOURCE_ROOTS:
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if path.suffix in SUFFIXES and "tests" not in path.relative_to(root).parts:
                yield path


def _in_panel(path: Path) -> bool:
    return any(path.is_relative_to(panel_dir) for panel_dir in PANEL_DIRS)


def _routes_ts_names_only_the_panel(text: str) -> bool:
    return text.count(EDITOR_ROUTES) == 1 and text.count(PANEL_ROUTE) == 1


def test_the_dashboard_does_not_open_the_visual_editor_yet() -> None:
    sources = list(_sources())
    assert len(sources) > 200, f"the scan sees the dashboard: {len(sources)} files"
    found = []
    for path in sources:
        text = path.read_text(encoding="utf-8", errors="replace")
        where = path.relative_to(REPO_ROOT)
        if LINK_PATH in text:
            found.append(f"{where}: {LINK_PATH}")
        if EDITOR_ROUTES not in text or _in_panel(path):
            continue
        if path == ROUTES_TS and _routes_ts_names_only_the_panel(text):
            continue
        found.append(f"{where}: {EDITOR_ROUTES} x{text.count(EDITOR_ROUTES)}")
    assert found == [], f"the dashboard calls the visual editor: {sorted(found)}"


def test_routes_ts_names_the_panel_once() -> None:
    text = ROUTES_TS.read_text(encoding="utf-8")
    assert _routes_ts_names_only_the_panel(text), (
        f"{ROUTES_TS.relative_to(REPO_ROOT)}: {EDITOR_ROUTES} x{text.count(EDITOR_ROUTES)}, "
        f"{PANEL_ROUTE} x{text.count(PANEL_ROUTE)}; want 1 and 1"
    )
