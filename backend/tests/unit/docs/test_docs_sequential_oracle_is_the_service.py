"""The docs journey's mSPRT oracle gives the sequential service's numbers (#2513).

The results journey (``experiment-results.yaml``) holds the API's
``lambda_ratio``, ``always_valid_p_value`` and confidence sequence to
``docs_runner/oracles.py``, which is written from
``docs/api/sequential-testing.md``, not from the product.  That journey runs
only in CI's acceptance job, so until it runs nothing notices the oracle and
the service computing different variances: #2513 changed V in both.  This
checks it in the unit job, with no database and no network: on the journey's
floor case (6 of 60 against 24 of 60, tau^2 0.01, alpha 0.05 and 0.001),
where the pooled variance is the larger, the oracle's numbers are the
service's, and so they are at the page's other examples.

Importing ``docs_runner.oracles`` starts nothing: it imports ``math``,
``sys``, ``fractions``, ``typing``, ``scipy`` and ``statsmodels`` and defines
functions and constants, and ``docs_runner/__init__.py`` is a docstring.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from backend.app.services.sequential_testing_service import SequentialTestingService

pytestmark = [pytest.mark.unit, pytest.mark.regression]

REPO_ROOT = Path(__file__).resolve().parents[4]
RUNNER_ROOT = REPO_ROOT / "tests" / "acceptance" / "docs"
if str(RUNNER_ROOT) not in sys.path:
    sys.path.insert(0, str(RUNNER_ROOT))

from docs_runner import oracles

#: (control users, control converted, treatment users, treatment converted,
#: tau^2, alpha), in the oracles' order.
CASES = {
    # The journey's floor-sequential and floor-sequential-alpha reads: the
    # pooled variance (33/5900) is the larger.
    "floor": (60, 6, 60, 24, 0.01, 0.05),
    "floor_alpha_0001": (60, 6, 60, 24, 0.01, 0.001),
    # The page's 10 users per arm at 50%: pooled 1/18 against 1/24.
    "ten_at_half": (10, 5, 10, 5, 0.001, 0.05),
    # The journey's default read: Agresti-Caffo's is the larger.
    "default_read": (400, 40, 400, 64, 0.001, 0.05),
    # No arm varies: the pooled variance is 0.
    "all_or_nothing": (500, 0, 500, 500, 0.001, 0.05),
    # One user per arm: no pooled variance.
    "one_user_per_arm": (1, 0, 1, 1, 0.001, 0.05),
    # An A/A experiment at 9:1 (test_sequential_decisions.py).
    "nine_to_one": (408, 42, 38, 0, 0.001, 0.05),
}

#: The floor case's lambda at tau^2 0.01, from exact fractions for V and
#: 50-digit decimals for the rest, outside the product: 104.27 with the pooled
#: variance, where Agresti-Caffo's alone gives 117.30.
FLOOR_LAMBDA = 104.26591099077725


def _service(case):
    (
        control_users,
        control_converted,
        treatment_users,
        treatment_converted,
        tau,
        alpha,
    ) = CASES[case]
    counts = (control_converted, control_users, treatment_converted, treatment_users)
    service = SequentialTestingService()
    msprt = service.compute_msprt(*counts, tau_squared=tau, alpha=alpha)
    interval = service.compute_always_valid_ci(*counts, alpha=alpha, tau_squared=tau)
    return service.difference_variance(*counts), msprt, interval


@pytest.mark.parametrize("case", sorted(CASES))
def test_the_oracle_gives_the_services_numbers(case):
    (
        control_users,
        control_converted,
        treatment_users,
        treatment_converted,
        tau,
        alpha,
    ) = CASES[case]
    counts = (control_users, control_converted, treatment_users, treatment_converted)
    variance, msprt, interval = _service(case)
    _, oracle_variance, _ = oracles._msprt_terms(*counts, tau)
    oracle_lambda = oracles.msprt_lambda_ratio(*counts, tau_squared=tau)
    assert oracle_lambda == pytest.approx(msprt.lambda_ratio, rel=1e-12), case
    assert oracle_variance == pytest.approx(variance, rel=1e-12), case
    assert oracles.msprt_always_valid_p(*counts, tau_squared=tau) == pytest.approx(
        msprt.always_valid_p_value, rel=1e-12
    ), case
    for bound, value in (("lower", interval.lower), ("upper", interval.upper)):
        oracle_bound = oracles.msprt_confidence_sequence(
            *counts, tau_squared=tau, alpha=alpha, bound=bound
        )
        assert oracle_bound == pytest.approx(value, rel=1e-12, abs=1e-15), (case, bound)
    assert (oracle_lambda >= 1 / alpha) is msprt.can_stop, case


def test_the_floor_case_stops_at_its_alpha_and_not_at_a_thousandth():
    """The journey's two floor reads: a stop at alpha 0.05, none at 0.001, on
    the lambda of the pooled variance."""
    _, at_five, _ = _service("floor")
    _, at_a_thousandth, _ = _service("floor_alpha_0001")
    assert at_five.lambda_ratio == pytest.approx(FLOOR_LAMBDA, rel=1e-12)
    assert at_five.can_stop is True
    assert at_a_thousandth.can_stop is False
