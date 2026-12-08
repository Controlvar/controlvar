"""Every SSO sign-in ends with a token the platform signs itself.

The OIDC callback and the dashboard's code exchange answer with
``create_local_access_token`` -- the token a password sign-in gets. A SAML
sign-in ends at the same exchange: the assertion consumer answers with a
hand-off code, never a token. Both are HS256 tokens signed with
``SECRET_KEY``, not Cognito's. So an SSO sign-in can work only where the API
accepts its own tokens (``AUTH_PROVIDER=local``):
``backend/tests/unit/services/test_cognito_mode_needs_no_iam.py`` shows such a
token refused under Cognito. And rotating ``SECRET_KEY`` invalidates every one
of them.
"""

from __future__ import annotations

import ast
import inspect
import uuid
from types import SimpleNamespace

import jwt
import pytest

from backend.app.core import security
from backend.app.core.config import settings
from modules.backend.app.api.v1.endpoints import sso

pytestmark = [pytest.mark.unit, pytest.mark.regression]


def _user():
    return SimpleNamespace(
        id=uuid.uuid4(), email="sso@example.com", username="sso", role=None
    )


def test_the_sso_routes_answer_with_the_platforms_own_token():
    assert sso.create_local_access_token is security.create_local_access_token
    tree = ast.parse(inspect.getsource(sso))
    issued = [
        node.func.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in ("create_local_access_token", "_issue_jwt")
    ]
    # `_exchange_session` (the dashboard's exchange, OIDC and SAML alike) and
    # `_oidc_sign_in` (the OIDC callback's JSON answer).
    assert sorted(issued) == [
        "create_local_access_token",
        "create_local_access_token",
    ], issued


def test_an_oidc_sign_ins_token_is_refused_once_the_jwt_secret_changes(monkeypatch):
    monkeypatch.setattr(settings, "SECRET_KEY", "a" * 64)
    token = sso.create_local_access_token(_user())
    assert security.decode_local_token(token)["iss"] == security.LOCAL_TOKEN_ISSUER
    monkeypatch.setattr(settings, "SECRET_KEY", "b" * 64)
    with pytest.raises(security.InvalidTokenError):
        security.decode_local_token(token)


def test_a_saml_sign_ins_token_is_signed_with_the_jwt_secret(monkeypatch):
    """A SAML sign-in's token is the exchange's: `_exchange_session` mints it."""
    exchange = ast.unparse(ast.parse(inspect.getsource(sso._exchange_session)))
    assert "create_local_access_token(user)" in exchange
    acs = ast.unparse(ast.parse(inspect.getsource(sso.saml_acs)))
    assert "issue_handoff_code(" in acs and "create_local_access_token" not in acs
    monkeypatch.setattr(settings, "SECRET_KEY", "a" * 64)
    token = sso.create_local_access_token(_user())
    assert jwt.get_unverified_header(token)["alg"] == "HS256"
    assert security.decode_local_token(token)["sub"]
    monkeypatch.setattr(settings, "SECRET_KEY", "b" * 64)
    with pytest.raises(security.InvalidTokenError):
        security.decode_local_token(token)
