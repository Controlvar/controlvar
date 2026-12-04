"""The relay's reports: how many flag checks it answered itself.

The server counts every evaluation it answers, and safety monitoring divides
the errors applications report by that count. A check the relay answers never
reaches the server, so every :data:`FLUSH_INTERVAL_SECONDS`, and once more when
it stops, the relay sends ``POST /api/v1/tracking/evaluations`` with the
per-flag counts and enabled counts of the checks it answered from its
ruleset, under its own key. Checks it forwarded are not counted: the server
counted them.

Within the server's limits (backend/app/api/v1/endpoints/flag_evaluations.py):
at most :data:`MAX_ENTRIES` entries a request, a count of at most
:data:`MAX_COUNT` an entry, a window of at most :data:`MAX_WINDOW_SECONDS`.
Each request is sent once and never again; what the server did not record is
counted by its answer's ``code`` (``ceiling``, ``environment``,
``unknown_flag``), and what never reached it as ``failed``. A relay whose key
is not a production key gets every count back as ``environment``: the server
records evaluations in production only.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional

import httpx

from controlvar_relay import forward
from controlvar_relay.polls import Clock
from controlvar_relay.settings import Settings

logger = logging.getLogger("controlvar_relay")

EVALUATIONS_PATH = "/api/v1/tracking/evaluations"
#: How often the counts are sent.
FLUSH_INTERVAL_SECONDS = 60.0
#: The server's limits on one report.
MAX_ENTRIES = 1000
MAX_COUNT = 1_000_000
MAX_WINDOW_SECONDS = 600.0
#: The ``code`` of each count the server did not record.
CODES = ("ceiling", "environment", "unknown_flag")


class Reporter:
    """The counts of the checks the relay answered, and what became of them."""

    def __init__(
        self,
        settings: Settings,
        transport: httpx.AsyncBaseTransport,
        clock: Optional[Clock] = None,
    ) -> None:
        self.settings = settings
        self.transport = transport
        self.clock = clock or Clock()
        self._tallies: Dict[str, List[int]] = {}
        self._window_start: Optional[float] = None
        #: Evaluations recorded, not recorded by code, and never delivered.
        self.totals: Dict[str, int] = {
            "accepted": 0,
            **dict.fromkeys(CODES, 0),
            "failed": 0,
        }

    def count(self, answers: Mapping[str, bool]) -> None:
        """One check answered locally: each flag's answer."""
        if not answers:
            return
        if self._window_start is None:
            self._window_start = self.clock.wall()
        for key, enabled in answers.items():
            tally = self._tallies.setdefault(key, [0, 0])
            tally[0] += 1
            if enabled:
                tally[1] += 1

    def entries(self) -> List[Dict[str, Any]]:
        """The counts since the last flush as report entries, and a new
        window: the counts are taken whatever happens to them next."""
        tallies, self._tallies = self._tallies, {}
        started, self._window_start = self._window_start, None
        if not tallies:
            return []
        end = datetime.fromtimestamp(self.clock.wall(), timezone.utc)
        start = (
            datetime.fromtimestamp(started, timezone.utc)
            if started is not None
            else end
        )
        if start > end:
            start = end
        if (end - start).total_seconds() > MAX_WINDOW_SECONDS:
            start = end - timedelta(seconds=MAX_WINDOW_SECONDS)
        entries: List[Dict[str, Any]] = []
        for key, (count, enabled) in tallies.items():
            while count > 0:
                part = min(count, MAX_COUNT)
                part_enabled = min(enabled, part)
                entries.append(
                    {
                        "flag_key": key,
                        "count": part,
                        "enabled_count": part_enabled,
                        "window_start": start.isoformat(),
                        "window_end": end.isoformat(),
                    }
                )
                count -= part
                enabled -= part_enabled
        return entries

    async def flush(self) -> None:
        """Send the counts gathered since the last flush. Never raises."""
        entries = self.entries()
        for index in range(0, len(entries), MAX_ENTRIES):
            batch = entries[index : index + MAX_ENTRIES]
            try:
                await self._send(batch)
            except Exception as exc:
                logger.warning("report: %s", type(exc).__name__)
                self.totals["failed"] += sum(entry["count"] for entry in batch)

    async def _send(self, batch: List[Dict[str, Any]]) -> None:
        body = json.dumps({"evaluations": batch}, separators=(",", ":")).encode()
        request = httpx.Request(
            "POST",
            httpx.URL(self.settings.api_url + EVALUATIONS_PATH),
            headers=[
                (b"host", self.settings.server_host.encode("ascii")),
                (b"x-api-key", self.settings.server_key.encode("ascii")),
                (b"content-type", b"application/json"),
                (b"accept", b"application/json"),
            ],
            content=body,
            extensions={
                "timeout": httpx.Timeout(self.settings.timeout_seconds).as_dict()
            },
        )
        response = await self.transport.handle_async_request(request)
        response.request = request
        try:
            content = await forward.read_capped(response)
        finally:
            await response.aclose()
        requested = sum(entry["count"] for entry in batch)
        answer = _answer(content) if 200 <= response.status_code < 300 else None
        if answer is None:
            logger.warning("report: %d", response.status_code)
            self.totals["failed"] += requested
            return
        accepted, not_recorded = answer
        self.totals["accepted"] += accepted
        for code, count in not_recorded.items():
            self.totals[code] += count


def _answer(content: bytes) -> Optional[tuple]:
    """``(accepted, {code: evaluations not recorded})`` from the server's
    answer, or None when it is not one."""
    try:
        body = json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    if not isinstance(body, dict):
        return None
    accepted, errors = body.get("accepted"), body.get("errors", [])
    if not _whole(accepted) or not isinstance(errors, list):
        return None
    not_recorded = dict.fromkeys(CODES, 0)
    for error in errors:
        if not isinstance(error, dict) or error.get("code") not in CODES:
            return None
        requested, recorded = error.get("requested"), error.get("accepted")
        if not _whole(requested) or not _whole(recorded) or recorded > requested:
            return None
        not_recorded[error["code"]] += requested - recorded
    return accepted, not_recorded


def _whole(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0
