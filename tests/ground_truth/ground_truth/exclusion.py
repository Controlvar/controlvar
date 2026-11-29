"""Which experiment of a mutual exclusion group a user may join, written from
the docs without asking the server.

``docs/api/mutual-exclusion-groups.md``, "How It Works", gives the rule: a
position from the user's id and the group's id; none of the group's
experiments at or above its ``traffic_allocation``; below it, equal shares for
the group's active experiments in the order of their ids as text, each share
including its lower end.

Each function carries the sentences it implements, verbatim, and ``BASIS``
lists them with the file they are in.
``backend/tests/unit/docs/test_holdout_exclusion_docs.py`` fails when one
leaves its page, and
``backend/tests/unit/ground_truth/test_holdout_exclusion_copies.py`` holds the
functions to fixed vectors and asks the server every vector. A vector the
server disagrees with is settled against the page: the copy is never changed
toward the server unless the page says the same.

The group's id is an input, written exactly as the API returns it: a group
gets a new id each time it is created, so none is fixed here. The page's
sticky rule (a user enrolled in one experiment of a group is not enrolled in
another) needs the assignments already made, and is not computed here.

Standard library only.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence

PAGE = "docs/api/mutual-exclusion-groups.md"

#: 2^32, the divisor the page gives.
DIVISOR = 2**32

POSITION = (
    "A user's position in a group is the first four bytes of "
    '`MD5("{user_id}:{group_id}")`, read as a little-endian unsigned integer and '
    "divided by 2^32, where `group_id` is the group's `id` exactly as the API "
    "returns it."
)
CUT = (
    "A user whose position is at or above the group's `traffic_allocation` is "
    "eligible for none of its experiments."
)
SHARES = (
    "Below it, the group's active experiments, ordered by their ids as text, take "
    "equal consecutive shares of the range from 0 to `traffic_allocation`, and the "
    "user is eligible only for the experiment whose share holds their position."
)
LINE = (
    "Each share includes its lower end, so a position exactly on the line between "
    "two shares belongs to the upper one."
)

#: Each function's sentences, ``(file, sentence)``.
BASIS: dict[str, tuple[tuple[str, str], ...]] = {
    "position": ((PAGE, POSITION),),
    "choose": ((PAGE, CUT), (PAGE, SHARES), (PAGE, LINE)),
}


def position(user_id: str, group_id: str) -> float:
    """The user's position in the group, in [0, 1).

    A user's position in a group is the first four bytes of
    `MD5("{user_id}:{group_id}")`, read as a little-endian unsigned integer and
    divided by 2^32, where `group_id` is the group's `id` exactly as the API
    returns it.
    """
    digest = hashlib.md5(
        f"{user_id}:{group_id}".encode("utf-8"), usedforsecurity=False
    ).digest()
    return int.from_bytes(digest[:4], "little") / DIVISOR


def choose(
    user_id: str,
    group_id: str,
    traffic_allocation: float,
    active_experiment_ids: Sequence[str],
) -> str | None:
    """The id of the one experiment of the group *user_id* may join, or None.

    A user whose position is at or above the group's `traffic_allocation` is
    eligible for none of its experiments. Below it, the group's active
    experiments, ordered by their ids as text, take equal consecutive shares
    of the range from 0 to `traffic_allocation`, and the user is eligible only
    for the experiment whose share holds their position. Each share includes
    its lower end, so a position exactly on the line between two shares
    belongs to the upper one.

    *active_experiment_ids* are the ids of the group's active experiments as
    the API returns them, in any order. A group with none gives None.
    """
    if not active_experiment_ids:
        return None
    where = position(user_id, group_id)
    if where >= traffic_allocation:
        return None
    ordered = sorted(active_experiment_ids)
    share = traffic_allocation / len(ordered)
    # Share k holds [k * share, (k + 1) * share); min() keeps a position a
    # rounding step below the cut in the last share.
    return ordered[min(int(where // share), len(ordered) - 1)]
