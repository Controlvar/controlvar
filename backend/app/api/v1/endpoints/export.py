"""
Data export and reporting endpoints (EP-020).

GET  /api/v1/export/experiments           — Download all experiments as CSV/JSON
GET  /api/v1/export/variants              — Download variant results as CSV/JSON
GET  /api/v1/export/feature-flags         — Download feature flag data as CSV/JSON
GET  /api/v1/export/reports/overview      — Platform overview report (JSON)
GET  /api/v1/export/reports/experiments/{id} — Single-experiment report (JSON or CSV)
GET  /api/v1/export/flags                 — Every flag and segment as one document (beta)
"""

from datetime import datetime
from typing import Annotated, Any, Dict, Optional, Union
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import JSONResponse
from pydantic import AfterValidator
from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.app.api import deps
from backend.app.api.datetime_bounds import storable_offset
from backend.app.api.deps import get_db
from backend.app.api.off_loop_route import OffLoopRoute
from backend.app.core.permissions import (
    Action,
    ResourceType,
    can_act_on_feature_flag,
    check_permission,
)
from backend.app.models.user import User
from backend.app.schemas.export import ExportFormat, ExportRequest, ExportScope
from backend.app.schemas.flag_document import FILENAME, FlagDocument
from backend.app.services.export_service import ExportService
from backend.app.services.flag_document import (
    read_flag_document,
    serialise_document,
    too_large_reason,
    validate_document,
    with_document_reason,
)

router = APIRouter(route_class=OffLoopRoute)

# The 200 of a route that can answer CSV: FastAPI documents application/json
# by default, and this adds the text/csv the route also returns.
_CSV_OR_JSON: Dict[Union[int, str], Dict[str, Any]] = {
    200: {"content": {"text/csv": {"schema": {"type": "string"}}}}
}
_SCOPE_DESCRIPTION = (
    "Data scope. Only `summary` is available: `events` and `assignments` answer 422."
)


def _require_summary_scope(scope: ExportScope) -> None:
    """Refuse a scope other than ``summary``: no other scope is available."""
    if scope != ExportScope.SUMMARY:
        raise HTTPException(
            status_code=422,
            detail=(
                f"scope={scope.value} is not supported; "
                "the export is available with scope=summary only"
            ),
        )


# ---------------------------------------------------------------------------
# Export: Experiments
# ---------------------------------------------------------------------------


@router.get(
    "/experiments",
    summary="Export experiments to CSV or JSON",
    description=(
        "Download all (or filtered) experiments as a CSV or JSON file. "
        "Requires the experiment LIST permission."
    ),
    tags=["Export"],
    responses=_CSV_OR_JSON,
    dependencies=[Depends(deps.require_experiment_list)],
)
def export_experiments(
    format: ExportFormat = Query(
        ExportFormat.CSV, description="Output format: csv or json"
    ),
    scope: ExportScope = Query(ExportScope.SUMMARY, description=_SCOPE_DESCRIPTION),
    start_date: Annotated[
        Optional[datetime],
        Query(description="Filter by created_at >= start_date (inclusive)"),
        AfterValidator(storable_offset),
    ] = None,
    end_date: Annotated[
        Optional[datetime],
        Query(description="Filter by created_at <= end_date (inclusive)"),
        AfterValidator(storable_offset),
    ] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> Response:
    """
    Download all experiments as CSV (default) or JSON.

    Supports optional date filtering using `start_date` and `end_date`.
    The file is sent as an attachment, built before the response starts.
    """
    _require_summary_scope(scope)
    request = ExportRequest(
        format=format,
        scope=scope,
        start_date=start_date,
        end_date=end_date,
    )
    service = ExportService(db)
    content, content_type = service.export_experiments(request)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"experiments_{timestamp}.{format.value}"

    return Response(
        content=content,
        media_type=content_type,
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


# ---------------------------------------------------------------------------
# Export: Variants
# ---------------------------------------------------------------------------


@router.get(
    "/variants",
    summary="Export variant results to CSV or JSON",
    description=(
        "Download per-variant results for all (or filtered) experiments. "
        "Each variant's numbers are its primary-metric result, as "
        "GET /api/v1/results/{experiment_id} reports it. "
        "Requires the experiment LIST permission."
    ),
    tags=["Export"],
    responses=_CSV_OR_JSON,
    dependencies=[Depends(deps.require_experiment_list)],
)
def export_variants(
    format: ExportFormat = Query(
        ExportFormat.CSV, description="Output format: csv or json"
    ),
    scope: ExportScope = Query(ExportScope.SUMMARY, description=_SCOPE_DESCRIPTION),
    start_date: Annotated[
        Optional[datetime],
        Query(description="Filter experiments created at or after this date"),
        AfterValidator(storable_offset),
    ] = None,
    end_date: Annotated[
        Optional[datetime],
        Query(description="Filter experiments created at or before this date"),
        AfterValidator(storable_offset),
    ] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> Response:
    """
    Download variant-level results as CSV (default) or JSON.

    Each row represents one variant within one experiment, with aggregated
    metrics such as assignments, conversions, p-value and statistical significance.
    """
    _require_summary_scope(scope)
    request = ExportRequest(
        format=format,
        scope=scope,
        start_date=start_date,
        end_date=end_date,
    )
    service = ExportService(db)
    content, content_type = service.export_variants(request)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"variants_{timestamp}.{format.value}"

    return Response(
        content=content,
        media_type=content_type,
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


# ---------------------------------------------------------------------------
# Export: Feature Flags
# ---------------------------------------------------------------------------


@router.get(
    "/feature-flags",
    summary="Export feature flag data to CSV or JSON",
    description=(
        "Download feature flag usage data as a CSV or JSON file. "
        "Requires the feature-flag LIST permission."
    ),
    tags=["Export"],
    responses=_CSV_OR_JSON,
    dependencies=[Depends(deps.require_feature_flag_list)],
)
def export_feature_flags(
    format: ExportFormat = Query(
        ExportFormat.CSV, description="Output format: csv or json"
    ),
    start_date: Annotated[
        Optional[datetime],
        Query(description="Filter flags created at or after this date"),
        AfterValidator(storable_offset),
    ] = None,
    end_date: Annotated[
        Optional[datetime],
        Query(description="Filter flags created at or before this date"),
        AfterValidator(storable_offset),
    ] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> Response:
    """
    Download feature flag data as CSV (default) or JSON.

    Includes rollout percentages, evaluation counts, and enabled rates for
    each feature flag.
    """
    request = ExportRequest(
        format=format,
        scope=ExportScope.SUMMARY,
        start_date=start_date,
        end_date=end_date,
    )
    service = ExportService(db)
    content, content_type = service.export_feature_flags(request)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"feature_flags_{timestamp}.{format.value}"

    return Response(
        content=content,
        media_type=content_type,
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


# ---------------------------------------------------------------------------
# Reports: Platform Overview
# ---------------------------------------------------------------------------


@router.get(
    "/reports/overview",
    summary="Platform overview report",
    description=(
        "Returns a JSON summary of platform-wide experiment and feature flag "
        "activity. Optionally filtered by a date range."
    ),
    tags=["Reports"],
    dependencies=[
        Depends(deps.require_experiment_list),
        Depends(deps.require_feature_flag_list),
    ],
)
def get_overview_report(
    start_date: Annotated[
        Optional[datetime],
        Query(description="Report period start (inclusive)"),
        AfterValidator(storable_offset),
    ] = None,
    end_date: Annotated[
        Optional[datetime],
        Query(description="Report period end (inclusive)"),
        AfterValidator(storable_offset),
    ] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> JSONResponse:
    """
    Generate a platform-wide overview report.

    Returns aggregate counts for experiments, feature flags, assignments, events,
    and experiment winners. Supports optional date-range filtering.
    """
    service = ExportService(db)
    report = service.generate_platform_overview(
        start_date=start_date,
        end_date=end_date,
    )
    return JSONResponse(content=report.model_dump())


# ---------------------------------------------------------------------------
# Reports: Single Experiment
# ---------------------------------------------------------------------------


@router.get(
    "/reports/experiments/{experiment_id}",
    summary="Full experiment report",
    description=(
        "Returns a report for a single experiment: with `format=json` (the "
        "default) its experiment row and variant rows, with `format=csv` its "
        "variant rows as CSV, in the columns of GET /api/v1/export/variants."
    ),
    tags=["Reports"],
    responses={
        **_CSV_OR_JSON,
        404: {"description": "No experiment has this id."},
    },
    dependencies=[Depends(deps.require_experiment_read)],
)
def get_experiment_report(
    experiment_id: UUID,
    format: ExportFormat = Query(
        ExportFormat.JSON, description="Output format: csv or json"
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> Response:
    """
    Generate a detailed report for a single experiment.

    JSON carries the experiment row and its variant rows; CSV carries the
    variant rows, with the same columns as ``/export/variants``.
    """
    service = ExportService(db)
    rows = service.experiment_report_rows(experiment_id)
    if rows is None:
        raise HTTPException(status_code=404, detail="Experiment not found")
    experiment_rows, variant_rows = rows

    if format == ExportFormat.CSV:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"experiment_report_{experiment_id}_{timestamp}.csv"
        return Response(
            content=service.variants_to_csv(variant_rows),
            media_type="text/csv",
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )

    return JSONResponse(
        content={
            "experiment_id": str(experiment_id),
            "experiments": [row.model_dump() for row in experiment_rows],
            "variants": [row.model_dump() for row in variant_rows],
        }
    )


# ---------------------------------------------------------------------------
# Export: the flag document (#2216, beta)
# ---------------------------------------------------------------------------

#: The 403 of a caller who may not export the flag document.
FLAG_DOCUMENT_FORBIDDEN = (
    "Exporting the flag document needs the permission to change feature flags "
    "and experiments: the ADMIN and DEVELOPER roles, or a custom role or direct "
    "grant of both feature_flag (update) and experiment (update)."
)
#: The 409's ``code`` and ``message``.
NOT_IMPORTABLE = "not_importable"
NOT_IMPORTABLE_MESSAGE = (
    "Another installation could not import these flags and segments, so "
    "nothing was exported. Each problem names a flag or a segment and why."
)


def _may_export_flag_document(user: Any) -> bool:
    """A superuser, or a caller who may change any flag and may change
    experiments, which is the permission that changes segments."""
    if getattr(user, "is_superuser", False):
        return True
    return can_act_on_feature_flag(user, None, Action.UPDATE) and check_permission(
        user, ResourceType.EXPERIMENT, Action.UPDATE
    )


@router.get(
    "/flags",
    summary="Export every flag and segment as one document (beta)",
    description=(
        "Download every flag, archived ones included, and every segment that is "
        "not archived, ID-list members included, as one JSON document (format 1). "
        "Two exports of the same flags and segments are byte-equal. Needs the "
        "permission to change feature flags and experiments. Answers 409, and "
        "sends nothing, when another installation could not import the document."
    ),
    tags=["Export"],
    response_model=FlagDocument,
    response_description=f"The document, sent as the file {FILENAME}",
    responses={
        403: {"description": FLAG_DOCUMENT_FORBIDDEN},
        409: {
            "description": (
                "Another installation could not import the document: `code` "
                "`not_importable`, a `message`, and `problems`, each naming a flag "
                "by its key, a segment by its id, or the document, with its "
                "reasons. Nothing is sent."
            )
        },
    },
    openapi_extra={"x-stability": "beta"},
)
def export_flag_document(
    db: Session = Depends(get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> Response:
    """
    Export every flag and segment as one document (beta).

    The caller is checked first: nothing about a flag or a segment is read for
    a caller who is refused. Then one REPEATABLE READ, READ ONLY snapshot is
    read, so a change made meanwhile is either wholly in the document or not
    at all. The document is checked as an import would check it
    (``validate_document``) and served only when it would import and its
    bytes fit the API's request body limit.
    """
    # The limit the API reads a request body under: imported, never retyped,
    # so a file this sends is a body the API reads.
    from backend.app.main import MAX_REQUEST_BODY_SIZE

    if not _may_export_flag_document(current_user):
        raise HTTPException(status_code=403, detail=FLAG_DOCUMENT_FORBIDDEN)
    # End what the dependencies began, then make the snapshot the very next
    # statement: PostgreSQL refuses SET TRANSACTION after a query. Nothing in
    # between may load an attribute (the rollback expired them all).
    db.rollback()
    # Every read sees one snapshot, and none can write.
    db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
    try:
        document = read_flag_document(db)
    finally:
        db.rollback()
    problems = validate_document(document)
    body = serialise_document(document)
    if len(body) > MAX_REQUEST_BODY_SIZE:
        problems = with_document_reason(
            problems, too_large_reason(len(body), MAX_REQUEST_BODY_SIZE, document)
        )
    if problems:
        raise HTTPException(
            status_code=409,
            detail={
                "code": NOT_IMPORTABLE,
                "message": NOT_IMPORTABLE_MESSAGE,
                "problems": problems,
            },
        )
    return Response(
        content=body,
        media_type="application/json",
        headers={
            "Content-Disposition": f"attachment; filename={FILENAME}",
            "Cache-Control": "no-store",
        },
    )
