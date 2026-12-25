/**
 * The results page mounts "Record a decision" (#2598, beta) below the summary
 * card, for the users who may change the experiment, and a save goes to
 * `POST /api/v1/experiments/{id}/decision`. While a saved segment is shown
 * the panel is not: a decision is on the results for all users. The panel
 * itself is tested in tests/components/RecordDecisionPanel.test.tsx.
 */
import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import ResultDetailPage from '@/pages/results/[id]';
import { apiFetch } from '@/services/api';
import { RECORD_DECISION } from '@/components/results/ResultsDashboard/RecordDecisionPanel';
import { PICKER_LABEL } from '@/components/results/ResultsDashboard/SavedSegment';
import { apiError, makeRouter, routedApi } from './helpers/apiMock';

jest.mock('@/services/api', () => ({
  ...jest.requireActual('@/services/api'),
  apiFetch: jest.fn(),
}));

const mockAuth = jest.fn();
jest.mock('@/contexts/AuthContext', () => ({
  ...jest.requireActual('@/contexts/AuthContext'),
  useOptionalAuth: () => mockAuth(),
}));

const mockRouter = makeRouter({ pathname: '/results/[id]', query: { id: 'exp-1' } });
jest.mock('next/router', () => ({ useRouter: () => mockRouter }));

jest.mock('next/head', () => {
  const Head = ({ children }: { children: React.ReactNode }) => <>{children}</>;
  Head.displayName = 'MockHead';
  return Head;
});

jest.mock('recharts', () => {
  const OriginalModule = jest.requireActual('recharts');
  return {
    ...OriginalModule,
    ResponsiveContainer: ({ children }: { children: React.ReactNode }) => (
      <div data-testid="responsive-container">{children}</div>
    ),
  };
});

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;

function variant(id: string, name: string, isControl: boolean, conversions: number) {
  return {
    variant_id: id,
    variant_name: name,
    is_control: isControl,
    sample_size: 1000,
    conversions,
    mean: conversions / 1000,
    std_dev: null,
    confidence_interval: [0, 1],
    p_value: isControl ? null : 0.3,
    adjusted_p_value: isControl ? null : 0.3,
    is_significant: false,
    effect_size: null,
    effect_size_label: null,
    relative_improvement_pct: isControl ? null : 5,
    power: null,
    statistical_test_used: isControl ? null : 'fisher_exact',
    absolute_difference: isControl ? null : 0.005,
    absolute_difference_ci: isControl ? null : [-0.02, 0.03],
  };
}

function resultsAnswer(status: string) {
  return {
    experiment_id: 'exp-1',
    experiment_name: 'Hero banner',
    status,
    start_date: '2026-12-21T00:00:00Z',
    end_date: null,
    confidence_level: 0.95,
    correction_method: 'none',
    sample_size_adequate: false,
    computed_at: '2026-12-25T09:00:00Z',
    summary: {
      total_users: 2000,
      total_events: 2100,
      duration_days: 4,
      has_winner: false,
      winning_variant_id: null,
      recommendation: 'CONTINUE_TESTING',
      recommendation_reason: 'Not enough data yet.',
      decision: null,
    },
    metrics: [
      {
        metric_id: 'm1',
        metric_name: 'Purchase',
        metric_type: 'conversion',
        is_primary: true,
        lower_is_better: false,
        analysis: 'proportion',
        variants: [variant('ctrl', 'Control', true, 100), variant('hero', 'video_hero', false, 105)],
        has_significant_result: false,
        winning_variant_id: null,
      },
    ],
    sequential_testing: null,
    breakdown: null,
    bayesian_results: null,
    srm: null,
  };
}

const EXPERIMENT = {
  id: 'exp-1',
  name: 'Hero banner',
  correction_method: 'none',
  confidence_level: 0.95,
  bayesian_enabled: false,
  sequential_testing_enabled: false,
  metrics: [{ id: 'm1', event_name: 'purchase', is_primary: true, metric_type: 'conversion' }],
  balance_within: null,
};

const RECORD = {
  choice: 'ship',
  variant_id: 'hero',
  note: null,
  verdict: 'CONTINUE_TESTING',
  verdict_variant_id: null,
  criteria: null,
  reasons: [],
  engine_version: '1.25.0',
  computed_at: '2026-12-25T09:00:00Z',
  recorded_at: '2026-12-25T10:00:00Z',
  recorded_by: 'user-1',
};

const SEGMENT_ID = '3f1e2d4c-5b6a-4978-8a9b-0c1d2e3f4a5b';
const SEGMENT_NAME = 'Desktop testers';

/** One saved ID-list segment, as GET /api/v1/segments lists it. */
const SEGMENTS = [
  {
    id: SEGMENT_ID,
    name: SEGMENT_NAME,
    kind: 'id_list',
    rules: null,
    status: 'active',
    created_at: '2026-12-01T00:00:00Z',
    updated_at: '2026-12-01T00:00:00Z',
  },
];

/** That segment's results: the members' counts, with no decision (as the API answers a segment). */
function segmentAnswer() {
  const all = resultsAnswer('active');
  return {
    ...all,
    summary: { ...all.summary, total_users: 40, total_events: 42 },
    srm: null,
    segment: {
      id: SEGMENT_ID,
      name: SEGMENT_NAME,
      kind: 'id_list',
      status: 'active',
      membership: 'current',
      member_count: 50,
      experiment_users: 2000,
      experiment_srm_warning: false,
    },
    is_exploratory: true,
  };
}

function setup(status = 'active') {
  const api = routedApi([
    { path: '/api/v1/experiments/exp-1', handler: async () => EXPERIMENT },
    { path: '/api/v1/results/exp-1', handler: async () => resultsAnswer(status) },
    { path: '/api/v1/results/exp-1/daily', handler: async () => ({ experiment_id: 'exp-1', metric_id: null, series: [] }) },
    { path: '/api/v1/results/exp-1/sample-size', handler: async () => Promise.reject(apiError(500, 'no plan')) },
    { method: 'POST', path: '/api/v1/experiments/exp-1/decision', handler: async () => RECORD },
    { path: '/api/v1/segments', handler: async () => SEGMENTS },
    { path: `/api/v1/results/exp-1/segments/${SEGMENT_ID}`, handler: async () => segmentAnswer() },
  ]);
  mockedApiFetch.mockImplementation(api);
}

async function openPage() {
  render(<ResultDetailPage />);
  await waitFor(() => screen.getByTestId('experiment-summary'));
}

beforeEach(() => {
  mockedApiFetch.mockReset();
  mockAuth.mockReset();
});

it('a DEVELOPER finds the panel below the summary card, before the tabs, and it sends nothing on load', async () => {
  mockAuth.mockReturnValue({ user: { id: 'user-1', role: 'DEVELOPER', is_superuser: false } });
  setup();
  await openPage();
  const panel = screen.getByTestId('record-decision');
  const summary = screen.getByTestId('experiment-summary');
  const tabs = screen.getByRole('tablist', { name: 'Results sections' });
  expect(summary.compareDocumentPosition(panel) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(panel.compareDocumentPosition(tabs) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(mockedApiFetch.mock.calls.filter(([, o]) => (o?.method ?? 'GET') === 'POST')).toEqual([]);
});

it.each(['ANALYST', 'VIEWER'])('an %s gets the results page without the panel', async (role) => {
  mockAuth.mockReturnValue({ user: { id: 'user-2', role, is_superuser: false } });
  setup();
  await openPage();
  expect(screen.queryByTestId('record-decision')).not.toBeInTheDocument();
});

it('an archived experiment\'s results page has no panel', async () => {
  mockAuth.mockReturnValue({ user: { id: 'user-1', role: 'ADMIN', is_superuser: false } });
  setup('archived');
  await openPage();
  expect(screen.queryByTestId('record-decision')).not.toBeInTheDocument();
});

it('a save from the page shows the recorded line from the answer', async () => {
  mockAuth.mockReturnValue({ user: { id: 'user-1', role: 'ADMIN', is_superuser: false } });
  setup();
  await openPage();
  fireEvent.click(screen.getByRole('button', { name: RECORD_DECISION }));
  fireEvent.click(await screen.findByRole('radio', { name: 'Ship video_hero' }));
  fireEvent.click(screen.getByTestId('record-decision-save'));
  await waitFor(() =>
    expect(screen.getByTestId('record-decision-status')).toHaveTextContent('Decision recorded: Ship video_hero.'),
  );
  expect(screen.getByTestId('record-decision-recorded-line')).toHaveTextContent(
    'The results recommended: Continue testing.',
  );
  expect(mockedApiFetch).toHaveBeenCalledWith('/api/v1/experiments/exp-1/decision', {
    method: 'POST',
    json: { choice: 'ship', variant_id: 'hero', note: null },
  });
});

it('a saved segment shown hides the panel, and "All users" brings it back', async () => {
  mockAuth.mockReturnValue({ user: { id: 'user-1', role: 'DEVELOPER', is_superuser: false } });
  setup();
  await openPage();
  expect(screen.getByTestId('record-decision')).toBeInTheDocument();

  const picker = () => screen.getByRole('combobox', { name: PICKER_LABEL });
  // The list is asked for when the picker is about to be used.
  await userEvent.hover(picker());
  await waitFor(() => expect(within(picker()).getByRole('option', { name: SEGMENT_NAME })).toBeInTheDocument());
  await userEvent.selectOptions(picker(), SEGMENT_ID);
  await waitFor(() => expect(screen.getByTestId('segment-banner')).toBeInTheDocument());
  expect(screen.queryByTestId('record-decision')).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: RECORD_DECISION })).not.toBeInTheDocument();

  await userEvent.selectOptions(picker(), '');
  await waitFor(() => expect(screen.queryByTestId('segment-banner')).not.toBeInTheDocument());
  expect(screen.getByTestId('record-decision')).toBeInTheDocument();
});
