"""Only the JavaScript and Python SDKs can answer a flag without asking the server.

Local evaluation starts from the ruleset, ``GET /api/v1/sdk/ruleset``: an SDK
whose source never requests it can only send each evaluation to the server.
This reads every SDK's source files (not its tests, examples or build output)
and requires that the ruleset route appears in exactly ``sdk/js`` and
``sdk/python``, and in the flag relay's source (``relay/``), read the same
way. The relay is not an SDK: it names the route because it forwards it, so a
local-evaluation SDK pointed at the relay fetches the server's ruleset through
it. ``is_source`` is the file rule; test_relay_path_inventory.py reads the
SDKs with it too. Reads files only.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Tuple

import pytest

pytestmark = [pytest.mark.unit]

REPO_ROOT = Path(__file__).resolve().parents[3]
SDK = REPO_ROOT / "sdk"
#: The flag relay: not in sdk/, read as if it were ``sdk/relay``.
RELAY = REPO_ROOT / "relay"
SOURCE = {
    ".ts",
    ".tsx",
    ".js",
    ".mjs",
    ".py",
    ".go",
    ".java",
    ".kt",
    ".swift",
    ".rb",
    ".php",
    ".cs",
    ".ex",
    ".exs",
    ".dart",
}
#: Directories that hold tests, examples, dependencies or build output.
NOT_SOURCE = {
    "__tests__",
    "__mocks__",
    "tests",
    "test",
    "spec",
    "Tests",
    "examples",
    "example",
    "Examples",
    "node_modules",
    "dist",
    "build",
    "target",
    "bin",
    "obj",
    "vendor",
    "deps",
    "_build",
}
ROUTE = "/api/v1/sdk/ruleset"


def source_files() -> List[Tuple[Path, Path]]:
    """``(path, path relative to its root)`` for every file under sdk/ and
    relay/: the first part of the relative path names the SDK, or the relay."""
    return [(p, p.relative_to(SDK)) for p in sorted(SDK.rglob("*"))] + [
        (p, p.relative_to(REPO_ROOT)) for p in sorted(RELAY.rglob("*"))
    ]


def is_source(path: Path, rel: Path) -> bool:
    """Whether *path* is a source file of the SDK (or the relay) that *rel*,
    its path relative to its root, starts with: not a test, an example, a
    dependency or build output."""
    if (
        not path.is_file()
        or path.suffix not in SOURCE
        or NOT_SOURCE & set(rel.parts[1:-1])
    ):
        return False
    return not (
        path.name.endswith(("_test.go", ".test.ts", ".test.tsx", ".spec.ts"))
        or path.name.startswith("test_")
    )


def sources_naming_the_ruleset() -> Dict[str, List[str]]:
    found: Dict[str, List[str]] = {}
    for path, rel in source_files():
        if not is_source(path, rel):
            continue
        if ROUTE in path.read_text(encoding="utf-8", errors="replace"):
            found.setdefault(rel.parts[0], []).append(rel.as_posix())
    return found


def test_only_the_javascript_and_python_sdks_request_the_ruleset():
    found = sources_naming_the_ruleset()
    assert sorted(found) == ["js", "python", "relay"], found


def test_the_scan_reads_every_sdk():
    scanned = {
        rel.parts[0]
        for path, rel in source_files()
        if path.is_file() and path.suffix in SOURCE
    }
    assert {
        "go",
        "java",
        "ruby",
        "php",
        "dotnet",
        "elixir",
        "flutter",
        "ios",
        "android",
        "react",
        "edge",
        "relay",
    } <= scanned
