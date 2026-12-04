"""Flag prerequisites (#2014): the limits, the graph check, and when a
requirement is met. Pure: no database and no request.

A flag's prerequisites are the flags it requires (``flag_prerequisites``,
``backend/app/models/flag_prerequisite.py``). A graph here is a mapping from
each flag to the flags its stored list requires; flags are any hashable id.

* :data:`MAX_PREREQUISITES`: entries in one flag's list.
* :data:`MAX_DEPTH`: links in the longest chain through a flag. A requires B,
  B requires C, C requires D is three links and allowed; one more is not.
* :data:`MAX_REACH`: distinct flags one flag reaches through prerequisites,
  directly or through other flags.

:func:`check_graph` answers whether replacing one flag's list keeps every
limit and makes no cycle. :func:`requirement_met` answers whether one
requirement is met by what the prerequisite answers for a user.

Evaluation reads a :class:`PrerequisiteGraph`: each flag's requirements, and
what the caller's environment serves for each flag they name. Before it
follows a flag's requirements it asks :func:`evaluation_problem`, which finds
a cycle, a chain longer than :data:`MAX_DEPTH` links or more than
:data:`MAX_REACH` flags reached anywhere below the flag: none can be stored
through the API, so only a direct database write leaves one, and the flag then
answers ``error``. ``PUT /api/v1/feature-flags/{flag_id}/prerequisites`` is the
one writer of the table, and it calls :func:`check_graph` on the proposed list
before it stores it.
"""

from __future__ import annotations

import dataclasses
import functools
from collections import deque
from typing import Any, Dict, Hashable, Iterable, List, Mapping, Optional, Set, Tuple

from backend.app.core.flag_values import values_equal

MAX_PREREQUISITES = 10
MAX_DEPTH = 3
MAX_REACH = 20

#: The two kinds of requirement, as ``flag_prerequisites.requirement`` stores
#: them: the prerequisite is on, or it serves ``required_value``.
ON = "on"
VALUE = "value"

#: What :func:`check_graph` can find, in the order it looks.
ITSELF = "itself"
CYCLE = "cycle"
DEPTH = "depth"
REACH = "reach"

Graph = Mapping[Hashable, Iterable[Hashable]]


@dataclasses.dataclass(frozen=True)
class GraphProblem:
    """Why a list cannot be stored.

    ``path`` is, for :data:`ITSELF` and :data:`CYCLE`, the flags of the cycle
    from the flag back to itself; for :data:`DEPTH`, the longest chain through
    the flag; for :data:`REACH`, the one flag that would reach more than
    :data:`MAX_REACH` flags. ``reached`` is that flag's count, for
    :data:`REACH` only.
    """

    kind: str
    path: Tuple[Hashable, ...]
    reached: Optional[int] = None


def _replaced(graph: Graph, flag: Hashable, proposed: Iterable[Hashable]) -> Dict:
    edges = {node: list(required) for node, required in graph.items()}
    edges[flag] = list(proposed)
    return edges


def _reversed(edges: Mapping[Hashable, List[Hashable]]) -> Dict:
    required_by: Dict[Hashable, List[Hashable]] = {}
    for node, required in edges.items():
        for prerequisite in required:
            required_by.setdefault(prerequisite, []).append(node)
    return required_by


def _path_back(edges: Mapping, flag: Hashable) -> Optional[Tuple[Hashable, ...]]:
    """The shortest path from *flag* through its list back to *flag*, if
    there is one. Each flag is visited once: a flag reached twice (a diamond)
    is not a cycle."""
    parent: Dict[Hashable, Hashable] = {}
    queue = deque()
    for prerequisite in edges.get(flag, ()):
        if prerequisite not in parent:
            parent[prerequisite] = flag
            queue.append(prerequisite)
    while queue:
        node = queue.popleft()
        if node == flag:
            path = [flag]
            step = parent[flag]
            while step != flag:
                path.append(step)
                step = parent[step]
            path.append(flag)
            return tuple(reversed(path))
        for prerequisite in edges.get(node, ()):
            if prerequisite not in parent:
                parent[prerequisite] = node
                queue.append(prerequisite)
    return None


def _longest(edges: Mapping, start: Hashable, budget: int) -> Tuple[Hashable, ...]:
    """The longest chain from *start* along *edges*, as flags, cut at
    *budget* links: enough to tell a chain that is too long, and finite on any
    graph, a cycle written straight into the database included."""
    memo: Dict[Tuple[Hashable, int], Tuple[Hashable, ...]] = {}

    def walk(node: Hashable, left: int) -> Tuple[Hashable, ...]:
        if left == 0:
            return (node,)
        key = (node, left)
        if key not in memo:
            best: Tuple[Hashable, ...] = ()
            for following in edges.get(node, ()):
                chain = walk(following, left - 1)
                if len(chain) > len(best):
                    best = chain
            memo[key] = (node, *best)
        return memo[key]

    return walk(start, budget)


def _reach(edges: Mapping, start: Hashable) -> Set[Hashable]:
    """Every flag *start* reaches, itself left out."""
    seen: Set[Hashable] = set()
    queue = deque(edges.get(start, ()))
    while queue:
        node = queue.popleft()
        if node in seen or node == start:
            continue
        seen.add(node)
        queue.extend(edges.get(node, ()))
    return seen


def check_graph(
    graph: Graph, flag: Hashable, proposed: Iterable[Hashable]
) -> Optional[GraphProblem]:
    """What storing *proposed* as *flag*'s list would break, or None.

    It looks, in order, for *flag* in its own list; a cycle through *flag*;
    a chain through *flag* longer than :data:`MAX_DEPTH` links, counting the
    flags that require *flag* as well as the ones it requires; and *flag* or
    any flag that requires it, directly or not, reaching more than
    :data:`MAX_REACH` flags. Chains and reach elsewhere in *graph* are not
    changed by this list, so they are not judged.
    """
    proposed = list(proposed)
    if flag in proposed:
        return GraphProblem(ITSELF, (flag, flag))
    edges = _replaced(graph, flag, proposed)
    cycle = _path_back(edges, flag)
    if cycle is not None:
        return GraphProblem(CYCLE, cycle)

    required_by = _reversed(edges)
    budget = MAX_DEPTH + 1
    up = _longest(required_by, flag, budget)
    down = _longest(edges, flag, budget)
    chain = (*reversed(up), *down[1:])
    if len(chain) - 1 > MAX_DEPTH:
        return GraphProblem(DEPTH, chain)

    for node in (flag, *sorted(_reach(required_by, flag), key=repr)):
        reached = len(_reach(edges, node))
        if reached > MAX_REACH:
            return GraphProblem(REACH, (node,), reached)
    return None


def requirement_met(
    requirement: str, required_value: Any, enabled: bool, served: Any
) -> bool:
    """Whether one requirement is met by what its prerequisite answers for a
    user: whether it is ``enabled`` for that user, and the value it serves.

    ``on`` is met when the prerequisite is enabled. ``value`` is met only when
    the prerequisite is enabled AND serves ``required_value``, compared as
    PostgreSQL's ``jsonb`` compares (``3`` equals ``3.0``; ``true`` is not
    ``1``): a prerequisite that is off serves its off value, and that value
    never meets a requirement, so a flag that is archived, turned off or
    rolled back keeps the flags that require it off.
    """
    if requirement == ON:
        return enabled is True
    if requirement == VALUE:
        return enabled is True and values_equal(served, required_value)
    raise ValueError(f"unknown requirement {requirement!r}")


# ---------------------------------------------------------------------------
# What evaluation reads
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Requirement:
    """One entry of a flag's list: the flag it requires (``prerequisite``, an
    id) and what it requires of it (:data:`ON`, or :data:`VALUE` with
    ``required_value``)."""

    prerequisite: Hashable
    requirement: str
    required_value: Any = None


@dataclasses.dataclass(frozen=True)
class PrerequisiteGraph:
    """What evaluating flags against their prerequisites reads, read once.

    ``requirements`` maps a flag's id to its list; a flag that is not in it
    requires nothing. ``served`` maps the id of a flag that is required to
    what the caller's environment serves for it (the flag row in production,
    its view in another environment); a flag that is not in it is off there,
    so no requirement on it is met.
    """

    requirements: Mapping[Hashable, Tuple[Requirement, ...]]
    served: Mapping[Hashable, Any]

    @functools.cached_property
    def edges(self) -> Dict[Hashable, List[Hashable]]:
        """Each flag's list as the ids it requires, worked out once."""
        return {
            flag: [entry.prerequisite for entry in entries]
            for flag, entries in self.requirements.items()
        }


#: The graph of a deployment where no flag requires another.
NO_PREREQUISITES = PrerequisiteGraph(requirements={}, served={})


def _cycle_below(edges: Mapping, start: Hashable) -> Optional[Tuple[Hashable, ...]]:
    """A cycle among the flags *start* reaches, *start* included, as the
    flags around it, or None. Iterative: each flag is entered once."""
    entered: Set[Hashable] = {start}
    finished: Set[Hashable] = set()
    path = [start]
    stack = [iter(edges.get(start, ()))]
    while stack:
        for following in stack[-1]:
            if following in finished:
                continue
            if following in entered:
                return (*path[path.index(following) :], following)
            entered.add(following)
            path.append(following)
            stack.append(iter(edges.get(following, ())))
            break
        else:
            finished.add(path.pop())
            stack.pop()
    return None


def evaluation_problem(graph: Graph, flag: Hashable) -> Optional[GraphProblem]:
    """Why *flag*'s prerequisites cannot be followed in *graph*, or None.

    It looks, in order, for a cycle anywhere among the flags *flag* reaches
    (not only one through *flag*), a chain from *flag* longer than
    :data:`MAX_DEPTH` links, and more than :data:`MAX_REACH` flags reached.
    The API stores none of these, so only a direct database write leaves one;
    the graph may be cut short where reading it found one, and what is left
    still shows it.
    """
    cycle = _cycle_below(graph, flag)
    if cycle is not None:
        return GraphProblem(CYCLE, cycle)
    chain = _longest(graph, flag, MAX_DEPTH + 1)
    if len(chain) - 1 > MAX_DEPTH:
        return GraphProblem(DEPTH, chain)
    reached = len(_reach(graph, flag))
    if reached > MAX_REACH:
        return GraphProblem(REACH, (flag,), reached)
    return None
