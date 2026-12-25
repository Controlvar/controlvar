"""The candidate gate: run each finding's candidate test twice on a freshly reset stack and say what it shows.

A session directory holds findings and their candidate tests::

    findings/F-<n>.json          one finding each (findings.schema.json)
    candidates/<n>.candidate.ts  the test the finding names
    meter.json                   optional: how the session ended,
                                 {"stopped_by": "none" or why it stopped early}
    charter.yaml                 optional: the session's charter; its
                                 ``security`` is read

For every finding the gate checks the file against the schema, lints the
candidate (candidate_lint.py), stages it alone in a directory of its own, and twice
resets the stack (stack.sh reset: a new database, seeded, and a new API
process), runs it with candidates.config.ts and ``--retries=0``, and checks
the stack's health and seed afterwards. It reads each run from Playwright's
JSON report and the oracle log (the helpers in oracles/oracle.ts are meant to
write its lines), and takes nothing the finding file claims as evidence. A
verdict is evidence for review, not a substitute for it:

* a run is **red** when the test failed with ``OracleError`` at the finding's
  ``oracle_id``, the log holds the helper's FAIL line for it, and before that
  line at least one authenticated ``api_state`` PASS from a helper (so the
  persona was signed in and the API answered);
* **green** when it passed and a helper decided that oracle, passing;
* **broken** otherwise: a StackError (429, 5xx, no answer), any other error
  (a timeout, a locator, a forged ``OracleError`` with no helper FAIL line), a
  second attempt, a skip, not exactly one test, an error of the run's own, or
  an unhealthy stack afterwards.

Verdicts: ``REPRODUCED`` (2 of 2 red), ``NOT_REPRODUCED`` (0 of 2),
``FLAKY`` (1 of 2), ``BROKEN_REPRO`` (a broken run, a lint refusal, a finding
the schema refuses), ``NO_CANDIDATE``. The stale-noise rule of the persona
days is off: a candidate visits a page or two, so a known-noise entry it does
not meet says nothing.

After the verdict, independent of it:

* the expected-value check: the finding's ``expected`` must occur, verbatim,
  in the section of the docs page its ``source`` cites (under ``--docs-root``),
  else its kind becomes ``question``. A wrong expectation still reproduces
  (it fails every time); this is where it is caught;
* the security class, fail closed: true when the oracle kind is one of
  SECURITY_KINDS, when the session said so, when the kind is unknown, when
  the log's kind is not the finding's, and for every finding of a session
  whose charter says ``security: true`` (or whose charter.yaml cannot be
  read). The session's ``false`` never lowers it;
* duplicates: REPRODUCED findings red at the same oracle with the same red
  line are one finding with several reporters.

It prints one line per finding (``F-<n>: <VERDICT>: <why>``), the kind and
security lines, ``session INCOMPLETE (<stopped_by>)`` when the meter says the
session stopped early, and a count line; and writes ``verdicts.json`` and the
gated findings (each with ``gate`` added) under ``--out``. Playwright's output
goes to files under ``--out`` only.

It refuses to start, before any socket opens, unless the stack variables are
set (stack_env.py), and prints ``REFUSED TO START: <why>`` (exit 2) when the
stack cannot be reset and seeded. Otherwise it exits 0, whatever the verdicts.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import candidate_lint  # noqa: E402  (the directory is put on the path first)
import stack_env  # noqa: E402

ROOT = HERE.parent.parent.parent
FRONTEND = ROOT / "frontend"
STACK = HERE / "stack.sh"
CONFIG = HERE / "candidates.config.ts"
SCHEMA = HERE / "findings.schema.json"
DOCS = ROOT / "docs"
KNOWN_NOISE = FRONTEND / "tests" / "e2e" / "oracles" / "known-noise.json"
PLAYWRIGHT_CLI = FRONTEND / "node_modules" / "@playwright" / "test" / "cli.js"

RUNS = 2
#: Seconds one Playwright run may take: the test's 120 s, the static
#: server's 60 s to start, and room to start a browser.
RUN_TIMEOUT_S = 300
#: Off for a candidate (see the module docstring). check_run.py applies it to
#: the full persona-days run, where every listed entry must occur.
STALE_NOISE_RULE = False

ORACLE_KINDS = frozenset(
    {
        "api_state",
        "api_refused",
        "ui_matches_api",
        "count_delta",
        "hash_vector",
        "audit_entry",
        "text_exact",
        "network_allowlist",
    }
)
#: An oracle of these kinds guards who may do or see what: its findings go to
#: private triage.
SECURITY_KINDS = frozenset(
    {"api_refused", "ui_matches_api", "audit_entry", "network_allowlist"}
)
#: meter.json's stopped_by: "none", or one short word saying why the session
#: stopped early, printed as it is.
_STOPPED_BY = re.compile(r"[a-z_]{1,20}")

VERDICTS = ("REPRODUCED", "NOT_REPRODUCED", "FLAKY", "BROKEN_REPRO", "NO_CANDIDATE")

_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_ORACLE_ERROR = re.compile(r"^OracleError: ORACLE\[(?P<id>[^\]\n]{1,200})\]")
_STACK_ERROR = re.compile(r"^StackError: (?P<what>\S{1,40})")
_ERROR_NAME = re.compile(r"^(?P<name>[A-Za-z_$][\w$]{0,60}): ")


class StackRefused(Exception):
    """The stack could not be reset, seeded or checked: nothing can be judged on it."""


@dataclass
class Run:
    """What one run left: Playwright's report, the oracle log, the stack's health."""

    report: dict[str, Any] | None
    oracle_log: list[dict[str, Any]]
    #: None when healthy after the run, else why not
    unhealthy: str | None = None


@dataclass
class RunVerdict:
    state: str  # "red" | "green" | "broken"
    reason: str
    red_line: str | None = None
    logged_kind: str | None = None


@dataclass
class Result:
    finding_id: str
    verdict: str
    line: str
    finding: dict[str, Any] | None = None
    red_line: str | None = None
    kind: str = "question"
    kind_reason: str | None = None
    security: bool = True
    reporters: list[str] = field(default_factory=list)
    oracle_id: str | None = None


class Runner(Protocol):
    def reset(self, run_index: int) -> None: ...

    def run(self, stage: Path, run_dir: Path, run_index: int) -> Run: ...


# ------------------------------------------------------------------ one run


def _first_line(text: str) -> str:
    return _ANSI.sub("", text or "").strip().split("\n", 1)[0].strip()


def _tests(report: dict[str, Any]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []

    def walk(suite: dict[str, Any]) -> None:
        for spec in suite.get("specs", []):
            found.extend(spec.get("tests", []))
        for child in suite.get("suites", []):
            walk(child)

    for suite in report.get("suites", []):
        walk(suite)
    return found


def _helper_lines(log: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [e for e in log if isinstance(e.get("helper"), str) and "id" in e]


def red_line_of(entry: dict[str, Any]) -> str:
    return f"ORACLE[{entry['id']}] expected {entry.get('expected')}, got {entry.get('actual')}"


def classify_run(run: Run, oracle_id: str) -> RunVerdict:
    """Red, green or broken, from the report and the oracle log alone."""
    want = f"ORACLE[{oracle_id}]"
    if run.report is None:
        return RunVerdict("broken", "no report from the run")
    if run.report.get("errors"):
        first = _first_line(run.report["errors"][0].get("message", ""))
        return RunVerdict("broken", f"the run failed before the test: {first[:200]}")
    tests = _tests(run.report)
    if len(tests) != 1:
        return RunVerdict("broken", f"{len(tests)} tests, not 1")
    test = tests[0]
    results = test.get("results") or []
    if len(results) != 1 or any(r.get("retry", 0) for r in results):
        return RunVerdict("broken", "retried")
    result = results[0]
    status = result.get("status")
    helpers = _helper_lines(run.oracle_log)
    mine = [e for e in helpers if e.get("id") == oracle_id]
    if status == "skipped" or test.get("status") == "skipped":
        verdict = RunVerdict("broken", "skipped")
    elif status == "passed" and test.get("status") == "expected":
        passes = [e for e in mine if e.get("pass") is True]
        if any(e.get("pass") is not True for e in helpers):
            verdict = RunVerdict("broken", "a helper FAIL line in a run that passed")
        elif not passes:
            verdict = RunVerdict("broken", f"{want} was never decided")
        else:
            verdict = RunVerdict("green", "passed", logged_kind=passes[0].get("kind"))
    elif status == "timedOut":
        verdict = RunVerdict("broken", f"test timeout, not {want}")
    elif status != "failed":
        verdict = RunVerdict("broken", f"the test ended {status}, not {want}")
    else:
        errors = result.get("errors") or (
            [result["error"]] if result.get("error") else []
        )
        first = _first_line(errors[0].get("message", "")) if errors else ""
        verdict = _classify_failure(first, oracle_id, helpers)
    if verdict.state != "broken" and run.unhealthy:
        return RunVerdict("broken", f"unhealthy stack after the run: {run.unhealthy}")
    return verdict


def _classify_failure(
    first: str, oracle_id: str, helpers: list[dict[str, Any]]
) -> RunVerdict:
    want = f"ORACLE[{oracle_id}]"
    stack = _STACK_ERROR.match(first)
    if stack:
        return RunVerdict("broken", f"StackError {stack.group('what')}")
    oracle = _ORACLE_ERROR.match(first)
    if not oracle:
        name = _ERROR_NAME.match(first)
        shown = name.group("name") if name else "an error"
        return RunVerdict("broken", f"{shown}, not {want}")
    failed_at = oracle.group("id")
    fails = [
        i
        for i, e in enumerate(helpers)
        if e.get("id") == failed_at and e.get("pass") is False
    ]
    if not fails:
        return RunVerdict("broken", "error without a helper FAIL entry")
    if failed_at != oracle_id:
        return RunVerdict("broken", f"red at ORACLE[{failed_at}], not {want}")
    at = fails[-1]
    before = [
        e
        for e in helpers[:at]
        if e.get("kind") == "api_state"
        and e.get("pass") is True
        and e.get("auth") is True
    ]
    if not before:
        return RunVerdict("broken", f"no authenticated PASS before {want}")
    entry = helpers[at]
    return RunVerdict(
        "red", "red", red_line=red_line_of(entry), logged_kind=entry.get("kind")
    )


def combine(verdicts: list[RunVerdict], oracle_id: str) -> tuple[str, str]:
    """The verdict and its line from the runs (a broken run ends the finding)."""
    for index, verdict in enumerate(verdicts, start=1):
        if verdict.state == "broken":
            where = "" if len(verdicts) == 1 and index == 1 else f" (run {index})"
            return "BROKEN_REPRO", f"BROKEN_REPRO: {verdict.reason}{where}"
    reds = sum(1 for v in verdicts if v.state == "red")
    if reds == len(verdicts):
        return (
            "REPRODUCED",
            f"REPRODUCED: {reds} of {len(verdicts)} red at ORACLE[{oracle_id}]",
        )
    if reds == 0:
        return "NOT_REPRODUCED", f"NOT_REPRODUCED: 0 of {len(verdicts)} red"
    return "FLAKY", f"FLAKY: {reds} of {len(verdicts)} red"


def stale_noise(log: list[dict[str, Any]], entries: list[dict[str, Any]]) -> str | None:
    """check_run.py's rule: an entry that did not occur. Not applied while STALE_NOISE_RULE is off."""
    seen = {e.get("noise") for e in log if "noise" in e}
    for entry in entries:
        if entry.get("issue") not in seen:
            return f"known-noise #{entry.get('issue')} did not occur"
    return None


# ------------------------------------------------------------- after the runs


def slugify(text: str) -> str:
    """The docs site's heading anchors (Python-Markdown's toc slugify)."""
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^\w\s-]", "", text).strip().lower()
    return re.sub(r"[-\s]+", "-", text)


_HEADING = re.compile(r"^(#{1,6})[ \t]+(.{1,300}?)[ \t]*#*[ \t]*$")
_ATTR_ID = re.compile(r"\{[^}]{0,200}#([A-Za-z0-9_-]{1,120})[^}]{0,200}\}\s*$")


def anchor_text(page: str, anchor: str) -> str | None:
    """The text of the section headed by ``anchor``, or None when no heading has it."""
    lines = page.splitlines()
    fenced = False
    start = level = None
    for index, line in enumerate(lines):
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
            continue
        match = None if fenced else _HEADING.match(line)
        if not match:
            continue
        depth, title = len(match.group(1)), match.group(2)
        if start is not None and level is not None and depth <= level:
            return "\n".join(lines[start:index])
        explicit = _ATTR_ID.search(title)
        slug = explicit.group(1) if explicit else slugify(_ATTR_ID.sub("", title))
        if start is None and slug == anchor:
            start, level = index + 1, depth
    return None if start is None else "\n".join(lines[start:])


def expected_value_check(
    finding: dict[str, Any], docs_root: Path
) -> tuple[str, str | None]:
    """The finding's kind after the check, and why it became a question."""
    source = finding.get("source")
    if not isinstance(source, dict):
        return "question", "expected has no resolvable source"
    root = docs_root.resolve()
    page = (root / str(source.get("path", ""))).resolve()
    try:
        page.relative_to(root)
    except ValueError:
        return "question", "expected has no resolvable source"
    if not page.is_file():
        return "question", "expected has no resolvable source"
    text = anchor_text(
        page.read_text(encoding="utf-8", errors="replace"), str(source.get("anchor"))
    )
    if text is None:
        return "question", "expected has no resolvable source"
    expected = str(finding.get("expected", ""))
    if expected not in text:
        return "question", f'expected "{expected}" not in the cited anchor'
    if finding.get("kind") == "question":
        return "question", "the session's own"
    return "bug", None


def security_of(finding: dict[str, Any] | None, logged_kind: str | None) -> bool:
    """Fail closed: only a known, agreed, non-security kind the session did not flag is false."""
    if not isinstance(finding, dict):
        return True
    declared = finding.get("oracle_kind")
    if finding.get("security") is True or declared not in ORACLE_KINDS:
        return True
    if logged_kind is not None and logged_kind != declared:
        return True
    return declared in SECURITY_KINDS


def charter_security(session: Path) -> bool | None:
    """The session's charter's ``security``: None when the session has no
    charter.yaml, True when it cannot be read or ``security`` is not a boolean
    (fail closed), else its value (absent is False)."""
    path = session / "charter.yaml"
    if not path.exists():
        return None
    import yaml

    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (yaml.YAMLError, UnicodeDecodeError):
        return True
    if not isinstance(data, dict):
        return True
    value = data.get("security", False)
    return value if isinstance(value, bool) else True


def schema_problem(finding: Any, file_id: str) -> str | None:
    """The first reason the schema refuses ``finding``, as ``findings: ...``."""
    import jsonschema

    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    if isinstance(finding, dict) and "gate" in finding:
        return "findings: gate is written by the gate"
    errors = sorted(
        jsonschema.Draft202012Validator(schema).iter_errors(finding),
        key=lambda e: (list(e.absolute_path), e.message),
    )
    if errors:
        error = errors[0]
        if error.validator == "required":
            missing = re.search(r"'([^']+)' is a required property", error.message)
            where = ".".join(str(p) for p in error.absolute_path)
            name = missing.group(1) if missing else error.message
            return f"findings: {where + '.' if where else ''}{name} missing"
        where = ".".join(str(p) for p in error.absolute_path) or "(top)"
        return f"findings: {where}: {error.message[:200]}"
    if finding.get("id") != file_id:
        return f"findings: id {finding.get('id')} is not the file's name {file_id}"
    return None


# ------------------------------------------------------------------ the session


@dataclass
class Session:
    lines: list[str]
    results: list[Result]
    refused: str | None = None


def _finding_files(session: Path) -> list[Path]:
    def number(path: Path) -> int:
        match = re.fullmatch(r"F-([0-9]{1,4})", path.stem)
        return int(match.group(1)) if match else 10**6

    return sorted(
        (session / "findings").glob("*.json"), key=lambda p: (number(p), p.name)
    )


def _meter_line(session: Path) -> str | None:
    meter = session / "meter.json"
    if not meter.exists():
        return None
    try:
        stopped = json.loads(meter.read_text(encoding="utf-8")).get("stopped_by")
    except (ValueError, AttributeError):
        return "session INCOMPLETE (meter unreadable)"
    if not isinstance(stopped, str) or not _STOPPED_BY.fullmatch(stopped):
        return "session INCOMPLETE (meter unreadable)"
    return None if stopped == "none" else f"session INCOMPLETE ({stopped})"


def gate_finding(
    path: Path,
    session: Path,
    runner: Runner,
    out: Path,
    docs_root: Path,
    *,
    lint_candidate: bool = True,
    known_noise: list[dict[str, Any]] | None = None,
    after_reset: Callable[[int, dict[str, Any]], None] | None = None,
) -> Result:
    """One finding: schema, lint, two reset-and-run rounds, verdict, kind, security."""
    file_id = path.stem
    try:
        finding = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return Result(file_id, "BROKEN_REPRO", "BROKEN_REPRO: findings: not JSON")
    problem = schema_problem(finding, file_id)
    if problem:
        return Result(
            file_id,
            "BROKEN_REPRO",
            f"BROKEN_REPRO: {problem}",
            finding=finding if isinstance(finding, dict) else None,
            security=security_of(finding if isinstance(finding, dict) else None, None),
        )
    oracle_id = finding["oracle_id"]
    result = Result(
        file_id, "NO_CANDIDATE", "NO_CANDIDATE", finding=finding, oracle_id=oracle_id
    )
    result.kind, result.kind_reason = expected_value_check(finding, docs_root)
    candidate = session / "candidates" / finding["candidate"]
    if not candidate.is_file():
        result.security = security_of(finding, None)
        return result

    if lint_candidate:
        found = candidate_lint.lint_file(candidate)
        if found:
            result.verdict, result.line = (
                "BROKEN_REPRO",
                f"BROKEN_REPRO: {'; '.join(found)}",
            )
            result.security = security_of(finding, None)
            return result

    stage = out / file_id / "stage"
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)
    shutil.copyfile(candidate, stage / candidate.name)
    verdicts: list[RunVerdict] = []
    for index in range(1, RUNS + 1):
        runner.reset(index)
        if after_reset is not None:
            after_reset(index, finding)
        run_dir = out / file_id / f"run{index}"
        if run_dir.exists():
            shutil.rmtree(run_dir)
        run_dir.mkdir(parents=True)
        run = runner.run(stage, run_dir, index)
        verdict = classify_run(run, oracle_id)
        if STALE_NOISE_RULE and verdict.state != "broken":
            stale = stale_noise(run.oracle_log, known_noise or [])
            if stale:
                verdict = RunVerdict("broken", stale)
        verdicts.append(verdict)
        if verdict.state == "broken":
            break
    result.verdict, result.line = combine(verdicts, oracle_id)
    reds = [v for v in verdicts if v.state == "red"]
    result.red_line = reds[0].red_line if reds else None
    logged = next((v.logged_kind for v in verdicts if v.logged_kind), None)
    result.security = security_of(finding, logged)
    return result


def collapse(results: list[Result]) -> list[Result]:
    """REPRODUCED findings red at the same oracle with the same red line become one, with every reporter."""
    kept: list[Result] = []
    by_key: dict[tuple[str | None, str | None], Result] = {}
    for result in results:
        result.reporters = [result.finding_id]
        if result.verdict == "REPRODUCED":
            key = (result.oracle_id, result.red_line)
            first = by_key.get(key)
            if first is not None:
                first.reporters.append(result.finding_id)
                first.security = first.security or result.security
                continue
            by_key[key] = result
        kept.append(result)
    return kept


def session_lines(results: list[Result], meter_line: str | None) -> list[str]:
    lines = []
    for result in results:
        reporters = (
            f" (reporters {', '.join(result.reporters)})"
            if len(result.reporters) > 1
            else ""
        )
        lines.append(f"{result.finding_id}: {result.line}{reporters}")
        if result.kind == "question" and result.kind_reason:
            lines.append(f"{result.finding_id}: kind question: {result.kind_reason}")
        if result.security:
            lines.append(f"{result.finding_id}: security: true, to private-triage")
    if meter_line:
        lines.append(meter_line)
    counts = ", ".join(
        f"{sum(1 for r in results for _ in r.reporters if r.verdict == v)} {v}"
        for v in VERDICTS
    )
    findings = sum(len(r.reporters) for r in results)
    lines.append(f"gate: {findings} findings: {counts}")
    return lines


def gate_session(
    session: Path,
    runner: Runner,
    out: Path,
    *,
    docs_root: Path = DOCS,
    gated_sha: str | None = None,
    lint_candidates: bool = True,
    known_noise: list[dict[str, Any]] | None = None,
    after_reset: Callable[[int, dict[str, Any]], None] | None = None,
) -> Session:
    """Gate every finding of ``session``; write verdicts.json and the gated findings under ``out``."""
    out.mkdir(parents=True, exist_ok=True)
    results = []
    for path in _finding_files(session):
        try:
            results.append(
                gate_finding(
                    path,
                    session,
                    runner,
                    out,
                    docs_root,
                    lint_candidate=lint_candidates,
                    known_noise=known_noise,
                    after_reset=after_reset,
                )
            )
        except StackRefused as refused:
            return Session(
                [f"REFUSED TO START: {refused}"], results, refused=str(refused)
            )
    if charter_security(session) is True:
        for result in results:
            result.security = True
    kept = collapse(results)
    lines = session_lines(kept, _meter_line(session))
    _write(out, kept, gated_sha)
    return Session(lines, kept)


def _write(out: Path, results: list[Result], gated_sha: str | None) -> None:
    gated = out / "findings"
    gated.mkdir(parents=True, exist_ok=True)
    records = []
    for result in results:
        gate = {
            "verdict": result.verdict,
            "line": result.line,
            "red_line": result.red_line,
            "security": result.security,
            "route": "private-triage" if result.security else "triage",
            "kind": result.kind,
            "kind_reason": result.kind_reason,
            "gated_sha": gated_sha,
            "reporters": result.reporters,
        }
        records.append({"id": result.finding_id, **gate})
        if result.finding is not None:
            (gated / f"{result.finding_id}.json").write_text(
                json.dumps({**result.finding, "gate": gate}, indent=2) + "\n",
                encoding="utf-8",
            )
    (out / "verdicts.json").write_text(
        json.dumps({"findings": records}, indent=2) + "\n", encoding="utf-8"
    )


# ------------------------------------------------------------------ the stack


def playwright_command(config: Path = CONFIG) -> list[str]:
    """The one command a candidate runs under: retries pinned to 0 here and in the config."""
    node = shutil.which("node") or "node"
    return [
        node,
        str(PLAYWRIGHT_CLI),
        "test",
        "--config",
        str(config),
        "--retries=0",
        "--workers=1",
    ]


class StackRunner:
    """The real runner: stack.sh reset, one Playwright run, stack.sh health."""

    def __init__(
        self, log_dir: Path, stack: Path = STACK, config: Path = CONFIG
    ) -> None:
        self.log_dir = log_dir
        self.stack = stack
        self.config = config

    def _stack(self, command: str, log: Path) -> str | None:
        with log.open("a", encoding="utf-8") as handle:
            done = subprocess.run(
                ["bash", str(self.stack), command],
                stdout=handle,
                stderr=subprocess.PIPE,
                text=True,
                timeout=600,
                check=False,
            )
            handle.write(done.stderr)
        if done.returncode == 0:
            return None
        lines = [ln for ln in done.stderr.splitlines() if ln.strip()]
        last = lines[-1] if lines else f"stack.sh {command} exited {done.returncode}"
        return last.removeprefix("stack.sh: ")

    def reset(self, run_index: int) -> None:
        self.log_dir.mkdir(parents=True, exist_ok=True)
        why = self._stack("reset", self.log_dir / "stack-reset.log")
        if why:
            raise StackRefused(why)

    def run(self, stage: Path, run_dir: Path, run_index: int) -> Run:
        env = dict(
            os.environ,
            CANDIDATES_DIR=str(stage),
            CANDIDATE_REPORT=str(run_dir / "report.json"),
            PERSONAS_ORACLE_LOG=str(run_dir / "oracle-log.jsonl"),
        )
        try:
            with (run_dir / "playwright.log").open("w", encoding="utf-8") as handle:
                subprocess.run(
                    playwright_command(self.config),
                    cwd=FRONTEND,
                    env=env,
                    stdout=handle,
                    stderr=subprocess.STDOUT,
                    timeout=RUN_TIMEOUT_S,
                    check=False,
                )
        except subprocess.TimeoutExpired:
            pass
        report_path = run_dir / "report.json"
        report = None
        if report_path.exists():
            try:
                report = json.loads(report_path.read_text(encoding="utf-8"))
            except ValueError:
                report = None
        unhealthy = self._stack("health", run_dir / "stack-health.log")
        return Run(report, read_oracle_log(run_dir / "oracle-log.jsonl"), unhealthy)


def read_oracle_log(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    lines = []
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if raw.strip():
            try:
                entry = json.loads(raw)
            except ValueError:
                continue
            if isinstance(entry, dict):
                lines.append(entry)
    return lines


# ------------------------------------------------------------------ the command


def _arguments(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--session", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--docs-root", type=Path, default=DOCS)
    parser.add_argument(
        "--sha", default=None, help="the commit the gate runs at (40 hex)"
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    refused = stack_env.refusal(os.environ)
    if refused:
        sys.stderr.write(f"reproduce.py: refused: {refused}\n")
        return 2
    args = _arguments(sys.argv[1:] if argv is None else argv)
    if args.sha is not None and not re.fullmatch(r"[0-9a-f]{40}", args.sha):
        sys.stderr.write("reproduce.py: refused: --sha is not 40 hex\n")
        return 2
    session = gate_session(
        args.session,
        StackRunner(args.out),
        args.out,
        docs_root=args.docs_root,
        gated_sha=args.sha,
    )
    for line in session.lines:
        sys.stdout.write(line + "\n")
    return 2 if session.refused else 0


if __name__ == "__main__":
    sys.exit(main())
