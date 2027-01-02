"""The visual editor's specs in Firefox and WebKit (#1545): on what they run, and where.

frontend/playwright.editor.config.ts holds two projects, ``editor-firefox``
and ``editor-webkit``, over frontend/tests/e2e/runtime/editor, with the
page-runtime project's own file pattern; playwright.config.ts's page-runtime
project runs the same files in Chromium. Browser E2E installs the two
browsers once, after the page-runtime reports are kept, then lists, runs and
checks each project, the check being scripts/check_page_runtime_run.py with
``--project <name>``. A project that runs nowhere, or runs more or less than
the editor's specs, or a step that may be skipped or fail and pass, would
leave the job green; so each is pinned here, and so are the chromium
install, the job's environment and the default browser path, which these
steps do not change.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]
PR_QA_GATE = REPO_ROOT / ".github" / "workflows" / "pr-qa-gate.yml"
FRONTEND = REPO_ROOT / "frontend"
CONFIG = FRONTEND / "playwright.config.ts"
EDITOR_CONFIG = FRONTEND / "playwright.editor.config.ts"
EDITOR_DIR = "./tests/e2e/runtime/editor"

PROJECTS = {
    "editor-firefox": (
        'use: { ...devices["Desktop Firefox"], launchOptions: { firefoxUserPrefs: '
        '{ "network.cookie.cookieBehavior": 5 } } },'
    ),
    "editor-webkit": 'use: { ...devices["Desktop Safari"] },',
}

#: The browser-e2e job's environment as these steps found it: its number of
#: entries, and the sha256 of its JSON with sorted keys. Any change to it
#: fails the last test below, which names its keys.
JOB_ENV = (16, "17640660db01ffcacde18eea88c9653754d92392f3302d204978ec609e019795")


def _job() -> dict:
    return yaml.safe_load(PR_QA_GATE.read_text(encoding="utf-8"))["jobs"]["browser-e2e"]


def _commands(step: dict) -> list[str]:
    """The step's shell lines, stripped, with comment lines and blanks dropped,
    and backslash continuations joined into one line."""
    joined = re.sub(r"[ \t]*\\\n\s*", " ", step.get("run", ""))
    return [
        line.strip()
        for line in joined.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]


def _steps_with(steps: list[dict], needle: str) -> list[int]:
    return [
        i for i, step in enumerate(steps) if any(needle in c for c in _commands(step))
    ]


def _named(steps: list[dict], name: str) -> int:
    hits = [i for i, step in enumerate(steps) if step.get("name") == name]
    assert len(hits) == 1, f"browser-e2e has {len(hits)} steps named {name!r}"
    return hits[0]


def _install_commands(browsers: str) -> list[str]:
    """An install step as the job writes them all: three tries, 10 s apart,
    exit 1 after the third."""
    return [
        "cd frontend",
        "for attempt in 1 2 3; do",
        f"npx playwright install --with-deps {browsers} && break",
        '[ "$attempt" -lt 3 ] || exit 1',
        'echo "playwright install failed (try $attempt of 3); retrying in 10 s"',
        "sleep 10",
        "done",
    ]


def _expected_commands(project: str) -> list[str]:
    config = "-c playwright.editor.config.ts"
    listing = f'"$RUNNER_TEMP/{project}-list.json"'
    run = f'"$RUNNER_TEMP/{project}-run.json"'
    return [
        "set -euo pipefail",
        "cd frontend",
        f"PLAYWRIGHT_JSON_OUTPUT_NAME={listing} "
        f"npx playwright test {config} --project={project} --list --reporter=json",
        f"PLAYWRIGHT_JSON_OUTPUT_NAME={run} "
        f"npx playwright test {config} --project={project} --reporter=list,json",
        f"python3 ../scripts/check_page_runtime_run.py {listing} {run} "
        f"tests/e2e/runtime/editor --project {project}",
    ]


def test_the_editor_config_runs_only_the_editor_specs() -> None:
    text = EDITOR_CONFIG.read_text(encoding="utf-8")
    assert re.findall(r"^\s*testDir:[^\n]*$", text, re.M) == [
        f'  testDir: "{EDITOR_DIR}",'
    ], "the editor config's testDir is not tests/e2e/runtime/editor alone"
    page_runtime = re.search(
        r'name: "page-runtime",\s*\n\s*(?P<match>testMatch: [^\n]*)\n',
        CONFIG.read_text(encoding="utf-8"),
    )
    assert page_runtime, "playwright.config.ts has no page-runtime testMatch"
    assert [
        line.strip() for line in re.findall(r"^\s*testMatch:[^\n]*$", text, re.M)
    ] == [page_runtime["match"].strip()], (
        "the editor config's testMatch is not the page-runtime project's"
    )
    assert "testIgnore" not in text
    specs = sorted((FRONTEND / EDITOR_DIR).glob("*.runtime.spec.ts"))
    assert specs, "no runtime spec in tests/e2e/runtime/editor"


def test_the_editor_config_has_exactly_the_two_projects() -> None:
    text = EDITOR_CONFIG.read_text(encoding="utf-8")
    assert len(re.findall(r"^\s*projects: \[", text, re.M)) == 1
    names = re.findall(r'^\s*name: "([^"]+)",', text, re.M)
    assert names == list(PROJECTS), names
    for name, use in PROJECTS.items():
        block = re.search(
            rf'name: "{re.escape(name)}",\s*\n(?P<body>(?:[ \t]+[^\n]*\n)+?)[ \t]+\}},',
            text,
        )
        assert block, f"no {name} project"
        assert [line.strip() for line in block["body"].splitlines()] == [use], (
            f"{name}: {block['body']!r}"
        )


def test_firefox_and_webkit_are_installed_once_after_the_page_runtime_reports() -> None:
    steps = _job()["steps"]
    installs = _steps_with(steps, "npx playwright install")
    chromium = _named(steps, "Install chromium only")
    editor = _named(steps, "Install Firefox and WebKit")
    assert installs == [chromium, editor], [steps[i]["name"] for i in installs]
    assert _commands(steps[editor]) == _install_commands("firefox webkit")
    assert editor > _named(steps, "Keep the page-runtime JSON reports"), (
        "Firefox and WebKit are installed before the page-runtime reports are kept"
    )


@pytest.mark.parametrize("project", list(PROJECTS))
def test_each_project_is_listed_run_and_checked(project: str) -> None:
    steps = _job()["steps"]
    hits = _steps_with(steps, f"--project={project}")
    assert len(hits) == 1, f"{len(hits)} browser-e2e steps run {project}"
    step = steps[hits[0]]
    assert _commands(step) == _expected_commands(project)
    assert step.get("env") == {"PLAYWRIGHT_API_URL": "http://localhost:8000"}
    assert hits[0] > _named(steps, "Install Firefox and WebKit")


def test_no_editor_step_can_be_skipped_or_fail_and_pass() -> None:
    steps = _job()["steps"]
    indexes = [_named(steps, "Install Firefox and WebKit")]
    indexes += [_steps_with(steps, f"--project={p}")[0] for p in PROJECTS]
    for i in indexes:
        assert "if" not in steps[i], f"{steps[i]['name']!r} has an if:"
        assert "continue-on-error" not in steps[i], (
            f"{steps[i]['name']!r} may fail and pass"
        )


def test_the_chromium_install_the_job_env_and_the_browser_path_are_unchanged() -> None:
    job = _job()
    steps = job["steps"]
    chromium = steps[_named(steps, "Install chromium only")]
    assert set(chromium) == {"name", "run"}
    assert _commands(chromium) == _install_commands("chromium")
    env = job["env"]
    digest = hashlib.sha256(json.dumps(env, sort_keys=True).encode()).hexdigest()
    assert (len(env), digest) == JOB_ENV, (
        f"the job's environment changed: {sorted(env)}"
    )
    assert "PLAYWRIGHT_BROWSERS_PATH" not in yaml.safe_dump(job)
    assert "PLAYWRIGHT_BROWSERS_PATH" not in EDITOR_CONFIG.read_text(encoding="utf-8")


def _run_install(tmp_path: Path, fail_first: int) -> tuple[int, int]:
    """Run the Firefox and WebKit install step's script under a downloader
    that fails its first ``fail_first`` calls; return (exit status, calls).
    ``sleep`` is a no-op."""
    steps = _job()["steps"]
    script = steps[_named(steps, "Install Firefox and WebKit")]["run"]
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls"
    (bin_dir / "npx").write_text(
        f'#!/bin/sh\necho x >> "{calls}"\n'
        f'[ "$(wc -l < "{calls}")" -gt {fail_first} ]\n',
        encoding="utf-8",
    )
    (bin_dir / "sleep").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    for tool in bin_dir.iterdir():
        tool.chmod(0o755)
    (tmp_path / "frontend").mkdir()
    done = subprocess.run(
        ["/bin/bash", "-e", "-c", script],
        cwd=tmp_path,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
    )
    count = len(calls.read_text().splitlines()) if calls.exists() else 0
    return done.returncode, count


def test_the_editor_install_exits_1_after_a_third_failed_try(tmp_path: Path) -> None:
    assert _run_install(tmp_path, fail_first=99) == (1, 3)


def test_the_editor_install_succeeds_on_the_third_try(tmp_path: Path) -> None:
    assert _run_install(tmp_path, fail_first=2) == (0, 3)
