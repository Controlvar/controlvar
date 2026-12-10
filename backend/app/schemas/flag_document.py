"""
The flag document, format 1 (#2216, beta): every flag and segment of an
installation, in the shapes the API accepts, as one file.

``GET /api/v1/export/flags`` writes it (``backend.app.services.flag_document``).
These models are its structure only: every level refuses a field it does not
name (``extra="forbid"``), and each field has one type. Whether a flag or a
segment could be created from its entry -- the key rule, the value rules, a
split, the rules, the bounds, the segments the rules name -- is
``flag_document.validate_document``'s, which runs the create validators the
routes run.

* ``format`` is ``"controlvar-flags"`` and ``format_version`` the integer
  ``1``: ``true``, ``1.0``, ``"1"`` and any other number are refused. A
  reader of format 1 reads no other version, and a ``format_version`` is
  never reused for another shape.
* ``source`` names the tool and release that wrote the file, ``bucketing``
  the functions that place users in a percentage and in a split, and
  ``conversion`` is null for a file Controlvar wrote.
* A segment is named by its ``id``. A ``rules`` segment has ``rules`` and no
  ``members``; an ``id_list`` segment has ``members`` (sorted, each once) and
  no ``rules``. A field a kind does not have is absent, never null.
* A flag is named by its ``key``. Its ``prerequisites`` are the entries of
  ``PUT /api/v1/feature-flags/{flag_id}/prerequisites``, sorted by key, and
  ``environments`` holds exactly ``production``, ``staging`` and
  ``development``, each what that environment serves.

A flag's id, owner and ``default_value``, its ``variants``, its workspace and
its overrides are never in the document.
"""

from __future__ import annotations

from typing import Any, List, Literal, Optional

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    field_validator,
    model_validator,
)

from backend.app.api.v1.endpoints.flag_prerequisites import Prerequisite
from backend.app.schemas.feature_flag import _flag_value_schema, _split_schema

#: The document's ``format``.
FORMAT = "controlvar-flags"
#: The one ``format_version`` this release reads and writes.
FORMAT_VERSION = 1
#: What ``source.tool`` is in a document Controlvar wrote.
SOURCE_TOOL = "controlvar"
#: The name the export's file is sent with.
FILENAME = "controlvar-flags.json"

#: The most flags, segments and ID-list members (all segments together) one
#: document holds.
MAX_FLAGS = 1_000
MAX_SEGMENTS = 200
MAX_MEMBERS = 100_000

#: The integer 1, and only it: a ``Literal[1]`` alone takes ``true`` and ``1.0``.
FORMAT_VERSION_REFUSED = "format_version must be the integer 1"


class _Strict(BaseModel):
    """A level of the document: a field it does not name is refused."""

    model_config = ConfigDict(extra="forbid")


class FlagDocumentSource(_Strict):
    """The tool and release that wrote the document."""

    tool: str = Field(..., description="`controlvar` for a file Controlvar wrote.")
    version: str = Field(..., description="The release that wrote it.")


class FlagDocumentBucketing(_Strict):
    """How the tool that wrote the document places users."""

    rollout: str = Field(
        ...,
        description="The function that places a user in a percentage: `md5-mod100-v1`.",
    )
    split: str = Field(
        ...,
        description="The function that places a user in a split: `md5-mod100-split-v1`.",
    )


class FlagDocumentNotConverted(_Strict):
    """An item of another tool's file that a converter did not convert."""

    kind: str
    key: str
    reason: str


class FlagDocumentWarning(_Strict):
    """A converted item that differs from its source."""

    key: str
    warning: str


class FlagDocumentConversion(_Strict):
    """What a converter left out or changed."""

    not_converted: List[FlagDocumentNotConverted]
    warnings: List[FlagDocumentWarning]


class FlagDocumentSegment(_Strict):
    """One segment. ``rules`` for a rules segment, ``members`` for an ID-list
    segment; the other is absent."""

    id: str = Field(..., description="The segment's id, as its rules name it.")
    name: str
    description: Optional[str]
    kind: Literal["rules", "id_list"]
    status: Literal["active", "inactive"]
    rules: Optional[Any] = Field(
        None, description="A rules segment's rules; absent for an ID-list segment."
    )
    members: Optional[List[str]] = Field(
        None,
        description=(
            "An ID-list segment's user ids, sorted and each once; absent for a "
            "rules segment."
        ),
    )

    @model_validator(mode="after")
    def fields_of_the_kind(self) -> "FlagDocumentSegment":
        """Each kind's own field is present and the other kind's is absent."""
        sent = self.model_fields_set
        if self.kind == "rules":
            if "rules" not in sent:
                raise ValueError("rules: required for a rules segment")
            if "members" in sent:
                raise ValueError("members: only an id_list segment has members")
        else:
            if "members" not in sent or self.members is None:
                raise ValueError("members: required for an id_list segment")
            if "rules" in sent:
                raise ValueError("rules: an id_list segment has no rules")
        return self


class FlagDocumentEnvironment(_Strict):
    """What a flag serves in one environment."""

    is_active: StrictBool
    rollout_percentage: StrictInt
    targeting_rules: Optional[Any] = Field(
        ..., description="The environment's targeting rules, as stored; null for none."
    )
    split: Optional[Any] = Field(
        ...,
        description="The environment's split; null for none.",
        json_schema_extra=_split_schema(),
    )


class FlagDocumentEnvironments(_Strict):
    """A flag in each of the three environments."""

    production: FlagDocumentEnvironment
    staging: FlagDocumentEnvironment
    development: FlagDocumentEnvironment


class FlagDocumentFlag(_Strict):
    """One flag, named by its key."""

    key: str
    name: str
    description: Optional[str]
    tags: Optional[List[str]]
    value_type: str
    on_value: Any = Field(..., json_schema_extra=_flag_value_schema())
    off_value: Any = Field(..., json_schema_extra=_flag_value_schema())
    archived: StrictBool
    prerequisites: List[Prerequisite] = Field(
        ..., description="The flags this flag requires, sorted by key."
    )
    environments: FlagDocumentEnvironments


class FlagDocument(_Strict):
    """Every flag and segment of an installation (format 1)."""

    format: Literal["controlvar-flags"]
    format_version: Literal[1]
    source: FlagDocumentSource
    bucketing: FlagDocumentBucketing
    conversion: Optional[FlagDocumentConversion] = Field(
        ..., description="null for a file Controlvar wrote."
    )
    segments: List[FlagDocumentSegment] = Field(
        ..., description="The segments that are not archived, by id."
    )
    flags: List[FlagDocumentFlag] = Field(
        ..., description="Every flag, archived ones included, by key."
    )

    @field_validator("format_version", mode="before")
    @classmethod
    def exactly_the_integer_one(cls, value: Any) -> Any:
        """Refuse ``true``, ``1.0`` and anything else that is not an int."""
        if type(value) is not int:
            raise ValueError(FORMAT_VERSION_REFUSED)
        return value
