"""An active experiment's ``GET /api/v1/results/{experiment_id}`` answer is
cached for 300 seconds, under a key that names the statistics engine version.

A finished experiment's answer lasts 24 hours
(``test_openapi_dump_and_stability.py``). Together they bound how long an
answer cached before an upgrade that does not move the engine version can
still be served (``docs/api/stability.md``).
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from backend.app.api import deps
from backend.app.api.v1.endpoints import results as results_endpoint
from backend.app.core.stats_engine import ENGINE_VERSION
from backend.app.main import app
from backend.app.models.user import UserRole

pytestmark = pytest.mark.unit


def test_an_active_experiments_answer_is_cached_for_300_seconds():
    experiment_id = uuid.uuid4()
    experiment = SimpleNamespace(
        id=experiment_id,
        correction_method="none",
        confidence_level=0.95,
        sequential_testing_enabled=False,
    )
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = experiment
    user = SimpleNamespace(
        id=uuid.uuid4(), role=UserRole.VIEWER, is_active=True, is_superuser=False
    )
    app.dependency_overrides[deps.get_current_active_user] = lambda: user
    app.dependency_overrides[deps.get_db] = lambda: db
    cache = MagicMock()
    cache.get.return_value = None
    analysed = {
        "experiment_id": str(experiment_id),
        "experiment_name": "Checkout",
        "status": "active",
        "start_date": None,
        "end_date": None,
        "confidence_level": 0.95,
        "correction_method": "none",
        "computed_at": "2026-03-01T12:00:00+00:00",
        "sample_size_adequate": False,
        "summary": {
            "total_users": 0,
            "total_events": 0,
            "total_conversions": 0,
            "duration_days": 3,
            "has_winner": False,
            "winning_variant_id": None,
            "recommendation": "CONTINUE_TESTING",
            "recommendation_reason": "No significant winner yet.",
        },
        "metrics": [],
    }
    try:
        with (
            patch.object(results_endpoint, "_get_cache_service", return_value=cache),
            patch.object(results_endpoint, "AnalysisService") as analysis,
            patch.object(results_endpoint, "_srm_block", return_value=None),
        ):
            analysis.return_value.get_experiment_results.return_value = analysed
            response = TestClient(app).get(f"/api/v1/results/{experiment_id}")
    finally:
        app.dependency_overrides.pop(deps.get_current_active_user, None)
        app.dependency_overrides.pop(deps.get_db, None)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "active"
    stored_key, _ = cache.set.call_args.args
    assert stored_key.startswith(f"results:{experiment_id}:{ENGINE_VERSION}:")
    assert cache.set.call_args.kwargs["expire"] == 300
