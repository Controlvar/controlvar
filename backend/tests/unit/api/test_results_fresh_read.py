"""``use_cache=false`` computes the results now and replaces the cached answer.

The results page's Refresh results button sends ``GET /results/{id}`` with
``use_cache=false`` and relies on two things this file pins:

* the request is computed now, even when the cache holds an answer for the
  same key;
* its answer replaces that cached answer, so the next plain read (a page
  load, another tab) serves the new results, not the older ones.

The cache is the real ``CacheService`` over a fake Redis client that keeps
bytes, as the real client does (it is built without ``decode_responses``), so
``CacheService.get`` decodes what it reads. Only the database, the analysis
and the snapshot writer are replaced; no database is needed.
"""

from __future__ import annotations

import uuid
from typing import Any, Dict, Iterator, List, Optional
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from backend.app.api.deps import get_current_user, get_db
from backend.app.api.v1.endpoints import results as results_endpoints
from backend.app.main import app
from backend.app.models.user import User
from backend.app.services.analysis_service import AnalysisService
from backend.app.services.cache import CacheService

pytestmark = [pytest.mark.unit]

EXPERIMENT_ID = uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")
RESULTS = f"/api/v1/results/{EXPERIMENT_ID}"


class _BytesRedis:
    """Keeps what it is given as bytes and returns bytes, like redis-py's client."""

    def __init__(self) -> None:
        self.store: Dict[str, bytes] = {}
        self.sets: List[str] = []

    def get(self, key: str) -> Optional[bytes]:
        return self.store.get(key)

    def set(self, key: str, value: Any, ex: Optional[int] = None) -> bool:
        self.sets.append(key)
        self.store[key] = value.encode() if isinstance(value, str) else bytes(value)
        return True


def _computed(total_users: int, computed_at: str) -> Dict[str, Any]:
    """What ``AnalysisService.get_experiment_results`` returns, reduced."""
    return {
        "experiment_id": str(EXPERIMENT_ID),
        "experiment_name": "Fresh read",
        "status": "active",
        "start_date": None,
        "end_date": None,
        "confidence_level": 0.95,
        "correction_method": "none",
        "computed_at": computed_at,
        "sample_size_adequate": False,
        "metrics": [],
        "summary": {
            "total_users": total_users,
            "total_events": 0,
            "total_conversions": 0,
            "duration_days": None,
            "has_winner": False,
            "winning_variant_id": None,
            "recommendation": "CONTINUE_TESTING",
            "recommendation_reason": "Insufficient data collected so far.",
        },
    }


class _Analysis:
    """Answers each computation with the data stored at that moment."""

    def __init__(self) -> None:
        self.now = _computed(2000, "2026-12-01T16:30:35+00:00")
        self.calls = 0

    def __call__(self, *_args: Any, **_kwargs: Any) -> Dict[str, Any]:
        self.calls += 1
        return dict(self.now)


@pytest.fixture
def redis() -> _BytesRedis:
    return _BytesRedis()


@pytest.fixture
def analysis() -> _Analysis:
    return _Analysis()


@pytest.fixture
def client(redis: _BytesRedis, analysis: _Analysis) -> Iterator[TestClient]:
    db = MagicMock()
    experiment = db.query.return_value.filter.return_value.first.return_value
    experiment.correction_method = "none"
    experiment.confidence_level = 0.95
    # A bare MagicMock attribute is truthy: without this the route would try
    # to compute the embedded sequential block from mocks.
    experiment.sequential_testing_enabled = False

    user = MagicMock(spec=User)
    user.id = uuid.UUID("12345678-1234-5678-1234-567812345678")
    user.is_active = True
    user.is_superuser = True
    user.role = "ADMIN"

    def override_get_db():
        yield db

    async def override_get_current_user():
        return user

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = override_get_current_user
    try:
        with (
            patch.object(
                results_endpoints,
                "_get_cache_service",
                lambda: CacheService(redis_client=redis),
            ),
            patch.object(
                results_endpoints, "_record_results_snapshots", lambda *_a: None
            ),
            patch.object(AnalysisService, "get_experiment_results", analysis),
        ):
            yield TestClient(app)
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)


def _read(client: TestClient, **params: str) -> Dict[str, Any]:
    response = client.get(RESULTS, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def _seen(body: Dict[str, Any]) -> tuple:
    return body["summary"]["total_users"], body["computed_at"]


def test_a_fresh_read_computes_now_and_the_next_plain_read_serves_it(
    client: TestClient, redis: _BytesRedis, analysis: _Analysis
):
    first = _read(client)
    assert analysis.calls == 1
    assert len(redis.store) == 1
    (key,) = redis.store
    assert isinstance(redis.store[key], bytes)

    # New users arrive; the cached answer still holds the older numbers.
    analysis.now = _computed(3000, "2026-12-01T16:31:05+00:00")
    cached = _read(client)
    assert analysis.calls == 1
    assert _seen(cached) == _seen(first)

    fresh = _read(client, use_cache="false")
    assert analysis.calls == 2
    assert fresh["summary"]["total_users"] == 3000
    assert fresh["computed_at"] != first["computed_at"]

    # The fresh answer replaced the cached one under the same key.
    after = _read(client)
    assert analysis.calls == 2
    assert _seen(after) == _seen(fresh)
    assert list(redis.store) == [key]
    assert redis.sets == [key, key]
