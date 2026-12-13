"""
Server-side SDK endpoints.

``GET /api/v1/sdk/ruleset`` (beta): every feature flag in the deployment, in
the one normalised shape a server-side SDK evaluates locally. The document and
its rules are described in :mod:`backend.app.services.sdk_ruleset`.

Authentication is an ``X-API-Key`` that carries the ``sdk:ruleset`` scope; any
other valid key gets 403. The ruleset holds the values written into targeting
rules, and the values string, number and json flags serve, so a key with this
scope belongs on a server, never in a browser or a mobile app.

Each response carries ``ETag: "<version>"``. A poll that sends the ETag back in
``If-None-Match`` gets ``304 Not Modified`` with no body while nothing that
affects evaluation has changed.

A key gets the ruleset of its own flag environment (#2011): a production key
the flag rows, a staging or development key what that environment serves for
each flag. The document's format is the same in every environment, and it does
not name one.

The route is ``x-stability: beta``: its shape may still change. The document's
``schema`` integer is how a released SDK recognises a format it does not know.

``GET /api/v1/sdk/relay/keys`` (beta, #2212): the API keys the server accepts
now in the presented key's flag environment, each as the SHA-256 its row
stores and its ``expires_at``, so that a flag relay can tell a key the server
accepts from one it does not without asking the server for each request. The
same scope, refusals, ``ETag`` and ``304`` as the ruleset. No name, owner,
scope or id of a key is in it.

``?schema=2`` (beta) asks for the second format, in which split flags, rules'
own values and prerequisites are local entries
(:mod:`backend.app.services.sdk_ruleset`). With no ``schema``, or exactly one
``schema=1``, the route serves schema 1, byte for byte what it served before
the parameter existed. Any other value, the parameter given twice included,
answers 422 with :data:`SCHEMA_REFUSAL`, after the key's 401 or 403 and before
anything is read. The key decides who may have either format: the same keys,
the same scope.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session, load_only
from starlette.concurrency import run_in_threadpool

from backend.app.api import deps
from backend.app.api.off_loop_route import OffLoopRoute
from backend.app.api.sdk_scope import require_sdk_ruleset_key
from backend.app.models.api_key import APIKey
from backend.app.models.feature_flag import FeatureFlag
from backend.app.models.user import User
from backend.app.services.flag_environment_reads import (
    flags_with_prerequisites,
    prerequisites_of,
    served_flags,
)
from backend.app.services.sdk_ruleset import (
    RULESET_SCHEMA,
    RULESET_SCHEMA_2,
    build_ruleset,
    canonical_json,
    ruleset_version,
)

router = APIRouter(route_class=OffLoopRoute)

#: If-None-Match entries read at most (a poll sends one).
MAX_IF_NONE_MATCH_ENTRIES = 32

#: The one answer to a ``schema`` value the route does not serve. It names
#: the values it does, and never repeats the one sent.
SCHEMA_REFUSAL = "The ruleset schema must be 1 or 2."

#: Each value of ``schema`` the route serves, exactly as sent, and its format.
SCHEMA_VALUES = {"1": RULESET_SCHEMA, "2": RULESET_SCHEMA_2}


# ---------------------------------------------------------------------------
# Response schema (documentation: the route returns the canonical JSON bytes)
# ---------------------------------------------------------------------------


class SdkRulesetCondition(BaseModel):
    """One condition, with the engine's operator name."""

    attribute: str = Field(..., description="Attribute name, as the rule wrote it")
    operator: str = Field(
        ...,
        description=(
            "One of eq, neq, in, not_in, contains, not_contains, starts_with, "
            "ends_with, gt, gte, lt, lte, is_null, is_not_null"
        ),
    )
    value: Any = Field(
        None,
        description=(
            "A string, a number, or a list of strings or of numbers; null for "
            "is_null and is_not_null"
        ),
    )


class SdkRulesetGroup(BaseModel):
    """Conditions and nested groups combined with ``op``."""

    op: Literal["and", "or", "not"]
    conditions: List[SdkRulesetCondition]
    groups: List["SdkRulesetGroup"]


SdkRulesetGroup.model_rebuild()


_RULE_VALUE = (
    "Schema 2 only: the value this rule serves the users it is on for, in "
    "place of the split's or the on value. Present only on a rule that has one."
)


class SdkRulesetRule(BaseModel):
    """A targeting rule, in the order the server tries them."""

    id: str
    rollout_percentage: int
    match: SdkRulesetGroup
    value: Optional[Any] = Field(None, description=_RULE_VALUE)


class SdkRulesetDefaultRule(BaseModel):
    """The rule the server applies when no rule matches (conditions not evaluated)."""

    id: str
    rollout_percentage: int
    value: Optional[Any] = Field(None, description=_RULE_VALUE)


class SdkRulesetSplitEntry(BaseModel):
    """Schema 2: one value of a split and its share of the buckets."""

    value: Any
    weight: int = Field(
        ..., description="A whole number from 0 to 100; the weights add up to 100"
    )


class SdkRulesetPrerequisite(BaseModel):
    """Schema 2: one flag this flag requires, ``{"key", "is": "on"}`` or
    ``{"key", "value"}``."""

    model_config = ConfigDict(populate_by_name=True)

    key: str
    is_on: Optional[Literal["on"]] = Field(
        None, alias="is", description="Met when the flag named is on for the user"
    )
    value: Optional[Any] = Field(
        None,
        description=(
            "Met when the flag named is on for the user and serves this value, "
            "compared as JSON values (3 equals 3.0; true is not 1)"
        ),
    )


class SdkRulesetFlag(BaseModel):
    """One flag. Inactive flags carry only ``key`` and ``active``, plus
    ``value_type`` and ``off_value`` for a string, number or json flag. The
    exception is a flag whose stored values cannot be served: it is a remote
    entry whatever its status, so turning it off reaches a local SDK through
    the SDK's cache of the server's answer (up to 300 s by default)."""

    key: str
    active: bool
    evaluation: Optional[Literal["local", "remote"]] = Field(
        None,
        description=(
            "local: the SDK may evaluate this flag; remote: it asks the server "
            "(no rules or values are included)"
        ),
    )
    rollout_percentage: Optional[int] = None
    rules: Optional[List[SdkRulesetRule]] = None
    default_rule: Optional[SdkRulesetDefaultRule] = None
    value_type: Optional[str] = Field(
        None,
        description=(
            "What the flag serves: string, number, or json (an object or an "
            "array). Present on the local and inactive entries of such a flag; "
            "absent for a boolean flag, which serves true to the users it is on "
            "for and false to everyone else. An SDK that does not know the type "
            "asks the server for that flag's value."
        ),
    )
    on_value: Optional[Any] = Field(
        None,
        description=(
            "What a user the flag is on for gets: a user who matches a rule and "
            "falls inside its percentage, or matches no rule and falls inside "
            "rollout_percentage. Of value_type; on local entries only."
        ),
    )
    off_value: Optional[Any] = Field(
        None,
        description=(
            "What everyone else gets, and what everyone gets while the flag is "
            "off. Of value_type; on local and inactive entries."
        ),
    )
    split: Optional[List[SdkRulesetSplitEntry]] = Field(
        None,
        description=(
            "Schema 2 only: what the users the flag is on for get when no rule "
            "with a value of its own matched them, by split_bucketing, the "
            "entries taking the buckets in order. Present only on a local entry "
            "of a flag that has one."
        ),
    )
    prerequisites: Optional[List[SdkRulesetPrerequisite]] = Field(
        None,
        description=(
            "Schema 2 only: the flags this flag requires, sorted by key, each "
            "evaluated for the same user and context before the rules. The "
            "first one unmet answers enabled false, the off value and reason "
            "prerequisite. Present only on a local entry of a flag that has any."
        ),
    )


class SdkRuleset(BaseModel):
    """The flag ruleset for server-side local evaluation."""

    model_config = ConfigDict(populate_by_name=True)

    ruleset_schema: int = Field(
        ...,
        alias="schema",
        description="Format version. An SDK that does not know it evaluates nothing locally.",
    )
    version: str = Field(
        ..., description="sha256 of the content; the same value as the ETag"
    )
    bucketing: str = Field(
        ...,
        description=(
            "The flag bucketing function: md5-mod100-v1 is "
            "int(md5(user_id + ':' + flag_key), 16) % 100 < percentage"
        ),
    )
    split_bucketing: Optional[str] = Field(
        None,
        description=(
            "Schema 2 only: the split's bucketing function. "
            "md5-mod100-split-v1 is "
            "int(md5(user_id + ':' + flag_key + ':split'), 16) % 100"
        ),
    )
    flags: List[SdkRulesetFlag]


class SdkRelayKey(BaseModel):
    """One API key the server accepts now."""

    hash: str = Field(
        ...,
        description=(
            "sha256 hex of the key, as the server stores it: "
            "sha256(X-API-Key).hexdigest(). Never the key itself."
        ),
    )
    expires_at: Optional[str] = Field(
        None,
        description=(
            "When the key stops being accepted, in UTC (ISO 8601 ending in Z); "
            "null for a key with no expiry"
        ),
    )


class SdkRelayKeys(BaseModel):
    """The API keys of one flag environment, for a flag relay."""

    environment: str = Field(
        ...,
        description=(
            "The flag environment of the presented key (production, staging or "
            "development); every key listed belongs to it"
        ),
    )
    version: str = Field(
        ..., description="sha256 of the content; the same value as the ETag"
    )
    keys: List[SdkRelayKey] = Field(..., description="Sorted by hash")


# ---------------------------------------------------------------------------
# Route
# ---------------------------------------------------------------------------


def if_none_match_hits(header: Optional[str], version: str) -> bool:
    """Whether an ``If-None-Match`` header names the current version.

    Weak comparison (RFC 9110 13.1.2): ``W/`` is ignored, ``*`` matches.
    Only the first :data:`MAX_IF_NONE_MATCH_ENTRIES` entries are read.
    """
    if not header:
        return False
    current = f'"{version}"'
    for raw in header.split(",", MAX_IF_NONE_MATCH_ENTRIES)[:MAX_IF_NONE_MATCH_ENTRIES]:
        tag = raw.strip()
        if tag == "*":
            return True
        if tag.startswith("W/"):
            tag = tag[2:]
        if tag == current:
            return True
    return False


def requested_schema(request: Request) -> int:
    """The ruleset format *request* asks for.

    Every ``schema`` value sent is read (``getlist``), not only the last one:
    none, or exactly one ``1``, is schema 1; exactly one ``2`` is schema 2.
    Anything else, ``02``, ``2.0``, `` 2``, an empty value or the parameter
    given twice (even with the same value), answers 422 with
    :data:`SCHEMA_REFUSAL`. ``Schema`` is another parameter, and is ignored.
    """
    sent = request.query_params.getlist("schema")
    if not sent:
        return RULESET_SCHEMA
    if len(sent) == 1 and sent[0] in SCHEMA_VALUES:
        return SCHEMA_VALUES[sent[0]]
    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=SCHEMA_REFUSAL
    )


@router.get(
    "/ruleset",
    # Documentation only: the route returns a Response, so this is never validated.
    response_model=SdkRuleset,
    summary="Flag ruleset for server-side local evaluation (beta)",
    response_description="Every feature flag, normalised for local evaluation",
    responses={
        status.HTTP_304_NOT_MODIFIED: {
            "description": "If-None-Match names the current version; no body"
        },
        status.HTTP_401_UNAUTHORIZED: {"description": "Missing or invalid API key"},
        status.HTTP_403_FORBIDDEN: {
            "description": "The API key does not carry the sdk:ruleset scope"
        },
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "description": (
                "schema is not exactly one 1 or one 2: "
                '{"detail": "The ruleset schema must be 1 or 2."}'
            )
        },
    },
    openapi_extra={"x-stability": "beta"},
)
async def get_ruleset(
    request: Request,
    db: Session = Depends(deps.get_db),
    api_key: APIKey = Depends(require_sdk_ruleset_key),
    schema: Optional[str] = Query(
        None,
        alias="schema",
        description=(
            "The document's format: 1, the default, or 2 (beta), in which split "
            "flags, rules' own values and prerequisites are local entries. Any "
            "other value, or the parameter given twice, answers 422."
        ),
    ),
) -> Response:
    """
    Every feature flag in the deployment, for a server-side SDK that evaluates
    flags locally.

    **Authentication**: an `X-API-Key` whose scopes include `sdk:ruleset`. A
    valid key without it gets 403. The ruleset contains the values written in
    targeting rules, and the values string, number and json flags serve: keep
    such a key on a server.

    **Caching**: the response carries `ETag`. Send it back in `If-None-Match`
    and an unchanged ruleset answers 304 with no body.

    A flag the SDK may evaluate itself is `"evaluation": "local"` and carries
    its rollout percentage and rules; `"remote"` means ask
    `GET /api/v1/feature-flags/evaluate/{key}`; an inactive flag is
    `{"key", "active": false}`. A string, number or json flag also carries
    `value_type` and its two values: `on_value` and `off_value` on a local
    entry, `off_value` on an inactive one. A remote entry carries no value.
    A flag whose stored values cannot be served is a remote entry whatever its
    status, so switching it off reaches a local SDK only when its cached
    answer from the server expires (up to 300 s by default in the 0.1.1 and
    0.2.0 SDKs); `getAllFlags` always asks the server.

    **`schema`** (beta): none, or `schema=1`, serves the format above.
    `schema=2` serves the second format: a split flag, a flag whose rules
    have values of their own and a flag that requires other flags are local
    entries there, carrying `split`, each rule's `value` and `prerequisites`,
    and the document carries `split_bucketing`. The published SDKs ask for
    schema 1 and evaluate nothing locally from schema 2. Any other value, or
    the parameter given twice, answers 422
    `{"detail": "The ruleset schema must be 1 or 2."}`.
    """
    # Read with getlist: FastAPI keeps only the last of a repeated parameter,
    # and `schema` above is declared for the OpenAPI document alone.
    del schema
    chosen = requested_schema(request)
    # The presented key's environment (#2011), before the close detaches its row.
    environment = api_key.environment
    db.close()
    return await run_in_threadpool(_ruleset_response, request, environment, db, chosen)


def _ruleset_response(
    request: Request,
    environment: str,
    db: Session,
    schema: int = RULESET_SCHEMA,
) -> Response:
    """The ruleset response for *request* in *environment* and format *schema*,
    read on *db*; closes *db*. The version, and so the ETag, is over what that
    environment serves in that format."""
    try:
        # Every column the builder reads, loaded by this one query: a column
        # left out would be loaded by one more query per flag (PF-2).
        flags = (
            db.query(FeatureFlag)
            .options(
                load_only(
                    FeatureFlag.key,
                    FeatureFlag.status,
                    FeatureFlag.rollout_percentage,
                    FeatureFlag.targeting_rules,
                    FeatureFlag.value_type,
                    FeatureFlag.on_value,
                    FeatureFlag.off_value,
                    FeatureFlag.split,
                )
            )
            .all()
        )
        if schema == RULESET_SCHEMA:
            # Which of them require another flag (#2014): one statement,
            # before the side rows, whatever the number of flags.
            with_prerequisites = flags_with_prerequisites(db)
            ruleset = build_ruleset(
                served_flags(db, flags, environment), with_prerequisites
            )
        else:
            # Every flag's list (#2014), in one statement, before the side
            # rows, whatever the number of flags and requirements. A read
            # that fails fails the request: never a document without them.
            prerequisites = prerequisites_of(db, flags)
            ruleset = build_ruleset(
                served_flags(db, flags, environment),
                schema=schema,
                prerequisites=prerequisites,
            )
        headers = {
            "ETag": f'"{ruleset["version"]}"',
            "Cache-Control": "private, no-cache",
        }
        if if_none_match_hits(request.headers.get("if-none-match"), ruleset["version"]):
            return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
        return Response(
            content=canonical_json(ruleset),
            media_type="application/json",
            headers=headers,
        )
    finally:
        db.close()


@router.get(
    "/relay/keys",
    # Documentation only: the route returns a Response, so this is never validated.
    response_model=SdkRelayKeys,
    summary="API keys a flag relay accepts (beta)",
    response_description=(
        "The hash and expiry of every API key the server accepts now in the "
        "presented key's flag environment"
    ),
    responses={
        status.HTTP_304_NOT_MODIFIED: {
            "description": "If-None-Match names the current version; no body"
        },
        status.HTTP_401_UNAUTHORIZED: {"description": "Missing or invalid API key"},
        status.HTTP_403_FORBIDDEN: {
            "description": "The API key does not carry the sdk:ruleset scope"
        },
    },
    openapi_extra={"x-stability": "beta"},
)
async def get_relay_keys(
    request: Request,
    db: Session = Depends(deps.get_db),
    api_key: APIKey = Depends(require_sdk_ruleset_key),
) -> Response:
    """
    The API keys the server accepts now in the presented key's flag
    environment, for a flag relay that answers flag checks on the server's
    behalf.

    **Authentication**: an `X-API-Key` whose scopes include `sdk:ruleset`, as
    for `GET /api/v1/sdk/ruleset`, with the same 401 and 403 answers.

    Each entry is `{"hash", "expires_at"}`: the sha256 hex of a key, which is
    what the server stores, and when it stops being accepted (UTC, or null).
    A key is listed while the server accepts it on the flag routes: it is
    active, not expired, and its owner exists and is active. Keys of other
    environments are not listed. Nothing else about a key is: no name, owner,
    scope or id. The server compares the sha256 of the `X-API-Key` it is sent
    with what it stores, so a listed hash sent as a key is refused with 401.

    **Caching**: the response carries `ETag`. Send it back in `If-None-Match`
    and an unchanged list answers 304 with no body. The list changes when a
    key is created, revoked, deleted or expires, or its owner is deactivated.
    """
    # The presented key's environment, before the close detaches its row.
    environment = api_key.environment
    db.close()
    return await run_in_threadpool(_relay_keys_response, request, environment, db)


def _utc_text(moment: Optional[datetime]) -> Optional[str]:
    """*moment* (naive UTC, as ``api_keys.expires_at`` stores it) as ISO 8601
    ending in ``Z``, with microseconds; ``None`` stays ``None``."""
    if moment is None:
        return None
    return moment.isoformat(timespec="microseconds") + "Z"


def relay_keys_document(db: Session, environment: str) -> Dict[str, Any]:
    """The key list of *environment*, ``version`` included, read on *db*.

    A key is listed when ``deps.get_api_key`` would accept it now: active, not
    past ``expires_at`` (naive UTC, compared as ``APIKey.is_expired`` compares
    it), and owned by a user who exists and is active. Each entry is the
    stored hash and the expiry, nothing else.
    """
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    rows = (
        db.query(APIKey.key, APIKey.expires_at)
        .join(User, User.id == APIKey.user_id)
        .filter(
            APIKey.environment == environment,
            APIKey.is_active.is_(True),
            or_(APIKey.expires_at.is_(None), APIKey.expires_at >= now),
            User.is_active.is_(True),
        )
        .all()
    )
    keys = sorted(
        (
            {"hash": key, "expires_at": _utc_text(expires_at)}
            for key, expires_at in rows
        ),
        key=lambda entry: entry["hash"],
    )
    content: Dict[str, Any] = {"environment": environment, "keys": keys}
    return {**content, "version": ruleset_version(content)}


def _relay_keys_response(request: Request, environment: str, db: Session) -> Response:
    """The key list response for *request* in *environment*, read on *db*;
    closes *db*."""
    try:
        document = relay_keys_document(db, environment)
        headers = {
            "ETag": f'"{document["version"]}"',
            "Cache-Control": "private, no-cache",
        }
        if if_none_match_hits(
            request.headers.get("if-none-match"), document["version"]
        ):
            return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
        return Response(
            content=canonical_json(document),
            media_type="application/json",
            headers=headers,
        )
    finally:
        db.close()
