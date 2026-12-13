/**
 * The Trends tab names what a mean's series is ("Daily Trends — revenue per
 * user"), keeps "Daily Trends" for rates and for a server that does not say
 * `analysis`, and when the daily series cannot be loaded (a mean's series is
 * computed one at a time, and answers 503 while busy) it says so in its own
 * tab: the rest of the page loads.
 */
import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {
  DAILY_BUSY,
  DAILY_LOAD_FAILED,
  ResultsDashboard,
} from '@/components/results/ResultsDashboard/ResultsDashboard';
import { ResultsService } from '@/services/results';
import { ApiError } from '@/services/api';
import {
  DailyResultsResponse,
  ExperimentResultsResponse,
  MetricResult,
  SampleSizeResult,
} from '@/types/results';

jest.mock('@/services/results');
jest.mock('@/services/experiments');

const mockGetResults = ResultsService.getResults as jest.Mock;
const mockGetDailyResults = ResultsService.getDailyResults as jest.Mock;
const mockGetSampleSize = ResultsService.getSampleSize as jest.Mock;

const variant = (id: string, name: string, control: boolean, mean: number) => ({
  variant_id: id,
  variant_name: name,
  is_control: control,
  sample_size: 4,
  conversions: 3,
  mean,
  std_dev: 10,
  confidence_interval: [mean - 1, mean + 1] as [number, number],
  p_value: null,
  adjusted_p_value: null,
  is_significant: false,
  effect_size: null,
  effect_size_label: null,
  relative_improvement_pct: null,
  power: null,
});

const results = (
  metricType: MetricResult['metric_type'],
  analysis: 'mean' | 'proportion',
): ExperimentResultsResponse => ({
  experiment_id: 'exp-1',
  experiment_name: 'Three days',
  status: 'ACTIVE',
  start_date: '2026-03-02T00:00:00Z',
  end_date: null,
  confidence_level: 0.95,
  correction_method: 'none',
  sample_size_adequate: false,
  computed_at: '2026-03-05T00:00:00Z',
  summary: {
    total_users: 8,
    total_events: 9,
    duration_days: 3,
    has_winner: false,
    winning_variant_id: null,
    recommendation: 'CONTINUE_TESTING',
    recommendation_reason: 'No statistically significant difference yet.',
  },
  metrics: [
    {
      metric_id: 'm1',
      metric_name: 'Revenue',
      metric_type: metricType,
      is_primary: true,
      analysis,
      variants: [variant('c', 'Control', true, 26.75), variant('t', 'Treatment', false, 32.5)],
    },
  ],
});

const point = (date: string, mean: number) => ({ date, sample_size: 4, conversions: 3, mean });
const daily = (analysis?: 'mean' | 'proportion'): DailyResultsResponse => ({
  experiment_id: 'exp-1',
  metric_id: 'm1',
  ...(analysis ? { analysis } : {}),
  series: [
    {
      variant_id: 'c',
      variant_name: 'Control',
      is_control: true,
      values: [point('2026-03-04', 70)],
      cumulative: [point('2026-03-04', 26.75)],
    },
  ],
});

const plan: SampleSizeResult = {
  required_sample_size_per_variant: 3000,
  current_sample_size_per_variant: 4,
  is_adequate: false,
  achieved_power: 0.05,
  days_to_significance: null,
  projected_completion_date: null,
  baseline_rate: 0.75,
  mde: 0.05,
  mde_source: 'default',
  confidence_level: 0.95,
  power_target: 0.8,
  baseline_source: 'observed',
  baseline_users: 4,
  metric_id: 'm1',
  metric_name: 'Revenue',
  metric_type: 'conversion',
  analysed_as: 'conversion',
  alpha: 0.05,
  comparisons: 1,
  correction_method: 'none',
  mde_absolute: 0.0375,
  unavailable_reason: null,
  guide_only_reasons: [],
};

async function openTrends() {
  render(<ResultsDashboard experimentId="exp-1" />);
  await waitFor(() => screen.getByRole('tablist'));
  await userEvent.click(screen.getByRole('tab', { name: /trends/i }));
}

beforeEach(() => {
  jest.clearAllMocks();
  mockGetSampleSize.mockResolvedValue(plan);
});

describe('the Trends tab', () => {
  it('is headed by what a mean is per user', async () => {
    mockGetResults.mockResolvedValue(results('revenue', 'mean'));
    mockGetDailyResults.mockResolvedValue(daily('mean'));
    await openTrends();
    expect(screen.getByRole('heading', { name: 'Daily Trends — revenue per user' })).toBeInTheDocument();
    expect(screen.getByTestId('trend-mean-caption')).toHaveTextContent('Cumulative: the revenue per user');
  });

  it.each([
    ['for rates (C11)', 'proportion' as const],
    ['from a server that does not say analysis (C2)', undefined],
  ])('keeps "Daily Trends" %s', async (_name, analysis) => {
    mockGetResults.mockResolvedValue(results('conversion', 'proportion'));
    mockGetDailyResults.mockResolvedValue(daily(analysis));
    await openTrends();
    expect(screen.getByRole('heading', { name: 'Daily Trends' })).toBeInTheDocument();
    expect(screen.queryByTestId('trend-mean-caption')).toBeNull();
  });

  it('says a busy daily series in its own tab, loads the rest, and tries again', async () => {
    mockGetResults.mockResolvedValue(results('revenue', 'mean'));
    mockGetDailyResults.mockRejectedValueOnce(
      new ApiError({ status: 503, detail: 'busy', message: 'busy', retryAfter: 5 }),
    );
    mockGetDailyResults.mockResolvedValueOnce(daily('mean'));
    render(<ResultsDashboard experimentId="exp-1" />);
    await waitFor(() => expect(screen.getByTestId('experiment-summary')).toBeInTheDocument());
    expect(screen.queryByTestId('error-state')).toBeNull();
    await userEvent.click(screen.getByRole('tab', { name: /trends/i }));
    expect(screen.getByRole('alert')).toHaveTextContent(DAILY_BUSY);
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }));
    await waitFor(() => expect(screen.getByTestId('trend-chart')).toBeInTheDocument());
    expect(mockGetDailyResults).toHaveBeenCalledTimes(2);
  });

  it('says another daily failure in its own tab', async () => {
    mockGetResults.mockResolvedValue(results('conversion', 'proportion'));
    mockGetDailyResults.mockRejectedValue(new Error('Network error'));
    await openTrends();
    expect(screen.getByTestId('trend-error')).toHaveTextContent(DAILY_LOAD_FAILED);
    expect(screen.queryByText(/network error/i)).toBeNull();
  });
});
