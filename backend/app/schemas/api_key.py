"""
Pydantic schemas for user-owned API keys (``/api/v1/api-keys``).

The plaintext key is returned exactly once, in the ``APIKeyCreated`` response
of ``POST /api/v1/api-keys``; only its SHA-256 hash is stored.
"""

from datetime import datetime
from typing import Annotated, List, Optional
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
)

from backend.app.api.datetime_bounds import storable_offset, utc_instant_in_range
from backend.app.core.api_key_scopes import (
    MCP_READ_SCOPE,
    SCOPES_MAX_LENGTH,
    format_scopes,
    has_scope,
    normalise_scope_list,
    parse_scopes,
)
from backend.app.core.flag_environments import PRODUCTION, FlagEnvironmentName
from backend.app.schemas.storable_text import (
    contains_unstorable_text,
    unstorable_text_message,
)

# Length of the visible prefix (``eptk_`` + first 4 hex chars) shown in lists.
KEY_PREFIX_LENGTH = 9

#: The refusal of ``mcp:read`` on a key outside production (#2011).
MCP_READ_NEEDS_PRODUCTION = (
    f"{MCP_READ_SCOPE} needs a production key: the routes it opens read production "
    f"only. Create the key for production, or without {MCP_READ_SCOPE}."
)


class APIKeyCreate(BaseModel):
    """Body for ``POST /api/v1/api-keys``."""

    name: str = Field(..., min_length=1, max_length=100)
    description: Optional[str] = Field(None, max_length=2000)
    # Declared before ``scopes``: pydantic validates in this order, and the
    # check on ``scopes`` reads it.
    environment: FlagEnvironmentName = Field(
        PRODUCTION,
        description=(
            "The flag environment the key works in. It cannot be changed later: "
            "create another key and delete this one."
        ),
    )
    scopes: Optional[List[str]] = Field(
        None, description="Optional list of scope names (stored comma-separated)"
    )
    # An offset the database cannot store answered 500 (#956): 422 instead.
    # A UTC instant outside years 1-9999 also answers 422.
    expires_at: Annotated[
        Optional[datetime],
        AfterValidator(storable_offset),
        AfterValidator(utc_instant_in_range),
    ] = None

    @field_validator("name", mode="before")
    @classmethod
    def _strip_name(cls, v):
        return v.strip() if isinstance(v, str) else v

    @field_validator("name", "description", "scopes", mode="before")
    @classmethod
    def _refuse_unstorable_text(cls, v, info: ValidationInfo):
        # NUL and unpaired surrogates cannot be stored, and the create
        # answered 500 (#2180): 422 at the field, with a message that never
        # repeats the value.
        if contains_unstorable_text(v):
            raise ValueError(unstorable_text_message(info.field_name))
        return v

    @field_validator("scopes", mode="before")
    @classmethod
    def _normalise_scopes(cls, v):
        if v is None:
            return None
        if isinstance(v, str):
            return parse_scopes(v)
        try:
            iter(v)
        except TypeError:
            # false, true, a number: List[str] refuses it with 422
            # (list_type). Iterating it here raised TypeError, a 500 (#957).
            return v
        cleaned = normalise_scope_list(v)
        for scope in cleaned:
            if "," in scope:
                raise ValueError("scope names may not contain commas")
        return cleaned

    @field_validator("scopes", mode="after")
    @classmethod
    def _bound_stored_scopes(cls, v):
        # The stored form is the names joined with commas, in a column of
        # SCOPES_MAX_LENGTH characters: a longer one failed at the insert and
        # answered 500 (#1936). This runs on the final list, whichever shape
        # (list, comma string, object) the before validator was given, and
        # measures exactly what the route stores.
        length = len(format_scopes(v) or "")
        if length > SCOPES_MAX_LENGTH:
            raise ValueError(
                f"scopes joined with commas may be at most {SCOPES_MAX_LENGTH} "
                f"characters; these are {length}"
            )
        return v

    @field_validator("scopes", mode="after")
    @classmethod
    def _mcp_read_is_for_production(cls, v, info: ValidationInfo):
        # The mcp:read routes read production with any key, while an evaluation
        # answers the key's environment, so one key outside production would
        # read one environment and be answered another's (#2011). An
        # environment that was refused is not in ``info.data`` and is refused
        # here too.
        if info.data.get("environment") != PRODUCTION and has_scope(
            format_scopes(v), MCP_READ_SCOPE
        ):
            raise ValueError(MCP_READ_NEEDS_PRODUCTION)
        return v


class APIKeyRead(BaseModel):
    """
    A key as shown in ``GET /api/v1/api-keys``.

    Only the SHA-256 hash of a key is stored, so neither the secret nor its
    prefix can be shown after creation; identify keys by ``id``/``name``.
    """

    id: UUID
    name: str
    description: Optional[str] = None
    scopes: List[str] = []
    is_active: bool
    user_id: UUID
    created_at: datetime
    expires_at: Optional[datetime] = None
    last_used_at: Optional[datetime] = None
    environment: FlagEnvironmentName = Field(
        ..., description="The flag environment the key works in."
    )

    model_config = ConfigDict(from_attributes=True)


class APIKeyCreated(BaseModel):
    """
    ``POST /api/v1/api-keys`` response.

    ``key`` is the plaintext secret and is shown only in this response.
    """

    id: UUID
    name: str
    key: str
    prefix: str
    created_at: datetime
    expires_at: Optional[datetime] = None
    environment: FlagEnvironmentName = Field(
        ..., description="The flag environment the key works in."
    )
