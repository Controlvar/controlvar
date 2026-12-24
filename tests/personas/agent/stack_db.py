"""stack.sh's helpers: the database, the ports and the checks, in Python so they need no client tools.

``reset``
    drop and recreate ``POSTGRES_DB`` on ``POSTGRES_SERVER:POSTGRES_PORT``, so
    the bootstrap that follows takes its fresh-database path. Loopback only.
``seed-check``
    the seed's fingerprint: the three demo experiments of
    backend/scripts/seed_demo_data.py, and the three accounts the persona
    fixture signs in as.
``port-free <port>...``
    nothing answers on 127.0.0.1 at each port.
``ready <url> [<seconds>]``
    ``GET <url>`` answers 200, asked once a second for up to ``<seconds>``
    (default 1).
``api-bind``
    the host and port the API is to listen on, from ``PLAYWRIGHT_API_URL``.
``database-uri``
    the URL of the database ``POSTGRES_*`` names, for ``DATABASE_URI`` and
    ``SQLALCHEMY_DATABASE_URI``.

Each failure prints ``stack.sh: <why>`` to stderr and exits 1. Only stack.sh
runs this, after stack_env.py has accepted the environment.
"""

from __future__ import annotations

import os
import re
import socket
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import quote

#: seed_demo_data.py's main() seeds exactly these three experiments.
EXPECTED_EXPERIMENTS = 3
#: frontend/tests/e2e/personas/persona.fixture.ts's ACCOUNTS.
ACCOUNTS = ("dev@demo.com", "analyst@demo.com", "viewer@demo.com")
LOOPBACK = {"localhost", "127.0.0.1", "::1", "[::1]"}


def _fail(why: str) -> int:
    sys.stderr.write(f"stack.sh: {why}\n")
    return 1


def connect(database: str):
    import psycopg2

    host = os.environ.get("POSTGRES_SERVER", "127.0.0.1")
    if host not in LOOPBACK:
        raise SystemExit(_fail(f"POSTGRES_SERVER {host} is not loopback"))
    return psycopg2.connect(
        host=host.strip("[]"),
        port=int(os.environ["POSTGRES_PORT"]),
        user=os.environ.get("POSTGRES_USER", "postgres"),
        password=os.environ.get("POSTGRES_PASSWORD", "postgres"),
        dbname=database,
        connect_timeout=10,
    )


def reset() -> int:
    from psycopg2 import sql

    name = os.environ.get("POSTGRES_DB", "experimentation")
    connection = connect("postgres")
    try:
        connection.autocommit = True
        with connection.cursor() as cursor:
            cursor.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                    sql.Identifier(name)
                )
            )
            cursor.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    finally:
        connection.close()
    return 0


def seed_check() -> int:
    from psycopg2 import sql

    schema = os.environ.get("POSTGRES_SCHEMA", "experimentation")
    connection = connect(os.environ.get("POSTGRES_DB", "experimentation"))
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                sql.SQL("SELECT count(*) FROM {}.experiments").format(
                    sql.Identifier(schema)
                )
            )
            experiments = cursor.fetchone()[0]
            if experiments != EXPECTED_EXPERIMENTS:
                return _fail(
                    f"seed check: {experiments} experiments, expected {EXPECTED_EXPERIMENTS}"
                )
            cursor.execute(
                sql.SQL("SELECT email FROM {}.users WHERE email = ANY(%s)").format(
                    sql.Identifier(schema)
                ),
                (list(ACCOUNTS),),
            )
            found = {row[0] for row in cursor.fetchall()}
            missing = [a for a in ACCOUNTS if a not in found]
            if missing:
                return _fail(f"seed check: no account {', '.join(missing)}")
    finally:
        connection.close()
    return 0


def port_free(ports: list[str]) -> int:
    for port in ports:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(1)
            if probe.connect_ex(("127.0.0.1", int(port))) == 0:
                return _fail(f"port {port} is in use")
    return 0


def ready(url: str, seconds: int) -> int:
    deadline = time.monotonic() + seconds
    last = "no answer"
    # No proxy: the URL is loopback (stack_env.py), and must be reached directly.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    while True:
        try:
            with opener.open(url, timeout=5) as answer:
                if answer.status == 200:
                    return 0
                last = f"HTTP {answer.status}"
        except urllib.error.HTTPError as error:
            last = f"HTTP {error.code}"
        except (urllib.error.URLError, OSError) as error:
            last = str(getattr(error, "reason", error))[:200]
        if time.monotonic() >= deadline:
            return _fail(f"not ready: GET {url}: {last}")
        time.sleep(1)


def api_bind() -> int:
    match = re.fullmatch(
        r"(https?)://(\[::1\]|[A-Za-z0-9.-]+)(?::([0-9]{1,5}))?(/\S*)?",
        os.environ["PLAYWRIGHT_API_URL"],
    )
    if not match:
        return _fail("PLAYWRIGHT_API_URL is not an http(s) URL")
    host = {"localhost": "127.0.0.1", "[::1]": "::1"}.get(
        match.group(2), match.group(2)
    )
    port = match.group(3) or ("443" if match.group(1) == "https" else "80")
    sys.stdout.write(f"{host} {port}\n")
    return 0


def database_uri() -> int:
    """The URL of the database stack.sh checked, built from POSTGRES_* the way
    backend/app/db/url.py builds one (user and password percent-encoded)."""
    host = os.environ.get("POSTGRES_SERVER", "127.0.0.1")
    if host not in LOOPBACK:
        return _fail(f"POSTGRES_SERVER {host} is not loopback")
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    user = quote(os.environ.get("POSTGRES_USER", "postgres"), safe="")
    password = quote(os.environ.get("POSTGRES_PASSWORD", "postgres"), safe="")
    port = int(os.environ["POSTGRES_PORT"])
    database = os.environ.get("POSTGRES_DB", "experimentation")
    sys.stdout.write(f"postgresql://{user}:{password}@{host}:{port}/{database}\n")
    return 0


def main(argv: list[str]) -> int:
    command, rest = (argv[0], argv[1:]) if argv else ("", [])
    if command == "database-uri" and not rest:
        return database_uri()
    if command == "reset" and not rest:
        return reset()
    if command == "seed-check" and not rest:
        return seed_check()
    if command == "port-free" and rest and all(p.isdigit() for p in rest):
        return port_free(rest)
    if command == "ready" and 1 <= len(rest) <= 2:
        return ready(rest[0], int(rest[1]) if len(rest) == 2 else 1)
    if command == "api-bind" and not rest:
        return api_bind()
    return _fail(
        "usage: stack_db.py reset | seed-check | port-free <port>... | ready <url> [s]"
        " | api-bind | database-uri"
    )


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
