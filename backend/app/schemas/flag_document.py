"""
The flag document, format 1 (#2216, beta): every flag and segment of an
installation, in the shapes the API accepts, as one file.

``GET /api/v1/export/flags`` writes it (``backend.app.services.flag_document``)
and ``POST /api/v1/feature-flags/import`` reads it
(``backend.app.services.flag_document_import``). These models are its
structure only: every level refuses a field it does not name
(``extra="forbid"``), and each field has one type. Whether a flag or a
segment could be created from its entry -- the key rule, the value rules, a
split, the rules, the bounds, the segments the rules name -- is
``flag_document.validate_document``'s, which runs the create validators the
routes run. A list stops at its first refused item (``fail_fast``), so a
long list of wrong items is one refusal, not one per item.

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

from typing import Any, Dict, List, Literal, Optional, Union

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
from backend.app.core.flag_values import VALUE_TYPES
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
#: The most ``regex`` conditions one document's rules hold: every flag's three
#: environments and every segment together.
MAX_PATTERNS = 500

#: The integer 1, and only it: a ``Literal[1]`` alone takes ``true`` and ``1.0``.
FORMAT_VERSION_REFUSED = "format_version must be the integer 1"

#: How many reasons one flag or segment lists; the rest are counted
#: (``more_reasons``). The same for a row's warnings.
MAX_LISTED_REASONS = 20
#: How many reasons one document lists in all; past it, every later problem
#: still has its row, with its reasons counted only.
MAX_TOTAL_REASONS = 1_000
#: How many entries a whole-document refusal (the import's 422) lists; past
#: it, one last entry counts the rest (``more_problems``).
MAX_LISTED_PROBLEMS = 100

#: A flag's value types, as the document names them.
ValueTypeName = Literal[VALUE_TYPES]  # type: ignore[valid-type]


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

    not_converted: List[FlagDocumentNotConverted] = Field(..., fail_fast=True)
    warnings: List[FlagDocumentWarning] = Field(..., fail_fast=True)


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
        fail_fast=True,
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
    tags: Optional[List[str]] = Field(..., fail_fast=True)
    # One of the four types, checked before anything repeats it: a message
    # that names a flag's type names one of these.
    value_type: ValueTypeName
    on_value: Any = Field(..., json_schema_extra=_flag_value_schema())
    off_value: Any = Field(..., json_schema_extra=_flag_value_schema())
    archived: StrictBool
    prerequisites: List[Prerequisite] = Field(
        ..., description="The flags this flag requires, sorted by key.", fail_fast=True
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
        ..., description="The segments that are not archived, by id.", fail_fast=True
    )
    flags: List[FlagDocumentFlag] = Field(
        ..., description="Every flag, archived ones included, by key.", fail_fast=True
    )

    @field_validator("format_version", mode="before")
    @classmethod
    def exactly_the_integer_one(cls, value: Any) -> Any:
        """Refuse ``true``, ``1.0`` and anything else that is not an int."""
        if type(value) is not int:
            raise ValueError(FORMAT_VERSION_REFUSED)
        return value


# ---------------------------------------------------------------------------
# The import's answer (POST /api/v1/feature-flags/import, beta)
# ---------------------------------------------------------------------------

#: What an import does with one flag or segment.
ImportAction = Literal["create", "replace", "unchanged", "skip", "refuse"]


class FlagImportReason(BaseModel):
    """Why a row is refused, or what it warns of: a code and a sentence that
    holds field names, validated keys and ids, and numbers only."""

    code: str
    message: str


class FlagImportItem(BaseModel):
    """One segment or flag of the document, in its order: named by its id or
    key when that passed validation, otherwise by its place (``flags[12]``)."""

    kind: Literal["segment", "flag"]
    id: Optional[str] = Field(None, description="A segment's id.")
    key: Optional[str] = Field(None, description="A flag's key.")
    position: Optional[str] = Field(
        None, description="The entry's place, when its id or key is not valid."
    )
    action: ImportAction
    changes: List[str] = Field(
        ...,
        description=(
            "The fields a replace sets, by name (`environments.staging.split`); "
            "for a skip, the fields a replace would set."
        ),
    )
    reasons: List[FlagImportReason] = Field(
        ..., description="Why the row is refused; empty for every other action."
    )
    warnings: List[FlagImportReason]
    more_reasons: Optional[int] = Field(
        None, description="How many more reasons there are, past the ones listed."
    )
    more_warnings: Optional[int] = Field(
        None, description="How many more warnings there are, past the ones listed."
    )


class FlagImportSummary(BaseModel):
    """How many rows have each action, and how many flags are re-bucketed."""

    create: int
    replace: int
    unchanged: int
    skip: int
    refuse: int
    rebucketed: int


class FlagImportReport(BaseModel):
    """What an import did (``applied``), or would do (a dry run)."""

    mode: Literal["dry_run", "apply"]
    applied: bool
    import_id: Optional[str] = Field(
        ..., description="The import's id in the audit log; null for a dry run."
    )
    summary: FlagImportSummary
    warnings: List[FlagImportReason] = Field(
        ..., description="What the whole document warns of."
    )
    items: List[FlagImportItem] = Field(
        ..., description="Each segment, then each flag, in the document's order."
    )


class FlagImportRefused(BaseModel):
    """The ``detail`` of an apply that was refused: nothing was written."""

    code: Literal["import_refused"]
    message: str
    applied: Literal[False]
    summary: FlagImportSummary
    warnings: List[FlagImportReason]
    items: List[FlagImportItem]


#: A whole-document refusal's entry, in the shape of every 422.
ValidationEntry = Dict[str, Union[str, List[Union[str, int]]]]
