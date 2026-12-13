"""How an OIDC configuration's client secret is stored and read, through the API.

Against Postgres, with the rows read back by SQL: what the API answers says
nothing about what is in the table.

* A secret created or updated through the API is stored as a token in
  ``client_secret_ciphertext`` that the helper opens to it, with
  ``client_secret`` NULL; the API returns neither.
* A save writes both columns, whatever the session had loaded.
* A value in ``client_secret`` itself, which only the previous release writes
  (while both serve, during an upgrade), is the one read, an empty one
  included; the next save through this release stores it as a token.
* A secret over 1024 characters is refused with 400 on create and on update,
  and nothing is written; exactly 1024 is stored and read back. So is one
  with a U+0000 in it, which no text column holds, and one with an unpaired
  surrogate in it, which has no UTF-8 form.
* A configuration whose stored secret cannot be opened is still found by its
  domain; its token exchange ends ``sso_failed`` with one log line that names
  the configuration and nothing of the stored value. A SAML configuration
  signs in whatever its token column holds.

Every secret here is made when the test runs.
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Dict, List, Optional

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from backend.app.core.config import settings as core_settings
from modules.backend.app.api.v1.endpoints import sso as sso_endpoints
from modules.backend.app.core import sso_secret
from modules.backend.app.models.sso_config import SSOConfig, SSOProviderType
from modules.backend.app.services import sso_service
from modules.backend.tests.integration.api.test_sso_dashboard_sign_in import (
    DASH,
    _code_of,
    _error_of,
    _sign_in,
    _start,
    browser,
    config,
    dashboard,
    domain,
    email,
    groups,
    mode,
    provider,
    role_mapping,
)
from modules.backend.tests.integration.sso import fake_saml_idp
from modules.backend.tests.integration.sso.test_saml_sign_in_start import (
    API,
    saml_config,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

BASE = "/api/v1/auth/sso"
TABLE = "test_experimentation.sso_configs"
#: A SECRET_KEY no test process uses: what a token made under another key is.
OTHER_KEY = f"another-key-{uuid.uuid4().hex}{uuid.uuid4().hex[:12]}"


def _made_up(length: int = 0) -> str:
    """A client secret for one test, made when it runs; *length* characters
    when given."""
    value = f"made-up-{uuid.uuid4().hex}"
    return (value * (length // len(value) + 1))[:length] if length else value


def _payload(**overrides) -> Dict:
    payload = {
        "org_name": "Stored Secret Org",
        "org_domain": f"stored-{uuid.uuid4().hex[:10]}.example.com",
        "provider_type": "google",
        "entity_id": "client-id",
        "role_mapping": {},
        "is_enforced": False,
        "is_active": True,
    }
    payload.update(overrides)
    return payload


def _row(db: Session, config_id) -> Dict[str, Optional[str]]:
    """The two columns of one configuration, as the table holds them."""
    earlier, token = db.execute(
        text(
            "SELECT client_secret, client_secret_ciphertext "
            f"FROM {TABLE} WHERE id = :id"
        ),
        {"id": str(config_id)},
    ).one()
    return {"client_secret": earlier, "client_secret_ciphertext": token}


def _write(db: Session, config_id, **columns) -> None:
    """A raw UPDATE of one row: what the previous release, or a test, writes.
    The session's loaded objects are left as they were."""
    assignments = ", ".join(f"{name} = :{name}" for name in columns)
    db.execute(
        text(f"UPDATE {TABLE} SET {assignments} WHERE id = :id"),
        {**columns, "id": str(config_id)},
    )
    db.commit()


def _loaded(db: Session, config_id) -> SSOConfig:
    db.expire_all()
    return db.query(SSOConfig).filter(SSOConfig.id == config_id).one()


def _assert_stored_as_a_token(row: Dict[str, Optional[str]], secret: str) -> None:
    assert row["client_secret"] is None
    token = row["client_secret_ciphertext"]
    assert token is not None and token != secret
    assert secret not in token
    assert sso_secret.open_secret(token) == secret


# ---------------------------------------------------------------------------
# Create and update
# ---------------------------------------------------------------------------
@pytest.mark.regression
def test_a_secret_created_through_the_api_is_stored_as_a_token(
    admin_client: TestClient, db_session: Session
):
    secret = _made_up()
    created = admin_client.post(f"{BASE}/configs", json=_payload(client_secret=secret))
    assert created.status_code == 201, created.text
    _assert_stored_as_a_token(_row(db_session, created.json()["id"]), secret)
    assert _loaded(db_session, created.json()["id"]).client_secret == secret


@pytest.mark.regression
def test_a_secret_updated_through_the_api_is_stored_as_a_token(
    admin_client: TestClient, db_session: Session
):
    created = admin_client.post(
        f"{BASE}/configs", json=_payload(client_secret=_made_up())
    ).json()
    newer = _made_up()

    updated = admin_client.put(
        f"{BASE}/configs/{created['id']}", json={"client_secret": newer}
    )

    assert updated.status_code == 200, updated.text
    row = _row(db_session, created["id"])
    _assert_stored_as_a_token(row, newer)

    # An update that does not send the secret leaves the stored token alone.
    renamed = admin_client.put(
        f"{BASE}/configs/{created['id']}", json={"org_name": "Renamed"}
    )
    assert renamed.status_code == 200, renamed.text
    assert _row(db_session, created["id"]) == row


def test_the_api_returns_neither_the_secret_nor_its_token(
    admin_client: TestClient, db_session: Session
):
    secret = _made_up()
    created = admin_client.post(f"{BASE}/configs", json=_payload(client_secret=secret))
    config_id = created.json()["id"]
    token = _row(db_session, config_id)["client_secret_ciphertext"]
    answers = [
        created,
        admin_client.get(f"{BASE}/configs/{config_id}"),
        admin_client.get(f"{BASE}/configs"),
        admin_client.put(f"{BASE}/configs/{config_id}", json={"org_name": "Other"}),
    ]
    for answer in answers:
        assert answer.status_code in (200, 201), answer.text
        assert secret not in answer.text and token not in answer.text
        assert "client_secret" not in answer.text


@pytest.mark.regression
def test_a_save_writes_both_columns_whatever_the_session_had_loaded(
    db_session: Session,
):
    """The session loads a row whose ``client_secret`` is NULL; the previous
    release then writes a value there; the session saves a new secret. The
    UPDATE must name ``client_secret`` too, or that value would outlive the
    save and be the one read."""
    cfg = SSOConfig(
        org_name="Both Columns Org",
        org_domain=f"both-{uuid.uuid4().hex[:10]}.example.com",
        provider_type=SSOProviderType.GOOGLE,
        entity_id="client-id",
        client_secret=_made_up(),
    )
    db_session.add(cfg)
    db_session.commit()
    assert cfg.client_secret_plaintext is None  # loaded: NULL
    _write(db_session, cfg.id, client_secret=_made_up())
    assert cfg.client_secret_plaintext is None  # still what was loaded

    newer = _made_up()
    statements: List[str] = []

    def record(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("UPDATE"):
            statements.append(statement)

    bind = db_session.get_bind()
    event.listen(bind, "before_cursor_execute", record)
    try:
        cfg.client_secret = newer
        db_session.commit()
    finally:
        event.remove(bind, "before_cursor_execute", record)

    (update,) = [s for s in statements if "sso_configs" in s]
    assert "client_secret=" in update.replace(" ", "")
    assert "client_secret_ciphertext=" in update.replace(" ", "")
    _assert_stored_as_a_token(_row(db_session, cfg.id), newer)
    assert _loaded(db_session, cfg.id).client_secret == newer


# ---------------------------------------------------------------------------
# A value the previous release wrote after the upgrade
# ---------------------------------------------------------------------------
@pytest.mark.regression
def test_a_value_the_previous_release_wrote_is_the_one_read_until_the_next_save(
    admin_client: TestClient, db_session: Session
):
    older = _made_up()
    config_id = admin_client.post(
        f"{BASE}/configs", json=_payload(client_secret=older)
    ).json()["id"]
    newer = _made_up()
    _write(db_session, config_id, client_secret=newer)

    # Read: the newer value, not the token of the older one beside it.
    assert _loaded(db_session, config_id).client_secret == newer

    # The next save through this release, of any field, stores it as a token.
    saved = admin_client.put(f"{BASE}/configs/{config_id}", json={"org_name": "Saved"})
    assert saved.status_code == 200, saved.text
    _assert_stored_as_a_token(_row(db_session, config_id), newer)
    assert _loaded(db_session, config_id).client_secret == newer


@pytest.mark.regression
def test_an_empty_value_the_previous_release_wrote_reads_as_empty(
    admin_client: TestClient, db_session: Session
):
    """The previous release cleared the secret: the token of the older one
    must not come back, and the next save clears both columns."""
    config_id = admin_client.post(
        f"{BASE}/configs", json=_payload(client_secret=_made_up())
    ).json()["id"]
    _write(db_session, config_id, client_secret="")

    assert _loaded(db_session, config_id).client_secret == ""

    saved = admin_client.put(f"{BASE}/configs/{config_id}", json={"org_name": "Saved"})
    assert saved.status_code == 200, saved.text
    assert _row(db_session, config_id) == {
        "client_secret": None,
        "client_secret_ciphertext": None,
    }


# ---------------------------------------------------------------------------
# The longest secret
# ---------------------------------------------------------------------------
@pytest.mark.regression
def test_a_secret_over_1024_characters_is_refused_and_nothing_is_written(
    admin_client: TestClient, db_session: Session
):
    too_long = _made_up(1025)
    payload = _payload(client_secret=too_long)

    created = admin_client.post(f"{BASE}/configs", json=payload)

    assert created.status_code == 400, created.text
    assert created.json()["detail"] == "client_secret is longer than 1024 characters"
    assert too_long not in created.text
    assert (
        db_session.query(SSOConfig)
        .filter(SSOConfig.org_domain == payload["org_domain"])
        .count()
        == 0
    )

    existing = admin_client.post(
        f"{BASE}/configs", json=_payload(client_secret=_made_up())
    ).json()
    before = _row(db_session, existing["id"])
    updated = admin_client.put(
        f"{BASE}/configs/{existing['id']}",
        json={"client_secret": too_long, "org_name": "Not Saved"},
    )
    assert updated.status_code == 400, updated.text
    assert updated.json()["detail"] == sso_service.CLIENT_SECRET_TOO_LONG_DETAIL
    assert _row(db_session, existing["id"]) == before
    assert _loaded(db_session, existing["id"]).org_name == "Stored Secret Org"


@pytest.mark.regression
def test_a_secret_of_exactly_1024_characters_is_stored_and_read_back(
    admin_client: TestClient, db_session: Session
):
    longest = _made_up(1024)
    created = admin_client.post(f"{BASE}/configs", json=_payload(client_secret=longest))
    assert created.status_code == 201, created.text
    row = _row(db_session, created.json()["id"])
    _assert_stored_as_a_token(row, longest)
    assert len(row["client_secret_ciphertext"]) == 1464

    updated = admin_client.put(
        f"{BASE}/configs/{created.json()['id']}", json={"client_secret": longest}
    )
    assert updated.status_code == 200, updated.text
    assert _loaded(db_session, created.json()["id"]).client_secret == longest


@pytest.mark.regression
def test_a_secret_with_a_nul_character_is_refused_and_nothing_is_written(
    admin_client: TestClient, db_session: Session
):
    """PostgreSQL stores no U+0000 in text, so such a secret could never be
    put back into ``client_secret``: it is refused when it is sent."""
    unstorable = "made-up\x00" + _made_up()
    payload = _payload(client_secret=unstorable)

    created = admin_client.post(f"{BASE}/configs", json=payload)

    assert created.status_code == 400, created.text
    assert created.json()["detail"] == sso_service.CLIENT_SECRET_UNSTORABLE_DETAIL
    assert created.json()["detail"] == (
        "client_secret holds a character that cannot be stored (U+0000)"
    )
    assert (
        db_session.query(SSOConfig)
        .filter(SSOConfig.org_domain == payload["org_domain"])
        .count()
        == 0
    )

    existing = admin_client.post(
        f"{BASE}/configs", json=_payload(client_secret=_made_up())
    ).json()
    before = _row(db_session, existing["id"])
    updated = admin_client.put(
        f"{BASE}/configs/{existing['id']}", json={"client_secret": unstorable}
    )
    assert updated.status_code == 400, updated.text
    assert updated.json()["detail"] == sso_service.CLIENT_SECRET_UNSTORABLE_DETAIL
    assert _row(db_session, existing["id"]) == before


@pytest.mark.regression
def test_a_secret_with_an_unpaired_surrogate_is_refused_and_nothing_is_written(
    admin_client: TestClient, db_session: Session
):
    """JSON may escape half of a surrogate pair on its own (``"\\ud800"``);
    the server then holds a string with no UTF-8 form, which can be neither
    encrypted nor stored. It is refused when it is sent, as a U+0000 is. Sent
    as raw JSON text: the test client does not encode one itself."""
    mark = "SURROGATE-GOES-HERE"

    def raw(body: Dict) -> bytes:
        sent = json.dumps(body)
        assert sent.count(mark) == 1
        return sent.replace(mark, "\\ud800").encode("ascii")

    headers = {"content-type": "application/json"}
    payload = _payload(client_secret=_made_up() + mark)

    created = admin_client.post(
        f"{BASE}/configs", content=raw(payload), headers=headers
    )

    assert created.status_code == 400, created.text
    assert created.json()["detail"] == sso_service.CLIENT_SECRET_SURROGATE_DETAIL
    assert created.json()["detail"] == (
        "client_secret holds a character that cannot be stored (an unpaired surrogate)"
    )
    assert (
        db_session.query(SSOConfig)
        .filter(SSOConfig.org_domain == payload["org_domain"])
        .count()
        == 0
    )

    existing = admin_client.post(
        f"{BASE}/configs", json=_payload(client_secret=_made_up())
    ).json()
    before = _row(db_session, existing["id"])
    updated = admin_client.put(
        f"{BASE}/configs/{existing['id']}",
        content=raw({"client_secret": _made_up() + mark}),
        headers=headers,
    )
    assert updated.status_code == 400, updated.text
    assert updated.json()["detail"] == sso_service.CLIENT_SECRET_SURROGATE_DETAIL
    assert _row(db_session, existing["id"]) == before
    # A whole pair (one character outside the BMP) is stored as before.
    paired = _made_up() + "\U0001f511"
    accepted = admin_client.put(
        f"{BASE}/configs/{existing['id']}", json={"client_secret": paired}
    )
    assert accepted.status_code == 200, accepted.text
    assert _loaded(db_session, existing["id"]).client_secret == paired


# ---------------------------------------------------------------------------
# A stored secret this SECRET_KEY cannot open
# ---------------------------------------------------------------------------
@pytest.mark.regression
def test_an_unreadable_secret_fails_only_the_token_exchange_with_one_log_line(
    browser, db_session, config, dashboard, caplog
):
    """The configuration is still found by its domain and the browser is
    still sent to the provider; the callback's token exchange is what ends
    ``sso_failed``, before anything is sent to the provider."""
    unreadable = sso_secret.seal(_made_up(), OTHER_KEY)
    _write(db_session, config.id, client_secret_ciphertext=unreadable)

    started = _start(browser, config.org_domain)
    assert started.status_code == 302, started.text
    assert started.headers["location"].startswith(config.sso_url)

    with caplog.at_level(logging.DEBUG):
        answer = _sign_in(browser, config.org_domain)

    assert _error_of(answer)["sso_error"] == "sso_failed"
    naming = [r for r in caplog.records if str(config.id) in r.getMessage()]
    assert len(naming) == 1, [r.getMessage() for r in caplog.records]
    assert "re-enter the client secret" in naming[0].getMessage()
    assert naming[0].levelno == logging.ERROR
    for record in caplog.records:
        assert unreadable not in record.getMessage()
        assert unreadable[:24] not in record.getMessage()
    assert unreadable[:24] not in answer.headers["location"]


@pytest.mark.regression
def test_a_saml_configuration_signs_in_whatever_its_token_column_holds(
    browser, db_session, monkeypatch
):
    """A SAML sign-in never reads a client secret, so a token that cannot be
    opened, on the SAML configuration's own row, must not stop it. (One
    configuration per domain: the token has to be on this row to be met.)"""
    monkeypatch.setattr(core_settings, "DASHBOARD_ORIGINS", [DASH])
    monkeypatch.setattr(core_settings, "PUBLIC_BASE_URL", API)
    monkeypatch.setattr(core_settings, "AUTH_PROVIDER", "local")
    key = fake_saml_idp.new_signing_key()
    saml_domain = f"saml-{uuid.uuid4().hex[:10]}.example.com"
    cfg = saml_config(db_session, saml_domain, key.certificate_pem)
    _write(
        db_session,
        cfg.id,
        client_secret_ciphertext=sso_secret.seal(_made_up(), OTHER_KEY),
    )
    address = f"sam-{uuid.uuid4().hex[:8]}@{saml_domain}"

    answer = fake_saml_idp.sign_in(browser, cfg, key, address, return_to=DASH)

    assert fake_saml_idp.sso_error_of(answer) is None, answer.headers["location"]
    exchanged = fake_saml_idp.exchange(browser, answer)
    assert exchanged.status_code == 200, exchanged.text
    assert exchanged.json()["user"]["email"] == address


# ---------------------------------------------------------------------------
# The previous release, serving beside this one
# ---------------------------------------------------------------------------
@pytest.mark.regression
def test_a_reader_of_the_earlier_column_alone_ends_its_oidc_sign_in_sso_failed(
    browser, db_session, config, dashboard, monkeypatch
):
    """What the previous release does against the upgraded schema: it reads
    ``client_secret`` itself, which this release leaves NULL, so it sends the
    provider an empty secret and the sign-in ends ``sso_failed``. The same
    configuration signs in when the secret is read as this release reads it."""
    assert _row(db_session, config.id)["client_secret"] is None
    _code_of(_sign_in(browser, config.org_domain))

    monkeypatch.setattr(
        sso_endpoints._ConfigValues,
        "client_secret",
        property(lambda self: self.client_secret_plaintext),
    )

    answer = _sign_in(browser, config.org_domain)
    assert _error_of(answer)["sso_error"] == "sso_failed"
