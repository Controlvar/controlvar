/**
 * The Feature Flags list shows every flag, not only the API's first page.
 *
 * The API answers at most 100 flags when no `limit` is sent, and the list
 * used to send none: with 150 flags it showed 100 and said "Showing 100 of 150
 * flags.", and the rest could not be opened from it. The mock below answers as
 * the API does (the filters first, then the page, 100 by default), so a page
 * that reads only one page fails here.
 */
import React from 'react';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import FeatureFlagsPage from '@/pages/feature-flags/index';
import { apiFetch, ApiFetchOptions, buildQuery } from '@/services/api';
import { FeatureFlagListItem } from '@/services/featureFlags';
import { apiError, makeRouter, routedApi } from './helpers/apiMock';

jest.mock('@/services/api', () => ({
  ...jest.requireActual('@/services/api'),
  apiFetch: jest.fn(),
}));

const mockRouter = makeRouter({ pathname: '/feature-flags', asPath: '/feature-flags' });
jest.mock('next/router', () => ({ useRouter: () => mockRouter }));

// No session, as in feature-flags-index.test.tsx: the page keeps every control.
jest.mock('@/contexts/AuthContext', () => ({ useOptionalAuth: () => undefined }));

jest.mock('next/head', () => {
  const Head = ({ children }: { children: React.ReactNode }) => <>{children}</>;
  Head.displayName = 'MockHead';
  return Head;
});

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;

const LIST = '/api/v1/feature-flags';

type Status = 'active' | 'inactive' | 'archived';

function flag(n: number, status: Status = 'inactive', extra: Partial<FeatureFlagListItem> = {}): FeatureFlagListItem {
  const id = String(n).padStart(3, '0');
  return {
    id: `id-${id}`,
    key: `flag_${id}`,
    name: `Flag ${id}`,
    status,
    is_active: status === 'active',
    rollout_percentage: 10,
    targeting_rules: null,
    owner_id: 'user-1',
    created_at: '2026-09-01T10:00:00Z',
    updated_at: '2026-09-05T10:00:00Z',
    ...extra,
  };
}

/** `count` flags numbered from `from`. */
function flags(count: number, from = 0, status: Status = 'inactive', extra: Partial<FeatureFlagListItem> = {}) {
  return Array.from({ length: count }, (_, i) => flag(from + i, status, extra));
}

/**
 * `GET /api/v1/feature-flags` as the API answers it: `status` and `stale`
 * narrow the flags, then `skip` and `limit` (100 when not sent) take the page,
 * and `total` counts the narrowed flags. `refuse` fails the pages it names;
 * `pageCap` answers fewer than asked for, as a server with a lower cap would.
 */
function serve(all: FeatureFlagListItem[], opts: { refuse?: (query: Record<string, unknown>) => boolean; pageCap?: number } = {}) {
  mockedApiFetch.mockImplementation(
    routedApi([
      {
        path: LIST,
        handler: (_p: string, options: ApiFetchOptions) => {
          const q = (options.query ?? {}) as Record<string, unknown>;
          if (opts.refuse?.(q)) throw apiError(500, 'Internal Server Error');
          const matching = all.filter(
            (f) =>
              (q.status === undefined || String(f.status).toUpperCase() === q.status) &&
              (q.stale === undefined || (f.stale === true) === q.stale),
          );
          const skip = typeof q.skip === 'number' ? q.skip : 0;
          const asked = typeof q.limit === 'number' ? q.limit : 100;
          const limit = Math.min(asked, opts.pageCap ?? asked);
          return {
            items: matching.slice(skip, skip + limit),
            total: matching.length,
            skip,
            limit,
            stale_days: 30,
            evaluations_seen: true,
          };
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

const shownKeys = () =>
  within(screen.getByTestId('flags-table'))
    .getAllByTestId('flag-row')
    .map((row) => row.getAttribute('data-flag-key'));

beforeEach(() => {
  mockedApiFetch.mockReset();
});

describe('the Feature Flags list reads every page', () => {
  it('shows all 150 flags of two pages, and no line says fewer are shown', async () => {
    const all = flags(150);
    serve(all);
    render(<FeatureFlagsPage />);
    const table = await screen.findByTestId('flags-table');
    expect(within(table).getAllByTestId('flag-row')).toHaveLength(150);
    expect(shownKeys()).toEqual(all.map((f) => f.key));
    expect(within(table).getByText('Flag 149')).toBeInTheDocument();
    expect(screen.queryByTestId('flag-limit-notice')).toBeNull();
    expect(listReads()).toEqual(['?skip=0&limit=100', '?skip=100&limit=100']);
  });

  it.each([
    [99, ['?skip=0&limit=100']],
    [100, ['?skip=0&limit=100', '?skip=100&limit=100']],
    [200, ['?skip=0&limit=100', '?skip=100&limit=100', '?skip=200&limit=100']],
    [208, ['?skip=0&limit=100', '?skip=100&limit=100', '?skip=200&limit=100']],
  ])('with %i flags reads the pages %j and shows every flag', async (count, reads) => {
    const all = flags(count);
    serve(all);
    render(<FeatureFlagsPage />);
    await screen.findByTestId('flags-table');
    expect(shownKeys()).toEqual(all.map((f) => f.key));
    expect(screen.queryByTestId('flag-limit-notice')).toBeNull();
    expect(listReads()).toEqual(reads);
  });

  it('says "Showing N of M" truthfully when the API answers fewer flags than it counts', async () => {
    serve(flags(150), { pageCap: 60 });
    render(<FeatureFlagsPage />);
    const table = await screen.findByTestId('flags-table');
    expect(within(table).getAllByTestId('flag-row')).toHaveLength(60);
    expect(screen.getByTestId('flag-limit-notice')).toHaveTextContent('Showing 60 of 150 flags.');
  });
});

describe('the status and stale filters narrow the whole list, not its first page', () => {
  it.each<[string, Status, Status, string]>([
    ['On', 'active', 'inactive', 'ACTIVE'],
    ['Off', 'inactive', 'active', 'INACTIVE'],
    ['Archived', 'archived', 'inactive', 'ARCHIVED'],
  ])('%s lists all 130 matching flags of two pages', async (_label, status, other, sent) => {
    const matching = flags(130, 0, status);
    serve([...matching, ...flags(20, 500, other)]);
    render(<FeatureFlagsPage />);
    await screen.findByTestId('flags-table');
    expect(shownKeys()).toHaveLength(150);

    mockedApiFetch.mockClear();
    fireEvent.click(screen.getByTestId(`flag-filter-${status}`));
    await waitFor(() => expect(shownKeys()).toHaveLength(130));
    expect(shownKeys()).toEqual(matching.map((f) => f.key));
    expect(screen.queryByTestId('flag-limit-notice')).toBeNull();
    expect(listReads()).toEqual([`?status=${sent}&skip=0&limit=100`, `?status=${sent}&skip=100&limit=100`]);
  });

  it('Stale lists all 130 stale flags of two pages, and Any lists every flag again', async () => {
    const stale = flags(130, 0, 'active', { stale: true, stale_reasons: ['not_evaluated'] });
    serve([...stale, ...flags(20, 500, 'active', { stale: false, stale_reasons: [] })]);
    render(<FeatureFlagsPage />);
    await screen.findByTestId('flags-table');

    mockedApiFetch.mockClear();
    fireEvent.click(screen.getByTestId('flag-stale-filter-stale'));
    await waitFor(() => expect(shownKeys()).toHaveLength(130));
    expect(shownKeys()).toEqual(stale.map((f) => f.key));
    expect(screen.getAllByTestId('flag-stale-pill')).toHaveLength(130);
    expect(listReads()).toEqual(['?skip=0&limit=100&stale=true', '?skip=100&limit=100&stale=true']);

    fireEvent.click(screen.getByTestId('flag-stale-filter-any'));
    await waitFor(() => expect(shownKeys()).toHaveLength(150));
  });
});

describe('a page that fails', () => {
  it('shows the error and no flags, never the first page as if it were the list; Retry reads every page again', async () => {
    let failing = true;
    serve(flags(150), { refuse: (q) => failing && q.skip === 100 });
    render(<FeatureFlagsPage />);

    expect(await screen.findByTestId('flags-error')).toBeInTheDocument();
    expect(screen.queryByTestId('flags-table')).toBeNull();
    expect(screen.queryAllByTestId('flag-row')).toHaveLength(0);
    expect(screen.queryByTestId('flag-limit-notice')).toBeNull();
    expect(screen.queryByTestId('flags-empty')).toBeNull();
    expect(listReads()).toEqual(['?skip=0&limit=100', '?skip=100&limit=100']);

    failing = false;
    fireEvent.click(screen.getByTestId('flags-retry'));
    await screen.findByTestId('flags-table');
    expect(shownKeys()).toHaveLength(150);
    expect(screen.queryByTestId('flags-error')).toBeNull();
  });

  it("under a filter shows the error, not the earlier list or the filter's first page", async () => {
    serve([...flags(130, 0, 'active'), ...flags(20, 500, 'inactive')], {
      refuse: (q) => q.status === 'ACTIVE' && q.skip === 100,
    });
    render(<FeatureFlagsPage />);
    await screen.findByTestId('flags-table');
    expect(shownKeys()).toHaveLength(150);

    fireEvent.click(screen.getByTestId('flag-filter-active'));
    expect(await screen.findByTestId('flags-error')).toBeInTheDocument();
    expect(screen.queryByTestId('flags-table')).toBeNull();
    expect(screen.queryAllByTestId('flag-row')).toHaveLength(0);
    expect(screen.queryByTestId('flag-limit-notice')).toBeNull();
  });
});
