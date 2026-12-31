import React, { useId, useState } from 'react';
import {
  CorrectionMethod,
  FunnelStepResult,
  FunnelStepVariantResult,
  MetricResult,
  VariantResult,
  WinsorizationResult,
} from '@/types/results';
import { StatisticalBadge } from '@/components/results/shared/StatisticalBadge';
import {
  DifferenceLine,
  ImpactLine,
  NOT_ENOUGH_DATA,
  RelativeLine,
  analysedAsMean,
  analysedAsRate,
  isKnownAnalysis,
  buyersWithNoValue,
  carriesImpact,
  changeText,
  changeVerdict,
  correctionLabel,
  decisivePValue,
  differenceLine,
  formatAmount,
  formatRate,
  impactLine,
  isFiniteNumber,
  meanDescription,
  metricLowerIsBetter,
  rateDescription,
  unknownAnalysisLine,
  reconciliationNote,
  relativeLine,
  reportsImpact,
  showsAdjusted,
} from '@/components/results/shared/resultFormat';
import { IntervalText, LeadWithInterval } from '@/components/results/shared/IntervalText';
import { CountedUsers, useCountedUsers } from '@/components/results/shared/countedUsers';
import { windowTag } from '@/utils/conversionWindow';
import {
  comparisonsOf,
  correctionAside,
  formatAlpha,
  formatConfidence,
} from '@/components/results/shared/analysisSettings';

interface MetricComparisonTableProps {
  metrics: MetricResult[];
  confidenceLevel: number;
  /** The response's correction_method: the correction the p-values were adjusted with. */
  correctionMethod?: CorrectionMethod;
  /**
   * Each metric's event name by metric id, from the experiment, for the note
   * on a revenue, duration or custom metric whose events carried no value.
   * Without it the note says "its event".
   */
  eventNames?: Record<string, string>;
}

type SortKey = 'metric' | 'variant' | 'sample_size' | 'mean' | 'improvement' | 'p_value';
type SortDir = 'asc' | 'desc';

// Colour follows the verdict in the metric's direction (`changeVerdict`):
// green for better, red for worse. The words "better" and "worse" are in the
// cell as well, so the colour only repeats them. A significant change whose
// direction the response does not give is neutral, never green or red.
function changeClass(verdict: 'better' | 'worse' | null, variant: VariantResult): string {
  if (variant.is_control) return 'text-slate-600';
  if (verdict === 'better') return 'text-green-700';
  if (verdict === 'worse') return 'text-red-700';
  if (variant.is_significant && isFiniteNumber(variant.relative_improvement_pct)) {
    return 'text-slate-700';
  }
  return 'text-slate-500';
}

function formatValue(metric: MetricResult, variant: VariantResult): string {
  // An analysis from a newer server is not a rate: one plain line, no number.
  if (!isKnownAnalysis(metric)) return unknownAnalysisLine(metric);
  if (analysedAsRate(metric)) return formatRate(variant.mean, variant.sample_size);
  // A mean: a plain amount per user, never a currency (none is read).
  if (!isFiniteNumber(variant.mean) || variant.sample_size <= 0) return NOT_ENOUGH_DATA;
  return formatAmount(variant.mean);
}

/** "95th", "51st", "99.5th": a percentile as the footnotes say it. */
export function percentileOrdinal(p: number): string {
  if (!Number.isInteger(p)) return `${p}th`;
  const lastTwo = p % 100;
  if (lastTwo >= 11 && lastTwo <= 13) return `${p}th`;
  const last = p % 10;
  if (last === 1) return `${p}st`;
  if (last === 2) return `${p}nd`;
  if (last === 3) return `${p}rd`;
  return `${p}th`;
}

/** "the 95th percentile", or "the percentile" when the server sent none. */
function percentileWords(w: WinsorizationResult): string {
  return isFiniteNumber(w.percentile)
    ? `the ${percentileOrdinal(w.percentile)} percentile`
    : 'the percentile';
}

/** The clause of an applied cap, without a capital or a full stop. */
function cappedClause(w: WinsorizationResult, users: CountedUsers): string {
  const at = isFiniteNumber(w.cap) ? ` at ${formatAmount(w.cap)}` : '';
  return (
    `each user's total is capped${at}, ${percentileWords(w)} of every ${users} user's ` +
    'total (users with none count as 0)'
  );
}

/** Why a stored winsorization capped no total, as a sentence. */
export function notCappedSentence(w: WinsorizationResult, users: CountedUsers = 'assigned'): string {
  if (w.reason === 'cap_below_every_positive_value') {
    const is = isFiniteNumber(w.cap) ? `is ${formatAmount(w.cap)}, below` : 'is below';
    return (
      `Not capped: ${percentileWords(w)} of each user's total, counting users with none as 0, ` +
      `${is} every user's positive total, so capping would set them all to one value. ` +
      'A higher percentile can be set on a clone of the experiment.'
    );
  }
  if (w.reason === 'fewer_than_2_users') {
    const are = users === 'activated' ? 'have activated' : 'are assigned';
    return `Not capped: fewer than 2 users ${are} so far, all variants together.`;
  }
  if (w.reason === 'config_invalid') {
    return "Not capped: the experiment's stored variance reduction setting is not valid.";
  }
  return 'Not capped.';
}

/**
 * What a footnote says about capping, after the words it shares with today's
 * text, or null when no metric of its type carries `winsorization` (then the
 * footnote is today's, word for word). With one metric, an applied cap
 * continues the sentence (`clause`: ", and each user's total is capped at
 * ...") or follows it (`sentence`); a cap not applied follows as its own
 * sentence. With several metrics of the type, each one's is named.
 */
function capWords(
  metrics: MetricResult[],
  form: 'clause' | 'sentence',
  users: CountedUsers,
): string | null {
  const stated = metrics.filter(
    (m): m is MetricResult & { winsorization: WinsorizationResult } => !!m.winsorization,
  );
  if (stated.length === 0) return null;
  if (metrics.length === 1) {
    const w = stated[0].winsorization;
    if (!w.applied) return `${form === 'clause' ? '.' : ''} ${notCappedSentence(w, users)}`;
    const clause = cappedClause(w, users);
    return form === 'clause'
      ? `, and ${clause}.`
      : ` ${clause.charAt(0).toUpperCase()}${clause.slice(1)}.`;
  }
  const each = stated.map(({ metric_name, winsorization: w }) =>
    w.applied
      ? `${metric_name}: ${cappedClause(w, users)}.`
      : `${metric_name}: ${notCappedSentence(w, users)}`,
  );
  return `${form === 'clause' ? '.' : ''} ${each.join(' ')}`;
}

interface MeanFootnoteProps {
  /** The table's metrics of the footnote's type, analysed as a mean. */
  metrics: MetricResult[];
  users: CountedUsers;
}

/** After "every": the users of a variant that a mean is averaged over. */
const USER_OF_VARIANT: Record<CountedUsers, string> = {
  assigned: 'user assigned to the variant',
  activated: 'activated user of the variant',
};

/** The words under a revenue metric's rows, so "per user" is never a guess. */
function RevenueFootnote({ metrics, users }: MeanFootnoteProps) {
  const capping = capWords(metrics, 'clause', users);
  if (capping === null) {
    return (
      <p className="mt-3 text-xs text-slate-600" data-testid="revenue-per-user-footnote">
        Revenue per user: each user&apos;s total <code>value</code> on the metric&apos;s event,
        averaged over every {USER_OF_VARIANT[users]}; a user with no such event counts as 0.
        Values are added as sent: no currency is read or converted, and no order is capped.
      </p>
    );
  }
  return (
    <p className="mt-3 text-xs text-slate-600" data-testid="revenue-per-user-footnote">
      Revenue per user: each user&apos;s total <code>value</code> on the metric&apos;s event,
      averaged over every {USER_OF_VARIANT[users]}; a user with no such event counts as 0.
      Values are added as sent: no currency is read or converted{capping}
    </p>
  );
}

/** Under a count metric's rows: what "events per user" counts. */
function CountFootnote({ metrics, users }: MeanFootnoteProps) {
  const capping = capWords(metrics, 'sentence', users);
  if (capping === null) {
    return (
      <p className="mt-3 text-xs text-slate-600" data-testid="count-per-user-footnote">
        Events per user: how many times each user sent the metric&apos;s event, averaged over every {USER_OF_VARIANT[users]}; a user with none counts as 0. The events&apos;{' '}
        <code>value</code> is not read.
      </p>
    );
  }
  return (
    <p className="mt-3 text-xs text-slate-600" data-testid="count-per-user-footnote">
      Events per user: how many times each user sent the metric&apos;s event, averaged over every {USER_OF_VARIANT[users]}; a user with none counts as 0. The events&apos;{' '}
      <code>value</code> is not read.{capping}
    </p>
  );
}

/**
 * Under a duration metric's rows. A duration is time per assigned user, so a
 * variant whose users send the event less often reads as less time: the
 * footnote says so, as the metrics editor does.
 */
function DurationFootnote({ metrics, users }: MeanFootnoteProps) {
  const capping = capWords(metrics, 'clause', users);
  if (capping === null) {
    return (
      <p className="mt-3 text-xs text-slate-600" data-testid="duration-per-user-footnote">
        Duration per user: each user&apos;s total <code>value</code> on the metric&apos;s event,
        averaged over every {USER_OF_VARIANT[users]}; a user with none counts as 0, so a
        variant whose users send the event less often reads as less time. Values are added in the
        unit they were sent in: no unit is read or converted, and no value is capped.
      </p>
    );
  }
  return (
    <p className="mt-3 text-xs text-slate-600" data-testid="duration-per-user-footnote">
      Duration per user: each user&apos;s total <code>value</code> on the metric&apos;s event,
      averaged over every {USER_OF_VARIANT[users]}; a user with none counts as 0, so a variant
      whose users send the event less often reads as less time. Values are added in the unit they
      were sent in: no unit is read or converted{capping}
    </p>
  );
}

/** Under a custom metric's rows. */
function CustomFootnote({ metrics, users }: MeanFootnoteProps) {
  const capping = capWords(metrics, 'clause', users);
  if (capping === null) {
    return (
      <p className="mt-3 text-xs text-slate-600" data-testid="custom-per-user-footnote">
        Value per user: each user&apos;s total <code>value</code> on the metric&apos;s event,
        averaged over every {USER_OF_VARIANT[users]}; a user with none counts as 0. Values
        are added as sent, and no value is capped.
      </p>
    );
  }
  return (
    <p className="mt-3 text-xs text-slate-600" data-testid="custom-per-user-footnote">
      Value per user: each user&apos;s total <code>value</code> on the metric&apos;s event,
      averaged over every {USER_OF_VARIANT[users]}; a user with none counts as 0. Values are
      added as sent{capping}
    </p>
  );
}

/** Each footnote, by the metric type it explains. */
const MEAN_FOOTNOTES: Array<[string, (props: MeanFootnoteProps) => React.ReactElement]> = [
  ['revenue', RevenueFootnote],
  ['count', CountFootnote],
  ['duration', DurationFootnote],
  ['custom', CustomFootnote],
];

/** What the note asks the integrator to put in `value`, by metric type. */
function valueNoun(metricType: string): string {
  if (metricType === 'duration') return 'duration';
  if (metricType === 'custom') return 'number';
  return 'amount';
}

/**
 * Users sent a revenue, duration or custom metric's event, yet every user's
 * total is 0: the numbers did not arrive in the event's `value`. Says so,
 * rather than leaving a row of zeros to be read as a measured 0. Never for a
 * count, which counts events and does not read `value`.
 */
function NoValueNote({
  metric,
  buyers,
  eventName,
}: {
  metric: MetricResult;
  buyers: number;
  eventName?: string;
}) {
  const who = buyers === 1 ? '1 user' : `${buyers.toLocaleString()} users`;
  return (
    <p className="mt-2 text-xs text-amber-800" data-testid="no-value-note">
      {metric.metric_name}: {who} sent {eventName ? <code>{eventName}</code> : 'its event'}, and
      every user&apos;s total <code>value</code> is 0. Send the {valueNoun(metric.metric_type)} in
      the event&apos;s <code>value</code> field, not in its properties.
    </p>
  );
}

/**
 * Under a table whose server reports the intervals on the change (#1496),
 * when any interval is shown: what they are, how they relate to significance,
 * and that a percentage interval can be very wide. Only when some row shows
 * an adjusted p-value does it say that significance is adjusted and the
 * intervals are not; under no correction, or with one comparison on each
 * metric, nothing is adjusted, and it says only that the test decides.
 */
export function intervalFootnote(confidenceLevel: number, adjustedShown: boolean): string {
  const level = formatConfidence(confidenceLevel);
  if (adjustedShown) {
    return (
      `Intervals are ${level} confidence intervals (CI) of the difference from the control. ` +
      'They are not adjusted for comparing several variants with the control; significance ' +
      'is, so the two can disagree, and the row says so when they do. A percentage interval ' +
      'can be very wide when counts are small.'
    );
  }
  return (
    `Intervals are ${level} confidence intervals (CI) of the difference from the control. ` +
    'Significance comes from the test, not the interval, so near the threshold the two can ' +
    'disagree; the row says so when they do. A percentage interval can be very wide when ' +
    'counts are small.'
  );
}

/** Under a table with the Impact column: what the impact is. */
export const IMPACT_FOOTNOTE =
  "Impact: the difference per user times the variant's users (its Sample Size): how many more " +
  "converting users, events or value the variant's users had than as many users at the " +
  "control's rate or mean. Users and events are rounded to whole numbers. Values are added as " +
  'sent; no currency or unit is read.';

/** What the Effect size column says it is, under the table (#442). */
export const EFFECT_SIZE_HELP =
  "How large the difference from the control is, in a standardised unit (Cohen's h for a rate, Cohen's d for an average).";

/** What the Interval column says it is, under the table (#442). */
export const INTERVAL_HELP =
  "This variant's own rate or average with its confidence interval. The interval of the change is in the Change column.";

/**
 * The Effect size cell: the control has none ("Control"), a missing one is
 * "Not computed", otherwise two places with a real minus and the server's
 * label: "0.32 (small)", "−0.93 (large)". It shows only what the response holds.
 */
export function effectSizeText(variant: VariantResult): string {
  if (variant.is_control) return 'Control';
  if (!isFiniteNumber(variant.effect_size)) return 'Not computed';
  const size = formatAmount(variant.effect_size);
  return variant.effect_size_label ? `${size} (${variant.effect_size_label})` : size;
}

/**
 * The Interval cell: this variant's own interval, first rule that applies.
 * (1) Fewer than 2 users: too few (the server gives such an arm no interval,
 * or one collapsed onto its mean). (2) A std_dev of exactly 0 with 2 or more
 * users: every user has the same value, so the interval collapsed on purpose
 * and says why rather than printing "0.00% to 0.00%" as if it were measured.
 * (3) No std_dev, or a bound that is not a finite number: "Not computed".
 * (4) "{lower} to {upper}", as a rate or as an amount like the Value cell.
 */
export function variantIntervalText(metric: MetricResult, variant: VariantResult): string {
  if (variant.sample_size < 2) return 'Not enough data yet';
  if (variant.std_dev === 0) {
    return `No interval: all ${variant.sample_size.toLocaleString('en-US')} users have the same value`;
  }
  const bounds = variant.confidence_interval;
  if (
    !isFiniteNumber(variant.std_dev) ||
    !Array.isArray(bounds) ||
    !isFiniteNumber(bounds[0]) ||
    !isFiniteNumber(bounds[1])
  ) {
    return 'Not computed';
  }
  if (!isKnownAnalysis(metric)) return 'Not computed';
  const write = (v: number) =>
    analysedAsRate(metric) ? formatRate(v, variant.sample_size) : formatAmount(v);
  return `${write(bounds[0])} to ${write(bounds[1])}`;
}

/** Sort key for a possibly non-finite number: unknowns sort first ascending. */
function sortable(v: number | null | undefined): number {
  return isFiniteNumber(v) ? v : -Infinity;
}

/** The change cell's second line: the relative interval, or why a mean has none. */
function RelativeIntervalLine({ line }: { line: RelativeLine }) {
  if (line.kind === 'unbounded') {
    return (
      <p className="text-xs font-normal text-slate-600" data-testid="change-no-interval">
        {line.text}
      </p>
    );
  }
  return (
    <span className="block text-xs font-normal text-slate-600" data-testid="change-interval">
      {' '}
      <IntervalText interval={line.interval} />
    </span>
  );
}

function ImpactCell({ variant, line }: { variant: VariantResult; line: ImpactLine | null }) {
  if (variant.is_control) return <>—</>;
  if (!line) return <span data-testid="impact">{NOT_ENOUGH_DATA}</span>;
  return (
    <span data-testid="impact">
      <LeadWithInterval lead={`${line.value} ${line.noun}`} interval={line.interval} />
    </span>
  );
}

function PValueCell({
  variant,
  comparisons,
  correctionMethod,
}: {
  variant: VariantResult;
  comparisons: number;
  correctionMethod?: CorrectionMethod;
}) {
  if (variant.is_control) return <>—</>;
  const raw = variant.p_value;

  if (showsAdjusted(variant, comparisons, correctionMethod)) {
    return (
      <span className="flex flex-col">
        <span>{(variant.adjusted_p_value as number).toFixed(4)}</span>
        {isFiniteNumber(raw) && (
          <span className="text-xs text-slate-600">unadjusted {raw.toFixed(4)}</span>
        )}
      </span>
    );
  }
  if (correctionLabel(correctionMethod) !== null) {
    // One comparison on this metric: the correction leaves the p-value as it
    // is, so it is shown once, with no label. It is the value the badge uses.
    const decisive = decisivePValue(variant);
    if (!isFiniteNumber(decisive)) return <>{NOT_ENOUGH_DATA}</>;
    return <>{decisive.toFixed(4)}</>;
  }
  if (!isFiniteNumber(raw)) return <>{NOT_ENOUGH_DATA}</>;
  // No correction: the engine decided significance from this p, and the
  // label says it is not adjusted.
  return (
    <span className="flex flex-col">
      <span>{raw.toFixed(4)}</span>
      <span className="text-xs text-slate-600">unadjusted</span>
    </span>
  );
}

/**
 * The footnote under a table of adjusted p-values. "k" is the number of
 * treatments compared with the control on each metric that has two or more.
 */
export function adjustedFootnote(
  ks: number[],
  correctionMethod: CorrectionMethod,
  confidenceLevel: number,
): string {
  const distinct = Array.from(new Set(ks)).sort((a, b) => a - b);
  const k = distinct.length === 1 ? `${distinct[0]}` : `up to ${distinct[distinct.length - 1]}`;
  return (
    `Adjusted p-values account for comparing ${k} variants with the control on each metric ` +
    `${correctionAside(correctionMethod)}. A variant is significant when its adjusted p-value ` +
    `is below ${formatAlpha(confidenceLevel)}. Why is it higher than the unadjusted one? ` +
    'Testing several variants at once raises the chance that one looks like a winner by luck; ' +
    'the adjustment raises each p-value to keep that chance in check.'
  );
}

/** The footnote under a funnel's adjusted p-values: its steps are corrected together. */
export function funnelAdjustedFootnote(correctionMethod: CorrectionMethod, confidenceLevel: number): string {
  return (
    "A funnel's adjusted p-values account for comparing every step, for every variant, with the control " +
    `${correctionAside(correctionMethod)}. A step is significant when its adjusted p-value is below ` +
    `${formatAlpha(confidenceLevel)}.`
  );
}

/** Under a table with a funnel: what the share of the previous step is not. */
export const OF_PREVIOUS_FOOTNOTE =
  'Of the previous step: not a randomised comparison. A change that brings more users to a step can lower ' +
  'this share without hurting it. Every other number of a step is over all the users assigned to the variant.';
const OF_PREVIOUS_FOOTNOTE_ACTIVATED = OF_PREVIOUS_FOOTNOTE.replace(
  'users assigned to the variant',
  'activated users of the variant',
);

/** One step of a funnel (beta, #2599) for one variant: a row under the metric's own. */
interface StepRow {
  step: FunnelStepResult;
  variant: FunnelStepVariantResult;
}

/** A metric row's steps for its variant, in the funnel's order whatever the table is sorted by. */
function stepRows({ metric, variant }: FlatRow): StepRow[] {
  return (metric.funnel_steps ?? []).flatMap((step) => {
    const own = step.variants.find((v) => v.variant_id === variant.variant_id);
    return own ? [{ step, variant: own }] : [];
  });
}

/** What a step's row says of the step before it, or null for the first step. */
function ofPreviousText({ step, variant }: StepRow): string | null {
  if (step.step === 1) return null;
  if (!isFiniteNumber(variant.share_of_previous_step)) return 'Nobody did the previous step';
  return `${(variant.share_of_previous_step * 100).toFixed(2)}% of the previous step`;
}

function columns(adjusted: boolean): [SortKey, string][] {
  return [
    ['metric', 'Metric'],
    ['variant', 'Variant'],
    ['sample_size', 'Sample Size'],
    ['mean', 'Value'],
    // "Change", not "Improvement": a significant rise is worse on a metric
    // where lower is better. The sort stays on the signed change.
    ['improvement', 'Change'],
    ['p_value', adjusted ? 'Adjusted p-value' : 'p-value'],
  ];
}

interface FlatRow {
  metric: MetricResult;
  variant: VariantResult;
}

/** What one row shows, worked out once so the footnotes can ask what is on the page. */
interface RowView extends FlatRow {
  decisive: number | null | undefined;
  comparisons: number;
  adjustedShown: boolean;
  verdict: 'better' | 'worse' | null;
  change: string;
  relative: RelativeLine | null;
  difference: DifferenceLine | null;
  impact: ImpactLine | null;
  note: string | null;
}

function rowView(
  row: FlatRow,
  comparisons: number,
  confidenceLevel: number,
  correctionMethod: CorrectionMethod | undefined,
): RowView {
  const { metric, variant } = row;
  const adjustedShown = showsAdjusted(variant, comparisons, correctionMethod);
  return {
    ...row,
    decisive: decisivePValue(variant),
    comparisons,
    adjustedShown,
    verdict: changeVerdict(metric, variant),
    change: changeText(metric, variant, confidenceLevel),
    relative: relativeLine(metric, variant, confidenceLevel, adjustedShown),
    difference: differenceLine(metric, variant, confidenceLevel, adjustedShown),
    impact: impactLine(metric, variant, confidenceLevel, adjustedShown),
    // The notes #1496 added appear only where the server reports the
    // impact; a response from an older server renders as it did before.
    note: carriesImpact(variant)
      ? reconciliationNote(variant, confidenceLevel, adjustedShown, correctionMethod, comparisons)
      : null,
  };
}

/** True when the row shows at least one interval: the interval footnote then explains them. */
function showsInterval(view: RowView): boolean {
  return (
    view.relative?.kind === 'interval' ||
    Boolean(view.difference?.interval) ||
    Boolean(view.impact?.interval)
  );
}

export function MetricComparisonTable({
  metrics,
  confidenceLevel,
  correctionMethod,
  eventNames,
}: MetricComparisonTableProps) {
  const users = useCountedUsers();
  const [sortKey, setSortKey] = useState<SortKey>('metric');
  const [sortDir, setSortDir] = useState<SortDir>('asc');
  // One pair of ids per table, so two tables on a page never share a description.
  const helpId = useId();
  const effectSizeHelpId = `${helpId}-effect-size`;
  const intervalHelpId = `${helpId}-interval`;

  if (!metrics.length) {
    return (
      <p className="text-slate-500 text-sm" data-testid="no-metrics">
        No metrics available
      </p>
    );
  }

  const correction = correctionLabel(correctionMethod);
  // Treatments with a p-value, per metric: a correction changes a p-value
  // only where there are two or more.
  const comparisons = new Map(metrics.map((m) => [m.metric_id, comparisonsOf(m)]));
  const isCorrected = (m: MetricResult) => correction !== null && comparisonsOf(m) >= 2;
  const correctedKs = metrics.filter((m) => !m.funnel_steps && isCorrected(m)).map((m) => comparisonsOf(m));
  const funnelCorrected = metrics.some((m) => m.funnel_steps && isCorrected(m));
  const adjustedHeader = correctedKs.length > 0 || funnelCorrected;

  const rows: FlatRow[] = metrics.flatMap((m) =>
    m.variants.map((v) => ({ metric: m, variant: v }))
  );

  const ordered = [...rows].sort((a, b) => {
    let cmp = 0;
    switch (sortKey) {
      case 'metric':
        cmp = a.metric.metric_name.localeCompare(b.metric.metric_name);
        break;
      case 'variant':
        cmp = a.variant.variant_name.localeCompare(b.variant.variant_name);
        break;
      case 'sample_size':
        cmp = a.variant.sample_size - b.variant.sample_size;
        break;
      case 'mean':
        cmp = sortable(a.variant.mean) - sortable(b.variant.mean);
        break;
      case 'improvement':
        cmp =
          sortable(a.variant.relative_improvement_pct) -
          sortable(b.variant.relative_improvement_pct);
        break;
      case 'p_value': {
        const pa = decisivePValue(a.variant);
        const pb = decisivePValue(b.variant);
        cmp = (isFiniteNumber(pa) ? pa : 1) - (isFiniteNumber(pb) ? pb : 1);
        break;
      }
    }
    if (Number.isNaN(cmp)) cmp = 0;
    return sortDir === 'asc' ? cmp : -cmp;
  });

  function handleSort(key: SortKey) {
    if (sortKey === key) {
      setSortDir((d) => (d === 'asc' ? 'desc' : 'asc'));
    } else {
      setSortKey(key);
      setSortDir('asc');
    }
  }

  function ariaSort(key: SortKey): 'ascending' | 'descending' | 'none' {
    if (sortKey !== key) return 'none';
    return sortDir === 'asc' ? 'ascending' : 'descending';
  }

  function sortIcon(key: SortKey) {
    if (sortKey !== key) return '↕';
    return sortDir === 'asc' ? '↑' : '↓';
  }

  // The Impact column, only when the server reports the impact (#1496): a
  // response from an older server has no such field, and no column.
  const impactShown = reportsImpact(metrics);
  const viewOf = (row: FlatRow) =>
    rowView(row, comparisons.get(row.metric.metric_id) ?? 0, confidenceLevel, correctionMethod);
  // A funnel's steps follow its row, read as the metric is: its variants are the step's.
  const views: Array<RowView & { stripe: boolean; of: StepRow | null }> = ordered.flatMap((row, i) => [
    { ...viewOf(row), stripe: i % 2 !== 0, of: null },
    ...stepRows(row).map((of) => ({
      ...viewOf({ metric: { ...row.metric, variants: of.step.variants }, variant: of.variant }),
      stripe: i % 2 !== 0,
      of,
    })),
  ]);
  const intervalNoted = views.some((v) => carriesImpact(v.variant) && showsInterval(v));

  return (
    <div className="overflow-x-auto" data-testid="metric-comparison-table">
      <table className="min-w-full divide-y divide-slate-200 text-sm">
        <thead className="bg-slate-50">
          <tr>
            {columns(adjustedHeader).map(([key, label]) => (
              <React.Fragment key={key}>
                <th
                  scope="col"
                  className="px-4 py-3 text-left font-medium text-slate-600"
                  aria-sort={ariaSort(key)}
                >
                  <button
                    type="button"
                    onClick={() => handleSort(key)}
                    className="inline-flex items-center gap-1 rounded hover:text-slate-900 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-500"
                  >
                    {label}
                    <span aria-hidden="true">{sortIcon(key)}</span>
                  </button>
                </th>
                {/* Not sortable: the effect size and the interval are read beside the value. */}
                {key === 'mean' && (
                  <>
                    <th
                      scope="col"
                      className="px-4 py-3 text-left font-medium text-slate-600"
                      data-testid="effect-size-column"
                      aria-describedby={effectSizeHelpId}
                    >
                      Effect size
                    </th>
                    <th
                      scope="col"
                      className="px-4 py-3 text-left font-medium text-slate-600"
                      data-testid="variant-interval-column"
                      aria-describedby={intervalHelpId}
                    >
                      {`Interval (${formatConfidence(confidenceLevel)})`}
                    </th>
                  </>
                )}
                {/* Not sortable: impacts of metrics in different units do not compare. */}
                {key === 'improvement' && impactShown && (
                  <th scope="col" className="px-4 py-3 text-left font-medium text-slate-600">
                    Impact
                  </th>
                )}
              </React.Fragment>
            ))}
            <th scope="col" className="px-4 py-3 text-left font-medium text-slate-600">
              Significance
            </th>
          </tr>
        </thead>
        <tbody className="divide-y divide-slate-100 bg-white">
          {views.map((view) => {
            const { metric, variant, decisive, adjustedShown, verdict, relative, difference, of } =
              view;
            const k = view.comparisons;
            return (
              <tr
                key={`${metric.metric_id}-${variant.variant_id}-${of ? of.step.step : 'metric'}`}
                {...(of
                  ? { 'data-testid': 'funnel-step-row', 'data-step': of.step.step }
                  : { 'data-metric-id': metric.metric_id })}
                data-variant-id={variant.variant_id}
                className={`${view.stripe ? 'bg-slate-50/50' : ''} ${
                  metric.is_primary && !of ? 'ring-1 ring-inset ring-blue-100' : ''
                }`}
              >
                {of ? (
                <th scope="row" className="py-3 pl-8 pr-4 text-left font-normal text-slate-700">
                  {metric.metric_name}, step {of.step.step}: <code>{of.step.event_name}</code>
                </th>
                ) : (
                <td className="px-4 py-3 font-medium text-slate-800">
                  {metric.metric_name}
                  {metric.is_primary && (
                    <>
                      <span className="sr-only"> </span>
                      <span className="ml-1.5 text-xs text-blue-700 font-normal">primary</span>
                    </>
                  )}
                  {metricLowerIsBetter(metric) === true && (
                    <>
                      <span className="sr-only"> </span>
                      <span className="ml-1.5 text-xs text-slate-600 font-normal">lower is better</span>
                    </>
                  )}
                  {/* The tags are set apart by margin only: each sr-only space
                      makes the cell's name read "Purchase primary within
                      7 days", not "Purchaseprimarywithin 7 days". */}
                  {typeof metric.conversion_window_hours === 'number' && (
                    <>
                      <span className="sr-only"> </span>
                      <span className="ml-1.5 text-xs text-slate-600 font-normal" data-testid="metric-window-tag">
                        {windowTag(metric.conversion_window_hours)}
                      </span>
                    </>
                  )}
                </td>
                )}
                <td className="px-4 py-3 text-slate-700">
                  {variant.variant_name}
                  {variant.is_control && (
                    <span className="ml-1.5 text-xs text-slate-600">(control)</span>
                  )}
                </td>
                <td className="px-4 py-3 text-slate-700">
                  {variant.sample_size.toLocaleString()}
                </td>
                <td className="px-4 py-3 text-slate-700">
                  <span className="flex flex-col">
                    <span>{formatValue(metric, variant)}</span>
                    {metric.metric_type !== 'conversion' && isKnownAnalysis(metric) && (
                      <span className="text-xs text-slate-600">
                        {of
                          ? `of ${users} users`
                          : analysedAsRate(metric)
                            ? rateDescription(metric)
                            : meanDescription(metric)}
                      </span>
                    )}
                    {/* Plain grey whatever it is: it has no test (`OF_PREVIOUS_FOOTNOTE`). */}
                    {of && ofPreviousText(of) && (
                      <span className="text-xs text-slate-600" data-testid="of-previous-step">
                        {ofPreviousText(of)}
                      </span>
                    )}
                  </span>
                </td>
                <td className="px-4 py-3 text-slate-700" data-testid="effect-size-cell">
                  {effectSizeText(variant)}
                </td>
                <td className="px-4 py-3 text-slate-700" data-testid="variant-interval-cell">
                  {variantIntervalText(metric, variant)}
                </td>
                <td className={`px-4 py-3 font-medium ${changeClass(verdict, variant)}`}>
                  <span data-testid="change">{view.change}</span>
                  {verdict && <span> · {verdict}</span>}
                  {relative && <RelativeIntervalLine line={relative} />}
                  {difference && (
                    <span
                      className="block text-xs font-normal text-slate-600"
                      data-testid="change-difference"
                    >
                      {' '}
                      <LeadWithInterval lead={difference.lead} interval={difference.interval} />
                    </span>
                  )}
                </td>
                {impactShown && (
                  <td className="px-4 py-3 text-slate-700" data-testid="impact-cell">
                    <ImpactCell variant={variant} line={view.impact} />
                  </td>
                )}
                <td className="px-4 py-3 text-slate-700">
                  <PValueCell variant={variant} comparisons={k} correctionMethod={correctionMethod} />
                </td>
                <td className="px-4 py-3">
                  <StatisticalBadge
                    pValue={variant.is_control ? null : isFiniteNumber(decisive) ? decisive : NaN}
                    confidenceLevel={confidenceLevel}
                    isSignificant={variant.is_significant}
                    pLabel={adjustedShown ? 'adjusted p' : 'p'}
                  />
                  {view.note && (
                    <p className="mt-1 text-xs text-slate-600" data-testid="reconciliation-note">
                      {view.note}
                    </p>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <p id={effectSizeHelpId} className="mt-3 text-xs text-slate-600" data-testid="effect-size-help">
        {EFFECT_SIZE_HELP}
      </p>
      <p id={intervalHelpId} className="mt-3 text-xs text-slate-600" data-testid="variant-interval-help">
        {INTERVAL_HELP}
      </p>
      {correctedKs.length > 0 && correctionMethod && (
        <p className="mt-3 text-xs text-slate-600" data-testid="adjusted-p-footnote">
          {adjustedFootnote(correctedKs, correctionMethod, confidenceLevel)}
        </p>
      )}
      {funnelCorrected && correctionMethod && (
        <p className="mt-3 text-xs text-slate-600" data-testid="funnel-adjusted-p-footnote">
          {funnelAdjustedFootnote(correctionMethod, confidenceLevel)}
        </p>
      )}
      {views.some((v) => v.of) && (
        <p className="mt-3 text-xs text-slate-600" data-testid="of-previous-footnote">
          {users === 'activated' ? OF_PREVIOUS_FOOTNOTE_ACTIVATED : OF_PREVIOUS_FOOTNOTE}
        </p>
      )}
      {intervalNoted && (
        <p className="mt-3 text-xs text-slate-600" data-testid="interval-footnote">
          {intervalFootnote(
            confidenceLevel,
            views.some((v) => v.adjustedShown),
          )}
        </p>
      )}
      {impactShown && (
        <p className="mt-3 text-xs text-slate-600" data-testid="impact-footnote">
          {IMPACT_FOOTNOTE}
        </p>
      )}
      {MEAN_FOOTNOTES.map(([type, Footnote]) => {
        const ofType = metrics.filter((m) => m.metric_type === type && analysedAsMean(m));
        return ofType.length > 0 ? <Footnote key={type} metrics={ofType} users={users} /> : null;
      })}
      {metrics.map((m) => {
        const buyers = buyersWithNoValue(m);
        return buyers === null ? null : (
          <NoValueNote
            key={m.metric_id}
            metric={m}
            buyers={buyers}
            eventName={eventNames?.[m.metric_id]}
          />
        );
      })}
    </div>
  );
}
