#!/usr/bin/env python3
"""StreamPulse device simulator.

Pretends to be thousands of mobile devices opening the StreamPulse app, using only the
public Controlvar API and the app's API key — no database access, stdlib only.

Per tick (one app session on one device):
  1. GET  /api/v1/feature-flags/evaluate/{key}?user_id=…&context=<device attributes>  (4 flags)
  2. POST /api/v1/tracking/assign  {experiment_key, user_id, context: <device attributes>}  (5 experiments)
     — ``assigned: false`` (global holdout / mutual exclusion / targeting) means no events
       are sent for that experiment
  3. Walk the screens with the true rates from the spec (§2) and the event names from §3
  4. POST /api/v1/tracking/batch (≤100 events per call) with an explicit experiment_key or
     feature_flag_key on every event, and no ``timestamp`` on any event or crash report, so
     each is dated by the server when it arrives
  5. ``--incident android12``: a broken Player v2 build on Android 12.  40% of Android 12
     devices that have ``streampulse_player_v2`` ON crash when the player opens, and the crash
     is reported with POST /api/v1/tracking/errors (``error_type: crash``).  The reports are
     sent with the StreamPulse server key (``--server-api-key``, default
     ``demo/streampulse/.api_key_server``, scope ``sdk:ruleset``), the way the StreamPulse
     server would forward its devices' crash reports: only reports sent with a server-side
     key count toward automatic rollback.  Every incident session is an Android 12 device's,
     and a crashed app gets relaunched by its user four times (crash loop: each relaunch
     re-evaluates the flag and crashes again).  The safety monitor's error rate is crash
     reports ÷ every evaluation of the flag over 15 minutes, the steady traffic
     setup-local.sh runs beside the incident included; at 25% the incident's reports come to
     well over 5% of its own and as much steady traffic's evaluations
     (``test_the_incident_trips_5_percent_beside_as_much_steady_traffic``).

The devices come and go (``Population``): ``--devices`` of them have the app at any time,
each session is one of theirs, and after it a device comes back some day with probability
``RETURN_RATE`` or leaves (always after an uninstall) and a new install takes its place.

Usage:
  python demo/streampulse/simulator/traffic.py --rate 6 --duration 300
  python demo/streampulse/simulator/traffic.py --incident android12 --rate 6 --duration 90
  python demo/streampulse/simulator/traffic.py --dry-run --seed 1

Journey mode (``--scenario NAME``, a scenario of ``scenarios.py``) is for runs whose
numbers are checked afterwards. Without ``--scenario`` nothing below applies and a run is
what it has always been.
  * Live: ``--scenario baseline --seed 1 --api-url URL --max-ticks 500 [--rate R]
    [--clock-speed X] [--ledger FILE]``. Each session is a new device,
    ``streampulse-l<seed>-<n:06d>``, whose attributes and walk draw from its own random
    stream, so a seed gives the same devices in any order. They arrive as a Poisson
    process at ``--rate`` sessions a second of the run's clock times the scenario's
    rhythm (``rhythm.py``); that clock starts at the real UTC time and runs
    ``--clock-speed`` times faster. A device's app version is the one it runs at its
    arrival (the scenario's ``adoption``, when it has one). There is no default URL, no
    start-up probe, no ``--incident`` and no device population, and a run is bounded by
    ``--max-ticks``, never by ``--duration``. A run whose peak would pass 4,000 requests a
    minute is refused, and in any 60 s of real time the generator starts at most 4,000
    requests, waiting rather than skipping a device; ``ApiClient``'s own retries after a
    429 (at most two a request) are not counted. A device the server drops (a 429 after
    the retries, a batch ``failure_count``, any other error that is not fatal) stops the
    run with exit 5. ``--ledger FILE`` records every tracking request and the server's
    answer in ledger v1 (``tests/ground_truth/ground_truth/ledger.py``); a run that exits
    non-zero ends its ledger with the reason, so the ledger reader refuses it.
  * History plan: ``--scenario baseline --seed 1 --backfill-days 7 --plan-out FILE
    --exclusion-group GROUP.json`` sends nothing. Devices ``streampulse-h<seed>-<n:06d>``
    arrive on a fixed calendar whose day 0 is Monday 2026-01-05, at the scenario's
    history volume, and walk the same session. Each arm is the documented assignment
    hash's, the profile screen's two experiments are divided by the exclusion group's
    documented rule, and a device the scenario's global holdout keeps out writes nothing
    (live, the server does all three itself). The exclusion group's id comes from the
    stack, so a plan is the same for the same seed and the same group file.
    ``read_exclusion_group`` and ``write_plan`` document the two formats.

Exit codes: 0 ok · 2 bad/missing API key (or ``--incident`` without the server key, or a
journey run refused) · 3 catalogue not seeded · 4 API unreachable · 5 a journey run
dropped a device.
"""
from __future__ import annotations

import argparse
import importlib.util
import itertools
import json
import math
import random
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, deque
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, Iterable, Iterator, Mapping, TextIO

sys.path.insert(0, str(Path(__file__).resolve().parent))

from devices import (  # noqa: E402
    DEFAULT_POPULATION,
    DEFAULT_SEED,
    PRESET_DEVICES,
    Device,
    device_stream,
    random_device,
    stable_bucket,
)


def _sibling(name: str) -> ModuleType:
    """``<name>.py`` beside this file, as ``streampulse_<name>``; the module already
    loaded from that file when there is one. Never a bare name: ShopLab's generator,
    which may share the interpreter, carries siblings of the same names."""
    module_name = f"streampulse_{name}"
    path = str(Path(__file__).resolve().parent / f"{name}.py")
    loaded = sys.modules.get(module_name)
    if loaded is not None and getattr(loaded, "__file__", None) == path:
        return loaded
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(module_name, None)
        raise
    return module


_rhythm = _sibling("rhythm")
_scenarios = _sibling("scenarios")
BASELINE = _scenarios.BASELINE

# --------------------------------------------------------------------------------------
# Catalogue (mirrors backend/scripts/seed_streampulse.py)
# --------------------------------------------------------------------------------------

DEFAULT_API_URL = "http://localhost:8000"
DEFAULT_API_KEY_FILE = Path(__file__).resolve().parent.parent / ".api_key"
# The StreamPulse server key (scope sdk:ruleset), written by the seed; crash reports use it.
DEFAULT_SERVER_KEY_FILE = Path(__file__).resolve().parent.parent / ".api_key_server"
BATCH_LIMIT = 100
ERROR_BATCH_LIMIT = 100
REPORT_INTERVAL_S = 10.0

RECS_FLAG = _scenarios.RECS_FLAG
PLAYER_FLAG = _scenarios.PLAYER_FLAG
AI_SEARCH_FLAG = _scenarios.AI_SEARCH_FLAG
OFFLINE_FLAG = _scenarios.OFFLINE_FLAG
FLAG_KEYS: tuple[str, ...] = (RECS_FLAG, PLAYER_FLAG, AI_SEARCH_FLAG, OFFLINE_FLAG)

PUSH_KEY = _scenarios.PUSH_KEY
WRAPPED_KEY = _scenarios.WRAPPED_KEY
BADGES_KEY = _scenarios.BADGES_KEY
ONBOARDING_KEY = _scenarios.ONBOARDING_KEY
UPSELL_KEY = _scenarios.UPSELL_KEY
EXPERIMENT_KEYS: tuple[str, ...] = (PUSH_KEY, WRAPPED_KEY, BADGES_KEY, ONBOARDING_KEY, UPSELL_KEY)

# Variant split + configuration. Only used offline (--dry-run / tests); live, the server decides.
VARIANTS: dict[str, dict[str, dict[str, Any]]] = {
    PUSH_KEY: {"daily": {"frequency": "daily"}, "three_weekly": {"frequency": "3x_week"}},
    WRAPPED_KEY: {"control": {"wrapped": False}, "wrapped_2026": {"wrapped": True}},
    BADGES_KEY: {"control": {"badges": False}, "badges": {"badges": True}},
    ONBOARDING_KEY: {"five_step": {"steps": 5}, "three_step": {"steps": 3}},
    UPSELL_KEY: {"control": {"modal": "classic"}, "value_modal": {"modal": "value"}},
}
CONTROL_VARIANT: dict[str, str] = {
    PUSH_KEY: "daily", WRAPPED_KEY: "control", BADGES_KEY: "control", ONBOARDING_KEY: "five_step", UPSELL_KEY: "control",
}

PRIMARY_METRIC: dict[str, str] = {
    PUSH_KEY: "notification_open",
    WRAPPED_KEY: "wrapped_view",
    BADGES_KEY: "badge_tap",
    ONBOARDING_KEY: "onboarding_complete",
    UPSELL_KEY: "subscribe",
}

# --------------------------------------------------------------------------------------
# True rates (spec §2), the baseline scenario's — the history seeder uses the same numbers
# --------------------------------------------------------------------------------------

_RATES = BASELINE.arm_rates
NOTIFICATION_OPEN_RATE: dict[str, float] = dict(_RATES[PUSH_KEY]["notification_open"])
APP_UNINSTALL_RATE: dict[str, float] = dict(_RATES[PUSH_KEY]["app_uninstall"])
WRAPPED_VIEW_RATE: dict[str, float] = dict(_RATES[WRAPPED_KEY]["wrapped_view"])
SHARE_RATE_OF_VIEWERS: dict[str, float] = dict(_RATES[WRAPPED_KEY]["share"])
BADGE_TAP_RATE: dict[str, float] = dict(_RATES[BADGES_KEY]["badge_tap"])
ONBOARDING_COMPLETE_RATE: dict[str, float] = dict(_RATES[ONBOARDING_KEY]["onboarding_complete"])
FIRST_PLAY_RATE: dict[str, float] = dict(_RATES[ONBOARDING_KEY]["first_play"])  # marginal; only after completion
SUBSCRIBE_RATE: dict[str, float] = dict(_RATES[UPSELL_KEY]["subscribe"])
SUBSCRIPTION_PRICE: float = BASELINE.subscription_price

# Screen visit probabilities (a converting session always visits the screen).
PLAYER_VISIT_RATE: float = BASELINE.player_visit
SEARCH_VISIT_RATE: float = BASELINE.search_visit
PROFILE_VISIT_RATE: float = BASELINE.profile_visit
PAYMENTS_VISIT_RATE: float = BASELINE.payments_visit

# --- Population -----------------------------------------------------------------------
# After a session, the chance that a device comes back for another one. The platform
# counts a device as converted once, while the simulator draws conversions per session.
# Measured with test_traffic.py's run_default_traffic (the default traffic against a
# server that keeps each device's arm and counts it converted once), daily / three_weekly:
# - before devices left (the same 5000 kept coming back): after 12 h at seed 1, 99.7% /
#   99.9% of devices had opened a push, a relative lift of 0.25% against the spec's 23%.
# - with RETURN_RATE: after 12 h at seed 1, 27.0% / 33.0%, a 22.0% lift. Over seeds 1-40
#   the 12-hour lift averaged 21.05% (SD 1.07 points, lowest 19.1%), none of the 40 more
#   than 5 points from the spec's. The per-session and uninstall rates with RETURN_RATE
#   come to 27.2% / 33.0% per device in the long run, a 21.1% lift. After 4 h the mean
#   was much the same (21.2%), but the SD was 1.84 points and 2 of the 40 seeds fell
#   outside the 5 points, so test_a_long_run_keeps_the_push_lift_near_the_spec runs 12 h.
RETURN_RATE = 0.25

# --- Incident model -------------------------------------------------------------------
INCIDENT_AFFECTED_SHARE = 0.40  # of Android 12 devices with player v2 ON
# Every incident tick is an Android 12 device's: the incident is their crash loops, and the
# steady traffic beside it keeps the usual device mix. At half (with 2 relaunches) the reports
# came to 2.6% of the flag's evaluations on the demo stack, steady traffic included, and the
# flag never went critical.
INCIDENT_ANDROID12_SHARE = 1.0  # share of incident ticks drawn from Android 12 devices
INCIDENT_RELAUNCHES = 4  # relaunches after the first crash: each re-evaluates the flag and crashes again
CRASH_MESSAGE = "NullPointerException in PlayerV2Fragment"
INCIDENT_MODES = ("off", "android12")

TRACKS = ("trk-1001", "trk-1002", "trk-1003", "trk-1004", "trk-1005", "trk-1006", "trk-1007", "trk-1008")
SEARCH_QUERIES = ("lofi beats", "workout", "taylor", "jazz piano", "podcast news", "sleep sounds", "top hits", "indie rock")


def _mean(values) -> float:
    vals = list(values)
    return sum(vals) / len(vals)


def rate_for(table: dict[str, float], variant: str) -> float:
    """Rate for a variant; unknown names (renamed on the server) fall back to the table mean."""
    return table.get(variant, _mean(table.values()))


def is_affected_by_incident(device: Device) -> bool:
    """The 40% of Android 12 devices the broken build crashes on (stable per device)."""
    return device.is_android_12 and stable_bucket(device.device_id, "player_v2_crash") < int(INCIDENT_AFFECTED_SHARE * 100)


# --------------------------------------------------------------------------------------
# Session (pure: no network)
# --------------------------------------------------------------------------------------


@dataclass
class SessionPlan:
    device: Device
    flags: dict[str, dict[str, Any]]  # key -> {"enabled": bool, "reason": str}
    assignments: dict[str, dict[str, Any]]  # key -> {"variant_name", "assigned", "reason", "configuration"}
    events: list[dict[str, Any]] = field(default_factory=list)  # /tracking/batch bodies
    crash_reports: list[dict[str, Any]] = field(default_factory=list)  # /tracking/errors bodies
    relaunches: int = 0  # extra flag evaluations the crash loop causes
    outcomes: dict[str, bool] = field(default_factory=dict)
    first_session: bool = True  # onboarding only happens in a device's first session

    @property
    def user_id(self) -> str:
        return self.device.device_id

    def flag_on(self, key: str) -> bool:
        return bool(self.flags.get(key, {}).get("enabled"))

    def assigned(self, key: str) -> bool:
        return bool(self.assignments.get(key, {}).get("assigned"))

    def variant(self, key: str) -> str:
        return str(self.assignments.get(key, {}).get("variant_name") or CONTROL_VARIANT[key])

    def converted(self, experiment_key: str) -> bool:
        """Did the primary metric fire with this experiment's key (what the server sees)?"""
        metric = PRIMARY_METRIC[experiment_key]
        return any(e.get("experiment_key") == experiment_key and e["event_name"] == metric for e in self.events)


@dataclass(frozen=True)
class Walk:
    """The rates a session's walk reads: a scenario's (``from_scenario``), or the module
    constants' as they are when the session starts (``current``), which is what a run
    without ``--scenario`` walks with."""

    notification_open: Mapping[str, float]
    app_uninstall: Mapping[str, float]
    wrapped_view: Mapping[str, float]
    share_of_viewers: Mapping[str, float]
    badge_tap: Mapping[str, float]
    onboarding_complete: Mapping[str, float]
    first_play: Mapping[str, float]
    subscribe: Mapping[str, float]
    player_visit: float
    search_visit: float
    profile_visit: float
    payments_visit: float
    subscription_price: float

    @classmethod
    def current(cls) -> "Walk":
        return cls(
            NOTIFICATION_OPEN_RATE,
            APP_UNINSTALL_RATE,
            WRAPPED_VIEW_RATE,
            SHARE_RATE_OF_VIEWERS,
            BADGE_TAP_RATE,
            ONBOARDING_COMPLETE_RATE,
            FIRST_PLAY_RATE,
            SUBSCRIBE_RATE,
            PLAYER_VISIT_RATE,
            SEARCH_VISIT_RATE,
            PROFILE_VISIT_RATE,
            PAYMENTS_VISIT_RATE,
            SUBSCRIPTION_PRICE,
        )

    @classmethod
    def from_scenario(cls, scenario: Any) -> "Walk":
        rates = scenario.arm_rates
        return cls(
            rates[PUSH_KEY]["notification_open"],
            rates[PUSH_KEY]["app_uninstall"],
            rates[WRAPPED_KEY]["wrapped_view"],
            rates[WRAPPED_KEY]["share"],
            rates[BADGES_KEY]["badge_tap"],
            rates[ONBOARDING_KEY]["onboarding_complete"],
            rates[ONBOARDING_KEY]["first_play"],
            rates[UPSELL_KEY]["subscribe"],
            scenario.player_visit,
            scenario.search_visit,
            scenario.profile_visit,
            scenario.payments_visit,
            scenario.subscription_price,
        )


def simulate_session(
    rng: random.Random,
    device: Device,
    flags: dict[str, dict[str, Any]],
    assignments: dict[str, dict[str, Any]],
    *,
    incident: str = "off",
    first_session: bool = True,
    walk: Walk | None = None,
) -> SessionPlan:
    """Walk one app session: returns the events and crash reports to send. No network.

    The rates are *walk*'s (default: the module constants, the baseline scenario's).

    Neither carries a ``timestamp``: the server times each on receipt, in the order
    sent, so no event is ever dated after it arrived."""
    walk = Walk.current() if walk is None else walk
    plan = SessionPlan(device, dict(flags), dict(assignments), first_session=first_session)
    user_id = device.device_id

    def emit(name: str, metadata: dict[str, Any] | None = None, *, experiment: str | None = None,
             flag: str | None = None, value: float | None = None) -> bool:
        """Queue an event attributed to one experiment or flag. Unassigned experiments get nothing."""
        if experiment is not None and not plan.assigned(experiment):
            return False
        body: dict[str, Any] = {
            "event_type": name,
            "event_name": name,
            "user_id": user_id,
            "metadata": metadata or {},
        }
        if value is not None:
            body["value"] = round(float(value), 2)
        if experiment is not None:
            body["experiment_key"] = experiment
        else:
            body["feature_flag_key"] = flag
        plan.events.append(body)
        return True

    recs_on = plan.flag_on(RECS_FLAG)
    player_v2_on = plan.flag_on(PLAYER_FLAG)
    ai_search_on = plan.flag_on(AI_SEARCH_FLAG)
    outcomes: dict[str, bool] = {}

    # --- Onboarding (first session only) ------------------------------------------------
    onboarding_variant = plan.variant(ONBOARDING_KEY)
    completed = first_played = False
    if first_session:
        steps = plan.assignments.get(ONBOARDING_KEY, {}).get("configuration", {}).get("steps") or VARIANTS[ONBOARDING_KEY].get(onboarding_variant, {}).get("steps", 5)
        emit("screen_view", {"screen": "onboarding"}, experiment=ONBOARDING_KEY)
        complete_rate = rate_for(walk.onboarding_complete, onboarding_variant)
        completed = rng.random() < complete_rate
        if completed:
            emit("onboarding_complete", {"steps": steps}, experiment=ONBOARDING_KEY)
            first_played = rng.random() < rate_for(walk.first_play, onboarding_variant) / max(complete_rate, 1e-9)
            if first_played:
                emit("first_play", {}, experiment=ONBOARDING_KEY)
    outcomes["onboarding_complete"] = completed
    outcomes["first_play"] = first_played

    # --- Home feed (recs v2 kill switch) ------------------------------------------------
    emit("screen_view", {"screen": "home"}, flag=RECS_FLAG)
    if recs_on:
        emit("recs_impression", {"algorithm": "recs_v2"}, flag=RECS_FLAG)
    outcomes["recs_impression"] = recs_on

    # --- Player (gradual rollout + the incident) ------------------------------------------
    crashed = False
    visit_player = first_played or rng.random() < walk.player_visit
    if visit_player:
        emit("screen_view", {"screen": "player"}, flag=PLAYER_FLAG)
        if incident == "android12" and player_v2_on and is_affected_by_incident(device):
            crashed = True
            plan.relaunches = INCIDENT_RELAUNCHES
            for _ in range(1 + INCIDENT_RELAUNCHES):
                plan.crash_reports.append(
                    {
                        "feature_flag_key": PLAYER_FLAG,
                        "user_id": user_id,
                        "error_type": "crash",
                        "message": CRASH_MESSAGE,
                        "metadata": {
                            "os": device.os,
                            "os_version": device.os_version,
                            "device_model": device.device_model,
                            "app_version": device.app_version,
                        },
                    }
                )
        else:
            player = "v2" if player_v2_on else "classic"
            for _ in range(rng.randint(1, 3)):
                emit("play", {"track_id": rng.choice(TRACKS), "player": player}, flag=PLAYER_FLAG)
    outcomes["play"] = visit_player and not crashed
    outcomes["crash"] = crashed
    if crashed:
        # The app died on the player screen; nothing else happens this session.
        plan.outcomes = outcomes
        return plan

    # --- Search (targeting rules) ----------------------------------------------------------
    searched = rng.random() < walk.search_visit
    if searched:
        emit("screen_view", {"screen": "search"}, flag=AI_SEARCH_FLAG)
        engine = "ai" if ai_search_on else "keyword"
        results = rng.randint(4, 12) if ai_search_on else rng.randint(1, 6)
        emit("search", {"query": rng.choice(SEARCH_QUERIES), "engine": engine, "results": results}, flag=AI_SEARCH_FLAG)
    outcomes["search"] = searched

    # --- Notifications (push frequency A/B, uninstall guardrail) ------------------------------
    push_variant = plan.variant(PUSH_KEY)
    frequency = plan.assignments.get(PUSH_KEY, {}).get("configuration", {}).get("frequency") or VARIANTS[PUSH_KEY].get(push_variant, {}).get("frequency", "daily")
    opened = rng.random() < rate_for(walk.notification_open, push_variant)
    uninstalled = rng.random() < rate_for(walk.app_uninstall, push_variant)
    if opened:
        emit("screen_view", {"screen": "notifications"}, experiment=PUSH_KEY)
        emit("notification_open", {"frequency": frequency}, experiment=PUSH_KEY)
    outcomes["notification_open"] = opened

    # --- Profile (mutual exclusion group: Wrapped xor badges) ----------------------------------
    wrapped_variant = plan.variant(WRAPPED_KEY)
    badges_variant = plan.variant(BADGES_KEY)
    viewed_wrapped = plan.assigned(WRAPPED_KEY) and rng.random() < rate_for(walk.wrapped_view, wrapped_variant)
    tapped_badge = plan.assigned(BADGES_KEY) and rng.random() < rate_for(walk.badge_tap, badges_variant)
    visit_profile = viewed_wrapped or tapped_badge or rng.random() < walk.profile_visit
    if visit_profile:
        owner = WRAPPED_KEY if plan.assigned(WRAPPED_KEY) else BADGES_KEY
        emit("screen_view", {"screen": "profile"}, experiment=owner)
    shared = False
    if viewed_wrapped:
        emit("wrapped_view", {}, experiment=WRAPPED_KEY)
        shared = rng.random() < rate_for(walk.share_of_viewers, wrapped_variant)
        if shared:
            emit("share", {"surface": "wrapped"}, experiment=WRAPPED_KEY)
    if tapped_badge:
        emit("badge_tap", {}, experiment=BADGES_KEY)
    outcomes["wrapped_view"] = viewed_wrapped
    outcomes["share"] = shared
    outcomes["badge_tap"] = tapped_badge

    # --- Payments (upsell modal, audit-trail story) ---------------------------------------------
    upsell_variant = plan.variant(UPSELL_KEY)
    modal = plan.assignments.get(UPSELL_KEY, {}).get("configuration", {}).get("modal") or VARIANTS[UPSELL_KEY].get(upsell_variant, {}).get("modal", "classic")
    subscribed = rng.random() < rate_for(walk.subscribe, upsell_variant)
    if subscribed or rng.random() < walk.payments_visit:
        emit("screen_view", {"screen": "payments"}, experiment=UPSELL_KEY)
    if subscribed:
        plan_name = "premium" if device.tier == "free" else "family"
        emit("subscribe", {"plan": plan_name, "modal": modal}, experiment=UPSELL_KEY, value=walk.subscription_price)
    outcomes["subscribe"] = subscribed

    # --- Uninstall (guardrail) ends the session --------------------------------------------------
    if uninstalled:
        emit("app_uninstall", {}, experiment=PUSH_KEY)
    outcomes["app_uninstall"] = uninstalled

    plan.outcomes = outcomes
    return plan


# --------------------------------------------------------------------------------------
# API client (urllib only)
# --------------------------------------------------------------------------------------


class ApiError(Exception):
    def __init__(self, status: int, body: str, url: str = ""):
        super().__init__(f"HTTP {status} {url}: {body[:300]}")
        self.status = status
        self.body = body
        self.url = url


def compact_json(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True)


class ApiClient:
    """The device calls use ``api_key`` (the app's key); error reports use ``server_api_key``."""

    #: The last request's final HTTP status (0 when no answer came) and how many attempts
    #: it took, 429 retries included: what a journey's ledger records. Reading them changes
    #: nothing about what ``request`` returns or raises.
    last_status: int | None = None
    last_attempts: int = 0

    def __init__(self, api_url: str = DEFAULT_API_URL, api_key: str = "", timeout: float = 5.0, server_api_key: str = ""):
        self.api_url = api_url.rstrip("/")
        self.api_key = api_key
        self.server_api_key = server_api_key
        self.timeout = timeout

    def request(
        self, method: str, path: str, body: Any = None, params: dict[str, str] | None = None, api_key: str | None = None
    ) -> Any:
        url = f"{self.api_url}/api/v1{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            url,
            data=data,
            method=method,
            headers={"X-API-Key": api_key or self.api_key, "Content-Type": "application/json", "Accept": "application/json"},
        )
        raw = b""
        self.last_status, self.last_attempts = None, 0
        for attempt in range(3):
            self.last_attempts = attempt + 1
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    raw = resp.read()
                    self.last_status = getattr(resp, "status", 200)
                break
            except urllib.error.HTTPError as e:
                self.last_status = e.code
                if e.code == 429 and attempt < 2:
                    # Back off for the server's Retry-After (capped) and retry instead of
                    # counting a burst of rate-limit rejections as errors.
                    try:
                        wait = float(e.headers.get("Retry-After", "1"))
                    except (TypeError, ValueError):
                        wait = 1.0
                    time.sleep(min(max(wait, 0.5), 5.0))
                    continue
                raise ApiError(e.code, e.read().decode("utf-8", "replace"), url) from None
            except urllib.error.URLError as e:
                self.last_status = 0
                raise ApiError(0, str(e.reason), url) from None
            except (TimeoutError, OSError) as e:
                self.last_status = 0
                raise ApiError(0, str(e), url) from None
        if not raw:
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            raise ApiError(0, f"non-JSON response: {raw[:100]!r}", url) from None

    def evaluate_flag(self, flag_key: str, user_id: str, context: dict[str, Any]) -> dict[str, Any]:
        """GET /feature-flags/evaluate/{key}?user_id=&context=<url-encoded compact JSON>."""
        return self.request(
            "GET",
            f"/feature-flags/evaluate/{flag_key}",
            params={"user_id": user_id, "context": compact_json(context)},
        )

    def assign(self, experiment_key: str, user_id: str, context: dict[str, Any]) -> dict[str, Any]:
        return self.request("POST", "/tracking/assign", {"experiment_key": experiment_key, "user_id": user_id, "context": context})

    def batch(self, events: list[dict[str, Any]]) -> dict[str, Any]:
        if len(events) > BATCH_LIMIT:
            raise ValueError(f"batch too large: {len(events)} > {BATCH_LIMIT}")
        return self.request("POST", "/tracking/batch", {"events": events}) or {}

    def _server_key(self) -> str:
        if not self.server_api_key:
            raise ValueError("error reports are sent with the server key: pass --server-api-key")
        return self.server_api_key

    def report_error(self, report: dict[str, Any]) -> dict[str, Any]:
        return self.request("POST", "/tracking/errors", report, api_key=self._server_key()) or {}

    def report_errors(self, reports: list[dict[str, Any]]) -> dict[str, Any]:
        if len(reports) > ERROR_BATCH_LIMIT:
            raise ValueError(f"error batch too large: {len(reports)} > {ERROR_BATCH_LIMIT}")
        return self.request("POST", "/tracking/errors/batch", {"errors": reports}, api_key=self._server_key()) or {}


def chunked(items: list[dict[str, Any]], size: int = BATCH_LIMIT) -> Iterator[list[dict[str, Any]]]:
    for i in range(0, len(items), size):
        yield items[i : i + size]


# --------------------------------------------------------------------------------------
# Stats
# --------------------------------------------------------------------------------------

def is_ai_search_target(device: Device) -> bool:
    """The population the seeded ``streampulse_ai_search`` rule targets: iOS 17+, US, premium."""
    return device.os == "iOS" and device.os_major >= 17 and device.region == "US" and device.tier == "premium"


SEGMENTS: tuple[tuple[str, Callable[[Device], bool]], ...] = (
    ("iOS", lambda d: d.os == "iOS"),
    ("Android", lambda d: d.os == "Android"),
    ("Android12", lambda d: d.is_android_12),
    ("premium", lambda d: d.tier == "premium"),
    ("free", lambda d: d.tier == "free"),
    ("iOS17+/US/prem", is_ai_search_target),
    ("employee", lambda d: d.employee),
)
UNASSIGNED_REASONS = ("holdout", "mutual_exclusion", "targeting")


class Stats:
    def __init__(self, incident: str = "off") -> None:
        self.started = time.monotonic()
        self.incident = incident
        self.ticks = 0
        # Devices seen: a count of first sessions, not a set of ids, which would grow for as
        # long as new installs keep arriving (the simulator runs until stopped).
        self.devices = 0
        self.evaluations = 0
        self.events_sent = 0
        self.rejected = 0  # failure_count reported by /tracking/batch
        self.api_errors = 0
        self.crash_reports = 0
        self.crashed_ticks = 0
        self.flag_eval: Counter[str] = Counter()
        self.flag_on: Counter[str] = Counter()
        self.flag_reason: dict[str, Counter[str]] = {k: Counter() for k in FLAG_KEYS}
        self.flag_seg_eval: dict[str, Counter[str]] = {k: Counter() for k in FLAG_KEYS}
        self.flag_seg_on: dict[str, Counter[str]] = {k: Counter() for k in FLAG_KEYS}
        self.variant_devices: dict[str, Counter[str]] = {k: Counter() for k in EXPERIMENT_KEYS}
        self.variant_conversions: dict[str, Counter[str]] = {k: Counter() for k in EXPERIMENT_KEYS}
        self.unassigned: dict[str, Counter[str]] = {k: Counter() for k in EXPERIMENT_KEYS}

    def record(self, plan: SessionPlan) -> None:
        self.ticks += 1
        self.devices += plan.first_session
        self.events_sent += len(plan.events)
        self.crash_reports += len(plan.crash_reports)
        if plan.crash_reports:
            self.crashed_ticks += 1
        for key, result in plan.flags.items():
            if key not in self.flag_reason:
                continue
            self.flag_eval[key] += 1
            self.flag_reason[key][str(result.get("reason") or "?")] += 1
            enabled = bool(result.get("enabled"))
            if enabled:
                self.flag_on[key] += 1
            for name, pred in SEGMENTS:
                if pred(plan.device):
                    self.flag_seg_eval[key][name] += 1
                    if enabled:
                        self.flag_seg_on[key][name] += 1
        for key in EXPERIMENT_KEYS:
            result = plan.assignments.get(key)
            if result is None:
                continue
            if result.get("assigned"):
                variant = str(result.get("variant_name"))
                self.variant_devices[key][variant] += 1
                if plan.converted(key):
                    self.variant_conversions[key][variant] += 1
            else:
                self.unassigned[key][str(result.get("reason") or "?")] += 1

    def rate(self, experiment_key: str, variant: str) -> float:
        n = self.variant_devices[experiment_key][variant]
        return self.variant_conversions[experiment_key][variant] / n if n else 0.0

    def flag_rate(self, key: str, segment: str | None = None) -> float:
        if segment is None:
            n = self.flag_eval[key]
            return self.flag_on[key] / n if n else 0.0
        n = self.flag_seg_eval[key][segment]
        return self.flag_seg_on[key][segment] / n if n else 0.0

    def render(self) -> str:
        elapsed = max(time.monotonic() - self.started, 1e-9)
        mm, ss = divmod(int(elapsed), 60)
        lines = [
            f"[{mm:02d}:{ss:02d}] ticks={self.ticks} ({self.ticks / elapsed:.1f}/s) devices={self.devices} "
            f"evaluations={self.evaluations} events={self.events_sent} rejected={self.rejected} "
            f"api_errors={self.api_errors} crash_reports={self.crash_reports}"
        ]
        lines.append(f"  {'flag':<26}{'on/eval':>10}  " + "  ".join(f"{name:>13}" for name, _ in SEGMENTS) + "   reasons")

        def seg(key: str, name: str) -> str:
            n = self.flag_seg_eval[key][name]
            return f"{self.flag_seg_on[key][name]}/{n} {100 * self.flag_rate(key, name):3.0f}%" if n else "-"

        for key in FLAG_KEYS:
            if not self.flag_eval[key]:
                continue
            reasons = " ".join(f"{r}={n}" for r, n in sorted(self.flag_reason[key].items()))
            lines.append(
                f"  {key:<26}{self.flag_on[key]:>4}/{self.flag_eval[key]:<5} "
                + "  ".join(f"{seg(key, name):>13}" for name, _ in SEGMENTS)
                + f"   {reasons}"
            )
        lines.append(f"  {'experiment':<30}{'primary metric':<20}variants (devices, conversion)      not assigned")
        for key in EXPERIMENT_KEYS:
            parts = [f"{v}={n} {100 * self.rate(key, v):.1f}%" for v, n in sorted(self.variant_devices[key].items())]
            skipped = " ".join(f"{r}={n}" for r, n in sorted(self.unassigned[key].items()))
            lines.append(f"  {key:<30}{PRIMARY_METRIC[key]:<20}{'  '.join(parts):<36}  {skipped}")
        if self.incident != "off":
            lines.append(
                f"  incident={self.incident}: crashed sessions={self.crashed_ticks} crash reports sent={self.crash_reports} "
                f"(player_v2 error rate ≈ {100 * self.crash_reports / max(self.flag_eval[PLAYER_FLAG] + self.crash_reports - self.crashed_ticks, 1):.1f}% of its evaluations this run)"
            )
        return "\n".join(lines)


# --------------------------------------------------------------------------------------
# Driver
# --------------------------------------------------------------------------------------


class Population:
    """The devices that have the app right now, plus the Android 12 subset the incident oversamples.

    ``size`` devices, the first of ``device_stream(seed)``, have the app at any time. A
    session is one of theirs, picked at random. After it the device opens the app again
    some day with probability ``return_rate``; otherwise, and always after an uninstall,
    it leaves, and the next device of the stream (a new install) takes its place. So a
    device has 1 / (1 - return_rate) sessions on average however long the run is, and
    the platform's per-device conversion rates stay near the spec's per-session rates.
    The incident's sessions are crash loops of the first ``size`` devices' Android 12
    ones, which never leave.
    """

    def __init__(self, size: int = DEFAULT_POPULATION, seed: int = DEFAULT_SEED, *, return_rate: float = RETURN_RATE):
        self._installs = device_stream(seed)
        self.devices = list(itertools.islice(self._installs, size))
        self.android12 = [d for d in self.devices if d.is_android_12]
        self.return_rate = return_rate
        self.seen: set[str] = set()  # devices that had a session; a leaving device is dropped
        self._slot: int | None = None  # where the device of the session being walked sits

    def pick(self, rng: random.Random, incident: str = "off") -> Device:
        if incident == "android12" and self.android12 and rng.random() < INCIDENT_ANDROID12_SHARE:
            self._slot = None
            return rng.choice(self.android12)
        self._slot = rng.randrange(len(self.devices))
        return self.devices[self._slot]

    def end_session(self, rng: random.Random, plan: SessionPlan) -> None:
        """The device of the session just walked comes back later, or leaves for a new install."""
        slot, self._slot = self._slot, None
        if slot is None:
            return
        if plan.outcomes.get("app_uninstall") or rng.random() >= self.return_rate:
            self.seen.discard(self.devices[slot].device_id)
            self.devices[slot] = next(self._installs)


def evaluate_flags(client: Any, device: Device) -> dict[str, dict[str, Any]]:
    attrs = device.attributes()
    flags: dict[str, dict[str, Any]] = {}
    for key in FLAG_KEYS:
        resp = client.evaluate_flag(key, device.device_id, attrs) or {}
        flags[key] = {"enabled": bool(resp.get("enabled")), "reason": str(resp.get("reason") or "rollout")}
    return flags


def assign_experiments(client: Any, device: Device) -> dict[str, dict[str, Any]]:
    attrs = device.attributes()
    assignments: dict[str, dict[str, Any]] = {}
    for key in EXPERIMENT_KEYS:
        resp = client.assign(key, device.device_id, attrs) or {}
        assignments[key] = {
            "variant_name": str(resp.get("variant_name") or CONTROL_VARIANT[key]),
            "assigned": bool(resp.get("assigned", True)),
            "reason": str(resp.get("reason") or "assigned"),
            "configuration": resp.get("configuration") or {},
        }
    return assignments


def run_tick(client: Any, rng: random.Random, population: Population, stats: Stats, incident: str = "off") -> SessionPlan:
    """Evaluate flags, assign experiments, walk one session and send everything for one device."""
    device = population.pick(rng, incident)
    first_session = device.device_id not in population.seen
    population.seen.add(device.device_id)

    flags = evaluate_flags(client, device)
    stats.evaluations += len(FLAG_KEYS)
    assignments = assign_experiments(client, device)
    plan = simulate_session(rng, device, flags, assignments, incident=incident, first_session=first_session)
    population.end_session(rng, plan)

    for chunk in chunked(plan.events):
        resp = client.batch(chunk)
        stats.rejected += int(resp.get("failure_count", 0) or 0)

    # Crash loop: the user relaunches the app, which re-reads the flag (still ON) and crashes again.
    for _ in range(plan.relaunches):
        client.evaluate_flag(PLAYER_FLAG, device.device_id, device.attributes())
        stats.evaluations += 1
    if len(plan.crash_reports) == 1:
        client.report_error(plan.crash_reports[0])
    elif plan.crash_reports:
        for chunk in chunked(plan.crash_reports, ERROR_BATCH_LIMIT):
            client.report_errors(chunk)

    stats.record(plan)
    return plan


def offline_flags(device: Device) -> dict[str, dict[str, Any]]:
    """Evaluate the seeded rules locally (dry-run and tests only)."""
    player_on = device.employee or stable_bucket(device.device_id, PLAYER_FLAG) < 5
    ai_on = is_ai_search_target(device)
    return {
        RECS_FLAG: {"enabled": True, "reason": "rollout"},
        PLAYER_FLAG: {"enabled": player_on, "reason": "targeting_rule" if device.employee else "rollout"},
        AI_SEARCH_FLAG: {"enabled": ai_on, "reason": "targeting_rule" if ai_on else "rollout"},
        OFFLINE_FLAG: {"enabled": True, "reason": "rollout"},
    }


def offline_assignments(rng: random.Random, device: Device) -> dict[str, dict[str, Any]]:
    """Pick variants locally with a 2% holdout and the profile mutual exclusion group (dry-run and tests only)."""
    in_holdout = stable_bucket(device.device_id, "global_holdout") < 2
    wrapped_side = stable_bucket(device.device_id, "meg-profile") < 50
    assignments: dict[str, dict[str, Any]] = {}
    for key, split in VARIANTS.items():
        variant = rng.choice(list(split))
        if in_holdout:
            variant, assigned, reason = CONTROL_VARIANT[key], False, "holdout"
        elif key == WRAPPED_KEY and not wrapped_side or key == BADGES_KEY and wrapped_side:
            variant, assigned, reason = CONTROL_VARIANT[key], False, "mutual_exclusion"
        else:
            assigned, reason = True, "assigned"
        assignments[key] = {"variant_name": variant, "assigned": assigned, "reason": reason, "configuration": split[variant]}
    return assignments


def dry_run(rng: random.Random, out: TextIO, incident: str = "off", devices: int = DEFAULT_POPULATION, seed: int = DEFAULT_SEED) -> SessionPlan:
    population = Population(devices, seed)
    if incident == "android12":
        # Show what an affected device does: an Android 12 device that has Player v2 ON and crashes.
        candidates = [d for d in population.android12 if is_affected_by_incident(d) and offline_flags(d)[PLAYER_FLAG]["enabled"]]
        rng.shuffle(candidates)
        plan = None
        for device in candidates or [population.pick(rng, incident)]:
            plan = simulate_session(rng, device, offline_flags(device), offline_assignments(rng, device), incident=incident, first_session=True)
            if plan.crash_reports:
                break
        assert plan is not None
        device, flags, assignments = plan.device, plan.flags, plan.assignments
    else:
        device = population.pick(rng, incident)
        flags = offline_flags(device)
        assignments = offline_assignments(rng, device)
        plan = simulate_session(rng, device, flags, assignments, incident=incident, first_session=True)
    print(f"# dry run — no network. device={device.device_id} ({device.label})", file=out)
    print(f"# context={compact_json(device.attributes())}", file=out)
    print(f"# flags={compact_json(flags)}", file=out)
    print(f"# assignments={compact_json({k: [v['variant_name'], v['reason']] for k, v in assignments.items()})}", file=out)
    print(f"# outcomes={compact_json(plan.outcomes)}", file=out)
    print(f"# {len(plan.events)} track bodies and {len(plan.crash_reports)} crash reports would be sent:", file=out)
    for event in plan.events:
        print(json.dumps(event, sort_keys=True), file=out)
    for report in plan.crash_reports:
        print(json.dumps({"POST /tracking/errors": report}, sort_keys=True), file=out)
    return plan


def probe_presets(client: Any, out: TextIO) -> list[dict[str, Any]]:
    """Show what the app's five device presets get right now (flags + experiments)."""
    rows: list[dict[str, Any]] = []
    print("Device presets (what the app's device panel shows right now):", file=out)
    for device in PRESET_DEVICES:
        flags = evaluate_flags(client, device)
        assignments = assign_experiments(client, device)
        rows.append({"device": device, "flags": flags, "assignments": assignments})
        flag_text = "  ".join(
            f"{key.removeprefix('streampulse_')}={'ON' if r['enabled'] else 'off'}({r['reason']})" for key, r in flags.items()
        )
        exp_text = "  ".join(
            f"{key.removeprefix('streampulse_')}={r['variant_name'] if r['assigned'] else '-'}({r['reason']})"
            for key, r in assignments.items()
        )
        print(f"  {device.label}\n    flags: {flag_text}\n    experiments: {exp_text}", file=out)
    return rows


def read_api_key_file(path: Path) -> str | None:
    try:
        key = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return key or None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="traffic.py",
        description="Simulate StreamPulse mobile devices against the Controlvar public API.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--api-url", default=DEFAULT_API_URL, help="Controlvar API origin")
    parser.add_argument("--api-key", default=None, help=f"X-API-Key value (default: contents of {DEFAULT_API_KEY_FILE})")
    parser.add_argument(
        "--server-api-key",
        default=None,
        help=f"X-API-Key for the crash reports: the StreamPulse server key, scope sdk:ruleset (default: contents of {DEFAULT_SERVER_KEY_FILE})",
    )
    parser.add_argument("--rate", type=float, default=3.0, help="device sessions per second")
    parser.add_argument("--duration", type=float, default=0.0, help="seconds to run (0 = forever)")
    parser.add_argument("--seed", type=int, default=None, help="random seed for reproducible traffic")
    parser.add_argument("--devices", type=int, default=DEFAULT_POPULATION, metavar="N", help="size of the simulated device population")
    parser.add_argument("--population-seed", type=int, default=DEFAULT_SEED, help="seed of the device population (keep it fixed so device ids are stable)")
    parser.add_argument("--incident", choices=INCIDENT_MODES, default="off", help="android12: Player v2 crashes on 40%% of Android 12 devices that have it ON")
    parser.add_argument("--max-ticks", type=int, default=0, help="stop after this many sessions (0 = no limit)")
    parser.add_argument("--no-probe", action="store_true", help="skip the device-preset table printed at start-up")
    parser.add_argument("--dry-run", action="store_true", help="print one device's planned events and exit (no network)")
    journey = parser.add_argument_group("journey mode (on with --scenario; see the module docstring)")
    journey.add_argument(
        "--scenario",
        default=None,
        help=f"plant this scenario's values: {', '.join(_scenarios.SCENARIOS)}. Needs --seed, and"
        " --api-url and --max-ticks unless it writes a history plan",
    )
    journey.add_argument(
        "--clock-speed",
        type=float,
        default=1.0,
        help=f"seconds of the run's clock per real second ({_rhythm.MIN_CLOCK_SPEED:g}-{_rhythm.MAX_CLOCK_SPEED:g})",
    )
    journey.add_argument("--ledger", default=None, help="record every tracking request and its answer in this file (ledger v1)")
    journey.add_argument("--backfill-days", type=int, default=None, help="write this many days of history to --plan-out; sends nothing")
    journey.add_argument("--plan-out", default=None, help="the history plan's file (JSON Lines)")
    journey.add_argument(
        "--exclusion-group",
        default=None,
        metavar="FILE",
        help="the profile screen's exclusion group as the stack has it (JSON: id, traffic_allocation, experiments); a history plan needs it",
    )
    return parser


FATAL_EXIT_CODES = {401: 2, 403: 2, 404: 3, 0: 4}


def fatal_message(err: ApiError, api_url: str) -> str | None:
    if err.status in (401, 403):
        return (
            f"Unauthorized ({err.status}) from {api_url}: the API key was rejected. "
            "Re-run backend/scripts/seed_streampulse.py (it writes demo/streampulse/.api_key) or pass --api-key."
        )
    if err.status == 404:
        return (
            f"Not found (404) from {err.url}: the StreamPulse experiments or flags are not seeded. "
            "Run backend/scripts/seed_streampulse.py first."
        )
    if err.status == 0:
        return f"Cannot reach {api_url}: {err.body}. Is the backend running (uvicorn app.main:app --port 8000)?"
    return None


# --------------------------------------------------------------------------------------
# Journey mode (--scenario)
# --------------------------------------------------------------------------------------

#: The most requests journey mode sends in a minute: the app's own server calls and its
#: browser share the API's 6,000 a minute SDK limit (one client address), so a third of it
#: stays theirs.
RATE_CEILING_PER_MINUTE = 4000
RATE_WINDOW_S = 60.0
#: Four flag evaluations, five assigns and one batch: a session sends fewer than 100
#: bodies, and journey mode has no incident.
REQUESTS_PER_SESSION = len(FLAG_KEYS) + len(EXPERIMENT_KEYS) + 1
DROPPED_EXIT_CODE = 5
#: A history plan's day 0, a Monday, so a loader can move every time by whole weeks and
#: keep each weekday.
PLAN_DAY0 = datetime(2026, 1, 5, tzinfo=timezone.utc)
PLAN_KINDS = ("assign", "event", "history_only")
GROUND_TRUTH_ROOT = Path(__file__).resolve().parents[3] / "tests" / "ground_truth"
ASSIGN_ROUTE = "/api/v1/tracking/assign"
BATCH_ROUTE = "/api/v1/tracking/batch"
#: The options only journey mode takes.
JOURNEY_OPTIONS = ("clock_speed", "ledger", "backfill_days", "plan_out", "exclusion_group")
#: The options journey mode refuses: it has no device population and no dry run.
NOT_IN_JOURNEYS = ("duration", "dry_run", "devices", "population_seed")
#: Where each body of a session sits on its clock: the order ``simulate_session`` emits
#: in, one slot for each body it can send (a player visit plays one to three tracks). A
#: history plan dates each body by its slot, so a body's time does not move when another
#: screen of the session sends more or fewer bodies.
SESSION_SLOTS: tuple[tuple[str, str | None], ...] = (
    ("screen_view", "onboarding"),
    ("onboarding_complete", None),
    ("first_play", None),
    ("screen_view", "home"),
    ("recs_impression", None),
    ("screen_view", "player"),
    ("play", None),
    ("play", None),
    ("play", None),
    ("screen_view", "search"),
    ("search", None),
    ("screen_view", "notifications"),
    ("notification_open", None),
    ("screen_view", "profile"),
    ("wrapped_view", None),
    ("share", None),
    ("badge_tap", None),
    ("screen_view", "payments"),
    ("subscribe", None),
    ("app_uninstall", None),
)
#: Whole seconds from one slot to the next, drawn uniformly.
SLOT_GAP_S = (2, 20)


class JourneyRefused(Exception):
    """A journey run that cannot start; the message says why."""


class Dropped(Exception):
    """A session the server did not take in full."""


def journey_device_id(kind: str, seed: int, n: int) -> str:
    """Device *n* (from 1) of a journey run: *kind* ``l`` live, ``h`` a history plan."""
    return f"streampulse-{kind}{seed}-{n:06d}"


def device_at(device: Device, scenario: Any, seed: int, since_origin: int) -> Device:
    """*device* as it runs *since_origin* seconds after the run's origin: with the
    scenario's adoption, the app version of that moment (``scenarios.Adoption``), its
    upgrade drawn from the device's own stream, never from the attributes' or the
    walk's; without one, the device as drawn."""
    adoption = scenario.adoption
    if adoption is None:
        return device
    draw = random.Random(f"{seed}:{device.device_id}:upgrade").random()
    lag = adoption.lag(draw)
    if lag is not None and since_origin >= adoption.release + lag * _rhythm.DAY:
        version = adoption.version
    elif device.app_version == adoption.version:
        version = adoption.previous
    else:
        version = device.app_version
    return replace(device, app_version=version)


def _ground_truth() -> Any:
    """The ground-truth library (``tests/ground_truth/ground_truth``, standard library and
    scipy only), imported only for a history plan or a ledger: a default run never loads
    it, and the demo box, which mounts this folder alone, has no copy."""
    if not (GROUND_TRUTH_ROOT / "ground_truth" / "__init__.py").is_file():
        raise JourneyRefused(
            f"a history plan and a ledger need the ground-truth library at {GROUND_TRUTH_ROOT / 'ground_truth'},"
            " which this checkout does not have"
        )
    if str(GROUND_TRUTH_ROOT) not in sys.path:
        sys.path.insert(0, str(GROUND_TRUTH_ROOT))
    import ground_truth.exclusion
    import ground_truth.hashing
    import ground_truth.holdout
    import ground_truth.ledger

    return ground_truth


class RateGuard:
    """At most ``RATE_CEILING_PER_MINUTE`` requests started in any ``RATE_WINDOW_S`` seconds of
    real time: ``wait`` sleeps until the next request may go, so no session is ever skipped.
    It counts each request once, flag evaluations included: ``ApiClient`` retries a 429
    itself (at most twice, after the server's Retry-After), and those retries are not
    counted."""

    def __init__(self, clock: Callable[[], float], sleep: Callable[[float], None], limit: int | None = None):
        self.clock = clock
        self.sleep = sleep
        self.limit = RATE_CEILING_PER_MINUTE if limit is None else limit
        self.sent: deque[float] = deque()
        self.waits = 0

    def wait(self) -> None:
        while True:
            now = self.clock()
            while self.sent and self.sent[0] <= now - RATE_WINDOW_S:
                self.sent.popleft()
            if len(self.sent) < self.limit:
                self.sent.append(now)
                return
            self.waits += 1
            self.sleep(max(self.sent[0] + RATE_WINDOW_S - now, 0.001))


def _transport_error(err: ApiError) -> str:
    text = err.body.lower()
    if "timed out" in text or "timeout" in text:
        return "timeout"
    return "reset" if "reset" in text else "refused"


class JourneyClient:
    """What a journey run sends through: the rate guard before every request and, with a
    ledger, each tracking request and its final answer (status, body, attempts) written to
    it. Flag evaluations are not tracking requests, so the ledger holds none."""

    def __init__(self, client: Any, guard: RateGuard, writer: Any = None, ledger: Any = None):
        self.client = client
        self.guard = guard
        self.writer = writer
        self.ledger = ledger
        self.ledger_closed = False

    def _attempts(self) -> int:
        return int(getattr(self.client, "last_attempts", 0) or 1)

    def _record(self, call: Callable[[], Any]) -> Any:
        try:
            return call()
        except self.ledger.LedgerRefused:
            self.ledger_closed = True
            raise

    def _send(self, route: str, body: dict[str, Any], call: Callable[[], Any]) -> Any:
        self.guard.wait()
        if self.writer is None:
            return call()
        seq = self._record(lambda: self.writer.send(route, body))
        try:
            answer = call()
        except ApiError as err:
            if err.status == 0:
                self.ledger_closed = True
                try:
                    self.writer.transport_error(seq, _transport_error(err))
                except self.ledger.LedgerRefused:
                    pass
            else:
                failed = err.status
                self._record(lambda: self.writer.answer(seq, failed, None, attempts=self._attempts()))
            raise
        status = int(getattr(self.client, "last_status", None) or 200)
        self._record(lambda: self.writer.answer(seq, status, answer, attempts=self._attempts()))
        return answer

    def evaluate_flag(self, flag_key: str, user_id: str, context: dict[str, Any]) -> dict[str, Any]:
        self.guard.wait()
        return self.client.evaluate_flag(flag_key, user_id, context)

    def assign(self, experiment_key: str, user_id: str, context: dict[str, Any]) -> dict[str, Any]:
        body = {"experiment_key": experiment_key, "user_id": user_id, "context": context}
        return self._send(ASSIGN_ROUTE, body, lambda: self.client.assign(experiment_key, user_id, context))

    def batch(self, events: list[dict[str, Any]]) -> dict[str, Any]:
        return self._send(BATCH_ROUTE, {"events": events}, lambda: self.client.batch(events))


def run_journey_session(
    client: Any, scenario: Any, walk: Walk, seed: int, n: int, since_origin: int, stats: Stats
) -> SessionPlan:
    """Device *n* of a live journey run, arriving *since_origin* seconds after the run's
    origin, from its own random stream: one session, its first. A batch the server did
    not store in full raises ``Dropped``."""
    device_id = journey_device_id("l", seed, n)
    rng = random.Random(f"{seed}:{device_id}")
    device = device_at(random_device(rng, device_id), scenario, seed, since_origin)
    flags = evaluate_flags(client, device)
    stats.evaluations += len(FLAG_KEYS)
    assignments = assign_experiments(client, device)
    plan = simulate_session(rng, device, flags, assignments, first_session=True, walk=walk)
    for chunk in chunked(plan.events):
        resp = client.batch(chunk)
        failed = int(resp.get("failure_count", 0) or 0)
        if failed:
            raise Dropped(f"/tracking/batch did not store {failed} of {len(chunk)} events")
    stats.record(plan)
    return plan


def ledger_start(scenario: Any, seed: int) -> dict[str, Any]:
    """The ledger's ``start`` fields for a live journey run. Each experiment is declared
    active: a journey runs against started experiments. ``planted`` lists every per-arm
    rate the scenario states; ``share``'s is of the arm's Wrapped viewers (``of``).
    ``declared["bandits"]`` is empty: every StreamPulse experiment splits by the
    documented hash."""
    return {
        "source": f"demo/streampulse/simulator/traffic.py --scenario {scenario.name}",
        "seed": seed,
        "experiments": [
            {"exp": key, "variants": [{"name": v, "allocation": a} for v, a in arms], "status": "active"}
            for key, arms in scenario.allocations.items()
        ],
        "flags": list(FLAG_KEYS),
        "planted": [
            {
                "exp": key,
                "name": variant,
                "event_name": event,
                "rate": rate,
                **({"of": "wrapped_view"} if event == "share" else {}),
            }
            for key, events in scenario.arm_rates.items()
            for event, table in events.items()
            for variant, rate in table.items()
        ],
        "declared": {"app": "streampulse", "scenario": scenario.name, "bandits": []},
    }


@dataclass(frozen=True)
class ExclusionGroup:
    """The profile screen's mutual exclusion group as one stack has it: its ``id`` and
    ``traffic_allocation`` as the API returns them, and the id of each of its active
    experiments, by key."""

    id: str
    traffic_allocation: float
    experiments: Mapping[str, str]


def read_exclusion_group(path: str, scenario: Any) -> ExclusionGroup:
    """The exclusion group file: one JSON object, exactly ``{"id": str,
    "traffic_allocation": number, "experiments": {"<key>": "<id>", ...}}``. ``id`` and
    ``traffic_allocation`` are as ``GET /api/v1/mutual-exclusion-groups/{id}`` returns
    them, and ``experiments`` lists the group's ACTIVE experiments (the product divides
    users among those only), each id as that endpoint returns it and each key as the
    experiment's own ``GET /api/v1/experiments/{experiment_id}`` returns it (the group's
    endpoint gives its members' id, name and status, not their keys). Refused
    (``JourneyRefused``): anything else, experiments other than exactly the scenario's
    group, and a traffic allocation other than the scenario's."""
    try:
        with open(path, encoding="utf-8") as stream:
            data = json.load(stream)
    except OSError as err:
        raise JourneyRefused(f"cannot read the exclusion group file {path}: {err.strerror}") from None
    except ValueError as err:
        raise JourneyRefused(f"the exclusion group file {path} is not JSON: {err}") from None
    shape = 'one object, {"id": str, "traffic_allocation": number, "experiments": {key: id}}'
    if not isinstance(data, dict) or set(data) != {"id", "traffic_allocation", "experiments"}:
        raise JourneyRefused(f"the exclusion group file {path} is not {shape}")
    group_id, allocation, experiments = data["id"], data["traffic_allocation"], data["experiments"]
    if (
        not isinstance(group_id, str)
        or not group_id
        or isinstance(allocation, bool)
        or not isinstance(allocation, (int, float))
        or not isinstance(experiments, dict)
        or not all(isinstance(k, str) and isinstance(v, str) and v for k, v in experiments.items())
    ):
        raise JourneyRefused(f"the exclusion group file {path} is not {shape}")
    if sorted(experiments) != sorted(scenario.exclusion_group):
        raise JourneyRefused(
            f"the exclusion group file lists {sorted(experiments)}; scenario {scenario.name}'s group is"
            f" {sorted(scenario.exclusion_group)}, and the file lists the group's active experiments only"
        )
    if len(set(experiments.values())) != len(experiments):
        raise JourneyRefused("the exclusion group file gives two experiments one id")
    if float(allocation) != float(scenario.exclusion_traffic_allocation):
        raise JourneyRefused(
            f"the exclusion group's traffic_allocation is {allocation!r}; scenario {scenario.name}'s is"
            f" {scenario.exclusion_traffic_allocation!r}"
        )
    return ExclusionGroup(group_id, float(allocation), dict(experiments))


def plan_flags(scenario: Any, device: Device, lib: Any) -> dict[str, dict[str, Any]]:
    """Each flag as the scenario states it: on when the device meets every condition of
    the flag's targeting rule, else on when its rollout bucket (the documented flag hash)
    is below the flag's rollout percentage."""
    attributes = device.attributes()
    flags: dict[str, dict[str, Any]] = {}
    for key in FLAG_KEYS:
        rule = scenario.flag_rules.get(key)
        if rule and _scenarios.matches(rule, attributes):
            flags[key] = {"enabled": True, "reason": "targeting_rule"}
        else:
            on = lib.hashing.flag_bucket(device.device_id, key) < scenario.flag_rollouts[key]
            flags[key] = {"enabled": on, "reason": "rollout"}
    return flags


def plan_assignments(scenario: Any, device_id: str, group: ExclusionGroup | None, lib: Any) -> dict[str, dict[str, Any]]:
    """Each experiment's answer for a device the holdout does not keep out: the variant
    the documented assignment hash gives, and, in the exclusion group, assigned only in
    the experiment the group's documented rule gives the device (the other answers
    control, unassigned, as the server does)."""
    chosen = None
    if scenario.exclusion_group:
        chosen_id = lib.exclusion.choose(device_id, group.id, group.traffic_allocation, list(group.experiments.values()))
        chosen = next((key for key, value in group.experiments.items() if value == chosen_id), None)
    answers: dict[str, dict[str, Any]] = {}
    for key, arms in scenario.allocations.items():
        if key in scenario.exclusion_group and key != chosen:
            variant, assigned, reason = arms[0][0], False, "mutual_exclusion"
        else:
            variant, assigned, reason = lib.hashing.variant_for(device_id, key, arms), True, "assigned"
        answers[key] = {
            "variant_name": variant,
            "assigned": assigned,
            "reason": reason,
            "configuration": dict(VARIANTS.get(key, {}).get(variant, {})),
        }
    return answers


def body_slots(events: list[dict[str, Any]]) -> list[int]:
    """Each body's slot in ``SESSION_SLOTS``, in the order the bodies were emitted."""
    slots: list[int] = []
    at = 0
    for event in events:
        name = event["event_name"]
        key = (name, event.get("metadata", {}).get("screen") if name == "screen_view" else None)
        while at < len(SESSION_SLOTS) and SESSION_SLOTS[at] != key:
            at += 1
        if at == len(SESSION_SLOTS):
            raise ValueError(f"a {key} body has no slot after slot {slots[-1] if slots else -1}")
        slots.append(at)
        at += 1
    return slots


def session_clock(seed: int, device_id: str, arrival: int) -> list[int]:
    """The second of each slot of the device's session: the first at its arrival, each
    next a whole ``SLOT_GAP_S`` later, from the device's own clock stream."""
    clock = random.Random(f"{seed}:{device_id}:clock")
    times = [arrival]
    for _ in range(1, len(SESSION_SLOTS)):
        times.append(times[-1] + clock.randint(*SLOT_GAP_S))
    return times


def _plan_time(t: int | datetime) -> str:
    """``YYYY-MM-DDTHH:MM:SS+00:00`` for a POSIX second or an aware datetime."""
    moment = t if isinstance(t, datetime) else datetime.fromtimestamp(t, timezone.utc)
    return moment.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def history_arrivals(scenario: Any, seed: int, days: int) -> list[int]:
    """Arrival seconds over days [0, *days*) of the plan's calendar, at the scenario's
    history volume times its rhythm, from the seed's own arrival stream."""
    start = int(PLAN_DAY0.timestamp())
    base = scenario.history_devices / (scenario.history_days * _rhythm.DAY)
    stream = random.Random(f"{seed}:history-arrivals")
    return list(scenario.rhythm.arrivals(stream, base, start, end=start + days * _rhythm.DAY))


def history_session(
    scenario: Any, walk: Walk, seed: int, n: int, arrival: int, end: int, group: ExclusionGroup | None, lib: Any
) -> list[dict[str, Any]]:
    """The plan's lines for history device *n*, who arrives at second *arrival*: none
    when the holdout keeps it out or its session would end at or after *end*."""
    device_id = journey_device_id("h", seed, n)
    if lib.holdout.held_out(device_id, scenario.holdout_salt, scenario.holdout_percentage):
        return []
    rng = random.Random(f"{seed}:{device_id}")
    device = device_at(random_device(rng, device_id), scenario, seed, arrival - int(PLAN_DAY0.timestamp()))
    flags = plan_flags(scenario, device, lib)
    assignments = plan_assignments(scenario, device_id, group, lib)
    plan = simulate_session(rng, device, flags, assignments, first_session=True, walk=walk)
    times = session_clock(seed, device_id, arrival)
    if times[-1] >= end:
        return []
    at = _plan_time(arrival)
    context = device.attributes()
    records: list[dict[str, Any]] = [
        {"v": 1, "kind": "assign", "user": device_id, "exp": key, "variant": answer["variant_name"], "at": at, "context": dict(context)}
        for key, answer in assignments.items()
        if answer["assigned"]
    ]
    for event, slot in zip(plan.events, body_slots(plan.events)):
        if "experiment_key" in event:  # a flag-attributed body is not in the plan
            records.append(
                {
                    "v": 1,
                    "kind": "event",
                    "user": device_id,
                    "exp": event["experiment_key"],
                    "name": event["event_name"],
                    "value": event.get("value"),
                    "at": _plan_time(times[slot]),
                }
            )
    return records


def plan_records(
    scenario: Any,
    seed: int,
    days: int,
    generated_at: datetime,
    group: ExclusionGroup | None,
    *,
    order: Callable[[list[int]], Iterable[int]] | None = None,
) -> Iterator[dict[str, Any]]:
    """The history plan's records in order (``write_plan``). *order* changes only the
    order the devices are computed in, never the output."""
    lib = _ground_truth()
    if bool(scenario.exclusion_group) != (group is not None):
        raise JourneyRefused(f"scenario {scenario.name}'s plan needs its exclusion group's file, and only then")
    walk = Walk.from_scenario(scenario)
    end = int(PLAN_DAY0.timestamp()) + days * _rhythm.DAY
    arrivals = history_arrivals(scenario, seed, days)
    numbers = list(range(1, len(arrivals) + 1))
    visiting = numbers if order is None else list(order(list(numbers)))
    if sorted(visiting) != numbers:
        raise ValueError("order visits every device once")
    sessions = {n: history_session(scenario, walk, seed, n, arrivals[n - 1], end, group, lib) for n in visiting}
    yield {
        "v": 1,
        "kind": "start",
        "app": "streampulse",
        "scenario": scenario.name,
        "seed": seed,
        "generated_at": _plan_time(generated_at),
        "day0": PLAN_DAY0.date().isoformat(),
        "days": days,
    }
    counts = dict.fromkeys(PLAN_KINDS, 0)
    for n in numbers:
        for record in sessions[n]:
            counts[record["kind"]] += 1
            yield record
    yield {"v": 1, "kind": "end", "counts": counts}


def plan_line(record: dict[str, Any]) -> str:
    return json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False)


def write_plan(
    stream: TextIO,
    scenario: Any,
    seed: int,
    days: int,
    generated_at: datetime,
    group: ExclusionGroup | None,
    *,
    order: Callable[[list[int]], Iterable[int]] | None = None,
) -> dict[str, int]:
    """Write the history plan for *days* days of the scenario at *seed*, its profile
    experiments divided as *group* (the stack's exclusion group) gives; its counts.

    One compact JSON object per line, keys sorted, each with ``"v": 1``, a ``kind`` and
    exactly that kind's keys:

    * ``start`` first: ``app``, ``scenario``, ``seed``, ``generated_at`` (the only value
      that depends on when the plan was made), ``day0`` (a Monday) and ``days``;
    * ``assign``: ``user``, ``exp``, ``variant``, ``at`` and ``context`` (the attributes a
      live assign sends, the app version the one of that moment): one per device and
      experiment it is assigned to, all at the session's start;
    * ``event``: ``user``, ``exp`` (null for history before the period), ``name``,
      ``value`` (finite or null) and ``at``; an event with ``exp`` comes at or after that
      device's assign in it. A flag-attributed body is left out;
    * ``history_only``: ``user``, a user with history and no assignment;
    * ``end`` last: ``counts``, the lines of each of the three kinds above.

    Every ``at`` is ``YYYY-MM-DDTHH:MM:SS+00:00``, at or after ``day0`` for an assign, and
    before ``day0`` + ``days``. There are no exposure lines: a loader writes each
    assign's exposure. Devices are in arrival order, each device's lines in time order.
    This generator writes no ``exp: null`` event and no ``history_only`` line.

    The plan depends on *group*: the profile screen's two experiments, and the draws
    after the profile screen (the payments screen's), move with the group's id, so the
    same seed gives the same plan for the same group file.
    """
    counts: dict[str, int] = {}
    for record in plan_records(scenario, seed, days, generated_at, group, order=order):
        stream.write(plan_line(record) + "\n")
        if record["kind"] == "end":
            counts = dict(record["counts"])
    return counts


def _refuse(message: str) -> int:
    print(f"error: {message}", file=sys.stderr)
    return 2


def _option(dest: str) -> str:
    return "--" + dest.replace("_", "-")


def _explicit(argv: list[str] | None) -> set[str]:
    """The options *argv* gives, whatever their defaults."""
    parser = build_parser()
    for action in parser._actions:
        action.default = argparse.SUPPRESS
    return set(vars(parser.parse_args(argv)))


def _dropped(reason: str) -> int:
    print(f"\nerror: 1 device dropped ({reason}); refusing to report", file=sys.stderr)
    return DROPPED_EXIT_CODE


def run_plan(args: argparse.Namespace, given: set[str], scenario: Any, out: TextIO, utcnow: Callable[[], datetime]) -> int:
    if args.backfill_days is None or args.plan_out is None:
        return _refuse("--backfill-days and --plan-out go together")
    if args.backfill_days < 1:
        return _refuse("--backfill-days is at least 1")
    live = [_option(dest) for dest in ("max_ticks", "ledger", "rate", "clock_speed") if dest in given]
    if live:
        return _refuse(f"{', '.join(live)}: a history plan sends nothing (its volume is the scenario's)")
    if scenario.exclusion_group and args.exclusion_group is None:
        return _refuse(
            f"a history plan of scenario {scenario.name} needs --exclusion-group: the profile screen's group as"
            " the stack has it, whose id decides which of its experiments each device joins"
        )
    if not scenario.exclusion_group and args.exclusion_group is not None:
        return _refuse(f"scenario {scenario.name} has no exclusion group, so a plan takes no --exclusion-group")
    try:
        _ground_truth()
        group = read_exclusion_group(args.exclusion_group, scenario) if scenario.exclusion_group else None
        stream = open(args.plan_out, "w", encoding="utf-8", newline="\n")
    except JourneyRefused as err:
        return _refuse(str(err))
    except OSError as err:
        return _refuse(f"cannot write {args.plan_out}: {err.strerror}")
    with stream:
        counts = write_plan(stream, scenario, args.seed, args.backfill_days, utcnow(), group)
    print(
        f"wrote {args.plan_out}: {counts['assign']} assignments and {counts['event']} events,"
        f" scenario {scenario.name}, seed {args.seed}, {args.backfill_days} days from {PLAN_DAY0.date()}",
        file=out,
    )
    return 0


def run_live(
    args: argparse.Namespace,
    given: set[str],
    scenario: Any,
    client_factory: Callable[..., Any],
    sleep: Callable[[float], None],
    out: TextIO,
    clock: Callable[[], float],
    utcnow: Callable[[], datetime],
) -> int:
    if "api_url" not in given:
        return _refuse("--scenario needs --api-url: journey mode has no default URL")
    if args.max_ticks <= 0:
        return _refuse("--scenario needs --max-ticks above 0: it is what bounds a journey run")
    if args.exclusion_group is not None:
        return _refuse("--exclusion-group goes with --plan-out: live, the server divides the group itself")
    if not _rhythm.MIN_CLOCK_SPEED <= args.clock_speed <= _rhythm.MAX_CLOCK_SPEED:
        return _refuse(f"--clock-speed is {_rhythm.MIN_CLOCK_SPEED:g}-{_rhythm.MAX_CLOCK_SPEED:g}, not {args.clock_speed:g}")
    peak = args.rate * scenario.rhythm.peak() * args.clock_speed * REQUESTS_PER_SESSION * 60
    if peak > RATE_CEILING_PER_MINUTE:
        return _refuse(
            f"the peak is {peak:,.0f} requests a minute (--rate {args.rate:g} x the rhythm's peak"
            f" {scenario.rhythm.peak():g} x --clock-speed {args.clock_speed:g} x {REQUESTS_PER_SESSION}"
            f" requests a session x 60 s), over the {RATE_CEILING_PER_MINUTE:,} a minute ceiling"
        )
    api_key = args.api_key or read_api_key_file(DEFAULT_API_KEY_FILE)
    if not api_key:
        return _refuse(f"no API key. Pass --api-key or run backend/scripts/seed_streampulse.py to create {DEFAULT_API_KEY_FILE}.")

    lib = writer = stream = None
    if args.ledger:
        try:
            lib = _ground_truth()
            stream = open(args.ledger, "w", encoding="utf-8", newline="\n")
        except JourneyRefused as err:
            return _refuse(str(err))
        except OSError as err:
            return _refuse(f"cannot write {args.ledger}: {err.strerror}")
        try:
            writer = lib.ledger.Writer(stream, **ledger_start(scenario, args.seed), secrets=[api_key])
        except lib.ledger.LedgerRefused as err:
            stream.close()
            return _refuse(f"the ledger refused the run: {err}")
    refused: tuple[type[BaseException], ...] = () if lib is None else (lib.ledger.LedgerRefused,)

    client = JourneyClient(client_factory(args.api_url, api_key), RateGuard(clock, sleep), writer, lib.ledger if lib else None)
    walk = Walk.from_scenario(scenario)
    stats = Stats()
    origin = int(utcnow().timestamp())
    started = clock()
    next_report = started + REPORT_INTERVAL_S
    arrivals = scenario.rhythm.arrivals(random.Random(f"{args.seed}:arrivals"), args.rate, origin)
    print(
        f"StreamPulse journey traffic → {args.api_url}  scenario={scenario.name}  seed={args.seed}  rate={args.rate:g}/s"
        f"  clock-speed={args.clock_speed:g}  max-ticks={args.max_ticks}",
        file=out,
    )
    # A run that stops early says why in its ledger too: the ledger's end lists the
    # failure, so the ledger alone shows the run failed (ledger.read refuses it).
    exit_code, failure = 0, None
    try:
        for n, at in enumerate(arrivals, 1):
            if stats.ticks >= args.max_ticks:
                break
            delay = started + (at - origin) / args.clock_speed - clock()
            if delay > 0:
                sleep(delay)
            try:
                run_journey_session(client, scenario, walk, args.seed, n, at - origin, stats)
            except ApiError as err:
                message = fatal_message(err, args.api_url)
                if message:
                    print(f"\nerror: {message}", file=sys.stderr)
                    exit_code = FATAL_EXIT_CODES.get(err.status, 1)
                    failure = f"the run stopped: the API answered {err.status}"
                else:
                    path = urllib.parse.urlparse(err.url).path or "the API"
                    reason = f"{path} answered {err.status} after {client._attempts()} attempt(s)"
                    exit_code, failure = _dropped(reason), f"1 device dropped ({reason})"
                break
            except Dropped as err:
                exit_code, failure = _dropped(str(err)), f"1 device dropped ({err})"
                break
            if clock() >= next_report:
                print(stats.render(), file=out)
                next_report += REPORT_INTERVAL_S
    except refused as err:
        print(f"\nerror: the ledger refused the run ({err}); refusing to report", file=sys.stderr)
        exit_code = DROPPED_EXIT_CODE
    except KeyboardInterrupt:
        print("\ninterrupted", file=out)
        exit_code, failure = 130, "the run was interrupted"
    finally:
        if writer is not None:
            if not client.ledger_closed:
                try:
                    if failure is None:
                        writer.end()
                    else:
                        writer.refuse(f"{failure}; refusing to report")
                except refused as err:
                    if failure is None:
                        print(f"\nerror: the ledger refused the run ({err}); refusing to report", file=sys.stderr)
                        exit_code = exit_code or DROPPED_EXIT_CODE
            stream.close()
    print(stats.render(), file=out)
    return exit_code


def journey(
    args: argparse.Namespace,
    given: set[str],
    client_factory: Callable[..., Any],
    sleep: Callable[[float], None],
    out: TextIO,
    clock: Callable[[], float],
    utcnow: Callable[[], datetime],
) -> int:
    """Journey mode: a live run or a history plan, each refused (exit 2) unless whole."""
    scenario = _scenarios.SCENARIOS.get(args.scenario)
    if scenario is None:
        return _refuse(f"unknown scenario {args.scenario!r}; the scenarios are: {', '.join(_scenarios.SCENARIOS)}")
    if args.seed is None:
        return _refuse("--scenario needs --seed")
    refused = [_option(dest) for dest in NOT_IN_JOURNEYS if dest in given]
    if refused:
        return _refuse(
            f"{', '.join(refused)} does not take --scenario: one session per device, no device population,"
            " and --max-ticks bounds a journey run"
        )
    if args.incident != "off":
        return _refuse("--incident does not take --scenario: rollout_story.py runs the incident on its own")
    if args.backfill_days is not None or args.plan_out is not None:
        return run_plan(args, given, scenario, out, utcnow)
    return run_live(args, given, scenario, client_factory, sleep, out, clock, utcnow)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def main(
    argv: list[str] | None = None,
    client_factory: Callable[..., Any] = ApiClient,
    sleep: Callable[[float], None] = time.sleep,
    out: TextIO = sys.stdout,
    clock: Callable[[], float] = time.monotonic,
    utcnow: Callable[[], datetime] = _utcnow,
) -> int:
    args = build_parser().parse_args(argv)
    if not args.rate > 0 or math.isinf(args.rate):
        print("error: --rate must be > 0 and finite", file=sys.stderr)
        return 2
    given = _explicit(argv)
    if args.scenario is not None:
        return journey(args, given, client_factory, sleep, out, clock, utcnow)
    stray = [_option(dest) for dest in JOURNEY_OPTIONS if dest in given]
    if stray:
        return _refuse(f"{', '.join(stray)} needs --scenario")
    if args.devices <= 0:
        print("error: --devices must be > 0", file=sys.stderr)
        return 2
    rng = random.Random(args.seed)

    if args.dry_run:
        dry_run(rng, out, incident=args.incident, devices=args.devices, seed=args.population_seed)
        return 0

    api_key = args.api_key or read_api_key_file(DEFAULT_API_KEY_FILE)
    if not api_key:
        print(
            f"error: no API key. Pass --api-key or run backend/scripts/seed_streampulse.py to create {DEFAULT_API_KEY_FILE}.",
            file=sys.stderr,
        )
        return 2

    server_api_key = args.server_api_key or read_api_key_file(DEFAULT_SERVER_KEY_FILE)
    if args.incident != "off" and not server_api_key:
        print(
            "error: --incident sends crash reports with the StreamPulse server key, and there is none. "
            f"Pass --server-api-key or run backend/scripts/seed_streampulse.py to create {DEFAULT_SERVER_KEY_FILE}.",
            file=sys.stderr,
        )
        return 2

    client = client_factory(args.api_url, api_key, server_api_key=server_api_key or "")
    population = Population(args.devices, args.population_seed)
    stats = Stats(incident=args.incident)
    interval = 1.0 / args.rate
    print(
        f"StreamPulse devices → {args.api_url}  key={api_key[:4]}…  rate={args.rate}/s  "
        f"duration={'∞' if not args.duration else f'{args.duration:g}s'}  devices={len(population.devices)} "
        f"(Android 12: {len(population.android12)})  incident={args.incident}  seed={args.seed}",
        file=out,
    )
    exit_code = 0
    try:
        if not args.no_probe:
            probe_presets(client, out)
    except ApiError as err:
        message = fatal_message(err, args.api_url)
        print(f"\nerror: {message or err}", file=sys.stderr)
        return FATAL_EXIT_CODES.get(err.status, 1)

    start = time.monotonic()
    next_report = start + REPORT_INTERVAL_S
    reported_ticks = -1
    try:
        while True:
            now = time.monotonic()
            if args.duration and now - start >= args.duration:
                break
            if args.max_ticks and stats.ticks >= args.max_ticks:
                break
            try:
                run_tick(client, rng, population, stats, incident=args.incident)
            except ApiError as err:
                message = fatal_message(err, args.api_url)
                if message:
                    print(f"\nerror: {message}", file=sys.stderr)
                    exit_code = FATAL_EXIT_CODES.get(err.status, 1)
                    break
                stats.api_errors += 1
                print(f"warning: {err}", file=sys.stderr)
            if time.monotonic() >= next_report:
                print(stats.render(), file=out)
                reported_ticks = stats.ticks
                next_report += REPORT_INTERVAL_S
            target = start + stats.ticks * interval
            delay = target - time.monotonic()
            if delay > 0:
                sleep(delay)
    except KeyboardInterrupt:
        print("\ninterrupted", file=out)
    if stats.ticks != reported_ticks:
        print(stats.render(), file=out)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
