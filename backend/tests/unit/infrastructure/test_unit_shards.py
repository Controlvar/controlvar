"""A pull request's unit tests run in shards, and `Unit Tests` proves they ran it all (#2771).

As one job, ``Unit Tests`` took 73 to 139 minutes. It now runs as
``unit-shard``, a matrix of four jobs named ``Unit Tests (shard N)``, and
``unit-tests``, the required check ``Unit Tests``, is their summary. Each way
this can be green over less than the single job proved is pinned here:

* a matrix that is not a typed list ``1..n``, a total typed beside it, or
  ``fail-fast``; ``continue-on-error`` on a shard or a step;
* a session that runs fewer directories, or stops at its first failure;
* the Lambda tests, or the line that prints jq's version, run nowhere, or in
  every shard;
* an upload that is not unique to the shard or not ``always()``, or a download
  that misses one;
* a summary that can skip, accepts more than ``success``, or whose checkers are
  piped, narrowed, or read fewer reports than there are shards.

The summary's three scripts are run here as the runner runs them, over
``toJSON(needs)`` shapes and over reports written by real pytest sessions, laid
out as download-artifact writes them. ``test_docs_only_gate.py`` pins every
step's condition and ``test_ci_classification.py`` every job's.
"""

from __future__ import annotations

import fnmatch
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Sequence

import pytest

from backend.tests.shard import ENV_REPORT, ENV_SHARD
from backend.tests.unit.infrastructure import _workflow_graph as wg
from backend.tests.unit.infrastructure.test_check_junit_skips import UNIT_SCOPES
from backend.tests.unit.infrastructure.test_core_build_shards import (
    _run_step,
    _step,
    _steps,
    _tokens,
    _uploads,
)

pytestmark = [pytest.mark.unit, pytest.mark.regression]

#: A distribution that does not ship the workflows has nothing here to check.
if not (wg.WORKFLOWS / "pr-qa-gate.yml").is_file():
    pytest.skip("this tree has no .github/workflows", allow_module_level=True)

REPO_ROOT = wg.REPO_ROOT
SHARD_JOB = "unit-shard"
SUMMARY = "unit-tests"
SHARDS = [1, 2, 3, 4]
SUITES = (
    "backend/tests/unit/",
    "backend/tests/realistic/",
    "backend/tests/installer_sweeps/",
)
#: The three as one session's `suite`: no trailing slash, sorted.
SUITE = "backend/tests/installer_sweeps backend/tests/realistic backend/tests/unit"
SUITE_STEP = "Run unit tests"
JQ_STEP = "The jq these tests run with"
LAMBDA_STEP = "Run Lambda tests"
UPLOAD_STEP = "Upload the shard reports"
DOWNLOAD_STEP = "Collect the shard reports"
RESULTS_STEP = "Every job passed"
CHECKER_STEP = "Every test ran in exactly one shard"
SKIPS_STEP = "No required test was skipped"
ARTIFACT = "unit-shard-report-${{ matrix.shard }}"
LAMBDA_RUN = """\
for d in backend/lambda/event_processor backend/lambda/feature_flag_evaluation backend/lambda/shared; do
  python -m pytest "$d" -p no:cov -q --tb=short || exit 1
done
"""


def _jobs() -> Dict[str, Any]:
    return wg.load(wg.WORKFLOWS / "pr-qa-gate.yml")["jobs"]


# ---------------------------------------------------------------------------
# The shards
# ---------------------------------------------------------------------------


def test_the_shards_are_a_static_matrix_that_does_not_fail_fast():
    """A typed list 1..n and nothing else, so a repeated number fails here
    (and, in CI, leaves a shard with no report); one red shard cancels no
    other. None reports the required name."""
    job = _jobs()[SHARD_JOB]
    strategy = job.get("strategy") or {}
    assert strategy.get("fail-fast") is False, strategy
    assert strategy.get("matrix") == {"shard": SHARDS}, strategy
    assert SHARDS == list(range(1, len(SHARDS) + 1))
    assert job.get("name") == "Unit Tests (shard ${{ matrix.shard }})"


def test_a_shard_has_75_minutes():
    """1.6 times the slowest of 32 jobs running the same pieces for
    rc-evidence.yml (46.6 minutes). A part over 60 adds a part to the matrix,
    not minutes here."""
    assert _jobs()[SHARD_JOB].get("timeout-minutes") == 75


def test_no_shard_can_pass_a_failure():
    assert "continue-on-error" not in _jobs()[SHARD_JOB]
    for step in _steps(SHARD_JOB):
        assert "continue-on-error" not in step, step.get("name") or step.get("uses")


@pytest.mark.parametrize("name", [SHARD_JOB, SUMMARY])
def test_no_job_tests_another_commit_or_swallows_a_status(name):
    """A checkout with a `ref` tests that commit, not the pull request; a
    `shell` on a step, or as a default, can drop a command's exit status."""
    workflow = wg.load(wg.WORKFLOWS / "pr-qa-gate.yml")
    job = workflow["jobs"][name]
    assert "defaults" not in workflow
    assert "defaults" not in job
    for step in _steps(name):
        assert "shell" not in step, step.get("name")
    checkouts = [
        s for s in _steps(name) if s.get("uses", "").startswith("actions/checkout@")
    ]
    assert len(checkouts) == 1
    assert "with" not in checkouts[0]


def test_a_shard_runs_the_single_job_s_session_without_x():
    """The three directories in one session, as the single job ran them, less
    `-x`: a part that stopped at its first failure would leave the rest
    unproven. The command is compared whole, so nothing swallows its status."""
    step = _step(SHARD_JOB, SUITE_STEP)
    assert _tokens(step["run"]) == [
        "python",
        "-m",
        "pytest",
        *SUITES,
        "-p",
        "no:cov",
        "-q",
        "--tb=short",
        "--junitxml=$RUNNER_TEMP/unit-junit-${{ matrix.shard }}.xml",
    ]
    assert step["env"] == {
        "APP_ENV": "test",
        "TESTING": "true",
        "POSTGRES_HOST": "localhost",
        "POSTGRES_PORT": 5432,
        "POSTGRES_DB": "experimentation",
        "POSTGRES_USER": "postgres",
        "POSTGRES_PASSWORD": "postgres",
        ENV_SHARD: "${{ matrix.shard }}/${{ strategy.job-total }}",
        ENV_REPORT: "${{ runner.temp }}/shard-unit-${{ matrix.shard }}.json",
    }
    assert _jobs()[SHARD_JOB]["services"] == _jobs()["module-tests"]["services"]


def test_the_shard_variables_are_on_the_suite_step_alone():
    """In the job's or the workflow's env they would slice the Lambda sessions
    too, whose reports nothing checks."""
    workflow = wg.load(wg.WORKFLOWS / "pr-qa-gate.yml")
    scopes = [workflow, _jobs()[SHARD_JOB], _jobs()[SUMMARY]]
    scopes += [s for s in _steps(SHARD_JOB) if s.get("name") != SUITE_STEP]
    scopes += _steps(SUMMARY)
    for scope in scopes:
        assert not {k for k in scope.get("env") or {} if k.startswith(ENV_SHARD)}
        assert ENV_SHARD not in str(scope.get("run", "")), scope.get("name")


@pytest.mark.parametrize(
    "name, run", [(JQ_STEP, "jq --version"), (LAMBDA_STEP, LAMBDA_RUN.strip())]
)
def test_the_jq_line_and_the_lambda_tests_run_once(name, run):
    """In shard 1, which the matrix has exactly once (above), and with the
    single job's script. Their conditions are in test_docs_only_gate.py."""
    step = _step(SHARD_JOB, name)
    assert step["run"].strip() == run
    assert step["if"] == (
        "needs.changes.outputs.docs_only != 'true' && matrix.shard == 1"
    )
    assert _jobs()[SHARD_JOB]["strategy"]["matrix"]["shard"].count(1) == 1


def test_only_these_steps_differ_between_the_shards():
    reading = [
        step.get("name") or step.get("uses")
        for step in _steps(SHARD_JOB)
        if "matrix." in json.dumps(step)
    ]
    assert reading == [JQ_STEP, SUITE_STEP, LAMBDA_STEP, UPLOAD_STEP], reading


def test_the_upload_is_unique_overwritable_and_always():
    """Both reports of the session, under a name of the shard's own."""
    (upload,) = _uploads(SHARD_JOB)
    assert upload["name"] == UPLOAD_STEP
    assert upload["if"] == (
        "${{ always() && needs.changes.outputs.docs_only != 'true' }}"
    )
    with_ = dict(upload["with"])
    assert with_.pop("path").split("\n") == [
        _step(SHARD_JOB, SUITE_STEP)["env"][ENV_REPORT],
        "${{ runner.temp }}/unit-junit-${{ matrix.shard }}.xml",
        "",
    ]
    assert with_ == {
        "name": ARTIFACT,
        "if-no-files-found": "warn",
        "overwrite": True,
        "retention-days": 7,
    }


# ---------------------------------------------------------------------------
# The summary
# ---------------------------------------------------------------------------


def test_the_summary_is_the_required_check_after_every_shard():
    """`if:` exactly `always()`: without it a failed shard skips the summary,
    and branch protection accepts a skipped check."""
    summary = _jobs()[SUMMARY]
    assert summary.get("name") == "Unit Tests"
    assert summary["name"] in wg.required_checks()
    assert "strategy" not in summary
    assert wg.needs_of(summary) == ["changes", SHARD_JOB]
    assert summary.get("if") == "${{ always() }}"


def test_the_summary_downloads_what_the_shards_upload():
    """Every shard's artifact and no other of the workflow."""
    with_ = _step(SUMMARY, DOWNLOAD_STEP)["with"]
    names = {
        str(u["with"]["name"]).replace("${{ matrix.shard }}", str(i))
        for job_id in _jobs()
        for u in _uploads(job_id)
        for i in range(1, 10)
    }
    matched = {n for n in names if fnmatch.fnmatchcase(n, with_["pattern"])}
    assert matched == {f"unit-shard-report-{i}" for i in range(1, 10)}
    assert with_["path"] == "${{ runner.temp }}/shard-reports"
    assert "merge-multiple" not in with_


def test_the_checkers_have_their_exact_arguments():
    """The skip checker's are in test_check_junit_skips.py. Neither is piped:
    a pipe's last command would set the status."""
    assert _tokens(_step(SUMMARY, CHECKER_STEP)["run"]) == [
        "python3",
        "scripts/check_test_shards.py",
        "--suite",
        SUITE,
        "--only-suites",
        "--github-annotations",
        "--any-skip",
        SUITE,
        "--allow-disabled-plugin",
        f"{SUITE}=cov",
        "$RUNNER_TEMP/shard-reports",
    ]
    for name in (CHECKER_STEP, SKIPS_STEP):
        assert "|" not in _step(SUMMARY, name)["run"]


def test_the_docs_only_reasons_say_what_ran():
    assert _step(SHARD_JOB, "Docs-only change")["run"].strip() == (
        'echo "docs-only change: this shard runs no test; core-build runs the '
        'tests that pin docs/ content."'
    )
    assert _step(SUMMARY, "Docs-only change")["run"].strip() == (
        'echo "docs-only change: the Unit Tests (shard N) jobs run no test; '
        'core-build runs the tests that pin docs/ content."'
    )


# The summary's three scripts, run as the runner runs them.


def _needs(shards: str, changes: str = "success", docs_only: str = "false") -> str:
    return json.dumps(
        {
            "changes": {"result": changes, "outputs": {"docs_only": docs_only}},
            SHARD_JOB: {"result": shards, "outputs": {}},
        }
    )


@pytest.mark.parametrize(
    "results, ok",
    [
        (_needs("success"), True),
        (_needs("success", docs_only="true"), True),
        (_needs("failure"), False),
        (_needs("cancelled"), False),  # a hand cancel, and a timed-out shard
        (_needs("skipped"), False),
        (_needs("skipped", docs_only="true"), False),
        (_needs("success", changes="failure"), False),  # a failed classifier
        (_needs("success", changes="failure", docs_only="true"), False),
        ("{}", False),
    ],
    ids=[
        "success",
        "docs-only",
        "failure",
        "cancelled",
        "skipped",
        "skipped-docs-only",
        "classifier-failed",
        "classifier-failed-after-writing",
        "empty",
    ],
)
def test_the_results_step_accepts_only_success(tmp_path, results, ok):
    done = _run_step(_step(SUMMARY, RESULTS_STEP), tmp_path, {"RESULTS": results})
    assert (done.returncode == 0) is ok, done.stdout + done.stderr
    if not ok and results != "{}":
        assert "::error::" in done.stdout, done.stdout


#: One file in each place that may skip nothing, and one (`core`) that may.
TREE = """\
import os

import pytest

{module_skip}
@pytest.mark.parametrize("n", range({count}))
def test_plain(n):
    pass


def test_may_be_told_to():
    asked = os.environ.get("FIXTURE_" + {place!r}, "")
    if asked == "skip":
        pytest.skip("planted")
    assert asked != "fail"
"""
SMALL = "backend/tests/unit/services/test_email_notifier_tls"
CORE = "backend/tests/unit/core"
#: The module that can skip itself while it is collected.
MODULE_SKIP = "backend/tests/unit/docs"
MODULE_SKIP_CODE = """\
if os.environ.get("FIXTURE_MODULE") == "skip":
    pytest.skip("planted at collection", allow_module_level=True)
"""


def _place(scope: str) -> str:
    return scope.rsplit("/", 1)[1].upper()


def _shard_reports(
    tmp_path: Path,
    env: Dict[str, str] | None = None,
    shards: Sequence[int] = SHARDS,
    extra: Dict[int, List[str]] | None = None,
) -> Path:
    """One real session per number in *shards* over the three directories, with
    the step's options and *extra* ones for a shard, its two reports laid out as
    the artifact. A repeated number gives one artifact, as in CI: the second
    upload has the first's name and overwrites it."""
    root = tmp_path / "tree"
    for scope in (*UNIT_SCOPES, CORE):
        file = root / (f"{scope}.py" if scope == SMALL else f"{scope}/test_tree.py")
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(
            TREE.format(
                count=1 if scope == SMALL else 20,
                place=_place(scope),
                module_skip=MODULE_SKIP_CODE if scope == MODULE_SKIP else "",
            ),
            encoding="utf-8",
        )
    temp = tmp_path / "runner-temp"
    sessions = []
    for i in sorted(set(shards)):
        out = temp / "shard-reports" / f"unit-shard-report-{i}"
        out.mkdir(parents=True)
        child = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith((ENV_SHARD, "FIXTURE_")) and k != "PYTEST_ADDOPTS"
        }
        child.update(
            {
                "PYTHONPATH": str(REPO_ROOT),
                ENV_SHARD: f"{i}/{len(SHARDS)}",
                ENV_REPORT: str(out / f"shard-unit-{i}.json"),
                **(env or {}),
            }
        )
        command = [sys.executable, "-m", "pytest", "-p", "backend.tests.shard"]
        command += ["-p", "no:cov", "-c", os.devnull, "--rootdir", str(root)]
        # No __init__.py in the tree: a `backend` package there would hide ours.
        command += ["--import-mode=importlib"]
        command += ["-o", f"cache_dir={tmp_path / f'cache-{i}'}", "-q", *SUITES]
        command += [f"--junitxml={out / f'unit-junit-{i}.xml'}"]
        command += (extra or {}).get(i, [])
        sessions.append(
            subprocess.Popen(
                command,
                cwd=root,
                env=child,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
        )
    for session in sessions:
        output, _ = session.communicate(timeout=120)
        assert session.returncode in (0, 1), output
    return temp


def _check(tmp_path: Path, step: str, temp: Path) -> subprocess.CompletedProcess:
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    if not (work / "scripts").exists():
        (work / "scripts").symlink_to(REPO_ROOT / "scripts")
    return _run_step(_step(SUMMARY, step), work, {"RUNNER_TEMP": str(temp)})


#: 21 tests in each of seven directories and core, and two in the small module.
COLLECTED = 21 * 8 + 2


def test_the_checkers_pass_four_real_shards(tmp_path):
    """Including a skip outside the eight places, and a module with two tests
    (so at least two of the four shards hold none of it)."""
    temp = _shard_reports(tmp_path, {f"FIXTURE_{_place(CORE)}": "skip"})
    proof = _check(tmp_path, CHECKER_STEP, temp)
    assert proof.returncode == 0, proof.stdout + proof.stderr
    assert f"{SUITE}: 4 shards, {COLLECTED} collected, each ran exactly once" in (
        proof.stdout
    )
    skips = _check(tmp_path, SKIPS_STEP, temp)
    assert skips.returncode == 0, skips.stdout + skips.stderr


def test_a_skip_in_a_must_run_place_is_refused(tmp_path):
    """One planted in each of the eight: every one is named. The shard checker
    allows them, so the skip checker is what refuses."""
    skips = {f"FIXTURE_{_place(scope)}": "skip" for scope in UNIT_SCOPES}
    temp = _shard_reports(tmp_path, skips)
    assert _check(tmp_path, CHECKER_STEP, temp).returncode == 0
    done = _check(tmp_path, SKIPS_STEP, temp)
    assert done.returncode == 1, done.stdout + done.stderr
    for scope in UNIT_SCOPES:
        module = scope.replace("/", ".") + ("" if scope == SMALL else ".test_tree")
        assert f"  {module}::test_may_be_told_to was skipped: planted" in done.stdout


def test_a_module_that_skips_itself_at_collection_is_refused(tmp_path):
    """No shard collects its tests, so every shard agrees and the shard checker
    is green: the JUnit reports are what shows it."""
    temp = _shard_reports(tmp_path, {"FIXTURE_MODULE": "skip"})
    assert _check(tmp_path, CHECKER_STEP, temp).returncode == 0
    done = _check(tmp_path, SKIPS_STEP, temp)
    assert done.returncode == 1, done.stdout + done.stderr
    assert "backend.tests.unit.docs.test_tree was skipped" in done.stdout


def test_a_repeated_shard_number_is_refused(tmp_path):
    temp = _shard_reports(tmp_path, shards=[1, 2, 3, 3])
    proof = _check(tmp_path, CHECKER_STEP, temp)
    assert proof.returncode == 1, proof.stdout + proof.stderr
    assert "shard(s) [4] of 4 have no report" in proof.stdout
    skips = _check(tmp_path, SKIPS_STEP, temp)
    assert skips.returncode == 2, skips.stdout + skips.stderr
    assert "3 JUnit report(s)" in skips.stdout


def test_a_missing_report_is_refused(tmp_path):
    """Either of a shard's two: each checker notices its own."""
    temp = _shard_reports(tmp_path)
    artifact = temp / "shard-reports" / "unit-shard-report-3"
    for name, step in (("*.json", CHECKER_STEP), ("*.xml", SKIPS_STEP)):
        assert _check(tmp_path, step, temp).returncode == 0
        (report,) = artifact.glob(name)
        report.unlink()
        done = _check(tmp_path, step, temp)
        assert done.returncode != 0, done.stdout + done.stderr
        assert "::error::" in done.stdout


@pytest.mark.parametrize("step", [CHECKER_STEP, SKIPS_STEP])
def test_no_report_at_all_is_refused(tmp_path, step):
    """What a download that found nothing leaves: no directory, or an empty one."""
    temp = tmp_path / "runner-temp"
    temp.mkdir()
    assert _check(tmp_path, step, temp).returncode != 0
    (temp / "shard-reports").mkdir()
    assert _check(tmp_path, step, temp).returncode != 0


def test_a_deselected_test_is_refused(tmp_path):
    node = f"{CORE}/test_tree.py::test_plain[0]"
    temp = _shard_reports(tmp_path, extra={2: ["--deselect", node]})
    done = _check(tmp_path, CHECKER_STEP, temp)
    assert done.returncode == 1, done.stdout + done.stderr
    assert "narrowed by deselect=" in done.stdout


def test_a_failed_test_is_named(tmp_path):
    temp = _shard_reports(tmp_path, {f"FIXTURE_{_place(CORE)}": "fail"})
    done = _check(tmp_path, CHECKER_STEP, temp)
    assert done.returncode == 1, done.stdout + done.stderr
    node = f"{CORE}/test_tree.py::test_may_be_told_to"
    assert any(
        line.startswith("::error::") and node in line
        for line in done.stdout.splitlines()
    ), done.stdout
