"""
The seeded ShopLab experiments are decided from their criteria (#2598).

``backend/scripts/seed_shoplab.py`` gives the hero banner a target of +10%
and a 7-day minimum, and the buy button a 7-day minimum and no target, then
seeds 14 days of history for each from a random stream of its own, so the
counts are the same on every run. Seeded and read at a fixed moment:

* The hero banner's ``video_hero`` has 1,973 users and its ``control``
  2,027, against the primary metric's minimum of 2,000 per variant. The
  sample ratio, the 14 days against 7, and the effect (it reaches the target
  on the always-valid sequence) are met; the users are not. So the verdict is
  ``CONTINUE_TESTING``, and the first check that is not met, the one the
  results give as the reason, is "Enough users: video_hero 1,973 of 2,000
  per variant (27 more)." The results still name ``video_hero`` the winner
  (``has_winner``): it is the verdict that waits.
* The buy button has four arms and a minimum of 4,000 per variant, and its
  fewest is ``green_buy_now`` with 959. Sequential testing compares the
  control with the first treatment only, so the other two are not assessed.

A results answer that let the effect ship past the minimum sample size, or
that gave another check as the reason, fails here. ``/results`` is read
uncached, through the route, as the dashboard reads it.
"""

from __future__ import annotations

import importlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

import pytest
from freezegun import freeze_time

from backend.app.models.experiment import Experiment
from backend.scripts import seed_shoplab

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

#: When the seed runs and the results are read: 14 days after the start.
MOMENT = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
HERO = "shoplab_hero_banner"
BUY_BUTTON = "shoplab_pdp_buy_button"


@pytest.fixture(autouse=True)
def _imported():
    # Importing statsmodels (and pandas) under a frozen clock does not finish.
    importlib.import_module("statsmodels.stats.power")


@pytest.fixture
def seeded(db_session, admin_user, monkeypatch, tmp_path) -> Dict[str, Experiment]:
    """The ShopLab experiments, with the seed's history for the two with
    criteria; removed before and after, with the key files the reset touches
    the test's own."""
    for name in dir(seed_shoplab):
        if name.endswith("_FILE") and isinstance(getattr(seed_shoplab, name), Path):
            monkeypatch.setattr(seed_shoplab, name, tmp_path / name)
    seed_shoplab.reset_shoplab(db_session)
    with freeze_time(MOMENT, real_asyncio=True):
        experiments = seed_shoplab.seed_experiments(db_session, admin_user)
        seed_shoplab.seed_history(
            db_session,
            {key: experiments[key] for key in (HERO, BUY_BUTTON)},
            seed_shoplab.DEFAULT_HISTORY_USERS,
        )
    yield experiments
    db_session.rollback()
    seed_shoplab.reset_shoplab(db_session)


def _summary(client, experiment: Experiment) -> Dict[str, Any]:
    with freeze_time(MOMENT, real_asyncio=True):
        response = client.get(
            f"/api/v1/results/{experiment.id}", params={"use_cache": "false"}
        )
    assert response.status_code == 200, response.text
    return response.json()["summary"]


def _first_not_met(reasons: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The first check that is not met, in the order the results list them:
    sample ratio, guardrails, runtime, users, each treatment's effect."""
    return next(r for r in reasons if r["status"] != "met")


@pytest.mark.regression
def test_the_hero_banner_waits_for_27_more_users_in_video_hero(admin_client, seeded):
    hero = seeded[HERO]
    assert hero.decision_criteria == {
        "target_effect": {"kind": "relative", "value": 0.1},
        "min_runtime_days": 7,
    }
    summary = _summary(admin_client, hero)
    decision = summary["decision"]
    floor = "Enough users: video_hero 1,973 of 2,000 per variant (27 more)."

    assert summary["recommendation"] == "CONTINUE_TESTING"
    assert summary["recommendation_reason"] == floor
    assert decision["verdict"] == "CONTINUE_TESTING"
    first = _first_not_met(decision["reasons"])
    assert (first["code"], first["sentence"]) == ("sample_size", floor)
    assert first["missing"] == "27 more users in video_hero"
    assert decision["reasons"][decision["deciding_reason"]] == first
    # Every other check is met, the effect included: the users alone hold it.
    assert [r["code"] for r in decision["reasons"] if r["status"] != "met"] == [
        "sample_size"
    ]
    # The results still report video_hero as the significant winner; the
    # verdict, not the winner, is what waits for the users.
    video_hero = next(v for v in hero.variants if v.name == "video_hero")
    assert summary["has_winner"] is True
    assert summary["winning_variant_id"] == str(video_hero.id)


def test_the_buy_button_waits_for_its_fewest_arm(admin_client, seeded):
    buy_button = seeded[BUY_BUTTON]
    assert buy_button.decision_criteria == {
        "target_effect": None,
        "min_runtime_days": 7,
    }
    summary = _summary(admin_client, buy_button)
    decision = summary["decision"]
    floor = "Enough users: green_buy_now 959 of 4,000 per variant (3,041 more)."

    assert summary["recommendation"] == "CONTINUE_TESTING"
    assert summary["recommendation_reason"] == floor
    first = _first_not_met(decision["reasons"])
    assert (first["code"], first["sentence"]) == ("sample_size", floor)
    effects = [r for r in decision["reasons"] if r["code"] == "effect"]
    assert len(effects) == 3
    assert [r["status"] for r in effects].count("not_assessed") == 2
    for reason in effects:
        if reason["status"] == "not_assessed":
            assert reason["sentence"].endswith(
                "Sequential testing compares the control with the first treatment only."
            )


def test_the_experiments_without_criteria_answer_as_before(admin_client, seeded):
    """The checkout flow has no criteria: no decision block."""
    checkout = seeded["shoplab_checkout_flow"]
    assert checkout.decision_criteria is None
    assert _summary(admin_client, checkout)["decision"] is None
