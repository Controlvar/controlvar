#!/usr/bin/env python3
"""fuzz-gate: a pull request that changes the API fuzzer needs a green fuzz run.

``.github/workflows/fuzz-gate.yml`` runs ``check`` for every pull request into
``main``, under the check name ``Fuzz Gate``. A pull request that changes
nothing the API fuzzing run (``fuzz.yml``) depends on passes at once. One that
does passes only when the latest ``fuzz.yml`` run on its exact head commit, at
the lists' seed, is green on all three passes. Nothing else is green: no run,
a run still in progress, a red run, a green run on an older commit or at
another seed, a run whose pass skipped its suite, and any error.

WHAT QUALIFIES (``qualifies``)

The file list is the three-dot diff of the pull request's base and head,
taken with ``--no-renames`` so that a file moved out of ``tests/fuzz/`` still
shows its old path. A pull request qualifies when that diff touches:

* anything under ``tests/fuzz/``;
* ``scripts/fuzz_check.py``, ``scripts/fuzz_local.sh`` or
  ``scripts/check_fuzz_install.sh``;
* ``.github/workflows/fuzz.yml`` or ``.github/workflows/_platform.yml``,
  unless every change to the file is a paired pin bump.

Whole files, not a region of one: a reader that looks for the fuzz command
and finds nothing would pass silently.

A PAIRED PIN BUMP is a hunk whose removed and added lines are all
``uses: owner/repo[/path]@ref`` lines, the same number of each, where the
i-th removed line and the i-th added line name the same action behind the
same indentation and differ only in the ref and the trailing comment. An
added-only or removed-only ``uses:`` line, another owner, repository or
sub-path, two lines swapped, a local ``uses: ./...``, a line over 300
characters, or any other changed line in the file qualifies it. A pin line
holds printable ASCII and tab only, its comment included; any other
character on a removed or added line makes the file qualify.

WHICH RUN DECIDES (``verdict``)

Candidates are the runs of ``.github/workflows/fuzz.yml`` (the file, not a
workflow's name) whose ``head_sha`` is the head exactly, whose event is
``workflow_dispatch`` or ``schedule``, and whose title is exactly
``API fuzzing, seed <LISTS_SEED>`` (``fuzz.yml``'s ``run-name``; the seed is
``scripts/fuzz_check.py``'s). Any other run neither passes nor blocks.

The latest execution decides: the candidate with the greatest
``run_started_at``, then id, at its latest attempt. ``created_at`` does not
move when a run is re-run, so it is not used. A green later attempt counts
like a later run; the pass line prints the attempt and names every red
candidate on the same head.

It passes only when that run is completed with conclusion success, has
exactly five jobs (``jobs?filter=latest``: the seed job, the three passes and
the issue job), each of them success, on this head and of the run's own
attempt, and each pass job has exactly one ``Run suite`` step with conclusion
success.

STOPS (fail closed, exit 2): an input that is missing or malformed, an empty
diff, a diff git cannot produce or this file cannot read (a name git had to
quote, rename detection), an API error, a redirect, an unreadable response or
one of an unexpected shape.

READING

``git diff`` in the working directory, then, only when the diff qualifies,
the API with the workflow's read-only token: the runs of ``fuzz.yml`` on the
head (every page), the deciding run's jobs, and, to word a refusal, the first
page of ``fuzz.yml`` runs on the branch. That last read never changes the
verdict. A diff that does not qualify makes no API call.

OUTPUT

Plain text. Everything printed sits between ``::stop-commands::<token>`` and
``::<token>::`` with a fresh random token, so the runner reads none of it as a
workflow command; file names and run titles are JSON strings. The same text
goes to the job summary when ``GITHUB_STEP_SUMMARY`` is set.

Exit status: 0 passed (or not a fuzz change), 1 refused, 2 stopped.

INPUTS (environment only; the workflow passes them through ``env:``)

  GH_TOKEN       the workflow's token
  REPOSITORY     owner/name of the base repository
  BASE_SHA       ``github.event.pull_request.base.sha``
  PR_SHA         ``github.event.pull_request.head.sha`` (never ``github.sha``,
                 the merge commit, which no fuzz run is ever on)
  PR_BRANCH      the head branch, for the command a refusal prints
  PR_REPOSITORY  owner/name of the head repository (empty when deleted);
                 anything but REPOSITORY is a fork

THE RE-RUN (``rerun``)

``.github/workflows/fuzz-gate-rerun.yml`` runs ``rerun``, as it is on
``main``, when a workflow named ``API fuzzing`` completes, so that the check
reads a fuzz run's result without anyone re-running it by hand. That trigger
matches a workflow by its name, which any branch can give a workflow of its
own, so ``rerun`` acts only on a run it can tie to ``fuzz.yml``:

* the finished run's ``path`` is ``.github/workflows/fuzz.yml``, its event is
  ``workflow_dispatch`` or ``schedule``, and both its ``repository`` and its
  ``head_repository`` are this repository. A run that is not ``fuzz.yml``'s,
  or not from a dispatch or the schedule, is left alone (exit 0, no API
  call); one of those from another repository stops (exit 2);
* its commit is exactly 40 hexadecimal characters, or ``rerun`` stops;
* the run to re-run is found by workflow file (``fuzz-gate.yml``) and event
  (``pull_request``) on that commit, never by name. None (every night's run
  on ``main``): exit 0. Otherwise the latest one, by ``run_started_at`` then
  id, is re-run whatever it concluded, so a red fuzz run after a green check
  turns the check red too. One that is still running is left to finish.

Its inputs, from the environment: GH_TOKEN, REPOSITORY, and the finished
run's RUN_PATH, RUN_EVENT, RUN_REPOSITORY, RUN_SOURCE_REPOSITORY (its
``head_repository``) and RUN_SHA. It asks for one re-run
(``POST .../actions/runs/<id>/rerun``) and writes nothing else.

Standard library only: the workflows install nothing.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import secrets
import shlex
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fuzz_check import LISTS_SEED

API = "https://api.github.com"
PER_PAGE = 100
#: Pages of runs read for one commit before the reading stops.
MAX_PAGES = 10

# --------------------------------------------------------------------------
# What qualifies
# --------------------------------------------------------------------------

#: Everything under this directory.
FUZZ_TREE = "tests/fuzz/"
#: Exactly these files.
FUZZ_SCRIPTS = (
    "scripts/fuzz_check.py",
    "scripts/fuzz_local.sh",
    "scripts/check_fuzz_install.sh",
)
#: These files, unless every change to the file is a paired pin bump.
FUZZ_WORKFLOWS = (
    ".github/workflows/fuzz.yml",
    ".github/workflows/_platform.yml",
)

#: The diff, as the gate takes it. --no-renames: a file moved out of
#: tests/fuzz/ keeps its old path in the list. The prefixes are given so that
#: a git configuration cannot change the headers this file reads.
DIFF_COMMAND = (
    "git",
    "-c",
    "core.quotepath=off",
    "diff",
    "--no-renames",
    "--no-ext-diff",
    "--no-textconv",
    "--no-color",
    "--src-prefix=a/",
    "--dst-prefix=b/",
    "-U0",
)

#: A line longer than this is never read as a pin.
MAX_PIN_LINE = 300
#: Every part of a pin line, its comment included, holds printable ASCII and
#: tab only; a line with any other character does not match.
_PIN = re.compile(
    r"(?P<lead>[ \t]*(?:-[ \t]+)?uses:[ \t]+)"
    r"(?P<action>[A-Za-z0-9][A-Za-z0-9_-]*/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*)"
    r"@[A-Za-z0-9_./-]+"
    r"(?:[ \t]+#[\x20-\x7e\t]*)?"
)

_FILE_HEADER = "diff --git "
_HUNK_HEADER = re.compile(r"@@ -[0-9]+(?:,[0-9]+)? \+[0-9]+(?:,[0-9]+)? @@")
#: The lines git writes between a file's header and its first hunk.
_EXTENDED = (
    "index ",
    "old mode ",
    "new mode ",
    "new file mode ",
    "deleted file mode ",
    "--- ",
    "+++ ",
    "Binary files ",
)


class Stop(Exception):
    """The check cannot decide, and says why. `value`, when given, came from
    the pull request or the API and is printed as a JSON string."""

    def __init__(self, reason: str, value: Optional[str] = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.value = value


@dataclass
class Hunk:
    removed: List[str] = field(default_factory=list)
    added: List[str] = field(default_factory=list)
    #: A line that is neither (git's "\\ No newline at end of file").
    other: bool = False


@dataclass
class FileChange:
    path: str
    hunks: List[Hunk] = field(default_factory=list)


def _header_path(line: str) -> str:
    """The one path of a `diff --git a/<path> b/<path>` line. With renames
    off the two sides are the same name; a name git had to quote, or two
    sides that differ, stops the check."""
    rest = line[len(_FILE_HEADER) :]
    half, odd = divmod(len(rest) - 1, 2)
    old, new = rest[:half], rest[half + 1 :]
    if (
        odd
        or half < 3
        or rest[half] != " "
        or not old.startswith("a/")
        or not new.startswith("b/")
        or old[2:] != new[2:]
    ):
        raise Stop("a file header of the diff cannot be read", line[:400])
    return old[2:]


def changed_files(diff_text: str) -> Dict[str, FileChange]:
    """Every file of a `git diff --no-renames` text, with its hunks. Anything
    this cannot read stops the check; so does a diff of no files."""
    if diff_text.endswith("\n"):
        diff_text = diff_text[:-1]
    files: Dict[str, FileChange] = {}
    current: Optional[FileChange] = None
    hunk: Optional[Hunk] = None
    for line in diff_text.split("\n") if diff_text else []:
        if line.startswith(_FILE_HEADER):
            path = _header_path(line)
            if path in files:
                raise Stop("the diff names a file twice", path)
            current = files[path] = FileChange(path)
            hunk = None
        elif current is None:
            raise Stop("the diff does not begin with a file header", line[:400])
        elif line.startswith("@@"):
            if not _HUNK_HEADER.match(line):
                raise Stop("a hunk header of the diff cannot be read", line[:400])
            hunk = Hunk()
            current.hunks.append(hunk)
        elif hunk is None:
            if not line.startswith(_EXTENDED):
                raise Stop("a header line of the diff cannot be read", line[:400])
        elif line.startswith("-"):
            hunk.removed.append(line[1:])
        elif line.startswith("+"):
            hunk.added.append(line[1:])
        elif line.startswith("\\"):
            hunk.other = True
        elif not line.startswith(" "):
            raise Stop("a line of the diff cannot be read", line[:400])
    if not files:
        raise Stop("the diff of the base and the head is empty")
    return files


def _pin(line: str) -> Optional[Tuple[str, str]]:
    """(indentation and key, action) of a `uses: owner/repo[/path]@ref` line;
    None for any other line, and for a line that holds a character other
    than printable ASCII and tab."""
    if len(line) > MAX_PIN_LINE:
        return None
    match = _PIN.fullmatch(line.rstrip(" \t"))
    return (match["lead"], match["action"]) if match else None


def paired_pin_bump(hunk: Hunk) -> bool:
    if hunk.other or not hunk.removed or len(hunk.removed) != len(hunk.added):
        return False
    for old, new in zip(hunk.removed, hunk.added):
        before, after = _pin(old), _pin(new)
        if before is None or after is None or before != after:
            return False
    return True


def only_pin_bumps(change: FileChange) -> bool:
    """A change with no hunk (a mode change, say) is not a pin bump."""
    return bool(change.hunks) and all(paired_pin_bump(hunk) for hunk in change.hunks)


def qualifying(files: Dict[str, FileChange]) -> List[str]:
    found = []
    for path in sorted(files):
        if path.startswith(FUZZ_TREE) or path == FUZZ_TREE.rstrip("/"):
            found.append(path)
        elif path in FUZZ_SCRIPTS:
            found.append(path)
        elif path in FUZZ_WORKFLOWS and not only_pin_bumps(files[path]):
            found.append(path)
    return found


def qualifies(diff_text: str) -> List[str]:
    """The files of the diff that make the pull request need a fuzz run, in
    order. Empty: not a fuzz change. Pure: no git, no network."""
    return qualifying(changed_files(diff_text))


# --------------------------------------------------------------------------
# Which run decides
# --------------------------------------------------------------------------

FUZZ_WORKFLOW = ".github/workflows/fuzz.yml"
EVENTS = ("workflow_dispatch", "schedule")
#: fuzz.yml's run-name at the lists' seed.
TITLE = f"API fuzzing, seed {LISTS_SEED}"
#: The start of that run-name at any seed.
TITLE_AT_A_SEED = "API fuzzing, seed "
#: The title of a run whose fuzz.yml has no run-name: the workflow's name.
TITLE_BEFORE_THE_GATE = "API fuzzing"

PASSES = ("superuser", "viewer", "sdk")
PASS_JOBS = {f"{name} / fuzz (full)": name for name in PASSES}
JOB_NAMES = tuple(sorted(["seed", "API fuzzing issue", *PASS_JOBS]))
SUITE_STEP = "Run suite"

_SHA = re.compile(r"[0-9a-f]{40}")
_REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_BRANCH = re.compile(r"[\x21-\x7e]{1,255}")


@dataclass(frozen=True)
class Run:
    id: int
    path: str
    head_sha: str
    event: str
    title: str
    status: str
    conclusion: Optional[str]
    started: str
    attempt: int


def _typed(mapping: Any, key: str, kind: type, what: str) -> Any:
    value = mapping.get(key) if isinstance(mapping, dict) else None
    if type(value) is not kind:
        raise Stop(f"API response of an unexpected shape ({what}: {key})")
    return value


def read_run(raw: Any) -> Run:
    conclusion = raw.get("conclusion") if isinstance(raw, dict) else None
    if conclusion is not None and not isinstance(conclusion, str):
        raise Stop("API response of an unexpected shape (run: conclusion)")
    started = _typed(raw, "run_started_at", str, "run")
    head_sha = _typed(raw, "head_sha", str, "run")
    if not _TIME.fullmatch(started) or not _SHA.fullmatch(head_sha):
        raise Stop("API response of an unexpected shape (run: time or commit)")
    return Run(
        id=_typed(raw, "id", int, "run"),
        path=_typed(raw, "path", str, "run"),
        head_sha=head_sha,
        event=_typed(raw, "event", str, "run"),
        title=_typed(raw, "display_title", str, "run"),
        status=_typed(raw, "status", str, "run"),
        conclusion=conclusion,
        started=started,
        attempt=_typed(raw, "run_attempt", int, "run"),
    )


def _on_head(runs: List[Run], head: str) -> List[Run]:
    return [
        run
        for run in runs
        if run.head_sha == head and run.path == FUZZ_WORKFLOW and run.event in EVENTS
    ]


def candidates(runs: List[Run], head: str) -> List[Run]:
    """The runs that may decide, latest execution first."""
    found = [run for run in _on_head(runs, head) if run.title == TITLE]
    return sorted(found, key=lambda run: (run.started, run.id), reverse=True)


def suite_problems(run: Run, jobs: Any, head: str) -> List[str]:
    """Every way the deciding run's jobs (`jobs?filter=latest`) are not: five
    jobs, each success on this head and of the run's own attempt, each pass
    with its suite run green."""
    listed = _typed(jobs, "jobs", list, "jobs")
    if _typed(jobs, "total_count", int, "jobs") != len(listed):
        raise Stop("API response of an unexpected shape (jobs: count)")
    names = sorted(_typed(job, "name", str, "job") for job in listed)
    if len(listed) != len(JOB_NAMES):
        return [f"it has {len(listed)} jobs, not {len(JOB_NAMES)}"]
    if tuple(names) != JOB_NAMES:
        return ["its jobs are not the seed job, the three passes and the issue job"]
    problems = []
    for job in sorted(listed, key=lambda job: job["name"]):
        name = PASS_JOBS.get(job["name"], job["name"])
        if job.get("run_id") != run.id or job.get("head_sha") != head:
            problems.append(f"{name}: a job of another run or commit")
            continue
        if job.get("run_attempt") != run.attempt:
            problems.append(f"{name}: a job of another attempt")
            continue
        if job.get("status") != "completed":
            problems.append(f"{name}: not finished")
            continue
        if job.get("conclusion") != "success":
            problems.append(f"{name}: {_word(job.get('conclusion'))}")
            continue
        if job["name"] not in PASS_JOBS:
            continue
        steps = job.get("steps")
        suite = [
            step
            for step in (steps if isinstance(steps, list) else [])
            if isinstance(step, dict) and step.get("name") == SUITE_STEP
        ]
        if len(suite) != 1:
            problems.append(f"{name}: {len(suite)} {SUITE_STEP!r} steps, not 1")
        elif suite[0].get("conclusion") != "success":
            problems.append(
                f"{name}: its {SUITE_STEP!r} step is {_word(suite[0].get('conclusion'))}"
            )
    return problems


def _word(value: Any) -> str:
    """A status or conclusion from the API, as one safe word."""
    text = str(value) if isinstance(value, str) else "unknown"
    return text if re.fullmatch(r"[a-z_]{1,40}", text) else "unknown"


def pass_results(jobs: Any) -> str:
    """`superuser: green, viewer: FAILED, sdk: green` for a refusal."""
    listed = jobs.get("jobs") if isinstance(jobs, dict) else None
    by_name: Dict[str, List[Any]] = {}
    for job in listed if isinstance(listed, list) else []:
        if isinstance(job, dict) and job.get("name") in PASS_JOBS:
            by_name.setdefault(PASS_JOBS[job["name"]], []).append(job)
    parts = []
    for name in PASSES:
        found = by_name.get(name, [])
        if len(found) != 1:
            parts.append(f"{name}: not found")
        elif found[0].get("conclusion") == "success":
            parts.append(f"{name}: green")
        elif found[0].get("conclusion") == "failure":
            parts.append(f"{name}: FAILED")
        else:
            parts.append(f"{name}: {_word(found[0].get('conclusion'))}")
    return ", ".join(parts)


# --------------------------------------------------------------------------
# The texts
# --------------------------------------------------------------------------

NOT_NEEDED = (
    "Fuzz Gate: passed, not a fuzz change. None of the {count} files this pull "
    "request changes is one the API fuzzing run depends on."
)
PASSED = (
    "Fuzz Gate: passed. run {run}, head {head}, attempt {attempt}, seed {seed}: "
    "superuser, viewer and sdk each ran their suite green; {red}."
)
NO_RED = "no red run at this seed on the same head"
RED_TOO = "red at this seed on the same head: {runs}"
REFUSED_HEAD = (
    "Fuzz Gate: refused. This pull request changes what the API fuzzing run "
    "sends or expects:"
)
HEAD_LINE = "Head: {short} ({head})."
NONE = "No fuzz.yml run at seed {seed} exists on head {short}."
IN_PROGRESS = (
    "Run {run} on head {short} is not finished ({status}): {url}\n"
    "The viewer pass takes about 71 minutes."
)
RED = "Run {run} on head {short} is red ({conclusion}): {url}\n{passes}."
INCOMPLETE = (
    "Run {run} on head {short} concluded success, but not every pass ran its "
    "suite: {url}\n{problems}."
)
OLDER_HEAD = (
    "The latest green run on this branch, {run} ({url}), is on {old}; this "
    "pull request's head is {short}. A push after a green run needs a new run."
)
OTHER_SEED = (
    "Run {run} on head {short} ({url}) is at another seed; the gate needs "
    "{seed}, the seed the known-5xx and unreached lists were built from. Its "
    "title:"
)
OTHER_SEED_NEXT = "Dispatch again with the fuzz_seed input left empty."
BEFORE_THE_GATE = (
    "Run {run} on head {short} ({url}) is titled only 'API fuzzing': this "
    "branch's fuzz.yml predates the gate, so the run does not say which seed "
    "it used. Merge main into the branch, then dispatch again."
)
DISPATCH = (
    "A maintainer dispatches the run on the head commit:\n"
    "  gh workflow run fuzz.yml --ref {branch}\n"
    "It takes about 75 minutes. {after}"
)
#: What happens once the dispatched run is green.
AFTER_THE_RUN = "This check re-runs itself when the run finishes."
FIX_FIRST = "Fix what the run found and push; the new head needs a run of its own."
FORK = (
    "This pull request comes from a fork, which cannot start this run. A "
    "maintainer dispatches it on your head commit; you need do nothing.\n"
    "Maintainers: CONTRIBUTING.md, 'Changing the API fuzzer'. {after}"
)
STOPPED = "Fuzz Gate: stopped, nothing was decided: {reason}."
BRANCH_PLACEHOLDER = "<branch>"


@dataclass(frozen=True)
class Event:
    repository: str
    base: str
    head: str
    #: The head branch; empty when it cannot be printed in a command.
    branch: str
    fork: bool


@dataclass
class Result:
    #: "not-needed", "passed", "refused" or "stopped".
    outcome: str
    lines: List[str]


EXIT = {"not-needed": 0, "passed": 0, "refused": 1, "stopped": 2}


def _quoted(value: str) -> str:
    return json.dumps(value, ensure_ascii=True)


def _url(event: Event, run: Run) -> str:
    return f"https://github.com/{event.repository}/actions/runs/{run.id}"


def _next_step(event: Event) -> str:
    if event.fork:
        return FORK.format(after=AFTER_THE_RUN)
    branch = shlex.quote(event.branch) if event.branch else BRANCH_PLACEHOLDER
    return DISPATCH.format(branch=branch, after=AFTER_THE_RUN)


def _refusal(event: Event, paths: List[str], what: List[str]) -> Result:
    lines = [REFUSED_HEAD]
    lines += [f"  {_quoted(path)}" for path in paths]
    lines.append(HEAD_LINE.format(short=event.head[:7], head=event.head))
    return Result("refused", lines + what)


def _without_candidate(
    event: Event, runs: List[Run], branch_runs: Optional[List[Run]]
) -> List[str]:
    """Why there is no candidate on the head, as exactly as the runs say."""
    short = event.head[:7]
    seed = LISTS_SEED
    latest_first = sorted(
        _on_head(runs, event.head), key=lambda r: (r.started, r.id), reverse=True
    )
    for run in latest_first:
        if run.title == TITLE_BEFORE_THE_GATE:
            return [
                BEFORE_THE_GATE.format(run=run.id, short=short, url=_url(event, run)),
                _next_step(event),
            ]
    for run in latest_first:
        if run.title.startswith(TITLE_AT_A_SEED):
            return [
                OTHER_SEED.format(
                    run=run.id, short=short, url=_url(event, run), seed=seed
                ),
                f"  {_quoted(run.title[:200])}",
                OTHER_SEED_NEXT,
                _next_step(event),
            ]
    green_elsewhere = [
        run
        for run in branch_runs or []
        if run.path == FUZZ_WORKFLOW
        and run.event in EVENTS
        and run.title == TITLE
        and run.head_sha != event.head
        and run.status == "completed"
        and run.conclusion == "success"
    ]
    if green_elsewhere:
        run = max(green_elsewhere, key=lambda r: (r.started, r.id))
        return [
            OLDER_HEAD.format(
                run=run.id, old=run.head_sha[:7], short=short, url=_url(event, run)
            ),
            _next_step(event),
        ]
    return [NONE.format(seed=seed, short=short), _next_step(event)]


def verdict(
    event: Event,
    paths: List[str],
    runs: List[Run],
    jobs: Any = None,
    branch_runs: Optional[List[Run]] = None,
) -> Result:
    """The decision for a qualifying pull request. Pure: `runs` are the runs
    of fuzz.yml on the head, `jobs` the deciding run's jobs (None when they
    were not read), `branch_runs` only words a refusal."""
    short = event.head[:7]
    found = candidates(runs, event.head)
    if not found:
        return _refusal(event, paths, _without_candidate(event, runs, branch_runs))
    run = found[0]
    url = _url(event, run)
    if run.status != "completed":
        text = IN_PROGRESS.format(
            run=run.id, short=short, status=_word(run.status), url=url
        )
        return _refusal(event, paths, [text, _next_step(event)])
    if run.conclusion != "success":
        text = RED.format(
            run=run.id,
            short=short,
            conclusion=_word(run.conclusion),
            url=url,
            passes=pass_results(jobs),
        )
        return _refusal(event, paths, [text, FIX_FIRST, _next_step(event)])
    if jobs is None:
        raise Stop("the deciding run's jobs were not read")
    problems = suite_problems(run, jobs, event.head)
    if problems:
        text = INCOMPLETE.format(
            run=run.id, short=short, url=url, problems="; ".join(problems)
        )
        return _refusal(event, paths, [text, _next_step(event)])
    red = [
        f"run {other.id} (attempt {other.attempt}, {_word(other.conclusion)})"
        for other in found[1:]
        if other.status == "completed" and other.conclusion != "success"
    ]
    line = PASSED.format(
        run=run.id,
        head=event.head,
        attempt=run.attempt,
        seed=LISTS_SEED,
        red=RED_TOO.format(runs=", ".join(red)) if red else NO_RED,
    )
    return Result("passed", [line, url])


# --------------------------------------------------------------------------
# Reading: git, and the API (read-only)
# --------------------------------------------------------------------------

Get = Callable[[str], Any]
Diff = Callable[[str, str], str]


def event_from_env(env: Dict[str, str]) -> Event:
    repository = env.get("REPOSITORY", "")
    if not _REPOSITORY.fullmatch(repository):
        raise Stop("input REPOSITORY missing or malformed")
    shas = {}
    for name in ("BASE_SHA", "PR_SHA"):
        shas[name] = env.get(name, "")
        if not _SHA.fullmatch(shas[name]):
            raise Stop(f"input {name} missing or malformed")
    branch = env.get("PR_BRANCH", "")
    return Event(
        repository=repository,
        base=shas["BASE_SHA"],
        head=shas["PR_SHA"],
        branch=branch if _BRANCH.fullmatch(branch) else "",
        fork=env.get("PR_REPOSITORY", "").lower() != repository.lower(),
    )


def git_diff(base: str, head: str) -> str:
    """The three-dot diff of two commits, in the working directory."""
    command = [*DIFF_COMMAND, f"{base}...{head}", "--"]
    try:
        done = subprocess.run(command, capture_output=True, timeout=300)
    except (OSError, subprocess.SubprocessError):
        raise Stop("git could not be run") from None
    if done.returncode != 0:
        raise Stop(
            "git could not compare the base and the head (a shallow checkout, "
            "or no merge base)"
        )
    return done.stdout.decode("utf-8", "surrogateescape")


def _runs_page(
    get: Get, repository: str, query: str, page: int, workflow: str = "fuzz.yml"
) -> Tuple[int, List[Run]]:
    listing = get(
        f"/repos/{repository}/actions/workflows/{workflow}/runs"
        f"?{query}&per_page={PER_PAGE}&page={page}"
    )
    total = _typed(listing, "total_count", int, "runs")
    raw = _typed(listing, "workflow_runs", list, "runs")
    return total, [read_run(run) for run in raw]


def runs_on_head(
    get: Get, repository: str, head: str, workflow: str = "fuzz.yml"
) -> List[Run]:
    """Every run of the workflow file on the commit: all pages, and as many
    runs as the API says there are, each once."""
    runs: List[Run] = []
    for page in range(1, MAX_PAGES + 1):
        total, found = _runs_page(get, repository, f"head_sha={head}", page, workflow)
        runs += found
        if len(runs) >= total or not found:
            if len(runs) != total or len({run.id for run in runs}) != total:
                raise Stop("the list of runs on the head is not complete")
            return runs
    raise Stop("the list of runs on the head has too many pages")


def runs_on_branch(get: Get, repository: str, branch: str) -> Optional[List[Run]]:
    """The newest fuzz.yml runs on the branch, to word a refusal; None when
    they cannot be read. Never part of the verdict."""
    if not branch:
        return None
    try:
        query = "branch=" + urllib.parse.quote(branch, safe="")
        return _runs_page(get, repository, query, 1)[1]
    except Stop:
        return None


def jobs_of(get: Get, repository: str, run: Run) -> Any:
    return get(
        f"/repos/{repository}/actions/runs/{run.id}/jobs"
        f"?filter=latest&per_page={PER_PAGE}"
    )


def check(event: Event, diff: Diff, get: Optional[Get]) -> Result:
    files = changed_files(diff(event.base, event.head))
    paths = qualifying(files)
    if not paths:
        return Result("not-needed", [NOT_NEEDED.format(count=len(files))])
    if get is None:
        raise Stop("input GH_TOKEN missing")
    runs = runs_on_head(get, event.repository, event.head)
    found = candidates(runs, event.head)
    jobs = None
    branch_runs = None
    if found and found[0].status == "completed":
        jobs = jobs_of(get, event.repository, found[0])
    elif not found and not event.fork:
        branch_runs = runs_on_branch(get, event.repository, event.branch)
    return verdict(event, paths, runs, jobs, branch_runs)


def run_check(
    read_event: Callable[[], Event], diff: Diff, get: Optional[Get]
) -> Result:
    """`check`, with every stop turned into a result."""
    try:
        return check(read_event(), diff, get)
    except Stop as stop:
        lines = [STOPPED.format(reason=stop.reason)]
        if stop.value is not None:
            lines.append(f"  {_quoted(stop.value)}")
        return Result("stopped", lines)


def render(result: Result, token: str) -> str:
    """What the check prints: every line between stop-commands and its resume
    line, so nothing from the pull request or the API is read as a command."""
    return "\n".join([f"::stop-commands::{token}", *result.lines, f"::{token}::"])


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is an error: the token is sent to the address asked for,
    and nowhere else."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def http_get(token: str, api: str = API) -> Get:
    opener = urllib.request.build_opener(_NoRedirect)
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "fuzz-gate",
    }

    def get(path: str) -> Any:
        request = urllib.request.Request(api + path, headers=headers)
        try:
            with opener.open(request, timeout=30) as response:
                body = response.read()
        except urllib.error.HTTPError as error:
            raise Stop(f"API error (HTTP {error.code})") from None
        except (
            urllib.error.URLError,
            http.client.HTTPException,
            OSError,
            ValueError,
        ):
            raise Stop("API error (no response)") from None
        try:
            return json.loads(body)
        except ValueError:
            raise Stop("API error (unreadable response)") from None

    return get


def http_post(token: str, api: str = API) -> Callable[[str], None]:
    """A POST with no body, for the one write `rerun` makes. Any answer but
    a 2xx stops."""
    opener = urllib.request.build_opener(_NoRedirect)
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "fuzz-gate",
    }

    def post(path: str) -> None:
        request = urllib.request.Request(
            api + path, data=b"", headers=headers, method="POST"
        )
        try:
            with opener.open(request, timeout=30) as response:
                status = response.status
        except urllib.error.HTTPError as error:
            raise Stop(f"API error (HTTP {error.code})") from None
        except (
            urllib.error.URLError,
            http.client.HTTPException,
            OSError,
            ValueError,
        ):
            raise Stop("API error (no response)") from None
        if not 200 <= status < 300:
            raise Stop(f"API error (HTTP {status})")

    return post


# --------------------------------------------------------------------------
# The re-run, after a fuzz run finishes
# --------------------------------------------------------------------------

GATE_WORKFLOW = ".github/workflows/fuzz-gate.yml"
GATE_EVENT = "pull_request"

NOT_A_FUZZ_RUN = (
    "Fuzz Gate re-run: nothing to do. The run that finished is not a "
    "dispatched or scheduled run of fuzz.yml."
)
NO_GATE_RUN = (
    "Fuzz Gate re-run: nothing to do. No Fuzz Gate run exists on commit {short}."
)
STILL_RUNNING = (
    "Fuzz Gate re-run: nothing to do. Fuzz Gate run {run} on commit {short} is "
    "still running. If it reads the fuzz run too early, re-run it by hand."
)
REQUESTED = (
    "Fuzz Gate re-run: asked for a re-run of Fuzz Gate run {run} (attempt "
    "{attempt}, {conclusion}) on commit {short}."
)
RERUN_STOPPED = "Fuzz Gate re-run: stopped, nothing was re-run: {reason}."


def rerun(env: Dict[str, str], get: Optional[Get], post: Any) -> Result:
    """Re-run the latest Fuzz Gate run on a finished fuzz run's commit. The
    outcome is "not-needed" (nothing to do) or "passed" (a re-run was asked
    for); anything it cannot tie to fuzz.yml and this repository stops."""
    repository = env.get("REPOSITORY", "")
    if not _REPOSITORY.fullmatch(repository):
        raise Stop("input REPOSITORY missing or malformed")
    if env.get("RUN_PATH") != FUZZ_WORKFLOW or env.get("RUN_EVENT") not in EVENTS:
        return Result("not-needed", [NOT_A_FUZZ_RUN])
    for name in ("RUN_REPOSITORY", "RUN_SOURCE_REPOSITORY"):
        if env.get(name, "").lower() != repository.lower():
            raise Stop(f"input {name} is not this repository")
    sha = env.get("RUN_SHA", "")
    if not _SHA.fullmatch(sha):
        raise Stop("input RUN_SHA missing or malformed")
    if get is None or post is None:
        raise Stop("input GH_TOKEN missing")
    found = [
        run
        for run in runs_on_head(get, repository, sha, "fuzz-gate.yml")
        if run.head_sha == sha and run.path == GATE_WORKFLOW and run.event == GATE_EVENT
    ]
    if not found:
        return Result("not-needed", [NO_GATE_RUN.format(short=sha[:7])])
    run = max(found, key=lambda r: (r.started, r.id))
    if run.status != "completed":
        return Result("not-needed", [STILL_RUNNING.format(run=run.id, short=sha[:7])])
    post(f"/repos/{repository}/actions/runs/{run.id}/rerun")
    line = REQUESTED.format(
        run=run.id,
        attempt=run.attempt,
        conclusion=_word(run.conclusion),
        short=sha[:7],
    )
    return Result("passed", [line])


def run_rerun(env: Dict[str, str], get: Optional[Get], post: Any) -> Result:
    """`rerun`, with every stop turned into a result."""
    try:
        return rerun(env, get, post)
    except Stop as stop:
        return Result("stopped", [RERUN_STOPPED.format(reason=stop.reason)])


def _summarise(text: str, env: Dict[str, str]) -> None:
    path = env.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8", errors="backslashreplace") as out:
            out.write(f"````text\n{text}\n````\n")
    except OSError:
        pass


def main(argv: Optional[List[str]] = None, env: Optional[Dict[str, str]] = None) -> int:
    env = dict(os.environ) if env is None else env
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="decide the Fuzz Gate check for a pull request")
    commands.add_parser("rerun", help="re-run the check after a fuzz run finishes")
    args = parser.parse_args(argv)
    token = env.get("GH_TOKEN", "")
    get = http_get(token) if token else None
    if args.command == "rerun":
        result = run_rerun(env, get, http_post(token) if token else None)
    else:
        result = run_check(lambda: event_from_env(env), git_diff, get)
    print(render(result, secrets.token_hex(16)))
    _summarise("\n".join(result.lines), env)
    return EXIT[result.outcome]


if __name__ == "__main__":
    sys.exit(main())
