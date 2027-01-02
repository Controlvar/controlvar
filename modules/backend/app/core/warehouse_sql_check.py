"""Checks a metric's SQL in a process of its own, which is stopped at a limit.

What a parser needs for a text cannot be known before it reads it, and no other
thread of its process may run meanwhile.  So the API never parses an author's
SQL itself.  It starts a fresh process for each check
(:mod:`modules.backend.app.core.warehouse_sql_child`), which bounds its own CPU
time and memory, and stops it if it is still there after :data:`CHILD_SECONDS`.

* **One at a time.**  Each API process runs one check.  Others wait up to
  :data:`WAIT_SECONDS`, at most :data:`MAX_WAITING` of them.
* **An allowance for each user**: :data:`ALLOWANCE_CPU_SECONDS` of CPU time used
  by their checks in :data:`ALLOWANCE_WINDOW_SECONDS`.  Waiting does not count.
  The count is kept in this process's memory: with several API processes a user
  has that much in each, and a restart forgets it.
* **Nothing secret in the child.**  Its environment is ``PATH`` and
  ``PYTHONPATH`` and it inherits no open file.  No log line holds the SQL.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import selectors
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Final, Iterator, NamedTuple, Optional, Sequence

from sqlalchemy.orm import Session

from modules.backend.app.core.warehouse_sql_types import (
    ALL_SENTENCES,
    EXIT_OUT_OF_MEMORY,
    GATE_VERSION,
    MAX_NORMALIZED_CHARS,
    MAX_SQL_CHARS,
    REFUSALS,
    CheckedMetricSql,
    MetricSqlRefused,
    SqlCheckFailed,
    SqlMetricType,
)

logger = logging.getLogger(__name__)

#: From the start of the child, which is after the wait for the slot.
CHILD_SECONDS: Final = 10.0
WAIT_SECONDS: Final = 5.0
MAX_WAITING: Final = 4
ALLOWANCE_CPU_SECONDS: Final = 60.0
ALLOWANCE_WINDOW_SECONDS: Final = 600.0
#: The longest answer is a text of 60,000 characters and the names in it.
MAX_ANSWER_BYTES: Final = 1024 * 1024

CHILD_MODULE: Final = "modules.backend.app.core.warehouse_sql_child"
#: -P: import nothing from the working directory.  -B: write no .pyc file.
CHILD_COMMAND: Final = (sys.executable, "-P", "-B", "-m", CHILD_MODULE)
#: How a child ends at its CPU or its memory limit.
_AT_A_LIMIT: Final = {-signal.SIGXCPU, -signal.SIGKILL, EXIT_OUT_OF_MEMORY}


class _Ended(NamedTuple):
    output: bytes
    #: As ``subprocess`` gives it: a signal is negative.
    exit_status: int
    #: It was still there at the deadline, or its answer was too long.
    stopped: bool
    cpu_seconds: float


class SqlChecker:
    """The checks of one API process: :data:`sql_checker` is the one to use.

    ``command`` is for tests.  Nothing in a request reaches it.
    """

    def __init__(
        self,
        command: Sequence[str] = CHILD_COMMAND,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._command = command
        self._clock = clock
        self._slot = threading.Lock()
        self._lock = threading.Lock()  # guards the two below
        self._waiting = 0
        self._used: deque[tuple[float, str, float]] = deque()

    def check(
        self,
        sql: str,
        dialect: str,
        metric_type: SqlMetricType,
        *,
        user_id: str,
        session: Optional[Session],
        stored: bool = False,
    ) -> CheckedMetricSql:
        """Check the SQL an author wrote or, if ``stored``, a stored text again.

        Raises :class:`MetricSqlRefused` for SQL that is refused, and
        :class:`SqlCheckFailed` when there is no verdict.

        **What the caller must do.**  This can take ``WAIT_SECONDS +
        CHILD_SECONDS``.  So call it in a worker thread, with no database
        connection held: read what you need, end the transaction (``commit`` or
        ``rollback``), call, then begin another.  Pass the session you have, or
        None if you have none.  A call on the event loop, or with a session in a
        transaction, is a ``RuntimeError``, which the caller's own test meets.
        """
        _refuse_a_caller_that_would_block(session)
        limit = MAX_NORMALIZED_CHARS if stored else MAX_SQL_CHARS
        request = {
            "operation": "recheck" if stored else "check",
            "sql": sql[: limit + 1],  # One over the limit is refused as too long.
            "dialect": dialect,
            "metric_type": metric_type,
        }
        self._refuse_if_used_up(user_id)
        with self._the_slot():
            # Again: the user's earlier checks may have ended while this waited.
            self._refuse_if_used_up(user_id)
            ended = _run_child(self._command, json.dumps(request).encode())
            with self._lock:
                self._used.append((self._clock(), user_id, ended.cpu_seconds))
        return _result(ended, dialect)

    def _refuse_if_used_up(self, user_id: str) -> None:
        with self._lock:
            start = self._clock() - ALLOWANCE_WINDOW_SECONDS
            while self._used and self._used[0][0] <= start:
                self._used.popleft()
            used = sum(cpu for _, user, cpu in self._used if user == user_id)
        if used >= ALLOWANCE_CPU_SECONDS:
            raise SqlCheckFailed("sql_check_allowance")

    @contextmanager
    def _the_slot(self) -> Iterator[None]:
        if not self._slot.acquire(blocking=False):
            with self._lock:
                if self._waiting >= MAX_WAITING:
                    raise SqlCheckFailed("sql_check_busy")
                self._waiting += 1
            try:
                if not self._slot.acquire(timeout=WAIT_SECONDS):
                    raise SqlCheckFailed("sql_check_busy")
            finally:
                with self._lock:
                    self._waiting -= 1
        try:
            yield
        finally:
            self._slot.release()


#: This API process's checker.
sql_checker: Final = SqlChecker()


def _refuse_a_caller_that_would_block(session: Optional[Session]) -> None:
    if session is not None and session.in_transaction():
        raise RuntimeError("end the database transaction before checking SQL")
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    raise RuntimeError("check SQL in a worker thread, not on the event loop")


def _child_environment() -> dict[str, str]:
    """All the child is given.  The API's own environment holds its secrets."""
    root = str(Path(__file__).resolve().parents[4])
    return {"PATH": os.environ.get("PATH", os.defpath), "PYTHONPATH": root}


def _run_child(command: Sequence[str], request: bytes) -> _Ended:
    """Start a child, give it the request, and return once it has ended."""
    deadline = time.monotonic() + CHILD_SECONDS
    try:
        child = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,  # A traceback may quote the SQL.
            env=_child_environment(),
            bufsize=0,
        )
    except OSError:  # The system starts no more processes, or has no memory.
        return _Ended(b"", 127, False, 0.0)
    reaped = None
    try:
        output = _exchange(child, request, deadline)
        if len(output) <= MAX_ANSWER_BYTES:
            reaped = _reap(child.pid, deadline)
    finally:  # No child stays, whatever happened above.
        if stopped := reaped is None:
            os.kill(child.pid, signal.SIGKILL)
            reaped = os.wait4(child.pid, 0)
        child.returncode = os.waitstatus_to_exitcode(reaped[1])
        for pipe in (child.stdin, child.stdout):
            pipe.close()  # type: ignore[union-attr]
    cpu_seconds = reaped[2].ru_utime + reaped[2].ru_stime
    return _Ended(output, child.returncode, stopped, cpu_seconds)


def _exchange(child: subprocess.Popen[bytes], request: bytes, deadline: float) -> bytes:
    """Write the request and read the answer, up to the deadline or the limit.

    Both pipes at once: a request can be larger than a pipe holds.
    """
    assert child.stdin is not None and child.stdout is not None
    unsent, output = memoryview(request), b""
    os.set_blocking(child.stdin.fileno(), False)
    with selectors.DefaultSelector() as pipes:
        pipes.register(child.stdin, selectors.EVENT_WRITE)
        pipes.register(child.stdout, selectors.EVENT_READ)
        while (left := deadline - time.monotonic()) > 0:
            for key, _ in pipes.select(left):
                if key.fileobj is child.stdin:
                    try:
                        unsent = unsent[os.write(key.fd, unsent) :]
                    except BrokenPipeError:  # It has ended.  Its status says how.
                        unsent = unsent[:0]
                    if not unsent:
                        pipes.unregister(child.stdin)
                        child.stdin.close()
                    continue
                part = os.read(key.fd, 65536)
                output += part
                if not part or len(output) > MAX_ANSWER_BYTES:
                    return output
    return output


def _reap(pid: int, deadline: float) -> Optional[tuple[int, int, Any]]:
    """Wait for a child that closed its stdout; None if it goes on running.

    ``wait4`` and not ``Popen.wait``, because it gives the CPU time it used.
    """
    while not (reaped := os.wait4(pid, os.WNOHANG))[0]:
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.002)
    return reaped


def _result(ended: _Ended, dialect: str) -> CheckedMetricSql:
    """What the child's end and its output mean: a result, or an error raised."""
    code = "internal"
    if len(ended.output) <= MAX_ANSWER_BYTES:
        if ended.stopped or ended.exit_status in _AT_A_LIMIT:
            code = "sql_check_stopped"
        elif ended.exit_status == 0:
            answer = _read_answer(ended.output, dialect)
            if isinstance(answer, MetricSqlRefused):
                raise answer
            if answer is not None:
                return answer
    # A user can cause a stop.  Numbers only: the output may hold the SQL.
    logger.log(
        logging.WARNING if code == "sql_check_stopped" else logging.ERROR,
        "no answer from the process that checks a metric's SQL (%s): "
        "exit status %d, %.1f s of CPU, %d bytes read",
        *(code, ended.exit_status, ended.cpu_seconds, len(ended.output)),
    )
    raise SqlCheckFailed(code)


def _read_answer(
    output: bytes, dialect: str
) -> CheckedMetricSql | MetricSqlRefused | None:
    """The child's answer, or None for anything that is not a whole one."""
    try:
        said = json.loads(output)
        if "refused" in said:
            refused = said["refused"]
            known = refused["reason"] in REFUSALS
            ours = refused["sentence"] in ALL_SENTENCES
            return MetricSqlRefused(**refused) if known and ours else None
        found = said["checked"]
        tables = found["tables"]
        if found["gate_version"] != GATE_VERSION or not all(
            isinstance(parts, list) and all(isinstance(part, str) for part in parts)
            for parts in tables
        ):
            return None
        answer = CheckedMetricSql(**{**found, "tables": frozenset(map(tuple, tables))})
        whole = hashlib.sha256(answer.normalized.encode()).hexdigest() == answer.sha256
        return answer if whole and answer.dialect == dialect else None
    except (AttributeError, KeyError, RecursionError, TypeError, ValueError):
        return None
