"""A Databricks written from the vendor's documentation, for the connector's tests.

Almost every answer here is built from the documentation of the Statement
Execution API (``/api/2.0/sql/statements``) and of OAuth machine-to-machine
sign-in (``/oidc/v1/token``), as read before any real workspace was used.  The
one exception is a refused statement (:func:`failed`), whose shape is the one a
real workspace answered with.  A test that passes against the rest of this
fake shows that the connector does what the documentation describes, not that
Databricks does.

The connector's real client is used unchanged: the adapter builds its own
transport with the exact-host destination check, and a test passes it only a
resolver and this network (:class:`.google_fake.GoogleFake`, which reads the
HTTP request the client wrote and answers it from a handler).  Nothing leaves
the machine.

:class:`Script` answers exactly two forms of request, on :data:`HOST` with no
query string: the token, and a submit that the server is asked to wait for
(``on_wait_timeout`` ``CANCEL`` and a ``wait_timeout`` of 5 to 20 seconds).
Any other request -- a submit that does not wait, a statement's status, a
cancel -- is kept in :attr:`Script.unexpected`, answered 599, and fails the
test that made it (``test_databricks.py`` checks every script after every
test).
"""

from __future__ import annotations

import json
import re
import secrets
from typing import Any, Dict, List, Optional, Sequence, Tuple

from modules.backend.app.warehouse.databricks import (
    SCOPE,
    STATEMENTS_PATH,
    TOKEN_PATH,
)
from modules.backend.tests.unit.warehouse.google_fake import (
    PUBLIC_ADDRESS,
    GoogleFake,
    SeenRequest,
)

#: The network fake is not specific to Google; it answers whatever it is sent.
NetworkFake = GoogleFake

#: The workspace every test connects to, and another one.
HOST = "dbc-0a1b2c3d-4e5f.cloud.databricks.com"
OTHER_HOST = "dbc-99887766-5544.cloud.databricks.com"
WAREHOUSE_ID = "0a1b2c3d4e5f6a7b"
CLIENT_ID = "6f1c2d3e-4a5b-4c6d-8e7f-0a1b2c3d4e5f"
#: The statement id every answer carries.
STATEMENT_ID = "01f0c0de-0000-1111-2222-333344445555"
#: Text an answer carries where Databricks puts a message; it must never
#: reach anything the connector raises, returns or logs.
SENTINEL = "UPSTREAM-SENTINEL-dbx-5e1b"

#: Made when the tests run, so no credential-shaped text is committed.
CLIENT_SECRET = "fake-" + secrets.token_hex(16)
ACCESS_TOKEN = "fake." + secrets.token_hex(24)

STATEMENT_PATH = f"{STATEMENTS_PATH}/{STATEMENT_ID}"
CANCEL_PATH = f"{STATEMENT_PATH}/cancel"

Answer = Tuple[int, Any]


def public_resolver(host: str, port: int):
    return [(PUBLIC_ADDRESS, port)]


# -- answers, as the documentation describes them ------------------------------


def token(expires_in: Any = 3600, access_token: Optional[str] = None) -> Answer:
    return 200, {
        "access_token": access_token or ACCESS_TOKEN,
        "token_type": "Bearer",
        "expires_in": expires_in,
        "scope": SCOPE,
    }


def token_refused(status: int = 400, error: str = "invalid_scope") -> Answer:
    return status, {"error": error, "error_description": SENTINEL}


def statement(state: str, **fields: Any) -> Dict[str, Any]:
    body: Dict[str, Any] = {"statement_id": STATEMENT_ID, "status": {"state": state}}
    body.update(fields)
    return body


def pending(state: str = "PENDING") -> Answer:
    return 200, statement(state)


def manifest(columns: Sequence[str], rows: int) -> Dict[str, Any]:
    return {
        "format": "JSON_ARRAY",
        "schema": {
            "column_count": len(columns),
            "columns": [
                {
                    "name": name,
                    "type_text": "STRING",
                    "type_name": "STRING",
                    "position": i,
                }
                for i, name in enumerate(columns)
            ],
        },
        "total_chunk_count": 1 if rows else 0,
        "chunks": [{"chunk_index": 0, "row_offset": 0, "row_count": rows}]
        if rows
        else [],
        "total_row_count": rows,
        "truncated": False,
    }


def succeeded(
    columns: Sequence[str], rows: Sequence[Sequence[Optional[str]]]
) -> Answer:
    """One inline JSON_ARRAY chunk; with no rows, no ``result`` at all."""
    body = statement("SUCCEEDED", manifest=manifest(columns, len(rows)))
    if rows:
        body["result"] = {
            "chunk_index": 0,
            "row_offset": 0,
            "row_count": len(rows),
            "data_array": [list(row) for row in rows],
        }
    return 200, body


def failed(sql_state: Optional[str] = None, error_code: str = "BAD_REQUEST") -> Answer:
    """A ``FAILED`` statement, in the shape a real workspace answers with.

    The SQL state, when there is one, is ``status.sql_state``, beside
    ``status.error``, which holds only ``error_code`` and ``message``.
    """
    status: Dict[str, Any] = {
        "state": "FAILED",
        "error": {"error_code": error_code, "message": SENTINEL},
    }
    if sql_state is not None:
        status["sql_state"] = sql_state
    return 200, statement("FAILED", status=status)


def api_error(status: int, error_code: str = "BAD_REQUEST") -> Answer:
    return status, {"error_code": error_code, "message": SENTINEL}


def offset(value: Optional[str] = "+00:00") -> Answer:
    """The connection test's answer."""
    return succeeded(["session_offset"], [[value]])


def described(columns: Sequence[Tuple[str, Any]]) -> Answer:
    """``DESCRIBE TABLE EXTENDED ... AS JSON``: one row, one column of JSON."""
    metadata = {
        "table_name": "orders",
        "catalog_name": "main",
        "schema_name": "analytics",
        "type": "MANAGED",
        "columns": [
            {"name": name, "type": kind, "nullable": True} for name, kind in columns
        ],
    }
    return succeeded(["json_metadata"], [[json.dumps(metadata)]])


ORDERS_COLUMNS = (
    ("user_id", {"name": "string"}),
    ("event_at", {"name": "timestamp_ltz"}),
    ("amount", {"name": "decimal", "precision": 10, "scale": 2}),
)


# -- the handler ----------------------------------------------------------------

#: Every script made since the last :func:`reset`.
SCRIPTS: List["Script"] = []


def reset() -> None:
    SCRIPTS.clear()


def unexpected_requests() -> List[SeenRequest]:
    return [request for script in SCRIPTS for request in script.unexpected]


def waited_submit(request: SeenRequest) -> bool:
    """Whether a submit asks the server to wait 5 to 20 s and cancel there."""
    try:
        body = request.json()
    except ValueError:
        return False
    if not isinstance(body, dict) or body.get("on_wait_timeout") != "CANCEL":
        return False
    wait = body.get("wait_timeout")
    match = re.fullmatch(r"([0-9]{1,2})s", wait) if isinstance(wait, str) else None
    return match is not None and 5 <= int(match.group(1)) <= 20


class Script:
    """Answers each kind of request in order from ``routes``; the last repeats.

    ``routes`` maps ``token`` and ``submit`` to a list of ``(status, body)``
    answers.  There is no status read and no cancel to script: either one is
    unexpected.
    """

    KINDS = ("token", "submit")

    def __init__(self, routes: Dict[str, List[Answer]]) -> None:
        unknown = set(routes) - set(self.KINDS)
        assert not unknown, f"no such kind of request: {sorted(unknown)}"
        self._routes = {key: list(value) for key, value in routes.items()}
        self.unexpected: List[SeenRequest] = []
        SCRIPTS.append(self)

    @staticmethod
    def key(request: SeenRequest) -> Optional[str]:
        if request.host != HOST or request.query:
            return None
        kind = {
            ("POST", TOKEN_PATH): "token",
            ("POST", STATEMENTS_PATH): "submit",
        }.get((request.method, request.path))
        if kind == "submit" and not waited_submit(request):
            return None
        return kind

    def __call__(self, request: SeenRequest) -> Answer:
        kind = self.key(request)
        if kind is None:
            self.unexpected.append(request)
            return 599, {"error_code": "NOT_A_KNOWN_REQUEST"}
        answers = self._routes.get(kind)
        if not answers:
            return 599, {"error_code": "NO_SCRIPTED_ANSWER"}
        return answers[0] if len(answers) == 1 else answers.pop(0)


HAPPY: Dict[str, List[Answer]] = {
    "token": [token()],
    "submit": [succeeded(["variant", "n"], [["a", "10"], ["b", "12"]])],
}


def happy(**changes: List[Answer]) -> Script:
    routes = {key: list(value) for key, value in HAPPY.items()}
    routes.update(changes)
    return Script(routes)


def of_kind(fake: GoogleFake, kind: str) -> List[SeenRequest]:
    return [request for request in fake.requests if Script.key(request) == kind]
