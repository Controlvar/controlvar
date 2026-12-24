/**
 * The Experiments list shows every experiment, not only the API's first page.
 *
 * The API answers at most 100 experiments, newest first, when no `limit` is
 * sent, and the list used to send none: with 105 experiments the five oldest
 * were missing, with no count line or notice, and could not be opened from
 * the list. The mock below answers as the API does (the status filter first,
 * then the page, 100 by default), so a page that reads only one page fails
 * here.
 */
import React from 'react';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import ExperimentsPage from '@/pages/experiments/index';
import { apiFetch, ApiFetchOptions, buildQuery } from '@/services/api';
import { Experiment, ExperimentStatus } from '@/types/experiments';
import { apiError, makeRouter, routedApi } from './helpers/apiMock';

jest.mock('@/services/api', () => ({
  ...jest.requireActual('@/services/api'),
  apiFetch: jest.fn(),
}));

const mockRouter = makeRouter({ pathname: '/experiments', asPath: '/experiments' });
jest.mock('next/router', () => ({ useRouter: () => mockRouter }));

// No session, as in experiments-index.test.tsx: the list is the same for every user.
jest.mock('@/contexts/AuthContext', () => ({ useOptionalAuth: () => null }));

jest.mock('next/head', () => {
  const Head = ({ children }: { children: React.ReactNode }) => <>{children}</>;
  Head.displayName = 'MockHead';
  return Head;
});

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;

const LIST = '/api/v1/experiments';

function experiment(n: number, status: ExperimentStatus = 'draft'): Experiment {
  const id = String(n).padStart(3, '0');
  return {
    id: `exp-${id}`,
    name: `Experiment ${id}`,
    key: `experiment-${id}`,
    experiment_type: 'a_b',
    status,
    targeting_rules: null,
    owner_id: 'user-1',
    start_date: null,
    end_date: null,
    created_at: '2026-09-01T10:00:00Z',
    updated_at: '2026-09-01T10:00:00Z',
    variants: [
      { id: `v1-${id}`, name: 'Control', is_control: true, traffic_allocation: 50 },
      { id: `v2-${id}`, name: 'B', is_control: false, traffic_allocation: 50 },
    ],
    metrics: [],
  };
}

/** `count` experiments numbered from `from`, in the API's order (newest first). */
function experiments(count: number, from = 0, status: ExperimentStatus = 'draft') {
  return Array.from({ length: count }, (_, i) => experiment(from + i, status));
}

/**
 * `GET /api/v1/experiments` as the API answers it: `status_filter` narrows the
 * experiments, then `skip` and `limit` (100 when not sent) take the page, and
 * `total` counts the narrowed experiments. `refuse` fails the pages it names.
 */
function serve(all: Experiment[], opts: { refuse?: (query: Record<string, unknown>) => boolean } = {}) {
  mockedApiFetch.mockImplementation(
    routedApi([
      {
        path: LIST,
        handler: (_p: string, options: ApiFetchOptions) => {
          const q = (options.query ?? {}) as Record<string, unknown>;
          if (opts.refuse?.(q)) throw apiError(500, 'Could not list the experiments');
          const matching = all.filter((e) => q.status_filter === undefined || e.status === q.status_filter);
          const skip = typeof q.skip === 'number' ? q.skip : 0;
          const limit = typeof q.limit === 'number' ? q.limit : 100;
          return { items: matching.slice(skip, skip + limit), total: matching.length, skip, limit };
        },
      },
    ]) as unknown as typeof apiFetch,
  );
}

/** The query string of each list read, in order. */
function listReads(): string[] {
  return mockedApiFetch.mock.calls
    .filter(([p]) => String(p) === LIST)
    .map(([, o]) => buildQuery((o as ApiFetchOptions | undefined)?.query));
}

const shownIds = () =>
  within(screen.getByTestId('experiments-table'))
    .getAllByTestId('experiment-row')
    .map((row) => row.getAttribute('data-experiment-id'));

beforeEach(() => {
  mockedApiFetch.mockReset();
});

describe('the Experiments list reads every page', () => {
  it('shows all 150 experiments of two pages, in the order the API gives', async () => {
    const all = experiments(150);
    serve(all);
    render(<ExperimentsPage />);
    const table = await screen.findByTestId('experiments-table');
    expect(within(table).getAllByTestId('experiment-row')).toHaveLength(150);
    expect(shownIds()).toEqual(all.map((e) => e.id));
    expect(within(table).getByText('Experiment 149')).toBeInTheDocument();
    expect(listReads()).toEqual(['?skip=0&limit=100', '?skip=100&limit=100']);
  });

  it.each([
    [99, ['?skip=0&limit=100']],
    [100, ['?skip=0&limit=100', '?skip=100&limit=100']],
    [105, ['?skip=0&limit=100', '?skip=100&limit=100']],
    [200, ['?skip=0&limit=100', '?skip=100&limit=100', '?skip=200&limit=100']],
  ])('with %i experiments reads the pages %j and shows every experiment', async (count, reads) => {
    const all = experiments(count);
    serve(all);
    render(<ExperimentsPage />);
    await screen.findByTestId('experiments-table');
    expect(shownIds()).toEqual(all.map((e) => e.id));
    expect(listReads()).toEqual(reads);
  });
});

describe('a status filter narrows the whole list, not its first page', () => {
  it.each<[string, ExperimentStatus, ExperimentStatus]>([
    ['Draft', 'draft', 'active'],
    ['Active', 'active', 'draft'],
    ['Archived', 'archived', 'completed'],
  ])('%s lists all 130 matching experiments of two pages', async (_label, status, other) => {
    const matching = experiments(130, 0, status);
    serve([...matching, ...experiments(20, 500, other)]);
    render(<ExperimentsPage />);
    await screen.findByTestId('experiments-table');
    expect(shownIds()).toHaveLength(150);

    mockedApiFetch.mockClear();
    fireEvent.click(screen.getByTestId(`filter-${status}`));
    await waitFor(() => expect(shownIds()).toHaveLength(130));
    expect(shownIds()).toEqual(matching.map((e) => e.id));
    expect(listReads()).toEqual([
      `?status_filter=${status}&skip=0&limit=100`,
      `?status_filter=${status}&skip=100&limit=100`,
    ]);
  });
});

describe('a page that fails', () => {
  it('shows the error and no experiments, never the first page as if it were the list', async () => {
    serve(experiments(150), { refuse: (q) => q.skip === 100 });
    render(<ExperimentsPage />);

    expect(await screen.findByTestId('experiments-error')).toHaveTextContent('Could not list the experiments');
    expect(screen.queryByTestId('experiments-table')).toBeNull();
    expect(screen.queryAllByTestId('experiment-row')).toHaveLength(0);
    expect(screen.queryByTestId('experiments-empty')).toBeNull();
    expect(screen.queryByTestId('first-run-checklist')).toBeNull();
    expect(listReads()).toEqual(['?skip=0&limit=100', '?skip=100&limit=100']);
  });

  it("under a filter shows the error, not the earlier list or the filter's first page", async () => {
    serve([...experiments(130, 0, 'active'), ...experiments(20, 500, 'draft')], {
      refuse: (q) => q.status_filter === 'active' && q.skip === 100,
    });
    render(<ExperimentsPage />);
    await screen.findByTestId('experiments-table');
    expect(shownIds()).toHaveLength(150);

    fireEvent.click(screen.getByTestId('filter-active'));
    expect(await screen.findByTestId('experiments-error')).toBeInTheDocument();
    expect(screen.queryByTestId('experiments-table')).toBeNull();
    expect(screen.queryAllByTestId('experiment-row')).toHaveLength(0);
    expect(screen.queryByTestId('experiments-empty')).toBeNull();
  });
});
