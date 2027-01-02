import React from 'react';
import {
  CorrectionMethod,
  ExperimentResultsResponse,
  RecommendationAction,
  SampleSizeResult,
} from '@/types/results';
import { unknownValueText } from '@/types/experiments';
import { WinnerIndicator } from '@/components/results/shared/WinnerIndicator';
import { SRM_QUALIFIER } from './SrmNotice';
import { pct, PLANNED_SAMPLE_FOR_EFFECT } from './SampleSizeMeter';
import {
  comparisonsOf,
  correctionPhrase,
  describeSettings,
  formatConfidence,
  comparisonsDiffer,
  mostComparisons,
} from '@/components/results/shared/analysisSettings';
import {
  ImpactLine,
  NOT_ENOUGH_DATA,
  carriesImpact,
  formatAmount,
  impactLine,
  isFiniteNumber,
  showsAdjusted,
} from '@/components/results/shared/resultFormat';
import { LeadWithInterval } from '@/components/results/shared/IntervalText';
import { percentileOrdinal } from '@/components/results/MetricComparison/MetricComparisonTable';
import { windowSummaryLine } from '@/utils/conversionWindow';
import { DecisionCard } from './DecisionCard';
import { ActivationSummary } from './Activation';

interface ExperimentSummaryProps {
  experiment: ExperimentResultsResponse;
  /**
   * The experiment's stored settings, when they could be read. Only used to
   * say so when the results were computed with other ones.
   */
  stored?: { correction_method: CorrectionMethod; confidence_level: number } | null;
  /** Opens the Sample Size tab; the link to it is shown only when given. */
  onOpenSampleSize?: () => void;
  /**
   * The Sample Size tab's plan with the server's own inputs (none of the
   * user's changes on the tab). The Planned sample card reads it. Undefined
   * while it loads, null when it could not be loaded.
   */
  plannedSample?: SampleSizeResult | null;
  /**
   * Set when `experiment` is a saved segment's results (#1933). The card is
   * then labelled exploratory and shows no recommendation, winner or leading
   * variant: a decision is made on the results for all users.
   */
  segment?: SummarySegment;
  /**
   * The variants the experiment gives 0% of its traffic, by name (#2598): the
   * decision card says they keep it from being reached. Empty or absent when
   * none, or when the experiment could not be read.
   */
  zeroArms?: string[];
}

/** The saved segment a summary card shows results for (#1933). */
export interface SummarySegment {
  name: string;
  /**
   * True when the segment's own sample ratio check, the all-users check or
   * the whole experiment's check warns: the impact lines carry the qualifier.
   */
  srmWarning: boolean;
}

export const SEGMENT_PILL = 'Exploratory';
export const SEGMENT_NO_RECOMMENDATION =
  'No recommendation for a segment. Decide on the results for all users.';
export function segmentCardLine(name: string): string {
  return `Saved segment: ${name} · exploratory`;
}
export function segmentCorrectionLine(name: string): string {
  return `The correction covers the comparisons inside ${name}, not the choice of segment.`;
}

/**
 * The effect the Planned sample is planned for, and the baseline it starts
 * from (#1257): the effect saved with the experiment, or the 5% default when
 * none was. An API older than 0.34.3 sends no mde_source and planned for the
 * default. null while the plan loads or when it could not be loaded.
 */
export function plannedEffectSentence(
  plannedSample: SampleSizeResult | null | undefined
): string | null {
  if (!plannedSample) return null;
  const source = plannedSample.mde_source ?? 'default';
  const effect = pct(plannedSample.mde);
  const baseline =
    plannedSample.required_sample_size_per_variant !== null &&
    plannedSample.baseline_rate !== null
      ? plannedSample.baseline_source === 'observed'
        ? ` on the control's ${pct(plannedSample.baseline_rate)}`
        : ` on a ${pct(plannedSample.baseline_rate)} baseline`
      : '';
  if (source === 'experiment') {
    return `To detect a ${effect} lift${baseline}. The ${effect} was set when the experiment was created.`;
  }
  if (source === 'request') {
    return `To detect a ${effect} lift${baseline}.`;
  }
  return `To detect a ${effect} lift (the default: no effect was saved with this experiment)${baseline}.`;
}

/**
 * The Planned sample card: Reached only when the smallest variant has the
 * planned sample per variant (#1244). It never reads Reached without a plan,
 * so at no events, or while the plan loads, it cannot say so.
 */
export function plannedSampleStatus(plannedSample: SampleSizeResult | null | undefined): {
  value: string;
  detail: string | null;
  valueClass: string;
} {
  if (plannedSample === undefined) {
    return { value: 'Loading', detail: null, valueClass: 'text-slate-600' };
  }
  if (plannedSample === null) {
    return { value: 'Not known', detail: null, valueClass: 'text-slate-600' };
  }
  const current = plannedSample.current_sample_size_per_variant;
  const required = plannedSample.required_sample_size_per_variant;
  if (required === null) {
    return {
      value: 'Not yet',
      detail: `${current.toLocaleString()} per variant, no plan yet`,
      valueClass: 'text-amber-700',
    };
  }
  const detail = `${current.toLocaleString()} of ${required.toLocaleString()} per variant`;
  return plannedSample.is_adequate && current >= required
    ? { value: 'Reached', detail, valueClass: 'text-green-700' }
    : { value: 'Not yet', detail, valueClass: 'text-amber-700' };
}

const RECOMMENDATION_CONFIG: Record<
  RecommendationAction,
  { label: string; className: string }
> = {
  SHIP_VARIANT: {
    label: 'Ship Variant ✓',
    className: 'bg-green-100 text-green-800',
  },
  KEEP_CONTROL: {
    label: 'Keep Control',
    className: 'bg-blue-100 text-blue-800',
  },
  CONTINUE_TESTING: {
    label: 'Continue Testing',
    className: 'bg-amber-100 text-amber-800',
  },
  INCONCLUSIVE: {
    label: 'Inconclusive',
    className: 'bg-gray-100 text-gray-700',
  },
};

function StatusBadge({ status }: { status: string }) {
  const colorMap: Record<string, string> = {
    ACTIVE: 'bg-green-100 text-green-800',
    COMPLETED: 'bg-blue-100 text-blue-800',
    PAUSED: 'bg-amber-100 text-amber-800',
    DRAFT: 'bg-gray-100 text-gray-700',
  };
  const cls = colorMap[status] ?? 'bg-gray-100 text-gray-700';
  return (
    <span className={`inline-flex px-2.5 py-0.5 rounded-full text-xs font-medium ${cls}`}>
      {status}
    </span>
  );
}

/**
 * The Analysis row: the confidence level and correction the results were
 * computed with, and how many comparisons the correction covered. "k" is the
 * most treatments with a p-value on any one metric.
 */
export function analysisSentence(experiment: ExperimentResultsResponse): string {
  const level = formatConfidence(experiment.confidence_level);
  const method = experiment.correction_method;
  const k = mostComparisons(experiment.metrics);
  if (k === 1) {
    return `${level} confidence · one comparison with the control on each metric, so no correction is needed`;
  }
  if (method === 'none') {
    return k >= 2
      ? `${level} confidence · no correction (chosen for this experiment)`
      : `${level} confidence · no correction`;
  }
  const many = comparisonsDiffer(experiment.metrics) ? `up to ${k}` : `the ${k}`;
  return k >= 2
    ? `${level} confidence · ${correctionPhrase(method)} for ${many} comparisons with the control on each metric`
    : `${level} confidence · ${correctionPhrase(method)}`;
}

/**
 * The end of the Analysis line when the experiment stores the method
 * `winsorization`: how the summary's metric (the one marked primary, else the
 * first, as the impact picks it) had each user's total capped. A cap that
 * applied: " · each user's total capped at 52.40 (95th percentile,
 * winsorization)". One that did not: why is said in the note under the
 * Overview's metric table. Null when the metric's `winsorization` is null (a
 * conversion metric, or another method) or absent (a server older than the
 * field): the line is then as it was.
 */
export function winsorizationLine(experiment: ExperimentResultsResponse): string | null {
  const metric = experiment.metrics.find((m) => m.is_primary) ?? experiment.metrics[0];
  const w = metric?.winsorization;
  if (!w) return null;
  if (!w.applied) {
    return " · not capped (winsorization; the note under the Overview's metric table says why)";
  }
  const at = isFiniteNumber(w.cap) ? ` at ${formatAmount(w.cap)}` : '';
  const percentile = isFiniteNumber(w.percentile)
    ? `${percentileOrdinal(w.percentile)} percentile, `
    : '';
  return ` · each user's total capped${at} (${percentile}winsorization)`;
}

/** One treatment's line under "Impact on {metric}:". */
export interface SummaryImpactRow {
  variantId: string;
  variantName: string;
  /** Null when there is no impact to show: "Not enough data to estimate". */
  line: ImpactLine | null;
  significant: boolean;
}

/**
 * The summary card's impact (#1496): the primary metric (the one marked
 * primary, else the first, as the chart picks it) and one row per treatment.
 * Null when the server does not report the impact, so an older server's
 * card is unchanged. Each interval is marked "unadjusted" exactly when that
 * treatment's row in the table is.
 */
export function summaryImpact(
  experiment: ExperimentResultsResponse,
  segment?: SummarySegment,
): { metricName: string; rows: SummaryImpactRow[] } | null {
  const metric = experiment.metrics.find((m) => m.is_primary) ?? experiment.metrics[0];
  if (!metric || !metric.variants.some(carriesImpact)) return null;
  const k = comparisonsOf(metric);
  const rows = metric.variants
    .filter((v) => !v.is_control)
    // Under a saved segment, a variant none of its members is in has no impact
    // line: the engine reports such an arm as -100%, which is not a finding.
    .filter((v) => !segment || v.sample_size > 0)
    .map((v) => ({
      variantId: v.variant_id,
      variantName: v.variant_name,
      line: impactLine(
        metric,
        v,
        experiment.confidence_level,
        showsAdjusted(v, k, experiment.correction_method),
      ),
      significant: v.is_significant,
    }));
  return rows.length > 0 ? { metricName: metric.metric_name, rows } : null;
}

export function ExperimentSummary({
  experiment,
  stored,
  onOpenSampleSize,
  plannedSample,
  segment,
  zeroArms,
}: ExperimentSummaryProps) {
  const { summary } = experiment;
  // An experiment with decision criteria shows its decision in place of the
  // pill (#2598); one without them, and every saved segment, keep today's card.
  const decision = segment ? null : (summary.decision ?? null);
  const planned = plannedSampleStatus(plannedSample);
  const plannedEffect = plannedEffectSentence(plannedSample);
  const rec = segment
    ? { label: SEGMENT_PILL, className: 'bg-slate-100 text-slate-800' }
    : (RECOMMENDATION_CONFIG[summary.recommendation] ?? {
        label: unknownValueText('recommendation'),
        className: 'bg-slate-100 text-slate-800',
      });
  const impact = summaryImpact(experiment, segment);
  const impactWarning = segment ? segment.srmWarning : experiment.srm?.warning === true;
  // The primary metric's conversion window (#1934), as the impact picks the metric.
  const primaryWindow = (experiment.metrics.find((m) => m.is_primary) ?? experiment.metrics[0])
    ?.conversion_window_hours;
  const capLine = winsorizationLine(experiment);

  // Find the winning variant name if there is one
  let winnerName = '';
  if (summary.has_winner && summary.winning_variant_id) {
    for (const metric of experiment.metrics) {
      const v = metric.variants.find(
        (vr) => vr.variant_id === summary.winning_variant_id
      );
      if (v) {
        winnerName = v.variant_name;
        break;
      }
    }
  }

  // Under a saved segment there is no winner and no leading variant; with a
  // decision, the decision card says both.
  const isWinner =
    !segment &&
    !decision &&
    summary.recommendation === 'SHIP_VARIANT' &&
    summary.has_winner &&
    winnerName !== '';
  const isLeading = !segment && !decision && !isWinner && summary.has_winner && winnerName !== '';

  return (
    <div
      className="bg-white rounded-xl border border-slate-200 p-6 space-y-4"
      data-testid="experiment-summary"
    >
      {/* Header */}
      <div className="flex items-start justify-between gap-4">
        <div>
          <h2 className="text-xl font-semibold text-slate-900">
            {experiment.experiment_name}
          </h2>
          <div className="mt-1 flex items-center gap-2">
            <StatusBadge status={experiment.status} />
            <span className="text-sm text-slate-500">
              {summary.duration_days} day{summary.duration_days !== 1 ? 's' : ''}
            </span>
          </div>
          {segment && (
            <p className="mt-1 text-sm text-slate-700" data-testid="summary-segment-line">
              {segmentCardLine(segment.name)}
            </p>
          )}
        </div>
        {/* Recommendation pill; with a decision, the decision card below replaces it. */}
        {!decision && (
          <span
            className={`inline-flex px-3 py-1.5 rounded-lg text-sm font-semibold ${rec.className}`}
            data-testid="recommendation-pill"
          >
            {rec.label}
          </span>
        )}
      </div>

      {decision && <DecisionCard decision={decision} results={experiment} zeroArms={zeroArms} />}

      {/* Stats grid */}
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-4">
        <Stat
          label={segment ? 'Users in segment' : 'Total Users'}
          value={summary.total_users.toLocaleString()}
        />
        <Stat
          label={segment ? 'Events in segment' : 'Total Events'}
          value={summary.total_events.toLocaleString()}
          detail={experiment.activation ? 'from all users' : undefined}
        />
        <Stat label="Duration" value={`${summary.duration_days}d`} />
        {/* The planned sample per variant, as on the Sample Size tab (#1244).
            The smaller floor the recommendation needs is in its reason. It is
            the plan for all users, also under a saved segment. */}
        {segment ? (
          <Stat
            label="Planned sample (all users)"
            value={planned.value}
            valueClass={planned.valueClass}
            detail={planned.detail}
            testId="planned-sample"
          />
        ) : decision ? (
          // Beside a decision (#2598), named for the effect it plans: the
          // decision's own user count is its "Enough users" check.
          <Stat
            label={PLANNED_SAMPLE_FOR_EFFECT}
            value={planned.value}
            valueClass={planned.valueClass}
            detail={planned.detail}
            testId="planned-sample"
          />
        ) : (
          // Without criteria, today's card, word for word (the showcase's
          // card text is held to this literal).
          <Stat
            label="Planned sample"
            value={planned.value}
            valueClass={planned.valueClass}
            detail={planned.detail}
            testId="planned-sample"
          />
        )}
      </div>

      {experiment.activation && <ActivationSummary activation={experiment.activation} />}

      {/* Which effect the Planned sample is for (#1257), full width: the
          card's cell is a quarter of the row. */}
      {plannedEffect && (
        <p className="text-sm text-slate-700" data-testid="planned-sample-effect">
          {plannedEffect}
        </p>
      )}

      {typeof primaryWindow === 'number' && (
        <p className="text-sm text-slate-700" data-testid="summary-window">
          {windowSummaryLine(primaryWindow)}
        </p>
      )}

      <div className="text-sm text-slate-700" data-testid="analysis-summary">
        <p>
          <span className="font-medium text-slate-900">Analysis:</span>{' '}
          <span data-testid="analysis-summary-text">{analysisSentence(experiment)}</span>
          {capLine !== null && (
            <span data-testid="analysis-summary-winsorization">{capLine}</span>
          )}
        </p>
        {segment && (
          <p data-testid="analysis-summary-segment">{segmentCorrectionLine(segment.name)}</p>
        )}
        {stored &&
          (stored.correction_method !== experiment.correction_method ||
            Math.abs(stored.confidence_level - experiment.confidence_level) > 1e-9) && (
            <p data-testid="analysis-summary-override">
              Shown with{' '}
              {describeSettings(experiment.confidence_level, experiment.correction_method)};
              this experiment is set to{' '}
              {describeSettings(stored.confidence_level, stored.correction_method)}.
            </p>
          )}
      </div>

      {onOpenSampleSize && (
        <button
          type="button"
          onClick={onOpenSampleSize}
          className="text-sm text-blue-700 underline hover:text-blue-800"
          data-testid="open-sample-size-tab"
        >
          See the Sample Size tab for how the plan is calculated, or to try another effect.
        </button>
      )}

      {/* Why: the engine's own sentence, so the pill is never unexplained. */}
      {segment ? (
        <p className="text-sm text-slate-700" data-testid="recommendation-reason">
          {SEGMENT_NO_RECOMMENDATION}
        </p>
      ) : (
        // With a decision, its sentence opens the decision card instead.
        !decision &&
        summary.recommendation_reason && (
          <p className="text-sm text-slate-700" data-testid="recommendation-reason">
            {summary.recommendation_reason}
          </p>
        )
      )}

      {/* What the primary metric's change amounts to over each treatment's
          own users (#1496). Plain paragraphs: no live region, no tooltip. */}
      {impact && (
        <div className="text-sm text-slate-700" data-testid="summary-impact">
          <p className="font-medium text-slate-900">
            {segment
              ? `Impact on ${impact.metricName} in ${segment.name}:`
              : `Impact on ${impact.metricName}:`}
          </p>
          {impact.rows.map((row) => (
            <p key={row.variantId} data-testid="summary-impact-line">
              {`${row.variantName}: `}
              {row.line ? (
                <>
                  <LeadWithInterval
                    lead={`${row.line.value} ${row.line.noun}`}
                    interval={row.line.interval}
                  />
                  {row.significant ? '' : ', not significant'}
                </>
              ) : (
                NOT_ENOUGH_DATA
              )}
            </p>
          ))}
          {/* The server's verdict only: a null check is not a mismatch. */}
          {impactWarning && (
            <p className="mt-1 font-medium text-amber-900" data-testid="summary-impact-srm">
              <span aria-hidden="true">⚠ </span>
              {SRM_QUALIFIER}
            </p>
          )}
        </div>
      )}

      {/* Winner only when the recommendation is to ship it. A significant
          variant under any other recommendation is "leading", not a winner. */}
      {isWinner && (
        <div className="pt-2">
          <p className="text-sm text-slate-600 mb-1">Winner</p>
          <WinnerIndicator variantName={winnerName} show />
        </div>
      )}
      {isLeading && (
        <p className="pt-2 text-sm font-medium text-slate-700" data-testid="leading-variant">
          Leading: {winnerName}
          {experiment.sample_size_adequate ? '' : ' (not yet adequate sample)'}
          {/* The server's verdict only: a null check is not a mismatch. */}
          {experiment.srm?.warning === true && (
            <span
              className="block mt-1 font-medium text-amber-900"
              data-testid="leading-srm-qualifier"
            >
              <span aria-hidden="true">⚠ </span>
              {SRM_QUALIFIER}
            </span>
          )}
        </p>
      )}
    </div>
  );
}

function Stat({
  label,
  value,
  valueClass = 'text-slate-800',
  detail,
  testId,
}: {
  label: string;
  value: string;
  valueClass?: string;
  detail?: string | null;
  testId?: string;
}) {
  return (
    <div data-testid={testId}>
      <p className="text-xs text-slate-500 uppercase tracking-wide">{label}</p>
      <p className={`text-lg font-semibold ${valueClass}`}>{value}</p>
      {detail && <p className="text-xs text-slate-600">{detail}</p>}
    </div>
  );
}
