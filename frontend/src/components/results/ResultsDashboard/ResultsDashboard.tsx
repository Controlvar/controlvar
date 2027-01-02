import React, { useState, useEffect, useCallback, useRef } from 'react';
import { ResultsService } from '@/services/results';
import { ExperimentsService } from '@/services/experiments';
import {
  BalancedGroupsResponse,
  BayesianResultsResponse,
  CorrectionMethod,
  ExperimentResultsResponse,
  DailyResultsResponse,
  SampleSizeOverrides,
  SampleSizeResult,
  DimensionalBreakdownResponse,
  MetricAnalysis,
  MetricResult,
  SegmentResultsResponse,
} from '@/types/results';
import { useSegmentList } from '@/hooks/useSegmentList';
import { useOptionalAuth } from '@/contexts/AuthContext';
import { useEffectivePermissions } from '@/contexts/EffectivePermissionsContext';
import { canCreateSegments } from '@/utils/segmentPermissions';
import {
  BAYESIAN_SEGMENT_NOTE,
  CSV_NOTE,
  PICKER_ID,
  ResultsSegmentPicker,
  SegmentBanner,
  SegmentSrmNotices,
  segmentResultsErrorMessage,
  segmentStatusText,
  tabNote,
  withoutEmptyArmChanges,
  zeroStateText,
} from './SavedSegment';
import { BalanceWithin } from '@/types/experiments';
import {
  analysedAsMean,
  isKnownAnalysis,
  meanDescription,
  meanLabelForType,
  rateDescription,
  unknownAnalysisLine,
} from '@/components/results/shared/resultFormat';
import { SequentialTestingResponse } from '@/types/sequential';
import { ExperimentSummary } from './ExperimentSummary';
import { decisionAlsoNeeds } from './DecisionCard';
import { SrmNotice } from './SrmNotice';
import {
  ACTIVATION_NO_BREAKDOWNS,
  ACTIVATION_NO_SEGMENTS,
  ActivationSrmNotice,
  activationTabNote,
} from './Activation';
import { CountedUsersContext } from '@/components/results/shared/countedUsers';
import { ConversionWindowNotices } from './ConversionWindowNotice';
import { ResultsRefresh } from './ResultsRefresh';
import { RecordDecisionPanel } from './RecordDecisionPanel';
import { BayesianPanel } from '@/components/results/Bayesian/BayesianPanel';
import { SampleSizeMeter } from './SampleSizeMeter';
import { ConversionChart } from '@/components/results/Visualizations/ConversionChart';
import { TrendChart } from '@/components/results/Visualizations/TrendChart';
import { MetricComparisonTable } from '@/components/results/MetricComparison/MetricComparisonTable';
import { SequentialMonitor } from '@/components/results/Sequential/SequentialMonitor';
import { CupedResultsPanel } from '@/components/results/Cuped/CupedResultsPanel';
import { useCupedResults } from '@/components/results/Cuped/useCupedResults';
import {
  BALANCED_BREAKDOWN,
  BreakdownSelector,
  WEBSITE_BREAKDOWN_OPTIONS,
} from '@/components/results/Breakdowns/BreakdownSelector';
import { SegmentComparisonTable } from '@/components/results/Breakdowns/SegmentComparisonTable';
import { WebsiteBreakdownTable } from '@/components/results/Breakdowns/WebsiteBreakdownTable';
import { isVisualExperiment } from '@/components/experiments/visualDraft';
import { BalancedGroupsView } from '@/components/results/Breakdowns/BalancedGroupsView';
import { balancedOptionLabel, balances } from '@/components/results/Breakdowns/balancedGroups';
// EP-058: Real-time WebSocket Streaming Results
import { LiveResultsPanel } from '@/components/experiments/LiveResultsPanel';
import { ApiError } from '@/services/api';
import { useAuthConfig } from '@/contexts/AuthConfigContext';

interface ResultsDashboardProps {
  experimentId: string;
  /** The tab shown first (`/results/{id}?tab=breakdowns`); Overview when absent. */
  initialTab?: ResultsTab;
}

/** The experiment's stored settings, as `GET /results/{id}` takes them. */
export interface StoredAnalysisSettings {
  correction_method: CorrectionMethod;
  confidence_level: number;
}

/** What the results page reads from the experiment itself. */
interface ExperimentReading {
  settings: StoredAnalysisSettings | null;
  /** Undefined when the experiment could not be read. */
  bayesianEnabled: boolean | undefined;
  /** Undefined when the experiment could not be read. */
  sequentialEnabled: boolean | undefined;
  /**
   * Whether a lower value is better for the primary metric, the one the
   * sequential analysis runs on. Undefined when the experiment could not be
   * read, has no metric, or the metric is not a conversion (an older server's
   * analysis then compares the share of users who sent the event, not the
   * metric's value). A server that compares a mean says so in the analysis's
   * `analysis`, and the tab reads `metricReadings` instead.
   */
  lowerIsBetter: boolean | undefined;
  /**
   * Each metric's type and direction by metric id, for the sequential
   * analysis of a mean metric (`analysis: "mean"` names its `metric_id`).
   * Empty when the experiment could not be read.
   */
  metricReadings: Record<string, MetricReading>;
  /**
   * Each metric's event name by metric id (a result's metric_id is the
   * metric's id), so a note can name the event. Empty when the experiment
   * could not be read.
   */
  eventNames: Record<string, string>;
  /**
   * What the experiment balances its split within (#448), or null when it
   * balances nothing, or could not be read: its Breakdowns tab then is as it
   * always was.
   */
  balanceWithin: BalanceWithin | null;
  /**
   * The stored variance-reduction method when it is `cuped` or `cuped_plus`:
   * the only experiments whose results have a CUPED tab. Null for any other
   * method, none stored, or an experiment that could not be read.
   */
  cupedMethod: 'cuped' | 'cuped_plus' | null;
  /** Each variant's name by id (the CUPED tab's "vs {control}"). */
  variantNames: Record<string, string>;
  /**
   * Whether it is a visual experiment (#1545): its Breakdowns tab then offers
   * the website details. False when the experiment could not be read.
   */
  visual: boolean;
  /**
   * The variants given 0% of the traffic, by name (#2598): the decision card
   * says they keep its checks from being met. Empty when none, or when the
   * experiment could not be read.
   */
  zeroArms: string[];
}

/**
 * The names of the variants with no share of the traffic: an allocation of 0
 * or less, or null, which the server reads as 0. An answer without the field
 * names none.
 */
function zeroArmsOf(variants: { name?: string; traffic_allocation?: number | null }[] | undefined): string[] {
  return (variants ?? [])
    .filter(
      (v) =>
        typeof v.name === 'string' &&
        (v.traffic_allocation === null || (typeof v.traffic_allocation === 'number' && v.traffic_allocation <= 0)),
    )
    .map((v) => v.name as string);
}

/** The method of the experiment's `variance_reduction_config`, when it uses CUPED. */
function cupedMethodOf(config: unknown): 'cuped' | 'cuped_plus' | null {
  const method =
    config && typeof config === 'object' ? (config as { method?: unknown }).method : undefined;
  return method === 'cuped' || method === 'cuped_plus' ? method : null;
}

/** Each variant's name by its id. */
function variantNamesOf(variants: { id?: string; name?: string }[] | undefined): Record<string, string> {
  const names: Record<string, string> = {};
  for (const v of variants ?? []) {
    if (typeof v.id === 'string' && typeof v.name === 'string' && v.name) names[v.id] = v.name;
  }
  return names;
}

/** A metric's type and whether a lower value is better. */
interface MetricReading {
  metricType: string;
  lowerIsBetter: boolean;
}

/**
 * Each metric's type and direction by its id. The API always sends
 * `lower_is_better`; a missing value is its default, false.
 */
function metricReadingsOf(
  metrics: { id?: string; metric_type?: string; lower_is_better?: boolean }[],
): Record<string, MetricReading> {
  const readings: Record<string, MetricReading> = {};
  for (const m of metrics) {
    if (typeof m.id === 'string' && typeof m.metric_type === 'string') {
      readings[m.id] = { metricType: m.metric_type, lowerIsBetter: m.lower_is_better ?? false };
    }
  }
  return readings;
}

/**
 * What the Sequential tab says about the metric its analysis compared. For a
 * mean (`analysis: "mean"`) that is the metric `metric_id` names: its
 * direction, and its label ("revenue per user"), since the interval is then in
 * the metric's unit. Otherwise the primary conversion's direction, as before.
 */
function sequentialMetricProps(
  sequential: SequentialTestingResponse,
  lowerIsBetter: boolean | undefined,
  metricReadings: Record<string, MetricReading>,
): { lowerIsBetter: boolean | undefined; meanLabel?: string } {
  if (sequential.analysis !== 'mean') return { lowerIsBetter };
  const reading = sequential.metric_id ? metricReadings[sequential.metric_id] : undefined;
  return {
    lowerIsBetter: reading?.lowerIsBetter,
    meanLabel: meanLabelForType(reading?.metricType ?? ''),
  };
}

/** Each metric's event name by its id; metrics without one are left out. */
function eventNamesOf(metrics: { id?: string; event_name?: string }[]): Record<string, string> {
  const names: Record<string, string> = {};
  for (const m of metrics) {
    if (typeof m.id === 'string' && typeof m.event_name === 'string' && m.event_name) {
      names[m.id] = m.event_name;
    }
  }
  return names;
}

/**
 * The experiment's stored settings (null when the experiment cannot be read
 * or does not carry them) and its Bayesian setting. Never throws: without
 * them the results are still asked for, and the server uses the stored
 * settings itself.
 */
async function readExperiment(experimentId: string): Promise<ExperimentReading> {
  try {
    const experiment = await ExperimentsService.get(experimentId);
    const bayesianEnabled =
      typeof experiment?.bayesian_enabled === 'boolean' ? experiment.bayesian_enabled : undefined;
    const sequentialEnabled =
      typeof experiment?.sequential_testing_enabled === 'boolean'
        ? experiment.sequential_testing_enabled
        : undefined;
    // The same metric the server picks for the sequential analysis: the
    // primary one, else the first. The server lists `metrics` by name in
    // code-point order, as GET /results orders them after the primary, so that
    // is the metric the results lead with. The API always sends
    // `lower_is_better`; a missing value is its default, false.
    //
    // An older server's analysis counts the users who sent the metric's
    // event, whatever the metric_type, so its interval is a difference in the
    // share of users. Only for a conversion metric is that share the metric
    // itself; for a duration, count, revenue or custom metric a drop in it can
    // mean the event stopped firing, so the direction is left unknown and the
    // banner does not judge. A server that compares the metric's mean says
    // `analysis: "mean"`, and the tab reads that metric in `metricReadings`.
    const metrics = experiment?.metrics ?? [];
    const sequentialMetric = metrics.find((m) => m.is_primary) ?? metrics[0];
    const lowerIsBetter =
      sequentialMetric && sequentialMetric.metric_type === 'conversion'
        ? (sequentialMetric.lower_is_better ?? false)
        : undefined;
    const eventNames = eventNamesOf(metrics);
    const metricReadings = metricReadingsOf(metrics);
    const balance = experiment?.balance_within;
    const balanceWithin = balances(balance) ? balance : null;
    const cupedMethod = cupedMethodOf(experiment?.variance_reduction_config);
    const variantNames = variantNamesOf(experiment?.variants);
    const visual = experiment ? isVisualExperiment(experiment) : false;
    const zeroArms = zeroArmsOf(experiment?.variants);
    if (experiment?.correction_method && typeof experiment.confidence_level === 'number') {
      return {
        settings: {
          correction_method: experiment.correction_method,
          confidence_level: experiment.confidence_level,
        },
        bayesianEnabled,
        sequentialEnabled,
        lowerIsBetter,
        metricReadings,
        eventNames,
        balanceWithin,
        cupedMethod,
        variantNames,
        visual,
        zeroArms,
      };
    }
    return {
      settings: null,
      bayesianEnabled,
      sequentialEnabled,
      lowerIsBetter,
      metricReadings,
      eventNames,
      balanceWithin,
      cupedMethod,
      variantNames,
      visual,
      zeroArms,
    };
  } catch {
    // Fall through: the results request goes without settings.
  }
  return {
    settings: null,
    bayesianEnabled: undefined,
    sequentialEnabled: undefined,
    lowerIsBetter: undefined,
    metricReadings: {},
    eventNames: {},
    balanceWithin: null,
    cupedMethod: null,
    variantNames: {},
    visual: false,
    zeroArms: [],
  };
}

export const RESULTS_LOAD_FAILED = 'The results could not be loaded.';
export const RESULTS_NOT_FOUND = 'No results were found for this experiment.';
export const RESULTS_FORBIDDEN = 'You do not have access to these results.';
/** A breakdown request that failed. Fixed words: the server's text is never shown. */
export const BREAKDOWN_FAILED =
  'The breakdown could not be computed. Try again; if it keeps failing, check the API logs.';
export const RESULTS_SERVER_ERROR =
  'The server could not compute the results. Try again; if it keeps failing, check the API logs.';

/** The Trends tab's text when the daily series could not be loaded. */
export const DAILY_LOAD_FAILED =
  'The daily series could not be loaded. The other tabs are not affected.';
export const DAILY_BUSY =
  'Another daily series is being computed on the server. Try again in a few seconds.';

/**
 * The daily series, or why it could not be loaded: its failure is the Trends
 * tab's, never the page's.
 */
async function loadDaily(
  experimentId: string,
): Promise<{ daily: DailyResultsResponse | null; error: string | null }> {
  try {
    return { daily: await ResultsService.getDailyResults(experimentId), error: null };
  } catch (e) {
    const busy = e instanceof ApiError && e.status === 503;
    return { daily: null, error: busy ? DAILY_BUSY : DAILY_LOAD_FAILED };
  }
}

/**
 * Fixed copy for a failed results load. The server's text is never shown: a
 * 5xx body can carry a stack trace, and a 4xx detail can be out of date. An
 * unreachable API keeps its own message, which the dashboard writes itself.
 */
export function resultsErrorMessage(e: unknown): string {
  if (e instanceof ApiError) {
    if (e.status === 0) return e.message;
    if (e.status === 404) return RESULTS_NOT_FOUND;
    if (e.status === 403) return RESULTS_FORBIDDEN;
    if (e.status >= 500) return RESULTS_SERVER_ERROR;
  }
  return RESULTS_LOAD_FAILED;
}

type Tab = 'overview' | 'trends' | 'sample-size' | 'sequential' | 'cuped' | 'breakdowns' | 'live';
export type ResultsTab = Tab;

/**
 * The chart heading says what the bars are. A metric analysed as a mean is
 * headed by what it is per user ("revenue per user", "events per user",
 * "duration per user", "value per user"). A non-conversion metric a server
 * analysed as a share of users with an event (one older than #439) is headed
 * as that share, never as a "conversion rate" of its values.
 */
function primaryMetricHeading(metric: MetricResult): string {
  if (!isKnownAnalysis(metric)) return `${metric.metric_name} — ${unknownAnalysisLine(metric)}`;
  if (analysedAsMean(metric)) return `${metric.metric_name} — ${meanDescription(metric)}`;
  if (metric.metric_type === 'conversion') return `Conversion Rates — ${metric.metric_name}`;
  return `${metric.metric_name} — ${rateDescription(metric)}`;
}

/**
 * In the Bayesian panel, under its heading, when the primary metric is
 * analysed as a mean and the Bayesian block does not say `analysis` (an older
 * server): that analysis is of the share of users who sent the metric's
 * event. The panel shows it only then.
 */
function bayesianShareNote(metric: MetricResult, eventName?: string): React.ReactNode {
  return (
    <>
      The Bayesian analysis compares the share of users who sent{' '}
      {eventName ? <code>{eventName}</code> : `${metric.metric_name}'s event`}, not{' '}
      {meanDescription(metric)}.
    </>
  );
}

/**
 * What the Bayesian panel calls the mean it compares ("revenue per user"),
 * when the analysis compares means (`analysis: "mean"`): the label of the
 * metric `metric_id` names. Undefined otherwise, or when the results do not
 * carry that metric (the panel then says "mean per user").
 */
function bayesianMeanLabel(
  bayesian: BayesianResultsResponse | null | undefined,
  metrics: MetricResult[],
): string | undefined {
  if (bayesian?.analysis !== 'mean' || !bayesian.metric_id) return undefined;
  const metric = metrics.find((m) => m.metric_id === bayesian.metric_id);
  return metric ? meanDescription(metric) : undefined;
}

/**
 * What the Trends chart's points are per user ("revenue per user"), when the
 * daily series reads a mean (`analysis: "mean"`): the label of the metric
 * `metric_id` names, or "mean per user" when the results do not carry it.
 * Undefined for a series of rates, and from a server that does not say
 * `analysis`: the tab then keeps its rate heading.
 */
function trendMeanLabel(
  daily: DailyResultsResponse | null,
  metrics: MetricResult[],
): string | undefined {
  if (daily?.analysis !== 'mean') return undefined;
  const metric = metrics.find((m) => m.metric_id === daily.metric_id);
  return metric ? meanDescription(metric) : 'mean per user';
}

/**
 * How the results analysed the metric a sample-size plan is for, by its id:
 * the Sample Size tab's note then says what the results show for it. Undefined
 * when the plan names no metric the results carry.
 */
function analysisOf(
  metrics: MetricResult[],
  metricId: string | null | undefined,
): MetricAnalysis | 'unknown' | undefined {
  const metric = metricId ? metrics.find((m) => m.metric_id === metricId) : undefined;
  if (!metric) return undefined;
  if (!isKnownAnalysis(metric)) return 'unknown';
  return analysedAsMean(metric) ? 'mean' : 'proportion';
}

/** The Overview's chart and table for a saved segment's results (#1933). */
function SegmentOverview({
  results,
  eventNames,
}: {
  results: ExperimentResultsResponse;
  eventNames: Record<string, string>;
}) {
  const primary = results.metrics.find((m) => m.is_primary) ?? results.metrics[0];
  return (
    <>
      {primary && (
        <section aria-labelledby="segment-primary-metric-heading">
          <h3
            id="segment-primary-metric-heading"
            className="text-base font-semibold text-slate-800 mb-4"
          >
            {primaryMetricHeading(primary)}
          </h3>
          {isKnownAnalysis(primary) && (
            <ConversionChart
              variants={primary.variants}
              analysis={analysedAsMean(primary) ? 'mean' : 'proportion'}
              metricType={primary.metric_type}
            />
          )}
        </section>
      )}
      <section aria-label="Metric comparison">
        <h3 className="text-base font-semibold text-slate-800 mb-4">All Metrics</h3>
        <MetricComparisonTable
          metrics={results.metrics}
          confidenceLevel={results.confidence_level}
          correctionMethod={results.correction_method}
          eventNames={eventNames}
        />
      </section>
    </>
  );
}

function LoadingSkeleton() {
  return (
    <div className="space-y-6 animate-pulse" data-testid="loading-skeleton">
      <div className="h-36 bg-slate-200 rounded-xl" />
      <div className="h-8 bg-slate-200 rounded w-64" />
      <div className="h-72 bg-slate-200 rounded-xl" />
      <div className="h-48 bg-slate-200 rounded-xl" />
    </div>
  );
}

export function ResultsDashboard({ experimentId, initialTab }: ResultsDashboardProps) {
  const [results, setResults] = useState<ExperimentResultsResponse | null>(null);
  const [daily, setDaily] = useState<DailyResultsResponse | null>(null);
  // A daily series that could not be loaded fails its own tab, not the page:
  // a mean's series is computed one at a time and answers 503 while busy.
  const [dailyError, setDailyError] = useState<string | null>(null);
  // The sample size loads on its own, outside the page's Promise.all (#666):
  // when it fails, the Sample Size tab says so and the rest of the page renders.
  const [sampleSize, setSampleSize] = useState<SampleSizeResult | null>(null);
  const [sampleSizeLoading, setSampleSizeLoading] = useState(true);
  const [sampleSizeError, setSampleSizeError] = useState<string | null>(null);
  // What the user changed on the tab. Nothing is saved, and nothing goes in
  // the URL (#666): without overrides the server decides every input.
  const [sampleSizeOverrides, setSampleSizeOverrides] = useState<SampleSizeOverrides>({});
  const sampleSizeRequest = useRef(0);
  // The plan with the server's own inputs, for the Planned sample card
  // (#1244): what the user tries on the tab never changes the card. Undefined
  // while it loads, null when it could not be loaded.
  const [plannedSample, setPlannedSample] = useState<SampleSizeResult | null | undefined>(
    undefined,
  );
  const plannedSampleRequest = useRef(0);
  const [sequential, setSequential] = useState<SequentialTestingResponse | null>(null);
  const [lowerIsBetter, setLowerIsBetter] = useState<boolean | undefined>(undefined);
  const [metricReadings, setMetricReadings] = useState<Record<string, MetricReading>>({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [activeTab, setActiveTab] = useState<Tab>(initialTab ?? 'overview');
  // A read-only demo opens no live results stream (its API refuses the
  // socket), so the Live tab waits until `/auth/config` says this is not one.
  const { loading: configLoading, demo } = useAuthConfig();
  const live = !configLoading && !demo;
  // Issue #28: Breakdown state
  const [selectedBreakdown, setSelectedBreakdown] = useState<string | null>(null);
  const [breakdown, setBreakdown] = useState<DimensionalBreakdownResponse | null>(null);
  const [breakdownLoading, setBreakdownLoading] = useState(false);
  const [breakdownFailed, setBreakdownFailed] = useState(false);
  // #448: an experiment that balances its split within groups lists its
  // balanced groups first on Breakdowns, and the tab opens on them until the
  // user chooses something else.
  const [balanceWithin, setBalanceWithin] = useState<BalanceWithin | null>(null);
  const [balancedGroups, setBalancedGroups] = useState<BalancedGroupsResponse | null>(null);
  const breakdownChosen = useRef(false);
  // Only the latest breakdown request may write state, so a slow answer for
  // an earlier choice never lands on the one shown.
  const breakdownRequest = useRef(0);
  // The settings every results request sends (D49), once the experiment is read.
  const [stored, setStored] = useState<StoredAnalysisSettings | null>(null);
  const [bayesianEnabled, setBayesianEnabled] = useState<boolean | undefined>(undefined);
  const [eventNames, setEventNames] = useState<Record<string, string>>({});
  // #1933: one saved ID-list segment's results, in their own state. The
  // unfiltered results, daily series, sequential block and sample size are
  // never refetched or overwritten for it. Only the latest choice may write
  // state (a counter of its own, not the breakdown's).
  // The list is asked for when the picker is about to be used (a pointer over
  // it, focus, a key or a touch), not on every results load: a page that is
  // only read makes no extra request, and a list that fails never puts an
  // alert on it.
  const [segmentListWanted, setSegmentListWanted] = useState(false);
  const segmentList = useSegmentList(segmentListWanted);
  const auth = useOptionalAuth();
  const { effective } = useEffectivePermissions();
  const canCreateSegment = canCreateSegments(auth?.user, effective);
  const [segmentId, setSegmentId] = useState('');
  const [segmentResults, setSegmentResults] = useState<SegmentResultsResponse | null>(null);
  const [segmentLoading, setSegmentLoading] = useState(false);
  const [segmentError, setSegmentError] = useState<string | null>(null);
  const segmentRequest = useRef(0);
  // The CUPED tab exists only for an experiment whose stored method is cuped
  // or cuped_plus, and asks for nothing until it is first opened.
  const [cupedMethod, setCupedMethod] = useState<'cuped' | 'cuped_plus' | null>(null);
  const [variantNames, setVariantNames] = useState<Record<string, string>>({});
  // #1545: a visual experiment's Breakdowns tab offers the website details.
  const [visual, setVisual] = useState(false);
  // #2598: the variants with no share of the traffic, for the decision card.
  const [zeroArms, setZeroArms] = useState<string[]>([]);
  const cuped = useCupedResults(experimentId, cupedMethod !== null && activeTab === 'cuped');

  const fetchSampleSize = useCallback(async (overrides: SampleSizeOverrides = {}) => {
    // Only the latest request may write state, so a slow answer for an
    // earlier experiment never lands on this one.
    const request = ++sampleSizeRequest.current;
    const planned = Object.keys(overrides).length === 0;
    const plannedRequest = planned ? ++plannedSampleRequest.current : 0;
    setSampleSizeOverrides(overrides);
    setSampleSizeLoading(true);
    setSampleSizeError(null);
    try {
      // Only what the user changed is sent; with nothing changed, nothing is.
      const s = planned
        ? await ResultsService.getSampleSize(experimentId)
        : await ResultsService.getSampleSize(experimentId, overrides);
      if (planned && plannedRequest === plannedSampleRequest.current) setPlannedSample(s);
      if (request !== sampleSizeRequest.current) return;
      setSampleSize(s);
    } catch (e) {
      if (planned && plannedRequest === plannedSampleRequest.current) setPlannedSample(null);
      if (request !== sampleSizeRequest.current) return;
      setSampleSize(null);
      setSampleSizeError(e instanceof Error ? e.message : 'Request failed');
    } finally {
      if (request === sampleSizeRequest.current) setSampleSizeLoading(false);
    }
  }, [experimentId]);

  const fetchAll = useCallback(async () => {
    setLoading(true);
    setError(null);
    // Started alongside the results, but never awaited with them. A reload
    // starts from the server's inputs again: nothing typed on the tab is kept.
    setSampleSize(null);
    setPlannedSample(undefined);
    void fetchSampleSize();
    try {
      // The dashboard sends the experiment's stored correction and confidence
      // level. If the experiment cannot be read, the results are still asked
      // for, with no settings, and the server uses the stored ones.
      const experimentRequest = readExperiment(experimentId);
      const resultsRequest = experimentRequest.then((reading) => {
        const { settings } = reading;
        setStored(settings);
        setBayesianEnabled(reading.bayesianEnabled);
        setEventNames(reading.eventNames);
        setBalanceWithin(reading.balanceWithin);
        setCupedMethod(reading.cupedMethod);
        setVariantNames(reading.variantNames);
        setVisual(reading.visual);
        setZeroArms(reading.zeroArms);
        return settings
          ? ResultsService.getResults(experimentId, settings)
          : ResultsService.getResults(experimentId);
      });
      const [r, d] = await Promise.all([resultsRequest, loadDaily(experimentId)]);
      setResults(r);
      setDaily(d.daily);
      setDailyError(d.error);

      // The results carry the sequential block whenever sequential testing is
      // on. The dedicated route is asked only when the experiment says it is
      // on and the block is still missing (an API that does not embed it, or
      // an analysis that failed). When it is off, that route answers 404, and
      // asking it anyway logged a failed request on every results page (#919).
      // `readExperiment` never rejects, so this await is immediate.
      const { sequentialEnabled, lowerIsBetter: lower, metricReadings: readings } =
        await experimentRequest;
      setLowerIsBetter(lower);
      setMetricReadings(readings);
      if (r.sequential_testing) {
        setSequential(r.sequential_testing);
      } else if (sequentialEnabled === true) {
        try {
          setSequential(await ResultsService.getSequentialResults(experimentId));
        } catch {
          setSequential(null);
        }
      } else {
        setSequential(null);
      }
    } catch (e) {
      setError(resultsErrorMessage(e));
    } finally {
      setLoading(false);
    }
  }, [experimentId, fetchSampleSize]);

  // Issue #28: Fetch breakdown when dimension changes. `fresh` (Refresh
  // results) computes a key's breakdown now instead of taking the cached one.
  const fetchBreakdown = useCallback(async (dim: string | null, fresh = false) => {
    const request = ++breakdownRequest.current;
    if (!dim) {
      setBreakdown(null);
      setBalancedGroups(null);
      setBreakdownFailed(false);
      setBreakdownLoading(false);
      return;
    }
    setBreakdownLoading(true);
    setBreakdownFailed(false);
    try {
      if (dim === BALANCED_BREAKDOWN) {
        // The balanced groups use the experiment's stored settings themselves.
        const b = await ResultsService.getBalancedGroups(experimentId);
        if (request !== breakdownRequest.current) return;
        setBalancedGroups(b);
        setBreakdown(null);
      } else {
        const query = stored ? { breakdown: dim, ...stored } : { breakdown: dim };
        const r = fresh
          ? await ResultsService.getResults(experimentId, query, { fresh: true })
          : await ResultsService.getResults(experimentId, query);
        if (request !== breakdownRequest.current) return;
        setBreakdown(r.breakdown ?? null);
        setBalancedGroups(null);
      }
    } catch {
      // The server answers a breakdown it cannot compute with an error. It is
      // shown as one, in fixed words: the server's text is never put on the page.
      if (request !== breakdownRequest.current) return;
      setBreakdown(null);
      setBalancedGroups(null);
      setBreakdownFailed(true);
    } finally {
      if (request === breakdownRequest.current) setBreakdownLoading(false);
    }
  }, [experimentId, stored]);

  useEffect(() => {
    fetchAll();
  }, [fetchAll]);

  // Issue #28: fetch breakdown when selectedBreakdown changes
  useEffect(() => {
    fetchBreakdown(selectedBreakdown);
  }, [selectedBreakdown, fetchBreakdown]);

  // #448: the first time Breakdowns is open for a balanced experiment, it
  // shows the balanced groups, so they are asked for only once it is opened.
  const balanced = balanceWithin !== null;
  useEffect(() => {
    if (activeTab !== 'breakdowns' || !balanced || breakdownChosen.current) return;
    // Refused with an activation event (#2599): the tab says so instead.
    if (results?.activation) return;
    breakdownChosen.current = true;
    setSelectedBreakdown(BALANCED_BREAKDOWN);
  }, [activeTab, balanced, results?.activation]);

  const chooseBreakdown = useCallback((dim: string | null) => {
    breakdownChosen.current = true;
    setSelectedBreakdown(dim);
  }, []);

  const segmentName = useCallback(
    (id: string) => segmentList.segments.find((s) => s.id === id)?.name ?? 'this segment',
    [segmentList.segments],
  );

  // #1933: one request for the chosen segment, with the stored settings. "All
  // users" sends nothing: the unfiltered results are still in state.
  const fetchSegment = useCallback(
    async (id: string) => {
      const request = ++segmentRequest.current;
      setSegmentResults(null);
      setSegmentError(null);
      if (!id) {
        setSegmentLoading(false);
        return;
      }
      setSegmentLoading(true);
      try {
        const r = stored
          ? await ResultsService.getSegmentResults(experimentId, id, stored)
          : await ResultsService.getSegmentResults(experimentId, id);
        if (request !== segmentRequest.current) return;
        setSegmentResults(r);
      } catch (e) {
        if (request !== segmentRequest.current) return;
        setSegmentError(segmentResultsErrorMessage(e, segmentName(id)));
      } finally {
        if (request === segmentRequest.current) setSegmentLoading(false);
      }
    },
    [experimentId, stored, segmentName],
  );

  const chooseSegment = useCallback(
    (id: string) => {
      setSegmentId(id);
      void fetchSegment(id);
    },
    [fetchSegment],
  );

  // Refresh results (ResultsRefresh). Every panel that shows the experiment's
  // data is asked again at once. The results and Trends stay on screen until
  // the new ones arrive; a chosen segment, a breakdown and the CUPED tab show
  // their own loading state while they are asked again:
  // - the results (summary card, sample ratio and window lines, Overview,
  //   Bayesian panel) are computed now, with the stored settings the page
  //   already read: a refresh does not read the experiment again, so settings
  //   changed since the page loaded need a reload;
  // - the Sequential tab takes the new results' block or, when they carry
  //   none and the page showed one, its own route's answer again;
  // - the Trends series is asked again;
  // - a breakdown by a key is computed now, and the balanced groups are asked
  //   again, both through the breakdown's request counter;
  // - a chosen segment's results are asked again;
  // - the Sample Size tab is asked again with what was typed on it, and the
  //   Planned sample card with nothing typed;
  // - the CUPED tab is asked again once it has been opened.
  // Only the latest refresh or page load may write the results.
  const refreshRequest = useRef(0);
  useEffect(() => {
    if (loading) refreshRequest.current += 1;
  }, [loading]);

  const refreshPlannedSample = useCallback(async () => {
    const request = ++plannedSampleRequest.current;
    try {
      const s = await ResultsService.getSampleSize(experimentId);
      if (request === plannedSampleRequest.current) setPlannedSample(s);
    } catch {
      if (request === plannedSampleRequest.current) setPlannedSample(null);
    }
  }, [experimentId]);

  const refreshCuped = cuped.state.status !== 'idle' ? cuped.retry : null;

  const refresh = useCallback(async () => {
    const request = ++refreshRequest.current;
    if (selectedBreakdown) void fetchBreakdown(selectedBreakdown, true);
    if (segmentId) void fetchSegment(segmentId);
    void fetchSampleSize(sampleSizeOverrides);
    if (Object.keys(sampleSizeOverrides).length > 0) void refreshPlannedSample();
    if (refreshCuped) void refreshCuped();
    let r: ExperimentResultsResponse;
    let d: DailyResultsResponse;
    try {
      [r, d] = await Promise.all([
        stored
          ? ResultsService.getResults(experimentId, stored, { fresh: true })
          : ResultsService.getResults(experimentId, undefined, { fresh: true }),
        ResultsService.getDailyResults(experimentId),
      ]);
    } catch (e) {
      if (request !== refreshRequest.current) return;
      // As on a page load, no access or no experiment replaces the page.
      if (e instanceof ApiError && (e.status === 403 || e.status === 404)) {
        setError(resultsErrorMessage(e));
        return;
      }
      throw e;
    }
    if (request !== refreshRequest.current) return;
    setResults(r);
    setDaily(d);
    if (r.sequential_testing) {
      setSequential(r.sequential_testing);
    } else if (sequential) {
      try {
        const s = await ResultsService.getSequentialResults(experimentId);
        if (request === refreshRequest.current) setSequential(s);
      } catch {
        if (request === refreshRequest.current) setSequential(null);
      }
    }
  }, [
    experimentId,
    stored,
    sequential,
    selectedBreakdown,
    fetchBreakdown,
    segmentId,
    fetchSegment,
    sampleSizeOverrides,
    fetchSampleSize,
    refreshPlannedSample,
    refreshCuped,
  ]);

  // The request-state buttons unmount; focus goes to the picker, never the page.
  const focusPicker = () => document.getElementById(PICKER_ID)?.focus();

  if (loading) return <LoadingSkeleton />;

  if (error) {
    return (
      <div
        className="text-center py-16 space-y-4"
        data-testid="error-state"
        role="alert"
      >
        <p className="text-red-600 font-medium">{error}</p>
        <button
          onClick={fetchAll}
          className="px-4 py-2 bg-blue-600 text-white rounded-lg hover:bg-blue-700"
        >
          Retry
        </button>
      </div>
    );
  }

  if (!results) return null;

  const primaryMetric = results.metrics.find((m) => m.is_primary) ?? results.metrics[0];
  const primaryAsMean = primaryMetric ? analysedAsMean(primaryMetric) : false;
  const dailyMeanLabel = trendMeanLabel(daily, results.metrics);
  // What the Breakdowns tab shows for the choice: a balanced experiment's
  // balanced groups, or a breakdown by a key.
  const showsBalanced = selectedBreakdown === BALANCED_BREAKDOWN;
  const shownBreakdown = showsBalanced ? balancedGroups : breakdown;

  const TABS: { id: Tab; label: string }[] = [
    { id: 'overview', label: 'Overview' },
    ...(live ? [{ id: 'live' as Tab, label: '⚡ Live' }] : []),
    { id: 'trends', label: 'Trends' },
    { id: 'sample-size', label: 'Sample Size' },
    ...(sequential ? [{ id: 'sequential' as Tab, label: 'Sequential' }] : []),
    ...(cupedMethod ? [{ id: 'cuped' as Tab, label: 'CUPED (beta)' }] : []),
    { id: 'breakdowns', label: 'Breakdowns' },
  ];

  // #1933: what a chosen segment shows. Its results replace the summary card
  // and the Overview only once they arrived and count someone; while they
  // load, fail or count nobody, a state replaces them, and never the
  // unfiltered numbers under the segment's label.
  const chosenName = segmentId ? segmentName(segmentId) : null;
  const segmentShown = segmentId && segmentResults && !segmentLoading ? segmentResults : null;
  const zeroState = segmentShown ? zeroStateText(segmentShown) : null;
  const segmentCounted = segmentShown && !zeroState ? segmentShown : null;
  const segmentAsResults: ExperimentResultsResponse | null = segmentCounted
    ? {
        ...segmentCounted,
        metrics: withoutEmptyArmChanges(segmentCounted.metrics),
        sequential_testing: null,
        bayesian_results: null,
        breakdown: null,
      }
    : null;
  const segmentSrmWarning =
    segmentCounted !== null &&
    (segmentCounted.srm?.warning === true ||
      results.srm?.warning === true ||
      segmentCounted.segment.experiment_srm_warning === true);
  const statusText = segmentStatusText(
    chosenName,
    segmentLoading ? 'loading' : segmentShown ? 'ready' : 'other',
    segmentShown?.summary.total_users,
  );
  // The note at the top of every tab but the Overview: whom it counts, for an
  // experiment with an activation event (#2599), which has no segment results;
  // or "all users" under a saved segment.
  const activation = results.activation ?? null;
  const allUsersNote = activation ? (
    <p className="mb-4 text-sm text-slate-700 break-words" data-testid="activation-tab-note">
      {activeTab === 'breakdowns' ? ACTIVATION_NO_BREAKDOWNS : activationTabNote(activation.event_name)}
    </p>
  ) : chosenName ? (
    <p className="mb-4 text-sm text-slate-700" data-testid="segment-tab-note">
      {tabNote(chosenName)}
    </p>
  ) : null;

  const page = (
    <div className="space-y-6" data-testid="results-dashboard">
      <ResultsRefresh computedAt={results.computed_at} onRefresh={refresh} />

      <div className="space-y-2">
        {activation ? (
          <p className="text-sm text-slate-700" data-testid="activation-no-segments">
            {ACTIVATION_NO_SEGMENTS}
          </p>
        ) : (
          <ResultsSegmentPicker
            value={segmentId}
            onChange={chooseSegment}
            state={segmentList.state}
            segments={segmentList.segments}
            onRetry={segmentList.retry}
            canCreate={canCreateSegment}
            onEngage={() => setSegmentListWanted(true)}
          />
        )}
        <p role="status" aria-live="polite" className="sr-only" data-testid="segment-status">
          {statusText}
        </p>
        {chosenName && (
          <p className="text-sm text-slate-700" data-testid="segment-csv-note">
            {CSV_NOTE}
          </p>
        )}
      </div>

      {!segmentId && (
        <>
          <ExperimentSummary
            experiment={results}
            stored={stored}
            onOpenSampleSize={() => setActiveTab('sample-size')}
            plannedSample={plannedSample}
            zeroArms={zeroArms}
          />
          {activation ? (
            <ActivationSrmNotice srm={results.srm} metrics={results.metrics} activation={activation} />
          ) : (
            <SrmNotice srm={results.srm} metrics={results.metrics} />
          )}
          <ConversionWindowNotices results={results} />
          <RecordDecisionPanel experimentId={experimentId} results={results} />
        </>
      )}

      {segmentId && segmentLoading && (
        <div
          className="h-36 bg-slate-200 rounded-xl animate-pulse"
          data-testid="segment-loading"
          aria-hidden="true"
        />
      )}

      {segmentId && !segmentLoading && segmentError && (
        <div className="space-y-3" data-testid="segment-error">
          <div role="alert" className="rounded-lg border border-red-200 bg-red-50 px-4 py-3">
            <p className="text-sm text-red-700">{segmentError}</p>
          </div>
          <div className="flex gap-2">
            <button
              type="button"
              onClick={() => {
                focusPicker();
                void fetchSegment(segmentId);
              }}
              className="rounded border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-800 hover:bg-slate-50"
            >
              Try again
            </button>
            <button
              type="button"
              onClick={() => {
                focusPicker();
                chooseSegment('');
              }}
              className="rounded border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-800 hover:bg-slate-50"
            >
              Show all users
            </button>
          </div>
        </div>
      )}

      {zeroState && (
        <p className="text-sm text-slate-700" data-testid="segment-zero">
          {zeroState}
        </p>
      )}

      {segmentCounted && segmentAsResults && (
        <>
          <SegmentBanner
            name={segmentCounted.segment.name}
            users={segmentCounted.summary.total_users}
            archived={segmentCounted.segment.status === 'archived'}
          />
          <ExperimentSummary
            experiment={segmentAsResults}
            stored={stored}
            onOpenSampleSize={() => setActiveTab('sample-size')}
            plannedSample={plannedSample}
            segment={{ name: segmentCounted.segment.name, srmWarning: segmentSrmWarning }}
          />
          <SegmentSrmNotices
            allUsers={results.srm}
            allUsersMetrics={results.metrics}
            segment={segmentCounted}
          />
          {/* The members' own counts. */}
          <ConversionWindowNotices results={segmentCounted} />
        </>
      )}

      {/* Tab navigation. On a phone the tabs are wider than the screen, so
          the row scrolls inside itself rather than widening the page. */}
      <nav
        className="flex gap-1 overflow-x-auto border-b border-slate-200"
        aria-label="Results sections"
        role="tablist"
      >
        {TABS.map((tab) => (
          <button
            key={tab.id}
            role="tab"
            aria-selected={activeTab === tab.id}
            aria-controls={`panel-${tab.id}`}
            onClick={() => setActiveTab(tab.id)}
            className={`px-4 py-2 text-sm font-medium rounded-t border-b-2 transition-colors ${
              activeTab === tab.id
                ? 'border-blue-600 text-blue-600'
                : 'border-transparent text-slate-600 hover:text-slate-900 hover:border-slate-300'
            }`}
          >
            {tab.label}
          </button>
        ))}
      </nav>

      {/* Tab panels */}
      <div id={`panel-${activeTab}`} role="tabpanel">
        {/* EP-058: Live streaming results panel */}
        {activeTab === 'live' && live && (
          <section aria-label="Live streaming results" data-testid="live-tab-panel">
            {allUsersNote}
            <LiveResultsPanel experimentId={experimentId} metrics={results.metrics} />
          </section>
        )}

        {/* #1933: the Overview of a saved segment's results. The Bayesian
            analysis is not computed for it. */}
        {activeTab === 'overview' && segmentAsResults && (
          <div className="space-y-8" data-testid="segment-overview">
            {!segmentAsResults.metrics.length ? (
              <p className="text-slate-500 text-sm">No metrics available</p>
            ) : (
              <SegmentOverview results={segmentAsResults} eventNames={eventNames} />
            )}
            <p className="text-sm text-slate-700" data-testid="segment-bayesian-note">
              {BAYESIAN_SEGMENT_NOTE}
            </p>
          </div>
        )}

        {activeTab === 'overview' && !segmentId && (
          <div className="space-y-8">
            {/* No data guard */}
            {!results.metrics.length ? (
              <p className="text-slate-500 text-sm">No metrics available</p>
            ) : (
              <>
                {primaryMetric && (
                  <section aria-labelledby="primary-metric-heading">
                    <h3
                      id="primary-metric-heading"
                      className="text-base font-semibold text-slate-800 mb-4"
                    >
                      {primaryMetricHeading(primaryMetric)}
                    </h3>
                    {isKnownAnalysis(primaryMetric) && (
                      <ConversionChart
                        variants={primaryMetric.variants}
                        analysis={primaryAsMean ? 'mean' : 'proportion'}
                        metricType={primaryMetric.metric_type}
                      />
                    )}
                  </section>
                )}
                <section aria-label="Metric comparison">
                  <h3 className="text-base font-semibold text-slate-800 mb-4">
                    All Metrics
                  </h3>
                  <MetricComparisonTable
                    metrics={results.metrics}
                    confidenceLevel={results.confidence_level}
                    correctionMethod={results.correction_method}
                    eventNames={eventNames}
                  />
                </section>
              </>
            )}
            <BayesianPanel
              bayesian={results.bayesian_results}
              bayesianEnabled={bayesianEnabled}
              srmWarning={results.srm?.warning === true}
              note={
                primaryMetric && primaryAsMean
                  ? bayesianShareNote(primaryMetric, eventNames[primaryMetric.metric_id])
                  : undefined
              }
              meanLabel={bayesianMeanLabel(results.bayesian_results, results.metrics)}
              experimentStatus={results.status}
            />
          </div>
        )}

        {activeTab === 'trends' && (
          <section aria-label="Trends over time">
            {allUsersNote}
            <h3 className="text-base font-semibold text-slate-800 mb-4">
              {dailyMeanLabel ? `Daily Trends — ${dailyMeanLabel}` : 'Daily Trends'}
            </h3>
            {dailyError ? (
              <div className="space-y-3 text-sm" data-testid="trend-error" role="alert">
                <p className="text-red-700 font-medium">{dailyError}</p>
                <button
                  type="button"
                  onClick={() =>
                    void loadDaily(experimentId).then((d) => {
                      setDaily(d.daily);
                      setDailyError(d.error);
                    })
                  }
                  className="px-3 py-1.5 bg-blue-600 text-white rounded-lg hover:bg-blue-700"
                >
                  Try again
                </button>
              </div>
            ) : (
              <TrendChart
                series={daily?.series ?? []}
                analysis={daily?.analysis}
                meanLabel={dailyMeanLabel}
              />
            )}
          </section>
        )}

        {activeTab === 'sample-size' && (
          <section
            className="max-w-lg"
            aria-label="Sample size adequacy"
          >
            {allUsersNote}
            <h3 className="text-base font-semibold text-slate-800 mb-4">
              Sample Size Analysis
            </h3>
            {sampleSizeLoading && !sampleSize ? (
              <div
                className="h-24 bg-slate-200 rounded-xl animate-pulse"
                data-testid="sample-size-loading"
                aria-label="Loading the sample size"
              />
            ) : sampleSizeError || !sampleSize ? (
              <div
                className="space-y-3 text-sm"
                data-testid="sample-size-error"
                role="alert"
              >
                <p className="text-red-700 font-medium">
                  The sample size could not be loaded. The other tabs are not affected.
                </p>
                {sampleSizeError && (
                  <p className="text-slate-600">{sampleSizeError}</p>
                )}
                <button
                  type="button"
                  onClick={() => void fetchSampleSize(sampleSizeOverrides)}
                  className="px-3 py-1.5 bg-blue-600 text-white rounded-lg hover:bg-blue-700"
                >
                  Try again
                </button>
              </div>
            ) : (
              <SampleSizeMeter
                data={sampleSize}
                eventName={sampleSize.metric_id ? eventNames[sampleSize.metric_id] : undefined}
                resultsAnalysis={analysisOf(results.metrics, sampleSize.metric_id)}
                overrides={sampleSizeOverrides}
                onRecalculate={(o) => void fetchSampleSize(o)}
                recalculating={sampleSizeLoading}
              />
            )}
          </section>
        )}

        {activeTab === 'sequential' && sequential && (
          <section aria-label="Sequential testing">
            {allUsersNote}
            <h3 className="text-base font-semibold text-slate-800 mb-4">
              Sequential Testing Monitor
            </h3>
            <SequentialMonitor
              data={sequential}
              {...sequentialMetricProps(sequential, lowerIsBetter, metricReadings)}
              srmWarning={results.srm?.warning === true}
              variantCount={results.metrics[0]?.variants.length}
              decisionAlsoNeeds={decisionAlsoNeeds(results.summary.decision)}
            />
          </section>
        )}

        {activeTab === 'cuped' && cupedMethod && (
          <>
            {allUsersNote}
            <CupedResultsPanel
              state={cuped.state}
              onRetry={() => void cuped.retry()}
              controlNames={variantNames}
            />
          </>
        )}

        {/* Issue #28: Breakdowns tab */}
        {activeTab === 'breakdowns' && (
          <section aria-label="Segment breakdowns">
            {allUsersNote}
            {!activation && (
              <div className="space-y-6">
                <div>
                  <h3 className="text-base font-semibold text-slate-800 mb-4">
                    Segment Breakdowns
                  </h3>
                  <BreakdownSelector
                    value={selectedBreakdown}
                    onChange={chooseBreakdown}
                    balancedLabel={balanceWithin ? balancedOptionLabel(balanceWithin) : undefined}
                    options={visual ? WEBSITE_BREAKDOWN_OPTIONS : undefined}
                  />
                </div>

                {breakdownLoading && (
                  <div className="animate-pulse space-y-2">
                    <div className="h-8 bg-slate-200 rounded w-full" />
                    <div className="h-48 bg-slate-200 rounded w-full" />
                  </div>
                )}

                {!breakdownLoading && !showsBalanced && breakdown && !visual && (
                  <SegmentComparisonTable breakdown={breakdown} metrics={results.metrics} />
                )}

                {!breakdownLoading && !showsBalanced && breakdown && visual && (
                  <WebsiteBreakdownTable
                    key={breakdown.dimension}
                    breakdown={breakdown}
                    metrics={results.metrics}
                  />
                )}

                {!breakdownLoading && showsBalanced && balancedGroups && balanceWithin && (
                  <BalancedGroupsView
                    setting={balanceWithin}
                    data={balancedGroups}
                    metrics={results.metrics}
                  />
                )}

                {!breakdownLoading && breakdownFailed && selectedBreakdown && (
                  <div className="space-y-3" data-testid="breakdown-failed">
                    <div
                      role="alert"
                      className="rounded-lg border border-red-200 bg-red-50 px-4 py-3"
                    >
                      <p className="text-sm text-red-700">{BREAKDOWN_FAILED}</p>
                    </div>
                    <button
                      type="button"
                      onClick={() => {
                        // The button unmounts while the request runs; hand focus
                        // to the select (which keeps it) so it never drops to the page.
                        document.getElementById('breakdown-selector')?.focus();
                        void fetchBreakdown(selectedBreakdown);
                      }}
                      className="rounded border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-800 hover:bg-slate-50 focus:border-blue-500 focus:outline-none focus:ring-1 focus:ring-blue-500"
                    >
                      Try again
                    </button>
                  </div>
                )}

                {!breakdownLoading && !breakdownFailed && !shownBreakdown && selectedBreakdown && (
                  <p className="text-sm text-slate-500">
                    No breakdown data available for the selected dimension.
                  </p>
                )}

                {!selectedBreakdown && (
                  <p className="text-sm text-slate-500">
                    Select a dimension above to view segment-level results.
                  </p>
                )}
              </div>
            )}
          </section>
        )}
      </div>
    </div>
  );

  return (
    <CountedUsersContext.Provider value={activation ? 'activated' : 'assigned'}>{page}</CountedUsersContext.Provider>
  );
}
