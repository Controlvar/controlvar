"""Journey answer keys (#2381): what a journey asserts at each of its moments,
and the judging of what a server answered against it.

A key is a TOML file (``tests/ground_truth/journeys/<slug>.toml``). Its top
level names the ``journey`` (a slug, never a number), the ``app``, a
``title``, the ``flag`` it reads, the profiles it ``applies_to`` (``core``,
``full``), an optional ``not_applicable`` table (profile -> the reason the
journey does not run there) and the ``features`` it shows. An optional
``[planted]`` table copies the scenario a history plan was generated from
(``scenario``, ``seed``, ``days``, ``version``, ``previous``, ``release``,
``knots``). Then one ``[[moment]]`` per point the journey is read at:
``name``, ``source`` (``api``: read from a running server; ``plan``: read from
the history plan), an optional ``daily``, an optional ``settle_seconds`` (at
most 600: how long the checker re-reads the moment's schedule row while a
background scheduler may still be moving it, before it reads the rest), and
its rows (``[[moment.row]]``).

Every row has an ``id``, a ``kind``, the ``feature`` it asserts, a
``tolerance`` (``"exact"``, the only one) and its kind's fields:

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
  and those of them ``on_version`` (the planted version).

``load`` refuses a key that could pass while asserting nothing: an unknown
field at any level, no moments or a moment with no rows, a declared feature no
row asserts or a row asserting an undeclared one, a row with no tolerance,
duplicate ids, an unknown kind, a reason outside the three. ``judge`` prints
PASS or FAIL per row with the field that differs and "N of N assertions"; a
moment with nothing judged fails, and so does a profile the journey does not
apply to, unless ``not_applicable`` gives the reason (then it is counted apart,
and passes). A ``daily`` moment needs the live tail's start and end: a tail
that spans two UTC dates fails every row of it rather than judge it.

``flag_answer`` is who a flag serves, from the flag hash (``hashing``);
``plan_adoption`` reads a history plan's adoption per day. Standard library
only, like the rest of the library.
"""

from __future__ import annotations

import json
import math
import re
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from ground_truth import hashing

PROFILES = ("core", "full")
SOURCES = ("api", "plan")
TOLERANCES = ("exact",)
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
}
#: The kinds a moment of each source may hold.
SOURCE_KINDS = {
    "api": ("flag", "schedule", "safety_config", "audit", "evaluate"),
    "plan": ("plan_share",),
}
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
    "version": _is_text,
    "previous": _is_text,
    "release": _is_int,
    "knots": None,
}
TOP_FIELDS = (
    "journey",
    "app",
    "title",
    "flag",
    "applies_to",
    "not_applicable",
    "features",
    "planted",
    "moment",
)
OPTIONAL_TOP = ("not_applicable", "planted")


# -- the key ------------------------------------------------------------------


@dataclass(frozen=True)
class Row:
    id: str
    kind: str
    feature: str
    tolerance: str
    fields: Mapping[str, Any]


@dataclass(frozen=True)
class Moment:
    name: str
    source: str
    daily: bool
    rows: tuple[Row, ...]
    settle_seconds: int = 0


@dataclass(frozen=True)
class Planted:
    scenario: str
    seed: int
    days: int
    version: str
    previous: str
    release: int
    knots: tuple[tuple[float, float], ...]


@dataclass(frozen=True)
class Key:
    journey: str
    app: str
    title: str
    flag: str
    applies_to: tuple[str, ...]
    not_applicable: Mapping[str, str]
    features: tuple[str, ...]
    planted: Planted | None
    moments: tuple[Moment, ...]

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
    _unknown("[planted]", data, PLANTED_FIELDS)
    values = {
        name: _require("[planted]", data, name, check)
        for name, check in PLANTED_FIELDS.items()
    }
    knots = values["knots"]
    if not isinstance(knots, list) or not all(
        isinstance(k, list) and len(k) == 2 and all(_is_number(v) for v in k)
        for k in knots
    ):
        raise JourneyRefused("[planted]: 'knots' are [day, share] pairs")
    if values["days"] < 1 or values["release"] < 0:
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
    if data["tolerance"] not in TOLERANCES:
        raise JourneyRefused(
            f"{where}: tolerance {data['tolerance']!r} is not one of"
            f" {', '.join(TOLERANCES)}"
        )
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
    return Row(row_id, kind, feature, data["tolerance"], fields)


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
    for name in ("app", "title", "flag"):
        _require("the key", data, name, _is_text)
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
        flag=data["flag"],
        applies_to=applies_to,
        not_applicable=dict(not_applicable),
        features=tuple(features),
        planted=planted,
        moments=moments,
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


def judge_row(row: Row, observation: Mapping[str, Any] | Unread) -> Verdict:
    if isinstance(observation, Unread):
        return Verdict(row.id, (observation.reason,))
    problems = tuple(
        f"{name} expected {_show(row.fields[name])}, got {_show(observation.get(name))}"
        for name in JUDGED[row.kind]
        if not same(row.fields[name], observation.get(name))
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
) -> Report:
    """Every row of *moment* against *observations* (row id -> what the server
    answered), as lines to print and an exit code: 0 when every row passed or
    the journey is not applicable on *profile* for a stated reason, else 1."""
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
            verdict = judge_row(row, observations.get(row.id, Unread("not read")))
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
