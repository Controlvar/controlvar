"""What a recorded decision holds and what its audit entry holds (#2598).

``services/decision_record.py`` copies the verdict out of a results answer
(it decides nothing), and ``audit_value`` is the entry's ``new_value``: every
field but the note, which is the entry's ``reason``, with each reason brief.
That value must reach the audit log whole: ``AuditService`` stores a value
longer than ``AUDIT_VALUE_MAX`` as its field names alone, which would lose the
verdict, so reasons that would take it past the limit are counted instead.
The request schema refuses what the route cannot store.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from backend.app.core.stats_engine import ENGINE_VERSION
from backend.app.schemas.decision_record import (
    DECISION_NOTE_MAX,
    KEEP_CONTROL_TAKES_NO_VARIANT,
    SHIP_NEEDS_A_VARIANT,
    SHIP_TARGET_IS_CONTROL,
    SHIP_TARGET_UNKNOWN,
    DecisionRecord,
    DecisionRecordRequest,
)
from backend.app.schemas.results import (
    DecisionBlock,
    DecisionReason,
    ExperimentResultsResponse,
)
from backend.app.services.audit_service import (
    AUDIT_REASON_MAX,
    AUDIT_VALUE_MAX,
    _value_text,
)
from backend.app.services.decision_record import (
    REASON_COUNTS,
    audit_value,
    record_from_results,
    ship_target_problem,
    stored_record,
)

pytestmark = [pytest.mark.unit]

COMPUTED = datetime(2026, 11, 9, 12, 0, tzinfo=timezone.utc)
RECORDED = datetime(2026, 11, 9, 12, 5, tzinfo=timezone.utc)
CONTROL, TREATMENT, OTHER = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
METRIC = uuid.uuid4()
USER = uuid.uuid4()


def _reason(code="effect", status="met", **fields) -> DecisionReason:
    return DecisionReason(
        code=code, status=status, sentence=f"{code} {status}", **fields
    )


def _results(recommendation="SHIP_VARIANT", decision=None, winner=None):
    return ExperimentResultsResponse(
        experiment_id=uuid.uuid4(),
        experiment_name="Decision",
        status="active",
        sample_size_adequate=True,
        computed_at=COMPUTED,
        summary={
            "total_users": 10,
            "total_events": 4,
            "has_winner": winner is not None,
            "winning_variant_id": winner,
            "recommendation": recommendation,
            "recommendation_reason": "why",
            "decision": decision,
        },
        metrics=[],
    )


def _block(verdict="SHIP_VARIANT", variant_id=TREATMENT, reasons=None) -> DecisionBlock:
    return DecisionBlock(
        criteria={
            "target_effect": {"kind": "relative", "value": 0.05},
            "min_runtime_days": 7,
        },
        verdict=verdict,
        variant_id=variant_id,
        deciding_reason=0,
        evaluated_at=COMPUTED,
        reasons=reasons
        if reasons is not None
        else [
            _reason("sample_ratio"),
            _reason("runtime", unit="days", observed=8, required=7),
            _reason("effect", variant_id=TREATMENT, metric_id=METRIC),
        ],
    )


def _request(**fields) -> DecisionRecordRequest:
    return DecisionRecordRequest(**{"choice": "keep_control", **fields})


def _record(results, request=None) -> DecisionRecord:
    return record_from_results(
        results, request or _request(), recorded_by=USER, recorded_at=RECORDED
    )


# ---------------------------------------------------------------------------
# The record
# ---------------------------------------------------------------------------
def test_the_record_copies_the_verdict_of_the_results():
    block = _block()
    request = _request(choice="ship", variant_id=TREATMENT, note="ship it")

    record = _record(_results(decision=block), request)

    assert record.choice == "ship" and record.variant_id == TREATMENT
    assert record.note == "ship it"
    assert record.verdict.value == "SHIP_VARIANT"
    assert record.verdict_variant_id == TREATMENT
    assert record.criteria == block.criteria
    assert record.reasons == block.reasons
    assert record.engine_version == ENGINE_VERSION
    assert record.computed_at == COMPUTED
    assert (record.recorded_at, record.recorded_by) == (RECORDED, USER)


def test_without_criteria_a_ship_verdict_names_the_winner():
    record = _record(_results("SHIP_VARIANT", winner=OTHER))
    assert record.verdict_variant_id == OTHER
    assert record.criteria is None and record.reasons == []


@pytest.mark.parametrize(
    "recommendation", ["KEEP_CONTROL", "CONTINUE_TESTING", "INCONCLUSIVE"]
)
def test_a_verdict_that_is_not_a_ship_names_no_variant(recommendation):
    """Without criteria a winner the verdict does not ship is not named; with
    them, the block's own variant (null for these) is."""
    assert _record(_results(recommendation, winner=OTHER)).verdict_variant_id is None
    block = _block(verdict=recommendation, variant_id=None)
    assert _record(_results(recommendation, decision=block)).verdict_variant_id is None


def test_the_stored_record_is_json_and_reads_back_as_the_record():
    record = _record(
        _results(decision=_block(reasons=[_reason(observed=float("nan"))])),
        _request(note="why"),
    )

    stored = stored_record(record)

    json.dumps(stored, allow_nan=False)
    assert stored["reasons"][0]["observed"] is None
    assert stored["verdict"] == "SHIP_VARIANT"
    assert DecisionRecord.model_validate(stored).note == "why"


# ---------------------------------------------------------------------------
# The audit entry
# ---------------------------------------------------------------------------
def test_the_audit_value_holds_every_field_but_the_note():
    record = _record(
        _results(decision=_block()),
        _request(choice="ship", variant_id=TREATMENT, note="the note"),
    )

    value = audit_value(record)

    assert value == {
        "choice": "ship",
        "variant_id": str(TREATMENT),
        "verdict": "SHIP_VARIANT",
        "verdict_variant_id": str(TREATMENT),
        "criteria": {
            "target_effect": {"kind": "relative", "value": 0.05},
            "min_runtime_days": 7,
        },
        "reasons": [
            {"code": "sample_ratio", "status": "met"},
            {"code": "runtime", "status": "met"},
            {
                "code": "effect",
                "status": "met",
                "metric_id": str(METRIC),
                "variant_id": str(TREATMENT),
            },
        ],
        "engine_version": ENGINE_VERSION,
        "computed_at": COMPUTED.isoformat(),
    }
    assert "the note" not in json.dumps(value)
    assert json.loads(_value_text(value)) == value


def test_reasons_that_would_not_fit_are_counted_and_the_verdict_is_stored():
    """With 200 treatments the brief reasons would take the value past
    ``AUDIT_VALUE_MAX``, and the audit log would keep only the field names:
    no verdict. Counted, the value is stored whole."""
    reasons = [
        _reason("effect", status, variant_id=uuid.uuid4(), metric_id=METRIC)
        for status in ("met", "not_met") * 100
    ] + [_reason("sample_size", "not_assessed")]
    record = _record(
        _results(
            "CONTINUE_TESTING",
            decision=_block(
                verdict="CONTINUE_TESTING", variant_id=None, reasons=reasons
            ),
        )
    )
    # The control: the same value with every reason brief is cut to names.
    briefs = {
        **audit_value(record),
        "reasons": [
            {"code": r.code, "status": r.status, "variant_id": str(r.variant_id)}
            for r in reasons
        ],
    }
    assert "verdict" not in json.loads(_value_text(briefs)), "the limit is real"

    value = audit_value(record)

    assert value["reasons"] == {"met": 100, "not_met": 100, "not_assessed": 1}
    assert set(value["reasons"]) == set(REASON_COUNTS)
    stored = json.loads(_value_text(value))
    assert stored == value
    assert stored["verdict"] == "CONTINUE_TESTING"
    assert len(_value_text(value)) <= AUDIT_VALUE_MAX


def test_the_note_fits_the_audit_reason_whole():
    assert DECISION_NOTE_MAX == 1000
    assert DECISION_NOTE_MAX <= AUDIT_REASON_MAX


# ---------------------------------------------------------------------------
# The request
# ---------------------------------------------------------------------------
def test_a_ship_names_a_variant_and_keep_control_names_none():
    assert _request(choice="ship", variant_id=TREATMENT).variant_id == TREATMENT
    assert _request(choice="keep_control", variant_id=None).variant_id is None
    assert _request(note=None).note is None
    assert _request(note="x" * DECISION_NOTE_MAX).note == "x" * DECISION_NOTE_MAX


@pytest.mark.parametrize(
    ("fields", "loc", "message"),
    [
        ({"choice": "ship"}, ("variant_id",), SHIP_NEEDS_A_VARIANT),
        (
            {"choice": "keep_control", "variant_id": str(TREATMENT)},
            ("variant_id",),
            KEEP_CONTROL_TAKES_NO_VARIANT,
        ),
        ({"choice": "rollback"}, ("choice",), None),
        ({"choice": "keep_control", "why": "x"}, ("why",), None),
        ({"choice": "keep_control", "note": "x" * 1001}, ("note",), None),
        (
            {"choice": "keep_control", "note": "a\x00b"},
            ("note",),
            "note must not contain NUL or unpaired surrogate characters",
        ),
        (
            {"choice": "keep_control", "note": "a\ud800b"},
            ("note",),
            "note must not contain NUL or unpaired surrogate characters",
        ),
    ],
    ids=[
        "ship-without-variant",
        "keep-control-with-variant",
        "unknown-choice",
        "unknown-key",
        "note-too-long",
        "nul",
        "lone-surrogate",
    ],
)
def test_the_request_refuses(fields, loc, message):
    with pytest.raises(ValidationError) as caught:
        DecisionRecordRequest(**fields)
    (error,) = caught.value.errors()
    assert error["loc"] == loc
    if message is not None:
        assert message in error["msg"]
        assert "a\x00b" not in error["msg"]


# ---------------------------------------------------------------------------
# The ship target
# ---------------------------------------------------------------------------
class _Variant:
    def __init__(self, id, is_control):
        self.id, self.is_control = id, is_control


VARIANTS = [_Variant(CONTROL, True), _Variant(TREATMENT, False)]


@pytest.mark.parametrize(
    ("variant_id", "expected"),
    [
        (TREATMENT, None),
        (None, None),
        (CONTROL, SHIP_TARGET_IS_CONTROL),
        (OTHER, SHIP_TARGET_UNKNOWN),
    ],
    ids=["treatment", "none", "control", "unknown"],
)
def test_the_ship_target_is_a_treatment_of_the_experiment(variant_id, expected):
    assert ship_target_problem(VARIANTS, variant_id) == expected
