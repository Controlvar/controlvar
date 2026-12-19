"""Archiving an experiment clears its cached daily results.

``POST /experiments/{id}/archive`` ends a running experiment on the day it is
archived, so the series ``GET /experiments/{id}/daily-results`` keeps in the
experiment cache (with ``CACHE_ENABLED`` on, for up to an hour) is out of date
the moment the archive commits. The route drops the experiment's cached
detail and lists, the results route's cache, and the cached daily and
segmented results; the last were missed, and a cached series went on being
served.

No database and no Redis: the route runs as a coroutine on a fake cache that
holds keys, with the collaborators around it replaced.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.app.api import deps
from backend.app.api.v1.endpoints import experiments as experiments_endpoints
from backend.app.models.experiment import ExperimentStatus

pytestmark = [pytest.mark.unit, pytest.mark.regression]


class FakeRedis:
    """The few calls the invalidation makes, over a dict."""

    def __init__(self, keys):
        self.store = dict.fromkeys(keys, "cached")

    async def scan_iter(self, match):
        prefix = match.rstrip("*")
        for key in list(self.store):
            if key.startswith(prefix):
                yield key

    async def delete(self, *keys):
        for key in keys:
            self.store.pop(key, None)


@pytest.mark.asyncio
async def test_archive_clears_the_cached_daily_and_segmented_results(monkeypatch):
    experiment_id = uuid.uuid4()
    other_id = uuid.uuid4()
    mine = [
        f"experiment_daily_results:{experiment_id}:all",
        f"experiment_daily_results:{experiment_id}:{uuid.uuid4()}",
        f"experiment_segmented_results:{experiment_id}:country",
    ]
    theirs = f"experiment_daily_results:{other_id}:all"
    redis = FakeRedis([*mine, theirs])
    cache_control = deps.CacheControl(enabled=True, redis=redis)

    experiment = SimpleNamespace(id=experiment_id, status=ExperimentStatus.ACTIVE)
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = experiment

    monkeypatch.setattr(
        experiments_endpoints.deps,
        "get_experiment_change_access",
        lambda found, user: found,
    )
    monkeypatch.setattr(experiments_endpoints, "audit_snapshot", MagicMock())
    monkeypatch.setattr(experiments_endpoints, "record_experiment_change", MagicMock())
    monkeypatch.setattr(experiments_endpoints, "ExperimentService", MagicMock())
    monkeypatch.setattr(experiments_endpoints, "ExperimentResponse", MagicMock())
    cleared = AsyncMock()
    monkeypatch.setattr(
        experiments_endpoints.results_endpoints, "clear_cached_results", cleared
    )

    await experiments_endpoints.archive_experiment(
        experiment_id=experiment_id,
        db=db,
        current_user=SimpleNamespace(),
        cache_control=cache_control,
    )

    # the results route's cache is still cleared ...
    cleared.assert_awaited_once_with(experiment_id)
    # ... and so is each of this experiment's computed results, and only these
    assert list(redis.store) == [theirs]
