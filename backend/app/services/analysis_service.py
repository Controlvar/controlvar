# backend/app/services/analysis_service.py
import json
import logging
import math
import threading
from datetime import datetime, timedelta, timezone
from typing import (
    Any,
    Dict,
    FrozenSet,
    Iterable,
    List,
    Mapping,
    Optional,
    Tuple,
    Union,
)
from uuid import UUID

import numpy as np
from scipy import stats
from sqlalchemy import func
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, joinedload

from backend.app.core.stats_engine import ENGINE_VERSION, as_of_bucket, derive_seed
from backend.app.models.assignment import Assignment
from backend.app.models.event import Event
from backend.app.models.experiment import Experiment, Metric
from backend.app.schemas.bayesian import (
    BayesianConfig,
    BayesianDecision,
    BayesianPosteriorResult,
    BayesianResultsResponse,
    BayesianVariantResult,
)

# The event value bound is the event schemas' constant, so the two cannot
# drift apart.
from backend.app.schemas.tracking import VALUE_BOUND
from backend.app.services.analysis_settings import resolve_analysis_settings
from backend.app.services.bayesian_service import DEFAULT_N_SAMPLES, BayesianService
from backend.app.services.decision import (
    FAILED_REASON,
    UNREADABLE_REASON,
    CriteriaUnreadable,
    DecisionInputs,
    GuardrailState,
    SequentialInterval,
    decide,
    failed_decision,
    parse_criteria,
)
from backend.app.services.event_matching import (
    MetricEvents,
    _assigned_pairs,
    activated_counts,
    activated_starts,
    activation_event,
    converter_pairs_any,
    count_converting_users,
    count_converting_users_any,
    first_conversion_times,
    funnel_events,
    funnel_users,
    metric_event_filter,
    metric_events,
    one_population,
    ratio_events,
    refuse_activation,
    retention_cutoff,
    window_closed,
    windowed,
    windowed_users,
)
from backend.app.services.funnel_analysis import (
    FunnelArms,
    funnel_arms,
    funnel_metric_result,
)
from backend.app.services.mean_arms import (
    DailyMeanArms,
    prepare_daily_mean_arms,
    prepare_mean_arms,
    prepare_segment_mean_arms,
    welch_arms,
    winsorization_dict,
    winsorization_without_arms,
)
from backend.app.services.metric_definition import (
    open_window_hours,
    public_type,
    window_keys,
)
from backend.app.services.metric_kinds import (
    FUNNEL,
    MEAN,
    PROPORTION,
    RATIO,
    RETENTION,
    MetricKindRefused,
    analysed_as_mean,
    analysed_as_share,
    analysis_event_name,
    analysis_kind,
    kind_of_type,
    known_kind,
    results_kind,
    single_event_name,
)
from backend.app.services.ratio_analysis import (
    PreparedRatioArms,
    arm_estimates,
    ratio_metric_result,
)
from backend.app.services.ratio_arms import prepare_ratio_arms
from backend.app.services.segment_breakdown import segment_rows
from backend.app.services.sequential_testing_service import ConfidenceSequence
from backend.app.services.srm_service import (
    _is_fixed_allocation,
    recommendation_under_srm,
    sample_ratio_check,
)
from backend.app.services.sufficient_stats_analysis import (
    BinomialVariant,
    adjusted_p_values,
    binomial_metric_result,
    binomial_variant_results,
    effect_size_label,
    metric_lower_is_better,
    per_user_mean_metric_result,
)

logger = logging.getLogger(__name__)

#: The level of the arms' intervals when ``get_segmented_results`` reads a
#: mean metric's means per segment: it reports the means only, and a mean
#: does not depend on it.
SEGMENTED_MEAN_ALPHA = 0.05

#: Monte Carlo samples per variant for the Bayesian block of the results API.
BAYESIAN_N_SAMPLES: int = DEFAULT_N_SAMPLES

#: One daily series of a revenue, count, duration or custom metric per API
#: process at a time, as for segment results (``segment_results.COMPUTE_SLOT``).
DAILY_MEAN_SLOT = threading.BoundedSemaphore(1)

#: The 503 ``detail`` while ``DAILY_MEAN_SLOT`` is taken.
DAILY_MEAN_BUSY = (
    "Another daily series of a revenue, count, duration or custom metric is "
    "being computed. Try again shortly."
)

#: The ``Retry-After`` header of that 503, in seconds.  The contract is the
#: 503 and the presence of the header; neither this value nor the detail's
#: text is promised.
DAILY_MEAN_RETRY_AFTER_SECONDS = 5

#: The 503's description in the OpenAPI document: when it is answered, not
#: its detail.
DAILY_MEAN_BUSY_RESPONSE = (
    "Another daily series of a revenue, count, duration or custom metric is "
    "being computed in the same API process. Retry after the Retry-After "
    "header."
)


#: The recommendation's reason when the primary metric's result is not
#: analysed (#2599), by its ``unavailable_reason``: ``INCONCLUSIVE``.
UNANALYSED_PRIMARY_REASONS: Dict[str, str] = {
    "metric_kind_not_analysed": (
        "{name} is a kind of metric this version of the server does not "
        "analyse, so no recommendation is made from it."
    ),
    "metric_definition_lost": (
        "{name}'s definition was lost by an older version of the server, so "
        "no recommendation is made from it. Edit the metric again."
    ),
    "metric_window_not_computed": (
        "{name}'s lookback or retention window is not computed while the "
        "experiment is paused, or archived without an end date, so no "
        "recommendation is made from it."
    ),
    "activation_event_not_applied": (
        "{name} names no event, so the experiment's activation event cannot be "
        "applied to it and no recommendation is made from it."
    ),
}


class DailyMeanBusy(Exception):
    """``get_daily_results`` found ``DAILY_MEAN_SLOT`` taken: the routes answer
    503 with ``Retry-After``, never 500 and never cached."""


def _naive(moment: Optional[datetime]) -> Optional[datetime]:
    """``moment`` as naive UTC, the form ``assignments.created_at`` stores."""
    if moment is not None and moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc).replace(tzinfo=None)
    return moment


def utc_days(start: datetime, end: datetime) -> List[str]:
    """Every UTC day (``YYYY-MM-DD``) from ``start``'s to ``end``'s, both
    included, or ``[]`` when ``end`` is before ``start``: the days of the
    daily series (#2382), whose ``end`` is ``run_until``'s, so it runs to the
    end date's day once it is at or before now, otherwise today's.

    A naive value is taken to be UTC and an aware one is converted to UTC
    (``_naive``), so neither the process's local zone nor the time of day
    decides which days are listed: the end's day is listed even when the
    end's time of day is earlier than the start's.
    """
    first, last = _naive(start), _naive(end)
    if last < first:
        return []
    return [
        (first.date() + timedelta(days=n)).isoformat()
        for n in range((last.date() - first.date()).days + 1)
    ]


def run_until(end: Optional[datetime], now: datetime) -> datetime:
    """When an experiment's run is counted to: ``end`` once it is at or
    before ``now``, otherwise ``now``, so an end date still ahead is never
    taken for the end of the run.

    Both are taken as UTC, a naive value as UTC and an aware one converted
    (``_naive``), so naive and aware values can be mixed; the answer is naive
    UTC.
    """
    end, now = _naive(end), _naive(now)
    if end is not None and end <= now:
        return end
    return now


def days_run(experiment: Any, now: datetime) -> Optional[int]:
    """``summary.duration_days``: the whole days, floored, from the
    experiment's ``start_date`` to ``run_until(end_date, now)``, and 0 while
    ``start_date`` is still ahead. None without a ``start_date``, or with a
    date that cannot be read.

    Days spent paused count: nothing stored says when an experiment was
    paused. ``now`` is the moment the results are computed at.
    """
    if not experiment.start_date:
        return None
    try:
        start = _naive(AnalysisService._parse_dt(experiment.start_date))
        end = (
            AnalysisService._parse_dt(experiment.end_date)
            if experiment.end_date
            else None
        )
        return max(0, (run_until(end, now) - start).days)
    except (ValueError, TypeError):
        return None


def open_window_time(experiment: Any, computed_at: datetime) -> Optional[datetime]:
    """When an experiment's open conversion windows are counted at (#1934).

    ``computed_at`` while it is DRAFT or ACTIVE. Once COMPLETED, its
    ``end_date``: counting stopped there. ARCHIVED with an ``end_date`` at or
    before ``computed_at``, that ``end_date``. PAUSED, or ARCHIVED without
    such an ``end_date``: None, because events sent while it is paused or
    archived are not counted and when counting stopped is not recorded.
    Naive UTC.
    """
    status = getattr(experiment.status, "value", experiment.status)
    status = str(status).lower()
    now = _naive(computed_at)
    end = _naive(getattr(experiment, "end_date", None))
    if status in ("draft", "active"):
        return now
    if status == "completed":
        return end
    if status == "archived" and end is not None and end <= now:
        return end
    return None


def open_window_counts(
    db: Session,
    experiment_id: Any,
    window_hours: int,
    counted_at: Optional[datetime],
    members: Optional[Any] = None,
    activation: Optional[str] = None,
) -> Optional[Dict[str, int]]:
    """``variant_id -> assigned users whose window was still open at
    counted_at``: assigned after ``counted_at - window_hours``, so with less
    than the full window before it. One aggregate statement. ``members``, a
    saved segment's id, counts its members only. With the experiment's
    ``activation`` event, the activated users whose window, which starts at
    their activation, was still open. None when ``counted_at`` is.
    """
    if counted_at is None:
        return None
    if activation is not None:
        since = counted_at - timedelta(hours=window_hours)
        return activated_counts(
            db, experiment_id, activation, lambda start: start > since
        )
    query = db.query(Assignment.variant_id, func.count(Assignment.id)).filter(
        Assignment.experiment_id == experiment_id,
        Assignment.created_at > counted_at - timedelta(hours=window_hours),
    )
    if members is not None:
        from backend.app.models.segment import SegmentMember

        query = query.filter(
            Assignment.user_id.in_(
                db.query(SegmentMember.member_id).filter(
                    SegmentMember.segment_id == members
                )
            )
        )
    rows = query.group_by(Assignment.variant_id).all()
    return {str(variant_id): count for variant_id, count in rows}


def add_window_keys(
    db: Session,
    experiment: Any,
    metric_definitions: Iterable[Any],
    metrics: List[Dict[str, Any]],
    computed_at: datetime,
    members: Optional[Any] = None,
) -> None:
    """Add ``conversion_window_hours`` and the delay and lookback (#2599) to
    each schema-shaped metric result, and ``open_window_users`` to each of
    its variants (#1934): None without a window, else ``open_window_counts``
    at ``open_window_time`` (None when that is), over the window's whole
    span after the assignment, a delay included
    (``metric_definition.open_window_hours``). No statement for a metric
    without a window or a delay."""
    counted_at = open_window_time(experiment, computed_at)
    for metric, result in zip(metric_definitions, metrics):
        result["conversion_window_hours"] = getattr(
            metric, "conversion_window_hours", None
        )
        result.update(window_keys(metric))
        hours = open_window_hours(metric)
        counts = None
        if hours is not None:
            counts = open_window_counts(
                db,
                experiment.id,
                hours,
                counted_at,
                members=members,
                activation=activation_event(experiment),
            )
        listed = list(result.get("variants") or [])
        for step in result.get("funnel_steps") or []:
            listed += step["variants"]
        for variant in listed:
            variant["open_window_users"] = (
                None if counts is None else counts.get(str(variant["variant_id"]), 0)
            )


class AnalysisService:
    """
    Service for analyzing experiment results and calculating statistics.

    This service provides the analytics capabilities of the platform, including:
    - Calculating conversion rates and other metrics
    - Performing statistical tests to determine significance
    - Generating result summaries and reports
    - Computing confidence intervals and effect sizes
    """

    def __init__(self, db: Session):
        """Initialize with a database session."""
        self.db = db

    @staticmethod
    def _parse_dt(value) -> datetime:
        """Parse a datetime value that may be a datetime object or ISO string."""
        if isinstance(value, datetime):
            return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value
        if isinstance(value, str):
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        raise ValueError(f"Cannot parse datetime from {type(value)}: {value!r}")

    @one_population()
    def get_experiment_results(
        self,
        experiment_id: Union[str, UUID],
        confidence_level: Optional[float] = None,
        correction_method: Optional[str] = None,
        include_bayesian: bool = True,
    ) -> Dict[str, Any]:
        """
        Get comprehensive results for an experiment.

        Args:
            experiment_id: ID of the experiment
            confidence_level: level of every variant interval; ``1 -
                confidence_level`` is the significance level.  None (the
                default) uses the experiment's stored level (#580).
            correction_method: ``none``, ``bonferroni`` or
                ``benjamini_hochberg``.  None (the default) uses the
                experiment's stored method; the data export and the report
                pass none, so they follow the stored setting.
            include_bayesian: Compute ``bayesian_results`` when the experiment
                has Bayesian analysis enabled. The data export passes False: it
                reads only the frequentist ``metrics`` and ``summary``, which
                do not depend on it.

        Returns:
            Dictionary containing experiment results data
        """
        # Get experiment with variants and metrics
        experiment = self._load_experiment(experiment_id)

        if not experiment:
            raise ValueError(f"Experiment {experiment_id} not found")

        confidence_level, correction_method = resolve_analysis_settings(
            experiment, confidence_level, correction_method
        )

        # Calculate results for each metric (primary metric first).  Each is
        # classified before any of its events is read: a revenue, count,
        # duration or custom metric is its mean per assigned user, a
        # conversion metric the share of users who converted, a retention
        # metric the share of users retained among those whose window has
        # closed (#2599).  Any other metric is refused per metric
        # (MetricKindRefused): it answers its own entry with the refusal's
        # unavailable_reason, never read as a proportion, and every other
        # metric is answered.  One instant for the whole computation, which a
        # lookback and retention place their window against.
        computed_at = datetime.now(timezone.utc)
        metric_definitions = self._ordered_metrics(experiment)
        plans = [
            self._results_plan(metric, computed_at) for metric in metric_definitions
        ]
        metrics_results = []
        # A ratio's per-user totals, or a funnel's counts per step (#2599),
        # read once for both of its results; None for every other metric.
        arms_read: List[Union[PreparedRatioArms, FunnelArms, None]] = []
        for metric, plan in zip(metric_definitions, plans):
            if isinstance(plan, MetricKindRefused):
                metrics_results.append(self._unavailable_raw(metric))
                arms_read.append(None)
                continue
            if plan == RATIO:
                prepared = self._ratio_arms(experiment, metric, computed_at)
                metrics_results.append(self._ratio_raw(metric, prepared))
                arms_read.append(prepared)
                continue
            if plan == FUNNEL:
                reached = self._funnel_arms(experiment, metric, computed_at)
                metrics_results.append(self._ratio_raw(metric, reached))
                arms_read.append(reached)
                continue
            metric_result = self.calculate_metric_results(
                experiment, metric, confidence_level, at=computed_at
            )
            metrics_results.append(metric_result)
            arms_read.append(None)

        # Calculate overall summary statistics. A funnel's events were read
        # above, so the summary is given the users who did every step.
        completed = {
            metric.id: prepared.completed
            for metric, prepared in zip(metric_definitions, arms_read)
            if isinstance(prepared, FunnelArms)
        }
        summary = (
            self.calculate_experiment_summary(experiment, completed)
            if completed
            else self.calculate_experiment_summary(experiment)
        )

        # EP-035 Batch 2: Compute Bayesian results if enabled
        bayesian_results = None
        if include_bayesian and self.is_bayesian_enabled(experiment):
            try:
                bayesian_results = self.compute_bayesian_results(experiment)
            except Exception as exc:
                logger.warning("Bayesian analysis failed (non-critical): %s", exc)

        # Return formatted results
        # Schema-shaped results for the analytics API (schemas/results.py),
        # each metric as it was classified above.
        alpha = 1.0 - confidence_level
        metrics = [
            self._metric_result(
                experiment,
                metric,
                raw,
                plan,
                alpha,
                correction_method,
                computed_at,
                prepared=prepared,
            )
            for metric, raw, plan, prepared in zip(
                metric_definitions, metrics_results, plans, arms_read
            )
        ]
        add_window_keys(self.db, experiment, metric_definitions, metrics, computed_at)
        sample_size_adequate = self._sample_size_adequate(experiment, metrics_results)
        activation = self._activation_block(experiment)
        # The reasons speak of activated users once somebody is assigned: until
        # then nobody could have activated.
        activated = activation is not None and activation["assigned_users"] > 0
        summary.update(
            self._summarise_decision(
                experiment, metrics, sample_size_adequate, activated
            )
        )
        # A completed or archived experiment assigns no more users, so more data
        # will not come and CONTINUE_TESTING would be wrong advice. It is
        # INCONCLUSIVE instead, with a reason for each case: no assignment
        # stored (none were made, or they have been deleted); no significant
        # difference; a significantly better variant before every variant
        # reached the minimum sample size, whose sentence comes from
        # _winner_sentence, as in _summarise_decision (no reason is read or
        # edited). has_winner and winning_variant_id are left alone. Here and
        # not in _summarise_decision, which the segment results also call: a
        # segment's answer is unchanged. A failed sample-ratio check below
        # still gives its own reason; with no assignment it is None.
        status = str(getattr(experiment.status, "value", experiment.status)).lower()
        ended_reason = None
        counted = "users assigned" if activation is None else "activated users"
        if status in ("completed", "archived") and summary["total_users"] == 0:
            ended_reason = (
                f"No assignments are stored for this {status} experiment: none "
                "were made, or they have been deleted."
                if activation is None or activation["assigned_users"] == 0
                else f"This experiment has ended ({status}) and no assigned user "
                "sent its activation event, so its results count nobody."
            )
        elif (
            status in ("completed", "archived")
            and summary["recommendation"] == "CONTINUE_TESTING"
            and metrics
        ):
            primary = self._primary_result(metrics)
            assigned = sum(v["sample_size"] for v in primary["variants"])
            if summary["has_winner"]:
                ended_reason = (
                    f"{self._winner_sentence(primary)} This experiment ended "
                    "before every variant reached the minimum sample size, so "
                    "this result is not enough to ship on. Clone it to test again."
                )
            elif assigned > 0:
                ended_reason = (
                    f"No statistically significant difference on "
                    f"{primary['metric_name']} ({assigned} {counted}), and "
                    "this experiment has ended. Clone it to test again."
                )
        if ended_reason is not None:
            summary["recommendation"] = "INCONCLUSIVE"
            summary["recommendation_reason"] = ended_reason
        # A failed sample-ratio check overrides the recommendation (#880).
        # Here rather than in the endpoint, so that /results, the data export
        # and the report, which all read this dict, give the same answer.
        # Like the check, the rule fails open: if it raises, ``srm`` is None
        # and the recommendation is the engine's.
        srm = self._sample_ratio_check(experiment)
        try:
            summary.update(recommendation_under_srm(summary, srm))
        except Exception as exc:
            logger.warning(
                "SRM recommendation rule failed for experiment %s (%s)",
                experiment.id,
                type(exc).__name__,
            )
            srm = None

        # An experiment with decision criteria (#2598) is decided from them:
        # the verdict replaces the recommendation and its reason, and
        # ``summary["decision"]`` says how it was reached (services/decision.py).
        # Without criteria nothing here runs, and the answer is the one above.
        # With sequential testing on, its block is computed here, once, and the
        # results route uses it (``sequential_testing`` below).
        extra: Dict[str, Any] = {}
        raw_criteria = getattr(experiment, "decision_criteria", None)
        if raw_criteria is not None:
            sequential_on = bool(
                getattr(experiment, "sequential_testing_enabled", False)
            )
            interval = None
            if sequential_on:
                block, sequence = self.sequential_block_for(experiment)
                extra["sequential_testing"] = block
                interval = self._sequential_interval(experiment, sequence)
            summary.update(
                self._decided(
                    experiment,
                    raw_criteria,
                    metrics,
                    summary,
                    sample_size_adequate,
                    srm,
                    computed_at,
                    sequential_on,
                    interval,
                    activated,
                )
            )

        return {
            "experiment_id": str(experiment_id),
            "experiment_name": experiment.name,
            "status": (
                experiment.status.value
                if hasattr(experiment.status, "value")
                else str(experiment.status)
            ),
            "start_date": experiment.start_date,
            "end_date": experiment.end_date,
            "confidence_level": confidence_level,
            "correction_method": correction_method,
            "sample_size_adequate": sample_size_adequate,
            "computed_at": computed_at,
            # Legacy per-metric dicts (variant_results / conversion_rate ...)
            "metrics_results": metrics_results,
            # Schema-shaped per-metric results
            "metrics": metrics,
            "summary": summary,
            "bayesian_results": bayesian_results,
            # The sample-ratio check behind the recommendation, or None.
            "srm": srm,
            # The users the activation event leaves in, or None without one.
            **({} if activation is None else {"activation": activation}),
            # With criteria and sequential testing: the sequential block.
            **extra,
        }

    def _decided(
        self,
        experiment: Experiment,
        raw_criteria: Any,
        metrics: List[Dict[str, Any]],
        summary: Dict[str, Any],
        sample_size_adequate: bool,
        srm: Optional[Dict[str, Any]],
        computed_at: datetime,
        sequential_on: bool,
        interval: Optional[SequentialInterval],
        activated: bool = False,
    ) -> Dict[str, Any]:
        """The recommendation, its reason and ``decision`` for an experiment
        with criteria. Fails closed: criteria that cannot be read (or criteria
        on a bandit, which allocates adaptively) and a decision that raises
        are each ``INCONCLUSIVE`` with a fixed reason, and a lead metric the
        results answer with an ``unavailable_reason`` (#2599) is
        ``INCONCLUSIVE`` with that reason's sentence, as without criteria.
        That answer comes before ``decide``'s sample-ratio and guardrail
        rules: a breached guardrail beside an unanalysed lead is
        ``INCONCLUSIVE``, never ``KEEP_CONTROL``, for the experiment's own
        decision is made from its lead, which nothing here can read."""
        lead = self.lead_metric(experiment)
        try:
            # A lead that is neither a mean, a ratio nor a share of users
            # (a proportion, retention or a funnel: #2599) is refused here
            # (MetricKindRefused), so the decision fails closed.
            criteria = parse_criteria(
                raw_criteria, proportion_lead=analysed_as_share(lead)
            )
            if not _is_fixed_allocation(getattr(experiment, "optimization_type", None)):
                raise CriteriaUnreadable("criteria on an adaptive allocation")
        except Exception as exc:
            logger.warning(
                "Decision criteria of experiment %s cannot be read (%s); the "
                "recommendation is INCONCLUSIVE",
                experiment.id,
                type(exc).__name__,
            )
            failed = failed_decision(UNREADABLE_REASON)
            return {
                "recommendation": failed.verdict,
                "recommendation_reason": failed.sentence,
                "decision": failed.block(None, computed_at),
            }
        # A lead the results could not analyse (#2599: its entry carries
        # unavailable_reason) makes the verdict INCONCLUSIVE, as without
        # criteria: never a ship, a keep, or a "continue" read from a runtime
        # or a sample size.
        unavailable = (
            self._primary_result(metrics).get("unavailable_reason") if metrics else None
        )
        if unavailable is not None:
            failed = failed_decision(
                UNANALYSED_PRIMARY_REASONS[unavailable].format(
                    name=self._primary_result(metrics)["metric_name"]
                )
            )
            return {
                "recommendation": failed.verdict,
                "recommendation_reason": failed.sentence,
                "decision": failed.block(criteria, computed_at),
            }
        try:
            decision = decide(
                DecisionInputs(
                    criteria=criteria,
                    status=str(getattr(experiment.status, "value", experiment.status)),
                    start_date=experiment.start_date,
                    end_date=experiment.end_date,
                    now=computed_at,
                    total_users=summary["total_users"],
                    metrics=metrics,
                    sample_size_adequate=sample_size_adequate,
                    minimum_sample_size=int(
                        getattr(lead, "minimum_sample_size", None) or 100
                    ),
                    srm=srm,
                    guardrails=self._guardrail_states(experiment),
                    sequential=sequential_on,
                    interval=interval,
                    activated=activated,
                )
            )
        except Exception as exc:
            logger.warning(
                "Decision of experiment %s failed (%s); the recommendation is "
                "INCONCLUSIVE",
                experiment.id,
                type(exc).__name__,
            )
            decision = failed_decision(FAILED_REASON)
        return {
            "recommendation": decision.verdict,
            "recommendation_reason": decision.sentence,
            "decision": decision.block(criteria, computed_at),
        }

    def _guardrail_states(
        self, experiment: Experiment
    ) -> Optional[List[GuardrailState]]:
        """The guardrails of the experiment's metrics as ``decide`` reads them,
        in the order the results list the metrics; None when the database
        cannot read them (they then count as not measured): the read raises a
        database error, or answers None (the export's batched read failed).
        Any other exception is raised: the decision then fails closed."""
        try:
            rows = self._guardrail_rows(experiment)
        except SQLAlchemyError as exc:
            logger.warning(
                "Guardrails of experiment %s could not be read (%s); they count "
                "as not measured",
                experiment.id,
                type(exc).__name__,
            )
            return None
        if rows is None:
            return None
        order = {
            str(metric.id): (index, metric.name)
            for index, metric in enumerate(self._ordered_metrics(experiment))
        }
        states = []
        for row in rows:
            index, name = order.get(str(row.metric_id), (len(order), "a metric"))
            states.append(
                (
                    index,
                    GuardrailState(
                        metric_id=str(row.metric_id),
                        metric_name=name,
                        state=row.state,
                        reason=row.reason,
                        max_harm_percent=row.max_harm_percent,
                        min_users=row.min_users,
                        checked_at=row.checked_at,
                        reading=row.reading,
                    ),
                )
            )
        return [state for _, state in sorted(states, key=lambda pair: pair[0])]

    @staticmethod
    def _sequential_interval(
        experiment: Experiment, sequence: Optional[ConfidenceSequence]
    ) -> Optional[SequentialInterval]:
        """The sequence ``decide`` reads: its ends and observed difference, for
        the treatment the sequential analysis compares, which the results
        route's ``_sequential_variants`` chooses (imported here, as in
        ``sequential_block_for``), so the decision names the arm the sequence
        is for; None without one."""
        from backend.app.api.v1.endpoints import results as results_endpoint

        _, treatment = results_endpoint._sequential_variants(experiment)
        if sequence is None or sequence.point is None or treatment is None:
            return None
        return SequentialInterval(
            variant_id=str(treatment.id),
            lower=sequence.lower,
            upper=sequence.upper,
            point=sequence.point,
        )

    def get_experiment_results_many(
        self, experiment_ids: Iterable[UUID]
    ) -> Dict[str, Optional[Dict[str, Any]]]:
        """
        The results of several experiments, read together (#1817).

        Each is what ``get_experiment_results(id, include_bayesian=False)``
        returns, but for the last digits of a number computed from per-user
        sums of inexact values, under the experiment's stored confidence level
        and correction method. ``results_batch`` says what is read together.

        Args:
            experiment_ids: the experiments' ids. A repeated id is answered
                once, in the place it has first.

        Returns:
            ``{str(id): results}`` in the order of the ids. The results are
            None where ``get_experiment_results`` raises ``ValueError`` (no
            such experiment, no control variant), which is logged at INFO.
            Any other exception is raised.
        """
        # Imported here: results_batch subclasses this service.
        from backend.app.services.results_batch import results_many

        return results_many(self.db, experiment_ids)

    # ------------------------------------------------------------------
    # What get_experiment_results reads from the database
    # ------------------------------------------------------------------
    # The five methods below, event_counts and value_totals are every read it
    # makes with include_bayesian=False, with two more for an experiment with
    # decision criteria (#2598): _guardrail_rows, and sequential_block_for
    # when it has sequential testing on. results_batch.py overrides each of
    # them with a read for several experiments at once (sequential_block_for
    # with a refusal: such an experiment is computed on its own); a read that
    # goes through none of them runs once per experiment there.

    def _load_experiment(self, experiment_id: Union[str, UUID]) -> Optional[Experiment]:
        """The experiment with its variants and metrics, or None."""
        return (
            self.db.query(Experiment)
            .options(
                joinedload(Experiment.variants),
                joinedload(Experiment.metric_definitions),
            )
            .filter(Experiment.id == experiment_id)
            .first()
        )

    def _assignment_count(self, experiment_id: Any, variant_id: Any) -> int:
        """How many users are assigned to the variant."""
        return (
            self.db.query(func.count(Assignment.id))
            .filter(
                Assignment.experiment_id == experiment_id,
                Assignment.variant_id == variant_id,
            )
            .scalar()
            or 0
        )

    def _population_count(self, experiment: Experiment, variant_id: Any) -> int:
        """How many of the variant's users the results count: those assigned,
        or with an activation event (#2599) those who sent it
        (``activated_counts``). Every denominator is read here or in
        ``_closed_window_count``."""
        activation = activation_event(experiment)
        if activation is None:
            return self._assignment_count(experiment.id, variant_id)
        return activated_counts(self.db, experiment.id, activation).get(
            str(variant_id), 0
        )

    def _activation_block(self, experiment: Experiment) -> Optional[Dict[str, Any]]:
        """The results' ``activation``: the event, and the assigned and the
        activated users, in all and per variant; None without an activation
        event. The assigned are counted last, so a user who activates
        meanwhile is never activated without being assigned."""
        event_name = activation_event(experiment)
        if event_name is None:
            return None
        activated = activated_counts(self.db, experiment.id, event_name)
        variants = [
            {
                "variant_id": str(variant.id),
                "variant_name": variant.name,
                "is_control": bool(variant.is_control),
                "assigned_users": self._assignment_count(experiment.id, variant.id),
                "activated_users": activated.get(str(variant.id), 0),
            }
            for variant in experiment.variants
        ]
        return {
            "event_name": event_name,
            "assigned_users": sum(v["assigned_users"] for v in variants),
            "activated_users": sum(v["activated_users"] for v in variants),
            "variants": variants,
        }

    def _closed_window_count(
        self, experiment_id: Any, variant_id: Any, events: MetricEvents
    ) -> int:
        """How many users of the variant a retention metric counts (#2599):
        those assigned no later than ``retention_cutoff``, whose window has
        closed when the experiment's counting stopped. With an activation
        event, the activated users whose window has. A metric with retention
        is computed alone in the export (``results_batch``), so this has no
        batched form."""
        if events.activation is not None:
            return activated_counts(
                self.db,
                experiment_id,
                events.activation,
                lambda start: window_closed(events, start),
            ).get(str(variant_id), 0)
        return (
            self.db.query(func.count(Assignment.id))
            .filter(
                Assignment.experiment_id == experiment_id,
                Assignment.variant_id == variant_id,
                Assignment.created_at <= retention_cutoff(events),
            )
            .scalar()
            or 0
        )

    def _converting_users(
        self, experiment_id: Any, variant_id: Any, events: Optional[MetricEvents]
    ) -> int:
        """Converting users of the variant (event_matching.py): a user with
        several conversion events counts once, so conversions <= assignments."""
        return count_converting_users(self.db, experiment_id, variant_id, events)

    def _experiment_totals(
        self,
        experiment: Experiment,
        completed: Optional[Mapping[Any, FrozenSet[str]]] = None,
    ) -> Tuple[int, int, int]:
        """The experiment's users, events and converting users. With an
        activation event the users and the converting users are of the
        activated ones; the events are every event stored for the experiment
        either way.

        ``completed`` is, by metric id, the users who did every step of each
        funnel the results read (``FunnelArms.completed``): a funnel's events
        are read once for a request, never here, and a funnel absent from it
        (refused, so not read) is left out."""
        # Get total number of users in experiment
        activation = activation_event(experiment)
        if activation is not None:
            total_users = len(activated_starts(self.db, experiment.id, activation))
        else:
            total_users = (
                self.db.query(func.count(Assignment.user_id.distinct()))
                .filter(Assignment.experiment_id == experiment.id)
                .scalar()
                or 0
            )

        # Get total number of events
        total_events = (
            self.db.query(func.count(Event.id))
            .filter(Event.experiment_id == experiment.id)
            .scalar()
            or 0
        )

        # Converting users across every metric the results analyse (each user
        # once). A metric they answer in its own entry (#2599: a kind not
        # analysed, a lost definition, a window with no end) is left out,
        # never read; with every metric left out the total is 0, never the
        # legacy conversion events, which an experiment with no metric reads.
        # A ratio's are the users who sent its numerator's event, a funnel's
        # those who did every step.
        metrics = list(experiment.metric_definitions or [])
        countable = []
        funnels: List[FrozenSet[str]] = []
        for metric in metrics:
            try:
                kind = known_kind(metric)
                if kind in (PROPORTION, MEAN, RETENTION):
                    countable.append(metric_events(metric))
                elif kind == RATIO:
                    countable.append(ratio_events(metric).numerator)
                elif kind == FUNNEL and completed and metric.id in completed:
                    funnels.append(completed[metric.id])
            except MetricKindRefused:
                continue
        if funnels:
            pairs = converter_pairs_any(self.db, experiment.id, countable)
            users = frozenset(user for _, user in pairs).union(*funnels)
            return total_users, total_events, len(users)
        if (metrics or activation is not None) and not countable:
            # Nor the legacy events under an activation event: they have no
            # start, so they would count users who never activated.
            return total_users, total_events, 0
        total_conversions = count_converting_users_any(
            self.db, experiment.id, countable
        )
        return total_users, total_events, total_conversions

    def _sample_ratio_check(self, experiment: Experiment) -> Optional[Dict[str, Any]]:
        """The sample-ratio check, or None (``sample_ratio_check``); with an
        activation event, of the assigned and of the activated users."""
        activation = activation_event(experiment)
        if activation is None:
            return sample_ratio_check(self.db, experiment.id)
        return sample_ratio_check(self.db, experiment.id, activation)

    def _guardrail_rows(self, experiment: Experiment) -> Optional[List[Any]]:
        """The guardrails of the experiment's metrics (#2218), read only for
        an experiment with decision criteria, through
        ``experiment_guardrails.guardrails_of`` as every other reader does
        (imported here: that module imports this one). In a savepoint, so a
        read that fails leaves the request's session usable. Never None here;
        the export's batched reads answer None for a read that failed."""
        from backend.app.services.experiment_guardrails import guardrails_of

        ids = [metric.id for metric in experiment.metric_definitions or []]
        if not ids:
            return []
        with self.db.begin_nested():
            return list(guardrails_of(self.db, ids).values())

    def sequential_block_for(
        self, experiment: Experiment
    ) -> Tuple[Any, Optional[ConfidenceSequence]]:
        """The results' ``sequential_testing`` block of an experiment with
        decision criteria and sequential testing on, and the analysis's
        confidence sequence (with the observed difference), computed once:
        the results route uses this block and does not compute another.
        ``(None, None)`` where the block is None.

        The endpoint module is imported here, not at the top (it imports this
        one), and ``_embedded_sequential`` is called as its attribute, so a
        test that patches it there patches this call too. ``results_batch``
        computes such an experiment on its own, with this method.
        """
        from backend.app.api.v1.endpoints import results as results_endpoint

        got = results_endpoint._embedded_sequential(
            experiment, self.db, with_interval=True
        )
        if not isinstance(got, tuple):
            return None, None
        return got

    # ------------------------------------------------------------------
    # Mapping to the analytics results schema (schemas/results.py)
    # ------------------------------------------------------------------

    # The proportion computation lives in sufficient_stats_analysis (#404);
    # these names stay for the callers and tests that use them.
    _adjusted_p_values = staticmethod(adjusted_p_values)

    def _per_user_mean_result(
        self,
        experiment: Experiment,
        metric: Metric,
        raw: Dict[str, Any],
        alpha: float,
        correction_method: str,
        at: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """A revenue, count, duration or custom metric's result: its mean
        value per assigned user.

        ``raw`` is the metric's ``calculate_metric_results`` output, which has
        each variant's assigned users and converting users; each user's value
        is read by ``prepare_mean_arms`` through this service.  A count
        metric's is the number of the metric's events the user sent, whatever
        their value (``event_counts``); a revenue, duration or custom metric's
        is the total of those events' value (``value_totals``).  ``at`` is
        the computation's instant, which a lookback is placed against.
        """
        return per_user_mean_metric_result(
            prepare_mean_arms(self, experiment, metric, raw["variant_results"], at=at),
            alpha,
            correction_method,
            metric=metric,
        )

    def _results_plan(self, metric: Metric, at: datetime) -> Union[str, Any]:
        """How the results compute ``metric`` (``results_kind``: a
        proportion, a mean, retention, a ratio or a funnel), or the
        ``MetricKindRefused`` its entry answers with: a kind the results do
        not compute, a lost definition, a ratio's or a funnel's definition
        that is not one, or a lookback or retention with no end to place it
        at (``metric_events`` at ``at``, ``ratio_events`` for a ratio,
        ``funnel_events`` for a funnel). Decided before any event is
        read."""
        try:
            kind = results_kind(metric)
            if kind == RATIO:
                ratio_events(metric, at)
            elif kind == FUNNEL:
                funnel_events(metric, at)
            else:
                metric_events(metric, at)
        except MetricKindRefused as refusal:
            return refusal
        return kind

    def _ratio_arms(
        self, experiment: Experiment, metric: Metric, at: datetime
    ) -> PreparedRatioArms:
        """A ratio metric's per-user totals in each variant (#2599), read
        by ``prepare_ratio_arms`` for every user the results count there
        (``_population_count``): a user with no denominator event stays one of
        the variant's users."""
        return prepare_ratio_arms(
            self.db,
            experiment,
            metric,
            [
                {
                    "variant_id": variant.id,
                    "variant_name": variant.name,
                    "is_control": variant.is_control,
                    "sample_size": self._population_count(experiment, variant.id),
                }
                for variant in experiment.variants
            ],
            at=at,
        )

    def _funnel_arms(
        self, experiment: Experiment, metric: Metric, at: datetime
    ) -> FunnelArms:
        """A funnel metric's counts per step in each variant (#2599). The
        users the results count (``_population_count``) are counted after the
        events are read, so a user assigned meanwhile is never a step's
        without being assigned."""
        steps = funnel_events(metric, at)
        users = funnel_users(self.db, experiment.id, steps)
        return funnel_arms(
            [step.event_name for step in steps],
            users,
            [
                {
                    "variant_id": variant.id,
                    "variant_name": variant.name,
                    "is_control": variant.is_control,
                    "sample_size": self._population_count(experiment, variant.id),
                }
                for variant in experiment.variants
            ],
        )

    @staticmethod
    def _ratio_raw(
        metric: Metric, prepared: Union[PreparedRatioArms, FunnelArms]
    ) -> Dict[str, Any]:
        """The legacy per-metric dict of a ratio or a funnel metric: each
        variant's assigned users and the users who sent a ratio's numerator's
        event, or did every step of a funnel, as a mean's lists them; no rate
        and no test of its own (those are in its schema-shaped result)."""
        rows = [
            {
                "variant_id": str(arm.variant.id),
                "variant_name": arm.variant.name,
                "is_control": arm.variant.is_control,
                "sample_size": arm.n,
                "conversions": arm.converted,
            }
            for arm in prepared.arms
        ]
        return {
            "metric_id": str(metric.id),
            "metric_name": metric.name,
            "event_name": single_event_name(metric),
            "variant_results": rows,
            "total_conversions": sum(arm.converted for arm in prepared.arms),
            "has_significant_results": False,
            "best_variant": None,
        }

    @staticmethod
    def _unavailable_raw(metric: Metric) -> Dict[str, Any]:
        """The legacy per-metric dict of a metric the results refuse: no
        variant, nothing counted."""
        return {
            "metric_id": str(metric.id),
            "metric_name": metric.name,
            "event_name": single_event_name(metric),
            "variant_results": [],
            "total_conversions": 0,
            "has_significant_results": False,
            "best_variant": None,
        }

    @staticmethod
    def _unavailable_result(metric: Metric, refusal: Any) -> Dict[str, Any]:
        """The schema-shaped entry of a metric the results refuse: its name,
        its public type and ``unavailable_reason``, with no variant, so
        nothing in it can read as a winner (#2599). ``analysis`` is set only
        for a type that reads as a mean (a revenue metric with a lookback on a
        paused experiment): ``mean``; any other entry carries no analysis and
        answers the schema's default."""
        entry = {
            "metric_id": str(metric.id),
            "metric_name": metric.name,
            "metric_type": public_type(metric),
            "is_primary": bool(getattr(metric, "is_primary", False)),
            "lower_is_better": metric_lower_is_better(metric),
            "variants": [],
            "has_significant_result": False,
            "winning_variant_id": None,
            "unavailable_reason": refusal.unavailable_reason,
        }
        if known_kind(metric) == MEAN:
            entry["analysis"] = "mean"
        return entry

    def _metric_result(
        self,
        experiment: Experiment,
        metric: Metric,
        raw: Dict[str, Any],
        plan: Union[str, Any],
        alpha: float,
        correction_method: str,
        at: datetime,
        prepared: Union[PreparedRatioArms, FunnelArms, None] = None,
    ) -> Dict[str, Any]:
        """One metric's schema-shaped result, by its plan
        (``_results_plan``): a mean's per-user result, a proportion's or a
        retention metric's share of users (a retention metric answers
        ``metric_type`` ``retention``), a ratio's or a funnel's
        (``ratio_metric_result``, ``funnel_metric_result``, on what
        *prepared* holds), or a refused metric's entry."""
        if isinstance(plan, MetricKindRefused):
            return self._unavailable_result(metric, plan)
        if plan == RATIO:
            return ratio_metric_result(
                prepared, alpha, correction_method, metric=metric
            )
        if plan == FUNNEL:
            return funnel_metric_result(
                prepared, alpha, correction_method, metric=metric
            )
        if plan == MEAN:
            return self._per_user_mean_result(
                experiment, metric, raw, alpha, correction_method, at=at
            )
        result = binomial_metric_result(
            [
                (
                    BinomialVariant(
                        v["variant_id"], v["variant_name"], v["is_control"]
                    ),
                    v["sample_size"],
                    v["conversions"],
                )
                for v in raw["variant_results"]
            ],
            alpha,
            correction_method,
            metric=metric,
        )
        if plan == RETENTION:
            result["metric_type"] = RETENTION
        return result

    def event_counts(
        self, experiment_id: Any, variant_id: Any, events: Optional[MetricEvents]
    ) -> List[float]:
        """The number of the metric's events of each user of ``variant_id``
        who sent one.

        The events counted are the ones ``count_converting_users`` counts for
        the metric: matching ``metric_event_filter(events)``, tagged
        with ``variant_id``, from a user assigned to that variant
        (``_assigned_pairs``; no SQL join, as there).  Every such event counts
        1, whatever its value: none, 0, negative, not finite or beyond
        ``VALUE_BOUND``.  ``value`` is not read, so there is deliberately no
        value predicate here (the one ``value_totals`` has would make a user
        whose events carry no value 0).  A stored event counts each time it
        was stored.  A user with no such event is not listed, so their value
        is 0.  With a conversion window, only the events inside it count
        (``windowed_users``).
        """
        if windowed(events):
            return [
                float(row.events)
                for row in windowed_users(
                    self.db, experiment_id, variant_id, events
                ).values()
            ]
        rows = (
            self.db.query(Event.user_id, func.count(Event.id))
            .filter(
                Event.experiment_id == experiment_id,
                Event.variant_id == variant_id,
                metric_event_filter(events),
            )
            .group_by(Event.user_id)
            .all()
        )
        pairs = _assigned_pairs(
            self.db, experiment_id, (str(user_id) for user_id, _ in rows)
        )
        variant = str(variant_id)
        return [
            float(count) for user_id, count in rows if (variant, str(user_id)) in pairs
        ]

    def value_totals(
        self, experiment_id: Any, variant_id: Any, events: Optional[MetricEvents]
    ) -> List[float]:
        """The value total of each user of ``variant_id`` who has one.

        The events counted are the ones ``count_converting_users`` counts for
        the metric: matching ``metric_event_filter(events)``, tagged
        with ``variant_id``, from a user assigned to that variant
        (``_assigned_pairs``; no SQL join, as there).  An event's value counts
        when ``abs(value) <= VALUE_BOUND``: an event with no value, or a value
        that is not finite or is beyond the bound, adds nothing to its user's
        total, and the user still counts as a converting user.  A user whose
        every event is like that has no total here, so their value is 0.  With
        a conversion window, only the events inside it count
        (``windowed_users``).
        """
        if windowed(events):
            return [
                row.value
                for row in windowed_users(
                    self.db, experiment_id, variant_id, events
                ).values()
                if row.valued
            ]
        rows = (
            self.db.query(Event.user_id, func.sum(Event.value))
            .filter(
                Event.experiment_id == experiment_id,
                Event.variant_id == variant_id,
                metric_event_filter(events),
                func.abs(Event.value) <= VALUE_BOUND,
            )
            .group_by(Event.user_id)
            .all()
        )
        pairs = _assigned_pairs(
            self.db, experiment_id, (str(user_id) for user_id, _ in rows)
        )
        variant = str(variant_id)
        return [
            float(total) for user_id, total in rows if (variant, str(user_id)) in pairs
        ]

    @staticmethod
    def _sample_size_adequate(
        experiment: Experiment, metrics_results: List[Dict[str, Any]]
    ) -> bool:
        """True when every variant meets the lead metric's minimum sample size.

        The lead metric is the one ``GET /results`` lists first
        (:meth:`lead_metric`); with no primary it is the first by name, and its
        own ``minimum_sample_size`` applies (#2383).
        """
        if not metrics_results:
            return False
        lead = AnalysisService.lead_metric(experiment)
        minimum = int(getattr(lead, "minimum_sample_size", None) or 100)
        raw = next(
            (
                r
                for r in metrics_results
                if lead is not None and r["metric_id"] == str(lead.id)
            ),
            metrics_results[0],
        )
        # A lead the results could not analyse (#2599) has no variant, and is
        # never adequate.
        rows = raw["variant_results"]
        return bool(rows) and all(v["sample_size"] >= minimum for v in rows)

    @staticmethod
    def _primary_result(metrics: List[Dict[str, Any]]) -> Dict[str, Any]:
        """The result of the metric marked primary, else the first one."""
        return next((m for m in metrics if m["is_primary"]), metrics[0])

    @staticmethod
    def _winner_sentence(primary: Dict[str, Any]) -> str:
        """The sentence naming the winner of a metric result that has one.

        For a lower-is-better metric it gives the improvement as a positive
        figure and says that lower is better. It always ends in a full stop,
        so a caller can add a sentence after it.
        """
        winner_id = primary["winning_variant_id"]
        winner = next(v for v in primary["variants"] if v["variant_id"] == winner_id)
        pct = winner["relative_improvement_pct"]
        p = (
            winner["adjusted_p_value"]
            if winner["adjusted_p_value"] is not None
            else winner["p_value"]
        )
        if primary.get("lower_is_better", False) is True:
            # The figure is the fall, so it is positive in the good
            # direction; never "-20.0% improvement".
            return (
                f"{winner['variant_name']} shows "
                f"{abs(pct):.1f}% improvement on {primary['metric_name']} "
                f"(p={p:.4f}): it fell by {abs(pct):.1f}%, and lower is "
                "better for this metric."
                if pct is not None and p is not None
                else f"{winner['variant_name']} is significantly better on "
                f"{primary['metric_name']}, where lower is better."
            )
        return (
            f"{winner['variant_name']} shows "
            f"{pct:.1f}% improvement on {primary['metric_name']} (p={p:.4f})."
            if pct is not None and p is not None
            else f"{winner['variant_name']} is significantly better on {primary['metric_name']}."
        )

    @staticmethod
    def _summarise_decision(
        experiment: Experiment,
        metrics: List[Dict[str, Any]],
        sample_size_adequate: bool = True,
        activated: bool = False,
    ) -> Dict[str, Any]:
        """
        has_winner / winning_variant_id / recommendation for the summary.
        ``activated``: the reasons speak of activated users (#2599).

        A significant winner is only recommended for shipping once every
        variant has reached the primary metric's minimum sample size; before
        that the result is reported but the recommendation stays
        CONTINUE_TESTING (early peeks inflate false positives).

        The primary metric's ``lower_is_better`` decides the direction: the
        winner is the metric result's ``winning_variant_id`` (already
        direction-aware), and KEEP_CONTROL means every treatment is
        significantly worse in that direction, read from the absolute
        difference where the relative change is None.  For a lower-is-better
        metric the reason gives the improvement as a positive figure and says
        that lower is better; the higher-is-better sentences are unchanged.
        """
        if not metrics:
            return {
                "has_winner": False,
                "winning_variant_id": None,
                "recommendation": "CONTINUE_TESTING",
                "recommendation_reason": "No metrics are defined for this experiment yet.",
            }
        primary = AnalysisService._primary_result(metrics)
        unavailable = primary.get("unavailable_reason")
        if unavailable is not None:
            # #2599: a primary metric the results cannot analyse decides
            # nothing: never a ship or a keep, whatever the data.
            return {
                "has_winner": False,
                "winning_variant_id": None,
                "recommendation": "INCONCLUSIVE",
                "recommendation_reason": UNANALYSED_PRIMARY_REASONS[unavailable].format(
                    name=primary["metric_name"]
                ),
            }
        lower_is_better = primary.get("lower_is_better", False) is True
        winner_id = primary["winning_variant_id"]
        if winner_id:
            reason = AnalysisService._winner_sentence(primary)
            if not sample_size_adequate:
                return {
                    "has_winner": True,
                    "winning_variant_id": winner_id,
                    "recommendation": "CONTINUE_TESTING",
                    "recommendation_reason": (
                        f"{reason} Not every variant has reached the minimum sample size yet, "
                        "so keep the experiment running before shipping."
                    ),
                }
            return {
                "has_winner": True,
                "winning_variant_id": winner_id,
                "recommendation": "SHIP_VARIANT",
                "recommendation_reason": reason,
            }
        treatments = [v for v in primary["variants"] if not v["is_control"]]
        # "Worse" is the signed change against the metric's direction: the
        # relative change, or where that is None (a control with no
        # conversions, or a mean of 0) the absolute difference, which has the
        # same sign.  Without it, a treatment significantly worse than such a
        # control read as "no significant difference" (engine 1.11.0).
        worse_sign = 1 if lower_is_better else -1

        def signed_change(v: Dict[str, Any]) -> float:
            if v["relative_improvement_pct"] is not None:
                return v["relative_improvement_pct"]
            return v.get("absolute_difference") or 0

        if treatments and all(
            v["is_significant"] and signed_change(v) * worse_sign > 0
            for v in treatments
        ):
            return {
                "has_winner": False,
                "winning_variant_id": None,
                "recommendation": "KEEP_CONTROL",
                "recommendation_reason": (
                    f"Every treatment is significantly worse than control on "
                    f"{primary['metric_name']}, where lower is better."
                    if lower_is_better
                    else f"Every treatment is significantly worse than control on {primary['metric_name']}."
                ),
            }
        total = sum(v["sample_size"] for v in primary["variants"])
        if total == 0:
            return {
                "has_winner": False,
                "winning_variant_id": None,
                "recommendation": "CONTINUE_TESTING",
                "recommendation_reason": (
                    "No assigned user has sent the activation event yet."
                    if activated
                    else "No users have been assigned yet."
                ),
            }
        return {
            "has_winner": False,
            "winning_variant_id": None,
            "recommendation": "CONTINUE_TESTING",
            "recommendation_reason": (
                f"No statistically significant difference on {primary['metric_name']} yet "
                f"({total} {'activated users' if activated else 'users assigned'})."
            ),
        }

    @staticmethod
    def _ordered_metrics(experiment: Experiment) -> List[Metric]:
        """Metric definitions with the primary metric first, then by name."""
        metrics = list(experiment.metric_definitions or [])
        return sorted(
            metrics,
            key=lambda m: (
                not bool(getattr(m, "is_primary", False)),
                getattr(m, "name", None) or "",
            ),
        )

    @staticmethod
    def lead_metric(experiment: Optional[Experiment]) -> Optional[Metric]:
        """The metric ``GET /results`` lists first: the primary, else the first
        by name in code-point order (``Zeta`` before ``alpha``); with several
        primaries, the first of them by that order.  ``None`` for no experiment
        or an experiment with no metrics.

        Every analysis that answers for one metric reads this one (#2383): the
        bandit, the sequential and Bayesian analyses, the live results stream
        and the minimum sample size behind the recommendation.  It does not
        depend on the order the metrics were loaded in.
        """
        if not getattr(experiment, "metric_definitions", None):
            return None
        ordered = AnalysisService._ordered_metrics(experiment)
        return ordered[0] if ordered else None

    def calculate_metric_results(
        self,
        experiment: Experiment,
        metric: Metric,
        confidence_level: float = 0.95,
        at: Optional[datetime] = None,
        *,
        all_assigned: bool = False,
    ) -> Dict[str, Any]:
        """
        Calculate results for a specific metric in an experiment.

        A retention metric (#2599) counts only the users whose window has
        closed by when the experiment's counting stopped: its sample size is
        those users (``_closed_window_count``), and its converters those of
        them with an event inside their window.

        Args:
            experiment: Experiment model object
            metric: Metric model object
            confidence_level: level of each variant's interval; its
                complement is the significance level
            at: the computation's instant, which a lookback and retention
                are placed against (now when None)
            all_assigned: count every assigned user whatever the
                experiment's activation event, as its guardrails do

        Returns:
            Dictionary containing metric results
        """
        # Get variant IDs for the experiment
        variant_ids = [str(v.id) for v in experiment.variants]

        # Find control variant
        control_variant = next((v for v in experiment.variants if v.is_control), None)
        if not control_variant:
            raise ValueError(f"Experiment {experiment.id} has no control variant")

        events = metric_events(metric, at, all_assigned=all_assigned)

        # Get the number of users counted per variant
        assignments = {}
        for variant_id in variant_ids:
            if events is not None and events.retention:
                assignments[variant_id] = self._closed_window_count(
                    experiment.id, variant_id, events
                )
            elif all_assigned:
                assignments[variant_id] = self._assignment_count(
                    experiment.id, variant_id
                )
            else:
                assignments[variant_id] = self._population_count(experiment, variant_id)

        # Get converting users per variant
        conversions = {}
        for variant_id in variant_ids:
            conversions[variant_id] = self._converting_users(
                experiment.id, variant_id, events
            )

        # Rates, intervals and Fisher p-values from the counts
        results = binomial_variant_results(
            [
                (variant, assignments[str(variant.id)], conversions[str(variant.id)])
                for variant in experiment.variants
            ],
            confidence_level,
        )

        # Format metric result
        return {
            "metric_id": str(metric.id),
            "metric_name": metric.name,
            "event_name": analysis_event_name(metric),
            "variant_results": results,
            "total_conversions": sum(conversions.values()),
            "has_significant_results": any(r["is_significant"] for r in results),
            "best_variant": self._find_best_variant(
                results, lower_is_better=metric_lower_is_better(metric)
            ),
        }

    def calculate_experiment_summary(
        self,
        experiment: Experiment,
        completed: Optional[Mapping[Any, FrozenSet[str]]] = None,
    ) -> Dict[str, Any]:
        """
        Calculate overall summary statistics for an experiment.

        ``duration_days`` is ``days_run(experiment, now)``: the whole days
        from the start date to now, or to the end date once that has passed,
        never to an end date still ahead.

        Args:
            experiment: Experiment model object
            completed: the users who did every step of each funnel, by metric
                id (``_experiment_totals``); left out with no funnel.

        Returns:
            Dictionary containing summary statistics
        """
        # Get start and end dates
        start_date = experiment.start_date
        end_date = experiment.end_date

        duration_days = days_run(experiment, datetime.now(timezone.utc))

        total_users, total_events, total_conversions = (
            self._experiment_totals(experiment, completed)
            if completed
            else self._experiment_totals(experiment)
        )

        # Return formatted summary
        return {
            "total_users": total_users,
            "total_events": total_events,
            "total_conversions": total_conversions,
            "start_date": start_date,
            "end_date": end_date,
            "duration_days": duration_days,
        }

    @one_population()
    def get_daily_results(
        self,
        experiment_id: Union[str, UUID],
        metric_id: Optional[Union[str, UUID]] = None,
        first_metric_only: bool = False,
    ) -> List[Dict[str, Any]]:
        """
        Get daily results for an experiment or specific metric.

        One entry per UTC day from the start date's to the end date's once it
        is at or before now, otherwise today's (``run_until``, ``utc_days``):
        an end date still ahead is not listed.  Each day has one entry per
        metric, in the order the results list them, and in it one per
        variant: ``assignments`` (users assigned that day, from its 00:00 UTC
        up to the next day's, whatever the session's time zone),
        ``conversions`` (users whose first conversion falls on it) and
        ``conversion_rate`` (the one over the other, in percent; 0 with no
        assignments).  Each metric carries ``analysis``, as ``/results``
        names it.  A revenue, count, duration or custom metric
        (``analysis`` ``"mean"``) also carries, per variant, ``mean`` and
        ``cumulative_mean`` from its values per user
        (``mean_arms.prepare_daily_mean_arms``): ``cumulative_mean`` is the
        total of the values of the users assigned by that day, from their
        events by that day, over those users, so the last day's is the mean
        ``/results`` reports; ``mean`` is the day's increase in that total
        over the day's assignments (0 with none).  For such a metric an
        assignment before the first day counts on the first day and one
        after the last on the last, and the metric's entry carries
        ``winsorization`` (``mean_arms.WinsorizationOutcome.as_dict``; None
        when the experiment does not store the method): with it applied,
        each user's total by each day is capped at the last day's cap.

        With an activation event (#2599) a day's ``assignments`` are the users
        who activated that day, and every total above is of the activated
        users, each from their activation. For every metric an activation
        before the first day counts on the first day and one after the last
        on the last.

        At most one call that computes a mean metric runs per process at a
        time (``DAILY_MEAN_SLOT``); another raises ``DailyMeanBusy``.

        Args:
            experiment_id: ID of the experiment
            metric_id: Optional ID of the metric to filter by
            first_metric_only: compute only the first metric (the primary,
                or ``metric_id``'s), which is all ``GET /results/{id}/daily``
                answers for

        Returns:
            List of daily result dictionaries

        Raises:
            ValueError: no such experiment.
            DailyMeanBusy: a mean metric is to be computed and another call
                holds ``DAILY_MEAN_SLOT``.
        """
        # Get experiment with variants and metrics
        experiment = (
            self.db.query(Experiment)
            .options(
                joinedload(Experiment.variants),
                joinedload(Experiment.metric_definitions),
            )
            .filter(Experiment.id == experiment_id)
            .first()
        )

        if not experiment:
            raise ValueError(f"Experiment {experiment_id} not found")

        # Determine start and end dates
        if not experiment.start_date:
            return []

        start_dt = self._parse_dt(experiment.start_date)
        end_dt = self._parse_dt(experiment.end_date) if experiment.end_date else None

        dates = utc_days(start_dt, run_until(end_dt, datetime.now(timezone.utc)))

        # In the order the results list them (the primary first, then by
        # name), filtered to metric_id when one is given.
        metrics = [
            m
            for m in self._ordered_metrics(experiment)
            if not metric_id or str(m.id) == str(metric_id)
        ]
        if first_metric_only:
            metrics = metrics[:1]

        if not metrics or not dates:
            return []

        # Every metric classified before any is read: a kind that is neither a
        # mean nor a proportion is refused (MetricKindRefused).
        means = [m for m in metrics if analysed_as_mean(m)]
        if not means:
            return self._daily_entries(experiment, metrics, dates, {})
        # Taken before anything is read; raised outside any failure mapping by
        # the routes (a 503 with Retry-After).
        if not DAILY_MEAN_SLOT.acquire(blocking=False):
            raise DailyMeanBusy()
        try:
            daily_means = {
                str(metric.id): prepare_daily_mean_arms(self, experiment, metric, dates)
                for metric in means
            }
            return self._daily_entries(experiment, metrics, dates, daily_means)
        finally:
            DAILY_MEAN_SLOT.release()

    def _daily_entries(
        self,
        experiment: Experiment,
        metrics: List[Metric],
        dates: List[str],
        daily_means: Dict[str, DailyMeanArms],
    ) -> List[Dict[str, Any]]:
        """``get_daily_results``' entries; ``daily_means`` holds each mean
        metric's ``DailyMeanArms``, by metric id."""
        # Get daily assignments (can be optimized with a single query)
        daily_assignments = {}
        activation = activation_event(experiment)
        if activation is not None:
            # The users who activated on each day, by the same UTC days.
            daily_assignments = {
                date: {str(variant.id): 0 for variant in experiment.variants}
                for date in dates
            }
            for _, variant_id, start in activated_starts(
                self.db, experiment.id, activation
            ).values():
                # Clamped into the series, as a first conversion is below.
                day = min(max(start.date().isoformat(), dates[0]), dates[-1])
                activated_on = daily_assignments[day]
                if variant_id in activated_on:
                    activated_on[variant_id] += 1
        for date in dates if activation is None else ():
            daily_variant_assignments = {}

            # Get counts by variant for this date
            for variant in experiment.variants:
                # The UTC day [D 00:00, D+1 00:00), as naive datetimes (#2382).
                # assignments.created_at is naive UTC: a naive bound is
                # compared with it as it is, where an aware one would be
                # converted to the session's time zone first.
                date_start = datetime.fromisoformat(date)
                date_end = date_start + timedelta(days=1)

                # Query assignments for this variant on this date
                count = (
                    self.db.query(func.count(Assignment.id))
                    .filter(
                        Assignment.experiment_id == experiment.id,
                        Assignment.variant_id == variant.id,
                        Assignment.created_at >= date_start,
                        Assignment.created_at < date_end,
                    )
                    .scalar()
                    or 0
                )

                daily_variant_assignments[str(variant.id)] = count

            daily_assignments[date] = daily_variant_assignments

        # The day (YYYY-MM-DD) of each converting user's first conversion,
        # per metric and variant.  A day's conversions are the users who
        # converted for the first time that day, so the running sum over days
        # is the converting-user count that /results reports.  A first
        # conversion before the first day or after the last one is clamped
        # into that day, so the series still ends at the /results count.
        first_conversion_days = {
            (str(metric.id), str(variant.id)): [
                min(max(first[:10], dates[0]), dates[-1])
                for first in first_conversion_times(
                    self.db, experiment.id, variant.id, metric_events(metric)
                )
            ]
            for metric in metrics
            for variant in experiment.variants
        }

        # Get daily conversions by metric and variant
        results = []
        for day, date in enumerate(dates):
            date_results = {"date": date, "metrics": []}

            for metric in metrics:
                daily = daily_means.get(str(metric.id))
                arms = (
                    None
                    if daily is None
                    else {str(arm.variant.id): arm for arm in daily.arms}
                )
                metric_result = {
                    "metric_id": str(metric.id),
                    "metric_name": metric.name,
                    "analysis": "proportion" if arms is None else "mean",
                    "variants": [],
                }
                if daily is not None:
                    metric_result["winsorization"] = winsorization_dict(
                        daily.winsorization
                    )

                for variant in experiment.variants:
                    # Users whose first conversion falls on this date
                    conversions = first_conversion_days[
                        (str(metric.id), str(variant.id))
                    ].count(date)

                    if arms is not None:
                        metric_result["variants"].append(
                            self._daily_mean_entry(
                                variant, arms[str(variant.id)], day, conversions
                            )
                        )
                        continue

                    # Calculate conversion rate
                    assignments = daily_assignments[date][str(variant.id)]
                    rate = (conversions / assignments) * 100 if assignments > 0 else 0

                    variant_result = {
                        "variant_id": str(variant.id),
                        "variant_name": variant.name,
                        "is_control": variant.is_control,
                        "assignments": assignments,
                        "conversions": conversions,
                        "conversion_rate": rate,
                    }

                    metric_result["variants"].append(variant_result)

                date_results["metrics"].append(metric_result)

            results.append(date_results)

        return results

    @staticmethod
    def _daily_mean_entry(
        variant: Any, arm: Any, day: int, conversions: int
    ) -> Dict[str, Any]:
        """One variant's day of a mean metric's series, from its
        ``DailyMeanArm`` (``get_daily_results`` defines each number)."""
        assignments = arm.assigned[day]
        assigned_so_far = sum(arm.assigned[: day + 1])
        increase = arm.totals[day] - (arm.totals[day - 1] if day else 0.0)
        return {
            "variant_id": str(variant.id),
            "variant_name": variant.name,
            "is_control": variant.is_control,
            "assignments": assignments,
            "conversions": conversions,
            "conversion_rate": (
                (conversions / assignments) * 100 if assignments > 0 else 0
            ),
            "mean": increase / assignments if assignments > 0 else 0.0,
            "cumulative_mean": (
                arm.totals[day] / assigned_so_far if assigned_so_far > 0 else 0.0
            ),
        }

    def _find_best_variant(
        self,
        variant_results: List[Dict[str, Any]],
        lower_is_better: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """
        Find the best performing variant from a list of variant results.

        Args:
            variant_results: List of variant result dictionaries
            lower_is_better: the metric's direction; when true the best is
                the significant variant with the lowest rate below the
                control's, otherwise the highest above it.

        Returns:
            Dictionary containing best variant info or None if no clear winner
        """
        # Find control variant
        control = next((v for v in variant_results if v["is_control"]), None)
        if not control:
            return None

        # Find variants with significant improvement over control, in the
        # metric's direction
        significant_variants = [
            v
            for v in variant_results
            if not v["is_control"]
            and v["is_significant"]
            and (
                v["relative_improvement"] < 0
                if lower_is_better
                else v["relative_improvement"] > 0
            )
        ]

        if not significant_variants:
            return None

        # The best rate: the lowest when lower is better, else the highest
        pick = min if lower_is_better else max
        best_variant = pick(significant_variants, key=lambda v: v["conversion_rate"])

        return {
            "variant_id": best_variant["variant_id"],
            "variant_name": best_variant["variant_name"],
            "improvement": best_variant["relative_improvement"],
            "conversion_rate": best_variant["conversion_rate"],
            "p_value": best_variant["p_value"],
        }

    # -----------------------------------------------------------------------
    # EP-035 Batch 2: Bayesian Analysis Helper
    # -----------------------------------------------------------------------

    @staticmethod
    def is_bayesian_enabled(experiment: Experiment) -> bool:
        """True when the experiment opted into Bayesian analysis and has a config."""
        return bool(
            getattr(experiment, "bayesian_enabled", False)
            and getattr(experiment, "bayesian_config", None)
        )

    @staticmethod
    def _bayesian_primary_metric(experiment: Experiment) -> Optional[Metric]:
        """The metric the Bayesian analysis reads: the one ``GET /results``
        lists first (:meth:`lead_metric`)."""
        return AnalysisService.lead_metric(experiment)

    def _bayesian_observations(
        self, experiment: Experiment
    ) -> Dict[str, Dict[str, int]]:
        """Per-variant ``{conversions, total}`` for the primary metric."""
        primary_metric = self._bayesian_primary_metric(experiment)
        metrics_data: Dict[str, Dict[str, int]] = {}
        for variant in experiment.variants:
            vid = str(variant.id)
            total = self._population_count(experiment, variant.id)
            if primary_metric:
                convs = count_converting_users(
                    self.db, experiment.id, variant.id, metric_events(primary_metric)
                )
            else:
                convs = 0
            metrics_data[vid] = {"conversions": convs, "total": total}
        return metrics_data

    @one_population()
    def compute_bayesian_results(
        self,
        experiment: Experiment,
        as_of: Optional[datetime] = None,
    ) -> BayesianResultsResponse:
        """Read the primary-metric counts and run the Bayesian analysis.

        A conversion metric is analysed by its conversion rate
        (``_compute_bayesian_results``); a revenue, count, duration or custom
        metric by its mean per assigned user, on the values ``/results``
        reads for it (``_compute_bayesian_mean_results``).

        Also records ``experiment.bayesian_decision`` (flushed, not
        committed) when there is a decision.  The decision is a
        recommendation: nothing stops the experiment on it.

        Args:
            experiment: Experiment ORM object with variants and metrics loaded.
            as_of: Analysis time used for the reproducibility bucket
                (defaults to now, UTC).
        """
        # The lead is classified before its events are read: a ratio is read
        # with its own statistics (#2599), and any other kind that is neither
        # a mean nor a proportion is refused (MetricKindRefused).
        metric = self._bayesian_primary_metric(experiment)
        if metric is not None and analysis_kind(metric) == RATIO:
            bayesian_response = self._compute_bayesian_ratio_results(
                experiment, metric, as_of=as_of
            )
        else:
            as_mean = metric is not None and analysed_as_mean(metric)
            metrics_data = self._bayesian_observations(experiment)
            if as_mean:
                bayesian_response = self._compute_bayesian_mean_results(
                    experiment, metric, metrics_data, as_of=as_of
                )
            else:
                bayesian_response = self._compute_bayesian_results(
                    experiment, metrics_data, as_of=as_of
                )

        # Persist the decision back to the experiment record
        if bayesian_response.decision is not None:
            experiment.bayesian_decision = bayesian_response.decision.value
            self.db.add(experiment)
            self.db.flush()

        return bayesian_response

    def _compute_bayesian_results(
        self,
        experiment: Experiment,
        metrics_data: Dict[str, Dict[str, int]],
        as_of: Optional[datetime] = None,
        n_samples: int = BAYESIAN_N_SAMPLES,
    ) -> BayesianResultsResponse:
        """Compute Bayesian inference results for all variants.

        The Monte Carlo seed is ``derive_seed(experiment.id, as_of day,
        n_samples)`` so repeated calls on the same day return identical
        posterior summaries; the seed is echoed in the response.

        Args:
            experiment: Experiment ORM object with bayesian_config populated.
            metrics_data: Mapping of variant_id (str) ->
                {'conversions': int, 'total': int}.
            as_of: Analysis time for the reproducibility bucket (default now).
            n_samples: Monte Carlo samples per variant.

        Returns:
            BayesianResultsResponse with posterior distributions, PtBB,
            expected loss, a BayesianDecision and its ``decision_reason``
            (``too_little_data`` while a variant is under the minimum,
            ``bayesian_service.MIN_OUTCOME_COUNT``), and seed provenance.
        """
        service = BayesianService(self._bayesian_config(experiment))

        # Build ordered list of variant observations matching experiment.variants order
        variant_observations = []
        variant_keys = []
        for variant in experiment.variants:
            vid = str(variant.id)
            obs = metrics_data.get(vid, {"conversions": 0, "total": 0})
            variant_observations.append(obs)
            variant_keys.append(variant.name)

        # Deterministic seed: same experiment + same UTC day + same n_samples
        # → byte-identical Monte Carlo draws.
        seed = derive_seed(experiment.id, as_of_bucket(as_of), n_samples)

        # Run full Bayesian analysis, in the primary metric's direction
        metric = self._bayesian_primary_metric(experiment)
        analysis = service.analyze(
            variant_observations,
            n_samples=n_samples,
            seed=seed,
            lower_is_better=metric_lower_is_better(metric),
        )

        posteriors = analysis["posteriors"]
        credible_intervals = analysis["credible_intervals"]
        ptbb = analysis["probability_to_be_best"]
        losses = analysis["expected_loss"]
        decision: BayesianDecision = analysis["decision"]

        # Build per-variant results
        variant_results: List[BayesianVariantResult] = []
        for i, (variant, posterior, ci, p, loss) in enumerate(
            zip(experiment.variants, posteriors, credible_intervals, ptbb, losses)
        ):
            alpha = float(posterior["alpha"])
            beta_val = float(posterior["beta"])
            mean = alpha / (alpha + beta_val)

            posterior_result = BayesianPosteriorResult(
                family="beta",
                alpha=alpha,
                beta=beta_val,
                mean=mean,
                credible_interval_lower=float(ci[0]),
                credible_interval_upper=float(ci[1]),
            )

            variant_results.append(
                BayesianVariantResult(
                    variant_key=variant.name,
                    posterior=posterior_result,
                    probability_to_be_best=float(p),
                    expected_loss=float(loss),
                )
            )

        return BayesianResultsResponse(
            is_enabled=True,
            metric_id=metric.id if metric is not None else None,
            analysis="proportion",
            decision=decision,
            decision_reason=analysis["decision_reason"],
            variant_results=variant_results,
            seed=seed,
            n_samples=int(n_samples),
            engine_version=ENGINE_VERSION,
        )

    @staticmethod
    def _bayesian_config(experiment: Experiment) -> BayesianConfig:
        """The experiment's stored ``bayesian_config``; the defaults when it
        is missing or does not validate."""
        raw_config = experiment.bayesian_config or {}
        if isinstance(raw_config, str):
            raw_config = json.loads(raw_config)
        try:
            return BayesianConfig(**raw_config)
        except Exception:
            return BayesianConfig()

    def _compute_bayesian_mean_results(
        self,
        experiment: Experiment,
        metric: Metric,
        metrics_data: Dict[str, Dict[str, int]],
        as_of: Optional[datetime] = None,
        n_samples: int = BAYESIAN_N_SAMPLES,
    ) -> BayesianResultsResponse:
        """The Bayesian analysis of a revenue, count, duration or custom
        metric: each variant's mean per assigned user.

        Each variant's values are read by ``prepare_mean_arms`` through this
        service, as ``/results`` reads them, for the users counted in
        *metrics_data* (``_bayesian_observations``), and analysed by
        ``BayesianService.analyze_means``: a Student-t posterior per variant,
        with ``loss_threshold`` and ``rope`` fractions of the control's mean.
        ``winsorization`` is what winsorization did to those values (None
        when the experiment does not store the method).
        The seed is ``_compute_bayesian_results``' rule.  With no control
        variant there is no mean to measure the thresholds by, and, as while a
        variant has fewer than 2 users, ``variant_results`` is empty and
        ``decision`` None.
        """
        response = {
            "is_enabled": True,
            "metric_id": metric.id,
            "analysis": "mean",
        }
        if not any(v.is_control for v in experiment.variants):
            return BayesianResultsResponse(
                **response,
                winsorization=winsorization_dict(
                    winsorization_without_arms(experiment)
                ),
            )
        rows = [
            {
                "variant_id": variant.id,
                "variant_name": variant.name,
                "is_control": variant.is_control,
                "sample_size": metrics_data.get(str(variant.id), {}).get("total", 0),
                "conversions": metrics_data.get(str(variant.id), {}).get(
                    "conversions", 0
                ),
            }
            for variant in experiment.variants
        ]
        prepared = prepare_mean_arms(self, experiment, metric, rows)
        analysis = BayesianService(self._bayesian_config(experiment)).analyze_means(
            prepared,
            n_samples=n_samples,
            seed=derive_seed(experiment.id, as_of_bucket(as_of), n_samples),
            lower_is_better=metric_lower_is_better(metric),
        )
        variant_results = [
            BayesianVariantResult(
                variant_key=variant.name,
                posterior=BayesianPosteriorResult(
                    family="student_t",
                    alpha=None,
                    beta=None,
                    mean=float(posterior["mu"]),
                    credible_interval_lower=float(ci[0]),
                    credible_interval_upper=float(ci[1]),
                ),
                probability_to_be_best=float(p),
                expected_loss=float(loss),
            )
            for variant, posterior, ci, p, loss in zip(
                experiment.variants,
                analysis["posteriors"],
                analysis["credible_intervals"],
                analysis["probability_to_be_best"],
                analysis["expected_loss"],
            )
        ]
        return BayesianResultsResponse(
            **response,
            winsorization=winsorization_dict(prepared.winsorization),
            decision=analysis["decision"],
            decision_reason=analysis["decision_reason"],
            variant_results=variant_results,
            seed=analysis["seed"],
            n_samples=analysis["n_samples"],
            engine_version=ENGINE_VERSION,
        )

    def _compute_bayesian_ratio_results(
        self,
        experiment: Experiment,
        metric: Metric,
        as_of: Optional[datetime] = None,
        n_samples: int = BAYESIAN_N_SAMPLES,
    ) -> BayesianResultsResponse:
        """The Bayesian analysis of a ratio metric (#2599): each variant's
        ratio of totals, its posterior Normal(``R``, ``se**2``) with ``se``
        the per-arm delta-method standard error, from the totals ``/results``
        reads (``_ratio_arms``), by ``BayesianService.analyze_ratios``. The
        loss threshold and the ROPE are fractions of the control's ratio. The
        seed is ``_compute_bayesian_results``' rule. With no control variant,
        or while a variant has no standard error (fewer than 2 users, or a
        denominator total of 0) or a standard error of 0 (no spread),
        ``variant_results`` is empty and ``decision`` None."""
        response = {"is_enabled": True, "metric_id": metric.id, "analysis": "ratio"}
        if not any(v.is_control for v in experiment.variants):
            return BayesianResultsResponse(**response)
        prepared = self._ratio_arms(
            experiment, metric, as_of or datetime.now(timezone.utc)
        )
        analysis = BayesianService(self._bayesian_config(experiment)).analyze_ratios(
            arm_estimates(prepared),
            [arm.variant.is_control for arm in prepared.arms],
            n_samples=n_samples,
            seed=derive_seed(experiment.id, as_of_bucket(as_of), n_samples),
            lower_is_better=metric_lower_is_better(metric),
        )
        variant_results = [
            BayesianVariantResult(
                variant_key=variant.name,
                posterior=BayesianPosteriorResult(
                    family="normal",
                    alpha=None,
                    beta=None,
                    mean=float(posterior["mu"]),
                    credible_interval_lower=float(ci[0]),
                    credible_interval_upper=float(ci[1]),
                ),
                probability_to_be_best=float(p),
                expected_loss=float(loss),
            )
            for variant, posterior, ci, p, loss in zip(
                experiment.variants,
                analysis["posteriors"],
                analysis["credible_intervals"],
                analysis["probability_to_be_best"],
                analysis["expected_loss"],
            )
        ]
        return BayesianResultsResponse(
            **response,
            decision=analysis["decision"],
            decision_reason=analysis["decision_reason"],
            variant_results=variant_results,
            seed=analysis["seed"],
            n_samples=analysis["n_samples"],
            engine_version=ENGINE_VERSION,
        )

    # -----------------------------------------------------------------------
    # EP-016 Statistical Helper Methods
    # -----------------------------------------------------------------------

    _effect_size_label = staticmethod(effect_size_label)

    def select_statistical_test(
        self,
        metric_type: str,
        control_size: int,
        treatment_size: int,
    ) -> str:
        """Select the most appropriate statistical test.

        Returns 'fisher_exact' for small samples (n < 30), 'z_test' for
        conversion metrics with large samples, and 'welch_t_test' for
        continuous metrics (revenue, duration, count, custom).  The type is
        classified first (``metric_kinds.kind_of_type``): any kind but a
        proportion or a mean raises ``MetricKindRefused``, whatever the size.
        """
        kind = kind_of_type(metric_type)
        if kind not in (PROPORTION, MEAN):
            raise MetricKindRefused(kind)
        if min(control_size, treatment_size) < 30:
            return "fisher_exact"
        if kind == PROPORTION:
            return "z_test"
        return "welch_t_test"

    def z_test_proportions(
        self,
        control_conversions: int,
        control_size: int,
        treatment_conversions: int,
        treatment_size: int,
    ) -> float:
        """Two-proportion z-test (pooled). Returns the two-tailed p-value.

        Formula:
            pooled_p = (x_c + x_t) / (n_c + n_t)
            se = sqrt(pooled_p * (1 - pooled_p) * (1/n_c + 1/n_t))
            z = (p_t - p_c) / se
            p = 2 * (1 - Phi(|z|))
        """
        if control_size <= 0 or treatment_size <= 0:
            return 1.0

        p_c = control_conversions / control_size
        p_t = treatment_conversions / treatment_size
        total = control_size + treatment_size
        pooled_p = (control_conversions + treatment_conversions) / total

        se = math.sqrt(
            pooled_p * (1.0 - pooled_p) * (1.0 / control_size + 1.0 / treatment_size)
        )
        if se == 0.0:
            return 1.0

        z = (p_t - p_c) / se
        p_value = 2.0 * (1.0 - float(stats.norm.cdf(abs(z))))
        return min(1.0, max(0.0, p_value))

    def welch_t_test(
        self,
        control_values: List[float],
        treatment_values: List[float],
    ) -> float:
        """Welch's t-test for two independent groups (unequal variances).

        Returns the two-tailed p-value. Returns NaN when the within-group
        variance is zero (identical data), which callers should handle.
        """
        result = stats.ttest_ind(control_values, treatment_values, equal_var=False)
        return float(result.pvalue)

    def cohens_h(
        self,
        p1: float,
        p2: float,
    ) -> Tuple[float, str]:
        """Cohen's h effect size for two proportions.

        h = 2 * arcsin(sqrt(p2)) - 2 * arcsin(sqrt(p1))

        Positive h means p2 > p1 (treatment outperforms control when called
        as cohens_h(p_control, p_treatment)).

        Labels (EP-016): negligible < 0.2, small < 0.5, medium < 0.8, large >= 0.8
        """
        phi1 = 2.0 * math.asin(math.sqrt(max(0.0, min(1.0, p1))))
        phi2 = 2.0 * math.asin(math.sqrt(max(0.0, min(1.0, p2))))
        h = phi2 - phi1
        label = self._effect_size_label(abs(h))
        return (h, label)

    def cohens_d(
        self,
        control_values: List[float],
        treatment_values: List[float],
    ) -> Tuple[float, str]:
        """Cohen's d effect size for two groups of continuous measurements.

        d = (mean_treatment - mean_control) / pooled_std
        pooled_std = sqrt((std_c^2 + std_t^2) / 2)

        When pooled_std == 0 (constant data in both groups), d is set to
        +inf / -inf based on the direction of the mean difference (or 0.0
        when both means are equal).

        Labels (EP-016): negligible < 0.2, small < 0.5, medium < 0.8, large >= 0.8
        """
        arr_c = np.array(control_values, dtype=float)
        arr_t = np.array(treatment_values, dtype=float)

        mean_c = float(np.mean(arr_c))
        mean_t = float(np.mean(arr_t))

        std_c = float(np.std(arr_c, ddof=1)) if len(arr_c) > 1 else 0.0
        std_t = float(np.std(arr_t, ddof=1)) if len(arr_t) > 1 else 0.0

        pooled_std = math.sqrt((std_c**2 + std_t**2) / 2.0)

        if pooled_std == 0.0:
            if mean_t > mean_c:
                d = float("inf")
            elif mean_t < mean_c:
                d = float("-inf")
            else:
                d = 0.0
        else:
            d = (mean_t - mean_c) / pooled_std

        label = self._effect_size_label(abs(d))
        return (d, label)

    def wilson_confidence_interval(
        self,
        successes: int,
        total: int,
        confidence_level: float = 0.95,
    ) -> Tuple[float, float]:
        """Wilson score confidence interval for a proportion.

        Preferred over the normal approximation because it stays within
        [0, 1] and has better coverage for extreme proportions (p near 0 or 1).

        Returns (lower, upper) both clamped to [0, 1].
        """
        if total <= 0:
            return (0.0, 1.0)

        z = float(stats.norm.ppf((1.0 + confidence_level) / 2.0))
        z2 = z * z
        n = float(total)
        p_hat = successes / n

        center = (p_hat + z2 / (2.0 * n)) / (1.0 + z2 / n)
        margin = (
            z
            * math.sqrt(p_hat * (1.0 - p_hat) / n + z2 / (4.0 * n * n))
            / (1.0 + z2 / n)
        )

        lower = max(0.0, center - margin)
        upper = min(1.0, center + margin)
        return (lower, upper)

    def apply_bonferroni_correction(
        self,
        p_value: float,
        n_tests: int,
    ) -> float:
        """Apply Bonferroni correction to a p-value.

        Corrected p = min(p * n_tests, 1.0).  Controls the family-wise
        error rate (FWER) for multiple comparisons.
        """
        return min(p_value * n_tests, 1.0)

    def calculate_required_sample_size(
        self,
        baseline_rate: float,
        minimum_detectable_effect: float,
        alpha: float = 0.05,
        power: float = 0.80,
    ) -> int:
        """Calculate the required sample size per variant (two-proportion z-test).

        Uses the two-sided formula from EP-016:
            n = (z_alpha * sqrt(2*p_bar*(1-p_bar)) + z_beta * sqrt(p1*(1-p1) + p2*(1-p2)))^2
                / (p2 - p1)^2

        Args:
            baseline_rate: Control group conversion rate (p1).
            minimum_detectable_effect: Absolute change in proportion (p2 = p1 + mde).
            alpha: Type I error rate (1 - confidence_level).
            power: Desired statistical power (1 - beta).

        Returns:
            Minimum observations per variant, rounded up to the nearest integer.
        """
        p1 = baseline_rate
        p2 = p1 + minimum_detectable_effect
        p2 = min(max(p2, 1e-9), 1.0 - 1e-9)

        p_bar = (p1 + p2) / 2.0

        z_alpha = float(stats.norm.ppf(1.0 - alpha / 2.0))
        z_beta = float(stats.norm.ppf(power))

        numerator = (
            z_alpha * math.sqrt(2.0 * p_bar * (1.0 - p_bar))
            + z_beta * math.sqrt(p1 * (1.0 - p1) + p2 * (1.0 - p2))
        ) ** 2
        denominator = (p2 - p1) ** 2

        if denominator == 0.0:
            return 1

        n = math.ceil(numerator / denominator)
        return max(1, n)

    def get_segmented_results(
        self,
        experiment_id: Union[str, UUID],
        segment_by: str,
        metric_id: Optional[Union[str, UUID]] = None,
    ) -> Dict[str, Any]:
        """
        Get experiment results segmented by a specific property.

        The rows come from ``segment_breakdown.segment_rows``, as in
        ``/results?breakdown=``: every assigned user in exactly one segment
        (``unknown`` and ``other`` included), with each metric's converting
        users, so per variant and metric the rows add up to the headline.
        Each variant's ``conversion_rate`` is a percentage; no test is run.
        A revenue, count, duration or custom metric also carries ``analysis``
        ``"mean"``, and its variants ``mean``, the mean per assigned user of
        the segment's users from the values ``/results`` reads
        (``mean_arms.prepare_segment_mean_arms``), and ``winsorization``:
        capped at the experiment's cap when the experiment stores the method
        (None otherwise).  A conversion metric's entries keep exactly their
        keys.

        Args:
            experiment_id: ID of the experiment
            segment_by: Property to segment results by (e.g., 'country', 'device')
            metric_id: Optional ID of specific metric to analyze

        Returns:
            Dictionary containing segmented results
        """
        # Get experiment with variants and metrics
        experiment = (
            self.db.query(Experiment)
            .options(
                joinedload(Experiment.variants),
                joinedload(Experiment.metric_definitions),
            )
            .filter(Experiment.id == experiment_id)
            .first()
        )

        if not experiment:
            raise ValueError(f"Experiment {experiment_id} not found")

        # Filter metrics if metric_id is provided
        metrics = [
            m
            for m in experiment.metric_definitions
            if not metric_id or str(m.id) == str(metric_id)
        ]

        # A segment's rows count every assigned user (#2599).
        refuse_activation(experiment)

        if not metrics:
            return {"segments": []}

        # Every metric classified before any is read: a kind that is neither a
        # mean nor a proportion is refused (MetricKindRefused).
        means = [m for m in metrics if analysed_as_mean(m)]
        if means:
            rows = segment_rows(
                self.db,
                experiment.id,
                segment_by,
                [metric_events(m) for m in metrics],
                members=True,
            )
        else:
            rows = segment_rows(
                self.db, experiment.id, segment_by, [metric_events(m) for m in metrics]
            )
        # Each mean metric's mean per variant id, one dict per row, and its
        # winsorization (the experiment's cap, the same on every row).
        row_means: Dict[str, List[Dict[str, float]]] = {}
        row_winsorization: Dict[str, Optional[Dict[str, Any]]] = {}
        for metric in means:
            prepared = prepare_segment_mean_arms(
                self,
                experiment,
                metric,
                [
                    (
                        [
                            {
                                "variant_id": variant.id,
                                "variant_name": variant.name,
                                "is_control": bool(variant.is_control),
                                "sample_size": row.users.get(str(variant.id), 0),
                                "conversions": row.converters[
                                    metric_events(metric)
                                ].get(str(variant.id), 0),
                            }
                            for variant in experiment.variants
                        ],
                        row.members,
                    )
                    for row in rows
                ],
            )
            row_means[str(metric.id)] = [
                {
                    str(arm.variant.id): arm.mean
                    for arm in welch_arms(segment, SEGMENTED_MEAN_ALPHA)
                }
                for segment in prepared
            ]
            row_winsorization[str(metric.id)] = (
                winsorization_dict(prepared[0].winsorization) if prepared else None
            )

        segments = []
        for index, row in enumerate(rows):
            segment_result = {"segment_value": row.value, "metrics": []}

            for metric in metrics:
                mean_of = (
                    row_means[str(metric.id)][index]
                    if str(metric.id) in row_means
                    else None
                )
                metric_result = {
                    "metric_id": str(metric.id),
                    "metric_name": metric.name,
                    "variants": [],
                }
                if mean_of is not None:
                    metric_result["analysis"] = "mean"
                    metric_result["winsorization"] = row_winsorization[str(metric.id)]

                for variant in experiment.variants:
                    assignments = row.users.get(str(variant.id), 0)
                    conversions = row.converters[metric_events(metric)].get(
                        str(variant.id), 0
                    )

                    # Calculate conversion rate
                    rate = (conversions / assignments) * 100 if assignments > 0 else 0

                    variant_result = {
                        "variant_id": str(variant.id),
                        "variant_name": variant.name,
                        "is_control": variant.is_control,
                        "sample_size": assignments,
                        "conversions": conversions,
                        "conversion_rate": rate,
                    }
                    if mean_of is not None:
                        variant_result["mean"] = mean_of.get(str(variant.id), 0.0)

                    metric_result["variants"].append(variant_result)

                segment_result["metrics"].append(metric_result)

            segments.append(segment_result)

        return {"segments": segments}
