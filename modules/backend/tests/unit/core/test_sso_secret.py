"""``modules/backend/app/core/sso_secret.py``: how a client secret is stored.

``EXPECTED_DERIVATION`` was computed outside the module, with RFC 5869's HKDF
written out on ``hmac`` and ``hashlib`` (no salt, SHA-256, 32 bytes), for the
fixed ``SECRET_KEY`` here and the ``info`` string of version 1.
:func:`_hkdf_by_hand` is that computation, kept beside the literal. It is a
literal, not the module's own constant: an ``info`` string edited in the
module, a different hash, a salt or a length fails here, because every client
secret already stored would stop opening.
``test_sso_client_secret_revision.py`` pins the migration's own copy of the
derivation to the same value.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import uuid

import pytest
from cryptography.fernet import Fernet

from backend.app.core.two_factor_keys import derive_key
from modules.backend.app.core import sso_secret
from modules.backend.app.core.sso_secret import (
    SSOSecretUnreadable,
    open_secret,
    seal,
    stored_secret,
)
from modules.backend.app.models.sso_config import SSOConfig, SSOProviderType

pytestmark = [pytest.mark.unit]

#: A fixed SECRET_KEY, 50 characters. Not a key any deployment uses.
FIXED = "known-answer-secret-key-for-sso-client-secret-test"
OTHER = "another-secret-key-for-sso-client-secret-test-runs"
#: HKDF-SHA256(FIXED, info="controlvar-sso-client-secret-v1"), computed outside.
EXPECTED_DERIVATION = "272416f436408a8036975e8f4d107d5112b2f360c83114dcd8feff9e73621827"


def _hkdf_by_hand(secret_key: str, info: bytes) -> bytes:
    """RFC 5869 with an all-zero salt and one block: 32 bytes of SHA-256."""
    extracted = hmac.new(b"\x00" * 32, secret_key.encode("utf-8"), hashlib.sha256)
    return hmac.new(extracted.digest(), info + b"\x01", hashlib.sha256).digest()


def _made_up() -> str:
    """A client secret for one test, made when it runs."""
    return f"made-up-{uuid.uuid4().hex}"


def _outside_fernet() -> Fernet:
    """Fernet on the committed value, built without the module."""
    return Fernet(base64.urlsafe_b64encode(bytes.fromhex(EXPECTED_DERIVATION)))


def test_the_committed_value_is_the_hand_written_derivation():
    by_hand = _hkdf_by_hand(FIXED, b"controlvar-sso-client-secret-v1")
    assert by_hand.hex() == EXPECTED_DERIVATION


@pytest.mark.regression
def test_the_key_is_the_committed_derivation():
    assert sso_secret.INFO == b"controlvar-sso-client-secret-v1"
    assert derive_key(sso_secret.INFO, FIXED).hex() == EXPECTED_DERIVATION


@pytest.mark.regression
def test_a_token_made_outside_the_module_opens_and_the_modules_opens_outside():
    """Both ways, so the module's Fernet key is the committed value itself and
    not merely a key it agrees with itself about."""
    secret = _made_up()
    made_outside = _outside_fernet().encrypt(secret.encode("utf-8")).decode("ascii")
    assert open_secret(made_outside, FIXED) == secret
    made_inside = seal(secret, FIXED)
    assert _outside_fernet().decrypt(made_inside.encode("ascii")) == secret.encode()


def test_a_sealed_secret_is_not_the_secret_and_opens_to_it():
    secret = _made_up()
    token = seal(secret, FIXED)
    assert secret not in token
    assert open_secret(token, FIXED) == secret
    # Two tokens of one secret differ: nothing can be compared by its token.
    assert seal(secret, FIXED) != token


def test_a_secret_with_characters_outside_ascii_round_trips():
    secret = "clé-秘密-" + _made_up()
    assert open_secret(seal(secret, FIXED), FIXED) == secret


def test_the_longest_secret_makes_a_token_longer_than_the_earlier_column():
    """Why the token has a column of its own: 1024 characters do not fit
    ``varchar(1024)`` once encrypted."""
    secret = "s" * sso_secret.MAX_CLIENT_SECRET_LENGTH
    token = seal(secret, FIXED)
    assert len(token) == 1464
    assert open_secret(token, FIXED) == secret


@pytest.mark.parametrize(
    "token_of",
    [
        lambda secret: seal(secret, OTHER),
        lambda secret: seal(secret, FIXED)[:-4] + "AAAA",
        lambda secret: "not a token",
        lambda secret: "",
        lambda secret: "tøken",
        lambda secret: None,
    ],
    ids=["another-key", "damaged", "not-a-token", "empty", "not-ascii", "none"],
)
def test_a_token_that_cannot_be_verified_raises_and_returns_nothing(token_of):
    with pytest.raises(SSOSecretUnreadable) as raised:
        open_secret(token_of(_made_up()), FIXED)
    # The error carries nothing of the token or the key.
    assert str(raised.value) == ""


def test_the_default_key_is_the_settings_secret_key(monkeypatch):
    from backend.app.core.config import settings

    monkeypatch.setattr(settings, "SECRET_KEY", FIXED)
    secret = _made_up()
    assert open_secret(seal(secret), FIXED) == secret
    assert open_secret(seal(secret, FIXED)) == secret


# ---------------------------------------------------------------------------
# Which of the two columns holds the secret
# ---------------------------------------------------------------------------
def test_with_no_earlier_value_the_token_is_opened():
    secret = _made_up()
    assert stored_secret(None, seal(secret, FIXED), FIXED) == secret


def test_with_neither_value_there_is_no_secret():
    assert stored_secret(None, None, FIXED) is None


@pytest.mark.regression
def test_an_earlier_value_wins_and_the_token_is_not_opened():
    """A value in ``client_secret`` was written by the previous release after
    the upgrade, so it is the newer one. The token beside it here cannot be
    opened at all, and is not."""
    newer = _made_up()
    stale = seal(_made_up(), OTHER)
    assert stored_secret(newer, stale, FIXED) == newer
    assert stored_secret(newer, None, FIXED) == newer


@pytest.mark.regression
def test_an_empty_earlier_value_wins_too():
    """The previous release cleared the secret: that is the newer state, and
    the older token must not come back."""
    assert stored_secret("", seal(_made_up(), FIXED), FIXED) == ""


def test_an_unreadable_token_with_no_earlier_value_raises():
    with pytest.raises(SSOSecretUnreadable):
        stored_secret(None, seal(_made_up(), OTHER), FIXED)


# ---------------------------------------------------------------------------
# The model's property
# ---------------------------------------------------------------------------
def _config(**fields) -> SSOConfig:
    return SSOConfig(
        org_name="Example",
        org_domain="example.com",
        provider_type=SSOProviderType.OKTA,
        **fields,
    )


@pytest.mark.regression
def test_the_model_stores_a_token_and_leaves_the_earlier_column_null():
    secret = _made_up()
    config = _config(client_secret=secret)
    assert config.client_secret_plaintext is None
    assert config.client_secret_ciphertext not in (None, secret)
    assert secret not in config.client_secret_ciphertext
    assert open_secret(config.client_secret_ciphertext) == secret
    assert config.client_secret == secret


@pytest.mark.parametrize("empty", [None, ""])
def test_no_secret_stores_nothing_in_either_column(empty):
    config = _config(client_secret=_made_up())
    config.client_secret = empty
    assert config.client_secret_plaintext is None
    assert config.client_secret_ciphertext is None
    assert config.client_secret is None


def test_a_configuration_made_without_a_secret_has_none():
    config = _config()
    assert config.client_secret is None
    assert config.client_secret_ciphertext is None


def test_setting_a_secret_replaces_a_value_in_the_earlier_column():
    """What a save by this release does to a value the previous release
    wrote: it is encrypted, and the earlier column is emptied."""
    config = _config()
    earlier = _made_up()
    config.client_secret_plaintext = earlier
    assert config.client_secret == earlier
    config.client_secret = earlier
    assert config.client_secret_plaintext is None
    assert open_secret(config.client_secret_ciphertext) == earlier


def test_the_models_columns_are_the_earlier_one_and_the_token():
    columns = SSOConfig.__table__.c
    assert columns["client_secret"].type.length == sso_secret.MAX_CLIENT_SECRET_LENGTH
    assert columns["client_secret"].nullable
    assert type(columns["client_secret_ciphertext"].type).__name__ == "Text"
    assert columns["client_secret_ciphertext"].nullable


def test_the_secret_is_not_in_the_models_repr():
    secret = _made_up()
    config = _config(client_secret=secret)
    assert secret not in repr(config)
    assert config.client_secret_ciphertext not in repr(config)


def test_the_models_dictionary_holds_neither_the_secret_nor_its_token():
    """``to_dict`` is every other column; it opens nothing, so it also
    answers for a row whose token cannot be opened."""
    secret = _made_up()
    config = _config(client_secret=secret)
    token = config.client_secret_ciphertext
    as_dict = config.to_dict()
    assert as_dict["org_domain"] == "example.com"
    assert "client_secret" not in as_dict
    assert "client_secret_ciphertext" not in as_dict
    assert secret not in repr(as_dict) and token not in repr(as_dict)
    assert set(as_dict) == set(SSOConfig.__table__.c.keys()) - {
        "client_secret",
        "client_secret_ciphertext",
    }

    config.client_secret_ciphertext = seal(_made_up(), OTHER)
    assert "client_secret" not in config.to_dict()
