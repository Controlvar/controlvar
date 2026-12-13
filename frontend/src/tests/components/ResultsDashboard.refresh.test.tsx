/**
 * The results page's Refresh results button: it asks the API to compute the
 * results on screen now (`GET /results/{id}?use_cache=false`, with the stored
 * settings), asks every other panel again, and shows when the results were
 * computed. A page load never sends `use_cache`. Every role sees the same
 * button and words, demo mode included. Nothing refreshes by itself.
 *
 * The API client is replaced by a routed mock, so the query each request
 * would send is what is asserted.
 */
import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { ResultsDashboard, RESULTS_FORBIDDEN, RESULTS_NOT_FOUND } from '@/components/results/ResultsDashboard/ResultsDashboard';
import { apiFetch, ApiError, ApiFetchOptions, buildQuery } from '@/services/api';
import { LOCAL_AUTH_CONFIG } from '@/services/authConfig';
import { routedApi } from '../pages/helpers/apiMock';

jest.mock('@/services/api', () => ({
  ...jest.requireActual('@/services/api'),
  apiFetch: jest.fn(),
}));

// The signed-in user: none unless a case sets one.
const mockAuth = jest.fn();
jest.mock('@/contexts/AuthContext', () => ({
  ...jest.requireActual('@/contexts/AuthContext'),
  useOptionalAuth: () => mockAuth(),
}));

// `/auth/config`'s answer: not a demo unless a case says so.
const mockAuthConfig = jest.fn();
jest.mock('@/contexts/AuthConfigContext', () => ({
  ...jest.requireActual('@/contexts/AuthConfigContext'),
  useAuthConfig: () => mockAuthConfig(),
}));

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

// The words are asserted literally: a reworded state is a decision, not a refactor.
const BUTTON = 'Refresh results';
const BUSY = 'Refreshing…';
const STATUS = 'Computing results now.';

const LOADED_AT = '2026-12-01T16:30:35Z';
const FIRST_REFRESH_AT = '2026-12-01T16:31:05Z';
const SECOND_REFRESH_AT = '2026-12-01T16:31:35Z';

const STORED = { correction_method: 'benjamini_hochberg', confidence_level: 0.95 };

// --- the answers ------------------------------------------------------------

function experiment(overrides: Record<string, unknown> = {}) {
  return {
    id: 'exp-1',
    name: 'Checkout copy',
    ...STORED,
    bayesian_enabled: false,
    sequential_testing_enabled: false,
    metrics: [{ id: 'm1', event_name: 'purchase', is_primary: true, metric_type: 'conversion' }],
    balance_within: null,
    ...overrides,
  };
}

function sequentialBlock(pValue: number) {
  return {
    method: 'msprt',
    msprt_result: {
      lambda_ratio: 2.1,
      always_valid_p_value: pValue,
      can_stop: false,
      evidence_strength: 'inconclusive',
      boundary: 20.0,
    },
    confidence_sequence: null,
    evidence_trajectory: [],
    alpha_spending: [],
    long_running_risk: null,
    recommended_action: 'continue',
    at_risk: false,
    analysis_status: 'beta',
    analysis_notice: null,
  };
}

function results(totalUsers: number, computedAt: string, overrides: Record<string, unknown> = {}) {
  return {
    experiment_id: 'exp-1',
    experiment_name: 'Checkout copy',
    status: 'active',
    start_date: '2026-11-01T00:00:00Z',
    end_date: null,
    ...STORED,
    sample_size_adequate: false,
    computed_at: computedAt,
    summary: {
      total_users: totalUsers,
      total_events: 240,
      duration_days: 30,
      has_winner: false,
      winning_variant_id: null,
      recommendation: 'CONTINUE_TESTING',
      recommendation_reason: 'No statistically significant difference yet.',
    },
    metrics: [
      {
        metric_id: 'm1',
        metric_name: 'Purchase',
        metric_type: 'conversion',
        is_primary: true,
        variants: [
          {
            variant_id: 'ctrl',
            variant_name: 'Control',
            is_control: true,
            sample_size: totalUsers,
            conversions: 120,
            mean: 0.12,
            std_dev: 0.05,
            confidence_interval: [0.1, 0.14],
            p_value: null,
            adjusted_p_value: null,
            is_significant: false,
            effect_size: null,
            effect_size_label: null,
            relative_improvement_pct: null,
            power: null,
          },
        ],
      },
    ],
    sequential_testing: null,
    breakdown: null,
    bayesian_results: null,
    ...overrides,
  };
}

function breakdown(dimension: string, value: string) {
  return {
    dimension,
    is_exploratory: true,
    adjusted_alpha: 0.0167,
    has_heterogeneous_effects: false,
    hte_warning: null,
    segments: [
      {
        segment_value: value,
        sample_size: 300,
        variants: [
          {
            variant_id: 'ctrl',
            variant_name: 'Control',
            is_control: true,
            sample_size: 150,
            conversions: 15,
            mean: 0.1,
            confidence_interval: [0.057, 0.143],
            p_value: null,
            is_significant: false,
          },
        ],
      },
    ],
  };
}

function sampleSize(current: number) {
  return {
    required_sample_size_per_variant: 50000,
    current_sample_size_per_variant: current,
    is_adequate: false,
    achieved_power: 0.2,
    days_to_significance: null,
    projected_completion_date: null,
    baseline_rate: 0.12,
    mde: 0.05,
    mde_source: 'experiment',
    confidence_level: 0.95,
    power_target: 0.8,
    baseline_source: 'observed',
    baseline_users: current,
    metric_id: 'm1',
    metric_name: 'Purchase',
    metric_type: 'conversion',
    analysed_as: 'conversion',
    alpha: 0.05,
    comparisons: 1,
    correction_method: 'none',
    mde_absolute: 0.006,
    unavailable_reason: null,
    guide_only_reasons: [],
  };
}

const SEG = '3f1e2d4c-5b6a-4978-8a9b-0c1d2e3f4a5b';
const SEG_NAME = 'Desktop testers';

function segmentAnswer(totalUsers: number) {
  return {
    ...results(totalUsers, LOADED_AT),
    srm: null,
    segment: {
      id: SEG,
      name: SEG_NAME,
      kind: 'id_list',
      status: 'active',
      membership: 'current',
      member_count: totalUsers,
      experiment_users: 2000,
      experiment_srm_warning: false,
    },
    is_exploratory: true,
  };
}

const CUPED_ANSWER = {
  experiment_id: 'exp-1',
  method: 'cuped',
  ...STORED,
  covariate_lookback_days: 7,
  metrics: [],
  computed_at: LOADED_AT,
  seed: null,
  n_samples: null,
  engine_version: '1.3.0',
  analysis_status: 'ga',
  analysis_notice: null,
};

// --- the harness ------------------------------------------------------------

type Answer = (options: ApiFetchOptions) => unknown;

/** What each route answers; a case swaps an entry to change the next answer. */
interface Server {
  experiment: Record<string, unknown>;
  /** `GET /results/{id}` without a breakdown. */
  results: Answer;
  /** `GET /results/{id}` with `breakdown=`. */
  breakdown: Answer;
  daily: Answer;
  sampleSize: Answer;
  sequential: Answer;
}

let server: Server;

function query(options: ApiFetchOptions | undefined): Record<string, unknown> {
  return (options?.query ?? {}) as Record<string, unknown>;
}

/** The query string the request would carry (a key whose value is undefined is not sent). */
function sent(options: ApiFetchOptions | undefined): string {
  return buildQuery(options?.query);
}

function install(id = 'exp-1', answers: Partial<Server> = {}) {
  server = {
    experiment: experiment(),
    results: () => results(2000, LOADED_AT),
    breakdown: (o) => ({ ...results(2000, LOADED_AT), breakdown: breakdown(String(query(o).breakdown), 'ios') }),
    daily: () => ({ experiment_id: id, metric_id: null, series: [] }),
    sampleSize: () => sampleSize(1000),
    sequential: () => sequentialBlock(0.48),
    ...answers,
  };
  mockedApiFetch.mockImplementation(
    routedApi([
      { path: /^\/api\/v1\/experiments\/exp-\d$/, handler: async () => server.experiment },
      {
        path: /^\/api\/v1\/results\/exp-\d$/,
        handler: async (_p, o) => (query(o).breakdown ? server.breakdown(o) : server.results(o)),
      },
      { path: /^\/api\/v1\/results\/exp-\d\/daily$/, handler: async (_p, o) => server.daily(o) },
      { path: /^\/api\/v1\/results\/exp-\d\/sample-size$/, handler: async (_p, o) => server.sampleSize(o) },
      { path: /^\/api\/v1\/results\/exp-\d\/sequential$/, handler: async (_p, o) => server.sequential(o) },
      { path: /^\/api\/v1\/results\/exp-\d\/cuped$/, handler: async () => CUPED_ANSWER },
      {
        path: '/api/v1/segments',
        handler: async () => [
          {
            id: SEG,
            name: SEG_NAME,
            kind: 'id_list',
            rules: null,
            status: 'active',
            created_at: '2026-11-01T00:00:00Z',
            updated_at: '2026-11-01T00:00:00Z',
          },
        ],
      },
      { path: /^\/api\/v1\/results\/exp-\d\/segments\/[^/]+$/, handler: async () => segmentAnswer(4) },
    ]) as unknown as typeof apiFetch,
  );
}

function calls(path: string) {
  return mockedApiFetch.mock.calls.filter(([p]) => p.split('?')[0] === path);
}

/** Every `GET /results/exp-1` (with or without a breakdown). */
const resultsCalls = () => calls('/api/v1/results/exp-1');
const freshCalls = () => resultsCalls().filter(([, o]) => query(o).use_cache === false);

function deferred<T = unknown>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

async function openPage(id = 'exp-1') {
  const view = render(<ResultsDashboard experimentId={id} />);
  await screen.findByTestId('experiment-summary');
  return view;
}

const button = () => screen.getByRole('button', { name: /^(Refresh results|Refreshing…)$/ });
const computedAt = () => screen.getByTestId('results-computed-at').textContent;
const summary = () => screen.getByTestId('experiment-summary');

/** Lets every pending answer and the state it sets land, without moving any timer. */
async function flush() {
  await act(async () => {
    for (let i = 0; i < 25; i += 1) await Promise.resolve();
  });
}

beforeEach(() => {
  mockedApiFetch.mockReset();
  mockAuth.mockReset();
  mockAuth.mockReturnValue(null);
  mockAuthConfig.mockReset();
  mockAuthConfig.mockReturnValue({ loading: false, config: LOCAL_AUTH_CONFIG, demo: null });
});

afterEach(() => {
  jest.useRealTimers();
});

// --- what is asked --------------------------------------------------------------

describe('the request', () => {
  it('a page load sends no use_cache, and the button computes the results now with the stored settings', async () => {
    install();
    await openPage();
    expect(resultsCalls()).toHaveLength(1);
    expect(sent(resultsCalls()[0][1])).not.toContain('use_cache');

    server.results = () => results(2600, FIRST_REFRESH_AT);
    fireEvent.click(button());
    await waitFor(() => expect(summary()).toHaveTextContent('2,600'));

    expect(freshCalls()).toHaveLength(1);
    expect(query(freshCalls()[0][1])).toEqual({ ...STORED, use_cache: false });
    expect(query(freshCalls()[0][1]).breakdown).toBeUndefined();
    expect(summary()).not.toHaveTextContent('2,000');
  });

  it('two clicks before the first answer arrives send one request', async () => {
    install();
    await openPage();
    const pending = deferred();
    server.results = () => pending.promise;

    act(() => {
      fireEvent.click(button());
      fireEvent.click(button());
    });
    expect(freshCalls()).toHaveLength(1);

    await act(async () => {
      pending.resolve(results(2600, FIRST_REFRESH_AT));
    });
    await waitFor(() => expect(summary()).toHaveTextContent('2,600'));
    expect(freshCalls()).toHaveLength(1);
  });

  it('nothing refreshes by itself: ten minutes with no click send no results request', async () => {
    jest.useFakeTimers();
    install();
    await openPage();
    await flush();
    const before = mockedApiFetch.mock.calls.length;
    expect(resultsCalls()).toHaveLength(1);

    await act(async () => {
      jest.advanceTimersByTime(10 * 60 * 1000);
    });
    await flush();

    expect(resultsCalls()).toHaveLength(1);
    expect(mockedApiFetch.mock.calls.length).toBe(before);
  });
});

// --- what the page shows ----------------------------------------------------------

describe('the states', () => {
  it('while computing: the numbers stay, the button says so, and a polite status says what is happening', async () => {
    install();
    await openPage();
    const pending = deferred();
    server.results = () => pending.promise;

    fireEvent.click(button());
    expect(button()).toHaveTextContent(BUSY);
    expect(button()).toHaveAttribute('aria-disabled', 'true');
    const status = screen.getByTestId('results-refresh-status');
    expect(status).toHaveAttribute('role', 'status');
    expect(status).toHaveAttribute('aria-live', 'polite');
    expect(status).toHaveTextContent(STATUS);
    expect(screen.queryByTestId('loading-skeleton')).not.toBeInTheDocument();
    expect(summary()).toHaveTextContent('2,000');
    expect(computedAt()).toBe('Results computed 1 Dec 2026, 16:30:35 UTC');

    await act(async () => {
      pending.resolve(results(2600, FIRST_REFRESH_AT));
    });
    await waitFor(() => expect(button()).toHaveTextContent(BUTTON));
    expect(status).toHaveTextContent('');
    expect(computedAt()).toBe('Results computed 1 Dec 2026, 16:31:05 UTC');
  });

  it('the computed-at line has seconds: two refreshes 30 s apart show different times', async () => {
    jest.useFakeTimers();
    install();
    await openPage();
    await flush();
    expect(computedAt()).toBe('Results computed 1 Dec 2026, 16:30:35 UTC');

    server.results = () => results(2600, FIRST_REFRESH_AT);
    fireEvent.click(button());
    await flush();
    const first = computedAt();
    expect(first).toBe('Results computed 1 Dec 2026, 16:31:05 UTC');

    await act(async () => {
      jest.advanceTimersByTime(30_000);
    });
    server.results = () => results(2900, SECOND_REFRESH_AT);
    fireEvent.click(button());
    await flush();
    expect(computedAt()).toBe('Results computed 1 Dec 2026, 16:31:35 UTC');
    expect(computedAt()).not.toBe(first);
    expect(freshCalls()).toHaveLength(2);
  });

  it('a 500 keeps the numbers and names the time of the ones shown, in fixed words', async () => {
    install();
    await openPage();
    server.results = () =>
      Promise.reject(new ApiError({ status: 500, detail: 'Traceback (most recent call last): secret_table' }));

    fireEvent.click(button());
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toBe(
      'The results could not be refreshed. Showing results computed 1 Dec 2026, 16:30:35 UTC.',
    );
    expect(document.body.textContent).not.toContain('secret_table');
    expect(summary()).toHaveTextContent('2,000');
    expect(screen.queryByTestId('error-state')).not.toBeInTheDocument();
    expect(computedAt()).toBe('Results computed 1 Dec 2026, 16:30:35 UTC');
  });

  it.each([
    [403, RESULTS_FORBIDDEN],
    [404, RESULTS_NOT_FOUND],
  ])('a %i replaces the page, as it does on a load', async (status, words) => {
    install();
    await openPage();
    server.results = () => Promise.reject(new ApiError({ status, detail: 'server words' }));
    fireEvent.click(button());
    const page = await screen.findByTestId('error-state');
    expect(page).toHaveTextContent(words);
    expect(screen.queryByTestId('experiment-summary')).not.toBeInTheDocument();
  });

  it('demo mode shows the button, which computes the results now like anywhere else', async () => {
    mockAuthConfig.mockReturnValue({ loading: false, config: LOCAL_AUTH_CONFIG, demo: { account: null } });
    install();
    await openPage();
    expect(screen.queryByRole('tab', { name: /live/i })).not.toBeInTheDocument();
    server.results = () => results(2600, FIRST_REFRESH_AT);
    fireEvent.click(button());
    await waitFor(() => expect(summary()).toHaveTextContent('2,600'));
    expect(freshCalls()).toHaveLength(1);
  });

  it.each(['VIEWER', 'ANALYST'])('a %s sees the same button and can use it', async (role) => {
    mockAuth.mockReturnValue({ user: { id: 'u1', role, is_superuser: false } });
    install();
    await openPage();
    expect(button()).toHaveTextContent(BUTTON);
    server.results = () => results(2600, FIRST_REFRESH_AT);
    fireEvent.click(button());
    await waitFor(() => expect(summary()).toHaveTextContent('2,600'));
    expect(query(freshCalls()[0][1])).toEqual({ ...STORED, use_cache: false });
  });
});

// --- the rest after an attempt -----------------------------------------------------

describe('the rest after an attempt', () => {
  it('starts when the attempt settles and lasts 30 s', async () => {
    jest.useFakeTimers();
    install();
    await openPage();
    await flush();
    const pending = deferred();
    server.results = () => pending.promise;

    fireEvent.click(button());
    // The request's own deadline is 120 s; the rest has not started yet.
    await act(async () => {
      jest.advanceTimersByTime(120_000);
    });
    expect(button()).toHaveTextContent(BUSY);

    await act(async () => {
      pending.resolve(results(2600, FIRST_REFRESH_AT));
    });
    await flush();
    expect(button()).toHaveTextContent(BUTTON);
    expect(button()).toHaveAttribute('aria-disabled', 'true');

    await act(async () => {
      jest.advanceTimersByTime(29_000);
    });
    expect(button()).toHaveAttribute('aria-disabled', 'true');
    fireEvent.click(button());
    expect(freshCalls()).toHaveLength(1);

    await act(async () => {
      jest.advanceTimersByTime(1_000);
    });
    expect(button()).not.toHaveAttribute('aria-disabled');
    server.results = () => results(2900, SECOND_REFRESH_AT);
    fireEvent.click(button());
    await flush();
    expect(freshCalls()).toHaveLength(2);
  });

  it('a failed attempt rests 30 s too', async () => {
    jest.useFakeTimers();
    install();
    await openPage();
    await flush();
    server.results = () => Promise.reject(new ApiError({ status: 500 }));
    fireEvent.click(button());
    await flush();
    expect(screen.getByTestId('results-refresh-failed')).toBeInTheDocument();
    await act(async () => {
      jest.advanceTimersByTime(29_000);
    });
    expect(button()).toHaveAttribute('aria-disabled', 'true');
    await act(async () => {
      jest.advanceTimersByTime(1_000);
    });
    expect(button()).not.toHaveAttribute('aria-disabled');
    // The failure still describes what is on screen until the next try.
    expect(screen.getByTestId('results-refresh-failed')).toBeInTheDocument();
  });

  it('a 429 waits for its Retry-After: unavailable at 59 s, available at 60 s', async () => {
    jest.useFakeTimers();
    install();
    await openPage();
    await flush();
    server.results = () => Promise.reject(new ApiError({ status: 429, detail: 'slow down', retryAfter: 60 }));
    fireEvent.click(button());
    await flush();
    expect(screen.getByRole('alert').textContent).toBe('Too many requests. Try again in 60 seconds.');
    expect(summary()).toHaveTextContent('2,000');

    await act(async () => {
      jest.advanceTimersByTime(59_000);
    });
    expect(button()).toHaveAttribute('aria-disabled', 'true');
    await act(async () => {
      jest.advanceTimersByTime(1_000);
    });
    expect(button()).not.toHaveAttribute('aria-disabled');
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('a 429 with no Retry-After it can read waits 30 s', async () => {
    jest.useFakeTimers();
    install();
    await openPage();
    await flush();
    server.results = () => Promise.reject(new ApiError({ status: 429 }));
    fireEvent.click(button());
    await flush();
    expect(screen.getByRole('alert').textContent).toBe('Too many requests. Try again in 30 seconds.');
    await act(async () => {
      jest.advanceTimersByTime(29_000);
    });
    expect(button()).toHaveAttribute('aria-disabled', 'true');
    await act(async () => {
      jest.advanceTimersByTime(1_000);
    });
    expect(button()).not.toHaveAttribute('aria-disabled');
  });

  it('a 429 with Retry-After: 0 waits 30 s, and never says 0 seconds', async () => {
    jest.useFakeTimers();
    install();
    await openPage();
    await flush();
    server.results = () => Promise.reject(new ApiError({ status: 429, retryAfter: 0 }));
    fireEvent.click(button());
    await flush();
    expect(screen.getByRole('alert').textContent).toBe('Too many requests. Try again in 30 seconds.');
    await act(async () => {
      jest.advanceTimersByTime(29_000);
    });
    expect(button()).toHaveAttribute('aria-disabled', 'true');
    await act(async () => {
      jest.advanceTimersByTime(1_000);
    });
    expect(button()).not.toHaveAttribute('aria-disabled');
  });

  it('a 429 with Retry-After: 1 says 1 second', async () => {
    jest.useFakeTimers();
    install();
    await openPage();
    await flush();
    server.results = () => Promise.reject(new ApiError({ status: 429, retryAfter: 1 }));
    fireEvent.click(button());
    await flush();
    expect(screen.getByRole('alert').textContent).toBe('Too many requests. Try again in 1 second.');
    await act(async () => {
      jest.advanceTimersByTime(1_000);
    });
    expect(button()).not.toHaveAttribute('aria-disabled');
  });

  it('an attempt that settles after the button has gone starts no rest', async () => {
    jest.useFakeTimers();
    const timers = jest.spyOn(globalThis, 'setTimeout');
    const rests = () => timers.mock.calls.filter(([, ms]) => ms === 30_000);
    try {
      install();
      const view = await openPage();
      await flush();
      const pending = deferred();
      server.results = () => pending.promise;
      fireEvent.click(button());
      await flush();

      // The page moves to another experiment: its load unmounts the button.
      server.results = () => results(7000, SECOND_REFRESH_AT, { experiment_id: 'exp-2' });
      view.rerender(<ResultsDashboard experimentId="exp-2" />);
      await flush();
      expect(summary()).toHaveTextContent('7,000');

      await act(async () => {
        pending.reject(new ApiError({ status: 500 }));
      });
      await flush();
      expect(rests()).toHaveLength(0);
      // The new page's button is its own, and available.
      expect(button()).not.toHaveAttribute('aria-disabled');
    } finally {
      timers.mockRestore();
    }
  });
});

// --- every panel ---------------------------------------------------------------------

describe('every panel is asked again', () => {
  it('the Sequential tab shows the new results’ block', async () => {
    install('exp-1', {
      experiment: experiment({ sequential_testing_enabled: true }),
      results: () => results(2000, LOADED_AT, { sequential_testing: sequentialBlock(0.48) }),
    });
    await openPage();
    fireEvent.click(screen.getByRole('tab', { name: /sequential/i }));
    expect(await screen.findByTestId('evidence-detail')).toHaveTextContent('p-value: 0.4800');

    server.results = () => results(2600, FIRST_REFRESH_AT, { sequential_testing: sequentialBlock(0.03) });
    fireEvent.click(button());
    await waitFor(() => expect(screen.getByTestId('evidence-detail')).toHaveTextContent('p-value: 0.0300'));
    expect(summary()).toHaveTextContent('2,600');
  });

  it('when the results carry no block, the Sequential tab asks its own route again', async () => {
    install('exp-1', { experiment: experiment({ sequential_testing_enabled: true }) });
    await openPage();
    fireEvent.click(await screen.findByRole('tab', { name: /sequential/i }));
    expect(await screen.findByTestId('evidence-detail')).toHaveTextContent('p-value: 0.4800');
    expect(calls('/api/v1/results/exp-1/sequential')).toHaveLength(1);

    server.sequential = () => sequentialBlock(0.03);
    fireEvent.click(button());
    await waitFor(() => expect(screen.getByTestId('evidence-detail')).toHaveTextContent('p-value: 0.0300'));
    expect(calls('/api/v1/results/exp-1/sequential')).toHaveLength(2);
  });

  it('the Trends series is asked again, and the new one is shown', async () => {
    install();
    await openPage();
    fireEvent.click(screen.getByRole('tab', { name: 'Trends' }));
    expect(screen.getByTestId('trend-empty')).toBeInTheDocument();
    expect(calls('/api/v1/results/exp-1/daily')).toHaveLength(1);

    const point = { date: '2026-12-01', sample_size: 2600, conversions: 300, mean: 0.115 };
    server.daily = () => ({
      experiment_id: 'exp-1',
      metric_id: null,
      series: [
        { variant_id: 'ctrl', variant_name: 'Control', is_control: true, values: [point], cumulative: [point] },
      ],
    });
    fireEvent.click(button());
    await waitFor(() => expect(screen.getByTestId('trend-chart')).toBeInTheDocument());
    expect(screen.getByTestId('trend-line')).toHaveTextContent('Control');
    expect(screen.queryByTestId('trend-empty')).not.toBeInTheDocument();
    expect(calls('/api/v1/results/exp-1/daily')).toHaveLength(2);
  });

  it('the Sample Size tab keeps what was typed, and the Planned sample card is asked again with nothing typed', async () => {
    install();
    await openPage();
    await waitFor(() => expect(screen.getByTestId('planned-sample')).toHaveTextContent('1,000 of 50,000'));
    fireEvent.click(screen.getByRole('tab', { name: 'Sample Size' }));
    const mde = await screen.findByTestId('sample-size-mde-input');
    fireEvent.change(mde, { target: { value: '10' } });
    fireEvent.click(screen.getByRole('button', { name: 'Recalculate' }));
    const sizeCalls = () => calls('/api/v1/results/exp-1/sample-size');
    await waitFor(() => expect(sizeCalls()).toHaveLength(2));
    expect(query(sizeCalls()[1][1]).mde).toBe(0.1);

    server.sampleSize = () => sampleSize(1500);
    fireEvent.click(button());
    await waitFor(() => expect(sizeCalls()).toHaveLength(4));
    const [typed, planned] = sizeCalls()
      .slice(2)
      .map(([, o]) => Object.fromEntries(Object.entries(query(o)).filter(([, v]) => v !== undefined)));
    expect([typed, planned]).toEqual(expect.arrayContaining([{ mde: 0.1 }, {}]));
    await waitFor(() => expect(screen.getByTestId('planned-sample')).toHaveTextContent('1,500 of 50,000'));
    expect(screen.getByTestId('sample-size-mde-input')).toHaveValue('10');
  });

  it('a chosen key breakdown is computed now, with the stored settings', async () => {
    install();
    await openPage();
    fireEvent.click(screen.getByRole('tab', { name: /breakdowns/i }));
    fireEvent.change(screen.getByTestId('breakdown-selector'), { target: { value: 'platform' } });
    const table = await screen.findByTestId('segment-comparison-table');
    expect(table).toHaveTextContent('ios');
    const breakdownCalls = () => resultsCalls().filter(([, o]) => query(o).breakdown);
    expect(sent(breakdownCalls()[0][1])).not.toContain('use_cache');

    server.breakdown = () => ({ ...results(2600, FIRST_REFRESH_AT), breakdown: breakdown('platform', 'android') });
    fireEvent.click(button());
    await waitFor(() => expect(screen.getByTestId('segment-comparison-table')).toHaveTextContent('android'));
    expect(breakdownCalls()).toHaveLength(2);
    expect(query(breakdownCalls()[1][1])).toEqual({ breakdown: 'platform', ...STORED, use_cache: false });
  });

  it('a breakdown chosen while the refresh runs is not overwritten by the earlier key’s answer', async () => {
    install();
    await openPage();
    fireEvent.click(screen.getByRole('tab', { name: /breakdowns/i }));
    const select = screen.getByTestId('breakdown-selector');
    fireEvent.change(select, { target: { value: 'platform' } });
    expect(await screen.findByTestId('segment-comparison-table')).toHaveTextContent('ios');

    const platformNow = deferred();
    server.breakdown = (o) =>
      query(o).use_cache === false
        ? platformNow.promise
        : { ...results(2000, LOADED_AT), breakdown: breakdown(String(query(o).breakdown), 'US') };
    fireEvent.click(button());
    await waitFor(() => expect(freshCalls().filter(([, o]) => query(o).breakdown)).toHaveLength(1));

    fireEvent.change(select, { target: { value: 'country' } });
    await waitFor(() => expect(screen.getByTestId('segment-comparison-table')).toHaveTextContent('US'));

    await act(async () => {
      platformNow.resolve({ ...results(2600, FIRST_REFRESH_AT), breakdown: breakdown('platform', 'android') });
    });
    await flush();
    expect(select).toHaveValue('country');
    expect(screen.getByTestId('segment-comparison-table')).toHaveTextContent('US');
    expect(screen.getByTestId('segment-comparison-table')).not.toHaveTextContent('android');
  });

  it('a chosen segment’s results are asked again', async () => {
    install();
    await openPage();
    const picker = screen.getByRole('combobox', { name: 'Show results for' });
    fireEvent.focus(picker);
    await waitFor(() => expect(within(picker).getByRole('option', { name: SEG_NAME })).toBeInTheDocument());
    fireEvent.change(picker, { target: { value: SEG } });
    await screen.findByTestId('segment-banner');
    const segmentCalls = () => calls(`/api/v1/results/exp-1/segments/${SEG}`);
    expect(segmentCalls()).toHaveLength(1);

    fireEvent.click(button());
    await waitFor(() => expect(segmentCalls()).toHaveLength(2));
    expect(await screen.findByTestId('segment-banner')).toBeInTheDocument();
  });

  it('a CUPED tab never opened is not asked for', async () => {
    install('exp-1', { experiment: experiment({ variance_reduction_config: { method: 'cuped' } }) });
    await openPage();
    const cupedCalls = () => calls('/api/v1/results/exp-1/cuped');
    fireEvent.click(button());
    await waitFor(() => expect(freshCalls()).toHaveLength(1));
    await flush();
    expect(cupedCalls()).toHaveLength(0);
  });

  it('an opened CUPED tab is asked again', async () => {
    jest.useFakeTimers();
    install('exp-1', { experiment: experiment({ variance_reduction_config: { method: 'cuped' } }) });
    await openPage();
    await flush();
    const cupedCalls = () => calls('/api/v1/results/exp-1/cuped');
    fireEvent.click(screen.getByRole('tab', { name: 'CUPED (beta)' }));
    await flush();
    expect(cupedCalls()).toHaveLength(1);
    fireEvent.click(button());
    await flush();
    expect(cupedCalls()).toHaveLength(2);
  });
});

// --- only the latest answer lands -------------------------------------------------------

describe('a late answer', () => {
  it('a refresh that answers after the page moved to another experiment is dropped', async () => {
    install();
    const view = await openPage('exp-1');
    const pending = deferred();
    server.results = () => pending.promise;
    fireEvent.click(button());
    await waitFor(() => expect(freshCalls()).toHaveLength(1));

    server.results = () => results(7000, SECOND_REFRESH_AT, { experiment_id: 'exp-2' });
    view.rerender(<ResultsDashboard experimentId="exp-2" />);
    await waitFor(() => expect(summary()).toHaveTextContent('7,000'));

    await act(async () => {
      pending.resolve(results(2600, FIRST_REFRESH_AT));
    });
    await flush();
    expect(summary()).toHaveTextContent('7,000');
    expect(summary()).not.toHaveTextContent('2,600');
    expect(computedAt()).toBe('Results computed 1 Dec 2026, 16:31:35 UTC');
  });
});
