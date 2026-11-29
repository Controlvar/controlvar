"""Whether the global holdout keeps a user out, computed without asking the
server.

``docs/api/mutual-exclusion-groups.md`` gives the rule under
"GET /api/v1/holdout/check/{user_id}": each user has a bucket from 0 to 99, a
hash of their id with the active holdout's salt, and is in the holdout when
the bucket is below ``holdout_percentage``.

The page does not say which hash. The reading here, the first four bytes of
``MD5("{user_id}:{salt}")`` as a little-endian unsigned integer, modulo 100,
is held three ways by
``backend/tests/unit/ground_truth/test_holdout_exclusion_copies.py``: fixed
vectors, the StreamPulse README's example (``sp-holdout-15`` is bucket 1
under the demo holdout's salt) and the docs runner's own copy on 20,000 ids.
It is neither the flag rollout's bucket (``hashing.flag_bucket`` reads the
whole digest) nor the experiment hash's (``hashing.bucket`` divides by 2^32).
Each holdout has its own salt, so the salt is an input.

Each function carries the sentences it implements, verbatim, and ``BASIS``
lists them with the file they are in.
``backend/tests/unit/docs/test_holdout_exclusion_docs.py`` fails when one
leaves its page.

Standard library only.
"""

from __future__ import annotations

import hashlib

PAGE = "docs/api/mutual-exclusion-groups.md"

BUCKET = (
    "Each user has a `bucket` from 0 to 99, a hash of their id with the active "
    "holdout's salt"
)
MEMBERSHIP = "A user is in the holdout when their bucket is below `holdout_percentage`"

#: Each function's sentences, ``(file, sentence)``.
BASIS: dict[str, tuple[tuple[str, str], ...]] = {
    "bucket": ((PAGE, BUCKET),),
    "held_out": ((PAGE, MEMBERSHIP),),
}


def bucket(user_id: str, salt: str) -> int:
    """The user's bucket, 0-99, under the holdout's *salt*.

    Each user has a `bucket` from 0 to 99, a hash of their id with the active
    holdout's salt
    """
    digest = hashlib.md5(
        f"{user_id}:{salt}".encode("utf-8"), usedforsecurity=False
    ).digest()
    return int.from_bytes(digest[:4], "little") % 100


def held_out(user_id: str, salt: str, percentage: float) -> bool:
    """True when a holdout of *percentage* percent with *salt* keeps *user_id*
    out of every experiment.

    A user is in the holdout when their bucket is below `holdout_percentage`
    """
    return bucket(user_id, salt) < percentage
