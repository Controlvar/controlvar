"""
``frontend/src/tests/fixtures/decision-blocks.json`` is what the server answers
for experiments with decision criteria (#2598).

The dashboard's decision card tests render these answers and assert that every
reason's sentence appears on the card word for word. They are only worth
something if the sentences are ``decide()``'s own, so the file is regenerated
here, in-process, from ``decide()`` and the results path's builders, and
compared: a sentence, a state, an order or a number that moved is a drift. It
reads the file by path and never shells out, so it runs the same in a
checkout, in CI and in ``scripts/core_build.sh``'s copy.

It also pins the cases the card's tests lean on, so a fixture that drifted
together with the generator (both edited in one change) still fails.
"""

from __future__ import annotations

import json
import re

import pytest

from backend.app.schemas.decision_criteria import default_criteria
from backend.scripts import generate_decision_fixtures as generator

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def committed():
    assert generator.FIXTURES_PATH.exists(), (
        "frontend/src/tests/fixtures/decision-blocks.json is missing; run "
        "`python -m backend.scripts.generate_decision_fixtures`"
    )
    return json.loads(generator.FIXTURES_PATH.read_text(encoding="utf-8"))


def _decision(committed, case: str):
    return committed["cases"][case]["results"]["summary"]["decision"]


def test_the_committed_fixtures_are_what_decide_answers(committed):
    generated = json.loads(generator.render(generator.build_fixtures()))
    drift = generator.differences(generated, committed)
    assert drift == [], (
        "decision-blocks.json is out of date: run "
        "`python -m backend.scripts.generate_decision_fixtures`\n"
        + "\n".join(drift[:20])
    )


def test_the_comparison_fails_on_a_moved_sentence(committed):
    """The drift check is not vacuous: one reason's sentence edited, or one
    reason dropped, is a drift."""
    moved = json.loads(json.dumps(committed))
    _decision(moved, "enough_users")["reasons"][2]["sentence"] += " "
    assert generator.differences(committed, moved) != []
    gone = json.loads(json.dumps(committed))
    del _decision(gone, "runtime_pending")["reasons"][1]
    assert generator.differences(committed, gone) != []


def test_the_cases_the_card_tests_lean_on(committed):
    """Each verdict and deciding reason the dashboard tests name."""
    expected = {
        "enough_users": ("CONTINUE_TESTING", "sample_size"),
        "runtime_pending": ("CONTINUE_TESTING", "runtime"),
        "keep_below_target": ("KEEP_CONTROL", "effect"),
        "ship": ("SHIP_VARIANT", "effect"),
        "straddles": ("CONTINUE_TESTING", "effect"),
        "sample_ratio_mismatch": ("INCONCLUSIVE", "sample_ratio"),
        "guardrail_breached": ("KEEP_CONTROL", "guardrail"),
        "guardrail_not_measured": ("CONTINUE_TESTING", "guardrail"),
        "ended_short": ("INCONCLUSIVE", "runtime"),
        "zero_arm": ("CONTINUE_TESTING", "sample_size"),
        "zero_arm_and_breach": ("KEEP_CONTROL", "guardrail"),
        "sample_ratio_not_checked": ("CONTINUE_TESTING", "sample_ratio"),
        "sequential_three_variants": ("SHIP_VARIANT", "effect"),
    }
    for case, (verdict, code) in expected.items():
        decision = _decision(committed, case)
        assert decision["verdict"] == verdict, case
        assert decision["reasons"][decision["deciding_reason"]]["code"] == code, case
    unreadable = _decision(committed, "unreadable")
    assert (unreadable["verdict"], unreadable["reasons"]) == ("INCONCLUSIVE", [])
    assert _decision(committed, "enough_users")["reasons"][2]["sentence"] == (
        "Enough users: video_hero 1,973 of 2,000 per variant (27 more)."
    )
    runtime = _decision(committed, "runtime_pending")["reasons"][1]
    assert runtime["missing"] == "4 more days"
    assert runtime["ready_at"] == "2026-11-13T00:00:00Z"
    assert committed["cases"]["zero_arm"]["zero_arms"] == ["v2"]


#: The dashboard's pre-filled criteria, read as text (the file is never run here).
DASHBOARD_CRITERIA = (
    generator.REPO_ROOT
    / "frontend"
    / "src"
    / "components"
    / "experiments"
    / "decisionCriteria.ts"
)


def test_the_dashboards_default_criteria_are_the_servers():
    """The new-experiment form pre-fills the criteria a create stores for
    ``{}`` (``GET /api/v1/experiments/decision-defaults`` serves them): a
    7-day minimum and no target. The form's constants are read from its
    source, so a server default that moves fails here until the form follows."""
    text = DASHBOARD_CRITERIA.read_text(encoding="utf-8")
    days = re.search(r"^export const DEFAULT_MIN_RUNTIME_DAYS = (\d+);$", text, re.M)
    assert days is not None, "DEFAULT_MIN_RUNTIME_DAYS is not a plain number"
    block = re.search(
        r"^export const DEFAULT_CRITERIA: DecisionCriteria = \{\n(.*?)\n\};$",
        text,
        re.M | re.S,
    )
    assert block is not None, "DEFAULT_CRITERIA is not written as expected"
    assert block.group(1).split("\n") == [
        "  target_effect: null,",
        "  min_runtime_days: DEFAULT_MIN_RUNTIME_DAYS,",
    ]
    assert default_criteria() == {
        "target_effect": None,
        "min_runtime_days": int(days.group(1)),
    }
