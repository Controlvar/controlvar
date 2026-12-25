"""Two ShopLab experiments are seeded with decision criteria (#2598).

``backend/scripts/seed_shoplab.py`` gives the hero banner a target of +10%
(relative) and a 7-day minimum, and the buy button what the dashboard's guided
setup sends, a 7-day minimum and no target. The bandit cannot have criteria,
and the checkout flow has none, so its results answer as before. Each is
stored as a create through the API stores it, and reads back as the results
read it. Nothing here reaches a database.
"""

from __future__ import annotations

import pytest

from backend.app.services.decision import Criteria, Target, parse_criteria
from backend.scripts import seed_shoplab

pytestmark = [pytest.mark.unit]

HERO = {"target_effect": {"kind": "relative", "value": 0.1}, "min_runtime_days": 7}
BUY_BUTTON = {"target_effect": None, "min_runtime_days": 7}


def _stored() -> dict:
    return {
        spec["key"]: seed_shoplab._decision_criteria(spec)
        for spec in seed_shoplab.EXPERIMENTS
    }


def test_the_hero_banner_and_the_buy_button_have_criteria_and_the_others_none():
    assert _stored() == {
        "shoplab_hero_banner": HERO,
        "shoplab_plp_sort": None,
        "shoplab_pdp_buy_button": BUY_BUTTON,
        "shoplab_checkout_flow": None,
    }


def test_the_seeded_criteria_read_as_the_results_read_them():
    stored = _stored()
    assert parse_criteria(stored["shoplab_hero_banner"], proportion_lead=True) == (
        Criteria(target=Target("relative", 0.1), min_runtime_days=7)
    )
    assert parse_criteria(stored["shoplab_pdp_buy_button"], proportion_lead=True) == (
        Criteria(target=None, min_runtime_days=7)
    )


def test_the_experiments_with_criteria_are_not_bandits():
    """A bandit's criteria are refused by the API and read as INCONCLUSIVE."""
    for spec in seed_shoplab.EXPERIMENTS:
        if seed_shoplab._decision_criteria(spec) is not None:
            assert spec["optimization_type"] == "fixed", spec["key"]
