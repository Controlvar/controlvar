/**
 * "Fill a guardrail from the library" (beta) in a rollout schedule's form on
 * the flag page: a guardrail filled from a library metric.
 *
 * What is pinned:
 *  - the flag page asks nothing of the metric library until the button is
 *    pressed, whatever the schedule's state; the first press asks once, and
 *    a failed load is asked again by the next press;
 *  - only conversion metrics with no conversion window are listed; a library
 *    with none of them says so and links the library;
 *  - a pick adds a guardrail with the library metric's name, event and
 *    direction, the threshold blank, Alert only and 1000 users; Create and
 *    Save guardrails send it as any guardrail: the seven settings, nothing of
 *    the library's;
 *  - "From the library" under it, inside its group and in its name's
 *    description, and focus on its name; the line stays with its guardrail
 *    when one above it is removed, and is gone once saved;
 *  - at 10 guardrails nothing more can be added; a failed load says so, and
 *    "+ Add guardrail" still adds one;
 *  - ADMIN, DEVELOPER and a custom role with feature_flag update get it;
 *    ANALYST and VIEWER (non-superusers) get no form and no library request.
 */
import React from 'react';
import axe from 'axe-core';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { RbacService } from '@modules/rbac';
import FeatureFlagDetailPage from '@/pages/feature-flags/[id]';
import { EffectivePermissionsProvider } from '@/contexts/EffectivePermissionsContext';
import { ModulesProvider, __resetModulesCache } from '@/contexts/ModulesContext';
import { ApiFetchOptions, apiFetch } from '@/services/api';
import { FeatureFlag, RolloutGuardrail, RolloutSchedule } from '@/services/featureFlags';
import { ModulesInfo } from '@/services/modules';
import { GUARDRAILS_TOO_MANY, THRESHOLD_REFUSAL } from '@/utils/guardrails';
import { EXPERIMENT_PICKER_WORDS, LIBRARY_COPY, ROLLOUT_PICKER_WORDS } from '@/utils/metricLibrary';
import SCHEDULE from '@/tests/fixtures/guardrails/rollout-schedule.json';
import { shapeErrors } from '../helpers/openapiShape';
import { apiError, makeRouter, routedApi, Route } from './helpers/apiMock';

jest.mock('@/services/api', () => ({
  ...jest.requireActual('@/services/api'),
  apiFetch: jest.fn(),
}));

const mockRouter = makeRouter({ pathname: '/feature-flags/[id]', query: { id: 'flag-1' } });
jest.mock('next/router', () => ({ useRouter: () => mockRouter }));

const mockAuth = jest.fn();
jest.mock('@/contexts/AuthContext', () => ({ useOptionalAuth: () => mockAuth() }));

jest.mock('next/head', () => {
  const Head = ({ children }: { children: React.ReactNode }) => <>{children}</>;
  Head.displayName = 'MockHead';
  return Head;
});

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;

function signIn(role: string) {
  mockAuth.mockReturnValue({
    status: 'authenticated',
    user: { id: 'u1', email: 'u@example.com', username: 'u', role, is_superuser: false },
  });
}

const PLANTED = 'PLANTED-library-5d2a';
const BASE = SCHEDULE as unknown as RolloutSchedule;
const LIBRARY = '/api/v1/metric-library';
const PICKER = 'rollout-guardrail-library-picker';

// Library metrics as the API answers them; only the first two are offered.
const libraryBase = {
  description: null,
  archived: false,
  archived_at: null,
  experiment_count: 2,
  created_at: '2026-10-01T10:00:00',
  updated_at: '2026-10-02T10:00:00',
};
const CHECKOUT = {
  ...libraryBase,
  id: 'lib-checkout',
  name: 'Checkout rate',
  description: `The share of users who check out ${PLANTED}`,
  event_name: 'checkout_done',
  metric_type: 'conversion',
  lower_is_better: true,
  conversion_window_hours: null,
};
const SIGNUP = {
  ...libraryBase,
  id: 'lib-signup',
  name: 'Signup rate',
  event_name: 'signup_done',
  metric_type: 'conversion',
  lower_is_better: false,
  conversion_window_hours: null,
};
const WEEK = { ...CHECKOUT, id: 'lib-week', name: 'Checkout within a week', conversion_window_hours: 168 };
const REVENUE = {
  ...libraryBase,
  id: 'lib-rev',
  name: 'Revenue per user',
  event_name: 'purchase',
  metric_type: 'revenue',
  lower_is_better: false,
  conversion_window_hours: null,
};
const COUNT = { ...REVENUE, id: 'lib-count', name: 'Orders per user', metric_type: 'count' };
const DURATION = { ...REVENUE, id: 'lib-dur', name: 'Time on page', metric_type: 'duration' };
const CUSTOM = { ...REVENUE, id: 'lib-custom', name: 'Score per user', metric_type: 'custom' };
const ARCHIVED = { ...CHECKOUT, id: 'lib-old', name: 'Old checkout', archived: true, archived_at: '2026-10-05T10:00:00' };
const NOT_OFFERED = [WEEK, REVENUE, COUNT, DURATION, CUSTOM, ARCHIVED];

/** What the library answers, and the status it fails with instead (null: it answers). */
let libraryItems: unknown[] = [CHECKOUT, SIGNUP];
let libraryFails: number | null = null;

function flag(): FeatureFlag {
  return {
    id: 'flag-1',
    key: 'checkout_v2',
    name: 'Checkout v2',
    status: 'active',
    rollout_percentage: 10,
    rules: null,
    owner_id: 'user-1',
    created_at: '2026-09-01T10:00:00Z',
    updated_at: '2026-09-05T10:00:00Z',
  };
}

function schedule(overrides: Partial<RolloutSchedule> = {}): RolloutSchedule {
  return { ...BASE, ...overrides };
}

function guardrail(overrides: Partial<RolloutGuardrail> = {}): RolloutGuardrail {
  return { ...(BASE.guardrails as RolloutGuardrail[])[0], ...overrides };
}

const CREATE: Route = { method: 'POST', path: '/api/v1/rollout-schedules/', handler: () => schedule() };
const PUT = (handler: Route['handler']): Route[] => [{ method: 'PUT', path: '/api/v1/rollout-schedules/sched-1', handler }];

function install(state: { schedules: RolloutSchedule[] }, extra: Route[] = []) {
  const routes: Route[] = [
    ...extra,
    { path: '/api/v1/feature-flags/flag-1', handler: () => flag() },
    {
      path: '/api/v1/rollout-schedules',
      handler: () => ({ items: state.schedules, total: state.schedules.length, skip: 0, limit: 50 }),
    },
    // The safety check's card is not this file's: its read answers 404.
    {
      path: '/api/v1/safety/feature-flags/flag-1/check',
      handler: () => {
        throw apiError(404, 'not found');
      },
    },
    {
      path: LIBRARY,
      handler: () => {
        if (libraryFails !== null) throw apiError(libraryFails, `Traceback ${PLANTED}`);
        return { items: libraryItems, total: libraryItems.length };
      },
    },
  ];
  mockedApiFetch.mockImplementation(routedApi(routes) as unknown as typeof apiFetch);
}

const writes = () =>
  mockedApiFetch.mock.calls
    .filter(([, o]) => o?.method && o.method !== 'GET')
    .map(([p, o]) => [String(o?.method), String(p), (o as ApiFetchOptions).json] as const);
const libraryCalls = () => mockedApiFetch.mock.calls.filter(([p]) => String(p).includes('metric-library'));

async function renderPage() {
  const view = render(<FeatureFlagDetailPage />);
  await screen.findByTestId('flag-detail');
  await waitFor(() => expect(screen.queryByTestId('rollout-schedule-loading')).toBeNull());
  return view;
}

const change = (element: HTMLElement, value: string) => fireEvent.change(element, { target: { value } });
const form = () => screen.getByTestId('rollout-schedule-form');
const guardrailBoxes = () => within(form()).queryAllByTestId('rollout-guardrail-fields');

function fillGuardrail(i: number, values: { name?: string; event?: string; threshold?: string }) {
  const box = guardrailBoxes()[i];
  if (values.name !== undefined) change(within(box).getByTestId('rollout-guardrail-name'), values.name);
  if (values.event !== undefined) change(within(box).getByTestId('rollout-guardrail-event'), values.event);
  if (values.threshold !== undefined) change(within(box).getByTestId('rollout-guardrail-threshold'), values.threshold);
}

async function openCreate() {
  install({ schedules: [] }, [CREATE]);
  await renderPage();
  fireEvent.click(screen.getByTestId('rollout-schedule-create'));
  change(screen.getByTestId('rollout-schedule-name-input'), 'Gradual rollout');
  const stage = within(form()).getAllByTestId('rollout-stage-fields')[0];
  change(within(stage).getByTestId('rollout-stage-name-input'), 'Canary');
  change(within(stage).getByTestId('rollout-stage-target-input'), '10');
}

async function openEdit(stored: RolloutSchedule, extra: Route[] = []) {
  const state = { schedules: [stored] };
  install(state, extra);
  await renderPage();
  fireEvent.click(screen.getByTestId('rollout-schedule-edit'));
  return state;
}

const openButton = () => screen.getByTestId(`${PICKER}-open`);
const addButton = () => screen.getByTestId(`${PICKER}-add`);

/** Press the button unless the list is already shown, and wait for the select. */
async function showList() {
  if (!screen.queryByTestId(`${PICKER}-select`)) fireEvent.click(openButton());
  return screen.findByTestId(`${PICKER}-select`);
}

async function pick(id: string) {
  change(await showList(), id);
  fireEvent.click(addButton());
}

const options = (select: HTMLElement) =>
  Array.from(select.querySelectorAll('option')).map((o) => [o.textContent, (o as HTMLOptionElement).disabled]);

beforeEach(() => {
  mockedApiFetch.mockReset();
  libraryItems = [CHECKOUT, SIGNUP];
  libraryFails = null;
  signIn('DEVELOPER');
});

it('the words, as written', () => {
  expect(ROLLOUT_PICKER_WORDS).toStrictEqual({
    open: 'Fill a guardrail from the library',
    add: 'Add from library',
    note: 'Lists conversion metrics with no conversion window. Adding fills a new guardrail: set its threshold.',
    loadFailed: "The metric library could not be loaded. You can still type a guardrail's name and event.",
    empty: 'The metric library has no metrics yet.',
    noneOffered:
      'No library metric can fill a guardrail: a guardrail takes a conversion metric with no conversion window.',
  });
});

it('the experiment picker’s words, as written', () => {
  expect(EXPERIMENT_PICKER_WORDS).toStrictEqual({
    open: 'Add a metric from the library',
    add: 'Add',
    note: 'Adding copies it into this experiment.',
    loadFailed: 'The metric library could not be loaded. You can still add a metric by hand.',
    empty: 'The metric library has no metrics yet.',
    noneOffered: 'The metric library has no metrics yet.',
  });
});

describe('no request to the library until the button is pressed', () => {
  it.each<[string, () => Promise<unknown>, number]>([
    [
      'the flag page with no schedule',
      async () => {
        install({ schedules: [] });
        await renderPage();
      },
      0,
    ],
    ['the create form open', openCreate, 1],
    ["a draft's edit form open", () => openEdit(schedule({ status: 'draft' })), 1],
    [
      'an active schedule',
      async () => {
        install({ schedules: [schedule({ status: 'active' })] });
        await renderPage();
      },
      0,
    ],
  ])('%s: no call to the library', async (_label, open, pickers) => {
    await open();
    expect(screen.queryAllByTestId(PICKER)).toHaveLength(pickers);
    // Let any effect run.
    await waitFor(() => expect(screen.getByTestId('rollout-schedule-section')).toBeInTheDocument());
    expect(libraryCalls()).toEqual([]);
  });

  it('the first press asks once, for the active ones; closing and opening it again asks nothing more', async () => {
    await openCreate();
    fireEvent.click(openButton());
    await screen.findByTestId(`${PICKER}-select`);
    expect(libraryCalls()).toEqual([[LIBRARY, { query: { include_archived: false, limit: 500 } }]]);
    fireEvent.click(openButton());
    expect(screen.queryByTestId(`${PICKER}-select`)).toBeNull();
    fireEvent.click(openButton());
    await screen.findByTestId(`${PICKER}-select`);
    expect(libraryCalls()).toHaveLength(1);
  });

  it('a failed load is asked again by the next press', async () => {
    libraryFails = 500;
    await openCreate();
    fireEvent.click(openButton());
    await screen.findByTestId(`${PICKER}-failed`);
    libraryFails = null;
    fireEvent.click(openButton());
    expect(await screen.findByTestId(`${PICKER}-select`)).toBeInTheDocument();
    expect(libraryCalls()).toHaveLength(2);
  });
});

describe('which library metrics are listed', () => {
  it('only a conversion metric with no conversion window: not one with a window, another type or an archived one', async () => {
    libraryItems = [CHECKOUT, ...NOT_OFFERED];
    for (const item of libraryItems) expect(shapeErrors('LibraryMetricResponse', item)).toEqual([]);
    await openCreate();
    expect(options(await showList())).toEqual([
      ['Choose a library metric', false],
      ['Checkout rate', false],
    ]);
  });

  it('a library with none of them says which ones fill a guardrail, and links the library', async () => {
    libraryItems = NOT_OFFERED;
    await openCreate();
    fireEvent.click(openButton());
    const none = await screen.findByTestId(`${PICKER}-none`);
    expect(none).toHaveTextContent(`${ROLLOUT_PICKER_WORDS.noneOffered} Open the metric library.`);
    expect(none.querySelector('a')).toHaveAttribute('href', '/experiments/metric-library');
    expect(screen.queryByTestId(`${PICKER}-select`)).toBeNull();
  });

  it('an empty library says so, and links the library', async () => {
    libraryItems = [];
    await openCreate();
    fireEvent.click(openButton());
    const empty = await screen.findByTestId(`${PICKER}-empty`);
    expect(empty).toHaveTextContent(`${LIBRARY_COPY.pickerEmpty} Open the metric library.`);
    expect(empty.querySelector('a')).toHaveAttribute('href', '/experiments/metric-library');
  });
});

describe('a pick', () => {
  it('adds a guardrail with the name, event and direction; the threshold blank, Alert only and 1000 users', async () => {
    await openCreate();
    await pick('lib-checkout');
    expect(guardrailBoxes()).toHaveLength(1);
    const box = guardrailBoxes()[0];
    expect(within(box).getByTestId('rollout-guardrail-name')).toHaveValue('Checkout rate');
    expect(within(box).getByTestId('rollout-guardrail-event')).toHaveValue('checkout_done');
    expect(within(box).getByTestId('rollout-guardrail-lower-is-better')).toBeChecked();
    expect(within(box).getByTestId('rollout-guardrail-threshold')).toHaveValue('');
    expect(within(box).getByTestId('rollout-guardrail-alert')).toBeChecked();
    expect(within(box).getByTestId('rollout-guardrail-roll_back')).not.toBeChecked();
    expect(within(box).getByTestId('rollout-guardrail-min-users')).toHaveValue('1000');
    // Once a threshold is typed, the read-back names the event it copied, not the library metric's name.
    change(within(box).getByTestId('rollout-guardrail-threshold'), '2');
    const readBack = within(box).getByTestId('rollout-guardrail-readback');
    expect(readBack).toHaveTextContent('Breached if the share of users who send “checkout_done” is confidently more than 2% higher');
    expect(readBack).not.toHaveTextContent('Checkout rate');
  });

  it('Create refuses it while its threshold is blank; with one, a single POST sends it with the stages, the seven settings and nothing of the library', async () => {
    await openCreate();
    await pick('lib-checkout');
    fireEvent.click(screen.getByTestId('rollout-schedule-submit'));
    expect(screen.getByTestId('rollout-schedule-form-error')).toHaveTextContent(THRESHOLD_REFUSAL);
    expect(writes()).toEqual([]);
    change(within(guardrailBoxes()[0]).getByTestId('rollout-guardrail-threshold'), '2');
    fireEvent.click(screen.getByTestId('rollout-schedule-submit'));
    await waitFor(() => expect(writes()).toHaveLength(1));
    const [method, path, body] = writes()[0];
    expect([method, path]).toEqual(['POST', '/api/v1/rollout-schedules/']);
    const sent = body as { guardrails: Record<string, unknown>[]; stages: unknown[] };
    expect(sent.guardrails).toStrictEqual([
      {
        name: 'Checkout rate',
        event_name: 'checkout_done',
        metric_type: 'conversion',
        lower_is_better: true,
        max_harm_percent: 2,
        action: 'alert',
        min_users: 1000,
      },
    ]);
    expect(sent.stages).toHaveLength(1);
    expect(shapeErrors('RolloutScheduleCreate', body)).toEqual([]);
    const text = JSON.stringify(body);
    for (const absent of ['lib-checkout', PLANTED, 'From the library', 'library']) expect(text).not.toContain(absent);
  });

  it('moves focus to its name, described by "From the library: <name>.", a line inside its group; no live region', async () => {
    await openCreate();
    fireEvent.click(screen.getByTestId('rollout-guardrail-add'));
    await pick('lib-checkout');
    const group = screen.getByRole('group', { name: 'Guardrail 2' });
    const name = within(group).getByTestId('rollout-guardrail-name');
    await waitFor(() => expect(name).toHaveFocus());
    const line = within(group).getByTestId('rollout-guardrail-library-line');
    expect(line.textContent).toBe('From the library: Checkout rate.');
    expect((name.getAttribute('aria-describedby') ?? '').split(' ')).toContain(line.id);
    expect(line.closest('[role="status"], [role="alert"], [aria-live]')).toBeNull();
    // A guardrail added by hand has no line.
    const first = screen.getByRole('group', { name: 'Guardrail 1' });
    expect(within(first).queryByTestId('rollout-guardrail-library-line')).toBeNull();
  });

  it('the line stays with its guardrail: fill guardrail 2, remove guardrail 1, and it is under "Guardrail 1"', async () => {
    await openCreate();
    fireEvent.click(screen.getByTestId('rollout-guardrail-add'));
    fillGuardrail(0, { name: 'By hand', event: 'typed' });
    await pick('lib-checkout');
    fireEvent.click(within(screen.getByRole('group', { name: 'Guardrail 1' })).getByTestId('rollout-guardrail-remove'));
    const group = screen.getByRole('group', { name: 'Guardrail 1' });
    expect(within(group).getByTestId('rollout-guardrail-name')).toHaveValue('Checkout rate');
    expect(within(group).getByTestId('rollout-guardrail-library-line')).toHaveTextContent('From the library: Checkout rate.');
    expect(screen.getAllByTestId('rollout-guardrail-library-line')).toHaveLength(1);
  });

  it('closing the create form and opening it again shows no filled guardrail and no line', async () => {
    await openCreate();
    await pick('lib-checkout');
    fireEvent.click(screen.getByTestId('rollout-schedule-form-cancel'));
    fireEvent.click(screen.getByTestId('rollout-schedule-create'));
    expect(guardrailBoxes()).toHaveLength(0);
    expect(screen.queryByTestId('rollout-guardrail-library-line')).toBeNull();
  });
});

describe('"(already added)"', () => {
  it("a library metric whose trimmed name equals a guardrail's is a disabled option", async () => {
    libraryItems = [{ ...CHECKOUT, name: 'Checkout' }, SIGNUP];
    await openCreate();
    fireEvent.click(screen.getByTestId('rollout-guardrail-add'));
    fillGuardrail(0, { name: ' Checkout ' });
    expect(options(await showList())).toEqual([
      ['Choose a library metric', false],
      ['Checkout (already added)', true],
      ['Signup rate', false],
    ]);
  });

  it('Checkout and checkout are two names', async () => {
    libraryItems = [{ ...CHECKOUT, name: 'Checkout' }];
    await openCreate();
    fireEvent.click(screen.getByTestId('rollout-guardrail-add'));
    fillGuardrail(0, { name: 'checkout' });
    await showList();
    expect((screen.getByRole('option', { name: 'Checkout' }) as HTMLOptionElement).disabled).toBe(false);
  });

  it('a filled guardrail makes its library metric already added', async () => {
    await openCreate();
    await pick('lib-checkout');
    expect((screen.getByRole('option', { name: 'Checkout rate (already added)' }) as HTMLOptionElement).disabled).toBe(true);
  });
});

describe('at 10 guardrails', () => {
  it('the button is disabled and says why, and nothing is asked', async () => {
    await openCreate();
    for (let i = 0; i < 10; i += 1) fireEvent.click(screen.getByTestId('rollout-guardrail-add'));
    expect(openButton()).toBeDisabled();
    expect(document.getElementById(openButton().getAttribute('aria-describedby') ?? '')).toHaveTextContent(GUARDRAILS_TOO_MANY);
    fireEvent.click(openButton());
    expect(libraryCalls()).toEqual([]);
  });

  it('a pick with the list open that makes 10 leaves Add disabled and saying why: no eleventh', async () => {
    await openCreate();
    for (let i = 0; i < 9; i += 1) fireEvent.click(screen.getByTestId('rollout-guardrail-add'));
    await pick('lib-checkout');
    expect(guardrailBoxes()).toHaveLength(10);
    change(screen.getByTestId(`${PICKER}-select`), 'lib-signup');
    expect(addButton()).toBeDisabled();
    expect(document.getElementById(addButton().getAttribute('aria-describedby') ?? '')).toHaveTextContent(GUARDRAILS_TOO_MANY);
    fireEvent.click(addButton());
    expect(guardrailBoxes()).toHaveLength(10);
  });

  it('while a save is on its way, nothing can be filled', async () => {
    let answer: (value: unknown) => void = () => undefined;
    await openEdit(
      schedule(),
      PUT(
        () =>
          new Promise((resolve) => {
            answer = resolve;
          }),
      ),
    );
    change(await showList(), 'lib-checkout');
    fireEvent.click(screen.getByTestId('rollout-guardrails-save'));
    await waitFor(() => expect(addButton()).toBeDisabled());
    expect(openButton()).toBeDisabled();
    fireEvent.click(addButton());
    expect(guardrailBoxes()).toHaveLength(2);
    answer(schedule());
    await waitFor(() => expect(screen.getByTestId('rollout-guardrails-save')).toBeEnabled());
  });
});

describe('the edit form', () => {
  it.each(['draft', 'paused'] as const)(
    'on a %s schedule, a fill then Save guardrails sends every guardrail, the filled one too: exactly {guardrails}',
    async (status) => {
      await openEdit(schedule({ status }), PUT(() => schedule({ status })));
      await pick('lib-checkout');
      expect(guardrailBoxes()).toHaveLength(3);
      fillGuardrail(2, { threshold: '2' });
      fireEvent.click(screen.getByTestId('rollout-guardrails-save'));
      await waitFor(() => expect(writes()).toHaveLength(1));
      const [method, path, body] = writes()[0];
      expect([method, path]).toEqual(['PUT', '/api/v1/rollout-schedules/sched-1']);
      expect(Object.keys(body as object)).toEqual(['guardrails']);
      const sent = (body as { guardrails: Record<string, unknown>[] }).guardrails;
      expect(sent.map((g) => g.name)).toEqual(['Checkout', 'Signups', 'Checkout rate']);
      expect(sent[2]).toStrictEqual({
        name: 'Checkout rate',
        event_name: 'checkout_done',
        metric_type: 'conversion',
        lower_is_better: true,
        max_harm_percent: 2,
        action: 'alert',
        min_users: 1000,
      });
      expect(shapeErrors('RolloutScheduleUpdate', body)).toEqual([]);
    },
  );

  it('once saved, the form shows the stored guardrails again, with no line', async () => {
    const stored = guardrail({
      id: 'g-3',
      name: 'Checkout rate',
      event_name: 'checkout_done',
      lower_is_better: true,
      action: 'alert',
      state: 'not_measured',
      reason: 'not_checked_yet',
      checked_at: null,
      measured_stage_id: null,
      reading: null,
    });
    const state = { schedules: [schedule()] };
    install(
      state,
      PUT(() => {
        state.schedules = [schedule({ guardrails: [...(BASE.guardrails as RolloutGuardrail[]), stored] })];
        return state.schedules[0];
      }),
    );
    await renderPage();
    fireEvent.click(screen.getByTestId('rollout-schedule-edit'));
    await pick('lib-checkout');
    expect(screen.getByTestId('rollout-guardrail-library-line')).toBeInTheDocument();
    fillGuardrail(2, { threshold: '2' });
    fireEvent.click(screen.getByTestId('rollout-guardrails-save'));
    await waitFor(() => expect(writes()).toHaveLength(1));
    await waitFor(() => expect(screen.queryByTestId('rollout-guardrail-library-line')).toBeNull());
    expect(guardrailBoxes()).toHaveLength(3);
  });

  it('an active schedule has no form, so no picker', async () => {
    install({ schedules: [schedule({ status: 'active' })] });
    await renderPage();
    expect(screen.queryByTestId('rollout-guardrails-fieldset')).toBeNull();
    expect(screen.queryByTestId(PICKER)).toBeNull();
  });
});

describe('a library that cannot be loaded', () => {
  it.each([500, 403])(
    'a %s says so in fixed words, lists nothing, and "+ Add guardrail" still adds one; nothing is sent',
    async (status) => {
      libraryFails = status;
      await openCreate();
      fireEvent.click(openButton());
      const failed = await screen.findByTestId(`${PICKER}-failed`);
      expect(failed.textContent).toBe(ROLLOUT_PICKER_WORDS.loadFailed);
      expect(screen.queryByTestId(`${PICKER}-select`)).toBeNull();
      expect(document.body.textContent).not.toContain(PLANTED);
      fireEvent.click(screen.getByTestId('rollout-guardrail-add'));
      expect(guardrailBoxes()).toHaveLength(1);
      expect(writes()).toEqual([]);
    },
  );
});

describe('who gets it (non-superusers)', () => {
  it.each(['ADMIN', 'DEVELOPER'])('%s gets it in the create form, beside + Add guardrail', async (role) => {
    signIn(role);
    await openCreate();
    const fieldset = screen.getByTestId('rollout-guardrails-fieldset');
    expect(within(fieldset).getByTestId('rollout-guardrail-library-picker')).toBeInTheDocument();
  });

  it('a custom role with feature_flag update gets it in the create form', async () => {
    __resetModulesCache();
    signIn('VIEWER');
    const permissions = jest.spyOn(RbacService, 'getUserPermissions').mockResolvedValue({
      user_id: 'u1',
      username: 'u',
      base_role: 'viewer',
      custom_roles: ['flag-role'],
      permissions: { feature_flag: ['read', 'list', 'update'] },
      is_superuser: false,
    } as unknown as Awaited<ReturnType<typeof RbacService.getUserPermissions>>);
    const FULL: ModulesInfo = { profile: 'full', modules: ['rbac'], version: 'test' };
    install({ schedules: [] }, [CREATE]);
    render(
      <ModulesProvider initial={FULL}>
        <EffectivePermissionsProvider>
          <FeatureFlagDetailPage />
        </EffectivePermissionsProvider>
      </ModulesProvider>,
    );
    fireEvent.click(await screen.findByTestId('rollout-schedule-create'));
    expect(within(screen.getByTestId('rollout-guardrails-fieldset')).getByTestId(PICKER)).toBeInTheDocument();
    expect(permissions).toHaveBeenCalledWith('u1');
    expect(libraryCalls()).toEqual([]);
    permissions.mockRestore();
  });

  it.each(['ANALYST', 'VIEWER'])('%s gets no form and no picker, and the page asks nothing of the library', async (role) => {
    signIn(role);
    install({ schedules: [schedule()] });
    await renderPage();
    expect(screen.queryByTestId('rollout-schedule-edit')).toBeNull();
    for (const el of Array.from(screen.getByTestId('rollout-schedule-section').querySelectorAll('button'))) {
      fireEvent.click(el);
    }
    expect(screen.queryByTestId(PICKER)).toBeNull();
    expect(libraryCalls()).toEqual([]);
    expect(writes()).toEqual([]);
  });
});

describe('accessibility (axe-core in jsdom; colour contrast is not computable here)', () => {
  const axeOptions: axe.RunOptions = { rules: { 'color-contrast': { enabled: false } } };
  // Inside act: the library link's own update can land while axe runs.
  const violations = async () => {
    let found: string[] = [];
    await act(async () => {
      const result = await axe.run(screen.getByTestId('rollout-schedule-section'), axeOptions);
      found = result.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.html).join(' | ')}`);
    });
    return found;
  };

  it('the create form with the list open, and with a filled guardrail', async () => {
    await openCreate();
    await showList();
    expect(await violations()).toStrictEqual([]);
    await pick('lib-checkout');
    expect(await violations()).toStrictEqual([]);
  });

  it('the none-offered state', async () => {
    libraryItems = NOT_OFFERED;
    await openCreate();
    fireEvent.click(openButton());
    await screen.findByTestId(`${PICKER}-none`);
    expect(await violations()).toStrictEqual([]);
  });

  it('the failed state', async () => {
    libraryFails = 500;
    await openCreate();
    fireEvent.click(openButton());
    await screen.findByTestId(`${PICKER}-failed`);
    expect(await violations()).toStrictEqual([]);
  });

  it('inside the Guardrails group, each button says what it does; the select has a visible label, the note and focus', async () => {
    await openCreate();
    const fieldset = screen.getByTestId('rollout-guardrails-fieldset');
    fireEvent.click(within(fieldset).getByRole('button', { name: 'Fill a guardrail from the library' }));
    const select = await screen.findByTestId(`${PICKER}-select`);
    expect(select).toHaveFocus();
    expect(select).toHaveAccessibleName('Library metric');
    expect(select).toHaveAccessibleDescription(ROLLOUT_PICKER_WORDS.note);
    expect(within(fieldset).getByRole('button', { name: 'Add from library' })).toBe(addButton());
  });
});
