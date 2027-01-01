/**
 * A results page whose primary metric has an `analysis` this dashboard does
 * not know (a newer server's, `ratio` here) never reads it as a rate:
 *  - the Overview heading names the analysis as newer than this dashboard, never
 *    "Conversion Rates", and no chart (percentages) is drawn;
 *  - the Sample Size tab's note says the results use such an analysis, instead of
 *    calling the metric a mean or a conversion.
 * The window notice is covered in results-conversion-window.test.tsx.
 */
import React from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ResultsDashboard } from '@/components/results/ResultsDashboard/ResultsDashboard';
import { ResultsService } from '@/services/results';
import { ExperimentsService } from '@/services/experiments';
import * as streamHook from '@/hooks/useExperimentStream';
import { ExperimentResultsResponse, SampleSizeResult } from '@/types/results';

jest.mock('@/services/results');
jest.mock('@/services/experiments');
jest.mock('@/hooks/useExperimentStream');

const mockGetResults = ResultsService.getResults as jest.Mock;
const mockGetDailyResults = ResultsService.getDailyResults as jest.Mock;
const mockGetSampleSize = ResultsService.getSampleSize as jest.Mock;
const mockGetExperiment = ExperimentsService.get as jest.Mock;
const mockStream = streamHook.useExperimentStream as jest.MockedFunction<typeof streamHook.useExperimentStream>;

function variant(id: string, name: string, control: boolean, mean: number) {
  return {
    variant_id: id,
    variant_name: name,
    is_control: control,
    sample_size: 2000,
    conversions: 120,
    mean,
    std_dev: null,
    confidence_interval: null,
    p_value: control ? null : 0.3,
    adjusted_p_value: null,
    is_significant: false,
    effect_size: null,
    effect_size_label: null,
    relative_improvement_pct: control ? null : 8,
    power: null,
    statistical_test_used: control ? null : 'z_test_proportions',
  };
}

function serve(metricType: string, analysis: string) {
  const results = {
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
        metric_name: 'Order value',
        metric_type: metricType,
        is_primary: true,
        lower_is_better: false,
        analysis,
        variants: [variant('c', 'Control', true, 0.06), variant('t', 'Treatment', false, 0.065)],
      },
    ],
    srm: null,
    bayesian_results: null,
    sequential_testing: null,
  } as unknown as ExperimentResultsResponse;
  const plan = {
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
    metric_name: 'Order value',
    metric_type: metricType,
    analysed_as: 'conversion',
    alpha: 0.05,
    comparisons: 1,
    correction_method: 'none',
    mde_absolute: 0.003,
    unavailable_reason: null,
    guide_only_reasons: [],
  } as SampleSizeResult;
  mockGetExperiment.mockResolvedValue({
    id: 'exp-1',
    correction_method: 'none',
    confidence_level: 0.95,
    bayesian_enabled: false,
    sequential_testing_enabled: false,
    metrics: [{ id: 'm1', name: 'Order value', event_name: 'purchase', metric_type: metricType, is_primary: true, lower_is_better: false }],
    variants: [
      { id: 'c', name: 'Control' },
      { id: 't', name: 'Treatment' },
    ],
  });
  mockGetResults.mockResolvedValue(results);
  mockGetDailyResults.mockResolvedValue({ experiment_id: 'exp-1', metric_id: 'm1', series: [] });
  mockGetSampleSize.mockResolvedValue(plan);
  mockStream.mockReturnValue({
    snapshot: null,
    status: 'connected',
    error: null,
    connect: jest.fn(),
    disconnect: jest.fn(),
    refresh: jest.fn(),
    ping: jest.fn(),
  } as unknown as ReturnType<typeof streamHook.useExperimentStream>);
}

const flat = (el: HTMLElement | null) => (el?.textContent ?? '').replace(/\s+/g, ' ').trim();

beforeEach(() => {
  jest.clearAllMocks();
});

describe('a primary metric with an analysis this dashboard does not know', () => {
  it('Overview: the heading says so, never "Conversion Rates", and no chart is drawn', async () => {
    serve('conversion', 'ratio');
    render(<ResultsDashboard experimentId="exp-1" />);
    await screen.findByTestId('results-dashboard');
    const heading = await screen.findByRole('heading', { name: /Order value/ });
    expect(flat(heading)).toBe('Order value — ratio analysis (newer than this dashboard)');
    expect(screen.queryByText(/Conversion Rates/)).toBeNull();
    expect(screen.queryByTestId('conversion-chart')).toBeNull();
  });

  it('Sample Size: the note says the results use such an analysis', async () => {
    serve('count', 'ratio');
    render(<ResultsDashboard experimentId="exp-1" />);
    await screen.findByTestId('results-dashboard');
    await userEvent.click(screen.getByRole('tab', { name: 'Sample Size' }));
    const note = await screen.findByTestId('sample-size-metric-type-note');
    expect(flat(note)).toBe(
      'Order value: the results use an analysis (newer than this dashboard), so this plan cannot say how they compare.',
    );
  });

  it('a funnel (#2599) is known: its chart is headed as the share reaching the last step', async () => {
    serve('funnel', 'funnel');
    render(<ResultsDashboard experimentId="exp-1" />);
    await screen.findByTestId('results-dashboard');
    const heading = await screen.findByRole('heading', { name: /Order value/ });
    expect(flat(heading)).toBe('Order value — share of users who reached the last step');
    expect(screen.getByTestId('conversion-chart')).toBeInTheDocument();
    expect(screen.queryByText(/Conversion Rates/)).toBeNull();
  });

  it('control: a proportion analysis keeps its chart and heading', async () => {
    serve('conversion', 'proportion');
    render(<ResultsDashboard experimentId="exp-1" />);
    await screen.findByTestId('results-dashboard');
    expect(await screen.findByRole('heading', { name: 'Conversion Rates — Order value' })).toBeInTheDocument();
    expect(screen.getByTestId('conversion-chart')).toBeInTheDocument();
  });
});
