/**
 * The metric library's list page (#2213, beta): `/experiments/metric-library`.
 *
 * `GET /api/v1/metric-library` answers every role that reads experiments;
 * `POST` needs EXPERIMENT CREATE (ADMIN, DEVELOPER, superusers, and a custom
 * role or grant of it). Every user here is RESOLVED and, but for the
 * superuser cell, not a superuser: a null user would read as "may", and a
 * superuser passes every check. The capability table's witness,
 * `metric-library-page`, marks only the loaded list (empty or not).
 */
import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import axe from 'axe-core';
import MetricLibraryPage from '@/pages/experiments/metric-library/index';
import { ApiError, apiFetch } from '@/services/api';
import { FUNNEL_NOT_SAVED_CREATE } from '@/utils/funnel';
import { LIBRARY_COPY } from '@/utils/metricLibrary';
import { DEMO_READ_ONLY_CODE } from '@/utils/demoMode';
import { Route, apiError, makeRouter, routedApi } from './helpers/apiMock';

jest.mock('@/services/api', () => ({
  ...jest.requireActual('@/services/api'),
  apiFetch: jest.fn(),
}));

const mockRouter = makeRouter({ pathname: '/experiments/metric-library', asPath: '/experiments/metric-library' });
jest.mock('next/router', () => ({ useRouter: () => mockRouter }));

jest.mock('next/head', () => {
  const Head = ({ children }: { children: React.ReactNode }) => <>{children}</>;
  Head.displayName = 'MockHead';
  return Head;
});

const mockAuth = jest.fn();
jest.mock('@/contexts/AuthContext', () => ({
  useOptionalAuth: () => mockAuth(),
  useAuth: () => mockAuth(),
}));

let mockEffective: Record<string, string[]> | undefined;
jest.mock('@/contexts/EffectivePermissionsContext', () => ({
  ...jest.requireActual('@/contexts/EffectivePermissionsContext'),
  useEffectivePermissions: () => ({ effective: mockEffective, loading: false }),
}));

let mockDemo = false;
jest.mock('@/contexts/AuthConfigContext', () => ({
  ...jest.requireActual('@/contexts/AuthConfigContext'),
  useDemoMode: () => mockDemo,
}));

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;

const LIST = '/api/v1/metric-library';
const WITNESS = 'metric-library-page';

const METRICS = [
  {
    id: 'lib-1',
    name: 'Revenue per user',
    description: 'What each user spends',
    event_name: 'purchase',
    metric_type: 'revenue',
    lower_is_better: false,
    conversion_window_hours: 168,
    archived: false,
    archived_at: null,
    experiment_count: 3,
    created_at: '2026-10-01T10:00:00',
    updated_at: '2026-10-01T10:00:00',
  },
  {
    id: 'lib-2',
    name: 'Errors',
    description: null,
    event_name: 'error',
    metric_type: 'count',
    lower_is_better: true,
    conversion_window_hours: null,
    archived: false,
    archived_at: null,
    experiment_count: 1,
    created_at: '2026-10-01T10:00:00',
    updated_at: '2026-10-01T10:00:00',
  },
  {
    id: 'lib-3',
    name: 'Old signups',
    description: null,
    event_name: 'signup',
    metric_type: 'conversion',
    lower_is_better: false,
    conversion_window_hours: 36,
    archived: true,
    archived_at: '2026-10-05T10:00:00',
    experiment_count: 0,
    created_at: '2026-09-01T10:00:00',
    updated_at: '2026-10-05T10:00:00',
  },
];

type Reply = () => unknown;

function serve({
  list = () => ({ items: METRICS, total: METRICS.length }),
  create,
}: { list?: Reply; create?: (body: Record<string, unknown>) => unknown } = {}) {
  const routes: Route[] = [{ path: LIST, handler: list }];
  if (create) routes.push({ method: 'POST', path: LIST, handler: (_p, o) => create(o.json as Record<string, unknown>) });
  mockedApiFetch.mockImplementation(routedApi(routes) as unknown as typeof apiFetch);
}

function signIn(role: string, superuser = false) {
  mockAuth.mockReturnValue({
    user: { id: 'u-1', email: `${role.toLowerCase()}@demo.com`, username: role.toLowerCase(), role, is_superuser: superuser },
    status: 'authenticated',
  });
}

const posts = () => mockedApiFetch.mock.calls.filter(([, o]) => (o as { method?: string })?.method === 'POST');

beforeEach(() => {
  mockedApiFetch.mockReset();
  mockRouter.push.mockClear();
  mockDemo = false;
  mockEffective = undefined;
  signIn('DEVELOPER');
});

async function openForm() {
  fireEvent.click(await screen.findByTestId('new-library-metric-btn'));
  return screen.getByTestId('library-metric-form');
}

describe('the list', () => {
  it('reads once, with archived ones included, and shows the active ones with the words the API stores', async () => {
    serve();
    render(<MetricLibraryPage />);
    // The capability table's witness, written out: test_dashboard_and_api.py reads it here.
    const page = await screen.findByTestId('metric-library-page');
    expect(mockedApiFetch.mock.calls).toEqual([[LIST, { query: { include_archived: true, limit: 500 } }]]);
    const rows = Array.from(page.querySelectorAll('tbody tr')).map((tr) =>
      Array.from(tr.querySelectorAll('td')).map((td) => td.textContent),
    );
    expect(rows).toEqual([
      ['Revenue per user', 'purchase', 'Revenue', 'No', '7 days', 'Used by 3 experiments'],
      ['Errors', 'error', 'Count', 'Yes', 'None', 'Used by 1 experiment'],
    ]);
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Metric library');
    expect(screen.getByTestId('metric-library-intro')).toHaveTextContent(LIBRARY_COPY.intro);
  });

  it('links each name and its use count to the library metric, the count as words', async () => {
    serve();
    render(<MetricLibraryPage />);
    await screen.findByTestId(WITNESS);
    const names = screen.getAllByTestId('library-metric-link');
    expect(names[0]).toHaveAttribute('href', '/experiments/metric-library/lib-1');
    const usedBy = screen.getAllByTestId('library-metric-used-by');
    expect(usedBy[0]).toHaveAccessibleName('Used by 3 experiments');
  });

  it('shows the archived ones under Archived, with aria-pressed on the filter', async () => {
    serve();
    render(<MetricLibraryPage />);
    await screen.findByTestId(WITNESS);
    expect(screen.getByTestId('metric-library-filter-active')).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(screen.getByTestId('metric-library-filter-archived'));
    expect(screen.getByTestId('metric-library-filter-archived')).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getAllByTestId('library-metric-link').map((a) => a.textContent)).toEqual(['Old signups']);
    // No second request: the one read held both.
    expect(mockedApiFetch).toHaveBeenCalledTimes(1);
  });

  it('says so when there is nothing, still as the loaded list', async () => {
    serve({ list: () => ({ items: [], total: 0 }) });
    render(<MetricLibraryPage />);
    expect(await screen.findByTestId(WITNESS)).toBeInTheDocument();
    expect(screen.getByTestId('metric-library-empty')).toHaveTextContent(LIBRARY_COPY.empty);
    fireEvent.click(screen.getByTestId('metric-library-filter-archived'));
    expect(screen.getByTestId('metric-library-empty')).toHaveTextContent(LIBRARY_COPY.emptyArchived);
  });

  it('says how many it shows when the library holds more than one page', async () => {
    serve({ list: () => ({ items: METRICS, total: 640 }) });
    render(<MetricLibraryPage />);
    await screen.findByTestId(WITNESS);
    expect(screen.getByTestId('metric-library-truncated')).toHaveTextContent('Showing 3 of 640 library metrics.');
  });

  it('puts the table in a labelled, focusable region with column headers', async () => {
    serve();
    render(<MetricLibraryPage />);
    await screen.findByTestId(WITNESS);
    const region = screen.getByRole('region', { name: 'Metric library' });
    expect(region).toHaveAttribute('tabindex', '0');
    expect(within(region).getAllByRole('columnheader').map((h) => h.getAttribute('scope'))).toEqual(
      Array(6).fill('col'),
    );
  });
});

describe('who sees what', () => {
  it.each([
    ['ADMIN', 'ADMIN', false],
    ['DEVELOPER', 'DEVELOPER', false],
    ['a superuser VIEWER', 'VIEWER', true],
  ])('%s is offered New library metric', async (_n, role, superuser) => {
    signIn(role, superuser);
    serve();
    render(<MetricLibraryPage />);
    expect(await screen.findByTestId('new-library-metric-btn')).toBeInTheDocument();
    expect(screen.queryByTestId('metric-library-read-only')).toBeNull();
  });

  it.each(['ANALYST', 'VIEWER'])('%s reads the list, sees no New button and the read-only note', async (role) => {
    signIn(role);
    serve();
    render(<MetricLibraryPage />);
    await screen.findByTestId(WITNESS);
    expect(screen.queryByTestId('new-library-metric-btn')).toBeNull();
    expect(screen.getByTestId('metric-library-read-only')).toHaveTextContent(LIBRARY_COPY.readOnlyList);
    expect(mockedApiFetch).toHaveBeenCalledTimes(1);
  });

  it('a role that may update experiments but not create them sees no New button, and a note that is true for it', async () => {
    signIn('VIEWER');
    mockEffective = { experiment: ['read', 'update'] };
    serve();
    render(<MetricLibraryPage />);
    await screen.findByTestId('metric-library-page');
    expect(screen.queryByTestId('new-library-metric-btn')).toBeNull();
    expect(screen.getByTestId('metric-library-read-only')).toHaveTextContent(LIBRARY_COPY.readOnlyList);
    expect(screen.getByTestId('metric-library-read-only')).not.toHaveTextContent('change experiments');
  });

  it('a role that may create experiments through a grant sees the New button and no note', async () => {
    signIn('VIEWER');
    mockEffective = { experiment: ['read', 'create'] };
    serve();
    render(<MetricLibraryPage />);
    expect(await screen.findByTestId('new-library-metric-btn')).toBeInTheDocument();
    expect(screen.queryByTestId('metric-library-read-only')).toBeNull();
  });

  it('sends nothing before the session is known', () => {
    mockAuth.mockReturnValue({ user: null, status: 'loading' });
    serve();
    render(<MetricLibraryPage />);
    expect(mockedApiFetch).not.toHaveBeenCalled();
    expect(screen.queryByTestId(WITNESS)).toBeNull();
  });

  it('shows the demo note instead of the New button in demo mode', async () => {
    mockDemo = true;
    serve();
    render(<MetricLibraryPage />);
    await screen.findByTestId(WITNESS);
    expect(screen.getByTestId('demo-note')).toHaveTextContent('Creating and changing experiments is turned off');
    expect(screen.queryByTestId('new-library-metric-btn')).toBeNull();
  });
});

describe('a list that cannot be read', () => {
  it('a 403 shows the refused notice, never the witness', async () => {
    serve({ list: () => { throw apiError(403, 'PLANTED-403 detail'); } });
    render(<MetricLibraryPage />);
    expect(await screen.findByTestId('metric-library-refused')).toHaveTextContent(LIBRARY_COPY.refused);
    expect(screen.queryByTestId(WITNESS)).toBeNull();
    expect(document.body.textContent).not.toContain('PLANTED');
  });

  it('a failure shows the fixed sentence in an alert, never the server text', async () => {
    serve({ list: () => { throw apiError(500, 'Traceback PLANTED-500'); } });
    render(<MetricLibraryPage />);
    expect(await screen.findByTestId('metric-library-error')).toHaveTextContent(LIBRARY_COPY.loadFailed);
    expect(screen.getByRole('alert')).toBeInTheDocument();
    expect(screen.queryByTestId(WITNESS)).toBeNull();
    expect(document.body.textContent).not.toContain('PLANTED');
  });
});

describe('New library metric', () => {
  const fill = (name: string, event: string) => {
    fireEvent.change(screen.getByTestId('library-metric-name'), { target: { value: name } });
    fireEvent.change(screen.getByTestId('library-metric-event'), { target: { value: event } });
  };

  it('creates with exactly the fields typed, trimmed, then opens the new library metric', async () => {
    serve({ create: () => ({ ...METRICS[0], id: 'lib-new' }) });
    render(<MetricLibraryPage />);
    await openForm();
    expect(screen.getByTestId('library-metric-name')).toHaveFocus();
    fill('  Orders per user ', ' order_completed ');
    fireEvent.change(screen.getByTestId('library-metric-type'), { target: { value: 'count' } });
    fireEvent.click(screen.getByTestId('library-metric-lower-is-better'));
    fireEvent.change(screen.getByTestId('library-metric-window'), { target: { value: '48' } });
    fireEvent.change(screen.getByTestId('library-metric-description'), { target: { value: 'How often' } });
    fireEvent.click(screen.getByTestId('library-metric-submit'));
    await waitFor(() => expect(mockRouter.push).toHaveBeenCalledWith('/experiments/metric-library/lib-new'));
    expect(posts()).toEqual([
      [
        LIST,
        {
          method: 'POST',
          json: {
            name: 'Orders per user',
            event_name: 'order_completed',
            metric_type: 'count',
            lower_is_better: true,
            description: 'How often',
            conversion_window_hours: 48,
          },
        },
      ],
    ]);
  });

  // #2599: a funnel, and the echo check on its steps.
  it.each([
    [true, { steps: ['cart_view', 'purchase'] }],
    [false, null],
  ])('a funnel opens its page only when the answer carries its steps (%s)', async (kept, definition) => {
    serve({ create: () => ({ ...METRICS[0], id: 'lib-new', metric_type: 'funnel', definition }) });
    render(<MetricLibraryPage />);
    await openForm();
    fill('Purchase funnel', 'cart_view');
    fireEvent.change(screen.getByTestId('library-metric-type'), { target: { value: 'funnel' } });
    fireEvent.change(screen.getByLabelText('Step 2 event'), { target: { value: 'purchase' } });
    fireEvent.click(screen.getByTestId('library-metric-submit'));
    if (kept) await waitFor(() => expect(mockRouter.push).toHaveBeenCalledWith('/experiments/metric-library/lib-new'));
    else expect(await screen.findByText(FUNNEL_NOT_SAVED_CREATE)).toBeInTheDocument();
    expect(posts()).toHaveLength(1);
    expect((posts()[0][1] as { json: Record<string, unknown> }).json).toMatchObject({
      event_name: 'cart_view',
      metric_type: 'funnel',
      definition: { steps: ['cart_view', 'purchase'] },
    });
    if (!kept) expect(mockRouter.push).not.toHaveBeenCalled();
  });

  it('sends no description and no window when they are blank', async () => {
    serve({ create: () => ({ ...METRICS[0], id: 'lib-new' }) });
    render(<MetricLibraryPage />);
    await openForm();
    fill('Plain', 'plain');
    fireEvent.click(screen.getByTestId('library-metric-submit'));
    await waitFor(() => expect(posts()).toHaveLength(1));
    expect(posts()[0][1]).toEqual({
      method: 'POST',
      json: { name: 'Plain', event_name: 'plain', metric_type: 'conversion', lower_is_better: false },
    });
  });

  it('refuses a name, an event name and a window in the browser, each at its field, focusing the first', async () => {
    serve({ create: () => METRICS[0] });
    render(<MetricLibraryPage />);
    await openForm();
    fill('a<b', '');
    fireEvent.change(screen.getByTestId('library-metric-window'), { target: { value: '0' } });
    fireEvent.click(screen.getByTestId('library-metric-submit'));
    expect(posts()).toEqual([]);
    const name = screen.getByTestId('library-metric-name');
    expect(name).toHaveAttribute('aria-invalid', 'true');
    expect(name).toHaveFocus();
    expect(name.getAttribute('aria-describedby')).toBe(screen.getByTestId('library-metric-name-error').id);
    expect(screen.getByTestId('library-metric-event')).toHaveAttribute('aria-invalid', 'true');
    expect(screen.getByTestId('library-metric-window')).toHaveAttribute('aria-invalid', 'true');
    expect(screen.getByTestId('library-metric-name-error')).toHaveTextContent(LIBRARY_COPY.nameRefused);
  });

  it('shows the API 422 at the field it names, with aria-invalid and focus on the first', async () => {
    serve({
      create: () => {
        throw new ApiError({
          status: 422,
          detail: [
            { loc: ['body', 'event_name'], msg: 'String should have at most 100 characters', type: 'x' },
            { loc: ['body', 'conversion_window_hours'], msg: 'Input should be at least 1', type: 'x' },
          ],
        });
      },
    });
    render(<MetricLibraryPage />);
    await openForm();
    fill('Fine', 'x');
    fireEvent.click(screen.getByTestId('library-metric-submit'));
    const event = await screen.findByTestId('library-metric-event_name-error');
    expect(event).toHaveTextContent('String should have at most 100 characters');
    expect(screen.getByTestId('library-metric-event')).toHaveAttribute('aria-invalid', 'true');
    expect(screen.getByTestId('library-metric-event')).toHaveFocus();
    expect(screen.getByTestId('library-metric-window')).toHaveAttribute('aria-invalid', 'true');
    expect(screen.getByTestId('library-metric-name')).not.toHaveAttribute('aria-invalid');
  });

  it('shows the API 409 message in a focused alert, and no sentence built from either name', async () => {
    const message = 'A library metric that is not archived already has this name.';
    serve({
      create: () => {
        throw new ApiError({ status: 409, detail: { code: 'library_metric_name_taken', message } });
      },
    });
    render(<MetricLibraryPage />);
    await openForm();
    fill('Revenue per user', 'purchase');
    fireEvent.click(screen.getByTestId('library-metric-submit'));
    const alert = await screen.findByTestId('library-metric-form-error');
    expect(alert).toHaveAttribute('role', 'alert');
    expect(alert).toHaveTextContent(message);
    expect(alert).toHaveFocus();
    expect(alert.textContent).not.toContain('Revenue per user');
    expect(mockRouter.push).not.toHaveBeenCalled();
  });

  it('a failure other than the 409 shows the fixed sentence, never err.message', async () => {
    serve({
      create: () => {
        throw apiError(500, 'Traceback PLANTED-500');
      },
    });
    render(<MetricLibraryPage />);
    await openForm();
    fill('Fine', 'x');
    fireEvent.click(screen.getByTestId('library-metric-submit'));
    expect(await screen.findByTestId('library-metric-form-error')).toHaveTextContent(LIBRARY_COPY.saveFailed);
    expect(document.body.textContent).not.toContain('PLANTED');
  });

  it('a demo refusal shows the API sentence', async () => {
    serve({
      create: () => {
        throw new ApiError({
          status: 403,
          detail: { code: DEMO_READ_ONLY_CODE, message: 'This demo is read-only PLANTED-DEMO.' },
        });
      },
    });
    render(<MetricLibraryPage />);
    await openForm();
    fill('Fine', 'x');
    fireEvent.click(screen.getByTestId('library-metric-submit'));
    expect(await screen.findByTestId('library-metric-form-error')).toHaveTextContent('This demo is read-only PLANTED-DEMO.');
  });

  it('Cancel closes the form and returns focus to the button, sending nothing', async () => {
    serve({ create: () => METRICS[0] });
    render(<MetricLibraryPage />);
    await openForm();
    fireEvent.click(screen.getByTestId('library-metric-cancel'));
    expect(screen.queryByTestId('library-metric-form')).toBeNull();
    await waitFor(() => expect(screen.getByTestId('new-library-metric-btn')).toHaveFocus());
    expect(posts()).toEqual([]);
  });
});

describe('accessibility (axe, contrast off: jsdom has no layout)', () => {
  const violations = async (node: Element) => {
    const result = await axe.run(node, { rules: { 'color-contrast': { enabled: false } } });
    return result.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.html).join(' | ')}`);
  };

  it('the populated list, the archived list, the empty list', async () => {
    serve();
    const { container, unmount } = render(<MetricLibraryPage />);
    await screen.findByTestId(WITNESS);
    expect(await violations(container)).toEqual([]);
    fireEvent.click(screen.getByTestId('metric-library-filter-archived'));
    expect(await violations(container)).toEqual([]);
    unmount();
    serve({ list: () => ({ items: [], total: 0 }) });
    const empty = render(<MetricLibraryPage />);
    await screen.findByTestId(WITNESS);
    expect(await violations(empty.container)).toEqual([]);
  });

  it('the form with a refusal shown', async () => {
    serve();
    const { container } = render(<MetricLibraryPage />);
    await openForm();
    fireEvent.click(screen.getByTestId('library-metric-submit'));
    expect(screen.getByTestId('library-metric-name')).toHaveAttribute('aria-invalid', 'true');
    expect(await violations(container)).toEqual([]);
  });
});
