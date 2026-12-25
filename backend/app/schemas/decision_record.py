"""Recording a decision on an experiment (#2598, beta).

``POST /api/v1/experiments/{experiment_id}/decision`` takes
:class:`DecisionRecordRequest` and answers :class:`DecisionRecord`, the record
it stored in ``experiments.decision_record`` (the latest one; each is also an
``experiment_decision`` audit entry).

The request: ``choice`` is ``ship`` or ``keep_control``; ``variant_id`` names
the treatment to ship, required for ``ship`` and refused for ``keep_control``;
``note``, optional, is at most ``DECISION_NOTE_MAX`` characters. A key it does
not name, and NUL or an unpaired surrogate anywhere (which the database cannot
store), answer 422. Whether ``variant_id`` is one of the experiment's
treatments needs the experiment, so the route checks that.

The record carries the request with the verdict the results answered at that
moment: ``verdict`` (the results' ``summary.recommendation``),
``verdict_variant_id``, ``criteria`` and ``reasons`` (the results'
``summary.decision``; null and empty for an experiment without criteria),
``engine_version`` and ``computed_at`` (when those results were computed).
"""

from datetime import datetime
from typing import List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator

from backend.app.schemas.results import (
    DecisionCriteriaRead,
    DecisionReason,
    RecommendationAction,
)
from backend.app.schemas.storable_text import StorableTextModel

#: The longest note, in characters: the audit log's longest ``reason``.
DECISION_NOTE_MAX = 1000

SHIP = "ship"
KEEP_CONTROL = "keep_control"

SHIP_NEEDS_A_VARIANT = "variant_id is required when choice is ship"
KEEP_CONTROL_TAKES_NO_VARIANT = "variant_id must be null when choice is keep_control"
#: The route's 400 for a draft or an archived experiment.
DECISION_STATUS_REFUSED = "Cannot record a decision for experiments in {status} status"
#: The route's 422s at ``variant_id``, for a ship target that is not one of the
#: experiment's treatments.
SHIP_TARGET_UNKNOWN = "variant_id is not one of this experiment's variants"
SHIP_TARGET_IS_CONTROL = (
    "variant_id is this experiment's control; to keep the control, send "
    "choice keep_control"
)


class DecisionRecordRequest(StorableTextModel):
    """A decision to record: ship one treatment, or keep the control."""

    model_config = ConfigDict(extra="forbid")

    choice: Literal["ship", "keep_control"] = Field(
        ...,
        description=(
            "ship: ship the treatment named by variant_id. keep_control: keep "
            "the control (also how a roll-back is recorded)."
        ),
    )
    variant_id: Optional[UUID] = Field(
        None,
        validate_default=True,
        description=(
            "The treatment to ship: one of the experiment's variants that is "
            "not its control. Required for ship; null or left out for "
            "keep_control."
        ),
    )
    note: Optional[str] = Field(
        None,
        max_length=DECISION_NOTE_MAX,
        description=(
            f"Why, at most {DECISION_NOTE_MAX} characters. Stored as sent, and "
            "as the audit entry's reason."
        ),
    )

    @field_validator("variant_id")
    @classmethod
    def _a_variant_for_a_ship_only(
        cls, value: Optional[UUID], info: ValidationInfo
    ) -> Optional[UUID]:
        choice = info.data.get("choice")
        if choice == SHIP and value is None:
            raise ValueError(SHIP_NEEDS_A_VARIANT)
        if choice == KEEP_CONTROL and value is not None:
            raise ValueError(KEEP_CONTROL_TAKES_NO_VARIANT)
        return value


class DecisionRecord(BaseModel):
    """A recorded decision, with the verdict the results answered when it was
    recorded."""

    model_config = ConfigDict(from_attributes=True)

    choice: Literal["ship", "keep_control"] = Field(..., description="As sent.")
    variant_id: Optional[UUID] = Field(
        None, description="The treatment to ship, for ship; else null."
    )
    note: Optional[str] = Field(None, description="As sent, or null.")
    verdict: RecommendationAction = Field(
        ...,
        description=(
            "The results' summary.recommendation when the decision was "
            "recorded: the same answer GET /api/v1/experiments/{experiment_id}"
            "/results gave at that moment, a cached one included."
        ),
    )
    verdict_variant_id: Optional[UUID] = Field(
        None,
        description=(
            "For a SHIP_VARIANT verdict, the variant it ships "
            "(summary.decision.variant_id with criteria, else "
            "summary.winning_variant_id); else null."
        ),
    )
    criteria: Optional[DecisionCriteriaRead] = Field(
        None,
        description=(
            "summary.decision.criteria: the criteria the verdict was decided "
            "against; null for an experiment without criteria."
        ),
    )
    reasons: List[DecisionReason] = Field(
        default_factory=list,
        description=(
            "summary.decision.reasons: every check behind the verdict; empty "
            "for an experiment without criteria."
        ),
    )
    engine_version: str = Field(
        ..., description="The statistics engine version of those results."
    )
    computed_at: datetime = Field(
        ..., description="When those results were computed (UTC)."
    )
    recorded_at: datetime = Field(
        ..., description="When the decision was recorded (UTC)."
    )
    recorded_by: UUID = Field(..., description="The id of the user who recorded it.")
