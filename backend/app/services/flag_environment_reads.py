"""
What each flag environment serves, read from the database (#2011).

Production is the flag row itself, so every function here returns production's
answer from the flag rows alone and reads nothing else. Staging and
development are read from ``flag_environment_settings``: one query for one
flag or for every flag, never one per flag. This is the one module the key
routes' read path reads that table through, and
:func:`backend.app.core.flag_environments.flag_in_environment` decides what a
flag row and its side row (or none) serve.

It also reads ``flag_prerequisites`` (#2014), the flags each flag requires:
what evaluation needs to follow them in the caller's environment (one more
statement for a flag that requires nothing), and which flags have any.
"""

from __future__ import annotations

from typing import Any, Collection, Dict, FrozenSet, List, Optional, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.core.flag_environments import PRODUCTION, flag_in_environment
from backend.app.core.flag_prerequisites import (
    MAX_DEPTH,
    MAX_REACH,
    PrerequisiteGraph,
    Requirement,
    evaluation_problem,
)
from backend.app.models.feature_flag import (
    FeatureFlag,
    FeatureFlagStatus,
    FlagEnvironmentSetting,
)
from backend.app.models.flag_prerequisite import FlagPrerequisite


def served_flag(db: Session, flag: FeatureFlag, environment: str) -> Any:
    """What *environment* serves for *flag*: the row itself in production (no
    query), otherwise its view there, after one query for its side row."""
    if environment == PRODUCTION:
        return flag
    setting = (
        db.query(FlagEnvironmentSetting)
        .filter(
            FlagEnvironmentSetting.feature_flag_id == flag.id,
            FlagEnvironmentSetting.environment == environment,
        )
        .first()
    )
    return flag_in_environment(flag, setting, environment)


def served_flags(
    db: Session, flags: Sequence[FeatureFlag], environment: str
) -> Sequence[Any]:
    """What *environment* serves for each of *flags*, in their order: the rows
    themselves in production (no query), otherwise their views there, after
    one query for the environment's side rows."""
    if environment == PRODUCTION:
        return flags
    side_rows = {
        setting.feature_flag_id: setting
        for setting in db.query(FlagEnvironmentSetting)
        .filter(FlagEnvironmentSetting.environment == environment)
        .all()
    }
    return [
        flag_in_environment(flag, side_rows.get(flag.id), environment) for flag in flags
    ]


def flags_on_in(db: Session, environment: str) -> List[Any]:
    """The flags that are on in *environment*, in one query: production's
    ACTIVE flag rows, otherwise the views of the flags whose side row there is
    active and whose flag row is not archived."""
    if environment == PRODUCTION:
        return (
            db.query(FeatureFlag)
            .filter(FeatureFlag.status == FeatureFlagStatus.ACTIVE.value)
            .all()
        )
    rows = (
        db.query(FeatureFlag, FlagEnvironmentSetting)
        .join(
            FlagEnvironmentSetting,
            FlagEnvironmentSetting.feature_flag_id == FeatureFlag.id,
        )
        .filter(
            FlagEnvironmentSetting.environment == environment,
            FlagEnvironmentSetting.is_active.is_(True),
        )
        .all()
    )
    views = [flag_in_environment(flag, setting, environment) for flag, setting in rows]
    # An archived flag row wins over an active side row.
    return [view for view in views if view.status == FeatureFlagStatus.ACTIVE]


# ---------------------------------------------------------------------------
# Flag prerequisites (#2014)
# ---------------------------------------------------------------------------

_REQUIREMENT_COLUMNS = (
    FlagPrerequisite.feature_flag_id,
    FlagPrerequisite.prerequisite_flag_id,
    FlagPrerequisite.requirement,
    FlagPrerequisite.required_value,
)


def _requirements(rows) -> Dict[Any, List[Requirement]]:
    found: Dict[Any, List[Requirement]] = {}
    for flag_id, prerequisite_id, requirement, required_value in rows:
        found.setdefault(flag_id, []).append(
            Requirement(prerequisite_id, requirement, required_value)
        )
    return found


def _served_by_id(db: Session, ids: Collection[Any], environment: str) -> Dict:
    """What *environment* serves for each flag of *ids* that exists: one query
    for the flag rows, and outside production one for their side rows."""
    flags = db.query(FeatureFlag).filter(FeatureFlag.id.in_(list(ids))).all()
    if environment == PRODUCTION:
        return {flag.id: flag for flag in flags}
    side_rows = {
        setting.feature_flag_id: setting
        for setting in db.query(FlagEnvironmentSetting)
        .filter(
            FlagEnvironmentSetting.environment == environment,
            FlagEnvironmentSetting.feature_flag_id.in_([flag.id for flag in flags]),
        )
        .all()
    }
    return {
        flag.id: flag_in_environment(flag, side_rows.get(flag.id), environment)
        for flag in flags
    }


def prerequisite_graph(db: Session, flag: Any, environment: str) -> PrerequisiteGraph:
    """What evaluating *flag* in *environment* reads of its prerequisites.

    Breadth first, one statement per level: the flag's own list first (for a
    flag that requires nothing, the only statement), then the lists of the
    flags it requires, and so on. It stops when no new flag is found, after
    the lists of the flags :data:`MAX_DEPTH` links away, or once more than
    :data:`MAX_REACH` flags are found: what it has read then shows the
    problem (:func:`~backend.app.core.flag_prerequisites.evaluation_problem`).
    Otherwise it reads what *environment* serves for every flag found, in one
    query (two outside production), in the same environment as *flag*.
    A database error is raised, never caught: a flag is not served without its
    prerequisites.
    """
    found = {flag.id}
    level = [flag.id]
    requirements: Dict[Any, List[Requirement]] = {}
    for _ in range(MAX_DEPTH + 1):
        rows = db.execute(
            select(*_REQUIREMENT_COLUMNS).where(
                FlagPrerequisite.feature_flag_id.in_(level)
            )
        ).all()
        read = _requirements(rows)
        requirements.update(read)
        level = []
        for entries in read.values():
            for entry in entries:
                if entry.prerequisite not in found:
                    found.add(entry.prerequisite)
                    level.append(entry.prerequisite)
        if not level or len(found) - 1 > MAX_REACH:
            break
    graph = PrerequisiteGraph(
        requirements={key: tuple(value) for key, value in requirements.items()},
        served={},
    )
    required = found - {flag.id}
    if not required or evaluation_problem(graph.edges, flag.id) is not None:
        return graph
    return PrerequisiteGraph(
        requirements=graph.requirements,
        served=_served_by_id(db, required, environment),
    )


def prerequisites_of(db: Session, flags: Sequence[Any]) -> PrerequisiteGraph:
    """What evaluating *flags* reads of their prerequisites, when *flags* are
    every flag that is on in the caller's environment (:func:`flags_on_in`):
    every list, in one statement, whatever the number of flags. A flag that
    is required and not among *flags* is off there."""
    rows = db.execute(select(*_REQUIREMENT_COLUMNS)).all()
    return PrerequisiteGraph(
        requirements={key: tuple(value) for key, value in _requirements(rows).items()},
        served={flag.id: flag for flag in flags},
    )


def flags_with_prerequisites(
    db: Session, ids: Optional[Collection[Any]] = None
) -> FrozenSet[Any]:
    """The ids of the flags that require another flag, of *ids* (every flag
    when None), in one statement."""
    statement = select(FlagPrerequisite.feature_flag_id).distinct()
    if ids is not None:
        statement = statement.where(FlagPrerequisite.feature_flag_id.in_(list(ids)))
    return frozenset(row[0] for row in db.execute(statement))
