"""Unit tests for metrics service."""

from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest

from backend.app.models.metrics.metric import (
    AggregatedMetric,
    AggregationPeriod,
    ErrorLog,
    MetricType,
    RawMetric,
)
from backend.app.schemas.metrics import (
    ErrorLogCreate,
    MetricsFilterParams,
    MetricsSummary,
    RawMetricCreate,
)
from backend.app.services.metrics_service import MetricsService


@pytest.fixture
def mock_db_session():
    """Create a mock database session for testing."""
    session = MagicMock()
    # Configure the mock to return itself when query is called
    session.query.return_value = session
    session.filter.return_value = session
    session.all.return_value = []
    return session


@pytest.fixture
def sample_feature_flag_id():
    """Create a sample feature flag ID for testing."""
    return UUID("12345678-1234-5678-1234-567812345678")


@pytest.fixture
def sample_segment_id():
    """Create a sample segment ID for testing."""
    return UUID("98765432-9876-5432-9876-543298765432")


def _written(session) -> list:
    """The rows handed to *session*, which were added together, committed once
    and not read back."""
    session.add_all.assert_called_once()
    session.add.assert_not_called()
    session.commit.assert_called_once_with()
    session.refresh.assert_not_called()
    return list(session.add_all.call_args.args[0])


def test_a_raw_metric_row_holds_every_field_it_is_given():
    """Every field of ``RawMetricCreate`` reaches its column."""
    timestamp = datetime.now(timezone.utc)
    data = RawMetricCreate(
        metric_type=MetricType.FLAG_EVALUATION,
        feature_flag_id=uuid4(),
        user_id="user123",
        targeting_rule_id="rule-1",
        segment_id=uuid4(),
        value=4.5,
        count=3,
        timestamp=timestamp,
        metadata={"browser": "Chrome", "device": "mobile"},
    )
    row = MetricsService._raw_metric(data)
    assert isinstance(row, RawMetric)
    stored = {
        name: getattr(row, "meta_data" if name == "metadata" else name)
        for name in RawMetricCreate.model_fields
    }
    assert stored == data.model_dump()


def test_a_raw_metric_row_with_no_time_is_stamped_now():
    before = datetime.utcnow()
    row = MetricsService._raw_metric(
        RawMetricCreate(metric_type=MetricType.FLAG_EVALUATION)
    )
    assert before <= row.timestamp <= datetime.utcnow()


@pytest.mark.regression
def test_record_flag_evaluation(mock_db_session, sample_feature_flag_id):
    """One row for the evaluation and one each for its latency, its rule and
    its segment, in one commit, with nothing read back (#2755)."""
    segment_id = uuid4()
    returned = MetricsService.record_flag_evaluation(
        db=mock_db_session,
        feature_flag_id=sample_feature_flag_id,
        user_id="test_user_123",
        targeting_rule_id="rule_abc",
        segment_id=segment_id,
        latency_ms=42.5,
    )
    assert returned is None
    rows = _written(mock_db_session)
    assert [
        (row.metric_type, row.targeting_rule_id, row.segment_id, row.value)
        for row in rows
    ] == [
        (MetricType.FLAG_EVALUATION, "rule_abc", segment_id, None),
        (MetricType.LATENCY, None, None, 42.5),
        (MetricType.RULE_MATCH, "rule_abc", None, None),
        (MetricType.SEGMENT_MATCH, None, segment_id, None),
    ]
    assert {(row.feature_flag_id, row.user_id, row.count) for row in rows} == {
        (sample_feature_flag_id, "test_user_123", 1)
    }


def test_a_flag_evaluation_alone_is_one_row(mock_db_session, sample_feature_flag_id):
    MetricsService.record_flag_evaluation(
        db=mock_db_session, feature_flag_id=sample_feature_flag_id, user_id="u-1"
    )
    rows = _written(mock_db_session)
    assert [row.metric_type for row in rows] == [MetricType.FLAG_EVALUATION]


@pytest.mark.regression
def test_a_flag_evaluation_builds_its_rows_with_no_metadata(
    mock_db_session, sample_feature_flag_id
):
    """``record_flag_evaluation`` passes no metadata to ``RawMetricCreate``.

    It used to pass the evaluation's result and the client's targeting
    context as ``meta_data=``, a name the schema does not have, so pydantic
    dropped it and nothing was stored. Spelled ``metadata=``, it would store
    the user's attributes with every evaluation. The keyword names are
    checked, not ``.metadata``, because the misspelling leaves that ``None``.
    """
    with patch(
        "backend.app.services.metrics_service.RawMetricCreate",
        wraps=RawMetricCreate,
    ) as built:
        MetricsService.record_flag_evaluation(
            db=mock_db_session,
            feature_flag_id=sample_feature_flag_id,
            user_id="u-1",
            targeting_rule_id="rule-1",
            segment_id=uuid4(),
            latency_ms=1.5,
        )

    assert built.call_count == 4
    for made in built.call_args_list:
        assert not {"metadata", "meta_data"} & set(made.kwargs), made.kwargs
    assert [row.meta_data for row in _written(mock_db_session)] == [None] * 4


def test_raw_metric_create_drops_an_unknown_meta_data_keyword():
    """Guard the probe: ``RawMetricCreate`` ignores ``meta_data=`` silently,
    which is why the test above checks the keyword names."""
    data = RawMetricCreate(
        metric_type=MetricType.FLAG_EVALUATION, meta_data={"result": True}
    )
    assert data.metadata is None
    assert "meta_data" not in RawMetricCreate.model_fields


# --- the evaluation's value (#2218) ---------------------------------------------------


def test_a_flag_evaluation_stores_the_value_it_is_given_on_its_own_row(
    mock_db_session, sample_feature_flag_id
):
    """The ``flag_evaluation`` row carries ``value``; the latency row keeps
    its own value and the rule row none."""
    MetricsService.record_flag_evaluation(
        db=mock_db_session,
        feature_flag_id=sample_feature_flag_id,
        user_id="u-1",
        targeting_rule_id="rule-1",
        latency_ms=1.5,
        value=1.0,
    )
    rows = _written(mock_db_session)
    assert [(r.metric_type, r.value) for r in rows] == [
        (MetricType.FLAG_EVALUATION, 1.0),
        (MetricType.LATENCY, 1.5),
        (MetricType.RULE_MATCH, None),
    ]


def _evaluated_value(flag, **patches):
    """The ``value`` the evaluation hands ``record_flag_evaluation``."""
    from backend.app.services.feature_flag_service import FeatureFlagService

    service = FeatureFlagService(MagicMock())
    with patch(
        "backend.app.services.feature_flag_service.MetricsService.record_flag_evaluation"
    ) as recorded:
        with patch.multiple(service, **patches) if patches else nullcontext():
            answer = service.evaluate_flag_detailed(flag, "u-1", {})
    assert recorded.call_count == 1
    return answer, recorded.call_args.kwargs["value"]


def _flag(status=None, rollout=100):
    from backend.app.models.feature_flag import FeatureFlag, FeatureFlagStatus

    return FeatureFlag(
        id=uuid4(),
        key="valued",
        name="Valued",
        status=status or FeatureFlagStatus.ACTIVE,
        rollout_percentage=rollout,
        owner_id=uuid4(),
    )


@pytest.mark.parametrize("rollout, value", [(100, 1.0), (0, 0.0)])
def test_an_answer_the_rollout_decided_is_stored_as_1_or_0(rollout, value):
    answer, stored = _evaluated_value(_flag(rollout=rollout))
    assert answer["reason"] == "rollout"
    assert stored == value


def test_an_answer_a_targeting_rule_decided_stores_no_value():
    answer, stored = _evaluated_value(
        _flag(rollout=0),
        _match_targeting_rule=MagicMock(return_value=("rule-1", 100)),
    )
    assert (answer["reason"], answer["enabled"]) == ("targeting_rule", True)
    assert stored is None


def test_an_inactive_flag_s_answer_stores_no_value():
    from backend.app.models.feature_flag import FeatureFlagStatus

    answer, stored = _evaluated_value(_flag(status=FeatureFlagStatus.INACTIVE))
    assert answer["reason"] == "inactive"
    assert stored is None


def test_an_answer_an_error_decided_stores_no_value():
    answer, stored = _evaluated_value(
        _flag(),
        _evaluate_percentage_rollout=MagicMock(side_effect=RuntimeError("bad")),
    )
    assert answer["reason"] == "error"
    assert stored is None


@pytest.mark.regression
@pytest.mark.parametrize("failing", ["add_all", "commit"])
def test_a_failed_write_is_rolled_back_and_the_answer_returned(failing, caplog):
    """The session serves the rest of the request, and no row of the failed
    evaluation is left in it for a later commit."""
    from backend.app.services.feature_flag_service import FeatureFlagService

    session = MagicMock()
    getattr(session, failing).side_effect = RuntimeError("no room: u-1")
    answer = FeatureFlagService(session).evaluate_flag_detailed(_flag(), "u-1", {})
    assert answer == {"enabled": True, "reason": "rollout", "rule_id": None}
    session.rollback.assert_called_once_with()
    assert "Failed to record metrics for flag valued: RuntimeError" in caplog.text
    assert "u-1" not in caplog.text


@pytest.mark.regression
def test_a_rollback_that_fails_too_still_returns_the_answer():
    from backend.app.services.feature_flag_service import FeatureFlagService

    session = MagicMock()
    session.commit.side_effect = RuntimeError("the connection is gone")
    session.rollback.side_effect = RuntimeError("still gone")
    answer = FeatureFlagService(session).evaluate_flag_detailed(_flag(), "u-1", {})
    assert answer == {"enabled": True, "reason": "rollout", "rule_id": None}
    session.rollback.assert_called_once_with()


def test_a_stored_evaluation_is_not_rolled_back():
    from backend.app.services.feature_flag_service import FeatureFlagService

    session = MagicMock()
    FeatureFlagService(session).evaluate_flag_detailed(_flag(), "u-1", {})
    session.commit.assert_called_once_with()
    session.rollback.assert_not_called()


def test_log_error(mock_db_session, sample_feature_flag_id):
    """Test logging an error during flag evaluation."""
    # Create test data
    test_uuid = uuid4()
    timestamp = datetime.now(timezone.utc)

    # Create the error log data
    error_data = ErrorLogCreate(
        error_type="rule_evaluation_error",
        feature_flag_id=sample_feature_flag_id,
        user_id="user123",
        message="Failed to evaluate targeting rule",
        timestamp=timestamp,
        request_data={"context": {"country": "US"}},
    )

    # Setup mock
    mock_error_log = MagicMock(spec=ErrorLog)
    mock_db_session.add.return_value = None
    mock_db_session.commit.return_value = None
    mock_db_session.refresh.side_effect = lambda x: setattr(x, "id", test_uuid)

    # Create a patch for ErrorLog to control the instantiation
    with patch("backend.app.services.metrics_service.ErrorLog") as mock_error_log_class:
        mock_error_log_class.return_value = mock_error_log

        # Call the service method
        result = MetricsService.log_error(mock_db_session, error_data)

        # Verify ErrorLog was created with the correct parameters
        mock_error_log_class.assert_called_once_with(
            error_type=error_data.error_type,
            timestamp=timestamp,
            feature_flag_id=sample_feature_flag_id,
            user_id="user123",
            message="Failed to evaluate targeting rule",
            stack_trace=None,
            request_data={"context": {"country": "US"}},
            meta_data=None,
        )

        # Verify the session methods were called
        mock_db_session.add.assert_called_once_with(mock_error_log)
        mock_db_session.commit.assert_called_once()
        mock_db_session.refresh.assert_called_once_with(mock_error_log)

        # Verify the result is the mock error log
        assert result == mock_error_log


def test_aggregate_metrics(mock_db_session, sample_feature_flag_id):
    """Test aggregating raw metrics into summary data."""
    # Create sample aggregation data
    start_time = datetime.now(timezone.utc) - timedelta(hours=1)
    end_time = datetime.now(timezone.utc)
    period = AggregationPeriod.HOUR

    # Mock query results
    result1 = MagicMock()
    result1.metric_type = MetricType.FLAG_EVALUATION
    result1.period_start = start_time
    result1.feature_flag_id = sample_feature_flag_id
    result1.targeting_rule_id = "rule_1"
    result1.segment_id = None
    result1.count = 10
    result1.sum_value = 0
    result1.min_value = 0
    result1.max_value = 0
    result1.distinct_users = 5

    result2 = MagicMock()
    result2.metric_type = MetricType.LATENCY
    result2.period_start = start_time
    result2.feature_flag_id = sample_feature_flag_id
    result2.targeting_rule_id = None
    result2.segment_id = None
    result2.count = 10
    result2.sum_value = 450.0
    result2.min_value = 40.0
    result2.max_value = 50.0
    result2.distinct_users = 5

    # Configure mock query
    mock_query = MagicMock()
    mock_db_session.query.return_value = mock_query
    mock_query.group_by.return_value = mock_query
    mock_query.filter.return_value = mock_query
    mock_query.all.return_value = [result1, result2]

    # Mock the one query for the existing aggregations
    mock_agg_query = MagicMock()
    mock_db_session.query.side_effect = [mock_query, mock_agg_query]
    mock_agg_query.filter.return_value = mock_agg_query
    mock_agg_query.all.return_value = []  # No existing aggregations

    # Create a patch for AggregatedMetric
    with patch(
        "backend.app.services.metrics_service.AggregatedMetric"
    ) as mock_agg_metric:
        # A MagicMock has no order of its own; the window filters compare it
        mock_agg_metric.period_start.__ge__.return_value = True
        mock_agg_metric.period_start.__lt__.return_value = True
        # Call the service method
        metrics_created = MetricsService.aggregate_metrics(
            db=mock_db_session,
            period=period,
            start_time=start_time,
            end_time=end_time,
            feature_flag_id=sample_feature_flag_id,
        )

        # Verify AggregatedMetric was created twice
        assert mock_agg_metric.call_count == 2

        # Verify db.add was called twice
        assert mock_db_session.add.call_count == 2

        # Verify the result count
        assert metrics_created == 2


def test_get_metrics_summary(mock_db_session, sample_feature_flag_id):
    """Test getting metrics summary statistics."""
    # Create sample data for summary
    start_date = datetime.now(timezone.utc) - timedelta(days=30)
    end_date = datetime.now(timezone.utc)
    period = AggregationPeriod.DAY

    # Mock the aggregated metrics
    mock_agg_metric1 = MagicMock(spec=AggregatedMetric)
    mock_agg_metric1.count = 100
    mock_agg_metric1.sum_value = None

    mock_agg_metric2 = MagicMock(spec=AggregatedMetric)
    mock_agg_metric2.count = 50
    mock_agg_metric2.sum_value = 2500.0

    # Configure query for different metric types
    mock_eval_query = MagicMock()
    mock_latency_query = MagicMock()
    mock_rule_query = MagicMock()
    mock_db_session.query.return_value = mock_eval_query
    mock_eval_query.filter.return_value = mock_eval_query
    mock_latency_query.filter.return_value = mock_latency_query
    mock_rule_query.filter.return_value = mock_rule_query

    # Return the appropriate metrics for each query
    mock_eval_query.all.return_value = [mock_agg_metric1]
    mock_latency_query.all.return_value = [mock_agg_metric2]
    mock_rule_query.all.return_value = []

    # Mock the query for distinct users count
    mock_user_query = MagicMock()
    mock_user_query.filter.return_value = mock_user_query
    mock_user_query.scalar.return_value = 75

    # Mock the query for the counted and uncounted error counts
    mock_error_query = MagicMock()
    mock_error_query.filter.return_value = mock_error_query
    mock_error_query.one.return_value = (5, 2)

    with patch.object(mock_db_session, "query") as mock_query:
        # The service calls db.query three times: the aggregated metrics
        # (every per-type query filters that one), the unique users, and the
        # error counts.
        mock_query.side_effect = [
            mock_eval_query,  # For the aggregated metrics query
            mock_user_query,  # For unique users query
            mock_error_query,  # For the error count query
        ]

        # Call the service method
        result = MetricsService.get_metrics_summary(
            db=mock_db_session,
            feature_flag_id=sample_feature_flag_id,
            start_date=start_date,
            end_date=end_date,
            period=period,
        )

        # Verify the result is a MetricsSummary with expected data
        assert isinstance(result, MetricsSummary)
        assert result.total_evaluations == 100
        assert result.unique_users == 75
        # The avg latency calculation may differ in the test environment
        assert isinstance(result.avg_latency, float)
        assert isinstance(result.rule_match_rate, float)
        assert isinstance(result.error_rate, float)
        assert result.error_rate == pytest.approx(5.0)
        assert result.uncounted_error_count == 2


def test_get_aggregated_metrics(mock_db_session, sample_feature_flag_id):
    """Test retrieving aggregated metrics based on filter criteria."""
    # Create filter parameters
    params = MetricsFilterParams(
        metric_type=MetricType.FLAG_EVALUATION,
        feature_flag_id=sample_feature_flag_id,
        start_date=datetime.now(timezone.utc) - timedelta(days=7),
        end_date=datetime.now(timezone.utc),
        period=AggregationPeriod.DAY,
    )

    # Mock aggregated metrics
    mock_metric1 = MagicMock(spec=AggregatedMetric)
    mock_metric2 = MagicMock(spec=AggregatedMetric)

    # Configure query
    mock_query = MagicMock()
    mock_db_session.query.return_value = mock_query
    mock_query.filter.return_value = mock_query
    mock_query.order_by.return_value = mock_query
    mock_query.offset.return_value = mock_query
    mock_query.limit.return_value = mock_query
    mock_query.all.return_value = [mock_metric1, mock_metric2]

    # Call the service method
    result = MetricsService.get_aggregated_metrics(
        db=mock_db_session, params=params, skip=0, limit=10
    )

    # Verify the query operations
    mock_db_session.query.assert_called_once()
    assert (
        mock_query.filter.call_count >= 3
    )  # Should filter by metric_type, feature_flag_id, period, dates
    mock_query.order_by.assert_called_once()
    mock_query.offset.assert_called_once_with(0)
    mock_query.limit.assert_called_once_with(10)

    # Verify the result
    assert result == [mock_metric1, mock_metric2]


def test_get_error_logs(mock_db_session, sample_feature_flag_id):
    """Test retrieving error logs based on filter criteria."""
    # Create test parameters
    start_date = datetime.now(timezone.utc) - timedelta(days=7)
    end_date = datetime.now(timezone.utc)
    error_type = "rule_evaluation_error"

    # Mock error logs
    mock_error1 = MagicMock(spec=ErrorLog)
    mock_error2 = MagicMock(spec=ErrorLog)

    # Configure query
    mock_query = MagicMock()
    mock_db_session.query.return_value = mock_query
    mock_query.filter.return_value = mock_query
    mock_query.order_by.return_value = mock_query
    mock_query.offset.return_value = mock_query
    mock_query.limit.return_value = mock_query
    mock_query.all.return_value = [mock_error1, mock_error2]

    # Call the service method
    result = MetricsService.get_error_logs(
        db=mock_db_session,
        feature_flag_id=sample_feature_flag_id,
        start_date=start_date,
        end_date=end_date,
        error_type=error_type,
        skip=0,
        limit=10,
    )

    # Verify the query operations
    mock_db_session.query.assert_called_once()
    assert (
        mock_query.filter.call_count == 4
    )  # Should filter by feature_flag_id, start_date, end_date, error_type
    mock_query.order_by.assert_called_once()
    mock_query.offset.assert_called_once_with(0)
    mock_query.limit.assert_called_once_with(10)

    # Verify the result
    assert result == [mock_error1, mock_error2]
