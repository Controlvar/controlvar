"""The bodies of the visual editor's sign-in and session routes (#1545).

``backend/app/services/visual_editor.py`` holds what each route does with
them. A request body refuses any key it does not name (``extra="forbid"``).
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Any, Dict, List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic_core import PydanticCustomError

from backend.app.schemas.experiment import MetricBase, MetricResponse, VariantBase
from backend.app.schemas.segment import SEGMENT_KIND_DESCRIPTION, SegmentKind
from backend.app.schemas.storable_text import StorableTextModel
from backend.app.schemas.visual import MAX_PAGES, VisualGoal

#: A variant's share of the traffic, with the bounds an experiment update
#: puts on it (``VariantBase.traffic_allocation``'s own).
TrafficShare = Annotated[
    (int, *VariantBase.model_fields["traffic_allocation"].metadata)
]

#: The value the page sends with an editor link's ticket: exactly 43
#: base64url characters, no padding.
CLAIM_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")
#: The 422 for any other value.
CLAIM_FORMAT_REFUSED = "Send exactly 43 characters, each a letter, a digit, - or _."


def _claim(value: str) -> str:
    if CLAIM_PATTERN.fullmatch(value) is None:
        raise PydanticCustomError("claim_format", CLAIM_FORMAT_REFUSED)
    return value


class EditorLinkOpened(BaseModel):
    """The editor link, shown once."""

    open_url: str = Field(
        ...,
        description=(
            "The experiment's editor page with `#controlvar-editor=<43 "
            "characters>`. It opens the visual editor once, within 120 seconds, "
            "on a page with the Controlvar script."
        ),
    )
    expires_at: datetime = Field(..., description="When the link stops working.")


#: How many origins one page-origins check answers for: a visual experiment's
#: editor page and each of its pages, so one experiment always fits one call.
MAX_ORIGINS_PER_CHECK = MAX_PAGES + 1


class VisualPageOrigin(BaseModel):
    """The answer for one origin that was sent."""

    origin: str = Field(..., description="The value, as it was sent.")
    allowed: bool = Field(
        ...,
        description=(
            "Whether the visual editor can open a page there: true when this "
            "server accepts requests from that site and it is not the "
            "dashboard's own address."
        ),
    )
    reason: Optional[Literal["dashboard_origin", "not_allowed"]] = Field(
        ...,
        description=(
            "Null when allowed. `dashboard_origin`: it is the dashboard's own "
            "address. `not_allowed`: this server does not accept requests from "
            "it (CORS_ORIGINS), or the value is not an origin."
        ),
    )
    detail: Optional[str] = Field(
        ...,
        description=(
            "Null when allowed; otherwise the text opening the editor would "
            "be refused with, which says what to change."
        ),
    )


class VisualPageOrigins(BaseModel):
    """Whether the visual editor can open pages on the origins sent."""

    state: Literal["ok", "no_dashboard_origin", "every_site_allowed"] = Field(
        ...,
        description=(
            "`ok`: each origin sent is answered in `origins`. "
            "`no_dashboard_origin`: the server does not know the dashboard's "
            "address (DASHBOARD_ORIGINS or PUBLIC_BASE_URL), so the editor "
            "opens on no site. `every_site_allowed`: CORS_ORIGINS is `*`, so "
            "the editor is off. In those two states `origins` is empty."
        ),
    )
    detail: Optional[str] = Field(
        ...,
        description=(
            "Null when `state` is `ok`; otherwise what the server's operator "
            "has to change."
        ),
    )
    origins: List[VisualPageOrigin] = Field(
        ...,
        description="One answer for each value sent, in the order sent.",
    )


class TicketClaim(StorableTextModel):
    """What the page an editor link opened sends."""

    model_config = ConfigDict(extra="forbid")

    ticket: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="The value after `#controlvar-editor=` in the editor link.",
    )
    claim: str = Field(
        ...,
        description=(
            "43 base64url characters (A-Z, a-z, 0-9, - and _, no padding), "
            "drawn at random by the page."
        ),
    )

    @field_validator("claim")
    @classmethod
    def _claim_format(cls, value: str) -> str:
        return _claim(value)


class TicketClaimed(BaseModel):
    """The claim was stored. No credential comes back."""

    expires_at: datetime = Field(
        ...,
        description="When the claim stops working if the editor has not used it.",
    )


class ClaimExchange(StorableTextModel):
    """What the visual editor's panel sends to start its session."""

    model_config = ConfigDict(extra="forbid")

    claim: str = Field(
        ...,
        description=(
            "The value the page handed the panel: the 43 base64url characters "
            "it sent with the editor link."
        ),
    )
    page_origin: str = Field(
        ...,
        min_length=1,
        max_length=512,
        description=(
            "The origin of the page that handed the panel the value: the "
            "`origin` of that message event. It must be one of the "
            "experiment's sites."
        ),
    )

    @field_validator("claim")
    @classmethod
    def _claim_format(cls, value: str) -> str:
        return _claim(value)


class EditorVariant(BaseModel):
    id: UUID
    name: str
    is_control: bool
    traffic_allocation: int = Field(
        ..., description="The variant's share of the traffic, in percent."
    )
    visual_changes: Optional[Dict[str, Any]] = Field(
        None, description="The variant's page changes as stored, or null."
    )


class EditorExclusionGroup(BaseModel):
    """A mutual exclusion group, by id and name."""

    id: UUID
    name: str


class EditorHoldout(BaseModel):
    """The active global holdout."""

    percentage: int = Field(
        ..., description="The share of all users held out of every experiment."
    )


class EditorCapabilities(BaseModel):
    """Which settings the editor may offer for this draft."""

    balance_within: bool = Field(
        ..., description="Whether the editor may set the split's balance: false."
    )
    country: bool = Field(
        ..., description="Whether visitors' country can be targeted: false."
    )


class EditorExperiment(BaseModel):
    id: UUID
    key: Optional[str] = None
    name: str
    editor_url: Optional[str] = None
    pages: List[Dict[str, Any]]
    design_etag: Optional[str] = Field(
        None,
        description="The design's version, as the experiment's own answer gives it.",
    )
    variants: List[EditorVariant]
    targeting_rules: Optional[Dict[str, Any]] = Field(
        None,
        description=(
            "Who can join, as stored: the experiment's own answer's targeting_rules."
        ),
    )
    metrics: List[MetricResponse] = Field(
        ...,
        description="The draft's metrics, each as the experiment's own answer gives it.",
    )
    goals: List[Dict[str, Any]] = Field(
        ..., description="The draft's goals, as stored in its visual settings."
    )
    mutual_exclusion_group: Optional[EditorExclusionGroup] = Field(
        None, description="The exclusion group the draft is in, or null."
    )
    holdout: Optional[EditorHoldout] = Field(
        None,
        description=(
            "The active global holdout; null when none is active, and for a "
            "user who may not create experiments."
        ),
    )
    capabilities: EditorCapabilities


class EditorSessionState(BaseModel):
    """An editor session: when it ends, where it may run, and the draft."""

    expires_at: datetime = Field(
        ..., description="When the session ends: 4 hours after it began."
    )
    site_origins: List[str] = Field(
        ...,
        description=(
            "The experiment's sites the editor may run on: its pages' origins "
            "that this server accepts requests from."
        ),
    )
    experiment: EditorExperiment


class EditorSessionOpened(EditorSessionState):
    """A new editor session, with its token, shown once."""

    token: str = Field(
        ...,
        description=(
            "`cves_` and 43 base64url characters: the session's bearer token "
            "for the visual editor's session routes and no other."
        ),
    )


class EditorSegment(BaseModel):
    """An active segment, as the editor lists it to choose from."""

    id: UUID
    name: str
    kind: SegmentKind = Field(..., description=SEGMENT_KIND_DESCRIPTION)
    rules_valid: bool = Field(
        ...,
        description=(
            "Whether the segment can be used in an audience: true for an "
            "id_list segment, and for a rules segment whose stored rules are "
            "in the targeting rule format."
        ),
    )


class EditorSplitShare(StorableTextModel):
    """One variant's share of the traffic, by the variant's id."""

    model_config = ConfigDict(extra="forbid")

    id: UUID = Field(..., description="One of the draft's variants, by its id.")
    traffic_allocation: TrafficShare = Field(
        ..., description="The variant's share of the traffic, in percent."
    )


class EditorDesignChange(StorableTextModel):
    """What the visual editor saves of a draft's design besides its page
    changes. Each part left out is not changed."""

    model_config = ConfigDict(extra="forbid")

    design_etag: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description=(
            "The design_etag of the version the editor shows, from the "
            "session's last answer. A different one answers 409 and nothing "
            "is saved."
        ),
    )
    targeting_rules: Optional[Dict[str, Any]] = Field(
        None,
        description=(
            "Who can join, as PUT /api/v1/experiments/{id} takes it; null "
            "removes the audience."
        ),
    )
    variants: List[EditorSplitShare] = Field(
        None,
        description=(
            "The split: each of the draft's variants exactly once, by id, "
            "with its share. Everything else about a variant is kept as "
            "stored. The variants are saved again, so each gets a new id."
        ),
    )
    metrics: List[MetricBase] = Field(
        None,
        description=(
            "The draft's metrics, replacing the stored ones, as "
            "PUT /api/v1/experiments/{id} takes them, each metric's guardrail "
            "included: a metric sent without one has none."
        ),
    )
    goals: List[VisualGoal] = Field(
        None,
        description=(
            "The draft's goals, replacing the stored ones; its pages and "
            "editor page are kept."
        ),
    )
    mutual_exclusion_group_id: Optional[UUID] = Field(
        None,
        description=(
            "The active exclusion group to put the draft in, or null to take "
            "it out of its group. Changing it needs permission to create "
            "experiments."
        ),
    )
