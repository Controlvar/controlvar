"""A design save refused for the CUPED covariate writes nothing (#2415).

Under ``cuped`` or ``cuped_plus``, an update whose ``metrics`` leaves out the
metric ``variance_reduction_config.covariate_metric_id`` names raises
``AnalysisConfigError`` with the type ``covariate_metric_removed``. The route
rolls the session back on that refusal, so an API test cannot tell a refusal
raised before any row changes from one raised after the old metrics were
deleted and flushed. This calls the service on a session and checks that,
when it raises, nothing was flushed and nothing is pending: the metrics and
the config are the ones stored.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import event

from backend.app.models.experiment import Metric
from backend.app.services.experiment_service import (
    COVARIATE_METRIC_REMOVED,
    AnalysisConfigError,
    ExperimentService,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


@pytest.mark.regression
def test_a_refused_design_save_flushes_and_changes_nothing(
    db_session, make_experiment, make_metric
):
    suffix = uuid.uuid4().hex[:8]
    row = make_experiment(name=f"covariate2415 service {suffix}")
    metrics = {
        name: make_metric(row, name=name, event_name=f"{name.lower()}_{suffix}")
        for name in ("Alpha", "Mid", "Zeta")
    }
    row.variance_reduction_config = {
        "method": "cuped",
        "covariate_metric_id": str(metrics["Alpha"].id),
        "covariate_lookback_days": 7,
        "winsorization_percentile": 99.0,
    }
    db_session.commit()
    db_session.refresh(row)
    config = dict(row.variance_reduction_config)
    ids = sorted(str(metric.id) for metric in metrics.values())

    flushes = []

    def count(session, flush_context):
        flushes.append(len(session.deleted) + len(session.new))

    event.listen(db_session, "after_flush", count)
    try:
        with pytest.raises(AnalysisConfigError) as raised:
            ExperimentService(db_session).update_experiment(
                row,
                {
                    "metrics": [
                        {
                            "name": name,
                            "event_name": f"{name.lower()}_{suffix}",
                            "metric_type": "conversion",
                            "is_primary": name == "Mid",
                        }
                        for name in ("Mid", "Zeta")
                    ]
                },
            )

        assert raised.value.field == "metrics"
        assert raised.value.error_type == COVARIATE_METRIC_REMOVED
        assert flushes == []
        assert not db_session.new
        assert not db_session.dirty
        assert not db_session.deleted
        stored = db_session.query(Metric).filter(Metric.experiment_id == row.id).all()
        assert sorted(str(metric.id) for metric in stored) == ids
        assert row.variance_reduction_config == config
    finally:
        event.remove(db_session, "after_flush", count)
        db_session.rollback()
