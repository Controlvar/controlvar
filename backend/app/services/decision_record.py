"""What a recorded decision holds, and what its audit entry holds (#2598).

``POST /api/v1/experiments/{experiment_id}/decision`` reads the experiment's
results the way ``GET /api/v1/experiments/{experiment_id}/results`` reads them
(the results route's own function, with the experiment's stored settings and
its cache), and :func:`record_from_results` copies the verdict out of that
answer: nothing here decides anything.

The record (:class:`DecisionRecord`) is stored whole in
``experiments.decision_record``, the latest only. Its ``experiment_decision``
audit entry keeps the note as the entry's ``reason`` (at most 1,000
characters, the audit log's own limit for a reason, so it is never cut) and
:func:`audit_value` as its ``new_value``: every field but the note, with each
reason as its ``code`` and ``status`` (and its ``metric_id`` and ``variant_id``
where it has one). That is all text the API writes (codes, ids, numbers,
times), so its length depends only on how many reasons there are. An audit
value longer than ``AUDIT_VALUE_MAX`` would be stored as its field names
alone, the verdict lost; when the reasons would take it past that, they are
replaced by how many checks are in each status (``REASON_COUNTS``), which
always fits.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Dict, Iterable, Optional
from uuid import UUID

from backend.app.core.stats_engine import ENGINE_VERSION
from backend.app.schemas.decision_record import (
    SHIP_TARGET_IS_CONTROL,
    SHIP_TARGET_UNKNOWN,
    DecisionRecord,
    DecisionRecordRequest,
)
from backend.app.schemas.results import (
    DecisionReason,
    ExperimentResultsResponse,
    RecommendationAction,
)
from backend.app.services.audit_service import AUDIT_VALUE_MAX

#: The statuses a reason can have, counted when the reasons do not fit.
REASON_COUNTS = ("met", "not_met", "not_assessed")


def ship_target_problem(
    variants: Iterable[Any], variant_id: Optional[UUID]
) -> Optional[str]:
    """Why *variant_id* cannot be shipped among the experiment's *variants*,
    or None: it is none of them (``SHIP_TARGET_UNKNOWN``), or it is the
    control (``SHIP_TARGET_IS_CONTROL``). None for no *variant_id* (a
    keep_control, which the request schema holds to that)."""
    if variant_id is None:
        return None
    for variant in variants:
        if variant.id == variant_id:
            return SHIP_TARGET_IS_CONTROL if variant.is_control else None
    return SHIP_TARGET_UNKNOWN


def record_from_results(
    results: ExperimentResultsResponse,
    request: DecisionRecordRequest,
    *,
    recorded_by: UUID,
    recorded_at: datetime,
) -> DecisionRecord:
    """The record of *request*, with the verdict *results* answer: their
    ``summary.recommendation``, the variant it ships, and the criteria and
    reasons of ``summary.decision`` (null and empty without criteria)."""
    summary = results.summary
    decision = summary.decision
    verdict = summary.recommendation
    if decision is not None:
        verdict_variant_id = decision.variant_id
    elif verdict == RecommendationAction.SHIP_VARIANT:
        verdict_variant_id = summary.winning_variant_id
    else:
        verdict_variant_id = None
    return DecisionRecord(
        choice=request.choice,
        variant_id=request.variant_id,
        note=request.note,
        verdict=verdict,
        verdict_variant_id=verdict_variant_id,
        criteria=decision.criteria if decision is not None else None,
        reasons=list(decision.reasons) if decision is not None else [],
        # The results cache's key names the engine version, so an answer read
        # from it was computed by this one.
        engine_version=ENGINE_VERSION,
        computed_at=results.computed_at,
        recorded_at=recorded_at,
        recorded_by=recorded_by,
    )


def stored_record(record: DecisionRecord) -> Dict[str, Any]:
    """*record* as ``experiments.decision_record`` stores it: its JSON."""
    return json.loads(record.model_dump_json())


def _id(value: Optional[UUID]) -> Optional[str]:
    return None if value is None else str(value)


def _brief(reason: DecisionReason) -> Dict[str, Any]:
    brief: Dict[str, Any] = {"code": reason.code, "status": reason.status}
    if reason.metric_id is not None:
        brief["metric_id"] = str(reason.metric_id)
    if reason.variant_id is not None:
        brief["variant_id"] = str(reason.variant_id)
    return brief


def _length(value: Dict[str, Any]) -> int:
    """The length the audit log stores *value* at (``_value_text``'s JSON)."""
    return len(json.dumps(value, default=str, sort_keys=True))


def audit_value(record: DecisionRecord) -> Dict[str, Any]:
    """The ``new_value`` of *record*'s audit entry: every field but the note
    (the entry's ``reason``), each reason brief; or, when that would not fit
    in ``AUDIT_VALUE_MAX``, the reasons counted by status."""
    value: Dict[str, Any] = {
        "choice": record.choice,
        "variant_id": _id(record.variant_id),
        "verdict": RecommendationAction(record.verdict).value,
        "verdict_variant_id": _id(record.verdict_variant_id),
        "criteria": (
            record.criteria.model_dump(mode="json")
            if record.criteria is not None
            else None
        ),
        "reasons": [_brief(reason) for reason in record.reasons],
        "engine_version": record.engine_version,
        "computed_at": record.computed_at.isoformat(),
    }
    if _length(value) > AUDIT_VALUE_MAX:
        value["reasons"] = {
            status: sum(1 for reason in record.reasons if reason.status == status)
            for status in REASON_COUNTS
        }
    return value
