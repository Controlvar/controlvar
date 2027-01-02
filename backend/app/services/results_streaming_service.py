"""
Results Streaming Service for EP-058: Real-time WebSocket Streaming Results.

Computes live experiment result snapshots for broadcasting to WebSocket subscribers.
"""

import functools
import logging
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from backend.app.core.scheduler_tick import run_in_worker
from backend.app.services.analysis_service import days_run
from backend.app.services.event_matching import (
    activated_counts,
    activation_event,
    one_population,
)
from backend.app.services.mean_arms import (
    prepare_mean_arms,
    welch_arms,
    winsorization_dict,
    winsorization_without_arms,
)
from backend.app.services.metric_kinds import MetricKindRefused, analysed_as_mean

logger = logging.getLogger(__name__)

#: The level of each arm's interval in a mean metric's live comparison; the
#: snapshot reports no interval, and the p-values do not depend on it.
LIVE_ALPHA = 0.05


class ResultsStreamingService:
    """
    Computes live results snapshots for broadcasting to WebSocket subscribers.

    Uses a db_session_factory (callable returning a Session) so that each
    snapshot computation gets a fresh, short-lived DB session.
    """

    def __init__(self, db_session_factory: Callable) -> None:
        self._db_factory = db_session_factory

    async def get_live_snapshot(self, experiment_id: str) -> dict:
        """
        Compute and return a live results snapshot for the given experiment.

        Returns a dict with the shape:
        {
            "event": "results_update",
            "experiment_id": str,
            "timestamp": ISO string,
            "status": "active" | "paused" | "completed" | "draft",
            "metric_name": str | null,
            "analysis": "proportion" | "mean",
            "winsorization": object | null,
            "variants": [
                {
                    "key": str,
                    "name": str,
                    "participant_count": int,
                    "conversion_count": int,
                    "conversion_rate": float,
                    "mean": float,             # only when analysis is "mean"
                    "relative_lift": float,
                    "p_value": float | null,
                    "is_control": bool
                }
            ],
            "total_participants": int,
            "days_running": int | null,
            "is_significant": bool
        }

        ``conversion_count`` and ``conversion_rate`` are always the users who
        sent the metric's event and their share.  For a conversion metric
        (``analysis`` ``"proportion"``) ``relative_lift`` and ``p_value`` are
        on that share, by a pooled two-proportion z-test.  For a revenue,
        count, duration or custom metric (``"mean"``) each variant's ``mean``
        is its mean per assigned user, from the values ``/results`` reads
        (``mean_arms.prepare_mean_arms``, the conversion window included), and
        ``relative_lift`` and ``p_value`` are on those means, by Welch's
        t-test (``mean_arms.welch_arms``).  Either test is unadjusted, and
        ``is_significant`` is a treatment's p-value below 0.05.
        ``winsorization`` is what winsorization did to those values, capped
        at the cap of the snapshot's own arms
        (``mean_arms.WinsorizationOutcome.as_dict``); null for a conversion
        metric and when the experiment does not store the method.

        With an activation event (#2599) every count and value is of the
        users who sent it, from their activation, as ``/results`` counts them.

        Returns a skeleton snapshot with 0 counts if the experiment is not found
        or if metrics data is unavailable.

        The session is opened, queried and closed in a worker thread
        (:meth:`_snapshot`); the event loop awaits the result. On the loop's
        own thread the first query's checkout, when every connection is held
        by a request waiting for the loop, would wait the whole pool timeout
        and stop the API answering anything for that long -- and an open
        results socket asks for a snapshot every
        ``RESULTS_STREAM_INTERVAL_SECONDS``.
        """
        now_iso = datetime.now(timezone.utc).isoformat()

        try:
            return await run_in_worker(
                functools.partial(self._snapshot, experiment_id, now_iso),
                label=f"results snapshot for experiment {experiment_id}",
            )
        except Exception as exc:
            logger.warning(
                "Failed to compute snapshot for experiment %s: %s",
                experiment_id,
                exc,
            )
            return self._error_snapshot(experiment_id, now_iso, str(exc))

    def _snapshot(self, experiment_id: str, now_iso: str) -> dict:
        """Open a session, compute the snapshot, close the session; in a worker."""
        db = self._db_factory()
        try:
            return self._compute_snapshot(experiment_id, db, now_iso)
        finally:
            db.close()

    @one_population()
    def _compute_snapshot(self, experiment_id: str, db: Any, now_iso: str) -> dict:
        """Internal method: queries DB and builds snapshot dict."""
        from sqlalchemy.orm import joinedload

        from backend.app.models.experiment import Experiment

        # Fetch experiment with variants
        experiment = (
            db.query(Experiment)
            .options(joinedload(Experiment.variants))
            .filter(Experiment.id == experiment_id)
            .first()
        )

        if experiment is None:
            return self._not_found_snapshot(experiment_id, now_iso)

        # Determine status string
        status_val = experiment.status
        if hasattr(status_val, "value"):
            status_str = status_val.value
        else:
            status_str = str(status_val)

        # The whole days from the start to now, or to the end date once it has
        # passed, as the results' summary.duration_days counts them: an ended
        # experiment stops counting at its end (#2627).  None without a start.
        days_running = days_run(experiment, datetime.now(timezone.utc))

        # Build variant results
        extras: Dict[str, Any] = {}
        metric_name, analysis, variants_data = self._compute_variant_results(
            experiment_id, experiment, db, extras
        )

        total_participants = sum(v["participant_count"] for v in variants_data)

        # Determine overall significance
        is_significant = any(
            v["p_value"] is not None and v["p_value"] < 0.05
            for v in variants_data
            if not v["is_control"]
        )

        return {
            "event": "results_update",
            "experiment_id": experiment_id,
            "timestamp": now_iso,
            "status": status_str,
            "metric_name": metric_name,
            "analysis": analysis,
            "winsorization": extras.get("winsorization"),
            "variants": variants_data,
            "total_participants": total_participants,
            "days_running": days_running,
            "is_significant": is_significant,
        }

    def _compute_variant_results(
        self,
        experiment_id: str,
        experiment: Any,
        db: Any,
        extras: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Optional[str], str, List[dict]]:
        """
        Query assignment and event counts per variant.

        Returns the metric's name (None with no metric), how it is compared
        (``"proportion"`` or ``"mean"``) and the variant result dicts.  When
        the count queries fail, a conversion metric's rows read 0 counts; a
        mean metric's values are still read, and a failure there makes the
        caller answer the error snapshot.  For a mean metric, ``extras``
        (when given) receives the snapshot's ``winsorization``.
        """
        from sqlalchemy import func

        variants = experiment.variants or []
        if not variants:
            return None, "proportion", []
        primary_metric = None

        # Try to pull per-variant counts from DB
        try:
            from backend.app.models.assignment import Assignment

            # Assignment counts per variant, or with an activation event the
            # activated users' (#2599).
            assignment_map: Dict[str, int]
            activation = activation_event(experiment)
            if activation is not None:
                assignment_map = activated_counts(db, experiment_id, activation)
            else:
                assignment_rows = (
                    db.query(
                        Assignment.variant_id, func.count(Assignment.id).label("cnt")
                    )
                    .filter(Assignment.experiment_id == experiment_id)
                    .group_by(Assignment.variant_id)
                    .all()
                )
                assignment_map = {
                    str(row.variant_id): int(row.cnt) for row in assignment_rows
                }

            # Conversion counts per variant, of the metric GET /results lists
            # first: the primary, else the first by name (#2383).
            from backend.app.services.analysis_service import AnalysisService

            primary_metric = AnalysisService.lead_metric(experiment)
            # Classified before its events are read: a kind this snapshot
            # compares neither as a mean nor as a proportion is refused
            # (MetricKindRefused), and answered as the error snapshot.
            analysed_as_mean(primary_metric)

            from backend.app.services.event_matching import (
                count_converting_users,
                metric_events,
            )

            # Converting users per variant, as /results counts them (#233):
            # a user with several conversion events counts once.
            events = metric_events(primary_metric)
            conversion_map: Dict[str, int] = (
                {}
                # No metric: the legacy events, which no activation event
                # applies to.
                if events is None and activation is not None
                else {
                    str(v.id): count_converting_users(db, experiment_id, v.id, events)
                    for v in variants
                }
            )

        except MetricKindRefused:
            raise
        except Exception as exc:
            logger.debug("Could not query assignments/events: %s", exc)
            assignment_map = {}
            conversion_map = {}

        metric_name = getattr(primary_metric, "name", None)
        if analysed_as_mean(primary_metric):
            rows, winsorization = self._mean_variant_results(
                experiment, primary_metric, db, assignment_map, conversion_map
            )
            if extras is not None:
                extras["winsorization"] = winsorization
            return metric_name, "mean", rows
        return (
            metric_name,
            "proportion",
            self._proportion_variant_results(variants, assignment_map, conversion_map),
        )

    @staticmethod
    def _mean_variant_results(
        experiment: Any,
        metric: Any,
        db: Any,
        assignment_map: Dict[str, int],
        conversion_map: Dict[str, int],
    ) -> Tuple[List[dict], Optional[Dict[str, Any]]]:
        """A revenue, count, duration or custom metric's variants: each one's
        mean per assigned user, and each treatment's ``relative_lift`` and
        ``p_value`` on the means by Welch's t-test (unadjusted); and the
        ``winsorization`` object of the values read (with no control, none
        is read and it says so; None when the experiment does not store the
        method)."""
        from backend.app.services.analysis_service import AnalysisService

        variants = experiment.variants
        counts = [
            {
                "variant_id": v.id,
                "variant_name": v.name,
                "is_control": bool(v.is_control),
                "sample_size": assignment_map.get(str(v.id), 0),
                "conversions": conversion_map.get(str(v.id), 0),
            }
            for v in variants
        ]
        if not any(row["is_control"] for row in counts):
            return [
                ResultsStreamingService._row(
                    v, row["sample_size"], row["conversions"], 0.0, None, mean=None
                )
                for v, row in zip(variants, counts)
            ], winsorization_dict(winsorization_without_arms(experiment))
        prepared = prepare_mean_arms(AnalysisService(db), experiment, metric, counts)
        arms = welch_arms(prepared, LIVE_ALPHA)
        control = next(arm for arm in arms if arm.variant.is_control)
        results: List[dict] = []
        for v, row, arm in zip(variants, counts, arms):
            if arm.variant.is_control or control.mean == 0:
                relative_lift = 0.0
            else:
                relative_lift = arm.difference / abs(control.mean)
            results.append(
                ResultsStreamingService._row(
                    v,
                    row["sample_size"],
                    row["conversions"],
                    relative_lift,
                    arm.p_value,
                    mean=arm.mean,
                )
            )
        return results, winsorization_dict(prepared.winsorization)

    @staticmethod
    def _row(
        variant: Any,
        participants: int,
        conversions: int,
        relative_lift: float,
        p_value: Optional[float],
        *,
        mean: Optional[float],
    ) -> dict:
        """One variant's entry of a mean metric's snapshot."""
        rate = conversions / participants if participants > 0 else 0.0
        return {
            "key": variant.name.lower().replace(" ", "_"),
            "name": variant.name,
            "participant_count": participants,
            "conversion_count": conversions,
            "conversion_rate": round(rate, 6),
            "mean": mean if mean is not None else 0.0,
            "relative_lift": round(relative_lift, 6),
            "p_value": p_value,
            "is_control": bool(variant.is_control),
        }

    def _proportion_variant_results(
        self,
        variants: List[Any],
        assignment_map: Dict[str, int],
        conversion_map: Dict[str, int],
    ) -> List[dict]:
        """A conversion metric's variants, on the share of users who sent the
        metric's event, with a pooled two-proportion z-test."""
        # Identify control variant for lift calculation
        control_rate: Optional[float] = None
        control_participants = 0
        control_conversions = 0
        for v in variants:
            if v.is_control:
                vid = str(v.id)
                control_participants = assignment_map.get(vid, 0)
                control_conversions = conversion_map.get(vid, 0)
                control_rate = (
                    control_conversions / control_participants
                    if control_participants > 0
                    else 0.0
                )
                break

        results: List[dict] = []
        for v in variants:
            vid = str(v.id)
            participants = assignment_map.get(vid, 0)
            conversions = conversion_map.get(vid, 0)
            rate = conversions / participants if participants > 0 else 0.0

            # Relative lift vs control
            if control_rate is not None and control_rate > 0 and not v.is_control:
                relative_lift = (rate - control_rate) / control_rate
            else:
                relative_lift = 0.0

            # Compute p-value using two-proportion z-test if we have data
            p_value: Optional[float] = None
            if not v.is_control and control_rate is not None:
                p_value = self._compute_p_value(
                    participants,
                    conversions,
                    control_participants,
                    control_conversions,
                )

            results.append(
                {
                    "key": v.name.lower().replace(" ", "_"),
                    "name": v.name,
                    "participant_count": participants,
                    "conversion_count": conversions,
                    "conversion_rate": round(rate, 6),
                    "relative_lift": round(relative_lift, 6),
                    "p_value": p_value,
                    "is_control": bool(v.is_control),
                }
            )

        return results

    def _compute_p_value(
        self,
        treatment_n: int,
        treatment_conv: int,
        control_n: int,
        control_conv: int,
    ) -> Optional[float]:
        """
        Compute a two-sided pooled two-proportion z-test p-value.

        The pooled rate is (x1 + x2) / (n1 + n2) and the standard error uses
        each arm's own n: sqrt(p (1 - p) (1/n1 + 1/n2)).  The arms need not be
        the same size (a bandit, a 90/10 split).

        Returns None if either arm is too small for meaningful inference (no
        control participants, fewer than 5 treatment participants) or if the
        pooled rate is 0 or 1.
        """
        try:
            import math

            if treatment_n < 5 or control_n < 1:
                return None

            p_pool = (treatment_conv + control_conv) / (treatment_n + control_n)
            if p_pool <= 0 or p_pool >= 1:
                return None

            se = math.sqrt(p_pool * (1 - p_pool) * (1 / treatment_n + 1 / control_n))
            if se == 0:
                return None

            treatment_rate = treatment_conv / treatment_n
            control_rate = control_conv / control_n
            z = abs(treatment_rate - control_rate) / se

            # Approximate two-sided p-value from z-score using erfc
            p_value = 2 * (1 - _norm_cdf(z))
            return round(p_value, 6)
        except Exception:
            return None

    def _not_found_snapshot(self, experiment_id: str, now_iso: str) -> dict:
        """Return a snapshot indicating the experiment was not found."""
        return {
            "event": "results_update",
            "experiment_id": experiment_id,
            "timestamp": now_iso,
            "status": "not_found",
            "variants": [],
            "total_participants": 0,
            "days_running": None,
            "is_significant": False,
            "error": f"Experiment {experiment_id} not found",
        }

    def _error_snapshot(self, experiment_id: str, now_iso: str, error_msg: str) -> dict:
        """Return a skeleton snapshot when an error occurs."""
        return {
            "event": "results_update",
            "experiment_id": experiment_id,
            "timestamp": now_iso,
            "status": "error",
            "variants": [],
            "total_participants": 0,
            "days_running": None,
            "is_significant": False,
            "error": error_msg,
        }

    async def compute_and_broadcast(
        self,
        manager: Any,
        experiment_id: str,
    ) -> None:
        """Compute a live snapshot and broadcast it to all subscribers."""
        snapshot = await self.get_live_snapshot(experiment_id)
        await manager.broadcast(experiment_id, snapshot)


def _norm_cdf(z: float) -> float:
    """Approximate normal CDF using math.erfc."""
    import math

    return 0.5 * math.erfc(-z / math.sqrt(2))
