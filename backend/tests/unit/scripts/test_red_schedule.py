"""A red scheduled run on ``main`` opens one assigned issue, and only that.

``red-schedule.yml`` follows the scheduled test workflows and
``scripts/red_schedule.py`` decides what to post. Most tests here replay a
history of runs: for each finished run they take the workflow's own ``run:``
steps, fill their ``env:`` from the event as GitHub would, and run them in bash
with a fake ``gh`` that keeps the issues and the run list in a file. So the
file, the script and the posting commands are tested together, as they run.

Nothing here calls git, a network or a real ``gh``.
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from backend.tests.unit.infrastructure import _workflow_graph as wg

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPTS = REPO_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import docs_journeys_report
import qa_render
import red_schedule

WORKFLOW = wg.WORKFLOWS / "red-schedule.yml"
REPO = "Controlvar/controlvar"
BOT = "github-actions[bot]"
MAINTAINER = "amarkanday"
SDK = ".github/workflows/sdk-unit-tests.yml"
FUZZ = ".github/workflows/fuzz.yml"

#: Scheduled workflows that are not watched, and why.
NOT_WATCHED = {
    "codeql.yml": "reports through code scanning",
    "security-scan.yml": "reports through code scanning",
    "demo-box.yml": "opens no issue on purpose, as its header says",
    "demo-probe.yml": "opens no issue on purpose, as its header says",
    "dependabot-licences.yml": "refreshes pull requests; it tests nothing",
    "dependabot-lock.yml": "refreshes pull requests; it tests nothing",
    "synthetic.yml": "opens its own issue, unassigned; revisit when it is enabled",
}

#: ``gh`` for the steps: answers the reads and applies the posts to the state
#: file, and refuses any other call.
FAKE_GH = """\
import json, os, sys

path = os.environ["FAKE_GH_STATE"]
state = json.load(open(path))
args = sys.argv[1:]
state["calls"].append(args)


def option(name):
    return args[args.index(name) + 1]


def issue(number):
    return next(i for i in state["issues"] if i["number"] == int(number))


def assigned(login):
    # GitHub can ignore an assignee without an error, or the request can fail.
    global failure
    if state["assigning"] == "fails":
        failure = "the assignee could not be set"
    return [login] if state["assigning"] == "works" else []


out = failure = None
if args[:2] == ["issue", "list"]:
    out = [
        {
            "number": i["number"],
            "title": i["title"],
            "assignees": [{"login": login} for login in i["assignees"]],
            "author": {
                "login": "app/github-actions" if i["user"] == BOT else i["user"],
                "is_bot": i["user"] == BOT,
            },
        }
        for i in state["issues"]
        if i["state"] == "open"
    ]
elif args[:2] == ["issue", "create"]:
    number = 1 + max([100] + [i["number"] for i in state["issues"]])
    state["issues"].append(
        {
            "number": number,
            "title": option("--title"),
            "user": BOT,
            "state": "open",
            "assignees": assigned(option("--assignee")),
            "body": open(option("--body-file")).read(),
            "comments": [],
        }
    )
    if not failure:
        print("https://github.com/Controlvar/controlvar/issues/%d" % number)
elif args[:2] == ["issue", "comment"]:
    body = open(option("--body-file")).read()
    issue(args[2])["comments"].append({"user": BOT, "body": body})
elif args[:3] == ["api", "--method", "PATCH"] and args[5].startswith("assignees[]="):
    found = issue(args[3].rsplit("/", 1)[1])
    found["assignees"] = assigned(args[5].split("=", 1)[1]) or found["assignees"]
elif args[:3] == ["api", "--method", "PATCH"] and "state=closed" in args:
    issue(args[3].rsplit("/", 1)[1])["state"] = "closed"
elif args[:3] == ["api", "--paginate", "--slurp"]:
    number = args[3].split("/issues/")[1].split("/")[0]
    out = [
        [
            {"user": {"login": c["user"]}, "body": c["body"]}
            for c in issue(number)["comments"]
        ]
    ]
elif args[0] == "api" and len(args) == 2 and "/runs?" in args[1]:
    file = args[1].split("/workflows/")[1].split("/")[0]
    assert "event=schedule" in args[1] and "branch=main" in args[1]
    runs = [r for r in state["runs"] if r["path"].endswith("/" + file)]
    out = {"workflow_runs": [r for r in runs if r["event"] == "schedule"]}
elif args[0] == "api" and len(args) == 2 and "/issues/" in args[1]:
    found = issue(args[1].rsplit("/", 1)[1])
    out = {"assignees": [{"login": login} for login in found["assignees"]]}
else:
    sys.exit("the fake gh does not answer %r" % (args,))
if out is not None:
    print(json.dumps(out))
with open(path, "w") as file:
    json.dump(state, file)
sys.exit(failure)
"""


def workflow() -> Dict[str, Any]:
    return wg.load(WORKFLOW)


def run_steps() -> List[Dict[str, Any]]:
    (job,) = workflow()["jobs"].values()
    return [step for step in job["steps"] if "run" in step]


class GitHub:
    """The repository's scheduled runs and issues, and the watcher on them."""

    def __init__(self, tmp_path: Path):
        self.tmp = tmp_path
        self.state_file = tmp_path / "state.json"
        self.state: Dict[str, Any] = {
            "runs": [],
            "issues": [],
            "calls": [],
            "assigning": "works",
        }
        self.posts = 0
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        gh = FAKE_GH.replace("BOT", repr(BOT))
        (bin_dir / "gh").write_text(f"#!{sys.executable}\n{gh}")
        (bin_dir / "python3").write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
        for tool in bin_dir.iterdir():
            tool.chmod(0o755)
        self.path = f"{bin_dir}:/usr/bin:/bin"

    # -- the runs ----------------------------------------------------------
    def add(self, path: str, day: int, event: str = "schedule", **fields: Any) -> dict:
        """A run created on *day* of December, not finished yet."""
        run = {
            "id": 52000000000 + len(self.state["runs"]),
            "run_attempt": 1,
            "created_at": f"2026-12-{day:02d}T10:00:00Z",
            "status": "in_progress",
            "conclusion": None,
            "path": path,
            "event": event,
            "name": red_schedule.WATCHED.get(path, "Another workflow"),
            "workflow_id": 1 + sorted(red_schedule.WATCHED).index(path)
            if path in red_schedule.WATCHED
            else 99,
            "head_branch": "main",
            "repository": {"full_name": REPO},
            "head_repository": {"full_name": REPO},
            **fields,
        }
        self.state["runs"].append(run)
        return run

    def finish(self, run: dict, conclusion: str) -> "subprocess.CompletedProcess[str]":
        """The run finishes, and the watcher follows it."""
        run.update(status="completed", conclusion=conclusion)
        return self.watch({"workflow_run": run}, "workflow_run")

    def night(self, path: str, day: int, conclusion: str) -> dict:
        run = self.add(path, day)
        done = self.finish(run, conclusion)
        assert done.returncode == 0, done.stdout + done.stderr
        return run

    def rerun(self, run: dict, conclusion: str) -> None:
        run["run_attempt"] += 1
        done = self.finish(run, conclusion)
        assert done.returncode == 0, done.stdout + done.stderr

    def plant(self, ref: str = "refs/heads/main", plant: str = "true"):
        return self.watch({"inputs": {"plant": plant}}, "workflow_dispatch", ref)

    # -- the watcher -------------------------------------------------------
    def watch(
        self, event: Dict[str, Any], name: str, ref: str = "refs/heads/main"
    ) -> "subprocess.CompletedProcess[str]":
        """Every ``run:`` step of the workflow, in order, until one fails."""
        self.posts += 1
        runner_temp = self.tmp / f"watch-{self.posts}"
        runner_temp.mkdir()
        self.state_file.write_text(json.dumps(self.state))
        github = {"event": event, "event_name": name, "token": "x"}
        other = "inputs" if name == "workflow_run" else "workflow_run"
        for step in run_steps():
            env = {
                "PATH": self.path,
                "PYTHONDONTWRITEBYTECODE": "1",
                "FAKE_GH_STATE": str(self.state_file),
                "RUNNER_TEMP": str(runner_temp),
                "GITHUB_REPOSITORY": REPO,
                "GITHUB_EVENT_NAME": name,
                "GITHUB_REF": ref,
                "GITHUB_RUN_ID": "53000000001",
            }
            for key, value in step["env"].items():
                filled = wg.render(
                    str(value), {"github": github}, (f"github.event.{other}",)
                )
                assert isinstance(filled, str), f"{key}: {filled!r}"
                env[key] = filled
            done = subprocess.run(
                ["bash", "-e", "-c", step["run"]],
                cwd=REPO_ROOT,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            if done.returncode != 0:
                break
        # In place, so a run a test still holds stays the one in the state.
        after = json.loads(self.state_file.read_text())
        self.state["issues"] = after["issues"]
        self.state["calls"] = after["calls"]
        return done

    # -- what a reader of the repository sees --------------------------------
    def issues(self, path: str) -> List[Dict[str, Any]]:
        """The issues the watcher filed for a workflow."""
        title = f"{red_schedule.WATCHED[path]}: scheduled run is red"
        return [
            i for i in self.state["issues"] if i["title"] == title and i["user"] == BOT
        ]

    def shown(self, path: str) -> List[tuple]:
        return [(i["state"], len(i["comments"])) for i in self.issues(path)]


@pytest.fixture
def github(tmp_path: Path) -> GitHub:
    return GitHub(tmp_path)


# ---------------------------------------------------------------------------
# The workflow file
# ---------------------------------------------------------------------------


def watched_problems(
    followed: List[str], watched: Dict[str, str], names: Dict[str, str]
) -> List[str]:
    """*names*: each workflow file's own ``name:``, by path."""
    found = [
        f"{path} is named {names.get(path)!r}, not {name!r}: its runs are not followed"
        for path, name in sorted(watched.items())
        if names.get(path) != name
    ]
    if sorted(followed) != sorted(watched.values()):
        found.append("red-schedule.yml does not follow exactly the watched names")
    return found


def workflow_names() -> Dict[str, str]:
    return {
        path.relative_to(REPO_ROOT).as_posix(): str(wg.load(path).get("name"))
        for path in wg.workflow_files()
    }


def test_the_watched_names_are_the_workflows_own():
    """``workflow_run`` follows a NAME: renaming a workflow would stop its
    reports without an error anywhere."""
    followed = wg.triggers(workflow())["workflow_run"]["workflows"]
    found = watched_problems(followed, red_schedule.WATCHED, workflow_names())
    assert not found, "\n".join(found)


def test_a_renamed_workflow_is_noticed():
    names = {**workflow_names(), SDK: "SDK tests"}
    followed = list(red_schedule.WATCHED.values())
    (problem,) = watched_problems(followed, red_schedule.WATCHED, names)
    assert "sdk-unit-tests.yml is named 'SDK tests'" in problem


def test_every_workflow_name_can_be_rendered():
    assert qa_render.WORKFLOWS == {
        *red_schedule.WATCHED.values(),
        qa_render.PLANTED_WORKFLOW,
    }


def test_every_scheduled_workflow_is_watched_or_named_as_not():
    scheduled = {
        path.name
        for path in wg.workflow_files()
        if "schedule" in wg.triggers(wg.load(path))
    }
    watched = {Path(path).name for path in red_schedule.WATCHED}
    assert not watched & set(NOT_WATCHED)
    assert scheduled == watched | set(NOT_WATCHED), (
        f"scheduled but neither watched nor in NOT_WATCHED: "
        f"{sorted(scheduled - watched - set(NOT_WATCHED))}; listed but not "
        f"scheduled: {sorted((watched | set(NOT_WATCHED)) - scheduled)}"
    )


def group(event: str, workflow_id: int) -> str:
    context = {"event": {"workflow_run": {"workflow_id": workflow_id, "event": event}}}
    return wg.render(workflow()["concurrency"]["group"], {"github": context})


def test_a_push_run_cannot_replace_a_waiting_scheduled_one():
    """GitHub cancels the waiting run of a group when another joins it, so a
    push run and a scheduled one, or two workflows, never share a group."""
    groups = [group("schedule", 1), group("push", 1), group("schedule", 2)]
    assert all(isinstance(name, str) for name in groups), groups
    assert len(set(groups)) == 3, groups
    assert group("schedule", 1) == groups[0]
    assert workflow()["concurrency"]["cancel-in-progress"] is False


def test_the_workflow_has_only_the_permissions_it_needs():
    assert workflow()["permissions"] == {
        "contents": "read",
        "actions": "read",
        "issues": "write",
    }
    assert wg.triggers(workflow())["workflow_run"]["types"] == ["completed"]
    assert wg.triggers(workflow())["workflow_run"]["branches"] == ["main"]


def test_the_job_always_runs_with_the_files_it_needs():
    """A condition that is never true, or a checkout without the templates,
    would end every report."""
    (job,) = workflow()["jobs"].values()
    conditions = [step["if"] for step in job["steps"] if "if" in step]
    assert "if" not in job and conditions == []
    (checkout,) = [step for step in job["steps"] if "uses" in step]
    assert checkout["with"]["sparse-checkout"].split() == [
        "scripts",
        ".github/qa-templates",
    ]


def gh_calls_that_write(source: str) -> List[str]:
    """Each argument list for ``gh`` in a Python source that is not a read."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, (ast.List, ast.Tuple)) or not node.elts:
            continue
        words = [
            e.value if isinstance(e, ast.Constant) and isinstance(e.value, str) else ""
            for e in node.elts
        ]
        words = words[1:] if words[0] == "gh" else words
        if not words or words[0] not in ("api", "issue", "pr", "label", "run"):
            continue
        reads = words[:2] == ["issue", "list"] or words[0] == "api"
        flags = ("--method", "-X", "-f", "-F", "--field", "--raw-field", "--input")
        if not reads or any(w.startswith(flags) for w in words):
            found.append(" ".join(words))
    return found


def test_the_script_posts_nothing_itself():
    """The test that reads what workflows post sees only ``run:`` steps, so a
    post made inside the script would pass it unread."""
    source = (SCRIPTS / "red_schedule.py").read_text()
    assert gh_calls_that_write(source) == []
    for forbidden in ("subprocess", "urllib", "os.system"):
        assert forbidden not in source
    posting = "\n".join(step["run"] for step in run_steps())
    for command, times in (
        ("gh issue create ", 1),
        ("gh issue comment ", 1),
        ("gh api --method PATCH ", 2),  # assign, close
    ):
        assert posting.count(command) == times, command


@pytest.mark.parametrize(
    "call",
    [
        '["issue", "create", "--body-file", body]',
        '["gh", "issue", "comment", number]',
        '["api", "--method", "PATCH", url]',
        '["api", url, "-f", "state=closed"]',
    ],
)
def test_a_post_moved_into_the_script_is_noticed(call):
    assert gh_calls_that_write(f"run_gh({call})\n")


def test_the_comments_line_is_in_its_template():
    lines = qa_render.read_template(red_schedule.AGAIN).splitlines()
    assert lines[-1] == red_schedule.AGAIN_LINE
    assert red_schedule.AGAIN_LINE not in qa_render.read_template(red_schedule.ISSUE)


# ---------------------------------------------------------------------------
# Histories
# ---------------------------------------------------------------------------


def test_four_red_nights_are_one_issue_and_one_comment(github):
    seen = []
    runs = []
    for day in (8, 9, 10, 11):
        runs.append(github.night(SDK, day, "failure"))
        seen.append(github.shown(SDK))
    assert seen == [[("open", 0)], [("open", 1)], [("open", 1)], [("open", 1)]]
    (issue,) = github.issues(SDK)
    assert issue["assignees"] == [MAINTAINER]
    assert "Red since 2026-12-08 10:00 UTC." in issue["body"]
    assert f"/actions/runs/{runs[0]['id']}\n" in issue["body"]
    (comment,) = issue["comments"]
    assert comment["body"].startswith(
        "SDK Unit Tests is still red: 2 scheduled runs in a row,"
        " since 2026-12-08 10:00 UTC."
    )
    assert f"/actions/runs/{runs[1]['id']}\n" in comment["body"]


def test_a_green_run_closes_only_its_own_issue(github):
    github.night(SDK, 8, "failure")
    github.night(FUZZ, 8, "failure")
    github.night(SDK, 9, "success")
    assert github.shown(SDK) == [("closed", 0)]
    assert github.shown(FUZZ) == [("open", 0)]


def test_an_issue_closed_by_hand_while_red_is_opened_again(github):
    github.night(SDK, 8, "failure")
    github.night(SDK, 9, "failure")
    github.issues(SDK)[0]["state"] = "closed"
    github.night(SDK, 10, "failure")
    assert github.shown(SDK) == [("closed", 1), ("open", 0)]
    assert "Red scheduled runs in a row: 3." in github.issues(SDK)[1]["body"]


def test_a_green_night_with_no_issue_posts_nothing(github):
    github.night(SDK, 8, "success")
    assert github.state["issues"] == []


@pytest.mark.parametrize(
    "conclusion", ["failure", "timed_out", "cancelled", "startup_failure"]
)
def test_every_way_of_not_passing_is_red(github, conclusion):
    github.night(SDK, 8, conclusion)
    assert github.shown(SDK) == [("open", 0)]


def test_a_skipped_run_is_passed_over(github):
    github.night(SDK, 8, "failure")
    github.night(SDK, 9, "skipped")
    assert github.shown(SDK) == [("open", 0)]
    github.night(SDK, 10, "failure")
    assert github.shown(SDK) == [("open", 1)]


# ---------------------------------------------------------------------------
# Re-runs: a run is counted once, and placed by when it was created
# ---------------------------------------------------------------------------


def test_a_green_rerun_of_an_older_run_closes_nothing(github):
    older = github.night(SDK, 8, "failure")
    github.night(SDK, 9, "failure")
    github.rerun(older, "success")
    assert github.shown(SDK) == [("open", 1)]


def test_a_second_red_attempt_is_not_a_second_red_run(github):
    run = github.night(SDK, 8, "failure")
    github.rerun(run, "failure")
    assert github.shown(SDK) == [("open", 0)]


def test_the_rerun_of_28_december_closes_the_issue(github):
    """The SDK run of 28 December 2026: red, then green on its second attempt.
    The night before and the night after were green."""
    github.night(SDK, 27, "success")
    run = github.add(SDK, 28, id=52276182139, created_at="2026-12-28T10:30:01Z")
    assert github.finish(run, "failure").returncode == 0
    assert github.shown(SDK) == [("open", 0)]
    assert "Red since 2026-12-28 10:30 UTC." in github.issues(SDK)[0]["body"]
    github.rerun(run, "success")
    assert github.shown(SDK) == [("closed", 0)]
    github.night(SDK, 29, "success")
    assert github.shown(SDK) == [("closed", 0)]


def test_nothing_is_decided_while_the_newest_run_is_unfinished(github):
    older = github.night(SDK, 8, "failure")
    newer = github.night(SDK, 9, "failure")
    newer.update(status="in_progress", conclusion=None, run_attempt=2)
    github.rerun(older, "success")
    assert github.shown(SDK) == [("open", 1)]
    github.finish(newer, "success")
    assert github.shown(SDK) == [("closed", 1)]


@pytest.mark.parametrize("listed", ["unfinished", "missing"])
def test_the_finished_run_counts_when_the_list_lags_behind(github, listed):
    run = github.add(SDK, 8)
    event = {**run, "status": "completed", "conclusion": "failure"}
    if listed == "missing":
        github.state["runs"].clear()
    assert github.watch({"workflow_run": event}, "workflow_run").returncode == 0
    assert github.shown(SDK) == [("open", 0)]


# ---------------------------------------------------------------------------
# Only its own issues and comments
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("person", ["someone", "github-actions"])
def test_a_persons_issue_with_the_same_title_changes_nothing(github, person):
    theirs = {
        "number": 7,
        "title": "SDK Unit Tests: scheduled run is red",
        "user": person,
        "state": "open",
        "assignees": [],
        "body": "",
        "comments": [],
    }
    github.state["issues"].append(theirs)
    github.night(SDK, 8, "failure")
    assert github.shown(SDK) == [("open", 0)]
    github.night(SDK, 9, "failure")
    github.night(SDK, 10, "success")
    assert github.shown(SDK) == [("closed", 1)]
    assert github.state["issues"][0] == theirs


def test_a_persons_comment_with_the_same_line_changes_nothing(github):
    github.night(SDK, 8, "failure")
    github.issues(SDK)[0]["comments"].append(
        {"user": "someone", "body": red_schedule.AGAIN_LINE}
    )
    github.night(SDK, 9, "failure")
    (issue,) = github.issues(SDK)
    assert [c["user"] for c in issue["comments"]] == ["someone", BOT]


# ---------------------------------------------------------------------------
# Which runs count
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "fields",
    [
        {"event": "push"},
        {"event": "pull_request"},
        {"event": "workflow_dispatch"},
        {"head_branch": "release"},
        {"head_repository": {"full_name": "someone/controlvar"}},
        {"repository": {"full_name": "someone/controlvar"}},
        {"path": ".github/workflows/codeql.yml"},
        {"path": ".github/workflows/other.yml", "name": "SDK Unit Tests"},
    ],
    ids=[
        "push",
        "pull-request",
        "dispatch",
        "another-branch",
        "a-forks-run",
        "another-repository",
        "a-workflow-not-watched",
        "a-watched-name-on-another-file",
    ],
)
def test_any_other_run_posts_nothing(github, fields):
    run = github.add(SDK, 8)
    run.update(fields)
    done = github.finish(run, "failure")
    assert done.returncode == 0, done.stderr
    assert github.state["issues"] == [] and github.state["calls"] == []


def test_a_fuzzing_run_is_named_by_its_file(github):
    """A fuzzing run's own name carries its seed."""
    run = github.add(FUZZ, 8, name="API fuzzing, seed 20261006")
    assert github.finish(run, "failure").returncode == 0
    assert [i["title"] for i in github.state["issues"]] == [
        "API fuzzing: scheduled run is red"
    ]


# ---------------------------------------------------------------------------
# Failures are errors
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "assigning, says",
    [
        ("ignored", "is without its assignee, so it notifies nobody"),
        ("fails", "the assignee could not be set"),
    ],
)
def test_an_issue_left_without_its_assignee_is_assigned_on_the_next_red_run(
    github, assigning, says
):
    """``gh issue create`` files the issue and assigns it in a second call, so
    an issue can be left with no assignee. The watcher fails on each red night,
    and comments on nothing, until the issue is assigned."""
    github.state["assigning"] = assigning
    for day in (8, 9):
        done = github.finish(github.add(SDK, day), "failure")
        assert done.returncode == 1, f"night {day} passed: {done.stdout}"
        assert says in done.stdout + done.stderr
        (issue,) = github.issues(SDK)
        assert (issue["assignees"], issue["comments"]) == ([], [])

    github.state["assigning"] = "works"
    github.night(SDK, 10, "failure")
    (issue,) = github.issues(SDK)
    assert (issue["assignees"], issue["comments"]) == ([MAINTAINER], [])
    github.night(SDK, 11, "failure")
    assert github.shown(SDK) == [("open", 1)]


def test_an_issue_somebody_else_took_is_not_reassigned(github):
    github.night(SDK, 8, "failure")
    github.issues(SDK)[0]["assignees"] = ["someone"]
    github.night(SDK, 9, "failure")
    (issue,) = github.issues(SDK)
    assert issue["assignees"] == ["someone"] and len(issue["comments"]) == 1


def test_an_unassigned_issue_still_closes_on_a_green_run(github):
    github.night(SDK, 8, "failure")
    github.issues(SDK)[0]["assignees"] = []
    github.night(SDK, 9, "success")
    assert github.shown(SDK) == [("closed", 0)]


def _decide(monkeypatch, tmp_path: Path, answers: Dict[str, Any]) -> int:
    """``decide`` for a red SDK run, with ``gh`` answering by its first words."""
    values = {
        "GITHUB_EVENT_NAME": "workflow_run",
        "RUN_ID": "52000000000",
        "RUN_ATTEMPT": "1",
        "RUN_CREATED_AT": "2026-12-08T10:00:00Z",
        "RUN_CONCLUSION": "failure",
        "RUN_PATH": SDK,
        "RUN_EVENT": "schedule",
        "RUN_BRANCH": "main",
        "RUN_REPOSITORY": REPO,
        "RUN_SOURCE_REPOSITORY": REPO,
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(docs_journeys_report, "BACKOFF_S", (0, 0))

    def gh(args: List[str]) -> str:
        answer: Optional[Any] = answers["list" if args[0] == "issue" else "runs"]
        if answer is None:
            raise docs_journeys_report.GhError(" ".join(args[:2]), "exit 1")
        return json.dumps(answer)

    return red_schedule.main(["decide", "--out", str(tmp_path / "post")], gh=gh)


def test_the_answers_below_open_an_issue_when_they_are_complete(monkeypatch, tmp_path):
    """The control for the next test."""
    answers = {"list": [], "runs": {"workflow_runs": []}}
    assert _decide(monkeypatch, tmp_path, answers) == 0
    assert (tmp_path / "post" / "action").read_text() == "open\n"


@pytest.mark.parametrize(
    "broken, says",
    [
        ({"list": None}, "the open issues could not be listed (exit 1; 3 of 3"),
        ({"list": {"message": "x"}}, "not a complete list"),
        ({"list": [{}] * red_schedule.ISSUE_LIMIT}, "not a complete list"),
        ({"runs": None}, "the scheduled runs of sdk-unit-tests.yml could not be"),
        ({"runs": {"message": "x"}}, "not in the expected form (KeyError)"),
    ],
    ids=["list-fails", "list-is-an-error", "list-is-cut", "runs-fail", "runs-error"],
)
def test_a_read_that_fails_is_an_error_not_an_answer(
    monkeypatch, tmp_path, capsys, broken, says
):
    answers = {"list": [], "runs": {"workflow_runs": []}, **broken}
    assert _decide(monkeypatch, tmp_path, answers) == 1
    assert says in capsys.readouterr().out
    assert not (tmp_path / "post").exists()


# ---------------------------------------------------------------------------
# The planted message
# ---------------------------------------------------------------------------


def test_three_planted_dispatches_send_the_three_messages(github):
    title = "Test message, not a real failure: scheduled run is red"
    seen = []
    for _ in range(3):
        done = github.plant()
        assert done.returncode == 0, done.stdout + done.stderr
        (issue,) = github.state["issues"]
        seen.append((issue["state"], len(issue["comments"])))
    assert seen == [("open", 0), ("open", 1), ("closed", 1)]
    assert issue["title"] == title
    assert issue["assignees"] == [MAINTAINER]
    assert issue["comments"][0]["body"].startswith("Test message, not a real failure")
    assert "/actions/runs/53000000001\n" in issue["body"]


@pytest.mark.parametrize(
    "ref, plant", [("refs/heads/main", "false"), ("refs/heads/topic", "true")]
)
def test_any_other_dispatch_posts_nothing(github, ref, plant):
    assert github.plant(ref=ref, plant=plant).returncode == 0
    assert github.state["issues"] == [] and github.state["calls"] == []
