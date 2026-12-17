#!/usr/bin/env python3
"""ShopLab traffic simulator.

Drives synthetic visitors through the ShopLab storefront funnel using only the public
Controlvar API and the storefront API key — no database access, stdlib only.

Per visitor:
  1. GET  /api/v1/feature-flags/evaluate/{key}?user_id=… for the two flags
  2. Walk the funnel with the true conversion rates from the shared spec (§3), scaled by
     persona. Each experiment is assigned (POST /api/v1/tracking/assign, context = persona
     attributes) when the visitor reaches the page that uses it, so the checkout flow only
     for visitors who begin checkout (simulate_visitor names the one exception)
  3. POST /api/v1/tracking/batch (≤100 events per call) with an explicit experiment_key for
     every experiment assigned so far (fan-out, like the React SDK) and feature_flag_key for
     search. No event carries a ``timestamp``, so each is dated by the server when it arrives.

Usage:
  python demo/shoplab/simulator/traffic.py --rate 3 --duration 600
  python demo/shoplab/simulator/traffic.py --dry-run --seed 1

Journey mode (``--scenario NAME``, a scenario of ``scenarios.py``) is for runs whose
numbers are checked afterwards. Without ``--scenario`` nothing below applies and a run is
what it has always been.
  * Live: ``--scenario baseline --seed 1 --api-url URL --max-visitors 500 [--rate R]
    [--clock-speed X] [--ledger FILE]``. Visitor n is ``shoplab-l<seed>-<n:06d>``, and
    each visitor's persona, attributes and walk draw from their own random stream, so a
    seed gives the same visitors in any order. They arrive as a Poisson process at
    ``--rate`` visitors a second of the run's clock times the scenario's rhythm
    (``rhythm.py``); that clock starts at the real UTC time and runs ``--clock-speed``
    times faster. There is no default URL, and a run is bounded by ``--max-visitors``,
    never by ``--duration``. A run whose peak would pass 4,000 requests a minute is refused, and
    in any 60 s of real time the generator starts at most 4,000 requests, waiting rather than
    skipping a visitor; ``ApiClient``'s own retries after a 429 (at most two a request) are
    not counted. A visitor the server drops (a 429 after the retries, a batch
    ``failure_count``, any other error that is not fatal) stops the run with exit 5.
    ``--ledger FILE`` records every tracking request and the server's answer in ledger v1
    (``tests/ground_truth/ground_truth/ledger.py``); a run that exits non-zero ends its
    ledger with the reason, so the ledger reader refuses it.
  * History plan: ``--scenario baseline --seed 1 --backfill-days 14 --plan-out FILE``
    sends nothing. Visitors ``shoplab-h<seed>-<n:06d>`` arrive on a fixed calendar whose
    day 0 is Monday 2026-01-05, at the scenario's history volume, and walk the same funnel;
    each arm is the documented assignment hash's, and a user the scenario's global holdout
    keeps out writes nothing (live, the server applies the holdout itself). ``write_plan``
    documents the format.
  * ``--scenario checkout-returning`` (``scenarios.py``) plants a small checkout lift and
    whale orders in live runs and history plans alike; its history plan also gives
    returning shoppers who begin checkout purchases in the days before (``exp: null``
    lines), which live traffic, sending no ``timestamp``, never does.
  * ``--scenario landing-newsletter`` (``scenarios.py``) is a landing page test, not the
    storefront: its history plan holds only that experiment's lines. Visitors
    ``shoplab-p<seed>-<n:06d>`` are each assigned on arrival, with no context, as the
    landing page's server assigns them, and send the metric's one event with their arm's
    chance as the visit ends; a held-out visitor, or one whose visit would end after the
    plan, writes nothing. It has no live mode: its visitors come through the landing page.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import math
import random
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import Counter, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, Iterable, Iterator, TextIO


def _sibling(name: str) -> ModuleType:
    """``<name>.py`` beside this file, as ``shoplab_<name>``; the module already loaded
    from that file when there is one. Never a bare name: StreamPulse's generator, which
    may share the interpreter, imports its own siblings by theirs."""
    module_name = f"shoplab_{name}"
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
# Catalogue of experiments / flags (mirrors the seed script and src/lib/env.ts)
# --------------------------------------------------------------------------------------

DEFAULT_API_URL = "http://localhost:8000"
DEFAULT_API_KEY_FILE = Path(__file__).resolve().parent.parent / ".api_key"
BATCH_LIMIT = 100
REPORT_INTERVAL_S = 10.0

HERO_KEY = _scenarios.HERO_KEY
PLP_KEY = _scenarios.PLP_KEY
PDP_KEY = _scenarios.PDP_KEY
CHECKOUT_KEY = _scenarios.CHECKOUT_KEY
EXPERIMENT_KEYS: tuple[str, ...] = (HERO_KEY, PLP_KEY, PDP_KEY, CHECKOUT_KEY)
#: The experiments the server assigns live by bandit weights (the seed's Thompson sampling).
BANDIT_KEYS: tuple[str, ...] = (PLP_KEY,)

NEW_SEARCH_FLAG = "shoplab_new_search"
FREE_SHIPPING_FLAG = "shoplab_free_shipping_banner"
FLAG_KEYS: tuple[str, ...] = (NEW_SEARCH_FLAG, FREE_SHIPPING_FLAG)

# Variant traffic split, the baseline scenario's. Only used offline (--dry-run / tests);
# live, the server decides.
VARIANTS: dict[str, dict[str, int]] = {key: dict(arms) for key, arms in BASELINE.allocations.items()}

PRIMARY_METRIC: dict[str, str] = {
    HERO_KEY: "hero_cta_click",
    PLP_KEY: "product_click",
    PDP_KEY: "add_to_cart",
    CHECKOUT_KEY: "purchase",
}

# Variant configuration the storefront would render (used for event metadata).
HERO_MEDIA = {"control": "image", "video_hero": "video"}
PLP_ALGORITHM = {"relevance": "relevance", "price_low_high": "price_asc", "ml_personalized": "ml"}
PDP_BUTTON_TEXT = {"control": "Add to cart", "green_add": "Add to cart", "orange_buy_now": "Buy now", "green_buy_now": "Buy now"}
CHECKOUT_FLOW = {"standard": "standard", "one_page": "one_page"}

# --------------------------------------------------------------------------------------
# True conversion rates (spec §3), the baseline scenario's — the history seeder uses the
# same numbers
# --------------------------------------------------------------------------------------

HERO_CTA_RATE: dict[str, float] = dict(BASELINE.arm_rates[HERO_KEY])
HERO_PURCHASE_AFTER_CLICK: float = BASELINE.hero_purchase_after_click
PLP_CLICK_RATE: dict[str, float] = dict(BASELINE.arm_rates[PLP_KEY])
ADD_TO_CART_AFTER_CLICK: float = BASELINE.add_to_cart_after_click
PDP_ADD_RATE: dict[str, float] = dict(BASELINE.arm_rates[PDP_KEY])
CHECKOUT_PURCHASE_RATE: dict[str, float] = dict(BASELINE.arm_rates[CHECKOUT_KEY])
ORDER_VALUE_MEDIAN: float = BASELINE.order_value_median
ORDER_VALUE_SIGMA: float = BASELINE.order_value_sigma
SEARCH_CLICK_RATE: dict[bool, float] = dict(BASELINE.search_click)  # keyed by "new search flag on?"
DIRECT_PDP_RATE: float = BASELINE.direct_pdp  # visitors who open a product page without clicking in the list


def _mean(values: Iterable[float]) -> float:
    vals = list(values)
    return sum(vals) / len(vals)


def rate_for(table: dict[str, float], variant: str) -> float:
    """Rate for a variant; unknown names (renamed on the server) fall back to the table mean."""
    return table.get(variant, _mean(table.values()))


def clamp(p: float) -> float:
    return max(0.0, min(1.0, p))


# --------------------------------------------------------------------------------------
# Personas
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Persona:
    name: str
    weight: float  # share of traffic
    intent: float  # multiplier on click / add-to-cart probabilities
    purchase_shift: float  # additive shift on P(purchase | begin_checkout)
    search_rate: float  # probability of using the search page


# (name, traffic share, intent, search rate). The traffic-weighted mean of `intent` is
# exactly 1.0, so population-level click / add-to-cart rates equal the spec while personas
# still differ. Purchase shifts are calibrated below.
_PERSONA_BASE: tuple[tuple[str, float, float, float], ...] = (
    ("casual", 0.60, 0.80, 0.30),
    ("shopper", 0.30, 1.20, 0.45),
    ("power", 0.10, 1.60, 0.65),
)

@dataclass(frozen=True)
class Funnel:
    """The rates a walk uses (a scenario's) and the constants they calibrate. The module
    constants below are the baseline scenario's funnel."""

    hero_cta: dict[str, float]
    hero_purchase_after_click: float
    plp_click: dict[str, float]
    add_to_cart_after_click: float
    pdp_add: dict[str, float]
    checkout_purchase: dict[str, float]
    search_click: dict[bool, float]
    direct_pdp: float
    order_value_median: float
    order_value_sigma: float
    # A whale order is worth the median times whale_multiple; at a share of 0 the walk
    # takes no draw for it, so the default walk's draws are unchanged.
    whale_share: float = 0.0
    whale_multiple: float = 0.0
    mean_hero_cta: float = field(init=False)
    mean_plp_click: float = field(init=False)
    mean_pdp_add: float = field(init=False)
    mean_checkout: float = field(init=False)
    boost_click: float = field(init=False)
    boost_noclick: float = field(init=False)
    add_norm: float = field(init=False)
    hero_quick_checkout: float = field(init=False)
    personas: tuple[Persona, ...] = field(init=False)

    def __post_init__(self) -> None:
        def put(name: str, value: Any) -> None:
            object.__setattr__(self, name, value)

        put("mean_hero_cta", _mean(self.hero_cta.values()))
        put("mean_plp_click", _mean(self.plp_click.values()))
        put("mean_pdp_add", _mean(self.pdp_add.values()))
        put("mean_checkout", _mean(self.checkout_purchase.values()))
        # add_to_cart is coupled to product_click so that P(add | click) ≈ ADD_TO_CART_AFTER_CLICK
        # while the marginal P(add) per buy-button variant stays at PDP_ADD_RATE.
        put("boost_click", self.add_to_cart_after_click / self.mean_pdp_add)
        put("boost_noclick", (1.0 - self.mean_plp_click * self.boost_click) / (1.0 - self.mean_plp_click))
        put(
            "add_norm",
            sum(
                weight
                * intent
                * ((self.mean_plp_click * intent) * self.boost_click + (1.0 - self.mean_plp_click * intent) * self.boost_noclick)
                for _, weight, intent, _ in _PERSONA_BASE
            ),
        )
        # Hero clickers sometimes go straight to checkout so that P(purchase | hero click) ≈ 25%.
        put(
            "hero_quick_checkout",
            (self.hero_purchase_after_click / self.mean_checkout - self.mean_pdp_add) / (1.0 - self.mean_pdp_add),
        )
        put("personas", self._build_personas())

    @classmethod
    def from_scenario(cls, scenario: Any) -> "Funnel":
        rates = scenario.arm_rates
        return cls(
            hero_cta=dict(rates[HERO_KEY]),
            hero_purchase_after_click=scenario.hero_purchase_after_click,
            plp_click=dict(rates[PLP_KEY]),
            add_to_cart_after_click=scenario.add_to_cart_after_click,
            pdp_add=dict(rates[PDP_KEY]),
            checkout_purchase=dict(rates[CHECKOUT_KEY]),
            search_click=dict(scenario.search_click),
            direct_pdp=scenario.direct_pdp,
            order_value_median=scenario.order_value_median,
            order_value_sigma=scenario.order_value_sigma,
            whale_share=scenario.whale_share,
            whale_multiple=scenario.whale_multiple,
        )

    def begin_checkout_share(self, intent: float) -> float:
        """Expected P(begin_checkout) for a persona with this intent (averaged over variants)."""
        click = self.mean_plp_click * intent
        boost = click * self.boost_click + (1.0 - click) * self.boost_noclick
        p_add = self.mean_pdp_add * intent * boost / self.add_norm
        p_quick = self.mean_hero_cta * intent * self.hero_quick_checkout
        return p_add + p_quick - p_add * p_quick

    def _build_personas(self) -> tuple[Persona, ...]:
        """Purchase shifts: casual/shopper are chosen; power's is solved so that the shift
        averaged over visitors who *reach checkout* is exactly zero (high-intent personas reach
        checkout more often, so a plain traffic-weighted zero would bias P(purchase | begin))."""
        shifts = {"casual": -0.07, "shopper": +0.05}
        weighted = {name: weight * self.begin_checkout_share(intent) for name, weight, intent, _ in _PERSONA_BASE}
        shifts["power"] = -sum(weighted[n] * s for n, s in shifts.items()) / weighted["power"]
        return tuple(Persona(name, weight, intent, shifts[name], search) for name, weight, intent, search in _PERSONA_BASE)


DEFAULT_FUNNEL = Funnel.from_scenario(BASELINE)
_MEAN_HERO_CTA = DEFAULT_FUNNEL.mean_hero_cta
_MEAN_PLP_CLICK = DEFAULT_FUNNEL.mean_plp_click
_MEAN_PDP_ADD = DEFAULT_FUNNEL.mean_pdp_add
_MEAN_CHECKOUT = DEFAULT_FUNNEL.mean_checkout
_BOOST_CLICK = DEFAULT_FUNNEL.boost_click
_BOOST_NOCLICK = DEFAULT_FUNNEL.boost_noclick
_ADD_NORM = DEFAULT_FUNNEL.add_norm
_HERO_QUICK_CHECKOUT = DEFAULT_FUNNEL.hero_quick_checkout


def begin_checkout_share(intent: float) -> float:
    """Expected P(begin_checkout) for a persona with this intent (averaged over variants)."""
    return DEFAULT_FUNNEL.begin_checkout_share(intent)


PERSONAS: tuple[Persona, ...] = DEFAULT_FUNNEL.personas


def pick_persona(rng: random.Random, personas: tuple[Persona, ...] = PERSONAS) -> Persona:
    return rng.choices(personas, weights=[p.weight for p in personas], k=1)[0]


DEVICES = (("desktop", 0.55), ("mobile", 0.38), ("tablet", 0.07))
COUNTRIES = (("US", 0.55), ("GB", 0.12), ("DE", 0.10), ("CA", 0.08), ("FR", 0.06), ("AU", 0.05), ("NL", 0.04))


def make_attributes(rng: random.Random, persona: Persona) -> dict[str, Any]:
    device = rng.choices([d for d, _ in DEVICES], weights=[w for _, w in DEVICES], k=1)[0]
    country = rng.choices([c for c, _ in COUNTRIES], weights=[w for _, w in COUNTRIES], k=1)[0]
    returning = rng.random() < {"casual": 0.25, "shopper": 0.55, "power": 0.85}[persona.name]
    return {"device": device, "country": country, "returning": returning, "persona": persona.name}


# --------------------------------------------------------------------------------------
# Catalogue (mirrors demo/shoplab/src/data/products.ts)
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Product:
    id: str
    name: str
    category: str
    price: float


PRODUCTS: tuple[Product, ...] = (
    Product("p001", "Trailhead Backpack 45L", "Outdoor", 129),
    Product("p002", "Summit Tent 2P", "Outdoor", 249),
    Product("p003", "Ember Camp Stove", "Outdoor", 59),
    Product("p004", "Ridge Runner Trail Shoes", "Footwear", 139),
    Product("p005", "Harbor Canvas Sneakers", "Footwear", 69),
    Product("p006", "Alpine Insulated Boots", "Footwear", 189),
    Product("p007", "Merino Base Layer", "Apparel", 79),
    Product("p008", "Stormshell Rain Jacket", "Apparel", 159),
    Product("p009", "Everyday Chino Pants", "Apparel", 64),
    Product("p010", "Solstice Sunglasses", "Accessories", 89),
    Product("p011", "Field Watch", "Accessories", 199),
    Product("p012", "Wool Beanie", "Accessories", 29),
)

SEARCH_QUERIES = (
    "jacket", "rain jaket", "boots", "tent", "watch", "backpack", "sneakers",
    "beanie", "stove", "sunglasses", "warm layer", "trail shoes",
)

# --------------------------------------------------------------------------------------
# Visitor funnel
# --------------------------------------------------------------------------------------


@dataclass
class VisitorPlan:
    user_id: str
    persona: Persona
    attributes: dict[str, Any]
    assignments: dict[str, str]  # experiment key -> variant name, for each experiment the walk reached
    flags: dict[str, bool]  # flag key -> enabled
    events: list[dict[str, Any]] = field(default_factory=list)  # /tracking/track bodies
    outcomes: dict[str, bool] = field(default_factory=dict)  # named funnel steps hit
    order_value: float = 0.0
    # Bookkeeping for a history plan's clock (no draw): per event, the number of the emit
    # call that sent it, and per experiment, how many emit calls came before its assign.
    emission: list[int] = field(default_factory=list)
    assigned_after: dict[str, int] = field(default_factory=dict)
    emissions: int = 0

    def converted(self, experiment_key: str) -> bool:
        """Did the primary metric fire with this experiment's key (what the server sees)?"""
        metric = PRIMARY_METRIC[experiment_key]
        return any(e.get("experiment_key") == experiment_key and e["event_name"] == metric for e in self.events)


def simulate_visitor(
    rng: random.Random,
    user_id: str,
    persona: Persona,
    attributes: dict[str, Any],
    assign: Callable[[str], str],
    flags: dict[str, bool],
    *,
    funnel: Funnel | None = None,
) -> VisitorPlan:
    """Funnel walk: returns the visitor's events and outcomes. No network but ``assign``.

    The rates are *funnel*'s (default: the baseline scenario's, the module constants'),
    and *persona* should be one of its ``personas``.

    ``assign(key)`` gives the visitor's variant in an experiment, and the walk calls it
    where the storefront assigns: the hero banner and the product sort as the visit
    starts (every visitor sees the home page and the product list), and the checkout
    flow only when the visitor begins checkout, as the checkout page does. So the
    checkout experiment counts only visitors who reached checkout, as the seeded
    history does. The buy button is still assigned as the visit starts, although the
    storefront assigns it on the product page: its add-to-cart draw comes before the
    walk decides whether the visitor opened one.

    No event carries a ``timestamp``: the server times each on receipt, in the order
    sent, so no event is ever dated after it arrived."""
    funnel = DEFAULT_FUNNEL if funnel is None else funnel
    plan = VisitorPlan(user_id, persona, attributes, {}, dict(flags))

    def take(key: str) -> str:
        plan.assigned_after[key] = plan.emissions
        plan.assignments[key] = assign(key)
        return plan.assignments[key]

    def emit(
        name: str,
        metadata: dict[str, Any] | None = None,
        value: float | None = None,
        *,
        flag: str | None = None,
    ) -> None:
        number = plan.emissions
        plan.emissions += 1
        base: dict[str, Any] = {
            "event_type": name,
            "event_name": name,
            "user_id": user_id,
            "metadata": metadata or {},
        }
        if value is not None:
            base["value"] = round(float(value), 2)
        if flag is not None:
            plan.events.append({**base, "feature_flag_key": flag})
            plan.emission.append(number)
            return
        # Fan out to every experiment the visitor is assigned to (SDK behaviour).
        for key in EXPERIMENT_KEYS:
            if key in plan.assignments:
                plan.events.append({**base, "experiment_key": key})
                plan.emission.append(number)

    hero_variant = take(HERO_KEY)
    plp_variant = take(PLP_KEY)
    pdp_variant = take(PDP_KEY)
    new_search_on = bool(flags.get(NEW_SEARCH_FLAG, False))

    # --- Home / hero ---------------------------------------------------------------
    emit("page_view", {"page": "home"})
    hero_click = rng.random() < clamp(rate_for(funnel.hero_cta, hero_variant) * persona.intent)
    if hero_click:
        emit("hero_cta_click", {"variant": hero_variant, "media": HERO_MEDIA.get(hero_variant, "image")})
    hero_quick = hero_click and rng.random() < funnel.hero_quick_checkout

    # --- Product list --------------------------------------------------------------
    emit("page_view", {"page": "products"})
    algorithm = PLP_ALGORITHM.get(plp_variant, "relevance")
    product_click = rng.random() < clamp(rate_for(funnel.plp_click, plp_variant) * persona.intent)
    product = rng.choice(PRODUCTS)
    if product_click:
        emit("product_click", {"product_id": product.id, "position": rng.randint(1, len(PRODUCTS)), "sort": algorithm})

    # --- Search (flag-attributed only, so the sort bandit's product_click stays clean) ---
    searched = rng.random() < persona.search_rate
    search_click = False
    if searched:
        emit("page_view", {"page": "search"})
        engine = "fuzzy" if new_search_on else "exact"
        results = rng.randint(1, 5) if new_search_on else rng.randint(1, 3)
        emit("search", {"query": rng.choice(SEARCH_QUERIES), "results": results, "engine": engine}, flag=NEW_SEARCH_FLAG)
        search_click = rng.random() < funnel.search_click[new_search_on]
        if search_click:
            emit("product_click", {"product_id": product.id, "position": rng.randint(1, results), "sort": "search"}, flag=NEW_SEARCH_FLAG)

    # --- Product detail / add to cart ----------------------------------------------
    boost = funnel.boost_click if product_click else funnel.boost_noclick
    add_to_cart = rng.random() < clamp(rate_for(funnel.pdp_add, pdp_variant) * persona.intent * boost / funnel.add_norm)
    reach_pdp = product_click or search_click or hero_quick or add_to_cart or rng.random() < funnel.direct_pdp
    quantity = rng.choices([1, 2, 3], weights=[80, 15, 5], k=1)[0]
    if reach_pdp:
        emit("page_view", {"page": "product"})
    if add_to_cart:
        emit(
            "add_to_cart",
            {"product_id": product.id, "quantity": quantity, "button": PDP_BUTTON_TEXT.get(pdp_variant, "Add to cart")},
            value=product.price,
        )

    # --- Checkout ------------------------------------------------------------------
    begin_checkout = add_to_cart or hero_quick
    purchase = False
    if begin_checkout:
        checkout_variant = take(CHECKOUT_KEY)
        flow = CHECKOUT_FLOW.get(checkout_variant, "standard")
        items = quantity if add_to_cart else 1
        cart_total = product.price * items
        emit("page_view", {"page": "checkout"})
        emit("begin_checkout", {"items": items, "flow": flow}, value=cart_total)
        purchase = rng.random() < clamp(rate_for(funnel.checkout_purchase, checkout_variant) + persona.purchase_shift)
        if purchase:
            if funnel.whale_share > 0 and rng.random() < funnel.whale_share:
                plan.order_value = round(funnel.order_value_median * funnel.whale_multiple, 2)
            else:
                plan.order_value = round(rng.lognormvariate(math.log(funnel.order_value_median), funnel.order_value_sigma), 2)
            order_id = "SL-" + uuid.UUID(int=rng.getrandbits(128)).hex[:10].upper()
            emit("purchase", {"items": items, "flow": flow, "order_id": order_id}, value=plan.order_value)

    plan.outcomes = {
        "hero_click": hero_click,
        "hero_quick": hero_quick,
        "product_click": product_click,
        "searched": searched,
        "search_click": search_click,
        "add_to_cart": add_to_cart,
        "begin_checkout": begin_checkout,
        "purchase": purchase,
    }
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


class ApiClient:
    #: The last request's final HTTP status (0 when no answer came) and how many attempts
    #: it took, 429 retries included: what a journey's ledger records. Reading them changes
    #: nothing about what ``request`` returns or raises.
    last_status: int | None = None
    last_attempts: int = 0

    def __init__(self, api_url: str = DEFAULT_API_URL, api_key: str = "", timeout: float = 5.0):
        self.api_url = api_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        params: dict[str, str] | None = None,
    ) -> Any:
        url = f"{self.api_url}/api/v1{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            url,
            data=data,
            method=method,
            headers={"X-API-Key": self.api_key, "Content-Type": "application/json", "Accept": "application/json"},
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
                    # Back off for the server's Retry-After (capped) and retry
                    # instead of counting a burst of rate-limit rejections as errors.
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

    def assign(self, experiment_key: str, user_id: str, context: dict[str, Any]) -> dict[str, Any]:
        return self.request("POST", "/tracking/assign", {"experiment_key": experiment_key, "user_id": user_id, "context": context})

    def evaluate_flag(self, flag_key: str, user_id: str) -> dict[str, Any]:
        return self.request("GET", f"/feature-flags/evaluate/{flag_key}", params={"user_id": user_id})

    def batch(self, events: list[dict[str, Any]]) -> dict[str, Any]:
        if len(events) > BATCH_LIMIT:
            raise ValueError(f"batch too large: {len(events)} > {BATCH_LIMIT}")
        return self.request("POST", "/tracking/batch", {"events": events}) or {}


def chunked(items: list[dict[str, Any]], size: int = BATCH_LIMIT) -> Iterator[list[dict[str, Any]]]:
    for i in range(0, len(items), size):
        yield items[i : i + size]


# --------------------------------------------------------------------------------------
# Stats
# --------------------------------------------------------------------------------------


class Stats:
    def __init__(self) -> None:
        self.started = time.monotonic()
        self.visitors = 0
        self.events_sent = 0
        self.errors = 0
        self.rejected = 0  # failure_count reported by /tracking/batch
        self.purchases = 0
        self.revenue = 0.0
        self.variant_visitors: dict[str, Counter[str]] = {k: Counter() for k in EXPERIMENT_KEYS}
        self.variant_conversions: dict[str, Counter[str]] = {k: Counter() for k in EXPERIMENT_KEYS}
        self.flag_on: Counter[str] = Counter()
        self.flag_evaluated: Counter[str] = Counter()
        self.personas: Counter[str] = Counter()

    def record(self, plan: VisitorPlan) -> None:
        self.visitors += 1
        self.events_sent += len(plan.events)
        self.personas[plan.persona.name] += 1
        for key in EXPERIMENT_KEYS:
            variant = plan.assignments.get(key)
            if variant is None:
                continue
            self.variant_visitors[key][variant] += 1
            if plan.converted(key):
                self.variant_conversions[key][variant] += 1
        for key, enabled in plan.flags.items():
            self.flag_evaluated[key] += 1
            if enabled:
                self.flag_on[key] += 1
        if plan.outcomes.get("purchase"):
            self.purchases += 1
            self.revenue += plan.order_value

    def rate(self, experiment_key: str, variant: str) -> float:
        n = self.variant_visitors[experiment_key][variant]
        return self.variant_conversions[experiment_key][variant] / n if n else 0.0

    def render(self) -> str:
        elapsed = max(time.monotonic() - self.started, 1e-9)
        mm, ss = divmod(int(elapsed), 60)
        lines = [
            f"[{mm:02d}:{ss:02d}] visitors={self.visitors} ({self.visitors / elapsed:.1f}/s) "
            f"events={self.events_sent} errors={self.errors} rejected={self.rejected} "
            f"purchases={self.purchases} revenue=${self.revenue:,.2f}"
        ]
        for key in EXPERIMENT_KEYS:
            parts = []
            for variant, n in sorted(self.variant_visitors[key].items()):
                parts.append(f"{variant}={n} {100 * self.rate(key, variant):.1f}%")
            lines.append(f"  {key:<26} {PRIMARY_METRIC[key]:<15} " + "  ".join(parts))
        flags = "  ".join(
            f"{key} on={self.flag_on[key]}/{self.flag_evaluated[key]}"
            for key in FLAG_KEYS
            if self.flag_evaluated[key]
        )
        if flags:
            lines.append(f"  flags: {flags}")
        if self.personas:
            lines.append("  personas: " + "  ".join(f"{p}={n}" for p, n in sorted(self.personas.items())))
        return "\n".join(lines)


# --------------------------------------------------------------------------------------
# Driver
# --------------------------------------------------------------------------------------


def new_user_id(rng: random.Random) -> str:
    return str(uuid.UUID(int=rng.getrandbits(128), version=4))


def run_visitor(client: Any, rng: random.Random, stats: Stats) -> VisitorPlan:
    """Evaluate flags, walk the funnel (assigning each experiment where the storefront
    does) and send the events for one visitor."""
    persona = pick_persona(rng)
    user_id = new_user_id(rng)
    attributes = make_attributes(rng, persona)

    def assign(key: str) -> str:
        return str(client.assign(key, user_id, attributes)["variant_name"])

    flags = {key: bool(client.evaluate_flag(key, user_id).get("enabled")) for key in FLAG_KEYS}
    plan = simulate_visitor(rng, user_id, persona, attributes, assign, flags)
    for chunk in chunked(plan.events):
        resp = client.batch(chunk)
        stats.rejected += int(resp.get("failure_count", 0) or 0)
    stats.record(plan)
    return plan


def offline_assignments(rng: random.Random) -> tuple[dict[str, str], dict[str, bool]]:
    """Pick variants/flags locally (dry-run and tests only)."""
    assignments = {
        key: rng.choices(list(split.keys()), weights=list(split.values()), k=1)[0] for key, split in VARIANTS.items()
    }
    flags = {NEW_SEARCH_FLAG: rng.random() < 0.10, FREE_SHIPPING_FLAG: True}
    return assignments, flags


def dry_run(rng: random.Random, out: TextIO) -> VisitorPlan:
    persona = pick_persona(rng)
    user_id = new_user_id(rng)
    attributes = make_attributes(rng, persona)
    variants, flags = offline_assignments(rng)
    plan = simulate_visitor(rng, user_id, persona, attributes, variants.__getitem__, flags)
    print(f"# dry run — no network. visitor={user_id} persona={persona.name}", file=out)
    print(f"# attributes={json.dumps(attributes)}", file=out)
    print(f"# assignments={json.dumps(plan.assignments)}", file=out)
    print(f"# flags={json.dumps(flags)}", file=out)
    print(f"# outcomes={json.dumps(plan.outcomes)}", file=out)
    print(f"# {len(plan.events)} track bodies would be sent in {math.ceil(len(plan.events) / BATCH_LIMIT)} batch call(s):", file=out)
    for event in plan.events:
        print(json.dumps(event, sort_keys=True), file=out)
    return plan


def read_api_key_file(path: Path) -> str | None:
    try:
        key = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return key or None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="traffic.py",
        description="Generate realistic ShopLab visitor traffic against the Controlvar public API.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--api-url", default=DEFAULT_API_URL, help="Controlvar API origin")
    parser.add_argument("--api-key", default=None, help=f"X-API-Key value (default: contents of {DEFAULT_API_KEY_FILE})")
    parser.add_argument("--rate", type=float, default=3.0, help="visitors per second")
    parser.add_argument("--duration", type=float, default=0.0, help="seconds to run (0 = forever)")
    parser.add_argument("--seed", type=int, default=None, help="random seed for reproducible traffic")
    parser.add_argument("--max-visitors", type=int, default=0, help="stop after this many visitors (0 = no limit)")
    parser.add_argument("--dry-run", action="store_true", help="print the first visitor's planned events and exit (no network)")
    journey = parser.add_argument_group("journey mode (on with --scenario; see the module docstring)")
    journey.add_argument(
        "--scenario",
        default=None,
        help=f"plant this scenario's values: {', '.join(_scenarios.SCENARIOS)}. Needs --seed, and"
        " --api-url and --max-visitors unless it writes a history plan",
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
    return parser


FATAL_EXIT_CODES = {401: 2, 403: 2, 404: 3, 0: 4}


def fatal_message(err: ApiError, api_url: str) -> str | None:
    if err.status in (401, 403):
        return (
            f"Unauthorized ({err.status}) from {api_url}: the API key was rejected. "
            "Re-run the ShopLab seed script (it writes demo/shoplab/.api_key) or pass --api-key."
        )
    if err.status == 404:
        return (
            f"Not found (404) from {err.url}: the ShopLab experiments or flags are not seeded. "
            "Run the ShopLab seed script first."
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
#: Two flag evaluations, four assigns and one batch (a visitor sends fewer than 100 bodies).
MAX_REQUESTS_PER_VISITOR = 7
DROPPED_EXIT_CODE = 5
#: A history plan's day 0, a Monday, so a loader can move every time by whole weeks and
#: keep each weekday.
PLAN_DAY0 = datetime(2026, 1, 5, tzinfo=timezone.utc)
PLAN_KINDS = ("assign", "event", "history_only")
GROUND_TRUTH_ROOT = Path(__file__).resolve().parents[3] / "tests" / "ground_truth"
ASSIGN_ROUTE = "/api/v1/tracking/assign"
BATCH_ROUTE = "/api/v1/tracking/batch"
#: The options only journey mode takes.
JOURNEY_OPTIONS = ("clock_speed", "ledger", "backfill_days", "plan_out")


class JourneyRefused(Exception):
    """A journey run that cannot start; the message says why."""


class Dropped(Exception):
    """A visitor the server did not take in full."""


def journey_user_id(kind: str, seed: int, n: int) -> str:
    """Visitor *n* (from 1) of a journey run: *kind* ``l`` live, ``h`` a history plan,
    ``p`` a landing page scenario's history plan."""
    return f"shoplab-{kind}{seed}-{n:06d}"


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
    import ground_truth.hashing
    import ground_truth.holdout
    import ground_truth.ledger

    return ground_truth


class RateGuard:
    """At most ``RATE_CEILING_PER_MINUTE`` requests started in any ``RATE_WINDOW_S`` seconds of
    real time: ``wait`` sleeps until the next request may go, so no visitor is ever skipped.
    It counts each request once: ``ApiClient`` retries a 429 itself (at most twice, after the
    server's Retry-After), and those retries are not counted."""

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

    def evaluate_flag(self, flag_key: str, user_id: str) -> dict[str, Any]:
        self.guard.wait()
        return self.client.evaluate_flag(flag_key, user_id)

    def assign(self, experiment_key: str, user_id: str, context: dict[str, Any]) -> dict[str, Any]:
        body = {"experiment_key": experiment_key, "user_id": user_id, "context": context}
        return self._send(ASSIGN_ROUTE, body, lambda: self.client.assign(experiment_key, user_id, context))

    def batch(self, events: list[dict[str, Any]]) -> dict[str, Any]:
        return self._send(BATCH_ROUTE, {"events": events}, lambda: self.client.batch(events))


def run_journey_visitor(client: Any, funnel: Funnel, seed: int, n: int, stats: Stats) -> VisitorPlan:
    """Visitor *n* of a live journey run, from their own random stream; a batch the server
    did not store in full raises ``Dropped``."""
    user_id = journey_user_id("l", seed, n)
    rng = random.Random(f"{seed}:{user_id}")
    persona = pick_persona(rng, funnel.personas)
    attributes = make_attributes(rng, persona)

    def assign(key: str) -> str:
        return str(client.assign(key, user_id, attributes)["variant_name"])

    flags = {key: bool(client.evaluate_flag(key, user_id).get("enabled")) for key in FLAG_KEYS}
    plan = simulate_visitor(rng, user_id, persona, attributes, assign, flags, funnel=funnel)
    for chunk in chunked(plan.events):
        resp = client.batch(chunk)
        failed = int(resp.get("failure_count", 0) or 0)
        if failed:
            raise Dropped(f"/tracking/batch did not store {failed} of {len(chunk)} events")
    stats.record(plan)
    return plan


def ledger_start(scenario: Any, seed: int) -> dict[str, Any]:
    """The ledger's ``start`` fields for a live journey run. Each experiment is declared
    active: a journey runs against started experiments. ``declared["bandits"]`` names the
    experiments the server assigns by bandit weights, so their answers need not be the
    documented hash's."""
    return {
        "source": f"demo/shoplab/simulator/traffic.py --scenario {scenario.name}",
        "seed": seed,
        "experiments": [
            {"exp": key, "variants": [{"name": v, "allocation": a} for v, a in arms], "status": "active"}
            for key, arms in scenario.allocations.items()
        ],
        "flags": list(FLAG_KEYS),
        "planted": [
            {"exp": key, "name": variant, "event_name": _scenarios.ARM_METRICS[key], "rate": rate}
            for key, table in scenario.arm_rates.items()
            for variant, rate in table.items()
        ],
        "declared": {"app": "shoplab", "scenario": scenario.name, "bandits": list(BANDIT_KEYS)},
    }


def _plan_time(t: int | datetime) -> str:
    """``YYYY-MM-DDTHH:MM:SS+00:00`` for a POSIX second or an aware datetime."""
    moment = t if isinstance(t, datetime) else datetime.fromtimestamp(t, timezone.utc)
    return moment.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def history_arrivals(scenario: Any, seed: int, days: int) -> list[int]:
    """Arrival seconds over days [0, *days*) of the plan's calendar, at the scenario's
    history volume times its rhythm, from the seed's own arrival stream."""
    start = int(PLAN_DAY0.timestamp())
    base = scenario.history_visitors / (scenario.history_days * _rhythm.DAY)
    stream = random.Random(f"{seed}:history-arrivals")
    return list(scenario.rhythm.arrivals(stream, base, start, end=start + days * _rhythm.DAY))


def returning_purchases(scenario: Any, seed: int, plan: VisitorPlan, checkout_at: int) -> list[dict[str, Any]]:
    """The ``exp: null`` purchases a returning shopper made before their checkout
    assignment at second *checkout_at*: with the scenario's chance for their checkout arm,
    given whether they buy now, one or more, each a whole number of seconds inside the
    scenario's history window before the assignment, at the usual order value (never a
    whale). Drawn from the shopper's own history stream after the walk, so the walk is
    the same with history or without."""
    chances = scenario.returning_history.get(plan.assignments.get(CHECKOUT_KEY))
    if chances is None or not plan.attributes.get("returning"):
        return []
    stream = random.Random(f"{seed}:{plan.user_id}:history")
    if_buy, if_not = chances
    if stream.random() >= (if_buy if plan.outcomes.get("purchase") else if_not):
        return []
    weights = scenario.history_orders
    orders = stream.choices(range(1, len(weights) + 1), weights=weights, k=1)[0]
    nearest, farthest = (int(round(days * _rhythm.DAY)) for days in scenario.history_window)
    purchases = []
    for _ in range(orders):
        at = checkout_at - stream.randint(nearest, farthest)
        value = round(stream.lognormvariate(math.log(scenario.order_value_median), scenario.order_value_sigma), 2)
        purchases.append((at, value))
    return [
        {"v": 1, "kind": "event", "user": plan.user_id, "exp": None, "name": "purchase", "value": value, "at": _plan_time(at)}
        for at, value in sorted(purchases)
    ]


def history_visit(scenario: Any, funnel: Funnel, seed: int, n: int, arrival: int, end: int, lib: Any) -> list[dict[str, Any]]:
    """The plan's lines for history visitor *n*, who arrives at second *arrival*: none
    when the holdout keeps them out or the visit would end at or after *end*. A returning
    shopper's purchases before the period (``returning_purchases``) come first."""
    user_id = journey_user_id("h", seed, n)
    if lib.holdout.held_out(user_id, scenario.holdout_salt, scenario.holdout_percentage):
        return []
    rng = random.Random(f"{seed}:{user_id}")
    persona = pick_persona(rng, funnel.personas)
    attributes = make_attributes(rng, persona)
    flags = {flag: lib.hashing.flag_bucket(user_id, flag) < rollout for flag, rollout in scenario.flag_rollouts.items()}

    def assign(key: str) -> str:
        return lib.hashing.variant_for(user_id, key, scenario.allocations[key])

    plan = simulate_visitor(rng, user_id, persona, attributes, assign, flags, funnel=funnel)
    # The visit's clock, drawn after the walk from a stream of its own: each emit call a
    # whole 2-20 s after the one before, the first at the arrival.
    clock = random.Random(f"{seed}:{user_id}:clock")
    times = [arrival]
    for _ in range(1, plan.emissions):
        times.append(times[-1] + clock.randint(2, 20))
    if times[-1] >= end:
        return []
    events: dict[int, list[dict[str, Any]]] = {}
    for number, event in zip(plan.emission, plan.events):
        events.setdefault(number, []).append(event)
    records: list[dict[str, Any]] = []
    if CHECKOUT_KEY in plan.assignments:
        checkout_at = times[min(plan.assigned_after[CHECKOUT_KEY], len(times) - 1)]
        records.extend(returning_purchases(scenario, seed, plan, checkout_at))
    for number in range(plan.emissions + 1):
        at = _plan_time(times[min(number, len(times) - 1)])
        for key, variant in plan.assignments.items():
            if plan.assigned_after[key] == number:
                records.append(
                    {"v": 1, "kind": "assign", "user": user_id, "exp": key, "variant": variant, "at": at, "context": dict(attributes)}
                )
        for event in events.get(number, []):
            if "experiment_key" in event:  # a flag-attributed body is not in the plan
                records.append(
                    {
                        "v": 1,
                        "kind": "event",
                        "user": user_id,
                        "exp": event["experiment_key"],
                        "name": event["event_name"],
                        "value": event.get("value"),
                        "at": at,
                    }
                )
    return records


def landing_visit(scenario: Any, seed: int, n: int, arrival: int, end: int, lib: Any) -> list[dict[str, Any]]:
    """The plan's lines for landing page visitor *n* of a ``LandingScenario``, who arrives
    at second *arrival*: none when the holdout keeps them out or the visit would end at
    or after *end*, whatever their arm. Otherwise their assign at the arrival, with no
    context (the page's server sends none), and, with their arm's chance, one event of
    the scenario's metric as the visit ends. The visit's length and the event each draw
    from a stream of the visitor's own."""
    user_id = journey_user_id("p", seed, n)
    if lib.holdout.held_out(user_id, scenario.holdout_salt, scenario.holdout_percentage):
        return []
    visit = random.Random(f"{seed}:{user_id}:clock").randint(*scenario.visit_seconds)
    if arrival + visit >= end:
        return []
    variant = lib.hashing.variant_for(user_id, scenario.experiment, scenario.allocations)
    records: list[dict[str, Any]] = [
        {"v": 1, "kind": "assign", "user": user_id, "exp": scenario.experiment, "variant": variant, "at": _plan_time(arrival), "context": {}}
    ]
    if random.Random(f"{seed}:{user_id}").random() < scenario.arm_rates[variant]:
        records.append(
            {"v": 1, "kind": "event", "user": user_id, "exp": scenario.experiment, "name": scenario.metric, "value": None, "at": _plan_time(arrival + visit)}
        )
    return records


def plan_records(
    scenario: Any,
    seed: int,
    days: int,
    generated_at: datetime,
    *,
    order: Callable[[list[int]], Iterable[int]] | None = None,
) -> Iterator[dict[str, Any]]:
    """The history plan's records in order (``write_plan``). *order* changes only the
    order the visitors are computed in, never the output."""
    lib = _ground_truth()
    # A landing scenario has none of the storefront's experiments, so no funnel.
    landing = isinstance(scenario, _scenarios.LandingScenario)
    funnel = None if landing else Funnel.from_scenario(scenario)
    end = int(PLAN_DAY0.timestamp()) + days * _rhythm.DAY
    arrivals = history_arrivals(scenario, seed, days)
    numbers = list(range(1, len(arrivals) + 1))
    visiting = numbers if order is None else list(order(list(numbers)))
    if sorted(visiting) != numbers:
        raise ValueError("order visits every visitor once")
    if landing:
        visits = {n: landing_visit(scenario, seed, n, arrivals[n - 1], end, lib) for n in visiting}
    else:
        visits = {n: history_visit(scenario, funnel, seed, n, arrivals[n - 1], end, lib) for n in visiting}
    yield {
        "v": 1,
        "kind": "start",
        "app": "shoplab",
        "scenario": scenario.name,
        "seed": seed,
        "generated_at": _plan_time(generated_at),
        "day0": PLAN_DAY0.date().isoformat(),
        "days": days,
    }
    counts = dict.fromkeys(PLAN_KINDS, 0)
    for n in numbers:
        for record in visits[n]:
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
    *,
    order: Callable[[list[int]], Iterable[int]] | None = None,
) -> dict[str, int]:
    """Write the history plan for *days* days of the scenario at *seed*; its counts.

    One compact JSON object per line, keys sorted, each with ``"v": 1``, a ``kind`` and
    exactly that kind's keys:

    * ``start`` first: ``app``, ``scenario``, ``seed``, ``generated_at`` (the only value
      that depends on when the plan was made), ``day0`` (a Monday) and ``days``;
    * ``assign``: ``user``, ``exp``, ``variant``, ``at`` and ``context`` (the attributes a
      live assign sends): one per user and experiment, at the moment the walk reaches it;
    * ``event``: ``user``, ``exp`` (null for history before the period), ``name``,
      ``value`` (finite or null) and ``at``; an event with ``exp`` comes at or after that
      user's assign in it. A flag-attributed body is left out;
    * ``history_only``: ``user``, a user with history and no assignment;
    * ``end`` last: ``counts``, the lines of each of the three kinds above.

    Every ``at`` is ``YYYY-MM-DDTHH:MM:SS+00:00``, at or after ``day0`` for an assign, and
    before ``day0`` + ``days``. There are no exposure lines: a loader writes each
    assign's exposure. Users are in arrival order, each user's lines in time order. Only a
    scenario with returning history writes ``exp: null`` events: ``purchase`` lines
    inside its history window before the user's checkout assign, which may fall before
    ``day0``. This generator writes no ``history_only`` line.
    """
    counts: dict[str, int] = {}
    for record in plan_records(scenario, seed, days, generated_at, order=order):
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
    print(f"\nerror: 1 visitor dropped ({reason}); refusing to report", file=sys.stderr)
    return DROPPED_EXIT_CODE


def run_plan(args: argparse.Namespace, given: set[str], scenario: Any, out: TextIO, utcnow: Callable[[], datetime]) -> int:
    if args.backfill_days is None or args.plan_out is None:
        return _refuse("--backfill-days and --plan-out go together")
    if args.backfill_days < 1:
        return _refuse("--backfill-days is at least 1")
    live = [_option(dest) for dest in ("max_visitors", "ledger", "rate", "clock_speed") if dest in given]
    if live:
        return _refuse(f"{', '.join(live)}: a history plan sends nothing (its volume is the scenario's)")
    try:
        _ground_truth()
        stream = open(args.plan_out, "w", encoding="utf-8", newline="\n")
    except JourneyRefused as err:
        return _refuse(str(err))
    except OSError as err:
        return _refuse(f"cannot write {args.plan_out}: {err.strerror}")
    with stream:
        counts = write_plan(stream, scenario, args.seed, args.backfill_days, utcnow())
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
    if isinstance(scenario, _scenarios.LandingScenario):
        return _refuse(
            f"scenario {scenario.name} has no live mode: its visitors come through ShopLab's landing page;"
            " write a history plan with --backfill-days and --plan-out"
        )
    if "api_url" not in given:
        return _refuse("--scenario needs --api-url: journey mode has no default URL")
    if args.max_visitors <= 0:
        return _refuse("--scenario needs --max-visitors above 0: it is what bounds a journey run")
    if not _rhythm.MIN_CLOCK_SPEED <= args.clock_speed <= _rhythm.MAX_CLOCK_SPEED:
        return _refuse(f"--clock-speed is {_rhythm.MIN_CLOCK_SPEED:g}-{_rhythm.MAX_CLOCK_SPEED:g}, not {args.clock_speed:g}")
    peak = args.rate * scenario.rhythm.peak() * args.clock_speed * MAX_REQUESTS_PER_VISITOR * 60
    if peak > RATE_CEILING_PER_MINUTE:
        return _refuse(
            f"the peak is {peak:,.0f} requests a minute (--rate {args.rate:g} x the rhythm's peak"
            f" {scenario.rhythm.peak():g} x --clock-speed {args.clock_speed:g} x {MAX_REQUESTS_PER_VISITOR}"
            f" requests a visitor x 60 s), over the {RATE_CEILING_PER_MINUTE:,} a minute ceiling"
        )
    api_key = args.api_key or read_api_key_file(DEFAULT_API_KEY_FILE)
    if not api_key:
        return _refuse(f"no API key. Pass --api-key or run the ShopLab seed script to create {DEFAULT_API_KEY_FILE}.")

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
    funnel = Funnel.from_scenario(scenario)
    stats = Stats()
    origin = int(utcnow().timestamp())
    started = clock()
    next_report = started + REPORT_INTERVAL_S
    arrivals = scenario.rhythm.arrivals(random.Random(f"{args.seed}:arrivals"), args.rate, origin)
    print(
        f"ShopLab journey traffic → {args.api_url}  scenario={scenario.name}  seed={args.seed}  rate={args.rate:g}/s"
        f"  clock-speed={args.clock_speed:g}  max-visitors={args.max_visitors}",
        file=out,
    )
    # A run that stops early says why in its ledger too: the ledger's end lists the
    # failure, so the ledger alone shows the run failed (ledger.read refuses it).
    exit_code, failure = 0, None
    try:
        for n, at in enumerate(arrivals, 1):
            if stats.visitors >= args.max_visitors:
                break
            delay = started + (at - origin) / args.clock_speed - clock()
            if delay > 0:
                sleep(delay)
            try:
                run_journey_visitor(client, funnel, args.seed, n, stats)
            except ApiError as err:
                message = fatal_message(err, args.api_url)
                if message:
                    print(f"\nerror: {message}", file=sys.stderr)
                    exit_code = FATAL_EXIT_CODES.get(err.status, 1)
                    failure = f"the run stopped: the API answered {err.status}"
                else:
                    path = urllib.parse.urlparse(err.url).path or "the API"
                    reason = f"{path} answered {err.status} after {client._attempts()} attempt(s)"
                    exit_code, failure = _dropped(reason), f"1 visitor dropped ({reason})"
                break
            except Dropped as err:
                exit_code, failure = _dropped(str(err)), f"1 visitor dropped ({err})"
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
    if args.dry_run:
        return _refuse("--dry-run does not take --scenario")
    if "duration" in given:
        return _refuse("--duration does not take --scenario: --max-visitors bounds a journey run")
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
    rng = random.Random(args.seed)

    if args.dry_run:
        dry_run(rng, out)
        return 0

    api_key = args.api_key or read_api_key_file(DEFAULT_API_KEY_FILE)
    if not api_key:
        print(
            f"error: no API key. Pass --api-key or run the ShopLab seed script to create {DEFAULT_API_KEY_FILE}.",
            file=sys.stderr,
        )
        return 2

    client = client_factory(args.api_url, api_key)
    stats = Stats()
    interval = 1.0 / args.rate
    start = time.monotonic()
    next_report = start + REPORT_INTERVAL_S
    print(
        f"ShopLab traffic → {args.api_url}  key={api_key[:4]}…  rate={args.rate}/s  "
        f"duration={'∞' if not args.duration else f'{args.duration:g}s'}  seed={args.seed}",
        file=out,
    )
    exit_code = 0
    try:
        while True:
            now = time.monotonic()
            if args.duration and now - start >= args.duration:
                break
            if args.max_visitors and stats.visitors >= args.max_visitors:
                break
            try:
                run_visitor(client, rng, stats)
            except ApiError as err:
                message = fatal_message(err, args.api_url)
                if message:
                    print(f"\nerror: {message}", file=sys.stderr)
                    exit_code = FATAL_EXIT_CODES.get(err.status, 1)
                    break
                stats.errors += 1
                print(f"warning: {err}", file=sys.stderr)
            if time.monotonic() >= next_report:
                print(stats.render(), file=out)
                next_report += REPORT_INTERVAL_S
            target = start + stats.visitors * interval
            delay = target - time.monotonic()
            if delay > 0:
                sleep(delay)
    except KeyboardInterrupt:
        print("\ninterrupted", file=out)
    print(stats.render(), file=out)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
