import React from 'react';
import { useCountedUsers } from '@/components/results/shared/countedUsers';
import { unknownValueText } from '@/types/experiments';
import {
  BayesianDecision,
  BayesianDecisionReason,
  BayesianResultsResponse,
} from '@/types/results';
import {
  formatAmount,
  isFiniteNumber,
  isKnownAnalysis,
  NOT_ENOUGH_DATA,
  unknownAnalysisLine,
} from '@/components/results/shared/resultFormat';
import { SRM_QUALIFIER } from '@/components/results/ResultsDashboard/SrmNotice';

interface BayesianPanelProps {
  bayesian: BayesianResultsResponse | null | undefined;
  /**
   * The experiment's own setting, when it could be read. With the setting on
   * and no Bayesian block, the panel says the analysis could not be computed
   * rather than showing nothing.
   */
  bayesianEnabled?: boolean;
  /** The server's sample-ratio warning: the Bayesian numbers share the split. */
  srmWarning?: boolean;
  /**
   * What the analysis compares, when that is not the primary metric's own
   * value: for a primary analysed as a mean (revenue, count, duration or
   * custom) by an older server that does not say `analysis`, the share of
   * users who sent its event.
   * Shown under the heading.
   */
  note?: React.ReactNode;
  /**
   * What the primary metric's mean is ("revenue per user"), when the analysis
   * compares means (`analysis: "mean"`): the posterior means, the intervals and
   * the expected losses are then amounts of it.
   */
  meanLabel?: string;
  /**
   * The experiment's status as the results carry it (`status`). On a
   * completed or archived experiment `CONTINUE` is not shown as "Continue":
   * the experiment takes no more users.
   */
  experimentStatus?: string;
}

/** Fixed copy for each decision the API can return; nothing else is shown. */
export const BAYESIAN_DECISION_LABELS: Record<BayesianDecision, string> = {
  CONTINUE: 'Continue',
  STOP_WINNER: 'Stop: a winner is clear',
  STOP_EQUIVALENT: 'Stop: the variants are equivalent',
  STOP_FUTILE: 'Stop: a meaningful difference is unlikely',
};

/**
 * `CONTINUE` on a completed or archived experiment (#2696). The decision is
 * the API's, unchanged: no stopping rule was met. It cannot mean "keep
 * collecting data" once the experiment has ended, so the label says that, in
 * the words the summary uses for an ended experiment.
 */
export const BAYESIAN_CONTINUE_ENDED = 'No stopping rule met, and this experiment has ended';

/** Completed or archived: the statuses the results treat as ended. */
function hasEnded(status: string | null | undefined): boolean {
  const s = (status ?? '').toLowerCase();
  return s === 'completed' || s === 'archived';
}

export const BAYESIAN_UNAVAILABLE =
  'Bayesian analysis is on for this experiment, but it could not be computed for these results.';
export const BAYESIAN_NO_DATA = 'The Bayesian analysis has no data yet.';
/** Shown for `decision_reason: "control_mean_zero"`. */
export const BAYESIAN_CONTROL_MEAN_ZERO =
  "No stopping decision can be reached while the control's mean is 0: the loss threshold " +
  'and the equivalence range are fractions of it.';
/**
 * Shown for `decision_reason: "too_little_data"` (#2719). Worded to hold on an
 * ended experiment too, and to name the minimum, not the chance to be best, as
 * what holds the decision back.
 */
export const BAYESIAN_TOO_LITTLE_DATA =
  'No stopping rule is applied while a variant has fewer than 10 users who converted or ' +
  'fewer than 10 who did not, so neither a winner nor equivalence is declared, whatever ' +
  'the chance to be best.';

/** Fixed copy for each `decision_reason` the API can send; any other shows nothing. */
export const BAYESIAN_DECISION_REASONS: Record<BayesianDecisionReason, string> = {
  control_mean_zero: BAYESIAN_CONTROL_MEAN_ZERO,
  too_little_data: BAYESIAN_TOO_LITTLE_DATA,
};

function reasonLine(reason: string | null | undefined): string | null {
  if (reason && Object.prototype.hasOwnProperty.call(BAYESIAN_DECISION_REASONS, reason)) {
    return BAYESIAN_DECISION_REASONS[reason as BayesianDecisionReason];
  }
  return null;
}

function decisionLabel(
  decision: BayesianDecision | null | undefined,
  status: string | null | undefined,
): string {
  if (decision === 'CONTINUE' && hasEnded(status)) return BAYESIAN_CONTINUE_ENDED;
  if (decision && Object.prototype.hasOwnProperty.call(BAYESIAN_DECISION_LABELS, decision)) {
    return BAYESIAN_DECISION_LABELS[decision];
  }
  return decision ? unknownValueText('decision') : 'No decision';
}

/** A probability: "> 99.9%" and "< 0.1%" at the ends, so a Monte Carlo 1 or 0 is not overstated. */
export function formatProbability(p: number | null | undefined): string {
  if (!isFiniteNumber(p)) return NOT_ENOUGH_DATA;
  if (p >= 0.999) return '> 99.9%';
  if (p <= 0.001) return '< 0.1%';
  return `${(p * 100).toFixed(1)}%`;
}

/** A rate (posterior mean or interval bound) as a percentage. */
function formatRate(v: number | null | undefined): string {
  return isFiniteNumber(v) ? `${(v * 100).toFixed(1)}%` : NOT_ENOUGH_DATA;
}

/** A mean per user (posterior mean or interval bound) as an amount. */
function formatMean(v: number | null | undefined): string {
  return isFiniteNumber(v) ? formatAmount(v) : NOT_ENOUGH_DATA;
}

/** Expected loss, in the metric's own units: a rate, or an amount for a mean. */
export function formatLoss(v: number | null | undefined): string {
  if (!isFiniteNumber(v)) return NOT_ENOUGH_DATA;
  if (v === 0) return '0';
  if (Math.abs(v) < 0.0001) return '< 0.0001';
  return String(Number(v.toPrecision(2)));
}

function formatInterval(
  lower: number | undefined,
  upper: number | undefined,
  format: (v: number) => string,
): string {
  if (!isFiniteNumber(lower) || !isFiniteNumber(upper)) return NOT_ENOUGH_DATA;
  return `${format(lower)} – ${format(upper)}`;
}

/**
 * The Bayesian analysis of the primary metric, at the end of the Overview tab.
 *
 * - `bayesian.is_enabled`: the decision and a row per variant. On a
 *   completed or archived experiment, `CONTINUE` reads
 *   `BAYESIAN_CONTINUE_ENDED`; the other decisions keep their labels. A
 *   `decision_reason` the API can send adds its line under the decision
 *   (`BAYESIAN_DECISION_REASONS`), whatever the status; any other adds none.
 * - enabled with no variant rows: says there is no data yet.
 * - no block (or not enabled) while the experiment has Bayesian on: a muted
 *   line saying it could not be computed.
 * - neither: nothing.
 *
 * A conversion's posterior means and intervals are rates, shown as
 * percentages. A mean metric's (`analysis: "mean"`) are amounts per user, and
 * a line under the heading names what is compared. Any other analysis (a
 * ratio's) is shown read-only: the heading and one line, no numbers.
 */
export function BayesianPanel({
  bayesian,
  bayesianEnabled,
  srmWarning,
  note,
  meanLabel,
  experimentStatus,
}: BayesianPanelProps) {
  const users = useCountedUsers();
  if (!bayesian?.is_enabled) {
    if (bayesianEnabled === true) {
      return (
        <p className="text-sm text-slate-500" data-testid="bayesian-unavailable">
          {BAYESIAN_UNAVAILABLE}
        </p>
      );
    }
    return null;
  }

  // An analysis this dashboard does not know (a ratio, #2599): one read-only
  // line, never its numbers as rates or amounts.
  if (!isKnownAnalysis(bayesian)) {
    return (
      <section aria-labelledby="bayesian-heading" data-testid="bayesian-panel" className="space-y-3">
        <h3 id="bayesian-heading" className="text-base font-semibold text-slate-800">
          Bayesian analysis (primary metric)
        </h3>
        <p className="text-sm text-slate-600" data-testid="bayesian-unknown-analysis">
          {unknownAnalysisLine(bayesian)}
        </p>
      </section>
    );
  }

  const rows = bayesian.variant_results ?? [];
  const asMean = bayesian.analysis === 'mean';
  const formatValue = asMean ? formatMean : formatRate;
  const reason = reasonLine(bayesian.decision_reason);
  return (
    <section aria-labelledby="bayesian-heading" data-testid="bayesian-panel" className="space-y-3">
      <div className="flex flex-wrap items-center gap-3">
        <h3 id="bayesian-heading" className="text-base font-semibold text-slate-800">
          Bayesian analysis (primary metric)
        </h3>
        <span
          className="inline-flex px-2.5 py-0.5 rounded-full text-xs font-medium bg-slate-100 text-slate-800"
          data-testid="bayesian-decision"
        >
          Decision: {decisionLabel(bayesian.decision, experimentStatus)}
        </span>
      </div>
      {asMean && (
        <p className="text-sm text-slate-600" data-testid="bayesian-analysis-line">
          Compares {meanLabel ?? 'mean per user'} over every {users} user (0 for a user with
          none). The posterior mean, the credible interval and the expected loss are amounts.
        </p>
      )}
      {note && !asMean && (
        <p className="text-sm text-slate-600" data-testid="bayesian-share-note">
          {note}
        </p>
      )}
      {reason && (
        <p className="text-sm text-slate-600" data-testid="bayesian-decision-reason">
          {reason}
        </p>
      )}
      {srmWarning && (
        <p className="text-sm font-medium text-amber-900" data-testid="bayesian-srm-qualifier">
          <span aria-hidden="true">⚠ </span>
          {SRM_QUALIFIER}
        </p>
      )}
      {rows.length === 0 ? (
        <p className="text-sm text-slate-500" data-testid="bayesian-no-data">
          {BAYESIAN_NO_DATA}
        </p>
      ) : (
        <div
          tabIndex={0}
          role="group"
          aria-label="Bayesian results by variant"
          className="overflow-x-auto rounded focus:outline-none focus:ring-2 focus:ring-blue-600"
        >
          <table className="min-w-full text-sm" data-testid="bayesian-table">
            <thead>
              <tr className="text-left text-slate-600 border-b border-slate-200">
                <th scope="col" className="py-2 pr-4 font-medium">Variant</th>
                <th scope="col" className="py-2 pr-4 font-medium">Chance to be best</th>
                <th scope="col" className="py-2 pr-4 font-medium">Expected loss</th>
                <th scope="col" className="py-2 pr-4 font-medium">Posterior mean</th>
                <th scope="col" className="py-2 pr-4 font-medium">Credible interval</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r, i) => (
                <tr
                  key={`${r.variant_key}-${i}`}
                  className="border-b border-slate-100"
                  data-testid="bayesian-row"
                >
                  <th scope="row" className="py-2 pr-4 font-medium text-slate-800 text-left">
                    {r.variant_key}
                  </th>
                  <td className="py-2 pr-4" data-testid="bayesian-prob-best">
                    {formatProbability(r.probability_to_be_best)}
                  </td>
                  <td className="py-2 pr-4" data-testid="bayesian-expected-loss">
                    {formatLoss(r.expected_loss)}
                  </td>
                  <td className="py-2 pr-4" data-testid="bayesian-mean">
                    {formatValue(r.posterior?.mean)}
                  </td>
                  <td className="py-2 pr-4" data-testid="bayesian-interval">
                    {formatInterval(
                      r.posterior?.credible_interval_lower,
                      r.posterior?.credible_interval_upper,
                      formatValue
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {isFiniteNumber(bayesian.n_samples) && (
        <p className="text-xs text-slate-500" data-testid="bayesian-provenance">
          Estimated from {bayesian.n_samples.toLocaleString('en-US')} simulated draws per variant
          {bayesian.engine_version ? `, statistics engine ${bayesian.engine_version}` : ''}. This
          is a second analysis of the primary metric; it does not change the recommendation above.
        </p>
      )}
    </section>
  );
}
