"""One invocation: refusals, the lock, the tree, then each video's capture directory.

Order, and what must be true before each step:

1. Refused before anything is started: a port (``guard.refuse_ports``), an
   unknown video, an output or work directory inside a git checkout, the
   wrong Playwright, a missing ffmpeg, a ref that is not here, and for a
   narrated video a clip missing from the voice cache (``voiced.find_clips``,
   read only: ``make showcase-voice`` makes them) or clips that project the
   video past the length cap. ``--voice none`` (``make showcase VOICE=none``)
   records a narrated storyboard silent, as before narration existed.
2. The machine lock (``guard.machine_lock``), which ``main`` takes before
   ``run`` and releases after the render: one run per machine, whatever its
   work root and ports. Then whatever a killed run left: its child processes
   (``procs.Children.stop_leftovers``) and its labelled containers.
3. The tree, once per invocation (``build``), and a tree of each demo app the
   videos record (``build.build_app``). On the Quick Start stack (``--stack
   quickstart``, the default) the tree is not built here: compose builds its
   images (``showcase.capture.compose``), and a killed run's compose project
   is removed first (``compose.recover``). Only a Quick Start capture is ever
   rendered.
4. Per video, the disk floor first; below it the video is refused and no work
   directory is made. Then the stack, gate 14 (the seed's counts), the
   storyboard's ``setup`` made through the API off camera, the
   browser, the overlay self-test (C1), the code cards against the recorded
   tree, the scenes (with the storyboard's traffic and its results warmed off
   camera between them, and a made experiment's decision criteria cleared
   through ``offcamera.send``: ``clear_decision_criteria``), gate 10 (the end
   state), and the capture directory (``write_capture``). The stack comes
   down in a ``finally``, and nothing labelled may be left. A storyboard's
   exclusion group (video 9's) is made
   in the setup through ``offcamera.send``, with exact statuses, and so are
   video 11's flags, then dated back in the stack's own Postgres
   (``make_flags``; S1 of the V11-V13 plan) and judged before the first frame.
5. Video 4: a setting the video states on screen (overrides.yaml
   ``statement``, Quick Start stack only) is read back from the API's own log
   after the stack is up (C6, ``interval_read_back``); B9's fit is refused in
   the preflight when it cannot leave ``config.B9_SPARE_S`` of the interval
   (``refuse_b9_fit``); between scenes the incident runs off camera
   (``incident.Incident``: the rollout script, the crashes after a fresh
   safety run, the wait for the monitor's rollback and the B9 gate); the card
   after the wait says the measured gap (S5, U3); gate 10/4 is the rollback's
   end state; and the manifest records S4, B9, U3, C6 and A6.

The capture directory is ``<work root>/<slug>/capture/`` (contract.py):
``frames/`` and ``frames.jsonl``, ``cues.json``, ``needles.txt`` (mode 0600,
for the render side's OCR scan, which deletes it) and ``manifest.json`` with
every capture gate's verdict and numbers, and the tool's own checkout
(``tool``: its commit at the run's start, and ``clean`` only when it was clean
then and when the capture was written, at that commit; ``build.tool_record``);
a narrated one adds ``voice.json`` and ``voice/NNN.wav`` (``voiced.write_voice``).
"""

from __future__ import annotations

import datetime as dt
import json
import os
import secrets
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from showcase import contract
from showcase.capture import build, compose, config, guard, storyboard, traffic, voiced
from showcase.capture import incident as incidents
from showcase.capture import overrides as override_lists
from showcase.capture.procs import Children
from showcase.capture.stack import (
    Ports,
    Stack,
    StackError,
    labelled_containers,
    remove_labelled,
)

HERE = Path(__file__).resolve().parents[1]


@dataclass
class Options:
    videos: List[str]
    ref: str
    repo: Path
    work_dir: Path
    profile: str
    ports: Ports
    out: Path
    render: bool = True
    floor: int = contract.DISK_FLOOR_BYTES
    #: ``quickstart`` (the Quick Start's compose stack) or ``uvicorn``.
    stack: str = config.FINAL_STACK
    #: The narrating voice, or none: a storyboard without narration is silent
    #: whatever this says (``voiced.voice_for``).
    voice: str = contract.SILENT
    #: The voice step's cache, read only (``voiced.find_clips``).
    voice_cache: Optional[Path] = None


class DiskSampler:
    """The lowest free space seen while a video runs (EM condition 2b)."""

    def __init__(self, path: Path):
        self.path = path
        self.lowest: Optional[int] = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        while not self._stop.is_set():
            free = guard.free_bytes(self.path)
            self.lowest = free if self.lowest is None else min(self.lowest, free)
            self._stop.wait(1.0)

    def __enter__(self) -> "DiskSampler":
        self._thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._stop.set()
        self._thread.join(timeout=5)


def gate(ok: bool, **numbers: Any) -> Dict[str, Any]:
    return {"ok": bool(ok), "numbers": numbers}


def _api(url: str, token: Optional[str] = None, body: Optional[dict] = None) -> Any:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, headers=headers)
    with guard.http_opener().open(request, timeout=60) as answer:
        return json.load(answer)


def forbidden_text(board: storyboard.Storyboard, ports: Ports) -> Tuple[str, ...]:
    """What no cue may show (U4, checked at every cue start): the fixed list,
    the storyboard's ``never_show`` and the tool's own ports."""
    return (
        config.FORBIDDEN_TEXT
        + tuple(board.never_show)
        + tuple(
            str(p) for p in (ports.api, ports.dashboard, ports.postgres, ports.redis)
        )
    )


def experiments_named(api_url: str, token: str, name: str) -> List[Dict[str, Any]]:
    """The experiments the API lists under *name* (there are a handful)."""
    items = _api(f"{api_url}/api/v1/experiments/?limit=100", token)["items"]
    return [item for item in items if item.get("name") == name]


def experiment_id(api_url: str, token: str, name: str) -> str:
    match = experiments_named(api_url, token, name)
    if len(match) != 1:
        raise StackError(f"{len(match)} experiments named {name!r}")
    return str(match[0]["id"])


def flag_id(api_url: str, token: str, name: str) -> str:
    """The one feature flag named *name*, for a ``flag_of`` scene (off camera)."""
    from urllib.parse import quote

    listed = _api(
        f"{api_url}/api/v1/feature-flags/?search={quote(name)}&limit=100", token
    )["items"]
    match = [item for item in listed if item.get("name") == name]
    if len(match) != 1:
        raise StackError(f"{len(match)} flags named {name!r}")
    return str(match[0]["id"])


def required_texts(
    board: storyboard.Storyboard, app_trees: Mapping[str, Path]
) -> Dict[str, str]:
    """A5: by app, the text each of its scenes shows at its first cue
    (``config.APP_REQUIRED_TEXT``), read from the app's built tree, which is
    the recorded ref's (``build.build_app``). Refused before any scene when
    the recorded source does not say it."""
    found: Dict[str, str] = {}
    for app in board.apps:
        if app not in config.APP_REQUIRED_TEXT:
            continue
        text, relative = config.APP_REQUIRED_TEXT[app]
        path = Path(app_trees[app]) / relative
        source = path.read_text(encoding="utf-8") if path.is_file() else ""
        if text not in source:
            raise StackError(
                f"A5: {relative} in the recorded tree does not say {text!r}"
            )
        found[app] = text
    return found


def write_redacted(path: Path, text: str, redactor: Any) -> None:
    """*text* into *path*, every value the run keeps taken out first: the static
    needles and whatever the run registered (the StreamPulse server key among
    them from when it was read: PE 7 of T178 14)."""
    from docs_runner import redaction

    every = redaction.Redactor()
    for value in (*config.STATIC_NEEDLES, *redactor.values):
        every.add(value)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(every.redact(text), encoding="utf-8")


def seed_counts(api_url: str, token: str) -> Dict[str, int]:
    return {
        "experiments": int(_api(f"{api_url}/api/v1/experiments/", token)["total"]),
        "feature_flags": int(_api(f"{api_url}/api/v1/feature-flags/", token)["total"]),
        "users": int(_api(f"{api_url}/api/v1/users/", token)["total"]),
    }


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def make_setup(
    board: storyboard.Storyboard,
    api_url: str,
    token: str,
    *,
    call: Optional[Callable[..., Any]] = None,
    send: Optional[Callable[..., Tuple[int, Any]]] = None,
    answers: Optional[List[Any]] = None,
    needles: Optional[List[str]] = None,
    date_flags: Optional[Callable[[Sequence[Tuple[str, int, int]]], List[str]]] = None,
    clock: Callable[[], dt.datetime] = utc_now,
) -> Dict[str, Any]:
    """The storyboard's ``setup``, made through the API off camera after gate 14.

    Each segment is made once, as a rules segment; an answer that is not that
    segment, active, refuses the video. Each exclusion group is made through
    ``offcamera.send`` (exactly 201, no redirect), then each of its
    experiments, by name (exactly one), added to it (exactly 200); every answer
    goes to *answers* for the run's redactor, and is never recorded whole.
    Video 11's flags are made last (``make_flags``), dated back by the stack's
    *date_flags*, with the key they are evaluated with and its name put in
    *needles*. Nothing for a storyboard without a setup.
    """
    if board.setup is None:
        return {}
    from showcase.capture import offcamera

    call = call or _api
    send = send or offcamera.send
    kept = answers if answers is not None else []
    groups = []
    for group in board.setup.exclusion_groups:
        try:
            _status, answer = send(
                api_url,
                token,
                "POST",
                "/api/v1/mutual-exclusion-groups",
                {"name": group.name, "traffic_allocation": group.traffic_allocation},
                201,
            )
        except offcamera.CallRefused as error:
            raise StackError(f"setup: group {group.name!r}: {error}") from None
        kept.append(answer)
        if (
            not isinstance(answer, dict)
            or answer.get("name") != group.name
            or answer.get("traffic_allocation") != group.traffic_allocation
            or not answer.get("id")
        ):
            got = answer.get("name") if isinstance(answer, dict) else answer
            raise StackError(f"setup: group {group.name!r} was answered with {got!r}")
        group_id = str(answer["id"])
        for name in group.experiments:
            experiment = experiment_id(api_url, token, name)
            try:
                _status, added = send(
                    api_url,
                    token,
                    "POST",
                    f"/api/v1/mutual-exclusion-groups/{group_id}/experiments",
                    {"experiment_id": experiment},
                    200,
                )
            except offcamera.CallRefused as error:
                raise StackError(
                    f"setup: {name!r} into {group.name!r}: {error}"
                ) from None
            kept.append(added)
            if not isinstance(added, dict) or added.get("status") != "ok":
                raise StackError(
                    f"setup: {name!r} into {group.name!r} was answered with {added!r}"
                )
        groups.append(
            {
                "group": group.name,
                "id": group_id,
                "traffic_allocation": group.traffic_allocation,
                "experiments": list(group.experiments),
            }
        )
    made = []
    for segment in board.setup.segments:
        answer = call(
            f"{api_url}/api/v1/segments",
            token,
            body={
                "name": segment.name,
                "description": segment.description,
                "kind": "rules",
                "rules": segment.rules,
            },
        )
        if (
            not isinstance(answer, dict)
            or answer.get("name") != segment.name
            or str(answer.get("status")).lower() != "active"
            or not answer.get("id")
        ):
            got = answer.get("name") if isinstance(answer, dict) else answer
            raise StackError(
                f"setup: segment {segment.name!r} was answered with {got!r}"
            )
        made.append({"segment": segment.name, "id": str(answer["id"])})
    result: Dict[str, Any] = {"segments": made}
    if groups:
        result["exclusion_groups"] = groups
    if board.setup.flags:
        result["flags"] = make_flags(
            board,
            api_url,
            token,
            send=send,
            kept=kept,
            needles=needles if needles is not None else [],
            date_flags=date_flags,
            clock=clock,
        )
    return result


#: The name of the API key video 11's setup makes, and the user each of its
#: evaluations is asked for (check fix 5): a needle from then on, with the key.
SETUP_KEY_NAME = "showcase-setup"
#: How far, in seconds, a dated flag's ``created_at`` and ``updated_at`` read
#: back through the API may be from what the dating step set (S1).
DATED_SLACK_S = 600


def make_flags(
    board: storyboard.Storyboard,
    api_url: str,
    token: str,
    *,
    send: Callable[..., Tuple[int, Any]],
    kept: List[Any],
    needles: List[str],
    date_flags: Optional[Callable[[Sequence[Tuple[str, int, int]]], List[str]]],
    clock: Callable[[], dt.datetime] = utc_now,
) -> List[Dict[str, Any]]:
    """Video 11's setup flags (S1 of the V11-V13 plan), off camera after gate
    14, in this order, every call through *send* with its exact status:

    1. each flag made (``POST /api/v1/feature-flags/``, 201) in its declared
       state: on or off, its rollout and its tags; an answer that is not that
       flag refuses;
    2. one API key made with the token (``POST /api/v1/api-keys``, 201, no
       scope: the evaluate route takes any valid key, ``deps.get_api_key``),
       named ``SETUP_KEY_NAME``; the key and the name go to *needles*;
    3. each flag the storyboard evaluates asked for once, as an app does
       (``GET /api/v1/feature-flags/evaluate/{key}?user_id=showcase-setup``,
       200, the key as ``X-API-Key``); an answer for another flag, or for a
       reason its state cannot give, refuses;
    4. every flag dated back in one transaction (*date_flags*): refused unless
       each statement returned its one row;
    5. each flag read back (``GET /api/v1/feature-flags/{id}``, 200): its
       ``created_at`` and ``updated_at`` within ``DATED_SLACK_S`` of what the
       dating step set, or refused (a key matching no row, a time zone slip);
    6. before the first frame, the list and ``?stale=true`` judged by
       ``gates.stale_api`` against the end state: an evaluation the API
       failed to record (it swallows that failure) shows only here.

    What is returned is recorded in gate 14: each flag's key and id, whether
    it was evaluated, and its two times as read back, which gate 10 holds the
    flag's ``updated_at`` to after the last frame."""
    from urllib.parse import quote, urlencode

    from showcase.capture import gates as judge
    from showcase.capture import offcamera

    end = board.end_state.stale
    if board.setup is None or end is None:
        raise StackError("setup: flags are made only for a stale end state")
    flags = board.setup.flags
    if date_flags is None:
        raise StackError("setup: the stack cannot date flags back")

    def call(method: str, path: str, body: Any, status: int, **kw: Any) -> Any:
        try:
            _status, answer = send(api_url, token, method, path, body, status, **kw)
        except offcamera.CallRefused as error:
            raise StackError(f"setup: {error}") from None
        return answer

    ids: Dict[str, str] = {}
    for flag in flags:
        answer = call(
            "POST",
            "/api/v1/feature-flags/",
            {
                "key": flag.key,
                "name": flag.name,
                "is_active": flag.status == "active",
                "rollout_percentage": flag.rollout,
                "tags": list(flag.tags),
            },
            201,
        )
        kept.append(answer)
        answered = isinstance(answer, dict) and bool(answer.get("id"))
        if not answered or (
            answer.get("key"),
            answer.get("name"),
            answer.get("status"),
            answer.get("rollout_percentage"),
            list(answer.get("tags") or []),
        ) != (flag.key, flag.name, flag.status, flag.rollout, list(flag.tags)):
            got = (
                {k: answer.get(k) for k in ("key", "status", "rollout_percentage")}
                if isinstance(answer, dict)
                else answer
            )
            raise StackError(f"setup: flag {flag.key} was answered with {got!r}")
        ids[flag.key] = str(answer["id"])
    minted = call("POST", "/api/v1/api-keys", {"name": SETUP_KEY_NAME}, 201)
    key = minted.get("key") if isinstance(minted, dict) else None
    if (
        not isinstance(key, str)
        or not key
        or any(ch.isspace() for ch in key)
        or minted.get("name") != SETUP_KEY_NAME
    ):
        raise StackError("setup: the API key was not answered as one key, so named")
    needles.extend([key, SETUP_KEY_NAME])
    for flag in flags:
        if not flag.evaluate:
            continue
        path = f"/api/v1/feature-flags/evaluate/{quote(flag.key, safe='')}?" + (
            urlencode({"user_id": SETUP_KEY_NAME})
        )
        answer = call("GET", path, None, 200, api_key=key)
        wanted = "inactive" if flag.status == "inactive" else "rollout"
        got = answer.get("reason") if isinstance(answer, dict) else None
        if (
            not isinstance(answer, dict)
            or answer.get("key") != flag.key
            or got != wanted
        ):
            raise StackError(
                f"setup: {flag.key} was evaluated as {got!r}, not {wanted!r}"
            )
    keys = [flag.key for flag in flags]
    returned = date_flags(
        [(flag.key, flag.created_days_ago, flag.updated_days_ago) for flag in flags]
    )
    dated_at = clock()
    if returned != keys:
        raise StackError(
            f"setup: the dating step returned {returned}, not one row for each of"
            f" {keys}"
        )
    after: List[Dict[str, Any]] = []
    for flag in flags:
        read = call("GET", f"/api/v1/feature-flags/{ids[flag.key]}", None, 200)
        read = read if isinstance(read, dict) else {}
        for field, days in (
            ("created_at", flag.created_days_ago),
            ("updated_at", flag.updated_days_ago),
        ):
            when = judge.as_instant(read.get(field))
            wanted_at = dated_at - dt.timedelta(days=days)
            if when is None or abs((when - wanted_at).total_seconds()) > DATED_SLACK_S:
                raise StackError(
                    f"setup: {flag.key}'s {field} reads {read.get(field)!r} through"
                    f" the API, more than {DATED_SLACK_S // 60} minutes from the"
                    f" {days} days back the dating step set"
                )
        after.append(
            {
                "key": flag.key,
                "id": ids[flag.key],
                "evaluated": flag.evaluate,
                "created_at": read["created_at"],
                "updated_at": read["updated_at"],
            }
        )
    ok, _numbers, why = judge.stale_api(
        end,
        listed=call("GET", "/api/v1/feature-flags/?limit=100", None, 200),
        filtered=call("GET", "/api/v1/feature-flags/?stale=true&limit=100", None, 200),
        after_setup={item["key"]: item["updated_at"] for item in after},
    )
    if not ok:
        raise StackError(f"setup: before the first frame, {why}")
    return after


#: The name of the API key gate 10 makes after the last frame, to read a flag's
#: declared answers as an app does (#1512).
GATE_KEY_NAME = "showcase-gate"


def flag_answers(
    end: storyboard.FlagEnd, api_url: str, token: str, redactor: Any
) -> Optional[List[Dict[str, Any]]]:
    """Gate 10's read of a flag's declared answers, after the last frame.

    One API key (``GATE_KEY_NAME``), a needle from then on as the traffic's
    is; then, for each declared user and context in order, the evaluate
    route's answer as an SDK asks for it (``GET /feature-flags/evaluate/{key}
    ?user_id=&context=``, ``X-API-Key``), recorded with the user and context
    it asked for. An answer the API refuses (an HTTP error) is recorded with
    none, and gate 10 refuses it (``gates.answers_agree``). A flag that
    declares no answers reads nothing and makes no key (PE1512-2).
    """
    from urllib.error import HTTPError
    from urllib.parse import quote, urlencode

    if not end.answers:
        return None
    key = _api(f"{api_url}/api/v1/api-keys", token, body={"name": GATE_KEY_NAME})["key"]
    redactor.add(key)
    read: List[Dict[str, Any]] = []
    for answer in end.answers:
        query = urlencode(
            {
                "user_id": answer.user,
                "context": json.dumps(answer.context, separators=(",", ":")),
            }
        )
        url = f"{api_url}/api/v1/feature-flags/evaluate/{quote(end.key, safe='')}"
        made: Dict[str, Any] = {"user": answer.user, "context": dict(answer.context)}
        try:
            made["answer"] = _api_with_key(f"{url}?{query}", key)
        except HTTPError as refused:
            refused.close()
            made.update(answer=None, error=f"HTTP {refused.code}")
        read.append(made)
    return read


def flag_state(
    end: storyboard.FlagEnd,
    api_url: str,
    token: str,
    readings: Mapping[str, str],
    redactor: Any,
) -> Tuple[bool, Dict[str, Any], str]:
    """Gate 10's half for a flag the video made: the API's answers, judged.
    A flag that declares answers has them read here (``flag_answers``), after
    the last frame, with *redactor* keeping the read's key a needle."""
    from urllib.parse import quote

    from showcase.capture import gates as judge

    listed = _api(
        f"{api_url}/api/v1/feature-flags/?search={quote(end.name)}&limit=100", token
    )["items"]
    named = [item for item in listed if item.get("name") == end.name]
    audit: List[Dict[str, Any]] = []
    if len(named) == 1:
        audit = _api(
            f"{api_url}/api/v1/audit-logs/?entity_type=feature_flag"
            f"&entity_id={named[0]['id']}&limit=100",
            token,
        )["items"]
    me = _api(f"{api_url}/api/v1/auth/me", token)
    # A flag whose rule is not a segment's reads no segments (PE1512-2: what
    # the storyboard leaves unset is not read).
    return judge.flag_end(
        end,
        named=named,
        segments=(
            _api(f"{api_url}/api/v1/segments?limit=200", token)
            if end.segment is not None
            else []
        ),
        audit=audit,
        actor={"email": me.get("email"), "id": me.get("id")},
        shown=readings.get(end.shown) if end.shown is not None else None,
        answered=flag_answers(end, api_url, token, redactor),
    )


def design_state(
    end: storyboard.DesignEnd,
    api_url: str,
    token: str,
    readings: Mapping[str, str],
    seed_experiments: int,
    *,
    board: Optional[storyboard.Storyboard] = None,
    setup: Optional[Mapping[str, Any]] = None,
    dated: Optional[Mapping[str, Mapping[str, str]]] = None,
) -> Tuple[bool, Dict[str, Any], str]:
    """Gate 10's half for an experiment the video designed: the API's answers
    (the experiments list with its total, the one named experiment read in
    full, and the signed-in user), judged by ``gates.design_end``.

    What the video then set on the draft's own pages, when the end state
    declares it: sequential testing on, the start the ``date`` step set (its
    instant, as the page computed it) and the setup's group (its id, as
    ``make_setup`` made it) are the fields it moved; the groups, the group
    itself, every holdout and the active one are read off camera and judged
    by ``gates.eligibility_end``; and the dates by ``gates.dates_in_zone``."""
    from showcase.capture import gates as judge

    listed = _api(f"{api_url}/api/v1/experiments/?limit=100", token)
    named = [item for item in listed["items"] if item.get("name") == end.name]
    if len(named) == 1:
        named = [_api(f"{api_url}/api/v1/experiments/{named[0]['id']}", token)]
    me = _api(f"{api_url}/api/v1/auth/me", token)
    sets = bool(end.analysis.sequential or end.scheduled_start or end.group)
    if not sets and end.holdout is None:
        return judge.design_end(
            end,
            named=named,
            total=int(listed["total"]),
            seed_experiments=seed_experiments,
            owner_id=me.get("id"),
            readings=readings,
        )
    dated = dated or {}
    moved: Dict[str, Any] = {}
    extra: Dict[str, Any] = {}
    if end.analysis.sequential:
        moved["sequential_testing_enabled"] = True
    if end.scheduled_start is not None:
        start = dated.get(end.scheduled_start) or {}
        moved["start_date"] = start.get("instant")
        extra["start_shown"] = start.get("shown")
    group: Optional[Dict[str, Any]] = None
    groups: Optional[Dict[str, Any]] = None
    if end.group is not None:
        made = [
            g
            for g in (setup or {}).get("exclusion_groups") or []
            if g["group"] == end.group
        ]
        group_id = str(made[0]["id"]) if len(made) == 1 else None
        moved["mutual_exclusion_group_id"] = group_id
        groups = _api(f"{api_url}/api/v1/mutual-exclusion-groups", token)
        if group_id is not None:
            group = _api(f"{api_url}/api/v1/mutual-exclusion-groups/{group_id}", token)
            extra["group_name"] = group.get("name")
    holdouts: Optional[Dict[str, Any]] = None
    active: Any = None
    if end.holdout is not None:
        holdouts = _api(f"{api_url}/api/v1/holdout/all", token)
        active = _api(f"{api_url}/api/v1/holdout", token)
        extra["holdout"] = active
    ok, design, why = judge.design_end(
        end,
        named=named,
        total=int(listed["total"]),
        seed_experiments=seed_experiments,
        owner_id=me.get("id"),
        readings=readings,
        moved=moved,
        extra=extra,
    )
    numbers: Dict[str, Any] = {"design": design, "moved": moved}
    if not ok:
        return False, numbers, why
    ok, eligibility, why = judge.eligibility_end(
        end,
        board.setup if board is not None else None,
        groups=groups,
        group=group,
        holdouts=holdouts,
        active=active,
        saved=named[0],
    )
    numbers["eligibility"] = eligibility
    if not ok:
        return False, numbers, why
    if dated and board is not None and board.time_zone and board.locale:
        ok, zoned, why = judge.dates_in_zone(dated, board.time_zone, board.locale)
        numbers["dates"] = zoned
        if not ok:
            return False, numbers, why
    return True, numbers, ""


def stale_state(
    end: storyboard.StaleEnd,
    api_url: str,
    token: str,
    readings: Mapping[str, str],
    counts: Mapping[str, int],
    setup: Optional[Mapping[str, Any]],
) -> Tuple[bool, Dict[str, Any], str]:
    """Gate 10's half for video 11's stale flags (S2), after the last frame:
    the list, and the list with ``?stale=true``, read again off camera and
    judged by ``gates.stale_end`` with each setup flag's ``updated_at`` as
    ``make_flags`` read it back, and the rows, the hint and the counts the
    page drew."""
    from showcase.capture import gates as judge

    return judge.stale_end(
        end,
        listed=_api(f"{api_url}/api/v1/feature-flags/?limit=100", token),
        filtered=_api(f"{api_url}/api/v1/feature-flags/?stale=true&limit=100", token),
        after_setup={
            str(flag["key"]): flag["updated_at"]
            for flag in (setup or {}).get("flags") or []
        },
        readings=readings,
        counts=counts,
    )


def write_private(path: Path, text: str) -> None:
    """Create *path* with mode 0600 (never readable by anyone else), or fail."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, contract.NEEDLES_MODE)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.chmod(path, contract.NEEDLES_MODE)


def frame_stats(frames: Path, entries: List[Dict[str, Any]]) -> List[float]:
    """Each frame's mean luma (0-255), from one ffmpeg pass at 64 px wide."""
    if not entries:
        return []
    done = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "image2",
            "-start_number",
            "1",
            "-i",
            str(frames / "%06d.jpg"),
            "-vf",
            "scale=64:-2",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "gray",
            "-",
        ],
        capture_output=True,
        check=False,
        env=guard.tool_env(),
    )
    import numpy as np

    height = int(round(contract.PAGE_H * 64 / contract.PAGE_W / 2) * 2)
    size = 64 * height
    if done.returncode != 0 or len(done.stdout) != size * len(entries):
        raise RuntimeError(
            f"ffmpeg read {len(done.stdout) // max(size, 1)} of {len(entries)} frames"
        )
    lumas = np.frombuffer(done.stdout, np.uint8).reshape(len(entries), size)
    return [float(v) for v in lumas.mean(axis=1)]


# ---------------------------------------------------------------------------
# Preflight
# ---------------------------------------------------------------------------


def refuse_missing_ffmpeg(*, run: Callable[..., Any] = subprocess.run) -> None:
    """``ffmpeg -version`` with the allow-listed environment; Refused if it fails."""
    try:
        done = run(
            ["ffmpeg", "-hide_banner", "-version"],
            capture_output=True,
            text=True,
            env=guard.tool_env(),
        )
    except FileNotFoundError:
        raise guard.Refused("ffmpeg is not installed (brew install ffmpeg)") from None
    if done.returncode != 0:
        raise guard.Refused("ffmpeg is not installed (brew install ffmpeg)")


#: Where Playwright looks for its browsers and its Node.js. ``main`` clears the
#: process's environment before Playwright starts, so a run with either set
#: would fail late, inside the browser launch, with the stack already up.
PLAYWRIGHT_LOCATIONS = ("PLAYWRIGHT_BROWSERS_PATH", "PLAYWRIGHT_NODEJS_PATH")


def board_path(slug: str) -> Path:
    """A video's storyboard, or a probe's (``config.PROBES``)."""
    return HERE / (config.VIDEOS.get(slug) or config.PROBES[slug])


def preflight(options: Options, environ: Mapping[str, str]) -> None:
    """Every refusal that needs no Docker, npm or uvicorn."""
    for name in PLAYWRIGHT_LOCATIONS:
        if name in environ:
            raise guard.Refused(
                f"{name} is set; the capture clears its environment before Playwright"
                " starts, so Playwright would not use it. Unset it, and install the"
                " browser where Playwright looks by default"
                " (python -m playwright install chromium)"
            )
    unknown = [
        v for v in options.videos if v not in config.VIDEOS and v not in config.PROBES
    ]
    if unknown:
        raise guard.Refused(
            f"unknown video {unknown[0]!r}; one of: {', '.join(config.VIDEOS)}, all"
        )
    probes = [v for v in options.videos if v in config.PROBES]
    if probes and options.render:
        raise guard.Refused(
            f"{probes[0]} proves the tool and is never a video: give --capture-only"
        )
    if options.profile not in ("core", "full"):
        raise guard.Refused(f"--profile {options.profile!r} is core or full")
    if options.stack not in config.STACKS:
        raise guard.Refused(
            f"--stack {options.stack!r} is one of {', '.join(config.STACKS)}"
        )
    if options.render and options.stack != config.FINAL_STACK:
        raise guard.Refused(
            f"--stack {options.stack}: a video is rendered only from the"
            f" {config.FINAL_STACK} stack, what a new user starts; give"
            " --capture-only to capture from it"
        )
    guard.refuse_ports(options.ports.as_dict(), in_use=lambda _port: False)
    listed = override_lists.load()
    if options.stack == "quickstart":
        for slug in options.videos:
            override_lists.override_list(
                storyboard.load(board_path(slug)), options.ports, listed
            )
    else:
        for slug in options.videos:
            if override_lists.statements(slug, listed):
                raise guard.Refused(
                    f"{slug} states a setting on screen (overrides.yaml), which"
                    " reaches the API on the quickstart stack only: on the"
                    f" {options.stack} stack the statement would be false"
                )
            # On every stack: a scene that says the tool shortened an interval
            # names one of its video's statements (S7), or the claim is false.
            problems = override_lists.stated_problems(
                storyboard.load(board_path(slug)), listed
            )
            if problems:
                raise guard.Refused("overrides.yaml: " + "; ".join(problems))
    for board in options.videos:
        problems = storyboard.departure_problems(storyboard.load(board_path(board)))
        if problems:
            raise guard.Refused(
                f"{board}: D84, a departure from a new user's path is not stated"
                f" on screen: {'; '.join(problems)}"
            )
    for name, path in (("--out", options.out), ("--work-dir", options.work_dir)):
        checkout = guard.inside_git_checkout(path)
        if checkout is not None:
            raise guard.Refused(f"{name} {path} is inside the git checkout {checkout}")
    refuse_voice_cache_inside(options)
    if options.render:
        guard.refuse_out_beside_work(options.out, options.work_dir)
    guard.refuse_lock_inside(
        guard.machine_lock_path(environ), options.work_dir, options.out
    )
    try:
        from importlib.metadata import version

        found = version("playwright")
    except Exception:  # not installed at all
        found = None
    if found != config.PLAYWRIGHT_VERSION:
        raise guard.Refused(
            f"Playwright {found or 'is not installed'}; the tool needs"
            f" {config.PLAYWRIGHT_VERSION} (tests/acceptance/requirements.txt)"
        )
    refuse_missing_ffmpeg()
    for slug in options.videos:
        board = storyboard.load(board_path(slug))
        _voice, clips = narration_clips(board, options)
        refuse_b9_fit(board, clips)


#: The API's own safety interval when no setting shortens it
#: (``SAFETY_CHECK_INTERVAL_MINUTES``, backend/app/core/config.py).
SAFETY_DEFAULT_MINUTES = 5


def incident_interval_s(board: storyboard.Storyboard) -> float:
    """How often the safety monitor runs in this video, in seconds: its stated
    ``SAFETY_CHECK_INTERVAL_MINUTES`` (overrides.yaml), or the API's default."""
    for key, value, _statement in override_lists.statements(
        board.slug, override_lists.load()
    ):
        if key == "SAFETY_CHECK_INTERVAL_MINUTES":
            return 60.0 * int(value)
    return 60.0 * SAFETY_DEFAULT_MINUTES


def refuse_b9_fit(
    board: storyboard.Storyboard, clips: List[voiced.Clip]
) -> Optional[int]:
    """B9's fit (T165 C5), before anything starts: from the first crash to
    B9's last frame, held as the capture will hold it (the clips' slots when
    narrated), leaves at least ``config.B9_SPARE_S`` of the interval.
    Refused otherwise; the estimate, or None without the incident."""
    samples = {(c.scene, c.beat, c.line): c.samples for c in clips} if clips else None
    fit = incidents.b9_fit_ms(board, samples)
    problem = incidents.b9_fit_problem(fit, incident_interval_s(board))
    if problem:
        raise guard.Refused(f"{board.slug}: B9 does not fit: {problem}")
    return fit


def refuse_voice_cache_inside(options: Options) -> None:
    """The voice cache is read in place and never written, so it may not sit
    inside the work root or the output directory, which the tool writes and
    deletes in (as it may not sit inside a git checkout: ``voiced.find_clips``)."""
    if options.voice_cache is None or options.voice == contract.SILENT:
        return
    cache = Path(os.path.realpath(options.voice_cache))
    for name, path in (("--work-dir", options.work_dir), ("--out", options.out)):
        root = Path(os.path.realpath(path))
        if cache == root or root in cache.parents:
            raise guard.Refused(
                f"--voice-cache {options.voice_cache} is inside {name} {path}: the"
                " tool writes and deletes there; give a cache outside both"
            )


def narration_clips(
    board: storyboard.Storyboard, options: Options
) -> Tuple[str, List[voiced.Clip]]:
    """The video's voice and its clips from the voice cache, or refused: a
    missing clip (with the command that makes it), a damaged entry, or a video
    the clips project past the length cap. Reads the cache, never writes it."""
    voice = voiced.voice_for(board, options.voice)
    if voice == contract.SILENT:
        return voice, []
    if options.voice_cache is None:
        raise voiced.VoiceRefused(f"{board.slug}: no voice cache was given")
    clips = voiced.find_clips(board, voice, options.voice_cache)
    projected = voiced.projected_ms(board, clips)
    limit = contract.max_video_ms(board.slug) * contract.PROJECTION_SHARE
    if projected > limit:
        raise voiced.VoiceRefused(
            f"{board.slug}: its clips project {projected / 1000:.1f} s, above"
            f" {limit / 1000:.1f} s: cut narration by the UX cut list"
        )
    return voice, clips


# ---------------------------------------------------------------------------
# One video
# ---------------------------------------------------------------------------


#: The refusals that mean a kept value may be in a frame: gate 6 (one drawn on
#: the page), and C4 (an invite's one-time password not captured, or an invite
#: with none: a mask that failed would then have passed gate 6).
DROPS_RECORDING = ("gate 6", "C4")


def drop_recording(error: Exception, frames_dir: Path, work: guard.WorkRoot) -> None:
    """After a refusal that may leave a kept value in a frame
    (``DROPS_RECORDING``), delete every frame.

    Through ``WorkRoot.remove``, like every deletion the tool makes; the
    refusal says "recording dropped", and this is what makes that true.
    """
    if getattr(error, "gate", None) in DROPS_RECORDING and frames_dir.exists():
        work.remove(frames_dir)


#: What the Quick Start stack's ``down()`` says is left of its project, by
#: compose's label (``compose.remove_project``): each kind, empty or not.
PROJECT_LEFT_KINDS = ("containers", "volumes", "networks")


def capture_video(
    slug: str,
    *,
    options: Options,
    source: build.Source,
    tree: Path,
    work: guard.WorkRoot,
    children: Children,
    versions: Mapping[str, Optional[str]],
    environ: Mapping[str, str],
    log: Callable[[str], None],
    app_trees: Optional[Mapping[str, Path]] = None,
) -> Path:
    """Record one video into ``<work root>/<slug>/capture``; its path, or raises."""
    from showcase.capture import director as directing  # Playwright, only here

    board = storyboard.load(board_path(slug))
    # Again, as the preflight did: the cache is read as the video starts.
    voice, clips = narration_clips(board, options)
    b9_fit = refuse_b9_fit(board, clips)
    built = dict(app_trees or {})
    missing = [app for app in board.apps if app not in built]
    if missing:
        raise StackError(f"{slug} records {missing[0]}, which was not built")
    gates: Dict[str, Dict[str, Any]] = {}
    started = time.monotonic()
    readings = guard.refuse_low_disk(
        [work.path], floor=options.floor, before=f"video {slug}"
    )
    video_dir = work.path / slug
    if video_dir.exists():
        work.remove(video_dir)
    capture = video_dir / "capture"
    frames_dir = capture / "frames"
    frames_dir.mkdir(parents=True)
    logs = video_dir / "logs"
    run_id = f"{time.strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(3)}"
    stack = make_stack(
        options,
        board=board,
        source=source,
        tree=tree,
        run_id=run_id,
        children=children,
        logs=logs,
        environ=environ,
        apps={app: built[app] for app in board.apps},
    )
    TEARDOWN.append(stack.down)
    with DiskSampler(work.path) as disk:
        try:
            log(f"{slug}: stack up")
            stack.up()
            if options.stack == "quickstart":
                gates["15b"] = gate(
                    True,
                    published=stack.facts["published"],
                    wanted={
                        k: [list(p) for p in v]
                        for k, v in compose.wanted_ports(options.ports).items()
                    },
                )
                gates["C3"] = gate(
                    True,
                    images=stack.facts["images"],
                    served_profile=stack.facts["served_profile"],
                )
            else:
                gates["15b"] = gate(
                    True,
                    published=stack.facts["docker_port"],
                    wanted=[str(options.ports.postgres)],
                )
                gates["C3"] = gate(
                    True,
                    **{k: v for k, v in stack.facts.items() if k.endswith("_launcher")},
                    served_profile=stack.facts["served_profile"],
                )
            # Gate 14: a fresh stack, the seed's counts exactly.
            login = _api(
                f"{stack.api_url}/api/v1/auth/login",
                body={"email": config.DEMO_ADMIN[0], "password": config.DEMO_ADMIN[1]},
            )
            token = login["access_token"]
            counts = seed_counts(stack.api_url, token)
            wanted = board.seed_counts.model_dump()
            gates["14"] = gate(counts == wanted, counted=counts, seed=wanted)
            # D84: refused in preflight when one is missing; recorded here.
            gates["D84"] = gate(
                not storyboard.departure_problems(board),
                required=[list(r) for r in storyboard.required_departures(board)],
                stated=[
                    {"scene": s.id, "kind": d.kind, "says": d.says}
                    for s in board.scenes
                    for d in s.departures
                ],
                # S2 (EM C6 of T166): where the apps' own build is said, if any.
                own_build=storyboard.own_build_scene(board),
            )
            if counts != wanted:
                raise directing.CaptureFailed(
                    "gate 14",
                    f"the stack holds {counts}, the seed makes {wanted}: not a fresh stack",
                )
            # C6: each setting the video states on screen is what the API runs
            # with, read back from its own log (only the lines matched are kept).
            read_back = interval_read_back(stack, board, override_lists.load())
            if read_back:
                gates["C6"] = gate(True, **read_back)
            if b9_fit is not None:
                # B9's fit as the preflight estimated it; record() adds the rest.
                gates["B9"] = gate(True, fit_ms=b9_fit)
            # After gate 14's count: the setup is the video's, not the seed's.
            setup_answers: List[Any] = []
            # Video 11's: the key its flags are evaluated with, and its name.
            setup_needles: List[str] = []
            setup = make_setup(
                board,
                stack.api_url,
                token,
                answers=setup_answers,
                needles=setup_needles,
                # Both stacks date flags; a setup without flags never asks.
                date_flags=getattr(stack, "date_flags", None),
            )
            if setup:
                gates["14"]["numbers"]["setup"] = setup
                log(
                    "setup, off camera: "
                    + ", ".join(
                        [s["segment"] for s in setup["segments"]]
                        + [g["group"] for g in setup.get("exclusion_groups", [])]
                        + [f["key"] for f in setup.get("flags", [])]
                    )
                )
            try:
                facts = record(
                    board,
                    stack,
                    options,
                    token,
                    frames_dir,
                    gates,
                    log,
                    work,
                    pacing=voiced.Pacing(clips),
                    setup=setup,
                    setup_answers=setup_answers,
                    setup_needles=setup_needles,
                )
            except directing.CaptureFailed as error:
                drop_recording(error, frames_dir, work)
                raise
        finally:
            log(f"{slug}: stack down")
            stack.down()
            TEARDOWN.remove(stack.down)
        left = labelled_containers(children, stack.docker_env, work.path)
        project_left: Dict[str, Any] = {}
        if options.stack == "quickstart":
            # What down() found still labelled with the project, read strictly:
            # a fact that is missing or empty would pass the gate on nothing.
            project_left = stack.facts.get("left")
            if not isinstance(project_left, dict) or set(project_left) != set(
                PROJECT_LEFT_KINDS
            ):
                raise StackError(
                    f"{stack.project}: the stack came down without saying what it"
                    f" left (left = {project_left!r}); the teardown gate is not"
                    " passed on nothing"
                )
        gates["teardown"] = gate(
            not left and not any(project_left.values()),
            labelled_containers_left=left,
            **(
                {"project": stack.project, "project_left": project_left}
                if options.stack == "quickstart"
                else {}
            ),
        )
        if left:
            raise StackError(f"labelled containers left after teardown: {left}")
    after = guard.free_bytes(work.path)
    gates["disk"] = gate(
        True,
        floor_bytes=options.floor,
        before_video_bytes=readings[0][1],
        lowest_during_bytes=disk.lowest,
        after_teardown_bytes=after,
    )
    write_capture(
        capture,
        board=board,
        source=source,
        options=options,
        versions=versions,
        facts={**facts, "voice": voice, "clips": clips},
        gates=gates,
        children=children,
        wall_seconds=time.monotonic() - started,
        stack=stack.manifest(),
        work=work,
    )
    return capture


def interval_read_back(
    stack: Any, board: storyboard.Storyboard, data: Mapping[str, object]
) -> Dict[str, Any]:
    """C6 (S4 of plan v2.2, T178 9(e)): each setting the video states on screen
    (overrides.yaml ``statement``) reached the API: the line the API writes
    when it starts with that value is in its log, once. Only the lines matched
    are kept; the log is read into this process and never written as it is
    (PE 7 of T178 14). Nothing for a video that states none; refused otherwise."""
    from showcase.capture.director import CaptureFailed

    stated = override_lists.statements(board.slug, data)
    if not stated:
        return {}
    text = stack.api_log()
    kept: Dict[str, str] = {}
    for key, value, _statement in stated:
        wanted = override_lists.log_line(key, value)
        lines = incidents.log_lines(text, wanted)
        if len(lines) != 1:
            # What the API said instead: the same line with its own value.
            said = incidents.log_lines(
                text, override_lists.STATED[key][1].split("{value}")[0]
            )
            raise CaptureFailed(
                "C6",
                f"the API's log holds {len(lines)} line(s) {wanted!r}, and says"
                f" {said[:2]}: the screen's statement would not be true",
            )
        kept[key] = lines[0]
    return {"lines": kept}


def make_stack(
    options: Options,
    *,
    board: storyboard.Storyboard,
    source: build.Source,
    tree: Path,
    run_id: str,
    children: Children,
    logs: Path,
    environ: Mapping[str, str],
    apps: Mapping[str, Path],
) -> Any:
    """The video's stack: the Quick Start's compose stack, or the uvicorn one."""
    if options.stack == "quickstart":
        return compose.QuickstartStack(
            tree=tree,
            ports=options.ports,
            profile=options.profile,
            commit=source.commit,
            run_id=run_id,
            children=children,
            logs=logs,
            parent=environ,
            apps=apps,
            overrides=override_lists.override_list(
                board, options.ports, override_lists.load()
            ),
        )
    return Stack(
        tree=tree,
        ports=options.ports,
        profile=options.profile,
        run_id=run_id,
        children=children,
        logs=logs,
        parent=environ,
        apps=dict(apps),
    )


def context_zone(board: storyboard.Storyboard) -> Dict[str, Any]:
    """What the capture's browser context is given beyond its fixed arguments:
    the storyboard's ``time_zone`` and ``locale`` when it pins them, and
    nothing when it does not (the browser then takes the machine's, as it
    always has)."""
    zone: Dict[str, Any] = {}
    if board.time_zone is not None:
        zone["timezone_id"] = board.time_zone
    if board.locale is not None:
        zone["locale"] = board.locale
    return zone


#: QA 5a: the zone and the locale the page runs in, as it resolves them.
RESOLVED_ZONE_JS = (
    "() => [Intl.DateTimeFormat().resolvedOptions().timeZone, navigator.language]"
)


#: Gate 10/1's question to the API, asked from the page with the page's own token.
WHO_JS = """async () => {
  const token = localStorage.getItem('experimently.token');
  const answer = await fetch('/api/v1/auth/me', {headers: {Authorization: 'Bearer ' + token}});
  return answer.ok ? (await answer.json()).email : 'HTTP ' + answer.status;
}"""


def record(
    board: storyboard.Storyboard,
    stack: Any,
    options: Options,
    token: str,
    frames_dir: Path,
    gates: Dict[str, Dict[str, Any]],
    log: Callable[[str], None],
    work: guard.WorkRoot,
    pacing: Optional[voiced.Pacing] = None,
    setup: Optional[Mapping[str, Any]] = None,
    setup_answers: Sequence[Any] = (),
    setup_needles: Sequence[str] = (),
) -> Dict[str, Any]:
    """The browser part of a capture: self-test, scenes, end state, recorded-data gates."""
    from docs_runner import redaction
    from playwright.sync_api import sync_playwright

    from showcase.capture import director as directing
    from showcase.capture import gates as judge

    redactor = redaction.Redactor()
    redactor.add(token)
    # The setup's answers (made before the redactor): each credential in them
    # is a needle from now on, as every page answer's is.
    for answer in setup_answers:
        redaction.register_credentials(answer, redactor)
    # Video 11's setup key and its name (PE 3): needles from now on.
    for value in setup_needles:
        redactor.add(value)
    ports = options.ports
    forbidden = forbidden_text(board, ports)
    #: Keys the run read from a file (the StreamPulse server key), and the
    #: values video 11's setup made (its key and the key's name): gate 6 must
    #: be looking for each, as read (PE 5).
    read_keys: List[str] = list(setup_needles)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(env=guard.tool_env())
        try:
            # Service workers blocked: a request a worker made would be the
            # worker's, not a page's, and no page listener would see it.
            context = browser.new_context(
                viewport=dict(config.VIEWPORT),
                device_scale_factor=1,
                service_workers="block",
                **context_zone(board),
            )
            page = context.new_page()
            counted = board.end_state.experiment
            # Video 4's incident (S4, S5, B9, gate 10/4), or None.
            incident = (
                incidents.Incident(
                    board,
                    api=incidents.Api(stack.api_url, token),
                    stack=stack,
                    keys=read_keys,
                    interval_s=incident_interval_s(board),
                    log=log,
                )
                if board.end_state.rollback is not None
                else None
            )
            director = directing.Director(
                context=context,
                page=page,
                frames=frames_dir,
                dashboard=stack.dashboard_url,
                api_port=ports.api,
                dashboard_port=ports.dashboard,
                redactor=redactor,
                forbidden=forbidden,
                work=work,
                resolve=lambda name: experiment_id(stack.api_url, token, name),
                pacing=pacing,
                apps={app: ports.app(app) for app in board.apps},
                app_ready=lambda app: app_ready(
                    stack.api_url, token, app, made=counted
                ),
                visitor_apps=visitor_apps(board),
                marks=(
                    tuple(s.drawn for s in counted.on_camera_shoppers)
                    if counted
                    else ()
                ),
                # C4 (S6): the invites the video makes, and what it masks.
                invites=len(board.end_state.team.invitees)
                if board.end_state.team
                else 0,
                masks=masked(board),
                resolve_flag=lambda name: flag_id(stack.api_url, token, name),
                at_cue=incident.at_cue if incident is not None else None,
                required=required_texts(board, stack.apps),
            )
            director.install()
            # Gate 3: the page is the frame's size at scale 1, before anything is recorded.
            size = page.evaluate("[innerWidth, innerHeight, devicePixelRatio]")
            wanted = [config.VIEWPORT["width"], config.VIEWPORT["height"], 1]
            if size != wanted:
                raise directing.CaptureFailed(
                    "gate 3", f"the page is {size}, not {wanted}"
                )
            # C1: the overlay lands where the page is, before any scene.
            page.goto(stack.dashboard_url + "/")
            director.settle()
            # The zoom as Chromium computed it, not the constant that asked for it.
            zoom = director.measure_zoom()
            gates["C1"] = gate(
                True,
                zoom=zoom,
                **director.self_test_overlay(
                    # Left of centre, so a ring drawn 4/3 too far still lands
                    # in the frame and the refusal can say by how much.
                    storyboard.Locator(role="link", name="Get started", exact=True)
                ),
                zoom_target=directing.ZOOM_TARGET,
            )
            log("overlay self-test passed")
            # QA 5a: a board that pins its zone and locale runs in them, as the
            # page itself resolves them; refused before any scene otherwise.
            zone: Optional[Tuple[bool, Dict[str, Any], str]] = None
            if board.time_zone is not None and board.locale is not None:
                resolved = page.evaluate(RESOLVED_ZONE_JS)
                zone = judge.zone_end(board.time_zone, board.locale, *resolved)
                if not zone[0]:
                    raise directing.CaptureFailed("gate 10", zone[2])
            refuse_unquoted_code(board, stack.tree)
            users = Users(
                board.traffic,
                stack.api_url,
                token,
                redactor,
                log,
                rate=(
                    config.TRAFFIC_REQUESTS_PER_SECOND
                    if options.stack == "quickstart"
                    else None
                ),
            )
            TEARDOWN.append(users.stop)
            # Gate 10/5 (S8c): the users before the first scene, off camera,
            # so the end state can tell which ones the video added.
            team_before = (
                users_listed(stack.api_url, token)
                if board.end_state.team is not None
                else []
            )
            try:
                for scene in board.scenes:
                    before_scene(
                        scene,
                        users=users,
                        warm=lambda name: warm_results(stack.api_url, token, name),
                        stack=stack,
                        director=director,
                        redactor=redactor,
                        read_keys=read_keys,
                        log=log,
                        incident=incident,
                        clear=lambda name: clear_decision_criteria(
                            stack.api_url,
                            token,
                            name,
                            log=log,
                            keep=lambda answer: redaction.register_credentials(
                                answer, redactor
                            ),
                        ),
                    )
                    log(f"scene {scene.id}")
                    shown = with_traffic_minutes(scene, users.report)
                    if incident is not None:
                        # S5: the card after the wait says the gap it hides.
                        shown = incident.with_minutes(shown, director)
                    director.scene(shown)
                    if incident is not None:
                        incident.after_scene(scene, director)
            finally:
                users.stop()
                TEARDOWN.remove(users.stop)
            director.check_events()
            # C4 (S6): the positive count, before anything is judged on screen.
            invites = director.check_invites()
            gates["12"] = gate(
                director.tally.scenes_run == [s.id for s in board.scenes],
                ran=director.tally.scenes_run,
                storyboard=[s.id for s in board.scenes],
                # Typed as shown: each type step's field, read back (lengths).
                typed=director.tally.typed,
                # Each date step's field, read back, on a storyboard that has one.
                **({"dated": director.tally.dates} if director.tally.dates else {}),
            )
            # Gate 10: the end state, through the API.
            who = page.evaluate(WHO_JS)
            end = board.end_state
            numbers: Dict[str, Any] = {
                "signed_in_as": who,
                "storyboard": end.model_dump(),
            }
            why = [] if who == end.signed_in_as else [f"signed in as {who!r}"]
            if end.experiments_listed is not None:
                listed = director.listed_rows
                total = int(
                    _api(f"{stack.api_url}/api/v1/experiments/", token)["total"]
                )
                numbers.update(experiments_listed=listed, experiments_in_api=total)
                if not listed == total == end.experiments_listed:
                    why.append(f"{listed} experiments listed, {total} in the API")
            if end.experiment is not None:
                ok, made, reason = users.end_state(
                    end.experiment, director.readings, observed=director.tally
                )
                numbers["experiment"] = made
                if not ok:
                    why.append(reason)
            if end.flag is not None:
                # After the last frame: a flag's declared answers are read here.
                ok, made, reason = flag_state(
                    end.flag, stack.api_url, token, director.readings, redactor
                )
                numbers["flag"] = made
                if not ok:
                    why.append(reason)
            if zone is not None:
                numbers["zone"] = zone[1]
            if end.design is not None:
                ok, made, reason = design_state(
                    end.design,
                    stack.api_url,
                    token,
                    director.readings,
                    board.seed_counts.experiments,
                    board=board,
                    setup=setup,
                    dated=director.dates,
                )
                numbers["design"] = made
                if not ok:
                    why.append(reason)
            if end.stale is not None:
                # S2: after the last frame, the list read again, judged with
                # the setup's updated_at and what the page drew.
                ok, made, reason = stale_state(
                    end.stale,
                    stack.api_url,
                    token,
                    director.readings,
                    director.counts,
                    setup,
                )
                numbers["stale"] = made
                if not ok:
                    why.append(reason)
            for made_end in end.calculations:
                ok, made, reason = judge.calculation_end(
                    made_end, shown=director.readings.get(made_end.shown)
                )
                numbers.setdefault("calculations", []).append(made)
                if not ok:
                    why.append(reason)
            if end.team is not None:
                ok, made, reason = judge.team_end(
                    end.team,
                    before=team_before,
                    after=users_listed(stack.api_url, token),
                    shown=director.readings.get(end.team.shown),
                )
                numbers["team"] = made
                if not ok:
                    why.append(reason)
            if end.rollback is not None and incident is not None:
                # Gate 10/4 (S8a): the API's log, read into this process; its
                # rollback lines counted, and the rest written only redacted.
                text = stack.api_log()
                write_redacted(stack.logs / "api.log", text, redactor)
                ok, made, reason = incident.end_state(
                    director.readings,
                    director.tally.rollback_posts,
                    incidents.rollback_log_counts(text, end.rollback.key),
                )
                numbers["rollback"] = made
                if not ok:
                    why.append(reason)
            gates["10"] = gate(not why, **numbers)
            if why:
                raise directing.CaptureFailed(
                    "gate 10",
                    "; ".join(why) + f"; the storyboard ends with {end.model_dump()}",
                )
            # T178 condition 5: one context, the capture's own, at teardown.
            contexts = refuse_other_contexts(browser, context)
        finally:
            browser.close()
    tally = director.tally
    entries = director.recorder.finish()
    duration = director.recorder.now()
    lumas = frame_stats(frames_dir, entries)
    still = director.still_spans
    checks = {
        "3": _merge(
            judge.frame_times(entries),
            {
                "viewport": dict(config.VIEWPORT),
                "device_scale_factor": 1,
                "frames_off_size": tally.frames_bad_size,
            },
        )
        if tally.frames_bad_size == 0
        else (
            False,
            {"frames_off_size": tally.frames_bad_size},
            "frames off the viewport size",
        ),
        "6": _merge(
            judge.needle_count(config.STATIC_NEEDLES, redactor.values, read_keys),
            {
                "page_checks": tally.needle_checks,
                "hits": 0,
                "unread_answers": len(tally.unread),
            },
        ),
        "9": (True, {"checks": tally.focus_checks, "cues": len(director.cues)}, ""),
        "U1": (True, {"checks": tally.header_checks}, ""),
        "U2": (
            tally.number_checks == len(director.cues),
            {"checks": tally.number_checks, "numbered_cues": tally.numbered_cues},
            "a cue's numbers were not checked",
        ),
        "U4": (True, {"checks": tally.forbidden_checks, "texts": list(forbidden)}, ""),
        "11": eleven(
            (
                not (tally.server_errors or tally.page_errors),
                {
                    "checks": tally.broken_checks,
                    "responses": tally.responses,
                    "server_errors": tally.server_errors,
                    "page_errors": tally.page_errors,
                },
                "a 5xx or a page error",
            ),
            judge.freeze(entries, duration, tally.holds_ms, still),
            judge.black(entries, lumas, duration, still),
        ),
        "15c": (not tally.refused, {"refused": tally.refused}, "a refused request"),
        # EM C8 of T166: a 429 on any page request refuses the take.
        "C8": (
            not tally.rate_limited,
            {"rate_limited": tally.rate_limited},
            "a page request was answered 429",
        ),
        # C4 of T149 (S6 of plan v2.2): the invites the video made, each one's
        # password captured, and the masks; ``check_invites`` refused above
        # when they were not, so this records what it counted.
        "C4": (True, invites, ""),
        # P2 (PE 6): the whole context's listeners; per app, armed and counted.
        "P2": _merge(
            judge.app_answers(tally.apps),
            {
                "armed": director.armed,
                "new_pages": tally.new_pages,
                "unknown_keys": tally.unknown_keys,
                "failed_requests": tally.failed_events,
                # T178 condition 5: the visitors set, and the one context.
                "visitors": director.visitor_numbers(),
                "contexts_at_teardown": contexts,
            },
        )
        if not (tally.new_pages or tally.unknown_keys or tally.visitor_refusals)
        else (
            False,
            {
                "new_pages": tally.new_pages,
                "unknown_keys": tally.unknown_keys,
                "visitors_refused": tally.visitor_refusals,
            },
            "a page outside the storyboard, a key that is not a needle, or a"
            " visitor the storyboard does not declare",
        ),
        # C9: a click on a select and a choice not held are refused at the
        # step; this is their count, and the choices as held.
        "C9": (
            all(choice["ok"] for choice in tally.choices),
            {
                "choices": len(tally.choices),
                "options": [choice["option"] for choice in tally.choices],
                "held_ms": [choice["held_ms"] for choice in tally.choices],
            },
            "a select was not held on its option",
        ),
        "U5": judge.payoff_still(entries, tally.payoffs),
    }
    if director.required:
        # A5: refused at the first cue that lacked the text; this is the count.
        scenes = [s.id for s in board.scenes if s.app in director.required]
        checks["A5"] = (
            len(tally.required_checks) == len(scenes),
            {"checks": len(tally.required_checks), "texts": dict(director.required)},
            f"{len(tally.required_checks)} required-text checks for {len(scenes)} scenes",
        )
    if any(app in config.APP_FIT for app in board.apps):
        # A6: refused at the step that cut the phone off; this is the count.
        checks["A6"] = (
            tally.fit_checks > 0,
            {"checks": tally.fit_checks, "least_room_px": tally.fit_least_px},
            "the app's frame was never checked for its fit",
        )
    if incident is not None:
        # S4, B9 and S5 (U3) each refused where it failed; these record what
        # each found. The story, the crash's counts and b; the anchor, the
        # fit and the rollback's time against B9's last frame; the card.
        found = incident.numbers
        checks["S4"] = (
            True,
            {k: found.get(k) for k in ("interval_s", "story", "crashes", "rollback")},
            "",
        )
        fit = (gates.get("B9") or {}).get("numbers", {}).get("fit_ms")
        checks["B9"] = (
            True,
            {"anchor": found.get("anchor"), "fit_ms": fit, **(found.get("b9") or {})},
            "",
        )
        checks["U3"] = (True, dict(found.get("card") or {}), "")
    if director.pacing.narrated:
        checks.update(voiced_checks(director, board))
    failed = []
    for name, (ok, numbers, why) in checks.items():
        gates[name] = gate(ok, **numbers)
        if not ok:
            failed.append(f"{name}: {why}")
    if len(director.cues) * 2 != tally.focus_checks:
        failed.append(
            f"9: {tally.focus_checks} focus checks for {len(director.cues)} cues"
        )
    if failed:
        raise directing.CaptureFailed("capture", "; ".join(failed))
    return {
        "entries": entries,
        "duration_ms": duration,
        "cues": director.cues,
        "needles": sorted(set(config.STATIC_NEEDLES) | set(redactor.values)),
        "zoom": zoom["body"],
    }


def before_scene(
    scene: storyboard.Scene,
    *,
    users: Any,
    warm: Callable[[str], None],
    stack: Any,
    director: Any,
    redactor: Any,
    read_keys: List[str],
    log: Callable[[str], None],
    incident: Any = None,
    clear: Optional[Callable[[str], Any]] = None,
) -> None:
    """Everything that runs off camera before *scene*, in this order: the
    storyboard's traffic (started, finished, or run: both), its results asked
    for, then its ``off_camera`` list: an app's seed, the visitor the scene
    is filmed as (``Director.set_visitor``: the app's init script the first
    time, the declared switch after), a made experiment's decision criteria
    removed (*clear*, ``clear_decision_criteria``; refused when none is
    given), or a step of video 4's incident (``incident.Incident.step``: the
    rollout script, the crashes, the wait)."""
    if scene.traffic in ("start", "run"):
        users.start()
    if scene.traffic in ("finish", "run"):
        users.finish()
    for name in scene.warm_results:
        warm(name)
    for item in scene.off_camera:
        if isinstance(item, storyboard.Visitor):
            director.where = f"scene {scene.id}, off camera"
            set_as = director.set_visitor(scene.app, item.visitor)
            log(
                f"{scene.app} visitor {set_as['visitor']}, off camera ({set_as['how']})"
            )
            continue
        if isinstance(item, storyboard.SeedApp):
            log(f"seed {item.seed}, off camera")
            server = stack.seed_app(item.seed, history=item.history)
            if server is not None:
                keep_private(server, redactor, stack.children, read_keys)
            continue
        if isinstance(item, storyboard.ClearDecisionCriteria):
            if clear is None:
                raise StackError(
                    f"scene {scene.id}: clear_decision_criteria is given nothing"
                    " to run it (before_scene's clear)"
                )
            director.where = f"scene {scene.id}, off camera"
            clear(item.clear_decision_criteria)
            continue
        if incident is None:
            raise StackError(
                f"scene {scene.id}: {type(item).__name__} runs only in a video"
                " whose end state is a rollback"
            )
        director.where = f"scene {scene.id}, off camera"
        incident.step(item, director)


def voiced_checks(director: Any, board: storyboard.Storyboard) -> Dict[str, Any]:
    """A narrated capture's own gates: G2's count and G20's beats."""
    from showcase.capture import gates as judge

    tally = director.tally
    sentences = len(storyboard.narration_lines(board))
    ok, numbers, why = judge.narration_tally(tally.narration_checks, sentences)
    beats = len(director.pacing.beats)
    return {
        "G2": (ok, {**numbers, "spoken": tally.spoken}, why),
        "G20": (
            len(tally.voiced_beats) == beats,
            {"narrated_beats": beats, "beats": tally.voiced_beats},
            f"{len(tally.voiced_beats)} narrated beats paced of {beats}",
        ),
    }


def keep_private(
    value: str, redactor: Any, children: Children, read_keys: List[str]
) -> None:
    """A key the run read from a file: a needle from now on, and never given to
    a child (argv or environment). It is held in this process only."""
    redactor.add(value)
    if value not in children.private:
        children.private.append(value)
    if value not in read_keys:
        read_keys.append(value)


def app_ready(
    api_url: str,
    token: str,
    app: str,
    *,
    made: Optional[storyboard.ExperimentEnd] = None,
) -> Dict[str, Any]:
    """Off camera, before an app is first loaded: every experiment and flag the
    app's seed (or the video) made is ACTIVE, through the API; the numbers.

    Refused (``StackError``) when there are none, or when one is not active;
    and, when the video makes an experiment with the app's key (*made*), unless
    exactly that one, by its name, holds the key: the app would otherwise
    assign against an experiment the video did not make (its seed's own).
    """
    prefix = config.APP_KEY_PREFIX[app]
    found: Dict[str, Any] = {}
    for kind, path in (
        ("experiments", "/api/v1/experiments/?limit=100"),
        ("feature_flags", "/api/v1/feature-flags/?limit=100"),
    ):
        answer = _api(api_url + path, token)
        items = answer.get("items") or []
        if int(answer.get("total", len(items))) > len(items):
            raise StackError(f"{app}: more {kind} than one page holds")
        mine = [i for i in items if str(i.get("key") or "").startswith(prefix)]
        idle = [i.get("key") for i in mine if str(i.get("status")).lower() != "active"]
        if not mine:
            raise StackError(f"{app}: no {kind} keyed {prefix}*; did its seed run?")
        if idle:
            raise StackError(f"{app}: {kind} not active before its first load: {idle}")
        found[kind] = len(mine)
        if kind == "experiments" and made is not None and made.key.startswith(prefix):
            ours = [i for i in mine if i.get("key") == made.key]
            if len(ours) != 1 or ours[0].get("name") != made.name:
                raise StackError(
                    f"{app}: {made.key} is held by {[i.get('name') for i in ours]}"
                    f" before its first load, not by {made.name!r}, the experiment"
                    " the video made: the app would assign against another one"
                )
            found["made_on_camera"] = made.key
    return found


def masked(board: storyboard.Storyboard) -> Tuple[str, ...]:
    """Every element a scene of the storyboard masks (C4), each once, in order.

    The capture masks them for the whole video: the dashboard moves between
    pages without loading a new document, so the masks must be in the one the
    scene's page was loaded as, before it was."""
    found: List[str] = []
    for scene in board.scenes:
        for testid in scene.masks:
            if testid not in found:
                found.append(testid)
    return tuple(found)


def users_listed(api_url: str, token: str) -> List[Dict[str, Any]]:
    """Every account, through the API (gate 10/5): one page, or refused."""
    answer = _api(f"{api_url}/api/v1/users/?limit=100", token)
    items = answer.get("items") or []
    if int(answer.get("total", len(items))) > len(items):
        raise StackError("more users than one page of the API holds")
    return list(items)


def visitor_apps(board: storyboard.Storyboard) -> Tuple[str, ...]:
    """The apps the storyboard films as declared visitors (T178 condition 5)."""
    return tuple(
        app
        for app in board.apps
        if any(s.app == app and s.visitor is not None for s in board.scenes)
    )


def refuse_other_contexts(browser: Any, made: Any) -> int:
    """T178 condition 5: the capture makes one browser context. At teardown,
    any other in ``browser.contexts`` refuses the take; the count, or raises."""
    from showcase.capture import director as directing

    found = list(browser.contexts)
    others = [context for context in found if context is not made]
    if others or made not in found:
        raise directing.CaptureFailed(
            "S1",
            f"the browser holds {len(found)} contexts at teardown, {len(others)} of"
            " them not the capture's one: a second context watched by none of its"
            " guards or listeners",
        )
    return len(found)


def _api_with_key(url: str, api_key: str) -> Any:
    """A GET with an API key (``X-API-Key``), as an app or the SDKs make it."""
    request = urllib.request.Request(url, headers={"X-API-Key": api_key})
    with guard.http_opener().open(request, timeout=60) as answer:
        return json.load(answer)


def eleven(broken, frozen, dark):
    """Gate 11's three halves, one verdict: the page, the freeze and the dark checks."""
    ok = broken[0] and frozen[0] and dark[0]
    why = "; ".join(v[2] for v in (broken, frozen, dark) if not v[0])
    return ok, {"page": broken[1], "freeze": frozen[1], "black": dark[1]}, why


def _merge(verdict, extra):
    ok, numbers, why = verdict
    return ok, {**numbers, **extra}, why


def refuse_unquoted_code(board: storyboard.Storyboard, tree: Path) -> None:
    """A code card shows the recorded release's docs, line for line (C10)."""
    from showcase.capture import director as directing

    for scene in board.scenes:
        code = scene.card.code if scene.card is not None else None
        if code is None:
            continue
        page = tree / code.doc
        problems = (
            storyboard.quoted_lines(page.read_text(encoding="utf-8"), code)
            if page.is_file()
            else [f"{code.doc} is not in the recorded tree"]
        )
        if problems:
            raise directing.CaptureFailed(
                "C10 copy", f"scene {scene.id}: {'; '.join(problems)}"
            )


#: The longest the storyboard's traffic may take (video 2's card says "minutes";
#: 63,000 users took 6 minutes unpaced on a local stack, and need about 12 at
#: the Quick Start's default SDK limit).
TRAFFIC_MAX_S = 1200.0
#: In a card's headline or note: the measured time the traffic took (EM C8).
TRAFFIC_MINUTES = storyboard.TRAFFIC_MINUTES
#: ``12 minutes``: a measured time, to the nearest minute (at least 1); the
#: card after video 4's wait says its gap the same way (S5).
minutes_text = incidents.minutes_text


def with_traffic_minutes(
    scene: storyboard.Scene, report: Optional[traffic.Report]
) -> storyboard.Scene:
    """*scene*, its card saying how long the traffic took, as measured.

    Only a scene that finishes the traffic (``finish``, or ``run``: started
    and finished before it) may name it; refused elsewhere.
    """
    card = scene.card
    if card is None or not any(
        TRAFFIC_MINUTES in (text or "") for text in (card.headline, card.note)
    ):
        return scene
    if scene.traffic not in ("finish", "run") or report is None:
        raise StackError(
            f"scene {scene.id} names {TRAFFIC_MINUTES} before the traffic finished"
        )
    said = minutes_text(report.wall_seconds)
    update = {
        name: getattr(card, name).replace(TRAFFIC_MINUTES, said)
        for name in ("headline", "note")
        if getattr(card, name)
    }
    return scene.model_copy(update={"card": card.model_copy(update=update)})


class Users:
    """The storyboard's simulated users (``traffic``), off camera, between scenes.

    ``start``: look up the experiment the video made, make an API key for it
    (its value is a needle from then on), and send until the first users are
    in. ``finish``: wait for the last. ``end_state``: gate 10's half for the
    experiment. Nothing at all for a storyboard without traffic.
    """

    def __init__(
        self,
        plan: Optional[storyboard.Traffic],
        api_url: str,
        token: str,
        redactor: Any,
        log: Callable[[str], None],
        rate: Optional[float] = None,
    ):
        self.traffic = plan
        #: Requests a second (EM C8 of T166), or None: unpaced.
        self.rate = rate
        self.api_url = api_url
        self.token = token
        self.redactor = redactor
        self.log = log
        self.sender: Optional[traffic.Sender] = None
        self.report: Optional[traffic.Report] = None

    def start(self) -> None:
        assert self.traffic is not None
        named = experiments_named(self.api_url, self.token, self.traffic.experiment)
        if len(named) != 1 or not named[0].get("key"):
            raise StackError(
                f"traffic: {len(named)} experiments named {self.traffic.experiment!r}"
            )
        made = traffic.plan(self.traffic, str(named[0]["key"]))
        key = _api(
            f"{self.api_url}/api/v1/api-keys",
            self.token,
            body={"name": "Showcase traffic"},
        )["key"]
        self.redactor.add(key)
        self.sender = traffic.Sender(
            made,
            api_url=self.api_url,
            api_key=key,
            workers=self.traffic.workers,
            rate=self.rate,
        )
        self.log(f"traffic: {len(made.users)} users for {made.key}, off camera")
        self.sender.start()
        self.sender.wait_for(self.traffic.first, timeout=120)

    def finish(self) -> None:
        assert self.sender is not None
        total = len(self.sender.plan.users)
        self.report = self.sender.finish(
            # The card says the traffic took minutes: refused past twenty.
            timeout=TRAFFIC_MAX_S,
            progress=lambda sent: self.log(f"traffic: {sent} of {total} users in"),
        )
        self.log(f"traffic: all {total} users in")

    def stop(self) -> None:
        if self.sender is not None:
            self.sender.stop()

    def end_state(
        self,
        end: storyboard.ExperimentEnd,
        readings: Mapping[str, str],
        observed: Any = None,
    ) -> Tuple[bool, Dict[str, Any], str]:
        """Gate 10's half for the experiment; *observed* is the director's tally
        (its assign answers, events and drawn testids) when the storyboard
        films shoppers (S8b)."""
        from showcase.capture import gates as judge

        if self.sender is None or self.report is None:
            return False, {}, "the traffic never finished"
        named = experiments_named(self.api_url, self.token, end.name)
        results = None
        sample_size = None
        if len(named) == 1:
            results = _api(
                f"{self.api_url}/api/v1/results/{named[0]['id']}", self.token
            )
            # As the results page asks for it: the server's own inputs (#1257).
            sample_size = _api(
                f"{self.api_url}/api/v1/results/{named[0]['id']}/sample-size",
                self.token,
            )
        shoppers = None
        added: Mapping[str, Mapping[str, int]] = judge.no_shoppers()
        if end.on_camera_shoppers:
            if observed is None:
                return False, {}, "the on-camera shoppers were never observed"
            shoppers = judge.shoppers_end(
                end,
                event=self.sender.plan.event,
                assigns=observed.assigns,
                # P24: read with the traffic's API key, as an app would.
                api_assignments={
                    s.visitor: _api_with_key(
                        f"{self.api_url}/api/v1/tracking/assignments/{s.visitor}",
                        self.sender.api_key,
                    )
                    for s in end.on_camera_shoppers
                },
                marks=observed.marks,
                events=observed.events,
            )
            added = shoppers[3]
        made = self.sender.plan
        ok, numbers, why = judge.experiment_end(
            end,
            named=named,
            results=results,
            planned=made.split,
            report=self.report.by_arm,
            # Fisher's exact test on what the platform must count: the
            # traffic's answered users and the shoppers on camera together.
            oracle_p=traffic.generator().fisher_p_value(
                judge.with_shoppers(self.report.by_arm, added)
            ),
            shown=readings.get(end.shown),
            sample_size=sample_size,
            planned_shown=readings.get(end.planned),
            effect_shown=readings.get(end.effect),
            shoppers=shoppers,
        )
        numbers["traffic"] = self.report.as_numbers()
        numbers["planned_p_value"] = made.p_value
        return ok, numbers, why


def warm_results(api_url: str, token: str, name: str) -> None:
    """Ask for an experiment's results off camera, so the page loads them warm."""
    ident = experiment_id(api_url, token, name)
    for path in (
        f"/api/v1/results/{ident}?correction_method=benjamini_hochberg&confidence_level=0.95",
        f"/api/v1/results/{ident}/daily",
        f"/api/v1/results/{ident}/sample-size",
    ):
        _api(api_url + path, token)


def clear_decision_criteria(
    api_url: str,
    token: str,
    name: str,
    *,
    log: Callable[[str], None],
    keep: Callable[[Any], None],
    send: Optional[Callable[..., Tuple[int, Any]]] = None,
) -> Dict[str, Any]:
    """Off camera, before its scene: the decision criteria of the experiment
    the video made (``storyboard.ClearDecisionCriteria``), removed while it is
    a draft. Its id is ``experiment_id``'s, the lookup the director opens the
    page with, so the experiment cleared is the one filmed. Then, through
    ``offcamera.send`` when no *send* is given (exact statuses, no redirect):

    1. ``GET /api/v1/experiments/{id}``, exactly 200: a draft whose
       ``decision_criteria`` is an object with something in it, or refused:
       with nothing to clear, the departure the scene states would be false;
    2. ``PUT /api/v1/experiments/{id}`` with ``{"decision_criteria": null}``,
       exactly 200: the same id, still a draft, and the key present and null,
       or refused (an answer without the key did not clear anything).

    Each answer goes to *keep* (the run's redactor), as the setup's do, and is
    never recorded whole; one line goes to *log*. Returns the criteria removed.
    """
    from showcase.capture import offcamera

    send = send or (
        lambda api, tok, method, path, body, status: (
            status,
            _api(api + path, tok, body),
        )
    )
    ident = experiment_id(api_url, token, name)
    path = f"/api/v1/experiments/{ident}"
    where = f"clear_decision_criteria {name!r}"
    try:
        _status, draft = send(api_url, token, "GET", path, None, 200)
    except offcamera.CallRefused as error:
        raise StackError(f"{where}: {error}") from None
    keep(draft)
    if not isinstance(draft, dict) or draft.get("status") != "draft":
        got = draft.get("status") if isinstance(draft, dict) else draft
        raise StackError(
            f"{where}: it is {str(got)[:200]!r}, not a draft: its decision"
            " criteria are fixed once it starts"
        )
    criteria = draft.get("decision_criteria")
    if not isinstance(criteria, dict) or not criteria:
        raise StackError(
            f"{where}: it has no decision criteria to clear"
            f" ({str(criteria)[:200]}): the departure the scene states would be"
            " false"
        )
    try:
        _status, cleared = send(
            api_url, token, "PUT", path, {"decision_criteria": None}, 200
        )
    except offcamera.CallRefused as error:
        raise StackError(f"{where}: {error}") from None
    keep(cleared)
    if (
        not isinstance(cleared, dict)
        or str(cleared.get("id")) != ident
        or cleared.get("status") != "draft"
    ):
        got = (
            {key: cleared.get(key) for key in ("id", "status")}
            if isinstance(cleared, dict)
            else cleared
        )
        raise StackError(
            f"{where}: the PUT was answered with {str(got)[:200]}, not the draft"
            f" {ident}"
        )
    if "decision_criteria" not in cleared:
        raise StackError(
            f"{where}: the PUT's answer has no decision_criteria: the API did not"
            " take the change, so nothing was cleared"
        )
    if cleared["decision_criteria"] is not None:
        raise StackError(
            f"{where}: the PUT's answer still holds decision criteria"
            f" {str(cleared['decision_criteria'])[:200]}"
        )
    were = json.dumps(criteria, sort_keys=True)[:200]
    log(f"decision criteria cleared off camera for {name!r} (were {were})")
    return criteria


# ---------------------------------------------------------------------------
# The capture directory
# ---------------------------------------------------------------------------


def write_capture(
    capture: Path,
    *,
    board: storyboard.Storyboard,
    source: build.Source,
    options: Options,
    versions: Mapping[str, Optional[str]],
    facts: Mapping[str, Any],
    gates: Dict[str, Dict[str, Any]],
    children: Children,
    wall_seconds: float,
    stack: Optional[Mapping[str, Any]] = None,
    work: Optional[guard.WorkRoot] = None,
) -> None:
    from showcase.capture import gates as judge

    ok, numbers, why = judge.child_environments(children.started)
    numbers["kinds"] = sorted({str(c.get("kind")) for c in children.started})
    gates["env"] = gate(ok, **numbers)
    gates["15a"] = gate(
        True,
        ports=options.ports.as_dict(),
        reserved=list(config.RESERVED_PORTS),
        programs_checked=len(children.started),
    )
    if not ok:
        raise guard.Refused(f"EM condition 10: {why}")
    gates["12"]["numbers"]["wall_seconds"] = round(wall_seconds, 1)
    lines = [
        json.dumps({"file": e["file"], "t_ms": e["t_ms"]}) for e in facts["entries"]
    ]
    (capture / "frames.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    cues = {
        "slug": board.slug,
        "title": board.title,
        "version": f"v{source.version}",
        "duration_ms": int(facts["duration_ms"]),
        "cues": facts["cues"],
    }
    (capture / "cues.json").write_text(
        json.dumps(cues, indent=2) + "\n", encoding="utf-8"
    )
    write_private(capture / "needles.txt", "\n".join(facts["needles"]) + "\n")
    voice = facts.get("voice", contract.SILENT)
    if voice != contract.SILENT:
        assert work is not None
        tiled = voiced.write_voice(
            capture, voice=voice, clips=facts["clips"], cues=facts["cues"], work=work
        )
        gates["G20"]["numbers"]["tile"] = tiled
    manifest = {
        "ref": source.ref,
        "commit": source.commit,
        "next_version": versions.get("next_used"),
        "lock_next_version": versions.get("next_lockfile"),
        "profile": options.profile,
        "viewport": dict(contract.VIEWPORT),
        # Measured on <body> at the capture's start (C1), not config.ZOOM.
        "zoom": round(facts["zoom"], 6),
        "page_h": contract.PAGE_H,
        "band_h": contract.BAND_H,
        # The narrating voice (voice.json and voice/ beside), or "none".
        "voice": voice,
        "gates": gates,
        # What the approval record names: the stack, its project and images
        # (EM C1, C5 of T166). The render refuses any stack but quickstart.
        "stack": dict(stack or {"name": "uvicorn"}),
        # T178 condition 6: each demo app's lockfile and installed versions,
        # checked against the ref's before it was built (none for videos 1-3).
        "apps": {app: versions.get("apps", {}).get(app) for app in board.apps},
        # The tool's own checkout: the commit the run started from, and clean
        # only if it was clean then and now, at that commit. A dirty tree is
        # recorded, not refused. Intent, not enforced here: a final's approval
        # step, kept outside this repository, checks commit and clean against
        # the reviewed commit (build.tool_record).
        "tool": build.tool_record(
            versions.get("tool"), build.tool_checkout(options.repo)
        ),
    }
    (capture / "manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    contract.validate_capture_dir(capture)


# ---------------------------------------------------------------------------
# The invocation
# ---------------------------------------------------------------------------


def parse_args(argv: List[str], environ: Mapping[str, str]) -> Options:
    import argparse

    parser = argparse.ArgumentParser(
        prog="showcase.py",
        description="Capture a product walkthrough from a local stack (#1066).",
    )
    parser.add_argument("video", help=f"{', '.join(config.VIDEOS)} or all")
    parser.add_argument(
        "--ref", default=config.DEFAULT_REF, help="the tag or commit to record"
    )
    parser.add_argument("--profile", default="core")
    parser.add_argument(
        "--stack",
        default=config.FINAL_STACK,
        help="quickstart (the Quick Start's docker compose stack; the only one"
        " rendered) or uvicorn (development, with --capture-only)",
    )
    parser.add_argument(
        "--work-dir",
        default=str(Path(environ.get("TMPDIR", "/tmp")) / "experimently-showcase-work"),
        help="where trees, frames and logs go (outside any git checkout)",
    )
    parser.add_argument("--api-port", type=int, default=config.DEFAULT_API_PORT)
    parser.add_argument(
        "--dashboard-port", type=int, default=config.DEFAULT_DASHBOARD_PORT
    )
    parser.add_argument(
        "--postgres-port", type=int, default=config.DEFAULT_POSTGRES_PORT
    )
    parser.add_argument("--shoplab-port", type=int, default=config.DEFAULT_SHOPLAB_PORT)
    parser.add_argument(
        "--streampulse-port", type=int, default=config.DEFAULT_STREAMPULSE_PORT
    )
    parser.add_argument("--redis-port", type=int, default=config.DEFAULT_REDIS_PORT)
    parser.add_argument(
        "--out",
        default=str(
            Path(environ.get("HOME", "~")) / "Downloads" / "experimently-showcase"
        ),
        help="where the render writes the MP4, the .vtt and the review page",
    )
    parser.add_argument(
        "--voice",
        default=environ.get("VOICE") or contract.VOICES[0],
        help=(
            f"the narrating voice, or none for a silent capture (default {contract.VOICES[0]};"
            " make showcase VOICE=none); a storyboard without narration is silent"
        ),
    )
    parser.add_argument(
        "--voice-cache",
        default=None,
        help="the voice step's cache, read only (default ~/.cache/experimently-showcase/voice)",
    )
    parser.add_argument(
        "--capture-only",
        action="store_true",
        help="stop at the capture directory; do not run the render",
    )
    args = parser.parse_args(argv)
    if not args.ref:
        raise guard.Refused(
            "give --ref (make showcase REF=<release tag>): an empty ref names no"
            " release"
        )
    videos = list(config.VIDEOS) if args.video == "all" else [args.video]
    if args.voice not in (contract.SILENT, *contract.VOICES):
        raise guard.Refused(
            f"--voice {args.voice!r} is one of {[contract.SILENT, *contract.VOICES]}"
        )
    if args.voice_cache:
        cache = Path(args.voice_cache).expanduser()
    elif environ.get("HOME"):
        cache = Path(environ["HOME"]).joinpath(*contract.VOICE_CACHE_HOME)
    else:
        cache = None
    return Options(
        videos=videos,
        ref=args.ref,
        repo=HERE.parents[2],
        work_dir=Path(args.work_dir).expanduser(),
        profile=args.profile,
        ports=Ports(
            args.api_port,
            args.dashboard_port,
            args.postgres_port,
            args.shoplab_port,
            args.streampulse_port,
            args.redis_port,
        ),
        out=Path(args.out).expanduser(),
        render=not args.capture_only,
        stack=args.stack,
        voice=args.voice,
        voice_cache=cache,
    )


def run(
    options: Options, environ: Mapping[str, str], log: Callable[[str], None]
) -> Dict[str, Any]:
    """Capture every video asked for; ``{slug: capture path or the refusal}``."""
    # The tool's own commit, and whether its tree is clean, before the
    # preflight reads a storyboard or anything is built; each capture reads it
    # again when it is written, and ``clean`` needs both (build.tool_record).
    tool = build.tool_checkout(options.repo)
    log(build.tool_line(tool))
    preflight(options, environ)
    work = guard.WorkRoot(options.work_dir)
    commit = build.resolve_ref(options.repo, options.ref)
    results: Dict[str, Any] = {}
    children = Children(work, environ)
    TEARDOWN.append(children.stop_all)
    try:
        stopped = children.stop_leftovers()
        if stopped:
            log(f"stopped {len(stopped)} processes a killed run left")
        docker_env = guard.child_env({}, parent=environ, docker=True)
        removed = remove_labelled(
            children, docker_env, work.path / "leftovers.log", work.path
        )
        if removed:
            log(f"removed {len(removed)} labelled containers a killed run left")
        if options.stack == "quickstart":
            # EM C4: a killed run's compose project, from this work root only.
            compose.recover(
                compose.Docker(children, docker_env, work.path / "leftovers"),
                work,
                log,
            )
        # Only now: a killed run's API and dashboard held these ports until
        # the lines above stopped them.
        guard.refuse_ports(options.ports.as_dict())
        guard.refuse_low_disk([work.path], floor=options.floor, before="the build")
        tree = work.path / f"tree-{options.profile}"
        if tree.exists():
            work.remove(tree)
        log(f"building {options.ref} ({commit[:12]})")
        build.archive(options.repo, commit, tree)
        version = (tree / "VERSION").read_text(encoding="utf-8").strip()
        source = build.Source(ref=options.ref, commit=commit, version=version)
        if options.stack == "quickstart":
            # The tree as a new user's clone has it: compose builds the images
            # (`npm ci` from the lockfile in frontend/Dockerfile).
            versions = build.next_versions(tree)
            versions["next_used"] = versions["next_lockfile"]
        else:
            versions = build_uvicorn_tree(options, tree, work, children, environ, log)
        app_trees: Dict[str, Path] = {}
        app_versions: Dict[str, Any] = {}
        for app in apps_recorded(options.videos):
            app_tree = work.path / f"app-{app}"
            if app_tree.exists():
                work.remove(app_tree)
            log(f"building {app} from {options.ref}")
            built = build.build_app(
                options.repo,
                commit,
                app_tree,
                app,
                guard.child_env(
                    guard.app_settings(
                        app=app,
                        api_port=options.ports.api,
                        dashboard_port=options.ports.dashboard,
                    ),
                    parent=environ,
                ),
                work.path / f"build-{app}.log",
                spawn=lambda argv, cwd, env, log, app=app: children.run(
                    f"next-build-{app}", argv, cwd=cwd, env=env, log=log, kind="app"
                ),
                ref=options.ref,
            )
            log(built["bundle"])
            # T178 condition 6: the lockfile and the installed versions, as checked.
            app_versions[app] = built["dependencies"]
            app_trees[app] = app_tree
        versions = {**versions, "apps": app_versions, "tool": tool}
        for slug in options.videos:
            try:
                results[slug] = capture_video(
                    slug,
                    options=options,
                    source=source,
                    tree=tree,
                    work=work,
                    children=children,
                    versions=versions,
                    environ=environ,
                    log=log,
                    app_trees=app_trees,
                )
            except Exception as error:  # one video's failure, reported
                results[slug] = error
                log(f"{slug}: REFUSED: {error}")
    finally:
        children.stop_all()
    return results


def build_uvicorn_tree(
    options: Options,
    tree: Path,
    work: guard.WorkRoot,
    children: Children,
    environ: Mapping[str, str],
    log: Callable[[str], None],
) -> Dict[str, Optional[str]]:
    """The uvicorn stack's tree: modules stripped for core, the static export built."""
    build.strip_modules(tree, options.profile, work)
    build.clone_node_modules(options.repo / "frontend" / "node_modules", tree)
    web_env = guard.child_env(
        guard.dashboard_settings(api_port=options.ports.api, profile=options.profile),
        parent=environ,
    )
    build.build_dashboard(
        tree,
        web_env,
        work.path / "build.log",
        spawn=lambda argv, cwd, env, log: children.run(
            "npm-build", argv, cwd=cwd, env=env, log=log, kind="dashboard"
        ),
    )
    log(
        build.bundle_check(
            tree / "frontend" / "out" / "_next" / "static", options.profile
        )
    )
    return build.next_versions(tree)


def apps_recorded(videos: List[str]) -> List[str]:
    """The demo apps any of *videos* records, each once."""
    found: List[str] = []
    for slug in videos:
        for app in storyboard.load(board_path(slug)).apps:
            if app not in found:
                found.append(app)
    return found


#: What a stopping signal must undo before the process ends, newest first.
TEARDOWN: List[Callable[[], None]] = []

#: The signals that bring the stack down and exit with 128 + the signal:
#: SIGTERM (143), SIGHUP (a closed terminal, 129) and SIGINT (Ctrl-C, 130).
STOP_SIGNALS: Tuple[signal.Signals, ...] = (
    signal.SIGTERM,
    signal.SIGHUP,
    signal.SIGINT,
)


def _stop_on_signal(signum: int, _frame: Any) -> None:
    """A stopping signal: bring the stack down, then exit with 128 + *signum*.

    The teardown runs here rather than through ``finally``: an exception raised
    while Playwright's sync API is waiting leaves it spinning (measured, for
    SIGTERM and for the KeyboardInterrupt a Ctrl-C raises while a screencast
    runs), so the handler stops the children and removes the container
    itself. A signal not in ``STOP_SIGNALS`` that ends the process (SIGKILL,
    or SIGQUIT from Ctrl-\\) leaves them behind, and the next run removes
    them first.
    """
    for undo in reversed(TEARDOWN):
        try:
            undo()
        except Exception:  # the next one still runs
            pass
    os._exit(128 + signum)


def install_stop_handlers() -> None:
    for signum in STOP_SIGNALS:
        signal.signal(signum, _stop_on_signal)


def main(argv: Optional[List[str]] = None) -> int:
    # The children are built from this copy, through the allow-lists in guard.
    environ = dict(os.environ)
    # Nothing from the caller's shell reaches anything this process starts,
    # Playwright's own driver included (as the render, showcase/render/__main__.py).
    guard.strip_environment(os.environ)
    install_stop_handlers()

    def log(line: str) -> None:
        sys.stdout.write(f"[showcase] {line}\n")
        sys.stdout.flush()

    try:
        options = parse_args(sys.argv[1:] if argv is None else argv, environ)
        # One run per machine (PE 7), held from before the capture until the
        # render ends: a second run refuses here, before any docker call.
        lock = guard.machine_lock(environ)
        lock.acquire()
    except guard.Refused as error:
        log(f"refused: {error}")
        return 2
    try:
        try:
            results = run(options, environ, log)
        except guard.Refused as error:
            log(f"refused: {error}")
            return 2
        failed = [
            slug for slug, value in results.items() if not isinstance(value, Path)
        ]
        for slug, value in results.items():
            if not isinstance(value, Path):
                log(f"{slug}: FAILED")
                continue
            log(f"{slug}: capture {value}")
            if options.render and render(value, options.out, environ, log) != 0:
                failed.append(slug)
        return 1 if failed else 0
    finally:
        lock.release()


def render(
    capture: Path, out: Path, environ: Mapping[str, str], log: Callable[[str], None]
) -> int:
    """``python -m showcase.render <capture> --out <out>``: the other half (PR 1a)."""
    acceptance = HERE.parent
    argv = [sys.executable, "-m", "showcase.render", str(capture), "--out", str(out)]
    env = guard.child_env({}, parent=environ)
    guard.refuse_reserved_in(argv, env, what="render")
    log(f"render {capture.parent.name} -> {out}")
    return subprocess.run(argv, cwd=acceptance, env=env, check=False).returncode
