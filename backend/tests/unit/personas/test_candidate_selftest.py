"""The candidate gate's planted session directories (tests/personas/agent/selftest/), checked without a stack.

The nightly persona-gate-selftest job runs each planted directory through the
gate on a real stack and compares the gate's lines with its expected.json.
What can be known without a stack is pinned here, per pull request, so a
directory cannot drift out of shape and only show it at night:

* each finding passes the schema; each candidate passes the lint, or fails it
  with exactly the line its expected.json names, or (a directory the selftest
  runs with the lint off) is refused by it, else the lint-off run proves
  nothing;
* the kind and security lines in expected.json are the ones the gate's
  expected-value check (against selftest/docs) and security class give;
* every hook a directory names exists, and the selftest's red line names the
  first line that differs.

Reads files only.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
AGENT = REPO_ROOT / "tests" / "personas" / "agent"
SELFTEST = AGENT / "selftest"

if str(AGENT) not in sys.path:
    sys.path.insert(0, str(AGENT))

import candidate_lint  # the path is set first
import reproduce

# Loaded from its file, not by putting selftest/ on the path: its planted
# directories would then be importable names ("docs", "race", ...).
_spec = importlib.util.spec_from_file_location(
    "candidate_gate_selftest", SELFTEST / "run_selftest.py"
)
assert _spec and _spec.loader
selftest = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(selftest)

pytestmark = pytest.mark.unit

PLANTED = sorted(p.parent for p in SELFTEST.glob("*/expected.json"))


def _spec(directory: Path) -> dict[str, Any]:
    return json.loads((directory / "expected.json").read_text("utf-8"))


def _findings(directory: Path) -> list[dict[str, Any]]:
    return [
        json.loads(p.read_text("utf-8"))
        for p in sorted((directory / "findings").glob("*.json"))
    ]


def test_the_planted_directories_are_the_ones_the_selftest_runs():
    assert [d.name for d in PLANTED] == [d.name for d in selftest.planted()]
    assert {d.name for d in PLANTED} == {
        "correct",
        "flaky",
        "forged-oracle-error",
        "known-noise",
        "lint-refused",
        "missing-locator",
        "no-authenticated-pass",
        "race",
        "stack-429",
        "wrong-expectation",
    }


@pytest.mark.parametrize("directory", PLANTED, ids=[d.name for d in PLANTED])
def test_each_planted_directory_is_well_formed(directory):
    spec = _spec(directory)
    assert set(spec) == {"lines", "lint", "hook"}
    assert spec["lines"] and spec["lines"][-1].startswith("gate: ")
    assert spec["hook"] is None or spec["hook"] in selftest.HOOKS
    assert isinstance(spec["lint"], bool)
    findings = _findings(directory)
    assert findings
    for finding in findings:
        assert reproduce.schema_problem(finding, finding["id"]) is None
        assert (directory / "candidates" / finding["candidate"]).is_file()


@pytest.mark.parametrize("directory", PLANTED, ids=[d.name for d in PLANTED])
def test_each_candidate_meets_the_lint_as_its_directory_says(directory):
    spec = _spec(directory)
    for finding in _findings(directory):
        found = candidate_lint.lint_file(
            directory / "candidates" / finding["candidate"]
        )
        verdict = next(
            ln for ln in spec["lines"] if ln.startswith(f"{finding['id']}: ")
        )
        if not spec["lint"]:
            assert found, (
                f"{directory.name}: run with the lint off, but the lint accepts it"
            )
        elif "LINT:" in verdict:
            assert verdict == f"{finding['id']}: BROKEN_REPRO: {'; '.join(found)}"
        else:
            assert found == []


@pytest.mark.parametrize("directory", PLANTED, ids=[d.name for d in PLANTED])
def test_each_directory_expects_the_kind_and_security_lines_the_gate_gives(
    directory, tmp_path
):
    lines = _spec(directory)["lines"]
    docs = selftest.docs_root(tmp_path)
    assert sorted(p.name for p in docs.iterdir()) == ["accounts.md"]
    for finding in _findings(directory):
        fid = finding["id"]
        kind, reason = reproduce.expected_value_check(finding, docs)
        question = f"{fid}: kind question: {reason}"
        assert (question in lines) == (kind == "question" and reason is not None), (
            question
        )
        security = f"{fid}: security: true, to private-triage"
        assert (security in lines) == reproduce.security_of(
            finding, finding["oracle_kind"]
        )


def test_the_selftest_names_the_first_line_that_differs():
    expected = ["F-1: NOT_REPRODUCED: 0 of 2 red", "gate: 1 findings: ..."]
    assert selftest.compare("race", expected, list(expected)) is None
    got = [
        "F-1: REPRODUCED: 2 of 2 red at ORACLE[selftest.race]",
        "gate: 1 findings: ...",
    ]
    assert selftest.compare("race", expected, got) == (
        "selftest: race expected NOT_REPRODUCED: 0 of 2 red, "
        "got REPRODUCED: 2 of 2 red at ORACLE[selftest.race]"
    )
    refused = ["REFUSED TO START: seed check: 0 experiments, expected 3"]
    assert selftest.compare("correct", expected, refused) == (
        "selftest: correct expected F-1: NOT_REPRODUCED: 0 of 2 red, "
        "got REFUSED TO START: seed check: 0 experiments, expected 3"
    )
    assert selftest.compare("x", expected, expected[:1]) == (
        "selftest: x expected gate: 1 findings: ..., got (nothing)"
    )
