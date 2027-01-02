"""``rc-evidence.yml`` is started by hand at a release tag, starts nothing,
and runs exactly the suites ``scripts/rc_evidence.py`` expects (#1142).

Pinned, because the verifier's PASS is only as good as these:

* the one trigger is ``workflow_dispatch``, whose one input is the
  ``dispositions`` string;
* ``permissions: {contents: read}`` at the top; the suites jobs, which install
  packages, hold ``contents: read`` only; the verify job adds ``actions:
  read`` (the runs and artifacts it judges). Nothing anywhere holds a write
  (``actions: write`` would let a job dispatch or re-run the runs it judges);
* every job starts by refusing a ref that is not a ``vX.Y.Z`` tag, as a step
  that fails, so a dispatch elsewhere is red, never skipped;
* the python-suites matrix is ``SUITES``' pytest ones, each leg installing
  what its pull request job does (pytest only for sdk/python's suite and the
  SDK contract tests, the latter with the PR job's Node.js for the published
  JS evaluators and then the check that every published one is pinned;
  Node.js beside backend/requirements.txt for the
  CDK stack tests, with --import-mode=importlib; for the chart's render
  tests, chart.yml's pinned helm, EXPERIMENTLY_CHART_TESTS=1 and its no-skip
  check, with unit leaving their tree to it), and the jest-suites matrix its
  jest ones, each in its npm project (their reports written as JUnit); the
  browser-suites job its Playwright one, on the stack pr-qa-gate.yml's Browser
  E2E builds (its services, job env and setup steps, by name, with the same
  run and env, in its order, every step of it that installs packages among
  them), without caches, with one ``--suite`` step after
  the fixtures in place of that job's run and count steps; the Playwright
  projects table is frontend/playwright.config.ts's; every
  session names trees that exist, and ignores only trees under its roots,
  which ``suite_of`` reads;
  unit and integration are a leg per shard (``LEGS``, #1895), every
  integration shard set up as integration-tests.yml's are, no job naming a
  shard variable, and the shard check holding integration's skips as
  integration-tests.yml does;
  each runs ``--suite`` and uploads its reports as the artifact the verifier
  downloads, for 90 days; the verify job runs after every leg (``always()``),
  reads them, never ``--staging`` or ``--registry``, and keeps its record for
  90 days;
* every demo app's jest and simulator tests, and both published SDKs' trees,
  are run by a suite;
* no script holds an expression: inputs reach the shell through ``env``;
* every name the verifier matches on another workflow is a name there: the
  required and allowed-to-skip jobs, the 16 SDKs, the verdicts artifacts, and
  sdk-release.yml's jobs; and what sdk-release.yml's build jobs print as their
  record is what the verifier reads back from their logs.

Each permission rule is also planted against the real workflow below, so a rule
that stops firing fails here.
"""

from __future__ import annotations

import ast
import copy
import hashlib
import importlib.util
import re
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.tests.unit.infrastructure.test_docs_only_gate import _load

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
WORKFLOW = WORKFLOWS / "rc-evidence.yml"

if not WORKFLOW.is_file():
    pytest.skip("this tree has no .github/workflows", allow_module_level=True)


def _script():
    spec = importlib.util.spec_from_file_location(
        "rc_evidence_for_workflow_test", REPO_ROOT / "scripts" / "rc_evidence.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


rc = _script()

TAG_LINE = "if ! printf '%s\\n' \"$REF\" | grep -Eqx 'refs/tags/v[0-9]+\\.[0-9]+\\.[0-9]+'; then"
SUITE_RUN = (
    'python scripts/rc_evidence.py --suite "$SUITE" --junit-dir "$RUNNER_TEMP/junit"'
)
VERIFY_RUN = (
    'python3 scripts/rc_evidence.py "$TAG" --junit "$RUNNER_TEMP/junit"'
    ' --this-run "$RUN_ID" --dispositions "$DISPOSITIONS"'
    ' --out "$RUNNER_TEMP/rc-evidence"'
)
JOB_PERMISSIONS = {
    "python-suites": {"contents": "read"},
    "jest-suites": {"contents": "read"},
    "browser-suites": {"contents": "read"},
    "verify": {"contents": "read", "actions": "read"},
}


@pytest.fixture(scope="module")
def doc() -> Dict[str, Any]:
    return _load(WORKFLOW)


def _on(doc: Dict[Any, Any]) -> Dict[str, Any]:
    on = doc.get("on", doc.get(True))
    return on if isinstance(on, dict) else dict.fromkeys(on)


def permission_problems(doc: Dict[str, Any]) -> List[str]:
    """Every way the workflow's token could hold more than its jobs read."""
    problems = []
    if doc.get("permissions") != {"contents": "read"}:
        problems.append(f"workflow permissions are {doc.get('permissions')!r}")
    blocks = [("workflow", doc.get("permissions"))] + [
        (name, job.get("permissions")) for name, job in doc["jobs"].items()
    ]
    for where, block in blocks:
        if not isinstance(block, dict):
            problems.append(f"{where}: permissions are {block!r}, not a mapping")
            continue
        for scope, level in block.items():
            if level != "read":
                problems.append(f"{where}: {scope}: {level}")
    for name, job in doc["jobs"].items():
        if job.get("permissions") != JOB_PERMISSIONS.get(name):
            problems.append(f"{name}: permissions {job.get('permissions')!r}")
    return problems


def test_dispatch_is_the_only_trigger_and_dispositions_the_only_input(doc):
    on = _on(doc)
    assert list(on) == ["workflow_dispatch"]
    inputs = on["workflow_dispatch"]["inputs"]
    assert list(inputs) == ["dispositions"]
    assert inputs["dispositions"]["type"] == "string"
    assert inputs["dispositions"]["default"] == ""


def test_the_token_reads_and_nothing_writes(doc):
    assert permission_problems(doc) == []
    assert set(doc["jobs"]) == set(JOB_PERMISSIONS)


@pytest.mark.parametrize(
    "plant",
    [
        lambda d: d["jobs"]["verify"]["permissions"].update({"actions": "write"}),
        lambda d: d["jobs"]["python-suites"]["permissions"].update(
            {"actions": "write"}
        ),
        lambda d: d["permissions"].update({"actions": "write"}),
        lambda d: d.update({"permissions": "write-all"}),
        lambda d: d["jobs"]["python-suites"]["permissions"].update({"actions": "read"}),
        lambda d: d["jobs"]["jest-suites"]["permissions"].update({"actions": "write"}),
        lambda d: d["jobs"]["verify"].pop("permissions"),
        lambda d: d["jobs"].update({"extra": {"permissions": {"actions": "write"}}}),
        lambda d: d["jobs"]["browser-suites"]["permissions"].update(
            {"actions": "read"}
        ),
    ],
    ids=[
        "actions-write-on-verify",
        "actions-write-on-suites",
        "actions-write-at-the-top",
        "write-all",
        "actions-read-on-an-installing-job",
        "actions-write-on-the-jest-job",
        "verify-inherits",
        "a-new-job-with-actions-write",
        "actions-read-on-the-browser-job",
    ],
)
def test_each_permission_rule_fires_on_the_real_workflow(doc, plant):
    planted = copy.deepcopy(doc)
    plant(planted)
    assert permission_problems(planted)


def test_every_job_fails_first_on_a_ref_that_is_not_a_release_tag(doc):
    for name, job in doc["jobs"].items():
        first = job["steps"][0]
        assert first["name"] == "Dispatched at a release tag", name
        assert "if" not in first
        assert first["env"] == {"REF": "${{ github.ref }}"}
        lines = [line.strip() for line in first["run"].splitlines()]
        assert TAG_LINE in lines and "exit 1" in lines, name
    assert "if" not in doc["jobs"]["python-suites"]
    assert "if" not in doc["jobs"]["jest-suites"]
    assert "if" not in doc["jobs"]["browser-suites"]
    assert doc["jobs"]["verify"]["if"] == "always()"


def test_the_matrix_is_the_scripts_suites(doc):
    job = doc["jobs"]["python-suites"]
    assert job["name"] == rc.SUITE_JOB.format("${{ matrix.suite }}")
    include = job["strategy"]["matrix"]["include"]
    # One leg per suite, and one per shard of unit and integration (#1895).
    assert [leg["suite"] for leg in include] == [
        name for name, leg in rc.LEGS.items() if rc.runner_of(leg.suite) == "pytest"
    ]
    assert all(
        i.runner == "pytest" for leg in include for i in rc.LEGS[leg["suite"]].sessions
    )
    for leg in include:
        expected = (
            "experimentation_test"
            if rc.LEGS[leg["suite"]].suite == "integration"
            else "experimentation"
        )
        assert leg["db"] == expected
    assert job["strategy"]["fail-fast"] is False
    assert job["services"]["postgres"]["env"]["POSTGRES_DB"] == "${{ matrix.db }}"
    assert "redis" in job["services"]
    run = next(s for s in job["steps"] if s.get("name") == "Run the suite")
    assert run["run"].strip() == SUITE_RUN
    assert run["env"] == {"SUITE": "${{ matrix.suite }}"}
    upload = next(
        s
        for s in job["steps"]
        if s.get("uses", "").startswith("actions/upload-artifact")
    )
    assert upload["with"]["name"] == rc.JUNIT_ARTIFACT.format("${{ matrix.suite }}")
    assert upload["with"]["retention-days"] == 90
    assert upload["if"] == "always()"
    # The directory --suite writes into: a shard's JUnit and its shard report.
    assert upload["with"]["path"] == "${{ runner.temp }}/junit"


#: The steps integration-tests.yml's shards run before the suite, which every
#: integration shard here runs too.
INTEGRATION_STEPS = (
    "Install the repository (editable)",
    "Bootstrap database schema",
    "Start a password-protected Redis",
)
INTEGRATION_IF = "startsWith(matrix.suite, 'integration-')"


def test_every_integration_shard_and_no_other_leg_is_set_up_as_integration(doc):
    """The editable install, the bootstrap and the second Redis are on every
    integration shard (the session's REQUIRE switches fail it without them),
    and the condition picks out exactly those legs."""
    steps = {s.get("name"): s for s in doc["jobs"]["python-suites"]["steps"]}
    for name in INTEGRATION_STEPS:
        assert steps[name]["if"] == INTEGRATION_IF, name
    picked = [name for name in rc.LEGS if name.startswith("integration-")]
    assert picked == [
        name for name, leg in rc.LEGS.items() if leg.suite == "integration"
    ]
    assert len(picked) == 4


def test_the_shard_check_allows_the_skip_integration_tests_yml_allows():
    """The integration shards' skips are held as integration-tests.yml's
    summary holds them: the benchmark's reason, and no other."""
    jobs = _load(WORKFLOWS / "integration-tests.yml")["jobs"]
    (step,) = [
        s
        for s in jobs["integration-tests"]["steps"]
        if "check_test_shards.py" in str(s.get("run", ""))
    ]
    reasons = re.findall(
        r"--allow-skip 'backend/tests/integration=([^']{1,200})'", step["run"]
    )
    assert reasons and tuple(reasons) == rc.SHARD_SKIPS["integration"]
    assert rc.SHARD_SKIPS["unit"] is None
    assert set(rc.SHARD_SKIPS) == {leg.suite for leg in rc.LEGS.values() if leg.shard}


def test_no_job_names_a_shard_variable(doc):
    """The script gives each sharded session its slice; a spec in a job's or
    a step's env would reach every session the step runs (e2e, contract,
    performance), as integration-tests.yml's F6 says."""
    text = WORKFLOW.read_text(encoding="utf-8")
    assert rc.SHARD_SPEC not in text


#: The legs whose pull request job installs pytest alone (sdk-unit-tests.yml's
#: python leg, pr-qa-gate.yml's SDK Contract Tests); the rest install
#: backend/requirements.txt.
PYTEST_ONLY = {"sdk-python", "sdk-contract"}


def test_each_leg_installs_what_its_pull_request_job_does(doc):
    job = doc["jobs"]["python-suites"]
    deps = {leg["suite"]: leg["deps"] for leg in job["strategy"]["matrix"]["include"]}
    assert {s for s, d in deps.items() if d == "pytest"} == PYTEST_ONLY
    assert set(deps.values()) == {"backend", "pytest"}
    steps = job["steps"]
    backend = next(s for s in steps if s.get("name") == "Install dependencies")
    assert backend["if"] == "matrix.deps == 'backend'"
    assert backend["run"].strip() == "python -m pip install -r backend/requirements.txt"
    alone = next(s for s in steps if s.get("name") == "Install pytest only")
    assert alone["if"] == "matrix.deps == 'pytest'"
    assert alone["run"].strip() == "python -m pip install pytest"
    sdk = (WORKFLOWS / "sdk-unit-tests.yml").read_text(encoding="utf-8")
    assert "pip install pytest\n" in sdk
    assert 'python -m pytest sdk/python/tests -q -o addopts=""' in sdk
    (session,) = rc.SUITES["sdk-python"]
    assert session.args[0] == "sdk/python/tests" and "--rootdir=." in session.args
    gate = _load(WORKFLOWS / "pr-qa-gate.yml")["jobs"]["sdk-contracts"]["steps"]
    runs = [str(s.get("run", "")).strip() for s in gate]
    assert "pip install pytest" in runs
    assert 'python -m pytest tests/sdk-contract -v -o addopts=""' in runs
    (session,) = rc.SUITES["sdk-contract"]
    assert session.args == ("tests/sdk-contract", "-o", "addopts=")


def test_the_sdk_contract_leg_has_the_pr_jobs_node_and_the_completeness_check(doc):
    """pr-qa-gate.yml's SDK Contract Tests sets up Node.js, which the published
    evaluator gate (tests/sdk-contract/test_published_ruleset.py) needs and
    fails without (#1497). The leg sets up the same version before the suite,
    and runs published_versions_check.py -- nightly-qa's step -- after it."""
    gate = _load(WORKFLOWS / "pr-qa-gate.yml")["jobs"]["sdk-contracts"]["steps"]
    their_node = next(
        s for s in gate if str(s.get("uses", "")).startswith("actions/setup-node")
    )
    steps = doc["jobs"]["python-suites"]["steps"]
    names = [s.get("name") for s in steps]
    node = next(
        s
        for s in steps
        if s.get("name") == "Set up Node.js for the published JS evaluators"
    )
    assert node["if"] == "matrix.suite == 'sdk-contract'"
    assert node["uses"] == their_node["uses"]
    assert node["with"] == {"node-version": their_node["with"]["node-version"]}
    assert names.index(node["name"]) < names.index("Run the suite")

    script = "tests/sdk-contract/published_versions_check.py"
    check = next(
        s
        for s in steps
        if s.get("name") == "Every published local evaluator is in the gate"
    )
    assert check["if"] == "matrix.suite == 'sdk-contract'"
    assert check["run"].strip() == f"python {script}"
    assert names.index("Run the suite") < names.index(check["name"])
    assert (REPO_ROOT / script).is_file()
    nightly = _load(WORKFLOWS / "nightly-qa.yml")["jobs"]["sdk-contract-tests"]["steps"]
    assert check["run"].strip() in [str(s.get("run", "")).strip() for s in nightly]
    # Never on a pull request: a publish would turn every open one red.
    on_pull_requests = []
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        workflow = _load(path)
        if "pull_request" not in _on(workflow):
            continue
        runs = [
            str(step.get("run", ""))
            for job in (workflow.get("jobs") or {}).values()
            for step in job.get("steps") or []
        ]
        if any("published_versions_check.py" in run for run in runs):
            on_pull_requests.append(path.name)
    assert on_pull_requests == []


def test_the_cdk_leg_runs_as_the_cdk_stack_tests_job(doc):
    """infrastructure-tests.yml's CDK Stack Tests: backend/requirements.txt,
    Node.js 22 for jsii, and --import-mode=importlib."""
    cdk = _load(WORKFLOWS / "infrastructure-tests.yml")["jobs"]["cdk-python-tests"]
    runs = " ".join(str(s.get("run", "")) for s in cdk["steps"])
    assert "pip install -r backend/requirements.txt" in runs
    assert "python -m pytest infrastructure/tests" in runs
    assert '-o addopts="" --import-mode=importlib' in runs
    their_node = next(
        s
        for s in cdk["steps"]
        if str(s.get("uses", "")).startswith("actions/setup-node")
    )
    (session,) = rc.SUITES["infrastructure"]
    assert session.args == (
        "infrastructure/tests",
        "-o",
        "addopts=",
        "--import-mode=importlib",
    )
    leg = next(
        g
        for g in doc["jobs"]["python-suites"]["strategy"]["matrix"]["include"]
        if g["suite"] == "infrastructure"
    )
    assert leg["deps"] == "backend"
    node = next(
        s
        for s in doc["jobs"]["python-suites"]["steps"]
        if s.get("name") == "Set up Node.js for the CDK"
    )
    assert node["if"] == "matrix.suite == 'infrastructure'"
    assert node["uses"] == their_node["uses"]
    assert node["with"] == {"node-version": their_node["with"]["node-version"]}


def test_the_chart_leg_runs_as_the_chart_job(doc):
    """chart.yml's chart job: backend/requirements.txt, its pinned helm (the
    same version and sha256) as $HELM, EXPERIMENTLY_CHART_TESTS=1, and a
    zero-skip check over backend/tests/unit/chart. The unit session leaves the
    tree to it: there every case skips, and a skipped case fails a target."""
    chart = _load(WORKFLOWS / "chart.yml")
    their_job = chart["jobs"]["chart"]
    their_tests = next(
        s
        for s in their_job["steps"]
        if "backend/tests/unit/chart" in str(s.get("run", ""))
        and "pytest" in str(s.get("run", ""))
    )
    (session,) = rc.SUITES["chart"]
    assert session.args == ("backend/tests/unit/chart",)
    assert dict(session.env) == {"EXPERIMENTLY_CHART_TESTS": "1"}
    assert their_tests["env"]["EXPERIMENTLY_CHART_TESTS"] == "1"
    assert rc.suite_of("test:backend/tests/unit/chart/test_chart_render.py") == (
        "chart"
    )
    unit = rc.SUITES["unit"][0]
    assert unit.ignored == ("backend/tests/unit/chart",)
    assert not unit.runs("backend/tests/unit/chart/test_chart_render.py")

    job = doc["jobs"]["python-suites"]
    leg = next(g for g in job["strategy"]["matrix"]["include"] if g["suite"] == "chart")
    assert leg["deps"] == "backend"
    install = next(
        s
        for s in job["steps"]
        if s.get("name") == "Install helm (pinned, checksum-verified)"
    )
    assert install["if"] == "matrix.suite == 'chart'"
    assert install["env"] == {
        "HELM_VERSION": chart["env"]["HELM_VERSION"],
        "HELM_SHA256": chart["env"]["HELM_SHA256"],
    }
    lines = [line.strip() for line in install["run"].splitlines()]
    assert "set -euo pipefail" in lines
    assert (
        'printf \'%s  %s\\n\' "$HELM_SHA256" "$RUNNER_TEMP/helm.tgz" | sha256sum -c -'
        in lines
    )
    assert (
        'test "$("$bin/helm" version --template \'{{.Version}}\')" = "v${HELM_VERSION}"'
        in lines
    )
    assert 'printf \'HELM=%s\\n\' "$bin/helm" >> "$GITHUB_ENV"' in lines
    names = [s.get("name") for s in job["steps"]]
    assert names.index("Install helm (pinned, checksum-verified)") < names.index(
        "Run the suite"
    )
    skips = next(
        s for s in job["steps"] if s.get("name") == "No chart test was skipped"
    )
    assert skips["if"] == "matrix.suite == 'chart'"
    assert names.index("Run the suite") < names.index("No chart test was skipped")
    assert skips["run"].strip() == (
        'python3 scripts/check_junit_skips.py "$RUNNER_TEMP/junit/chart.xml"'
        " backend/tests/unit/chart"
    )
    their_skips = [
        str(s.get("run", ""))
        for s in their_job["steps"]
        if "check_junit_skips.py" in str(s.get("run", ""))
    ]
    assert their_skips and all("backend/tests/unit/chart" in r for r in their_skips)


def test_the_frontend_session_searches_the_trees_its_jest_config_adds():
    """frontend/jest.config.js puts MODULES_DIR among its roots in a full tree,
    so the modules' jest tests are in the frontend report; the session says so."""
    (session,) = rc.SUITES["frontend"]
    config = (REPO_ROOT / "frontend" / "jest.config.js").read_text(encoding="utf-8")
    alias = (REPO_ROOT / "frontend" / "modules-alias.js").read_text(encoding="utf-8")
    assert "roots: full ? ['<rootDir>', MODULES_DIR] : ['<rootDir>']" in config
    # MODULES_DIR as modules-alias.js defines it, read from there, not spelled.
    defined = re.search(
        r"const MODULES_DIR = path\.join\(REPO_ROOT, ((?:'[^']{1,40}'(?:, )?){1,8})\);",
        alias,
    )
    assert defined, "modules-alias.js no longer defines MODULES_DIR as this reads it"
    modules_dir = "/".join(re.findall(r"'([^']{1,40})'", defined.group(1)))
    assert session.also == (modules_dir,)
    assert modules_dir in rc.JEST_ROOTS


def test_every_pytest_session_names_trees_that_exist():
    """suite_of reads these roots: a session with none, or a root that is not
    a directory of this tree, would let a target fall outside every suite."""
    for name, invocations in rc.SUITES.items():
        for session in invocations:
            assert session.roots, (name, session.report)
            for root in session.roots:
                if root.startswith("modules/") and not (REPO_ROOT / "modules").is_dir():
                    continue  # scripts/core_build.sh's copy: modules/ deleted
                assert (REPO_ROOT / root).is_dir(), (name, root)
            # An --ignore that names no tree, or one outside the session's
            # roots, leaves out nothing: suite_of would then send a target to
            # a session that does not run it.
            for tree in session.ignored:
                assert (REPO_ROOT / tree).is_dir(), (name, tree)
                assert any(tree.startswith(r + "/") for r in session.roots), (
                    name,
                    tree,
                )


def test_the_jest_matrix_runs_each_jest_suite_in_its_project(doc):
    job = doc["jobs"]["jest-suites"]
    assert job["name"] == rc.JEST_SUITE_JOB.format("${{ matrix.suite }}")
    include = job["strategy"]["matrix"]["include"]
    assert job["strategy"]["fail-fast"] is False
    assert [leg["suite"] for leg in include] == [s for s in rc.SUITES if rc.is_jest(s)]
    for leg in include:
        (session,) = rc.SUITES[leg["suite"]]
        assert session.runner == "jest" and leg["dir"] == session.cwd
        assert (REPO_ROOT / session.cwd / "package-lock.json").is_file()
    assert rc.suite_job("frontend") == "jest suites (frontend)"
    steps = job["steps"]
    install = next(s for s in steps if s.get("name") == "Install the suite's packages")
    assert install["env"] == {"DIR": "${{ matrix.dir }}"}
    assert install["run"].strip() == 'cd "$DIR" && npm ci'
    node = next(
        s for s in steps if str(s.get("uses", "")).startswith("actions/setup-node")
    )
    assert node["with"] == {"node-version-file": ".nvmrc"}
    run = next(s for s in steps if s.get("name") == "Run the suite")
    assert run["run"].strip() == SUITE_RUN
    assert run["env"] == {"SUITE": "${{ matrix.suite }}"}
    upload = next(
        s for s in steps if s.get("uses", "").startswith("actions/upload-artifact")
    )
    assert upload["with"]["name"] == rc.JUNIT_ARTIFACT.format("${{ matrix.suite }}")
    assert upload["with"]["retention-days"] == 90
    assert upload["if"] == "always()"


#: Browser E2E's steps the browser leg runs as they are, in this order.
BROWSER_STEPS = (
    "Install backend dependencies",
    "Install module dependencies",
    "The SSO libraries import",
    "Install dashboard dependencies",
    "Install chromium only",
    "Bootstrap the database",
    "Seed the demo data",
    "Start the API",
    "Build the dashboard (static export)",
    "Pack the browser script (sdk/visual)",
    "Build the page-runtime fixtures",
    "Install Firefox and WebKit",
)
#: The browser leg's steps, all of them, in order.
BROWSER_LEG = (
    ("Dispatched at a release tag", "Set up Python", "Set up Node.js")
    + BROWSER_STEPS
    + ("Run the suite", "Upload the JUnit reports")
)
#: What setup-python and setup-node take to restore a cache.
CACHE_KEYS = {"cache", "cache-dependency-path"}
#: What a step runs to install packages. Every Browser E2E step that runs one
#: is in ``BROWSER_STEPS``: the comparison below reads only the steps named
#: there, so an install added to Browser E2E alone would otherwise pass it and
#: the leg would run without that package.
INSTALLS = ("pip install", "npm ci", "playwright install")


def browser_leg_drift(leg: Dict[str, Any], pr: Dict[str, Any]) -> List[str]:
    """Every way rc-evidence.yml's browser leg differs from pr-qa-gate.yml's
    Browser E2E but the two it is meant to: no caches, and one ``--suite``
    step after the fixtures in place of that job's run and count steps."""
    problems = []
    for step in pr["steps"]:
        installs = any(i in str(step.get("run", "")) for i in INSTALLS)
        if installs and step.get("name") not in BROWSER_STEPS:
            problems.append(f"{step.get('name')!r} installs packages; the leg skips it")
    names = [s.get("name") or s.get("uses") for s in leg["steps"]]
    if [n for n in names if not str(n).startswith("actions/checkout")] != list(
        BROWSER_LEG
    ):
        problems.append(f"the leg's steps are {names}")
    for name in BROWSER_STEPS:
        ours = [s for s in leg["steps"] if s.get("name") == name]
        theirs = [s for s in pr["steps"] if s.get("name") == name]
        if len(ours) != 1 or len(theirs) != 1:
            problems.append(
                f"{name!r}: {len(ours)} in the leg, {len(theirs)} in the PR"
            )
            continue
        for key in ("run", "env", "if"):
            if ours[0].get(key) != theirs[0].get(key):
                problems.append(f"{name!r}: its {key} differs")
    pr_order = [s.get("name") for s in pr["steps"] if s.get("name") in BROWSER_STEPS]
    if pr_order != list(BROWSER_STEPS):
        problems.append(f"Browser E2E runs them in another order: {pr_order}")
    for key in ("services", "env"):
        if leg.get(key) != pr.get(key):
            problems.append(f"the job's {key} differ")
    if leg.get("timeout-minutes") != 30:
        problems.append(f"timeout-minutes {leg.get('timeout-minutes')}")
    for tool in ("actions/setup-python", "actions/setup-node", "actions/cache"):
        ours = [s for s in leg["steps"] if str(s.get("uses", "")).startswith(tool)]
        theirs = [s for s in pr["steps"] if str(s.get("uses", "")).startswith(tool)]
        if tool == "actions/cache":
            if ours:
                problems.append("the leg restores a cache")
            continue
        if len(ours) != 1 or len(theirs) != 1 or ours[0]["uses"] != theirs[0]["uses"]:
            problems.append(f"{tool}: not the PR job's one")
            continue
        if ours[0].get("with", {}) != {
            k: v for k, v in theirs[0].get("with", {}).items() if k not in CACHE_KEYS
        }:
            problems.append(f"{tool}: its inputs are not the PR job's, less the cache")
    runs = [
        s
        for s in leg["steps"]
        if "playwright test" in str(s.get("run", ""))
        or "rc_evidence.py" in str(s.get("run", ""))
    ]
    envs = [
        s.get("env", {})
        for s in pr["steps"]
        if "--project=journeys" in str(s.get("run", ""))
        or "--project=page-runtime --reporter=" in str(s.get("run", ""))
    ]
    if len(envs) != 2 or envs[0] != envs[1]:
        problems.append(f"the PR job's two run steps' env differ: {envs}")
    if leg.get("runs-on") != pr.get("runs-on"):
        problems.append(f"runs-on {leg.get('runs-on')}")
    if [(s.get("name"), str(s.get("run", "")).strip(), s.get("env")) for s in runs] != [
        (
            "Run the suite",
            SUITE_RUN,
            {"SUITE": "${{ matrix.suite }}", **(envs[0] if envs else {})},
        )
    ]:
        problems.append(f"the leg's run steps are {runs}")
    return problems


def _browser_jobs(doc: Dict[str, Any]):
    return doc["jobs"]["browser-suites"], _load(WORKFLOWS / "pr-qa-gate.yml")["jobs"][
        "browser-e2e"
    ]


def test_the_browser_leg_builds_the_stack_browser_e2e_builds(doc):
    leg, pr = _browser_jobs(doc)
    assert browser_leg_drift(leg, pr) == []
    assert leg["name"] == rc.BROWSER_SUITE_JOB.format("${{ matrix.suite }}")
    assert leg["strategy"]["matrix"]["include"] == [
        {"suite": name}
        for name, g in rc.LEGS.items()
        if rc.runner_of(g.suite) == "playwright"
    ]
    assert leg["strategy"]["fail-fast"] is False
    upload = next(
        s
        for s in leg["steps"]
        if s.get("uses", "").startswith("actions/upload-artifact")
    )
    assert upload["with"]["name"] == rc.JUNIT_ARTIFACT.format("${{ matrix.suite }}")
    assert upload["with"]["retention-days"] == 90
    assert upload["if"] == "always()"
    assert upload["with"]["path"] == "${{ runner.temp }}/junit"


def _seed_reset(leg, pr):
    step = next(s for s in pr["steps"] if s.get("name") == "Seed the demo data")
    step["run"] += " --reset"


def _no_export(leg, pr):
    leg["steps"] = [
        s
        for s in leg["steps"]
        if s.get("name") != "Build the dashboard (static export)"
    ]


def _pack_last(leg, pr):
    names = [s.get("name") for s in leg["steps"]]
    pack = leg["steps"].pop(names.index("Pack the browser script (sdk/visual)"))
    leg["steps"].insert(names.index("Run the suite"), pack)


def _a_cache(leg, pr):
    leg["steps"].insert(3, {"uses": "actions/cache@v6", "with": {"path": "x"}})


def _pip_cache(leg, pr):
    setup = next(s for s in leg["steps"] if s.get("name") == "Set up Python")
    setup["with"]["cache"] = "pip"


def _job_env(leg, pr):
    pr["env"]["AUTH_PROVIDER"] = "cognito"


def _no_api(leg, pr):
    run = next(s for s in leg["steps"] if s.get("name") == "Run the suite")
    run["env"].pop("PLAYWRIGHT_API_URL")


def _own_run(leg, pr):
    leg["steps"].insert(
        -2, {"name": "Run the journeys", "run": "cd frontend && npx playwright test"}
    )


def _postgres_15(leg, pr):
    leg["services"]["postgres"]["image"] = "postgres:15"


def _journeys_env(leg, pr):
    step = next(s for s in pr["steps"] if "--project=journeys" in str(s.get("run", "")))
    step["env"]["PLAYWRIGHT_WORKERS"] = "2"


def _runs_on(leg, pr):
    leg["runs-on"] = "ubuntu-24.04"


def _install_in_the_pr_job_only(leg, pr):
    names = [s.get("name") for s in pr["steps"]]
    pr["steps"].insert(
        names.index("Install backend dependencies") + 1,
        {"name": "Install more dependencies", "run": "pip install -r more.txt"},
    )


def _no_module_install_in_the_leg(leg, pr):
    leg["steps"] = [
        s for s in leg["steps"] if s.get("name") != "Install module dependencies"
    ]


def _library_check_differs(leg, pr):
    step = next(s for s in leg["steps"] if s.get("name") == "The SSO libraries import")
    step["run"] = step["run"].replace("_SAML_AVAILABLE is True", "_SAML_AVAILABLE")


@pytest.mark.parametrize(
    "plant",
    [
        _seed_reset,
        _no_export,
        _pack_last,
        _a_cache,
        _pip_cache,
        _job_env,
        _no_api,
        _own_run,
        _postgres_15,
        _journeys_env,
        _runs_on,
        _install_in_the_pr_job_only,
        _no_module_install_in_the_leg,
        _library_check_differs,
    ],
)
def test_each_drift_from_browser_e2e_is_found(doc, plant):
    leg, pr = (copy.deepcopy(j) for j in _browser_jobs(doc))
    plant(leg, pr)
    assert browser_leg_drift(leg, pr)


def config_projects(text: str) -> List[tuple]:
    """playwright.config.ts's projects as ``PLAYWRIGHT_PROJECTS`` holds them:
    each one's name, testMatch and testIgnore patterns."""
    block = text.split("\n  projects: [\n", 1)[1].split("\n  ],\n", 1)[0]
    found = []
    for piece in re.split(r'\n\s+name: "', block)[1:]:
        name = piece.split('"', 1)[0]
        match = re.search(r"\n\s+testMatch: /((?:\\.|[^/\n])+)/,", piece)
        ignore = re.search(r"\n\s+testIgnore: \[(.*?)\n\s+\],", piece, re.S)
        assert match, f"project {name}: no testMatch this reads"
        assert "testDir" not in piece, f"project {name} has its own testDir"
        patterns = (
            re.findall(r"/((?:\\.|[^/\n])+)/,", ignore.group(1)) if ignore else []
        )
        found.append((name, match.group(1), tuple(patterns)))
    return found


CONFIG = REPO_ROOT / "frontend" / "playwright.config.ts"


def test_the_playwright_projects_are_the_configs():
    """``PLAYWRIGHT_PROJECTS`` is a literal (rc_evidence.py reads no file at
    import); here it is held to the config, project for project."""
    text = CONFIG.read_text(encoding="utf-8")
    assert config_projects(text) == list(rc.PLAYWRIGHT_PROJECTS)
    assert '\n  testDir: "./tests/e2e",\n' in text
    assert rc.PLAYWRIGHT_ROOT == "frontend/tests/e2e"
    # The check fires: page-runtime narrowed to one spec, or extended no
    # longer leaving the runtime specs out.
    narrowed = text.replace(
        r"testMatch: /\.runtime\.spec\.ts$/", r"testMatch: /apply\.runtime\.spec\.ts$/"
    )
    assert narrowed != text and config_projects(narrowed) != list(
        rc.PLAYWRIGHT_PROJECTS
    )
    widened = text.replace("        /\\.runtime\\.spec\\.ts$/,\n", "")
    assert widened != text and config_projects(widened) != list(rc.PLAYWRIGHT_PROJECTS)


def test_every_playwright_spec_is_one_projects_and_the_browser_suite_runs_two():
    specs = sorted(
        p.relative_to(REPO_ROOT).as_posix()
        for p in (REPO_ROOT / rc.PLAYWRIGHT_ROOT).rglob("*.spec.ts")
    )
    assert specs
    for path in specs:
        assert len(rc.playwright_projects_of(path)) == 1, path
    run = {s.project for s in rc.SUITES["browser"]}
    assert run == {"journeys", "page-runtime"}
    for project in run:
        assert any(rc.playwright_projects_of(p) == [project] for p in specs), project


def _runs_tree(tree: str) -> bool:
    """Whether a suite runs the tests under *tree*: a pytest session given it
    (or a directory above it), or jest in an npm project at or above it."""
    for invocations in rc.SUITES.values():
        for session in invocations:
            if session.runner == "jest":
                roots = [session.cwd]
            else:
                roots = [a for a in session.args if not a.startswith("-")]
            if any(tree == r or tree.startswith(r.rstrip("/") + "/") for r in roots):
                return True
    return False


def test_every_demo_apps_tests_and_both_published_sdks_are_run_by_a_suite():
    demo_trees = sorted(
        {
            p.parent.relative_to(REPO_ROOT).as_posix()
            for p in REPO_ROOT.glob("demo/*/simulator/test_*.py")
        }
        | {
            p.relative_to(REPO_ROOT).as_posix()
            for p in REPO_ROOT.glob("demo/*/src/__tests__")
        }
    )
    assert len(demo_trees) == 4, demo_trees  # two apps, each jest and simulator
    sdk_trees = ["sdk/python/tests", "sdk/js/__tests__"]
    for tree in demo_trees + sdk_trees:
        assert _runs_tree(tree), f"no suite in SUITES runs {tree}"
    assert not _runs_tree("sdk/go"), "the check finds a tree no suite runs"
    for package in rc.PACKAGES.values():
        assert package.suite in rc.SUITES
        assert (REPO_ROOT / package.manifest).is_file()


def test_the_verify_job_reads_every_leg_and_keeps_its_record(doc):
    job = doc["jobs"]["verify"]
    assert job["name"] == rc.VERIFY_JOB
    assert job["needs"] == ["python-suites", "jest-suites", "browser-suites"]
    steps = job["steps"]
    download = next(
        s for s in steps if s.get("uses", "").startswith("actions/download-artifact")
    )
    assert download["with"]["pattern"] == rc.JUNIT_ARTIFACT.format("*")
    assert download["with"]["merge-multiple"] is True
    read = next(s for s in steps if s.get("name") == "Read the evidence")
    assert " ".join(read["run"].split()) == VERIFY_RUN
    assert read["env"] == {
        "GH_TOKEN": "${{ github.token }}",
        "TAG": "${{ github.ref_name }}",
        "RUN_ID": "${{ github.run_id }}",
        "DISPOSITIONS": "${{ inputs.dispositions }}",
    }
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "--staging" not in text
    assert "--registry" not in text
    assert "GITHUB_STEP_SUMMARY" not in text, "the record, not the public summary"
    upload = next(
        s for s in steps if s.get("uses", "").startswith("actions/upload-artifact")
    )
    assert upload["with"]["retention-days"] == 90
    assert upload["with"]["path"] == "${{ runner.temp }}/rc-evidence"
    assert upload["if"] == "always()"
    installs = [s for s in steps if "pip install" in str(s.get("run", ""))]
    assert installs == [], "the verify job installs nothing"


def test_no_step_or_job_may_fail_without_failing_the_run(doc):
    """A suite that fails reddens its job, and the verifier fails a job that
    did not succeed (and any failed case in a report)."""
    for name, job in doc["jobs"].items():
        assert "continue-on-error" not in job, name
        for step in job["steps"]:
            assert "continue-on-error" not in step, (name, step.get("name"))


def test_no_script_holds_an_expression_and_no_checkout_keeps_the_token(doc):
    for name, job in doc["jobs"].items():
        for step in job["steps"]:
            assert "${{" not in str(step.get("run", "")), (name, step.get("name"))
            if str(step.get("uses", "")).startswith("actions/checkout"):
                assert step["with"]["persist-credentials"] is False, name


def _job_names(workflow: str) -> List[str]:
    """Each job's name as a run shows it: a name over a list matrix, once per
    value (``chart-kind (${{ matrix.profile }})`` is ``chart-kind (core)`` ...)."""
    names = []
    for key, job in _load(WORKFLOWS / workflow)["jobs"].items():
        name = str(job.get("name", key))
        found = re.search(r"\$\{\{ matrix\.([a-z_-]+) \}\}", name)
        matrix = (job.get("strategy") or {}).get("matrix")
        values = (
            matrix.get(found.group(1)) if found and isinstance(matrix, dict) else None
        )
        if found and isinstance(values, list):
            names += [name.replace(found.group(0), str(v)) for v in values]
        else:
            names.append(name)
    return names


def test_every_workflow_the_verifier_reads_runs_as_it_counts_it():
    for workflow in rc.WORKFLOWS:
        on = _on(_load(WORKFLOWS / workflow.file))
        if workflow.at_tag:
            assert "workflow_dispatch" in on, workflow.file
        else:
            assert workflow.event == "push" and "main" in on["push"]["branches"]


def test_the_required_and_skippable_jobs_are_names_in_their_workflows():
    for workflow, names in rc.REQUIRED_JOBS.items():
        present = set(_job_names(workflow))
        if workflow == "sdk-unit-tests.yml":
            assert "${{ matrix.sdk }}" in present
            # The Linux tier's jobs are its matrix's; the rest are named jobs.
            present |= set(rc.SDK_JOBS[:15])
        if workflow == "rc-evidence.yml":
            present |= {rc.suite_job(s) for s in rc.LEGS}
        assert set(names) <= present, (workflow, set(names) - present)
    for workflow, name in rc.ALLOWED_SKIPS:
        assert name in _job_names(workflow), (workflow, name)


def test_the_19_sdk_jobs_are_sdk_unit_tests_own_lists():
    """The 16 SDKs' jobs, the MCP server's, the visual browser script's and
    the flag relay's."""
    text = (WORKFLOWS / "sdk-unit-tests.yml").read_text(encoding="utf-8")
    linux = ast.literal_eval(re.search(r"LINUX = (\{.*?\})\n", text, re.S).group(1))
    heavy = ast.literal_eval(re.search(r"HEAVY = (\[.*?\])\n", text).group(1))
    assert list(rc.SDK_JOBS) == list(linux) + list(heavy)
    assert len(rc.SDK_JOBS) == 19
    assert rc.SDK_JOBS[: len(linux)] == tuple(linux)


def test_the_verdicts_the_verifier_downloads_are_uploaded_by_the_journeys():
    text = (WORKFLOWS / "docs-journeys.yml").read_text(encoding="utf-8")
    for artifact in (rc.JOURNEY_VERDICTS, rc.DEMO_VERDICTS, rc.QUIET_VERDICTS):
        assert f"name: {artifact}\n" in text
    assert "DOCS_JOURNEY_PUBLISHED_SHA: ${{ steps.source.outputs.sha }}" in text


def test_every_docs_journeys_job_that_writes_verdicts_is_required():
    """Each job whose ``verdicts`` output the report reads is a job a release
    needs, and none may be skipped: a job that gates the docs journeys gates
    the release from the day it is added."""
    jobs = _load(WORKFLOWS / "docs-journeys.yml")["jobs"]
    walking = sorted(
        job["name"] for job in jobs.values() if "verdicts" in job.get("outputs", {})
    )
    assert walking == sorted(rc.REQUIRED_JOBS["docs-journeys.yml"])
    assert "Quiet demo journeys" in walking
    assert not [key for key in rc.ALLOWED_SKIPS if key[0] == "docs-journeys.yml"]


def test_the_published_sdks_are_the_ones_the_docs_call_published():
    from backend.tests.unit.docs.test_sdk_doc_versions import PUBLISHED

    assert set(rc.PACKAGES) == set(PUBLISHED)
    assert list(rc.PACKAGES) == ["js", "python"], "npm first, as the sitting runs"


def test_the_sdk_release_jobs_the_verifier_reads_are_there():
    names = set(_job_names(rc.SDK_RELEASE))
    for package in rc.PACKAGES.values():
        assert {rc.RESOLVE_JOB, package.build_job, package.publish_job} <= names
    on = _on(_load(WORKFLOWS / rc.SDK_RELEASE))
    assert on["push"]["tags"] == ["sdk/*/v*"] and "workflow_dispatch" in on


def _record_step(job: str, step: str) -> str:
    """The Python an sdk-release.yml build job runs as its record step."""
    found = next(
        s
        for s in _load(WORKFLOWS / rc.SDK_RELEASE)["jobs"][job]["steps"]
        if s.get("name") == step
    )
    body = found["run"].split("<<'PY'\n", 1)[1].rsplit("PY", 1)[0]
    return textwrap.dedent(body)


def _as_log(stdout: str) -> str:
    """Printed lines as a job's log holds them: a timestamp before each."""
    lines = ["Current runner version: '2.0'"] + stdout.splitlines()
    return "\ufeff" + "".join(
        f"2026-11-01T10:{n // 60:02d}:{n % 60:02d}.1234567Z {line}\n"
        for n, line in zip(range(len(lines)), lines)
    )


def test_what_the_pypi_build_job_records_is_what_the_verifier_reads(tmp_path):
    """Runs pypi-build's own record step over made-up files and reads its
    output back as a log: a change to what it prints fails here."""
    dist = tmp_path / "dist"
    dist.mkdir()
    files = {
        "controlvar-9.9.9-py3-none-any.whl": b"made-up wheel",
        "controlvar-9.9.9.tar.gz": b"made-up sdist",
    }
    for name, data in files.items():
        (dist / name).write_bytes(data)
    out = tmp_path / "github_output"
    done = subprocess.run(
        [sys.executable, "-c", _record_step("pypi-build", "Record the distributions")],
        cwd=tmp_path,
        env={"GITHUB_OUTPUT": str(out), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=True,
    )
    recorded, problems = rc.read_record(rc.PACKAGES["python"], _as_log(done.stdout))
    assert problems == []
    assert recorded == {n: hashlib.sha256(d).hexdigest() for n, d in files.items()}
    assert out.read_text().startswith("digest=")


def test_what_the_npm_build_job_records_is_what_the_verifier_reads(tmp_path):
    tgz = tmp_path / "controlvar-js-sdk-9.9.9.tgz"
    tgz.write_bytes(b"made-up tarball")
    out = tmp_path / "github_output"
    done = subprocess.run(
        [sys.executable, "-c", _record_step("npm-build", "Record the tarball")],
        cwd=tmp_path,
        env={"GITHUB_OUTPUT": str(out), "TGZ": str(tgz), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=True,
    )
    recorded, problems = rc.read_record(rc.PACKAGES["js"], _as_log(done.stdout))
    assert problems == []
    assert recorded == {tgz.name: hashlib.sha256(b"made-up tarball").hexdigest()}
