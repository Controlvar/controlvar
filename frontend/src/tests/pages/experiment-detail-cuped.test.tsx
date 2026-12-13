/**
 * The experiment page's "CUPED and winsorization" (#2281): the experiment's
 * `variance_reduction_config`, read by everyone, and set on a draft with
 * `PUT /api/v1/experiments/{id}`, which replaces the stored setting whole.
 *
 * Every case renders the page module itself with `apiFetch` mocked and a
 * RESOLVED user (a null user is offered everything). The refused people load
 * the page and send nothing to the route; each absence is paired with the
 * same id present for an allowed person in this file.
 */
import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import axe from 'axe-core';
import ExperimentDetailPage from '@/pages/experiments/[id]';
import { ApiError, apiFetch } from '@/services/api';
import { Experiment } from '@/types/experiments';
import { UNREACHABLE } from '@/components/experiments/ExperimentManageSection';
import { VR_ERROR_COPY } from '@/components/experiments/ExperimentVarianceReductionSection';
import {
  HISTORY_NOT_A_METRIC,
  HISTORY_OWN,
  LOOKBACK_HELP,
  LOOKBACK_PROBLEM,
  PERCENTILE_PROBLEM,
  STALE_HISTORY,
  STALE_HISTORY_ACTION,
  VR_FIXED,
  VR_HEADING,
  VR_SAVED,
} from '@/components/experiments/varianceReduction';
import { DEMO_READ_ONLY_CODE } from '@/utils/demoMode';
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

// The page's effective map (#891): role lists only unless a test says otherwise.
const mockEffective = jest.fn();
jest.mock('@/contexts/EffectivePermissionsContext', () => ({
  ...jest.requireActual('@/contexts/EffectivePermissionsContext'),
  useEffectivePermissions: () => mockEffective(),
}));

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;

const PATH = '/api/v1/experiments/exp-1';
const STAMPS = { experiment_id: 'exp-1', created_at: '2026-10-01T10:00:00', updated_at: '2026-10-01T10:00:00' };

const DRAFT: Experiment = {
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
  owner_name: 'Someone Else',
  start_date: null,
  end_date: null,
  created_at: '2026-10-01T10:00:00',
  updated_at: '2026-10-01T10:00:00',
  variants: [
    { id: 'v-1', name: 'Control', is_control: true, traffic_allocation: 50 },
    { id: 'v-2', name: 'Blue CTA', is_control: false, traffic_allocation: 50 },
  ],
  metrics: [
    { id: 'm-1', name: 'Purchase', event_name: 'purchase', metric_type: 'conversion', is_primary: true, ...STAMPS },
    { id: 'm-2', name: 'Revenue', event_name: 'purchase_value', metric_type: 'revenue', is_primary: false, ...STAMPS },
  ],
  variance_reduction_config: null,
};

const draft = (variance_reduction_config: Record<string, unknown> | null, overrides: Partial<Experiment> = {}): Experiment => ({
  ...DRAFT,
  variance_reduction_config,
  ...overrides,
});

/** A setting as the API stores it: all four keys. */
const config = (method: string, covariate: string | null = null, lookback = 7, percentile = 99) => ({
  method,
  covariate_metric_id: covariate,
  covariate_lookback_days: lookback,
  winsorization_percentile: percentile,
});

const as = (role: string, extra: Record<string, unknown> = {}) => ({
  id: 'user-1',
  email: `${role.toLowerCase()}@demo.com`,
  username: role.toLowerCase(),
  role,
  is_superuser: false,
  ...extra,
});

const signIn = (user: Record<string, unknown>) => mockUseAuth.mockReturnValue({ user, status: 'authenticated' });

/** Text the server might send, which must never reach the page. */
const PLANTED = 'Traceback (most recent call last): PLANTED-cuped-2281';

type Put = (body: Record<string, unknown>, current: Experiment) => unknown;

/**
 * The route's answer, simplified: the setting as sent, and on a design save the
 * metrics as sent with new ids and the stored covariate id left as it was. The
 * route moves the covariate to the new metric with its name, and refuses or
 * clears it when the save leaves that metric out or renames it (#2415); this
 * mock does neither, so the covariate it answers names none of the metrics, as
 * one that named none before the save still does.
 */
const replace: Put = (body, current) => ({
  ...current,
  owner_name: undefined,
  ...(body.variance_reduction_config !== undefined ? { variance_reduction_config: body.variance_reduction_config } : {}),
  ...(body.metrics
    ? {
        metrics: (body.metrics as object[]).map((m, i) => ({ ...(m as object), id: `m-new-${i}`, ...STAMPS })),
        variants: ((body.variants as object[]) ?? []).map((v, i) => ({ ...(v as object), id: `v-new-${i}`, ...STAMPS })),
      }
    : {}),
});

function install(current: Experiment, put: Put = replace) {
  mockedApiFetch.mockImplementation(
    routedApi([
      { path: PATH, handler: () => current },
      { path: '/api/v1/holdout', handler: () => null },
      { method: 'PUT', path: PATH, handler: (_p, o) => put(o.json as Record<string, unknown>, current) },
    ]) as unknown as typeof apiFetch,
  );
}

async function renderPage(current: Experiment = draft(null), put?: Put) {
  install(current, put);
  const view = render(<ExperimentDetailPage />);
  await screen.findByTestId('experiment-detail');
  return view;
}

const choose = (testId: string, value: string) => fireEvent.change(screen.getByTestId(testId), { target: { value } });
const save = () => fireEvent.click(screen.getByTestId('cuped-settings-save'));
const puts = () => mockedApiFetch.mock.calls.filter(([, o]) => (o?.method ?? 'GET').toUpperCase() === 'PUT');
const gets = () => mockedApiFetch.mock.calls.filter(([url, o]) => (o?.method ?? 'GET').toUpperCase() === 'GET' && url === PATH);
const writes = () => mockedApiFetch.mock.calls.filter(([, o]) => (o?.method ?? 'GET').toUpperCase() !== 'GET');

/** The one PUT's body: exactly `{variance_reduction_config}`, its four keys in the API's order. */
function sentSetting(n = 0): Record<string, unknown> {
  const [url, options] = puts()[n];
  expect(url).toBe(PATH);
  const body = options?.json as Record<string, unknown>;
  expect(Object.keys(body)).toEqual(['variance_reduction_config']);
  const setting = body.variance_reduction_config as Record<string, unknown>;
  expect(Object.keys(setting)).toEqual([
    'method',
    'covariate_metric_id',
    'covariate_lookback_days',
    'winsorization_percentile',
  ]);
  return setting;
}

async function saveAndWait() {
  save();
  await screen.findByTestId('cuped-settings-saved');
}

/** A design save on the same page (a renamed variant), which sends the metrics too and gets new ids back. */
async function designSave() {
  fireEvent.click(screen.getByTestId('experiment-edit-variants'));
  choose('variant-name-1', 'Green CTA');
  fireEvent.click(screen.getByTestId('design-save'));
  await screen.findByTestId('design-saved');
}

beforeEach(() => {
  mockedApiFetch.mockReset();
  mockEffective.mockReturnValue({ effective: undefined, loading: false });
  signIn(as('DEVELOPER'));
});

describe('who is offered the form', () => {
  const offered: [string, Record<string, unknown>][] = [
    ['superuser VIEWER', as('VIEWER', { is_superuser: true })],
    ['ADMIN', as('ADMIN')],
    ['DEVELOPER', as('DEVELOPER')],
  ];
  const refused: [string, Record<string, unknown>][] = [
    ['ANALYST', as('ANALYST')],
    ['VIEWER', as('VIEWER')],
  ];

  it.each(offered)('%s sees the form on a draft, and its percentile under Winsorization', async (_name, user) => {
    signIn(user);
    await renderPage();
    expect(screen.getByTestId('cuped-settings-form')).toBeInTheDocument();
    expect(screen.queryByTestId('cuped-settings-view')).toBeNull();
    choose('cuped-settings-method', 'winsorization');
    expect(screen.getByTestId('winsorization-settings-form')).toBeInTheDocument();
    expect(writes()).toEqual([]);
  });

  it.each(refused)('%s loads the page, reads the setting, sees no form and sends nothing to the route', async (_name, user) => {
    signIn(user);
    await renderPage(draft(config('winsorization', null, 7, 95)));
    expect(screen.getByRole('region', { name: VR_HEADING })).toBe(screen.getByTestId('experiment-variance-reduction'));
    expect(screen.getByTestId('cuped-settings-view-method')).toHaveTextContent('Winsorization');
    expect(screen.getByTestId('cuped-settings-view-percentile')).toHaveTextContent('the 95th percentile');
    expect(screen.queryByTestId('cuped-settings-form')).toBeNull();
    expect(screen.queryByTestId('winsorization-settings-form')).toBeNull();
    expect(screen.queryByTestId('cuped-settings-save')).toBeNull();
    expect(puts()).toEqual([]);
    expect(writes()).toEqual([]);
  });

  it('a VIEWER whose permissions are still on their way sees the setting and no form; a grant then offers it', async () => {
    signIn(as('VIEWER'));
    mockEffective.mockReturnValue({ effective: undefined, loading: true });
    const view = await renderPage();
    expect(screen.getByTestId('cuped-settings-view')).toBeInTheDocument();
    expect(screen.queryByTestId('cuped-settings-form')).toBeNull();
    mockEffective.mockReturnValue({ effective: { experiment: ['read', 'update'] }, loading: false });
    view.rerender(<ExperimentDetailPage />);
    expect(screen.getByTestId('cuped-settings-form')).toBeInTheDocument();
    expect(writes()).toEqual([]);
  });
});

describe('outside a draft', () => {
  const started = { start_date: '2026-10-20T10:00:00' };
  const cases: Array<[string, Partial<Experiment>]> = [
    ['active', { status: 'active', ...started }],
    ['paused', { status: 'paused', ...started }],
    ['completed', { status: 'completed', ...started, end_date: '2026-10-30T10:00:00' }],
    ['archived after it ran', { status: 'archived', ...started, end_date: '2026-10-30T10:00:00' }],
    ['archived from draft, never started', { status: 'archived', start_date: null }],
  ];

  it.each(cases)('%s: the setting is read, said to be fixed, and no one is offered the form', async (_name, overrides) => {
    for (const user of [as('ADMIN'), as('VIEWER', { is_superuser: true }), as('ANALYST')]) {
      signIn(user);
      const view = await renderPage(draft(config('cuped', 'm-2', 14), overrides));
      expect(screen.getByTestId('cuped-settings-view-method')).toHaveTextContent('CUPED (beta)');
      expect(screen.getByTestId('cuped-settings-view-history')).toHaveTextContent('Revenue');
      expect(screen.getByTestId('cuped-settings-view-lookback')).toHaveTextContent('14 days');
      expect(screen.getByTestId('cuped-settings-fixed')).toHaveTextContent(VR_FIXED);
      expect(screen.queryByTestId('cuped-settings-form')).toBeNull();
      expect(puts()).toEqual([]);
      view.unmount();
    }
  });

  it('a draft says nothing about being fixed', async () => {
    await renderPage();
    expect(screen.queryByTestId('cuped-settings-fixed')).toBeNull();
    expect(VR_FIXED).toBe('Fixed once the experiment leaves draft. Clone it to use other settings.');
  });
});

describe('the read view', () => {
  beforeEach(() => signIn(as('ANALYST')));

  it('nothing stored reads as None', async () => {
    await renderPage(draft(null));
    expect(screen.getByTestId('cuped-settings-view-method')).toHaveTextContent('None');
    expect(screen.queryByTestId('cuped-settings-view-history')).toBeNull();
    expect(screen.queryByTestId('cuped-settings-view-percentile')).toBeNull();
  });

  it("CUPED with each metric's own history and one day", async () => {
    await renderPage(draft(config('cuped', null, 1)));
    expect(screen.getByTestId('cuped-settings-view-history')).toHaveTextContent(HISTORY_OWN);
    expect(screen.getByTestId('cuped-settings-view-lookback')).toHaveTextContent('1 day');
  });

  it('a stored cuped_plus says it is computed as CUPED', async () => {
    await renderPage(draft(config('cuped_plus', 'm-1', 30)));
    expect(screen.getByTestId('cuped-settings-view-method')).toHaveTextContent('CUPED+ (computed as CUPED)');
    expect(screen.getByTestId('cuped-settings-view-history')).toHaveTextContent('Purchase');
  });

  it('a percentile with a fraction', async () => {
    await renderPage(draft(config('winsorization', null, 7, 97.5)));
    expect(screen.getByTestId('cuped-settings-view-percentile')).toHaveTextContent('the 97.5th percentile');
  });

  it('a stored setting the API would refuse reads as its defaults', async () => {
    await renderPage(draft({ method: 'cuped', covariate_lookback_days: 500 }));
    expect(screen.getByTestId('cuped-settings-view-method')).toHaveTextContent('None');
  });

  it('a history that names none of the metrics is said, with no instruction a reader cannot follow', async () => {
    await renderPage(draft(config('cuped', 'm-gone')));
    expect(screen.getByTestId('cuped-settings-view-history')).toHaveTextContent(HISTORY_NOT_A_METRIC);
    expect(screen.getByTestId('cuped-settings-stale').textContent).toBe(STALE_HISTORY);
  });
});

describe('the save body', () => {
  it('sends all four keys: the chosen method, history and lookback, and the percentile as stored', async () => {
    await renderPage(draft(config('none', null, 7, 97.5)));
    choose('cuped-settings-method', 'cuped');
    choose('cuped-settings-lookback', '14');
    choose('cuped-settings-history', 'm-2');
    await saveAndWait();
    expect(sentSetting()).toStrictEqual({
      method: 'cuped',
      covariate_metric_id: 'm-2',
      covariate_lookback_days: 14,
      winsorization_percentile: 97.5,
    });
  });

  it('nothing stored: the API defaults go with the change', async () => {
    await renderPage(draft(null));
    choose('cuped-settings-method', 'winsorization');
    choose('cuped-settings-percentile', '95');
    await saveAndWait();
    expect(sentSetting()).toStrictEqual(config('winsorization', null, 7, 95));
  });

  it('a stored cuped_plus changed to Winsorization at 99 keeps the history and the lookback', async () => {
    await renderPage(draft(config('cuped_plus', 'm-2', 30, 97.5)));
    choose('cuped-settings-method', 'winsorization');
    choose('cuped-settings-percentile', '99');
    await saveAndWait();
    expect(sentSetting()).toStrictEqual(config('winsorization', 'm-2', 30, 99));
  });

  it('a stored cuped_plus is offered as its own entry and kept by a save that changes only the lookback', async () => {
    await renderPage(draft(config('cuped_plus', 'm-2', 30, 97.5)));
    const select = screen.getByTestId('cuped-settings-method') as HTMLSelectElement;
    expect(select.value).toBe('cuped_plus');
    expect(Array.from(select.options).map((o) => o.textContent)).toEqual([
      'None',
      'CUPED (beta)',
      'CUPED+ (computed as CUPED)',
      'Winsorization',
    ]);
    choose('cuped-settings-lookback', '28');
    await saveAndWait();
    expect(sentSetting()).toStrictEqual(config('cuped_plus', 'm-2', 28, 97.5));
  });

  it('CUPED+ is not offered when it is not stored', async () => {
    await renderPage(draft(config('cuped')));
    const select = screen.getByTestId('cuped-settings-method') as HTMLSelectElement;
    expect(Array.from(select.options).map((o) => o.value)).toEqual(['none', 'cuped', 'winsorization']);
  });

  it("History \"Each metric's own events\" is sent as null, never an empty string", async () => {
    await renderPage(draft(config('cuped', 'm-2')));
    const history = screen.getByTestId('cuped-settings-history') as HTMLSelectElement;
    expect(history.value).toBe('m-2');
    expect(Array.from(history.options).map((o) => o.textContent)).toEqual([HISTORY_OWN, 'Purchase', 'Revenue']);
    choose('cuped-settings-history', '');
    await saveAndWait();
    expect(sentSetting().covariate_metric_id).toBeNull();
  });

  it("a stored history of \"\" reads as each metric's own events, and a save that leaves it sends null", async () => {
    await renderPage(draft(config('cuped', '', 7)));
    expect((screen.getByTestId('cuped-settings-history') as HTMLSelectElement).value).toBe('');
    expect(screen.queryByTestId('cuped-settings-stale')).toBeNull();
    choose('cuped-settings-lookback', '9');
    await saveAndWait();
    expect(sentSetting()).toStrictEqual(config('cuped', null, 9));
  });

  it('turning it off keeps every value, so choosing CUPED again later finds them', async () => {
    await renderPage(draft(config('cuped', 'm-1', 21, 95)));
    choose('cuped-settings-method', 'none');
    await saveAndWait();
    expect(sentSetting()).toStrictEqual(config('none', 'm-1', 21, 95));
  });

  it('Save is disabled until something changes, and again when it is changed back', async () => {
    await renderPage(draft(config('cuped', null, 7)));
    expect(screen.getByTestId('cuped-settings-save')).toBeDisabled();
    choose('cuped-settings-lookback', '8');
    expect(screen.getByTestId('cuped-settings-save')).toBeEnabled();
    choose('cuped-settings-lookback', '7');
    expect(screen.getByTestId('cuped-settings-save')).toBeDisabled();
  });

  it('says it saved, shows the answer, and Save is disabled again', async () => {
    await renderPage(draft(null), (body, current) => ({
      ...current,
      variance_reduction_config: { ...(body.variance_reduction_config as object), covariate_lookback_days: 15 },
    }));
    choose('cuped-settings-method', 'cuped');
    choose('cuped-settings-lookback', '14');
    await saveAndWait();
    expect(screen.getByTestId('cuped-settings-saved')).toHaveTextContent(VR_SAVED);
    expect(screen.getByTestId('cuped-settings-saved')).toHaveAttribute('role', 'status');
    expect(screen.getByTestId('cuped-settings-lookback')).toHaveValue(15);
    expect(screen.getByTestId('cuped-settings-save')).toBeDisabled();
    choose('cuped-settings-lookback', '16');
    expect(screen.queryByTestId('cuped-settings-saved')).toBeNull();
  });

  it('shows Saving, disables Save and the fields, and a second click sends nothing', async () => {
    let release: () => void = () => undefined;
    await renderPage(draft(null), (body, current) =>
      new Promise((resolve) => {
        release = () => resolve(replace(body, current));
      }),
    );
    choose('cuped-settings-method', 'cuped');
    save();
    await waitFor(() => expect(screen.getByTestId('cuped-settings-save')).toHaveTextContent('Saving…'));
    expect(screen.getByTestId('cuped-settings-save')).toBeDisabled();
    expect(screen.getByTestId('cuped-settings-lookback')).toBeDisabled();
    save();
    expect(puts()).toHaveLength(1);
    await act(async () => {
      release();
    });
    await screen.findByTestId('cuped-settings-saved');
    expect(puts()).toHaveLength(1);
  });
});

describe('a value the API would refuse', () => {
  it.each(['0', '91', '7.5', ''])('a lookback of "%s" is refused at its field, and Save sends nothing', async (value) => {
    await renderPage(draft(config('cuped')));
    choose('cuped-settings-lookback', value);
    const field = screen.getByTestId('cuped-settings-lookback');
    expect(screen.getByTestId('cuped-settings-lookback-error')).toHaveTextContent(LOOKBACK_PROBLEM);
    expect(field).toHaveAttribute('aria-invalid', 'true');
    expect(field).toHaveAccessibleDescription(`${LOOKBACK_HELP} ${LOOKBACK_PROBLEM}`);
    save();
    expect(field).toHaveFocus();
    expect(puts()).toEqual([]);
  });

  it.each(['49', '101', ''])('a percentile of "%s" is refused at its field, and Save sends nothing', async (value) => {
    await renderPage(draft(config('winsorization')));
    choose('cuped-settings-percentile', value);
    const field = screen.getByTestId('cuped-settings-percentile');
    expect(screen.getByTestId('cuped-settings-percentile-error')).toHaveTextContent(PERCENTILE_PROBLEM);
    expect(field).toHaveAttribute('aria-invalid', 'true');
    save();
    expect(field).toHaveFocus();
    expect(puts()).toEqual([]);
  });

  it('a value hidden by the method is not checked, and goes back as stored', async () => {
    await renderPage(draft(config('cuped', null, 7, 99)));
    choose('cuped-settings-lookback', '0');
    choose('cuped-settings-method', 'winsorization');
    choose('cuped-settings-percentile', '90');
    await saveAndWait();
    expect(sentSetting()).toStrictEqual(config('winsorization', null, 7, 90));
  });
});

describe('a history that names none of the metrics', () => {
  const STALE_SENTENCE = `${STALE_HISTORY} ${STALE_HISTORY_ACTION}`;

  it('says so in those words', () => {
    expect(STALE_SENTENCE).toBe(
      "The metric chosen as history is not one of this experiment's metrics, so the CUPED tab cannot adjust. " +
        'Choose it again.',
    );
  });

  // Ids that name none of the metrics: as a design save or a clone left them before the covariate
  // followed its metric (#2415), or as one set through the API that both still keep.
  it.each([
    ['after a design save', 'm-before-design-save'],
    ['on a clone', 'source-experiment-metric'],
  ])('%s: the sentence, no metric chosen, and a save keeps the id until another is chosen', async (_case, id) => {
    await renderPage(draft(config('cuped', id, 7)));
    expect(screen.getByTestId('cuped-settings-stale').textContent).toBe(STALE_SENTENCE);
    const history = screen.getByTestId('cuped-settings-history') as HTMLSelectElement;
    expect(history.selectedOptions[0].textContent).toBe(HISTORY_NOT_A_METRIC);
    expect(history.selectedOptions[0].disabled).toBe(true);
    expect(history).toHaveAccessibleDescription(expect.stringContaining(STALE_SENTENCE));
    expect(screen.getByTestId('cuped-settings-save')).toBeDisabled();

    // Only the lookback changed: the stored id goes back as it is.
    choose('cuped-settings-lookback', '14');
    await saveAndWait();
    expect(sentSetting(0)).toStrictEqual(config('cuped', id, 14));

    // A History chosen replaces it, and the sentence goes.
    choose('cuped-settings-history', 'm-2');
    expect(screen.queryByTestId('cuped-settings-stale')).toBeNull();
    await saveAndWait();
    expect(sentSetting(1)).toStrictEqual(config('cuped', 'm-2', 14));
  });

  it('is not mentioned while the method reads no history', async () => {
    await renderPage(draft(config('winsorization', 'm-gone')));
    expect(screen.queryByTestId('cuped-settings-stale')).toBeNull();
    choose('cuped-settings-method', 'cuped');
    expect(screen.getByTestId('cuped-settings-stale')).toBeInTheDocument();
  });

  it('a design save on the page that replaces the metric ids shows the sentence at once, with no reload', async () => {
    await renderPage(draft(config('cuped', 'm-2')));
    expect((screen.getByTestId('cuped-settings-history') as HTMLSelectElement).value).toBe('m-2');
    expect(screen.queryByTestId('cuped-settings-stale')).toBeNull();
    const loads = gets().length;
    await designSave();
    expect(screen.getByTestId('cuped-settings-stale').textContent).toBe(STALE_SENTENCE);
    expect((screen.getByTestId('cuped-settings-history') as HTMLSelectElement).value).toBe('not-a-metric');
    expect(Array.from((screen.getByTestId('cuped-settings-history') as HTMLSelectElement).options).map((o) => o.value)).toEqual([
      'not-a-metric',
      '',
      'm-new-0',
      'm-new-1',
    ]);
    expect(gets()).toHaveLength(loads);
  });

  it('a design save whose answer moves the history to the metric\'s new id: the next save sends that id', async () => {
    await renderPage(draft(config('cuped', 'm-2')), (body, current) => {
      const answer = replace(body, current) as Experiment;
      if (!body.metrics) return answer;
      const revenue = answer.metrics.find((m) => m.name === 'Revenue');
      return { ...answer, variance_reduction_config: config('cuped', revenue?.id ?? null) };
    });
    await designSave();
    const history = screen.getByTestId('cuped-settings-history') as HTMLSelectElement;
    expect(history.value).toBe('m-new-1');
    expect(history.selectedOptions[0].textContent).toBe('Revenue');
    expect(screen.queryByTestId('cuped-settings-stale')).toBeNull();
    choose('cuped-settings-lookback', '10');
    await saveAndWait();
    expect(sentSetting(1)).toStrictEqual(config('cuped', 'm-new-1', 10));
  });

  it('a History chosen before a design save replaced the metrics is dropped, not sent', async () => {
    await renderPage(draft(config('cuped', null)));
    choose('cuped-settings-history', 'm-1');
    await designSave();
    expect((screen.getByTestId('cuped-settings-history') as HTMLSelectElement).value).toBe('');
    choose('cuped-settings-lookback', '9');
    await saveAndWait();
    expect(sentSetting(1)).toStrictEqual(config('cuped', null, 9));
  });
});

describe('a failed save', () => {
  const timedOut = () =>
    new ApiError({ status: 0, message: 'The request timed out.', detail: 'The request timed out.', timedOut: true, outcomeUnknown: true });
  const demoRefusal = () =>
    new ApiError({ status: 403, detail: { code: DEMO_READ_ONLY_CODE, message: 'This is a read-only demo.' } });

  it.each([
    ['no answer', () => apiError(0, PLANTED), UNREACHABLE],
    ['400', () => apiError(400, PLANTED), VR_ERROR_COPY[400]],
    ['403', () => apiError(403, PLANTED), VR_ERROR_COPY[403]],
    ['404', () => apiError(404, PLANTED), VR_ERROR_COPY[404]],
    ['422 that names no field', () => apiError(422, PLANTED), VR_ERROR_COPY[422]],
    ['500', () => apiError(500, PLANTED), VR_ERROR_COPY.fallback],
    ['a time-out', timedOut, 'The request timed out.'],
    ['a read-only demo', demoRefusal, 'This is a read-only demo.'],
  ])('%s shows fixed copy, never the server detail', async (_case, fail, copy) => {
    await renderPage(draft(null), () => {
      throw fail();
    });
    choose('cuped-settings-method', 'cuped');
    save();
    const alert = await screen.findByTestId('cuped-settings-error');
    expect(alert.textContent).toBe(copy);
    expect(alert).toHaveAttribute('role', 'alert');
    expect(document.body.textContent).not.toContain('PLANTED');
    expect(screen.queryByTestId('cuped-settings-saved')).toBeNull();
    // What was chosen is kept, and Save is offered again.
    await waitFor(() => expect(screen.getByTestId('cuped-settings-save')).toBeEnabled());
    expect((screen.getByTestId('cuped-settings-method') as HTMLSelectElement).value).toBe('cuped');
  });

  it('the fixed sentences, word for word', () => {
    expect(VR_ERROR_COPY).toStrictEqual({
      400: 'This experiment is no longer a draft, so its CUPED settings cannot be changed. Reload the page to see its status.',
      403: 'Changing an experiment needs permission to change experiments, which the ADMIN and DEVELOPER roles have.',
      404: 'This experiment no longer exists.',
      422: 'The settings were not accepted.',
      fallback: 'Could not save the CUPED settings. Try again.',
    });
  });

  it.each([
    ['covariate_lookback_days', 'cuped', 'cuped-settings-lookback', LOOKBACK_PROBLEM, '8'],
    ['winsorization_percentile', 'winsorization', 'cuped-settings-percentile', PERCENTILE_PROBLEM, '90'],
  ])('a 422 at %s is said at that field', async (loc, method, field, words, retyped) => {
    await renderPage(draft(null), () => {
      throw new ApiError({
        status: 422,
        detail: [{ loc: ['body', 'variance_reduction_config', loc], msg: PLANTED, type: 'value_error' }],
      });
    });
    choose('cuped-settings-method', method);
    save();
    const error = await screen.findByTestId(`${field}-error`);
    expect(error).toHaveTextContent(words);
    expect(screen.getByTestId(field)).toHaveAttribute('aria-invalid', 'true');
    expect(screen.queryByTestId('cuped-settings-error')).toBeNull();
    expect(document.body.textContent).not.toContain('PLANTED');
    // Editing the field answers the refusal.
    choose(field, retyped);
    expect(screen.queryByTestId(`${field}-error`)).toBeNull();
  });

  it('a 422 at a field the chosen method hides is said in the 422 sentence', async () => {
    await renderPage(draft(null), () => {
      throw new ApiError({
        status: 422,
        detail: [{ loc: ['body', 'variance_reduction_config', 'winsorization_percentile'], msg: PLANTED, type: 'value_error' }],
      });
    });
    choose('cuped-settings-method', 'cuped');
    save();
    const alert = await screen.findByTestId('cuped-settings-error');
    expect(alert.textContent).toBe(VR_ERROR_COPY[422]);
    expect(alert).toHaveAttribute('role', 'alert');
    expect(screen.queryByTestId('cuped-settings-percentile')).toBeNull();
    expect(document.body.textContent).not.toContain('PLANTED');
  });
});

describe('accessibility', () => {
  const run = async (node: HTMLElement) =>
    (await axe.run(node, { rules: { 'color-contrast': { enabled: false } } })).violations.map((v) => v.id);

  it.each(['none', 'cuped', 'winsorization'])('the form with %s chosen has no axe violations', async (method) => {
    await renderPage(draft(config('cuped', 'm-gone')));
    choose('cuped-settings-method', method);
    expect(await run(screen.getByTestId('experiment-variance-reduction'))).toEqual([]);
  });

  it('the form with a field error and a failed save has no axe violations', async () => {
    await renderPage(draft(config('cuped')), () => {
      throw apiError(500, PLANTED);
    });
    choose('cuped-settings-history', 'm-1');
    save();
    await screen.findByTestId('cuped-settings-error');
    choose('cuped-settings-lookback', '0');
    expect(await run(screen.getByTestId('experiment-variance-reduction'))).toEqual([]);
  });

  it('the read view is a labelled region with no axe violations', async () => {
    signIn(as('VIEWER'));
    await renderPage(draft(config('cuped', 'm-gone')));
    const region = screen.getByRole('region', { name: VR_HEADING });
    expect(await run(region)).toEqual([]);
  });

  it('every field has its visible label', async () => {
    await renderPage(draft(config('cuped')));
    const form = screen.getByTestId('cuped-settings-form');
    expect(within(form).getByLabelText('Variance reduction (beta)')).toBe(screen.getByTestId('cuped-settings-method'));
    expect(within(form).getByLabelText('History')).toBe(screen.getByTestId('cuped-settings-history'));
    expect(within(form).getByLabelText('History before assignment (days)')).toBe(
      screen.getByTestId('cuped-settings-lookback'),
    );
    choose('cuped-settings-method', 'winsorization');
    expect(within(form).getByLabelText('Cap at percentile')).toBe(screen.getByTestId('cuped-settings-percentile'));
  });
});
