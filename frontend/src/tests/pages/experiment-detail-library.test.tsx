/**
 * The experiment page and the metric library (#2213, beta).
 *
 * What is pinned:
 *  - a metric with a link reads "From the library: <current name>" (a link),
 *    and, when the server's `differing_fields` holds a field that decides how
 *    a metric is measured, which fields and both values and what to do about
 *    it (a draft picks again; a started experiment is fixed). The fields come
 *    from the server, never from a comparison in the browser;
 *  - the page reads the library once: one `GET /uses?experiment_id=` and one
 *    `GET /{id}` per distinct library metric, however many rows link, and
 *    nothing when no metric links;
 *  - a failed read shows one quiet sentence, a refused one nothing;
 *  - the draft's design edit sends the pick's description and link, and a
 *    stored linked metric keeps its link through a save that renames it;
 *  - the design form makes no call to the library until the picker is pressed.
 *
 * Every case renders the page module itself, with `apiFetch` mocked and a
 * RESOLVED user (a null user is offered everything).
 */
import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import axe from 'axe-core';
import ExperimentDetailPage from '@/pages/experiments/[id]';
import { ApiFetchOptions, apiFetch } from '@/services/api';
import { Experiment } from '@/types/experiments';
import { LIBRARY_COPY } from '@/utils/metricLibrary';
import { apiError, makeRouter, routedApi } from './helpers/apiMock';

jest.mock('@/services/api', () => ({
  ...jest.requireActual('@/services/api'),
  apiFetch: jest.fn(),
}));

const mockRouter = makeRouter({ pathname: '/experiments/[id]', query: { id: 'exp-1' } });
jest.mock('next/router', () => ({ useRouter: () => mockRouter }));

jest.mock('next/head', () => {
  const Head = ({ children }: { children: React.ReactNode }) => <>{children}</>;
  Head.displayName = 'MockHead';
  return Head;
});

const mockUseAuth = jest.fn();
jest.mock('@/contexts/AuthContext', () => ({ useAuth: () => mockUseAuth() }));

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;

const STAMPS = { experiment_id: 'exp-1', created_at: '2026-10-01T10:00:00', updated_at: '2026-10-01T10:00:00' };
const LIBRARY = '/api/v1/metric-library';

const metric = (n: number, overrides: Record<string, unknown> = {}) => ({
  id: `m-${n}`,
  name: `Metric ${n}`,
  description: null,
  event_name: 'purchase',
  metric_type: 'revenue',
  is_primary: n === 1,
  aggregation_method: 'sum',
  minimum_sample_size: 100,
  expected_effect: null,
  event_value_path: null,
  lower_is_better: false,
  conversion_window_hours: null,
  library_metric_id: null,
  ...STAMPS,
  ...overrides,
});

const BASE: Experiment = {
  id: 'exp-1',
  name: 'Checkout colour',
  key: 'checkout-colour',
  description: null,
  hypothesis: null,
  experiment_type: 'a_b',
  status: 'draft',
  targeting_rules: null,
  tags: null,
  owner_id: 'someone-else',
  start_date: null,
  end_date: null,
  created_at: '2026-09-01T10:00:00Z',
  updated_at: '2026-09-01T10:00:00Z',
  sequential_testing_enabled: false,
  variants: [
    { id: 'v-1', name: 'Control', description: null, is_control: true, traffic_allocation: 50, configuration: null, ...STAMPS },
    { id: 'v-2', name: 'Blue', description: null, is_control: false, traffic_allocation: 50, configuration: null, ...STAMPS },
  ],
  metrics: [],
} as unknown as Experiment;

const withMetrics = (metrics: unknown[], status: Experiment['status'] = 'draft'): Experiment =>
  ({ ...BASE, status, metrics }) as unknown as Experiment;

const LIB = (id: string, overrides: Record<string, unknown> = {}) => ({
  id,
  name: `Library ${id}`,
  description: null,
  event_name: 'purchase',
  metric_type: 'revenue',
  lower_is_better: false,
  conversion_window_hours: null,
  archived: false,
  archived_at: null,
  experiment_count: 1,
  created_at: '2026-09-01T10:00:00Z',
  updated_at: '2026-09-01T10:00:00Z',
  ...overrides,
});

const use = (metricNumber: number, libraryId: string, differing: string[] = []) => ({
  experiment_id: 'exp-1',
  experiment_name: 'Checkout colour',
  experiment_status: 'draft',
  metric_id: `m-${metricNumber}`,
  metric_name: `Metric ${metricNumber}`,
  library_metric_id: libraryId,
  differing_fields: differing,
});

interface Serve {
  uses?: Array<Record<string, unknown>> | (() => unknown);
  library?: Record<string, ReturnType<typeof LIB>>;
  put?: (body: Record<string, unknown>) => unknown;
  libraryList?: unknown[];
}

function install(current: Experiment, { uses = [], library = {}, put, libraryList = [] }: Serve = {}) {
  const routes = [
    { path: '/api/v1/experiments/exp-1', handler: () => current },
    { path: '/api/v1/holdout', handler: () => null },
    {
      path: `${LIBRARY}/uses`,
      handler: () => (typeof uses === 'function' ? uses() : { items: uses, total: uses.length }),
    },
    { path: LIBRARY, handler: () => ({ items: libraryList, total: libraryList.length }) },
    ...Object.entries(library).map(([id, body]) => ({ path: `${LIBRARY}/${id}`, handler: () => body })),
    {
      method: 'PUT',
      path: '/api/v1/experiments/exp-1',
      handler: (_p: string, o: ApiFetchOptions) => (put ? put(o.json as Record<string, unknown>) : current),
    },
  ];
  mockedApiFetch.mockImplementation(routedApi(routes) as unknown as typeof apiFetch);
}

async function renderPage(current: Experiment, serve: Serve = {}) {
  install(current, serve);
  const view = render(<ExperimentDetailPage />);
  await screen.findByTestId('experiment-detail');
  return view;
}

function signIn(role: string) {
  mockUseAuth.mockReturnValue({
    user: { id: 'user-1', email: `${role.toLowerCase()}@demo.com`, username: role.toLowerCase(), role, is_superuser: false },
    status: 'authenticated',
  });
}

const libraryCalls = () => mockedApiFetch.mock.calls.filter(([p]) => String(p).startsWith(LIBRARY));
const callPaths = () => libraryCalls().map(([p]) => String(p));
const type = (id: string, value: string) => fireEvent.change(screen.getByTestId(id), { target: { value } });

beforeEach(() => {
  mockedApiFetch.mockReset();
  mockRouter.push.mockClear();
  signIn('ADMIN');
});

describe('the lines of a linked metric', () => {
  it('names the library metric as it is now, as a link, and shows no differs line for an unchanged copy', async () => {
    await renderPage(withMetrics([metric(1, { library_metric_id: 'lib-a' })]), {
      uses: [use(1, 'lib-a')],
      library: { 'lib-a': LIB('lib-a', { name: 'Revenue per user (renamed)' }) },
    });
    const line = await screen.findByTestId('library-metric-provenance');
    expect(line).toHaveTextContent('From the library: Revenue per user (renamed)');
    expect(line.querySelector('a')).toHaveAttribute('href', '/experiments/metric-library/lib-a');
    expect(screen.queryByTestId('library-metric-differs')).toBeNull();
  });

  it('a rename or a new description alone is not a difference', async () => {
    await renderPage(withMetrics([metric(1, { library_metric_id: 'lib-a' })]), {
      uses: [use(1, 'lib-a', ['name', 'description'])],
      library: { 'lib-a': LIB('lib-a') },
    });
    await screen.findByTestId('library-metric-provenance');
    expect(screen.queryByTestId('library-metric-differs')).toBeNull();
  });

  it('names each measuring field with both values, and what a draft does about it', async () => {
    await renderPage(withMetrics([metric(1, { library_metric_id: 'lib-a', conversion_window_hours: 24 })], 'draft'), {
      uses: [use(1, 'lib-a', ['name', 'event_name', 'lower_is_better', 'conversion_window_hours'])],
      library: {
        'lib-a': LIB('lib-a', { event_name: 'order_completed', lower_is_better: true, conversion_window_hours: 168 }),
      },
    });
    const differs = await screen.findByTestId('library-metric-differs');
    expect(differs).toHaveTextContent(
      'event name (library: order_completed, here: purchase); lower is better (library: yes, here: no); ' +
        'conversion window (library: 7 days, here: 1 day)',
    );
    expect(differs).toHaveTextContent(LIBRARY_COPY.draftRepick);
    expect(differs).not.toHaveTextContent(LIBRARY_COPY.startedFixed);
  });

  it.each(['active', 'paused', 'completed'] as const)('says a %s experiment is fixed', async (status) => {
    await renderPage(withMetrics([metric(1, { library_metric_id: 'lib-a' })], status), {
      uses: [use(1, 'lib-a', ['metric_type'])],
      library: { 'lib-a': LIB('lib-a', { metric_type: 'count' }) },
    });
    const differs = await screen.findByTestId('library-metric-differs');
    expect(differs).toHaveTextContent('type (library: Count, here: Revenue)');
    expect(differs).toHaveTextContent(LIBRARY_COPY.startedFixed);
    expect(differs).not.toHaveTextContent(LIBRARY_COPY.draftRepick);
  });

  it('says so when the library metric is archived', async () => {
    await renderPage(withMetrics([metric(1, { library_metric_id: 'lib-a' })]), {
      uses: [use(1, 'lib-a')],
      library: { 'lib-a': LIB('lib-a', { archived: true, archived_at: '2026-10-05T10:00:00' }) },
    });
    expect(await screen.findByTestId('library-metric-archived-note')).toHaveTextContent('That library metric is archived.');
  });

  it('shows nothing on a metric with no link, beside one that has one', async () => {
    await renderPage(withMetrics([metric(1, { library_metric_id: 'lib-a' }), metric(2)]), {
      uses: [use(1, 'lib-a')],
      library: { 'lib-a': LIB('lib-a') },
    });
    await screen.findByTestId('library-metric-provenance');
    expect(screen.getAllByTestId('metric-row')).toHaveLength(2);
    expect(screen.getAllByTestId('library-metric-provenance')).toHaveLength(1);
  });

  it('has no accessibility violation with a differs line (axe, contrast off)', async () => {
    const { container } = await renderPage(withMetrics([metric(1, { library_metric_id: 'lib-a' })]), {
      uses: [use(1, 'lib-a', ['event_name'])],
      library: { 'lib-a': LIB('lib-a', { event_name: 'order_completed' }) },
    });
    await screen.findByTestId('library-metric-differs');
    const section = container.querySelector('[data-testid="metrics-list"]')?.closest('section') as HTMLElement;
    const result = await axe.run(section, { rules: { 'color-contrast': { enabled: false } } });
    expect(result.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.html).join(' | ')}`)).toEqual([]);
  });
});

describe('how often the page reads the library', () => {
  it('reads once for the page: three linked rows on two library metrics are one /uses and two /{id}', async () => {
    await renderPage(
      withMetrics([
        metric(1, { library_metric_id: 'lib-a' }),
        metric(2, { library_metric_id: 'lib-b' }),
        metric(3, { library_metric_id: 'lib-a' }),
      ]),
      {
        uses: [use(1, 'lib-a'), use(2, 'lib-b'), use(3, 'lib-a')],
        library: { 'lib-a': LIB('lib-a'), 'lib-b': LIB('lib-b') },
      },
    );
    await waitFor(() => expect(screen.getAllByTestId('library-metric-provenance')).toHaveLength(3));
    expect(callPaths().sort()).toEqual([`${LIBRARY}/lib-a`, `${LIBRARY}/lib-b`, `${LIBRARY}/uses`]);
    expect(libraryCalls().find(([p]) => p === `${LIBRARY}/uses`)?.[1]).toEqual({
      query: { library_metric_id: undefined, experiment_id: 'exp-1' },
    });
  });

  it('makes no call to the library when no metric links', async () => {
    await renderPage(withMetrics([metric(1), metric(2)]));
    expect(screen.getAllByTestId('metric-row')).toHaveLength(2);
    expect(libraryCalls()).toEqual([]);
  });

  it('makes no call to the library while the draft design form is open and the picker is not pressed', async () => {
    await renderPage(withMetrics([metric(1), metric(2)]));
    fireEvent.click(screen.getByTestId('experiment-edit-variants'));
    expect(screen.getByTestId('design-form')).toBeInTheDocument();
    expect(screen.getByTestId('metric-library-picker')).toBeInTheDocument();
    expect(libraryCalls()).toEqual([]);
  });
});

describe('a read that fails', () => {
  it('shows one quiet sentence for the page, however many rows link', async () => {
    await renderPage(withMetrics([metric(1, { library_metric_id: 'lib-a' }), metric(2, { library_metric_id: 'lib-b' })]), {
      uses: () => {
        throw apiError(500, 'Traceback PLANTED-500');
      },
    });
    expect(await screen.findByTestId('library-lines-failed')).toHaveTextContent(LIBRARY_COPY.linesFailed);
    expect(screen.getAllByTestId('library-lines-failed')).toHaveLength(1);
    expect(screen.queryByTestId('library-metric-provenance')).toBeNull();
    expect(document.body.textContent).not.toContain('PLANTED');
  });

  it('a 403 shows nothing at all', async () => {
    await renderPage(withMetrics([metric(1, { library_metric_id: 'lib-a' })]), {
      uses: () => {
        throw apiError(403, 'Not enough permissions');
      },
      library: { 'lib-a': LIB('lib-a') },
    });
    await waitFor(() => expect(libraryCalls().length).toBeGreaterThan(0));
    await waitFor(() => expect(mockedApiFetch.mock.results.every((r) => r.type === 'return')).toBe(true));
    expect(screen.queryByTestId('library-lines-failed')).toBeNull();
    expect(screen.queryByTestId('library-metric-provenance')).toBeNull();
    expect(screen.getByTestId('experiment-detail')).toBeInTheDocument();
  });
});

describe('the draft design edit', () => {
  const putBody = () => {
    const puts = mockedApiFetch.mock.calls.filter(([, o]) => (o?.method ?? 'GET').toUpperCase() === 'PUT');
    expect(puts).toHaveLength(1);
    return puts[0][1]?.json as { metrics: Record<string, unknown>[] };
  };

  it('a pick sends its description and its link in the PUT, with the stored metric unchanged', async () => {
    const stored = metric(1, { description: 'Order value', event_name: 'purchase' });
    await renderPage(withMetrics([stored]), {
      libraryList: [LIB('lib-new', { name: 'Refunds', event_name: 'refund', metric_type: 'count', description: 'Money back' })],
      put: (body) => ({ ...withMetrics([]), metrics: body.metrics }),
    });
    fireEvent.click(screen.getByTestId('experiment-edit-variants'));
    fireEvent.click(screen.getByTestId('metric-library-picker-open'));
    fireEvent.change(await screen.findByTestId('metric-library-picker-select'), { target: { value: 'lib-new' } });
    fireEvent.click(screen.getByTestId('metric-library-picker-add'));
    fireEvent.click(screen.getByTestId('design-save'));
    await waitFor(() => expect(mockedApiFetch.mock.calls.some(([, o]) => o?.method === 'PUT')).toBe(true));
    const { metrics } = putBody();
    expect(metrics).toHaveLength(2);
    expect(metrics[0]).toMatchObject({ name: 'Metric 1', description: 'Order value', library_metric_id: null });
    expect(metrics[1]).toMatchObject({
      name: 'Refunds',
      event_name: 'refund',
      metric_type: 'count',
      description: 'Money back',
      library_metric_id: 'lib-new',
      is_primary: false,
    });
  });

  it('a stored linked metric keeps its link through a save that only renames it', async () => {
    await renderPage(withMetrics([metric(1, { library_metric_id: 'lib-a', description: 'Order value' })]), {
      uses: [use(1, 'lib-a')],
      library: { 'lib-a': LIB('lib-a') },
      put: (body) => ({ ...withMetrics([]), metrics: body.metrics }),
    });
    fireEvent.click(screen.getByTestId('experiment-edit-variants'));
    type('metric-name-0', 'Spend');
    fireEvent.click(screen.getByTestId('design-save'));
    await waitFor(() => expect(mockedApiFetch.mock.calls.some(([, o]) => o?.method === 'PUT')).toBe(true));
    expect(putBody().metrics[0]).toMatchObject({ name: 'Spend', library_metric_id: 'lib-a', description: 'Order value' });
  });
});

describe('the read-only roles', () => {
  it.each(['ANALYST', 'VIEWER'])('%s reads the same lines and is offered no picker', async (role) => {
    signIn(role);
    await renderPage(withMetrics([metric(1, { library_metric_id: 'lib-a' })]), {
      uses: [use(1, 'lib-a', ['event_name'])],
      library: { 'lib-a': LIB('lib-a', { event_name: 'order_completed' }) },
    });
    expect(await screen.findByTestId('library-metric-differs')).toBeInTheDocument();
    expect(screen.queryByTestId('experiment-edit-variants')).toBeNull();
    expect(screen.queryByTestId('metric-library-picker')).toBeNull();
  });
});
