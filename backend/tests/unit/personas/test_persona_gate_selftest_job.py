"""nightly-qa.yml's persona-gate-selftest job: scheduled, reading no secret, and run the way the gate needs.

The job runs every planted session directory under
tests/personas/agent/selftest/ through the candidate gate on a stack.sh stack
(tests/personas/agent/selftest/run_selftest.py). Pinned here, per pull request:

* it runs on the nightly schedule, not only on dispatch: the workflow has a
  cron and the job no condition (that it is among the issue job's ``needs``
  is test_nightly_workflow.py's ``test_the_issue_job_needs_every_other_job``);
* it reads no secret and no token: the selftest needs neither;
* it sets the four stack variables itself (stack.sh and reproduce.py have no
  defaults), installs the browser before the selftest step (stack.sh installs
  nothing), and ends with the selftest;
* it takes nothing another run made: no cache (no ``cache`` on a setup step,
  no cache action), no artifact uploaded or downloaded, and the workflow has
  no dispatch inputs and no ``workflow_run`` trigger.

This proves the job is scheduled, not that a night ran. Reads one file.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest

from backend.tests.unit.infrastructure.test_docs_only_gate import _load

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]
NIGHTLY = REPO_ROOT / ".github" / "workflows" / "nightly-qa.yml"
JOB = "persona-gate-selftest"
RUN = 'python tests/personas/agent/selftest/run_selftest.py --out "$RUNNER_TEMP/gate-selftest"'
VARIABLES = (
    "PLAYWRIGHT_API_URL",
    "PLAYWRIGHT_BASE_URL",
    "PLAYWRIGHT_PORT",
    "POSTGRES_PORT",
)


def schedule_problems(workflow: dict[str, Any]) -> list[str]:
    """Why the selftest would not run on the nightly schedule."""
    triggers = workflow.get(True) or {}
    problems = []
    if not [
        s
        for s in triggers.get("schedule") or []
        if isinstance(s, dict) and s.get("cron")
    ]:
        problems.append("not scheduled: nightly-qa.yml has no cron")
    if "workflow_dispatch" not in triggers:
        problems.append("not scheduled: nightly-qa.yml cannot be dispatched")
    job = (workflow.get("jobs") or {}).get(JOB)
    if job is None:
        return [*problems, f"not scheduled: no {JOB} job"]
    if "if" in job:
        problems.append(f"not scheduled: the job runs only if {job['if']}")
    return problems


def job_problems(job: dict[str, Any]) -> list[str]:
    """Why the job would not run the selftest without secrets, on its own stack variables."""
    problems = []
    text = repr(job)
    if "secrets." in text or "github.token" in text:
        problems.append("the selftest job reads a secret or a token")
    env = job.get("env") or {}
    for name in VARIABLES:
        if not env.get(name):
            problems.append(f"the job does not set {name}")
    names = [s.get("name") for s in job.get("steps", [])]
    steps = job.get("steps") or [{}]
    if steps[-1].get("run") != RUN:
        problems.append("the job does not end with the selftest")
    if "Install Playwright browsers" not in names:
        problems.append("the job installs no browser")
    elif names.index("Install Playwright browsers") > len(names) - 2:
        problems.append("the browser is installed after the selftest")
    if "Build the dashboard (static export)" not in names:
        problems.append("the job builds no dashboard export")
    return problems


#: Actions that carry files from one run into another.
_CARRIERS = ("actions/cache", "actions/upload-artifact", "actions/download-artifact")


def isolation_problems(workflow: dict[str, Any]) -> list[str]:
    """Why the selftest could take in something another run made."""
    problems = []
    triggers = workflow.get(True) or {}
    dispatch = triggers.get("workflow_dispatch")
    if isinstance(dispatch, dict) and dispatch.get("inputs"):
        problems.append("the selftest takes inputs: workflow_dispatch has inputs")
    if "workflow_run" in triggers:
        problems.append("the selftest takes inputs: a workflow_run trigger")
    job = (workflow.get("jobs") or {}).get(JOB) or {}
    for step in job.get("steps") or []:
        uses = str(step.get("uses", ""))
        label = step.get("name") or uses
        if uses.startswith(_CARRIERS):
            problems.append(f"the selftest job carries files between runs: {uses}")
        if "cache" in (step.get("with") or {}):
            problems.append(f"the selftest job restores a cache: {label}")
    return problems


def test_the_selftest_runs_on_the_nightly_schedule():
    assert schedule_problems(_load(NIGHTLY)) == []


@pytest.mark.parametrize(
    ("plant", "expected"),
    [
        (
            lambda w: w[True].pop("schedule"),
            "not scheduled: nightly-qa.yml has no cron",
        ),
        (
            lambda w: w[True].update({"schedule": [{}]}),
            "not scheduled: nightly-qa.yml has no cron",
        ),
        (
            lambda w: w["jobs"][JOB].update(
                {"if": "github.event_name == 'workflow_dispatch'"}
            ),
            "not scheduled: the job runs only if github.event_name == 'workflow_dispatch'",
        ),
        (lambda w: w["jobs"].pop(JOB), f"not scheduled: no {JOB} job"),
    ],
)
def test_a_selftest_left_off_the_schedule_is_refused(plant, expected):
    workflow = copy.deepcopy(_load(NIGHTLY))
    plant(workflow)
    assert expected in schedule_problems(workflow)


def test_the_job_reads_no_secret_and_sets_its_own_stack():
    assert job_problems(_load(NIGHTLY)["jobs"][JOB]) == []


@pytest.mark.parametrize(
    ("plant", "expected"),
    [
        (
            lambda j: j["env"].update({"TOKEN": "${{ secrets.ANY }}"}),
            "the selftest job reads a secret or a token",
        ),
        (
            lambda j: j["env"].pop("PLAYWRIGHT_API_URL"),
            "the job does not set PLAYWRIGHT_API_URL",
        ),
        (lambda j: j["env"].pop("POSTGRES_PORT"), "the job does not set POSTGRES_PORT"),
        (
            lambda j: j["steps"].append({"name": "Done", "run": "true"}),
            "the job does not end with the selftest",
        ),
        (
            lambda j: j["steps"].insert(
                len(j["steps"]),
                j["steps"].pop(
                    [s.get("name") for s in j["steps"]].index(
                        "Install Playwright browsers"
                    )
                ),
            ),
            "the browser is installed after the selftest",
        ),
    ],
)
def test_each_way_the_job_could_drift_is_refused(plant, expected):
    job = copy.deepcopy(_load(NIGHTLY)["jobs"][JOB])
    plant(job)
    assert expected in job_problems(job)


def test_the_selftest_takes_no_cache_no_artifact_and_no_input():
    assert isolation_problems(_load(NIGHTLY)) == []


def _step(workflow: dict[str, Any], name: str) -> dict[str, Any]:
    (step,) = [s for s in workflow["jobs"][JOB]["steps"] if s.get("name") == name]
    return step


@pytest.mark.parametrize(
    ("plant", "expected"),
    [
        (
            lambda w: _step(w, "Set up Python")["with"].update({"cache": "pip"}),
            "the selftest job restores a cache: Set up Python",
        ),
        (
            lambda w: _step(w, "Set up Node.js")["with"].update({"cache": "npm"}),
            "the selftest job restores a cache: Set up Node.js",
        ),
        (
            lambda w: w["jobs"][JOB]["steps"].insert(
                1, {"uses": "actions/cache@v5", "with": {"path": "x", "key": "k"}}
            ),
            "the selftest job carries files between runs: actions/cache@v5",
        ),
        (
            lambda w: w["jobs"][JOB]["steps"].insert(
                1, {"uses": "actions/download-artifact@v7", "with": {"name": "s"}}
            ),
            "the selftest job carries files between runs: actions/download-artifact@v7",
        ),
        (
            lambda w: w["jobs"][JOB]["steps"].append(
                {"uses": "actions/upload-artifact@v7", "with": {"name": "s"}}
            ),
            "the selftest job carries files between runs: actions/upload-artifact@v7",
        ),
        (
            lambda w: w[True].update(
                {"workflow_dispatch": {"inputs": {"session": {"type": "string"}}}}
            ),
            "the selftest takes inputs: workflow_dispatch has inputs",
        ),
        (
            lambda w: w[True].update({"workflow_run": {"workflows": ["x"]}}),
            "the selftest takes inputs: a workflow_run trigger",
        ),
    ],
)
def test_each_way_the_selftest_could_take_in_another_run_s_files_is_refused(
    plant, expected
):
    workflow = copy.deepcopy(_load(NIGHTLY))
    plant(workflow)
    assert expected in isolation_problems(workflow)
