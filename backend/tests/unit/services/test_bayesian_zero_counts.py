"""The Bayesian decision on zero conversions in every arm: the safe side (#2599).

The rollback pages say what a release before 0.54.0 can answer for a metric
set up in 0.54.0, which it reads as zero in every arm: if Bayesian analysis
is on, its Bayesian ``decision`` can still read ``STOP_WINNER`` from those
zeros when the arms differ in size (with the default prior, when an arm has
under 3% of the users), as it can for any experiment before its first
conversion. That release decides with ``should_stop`` alone on the numbers
``BayesianService.analyze`` computes (the posteriors, the probabilities to be
best and the expected losses, which #2719 leaves unchanged). Since #2719 this
release's own ``analyze`` answers ``CONTINUE`` for every such case, because no
arm has 10 conversions, so it can no longer stand in for the release before:
this file decides each case with ``should_stop`` on ``analyze``'s numbers,
the earlier release's rule, and holds the sentence's safe side there, as a
pure function: every arm at zero conversions, and

* with the default config, two arms, the smaller at 3% of the users rounded
  up, for 34 to 100,000 users, in either order and either direction:
  ``CONTINUE``;
* with the default config, three arms at 3%, 48.5% and 48.5%: ``CONTINUE``;
* two equal arms under the priors (0.5, 0.5), (1, 1), (2, 2) and (10, 10):
  ``CONTINUE``.

With every count zero and the default prior, the smaller arm's probability
to be best is (1 + n_larger) / (2 + n_total), at most 0.970 at 3%, below
``PROB_BEST_THRESHOLD`` (0.975) by about nine Monte Carlo standard errors at
the API's 100,000 draws; a threshold of 0.96 turns the 3% rows from 100
users up into ``STOP_WINNER``. Under the 3% the rule can stop, and with a prior
alpha above 1 it can stop at much less uneven splits; neither is asserted
here (#2719 changed this release's rule, not the earlier one's).
"""

from __future__ import annotations

from typing import List

import pytest

from backend.app.schemas.bayesian import BayesianConfig, BayesianDecision
from backend.app.services.bayesian_service import BayesianService, should_stop

pytestmark = pytest.mark.unit

#: Totals of users across the two arms.
TOTALS = (34, 100, 1_000, 10_000, 100_000)
#: Totals for three arms at 3%, 48.5% and 48.5%, each a whole number of users.
THREE_ARM_TOTALS = (200, 1_000, 10_000, 100_000)
#: Each analysis runs under these seeds: the fallback derived from the
#: posteriors (what a caller without a seed gets) and two fixed ones.
SEEDS = (None, 2599, 2719)
PRIORS = ((0.5, 0.5), (1.0, 1.0), (2.0, 2.0), (10.0, 10.0))


def _three_percent(total: int) -> int:
    """3% of *total* users, rounded up, in integers (0.03 * 100 is not 3)."""
    return -(-3 * total // 100)


def _zeros(sizes: List[int]) -> List[dict]:
    return [{"conversions": 0, "total": n} for n in sizes]


def _decisions(service: BayesianService, sizes: List[int], lower_is_better: bool):
    """The release before 0.54.0's decision on each seed: ``should_stop`` on
    the posteriors, with the probabilities to be best and the expected losses
    ``analyze`` computed from them (in the metric's direction)."""
    out = []
    for seed in SEEDS:
        result = service.analyze(
            _zeros(sizes), seed=seed, lower_is_better=lower_is_better
        )
        decision = should_stop(
            result["posteriors"],
            service.config,
            losses=result["expected_loss"],
            ptbb=result["probability_to_be_best"],
        )
        out.append((seed, decision, result["probability_to_be_best"]))
    return out


@pytest.mark.parametrize("lower_is_better", [False, True], ids=["higher", "lower"])
@pytest.mark.parametrize("small_first", [True, False], ids=["small 1st", "small 2nd"])
@pytest.mark.parametrize("total", TOTALS)
def test_two_arms_with_one_at_3_percent_of_the_users_continue(
    total, small_first, lower_is_better
):
    small = _three_percent(total)
    sizes = [small, total - small] if small_first else [total - small, small]
    for seed, decision, ptbb in _decisions(BayesianService(), sizes, lower_is_better):
        assert decision == BayesianDecision.CONTINUE, (sizes, seed, decision, ptbb)


@pytest.mark.parametrize("lower_is_better", [False, True], ids=["higher", "lower"])
@pytest.mark.parametrize("total", THREE_ARM_TOTALS)
def test_three_arms_at_3_and_48_5_percent_continue(total, lower_is_better):
    small = 3 * total // 100
    rest = (total - small) // 2
    sizes = [small, rest, rest]
    assert small * 100 == 3 * total and small + 2 * rest == total, sizes
    for seed, decision, ptbb in _decisions(BayesianService(), sizes, lower_is_better):
        assert decision == BayesianDecision.CONTINUE, (sizes, seed, decision, ptbb)


@pytest.mark.parametrize("per_arm", [50, 5_000])
@pytest.mark.parametrize("prior", PRIORS, ids=[f"{a}-{b}" for a, b in PRIORS])
def test_equal_arms_continue_under_every_prior(prior, per_arm):
    alpha, beta = prior
    service = BayesianService(BayesianConfig(alpha=alpha, beta=beta))
    for seed, decision, ptbb in _decisions(service, [per_arm, per_arm], False):
        assert decision == BayesianDecision.CONTINUE, (
            prior,
            per_arm,
            seed,
            decision,
            ptbb,
        )
