"""A retention metric recovers its known answer at the stated rate (#2599).

2,000 seeded experiments, each with users assigned over 40 days before the
experiment's counting stopped (``UNTIL``), retained with a known probability
per arm (30% in the control, 33% in the treatment). A retained user sends one
event inside the window that starts ``DELAY`` after their assignment and lasts
``WINDOW``; every user may also send events outside it (before it starts,
after it ends), which must not count. Each experiment is counted with the
server's own rule (``event_matching.window_rule`` for the events,
``retention_cutoff`` for who is in the sample: only users whose window has
closed) and compared with the server's own proportion result
(``binomial_metric_result``). The treatment's ``absolute_difference_ci``, at
95%, must cover the true difference 0.03 in 1,868 to 1,932 of the 2,000
(the 95% band of a binomial(2000, 0.95)); the exact count at this seed is
pinned.

An interval half as wide covers far fewer (measured: 1,344 of the 2,000). The exact rules at each edge are ``test_metric_window_rule.py``'s and
``test_metric_delay_lookback_results.py``'s, which count each row.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import numpy as np
import pytest

from backend.app.services.event_matching import (
    MetricEvents,
    retention_cutoff,
    window_rule,
)
from backend.app.services.sufficient_stats_analysis import (
    BinomialVariant,
    binomial_metric_result,
)

pytestmark = [pytest.mark.unit, pytest.mark.regression]

SEED = 2599
EXPERIMENTS = 2000
USERS_PER_ARM = 300
RATES = {"control": 0.30, "treatment": 0.33}
TRUTH = RATES["treatment"] - RATES["control"]
DELAY = 7 * 24
WINDOW = 24
UNTIL = datetime(2026, 12, 1)
SPREAD_HOURS = 40 * 24
#: The band, and the count at this seed.
LOW, HIGH = 1868, 1932
PINNED_COVERED = 1899

EVENTS = MetricEvents("visit", WINDOW, delay=DELAY, retention=True, until=UNTIL)
METRIC = SimpleNamespace(
    id="retention-metric", name="Day 7", metric_type="retention", is_primary=True
)
CONTROL = BinomialVariant("c", "control", True)
TREATMENT = BinomialVariant("t", "treatment", False)


def _arm(rng: np.random.Generator, rate: float) -> tuple:
    """``(n, retained)`` of one arm by the server's rule: who has a closed
    window, and which of them sent an event inside it."""
    counts = window_rule(EVENTS)
    cutoff = retention_cutoff(EVENTS)
    offsets = rng.uniform(0, SPREAD_HOURS, USERS_PER_ARM)
    retained_draws = rng.random(USERS_PER_ARM) < rate
    inside = rng.uniform(0.01, WINDOW - 0.01, USERS_PER_ARM)
    before = rng.uniform(0.01, DELAY - 0.01, USERS_PER_ARM)
    after = rng.uniform(0.01, 48, USERS_PER_ARM)
    noisy = rng.random(USERS_PER_ARM) < 0.5
    n = retained = 0
    for i in range(USERS_PER_ARM):
        assigned = UNTIL - timedelta(hours=float(offsets[i]))
        if assigned > cutoff:
            continue
        n += 1
        start = assigned + timedelta(hours=DELAY)
        sent = []
        if retained_draws[i]:
            sent.append(start + timedelta(hours=float(inside[i])))
        if noisy[i]:
            sent.append(assigned + timedelta(hours=float(before[i])))
            sent.append(start + timedelta(hours=WINDOW + float(after[i])))
        if any(counts(assigned, t) for t in sent):
            retained += 1
    return n, retained


def covered_count(seed: int = SEED) -> int:
    rng = np.random.default_rng(seed)
    covered = 0
    for _ in range(EXPERIMENTS):
        n_c, x_c = _arm(rng, RATES["control"])
        n_t, x_t = _arm(rng, RATES["treatment"])
        result = binomial_metric_result(
            [(CONTROL, n_c, x_c), (TREATMENT, n_t, x_t)], 0.05, "none", metric=METRIC
        )
        (treatment,) = [v for v in result["variants"] if not v["is_control"]]
        low, high = treatment["absolute_difference_ci"]
        covered += low <= TRUTH <= high
    return covered


def test_retention_recovers_its_known_difference_at_the_stated_rate():
    covered = covered_count()
    assert LOW <= covered <= HIGH, covered
    assert covered == PINNED_COVERED, covered
