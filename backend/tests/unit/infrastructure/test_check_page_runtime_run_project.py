"""scripts/check_page_runtime_run.py's ``--project`` argument (#1545).

The visual editor's specs (frontend/tests/e2e/runtime/editor) also run in
other browsers, as projects of their own; each such run is checked as
page-runtime's is, with ``--project NAME`` and the editor directory as
SPEC_DIR. Playwright names each listed file from the configuration's test
directory (``config.rootDir`` in the report), so the check compares full
paths. A skipped test, a test that passed only on its retry, a file of the
directory missing from the listing and a listed file outside it each fail
the check. With no argument it checks page-runtime as before
(backend/tests/unit/infrastructure/test_page_runtime_project.py).
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]
CHECK = REPO_ROOT / "scripts" / "check_page_runtime_run.py"
PROJECT = "editor-firefox"
EDITOR = "runtime/editor"
CLEAN = {"expected": 2, "unexpected": 0, "flaky": 0, "skipped": 0}


def _listing(root: Path | None, files: dict[str, int], project: str = PROJECT) -> dict:
    listing = {
        "suites": [
            {
                "title": name,
                "file": name,
                "specs": [
                    {
                        "title": f"t{i}",
                        "file": name,
                        "tests": [{"projectName": project, "status": "skipped"}],
                    }
                    for i in range(count)
                ],
                "suites": [],
            }
            for name, count in files.items()
        ],
        "errors": [],
    }
    if root is not None:
        listing["config"] = {"rootDir": str(root)}
    return listing


def _run(tmp_path: Path, on_disk: list[str], listing: dict, stats: dict, *args: str):
    root = tmp_path / "e2e"
    for name in on_disk:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("// spec\n", encoding="utf-8")
    (root / EDITOR).mkdir(parents=True, exist_ok=True)
    (tmp_path / "list.json").write_text(json.dumps(listing), encoding="utf-8")
    run = {"suites": [], "errors": [], "stats": stats}
    (tmp_path / "run.json").write_text(json.dumps(run), encoding="utf-8")
    return subprocess.run(
        [
            sys.executable,
            str(CHECK),
            str(tmp_path / "list.json"),
            str(tmp_path / "run.json"),
            str(root / EDITOR),
            *args,
        ],
        capture_output=True,
        text=True,
    )


#: Two editor specs, and a page-runtime spec outside their directory.
ON_DISK = [
    f"{EDITOR}/a.runtime.spec.ts",
    f"{EDITOR}/sub/b.runtime.spec.ts",
    "runtime/c.runtime.spec.ts",
]
LISTED = {f"{EDITOR}/a.runtime.spec.ts": 1, f"{EDITOR}/sub/b.runtime.spec.ts": 1}


def test_a_complete_clean_run_of_the_project_passes(tmp_path: Path) -> None:
    root = tmp_path / "e2e"
    result = _run(
        tmp_path, ON_DISK, _listing(root, LISTED), CLEAN, "--project", PROJECT
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert (
        f"{PROJECT}: 2 test(s) listed, each ran and passed first time" in result.stdout
    )


@pytest.mark.parametrize(
    ("listed", "stats", "with_root", "message"),
    [
        (LISTED, {**CLEAN, "expected": 1, "skipped": 1}, True, "skipped 1 != 0"),
        (LISTED, {**CLEAN, "expected": 1, "flaky": 1}, True, "flaky 1 != 0"),
        (LISTED, {**CLEAN, "expected": 1, "unexpected": 1}, True, "unexpected 1 != 0"),
        (
            {f"{EDITOR}/a.runtime.spec.ts": 2},
            CLEAN,
            True,
            "not listed ['sub/b.runtime.spec.ts']",
        ),
        (
            {**LISTED, "runtime/c.runtime.spec.ts": 1},
            {**CLEAN, "expected": 3},
            True,
            "/e2e/runtime/c.runtime.spec.ts']",
        ),
        (LISTED, CLEAN, False, f"the {PROJECT} listing carries no config.rootDir"),
        ({}, {**CLEAN, "expected": 0}, True, f"the {PROJECT} listing holds no test"),
    ],
    ids=["skipped", "retried", "failed", "unlisted", "outside", "no-root", "empty"],
)
def test_the_project_check_refuses(tmp_path, listed, stats, with_root, message) -> None:
    root = tmp_path / "e2e" if with_root else None
    result = _run(
        tmp_path, ON_DISK, _listing(root, listed), stats, "--project", PROJECT
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert f"::error::{PROJECT}:" in result.stdout, result.stdout
    assert message in result.stdout, result.stdout


def test_the_project_check_counts_only_that_projects_tests(tmp_path: Path) -> None:
    root = tmp_path / "e2e"
    listing = _listing(root, LISTED)
    for suite in listing["suites"]:
        suite["specs"][0]["tests"] += [
            {"projectName": "page-runtime"},
            {"projectName": "editor-webkit"},
        ]
    result = _run(tmp_path, ON_DISK, listing, CLEAN, "--project", PROJECT)
    assert result.returncode == 0, result.stdout + result.stderr


def test_without_the_argument_the_check_is_page_runtimes(tmp_path: Path) -> None:
    root = tmp_path / "e2e"
    result = _run(tmp_path, ON_DISK, _listing(root, LISTED), CLEAN)
    assert result.returncode == 1, result.stdout
    assert "::error::page-runtime:" in result.stdout, result.stdout
    assert "the page-runtime listing holds no test" in result.stdout, result.stdout


@pytest.mark.parametrize(
    "args", [("--project",), ("--project", ""), ("--projects", PROJECT), (PROJECT,)]
)
def test_a_malformed_project_argument_is_a_usage_error(tmp_path: Path, args) -> None:
    root = tmp_path / "e2e"
    result = _run(tmp_path, ON_DISK, _listing(root, LISTED), CLEAN, *args)
    assert result.returncode == 2, result.stdout + result.stderr
    assert "Usage: check_page_runtime_run.py" in result.stderr, result.stderr
