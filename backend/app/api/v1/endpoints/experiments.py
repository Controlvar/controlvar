"""
Experiment API endpoints.

This module provides RESTful API endpoints for creating, reading, updating, and deleting
experiments in the experimentation platform. It implements the core functionality for
AB testing and feature experimentation.
"""

import copy
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Annotated, Any, Dict, List, Optional, Tuple
from uuid import UUID

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Body,
    Depends,
    HTTPException,
    Path,
    Query,
    Response,
    status,
)
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from sqlalchemy import text
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from backend.app.api import deps, experiment_cache
from backend.app.api.error_examples import detail_response, server_error_response
from backend.app.api.off_loop_route import OffLoopRoute, release_request_sessions
from backend.app.api.query_params import MAX_OFFSET, describe_as_int64
from backend.app.api.read_scope import get_current_reader
from backend.app.api.segment_rules import (
    refuse_clone_with_unusable_balance_segments,
    refuse_clone_with_unusable_segments,
    refuse_unusable_balance_segments,
    refuse_unusable_segments,
)
from backend.app.api.v1.endpoints import results as results_endpoints
from backend.app.api.v1.endpoints.power_calculator import OUT_OF_RANGE_MESSAGE
from backend.app.core.balanced_blocks import balance_problem, balance_setting
from backend.app.core.logger import failure_detail, unexpected_failure
from backend.app.core.logging import logger
from backend.app.core.optional_modules import (
    SPLIT_URL_UNAVAILABLE_DETAIL,
    split_url_preview_handler,
    split_url_routing_available,
)
from backend.app.core.permissions import (
    Action,
    ResourceType,
    check_permission,
    get_permission_error_message,
)
from backend.app.core.scheduler import experiment_scheduler
from backend.app.core.stats_engine import ENGINE_VERSION
from backend.app.models.audit_log import ActionType, EntityType
from backend.app.models.compliance_audit_event import AuditAction, AuditOutcome
from backend.app.models.experiment import (
    Experiment,
    ExperimentStatus,
    ExperimentType,
)
from backend.app.models.user import User, UserRole
from backend.app.schemas.decision_criteria import (
    DecisionCriteriaDefaults,
    default_criteria,
)
from backend.app.schemas.decision_record import (
    DECISION_STATUS_REFUSED,
    DecisionRecord,
    DecisionRecordRequest,
)
from backend.app.schemas.experiment import (
    GUARDRAIL_ON_BANDIT_REFUSED,
    ExperimentCreate,
    ExperimentDetailResponse,
    ExperimentListResponse,
    ExperimentResponse,
    ExperimentStartRequest,
    ExperimentUpdate,
    ScheduleConfig,
)
from backend.app.schemas.power_calculator import MAX_COUNT, MAX_VARIANTS
from backend.app.schemas.results import ExperimentResultsResponse
from backend.app.schemas.split_url_config import (
    CHAIN,
    SAME_ENTRY,
    SPLIT_URL_CONFIG_ERROR,
    SplitUrlConfig,
    find_split_url_config_problem,
    split_url_config_problem,
    split_url_conflict,
    split_url_entries,
)
from backend.app.schemas.storable_text import storable_text_param
from backend.app.schemas.visual import VISUAL_CONFIG_ERROR, visual_write_problem
from backend.app.services.analysis_service import (
    DAILY_MEAN_BUSY,
    DAILY_MEAN_BUSY_RESPONSE,
    DAILY_MEAN_RETRY_AFTER_SECONDS,
    AnalysisService,
    DailyMeanBusy,
)
from backend.app.services.audit_log_service import AuditLogService
from backend.app.services.audit_service import (
    AuditService,
    audit_identity,
    audit_snapshot,
    record_experiment_change,
)
from backend.app.services.decision import CriteriaUnreadable, parse_criteria
from backend.app.services.decision_record import (
    audit_value,
    record_from_results,
    ship_target_problem,
    stored_record,
)
from backend.app.services.experiment_guardrails import guardrails_of
from backend.app.services.experiment_service import (
    END_DATE_PASSED,
    SORT_BY_COLUMNS,
    AnalysisConfigError,
    EndDatePassedError,
    ExperimentService,
    RequestFieldError,
    is_experiment_key_conflict,
    record_end_date,
    unarchive_refusal,
)
from backend.app.services.metric_definition import (
    BANDIT_LEAD_WITH_WINDOWS,
    WINDOW_FIELDS,
    as_it_will_be_stored,
    definition_lost,
    every_event,
    holds_a_new_setting,
)
from backend.app.services.metric_definition import windows as metric_windows
from backend.app.services.metric_kinds import (
    MEAN,
    PROPORTION,
    MetricKindRefused,
    analysed_as_share,
    known_kind,
)
from backend.app.services.power_calculator_service import (
    SAMPLE_SIZE_NOT_FINITE_MESSAGE,
    TREATMENT_RATE_CEILING_MESSAGE,
    SampleSizeNotFiniteError,
    sample_size_two_proportions,
)
from backend.app.services.segment_breakdown import NUL_IN_DIMENSION
from backend.app.services.visual import (
    DATED_DRAFT_REFUSED,
    DESIGN_ETAG_MISSING,
    DESIGN_ETAG_STALE,
    SCHEDULED_START_REFUSED,
    VISUAL_CONFIG_REMOVAL_REFUSED,
    carry_over_visual_changes,
    clone_visual_problem,
    design_etag,
    is_visual,
    visual_config_of,
    visual_start_problem,
)

#: ``sort_by`` on the list (#786): the columns, in exact case. The message is
#: the 422's for any other non-empty value; it never repeats the value sent.
SORT_BY_MESSAGE = "sort_by must be one of: " + ", ".join(SORT_BY_COLUMNS)
SORT_BY_DESCRIPTION = (
    "Column to sort by, in exact case: "
    + ", ".join(SORT_BY_COLUMNS)
    + ". An empty value applies no sort; any other value answers 422."
)

#: The states in which ``PUT /experiments/{id}`` accepts ``targeting_rules``
#: (#523). PAUSED only when targeting is the one field sent; see the route.
TARGETING_EDITABLE_STATUSES = frozenset(
    {ExperimentStatus.DRAFT, ExperimentStatus.PAUSED}
)

#: The states in which ``PUT /experiments/{id}`` accepts ``coverage_percentage``
#: (#1932). ACTIVE and PAUSED only when it is the one field sent, and never
#: lower than the stored value; see ``_refuse_coverage_change``.
COVERAGE_EDITABLE_STATUSES = frozenset(
    {ExperimentStatus.DRAFT, ExperimentStatus.ACTIVE, ExperimentStatus.PAUSED}
)

#: What ``PUT /experiments/{id}`` refuses to change once the experiment has left
#: DRAFT, for every role, a superuser included: on presence, so the stored
#: value or null sent back is refused too, with "Cannot update <field> for
#: experiments in <status> status" naming the first match in this order. The
#: variants and metrics, how the results are judged (#580), which users share
#: a group's blocks (#448: decided before the first one is assigned), how
#: the results are analysed: CUPED, sequential testing and Bayesian analysis,
#: each switch with its config (#848), a visual experiment's pages and goals
#: (#1545), how traffic is allocated (#2532): a switch between a fixed
#: split and a bandit changes who sees what, and a bandit's results carry no
#: sample-ratio check; the decision criteria the results are decided
#: from (#2598); and the activation event, which decides whom they count
#: (#2599). ``balance_within`` precedes #848's five, and
#: ``visual_config``, ``optimization_type``, the decision criteria then the
#: activation event come
#: after them, each appended last when it was fixed, so a request this check
#: refused before keeps the field its detail names. ``start_date`` and
#: ``end_date`` are not fields of ``ExperimentUpdate``, so the schema drops
#: them and they never match here; a body naming them changes nothing. Every
#: request field is classified against this list by
#: ``backend/tests/unit/api/test_experiment_update_fields_classified.py``.
FIXED_AFTER_DRAFT = (
    "variants",
    "metrics",
    "start_date",
    "end_date",
    "correction_method",
    "confidence_level",
    "balance_within",
    "variance_reduction_config",
    "sequential_testing_enabled",
    "sequential_testing_config",
    "bayesian_enabled",
    "bayesian_config",
    "visual_config",
    "optimization_type",
    "decision_criteria",
    "activation_event_name",
)

#: An experiment's status changes only through the lifecycle endpoints, which
#: carry each transition's checks (#542). The refusal names them.
STATUS_THROUGH_LIFECYCLE = (
    "status changes through POST /api/v1/experiments/{id}/start, /pause, "
    "/complete or /archive; it cannot be set by an update."
)
STATUS_ON_CREATE = (
    "a new experiment is created as draft; status changes through "
    "POST /api/v1/experiments/{id}/start, /pause, /complete or /archive."
)

# Start refuses a split URL experiment whose configuration cannot split (#393).
# Each text says what to change and where; none carries a URL or names the
# other experiment. ``{id}`` is literal.
SPLIT_URL_START_FIX_HINT = (
    "Change it with PUT /api/v1/experiments/{id}; the dashboard cannot edit "
    "split_url_config."
)
SPLIT_URL_START_NO_CONFIG = (
    "This split URL experiment has no split_url_config, so it cannot start. "
    "Add one with PUT /api/v1/experiments/{id}; the dashboard cannot edit "
    "split_url_config."
)
#: Followed by the configuration's first problem, then the hint.
SPLIT_URL_START_NOT_VALID = "The split_url_config is not valid: "
SPLIT_URL_START_SAME_ENTRY = (
    "Another active split URL experiment already uses the same control page "
    "(host and path) as this experiment. Two active split URL experiments "
    "cannot share a control page. Pause or complete the other one, or change "
    "this experiment's control URL with PUT /api/v1/experiments/{id}; the "
    "dashboard cannot edit split_url_config."
)
SPLIT_URL_START_CHAIN = (
    "Split URL experiments must not chain: this experiment's control page is a "
    "variant page of another active split URL experiment, or one of its "
    "variant pages is the other's control page, so a visitor could be sent "
    "from one test into the other. Pause or complete the other experiment, or "
    "change the URLs here with PUT /api/v1/experiments/{id}; the dashboard "
    "cannot edit split_url_config."
)
#: The one warning for another active split URL experiment that start's
#: checks pass over. The experiment id is the only value in it.
SPLIT_URL_START_CHECK_SKIPPED = (
    "Split URL start check skipped experiment %s: its stored split_url_config "
    "is not valid"
)

# Create router with tag for documentation grouping
router = APIRouter(
    route_class=OffLoopRoute,
    tags=["Experiments"],
    responses={
        status.HTTP_401_UNAUTHORIZED: detail_response(
            "Authentication failed",
            "Not authenticated",
        ),
        status.HTTP_403_FORBIDDEN: detail_response(
            "Permission denied",
            "You don't have permission to view experiments",
        ),
        status.HTTP_500_INTERNAL_SERVER_ERROR: server_error_response(
            "Internal server error",
            "Could not list the experiments (request ID: 3f2b9c1e-5d4a-4e8b-9a61-7c0d2e1f4b8a).",
        ),
    },
)

#: How long a cached experiment detail or result set lives, in seconds.
EXPERIMENT_CACHE_TTL_SECONDS = 3600


# The experiment cache (#428, as #100 for the flags). `deps.get_cache_control`
# hands out a redis.asyncio client, so every call on it is awaited --
# un-awaited, `delete` and `setex` silently do nothing and a plain `for` over
# `scan_iter` raises TypeError, after the change has been committed. The cache
# is best-effort: a Redis error is logged and the request carries on.
async def _cache_get(cache_control: deps.CacheControl, key: str) -> Optional[str]:
    if not (cache_control.enabled and cache_control.redis):
        return None
    try:
        return await cache_control.redis.get(key)
    except Exception as cache_error:
        logger.warning("Experiment cache read failed for %s: %s", key, cache_error)
        return None


async def _cache_set(cache_control: deps.CacheControl, key: str, value: Any) -> None:
    if not (cache_control.enabled and cache_control.redis):
        return
    try:
        await cache_control.redis.setex(
            key, EXPERIMENT_CACHE_TTL_SECONDS, json.dumps(value, default=str)
        )
    except Exception as cache_error:
        logger.warning("Experiment cache write failed for %s: %s", key, cache_error)


async def _invalidate_experiment_cache(
    cache_control: deps.CacheControl, experiment_id: Optional[UUID]
) -> None:
    """Drop the cached detail of ``experiment_id`` and every cached list.

    Lists are keyed per user, but every role sees every experiment (#83), so a
    change drops all of them rather than only the owner's. Called after the
    change is committed, so a Redis error is logged rather than raised.
    """
    if not (cache_control.enabled and cache_control.redis):
        return
    try:
        if experiment_id is not None:
            await cache_control.redis.delete(
                experiment_cache.experiment_detail_cache_key(experiment_id)
            )
        keys = [
            key async for key in cache_control.redis.scan_iter(match="experiments:*")
        ]
        if keys:
            await cache_control.redis.delete(*keys)
    except Exception as cache_error:
        logger.warning("Experiment cache invalidation failed: %s", cache_error)


def _daily_results_cache_key(experiment_id: UUID, metric_id: Optional[UUID]) -> str:
    """The key of one ``GET /{experiment_id}/daily-results`` answer.

    The statistics engine version follows the experiment id, so an answer an
    earlier engine computed is not served after an upgrade (the new engine
    misses it), and ``_computed_results_patterns`` still matches the key.
    """
    metric_part = f":{metric_id}" if metric_id else ""
    return f"experiment_daily_results:{experiment_id}:{ENGINE_VERSION}{metric_part}"


def _segmented_results_cache_key(
    experiment_id: UUID, segment_by: str, metric_id: Optional[UUID]
) -> str:
    """The key of one ``GET /{experiment_id}/segmented-results/{segment_by}``
    answer, with the engine version after the experiment id as in
    ``_daily_results_cache_key``."""
    metric_part = f":{metric_id}" if metric_id else ""
    return (
        f"experiment_segmented_results:{experiment_id}:{ENGINE_VERSION}:"
        f"{segment_by}{metric_part}"
    )


def _computed_results_patterns(experiment_id: UUID) -> List[str]:
    """The keys of ``experiment_id``'s daily and segmented results, which the
    experiment cache holds only with ``CACHE_ENABLED`` on."""
    return [
        f"experiment_daily_results:{experiment_id}*",
        f"experiment_segmented_results:{experiment_id}:*",
    ]


async def _invalidate_computed_results(
    cache_control: deps.CacheControl, experiment_id: UUID
) -> None:
    """Drop every cached answer computed from ``experiment_id``'s metrics.

    None of the keys names the metrics, so after a change to them (a draft's
    conversion window, #1934, an event name) a cached answer would be served
    as computed with the old ones: the results route's cache, which has a
    Redis client of its own, and the daily and segmented results. Called after
    the change is committed, so a Redis error is logged rather than raised.
    Both clients are async: no worker thread is taken while the request's
    session is open.
    """
    await results_endpoints.clear_cached_results(experiment_id)
    if not (cache_control.enabled and cache_control.redis):
        return
    try:
        for pattern in _computed_results_patterns(experiment_id):
            keys = [key async for key in cache_control.redis.scan_iter(match=pattern)]
            if keys:
                await cache_control.redis.delete(*keys)
    except Exception as cache_error:
        logger.warning("Results cache invalidation failed: %s", cache_error)


def _owner_name(db: Session, owner_id: Optional[UUID]) -> Optional[str]:
    """The name ``GET /experiments/{experiment_id}`` gives the owner (#921).

    The owner's full name when they have one, else their username when it
    contains no ``@``, else ``None``; never their email. Nothing refuses a
    username that is an email address, so one shaped like an address is not
    shown. ``None`` too when the experiment has no owner, or the account is
    gone by the time it is looked up. Read on every request, from the
    validated ``owner_id``, and never cached.
    """
    if owner_id is None:
        return None
    owner = db.get(User, owner_id)
    if owner is None:
        return None
    full_name = (owner.full_name or "").strip()
    if full_name:
        return full_name
    username = (owner.username or "").strip()
    if username and "@" not in username:
        return username
    return None


def _status_text(value: Any) -> Optional[str]:
    """An experiment status as its value (``"draft"``) for the audit record."""
    if value is None:
        return None
    return str(getattr(value, "value", value))


def _same_experiment_type(requested: Any, stored: Any) -> bool:
    """Compare an incoming ``experiment_type`` with the stored one by value."""
    return getattr(requested, "value", requested) == getattr(stored, "value", stored)


def _refuse_status(message: str) -> HTTPException:
    """A 422 on ``status`` in the shape of a request-validation error."""
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail=[{"loc": ["body", "status"], "msg": message, "type": "value_error"}],
    )


def _reject_unroutable_split_url(experiment_type: Any) -> None:
    """
    Refuse ``experiment_type=split_url`` when nothing can route it.

    ``ExperimentType.SPLIT_URL`` is a live database enum value and cannot be
    withdrawn cheaply, so a build without the split_url module would otherwise
    happily store a split-URL experiment that never serves a single user. Fail
    loudly at the write instead: 501 says this deployment does not have it.
    """
    if experiment_type is None:
        return
    value = getattr(experiment_type, "value", experiment_type)
    if value != "split_url":
        return
    if split_url_routing_available():
        return
    raise HTTPException(
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        detail=SPLIT_URL_UNAVAILABLE_DETAIL,
    )


def _is_split_url(experiment_type: Any) -> bool:
    return getattr(experiment_type, "value", experiment_type) == "split_url"


def _refuse_split_url_update(
    experiment: Experiment, experiment_in: ExperimentUpdate, fields_sent: set
) -> None:
    """Refuse an update whose result is a split URL experiment that cannot
    split (#393).

    The result is what the request sent, and what is stored for every field
    it left out (a ``variants`` of null changes nothing, so the stored ones
    count). Only a request that sends ``variants``, ``split_url_config`` or
    ``experiment_type`` is checked. The 422 is at the rule's place inside
    ``split_url_config`` when that was sent, else at ``variants``, else at
    ``experiment_type``, with the text create gives.
    """
    if not fields_sent & {"variants", "split_url_config", "experiment_type"}:
        return
    experiment_type = (
        experiment_in.experiment_type
        if "experiment_type" in fields_sent
        else experiment.experiment_type
    )
    if not _is_split_url(experiment_type):
        return
    config = (
        experiment_in.split_url_config
        if "split_url_config" in fields_sent
        else experiment.split_url_config
    )
    if not isinstance(config, SplitUrlConfig) and not config:
        return
    variants = experiment_in.variants if "variants" in fields_sent else None
    if variants is None:
        variants = experiment.variants
    problem = find_split_url_config_problem(config, variants)
    if problem is None:
        return
    if "split_url_config" in fields_sent:
        loc = ["body", "split_url_config", *problem.loc]
    elif "variants" in fields_sent:
        loc = ["body", "variants"]
    else:
        loc = ["body", "experiment_type"]
    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail=[{"loc": loc, "msg": problem.message, "type": SPLIT_URL_CONFIG_ERROR}],
    )


#: The update fields a balanced experiment is judged on (#448).
_BALANCE_FIELDS = frozenset(
    {"balance_within", "variants", "optimization_type", "experiment_type"}
)


def _balance_refusal(experiment: Experiment) -> Optional[str]:
    """Why a stored experiment cannot balance as it is, or None (#448)."""
    return balance_problem(
        balance_setting(experiment),
        optimization_type=getattr(experiment, "optimization_type", None),
        experiment_type=getattr(experiment, "experiment_type", None),
        allocations=[v.traffic_allocation for v in experiment.variants or []],
    )


def _refuse_unbalanceable_update(
    experiment: Experiment, experiment_in: ExperimentUpdate, fields_sent: set
) -> None:
    """Refuse an update whose result balances a bandit, a split URL experiment
    or a split not in steps of 5 (#448), in either order: the setting sent to
    a bandit, or a bandit, a split or a type sent to a balanced experiment.

    The result is what the request sent, and what is stored for every field
    it left out (a ``variants`` of null changes nothing). Only a request that
    sends one of ``_BALANCE_FIELDS`` is judged. The 422 is at
    ``balance_within``, whichever field changed.
    """
    if not fields_sent & _BALANCE_FIELDS:
        return

    def result(name: str) -> Any:
        if name in fields_sent:
            return getattr(experiment_in, name)
        return getattr(experiment, name)

    variants = experiment_in.variants if "variants" in fields_sent else None
    if variants is None:
        variants = experiment.variants or []
    problem = balance_problem(
        result("balance_within"),
        optimization_type=result("optimization_type"),
        experiment_type=result("experiment_type"),
        allocations=[v.traffic_allocation for v in variants],
    )
    if problem is None:
        return
    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail=[
            {"loc": ["body", "balance_within"], "msg": problem, "type": "value_error"}
        ],
    )


def _is_bandit(optimization_type: Any) -> bool:
    """Whether *optimization_type* (sent or stored; null is ``fixed``) is a
    bandit's."""
    return (getattr(optimization_type, "value", optimization_type) or "fixed") != (
        "fixed"
    )


def _guardrail_on_bandit(loc: List[Any]) -> HTTPException:
    """The 422 for a guardrail on a bandit experiment (#2218), at *loc*."""
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail=[
            {
                "loc": ["body", *loc],
                "msg": GUARDRAIL_ON_BANDIT_REFUSED,
                "type": "value_error",
            }
        ],
    )


def _refuse_guardrail_on_bandit_create(experiment_in: ExperimentCreate) -> None:
    """Refuse a new bandit experiment with a metric guardrail (#2218): 422
    at the first metric's ``guardrail``."""
    if not _is_bandit(experiment_in.optimization_type):
        return
    for index, metric in enumerate(experiment_in.metrics or []):
        if metric.guardrail is not None:
            raise _guardrail_on_bandit(["metrics", index, "guardrail"])


def _refuse_guardrail_on_bandit_update(
    db: Session, experiment: Experiment, experiment_in: ExperimentUpdate, fields_sent
) -> None:
    """Refuse an update whose result is a bandit experiment with a metric
    guardrail (#2218): a bandit sent to an experiment whose stored metrics
    have one (422 at ``optimization_type``), or metrics with one sent to a
    bandit (422 at the first one's ``guardrail``). The result is what the
    request sent, and what is stored for what it left out. Only a request
    that sends ``metrics`` or ``optimization_type`` is judged. Both are in
    ``FIXED_AFTER_DRAFT``, whose 400 comes first outside draft, so this
    answers on a draft only; it does not read the status itself, as a second
    line of defence."""
    if not fields_sent & {"metrics", "optimization_type"}:
        return
    if "optimization_type" in fields_sent:
        optimization_type = experiment_in.optimization_type
    else:
        optimization_type = experiment.optimization_type
    if not _is_bandit(optimization_type):
        return
    if "metrics" in fields_sent and experiment_in.metrics is not None:
        for index, metric in enumerate(experiment_in.metrics):
            if metric.guardrail is not None:
                raise _guardrail_on_bandit(["metrics", index, "guardrail"])
        return
    stored = [metric.id for metric in experiment.metric_definitions or []]
    if guardrails_of(db, stored):
        raise _guardrail_on_bandit(["optimization_type"])


#: The 422 for a bandit whose lead metric the bandit does not optimise
#: (#2599): it allocates by a conversion or a mean, never by retention, a
#: ratio or a funnel.
BANDIT_LEAD_KIND_REFUSED = (
    "A bandit experiment's lead metric cannot be a retention, a ratio or a "
    "funnel metric: the bandit allocates by a conversion, revenue, count, "
    "duration or custom metric."
)


def _bandit_lead_refusal(loc: List[Any], message: str) -> HTTPException:
    """The 422 for a bandit's lead metric it cannot optimise, at *loc*."""
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail=[{"loc": ["body", *loc], "msg": message, "type": "value_error"}],
    )


def _metrics_as_stored(
    experiment: Experiment, experiment_in: ExperimentUpdate, fields_sent
) -> List[Any]:
    """The metrics an update leaves on *experiment*, as the write will store
    them (#2599): the metrics the request sent, each window it left out
    carried over from the stored metric of the same name
    (``metric_definition.as_it_will_be_stored``), or the stored metrics when
    it sent none. A check of the lead metric reads these, never the raw
    request, so a save that leaves a stored delay out is judged with it."""
    stored = list(experiment.metric_definitions or [])
    if "metrics" not in fields_sent or experiment_in.metrics is None:
        return stored
    by_name = {metric.name: metric for metric in stored}
    return [
        SimpleNamespace(**as_it_will_be_stored(metric, by_name.get(metric.name)))
        for metric in experiment_in.metrics
    ]


def _bandit_lead_problem(
    optimization_type: Any, metrics: Any
) -> Optional[Tuple[int, str, str]]:
    """``(position, field, sentence)`` of the lead metric in *metrics* when
    the experiment is a bandit and the bandit cannot allocate by its lead,
    else None: a kind that is neither a proportion nor a mean (retention,
    #2599) at its ``metric_type``; a delay or a lookback, which an earlier
    release counts as no conversion, at that window."""
    if not _is_bandit(optimization_type):
        return None
    listed = list(metrics or [])
    lead = AnalysisService.lead_metric(SimpleNamespace(metric_definitions=listed))
    if lead is None:
        return None
    position = next(i for i, metric in enumerate(listed) if metric is lead)
    if known_kind(lead) not in (PROPORTION, MEAN):
        return position, "metric_type", BANDIT_LEAD_KIND_REFUSED
    for field, value in zip(WINDOW_FIELDS, metric_windows(lead)):
        if value is not None:
            return position, field, BANDIT_LEAD_WITH_WINDOWS
    return None


def _refuse_bandit_lead_create(experiment_in: ExperimentCreate) -> None:
    """Refuse a new bandit whose lead metric it cannot allocate by: 422 at
    that metric's ``metric_type``, or at its delay or lookback."""
    problem = _bandit_lead_problem(
        experiment_in.optimization_type, experiment_in.metrics
    )
    if problem is not None:
        position, field, message = problem
        raise _bandit_lead_refusal(["metrics", position, field], message)


def _refuse_bandit_lead_update(
    experiment: Experiment, experiment_in: ExperimentUpdate, fields_sent
) -> None:
    """Refuse an update whose result is a bandit with a lead metric it cannot
    allocate by, the lead judged as stored (``_metrics_as_stored``): at the
    lead's field when the request sent the metrics, else at
    ``optimization_type``. Only a request that sends ``metrics`` or
    ``optimization_type`` is judged (both are in ``FIXED_AFTER_DRAFT``)."""
    if not fields_sent & {"metrics", "optimization_type"}:
        return
    if "optimization_type" in fields_sent:
        optimization_type = experiment_in.optimization_type
    else:
        optimization_type = experiment.optimization_type
    sent = "metrics" in fields_sent and experiment_in.metrics is not None
    problem = _bandit_lead_problem(
        optimization_type, _metrics_as_stored(experiment, experiment_in, fields_sent)
    )
    if problem is None:
        return
    position, field, message = problem
    loc = ["metrics", position, field] if sent else ["optimization_type"]
    raise _bandit_lead_refusal(loc, message)


#: The 422 for decision criteria on a bandit experiment (#2598): the results
#: of a bandit are not decided from criteria.
DECISION_CRITERIA_ON_BANDIT = (
    "A bandit experiment cannot have decision criteria. Send "
    "decision_criteria: null with the bandit, or keep optimization_type fixed."
)
#: The 422 for criteria the verdict could not read with the lead metric the
#: experiment would have: an absolute target above 1 for a conversion lead
#: metric, the one bound the schema cannot check on its own.
DECISION_CRITERIA_FOR_THE_LEAD = (
    "decision_criteria cannot be read with this experiment's lead metric: an "
    "absolute target_effect.value is a share of users when the lead metric is "
    "a conversion, retention or funnel metric, at most 1 (0.02 is 2 "
    "percentage points)."
)
#: The 422 for criteria whose lead metric the results do not decide from
#: (#2599): a kind this version does not analyse, or a lost definition. On a
#: create and a draft's PUT alike, at ``decision_criteria``, in the shape of
#: every other criteria refusal.
DECISION_CRITERIA_LEAD_NOT_DECIDED = (
    "decision_criteria cannot be read with this experiment's lead metric: the "
    "results do not decide from a metric of its kind, or from one whose "
    "definition was lost."
)
#: The refusal that keeps an earlier release from deciding anything from a
#: lead it reads as zero in every arm (#2599): a lead metric that holds a
#: new setting (``metric_definition.holds_a_new_setting``) cannot carry an
#: absolute target, which zero against zero meets (the ROPE's is
#: ``ROPE_ON_NEW_SETTING``). The window fields are named from
#: ``metric_definition.WINDOW_FIELDS``. It names what to send instead and
#: promises no version.
ABSOLUTE_TARGET_ON_NEW_SETTING = (
    "decision_criteria cannot have an absolute target_effect when the lead "
    f"metric has {WINDOW_FIELDS[0]} or {WINDOW_FIELDS[1]} or is a retention "
    "or a funnel metric: send a relative target_effect, or none."
)


def _criteria_problem(
    criteria: Dict[str, Any], optimization_type: Any, metrics: Any
) -> Optional[str]:
    """Why *criteria*, as they would be stored, cannot be set on an experiment
    with *optimization_type* and *metrics* (#2598), or None: a bandit
    (``DECISION_CRITERIA_ON_BANDIT``), or criteria the verdict's own reader,
    ``decision.parse_criteria``, refuses with the lead metric *metrics* give
    (``DECISION_CRITERIA_FOR_THE_LEAD``). The schema has already held them to
    every other bound, so what is stored is what the results can read.

    Whether the lead is a share of users (a conversion, retention or funnel
    metric) is as ``metric_kinds.analysed_as_share`` says (#2599). A lead it refuses (a
    kind the results do not decide from, or a lost definition) is
    ``DECISION_CRITERIA_LEAD_NOT_DECIDED``: a refusal of the criteria, 422
    on a create, on a draft's ``PUT`` and on the visual editor's design save
    (``PATCH /api/v1/visual-editor/sessions/current/experiment``, which
    reaches this through ``_apply_experiment_update``) alike, rather than a
    view's sentence about what it analyses."""
    if _is_bandit(optimization_type):
        return DECISION_CRITERIA_ON_BANDIT
    lead = AnalysisService.lead_metric(
        SimpleNamespace(metric_definitions=list(metrics or []))
    )
    # #2599: a lead that holds a new setting reads as zero in every arm on an
    # earlier release, where an absolute target is met by zero against zero
    # (a keep). Relative targets and none are not.
    target = (criteria or {}).get("target_effect")
    absolute = isinstance(target, dict) and target.get("kind") == "absolute"
    if absolute and lead is not None and holds_a_new_setting(lead):
        return ABSOLUTE_TARGET_ON_NEW_SETTING
    try:
        parse_criteria(criteria, proportion_lead=analysed_as_share(lead))
    except MetricKindRefused:
        return DECISION_CRITERIA_LEAD_NOT_DECIDED
    except CriteriaUnreadable:
        return DECISION_CRITERIA_FOR_THE_LEAD
    return None


def _criteria_refusal(loc: List[Any], message: str) -> HTTPException:
    """The 422 for decision criteria that cannot be set (#2598), at *loc*."""
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail=[{"loc": ["body", *loc], "msg": message, "type": "value_error"}],
    )


def _refuse_criteria_create(experiment_in: ExperimentCreate) -> None:
    """Refuse a new experiment whose decision criteria cannot be decided from
    (#2598): 422 at ``decision_criteria``, beside a bandit, or with an
    absolute target above 1 when the lead metric is a conversion metric."""
    if experiment_in.decision_criteria is None:
        return
    problem = _criteria_problem(
        experiment_in.decision_criteria.model_dump(mode="json"),
        experiment_in.optimization_type,
        experiment_in.metrics,
    )
    if problem is not None:
        raise _criteria_refusal(["decision_criteria"], problem)


def _refuse_criteria_update(
    experiment: Experiment, experiment_in: ExperimentUpdate, fields_sent: set
) -> None:
    """Refuse an update whose result has decision criteria it cannot be
    decided from (#2598), in either order: criteria sent to a bandit, a bandit
    sent to an experiment with criteria, or metrics whose lead the stored
    criteria cannot be read with. The result is what the request sent, and
    what is stored for what it left out: ``decision_criteria: null`` sent with
    a bandit is a bandit without criteria, and is taken. Only a request that
    sends ``decision_criteria``, ``optimization_type`` or ``metrics`` is
    judged. All three are in ``FIXED_AFTER_DRAFT``, whose 400 comes first
    outside draft, so this answers on a draft only. The 422 is at
    ``decision_criteria`` when it was sent, else at ``optimization_type`` for
    a bandit sent, else at ``decision_criteria``."""
    if not fields_sent & {"decision_criteria", "optimization_type", "metrics"}:
        return
    if "decision_criteria" in fields_sent:
        sent = experiment_in.decision_criteria
        criteria = None if sent is None else sent.model_dump(mode="json")
    else:
        criteria = experiment.decision_criteria
    if criteria is None:
        return
    if "optimization_type" in fields_sent:
        optimization_type = experiment_in.optimization_type
    else:
        optimization_type = experiment.optimization_type
    # The lead as the write will store it (#2599): a stored delay that the
    # save leaves out is kept, so it is judged with it.
    metrics = _metrics_as_stored(experiment, experiment_in, fields_sent)
    problem = _criteria_problem(criteria, optimization_type, metrics)
    if problem is None:
        return
    bandit_sent = (
        problem == DECISION_CRITERIA_ON_BANDIT and "optimization_type" in fields_sent
    )
    if bandit_sent and "decision_criteria" not in fields_sent:
        raise _criteria_refusal(["optimization_type"], problem)
    raise _criteria_refusal(["decision_criteria"], problem)


#: The refusal of a Bayesian ROPE on a lead metric that holds a new setting
#: (#2599): an earlier release reads that lead as zero in every arm, which a
#: ROPE reads as equivalent (a stop). It names what to send instead and
#: promises no version.
ROPE_ON_NEW_SETTING = (
    f"bayesian_config cannot have a rope when the lead metric has "
    f"{WINDOW_FIELDS[0]} or {WINDOW_FIELDS[1]} or is a retention or a funnel "
    "metric: send rope: null."
)


def _rope_refusal(message: str) -> HTTPException:
    """The 422 at ``bayesian_config`` for a ROPE that cannot be set."""
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail=[
            {"loc": ["body", "bayesian_config"], "msg": message, "type": "value_error"}
        ],
    )


def _rope_of(config: Any) -> Any:
    """The ``rope`` of a Bayesian config, sent (a model) or stored (a dict)."""
    if config is None:
        return None
    if isinstance(config, dict):
        return config.get("rope")
    return getattr(config, "rope", None)


def _rope_problem(config: Any, metrics: Any) -> Optional[str]:
    """``ROPE_ON_NEW_SETTING`` when *config* has a ROPE and the lead metric of
    *metrics* holds a new setting (#2599): an earlier release reads that lead
    as zero in every arm, which a ROPE reads as equivalent (a stop). Else
    None."""
    if _rope_of(config) is None:
        return None
    lead = AnalysisService.lead_metric(
        SimpleNamespace(metric_definitions=list(metrics or []))
    )
    if lead is not None and holds_a_new_setting(lead):
        return ROPE_ON_NEW_SETTING
    return None


def _refuse_rope_create(experiment_in: ExperimentCreate) -> None:
    """Refuse a new experiment whose Bayesian ROPE its lead metric cannot
    carry (``_rope_problem``): 422 at ``bayesian_config``."""
    problem = _rope_problem(experiment_in.bayesian_config, experiment_in.metrics)
    if problem is not None:
        raise _rope_refusal(problem)


def _refuse_rope_update(
    experiment: Experiment, experiment_in: ExperimentUpdate, fields_sent: set
) -> None:
    """Refuse an update whose result has a Bayesian ROPE its lead metric, as
    stored (``_metrics_as_stored``), cannot carry, in either order: a ROPE
    sent to an experiment whose lead holds a new setting, or such metrics sent
    to one with a stored ROPE. 422 at ``bayesian_config``. Only a request
    that sends ``bayesian_config`` or ``metrics`` is judged (both are in
    ``FIXED_AFTER_DRAFT``)."""
    if not fields_sent & {"bayesian_config", "metrics"}:
        return
    if "bayesian_config" in fields_sent:
        config = experiment_in.bayesian_config
    else:
        config = experiment.bayesian_config
    problem = _rope_problem(
        config, _metrics_as_stored(experiment, experiment_in, fields_sent)
    )
    if problem is not None:
        raise _rope_refusal(problem)


#: The 422 for an activation event on a bandit experiment (#2599): a bandit
#: allocates by every user it assigned.
ACTIVATION_ON_BANDIT = (
    "A bandit experiment cannot have an activation event. Send "
    "activation_event_name: null with the bandit, or keep optimization_type "
    "fixed."
)


def _activation_is_a_metric_event(metric_name: Any) -> str:
    """The 422 for an activation event that a metric counts (#2599)."""
    return (
        f'activation_event_name is an event the metric "{metric_name}" counts, '
        "so the results would count only users who had already sent it. Use an "
        "event no metric of the experiment counts."
    )


def _activation_problem(
    event_name: Optional[str], optimization_type: Any, metrics: Any
) -> Optional[str]:
    """Why *event_name* cannot be the activation event of an experiment with
    *optimization_type* and *metrics* (as stored, or as they will be: #2599),
    or None: a bandit, or an event that one of the metrics counts (a ratio's
    numerator or denominator and every step of a funnel included), named by
    the first metric that does."""
    if event_name is None:
        return None
    if _is_bandit(optimization_type):
        return ACTIVATION_ON_BANDIT
    for metric in metrics:
        if event_name in every_event(metric):
            return _activation_is_a_metric_event(getattr(metric, "name", None))
    return None


def _activation_refusal(loc: List[Any], message: str) -> HTTPException:
    """The 422 for an activation event that cannot be set (#2599), at *loc*."""
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail=[{"loc": ["body", *loc], "msg": message, "type": "value_error"}],
    )


def _refuse_activation_create(experiment_in: ExperimentCreate) -> None:
    """Refuse a new experiment whose activation event cannot be set
    (``_activation_problem``): 422 at ``activation_event_name``."""
    problem = _activation_problem(
        experiment_in.activation_event_name,
        experiment_in.optimization_type,
        [
            SimpleNamespace(**as_it_will_be_stored(metric, None))
            for metric in experiment_in.metrics or []
        ],
    )
    if problem is not None:
        raise _activation_refusal(["activation_event_name"], problem)


def _refuse_activation_update(
    experiment: Experiment, experiment_in: ExperimentUpdate, fields_sent: set
) -> None:
    """Refuse an update whose result has an activation event it cannot have
    (``_activation_problem``), in either order: the event sent to a bandit or
    beside a metric that counts it, or a bandit or such a metric sent to an
    experiment with the event stored. The result is what the request sent,
    and what is stored for what it left out. Only a request that sends one of
    the three fields is judged; all three are in ``FIXED_AFTER_DRAFT``, whose
    400 comes first outside draft. The 422 is at ``activation_event_name``
    when it was sent, else at the field that was."""
    if not fields_sent & {"activation_event_name", "optimization_type", "metrics"}:
        return
    if "activation_event_name" in fields_sent:
        event_name = experiment_in.activation_event_name
    else:
        event_name = experiment.activation_event_name
    if "optimization_type" in fields_sent:
        optimization_type = experiment_in.optimization_type
    else:
        optimization_type = experiment.optimization_type
    problem = _activation_problem(
        event_name,
        optimization_type,
        _metrics_as_stored(experiment, experiment_in, fields_sent),
    )
    if problem is None:
        return
    if "activation_event_name" in fields_sent:
        loc = "activation_event_name"
    elif problem == ACTIVATION_ON_BANDIT and "optimization_type" in fields_sent:
        loc = "optimization_type"
    else:
        loc = "metrics" if "metrics" in fields_sent else "activation_event_name"
    raise _activation_refusal([loc], problem)


def _end_transaction_on_refusal(db: Session) -> None:
    """Roll *db* back as a 4xx is raised, so a row read for update is freed at
    once (#1545). Defence in depth: with production's async ``get_db``,
    FastAPI (0.141.1) unwinds the request's dependencies, closing the
    session, before it writes the error response, so the row is already free
    when the response starts even without this. A rollback that fails is
    logged, never raised over the refusal."""
    try:
        db.rollback()
    except Exception as error:  # the refusal is the answer, not this
        logger.warning(
            "Rollback after a refused request failed (%s)", type(error).__name__
        )


#: How long PUT /{experiment_id} with visual_config or coverage_percentage, and
#: PUT /{experiment_id}/schedule with a start date, wait for another transaction's
#: hold on the experiment's row (``_read_row_for_update``) before they give up
#: with a database error (a 500). The bound and the pattern are users.py's
#: (``SUPERUSER_LOCK_TIMEOUT``): these handlers run on the API's event loop, so
#: a wait holds every other request for as long as it lasts.
EXPERIMENT_ROW_LOCK_TIMEOUT = "5s"


def _read_row_for_update(db: Session, experiment_id: UUID) -> Optional[Experiment]:
    """Read the experiment's row again, for update, and refresh the object the
    session already holds with it (#1545). None if the row is gone.

    FOR NO KEY UPDATE (``key_share=True``): it excludes the other route's read
    and every write of the row, and not the FOR KEY SHARE that an insert of a
    row referencing the experiment (an assignment, an event) holds. Called
    after the route's role and state checks, so a caller they refuse never
    waits on the row, and with no ``await`` between this call and the commit.
    A wait longer than ``EXPERIMENT_ROW_LOCK_TIMEOUT`` ends the request with a
    database error (a 500), as on users.py's superuser rows.
    """
    # The value is the module constant above, never request data.
    db.execute(text(f"SET LOCAL lock_timeout = '{EXPERIMENT_ROW_LOCK_TIMEOUT}'"))  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text  # fmt: skip
    return (
        db.query(Experiment)
        .filter(Experiment.id == experiment_id)
        .with_for_update(key_share=True)
        .populate_existing()
        .first()
    )


def _refuse_fields_fixed_after_draft(
    experiment: Experiment, update_data: Dict[str, Any]
) -> None:
    """400 when *experiment* is not a draft and *update_data* carries one of
    ``FIXED_AFTER_DRAFT``. Presence, not difference: re-sending the stored
    value is refused too."""
    if experiment.status == ExperimentStatus.DRAFT:
        return
    for field in FIXED_AFTER_DRAFT:
        if field in update_data:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Cannot update {field} for experiments in {experiment.status.value} status",
            )


def _refuse_coverage_change(experiment: Experiment, coverage: int, alone: bool) -> None:
    """400 when *experiment*, as read, may not take traffic coverage
    *coverage* (#1932). *alone* is whether ``coverage_percentage`` is the one
    field the client sent. For every role, a superuser included:

    * DRAFT: any value, with any other fields;
    * ACTIVE or PAUSED: only alone, and not lower than the stored value (an
      equal value is accepted): people already in keep their variant, so a
      lower value would take nobody out;
    * COMPLETED or ARCHIVED: refused.

    The route runs it on the row it first read, before the role guard, and
    again on the row read for update, so a start, completion or raise
    committed in between decides the answer."""
    state = experiment.status.value
    if experiment.status not in COVERAGE_EDITABLE_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "coverage_percentage can be changed only while the experiment "
                f"is draft, active or paused; it is {state}."
            ),
        )
    if experiment.status == ExperimentStatus.DRAFT:
        return
    if not alone:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"While the experiment is {state}, coverage_percentage can be "
                "changed only on its own; send it without other fields."
            ),
        )
    if coverage < experiment.coverage_percentage:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "coverage_percentage can only be raised once the experiment has "
                f"started; it is {experiment.coverage_percentage}. People "
                "already in the experiment keep their variant, so a lower value "
                "would take nobody out. Pause or complete the experiment to "
                "stop enrolling."
            ),
        )


def _visual_refusal(loc: List[Any], message: str, error_type: str) -> HTTPException:
    """A 422 in the shape of a request-validation error, at *loc*."""
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail=[{"loc": ["body", *loc], "msg": message, "type": error_type}],
    )


def _field_refusal(error: RequestFieldError) -> HTTPException:
    """The service's refusal of a request field, as a request-validation
    error at the field it names."""
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail=[{"loc": list(error.loc), "msg": error.msg, "type": error.type}],
    )


#: The fields of an update whose result a visual design rule reads, in the
#: order a refusal names the one it is placed at when the rule's own field
#: was not sent.
_VISUAL_RULE_FIELDS = ("visual_config", "variants", "metrics", "experiment_type")


def _refuse_visual_update(
    experiment: Experiment, update_data: Dict[str, Any], fields_sent: set
) -> None:
    """A visual experiment's rules on the result of an update (#1545).

    Refused with 422 at ``["body", "visual_config"]`` (C1): ``visual_config:
    null`` on a visual draft, and ``visual_config`` on a draft that has a
    scheduled start. Then a variants list is completed with the stored page
    changes of each variant it left them out of (S1's carry-over, in place),
    and the result -- what the request sent, and what is stored for every
    field it left out -- is held to ``visual_write_problem``.
    """
    stored_config = visual_config_of(experiment)
    if "visual_config" in fields_sent:
        sent = update_data.get("visual_config")
        if sent is None and stored_config is not None:
            raise _visual_refusal(
                ["visual_config"], VISUAL_CONFIG_REMOVAL_REFUSED, VISUAL_CONFIG_ERROR
            )
        if sent is not None and experiment.start_date is not None:
            raise _visual_refusal(
                ["visual_config"],
                DATED_DRAFT_REFUSED.format(id=experiment.id),
                VISUAL_CONFIG_ERROR,
            )
    if update_data.get("variants") is not None:
        update_data["variants"] = carry_over_visual_changes(
            experiment.variants, update_data["variants"]
        )
    if not fields_sent & set(_VISUAL_RULE_FIELDS):
        return

    def merged(field: str, stored: Any) -> Any:
        value = update_data.get(field)
        return stored if value is None else value

    visual_config = (
        update_data.get("visual_config")
        if "visual_config" in update_data
        else stored_config
    )
    stored_variants = [
        {
            "is_control": getattr(v, "is_control", False),
            "visual_changes": getattr(v, "visual_changes", None),
        }
        for v in experiment.variants
    ]
    problem = visual_write_problem(
        merged("experiment_type", experiment.experiment_type),
        visual_config,
        merged("variants", stored_variants),
        merged("metrics", experiment.metric_definitions),
    )
    if problem is None:
        return
    loc, message, error_type = problem
    if loc[0] not in fields_sent:
        loc = (next(f for f in _VISUAL_RULE_FIELDS if f in fields_sent),)
    raise _visual_refusal(list(loc), message, error_type)


def _split_url_start_refusal(db: Session, experiment: Experiment) -> Optional[str]:
    """Why a split URL experiment cannot start, as start's 400 text, or None.

    In order: it has no configuration; its configuration fails
    ``split_url_config_problem``; another active split URL experiment has the
    same entry (control URL host and path); the two would chain. Another
    active split URL experiment whose stored configuration fails the rules is
    skipped, with one warning, and never makes this raise.
    """
    if not _is_split_url(experiment.experiment_type):
        return None
    if not experiment.split_url_config:
        return SPLIT_URL_START_NO_CONFIG
    problem = split_url_config_problem(experiment.split_url_config, experiment.variants)
    if problem is not None:
        return SPLIT_URL_START_NOT_VALID + problem + " " + SPLIT_URL_START_FIX_HINT
    mine = split_url_entries(experiment.split_url_config, experiment.variants)
    if mine is None:
        # No control variant: start has already refused that.
        return None

    others = (
        db.query(Experiment)
        .filter(
            Experiment.experiment_type == ExperimentType.SPLIT_URL,
            Experiment.status == ExperimentStatus.ACTIVE,
            Experiment.id != experiment.id,
        )
        .order_by(Experiment.id)
        .all()
    )
    conflicts = set()
    for other in others:
        theirs = split_url_entries(other.split_url_config, other.variants)
        if theirs is None:
            logger.warning(SPLIT_URL_START_CHECK_SKIPPED, other.id)
            continue
        conflicts.add(split_url_conflict(mine, theirs))
    if SAME_ENTRY in conflicts:
        return SPLIT_URL_START_SAME_ENTRY
    if CHAIN in conflicts:
        return SPLIT_URL_START_CHAIN
    return None


@router.get(
    "/",
    response_model=ExperimentListResponse,
    summary="List experiments",
    response_description="Returns a paginated list of experiments",
)
async def list_experiments(
    db: Session = Depends(deps.get_db),
    # A sign-in, or an API key with the mcp:read scope (read_scope.py).
    current_user: User = Depends(get_current_reader),
    cache_control: Dict[str, Any] = Depends(deps.get_cache_control),
    status_filter: Optional[str] = Query(
        None,
        description="Filter by experiment status (draft, active, paused, completed, archived)",
    ),
    skip: int = Query(
        0,
        ge=0,
        le=MAX_OFFSET,
        description="Number of records to skip for pagination",
        json_schema_extra=describe_as_int64,
    ),
    limit: int = Query(
        100, ge=1, le=500, description="Maximum number of records to return"
    ),
    search: Optional[str] = Query(
        None, description="Search term to filter experiment names and descriptions"
    ),
    sort_by: Optional[str] = Query("created_at", description=SORT_BY_DESCRIPTION),
    sort_order: Optional[str] = Query("desc", description="Sort order (asc, desc)"),
) -> ExperimentListResponse:
    """
    List experiments with filtering and pagination.

    This endpoint retrieves a list of experiments based on the provided filters.
    Regular users only see their own experiments, while superusers can see all experiments.

    The results are paginated and can be sorted by various fields.

    - **status_filter**: Filter experiments by their current status
    - **skip/limit**: Pagination parameters
    - **search**: Filter experiments by name or description
    - **sort_by/sort_order**: Control the ordering of results

    Returns:
        ExperimentListResponse: Paginated list of experiments with total count
    """
    # Every other verb in this file checks its permission -- CREATE at :253,
    # READ at :375, DELETE at :732, UPDATE at :1012 -- and the equivalent
    # feature-flag endpoint checks LIST at feature_flags.py:123. This one
    # checked nothing: `get_current_active_user` establishes that the caller is
    # authenticated and not disabled, and that was the whole gate.
    #
    # It went unnoticed because the ownership filter below was doing the access
    # control by accident: a caller with no business listing experiments still
    # only saw their own. That makes the omission invisible until someone
    # widens the scoping -- which is exactly what #83 asks for.
    if not check_permission(current_user, ResourceType.EXPERIMENT, Action.LIST):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not authorized to list experiments",
        )

    # After the permission check, so a caller who may not list learns nothing
    # about the columns; before the `try`, whose `except Exception` would turn
    # this 422 into a 500 (#786).
    if sort_by and sort_by not in SORT_BY_COLUMNS:
        raise RequestValidationError(
            [{"type": "enum", "loc": ("query", "sort_by"), "msg": SORT_BY_MESSAGE}]
        )

    try:
        # Create experiment service
        experiment_service = ExperimentService(db)

        # Everyone the LIST check above admitted sees the whole platform.
        #
        # This used to branch on `is_superuser`: a superuser saw everything,
        # everyone else only rows they owned. That is a second access model
        # sitting on top of the role table, and it contradicts it -- all four
        # roles carry Action.LIST on experiments, and ANALYST exists precisely
        # to "view all data but not create or modify". An analyst
        # saw an empty platform (#83).
        #
        # A deployment is single tenant (founder, 2026-09-21), so "all
        # experiments" is the whole of what this installation holds. Tenant
        # isolation is the workspaces module's job: `Experiment.workspace_id`
        # is a bare indexed UUID that core never filters on, and if scoping is
        # ever wanted here it belongs there, keyed on membership, not on who
        # happens to have created a row.
        experiments = experiment_service.get_experiments(
            skip=skip,
            limit=limit,
            status=status_filter,
            search=search,
            sort_by=sort_by,
            sort_order=sort_order,
        )
        total = experiment_service.count_experiments(
            status=status_filter, search=search
        )

        # Create response
        return ExperimentListResponse(
            items=[ExperimentResponse.model_validate(exp) for exp in experiments],
            total=total,
            skip=skip,
            limit=limit,
        )
    except HTTPException:
        # Let deliberate 4xx responses through instead of wrapping them in a 500.
        raise
    except Exception as e:
        raise unexpected_failure(
            e, "Experiment list", "Could not list the experiments", db=db, logger=logger
        )


#: The fixed message for a create that failed for any reason other than a
#: key the caller chose already being taken.
CREATE_FAILED = "Something went wrong while creating the experiment"


@router.post(
    "/",
    response_model=ExperimentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create experiment",
    response_description="Returns the created experiment",
)
async def create_experiment(
    experiment_in: ExperimentCreate = Body(..., description="Experiment creation data"),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
    _: User = Depends(deps.require_experiment_create),
    cache_control: Dict[str, Any] = Depends(deps.get_cache_control),
) -> ExperimentResponse:
    """
    Create new experiment.

    This endpoint allows users to create a new experiment with variants and metrics.
    The created experiment is owned by the current user.

    A new experiment is always created as `draft`. `status` may be left out or
    sent as `"draft"`; any other value is refused with 422. Start it with
    `POST /api/v1/experiments/{id}/start`.

    `decision_criteria` (beta, #2598) is stored only when sent: left out or
    null, the experiment has none. A key it leaves out is stored with its
    default (`GET /api/v1/experiments/decision-defaults`).

    `activation_event_name` (beta) makes the results count only the assigned
    users who sent that event, from their first one. It is refused with 422
    on a bandit experiment, and when a metric of the experiment counts the
    same event.

    Returns:
        ExperimentResponse: The created experiment

    Raises:
        HTTPException 422: If the experiment data is invalid, `status` is
            anything other than `draft`, or a bandit experiment has a metric
            guardrail or decision criteria; or the decision criteria have an
            absolute target above 1 and the lead metric is a conversion metric
        HTTPException: If creation fails
    """
    # Role decides, not the username: this used to gate on the substring
    # "viewer" appearing in `username`, which both let a VIEWER named e.g.
    # "alice" create experiments and blocked a DEVELOPER named "viewer.smith".
    if not check_permission(current_user, ResourceType.EXPERIMENT, Action.CREATE):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=get_permission_error_message(ResourceType.EXPERIMENT, Action.CREATE),
        )

    # Refused, not silently replaced by DRAFT (#542): a client that asked for
    # an ACTIVE experiment must learn it did not get one.
    if _status_text(experiment_in.status) != ExperimentStatus.DRAFT.value:
        raise _refuse_status(STATUS_ON_CREATE)

    _reject_unroutable_split_url(getattr(experiment_in, "experiment_type", None))

    # A bandit has no metric guardrail (#2218), and optimises a lead metric
    # it can count (#2599).
    _refuse_guardrail_on_bandit_create(experiment_in)
    _refuse_bandit_lead_create(experiment_in)

    # Nor decision criteria, and the criteria can be read with the lead
    # metric (#2598).
    _refuse_criteria_create(experiment_in)

    # Nor a ROPE on a lead that holds a new setting (#2599); an absolute
    # target on one is the criteria's refusal above.
    _refuse_rope_create(experiment_in)

    # Nor an activation event on a bandit, or one that a metric counts (#2599).
    _refuse_activation_create(experiment_in)

    # Every segment the rules name exists and is active (#440).
    refuse_unusable_segments(db, experiment_in.targeting_rules)
    # So is every segment the experiment balances within (#448).
    refuse_unusable_balance_segments(db, experiment_in.balance_within)

    try:
        # Create experiment service
        experiment_service = ExperimentService(db)

        # Set owner_id to current user
        experiment_data = experiment_in.model_dump()
        experiment_data["owner_id"] = current_user.id

        # Ensure status is a string (convert enum to value if needed)
        if "status" in experiment_data:
            if isinstance(experiment_data["status"], ExperimentStatus):
                experiment_data["status"] = experiment_data["status"].value
            elif not isinstance(experiment_data["status"], str):
                # Default to DRAFT if invalid status
                experiment_data["status"] = "draft"

        # Create experiment
        try:
            experiment = experiment_service.create_experiment(
                obj_in=ExperimentCreate(**experiment_data),
                user_id=current_user.id,  # Add the user_id parameter
            )
        except RequestFieldError as err:
            raise _field_refusal(err) from None

        # Compliance audit logging (non-fatal)
        try:
            # The service returns the experiment as a dict, not a model, so
            # getattr() alone recorded neither the id nor the name.
            if isinstance(experiment, dict):
                exp_id, exp_name = experiment.get("id"), experiment.get("name")
            else:
                exp_id = getattr(experiment, "id", None)
                exp_name = getattr(experiment, "name", None)
            audit = AuditLogService(db)
            audit.log(
                action=AuditAction.CREATE,
                resource_type="experiment",
                outcome=AuditOutcome.SUCCESS,
                resource_id=str(exp_id) if exp_id else None,
                actor_id=str(current_user.id) if current_user else None,
                new_value={"name": exp_name},
            )
            # log() only flushes, and the create above has already committed, so
            # without this the record is rolled back when the session closes.
            db.commit()
        except Exception as _audit_err:
            db.rollback()
            logger.warning(
                "Compliance audit logging failed for experiment create (%s)",
                type(_audit_err).__name__,
            )

        created_id = (
            experiment.get("id")
            if isinstance(experiment, dict)
            else getattr(experiment, "id", None)
        )
        record_experiment_change(
            db, current_user, ActionType.EXPERIMENT_CREATE, created_id
        )

        await _invalidate_experiment_cache(cache_control, None)

        return ExperimentResponse.model_validate(experiment)
    except HTTPException:
        # Let deliberate 4xx responses through instead of wrapping them in a 500.
        raise
    except (IntegrityError, DataError) as e:
        # The database refused the request's own data. Roll back first so the
        # session stays usable, then answer without the driver's text: that
        # goes to the server log only, tied to the request ID.
        db.rollback()
        key = experiment_in.key
        if key is not None and is_experiment_key_conflict(e):
            # Only a key the caller chose is named. A generated key that
            # collides is not theirs: the service has already tried other
            # keys (#388), and if every one was taken it takes the generic
            # answer below.
            logger.info("Experiment create refused: key %r already exists", key)
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"An experiment with the key '{key}' already exists.",
            )
        logger.exception("Experiment create failed (%s)", type(e).__name__)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=failure_detail(CREATE_FAILED),
        )
    except Exception as e:
        raise unexpected_failure(
            e, "Experiment create", CREATE_FAILED, db=db, logger=logger
        )


# Declared before GET /{experiment_id}: declared after it, that route takes
# "decision-defaults" for an experiment id and answers 422.
@router.get(
    "/decision-defaults",
    response_model=DecisionCriteriaDefaults,
    summary="Get the default decision criteria (beta)",
    response_description="The decision criteria stored for an empty object",
    openapi_extra={"x-stability": "beta"},
)
async def get_decision_defaults(
    current_user: User = Depends(deps.get_current_active_user),
) -> DecisionCriteriaDefaults:
    """
    The default decision criteria (beta, #2598).

    What a create or a draft's update stores for a key of `decision_criteria`
    that it leaves out: no target effect, and a minimum runtime of 7 days.
    They are this release's constants: an experiment keeps the criteria
    stored with it, whatever a later release answers here.

    Raises:
        HTTPException 403: If the caller's role does not hold READ on
            experiments
    """
    if not current_user.is_superuser and not check_permission(
        current_user, ResourceType.EXPERIMENT, Action.READ
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=get_permission_error_message(ResourceType.EXPERIMENT, Action.READ),
        )
    return DecisionCriteriaDefaults(**default_criteria())


@router.get(
    "/{experiment_id}",
    response_model=ExperimentDetailResponse,
    summary="Get experiment",
    response_description="Returns the experiment details",
)
async def get_experiment(
    experiment_id: UUID = Path(..., description="The ID of the experiment to retrieve"),
    db: Session = Depends(deps.get_db),
    # A sign-in, or an API key with the mcp:read scope (read_scope.py).
    current_user: User = Depends(get_current_reader),
    cache_control: Dict[str, Any] = Depends(deps.get_cache_control),
) -> ExperimentDetailResponse:
    """
    Get experiment by ID.

    Retrieves the detailed information for a specific experiment.
    Every role the role table grants READ on experiments may open any of them,
    as every role granted LIST sees all of them in the list.

    Returns:
        ExperimentResponse: The experiment details

    Raises:
        HTTPException 404: If experiment not found
        HTTPException 403: If user doesn't have access to this experiment
    """
    try:
        # Create experiment service
        experiment_service = ExperimentService(db)

        # Get experiment
        experiment = experiment_service.get_experiment_by_id(experiment_id)
        if not experiment:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Experiment not found"
            )

        # The role table is the authority on who may read an experiment, as it
        # is on who may list them (see 4383c8ac): all four roles carry READ,
        # and the list already returns this same ExperimentResponse for every
        # experiment. There used to be an ownership requirement here as well,
        # and it refused everyone but superusers -- the service returns a dict,
        # `check_ownership` looks for an `owner_id` attribute, so not even the
        # creator matched.
        if not current_user.is_superuser and not check_permission(
            current_user, ResourceType.EXPERIMENT, Action.READ
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=get_permission_error_message(
                    ResourceType.EXPERIMENT, Action.READ
                ),
            )

        # The cached detail is returned only after the same checks as an
        # uncached read. The owner's name is not in the cache: it is looked
        # up on every read, cached or not, so a rename shows on the next one.
        detail_key = experiment_cache.experiment_detail_cache_key(experiment_id)
        cached_data = await _cache_get(cache_control, detail_key)
        if cached_data:
            detail = ExperimentDetailResponse.model_validate_json(cached_data)
            detail.owner_name = _owner_name(db, detail.owner_id)
            return detail

        # Create the response - if it's a dictionary, use model_validate directly
        if isinstance(experiment, dict):
            response = ExperimentResponse.model_validate(experiment)
        else:
            # Convert model to dict first - handle potential compatibility issues
            try:
                # First try standard jsonable_encoder
                experiment_dict = jsonable_encoder(experiment)
                response = ExperimentResponse.model_validate(experiment_dict)
            except TypeError as e:
                if "model_dump() got an unexpected keyword argument 'mode'" in str(e):
                    try:
                        # Try to use model_dump if it exists
                        if hasattr(experiment, "model_dump"):
                            experiment_dict = experiment.model_dump()
                            response = ExperimentResponse.model_validate(
                                experiment_dict
                            )
                        # Fall back to dict() for older pydantic versions
                        elif hasattr(experiment, "__table__") and hasattr(
                            experiment.__table__, "columns"
                        ):
                            experiment_dict = {
                                c.name: getattr(experiment, c.name)
                                for c in experiment.__table__.columns
                            }
                            response = ExperimentResponse.model_validate(
                                experiment_dict
                            )
                        else:
                            # Final fallback - convert all attributes
                            experiment_dict = {
                                k: v
                                for k, v in experiment.__dict__.items()
                                if not k.startswith("_")
                            }
                            response = ExperimentResponse.model_validate(
                                experiment_dict
                            )
                    except Exception as ex:
                        raise unexpected_failure(
                            ex,
                            "Experiment read",
                            "Could not load the experiment",
                            db=db,
                            logger=logger,
                            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                        )
                else:
                    raise

        await _cache_set(cache_control, detail_key, response.model_dump(mode="json"))

        detail = ExperimentDetailResponse.model_validate(response.model_dump())
        detail.owner_name = _owner_name(db, detail.owner_id)
        return detail
    except HTTPException:
        # Let deliberate 4xx responses through instead of wrapping them in a 500.
        raise
    except Exception as e:
        raise unexpected_failure(
            e, "Experiment read", "Could not load the experiment", db=db, logger=logger
        )


@router.put(
    "/{experiment_id}",
    response_model=ExperimentResponse,
    summary="Update experiment",
    response_description="Returns the updated experiment",
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": "The experiment's state does not allow this change",
        },
    },
)
async def update_experiment(
    experiment_id: UUID = Path(..., description="The ID of the experiment to update"),
    experiment_in: ExperimentUpdate = Body(..., description="Experiment update data"),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
    _: User = Depends(deps.require_experiment_update),
    cache_control: Dict[str, Any] = Depends(deps.get_cache_control),
) -> ExperimentResponse:
    """
    Update experiment.

    This endpoint allows users to update an existing experiment.
    The caller's role must hold UPDATE on experiments; who created the
    experiment is not considered.

    Fields that can be updated:
    - Basic properties: name, description, hypothesis
    - Variants: if experiment is in DRAFT status
    - Metrics: if experiment is in DRAFT status
    - `balance_within`: if experiment is in DRAFT status, for every role
      including superusers
    - Analysis settings (`correction_method`, `confidence_level`,
      `variance_reduction_config`, `sequential_testing_enabled`,
      `sequential_testing_config`, `bayesian_enabled`, `bayesian_config`):
      if experiment is in DRAFT status, for every role including superusers.
      Outside DRAFT a request that includes one is refused, even when the
      value equals the stored one or is null. To change one on a running
      experiment, clone it (`POST /api/v1/experiments/{id}/clone`, a draft
      copy) and set it on the copy.
    - `optimization_type`: if experiment is in DRAFT status, for every role
      including superusers. Outside DRAFT a request that includes it is
      refused, even when the value equals the stored one; clone the
      experiment to change it.
    - `decision_criteria` (beta): if experiment is in DRAFT status, for every
      role including superusers; null removes them. Outside DRAFT a request
      that includes it is refused, even when the value equals the stored one
      or is null. A request that sends it clears the experiment's cached
      results.
    - `activation_event_name` (beta): if experiment is in DRAFT status, for
      every role including superusers; null removes it. Outside DRAFT a
      request that includes it is refused, even when the value equals the
      stored one or is null. A request that sends it clears the experiment's
      cached results.
    - Targeting (`targeting_rules`): while the experiment is DRAFT or PAUSED,
      for every role including superusers. On a PAUSED experiment it must be
      the only field in the request. On an ACTIVE, COMPLETED or ARCHIVED
      experiment a request that includes `targeting_rules` is refused, even
      when the value equals the stored one; pause the experiment first.
      People already assigned keep their variant; the new rules apply to
      people not yet in the experiment once it is resumed.
    - Traffic coverage (`coverage_percentage`, beta), for every role that may
      update, a superuser no more than the others: on a DRAFT, any value
      with other fields; on an ACTIVE or PAUSED experiment it must be the
      only field in the request and may only be raised (an equal value is
      accepted); on a COMPLETED or ARCHIVED experiment it is refused. People
      already in the experiment keep their variant. The rule is checked again
      on the experiment as stored when the change is written, so a start,
      completion or raise that lands first is not overwritten.

    `status` is not changed by an update, for any role including superusers.
    A `status` equal to the current one is accepted and changes nothing, so an
    experiment fetched with GET can be sent back. Any other value is refused
    with 422; status changes through `POST /api/v1/experiments/{id}/start`,
    `/pause`, `/complete` or `/archive`. `status` still counts as a field
    sent, so on a PAUSED experiment `targeting_rules` must be sent without it.

    `schedule` is not applied here: a request that contains it, with any
    value including null, is refused with 422. Schedule an experiment with
    `PUT /api/v1/experiments/{experiment_id}/schedule`.

    Returns:
        ExperimentResponse: The updated experiment

    Raises:
        HTTPException 403: If the caller's role does not hold UPDATE on
            experiments. This is checked before the experiment's state.
        HTTPException 400: If the experiment's state does not allow the change
            (the detail names the state): any change to a non-DRAFT experiment
            by a non-superuser, other than targeting alone on a PAUSED one or
            `coverage_percentage` alone on an ACTIVE or PAUSED one;
            targeting outside DRAFT or PAUSED; targeting with other fields on
            a PAUSED experiment; `coverage_percentage` on a COMPLETED or
            ARCHIVED experiment, with other fields on an ACTIVE or PAUSED
            one, or lower than the stored value there; variants, metrics,
            `balance_within`, an analysis setting, `optimization_type` or the
            decision criteria outside DRAFT
        HTTPException 404: If the experiment doesn't exist
        HTTPException 422: If `targeting_rules` is not a valid rule set,
            `status` differs from the experiment's current status, the
            request contains `schedule`, `metrics` is an empty list or repeats
            a metric name, or a request sending `variants`,
            `split_url_config` or `experiment_type` would leave a split URL
            experiment whose `split_url_config` does not match its variants.
            An empty or repeating `metrics` is refused before the
            experiment's existence or its state is checked.
            Also (#2415): a request sending `metrics` that leaves out or
            renames the metric `variance_reduction_config.covariate_metric_id`
            names (the config sent, else the stored one) while its method is
            `cuped` or `cuped_plus`, at `["body", "metrics"]` with the type
            `covariate_metric_removed`; nothing is written.
            Also (#1545): `visual_config: null` on a visual draft, and
            `visual_config` on a draft with a scheduled start, at
            `["body", "visual_config"]`; and, at the field the rule is about,
            a result in which page changes sit on the control or on an
            experiment without `visual_config`, a goal's event_name is no
            metric's, or a split URL experiment has `visual_config`.
            Also (#2218), on a draft: a request sending `metrics` or
            `optimization_type` whose result is a bandit experiment with a
            metric guardrail.
            Also (#2598), on a draft: a request sending the decision
            criteria, `optimization_type` or `metrics` whose result is a
            bandit with decision criteria, or criteria with an absolute
            target above 1 and a conversion lead metric; at the criteria, or
            at `["body", "optimization_type"]` for a bandit sent without
            them.

    A variant sent without `visual_changes` keeps the page changes stored
    for the variant of the same name; `visual_changes: null` removes them.

    A request sending `metrics` keeps the CUPED covariate
    (`variance_reduction_config.covariate_metric_id`) on the new metric with
    exactly the same name. Under `none` or `winsorization`, one that leaves
    out or renames that metric stores `covariate_metric_id` as null.
    """
    return await _apply_experiment_update(
        db, experiment_id, experiment_in, current_user, cache_control
    )


async def _apply_experiment_update(
    db: Session,
    experiment_id: UUID,
    experiment_in: ExperimentUpdate,
    current_user: User,
    cache_control: Any,
    audit_reason: Optional[str] = None,
) -> ExperimentResponse:
    """Apply *experiment_in* to the experiment as ``PUT /{experiment_id}``
    does: its checks, refusals and answers, the compliance trail, one
    ``experiment_update`` audit entry by *current_user* with *audit_reason*
    as its reason, and the drop of the experiment's cached detail and lists.

    The body of ``update_experiment``, moved here unchanged so that every
    writer of a design goes through the same steps (#1545). Its callers are
    the ``PUT /{experiment_id}`` route (reason ``None``) and the visual
    editor's ``PUT /visual-editor/sessions/current/variants/{variant_id}/changes``
    and ``PATCH /visual-editor/sessions/current/experiment`` (reason
    ``visual editor session <8 hex>``); nothing else.
    """
    try:
        # Get experiment. A request that sends visual_config or
        # coverage_percentage reads the row again, for update, once the role
        # and state checks below have passed.
        experiment = db.query(Experiment).filter(Experiment.id == experiment_id).first()
        if not experiment:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Experiment not found"
            )

        # READ and UPDATE on experiments; who created it is not considered
        experiment = deps.get_experiment_change_access(experiment, current_user)

        # Only now: the module check comes *after* existence and authorisation,
        # so an unauthorised caller (or a request for a missing experiment)
        # gets the 403/404 it always got, not a 501 that reveals which
        # modules this build lacks before it has checked who is asking.
        # And only for a *change* to split_url: a full-object PUT that
        # restates the stored type of a legacy split-URL row is renaming or
        # re-describing it, not storing a new experiment nothing routes.
        requested_type = getattr(experiment_in, "experiment_type", None)
        if requested_type is not None and not _same_experiment_type(
            requested_type, experiment.experiment_type
        ):
            _reject_unroutable_split_url(requested_type)

        # Targeting by state, for every role including the superuser (#523).
        # Keyed on the fields the client SENT (``model_fields_set``), not on
        # the dict built below, so no later processing step (the ``status``
        # normalisation, dropping nulls) can turn a request carrying another
        # field into a targeting-only one. Presence, not difference:
        # re-sending the stored value is an edit.
        fields_sent = experiment_in.model_fields_set
        sends_targeting = "targeting_rules" in fields_sent
        if sends_targeting and experiment.status not in TARGETING_EDITABLE_STATUSES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "Targeting can be changed only while the experiment is "
                    f"draft or paused; it is {experiment.status.value}."
                ),
            )
        paused_targeting_only = experiment.status == ExperimentStatus.PAUSED and (
            fields_sent == {"targeting_rules"}
        )

        # Traffic coverage by state (#1932), for every role including the
        # superuser, and before the guard below, so a role that may raise it
        # on a running experiment hears this rule rather than that guard's.
        # Keyed on the fields SENT, exactly, as targeting's is: alone means
        # the request names no other field, ``status`` included.
        sends_coverage = "coverage_percentage" in fields_sent
        coverage_alone = fields_sent == {"coverage_percentage"}
        if sends_coverage:
            _refuse_coverage_change(
                experiment, experiment_in.coverage_percentage, coverage_alone
            )
        running_coverage_only = coverage_alone and experiment.status in (
            COVERAGE_EDITABLE_STATUSES
        )

        # Prevent updates to non-draft experiments unless user is superuser;
        # a PAUSED experiment's targeting, sent on its own, and an ACTIVE or
        # PAUSED experiment's coverage, sent on its own, are the exceptions.
        if (
            experiment.status != ExperimentStatus.DRAFT
            and not paused_targeting_only
            and not running_coverage_only
            and not current_user.is_superuser
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Cannot update experiments in {experiment.status.value} status",
            )

        # The superuser passes the guard above, so say the PAUSED rule for it.
        if (
            experiment.status == ExperimentStatus.PAUSED
            and sends_targeting
            and not paused_targeting_only
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "While the experiment is paused, targeting can be changed "
                    "only on its own; send targeting_rules without other fields."
                ),
            )

        # Status changes only through /start, /pause, /complete and /archive,
        # which carry each transition's checks (#542), for every role
        # including the superuser. A status equal to the current one is a
        # no-op so a GET-then-PUT round trip still works. This runs after the
        # role and state refusals above, so a request those refuse keeps its
        # 403 or 400; and ``status`` stays in ``fields_sent``, so a PAUSED
        # experiment's targeting sent with a status is still refused there.
        # A null status never gets here: the schema refuses it (#541).
        if "status" in fields_sent:
            if _status_text(experiment_in.status) != _status_text(experiment.status):
                raise _refuse_status(STATUS_THROUGH_LIFECYCLE)

        # Every segment the rules name exists and is active (#440).
        if sends_targeting:
            refuse_unusable_segments(db, experiment_in.targeting_rules)

        # Get update data. The status, equal to the stored one if present, is
        # never written by an update.
        update_data = experiment_in.model_dump(exclude_unset=True)
        update_data.pop("status", None)

        # For non-draft experiments, refuse FIXED_AFTER_DRAFT. This runs after
        # the superuser passes the guard above, so it binds every role: once
        # an experiment leaves draft, nobody changes how its results are
        # judged or analysed (#580, #848) or how its traffic is allocated
        # (#2532). It works on presence, so re-sending the stored value, or
        # null, is refused too.
        _refuse_fields_fixed_after_draft(experiment, update_data)

        # A request that sends visual_config reads the row again, for update,
        # now that the role and state checks above have passed: the start date
        # checked below must be the committed one, and PUT /schedule reads the
        # row the same way before it checks visual_config (#1545). The row
        # read here is a draft or the request is refused: visual_config is
        # fixed outside draft. No await may come between this read and the
        # commit; a refusal rolls back at once (the except below).
        # A request that sends coverage_percentage reads it the same way and
        # runs the WHOLE coverage rule again on that row (#1932): status,
        # alone, not lower. Re-checking only FIXED_AFTER_DRAFT would let a
        # stale raise store a value below one committed since, a draft's value
        # land on an experiment /start has just started, and a completed
        # experiment's coverage change.
        if "visual_config" in fields_sent or sends_coverage:
            experiment = _read_row_for_update(db, experiment_id)
            if not experiment:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Experiment not found",
                )
            _refuse_fields_fixed_after_draft(experiment, update_data)
            if sends_coverage:
                _refuse_coverage_change(
                    experiment, experiment_in.coverage_percentage, coverage_alone
                )

        # A visual draft keeps its visual settings, a dated draft cannot
        # become visual, and the design that results follows the visual rules
        # (#1545). The stored page changes of a variant sent without them are
        # carried over into update_data here.
        _refuse_visual_update(experiment, update_data, fields_sent)

        # A split URL experiment's URL variants match its variants (#393), on
        # the result of this update.
        _refuse_split_url_update(experiment, experiment_in, fields_sent)

        # A balanced experiment is not a bandit, not a split URL experiment,
        # and its shares are multiples of 5 (#448), on the result too.
        _refuse_unbalanceable_update(experiment, experiment_in, fields_sent)

        # A bandit has no metric guardrail (#2218). Outside draft the
        # superuser reaches here too, but a request sending `metrics` or
        # `optimization_type` was refused above (FIXED_AFTER_DRAFT), so this
        # answers on a draft only.
        _refuse_guardrail_on_bandit_update(db, experiment, experiment_in, fields_sent)
        _refuse_bandit_lead_update(experiment, experiment_in, fields_sent)

        # Nor decision criteria, and the criteria can be read with the lead
        # metric, on the result too (#2598). Outside draft it judges nothing:
        # a request sending any of the three fields it reads was refused
        # above (FIXED_AFTER_DRAFT).
        _refuse_criteria_update(experiment, experiment_in, fields_sent)

        # Nor a ROPE on a lead that holds a new setting, the lead judged as
        # stored (#2599); an absolute target on one is the criteria's above.
        _refuse_rope_update(experiment, experiment_in, fields_sent)

        # Nor an activation event on a bandit, or one that a metric counts,
        # the metrics judged as stored (#2599).
        _refuse_activation_update(experiment, experiment_in, fields_sent)

        # Every segment a draft is set to balance within exists and is
        # active (#448).
        if "balance_within" in fields_sent:
            refuse_unusable_balance_segments(db, experiment_in.balance_within)

        # Capture pre-update snapshot for audit trail. The update below
        # rebinds targeting_rules (setattr) rather than changing the dict,
        # so today the copy is not needed; it guards the old value against
        # a future in-place change.
        old_exp_snapshot = {
            "name": experiment.name,
            "status": _status_text(experiment.status),
            "targeting_rules": copy.deepcopy(experiment.targeting_rules),
        }
        before_audit = audit_snapshot(EntityType.EXPERIMENT, experiment)

        # Create experiment service
        experiment_service = ExperimentService(db)

        # Update experiment.  A refused analysis config is a 422 naming the
        # field, in the same shape as a request-validation error.
        try:
            updated_experiment = experiment_service.update_experiment(
                experiment, update_data
            )
        except AnalysisConfigError as err:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=[
                    {
                        "loc": ["body", err.field],
                        "msg": err.message,
                        "type": err.error_type,
                    }
                ],
            )
        except RequestFieldError as err:
            raise _field_refusal(err) from None

        # Compliance audit logging (non-fatal)
        try:
            # As on create: the service returns a dict, not a model.
            def _updated(field: str) -> Any:
                if isinstance(updated_experiment, dict):
                    return updated_experiment.get(field)
                return getattr(updated_experiment, field, None)

            new_exp_snapshot = {
                "name": _updated("name"),
                "status": _status_text(_updated("status")),
                "targeting_rules": _updated("targeting_rules"),
            }
            audit = AuditLogService(db)
            audit.log(
                action=AuditAction.UPDATE,
                resource_type="experiment",
                outcome=AuditOutcome.SUCCESS,
                resource_id=str(experiment_id),
                actor_id=str(current_user.id) if current_user else None,
                old_value=old_exp_snapshot,
                new_value=new_exp_snapshot,
            )
            # log() only flushes, and the update above has already committed, so
            # without this the record is rolled back when the session closes.
            db.commit()
        except Exception as _audit_err:
            db.rollback()
            logger.warning(
                "Compliance audit logging failed for experiment update (%s)",
                type(_audit_err).__name__,
            )

        record_experiment_change(
            db,
            current_user,
            ActionType.EXPERIMENT_UPDATE,
            experiment_id,
            before_audit,
            reason=audit_reason,
        )

        await _invalidate_experiment_cache(cache_control, experiment_id)
        # A cached answer was computed with the old metrics, decided from the
        # old criteria (#2598), or counted other users (#2599): none of the
        # keys names any of the three.
        if fields_sent & {"metrics", "decision_criteria", "activation_event_name"}:
            await _invalidate_computed_results(cache_control, experiment_id)

        # Handle the response with compatibility
        try:
            # First try standard jsonable_encoder
            experiment_dict = jsonable_encoder(updated_experiment)
            return ExperimentResponse.model_validate(experiment_dict)
        except TypeError as e:
            if "model_dump() got an unexpected keyword argument 'mode'" in str(e):
                try:
                    # Try to use model_dump if it exists
                    if hasattr(updated_experiment, "model_dump"):
                        experiment_dict = updated_experiment.model_dump()
                        return ExperimentResponse.model_validate(experiment_dict)
                    # Fall back to dict() for older pydantic versions
                    elif hasattr(updated_experiment, "__table__") and hasattr(
                        updated_experiment.__table__, "columns"
                    ):
                        experiment_dict = {
                            c.name: getattr(updated_experiment, c.name)
                            for c in updated_experiment.__table__.columns
                        }
                        return ExperimentResponse.model_validate(experiment_dict)
                    else:
                        # Final fallback - convert all attributes
                        experiment_dict = {
                            k: v
                            for k, v in updated_experiment.__dict__.items()
                            if not k.startswith("_")
                        }
                        return ExperimentResponse.model_validate(experiment_dict)
                except Exception as ex:
                    raise unexpected_failure(
                        ex,
                        "Experiment update",
                        "Could not update the experiment",
                        db=db,
                        logger=logger,
                        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    )
            else:
                raise
    except (HTTPException, MetricKindRefused):
        # Let deliberate 4xx responses through instead of wrapping them in a
        # 500, ending the transaction first (a row read for update is freed).
        # A lead metric of a kind the decision cannot be read with is one:
        # the app answers it 422, as on a create (``_criteria_problem``).
        _end_transaction_on_refusal(db)
        raise
    except Exception as e:
        raise unexpected_failure(
            e,
            "Experiment update",
            "Could not update the experiment",
            db=db,
            logger=logger,
        )


@router.delete(
    "/{experiment_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete experiment",
    response_description="No content, experiment successfully deleted",
    responses={
        status.HTTP_204_NO_CONTENT: {
            "description": "Experiment successfully deleted",
        },
        status.HTTP_403_FORBIDDEN: detail_response(
            "Not enough permissions to delete this experiment",
            "You don't have permission to delete experiments",
        ),
        status.HTTP_404_NOT_FOUND: detail_response(
            "Experiment not found",
            "Experiment not found",
        ),
        status.HTTP_400_BAD_REQUEST: detail_response(
            "Invalid experiment status",
            "Cannot delete experiments that are not in DRAFT status",
        ),
    },
)
async def delete_experiment(
    experiment_id: UUID = Path(..., description="The ID of the experiment to delete"),
    experiment_key: str = Query(
        ...,
        description="Key or ID of the experiment to delete (must match experiment_id)",
    ),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
    cache_control: Dict[str, Any] = Depends(deps.get_cache_control),
) -> None:
    """
    Delete an experiment.

    This endpoint allows users to delete an existing experiment.
    The caller's role must hold READ and DELETE on experiments; who created
    the experiment is not considered.

    Deleting an experiment has the following effects:
    - The experiment and all its related data (variants, metrics) are permanently removed
    - Any cached data related to the experiment is invalidated

    **Note**: This operation cannot be undone. For active experiments, consider
    using the archive operation instead.

    Returns:
        None: No content, experiment was successfully deleted

    Raises:
        HTTPException 400: If experiment is not in DRAFT status
        HTTPException 403: If the user doesn't have permission to delete this experiment
        HTTPException 404: If the experiment doesn't exist
    """
    # Get experiment by ID
    experiment = db.query(Experiment).filter(Experiment.id == experiment_id).first()
    if not experiment:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Experiment not found"
        )

    # Verify experiment_key matches experiment_id
    if str(experiment.id) != experiment_key:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="experiment_key does not match experiment_id",
        )

    # READ and DELETE on experiments; who created it is not considered
    experiment = deps.get_experiment_change_access(
        experiment, current_user, Action.DELETE
    )

    # Additional check for experiment status for non-draft experiments
    if experiment.status != ExperimentStatus.DRAFT:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot delete experiments that are not in DRAFT status",
        )

    # Capture experiment info before deletion for audit trail
    deleted_exp_snapshot = {
        "name": experiment.name,
        "status": str(experiment.status),
        "owner_id": str(experiment.owner_id) if experiment.owner_id else None,
    }
    deleted_exp_id = str(experiment.id)
    deleted_audit = audit_identity(audit_snapshot(EntityType.EXPERIMENT, experiment))

    # Delete experiment
    db.delete(experiment)
    db.commit()

    # Compliance audit logging (non-fatal)
    try:
        audit = AuditLogService(db)
        audit.log(
            action=AuditAction.DELETE,
            resource_type="experiment",
            outcome=AuditOutcome.SUCCESS,
            resource_id=deleted_exp_id,
            actor_id=str(current_user.id) if current_user else None,
            old_value=deleted_exp_snapshot,
        )
        # log() only flushes, and the delete above has already committed, so
        # without this the record is rolled back when the session closes.
        db.commit()
    except Exception as _audit_err:
        db.rollback()
        logger.warning(
            "Compliance audit logging failed for experiment delete (%s)",
            type(_audit_err).__name__,
        )

    AuditService.record_after_commit(
        db,
        actor=current_user,
        action=ActionType.EXPERIMENT_DELETE,
        entity_type=EntityType.EXPERIMENT,
        entity_id=experiment_id,
        entity_name=deleted_audit["name"] or str(experiment_id),
        before=deleted_audit,
    )

    await _invalidate_experiment_cache(cache_control, experiment_id)

    # Return 204 No Content
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{experiment_id}/start",
    response_model=ExperimentResponse,
    summary="Start experiment",
    response_description="Returns the started experiment",
)
async def start_experiment(
    experiment_id: UUID = Path(..., description="The ID of the experiment to start"),
    start: Optional[ExperimentStartRequest] = Body(
        None,
        description=(
            "Optional. A visual draft needs its design_etag here; every other "
            "start takes no body, null or {}."
        ),
    ),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
    cache_control: Dict[str, Any] = Depends(deps.get_cache_control),
) -> ExperimentResponse:
    """
    Start an experiment.

    This endpoint activates an experiment, changing its status to ACTIVE
    and setting the start date to now if not already set. A draft started
    before its scheduled start date starts now, and its start date is set to
    now; a scheduled end date is kept.

    Starting an experiment makes it eligible for:
    - User traffic assignment
    - Event tracking and analysis
    - Results calculation

    Prerequisites for starting an experiment:
    - The experiment must be in DRAFT or PAUSED status
    - The experiment must have at least one control and one non-control variant
    - The experiment must have at least one metric defined
    - An experiment with no start date must not have an end date that has
      passed: set a later one, or clear it, with
      PUT /{experiment_id}/schedule first
    - A split URL experiment must have a `split_url_config` whose URL
      variants match its variants. Its control URL's host and path must not
      be those of an active split URL experiment's control URL or of one of
      that experiment's variant URLs, and none of its variant URLs may have
      the host and path of an active split URL experiment's control URL
    - A visual draft (one with `visual_config`, #1545) is started with the
      body `{"design_etag": ...}`, the `design_etag` of the version being
      started as `GET /api/v1/experiments/{id}` returned it: without one it
      answers 400, and with one that is not its current design's it answers
      409 and nothing is started. It needs a page change in a non-control
      variant, stored visual settings and page changes that are valid, and a
      metric for every goal. Every other start takes no body (an empty body,
      `null` and `{}` are the same), and ignores a `design_etag` sent.

    Starting an experiment ends every visual editor sign-in of it.

    Returns:
        ExperimentResponse: The updated experiment with ACTIVE status

    Raises:
        HTTPException 400: If the experiment cannot be started
        HTTPException 403: If the caller's role does not hold UPDATE on experiments
        HTTPException 409: If a visual draft's design_etag is not its
            current design's
    """
    try:
        # Get experiment
        experiment = db.query(Experiment).filter(Experiment.id == experiment_id).first()
        if not experiment:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Experiment not found"
            )

        # READ and UPDATE on experiments; who created it is not considered
        experiment = deps.get_experiment_change_access(experiment, current_user)

        # Create experiment service
        experiment_service = ExperimentService(db)

        # Check if experiment can be started
        if (
            experiment.status != ExperimentStatus.DRAFT
            and experiment.status != ExperimentStatus.PAUSED
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Cannot start experiment with status: {experiment.status.value}",
            )

        # A visual draft starts only as the version the caller reviewed (#1545,
        # C2): the etag is computed from the row read above, never a cache.
        if experiment.status == ExperimentStatus.DRAFT and is_visual(experiment):
            sent = start.design_etag if start is not None else None
            if not sent:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=DESIGN_ETAG_MISSING.format(id=experiment.id),
                )
            if sent != design_etag(experiment):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT, detail=DESIGN_ETAG_STALE
                )

        # Check for required components
        if not experiment.variants or len(experiment.variants) < 2:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Experiment must have at least two variants (one control and one test)",
            )

        has_control = any(variant.is_control for variant in experiment.variants)
        if not has_control:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Experiment must have at least one control variant",
            )

        if not experiment.metric_definitions or len(experiment.metric_definitions) < 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Experiment must have at least one metric defined",
            )

        # A metric whose definition an older release lost has no event to
        # count (#2599): 422 with unavailable_reason metric_definition_lost
        # (the app's handler), until the metric is edited again.
        if any(definition_lost(m) for m in experiment.metric_definitions):
            raise MetricKindRefused.lost()

        # A split URL experiment whose configuration cannot split (#393).
        # Here, before the service: a check the service fails raises
        # ValueError, which the except below turns into a 500.
        split_url_refusal = _split_url_start_refusal(db, experiment)
        if split_url_refusal is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=split_url_refusal
            )

        # A balanced experiment the API would refuse to store as it is (#448):
        # only a write that bypassed create and update makes one.
        balance_refusal = _balance_refusal(experiment)
        if balance_refusal is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=balance_refusal
            )

        # The one visual start check (#1545, C1), with its text; the
        # scheduler makes the same one.
        visual_refusal = visual_start_problem(experiment)
        if visual_refusal is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=visual_refusal
            )

        before_audit = audit_snapshot(EntityType.EXPERIMENT, experiment)

        # Start experiment. A start whose start date would not be before the
        # end date is refused before anything is written (#953).
        try:
            started_experiment = experiment_service.start_experiment(
                experiment, actor=current_user
            )
        except EndDatePassedError as err:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=END_DATE_PASSED
            ) from err

        record_experiment_change(
            db, current_user, ActionType.EXPERIMENT_START, experiment_id, before_audit
        )

        await _invalidate_experiment_cache(cache_control, experiment_id)
        # The results cache's key does not name the status (#2206).
        await results_endpoints.clear_cached_results(experiment_id)

        return ExperimentResponse.model_validate(started_experiment)
    except (HTTPException, MetricKindRefused):
        # Let deliberate 4xx responses through instead of wrapping them in a
        # 500 (MetricKindRefused is the app handler's 422).
        raise
    except Exception as e:
        raise unexpected_failure(
            e,
            "Experiment start",
            "Could not start the experiment",
            db=db,
            logger=logger,
        )


@router.post(
    "/{experiment_id}/pause",
    response_model=ExperimentResponse,
    summary="Pause experiment",
    response_description="Returns the paused experiment",
)
async def pause_experiment(
    experiment_id: UUID = Path(..., description="The ID of the experiment to pause"),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
    cache_control: Dict[str, Any] = Depends(deps.get_cache_control),
) -> ExperimentResponse:
    """
    Pause an experiment.

    This endpoint pauses an active experiment, changing its status to PAUSED.
    Pausing an experiment temporarily stops:
    - New user assignments (existing assignments remain in effect)
    - Data collection and analysis

    The experiment stays paused until it is started again with the start
    endpoint. It is never resumed automatically unless a resume is scheduled
    after pausing (PUT /{experiment_id}/schedule with a start_date), and a
    restart of the service does not resume it.

    Returns:
        ExperimentResponse: The updated experiment with PAUSED status

    Raises:
        HTTPException 400: If the experiment cannot be paused
        HTTPException 403: If the caller's role does not hold UPDATE on experiments
    """
    try:
        # Get experiment
        experiment = db.query(Experiment).filter(Experiment.id == experiment_id).first()
        if not experiment:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Experiment not found"
            )

        # READ and UPDATE on experiments; who created it is not considered
        experiment = deps.get_experiment_change_access(experiment, current_user)

        # Check if experiment can be paused
        if experiment.status != ExperimentStatus.ACTIVE:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Cannot pause experiment with status: {experiment.status.value}",
            )

        before_audit = audit_snapshot(EntityType.EXPERIMENT, experiment)

        # Update experiment status
        experiment.status = ExperimentStatus.PAUSED
        db.commit()
        db.refresh(experiment)

        record_experiment_change(
            db, current_user, ActionType.EXPERIMENT_PAUSE, experiment_id, before_audit
        )

        await _invalidate_experiment_cache(cache_control, experiment_id)
        # The results cache's key does not name the status (#2206).
        await results_endpoints.clear_cached_results(experiment_id)

        # Serialise through the service so `metrics` comes from the
        # metric_definitions relationship (the ORM `metrics` column is JSONB).
        return ExperimentResponse.model_validate(
            ExperimentService(db).to_response_dict(experiment)
        )
    except HTTPException:
        # Let deliberate 4xx responses through instead of wrapping them in a 500.
        raise
    except Exception as e:
        raise unexpected_failure(
            e,
            "Experiment pause",
            "Could not pause the experiment",
            db=db,
            logger=logger,
        )


@router.put(
    "/{experiment_id}/schedule",
    response_model=ExperimentResponse,
    summary="Update experiment schedule",
    response_description="Returns the experiment with updated scheduling",
)
async def update_experiment_schedule(
    experiment_id: UUID = Path(..., description="The ID of the experiment to schedule"),
    schedule: ScheduleConfig = Body(..., description="Scheduling configuration"),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
    cache_control: Dict[str, Any] = Depends(deps.get_cache_control),
) -> ExperimentResponse:
    """
    Update experiment scheduling configuration.

    On a **DRAFT** experiment this schedules its activation and completion:

    - **start_date**: When the experiment should automatically activate
    - **end_date**: When the experiment should automatically complete
    - **time_zone**: IANA time zone name (default: UTC) for a date given
      without a UTC offset; a date with an offset keeps it. Dates are stored
      in UTC. A name that is not an IANA zone answers 422.

    On either status, a field the request omits is left unchanged and an
    explicit null clears it. On a draft, end_date must be at least an hour
    after start_date (the stored one when the request omits it).

    On a **PAUSED** experiment, start_date is the time to resume it at. It is
    stored as ``resume_at``; the experiment's own start_date is never moved. A
    null start_date cancels a scheduled resume. end_date must be later than
    the experiment's start date and, with a resume scheduled, at least an hour
    after the resume time. A paused experiment is resumed automatically only
    by a resume scheduled after it was paused; any change of status cancels a
    scheduled resume.

    start_date may not be more than ten minutes in the past.

    A visual draft (one with `visual_config`, #1545) takes no start date: it
    starts only with POST /{experiment_id}/start. A request with a start date
    other than null answers 400; `{"start_date": null}` clears one, and an end
    date is accepted.

    Returns:
        ExperimentResponse: The updated experiment with scheduling information

    Raises:
        HTTPException 400: If scheduling parameters are invalid
        HTTPException 403: If the caller's role does not hold READ and UPDATE
            on experiments
        HTTPException 404: If experiment not found
        HTTPException 422: If a date is malformed or time_zone is not an IANA
            time zone name
    """
    try:
        # Get experiment by ID. A request that sends a start date reads the
        # row again, for update, once the role and state checks below have
        # passed.
        experiment = db.query(Experiment).filter(Experiment.id == experiment_id).first()
        if not experiment:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Experiment not found"
            )

        # READ and UPDATE on experiments; who created it is not considered
        experiment = deps.get_experiment_change_access(experiment, current_user)

        # Create experiment service
        experiment_service = ExperimentService(db)

        # Validate experiment status
        if experiment.status not in [ExperimentStatus.DRAFT, ExperimentStatus.PAUSED]:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Cannot schedule experiment with status {experiment.status.value}. "
                f"Experiment must be in DRAFT or PAUSED status.",
            )

        # A request that sends a start date reads the row again, for update,
        # now that the role and state checks above have passed, as a PUT that
        # sends visual_config does, so each checks the other's committed value
        # (#1545). The service checks the state again on the row read here. No
        # await may come between this read and the commit; a refusal rolls
        # back at once (the except below).
        if schedule.start_date is not None:
            experiment = _read_row_for_update(db, experiment_id)
            if not experiment:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Experiment not found",
                )

        # A visual draft starts only with Start, which checks the design shown
        # (#1545, C1): it is never given a start date. A null start date
        # clears one written outside the API; an end date is accepted, and a
        # paused visual experiment's resume is unchanged.
        if (
            experiment.status == ExperimentStatus.DRAFT
            and is_visual(experiment)
            and "start_date" in schedule.model_fields_set
            and schedule.start_date is not None
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=SCHEDULED_START_REFUSED,
            )

        # Update experiment schedule
        try:
            # Convert ScheduleConfig to dictionary for service
            schedule_dict = {
                "start_date": schedule.start_date,
                "end_date": schedule.end_date,
                "time_zone": schedule.time_zone,
            }

            before_audit = audit_snapshot(EntityType.EXPERIMENT, experiment)

            # Update the experiment
            updated_experiment = experiment_service.update_experiment_schedule(
                experiment=experiment,
                schedule=schedule_dict,
                fields_set=schedule.model_fields_set,
            )

        except ValueError as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

        record_experiment_change(
            db,
            current_user,
            ActionType.EXPERIMENT_UPDATE,
            experiment_id,
            before_audit,
            reason="schedule",
        )

        await _invalidate_experiment_cache(cache_control, experiment_id)

        return ExperimentResponse.model_validate(updated_experiment)
    except HTTPException:
        # Let deliberate 4xx responses through instead of wrapping them in a
        # 500, ending the transaction first (a row read for update is freed).
        _end_transaction_on_refusal(db)
        raise
    except Exception as e:
        raise unexpected_failure(
            e,
            "Experiment schedule update",
            "Could not update the experiment's schedule",
            db=db,
            logger=logger,
        )


@router.post(
    "/{experiment_id}/complete",
    response_model=ExperimentResponse,
    summary="Complete experiment",
    response_description="Returns the completed experiment",
)
async def complete_experiment(
    experiment_id: UUID = Path(..., description="The ID of the experiment to complete"),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
    cache_control: Dict[str, Any] = Depends(deps.get_cache_control),
) -> ExperimentResponse:
    """
    Complete an experiment.

    This endpoint marks an experiment as completed, changing its status to COMPLETED
    and setting the end date to now. A start date that is not before now,
    left by an earlier version on an experiment started before its scheduled
    start date, is moved to just before the end date.

    Completing an experiment:
    - Stops new user assignments
    - Finalizes data collection
    - Makes results available for final analysis

    **Note**: This operation is typically performed when an experiment has
    gathered sufficient data to make a decision.

    Returns:
        ExperimentResponse: The updated experiment with COMPLETED status

    Raises:
        HTTPException 400: If the experiment cannot be completed
        HTTPException 403: If the caller's role does not hold UPDATE on experiments
    """
    try:
        # Get experiment
        experiment = db.query(Experiment).filter(Experiment.id == experiment_id).first()
        if not experiment:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Experiment not found"
            )

        # READ and UPDATE on experiments; who created it is not considered
        experiment = deps.get_experiment_change_access(experiment, current_user)

        # Check if experiment is in a valid state to be completed
        if experiment.status not in [ExperimentStatus.ACTIVE, ExperimentStatus.PAUSED]:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Cannot complete experiment with status: {experiment.status.value}",
            )

        before_audit = audit_snapshot(EntityType.EXPERIMENT, experiment)

        # Update experiment status. A start date still ahead, which an
        # earlier version left on an experiment started by hand before its
        # scheduled start, is moved before the end date (#974).
        experiment.status = ExperimentStatus.COMPLETED
        record_end_date(experiment, datetime.now(timezone.utc))
        db.commit()
        db.refresh(experiment)

        record_experiment_change(
            db,
            current_user,
            ActionType.EXPERIMENT_COMPLETE,
            experiment_id,
            before_audit,
        )

        await _invalidate_experiment_cache(cache_control, experiment_id)
        # The results cache's key does not name the status (#2206).
        await results_endpoints.clear_cached_results(experiment_id)

        # Serialise through the service so `metrics` comes from the
        # metric_definitions relationship (the ORM `metrics` column is JSONB).
        return ExperimentResponse.model_validate(
            ExperimentService(db).to_response_dict(experiment)
        )
    except HTTPException:
        # Let deliberate 4xx responses through instead of wrapping them in a 500.
        raise
    except Exception as e:
        raise unexpected_failure(
            e,
            "Experiment complete",
            "Could not complete the experiment",
            db=db,
            logger=logger,
        )


@router.get(
    "/{experiment_id}/results",
    response_model=ExperimentResultsResponse,
    summary="Get experiment results",
    response_description="Returns the experiment results and analysis",
)
async def get_experiment_results(
    experiment_id: UUID = Path(
        ..., description="The ID of the experiment to get results for"
    ),
    db: Session = Depends(deps.get_db),
    # A sign-in, or an API key with the mcp:read scope (read_scope.py).
    current_user: User = Depends(get_current_reader),
) -> ExperimentResultsResponse:
    """
    Get experiment results and statistical analysis.

    Requires READ on experiments (who created the experiment is not
    considered), refuses DRAFT experiments, and then delegates to the analytics
    results engine, so this endpoint returns exactly the same payload as
    ``GET /api/v1/results/{experiment_id}`` with default options: the
    experiment's stored correction method and confidence level.

    Raises:
        HTTPException 400: If the experiment is in DRAFT status
        HTTPException 403: If the caller's role does not hold READ on experiments
        HTTPException 404: If the experiment does not exist
    """
    # The lookup, the 404 and DRAFT checks and the computation run in the
    # thread pool, so a long computation does not hold up this process's other
    # requests (#1738). The permission is decided here first, while the
    # request's session can still load the caller: an API key's first use in a
    # window commits, which expires its owner, and a role-less user's grants
    # are read through the row's session. Once ``db`` is closed the row is
    # detached and is not read again. What the check raised is re-raised after
    # the lookup, so the order stays 404, 403, 400.
    refusal: Optional[Exception] = None
    try:
        deps.get_experiment_read_access(None, current_user)
    except Exception as exc:
        refusal = exc
    db.close()
    return await run_in_threadpool(_experiment_results, experiment_id, refusal, db)


def _experiment_results(
    experiment_id: UUID, refusal: Optional[Exception], db: Session
) -> ExperimentResultsResponse:
    """The answer of ``GET /experiments/{experiment_id}/results``, read on *db*.

    *refusal* is what the caller's permission check raised, or None. Closes
    *db*.
    """
    try:
        experiment = db.query(Experiment).filter(Experiment.id == experiment_id).first()
        if not experiment:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Experiment not found"
            )

        if refusal is not None:
            raise refusal

        if experiment.status == ExperimentStatus.DRAFT:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot get results for experiments in DRAFT status",
            )

        # None, explicitly: the route function's own defaults are ``Query``
        # objects, not values. None means the experiment's stored settings, so
        # this goes through the same resolution, cache key, snapshot rule and
        # labels as ``GET /results/{id}`` with no options (#580). The results
        # route does not read ``current_user``; the caller was admitted above.
        return results_endpoints.get_experiment_results(
            experiment_id=experiment_id,
            confidence_level=None,
            correction_method=None,
            use_cache=True,
            breakdown=None,
            db=db,
            current_user=None,
        )
    finally:
        db.close()


# New endpoints


@router.post(
    "/{experiment_id}/archive",
    response_model=ExperimentResponse,
    summary="Archive experiment",
    response_description="Returns the archived experiment",
)
async def archive_experiment(
    experiment_id: UUID = Path(..., description="The ID of the experiment to archive"),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
    cache_control: Dict[str, Any] = Depends(deps.get_cache_control),
) -> ExperimentResponse:
    """
    Archive an experiment.

    This endpoint archives an experiment, changing its status to ARCHIVED.
    Archiving an experiment:
    - Makes it inactive for user assignments
    - Preserves all collected data for historical analysis
    - Moves it to the archive section in the UI

    This is the preferred alternative to deletion for experiments that are no longer
    active but whose data should be preserved.

    Returns:
        ExperimentResponse: The updated experiment with ARCHIVED status

    Raises:
        HTTPException 400: If the experiment is already archived
        HTTPException 403: If the caller's role does not hold UPDATE on experiments
    """
    try:
        # Get experiment
        experiment = db.query(Experiment).filter(Experiment.id == experiment_id).first()
        if not experiment:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Experiment not found"
            )

        # READ and UPDATE on experiments; who created it is not considered
        experiment = deps.get_experiment_change_access(experiment, current_user)

        # Check if experiment is already archived
        if experiment.status == ExperimentStatus.ARCHIVED:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Experiment is already archived",
            )

        # Create experiment service
        experiment_service = ExperimentService(db)

        before_audit = audit_snapshot(EntityType.EXPERIMENT, experiment)

        # Archive experiment
        experiment_service.archive_experiment(experiment)

        record_experiment_change(
            db,
            current_user,
            ActionType.EXPERIMENT_UPDATE,
            experiment_id,
            before_audit,
            reason="archive",
        )

        await _invalidate_experiment_cache(cache_control, experiment_id)
        # The results cache's key does not name the status (#2206), and the
        # daily results end on the archive's day: clear both (this also
        # clears the results route's cache).
        await _invalidate_computed_results(cache_control, experiment_id)

        # Serialise through the service so `metrics` comes from the
        # metric_definitions relationship (the ORM `metrics` column is JSONB).
        return ExperimentResponse.model_validate(
            ExperimentService(db).to_response_dict(experiment)
        )
    except HTTPException:
        # Let deliberate 4xx responses through instead of wrapping them in a 500.
        raise
    except Exception as e:
        raise unexpected_failure(
            e,
            "Experiment archive",
            "Could not archive the experiment",
            db=db,
            logger=logger,
        )


@router.post(
    "/{experiment_id}/unarchive",
    response_model=ExperimentResponse,
    summary="Unarchive experiment (beta)",
    response_description="Returns the experiment, now COMPLETED",
    openapi_extra={"x-stability": "beta"},
)
async def unarchive_experiment(
    experiment_id: UUID = Path(
        ..., description="The ID of the experiment to unarchive"
    ),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
    cache_control: Dict[str, Any] = Depends(deps.get_cache_control),
) -> ExperimentResponse:
    """
    Unarchive an experiment (beta).

    An archived experiment with a start date and an end date at or before now
    becomes COMPLETED: its results read as they did while it was archived,
    nobody is assigned to it, and it can be archived again. Only its status
    changes. Any other archived experiment is refused: it never comes back
    running, because that would restart its traffic, and nothing stores the
    status it had before it was archived. Clone it to run it again.

    The same permission as archiving: READ and UPDATE on experiments, whoever
    created it. Written to the audit log as an experiment update with the
    reason `unarchive`.

    Returns:
        ExperimentResponse: The experiment with COMPLETED status

    Raises:
        HTTPException 400: If the experiment is not archived, or has no start
            date, or its end date is missing or still ahead
        HTTPException 403: If the caller's role does not hold UPDATE on experiments
        HTTPException 404: If the experiment does not exist
    """
    try:
        experiment = db.query(Experiment).filter(Experiment.id == experiment_id).first()
        if not experiment:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Experiment not found"
            )

        # READ and UPDATE on experiments, as archive asks; who created it is
        # not considered
        experiment = deps.get_experiment_change_access(experiment, current_user)

        refusal = unarchive_refusal(experiment, datetime.now(timezone.utc))
        if refusal is not None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=refusal)

        before_audit = audit_snapshot(EntityType.EXPERIMENT, experiment)

        ExperimentService(db).unarchive_experiment(experiment)

        record_experiment_change(
            db,
            current_user,
            ActionType.EXPERIMENT_UPDATE,
            experiment_id,
            before_audit,
            reason="unarchive",
        )

        await _invalidate_experiment_cache(cache_control, experiment_id)
        # The results cache's key does not name the status (#2206).
        await results_endpoints.clear_cached_results(experiment_id)

        return ExperimentResponse.model_validate(
            ExperimentService(db).to_response_dict(experiment)
        )
    except HTTPException:
        raise
    except Exception as e:
        raise unexpected_failure(
            e,
            "Experiment unarchive",
            "Could not unarchive the experiment",
            db=db,
            logger=logger,
        )


# #2598: recording a decision (beta). This block, to the clone route, and its
# two modules (schemas/decision_record.py, services/decision_record.py) are
# what decision_criteria_tree.py takes out to stand for the release before it.
@router.post(
    "/{experiment_id}/decision",
    response_model=DecisionRecord,
    summary="Record a decision (beta)",
    response_description="Returns the decision as recorded, with the verdict at that moment",
    openapi_extra={"x-stability": "beta"},
)
async def record_experiment_decision(
    decision: DecisionRecordRequest,
    experiment_id: UUID = Path(
        ..., description="The ID of the experiment to record a decision on"
    ),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
    cache_control: Dict[str, Any] = Depends(deps.get_cache_control),
) -> DecisionRecord:
    """
    Record a decision on an experiment (beta): ship one treatment, or keep the
    control.

    Recording changes nothing else: not the experiment's status, its
    variants' traffic, who is assigned, or what the results answer. To stop
    the experiment, complete it; a roll-back is recorded as `keep_control`.

    The record holds the decision with the verdict the results answer at that
    moment, read as `GET /api/v1/experiments/{experiment_id}/results` reads
    it: the experiment's stored settings, and the cached answer while there is
    one. That is `verdict` (the results' `summary.recommendation`), the
    variant it ships, the decision criteria and reasons of `summary.decision`
    (null and empty for an experiment without criteria), the engine version
    and when those results were computed. When the results cannot be
    computed, nothing is recorded and the answer is the results' own 500.

    The record is stored as the experiment's latest decision, replacing any
    earlier one, and written to the audit log as `experiment_decision`, with
    the note as the entry's reason; the two are written together or not at
    all. The experiment's own responses do not carry it.

    The same permission as complete and archive: READ and UPDATE on
    experiments, whoever created it.

    Returns:
        DecisionRecord: The decision as recorded

    Raises:
        HTTPException 400: If the experiment is a draft or archived
        HTTPException 403: If the caller's role does not hold READ and UPDATE on experiments
        HTTPException 404: If the experiment does not exist
        HTTPException 422: If the body is not valid, or variant_id is not one of
            the experiment's treatments
        HTTPException 500: If the results cannot be computed, or the record
            cannot be written; nothing is recorded
    """
    # The work, the results' computation among it, runs in one worker trip
    # (#1738), after the request's session has given its connection back, as
    # OffLoopRoute does for a synchronous handler.
    release_request_sessions()
    record = await run_in_threadpool(
        _record_decision, experiment_id, decision, current_user, db
    )
    # The write moved the experiment's updated_at: drop its cached detail.
    await _invalidate_experiment_cache(cache_control, experiment_id)
    return record


def _refuse_decision(experiment: Experiment, decision: DecisionRecordRequest) -> None:
    """400 for a draft or archived experiment; 422 at ``variant_id`` for a
    ship target that is not one of the experiment's treatments."""
    if experiment.status in (ExperimentStatus.DRAFT, ExperimentStatus.ARCHIVED):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=DECISION_STATUS_REFUSED.format(status=experiment.status.value),
        )
    problem = ship_target_problem(experiment.variants, decision.variant_id)
    if problem is not None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=[
                {"loc": ["body", "variant_id"], "msg": problem, "type": "value_error"}
            ],
        )


def _record_decision(
    experiment_id: UUID,
    decision: DecisionRecordRequest,
    current_user: User,
    db: Session,
) -> DecisionRecord:
    """The work of ``POST /experiments/{experiment_id}/decision`` on *db*: the
    checks, the verdict read from the results, then the record and its audit
    entry, committed together."""
    try:
        experiment = db.query(Experiment).filter(Experiment.id == experiment_id).first()
        if not experiment:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Experiment not found"
            )

        # READ and UPDATE on experiments; who created it is not considered
        experiment = deps.get_experiment_change_access(experiment, current_user)
        _refuse_decision(experiment, decision)

        # The verdict at this moment: what GET /experiments/{id}/results
        # answers now, from the results route's own function with the
        # experiment's stored settings, its cache and its snapshot rule. What
        # it raises is the answer, and nothing is recorded.
        results = results_endpoints.get_experiment_results(
            experiment_id=experiment_id,
            confidence_level=None,
            correction_method=None,
            use_cache=True,
            breakdown=None,
            db=db,
            current_user=None,
        )

        # The row again, for update: the status checked is the one the record
        # is written on, and two records sent at once are written in turn.
        experiment = _read_row_for_update(db, experiment_id)
        if experiment is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Experiment not found"
            )
        _refuse_decision(experiment, decision)

        record = record_from_results(
            results,
            decision,
            recorded_by=current_user.id,
            recorded_at=datetime.now(timezone.utc),
        )
        experiment.decision_record = stored_record(record)
        # The record and its entry are kept or lost together (#1042).
        with AuditService.audit_with_change(
            db,
            action=ActionType.EXPERIMENT_DECISION,
            entity_type=EntityType.EXPERIMENT,
            entity_id=experiment.id,
        ):
            AuditService.record(
                db,
                actor=current_user,
                action=ActionType.EXPERIMENT_DECISION,
                entity_type=EntityType.EXPERIMENT,
                entity_id=experiment.id,
                entity_name=experiment.name,
                after=audit_value(record),
                reason=record.note,
            )
        db.commit()
        return record
    except HTTPException:
        _end_transaction_on_refusal(db)
        raise
    except Exception as e:
        raise unexpected_failure(
            e,
            "Experiment decision",
            "Could not record the decision",
            db=db,
            logger=logger,
        )


@router.post(
    "/{experiment_id}/clone",
    response_model=ExperimentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Clone experiment",
    response_description="Returns the cloned experiment",
)
async def clone_experiment(
    experiment_id: UUID = Path(..., description="The ID of the experiment to clone"),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
    cache_control: Dict[str, Any] = Depends(deps.get_cache_control),
) -> ExperimentResponse:
    """
    Clone an experiment.

    This endpoint creates a new experiment that is a copy of an existing experiment.
    The cloned experiment will:
    - Have a name prefixed with "Copy of", shortened to fit the 100-character
      name limit when the source's name is long
    - Be in DRAFT status
    - Have the same variants, metrics, and configuration as the original
    - Have its CUPED covariate (`variance_reduction_config.covariate_metric_id`)
      on its own copy of the metric the original's names
    - Have the original's decision criteria (beta), activation event (beta)
      and `optimization_type` as stored; the request takes no body, so none
      can be changed here
    - Have the current user as the owner

    This is useful for creating variations of existing experiments or repeating
    successful experiments with minor modifications.

    Returns:
        ExperimentResponse: The newly created cloned experiment

    Raises:
        HTTPException 403: If the caller's role does not hold READ and CREATE on experiments
        HTTPException 404: If the source experiment doesn't exist
        HTTPException 422: If the source's stored visual settings or page
            changes (#1545), which the clone copies, are not valid
    """
    try:
        # Get source experiment
        experiment = db.query(Experiment).filter(Experiment.id == experiment_id).first()
        if not experiment:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Experiment not found"
            )

        # A clone is a new experiment: READ on the source, and CREATE, which
        # the create route requires too.
        experiment = deps.get_experiment_read_access(experiment, current_user)
        if not check_permission(current_user, ResourceType.EXPERIMENT, Action.CREATE):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=get_permission_error_message(
                    ResourceType.EXPERIMENT, Action.CREATE
                ),
            )

        # A clone stores a new experiment of the source's type, so it is held
        # to the same rule as create: a build that cannot route split-URL
        # traffic must not mint a second split-URL experiment from a legacy one.
        _reject_unroutable_split_url(experiment.experiment_type)

        # The clone's rules are the source's, and every segment they name
        # must still be usable (#440); so must every segment it would
        # balance within (#448).
        refuse_clone_with_unusable_segments(db, experiment.targeting_rules)
        refuse_clone_with_unusable_balance_segments(db, balance_setting(experiment))

        # The clone copies the source's visual settings and page changes, so
        # they are checked as a create checks them (#1545).
        visual_refusal = clone_visual_problem(experiment)
        if visual_refusal is not None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=visual_refusal,
            )

        # Create experiment service
        experiment_service = ExperimentService(db)

        # Clone experiment
        cloned_experiment = experiment_service.clone_experiment(
            experiment, current_user.id
        )

        cloned_id = (
            cloned_experiment.get("id")
            if isinstance(cloned_experiment, dict)
            else getattr(cloned_experiment, "id", None)
        )
        record_experiment_change(
            db,
            current_user,
            ActionType.EXPERIMENT_CREATE,
            cloned_id,
            reason=f"clone of {experiment_id}",
        )

        await _invalidate_experiment_cache(cache_control, None)

        return ExperimentResponse.model_validate(cloned_experiment)
    except HTTPException:
        # Let deliberate 4xx responses through instead of wrapping them in a 500.
        raise
    except Exception as e:
        raise unexpected_failure(
            e,
            "Experiment clone",
            "Could not clone the experiment",
            db=db,
            logger=logger,
        )


@router.get(
    "/{experiment_id}/daily-results",
    response_model=List[Dict[str, Any]],
    summary="Get daily experiment results",
    response_description="Returns the experiment results by day",
    responses={503: {"description": DAILY_MEAN_BUSY_RESPONSE}},
)
async def get_daily_experiment_results(
    experiment_id: UUID = Path(
        ..., description="The ID of the experiment to get results for"
    ),
    metric_id: Optional[UUID] = Query(
        None, description="Optional ID of specific metric to analyze"
    ),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
    cache_control: Dict[str, Any] = Depends(deps.get_cache_control),
) -> List[Dict[str, Any]]:
    """
    Get experiment results broken down by day.

    This endpoint retrieves the analytical results of an experiment by day, including:
    - Daily conversion rates for each variant
    - Daily sample sizes
    - Trend analysis over time

    This is useful for visualizing how the experiment is performing over time
    and identifying any temporal patterns or anomalies.

    Each metric carries ``analysis``, as ``GET /results`` names it. For a
    revenue, count, duration or custom metric (``analysis`` ``"mean"``) each
    variant also carries ``mean`` and ``cumulative_mean``, read from the
    values per user as ``GET /results/{id}/daily`` defines its points. Such
    a metric is computed by one request at a time per API process; another
    answers 503 with ``Retry-After``, which is not cached.

    Returns:
        List[Dict[str, Any]]: List of daily result objects

    Raises:
        HTTPException 400: If the experiment has no data or is in DRAFT status
        HTTPException 403: If the caller's role does not hold READ on experiments
        HTTPException 503: While another daily series of a mean metric is
            being computed in this process
    """
    try:
        # The lookup, the 404, 403 and DRAFT checks and the analysis run in the
        # thread pool, so a long analysis does not hold up this process's other
        # requests (#1762). The permission is decided here first, as in
        # get_experiment_results, and raised after the lookup, so the order
        # stays 404, 403, 400, and a refused caller never reaches the cache.
        # The cache client is async, so the cache is read and written here,
        # between the checks and the analysis.
        refusal = _results_read_refusal(current_user)
        db.close()
        await run_in_threadpool(_admit_results_read, experiment_id, refusal, db)

        cache_key = _daily_results_cache_key(experiment_id, metric_id)
        cached_data = await _cache_get(cache_control, cache_key)
        if cached_data:
            return json.loads(cached_data)

        try:
            results = await run_in_threadpool(
                _daily_results, experiment_id, metric_id, db
            )
        except DailyMeanBusy:
            # A busy slot is a 503 with Retry-After, never a 500, logs no
            # traceback, and is raised before the cache is written.
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=DAILY_MEAN_BUSY,
                headers={"Retry-After": str(DAILY_MEAN_RETRY_AFTER_SECONDS)},
            )
        except ValueError as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

        await _cache_set(cache_control, cache_key, results)

        return results
    except (HTTPException, MetricKindRefused):
        # Let deliberate 4xx responses through instead of wrapping them in a
        # 500 (a metric of a kind the view does not analyse answers 422).
        raise
    except Exception as e:
        raise unexpected_failure(
            e,
            "Experiment daily results",
            "Could not load the daily results",
            db=db,
            logger=logger,
        )


def _results_read_refusal(current_user: User) -> Optional[Exception]:
    """What the caller's permission check for the daily and segmented results
    raises, or None when it admits them.

    Called in the handler, before the request's session is closed: the check
    may read the caller's grants through that session, and once it is closed
    the user row is detached and is not read again. The value is raised by
    :func:`_admit_results_read` after the lookup.
    """
    try:
        deps.get_experiment_read_access(None, current_user)
    except Exception as exc:
        return exc
    return None


def _admit_results_read(
    experiment_id: UUID, refusal: Optional[Exception], db: Session
) -> None:
    """The checks of the daily and segmented results routes, read on *db*.

    404 for an unknown experiment, then *refusal* (see
    :func:`_results_read_refusal`), then 400 for a draft. Closes *db*.
    """
    try:
        experiment = db.query(Experiment).filter(Experiment.id == experiment_id).first()
        if not experiment:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Experiment not found"
            )

        if refusal is not None:
            raise refusal

        if experiment.status == ExperimentStatus.DRAFT:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot get results for experiments in DRAFT status",
            )
    finally:
        db.close()


def _daily_results(
    experiment_id: UUID, metric_id: Optional[UUID], db: Session
) -> List[Dict[str, Any]]:
    """The daily results of an admitted caller's request, read on *db*.

    Closes *db*.
    """
    try:
        analysis_service = AnalysisService(db)
        if metric_id:
            return analysis_service.get_daily_results(
                experiment_id=experiment_id, metric_id=metric_id
            )
        return analysis_service.get_daily_results(experiment_id=experiment_id)
    finally:
        db.close()


@router.get(
    "/{experiment_id}/segmented-results/{segment_by}",
    response_model=Dict[str, Any],
    summary="Get segmented experiment results",
    response_description="Returns the experiment results segmented by a property",
)
async def get_segmented_experiment_results(
    experiment_id: UUID = Path(
        ..., description="The ID of the experiment to get results for"
    ),
    segment_by: str = Path(
        ..., description="Property to segment results by (e.g., 'country', 'device')"
    ),
    metric_id: Optional[UUID] = Query(
        None, description="Optional ID of specific metric to analyze"
    ),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
    cache_control: Dict[str, Any] = Depends(deps.get_cache_control),
) -> Dict[str, Any]:
    """
    Get experiment results segmented by a specific property.

    This endpoint retrieves the analytical results of an experiment segmented
    by a specific property such as country, device, browser, etc.

    This is useful for understanding how the experiment performs for different
    user segments and identifying any variations in the experiment's effect
    across different user populations.

    Returns:
        Dict[str, Any]: Segmented results object

    Raises:
        HTTPException 400: If the experiment has no data or is in DRAFT status
        HTTPException 403: If the caller's role does not hold READ on experiments
    """
    try:
        # As get_daily_experiment_results (#1762): the permission decided here,
        # the checks and the analysis in the thread pool, the cache here.
        refusal = _results_read_refusal(current_user)
        db.close()
        await run_in_threadpool(_admit_results_read, experiment_id, refusal, db)
        if "\x00" in segment_by:
            # Refused before the cache: the database driver cannot bind it.
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=NUL_IN_DIMENSION
            )

        cache_key = _segmented_results_cache_key(experiment_id, segment_by, metric_id)
        cached_data = await _cache_get(cache_control, cache_key)
        if cached_data:
            return json.loads(cached_data)

        try:
            results = await run_in_threadpool(
                _segmented_results, experiment_id, segment_by, metric_id, db
            )
        except ValueError as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

        await _cache_set(cache_control, cache_key, results)

        return results
    except (HTTPException, MetricKindRefused):
        # Let deliberate 4xx responses through instead of wrapping them in a
        # 500 (a metric of a kind the view does not analyse answers 422).
        raise
    except Exception as e:
        raise unexpected_failure(
            e,
            "Experiment segmented results",
            "Could not load the segmented results",
            db=db,
            logger=logger,
        )


def _segmented_results(
    experiment_id: UUID, segment_by: str, metric_id: Optional[UUID], db: Session
) -> Dict[str, Any]:
    """The segmented results of an admitted caller's request, read on *db*.

    Closes *db*.
    """
    try:
        analysis_service = AnalysisService(db)
        if metric_id:
            return analysis_service.get_segmented_results(
                experiment_id=experiment_id,
                segment_by=segment_by,
                metric_id=metric_id,
            )
        return analysis_service.get_segmented_results(
            experiment_id=experiment_id, segment_by=segment_by
        )
    finally:
        db.close()


@router.post(
    "/{experiment_id}/metadata",
    response_model=Dict[str, Any],
    summary="Update experiment metadata",
    response_description="Returns the updated experiment with metadata",
)
async def update_experiment_metadata(
    # NUL or a lone surrogate anywhere in the body answers 422 (#961). Body()
    # sits inside Annotated because, as the default, FastAPI 0.141 drops the
    # validator beside it; with no default the parameter must come first.
    metadata: Annotated[
        Dict[str, Any],
        Body(..., description="Metadata to update"),
        storable_text_param("metadata"),
    ],
    experiment_id: UUID = Path(..., description="The ID of the experiment to update"),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
    cache_control: Dict[str, Any] = Depends(deps.get_cache_control),
) -> Dict[str, Any]:
    """
    Update experiment metadata.

    This endpoint allows updating additional metadata associated with an experiment,
    such as notes, insights, learnings, and other custom fields.

    This metadata is separate from the core experiment configuration and can be
    updated regardless of the experiment's status.

    Returns:
        Dict[str, Any]: The updated experiment with metadata

    Raises:
        HTTPException 403: If the caller's role does not hold UPDATE on experiments
        HTTPException 404: If the experiment doesn't exist
    """
    try:
        # Get experiment
        experiment = db.query(Experiment).filter(Experiment.id == experiment_id).first()
        if not experiment:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Experiment not found"
            )

        # READ and UPDATE on experiments; who created it is not considered
        experiment = deps.get_experiment_change_access(experiment, current_user)

        # Create experiment service
        experiment_service = ExperimentService(db)

        # Merge the new keys into the stored experiment_metadata JSONB column.
        # (`experiment.metadata` would be SQLAlchemy's table MetaData, which is
        # why this endpoint used to fail with a TypeError.)
        before_audit = audit_snapshot(EntityType.EXPERIMENT, experiment)
        current_metadata = dict(experiment.experiment_metadata or {})
        current_metadata.update(metadata)
        experiment.experiment_metadata = current_metadata
        db.commit()
        db.refresh(experiment)

        record_experiment_change(
            db,
            current_user,
            ActionType.EXPERIMENT_UPDATE,
            experiment_id,
            before_audit,
            reason="metadata",
        )
        updated_experiment = experiment_service.to_response_dict(experiment)

        await _invalidate_experiment_cache(cache_control, experiment_id)

        return updated_experiment
    except HTTPException:
        # Let deliberate 4xx responses through instead of wrapping them in a 500.
        raise
    except Exception as e:
        raise unexpected_failure(
            e,
            "Experiment metadata update",
            "Could not update the experiment's metadata",
            db=db,
            logger=logger,
        )


@router.get(
    "/analysis/sample-size",
    response_model=Dict[str, Any],
    summary="Calculate required sample size",
    response_description="Returns the required sample size for an experiment",
)
async def calculate_experiment_sample_size(
    baseline_rate: float = Query(
        ...,
        gt=0,
        lt=1,
        allow_inf_nan=False,
        description="Baseline conversion rate (0-1)",
    ),
    minimum_detectable_effect: float = Query(
        ...,
        gt=0,
        allow_inf_nan=False,
        description="Minimum detectable effect (relative change, e.g. 0.1 for 10%)",
    ),
    statistical_power: float = Query(
        0.8,
        ge=0.5,
        le=0.99,
        allow_inf_nan=False,
        description="Statistical power (0.5-0.99)",
    ),
    significance_level: float = Query(
        0.05,
        ge=0.01,
        le=0.1,
        allow_inf_nan=False,
        description=(
            "Significance level (0.01-0.1): 1 minus the experiment's confidence "
            "level. A correction divides it between the comparisons; the answer's "
            "alpha is each comparison's level."
        ),
    ),
    is_one_sided: bool = Query(
        False, description="Whether the test is one-sided (default: two-sided)"
    ),
    daily_traffic: Optional[int] = Query(
        None,
        gt=0,
        le=MAX_COUNT,
        description="Daily traffic to the experiment (optional)",
    ),
    traffic_allocation: Optional[float] = Query(
        None,
        gt=0,
        le=1,
        allow_inf_nan=False,
        description="Fraction of traffic allocated to the experiment (0-1)",
    ),
    variant_count: int = Query(
        2,
        ge=2,
        le=MAX_VARIANTS,
        description="Number of variants including control (2-100)",
    ),
    correction_method: str = Query(
        "none",
        pattern="^(none|bonferroni|benjamini_hochberg)$",
        description=(
            "Correction for comparing several variants with the control: send the "
            "experiment's correction_method. 'bonferroni' and 'benjamini_hochberg' "
            "plan each comparison at significance_level / (variant_count - 1), as "
            "GET /api/v1/results/{experiment_id}/sample-size does; "
            "Benjamini-Hochberg is planned at Bonferroni's level. The default, "
            "'none', plans each comparison at significance_level."
        ),
    ),
    current_user: User = Depends(deps.get_current_active_user),
) -> Dict[str, Any]:
    """
    The users each variant needs, for planning a new experiment.

    Plans a two-proportion test of a relative lift of ``minimum_detectable_effect``
    over ``baseline_rate`` (pooled variance under the null hypothesis, unpooled
    under the alternative), the formula ``GET /api/v1/results/{experiment_id}/sample-size``
    uses. With ``correction_method`` ``bonferroni`` or ``benjamini_hochberg``, each
    of the ``variant_count - 1`` comparisons with the control is planned at
    ``significance_level / (variant_count - 1)``; Benjamini-Hochberg is planned at
    Bonferroni's level. The answer echoes ``correction_method``, ``comparisons`` and
    ``alpha``, the significance each comparison is planned at. With ``daily_traffic``
    and ``traffic_allocation`` it also estimates the days needed, assuming an even
    split. Nothing is saved.

    A baseline that the effect raises to 100% or more answers 422, and so does one
    too close to its treatment rate for the size to be a finite number.
    """
    import math

    # The treatment rate has to be a probability. Past 100% the formula takes
    # the square root of a negative variance.
    treatment_rate = baseline_rate + baseline_rate * minimum_detectable_effect
    if baseline_rate * (1 + minimum_detectable_effect) >= 1 or treatment_rate >= 1:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=TREATMENT_RATE_CEILING_MESSAGE,
        )

    # Each of the variant_count - 1 comparisons with the control is planned at
    # significance_level / (variant_count - 1) under either correction, as the
    # results page's Sample Size tab plans it (results.py; Bonferroni bounds
    # Benjamini-Hochberg, so BH is planned at Bonferroni's level). The division
    # comes after validation, so 99% with several variants can be planned.
    comparisons = variant_count - 1
    alpha = (
        significance_level
        if correction_method == "none"
        else significance_level / comparisons
    )

    # Two arms through the same formula as the results page's Sample Size tab
    # (pooled variance under H0, unpooled under H1), at the per-comparison
    # alpha; every variant needs this many users.
    try:
        samples_per_variant = sample_size_two_proportions(
            p1=baseline_rate,
            p2=treatment_rate,
            alpha=alpha,
            power=statistical_power,
            two_tailed=not is_one_sided,
        )
    except SampleSizeNotFiniteError:
        # The treatment rate is too close to the baseline for the size to be a
        # finite number (an effect or a baseline near zero).
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=SAMPLE_SIZE_NOT_FINITE_MESSAGE,
        )

    # Calculate total sample size
    total_samples = samples_per_variant * variant_count

    # Calculate estimated duration if daily traffic and allocation are provided
    estimated_duration_days = None
    notes = None

    if daily_traffic is not None and traffic_allocation is not None:
        if traffic_allocation <= 0 or traffic_allocation > 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Traffic allocation must be between 0 and 1",
            )

        # Calculate daily experiment traffic
        daily_experiment_traffic = daily_traffic * traffic_allocation

        # Calculate daily traffic per variant
        daily_variant_traffic = daily_experiment_traffic / variant_count

        # A traffic share so small that the users per variant per day come to 0
        # (5e-324 of one user), or a day count too large to be a finite number,
        # cannot be calculated with: the fixed out-of-range 422, not a 500.
        if not daily_variant_traffic > 0:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=OUT_OF_RANGE_MESSAGE,
            )
        days = samples_per_variant / daily_variant_traffic
        if not math.isfinite(days):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=OUT_OF_RANGE_MESSAGE,
            )

        # Calculate days needed
        days_needed = math.ceil(days)

        # Add estimates for different time periods
        estimated_duration_days = {
            "days": days_needed,
            "weeks": math.ceil(days_needed / 7),
            "months": math.ceil(days_needed / 30),
        }

        # Add notes for very long or very short experiments
        if days_needed < 7:
            notes = "This experiment is very short. Consider implementing proper guardrails to avoid data quality issues."
        elif days_needed > 90:
            notes = "This experiment will take a long time to complete. Consider increasing traffic allocation, reducing the number of variants, or adjusting the minimum detectable effect."

    # Return response
    return {
        "baseline_rate": baseline_rate,
        "minimum_detectable_effect": minimum_detectable_effect,
        "statistical_power": statistical_power,
        "significance_level": significance_level,
        "is_one_sided": is_one_sided,
        "correction_method": correction_method,
        "comparisons": comparisons,
        "alpha": alpha,
        "samples_per_variant": samples_per_variant,
        "total_samples": total_samples,
        "estimated_duration_days": estimated_duration_days,
        "notes": notes,
    }


@router.post(
    "/schedules/process",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Manually trigger experiment schedule processing",
    description="Admin-only endpoint to manually process scheduled experiments",
    response_description="Processing scheduled experiments",
)
async def trigger_schedule_processing(
    background_tasks: BackgroundTasks,
    current_user: User = Depends(deps.get_current_active_user),
) -> Dict[str, str]:
    """
    Manually trigger the scheduler to process experiments with scheduled dates.

    This is an admin-only endpoint that runs the scheduler process to:
    1. Activate experiments that have reached their start_date
    2. Complete experiments that have reached their end_date
    3. Check the guardrails of active experiments (beta): a breached
       guardrail whose action is pause pauses its experiment, and each new
       breach or not-measured reason is alerted

    The processing happens in a background task to avoid blocking the response.

    Returns:
        A status message

    Raises:
        HTTPException 403: If user is not an admin
    """
    # Only allow admin users to trigger this
    if not current_user.is_superuser:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only administrators can trigger scheduled processing",
        )

    # Process the scheduled experiments in the background
    background_tasks.add_task(experiment_scheduler.process_scheduled_experiments)

    return {"status": "Processing scheduled experiments in the background"}


@router.get(
    "/{experiment_id}/split-url/preview",
    summary="Preview split URL assignment for a user",
    response_description=(
        "The URL that visitor id gets now, without recording anything"
    ),
    responses={
        status.HTTP_501_NOT_IMPLEMENTED: {
            "description": "The split_url module is not installed in this deployment",
        },
    },
)
async def preview_split_url_assignment(
    experiment_id: UUID = Path(..., description="The ID of the split URL experiment"),
    user_id: str = Query(..., description="The visitor id to preview"),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> Dict[str, Any]:
    """
    Returns the URL that visitor id gets now, without recording anything:
    their stored variant if they have one, else the variant a new visitor with
    that id would get (the bandit weights for a bandit experiment, else the
    traffic allocation). It checks no eligibility rule: a visitor the global
    holdout, mutual exclusion, targeting or traffic coverage would keep out is
    served the control page by POST /api/v1/tracking/split-url/assign instead.

    For ADMIN and DEVELOPER users (and superusers). A deployment without split
    URL testing (the core profile) answers 501.
    """
    # Declared here so the URL exists in every profile; the body is the
    # split_url module's, reached through backend.app.core.optional_modules.
    # The route's own access policy comes before the seam is consulted, so a
    # VIEWER is told no in every profile rather than learning from a 501
    # which bodies this build has (the same order the compliance routes use).
    if not (
        getattr(current_user, "is_superuser", False)
        or getattr(current_user, "role", None) in (UserRole.ADMIN, UserRole.DEVELOPER)
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only DEVELOPER or ADMIN users can access the split URL preview endpoint",
        )
    handler = split_url_preview_handler()
    if handler is None:
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail=SPLIT_URL_UNAVAILABLE_DETAIL,
        )
    return await handler(
        experiment_id=experiment_id,
        user_id=user_id,
        db=db,
        current_user=current_user,
    )
