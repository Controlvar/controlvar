"""Traffic coverage's draw, without a database (#1932).

Who is inside an experiment's coverage is decided by
``consistent_hash.in_coverage``: the user's bucket under
``"{key}:coverage"`` below the experiment's ``coverage_percentage``, nothing
hashed at 100. ``AssignmentService.check_eligibility`` runs it last. Every
expected value here comes from an oracle written from that description with
``hashlib`` alone (as ``tests/ground_truth/ground_truth/hashing.py`` re-derives
the variant hash), never from the function under test:

* three literal ids under the key ``checkout-test``, through
  ``check_eligibility``, each in at one percentage above its bucket and out at
  its bucket (so ``<=`` fails);
* 1,000,000 ids: the product admits exactly the oracle's set at 10, 37 and 50,
  and the set at 10 is inside the set at 37 (raising only adds users);
* 200,000 ids, weights 50/50 and 70/30: the cohort enrolled at 10 and the
  cohort a raise to 37 adds each split as the weights say (|z| < 6), and every
  enrolled user's variant is the one the hash gives at 100;
* the order: holdout, mutual exclusion and targeting each win over coverage;
* at 100 nothing is hashed, and a missing column is an error, never 100.
"""

from __future__ import annotations

import hashlib
import math
import struct
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from backend.app.core import consistent_hash
from backend.app.core.consistent_hash import in_coverage
from backend.app.services import assignment_service as assignment_module
from backend.app.services.assignment_service import (
    REASON_ASSIGNED,
    REASON_COVERAGE,
    REASON_HOLDOUT,
    REASON_MUTUAL_EXCLUSION,
    REASON_TARGETING,
    AssignmentService,
)

pytestmark = [pytest.mark.unit, pytest.mark.regression]

KEY = "checkout-test"
#: Each id's bucket under ``checkout-test:coverage``, as the oracle gives it.
LITERALS = {"user-123": 31, "user-1": 59, "anon-9": 28}


# ---------------------------------------------------------------------------
# The oracle: MD5("{user}:{namespace}"), first 4 bytes little-endian, / 2^32,
# times 100, the integer part; coverage's namespace is "{key}:coverage".
# ---------------------------------------------------------------------------
def oracle_bucket(user_id: str, namespace: str) -> int:
    digest = hashlib.md5(
        f"{user_id}:{namespace}".encode("utf-8"), usedforsecurity=False
    ).digest()
    return struct.unpack_from("<I", digest)[0] * 100 // 4294967296


def oracle_in(user_id: str, key: str, percentage: int) -> bool:
    return percentage >= 100 or oracle_bucket(user_id, f"{key}:coverage") < percentage


def oracle_variant(user_id: str, key: str, weights) -> int:
    """The index of the variant the variant hash gives at full coverage."""
    position = oracle_bucket(user_id, key)
    cumulative = 0
    for index, weight in enumerate(weights):
        cumulative += weight
        if position < cumulative:
            return index
    return len(weights) - 1


# ---------------------------------------------------------------------------
# Experiments and the service, with nothing but the draw left to decide
# ---------------------------------------------------------------------------
def _experiment(percentage, key=KEY, weights=(50, 50), **fields):
    experiment_id = uuid.uuid4()
    variants = [
        SimpleNamespace(
            id=f"v{index}", traffic_allocation=weight, is_control=index == 0
        )
        for index, weight in enumerate(weights)
    ]
    values = {
        "id": experiment_id,
        "key": key,
        "mutual_exclusion_group_id": None,
        "targeting_rules": None,
        "coverage_percentage": percentage,
        "variants": variants,
        **fields,
    }
    return SimpleNamespace(**values)


def _service() -> AssignmentService:
    return AssignmentService(MagicMock())


#: Not in the global holdout: ``is_user_in_holdout``'s answer.
NOT_HELD = (False, 0, 0)


def _reason(service, user_id, experiment, holdout_check=NOT_HELD) -> str:
    return service.check_eligibility(user_id, experiment, holdout_check=holdout_check)[
        "reason"
    ]


# ---------------------------------------------------------------------------
# The literals
# ---------------------------------------------------------------------------
def test_the_oracle_gives_the_three_literals():
    assert {u: oracle_bucket(u, f"{KEY}:coverage") for u in LITERALS} == LITERALS


@pytest.mark.parametrize("user_id, bucket", sorted(LITERALS.items()))
def test_each_literal_is_out_at_its_bucket_and_in_one_above_it(user_id, bucket):
    service = _service()
    assert _reason(service, user_id, _experiment(bucket)) == REASON_COVERAGE
    assert _reason(service, user_id, _experiment(bucket + 1)) == REASON_ASSIGNED


def test_two_ids_at_50_one_in_and_one_out():
    service = _service()
    at_50 = _experiment(50)
    assert _reason(service, "user-123", at_50) == REASON_ASSIGNED
    assert _reason(service, "user-1", at_50) == REASON_COVERAGE


def test_an_experiment_without_a_key_draws_under_its_id():
    """A keyless experiment cannot be assigned through any route (lookup is by
    key); the draw is still deterministic, under its id."""
    keyless = _experiment(50, key=None)
    for user_id in ("user-123", "user-1", "anon-9"):
        expected = oracle_in(user_id, str(keyless.id), 50)
        assert in_coverage(user_id, keyless, 50) is expected


# ---------------------------------------------------------------------------
# A million ids
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def million():
    ids = [f"m-{n}" for n in range(1_000_000)]
    buckets = [oracle_bucket(u, f"{KEY}:coverage") for u in ids]
    return ids, buckets


@pytest.mark.parametrize("percentage", [10, 37, 50])
def test_a_million_ids_are_admitted_exactly_as_the_oracle_says(million, percentage):
    ids, buckets = million
    experiment = _experiment(percentage)
    admitted = [in_coverage(u, experiment, percentage) for u in ids]
    expected = [b < percentage for b in buckets]
    # Counted, not compared as lists: a failing diff of a million items would
    # take longer than the run.
    wrong = [u for u, got, want in zip(ids, admitted, expected) if got != want]
    assert len(wrong) == 0, f"{len(wrong)} ids disagree, first {wrong[:5]}"
    share = sum(admitted) / len(ids)
    print(f"{percentage}%: {sum(admitted)} of {len(ids)} ({share:.4f})")
    # The same draw, so the share is close to the percentage.
    assert abs(share - percentage / 100) < 0.005


def test_raising_from_10_to_37_only_adds_users(million):
    ids, _ = million
    at_10 = {u for u in ids if in_coverage(u, _experiment(10), 10)}
    at_37 = {u for u in ids if in_coverage(u, _experiment(37), 37)}
    dropped = at_10 - at_37
    assert len(dropped) == 0, f"{len(dropped)} in at 10 and out at 37"
    assert len(at_37) > len(at_10)
    print(f"at 10: {len(at_10)}; added at 37: {len(at_37 - at_10)}")


def test_at_100_everyone_is_admitted_and_nothing_is_hashed():
    """The draw at 100 is never computed: counted, not assumed."""
    service = _service()
    full = _experiment(100)
    with patch.object(
        consistent_hash, "bucket_of", wraps=consistent_hash.bucket_of
    ) as counted:
        reasons = {_reason(service, f"h-{n}", full) for n in range(5_000)}
    assert reasons == {REASON_ASSIGNED}
    assert counted.call_count == 0


# ---------------------------------------------------------------------------
# The split of each cohort, and the variant each enrolled user gets
# ---------------------------------------------------------------------------
def _z(count: int, total: int, share: float) -> float:
    return (count - total * share) / math.sqrt(total * share * (1 - share))


@pytest.mark.parametrize("weights", [(50, 50), (70, 30)], ids=["50-50", "70-30"])
def test_each_cohort_of_a_raise_splits_as_the_weights_say(weights):
    """200,000 ids, coverage raised from 10 to 37. The first cohort (in at
    10) and the added one (in at 37, out at 10) each split as the weights
    say, and every enrolled user's variant is the one the hash gives with no
    coverage at all: coverage chooses who, never which."""
    service = _service()
    at_10, at_37 = _experiment(10, weights=weights), _experiment(37, weights=weights)
    ids = [f"z-{n}" for n in range(200_000)]
    first, added = [], []
    for user_id in ids:
        if in_coverage(user_id, at_10, 10):
            first.append(user_id)
        elif in_coverage(user_id, at_37, 37):
            added.append(user_id)
    for got, percentage in ((set(first), 10), (set(first) | set(added), 37)):
        differ = got ^ {u for u in ids if oracle_in(u, KEY, percentage)}
        assert len(differ) == 0, f"at {percentage}: {sorted(differ)[:5]}"
    share = weights[0] / 100
    for name, cohort, experiment in (("first", first, at_10), ("added", added, at_37)):
        variants = [service._hash_user_to_variant(u, experiment) for u in cohort]
        expected = [f"v{oracle_variant(u, KEY, weights)}" for u in cohort]
        wrong = [u for u, got, want in zip(cohort, variants, expected) if got != want]
        assert len(wrong) == 0, f"{name}: {len(wrong)} variants differ, {wrong[:5]}"
        z = _z(variants.count("v0"), len(cohort), share)
        print(f"{weights} {name}: {len(cohort)} users, z {z:+.2f}")
        assert abs(z) < 6, (name, z)


# ---------------------------------------------------------------------------
# The order of the checks
# ---------------------------------------------------------------------------
#: An id outside coverage at 10.
OUTSIDE = "user-123"


def test_every_earlier_reason_wins_over_coverage():
    """``user-123`` is outside at 10; held out, excluded by its group or not
    targeted, it is answered with that reason."""
    service = _service()
    assert _reason(service, OUTSIDE, _experiment(10)) == REASON_COVERAGE

    held = _reason(service, OUTSIDE, _experiment(10), holdout_check=(True, 5, 3))
    assert held == REASON_HOLDOUT

    grouped = _experiment(10, mutual_exclusion_group_id=uuid.uuid4())
    service.mutual_exclusion_service = MagicMock()
    service.mutual_exclusion_service.is_user_eligible_for_experiment.return_value = (
        False
    )
    assert _reason(service, OUTSIDE, grouped) == REASON_MUTUAL_EXCLUSION

    targeted = _experiment(10, targeting_rules={"rules": ["stand-in"]})
    service = _service()
    with patch.object(
        AssignmentService,
        "_evaluate_experiment_targeting",
        return_value={"eligible": False, "reason": "no rule matched"},
    ):
        assert _reason(service, OUTSIDE, targeted) == REASON_TARGETING


def test_coverage_is_checked_after_targeting_passes():
    """At 30, ``user-123`` (bucket 31) is outside and ``anon-9`` (28) inside."""
    service = _service()
    targeted = _experiment(30, targeting_rules={"rules": ["stand-in"]})
    with patch.object(
        AssignmentService,
        "_evaluate_experiment_targeting",
        return_value={"eligible": True, "reason": "matched"},
    ):
        assert _reason(service, OUTSIDE, targeted) == REASON_COVERAGE
        assert _reason(service, "anon-9", targeted) == REASON_ASSIGNED


def test_the_answer_says_coverage_and_the_percentage():
    answer = _service().check_eligibility(
        OUTSIDE, _experiment(10), holdout_check=NOT_HELD
    )
    assert answer == {
        "eligible": False,
        "reason": "coverage",
        "detail": "User is outside the experiment's traffic coverage (10%)",
    }


# ---------------------------------------------------------------------------
# No default for a missing column
# ---------------------------------------------------------------------------
def test_an_experiment_without_the_column_is_an_error_not_full_coverage():
    """Read with no default: an object with no ``coverage_percentage`` (a
    renamed column, a stand-in that forgot it) fails, rather than enrolling
    everyone as 100 would."""
    missing = _experiment(100)
    del missing.coverage_percentage
    with pytest.raises(AttributeError, match="coverage_percentage"):
        _service().check_eligibility(OUTSIDE, missing, holdout_check=NOT_HELD)


def test_the_check_reads_the_column_by_its_name():
    """The service reads ``experiment.coverage_percentage`` itself and hands it
    to the draw: the namespace and the comparison are the helper's alone."""
    seen = []

    def record(user_id, experiment, percentage):
        seen.append((user_id, experiment.key, percentage))
        return True

    with patch.object(assignment_module, "in_coverage", side_effect=record):
        _reason(_service(), OUTSIDE, _experiment(37))
    assert seen == [(OUTSIDE, KEY, 37)]
