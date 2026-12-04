"""The relay's health: ``GET /health/live``, ``/health/ready`` and ``/health``.

* ``/health/live``: 200 while the process serves.
* ``/health/ready``: 200 while the relay holds a ruleset and a key list it may
  answer from (``Poller.usable``), stale ones within
  ``RELAY_MAX_STALE_SECONDS`` included; otherwise 503.
* ``/health``: the body below; 503 when ``status`` is ``no_ruleset``.

``status`` is ``ok`` when the last poll cycle succeeded, ``stale`` when the
relay answers from documents it holds but the last cycle failed (or none has
run yet since it started from its files), and ``no_ruleset`` when it has
nothing it may answer from: none held, dropped after a refusal, or past
``RELAY_MAX_STALE_SECONDS``.

No field holds a key, a key's hash or part of one, a query, a user id or the
server's URL. Any other method on these paths is answered 404.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

from controlvar.evaluator import reads_locally

from controlvar_relay.answers import Counters
from controlvar_relay.polls import Clock, Held, Poller
from controlvar_relay.reports import Reporter

LIVE = b"/health/live"
READY = b"/health/ready"
HEALTH = b"/health"
PATHS = (LIVE, READY, HEALTH)

OK = "ok"
STALE = "stale"
NO_RULESET = "no_ruleset"


def status(poller: Poller) -> str:
    if poller.usable() is None:
        return NO_RULESET
    return OK if poller.last_cycle_ok else STALE


def _age(held: Optional[Held], clock: Clock) -> Optional[int]:
    return None if held is None else max(int(held.age(clock)), 0)


def _utc(moment: Optional[float]) -> Optional[str]:
    if moment is None:
        return None
    text = datetime.fromtimestamp(moment, timezone.utc).isoformat(timespec="seconds")
    return text.replace("+00:00", "Z")


def body(poller: Poller, counters: Counters, reporter: Reporter) -> Dict[str, Any]:
    """``/health``'s body."""
    clock = poller.clock
    keys, ruleset = poller.keys, poller.ruleset
    flags = ruleset.value.flags.values() if ruleset is not None else ()
    active = [flag for flag in flags if flag["active"]]
    local = sum(1 for flag in active if reads_locally(flag))
    return {
        "status": status(poller),
        "flag_environment": keys.value.environment if keys is not None else None,
        "ruleset_schema": ruleset.value.schema if ruleset is not None else None,
        "ruleset_version": ruleset.value.version if ruleset is not None else None,
        "ruleset_age_seconds": _age(ruleset, clock),
        "keys_age_seconds": _age(keys, clock),
        "last_refresh_at": _utc(poller.last_refresh_at),
        "last_error": poller.last_error,
        "local_flags": local,
        "remote_flags": len(active) - local,
        "answered_locally": counters.answered_locally,
        "forwarded_unlisted_key": counters.forwarded_unlisted_key,
        "reports": dict(reporter.totals),
    }


def answer(
    path: bytes, poller: Poller, counters: Counters, reporter: Reporter
) -> Tuple[int, Dict[str, Any]]:
    """``(status code, body)`` for one of :data:`PATHS`."""
    if path == LIVE:
        return 200, {"status": OK}
    current = status(poller)
    code = 503 if current == NO_RULESET else 200
    if path == READY:
        return code, {"status": current}
    return code, body(poller, counters, reporter)
