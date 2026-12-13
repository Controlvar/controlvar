"""The relay's settings: defaults, and a one-sentence refusal for each value it
cannot use, printed by ``python -m controlvar_relay`` with exit status 2.

Every test passes the settings it means as a dict; none reads the process
environment.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from controlvar_relay import settings as s
from controlvar_relay.__main__ import main
from controlvar_relay.settings import Settings, SettingsError

pytestmark = [pytest.mark.unit]

URL = "https://controlvar.example.com"
#: The relay's own key: required, so every relay below has one.
SERVER_KEY = "relay-own-key-0001"
KEY = {"CONTROLVAR_SERVER_KEY": SERVER_KEY}


def build(**environ: str) -> Settings:
    return Settings.from_environ({**KEY, **environ})


def test_the_defaults():
    settings = build(CONTROLVAR_API_URL=URL)
    assert settings == Settings(
        api_url=URL,
        server_host="controlvar.example.com",
        listen_host="127.0.0.1",
        listen_port=8081,
        timeout_seconds=10.0,
        cors_origins=(),
        server_key=SERVER_KEY,
        refresh_interval_seconds=30.0,
        max_stale_seconds=None,
        data_dir=None,
    )


def test_the_relays_key_is_never_in_the_settings_repr():
    settings = build(CONTROLVAR_API_URL=URL)
    assert settings.server_key == SERVER_KEY
    assert SERVER_KEY not in repr(settings)
    assert SERVER_KEY not in str(settings)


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
        ({"CONTROLVAR_API_URL": URL}, s.SERVER_KEY_REQUIRED),
        (
            {"CONTROLVAR_API_URL": URL, "CONTROLVAR_SERVER_KEY": ""},
            s.SERVER_KEY_REQUIRED,
        ),
        (
            {"CONTROLVAR_API_URL": URL, "CONTROLVAR_SERVER_KEY": "  "},
            s.SERVER_KEY_REQUIRED,
        ),
        (
            {"CONTROLVAR_API_URL": URL, "CONTROLVAR_SERVER_KEY": "two words"},
            s.SERVER_KEY_INVALID,
        ),
        (
            {"CONTROLVAR_API_URL": URL, "CONTROLVAR_SERVER_KEY": "clé"},
            s.SERVER_KEY_INVALID,
        ),
        (
            {"CONTROLVAR_API_URL": URL, "CONTROLVAR_SERVER_KEY": "a\tb"},
            s.SERVER_KEY_INVALID,
        ),
        (
            {
                **KEY,
                "CONTROLVAR_API_URL": URL,
                s.HOST_SETTING: "https://controlvar.example.com",
            },
            s.SERVER_HOST_INVALID,
        ),
        (
            {
                **KEY,
                "CONTROLVAR_API_URL": URL,
                s.HOST_SETTING: "controlvar.example.com/api",
            },
            s.SERVER_HOST_INVALID,
        ),
        (
            {
                **KEY,
                "CONTROLVAR_API_URL": URL,
                s.HOST_SETTING: "user@controlvar.example.com",
            },
            s.SERVER_HOST_INVALID,
        ),
        (
            {
                **KEY,
                "CONTROLVAR_API_URL": URL,
                s.HOST_SETTING: "controlvar example.com",
            },
            s.SERVER_HOST_INVALID,
        ),
        (
            {
                **KEY,
                "CONTROLVAR_API_URL": URL,
                s.HOST_SETTING: "controlvar.example.com:0",
            },
            s.SERVER_HOST_INVALID,
        ),
        (
            {
                **KEY,
                "CONTROLVAR_API_URL": URL,
                s.HOST_SETTING: "controlvar.example.com:70000",
            },
            s.SERVER_HOST_INVALID,
        ),
        (
            {
                **KEY,
                "CONTROLVAR_API_URL": URL,
                s.HOST_SETTING: "controlvar.example.com:https",
            },
            s.SERVER_HOST_INVALID,
        ),
        (
            {**KEY, "CONTROLVAR_API_URL": URL, s.HOST_SETTING: "*.example.com"},
            s.SERVER_HOST_INVALID,
        ),
        ({**KEY, "CONTROLVAR_API_URL": URL, "RELAY_LISTEN": "8081"}, s.LISTEN_INVALID),
        (
            {**KEY, "CONTROLVAR_API_URL": URL, "RELAY_LISTEN": "localhost"},
            s.LISTEN_INVALID,
        ),
        ({**KEY, "CONTROLVAR_API_URL": URL, "RELAY_LISTEN": ":8081"}, s.LISTEN_INVALID),
        (
            {**KEY, "CONTROLVAR_API_URL": URL, "RELAY_LISTEN": "0.0.0.0:0"},
            s.LISTEN_INVALID,
        ),
        (
            {**KEY, "CONTROLVAR_API_URL": URL, "RELAY_LISTEN": "http://0.0.0.0:8081"},
            s.LISTEN_INVALID,
        ),
        (
            {**KEY, "CONTROLVAR_API_URL": URL, "RELAY_TIMEOUT_SECONDS": "0"},
            s.TIMEOUT_INVALID,
        ),
        (
            {**KEY, "CONTROLVAR_API_URL": URL, "RELAY_TIMEOUT_SECONDS": "-1"},
            s.TIMEOUT_INVALID,
        ),
        (
            {**KEY, "CONTROLVAR_API_URL": URL, "RELAY_TIMEOUT_SECONDS": "ten"},
            s.TIMEOUT_INVALID,
        ),
        (
            {**KEY, "CONTROLVAR_API_URL": URL, "RELAY_TIMEOUT_SECONDS": "nan"},
            s.TIMEOUT_INVALID,
        ),
        (
            {**KEY, "CONTROLVAR_API_URL": URL, "RELAY_TIMEOUT_SECONDS": "inf"},
            s.TIMEOUT_INVALID,
        ),
        (
            {**KEY, "CONTROLVAR_API_URL": URL, "RELAY_REFRESH_INTERVAL_SECONDS": "4.9"},
            s.REFRESH_INVALID,
        ),
        (
            {**KEY, "CONTROLVAR_API_URL": URL, "RELAY_REFRESH_INTERVAL_SECONDS": "0"},
            s.REFRESH_INVALID,
        ),
        (
            {**KEY, "CONTROLVAR_API_URL": URL, "RELAY_REFRESH_INTERVAL_SECONDS": "inf"},
            s.REFRESH_INVALID,
        ),
        (
            {**KEY, "CONTROLVAR_API_URL": URL, "RELAY_REFRESH_INTERVAL_SECONDS": "nan"},
            s.REFRESH_INVALID,
        ),
        (
            {
                **KEY,
                "CONTROLVAR_API_URL": URL,
                "RELAY_REFRESH_INTERVAL_SECONDS": "often",
            },
            s.REFRESH_INVALID,
        ),
        (
            {**KEY, "CONTROLVAR_API_URL": URL, "RELAY_MAX_STALE_SECONDS": "29"},
            s.MAX_STALE_INVALID,
        ),
        (
            {
                **KEY,
                "CONTROLVAR_API_URL": URL,
                "RELAY_REFRESH_INTERVAL_SECONDS": "60",
                "RELAY_MAX_STALE_SECONDS": "59.9",
            },
            s.MAX_STALE_INVALID,
        ),
        (
            {**KEY, "CONTROLVAR_API_URL": URL, "RELAY_MAX_STALE_SECONDS": "inf"},
            s.MAX_STALE_INVALID,
        ),
        (
            {**KEY, "CONTROLVAR_API_URL": URL, "RELAY_MAX_STALE_SECONDS": "a day"},
            s.MAX_STALE_INVALID,
        ),
        (
            {**KEY, "CONTROLVAR_API_URL": URL, "RELAY_DATA_DIR": "/nonexistent/relay"},
            s.DATA_DIR_INVALID,
        ),
        ({**KEY, "CONTROLVAR_API_URL": URL, "CORS_ORIGINS": "*"}, s.CORS_STAR),
        (
            {
                **KEY,
                "CONTROLVAR_API_URL": URL,
                "CORS_ORIGINS": "https://app.example.com, *",
            },
            s.CORS_STAR,
        ),
        (
            {**KEY, "CONTROLVAR_API_URL": URL, "CORS_ORIGINS": "https://*.example.com"},
            s.CORS_STAR,
        ),
        (
            {
                **KEY,
                "CONTROLVAR_API_URL": URL,
                "CORS_ORIGINS": "https://app.example.com/",
            },
            s.CORS_INVALID,
        ),
        (
            {
                **KEY,
                "CONTROLVAR_API_URL": URL,
                "CORS_ORIGINS": "https://app.example.com/shop",
            },
            s.CORS_INVALID,
        ),
        (
            {**KEY, "CONTROLVAR_API_URL": URL, "CORS_ORIGINS": "app.example.com"},
            s.CORS_INVALID,
        ),
        ({**KEY, "CONTROLVAR_API_URL": URL, "CORS_ORIGINS": "null"}, s.CORS_INVALID),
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


def test_a_refused_key_is_never_printed(capsys):
    environ = {"CONTROLVAR_API_URL": URL, "CONTROLVAR_SERVER_KEY": "secret part"}
    assert main(environ) == 2
    assert "secret" not in capsys.readouterr().err


def data_dir_refusal(path: Path) -> str:
    with pytest.raises(SettingsError) as refused:
        build(CONTROLVAR_API_URL=URL, RELAY_DATA_DIR=str(path))
    return str(refused.value)


def test_the_data_directory_must_be_a_directory_only_the_relay_can_write(tmp_path):
    kept = tmp_path / "kept"
    kept.mkdir(mode=0o700)
    os.chmod(kept, 0o700)
    assert build(CONTROLVAR_API_URL=URL, RELAY_DATA_DIR=str(kept)).data_dir == str(kept)
    os.chmod(kept, 0o750)
    assert build(CONTROLVAR_API_URL=URL, RELAY_DATA_DIR=str(kept)).data_dir == str(kept)

    for mode in (0o770, 0o702, 0o777):
        os.chmod(kept, mode)
        assert data_dir_refusal(kept) == s.DATA_DIR_INVALID, oct(mode)
    os.chmod(kept, 0o500)
    assert data_dir_refusal(kept) == s.DATA_DIR_INVALID
    os.chmod(kept, 0o700)

    a_file = tmp_path / "a-file"
    a_file.write_text("x", encoding="utf-8")
    assert data_dir_refusal(a_file) == s.DATA_DIR_INVALID
    assert data_dir_refusal(tmp_path / "missing") == s.DATA_DIR_INVALID


def test_the_data_directory_must_be_the_relays_own_and_not_a_link(
    tmp_path, monkeypatch
):
    kept = tmp_path / "kept"
    kept.mkdir(mode=0o700)
    os.chmod(kept, 0o700)
    link = tmp_path / "link"
    link.symlink_to(kept, target_is_directory=True)
    assert build(CONTROLVAR_API_URL=URL, RELAY_DATA_DIR=str(kept)).data_dir == str(kept)
    for written in (f"{kept}/", f"{kept}/."):
        assert build(CONTROLVAR_API_URL=URL, RELAY_DATA_DIR=written).data_dir == str(
            kept
        )
    # A trailing slash or "/." would make lstat follow the link.
    for written in (str(link), f"{link}/", f"{link}/."):
        assert data_dir_refusal(written) == s.DATA_DIR_INVALID, written

    owner = os.geteuid()
    monkeypatch.setattr(s.os, "geteuid", lambda: owner + 1)
    assert data_dir_refusal(kept) == s.DATA_DIR_INVALID


@pytest.mark.regression
def test_a_link_then_dot_dot_is_checked_where_the_relay_will_write(tmp_path):
    """`a/link/../d` is `a/d` to the relay (it keeps the normalised path), but
    `b/d` to the file system when `a/link` points at `b/c`. Every check reads
    `a/d`: one that read the path as written would accept `a/d` when only
    `b/d` can be written, and refuse a good `a/d` when `b/d` is missing."""
    (tmp_path / "a").mkdir()
    (tmp_path / "b" / "c").mkdir(parents=True)
    (tmp_path / "a" / "link").symlink_to(tmp_path / "b" / "c", target_is_directory=True)
    used = tmp_path / "a" / "d"
    used.mkdir(mode=0o700)
    os.chmod(used, 0o700)
    written = f"{tmp_path}/a/link/../d"
    assert os.path.normpath(written) == str(used)

    # b/d is missing: a/d, the directory the relay uses, is fine.
    assert build(CONTROLVAR_API_URL=URL, RELAY_DATA_DIR=written).data_dir == str(used)

    # b/d can be written and a/d cannot: refused.
    (tmp_path / "b" / "d").mkdir(mode=0o700)
    os.chmod(used, 0o500)
    try:
        assert data_dir_refusal(Path(written)) == s.DATA_DIR_INVALID
    finally:
        os.chmod(used, 0o700)


@pytest.mark.parametrize(
    "name",
    [
        "API_URL_REQUIRED",
        "API_URL_INVALID",
        "SERVER_KEY_REQUIRED",
        "SERVER_KEY_INVALID",
        "SERVER_HOST_INVALID",
        "LISTEN_INVALID",
        "TIMEOUT_INVALID",
        "REFRESH_INVALID",
        "MAX_STALE_INVALID",
        "DATA_DIR_INVALID",
        "CORS_STAR",
        "CORS_INVALID",
    ],
)
def test_each_refusal_is_one_sentence_naming_its_setting(name):
    sentence = getattr(s, name)
    assert sentence.endswith(".") and "\n" not in sentence
    assert sentence.split(" ", 1)[0] in {
        "CONTROLVAR_API_URL",
        "CONTROLVAR_SERVER_KEY",
        s.HOST_SETTING,
        "RELAY_LISTEN",
        "RELAY_TIMEOUT_SECONDS",
        "RELAY_REFRESH_INTERVAL_SECONDS",
        "RELAY_MAX_STALE_SECONDS",
        "RELAY_DATA_DIR",
        "CORS_ORIGINS",
    }


def test_the_other_settings(tmp_path):
    kept = tmp_path / "kept"
    kept.mkdir(mode=0o700)
    settings = build(
        CONTROLVAR_API_URL=URL,
        RELAY_LISTEN="0.0.0.0:9000",
        RELAY_TIMEOUT_SECONDS="2.5",
        RELAY_REFRESH_INTERVAL_SECONDS="5",
        RELAY_MAX_STALE_SECONDS="5",
        RELAY_DATA_DIR=str(kept),
        CORS_ORIGINS=" https://App.example.com , http://localhost:3100,",
    )
    assert (settings.listen_host, settings.listen_port) == ("0.0.0.0", 9000)
    assert settings.timeout_seconds == 2.5
    assert settings.refresh_interval_seconds == 5.0
    assert settings.max_stale_seconds == 5.0
    assert settings.data_dir == str(kept)
    assert settings.cors_origins == ("https://app.example.com", "http://localhost:3100")
    assert build(CONTROLVAR_API_URL=URL, RELAY_LISTEN="[::]:8081").listen_host == "::"


def test_an_empty_optional_setting_is_its_default():
    settings = build(
        CONTROLVAR_API_URL=URL,
        RELAY_LISTEN="",
        RELAY_TIMEOUT_SECONDS="",
        RELAY_REFRESH_INTERVAL_SECONDS="",
        RELAY_MAX_STALE_SECONDS="",
        RELAY_DATA_DIR="",
        CORS_ORIGINS="",
        **{s.HOST_SETTING: ""},
    )
    assert settings == build(CONTROLVAR_API_URL=URL)


def test_settings_come_from_the_mapping_given_never_the_process(monkeypatch):
    monkeypatch.setenv("CONTROLVAR_API_URL", URL)
    monkeypatch.setenv("CONTROLVAR_SERVER_KEY", SERVER_KEY)
    monkeypatch.setenv(s.HOST_SETTING, "elsewhere.example.com")
    with pytest.raises(SettingsError) as refused:
        Settings.from_environ({})
    assert str(refused.value) == s.API_URL_REQUIRED


def test_python_m_reads_the_process_environment(monkeypatch, capsys):
    monkeypatch.setenv("CONTROLVAR_API_URL", URL)
    monkeypatch.setenv("CONTROLVAR_SERVER_KEY", SERVER_KEY)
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
    assert s.HOST_SETTING in s.POLL_HOST_REFUSED
