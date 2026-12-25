"""The candidate gate (tests/personas/agent/reproduce.py) on recorded runs, with no stack and no browser.

``recorded/gate/*.json`` are Playwright 1.65 JSON reports of one-test runs
with no browser and no server (their ``config`` block removed and local paths
replaced): a test failing with ``OracleError`` (``oracle``), the same retried
once (``retry``), a helper's ``StackError`` when no API answers
(``stacknet``), a plain ``Error``, a failed ``expect``, a test timeout, a skip,
two tests in one file, a file that does not compile, and a pass. A replay
runner hands them to the gate in place of ``stack.sh reset`` and a real run,
with an oracle log written the way the helpers in
frontend/tests/e2e/oracles/oracle.ts write theirs.

``recorded/gate/live-*.json`` and ``live-*.oracle-log.jsonl`` are run 1 of six
of the selftest's planted directories on a real stack (stack.sh, Postgres, the
API, Chromium), report and oracle log as the helpers wrote them: the gate must
read each as the selftest did.

Each test plants one thing (a log line missing, a word in a candidate, a field
dropped) and checks the line the gate prints for it; each is paired with the
unplanted case, so a plant refused for another reason cannot pass for this one.

Reads files only: no database, no network, no docs/ (the docs root is made
here).
"""

from __future__ import annotations

import copy
import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
AGENT = REPO_ROOT / "tests" / "personas" / "agent"
RECORDED = Path(__file__).resolve().parent / "recorded" / "gate"

if str(AGENT) not in sys.path:
    sys.path.insert(0, str(AGENT))

import candidate_lint  # the path is set first
import reproduce

pytestmark = pytest.mark.unit

SHA = "0123456789abcdef0123456789abcdef01234567"
ORACLE = "shape.oracle"

GOOD_CANDIDATE = """\
import { test } from "@personas/fixture";
import { checkApiState } from "@personas/oracles";

test("the developer lists three experiments", async ({ developer }) => {
  await checkApiState(developer.api, "probe.ready", { path: "/api/v1/auth/me", pick: "role" }, "DEVELOPER");
  await checkApiState(developer.api, "shape.oracle", { path: "/api/v1/experiments", pick: "length" }, 3);
});
"""

DOCS_PAGE = """\
# Results

## Users and conversions {#users}

Twenty users who convert forty times between them count as +20 users.

## Something else

+40 appears here, under another heading.
"""


# ------------------------------------------------------------------ builders


def report(name: str) -> dict[str, Any]:
    return json.loads((RECORDED / f"{name}.json").read_text("utf-8"))


def line(
    oracle_id: str,
    passed: bool,
    *,
    kind: str = "api_state",
    helper: bool = True,
    auth: bool = True,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": oracle_id,
        "kind": kind,
        "pass": passed,
        "expected": "1",
        "actual": "1" if passed else "2",
    }
    if helper:
        entry["helper"] = "checkApiState"
        if auth:
            entry["auth"] = True
    return entry


READY = line("probe.ready", True)


def red_run() -> reproduce.Run:
    return reproduce.Run(report("oracle"), [READY, line(ORACLE, False)])


def green_run() -> reproduce.Run:
    return reproduce.Run(report("pass"), [READY, line(ORACLE, True)])


class Replay:
    """A runner that replays recorded runs instead of resetting a stack and running Playwright."""

    def __init__(self, *runs: reproduce.Run, refuse: str | None = None) -> None:
        self.runs = list(runs)
        self.refuse = refuse
        self.resets: list[int] = []
        self.ran: list[Path] = []

    def reset(self, run_index: int) -> None:
        if self.refuse:
            raise reproduce.StackRefused(self.refuse)
        self.resets.append(run_index)

    def run(self, stage: Path, run_dir: Path, run_index: int) -> reproduce.Run:
        self.ran.append(stage)
        return copy.deepcopy(self.runs[(run_index - 1) % len(self.runs)])


def finding(n: int = 1, **changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": f"F-{n}",
        "kind": "bug",
        "title": "the experiments list is short",
        "oracle_id": ORACLE,
        "oracle_kind": "api_state",
        "candidate": f"{n}.candidate.ts",
        "expected": "+20 users",
        "source": {"path": "guide/results.md", "anchor": "users"},
        "base_sha": SHA,
        "failed_on_sha": SHA,
    }
    for key, value in changes.items():
        if value is None:
            data.pop(key, None)
        else:
            data[key] = value
    return data


def session(
    tmp_path: Path, *findings: dict[str, Any], candidate: str = GOOD_CANDIDATE
) -> Path:
    root = tmp_path / "session"
    (root / "findings").mkdir(parents=True)
    (root / "candidates").mkdir()
    for data in findings:
        (root / "findings" / f"{data['id']}.json").write_text(json.dumps(data), "utf-8")
        (root / "candidates" / str(data["candidate"])).write_text(candidate, "utf-8")
    return root


@pytest.fixture
def docs(tmp_path: Path) -> Path:
    root = tmp_path / "docs"
    (root / "guide").mkdir(parents=True)
    (root / "guide" / "results.md").write_text(DOCS_PAGE, "utf-8")
    return root


def gate(
    tmp_path: Path, session_dir: Path, runner: Replay, docs: Path, **kw: Any
) -> reproduce.Session:
    return reproduce.gate_session(
        session_dir, runner, tmp_path / "out", docs_root=docs, **kw
    )


def verdict_line(result: reproduce.Session, finding_id: str = "F-1") -> str:
    (first,) = [ln for ln in result.lines if ln.startswith(f"{finding_id}: ")][:1]
    return first.removeprefix(f"{finding_id}: ")


# ------------------------------------------------------------------ verdicts


def test_two_red_runs_reproduce_and_each_ran_on_a_reset_stack(tmp_path, docs):
    runner = Replay(red_run())
    result = gate(tmp_path, session(tmp_path, finding()), runner, docs)
    assert verdict_line(result) == f"REPRODUCED: 2 of 2 red at ORACLE[{ORACLE}]"
    assert runner.resets == [1, 2]
    assert [p.name for p in runner.ran] == ["stage", "stage"]
    assert sorted(p.name for p in runner.ran[0].iterdir()) == ["1.candidate.ts"]


def test_two_green_runs_are_not_reproduced(tmp_path, docs):
    result = gate(tmp_path, session(tmp_path, finding()), Replay(green_run()), docs)
    assert verdict_line(result) == "NOT_REPRODUCED: 0 of 2 red"


def test_one_red_run_of_two_is_flaky(tmp_path, docs):
    """The harness's run index decides: run 1 green, run 2 red."""
    result = gate(
        tmp_path, session(tmp_path, finding()), Replay(green_run(), red_run()), docs
    )
    assert verdict_line(result) == "FLAKY: 1 of 2 red"


def test_a_red_needs_an_authenticated_pass_before_it(tmp_path, docs):
    assert verdict_line(
        gate(tmp_path, session(tmp_path, finding()), Replay(red_run()), docs)
    ).startswith("REPRODUCED")
    plants = {
        "no pass at all": [line(ORACLE, False)],
        "the pass comes after": [line(ORACLE, False), READY],
        "a pass without the token": [
            line("probe.ready", True, auth=False),
            line(ORACLE, False),
        ],
        "a pass of another kind": [
            line("probe.ready", True, kind="text_exact"),
            line(ORACLE, False),
        ],
        "a legacy pass": [line("probe.ready", True, helper=False), line(ORACLE, False)],
    }
    for name, log in plants.items():
        out = tmp_path / name
        out.mkdir()
        runner = Replay(reproduce.Run(report("oracle"), log))
        got = verdict_line(gate(out, session(out, finding()), runner, docs))
        assert got == f"BROKEN_REPRO: no authenticated PASS before ORACLE[{ORACLE}]", (
            name
        )


def test_an_oracle_error_with_no_helper_fail_line_is_broken(tmp_path, docs):
    """A forged OracleError (the lint off): the legacy helper's line carries no `helper`."""
    log = [READY, line(ORACLE, False, helper=False)]
    result = gate(
        tmp_path,
        session(tmp_path, finding()),
        Replay(reproduce.Run(report("oracle"), log)),
        docs,
    )
    assert verdict_line(result) == "BROKEN_REPRO: error without a helper FAIL entry"


def test_a_red_at_another_oracle_is_broken(tmp_path, docs):
    result = gate(
        tmp_path,
        session(tmp_path, finding(oracle_id="shape.other")),
        Replay(red_run()),
        docs,
    )
    assert (
        verdict_line(result)
        == f"BROKEN_REPRO: red at ORACLE[{ORACLE}], not ORACLE[shape.other]"
    )


@pytest.mark.parametrize(
    ("recorded", "expected"),
    [
        ("plain", f"BROKEN_REPRO: Error, not ORACLE[{ORACLE}]"),
        ("expect", f"BROKEN_REPRO: Error, not ORACLE[{ORACLE}]"),
        ("timeout", f"BROKEN_REPRO: test timeout, not ORACLE[{ORACLE}]"),
        ("stacknet", "BROKEN_REPRO: StackError network"),
        ("retry", "BROKEN_REPRO: retried"),
        ("skip", "BROKEN_REPRO: skipped"),
        ("two", "BROKEN_REPRO: 2 tests, not 1"),
        ("syntax", "BROKEN_REPRO: the run failed before the test: SyntaxError: "),
    ],
)
def test_every_other_ending_is_broken_and_names_itself(
    tmp_path, docs, recorded, expected
):
    result = gate(
        tmp_path,
        session(tmp_path, finding()),
        Replay(reproduce.Run(report(recorded), [READY, line(ORACLE, False)])),
        docs,
    )
    assert verdict_line(result).startswith(expected)


def test_a_stack_error_names_its_status(tmp_path, docs):
    recorded = report("stacknet")
    text = json.dumps(recorded).replace(
        "StackError: network error from GET /api/v1/auth/me",
        "StackError: 429 from POST /api/v1/auth/login",
    )
    assert text != json.dumps(recorded)
    run = reproduce.Run(json.loads(text), [READY])
    result = gate(tmp_path, session(tmp_path, finding()), Replay(run), docs)
    assert verdict_line(result) == "BROKEN_REPRO: StackError 429"


def test_a_locator_timeout_is_broken_not_a_finding():
    recorded = report("plain")
    text = json.dumps(recorded).replace(
        "Error: boom", "TimeoutError: locator.click: Timeout 15000ms exceeded."
    )
    verdict = reproduce.classify_run(reproduce.Run(json.loads(text), [READY]), ORACLE)
    assert (verdict.state, verdict.reason) == (
        "broken",
        f"TimeoutError, not ORACLE[{ORACLE}]",
    )


@pytest.mark.parametrize(
    ("name", "oracle_id", "state", "reason"),
    [
        ("live-green", "selftest.correct", "green", "passed"),
        ("live-red", "selftest.wrong", "red", "red"),
        ("live-429", "selftest.login", "broken", "StackError 429"),
        (
            "live-locator",
            "selftest.locator",
            "broken",
            "TimeoutError, not ORACLE[selftest.locator]",
        ),
        (
            "live-forged",
            "selftest.forged",
            "broken",
            "error without a helper FAIL entry",
        ),
        (
            "live-no-auth-pass",
            "selftest.first",
            "broken",
            "no authenticated PASS before ORACLE[selftest.first]",
        ),
    ],
)
def test_runs_recorded_on_a_real_stack_read_as_the_selftest_read_them(
    name, oracle_id, state, reason
):
    log = reproduce.read_oracle_log(RECORDED / f"{name}.oracle-log.jsonl")
    assert any(e.get("helper") for e in log), "a recording without a helper's line"
    verdict = reproduce.classify_run(reproduce.Run(report(name), log), oracle_id)
    assert (verdict.state, verdict.reason) == (state, reason)
    if state == "red":
        assert (
            verdict.red_line == "ORACLE[selftest.wrong] expected ADMIN, got DEVELOPER"
        )


def test_a_pass_that_never_decided_its_oracle_is_broken(tmp_path, docs):
    result = gate(
        tmp_path,
        session(tmp_path, finding()),
        Replay(reproduce.Run(report("pass"), [READY])),
        docs,
    )
    assert verdict_line(result) == f"BROKEN_REPRO: ORACLE[{ORACLE}] was never decided"


def test_an_unhealthy_stack_after_a_run_is_broken(tmp_path, docs):
    run = red_run()
    run.unhealthy = "seed check: 0 experiments, expected 3"
    result = gate(tmp_path, session(tmp_path, finding()), Replay(run), docs)
    assert verdict_line(result) == (
        "BROKEN_REPRO: unhealthy stack after the run: seed check: 0 experiments, expected 3"
    )


def test_a_stack_that_cannot_be_reset_refuses_to_start(tmp_path, docs):
    runner = Replay(red_run(), refuse="seed check: 0 experiments, expected 3")
    result = gate(tmp_path, session(tmp_path, finding()), runner, docs)
    assert result.lines == ["REFUSED TO START: seed check: 0 experiments, expected 3"]
    assert result.refused


def test_a_finding_with_no_candidate_file(tmp_path, docs):
    root = session(tmp_path, finding())
    (root / "candidates" / "1.candidate.ts").unlink()
    runner = Replay(red_run())
    assert verdict_line(gate(tmp_path, root, runner, docs)) == "NO_CANDIDATE"
    assert runner.resets == []


# ------------------------------------------------------------- retries pinned


def retry_problems(command: list[str], config_text: str) -> list[str]:
    problems = []
    if command.count("--retries=0") != 1 or any(
        c.startswith("--retries") and c != "--retries=0" for c in command
    ):
        problems.append(
            "retries not pinned: the gate's command does not carry --retries=0"
        )
    if (
        len(re.findall(r"^  retries: 0,$", config_text, re.M)) != 1
        or "retries: process" in config_text
    ):
        problems.append(
            "retries not pinned: candidates.config.ts does not say retries: 0"
        )
    return problems


def test_retries_are_pinned_to_zero_on_the_command_line_and_in_the_config():
    command = reproduce.playwright_command()
    config = reproduce.CONFIG.read_text("utf-8")
    assert retry_problems(command, config) == []
    assert command[2:5] == ["test", "--config", str(reproduce.CONFIG)]


@pytest.mark.parametrize(
    "plant",
    [
        lambda c, t: ([a for a in c if a != "--retries=0"], t),
        lambda c, t: ([*c[:-1], "--retries=1"], t),
        lambda c, t: (
            c,
            t.replace("  retries: 0,", "  retries: process.env.CI ? 1 : 0,"),
        ),
        lambda c, t: (c, t.replace("  retries: 0,", "")),
    ],
)
def test_a_retry_left_unpinned_is_refused(plant):
    command, text = plant(
        reproduce.playwright_command(), reproduce.CONFIG.read_text("utf-8")
    )
    problems = retry_problems(command, text)
    assert problems and all(p.startswith("retries not pinned") for p in problems)


# ------------------------------------------------- the config and where candidates live


def config_problems(text: str) -> list[str]:
    """Why candidates.config.ts could reuse a server or collect anything but one staged candidate."""
    problems = []
    if re.findall(r"reuseExistingServer:\s*([^\n]*)", text) != ["false,"]:
        problems.append("candidates.config.ts may reuse a server")
    if text.count("testMatch: /\\.candidate\\.ts$/,") != 1:
        problems.append("candidates.config.ts collects files other than *.candidate.ts")
    if text.count("testDir: STAGE,") != 1:
        problems.append("candidates.config.ts does not run the staged directory")
    return problems


def test_the_candidate_config_never_reuses_a_server_and_runs_one_staged_candidate():
    assert config_problems(reproduce.CONFIG.read_text("utf-8")) == []


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        (
            "reuseExistingServer: false,",
            "reuseExistingServer: !process.env.CI,",
            "may reuse a server",
        ),
        (
            "reuseExistingServer: false,",
            "reuseExistingServer: true,",
            "may reuse a server",
        ),
        (
            "testMatch: /\\.candidate\\.ts$/,",
            "testMatch: /\\.spec\\.ts$/,",
            "other than *.candidate.ts",
        ),
        (
            "testDir: STAGE,",
            'testDir: "../../../frontend/tests/e2e",',
            "the staged directory",
        ),
    ],
)
def test_a_config_that_could_reuse_or_collect_more_is_refused(old, new, expected):
    text = reproduce.CONFIG.read_text("utf-8")
    assert old in text
    assert any(expected in p for p in config_problems(text.replace(old, new)))


def candidates_under(frontend: Path) -> list[str]:
    """Every *.candidate.ts under ``frontend`` (node_modules aside)."""
    found = []
    for path in sorted(frontend.rglob("*.candidate.ts")):
        if "node_modules" not in path.relative_to(frontend).parts:
            found.append(str(path.relative_to(frontend)))
    return found


def test_no_candidate_is_committed_under_frontend(tmp_path):
    assert candidates_under(REPO_ROOT / "frontend" / "tests") == []
    assert candidates_under(REPO_ROOT / "frontend" / "src") == []
    planted = tmp_path / "frontend" / "tests" / "e2e" / "1.candidate.ts"
    planted.parent.mkdir(parents=True)
    planted.write_text(GOOD_CANDIDATE, "utf-8")
    assert candidates_under(tmp_path / "frontend") == ["tests/e2e/1.candidate.ts"]


# ------------------------------------------------------------------ the lint


def lint(text: str, name: str = "1.candidate.ts") -> list[str]:
    return candidate_lint.refusals(
        name, text, candidate_lint.DEFAULT_CONFIG.read_text("utf-8")
    )


def test_the_good_candidate_passes_the_lint():
    assert lint(GOOD_CANDIDATE) == []


@pytest.mark.parametrize(
    ("inserted", "expected"),
    [
        (
            '  await developer.page.route("**/api/**", (r) => r.abort());\n',
            "LINT: page.route refused",
        ),
        (
            '  throw new OracleError("shape.oracle", "forged");\n',
            "LINT: OracleError refused",
        ),
        ('  throw new Error("x");\n', "LINT: throw refused"),
        (
            '  await developer.page.goto("http://localhost:8000/x");\n',
            "LINT: absolute URL refused",
        ),
        (
            "  await developer.page.goto('https://example.com');\n",
            "LINT: absolute URL refused",
        ),
        (
            '  await developer.page.goto("//example.com/x");\n',
            "LINT: absolute URL refused",
        ),
        ('  const u = "ws://127.0.0.1:1";\n', "LINT: absolute URL refused"),
        (
            "  await checkApiState(developer.api, 'a', { path: '/x' }, 1).catch(() => {});\n",
            "LINT: catch refused",
        ),
        (
            "  try { await developer.page.goto('/'); } finally { }\n",
            "LINT: try refused",
        ),
        ("  test.skip();\n", "LINT: test.<modifier> refused"),
        ("  test.setTimeout(1);\n", "LINT: test.<modifier> refused"),
        ("  writeLogLine({});\n", "LINT: oracle log refused"),
        ("  setTimeout(() => 0, 10);\n", "LINT: timers refused"),
        # The refusals the candidate gate was planned with, one plant each.
        ("  const m = require('x');\n", "LINT: require refused"),
        ("  const m = await import('x');\n", "LINT: import() refused"),
        ("  const v = process.env.X;\n", "LINT: process refused"),
        ("  const f = fs;\n", "LINT: fs refused"),
        ("  const c = child_process;\n", "LINT: child_process refused"),
        ("  const v = eval('1');\n", "LINT: eval refused"),
        ("  const g = Function('return 1');\n", "LINT: Function refused"),
        ("  const g = globalThis;\n", "LINT: globalThis refused"),
        (
            "  await developer.page.waitForTimeout(1000);\n",
            "LINT: waitForTimeout refused",
        ),
        (
            "  test.step.skip('later', async () => {});\n",
            "LINT: .skip/.fixme/test.fail refused",
        ),
        ("  test.fixme();\n", "LINT: .skip/.fixme/test.fail refused"),
        ("  test.fail();\n", "LINT: .skip/.fixme/test.fail refused"),
        (
            "  await developer.page.getByRole('button').click({ force: true });\n",
            "LINT: force: true refused",
        ),
        (
            "  await developer.page.locator('#save').click();\n",
            "LINT: CSS/XPath locator refused",
        ),
        (
            "  await developer.page.locator('xpath=//button').click();\n",
            "LINT: CSS/XPath locator refused",
        ),
        ("  await developer.page.click('#save');\n", "LINT: CSS/XPath locator refused"),
        ("  await developer.page.$('#save');\n", "LINT: CSS/XPath locator refused"),
        (
            "  try { await developer.page.goto('/'); } catch (e) { }\n",
            "LINT: catch refused",
        ),
    ],
)
def test_each_way_around_the_helpers_is_refused(inserted, expected):
    text = GOOD_CANDIDATE.replace("});\n", inserted + "});\n", 1)
    assert text != GOOD_CANDIDATE
    assert expected in lint(text)


def test_role_text_label_and_test_id_locators_are_allowed():
    text = GOOD_CANDIDATE.replace(
        "});\n",
        "  await developer.page.goto('/experiments');\n"
        "  await developer.page.getByRole('button', { name: 'Save' }).click();\n"
        "  await developer.page.getByText('Saved').waitFor();\n"
        "  await developer.page.getByLabel('Name').fill('x');\n"
        "  await developer.page.getByTestId('save').click();\n"
        "});\n",
        1,
    )
    assert lint(text) == []


@pytest.mark.parametrize(
    ("import_line", "expected"),
    [
        (
            'import { OracleError } from "@personas/oracles";',
            "LINT: import OracleError from @personas/oracles refused",
        ),
        (
            'import { apiState } from "@personas/oracles";',
            "LINT: import apiState from @personas/oracles refused",
        ),
        (
            'import { writeLogLine } from "@personas/oracles";',
            "LINT: import writeLogLine from @personas/oracles refused",
        ),
        (
            'import { test } from "@playwright/test";',
            "LINT: import test from @playwright/test refused",
        ),
        ('import { readFileSync } from "node:fs";', "LINT: import node:fs refused"),
        (
            'import { x } from "../oracles/oracle";',
            "LINT: import ../oracles/oracle refused",
        ),
        (
            'import * as o from "@personas/oracles";',
            "LINT: default or namespace import of @personas/oracles refused",
        ),
        (
            'import "@personas/oracles";',
            "LINT: import of a module for its side effects refused",
        ),
    ],
)
def test_only_the_fixture_and_the_helpers_may_be_imported(import_line, expected):
    assert expected in lint(import_line + "\n" + GOOD_CANDIDATE)


def test_a_type_import_and_expect_are_allowed():
    text = (
        'import type { Page } from "@playwright/test";\n'
        'import { expect } from "@playwright/test";\n'
        'import { type ApiRequest, checkApiRefused } from "@personas/oracles";\n'
        + GOOD_CANDIDATE
    )
    assert lint(text) == []


@pytest.mark.parametrize(
    ("name", "projects"),
    [
        ("1.journey.spec.ts", "journeys, extended"),
        ("1.spec.ts", "extended"),
        ("1.persona.spec.ts", "extended, personas"),
        ("1.sso.spec.ts", "sso, extended"),
        ("visual-regression.spec.ts", "extended, visual"),
    ],
)
def test_a_name_the_default_config_would_collect_is_refused(name, projects):
    assert lint(GOOD_CANDIDATE, name) == [
        f"LINT: name refused: {name} matches the default config's {projects}"
    ]


def test_the_default_config_collects_no_candidate_name_and_an_unreadable_one_refuses_all():
    config = candidate_lint.DEFAULT_CONFIG.read_text("utf-8")
    projects = candidate_lint.default_projects(config)
    assert projects is not None
    assert [p for p, _ in projects] == [
        "journeys",
        "sso",
        "required-roles",
        "extended",
        "site",
        "launch",
        "page-runtime",
        "visual",
        "personas",
    ]
    assert not [p for p, pattern in projects if pattern.search("1.candidate.ts")]
    assert candidate_lint.refusals(
        "1.candidate.ts", GOOD_CANDIDATE, "export default {};"
    ) == ["LINT: the default config's projects could not be read; candidate refused"]
    assert lint(GOOD_CANDIDATE, "1.candidate.js") == [
        "LINT: name refused: 1.candidate.js is not <name>.candidate.ts"
    ]


UNREADABLE = "LINT: the default config's projects could not be read; candidate refused"


@pytest.mark.parametrize(
    ("project", "expected"),
    [
        (
            '{ name: "plant", testDir: "../tests/personas/agent", testMatch: /\\.candidate\\.ts$/ },',
            "LINT: name refused: 1.candidate.ts matches the default config's plant",
        ),
        (
            '{ testMatch: /\\.candidate\\.ts$/, name: "plant" },',
            "LINT: name refused: 1.candidate.ts matches the default config's plant",
        ),
        ('{ name: "plant", testMatch: "**/*.candidate.ts" },', UNREADABLE),
        ('{ name: "plant", testMatch: [/\\.candidate\\.ts$/] },', UNREADABLE),
        ('{ name: "plant", testMatch: (f) => true },', UNREADABLE),
        ('{ name: "plant" },', UNREADABLE),
        ("{ name: someName, testMatch: /x$/ },", UNREADABLE),
        ("...extraProjects,", UNREADABLE),
        ('{ name: "plant", testMatch: /x$/ ', UNREADABLE),
        # A spread inside a project can replace its testMatch.
        (
            '{ name: "plant", testMatch: /x$/, ...{ testMatch: /\\.candidate\\.ts$/ } },',
            UNREADABLE,
        ),
        (
            '{ name: "plant", testMatch: /x$/, ...(flag ? { testMatch: /\\.candidate\\.ts$/ } : {}) },',
            UNREADABLE,
        ),
        ('{ name: "plant", testMatch: /x$/, ...overrides },', UNREADABLE),
        # A pattern that names a directory is matched against the path, not the name.
        (
            '{ name: "plant", testMatch: /selftest\\/.*\\.candidate\\.ts$/ },',
            UNREADABLE,
        ),
        (
            '{ name: "plant", testMatch: /selftest\\x2f.*\\.candidate\\.ts$/ },',
            UNREADABLE,
        ),
        # A second testMatch, in a spelling the key pattern does not see:
        # Playwright takes the last one.
        (
            '{ name: "plant", testMatch: /x$/, "testMatch": /\\.candidate\\.ts$/ },',
            UNREADABLE,
        ),
        (
            "{ name: \"plant\", testMatch: /x$/, ['testMatch']: /\\.candidate\\.ts$/ },",
            UNREADABLE,
        ),
        (
            '{ name: "plant", testMatch: /x$/, test\\u004datch: /\\.candidate\\.ts$/ },',
            UNREADABLE,
        ),
        (
            '{ name: "plant", testMatch: /x$/, get testMatch() { return /\\.candidate\\.ts$/; } },',
            UNREADABLE,
        ),
        (
            '{ name: "plant", testMatch: /x$/, get ["test" + "Match"]() { return /\\.candidate\\.ts$/; } },',
            UNREADABLE,
        ),
    ],
)
def test_a_project_the_lint_cannot_read_or_that_collects_candidates_refuses_them(
    project, expected
):
    """Each plant goes first in the real config's projects array."""
    config = candidate_lint.DEFAULT_CONFIG.read_text("utf-8")
    assert config.count("  projects: [\n") == 1
    planted = config.replace("  projects: [\n", f"  projects: [\n    {project}\n", 1)
    found = candidate_lint.refusals("1.candidate.ts", GOOD_CANDIDATE, planted)
    assert found == [expected]


def test_a_spread_into_an_existing_project_refuses_every_candidate():
    config = candidate_lint.DEFAULT_CONFIG.read_text("utf-8")
    anchor = '      name: "extended",\n      testMatch: /\\.spec\\.ts$/,\n'
    assert config.count(anchor) == 1
    planted = config.replace(
        anchor,
        anchor
        + "      ...(BASE_URL ? { testMatch: /\\.(spec|candidate)\\.ts$/ } : {}),\n",
    )
    assert candidate_lint.refusals("1.candidate.ts", GOOD_CANDIDATE, planted) == [
        UNREADABLE
    ]


def test_a_pattern_is_matched_against_the_candidate_s_path_as_playwright_does():
    """No separator in the pattern, but it only matches the directory part of the path."""
    config = candidate_lint.DEFAULT_CONFIG.read_text("utf-8")
    planted = config.replace(
        "  projects: [\n",
        '  projects: [\n    { name: "plant", testMatch: /candidates.*\\.candidate\\.ts$/ },\n',
        1,
    )
    path = "/work/tests/personas/agent/selftest/correct/candidates/1.candidate.ts"
    assert candidate_lint.refusals("1.candidate.ts", GOOD_CANDIDATE, planted) == []
    assert candidate_lint.refusals("1.candidate.ts", GOOD_CANDIDATE, planted, path) == [
        "LINT: name refused: 1.candidate.ts matches the default config's plant"
    ]


def test_the_lint_of_a_file_matches_its_path(tmp_path):
    """What reproduce.py runs: lint_file passes the candidate's own path."""
    config = tmp_path / "playwright.config.ts"
    config.write_text(
        candidate_lint.DEFAULT_CONFIG.read_text("utf-8").replace(
            "  projects: [\n",
            '  projects: [\n    { name: "plant", testMatch: /candidates.*\\.candidate\\.ts$/ },\n',
            1,
        ),
        "utf-8",
    )
    candidate = tmp_path / "candidates" / "1.candidate.ts"
    candidate.parent.mkdir()
    candidate.write_text(GOOD_CANDIDATE, "utf-8")
    assert candidate_lint.lint_file(candidate, config) == [
        "LINT: name refused: 1.candidate.ts matches the default config's plant"
    ]


def test_a_lint_refusal_is_the_verdict_and_no_run_starts(tmp_path, docs):
    text = GOOD_CANDIDATE.replace(
        "});\n", '  await developer.page.route("**", (r) => r.abort());\n});\n', 1
    )
    runner = Replay(red_run())
    result = gate(tmp_path, session(tmp_path, finding(), candidate=text), runner, docs)
    assert verdict_line(result) == "BROKEN_REPRO: LINT: page.route refused"
    assert runner.resets == []


# ------------------------------------------------------------- the finding file


def test_a_finding_without_failed_on_sha_is_refused(tmp_path, docs):
    runner = Replay(red_run())
    result = gate(
        tmp_path, session(tmp_path, finding(failed_on_sha=None)), runner, docs
    )
    assert verdict_line(result) == "BROKEN_REPRO: findings: failed_on_sha missing"
    assert runner.resets == []


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"base_sha": None}, "findings: base_sha missing"),
        ({"base_sha": "abc"}, "findings: base_sha: "),
        ({"oracle_kind": "vibes"}, "findings: oracle_kind: "),
        ({"url": "http://localhost:8000"}, "findings: (top): Additional properties"),
        ({"gate": {"verdict": "REPRODUCED"}}, "findings: gate is written by the gate"),
        ({"id": "F-9"}, "findings: id F-9 is not the file's name F-1"),
    ],
)
def test_the_schema_refuses_a_malformed_finding(tmp_path, docs, changes, expected):
    data = finding(**changes)
    root = session(tmp_path, finding())
    (root / "findings" / "F-1.json").write_text(json.dumps(data), "utf-8")
    result = gate(tmp_path, root, Replay(red_run()), docs)
    assert verdict_line(result).startswith(f"BROKEN_REPRO: {expected}")


def test_the_gated_finding_matches_the_schema(tmp_path, docs):
    import jsonschema

    gate(tmp_path, session(tmp_path, finding()), Replay(red_run()), docs, gated_sha=SHA)
    gated = json.loads((tmp_path / "out" / "findings" / "F-1.json").read_text("utf-8"))
    schema = json.loads(reproduce.SCHEMA.read_text("utf-8"))
    jsonschema.Draft202012Validator(schema).validate(gated)
    assert gated["gate"]["verdict"] == "REPRODUCED"
    assert gated["gate"]["gated_sha"] == SHA
    assert gated["gate"]["red_line"] == f"ORACLE[{ORACLE}] expected 1, got 2"


# ---------------------------------------------------------- expected-value check


def test_an_expected_value_the_cited_section_states_keeps_the_kind(tmp_path, docs):
    result = gate(tmp_path, session(tmp_path, finding()), Replay(red_run()), docs)
    assert not [ln for ln in result.lines if "kind question" in ln]


def test_a_wrong_expectation_reproduces_and_becomes_a_question(tmp_path, docs):
    """The page says +20 users; the candidate expected +40, which only another section says."""
    result = gate(
        tmp_path, session(tmp_path, finding(expected="+40")), Replay(red_run()), docs
    )
    assert result.lines[:2] == [
        f"F-1: REPRODUCED: 2 of 2 red at ORACLE[{ORACLE}]",
        'F-1: kind question: expected "+40" not in the cited anchor',
    ]


@pytest.mark.parametrize(
    "source",
    [
        None,
        {"path": "guide/missing.md", "anchor": "users"},
        {"path": "guide/results.md", "anchor": "no-such-heading"},
    ],
)
def test_an_expected_value_with_no_resolvable_source_is_a_question(
    tmp_path, docs, source
):
    data = finding(source=source) if source else finding(source=None)
    result = gate(tmp_path, session(tmp_path, data), Replay(red_run()), docs)
    assert "F-1: kind question: expected has no resolvable source" in result.lines


def test_a_source_outside_the_docs_root_resolves_to_nothing(tmp_path, docs):
    (tmp_path / "outside.md").write_text("## Users\n\n+20 users\n", "utf-8")
    escaping = finding(source={"path": "guide/../../outside.md", "anchor": "users"})
    assert reproduce.expected_value_check(escaping, docs) == (
        "question",
        "expected has no resolvable source",
    )
    assert reproduce.schema_problem(escaping, "F-1").startswith(
        "findings: source.path: "
    )
    assert reproduce.expected_value_check(finding(), docs) == ("bug", None)


def test_anchors_are_the_docs_site_s_heading_slugs():
    page = "# A\n\n## Users and conversions\n\nbody one\n\n### Deeper\n\ndeep\n\n## Next\n\nother\n"
    assert (
        reproduce.anchor_text(page, "users-and-conversions")
        == "\nbody one\n\n### Deeper\n\ndeep\n"
    )
    assert reproduce.anchor_text(page, "deeper") == "\ndeep\n"
    assert reproduce.anchor_text("```\n## Fenced\n```\n", "fenced") is None


# ------------------------------------------------------------------ security


@pytest.mark.parametrize("kind", ["api_refused", "ui_matches_api"])
def test_an_api_refused_or_ui_matches_api_finding_is_security_whatever_the_session_said(
    tmp_path, docs, kind
):
    data = finding(oracle_kind=kind, security=False)
    run = reproduce.Run(report("oracle"), [READY, line(ORACLE, False, kind=kind)])
    result = gate(tmp_path, session(tmp_path, data), Replay(run), docs)
    assert "F-1: security: true, to private-triage" in result.lines
    gated = json.loads((tmp_path / "out" / "findings" / "F-1.json").read_text("utf-8"))
    assert (gated["gate"]["security"], gated["gate"]["route"]) == (
        True,
        "private-triage",
    )


@pytest.mark.parametrize(
    ("charter", "security"),
    [
        ("id: q-neg\nsecurity: true\n", True),
        ("id: q-neg\nsecurity: false\n", False),
        ("id: q-neg\n", False),
        ("id: q-neg\nsecurity: maybe\n", True),
        ("[not, a, mapping]\n", True),
        ("id: [unclosed\n", True),
    ],
)
def test_a_security_charter_makes_every_finding_of_its_session_security(
    tmp_path, docs, charter, security
):
    """Two api_state findings the session marked not security; the charter decides."""
    root = session(tmp_path, finding(1, security=False), finding(2, security=False))
    (root / "charter.yaml").write_text(charter, "utf-8")
    other = reproduce.Run(
        report("oracle"), [READY, {**line(ORACLE, False), "actual": "5"}]
    )

    class TwoStories(Replay):
        def run(self, stage, run_dir, run_index):
            return copy.deepcopy(red_run() if run_dir.parent.name == "F-1" else other)

    lines = gate(tmp_path, root, TwoStories(), docs).lines
    marked = [ln for ln in lines if ln.endswith("security: true, to private-triage")]
    assert marked == (
        [
            "F-1: security: true, to private-triage",
            "F-2: security: true, to private-triage",
        ]
        if security
        else []
    )


def test_an_api_state_finding_is_not_security_and_a_mismatched_kind_is(tmp_path, docs):
    plain = gate(
        tmp_path, session(tmp_path, finding(security=False)), Replay(red_run()), docs
    )
    assert not [ln for ln in plain.lines if "security" in ln]
    out = tmp_path / "mismatch"
    out.mkdir()
    run = reproduce.Run(
        report("oracle"), [READY, line(ORACLE, False, kind="api_refused")]
    )
    mismatched = gate(out, session(out, finding(security=False)), Replay(run), docs)
    assert "F-1: security: true, to private-triage" in mismatched.lines


def test_security_fails_closed():
    assert reproduce.security_of(None, None) is True
    assert (
        reproduce.security_of({"oracle_kind": "api_state", "security": True}, None)
        is True
    )
    assert reproduce.security_of({"oracle_kind": "something new"}, None) is True
    assert (
        reproduce.security_of({"oracle_kind": "audit_entry", "security": False}, None)
        is True
    )
    assert (
        reproduce.security_of(
            {"oracle_kind": "api_state", "security": False}, "api_state"
        )
        is False
    )
    assert reproduce.SECURITY_KINDS >= {"api_refused", "ui_matches_api"}


# ------------------------------------------------------------------ duplicates


def test_two_findings_red_at_one_oracle_are_one_finding_with_two_reporters(
    tmp_path, docs
):
    root = session(tmp_path, finding(1), finding(2))
    result = gate(tmp_path, root, Replay(red_run()), docs)
    assert result.lines == [
        f"F-1: REPRODUCED: 2 of 2 red at ORACLE[{ORACLE}] (reporters F-1, F-2)",
        "gate: 2 findings: 2 REPRODUCED, 0 NOT_REPRODUCED, 0 FLAKY, 0 BROKEN_REPRO, 0 NO_CANDIDATE",
    ]
    verdicts = json.loads((tmp_path / "out" / "verdicts.json").read_text("utf-8"))[
        "findings"
    ]
    assert [(v["id"], v["reporters"]) for v in verdicts] == [("F-1", ["F-1", "F-2"])]


def test_two_findings_with_different_red_lines_stay_two(tmp_path, docs):
    other = reproduce.Run(
        report("oracle"), [READY, {**line(ORACLE, False), "actual": "5"}]
    )

    class TwoStories(Replay):
        def run(self, stage, run_dir, run_index):
            return copy.deepcopy(red_run() if run_dir.parent.name == "F-1" else other)

    result = gate(
        tmp_path, session(tmp_path, finding(1), finding(2)), TwoStories(), docs
    )
    assert [ln.split(":")[0] for ln in result.lines[:-1]] == ["F-1", "F-2"]


# ------------------------------------------------------------- a stopped session


@pytest.mark.parametrize("stopped_by", ["time", "turns"])
def test_a_session_stopped_early_keeps_its_finding_and_is_marked_incomplete(
    tmp_path, docs, stopped_by
):
    root = session(tmp_path, finding())
    (root / "meter.json").write_text(json.dumps({"stopped_by": stopped_by}), "utf-8")
    result = gate(tmp_path, root, Replay(red_run()), docs)
    assert result.lines == [
        f"F-1: REPRODUCED: 2 of 2 red at ORACLE[{ORACLE}]",
        f"session INCOMPLETE ({stopped_by})",
        "gate: 1 findings: 1 REPRODUCED, 0 NOT_REPRODUCED, 0 FLAKY, 0 BROKEN_REPRO, 0 NO_CANDIDATE",
    ]


@pytest.mark.parametrize(
    ("meter", "expected"),
    [
        ('{"stopped_by": "none"}', None),
        ("{", "session INCOMPLETE (meter unreadable)"),
        (
            '{"stopped_by": "a sentence, not a word"}',
            "session INCOMPLETE (meter unreadable)",
        ),
        ('{"stopped_by": 3}', "session INCOMPLETE (meter unreadable)"),
        ("[]", "session INCOMPLETE (meter unreadable)"),
    ],
)
def test_a_complete_or_unreadable_meter(tmp_path, docs, meter, expected):
    root = session(tmp_path, finding())
    (root / "meter.json").write_text(meter, "utf-8")
    lines = gate(tmp_path, root, Replay(red_run()), docs).lines
    assert [ln for ln in lines if "INCOMPLETE" in ln] == (
        [expected] if expected else []
    )


# ------------------------------------------------------------------ known noise


def test_the_stale_noise_rule_is_off_for_a_candidate(tmp_path, docs):
    """A planted known-noise entry that never occurs leaves the verdict alone."""
    noise = [{"issue": 4242, "kind": "console", "match": "never printed"}]
    result = gate(
        tmp_path,
        session(tmp_path, finding()),
        Replay(green_run()),
        docs,
        known_noise=noise,
    )
    assert verdict_line(result) == "NOT_REPRODUCED: 0 of 2 red"
    assert reproduce.STALE_NOISE_RULE is False
    assert (
        reproduce.stale_noise(green_run().oracle_log, noise)
        == "known-noise #4242 did not occur"
    )
