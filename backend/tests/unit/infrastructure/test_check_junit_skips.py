"""The zero-skip gate (QA 4d, EM C9) and the two jobs that run it.

Renaming the deploy workflow without updating the constants that name it used
to skip 19 workflow tests while both jobs stayed green. `scripts/check_junit_skips.py`
reads the JUnit report and fails on any skip under a directory -- and on a
directory with no tests in the report, which would otherwise be a vacuous pass.
"""

from __future__ import annotations

import shlex
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPT = REPO_ROOT / "scripts" / "check_junit_skips.py"
WORKFLOWS = REPO_ROOT / ".github" / "workflows"

UNIT = "backend/tests/unit/infrastructure"
CDK = "infrastructure/tests"
#: The statistical gates (#231 and the D36 results-correctness work): a skipped
#: gate looks exactly like a passing one.
STATS = "backend/tests/unit/stats_validation"
#: The seeded realistic scenarios (backend/tests/realistic/scenarios). They run
#: in the Unit Tests job and need no platform, so a skip there is a lost test.
REALISTIC = "backend/tests/realistic"
#: The showcase tool's unit tests (#1066): meant to need no ffmpeg, browser or
#: aws, so a skip there is a test that did not run.
SHOWCASE = "backend/tests/unit/showcase"
#: The docs tests (#1142), the page gate and the information floor among them:
#: nothing there skips on a full checkout, and a skipped gate reads as a pass.
DOCS = "backend/tests/unit/docs"
#: The AWS installer beta's harness and sweep tests: they need only bash and jq,
#: so a skip there is a gate that did not run.
INSTALLER = "backend/tests/installer_sweeps"
#: The ground-truth library's gates (#1544): its cross-checks need nothing a
#: full checkout lacks, so a skip there is an answer left unchecked.
GROUND_TRUTH = "backend/tests/unit/ground_truth"
#: The SAML tests (#123), one directory per kind: Module Tests installs
#: python3-saml, so a skip there is a SAML check that did not run.
SSO_UNIT = "modules/backend/tests/unit/sso"
SSO_INTEGRATION = "modules/backend/tests/integration/sso"


def _report(tmp_path: Path, cases: str) -> Path:
    path = tmp_path / "junit.xml"
    path.write_text(
        '<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite name="pytest">'
        + cases
        + "</testsuite></testsuites>"
    )
    return path


def _check(report: Path | str, *directories: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(report), *directories],
        capture_output=True,
        text=True,
    )


PASSED = (
    '<testcase classname="backend.tests.unit.infrastructure.test_x.TestY" name="test_a"/>'
    '<testcase classname="infrastructure.tests.test_z" name="test_b"/>'
)


def test_a_clean_report_passes(tmp_path):
    result = _check(_report(tmp_path, PASSED), UNIT, CDK)
    assert result.returncode == 0, result.stdout


@pytest.mark.regression
def test_a_skip_in_scope_fails(tmp_path):
    report = _report(
        tmp_path,
        PASSED
        + '<testcase classname="backend.tests.unit.infrastructure.test_deploy_profile"'
        ' name="test_c"><skipped type="pytest.skip"'
        ' message="this tree has no .github/workflows"/></testcase>',
    )
    result = _check(report, UNIT)
    assert result.returncode == 1, result.stdout
    assert "test_deploy_profile::test_c was skipped: this tree has no" in result.stdout


def test_a_skip_out_of_scope_is_not_counted(tmp_path):
    report = _report(
        tmp_path,
        PASSED + '<testcase classname="backend.tests.unit.core.test_q" name="test_d">'
        '<skipped message="elsewhere"/></testcase>',
    )
    assert _check(report, UNIT).returncode == 0


#: What pytest writes for a module that calls ``pytest.skip(...,
#: allow_module_level=True)`` while it is collected: no classname, and the
#: module's dotted path as the name.
COLLECTION_SKIP = (
    '<testcase classname="" name="backend.tests.unit.docs.test_floor" time="0.000">'
    '<skipped message="collection skipped">test_floor.py:2: planted</skipped>'
    "</testcase>"
)


@pytest.mark.regression
def test_a_module_skipped_while_collected_fails(tmp_path):
    """Before #1142 the case had no classname, so no scope matched it and a
    whole module of docs tests could skip itself with every check green."""
    report = _report(
        tmp_path,
        '<testcase classname="backend.tests.unit.docs.test_x" name="test_a"/>'
        + COLLECTION_SKIP,
    )
    result = _check(report, DOCS)
    assert result.returncode == 1, result.stdout
    assert (
        "backend.tests.unit.docs.test_floor was skipped: collection skipped"
        in result.stdout
    )


#: Written by a real pytest run (``--junit-prefix=tests.ground_truth``) over a
#: directory holding one module that calls ``pytest.skip(...,
#: allow_module_level=True)`` and one passing test. The skipped file's classname
#: is the prefix itself, with no trailing dot.
PREFIXED_COLLECTION_SKIP = (
    '<testcase classname="tests.ground_truth" name="tests.ground_truth.test_faults"'
    ' time="0.000"><skipped message="collection skipped">'
    "('test_faults.py', 2, 'Skipped: planted')</skipped></testcase>"
    '<testcase classname="tests.ground_truth.tests.ground_truth.test_replay"'
    ' name="test_ok" time="0.024" />'
)


@pytest.mark.regression
def test_a_file_skipped_at_collection_under_a_junit_prefix_fails(tmp_path):
    """The scope was "tests.ground_truth." with a dot, and pytest writes the
    whole-file skip with classname "tests.ground_truth" -- so it was never seen
    and one test passed over a wholly skipped file."""
    result = _check(_report(tmp_path, PREFIXED_COLLECTION_SKIP), "tests/ground_truth")
    assert result.returncode == 1, result.stdout
    assert "tests.ground_truth::tests.ground_truth.test_faults was skipped" in (
        result.stdout
    )


@pytest.mark.regression
def test_a_module_skipped_while_collected_is_a_test_found(tmp_path):
    """A scope whose only module skipped itself is a skip, not "nothing found"."""
    result = _check(_report(tmp_path, COLLECTION_SKIP), DOCS)
    assert result.returncode == 1, result.stdout
    assert "test_floor was skipped" in result.stdout
    assert "no test under" not in result.stdout


def test_a_module_skipped_out_of_scope_is_not_counted(tmp_path):
    result = _check(_report(tmp_path, PASSED + COLLECTION_SKIP), UNIT)
    assert result.returncode == 0, result.stdout


@pytest.mark.regression
def test_a_scope_with_no_tests_fails(tmp_path):
    """A moved directory must not turn the gate into a vacuous pass."""
    result = _check(_report(tmp_path, PASSED), "backend/tests/unit/nowhere")
    assert result.returncode == 1
    assert "no test under backend/tests/unit/nowhere" in result.stdout


def test_an_unreadable_report_is_an_error(tmp_path):
    result = _check(tmp_path / "absent.xml", UNIT)
    assert result.returncode == 2, result.stdout
    assert "cannot read JUnit report" in result.stdout


def _parts(tmp_path: Path, *cases: str) -> Path:
    """A directory holding one report per part, as download-artifact writes it."""
    root = tmp_path / "shard-reports"
    for number, part in enumerate(cases, 1):
        directory = root / f"part-{number}"
        directory.mkdir(parents=True)
        _report(directory, part).rename(directory / f"unit-junit-{number}.xml")
    return root


def _case(path: str, name: str, body: str = "") -> str:
    return f'<testcase classname="{path}" name="{name}">{body}</testcase>'


IN_UNIT = "backend.tests.unit.infrastructure.test_x"
IN_DOCS = "backend.tests.unit.docs.test_y"
SKIPPED = '<skipped message="planted"/>'


@pytest.mark.regression
def test_one_part_without_a_test_of_a_directory_is_refused_alone(tmp_path):
    """Why the parts are judged together (#2771): a shard that holds no test of
    a small directory is red on its own, and clean with the others."""
    root = _parts(tmp_path, _case(IN_UNIT, "test_a"), _case(IN_DOCS, "test_b"))
    alone = _check(root / "part-1" / "unit-junit-1.xml", UNIT, DOCS)
    assert alone.returncode == 1 and f"no test under {DOCS}" in alone.stdout
    together = _check("--reports", "2", str(root), UNIT, DOCS)
    assert together.returncode == 0, together.stdout


@pytest.mark.regression
def test_a_skip_in_any_part_fails(tmp_path):
    root = _parts(tmp_path, _case(IN_UNIT, "test_a"), _case(IN_UNIT, "test_b", SKIPPED))
    result = _check("--reports", "2", str(root), UNIT)
    assert result.returncode == 1, result.stdout
    assert "test_x::test_b was skipped: planted" in result.stdout


@pytest.mark.regression
def test_a_module_skipped_while_collected_is_listed_once_over_the_parts(tmp_path):
    """Every part collects the whole suite, so every part's report has it."""
    root = _parts(tmp_path, COLLECTION_SKIP, _case(IN_DOCS, "t") + COLLECTION_SKIP)
    result = _check("--reports", "2", str(root), DOCS)
    assert result.returncode == 1, result.stdout
    assert result.stdout.count("test_floor was skipped") == 1, result.stdout


@pytest.mark.regression
def test_a_directory_no_part_ran_fails(tmp_path):
    root = _parts(tmp_path, _case(IN_UNIT, "a"), _case(IN_UNIT, "b"))
    result = _check("--reports", "2", str(root), UNIT, DOCS)
    assert result.returncode == 1, result.stdout
    assert f"no test under {DOCS}" in result.stdout


@pytest.mark.regression
@pytest.mark.parametrize("present, expected", [(0, "4"), (3, "4"), (2, "1")])
def test_any_other_number_of_reports_is_an_error(tmp_path, present, expected):
    """The missing part may be the one with the skip."""
    root = _parts(tmp_path, *[_case(IN_UNIT, f"t{i}") for i in range(present)])
    result = _check("--reports", expected, str(root), UNIT)
    assert result.returncode == 2, result.stdout
    assert f"{present} JUnit report(s) under" in result.stdout
    assert f"not {expected}" in result.stdout


@pytest.mark.regression
def test_a_part_s_unreadable_report_is_named(tmp_path):
    root = _parts(tmp_path, _case(IN_UNIT, "a"), _case(IN_UNIT, "b"))
    broken = sorted(root.rglob("*.xml"))[1]
    broken.write_text("<testsuites><testcase")
    result = _check("--reports", "2", str(root), UNIT)
    assert result.returncode == 2, result.stdout
    assert "cannot read JUnit report" in result.stdout
    assert f": {broken.name}: " in result.stdout


@pytest.mark.parametrize("count", ["0", "-1", "four", "\u0664", ""])
def test_a_count_that_is_not_a_number_is_a_usage_error(tmp_path, count):
    root = _parts(tmp_path, _case(IN_UNIT, "a"))
    result = _check("--reports", count, str(root), UNIT)
    assert result.returncode == 2 and "needs a number" in result.stderr


def _job_steps(workflow: str, job_name: str) -> list[dict]:
    document = yaml.safe_load((WORKFLOWS / workflow).read_text())
    (job,) = [j for j in document["jobs"].values() if j.get("name") == job_name]
    return job["steps"]


@pytest.mark.regression
@pytest.mark.parametrize(
    "workflow, job_name, scope",
    [
        ("infrastructure-tests.yml", "CDK Stack Tests (Python)", CDK),
        ("pr-qa-gate.yml", "Module Tests", SSO_UNIT),
        ("pr-qa-gate.yml", "Module Tests", SSO_INTEGRATION),
    ],
)
def test_the_job_asserts_zero_skips(workflow, job_name, scope):
    """The pytest step writes a report and a later step checks it for `scope`."""
    steps = _job_steps(workflow, job_name)
    runs = [str(s.get("run", "")) for s in steps]
    (writer,) = [i for i, r in enumerate(runs) if "--junitxml=" in r]
    report = runs[writer].split("--junitxml=")[1].split()[0]
    checkers = [
        i
        for i, r in enumerate(runs)
        if "scripts/check_junit_skips.py" in r and report in r and scope in r
    ]
    assert checkers, (
        f"{workflow} '{job_name}' writes {report} but nothing checks it for "
        f"skips under {scope}"
    )
    assert min(checkers) > writer, "the check runs before the report exists"


#: The eight places Unit Tests may skip nothing, in the order the step has them.
UNIT_SCOPES = (
    UNIT,
    STATS,
    REALISTIC,
    SHOWCASE,
    DOCS,
    INSTALLER,
    "backend/tests/unit/services/test_email_notifier_tls",
    GROUND_TRUTH,
)


@pytest.mark.regression
def test_the_unit_tests_summary_asserts_zero_skips_over_every_shard():
    """Since #2771 the writer and the checker are in two jobs: each shard writes
    a JUnit report beside its shard report and uploads both, and the summary,
    after the download, checks as many reports as the matrix has shards, for
    all eight scopes. test_unit_shards.py runs the step."""
    jobs = yaml.safe_load((WORKFLOWS / "pr-qa-gate.yml").read_text())["jobs"]
    shard, summary = jobs["unit-shard"]["steps"], jobs["unit-tests"]["steps"]
    (writer,) = [s for s in shard if "--junitxml=" in str(s.get("run", ""))]
    (option,) = [w for w in shlex.split(writer["run"]) if w.startswith("--junitxml=")]
    written = option.split("=", 1)[1]
    assert written == "$RUNNER_TEMP/unit-junit-${{ matrix.shard }}.xml"
    (upload,) = [s for s in shard if "upload-artifact" in str(s.get("uses"))]
    assert (
        written.replace("$RUNNER_TEMP", "${{ runner.temp }}")
        in upload["with"]["path"].splitlines()
    )
    names = [s.get("name") for s in summary]
    checker = names.index("No required test was skipped")
    assert checker > names.index("Collect the shard reports")
    count = len(jobs["unit-shard"]["strategy"]["matrix"]["shard"])
    assert shlex.split(summary[checker]["run"]) == [
        "python3",
        "scripts/check_junit_skips.py",
        "--reports",
        str(count),
        "$RUNNER_TEMP/shard-reports",
        *UNIT_SCOPES,
    ]


@pytest.mark.parametrize("scope", UNIT_SCOPES)
def test_every_scope_exists(scope):
    path = REPO_ROOT / scope
    assert path.is_dir() or path.with_name(path.name + ".py").is_file(), scope


#: core-build's docs-only lane: the step that runs the docs tests, and the
#: step after it that checks the report.
DOCS_STEP = "Docs content tests"
DOCS_CHECK = "No docs content test was skipped"


@pytest.mark.regression
def test_the_docs_only_lane_asserts_zero_skips_over_the_docs_tests():
    """On a docs-only change Unit Tests runs no test, and core-build's docs
    step is where the docs tests run (#1142, PE 8). It writes a report, and the
    next step checks it for skips under backend/tests/unit/docs, on exactly
    the same condition: never without a report, never skipped when one exists.
    """
    document = yaml.safe_load((WORKFLOWS / "pr-qa-gate.yml").read_text())
    steps = document["jobs"]["core-build"]["steps"]
    names = [s.get("name") for s in steps]
    writer, checker = steps[names.index(DOCS_STEP)], steps[names.index(DOCS_STEP) + 1]
    assert checker.get("name") == DOCS_CHECK, (
        f"the step after {DOCS_STEP!r} is {checker.get('name')!r}"
    )
    words = str(writer["run"]).split()
    (option,) = [w for w in words if w.startswith("--junitxml=")]
    report = option.split("=", 1)[1]
    assert str(checker["run"]).split() == [
        "python3",
        "scripts/check_junit_skips.py",
        report,
        DOCS,
    ]
    assert checker.get("if") == writer.get("if")
    assert DOCS + "/" in words, f"{DOCS_STEP} no longer runs {DOCS}/"
