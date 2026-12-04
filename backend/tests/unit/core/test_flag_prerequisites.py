"""``backend.app.core.flag_prerequisites`` (#2014): the limits, the graph
check and when a requirement is met.

* A flag in its own list, and a cycle through the flag of any length, are
  refused, with the path; a diamond is not a cycle.
* A chain of three links through the flag is allowed and one more link is
  refused, counting the flags that require it as well as the ones it
  requires.
* No flag reaches more than twenty flags: the flag itself, or any flag that
  requires it, directly or not.
* A cycle already stored elsewhere (only a direct database write can store
  one) does not stop the check from answering.
* ``on`` is met when the prerequisite is enabled; a value only when it is
  enabled and serves that value, so the off value never meets one.
"""

from __future__ import annotations

import pytest

from backend.app.core import flag_prerequisites as fp
from backend.app.core.flag_prerequisites import (
    CYCLE,
    DEPTH,
    ITSELF,
    REACH,
    check_graph,
    requirement_met,
)

pytestmark = [pytest.mark.unit]


def test_the_limits():
    assert (fp.MAX_PREREQUISITES, fp.MAX_DEPTH, fp.MAX_REACH) == (10, 3, 20)
    assert (fp.ON, fp.VALUE) == ("on", "value")


# ---------------------------------------------------------------------------
# Cycles
# ---------------------------------------------------------------------------
def test_a_flag_in_its_own_list_is_refused():
    problem = check_graph({}, "a", ["b", "a"])
    assert (problem.kind, problem.path) == (ITSELF, ("a", "a"))


@pytest.mark.parametrize(
    "graph, proposed, path",
    [
        ({"b": ["a"]}, ["b"], ("a", "b", "a")),
        ({"b": ["c"], "c": ["a"]}, ["b"], ("a", "b", "c", "a")),
        # The cycle is found through the second entry of the list too.
        ({"c": ["d"], "d": ["a"]}, ["b", "c"], ("a", "c", "d", "a")),
    ],
)
def test_a_cycle_through_the_flag_is_refused_with_its_path(graph, proposed, path):
    problem = check_graph(graph, "a", proposed)
    assert (problem.kind, problem.path) == (CYCLE, path)


def test_a_diamond_is_not_a_cycle():
    """a requires b and c, both require d: d is reached twice, and that is
    allowed."""
    assert check_graph({"b": ["d"], "c": ["d"]}, "a", ["b", "c"]) is None


def test_a_cycle_stored_elsewhere_does_not_stop_the_check():
    """x and y require each other (only a direct write can store that); a
    list for a that does not reach them is judged and allowed, and one that
    reaches them is judged too, without looping."""
    stored = {"x": ["y"], "y": ["x"]}
    assert check_graph(stored, "a", ["b"]) is None
    problem = check_graph(stored, "a", ["x"])
    assert problem is not None and problem.kind == DEPTH


def test_replacing_a_list_drops_the_old_one():
    """The stored list of the flag is replaced, not added to: a requires b,
    and b may then require a once a's list no longer names b."""
    stored = {"a": ["b"]}
    assert check_graph(stored, "a", []) is None
    assert check_graph({"a": []}, "b", ["a"]) is None
    assert check_graph(stored, "b", ["a"]).kind == CYCLE


# ---------------------------------------------------------------------------
# Depth
# ---------------------------------------------------------------------------
def test_three_links_are_allowed_and_a_fourth_is_refused():
    assert check_graph({"b": ["c"], "c": ["d"]}, "a", ["b"]) is None
    problem = check_graph({"b": ["c"], "c": ["d"], "d": ["e"]}, "a", ["b"])
    assert (problem.kind, problem.path) == (DEPTH, ("a", "b", "c", "d", "e"))


def test_the_flags_that_require_the_flag_count_towards_the_depth():
    """x requires a; a requires b, b requires c (stored). Giving c a
    prerequisite d makes x, a, b, c, d: four links."""
    stored = {"x": ["a"], "a": ["b"], "b": ["c"]}
    assert check_graph(stored, "c", []) is None
    problem = check_graph(stored, "c", ["d"])
    assert (problem.kind, problem.path) == (DEPTH, ("x", "a", "b", "c", "d"))


def test_the_depth_is_the_longest_chain_not_the_shortest():
    """a requires b and c; c leads on three more links."""
    stored = {"c": ["d"], "d": ["e"], "e": ["f"]}
    assert check_graph(stored, "a", ["b"]) is None
    problem = check_graph(stored, "a", ["b", "c"])
    assert problem.kind == DEPTH and problem.path == ("a", "c", "d", "e", "f")


# ---------------------------------------------------------------------------
# Reach
# ---------------------------------------------------------------------------
def _fan(prefix: str, count: int) -> list[str]:
    return [f"{prefix}{n}" for n in range(count)]


def test_twenty_flags_reached_are_allowed_and_twenty_one_are_refused():
    """Ten direct prerequisites, ten of them with one more each: 20 flags,
    then 21."""
    direct = _fan("p", 10)
    stored = {p: [f"{p}-next"] for p in direct}
    assert check_graph(stored, "a", direct) is None
    stored["p0"] = ["p0-next", "p0-more"]
    problem = check_graph(stored, "a", direct)
    assert (problem.kind, problem.path, problem.reached) == (REACH, ("a",), 21)


def test_a_flag_that_requires_the_flag_may_not_reach_more_than_twenty():
    """x requires a and ten other flags. a may take ten prerequisites alone,
    but x then reaches 21: refused, naming x."""
    others = _fan("o", 10)
    stored = {"x": ["a", *others]}
    assert check_graph(stored, "a", _fan("p", 9)) is None
    problem = check_graph(stored, "a", _fan("p", 10))
    assert (problem.kind, problem.path, problem.reached) == (REACH, ("x",), 21)


def test_the_checks_come_in_their_order():
    """A list that is both a cycle and too deep is reported as the cycle."""
    stored = {"b": ["c"], "c": ["d"], "d": ["a"]}
    assert check_graph(stored, "a", ["b"]).kind == CYCLE


# ---------------------------------------------------------------------------
# requirement_met
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "requirement, required, enabled, served, met",
    [
        ("on", None, True, True, True),
        ("on", None, False, False, False),
        # A string flag on for the user serves its on value.
        ("on", None, True, "blue", True),
        ("value", "blue", True, "blue", True),
        ("value", "blue", True, "red", False),
        # jsonb equality: 3 equals 3.0, true is not 1.
        ("value", 3, True, 3.0, True),
        ("value", 1, True, True, False),
        ("value", {"a": [1]}, True, {"a": [1.0]}, True),
    ],
)
def test_a_requirement_is_met_by_what_the_prerequisite_answers(
    requirement, required, enabled, served, met
):
    assert requirement_met(requirement, required, enabled, served) is met


@pytest.mark.regression
def test_the_off_value_never_meets_a_value_requirement():
    """A prerequisite that is off (archived, turned off, rolled back) serves
    its off value. Requiring exactly that value must not turn the flag on."""
    assert requirement_met("value", "off-blue", False, "off-blue") is False
    assert requirement_met("value", 0, False, 0) is False


def test_an_unknown_requirement_is_an_error():
    with pytest.raises(ValueError):
        requirement_met("maybe", None, True, True)


# ---------------------------------------------------------------------------
# What evaluation follows
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "graph, kind",
    [
        # Through the flag, and only below it: both stop the evaluation.
        ({"a": ["b"], "b": ["a"]}, CYCLE),
        ({"a": ["b"], "b": ["c"], "c": ["b"]}, CYCLE),
        ({"a": ["a"]}, CYCLE),
        ({"a": ["b"], "b": ["c"], "c": ["d"], "d": ["e"]}, DEPTH),
        ({"a": [f"f{n}" for n in range(21)]}, REACH),
        ({"a": ["b"], "b": [f"f{n}" for n in range(20)]}, REACH),
    ],
)
def test_evaluation_stops_at_what_no_route_can_store(graph, kind):
    problem = fp.evaluation_problem(graph, "a")
    assert problem is not None and problem.kind == kind


@pytest.mark.parametrize(
    "graph",
    [
        {},
        {"a": ["b", "c"], "b": ["d"], "c": ["d"]},
        {"a": ["b"], "b": ["c"], "c": ["d"]},
        {"a": [f"f{n}" for n in range(20)]},
        # A cycle elsewhere, which the flag does not reach.
        {"a": ["b"], "x": ["y"], "y": ["x"]},
    ],
)
def test_evaluation_follows_what_a_route_can_store(graph):
    assert fp.evaluation_problem(graph, "a") is None


def test_the_graph_lists_each_flags_ids():
    graph = fp.PrerequisiteGraph(
        requirements={
            "a": (fp.Requirement("b", fp.ON), fp.Requirement("c", fp.VALUE, "x"))
        },
        served={},
    )
    assert graph.edges == {"a": ["b", "c"]}
    assert graph.edges is graph.edges
    assert fp.NO_PREREQUISITES.edges == {}
