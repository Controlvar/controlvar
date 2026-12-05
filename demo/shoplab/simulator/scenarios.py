"""Named scenarios for the ShopLab traffic generator: what a run plants.

A scenario states every value a ``traffic.py --scenario NAME`` run plants:

* each experiment's variants and traffic allocations, in creation order;
* each arm's rate of its experiment's primary metric (``ARM_METRICS``), and
  the funnel's other rates and the order value;
* how a history plan turns each feature flag on (its rollout percentage);
* the arrival rhythm (``rhythm.py``) and the history volume, so many visitors
  over so many days;
* the global holdout's salt and percentage, whose users a history plan
  leaves out.

``baseline`` is the storefront as seeded, and ``traffic.py``'s module
constants are bound to its values. ``backend/scripts/seed_shoplab.py`` holds
the same rates and allocations, and the demo holdout is
``backend/scripts/seed_streampulse.py``'s; a unit test holds each copy equal.

Refused when a scenario is made, so at import (``ValueError``): a rate outside
[0, 1], an arm's rate for a variant its experiment does not have or a variant
with no rate, allocations that do not add up to 100, and an exclusion group
(ShopLab has none).

Standard library only. ``traffic.py`` loads this file by its path as
``shoplab_scenarios``, and this file loads ``rhythm.py`` the same way, as
``shoplab_rhythm``: never by a bare name, which another app's generator could
hold in the same interpreter.
"""

from __future__ import annotations

import importlib.util
import math
import sys
from dataclasses import dataclass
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

#: Every scenario, by name. Only ``baseline`` ships today.
SCENARIOS: Mapping[str, Scenario] = MappingProxyType({BASELINE.name: BASELINE})
