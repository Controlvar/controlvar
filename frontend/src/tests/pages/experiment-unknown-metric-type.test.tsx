/**
 * A metric type this dashboard does not know (a newer server's, `ratio` here)
 * is shown read-only and cannot be saved over, where a stored or library
 * metric becomes something a user can edit and save: a draft's "Edit variants
 * and metrics", and a library metric picked into a new experiment.
 *
 * What is pinned:
 *  - the row shows the type as the API sent it, then "(newer than this
 *    dashboard: change it through the API)", never "Conversion", and has no
 *    type select;
 *  - Save is refused with its reason as visible text beside the button, and
 *    no request is sent;
 *  - a draft with only known types still saves (the control).
 */
import React from 'react';
import { cleanup, render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import ExperimentDetailPage from '@/pages/experiments/[id]';
import NewExperimentPage from '@/pages/experiments/new';
import { apiFetch } from '@/services/api';
import { Experiment } from '@/types/experiments';
import { UNKNOWN_METRIC_SAVE_REFUSAL } from '@/types/experiments';
import { makeRouter, routedApi } from './helpers/apiMock';

jest.mock('@/services/api', () => ({
  ...jest.requireActual('@/services/api'),
  apiFetch: jest.fn(),
}));

let mockRouter = makeRouter({ pathname: '/experiments/[id]', query: { id: 'exp-1' } });
jest.mock('next/router', () => ({ useRouter: () => mockRouter }));

jest.mock('next/head', () => {
  const Head = ({ children }: { children: React.ReactNode }) => <>{children}</>;
  Head.displayName = 'MockHead';
  return Head;
});

const mockUseAuth = jest.fn();
jest.mock('@/contexts/AuthContext', () => ({
  useAuth: () => mockUseAuth(),
  useOptionalAuth: () => ({ user: { role: 'DEVELOPER', is_superuser: false } }),
}));

jest.mock('@/components/experiments/new/leaveGuard', () => ({
  ...jest.requireActual('@/components/experiments/new/leaveGuard'),
  navigateHard: jest.fn(),
}));

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;

const STAMPS = { experiment_id: 'exp-1', created_at: '2026-10-01T10:00:00', updated_at: '2026-10-01T10:00:00' };
const LINE = 'ratio (newer than this dashboard: change it through the API)';

function draft(secondType: string): Experiment {
  return {
    id: 'exp-1',
    name: 'Checkout button colour',
    key: 'checkout-button-colour',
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
    metrics: [
      {
        id: 'm-1',
        name: 'Purchases',
        description: null,
        event_name: 'purchase',
        metric_type: 'conversion',
        is_primary: true,
        lower_is_better: false,
        conversion_window_hours: null,
        guardrail: null,
        library_metric_id: null,
        ...STAMPS,
      },
      {
        id: 'm-2',
        name: 'Revenue per order',
        description: null,
        event_name: 'order',
        metric_type: secondType,
        is_primary: false,
        lower_is_better: false,
        conversion_window_hours: null,
        guardrail: null,
        library_metric_id: null,
        ...STAMPS,
      },
    ],
  } as unknown as Experiment;
}

const calls = (method: string) =>
  mockedApiFetch.mock.calls.filter(([, o]) => (o?.method ?? 'GET').toUpperCase() === method);

async function openDesign(current: Experiment) {
  mockRouter = makeRouter({ pathname: '/experiments/[id]', query: { id: 'exp-1' } });
  mockUseAuth.mockReturnValue({
    user: { id: 'user-1', email: 'a@demo.com', username: 'a', role: 'ADMIN', is_superuser: false },
    status: 'authenticated',
  });
  mockedApiFetch.mockImplementation(
    routedApi([
      { path: '/api/v1/experiments/exp-1', handler: () => current },
      {
        method: 'PUT',
        path: '/api/v1/experiments/exp-1',
        handler: (_p, o) => ({ ...current, ...(o.json as object) }),
      },
      { path: '/api/v1/holdout', handler: () => null },
      { path: '/api/v1/metric-library/uses', handler: () => ({ items: [], total: 0 }) },
    ]) as unknown as typeof apiFetch,
  );
  render(<ExperimentDetailPage />);
  await screen.findByTestId('experiment-detail');
  fireEvent.click(screen.getByTestId('experiment-edit-variants'));
  return screen.getByTestId('design-form');
}

beforeEach(() => {
  mockedApiFetch.mockReset();
});

describe('a draft with a metric type this dashboard does not know', () => {
  it('shows the stored type read-only, never as Conversion, with no type select', async () => {
    const form = await openDesign(draft('ratio'));
    const row = within(form).getByTestId('metric-row-1');
    expect(within(row).getByTestId('metric-type-1')).toHaveTextContent(LINE);
    expect(row).not.toHaveTextContent('Conversion');
    expect(within(row).queryByRole('combobox')).toBeNull();
    expect(within(row).queryByRole('textbox')).toBeNull();
    // The known row beside it is still a form row.
    expect(within(form).getByRole('combobox', { name: 'Metric 1 type' })).toHaveValue('conversion');
  });

  it('refuses Save with visible words beside the button, and sends nothing', async () => {
    const form = await openDesign(draft('ratio'));
    const why = within(form).getByTestId('design-unknown-metric');
    expect(why).toHaveTextContent(UNKNOWN_METRIC_SAVE_REFUSAL);
    const button = within(form).getByTestId('design-save');
    expect(button).toHaveAttribute('aria-describedby', why.id);
    fireEvent.click(button);
    expect(await within(form).findByTestId('design-error')).toHaveTextContent(UNKNOWN_METRIC_SAVE_REFUSAL);
    expect(calls('PUT')).toHaveLength(0);
  });

  it('control: a draft with only known types still saves', async () => {
    const form = await openDesign(draft('count'));
    expect(within(form).queryByTestId('design-unknown-metric')).toBeNull();
    fireEvent.change(within(form).getByTestId('metric-name-1'), { target: { value: 'Orders per user' } });
    fireEvent.click(within(form).getByTestId('design-save'));
    await waitFor(() => expect(calls('PUT')).toHaveLength(1));
    const body = calls('PUT')[0][1]?.json as { metrics: { name: string; metric_type: string }[] };
    expect(body.metrics.map((m) => [m.name, m.metric_type])).toEqual([
      ['Purchases', 'conversion'],
      ['Orders per user', 'count'],
    ]);
  });
});

describe('a library metric of a type this dashboard does not know, picked into a new experiment', () => {
  const RATIO = {
    id: 'lib-ratio',
    name: 'Revenue per order',
    description: null,
    event_name: 'order',
    metric_type: 'ratio',
    lower_is_better: false,
    conversion_window_hours: null,
    archived: false,
    archived_at: null,
    experiment_count: 0,
    created_at: '2026-10-01T10:00:00',
    updated_at: '2026-10-01T10:00:00',
  };
  const COUNT = { ...RATIO, id: 'lib-count', name: 'Orders per user', metric_type: 'count' };

  function openNew(items: unknown[]) {
    mockRouter = makeRouter({ pathname: '/experiments/new', asPath: '/experiments/new?advanced=', query: { advanced: '' }, isReady: true });
    mockedApiFetch.mockImplementation(
      routedApi([
        { method: 'POST', path: '/api/v1/experiments', handler: () => ({ id: 'exp-9', status: 'draft' }) },
        { path: '/api/v1/metric-library', handler: () => ({ items, total: items.length }) },
      ]) as unknown as typeof apiFetch,
    );
    render(<NewExperimentPage />);
    fireEvent.change(screen.getByTestId('experiment-name'), { target: { value: 'Pick test' } });
  }

  async function pick(id: string) {
    fireEvent.click(screen.getByTestId('metric-library-picker-open'));
    const select = await screen.findByTestId('metric-library-picker-select');
    fireEvent.change(select, { target: { value: id } });
    fireEvent.click(screen.getByTestId('metric-library-picker-add'));
  }

  it('shows the row read-only, never as Conversion, and Create is refused with no request', async () => {
    openNew([RATIO]);
    await pick('lib-ratio');
    const row = screen.getByTestId('metric-row-1');
    expect(within(row).getByTestId('metric-type-1')).toHaveTextContent(LINE);
    expect(row).not.toHaveTextContent('Conversion');
    expect(within(row).queryByRole('combobox')).toBeNull();
    fireEvent.click(screen.getByTestId('submit-experiment'));
    expect(await screen.findByRole('alert')).toHaveTextContent(UNKNOWN_METRIC_SAVE_REFUSAL);
    expect(calls('POST')).toHaveLength(0);
  });

  it('guided setup refuses Next on the details step', async () => {
    openNew([RATIO]);
    // Switch to guided setup, then back to its details step.
    cleanup();
    mockRouter = makeRouter({ pathname: '/experiments/new', asPath: '/experiments/new', query: {}, isReady: true });
    render(<NewExperimentPage />);
    fireEvent.click(screen.getByTestId('wizard-next'));
    fireEvent.change(screen.getByTestId('experiment-name'), { target: { value: 'Pick test' } });
    await pick('lib-ratio');
    expect(within(screen.getByTestId('metric-row-1')).getByTestId('metric-type-1')).toHaveTextContent(LINE);
    fireEvent.click(screen.getByTestId('wizard-next'));
    expect(await screen.findByRole('alert')).toHaveTextContent(UNKNOWN_METRIC_SAVE_REFUSAL);
    expect(screen.getByTestId('experiment-name')).toBeInTheDocument();
    expect(calls('POST')).toHaveLength(0);
  });

  it('control: a known library type is picked and created as before', async () => {
    openNew([COUNT]);
    await pick('lib-count');
    expect(within(screen.getByTestId('metric-row-1')).getByRole('combobox')).toHaveValue('count');
    fireEvent.click(screen.getByTestId('submit-experiment'));
    await waitFor(() => expect(calls('POST')).toHaveLength(1));
  });
});
