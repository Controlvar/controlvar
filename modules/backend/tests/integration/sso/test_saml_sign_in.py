"""Signing in with SAML from the dashboard, through the ACS route (#123).

The browser is the test client and the identity provider is
``fake_saml_idp.py``, which signs in this process. The sign-in starts at
``GET /login``, the provider's response is posted to the ACS, and the ACS
answers 303 to the dashboard: ``/sso/complete#code=`` for a response it
accepts, ``/login?sso_error=...&provider=saml`` for one it refuses. The code
is exchanged at ``POST /exchange`` for the session a password sign-in gets.

What this pins:

* the whole sign-in ends in a session ``/users/me`` accepts;
* a response is used once, also when two arrive together;
* only a response to a sign-in started here, for this configuration, before
  its row expired (by the database's clock);
* until the signature verifies, every refusal is ``sso_failed``, and nothing
  is written; after it, each refusal has its own code;
* the browser is sent only to the row's dashboard origin, checked again;
* without python3-saml the ACS answers 501 in every environment;
* one ``user_login`` entry per sign-in, written at ``/exchange``.

Against Postgres; authentication is real (only the database is overridden).
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from typing import Dict, Optional
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from backend.app.core.config import settings as core_settings
from backend.app.models.audit_log import AuditLog
from backend.app.models.user import User, UserRole
from modules.backend.app.services import sso_service
from modules.backend.tests.integration.sso.fake_saml_idp import (
    AuthnRequest,
    SigningKey,
    build_assertion,
    build_response,
    encode,
    new_signing_key,
    sign,
    signed_response,
)
from modules.backend.tests.integration.sso.test_saml_sign_in_start import (
    API,
    DASH,
    SECRET,
    browser,
    config,
    dashboard,
    domain,
    idp_key,
    role_mapping,
    rows,
    saml_config,
    sp_acs_url,
    sp_entity_id,
    started,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.regression]

EXCHANGE = "/api/v1/auth/sso/exchange"


@pytest.fixture(scope="module")
def other_key() -> SigningKey:
    return new_signing_key("other.example.test")


@pytest.fixture
def email(domain) -> str:
    return f"sam-{uuid.uuid4().hex[:8]}@{domain}"


def respond(
    key: SigningKey, config, request: Optional[AuthnRequest], email: str, **changes
):
    """The SAMLResponse *key*'s provider posts for *email*, answering *request*."""
    return signed_response(
        key,
        email=email,
        entity_id=sp_entity_id(config.id),
        acs_url=sp_acs_url(config.id),
        in_response_to=request.id if request else None,
        **changes,
    )


def post(browser, config, saml_response: str, **form):
    return browser.post(
        f"/api/v1/auth/sso/saml/{config.id}/acs",
        data={"SAMLResponse": saml_response, **form},
        follow_redirects=False,
    )


def code_of(resp, origin: str = DASH) -> str:
    assert resp.status_code == 303, resp.text
    assert resp.headers["cache-control"] == "no-store"
    location = resp.headers["location"]
    prefix = f"{origin}/sso/complete#code="
    assert location.startswith(prefix), location
    return location[len(prefix) :]


def refused(resp, origin: str = DASH) -> Dict[str, str]:
    """The refusal's parameters, after checking its shape: a 303, no code."""
    assert resp.status_code == 303, resp.text
    assert resp.headers["cache-control"] == "no-store"
    location = resp.headers["location"]
    assert location.startswith(f"{origin}/login?"), location
    assert "#" not in location and "code=" not in location
    params = {k: v[0] for k, v in parse_qs(urlparse(location).query).items()}
    assert set(params) <= {"sso_error", "provider", "idp_error", "request_id"}
    assert params["provider"] == "saml"
    return params


def exchange(browser, code: str):
    return browser.post(EXCHANGE, json={"code": code, "secret": SECRET})


def user_logins(db_session: Session, email: str) -> int:
    db_session.expire_all()
    user = db_session.query(User).filter(User.email == email).first()
    if user is None:
        return 0
    return (
        db_session.query(AuditLog)
        .filter(AuditLog.entity_id == user.id, AuditLog.action_type == "user_login")
        .count()
    )


def set_expired(db_session: Session, request_id: str) -> None:
    """Expire a row the way time would: its expires_at, by the database's clock."""
    db_session.execute(
        text(
            "UPDATE test_experimentation.sso_saml_requests "
            "SET expires_at = now() - interval '1 second' WHERE id = :id"
        ),
        {"id": request_id},
    )
    db_session.commit()


def set_used(db_session: Session, request_id: str) -> None:
    db_session.execute(
        text(
            "UPDATE test_experimentation.sso_saml_requests "
            "SET used_at = now() WHERE id = :id"
        ),
        {"id": request_id},
    )
    db_session.commit()


# ---------------------------------------------------------------------------
# The sign-in
# ---------------------------------------------------------------------------


def test_a_signed_response_becomes_a_session(
    browser, db_session, dashboard, config, domain, idp_key, email, monkeypatch
):
    monkeypatch.setattr(core_settings, "AUTH_PROVIDER", "local")
    request = started(browser, domain)

    code = code_of(post(browser, config, respond(idp_key, config, request, email)))
    exchanged = exchange(browser, code)

    assert exchanged.status_code == 200, exchanged.text
    assert exchanged.json()["user"]["email"] == email
    me = browser.get(
        "/api/v1/users/me",
        headers={"Authorization": f"Bearer {exchanged.json()['access_token']}"},
    )
    assert me.status_code == 200, me.text
    assert me.json()["email"] == email
    (row,) = rows(db_session, id=request.id)
    assert row["used_at"] is not None


def test_the_code_needs_the_starting_tabs_secret(
    browser, dashboard, config, domain, idp_key, email
):
    request = started(browser, domain)
    code = code_of(post(browser, config, respond(idp_key, config, request, email)))
    wrong = browser.post(EXCHANGE, json={"code": code, "secret": "B" * 43})
    assert wrong.status_code == 400, wrong.text


def test_one_user_login_entry_per_sign_in_and_none_per_refusal(
    browser, db_session, dashboard, config, domain, idp_key, email
):
    request = started(browser, domain)
    saml_response = respond(idp_key, config, request, email)

    code = code_of(post(browser, config, saml_response))
    assert user_logins(db_session, email) == 0
    assert exchange(browser, code).status_code == 200
    assert user_logins(db_session, email) == 1

    refused(post(browser, config, saml_response))
    assert user_logins(db_session, email) == 1


@pytest.mark.parametrize("role_mapping", [{"saml-admins": "developer"}])
def test_a_mapped_group_sets_a_new_accounts_role(
    browser, db_session, dashboard, config, domain, idp_key, email, role_mapping
):
    request = started(browser, domain)
    saml_response = respond(idp_key, config, request, email, groups=["saml-admins"])
    user = exchange(browser, code_of(post(browser, config, saml_response))).json()[
        "user"
    ]
    assert user["role"].lower() == "developer"


# ---------------------------------------------------------------------------
# One request, used once
# ---------------------------------------------------------------------------


def test_the_same_response_posted_twice_is_refused_the_second_time(
    browser, dashboard, config, domain, idp_key, email
):
    request = started(browser, domain)
    saml_response = respond(idp_key, config, request, email)

    code_of(post(browser, config, saml_response))
    assert refused(post(browser, config, saml_response))["sso_error"] == "sso_state"


def test_a_row_is_consumed_once_by_the_one_update(db_session, config, dashboard):
    row_id = f"_once_{uuid.uuid4().hex}"
    _insert_row(db_session, row_id, config.id)
    assert sso_service.consume_saml_request(db_session, row_id) is True
    assert sso_service.consume_saml_request(db_session, row_id) is False


def test_an_expired_row_is_not_consumed(db_session, config, dashboard):
    row_id = f"_late_{uuid.uuid4().hex}"
    _insert_row(db_session, row_id, config.id)
    set_expired(db_session, row_id)
    assert sso_service.consume_saml_request(db_session, row_id) is False


def _insert_row(db_session: Session, row_id: str, config_id) -> None:
    db_session.execute(
        text(
            "INSERT INTO test_experimentation.sso_saml_requests "
            "(id, config_id, return_to, handoff_hash, expires_at) "
            "VALUES (:id, :cfg, :rt, :hh, now() + interval '10 minutes')"
        ),
        {"id": row_id, "cfg": config_id, "rt": DASH, "hh": "h" * 43},
    )
    db_session.commit()


def test_two_consumers_at_once_one_succeeds(db_session, config, dashboard):
    """A consumes and has not committed; B tries in a thread and waits for A's
    row lock; A commits; B then matches nothing."""
    row_id = f"_race_{uuid.uuid4().hex}"
    _insert_row(db_session, row_id, config.id)
    # Each on a connection of its own: the fixture's bind may be one connection.
    bind = db_session.get_bind()
    factory = sessionmaker(
        bind=getattr(bind, "engine", bind), autocommit=False, autoflush=False
    )
    first, second = factory(), factory()
    results: Dict[str, bool] = {}
    held = {"commit": first.commit}
    try:
        # A's commit is held back: consume_saml_request commits at its end.
        first.commit = lambda: None  # type: ignore[method-assign]
        results["first"] = sso_service.consume_saml_request(first, row_id)
        # In A's open transaction, so on the connection that holds the row.
        first_pid = first.execute(text("SELECT pg_backend_pid()")).scalar()

        thread = threading.Thread(
            target=lambda: results.update(
                second=sso_service.consume_saml_request(second, row_id)
            )
        )
        thread.start()
        _wait_until_blocked_by(db_session, first_pid)
        held["commit"]()
        thread.join(timeout=30)
        assert not thread.is_alive()
    finally:
        first.close()
        second.close()
    assert results == {"first": True, "second": False}


def _wait_until_blocked_by(db_session: Session, pid: int) -> None:
    """Until another backend waits on *pid*'s locks; bounded, never a fixed sleep."""
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        waiting = db_session.execute(
            text(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE :pid = ANY(pg_blocking_pids(pid))"
            ),
            {"pid": pid},
        ).scalar()
        db_session.commit()
        if waiting:
            return
        time.sleep(0.05)
    pytest.fail("the second consumer never waited on the first one's row")


# ---------------------------------------------------------------------------
# Only a response to a sign-in started here
# ---------------------------------------------------------------------------


def test_a_response_started_from_the_identity_provider_is_refused(
    browser, dashboard, config, idp_key, email
):
    params = refused(post(browser, config, respond(idp_key, config, None, email)))
    assert params["sso_error"] == "sso_unsolicited"


def test_a_response_to_a_request_never_issued_is_refused(
    browser, dashboard, config, idp_key, email
):
    never = AuthnRequest(
        id=f"ONELOGIN_{uuid.uuid4().hex}",
        acs_url="",
        destination="",
        relay_state=None,
        xml="",
    )
    params = refused(post(browser, config, respond(idp_key, config, never, email)))
    assert params["sso_error"] == "sso_state"


def test_a_request_started_for_another_configuration_is_refused(
    browser, db_session, dashboard, config, idp_key, email
):
    """The row names the other configuration; the response is signed by this
    configuration's IdP, for this configuration, and names that row."""
    other_domain = f"saml-{uuid.uuid4().hex[:10]}.example.com"
    saml_config(db_session, other_domain, idp_key.certificate_pem)
    other_request = started(browser, other_domain)

    params = refused(
        post(browser, config, respond(idp_key, config, other_request, email))
    )

    assert params["sso_error"] == "sso_state"
    (row,) = rows(db_session, id=other_request.id)
    assert row["used_at"] is None


def test_a_response_after_its_request_expired_is_refused(
    browser, db_session, dashboard, config, domain, idp_key, email
):
    request = started(browser, domain)
    set_expired(db_session, request.id)

    params = refused(post(browser, config, respond(idp_key, config, request, email)))

    assert params["sso_error"] == "sso_expired"


def test_a_response_for_another_configuration_is_refused(
    browser, db_session, dashboard, config, domain, idp_key, email
):
    """Addressed to another configuration's entity ID and ACS URL."""
    request = started(browser, domain)
    other = MagicMock(id=uuid.uuid4())
    params = refused(post(browser, config, respond(idp_key, other, request, email)))
    assert params["sso_error"] == "sso_failed"


# ---------------------------------------------------------------------------
# Until the signature verifies, every refusal is sso_failed and nothing is
# written
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("row_state", ["live", "used", "expired"])
@pytest.mark.parametrize("broken", ["another-key", "edited"])
def test_a_broken_signature_is_sso_failed_whatever_its_row(
    browser,
    db_session,
    dashboard,
    config,
    domain,
    idp_key,
    other_key,
    email,
    row_state,
    broken,
):
    request = started(browser, domain)
    if row_state == "used":
        set_used(db_session, request.id)
    elif row_state == "expired":
        set_expired(db_session, request.id)
    before = rows(db_session, id=request.id)
    if broken == "another-key":
        saml_response = respond(other_key, config, request, email)
    else:
        saml_response = _edited(idp_key, config, request, email)

    params = refused(post(browser, config, saml_response))

    assert params["sso_error"] == "sso_failed"
    db_session.expire_all()
    assert rows(db_session, id=request.id) == before


def _edited(key, config, request, email) -> str:
    """Signed for *email*, then its NameID changed to another address."""
    assertion = sign(
        build_assertion(
            email=email,
            entity_id=sp_entity_id(config.id),
            acs_url=sp_acs_url(config.id),
            in_response_to=request.id,
        ),
        key,
    )
    other = f"mallory@{email.rpartition('@')[2]}"
    return encode(
        build_response(
            assertion.replace(f">{email}<", f">{other}<"),
            acs_url=sp_acs_url(config.id),
            in_response_to=request.id,
        )
    )


def test_a_broken_signature_for_a_superusers_address_is_sso_failed(
    browser, db_session, dashboard, config, domain, other_key
):
    address = f"root-{uuid.uuid4().hex[:6]}@{domain}"
    db_session.add(
        User(
            username=f"r_{uuid.uuid4().hex[:10]}",
            email=address,
            hashed_password="not-a-real-hash",
            is_active=True,
            is_superuser=True,
            role=UserRole.ADMIN,
        )
    )
    db_session.commit()
    request = started(browser, domain)

    params = refused(
        post(browser, config, respond(other_key, config, request, address))
    )

    assert params["sso_error"] == "sso_failed"


def test_a_response_without_in_response_to_and_a_broken_signature_is_sso_failed(
    browser, dashboard, config, other_key, email
):
    params = refused(post(browser, config, respond(other_key, config, None, email)))
    assert params["sso_error"] == "sso_failed"


# ---------------------------------------------------------------------------
# What the browser is told, and where it is sent
# ---------------------------------------------------------------------------


def test_an_inactive_account_is_refused_with_no_code(
    browser, db_session, dashboard, config, domain, idp_key, email
):
    db_session.add(
        User(
            username=f"u_{uuid.uuid4().hex[:10]}",
            email=email,
            hashed_password="not-a-real-hash",
            is_active=False,
            role=UserRole.VIEWER,
        )
    )
    db_session.commit()
    request = started(browser, domain)

    params = refused(post(browser, config, respond(idp_key, config, request, email)))

    assert params["sso_error"] == "sso_inactive"


def test_a_signed_refusal_from_the_identity_provider_says_only_its_code(
    browser, dashboard, config, domain, idp_key
):
    request = started(browser, domain)
    xml = sign(
        build_response(
            acs_url=sp_acs_url(config.id),
            in_response_to=request.id,
            status="urn:oasis:names:tc:SAML:2.0:status:Responder",
            second_status="urn:oasis:names:tc:SAML:2.0:status:RequestDenied",
            status_message='<script>alert("x")</script> Ask the help desk',
        ),
        idp_key,
    )

    resp = post(browser, config, encode(xml))

    params = refused(resp)
    assert (params["sso_error"], params["idp_error"]) == (
        "sso_idp_error",
        "request_denied",
    )
    for text_from_the_idp in ("script", "alert", "help desk"):
        assert text_from_the_idp not in resp.headers["location"]


def test_a_refusal_logs_its_reason_and_never_the_response(
    browser, dashboard, config, domain, idp_key, email, caplog
):
    caplog.set_level(logging.INFO)
    request = started(browser, domain)
    saml_response = respond(
        idp_key, config, request, email, recipient=f"{sp_acs_url(config.id)}/elsewhere"
    )

    resp = post(browser, config, saml_response)

    assert refused(resp)["sso_error"] == "sso_failed"
    assert "Recipient is not this ACS URL" in caplog.text
    assert saml_response[:40] not in caplog.text
    assert saml_response[:40] not in resp.headers["location"]


def test_relay_state_never_chooses_where_the_browser_goes(
    browser, dashboard, config, domain, idp_key, email
):
    request = started(browser, domain)
    resp = post(
        browser,
        config,
        respond(idp_key, config, request, email),
        RelayState="https://elsewhere.example.net",
    )
    code_of(resp)


def test_a_dashboard_origin_removed_since_the_start_is_not_used(
    browser, dashboard, config, domain, idp_key, email, monkeypatch
):
    request = started(browser, domain)
    monkeypatch.setattr(
        core_settings, "DASHBOARD_ORIGINS", ["https://new-dash.example.com"]
    )

    resp = post(browser, config, respond(idp_key, config, request, email))

    params = refused(resp, origin="https://new-dash.example.com")
    assert params["sso_error"] == "sso_failed"


def test_a_refusal_before_the_row_is_known_goes_to_the_primary_origin(
    browser, dashboard, config, monkeypatch
):
    monkeypatch.setattr(
        core_settings, "DASHBOARD_ORIGINS", ["https://first.example.com", DASH]
    )
    params = refused(
        post(browser, config, "bm90IHhtbA=="), origin="https://first.example.com"
    )
    assert params["sso_error"] == "sso_failed"


def test_with_no_origin_to_send_it_to_the_refusal_is_fixed_json(
    browser, dashboard, config, monkeypatch
):
    monkeypatch.setattr(
        type(core_settings), "primary_dashboard_origin", property(lambda self: None)
    )
    resp = post(browser, config, "bm90IHhtbA==")
    assert resp.status_code == 400, resp.text
    assert resp.json() == {
        "detail": "This SAML sign-in could not be completed; start it again from the dashboard",
        "sso_error": "sso_failed",
    }


@pytest.mark.parametrize("raised", ["http-exception", "unexpected"])
def test_an_error_inside_the_sign_in_is_still_a_redirect(
    browser, dashboard, config, domain, idp_key, email, monkeypatch, raised
):
    def boom(*args, **kwargs):
        if raised == "http-exception":
            raise HTTPException(status_code=500, detail="boom")
        raise RuntimeError("boom")

    monkeypatch.setattr(sso_service, "provision_user", boom)
    request = started(browser, domain)

    params = refused(post(browser, config, respond(idp_key, config, request, email)))

    assert params["sso_error"] == "sso_failed"


@pytest.mark.parametrize("value", ["", None], ids=["empty", "absent"])
def test_no_saml_response_is_refused(browser, dashboard, config, value):
    resp = browser.post(
        f"/api/v1/auth/sso/saml/{config.id}/acs",
        data={} if value is None else {"SAMLResponse": value},
        follow_redirects=False,
    )
    assert refused(resp)["sso_error"] == "sso_failed"


def test_a_response_over_the_bound_is_refused_before_it_is_decoded(
    browser, dashboard, config, monkeypatch
):
    reads = MagicMock(side_effect=AssertionError("decoded"))
    monkeypatch.setattr(sso_service, "saml_response_in_response_to", reads)
    monkeypatch.setattr(sso_service, "verify_saml_response", reads)

    resp = post(browser, config, "A" * (sso_service.SAML_RESPONSE_MAX_LENGTH + 1))

    assert refused(resp)["sso_error"] == "sso_failed"
    reads.assert_not_called()


def test_a_response_at_the_bound_is_read(browser, dashboard, config, monkeypatch):
    reads = MagicMock(return_value=None)
    monkeypatch.setattr(sso_service, "saml_response_in_response_to", reads)
    post(browser, config, "A" * sso_service.SAML_RESPONSE_MAX_LENGTH)
    reads.assert_called_once()


# ---------------------------------------------------------------------------
# Without python3-saml, or without PUBLIC_BASE_URL
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "environment", ["development", "test", "staging", "production"]
)
def test_without_the_library_the_acs_answers_501_in_every_environment(
    browser, dashboard, config, monkeypatch, environment
):
    monkeypatch.setattr(core_settings, "ENVIRONMENT", environment)
    monkeypatch.setattr(sso_service, "_SAML_AVAILABLE", False)
    reads = MagicMock(side_effect=AssertionError("read without the library"))
    monkeypatch.setattr(sso_service, "saml_response_in_response_to", reads)

    resp = post(browser, config, "bm90IHhtbA==")

    assert resp.status_code == 501, resp.text
    assert resp.json() == {"detail": sso_service.SAML_NOT_INSTALLED_DETAIL}
    reads.assert_not_called()


def test_without_public_base_url_the_acs_answers_501(
    browser, dashboard, config, monkeypatch
):
    monkeypatch.setattr(core_settings, "PUBLIC_BASE_URL", None)
    resp = post(browser, config, "bm90IHhtbA==")
    assert resp.status_code == 501, resp.text
    assert resp.json() == {"detail": sso_service.SAML_PUBLIC_BASE_URL_DETAIL}


def test_the_stand_in_parser_is_gone():
    assert not hasattr(sso_service, "_parse_saml_response_stub")
    assert not hasattr(sso_service, "parse_saml_response")
