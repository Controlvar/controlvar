"""How an OIDC configuration's client secret is stored: encrypted.

One key, HKDF-SHA256 of ``SECRET_KEY`` with the ``info`` string :data:`INFO`
(core ``two_factor_keys.derive_key``, used as it is), and Fernet over it. No
setting of its own: changing ``SECRET_KEY`` changes the key, a secret stored
under the old one can then no longer be opened, and :func:`open_secret` raises
:class:`SSOSecretUnreadable` rather than returning anything. That
configuration's OIDC sign-ins end with ``sso_failed`` until its client secret
is entered again.

:data:`INFO` is part of the stored data's format. Changing it makes every
stored secret unreadable, so a new one is a new version with a re-encryption
step, never an edit. ``modules_0007_sso_client_secret`` carries its own copy
of the derivation, and ``test_sso_secret.py`` and
``test_sso_client_secret_revision.py`` pin both to one committed value.

:func:`stored_secret` is the one place that says which of a row's two columns
holds the secret; the model and the sign-in's own copy of a configuration both
read through it.
"""

from __future__ import annotations

import base64
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken

from backend.app.core.two_factor_keys import derive_key

#: ``info`` for the key that encrypts client secrets.
INFO = b"controlvar-sso-client-secret-v1"
#: The longest client secret a configuration takes, in characters: what
#: ``sso_configs.client_secret`` holds, so the downgrade of
#: ``modules_0007_sso_client_secret`` can put every secret back.
MAX_CLIENT_SECRET_LENGTH = 1024


class SSOSecretUnreadable(Exception):
    """A stored client secret cannot be opened with the current ``SECRET_KEY``."""


def _fernet(secret_key: Optional[str]) -> Fernet:
    return Fernet(base64.urlsafe_b64encode(derive_key(INFO, secret_key)))


def seal(secret: str, secret_key: Optional[str] = None) -> str:
    """*secret* encrypted for storage: a Fernet token, as text."""
    return _fernet(secret_key).encrypt(secret.encode("utf-8")).decode("ascii")


def open_secret(token: str, secret_key: Optional[str] = None) -> str:
    """The secret :func:`seal` encrypted, or :class:`SSOSecretUnreadable`.

    Never returns anything for a token it cannot verify: one made under
    another ``SECRET_KEY``, under another ``info`` string, or damaged.
    """
    try:
        return _fernet(secret_key).decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeError, ValueError, TypeError, AttributeError) as exc:
        raise SSOSecretUnreadable() from exc


def stored_secret(
    earlier: Optional[str], token: Optional[str], secret_key: Optional[str] = None
) -> Optional[str]:
    """The client secret of a row whose ``client_secret`` column holds
    *earlier* and whose ``client_secret_ciphertext`` column holds *token*.

    This release always leaves ``client_secret`` NULL, so a value there
    (an empty one included) was written by the previous release after the
    upgrade, while both releases were serving: it is the newer of the two and
    is returned as it is. Otherwise the opened token, or None when there is
    none. Raises :class:`SSOSecretUnreadable` for a token that cannot be
    opened.
    """
    if earlier is not None:
        return earlier
    if token is None:
        return None
    return open_secret(token, secret_key)
