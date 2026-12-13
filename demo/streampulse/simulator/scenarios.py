"""Named scenarios for the StreamPulse traffic generator: what a run plants.

A scenario states every value a ``traffic.py --scenario NAME`` run plants:

* each experiment's variants and traffic allocations, in creation order;
* each arm's rate of every event a session draws by arm (``arm_rates``, shaped
  like ``backend/scripts/seed_streampulse.py``'s ``RATES``: ``share`` is the
  share of Wrapped viewers who share), the screens' visit rates and the
  subscription price;
* how a history plan turns each feature flag on: its targeting rule (every
  condition met turns it on) and otherwise its rollout percentage;
* the arrival rhythm (``rhythm.py``) and the history volume, so many devices
  over so many days;
* the global holdout's salt and percentage, whose devices a history plan
  leaves out, and the experiments and traffic allocation of the mutual
  exclusion group;
* the adoption of a new app version (``Adoption``), or None, which keeps the
  version each device drew.

``baseline`` is the app as seeded, and ``traffic.py``'s module constants are
bound to its values. ``adoption`` is the same app with version 3.2.1 rolling
out from the run's origin. The seed holds the same rates, allocations, flags,
group and holdout; a unit test holds each copy equal.

Refused when a scenario is made, so at import (``ValueError``): a rate outside
[0, 1], a rate for a variant its experiment does not have or a variant with no
rate, allocations that do not add up to 100, an exclusion group naming an
experiment the scenario does not have, and an adoption curve that is not a
share rising from 0 at the release.

Standard library only. ``traffic.py`` loads this file by its path as
``streampulse_scenarios``, and this file loads ``rhythm.py`` the same way, as
``streampulse_rhythm``: never by a bare name, which another app's generator
could hold in the same interpreter.
"""

from __future__ import annotations

import importlib.util
import math
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from types import MappingProxyType, ModuleType
from typing import Any, Mapping


def _sibling(name: str) -> ModuleType:
    """``<name>.py`` beside this file, as ``streampulse_<name>``; the module
    already loaded from that file when there is one."""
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
Rhythm = _rhythm.Rhythm

PUSH_KEY = "streampulse_push_frequency"
WRAPPED_KEY = "streampulse_wrapped"
BADGES_KEY = "streampulse_profile_badges"
ONBOARDING_KEY = "streampulse_onboarding_steps"
UPSELL_KEY = "streampulse_upsell_modal"
#: Each experiment's primary metric, in creation order.
ARM_METRICS: Mapping[str, str] = MappingProxyType(
    {
        PUSH_KEY: "notification_open",
        WRAPPED_KEY: "wrapped_view",
        BADGES_KEY: "badge_tap",
        ONBOARDING_KEY: "onboarding_complete",
        UPSELL_KEY: "subscribe",
    }
)
#: The events a session draws by arm, per experiment.
ARM_EVENTS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        PUSH_KEY: ("notification_open", "app_uninstall"),
        WRAPPED_KEY: ("wrapped_view", "share"),
        BADGES_KEY: ("badge_tap",),
        ONBOARDING_KEY: ("onboarding_complete", "first_play"),
        UPSELL_KEY: ("subscribe",),
    }
)

RECS_FLAG = "streampulse_recs_v2"
PLAYER_FLAG = "streampulse_player_v2"
AI_SEARCH_FLAG = "streampulse_ai_search"
OFFLINE_FLAG = "streampulse_offline_mode"
FLAG_KEYS: tuple[str, ...] = (RECS_FLAG, PLAYER_FLAG, AI_SEARCH_FLAG, OFFLINE_FLAG)
#: The operators a targeting condition may use.
OPERATORS = ("equals", "semver_gte")
DAY = 86400


def _version(text: Any) -> tuple[int, ...]:
    """``"17.4.0"`` -> (17, 4, 0); a part that is not a number reads as 0."""
    parts = [int(p) if p.isdigit() else 0 for p in str(text).strip().split(".")]
    return tuple(parts + [0] * (3 - len(parts)))


def matches(
    conditions: tuple[tuple[str, str, Any], ...], attributes: Mapping[str, Any]
) -> bool:
    """True when *attributes* meet every ``(attribute, operator, value)`` of
    *conditions*; a missing attribute meets none."""
    for attribute, operator, value in conditions:
        if attribute not in attributes:
            return False
        have = attributes[attribute]
        if operator == "equals":
            if have != value:
                return False
        elif _version(have) < _version(value):
            return False
    return True


def _share(scenario: str, name: str, value: Any) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"scenario {scenario!r}: {name} is a number, not {value!r}")
    if not 0.0 <= value <= 1.0:
        raise ValueError(f"scenario {scenario!r}: {name} {value!r} is outside [0, 1]")


@dataclass(frozen=True)
class Adoption:
    """A new app version rolling out.

    ``release`` is whole seconds after the run's origin (a history plan's day 0
    at 00:00, or a live run's start), as a burst's edges are. ``knots`` are
    ``(days since the release, share of devices on the new version by then)``,
    the share rising from ``(0, 0.0)`` and read straight between knots. A
    device upgrades ``lag(draw)`` days after the release, ``draw`` uniform in
    [0, 1) from the device's own stream; a draw at or above the last share
    never upgrades. Before its upgrade a device that drew the new version runs
    ``previous`` and any other runs the version it drew; after it, every
    device runs the new version.
    """

    version: str
    previous: str
    release: int
    knots: tuple[tuple[float, float], ...]

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "knots", tuple((float(d), float(s)) for d, s in self.knots)
        )
        if not self.version or not self.previous or self.version == self.previous:
            raise ValueError(
                "an adoption names a new version and a different previous one"
            )
        if isinstance(self.release, bool) or not isinstance(self.release, int):
            raise ValueError(
                f"an adoption's release is whole seconds, not {self.release!r}"
            )
        if self.release < 0:
            raise ValueError("an adoption's release is at or after the run's origin")
        if len(self.knots) < 2 or self.knots[0] != (0.0, 0.0):
            raise ValueError("an adoption's knots start at (0, 0.0) and have a second")
        for (d0, s0), (d1, s1) in zip(self.knots, self.knots[1:]):
            if not (math.isfinite(d1) and d1 > d0):
                raise ValueError("an adoption's knot days rise")
            if not (s0 <= s1 <= 1.0):
                raise ValueError("an adoption's shares rise and stay at most 1")

    def lag(self, draw: float) -> float | None:
        """The days after the release at which the device whose draw is *draw*
        upgrades; None when it never does."""
        for (d0, s0), (d1, s1) in zip(self.knots, self.knots[1:]):
            if s0 <= draw < s1:
                return d0 + (draw - s0) / (s1 - s0) * (d1 - d0)
        return None

    def share(self, days: float) -> float:
        """The share of devices on the new version *days* after the release."""
        if days <= 0:
            return 0.0
        for (d0, s0), (d1, s1) in zip(self.knots, self.knots[1:]):
            if days < d1:
                return s0 + (days - d0) / (d1 - d0) * (s1 - s0)
        return self.knots[-1][1]


@dataclass(frozen=True)
class Scenario:
    """Every value one run plants. Mappings are stored read-only."""

    name: str
    summary: str
    #: Experiment key -> ((variant, allocation in percent), ...), creation order.
    allocations: Mapping[str, tuple[tuple[str, int], ...]]
    #: Experiment key -> event name -> {variant: rate} (``ARM_EVENTS``).
    arm_rates: Mapping[str, Mapping[str, Mapping[str, float]]]
    #: P(a screen is visited) when nothing on it converts.
    player_visit: float
    search_visit: float
    profile_visit: float
    payments_visit: float
    subscription_price: float
    #: Flag key -> rollout percentage, for a device its targeting rule leaves.
    flag_rollouts: Mapping[str, int]
    #: Flag key -> ((attribute, operator, value), ...): every one met turns the
    #: flag on.
    flag_rules: Mapping[str, tuple[tuple[str, str, Any], ...]]
    rhythm: Rhythm
    #: A history plan brings this many devices per ``history_days`` days.
    history_devices: int
    history_days: int
    holdout_salt: str
    holdout_percentage: float
    #: The experiments of the mutual exclusion group, and its traffic allocation.
    exclusion_group: tuple[str, ...]
    exclusion_traffic_allocation: float
    adoption: Adoption | None = None

    def __post_init__(self) -> None:
        name = self.name
        allocations = {
            key: tuple((str(v), a) for v, a in arms)
            for key, arms in dict(self.allocations).items()
        }
        rates = {
            key: {event: dict(table) for event, table in dict(events).items()}
            for key, events in dict(self.arm_rates).items()
        }
        rules = {
            key: tuple((str(a), str(o), v) for a, o, v in conditions)
            for key, conditions in dict(self.flag_rules).items()
        }
        object.__setattr__(self, "allocations", MappingProxyType(allocations))
        object.__setattr__(
            self,
            "arm_rates",
            MappingProxyType(
                {
                    key: MappingProxyType(
                        {e: MappingProxyType(t) for e, t in events.items()}
                    )
                    for key, events in rates.items()
                }
            ),
        )
        object.__setattr__(
            self, "flag_rollouts", MappingProxyType(dict(self.flag_rollouts))
        )
        object.__setattr__(self, "flag_rules", MappingProxyType(rules))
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
        for key, events in rates.items():
            if tuple(events) != ARM_EVENTS[key]:
                raise ValueError(
                    f"scenario {name!r}: {key}'s rates are for {list(events)}, not"
                    f" {list(ARM_EVENTS[key])}"
                )
            arms = [variant for variant, _ in allocations[key]]
            for event, table in events.items():
                unknown = sorted(set(table) - set(arms))
                missing = sorted(set(arms) - set(table))
                if unknown or missing:
                    raise ValueError(
                        f"scenario {name!r}: {key} has no arm {unknown} or no"
                        f" {event} rate for {missing}"
                    )
                for variant, rate in table.items():
                    _share(name, f"{key} {variant}'s {event} rate", rate)
        for field_name in (
            "player_visit",
            "search_visit",
            "profile_visit",
            "payments_visit",
        ):
            _share(name, field_name, getattr(self, field_name))
        price = self.subscription_price
        if isinstance(price, bool) or not (
            isinstance(price, (int, float)) and math.isfinite(price) and price > 0
        ):
            raise ValueError(f"scenario {name!r}: the subscription price is above 0")
        if tuple(self.flag_rollouts) != FLAG_KEYS:
            raise ValueError(
                f"scenario {name!r}: the flags are {list(FLAG_KEYS)}, not"
                f" {list(self.flag_rollouts)}"
            )
        for flag, rollout in self.flag_rollouts.items():
            if isinstance(rollout, bool) or not isinstance(rollout, int):
                raise ValueError(f"scenario {name!r}: flag {flag}'s rollout is whole")
            if not 0 <= rollout <= 100:
                raise ValueError(
                    f"scenario {name!r}: flag {flag}'s rollout {rollout!r} is outside"
                    " 0-100"
                )
        for flag, conditions in rules.items():
            if flag not in FLAG_KEYS or not conditions:
                raise ValueError(
                    f"scenario {name!r}: a rule is for a flag of {list(FLAG_KEYS)} and"
                    " has a condition"
                )
            for _, operator, _ in conditions:
                if operator not in OPERATORS:
                    raise ValueError(
                        f"scenario {name!r}: operator {operator!r} is not one of"
                        f" {list(OPERATORS)}"
                    )
        if not isinstance(self.rhythm, Rhythm):
            raise ValueError(f"scenario {name!r}: rhythm is a rhythm.Rhythm")
        if not (self.history_devices > 0 and self.history_days > 0):
            raise ValueError(
                f"scenario {name!r}: the history volume is above 0 devices over"
                " above 0 days"
            )
        if not self.holdout_salt or not 0 <= self.holdout_percentage <= 100:
            raise ValueError(
                f"scenario {name!r}: the holdout has a salt and a percentage in 0-100"
            )
        group = self.exclusion_group
        if len(set(group)) != len(group) or not set(group) <= set(allocations):
            raise ValueError(
                f"scenario {name!r}: the exclusion group {list(group)} names each of"
                " its experiments once, all of them the scenario's"
            )
        if not 0 < self.exclusion_traffic_allocation <= 1:
            raise ValueError(
                f"scenario {name!r}: the exclusion group's traffic allocation is in"
                " (0, 1]"
            )
        if self.adoption is not None and not isinstance(self.adoption, Adoption):
            raise ValueError(f"scenario {name!r}: adoption is an Adoption or None")


BASELINE = Scenario(
    name="baseline",
    summary="The app as seeded: the seed's rates and allocations, the drawn app versions, flat arrivals.",
    allocations={
        PUSH_KEY: (("daily", 50), ("three_weekly", 50)),
        WRAPPED_KEY: (("control", 50), ("wrapped_2026", 50)),
        BADGES_KEY: (("control", 50), ("badges", 50)),
        ONBOARDING_KEY: (("five_step", 50), ("three_step", 50)),
        UPSELL_KEY: (("control", 50), ("value_modal", 50)),
    },
    arm_rates={
        PUSH_KEY: {
            "notification_open": {"daily": 0.22, "three_weekly": 0.27},
            "app_uninstall": {"daily": 0.018, "three_weekly": 0.011},
        },
        WRAPPED_KEY: {
            "wrapped_view": {"control": 0.0, "wrapped_2026": 0.41},
            "share": {"control": 0.06, "wrapped_2026": 0.12},
        },
        BADGES_KEY: {"badge_tap": {"control": 0.03, "badges": 0.14}},
        ONBOARDING_KEY: {
            "onboarding_complete": {"five_step": 0.58, "three_step": 0.71},
            "first_play": {"five_step": 0.45, "three_step": 0.56},
        },
        UPSELL_KEY: {"subscribe": {"control": 0.024, "value_modal": 0.031}},
    },
    player_visit=0.75,
    search_visit=0.35,
    profile_visit=0.50,
    payments_visit=0.30,
    subscription_price=9.99,
    flag_rollouts={
        RECS_FLAG: 100,
        PLAYER_FLAG: 5,
        AI_SEARCH_FLAG: 0,
        OFFLINE_FLAG: 100,
    },
    flag_rules={
        PLAYER_FLAG: (("employee", "equals", True),),
        AI_SEARCH_FLAG: (
            ("os", "equals", "iOS"),
            ("os_version", "semver_gte", "17.0.0"),
            ("region", "equals", "US"),
            ("tier", "equals", "premium"),
        ),
    },
    rhythm=Rhythm(),
    history_devices=3000,
    history_days=7,
    holdout_salt="holdout:streampulse-demo-22",
    holdout_percentage=2,
    exclusion_group=(WRAPPED_KEY, BADGES_KEY),
    exclusion_traffic_allocation=1.0,
)

#: Version 3.2.1's curve: the phased release's 1, 2, 5, 10, 20 and 50% on days
#: 1-6, 70% on day 7 when it reaches every device, about 85% by day 14, then a
#: tail that leaves 1% on older versions after 90 days.
ADOPTION_3_2_1 = Adoption(
    version="3.2.1",
    previous="3.2.0",
    release=0,
    knots=(
        (0, 0.0),
        (1, 0.01),
        (2, 0.02),
        (3, 0.05),
        (4, 0.10),
        (5, 0.20),
        (6, 0.50),
        (7, 0.70),
        (14, 0.85),
        (28, 0.95),
        (90, 0.99),
    ),
)

ADOPTION = replace(
    BASELINE,
    name="adoption",
    summary="The app as seeded, with version 3.2.1 rolling out from the run's origin.",
    adoption=ADOPTION_3_2_1,
)

#: Every scenario, by name.
SCENARIOS: Mapping[str, Scenario] = MappingProxyType(
    {BASELINE.name: BASELINE, ADOPTION.name: ADOPTION}
)
