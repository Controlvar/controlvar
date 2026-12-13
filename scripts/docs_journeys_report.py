# SPDX-FileCopyrightText: 2026 The Controlvar authors
# SPDX-License-Identifier: Apache-2.0
"""What the docs journeys' runs add up to: one rolling issue per failing guide,
one rolling alarm when the report cannot decide, and the launch walkthroughs a
run keeps.

Three commands read with ``gh`` only, and one reads the run directory:

``deployed``
    Run by ``docs-journeys.yml`` before the journeys: which commit the
    published documentation site was built from. The site is deployed from
    release tags (``docs.yml``), so it lags ``main``; the docs-site journey
    compares it with that commit's ``mkdocs.yml`` and ``docs/``, not with
    ``main``'s. It is the newest deployment to the ``github-pages`` environment,
    by ``created_at``, whose latest status is ``success``. A newer deployment
    does not mark the one before it ``inactive`` here (measured on 2026-10-06:
    the latest status of each of the last eight deployments was ``success``,
    none ``inactive``), so what picks the live one is its date; a newer one
    that failed or is still deploying is passed over. Writes ``sha`` and
    ``ref`` under ``--out``; fails when there is none.

``report``
    Run after the journeys. It reads this run's
``verdicts.json`` files (written by the runner, ``tests/acceptance/docs``: one
from each of the ``journeys``, ``demo`` and ``quiet`` jobs that walked a
journey, each a ``--verdicts`` file or a ``<dir>/*/verdicts.json`` under
``--verdicts-dir``; a journey in two of them is refused), the verdicts of the
scheduled runs before it on ``main``
(each run uploads its own as the artifacts ``ARTIFACTS`` name, read together the
same way) and the open ``docs-journey-failure``
issues, decides what to post for each guide, renders the text with
``qa_render`` and writes it under ``--out``: one directory per post under
``posts/`` holding ``action`` (``open``, ``comment`` or ``close``), ``issue``
(the number to comment on or close), ``title.txt`` (for ``open``) and
``body.md``. ``gh`` is only read here; posting is the workflow's, with
``--body-file``. The rules (``.github/qa-templates/README.md``):

* a guide that fails opens its issue on the ``OPEN_AFTER``-th scheduled run in
  a row in which it failed, when none is open; one red night can be the site
  or the network for a moment, two in a row are not, and at one run a night a
  third would add a day before anyone hears;
* while its issue is open, a failing guide comments only when its failing step
  differs from the step the issue or its latest comment names;
* the first run in which the guide passes (or is PARTIAL: nothing failed)
  comments its report header and closes the issue;
* a run with no verdicts (the journeys did not start, or its artifacts are
  gone), or one in which the guide did not run, counts as neither a failure
  nor a pass. A run whose verdicts artifact is listed but cannot be downloaded
  or read is refused (exit 1), never passed over: passing over a red night
  would start the count again, and the issue would not open.

The earlier runs are read only as far as a decision needs them: only for a
guide that failed in this run and has no open issue, newest first, up to the
first run in which it did not fail or the ``OPEN_AFTER - 1``-th in which it
did. The report prints the runs it read and the one it refused, by run id.

Every ``gh`` read is tried up to ``ATTEMPTS`` times, ``BACKOFF_S`` apart, and
no attempt starts once one command's reads have taken ``GH_BUDGET_S``, so the
step ends inside the report job's ``timeout-minutes`` and prints why instead of
being cancelled. Each attempt at a download gets a directory of its own. A
read that fails names what it was reading (an earlier run's id and artifact)
and a reason from a closed set (``failure_reason``), never ``gh``'s output.

Only a scheduled run on ``main`` posts. Any other run (a dispatch, a run on
another branch) decides the same way, as if it were the next scheduled run, and
prints what it would post: a dry run.

``alarm``
    Run by ``docs-journeys.yml``'s ``report-alarm`` job after the ``report``
    job, in every run not cancelled as a whole, with the report job's result
    and each journeys job's ``verdicts`` output as GitHub gives them. The run
    is healthy only when they are exactly ``success``, ``true`` and ``true``,
    and the quiet job's is ``true`` or ``none`` (it walked no journey and its
    checks passed); any other value, an empty one included, means the report
    did not decide for every guide (it failed, was cancelled, did not run, or
    a job wrote no verdicts). It keeps one rolling alarm issue (``ALARM``),
    labelled like the per-guide issues and found by its exact title and a bot author, never by
    the label alone: a run that is not healthy opens it, or comments its body
    on it while it is open; a healthy run closes it, without a comment. It
    writes its post under ``--out`` as ``report`` does, and only a scheduled
    run on ``main`` posts it: any other run prints what it would do.

``recordings``
    Run by ``docs-journeys.yml`` after the journeys, in every run that records
    (a scheduled run, any run on ``main`` or a release tag, and a dispatch with
    ``record_video``): the presence check that makes T138's "recordings R1-R8
    in that run's artifacts" mechanical. It reads
    ``tests/acceptance/docs/recordings.toml`` and the run directory's
    ``recordings/``, and fails unless every walkthrough R1-R8 has a table that
    is not ``pending``, and each such table's ``recordings/<name>.webm`` is
    there, not empty, a WebM of 1280x720 whose header gives a length above 0
    and at most its ``max_seconds``. A ``pending`` table's file must not be
    there (the change that records it removes the ``pending`` line), and
    every file under ``recordings/`` must be a table's. It prints each file's
    name, size and length, and the problems as annotations: names and numbers
    only.

Text is rendered only from ``docs-journey-issue.tmpl`` (the issue, and the
comment when the failing step changes; its body is the guide's
``docs-guide-fail.tmpl`` header) and ``docs-guide-pass.tmpl`` or
``docs-guide-partial.tmpl`` (the closing comment: the guide's header in the
run that recovered), and ``docs-journeys-alarm-issue.tmpl`` (the alarm, and
its comments). Printed text is guide paths, step numbers, run ids, artifact
names, counts, the reasons ``failure_reason`` names, job results from a closed
set and fixed sentences only.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import time
import tomllib
from pathlib import Path
from typing import (
    Any,
    Callable,
    Dict,
    Iterable,
    Iterator,
    List,
    Mapping,
    NamedTuple,
    Optional,
    Sequence,
    TypeVar,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))

import qa_render  # a sibling script, not a package

REPO_ROOT = Path(__file__).resolve().parents[1]
#: The launch walkthroughs: their names, guides, lengths (QA plan UX D11.4).
RECORDINGS_TOML = REPO_ROOT / "tests" / "acceptance" / "docs" / "recordings.toml"
#: The walkthroughs T138's checklist asks every counting run for.
WALKTHROUGHS = ("R1", "R2", "R3", "R4", "R5", "R6", "R7", "R8")
#: A walkthrough's frame: the runner's viewport (``execute.VIEWPORT``).
FRAME = (1280, 720)
WORKFLOW = "docs-journeys.yml"
BRANCH = "main"
LABEL = "docs-journey-failure"
ARTIFACT = "docs-journeys-verdicts"
#: Each job's verdicts artifact: the journeys job's, the demo job's, then the
#: quiet job's.
ARTIFACTS = (ARTIFACT, "docs-journeys-demo-verdicts", "docs-journeys-quiet-verdicts")
ISSUE = "docs-journey-issue.tmpl"
#: Scheduled runs in a row in which a guide failed that open its issue.
OPEN_AFTER = 2
#: How many scheduled runs back the report looks for the start of a streak.
HISTORY_LIMIT = 10
BOT_LOGINS = frozenset({"github-actions", "github-actions[bot]", "app/github-actions"})
FAIL, PASS, PARTIAL = "FAIL", "PASS", "PARTIAL"
WORDS = (FAIL, PASS, PARTIAL)
#: The closing comment's template, by the verdict of the run that recovered.
RECOVERED = {PASS: "docs-guide-pass.tmpl", PARTIAL: "docs-guide-partial.tmpl"}
#: The alarm: one issue when the report did not decide for every guide.
ALARM = "docs-journeys-alarm-issue.tmpl"
#: A healthy run, as the alarm job is given it: the report job's result, then
#: the journeys job's and the demo job's ``verdicts`` outputs; and the quiet
#: job's output, one of ``QUIET_HEALTHY`` (``none``: it walked no journey and
#: its checks passed). Nothing else is.
HEALTHY = ("success", "true", "true")
QUIET_HEALTHY = ("true", "none")
#: The results GitHub gives a job in ``needs``; any other value prints as "other".
RESULTS = ("success", "failure", "cancelled", "skipped")
#: Each ``gh`` read is tried this many times, the pauses between tries this
#: long (seconds). On 2026-10-23 one failed download ended the report.
ATTEMPTS = 3
BACKOFF_S = (5, 20)
#: One ``gh`` call's ceiling (seconds).
GH_TIMEOUT_S = 120
#: No attempt starts once one command's reads have taken this long (seconds),
#: so the reads end within GH_BUDGET_S + GH_TIMEOUT_S (7 min), inside the
#: report job's 10 minutes with its checkout and downloads before them.
GH_BUDGET_S = 300

Gh = Callable[[List[str]], str]
T = TypeVar("T")


class GhError(RuntimeError):
    """A ``gh`` call failed: the command and a reason (``failure_reason``),
    never its output."""

    def __init__(self, command: str, reason: str):
        super().__init__(f"gh {command} failed ({reason})")
        self.command = command
        self.reason = reason


class ReadError(RuntimeError):
    """A read that failed every attempt it had: what was being read, the last
    reason and the attempts made."""


class VerdictsError(ValueError):
    """A ``verdicts.json`` that is not what the runner writes."""


_HTTP_STATUS = re.compile(r"\bHTTP ([1-5][0-9][0-9])\b")


def failure_reason(stderr: str, code: int) -> str:
    """A failed call's class, from the first 2 KB of its stderr: ``HTTP <nnn>``,
    ``file exists``, ``no artifact matches`` or ``exit <code>``; never the
    text itself."""
    head = (stderr or "")[:2048]
    status = _HTTP_STATUS.search(head)
    if status:
        return f"HTTP {status.group(1)}"
    for phrase in ("file exists", "no artifact matches"):
        if phrase in head:
            return phrase
    return f"exit {int(code)}"


def run_gh(args: List[str]) -> str:
    """``gh <args>``, its stdout; GhError with a reason when it fails."""
    command = " ".join(args[:2])
    try:
        done = subprocess.run(
            ["gh", *args],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=GH_TIMEOUT_S,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise GhError(command, "timeout") from None
    except OSError:
        raise GhError(command, "gh did not start") from None
    if done.returncode != 0:
        raise GhError(command, failure_reason(done.stderr, done.returncode))
    return done.stdout


def gh_json(gh: Gh, args: List[str]) -> Any:
    try:
        return json.loads(gh(args) or "null")
    except ValueError:
        raise GhError(" ".join(args[:2]), "not JSON") from None


class Reads:
    """One command's ``gh`` reads: each retried, all inside one time budget.

    An attempt starts only while ``GH_BUDGET_S`` lasts, so however many reads
    a night needs they end within ``GH_BUDGET_S + GH_TIMEOUT_S``.
    """

    def __init__(self, gh: Gh):
        self.gh = gh
        self.deadline = time.monotonic() + GH_BUDGET_S

    def retried(self, what: str, attempt: Callable[[int], T]) -> T:
        """``attempt(1)``, ``attempt(2)``, ... until one returns; ReadError
        naming *what* when none does."""
        made, reason = 0, "no time left"
        for number in range(1, ATTEMPTS + 1):
            pause = BACKOFF_S[number - 2] if number > 1 else 0
            if time.monotonic() + pause >= self.deadline:
                break
            if pause:
                time.sleep(pause)
            made = number
            try:
                return attempt(number)
            except GhError as error:
                reason = error.reason
        ran_out = "" if made == ATTEMPTS else f"; the {GH_BUDGET_S} s for reads ran out"
        raise ReadError(f"{what} ({reason}; {made} of {ATTEMPTS} attempts{ran_out})")

    def json(self, args: List[str], what: str) -> Any:
        return self.retried(what, lambda _number: gh_json(self.gh, args))


# ---------------------------------------------------------------------------
# The published site's source
# ---------------------------------------------------------------------------
ENVIRONMENT = "github-pages"
_SHA = re.compile(r"[0-9a-f]{40}")
_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}")


class DeployedError(RuntimeError):
    """No deployment of the site can be named."""


def deployed(reads: Reads, repo: str) -> tuple:
    """(sha, ref) of the live deployment of the documentation site."""
    deployments = reads.json(
        ["api", f"repos/{repo}/deployments?environment={ENVIRONMENT}&per_page=30"],
        f"the {ENVIRONMENT} deployments could not be listed",
    )
    # Newest first by date, not by the order the API lists them in.
    newest_first = sorted(
        deployments or [],
        key=lambda deployment: str(deployment.get("created_at") or ""),
        reverse=True,
    )
    for deployment in newest_first:
        statuses = reads.json(
            ["api", f"repos/{repo}/deployments/{deployment['id']}/statuses?per_page=1"],
            f"the status of deployment {deployment['id']} could not be read",
        )
        if statuses and statuses[0].get("state") == "success":
            sha, ref = str(deployment.get("sha")), str(deployment.get("ref"))
            if not _SHA.fullmatch(sha) or not _REF.fullmatch(ref):
                raise DeployedError("the live deployment names no commit")
            return sha, ref
    raise DeployedError(f"no deployment to {ENVIRONMENT} is live")


def deployed_command(
    args: argparse.Namespace, env: Mapping[str, str], gh: Gh = run_gh
) -> int:
    sha, ref = deployed(Reads(gh), env["GITHUB_REPOSITORY"])
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "sha").write_text(sha + "\n", encoding="ascii")
    (args.out / "ref").write_text(ref + "\n", encoding="ascii")
    print(f"the published site was built from {ref} ({sha})")
    return 0


# ---------------------------------------------------------------------------
# Verdicts
# ---------------------------------------------------------------------------
class Verdict(NamedTuple):
    guide: str
    word: str
    step: int
    template: str
    values: Mapping[str, str]


def read_verdicts(path: Path) -> Dict[str, Verdict]:
    """Each journey's verdict in a run's ``verdicts.json``; VerdictsError if malformed."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise VerdictsError(f"{path.name}: {type(error).__name__}") from None
    journeys = data.get("journeys") if isinstance(data, dict) else None
    if not isinstance(journeys, dict):
        raise VerdictsError(f"{path.name}: no journeys")
    found: Dict[str, Verdict] = {}
    for journey, entry in journeys.items():
        if not isinstance(entry, dict) or entry.get("word") not in WORDS:
            raise VerdictsError(f"{path.name}: journey {journey!r} has no verdict")
        values = entry.get("values") or {}
        if not isinstance(values, dict):
            raise VerdictsError(f"{path.name}: journey {journey!r}: values")
        step = entry.get("step")
        found[str(journey)] = Verdict(
            str(entry.get("guide", "")),
            entry["word"],
            step if isinstance(step, int) else 0,
            str(entry.get("template", "")),
            {str(k): str(v) for k, v in values.items()},
        )
    return found


def merge_verdicts(parts: Sequence[Mapping[str, Verdict]]) -> Dict[str, Verdict]:
    """One run's verdicts from each job's file; VerdictsError for a journey in two."""
    merged: Dict[str, Verdict] = {}
    for part in parts:
        for journey, verdict in part.items():
            if journey in merged:
                raise VerdictsError(f"journey {journey!r} is in two verdicts files")
            merged[journey] = verdict
    return merged


def verdict_paths(files: Sequence[Path], directory: Optional[Path]) -> List[Path]:
    """The ``--verdicts`` files, then each ``<directory>/*/verdicts.json``."""
    found = list(files)
    if directory is not None:
        found += sorted(directory.glob("*/verdicts.json"))
    if not found:
        raise VerdictsError("no verdicts.json to read")
    return found


class Run(NamedTuple):
    run_id: int
    status: str
    conclusion: str


def scheduled_runs(reads: Reads, repo: str, limit: int = HISTORY_LIMIT) -> List[Run]:
    """The workflow's scheduled runs on main, newest first."""
    items = reads.json(
        [
            "run",
            "list",
            "--repo",
            repo,
            "--workflow",
            WORKFLOW,
            "--branch",
            BRANCH,
            "--event",
            "schedule",
            "--limit",
            str(limit),
            "--json",
            "databaseId,status,conclusion,createdAt",
        ],
        f"the scheduled runs of {WORKFLOW} on {BRANCH} could not be listed",
    )
    items = sorted(
        items or [], key=lambda item: item.get("createdAt", ""), reverse=True
    )
    return [
        Run(
            int(item["databaseId"]),
            item.get("status") or "",
            item.get("conclusion") or "",
        )
        for item in items
    ]


def download(reads: Reads, repo: str, run: Run, name: str, scratch: Path) -> Path:
    """The directory *run*'s artifact *name* was downloaded into.

    Each attempt gets a directory of its own: ``gh run download`` into one that
    already holds the artifact's files fails with "file exists".
    """

    def attempt(number: int) -> Path:
        target = scratch / str(run.run_id) / name / str(number)
        reads.gh(
            [
                "run",
                "download",
                str(run.run_id),
                "--repo",
                repo,
                "--name",
                name,
                "--dir",
                str(target),
            ]
        )
        return target

    return reads.retried(
        f"run {run.run_id}: artifact {name} could not be downloaded", attempt
    )


def run_verdicts(
    reads: Reads, repo: str, run: Run, scratch: Path
) -> Optional[Dict[str, Verdict]]:
    """A finished run's verdicts, every job's together, or None when it is
    unfinished or left none (no verdicts artifact listed, or only expired ones).

    A listed artifact that cannot be downloaded or read is refused
    (ReadError), never taken for "left none".
    """
    if run.status != "completed":
        return None
    listing = reads.json(
        ["api", f"repos/{repo}/actions/runs/{run.run_id}/artifacts?per_page=100"],
        f"run {run.run_id}: its artifacts could not be listed",
    )
    names = {
        artifact.get("name")
        for artifact in (listing or {}).get("artifacts", [])
        if not artifact.get("expired")
    }
    present = [name for name in ARTIFACTS if name in names]
    if not present:
        return None
    parts = []
    for name in present:
        target = download(reads, repo, run, name, scratch)
        try:
            parts.append(read_verdicts(target / "verdicts.json"))
        except VerdictsError as error:
            raise ReadError(f"run {run.run_id}: artifact {name}: {error}") from None
    try:
        return merge_verdicts(parts)
    except VerdictsError as error:
        raise ReadError(f"run {run.run_id}: {error}") from None


class History:
    """The scheduled runs on main before this one, newest first, each read the
    first time a guide's count reaches it, and read once.

    ``read`` and ``refused`` are the run ids, in the order they were reached.
    """

    def __init__(self, reads: Reads, repo: str, this_run: str, scratch: Path):
        self.reads = reads
        self.repo = repo
        self.this_run = this_run
        self.scratch = scratch
        self.runs: Optional[List[Run]] = None
        self.verdicts: Dict[int, Optional[Dict[str, Verdict]]] = {}
        self.read: List[int] = []
        self.refused: List[int] = []

    def __iter__(self) -> Iterator[Optional[Dict[str, Verdict]]]:
        if self.runs is None:
            self.runs = [
                run
                for run in scheduled_runs(self.reads, self.repo)
                if str(run.run_id) != self.this_run
            ]
        for run in self.runs:
            if run.run_id not in self.verdicts:
                try:
                    found = run_verdicts(self.reads, self.repo, run, self.scratch)
                except ReadError as error:
                    self.refused.append(run.run_id)
                    raise ReadError(
                        f"{error}. A scheduled run that cannot be read is not"
                        " passed over, so nothing is decided"
                    ) from None
                self.verdicts[run.run_id] = found
                self.read.append(run.run_id)
            yield self.verdicts[run.run_id]

    def line(self) -> str:
        read = ", ".join(str(run_id) for run_id in self.read)
        refused = ", ".join(str(run_id) for run_id in self.refused) or "none"
        return (
            f"scheduled runs read before it: {len(self.read)}"
            + (f" ({read})" if read else "")
            + f"; refused: {refused}"
        )


def failed_in_a_row(
    journey: str,
    history: Iterable[Optional[Mapping[str, Verdict]]],
    limit: Optional[int] = None,
) -> int:
    """Runs before this one, newest first, in which *journey* failed, back to
    the last one in which it did not; a run without it is passed over.

    With *limit*, the count stops there, and no run past the one that reached
    it is read.
    """
    count = 0
    if limit is not None and limit <= 0:
        return count
    for verdicts in history:
        if verdicts is None or journey not in verdicts:
            continue
        if verdicts[journey].word != FAIL:
            break
        count += 1
        if limit is not None and count >= limit:
            break
    return count


# ---------------------------------------------------------------------------
# Issues
# ---------------------------------------------------------------------------
class OpenIssue(NamedTuple):
    number: int
    guide: str
    step: Optional[int]  # the failing step the issue or its latest comment names


_TITLE = re.compile(r"^Docs journey \((?P<guide>[^()\s]+)\) is red$")
_STEP = re.compile(r": FAIL at step ([0-9]+)$", re.M)


def _login(item: Mapping[str, Any]) -> str:
    author = item.get("author") or {}
    return str(author.get("login") or "")


def _named_step(text: str) -> Optional[int]:
    first = text.lstrip().split("\n", 1)[0]
    match = _STEP.search(first)
    return int(match.group(1)) if match else None


def open_issues(reads: Reads, repo: str) -> Dict[str, OpenIssue]:
    """The open issues this workflow filed, by guide path (the newest per guide)."""
    issues = reads.json(
        [
            "issue",
            "list",
            "--repo",
            repo,
            "--state",
            "open",
            "--label",
            LABEL,
            "--limit",
            "100",
            "--json",
            "number,title,author",
        ],
        f"the open {LABEL} issues could not be listed",
    )
    found: Dict[str, OpenIssue] = {}
    for issue in sorted(issues or [], key=lambda item: int(item["number"])):
        match = _TITLE.match(str(issue.get("title") or ""))
        if not match or _login(issue) not in BOT_LOGINS:
            continue
        number = int(issue["number"])
        view = (
            reads.json(
                [
                    "issue",
                    "view",
                    str(number),
                    "--repo",
                    repo,
                    "--json",
                    "body,comments",
                ],
                f"issue #{number} could not be read",
            )
            or {}
        )
        step = _named_step(str(view.get("body") or ""))
        for comment in view.get("comments") or []:
            if _login(comment) in BOT_LOGINS:
                named = _named_step(str(comment.get("body") or ""))
                if named is not None:
                    step = named
        found[match.group("guide")] = OpenIssue(number, match.group("guide"), step)
    return found


# ---------------------------------------------------------------------------
# The decision
# ---------------------------------------------------------------------------
class Post(NamedTuple):
    action: str  # open | comment | close
    guide: str
    issue: Optional[int]
    title: Optional[str]
    body: Optional[str]  # None: closed without a comment (the alarm)


class Line(NamedTuple):
    """One guide's decision, as printed."""

    guide: str
    text: str


def decide(
    current: Mapping[str, Verdict],
    history: Iterable[Optional[Mapping[str, Verdict]]],
    issues: Mapping[str, OpenIssue],
) -> List[Post | Line]:
    """What to post for this run, guide by guide; ``Line`` for nothing.

    *history* is read only for a failing guide with no open issue, and only
    until its count is decided: a count below ``OPEN_AFTER`` is exact.
    """
    out: List[Post | Line] = []
    for journey in sorted(current):
        verdict = current[journey]
        issue = issues.get(verdict.guide)
        if verdict.word == FAIL:
            if verdict.template != "docs-guide-fail.tmpl":
                raise VerdictsError(f"{journey}: a FAIL without its header's values")
            rendered = qa_render.render(ISSUE, verdict.values)
            if issue is None:
                streak = failed_in_a_row(journey, history, OPEN_AFTER - 1) + 1
                if streak >= OPEN_AFTER:
                    out.append(
                        Post("open", verdict.guide, None, rendered.title, rendered.body)
                    )
                else:
                    out.append(
                        Line(
                            verdict.guide,
                            f"FAIL at step {verdict.step}; failed {streak} scheduled"
                            f" run(s) in a row; the issue opens at {OPEN_AFTER}",
                        )
                    )
            elif issue.step != verdict.step:
                out.append(
                    Post("comment", verdict.guide, issue.number, None, rendered.body)
                )
            else:
                out.append(
                    Line(
                        verdict.guide,
                        f"FAIL at step {verdict.step}, as issue #{issue.number} says",
                    )
                )
        elif issue is not None:
            template = RECOVERED[verdict.word]
            if verdict.template != template:
                raise VerdictsError(
                    f"{journey}: a {verdict.word} without its header's values"
                )
            body = qa_render.render(template, verdict.values).body
            out.append(Post("close", verdict.guide, issue.number, None, body))
        else:
            out.append(Line(verdict.guide, f"{verdict.word}; no open issue"))
    return out


def describe(item: Post | Line) -> str:
    if isinstance(item, Line):
        return f"{item.guide}: {item.text}"
    if item.action == "open":
        return f"{item.guide}: open its issue"
    if item.action == "comment":
        return f"{item.guide}: comment on issue #{item.issue}: the failing step changed"
    return (
        f"{item.guide}: comment its passing header on issue #{item.issue} and close it"
    )


def write_posts(items: Sequence[Post | Line], out: Path) -> int:
    posts = out / "posts"
    posts.mkdir(parents=True, exist_ok=True)
    count = 0
    for item in items:
        if not isinstance(item, Post):
            continue
        count += 1
        target = posts / f"{count:02d}"
        target.mkdir()
        (target / "action").write_text(item.action + "\n", encoding="ascii")
        if item.issue is not None:
            (target / "issue").write_text(f"{item.issue}\n", encoding="ascii")
        if item.title is not None:
            (target / "title.txt").write_text(item.title + "\n", encoding="ascii")
        if item.body is not None:
            (target / "body.md").write_text(item.body, encoding="ascii")
    return count


def report(args: argparse.Namespace, env: Mapping[str, str], gh: Gh = run_gh) -> int:
    repo = env["GITHUB_REPOSITORY"]
    this_run = env.get("GITHUB_RUN_ID", "")
    counted = args.event == "schedule" and args.ref == f"refs/heads/{BRANCH}"
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)
    (out / "posts").mkdir(exist_ok=True)
    files = args.verdicts if isinstance(args.verdicts, list) else [args.verdicts]
    paths = verdict_paths(
        [path for path in files if path is not None],
        getattr(args, "verdicts_dir", None),
    )
    current = merge_verdicts([read_verdicts(path) for path in paths])
    reads = Reads(gh)
    issues = open_issues(reads, repo)
    with tempfile.TemporaryDirectory() as scratch:
        history = History(reads, repo, this_run, Path(scratch))
        try:
            items = decide(current, history, issues)
        finally:
            print(history.line())
    posts = write_posts(items, out) if counted else 0
    if counted:
        print(f"a scheduled run on {BRANCH}: {posts} post(s)")
    else:
        print(
            f"dry run: a {args.event} run on {args.ref} posts nothing; a scheduled run"
            f" on {BRANCH} with these results would do this"
        )
    print(f"guides in this run: {len(current)}; open issues: {len(issues)}")
    for item in items:
        print(("would: " if not counted else "") + describe(item))
    return 0


# ---------------------------------------------------------------------------
# alarm: the report did not decide for every guide
# ---------------------------------------------------------------------------
def healthy(
    report_result: str, journeys_verdicts: str, demo_verdicts: str, quiet_verdicts: str
) -> bool:
    """True only for exactly ``HEALTHY`` and a quiet output in
    ``QUIET_HEALTHY``: the report job succeeded, the journeys and demo jobs
    wrote verdicts, and the quiet job wrote them or passed its checks. Any
    other value, an empty one included (a misspelt ``needs`` reference gives
    one), is not healthy."""
    return (
        report_result,
        journeys_verdicts,
        demo_verdicts,
    ) == HEALTHY and quiet_verdicts in QUIET_HEALTHY


def alarm_issue(reads: Reads, repo: str, title: str) -> Optional[int]:
    """The oldest open issue titled exactly *title* that this workflow filed,
    or None. The per-guide issues carry the same label, so the label alone
    never finds it."""
    issues = reads.json(
        [
            "issue",
            "list",
            "--repo",
            repo,
            "--state",
            "open",
            "--label",
            LABEL,
            "--limit",
            "100",
            "--json",
            "number,title,author",
        ],
        f"the open {LABEL} issues could not be listed",
    )
    numbers = [
        int(issue["number"])
        for issue in issues or []
        if str(issue.get("title") or "") == title and _login(issue) in BOT_LOGINS
    ]
    return min(numbers) if numbers else None


def utc_date() -> str:
    return _dt.datetime.now(_dt.timezone.utc).date().isoformat()


def alarm_values(env: Mapping[str, str]) -> Dict[str, str]:
    """The alarm's placeholders, from the run itself; ``qa_render`` checks each."""
    prefix = qa_render.run_link_prefix(env) or ""
    return {
        "date": utc_date(),
        "sha": env.get("GITHUB_SHA", ""),
        "run_link": prefix + env.get("GITHUB_RUN_ID", ""),
    }


def decide_alarm(
    is_healthy: bool, issue: Optional[int], rendered: Optional[qa_render.Rendered]
) -> Post | Line:
    """Open the alarm, comment on it, close it, or nothing."""
    if not is_healthy:
        if rendered is None:
            raise qa_render.RenderError("the alarm has no rendered text")
        if issue is None:
            return Post("open", "", None, rendered.title, rendered.body)
        return Post("comment", "", issue, None, rendered.body)
    if issue is not None:
        return Post("close", "", issue, None, None)
    return Line("", "healthy; no alarm issue is open")


def describe_alarm(item: Post | Line) -> str:
    if isinstance(item, Line):
        return item.text
    if item.action == "open":
        return "open the alarm issue"
    if item.action == "comment":
        return f"comment on the alarm issue #{item.issue}"
    return f"close the alarm issue #{item.issue}, without a comment"


def _shown(value: str) -> str:
    """A job result as printed: one of ``RESULTS``, "none" or "other"."""
    if value in RESULTS:
        return value
    return "none" if value == "" else "other"


def alarm_command(
    args: argparse.Namespace, env: Mapping[str, str], gh: Gh = run_gh
) -> int:
    repo = env["GITHUB_REPOSITORY"]
    counted = args.event == "schedule" and args.ref == f"refs/heads/{BRANCH}"
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)
    (out / "posts").mkdir(exist_ok=True)
    is_healthy = healthy(
        args.report_result,
        args.journeys_verdicts,
        args.demo_verdicts,
        args.quiet_verdicts,
    )
    quiet = {"true": "written", "none": "none, its checks passed"}
    print(
        f"the report job: {_shown(args.report_result)};"
        " the journeys job's verdicts:"
        f" {'written' if args.journeys_verdicts == 'true' else 'not written'};"
        " the demo job's verdicts:"
        f" {'written' if args.demo_verdicts == 'true' else 'not written'};"
        " the quiet job's verdicts:"
        f" {quiet.get(args.quiet_verdicts, 'not written')}"
    )
    print(
        "healthy: the report decided for every guide"
        if is_healthy
        else "not healthy: the report did not decide for every guide"
    )
    title = qa_render.render_title(ALARM, {})
    rendered = None if is_healthy else qa_render.render(ALARM, alarm_values(env))
    issue = alarm_issue(Reads(gh), repo, title)
    item = decide_alarm(is_healthy, issue, rendered)
    if counted:
        print(f"a scheduled run on {BRANCH}: {write_posts([item], out)} post(s)")
    else:
        print(
            f"dry run: a {args.event} run on {args.ref} posts nothing; a scheduled run"
            f" on {BRANCH} with these results would do this"
        )
    print(("would: " if not counted else "") + describe_alarm(item))
    return 0


# ---------------------------------------------------------------------------
# recordings: the presence check
# ---------------------------------------------------------------------------
class WebmError(ValueError):
    """The bytes are not a WebM file this check can read."""


_EBML = 0x1A45DFA3
_DOCTYPE = 0x4282
_SEGMENT = 0x18538067
_INFO = 0x1549A966
_TIMESTAMP_SCALE = 0x2AD7B1
_DURATION = 0x4489
_TRACKS = 0x1654AE6B
_TRACK_ENTRY = 0xAE
_VIDEO = 0xE0
_PIXEL_WIDTH = 0xB0
_PIXEL_HEIGHT = 0xBA
_CLUSTER = 0x1F43B675


def _vint(data: bytes, pos: int, marker: bool) -> tuple:
    """(value, length, unknown) of the EBML variable-length integer at *pos*.

    An element ID keeps its length marker (*marker*); a size drops it, and a
    size of all ones is "unknown" (the element runs to its parent's end).
    """
    if pos >= len(data):
        raise WebmError("the file is cut short")
    first = data[pos]
    if first == 0:
        raise WebmError("an EBML number longer than 8 bytes")
    length, mask = 1, 0x80
    while not first & mask:
        mask >>= 1
        length += 1
    if pos + length > len(data):
        raise WebmError("the file is cut short")
    value = first if marker else first & (mask - 1)
    for byte in data[pos + 1 : pos + length]:
        value = (value << 8) | byte
    unknown = not marker and value == (1 << (7 * length)) - 1
    return value, length, unknown


def _children(data: bytes, start: int, end: int):
    """Each (id, data start, data end) element between *start* and *end*."""
    pos = start
    while pos < end:
        element, length, _ = _vint(data, pos, True)
        pos += length
        size, length, unknown = _vint(data, pos, False)
        pos += length
        stop = end if unknown else pos + size
        if stop > len(data):
            raise WebmError("the file is cut short")
        yield element, pos, stop
        pos = stop


def _number(data: bytes, start: int, end: int) -> int:
    return int.from_bytes(data[start:end], "big")


def webm_facts(data: bytes) -> tuple:
    """(seconds, width, height) from a WebM file's header; WebmError if it has none.

    The length is the Segment Info's Duration times its timestamp scale (in
    nanoseconds, 1 ms when absent); the frame is the first video track's.
    """
    if not data.startswith(_EBML.to_bytes(4, "big")):
        raise WebmError("no EBML header")
    elements = _children(data, 0, len(data))
    first = next(elements, None)
    if first is None or first[0] != _EBML:
        raise WebmError("no EBML header")
    doc_type = b""
    for element, start, end in _children(data, first[1], first[2]):
        if element == _DOCTYPE:
            doc_type = data[start:end].rstrip(b"\0")
    if doc_type != b"webm":
        raise WebmError("not a WebM document")
    segment = next((e for e in elements if e[0] == _SEGMENT), None)
    if segment is None:
        raise WebmError("no segment")
    scale, duration, frame = 1_000_000, None, None
    for element, start, end in _children(data, segment[1], segment[2]):
        if element == _INFO:
            for child, c_start, c_end in _children(data, start, end):
                if child == _TIMESTAMP_SCALE:
                    scale = _number(data, c_start, c_end)
                elif child == _DURATION:
                    width = c_end - c_start
                    if width not in (4, 8):
                        raise WebmError("a duration that is not a float")
                    (duration,) = struct.unpack(
                        ">f" if width == 4 else ">d", data[c_start:c_end]
                    )
        elif element == _TRACKS and frame is None:
            for child, c_start, c_end in _children(data, start, end):
                if child != _TRACK_ENTRY or frame is not None:
                    continue
                for part, p_start, p_end in _children(data, c_start, c_end):
                    if part != _VIDEO:
                        continue
                    sizes = {
                        kind: _number(data, k_start, k_end)
                        for kind, k_start, k_end in _children(data, p_start, p_end)
                        if kind in (_PIXEL_WIDTH, _PIXEL_HEIGHT)
                    }
                    if len(sizes) == 2:
                        frame = (sizes[_PIXEL_WIDTH], sizes[_PIXEL_HEIGHT])
        elif element == _CLUSTER:
            break
        if duration is not None and frame is not None:
            break
    if duration is None:
        raise WebmError("no duration in its header")
    if frame is None:
        raise WebmError("no video track")
    return duration * scale / 1e9, frame[0], frame[1]


def recording_problems(
    registry: Mapping[str, Mapping[str, Any]], run_dir: Path
) -> tuple:
    """(lines to print, problems) for the run directory's walkthroughs."""
    lines: List[str] = []
    problems: List[str] = []
    for number in WALKTHROUGHS:
        tables = [e for e in registry.values() if e.get("walkthrough") == number]
        if not [table for table in tables if not table.get("pending")]:
            problems.append(
                f"walkthrough {number} has no recording in recordings.toml that is"
                " not pending"
            )
    folder = run_dir / "recordings"
    for name, entry in registry.items():
        path = folder / f"{name}.webm"
        if entry.get("pending"):
            if path.exists():
                problems.append(
                    f"{name} is recorded, but recordings.toml marks it pending;"
                    " remove its pending line"
                )
            else:
                lines.append(f"{name}: pending")
            continue
        if not path.is_file():
            problems.append(f"{name} is missing from recordings/")
            continue
        data = path.read_bytes()
        if not data:
            problems.append(f"{name} is empty")
            continue
        try:
            seconds, width, height = webm_facts(data)
        except WebmError as error:
            problems.append(
                f"{name} is not a WebM recording this check can read: {error}"
            )
            continue
        limit = entry.get("max_seconds")
        lines.append(
            f"{name}: {len(data)} bytes, {seconds:.1f} s of at most {limit} s,"
            f" {width}x{height}"
        )
        if (width, height) != FRAME:
            problems.append(f"{name} is {width}x{height}, not {FRAME[0]}x{FRAME[1]}")
        if not seconds > 0:
            problems.append(f"{name} has no length")
        elif not isinstance(limit, (int, float)) or seconds > limit:
            problems.append(f"{name} is {seconds:.1f} s, longer than {limit} s")
    if folder.is_dir():
        for path in sorted(folder.iterdir()):
            if path.suffix != ".webm" or path.stem not in registry:
                problems.append(
                    f"recordings/{path.name} is not a walkthrough of recordings.toml"
                )
    return lines, problems


def recordings_command(args: argparse.Namespace) -> int:
    try:
        registry = tomllib.loads(args.registry.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as error:
        print(f"::error title=Docs journeys recordings::{args.registry.name}: {error}")
        return 1
    lines, problems = recording_problems(registry, args.run_dir)
    for line in lines:
        print(line)
    required = sum(1 for entry in registry.values() if not entry.get("pending"))
    print(
        f"walkthroughs: {required} required, {len(registry) - required} pending,"
        f" {len(problems)} problem(s)"
    )
    for problem in problems:
        print(f"::error title=Docs journeys recordings::{problem}")
    return 1 if problems else 0


def main(
    argv: Optional[List[str]] = None,
    env: Optional[Mapping[str, str]] = None,
    gh: Optional[Gh] = None,
) -> int:
    env = os.environ if env is None else env
    gh = run_gh if gh is None else gh
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    commands = parser.add_subparsers(dest="command", required=True)
    rep = commands.add_parser("report")
    rep.add_argument("--verdicts", type=Path, action="append", default=[])
    rep.add_argument("--verdicts-dir", type=Path)
    rep.add_argument("--event", required=True)
    rep.add_argument("--ref", required=True)
    rep.add_argument("--out", required=True, type=Path)
    dep = commands.add_parser("deployed")
    dep.add_argument("--out", required=True, type=Path)
    ala = commands.add_parser("alarm")
    ala.add_argument("--report-result", required=True)
    ala.add_argument("--journeys-verdicts", required=True)
    ala.add_argument("--demo-verdicts", required=True)
    ala.add_argument("--quiet-verdicts", required=True)
    ala.add_argument("--event", required=True)
    ala.add_argument("--ref", required=True)
    ala.add_argument("--out", required=True, type=Path)
    rec = commands.add_parser("recordings")
    rec.add_argument("--run-dir", required=True, type=Path)
    rec.add_argument("--registry", type=Path, default=RECORDINGS_TOML)
    args = parser.parse_args(argv)
    if args.command == "recordings":
        return recordings_command(args)
    try:
        if args.command == "deployed":
            return deployed_command(args, env, gh)
        if args.command == "alarm":
            return alarm_command(args, env, gh)
        return report(args, env, gh)
    except (
        GhError,
        ReadError,
        DeployedError,
        VerdictsError,
        qa_render.RenderError,
    ) as error:
        print(f"::error title=Docs journeys::{error}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
