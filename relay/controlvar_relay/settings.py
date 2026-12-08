"""The flag relay's settings, read once when it starts.

Each setting is an environment variable. A value the relay cannot use stops it
before it listens: one sentence on standard error and exit status 2
(``__main__``), never a traceback. :meth:`Settings.from_environ` takes the
mapping to read, so a test builds its settings from a dict and never from the
process environment.

==================================  ======================  ======================
Setting                             Default                 Refused
==================================  ======================  ======================
``CONTROLVAR_API_URL``              none: required          anything but
                                                            ``http(s)://host[:port]``
``CONTROLVAR_SERVER_KEY``           none: required          anything but printable
                                                            ASCII with no space
:data:`HOST_SETTING`                the URL's               a scheme, path, user or
                                    ``host[:port]``         space
``RELAY_LISTEN``                    ``127.0.0.1:8081``      not ``host:port``
``RELAY_TIMEOUT_SECONDS``           ``10``                  0 or less
``RELAY_REFRESH_INTERVAL_SECONDS``  ``30``                  below 5, or not finite
``RELAY_MAX_STALE_SECONDS``         none: no limit          below the refresh
                                                            interval
``RELAY_DATA_DIR``                  none: nothing kept      not an existing
                                                            directory the relay can
                                                            write, or one group or
                                                            others can write
``CORS_ORIGINS``                    empty: no CORS headers  ``*``, or an entry that
                                                            is not an origin
==================================  ======================  ======================

An empty value is the same as an unset one, except for the two required ones.
The relay's own key never appears in the settings' ``repr``.
"""

from __future__ import annotations

import math
import os
import re
import stat
from dataclasses import dataclass, field
from typing import Mapping, Optional, Tuple
from urllib.parse import urlsplit

#: The name of the setting that gives the ``Host`` header the relay sends. It is
#: written here only; every message below and the docs test take it from here.
HOST_SETTING = "RELAY_SERVER_HOST"

DEFAULT_LISTEN = "127.0.0.1:8081"
DEFAULT_TIMEOUT_SECONDS = 10.0
#: How often the relay polls the server, before jitter, and the least it may.
DEFAULT_REFRESH_INTERVAL_SECONDS = 30
MIN_REFRESH_INTERVAL_SECONDS = 5

API_URL_REQUIRED = (
    "CONTROLVAR_API_URL is required: the Controlvar server's URL,"
    " such as https://controlvar.example.com."
)
API_URL_INVALID = (
    "CONTROLVAR_API_URL must be an http:// or https:// URL"
    " with no user, path, query or fragment."
)
SERVER_KEY_REQUIRED = (
    "CONTROLVAR_SERVER_KEY is required: an API key with the sdk:ruleset scope,"
    " in the environment this relay serves."
)
SERVER_KEY_INVALID = (
    "CONTROLVAR_SERVER_KEY must be an API key: printable ASCII with no space."
)
REFRESH_INVALID = (
    "RELAY_REFRESH_INTERVAL_SECONDS must be a number of seconds of at least"
    f" {MIN_REFRESH_INTERVAL_SECONDS}, such as {DEFAULT_REFRESH_INTERVAL_SECONDS}."
)
MAX_STALE_INVALID = (
    "RELAY_MAX_STALE_SECONDS must be a number of seconds no lower than"
    " RELAY_REFRESH_INTERVAL_SECONDS."
)
DATA_DIR_INVALID = (
    "RELAY_DATA_DIR must be an existing directory, not a link, that the relay's"
    " user owns and can write and that group and others cannot write."
)
SERVER_HOST_INVALID = (
    HOST_SETTING + " must be a host name with an optional port,"
    " such as controlvar.example.com, with no scheme, path, user or space."
)
#: The ``last_error`` of a poll the server answered 400 ``Invalid host
#: header``; here because it names :data:`HOST_SETTING`.
POLL_HOST_REFUSED = (
    "The Controlvar server refused the relay's Host header (400): set "
    + HOST_SETTING
    + " to the host the server answers on."
)
LISTEN_INVALID = "RELAY_LISTEN must be a host and a port, such as 127.0.0.1:8081."
TIMEOUT_INVALID = (
    "RELAY_TIMEOUT_SECONDS must be a number of seconds above 0, such as 10."
)
CORS_STAR = "CORS_ORIGINS may not contain *: list the sites instead."
CORS_INVALID = (
    "CORS_ORIGINS must be origins such as https://app.example.com,"
    " separated by commas, with no path."
)

_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_NAME = rf"{_LABEL}(?:\.{_LABEL})*"
_IPV6 = r"\[[0-9A-Fa-f:.]{2,45}\]"
_HOST_PORT = re.compile(rf"(?P<host>{_NAME}|{_IPV6})(?::(?P<port>[0-9]{{1,5}}))?")
_ORIGIN = re.compile(rf"https?://(?:{_NAME}|{_IPV6})(?::[0-9]{{1,5}})?")


class SettingsError(Exception):
    """A setting the relay cannot use; ``str()`` is the one sentence to print."""


@dataclass(frozen=True)
class Settings:
    #: The server's origin, ``scheme://host[:port]``, with no trailing slash.
    api_url: str
    #: The ``Host`` header every forwarded request carries.
    server_host: str
    listen_host: str
    listen_port: int
    timeout_seconds: float
    #: The sites a browser may call the relay from; empty: no CORS headers.
    cors_origins: Tuple[str, ...]
    #: The relay's own key: its polls and reports only, never a client's
    #: request. Left out of ``repr``.
    server_key: str = field(default="", repr=False)
    refresh_interval_seconds: float = float(DEFAULT_REFRESH_INTERVAL_SECONDS)
    #: None: the relay answers from what it holds however old it is.
    max_stale_seconds: Optional[float] = None
    #: None: nothing is kept on disk.
    data_dir: Optional[str] = None

    @classmethod
    def from_environ(cls, environ: Mapping[str, str]) -> "Settings":
        api_url, netloc = _api_url(_value(environ, "CONTROLVAR_API_URL"))
        server_key = _server_key(_value(environ, "CONTROLVAR_SERVER_KEY"))
        server_host = _server_host(_value(environ, HOST_SETTING)) or netloc
        listen_host, listen_port = _listen(
            _value(environ, "RELAY_LISTEN") or DEFAULT_LISTEN
        )
        timeout_seconds = _timeout(_value(environ, "RELAY_TIMEOUT_SECONDS"))
        refresh = _refresh(_value(environ, "RELAY_REFRESH_INTERVAL_SECONDS"))
        max_stale = _max_stale(_value(environ, "RELAY_MAX_STALE_SECONDS"), refresh)
        data_dir = _data_dir(_value(environ, "RELAY_DATA_DIR"))
        return cls(
            api_url=api_url,
            server_host=server_host,
            listen_host=listen_host,
            listen_port=listen_port,
            timeout_seconds=timeout_seconds,
            cors_origins=_cors(_value(environ, "CORS_ORIGINS")),
            server_key=server_key,
            refresh_interval_seconds=refresh,
            max_stale_seconds=max_stale,
            data_dir=data_dir,
        )


def _value(environ: Mapping[str, str], name: str) -> str:
    return (environ.get(name) or "").strip()


def _port_ok(port: Optional[str]) -> bool:
    return port is None or 1 <= int(port) <= 65535


def _api_url(raw: str) -> Tuple[str, str]:
    """``(origin, host[:port])`` of CONTROLVAR_API_URL."""
    if not raw:
        raise SettingsError(API_URL_REQUIRED)
    if any(c.isspace() for c in raw):
        raise SettingsError(API_URL_INVALID)
    try:
        parts = urlsplit(raw)
        parts.port
    except ValueError:
        raise SettingsError(API_URL_INVALID) from None
    match = _HOST_PORT.fullmatch(parts.netloc)
    if (
        parts.scheme.lower() not in ("http", "https")
        or not match
        or not _port_ok(match.group("port"))
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
        or "?" in raw
        or "#" in raw
    ):
        raise SettingsError(API_URL_INVALID)
    return f"{parts.scheme.lower()}://{parts.netloc}", parts.netloc


def _server_host(raw: str) -> str:
    if not raw:
        return ""
    match = _HOST_PORT.fullmatch(raw)
    if not match or not _port_ok(match.group("port")):
        raise SettingsError(SERVER_HOST_INVALID)
    return raw


def _listen(raw: str) -> Tuple[str, int]:
    match = _HOST_PORT.fullmatch(raw)
    if not match or match.group("port") is None or not _port_ok(match.group("port")):
        raise SettingsError(LISTEN_INVALID)
    return match.group("host").strip("[]"), int(match.group("port"))


def _timeout(raw: str) -> float:
    if not raw:
        return DEFAULT_TIMEOUT_SECONDS
    try:
        seconds = float(raw)
    except ValueError:
        raise SettingsError(TIMEOUT_INVALID) from None
    if not math.isfinite(seconds) or seconds <= 0:
        raise SettingsError(TIMEOUT_INVALID)
    return seconds


def _server_key(raw: str) -> str:
    if not raw:
        raise SettingsError(SERVER_KEY_REQUIRED)
    if not all(0x21 <= ord(c) <= 0x7E for c in raw):
        raise SettingsError(SERVER_KEY_INVALID)
    return raw


def _seconds(raw: str, refusal: str) -> float:
    try:
        seconds = float(raw)
    except ValueError:
        raise SettingsError(refusal) from None
    if not math.isfinite(seconds):
        raise SettingsError(refusal)
    return seconds


def _refresh(raw: str) -> float:
    if not raw:
        return float(DEFAULT_REFRESH_INTERVAL_SECONDS)
    seconds = _seconds(raw, REFRESH_INVALID)
    if seconds < MIN_REFRESH_INTERVAL_SECONDS:
        raise SettingsError(REFRESH_INVALID)
    return seconds


def _max_stale(raw: str, refresh: float) -> Optional[float]:
    if not raw:
        return None
    seconds = _seconds(raw, MAX_STALE_INVALID)
    if seconds < refresh:
        raise SettingsError(MAX_STALE_INVALID)
    return seconds


def _data_dir(raw: str) -> Optional[str]:
    """An existing directory, not a link, that the relay's user owns and can
    write and no group or other user can write: the files in it decide
    answers while the server is down."""
    if not raw:
        return None
    # Every check reads the path the relay will use (abspath normalises it the
    # same way): `a/link/../d` is `a/d` here, wherever the link points.
    path = os.path.normpath(raw)
    try:
        info = os.lstat(path)
    except (OSError, ValueError):
        raise SettingsError(DATA_DIR_INVALID) from None
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
        or not os.access(path, os.W_OK | os.X_OK)
    ):
        raise SettingsError(DATA_DIR_INVALID)
    return os.path.abspath(raw)


def _cors(raw: str) -> Tuple[str, ...]:
    origins = [entry.strip() for entry in raw.split(",") if entry.strip()]
    if any("*" in origin for origin in origins):
        raise SettingsError(CORS_STAR)
    if not all(_ORIGIN.fullmatch(origin) for origin in origins):
        raise SettingsError(CORS_INVALID)
    return tuple(origin.lower() for origin in origins)
