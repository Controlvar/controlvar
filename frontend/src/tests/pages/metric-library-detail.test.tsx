/**
 * One library metric's page (#2213, beta): `/experiments/metric-library/[id]`.
 *
 * Its fields, "Last changed at" for everyone and "by <who>" only for a user
 * whose audit reads cover everyone's entries, Used by with a "Differs" marker
 * from the server's `differing_fields`, and Edit, Archive and Restore for a
 * user who may change experiments. Users are RESOLVED and not superusers but
 * for the superuser cell: a null user would read as "may".
 */
import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import axe from 'axe-core';
import MetricLibraryMetricPage from '@/pages/experiments/metric-library/[id]';
import { ApiError, apiFetch } from '@/services/api';
import { parseApiTimestamp } from '@/utils/apiTimestamp';
import { DEMO_READ_ONLY_CODE } from '@/utils/demoMode';
import { FUNNEL_NOT_SAVED } from '@/utils/funnel';
import { LIBRARY_COPY, archiveConfirm, restoreConfirm, saveConfirm } from '@/utils/metricLibrary';
import { Route, apiError, makeRouter, routedApi } from './helpers/apiMock';

jest.mock('@/services/api', () => ({
  ...jest.requireActual('@/services/api'),
  apiFetch: jest.fn(),
}));

const mockRouter = makeRouter({ pathname: '/experiments/metric-library/[id]', query: { id: 'lib-1' } });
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

const ONE = '/api/v1/metric-library/lib-1';
const USES = '/api/v1/metric-library/uses';
const AUDIT = '/api/v1/audit-logs/';
/** The audit entry's own time, a day after the row's `updated_at` (the row can move without an entry). */
const AUDIT_AT = '2026-10-03T10:00:00';
const NAME_TAKEN = 'A library metric that is not archived already has this name.';

const METRIC = {
  id: 'lib-1',
  name: 'Revenue per user',
  description: 'What each user spends',
  event_name: 'purchase',
  metric_type: 'revenue',
  lower_is_better: false,
  conversion_window_hours: 168,
  archived: false,
  archived_at: null,
  experiment_count: 2,
  created_at: '2026-10-01T10:00:00',
  updated_at: '2026-10-02T10:00:00',
};

const USE = {
  experiment_id: 'exp-1',
  experiment_name: 'Checkout colour',
  experiment_status: 'active',
  metric_id: 'm-1',
  metric_name: 'Revenue',
  library_metric_id: 'lib-1',
  differing_fields: [] as string[],
};

interface Serve {
  metric?: Record<string, unknown>;
  uses?: Array<Record<string, unknown>>;
  patch?: (body: Record<string, unknown>) => unknown;
  usesFails?: boolean;
}

function serve({ metric = METRIC, uses = [USE], patch, usesFails = false }: Serve = {}) {
  const routes: Route[] = [
    { path: ONE, handler: () => metric },
    {
      path: USES,
      handler: () => {
        if (usesFails) throw apiError(500, 'PLANTED-uses');
        return { items: uses, total: uses.length };
      },
    },
    {
      path: AUDIT,
      handler: () => ({
        items: [
          { user_email: 'amy@example.com', user_id: 'u-9', entity_type: 'library_metric', timestamp: AUDIT_AT },
        ],
        total: 1,
        page: 1,
        limit: 1,
      }),
    },
  ];
  if (patch) routes.push({ method: 'PATCH', path: ONE, handler: (_p, o) => patch(o.json as Record<string, unknown>) });
  mockedApiFetch.mockImplementation(routedApi(routes) as unknown as typeof apiFetch);
}

function signIn(role: string, superuser = false) {
  mockAuth.mockReturnValue({
    user: { id: 'u-1', email: `${role.toLowerCase()}@demo.com`, username: role.toLowerCase(), role, is_superuser: superuser },
    status: 'authenticated',
  });
}

const patches = () => mockedApiFetch.mock.calls.filter(([, o]) => (o as { method?: string })?.method === 'PATCH');
const getPaths = () =>
  mockedApiFetch.mock.calls.filter(([, o]) => !(o as { method?: string })?.method).map(([p]) => String(p));

beforeEach(() => {
  mockedApiFetch.mockReset();
  mockRouter.push.mockClear();
  mockEffective = undefined;
  mockDemo = false;
  signIn('DEVELOPER');
});

async function loaded() {
  return screen.findByTestId('library-metric-page');
}

describe('the page', () => {
  it('reads the library metric and its uses, each once, and shows its fields', async () => {
    serve();
    render(<MetricLibraryMetricPage />);
    await loaded();
    await screen.findByTestId('library-metric-uses-list');
    expect(mockedApiFetch.mock.calls.filter(([p]) => p === ONE)).toHaveLength(1);
    expect(mockedApiFetch.mock.calls.filter(([p]) => p === USES)).toEqual([
      [USES, { query: { library_metric_id: 'lib-1', experiment_id: undefined } }],
    ]);
    expect(screen.getByTestId('library-metric-heading')).toHaveTextContent('Revenue per user');
    const fields = screen.getByTestId('library-metric-fields');
    expect(fields).toHaveTextContent('What each user spends');
    expect(fields).toHaveTextContent('purchase');
    expect(fields).toHaveTextContent('Revenue');
    expect(fields).toHaveTextContent('7 days');
  });

  it('lists each experiment with its status, and marks only a measuring field that differs', async () => {
    serve({
      uses: [
        USE,
        { ...USE, experiment_id: 'exp-2', experiment_name: 'Pricing', experiment_status: 'draft', metric_id: 'm-2', differing_fields: ['name', 'description'] },
        {
          ...USE,
          experiment_id: 'exp-3',
          experiment_name: 'Basket',
          experiment_status: 'completed',
          metric_id: 'm-3',
          differing_fields: ['name', 'event_name', 'conversion_window_hours'],
        },
      ],
    });
    render(<MetricLibraryMetricPage />);
    await screen.findByTestId('library-metric-uses-list');
    const items = screen.getAllByTestId('library-metric-use');
    expect(items[0]).toHaveTextContent('Checkout colour (Active)');
    expect(items[0]).not.toHaveTextContent('Differs');
    // A rename or a new description alone differs nothing.
    expect(items[1]).toHaveTextContent('Pricing (Draft)');
    expect(items[1]).not.toHaveTextContent('Differs');
    expect(items[2]).toHaveTextContent('Differs: event name, conversion window');
    expect(items[2]).not.toHaveTextContent('name, event');
    expect(screen.getAllByRole('link', { name: 'Checkout colour' })[0]).toHaveAttribute('href', '/experiments/exp-1');
  });

  it('says so when nothing uses it, and shows a failed read of the uses in an alert', async () => {
    serve({ uses: [] });
    const { unmount } = render(<MetricLibraryMetricPage />);
    expect(await screen.findByTestId('library-metric-uses-none')).toHaveTextContent(LIBRARY_COPY.noUses);
    unmount();
    mockedApiFetch.mockReset();
    serve({ usesFails: true });
    render(<MetricLibraryMetricPage />);
    expect(await screen.findByTestId('library-metric-uses-error')).toHaveTextContent(LIBRARY_COPY.usesFailed);
    expect(document.body.textContent).not.toContain('PLANTED');
  });

  it('a 404 says the library metric no longer exists', async () => {
    mockedApiFetch.mockImplementation(
      routedApi([
        {
          path: ONE,
          handler: () => {
            throw apiError(404, 'No library metric has this id.');
          },
        },
      ]) as unknown as typeof apiFetch,
    );
    render(<MetricLibraryMetricPage />);
    expect(await screen.findByTestId('library-metric-error')).toHaveTextContent(LIBRARY_COPY.notFound);
    expect(screen.queryByTestId('library-metric-page')).toBeNull();
  });
});

describe('"Last changed", and who changed it', () => {
  it.each([
    ['ADMIN', false],
    ['ANALYST', false],
    ['a superuser VIEWER', true],
  ])('%s sees the time and "by" from the newest audit entry', async (label, superuser) => {
    signIn(label.startsWith('a superuser') ? 'VIEWER' : label, superuser);
    serve();
    render(<MetricLibraryMetricPage />);
    await loaded();
    await waitFor(() => expect(screen.getByTestId('library-metric-changed')).toHaveTextContent('by amy@example.com'));
    expect(screen.getByTestId('library-metric-changed')).toHaveTextContent('Last changed at');
    const audit = mockedApiFetch.mock.calls.filter(([p]) => p === AUDIT);
    expect(audit).toHaveLength(1);
    expect(audit[0][1]).toEqual({
      query: { page: undefined, limit: 1, user_id: undefined, action_type: undefined, entity_type: 'library_metric', entity_id: 'lib-1', from_date: undefined, to_date: undefined },
    });
  });

  it('shows the audit entry\'s own time beside "by", never the row\'s, and the row\'s time without it', async () => {
    signIn('ADMIN');
    serve();
    const { unmount } = render(<MetricLibraryMetricPage />);
    await loaded();
    const entryTime = parseApiTimestamp(AUDIT_AT).toLocaleString();
    const rowTime = parseApiTimestamp(METRIC.updated_at).toLocaleString();
    await waitFor(() => expect(screen.getByTestId('library-metric-changed')).toHaveTextContent(`at ${entryTime} by amy@example.com`));
    expect(screen.getByTestId('library-metric-changed')).not.toHaveTextContent(rowTime);
    unmount();
    mockedApiFetch.mockReset();
    signIn('DEVELOPER');
    serve();
    render(<MetricLibraryMetricPage />);
    await loaded();
    expect(screen.getByTestId('library-metric-changed')).toHaveTextContent(`at ${rowTime}.`);
  });

  it.each(['DEVELOPER', 'VIEWER'])('%s sees the time only, and the page never asks the audit log', async (role) => {
    signIn(role);
    serve();
    render(<MetricLibraryMetricPage />);
    await loaded();
    expect(screen.getByTestId('library-metric-changed')).toHaveTextContent('Last changed at');
    expect(screen.getByTestId('library-metric-changed')).not.toHaveTextContent(' by ');
    expect(getPaths()).not.toContain(AUDIT);
  });

  it('a custom role with audit_log read sees "by"', async () => {
    signIn('VIEWER');
    mockEffective = { audit_log: ['read'] };
    serve();
    render(<MetricLibraryMetricPage />);
    await loaded();
    await waitFor(() => expect(screen.getByTestId('library-metric-changed')).toHaveTextContent('by amy@example.com'));
  });
});

describe('who may change it', () => {
  it.each([
    ['ADMIN', 'ADMIN', false, undefined],
    ['DEVELOPER', 'DEVELOPER', false, undefined],
    ['a superuser VIEWER', 'VIEWER', true, undefined],
    ['a custom role with experiment update', 'VIEWER', false, { experiment: ['read', 'update'] }],
  ] as Array<[string, string, boolean, Record<string, string[]> | undefined]>)('%s sees Edit and Archive', async (_n, role, superuser, effective) => {
    signIn(role, superuser);
    mockEffective = effective;
    serve();
    render(<MetricLibraryMetricPage />);
    await loaded();
    expect(screen.getByTestId('library-metric-edit')).toBeInTheDocument();
    expect(screen.getByTestId('library-metric-archive')).toBeInTheDocument();
    expect(screen.queryByTestId('library-metric-read-only')).toBeNull();
  });

  it.each(['ANALYST', 'VIEWER'])('%s sees no control, and the read-only note', async (role) => {
    signIn(role);
    serve();
    render(<MetricLibraryMetricPage />);
    await loaded();
    expect(screen.queryByTestId('library-metric-edit')).toBeNull();
    expect(screen.queryByTestId('library-metric-archive')).toBeNull();
    expect(screen.queryByTestId('library-metric-restore')).toBeNull();
    expect(screen.getByTestId('library-metric-read-only')).toHaveTextContent(LIBRARY_COPY.readOnly);
  });

  it('a role that may create experiments but not update them sees no control, and the read-only note', async () => {
    signIn('VIEWER');
    mockEffective = { experiment: ['read', 'create'] };
    serve();
    render(<MetricLibraryMetricPage />);
    await loaded();
    expect(screen.queryByTestId('library-metric-edit')).toBeNull();
    expect(screen.queryByTestId('library-metric-archive')).toBeNull();
    expect(screen.getByTestId('library-metric-read-only')).toHaveTextContent(LIBRARY_COPY.readOnly);
  });

  it('shows the demo note in place of Edit, Archive and Restore in demo mode', async () => {
    mockDemo = true;
    serve({ metric: { ...METRIC, archived: true } });
    render(<MetricLibraryMetricPage />);
    await loaded();
    expect(screen.getByTestId('demo-note')).toBeInTheDocument();
    for (const id of ['library-metric-edit', 'library-metric-archive', 'library-metric-restore']) {
      expect(screen.queryByTestId(id)).toBeNull();
    }
  });
});

describe('Edit', () => {
  const edit = (changes: Record<string, string>) => {
    fireEvent.click(screen.getByTestId('library-metric-edit'));
    for (const [id, value] of Object.entries(changes)) fireEvent.change(screen.getByTestId(id), { target: { value } });
  };

  it('asks before sending when experiments use it, and sends only the changed fields once confirmed', async () => {
    serve({ patch: (body) => ({ ...METRIC, ...body }) });
    render(<MetricLibraryMetricPage />);
    await loaded();
    edit({ 'library-metric-event': 'order_completed' });
    fireEvent.click(screen.getByTestId('library-metric-submit'));
    const question = await screen.findByTestId('library-metric-save-confirm');
    expect(question).toHaveTextContent(saveConfirm('Revenue per user', 2));
    expect(question).toHaveTextContent('The 2 experiments that use it keep its own copy');
    // Nothing is sent by asking.
    expect(patches()).toEqual([]);
    fireEvent.click(screen.getByTestId('library-metric-save-yes'));
    await waitFor(() => expect(patches()).toHaveLength(1));
    expect(patches()[0]).toEqual([ONE, { method: 'PATCH', json: { event_name: 'order_completed' } }]);
    await waitFor(() => expect(screen.queryByTestId('library-metric-form')).toBeNull());
    await waitFor(() => expect(screen.getByTestId('library-metric-edit')).toHaveFocus());
  });

  // #2599, the echo check: a server that does not know a funnel's steps answers
  // 200 without them. The form stays, with what was typed, and says so.
  it.each([[{}], [{ definition: null }]])('a funnel whose steps the answer lacks (%j) is not shown as saved', async (lost) => {
    const funnel = {
      ...METRIC,
      experiment_count: 0,
      event_name: 'cart_view',
      metric_type: 'funnel',
      definition: { steps: ['cart_view', 'purchase'] },
    };
    serve({ metric: funnel, uses: [], patch: () => ({ ...METRIC, experiment_count: 0, ...lost }) });
    render(<MetricLibraryMetricPage />);
    await loaded();
    fireEvent.click(screen.getByTestId('library-metric-edit'));
    fireEvent.change(screen.getByLabelText('Step 2 event'), { target: { value: 'order_completed' } });
    fireEvent.click(screen.getByTestId('library-metric-submit'));
    expect(await screen.findByText(FUNNEL_NOT_SAVED)).toBeInTheDocument();
    expect(patches()[0][1]).toEqual({
      method: 'PATCH',
      json: { definition: { steps: ['cart_view', 'order_completed'] } },
    });
    expect(screen.getByLabelText('Step 2 event')).toHaveValue('order_completed');
  });

  it('an edit made after the question appears drops the question, and the confirmed save carries the latest fields', async () => {
    serve({ patch: (body) => ({ ...METRIC, ...body }) });
    render(<MetricLibraryMetricPage />);
    await loaded();
    edit({ 'library-metric-event': 'order_completed' });
    fireEvent.click(screen.getByTestId('library-metric-submit'));
    await screen.findByTestId('library-metric-save-confirm');
    fireEvent.change(screen.getByTestId('library-metric-name'), { target: { value: 'Spend' } });
    expect(screen.queryByTestId('library-metric-save-confirm')).toBeNull();
    expect(patches()).toEqual([]);
    fireEvent.click(screen.getByTestId('library-metric-submit'));
    fireEvent.click(await screen.findByTestId('library-metric-save-yes'));
    await waitFor(() => expect(patches()).toHaveLength(1));
    expect(patches()[0]).toEqual([ONE, { method: 'PATCH', json: { name: 'Spend', event_name: 'order_completed' } }]);
  });

  it('Keep editing sends nothing and keeps the form', async () => {
    serve({ patch: (body) => ({ ...METRIC, ...body }) });
    render(<MetricLibraryMetricPage />);
    await loaded();
    edit({ 'library-metric-event': 'order_completed' });
    fireEvent.click(screen.getByTestId('library-metric-submit'));
    fireEvent.click(await screen.findByTestId('library-metric-save-cancel'));
    expect(screen.queryByTestId('library-metric-save-confirm')).toBeNull();
    expect(screen.getByTestId('library-metric-form')).toBeInTheDocument();
    expect(patches()).toEqual([]);
  });

  it('sends at once, with no question, when nothing uses it', async () => {
    serve({ metric: { ...METRIC, experiment_count: 0 }, uses: [], patch: (body) => ({ ...METRIC, experiment_count: 0, ...body }) });
    render(<MetricLibraryMetricPage />);
    await loaded();
    edit({ 'library-metric-name': 'Revenue', 'library-metric-description': '', 'library-metric-window': '' });
    fireEvent.click(screen.getByTestId('library-metric-submit'));
    await waitFor(() => expect(patches()).toHaveLength(1));
    expect(screen.queryByTestId('library-metric-save-confirm')).toBeNull();
    expect(patches()[0][1]).toEqual({
      method: 'PATCH',
      json: { name: 'Revenue', description: null, conversion_window_hours: null },
    });
  });

  it('closes without a request when nothing changed', async () => {
    serve({ patch: (body) => ({ ...METRIC, ...body }) });
    render(<MetricLibraryMetricPage />);
    await loaded();
    edit({});
    fireEvent.click(screen.getByTestId('library-metric-submit'));
    await waitFor(() => expect(screen.queryByTestId('library-metric-form')).toBeNull());
    expect(patches()).toEqual([]);
  });

  it('shows the 409 message in a focused alert, back at the form', async () => {
    serve({
      metric: { ...METRIC, experiment_count: 0 },
      patch: () => {
        throw new ApiError({ status: 409, detail: { code: 'library_metric_name_taken', message: NAME_TAKEN } });
      },
    });
    render(<MetricLibraryMetricPage />);
    await loaded();
    edit({ 'library-metric-name': 'Errors' });
    fireEvent.click(screen.getByTestId('library-metric-submit'));
    const alert = await screen.findByTestId('library-metric-form-error');
    expect(alert).toHaveTextContent(NAME_TAKEN);
    expect(alert).toHaveFocus();
    expect(alert.textContent).not.toContain('Errors');
  });

  it('shows a 422 at its field when the save was confirmed', async () => {
    serve({
      patch: () => {
        throw new ApiError({
          status: 422,
          detail: [{ loc: ['body', 'name'], msg: 'String should have at least 1 character', type: 'x' }],
        });
      },
    });
    render(<MetricLibraryMetricPage />);
    await loaded();
    edit({ 'library-metric-event': 'x' });
    fireEvent.click(screen.getByTestId('library-metric-submit'));
    fireEvent.click(await screen.findByTestId('library-metric-save-yes'));
    expect(await screen.findByTestId('library-metric-name-error')).toHaveTextContent('String should have at least 1 character');
    expect(screen.getByTestId('library-metric-name')).toHaveAttribute('aria-invalid', 'true');
    expect(screen.queryByTestId('library-metric-save-confirm')).toBeNull();
  });
});

describe('Archive and Restore', () => {
  it('Archive asks first, then sends {archived: true}', async () => {
    serve({ patch: (body) => ({ ...METRIC, archived: true, archived_at: '2026-12-01T00:00:00', ...body }) });
    render(<MetricLibraryMetricPage />);
    await loaded();
    fireEvent.click(screen.getByTestId('library-metric-archive'));
    expect(screen.getByTestId('library-metric-confirm')).toHaveTextContent(archiveConfirm('Revenue per user', 2));
    expect(patches()).toEqual([]);
    fireEvent.click(screen.getByTestId('library-metric-confirm-yes'));
    await waitFor(() => expect(patches()).toHaveLength(1));
    expect(patches()[0]).toEqual([ONE, { method: 'PATCH', json: { archived: true } }]);
    expect(await screen.findByTestId('library-metric-archived')).toHaveTextContent('Archived');
    expect(screen.getByTestId('library-metric-restore')).toBeInTheDocument();
    expect(screen.queryByTestId('library-metric-edit')).toBeNull();
  });

  it('Cancel on the question sends nothing', async () => {
    serve({ patch: (body) => ({ ...METRIC, ...body }) });
    render(<MetricLibraryMetricPage />);
    await loaded();
    fireEvent.click(screen.getByTestId('library-metric-archive'));
    fireEvent.click(screen.getByTestId('library-metric-confirm-cancel'));
    expect(screen.queryByTestId('library-metric-confirm')).toBeNull();
    expect(patches()).toEqual([]);
  });

  it('Restore asks first, then sends {archived: false}', async () => {
    const archived = { ...METRIC, archived: true, archived_at: '2026-12-01T00:00:00' };
    serve({ metric: archived, patch: (body) => ({ ...archived, archived: false, archived_at: null, ...body }) });
    render(<MetricLibraryMetricPage />);
    await loaded();
    fireEvent.click(screen.getByTestId('library-metric-restore'));
    expect(screen.getByTestId('library-metric-confirm')).toHaveTextContent(restoreConfirm('Revenue per user'));
    fireEvent.click(screen.getByTestId('library-metric-confirm-yes'));
    await waitFor(() => expect(patches()).toHaveLength(1));
    expect(patches()[0]).toEqual([ONE, { method: 'PATCH', json: { archived: false } }]);
    await waitFor(() => expect(screen.getByTestId('library-metric-edit')).toBeInTheDocument());
    expect(screen.queryByTestId('library-metric-archived')).toBeNull();
  });

  it('a 409 on Restore shows the API message in a focused alert, not a generic sentence', async () => {
    serve({
      metric: { ...METRIC, archived: true },
      patch: () => {
        throw new ApiError({ status: 409, detail: { code: 'library_metric_name_taken', message: NAME_TAKEN } });
      },
    });
    render(<MetricLibraryMetricPage />);
    await loaded();
    fireEvent.click(screen.getByTestId('library-metric-restore'));
    fireEvent.click(screen.getByTestId('library-metric-confirm-yes'));
    const alert = await screen.findByTestId('library-metric-action-error');
    expect(alert).toHaveAttribute('role', 'alert');
    expect(alert).toHaveTextContent(NAME_TAKEN);
    expect(alert).not.toHaveTextContent(LIBRARY_COPY.saveFailed);
    expect(alert).toHaveFocus();
  });

  it('any other failure shows one fixed sentence, never the server text', async () => {
    serve({
      patch: () => {
        throw apiError(500, 'Traceback PLANTED-500');
      },
    });
    render(<MetricLibraryMetricPage />);
    await loaded();
    fireEvent.click(screen.getByTestId('library-metric-archive'));
    fireEvent.click(screen.getByTestId('library-metric-confirm-yes'));
    expect(await screen.findByTestId('library-metric-action-error')).toHaveTextContent(LIBRARY_COPY.saveFailed);
    expect(document.body.textContent).not.toContain('PLANTED');
  });

  it('a demo refusal shows the API sentence', async () => {
    serve({
      patch: () => {
        throw new ApiError({ status: 403, detail: { code: DEMO_READ_ONLY_CODE, message: 'Read-only PLANTED-DEMO.' } });
      },
    });
    render(<MetricLibraryMetricPage />);
    await loaded();
    fireEvent.click(screen.getByTestId('library-metric-archive'));
    fireEvent.click(screen.getByTestId('library-metric-confirm-yes'));
    expect(await screen.findByTestId('library-metric-action-error')).toHaveTextContent('Read-only PLANTED-DEMO.');
  });
});

describe('accessibility (axe, contrast off: jsdom has no layout)', () => {
  const violations = async (node: Element) => {
    const result = await axe.run(node, { rules: { 'color-contrast': { enabled: false } } });
    return result.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.html).join(' | ')}`);
  };

  it('the page with Used by, with the archive question open, and with the save question open', async () => {
    serve({ uses: [USE, { ...USE, metric_id: 'm-2', experiment_id: 'exp-2', differing_fields: ['event_name'] }] });
    const { container } = render(<MetricLibraryMetricPage />);
    await screen.findByTestId('library-metric-uses-list');
    expect(await violations(container)).toEqual([]);
    fireEvent.click(screen.getByTestId('library-metric-archive'));
    expect(await violations(container)).toEqual([]);
    fireEvent.click(screen.getByTestId('library-metric-confirm-cancel'));
    fireEvent.click(screen.getByTestId('library-metric-edit'));
    fireEvent.change(screen.getByTestId('library-metric-event'), { target: { value: 'x' } });
    fireEvent.click(screen.getByTestId('library-metric-submit'));
    await screen.findByTestId('library-metric-save-confirm');
    expect(await violations(container)).toEqual([]);
  });
});
