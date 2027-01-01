"""
Tracking API endpoints.

This module provides API endpoints for experiment user assignment and event tracking.
These endpoints are designed to be called from client applications to participate
in experiments and record user interactions.
"""

import logging
import uuid
from datetime import datetime, timezone
from typing import Annotated, Any, Dict, List, Optional

from fastapi import (
    APIRouter,
    Body,
    Depends,
    HTTPException,
    Path,
    Query,
    Request,
    status,
)
from pydantic import ValidationError
from sqlalchemy import inspect
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from backend.app.api import deps
from backend.app.api.key_environment import (
    presented_environment,
    refuse_non_production,
)
from backend.app.api.off_loop_route import OffLoopRoute, release_request_sessions
from backend.app.api.sdk_scope import (
    require_batch_assign_key,
    require_production_ruleset_key,
    require_sdk_ruleset_key,
)
from backend.app.core.context_limits import check_context
from backend.app.core.logger import (
    failure_detail,
    failure_label,
    traceback_unless_database,
    unexpected_failure,
)
from backend.app.core.metrics import (
    record_event_duplicate,
    record_event_tracked,
    record_experiment_assignment,
)
from backend.app.models.api_key import APIKey
from backend.app.models.assignment import Assignment
from backend.app.models.event import Event
from backend.app.models.experiment import Experiment, ExperimentStatus
from backend.app.models.feature_flag import FeatureFlag
from backend.app.schemas.storable_text import storable_text_param
from backend.app.schemas.tracking import (
    AliasRequest,
    AliasResponse,
    AssignmentBatchRequest,
    AssignmentBatchResponse,
    AssignmentRequest,
    BatchAssignment,
    BatchAssignmentCounts,
    BatchVariant,
    EventBatchRequest,
    EventBatchResponse,
    EventCreate,
    EventRequest,
    EventResponse,
    UntaggedEventCreate,
    VariantAssignmentResponse,
)
from backend.app.services.assignment_service import (
    LAZY_VARIANTS_WITHOUT_VISUAL_CHANGES,
    WITHOUT_DECISION_COLUMNS,
    WITHOUT_VISUAL_CONFIG,
    AssignmentService,
)
from backend.app.services.bandit_routing import bandit_chooser
from backend.app.services.event_service import EventService
from backend.app.services.identity_aliases import (
    ANONYMOUS_ID_HAS_LINKS,
    ANONYMOUS_ID_LINKED_ELSEWHERE,
    MAX_ANONYMOUS_IDS_PER_USER,
    USER_ID_AT_CAP,
    USER_ID_IS_LINKED,
    AliasConflict,
    holder_of,
    link,
    person_of,
)

# Create router
router = APIRouter(route_class=OffLoopRoute)

logger = logging.getLogger(__name__)


def _invalid_event_detail(exc: ValidationError) -> str:
    """The 422 for an event the stored-event model refused: the field names
    only. pydantic's own text repeats the values that were sent."""
    fields = sorted(
        {
            str(error["loc"][0]) if error.get("loc") else "event"
            for error in exc.errors()
        }
    )
    return f"Invalid event: {', '.join(fields)} not valid"


def _unknown_keys_detail(
    experiment_key: Optional[str], feature_flag_key: Optional[str]
) -> str:
    """The 404 for a request that gave a key and none of its keys was found.

    Names only the keys that were given, so it never prints ``None`` (#217).
    """
    if experiment_key and feature_flag_key:
        return (
            f"Neither experiment key '{experiment_key}' nor feature flag key "
            f"'{feature_flag_key}' was found."
        )
    if experiment_key:
        return (
            f"No experiment has the key '{experiment_key}'. Leave experiment_key "
            "out to record the event without an experiment."
        )
    return (
        f"No feature flag has the key '{feature_flag_key}'. Leave feature_flag_key "
        "out to record the event without a flag."
    )


#: The 404 sentence for each id field ``/tracking/events`` was given and could
#: not find (#400). It names the field, never the id that was sent.
_UNKNOWN_ID_SENTENCES = {
    "experiment_id": "No experiment has that experiment_id.",
    "feature_flag_id": "No feature flag has that feature_flag_id.",
    "variant_id": "No variant has that variant_id.",
}


def _unknown_ids_detail(fields: List[str]) -> str:
    """The 404 for an event by ids naming an id that is no stored row."""
    return " ".join(_UNKNOWN_ID_SENTENCES[field] for field in fields)


def _event_model(
    experiment_id: Any, feature_flag_id: Any
) -> type[EventCreate] | type[UntaggedEventCreate]:
    """The model ``/track`` and ``/batch`` build for one event.

    ``EventCreate`` refuses an event with neither id, so an event whose
    request named no key is built as ``UntaggedEventCreate`` (#217).
    """
    if experiment_id or feature_flag_id:
        return EventCreate
    return UntaggedEventCreate


def _variant_at_receipt(db: Session, experiment: Experiment, user_id: str) -> Any:
    """The variant ``/track`` and ``/batch`` tag an event with.

    The user's stored assignment, while the experiment is ACTIVE; otherwise
    ``None``. The status is the one read when the event is received. For a
    draft, paused, completed or archived experiment the event is stored with
    its ``experiment_id`` and no variant, so it counts in no variant's
    results: an event received while the experiment is not running is not
    taken as evidence about the variant the user was assigned. The assignment
    rows are kept, and ``backend/scripts/retag_events_from_assignments.py``
    can tag such events from them afterwards.
    """
    if experiment.status != ExperimentStatus.ACTIVE:
        return None
    assignment = (
        db.query(Assignment)
        .filter(
            Assignment.experiment_id == experiment.id,
            Assignment.user_id == user_id,
        )
        .order_by(Assignment.created_at.desc())
        .first()
    )
    return assignment.variant_id if assignment else None


def _holder_at_receipt(
    db: Session,
    experiment_id: Any,
    presented: str,
    experiment: Optional[Experiment] = None,
) -> tuple[str, Any]:
    """``(user id, variant)`` an event that names an experiment is stored with,
    when it was sent as *presented* (#449).

    An id never linked: itself, after one read of ``identity_aliases``. A
    linked id: the person's holder in the experiment
    (``identity_aliases.holder_of``, whatever the experiment's status). So a
    conversion sent under a known id after its anonymous id was assigned is
    stored under the assigned id and counts for it, with no change to any
    analysis path.

    With *experiment* (``/track`` and ``/batch``), the variant is the one the
    event is tagged with: :func:`_variant_at_receipt`'s for an id never
    linked, exactly as before; for a linked id, the holder's stored variant
    while the experiment is ACTIVE. Without it (``/events``, which keeps the
    variant it was given), the variant is None.
    """
    person = person_of(db, presented)
    if not person.linked:
        if experiment is None:
            return presented, None
        return presented, _variant_at_receipt(db, experiment, presented)
    holder, row = holder_of(db, person, experiment_id)
    if experiment is None or row is None:
        return holder, None
    if experiment.status != ExperimentStatus.ACTIVE:
        return holder, None
    return holder, row.variant_id


def _event_response(
    event: Event,
    *,
    event_id: Optional[str],
    stored_id: Any = None,
    user_id: Optional[str] = None,
) -> EventResponse:
    """Build the public response model from an Event.

    For a stored event, ``event`` is the row and ``stored_id`` is None. For a
    duplicate (#1543), ``event`` is the one this request built and never
    stored, and ``stored_id`` is the id of the event already stored with the
    same key: the answer's ``id`` is that one, and every other field comes
    from this request or this request's time, never from the stored row.
    ``user_id`` is the id the request sent, when the event is stored under
    the holder of a linked id (#449): the answer echoes what was sent.
    """
    duplicate = stored_id is not None
    return EventResponse(
        id=str(stored_id if duplicate else event.id),
        event_type=event.event_type,
        event_name=event.event_name or event.event_type,
        user_id=user_id if user_id is not None else event.user_id,
        experiment_id=str(event.experiment_id) if event.experiment_id else None,
        feature_flag_id=str(event.feature_flag_id) if event.feature_flag_id else None,
        variant_id=str(event.variant_id) if event.variant_id else None,
        value=event.value,
        properties=event.event_metadata,
        timestamp=event.created_at,
        created_at=event.created_at,
        updated_at=event.updated_at or datetime.now(timezone.utc),
        duplicate=duplicate,
        event_id=event_id,
    )


def _store_once(
    db: Session,
    event_data: EventCreate | UntaggedEventCreate,
    event_id: Optional[str],
    *,
    route: str,
    allow_untagged: bool,
    claim_user_id: Optional[str],
) -> tuple[Event, Any]:
    """Store one event unless its ``event_id`` was already stored (#1543).

    Returns ``(event, stored_id)``: the stored row and None, or, for a
    duplicate, the event this request built (never stored) and the id of the
    event already stored. Counts the event in ``events_tracked_total`` only
    when a row was written, and a duplicate in ``events_duplicate_total``.
    ``claim_user_id`` is the id the request sent: an event is stored once per
    user id as sent, also when it is stored under a linked id's holder
    (#449), so a retry that straddles a link is still one event. It is passed
    on only when it differs from the event's user, so an id never linked is
    stored as before.
    """
    claim = (
        {"claim_user_id": claim_user_id}
        if claim_user_id is not None and claim_user_id != event_data.user_id
        else {}
    )
    stored_id, created, event = EventService(db).track_event_once(
        event_data, event_id, allow_untagged=allow_untagged, **claim
    )
    if created:
        record_event_tracked(str(event_data.event_type))
        return event, None
    record_event_duplicate(route)
    return EventService.build_event(
        event_data, allow_untagged=allow_untagged
    ), stored_id


def _reread_without_visual_settings(db: Session, experiment: Experiment) -> None:
    """Read back an *experiment* a commit expired, as touching it would, but
    without ``visual_config`` or the decision columns (#2598), and so that its
    variants then load without their ``visual_changes`` (#1545).

    A commit expires every column, and touching the expired object reloads
    each one, whatever the query that loaded it deferred. ``Session.get``
    with ``populate_existing`` reads the row with the statement that reload
    uses, and takes options. Nothing is read for an object no commit expired.
    """
    state = inspect(experiment)
    if not state.expired:
        return
    db.get(
        Experiment,
        state.identity,
        options=[
            WITHOUT_VISUAL_CONFIG,
            *WITHOUT_DECISION_COLUMNS,
            LAZY_VARIANTS_WITHOUT_VISUAL_CHANGES,
        ],
        populate_existing=True,
    )


def _not_running_answer(
    request: AssignmentRequest, experiment: Experiment
) -> VariantAssignmentResponse:
    """``/assign``'s answer for an experiment that is not ACTIVE.

    The experiment's control variant, ``assigned: false`` and ``reason`` set
    to the status (``draft``, ``paused``, ``completed`` or ``archived``), for
    every user, enrolled or not. Nothing is recorded: no assignment, no view
    event, no holdout population row, no bandit call. Stored assignments are
    left as they are, so a resumed experiment answers each enrolled user with
    their variant again.

    An experiment with no variant flagged as the control answers 404: serving
    its first variant could show a treatment to everyone. Neither a draft nor
    any other experiment can be put in that state through the API, which
    refuses an experiment without a control on create and on update; only a
    direct database write makes one.
    """
    reason = experiment.status.value
    control = next((v for v in experiment.variants or [] if v.is_control), None)
    if control is None:
        if experiment.status == ExperimentStatus.DRAFT:
            detail = (
                f"Experiment '{request.experiment_key}' is a draft with no control "
                "variant: mark one of its variants as the control."
            )
        else:
            detail = (
                f"Experiment '{request.experiment_key}' is {reason} and has no "
                "control variant to serve."
            )
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=detail)
    record_experiment_assignment(experiment_id=str(experiment.id), variant_id=reason)
    return VariantAssignmentResponse(
        experiment_key=request.experiment_key,
        user_id=request.user_id,
        variant_id=str(control.id),
        variant_name=control.name,
        is_control=bool(control.is_control),
        configuration=control.configuration,
        assigned=False,
        reason=reason,
    )


@router.get("/")
def get_tracking():
    """
    Tracking API information endpoint.

    Returns general information about the tracking API endpoints.
    """
    return {"message": "Tracking API Endpoints"}


@router.post(
    "/assign",
    response_model=VariantAssignmentResponse,
    summary="Assign user to experiment variant",
    response_description="Returns the variant assignment for the user",
)
async def assign_user_to_experiment(
    http_request: Request,
    request: AssignmentRequest = Body(..., description="Assignment request data"),
    db: Session = Depends(deps.get_db),
    api_key_info: Dict[str, Any] = Depends(deps.get_api_key),
) -> VariantAssignmentResponse:
    """
    Assign a user to an experiment variant.

    This endpoint assigns a user to a variant of the specified experiment.
    It handles consistent assignment for returning users.

    The assignment is deterministic based on:
    - User ID
    - Experiment ID
    - Targeting rules
    - Traffic allocation percentages

    For an experiment that balances within groups, a new user's variant also
    depends on the users of their group assigned before them.

    This means that the same user will always get the same variant assignment
    for a specific experiment, including across experiments in the same mutual
    exclusion group: a user enrolled in one experiment of a group is not
    enrolled in another, even as experiments in the group are activated,
    paused or resumed.

    New users are first checked for eligibility: the global holdout, the
    experiment's mutual exclusion group, its targeting rules (evaluated
    against ``context``; top-level keys also answer ``user.<key>`` /
    ``device.<key>`` / ``app.<key>``) and, last, its traffic coverage (beta;
    ``coverage_percentage``, a hash of the user id and the experiment's key).
    Ineligible users receive HTTP 200 with the control variant,
    ``assigned: false`` and ``reason`` set to ``holdout`` |
    ``mutual_exclusion`` | ``targeting`` | ``coverage``; no assignment
    and no view event are recorded for them.  While a measurable global
    holdout is active, the user is still recorded for its results.  Existing
    assignments are always returned as-is.

    An experiment that is not ACTIVE (a draft, or paused, completed or
    archived) answers every user, enrolled or not, with HTTP 200, its control
    variant, ``assigned: false`` and ``reason`` set to its status: ``draft``
    | ``paused`` | ``completed`` | ``archived``.  Nothing is recorded, and
    users who were assigned keep their assignment, so a resumed experiment
    gives them their variant again.  A draft with no control variant answers
    404.

    **Authentication**: Requires a valid API key in the X-API-Key header.

    Returns:
        VariantAssignmentResponse: The variant assignment with configuration
        details plus ``assigned`` / ``reason``

    Raises:
        HTTPException 401: If the API key is invalid
        HTTPException 404: If no experiment has the key, or a draft has no
            control variant
        HTTPException 500: If there's an error during assignment
    """
    # Experiments run in production only (#2011): a staging or development key
    # is refused before anything is read or written. ``http_request`` is a
    # parameter with no default, so an in-process caller passes its own.
    refuse_non_production(presented_environment(http_request))
    # Closes ``db`` before it returns: the assignment runs in a worker thread
    # on the same session, closed again when the work is done. A caller must
    # not use ORM objects it loaded on ``db`` after this call (the split URL
    # assign route uses only the answer).
    db.close()
    return await run_in_threadpool(_assign_in_worker, request, db)


def _assign_in_worker(
    request: AssignmentRequest, db: Session
) -> VariantAssignmentResponse:
    """:func:`assign_one` on *db*, in a worker thread; closes *db*."""
    try:
        return assign_one(request, db)
    finally:
        db.close()


def assign_one(request: AssignmentRequest, db: Session) -> VariantAssignmentResponse:
    """``POST /api/v1/tracking/assign``'s answer for *request*, worked out on
    *db*, which is left open.

    Synchronous: it reads and writes through *db* as it goes, so call it from
    a worker thread, never from a coroutine on the event loop. Raises the
    route's ``HTTPException`` for every refusal and failure, with the route's
    status codes and fixed texts.
    """
    # The limits of backend.app.core.context_limits, before anything is read
    # or written.
    check_context(request.context)

    # Get experiment by key, whatever its status (the key is unique), without
    # the visual columns (#1545) or the decision columns (#2598), which no
    # assignment reads.
    experiment = (
        db.query(Experiment)
        .options(
            WITHOUT_VISUAL_CONFIG,
            *WITHOUT_DECISION_COLUMNS,
            LAZY_VARIANTS_WITHOUT_VISUAL_CHANGES,
        )
        .filter(Experiment.key == request.experiment_key)
        .first()
    )

    if not experiment:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No experiment has the key '{request.experiment_key}'.",
        )

    if experiment.status != ExperimentStatus.ACTIVE:
        return _not_running_answer(request, experiment)

    # Create assignment service
    assignment_service = AssignmentService(db)

    # Multi-armed bandit experiments: route *new* users according to the
    # latest BanditState weights.  Existing (sticky) assignments always win
    # because assign_user returns the stored row before using the override.
    override_variant_id: Optional[uuid.UUID] = bandit_chooser(db, experiment)(
        request.user_id
    )

    def assign_and_answer() -> VariantAssignmentResponse:
        # Reads again only if a commit since the query expired it.
        _reread_without_visual_settings(db, experiment)
        # Attempt to assign the user
        assignment_data = assignment_service.assign_user(
            user_id=request.user_id,
            experiment_id=str(experiment.id),
            context=request.context,
            override_variant_id=override_variant_id,
        )

        # assign_user's commit expired the experiment (#1545: re-read it, as
        # touching it would, without the visual columns).
        _reread_without_visual_settings(db, experiment)

        # Get the variant
        variant_id = assignment_data.get("variant_id")
        variant = next(
            (v for v in experiment.variants if str(v.id) == variant_id),
            None,
        )

        if not variant:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Assigned variant not found in experiment",
            )

        # Prometheus: count every assignment decision handed out (label by
        # experiment/variant id; ineligible users are counted under their
        # reason so holdout/exclusion volume is visible too).
        assigned_flag = bool(assignment_data.get("assigned", True))
        record_experiment_assignment(
            experiment_id=str(experiment.id),
            variant_id=str(variant.id)
            if assigned_flag
            else str(assignment_data.get("reason") or "ineligible"),
        )

        # Create response.  Ineligible users (holdout / mutual exclusion /
        # targeting / coverage) get the control variant with assigned=False.
        return VariantAssignmentResponse(
            experiment_key=request.experiment_key,
            user_id=request.user_id,
            variant_id=str(variant.id),
            variant_name=variant.name,
            is_control=bool(variant.is_control),
            configuration=variant.configuration,
            assigned=bool(assignment_data.get("assigned", True)),
            reason=str(assignment_data.get("reason") or "assigned"),
        )

    try:
        # Every experiment is assigned here, in the worker thread the route
        # hands this to. That includes a balanced experiment, whose new user
        # takes a place from their group's counter row, which another request
        # can be holding (#448).
        return assign_and_answer()
    except ValidationError as e:
        # A response that does not build is not the caller's mistake, and
        # pydantic's text repeats the values: answer as an unexpected failure.
        raise unexpected_failure(
            e,
            "Tracking assign",
            "Could not assign the user to the experiment",
            db=db,
            logger=logger,
        )
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )
    except Exception as e:
        logger.error(
            "Tracking assign failed (%s)",
            failure_label(e),
            exc_info=traceback_unless_database(e),
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=failure_detail("Could not assign the user to the experiment"),
        )


#: The 409 for an experiment that stopped accepting users part-way through a
#: batch (paused, completed or deleted, or its variants changed). The users
#: before that point are committed, one by one, as N single calls would be.
EXPERIMENT_CHANGED_DETAIL = (
    "The experiment changed during the request. Users earlier in the list may "
    "already be assigned; resending the same request is safe."
)

#: The sentence of the 500 for any other failure part-way through a batch.
BATCH_FAILURE_SENTENCE = "Could not assign the users to the experiment"


@router.post(
    "/assign/batch",
    response_model=AssignmentBatchResponse,
    summary="Assign a list of users to an experiment (beta)",
    response_description="Each user's variant, in request order",
    openapi_extra={"x-stability": "beta"},
    responses={
        401: {"description": "No API key, or an unknown, expired or revoked one"},
        403: {
            "description": "The key lacks the sdk:ruleset scope, or its owner "
            "can no longer change feature flags or experiments"
        },
        404: {"description": "No ACTIVE experiment has that key; nobody is assigned"},
        409: {
            "description": "The experiment changed during the request; users "
            "earlier in the list may be assigned, and resending is safe"
        },
        429: {"description": "More than 60 requests a minute from this address"},
    },
)
async def assign_users_to_experiment_batch(
    request: AssignmentBatchRequest = Body(
        ..., description="The experiment and its users"
    ),
    db: Session = Depends(deps.get_db),
    api_key: APIKey = Depends(require_batch_assign_key),
) -> AssignmentBatchResponse:
    """
    Assign up to 1,000 users to an ACTIVE experiment in one request.

    Each user gets what ``POST /api/v1/tracking/assign`` would give them, with
    the bandit weights read at the start of the request: the same eligibility
    checks for a new user (global holdout, mutual exclusion group, targeting
    rules against that user's ``context``, traffic coverage) and the same
    sticky answer for a user already assigned. ``counts`` has a key for each
    of the five ``reason`` values a user of an ACTIVE experiment can get. Users are processed in request order and each new
    assignment is committed on its own, as N single calls would be. For an
    experiment that balances within groups, the same list sent in another
    order can split differently; each user keeps the variant they got.

    Only assignments are recorded, never a view event: the user's first
    ``POST /api/v1/tracking/assign`` records that they saw the experiment.

    **Authentication**: an API key with the ``sdk:ruleset`` scope, whose owner
    can change feature flags and experiments: ADMIN, DEVELOPER, a superuser, or
    in the full profile anyone whose custom roles or direct grants give
    ``feature_flag (update)`` and ``experiment (update)``. A key whose owner can
    change feature flags but not experiments is refused with 403 before anyone
    is assigned.

    An ``async def`` route that runs the batch in a worker thread, so a batch
    does not hold the event loop while it works through its users.
    """
    db.close()
    return await run_in_threadpool(_assign_users_in_batch, request, db)


def _assign_users_in_batch(
    request: AssignmentBatchRequest, db: Session
) -> AssignmentBatchResponse:
    """Assign *request*'s users on *db*, as the batch route answers; closes *db*."""
    try:
        # Every user's context is held to the limits of
        # backend.app.core.context_limits before the first user is assigned:
        # one over a limit refuses the whole request, and nobody is assigned.
        for index in range(len(request.users)):
            check_context(request.users[index].context, field=f"users[{index}]")

        experiment = (
            db.query(Experiment)
            .options(
                WITHOUT_VISUAL_CONFIG,
                *WITHOUT_DECISION_COLUMNS,
                LAZY_VARIANTS_WITHOUT_VISUAL_CHANGES,
            )
            .filter(
                Experiment.key == request.experiment_key,
                Experiment.status == ExperimentStatus.ACTIVE,
            )
            .first()
        )
        if not experiment:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Active experiment with key '{request.experiment_key}' not found",
            )

        # Plain values only from here on: every commit below expires the ORM
        # objects of a production session, and touching one again reloads it.
        experiment_id = str(experiment.id)
        variants = {
            str(v.id): BatchVariant(
                name=v.name,
                is_control=bool(v.is_control),
                configuration=v.configuration,
            )
            for v in experiment.variants
        }
        choose = bandit_chooser(db, experiment)
        service = AssignmentService(db)
        total = len(request.users)

        assignments: List[BatchAssignment] = []
        counts = BatchAssignmentCounts()
        for index, user in enumerate(request.users):
            try:
                data = service.assign_user(
                    user_id=user.user_id,
                    experiment_id=experiment_id,
                    track_exposure=False,
                    override_variant_id=choose(user.user_id),
                    context=user.context,
                )
            except ValidationError as e:
                # pydantic's ValidationError is a ValueError, and not the
                # experiment changing: an unexpected failure.
                logger.error(
                    "Batch assign failed at user %d of %d in experiment %s (%s)",
                    index + 1,
                    total,
                    experiment_id,
                    type(e).__name__,
                )
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail=failure_detail(BATCH_FAILURE_SENTENCE),
                )
            except ValueError as e:
                # assign_user raises ValueError when the experiment is gone, is
                # no longer ACTIVE, or its variants no longer fit.
                logger.warning(
                    "Batch assign stopped at user %d of %d: experiment %s changed (%s)",
                    index + 1,
                    total,
                    experiment_id,
                    type(e).__name__,
                )
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=EXPERIMENT_CHANGED_DETAIL,
                )
            except Exception as e:
                # The class name only: a database error's text repeats the
                # row's parameters, the user id among them.
                logger.error(
                    "Batch assign failed at user %d of %d in experiment %s (%s)",
                    index + 1,
                    total,
                    experiment_id,
                    type(e).__name__,
                )
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail=failure_detail(BATCH_FAILURE_SENTENCE),
                )

            variant_id = str(data.get("variant_id"))
            if variant_id not in variants:
                logger.error(
                    "Batch assign failed at user %d of %d in experiment %s "
                    "(assigned variant not in the experiment)",
                    index + 1,
                    total,
                    experiment_id,
                )
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail=failure_detail(BATCH_FAILURE_SENTENCE),
                )
            assigned = bool(data.get("assigned", True))
            reason = str(data.get("reason") or "assigned")
            record_experiment_assignment(
                experiment_id=experiment_id,
                variant_id=variant_id if assigned else reason,
            )
            assignments.append(
                BatchAssignment(
                    user_id=user.user_id,
                    variant_id=variant_id,
                    assigned=assigned,
                    reason=reason,
                )
            )
            if reason in BatchAssignmentCounts.model_fields:
                setattr(counts, reason, getattr(counts, reason) + 1)

        return AssignmentBatchResponse(
            experiment_key=request.experiment_key,
            variants=variants,
            assignments=assignments,
            counts=counts,
        )
    finally:
        db.close()


#: The 409 ``detail`` for each reason ``identity_aliases.link`` refuses a link
#: for (#449). None of them names either id.
ALIAS_CONFLICT_DETAILS: Dict[str, str] = {
    ANONYMOUS_ID_LINKED_ELSEWHERE: (
        "That anonymous_id is already linked to a different user_id. An "
        "anonymous_id can be linked to one user_id."
    ),
    ANONYMOUS_ID_HAS_LINKS: (
        "That anonymous_id already has other ids linked to it, so it cannot itself "
        "be linked. Links are one level deep; check that the two ids are not "
        "swapped."
    ),
    USER_ID_IS_LINKED: (
        "That user_id is itself linked to another user_id, so nothing can be "
        "linked to it. Links are one level deep; link to the user_id it is linked "
        "to, or check that the two ids are not swapped."
    ),
    USER_ID_AT_CAP: (
        f"That user_id already has {MAX_ANONYMOUS_IDS_PER_USER} anonymous_ids "
        "linked to it, the most allowed, so this anonymous_id was not linked."
    ),
}

#: The sentence of the 500 for any other failure to store a link.
ALIAS_FAILURE_SENTENCE = "Could not link the two ids"


@router.post(
    "/alias",
    response_model=AliasResponse,
    summary="Link an anonymous id to a known user id (beta)",
    response_description="The two ids as sent, and whether this request stored the link",
    openapi_extra={"x-stability": "beta"},
    # Links are production's only (#2011): the key below, refused outside it.
    dependencies=[Depends(require_production_ruleset_key)],
    responses={
        401: {
            "description": "No API key, or an unknown, expired or revoked one, or "
            "one whose owner is deactivated"
        },
        403: {
            "description": "The key lacks the sdk:ruleset scope, or its owner can "
            "no longer change feature flags"
        },
        409: {
            "description": "A rule refuses the link: the anonymous_id is linked "
            "to another user_id, one of the ids is already on the other side of "
            "a link, or the user_id has 100 anonymous_ids; nothing is written"
        },
        429: {"description": "Over the SDK rate limit for this address"},
    },
)
async def link_anonymous_id(
    request: AliasRequest = Body(
        ..., description="The anonymous id and the known user id of one person"
    ),
    db: Session = Depends(deps.get_db),
    api_key: APIKey = Depends(require_sdk_ruleset_key),
) -> AliasResponse:
    """
    Link an anonymous id to the known user id of the same person (beta).

    From then on the tracking routes answer either id as one person. In each
    experiment the assignment stored first among the person's ids is the
    answer for all of them, and an id with no assignment of its own gets no
    second one. An event sent under either id that names an experiment
    counts for that assignment. Nothing stored before the link is moved or
    changed, and feature flags are not linked.

    An anonymous id is linked to one user id and never moved, links are one
    level deep, and a user id has at most 100 anonymous ids. A link that
    already exists answers 200 with ``created: false`` and writes nothing; a
    link a rule refuses answers 409, and nothing is written. The answer
    repeats the two ids as sent; no refusal names either.

    **Authentication**: a server-side key, an API key with the
    ``sdk:ruleset`` scope whose owner can change feature flags: ADMIN,
    DEVELOPER, a superuser, or in the full profile anyone whose custom roles
    or direct grants give ``feature_flag (update)``. Call it from your
    backend.
    """
    # ``link`` waits for advisory locks another request can be holding, so it
    # runs in a worker thread, off the event loop: the request's sessions are
    # released first, then the lock, read, decision, insert and commit take
    # one trip.
    release_request_sessions()
    try:
        created = await run_in_threadpool(
            link, db, request.anonymous_id, request.user_id
        )
    except AliasConflict as conflict:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=ALIAS_CONFLICT_DETAILS[conflict.reason],
        ) from None
    except Exception as e:
        # The class name only: the driver's text repeats both ids.
        logger.error("Tracking alias failed (%s)", type(e).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=failure_detail(ALIAS_FAILURE_SENTENCE),
        ) from None
    return AliasResponse(
        anonymous_id=request.anonymous_id, user_id=request.user_id, created=created
    )


@router.post(
    "/track",
    response_model=EventResponse,
    summary="Track event",
    response_description="Returns confirmation of event tracking",
)
async def track_event(
    http_request: Request,
    request: EventRequest = Body(..., description="Event data to track"),
    db: Session = Depends(deps.get_db),
    api_key_info: Dict[str, Any] = Depends(deps.get_api_key),
) -> EventResponse:
    """
    Track an event for an experiment.

    This endpoint records a user interaction event associated with an experiment.
    Events are used to measure experiment metrics and outcomes.

    Event tracking can be associated with:
    - A specific experiment (using experiment_key)
    - A feature flag (using feature_flag_key)
    - Or both

    While the experiment is running (ACTIVE), the event is tagged with the
    variant the user is assigned to. An event for a draft, paused, completed
    or archived experiment is stored with the experiment and no variant, so
    it counts in no variant's results.

    Additional data can be included:
    - Numeric value (for revenue, durations, counts)
    - Metadata (additional contextual information)
    - Custom timestamp (defaults to server time if not provided)

    **Authentication**: Requires a valid API key in the X-API-Key header.

    Returns:
        EventResponse: Confirmation of successful event tracking with event ID

    Raises:
        HTTPException 401: If the API key is invalid
        HTTPException 422: If the event data is invalid
    """
    # Event tracking runs in production only, as assignment does (#2011).
    refuse_non_production(presented_environment(http_request))
    # Closes ``db`` before it returns: the event is stored in a worker thread
    # on the same session, closed again when the work is done.
    db.close()
    return await run_in_threadpool(_track_in_worker, request, db)


def _track_in_worker(request: EventRequest, db: Session) -> EventResponse:
    """:func:`track_one` on *db*, in a worker thread; closes *db*."""
    try:
        return track_one(request, db)
    finally:
        db.close()


def track_one(request: EventRequest, db: Session) -> EventResponse:
    """``POST /api/v1/tracking/track``'s answer for *request*, worked out on
    *db*, which is left open.

    Synchronous: it reads and writes through *db* as it goes, so call it from
    a worker thread, never from a coroutine on the event loop. Raises the
    route's ``HTTPException`` for every refusal and failure, with the route's
    status codes and fixed texts.
    """
    # Find experiment ID if specified
    experiment_id = None
    variant_id = None
    stored_user_id = request.user_id
    if request.experiment_key:
        experiment = (
            db.query(Experiment)
            .options(WITHOUT_VISUAL_CONFIG, *WITHOUT_DECISION_COLUMNS)
            .filter(Experiment.key == request.experiment_key)
            .first()
        )

        if experiment:
            experiment_id = experiment.id
            stored_user_id, variant_id = _holder_at_receipt(
                db, experiment.id, request.user_id, experiment
            )

    # Find feature flag ID if specified
    feature_flag_id = None
    if request.feature_flag_key:
        feature_flag = (
            db.query(FeatureFlag)
            .filter(FeatureFlag.key == request.feature_flag_key)
            .first()
        )

        if feature_flag:
            feature_flag_id = feature_flag.id

    # A key that was given and not found answers 404. Only an absent key
    # (missing, null or "") records the event with no experiment or flag, as
    # history (#217); " " counts as given.
    keys_given = bool(request.experiment_key) or bool(request.feature_flag_key)
    if keys_given and not experiment_id and not feature_flag_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=_unknown_keys_detail(
                request.experiment_key, request.feature_flag_key
            ),
        )

    try:
        # Create event data
        event_data = _event_model(experiment_id, feature_flag_id)(
            user_id=stored_user_id,
            event_type=request.event_type,
            event_name=request.event_name or request.event_type,
            experiment_id=str(experiment_id) if experiment_id else None,
            feature_flag_id=str(feature_flag_id) if feature_flag_id else None,
            variant_id=str(variant_id) if variant_id else None,
            value=request.value,
            properties=request.metadata,
            timestamp=request.timestamp or datetime.now(timezone.utc),
            event_id=request.event_id,
        )

        # Track the event, once per event_id (#1543) and id as sent
        event, stored_id = _store_once(
            db,
            event_data,
            request.event_id,
            route="track",
            allow_untagged=True,
            claim_user_id=request.user_id,
        )
        return _event_response(
            event,
            event_id=request.event_id,
            stored_id=stored_id,
            user_id=request.user_id,
        )
    except ValidationError as e:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=_invalid_event_detail(e),
        )
    except ValueError as e:
        # EventService's own sentences.
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Invalid event: {e!s}",
        )
    except Exception as e:
        logger.error(
            "Tracking event failed (%s)",
            failure_label(e),
            exc_info=traceback_unless_database(e),
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=failure_detail("Could not store the event"),
        )


@router.post(
    "/events",
    response_model=EventResponse,
    summary="Track event by ids",
    response_description="Returns the stored event",
    responses={
        404: {
            "description": "An experiment_id, feature_flag_id or variant_id names "
            "no stored row; the detail names each such field, and nothing is stored"
        },
    },
)
async def track_event_by_ids(
    http_request: Request,
    event_data: EventCreate = Body(
        ..., description="Event data keyed by experiment/flag ids"
    ),
    db: Session = Depends(deps.get_db),
    api_key_info: Dict[str, Any] = Depends(deps.get_api_key),
) -> EventResponse:
    """
    Track an event that names its experiment, flag and variant by id.

    Unlike ``/track`` (which resolves ``experiment_key``/``feature_flag_key``),
    this endpoint accepts ``experiment_id``/``feature_flag_id``/``variant_id``
    directly.  It is used by server-side integrations and the data seeding
    tooling that already hold the ids.

    An id that is not a UUID answers 422. A UUID that names no stored
    experiment, feature flag or variant answers 404 naming the field, and
    nothing is stored.

    **Authentication**: Requires a valid API key in the X-API-Key header.
    """
    # Event tracking runs in production only, as assignment does (#2011).
    refuse_non_production(presented_environment(http_request))
    # Closes ``db`` before it returns: the event is stored in a worker thread
    # on the same session, closed again when the work is done.
    db.close()
    return await run_in_threadpool(_track_by_ids_in_worker, event_data, db)


def _track_by_ids_in_worker(event_data: EventCreate, db: Session) -> EventResponse:
    """:func:`track_by_ids_one` on *db*, in a worker thread; closes *db*."""
    try:
        return track_by_ids_one(event_data, db)
    finally:
        db.close()


def track_by_ids_one(event_data: EventCreate, db: Session) -> EventResponse:
    """``POST /api/v1/tracking/events``'s answer for *event_data*, worked out
    on *db*, which is left open.

    Synchronous: it reads and writes through *db* as it goes, so call it from
    a worker thread, never from a coroutine on the event loop. Raises the
    route's ``HTTPException`` for every refusal and failure, with the route's
    status codes and fixed texts.
    """
    service = EventService(db)
    try:
        # Raises ValueError for an id that is not a UUID, as track_event does.
        unknown = service.unknown_id_fields(event_data)
        if not unknown:
            # An event that names an experiment is stored under the holder of
            # a linked id, with the variant it was given (#449).
            presented = event_data.user_id
            stored = event_data
            if event_data.experiment_id and presented is not None:
                holder, _ = _holder_at_receipt(
                    db, uuid.UUID(str(event_data.experiment_id)), presented
                )
                if holder != presented:
                    stored = event_data.model_copy(update={"user_id": holder})
            # Once per event_id (#1543) and id as sent, as /track and /batch.
            event, stored_id = _store_once(
                db,
                stored,
                event_data.event_id,
                route="events",
                allow_untagged=False,
                claim_user_id=presented,
            )
            return _event_response(
                event,
                event_id=event_data.event_id,
                stored_id=stored_id,
                user_id=presented,
            )
    except ValidationError as e:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=_invalid_event_detail(e),
        )
    except ValueError as e:
        # EventService's own sentences.
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Invalid event: {e!s}",
        )
    except Exception as e:
        logger.error(
            "Tracking event failed (%s)",
            failure_label(e),
            exc_info=traceback_unless_database(e),
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=failure_detail("Could not store the event"),
        )
    # An id named nothing: nothing was stored. The detail names the fields.
    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=_unknown_ids_detail(unknown),
    )


@router.post(
    "/batch",
    response_model=EventBatchResponse,
    summary="Track multiple events in batch",
    response_description="Returns batch processing results",
)
async def track_events_batch(
    http_request: Request,
    request: EventBatchRequest = Body(
        ...,
        description="Batch of events to track",
        examples={
            "default": {
                "summary": "Batch tracking example",
                "description": "A sample batch of events to track for an experiment",
                "value": {
                    "events": [
                        {
                            "event_type": "page_view",
                            "user_id": "user-123",
                            "experiment_key": "homepage-redesign",
                            "metadata": {"page": "/products", "referrer": "google"},
                        },
                        {
                            "event_type": "click",
                            "user_id": "user-123",
                            "experiment_key": "homepage-redesign",
                            "metadata": {"element": "buy-button"},
                        },
                    ]
                },
            }
        },
    ),
    db: Session = Depends(deps.get_db),
    api_key_info: Dict[str, Any] = Depends(deps.get_api_key),
) -> EventBatchResponse:
    """
    Track multiple events in a single batch operation.

    This endpoint allows tracking multiple events in a single request,
    improving performance for high-volume event tracking.

    The batch can contain up to 100 events. If any events fail validation,
    the response will include details about which events failed and why.

    Each event is tagged as ``/track`` tags it: with the user's variant while
    the experiment is running (ACTIVE), and with no variant for a draft,
    paused, completed or archived experiment.

    **Authentication**: Requires a valid API key in the X-API-Key header.

    Returns:
        EventBatchResponse: Results of the batch processing operation

    Raises:
        HTTPException 401: If the API key is invalid
        HTTPException 413: If the batch size exceeds the limit
        HTTPException 422: If the batch request format is invalid
    """
    # Event tracking runs in production only, as assignment does (#2011).
    refuse_non_production(presented_environment(http_request))
    # Closes ``db`` before it returns: the batch is stored in a worker thread
    # on the same session, closed again when the work is done.
    db.close()
    return await run_in_threadpool(_track_batch_in_worker, request, db)


def _track_batch_in_worker(
    request: EventBatchRequest, db: Session
) -> EventBatchResponse:
    """:func:`track_batch_one` on *db*, in a worker thread; closes *db*."""
    try:
        return track_batch_one(request, db)
    finally:
        db.close()


def track_batch_one(request: EventBatchRequest, db: Session) -> EventBatchResponse:
    """``POST /api/v1/tracking/batch``'s answer for *request*, worked out on
    *db*, which is left open.

    Synchronous: it reads and writes through *db* as it goes, so call it from
    a worker thread, never from a coroutine on the event loop. Raises the
    route's ``HTTPException`` for a refused batch, with the route's status
    code and text; an event's own failure is listed in the answer.
    """
    # Check batch size
    if len(request.events) > 100:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="Batch size exceeds the limit of 100 events",
        )

    # Initialize counters. A duplicate (#1543) counts in success_count and in
    # duplicate_count; nothing is written for it.
    success_count = 0
    failure_count = 0
    duplicate_count = 0
    errors = []

    # Process each event
    for index, event_request in enumerate(request.events):
        try:
            # Find experiment ID if specified
            experiment_id = None
            variant_id = None
            stored_user_id = event_request.user_id
            if event_request.experiment_key:
                experiment = (
                    db.query(Experiment)
                    .options(WITHOUT_VISUAL_CONFIG, *WITHOUT_DECISION_COLUMNS)
                    .filter(Experiment.key == event_request.experiment_key)
                    .first()
                )

                if experiment:
                    experiment_id = experiment.id
                    stored_user_id, variant_id = _holder_at_receipt(
                        db, experiment.id, event_request.user_id, experiment
                    )

            # Find feature flag ID if specified
            feature_flag_id = None
            if event_request.feature_flag_key:
                feature_flag = (
                    db.query(FeatureFlag)
                    .filter(FeatureFlag.key == event_request.feature_flag_key)
                    .first()
                )

                if feature_flag:
                    feature_flag_id = feature_flag.id

            # Skip if a key was given and none was found; an event that names
            # no key is stored as history (#217).
            keys_given = bool(event_request.experiment_key) or bool(
                event_request.feature_flag_key
            )
            if keys_given and not experiment_id and not feature_flag_id:
                failure_count += 1
                errors.append(
                    {
                        "index": index,
                        "event_type": event_request.event_type,
                        "user_id": event_request.user_id,
                        "error": _unknown_keys_detail(
                            event_request.experiment_key,
                            event_request.feature_flag_key,
                        ),
                    }
                )
                continue

            # Create event data
            event_data = _event_model(experiment_id, feature_flag_id)(
                user_id=stored_user_id,
                event_type=event_request.event_type,
                event_name=event_request.event_name or event_request.event_type,
                experiment_id=str(experiment_id) if experiment_id else None,
                feature_flag_id=str(feature_flag_id) if feature_flag_id else None,
                variant_id=str(variant_id) if variant_id else None,
                value=event_request.value,
                properties=event_request.metadata,
                timestamp=event_request.timestamp or datetime.now(timezone.utc),
                event_id=event_request.event_id,
            )

            # Track the event, once per event_id (#1543) and id as sent.
            # Items commit one at a time, so a repeat later in this batch
            # finds the earlier one.
            _, stored_id = _store_once(
                db,
                event_data,
                event_request.event_id,
                route="batch",
                allow_untagged=True,
                claim_user_id=event_request.user_id,
            )
            success_count += 1
            if stored_id is not None:
                duplicate_count += 1

        except ValidationError as e:
            failure_count += 1
            errors.append(
                {
                    "index": index,
                    "event_type": event_request.event_type,
                    "user_id": event_request.user_id,
                    "error": _invalid_event_detail(e),
                }
            )
        except ValueError as e:
            failure_count += 1
            errors.append(
                {
                    "index": index,
                    "event_type": event_request.event_type,
                    "user_id": event_request.user_id,
                    "error": str(e),
                }
            )
        except Exception as e:
            logger.error(
                "Tracking batch item failed (%s)",
                failure_label(e),
                exc_info=traceback_unless_database(e),
            )
            db.rollback()
            failure_count += 1
            errors.append(
                {
                    "index": index,
                    "event_type": event_request.event_type,
                    "user_id": event_request.user_id,
                    "error": failure_detail("Could not store this event"),
                }
            )

    # Return batch response
    return EventBatchResponse(
        success_count=success_count,
        failure_count=failure_count,
        duplicate_count=duplicate_count,
        errors=errors if errors else None,
    )


@router.get(
    # ``:path``: the id is everything after ``/assignments/``, slashes included
    # (``%2F`` is decoded before routing); ``min_length=1`` refuses the empty
    # id the converter would otherwise take.
    "/assignments/{user_id:path}",
    response_model=List[Dict[str, Any]],
    summary="Get user's experiment assignments",
    response_description="Returns all active experiment assignments for a user",
)
async def get_user_assignments(
    http_request: Request,
    user_id: Annotated[
        str,
        Path(min_length=1, description="ID of the user"),
        storable_text_param("user_id"),
    ],
    db: Session = Depends(deps.get_db),
    api_key_info: Dict[str, Any] = Depends(deps.get_api_key),
    active_only: bool = Query(
        True, description="Only return active experiment assignments"
    ),
) -> List[Dict[str, Any]]:
    """
    Get all experiment assignments for a user.

    This endpoint retrieves all experiment variants assigned to a specific user.
    By default, it only returns assignments for active experiments.

    **Authentication**: Requires a valid API key in the X-API-Key header.

    Returns:
        List[Dict[str, Any]]: List of assignment details for the user. An id
        with no assignments answers [].

    Raises:
        HTTPException 401: If the API key is invalid
    """
    # Assignments are production's only (#2011).
    refuse_non_production(presented_environment(http_request))
    # Closes ``db`` before it returns: the assignments are read in a worker
    # thread on the same session, closed again when the work is done.
    db.close()
    return await run_in_threadpool(
        _user_assignments_in_worker, user_id, active_only, db
    )


def _user_assignments_in_worker(
    user_id: str, active_only: bool, db: Session
) -> List[Dict[str, Any]]:
    """:func:`user_assignments_one` on *db*, in a worker thread; closes *db*."""
    try:
        return user_assignments_one(user_id, active_only, db)
    finally:
        db.close()


def user_assignments_one(
    user_id: str, active_only: bool, db: Session
) -> List[Dict[str, Any]]:
    """``GET /api/v1/tracking/assignments/{user_id}``'s answer, read on *db*,
    which is left open.

    Synchronous: it reads through *db*, so call it from a worker thread,
    never from a coroutine on the event loop.
    """
    # Create assignment service
    assignment_service = AssignmentService(db)

    # A linked id answers with its person's assignments, one per experiment
    # by the holder rule, each under the id that was sent (#449). An id never
    # linked is answered exactly as before.
    person = person_of(db, user_id)
    if person.linked:
        return assignment_service.get_person_assignments(
            person, user_id, active_only=active_only
        )

    # Get user assignments
    assignments = assignment_service.get_user_assignments(
        user_id=user_id, active_only=active_only
    )

    if not assignments:
        return []

    return assignments
