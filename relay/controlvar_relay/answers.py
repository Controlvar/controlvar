"""Flag checks the relay answers itself, from the server's ruleset.

The rule is the evaluator's: a local answer is the answer the server would
give, or there is none and the request is forwarded exactly as any other. The
ruleset held decides how it is read: schema 1 by ``controlvar.evaluator``,
schema 2 by :mod:`controlvar_relay.schema2`.
The relay answers a check on an ``ANSWER`` row of controlvar_relay/paths.py
only when all of these hold:

* it holds a ruleset and a key list it may use (``Poller.usable``: both held,
  and within ``RELAY_MAX_STALE_SECONDS`` when that is set);
* the request carries exactly one ``X-API-Key``, of printable ASCII, whose
  SHA-256 is in the key list (the server hashes the key it is sent the same
  way) and not past its ``expires_at``. Any other key, or none, is forwarded,
  and the server answers it; the relay writes no 401 or 403;
* the server would take the inputs as they are, and the relay reads them as
  the server does (Starlette's query parsing, ``json.loads``, the path decoded
  once as UTF-8):

  - ``GET .../evaluate/{flag_key}``: the query holds ``user_id`` once and
    ``context`` at most once, and nothing else;
  - ``POST .../evaluate/{flag_key}``: ``Content-Type: application/json`` and
    a JSON object with ``user_id`` (a string) and at most ``context`` (an
    object or null), and nothing else;
  - ``GET .../user/{user_id}``: the query holds ``context`` at most once, and
    nothing else;
  - the user id 1 to :data:`USER_ID_MAX_LENGTH` characters; no NUL and no
    lone surrogate in the flag key, the user id or the context; the context a
    JSON object no deeper than :data:`MAX_CONTEXT_DEPTH` and no larger than
    :data:`MAX_CONTEXT_BYTES` (as text and as compact JSON), with finite
    numbers only;

* the evaluator answers rather than DEFERs: for the user route, every active
  flag of the ruleset (inactive ones are left out, as the server does).

The answer is the server's body (``evaluation_answer``'s keys in its order,
``config`` null), or for the user route each active flag's ``enabled``. Each
check answered is counted for the relay's reports (controlvar_relay/reports.py):
the flag asked for, or on the user route each active flag, never a flag
evaluated on the way as another's prerequisite.

The limits are the server's; backend/tests/integration/relay pins them equal
by importing both.
"""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any, Dict, Optional, Sequence, Tuple, Union
from urllib.parse import parse_qsl, unquote_to_bytes

from controlvar.evaluator import DEFER, RULESET_SCHEMA, IndexedRuleset, evaluate_locally
from starlette.datastructures import QueryParams

from controlvar_relay import schema2
from controlvar_relay.polls import Clock, KeyList, Poller
from controlvar_relay.reports import Reporter

Header = Tuple[bytes, bytes]
#: A ruleset the relay holds, of either schema.
Ruleset = Union[IndexedRuleset, schema2.Ruleset2]

#: backend.app.api.v1.endpoints.feature_flags.USER_ID_MAX_LENGTH
USER_ID_MAX_LENGTH = 255
#: backend.app.core.context_limits.MAX_CONTEXT_BYTES and MAX_CONTEXT_DEPTH
MAX_CONTEXT_BYTES = 8192
MAX_CONTEXT_DEPTH = 10

EVALUATE = "/api/v1/feature-flags/evaluate/{flag_key}"
USER = "/api/v1/feature-flags/user/{user_id}"

#: A context the relay will not answer for.
_REFUSED = object()


class Counters:
    """What health reports about the checks on ``ANSWER`` rows."""

    def __init__(self) -> None:
        self.answered_locally = 0
        self.forwarded_unlisted_key = 0


class Answers:
    """The relay's local answers."""

    def __init__(self, poller: Poller, reporter: Reporter, clock: Clock) -> None:
        self.poller = poller
        self.reporter = reporter
        self.clock = clock
        self.counters = Counters()

    def answer(
        self,
        method: str,
        template: str,
        raw_path: bytes,
        query: bytes,
        headers: Sequence[Header],
        body: bytes,
    ) -> Optional[Any]:
        """The JSON content to answer with, or None to forward the request."""
        held = self.poller.usable()
        if held is None:
            return None
        ruleset, keys = held
        if not self._listed(keys, headers):
            self.counters.forwarded_unlisted_key += 1
            return None
        name = _path_name(raw_path)
        if name is None:
            return None
        if template == USER and method == "GET":
            inputs = _query_inputs(query, with_user=False)
            if inputs is None or not _user_id_ok(name):
                return None
            content = _all_flags(ruleset, name, inputs[1])
            counted = content
        elif template == EVALUATE:
            if method == "GET":
                inputs = _query_inputs(query, with_user=True)
            elif method == "POST":
                inputs = _body_inputs(headers, body)
            else:
                return None
            if inputs is None:
                return None
            user_id, context = inputs
            content = _one_flag(ruleset, name, user_id, context)
            counted = {name: content["enabled"]} if content is not None else None
        else:
            return None
        if content is None or counted is None:
            return None
        self.reporter.count(counted)
        self.counters.answered_locally += 1
        return content

    def _listed(self, keys: KeyList, headers: Sequence[Header]) -> bool:
        key_hash = presented_key_hash(headers)
        if key_hash is None or key_hash not in keys.expires:
            return False
        expires = keys.expires[key_hash]
        return expires is None or self.clock.wall() < expires


def presented_key_hash(headers: Sequence[Header]) -> Optional[str]:
    """The SHA-256 hex of the one ``X-API-Key`` sent, as the server computes
    it, or None: no key, more than one, or one with a byte outside printable
    ASCII (the server would read such a header differently)."""
    values = [value for name, value in headers if name.lower() == b"x-api-key"]
    if len(values) != 1:
        return None
    value = values[0]
    if not value or not all(0x21 <= byte <= 0x7E for byte in value):
        return None
    return hashlib.sha256(value).hexdigest()


def _text_ok(text: str) -> bool:
    """No NUL and no lone surrogate."""
    return not any(char == "\x00" or 0xD800 <= ord(char) <= 0xDFFF for char in text)


def _user_id_ok(user_id: Any) -> bool:
    return (
        isinstance(user_id, str)
        and 1 <= len(user_id) <= USER_ID_MAX_LENGTH
        and _text_ok(user_id)
    )


def _path_name(raw_path: bytes) -> Optional[str]:
    """The last path segment (the flag key or user id), decoded once as UTF-8,
    or None."""
    segment = raw_path.rsplit(b"/", 1)[-1]
    try:
        name = unquote_to_bytes(segment).decode("utf-8")
    except UnicodeDecodeError:
        return None
    return name if name and _text_ok(name) else None


def _refuse_constant(constant: str) -> Any:
    raise ValueError(constant)


def context_ok(context: Dict[str, Any]) -> bool:
    """Within the server's limits, with nothing the relay would doubt: depth
    counted as the server counts it (the context is level 1, each object or
    array inside one more), every string and key free of NUL and lone
    surrogates, every number finite, and the compact JSON no larger than
    :data:`MAX_CONTEXT_BYTES`."""
    stack = [(context, 1)]
    while stack:
        node, level = stack.pop()
        pairs = node.items() if isinstance(node, dict) else enumerate(node)
        for key, child in pairs:
            if isinstance(key, str) and not _text_ok(key):
                return False
            if isinstance(child, (dict, list)):
                if level >= MAX_CONTEXT_DEPTH:
                    return False
                stack.append((child, level + 1))
            elif isinstance(child, str):
                if not _text_ok(child):
                    return False
            elif isinstance(child, float) and not math.isfinite(child):
                return False
    text = json.dumps(context, separators=(",", ":"), ensure_ascii=False)
    return len(text.encode("utf-8")) <= MAX_CONTEXT_BYTES


def _context_from_text(text: str) -> Any:
    """The ``context`` query parameter as the server reads it, or
    :data:`_REFUSED`. An empty one is no context, as on the server."""
    if text == "":
        return None
    if len(text.encode("utf-8", "surrogatepass")) > MAX_CONTEXT_BYTES:
        return _REFUSED
    try:
        context = json.loads(text, parse_constant=_refuse_constant)
    except (ValueError, RecursionError):
        return _REFUSED
    if not isinstance(context, dict) or not context_ok(context):
        return _REFUSED
    return context


def _query_inputs(
    query: bytes, with_user: bool
) -> Optional[Tuple[Optional[str], Optional[Dict[str, Any]]]]:
    """``(user_id, context)`` from the query as the server reads it, or None.
    A query whose escapes are not UTF-8 is not answered: the server would
    read a replacement character there."""
    try:
        parse_qsl(query.decode("latin-1"), keep_blank_values=True, errors="strict")
    except UnicodeDecodeError:
        return None
    params = QueryParams(query)
    names = [name for name, _ in params.multi_items()]
    allowed = {"user_id", "context"} if with_user else {"context"}
    if len(names) != len(set(names)) or not set(names) <= allowed:
        return None
    user_id = None
    if with_user:
        user_id = params.get("user_id")
        if not _user_id_ok(user_id):
            return None
    context = _context_from_text(params["context"]) if "context" in names else None
    if context is _REFUSED:
        return None
    return user_id, context


def _body_inputs(
    headers: Sequence[Header], body: bytes
) -> Optional[Tuple[str, Optional[Dict[str, Any]]]]:
    """``(user_id, context)`` from a POST's JSON body, or None."""
    types = [value for name, value in headers if name.lower() == b"content-type"]
    if len(types) != 1:
        return None
    media = types[0].decode("latin-1").lower().replace(" ", "")
    if media not in ("application/json", "application/json;charset=utf-8"):
        return None
    try:
        document = json.loads(body.decode("utf-8"), parse_constant=_refuse_constant)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    if (
        not isinstance(document, dict)
        or "user_id" not in document
        or not set(document) <= {"user_id", "context"}
    ):
        return None
    user_id, context = document["user_id"], document.get("context")
    if not _user_id_ok(user_id):
        return None
    if context is not None and (
        not isinstance(context, dict) or not context_ok(context)
    ):
        return None
    return user_id, context


def _one_flag(
    ruleset: Ruleset,
    flag_key: str,
    user_id: str,
    context: Optional[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """``evaluation_answer``'s body for one flag, or None."""
    if ruleset.schema == RULESET_SCHEMA:
        result = evaluate_locally(ruleset, flag_key, user_id, context)
    elif ruleset.schema == schema2.SCHEMA:
        result = schema2.evaluate(ruleset, flag_key, user_id, context)
    else:
        return None
    if result is DEFER:
        return None
    return {
        "key": flag_key,
        "enabled": result["enabled"],
        "value": result["value"],
        "value_type": result["value_type"],
        "config": None,
        "reason": result["reason"],
    }


def _all_flags(
    ruleset: Ruleset, user_id: str, context: Optional[Dict[str, Any]]
) -> Optional[Dict[str, bool]]:
    """Every active flag's ``enabled``, or None if any one defers."""
    if ruleset.schema == schema2.SCHEMA:
        return schema2.evaluate_all(ruleset, user_id, context)
    if ruleset.schema != RULESET_SCHEMA:
        return None
    flags: Dict[str, bool] = {}
    for key, entry in ruleset.flags.items():
        if not entry["active"]:
            continue
        result = evaluate_locally(ruleset, key, user_id, context)
        if result is DEFER:
            return None
        flags[key] = result["enabled"]
    return flags
