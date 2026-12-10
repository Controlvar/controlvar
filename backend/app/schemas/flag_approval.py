"""Request and response models of approval requests (#2013, beta).

An approval request is a change to one flag's settings in one environment
that requires approval for flag changes; it waits for an approver
(``backend.app.api.v1.endpoints.flag_approvals``).

Every answer about a request carries a summary of its change (``summary``);
a list item carries only that, and every answer about one request also
carries the settings themselves (``changes`` and ``base``).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator

from backend.app.core.flag_environments import FlagEnvironmentName
from backend.app.schemas.storable_text import (
    contains_unstorable_text,
    unstorable_text_message,
)

#: A request's status; every one but ``pending`` is final.
ApprovalRequestStatus = Literal["pending", "applied", "failed", "rejected", "cancelled"]

#: The most characters a decision's comment may have.
MAX_COMMENT = 2000

#: Targeting rules or a split, as a summary names them: ``none`` (null, an
#: empty list, or rules whose ``groups`` is an empty list) or ``set``
#: (anything else). Never their content.
Presence = Literal["none", "set"]


class FlagApprovalSwitchChange(BaseModel):
    """On or off, before and after the change."""

    model_config = ConfigDict(json_schema_serialization_defaults_required=True)

    before: Optional[bool] = Field(
        ..., description="Null when the stored value is not true or false."
    )
    after: Optional[bool] = Field(
        ..., description="Null when the stored value is not true or false."
    )


class FlagApprovalPercentageChange(BaseModel):
    """The rollout percentage, before and after the change."""

    model_config = ConfigDict(json_schema_serialization_defaults_required=True)

    before: Optional[int] = Field(
        ...,
        ge=0,
        le=100,
        description="Null when the stored value is not a whole number from 0 to 100.",
    )
    after: Optional[int] = Field(
        ...,
        ge=0,
        le=100,
        description="Null when the stored value is not a whole number from 0 to 100.",
    )


class FlagApprovalPresenceChange(BaseModel):
    """Whether there are targeting rules, or a split, before and after."""

    model_config = ConfigDict(json_schema_serialization_defaults_required=True)

    before: Presence
    after: Presence


class FlagApprovalChangeSummary(BaseModel):
    """What a request changes, setting by setting.

    A setting is null unless the request sends it with a value other than the
    one the environment had when the request was made.
    """

    model_config = ConfigDict(json_schema_serialization_defaults_required=True)

    is_active: Optional[FlagApprovalSwitchChange] = Field(...)
    rollout_percentage: Optional[FlagApprovalPercentageChange] = Field(...)
    targeting_rules: Optional[FlagApprovalPresenceChange] = Field(
        ..., description="`none` or `set` on each side; the rules are not shown."
    )
    split: Optional[FlagApprovalPresenceChange] = Field(
        ..., description="`none` or `set` on each side; the split is not shown."
    )


class FlagApprovalRequestItem(BaseModel):
    """One approval request in a list, as the caller may see it: its change
    as a summary."""

    model_config = ConfigDict(json_schema_serialization_defaults_required=True)

    id: UUID
    feature_flag_id: UUID
    flag_key: str
    environment: FlagEnvironmentName = Field(
        ..., description="The environment the change is for."
    )
    source_environment: Optional[FlagEnvironmentName] = Field(
        None, description="The environment a promotion copies from; null otherwise."
    )
    summary: FlagApprovalChangeSummary = Field(
        ...,
        description=(
            "What the change does to each of the four settings, against the "
            "environment's settings when it was requested."
        ),
    )
    status: ApprovalRequestStatus
    requested_by: Optional[UUID] = Field(
        None,
        description=(
            "Who requested it. Null when the caller may not see it: shown to the "
            "requester, to whoever may read every audit entry, and to whoever may "
            "approve in this environment."
        ),
    )
    requested_by_email: Optional[str] = Field(
        None, description="The requester's email, under the same rule."
    )
    requested_at: datetime
    decided_by: Optional[UUID] = Field(
        None,
        description=(
            "Who approved, rejected or cancelled it, or whose approval failed. "
            "Null while pending, and when the caller may not see it: shown to that "
            "user and to whoever may read every audit entry."
        ),
    )
    decided_by_email: Optional[str] = Field(
        None, description="The decider's email, under the same rule."
    )
    decided_at: Optional[datetime] = None
    decision_comment: Optional[str] = Field(
        None,
        description=(
            "The approver's comment, the reason for a rejection, or the server's "
            "fixed sentence for a failure."
        ),
    )
    can_approve: bool = Field(
        ..., description="Whether the caller may approve or reject it now."
    )
    can_cancel: bool = Field(..., description="Whether the caller may cancel it now.")


class FlagApprovalRequestRead(FlagApprovalRequestItem):
    """One approval request, as the caller may see it, with the settings it
    sets and the settings it was made against."""

    changes: Dict[str, Any] = Field(
        ...,
        description=(
            "The settings the change sets: `is_active`, `rollout_percentage`, "
            "`targeting_rules` and `split`, those sent (all four for a promotion)."
        ),
    )
    base: Dict[str, Any] = Field(
        ...,
        description=(
            "The environment's four settings when the change was requested. It is "
            "applied only while the environment still has them."
        ),
    )


class FlagApprovalRequestList(BaseModel):
    """A page of approval requests, newest first."""

    items: List[FlagApprovalRequestItem]
    total: int = Field(..., description="How many requests match the filters.")
    limit: int


class HeldChange(BaseModel):
    """The answer to a change that waits for an approver: nothing was applied."""

    approval_request: FlagApprovalRequestRead


class _Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @field_validator("comment", mode="before", check_fields=False)
    @classmethod
    def refuse_unstorable_text(cls, value: Any, info: ValidationInfo) -> Any:
        """Refuse NUL and unpaired surrogates, which the database cannot store."""
        if contains_unstorable_text(value):
            raise ValueError(unstorable_text_message(info.field_name))
        return value


class ApprovalDecision(_Decision):
    """An approval, with an optional comment."""

    comment: Optional[str] = Field(None, max_length=MAX_COMMENT)


class RejectionDecision(_Decision):
    """A rejection, with its reason."""

    comment: str = Field(..., min_length=1, max_length=MAX_COMMENT)
