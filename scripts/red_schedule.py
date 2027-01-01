# SPDX-FileCopyrightText: 2026 The Controlvar authors
# SPDX-License-Identifier: Apache-2.0
"""One issue per scheduled test workflow that is red on ``main``, assigned to
the maintainer, so that a red night reaches a person.

``red-schedule.yml`` runs this when a workflow in ``WATCHED`` finishes. Two
commands, and both only read with ``gh``; the workflow's ``run:`` step posts.

``decide``
    Reads the finished run from ``RUN_*``, that workflow's scheduled runs on
    ``main`` and its open issue, and writes at most one post under ``--out``:
    ``action`` (``open``, ``assign``, ``comment`` or ``close``), ``issue`` (the
    number, for all but ``open``), ``title.txt`` (for ``open``) and ``body.md``
    (for ``open`` and ``comment``). What it does depends on the issue's state,
    so a message that was lost, an issue left without an assignee or one closed
    by hand does not silence the next red run:

    ======================  ============================  ===================
    latest scheduled run    its issue                     action
    ======================  ============================  ===================
    red                     none open                     open it, assigned
    red                     open, with no assignee        assign it
    red, as the one before  open, without the comment     comment, once
    red                     otherwise                     nothing
    green                   open                          close it
    ======================  ============================  ===================

``confirm``
    Reads the issue just opened or assigned back, and fails when ``ASSIGNEE``
    is not among its assignees: an unassigned issue notifies nobody.

What counts:

* Only a run whose event is ``schedule``, whose branch is ``main``, which is of
  this repository, and whose workflow file is in ``WATCHED``. A run's own name
  is never used: a fuzzing run is named after its seed.
* Runs are ordered by when they were created, and a re-run is the same run: its
  newest attempt replaces the one before. So a green re-run of an older run
  closes nothing while a newer run is red, and a run that is red twice is one
  red run. While the newest run is unfinished nothing is posted: this script
  runs again when it finishes.
* ``RED`` conclusions are red and ``success`` is green. Any other (``skipped``,
  say) is passed over.
* The issue is found by its exact title and by being filed by the workflows'
  own account, and the comment by that account and ``AGAIN_LINE``. An issue or
  a comment a person writes changes nothing, whatever it says.
* A read that fails is an error, never "no issue is open".

The plant: a dispatch on ``main`` with ``plant`` set runs the same decision for
a made-up workflow, ``qa_render.PLANTED_WORKFLOW``. Each dispatch sends the
next of the three messages: it opens the issue, then comments, then closes it.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Mapping, NamedTuple, Optional, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))

import qa_render  # sibling scripts, not a package
from docs_journeys_report import Gh, GhError, ReadError, Reads, run_gh

BRANCH = "main"
#: The workflows watched: file, then the name ``red-schedule.yml`` follows it
#: by, which is also the name its issue carries.
WATCHED: Dict[str, str] = {
    ".github/workflows/chart-kind.yml": "Chart (kind)",
    ".github/workflows/compose-production.yml": "Compose Production",
    ".github/workflows/doc-examples.yml": "Doc Examples",
    ".github/workflows/docs-journeys.yml": "Docs journeys",
    ".github/workflows/fuzz.yml": "API fuzzing",
    ".github/workflows/nightly-qa.yml": "Nightly QA Suite",
    ".github/workflows/performance-tests.yml": "Performance Tests",
    ".github/workflows/sdk-unit-tests.yml": "SDK Unit Tests",
}
RED = frozenset({"failure", "timed_out", "cancelled", "startup_failure"})
GREEN = "success"

ISSUE = "red-schedule-issue.tmpl"
AGAIN = "red-schedule-again.tmpl"
#: The line of ``AGAIN`` by which its comment is recognised.
AGAIN_LINE = (
    "No more messages here: this issue closes itself when a scheduled run passes."
)
#: The account the workflows post as. The REST API gives its login as the
#: first; ``gh issue list`` has its own spelling, and says whether the author
#: is an app, which a person's account never is.
COMMENT_AUTHOR = "github-actions[bot]"
LIST_AUTHORS = frozenset({"app/github-actions", "github-actions", COMMENT_AUTHOR})
#: ``gh issue list`` stops here without saying so; a full list is refused.
ISSUE_LIMIT = 1000

OPEN, ASSIGN, COMMENT, CLOSE = "open", "assign", "comment", "close"
_CREATED = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2})T([0-9]{2}:[0-9]{2}):[0-9]{2}Z")


class Run(NamedTuple):
    """One scheduled run, at its newest attempt. ``conclusion`` is empty while
    it is unfinished."""

    created_at: str  # UTC, ISO 8601: sorts as text
    run_id: int
    attempt: int
    conclusion: str


class Issue(NamedTuple):
    number: int
    assigned: bool
    said_again: bool


# ---------------------------------------------------------------------------
# Deciding
# ---------------------------------------------------------------------------
def newest_first(listed: Sequence[Run], finished: Run) -> List[Run]:
    """The runs, each id once at its newest attempt, newest created first.

    *finished* is the run this one follows. The list may not show it yet, or
    may still show it unfinished, so it replaces its own entry unless that one
    is of a later attempt."""
    by_id: Dict[int, Run] = {}
    for run in [*listed, finished]:
        if run.run_id not in by_id or run.attempt >= by_id[run.run_id].attempt:
            by_id[run.run_id] = run
    return sorted(by_id.values(), reverse=True)


def red_streak(runs: Sequence[Run]) -> Optional[List[Run]]:
    """The red runs in a row up to the latest (empty when it is green), or None
    when nothing can be said: the newest is unfinished, or none counts."""
    if not runs or not runs[0].conclusion:
        return None
    counted = [run for run in runs if run.conclusion in RED | {GREEN}]
    if not counted:
        return None
    streak: List[Run] = []
    for run in counted:
        if run.conclusion == GREEN:
            break
        streak.append(run)
    return streak


def decide(streak: Sequence[Run], issue: Optional[Issue]) -> Optional[str]:
    """The table in this module's docstring."""
    if not streak:
        return CLOSE if issue else None
    if issue is None:
        return OPEN
    if not issue.assigned:
        return ASSIGN
    if len(streak) >= 2 and not issue.said_again:
        return COMMENT
    return None


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------
def scheduled_runs(reads: Reads, repo: str, path: str) -> List[Run]:
    """The newest 100 scheduled runs of the workflow file *path* on main."""
    found = reads.json(
        [
            "api",
            f"repos/{repo}/actions/workflows/{Path(path).name}/runs"
            f"?event=schedule&branch={BRANCH}&per_page=100",
        ],
        f"the scheduled runs of {Path(path).name} could not be listed",
    )
    return [
        Run(
            str(run["created_at"]),
            int(run["id"]),
            int(run["run_attempt"]),
            str(run["conclusion"] or "") if run["status"] == "completed" else "",
        )
        for run in found["workflow_runs"]
    ]


def open_issue(reads: Reads, repo: str, title: str) -> Optional[Issue]:
    """The oldest open issue titled exactly *title* that the workflows filed."""
    issues = reads.json(
        [
            "issue",
            "list",
            "--repo",
            repo,
            "--state",
            "open",
            "--limit",
            str(ISSUE_LIMIT),
            "--json",
            "number,title,author,assignees",
        ],
        "the open issues could not be listed",
    )
    if not isinstance(issues, list) or len(issues) >= ISSUE_LIMIT:
        raise ReadError("the list of open issues is not a complete list")
    assigned = {
        int(issue["number"]): bool(issue["assignees"])
        for issue in issues
        if issue["title"] == title
        and issue["author"]["is_bot"] is True
        and issue["author"]["login"] in LIST_AUTHORS
    }
    if not assigned:
        return None
    number = min(assigned)
    pages = reads.json(
        [
            "api",
            "--paginate",
            "--slurp",
            f"repos/{repo}/issues/{number}/comments?per_page=100",
        ],
        f"the comments of issue {number} could not be listed",
    )
    said_again = any(
        (comment["user"] or {}).get("login") == COMMENT_AUTHOR
        and AGAIN_LINE in str(comment["body"]).splitlines()
        for page in pages
        for comment in page
    )
    return Issue(number, assigned[number], said_again)


# ---------------------------------------------------------------------------
# The commands
# ---------------------------------------------------------------------------
def watched_name(env: Mapping[str, str]) -> Optional[str]:
    """The name of the workflow whose finished run counts here, or None."""
    repo = env["GITHUB_REPOSITORY"]
    if (
        env.get("RUN_EVENT") != "schedule"
        or env.get("RUN_BRANCH") != BRANCH
        or env.get("RUN_REPOSITORY") != repo
        or env.get("RUN_SOURCE_REPOSITORY") != repo
    ):
        return None
    return WATCHED.get(env.get("RUN_PATH", ""))


def planted_streak(issue: Optional[Issue], env: Mapping[str, str]) -> List[Run]:
    """The made-up runs that make ``decide`` send the next message: one red
    run, then two, then a green one. The newest is the dispatch's own."""
    now = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    own = int(env["GITHUB_RUN_ID"])
    if issue is not None and issue.said_again:
        return []
    reds = 1 if issue is None else 2
    return [Run(now, own - back, 1, "failure") for back in range(reds)]


def message_values(workflow: str, streak: Sequence[Run]) -> Dict[str, str]:
    """The placeholders of both messages; ``qa_render`` checks each value."""
    created = _CREATED.fullmatch(streak[-1].created_at)
    if created is None:
        raise ValueError("a run's creation time is not in the expected form")
    return {
        "workflow": workflow,
        "count_runs": str(len(streak)),
        "date_time": f"{created.group(1)} {created.group(2)} UTC",
        "run_link": (qa_render.run_link_prefix() or "") + str(streak[0].run_id),
    }


def write_post(
    out: Path,
    action: str,
    issue: Optional[Issue],
    workflow: str,
    streak: Sequence[Run],
) -> None:
    out.mkdir(parents=True, exist_ok=True)
    if action in (OPEN, COMMENT):
        template = ISSUE if action == OPEN else AGAIN
        text = qa_render.render(template, message_values(workflow, streak))
        (out / "body.md").write_text(text.body, encoding="ascii")
        if text.title is not None:
            (out / "title.txt").write_text(text.title + "\n", encoding="ascii")
    if issue is not None:
        (out / "issue").write_text(f"{issue.number}\n", encoding="ascii")
    # Last: the workflow posts only when this file is there.
    (out / "action").write_text(action + "\n", encoding="ascii")


def decide_command(out: Path, env: Mapping[str, str], gh: Gh) -> int:
    repo = env["GITHUB_REPOSITORY"]
    planted = env.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
    if planted:
        if (
            env.get("PLANT") != "true"
            or env.get("GITHUB_REF") != f"refs/heads/{BRANCH}"
        ):
            print(f"nothing to post: not a dispatch on {BRANCH} with plant set")
            return 0
        workflow = qa_render.PLANTED_WORKFLOW
    else:
        name = watched_name(env)
        if name is None:
            print(f"nothing to post: not a scheduled run of a watched test on {BRANCH}")
            return 0
        workflow = name

    reads = Reads(gh)
    title = qa_render.render_title(ISSUE, {"workflow": workflow})
    issue = open_issue(reads, repo, title)
    streak: Optional[List[Run]]
    if planted:
        streak = planted_streak(issue, env)
    else:
        finished = Run(
            env["RUN_CREATED_AT"],
            int(env["RUN_ID"]),
            int(env["RUN_ATTEMPT"]),
            env["RUN_CONCLUSION"],
        )
        listed = scheduled_runs(reads, repo, env["RUN_PATH"])
        streak = red_streak(newest_first(listed, finished))
    if streak is None:
        print(f"{workflow}: nothing to post: no finished run to judge it by")
        return 0

    state = f"red, {len(streak)} in a row" if streak else "green"
    where = f"issue #{issue.number} is open" if issue else "no issue is open"
    action = decide(streak, issue)
    print(f"{workflow}: {state}; {where}; {action or 'nothing to post'}")
    if action is not None:
        write_post(out, action, issue, workflow, streak)
    return 0


def confirm_command(number: int, env: Mapping[str, str], gh: Gh) -> int:
    issue: Any = Reads(gh).json(
        ["api", f"repos/{env['GITHUB_REPOSITORY']}/issues/{number}"],
        f"issue {number} could not be read back",
    )
    logins = {str(person["login"]).lower() for person in issue["assignees"] or []}
    if env["ASSIGNEE"].lower() not in logins:
        raise ReadError(
            f"issue {number} is without its assignee, so it notifies nobody"
        )
    print(f"issue #{number} is assigned")
    return 0


def main(argv: Optional[List[str]] = None, gh: Gh = run_gh) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("decide").add_argument("--out", required=True, type=Path)
    commands.add_parser("confirm").add_argument("--issue", required=True, type=int)
    args = parser.parse_args(argv)
    try:
        if args.command == "decide":
            return decide_command(args.out, os.environ, gh)
        return confirm_command(args.issue, os.environ, gh)
    except (GhError, ReadError, qa_render.RenderError) as error:
        reason = str(error)
    except (KeyError, TypeError, ValueError) as error:
        # An answer or a value of another shape: its type only, never its text.
        reason = f"something read was not in the expected form ({type(error).__name__})"
    print(f"::error title=Red scheduled run::{reason}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
