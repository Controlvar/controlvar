"""Request and response bodies of the alert hook routes (#2217).

The alert an outside monitor sends (:class:`AlertHookAlert`) has three
fields and no other: ``status`` (``triggered`` or ``resolved``), ``alert_id``
(the same for every copy of one alert) and an optional ``title``. The flags
and the percentage are the hook's, never the alert's: a body naming
``flag_keys``, ``rollback_percentage``, ``environment``, ``tags`` or anything
else is refused (422). ``title`` is never refused for what it says: NUL,
control characters and lone surrogates are dropped, it is cut to 200
characters, and it is kept only in the hook's ``last_result``.

A hook is created and changed by a superuser (:class:`AlertHookCreate`,
:class:`AlertHookUpdate`). It covers flags by key (``flag_keys``, stored as
the flags' ids, so a renamed flag stays covered), by tag (``tags``: every flag
whose tags hold one of them exactly, decided when an alert arrives), or both,
and acts in production only.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime
from typing import Annotated, Any, List, Literal, Optional
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

from backend.app.schemas.storable_text import StorableTextModel

# --- the alert ------------------------------------------------------------------

#: ``alert_id``: a letter or digit, then up to 127 letters, digits, ``.``,
#: ``_``, ``:`` or ``-``.
ALERT_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$"
_ALERT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
ALERT_ID_MAX_LENGTH = 128
#: The longest ``title`` kept.
TITLE_MAX_LENGTH = 200
ALERT_STATUSES = ("triggered", "resolved")

STATUS_REFUSED = "status must be triggered or resolved."
ALERT_ID_REFUSED = (
    "alert_id is required: up to 128 characters, the same for every copy of one alert."
)


def clean_title(value: Any) -> Optional[str]:
    """``title`` as it is kept: text only, never refused.

    A value that is not a string is dropped (None). From a string, NUL, every
    other control character and every lone surrogate are dropped, and at most
    :data:`TITLE_MAX_LENGTH` characters are kept. The walk stops once that
    many are kept, so a long title is never read in full.
    """
    if not isinstance(value, str):
        return None
    kept: List[str] = []
    for char in value:
        if len(kept) == TITLE_MAX_LENGTH:
            break
        if unicodedata.category(char) in ("Cc", "Cs"):
            continue
        kept.append(char)
    return "".join(kept)


class AlertHookAlert(BaseModel):
    """An alert sent to an alert hook."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["triggered", "resolved"] = Field(
        ...,
        description=(
            "`triggered` acts on the hook's flags; `resolved` changes nothing."
        ),
    )
    alert_id: str = Field(
        ...,
        min_length=1,
        max_length=ALERT_ID_MAX_LENGTH,
        pattern=ALERT_ID_PATTERN,
        description=(
            "The same for every copy of one alert: a copy the hook has already "
            "acted on changes nothing."
        ),
    )
    title: Optional[str] = Field(
        None,
        description=(
            "Optional. Kept in the hook's `last_result` only, cut to 200 "
            "characters; never refused."
        ),
    )

    @field_validator("status", mode="before")
    @classmethod
    def _status(cls, value: Any) -> Any:
        if not isinstance(value, str) or value not in ALERT_STATUSES:
            raise PydanticCustomError("value_error", STATUS_REFUSED)
        return value

    @field_validator("alert_id", mode="before")
    @classmethod
    def _alert_id(cls, value: Any) -> Any:
        if not isinstance(value, str) or not _ALERT_ID.fullmatch(value):
            raise PydanticCustomError("value_error", ALERT_ID_REFUSED)
        return value

    @field_validator("title", mode="before")
    @classmethod
    def _title(cls, value: Any) -> Optional[str]:
        return clean_title(value)


class AlertFlagResult(BaseModel):
    """What one alert did to one covered flag."""

    key: str
    outcome: Literal["rolled_back", "paused", "unchanged", "failed", "skipped"] = Field(
        ...,
        description=(
            "`rolled_back` (turned off, or lowered to the hook's percentage); "
            "`paused` (nothing to lower, its active rollout schedules "
            "paused); `unchanged`; `failed` (send the alert again); "
            "`skipped` (the hook is inactive)."
        ),
    )
    paused_schedules: List[str] = Field(
        default_factory=list,
        description="The ids of the rollout schedules this alert paused.",
    )


class AlertHookAnswer(BaseModel):
    """The answer to an alert."""

    outcome: Literal[
        "acted",
        "duplicate",
        "resolved",
        "inactive",
        "automatic_rollbacks_off",
        "no_flags",
        "partial",
    ]
    message: str
    flags: List[AlertFlagResult] = Field(default_factory=list)


# --- managing hooks -------------------------------------------------------------

NAME_MAX_LENGTH = 100
#: Most flags one hook names by key.
FLAG_KEYS_MAX = 100
#: Most tags one hook covers flags by.
TAGS_MAX = 20
#: The longest tag a hook takes.
TAG_MAX_LENGTH = 100
#: Characters a name may not hold, besides control characters.
NAME_REFUSED_CHARACTERS = frozenset("<>&")
#: A flag key, as the flags' own schema bounds it.
FlagKey = Annotated[str, Field(min_length=1, max_length=100)]
#: A tag. No rule on its characters beyond storable text: a flag's tags have
#: none, and a hook's tag must be able to match any of them.
HookTag = Annotated[str, Field(min_length=1, max_length=TAG_MAX_LENGTH)]

NAME_REFUSED = "name must not contain a control character or any of < > &."
NO_KEYS_OR_TAGS = (
    "An alert hook covers at least one flag: give flag_keys, tags or both."
)
COVERS_NO_FLAG = (
    "No flag has the key or tag you gave, so this hook would cover no flag."
)
PRODUCTION_ONLY = (
    "An alert hook acts in production only, where a rollback changes a flag's settings."
)


def unknown_flag_key(key: str) -> str:
    """The 422 sentence for a key no flag has."""
    return f"No flag has the key '{key}'."


def name_taken(name: str) -> str:
    """The 409 sentence for a name another hook has."""
    return f"An alert hook named '{name}' already exists."


def _check_name(value: Any) -> Any:
    if isinstance(value, str) and any(
        char in NAME_REFUSED_CHARACTERS or unicodedata.category(char) == "Cc"
        for char in value
    ):
        raise PydanticCustomError("value_error", NAME_REFUSED)
    return value


def each_once(values: List[str]) -> List[str]:
    """*values* with each kept once, in the order given."""
    return list(dict.fromkeys(values))


#: What ``flag_keys`` says in the hook bodies.
FLAG_KEYS_DESCRIPTION = (
    "The keys of the flags the hook covers, at most 100; each must be a flag's "
    "key. Stored as the flags' ids: a renamed flag stays covered."
)
#: What ``tags`` says in the hook bodies.
TAGS_DESCRIPTION = (
    "At most 20 tags of 1-100 characters. The hook also covers every flag whose "
    "tags hold one of them exactly: case and spaces count, and `*` is only the "
    "character. Decided when an alert arrives, so a flag tagged later is "
    "covered from the next alert."
)


class AlertHookCreate(StorableTextModel):
    """A new alert hook: it covers the flags given by key, the flags whose
    tags hold one of its tags, or both, and at least one flag."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(
        ...,
        min_length=1,
        max_length=NAME_MAX_LENGTH,
        description="Unique; no control character or `<`, `>`, `&`.",
    )
    flag_keys: List[FlagKey] = Field(
        default_factory=list,
        max_length=FLAG_KEYS_MAX,
        description=FLAG_KEYS_DESCRIPTION,
    )
    tags: List[HookTag] = Field(
        default_factory=list,
        max_length=TAGS_MAX,
        description=TAGS_DESCRIPTION,
    )
    rollback_percentage: StrictInt = Field(
        0,
        ge=0,
        le=100,
        description=(
            "What an alert rolls each covered flag back to: 0 turns it off, "
            "1-100 lowers its rollout to that percentage."
        ),
    )
    is_active: StrictBool = Field(
        True,
        description=(
            "An inactive hook checks the token and the alert, records the "
            "result, and changes nothing."
        ),
    )
    environment: str = Field("production", description="Only `production` is accepted.")

    @field_validator("name", mode="before")
    @classmethod
    def _name(cls, value: Any) -> Any:
        return _check_name(value)

    @field_validator("tags")
    @classmethod
    def _tags(cls, value: List[str]) -> List[str]:
        return each_once(value)

    @field_validator("environment", mode="before")
    @classmethod
    def _environment(cls, value: Any) -> Any:
        if value != "production":
            raise PydanticCustomError("value_error", PRODUCTION_ONLY)
        return value

    @model_validator(mode="after")
    def _covers_something(self) -> "AlertHookCreate":
        if not self.flag_keys and not self.tags:
            raise PydanticCustomError("value_error", NO_KEYS_OR_TAGS)
        return self


class AlertHookUpdate(StorableTextModel):
    """A change to an alert hook: only the fields sent change.

    ``environment`` cannot change (422), and no field may be sent as null.
    When ``flag_keys`` or ``tags`` is sent, the hook as it would be after the
    change must still cover at least one flag.
    """

    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = Field(
        None, min_length=1, max_length=NAME_MAX_LENGTH, description="Unique."
    )
    flag_keys: Optional[List[FlagKey]] = Field(
        None,
        max_length=FLAG_KEYS_MAX,
        description=f"Replaces the flags given by key. {FLAG_KEYS_DESCRIPTION}",
    )
    tags: Optional[List[HookTag]] = Field(
        None,
        max_length=TAGS_MAX,
        description=f"Replaces the hook's tags. {TAGS_DESCRIPTION}",
    )
    rollback_percentage: Optional[StrictInt] = Field(None, ge=0, le=100)
    is_active: Optional[StrictBool] = None
    environment: Optional[str] = Field(
        None, description="Cannot change: an alert hook acts in production only."
    )

    @field_validator(
        "name",
        "flag_keys",
        "tags",
        "rollback_percentage",
        "is_active",
        mode="before",
    )
    @classmethod
    def _refuse_null(cls, value: Any, info: ValidationInfo) -> Any:
        if value is None:
            raise PydanticCustomError(
                "null_not_allowed", f"{info.field_name} cannot be null"
            )
        if info.field_name == "name":
            return _check_name(value)
        return value

    @field_validator("tags")
    @classmethod
    def _tags(cls, value: Optional[List[str]]) -> Optional[List[str]]:
        return None if value is None else each_once(value)

    @field_validator("environment", mode="before")
    @classmethod
    def _environment(cls, value: Any) -> Any:
        raise PydanticCustomError("value_error", PRODUCTION_ONLY)


class CoveredFlag(BaseModel):
    """A flag a hook covers now."""

    id: UUID
    key: str


class AlertHookResponse(BaseModel):
    """An alert hook. Its token is never shown again after it is created."""

    id: UUID
    name: str
    environment: str
    rollback_percentage: int
    is_active: bool
    tags: List[str] = Field(
        ..., description="The tags the hook covers flags by, as they were given."
    )
    covered_flags: List[CoveredFlag] = Field(
        ...,
        description=(
            "The flags the hook covers now, by key order: those given by key "
            "(a deleted flag drops out) and those whose tags hold one of the "
            "hook's tags, each once."
        ),
    )
    url_path: str = Field(
        ...,
        description=(
            "Where alerts go: append it to the API's address, exactly as given."
        ),
    )
    automatic_rollbacks_enabled: bool = Field(
        ...,
        description=(
            "Whether automatic rollbacks are on (Admin, Safety). While they are "
            "off, an alert pauses the covered flags' rollout schedules and rolls "
            "nothing back."
        ),
    )
    last_received_at: Optional[datetime] = None
    last_result: Optional[dict] = Field(
        None,
        description=(
            "The last alert the hook received: `outcome`, `alert_id`, `status`, "
            "`title` and `flags`."
        ),
    )
    created_at: datetime
    updated_at: datetime


class AlertHookCreated(AlertHookResponse):
    """A new alert hook, with its token: shown this once."""

    token: str = Field(
        ...,
        description=(
            "Send it in the `X-Controlvar-Alert-Token` header. Shown once: only "
            "its digest is stored."
        ),
    )
