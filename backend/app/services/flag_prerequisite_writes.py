"""Setting a flag's prerequisites (#2014, beta), and what deleting a flag
reads of them.

:func:`replace_prerequisites` is the one writer of ``flag_prerequisites``
(``PUT /api/v1/feature-flags/{flag_id}/prerequisites``). Besides it, only the
database removes rows: a flag's own rows go with it (``ON DELETE CASCADE``),
and deleting a flag another flag requires is refused (``ON DELETE
RESTRICT``), which the delete route answers with :func:`flag_is_prerequisite`.

A write is one transaction, in this order:

1. ``pg_advisory_xact_lock`` on :data:`WRITE_LOCK`, before any row lock: each
   write waits for the one before it, so two writes cannot close a cycle or
   pass a limit between them;
2. :func:`~backend.app.services.flag_environment_service.lock_flag`: the flag's
   row, ``FOR NO KEY UPDATE``, so another change of the flag waits, while a
   row that only refers to it (a metric, another flag's requirement) does not;
3. the flags the keys name, ``FOR KEY SHARE``: none of them can be deleted
   until the write commits, and each entry is checked against its flag
   (:func:`entry_errors`);
4. every stored list, and
   :func:`~backend.app.core.flag_prerequisites.check_graph` on the new one;
5. the flag's rows replaced, its ``updated_at`` moved, and one
   ``feature_flag_update`` audit entry, written by the route's ``record`` in
   the same commit: the keys required before and after, and
   ``changed_fields`` naming ``prerequisites`` (the values required are flag
   values, which an entry never stores). A list equal to the stored one
   writes nothing.

Rows are stored by flag id; every key in an answer or a refusal is read from
the database, never copied from the request.
"""

from __future__ import annotations

import dataclasses
import json
from datetime import datetime
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.core.flag_environments import FLAG_ENVIRONMENTS, flag_in_environment
from backend.app.core.flag_prerequisites import (
    CYCLE,
    DEPTH,
    ITSELF,
    MAX_DEPTH,
    MAX_REACH,
    ON,
    VALUE,
    GraphProblem,
    check_graph,
)
from backend.app.core.flag_values import (
    BOOLEAN,
    flag_value_type,
    rule_value_places,
    value_error,
    values_equal,
)
from backend.app.models.feature_flag import (
    FeatureFlag,
    FlagEnvironmentSetting,
    flag_status_name,
)
from backend.app.models.flag_prerequisite import FlagPrerequisite
from backend.app.services.audit_service import audit_changes
from backend.app.services.flag_environment_service import lock_flag

#: The advisory lock every prerequisite write takes first.
WRITE_LOCK = "flag_prerequisites"

#: PostgreSQL's ``foreign_key_violation``.
FOREIGN_KEY_VIOLATION = "23503"

#: The 409 ``code`` for deleting a flag that other flags require. Permanent
#: from the release that ships it: clients may key on it.
FLAG_IS_PREREQUISITE = "flag_is_prerequisite"

# The fixed sentences of a refusal. None repeats a key that was sent: a key
# in a sentence is read from the database.
LISTED_TWICE = "listed twice"
NO_SUCH_FLAG = "no flag has this key"
ITSELF_REFUSED = "a flag cannot be its own prerequisite"
BOOLEAN_TAKES_ON = 'a boolean flag can only be required to be on: send "is": "on"'
OFF_VALUE_REFUSED = (
    "this is the flag's off value, which it serves while it is off, so it "
    'cannot be required: send "is": "on" or a value it serves while it is on'
)
NOT_SERVED = "the flag does not serve this value in any environment now"


@dataclasses.dataclass(frozen=True)
class WriteOutcome:
    """What :func:`replace_prerequisites` did. Exactly one is set:

    * ``answer``: stored (or equal to what was stored), the route's answer;
    * ``refused``: 422, the entries that cannot be stored, each
      ``(place, type, message)`` with *place* the path under the body;
    * ``conflict``: 409, the answer's ``detail``: a cycle, or the depth or
      reach limit passed;
    * ``gone``: no flag has the id any more (deleted before the lock).
    """

    answer: Optional[Dict[str, Any]] = None
    refused: Optional[List[Tuple[Tuple[Any, ...], str, str]]] = None
    conflict: Optional[Dict[str, Any]] = None
    gone: bool = False


@dataclasses.dataclass(frozen=True)
class SentPrerequisite:
    """One entry of a request: the key of the flag required, and
    :data:`~backend.app.core.flag_prerequisites.ON`, or
    :data:`~backend.app.core.flag_prerequisites.VALUE` with ``value``."""

    key: str
    requirement: str
    value: Any = None


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


def entry(key: str, requirement: str, required_value: Any) -> Dict[str, Any]:
    """One entry as an answer and the audit entry spell it."""
    if requirement == ON:
        return {"key": key, "is": ON}
    return {"key": key, "value": required_value}


#: Keys in the order of their characters' codes, whatever the database's
#: collation: Python's ``sorted`` order for keys of ``[a-z0-9_-]``, so a list
#: read back equals one sorted here (a collation that ignores punctuation, as
#: glibc's en_US.UTF-8 does, puts ``new-ui`` after ``newsletter``).
BY_KEY = FeatureFlag.key.collate("C")


def stored_prerequisites(db: Session, flag_id: Any) -> List[Dict[str, Any]]:
    """The flag's list as stored, by the keys of the flags it requires."""
    rows = db.execute(
        select(
            FeatureFlag.key,
            FlagPrerequisite.requirement,
            FlagPrerequisite.required_value,
        )
        .join(FeatureFlag, FeatureFlag.id == FlagPrerequisite.prerequisite_flag_id)
        .where(FlagPrerequisite.feature_flag_id == flag_id)
        .order_by(BY_KEY)
    ).all()
    return [entry(*row) for row in rows]


def dependents(db: Session, flag_id: Any) -> List[FeatureFlag]:
    """The flags that require *flag_id*, by key (:data:`BY_KEY`)."""
    return (
        db.query(FeatureFlag)
        .join(FlagPrerequisite, FlagPrerequisite.feature_flag_id == FeatureFlag.id)
        .filter(FlagPrerequisite.prerequisite_flag_id == flag_id)
        .order_by(BY_KEY)
        .all()
    )


def prerequisites_answer(db: Session, flag_id: Any) -> Dict[str, Any]:
    """The answer of ``GET`` and ``PUT …/prerequisites``."""
    return {
        "prerequisites": stored_prerequisites(db, flag_id),
        "required_by": [flag.key for flag in dependents(db, flag_id)],
    }


def _on_in(db: Session, flags: Sequence[FeatureFlag]) -> Dict[Any, List[str]]:
    """The environments each of *flags* is on in now, in one query."""
    side_rows = {
        (row.feature_flag_id, row.environment): row
        for row in db.query(FlagEnvironmentSetting).filter(
            FlagEnvironmentSetting.feature_flag_id.in_([flag.id for flag in flags])
        )
    }
    return {
        flag.id: [
            environment
            for environment in FLAG_ENVIRONMENTS
            if flag_status_name(
                flag_in_environment(
                    flag, side_rows.get((flag.id, environment)), environment
                ).status
            )
            == "ACTIVE"
        ]
        for flag in flags
    }


def flag_is_prerequisite(
    db: Session, flag_id: Any, *, refused: bool = False
) -> Optional[Dict[str, Any]]:
    """The 409 ``detail`` for deleting a flag that other flags require, or
    None when none does. Each flag is ``{id, key, name, environments}``, by
    key; ``environments`` are the ones it is on in now.

    *refused*: the database has just refused the delete, so the detail is
    returned even if the requirement has been removed since (an empty list)."""
    flags = dependents(db, flag_id)
    if not flags and not refused:
        return None
    on_in = _on_in(db, flags) if flags else {}
    count = len(flags)
    named = f"{count} flag{'s' if count != 1 else ''}" if flags else "another flag"
    return {
        "code": FLAG_IS_PREREQUISITE,
        "message": (
            f"This flag is a prerequisite of {named}. "
            "Remove it from their prerequisites first."
        ),
        "feature_flags": [
            {
                "id": str(flag.id),
                "key": flag.key,
                "name": flag.name,
                "environments": on_in[flag.id],
            }
            for flag in flags
        ],
    }


def is_prerequisite_violation(error: IntegrityError) -> bool:
    """Whether *error* is the database refusing to delete a flag another flag
    requires (``ON DELETE RESTRICT`` on ``flag_prerequisites``)."""
    original = getattr(error, "orig", None)
    diag = getattr(original, "diag", None)
    return (
        getattr(original, "pgcode", None) == FOREIGN_KEY_VIOLATION
        and getattr(diag, "table_name", None) == FlagPrerequisite.__tablename__
    )


# ---------------------------------------------------------------------------
# The write
# ---------------------------------------------------------------------------


def _servable_while_on(flag: FeatureFlag, side_rows: Sequence[Any]) -> List[Any]:
    """The values *flag* serves while it is on, in any environment now: its
    on value, its split's values and its rules' own values there."""
    values: List[Any] = [flag.on_value]
    views = [flag_in_environment(flag, None, FLAG_ENVIRONMENTS[0])]
    views += [flag_in_environment(flag, row, row.environment) for row in side_rows]
    for view in views:
        parts = view.split
        if isinstance(parts, list):
            values += [part.get("value") for part in parts if isinstance(part, dict)]
        values += [value for _, value in rule_value_places(view.targeting_rules)]
    return values


def entry_errors(
    flag: FeatureFlag,
    sent: Sequence[SentPrerequisite],
    targets: Mapping[str, FeatureFlag],
    side_rows: Mapping[Any, Sequence[Any]],
) -> List[Tuple[Tuple[Any, ...], str, str]]:
    """Why each entry of *sent* cannot be stored for *flag*, in the order of
    the list: listed twice, no flag with the key, the flag itself; then, for
    a value, a boolean flag, the value rules, the flag's off value, and a
    value it does not serve while on anywhere. *targets* are the flags the
    keys name; *side_rows* each one's staging and development rows."""
    errors: List[Tuple[Tuple[Any, ...], str, str]] = []
    seen = set()
    for index, item in enumerate(sent):
        where = ("prerequisites", index)
        if item.key in seen:
            errors.append(((*where, "key"), "listed_twice", LISTED_TWICE))
            continue
        seen.add(item.key)
        target = targets.get(item.key)
        if target is None:
            errors.append(((*where, "key"), "unknown_flag", NO_SUCH_FLAG))
            continue
        if target.id == flag.id:
            errors.append(((*where, "key"), "prerequisite_itself", ITSELF_REFUSED))
            continue
        if item.requirement != VALUE:
            continue
        value_type = flag_value_type(target)
        place = (*where, "value")
        if value_type == BOOLEAN:
            errors.append((place, "boolean_prerequisite", BOOLEAN_TAKES_ON))
            continue
        refused = value_error("value", value_type, item.value)
        if refused is not None:
            errors.append((place, refused.type, refused.message()))
            continue
        if values_equal(item.value, target.off_value):
            errors.append((place, "off_value", OFF_VALUE_REFUSED))
            continue
        served = _servable_while_on(target, side_rows.get(target.id, ()))
        if not any(values_equal(item.value, value) for value in served):
            errors.append((place, "value_not_served", NOT_SERVED))
    return errors


def _every_list(db: Session) -> Dict[Any, List[Any]]:
    """Every stored list, as the ids each flag requires, in one statement."""
    edges: Dict[Any, List[Any]] = {}
    rows = db.execute(
        select(FlagPrerequisite.feature_flag_id, FlagPrerequisite.prerequisite_flag_id)
    )
    for flag_id, prerequisite_id in rows:
        edges.setdefault(flag_id, []).append(prerequisite_id)
    return edges


def _keys(db: Session, ids: Sequence[Any]) -> Dict[Any, str]:
    rows = db.execute(
        select(FeatureFlag.id, FeatureFlag.key).where(FeatureFlag.id.in_(ids))
    )
    return dict(rows.all())


def _conflict(db: Session, problem: GraphProblem) -> Dict[str, Any]:
    """The 409 ``detail`` for *problem*, with keys read from the database."""
    keys = _keys(db, list(set(problem.path)))
    path = [keys.get(flag_id, "?") for flag_id in problem.path]
    chain = " → ".join(path)
    if problem.kind in (CYCLE, ITSELF):
        return {
            "code": "prerequisite_cycle",
            "message": (
                f"These prerequisites would make a cycle ({chain}): a flag "
                "cannot require itself, directly or through other flags."
            ),
            "path": path,
        }
    if problem.kind == DEPTH:
        return {
            "code": "prerequisite_too_deep",
            "message": (
                f"These prerequisites would make a chain of {len(path) - 1} links "
                f"({chain}): a chain of prerequisites has at most {MAX_DEPTH} links."
            ),
            "path": path,
        }
    return {
        "code": "prerequisite_reach",
        "message": (
            f"These prerequisites would let {path[0]} reach {problem.reached} "
            f"flags through prerequisites: a flag reaches at most {MAX_REACH}."
        ),
        "path": path,
    }


def _audited(entries: Sequence[Mapping]) -> Dict[str, Any]:
    """What the audit entry compares: the keys required, recorded, and the
    whole list, compared only. A value a flag is required to serve is a flag
    value, which an entry never stores; a change is named in
    ``changed_fields`` (``audit_changes``)."""
    return {
        "prerequisites": [item["key"] for item in entries],
        "#prerequisites": json.dumps(list(entries), sort_keys=True, default=str),
    }


def _same(before: Sequence[Mapping], after: Sequence[Mapping]) -> bool:
    if len(before) != len(after):
        return False
    for old, new in zip(before, after):
        if old["key"] != new["key"] or ("is" in old) != ("is" in new):
            return False
        if "value" in old and not values_equal(old["value"], new["value"]):
            return False
    return True


def replace_prerequisites(
    db: Session,
    flag_id: Any,
    sent: Sequence[SentPrerequisite],
    record: Callable[[FeatureFlag, Any, Any], None],
) -> WriteOutcome:
    """Store *sent* as the flag's whole list (``[]`` clears it), as the
    module docstring orders it, and say what was done.

    ``record(flag, old, new)`` writes the audit entry in this transaction,
    after the rows and before the commit (#1042): *old* and *new* are what
    changed, as ``audit_changes`` gives them.

    A refusal, a conflict or a flag gone writes nothing and rolls the
    transaction back. Anything raised (an audit entry that cannot be written
    included) propagates with nothing committed: the caller rolls back.
    """
    db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(WRITE_LOCK, 0))))
    flag = lock_flag(db, flag_id)
    if flag is None:
        db.rollback()
        return WriteOutcome(gone=True)

    keys = sorted({item.key for item in sent})
    targets: Dict[str, FeatureFlag] = {}
    side_rows: Dict[Any, List[Any]] = {}
    if keys:
        targets = {
            row.key: row
            for row in db.query(FeatureFlag)
            .filter(FeatureFlag.key.in_(keys))
            .with_for_update(key_share=True, read=True)
        }
        for row in db.query(FlagEnvironmentSetting).filter(
            FlagEnvironmentSetting.feature_flag_id.in_([t.id for t in targets.values()])
        ):
            side_rows.setdefault(row.feature_flag_id, []).append(row)
    errors = entry_errors(flag, sent, targets, side_rows)
    if errors:
        db.rollback()
        return WriteOutcome(refused=errors)

    proposed = [targets[item.key].id for item in sent]
    problem = check_graph(_every_list(db), flag.id, proposed)
    if problem is not None:
        detail = _conflict(db, problem)
        db.rollback()
        return WriteOutcome(conflict=detail)

    before = stored_prerequisites(db, flag.id)
    after = sorted(
        (entry(targets[item.key].key, item.requirement, item.value) for item in sent),
        key=lambda item: item["key"],
    )
    if _same(before, after):
        answer = {
            "prerequisites": before,
            "required_by": [row.key for row in dependents(db, flag.id)],
        }
        db.rollback()
        return WriteOutcome(answer=answer)

    db.execute(
        delete(FlagPrerequisite).where(FlagPrerequisite.feature_flag_id == flag.id)
    )
    for item in sent:
        db.add(
            FlagPrerequisite(
                feature_flag_id=flag.id,
                prerequisite_flag_id=targets[item.key].id,
                requirement=item.requirement,
                required_value=item.value if item.requirement == VALUE else None,
            )
        )
    flag.updated_at = datetime.utcnow()
    old, new = audit_changes(_audited(before), _audited(after))
    record(flag, old, new)
    answer = {
        "prerequisites": after,
        "required_by": [row.key for row in dependents(db, flag.id)],
    }
    db.commit()
    return WriteOutcome(answer=answer)
