"""The Bayesian decision of a conversion metric at uneven splits, with an
empty variant and with no conversions, and its power at an even split (#2719).

``BayesianService.analyze`` decides through
``bayesian_service.proportion_decision``: ``CONTINUE``, with
``decision_reason`` ``too_little_data``, while any variant has fewer than
``MIN_OUTCOME_COUNT`` (10) users who converted or fewer than 10 who did not;
otherwise ``should_stop``, whose ``STOP_WINNER`` needs a probability to be best
of at least 0.975 and an expected loss under ``loss_threshold``. Without the
minimum, at an uneven split with few conversions the prior alone could carry
the smaller variant over 0.975, and a variant with no users could be named the
winner. ``should_stop`` is what every earlier release decided with, so
re-deciding the same analyses with ``MIN_OUTCOME_COUNT`` set to 0 is the
earlier rule exactly: that is the "main" column below, and it is how each gate
here is shown to fail without the minimum.

THE GRID (written once)

* splits: the smaller variant's share of the users, 1%, 2% and 5% (1/99, 2/98,
  5/95), and 50% (50/50);
* rates: 0.05%, 0.2%, 1%, 2% and 5%, the same in both variants (A/A);
* lambda, the smaller variant's expected conversions: 0.01, 0.1, 0.5, 1, 2, 4
  and 5 at every split and rate; 5.5, 7, 10, 20 and 50 at the three uneven
  splits and the 1% rate only;
* users: the smaller variant ``n_s = max(1, round(lambda / rate))``, the larger
  ``n_s * (100 - share) / share`` (an integer for every share above);
* arm order: within each lambda the cells are listed by split, then rate, and
  the smaller variant is first in the 1st, 3rd, 5th ... cell and second in the
  others;
* both directions: each simulated experiment is analysed once as
  higher-is-better and once as lower-is-better, each through ``analyze``;
* 2,000 experiments per cell, one look each, from one numpy Generator per cell
  seeded ``[SEED, share, round(rate * 100000), round(lambda * 100)]``; each
  distinct count tuple is analysed once per direction, at 20,000 Monte Carlo
  draws (not the API's 100,000) and the seed ``analyze`` derives from the
  posteriors, so every count is the same on every run and in any order.

A winner is a ``STOP_WINNER``, counted for the variant leading on the
probability to be best: the smaller or the larger.

THE GATES

* Row 1a: at lambda 4 or less, every cell and direction calls at most 73
  winners for either variant (the 99.9% point of Binomial(2,000, 0.025)) and
  at most 131 in all (the 99.9% point of Binomial(2,000, 0.05)).
* Row 1b: at every lambda, at most 131 in all.
* Row 2: at lambda 4 or less, in each direction, each variant's winners summed
  over the uneven cells are at most the 99.9% point of Binomial(cells x 2,000,
  0.025).
* At lambda 5 and above, no band per variant: the counts are pinned exactly.
  Once the smaller variant expects 5 or more conversions the minimum stops
  binding, and the variant the prior favours (the smaller for
  higher-is-better, the larger for lower-is-better) takes about 2 to 4% of the
  experiments while the other takes 0 to 1%; the total stays within 5%. That
  residual is recorded here, not gated.
* Row 3, power at 50/50: 2% v 4% at 1,000 users per variant and 1% v 2% at
  2,000 keep at least 99% of the earlier rule's winners on the same draws
  (every variant there expects at least 20 of each outcome); a minimum of 15,
  or of 10**9, falls under that. The losses the minimum accepts (5% v 15% at
  100 per variant, 2% v 6% at 250, 10% v 20% at 100, 1% v 2% at 1,000 and at
  1,500, and 90/10 lower-is-better, 2% v 1.4% at 10,000 users) and the
  recovery at 5% v 15% with 300 per variant are pinned exactly, with the
  earlier rule's counts beside them. 242b
  (``test_bayesian_stop_winner.py``) is unchanged: its smallest arm has
  hundreds of each outcome.
* Row 4: on every experiment of every test here, the minimum only removes
  stops: wherever the decision is a stop, the earlier rule gives the same stop
  on the same variant.
* Row 5: zero conversions in every variant never stop, at any split, size or
  number of variants, in either direction.
* Row 6: a variant with no users is never the winner, and the decision is
  ``CONTINUE`` with ``too_little_data`` for 2 to 5 variants.
* Row 7: three variants at 1/49.5/49.5 and 1/1/98: at lambda 0.1, at most 73
  winners for any variant; at lambda 5, pinned.
* The equivalence decision (a ``rope``) needs the minimum too: its cost at
  50/50 is pinned, with the earlier rule's count beside it.

Each test asserts its bands before its exact counts: a change in numpy's
random stream reads as an exact mismatch with the bands holding, a change in
the rule as a band failing. The earlier rule's counts are pinned beside each,
and ``test_the_earlier_rule_fails_rows_1a_2_and_7`` holds those pinned counts to
the gates, so a minimum that stopped binding would fail both the exact counts
and that test.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
import pytest
from scipy.stats import binom

from backend.app.schemas.bayesian import BayesianConfig, BayesianDecision
from backend.app.services import bayesian_service
from backend.app.services.bayesian_service import BayesianService, should_stop

pytestmark = pytest.mark.unit

SEED = 2719
SIMS = 2_000
MC_SAMPLES = 20_000

#: binom.ppf(.999, 2000, .05) and binom.ppf(.999, 2000, .025).
MAX_TOTAL = 131
MAX_PER_ARM = 73

#: The smaller variant's share, in percent; 50 is the even split.
SPLITS = (1, 2, 5)
EVEN = 50
RATES = (0.0005, 0.002, 0.01, 0.02, 0.05)
LAMBDAS_EVERY_RATE = (0.01, 0.1, 0.5, 1, 2, 4, 5)
LAMBDAS_AT_ONE_PERCENT = (5.5, 7, 10, 20, 50)
LAMBDAS = LAMBDAS_EVERY_RATE + LAMBDAS_AT_ONE_PERCENT
#: The largest lambda whose bands per variant are gated.
GATED_UP_TO = 4

HIGHER, LOWER = "higher", "lower"
DIRECTIONS = (HIGHER, LOWER)

WINNER = BayesianDecision.STOP_WINNER


@dataclass(frozen=True)
class Read:
    """One analysis, as ``analyze`` answered it, kept for re-deciding."""

    observations: Tuple[Tuple[int, int], ...]
    posteriors: Tuple[dict, ...]
    ptbb: Tuple[float, ...]
    losses: Tuple[float, ...]
    decision: BayesianDecision
    reason: Optional[str]

    @property
    def leader(self) -> int:
        return max(range(len(self.ptbb)), key=self.ptbb.__getitem__)


def _observations(counts: Sequence[Tuple[int, int]]) -> List[dict]:
    return [{"conversions": c, "total": n} for c, n in counts]


def _analyse(counts: Tuple[Tuple[int, int], ...], lower_is_better: bool) -> Read:
    """``analyze``'s answer, with nothing of it replaced."""
    result = BayesianService().analyze(
        _observations(counts),
        n_samples=MC_SAMPLES,
        seed=None,
        lower_is_better=lower_is_better,
    )
    return Read(
        observations=counts,
        posteriors=tuple(result["posteriors"]),
        ptbb=tuple(result["probability_to_be_best"]),
        losses=tuple(result["expected_loss"]),
        decision=result["decision"],
        reason=result["decision_reason"],
    )


_draw_posterior_samples = bayesian_service._draw_posterior_samples


@lru_cache(maxsize=1)
def _shared_draw(
    posteriors: Tuple[Tuple[float, float], ...], n_samples: int, seed: int
) -> np.ndarray:
    """The draw ``analyze`` makes, kept for the next analysis: both directions
    of an experiment use the same one. Read-only, so neither can change it."""
    samples = _draw_posterior_samples(
        [{"alpha": a, "beta": b} for a, b in posteriors], n_samples, seed
    )
    samples.setflags(write=False)
    return samples


@lru_cache(maxsize=None)
def _read(counts: Tuple[Tuple[int, int], ...], lower_is_better: bool) -> Read:
    """:func:`_analyse`, faster: the two directions share one draw, and the
    credible intervals, which a ``Read`` does not hold, are not computed.
    ``test_aa_false_winners_at_uneven_splits`` compares the two."""
    with pytest.MonkeyPatch.context() as m:
        m.setattr(
            bayesian_service,
            "_draw_posterior_samples",
            lambda posteriors, n_samples, seed: _shared_draw(
                tuple((p["alpha"], p["beta"]) for p in posteriors), n_samples, seed
            ),
        )
        m.setattr(
            bayesian_service,
            "compute_credible_interval",
            lambda posterior, level: (math.nan, math.nan),
        )
        return _analyse(counts, lower_is_better)


_DEFAULT = BayesianConfig()


def _redecide(read: Read) -> BayesianDecision:
    """``read`` decided again through ``proportion_decision``, at whatever
    ``MIN_OUTCOME_COUNT`` is now, from the probabilities and losses already
    computed (nothing is drawn: there is no ``rope``)."""
    decision, _ = bayesian_service.proportion_decision(
        _observations(read.observations),
        list(read.posteriors),
        _DEFAULT,
        losses=list(read.losses),
        ptbb=list(read.ptbb),
    )
    return decision


def _redecided(
    reads: Sequence[Read], minimum: int, monkeypatch
) -> List[BayesianDecision]:
    """Every read decided again with ``MIN_OUTCOME_COUNT`` set to ``minimum``
    (0 is the earlier rule). Read first, at the real minimum: nothing is
    analysed while the constant is planted."""
    with monkeypatch.context() as m:
        m.setattr(bayesian_service, "MIN_OUTCOME_COUNT", minimum)
        return [_redecide(read) for read in reads]


def _earlier(reads: Sequence[Read], monkeypatch) -> List[BayesianDecision]:
    """The earlier rule's decision on each read: ``should_stop`` alone, on the
    probabilities and losses already computed. Each must also be what
    ``proportion_decision`` gives with the minimum at 0 (the no-op plant), so
    a change to that function beyond the minimum fails here."""
    noop = _redecided(reads, 0, monkeypatch)
    earlier = [
        should_stop(
            list(r.posteriors), _DEFAULT, losses=list(r.losses), ptbb=list(r.ptbb)
        )
        for r in reads
    ]
    moved = [(r.observations, a, b) for r, a, b in zip(reads, noop, earlier) if a != b]
    assert moved == [], f"the minimum at 0 is not the earlier rule: {moved[:3]}"
    return earlier


def _only_removes_stops(read: Read, earlier: BayesianDecision) -> None:
    """Row 4: a stop under the minimum is the earlier rule's, on the same
    variant (``should_stop`` names the leader, and the reads are shared)."""
    if read.decision != BayesianDecision.CONTINUE:
        assert earlier == read.decision, (read.observations, read.decision, earlier)
    else:
        assert read.reason in (None, bayesian_service.TOO_LITTLE_DATA), read.reason
        if read.reason is None:
            assert earlier == BayesianDecision.CONTINUE, (read.observations, earlier)


# ---------------------------------------------------------------------------
# The grid
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Cell:
    share: int
    rate: float
    lam: float
    small_first: bool

    @property
    def label(self) -> str:
        return f"{self.share}/{100 - self.share} {self.rate:.2%}"

    @property
    def users(self) -> Tuple[int, int]:
        small = max(1, round(self.lam / self.rate))
        return small, small * (100 - self.share) // self.share

    @property
    def uneven(self) -> bool:
        return self.share != EVEN


def cells_at(lam: float) -> List[Cell]:
    if lam in LAMBDAS_EVERY_RATE:
        pairs = [(share, rate) for share in SPLITS + (EVEN,) for rate in RATES]
    else:
        pairs = [(share, 0.01) for share in SPLITS]
    return [
        Cell(share, rate, lam, small_first=(ordinal % 2 == 0))
        for ordinal, (share, rate) in enumerate(pairs)
    ]


def _draws(cell: Cell) -> Tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(
        [SEED, cell.share, round(cell.rate * 100_000), round(cell.lam * 100)]
    )
    n_small, n_large = cell.users
    return rng.binomial(n_small, cell.rate, SIMS), rng.binomial(
        n_large, cell.rate, SIMS
    )


#: (small, large) winners, higher-is-better then lower-is-better.
Counts = Tuple[int, int, int, int]


def count_cell(cell: Cell, monkeypatch) -> Tuple[Counts, Counts]:
    """(this rule's counts, the earlier rule's counts) for one cell."""
    n_small, n_large = cell.users
    small, large = _draws(cell)
    small_at = 0 if cell.small_first else 1
    keyed = []
    for cs, cl in zip(small.tolist(), large.tolist()):
        pair = ((cs, n_small), (cl, n_large))
        counts = pair if cell.small_first else pair[::-1]
        for direction in DIRECTIONS:
            keyed.append((direction, _read(counts, direction == LOWER)))
    earlier = _earlier([read for _, read in keyed], monkeypatch)
    ours = {HIGHER: [0, 0], LOWER: [0, 0]}
    theirs = {HIGHER: [0, 0], LOWER: [0, 0]}
    for (direction, read), before in zip(keyed, earlier):
        _only_removes_stops(read, before)
        arm = 0 if read.leader == small_at else 1
        if read.decision == WINNER:
            ours[direction][arm] += 1
        if before == WINNER:
            theirs[direction][arm] += 1
    return (
        (*ours[HIGHER], *ours[LOWER]),
        (*theirs[HIGHER], *theirs[LOWER]),
    )


def aggregate_bound(cells: int) -> int:
    """The 99.9% point of one variant's winners summed over ``cells`` A/A
    cells, each at the per-variant rate 0.025."""
    return int(binom.ppf(0.999, cells * SIMS, 0.025))


def band_failures(
    table: Dict[str, Counts], lam: float
) -> Tuple[List[str], List[str], List[str]]:
    """(cell-directions over 73 for a variant, cell-directions over 131 in
    all, aggregates over their bound) of a table of counts at ``lam``; the
    per-variant and aggregate lists are empty above ``GATED_UP_TO``."""
    per_arm, total, aggregate = [], [], []
    for label, (hs, hl, ls, ll) in table.items():
        for direction, (s, lg) in ((HIGHER, (hs, hl)), (LOWER, (ls, ll))):
            if s + lg > MAX_TOTAL:
                total.append(f"{label} {direction} {s}+{lg}")
            if lam <= GATED_UP_TO and max(s, lg) > MAX_PER_ARM:
                per_arm.append(f"{label} {direction} {s}|{lg}")
    if lam <= GATED_UP_TO:
        uneven = {k: v for k, v in table.items() if not k.startswith(f"{EVEN}/")}
        bound = aggregate_bound(len(uneven))
        for direction, offset in ((HIGHER, 0), (LOWER, 2)):
            for arm, name in ((0, "small"), (1, "large")):
                summed = sum(v[offset + arm] for v in uneven.values())
                if summed > bound:
                    aggregate.append(f"{direction} {name} {summed} > {bound}")
    return per_arm, total, aggregate


# ---------------------------------------------------------------------------
# Pinned counts per cell: (this rule's, the earlier rule's), each (small,
# large) winners higher-is-better, then (small, large) lower-is-better.
# ---------------------------------------------------------------------------

AA_COUNTS: Dict[float, Dict[str, Tuple[Counts, Counts]]] = {
    0.01: {
        "1/99 0.05%": ((0, 0, 0, 0), (1513, 0, 0, 1513)),
        "1/99 0.20%": ((0, 0, 0, 0), (770, 0, 0, 770)),
        "1/99 1.00%": ((0, 0, 0, 0), (742, 0, 0, 742)),
        "1/99 2.00%": ((0, 0, 0, 0), (322, 0, 0, 322)),
        "1/99 5.00%": ((0, 0, 0, 0), (108, 0, 0, 108)),
        "2/98 0.05%": ((0, 0, 0, 0), (1245, 0, 0, 1245)),
        "2/98 0.20%": ((0, 0, 0, 0), (1221, 0, 0, 1221)),
        "2/98 1.00%": ((0, 0, 0, 0), (25, 0, 0, 25)),
        "2/98 2.00%": ((0, 0, 0, 0), (46, 0, 0, 46)),
        "2/98 5.00%": ((0, 0, 0, 0), (96, 0, 0, 96)),
        "5/95 0.05%": ((0, 0, 0, 0), (22, 0, 0, 22)),
        "5/95 0.20%": ((0, 0, 0, 0), (26, 0, 0, 26)),
        "5/95 1.00%": ((0, 0, 0, 0), (17, 0, 0, 17)),
        "5/95 2.00%": ((0, 0, 0, 0), (31, 0, 0, 31)),
        "5/95 5.00%": ((0, 0, 0, 0), (61, 0, 0, 61)),
        "50/50 0.05%": ((0, 0, 0, 0), (0, 0, 0, 0)),
        "50/50 0.20%": ((0, 0, 0, 0), (0, 0, 0, 0)),
        "50/50 1.00%": ((0, 0, 0, 0), (0, 0, 0, 0)),
        "50/50 2.00%": ((0, 0, 0, 0), (0, 0, 0, 0)),
        "50/50 5.00%": ((0, 0, 0, 0), (0, 0, 0, 0)),
    },
    0.1: {
        "1/99 0.05%": ((0, 0, 0, 0), (239, 0, 0, 239)),
        "1/99 0.20%": ((0, 0, 0, 0), (188, 0, 0, 188)),
        "1/99 1.00%": ((0, 0, 0, 0), (209, 0, 0, 209)),
        "1/99 2.00%": ((0, 0, 0, 0), (192, 0, 0, 192)),
        "1/99 5.00%": ((0, 0, 0, 0), (167, 0, 0, 167)),
        "2/98 0.05%": ((0, 0, 0, 0), (208, 0, 0, 208)),
        "2/98 0.20%": ((0, 0, 0, 0), (210, 0, 0, 210)),
        "2/98 1.00%": ((0, 0, 0, 0), (194, 0, 0, 194)),
        "2/98 2.00%": ((0, 0, 0, 0), (199, 0, 0, 199)),
        "2/98 5.00%": ((0, 0, 0, 0), (176, 0, 0, 176)),
        "5/95 0.05%": ((0, 0, 0, 0), (153, 0, 0, 153)),
        "5/95 0.20%": ((0, 0, 0, 0), (161, 0, 0, 161)),
        "5/95 1.00%": ((0, 0, 0, 0), (161, 0, 0, 161)),
        "5/95 2.00%": ((0, 0, 0, 0), (130, 0, 0, 130)),
        "5/95 5.00%": ((0, 0, 0, 0), (133, 0, 0, 133)),
        "50/50 0.05%": ((0, 0, 0, 0), (0, 0, 0, 0)),
        "50/50 0.20%": ((0, 0, 0, 0), (0, 0, 0, 0)),
        "50/50 1.00%": ((0, 0, 0, 0), (0, 0, 0, 0)),
        "50/50 2.00%": ((0, 0, 0, 0), (0, 0, 0, 0)),
        "50/50 5.00%": ((0, 0, 0, 0), (0, 0, 0, 0)),
    },
    0.5: {
        "1/99 0.05%": ((0, 0, 0, 0), (174, 0, 0, 174)),
        "1/99 0.20%": ((0, 0, 0, 0), (152, 0, 0, 152)),
        "1/99 1.00%": ((0, 0, 0, 0), (165, 0, 0, 165)),
        "1/99 2.00%": ((0, 0, 0, 0), (181, 0, 0, 181)),
        "1/99 5.00%": ((0, 0, 0, 0), (135, 0, 0, 135)),
        "2/98 0.05%": ((0, 0, 0, 0), (164, 0, 0, 164)),
        "2/98 0.20%": ((0, 0, 0, 0), (129, 0, 0, 129)),
        "2/98 1.00%": ((0, 0, 0, 0), (132, 0, 0, 132)),
        "2/98 2.00%": ((0, 0, 0, 0), (143, 0, 0, 143)),
        "2/98 5.00%": ((0, 0, 0, 0), (139, 0, 0, 139)),
        "5/95 0.05%": ((0, 0, 0, 0), (118, 0, 0, 118)),
        "5/95 0.20%": ((0, 0, 0, 0), (147, 0, 0, 147)),
        "5/95 1.00%": ((0, 0, 0, 0), (126, 0, 0, 126)),
        "5/95 2.00%": ((0, 0, 0, 0), (116, 0, 0, 116)),
        "5/95 5.00%": ((0, 0, 0, 0), (102, 0, 0, 102)),
        "50/50 0.05%": ((0, 0, 0, 0), (0, 0, 0, 0)),
        "50/50 0.20%": ((0, 0, 0, 0), (0, 0, 0, 0)),
        "50/50 1.00%": ((0, 0, 0, 0), (0, 0, 0, 0)),
        "50/50 2.00%": ((0, 0, 0, 0), (1, 0, 0, 1)),
        "50/50 5.00%": ((0, 0, 0, 0), (0, 0, 0, 0)),
    },
    1: {
        "1/99 0.05%": ((0, 0, 0, 0), (131, 0, 0, 131)),
        "1/99 0.20%": ((0, 0, 0, 0), (118, 0, 0, 118)),
        "1/99 1.00%": ((0, 0, 0, 0), (119, 0, 0, 119)),
        "1/99 2.00%": ((0, 0, 0, 0), (149, 0, 0, 149)),
        "1/99 5.00%": ((0, 0, 0, 0), (123, 0, 0, 123)),
        "2/98 0.05%": ((0, 0, 0, 0), (130, 0, 0, 130)),
        "2/98 0.20%": ((0, 0, 0, 0), (99, 0, 0, 99)),
        "2/98 1.00%": ((0, 0, 0, 0), (117, 0, 0, 117)),
        "2/98 2.00%": ((0, 0, 0, 0), (110, 0, 0, 110)),
        "2/98 5.00%": ((0, 0, 0, 0), (117, 0, 0, 117)),
        "5/95 0.05%": ((0, 0, 0, 0), (113, 0, 0, 113)),
        "5/95 0.20%": ((0, 0, 0, 0), (99, 0, 0, 99)),
        "5/95 1.00%": ((0, 0, 0, 0), (90, 0, 0, 90)),
        "5/95 2.00%": ((0, 0, 0, 0), (103, 0, 0, 103)),
        "5/95 5.00%": ((0, 0, 0, 0), (100, 0, 0, 100)),
        "50/50 0.05%": ((0, 0, 0, 0), (6, 3, 3, 6)),
        "50/50 0.20%": ((0, 0, 0, 0), (2, 0, 0, 2)),
        "50/50 1.00%": ((0, 0, 0, 0), (0, 3, 3, 0)),
        "50/50 2.00%": ((0, 0, 0, 0), (1, 2, 2, 1)),
        "50/50 5.00%": ((0, 0, 0, 0), (3, 9, 9, 3)),
    },
    2: {
        "1/99 0.05%": ((0, 0, 0, 0), (112, 0, 0, 112)),
        "1/99 0.20%": ((0, 0, 0, 0), (87, 0, 0, 87)),
        "1/99 1.00%": ((0, 0, 0, 0), (115, 0, 0, 115)),
        "1/99 2.00%": ((0, 0, 0, 0), (97, 0, 0, 97)),
        "1/99 5.00%": ((0, 0, 0, 0), (93, 0, 0, 93)),
        "2/98 0.05%": ((0, 0, 0, 0), (85, 0, 0, 85)),
        "2/98 0.20%": ((0, 0, 0, 0), (111, 0, 0, 111)),
        "2/98 1.00%": ((0, 0, 0, 0), (89, 0, 0, 89)),
        "2/98 2.00%": ((0, 0, 0, 0), (85, 0, 0, 85)),
        "2/98 5.00%": ((0, 0, 0, 0), (104, 0, 0, 104)),
        "5/95 0.05%": ((0, 0, 0, 0), (74, 0, 0, 74)),
        "5/95 0.20%": ((0, 0, 0, 0), (102, 0, 0, 102)),
        "5/95 1.00%": ((0, 0, 0, 0), (81, 0, 0, 81)),
        "5/95 2.00%": ((0, 0, 0, 0), (87, 0, 0, 87)),
        "5/95 5.00%": ((0, 0, 0, 0), (86, 0, 0, 86)),
        "50/50 0.05%": ((0, 0, 0, 0), (18, 18, 18, 18)),
        "50/50 0.20%": ((0, 0, 0, 0), (17, 20, 20, 17)),
        "50/50 1.00%": ((0, 0, 0, 0), (16, 14, 14, 16)),
        "50/50 2.00%": ((0, 0, 0, 0), (15, 12, 12, 15)),
        "50/50 5.00%": ((0, 0, 0, 0), (11, 13, 13, 11)),
    },
    4: {
        "1/99 0.05%": ((14, 0, 0, 14), (80, 30, 30, 80)),
        "1/99 0.20%": ((12, 0, 0, 12), (94, 35, 35, 94)),
        "1/99 1.00%": ((17, 0, 0, 17), (91, 28, 28, 91)),
        "1/99 2.00%": ((16, 0, 0, 16), (85, 34, 34, 85)),
        "1/99 5.00%": ((11, 0, 0, 11), (81, 30, 30, 81)),
        "2/98 0.05%": ((11, 0, 0, 11), (68, 37, 37, 68)),
        "2/98 0.20%": ((15, 0, 0, 15), (86, 29, 29, 86)),
        "2/98 1.00%": ((19, 0, 0, 19), (87, 25, 25, 87)),
        "2/98 2.00%": ((22, 0, 0, 22), (88, 27, 27, 88)),
        "2/98 5.00%": ((11, 0, 0, 11), (73, 32, 32, 73)),
        "5/95 0.05%": ((22, 0, 0, 22), (92, 33, 33, 92)),
        "5/95 0.20%": ((16, 0, 0, 16), (70, 33, 33, 70)),
        "5/95 1.00%": ((11, 0, 0, 11), (65, 20, 20, 65)),
        "5/95 2.00%": ((15, 0, 0, 15), (73, 32, 32, 73)),
        "5/95 5.00%": ((10, 0, 0, 10), (64, 33, 33, 64)),
        "50/50 0.05%": ((0, 0, 0, 0), (47, 41, 41, 47)),
        "50/50 0.20%": ((0, 0, 0, 0), (31, 38, 38, 31)),
        "50/50 1.00%": ((0, 0, 0, 0), (34, 43, 43, 34)),
        "50/50 2.00%": ((0, 0, 0, 0), (31, 35, 35, 31)),
        "50/50 5.00%": ((0, 0, 0, 0), (33, 36, 36, 33)),
    },
    5: {
        "1/99 0.05%": ((69, 0, 0, 69), (82, 14, 14, 82)),
        "1/99 0.20%": ((56, 0, 0, 56), (70, 12, 12, 70)),
        "1/99 1.00%": ((47, 0, 0, 47), (64, 13, 13, 64)),
        "1/99 2.00%": ((60, 0, 0, 60), (76, 6, 6, 76)),
        "1/99 5.00%": ((49, 0, 0, 49), (58, 13, 13, 58)),
        "2/98 0.05%": ((59, 0, 0, 59), (68, 16, 16, 68)),
        "2/98 0.20%": ((49, 0, 0, 49), (61, 16, 16, 61)),
        "2/98 1.00%": ((51, 0, 0, 51), (65, 15, 15, 65)),
        "2/98 2.00%": ((72, 0, 0, 72), (86, 11, 11, 86)),
        "2/98 5.00%": ((62, 0, 0, 62), (78, 11, 11, 78)),
        "5/95 0.05%": ((56, 0, 0, 56), (78, 26, 26, 78)),
        "5/95 0.20%": ((63, 0, 0, 63), (85, 27, 27, 85)),
        "5/95 1.00%": ((59, 0, 0, 59), (91, 20, 20, 91)),
        "5/95 2.00%": ((53, 0, 0, 53), (78, 23, 23, 78)),
        "5/95 5.00%": ((48, 0, 0, 48), (70, 27, 27, 70)),
        "50/50 0.05%": ((0, 0, 0, 0), (38, 41, 41, 38)),
        "50/50 0.20%": ((0, 0, 0, 0), (29, 44, 44, 29)),
        "50/50 1.00%": ((0, 0, 0, 0), (58, 41, 41, 58)),
        "50/50 2.00%": ((0, 0, 0, 0), (28, 43, 43, 28)),
        "50/50 5.00%": ((0, 0, 0, 0), (38, 30, 30, 38)),
    },
    5.5: {
        "1/99 1.00%": ((80, 0, 0, 80), (80, 31, 31, 80)),
        "2/98 1.00%": ((76, 0, 0, 76), (77, 20, 20, 77)),
        "5/95 1.00%": ((69, 0, 0, 69), (72, 22, 22, 72)),
    },
    7: {
        "1/99 1.00%": ((79, 0, 0, 79), (79, 22, 22, 79)),
        "2/98 1.00%": ((87, 0, 0, 87), (87, 23, 23, 87)),
        "5/95 1.00%": ((75, 0, 0, 75), (75, 32, 32, 75)),
    },
    10: {
        "1/99 1.00%": ((63, 0, 0, 63), (63, 31, 31, 63)),
        "2/98 1.00%": ((71, 0, 0, 71), (71, 41, 41, 71)),
        "5/95 1.00%": ((67, 0, 0, 67), (67, 26, 26, 67)),
    },
    20: {
        "1/99 1.00%": ((66, 35, 35, 66), (66, 46, 46, 66)),
        "2/98 1.00%": ((55, 27, 27, 55), (55, 40, 40, 55)),
        "5/95 1.00%": ((80, 42, 42, 80), (80, 52, 52, 80)),
    },
    50: {
        "1/99 1.00%": ((54, 40, 40, 54), (54, 40, 40, 54)),
        "2/98 1.00%": ((64, 35, 35, 64), (64, 35, 35, 64)),
        "5/95 1.00%": ((52, 49, 49, 52), (52, 49, 49, 52)),
    },
}

#: Under the earlier rule, at each gated lambda: how many of the 40
#: cell-directions call more than 73 winners for a variant, and how many of
#: the 4 aggregates (two directions, two variants) are over their bound.
EARLIER_FAILING_PER_ARM: Dict[float, int] = {
    0.01: 16,
    0.1: 30,
    0.5: 30,
    1: 30,
    2: 30,
    4: 18,
}
EARLIER_FAILING_AGGREGATE: Dict[float, int] = {
    0.01: 2,
    0.1: 2,
    0.5: 2,
    1: 2,
    2: 2,
    4: 2,
}


# ---------------------------------------------------------------------------
# Rows 1 and 2, and the residual at lambda 5 and above
# ---------------------------------------------------------------------------


def test_the_bounds_are_the_binomial_quantiles():
    assert binom.ppf(0.999, SIMS, 0.05) == MAX_TOTAL
    assert binom.ppf(0.999, SIMS, 0.025) == MAX_PER_ARM
    assert aggregate_bound(15) == 835
    assert bayesian_service.MIN_OUTCOME_COUNT == 10
    assert bayesian_service.PROB_BEST_THRESHOLD == 0.975
    assert len(cells_at(1)) == 20 and len(cells_at(10)) == 3


@pytest.mark.regression
@pytest.mark.parametrize("lam", LAMBDAS, ids=lambda lam: f"lambda-{lam}")
def test_aa_false_winners_at_uneven_splits(lam, monkeypatch):
    """Rows 1a, 1b and 2 at one lambda, then the exact counts, this rule's and
    the earlier rule's on the same reads. First, in both directions, one read
    of each cell against the analysis with nothing replaced."""
    for cell in cells_at(lam):
        small, large = (int(draws[0]) for draws in _draws(cell))
        pair = ((small, cell.users[0]), (large, cell.users[1]))
        counts = pair if cell.small_first else pair[::-1]
        for lower in (False, True):
            assert _read(counts, lower) == _analyse(counts, lower), (counts, lower)
    ours: Dict[str, Counts] = {}
    theirs: Dict[str, Counts] = {}
    for cell in cells_at(lam):
        ours[cell.label], theirs[cell.label] = count_cell(cell, monkeypatch)
    per_arm, total, aggregate = band_failures(ours, lam)
    assert (per_arm, total, aggregate) == ([], [], []), ours
    assert {k: (ours[k], theirs[k]) for k in ours} == AA_COUNTS[lam], (ours, theirs)


def test_the_earlier_rule_fails_rows_1a_2_and_7():
    """The no-op minimum (0) is the earlier rule. Its counts, pinned beside
    this rule's and checked on the same reads by the tests above, fail row 1a
    and row 2 at every gated lambda, and row 7 at 1/49.5/49.5 (rows 5 and 6
    assert theirs where they run)."""
    failing_arm = {}
    failing_aggregate = {}
    for lam in LAMBDAS_EVERY_RATE:
        if lam > GATED_UP_TO:
            continue
        earlier = {k: v[1] for k, v in AA_COUNTS[lam].items()}
        per_arm, _, aggregate = band_failures(earlier, lam)
        failing_arm[lam] = len(per_arm)
        failing_aggregate[lam] = len(aggregate)
        assert failing_arm[lam] > 0 and failing_aggregate[lam] > 0, lam
    assert failing_arm == EARLIER_FAILING_PER_ARM, failing_arm
    assert failing_aggregate == EARLIER_FAILING_AGGREGATE, failing_aggregate
    assert max(EARLIER_THREE_ARM_COUNTS["1/49.5/49.5 lambda 0.1"]) > MAX_PER_ARM


# ---------------------------------------------------------------------------
# Row 3: power at an even split (and 90/10 lower-is-better)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PowerCell:
    code: int
    rates: Tuple[float, float]
    users: Tuple[int, int]
    lower_is_better: bool = False

    @property
    def better(self) -> int:
        """The variant whose rate is truly better."""
        if self.lower_is_better:
            return 0 if self.rates[0] < self.rates[1] else 1
        return 0 if self.rates[0] > self.rates[1] else 1


#: name -> cell. The first two must keep 99% of the earlier rule's winners;
#: the rest are pinned as the accepted losses and the recovery.
POWER_CELLS: Dict[str, PowerCell] = {
    "2% v 4% at 1,000 per variant": PowerCell(1, (0.02, 0.04), (1_000, 1_000)),
    "1% v 2% at 2,000 per variant": PowerCell(2, (0.01, 0.02), (2_000, 2_000)),
    "5% v 15% at 100 per variant": PowerCell(3, (0.05, 0.15), (100, 100)),
    "2% v 6% at 250 per variant": PowerCell(4, (0.02, 0.06), (250, 250)),
    "10% v 20% at 100 per variant": PowerCell(5, (0.10, 0.20), (100, 100)),
    "1% v 2% at 1,000 per variant": PowerCell(6, (0.01, 0.02), (1_000, 1_000)),
    "1% v 2% at 1,500 per variant": PowerCell(7, (0.01, 0.02), (1_500, 1_500)),
    "90/10 lower-is-better, 2% v 1.4% at 10,000 users": PowerCell(
        8, (0.02, 0.014), (9_000, 1_000), lower_is_better=True
    ),
    "5% v 15% at 300 per variant": PowerCell(9, (0.05, 0.15), (300, 300)),
}
KEEPS_99_PERCENT = ("2% v 4% at 1,000 per variant", "1% v 2% at 2,000 per variant")

#: name -> (this rule's winners on the better variant, the earlier rule's).
POWER_COUNTS: Dict[str, Tuple[int, int]] = {
    "2% v 4% at 1,000 per variant": (1526, 1534),
    "1% v 2% at 2,000 per variant": (1467, 1472),
    "5% v 15% at 100 per variant": (5, 1355),
    "2% v 6% at 250 per variant": (5, 1299),
    "10% v 20% at 100 per variant": (299, 993),
    "1% v 2% at 1,000 per variant": (260, 903),
    "1% v 2% at 1,500 per variant": (1128, 1291),
    "90/10 lower-is-better, 2% v 1.4% at 10,000 users": (266, 496),
    "5% v 15% at 300 per variant": (1864, 1977),
}
#: The two 99% cells re-decided with a minimum of 15 and of 10**9.
POWER_PLANTED: Dict[str, Tuple[int, int]] = {
    "2% v 4% at 1,000 per variant": (1325, 0),
    "1% v 2% at 2,000 per variant": (1285, 0),
}


def _power_reads(cell: PowerCell) -> List[Read]:
    rng = np.random.default_rng([SEED, 3, cell.code])
    first = rng.binomial(cell.users[0], cell.rates[0], SIMS)
    second = rng.binomial(cell.users[1], cell.rates[1], SIMS)
    return [
        _read(((a, cell.users[0]), (b, cell.users[1])), cell.lower_is_better)
        for a, b in zip(first.tolist(), second.tolist())
    ]


def _right(
    reads: Sequence[Read], decisions: Sequence[BayesianDecision], better: int
) -> int:
    return sum(d == WINNER and r.leader == better for r, d in zip(reads, decisions))


@pytest.mark.parametrize("name", list(POWER_CELLS))
def test_power_at_an_even_split(name, monkeypatch):
    """Row 3: the 99% cells keep 99% of the earlier rule's winners and a
    minimum of 15 or 10**9 does not; every cell's counts are pinned."""
    cell = POWER_CELLS[name]
    reads = _power_reads(cell)
    earlier = _earlier(reads, monkeypatch)
    for read, before in zip(reads, earlier):
        _only_removes_stops(read, before)
    ours = _right(reads, [r.decision for r in reads], cell.better)
    theirs = _right(reads, earlier, cell.better)
    if name in KEEPS_99_PERCENT:
        floor = math.ceil(0.99 * theirs)
        assert ours >= floor, (ours, theirs)
        planted = tuple(
            _right(reads, _redecided(reads, minimum, monkeypatch), cell.better)
            for minimum in (15, 10**9)
        )
        assert all(p < floor for p in planted), (planted, floor)
        assert planted == POWER_PLANTED[name], planted
    assert (ours, theirs) == POWER_COUNTS[name], (ours, theirs)


# ---------------------------------------------------------------------------
# The equivalence decision needs the minimum too
# ---------------------------------------------------------------------------

EQUIVALENCE_SIMS = 500

#: name -> (rate, users per variant, rope half-width, seed code).
EQUIVALENCE_CELLS: Dict[str, Tuple[float, int, float, int]] = {
    "0.2% at 1,000 per variant, rope 0.005": (0.002, 1_000, 0.005, 1),
    "0.2% at 2,000 per variant, rope 0.005": (0.002, 2_000, 0.005, 2),
    "0.2% at 5,000 per variant, rope 0.005": (0.002, 5_000, 0.005, 3),
    "1% at 1,000 per variant, rope 0.01": (0.01, 1_000, 0.01, 4),
}
#: name -> (this rule's STOP_EQUIVALENT, the earlier rule's), of 500.
EQUIVALENCE_COUNTS: Dict[str, Tuple[int, int]] = {
    "0.2% at 1,000 per variant, rope 0.005": (0, 206),
    "0.2% at 2,000 per variant, rope 0.005": (0, 450),
    "0.2% at 5,000 per variant, rope 0.005": (149, 483),
    "1% at 1,000 per variant, rope 0.01": (38, 159),
}


def equivalence_counts(name: str, monkeypatch) -> Tuple[int, int]:
    """(this rule's STOP_EQUIVALENT, the earlier rule's) in one cell: A/A at
    50/50 with a rope. The earlier rule is ``should_stop`` with ``analyze``'s
    seed, which draws the same matrix, and ``proportion_decision`` with the
    minimum at 0 must agree with it."""
    rate, users, half, code = EQUIVALENCE_CELLS[name]
    config = BayesianConfig(rope=[-half, half])
    rng = np.random.default_rng([SEED, 4, code])
    a = rng.binomial(users, rate, EQUIVALENCE_SIMS)
    b = rng.binomial(users, rate, EQUIVALENCE_SIMS)
    service = BayesianService(config)
    seen: Dict[Tuple[int, int], Tuple[BayesianDecision, BayesianDecision]] = {}
    ours = theirs = 0
    for x, y in zip(a.tolist(), b.tolist()):
        if (x, y) not in seen:
            observations = _observations(((x, users), (y, users)))
            result = service.analyze(observations, n_samples=MC_SAMPLES, seed=None)
            with monkeypatch.context() as m:
                m.setattr(bayesian_service, "MIN_OUTCOME_COUNT", 0)
                noop, _ = bayesian_service.proportion_decision(
                    observations,
                    result["posteriors"],
                    config,
                    n_samples=MC_SAMPLES,
                    seed=result["seed"],
                )
            before = should_stop(
                result["posteriors"], config, n_samples=MC_SAMPLES, seed=result["seed"]
            )
            assert noop == before, (x, y, noop, before)
            if result["decision"] != BayesianDecision.CONTINUE:
                assert before == result["decision"], (x, y)
            seen[(x, y)] = (result["decision"], before)
        now, before = seen[(x, y)]
        ours += now == BayesianDecision.STOP_EQUIVALENT
        theirs += before == BayesianDecision.STOP_EQUIVALENT
    return ours, theirs


@pytest.mark.parametrize("name", list(EQUIVALENCE_CELLS))
def test_the_equivalence_decision_needs_the_minimum_too(name, monkeypatch):
    """A rope's STOP_EQUIVALENT also waits for the minimum: its cost at
    50/50, against the earlier rule on the same draws, is pinned."""
    ours, theirs = equivalence_counts(name, monkeypatch)
    assert ours <= theirs
    assert (ours, theirs) == EQUIVALENCE_COUNTS[name], (ours, theirs)


# ---------------------------------------------------------------------------
# Row 5: no conversions anywhere; row 6: a variant with no users
# ---------------------------------------------------------------------------

SWEEP_TOTALS = (40, 100, 1_000, 10_000, 100_000, 1_000_000)
#: One variant's share of the users, in percent; the others share the rest.
SWEEP_SHARES = (0, 1, 2, 3, 5, 10, 25, 50)
SWEEP_ARMS = (2, 3, 4, 5)


def _sizes(total: int, share: int, arms: int, small_first: bool) -> List[int]:
    small = total * share // 100
    rest, extra = divmod(total - small, arms - 1)
    others = [rest + (1 if i < extra else 0) for i in range(arms - 1)]
    return [small, *others] if small_first else [*others, small]


#: (stops of any kind under this rule, under the earlier rule), of the
#: sweep's analyses.
ALL_ZERO_COUNTS: Tuple[int, int] = (0, 86)
ALL_ZERO_ANALYSES = 768


def all_zero_reads() -> List[Read]:
    """Every variant at 0 conversions: each total, share, number of variants,
    order and direction of the sweep."""
    reads = []
    for total in SWEEP_TOTALS:
        for share in SWEEP_SHARES:
            for arms in SWEEP_ARMS:
                for small_first in (True, False):
                    sizes = _sizes(total, share, arms, small_first)
                    counts = tuple((0, n) for n in sizes)
                    for lower in (False, True):
                        reads.append(_read(counts, lower))
    return reads


@pytest.mark.regression
def test_no_conversions_in_any_variant_never_stop(monkeypatch):
    """Row 5: every variant at 0 conversions, for every total, share, number
    of variants, order and direction above, reads CONTINUE with
    too_little_data; the earlier rule stops on some."""
    reads = all_zero_reads()
    earlier = _earlier(reads, monkeypatch)
    for read, before in zip(reads, earlier):
        _only_removes_stops(read, before)
        assert read.decision == BayesianDecision.CONTINUE, read.observations
        assert read.reason == bayesian_service.TOO_LITTLE_DATA
    stops = (
        sum(r.decision != BayesianDecision.CONTINUE for r in reads),
        sum(d != BayesianDecision.CONTINUE for d in earlier),
    )
    assert stops[1] > 0
    assert (len(reads), stops) == (ALL_ZERO_ANALYSES, ALL_ZERO_COUNTS), (
        len(reads),
        stops,
    )


#: The issue's cases: (variants as (conversions, users), lower_is_better),
#: each a variant with no users beside real data.
EMPTY_CASES = (
    (((0, 0), (50, 5_000)), False),
    (((0, 0), (10, 1_000)), False),
    (((50, 5_000), (0, 0)), True),
    (((0, 0), (50, 5_000), (55, 5_000)), False),
)
EMPTY_RATES = (0.01, 0.05, 0.10)
EMPTY_USERS = (100, 1_000, 5_000)

#: (stops under this rule, the earlier rule's stops, the earlier rule's
#: winners naming the empty variant), and the number of analyses.
EMPTY_COUNTS: Tuple[int, int, int] = (0, 28, 21)
EMPTY_ANALYSES = 148


def empty_variant_reads() -> List[Read]:
    """The issue's cases, then 2 to 5 variants with one empty (first or
    last) and the others each at one of the rates and sizes, both directions."""
    cases = list(EMPTY_CASES)
    for arms in SWEEP_ARMS:
        for rate in EMPTY_RATES:
            for users in EMPTY_USERS:
                others = [(round(rate * users), users)] * (arms - 1)
                for empty_first in (True, False):
                    counts = [(0, 0), *others] if empty_first else [*others, (0, 0)]
                    for lower in (False, True):
                        cases.append((tuple(counts), lower))
    return [_read(counts, lower) for counts, lower in cases]


@pytest.mark.regression
def test_a_variant_with_no_users_is_never_the_winner(monkeypatch):
    """Row 6: the issue's cases and a sweep of 2 to 5 variants, one of them
    empty (first or last), the others each at a rate and a size above, in
    both directions: CONTINUE with too_little_data, never a winner. The
    earlier rule named the empty variant the winner."""
    reads = empty_variant_reads()
    earlier = _earlier(reads, monkeypatch)
    empty_named = 0
    for read, before in zip(reads, earlier):
        _only_removes_stops(read, before)
        assert read.decision == BayesianDecision.CONTINUE, read.observations
        assert read.reason == bayesian_service.TOO_LITTLE_DATA
        empty = read.observations.index((0, 0))
        empty_named += before == WINNER and read.leader == empty
    stops = sum(d != BayesianDecision.CONTINUE for d in earlier)
    assert empty_named > 0
    assert (len(reads), (0, stops, empty_named)) == (EMPTY_ANALYSES, EMPTY_COUNTS), (
        len(reads),
        stops,
        empty_named,
    )


# ---------------------------------------------------------------------------
# Row 7: three variants
# ---------------------------------------------------------------------------

#: name -> (shares in tenths of a percent, lambda of the first, seed code), at 1%.
THREE_ARM_CELLS: Dict[str, Tuple[Tuple[int, int, int], float, int]] = {
    "1/49.5/49.5 lambda 0.1": ((10, 495, 495), 0.1, 1),
    "1/49.5/49.5 lambda 5": ((10, 495, 495), 5, 2),
    "1/1/98 lambda 0.1": ((10, 10, 980), 0.1, 3),
    "1/1/98 lambda 5": ((10, 10, 980), 5, 4),
}
#: name -> winners per variant, higher-is-better then lower-is-better.
THREE_ARM_COUNTS: Dict[str, Tuple[int, ...]] = {
    "1/49.5/49.5 lambda 0.1": (0, 0, 0, 0, 0, 0),
    "1/49.5/49.5 lambda 5": (52, 0, 0, 0, 1, 2),
    "1/1/98 lambda 0.1": (0, 0, 0, 0, 0, 0),
    "1/1/98 lambda 5": (0, 0, 0, 0, 0, 1),
}
EARLIER_THREE_ARM_COUNTS: Dict[str, Tuple[int, ...]] = {
    "1/49.5/49.5 lambda 0.1": (187, 0, 0, 0, 6, 5),
    "1/49.5/49.5 lambda 5": (53, 0, 0, 16, 1, 2),
    "1/1/98 lambda 0.1": (0, 0, 0, 0, 0, 17),
    "1/1/98 lambda 5": (11, 9, 0, 9, 4, 1),
}


def three_arm_counts(name: str, monkeypatch) -> Tuple[Tuple[int, ...], Tuple[int, ...]]:
    """(this rule's winners per variant, the earlier rule's), higher-is-better
    then lower-is-better, in one three-variant cell."""
    shares, lam, code = THREE_ARM_CELLS[name]
    first = max(1, round(lam / 0.01))
    users = tuple(first * s // shares[0] for s in shares)
    rng = np.random.default_rng([SEED, 7, code])
    draws = [rng.binomial(n, 0.01, SIMS) for n in users]
    keyed = []
    for i in range(SIMS):
        counts = tuple((int(d[i]), n) for d, n in zip(draws, users))
        for lower in (False, True):
            keyed.append((lower, _read(counts, lower)))
    earlier = _earlier([r for _, r in keyed], monkeypatch)
    ours = [0] * 6
    theirs = [0] * 6
    for (lower, read), before in zip(keyed, earlier):
        _only_removes_stops(read, before)
        slot = (3 if lower else 0) + read.leader
        ours[slot] += read.decision == WINNER
        theirs[slot] += before == WINNER
    return tuple(ours), tuple(theirs)


@pytest.mark.parametrize("name", list(THREE_ARM_CELLS))
def test_aa_with_three_variants(name, monkeypatch):
    """Row 7: A/A at 1%, the first variant expecting ``lambda`` conversions.
    At lambda 0.1 at most 73 winners for any variant; at 5, pinned."""
    lam = THREE_ARM_CELLS[name][1]
    ours, theirs = three_arm_counts(name, monkeypatch)
    if lam <= GATED_UP_TO:
        assert max(ours) <= MAX_PER_ARM, ours
    assert ours == THREE_ARM_COUNTS[name], ours
    assert theirs == EARLIER_THREE_ARM_COUNTS[name], theirs
