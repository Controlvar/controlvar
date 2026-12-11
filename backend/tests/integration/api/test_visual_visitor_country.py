"""The visitor's country from the CDN, on ``POST /api/v1/tracking/visual``.

Through the real route on Postgres: experiments made and started through the
experiment routes by a DEVELOPER, an API key made through
``POST /api/v1/api-keys``, the two settings set on the settings object, and
every answer read back from the exposure it wrote. The route reads the
country from the request's raw headers and hands it to the answer, so only a
request to the route itself shows what is recorded. Held here:

* with the CDN's secret, once, and one country header holding two capital
  letters other than ``XX``, the exposure records ``web_country`` and
  ``breakdown=web_country`` lists it; without the secret it records none;
* a wrong secret, a missing one, two of them in either order, and a value
  that is not ASCII give no country and a 200;
* a country that is not two capital letters, ``XX``, an empty value, and two
  country headers give none;
* with the feature off, or the secret unset or empty, nothing is recorded,
  even for an empty secret header;
* a ``web_country`` the page sends is dropped, off or on;
* the secret is in no log record and nowhere on standard output or error;
* the route makes no outbound call: no socket connects and no name is looked
  up while it answers;
* the two once-per-process lines are logged once each, with no header value;
* an experiment's audience on ``web_country`` uses the CDN's country.
"""

from __future__ import annotations

import logging
import secrets
import socket
import uuid
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pytest
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from backend.app.core import visitor_country
from backend.app.core.config import settings
from backend.app.models.event import Event
from backend.app.models.global_holdout import GlobalHoldout
from backend.app.models.user import UserRole
from backend.tests.integration.api.route_helpers import (
    api_client,
    api_key,
    auth,
    local_sign_in,
    make_user,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

EXPERIMENTS = "/api/v1/experiments"
VISUAL = "/api/v1/tracking/visual"
PREFIX = "visualcountry-"
VISITOR = "vcountry-"
SCHEMA = "test_experimentation"
SECRET_HEADER = visitor_country.SECRET_HEADER
COUNTRY = "CF-IPCountry"

Headers = Sequence[Tuple[Any, Any]]


@pytest.fixture(autouse=True)
def _local_auth(monkeypatch):
    local_sign_in(monkeypatch)
    monkeypatch.setattr(settings, "CACHE_ENABLED", False)


@pytest.fixture(autouse=True)
def _off(monkeypatch):
    """Each test starts with the feature off and the once-lines unlogged."""
    monkeypatch.setattr(settings, "VISITOR_COUNTRY_HEADER", None)
    monkeypatch.setattr(settings, "VISITOR_COUNTRY_SECRET", None)
    visitor_country._NOTES.clear()
    yield
    visitor_country._NOTES.clear()


@pytest.fixture(autouse=True)
def _no_holdout(db_session):
    """No active global holdout, so an eligible visitor is assigned."""
    parked = (
        db_session.query(GlobalHoldout).filter(GlobalHoldout.is_active.is_(True)).all()
    )
    for row in parked:
        row.is_active = False
    db_session.commit()
    yield
    db_session.rollback()
    for row in parked:
        db_session.merge(row).is_active = True
    db_session.commit()


def _session(db_session):
    factory = sessionmaker(bind=db_session.get_bind(), autoflush=False)
    session = factory()
    session.execute(text(f"SET search_path TO {SCHEMA}"))
    return session


@pytest.fixture(autouse=True)
def _remove_what_the_tests_made(db_session):
    yield
    session = _session(db_session)
    try:
        session.execute(
            text("DELETE FROM events WHERE user_id LIKE :p"), {"p": f"{VISITOR}%"}
        )
        session.execute(
            text("DELETE FROM experiments WHERE name LIKE :p"), {"p": f"{PREFIX}%"}
        )
        session.commit()
    finally:
        session.close()


@pytest.fixture
def client(db_session):
    with api_client(db_session) as c:
        yield c


@pytest.fixture
def developer(db_session):
    return make_user(db_session, UserRole.DEVELOPER, tag="vcountry")


@pytest.fixture
def key(client, developer):
    return api_key(client, developer)


def _on(monkeypatch, secret: Optional[str], header: Optional[str] = COUNTRY) -> None:
    monkeypatch.setattr(settings, "VISITOR_COUNTRY_HEADER", header)
    monkeypatch.setattr(settings, "VISITOR_COUNTRY_SECRET", secret)


def _host() -> str:
    return f"shop-{uuid.uuid4().hex[:10]}.example.com"


def _visitor() -> str:
    return f"{VISITOR}{uuid.uuid4().hex[:12]}"


def _country_rule(country: str) -> Dict[str, Any]:
    return {
        "logical_operator": "AND",
        "groups": [
            {
                "logical_operator": "AND",
                "conditions": [
                    {"attribute": "web_country", "operator": "equals", "value": country}
                ],
            }
        ],
    }


def _running(
    client, user, host: str, *, targeting: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    page = {"match": "prefix", "url": f"https://{host}/"}
    body: Dict[str, Any] = {
        "name": f"{PREFIX}{uuid.uuid4().hex[:8]}",
        "experiment_type": "a_b",
        "visual_config": {
            "version": 1,
            "editor_url": f"https://{host}/",
            "pages": [page],
            "goals": [],
        },
        "variants": [
            {"name": "Control", "is_control": True, "traffic_allocation": 0},
            {
                "name": "B",
                "is_control": False,
                "traffic_allocation": 100,
                "visual_changes": {
                    "version": 1,
                    "changes": [{"op": "hide", "selector": "#promo"}],
                },
            },
        ],
        "metrics": [
            {
                "name": "Buy clicks",
                "event_name": "click_buy",
                "metric_type": "conversion",
                "is_primary": True,
            }
        ],
    }
    if targeting is not None:
        body["targeting_rules"] = targeting
    created = client.post(f"{EXPERIMENTS}/", json=body, headers=auth(user))
    assert created.status_code == 201, created.text
    experiment = created.json()
    read = client.get(f"{EXPERIMENTS}/{experiment['id']}", headers=auth(user))
    assert read.status_code == 200, read.text
    started = client.post(
        f"{EXPERIMENTS}/{experiment['id']}/start",
        json={"design_etag": read.json()["design_etag"]},
        headers=auth(user),
    )
    assert started.status_code == 200, started.text
    return started.json()


def _ask(
    client,
    key: Dict[str, str],
    host: str,
    user_id: str,
    sent: Headers = (),
    *,
    context: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """One page request with the extra headers *sent* (a list, so a header
    may be sent twice); always a 200."""
    body: Dict[str, Any] = {
        "user_id": user_id,
        "host": host,
        "path": "/",
        "format_version": 1,
    }
    if context is not None:
        body["context"] = context
    headers: List[Tuple[Any, Any]] = list(key.items()) + list(sent)
    response = client.post(VISUAL, json=body, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def _recorded(db_session, experiment_id: str, user_id: str) -> Dict[str, Any]:
    """The context the visitor's one exposure records."""
    session = _session(db_session)
    try:
        (exposure,) = (
            session.query(Event)
            .filter(
                Event.experiment_id == uuid.UUID(experiment_id),
                Event.user_id == user_id,
                Event.event_type == "exposure",
            )
            .all()
        )
        return exposure.event_metadata or {}
    finally:
        session.close()


def _country_rows(client, user, experiment_id: str) -> Dict[str, int]:
    response = client.get(
        f"/api/v1/results/{experiment_id}",
        params={"breakdown": "web_country", "use_cache": "false"},
        headers=auth(user),
    )
    assert response.status_code == 200, response.text
    return {
        s["segment_value"]: sum(v["sample_size"] for v in s["variants"])
        for s in response.json()["breakdown"]["segments"]
    }


# --- recorded, and broken down ------------------------------------------------------


def test_a_request_through_the_cdn_records_its_country_and_one_without_does_not(
    client, db_session, developer, key, monkeypatch
):
    secret = secrets.token_hex(32)
    _on(monkeypatch, secret)
    host = _host()
    experiment = _running(client, developer, host)
    through, around = _visitor(), _visitor()
    _ask(client, key, host, through, [(SECRET_HEADER, secret), (COUNTRY, "FR")])
    _ask(client, key, host, around, [(COUNTRY, "DE")])
    assert _recorded(db_session, experiment["id"], through) == {"web_country": "FR"}
    assert _recorded(db_session, experiment["id"], around) == {}
    rows = _country_rows(client, developer, experiment["id"])
    assert rows.get("FR") == 1, rows
    assert "DE" not in rows, rows


# --- the secret -----------------------------------------------------------------------


def _secret_headers(secret: str, shape: str) -> List[Tuple[Any, Any]]:
    other = secrets.token_hex(32)
    return {
        "a-wrong-secret": [(SECRET_HEADER, other)],
        "no-secret": [],
        "two-good-then-wrong": [(SECRET_HEADER, secret), (SECRET_HEADER, other)],
        "two-wrong-then-good": [(SECRET_HEADER, other), (SECRET_HEADER, secret)],
        "two-good": [(SECRET_HEADER, secret), (SECRET_HEADER, secret)],
        "32-bytes-not-ascii": [(SECRET_HEADER.encode("ascii"), b"\xff" * 32)],
        "the-secret-with-a-space-after": [(SECRET_HEADER, secret + " x")],
    }[shape]


@pytest.mark.parametrize(
    "shape",
    [
        "a-wrong-secret",
        "no-secret",
        "two-good-then-wrong",
        "two-wrong-then-good",
        "two-good",
        "32-bytes-not-ascii",
        "the-secret-with-a-space-after",
    ],
)
def test_without_exactly_one_matching_secret_no_country_is_recorded(
    shape, client, db_session, developer, key, monkeypatch
):
    secret = secrets.token_hex(32)
    _on(monkeypatch, secret)
    host = _host()
    experiment = _running(client, developer, host)
    visitor = _visitor()
    sent = _secret_headers(secret, shape) + [(COUNTRY, "FR")]
    (answer,) = _ask(client, key, host, visitor, sent)["experiments"]
    assert answer["assigned"] is True
    assert "web_country" not in _recorded(db_session, experiment["id"], visitor)


# --- the country header ------------------------------------------------------------------


@pytest.mark.parametrize(
    "values",
    [["fr"], ["FRA"], ["XX"], ["T1"], [""], ["F"], ["FR", "FR"], ["FR", "DE"]],
    ids=["fr", "FRA", "XX", "T1", "empty", "F", "FR-twice", "FR-and-DE"],
)
def test_only_one_country_of_two_capital_letters_is_recorded(
    values, client, db_session, developer, key, monkeypatch
):
    secret = secrets.token_hex(32)
    _on(monkeypatch, secret)
    host = _host()
    experiment = _running(client, developer, host)
    visitor = _visitor()
    sent = [(SECRET_HEADER, secret)] + [(COUNTRY, v) for v in values]
    _ask(client, key, host, visitor, sent)
    assert "web_country" not in _recorded(db_session, experiment["id"], visitor)


def test_the_cloudfront_header_is_read_when_it_is_the_one_named(
    client, db_session, developer, key, monkeypatch
):
    secret = secrets.token_hex(32)
    _on(monkeypatch, secret, header="cloudfront-viewer-country")
    host = _host()
    experiment = _running(client, developer, host)
    named, other = _visitor(), _visitor()
    _ask(
        client,
        key,
        host,
        named,
        [(SECRET_HEADER, secret), ("CloudFront-Viewer-Country", "JP")],
    )
    _ask(client, key, host, other, [(SECRET_HEADER, secret), (COUNTRY, "JP")])
    assert _recorded(db_session, experiment["id"], named) == {"web_country": "JP"}
    assert _recorded(db_session, experiment["id"], other) == {}


# --- off ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "header, secret_setting, sent_secret",
    [
        (None, None, "token"),
        (None, None, ""),
        ("", "", ""),
        (COUNTRY, "", ""),
        (COUNTRY, None, ""),
    ],
    ids=[
        "both-unset",
        "both-unset-empty-header",
        "both-empty-empty-header",
        "secret-empty-empty-header",
        "secret-unset-empty-header",
    ],
)
def test_off_or_without_a_secret_setting_nothing_is_recorded(
    header,
    secret_setting,
    sent_secret,
    client,
    db_session,
    developer,
    key,
    monkeypatch,
    caplog,
):
    """Nothing is recorded and nothing about it is logged, with the secret
    header sent and without it."""
    _on(monkeypatch, secret_setting, header=header)
    host = _host()
    experiment = _running(client, developer, host)
    caplog.set_level(logging.DEBUG)
    visitor, without = _visitor(), _visitor()
    sent_value = secrets.token_hex(32) if sent_secret == "token" else sent_secret
    _ask(client, key, host, visitor, [(SECRET_HEADER, sent_value), (COUNTRY, "FR")])
    _ask(client, key, host, without, [(COUNTRY, "FR")])
    assert "web_country" not in _recorded(db_session, experiment["id"], visitor)
    assert "web_country" not in _recorded(db_session, experiment["id"], without)
    assert [r for r in caplog.records if r.name == visitor_country.__name__] == []


# --- what the page sends --------------------------------------------------------------------


@pytest.mark.parametrize(
    "state, expected",
    [
        ("off", {}),
        ("on-without-the-secret", {}),
        ("on-with-the-secret", {"web_country": "DE"}),
    ],
)
def test_a_country_the_page_sends_is_dropped(
    state, expected, client, db_session, developer, key, monkeypatch
):
    secret = secrets.token_hex(32)
    if state != "off":
        _on(monkeypatch, secret)
    host = _host()
    experiment = _running(client, developer, host)
    visitor = _visitor()
    sent = [(COUNTRY, "DE")]
    if state == "on-with-the-secret":
        sent.append((SECRET_HEADER, secret))
    _ask(client, key, host, visitor, sent, context={"web_country": "FR"})
    assert _recorded(db_session, experiment["id"], visitor) == expected


# --- the secret is never written out ---------------------------------------------------------


def _every_text(record: logging.LogRecord) -> List[str]:
    texts = [record.getMessage(), repr(record.args)]
    texts.extend(f"{name}={value!r}" for name, value in vars(record).items())
    return texts


def test_the_secret_is_in_no_log_record_and_no_output(
    client, db_session, developer, key, monkeypatch, caplog, capfd
):
    secret = secrets.token_hex(32)
    _on(monkeypatch, secret)
    host = _host()
    _running(client, developer, host)
    caplog.set_level(logging.DEBUG)
    requests = [
        [(SECRET_HEADER, secret), (COUNTRY, "FR")],
        [(SECRET_HEADER, secret[:-1] + "0"), (COUNTRY, "FR")],
        [(SECRET_HEADER, secret), (SECRET_HEADER, secret[::-1])],
        [(COUNTRY, "FR")],
        [(SECRET_HEADER, secret)],
        [(SECRET_HEADER, secret), (COUNTRY, "fr")],
        [(SECRET_HEADER.encode("ascii"), b"\xff" * 32), (COUNTRY, "FR")],
    ]
    for sent in requests:
        _ask(client, key, host, _visitor(), sent)
    printed = capfd.readouterr()
    assert caplog.records, "the log records were not seen"
    for record in caplog.records:
        for text_ in _every_text(record):
            assert secret not in text_, record.name
            assert secret[::-1] not in text_, record.name
    assert secret not in printed.out + printed.err


# --- no outbound call -----------------------------------------------------------------------


def test_the_route_makes_no_outbound_call(
    client, db_session, developer, key, monkeypatch
):
    """Recorded around the page requests only: the experiment is made and
    started first. The database driver connects in C, so it is never seen;
    any socket connect or name lookup from Python is."""
    secret = secrets.token_hex(32)
    _on(monkeypatch, secret)
    host = _host()
    experiment = _running(client, developer, host)
    seen: List[Tuple[str, Any]] = []
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex
    real_getaddrinfo = socket.getaddrinfo

    def connect(self, address):
        seen.append(("connect", address))
        return real_connect(self, address)

    def connect_ex(self, address):
        seen.append(("connect_ex", address))
        return real_connect_ex(self, address)

    def getaddrinfo(*args, **kwargs):
        seen.append(("getaddrinfo", args[:2]))
        return real_getaddrinfo(*args, **kwargs)

    visitors = [_visitor(), _visitor(), _visitor()]
    with monkeypatch.context() as patched:
        patched.setattr(socket.socket, "connect", connect)
        patched.setattr(socket.socket, "connect_ex", connect_ex)
        patched.setattr(socket, "getaddrinfo", getaddrinfo)
        _ask(client, key, host, visitors[0], [(SECRET_HEADER, secret), (COUNTRY, "FR")])
        _ask(client, key, host, visitors[1], [(COUNTRY, "FR")])
        _ask(client, key, host, visitors[2], [(SECRET_HEADER, secret)])
    assert seen == []
    assert _recorded(db_session, experiment["id"], visitors[0]) == {"web_country": "FR"}


# --- the once-per-process lines ---------------------------------------------------------------


def _lines(caplog, text_: str) -> List[logging.LogRecord]:
    return [
        r
        for r in caplog.records
        if r.name == visitor_country.__name__ and r.getMessage() == text_
    ]


def test_each_once_per_process_line_is_logged_once_with_no_header_value(
    client, db_session, developer, key, monkeypatch, caplog
):
    secret = secrets.token_hex(32)
    _on(monkeypatch, secret)
    host = _host()
    _running(client, developer, host)
    caplog.set_level(logging.DEBUG)
    wrong = secrets.token_hex(32)
    for _ in range(2):
        _ask(client, key, host, _visitor(), [(SECRET_HEADER, wrong), (COUNTRY, "FR")])
    for _ in range(2):
        _ask(client, key, host, _visitor(), [(SECRET_HEADER, secret)])
    no_secret = _lines(caplog, visitor_country.NO_SECRET_LINE)
    no_country = _lines(caplog, visitor_country.no_country_line(COUNTRY))
    assert len(no_secret) == 1, [r.getMessage() for r in caplog.records]
    assert len(no_country) == 1, [r.getMessage() for r in caplog.records]
    for record in no_secret + no_country:
        assert record.levelno == logging.WARNING
        message = record.getMessage()
        for value in (secret, wrong, "FR"):
            assert value not in message, message


# --- an audience on the country ---------------------------------------------------------------


def test_an_audience_on_web_country_uses_the_cdns_country(
    client, db_session, developer, key, monkeypatch
):
    secret = secrets.token_hex(32)
    _on(monkeypatch, secret)
    host = _host()
    experiment = _running(client, developer, host, targeting=_country_rule("FR"))
    (through,) = _ask(
        client, key, host, _visitor(), [(SECRET_HEADER, secret), (COUNTRY, "FR")]
    )["experiments"]
    (around,) = _ask(client, key, host, _visitor(), [(COUNTRY, "FR")])["experiments"]
    (sent,) = _ask(
        client, key, host, _visitor(), [(COUNTRY, "FR")], context={"web_country": "FR"}
    )["experiments"]
    assert (through["assigned"], through["reason"]) == (True, "assigned")
    assert (around["assigned"], around["reason"]) == (False, "targeting")
    assert (sent["assigned"], sent["reason"]) == (False, "targeting")
    assert experiment["key"]
