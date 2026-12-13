"""With no primary metric, every analysis reads the metric ``GET /results``
lists first (#2383).

``AnalysisService.lead_metric`` is that metric: the primary, else the first by
name in code-point order (uppercase before lowercase, as Python sorts
strings), and with several primaries the first of them by that order. The
bandit, the sequential and Bayesian analyses and the live results stream each
took "the primary, else the first metric in the list", and the list came in
the order the database returned the rows. The minimum sample size behind the
recommendation took the primary's, else 100.

The metrics here are in-memory lists that are not in name order, so a picker
that takes the list's first metric again answers for ``mid``, not ``Zeta``.
The integration test cannot see that: there the list is loaded in name order.
"""

from types import SimpleNamespace
from typing import Any, List, Optional
from unittest.mock import MagicMock, patch

import pytest

from backend.app.api.v1.endpoints.results import _get_sequential_data
from backend.app.core.bandit_scheduler import BanditScheduler
from backend.app.services.analysis_service import AnalysisService
from backend.app.services.event_matching import MetricEvents
from backend.app.services.results_streaming_service import ResultsStreamingService

pytestmark = [pytest.mark.unit, pytest.mark.regression]


def _metric(
    name: str,
    is_primary: Optional[bool] = False,
    lower_is_better: bool = False,
    minimum_sample_size: Optional[int] = 100,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=f"id-{name}",
        name=name,
        event_name=f"ev_{name.lower()}",
        conversion_window_hours=None,
        is_primary=is_primary,
        lower_is_better=lower_is_better,
        minimum_sample_size=minimum_sample_size,
    )


def _experiment(definitions: Optional[List[Any]], **extra: Any) -> SimpleNamespace:
    return SimpleNamespace(id="exp-1", metric_definitions=definitions, **extra)


def _lead_name(names_and_primaries) -> Optional[str]:
    lead = AnalysisService.lead_metric(
        _experiment([_metric(n, p) for n, p in names_and_primaries])
    )
    return None if lead is None else lead.name


# ---------------------------------------------------------------------------
# The rule
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "metrics, expected",
    [
        # One primary: it, wherever it is.
        ([("mid", False), ("alpha", True), ("Zeta", False)], "alpha"),
        # None primary: the first by name, uppercase first.
        ([("mid", False), ("alpha", False), ("Zeta", False)], "Zeta"),
        # Two primaries: the first of them by name.
        ([("mid", True), ("alpha", False), ("Zeta", True)], "Zeta"),
        # is_primary None is not primary.
        ([("mid", None), ("alpha", True), ("Zeta", None)], "alpha"),
        ([("mid", None), ("beta", None), ("alpha", None)], "alpha"),
        # Code points: U+FF04 before U+1F600, whatever the locale says.
        ([("\U0001f600y", False), ("＄x", False)], "＄x"),
        ([("Ärger", False), ("zulu", False)], "zulu"),
    ],
)
def test_the_lead_metric(metrics, expected):
    assert _lead_name(metrics) == expected


def test_no_experiment_or_no_metric_has_no_lead():
    assert AnalysisService.lead_metric(None) is None
    assert AnalysisService.lead_metric(_experiment(None)) is None
    assert AnalysisService.lead_metric(_experiment([])) is None
    assert AnalysisService.lead_metric(SimpleNamespace()) is None


def test_the_lead_is_what_the_results_list_first():
    experiment = _experiment(
        [_metric("mid"), _metric("alpha"), _metric("Zeta"), _metric("beta")]
    )
    ordered = AnalysisService._ordered_metrics(experiment)
    assert [m.name for m in ordered] == ["Zeta", "alpha", "beta", "mid"]
    assert AnalysisService.lead_metric(experiment) is ordered[0]


# ---------------------------------------------------------------------------
# Each picker reads it
# ---------------------------------------------------------------------------


def _unordered() -> List[SimpleNamespace]:
    """Not in name order, none primary: the list's first is ``mid``, the lead
    ``Zeta``, which alone is lower-is-better and has a minimum sample of 10."""
    return [
        _metric("mid", minimum_sample_size=500),
        _metric("alpha", minimum_sample_size=500),
        _metric("Zeta", lower_is_better=True, minimum_sample_size=10),
    ]


ZETA = MetricEvents("ev_zeta", None)


def test_the_bandit_reads_the_lead_metric():
    experiment = _experiment(_unordered(), metrics=None)
    assert BanditScheduler._primary_metric(experiment).name == "Zeta"
    assert BanditScheduler._primary_lower_is_better(experiment) is True
    assert BanditScheduler._primary_metric_events(experiment) == ZETA


def test_the_bayesian_analysis_reads_the_lead_metric():
    experiment = _experiment(
        _unordered(),
        variants=[SimpleNamespace(id="control"), SimpleNamespace(id="treatment")],
    )
    assert AnalysisService._bayesian_primary_metric(experiment).name == "Zeta"

    db = MagicMock()
    db.query.return_value.filter.return_value.scalar.return_value = 40
    read = []

    def converting(_db, _experiment_id, variant_id, events):
        read.append(events)
        return {"control": 30, "treatment": 6}[variant_id]

    with patch(
        "backend.app.services.analysis_service.count_converting_users", converting
    ):
        observed = AnalysisService(db)._bayesian_observations(experiment)
    assert read == [ZETA, ZETA]
    assert observed == {
        "control": {"conversions": 30, "total": 40},
        "treatment": {"conversions": 6, "total": 40},
    }


def test_the_sequential_analysis_reads_the_lead_metric():
    experiment = _experiment(
        _unordered(),
        variants=[
            SimpleNamespace(id="control", is_control=True),
            SimpleNamespace(id="treatment", is_control=False),
        ],
    )
    db = MagicMock()
    db.query.return_value.filter.return_value.scalar.return_value = 40
    read = []

    def converting(_db, _experiment_id, variant_id, events):
        read.append(events)
        return {"control": 30, "treatment": 6}[variant_id]

    with patch(
        "backend.app.services.event_matching.count_converting_users", converting
    ):
        counts = _get_sequential_data(experiment, db)
    assert read == [ZETA, ZETA]
    assert counts == (30, 40, 6, 40)


def test_the_live_results_stream_reads_the_lead_metric():
    experiment = _experiment(
        _unordered(),
        variants=[
            SimpleNamespace(id="control", name="control", is_control=True),
            SimpleNamespace(id="treatment", name="treatment", is_control=False),
        ],
    )
    db = MagicMock()
    db.query.return_value.filter.return_value.group_by.return_value.all.return_value = [
        SimpleNamespace(variant_id="control", cnt=40),
        SimpleNamespace(variant_id="treatment", cnt=40),
    ]
    read = []

    def converting(_db, _experiment_id, variant_id, events):
        read.append(events)
        return {"control": 30, "treatment": 6}[variant_id]

    with patch(
        "backend.app.services.event_matching.count_converting_users", converting
    ):
        _, _, variants = ResultsStreamingService(MagicMock())._compute_variant_results(
            "exp-1", experiment, db
        )
    assert read == [ZETA, ZETA]
    assert [(v["participant_count"], v["conversion_count"]) for v in variants] == [
        (40, 30),
        (40, 6),
    ]


def _row(metric: SimpleNamespace, sample_size: int) -> dict:
    return {
        "metric_id": str(metric.id),
        "variant_results": [{"sample_size": sample_size}, {"sample_size": sample_size}],
    }


def test_the_minimum_sample_size_is_the_lead_metrics():
    """With no primary, the lead's own minimum (10) on the lead's row: 50 users
    per variant is enough. It was 100 with no primary; the list's first metric
    would give 500."""
    metrics = _unordered()
    mid, alpha, zeta = metrics
    experiment = _experiment(metrics)
    # In the order the results list them: the lead first.
    rows = [_row(zeta, 50), _row(alpha, 5), _row(mid, 5)]
    assert AnalysisService._sample_size_adequate(experiment, rows) is True
    # The lead's row, wherever it is.
    assert (
        AnalysisService._sample_size_adequate(
            experiment, [_row(mid, 5), _row(alpha, 5), _row(zeta, 50)]
        )
        is True
    )
    # Below the lead's minimum.
    assert (
        AnalysisService._sample_size_adequate(
            experiment, [_row(zeta, 9), _row(alpha, 900), _row(mid, 900)]
        )
        is False
    )
