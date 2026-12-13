"""An alert hook's token: made once, stored only as a digest (#2217).

An outside monitor sends an alert to ``POST /api/v1/safety/alerts/{hook_id}``
with the hook's token in the ``X-Controlvar-Alert-Token`` header. The token is
shown once, when the hook is created; the database keeps its SHA-256 hex
digest (``alert_hooks.token_hash``), never the token.

* :func:`generate_token`: ``cvah_`` and 43 base64url characters (32 random
  bytes from :mod:`secrets`);
* :func:`hash_token`: the SHA-256 hex digest of the token's UTF-8 bytes, 64
  lowercase hex characters;
* :func:`token_matches`: compares the digest of a presented token with a
  stored digest, as ASCII bytes, with :func:`hmac.compare_digest`. A presented
  value is never compared as a ``str``: ``compare_digest`` raises
  ``TypeError`` on a ``str`` that is not ASCII, and a header can carry any
  byte. A stored value that is not ASCII matches nothing.

Nothing here reads the database or imports from ``modules``.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from typing import Optional

#: The first characters of every alert hook token.
TOKEN_PREFIX = "cvah_"
#: Random bytes in a token (256 bits).
TOKEN_BYTES = 32
#: The longest header value read. A generated token is 48 characters; a
#: longer value is refused without being hashed in full.
TOKEN_MAX_LENGTH = 256


def generate_token() -> str:
    """A new token: :data:`TOKEN_PREFIX` and 43 base64url characters."""
    return TOKEN_PREFIX + secrets.token_urlsafe(TOKEN_BYTES)


def hash_token(token: str) -> str:
    """The SHA-256 hex digest of *token*, as ``token_hash`` stores it."""
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).hexdigest()


def presented_token(value: Optional[str]) -> Optional[str]:
    """The header's value as a token to check, or None when it cannot be one.

    None for a missing or empty header and for a value longer than
    :data:`TOKEN_MAX_LENGTH`; the value is cut before it is measured, so an
    oversized header is never read in full.
    """
    if value is None:
        return None
    cut = value[: TOKEN_MAX_LENGTH + 1]
    if not cut or len(cut) > TOKEN_MAX_LENGTH:
        return None
    return cut


def digest_matches(digest: str, token_hash: str) -> bool:
    """Whether the hex *digest* of a presented token equals *token_hash*.

    Both are compared as ASCII bytes. A value that is not ASCII is compared
    as an empty value, so a stored value that is not ASCII matches nothing.
    """
    presented = digest.encode("ascii") if digest.isascii() else b""
    stored = token_hash.encode("ascii") if token_hash.isascii() else b"-"
    return hmac.compare_digest(presented, stored)


def token_matches(token: str, token_hash: str) -> bool:
    """Whether *token*'s digest equals the stored *token_hash*."""
    return digest_matches(hash_token(token), token_hash)
