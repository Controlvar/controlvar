"""
The verdict for an experiment that has decision criteria (#2598).

An experiment's ``decision_criteria`` say how it is to be judged: a target
effect (``target_effect``: none, or a ``relative`` or ``absolute`` size in the
lead metric's improvement direction) and a minimum runtime in calendar days
(``min_runtime_days``). Without them the results answer as they always did and
nothing here runs. With them, :func:`decide` gives the verdict that the
results write into ``summary.recommendation`` and
``summary.recommendation_reason`` (so ``/results``, its alias, the data export
and the MCP server answer one verdict), and the reasons behind it, which the
results carry as ``summary.decision``. ``has_winner`` and
``winning_variant_id`` are not changed.

:func:`decide` is pure: it reads what the results computation already has and
the moment it is computed at, never the database or the clock. Its rules, in
order; the first that holds decides:

1. the sample-ratio check fails: ``INCONCLUSIVE``;
2. a guardrail is breached: ``KEEP_CONTROL`` ("Keep control (roll back): ...");
3. the runtime is below the minimum: pending, with the days missing and
   ``ready_at``;
4. every treatment is below the target: ``KEEP_CONTROL``. With a target, a
   treatment is below it when the improvement-side end of its interval is
   below the target; with none, when it is significantly worse than the
   control. A set with no treatment in it is never "every";
5. the sample-ratio check was not made while users are assigned (``srm`` is
   None: the check raised, or fewer than two variants have a traffic
   allocation above 0, a null allocation counting as 0): pending. Keeping
   the control needs no sample-ratio check, so rules 2 and 4 come first;
   shipping does;
6. not every variant has reached the lead metric's minimum sample size:
   pending;
7. a guardrail is not measured: pending;
8. a treatment reaches the target: ``SHIP_VARIANT``. Significant (at the
   adjusted p-value) and improving, with its point estimate at or above the
   target when there is one; with several, the results' winner if it is one
   of them, else the one with the largest point estimate;
9. otherwise pending.

"Pending" is ``CONTINUE_TESTING`` while the experiment is a draft, active or
paused. Once it is completed or archived it is the results' rule for an ended
experiment, written out again in :func:`ended_verdict`: ``INCONCLUSIVE`` with
no assignment stored, or with a metric and either a winner or users assigned
to the lead metric's variants, else ``CONTINUE_TESTING``.

Runtime: the elapsed days are ``max(0, (min(now, end_date) - start_date).days)``,
whole calendar days with pauses included, a naive time read as UTC. The
runtime is not met while no user is assigned, and, when the minimum is above
0, for an ended experiment without an ``end_date`` at or before ``now``.

So with criteria of no target and 0 days, no guardrail and no sequential
testing, the verdict is the results' verdict without criteria for every
input but one kind; only the sentences differ (``test_decision.py`` holds
it, against the unchanged code that answers without criteria). The
exception is rule 5: without criteria a sample-ratio check that was not made
changes nothing, so the results can ship with users assigned and no check;
with criteria that is pending.

Sequential testing (the experiment has it on): the effect of the first
treatment is read from the always-valid confidence sequence of the lead
metric's difference, control against the first treatment (the results'
``sequential_testing``), a relative target times the control's observed
mean. Below the target: its improvement-side end is below the target (with
no target, the sequence excludes 0 on the worse side). Reaching it: the
sequence excludes 0 on the improvement side and, with a target, the observed
difference reaches it. Every other treatment is not assessed ("Sequential
testing compares the control with the first treatment only."), so an A/B/n
experiment never reaches rule 4, and once ended, if still pending, it is
``INCONCLUSIVE``. With no sequence (it could not be computed), the effect is
not assessed.

A ratio lead (#2599, the lead's ``analysis`` ``ratio``) is judged on its own
numbers: the per-arm delta-method interval of its difference (fixed
horizon, with significance from its permutation p-value) or its own
always-valid sequence (sequential testing), a reason in the ratio's unit
reading ``unit`` ``ratio`` where another lead's reads ``absolute``; a
relative target is a fraction of the control's ratio, and an absolute target
is at most ``MAX_ABSOLUTE_TARGET``, as a mean's.

A funnel lead (#2599, ``analysis`` ``funnel``) is judged on its last step, a
share of the assigned users, as a conversion's is.

Fail closed: criteria that cannot be read (:func:`parse_criteria` raises
:class:`CriteriaUnreadable`) and a :func:`decide` that raises are each
``INCONCLUSIVE`` with a fixed reason (:data:`UNREADABLE_REASON`,
:data:`FAILED_REASON`), and a guardrail read that fails counts as not
measured. The caller, ``AnalysisService``, applies those.
"""

from __future__ import annotations

import math
import numbers
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from backend.app.services.guardrail_check import (
    BREACHED,
    CHECK_FAILED,
    CONTROL_IS_ZERO,
    NO_BREACH,
    NO_COMPARISON_GROUP,
    NO_RECENT_EVENTS,
    NO_VARIANCE,
    NOT_CHECKED_YET,
    TOO_FEW_USERS,
)
from backend.app.services.srm_service import ACTIVATED, mismatch_reason

# Verdicts (``RecommendationAction``'s values).
SHIP_VARIANT = "SHIP_VARIANT"
KEEP_CONTROL = "KEEP_CONTROL"
CONTINUE_TESTING = "CONTINUE_TESTING"
INCONCLUSIVE = "INCONCLUSIVE"

# Reason codes, in the order the reasons are listed.
SAMPLE_RATIO = "sample_ratio"
GUARDRAIL = "guardrail"
RUNTIME = "runtime"
SAMPLE_SIZE = "sample_size"
EFFECT = "effect"
CODES = (SAMPLE_RATIO, GUARDRAIL, RUNTIME, SAMPLE_SIZE, EFFECT)

# A reason's status.
MET = "met"
NOT_MET = "not_met"
NOT_ASSESSED = "not_assessed"
STATUSES = (MET, NOT_MET, NOT_ASSESSED)

# Where an effect's interval comes from.
FIXED_HORIZON = "fixed_horizon"
ALWAYS_VALID = "always_valid"

# A target effect's kind, and the units a reason is in.
RELATIVE = "relative"
ABSOLUTE = "absolute"
#: The unit of a ratio lead's own difference (#2599): what ``absolute`` is
#: for every other lead, in the ratio's unit (revenue per order, say).
RATIO = "ratio"
#: The lead's ``analysis`` values that are a share of users, in points: a
#: proportion (retention included) and a funnel's last step (#2599).
SHARE_ANALYSES = ("proportion", "funnel")
DAYS = "days"
USERS = "users"
P_VALUE = "p_value"
PERCENT = "percent"

#: The keys a stored criteria object has, and no other.
CRITERIA_KEYS = frozenset({"target_effect", "min_runtime_days"})
TARGET_KEYS = frozenset({"kind", "value"})
MAX_RUNTIME_DAYS = 365
#: A relative target is a fraction of the control's mean (0.05 is +5%).
MAX_RELATIVE_TARGET = 10.0
#: An absolute target is in the lead metric's unit: a share for a proportion.
MAX_ABSOLUTE_PROPORTION_TARGET = 1.0
MAX_ABSOLUTE_TARGET = 1e9

ENDED_STATUSES = ("completed", "archived")

#: The reason when the stored criteria cannot be read.
UNREADABLE_REASON = (
    "The decision criteria stored with this experiment cannot be read, so no "
    "decision is made from them. Set them again, or clone the experiment."
)
#: The reason when the decision could not be computed.
FAILED_REASON = (
    "The decision could not be computed from this experiment's criteria, so no "
    "decision is made. Read the results again; if this stays, report it."
)
#: The sentence of every treatment but the first under sequential testing.
SEQUENTIAL_FIRST_ONLY = (
    "Sequential testing compares the control with the first treatment only."
)


class CriteriaUnreadable(ValueError):
    """Stored criteria that are not an object of the documented shape."""


@dataclass(frozen=True)
class Target:
    """A target effect: ``kind`` ``relative`` (a fraction of the control's
    mean) or ``absolute`` (the lead metric's unit), ``value`` above 0, in the
    improvement direction."""

    kind: str
    value: float


@dataclass(frozen=True)
class Criteria:
    """Parsed decision criteria."""

    target: Optional[Target]
    min_runtime_days: int

    def as_dict(self) -> Dict[str, Any]:
        """The criteria as the response's ``decision.criteria`` carries them."""
        return {
            "target_effect": (
                None
                if self.target is None
                else {"kind": self.target.kind, "value": self.target.value}
            ),
            "min_runtime_days": self.min_runtime_days,
        }


def _is_number(value: Any) -> bool:
    return isinstance(value, numbers.Real) and not isinstance(value, bool)


def parse_criteria(raw: Any, *, proportion_lead: bool) -> Optional[Criteria]:
    """The criteria in an experiment's ``decision_criteria``, or None without.

    ``raw`` None means no criteria. Otherwise it must be an object with
    exactly ``target_effect`` and ``min_runtime_days``: ``min_runtime_days``
    an integer from 0 to 365; ``target_effect`` null, or an object with
    exactly ``kind`` (``relative`` or ``absolute``) and ``value``, a finite
    number above 0, at most 10 when relative, and when absolute at most 1 for
    a lead metric analysed as a proportion (``proportion_lead``), else at most
    1e9. A boolean is not a number here.

    Raises:
        CriteriaUnreadable: anything else.
    """
    if raw is None:
        return None
    if not isinstance(raw, Mapping) or set(raw) != CRITERIA_KEYS:
        raise CriteriaUnreadable("not an object with exactly the criteria's keys")
    days = raw["min_runtime_days"]
    if not isinstance(days, numbers.Integral) or isinstance(days, bool):
        raise CriteriaUnreadable("min_runtime_days is not an integer")
    if not 0 <= days <= MAX_RUNTIME_DAYS:
        raise CriteriaUnreadable("min_runtime_days is outside 0 to 365")
    target_raw = raw["target_effect"]
    target: Optional[Target] = None
    if target_raw is not None:
        if not isinstance(target_raw, Mapping) or set(target_raw) != TARGET_KEYS:
            raise CriteriaUnreadable("target_effect is not a kind and a value")
        kind, value = target_raw["kind"], target_raw["value"]
        if kind not in (RELATIVE, ABSOLUTE):
            raise CriteriaUnreadable("target_effect.kind is not relative or absolute")
        if not _is_number(value) or not math.isfinite(value) or value <= 0:
            raise CriteriaUnreadable("target_effect.value is not a number above 0")
        if kind == RELATIVE:
            ceiling = MAX_RELATIVE_TARGET
        elif proportion_lead:
            ceiling = MAX_ABSOLUTE_PROPORTION_TARGET
        else:
            ceiling = MAX_ABSOLUTE_TARGET
        if value > ceiling:
            raise CriteriaUnreadable("target_effect.value is above its limit")
        target = Target(kind=kind, value=float(value))
    return Criteria(target=target, min_runtime_days=int(days))


@dataclass(frozen=True)
class GuardrailState:
    """One guardrail of a metric of the experiment, as last checked."""

    metric_id: Optional[str]
    metric_name: str
    state: str
    reason: Optional[str]
    max_harm_percent: Optional[float]
    min_users: Optional[int]
    checked_at: Optional[datetime]
    reading: Optional[Mapping[str, Any]] = None


@dataclass(frozen=True)
class SequentialInterval:
    """The always-valid confidence sequence of the lead metric's difference,
    the first treatment minus the control: its ends and the observed
    difference (``point``)."""

    variant_id: str
    lower: float
    upper: float
    point: float


@dataclass(frozen=True)
class DecisionInputs:
    """What :func:`decide` reads.

    ``metrics`` are the results' metric results, the lead metric first.
    ``sample_size_adequate`` is the results' own (every variant at the lead
    metric's ``minimum_sample_size``). ``srm`` is the sample-ratio check or
    None. ``guardrails`` None means they could not be read. ``sequential`` is
    whether the experiment has sequential testing on, and ``interval`` its
    sequence, None when it could not be computed. ``activated`` is whether it
    has an activation event (#2599) and somebody is assigned: ``total_users``
    and every ``sample_size`` are then activated users, and the sentences say
    so.
    """

    criteria: Criteria
    status: str
    start_date: Optional[datetime]
    end_date: Optional[datetime]
    now: datetime
    total_users: int
    metrics: Sequence[Mapping[str, Any]]
    sample_size_adequate: bool
    minimum_sample_size: int
    srm: Optional[Mapping[str, Any]] = None
    guardrails: Optional[Sequence[GuardrailState]] = ()
    sequential: bool = False
    interval: Optional[SequentialInterval] = None
    activated: bool = False


@dataclass
class Decision:
    """The verdict, the reasons in the order they are listed, the index of the
    one that decided, the variant a ship names, and the summary's sentence."""

    verdict: str
    reasons: List[Dict[str, Any]]
    deciding_reason: Optional[int]
    variant_id: Optional[str] = None
    sentence: str = ""

    def block(
        self, criteria: Optional[Criteria], evaluated_at: datetime
    ) -> Dict[str, Any]:
        """The results' ``summary.decision``."""
        return {
            "criteria": None if criteria is None else criteria.as_dict(),
            "verdict": self.verdict,
            "variant_id": self.variant_id,
            "deciding_reason": self.deciding_reason,
            "evaluated_at": evaluated_at,
            "reasons": self.reasons,
        }


def failed_decision(reason: str) -> Decision:
    """A decision that fails closed: ``INCONCLUSIVE`` with ``reason`` and no
    reasons listed."""
    return Decision(
        verdict=INCONCLUSIVE, reasons=[], deciding_reason=None, sentence=reason
    )


# --- time ----------------------------------------------------------------------


def _utc(moment: Optional[datetime]) -> Optional[datetime]:
    """``moment`` as an aware UTC time; a naive one is read as UTC."""
    if moment is None:
        return None
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def elapsed_days(
    start: Optional[datetime], end: Optional[datetime], now: datetime
) -> int:
    """``max(0, (min(now, end) - start).days)``: whole calendar days, pauses
    included; 0 without a start."""
    start, end, now = _utc(start), _utc(end), _utc(now)
    if start is None:
        return 0
    until = now if end is None or end > now else end
    return max(0, (until - start).days)


def _days(count: int) -> str:
    return f"{count} day" if count == 1 else f"{count} days"


# --- numbers in sentences ------------------------------------------------------------


def _amount(value: float, unit: str, proportion: bool) -> str:
    """A signed difference as a sentence shows it."""
    if unit == RELATIVE:
        return f"{value * 100:+.1f}%"
    if proportion:
        return f"{value * 100:+.2f} points"
    return f"{value:+.4g}"


def _bare(value: float, unit: str, proportion: bool) -> str:
    """The same without its unit, for the ends of an interval."""
    if unit == RELATIVE:
        return f"{value * 100:+.1f}"
    if proportion:
        return f"{value * 100:+.2f}"
    return f"{value:+.4g}"


def _suffix(unit: str, proportion: bool) -> str:
    if unit == RELATIVE:
        return "%"
    return " points" if proportion else ""


def _interval_text(
    interval: Tuple[float, float], unit: str, proportion: bool, source: str
) -> str:
    low, high = interval
    kind = "always-valid interval" if source == ALWAYS_VALID else "interval"
    return (
        f"{kind} {_bare(low, unit, proportion)} to "
        f"{_bare(high, unit, proportion)}{_suffix(unit, proportion)}"
    )


def _reason(
    code: str,
    status: str,
    sentence: str,
    *,
    metric_id: Optional[str] = None,
    variant_id: Optional[str] = None,
    observed: Optional[float] = None,
    required: Optional[float] = None,
    missing: Optional[str] = None,
    unit: Optional[str] = None,
    interval: Optional[Tuple[float, float]] = None,
    interval_source: Optional[str] = None,
    ready_at: Optional[datetime] = None,
    checked_at: Optional[datetime] = None,
) -> Dict[str, Any]:
    """One reason, with every key ``DecisionReason`` has."""
    return {
        "code": code,
        "status": status,
        "metric_id": metric_id,
        "variant_id": variant_id,
        "observed": observed,
        "required": required,
        "missing": missing if status != MET else None,
        "unit": unit,
        "interval": None if interval is None else (interval[0], interval[1]),
        "interval_source": interval_source,
        "ready_at": ready_at,
        "checked_at": checked_at,
        "sentence": sentence,
    }


# --- the reasons -------------------------------------------------------------------


def _sample_ratio(srm: Optional[Mapping[str, Any]], total_users: int) -> Dict[str, Any]:
    """The sample-ratio reason. ``srm`` None is not assessed: with no user
    assigned there is nothing to check yet; with users it is one of the two
    causes the sentence names, and rule 5 holds the verdict on it."""
    if srm is None:
        if total_users == 0:
            sentence = "Sample ratio: not checked yet (no user is assigned)."
        else:
            sentence = (
                "Sample ratio: not checked, so no variant is shipped: the check "
                "could not be computed, or fewer than two variants have a "
                "traffic allocation above 0."
            )
        return _reason(
            SAMPLE_RATIO,
            NOT_ASSESSED,
            sentence,
            unit=P_VALUE,
            missing="a sample-ratio check",
        )
    p_value = float(srm["p_value"])
    if srm.get("warning") is True:
        return _reason(
            SAMPLE_RATIO,
            NOT_MET,
            mismatch_reason(srm),
            observed=p_value,
            unit=P_VALUE,
            missing=(
                "a split of the activated users that matches the traffic allocation"
                if srm.get("population") == ACTIVATED
                else "an assignment split that matches the traffic allocation"
            ),
        )
    matching = (
        "the splits of the assigned and of the activated users match"
        if srm.get("population") == ACTIVATED
        else "the assignment split matches"
    )
    return _reason(
        SAMPLE_RATIO,
        MET,
        f"Sample ratio: {matching} the traffic allocation (p = {p_value:.2g}).",
        observed=p_value,
        unit=P_VALUE,
    )


def _not_measured_detail(guardrail: GuardrailState) -> str:
    reading = guardrail.reading or {}
    if guardrail.reason == NOT_CHECKED_YET:
        return "it has not been checked yet"
    if guardrail.reason == TOO_FEW_USERS:
        counts = [
            users
            for users in [
                reading.get("control_users"),
                *(t.get("users") for t in reading.get("treatments") or []),
            ]
            if isinstance(users, int)
        ]
        fewest = f"{min(counts):,}" if counts else "too few"
        needed = (
            f"{guardrail.min_users:,}" if guardrail.min_users is not None else "the"
        )
        return f"{fewest} of {needed} users in each group so far"
    if guardrail.reason == NO_RECENT_EVENTS:
        return "no recent event of its metric"
    if guardrail.reason == NO_COMPARISON_GROUP:
        return "there is no control or no treatment with users to compare"
    if guardrail.reason == CONTROL_IS_ZERO:
        return "the control's value is 0"
    if guardrail.reason == NO_VARIANCE:
        return "every user in a group has the same value"
    if guardrail.reason == CHECK_FAILED:
        return "its last check could not be computed"
    return "it is not measured"


def _guardrail(guardrail: GuardrailState) -> Dict[str, Any]:
    harm = guardrail.max_harm_percent
    limit = f"{harm:g}%" if harm is not None else "its limit"
    common = {
        "metric_id": guardrail.metric_id,
        "required": harm,
        "unit": PERCENT,
        "checked_at": _utc(guardrail.checked_at),
    }
    if guardrail.state == BREACHED:
        reading = guardrail.reading or {}
        breached = [t for t in reading.get("treatments") or [] if t.get("breached")]
        worst = breached[0] if breached else {}
        change = worst.get("relative_difference_percent")
        name = worst.get("variant_name") or "a treatment"
        moved = f" ({change:+.1f}%)" if isinstance(change, (int, float)) else ""
        return _reason(
            GUARDRAIL,
            NOT_MET,
            f"Keep control (roll back): the guardrail on {guardrail.metric_name} "
            f"is breached: {name} is worse than the control{moved} by more than "
            f"the {limit} it allows.",
            observed=change if isinstance(change, (int, float)) else None,
            missing=(
                f"no treatment worse than the control by more than {limit} on "
                f"{guardrail.metric_name}"
            ),
            **common,
        )
    if guardrail.state == NO_BREACH:
        return _reason(
            GUARDRAIL,
            MET,
            f"Guardrail on {guardrail.metric_name}: no treatment is worse than "
            f"the control by more than {limit}.",
            **common,
        )
    return _reason(
        GUARDRAIL,
        NOT_MET,
        f"Guardrail on {guardrail.metric_name}: not measured yet "
        f"({_not_measured_detail(guardrail)}).",
        missing=f"a measured check of the guardrail on {guardrail.metric_name}",
        **common,
    )


def _guardrails_unread() -> Dict[str, Any]:
    return _reason(
        GUARDRAIL,
        NOT_MET,
        "Guardrails: they could not be read, so they count as not measured.",
        unit=PERCENT,
        missing="a reading of the guardrails",
    )


def _runtime(inputs: DecisionInputs, ended: bool) -> Dict[str, Any]:
    required = inputs.criteria.min_runtime_days
    elapsed = elapsed_days(inputs.start_date, inputs.end_date, inputs.now)
    common = {"observed": float(elapsed), "required": float(required), "unit": DAYS}
    if inputs.total_users == 0:
        return _reason(
            RUNTIME,
            NOT_MET,
            (
                "Runtime: no assigned user has sent the activation event yet, so "
                "there is nobody to compare."
                if inputs.activated
                else "Runtime: no user has been assigned yet, so the runtime has "
                "not started."
            ),
            missing="an activated user" if inputs.activated else "an assigned user",
            **common,
        )
    if ended and required > 0:
        end = _utc(inputs.end_date)
        if end is None or end > _utc(inputs.now):
            return _reason(
                RUNTIME,
                NOT_MET,
                "Runtime: this experiment ended with no end date recorded, so "
                f"how long it ran is not known; it needed {_days(required)}.",
                missing="a recorded end date",
                **common,
            )
        if elapsed < required:
            ran = f"ran {elapsed} of {required} days"
            return _reason(
                RUNTIME,
                NOT_MET,
                f"Runtime: this experiment {ran} before it ended.",
                missing=ran,
                **common,
            )
    if elapsed >= required:
        return _reason(
            RUNTIME,
            MET,
            f"Runtime: {_days(elapsed)}, at least the {_days(required)} needed.",
            **common,
        )
    more = required - elapsed
    start = _utc(inputs.start_date)
    ready_at = None if start is None else start + timedelta(days=required)
    when = "" if ready_at is None else f", from {ready_at:%Y-%m-%d %H:%M} UTC"
    left = f"{more} more {'day' if more == 1 else 'days'}"
    return _reason(
        RUNTIME,
        NOT_MET,
        f"Runtime: {elapsed} of {required} days; {left}{when}.",
        missing=left,
        ready_at=ready_at,
        **common,
    )


def _sample_size(inputs: DecisionInputs, ended: bool) -> Dict[str, Any]:
    minimum = inputs.minimum_sample_size
    users = "activated users" if inputs.activated else "users"
    lead = inputs.metrics[0] if inputs.metrics else None
    if lead is None:
        return _reason(
            SAMPLE_SIZE,
            NOT_MET,
            "Enough users: this experiment has no metric to count users on.",
            required=float(minimum),
            unit=USERS,
            missing="a metric",
        )
    variants = list(lead.get("variants") or [])
    fewest = min(variants, key=lambda v: v["sample_size"]) if variants else None
    common = {
        "metric_id": str(lead["metric_id"]),
        "variant_id": None if fewest is None else str(fewest["variant_id"]),
        "observed": None if fewest is None else float(fewest["sample_size"]),
        "required": float(minimum),
        "unit": USERS,
    }
    if inputs.sample_size_adequate:
        return _reason(
            SAMPLE_SIZE,
            MET,
            f"Enough {users}: every variant has at least {minimum:,}.",
            **common,
        )
    if fewest is None:
        return _reason(
            SAMPLE_SIZE,
            NOT_MET,
            "Enough users: this experiment has no variant to count users in.",
            missing="a variant",
            **common,
        )
    n = int(fewest["sample_size"])
    short = max(minimum - n, 0)
    name = fewest["variant_name"]
    if ended:
        sentence = (
            f"Enough {users}: this experiment ended with {name} at {n:,} of "
            f"{minimum:,} per variant ({short:,} short)."
        )
    else:
        sentence = (
            f"Enough {users}: {name} {n:,} of {minimum:,} per variant ({short:,} more)."
        )
    return _reason(
        SAMPLE_SIZE,
        NOT_MET,
        sentence,
        missing=f"{short:,} more {users} in {name}",
        **common,
    )


@dataclass
class _Effect:
    """One treatment's effect: its reason and how it stands (``below``,
    ``reaches``, ``open`` or ``unassessed``), with its point estimate in the
    improvement direction for choosing among several that reach."""

    reason: Dict[str, Any]
    stands: str
    variant_id: Optional[str] = None
    gain: float = 0.0


def _unassessed(
    variant: Optional[Mapping[str, Any]],
    metric_id: Optional[str],
    why: str,
    source: str,
) -> _Effect:
    name = variant["variant_name"] if variant is not None else None
    variant_id = str(variant["variant_id"]) if variant is not None else None
    sentence = f"{name}: {why}" if name else why
    if not sentence.endswith("."):
        sentence += "."
    return _Effect(
        _reason(
            EFFECT,
            NOT_ASSESSED,
            sentence,
            metric_id=metric_id,
            variant_id=variant_id,
            missing="a comparison with the control",
            interval_source=source,
        ),
        "unassessed",
        variant_id,
    )


def _signed_change(variant: Mapping[str, Any]) -> float:
    """The results' "worse" reading: the relative change, else the absolute
    difference (``AnalysisService._summarise_decision``)."""
    if variant.get("relative_improvement_pct") is not None:
        return variant["relative_improvement_pct"]
    return variant.get("absolute_difference") or 0


def _own_unit(lead: Mapping[str, Any]) -> str:
    """The unit of the lead's own difference: ``ratio`` for a ratio lead
    (#2599), else ``absolute``."""
    return RATIO if lead.get("analysis") == RATIO else ABSOLUTE


def _fixed_horizon_effect(
    variant: Mapping[str, Any],
    lead: Mapping[str, Any],
    target: Optional[Target],
    proportion: bool,
    ended: bool,
) -> _Effect:
    metric_id = str(lead["metric_id"])
    variant_id = str(variant["variant_id"])
    name = variant["variant_name"]
    lower_is_better = lead.get("lower_is_better", False) is True
    sign = -1.0 if lower_is_better else 1.0
    if target is None or target.kind == ABSOLUTE:
        unit = _own_unit(lead)
        point = variant.get("absolute_difference")
        interval = variant.get("absolute_difference_ci")
    else:
        unit = RELATIVE
        pct = variant.get("relative_improvement_pct")
        pct_ci = variant.get("relative_improvement_pct_ci")
        point = None if pct is None else pct / 100.0
        interval = None if pct_ci is None else (pct_ci[0] / 100.0, pct_ci[1] / 100.0)
    if target is None:
        winner = str(lead.get("winning_variant_id")) == variant_id
        improving = winner or (variant.get("absolute_difference") or 0) * sign > 0
        significant = variant.get("is_significant") is True
        worse = _signed_change(variant) * (1 if lower_is_better else -1) > 0
        if point is None or interval is None:
            # No difference to show; the verdict still follows significance,
            # as the results' own rule does.
            shown = "no difference measured yet"
        else:
            shown = (
                f"{_amount(point, unit, proportion)} "
                f"({_interval_text(interval, unit, proportion, FIXED_HORIZON)})"
            )
        common = {
            "metric_id": metric_id,
            "variant_id": variant_id,
            "observed": point,
            "required": 0.0,
            "unit": unit,
            "interval": interval,
            "interval_source": FIXED_HORIZON,
        }
        gain = (point or 0.0) * sign
        if significant and improving:
            return _Effect(
                _reason(
                    EFFECT,
                    MET,
                    f"{name} is significantly better than the control: {shown}.",
                    **common,
                ),
                "reaches",
                variant_id,
                gain,
            )
        if significant and worse:
            return _Effect(
                _reason(
                    EFFECT,
                    NOT_MET,
                    f"{name} is significantly worse than the control: {shown}.",
                    missing="a significant improvement on the control",
                    **common,
                ),
                "below",
                variant_id,
                gain,
            )
        tail = "and this experiment has ended" if ended else "yet"
        return _Effect(
            _reason(
                EFFECT,
                NOT_MET,
                f"{name}: no significant difference from the control {tail}: {shown}.",
                missing="a significant difference from the control",
                **common,
            ),
            "open",
            variant_id,
            gain,
        )
    if point is None or interval is None:
        why = (
            "no relative change can be measured yet (the control's value is 0, "
            "or too few users)"
            if unit == RELATIVE
            else "no difference from the control can be measured yet"
        )
        return _unassessed(variant, metric_id, why, FIXED_HORIZON)
    return _judge(
        name,
        variant_id,
        metric_id,
        point=point,
        interval=(float(interval[0]), float(interval[1])),
        threshold=target.value,
        sign=sign,
        unit=unit,
        proportion=proportion,
        source=FIXED_HORIZON,
        significant=variant.get("is_significant") is True,
        ended=ended,
    )


def _judge(
    name: str,
    variant_id: str,
    metric_id: str,
    *,
    point: float,
    interval: Tuple[float, float],
    threshold: Optional[float],
    sign: float,
    unit: str,
    proportion: bool,
    source: str,
    significant: bool,
    ended: bool,
) -> _Effect:
    """A treatment against a target (``threshold``, in the improvement
    direction) or, with none, against 0, from its interval.

    Fixed horizon: below when the interval's improvement-side end is below the
    target; reaches when it is significant and its point estimate is at or
    above it. Always valid (``significant`` is then the sequence excluding 0
    on the improvement side): with no target, below when the sequence
    excludes 0 on the worse side.
    """
    low, high = sorted((interval[0] * sign, interval[1] * sign))
    gain = point * sign
    floor = 0.0 if threshold is None else threshold
    required = floor * sign
    shown = (
        f"{_amount(point, unit, proportion)} "
        f"({_interval_text(interval, unit, proportion, source)})"
    )
    goal = (
        f"the target of {_amount(required, unit, proportion)}"
        if threshold is not None
        else "0"
    )
    common = {
        "metric_id": metric_id,
        "variant_id": variant_id,
        "observed": point,
        "required": required,
        "unit": unit,
        "interval": interval,
        "interval_source": source,
    }
    if high < floor:
        best = _amount(high * sign, unit, proportion)
        if threshold is None:
            sentence = f"{name} is worse than the control: {shown}."
            missing = "a sequence that does not lie wholly on the worse side of 0"
        else:
            sentence = (
                f"{name} is below the target: {shown}; even the best end of the "
                f"interval, {best}, falls short of {goal}."
            )
            missing = (
                f"{goal} at the interval's best end, which is {best}"
                if source == FIXED_HORIZON
                else f"{goal} at the sequence's best end, which is {best}"
            )
        return _Effect(
            _reason(EFFECT, NOT_MET, sentence, missing=missing, **common),
            "below",
            variant_id,
            gain,
        )
    if significant and gain >= floor and (threshold is None or gain >= threshold):
        if threshold is None:
            sentence = f"{name} is better than the control: {shown}."
        else:
            sentence = (
                f"{name} reaches the target: {shown}, significant, against {goal}."
            )
        return _Effect(
            _reason(EFFECT, MET, sentence, **common), "reaches", variant_id, gain
        )
    still = "the interval still includes the target"
    if threshold is None:
        still = "the interval still includes 0"
    if source == ALWAYS_VALID:
        still = still.replace("interval", "sequence")
    tail = ", and this experiment has ended" if ended else ""
    return _Effect(
        _reason(
            EFFECT,
            NOT_MET,
            f"{name} is not decided: {shown}; {still}{tail}.",
            missing=still,
            **common,
        ),
        "open",
        variant_id,
        gain,
    )


def _sequential_effects(
    inputs: DecisionInputs,
    lead: Mapping[str, Any],
    treatments: Sequence[Mapping[str, Any]],
    proportion: bool,
    ended: bool,
) -> List[_Effect]:
    metric_id = str(lead["metric_id"])
    interval = inputs.interval
    first_id = (
        interval.variant_id
        if interval is not None
        else str(treatments[0]["variant_id"])
    )
    target = inputs.criteria.target
    lower_is_better = lead.get("lower_is_better", False) is True
    sign = -1.0 if lower_is_better else 1.0
    control = next((v for v in lead.get("variants") or [] if v["is_control"]), None)
    effects = []
    for variant in treatments:
        variant_id = str(variant["variant_id"])
        if variant_id != first_id:
            effects.append(
                _unassessed(variant, metric_id, SEQUENTIAL_FIRST_ONLY, ALWAYS_VALID)
            )
            continue
        if interval is None:
            effects.append(
                _unassessed(
                    variant,
                    metric_id,
                    "the sequential analysis could not be computed",
                    ALWAYS_VALID,
                )
            )
            continue
        threshold: Optional[float] = None
        if target is not None:
            if target.kind == ABSOLUTE:
                threshold = target.value
            else:
                mean = None if control is None else control.get("mean")
                if mean is None or not math.isfinite(mean) or mean == 0:
                    effects.append(
                        _unassessed(
                            variant,
                            metric_id,
                            "a relative target needs a control value other than 0",
                            ALWAYS_VALID,
                        )
                    )
                    continue
                threshold = target.value * abs(mean)
        low, high = sorted((interval.lower * sign, interval.upper * sign))
        effects.append(
            _judge(
                variant["variant_name"],
                variant_id,
                metric_id,
                point=interval.point,
                interval=(interval.lower, interval.upper),
                threshold=threshold,
                sign=sign,
                unit=_own_unit(lead),
                proportion=proportion,
                source=ALWAYS_VALID,
                significant=low > 0,
                ended=ended,
            )
        )
    return effects


def _effects(inputs: DecisionInputs, ended: bool) -> List[_Effect]:
    lead = inputs.metrics[0] if inputs.metrics else None
    if lead is None:
        return [
            _unassessed(
                None,
                None,
                "Effect: this experiment has no metric to compare the variants on",
                ALWAYS_VALID if inputs.sequential else FIXED_HORIZON,
            )
        ]
    # A share of users (a proportion, retention, a funnel) reads in points; a
    # mean and a ratio (#2599) in their own unit.
    proportion = lead.get("analysis", "proportion") in SHARE_ANALYSES
    treatments = [v for v in lead.get("variants") or [] if not v["is_control"]]
    if not treatments:
        return [
            _unassessed(
                None,
                str(lead["metric_id"]),
                "Effect: this experiment has no treatment to compare with the control",
                ALWAYS_VALID if inputs.sequential else FIXED_HORIZON,
            )
        ]
    if inputs.sequential:
        return _sequential_effects(inputs, lead, treatments, proportion, ended)
    return [
        _fixed_horizon_effect(variant, lead, inputs.criteria.target, proportion, ended)
        for variant in treatments
    ]


# --- the verdict ---------------------------------------------------------------------


def ended_verdict(total_users: int, metrics: Sequence[Mapping[str, Any]]) -> str:
    """What a pending verdict is once the experiment has ended: the results'
    rule for an ended experiment that would continue testing
    (``AnalysisService.get_experiment_results``), written out again.

    ``INCONCLUSIVE`` with no assignment stored; with a metric, ``INCONCLUSIVE``
    when the lead metric has a winner or users assigned to its variants;
    otherwise ``CONTINUE_TESTING``.
    """
    if total_users == 0:
        return INCONCLUSIVE
    if metrics:
        lead = metrics[0]
        assigned = sum(v["sample_size"] for v in lead.get("variants") or [])
        if lead.get("winning_variant_id") or assigned > 0:
            return INCONCLUSIVE
    return CONTINUE_TESTING


def decide(inputs: DecisionInputs) -> Decision:
    """The verdict for an experiment with criteria (this module's docstring
    is the contract)."""
    status = str(inputs.status).lower()
    ended = status in ENDED_STATUSES

    sample_ratio = _sample_ratio(inputs.srm, inputs.total_users)
    if inputs.guardrails is None:
        guardrails = [_guardrails_unread()]
        breached: List[int] = []
        unmeasured = [0]
    else:
        guardrails = [_guardrail(g) for g in inputs.guardrails]
        breached = [i for i, g in enumerate(inputs.guardrails) if g.state == BREACHED]
        unmeasured = [
            i
            for i, g in enumerate(inputs.guardrails)
            if g.state not in (BREACHED, NO_BREACH)
        ]
    runtime = _runtime(inputs, ended)
    size = _sample_size(inputs, ended)
    effects = _effects(inputs, ended)

    reasons = [
        sample_ratio,
        *guardrails,
        runtime,
        size,
        *(effect.reason for effect in effects),
    ]
    first_guardrail = 1
    runtime_at = 1 + len(guardrails)
    size_at = runtime_at + 1
    effects_at = size_at + 1

    def pending(at: int) -> Decision:
        verdict = (
            ended_verdict(inputs.total_users, inputs.metrics)
            if ended
            else (CONTINUE_TESTING)
        )
        return Decision(verdict, reasons, at, None, reasons[at]["sentence"])

    if sample_ratio["status"] == NOT_MET:
        return Decision(INCONCLUSIVE, reasons, 0, None, sample_ratio["sentence"])
    if breached:
        at = first_guardrail + breached[0]
        return Decision(KEEP_CONTROL, reasons, at, None, reasons[at]["sentence"])
    if runtime["status"] != MET:
        return pending(runtime_at)
    if effects and all(effect.stands == "below" for effect in effects):
        return Decision(
            KEEP_CONTROL, reasons, effects_at, None, reasons[effects_at]["sentence"]
        )
    if sample_ratio["status"] == NOT_ASSESSED and inputs.total_users > 0:
        return pending(0)
    if size["status"] != MET:
        return pending(size_at)
    if unmeasured:
        return pending(first_guardrail + unmeasured[0])
    reaching = [
        (i, effect) for i, effect in enumerate(effects) if effect.stands == "reaches"
    ]
    if reaching:
        winner = str((inputs.metrics[0] or {}).get("winning_variant_id"))
        chosen = next(
            ((i, e) for i, e in reaching if e.variant_id == winner),
            max(reaching, key=lambda pair: pair[1].gain),
        )
        at = effects_at + chosen[0]
        return Decision(
            SHIP_VARIANT, reasons, at, chosen[1].variant_id, reasons[at]["sentence"]
        )
    unmet = next(
        (
            effects_at + i
            for i, effect in enumerate(effects)
            if effect.reason["status"] != MET
        ),
        effects_at,
    )
    return pending(unmet)
