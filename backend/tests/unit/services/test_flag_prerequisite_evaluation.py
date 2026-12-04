"""Evaluating a flag against its prerequisites (#2014), with no database.

``FeatureFlagService.evaluate_flag_detailed`` is given the graph
(``PrerequisiteGraph``) the routes read from ``flag_prerequisites``:

* the status first: an inactive flag answers ``inactive`` whatever it requires;
* then the prerequisites: each flag it requires is evaluated for the same user
  and context. ``is: on`` is met when that flag is on for the user, not when
  it is merely ACTIVE; a value only when that flag is on for the user AND
  serves it, compared as JSON (``true`` never meets ``1``), so a flag that is
  inactive, archived or leaving the user out never meets a requirement with
  its off value;
* any requirement unmet: ``enabled: false``, ``reason: "prerequisite"``, no
  rule, and a string flag serves its off value;
* then the rules and the rollout, as before;
* a graph no route can store (a cycle, a chain of four links, more than twenty
  flags reached) answers ``error`` with one WARNING and no error-log row, and
  never recurses without end;
* a flag it requires whose own evaluation fails leaves it off with
  ``prerequisite``, and writes no error-log row, however often it is asked:
  the safety monitor counts those rows against the flag that wrote them;
* each flag it requires is evaluated once per evaluation.

The routes, on a real database:
``backend/tests/integration/api/test_flag_prerequisite_evaluation.py``.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any, Dict, Optional, Sequence
from unittest.mock import MagicMock

import pytest

from backend.app.core.flag_environments import FlagInEnvironment
from backend.app.core.flag_prerequisites import (
    CYCLE,
    DEPTH,
    REACH,
    PrerequisiteGraph,
    Requirement,
)
from backend.app.core.flag_values import serve
from backend.app.models import register_core_models
from backend.app.models.feature_flag import FeatureFlag, FeatureFlagStatus
from backend.app.services import feature_flag_service as ffs
from backend.app.services import stale_flags
from backend.app.services.sdk_ruleset import build_flag_entry, build_ruleset

pytestmark = pytest.mark.unit

register_core_models()

ACTIVE = FeatureFlagStatus.ACTIVE
USERS = [f"user-{n}" for n in range(200)]
#: Stored rules that raise when read (#1674): an integer too large for a float.
UNREADABLE = {
    "logical_operator": "AND",
    "groups": [
        {
            "logical_operator": "AND",
            "conditions": [
                {
                    "attribute": "location",
                    "operator": "geo_within_radius",
                    "value": {"lat": 1, "lon": 2, "radius": 10**400},
                }
            ],
        }
    ],
}
PRO = {
    "logical_operator": "AND",
    "groups": [
        {
            "logical_operator": "AND",
            "conditions": [{"attribute": "plan", "operator": "equals", "value": "pro"}],
        }
    ],
}


def flag(key: str, rollout: int = 100, status=ACTIVE, **fields) -> FeatureFlag:
    return FeatureFlag(
        id=uuid.uuid4(),
        key=key,
        name=key,
        status=status,
        rollout_percentage=rollout,
        **fields,
    )


def on(required: FeatureFlag) -> Requirement:
    return Requirement(required.id, "on")


def value(required: FeatureFlag, wanted: Any) -> Requirement:
    return Requirement(required.id, "value", wanted)


def graph(
    lists: Dict[FeatureFlag, Sequence[Requirement]], *served
) -> PrerequisiteGraph:
    return PrerequisiteGraph(
        requirements={owner.id: tuple(entries) for owner, entries in lists.items()},
        served={each.id: each for each in served},
    )


@pytest.fixture(autouse=True)
def metrics(monkeypatch):
    """Evaluation writes metrics and error-log rows; recorded here instead."""
    fake = MagicMock()
    monkeypatch.setattr(ffs, "MetricsService", fake)
    return fake


def evaluate(
    dependent, user="user-1", context=None, prerequisites=None, service=None
) -> Dict[str, Any]:
    service = service or ffs.FeatureFlagService(db=None)
    return service.evaluate_flag_detailed(
        dependent, user, context, prerequisites=prerequisites
    )


def answer(result: Dict[str, Any]) -> tuple:
    return result["enabled"], result["reason"], result["rule_id"]


# ---------------------------------------------------------------------------
# "on" is on for this user
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("percentage", [0, 50])
def test_on_means_on_for_this_user_not_active(percentage):
    """B is ACTIVE; at 0% it is on for nobody, so A is off for everyone, and
    at 50% A is on for exactly the users B is on for."""
    gate = flag("gate", rollout=percentage)
    dependent = flag("dependent")
    lists = graph({dependent: [on(gate)]}, gate)
    service = ffs.FeatureFlagService(db=None)
    on_for = {
        user
        for user in USERS
        if service.evaluate_flag_detailed(gate, user, None)["enabled"]
    }
    answers = {user: answer(evaluate(dependent, user, None, lists)) for user in USERS}
    assert {u for u, a in answers.items() if a[0]} == on_for
    assert all(
        a == (False, "prerequisite", None)
        for u, a in answers.items()
        if u not in on_for
    )
    assert all(a == (True, "rollout", None) for u, a in answers.items() if u in on_for)
    assert len(on_for) == (0 if percentage == 0 else 102)


def test_an_inactive_flag_is_inactive_whatever_it_requires():
    gate = flag("gate", rollout=0)
    dependent = flag("dependent", status=FeatureFlagStatus.INACTIVE)
    lists = graph({dependent: [on(gate)]}, gate)
    assert answer(evaluate(dependent, prerequisites=lists)) == (False, "inactive", None)


def test_the_rules_come_after_the_prerequisites():
    """Met, the rule decides; unmet, no rule is reported."""
    gate = flag("gate", targeting_rules=PRO, rollout=0)
    dependent = flag("dependent", targeting_rules=PRO, rollout=0)
    lists = graph({dependent: [on(gate)]}, gate)
    met = evaluate(dependent, context={"plan": "pro"}, prerequisites=lists)
    assert (met["enabled"], met["reason"]) == (True, "targeting_rule")
    assert met["rule_id"] is not None
    unmet = evaluate(dependent, context={"plan": "free"}, prerequisites=lists)
    assert answer(unmet) == (False, "prerequisite", None)


def test_every_requirement_must_be_met():
    first, second = flag("first", rollout=50), flag("second", rollout=50)
    dependent = flag("dependent")
    lists = graph({dependent: [on(first), on(second)]}, first, second)
    service = ffs.FeatureFlagService(db=None)

    def is_on(f, user):
        return service.evaluate_flag_detailed(f, user, None)["enabled"]

    both = {u for u in USERS if is_on(first, u) and is_on(second, u)}
    found = {u for u in USERS if evaluate(dependent, u, None, lists)["enabled"]}
    assert found == both
    assert 0 < len(both) < len({u for u in USERS if is_on(first, u)})


def test_a_flag_the_environment_serves_nothing_for_is_off():
    """A required flag that does not exist, or that the graph does not serve
    (another environment's, never configured there), meets nothing."""
    missing = flag("missing")
    dependent = flag("dependent")
    lists = graph({dependent: [on(missing)]})
    assert answer(evaluate(dependent, prerequisites=lists)) == (
        False,
        "prerequisite",
        None,
    )


def test_a_staging_view_is_evaluated_as_staging_serves_it():
    """The graph holds what the caller's environment serves for B: off with no
    side row there, on with an active one, whatever production says."""
    gate = flag("gate", rollout=100)
    dependent = flag("dependent")
    unconfigured = FlagInEnvironment(gate, None, "staging")
    side = MagicMock(
        environment="staging",
        feature_flag_id=gate.id,
        is_active=True,
        rollout_percentage=100,
        targeting_rules=None,
        split=None,
    )
    configured = FlagInEnvironment(gate, side, "staging")
    view = FlagInEnvironment(dependent, side, "staging")
    off = graph({dependent: [on(gate)]}, unconfigured)
    on_there = graph({dependent: [on(gate)]}, configured)
    assert evaluate(view, prerequisites=off)["reason"] == "prerequisite"
    assert evaluate(view, prerequisites=on_there)["enabled"] is True


# ---------------------------------------------------------------------------
# A value: on for this user AND serving it
# ---------------------------------------------------------------------------

SPLIT = [
    {"value": "red", "weight": 34},
    {"value": "green", "weight": 33},
    {"value": "blue", "weight": 33},
]


def test_a_value_is_met_for_exactly_the_users_it_is_served_to():
    colour = flag(
        "colour",
        value_type="string",
        on_value="on-copy",
        off_value="off-copy",
        split=SPLIT,
    )
    dependent = flag("dependent")
    lists = graph({dependent: [value(colour, "blue")]}, colour)
    service = ffs.FeatureFlagService(db=None)
    blue = {
        user
        for user in USERS
        if serve(colour, service.evaluate_flag_detailed(colour, user, None), user)
        == (True, "blue")
    }
    found = {u for u in USERS if evaluate(dependent, u, None, lists)["enabled"]}
    assert found == blue
    assert len(blue) == 67


@pytest.mark.regression
@pytest.mark.parametrize(
    "status, rollout",
    [
        (FeatureFlagStatus.INACTIVE, 100),
        (FeatureFlagStatus.ARCHIVED, 100),
        (ACTIVE, 0),
    ],
    ids=["inactive", "archived", "active-at-0"],
)
def test_the_off_value_never_meets_a_requirement(status, rollout):
    """B serves its off value to everyone here, and A requires exactly that
    value: A stays off. Otherwise turning B off would turn A on."""
    gate = flag(
        "gate",
        rollout=rollout,
        status=status,
        value_type="string",
        on_value="on-copy",
        off_value="off-copy",
    )
    dependent = flag("dependent")
    lists = graph({dependent: [value(gate, "off-copy")]}, gate)
    service = ffs.FeatureFlagService(db=None)
    for user in USERS[:20]:
        served = serve(gate, service.evaluate_flag_detailed(gate, user, None), user)
        assert served == (True, "off-copy")
        assert answer(evaluate(dependent, user, None, lists)) == (
            False,
            "prerequisite",
            None,
        )


def test_json_true_never_meets_one_and_three_meets_three_point_zero():
    truth = flag("truth", value_type="json", on_value=[True], off_value=[False])
    three = flag("three", value_type="number", on_value=3, off_value=0)
    dependent = flag("dependent")
    for required, wanted, met in (
        (truth, [1], False),
        (truth, [True], True),
        (three, 3.0, True),
        (three, "3", False),
    ):
        lists = graph({dependent: [value(required, wanted)]}, required)
        assert evaluate(dependent, prerequisites=lists)["enabled"] is met, wanted


def test_an_unmet_string_flag_serves_its_off_value():
    gate = flag("gate", rollout=0)
    dependent = flag(
        "dependent", value_type="string", on_value="on-copy", off_value="off-copy"
    )
    lists = graph({dependent: [on(gate)]}, gate)
    result = evaluate(dependent, prerequisites=lists)
    assert answer(result) == (False, "prerequisite", None)
    assert serve(dependent, result, "user-1") == (True, "off-copy")


# ---------------------------------------------------------------------------
# What no route can store
# ---------------------------------------------------------------------------


def _chain(length: int):
    flags = [flag(f"f{n}") for n in range(length + 1)]
    lists = {flags[n]: [on(flags[n + 1])] for n in range(length)}
    return flags, graph(lists, *flags)


def _reach(count: int):
    root = flag("root")
    leaves = [flag(f"leaf-{n}") for n in range(count)]
    return root, graph({root: [on(leaf) for leaf in leaves]}, root, *leaves)


def _cycle():
    a, b, c = flag("a"), flag("b"), flag("c")
    # A requires B; B and C require each other: the cycle is below A.
    return a, graph({a: [on(b)], b: [on(c)], c: [on(b)]}, a, b, c)


@pytest.mark.regression
@pytest.mark.parametrize("shape", ["cycle", "depth-4", "reach-21"])
def test_a_graph_no_route_can_store_answers_error_once_and_writes_no_row(
    shape, metrics, caplog
):
    if shape == "cycle":
        root, lists = _cycle()
        kind = CYCLE
    elif shape == "depth-4":
        flags, lists = _chain(4)
        root, kind = flags[0], DEPTH
    else:
        root, lists = _reach(21)
        kind = REACH
    caplog.set_level(logging.WARNING, logger=ffs.logger.name)
    result = evaluate(root, prerequisites=lists)
    assert answer(result) == (False, "error", None)
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1, [r.getMessage() for r in warnings]
    assert f"flag:{root.key} ({kind})" in warnings[0].getMessage()
    metrics.log_error.assert_not_called()
    assert metrics.record_flag_evaluation.call_count == 1


@pytest.mark.parametrize("shape", ["depth-3", "reach-20"])
def test_the_limits_themselves_are_followed(shape):
    if shape == "depth-3":
        flags, lists = _chain(3)
        root = flags[0]
    else:
        root, lists = _reach(20)
    assert answer(evaluate(root, prerequisites=lists)) == (True, "rollout", None)


@pytest.mark.regression
def test_a_failing_prerequisite_leaves_the_flag_off_and_writes_no_row(metrics):
    """B's stored rules raise when read. A, asked 50 times, answers
    ``prerequisite`` each time; B's failure is recorded nowhere, and A's 50
    evaluations are the only metrics."""
    gate = flag("gate", targeting_rules=UNREADABLE)
    dependent = flag("dependent")
    lists = graph({dependent: [on(gate)]}, gate)
    for n in range(50):
        result = evaluate(dependent, f"user-{n}", None, lists)
        assert answer(result) == (False, "prerequisite", None)
    metrics.log_error.assert_not_called()
    assert metrics.record_flag_evaluation.call_count == 50
    recorded = {
        call.kwargs["feature_flag_id"]
        for call in metrics.record_flag_evaluation.call_args_list
    }
    assert recorded == {dependent.id}
    # B on its own still writes its row: only a prerequisite's evaluation does not.
    evaluate(gate, prerequisites=lists)
    assert metrics.log_error.call_count == 1


def test_each_flag_required_is_evaluated_once(monkeypatch):
    """A diamond: A requires B and C, which both require D. D is evaluated
    once for A's evaluation."""
    a, b, c, d = flag("a"), flag("b"), flag("c"), flag("d")
    lists = graph({a: [on(b), on(c)], b: [on(d)], c: [on(d)]}, b, c, d)
    service = ffs.FeatureFlagService(db=None)
    seen = []
    original = service._match_targeting_rule

    def counting(evaluated, *args, **kwargs):
        seen.append(evaluated.key)
        return original(evaluated, *args, **kwargs)

    monkeypatch.setattr(service, "_match_targeting_rule", counting)
    assert evaluate(a, prerequisites=lists, service=service)["enabled"] is True
    assert sorted(seen) == ["a", "b", "c", "d"]


# ---------------------------------------------------------------------------
# Who reads the graph
# ---------------------------------------------------------------------------


def test_with_a_database_and_no_graph_the_evaluation_reads_one(monkeypatch):
    read = []

    def reading(db, evaluated, environment):
        read.append((evaluated.key, environment))
        return PrerequisiteGraph({}, {})

    monkeypatch.setattr(ffs, "prerequisite_graph", reading)
    dependent = flag("dependent")
    service = ffs.FeatureFlagService(db=MagicMock())
    service.evaluate_flag_detailed(dependent, "user-1", None)
    service.evaluate_flag_detailed(FlagInEnvironment(dependent, None, "staging"), "u")
    assert read == [("dependent", "production"), ("dependent", "staging")]
    # Given one, or with no database, nothing is read.
    service.evaluate_flag_detailed(
        dependent, "u", prerequisites=PrerequisiteGraph({}, {})
    )
    ffs.FeatureFlagService(db=None).evaluate_flag_detailed(dependent, "u")
    assert len(read) == 2


@pytest.mark.regression
def test_edges_that_cannot_be_read_fail_the_evaluation_and_record_nothing(
    monkeypatch, metrics
):
    class Unreadable(Exception):
        pass

    def failing(db, evaluated, environment):
        raise Unreadable()

    monkeypatch.setattr(ffs, "prerequisite_graph", failing)
    service = ffs.FeatureFlagService(db=MagicMock())
    with pytest.raises(Unreadable):
        service.evaluate_flag_detailed(flag("dependent"), "user-1", None)
    metrics.record_flag_evaluation.assert_not_called()
    metrics.log_error.assert_not_called()


def test_the_bulk_call_reads_every_list_once_and_passes_it(monkeypatch):
    gate = flag("gate", rollout=0)
    dependent = flag("dependent")
    flags = [dependent, gate]
    monkeypatch.setattr(ffs, "flags_on_in", lambda db, environment: flags)
    reads = []

    def all_lists(db, served):
        reads.append([f.key for f in served])
        return graph({dependent: [on(gate)]}, *served)

    monkeypatch.setattr(ffs, "prerequisites_of", all_lists)
    monkeypatch.setattr(
        ffs, "prerequisite_graph", MagicMock(side_effect=AssertionError("per flag"))
    )
    service = ffs.FeatureFlagService(db=MagicMock())
    assert service.get_user_flags("user-1") == {"dependent": False, "gate": False}
    assert reads == [["dependent", "gate"]]


# ---------------------------------------------------------------------------
# The ruleset and the stale-flag advice
# ---------------------------------------------------------------------------


@pytest.mark.regression
def test_an_active_flag_with_prerequisites_is_a_remote_entry():
    """Exactly the remote entry; inactive and archived, the entry it would be
    without them; and the document of flags with none is the same bytes."""
    plain = flag("plain", rollout=30)
    valued = flag(
        "valued", value_type="string", on_value="on-copy", off_value="off-copy"
    )
    assert build_flag_entry(plain, True) == {
        "key": "plain",
        "active": True,
        "evaluation": "remote",
    }
    assert build_flag_entry(valued, True) == {
        "key": "valued",
        "active": True,
        "evaluation": "remote",
    }
    for status in (FeatureFlagStatus.INACTIVE, FeatureFlagStatus.ARCHIVED):
        for each in (
            flag("p", status=status),
            flag("v", status=status, value_type="string", on_value="a", off_value="b"),
        ):
            assert build_flag_entry(each, True) == build_flag_entry(each)
    assert build_ruleset([plain, valued], frozenset()) == build_ruleset([plain, valued])
    assert build_ruleset([plain], {plain.id})["flags"] == [
        {"key": "plain", "active": True, "evaluation": "remote"}
    ]


def test_a_flag_with_prerequisites_is_never_on_for_everyone():
    from datetime import datetime, timedelta, timezone

    now = datetime(2030, 1, 1, tzinfo=timezone.utc)
    old = stale_flags.naive_utc(now) - timedelta(days=400)
    on_for_all = flag("on-for-all", created_at=old, updated_at=old)
    off_for_all = flag("off-for-all", rollout=0, created_at=old, updated_at=old)
    reasons = stale_flags.classify(
        [on_for_all, off_for_all],
        now=now,
        days=30,
        evaluations_seen=False,
        evaluated_ids=(),
        active_schedule_ids=(),
        with_prerequisites_ids={on_for_all.id, off_for_all.id},
    )
    assert reasons == {on_for_all.id: [], off_for_all.id: ["off_for_everyone"]}
    without = stale_flags.classify(
        [on_for_all],
        now=now,
        days=30,
        evaluations_seen=False,
        evaluated_ids=(),
        active_schedule_ids=(),
    )
    assert without == {on_for_all.id: ["on_for_everyone"]}
