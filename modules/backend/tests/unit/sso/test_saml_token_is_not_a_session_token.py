"""What the SAML ACS hands the browser is not a session token (#501, #123).

The ACS answers with a hand-off code in the dashboard's URL fragment; the
session is minted only at ``POST /exchange``, by
``security.create_local_access_token``, which writes the account's password
stamp (``pwv``). A code is signed with a key of its own, so
``security.decode_local_token`` refuses it. The core test
``backend/tests/unit/core/test_local_token_mint_sites.py`` pins which functions
may encode with ``SECRET_KEY`` or write the local issuer.
"""

from __future__ import annotations

import ast
import inspect
import uuid

import pytest

from backend.app.core import security
from backend.app.core.config import settings
from modules.backend.app.api.v1.endpoints import sso
from modules.backend.app.services import sso_service

pytestmark = [pytest.mark.unit, pytest.mark.regression]


def test_a_saml_token_is_refused_as_a_local_access_token(monkeypatch):
    monkeypatch.setattr(settings, "SECRET_KEY", "s" * 64)
    code = sso_service.issue_handoff_code(uuid.uuid4(), "h" * 43)
    with pytest.raises(security.InvalidTokenError):
        security.decode_local_token(code)


def test_the_acs_mints_a_hand_off_code_and_no_session():
    called = {
        node.func.attr if isinstance(node.func, ast.Attribute) else node.func.id
        for node in ast.walk(ast.parse(inspect.getsource(sso.saml_acs)))
        if isinstance(node, ast.Call)
        and isinstance(node.func, (ast.Attribute, ast.Name))
    }
    assert "issue_handoff_code" in called
    assert not called & {"create_local_access_token", "encode", "_issue_jwt"}
    assert not hasattr(sso, "_issue_jwt")
