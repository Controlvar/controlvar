"""The holdout and exclusion copies give fixed vectors, agree with the docs
runner, and agree with the server.

``ground_truth.holdout`` (whether the global holdout keeps a user out) and
``ground_truth.exclusion`` (which experiment of a mutual exclusion group a user
may join) are written from ``docs/api/mutual-exclusion-groups.md`` and import
nothing from the product. They are held here to:

* fixed vectors, computed once by a standard-library script, not by the
  product or the copies. The exclusion rows follow the page's words (the
  shares with exact fractions, not floats) and include ids listed out of text
  order, a ``traffic_allocation`` equal to the user's exact position (none)
  and a position exactly on the line between two shares (the upper one). The
  page does not say which hash the holdout bucket is, so the holdout rows
  follow the reading that the StreamPulse README's example and the docs
  runner's copy agree on; they include that example and three buckets equal
  to the percentage (not held out);
* the docs runner's own holdout bucket, on 20,000 ids under two salts;
* the server: ``holdout_bucket`` and ``is_user_in_holdout_static`` give every
  holdout vector, and ``select_experiment_for_user``, with the group and its
  active experiments stubbed to plain objects (no database), every exclusion
  vector; then each copy agrees with the server on 20,000 ids.

A vector the server disagrees with is a finding against the page: the page's
sentence is corrected and the vectors re-derived from it, never the copy moved
toward the server. That each copy's sentences are still on the page is
``backend/tests/unit/docs/test_holdout_exclusion_docs.py``'s.

Reading the whole digest big-endian modulo 100 fails the holdout vectors, the
docs runner and the server; keeping the listed order, letting a position equal
to the cut through, giving a position on the line between two shares to the
lower one, or hashing the group's id first fails an exclusion vector.
"""

from __future__ import annotations

import re
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import UUID

import pytest

from backend.app.models.mutual_exclusion_group import MutualExclusionGroupStatus
from backend.app.services.global_holdout_service import (
    GlobalHoldoutService,
    holdout_bucket,
)
from backend.app.services.mutual_exclusion_service import MutualExclusionService
from backend.tests.unit.ground_truth.library import (
    REPO_ROOT,
    exclusion,
    holdout,
    values,
)

pytestmark = pytest.mark.unit

DEMO_SALT = "holdout:streampulse-demo-22"
LEGACY_SALT = "global_holdout_v1"
INVENTED_SALT = "holdout:vectors-a"

#: (id, user, salt, bucket, holdout percentage, held out).
HOLDOUT_VECTORS = (
    ("h1", "sp-holdout-15", DEMO_SALT, 1, 2, True),
    ("h2", "hold-v-124", DEMO_SALT, 0, 1, True),
    ("h3", "hold-v-294", DEMO_SALT, 2, 2, False),
    ("h4", "hold-v-158", DEMO_SALT, 50, 20, False),
    ("h5", "hold-v-24", LEGACY_SALT, 4, 5, True),
    ("h6", "hold-v-3", LEGACY_SALT, 5, 5, False),
    ("h7", "hold-v-84", LEGACY_SALT, 99, 20, False),
    ("h8", "hold-v-145", INVENTED_SALT, 19, 20, True),
    ("h9", "hold-v-86", INVENTED_SALT, 20, 20, False),
    ("h10", "hold-v-178", INVENTED_SALT, 1, 2, True),
)

G1 = "6f1c2a9e-3b4d-4e8f-9a0b-1c2d3e4f5a6b"
G2 = "0b9e8d7c-6a5f-4e3d-8c2b-1a0f9e8d7c6b"
G3 = "d4c3b2a1-9f8e-4d7c-b6a5-0e1f2a3b4c5d"
#: Three experiment ids, EA < EB < EC as text.
EA = "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
EB = "7c8d9e0f-1a2b-4c3d-9e4f-5a6b7c8d9e0f"
EC = "c1d2e3f4-a5b6-4c7d-8e9f-0a1b2c3d4e5f"

#: (id, user, group id, the digest's first four bytes as a number,
#: traffic_allocation, active experiment ids in the order listed, the
#: experiment the page gives or None).
EXCLUSION_VECTORS = (
    # 1.0, one experiment
    ("x1", "meg-v-0", G1, 3985103111, 1.0, (EA,), EA),
    # 1.0, two, listed out of text order
    ("x2", "meg-v-2", G1, 1239796470, 1.0, (EB, EA), EA),
    # 1.0, two, the upper share
    ("x3", "meg-v-1", G1, 3035873049, 1.0, (EA, EB), EB),
    # 1.0, three, each share
    ("x4", "meg-v-4", G2, 833962659, 1.0, (EA, EB, EC), EA),
    ("x5", "meg-v-7", G2, 1433664952, 1.0, (EA, EB, EC), EB),
    ("x6", "meg-v-3", G2, 3994679526, 1.0, (EA, EB, EC), EC),
    # 0.5, two, each share and above the cut
    ("x7", "meg-v-11", G3, 353006933, 0.5, (EA, EB), EA),
    ("x8", "meg-v-14", G3, 1705976763, 0.5, (EA, EB), EB),
    ("x9", "meg-v-5", G3, 2858125430, 0.5, (EA, EB), None),
    # 1.0, three, listed out of text order
    ("x10", "meg-v-6", G2, 1382890381, 1.0, (EC, EA, EB), EA),
    # the cut equals the user's exact position, 2449443811 / 2^32: none
    ("x11", "meg-v-13", G1, 2449443811, 0.5703055791091174, (EA,), None),
    # 0.0: no one
    ("x12", "meg-v-8", G3, 3706271108, 0.0, (EA,), None),
    # the cut is twice the position, so with two experiments the position is
    # exactly on the line between the shares: the upper one
    ("x13", "meg-line-2", G3, 847249019, 0.39453106885775924, (EB, EA), EB),
)

#: The group shapes the copy and the server are compared on, 20,000 ids each.
SHAPES = {
    "one-at-1.0": (G1, 1.0, (EA,)),
    "three-out-of-order-at-1.0": (G2, 1.0, (EC, EA, EB)),
    "two-at-0.37": (G3, 0.37, (EB, EA)),
}

STREAMPULSE_README = REPO_ROOT / "demo" / "streampulse" / "README.md"


def _ids(prefix: str) -> list[str]:
    return [f"{prefix}-{number:05d}" for number in range(20000)]


# ---------------------------------------------------------------------------
# The copies against the vectors
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("vector", HOLDOUT_VECTORS, ids=lambda v: v[0])
def test_the_holdout_copy_gives_every_vector(vector):
    _, user, salt, bucket, percentage, held = vector
    found = (holdout.bucket(user, salt), holdout.held_out(user, salt, percentage))
    assert found == (bucket, held), f"{vector}: the copy gives {found}"


@pytest.mark.parametrize("vector", EXCLUSION_VECTORS, ids=lambda v: v[0])
def test_the_exclusion_copy_gives_every_vector(vector):
    _, user, group, number, allocation, listed, expected = vector
    assert exclusion.position(user, group) == number / 2**32, vector
    found = exclusion.choose(user, group, allocation, listed)
    assert found == expected, f"{vector}: the copy chooses {found}"


def test_the_first_holdout_vector_is_the_streampulse_readmes_example():
    readme = STREAMPULSE_README.read_text(encoding="utf-8")
    match = re.search(r"`(sp-holdout-\d+)` \(bucket (\d+) under the demo", readme)
    assert match, "the StreamPulse README no longer gives a held-out device id"
    _, user, salt, bucket, _, _ = HOLDOUT_VECTORS[0]
    assert (user, salt, bucket) == (match.group(1), DEMO_SALT, int(match.group(2)))


# ---------------------------------------------------------------------------
# The holdout copy against the docs runner's
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("salt", [DEMO_SALT, INVENTED_SALT])
def test_the_holdout_copy_agrees_with_the_docs_runner_on_20000_ids(salt):
    differ = sum(
        holdout.bucket(u, salt) != values.holdout_bucket(u, salt)
        for u in _ids("gt-hold")
    )
    assert differ == 0, f"{differ} of 20000 buckets differ from the docs runner"


# ---------------------------------------------------------------------------
# The server against the vectors (the page's sentences cite these)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("vector", HOLDOUT_VECTORS, ids=lambda v: v[0])
def test_the_server_gives_every_holdout_vector(vector):
    _, user, salt, bucket, percentage, held = vector
    assert holdout_bucket(user, salt) == bucket, vector
    found = GlobalHoldoutService.is_user_in_holdout_static(user, percentage, salt)
    assert found == (held, bucket), f"{vector}: the server answers {found}"


def _server(group: str, allocation: float, listed) -> MutualExclusionService:
    """The server's selection, with the group and its active experiments as
    plain objects, in the order listed (no database)."""
    service = MutualExclusionService(db=MagicMock())
    row = SimpleNamespace(
        id=UUID(group),
        status=MutualExclusionGroupStatus.ACTIVE,
        traffic_allocation=allocation,
    )
    experiments = [SimpleNamespace(id=UUID(e)) for e in listed]
    service.get_group = lambda group_id: row if group_id == row.id else None
    service.get_active_group_experiments = lambda group_id: (
        list(experiments) if group_id == row.id else []
    )
    return service


def _server_choice(service: MutualExclusionService, user: str, group: str):
    found = service.select_experiment_for_user(user, UUID(group))
    return None if found is None else str(found)


@pytest.mark.parametrize("vector", EXCLUSION_VECTORS, ids=lambda v: v[0])
def test_the_server_gives_every_exclusion_vector(vector):
    _, user, group, _, allocation, listed, expected = vector
    found = _server_choice(_server(group, allocation, listed), user, group)
    assert found == expected, f"{vector}: the server chooses {found}"


# ---------------------------------------------------------------------------
# Each copy against the server on 20,000 ids
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("salt", [DEMO_SALT, LEGACY_SALT])
def test_the_holdout_copy_agrees_with_the_server_on_20000_ids(salt):
    differ = sum(
        holdout.bucket(u, salt) != holdout_bucket(u, salt) for u in _ids("gt-hold")
    )
    assert differ == 0, f"{differ} of 20000 buckets differ from the server"


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_the_exclusion_copy_agrees_with_the_server_on_20000_ids(shape):
    group, allocation, listed = SHAPES[shape]
    service = _server(group, allocation, listed)
    users = _ids("gt-meg")
    differ = sum(
        exclusion.choose(u, group, allocation, listed)
        != _server_choice(service, u, group)
        for u in users
    )
    chosen = {exclusion.choose(u, group, allocation, listed) for u in users}
    # Not vacuous: every experiment of the shape is chosen, and at a cut below
    # 1.0 some users are offered none.
    assert chosen >= set(listed), chosen
    assert (None in chosen) == (allocation < 1.0), chosen
    assert differ == 0, f"{differ} of 20000 choices differ from the server"
