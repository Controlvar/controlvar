/**
 * One vocabulary across the results tabs (#2214).
 *
 * Every tab of a revenue or count primary metric names what it shows by the
 * metric's mean per user ("revenue per user", "events per user"), the words
 * resultFormat's helpers build: the Overview (its heading and the Bayesian
 * panel), Trends, Sample Size, Sequential, Breakdowns and Live. Each view's
 * response says `analysis: "mean"`, as this server's does.
 *
 * A conversion primary metric, and a revenue metric from a server older than
 * `analysis` (which compared the share of users with at least one event), show
 * no per-user label on any tab: their Overview heading keeps its words
 * ("Conversion Rates — Checkout", "Order value — share of users with at least
 * one event"), and every other tab its text, which the literals below were
 * read from. The CUPED tab is not covered here.
 */
import React from 'react';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ResultsDashboard } from '@/components/results/ResultsDashboard/ResultsDashboard';
import { ResultsService } from '@/services/results';
import { ExperimentsService } from '@/services/experiments';
import * as streamHook from '@/hooks/useExperimentStream';
import {
  BayesianResultsResponse,
  DailyResultsResponse,
  DimensionalBreakdownResponse,
  ExperimentResultsResponse,
  MetricResult,
  SampleSizeResult,
  StatisticalTestUsed,
} from '@/types/results';
import { SequentialTestingResponse } from '@/types/sequential';

jest.mock('@/services/results');
jest.mock('@/services/experiments');
jest.mock('@/hooks/useExperimentStream');

const mockGetResults = ResultsService.getResults as jest.Mock;
const mockGetDailyResults = ResultsService.getDailyResults as jest.Mock;
const mockGetSampleSize = ResultsService.getSampleSize as jest.Mock;
const mockGetExperiment = ExperimentsService.get as jest.Mock;
const mockUseExperimentStream = streamHook.useExperimentStream as jest.MockedFunction<
  typeof streamHook.useExperimentStream
>;

/** What one fixture is, and what its views' responses say. */
interface Fixture {
  name: string;
  metricType: MetricResult['metric_type'];
  /** Every view's `analysis`; absent for a server older than the field. */
  analysis?: 'mean' | 'proportion';
  test: StatisticalTestUsed;
}

const REVENUE: Fixture = { name: 'Order value', metricType: 'revenue', analysis: 'mean', test: 'permutation_t_test' };
const COUNT: Fixture = { name: 'Page views', metricType: 'count', analysis: 'mean', test: 'permutation_t_test' };
const CONVERSION: Fixture = { name: 'Checkout', metricType: 'conversion', analysis: 'proportion', test: 'fisher_exact' };
/** A revenue metric from a server older than `analysis`, which compared shares of users. */
const OLDER_SERVER: Fixture = { name: 'Order value', metricType: 'revenue', test: 'z_test_proportions' };

const asMean = (f: Fixture) => f.analysis === 'mean';
const withAnalysis = (f: Fixture) => (f.analysis ? { analysis: f.analysis } : {});

function results(f: Fixture): ExperimentResultsResponse {
  const variant = (id: string, name: string, control: boolean, mean: number) => ({
    variant_id: id,
    variant_name: name,
    is_control: control,
    sample_size: 2000,
    conversions: 120,
    mean,
    std_dev: asMean(f) ? 30 : null,
    confidence_interval: null,
    p_value: control ? null : 0.3,
    adjusted_p_value: null,
    is_significant: false,
    effect_size: null,
    effect_size_label: null,
    relative_improvement_pct: control ? null : 8,
    power: null,
    statistical_test_used: control ? null : f.test,
  });
  const [cm, tm] = asMean(f) ? [5.66, 6.11] : [0.06, 0.0648];
  const bayesian: BayesianResultsResponse = {
    is_enabled: true,
    ...(f.analysis ? { metric_id: 'm1', analysis: f.analysis } : {}),
    decision: 'CONTINUE',
    variant_results: [
      ['Control', cm, 0.3],
      ['Treatment', tm, 0.7],
    ].map(([key, mean, best]) => ({
      variant_key: key as string,
      posterior: {
        ...(asMean(f) ? { family: 'student_t' as const } : {}),
        alpha: asMean(f) ? null : 120,
        beta: asMean(f) ? null : 1880,
        mean: mean as number,
        credible_interval_lower: (mean as number) * 0.9,
        credible_interval_upper: (mean as number) * 1.1,
      },
      probability_to_be_best: best as number,
      expected_loss: 0.001,
    })),
  };
  const sequential: SequentialTestingResponse = {
    method: 'msprt',
    ...(f.analysis ? { metric_id: 'm1', analysis: f.analysis } : {}),
    msprt_result: {
      lambda_ratio: 1.2,
      always_valid_p_value: 0.4,
      can_stop: false,
      evidence_strength: 'inconclusive',
      boundary: 20,
    },
    confidence_sequence: asMean(f)
      ? { lower: -0.8, upper: 1.7, width: 2.5, sample_size: 4000 }
      : { lower: -0.01, upper: 0.03, width: 0.04, sample_size: 4000 },
    evidence_trajectory: [],
    alpha_spending: [],
    long_running_risk: null,
    recommended_action: 'continue',
    at_risk: false,
    analysis_status: 'beta',
    analysis_notice: 'Beta',
  };
  return {
    experiment_id: 'exp-1',
    experiment_name: 'Basket',
    status: 'ACTIVE',
    start_date: '2026-11-01T00:00:00Z',
    end_date: null,
    confidence_level: 0.95,
    correction_method: 'none',
    sample_size_adequate: false,
    computed_at: '2026-11-20T00:00:00Z',
    summary: {
      total_users: 4000,
      total_events: 900,
      duration_days: 19,
      has_winner: false,
      winning_variant_id: null,
      recommendation: 'CONTINUE_TESTING',
      recommendation_reason: 'No statistically significant difference yet.',
    },
    metrics: [
      {
        metric_id: 'm1',
        metric_name: f.name,
        metric_type: f.metricType,
        is_primary: true,
        lower_is_better: false,
        ...withAnalysis(f),
        variants: [variant('c', 'Control', true, cm), variant('t', 'Treatment', false, tm)],
      },
    ],
    srm: null,
    bayesian_results: bayesian,
    sequential_testing: sequential,
  };
}

function daily(f: Fixture): DailyResultsResponse {
  const point = (mean: number) => ({ date: '2026-11-19', sample_size: 2000, conversions: 120, mean });
  return {
    experiment_id: 'exp-1',
    metric_id: 'm1',
    ...withAnalysis(f),
    series: [
      { variant_id: 'c', variant_name: 'Control', is_control: true, values: [point(1)], cumulative: [point(1)] },
    ],
  };
}

function plan(f: Fixture): SampleSizeResult {
  const conversion: SampleSizeResult = {
    required_sample_size_per_variant: 30000,
    current_sample_size_per_variant: 2000,
    is_adequate: false,
    achieved_power: 0.2,
    days_to_significance: null,
    projected_completion_date: null,
    baseline_rate: 0.06,
    mde: 0.05,
    mde_source: 'default',
    confidence_level: 0.95,
    power_target: 0.8,
    baseline_source: 'observed',
    baseline_users: 2000,
    metric_id: 'm1',
    metric_name: f.name,
    metric_type: f.metricType,
    analysed_as: 'conversion',
    alpha: 0.05,
    comparisons: 1,
    correction_method: 'none',
    mde_absolute: 0.003,
    unavailable_reason: null,
    guide_only_reasons: [],
  };
  if (!asMean(f)) return conversion;
  return {
    ...conversion,
    baseline_rate: null,
    analysed_as: 'mean',
    baseline_mean: 5.66,
    baseline_std_dev: 30,
    mde_absolute: 0.28,
  };
}

function breakdown(f: Fixture): DimensionalBreakdownResponse {
  const row = (id: string, name: string, control: boolean, mean: number) => ({
    variant_id: id,
    variant_name: name,
    is_control: control,
    sample_size: 1000,
    conversions: 60,
    mean,
    confidence_interval: null,
    p_value: control ? null : 0.4,
    is_significant: false,
  });
  return {
    dimension: 'platform',
    ...(f.analysis ? { metric_id: 'm1', analysis: f.analysis } : {}),
    is_exploratory: true,
    adjusted_alpha: 0.025,
    has_heterogeneous_effects: false,
    hte_warning: null,
    segments: [
      {
        segment_value: 'ios',
        sample_size: 2000,
        variants: asMean(f)
          ? [row('c', 'Control', true, 5.1), row('t', 'Treatment', false, 5.9)]
          : [row('c', 'Control', true, 0.06), row('t', 'Treatment', false, 0.065)],
      },
    ],
  };
}

function snapshot(f: Fixture): streamHook.ExperimentSnapshot {
  const v = (key: string, isControl: boolean, mean: number): streamHook.VariantResult => ({
    key,
    name: key,
    participantCount: 2000,
    conversionCount: 120,
    conversionRate: 0.06,
    relativeLift: isControl ? 0 : 0.08,
    pValue: isControl ? null : 0.3,
    isControl,
    ...(asMean(f) ? { mean } : {}),
  });
  return {
    event: 'results_update',
    experimentId: 'exp-1',
    timestamp: '2026-11-20T00:00:00Z',
    status: 'active',
    ...(f.analysis ? { metricName: f.name, analysis: f.analysis } : {}),
    variants: [v('Control', true, 5.66), v('Treatment', false, 6.11)],
    totalParticipants: 4000,
    daysRunning: 19,
    isSignificant: false,
  };
}

function serve(f: Fixture) {
  mockGetExperiment.mockResolvedValue({
    id: 'exp-1',
    correction_method: 'none',
    confidence_level: 0.95,
    bayesian_enabled: true,
    sequential_testing_enabled: true,
    metrics: [
      { id: 'm1', name: f.name, event_name: 'purchase', metric_type: f.metricType, is_primary: true, lower_is_better: false },
    ],
    variants: [
      { id: 'c', name: 'Control' },
      { id: 't', name: 'Treatment' },
    ],
  });
  mockGetResults.mockImplementation((_id: string, opts?: { breakdown?: string }) =>
    Promise.resolve(opts?.breakdown ? { ...results(f), breakdown: breakdown(f) } : results(f)),
  );
  mockGetDailyResults.mockResolvedValue(daily(f));
  mockGetSampleSize.mockResolvedValue(plan(f));
  mockUseExperimentStream.mockReturnValue({
    snapshot: snapshot(f),
    status: 'connected',
    error: null,
    connect: jest.fn(),
    disconnect: jest.fn(),
    refresh: jest.fn(),
    ping: jest.fn(),
  });
}

type TabName = 'Overview' | 'Trends' | 'Sample Size' | 'Sequential' | 'Breakdowns' | '⚡ Live';
const TABS: TabName[] = ['Overview', 'Trends', 'Sample Size', 'Sequential', 'Breakdowns', '⚡ Live'];

/** Renders the page for this fixture and opens the tab, with what it loads. */
async function open(f: Fixture, tab: TabName): Promise<HTMLElement> {
  serve(f);
  render(<ResultsDashboard experimentId="exp-1" />);
  await screen.findByTestId('results-dashboard');
  await userEvent.click(screen.getByRole('tab', { name: tab }));
  if (tab === 'Sample Size') await screen.findByTestId('sample-size-metric');
  if (tab === 'Breakdowns') {
    await userEvent.selectOptions(screen.getByTestId('breakdown-selector'), 'platform');
    await screen.findByTestId('segment-comparison-table');
  }
  if (tab === '⚡ Live') await screen.findByTestId('live-method-label');
  return screen.getByRole('tabpanel');
}

const text = (el: HTMLElement | null) => (el?.textContent ?? '').replace(/\s+/g, ' ').trim();

beforeEach(() => {
  jest.clearAllMocks();
});

describe.each([
  ['a revenue primary metric', REVENUE, 'revenue per user', 'events per user'],
  ['a count primary metric', COUNT, 'events per user', 'revenue per user'],
])('%s: every tab names what it shows', (_title, f, label, other) => {
  const Label = label.charAt(0).toUpperCase() + label.slice(1);

  it('Overview: the heading and the Bayesian panel', async () => {
    const panel = await open(f, 'Overview');
    expect(within(panel).getByRole('heading', { name: `${f.name} — ${label}` })).toBeInTheDocument();
    expect(text(within(panel).getByTestId('bayesian-analysis-line'))).toMatch(
      new RegExp(`^Compares ${label} over every assigned user`),
    );
    expect(text(panel)).not.toContain(other);
  });

  it('Trends', async () => {
    const panel = await open(f, 'Trends');
    expect(within(panel).getByRole('heading', { level: 3 }).textContent).toBe(`Daily Trends — ${label}`);
    expect(text(panel)).not.toContain(other);
  });

  it('Sample Size', async () => {
    const panel = await open(f, 'Sample Size');
    expect(text(within(panel).getByTestId('sample-size-metric'))).toBe(
      `Planned for ${f.name}, analysed as ${label} (a two-sample test of means). Variants: 2 (from this experiment).`,
    );
    expect(within(panel).getByLabelText(`Baseline ${label}`)).toBeInTheDocument();
    expect(text(panel)).not.toContain(other);
  });

  it('Sequential', async () => {
    const panel = await open(f, 'Sequential');
    expect(text(within(panel).getByTestId('sequential-analysis-line'))).toBe(
      `Difference in ${label}, treatment minus control, over every assigned user (0 for a user with none).`,
    );
    expect(text(panel)).not.toContain(other);
  });

  it('Breakdowns', async () => {
    const panel = await open(f, 'Breakdowns');
    expect(within(panel).getByRole('columnheader', { name: Label })).toBeInTheDocument();
    expect(within(panel).queryByRole('columnheader', { name: 'Mean' })).not.toBeInTheDocument();
    expect(text(panel)).not.toContain(other);
  });

  it('Live', async () => {
    const panel = await open(f, '⚡ Live');
    expect(text(within(panel).getByTestId('live-method-label'))).toBe(
      `Live estimate: Welch's t-test, unadjusted, ${label}`,
    );
    expect(text(panel)).not.toContain(other);
  });
});

describe.each([
  ['a conversion primary metric', CONVERSION, 'Conversion Rates — Checkout'],
  [
    "a revenue metric from a server older than `analysis` (the share of users)",
    OLDER_SERVER,
    'Order value — share of users with at least one event',
  ],
])('%s: no tab shows a per-user label', (_title, f, overviewHeading) => {
  it.each(TABS)('%s', async (tab) => {
    const panel = await open(f, tab);
    expect(text(screen.getByTestId('results-dashboard'))).not.toMatch(/per user/);
    expect(within(panel).queryByTestId('bayesian-analysis-line')).not.toBeInTheDocument();
    expect(within(panel).queryByTestId('sequential-analysis-line')).not.toBeInTheDocument();
    expect(within(panel).queryByTestId('segment-mean-caption')).not.toBeInTheDocument();
  });

  it('Overview keeps its heading', async () => {
    const panel = await open(f, 'Overview');
    expect(within(panel).getByRole('heading', { name: overviewHeading })).toBeInTheDocument();
  });

  it('Trends keeps "Daily Trends"', async () => {
    const panel = await open(f, 'Trends');
    expect(within(panel).getByRole('heading', { level: 3 }).textContent).toBe('Daily Trends');
  });

  it('Sample Size keeps the conversion plan', async () => {
    const panel = await open(f, 'Sample Size');
    expect(text(within(panel).getByTestId('sample-size-metric'))).toBe(
      `Planned for ${f.name}, analysed as a conversion rate (a two-proportion test). Variants: 2 (from this experiment).`,
    );
    expect(within(panel).getByLabelText('Baseline conversion rate (%)')).toBeInTheDocument();
  });

  it('Breakdowns keeps its "Mean" column', async () => {
    const panel = await open(f, 'Breakdowns');
    expect(within(panel).getByRole('columnheader', { name: 'Mean' })).toBeInTheDocument();
  });

  it('Live keeps its z-test label', async () => {
    const panel = await open(f, '⚡ Live');
    await waitFor(() =>
      expect(text(within(panel).getByTestId('live-method-label'))).toBe(
        'Live estimate: z-test, unadjusted, conversion only',
      ),
    );
  });
});
