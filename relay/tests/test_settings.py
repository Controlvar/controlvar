"""The relay's settings: defaults, and a one-sentence refusal for each value it
cannot use, printed by ``python -m controlvar_relay`` with exit status 2.

Every test passes the settings it means as a dict; none reads the process
environment.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from controlvar_relay import settings as s
from controlvar_relay.__main__ import main
from controlvar_relay.settings import Settings, SettingsError

pytestmark = [pytest.mark.unit]

URL = "https://controlvar.example.com"


def build(**environ: str) -> Settings:
    return Settings.from_environ(environ)


def test_the_defaults():
    settings = build(CONTROLVAR_API_URL=URL)
    assert settings == Settings(
        api_url=URL,
        server_host="controlvar.example.com",
        listen_host="127.0.0.1",
        listen_port=8081,
        timeout_seconds=10.0,
        cors_origins=(),
    )


@pytest.mark.parametrize(
    "url, api_url, host",
    [
        ("http://api:8000", "http://api:8000", "api:8000"),
        ("https://controlvar.example.com/", URL, "controlvar.example.com"),
        (
            "HTTPS://Controlvar.example.com:8443",
            "https://Controlvar.example.com:8443",
            "Controlvar.example.com:8443",
        ),
        ("http://127.0.0.1:58791", "http://127.0.0.1:58791", "127.0.0.1:58791"),
        ("http://[::1]:8000", "http://[::1]:8000", "[::1]:8000"),
    ],
)
def test_the_server_url_and_the_host_it_gives(url, api_url, host):
    settings = build(CONTROLVAR_API_URL=url)
    assert (settings.api_url, settings.server_host) == (api_url, host)


@pytest.mark.parametrize(
    "value",
    ["controlvar.example.com", "localhost:58791", "api", "[::1]:8000", "a-b.c:1"],
)
def test_the_host_setting_replaces_the_host(value):
    settings = build(CONTROLVAR_API_URL="http://api:8000", **{s.HOST_SETTING: value})
    assert settings.server_host == value
    assert settings.api_url == "http://api:8000"


@pytest.mark.parametrize(
    "environ, expected",
    [
        ({}, s.API_URL_REQUIRED),
        ({"CONTROLVAR_API_URL": ""}, s.API_URL_REQUIRED),
        ({"CONTROLVAR_API_URL": "   "}, s.API_URL_REQUIRED),
        ({"CONTROLVAR_API_URL": "controlvar.example.com"}, s.API_URL_INVALID),
        ({"CONTROLVAR_API_URL": "ftp://controlvar.example.com"}, s.API_URL_INVALID),
        (
            {"CONTROLVAR_API_URL": "https://user@controlvar.example.com"},
            s.API_URL_INVALID,
        ),
        (
            {"CONTROLVAR_API_URL": "https://u:p@controlvar.example.com"},
            s.API_URL_INVALID,
        ),
        (
            {"CONTROLVAR_API_URL": "https://controlvar.example.com/api"},
            s.API_URL_INVALID,
        ),
        (
            {"CONTROLVAR_API_URL": "https://controlvar.example.com?x=1"},
            s.API_URL_INVALID,
        ),
        ({"CONTROLVAR_API_URL": "https://controlvar.example.com/?"}, s.API_URL_INVALID),
        (
            {"CONTROLVAR_API_URL": "https://controlvar.example.com#top"},
            s.API_URL_INVALID,
        ),
        (
            {"CONTROLVAR_API_URL": "https://controlvar.example.com:99999"},
            s.API_URL_INVALID,
        ),
        ({"CONTROLVAR_API_URL": "https://controlvar.example.com:0"}, s.API_URL_INVALID),
        ({"CONTROLVAR_API_URL": "https://contr ol.example.com"}, s.API_URL_INVALID),
        ({"CONTROLVAR_API_URL": "https://"}, s.API_URL_INVALID),
        (
            {
                "CONTROLVAR_API_URL": URL,
                s.HOST_SETTING: "https://controlvar.example.com",
            },
            s.SERVER_HOST_INVALID,
        ),
        (
            {"CONTROLVAR_API_URL": URL, s.HOST_SETTING: "controlvar.example.com/api"},
            s.SERVER_HOST_INVALID,
        ),
        (
            {"CONTROLVAR_API_URL": URL, s.HOST_SETTING: "user@controlvar.example.com"},
            s.SERVER_HOST_INVALID,
        ),
        (
            {"CONTROLVAR_API_URL": URL, s.HOST_SETTING: "controlvar example.com"},
            s.SERVER_HOST_INVALID,
        ),
        (
            {"CONTROLVAR_API_URL": URL, s.HOST_SETTING: "controlvar.example.com:0"},
            s.SERVER_HOST_INVALID,
        ),
        (
            {"CONTROLVAR_API_URL": URL, s.HOST_SETTING: "controlvar.example.com:70000"},
            s.SERVER_HOST_INVALID,
        ),
        (
            {"CONTROLVAR_API_URL": URL, s.HOST_SETTING: "controlvar.example.com:https"},
            s.SERVER_HOST_INVALID,
        ),
        (
            {"CONTROLVAR_API_URL": URL, s.HOST_SETTING: "*.example.com"},
            s.SERVER_HOST_INVALID,
        ),
        ({"CONTROLVAR_API_URL": URL, "RELAY_LISTEN": "8081"}, s.LISTEN_INVALID),
        ({"CONTROLVAR_API_URL": URL, "RELAY_LISTEN": "localhost"}, s.LISTEN_INVALID),
        ({"CONTROLVAR_API_URL": URL, "RELAY_LISTEN": ":8081"}, s.LISTEN_INVALID),
        ({"CONTROLVAR_API_URL": URL, "RELAY_LISTEN": "0.0.0.0:0"}, s.LISTEN_INVALID),
        (
            {"CONTROLVAR_API_URL": URL, "RELAY_LISTEN": "http://0.0.0.0:8081"},
            s.LISTEN_INVALID,
        ),
        ({"CONTROLVAR_API_URL": URL, "RELAY_TIMEOUT_SECONDS": "0"}, s.TIMEOUT_INVALID),
        ({"CONTROLVAR_API_URL": URL, "RELAY_TIMEOUT_SECONDS": "-1"}, s.TIMEOUT_INVALID),
        (
            {"CONTROLVAR_API_URL": URL, "RELAY_TIMEOUT_SECONDS": "ten"},
            s.TIMEOUT_INVALID,
        ),
        (
            {"CONTROLVAR_API_URL": URL, "RELAY_TIMEOUT_SECONDS": "nan"},
            s.TIMEOUT_INVALID,
        ),
        (
            {"CONTROLVAR_API_URL": URL, "RELAY_TIMEOUT_SECONDS": "inf"},
            s.TIMEOUT_INVALID,
        ),
        ({"CONTROLVAR_API_URL": URL, "CORS_ORIGINS": "*"}, s.CORS_STAR),
        (
            {"CONTROLVAR_API_URL": URL, "CORS_ORIGINS": "https://app.example.com, *"},
            s.CORS_STAR,
        ),
        (
            {"CONTROLVAR_API_URL": URL, "CORS_ORIGINS": "https://*.example.com"},
            s.CORS_STAR,
        ),
        (
            {"CONTROLVAR_API_URL": URL, "CORS_ORIGINS": "https://app.example.com/"},
            s.CORS_INVALID,
        ),
        (
            {"CONTROLVAR_API_URL": URL, "CORS_ORIGINS": "https://app.example.com/shop"},
            s.CORS_INVALID,
        ),
        (
            {"CONTROLVAR_API_URL": URL, "CORS_ORIGINS": "app.example.com"},
            s.CORS_INVALID,
        ),
        ({"CONTROLVAR_API_URL": URL, "CORS_ORIGINS": "null"}, s.CORS_INVALID),
    ],
)
def test_a_value_the_relay_cannot_use_is_refused_with_its_sentence(
    environ, expected, capsys
):
    with pytest.raises(SettingsError) as refused:
        Settings.from_environ(environ)
    assert str(refused.value) == expected

    assert main(environ) == 2
    captured = capsys.readouterr()
    assert captured.err == expected + "\n"
    assert captured.out == ""
    assert "Traceback" not in captured.err


@pytest.mark.parametrize(
    "name",
    [
        "API_URL_REQUIRED",
        "API_URL_INVALID",
        "SERVER_HOST_INVALID",
        "LISTEN_INVALID",
        "TIMEOUT_INVALID",
        "CORS_STAR",
        "CORS_INVALID",
    ],
)
def test_each_refusal_is_one_sentence_naming_its_setting(name):
    sentence = getattr(s, name)
    assert sentence.endswith(".") and "\n" not in sentence
    assert sentence.split(" ", 1)[0] in {
        "CONTROLVAR_API_URL",
        s.HOST_SETTING,
        "RELAY_LISTEN",
        "RELAY_TIMEOUT_SECONDS",
        "CORS_ORIGINS",
    }


def test_the_other_settings(monkeypatch):
    settings = build(
        CONTROLVAR_API_URL=URL,
        RELAY_LISTEN="0.0.0.0:9000",
        RELAY_TIMEOUT_SECONDS="2.5",
        CORS_ORIGINS=" https://App.example.com , http://localhost:3100,",
    )
    assert (settings.listen_host, settings.listen_port) == ("0.0.0.0", 9000)
    assert settings.timeout_seconds == 2.5
    assert settings.cors_origins == ("https://app.example.com", "http://localhost:3100")
    assert build(CONTROLVAR_API_URL=URL, RELAY_LISTEN="[::]:8081").listen_host == "::"


def test_an_empty_optional_setting_is_its_default():
    settings = build(
        CONTROLVAR_API_URL=URL,
        RELAY_LISTEN="",
        RELAY_TIMEOUT_SECONDS="",
        CORS_ORIGINS="",
        **{s.HOST_SETTING: ""},
    )
    assert settings == build(CONTROLVAR_API_URL=URL)


def test_settings_come_from_the_mapping_given_never_the_process(monkeypatch):
    monkeypatch.setenv("CONTROLVAR_API_URL", URL)
    monkeypatch.setenv(s.HOST_SETTING, "elsewhere.example.com")
    with pytest.raises(SettingsError) as refused:
        Settings.from_environ({})
    assert str(refused.value) == s.API_URL_REQUIRED


def test_python_m_reads_the_process_environment(monkeypatch, capsys):
    monkeypatch.setenv("CONTROLVAR_API_URL", URL)
    monkeypatch.setenv("CORS_ORIGINS", "*")
    assert main() == 2
    assert capsys.readouterr().err == s.CORS_STAR + "\n"


def test_the_host_setting_is_named_in_one_place():
    package = Path(s.__file__).parent
    mentions = {
        path.name: path.read_text(encoding="utf-8").count(s.HOST_SETTING)
        for path in sorted(package.glob("*.py"))
    }
    assert {name: n for name, n in mentions.items() if n} == {"settings.py": 1}
    assert s.SERVER_HOST_INVALID.startswith(s.HOST_SETTING + " ")
