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

Nothing calls these yet.
"""

from __future__ import annotations

import dataclasses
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
