"""An OIDC ID token whose ``exp`` is not a finite number is refused as ``exp``.

The claims are read by Python's JSON decoder, which accepts the bare words
``NaN``, ``Infinity`` and ``-Infinity`` and reads ``1e400`` as infinity. Each of
those is refused, for okta and google, with the same answer as a past expiry.
An ordinary future expiry, as an integer or as a float, is still accepted, and
a past one is still refused.
"""

from __future__ import annotations

import base64
import json
import math
import time
import uuid
from unittest.mock import MagicMock

import jwt
import pytest
from fastapi import HTTPException

from modules.backend.app.models.sso_config import SSOConfig, SSOProviderType
from modules.backend.app.services import sso_service

NONCE = "n-1"
CLIENT_ID = "client-1"
REFUSED_AS_EXP = "OIDC ID token was not accepted (exp)"

#: (provider key, provider type, sso_url, the issuer its ID token names)
PROVIDERS = [
    pytest.param(
        "okta",
        SSOProviderType.OKTA,
        "https://org.okta.com/oauth2/default",
        "https://org.okta.com/oauth2/default",
        id="okta",
    ),
    pytest.param(
        "google",
        SSOProviderType.GOOGLE,
        None,
        "https://accounts.google.com",
        id="google",
    ),
]
PROVIDER_ARGS = ("provider", "provider_type", "sso_url", "issuer")

#: How each expiry that is not a finite number is spelled in the token.
NOT_FINITE = [
    pytest.param("NaN", id="NaN"),
    pytest.param("Infinity", id="Infinity"),
    pytest.param("-Infinity", id="-Infinity"),
    pytest.param("1e400", id="1e400"),
]


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _token(issuer: str, exp_literal: str) -> str:
    """An ID token whose payload carries ``exp`` exactly as ``exp_literal``.

    The payload is put together as text, so ``NaN`` and ``Infinity`` reach the
    decoder as the bare words a token endpoint could send. The signature is
    not checked, so any bytes do.
    """
    claims = json.dumps({"iss": issuer, "aud": CLIENT_ID, "nonce": NONCE, "sub": "s"})
    payload = claims[:-1] + ', "exp": ' + exp_literal + "}"
    header = json.dumps({"alg": "HS256", "typ": "JWT"})
    return ".".join(
        [_b64(header.encode()), _b64(payload.encode()), _b64(b"not-checked")]
    )


def _config(provider_type: SSOProviderType, sso_url: str | None) -> MagicMock:
    cfg = MagicMock(spec=SSOConfig)
    cfg.id = uuid.uuid4()
    cfg.provider_type = provider_type
    cfg.entity_id = CLIENT_ID
    cfg.sso_url = sso_url
    return cfg


def _verify(provider, provider_type, sso_url, issuer, exp_literal):
    return sso_service.verify_id_token(
        _config(provider_type, sso_url), provider, _token(issuer, exp_literal), NONCE
    )


@pytest.mark.parametrize("exp_literal", NOT_FINITE)
def test_the_decoder_reads_each_spelling_as_a_float_that_is_not_finite(exp_literal):
    """The premise of the cases below: each one arrives as a float, not an error."""
    token = _token("https://accounts.google.com", exp_literal)
    exp = jwt.decode(token, options={"verify_signature": False})["exp"]
    assert isinstance(exp, float)
    assert not math.isfinite(exp)


@pytest.mark.regression
@pytest.mark.parametrize("exp_literal", NOT_FINITE)
@pytest.mark.parametrize(PROVIDER_ARGS, PROVIDERS)
def test_an_expiry_that_is_not_a_finite_number_is_refused(
    provider, provider_type, sso_url, issuer, exp_literal
):
    with pytest.raises(HTTPException) as exc_info:
        _verify(provider, provider_type, sso_url, issuer, exp_literal)
    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == REFUSED_AS_EXP


@pytest.mark.parametrize(PROVIDER_ARGS, PROVIDERS)
def test_the_refusal_is_the_one_a_past_expiry_gets(
    provider, provider_type, sso_url, issuer
):
    with pytest.raises(HTTPException) as past:
        _verify(provider, provider_type, sso_url, issuer, str(int(time.time()) - 120))
    with pytest.raises(HTTPException) as nan:
        _verify(provider, provider_type, sso_url, issuer, "NaN")
    assert type(nan.value) is type(past.value)
    assert (nan.value.status_code, nan.value.detail) == (
        past.value.status_code,
        past.value.detail,
    )
    assert nan.value.sso_error == past.value.sso_error


# Each expiry is made when the test runs, not at collection: in one long pytest
# session, a value made at collection can be past its expiry (300 s plus the
# 60 s leeway) before the test is reached.
@pytest.mark.parametrize(
    "make_exp_literal",
    [
        pytest.param(lambda: str(int(time.time()) + 300), id="int"),
        pytest.param(lambda: repr(time.time() + 300.5), id="float"),
    ],
)
@pytest.mark.parametrize(PROVIDER_ARGS, PROVIDERS)
def test_a_future_expiry_is_still_accepted(
    provider, provider_type, sso_url, issuer, make_exp_literal
):
    claims = _verify(provider, provider_type, sso_url, issuer, make_exp_literal())
    assert claims["sub"] == "s"


@pytest.mark.parametrize(PROVIDER_ARGS, PROVIDERS)
def test_a_past_expiry_is_still_refused(provider, provider_type, sso_url, issuer):
    with pytest.raises(HTTPException) as exc_info:
        _verify(provider, provider_type, sso_url, issuer, str(int(time.time()) - 120))
    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == REFUSED_AS_EXP


@pytest.mark.parametrize(PROVIDER_ARGS, PROVIDERS)
def test_an_integer_expiry_too_large_for_a_float_gets_an_answer(
    provider, provider_type, sso_url, issuer
):
    """A 401-digit integer is decoded as an int, and every int is finite.

    Whether such an expiry is accepted is not this change's question; what is
    pinned is that it is answered, by acceptance or by the 400 refusal, and
    not by an OverflowError from the finiteness test.
    """
    try:
        _verify(provider, provider_type, sso_url, issuer, "1" + "0" * 400)
    except HTTPException as exc:
        assert exc.status_code == 400


@pytest.mark.parametrize(PROVIDER_ARGS, PROVIDERS)
def test_a_negative_integer_expiry_too_large_for_a_float_is_refused(
    provider, provider_type, sso_url, issuer
):
    """A -401-digit integer is a past expiry, and is refused as ``exp``.

    It is decoded as an int, so it is refused by the comparison with the
    current time, as before, and not by an OverflowError from the finiteness
    test.
    """
    with pytest.raises(HTTPException) as exc_info:
        _verify(provider, provider_type, sso_url, issuer, "-1" + "0" * 400)
    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == REFUSED_AS_EXP
