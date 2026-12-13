"""The data directory (``RELAY_DATA_DIR``): the documents the relay last got
from the server, so that after a restart it answers from them while the server
cannot be reached.

One file per document, named by its kind, the ruleset's ``schema``, and the
first 16 hex digits of the SHA-256 of the server's URL and the relay's key
(:func:`tag`): a relay restarted against another server, or with another key
(another environment), finds no file of the other's. The name is not the hash
of a key the server would take. There is one ruleset file, of the schema the
relay holds: once a ruleset of the other schema is written, the old one's file
is removed.

Each file holds the document as the server sent it, its ETag and the time the
server last confirmed it (an answer of 200 or 304, on the wall clock), so the
age after a restart is counted from then. A file is written whole or not at
all: a temporary file in the same directory, created exclusively with mode
0600 (``tempfile.mkstemp``), written, flushed to disk and renamed over the old
one. A file is read only when it is a regular file of this user's with mode
0600; any other, or one that cannot be read or holds no valid document, is
ignored with a log line naming it, and the relay starts without it.

The files hold every flag's rules, targeting values included, the values its
split and rules serve, the flags it requires and the values it requires of
them, and the hashes of the environment's keys: keep the directory as you keep
the key.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import stat
import tempfile
from dataclasses import dataclass
from typing import Any, Dict, Optional

from controlvar_relay.forward import MAX_ANSWER_BYTES

logger = logging.getLogger("controlvar_relay")

KEYS = "keys"
RULESET = "ruleset"

#: The largest file the relay reads back: twice the largest answer it reads.
MAX_FILE_BYTES = 2 * MAX_ANSWER_BYTES

#: The start line when RELAY_DATA_DIR is not set.
NOTHING_KEPT = (
    "RELAY_DATA_DIR is not set: the relay keeps nothing on disk, so after a"
    " restart it answers no flag check itself until it reaches the server."
)
#: A file the relay will not use; the log line names it.
FILE_IGNORED = (
    "A file in RELAY_DATA_DIR is not used: it is not a regular file of the"
    " relay's own with mode 0600, or holds no valid document."
)
#: A file the relay could not write or remove; the log line names it.
FILE_NOT_WRITTEN = (
    "A file in RELAY_DATA_DIR could not be written or removed; the relay goes"
    " on with what it holds in memory."
)


def tag(api_url: str, server_key: str) -> str:
    """The first 16 hex digits of sha256(server URL, newline, relay key)."""
    digest = hashlib.sha256(f"{api_url}\n{server_key}".encode("utf-8"))
    return digest.hexdigest()[:16]


@dataclass(frozen=True)
class Stored:
    """One document read back from the directory."""

    document: Dict[str, Any]
    etag: Optional[str]
    #: When the server last confirmed it, in seconds since the epoch.
    confirmed_at: float


class Store:
    """The documents of one relay (one server URL and key) in *directory*."""

    def __init__(self, directory: str, api_url: str, server_key: str) -> None:
        self.directory = directory
        self.tag = tag(api_url, server_key)

    def name(self, kind: str, schema: Optional[int] = None) -> str:
        if schema is None:
            return f"{kind}-{self.tag}.json"
        return f"{kind}-{schema}-{self.tag}.json"

    def write(
        self,
        kind: str,
        schema: Optional[int],
        document: Dict[str, Any],
        etag: Optional[str],
        confirmed_at: float,
    ) -> bool:
        """Replace the file of *kind* whole; whether it was written. A failure
        is logged and the relay goes on: the document is still held in
        memory."""
        name = self.name(kind, schema)
        data = json.dumps(
            {
                "kind": kind,
                "etag": etag,
                "confirmed_at": confirmed_at,
                "document": document,
            },
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        temporary = None
        try:
            fd, temporary = tempfile.mkstemp(dir=self.directory, prefix=f".{kind}-")
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, os.path.join(self.directory, name))
            temporary = None
            return True
        except OSError as exc:
            logger.warning("%s (%s, %s)", FILE_NOT_WRITTEN, name, type(exc).__name__)
            return False
        finally:
            if temporary is not None:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass

    def present(self, kind: str, schema: Optional[int] = None) -> bool:
        """Whether there is a file of *kind* (and *schema*), usable or not.
        A link counts: it is not followed."""
        try:
            os.lstat(os.path.join(self.directory, self.name(kind, schema)))
        except FileNotFoundError:
            return False
        except OSError:
            return True
        return True

    def read(self, kind: str, schema: Optional[int] = None) -> Optional[Stored]:
        """The file of *kind*, or None when there is none or it is not used."""
        name = self.name(kind, schema)
        path = os.path.join(self.directory, name)
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return None
        except OSError:
            logger.warning("%s (%s)", FILE_IGNORED, name)
            return None
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_size > MAX_FILE_BYTES
            ):
                logger.warning("%s (%s)", FILE_IGNORED, name)
                return None
            with os.fdopen(fd, "rb") as handle:
                fd = -1
                raw = handle.read(MAX_FILE_BYTES + 1)
        except OSError:
            logger.warning("%s (%s)", FILE_IGNORED, name)
            return None
        finally:
            if fd != -1:
                os.close(fd)
        stored = _parse(raw, kind)
        if stored is None:
            logger.warning("%s (%s)", FILE_IGNORED, name)
        return stored

    def delete(self, kind: str, except_schema: Optional[int] = None) -> None:
        """Remove every file of *kind* of this relay's, whatever its schema,
        except *except_schema*'s when that is given."""
        suffix = f"-{self.tag}.json"
        kept = None if except_schema is None else self.name(kind, except_schema)
        try:
            names = os.listdir(self.directory)
        except OSError:
            return
        for name in names:
            if name.startswith(f"{kind}-") and name.endswith(suffix) and name != kept:
                try:
                    os.unlink(os.path.join(self.directory, name))
                except OSError:
                    logger.warning("%s (%s)", FILE_NOT_WRITTEN, name)


def _parse(raw: bytes, kind: str) -> Optional[Stored]:
    if len(raw) > MAX_FILE_BYTES:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or data.get("kind") != kind:
        return None
    etag = data.get("etag")
    confirmed_at = data.get("confirmed_at")
    document = data.get("document")
    if (
        (etag is not None and not isinstance(etag, str))
        or isinstance(confirmed_at, bool)
        or not isinstance(confirmed_at, (int, float))
        or not math.isfinite(confirmed_at)
        or not isinstance(document, dict)
    ):
        return None
    return Stored(document=document, etag=etag, confirmed_at=float(confirmed_at))
