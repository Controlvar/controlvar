/**
 * /results/[id] of an experiment with an activation event (beta, #2599): its
 * numbers count the activated users, so no caption calls them "assigned".
 *
 * The page is rendered whole, with every caption that names the users on it
 * (a mean of each type, its cap, a funnel's steps, the Bayesian, Trends,
 * Sequential and Sample Size lines and the stopped window's), with and
 * without the `activation` block: without it the words are today's.
 */
import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import ResultDetailPage from '@/pages/results/[id]';
import { apiFetch } from '@/services/api';
import { ACTIVATION_HELP } from '@/utils/activationEvent';
import { makeRouter, routedApi } from './helpers/apiMock';

jest.mock('@/services/api', () => ({
  ...jest.requireActual('@/services/api'),
  apiFetch: jest.fn(),
}));

const mockRouter = makeRouter({ pathname: '/results/[id]', query: { id: 'exp-1' } });
jest.mock('next/router', () => ({ useRouter: () => mockRouter }));

jest.mock('next/head', () => {
  const Head = ({ children }: { children: React.ReactNode }) => <>{children}</>;
  Head.displayName = 'MockHead';
  return Head;
});

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;

const ARMS = [
  { variant_id: 'ctrl', variant_name: 'Control', is_control: true },
  { variant_id: 'trt', variant_name: 'Treatment', is_control: false },
];

function variants(extra: Record<string, unknown> = {}) {
  return ARMS.map((arm) => ({
    ...arm,
    sample_size: 100,
    conversions: 40,
    mean: 0.4,
    std_dev: 1,
    confidence_interval: null,
    p_value: arm.is_control ? null : 0.4,
    adjusted_p_value: null,
    is_significant: false,
    effect_size: null,
    effect_size_label: null,
    relative_improvement_pct: arm.is_control ? null : 1,
    power: null,
    ...extra,
  }));
}

const CAPPED = { applied: true, percentile: 95, cap: 52.4, reason: null, variants: [] };
const NOT_CAPPED = { applied: false, percentile: 95, cap: null, reason: 'fewer_than_2_users', variants: [] };

function metric(type: string, extra: Record<string, unknown> = {}) {
  return {
    metric_id: `m-${type}`,
    metric_name: `The ${type}`,
    metric_type: type,
    is_primary: type === 'revenue',
    lower_is_better: false,
    analysis: 'mean',
    variants: variants(),
    ...extra,
  };
}

const METRICS = [
  metric('revenue', { winsorization: CAPPED }),
  metric('count', { winsorization: NOT_CAPPED }),
  metric('duration'),
  metric('custom'),
  metric('conversion', {
    analysis: 'proportion',
    conversion_window_hours: 24,
    variants: variants({ open_window_users: null }),
  }),
  metric('funnel', {
    analysis: 'funnel',
    funnel_steps: ['cart', 'receipt'].map((event_name, i) => ({
      step: i + 1,
      event_name,
      variants: variants({ of_previous: i === 0 ? null : 0.5 }),
    })),
  }),
];

const ACTIVATION = {
  event_name: 'cart_view',
  assigned_users: 300,
  activated_users: 200,
  variants: ARMS.map((arm) => ({ ...arm, assigned_users: 150, activated_users: 100 })),
};

const RESULTS = {
  experiment_id: 'exp-1',
  experiment_name: 'Checkout',
  status: 'paused',
  start_date: '2026-11-01T00:00:00Z',
  end_date: null,
  confidence_level: 0.95,
  correction_method: 'none',
  sample_size_adequate: true,
  computed_at: '2026-11-16T12:00:00Z',
  summary: {
    total_users: 200,
    total_events: 900,
    total_conversions: 80,
    duration_days: 15,
    has_winner: false,
    winning_variant_id: null,
    recommendation: 'CONTINUE_TESTING',
    recommendation_reason: 'Keep going.',
  },
  metrics: METRICS,
  srm: null,
  bayesian_results: {
    is_enabled: true,
    analysis: 'mean',
    metric_id: 'm-revenue',
    decision: 'CONTINUE',
    variant_results: [],
    seed: 7,
    n_samples: 1000,
    engine_version: '1.31.0',
  },
  sequential_testing: {
    method: 'msprt',
    analysis: 'mean',
    metric_id: 'm-revenue',
    msprt_result: null,
    confidence_sequence: null,
    evidence_trajectory: [],
    alpha_spending: [],
    long_running_risk: null,
    recommended_action: 'continue',
    at_risk: false,
    analysis_status: 'beta',
    analysis_notice: 'Beta',
  },
};

const POINT = { date: '2026-11-02', sample_size: 100, conversions: 40, mean: 0.4 };

function install(activation: typeof ACTIVATION | null) {
  mockedApiFetch.mockImplementation(
    routedApi([
      {
        path: '/api/v1/experiments/exp-1',
        handler: () => ({
          id: 'exp-1',
          correction_method: 'none',
          confidence_level: 0.95,
          bayesian_enabled: true,
          sequential_testing_enabled: true,
          metrics: METRICS.map((m) => ({ ...m, id: m.metric_id, event_name: 'purchase' })),
        }),
      },
      { path: '/api/v1/results/exp-1', handler: () => ({ ...RESULTS, activation }) },
      {
        path: '/api/v1/results/exp-1/daily',
        handler: () => ({
          experiment_id: 'exp-1',
          metric_id: 'm-revenue',
          analysis: 'mean',
          series: ARMS.map((arm) => ({ ...arm, values: [POINT], cumulative: [POINT] })),
        }),
      },
      {
        path: '/api/v1/results/exp-1/sample-size',
        handler: () => ({
          required_sample_size_per_variant: 3000,
          current_sample_size_per_variant: 0,
          is_adequate: false,
          achieved_power: null,
          days_to_significance: null,
          projected_completion_date: null,
          baseline_rate: 0.1,
          mde: 0.05,
          confidence_level: 0.95,
          power_target: 0.8,
          analysed_as: 'conversion',
          comparisons: 1,
          alpha: 0.05,
          unavailable_reason: null,
          guide_only_reasons: [],
        }),
      },
      { path: '/api/v1/segments', handler: () => [] },
    ]) as unknown as typeof apiFetch,
  );
}

/** Every tab's text, without the two blocks that are about both populations. */
async function pageText(activation: typeof ACTIVATION | null): Promise<string> {
  install(activation);
  render(<ResultDetailPage />);
  await screen.findByTestId('results-dashboard');
  const texts: string[] = [];
  const read = () => {
    const copy = screen.getByTestId('results-dashboard').cloneNode(true) as HTMLElement;
    copy.querySelectorAll('[data-testid="summary-activation"]').forEach((node) => node.remove());
    texts.push((copy.textContent ?? '').replace(/\s+/g, ' '));
  };
  read();
  for (const [tab, line] of [
    ['Trends', /^Cumulative: /],
    ['Sample Size', /^No users have /],
    ['Sequential', /^Difference in /],
  ] as const) {
    fireEvent.click(screen.getByRole('tab', { name: tab }));
    await screen.findByText(line);
    read();
  }
  return texts.join('\n');
}

/** Each caption that names the users: [without an activation event, with one]. */
const CAPTIONS: Array<[string, string]> = [
  ['event, averaged over every user assigned to the variant; a user with no such event counts as 0', 'event, averaged over every activated user of the variant; a user with no such event counts as 0'],
  ['95th percentile of every assigned user', '95th percentile of every activated user'],
  ['sent the metric\'s event, averaged over every user assigned to the variant', 'sent the metric\'s event, averaged over every activated user of the variant'],
  ['fewer than 2 users are assigned so far', 'fewer than 2 users have activated so far'],
  ['over every user assigned to the variant; a user with none counts as 0, so a variant whose', 'over every activated user of the variant; a user with none counts as 0, so a variant whose'],
  ['over every user assigned to the variant; a user with none counts as 0. Values are added as sent', 'over every activated user of the variant; a user with none counts as 0. Values are added as sent'],
  ['of assigned users', 'of activated users'],
  ['over all the users assigned to the variant.', 'over all the activated users of the variant.'],
  ['so users assigned shortly before it stopped', 'so users who activated shortly before it stopped'],
  ['Compares revenue per user over every assigned user (0', 'Compares revenue per user over every activated user (0'],
  ['of the users assigned so far, from', 'of the users who activated so far, from'],
  ['over the users assigned that day.', 'over the users who activated that day.'],
  ['No users have been assigned yet.', 'No users have activated yet.'],
  ['treatment minus control, over every assigned user (0', 'treatment minus control, over every activated user (0'],
];

it('with an activation event no caption says "assigned" of an activated user’s number', async () => {
  const text = await pageText(ACTIVATION);
  expect(text.match(/.{0,60}assigned.{0,60}/gi) ?? []).toEqual([]);
  expect(CAPTIONS.map(([, words]) => words).filter((words) => !text.includes(words))).toEqual([]);
  expect(text).toContain('Total Events900from all users');
});

it('without one the captions are as they were', async () => {
  const text = await pageText(null);
  expect(CAPTIONS.map(([words]) => words).filter((words) => !text.includes(words))).toEqual([]);
  expect(text).not.toMatch(/activated/i);
  expect(text).not.toContain('from all users');
});

it('the form says that the sample ratio check can fail, never that it will', () => {
  expect(ACTIVATION_HELP).toMatch(/the sample-ratio check on activated users can fail\.$/);
});
