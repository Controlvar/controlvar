"""The relay's polls of the server: its key list and its ruleset.

Every cycle asks ``GET /api/v1/sdk/relay/keys`` and then
``GET /api/v1/sdk/ruleset?schema=2``, each with the ``If-None-Match`` of the
document the relay holds, with only the relay's own key
(``CONTROLVAR_SERVER_KEY``) and the ``Host`` of the settings; the key list's
poll has no query string. A cycle succeeds only when both answer 200 or 304.
Polls never run on a request's path: a request is answered from what the relay
holds at that moment.

The relay acts on the ``schema`` of the body it gets, never on the one it
asked for. A server older than 0.51.0 ignores ``?schema=2`` and answers schema
1, which ``controlvar.evaluator`` reads; a newer one answers schema 2, which
:mod:`controlvar_relay.schema2` reads. A body of another schema than the one
held replaces it, either way (a server upgraded, or rolled back), and the
change is logged once, with the two schemas. The data directory then holds the
new schema's file only.

When the next cycle runs (the Python SDK's local evaluation does the same):

=========================================  =================================  ==========
What the cycle got                         What the relay holds               Next poll
=========================================  =================================  ==========
200 / 304 from both                        the documents, confirmed now       the interval, +/-10%
5xx, no answer, invalid, or a key list    what it held                       backoff
too large
429                                        what it held                       ``Retry-After``, at least the interval, at most 10 minutes
400 ``Invalid host header``                what it held                       backoff
401 / 403 / 404 on either                  nothing: both dropped, files too   10 minutes
a ruleset in a format it does not read,    the key list only                  10 minutes
422 to the ruleset's poll, or a ruleset
too large
=========================================  =================================  ==========

The status picks the row for an answer whose body the relay could not read,
too. Only on a 200 does the reason matter: a body longer than the relay reads
(8 MiB) is "too large", one compressed in a way it does not read is
"invalid", and one it could not read for any other reason (cut short, or
compressed data that is not valid) is "no answer".

The backoff after *n* failures in a row is ``min(interval * 2 ** (n - 1),
300)`` seconds, exact; a success resets it. ``last_error`` is one of the fixed
sentences below, never text from the server or an exception, so it never
holds the server's URL or a key.

The clock (monotonic for ages, wall for what is written down) and the jitter
are passed in, so a test drives :meth:`Poller.poll_once` without waiting.
"""

from __future__ import annotations

import email.utils
import json
import logging
import math
import random
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

import httpx
from controlvar.evaluator import (
    RULESET_SCHEMA,
    IndexedRuleset,
    index_ruleset,
    is_supported_format,
)

from controlvar_relay import forward, schema2
from controlvar_relay.settings import POLL_HOST_REFUSED, Settings
from controlvar_relay.store import FILE_IGNORED, KEYS, RULESET, Store

logger = logging.getLogger("controlvar_relay")

KEYS_PATH = "/api/v1/sdk/relay/keys"
RULESET_PATH = "/api/v1/sdk/ruleset"
#: The ruleset poll's query: the newest format the relay reads.
RULESET_QUERY = "schema=2"
#: The ruleset formats the relay reads, by ``schema``.
FORMATS_READ = (RULESET_SCHEMA, schema2.SCHEMA)
#: The one line a change of the held ruleset's schema logs: the new schema,
#: then the one held before (``none`` when none was).
SCHEMA_CHANGED = "ruleset schema %d, was %s"

#: Longest wait between polls while the server is failing.
MAX_BACKOFF_SECONDS = 300.0
#: Wait after the server refused the relay's key, has no route the relay
#: polls, or sent a ruleset format the relay does not read.
REFUSED_RETRY_SECONDS = 600.0
#: The exponent of the backoff stops growing here; the wait is capped anyway.
_MAX_DOUBLINGS = 32
#: An ETag the relay keeps: printable ASCII, this long at most.
_MAX_ETAG = 200
#: The one answer body the relay reads the server's ``detail`` from.
INVALID_HOST = "Invalid host header"

#: ``last_error``: fixed sentences only.
KEY_REFUSED_401 = (
    "The Controlvar server does not accept CONTROLVAR_SERVER_KEY (401):"
    " it is unknown, revoked or expired, or its owner is inactive."
)
KEY_REFUSED_403 = (
    "The Controlvar server refused CONTROLVAR_SERVER_KEY (403): it needs the"
    " sdk:ruleset scope and an owner who can change feature flags."
)
SERVER_TOO_OLD = (
    "The Controlvar server answered 404 to the relay's poll: the flag relay"
    " needs Controlvar 0.50.0 or later."
)
RULESET_FORMAT = (
    "The Controlvar server sent a ruleset in a format this relay does not read:"
    " upgrade the relay."
)
POLL_RATE_LIMITED = (
    "The Controlvar server answered 429 to the relay's poll: the relay waits"
    " for its Retry-After."
)
POLL_UNREACHABLE = "The relay could not reach the Controlvar server."
POLL_NO_ANSWER = "The Controlvar server did not answer the relay's poll in time."
POLL_ERROR_STATUS = "The Controlvar server answered the relay's poll with an error."
POLL_INVALID = (
    "The Controlvar server's answer to the relay's poll is not a valid document."
)
POLL_TOO_LARGE = (
    "The Controlvar server's answer to the relay's poll is larger than the relay reads."
)
POLL_FAILED = "The relay's poll failed before it had an answer."

_HASH = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class Clock:
    """Where the relay reads the time: monotonic for ages, wall for what it
    writes down and for key expiry."""

    monotonic: Callable[[], float] = time.monotonic
    wall: Callable[[], float] = time.time


@dataclass(frozen=True)
class KeyList:
    """The server's key list: each key's SHA-256 hex and its expiry."""

    environment: str
    version: str
    #: hash -> expiry in seconds since the epoch, or None for no expiry.
    expires: Dict[str, Optional[float]]


@dataclass(frozen=True)
class Held:
    """A document the relay holds."""

    #: The document as the server sent it.
    document: Dict[str, Any]
    #: What the relay reads from it: a :class:`KeyList`, or a ruleset (an
    #: IndexedRuleset for schema 1, a :class:`schema2.Ruleset2` for schema 2).
    value: Any
    etag: Optional[str]
    #: When the server last confirmed it, wall clock and monotonic.
    confirmed_at: float
    confirmed_monotonic: float

    def age(self, clock: Clock) -> float:
        return clock.monotonic() - self.confirmed_monotonic


def parse_utc(text: Any) -> Optional[float]:
    """``2026-12-01T00:00:00.000000Z`` in seconds since the epoch, or None."""
    if not isinstance(text, str) or not text.endswith("Z") or len(text) > 40:
        return None
    try:
        moment = datetime.fromisoformat(text[:-1])
    except ValueError:
        return None
    if moment.tzinfo is not None:
        return None
    return moment.replace(tzinfo=timezone.utc).timestamp()


def parse_keys(document: Any) -> Optional[KeyList]:
    """The key list in *document*, or None when it is not one."""
    if not isinstance(document, dict):
        return None
    environment = document.get("environment")
    version = document.get("version")
    entries = document.get("keys")
    if (
        not isinstance(environment, str)
        or not environment
        or not isinstance(version, str)
        or not isinstance(entries, list)
    ):
        return None
    expires: Dict[str, Optional[float]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            return None
        key_hash, expires_at = entry.get("hash"), entry.get("expires_at")
        if not isinstance(key_hash, str) or not _HASH.fullmatch(key_hash):
            return None
        if expires_at is None:
            expires[key_hash] = None
            continue
        moment = parse_utc(expires_at)
        if moment is None:
            return None
        expires[key_hash] = moment
    return KeyList(environment, version, expires)


def ruleset_format(document: Any) -> Optional[int]:
    """The ``schema`` of a ruleset body in a format the relay reads, or None."""
    if is_supported_format(document):
        return RULESET_SCHEMA
    if schema2.is_supported_format(document):
        return schema2.SCHEMA
    return None


def parse_ruleset(document: Any) -> Optional[Union[IndexedRuleset, schema2.Ruleset2]]:
    """The ruleset in *document*, read by its own ``schema``, or None when it
    is not a valid one (:func:`ruleset_format` tells a format the relay does
    not read from a malformed document)."""
    schema = ruleset_format(document)
    if schema == RULESET_SCHEMA:
        return index_ruleset(document)
    if schema == schema2.SCHEMA:
        return schema2.index_ruleset(document)
    return None


def _etag(value: Optional[str]) -> Optional[str]:
    if (
        isinstance(value, str)
        and 0 < len(value) <= _MAX_ETAG
        and all(0x20 <= ord(c) <= 0x7E for c in value)
    ):
        return value
    return None


def retry_after(header: Optional[str], now: float) -> Optional[float]:
    """Seconds a ``Retry-After`` asks for (a number or an HTTP date), or None."""
    if not header:
        return None
    try:
        seconds = float(header.strip())
    except ValueError:
        seconds = None
    if seconds is not None:
        return max(seconds, 0.0) if math.isfinite(seconds) else None
    try:
        when = email.utils.parsedate_to_datetime(header)
    except (TypeError, ValueError, IndexError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(when.timestamp() - now, 0.0)


class Poller:
    """The documents the relay holds, and the polls that keep them."""

    def __init__(
        self,
        settings: Settings,
        transport: httpx.AsyncBaseTransport,
        store: Optional[Store] = None,
        clock: Optional[Clock] = None,
        uniform: Optional[Callable[[float, float], float]] = None,
    ) -> None:
        self.settings = settings
        self.transport = transport
        self.store = store
        self.clock = clock or Clock()
        self._uniform = uniform or random.uniform
        self._interval = settings.refresh_interval_seconds
        self.keys: Optional[Held] = None
        self.ruleset: Optional[Held] = None
        self.last_error: Optional[str] = None
        #: Whether the last cycle succeeded (False before the first).
        self.last_cycle_ok = False
        #: When a cycle last succeeded, wall clock.
        self.last_refresh_at: Optional[float] = None
        self._failures = 0
        if store is not None:
            self._load()

    # ------------------------------------------------------------------ state

    def usable(
        self,
    ) -> Optional[Tuple[Union[IndexedRuleset, schema2.Ruleset2], KeyList]]:
        """The ruleset and key list to answer from, or None: one is not held,
        or one is older than ``RELAY_MAX_STALE_SECONDS``."""
        keys, ruleset = self.keys, self.ruleset
        if keys is None or ruleset is None:
            return None
        limit = self.settings.max_stale_seconds
        if limit is not None and (
            keys.age(self.clock) > limit or ruleset.age(self.clock) > limit
        ):
            return None
        return ruleset.value, keys.value

    def _load(self) -> None:
        """The documents in the data directory, each with its stored age.

        The ruleset's file is named by its schema. When there are files of
        both schemas, the one the server confirmed later is held and the
        other removed; when either is not usable, neither is held (and the
        next ruleset taken removes the other)."""
        assert self.store is not None
        now, now_monotonic = self.clock.wall(), self.clock.monotonic()
        keys = self._stored(KEYS, None, now, now_monotonic)
        if keys is not None:
            self._hold(KEYS, keys)
        found = [
            (schema, self._stored(RULESET, schema, now, now_monotonic))
            for schema in FORMATS_READ
            if self.store.present(RULESET, schema)
        ]
        if not found or any(held is None for _, held in found):
            return
        if len(found) == 2:
            (_, first), (_, second) = found
            if first.confirmed_at == second.confirmed_at:
                return
            found = [max(found, key=lambda pair: pair[1].confirmed_at)]
        schema, held = found[0]
        self._hold(RULESET, held)
        self.store.delete(RULESET, except_schema=schema)

    def _stored(
        self, kind: str, schema: Optional[int], now: float, now_monotonic: float
    ) -> Optional[Held]:
        """The document in the file of *kind* (and *schema*), or None: no
        file, or one the relay does not use (logged by name)."""
        assert self.store is not None
        stored = self.store.read(kind, schema)
        if stored is None:
            return None
        value = self._value(kind, stored.document)
        # A time still to come would make the document never age; a file
        # holds the schema its name says.
        if (
            value is None
            or stored.confirmed_at > now
            or (kind == RULESET and value.schema != schema)
        ):
            logger.warning("%s (%s)", FILE_IGNORED, self.store.name(kind, schema))
            return None
        return Held(
            document=stored.document,
            value=value,
            etag=_etag(stored.etag),
            confirmed_at=stored.confirmed_at,
            confirmed_monotonic=now_monotonic - (now - stored.confirmed_at),
        )

    def _value(self, kind: str, document: Any) -> Any:
        if kind == KEYS:
            return parse_keys(document)
        return parse_ruleset(document)

    def _held(self, kind: str) -> Optional[Held]:
        return self.keys if kind == KEYS else self.ruleset

    def _hold(self, kind: str, held: Optional[Held]) -> None:
        if kind == KEYS:
            self.keys = held
        else:
            self.ruleset = held

    def _write(self, kind: str, held: Held) -> None:
        """The file of *held*; for a ruleset, once it is written, the other
        schema's file is removed."""
        if self.store is None:
            return
        schema = held.value.schema if kind == RULESET else None
        written = self.store.write(
            kind, schema, held.document, held.etag, held.confirmed_at
        )
        if written and kind == RULESET:
            self.store.delete(RULESET, except_schema=schema)

    def _drop(self, kinds: Tuple[str, ...]) -> None:
        for kind in kinds:
            self._hold(kind, None)
            if self.store is not None:
                self.store.delete(kind)

    # ------------------------------------------------------------------ polls

    async def cycle(self) -> float:
        """:meth:`poll_once`, which never raises: an unexpected error is a
        failed cycle, logged by its class name only."""
        try:
            return await self.poll_once()
        except Exception as exc:
            logger.warning("poll: %s", type(exc).__name__)
            self.last_cycle_ok = False
            return self._transient(POLL_FAILED)

    async def poll_once(self) -> float:
        """One cycle: the key list, then the ruleset. Returns the seconds
        until the next one."""
        for kind in (KEYS, RULESET):
            delay = await self._poll(kind)
            if delay is not None:
                self.last_cycle_ok = False
                return delay
        return self._succeeded()

    def _request(
        self, path: str, held: Optional[Held], query: str = ""
    ) -> httpx.Request:
        headers: List[forward.Header] = [
            (b"host", self.settings.server_host.encode("ascii")),
            (b"x-api-key", self.settings.server_key.encode("ascii")),
            (b"accept", b"application/json"),
        ]
        if held is not None and held.etag:
            headers.append((b"if-none-match", held.etag.encode("ascii")))
        return httpx.Request(
            "GET",
            httpx.URL(self.settings.api_url + path + (f"?{query}" if query else "")),
            headers=headers,
            extensions={
                "timeout": httpx.Timeout(self.settings.timeout_seconds).as_dict()
            },
        )

    async def _poll(self, kind: str) -> Optional[float]:
        """One poll: None when it answered 200 or 304 with a document the
        relay holds now, else the delay its failure asks for."""
        path = KEYS_PATH if kind == KEYS else RULESET_PATH
        held = self._held(kind)
        request = self._request(path, held, RULESET_QUERY if kind == RULESET else "")
        too_large = False
        # Why the body was not read, and the sentence for a 200.
        unread: Optional[Tuple[str, str]] = None
        try:
            response = await self.transport.handle_async_request(request)
            response.request = request
            # The status decides, as for any answer, whether its body was read
            # or not; why it was not matters only on a 200, whose body is the
            # document.
            try:
                content = await forward.read_capped(response)
            except forward.AnswerTooLarge:
                content, too_large = b"", True
            except forward.AnswerCoding:
                content, unread = b"", ("compressed", POLL_INVALID)
            except httpx.HTTPError as exc:
                content, unread = b"", (type(exc).__name__, POLL_NO_ANSWER)
            finally:
                await response.aclose()
        except forward.NOTHING_SENT as exc:
            return self._failed(path, type(exc).__name__, POLL_UNREACHABLE)
        except httpx.HTTPError as exc:
            return self._failed(path, type(exc).__name__, POLL_NO_ANSWER)

        status = response.status_code
        if status == 200 and unread is not None:
            return self._failed(path, *unread)
        if status == 200 and too_large:
            if kind == RULESET:
                # The server's ruleset now is not one the relay can read, so
                # the one it holds is not the server's: hold none.
                logger.warning("poll GET %s: too large", path)
                return self._refused(POLL_TOO_LARGE, (RULESET,))
            return self._failed(path, "too large", POLL_TOO_LARGE)
        if status == 200:
            return self._take(kind, path, response, content)
        if status == 304 and held is not None:
            self._confirm(kind, held)
            return None
        if status in (401, 403):
            logger.warning("poll GET %s: %d", path, status)
            return self._refused(
                KEY_REFUSED_401 if status == 401 else KEY_REFUSED_403, (KEYS, RULESET)
            )
        if status == 404:
            logger.warning("poll GET %s: %d", path, status)
            return self._refused(SERVER_TOO_OLD, (KEYS, RULESET))
        if status == 422 and kind == RULESET:
            # No server refuses the query (0.51.0 takes it, older ones ignore
            # it); one that did would never send another ruleset, so the
            # relay holds none rather than its last one.
            logger.warning("poll GET %s: %d", path, status)
            return self._refused(RULESET_FORMAT, (RULESET,))
        if status == 429:
            logger.warning("poll GET %s: %d", path, status)
            self.last_error = POLL_RATE_LIMITED
            wait = retry_after(response.headers.get("retry-after"), self.clock.wall())
            # A floor, as in the SDK; never past the wait after a refusal.
            if wait is not None:
                wait = min(wait, REFUSED_RETRY_SECONDS)
            return max(wait if wait is not None else self._interval, self._interval)
        if status == 400 and _invalid_host(content):
            return self._failed(path, str(status), POLL_HOST_REFUSED)
        if status == 304:
            return self._failed(path, str(status), POLL_INVALID)
        return self._failed(path, str(status), POLL_ERROR_STATUS)

    def _take(
        self, kind: str, path: str, response: httpx.Response, content: bytes
    ) -> Optional[float]:
        try:
            document = json.loads(content.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            return self._failed(path, "invalid", POLL_INVALID)
        if kind == RULESET and ruleset_format(document) is None:
            logger.warning(
                "poll GET %s: a ruleset format the relay does not read", path
            )
            return self._refused(RULESET_FORMAT, (RULESET,))
        value = self._value(kind, document)
        if value is None:
            return self._failed(path, "invalid", POLL_INVALID)
        etag = _etag(response.headers.get("etag")) or _etag(f'"{value.version}"')
        held = Held(
            document=document,
            value=value,
            etag=etag,
            confirmed_at=self.clock.wall(),
            confirmed_monotonic=self.clock.monotonic(),
        )
        if kind == RULESET:
            before = self.ruleset.value.schema if self.ruleset is not None else None
            if before != value.schema:
                logger.warning(
                    SCHEMA_CHANGED, value.schema, "none" if before is None else before
                )
        self._hold(kind, held)
        self._write(kind, held)
        return None

    def _confirm(self, kind: str, held: Held) -> None:
        """A 304: the document is the server's still, as of now."""
        confirmed = Held(
            document=held.document,
            value=held.value,
            etag=held.etag,
            confirmed_at=self.clock.wall(),
            confirmed_monotonic=self.clock.monotonic(),
        )
        self._hold(kind, confirmed)
        self._write(kind, confirmed)

    # --------------------------------------------------------------- outcomes

    def _succeeded(self) -> float:
        self._failures = 0
        self.last_error = None
        self.last_cycle_ok = True
        self.last_refresh_at = self.clock.wall()
        return self._interval * self._uniform(0.9, 1.1)

    def _failed(self, path: str, what: str, sentence: str) -> float:
        logger.warning("poll GET %s: %s", path, what)
        return self._transient(sentence)

    def _transient(self, sentence: str) -> float:
        """A failure that may pass: keep what is held, back off."""
        self._failures += 1
        self.last_error = sentence
        doublings = min(self._failures - 1, _MAX_DOUBLINGS)
        return min(self._interval * 2**doublings, MAX_BACKOFF_SECONDS)

    def _refused(self, sentence: str, kinds: Tuple[str, ...]) -> float:
        """The server refused: drop *kinds* and their files, wait 10 minutes."""
        self._drop(kinds)
        self._failures = 0
        self.last_error = sentence
        return REFUSED_RETRY_SECONDS


def _invalid_host(content: bytes) -> bool:
    """Whether a 400's body is the server's host refusal. Only a short body is
    read, and only compared."""
    if len(content) > 200:
        return False
    try:
        body = json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return False
    return isinstance(body, dict) and body.get("detail") == INVALID_HOST
