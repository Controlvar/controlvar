"""Named scenarios for the ShopLab traffic generator: what a run plants.

A scenario states every value a ``traffic.py --scenario NAME`` run plants:

* each experiment's variants and traffic allocations, in creation order;
* each arm's rate of its experiment's primary metric (``ARM_METRICS``), and
  the funnel's other rates and the order value;
* how a history plan turns each feature flag on (its rollout percentage);
* the arrival rhythm (``rhythm.py``) and the history volume, so many visitors
  over so many days;
* the global holdout's salt and percentage, whose users a history plan
  leaves out;
* whale orders: the share of orders worth the median times a multiple;
* returning shoppers' purchases before the period: for each checkout arm, the
  chance that a returning shopper who begins checkout bought in the days
  before, given whether they buy now, the window those purchases fall in and
  how many there are.

``baseline`` is the storefront as seeded, and ``traffic.py``'s module
constants are bound to its values. ``backend/scripts/seed_shoplab.py`` holds
the same rates and allocations, and the demo holdout is
``backend/scripts/seed_streampulse.py``'s; a unit test holds each copy equal.
``checkout-returning`` is the checkout test a variance-reduced analysis reads:
a small lift, returning shoppers with purchases in the week before, and a few
whale orders.

Refused when a scenario is made, so at import (``ValueError``): a rate outside
[0, 1], an arm's rate for a variant its experiment does not have or a variant
with no rate, allocations that do not add up to 100, an exclusion group
(ShopLab has none), whale orders whose multiple is outside 20-50, returning
history that does not name each checkout arm once, and a history window that
does not lie between 1 and 7 days before the checkout assignment.

Standard library only. ``traffic.py`` loads this file by its path as
``shoplab_scenarios``, and this file loads ``rhythm.py`` the same way, as
``shoplab_rhythm``: never by a bare name, which another app's generator could
hold in the same interpreter.
"""

from __future__ import annotations

import importlib.util
import math
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import MappingProxyType, ModuleType
from typing import Any, Mapping


def _sibling(name: str) -> ModuleType:
    """``<name>.py`` beside this file, as ``shoplab_<name>``; the module
    already loaded from that file when there is one."""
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
Rhythm = _rhythm.Rhythm

HERO_KEY = "shoplab_hero_banner"
PLP_KEY = "shoplab_plp_sort"
PDP_KEY = "shoplab_pdp_buy_button"
CHECKOUT_KEY = "shoplab_checkout_flow"
#: The event each experiment's per-arm rate is the rate of.
ARM_METRICS: Mapping[str, str] = MappingProxyType(
    {
        HERO_KEY: "hero_cta_click",
        PLP_KEY: "product_click",
        PDP_KEY: "add_to_cart",
        CHECKOUT_KEY: "purchase",
    }
)


def _share(scenario: str, name: str, value: Any) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"scenario {scenario!r}: {name} is a number, not {value!r}")
    if not 0.0 <= value <= 1.0:
        raise ValueError(f"scenario {scenario!r}: {name} {value!r} is outside [0, 1]")


@dataclass(frozen=True)
class Scenario:
    """Every value one run plants. Mappings are stored read-only."""

    name: str
    summary: str
    #: Experiment key -> ((variant, allocation in percent), ...), creation order.
    allocations: Mapping[str, tuple[tuple[str, int], ...]]
    #: Experiment key -> {variant: rate of ``ARM_METRICS[key]``}.
    arm_rates: Mapping[str, Mapping[str, float]]
    #: P(purchase | hero click).
    hero_purchase_after_click: float
    #: P(add to cart | product click).
    add_to_cart_after_click: float
    #: P(product click | search), by whether the new search flag is on.
    search_click: Mapping[bool, float]
    #: Visitors who open a product page without clicking in the list.
    direct_pdp: float
    #: The order value is lognormal: this median, this sigma.
    order_value_median: float
    order_value_sigma: float
    #: Flag key -> rollout percentage: a history plan turns a flag on for a
    #: user whose flag bucket is below it.
    flag_rollouts: Mapping[str, int]
    rhythm: Rhythm
    #: A history plan brings this many visitors per ``history_days`` days.
    history_visitors: int
    history_days: int
    holdout_salt: str
    holdout_percentage: float
    #: Experiments of a mutual exclusion group: none for ShopLab.
    exclusion_group: tuple[str, ...] = ()
    #: The share of orders that are whale orders, worth ``order_value_median``
    #: times ``whale_multiple`` (20-50) instead of a lognormal draw. At 0 the
    #: walk takes no draw for it.
    whale_share: float = 0.0
    whale_multiple: float = 0.0
    #: Checkout arm -> (P if they buy, P if they do not): the chance that a
    #: returning shopper who begins checkout made purchases before the period,
    #: in a history plan. Empty: no history. For history that says nothing
    #: about the arm, choose them so that P(buy) x the first + (1 - P(buy)) x
    #: the second is the same in both arms, with the two as far apart in both.
    returning_history: Mapping[str, tuple[float, float]] = field(default_factory=dict)
    #: Those purchases fall this many days before the checkout assignment, in
    #: whole seconds.
    history_window: tuple[float, float] = (1.0, 6.5)
    #: Weights of 1, 2, ... purchases for a shopper with history.
    history_orders: tuple[float, ...] = (1.0,)

    def __post_init__(self) -> None:
        name = self.name
        allocations = {
            key: tuple((str(v), a) for v, a in arms)
            for key, arms in dict(self.allocations).items()
        }
        rates = {key: dict(table) for key, table in dict(self.arm_rates).items()}
        object.__setattr__(self, "allocations", MappingProxyType(allocations))
        object.__setattr__(
            self,
            "arm_rates",
            MappingProxyType({k: MappingProxyType(t) for k, t in rates.items()}),
        )
        object.__setattr__(
            self, "search_click", MappingProxyType(dict(self.search_click))
        )
        object.__setattr__(
            self, "flag_rollouts", MappingProxyType(dict(self.flag_rollouts))
        )
        object.__setattr__(self, "exclusion_group", tuple(self.exclusion_group))
        history = {
            str(arm): tuple(pair) for arm, pair in dict(self.returning_history).items()
        }
        object.__setattr__(self, "returning_history", MappingProxyType(history))
        object.__setattr__(self, "history_window", tuple(self.history_window))
        object.__setattr__(self, "history_orders", tuple(self.history_orders))

        if tuple(allocations) != tuple(ARM_METRICS):
            raise ValueError(
                f"scenario {name!r}: the experiments are {list(ARM_METRICS)}, not"
                f" {list(allocations)}"
            )
        for key, arms in allocations.items():
            names = [variant for variant, _ in arms]
            if len(set(names)) != len(names):
                raise ValueError(f"scenario {name!r}: {key} names a variant twice")
            if any(isinstance(a, bool) or not isinstance(a, int) for _, a in arms):
                raise ValueError(f"scenario {name!r}: {key}'s allocations are whole")
            total = sum(a for _, a in arms)
            if total != 100:
                raise ValueError(
                    f"scenario {name!r}: {key}'s allocations add up to {total}, not 100"
                )
        if tuple(rates) != tuple(allocations):
            raise ValueError(
                f"scenario {name!r}: per-arm rates are for {list(rates)}, not"
                f" {list(allocations)}"
            )
        for key, table in rates.items():
            arms = [variant for variant, _ in allocations[key]]
            unknown = sorted(set(table) - set(arms))
            missing = sorted(set(arms) - set(table))
            if unknown or missing:
                raise ValueError(
                    f"scenario {name!r}: {key} has no arm {unknown} or no rate for"
                    f" {missing}"
                )
            for variant, rate in table.items():
                _share(name, f"{key} {variant}'s rate", rate)
        for field_name in (
            "hero_purchase_after_click",
            "add_to_cart_after_click",
            "direct_pdp",
        ):
            _share(name, field_name, getattr(self, field_name))
        if set(self.search_click) != {True, False}:
            raise ValueError(f"scenario {name!r}: search_click is keyed by True, False")
        for flag_on, rate in self.search_click.items():
            _share(name, f"search_click[{flag_on}]", rate)
        if not (self.order_value_median > 0 and self.order_value_sigma >= 0):
            raise ValueError(
                f"scenario {name!r}: the order value's median is above 0 and its"
                " sigma at least 0"
            )
        if any(
            not math.isfinite(v)
            for v in (self.order_value_median, self.order_value_sigma)
        ):
            raise ValueError(f"scenario {name!r}: the order value is finite")
        for flag, rollout in self.flag_rollouts.items():
            if not 0 <= rollout <= 100:
                raise ValueError(
                    f"scenario {name!r}: flag {flag}'s rollout {rollout!r} is outside"
                    " 0-100"
                )
        if not isinstance(self.rhythm, Rhythm):
            raise ValueError(f"scenario {name!r}: rhythm is a rhythm.Rhythm")
        if not (self.history_visitors > 0 and self.history_days > 0):
            raise ValueError(
                f"scenario {name!r}: the history volume is above 0 visitors over"
                " above 0 days"
            )
        if not self.holdout_salt or not 0 <= self.holdout_percentage <= 100:
            raise ValueError(
                f"scenario {name!r}: the holdout has a salt and a percentage in 0-100"
            )
        if self.exclusion_group:
            raise ValueError(
                f"scenario {name!r}: ShopLab has no exclusion group, so a scenario"
                " states none"
            )
        _share(name, "whale_share", self.whale_share)
        if self.whale_share > 0 and not 20 <= self.whale_multiple <= 50:
            raise ValueError(
                f"scenario {name!r}: a whale order is the median times 20-50, not"
                f" {self.whale_multiple!r}"
            )
        checkout_arms = [variant for variant, _ in allocations[CHECKOUT_KEY]]
        if history and sorted(history) != sorted(checkout_arms):
            raise ValueError(
                f"scenario {name!r}: returning history names each checkout arm"
                f" {checkout_arms} once, not {sorted(history)}"
            )
        for arm, pair in history.items():
            if len(pair) != 2:
                raise ValueError(
                    f"scenario {name!r}: {arm}'s returning history is (P if they buy,"
                    " P if they do not)"
                )
            for label, p in zip(("buy", "do not buy"), pair):
                _share(name, f"{arm}'s history if they {label}", p)
        low, high = self.history_window
        if not 1.0 <= low < high < 7.0:
            raise ValueError(
                f"scenario {name!r}: the history window lies between 1 and 7 days"
                f" before the checkout assignment, not {self.history_window!r}"
            )
        if not self.history_orders or any(
            isinstance(w, bool) or not isinstance(w, (int, float)) or not w >= 0
            for w in self.history_orders
        ):
            raise ValueError(
                f"scenario {name!r}: history_orders are weights of 1, 2, ... purchases"
            )
        if not sum(self.history_orders) > 0:
            raise ValueError(f"scenario {name!r}: history_orders add up to above 0")


BASELINE = Scenario(
    name="baseline",
    summary="The storefront as seeded: the seed's rates and allocations, flat arrivals.",
    allocations={
        HERO_KEY: (("control", 50), ("video_hero", 50)),
        PLP_KEY: (("relevance", 34), ("price_low_high", 33), ("ml_personalized", 33)),
        PDP_KEY: (
            ("control", 25),
            ("green_add", 25),
            ("orange_buy_now", 25),
            ("green_buy_now", 25),
        ),
        CHECKOUT_KEY: (("standard", 50), ("one_page", 50)),
    },
    arm_rates={
        HERO_KEY: {"control": 0.12, "video_hero": 0.15},
        PLP_KEY: {"relevance": 0.22, "price_low_high": 0.19, "ml_personalized": 0.28},
        PDP_KEY: {
            "control": 0.080,
            "green_add": 0.085,
            "orange_buy_now": 0.105,
            "green_buy_now": 0.095,
        },
        CHECKOUT_KEY: {"standard": 0.62, "one_page": 0.68},
    },
    hero_purchase_after_click=0.25,
    add_to_cart_after_click=0.30,
    search_click={True: 0.35, False: 0.25},
    direct_pdp=0.10,
    order_value_median=85.0,
    order_value_sigma=0.5,
    flag_rollouts={"shoplab_new_search": 10, "shoplab_free_shipping_banner": 100},
    rhythm=Rhythm(),
    history_visitors=4000,
    history_days=14,
    holdout_salt="holdout:streampulse-demo-22",
    holdout_percentage=2,
)

#: The checkout test a variance-reduced analysis reads. One page lifts purchases from
#: 59.5% to 66% of shoppers who begin checkout: at 4,000 visitors over 14 days the
#: plain interval usually crosses zero (124 of seeds 1-200). A returning shopper who
#: begins checkout bought in the 1-6.5 days before with probability 0.95 if they buy
#: now and 0.24 if not (standard), 0.904 and 0.194 (one page). P(history) = P(buy) x
#: 0.95 + (1 - P(buy)) x 0.24 at the arm's rate is 0.66245 for standard and 0.66260
#: for one page, and the two probabilities are 0.71 apart in both arms, so a persona's
#: purchase shift moves both arms' shares alike: the history says nothing about the
#: arm, as a habit formed before the test would. They made 1, 2 or 3 such purchases
#: (weights 0.7, 0.2, 0.1). One order in 200 is a whale worth 50 times the median
#: order. The other rates are the storefront's.
CHECKOUT_RETURNING = replace(
    BASELINE,
    name="checkout-returning",
    summary=(
        "The storefront as seeded, with a small checkout lift, returning shoppers"
        " who bought in the week before, and whale orders."
    ),
    arm_rates={
        **BASELINE.arm_rates,
        CHECKOUT_KEY: {"standard": 0.595, "one_page": 0.66},
    },
    history_visitors=4000,
    history_days=14,
    whale_share=0.005,
    whale_multiple=50.0,
    returning_history={"standard": (0.95, 0.24), "one_page": (0.904, 0.194)},
    history_window=(1.0, 6.5),
    history_orders=(0.7, 0.2, 0.1),
)


#: Events that are exposures, never a landing scenario's metric: a loader writes
#: each assignment's exposure itself.
EXPOSURE_EVENTS = ("exposure", "experiment_exposure")


@dataclass(frozen=True)
class LandingScenario:
    """A test outside the storefront: one experiment on a landing page, which the page's
    server assigns as each visitor arrives (with no attributes), and one event, the
    metric, which a visitor sends with their arm's chance as their visit ends. It has
    none of the storefront's experiments, and a ``Scenario`` keeps its four.

    Refused when it is made, so at import (``ValueError``): no experiment key, or a
    storefront experiment's; fewer than two variants, or one named twice; allocations
    that are not whole or do not add up to 100; a rate for a variant the experiment does
    not have, a variant with no rate, or a rate outside [0, 1]; no metric, or an
    exposure; no visitors or no days; a holdout with no salt or a percentage outside
    0-100; and a visit length that is not whole seconds with 1 <= shortest <= longest.
    """

    name: str
    summary: str
    experiment: str
    #: ((variant, allocation in percent), ...), the control first.
    allocations: tuple[tuple[str, int], ...]
    metric: str
    #: Variant -> the chance a visitor in it sends ``metric``.
    arm_rates: Mapping[str, float]
    rhythm: Rhythm
    history_visitors: int
    history_days: int
    holdout_salt: str
    holdout_percentage: float
    #: A visit lasts this many whole seconds, shortest and longest.
    visit_seconds: tuple[int, int] = (5, 300)

    def __post_init__(self) -> None:
        name = self.name
        allocations = tuple((str(v), a) for v, a in self.allocations)
        rates = dict(self.arm_rates)
        object.__setattr__(self, "allocations", allocations)
        object.__setattr__(self, "arm_rates", MappingProxyType(rates))
        object.__setattr__(self, "visit_seconds", tuple(self.visit_seconds))

        if not isinstance(self.experiment, str) or not self.experiment:
            raise ValueError(f"scenario {name!r}: the experiment has a key")
        if self.experiment in ARM_METRICS:
            raise ValueError(
                f"scenario {name!r}: {self.experiment} is a storefront experiment,"
                " which only a storefront scenario plants"
            )
        names = [variant for variant, _ in allocations]
        if len(names) < 2:
            raise ValueError(f"scenario {name!r}: the experiment has two variants or more")
        if len(set(names)) != len(names):
            raise ValueError(f"scenario {name!r}: the experiment names a variant twice")
        if any(isinstance(a, bool) or not isinstance(a, int) for _, a in allocations):
            raise ValueError(f"scenario {name!r}: the allocations are whole")
        total = sum(a for _, a in allocations)
        if total != 100:
            raise ValueError(
                f"scenario {name!r}: the allocations add up to {total}, not 100"
            )
        unknown = sorted(set(rates) - set(names))
        missing = sorted(set(names) - set(rates))
        if unknown or missing:
            raise ValueError(
                f"scenario {name!r}: the experiment has no arm {unknown} or no rate"
                f" for {missing}"
            )
        for variant, rate in rates.items():
            _share(name, f"{variant}'s rate", rate)
        if not isinstance(self.metric, str) or not self.metric:
            raise ValueError(f"scenario {name!r}: the metric has an event name")
        if self.metric in EXPOSURE_EVENTS:
            raise ValueError(
                f"scenario {name!r}: the metric {self.metric!r} is an exposure, which a"
                " loader writes itself"
            )
        if not isinstance(self.rhythm, Rhythm):
            raise ValueError(f"scenario {name!r}: rhythm is a rhythm.Rhythm")
        if not (self.history_visitors > 0 and self.history_days > 0):
            raise ValueError(
                f"scenario {name!r}: the history volume is above 0 visitors over"
                " above 0 days"
            )
        if not self.holdout_salt or not 0 <= self.holdout_percentage <= 100:
            raise ValueError(
                f"scenario {name!r}: the holdout has a salt and a percentage in 0-100"
            )
        seconds = self.visit_seconds
        if (
            len(seconds) != 2
            or any(isinstance(s, bool) or not isinstance(s, int) for s in seconds)
            or not 1 <= seconds[0] <= seconds[1]
        ):
            raise ValueError(
                f"scenario {name!r}: a visit lasts whole seconds, 1 <= shortest <="
                f" longest, not {seconds!r}"
            )


#: A landing page and its redesign, split 50/50 by a split URL test on ShopLab's
#: server: the redesign's signup box brings newsletter signups from 8% to 14% of
#: visitors. A volume of 4,400 visitors over 14 days: at seed 1, 4,363 arrive, 77 of
#: them held out, so 4,286 are assigned; each arm has at least 2,000 at every seed
#: 1-200. A visit lasts 5-300 s, and a visitor who signs up does so as it ends.
LANDING_NEWSLETTER = LandingScenario(
    name="landing-newsletter",
    summary=(
        "A landing page and its redesign, 50/50, with newsletter signups at 8% and"
        " 14% of visitors."
    ),
    experiment="shoplab_landing_page",
    allocations=(("control", 50), ("redesign", 50)),
    metric="newsletter_signup",
    arm_rates={"control": 0.08, "redesign": 0.14},
    rhythm=Rhythm(),
    history_visitors=4400,
    history_days=14,
    holdout_salt=BASELINE.holdout_salt,
    holdout_percentage=BASELINE.holdout_percentage,
)

#: Every scenario, by name.
SCENARIOS: Mapping[str, Scenario | LandingScenario] = MappingProxyType(
    {
        BASELINE.name: BASELINE,
        CHECKOUT_RETURNING.name: CHECKOUT_RETURNING,
        LANDING_NEWSLETTER.name: LANDING_NEWSLETTER,
    }
)
