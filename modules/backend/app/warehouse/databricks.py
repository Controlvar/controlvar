"""The Databricks connector: a service principal, the Statement Execution API, and limits.

Not available yet: no connector entry names it (:mod:`.connectors`), a stored
connection cannot have its type, and no route builds it.  It is made
available by its own change, once the check against a real Databricks SQL
warehouse has passed.  Until then, what this module expects of Databricks --
paths, fields, states, the shape of an answer -- is written from the vendor's
documentation and has not been seen on a real workspace.

The connection
--------------
:class:`DatabricksConnection` holds the workspace host, the SQL warehouse's id
and the query limit, each checked with ``fullmatch`` before anything else sees
it:

* ``workspace_host`` -- a workspace hosted on AWS, bare and in lower case: one
  label, then ``.cloud.databricks.com`` (:data:`WORKSPACE_HOST`).  The account
  console's ``accounts.`` host, a name containing ``xn--`` and any name the
  URL parser refuses are refused too (:func:`workspace_host`).  Every refusal
  is ``destination_not_allowed``.
* ``warehouse_id`` -- 16 lower-case hex digits (:data:`WAREHOUSE_ID`).

The credential
--------------
A service principal's OAuth client id (a UUID, :data:`CLIENT_ID`) and secret
(16 to 512 printable characters, no space, :data:`CLIENT_SECRET`), stored with
the workspace host as one JSON object with exactly five keys,
``{"v": 1, "auth": "oauth_m2m", "host", "client_id", "client_secret"}``
(:meth:`DatabricksSecret.to_blob`).  Reading it back
(:meth:`DatabricksSecret.from_blob`) checks ``v`` and ``auth`` first: any
other version or kind of credential is ``credentials_unavailable``.  A blob
that is not that object is ``internal``.  The connection is built from the
blob's host and client id; a blob whose host or client id differs from the
connection's own parameters is ``credentials_unavailable``
(:func:`~modules.backend.app.services.warehouse_clients.build_client`).

Sign-in
-------
``POST https://<host>/oidc/v1/token`` with ``grant_type=client_credentials``,
the scope :data:`SCOPE` and the client id and secret as HTTP Basic
credentials.  No other scope is ever asked for.  The access token is held by
the adapter until :data:`TOKEN_REFRESH_MARGIN_SECONDS` before it expires; a
lifetime over :data:`MAX_TOKEN_SECONDS` is ``result_invalid``.  A 400 or 401
is ``auth_failed``; only the ``error`` field of the answer is read.

Statements
----------
``POST /api/2.0/sql/statements`` with exactly the fields
:meth:`DatabricksAdapter.submit_body` lists: the statement, the warehouse id,
``format`` ``JSON_ARRAY``, ``disposition`` ``INLINE``, ``row_limit``
:data:`ROW_LIMIT`, ``wait_timeout``, ``on_wait_timeout`` and
:data:`QUERY_TAGS`.  No catalog, schema, parameter or byte limit is sent.

* The connection test and the column listing ask the server to wait up to
  :data:`WAIT_SECONDS` with ``on_wait_timeout`` ``CANCEL``, which the API
  documents as cancelling the statement at that wait, so it stops even if its
  answer is lost.  A ``CANCELED`` answer there is ``time_limit``.
* Analysis statements and previews are answered at once (``wait_timeout``
  ``0s``, ``CONTINUE``) and polled with ``GET /api/2.0/sql/statements/{id}``
  after :data:`POLL_PAUSES_SECONDS`.  A 429 or 503 on a poll is read as still
  running; on a submit it is an error.  A submit is never sent twice.

The API takes no limit for one statement, so ours is kept here: a statement
may run for the connection's ``query_timeout_seconds``, or less if less of the
operation's total is left (:data:`LIMIT_MARGIN_SECONDS` is kept back).  With
under :data:`MIN_STATEMENT_SECONDS` of that, nothing is sent and the answer is
``time_limit``.  When the limit passes, ``POST
/api/2.0/sql/statements/{id}/cancel`` is sent once, in its own
:data:`CANCEL_SECONDS`, and the statement is ``time_limit``.  A statement
whose id was never learned runs until it finishes or reaches the warehouse's
own limit.

The statement id is checked once, on the submit's answer
(:data:`STATEMENT_ID`), before it is used in a URL, a log record or a result.
An id that does not pass is ``result_invalid``, and nothing more is sent.  Ids
and URLs in later answers are never used.  Each submit logs one record with
the statement's id and the SHA-256 of its text.

Results
-------
A ``SUCCEEDED`` answer is read only when it is complete in itself:
``JSON_ARRAY``, not ``truncated``, one chunk whose row count matches the
manifest's, every row as wide as the schema, every cell a string or null, and
no link to another chunk or to external storage (a link is never followed).
An answer with no rows passes only when the manifest counts 0 rows and no data
comes with it.  Anything else is ``result_invalid``.  ``CLOSED`` (the result
is gone) and any state not listed here are ``result_invalid``; ``CANCELED`` is
``cancelled``, or ``time_limit`` for the connection test and the column
listing.

Column names and types come from ``DESCRIBE TABLE EXTENDED ... AS JSON``,
whose table name is rendered by
:func:`~modules.backend.app.core.warehouse_identifiers.render_table`, so the
Databricks identifier rules hold before anything is sent.

Errors
------
A ``FAILED`` statement maps by its SQLSTATE (:data:`SQLSTATE_CODES`); any
other, or none, is ``unrecognised_warehouse_error`` with the API's
``error_code``.  A submit answered 403 or 404 is ``permission_denied``; other
HTTP answers map by status (:func:`~.errors.error_for_status`).  No message
text from Databricks is read into anything we raise, return or log.

Every request goes through :class:`~.egress.OutboundClient`, whose transport
admits exactly the connection's host, over https on port 443
(:func:`~.egress.exact_host_destination`), at a public address.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import math
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, Final, List, Mapping, Optional, Tuple
from urllib.parse import quote, urlencode

import httpcore
import httpx

from modules.backend.app.core.warehouse_identifiers import DATABRICKS, render_table
from modules.backend.app.services.warehouse_query_builder import (
    DATABRICKS_SQL,
    BuiltQuery,
)
from modules.backend.app.warehouse.deadlines import Deadline, Sleeper
from modules.backend.app.warehouse.egress import (
    GuardedTransport,
    OutboundClient,
    OutboundResponse,
    Resolver,
    exact_host_destination,
)
from modules.backend.app.warehouse.errors import (
    WarehouseError,
    WarehouseErrorCode,
    error_for_status,
    log_warehouse_error,
    sanitised,
)

logger = logging.getLogger(__name__)

WAREHOUSE: Final = "databricks"

# -- patterns, applied only with fullmatch -----------------------------------

#: A workspace hosted on AWS: one label, then ``.cloud.databricks.com``.
WORKSPACE_HOST: Final = re.compile(
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.cloud\.databricks\.com"
)
#: A SQL warehouse's id.
WAREHOUSE_ID: Final = re.compile(r"[0-9a-f]{16}")
#: A service principal's OAuth client id (its application id): a UUID.
CLIENT_ID: Final = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
)
#: An OAuth secret: 16 to 512 printable characters, no space.
CLIENT_SECRET: Final = re.compile(r"[!-~]{16,512}")
#: A statement id, as the submit's answer gives it.
STATEMENT_ID: Final = re.compile(r"[0-9A-Za-z-]{1,128}")
_ACCESS_TOKEN: Final = re.compile(r"[A-Za-z0-9._~+/=-]{1,4096}")
_COLUMN_NAME: Final = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,254}")
_TYPE_NAME: Final = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,31}")

# -- the stored credential ---------------------------------------------------

BLOB_VERSION: Final = 1
BLOB_AUTH: Final = "oauth_m2m"
#: The exact keys of :meth:`DatabricksSecret.to_blob`.
BLOB_KEYS: Final = ("v", "auth", "host", "client_id", "client_secret")

# -- sign-in -----------------------------------------------------------------

TOKEN_PATH: Final = "/oidc/v1/token"
GRANT_TYPE: Final = "client_credentials"
#: The one scope the token is asked for.
SCOPE: Final = "sql:read:restricted-query"
#: A held access token is not used within this many seconds of its expiry.
TOKEN_REFRESH_MARGIN_SECONDS: Final = 300
#: The longest lifetime a token answer may give (Databricks documents an
#: hour); a longer one is ``result_invalid``.
MAX_TOKEN_SECONDS: Final = 86_400

# -- statements --------------------------------------------------------------

STATEMENTS_PATH: Final = "/api/2.0/sql/statements"
RESULT_FORMAT: Final = "JSON_ARRAY"
DISPOSITION: Final = "INLINE"
#: Rows a statement may return; a result is at most 51 rows.
ROW_LIMIT: Final = 1000
#: Tags on every statement, so the customer can find ours in their history.
QUERY_TAGS: Final = (("controlvar", "analysis"),)
#: The longest the server is asked to wait, for the connection test and the
#: column listing.
WAIT_SECONDS: Final = 20
#: Kept back from the operation's total: a statement's limit is at most what
#: is left less this.
LIMIT_MARGIN_SECONDS: Final = 10
#: With less than this to run in, a statement is not sent.
MIN_STATEMENT_SECONDS: Final = 5
#: The cancel's own time.
CANCEL_SECONDS: Final = 5.0
#: Waits between status polls, in order; the last one repeats.
POLL_PAUSES_SECONDS: Final = (0.25, 0.5, 1.0, 2.0)
#: HTTP answers to a poll that mean the statement is still running.
STILL_RUNNING_STATUSES: Final = frozenset({429, 503})
#: The connection test: the session's offset, which reads no table.
CONNECTION_TEST_SQL: Final = (
    "SELECT " + DATABRICKS_SQL.session_offset + " AS session_offset"  # type: ignore[operator]
)
#: The only offset the connection test accepts.
UTC_OFFSET: Final = "+00:00"

_PENDING: Final = frozenset({"PENDING", "RUNNING"})
_ENDED: Final = frozenset({"SUCCEEDED", "FAILED", "CANCELED", "CLOSED"})
#: Fields of an answer that point at more of the result.  None is followed.
_LINK_FIELDS: Final = ("external_links", "next_chunk_index", "next_chunk_internal_link")

_C = WarehouseErrorCode

#: A failed statement's SQLSTATE -> ours.  Any other, or none, is
#: ``unrecognised_warehouse_error``.
SQLSTATE_CODES: Final[Mapping[str, WarehouseErrorCode]] = {
    "42501": _C.PERMISSION_DENIED,
    "42P01": _C.OBJECT_NOT_FOUND,
    "42703": _C.OBJECT_NOT_FOUND,
    "42704": _C.OBJECT_NOT_FOUND,
    "57014": _C.CANCELLED,
    "57KD0": _C.TIME_LIMIT,
    "42KD1": _C.NOT_A_SELECT,
}


def _fullmatch(pattern: "re.Pattern[str]", value: object) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _invalid() -> WarehouseError:
    return WarehouseError(_C.RESULT_INVALID, warehouse=WAREHOUSE)


def _internal() -> WarehouseError:
    return WarehouseError(_C.INTERNAL, warehouse=WAREHOUSE)


def _unavailable() -> WarehouseError:
    return WarehouseError(_C.CREDENTIALS_UNAVAILABLE, warehouse=WAREHOUSE)


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, dict) else {}


# -- the connection -----------------------------------------------------------


def workspace_host(value: object) -> str:
    """``value`` if it is a workspace host this connector may reach.

    Anything else is ``destination_not_allowed``: a name that is not one
    label and ``.cloud.databricks.com`` in lower case, the ``accounts.``
    host, a name containing ``xn--``, and a name the URL parser does not give
    back unchanged.
    """
    if not _fullmatch(WORKSPACE_HOST, value):
        raise WarehouseError(_C.DESTINATION_NOT_ALLOWED, warehouse=WAREHOUSE)
    host = str(value)
    if host.startswith("accounts.") or "xn--" in host:
        raise WarehouseError(_C.DESTINATION_NOT_ALLOWED, warehouse=WAREHOUSE)
    parsed: Optional[str] = None
    try:
        parsed = httpx.URL("https://" + host + "/").host
    except (UnicodeError, httpx.InvalidURL):
        parsed = None
    if parsed != host:
        raise WarehouseError(_C.DESTINATION_NOT_ALLOWED, warehouse=WAREHOUSE)
    return host


@dataclass(frozen=True)
class DatabricksConnection:
    """The non-secret parameters and limit of one Databricks connection."""

    workspace_host: str
    warehouse_id: str
    query_timeout_seconds: int

    def __post_init__(self) -> None:
        workspace_host(self.workspace_host)
        if not _fullmatch(WAREHOUSE_ID, self.warehouse_id):
            raise _internal()
        value = self.query_timeout_seconds
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise _internal()


@dataclass(frozen=True, repr=False)
class DatabricksSecret:
    """The stored credential: the host it belongs to, the client id and secret."""

    host: str
    client_id: str
    client_secret: str

    def __post_init__(self) -> None:
        if not isinstance(self.host, str):
            raise _internal()
        if not _fullmatch(CLIENT_ID, self.client_id):
            raise _internal()
        if not _fullmatch(CLIENT_SECRET, self.client_secret):
            raise _internal()

    def to_blob(self) -> bytes:
        """The plaintext to encrypt and store: exactly the five keys."""
        return json.dumps(
            {
                "v": BLOB_VERSION,
                "auth": BLOB_AUTH,
                "host": self.host,
                "client_id": self.client_id,
                "client_secret": self.client_secret,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")

    @classmethod
    def from_blob(cls, blob: bytes) -> "DatabricksSecret":
        """Read a stored blob back.

        ``v`` and ``auth`` are read first, so a credential of another version
        or kind is ``credentials_unavailable`` whatever else it holds.  Then a
        blob that is not exactly the five keys, with the client id and secret
        well formed, is ``internal``.
        """
        data: Any = None
        try:
            data = json.loads(bytes(blob).decode("utf-8"))
        except (ValueError, UnicodeDecodeError, TypeError, RecursionError):
            data = None
        if not isinstance(data, dict):
            raise _internal()
        version = data.get("v")
        # ``type(...) is int``: JSON ``true`` would otherwise equal 1.
        if type(version) is not int or version != BLOB_VERSION:
            raise _unavailable()
        if data.get("auth") != BLOB_AUTH:
            raise _unavailable()
        if set(data) != set(BLOB_KEYS):
            raise _internal()
        return cls(
            host=data["host"],
            client_id=data["client_id"],
            client_secret=data["client_secret"],
        )

    def __repr__(self) -> str:
        return f"DatabricksSecret(client_id={self.client_id!r})"


# -- results ------------------------------------------------------------------


@dataclass(frozen=True)
class QueryResult:
    """What a finished statement returned: the rows and the statement's metadata."""

    rows: Tuple[Dict[str, Optional[str]], ...]
    statement_handle: str
    warehouse: str
    elapsed_ms: int


@dataclass(frozen=True)
class ConnectionCheck:
    """What the connection test saw: the session's offset, on which warehouse."""

    session_offset: str
    warehouse: str


def statement_state(answer: Mapping[str, Any]) -> str:
    """``status.state`` of an answer, or ``""``."""
    state = _mapping(answer.get("status")).get("state")
    return state if isinstance(state, str) else ""


def _int(value: Any) -> Optional[int]:
    return value if type(value) is int else None


def _column_names(manifest: Mapping[str, Any]) -> List[str]:
    schema = _mapping(manifest.get("schema"))
    columns = schema.get("columns")
    if not isinstance(columns, list) or not columns:
        raise _invalid()
    if "column_count" in schema and _int(schema["column_count"]) != len(columns):
        raise _invalid()
    names: List[str] = []
    for column in columns:
        name = _mapping(column).get("name")
        if not _fullmatch(_COLUMN_NAME, name) or name.lower() in names:
            raise _invalid()
        names.append(name.lower())
    return names


def decode_result(
    answer: Mapping[str, Any],
) -> Tuple[List[str], List[List[Optional[str]]]]:
    """(lower-case column names, rows) of a ``SUCCEEDED`` answer.

    Anything but one complete inline ``JSON_ARRAY`` chunk is
    ``result_invalid`` (see Results).
    """
    manifest = _mapping(answer.get("manifest"))
    if manifest.get("format") != RESULT_FORMAT:
        raise _invalid()
    if manifest.get("truncated", False) is not False:
        raise _invalid()
    total = _int(manifest.get("total_row_count"))
    if total is None or not 0 <= total <= ROW_LIMIT:
        raise _invalid()
    result = answer.get("result")
    if result is None:
        result = {}
    if not isinstance(result, dict):
        raise _invalid()
    if any(
        name in result or name in answer or name in manifest for name in _LINK_FIELDS
    ):
        raise _invalid()
    chunks = manifest.get("total_chunk_count")
    listed = manifest.get("chunks")
    if listed is not None:
        if not isinstance(listed, list) or len(listed) > 1:
            raise _invalid()
        for chunk in listed:
            if not isinstance(chunk, dict) or any(
                name in chunk for name in _LINK_FIELDS
            ):
                raise _invalid()
    data = result.get("data_array")
    if total == 0:
        # No rows: nothing may come with the answer.
        if data is not None and data != []:
            raise _invalid()
        if chunks is not None and _int(chunks) not in (0, 1):
            raise _invalid()
        names = _column_names(manifest) if "schema" in manifest else []
        return names, []
    if _int(chunks) != 1:
        raise _invalid()
    for name, expected in (("chunk_index", 0), ("row_offset", 0), ("row_count", total)):
        if name in result and _int(result[name]) != expected:
            raise _invalid()
    names = _column_names(manifest)
    if not isinstance(data, list) or len(data) != total:
        raise _invalid()
    rows: List[List[Optional[str]]] = []
    for row in data:
        if not isinstance(row, list) or len(row) != len(names):
            raise _invalid()
        if not all(cell is None or isinstance(cell, str) for cell in row):
            raise _invalid()
        rows.append(list(row))
    return names, rows


def error_for_failed(answer: Mapping[str, Any]) -> WarehouseError:
    """Our code for a ``FAILED`` statement: its SQLSTATE, else unrecognised."""
    error = _mapping(_mapping(answer.get("status")).get("error"))
    state = error.get("sql_state")
    mapped = SQLSTATE_CODES.get(state) if isinstance(state, str) else None
    return WarehouseError(
        mapped or _C.UNRECOGNISED_WAREHOUSE_ERROR,
        warehouse=WAREHOUSE,
        vendor_code=error.get("error_code"),
    )


def error_for_http(response: OutboundResponse, *, submit: bool) -> WarehouseError:
    """Our code for an HTTP error answer, from its status and ``error_code`` only.

    A 404 to a submit is ``permission_denied`` (the warehouse is not one the
    principal can use); to a poll or a cancel it names our own statement, so
    it is never ``object_not_found``.
    """
    body: Mapping[str, Any] = {}
    try:
        body = _mapping(json.loads(response.content))
    except (ValueError, UnicodeDecodeError, RecursionError):
        body = {}
    vendor = body.get("error_code")
    status = response.status_code
    if status == 404:
        return WarehouseError(
            _C.PERMISSION_DENIED if submit else _C.UNRECOGNISED_WAREHOUSE_ERROR,
            warehouse=WAREHOUSE,
            vendor_code=vendor,
            http_status=status,
        )
    return error_for_status(status, warehouse=WAREHOUSE, vendor_code=vendor)


def describe_columns(value: Any) -> Tuple[Tuple[str, str], ...]:
    """(name, upper-case type) of each column in ``DESCRIBE ... AS JSON``'s text."""
    if not isinstance(value, str):
        raise _invalid()
    parsed: Any = None
    try:
        parsed = json.loads(value)
    except (ValueError, RecursionError):
        parsed = None
    columns = _mapping(parsed).get("columns")
    if not isinstance(columns, list) or not columns:
        raise _invalid()
    described: List[Tuple[str, str]] = []
    for column in columns:
        column = _mapping(column)
        name = column.get("name")
        kind = column.get("type")
        # The type is an object with a ``name``; a bare name is read too.
        if isinstance(kind, dict):
            kind = kind.get("name")
        if not _fullmatch(_COLUMN_NAME, name) or not _fullmatch(_TYPE_NAME, kind):
            raise _invalid()
        described.append((name, kind.upper()))
    return tuple(described)


# -- the adapter --------------------------------------------------------------


class DatabricksAdapter:
    """One Databricks connection's calls, each made within the caller's Deadline.

    Call it from the warehouse executor's worker thread.  Every request goes
    through a :class:`~.egress.GuardedTransport` built here, whose destination
    check admits exactly the connection's host; ``resolver`` and
    ``network_backend`` are what a test replaces, never the check.
    """

    def __init__(
        self,
        connection: DatabricksConnection,
        secret: DatabricksSecret,
        *,
        resolver: Optional[Resolver] = None,
        network_backend: Optional[httpcore.NetworkBackend] = None,
        monotonic: Optional[Callable[[], float]] = None,
        sleeper: Optional[Sleeper] = None,
    ) -> None:
        if not isinstance(connection, DatabricksConnection) or not isinstance(
            secret, DatabricksSecret
        ):
            raise _internal()
        if secret.host != connection.workspace_host:
            raise _unavailable()
        self.connection = connection
        self._secret = secret
        self._resolver = resolver
        self._network_backend = network_backend
        self._monotonic = monotonic or time.monotonic
        self._sleeper = sleeper
        self._token_lock = threading.Lock()
        #: The access token and when it stops being used, on the monotonic clock.
        self._token: Optional[Tuple[str, float]] = None

    def __repr__(self) -> str:
        return f"DatabricksAdapter(warehouse_id={self.connection.warehouse_id!r})"

    # -- the client -------------------------------------------------------

    def _client(self, deadline: Deadline) -> OutboundClient:
        return OutboundClient(
            deadline,
            warehouse=WAREHOUSE,
            transport=GuardedTransport(
                deadline,
                resolver=self._resolver,
                network_backend=self._network_backend,
                destination_check=exact_host_destination(
                    self.connection.workspace_host
                ),
            ),
        )

    def _url(self, path: str) -> str:
        return "https://" + self.connection.workspace_host + path

    @staticmethod
    def _statement_path(statement_id: str) -> str:
        return STATEMENTS_PATH + "/" + quote(statement_id, safe="")

    @staticmethod
    def _body(response: OutboundResponse) -> Mapping[str, Any]:
        parsed: Any = None
        too_deep = False
        try:
            parsed = response.json()
        except RecursionError:
            # Nested past the parser's depth: not an answer we read.
            too_deep = True
        if too_deep or not isinstance(parsed, dict):
            raise _invalid()
        return parsed

    # -- sign-in ----------------------------------------------------------

    def _basic(self) -> str:
        pair = f"{self._secret.client_id}:{self._secret.client_secret}"
        return "Basic " + base64.b64encode(pair.encode("ascii")).decode("ascii")

    def _forget_token(self) -> None:
        with self._token_lock:
            self._token = None

    def access_token(self, client: OutboundClient) -> str:
        """A bearer token: the one held, or a new one from :data:`TOKEN_PATH`."""
        with self._token_lock:
            held = self._token
        if held is not None and self._monotonic() < held[1]:
            return held[0]
        asked = self._monotonic()
        response = client.request(
            "POST",
            self._url(TOKEN_PATH),
            headers={
                "Authorization": self._basic(),
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
            },
            content=urlencode({"grant_type": GRANT_TYPE, "scope": SCOPE}).encode(
                "ascii"
            ),
        )
        if response.status_code != 200:
            raise self._token_error(response)
        body = self._body(response)
        token = body.get("access_token")
        token_type = body.get("token_type")
        expires_in = _int(body.get("expires_in"))
        if (
            not _fullmatch(_ACCESS_TOKEN, token)
            or not isinstance(token_type, str)
            or token_type.lower() != "bearer"
            or expires_in is None
            or not 0 < expires_in <= MAX_TOKEN_SECONDS
        ):
            raise _invalid()
        with self._token_lock:
            self._token = (token, asked + expires_in - TOKEN_REFRESH_MARGIN_SECONDS)
        return token

    @staticmethod
    def _token_error(response: OutboundResponse) -> WarehouseError:
        """``auth_failed`` for a 400 or 401, from the ``error`` field alone."""
        error: Any = None
        try:
            error = _mapping(json.loads(response.content)).get("error")
        except (ValueError, UnicodeDecodeError, RecursionError):
            error = None
        if response.status_code in (400, 401):
            return WarehouseError(
                _C.AUTH_FAILED,
                warehouse=WAREHOUSE,
                vendor_code=error,
                http_status=response.status_code,
            )
        return error_for_status(
            response.status_code, warehouse=WAREHOUSE, vendor_code=error
        )

    # -- the API ----------------------------------------------------------

    @staticmethod
    def _bearer(token: str) -> Dict[str, str]:
        return {"Authorization": f"Bearer {token}", "Accept": "application/json"}

    def _api_error(self, response: OutboundResponse, *, submit: bool) -> WarehouseError:
        if response.status_code == 401:
            # A token Databricks no longer accepts is not used again.
            self._forget_token()
        return error_for_http(response, submit=submit)

    def _limit(self, deadline: Deadline) -> int:
        """Whole seconds the next statement may run (see Statements)."""
        left = math.floor(deadline.remaining() - LIMIT_MARGIN_SECONDS)
        limit = min(self.connection.query_timeout_seconds, left)
        if limit < MIN_STATEMENT_SECONDS:
            raise WarehouseError(_C.TIME_LIMIT, warehouse=WAREHOUSE)
        return int(limit)

    def submit_body(self, sql: str, wait_seconds: Optional[int]) -> Dict[str, Any]:
        """The submit's body, with exactly these keys.

        ``wait_seconds`` None: answered at once, and the statement continues.
        Otherwise the server waits up to that (at most :data:`WAIT_SECONDS`)
        and cancels the statement if it has not finished.
        """
        if wait_seconds is None:
            wait, on_wait = "0s", "CONTINUE"
        else:
            wait, on_wait = f"{min(WAIT_SECONDS, wait_seconds)}s", "CANCEL"
        return {
            "statement": sql,
            "warehouse_id": self.connection.warehouse_id,
            "format": RESULT_FORMAT,
            "disposition": DISPOSITION,
            "row_limit": ROW_LIMIT,
            "wait_timeout": wait,
            "on_wait_timeout": on_wait,
            "query_tags": [{"key": key, "value": value} for key, value in QUERY_TAGS],
        }

    def _submit(
        self, client: OutboundClient, token: str, body: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        """Send the statement, once."""
        response = client.request(
            "POST",
            self._url(STATEMENTS_PATH),
            headers=self._bearer(token),
            json_body=body,
        )
        if response.status_code != 200:
            raise self._api_error(response, submit=True)
        return self._body(response)

    @staticmethod
    def _statement_id(answer: Mapping[str, Any]) -> str:
        """The submit's statement id, if it passes :data:`STATEMENT_ID`."""
        value = answer.get("statement_id")
        if type(value) is not str or STATEMENT_ID.fullmatch(value) is None:
            raise _invalid()
        return value

    def _poll(
        self, client: OutboundClient, token: str, statement_id: str
    ) -> Optional[Mapping[str, Any]]:
        """One ``GET`` of the statement; None while it is still running."""
        response = client.request(
            "GET",
            self._url(self._statement_path(statement_id)),
            headers=self._bearer(token),
        )
        if response.status_code in STILL_RUNNING_STATUSES:
            return None
        if response.status_code != 200:
            raise self._api_error(response, submit=False)
        return self._body(response)

    def _wait(
        self,
        client: OutboundClient,
        token: str,
        statement_id: str,
        answer: Optional[Mapping[str, Any]],
        statement: Deadline,
    ) -> Mapping[str, Any]:
        """Poll until an answer reports how the statement ended."""
        polls = 0
        while True:
            if answer is not None:
                state = statement_state(answer)
                if state in _ENDED:
                    return answer
                if state not in _PENDING:
                    raise _invalid()
            pause = POLL_PAUSES_SECONDS[min(polls, len(POLL_PAUSES_SECONDS) - 1)]
            polls += 1
            if statement.remaining() <= pause:
                raise WarehouseError(_C.TIME_LIMIT, warehouse=WAREHOUSE)
            statement.sleep(pause, sleeper=self._sleeper)
            answer = self._poll(client, token, statement_id)

    @staticmethod
    def _read(
        answer: Mapping[str, Any], *, waited: bool
    ) -> Tuple[List[str], List[List[Optional[str]]]]:
        state = statement_state(answer)
        if state == "SUCCEEDED":
            return decode_result(answer)
        if state == "FAILED":
            raise error_for_failed(answer)
        if state == "CANCELED":
            # With on_wait_timeout CANCEL, Databricks cancels at our wait.
            raise WarehouseError(
                _C.TIME_LIMIT if waited else _C.CANCELLED, warehouse=WAREHOUSE
            )
        raise _invalid()

    def _cancel(self, token: str, statement_id: str) -> None:
        """Ask Databricks to cancel the statement, once, in its own short budget.

        Best effort: never raises; a failure is logged as a code.
        """
        failure: Optional[WarehouseError] = None
        try:
            with self._client(
                Deadline(CANCEL_SECONDS, clock=self._monotonic)
            ) as client:
                response = client.request(
                    "POST",
                    self._url(self._statement_path(statement_id) + "/cancel"),
                    headers=self._bearer(token),
                )
            if response.status_code != 200:
                failure = error_for_http(response, submit=False)
        except WarehouseError as exc:
            failure = exc
        except Exception:
            failure = _internal()
        if failure is not None:
            log_warehouse_error(sanitised(failure), event="databricks cancel failed")

    def _execute(
        self, sql: str, deadline: Deadline, *, wait: bool
    ) -> Tuple[str, List[str], List[List[Optional[str]]], int]:
        """Run one statement: (statement id, column names, rows, elapsed ms)."""
        # Nothing is sent, not even the sign-in, without the time to run.
        self._limit(deadline)
        statement_id: Optional[str] = None
        token = ""
        ended = False
        failure: Optional[WarehouseError] = None
        names: List[str] = []
        rows: List[List[Optional[str]]] = []
        started = self._monotonic()
        with self._client(deadline) as client:
            try:
                token = self.access_token(client)
                limit = self._limit(deadline)
                statement = Deadline(limit, clock=self._monotonic)
                started = self._monotonic()
                answer = self._submit(
                    client, token, self.submit_body(sql, limit if wait else None)
                )
                statement_id = self._statement_id(answer)
                logger.info(
                    "databricks statement submitted",
                    extra={
                        "statement_id": statement_id,
                        "statement_sha256": hashlib.sha256(
                            sql.encode("utf-8")
                        ).hexdigest(),
                    },
                )
                answer = self._wait(client, token, statement_id, answer, statement)
                ended = True
                names, rows = self._read(answer, waited=wait)
            except WarehouseError as exc:
                failure = exc
        if failure is not None:
            # Still running as far as we know: stop it.
            if statement_id is not None and not ended:
                self._cancel(token, statement_id)
            raise sanitised(failure)
        if statement_id is None:  # unreachable: the block above sets it or raises
            raise _internal()
        elapsed = max(0, int(round((self._monotonic() - started) * 1000)))
        return statement_id, names, rows, elapsed

    # -- operations -------------------------------------------------------

    def run_query(self, query: BuiltQuery, deadline: Deadline) -> QueryResult:
        """Run and read one generated statement, within ``deadline``.

        The runner checks every row's ``session_offset``.
        """
        if not isinstance(query, BuiltQuery) or query.dialect != WAREHOUSE:
            raise _internal()
        statement_id, names, rows, elapsed = self._execute(
            query.sql, deadline, wait=False
        )
        return QueryResult(
            rows=tuple(dict(zip(names, row)) for row in rows),
            statement_handle=statement_id,
            warehouse=self.connection.warehouse_id,
            elapsed_ms=elapsed,
        )

    def check_connection(self, deadline: Deadline) -> ConnectionCheck:
        """Sign in and run a statement that reads no table.

        Proves the secret signs in for the scope, the principal can use the
        warehouse, and the session runs in UTC: anything but ``+00:00`` is
        ``timezone_not_utc``.  A stopped warehouse starts, which Databricks
        bills.
        """
        _, names, rows, _ = self._execute(CONNECTION_TEST_SQL, deadline, wait=True)
        if names != ["session_offset"] or len(rows) != 1:
            raise _invalid()
        if rows[0][0] != UTC_OFFSET:
            raise WarehouseError(_C.TIMEZONE_NOT_UTC, warehouse=WAREHOUSE)
        return ConnectionCheck(
            session_offset=UTC_OFFSET, warehouse=self.connection.warehouse_id
        )

    def table_columns(
        self, table: Tuple[str, ...], deadline: Deadline
    ) -> Tuple[Tuple[str, str], ...]:
        """``DESCRIBE TABLE EXTENDED ... AS JSON``: column names and types.

        The name is rendered by ``render_table`` with the Databricks rules, which
        refuse it (``WarehouseQueryRefused``, ``invalid_identifier``) before
        anything is sent.  Reads metadata only; no data is queried.
        """
        statement = (
            "DESCRIBE TABLE EXTENDED " + render_table(DATABRICKS, table) + " AS JSON"
        )
        _, names, rows, _ = self._execute(statement, deadline, wait=True)
        if len(names) != 1 or len(rows) != 1:
            raise _invalid()
        return describe_columns(rows[0][0])


__all__ = [
    "BLOB_KEYS",
    "CLIENT_ID",
    "CLIENT_SECRET",
    "CONNECTION_TEST_SQL",
    "QUERY_TAGS",
    "SCOPE",
    "SQLSTATE_CODES",
    "STATEMENTS_PATH",
    "STATEMENT_ID",
    "TOKEN_PATH",
    "WAREHOUSE_ID",
    "WORKSPACE_HOST",
    "ConnectionCheck",
    "DatabricksAdapter",
    "DatabricksConnection",
    "DatabricksSecret",
    "QueryResult",
    "decode_result",
    "describe_columns",
    "error_for_failed",
    "error_for_http",
    "statement_state",
    "workspace_host",
]
