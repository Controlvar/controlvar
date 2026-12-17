"""Journey answer keys (#2381): what a journey asserts at each of its moments,
and the judging of what a server answered against it.

A key is a TOML file (``tests/ground_truth/journeys/<slug>.toml``). Its top
level names the ``journey`` (a slug, never a number), the ``app``, a
``title``, what it reads, the profiles it ``applies_to`` (``core``,
``full``), an optional ``not_applicable`` table (profile -> the reason the
journey does not run there) and the ``features`` it shows. What it reads is
exactly one of a ``flag`` (its key) and an ``[experiment]`` table: the
experiment's ``key``, a ``search`` fragment of its name (the experiments list
searches names and descriptions, never keys), and the ``confidence_level``
and ``correction_method`` it is analysed with. An optional ``[planted]``
table copies the scenario a history plan was generated from (``scenario``,
``seed``, ``days``, and for an adoption curve ``version``, ``previous``,
``release`` and ``knots``, all four or none). Then one ``[[moment]]`` per
point the journey is read at:
``name``, ``source`` (``api``: read from a running server; ``plan``: read from
the history plan), an optional ``daily``, an optional ``settle_seconds`` (at
most 600: how long the checker re-reads the moment's schedule row while a
background scheduler may still be moving it, before it reads the rest), and
its rows (``[[moment.row]]``).

Every row has an ``id``, a ``kind``, the ``feature`` it asserts, a
``tolerance`` and its kind's fields. The tolerance is ``"exact"``; a
``results``, ``cuped``, ``srm`` or ``segment`` row may instead give a number
above 0 and at most ``MAX_TOLERANCE`` (1e-6), within which each computed
number must lie, relative to the larger of 1 and the expected value (counts,
flags and names stay exact). Below 1 it is therefore absolute, and cannot
tell apart values smaller than itself (``near``). The kinds:

* ``flag``: ``status``, ``rollout_percentage`` and ``rules``, the targeting
  rules as groups of ``[attribute, operator, value]`` conditions (groups joined
  by OR, conditions by AND; ids ignored);
* ``schedule``: the flag's one rollout schedule's ``status``, its ``stages``
  (target percentages in stage order) and ``in_progress`` (the orders of the
  stages in progress);
* ``safety_config``: ``enabled``, ``rollback_percentage``, the ``error_rate``
  thresholds and comparison, and ``stored`` (a stored config, not the default
  the server answers with the nil id);
* ``audit``: the newest ``safety_rollback`` entry of the flag:
  ``previous_percentage``, ``new_percentage``, ``deactivated`` and
  ``paused_schedule`` (whether it paused exactly the schedule read with it);
* ``evaluate``: what ``GET /api/v1/feature-flags/evaluate/{key}`` answers
  ``user`` with ``context``: ``enabled`` and ``reason`` (``targeting_rule``,
  ``rollout`` or ``inactive``);
* ``plan_share``: on ``day`` of the history plan, the devices that ``arrived``
  and those of them ``on_version`` (the planted version);
* ``results``: what ``GET /api/v1/results/{id}?use_cache=false`` answers for
  ``metric`` (its name), ``treatment`` against ``control``: each arm's users
  and, for a ``conversion`` metric, its converting users; the treatment's
  ``absolute_difference`` and its interval; for a conversion metric its
  ``p_value``, ``adjusted_p_value`` and ``is_significant``; and the response's
  confidence level and correction. ``event`` is the metric's event and
  ``metric_type`` one of ``conversion``, ``revenue`` and ``count``;
* ``cuped``: what ``GET /api/v1/results/{id}/cuped`` answers for ``metric``,
  ``treatment`` against ``control``, with ``event`` the outcome's event and
  ``covariate_event`` the history's, read over ``lookback_days``: every
  number of the comparison, its ``unavailable_reason``, the two sample sizes,
  and the response's confidence level, correction and lookback;
* ``srm``: the sample ratio check of ``GET /results/{id}?use_cache=false``
  (its ``srm``), ``treatment`` against ``control`` under ``allocation`` (the
  two variants' traffic allocations, control first): each arm's ``observed``
  assignments, the check's ``p_value`` and its ``warning`` (p below 0.001,
  ``SRM_THRESHOLD``);
* ``segment``: what ``GET /results/{id}/segments/{segment_id}`` answers for
  the ID-list segment named ``segment``, whose members are the users of the
  plan with a ``members_event`` event: the list's ``member_count``, the
  experiment's users, the whole experiment's warning, ``is_exploratory``, the
  sample ratio check of the members assigned (each arm's ``observed``, the
  ``p_value`` and the ``warning``) and the summary's ``recommendation``, the
  key's literal: under a warning of either check it must be ``INCONCLUSIVE``,
  as the product makes it, or the row fails.

A computed row (``results``, ``cuped``, ``srm`` or ``segment``) holds no
numbers: what the server must answer is computed from the history plan the
journey loaded (``expected``), with ``reference`` (the difference and Fisher's
p by ``reference.compare``, a proportion's interval by
``reference.newcombe_interval``, a mean's by ``reference.welch``, a sample
ratio check's p by ``reference.srm_p``) and ``cuped``. The plan is read as the
loader writes it: each ``assign`` line is one user's assignment, each
``event`` line with an ``exp`` is tagged with that experiment, and a line with
``exp`` null is untagged history. A metric's conversion window is not
modelled. A sample ratio check reads two variants: a plan that assigns a
third is refused.

``load`` refuses a key that could pass while asserting nothing: an unknown
field at any level, no moments or a moment with no rows, a declared feature no
row asserts or a row asserting an undeclared one, a row with no tolerance or
one outside its bound, duplicate ids, an unknown kind, a reason outside the
three, a key that reads both a flag and an experiment or neither, a row
of a kind the key cannot read (a flag row in an experiment's key, a
``results`` row in a flag's), an allocation that is not two numbers above 0,
and a recommendation the product never answers. ``judge`` prints
PASS or FAIL per row with the field that differs and "N of N assertions"; a
moment with nothing judged fails, and so does a profile the journey does not
apply to, unless ``not_applicable`` gives the reason (then it is counted apart,
and passes). A ``daily`` moment needs the live tail's start and end: a tail
that spans two UTC dates fails every row of it rather than judge it.

``flag_answer`` is who a flag serves, from the flag hash (``hashing``);
``plan_adoption`` reads a history plan's adoption per day, and
``plan_experiment`` one experiment's users and events. The standard library,
and the library's own ``reference`` and ``cuped`` for the computed kinds.
"""

from __future__ import annotations

import json
import math
import re
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from ground_truth import cuped, hashing, reference

PROFILES = ("core", "full")
SOURCES = ("api", "plan")
TOLERANCES = ("exact",)
#: The kinds whose expected values are computed from the plan, and so may
#: take a numeric tolerance.
COMPUTED_KINDS = ("results", "cuped", "srm", "segment")
#: A sample ratio check warns below this p-value (docs/guides/user-guide.md,
#: "Sample Ratio Check", :332).
SRM_THRESHOLD = 0.001
#: The recommendations the results answer (docs/guides/user-guide.md:313),
#: and the one a sample ratio warning makes (:333).
RECOMMENDATIONS = ("SHIP_VARIANT", "KEEP_CONTROL", "CONTINUE_TESTING", "INCONCLUSIVE")
SRM_RECOMMENDATION = "INCONCLUSIVE"
#: The widest numeric tolerance a computed row may give.
MAX_TOLERANCE = 1e-6
#: The metric types a ``results`` row reads, and how each is analysed.
METRIC_TYPES = ("conversion", "revenue", "count")
REASONS = ("targeting_rule", "rollout", "inactive")
#: The id the server gives the safety config it answers when none is stored.
NIL_ID = "00000000-0000-0000-0000-000000000000"
DAY = 86400
DAILY_SPLIT = "the live tail spans two UTC dates; daily rows not judged"

_SLUG = re.compile(r"[a-z][a-z0-9]*(-[a-z0-9]+)*")
_NUMBER = re.compile(r"j?[0-9]+")


class JourneyRefused(Exception):
    """A key, a plan or a run is refused; the message says why."""


# -- types --------------------------------------------------------------------


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _is_text(value: Any) -> bool:
    return isinstance(value, str) and value != ""


def _is_bool(value: Any) -> bool:
    return isinstance(value, bool)


def _is_ints(value: Any) -> bool:
    return isinstance(value, list) and all(_is_int(v) for v in value)


def _is_table(value: Any) -> bool:
    return isinstance(value, dict)


def _is_scalar(value: Any) -> bool:
    return isinstance(value, (str, bool)) or _is_number(value)


def _is_allocation(value: Any) -> bool:
    """Two traffic allocations above 0, the control's first."""
    return (
        isinstance(value, list)
        and len(value) == 2
        and all(_is_number(v) and v > 0 for v in value)
    )


def _is_rules(value: Any) -> bool:
    return isinstance(value, list) and all(
        isinstance(group, list)
        and group
        and all(
            isinstance(condition, list)
            and len(condition) == 3
            and _is_text(condition[0])
            and _is_text(condition[1])
            and _is_scalar(condition[2])
            for condition in group
        )
        for group in value
    )


#: Each kind's fields and what each must be.
KINDS: Mapping[str, Mapping[str, Any]] = {
    "flag": {"status": _is_text, "rollout_percentage": _is_int, "rules": _is_rules},
    "schedule": {"status": _is_text, "stages": _is_ints, "in_progress": _is_ints},
    "safety_config": {
        "enabled": _is_bool,
        "rollback_percentage": _is_int,
        "error_rate_warning": _is_number,
        "error_rate_critical": _is_number,
        "error_rate_comparison": _is_text,
        "stored": _is_bool,
    },
    "audit": {
        "previous_percentage": _is_int,
        "new_percentage": _is_int,
        "deactivated": _is_bool,
        "paused_schedule": _is_bool,
    },
    "evaluate": {
        "user": _is_text,
        "context": _is_table,
        "enabled": _is_bool,
        "reason": _is_text,
    },
    "plan_share": {"day": _is_int, "arrived": _is_int, "on_version": _is_int},
    "results": {
        "metric": _is_text,
        "event": _is_text,
        "metric_type": _is_text,
        "control": _is_text,
        "treatment": _is_text,
    },
    "cuped": {
        "metric": _is_text,
        "event": _is_text,
        "covariate_event": _is_text,
        "lookback_days": _is_int,
        "control": _is_text,
        "treatment": _is_text,
    },
    "srm": {"control": _is_text, "treatment": _is_text, "allocation": _is_allocation},
    "segment": {
        "segment": _is_text,
        "members_event": _is_text,
        "control": _is_text,
        "treatment": _is_text,
        "allocation": _is_allocation,
        "recommendation": _is_text,
    },
}
#: The kinds a moment of each source may hold.
SOURCE_KINDS = {
    "api": (
        "flag",
        "schedule",
        "safety_config",
        "audit",
        "evaluate",
        "results",
        "cuped",
        "srm",
        "segment",
    ),
    "plan": ("plan_share",),
}
#: The kinds a key that reads a flag may hold; the rest of the api kinds
#: need its ``[experiment]``.
FLAG_KINDS = ("flag", "schedule", "safety_config", "audit", "evaluate", "plan_share")
#: The fields of a ``results`` row judged for a metric analysed as a mean
#: (its p-value is a permutation test's, which no tolerance of 1e-6 can hold).
RESULTS_MEAN_JUDGED = (
    "confidence_level",
    "correction_method",
    "control_users",
    "treatment_users",
    "absolute_difference",
    "absolute_difference_ci",
)
#: The numbers of one CUPED comparison, as the route names them.
CUPED_NUMBERS = (
    "theta",
    "adjusted_control_mean",
    "adjusted_treatment_mean",
    "adjusted_effect",
    "adjusted_se",
    "adjusted_p_value",
    "adjusted_ci_lower",
    "adjusted_ci_upper",
    "unadjusted_effect",
    "unadjusted_se",
    "corrected_p_value",
    "variance_reduction_pct",
    "covariate_coverage_pct",
)
#: The fields judged against the server's answer; the rest say what to ask.
JUDGED: Mapping[str, tuple[str, ...]] = {
    "flag": ("status", "rollout_percentage", "rules"),
    "schedule": ("status", "stages", "in_progress"),
    "safety_config": (
        "enabled",
        "rollback_percentage",
        "error_rate_warning",
        "error_rate_critical",
        "error_rate_comparison",
        "stored",
    ),
    "audit": (
        "previous_percentage",
        "new_percentage",
        "deactivated",
        "paused_schedule",
    ),
    "evaluate": ("enabled", "reason"),
    "plan_share": ("arrived", "on_version"),
    # A conversion metric's; a mean's are RESULTS_MEAN_JUDGED.
    "results": (
        *RESULTS_MEAN_JUDGED,
        "control_conversions",
        "treatment_conversions",
        "p_value",
        "adjusted_p_value",
        "is_significant",
    ),
    "cuped": (
        "confidence_level",
        "correction_method",
        "covariate_lookback_days",
        "covariate_event_name",
        "control_sample_size",
        "treatment_sample_size",
        *CUPED_NUMBERS,
        "is_significant",
        "unavailable_reason",
    ),
    "srm": ("control_observed", "treatment_observed", "p_value", "warning"),
    "segment": (
        "member_count",
        "experiment_users",
        "experiment_srm_warning",
        "is_exploratory",
        "control_observed",
        "treatment_observed",
        "p_value",
        "warning",
        "recommendation",
    ),
}
ROW_FIELDS = ("id", "kind", "feature", "tolerance")
MOMENT_FIELDS = {
    "name": _is_text,
    "source": _is_text,
    "daily": _is_bool,
    "settle_seconds": _is_int,
    "row": None,
}
#: The longest a moment may wait for a background scheduler.
MAX_SETTLE_SECONDS = 600
PLANTED_FIELDS = {
    "scenario": _is_text,
    "seed": _is_int,
    "days": _is_int,
}
#: An adoption curve's fields of ``[planted]``: all four or none.
ADOPTION_FIELDS = {
    "version": _is_text,
    "previous": _is_text,
    "release": _is_int,
    "knots": None,
}
EXPERIMENT_FIELDS = {
    "key": _is_text,
    "search": _is_text,
    "confidence_level": _is_number,
    "correction_method": _is_text,
}
TOP_FIELDS = (
    "journey",
    "app",
    "title",
    "flag",
    "experiment",
    "applies_to",
    "not_applicable",
    "features",
    "planted",
    "moment",
)
OPTIONAL_TOP = ("not_applicable", "planted", "flag", "experiment")


# -- the key ------------------------------------------------------------------


@dataclass(frozen=True)
class Row:
    id: str
    kind: str
    feature: str
    #: ``"exact"``, or for a computed kind a number up to MAX_TOLERANCE.
    tolerance: str | float
    fields: Mapping[str, Any]


@dataclass(frozen=True)
class Moment:
    name: str
    source: str
    daily: bool
    rows: tuple[Row, ...]
    settle_seconds: int = 0

    @property
    def computed(self) -> bool:
        """Whether a row's expected values come from the history plan."""
        return any(r.kind in COMPUTED_KINDS for r in self.rows)


@dataclass(frozen=True)
class Planted:
    scenario: str
    seed: int
    days: int
    #: None for a plan with no adoption curve.
    version: str | None = None
    previous: str | None = None
    release: int | None = None
    knots: tuple[tuple[float, float], ...] = ()


@dataclass(frozen=True)
class Experiment:
    """The experiment a key reads: found by ``search``, then by ``key``."""

    key: str
    search: str
    confidence_level: float
    correction_method: str


@dataclass(frozen=True)
class Key:
    journey: str
    app: str
    title: str
    #: Exactly one of ``flag`` and ``experiment`` is set.
    flag: str | None
    applies_to: tuple[str, ...]
    not_applicable: Mapping[str, str]
    features: tuple[str, ...]
    planted: Planted | None
    moments: tuple[Moment, ...]
    experiment: Experiment | None = None

    def moment(self, name: str) -> Moment:
        for moment in self.moments:
            if moment.name == name:
                return moment
        names = ", ".join(m.name for m in self.moments)
        raise JourneyRefused(f"the key has no moment {name!r}; it has {names}")

    def plan_start(self) -> dict[str, Any]:
        """What the start line of the plan this key reads must say."""
        if self.planted is None:
            raise JourneyRefused("the key plants no scenario, so it reads no plan")
        return {
            "app": self.app,
            "scenario": self.planted.scenario,
            "seed": self.planted.seed,
            "days": self.planted.days,
        }


def _unknown(where: str, data: Mapping[str, Any], allowed: Iterable[str]) -> None:
    extra = sorted(set(data) - set(allowed))
    if extra:
        raise JourneyRefused(f"{where} has unknown field {extra[0]!r}")


def _require(where: str, data: Mapping[str, Any], name: str, check: Any) -> Any:
    if name not in data:
        raise JourneyRefused(f"{where} lacks {name!r}")
    value = data[name]
    if check is not None and not check(value):
        raise JourneyRefused(f"{where}: {name!r} is not what it must be ({value!r})")
    return value


def _profiles(where: str, value: Any) -> tuple[str, ...]:
    if (
        not isinstance(value, list)
        or not value
        or any(p not in PROFILES for p in value)
        or len(set(value)) != len(value)
    ):
        raise JourneyRefused(f"{where} lists profiles from {', '.join(PROFILES)}")
    return tuple(value)


def _planted(data: Any) -> Planted:
    if not isinstance(data, dict):
        raise JourneyRefused("[planted] is a table")
    _unknown("[planted]", data, (*PLANTED_FIELDS, *ADOPTION_FIELDS))
    values = {
        name: _require("[planted]", data, name, check)
        for name, check in PLANTED_FIELDS.items()
    }
    if values["days"] < 1:
        raise JourneyRefused("[planted]: 'days' is at least 1")
    given = [name for name in ADOPTION_FIELDS if name in data]
    if not given:
        return Planted(**values)
    if len(given) != len(ADOPTION_FIELDS):
        missing = [name for name in ADOPTION_FIELDS if name not in data]
        raise JourneyRefused(
            f"[planted] lacks {missing[0]!r}: an adoption curve gives"
            f" {', '.join(ADOPTION_FIELDS)}, all four"
        )
    values.update(
        {
            name: _require("[planted]", data, name, check)
            for name, check in ADOPTION_FIELDS.items()
        }
    )
    knots = values["knots"]
    if not isinstance(knots, list) or not all(
        isinstance(k, list) and len(k) == 2 and all(_is_number(v) for v in k)
        for k in knots
    ):
        raise JourneyRefused("[planted]: 'knots' are [day, share] pairs")
    if values["release"] < 0:
        raise JourneyRefused("[planted]: 'days' is at least 1, 'release' at least 0")
    return Planted(
        scenario=values["scenario"],
        seed=values["seed"],
        days=values["days"],
        version=values["version"],
        previous=values["previous"],
        release=values["release"],
        knots=tuple((float(d), float(s)) for d, s in knots),
    )


def _experiment(data: Any) -> Experiment:
    if not isinstance(data, dict):
        raise JourneyRefused("[experiment] is a table")
    _unknown("[experiment]", data, EXPERIMENT_FIELDS)
    values = {
        name: _require("[experiment]", data, name, check)
        for name, check in EXPERIMENT_FIELDS.items()
    }
    if not 0 < values["confidence_level"] < 1:
        raise JourneyRefused(
            "[experiment]: 'confidence_level' is strictly between 0 and 1"
        )
    if values["correction_method"] not in reference.CORRECTION_METHODS:
        raise JourneyRefused(
            f"[experiment]: 'correction_method' is one of"
            f" {', '.join(reference.CORRECTION_METHODS)}"
        )
    return Experiment(
        key=values["key"],
        search=values["search"],
        confidence_level=float(values["confidence_level"]),
        correction_method=values["correction_method"],
    )


def _tolerance(where: str, kind: str, value: Any) -> str | float:
    """``"exact"``, or for a computed kind a number in (0, MAX_TOLERANCE]."""
    if value in TOLERANCES and isinstance(value, str):
        return value
    if kind in COMPUTED_KINDS:
        if _is_number(value) and 0 < value <= MAX_TOLERANCE:
            return float(value)
        raise JourneyRefused(
            f"{where}: tolerance {value!r} is 'exact' or a number above 0 and at"
            f" most {MAX_TOLERANCE:g}"
        )
    raise JourneyRefused(
        f"{where}: tolerance {value!r} is not one of {', '.join(TOLERANCES)}"
    )


def _row(moment: str, source: str, data: Any, planted: Planted | None) -> Row:
    if not isinstance(data, dict):
        raise JourneyRefused(f"moment {moment!r} has a row that is not a table")
    row_id = data.get("id")
    if not _is_text(row_id):
        raise JourneyRefused(f"moment {moment!r} has a row with no id")
    where = f"row {row_id!r}"
    kind = data.get("kind")
    if kind not in KINDS:
        raise JourneyRefused(f"{where} has unknown kind {kind!r}")
    if kind not in SOURCE_KINDS[source]:
        raise JourneyRefused(
            f"{where}: a {kind!r} row cannot be read from a {source!r} moment"
        )
    _unknown(where, data, (*ROW_FIELDS, *KINDS[kind]))
    if "tolerance" not in data:
        raise JourneyRefused(f"{where} has no tolerance")
    tolerance = _tolerance(where, kind, data["tolerance"])
    feature = _require(where, data, "feature", _is_text)
    fields = {
        name: _require(where, data, name, check) for name, check in KINDS[kind].items()
    }
    if kind == "evaluate" and fields["reason"] not in REASONS:
        raise JourneyRefused(
            f"{where}: reason {fields['reason']!r} is not one of {', '.join(REASONS)}"
        )
    if kind == "plan_share" and (
        planted is None or not 0 <= fields["day"] < planted.days
    ):
        raise JourneyRefused(f"{where}: day {fields['day']} is not a day of the plan")
    if kind == "plan_share" and planted.version is None:
        raise JourneyRefused(f"{where}: [planted] names no version to count")
    if kind == "results" and fields["metric_type"] not in METRIC_TYPES:
        raise JourneyRefused(
            f"{where}: metric_type {fields['metric_type']!r} is not one of"
            f" {', '.join(METRIC_TYPES)}"
        )
    if kind == "cuped" and not 1 <= fields["lookback_days"] <= 90:
        raise JourneyRefused(f"{where}: 'lookback_days' is from 1 to 90")
    if kind == "segment" and fields["recommendation"] not in RECOMMENDATIONS:
        raise JourneyRefused(
            f"{where}: recommendation {fields['recommendation']!r} is not one of"
            f" {', '.join(RECOMMENDATIONS)}"
        )
    if kind in COMPUTED_KINDS and fields["control"] == fields["treatment"]:
        raise JourneyRefused(f"{where}: the treatment is the control")
    return Row(row_id, kind, feature, tolerance, fields)


def _moment(data: Any, planted: Planted | None) -> Moment:
    if not isinstance(data, dict):
        raise JourneyRefused("a moment is a table")
    name = _require("a moment", data, "name", _is_text)
    where = f"moment {name!r}"
    _unknown(where, data, MOMENT_FIELDS)
    source = _require(where, data, "source", _is_text)
    if source not in SOURCES:
        raise JourneyRefused(f"{where}: source {source!r} is not api or plan")
    daily = data.get("daily", False)
    if not _is_bool(daily):
        raise JourneyRefused(f"{where}: 'daily' is true or false")
    if daily and source != "api":
        raise JourneyRefused(f"{where}: only a moment read from the server is daily")
    if source == "plan" and planted is None:
        raise JourneyRefused(f"{where} reads the plan, but the key plants nothing")
    settle = data.get("settle_seconds", 0)
    if not _is_int(settle) or not 0 <= settle <= MAX_SETTLE_SECONDS:
        raise JourneyRefused(
            f"{where}: 'settle_seconds' is whole seconds from 0 to {MAX_SETTLE_SECONDS}"
        )
    if settle and source != "api":
        raise JourneyRefused(f"{where}: only a moment read from the server settles")
    rows = data.get("row", [])
    if not isinstance(rows, list) or not rows:
        raise JourneyRefused(f"{where} has no rows")
    built = tuple(_row(name, source, r, planted) for r in rows)
    if settle and not any(r.kind == "schedule" for r in built):
        raise JourneyRefused(f"{where} settles, but has no schedule row to wait for")
    return Moment(name, source, daily, built, settle)


def parse(data: Mapping[str, Any]) -> Key:
    """The key *data* (a parsed TOML document) holds, or ``JourneyRefused``."""
    _unknown("the key", data, TOP_FIELDS)
    for name in TOP_FIELDS:
        if name not in OPTIONAL_TOP and name not in data:
            raise JourneyRefused(f"the key lacks {name!r}")
    slug = data["journey"]
    if (
        not isinstance(slug, str)
        or not _SLUG.fullmatch(slug)
        or _NUMBER.fullmatch(slug)
    ):
        raise JourneyRefused(f"journey is a slug, never a number ({slug!r})")
    for name in ("app", "title"):
        _require("the key", data, name, _is_text)
    if ("flag" in data) == ("experiment" in data):
        raise JourneyRefused(
            "the key reads exactly one of 'flag' and 'experiment'"
            + (", not both" if "flag" in data else "; it names neither")
        )
    flag = _require("the key", data, "flag", _is_text) if "flag" in data else None
    experiment = _experiment(data["experiment"]) if "experiment" in data else None
    applies_to = _profiles("applies_to", data["applies_to"])
    not_applicable = data.get("not_applicable", {})
    if not isinstance(not_applicable, dict):
        raise JourneyRefused("not_applicable is a table of profile = reason")
    for profile, reason in not_applicable.items():
        if profile not in PROFILES:
            raise JourneyRefused(f"not_applicable names unknown profile {profile!r}")
        if profile in applies_to:
            raise JourneyRefused(
                f"not_applicable names {profile!r}, which it applies to"
            )
        if not isinstance(reason, str) or not reason.strip():
            raise JourneyRefused(f"not_applicable gives {profile!r} no reason")
    features = data["features"]
    if (
        not isinstance(features, list)
        or not features
        or not all(_is_text(f) for f in features)
        or len(set(features)) != len(features)
    ):
        raise JourneyRefused("features lists each feature the journey shows, once")
    planted = _planted(data["planted"]) if "planted" in data else None
    moments_data = data["moment"]
    if not isinstance(moments_data, list) or not moments_data:
        raise JourneyRefused("the key has no moments")
    moments = tuple(_moment(m, planted) for m in moments_data)
    names = [m.name for m in moments]
    for name in names:
        if names.count(name) > 1:
            raise JourneyRefused(f"moment {name!r} appears twice")
    seen: set[str] = set()
    for row in (r for m in moments for r in m.rows):
        if row.id in seen:
            raise JourneyRefused(f"row id {row.id!r} appears twice")
        seen.add(row.id)
        if flag is not None and row.kind not in FLAG_KINDS:
            raise JourneyRefused(
                f"row {row.id!r}: a {row.kind!r} row needs the key's [experiment]"
            )
        if experiment is not None and row.kind not in (*COMPUTED_KINDS, "plan_share"):
            raise JourneyRefused(f"row {row.id!r}: a {row.kind!r} row needs a 'flag'")
        if row.kind in COMPUTED_KINDS and planted is None:
            raise JourneyRefused(
                f"row {row.id!r} is computed from the history plan, but the key"
                " plants nothing"
            )
        if row.feature not in features:
            raise JourneyRefused(
                f"row {row.id!r} asserts feature {row.feature!r}, which the key"
                " does not declare"
            )
    asserted = {r.feature for m in moments for r in m.rows}
    for feature in features:
        if feature not in asserted:
            raise JourneyRefused(
                f"feature {feature!r} is declared but no row asserts it"
            )
    return Key(
        journey=slug,
        app=data["app"],
        title=data["title"],
        flag=flag,
        applies_to=applies_to,
        not_applicable=dict(not_applicable),
        features=tuple(features),
        planted=planted,
        moments=moments,
        experiment=experiment,
    )


def loads(text: str) -> Key:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise JourneyRefused(f"the key is not TOML: {exc}") from None
    return parse(data)


def load(path: str | Path) -> Key:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise JourneyRefused(f"the key cannot be read ({type(exc).__name__})") from None
    return loads(text)


# -- what the server should answer --------------------------------------------


def flag_answer(
    user_id: str,
    flag_key: str,
    global_percentage: int,
    matched_rule_percentages: Sequence[int],
) -> tuple[bool, str]:
    """``(enabled, reason)`` an ACTIVE flag gives *user_id*.

    The first matched rule decides, with its own percentage (a dashboard rule
    with none serves 100); with no rule matched the flag's global percentage
    decides. Either way the user is in when their flag bucket
    (``hashing.flag_bucket``) is below the percentage, so 0 serves nobody and
    100 everybody.
    """
    if matched_rule_percentages:
        percentage, reason = matched_rule_percentages[0], "targeting_rule"
    else:
        percentage, reason = global_percentage, "rollout"
    return hashing.flag_bucket(user_id, flag_key) < percentage, reason


def _plan_records(lines: Iterable[str]) -> list[dict[str, Any]]:
    records = []
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError:
            raise JourneyRefused(f"plan line {number} is not JSON") from None
        if not isinstance(record, dict):
            raise JourneyRefused(f"plan line {number} is not an object")
        records.append(record)
    return records


def plan_adoption(
    lines: Iterable[str],
    version: str,
    *,
    expect: Mapping[str, Any],
) -> list[tuple[int, int, int]]:
    """``(day, devices that arrived, those on *version*)`` for every day of a
    history plan, from each device's first ``assign`` line: its time gives the
    day (whole days after the start line's ``day0``), its context the version.

    *expect* is what the start line must say (``Key.plan_start``), and has no
    default: a plan of another app, scenario, seed or length is refused, and so
    is a plan with no start or no end line, an end whose assign count is not the
    plan's, or an assign outside the plan's days. ``{}`` reads any start line.
    """
    records = _plan_records(lines)
    if not records or records[0].get("kind") != "start":
        raise JourneyRefused("the plan has no start line")
    start = records[0]
    for name, wanted in expect.items():
        if start.get(name) != wanted:
            raise JourneyRefused(
                f"the plan's start line says {name} {start.get(name)!r}; the key"
                f" says {wanted!r}"
            )
    if records[-1].get("kind") != "end" or len(records) < 2:
        raise JourneyRefused("the plan has no end line: it was cut short")
    try:
        day0 = datetime.combine(
            date.fromisoformat(start["day0"]), datetime.min.time(), timezone.utc
        )
        days = start["days"]
    except (KeyError, TypeError, ValueError):
        raise JourneyRefused("the plan's start line gives no day0 or days") from None
    if not _is_int(days) or days < 1:
        raise JourneyRefused("the plan's start line gives no day0 or days")
    assigns = [r for r in records if r.get("kind") == "assign"]
    counts = records[-1].get("counts")
    if not isinstance(counts, dict) or counts.get("assign") != len(assigns):
        raise JourneyRefused("the plan's end line does not count its assign lines")
    first: dict[str, dict[str, Any]] = {}
    for record in assigns:
        first.setdefault(str(record.get("user")), record)
    shares = [[0, 0] for _ in range(days)]
    for user, record in first.items():
        try:
            at = datetime.fromisoformat(record["at"])
            on = record["context"]["app_version"] == version
        except (KeyError, TypeError, ValueError):
            raise JourneyRefused(
                f"device {user}'s first assign has no time or version"
            ) from None
        if at.tzinfo is None:
            raise JourneyRefused(f"device {user}'s first assign has no time zone")
        day = int((at - day0).total_seconds()) // DAY
        if not 0 <= day < days:
            raise JourneyRefused(
                f"device {user}'s first assign is outside the plan's days"
            )
        shares[day][0] += 1
        shares[day][1] += on
    return [(day, arrived, on) for day, (arrived, on) in enumerate(shares)]


@dataclass(frozen=True)
class PlanExperiment:
    """One experiment of a history plan, as the loader writes it: who is
    assigned to which variant and when, the events tagged with the
    experiment, and every event of each user (any tag or none, history
    included) with its time."""

    key: str
    #: variant -> user -> the time of their assignment
    assigned: Mapping[str, Mapping[str, datetime]]
    #: user -> (event name, value) of each event tagged with the experiment
    tagged: Mapping[str, tuple[tuple[str, float | None], ...]]
    #: user -> (event name, time) of each of their events
    events: Mapping[str, tuple[tuple[str, datetime], ...]]

    def variants(self, control: str) -> list[str]:
        """The variants with an assignment, *control* first; refused when
        the plan assigns nobody to *control*."""
        self._users(control)
        return [control, *sorted(v for v in self.assigned if v != control)]

    def _users(self, variant: str) -> list[str]:
        if variant not in self.assigned:
            raise JourneyRefused(
                f"the plan assigns nobody to variant {variant!r} of {self.key}"
            )
        return sorted(self.assigned[variant])

    def members(self, event: str) -> set[str]:
        """The users of the plan with an *event* event, tagged or not and
        assigned or not: an ID list made from the plan's signers."""
        return {
            user
            for user, events in self.events.items()
            if any(name == event for name, _ in events)
        }

    def per_user(self, variant: str, event: str, metric_type: str) -> list[float]:
        """Each assigned user's value: for a ``conversion`` metric 1 if they
        have an *event* tagged with the experiment, else 0; for ``count`` the
        number of those events; for ``revenue`` the total of their values."""
        values = []
        for user in self._users(variant):
            mine = [value for name, value in self.tagged.get(user, ()) if name == event]
            if metric_type == "conversion":
                values.append(1.0 if mine else 0.0)
            elif metric_type == "count":
                values.append(float(len(mine)))
            else:
                values.append(math.fsum(v for v in mine if v is not None))
        return values

    def cuped_rows(
        self, event: str, covariate_event: str, lookback_days: int
    ) -> list[tuple[str, int, int]]:
        """``(variant, x, y)`` for every assigned user of every variant: ``y``
        1 if they have an *event* tagged with the experiment, ``x`` 1 if any
        *covariate_event* of theirs, tagged or not, happened in
        ``[assigned - lookback_days, assigned)``."""
        window = timedelta(days=lookback_days)
        rows = []
        for variant in sorted(self.assigned):
            for user, assigned in sorted(self.assigned[variant].items()):
                y = any(name == event for name, _ in self.tagged.get(user, ()))
                x = any(
                    name == covariate_event and assigned - window <= at < assigned
                    for name, at in self.events.get(user, ())
                )
                rows.append((variant, int(x), int(y)))
        return rows


def _plan_time(record: Mapping[str, Any], number: int) -> datetime:
    try:
        at = datetime.fromisoformat(record["at"])
    except (KeyError, TypeError, ValueError):
        raise JourneyRefused(f"plan line {number} has no time") from None
    if at.tzinfo is None:
        raise JourneyRefused(f"plan line {number} has a time with no zone")
    return at


def plan_experiment(
    lines: Iterable[str], experiment_key: str, *, expect: Mapping[str, Any]
) -> PlanExperiment:
    """The users and events of *experiment_key* in a history plan.

    *expect* is what the start line must say (``Key.plan_start``). Refused,
    as the loader refuses them: a plan with no start or no end line, an end
    whose counts are not the lines', a user assigned twice to the experiment,
    an event tagged with it for a user it has not assigned or before their
    assignment; and a plan that assigns nobody to it.
    """
    records = _plan_records(lines)
    if not records or records[0].get("kind") != "start":
        raise JourneyRefused("the plan has no start line")
    for name, wanted in expect.items():
        if records[0].get(name) != wanted:
            raise JourneyRefused(
                f"the plan's start line says {name} {records[0].get(name)!r}; the"
                f" key says {wanted!r}"
            )
    if records[-1].get("kind") != "end" or len(records) < 2:
        raise JourneyRefused("the plan has no end line: it was cut short")
    counts = records[-1].get("counts")
    for kind in ("assign", "event", "history_only"):
        found = sum(1 for r in records if r.get("kind") == kind)
        if not isinstance(counts, dict) or counts.get(kind, 0) != found:
            raise JourneyRefused(f"the plan's end line does not count its {kind} lines")
    assigned: dict[str, dict[str, datetime]] = {}
    when: dict[str, datetime] = {}
    tagged: dict[str, list[tuple[str, float | None]]] = {}
    events: dict[str, list[tuple[str, datetime]]] = {}
    for number, record in enumerate(records, 1):
        kind = record.get("kind")
        if kind == "assign" and record.get("exp") == experiment_key:
            user, variant = record.get("user"), record.get("variant")
            if not _is_text(user) or not _is_text(variant):
                raise JourneyRefused(f"plan line {number} has no user or variant")
            if user in when:
                raise JourneyRefused(
                    f"plan line {number} assigns {user} to {experiment_key} twice"
                )
            when[user] = _plan_time(record, number)
            assigned.setdefault(variant, {})[user] = when[user]
    for number, record in enumerate(records, 1):
        if record.get("kind") != "event":
            continue
        user, name = record.get("user"), record.get("name")
        if not _is_text(user) or not _is_text(name):
            raise JourneyRefused(f"plan line {number} has no user or event name")
        at = _plan_time(record, number)
        events.setdefault(user, []).append((name, at))
        if record.get("exp") == experiment_key:
            if user not in when or at < when[user]:
                raise JourneyRefused(
                    f"plan line {number} tags an event with {experiment_key} before"
                    f" {user} is assigned to it"
                )
            value = record.get("value")
            value = float(value) if _is_number(value) else None
            tagged.setdefault(user, []).append((name, value))
    if not assigned:
        raise JourneyRefused(f"the plan assigns nobody to {experiment_key}")
    return PlanExperiment(
        key=experiment_key,
        assigned=assigned,
        tagged={u: tuple(v) for u, v in tagged.items()},
        events={u: tuple(v) for u, v in events.items()},
    )


def expected_results(
    plan: PlanExperiment, row: Row, experiment: Experiment
) -> dict[str, Any]:
    """What ``GET /results/{id}`` must answer for a ``results`` row."""
    f = row.fields
    level, method = experiment.confidence_level, experiment.correction_method
    values = {
        v: plan.per_user(v, f["event"], f["metric_type"])
        for v in plan.variants(f["control"])
    }
    control, treatment = values[f["control"]], values.get(f["treatment"])
    if treatment is None:
        plan.per_user(f["treatment"], f["event"], f["metric_type"])  # refuses
    found: dict[str, Any] = {
        "confidence_level": level,
        "correction_method": method,
        "control_users": len(control),
        "treatment_users": len(treatment),
    }
    if f["metric_type"] == "conversion":
        (mine,) = [
            c
            for c in reference.compare(values, "proportion", method, level)
            if c.variant == f["treatment"]
        ]
        converted_c, converted_t = (
            round(math.fsum(control)),
            round(math.fsum(treatment)),
        )
        found.update(
            control_conversions=converted_c,
            treatment_conversions=converted_t,
            absolute_difference=mine.absolute_difference,
            absolute_difference_ci=list(
                reference.newcombe_interval(
                    len(control), converted_c, len(treatment), converted_t, level
                )
            ),
            p_value=mine.p_value,
            adjusted_p_value=mine.adjusted_p_value,
            is_significant=mine.is_significant,
        )
    else:
        welch = reference.welch(control, treatment, level)
        interval = welch.absolute_difference_ci
        found.update(
            absolute_difference=welch.absolute_difference,
            absolute_difference_ci=None if interval is None else list(interval),
        )
    return found


def expected_cuped(
    plan: PlanExperiment, row: Row, experiment: Experiment
) -> dict[str, Any]:
    """What ``GET /results/{id}/cuped`` must answer for a ``cuped`` row."""
    f = row.fields
    level, method = experiment.confidence_level, experiment.correction_method
    rows = plan.cuped_rows(f["event"], f["covariate_event"], f["lookback_days"])
    variants = plan.variants(f["control"])
    if f["treatment"] not in variants:
        plan.per_user(f["treatment"], f["event"], "conversion")  # refuses
    treatments = [v for v in variants if v != f["control"]]
    answers: dict[str, cuped.Comparison | cuped.CupedRefused] = {}
    for variant in treatments:
        try:
            answers[variant] = cuped.compare(rows, f["control"], variant, level)
        except cuped.CupedRefused as refused:
            answers[variant] = refused
    p_values = [
        a.adjusted_p_value if isinstance(a, cuped.Comparison) else None
        for a in answers.values()
    ]
    corrected = dict(zip(answers, reference.adjust(p_values, method)))
    mine = answers[f["treatment"]]
    found: dict[str, Any] = {
        "confidence_level": level,
        "correction_method": method,
        "covariate_lookback_days": f["lookback_days"],
        "covariate_event_name": f["covariate_event"],
        "control_sample_size": len(plan.assigned[f["control"]]),
        "treatment_sample_size": len(plan.assigned[f["treatment"]]),
    }
    if isinstance(mine, cuped.CupedRefused):
        found.update(dict.fromkeys(CUPED_NUMBERS))
        found.update(is_significant=False, unavailable_reason=mine.reason)
        return found
    q = corrected[f["treatment"]]
    decisive = q if q is not None else mine.adjusted_p_value
    found.update({name: getattr(mine, name, None) for name in CUPED_NUMBERS})
    found.update(
        corrected_p_value=q,
        is_significant=decisive < 1 - level,
        unavailable_reason=None,
    )
    return found


def _two_arms(plan: PlanExperiment, row: Row) -> tuple[list[str], list[str]]:
    """The users of the row's control and treatment; refused when the plan
    assigns nobody to either, or assigns a third variant (the check would
    count it)."""
    f = row.fields
    others = [v for v in plan.variants(f["control"]) if v != f["treatment"]][1:]
    treatment = plan._users(f["treatment"])
    if others:
        raise JourneyRefused(
            f"row {row.id!r} checks the split of {f['control']!r} and"
            f" {f['treatment']!r}, but the plan also assigns"
            f" {', '.join(repr(v) for v in others)}"
        )
    return plan._users(f["control"]), treatment


def _split(control: int, treatment: int, allocation: Sequence[float]) -> dict[str, Any]:
    """A sample ratio check of *control* and *treatment* users against
    *allocation*: Pearson's chi-square (``reference.srm_p``), warning below
    ``SRM_THRESHOLD``."""
    p_value = reference.srm_p([control, treatment], allocation)
    return {
        "control_observed": control,
        "treatment_observed": treatment,
        "p_value": p_value,
        "warning": None if p_value is None else p_value < SRM_THRESHOLD,
    }


def expected_srm(
    plan: PlanExperiment, row: Row, experiment: Experiment
) -> dict[str, Any]:
    """What ``GET /results/{id}``'s ``srm`` must answer for an ``srm`` row:
    the plan's assignments per arm against the row's allocation."""
    control, treatment = _two_arms(plan, row)
    return _split(len(control), len(treatment), row.fields["allocation"])


def expected_segment(
    plan: PlanExperiment, row: Row, experiment: Experiment
) -> dict[str, Any]:
    """What ``GET /results/{id}/segments/{segment_id}`` must answer for a
    ``segment`` row. The list holds the plan's users with a
    ``members_event`` event; its check counts the members assigned to each
    arm, never the members who are not and never the assigned users who are
    not members. Refused when the list would be empty or none of it is
    assigned: the check is then not defined."""
    f = row.fields
    control, treatment = _two_arms(plan, row)
    members = plan.members(f["members_event"])
    if not members:
        raise JourneyRefused(
            f"row {row.id!r}: no user of the plan has a {f['members_event']!r}"
            " event, so the list would be empty"
        )
    inside = _split(
        len(members.intersection(control)),
        len(members.intersection(treatment)),
        f["allocation"],
    )
    if inside["p_value"] is None:
        raise JourneyRefused(
            f"row {row.id!r}: no member of the list is assigned to"
            f" {f['control']!r} or {f['treatment']!r}"
        )
    whole = _split(len(control), len(treatment), f["allocation"])
    return {
        "member_count": len(members),
        "experiment_users": len(control) + len(treatment),
        "experiment_srm_warning": whole["warning"],
        "is_exploratory": True,
        **inside,
        "recommendation": f["recommendation"],
    }


#: How each computed kind's expected answer is computed.
EXPECTED = {
    "results": expected_results,
    "cuped": expected_cuped,
    "srm": expected_srm,
    "segment": expected_segment,
}


def expected(key: Key, moment: Moment, lines: Iterable[str]) -> dict[str, Any]:
    """Row id -> what the server must answer, for each computed row
    (``COMPUTED_KINDS``) of *moment*, computed from the history plan
    *lines*."""
    rows = [r for r in moment.rows if r.kind in COMPUTED_KINDS]
    if not rows:
        return {}
    if key.experiment is None:
        raise JourneyRefused("the key reads no experiment")
    plan = plan_experiment(lines, key.experiment.key, expect=key.plan_start())
    return {row.id: EXPECTED[row.kind](plan, row, key.experiment) for row in rows}


# -- what the server answered -------------------------------------------------


@dataclass(frozen=True)
class Unread:
    """A row whose answer could not be read; ``reason`` names the route and
    the status, never a credential."""

    reason: str


def normalise_rules(stored: Any) -> Any:
    """A flag's stored targeting rules as groups of ``[attribute, operator,
    value]``; ``[]`` for none. Rules of another shape (groups not joined by OR,
    conditions not by AND, a rule's own percentage below 100, the legacy list)
    come back as a sentence, which no key's rules equal."""
    if stored is None or stored == {}:
        return []
    if not isinstance(stored, dict):
        return "rules in another shape than groups of conditions"
    groups = stored.get("groups") or []
    if not isinstance(groups, list):
        return "rules in another shape than groups of conditions"
    if len(groups) > 1 and str(stored.get("logical_operator", "")).upper() != "OR":
        return f"groups joined by {stored.get('logical_operator')!r}, not OR"
    own = stored.get("rollout_percentage")
    if own not in (None, "", 100):
        return f"rules with their own percentage {own!r}"
    result = []
    for group in groups:
        conditions = group.get("conditions") if isinstance(group, dict) else None
        if not isinstance(conditions, list):
            return "rules in another shape than groups of conditions"
        if (
            len(conditions) > 1
            and str(group.get("logical_operator", "")).upper() != "AND"
        ):
            return f"conditions joined by {group.get('logical_operator')!r}, not AND"
        result.append(
            [
                [c.get("attribute"), c.get("operator"), c.get("value")]
                if isinstance(c, dict)
                else c
                for c in conditions
            ]
        )
    return result


def observe_flag(body: Any) -> Mapping[str, Any] | Unread:
    if not isinstance(body, dict):
        return Unread("the flag answered no object")
    return {
        "status": body.get("status"),
        "rollout_percentage": body.get("rollout_percentage"),
        "rules": normalise_rules(body.get("targeting_rules")),
    }


def observe_schedule(items: Any) -> Mapping[str, Any] | Unread:
    """The flag's one rollout schedule; ``id`` is kept for the audit row."""
    if not isinstance(items, list):
        return Unread("the rollout schedules answered no items")
    if len(items) != 1 or not isinstance(items[0], dict):
        return Unread(f"the flag has {len(items)} rollout schedules; the key reads one")
    schedule = items[0]
    stages = sorted(
        (s for s in schedule.get("stages") or [] if isinstance(s, dict)),
        key=lambda s: s.get("stage_order") if _is_int(s.get("stage_order")) else -1,
    )
    return {
        "id": schedule.get("id"),
        "status": schedule.get("status"),
        "stages": [s.get("target_percentage") for s in stages],
        "in_progress": [
            s.get("stage_order") for s in stages if s.get("status") == "in_progress"
        ],
    }


def observe_safety(body: Any) -> Mapping[str, Any] | Unread:
    if not isinstance(body, dict):
        return Unread("the safety config answered no object")
    metrics = body.get("metrics") if isinstance(body.get("metrics"), dict) else {}
    error_rate = metrics.get("error_rate") if isinstance(metrics, dict) else None
    error_rate = error_rate if isinstance(error_rate, dict) else {}
    return {
        "enabled": body.get("enabled"),
        "rollback_percentage": body.get("rollback_percentage"),
        "error_rate_warning": error_rate.get("warning_threshold"),
        "error_rate_critical": error_rate.get("critical_threshold"),
        "error_rate_comparison": error_rate.get("comparison_type"),
        "stored": body.get("id") not in (None, NIL_ID),
    }


def _moment_of(entry: Mapping[str, Any]) -> datetime:
    try:
        moment = datetime.fromisoformat(str(entry.get("timestamp")))
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def observe_audit(entries: Any, schedule_id: Any) -> Mapping[str, Any] | Unread:
    """The newest ``safety_rollback`` entry; ``paused_schedule`` is true when
    it paused exactly *schedule_id*, false when it paused none, and the list
    it paused otherwise."""
    if not isinstance(entries, list):
        return Unread("the audit history answered no list")
    rollbacks = [
        e
        for e in entries
        if isinstance(e, dict) and e.get("action_type") == "safety_rollback"
    ]
    if not rollbacks:
        return Unread("the flag's audit history has no safety_rollback entry")
    newest = max(rollbacks, key=_moment_of)
    try:
        after = json.loads(newest.get("new_value") or "")
    except ValueError:
        return Unread("the newest safety_rollback entry's new_value is not JSON")
    if not isinstance(after, dict):
        return Unread("the newest safety_rollback entry's new_value is not an object")
    paused = after.get("paused_schedules")
    if paused == [schedule_id] and schedule_id is not None:
        paused_schedule: Any = True
    elif paused == []:
        paused_schedule = False
    else:
        paused_schedule = paused
    return {
        "previous_percentage": after.get("previous_percentage"),
        "new_percentage": after.get("new_percentage"),
        "deactivated": after.get("deactivated"),
        "paused_schedule": paused_schedule,
    }


def observe_evaluate(body: Any) -> Mapping[str, Any] | Unread:
    if not isinstance(body, dict):
        return Unread("the evaluation answered no object")
    return {"enabled": body.get("enabled"), "reason": body.get("reason")}


def _named(items: Any, **wanted: str) -> list[dict[str, Any]]:
    return [
        item
        for item in (items if isinstance(items, list) else [])
        if isinstance(item, dict) and all(item.get(k) == v for k, v in wanted.items())
    ]


def observe_results(body: Any, row: Row) -> Mapping[str, Any] | Unread:
    """A ``results`` row's fields from ``GET /results/{id}``: the metric named
    by the row, its control and treatment found by name, once each."""
    if not isinstance(body, dict):
        return Unread("the results answered no object")
    metric = row.fields["metric"]
    metrics = _named(body.get("metrics"), metric_name=metric)
    if len(metrics) != 1:
        return Unread(f"the results list {len(metrics)} metrics named {metric!r}")
    arms = {}
    for arm in ("control", "treatment"):
        name = row.fields[arm]
        found = _named(metrics[0].get("variants"), variant_name=name)
        if len(found) != 1:
            return Unread(
                f"metric {metric!r} lists {len(found)} variants named {name!r}"
            )
        arms[arm] = found[0]
    treatment = arms["treatment"]
    interval = treatment.get("absolute_difference_ci")
    return {
        "confidence_level": body.get("confidence_level"),
        "correction_method": body.get("correction_method"),
        "control_users": arms["control"].get("sample_size"),
        "treatment_users": treatment.get("sample_size"),
        "control_conversions": arms["control"].get("conversions"),
        "treatment_conversions": treatment.get("conversions"),
        "absolute_difference": treatment.get("absolute_difference"),
        "absolute_difference_ci": list(interval)
        if isinstance(interval, (list, tuple))
        else interval,
        "p_value": treatment.get("p_value"),
        "adjusted_p_value": treatment.get("adjusted_p_value"),
        "is_significant": treatment.get("is_significant"),
    }


def observe_cuped(body: Any, row: Row) -> Mapping[str, Any] | Unread:
    """A ``cuped`` row's fields from ``GET /results/{id}/cuped``: the one
    comparison of the row's metric and treatment."""
    if not isinstance(body, dict):
        return Unread("the CUPED results answered no object")
    metric, treatment = row.fields["metric"], row.fields["treatment"]
    found = _named(body.get("metrics"), metric_name=metric, variant_name=treatment)
    if len(found) != 1:
        return Unread(
            f"the CUPED results list {len(found)} comparisons of {metric!r} for"
            f" {treatment!r}"
        )
    (entry,) = found
    return {
        "confidence_level": body.get("confidence_level"),
        "correction_method": body.get("correction_method"),
        "covariate_lookback_days": body.get("covariate_lookback_days"),
        **{
            name: entry.get(name)
            for name in JUDGED["cuped"]
            if name not in ("confidence_level", "correction_method")
            and name != "covariate_lookback_days"
        },
    }


def _observed_split(body: Mapping[str, Any], row: Row) -> Mapping[str, Any] | Unread:
    """The ``srm`` block of a results answer, for the row's two arms: its
    ``observed`` counts are keyed by variant id, so each arm's id is read
    from the answer's metrics, where each variant has its name and id. A
    null block reads as nulls, which no expected check equals."""
    ids: dict[str, set[str]] = {}
    for metric in _named(body.get("metrics")):
        for variant in _named(metric.get("variants")):
            name = variant.get("variant_name")
            if _is_text(name):
                ids.setdefault(name, set()).add(str(variant.get("variant_id")))
    found = {}
    for arm in ("control", "treatment"):
        name = row.fields[arm]
        known = ids.get(name, set())
        if len(known) != 1:
            return Unread(f"the results give {len(known)} ids for variant {name!r}")
        (found[arm],) = known
    srm = body.get("srm") if isinstance(body.get("srm"), dict) else {}
    observed = srm.get("observed") if isinstance(srm.get("observed"), dict) else {}
    return {
        "control_observed": observed.get(found["control"]),
        "treatment_observed": observed.get(found["treatment"]),
        "p_value": srm.get("p_value"),
        "warning": srm.get("warning"),
    }


def observe_srm(body: Any, row: Row) -> Mapping[str, Any] | Unread:
    """An ``srm`` row's fields from ``GET /results/{id}``: its sample ratio
    check."""
    if not isinstance(body, dict):
        return Unread("the results answered no object")
    return _observed_split(body, row)


def observe_segment(body: Any, row: Row) -> Mapping[str, Any] | Unread:
    """A ``segment`` row's fields from ``GET /results/{id}/segments/{id}``:
    the list's counts, the whole experiment's warning, the members' sample
    ratio check and the summary's recommendation."""
    if not isinstance(body, dict):
        return Unread("the segment's results answered no object")
    segment = body.get("segment") if isinstance(body.get("segment"), dict) else {}
    if segment.get("name") != row.fields["segment"]:
        return Unread(
            f"the segment's results are for {segment.get('name')!r}, not"
            f" {row.fields['segment']!r}"
        )
    split = _observed_split(body, row)
    if isinstance(split, Unread):
        return split
    summary = body.get("summary") if isinstance(body.get("summary"), dict) else {}
    return {
        "member_count": segment.get("member_count"),
        "experiment_users": segment.get("experiment_users"),
        "experiment_srm_warning": segment.get("experiment_srm_warning"),
        "is_exploratory": body.get("is_exploratory"),
        **split,
        "recommendation": summary.get("recommendation"),
    }


def observe_plan(
    moment: Moment, shares: Sequence[tuple[int, int, int]]
) -> dict[str, Mapping[str, Any]]:
    """Each ``plan_share`` row's day, as ``plan_adoption`` read it."""
    by_day = {day: (arrived, on) for day, arrived, on in shares}
    observations: dict[str, Mapping[str, Any]] = {}
    for row in moment.rows:
        arrived, on = by_day.get(row.fields["day"], (None, None))
        observations[row.id] = {"arrived": arrived, "on_version": on}
    return observations


# -- judging ------------------------------------------------------------------


def same(expected: Any, observed: Any) -> bool:
    """Exact equality that never takes ``true`` for ``1``."""
    if isinstance(expected, bool) or isinstance(observed, bool):
        return (
            isinstance(expected, bool)
            and isinstance(observed, bool)
            and (expected is observed)
        )
    if isinstance(expected, list) or isinstance(observed, list):
        return (
            isinstance(expected, list)
            and isinstance(observed, list)
            and len(expected) == len(observed)
            and all(same(e, o) for e, o in zip(expected, observed))
        )
    if _is_number(expected) and _is_number(observed):
        return expected == observed
    return type(expected) is type(observed) and expected == observed


def _show(value: Any) -> str:
    try:
        return json.dumps(value, sort_keys=True)
    except (TypeError, ValueError):
        return repr(value)


@dataclass(frozen=True)
class Verdict:
    row_id: str
    problems: tuple[str, ...]

    @property
    def passed(self) -> bool:
        return not self.problems


def near(expected: Any, observed: Any, tolerance: str | float) -> bool:
    """``same``, except that with a numeric *tolerance* an expected float
    passes when the answer is within ``tolerance * max(1, |expected|)`` of
    it (each end of an interval alike). Counts, booleans, names and nulls
    stay exact.

    Below 1 the tolerance is absolute, so it cannot tell apart values
    smaller than itself: at 1e-6 an expected p-value of 4e-7 accepts 0. A
    key whose numbers are that small gives a smaller tolerance, or
    ``exact``."""
    if isinstance(tolerance, str):
        return same(expected, observed)
    if isinstance(expected, list) or isinstance(observed, list):
        return (
            isinstance(expected, list)
            and isinstance(observed, list)
            and len(expected) == len(observed)
            and all(near(e, o, tolerance) for e, o in zip(expected, observed))
        )
    if (
        isinstance(expected, float)
        and _is_number(expected)
        and _is_number(observed)
        and not isinstance(observed, bool)
    ):
        return abs(observed - expected) <= tolerance * max(1.0, abs(expected))
    return same(expected, observed)


def judged_fields(row: Row) -> tuple[str, ...]:
    """The fields of *row* judged against the server's answer."""
    if row.kind == "results" and row.fields["metric_type"] != "conversion":
        return RESULTS_MEAN_JUDGED
    return JUDGED[row.kind]


def judge_row(
    row: Row,
    observation: Mapping[str, Any] | Unread,
    expected: Mapping[str, Any] | None = None,
) -> Verdict:
    """*row* against what the server answered. A computed row
    (``COMPUTED_KINDS``) is judged against *expected* (``expected``'s answer
    for it), every other row against its own fields."""
    if isinstance(observation, Unread):
        return Verdict(row.id, (observation.reason,))
    if row.kind in COMPUTED_KINDS:
        if expected is None:
            return Verdict(
                row.id, ("no expected value: the history plan was not read",)
            )
        want: Mapping[str, Any] = expected
    else:
        want = row.fields
    within = "" if isinstance(row.tolerance, str) else f" (within {row.tolerance:g})"
    problems = tuple(
        f"{name} expected {_show(want.get(name))}, got"
        f" {_show(observation.get(name))}{within}"
        for name in judged_fields(row)
        if not near(want.get(name), observation.get(name), row.tolerance)
    )
    literal = row.fields.get("recommendation")
    warned = want.get("warning") is True or want.get("experiment_srm_warning") is True
    if row.kind == "segment" and warned and literal != SRM_RECOMMENDATION:
        # Whatever the server says: under a warning the product's rule
        # makes it INCONCLUSIVE, so a key saying otherwise is wrong.
        problems += (
            f"recommendation {literal!r} under a sample ratio warning: the key"
            f" must say {SRM_RECOMMENDATION}",
        )
    return Verdict(row.id, problems)


def spans_two_dates(tail: tuple[datetime, datetime]) -> bool:
    started, ended = (moment.astimezone(timezone.utc).date() for moment in tail)
    return started != ended


@dataclass
class Report:
    lines: list[str] = field(default_factory=list)
    verdicts: list[Verdict] = field(default_factory=list)
    not_applicable: bool = False
    exit_code: int = 1

    @property
    def passed(self) -> int:
        return sum(v.passed for v in self.verdicts)


def judge(
    key: Key,
    moment: Moment,
    observations: Mapping[str, Mapping[str, Any] | Unread],
    *,
    profile: str,
    tail: tuple[datetime, datetime] | None = None,
    expected_values: Mapping[str, Mapping[str, Any]] | None = None,
) -> Report:
    """Every row of *moment* against *observations* (row id -> what the server
    answered), as lines to print and an exit code: 0 when every row passed or
    the journey is not applicable on *profile* for a stated reason, else 1.
    *expected_values* holds ``expected``'s answer for each computed row."""
    report = Report(lines=[f"{key.journey}: moment {moment.name} on {profile}"])
    if profile not in key.applies_to:
        reason = key.not_applicable.get(profile)
        if reason:
            report.not_applicable = True
            report.exit_code = 0
            report.lines += [
                f"NOT APPLICABLE on {profile}: {reason}",
                "0 of 0 assertions; not applicable, counted apart",
            ]
        else:
            report.lines += [
                f"FAIL: the journey does not apply to {profile} and gives no reason"
            ]
        return report
    split = False
    if moment.daily:
        if tail is None:
            raise JourneyRefused(
                f"moment {moment.name!r} is daily: it needs the live tail's start and end"
            )
        split = spans_two_dates(tail)
    for row in moment.rows:
        if split:
            verdict = Verdict(row.id, (DAILY_SPLIT,))
        else:
            verdict = judge_row(
                row,
                observations.get(row.id, Unread("not read")),
                (expected_values or {}).get(row.id),
            )
        report.verdicts.append(verdict)
        if verdict.passed:
            report.lines.append(f"PASS {row.id}")
        else:
            report.lines.append(f"FAIL {row.id}: {'; '.join(verdict.problems)}")
    total = len(report.verdicts)
    if total == 0:
        report.lines.append("FAIL: no assertion was judged")
        return report
    report.lines.append(f"{report.passed} of {total} assertions passed")
    report.exit_code = 0 if report.passed == total else 1
    report.lines.append("PASS" if report.exit_code == 0 else "FAIL")
    return report
