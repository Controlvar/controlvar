"""The stack variables of the candidate gate: all set, on loopback, off the development ports.

``stack.sh``, ``reproduce.py`` and ``candidates.config.ts`` (through
``candidate-env.ts``, the same rule in TypeScript) refuse to start, before any
socket opens, unless every one of these is set. There are no defaults:

``PLAYWRIGHT_API_URL``
    the API origin the stack serves and the candidate's helpers call
``PLAYWRIGHT_BASE_URL``
    the dashboard origin the candidate opens; its port is ``PLAYWRIGHT_PORT``
``PLAYWRIGHT_PORT``
    the port the dashboard's static server listens on
``POSTGRES_PORT``
    the port of the database the stack resets and seeds

Both URLs must be ``http(s)://`` on a loopback host (``localhost``,
``127.0.0.1`` or ``[::1]``), and so must ``POSTGRES_SERVER`` when it is set:
the stack drops and recreates its database on every reset. ``POSTGRES_DB``,
when set, must be letters, digits and underscores (at most 63). No port may be one
of ``DEVELOPMENT_PORTS`` (a developer's own API, dashboard, database or
cache usually listens there) unless ``GITHUB_ACTIONS`` is exactly ``true``: a
hosted runner, where the nightly jobs use 8000, 3100 and 5432 for themselves.
``DATABASE_URI`` and ``SQLALCHEMY_DATABASE_URI``, which the API and the seed
read before ``POSTGRES_*``, are refused when set unless they name a loopback
host and ``POSTGRES_PORT`` (stack.sh then replaces both with the URL it builds
from ``POSTGRES_*``, so a checkout's ``.env.dev`` cannot redirect them either).

``stack-env-cases.json`` holds the cases both implementations are tested on
(backend/tests/unit/personas/test_candidate_stack.py and
frontend/src/tests/candidate-env.test.ts), so they cannot drift apart.

Run as a script, it prints ``<component>: refused: <reason>`` to stderr and
exits 2 when the environment is refused, else exits 0 and prints nothing.
"""

from __future__ import annotations

import os
import re
import sys
from typing import Mapping

REQUIRED = (
    "PLAYWRIGHT_API_URL",
    "PLAYWRIGHT_BASE_URL",
    "PLAYWRIGHT_PORT",
    "POSTGRES_PORT",
)
DEVELOPMENT_PORTS = frozenset({5432, 5433, 6379, 8000, 3000, 3001, 3100, 3200, 3300})
LOOPBACK = frozenset({"localhost", "127.0.0.1", "[::1]"})
#: A database host is written without brackets.
DATABASE_LOOPBACK = LOOPBACK | {"::1"}

_URL = re.compile(r"(https?)://(\[::1\]|[A-Za-z0-9.-]+)(?::([0-9]{1,5}))?(/[^\s]*)?")
_PORT = re.compile(r"[0-9]{1,5}")
#: Every URL to the database (stack.sh's, the bootstrap's, the seed's) puts
#: POSTGRES_DB in as it is, so a ``?`` or ``/`` in it would change the URL.
_DATABASE_NAME = re.compile(r"[A-Za-z0-9_]{1,63}")
#: The variables the API and the seed read their database from before
#: POSTGRES_*: when set, each must name POSTGRES_PORT on a loopback host.
DATABASE_URLS = ("DATABASE_URI", "SQLALCHEMY_DATABASE_URI")
_DATABASE_URL = re.compile(
    r"[A-Za-z][A-Za-z0-9+.-]{0,30}://(?:[^@/\s]{0,400}@)?"
    r"(\[[0-9A-Fa-f:.]{1,60}\]|[^:/?#@\s\[\]]{1,255})(?::([0-9]{1,5}))?(?:/\S*)?"
)


def _port(name: str, value: str, hosted: bool) -> tuple[int | None, str | None]:
    if not _PORT.fullmatch(value) or not 1 <= int(value) <= 65535:
        return None, f"{name} is not a port number"
    port = int(value)
    if port in DEVELOPMENT_PORTS and not hosted:
        return None, f"{name} port {port} is a development port"
    return port, None


def refusal(env: Mapping[str, str]) -> str | None:
    """Why ``env`` may not start a candidate stack, or None when it may."""
    for name in REQUIRED:
        if not env.get(name):
            return f"{name} is not set"
    hosted = env.get("GITHUB_ACTIONS") == "true"
    ports: dict[str, int] = {}
    for name in ("PLAYWRIGHT_API_URL", "PLAYWRIGHT_BASE_URL"):
        match = _URL.fullmatch(env[name])
        if not match:
            return f"{name} is not an http(s) URL"
        scheme, host, port = match.group(1), match.group(2), match.group(3)
        if host not in LOOPBACK:
            return f"{name} host {host} is not loopback"
        value, reason = _port(
            name, port or ("443" if scheme == "https" else "80"), hosted
        )
        if reason:
            return reason
        assert value is not None
        ports[name] = value
    for name in ("PLAYWRIGHT_PORT", "POSTGRES_PORT"):
        value, reason = _port(name, env[name], hosted)
        if reason:
            return reason
        assert value is not None
        ports[name] = value
    server = env.get("POSTGRES_SERVER")
    if server and server not in DATABASE_LOOPBACK:
        return f"POSTGRES_SERVER host {server} is not loopback"
    database = env.get("POSTGRES_DB")
    if database and not _DATABASE_NAME.fullmatch(database):
        return "POSTGRES_DB is not a plain database name"
    for name in DATABASE_URLS:
        value = env.get(name)
        if not value:
            continue
        # A query (``?host=``, ``?port=``) can name another server than the
        # host and port it follows.
        if "?" in value or "#" in value:
            return f"{name} has a query string"
        match = _DATABASE_URL.fullmatch(value)
        if not match:
            return f"{name} is not a database URL"
        host, port = match.group(1), int(match.group(2) or 5432)
        if host not in DATABASE_LOOPBACK:
            return f"{name} host {host} is not loopback"
        if port != ports["POSTGRES_PORT"]:
            return f"{name} port {port} is not POSTGRES_PORT {ports['POSTGRES_PORT']}"
    if ports["PLAYWRIGHT_BASE_URL"] != ports["PLAYWRIGHT_PORT"]:
        return (
            f"PLAYWRIGHT_BASE_URL port {ports['PLAYWRIGHT_BASE_URL']} is not "
            f"PLAYWRIGHT_PORT {ports['PLAYWRIGHT_PORT']}"
        )
    return None


def main(argv: list[str]) -> int:
    component = argv[0] if argv else "stack"
    reason = refusal(os.environ)
    if reason is None:
        return 0
    sys.stderr.write(f"{component}: refused: {reason}\n")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
