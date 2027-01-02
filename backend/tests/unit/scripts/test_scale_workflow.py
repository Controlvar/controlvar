# SPDX-FileCopyrightText: 2026 The Controlvar authors
# SPDX-License-Identifier: Apache-2.0
"""The scale-evidence workflow's shape (V30, C4, EMS-11, #1608).

The workflow fails loudly, needs no secrets, uploads only exact files, and
cannot bill: every job runs on ubuntu-24.04 and nothing else (a larger,
self-hosted or cloud runner is the founder's decision with its own plan). No
expression is interpolated into a script: that is
test_deploy_workflows.py's test, which covers this file too (PE-S13).
actionlint covers the syntax in the lint job.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, Iterator, List, Tuple

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[4]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "scale-evidence.yml"


def _scale_run():
    name = "scale_run_under_test"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name, REPO_ROOT / "scripts" / "scale_run.py"
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


sr = _scale_run()
#: The six published request types, in the page's order.
DEFAULT_SCENARIOS = " ".join(sr.se.SCENARIOS)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.skipif(
        not WORKFLOW.parent.is_dir(), reason="this tree has no .github/workflows"
    ),
]

#: The only runner label any job may name (EMS-11).
RUNNER = "ubuntu-24.04"
#: The only actions the workflow uses: GitHub's own.
ACTIONS = {
    "actions/checkout@v7",
    "actions/upload-artifact@v7",
    "actions/download-artifact@v8",
}
#: The two files each measure job uploads, and the merged one.
UPLOADS = {
    "measure": [
        "${{ runner.temp }}/scale-out/results.json",
        "${{ runner.temp }}/scale-out/rows.csv.gz",
    ],
    "merge": ["${{ runner.temp }}/scale-results/results.json"],
    "smoke": [
        "${{ runner.temp }}/scale-out/results.json",
        "${{ runner.temp }}/scale-out/rows.csv.gz",
    ],
    "load": [
        "${{ runner.temp }}/scale-out/load.json",
        "${{ runner.temp }}/scale-out/rows.csv.gz",
    ],
    "load-verdict": ["${{ runner.temp }}/load-verdict/verdict.json"],
}


def _load(text: str | None = None) -> Dict[str, Any]:
    document = yaml.safe_load(text if text is not None else WORKFLOW.read_text("utf-8"))
    document["on"] = document.pop(True, document.get("on"))
    return document


def _steps(document) -> Iterator[Tuple[str, Dict[str, Any]]]:
    for name, job in document["jobs"].items():
        for step in job.get("steps", []):
            yield name, step


def shape_problems(document: Dict[str, Any]) -> List[str]:
    """Everything V30 holds, each naming the job or step that breaks it."""
    problems: List[str] = []
    if document.get("permissions") != {"contents": "read"}:
        problems.append(f"workflow permissions are {document.get('permissions')}")
    if document.get("defaults") != {"run": {"shell": "bash"}}:
        problems.append(
            "the workflow's default shell is not bash: without it a pipe fails "
            "only on its last command (no pipefail)"
        )
    for name, job in document["jobs"].items():
        if job.get("runs-on") != RUNNER:
            problems.append(
                f"job '{name}' runs on {job.get('runs-on')!r}: only {RUNNER} is allowed"
            )
        allowed = (
            {"contents": "read", "actions": "read"} if name == "provenance" else None
        )
        if job.get("permissions", allowed) != allowed:
            problems.append(
                f"job '{name}' asks for permissions {job.get('permissions')}"
            )
        if "continue-on-error" in job:
            problems.append(f"job '{name}' continues on error")
        if not isinstance(job.get("timeout-minutes"), int):
            problems.append(f"job '{name}' has no timeout")
    text = yaml.safe_dump(document)
    for secret in re.findall(r"secrets\.[A-Za-z_]+", text):
        problems.append(f"uses {secret}: a fork cannot repeat this")
    for job, step in _steps(document):
        where = f"{job}: {step.get('name') or step.get('uses')}"
        if "continue-on-error" in step:
            problems.append(f"step '{where}' continues on error")
        if "shell" in step:
            problems.append(f"step '{where}' sets its own shell")
        script = step.get("run") or ""
        if re.search(r"\|\|\s*(true|:)\b|;\s*true\s*$", script, re.M):
            problems.append(f"step '{where}' swallows a failure")
        uses = step.get("uses")
        if uses and uses not in ACTIONS:
            problems.append(f"step '{where}' uses {uses}")
        if uses == "actions/checkout@v7":
            if (step.get("with") or {}).get("persist-credentials") is not False:
                problems.append(f"step '{where}' keeps the token in .git")
        if uses == "actions/upload-artifact@v7":
            options = step.get("with") or {}
            if step.get("if") != "always()":
                problems.append(f"step '{where}' uploads only on success")
            if options.get("if-no-files-found") != "error":
                problems.append(f"step '{where}' accepts uploading nothing")
            if options.get("retention-days") != 90:
                problems.append(
                    f"step '{where}' keeps its files {options.get('retention-days')} days"
                )
            paths = [
                p.strip()
                for p in str(options.get("path", "")).splitlines()
                if p.strip()
            ]
            for path in paths:
                if re.search(r"[*?\[]", path) or not path.endswith(
                    (".json", ".csv.gz")
                ):
                    problems.append(
                        f"step '{where}' uploads {path!r}, not an exact file"
                    )
                if "scale-work" in path or ".env" in path or "fixtures.json" in path:
                    problems.append(
                        f"step '{where}' uploads {path!r}, which holds secrets"
                    )
            if paths != UPLOADS.get(job):
                problems.append(f"step '{where}' uploads {paths}")
    return problems


def test_the_workflow_has_the_shape_v30_holds():
    assert shape_problems(_load()) == []


@pytest.mark.parametrize(
    "old, new, words",
    [
        (
            "runs-on: ubuntu-24.04\n    timeout-minutes: 60\n    strategy",
            "runs-on: ubuntu-latest-8-cores\n    timeout-minutes: 60\n    strategy",
            "job 'measure' runs on 'ubuntu-latest-8-cores': only ubuntu-24.04 is allowed",
        ),
        (
            "runs-on: ubuntu-24.04\n    timeout-minutes: 60\n    strategy",
            "runs-on: self-hosted\n    timeout-minutes: 60\n    strategy",
            "job 'measure' runs on 'self-hosted': only ubuntu-24.04 is allowed",
        ),
        (
            "GH_TOKEN: ${{ github.token }}",
            "GH_TOKEN: ${{ secrets.X }}",
            "uses secrets.X: a fork cannot repeat this",
        ),
        (
            "${{ runner.temp }}/scale-out/rows.csv.gz\n          if-no-files-found: error\n          retention-days: 90\n\n      - name: Take",
            "${{ runner.temp }}/scale-out/*.gz\n          if-no-files-found: error\n          retention-days: 90\n\n      - name: Take",
            "not an exact file",
        ),
        (
            "${{ runner.temp }}/scale-results/results.json\n",
            "${{ runner.temp }}/scale-results\n",
            "not an exact file",
        ),
        (
            "${{ runner.temp }}/scale-out/rows.csv.gz\n          if-no-files-found: error\n          retention-days: 90\n\n      - name: Take",
            "${{ runner.temp }}/scale-out/rows.csv.gz\n            ${{ runner.temp }}/scale-work/.env\n          if-no-files-found: error\n          retention-days: 90\n\n      - name: Take",
            "which holds secrets",
        ),
        ("defaults:\n  run:\n    shell: bash\n", "", "no pipefail"),
        (
            "permissions:\n  contents: read\n\nconcurrency",
            "permissions:\n  contents: write\n\nconcurrency",
            "workflow permissions",
        ),
        (
            "if-no-files-found: error",
            "if-no-files-found: warn",
            "accepts uploading nothing",
        ),
    ],
    ids=[
        "larger-runner",
        "self-hosted",
        "secret",
        "glob",
        "directory",
        "env-file",
        "no-pipefail",
        "write-permission",
        "no-files-ok",
    ],
)
def test_each_planted_defect_is_named(old, new, words):
    text = WORKFLOW.read_text("utf-8")
    assert old in text, old
    problems = shape_problems(_load(text.replace(old, new, 1)))
    assert any(words in problem for problem in problems), problems


def test_the_dispatch_is_six_request_types_times_three_runs_seven_at_once():
    document = _load()
    inputs = document["on"]["workflow_dispatch"]["inputs"]
    wanted = "mode scenarios repetitions image_branch load_steps"
    assert list(inputs) == wanted.split()
    assert inputs["mode"]["type"] == "choice"
    assert inputs["mode"]["options"] == ["measure", "smoke", "load"]
    assert inputs["mode"]["default"] == "measure"
    assert inputs["scenarios"]["default"] == DEFAULT_SCENARIOS
    matrix = sr.plan_matrix(
        inputs["scenarios"]["default"], inputs["repetitions"]["default"]
    )
    assert len(matrix) == 18
    measure = document["jobs"]["measure"]
    assert measure["strategy"] == {
        "fail-fast": False,
        "max-parallel": 7,
        "matrix": "${{ fromJSON(needs.plan.outputs.matrix) }}",
    }
    plan = " ".join(step.get("run", "") for step in document["jobs"]["plan"]["steps"])
    assert "scripts/scale_run.py plan" in plan
    assert measure["timeout-minutes"] == 60
    # V18 gates publication: merge needs the calibrate job to have succeeded.
    assert document["jobs"]["merge"]["needs"] == ["plan", "measure", "calibrate"]
    assert document["jobs"]["merge"]["if"] == (
        "${{ !cancelled() && needs.plan.result == 'success' "
        "&& needs.calibrate.result == 'success' }}"
    )
    assert document["jobs"]["calibrate"]["needs"] == "plan"
    calibrate = [
        step["run"]
        for step in document["jobs"]["calibrate"]["steps"]
        if "scale_run.py calibrate" in step.get("run", "")
    ]
    assert len(calibrate) == 1 and "--report-only" not in calibrate[0]


def test_the_pull_request_runs_the_smoke_and_provenance_and_never_measures():
    document = _load()
    assert document["on"]["pull_request"]["paths"] == [
        "tests/scale/**",
        "scripts/scale_stack.py",
        "scripts/scale_run.py",
        "scripts/scale_load.py",
        ".github/workflows/scale-evidence.yml",
        "docs/self-hosting/capacity.md",
        "docs/performance/scale-results/**",
    ]
    jobs = document["jobs"]
    # Only a dispatch measures; a dispatch with mode=smoke runs the smoke job
    # alone, so a branch that is never a pull request head can run it.
    assert jobs["plan"]["if"] == (
        "github.event_name == 'workflow_dispatch' && inputs.mode == 'measure'"
    )
    assert jobs["smoke"]["if"] == (
        "github.event_name == 'pull_request' || inputs.mode == 'smoke'"
    )
    assert jobs["provenance"]["if"] == "github.event_name == 'pull_request'"
    smoke = " ".join(step.get("run", "") for step in jobs["smoke"]["steps"])
    assert "--mode smoke --scenario mix" in smoke
    # A pull request reads the calibration and is never failed by it (PLAN
    # 3.9); the same step on a dispatch fails, which the V18 live tamper needs.
    calibrations = [
        step
        for step in jobs["smoke"]["steps"]
        if "scale_run.py calibrate" in step.get("run", "")
    ]
    assert len(calibrations) == 2
    (on_pull_request,) = [s for s in calibrations if "--report-only" in s["run"]]
    (on_dispatch,) = [s for s in calibrations if "--report-only" not in s["run"]]
    assert on_pull_request["if"] == "github.event_name == 'pull_request'"
    assert on_dispatch["if"] == "github.event_name != 'pull_request'"
    provenance = " ".join(step.get("run", "") for step in jobs["provenance"]["steps"])
    assert "scale_run.py provenance --base HEAD^1 --head HEAD" in provenance


def test_the_load_mode_builds_the_branch_s_commit_and_always_ends_in_a_verdict():
    document = _load()
    jobs = document["jobs"]
    assert document["on"]["workflow_dispatch"]["inputs"]["image_branch"]["default"] == (
        "main"
    )
    # Only mode=load starts it, and mode=load starts nothing else.
    assert jobs["load-plan"]["if"] == (
        "github.event_name == 'workflow_dispatch' && inputs.mode == 'load'"
    )
    method = json.loads((REPO_ROOT / "tests" / "scale" / "load.json").read_text())
    inputs = document["on"]["workflow_dispatch"]["inputs"]
    assert inputs["load_steps"]["default"].split() == list(method["steps"])
    assert inputs["repetitions"]["default"] == str(method["runs"])
    for word in ("plan", "verdict"):
        command, steps = f"scale_load.py {word} ", jobs[f"load-{word}"]["steps"]
        (step,) = [s for s in steps if command in s.get("run", "")]
        assert '--steps="$STEPS" --runs="$RUNS"' in step["run"]
        assert step["env"]["STEPS"] == "${{ inputs.load_steps }}"
        assert step["env"]["RUNS"] == "${{ inputs.repetitions }}"
    asking = [n for n, s in _steps(document) if s.get("run", "").endswith(" --load")]
    assert asking == ["load"]
    # The longest job (prepare, wait, load, an API too busy to answer), and room.
    assert jobs["load"]["timeout-minutes"] >= 12 + 15 + 11 + 5 + 15
    revision = "${{ needs.load-plan.outputs.revision }}"
    harness, source = [
        step["with"]
        for step in jobs["load"]["steps"]
        if step.get("uses") == "actions/checkout@v7"
    ]
    # The harness and its limits are the dispatched ref's; only the image's
    # source is the branch's.
    assert harness == {"persist-credentials": False}
    assert source["ref"] == revision and source["path"] == "image-source"
    (build,) = [s for s in jobs["load"]["steps"] if "docker build" in s.get("run", "")]
    assert build["env"] == {"REVISION": revision}
    assert '--build-arg GIT_COMMIT="$REVISION"' in build["run"]
    assert "scripts/scale_load.py image" in build["run"]
    # The label is only an argument: the image is the branch's because its
    # Dockerfile and its context are the branch's checkout.
    (command,) = re.findall(
        r"^docker build (.+)$", build["run"].replace("\\\n", " "), re.M
    )
    words = command.split()
    assert words[words.index("-f") + 1] == "image-source/backend/Dockerfile"
    assert words[-1] == "image-source"
    assert words.count("-f") == 1 and "--file" not in command
    names = [step.get("name") for step in jobs["load"]["steps"]]
    assert names.index(build["name"]) < names.index("Start the harness's own stack")
    # A failed or missing run reaches the verdict, which fails on it.
    verdict = jobs["load-verdict"]
    assert verdict["needs"] == ["load-plan", "load"]
    assert verdict["if"] == (
        "${{ !cancelled() && needs.load-plan.result == 'success' }}"
    )
    runs = [step["run"] for step in verdict["steps"] if "run" in step]
    assert len(runs) == 1 and "scripts/scale_load.py verdict" in runs[0]
    # Nothing of it can be taken for the published results.
    names = {
        step["with"]["name"]
        for job in ("load", "load-verdict")
        for step in jobs[job]["steps"]
        if step.get("uses") == "actions/upload-artifact@v7"
    }
    assert all(name.startswith("load-") for name in names), names


def test_the_log_step_prints_no_setting_and_never_fails(tmp_path):
    """Its own script: each command and k6's log give the env file, and fail."""
    *_, step, down = _load()["jobs"]["load"]["steps"]
    assert "stack.py down" in down["run"] and step["if"] == "always()"
    env, log = tmp_path / "scale-work" / ".env", tmp_path / "scale-out/step/k6.log"
    for file in (env, log):
        file.parent.mkdir(parents=True)
        file.write_text("CONTROLVAR_SCALE_PROJECT=controlvar-scale\nA=+/\nB=x+/x\nC=\n")
    for name in ("docker", "sudo", "timeout"):
        (tmp_path / name).write_text(f"#!/bin/sh\ncat {log}; cat {log} >&2; exit 1\n")
        (tmp_path / name).chmod(0o755)
    path = f"{tmp_path}:{Path(sys.executable).parent}:/usr/bin:/bin"
    given = {"PATH": path, "RUNNER_TEMP": str(tmp_path)}
    for count in (10, 0):  # the second time, without the env file
        done = sr.ss.run_process(["bash", "-ec", step["run"]], given, b"")
        assert (done.returncode, done.stdout.count(b"| B=***\n")) == (0, count), done
        assert b"+/" not in done.stdout and b"controlvar-scale" not in done.stdout
        env.unlink(missing_ok=True)


def test_the_results_artifact_is_the_one_verify_downloads():
    merge = sr.se
    uploads = [
        step
        for name, step in _steps(_load())
        if name == "merge" and step.get("uses") == "actions/upload-artifact@v7"
    ]
    (upload,) = uploads
    assert upload["with"]["name"] == merge.RESULTS_ARTIFACT
    assert upload["with"]["path"].endswith("/" + merge.RESULTS_FILE)


def _run_merge_step(tmp_path: Path, layout: List[str]) -> Tuple[int, str, List[str]]:
    """Run the merge step's own script on a layout of downloaded artifacts.

    Stubbed: only ``python3`` (a script that records the files it was given),
    because the real merge needs full measured results. The glob, the
    emptiness check and the error message are the workflow's own.
    """
    import subprocess

    (step,) = [
        s
        for name, s in _steps(_load())
        if name == "merge" and s.get("name") == "Merge the jobs into one results file"
    ]
    runner_temp = tmp_path / "runner"
    for rel in layout:
        target = runner_temp / "scale-jobs" / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("{}", "utf-8")
    (runner_temp / "scale-jobs").mkdir(parents=True, exist_ok=True)
    work = tmp_path / "work"
    stub_dir = tmp_path / "bin"
    stub_dir.mkdir()
    (work / "tests" / "scale").mkdir(parents=True)
    record = tmp_path / "args.txt"
    stub = stub_dir / "python3"
    stub.write_text('#!/bin/bash\nprintf "%s\\n" "$@" > "$RECORD"\n', "utf-8")
    stub.chmod(0o755)
    env = {
        "PATH": f"{stub_dir}:/usr/bin:/bin",
        "RUNNER_TEMP": str(runner_temp),
        "RECORD": str(record),
    }
    done = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )
    args = record.read_text("utf-8").splitlines() if record.exists() else []
    return done.returncode, done.stdout + done.stderr, args


@pytest.mark.regression
def test_merge_finds_the_results_of_a_single_job_run(tmp_path):
    # download-artifact@v8 puts ONE matching artifact straight into the path
    code, out, args = _run_merge_step(tmp_path, ["results.json"])
    assert code == 0, out
    assert [a for a in args if a.endswith("results.json")][:-1] == [
        str(tmp_path / "runner" / "scale-jobs" / "results.json")
    ]


@pytest.mark.regression
def test_merge_finds_the_results_of_a_many_job_run(tmp_path):
    code, out, args = _run_merge_step(
        tmp_path, ["scale-job-1/results.json", "scale-job-2/results.json"]
    )
    assert code == 0, out
    base = tmp_path / "runner" / "scale-jobs"
    assert str(base / "scale-job-1" / "results.json") in args
    assert str(base / "scale-job-2" / "results.json") in args


@pytest.mark.regression
def test_merge_with_no_results_file_fails_loudly(tmp_path):
    code, out, args = _run_merge_step(tmp_path, [])
    assert code == 1
    assert "no measure job produced a results file" in out
    assert args == []


def test_concurrency_is_per_pull_request_or_per_run():
    assert _load()["concurrency"] == {
        "group": "scale-evidence-${{ github.event.pull_request.number || github.run_id }}",
        "cancel-in-progress": True,
    }
