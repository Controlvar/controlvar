"""
Results and analysis endpoints (EP-016 + EP-021).

Provides endpoints for retrieving experiment results, daily time-series data,
sample size / power analysis, cache invalidation, and sequential testing analysis.
"""

import logging
import math
import numbers
import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session, joinedload

from backend.app.api.deps import (
    get_current_active_user,
    get_current_superuser,
    get_db,
    require_experiment_read,
)
from backend.app.api.off_loop_route import OffLoopRoute
from backend.app.core.analysis_status import analysis_notice, analysis_status
from backend.app.core.balanced_blocks import UNKNOWN, balance_setting
from backend.app.core.logger import unexpected_failure
from backend.app.core.stats_engine import ENGINE_VERSION
from backend.app.models.analysis_snapshot import AnalysisKind
from backend.app.models.experiment import Experiment, Metric
from backend.app.models.segment import Segment, SegmentKind
from backend.app.models.user import User
from backend.app.schemas.balanced_groups import BalancedGroupsResponse
from backend.app.schemas.bayesian import BayesianResultsResponse
from backend.app.schemas.dimensional import (
    DimensionalBreakdownResponse,
    SegmentBreakdown,
)
from backend.app.schemas.dimensional import (
    SegmentVariantResult as SchemaSegmentVariantResult,
)
from backend.app.schemas.results import (
    DailyDataPoint,
    DailyResultsResponse,
    ExperimentResultsResponse,
    SampleSizeResult,
    SRMResult,
    VariantTimeSeries,
)
from backend.app.schemas.segment_results import ResultsSegment, SegmentResultsResponse
from backend.app.schemas.sequential import SequentialTestingResponse
from backend.app.schemas.variance_reduction import (
    CupedMetricResult,
    CupedResultsResponse,
    VarianceReductionConfig,
    VarianceReductionMethod,
)
from backend.app.services import segment_results as segment_results_service
from backend.app.services.analysis_service import (
    DAILY_MEAN_BUSY,
    DAILY_MEAN_BUSY_RESPONSE,
    DAILY_MEAN_RETRY_AFTER_SECONDS,
    AnalysisService,
    DailyMeanBusy,
    days_run,
)
from backend.app.services.analysis_settings import resolve_analysis_settings
from backend.app.services.analysis_snapshot_service import record_snapshot
from backend.app.services.balanced_groups_estimate import (
    Arm,
    GroupCounts,
    overall_estimate,
)
from backend.app.services.balanced_groups_results import (
    stored_strata,
    users_outside_blocks,
)
from backend.app.services.cache import CacheService
from backend.app.services.dimensional_analysis_service import DimensionalAnalysisService
from backend.app.services.event_matching import (
    CovariateHistory,
    activated_counts,
    activated_starts,
    activation_event,
    assignment_times,
    converting_user_ids,
    covariate_history,
    metric_events,
    one_population,
    refuse_activation,
)
from backend.app.services.mean_arms import (
    PreparedMeanArms,
    control_mean_and_std_dev,
    cuped_mean_metric_result,
    prepare_cuped_mean_arms,
    prepare_mean_arms,
    prepare_segment_mean_arms,
    welch_arms,
    winsorization_dict,
    winsorization_without_arms,
)
from backend.app.services.metric_kinds import (
    PROPORTION,
    RATIO,
    MetricKindRefused,
    analysed_as_mean,
    analysis_event_name,
    analysis_kind,
)
from backend.app.services.power_calculator_service import (
    SAMPLE_SIZE_NOT_FINITE_MESSAGE,
    TREATMENT_RATE_CEILING_MESSAGE,
    PowerCalculatorService,
    SampleSizeNotFiniteError,
    compute_power,
    compute_power_means,
    sample_size_two_proportions,
)
from backend.app.services.ratio_analysis import PreparedRatioArms
from backend.app.services.ratio_arms import prepare_ratio_arms
from backend.app.services.segment_breakdown import (
    NUL_IN_DIMENSION,
    ValueSource,
    segment_rows,
)
from backend.app.services.sequential_testing_service import (
    ConfidenceSequence,
    SequentialTestingService,
    analysed_tau_squared,
)
from backend.app.services.sufficient_stats_analysis import (
    SufficientStatsNotComputed,
    SufficientStatsRefused,
    cuped_metric_result,
)

logger = logging.getLogger(__name__)

# Every route here reads an experiment's data, so each admits a caller by the
# rule of GET /api/v1/experiments/{id}, before the handler runs.
router = APIRouter(route_class=OffLoopRoute)
router.dependencies.append(Depends(require_experiment_read))


# ---------------------------------------------------------------------------
# Helper: sample-ratio mismatch (best-effort)
# ---------------------------------------------------------------------------


def _srm_block(
    experiment_id: UUID, raw: Optional[Dict[str, Any]]
) -> Optional[SRMResult]:
    """
    The response's ``srm`` block from the check ``AnalysisService`` ran.

    The check itself, and the recommendation it overrides, live in the
    service (``srm_service.sample_ratio_check``), so that the data export
    reads the same answer as this route (#880).  ``None`` when the check is
    undefined (fewer than two allocated variants, no assignments, or an
    adaptive/bandit allocation) or failed, and when the result does not
    serialise: an SRM check must never turn a results request into an error.
    """
    if raw is None:
        return None
    try:
        return SRMResult(**raw)
    except Exception as exc:
        logger.warning(
            "SRM result for experiment %s not serialisable: %s", experiment_id, exc
        )
        return None


# ---------------------------------------------------------------------------
# Helper: build a CacheService backed by Redis (best-effort)
# ---------------------------------------------------------------------------


def _cache_client_options() -> Dict[str, Any]:
    """Client options for the results cache: one connect attempt, 1 s timeouts.

    The cache is best-effort, so a Redis that is down should cost each call
    at most about a second, the connect timeout. With redis-py's defaults (ten
    retries with backoff, no socket timeouts) an uncached read, which makes
    two calls, took 7-9 s with Redis refused and about two minutes with Redis
    unreachable, measured on a laptop (#810).
    """
    from redis.backoff import NoBackoff
    from redis.retry import Retry

    return {
        "socket_connect_timeout": 1,
        "socket_timeout": 1,
        "retry": Retry(NoBackoff(), 0),
    }


def _get_cache_service() -> CacheService:
    """
    Attempt to create a synchronous Redis-backed CacheService.

    Returns a disabled CacheService (no Redis client) if Redis is not
    reachable or not configured, so callers never have to handle
    connection errors explicitly.
    """
    try:
        from backend.app.core.redis_client import create_redis_client

        r = create_redis_client(**_cache_client_options())
        # Quick ping to verify the connection is alive.
        r.ping()
        return CacheService(redis_client=r)
    except Exception:
        return CacheService(redis_client=None)


def _results_cache_key(
    experiment_id: UUID,
    confidence_level: float,
    correction_method: str,
    breakdown: Optional[str],
) -> str:
    """
    The Redis key for one ``GET /results/{experiment_id}`` answer.

    It starts with ``results:{experiment_id}:``, the prefix
    ``invalidate-cache`` clears, and then names the statistics engine version,
    so an answer cached by an engine that computed different numbers is never
    served after an upgrade: the new engine simply misses it.
    """
    return (
        f"results:{experiment_id}:{ENGINE_VERSION}:"
        f"{confidence_level}:{correction_method}:{breakdown or ''}"
    )


def _async_cache_client() -> Any:
    """The results cache's Redis as an async client, for an ``async`` handler:
    the same settings, and the same one attempt and 1 s timeouts as
    ``_cache_client_options``, so a Redis that is down costs at most about a
    second on the event loop and takes no worker thread."""
    from redis.asyncio.retry import Retry as AsyncRetry
    from redis.backoff import NoBackoff

    from backend.app.core.redis_client import create_async_redis_client

    return create_async_redis_client(
        socket_connect_timeout=1, socket_timeout=1, retry=AsyncRetry(NoBackoff(), 0)
    )


async def clear_cached_results(experiment_id: UUID) -> None:
    """Delete every answer of ``GET /results/{experiment_id}`` the results
    cache holds (the ``results:{experiment_id}:*`` keys ``invalidate-cache``
    clears): the key does not name the experiment's metrics, so a change to
    them, such as a draft's conversion window (#1934), calls this. Best-effort,
    as ``invalidate-cache`` is: what a Redis that cannot be reached at that
    moment holds stays until it expires, so the failure is logged as a
    warning, as the experiment cache's own invalidation logs one."""
    try:
        client = _async_cache_client()
        try:
            keys = [
                key
                async for key in client.scan_iter(match=f"results:{experiment_id}:*")
            ]
            if keys:
                await client.delete(*keys)
        finally:
            await client.aclose()
    except Exception as cache_error:
        logger.warning(
            "Results cache clear failed for %s: %s", experiment_id, cache_error
        )


# ---------------------------------------------------------------------------
# Helper: compute dimensional breakdown (Issue #28)
# ---------------------------------------------------------------------------


def _compute_dimensional_breakdown(
    experiment_id: UUID,
    dimension: str,
    db,
    base_alpha: float,
    value_source: Optional[ValueSource] = None,
) -> DimensionalBreakdownResponse:
    """
    The per-segment breakdown of an experiment's results by ``dimension``.

    The rows come from ``segment_breakdown.segment_rows``: every assigned
    user in exactly one segment, with the converting users of the metric the
    response lists first, so per variant the rows add up to that metric's
    headline.  DimensionalAnalysisService computes the statistics.

    For a revenue, count, duration or custom metric each row's ``mean`` is
    the mean per assigned user of the segment's users, from the values
    ``/results`` reads (``mean_arms.prepare_segment_mean_arms``), so per
    variant the rows' users times their means add up to the headline's
    total; each treatment is compared with the segment's control by Welch's
    t-test (``mean_arms.welch_arms``) and the heterogeneity test is Cochran's
    Q (``detect_mean_hte``).  A conversion metric's rows are the share of
    users, as before.  The response names the metric (``metric_id``) and how
    it was compared (``analysis``).

    ``base_alpha`` is 1 minus the confidence level the results are computed
    at, and has no default.  Each segment is tested at ``base_alpha`` divided
    by the number of segments (Bonferroni); the heterogeneity test across the
    segments (``detect_hte``, ``detect_mean_hte``) at ``base_alpha`` itself.

    ``value_source`` is passed to ``segment_rows`` when given: the
    balanced-groups route passes ``stored_strata``.  ``/results`` passes
    none, so its breakdown reads each user's value as ``segment_rows``
    describes.

    A failure to read or compute the breakdown raises: the route answers it
    as an error, never with a partial breakdown.
    """
    dim_service = DimensionalAnalysisService()
    segments: Dict[str, Dict[str, Any]] = {}

    from backend.app.models.experiment import Variant

    # Every variant of the experiment, with its real name and control flag
    # (#218).  Each segment is seeded from this list, so a variant with no
    # rows in a segment still appears with zero counts, and the control is the
    # variant the experiment says it is -- never guessed from its id.
    # Listed control first, then by name, so the order is stable.
    experiment_variants = sorted(
        (
            (str(v.id), v.name, bool(v.is_control))
            for v in db.query(Variant).filter(Variant.experiment_id == experiment_id)
        ),
        key=lambda row: (not row[2], row[1], row[0]),
    )

    # Conversions are the converting users of the metric the response lists
    # first (AnalysisService orders the metrics); with no metric row, the
    # legacy event_type = 'conversion' convention (event_matching.py).
    experiment = db.query(Experiment).filter(Experiment.id == experiment_id).first()
    # The rows are every assigned user: an experiment with an activation event
    # is refused (#2599).
    refuse_activation(experiment)
    metrics = AnalysisService._ordered_metrics(experiment) if experiment else []
    # Classified before its events are read: a kind that is neither a mean nor
    # a proportion is refused (MetricKindRefused).
    as_mean = bool(metrics) and analysed_as_mean(metrics[0])
    events = metric_events(metrics[0]) if metrics else None

    if value_source is None and not as_mean:
        rows = segment_rows(db, experiment_id, dimension, [events])
    elif value_source is None:
        rows = segment_rows(db, experiment_id, dimension, [events], members=True)
    elif not as_mean:
        rows = segment_rows(
            db, experiment_id, dimension, [events], value_source=value_source
        )
    else:
        rows = segment_rows(
            db,
            experiment_id,
            dimension,
            [events],
            value_source=value_source,
            members=True,
        )
    if as_mean:
        return _mean_breakdown(
            experiment,
            metrics[0],
            events,
            rows,
            experiment_variants,
            dimension,
            db,
            base_alpha,
        )
    for row in rows:
        # Every variant is listed, with zero counts where it has no users.
        variant_map: Dict[str, Any] = {
            vid: {
                "variant_name": name,
                "is_control": is_control,
                "total": 0,
                "conversions": 0,
            }
            for vid, name, is_control in experiment_variants
        }
        for vid, total in row.users.items():
            variant_map.setdefault(
                vid,
                {"variant_name": vid, "is_control": False, "conversions": 0},
            )["total"] = total
        for vid, conv in row.converters[events].items():
            variant_map.setdefault(
                vid, {"variant_name": vid, "is_control": False, "total": 0}
            )["conversions"] = conv
        segments[row.value] = variant_map

    # Compute statistics
    segment_results = dim_service.compute_segment_results(
        segments=segments, base_alpha=base_alpha
    )
    has_hte = dim_service.detect_hte(segment_results, alpha=base_alpha)
    adjusted_alpha = (
        dim_service.get_adjusted_alpha(base_alpha, len(segments))
        if segments
        else base_alpha
    )
    return _breakdown_response(
        dimension,
        segment_results,
        has_hte,
        adjusted_alpha,
        metric_id=_metric_id(metrics[0]) if metrics else None,
        analysis="proportion",
    )


def _metric_id(metric: Any) -> Optional[str]:
    """A metric's id as text, None for an object without one."""
    metric_id = getattr(metric, "id", None)
    return None if metric_id is None else str(metric_id)


def _mean_breakdown(
    experiment: Experiment,
    metric: Metric,
    events: Any,
    rows: List[Any],
    experiment_variants: List[Tuple[str, str, bool]],
    dimension: str,
    db: Session,
    base_alpha: float,
) -> DimensionalBreakdownResponse:
    """``_compute_dimensional_breakdown`` for a revenue, count, duration or
    custom metric: each row's arms hold its members' values
    (``prepare_segment_mean_arms``), compared by Welch's t-test at the
    Bonferroni threshold (``welch_arms``), and the heterogeneity test is
    Cochran's Q at ``base_alpha`` (``detect_mean_hte``).  When the
    experiment stores winsorization the values are capped at the
    experiment's cap, and ``winsorization`` says so."""
    dim_service = DimensionalAnalysisService()
    names = {vid: (name, is_control) for vid, name, is_control in experiment_variants}
    segments = []
    for row in rows:
        listed = [vid for vid, _, _ in experiment_variants] + [
            vid for vid in row.users if vid not in names
        ]
        counts = [
            {
                "variant_id": vid,
                "variant_name": names.get(vid, (vid, False))[0],
                "is_control": names.get(vid, (vid, False))[1],
                "sample_size": row.users.get(vid, 0),
                "conversions": row.converters[events].get(vid, 0),
            }
            for vid in listed
        ]
        segments.append((counts, row.members))
    adjusted_alpha = (
        dim_service.get_adjusted_alpha(base_alpha, len(rows)) if rows else base_alpha
    )
    prepared = prepare_segment_mean_arms(
        AnalysisService(db), experiment, metric, segments
    )
    arms = {
        row.value: welch_arms(segment, adjusted_alpha)
        for row, segment in zip(rows, prepared)
    }
    segment_results = dim_service.compute_mean_segment_results(arms, adjusted_alpha)
    has_hte = dim_service.detect_mean_hte(list(arms.values()), alpha=base_alpha)
    return _breakdown_response(
        dimension,
        segment_results,
        has_hte,
        adjusted_alpha,
        metric_id=_metric_id(metric),
        analysis="mean",
        winsorization=(
            winsorization_dict(
                prepared[0].winsorization
                if prepared
                else winsorization_without_arms(experiment)
            )
        ),
    )


def _breakdown_response(
    dimension: str,
    segment_results: List[Any],
    has_hte: bool,
    adjusted_alpha: float,
    *,
    metric_id: Optional[str],
    analysis: str,
    winsorization: Optional[Dict[str, Any]] = None,
) -> DimensionalBreakdownResponse:
    """The breakdown's response from the service's rows."""
    hte_warning = (
        (
            "The first treatment's difference from the control varies between "
            f"'{dimension}' segments by more than chance usually produces. "
            "Treat this as a lead to confirm with a follow-up experiment, "
            "not as a result."
        )
        if has_hte
        else None
    )

    # Convert service dataclasses to Pydantic schema
    schema_segments: list = []
    for seg in segment_results:
        schema_variants = [
            SchemaSegmentVariantResult(
                variant_id=v.variant_id,
                variant_name=v.variant_name,
                is_control=v.is_control,
                sample_size=v.sample_size,
                conversions=v.conversions,
                mean=v.mean,
                confidence_interval=v.confidence_interval,
                p_value=v.p_value,
                is_significant=v.is_significant,
            )
            for v in seg.variants
        ]
        schema_segments.append(
            SegmentBreakdown(
                segment_value=seg.segment_value,
                sample_size=seg.sample_size,
                variants=schema_variants,
            )
        )

    return DimensionalBreakdownResponse(
        dimension=dimension,
        metric_id=metric_id,
        analysis=analysis,
        winsorization=winsorization,
        is_exploratory=True,
        adjusted_alpha=adjusted_alpha,
        has_heterogeneous_effects=has_hte,
        hte_warning=hte_warning,
        segments=schema_segments,
    )


# ---------------------------------------------------------------------------
# Endpoint 1 — GET /{experiment_id}
# ---------------------------------------------------------------------------


@router.get("/{experiment_id}", response_model=ExperimentResultsResponse)
@one_population()
def get_experiment_results(
    experiment_id: UUID,
    confidence_level: Optional[float] = Query(
        default=None,
        ge=0.80,
        le=0.99,
        allow_inf_nan=False,
        description=(
            "Confidence level for this request. Omit it to use the "
            "experiment's stored confidence_level (0.95 unless set otherwise)."
        ),
    ),
    correction_method: Optional[str] = Query(
        default=None,
        pattern="^(none|bonferroni|benjamini_hochberg)$",
        description=(
            "Multiple-comparison correction for this request. Omit it to use "
            "the experiment's stored correction_method (benjamini_hochberg "
            "unless set otherwise). 'none' shows the uncorrected numbers."
        ),
    ),
    use_cache: bool = Query(default=True),
    breakdown: Optional[str] = Query(
        default=None,
        description=(
            "Dimension to break down results by (e.g. 'platform', 'country', "
            "'user_tier'). When supplied the response includes a 'breakdown' field "
            "with per-segment statistics and Bonferroni-corrected significance."
        ),
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> ExperimentResultsResponse:
    """
    Get comprehensive statistical results for an experiment.

    Returns per-metric, per-variant statistics including p-values,
    confidence intervals, effect sizes, and an overall recommendation.

    Results are cached in Redis (TTL = 5 min for running experiments,
    24 h for completed/paused ones).  Pass ``use_cache=false`` to force
    a fresh computation.

    Supply ``breakdown=<dimension>`` to receive an additional per-segment
    breakdown of results (Issue #28).  Supported dimensions include
    ``platform``, ``country``, and ``user_tier``, but any dimension key
    present in event metadata is accepted.  Breakdowns are always marked
    exploratory and use Bonferroni-corrected significance thresholds.

    ``confidence_level`` and ``correction_method`` default to the
    experiment's stored settings (#580); a value in the request applies to
    that request only.  The settings are resolved before the cache key is
    built, and the analysis snapshot is written only for a computation under
    the stored settings.
    """
    experiment = db.query(Experiment).filter(Experiment.id == experiment_id).first()
    if experiment is None:
        raise HTTPException(status_code=404, detail="Experiment not found")
    if breakdown and "\x00" in breakdown:
        # Refused before the cache: the database driver cannot bind it.
        raise HTTPException(status_code=400, detail=NUL_IN_DIMENSION)
    if breakdown:
        # Before the results are computed: 422 (_compute_dimensional_breakdown).
        refuse_activation(experiment)
    try:
        stored = resolve_analysis_settings(experiment)
        settings = resolve_analysis_settings(
            experiment, confidence_level, correction_method
        )
    except Exception as exc:
        raise unexpected_failure(
            exc,
            "Experiment results",
            "Could not compute the experiment's results",
            db=db,
            logger=logger,
        )

    cache_key = _results_cache_key(
        experiment_id,
        settings.confidence_level,
        settings.correction_method,
        breakdown,
    )

    # --- Cache read ---
    if use_cache:
        try:
            cache = _get_cache_service()
            cached = cache.get(cache_key)
            if cached:
                return ExperimentResultsResponse.model_validate_json(cached)
        except Exception:
            pass  # Cache miss is acceptable

    # --- Compute results ---
    try:
        service = AnalysisService(db)
        result = service.get_experiment_results(
            experiment_id,
            confidence_level=settings.confidence_level,
            correction_method=settings.correction_method,
        )
    except MetricKindRefused:
        # Answered by metric_kind_refused_handler: 422, never a 500.
        raise
    except ValueError:
        raise HTTPException(status_code=404, detail="Experiment not found")
    except Exception as exc:
        raise unexpected_failure(
            exc,
            "Experiment results",
            "Could not compute the experiment's results",
            db=db,
            logger=logger,
        )

    if result is None:
        raise HTTPException(status_code=404, detail="Experiment not found")

    # --- Map the service dict to the response schema ---
    # The service returns a dict — build ExperimentResultsResponse from it.
    # Fields that may be missing are handled with .get() and sensible defaults.
    try:
        # Normalise status to a string (may be an enum value)
        raw_status = result.get("status", "unknown")
        if hasattr(raw_status, "value"):
            raw_status = raw_status.value

        # Build summary sub-object
        summary_data = result.get("summary", {})

        # Build metrics list (may be keyed as metrics_results or metrics)
        metrics_data = result.get("metrics") or result.get("metrics_results") or []

        # --- Issue #28: Compute dimensional breakdown if requested ---
        breakdown_response: Optional[DimensionalBreakdownResponse] = None
        if breakdown:
            breakdown_response = _compute_dimensional_breakdown(
                experiment_id=experiment_id,
                dimension=breakdown,
                db=db,
                base_alpha=1.0 - result["confidence_level"],
            )

        # --- P0 statistical credibility: sample-ratio mismatch ---
        srm_response = _srm_block(experiment_id, result.get("srm"))

        # An experiment with decision criteria and sequential testing has its
        # block computed by the service, which decided from it (#2598): it is
        # used as it is, None included, and never computed again here.
        if "sequential_testing" in result:
            sequential = result["sequential_testing"]
        else:
            sequential = _embedded_sequential(experiment, db)

        response = ExperimentResultsResponse(
            experiment_id=result.get("experiment_id", str(experiment_id)),
            experiment_name=result.get("experiment_name", ""),
            status=raw_status,
            start_date=result.get("start_date"),
            end_date=result.get("end_date"),
            # What the numbers were computed under, from the computation
            # itself rather than from the request (#580).
            confidence_level=result["confidence_level"],
            correction_method=result["correction_method"],
            sample_size_adequate=result.get("sample_size_adequate", False),
            computed_at=result.get("computed_at", datetime.now(timezone.utc)),
            summary=summary_data,
            metrics=metrics_data,
            sequential_testing=sequential,
            breakdown=breakdown_response,
            bayesian_results=result.get("bayesian_results"),
            srm=srm_response,
            activation=result.get("activation"),
        )
    except MetricKindRefused:
        raise
    except Exception as exc:
        raise unexpected_failure(
            exc,
            "Experiment results",
            "Could not compute the experiment's results",
            db=db,
            logger=logger,
        )

    # --- Persist audit snapshots (best-effort; never fails the response) ---
    # Only a computation under the experiment's stored settings is recorded:
    # a request asking for other settings must not leave an audit row that
    # reads as the experiment's own results.
    if settings == stored:
        _record_results_snapshots(db, response)

    # --- Cache write ---
    try:
        cache = _get_cache_service()
        running_statuses = {"running", "active", "RUNNING", "ACTIVE"}
        ttl = 300 if raw_status in running_statuses else 86400
        cache.set(cache_key, response.model_dump_json(), expire=ttl)
    except Exception:
        pass  # Cache write failure is non-fatal

    return response


def _record_results_snapshots(db: Session, response: ExperimentResultsResponse) -> None:
    """
    Write the ``analysis_snapshots`` rows for one fresh results computation.

    One ``frequentist`` row carries the whole response; when the experiment
    has Bayesian analysis enabled a ``bayesian`` row records the seed and
    sample count that produced the posteriors, and when it has sequential
    testing enabled a ``sequential`` row records the embedded sequential
    block.  Cache hits do not reach this function, so a row means the numbers
    were actually recomputed.
    """
    try:
        payload = response.model_dump(mode="json")
    except Exception as exc:
        logger.warning(
            "Could not serialise results for snapshot: %s", type(exc).__name__
        )
        return

    record_snapshot(
        db,
        response.experiment_id,
        AnalysisKind.FREQUENTIST,
        payload,
        as_of=response.computed_at,
    )

    bayesian = response.bayesian_results
    if bayesian is not None and bayesian.is_enabled:
        record_snapshot(
            db,
            response.experiment_id,
            AnalysisKind.BAYESIAN,
            payload.get("bayesian_results") or {},
            engine_version=bayesian.engine_version,
            seed=bayesian.seed,
            n_samples=bayesian.n_samples,
            as_of=response.computed_at,
        )

    # The dashboard reads the embedded block instead of calling /sequential
    # when it is present, so the sequential row is written here too (#922).
    # It is the same (experiment, kind, UTC day) row /sequential writes.
    if response.sequential_testing is not None:
        record_snapshot(
            db,
            response.experiment_id,
            AnalysisKind.SEQUENTIAL,
            payload.get("sequential_testing") or {},
            as_of=response.computed_at,
        )


# ---------------------------------------------------------------------------
# Endpoint 2 — GET /{experiment_id}/daily
# ---------------------------------------------------------------------------


def daily_mean_busy() -> HTTPException:
    """The 503 the daily routes answer while another process-local daily
    series of a mean metric is being computed."""
    return HTTPException(
        status_code=503,
        detail=DAILY_MEAN_BUSY,
        headers={"Retry-After": str(DAILY_MEAN_RETRY_AFTER_SECONDS)},
    )


@router.get(
    "/{experiment_id}/daily",
    response_model=DailyResultsResponse,
    responses={503: {"description": DAILY_MEAN_BUSY_RESPONSE}},
)
@one_population()
def get_experiment_daily_results(
    experiment_id: UUID,
    metric_id: Optional[UUID] = Query(default=None),
    start_date: Optional[str] = Query(default=None, description="YYYY-MM-DD"),
    end_date: Optional[str] = Query(default=None, description="YYYY-MM-DD"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> DailyResultsResponse:
    """
    Get daily time-series results for an experiment.

    Returns both a raw daily view and a running cumulative view per variant,
    suitable for rendering trend charts.  Optionally filter to a single metric
    and/or a date range.  The series is for ``metric_id``, or without it the
    primary metric (the first ``GET /results`` lists); ``analysis`` in the
    response says how it is read.  For a revenue, count,
    duration or custom metric (``analysis`` ``"mean"``) each point's ``mean``
    is read from the values per user (see ``DailyDataPoint.mean``), and the
    date range only chooses the days shown: ``cumulative`` still counts from
    the experiment's start.  Such a series is computed by one request at a
    time per API process; another answers 503 with ``Retry-After``.
    """
    try:
        service = AnalysisService(db)
        daily_data: List[Dict] = service.get_daily_results(
            experiment_id,
            metric_id=metric_id,
            first_metric_only=True,
        )
    except DailyMeanBusy:
        # Raised outside the failure mapping below: a busy slot is a 503 with
        # Retry-After, never a 500, and logs no traceback.
        raise daily_mean_busy()
    except MetricKindRefused:
        raise
    except ValueError:
        raise HTTPException(status_code=404, detail="Experiment not found")
    except Exception as exc:
        raise unexpected_failure(
            exc,
            "Daily results",
            "Could not compute the daily results",
            db=db,
            logger=logger,
        )

    # daily_data is a list of:
    # {
    #   "date": "YYYY-MM-DD",
    #   "metrics": [
    #     {
    #       "metric_id": "...",
    #       "metric_name": "...",
    #       "variants": [
    #         {
    #           "variant_id": "...",
    #           "variant_name": "...",
    #           "is_control": bool,
    #           "assignments": int,
    #           "conversions": int,
    #           "conversion_rate": float,
    #         },
    #         ...
    #       ],
    #     },
    #     ...
    #   ],
    # }
    #
    # We need to invert this into per-variant VariantTimeSeries objects,
    # each containing a list of daily data points plus cumulative totals.

    # The metric answered for: the first the service lists (it lists only
    # that one). A mean's series names it in metric_id; a conversion's keeps
    # the request's, as before.
    answered = next(
        (day["metrics"][0] for day in daily_data if day.get("metrics")), None
    )
    if answered is not None and answered.get("analysis") == "mean":
        return DailyResultsResponse(
            experiment_id=experiment_id,
            metric_id=UUID(answered["metric_id"]),
            analysis="mean",
            winsorization=answered.get("winsorization"),
            series=_mean_daily_series(daily_data, start_date, end_date),
        )

    # Collect per-variant daily points.  Key = variant_id (str).
    variant_daily: Dict[str, List[Dict]] = {}  # variant_id -> list of daily dicts
    variant_meta: Dict[str, Dict] = {}  # variant_id -> {name, is_control}

    for day_entry in daily_data:
        date_str = day_entry.get("date", "")

        # Apply optional date range filter
        if start_date and date_str < start_date:
            continue
        if end_date and date_str > end_date:
            continue

        # The service lists the metrics as GET /results does (the primary
        # first, then by name), or only metric_id's when one is given, so the
        # first is the metric this route answers for.
        metrics_list = day_entry.get("metrics", [])
        if not metrics_list:
            continue
        chosen_metric = metrics_list[0]

        for v in chosen_metric.get("variants", []):
            vid = str(v["variant_id"])
            if vid not in variant_daily:
                variant_daily[vid] = []
                variant_meta[vid] = {
                    "variant_name": v.get("variant_name", ""),
                    "is_control": v.get("is_control", False),
                }
            variant_daily[vid].append(
                {
                    "date": date_str,
                    "sample_size": v.get("assignments", 0),
                    "conversions": v.get("conversions"),
                    "mean": (v.get("conversion_rate") or 0.0) / 100.0,
                }
            )

    # Build VariantTimeSeries for each variant
    series: List[VariantTimeSeries] = []
    for vid, daily_points in variant_daily.items():
        # Sort by date ascending
        daily_points.sort(key=lambda p: p["date"])

        daily_dp = [
            DailyDataPoint(
                date=p["date"],
                sample_size=p["sample_size"],
                conversions=p.get("conversions"),
                mean=p["mean"],
            )
            for p in daily_points
        ]

        # Compute cumulative series
        cumulative_sample = 0
        cumulative_conversions = 0
        cumulative_dp: List[DailyDataPoint] = []
        for p in daily_points:
            cumulative_sample += p["sample_size"]
            cumulative_conversions += p.get("conversions") or 0
            rate = (
                cumulative_conversions / cumulative_sample
                if cumulative_sample > 0
                else 0.0
            )
            cumulative_dp.append(
                DailyDataPoint(
                    date=p["date"],
                    sample_size=cumulative_sample,
                    conversions=cumulative_conversions,
                    mean=rate,
                )
            )

        meta = variant_meta[vid]
        series.append(
            VariantTimeSeries(
                variant_id=UUID(vid),
                variant_name=meta["variant_name"],
                is_control=meta["is_control"],
                values=daily_dp,
                cumulative=cumulative_dp,
            )
        )

    return DailyResultsResponse(
        experiment_id=experiment_id,
        metric_id=metric_id,
        winsorization=(
            None if daily_data else _no_day_winsorization(db, experiment_id, metric_id)
        ),
        series=series,
    )


def _no_day_winsorization(
    db: Session, experiment_id: Any, metric_id: Optional[Any]
) -> Optional[Dict[str, Any]]:
    """``winsorization`` of a daily series with no day (an experiment never
    started): what winsorization says for a view that reads no variant, when
    the metric answered for is a mean of an experiment that stores the
    method, so the field is the object here too; None otherwise."""
    experiment = db.query(Experiment).filter(Experiment.id == experiment_id).first()
    if experiment is None:
        return None
    metric = next(
        (
            m
            for m in AnalysisService._ordered_metrics(experiment)
            if not metric_id or str(m.id) == str(metric_id)
        ),
        None,
    )
    if metric is None or not analysed_as_mean(metric):
        return None
    return winsorization_dict(winsorization_without_arms(experiment))


def _mean_daily_series(
    daily_data: List[Dict], start_date: Optional[str], end_date: Optional[str]
) -> List[VariantTimeSeries]:
    """A mean metric's ``VariantTimeSeries`` from ``get_daily_results``'
    entries: ``values`` are each day's ``mean`` with its assignments and
    conversions, ``cumulative`` its ``cumulative_mean`` with the users assigned
    and converted so far.  The running counts start at the first day whatever
    the date range, which only chooses the days shown."""
    values: Dict[str, List[DailyDataPoint]] = {}
    cumulative: Dict[str, List[DailyDataPoint]] = {}
    meta: Dict[str, Dict] = {}
    so_far: Dict[str, Tuple[int, int]] = {}
    for day_entry in sorted(daily_data, key=lambda d: d.get("date", "")):
        date_str = day_entry.get("date", "")
        metrics_list = day_entry.get("metrics", [])
        if not metrics_list:
            continue
        for v in metrics_list[0].get("variants", []):
            vid = str(v["variant_id"])
            assigned, converted = so_far.get(vid, (0, 0))
            assigned += v.get("assignments", 0)
            converted += v.get("conversions") or 0
            so_far[vid] = (assigned, converted)
            if (start_date and date_str < start_date) or (
                end_date and date_str > end_date
            ):
                continue
            if vid not in meta:
                meta[vid] = v
                values[vid] = []
                cumulative[vid] = []
            values[vid].append(
                DailyDataPoint(
                    date=date_str,
                    sample_size=v.get("assignments", 0),
                    conversions=v.get("conversions"),
                    mean=v["mean"],
                )
            )
            cumulative[vid].append(
                DailyDataPoint(
                    date=date_str,
                    sample_size=assigned,
                    conversions=converted,
                    mean=v["cumulative_mean"],
                )
            )
    return [
        VariantTimeSeries(
            variant_id=UUID(vid),
            variant_name=meta[vid].get("variant_name", ""),
            is_control=meta[vid].get("is_control", False),
            values=values[vid],
            cumulative=cumulative[vid],
        )
        for vid in meta
    ]


# ---------------------------------------------------------------------------
# Endpoint 3 — GET /{experiment_id}/sample-size
# ---------------------------------------------------------------------------


#: The relative MDE planned for when neither the request nor the experiment
#: names one.
DEFAULT_SAMPLE_SIZE_MDE = 0.05

# The 422s of the sample-size plan's baseline parameters. Fixed text: none
# repeats a submitted value or names an id.
MEAN_BASELINE_PAIR_MESSAGE = (
    "Send baseline_mean and baseline_std_dev together, or neither."
)
MEAN_BASELINE_NEEDS_MEAN_METRIC_MESSAGE = (
    "baseline_mean and baseline_std_dev plan a revenue, count, duration or "
    "custom primary metric, and this experiment's primary metric is not one. "
    "To plan a conversion rate, send baseline_conversion_rate."
)
CONVERSION_BASELINE_ON_A_MEAN_MESSAGE = (
    "baseline_conversion_rate plans a conversion primary metric, and this "
    "experiment's primary metric is a revenue, count, duration or custom "
    "metric. Send baseline_mean and baseline_std_dev instead."
)
MEAN_BASELINE_ZERO_MESSAGE = (
    "baseline_mean cannot be 0: the minimum detectable effect is relative to it."
)
MEAN_SAMPLE_SIZE_NOT_FINITE_MESSAGE = (
    "This baseline mean and standard deviation with this effect do not give a "
    "finite sample size. Raise the effect, or check the baseline."
)


def _planned_effect(metric: Optional[Metric]) -> Optional[float]:
    """The relative MDE saved with the metric planned on, when usable.

    Only the primary metric's ``expected_effect`` is a plan, and only a finite
    value strictly between 0 and 1 (the range the ``mde`` parameter accepts).
    Anything else -- no metric, a secondary metric, null, 0, 1 or more, a
    negative number, NaN or infinity -- is not used, and the plan falls back
    to the default.
    """
    if metric is None or not getattr(metric, "is_primary", False):
        return None
    value = getattr(metric, "expected_effect", None)
    if value is None:
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or not 0.0 < value < 1.0:
        return None
    return value


def _guide_only_reasons(experiment: Experiment) -> List[str]:
    """Why a fixed sample size only guides this experiment (see the schema)."""
    reasons: List[str] = []
    optimization = getattr(experiment, "optimization_type", None)
    optimization = getattr(optimization, "value", optimization)
    if optimization and str(optimization).lower() != "fixed":
        reasons.append("adaptive_allocation")
    else:
        allocations = {
            v.traffic_allocation
            for v in experiment.variants or []
            if v.traffic_allocation is not None
        }
        if len(allocations) > 1:
            reasons.append("unequal_allocation")
    if getattr(experiment, "sequential_testing_enabled", False):
        reasons.append("sequential_testing")
    if getattr(experiment, "bayesian_enabled", False):
        reasons.append("bayesian")
    return reasons


@router.get("/{experiment_id}/sample-size", response_model=SampleSizeResult)
@one_population()
def get_sample_size_status(
    experiment_id: UUID,
    baseline_conversion_rate: Optional[float] = Query(
        default=None,
        gt=0.0,
        lt=1.0,
        allow_inf_nan=False,
        description=(
            "Baseline conversion rate to plan from. Omit it to use the rate "
            "observed in the control variant on the primary metric so far. "
            "On a revenue, count, duration or custom primary metric it answers "
            "422."
        ),
    ),
    baseline_mean: Optional[float] = Query(
        default=None,
        allow_inf_nan=False,
        description=(
            "For a revenue, count, duration or custom primary metric: the "
            "mean per assigned user to plan from, in the metric's own units, "
            "users with none counted as 0. Any finite number but 0. Send it "
            "with baseline_std_dev, or neither to use the control's so far."
        ),
    ),
    baseline_std_dev: Optional[float] = Query(
        default=None,
        gt=0.0,
        allow_inf_nan=False,
        description=(
            "For a revenue, count, duration or custom primary metric: the "
            "standard deviation of the value per assigned user to plan from, "
            "in the metric's own units. Above 0. Send it with baseline_mean."
        ),
    ),
    mde: Optional[float] = Query(
        default=None,
        gt=0.0,
        lt=1.0,
        allow_inf_nan=False,
        description=(
            "Minimum detectable effect, relative to the baseline: 0.05 means "
            "12% -> 12.6%. Omit it to use the effect saved with the experiment "
            "(the primary metric's expected_effect, when it is above 0 and "
            "below 1), or 0.05 when none was saved. mde_source says which."
        ),
    ),
    confidence_level: Optional[float] = Query(
        default=None,
        ge=0.80,
        le=0.99,
        allow_inf_nan=False,
        description=(
            "Confidence level of the two-sided test. Omit it to use the "
            "experiment's stored confidence_level."
        ),
    ),
    power_target: float = Query(
        default=0.80,
        ge=0.50,
        le=0.99,
        allow_inf_nan=False,
        description="Target power. Default 0.80.",
    ),
    correction_method: Optional[str] = Query(
        default=None,
        pattern="^(none|bonferroni|benjamini_hochberg)$",
        description=(
            "Correction for comparing several variants with the control. "
            "'bonferroni' and 'benjamini_hochberg' plan each comparison at "
            "alpha / (variants - 1). Omit it to use the experiment's stored "
            "correction_method, as the results do."
        ),
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> SampleSizeResult:
    """
    The planned sample size for an experiment, and how far it has got.

    Plans a two-sided test on the primary metric: the users each variant
    needs to detect a relative lift of ``mde`` over the baseline at
    ``confidence_level`` with ``power_target`` power.  The MDE is ``mde``
    when sent, otherwise the primary metric's saved ``expected_effect`` when
    it is above 0 and below 1, otherwise 0.05 (``mde_source`` says which).

    For a conversion metric (``analysed_as`` ``conversion``) the test is a
    two-proportion test, and the baseline is ``baseline_conversion_rate``
    when sent, otherwise the control variant's conversion rate so far --
    counted the way the results count it, but not read from the results
    cache, so for up to its five minutes it can be newer than the rate the
    results show.  A sent baseline that the MDE raises to 100% or more
    answers 422, and so does one too close to its treatment rate for the size
    to be a finite number; an observed rate in that position gives
    ``effect_too_small``.

    For a revenue, count, duration or custom metric (``analysed_as``
    ``mean``) the test is a two-sample z-test on the mean per assigned user,
    for a difference of ``mde`` times the baseline mean's size.  The baseline
    is ``baseline_mean`` and ``baseline_std_dev`` when sent, otherwise the
    control's mean and standard deviation per assigned user so far, users
    with no value counted as 0, read as ``/results`` reads them.  A control
    mean of 0 gives ``control_mean_zero``, a control whose values do not vary,
    or only one control user so far, ``control_std_dev_zero``.

    Sending one of ``baseline_mean`` and ``baseline_std_dev`` without the
    other, either of them for a metric that is not a mean,
    ``baseline_conversion_rate`` for one that is, or a ``baseline_mean`` of
    0, answers 422 with a fixed sentence; so does a value that is not a
    finite number.

    Progress is the smallest variant's assignments.  Nothing is saved.
    With no data to plan from the answer is 200 with
    ``required_sample_size_per_variant: null`` and ``unavailable_reason``.
    """
    experiment = (
        db.query(Experiment)
        .options(
            joinedload(Experiment.variants),
            joinedload(Experiment.metric_definitions),
        )
        .filter(Experiment.id == experiment_id)
        .first()
    )
    if experiment is None:
        raise HTTPException(status_code=404, detail="Experiment not found")

    try:
        metrics = AnalysisService._ordered_metrics(experiment)
        metric = metrics[0] if metrics else None
        # A revenue, count, duration or custom metric is planned as a mean, as
        # the results analyse it; a kind that is neither a mean nor a
        # proportion is refused (MetricKindRefused).
        is_mean = metric is not None and analysed_as_mean(metric)

        if (baseline_mean is None) != (baseline_std_dev is None):
            raise HTTPException(status_code=422, detail=MEAN_BASELINE_PAIR_MESSAGE)
        if baseline_mean is not None and not is_mean:
            raise HTTPException(
                status_code=422, detail=MEAN_BASELINE_NEEDS_MEAN_METRIC_MESSAGE
            )
        if baseline_conversion_rate is not None and is_mean:
            raise HTTPException(
                status_code=422, detail=CONVERSION_BASELINE_ON_A_MEAN_MESSAGE
            )
        if baseline_mean == 0:
            raise HTTPException(status_code=422, detail=MEAN_BASELINE_ZERO_MESSAGE)

        # The MDE: the request's, else the one saved with the experiment on the
        # metric planned on, else the default.
        mde_source: str
        if mde is not None:
            mde_source = "request"
        else:
            mde = _planned_effect(metric)
            if mde is not None:
                mde_source = "experiment"
            else:
                mde = DEFAULT_SAMPLE_SIZE_MDE
                mde_source = "default"

        if (
            baseline_conversion_rate is not None
            and baseline_conversion_rate * (1.0 + mde) >= 1.0
        ):
            raise HTTPException(status_code=422, detail=TREATMENT_RATE_CEILING_MESSAGE)

        confidence_level, correction_method = resolve_analysis_settings(
            experiment, confidence_level, correction_method
        )

        from sqlalchemy import func as sqla_func

        from backend.app.models.assignment import Assignment
        from backend.app.services.event_matching import count_converting_users

        variants = list(experiment.variants or [])
        comparisons = max(1, len(variants) - 1)
        alpha = 1.0 - confidence_level
        if correction_method != "none":
            alpha = alpha / comparisons

        # Assignments per variant, counted as the results count them: with an
        # activation event, the activated users (#2599).
        activation = activation_event(experiment)
        if activation is not None:
            activated = activated_counts(db, experiment.id, activation)
            per_variant = {str(v.id): activated.get(str(v.id), 0) for v in variants}
        else:
            counts = dict(
                db.query(Assignment.variant_id, sqla_func.count(Assignment.id))
                .filter(Assignment.experiment_id == experiment.id)
                .group_by(Assignment.variant_id)
                .all()
            )
            per_variant = {str(v.id): int(counts.get(v.id, 0) or 0) for v in variants}
        current = min(per_variant.values()) if per_variant else 0

        control = next((v for v in variants if v.is_control), None)

        baseline: Optional[float] = None
        baseline_source: Optional[str] = None
        baseline_users: Optional[int] = None
        reason: Optional[str] = None
        # A mean's baseline: its mean and standard deviation per user.
        mean_baseline: Optional[Tuple[float, float]] = None
        # What winsorization did to the values read (None for a sent baseline).
        winsorization: Optional[Dict[str, Any]] = None

        if is_mean:
            if baseline_mean is not None:
                mean_baseline = (baseline_mean, baseline_std_dev)
                baseline_source = "request"
            elif control is None or per_variant.get(str(control.id), 0) == 0:
                reason = "no_control_data"
                winsorization = winsorization_dict(
                    winsorization_without_arms(experiment)
                )
            else:
                # Every variant is read, as /results reads them, so that a
                # stored winsorization caps at the cap /results uses; the
                # plan reads the control's arm only.
                rows = [
                    {
                        "variant_id": variant.id,
                        "variant_name": variant.name,
                        "is_control": bool(variant.is_control),
                        "sample_size": per_variant[str(variant.id)],
                        "conversions": count_converting_users(
                            db, experiment.id, variant.id, metric_events(metric)
                        ),
                    }
                    for variant in variants
                ]
                prepared = prepare_mean_arms(
                    AnalysisService(db), experiment, metric, rows
                )
                winsorization = winsorization_dict(prepared.winsorization)
                baseline_users, control_mean, control_std_dev = (
                    control_mean_and_std_dev(prepared)
                )
                if control_mean == 0:
                    reason = "control_mean_zero"
                elif control_std_dev == 0:
                    reason = "control_std_dev_zero"
                else:
                    mean_baseline = (control_mean, control_std_dev)
                    baseline_source = "observed"
        elif baseline_conversion_rate is not None:
            baseline = baseline_conversion_rate
            baseline_source = "request"
        elif metric is None:
            reason = "no_metric"
        elif control is None or per_variant.get(str(control.id), 0) == 0:
            reason = "no_control_data"
        else:
            baseline_users = per_variant[str(control.id)]
            converted = count_converting_users(
                db, experiment.id, control.id, metric_events(metric)
            )
            if converted == 0:
                reason = "no_control_conversions"
            elif converted >= baseline_users:
                reason = "rate_at_boundary"
            else:
                baseline = converted / baseline_users
                baseline_source = "observed"
                if baseline * (1.0 + mde) >= 1.0:
                    reason = "effect_out_of_range"

        required: Optional[int] = None
        achieved_power: Optional[float] = None
        if mean_baseline is not None and reason is None:
            planned_mean, planned_std_dev = mean_baseline
            difference = mde * abs(planned_mean)
            try:
                # Only the difference of the two means is read, so 0 and
                # ``difference`` plan exactly that difference.
                required = PowerCalculatorService._sample_size_means(
                    0.0, difference, planned_std_dev, alpha, power_target, True
                )
            except (ValueError, ArithmeticError):
                # The difference, or its square, underflows to 0, or the size
                # is not a finite number above 0. A sent baseline is the
                # caller's input (422); an observed one is not, so it is a
                # reason (200).
                if baseline_source == "request":
                    raise HTTPException(
                        status_code=422, detail=MEAN_SAMPLE_SIZE_NOT_FINITE_MESSAGE
                    )
                reason = "effect_too_small"
            else:
                achieved_power = compute_power_means(
                    current, difference, planned_std_dev, alpha, two_tailed=True
                )
        if baseline is not None and reason is None:
            treatment = baseline * (1.0 + mde)
            try:
                required = sample_size_two_proportions(
                    baseline, treatment, alpha, power_target, two_tailed=True
                )
            except SampleSizeNotFiniteError:
                # The treatment rate is too close to the baseline for the size
                # to be a finite number. A sent baseline is the caller's input
                # (422); an observed one is not, so it is a reason (200).
                if baseline_source == "request":
                    raise HTTPException(
                        status_code=422, detail=SAMPLE_SIZE_NOT_FINITE_MESSAGE
                    )
                reason = "effect_too_small"
            else:
                achieved_power = compute_power(
                    current, baseline, treatment, alpha, two_tailed=True
                )

        metric_type = getattr(metric, "metric_type", None) if metric else None
        metric_type = getattr(metric_type, "value", metric_type)

        return SampleSizeResult(
            required_sample_size_per_variant=required,
            current_sample_size_per_variant=current,
            is_adequate=required is not None and current >= required,
            achieved_power=achieved_power,
            days_to_significance=None,
            projected_completion_date=None,
            baseline_rate=baseline,
            mde=mde,
            mde_source=mde_source,
            confidence_level=confidence_level,
            power_target=power_target,
            baseline_source=baseline_source,
            baseline_users=baseline_users,
            metric_id=metric.id if metric else None,
            metric_name=metric.name if metric else None,
            metric_type=str(metric_type).lower() if metric_type else None,
            analysed_as="mean" if is_mean else "conversion",
            baseline_mean=mean_baseline[0] if mean_baseline else None,
            baseline_std_dev=mean_baseline[1] if mean_baseline else None,
            winsorization=winsorization,
            alpha=alpha,
            comparisons=comparisons,
            correction_method=correction_method,
            mde_absolute=(
                mde * abs(mean_baseline[0])
                if mean_baseline
                else baseline * mde
                if baseline is not None
                else None
            ),
            unavailable_reason=reason,
            guide_only_reasons=_guide_only_reasons(experiment),
        )
    except (HTTPException, MetricKindRefused):
        raise
    except Exception as exc:
        raise unexpected_failure(
            exc,
            "Sample size",
            "Could not compute the sample size",
            db=db,
            logger=logger,
        )


# ---------------------------------------------------------------------------
# Endpoint 4 — POST /{experiment_id}/invalidate-cache
# ---------------------------------------------------------------------------


@router.post("/{experiment_id}/invalidate-cache")
def invalidate_results_cache(
    experiment_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_superuser),
) -> Dict:
    """
    Invalidate all cached results for an experiment (superuser only).

    Deletes every Redis key that matches ``results:{experiment_id}:*``.
    Cache invalidation is best-effort: a failure here does not raise an error.
    """
    try:
        from backend.app.core.redis_client import create_redis_client

        r = create_redis_client(**_cache_client_options())
        cache = CacheService(redis_client=r)
        cache.clear(pattern=f"results:{experiment_id}:*")
    except Exception:
        pass  # Cache invalidation is best-effort

    return {"status": "ok", "experiment_id": str(experiment_id)}


# ---------------------------------------------------------------------------
# EP-021: Sequential Testing Helpers
# ---------------------------------------------------------------------------


def _get_experiment_for_sequential(
    experiment_id: UUID, db: Session
) -> Optional[Experiment]:
    """Fetch experiment for sequential analysis. Returns None if not found."""
    return (
        db.query(Experiment)
        .options(
            joinedload(Experiment.variants),
            joinedload(Experiment.metric_definitions),
        )
        .filter(Experiment.id == experiment_id)
        .first()
    )


def _sequential_variants(experiment: Any) -> Tuple[Any, Any]:
    """The control and the treatment the sequential analysis compares.

    The treatment is the one created first: ``Experiment.variants`` is ordered
    by ``created_at`` then ``id`` (#929), so an experiment with three or more
    arms compares the control against the same arm on every call.  Either is
    None when the experiment has no such variant.
    """
    control_variant = next((v for v in experiment.variants if v.is_control), None)
    treatment_variant = next((v for v in experiment.variants if not v.is_control), None)
    return control_variant, treatment_variant


def _sequential_metric(experiment: Any) -> Any:
    """The metric the sequential analysis reads: the one GET /results lists
    first (``AnalysisService.lead_metric``: the primary, else the first by
    name, #2383), else None."""
    return AnalysisService.lead_metric(experiment)


def _get_sequential_data(
    experiment: Experiment, db: Session
) -> Tuple[int, int, int, int]:
    """
    Extract control/treatment conversion data for sequential analysis.

    The control and the treatment are ``_sequential_variants``'s, the metric
    ``_sequential_metric``'s.

    Returns (control_successes, control_total, treatment_successes, treatment_total).
    """
    from sqlalchemy import func

    from backend.app.models.assignment import Assignment

    control_variant, treatment_variant = _sequential_variants(experiment)

    if not control_variant or not treatment_variant:
        return (0, 0, 0, 0)

    primary_metric = _sequential_metric(experiment)
    activation = activation_event(experiment)

    def _count_assignments(variant_id):
        if activation is not None:
            # The users /results counts: those who activated (#2599).
            return activated_counts(db, experiment.id, activation).get(
                str(variant_id), 0
            )
        return (
            db.query(func.count(Assignment.id))
            .filter(
                Assignment.experiment_id == experiment.id,
                Assignment.variant_id == variant_id,
            )
            .scalar()
            or 0
        )

    def _count_conversions(variant_id):
        """Converting users, as /results counts them (event_matching.py)."""
        if not primary_metric:
            return 0
        from backend.app.services.event_matching import count_converting_users

        return count_converting_users(
            db, experiment.id, variant_id, metric_events(primary_metric)
        )

    control_total = _count_assignments(control_variant.id)
    control_successes = _count_conversions(control_variant.id)
    treatment_total = _count_assignments(treatment_variant.id)
    treatment_successes = _count_conversions(treatment_variant.id)

    return (control_successes, control_total, treatment_successes, treatment_total)


def _sequential_mean_arms(
    experiment: Any,
    db: Session,
    metric: Any,
    counts: Tuple[int, int, int, int],
) -> Optional[PreparedMeanArms]:
    """The control's and the treatment's values of a mean metric, read by
    ``prepare_mean_arms`` as ``/results`` reads them, for the users
    ``_get_sequential_data`` counted (*counts*).  None when the experiment
    has no control or no treatment: there is nothing to compare."""
    control_variant, treatment_variant = _sequential_variants(experiment)
    if not control_variant or not treatment_variant:
        return None
    control_s, control_t, treatment_s, treatment_t = counts
    rows = [
        {
            "variant_id": variant.id,
            "variant_name": variant.name,
            "is_control": is_control,
            "sample_size": total,
            "conversions": successes,
        }
        for variant, is_control, total, successes in (
            (control_variant, True, control_t, control_s),
            (treatment_variant, False, treatment_t, treatment_s),
        )
    ]
    return prepare_mean_arms(AnalysisService(db), experiment, metric, rows)


def _sequential_ratio_arms(
    experiment: Any, db: Session, metric: Any
) -> Optional[PreparedRatioArms]:
    """The control's and the treatment's totals of a ratio metric (#2599),
    read by ``prepare_ratio_arms`` as ``/results`` reads them, for every
    user it counts in each. None when the experiment has no control or no
    treatment: there is nothing to compare."""
    control_variant, treatment_variant = _sequential_variants(experiment)
    if not control_variant or not treatment_variant:
        return None
    service = AnalysisService(db)
    rows = [
        {
            "variant_id": variant.id,
            "variant_name": variant.name,
            "is_control": is_control,
            "sample_size": service._population_count(experiment, variant.id),
        }
        for variant, is_control in (
            (control_variant, True),
            (treatment_variant, False),
        )
    ]
    return prepare_ratio_arms(db, experiment, metric, rows)


#: The significance levels the sequential analysis accepts: (0, MAX].
SEQUENTIAL_ALPHA_DEFAULT = 0.05
SEQUENTIAL_ALPHA_MAX = 0.2

ALWAYS_VALID_ALIAS_NOTICE = (
    "The configured method 'always_valid' is an alias of 'msprt'; this is the "
    "mSPRT analysis."
)


def _stored_sequential_alpha(config: Dict[str, Any]) -> Tuple[float, Optional[str]]:
    """The significance level stored in *config*, with a notice if it is unusable.

    The experiments API validates ``alpha`` on the way in, so a stored value
    outside (0, 0.2] can only have been written some other way.  It is not
    used silently: the default is used and the notice says so.
    """
    stored = config.get("alpha")
    if stored is None:
        return SEQUENTIAL_ALPHA_DEFAULT, None
    if (
        isinstance(stored, (int, float))
        and not isinstance(stored, bool)
        and 0.0 < stored <= SEQUENTIAL_ALPHA_MAX
    ):
        return float(stored), None
    return SEQUENTIAL_ALPHA_DEFAULT, (
        f"The stored alpha {stored!r} is outside (0, {SEQUENTIAL_ALPHA_MAX}]; "
        f"{SEQUENTIAL_ALPHA_DEFAULT} was used."
    )


def _compute_sequential_response(
    experiment: Experiment, db: Session, alpha: Optional[float]
) -> SequentialTestingResponse:
    """
    The sequential analysis of *experiment*, as ``/sequential`` serves it:
    ``_sequential_analysis``'s response.
    """
    return _sequential_analysis(experiment, db, alpha)[0]


@one_population()
def _sequential_analysis(
    experiment: Experiment, db: Session, alpha: Optional[float]
) -> Tuple[SequentialTestingResponse, Optional[ConfidenceSequence]]:
    """
    The sequential analysis of *experiment*, as ``/sequential`` serves it, and
    the analysis's confidence sequence: the internal dataclass, which carries
    the observed difference (``point``) that the response does not. The
    decision for an experiment with criteria reads it (#2598).

    *alpha* is the per-request significance level; ``None`` uses the stored
    ``sequential_testing_config.alpha``, else 0.05.  It neither checks that
    sequential testing is enabled nor records a snapshot: the callers do.
    Shared by ``GET /{experiment_id}/sequential`` and the block embedded in
    ``GET /{experiment_id}`` (#922), so the two cannot disagree.

    A conversion metric is compared as the share of users who converted
    (``analysis`` ``"proportion"``); a revenue, count, duration or custom
    metric as its mean per assigned user (``"mean"``), on the values
    ``/results`` reads for it (``_sequential_mean_arms``), capped at the cap
    of the control's and the treatment's values when the experiment stores
    winsorization (``winsorization``). A ratio metric (#2599) is compared as
    its ratio of totals (``"ratio"``), on the totals ``/results`` reads for
    it (``_sequential_ratio_arms``), with its own always-valid test
    (``sequential_testing_service._ratio_msprt``: the variance pooled over
    both arms); it is not winsorized.
    """
    # Extract config
    config: Dict[str, Any] = dict(experiment.sequential_testing_config or {})
    tau_squared = config.get("tau_squared", 0.001)
    notices: List[str] = []
    effective_alpha: float
    if alpha is None:
        effective_alpha, alpha_notice = _stored_sequential_alpha(config)
        if alpha_notice:
            notices.append(alpha_notice)
    else:
        effective_alpha = alpha
    # The sequential_testing_method column is not written by the experiments
    # API today (only the config's "method" is); the column is read in case it
    # was set some other way.
    if "always_valid" in (
        config.get("method"),
        getattr(experiment, "sequential_testing_method", None),
    ):
        notices.append(ALWAYS_VALID_ALIAS_NOTICE)

    # The metric is classified before its events are read: a ratio is read
    # with its own always-valid test (#2599), and any other kind that is
    # neither a mean nor a proportion is refused (MetricKindRefused).
    metric = _sequential_metric(experiment)
    ratio = metric is not None and analysis_kind(metric) == RATIO
    as_mean = not ratio and metric is not None and analysed_as_mean(metric)
    prepared_ratio: Optional[PreparedRatioArms] = None
    if ratio:
        prepared_ratio = _sequential_ratio_arms(experiment, db, metric)
    else:
        # Get conversion data
        control_s, control_t, treatment_s, treatment_t = _get_sequential_data(
            experiment, db
        )
    # The analysis applies at most its limit of the stored tau^2 (#2514); the
    # stored value is passed on as it is, and the notice says what was used.
    # A stored value that is not a number gets no notice: the analysis fails
    # on it where it always did, and with no users it is never read. A
    # ratio's limit is a mean's.
    analysed_tau = analysed_tau_squared(tau_squared, mean=as_mean or ratio)
    if isinstance(tau_squared, numbers.Real) and analysed_tau < tau_squared:
        notices.append(
            f"The stored mixing parameter (tau²) is {tau_squared!r}; the analysis "
            f"used {analysed_tau}, the most it applies to this metric."
        )

    # The whole days from the start to now, or to the end date once it has
    # passed, as the results' summary.duration_days counts them, so an ended
    # experiment is not read as running long (#2627); 0 without a start.
    days = days_run(experiment, datetime.now(timezone.utc))
    actual_days = 0 if days is None else days

    # Run sequential analysis
    service = SequentialTestingService()
    analysis_config = {
        "tau_squared": tau_squared,
        "alpha": effective_alpha,
        "actual_days": actual_days,
        "expected_days": config.get("expected_duration_days", 30),
        "required_sample_size": config.get("required_sample_size", 10000),
    }
    winsorization: Optional[Dict[str, Any]] = None
    if ratio:
        analysis = service.run_ratio_sequential_analysis(
            prepared_ratio, analysis_config
        )
    elif as_mean:
        prepared = _sequential_mean_arms(
            experiment,
            db,
            metric,
            (control_s, control_t, treatment_s, treatment_t),
        )
        winsorization = winsorization_dict(
            prepared.winsorization
            if prepared is not None
            else winsorization_without_arms(experiment)
        )
        analysis = service.run_mean_sequential_analysis(prepared, analysis_config)
    else:
        analysis = service.run_sequential_analysis(
            control_successes=control_s,
            control_total=control_t,
            treatment_successes=treatment_s,
            treatment_total=treatment_t,
            config=analysis_config,
        )

    # Convert dataclass to response schema
    msprt_data = None
    if analysis.msprt_result:
        msprt_data = {
            "lambda_ratio": analysis.msprt_result.lambda_ratio,
            "always_valid_p_value": analysis.msprt_result.always_valid_p_value,
            "can_stop": analysis.msprt_result.can_stop,
            "evidence_strength": analysis.msprt_result.evidence_strength.value,
            "boundary": analysis.msprt_result.boundary,
        }

    cs_data = None
    if analysis.confidence_sequence:
        cs_data = {
            "lower": analysis.confidence_sequence.lower,
            "upper": analysis.confidence_sequence.upper,
            "width": analysis.confidence_sequence.width,
            "sample_size": analysis.confidence_sequence.sample_size,
        }

    trajectory_data = [
        {
            "sample_size": pt.sample_size,
            "lambda_ratio": pt.lambda_ratio,
            "always_valid_p_value": pt.always_valid_p_value,
            "can_stop": pt.can_stop,
        }
        for pt in analysis.evidence_trajectory
    ]

    risk_data = None
    if analysis.long_running_risk:
        risk_data = {
            "is_at_risk": analysis.long_running_risk.is_at_risk,
            "expected_duration_days": analysis.long_running_risk.expected_duration_days,
            "actual_duration_days": analysis.long_running_risk.actual_duration_days,
            "risk_ratio": analysis.long_running_risk.risk_ratio,
            "recommendation": analysis.long_running_risk.recommendation,
        }

    status = analysis_status("sequential")
    notice = analysis_notice("sequential")
    if notices:
        # Appended to the table's notice, so only while the analysis is beta:
        # a ga label carries no notice, and these sentences must not create one.
        notice = " ".join([notice, *notices]) if notice else None

    # The arms the counts above were read for (_get_sequential_data asks the
    # same helper about the same loaded experiment). The response names them;
    # test_the_response_names_the_arms_it_compares holds the names to the
    # counts.
    control_variant, treatment_variant = _sequential_variants(experiment)

    response = SequentialTestingResponse(
        method=analysis.method.value,
        metric_id=metric.id if metric is not None else None,
        control_variant_id=control_variant.id if control_variant else None,
        control_variant_name=control_variant.name if control_variant else None,
        treatment_variant_id=treatment_variant.id if treatment_variant else None,
        treatment_variant_name=treatment_variant.name if treatment_variant else None,
        analysis="ratio" if ratio else ("mean" if as_mean else "proportion"),
        winsorization=winsorization,
        msprt_result=msprt_data,
        confidence_sequence=cs_data,
        evidence_trajectory=trajectory_data,
        # No planned-looks table is computed (#232); the field stays in the
        # stable response shape and is always empty.
        alpha_spending=[],
        long_running_risk=risk_data,
        recommended_action=analysis.recommended_action,
        at_risk=risk_data["is_at_risk"] if risk_data else None,
        analysis_status=status,
        analysis_notice=notice,
    )
    return response, analysis.confidence_sequence


def _embedded_sequential(
    experiment: Any, db: Session, *, with_interval: bool = False
) -> Any:
    """
    The ``sequential_testing`` block of a results response (#922).

    ``None`` when the experiment does not have sequential testing enabled, and
    when the analysis fails: a failure is logged as a warning and never turns
    the results request into an error.  It runs in a savepoint, so a failed
    query leaves the request's session usable.

    With ``with_interval`` it answers ``(block, interval)``: the analysis's
    ``ConfidenceSequence``, which carries the observed difference, beside the
    block, both None where the block is.  ``AnalysisService.sequential_block_for``
    asks for that for an experiment with decision criteria (#2598), and the
    results route then reads the block from the service's result instead of
    calling this again: one computation per request.
    """
    nothing: Any = (None, None) if with_interval else None
    if not getattr(experiment, "sequential_testing_enabled", False):
        return nothing
    try:
        with db.begin_nested():
            response, interval = _sequential_analysis(experiment, db, alpha=None)
    except Exception as exc:
        logger.warning(
            "Sequential analysis for results of experiment %s failed (%s); "
            "sequential_testing is null",
            getattr(experiment, "id", None),
            type(exc).__name__,
        )
        return nothing
    return (response, interval) if with_interval else response


# ---------------------------------------------------------------------------
# Endpoint 5 — GET /{experiment_id}/sequential (EP-021)
# ---------------------------------------------------------------------------


@router.get(
    "/{experiment_id}/sequential",
    response_model=SequentialTestingResponse,
)
def get_sequential_results(
    experiment_id: UUID,
    alpha: Optional[float] = Query(
        default=None,
        gt=0.0,
        le=SEQUENTIAL_ALPHA_MAX,
        allow_inf_nan=False,
        description=(
            "Significance level for this request, above 0 and at most 0.2. "
            "Overrides the experiment's stored sequential_testing_config.alpha "
            "(default 0.05). The mSPRT boundary is 1/alpha."
        ),
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> SequentialTestingResponse:
    """
    Get sequential testing analysis for an experiment (EP-021).

    Returns the mSPRT evidence ratio, an always-valid confidence interval,
    the evidence trajectory for charting, a recommended action
    (stop_for_effect or continue) and the advisory ``at_risk`` flag.
    ``alpha_spending`` is always empty: no planned-looks table is computed.

    The significance level is the ``alpha`` query parameter, else the stored
    ``sequential_testing_config.alpha``, else 0.05.

    Only available for experiments with sequential_testing_enabled=True.
    """
    experiment = _get_experiment_for_sequential(experiment_id, db)
    if not experiment:
        raise HTTPException(status_code=404, detail="Experiment not found")

    if not experiment.sequential_testing_enabled:
        raise HTTPException(
            status_code=404,
            detail="Sequential testing is not enabled for this experiment",
        )

    response = _compute_sequential_response(experiment, db, alpha)

    # Audit snapshot (best-effort; mSPRT is closed-form, so no seed).
    try:
        record_snapshot(
            db,
            experiment_id,
            AnalysisKind.SEQUENTIAL,
            response.model_dump(mode="json"),
        )
    except Exception as exc:
        logger.warning(
            "Sequential snapshot failed for %s: %s",
            experiment_id,
            type(exc).__name__,
        )

    return response


# ---------------------------------------------------------------------------
# Issue #21 — CUPED helper + endpoint (#217: each user's own history)
# ---------------------------------------------------------------------------


class ExperimentNotFound(Exception):
    """The experiment does not exist: the only CUPED failure that answers 404.

    Deliberately not a ``ValueError``.  Statistics code raises ``ValueError``
    for conditions that are not a missing experiment (``fromisoformat``, the
    sufficient-statistics refusals), and mapping those to 404 would repeat
    their text.
    """


#: Reasons a CUPED comparison is listed without numbers (``unavailable_reason``).
WINSORIZATION_NEEDS_MEAN_METRIC = "winsorization_needs_mean_metric"
NO_CONTROL_VARIANT = "no_control_variant"
NO_TREATMENT_VARIANT = "no_treatment_variant"
COVARIATE_METRIC_NOT_FOUND = "covariate_metric_not_found"
METRIC_HAS_NO_EVENT_NAME = "metric_has_no_event_name"

_ADJUSTED_METHODS = (VarianceReductionMethod.CUPED, VarianceReductionMethod.CUPED_PLUS)

#: One CUPED computation of a revenue, count, duration or custom metric per
#: API process at a time, as for segment results
#: (``segment_results.COMPUTE_SLOT``).  A request whose metrics are all
#: conversion metrics never takes it.
CUPED_MEAN_SLOT = threading.BoundedSemaphore(1)

#: The 503 ``detail`` while ``CUPED_MEAN_SLOT`` is taken.
CUPED_MEAN_BUSY = (
    "Another CUPED computation of a revenue, count, duration or custom metric "
    "is running. Try again shortly."
)

#: The ``Retry-After`` header of that 503, in seconds.  The contract is the
#: 503 and the presence of the header; neither this value nor the detail's
#: text is promised.
CUPED_MEAN_RETRY_AFTER_SECONDS = 5

#: The 503's description in the OpenAPI document: when it is answered, not
#: its detail.
CUPED_MEAN_BUSY_RESPONSE = (
    "Another CUPED computation of a revenue, count, duration or custom metric "
    "is running in the same API process. Retry after the Retry-After header."
)


class CupedMeanBusy(Exception):
    """``get_cuped_results_data`` found ``CUPED_MEAN_SLOT`` taken: the route
    answers 503 with ``Retry-After``, never 500, and records no snapshot."""


def _metric_is_proportion(metric_def: Any) -> bool:
    """Whether ``metric_kinds.analysis_kind`` says the metric is a
    proportion; a type in no kind raises ``MetricKindRefused``."""
    return analysis_kind(metric_def) == PROPORTION


def _cuped_reason_rows(
    metric_def: Any,
    control: Any,
    treatments: List[Any],
    reason: str,
    method: VarianceReductionMethod,
    sizes: Optional[Dict[str, int]] = None,
    *,
    analysis: str = "proportion",
    winsorization: Optional[Dict[str, Any]] = None,
) -> List[CupedMetricResult]:
    """One row per treatment (or one row, with no variant) carrying ``reason``."""
    base = {
        "metric_id": str(metric_def.id),
        "metric_name": metric_def.name,
        "unavailable_reason": reason,
        "method": method,
        "analysis": analysis,
        "winsorization": winsorization,
    }
    if control is None or not treatments:
        return [CupedMetricResult(**base)]
    sizes = sizes or {}
    return [
        CupedMetricResult(
            **base,
            variant_id=str(treatment.id),
            variant_name=treatment.name,
            control_variant_id=str(control.id),
            control_sample_size=sizes.get(str(control.id)),
            treatment_sample_size=sizes.get(str(treatment.id)),
        )
        for treatment in treatments
    ]


@one_population()
def get_cuped_results_data(
    experiment_id: UUID,
    db: Session,
) -> CupedResultsResponse:
    """
    Compute CUPED variance-reduced results for an experiment (#217).

    For each metric and each treatment, the treatment's mean minus the
    control's, adjusted for a covariate ``X`` read from each user's own
    events in their window before assignment
    (``event_matching.covariate_history``).  For a conversion metric the
    outcome ``Y`` is 1 for the converters ``/results`` counts
    (``event_matching.converting_user_ids``) and 0 for the others, and ``X``
    is 1 for a user with history and 0 for one without.  For a revenue,
    count, duration or custom metric ``Y`` is the user's value as ``/results``
    reads it, capped when the experiment stores winsorization, and ``X`` is
    read by the covariate metric's type (``mean_arms.prepare_cuped_mean_arms``).
    The estimate is ``cuped_metric_result``, from per-arm sums.

    With an activation event (#2599) the users are those who sent it and
    ``Y`` counts from their activation, as in ``/results``; ``X`` is still read
    in the window before each user's assignment, which no variant can change.

    The method comes from the experiment's ``variance_reduction_config``, and
    the confidence level and correction from its stored settings
    (``resolve_analysis_settings``).  A metric that cannot be computed is
    listed with ``unavailable_reason``; any other failure propagates.  At most
    one call that computes a revenue, count, duration or custom metric runs
    per process at a time (``CUPED_MEAN_SLOT``).

    Raises:
        ExperimentNotFound: the experiment does not exist.
        CupedMeanBusy: a mean metric is to be computed and another call holds
            ``CUPED_MEAN_SLOT``.
        pydantic.ValidationError: the stored ``variance_reduction_config`` is
            one no request could have stored.
    """
    experiment = (
        db.query(Experiment)
        .options(
            joinedload(Experiment.variants),
            joinedload(Experiment.metric_definitions),
        )
        .filter(Experiment.id == experiment_id)
        .first()
    )
    if not experiment:
        raise ExperimentNotFound()

    config = VarianceReductionConfig.model_validate(
        experiment.variance_reduction_config or {}
    )
    settings = resolve_analysis_settings(experiment)
    computed_at = datetime.now(timezone.utc).isoformat()

    control = next((v for v in experiment.variants if v.is_control), None)
    treatments = [v for v in experiment.variants if not v.is_control]
    # Every metric classified before anything is read: a kind that is neither
    # a mean nor a proportion is refused (MetricKindRefused).
    as_mean = [analysed_as_mean(m) for m in experiment.metric_definitions]
    computes_a_mean = control is not None and bool(treatments) and any(as_mean)
    if not computes_a_mean:
        metric_results = _cuped_rows(experiment, config, settings, control, db)
    else:
        # Taken before anything is read; the route raises the 503 outside any
        # failure mapping.
        if not CUPED_MEAN_SLOT.acquire(blocking=False):
            raise CupedMeanBusy()
        try:
            metric_results = _cuped_rows(experiment, config, settings, control, db)
        finally:
            CUPED_MEAN_SLOT.release()

    return CupedResultsResponse(
        experiment_id=str(experiment_id),
        method=config.method,
        confidence_level=settings.confidence_level,
        correction_method=settings.correction_method,
        covariate_lookback_days=config.covariate_lookback_days,
        metrics=metric_results,
        computed_at=computed_at,
    )


def _cuped_rows(
    experiment: Experiment,
    config: VarianceReductionConfig,
    settings: Any,
    control: Any,
    db: Session,
) -> List[CupedMetricResult]:
    """Every metric's CUPED rows (``get_cuped_results_data``)."""
    method = config.method
    treatments = [v for v in experiment.variants if not v.is_control]
    users_by_variant = assignment_times(db, experiment.id)
    activation = activation_event(experiment)
    if activation is not None:
        # The users the results count. Their times stay the assignments', which
        # the covariate's window ends at.
        activated = activated_starts(db, experiment.id, activation)
        users_by_variant = {
            variant_id: {user: at for user, at in users.items() if user in activated}
            for variant_id, users in users_by_variant.items()
        }
    sizes = {
        str(v.id): len(users_by_variant.get(str(v.id), {})) for v in experiment.variants
    }
    assigned_at: Dict[str, datetime] = {}
    for users in users_by_variant.values():
        assigned_at.update(users)
    metrics_by_id = {str(m.id): m for m in experiment.metric_definitions}
    adjust = method in _ADJUSTED_METHODS
    # cuped_plus is computed as cuped; each row says what was computed.
    row_method = VarianceReductionMethod.CUPED if adjust else method

    histories: Dict[str, Dict[str, CovariateHistory]] = {}
    skipped: Dict[str, int] = {}
    metric_results: List[CupedMetricResult] = []
    reader = AnalysisService(db)

    for metric_def in experiment.metric_definitions:
        # Classified before anything of the metric is read: a kind that is
        # neither a mean nor a proportion is refused (MetricKindRefused).
        mean = analysed_as_mean(metric_def)
        # A mean metric's reason rows before any arm is read carry what
        # winsorization says with no arm (None unless the method is stored).
        no_arms = winsorization_dict(winsorization_without_arms(experiment))

        def reason(
            code: str, winsorization: Optional[Dict[str, Any]] = None
        ) -> List[CupedMetricResult]:
            return _cuped_reason_rows(
                metric_def,
                control,
                treatments,
                code,
                row_method,
                sizes,
                analysis="mean" if mean else "proportion",
                winsorization=winsorization if mean else None,
            )

        if control is None:
            metric_results.extend(reason(NO_CONTROL_VARIANT, no_arms))
            continue
        if not treatments:
            metric_results.extend(reason(NO_TREATMENT_VARIANT, no_arms))
            continue
        if not mean and method == VarianceReductionMethod.WINSORIZATION:
            # Clipping 0/1 outcomes at a percentile zeroes every conversion
            # when fewer than (100 - percentile)% convert; it is for means.
            metric_results.extend(reason(WINSORIZATION_NEEDS_MEAN_METRIC))
            continue

        covariate_event: Optional[str] = None
        covariate_metric: Any = None
        history: Dict[str, CovariateHistory] = {}
        if adjust:
            covariate_metric = (
                metrics_by_id.get(str(config.covariate_metric_id))
                if config.covariate_metric_id
                else metric_def
            )
            if covariate_metric is None:
                metric_results.extend(reason(COVARIATE_METRIC_NOT_FOUND, no_arms))
                continue
            # The covariate is classified before its event is read, as the
            # outcome is: any kind but a mean or a proportion is refused.
            analysed_as_mean(covariate_metric)
            covariate_event = analysis_event_name(covariate_metric)
            if not covariate_event:
                metric_results.extend(reason(METRIC_HAS_NO_EVENT_NAME, no_arms))
                continue
            if covariate_event not in histories:
                found, unreadable = covariate_history(
                    db, assigned_at, covariate_event, config.covariate_lookback_days
                )
                histories[covariate_event] = found
                if unreadable:
                    skipped[str(metric_def.id)] = unreadable
            history = histories[covariate_event]

        if mean:
            metric_results.extend(
                _cuped_mean_rows(
                    reader,
                    experiment,
                    metric_def,
                    users_by_variant,
                    settings,
                    adjust=adjust,
                    history=history if adjust else None,
                    covariate_metric=covariate_metric,
                    covariate_event=covariate_event,
                    reason=reason,
                    row_method=row_method,
                )
            )
            continue

        # A conversion metric's covariate is 1 for a user with history and 0
        # for one without, whatever the covariate metric's type.
        x_users: Set[str] = set(history)
        arms = []
        x_counts: Dict[str, int] = {}
        for variant in experiment.variants:
            users = users_by_variant.get(str(variant.id), {})
            converted = converting_user_ids(
                db, experiment.id, variant.id, metric_events(metric_def)
            )
            n_converted = len(converted)
            with_history = x_users.intersection(users)
            both = len(with_history & converted)
            x_counts[str(variant.id)] = len(with_history)
            arms.append(
                (
                    variant,
                    len(users),
                    float(n_converted),
                    float(len(with_history)),
                    float(n_converted),
                    float(len(with_history)),
                    float(both),
                )
            )

        try:
            rows = cuped_metric_result(
                arms,
                settings.confidence_level,
                settings.correction_method,
                metric=metric_def,
                adjust=adjust,
            )
        except (SufficientStatsNotComputed, SufficientStatsRefused) as exc:
            metric_results.extend(reason(exc.code))
            continue

        control_id = str(control.id)
        for row in rows:
            coverage = None
            if adjust:
                n = sizes[control_id] + sizes[row["variant_id"]]
                if n:
                    covered = x_counts[control_id] + x_counts[row["variant_id"]]
                    coverage = 100.0 * covered / n
            metric_results.append(
                CupedMetricResult(
                    **row,
                    method=row_method,
                    covariate_event_name=covariate_event,
                    covariate_coverage_pct=coverage,
                )
            )

    if skipped:
        # Ids and counts only: the stored values are client text.
        logger.warning(
            "CUPED skipped stored event timestamps it could not read, by metric: %s",
            ", ".join(f"{metric_id}={count}" for metric_id, count in skipped.items()),
        )
    return metric_results


def _cuped_mean_rows(
    reader: AnalysisService,
    experiment: Experiment,
    metric_def: Any,
    users_by_variant: Dict[str, Dict[str, datetime]],
    settings: Any,
    *,
    adjust: bool,
    history: Optional[Dict[str, CovariateHistory]],
    covariate_metric: Any,
    covariate_event: Optional[str],
    reason: Any,
    row_method: VarianceReductionMethod,
) -> List[CupedMetricResult]:
    """One revenue, count, duration or custom metric's CUPED rows.

    ``Y`` and ``X`` are read and summed by ``prepare_cuped_mean_arms``, and
    compared by ``cuped_mean_metric_result``; ``none`` and ``winsorization``
    give the unadjusted numbers (theta 0), on capped values for the latter.
    Each row carries ``analysis`` ``mean`` and the metric's ``winsorization``
    object (null unless the experiment stores the method)."""
    counts = [
        {
            "variant_id": variant.id,
            "variant_name": variant.name,
            "is_control": variant.is_control,
            "conversions": len(
                converting_user_ids(
                    reader.db, experiment.id, variant.id, metric_events(metric_def)
                )
            ),
        }
        for variant in experiment.variants
    ]
    prepared = prepare_cuped_mean_arms(
        reader,
        experiment,
        metric_def,
        counts,
        {variant_id: list(users) for variant_id, users in users_by_variant.items()},
        history=history,
        covariate_metric=covariate_metric,
    )
    winsorization = winsorization_dict(prepared.winsorization)
    try:
        rows = cuped_mean_metric_result(
            prepared,
            settings.confidence_level,
            settings.correction_method,
            metric=metric_def,
            adjust=adjust,
        )
    except (SufficientStatsNotComputed, SufficientStatsRefused) as exc:
        return reason(exc.code, winsorization)

    sums = prepared.cuped
    with_history = {
        str(variant.id): users
        for (variant, *_), users in zip(sums.arms, sums.with_history)
    }
    sizes = {str(variant.id): n for variant, n, *_ in sums.arms}
    control_id = next(
        str(variant.id) for variant, *_ in sums.arms if variant.is_control
    )
    out: List[CupedMetricResult] = []
    for row in rows:
        coverage = None
        if adjust:
            n = sizes[control_id] + sizes[row["variant_id"]]
            if n:
                covered = with_history[control_id] + with_history[row["variant_id"]]
                coverage = 100.0 * covered / n
        out.append(
            CupedMetricResult(
                **row,
                method=row_method,
                covariate_event_name=covariate_event,
                covariate_coverage_pct=coverage,
                analysis="mean",
                winsorization=winsorization,
            )
        )
    return out


# ---------------------------------------------------------------------------
# Endpoint 6 — GET /{experiment_id}/cuped (Issue #21)
# ---------------------------------------------------------------------------


@router.get(
    "/{experiment_id}/cuped",
    response_model=CupedResultsResponse,
    responses={503: {"description": CUPED_MEAN_BUSY_RESPONSE}},
    summary="Beta: CUPED variance-reduced results",
    # The numbers are GA (#217; analysis_status says so).  The route stays
    # x-stability: beta while its response is still being shaped: CUPED and
    # winsorization on one experiment cannot be set yet.
    openapi_extra={"x-stability": "beta"},
)
def get_cuped_results(
    experiment_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> CupedResultsResponse:
    """
    Get CUPED variance-reduced results for an experiment (#21, #217).

    For each metric and each treatment, the effect against the control
    adjusted for each user's own events in the ``covariate_lookback_days``
    before their assignment.  History counts only if the server received it
    before the user was assigned.  A conversion metric compares the share of
    users who converted, with history read as 1 or 0.  A revenue, count,
    duration or custom metric (``analysis`` ``mean``) compares the mean per
    assigned user, as ``/results`` reads it, with history read by the
    covariate metric's type: its number of events for a count metric, their
    value total for a revenue, duration or custom metric, 1 or 0 for a
    conversion metric.  Intervals use the experiment's stored
    ``confidence_level`` and ``corrected_p_value`` its ``correction_method``.
    A comparison that cannot be computed is listed with
    ``unavailable_reason``.

    The method is read from the experiment's ``variance_reduction_config``:

    - ``none``          — No adjustment: the unadjusted effect, θ exactly 0.
    - ``cuped``         — CUPED adjustment.
    - ``cuped_plus``    — Computed as ``cuped`` (each row's ``method`` says so).
    - ``winsorization`` — No adjustment, on each user's total capped as the
      other results views cap it (each mean row's ``winsorization`` says
      how); a conversion metric is listed with ``unavailable_reason``.

    One CUPED computation of a revenue, count, duration or custom metric
    runs at a time per API process, as for segment results; another answers
    503 with ``Retry-After``.  Returns 404 if the experiment does not exist.
    """
    try:
        response = get_cuped_results_data(experiment_id, db)
    except MetricKindRefused:
        raise
    except ExperimentNotFound:
        raise HTTPException(status_code=404, detail="Experiment not found")
    except CupedMeanBusy:
        # Raised outside the failure mapping below: a busy slot is a 503 with
        # Retry-After, never a 500, logs no traceback and records no snapshot.
        raise HTTPException(
            status_code=503,
            detail=CUPED_MEAN_BUSY,
            headers={"Retry-After": str(CUPED_MEAN_RETRY_AFTER_SECONDS)},
        )
    except Exception as exc:
        raise unexpected_failure(
            exc,
            "CUPED results",
            "Could not compute the CUPED results",
            db=db,
            logger=logger,
        )

    # Audit snapshot (best-effort; CUPED is closed-form, so no seed).  The
    # numbers are always computed under the stored settings.
    try:
        record_snapshot(
            db,
            experiment_id,
            AnalysisKind.CUPED,
            response.model_dump(mode="json"),
            engine_version=response.engine_version,
            as_of=response.computed_at,
        )
    except Exception as exc:
        logger.warning(
            "CUPED snapshot failed for %s: %s", experiment_id, type(exc).__name__
        )

    return response


# ---------------------------------------------------------------------------
# Endpoint 7 — GET /{experiment_id}/bayesian (P0 statistical credibility)
# ---------------------------------------------------------------------------


@router.get(
    "/{experiment_id}/bayesian",
    response_model=BayesianResultsResponse,
)
def get_bayesian_results(
    experiment_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> BayesianResultsResponse:
    """
    Get the Bayesian analysis block for an experiment on its own.

    Returns the same ``bayesian_results`` payload that ``GET /results/{id}``
    embeds, always freshly computed (no cache).  The Monte Carlo seed is
    derived from ``(experiment_id, UTC day, n_samples)`` and echoed in the
    response, so two calls on the same day return byte-identical posteriors
    and the same ``seed``.

    Returns ``is_enabled=false`` (HTTP 200) when the experiment has not opted
    into Bayesian analysis, and 404 when the experiment does not exist.
    """
    experiment = _get_experiment_for_sequential(experiment_id, db)
    if not experiment:
        raise HTTPException(status_code=404, detail="Experiment not found")

    service = AnalysisService(db)
    if not service.is_bayesian_enabled(experiment):
        return BayesianResultsResponse(is_enabled=False)

    try:
        response = service.compute_bayesian_results(experiment)
    except MetricKindRefused:
        raise
    except Exception as exc:
        raise unexpected_failure(
            exc,
            "Bayesian results",
            "Could not compute the Bayesian results",
            db=db,
            logger=logger,
        )

    try:
        record_snapshot(
            db,
            experiment_id,
            AnalysisKind.BAYESIAN,
            response.model_dump(mode="json"),
            engine_version=response.engine_version,
            seed=response.seed,
            n_samples=response.n_samples,
        )
    except Exception as exc:
        logger.warning(
            "Bayesian snapshot failed for %s: %s", experiment_id, type(exc).__name__
        )

    return response


# ---------------------------------------------------------------------------
# Endpoint 8 — GET /{experiment_id}/balanced-groups (#448)
# ---------------------------------------------------------------------------

#: The 409 an experiment that does not balance within groups answers.
NOT_BALANCED = (
    "This experiment does not balance its split within groups, so it has no "
    "balanced groups. For its results by an attribute, add "
    "?breakdown=<attribute> to its results."
)
BALANCED_GROUPS_FAILURE = "Could not compute the experiment's balanced groups"


def _balanced_groups(
    experiment: Experiment, setting: Dict[str, Any], db: Session
) -> BalancedGroupsResponse:
    """The balanced-groups response of an experiment that balances within groups.

    The rows are ``_compute_dimensional_breakdown``'s, with ``stored_strata``
    as the value source; the overall estimate is computed from those rows'
    counts, so it counts the same users in the same groups.
    """
    from backend.app.models.experiment import Variant

    settings = resolve_analysis_settings(experiment)
    stored: Dict[str, str] = {}

    def stored_groups(session: Session, experiment_id: Any, dimension: str):
        # The source segment_rows calls; the groups it read also give
        # unknown_share, so both come from one statement.
        stored.update(stored_strata(session, experiment_id, dimension))
        return stored

    groups = _compute_dimensional_breakdown(
        experiment_id=experiment.id,
        dimension=str(setting.get("attribute") or "group"),
        db=db,
        base_alpha=1.0 - settings.confidence_level,
        value_source=stored_groups,
    )
    arms = [
        Arm(str(v.id), v.name, bool(v.is_control))
        for v in sorted(
            db.query(Variant).filter(Variant.experiment_id == experiment.id),
            key=lambda v: (not bool(v.is_control), v.name or "", str(v.id)),
        )
    ]
    counts = [
        GroupCounts(
            segment.segment_value,
            {
                v.variant_id: (v.sample_size, v.conversions or 0)
                for v in segment.variants
            },
        )
        for segment in groups.segments
    ]
    metrics = AnalysisService._ordered_metrics(experiment)
    estimate = overall_estimate(
        counts,
        arms,
        confidence_level=settings.confidence_level,
        correction_method=settings.correction_method,
        is_proportion=not metrics or _metric_is_proportion(metrics[0]),
        sequential_testing=bool(
            getattr(experiment, "sequential_testing_enabled", False)
        ),
    )
    in_unknown = sum(1 for group in stored.values() if group == UNKNOWN)
    return BalancedGroupsResponse(
        experiment_id=str(experiment.id),
        confidence_level=settings.confidence_level,
        correction_method=settings.correction_method,
        groups=groups,
        overall=estimate["overall"],
        reason=estimate["reason"],
        merged_groups=estimate["merged_groups"],
        users_outside_blocks=users_outside_blocks(db, experiment.id),
        unknown_share=in_unknown / len(stored) if stored else None,
        engine_version=ENGINE_VERSION,
    )


@router.get(
    "/{experiment_id}/balanced-groups",
    response_model=BalancedGroupsResponse,
    summary="Beta: results by the group each user was balanced in",
    responses={409: {"description": NOT_BALANCED}},
    openapi_extra={"x-stability": "beta"},
)
def get_balanced_groups(
    experiment_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> BalancedGroupsResponse:
    """
    The results of an experiment that balances its split within groups (#448).

    ``groups`` has one row per group, each user in the group stored when they
    were assigned: the rows of a breakdown (the 20 groups with the most
    users, then ``other`` and ``unknown``), with each row's p-value and its
    Bonferroni threshold. Per variant the rows add up to every user
    assigned. ``overall`` gives, for the primary metric, one estimate per
    treatment over every group: each group's difference from the control
    weighted by the group's share of the users, at the experiment's
    ``confidence_level``, corrected across the treatments with its
    ``correction_method``. It is null, with ``reason``, for a primary metric
    that is not a conversion, for an experiment with sequential testing, and
    when no treatment has users or no group has 2 users in every variant that
    has users. The experiment's results and their decision do not change.

    An experiment that does not balance within groups answers 409. The
    answer is computed on each request: it is not cached and no snapshot is
    recorded.
    """
    experiment = db.query(Experiment).filter(Experiment.id == experiment_id).first()
    if experiment is None:
        raise HTTPException(status_code=404, detail="Experiment not found")
    setting = balance_setting(experiment)
    if setting is None:
        raise HTTPException(status_code=409, detail=NOT_BALANCED)
    try:
        return _balanced_groups(experiment, dict(setting), db)
    except MetricKindRefused:
        raise
    except Exception as exc:
        raise unexpected_failure(
            exc,
            "Balanced groups",
            BALANCED_GROUPS_FAILURE,
            db=db,
            logger=logger,
        )


# ---------------------------------------------------------------------------
# Endpoint 9 — GET /{experiment_id}/segments/{segment_id} (#1933)
# ---------------------------------------------------------------------------

SEGMENT_RESULTS_FAILURE = "Could not compute the experiment's results for this segment"

#: The operation's description in the OpenAPI document.
SEGMENT_RESULTS_DESCRIPTION = (
    "Beta. The experiment's results counted only for its assigned users whose "
    "user_id is in the id_list segment when the request is made, matched "
    "exactly. Exploratory: is_exploratory is always true, and the correction "
    "covers the comparisons within the segment, not the choice of segment. "
    "srm is the sample ratio check of those users alone; "
    "summary.recommendation is computed for them, and is INCONCLUSIVE "
    "whenever that check or the whole experiment's "
    "(segment.experiment_srm_warning) warns. Do not automate a decision from "
    "it. A segment in any status is accepted. 404 for an unknown experiment "
    "or segment; 422 for a rules segment; 503 with Retry-After while another "
    "segment's results are being computed in the same API process. Computed "
    "on each request: not cached, and no snapshot is recorded. No other "
    "route filters by a segment."
)


@router.get(
    "/{experiment_id}/segments/{segment_id}",
    response_model=SegmentResultsResponse,
    summary="Beta: an experiment's results for the members of one ID-list segment",
    description=SEGMENT_RESULTS_DESCRIPTION,
    responses={
        404: {"description": "Experiment not found, or Segment not found."},
        503: {"description": segment_results_service.BUSY},
    },
    openapi_extra={"x-stability": "beta"},
)
def get_segment_results(
    experiment_id: UUID,
    segment_id: UUID,
    confidence_level: Optional[float] = Query(
        default=None,
        ge=0.80,
        le=0.99,
        allow_inf_nan=False,
        description=(
            "Confidence level for this request. Omit it to use the "
            "experiment's stored confidence_level (0.95 unless set otherwise)."
        ),
    ),
    correction_method: Optional[str] = Query(
        default=None,
        pattern="^(none|bonferroni|benjamini_hochberg)$",
        description=(
            "Multiple-comparison correction for this request. Omit it to use "
            "the experiment's stored correction_method (benjamini_hochberg "
            "unless set otherwise). 'none' shows the uncorrected numbers."
        ),
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> SegmentResultsResponse:
    """
    One experiment's results for the members of one ID-list segment (#1933).

    The checks, in order: the router's read rule (401, 403), FastAPI's own
    validation (422), the experiment (404), the segment (404), its kind (422
    for a rules segment), then one computation per API process (503 while
    another runs). None of the refusals takes the computation slot, and none
    repeats a submitted value except FastAPI's own 422.
    """
    experiment = db.query(Experiment).filter(Experiment.id == experiment_id).first()
    if experiment is None:
        raise HTTPException(status_code=404, detail="Experiment not found")
    segment = db.query(Segment).filter(Segment.id == segment_id).first()
    if segment is None:
        raise HTTPException(status_code=404, detail="Segment not found")
    if segment.kind != SegmentKind.ID_LIST.value:
        raise HTTPException(
            status_code=422,
            detail=[
                {
                    "loc": ["path", "segment_id"],
                    "msg": segment_results_service.RULES_SEGMENT_REFUSED,
                    "type": "value_error",
                }
            ],
        )
    # A segment's results count every assigned member: refused (422) for an
    # experiment with an activation event, before the slot is taken (#2599).
    refuse_activation(experiment)
    # Raised outside the failure mapping below: a busy slot is a 503 with
    # Retry-After, never a 500, and logs no traceback.
    if not segment_results_service.COMPUTE_SLOT.acquire(blocking=False):
        raise HTTPException(
            status_code=503,
            detail=segment_results_service.BUSY,
            headers={
                "Retry-After": str(segment_results_service.BUSY_RETRY_AFTER_SECONDS)
            },
        )
    try:
        return _segment_results(
            experiment_id, segment, confidence_level, correction_method, db
        )
    finally:
        segment_results_service.COMPUTE_SLOT.release()


def _segment_results(
    experiment_id: UUID,
    segment: Segment,
    confidence_level: Optional[float],
    correction_method: Optional[str],
    db: Session,
) -> SegmentResultsResponse:
    try:
        result = segment_results_service.segment_results(
            db,
            experiment_id,
            segment.id,
            confidence_level=confidence_level,
            correction_method=correction_method,
        )
    except MetricKindRefused:
        raise
    except ValueError:
        # An experiment with a metric and no control variant, as on
        # GET /results/{id}.
        raise HTTPException(status_code=404, detail="Experiment not found")
    except Exception as exc:
        raise unexpected_failure(
            exc,
            "Segment results",
            SEGMENT_RESULTS_FAILURE,
            db=db,
            logger=logger,
        )
    try:
        return SegmentResultsResponse(
            experiment_id=result["experiment_id"],
            experiment_name=result["experiment_name"],
            status=result["status"],
            start_date=result["start_date"],
            end_date=result["end_date"],
            confidence_level=result["confidence_level"],
            correction_method=result["correction_method"],
            sample_size_adequate=result["sample_size_adequate"],
            computed_at=result["computed_at"],
            summary=result["summary"],
            metrics=result["metrics"],
            srm=_srm_block(experiment_id, result["srm"]),
            segment=ResultsSegment(
                id=segment.id,
                name=segment.name,
                kind=segment.kind,
                status=getattr(segment.status, "value", segment.status),
                membership="current",
                member_count=result["member_count"],
                experiment_users=result["experiment_users"],
                experiment_srm_warning=result["experiment_srm_warning"],
            ),
            is_exploratory=True,
        )
    except Exception as exc:
        raise unexpected_failure(
            exc,
            "Segment results",
            SEGMENT_RESULTS_FAILURE,
            db=db,
            logger=logger,
        )
