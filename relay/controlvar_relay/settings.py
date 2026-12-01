"""The flag relay's settings, read once when it starts.

Each setting is an environment variable. A value the relay cannot use stops it
before it listens: one sentence on standard error and exit status 2
(``__main__``), never a traceback. :meth:`Settings.from_environ` takes the
mapping to read, so a test builds its settings from a dict and never from the
process environment.

=========================  ==========================  ==========================
Setting                    Default                     Refused
=========================  ==========================  ==========================
``CONTROLVAR_API_URL``     none: required              anything but
                                                       ``http(s)://host[:port]``
:data:`HOST_SETTING`       the URL's ``host[:port]``   a scheme, path, user or
                                                       space
``RELAY_LISTEN``           ``127.0.0.1:8081``          not ``host:port``
``RELAY_TIMEOUT_SECONDS``  ``10``                      0 or less
``CORS_ORIGINS``           empty: no CORS headers      ``*``, or an entry that
                                                       is not an origin
=========================  ==========================  ==========================

An empty value is the same as an unset one, except for ``CONTROLVAR_API_URL``,
which has no default.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Mapping, Optional, Tuple
from urllib.parse import urlsplit

#: The name of the setting that gives the ``Host`` header the relay sends. It is
#: written here only; every message below and the docs test take it from here.
HOST_SETTING = "RELAY_SERVER_HOST"

DEFAULT_LISTEN = "127.0.0.1:8081"
DEFAULT_TIMEOUT_SECONDS = 10.0

API_URL_REQUIRED = (
    "CONTROLVAR_API_URL is required: the Controlvar server's URL,"
    " such as https://controlvar.example.com."
)
API_URL_INVALID = (
    "CONTROLVAR_API_URL must be an http:// or https:// URL"
    " with no user, path, query or fragment."
)
SERVER_HOST_INVALID = (
    HOST_SETTING + " must be a host name with an optional port,"
    " such as controlvar.example.com, with no scheme, path, user or space."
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

    @classmethod
    def from_environ(cls, environ: Mapping[str, str]) -> "Settings":
        api_url, netloc = _api_url(_value(environ, "CONTROLVAR_API_URL"))
        server_host = _server_host(_value(environ, HOST_SETTING)) or netloc
        listen_host, listen_port = _listen(
            _value(environ, "RELAY_LISTEN") or DEFAULT_LISTEN
        )
        return cls(
            api_url=api_url,
            server_host=server_host,
            listen_host=listen_host,
            listen_port=listen_port,
            timeout_seconds=_timeout(_value(environ, "RELAY_TIMEOUT_SECONDS")),
            cors_origins=_cors(_value(environ, "CORS_ORIGINS")),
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


def _cors(raw: str) -> Tuple[str, ...]:
    origins = [entry.strip() for entry in raw.split(",") if entry.strip()]
    if any("*" in origin for origin in origins):
        raise SettingsError(CORS_STAR)
    if not all(_ORIGIN.fullmatch(origin) for origin in origins):
        raise SettingsError(CORS_INVALID)
    return tuple(origin.lower() for origin in origins)
