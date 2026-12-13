/**
 * A rollout schedule's guardrails (beta, #2218) on the flag page: set in the
 * schedule form, shown with their last check under the stages, and the
 * metric-based trigger.
 *
 * What is pinned:
 *  - the create sends the guardrails with the stages in one POST, all seven
 *    settings each, a `RolloutScheduleCreate` of the OpenAPI snapshot;
 *  - the metric-based option is offered from the second stage on, and only
 *    once the schedule has a guardrail: in the create form, one in the form;
 *    in Edit stages, one saved; a metric-based stage the API would refuse is
 *    refused before sending, as is a stage removal that would leave one first;
 *  - Save guardrails (draft or paused) sends exactly `{guardrails: [...]}`,
 *    every one, even unchanged, a `RolloutScheduleUpdate`; a stored number
 *    goes back as stored; it asks first when a stored guardrail has acted;
 *  - refusals are fixed sentences chosen by status, nothing the server sends;
 *  - the view gives each guardrail's state in words and what it did once it
 *    acted; a metric-based stage says what it waits for;
 *  - ANALYST and VIEWER (non-superusers) see the guardrails and no control.
 */
import React from 'react';
import axe from 'axe-core';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import FeatureFlagDetailPage from '@/pages/feature-flags/[id]';
import { METRIC_TRIGGER_OPTION, stageChanges } from '@/components/feature-flags/RolloutScheduleManager';
import { ApiFetchOptions, apiFetch } from '@/services/api';
import { FeatureFlag, RolloutGuardrail, RolloutSchedule, RolloutStage } from '@/services/featureFlags';
import {
  ACTION_LEGEND,
  GUARDRAILS_NEED_PAUSE,
  GUARDRAILS_NOT_ACCEPTED,
  METRIC_STAGE_FIRST,
  METRIC_STAGE_NEEDS_GUARDRAIL,
  REARM_CONFIRM,
  ROLLOUT_ACTED_LINES,
  ROLLOUT_WHAT_COUNTS,
  SAVE_GUARDRAILS_NOTE,
  SCHEDULE_NOT_ACCEPTED,
  SCHEDULE_NOT_STARTED,
  THRESHOLD_REFUSAL,
} from '@/utils/guardrails';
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

const PLANTED = 'PLANTED-server-detail-5c1e';
const BASE = SCHEDULE as unknown as RolloutSchedule;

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

function stage(id: string, order: number, overrides: Partial<RolloutStage> = {}): RolloutStage {
  return { ...BASE.stages[0], id, name: `Stage ${id}`, stage_order: order, target_percentage: order * 10, ...overrides };
}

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
  ];
  mockedApiFetch.mockImplementation(routedApi(routes) as unknown as typeof apiFetch);
}

const writes = () =>
  mockedApiFetch.mock.calls
    .filter(([, o]) => o?.method && o.method !== 'GET')
    .map(([p, o]) => [String(o?.method), String(p), (o as ApiFetchOptions).json] as const);

async function renderPage() {
  const view = render(<FeatureFlagDetailPage />);
  await screen.findByTestId('flag-detail');
  await waitFor(() => expect(screen.queryByTestId('rollout-schedule-loading')).toBeNull());
  return view;
}

const change = (element: HTMLElement, value: string) => fireEvent.change(element, { target: { value } });
/** Unmount the page and forget the requests, to render it again from another answer. */
const cleanupPage = () => {
  cleanup();
  mockedApiFetch.mockReset();
};
const form = () => screen.getByTestId('rollout-schedule-form');
const stageBoxes = () => within(form()).getAllByTestId('rollout-stage-fields');
const guardrailBoxes = () => within(form()).queryAllByTestId('rollout-guardrail-fields');
const options = (box: HTMLElement) =>
  within(within(box).getByTestId('rollout-stage-trigger-input'))
    .getAllByRole('option')
    .map((o) => (o as HTMLOptionElement).value);

function fillStage(i: number, values: { name?: string; target?: string; trigger?: string }) {
  const box = stageBoxes()[i];
  if (values.name !== undefined) change(within(box).getByTestId('rollout-stage-name-input'), values.name);
  if (values.target !== undefined) change(within(box).getByTestId('rollout-stage-target-input'), values.target);
  if (values.trigger !== undefined) change(within(box).getByTestId('rollout-stage-trigger-input'), values.trigger);
}

function fillGuardrail(i: number, values: { name?: string; event?: string; threshold?: string; users?: string }) {
  const box = guardrailBoxes()[i];
  if (values.name !== undefined) change(within(box).getByTestId('rollout-guardrail-name'), values.name);
  if (values.event !== undefined) change(within(box).getByTestId('rollout-guardrail-event'), values.event);
  if (values.threshold !== undefined) change(within(box).getByTestId('rollout-guardrail-threshold'), values.threshold);
  if (values.users !== undefined) change(within(box).getByTestId('rollout-guardrail-min-users'), values.users);
}

async function openCreate() {
  install({ schedules: [] }, [
    { method: 'POST', path: '/api/v1/rollout-schedules/', handler: () => schedule() },
  ]);
  await renderPage();
  fireEvent.click(screen.getByTestId('rollout-schedule-create'));
  change(screen.getByTestId('rollout-schedule-name-input'), 'Gradual rollout');
  fillStage(0, { name: 'Canary', target: '10' });
}

async function openEdit(stored: RolloutSchedule, extra: Route[] = []) {
  const state = { schedules: [stored] };
  install(state, extra);
  await renderPage();
  fireEvent.click(screen.getByTestId('rollout-schedule-edit'));
  return state;
}

beforeEach(() => {
  mockedApiFetch.mockReset();
  signIn('DEVELOPER');
});

it('the fixture is what the API answers', () => {
  // `reading` is a free-form object in the snapshot (`additionalProperties: true`),
  // which openapiShape reads as closed: its keys are pinned by the backend's
  // exact-keys test, so it is checked here as null and its keys below.
  const guardrails = (SCHEDULE.guardrails as Array<Record<string, unknown>>).map((g) => ({ ...g, reading: null }));
  expect(shapeErrors('RolloutScheduleResponse', { ...SCHEDULE, guardrails })).toEqual([]);
  const reading = SCHEDULE.guardrails[0].reading as Record<string, unknown>;
  expect(Object.keys(reading).sort()).toEqual([
    'control_largest_user_share',
    'control_mean',
    'control_users',
    'margin',
    'newest_event_at',
    'treatments',
  ]);
  expect(Object.keys((reading.treatments as Record<string, unknown>[])[0]).sort()).toEqual([
    'breached',
    'difference',
    'largest_user_share',
    'lower',
    'mean',
    'relative_difference_percent',
    'upper',
    'users',
    'variant_name',
  ]);
});

describe('creating a schedule with guardrails', () => {
  it('sends the guardrails with the stages in one POST: all seven settings, a RolloutScheduleCreate', async () => {
    await openCreate();
    const fieldset = screen.getByTestId('rollout-guardrails-fieldset');
    expect(within(fieldset).getByText('Guardrails (beta)').tagName).toBe('LEGEND');
    fireEvent.click(screen.getByTestId('rollout-guardrail-add'));
    fillGuardrail(0, { name: 'Checkout', event: 'purchase', threshold: '2.5' });
    fireEvent.click(within(guardrailBoxes()[0]).getByTestId('rollout-guardrail-roll_back'));
    fireEvent.click(screen.getByTestId('rollout-guardrail-add'));
    fillGuardrail(1, { name: 'Errors seen', event: 'error_seen', threshold: '0', users: '250' });
    fireEvent.click(within(guardrailBoxes()[1]).getByTestId('rollout-guardrail-lower-is-better'));
    fireEvent.click(screen.getByTestId('rollout-stage-add'));
    fillStage(1, { name: 'Half', target: '50', trigger: 'metric_based' });
    fireEvent.click(screen.getByTestId('rollout-schedule-submit'));
    await waitFor(() => expect(writes()).toHaveLength(1));
    const [method, path, body] = writes()[0];
    expect([method, path]).toEqual(['POST', '/api/v1/rollout-schedules/']);
    const sent = body as { guardrails: Record<string, unknown>[]; stages: Record<string, unknown>[] };
    expect(sent.guardrails).toStrictEqual([
      {
        name: 'Checkout',
        event_name: 'purchase',
        metric_type: 'conversion',
        lower_is_better: false,
        max_harm_percent: 2.5,
        action: 'roll_back',
        min_users: 1000,
      },
      {
        name: 'Errors seen',
        event_name: 'error_seen',
        metric_type: 'conversion',
        lower_is_better: true,
        max_harm_percent: 0,
        action: 'alert',
        min_users: 250,
      },
    ]);
    expect(sent.stages[1]).toStrictEqual({ name: 'Half', stage_order: 2, target_percentage: 50, trigger_type: 'metric_based' });
    expect(shapeErrors('RolloutScheduleCreate', body)).toEqual([]);
  });

  it('each guardrail is a group named "Guardrail N", as each stage is "Stage N"', async () => {
    await openCreate();
    fireEvent.click(screen.getByTestId('rollout-guardrail-add'));
    fireEvent.click(screen.getByTestId('rollout-guardrail-add'));
    const first = screen.getByRole('group', { name: 'Guardrail 1' });
    const second = screen.getByRole('group', { name: 'Guardrail 2' });
    expect([first, second]).toEqual(guardrailBoxes());
    expect(within(second).getByLabelText('Name')).toBe(within(guardrailBoxes()[1]).getByTestId('rollout-guardrail-name'));
  });

  it('a new guardrail starts with Alert only, 1000 users and a blank threshold', async () => {
    await openCreate();
    fireEvent.click(screen.getByTestId('rollout-guardrail-add'));
    const box = guardrailBoxes()[0];
    expect(within(box).getByTestId('rollout-guardrail-alert')).toBeChecked();
    expect(within(box).getByTestId('rollout-guardrail-roll_back')).not.toBeChecked();
    expect(within(box).getByTestId('rollout-guardrail-min-users')).toHaveValue('1000');
    expect(within(box).getByTestId('rollout-guardrail-threshold')).toHaveValue('');
  });

  it('with no guardrail, no guardrails key is sent', async () => {
    await openCreate();
    fireEvent.click(screen.getByTestId('rollout-schedule-submit'));
    await waitFor(() => expect(writes()).toHaveLength(1));
    expect(writes()[0][2]).not.toHaveProperty('guardrails');
  });

  it.each([
    ['a blank name', { name: '', event: 'purchase', threshold: '2' }, 'rollout-guardrail-name', 'Give the guardrail a name.'],
    ['a name with <', { name: 'a<b', event: 'purchase', threshold: '2' }, 'rollout-guardrail-name', 'Use a name without < > & or control characters.'],
    ['a blank event', { name: 'A', event: ' ', threshold: '2' }, 'rollout-guardrail-event', 'Enter the event a user converts with.'],
    ['a threshold of 100.5', { name: 'A', event: 'e', threshold: '100.5' }, 'rollout-guardrail-threshold', THRESHOLD_REFUSAL],
    ['a threshold of .5', { name: 'A', event: 'e', threshold: '.5' }, 'rollout-guardrail-threshold', THRESHOLD_REFUSAL],
    ['99 users', { name: 'A', event: 'e', threshold: '2', users: '99' }, 'rollout-guardrail-min-users', 'Enter a whole number from 100 to 1,000,000.'],
  ])('refuses %s before sending, focusing the field', async (_l, values, testId, sentence) => {
    await openCreate();
    fireEvent.click(screen.getByTestId('rollout-guardrail-add'));
    fillGuardrail(0, values);
    fireEvent.click(screen.getByTestId('rollout-schedule-submit'));
    expect(screen.getByTestId('rollout-schedule-form-error')).toHaveTextContent(sentence);
    const field = within(guardrailBoxes()[0]).getByTestId(testId);
    expect(field).toHaveFocus();
    expect(field).toHaveAttribute('aria-invalid', 'true');
    expect(writes()).toEqual([]);
  });

  it('two guardrails with one name are refused', async () => {
    await openCreate();
    fireEvent.click(screen.getByTestId('rollout-guardrail-add'));
    fireEvent.click(screen.getByTestId('rollout-guardrail-add'));
    fillGuardrail(0, { name: 'Checkout', event: 'a', threshold: '1' });
    fillGuardrail(1, { name: ' Checkout ', event: 'b', threshold: '1' });
    fireEvent.click(screen.getByTestId('rollout-schedule-submit'));
    expect(screen.getByTestId('rollout-schedule-form-error')).toHaveTextContent('Each guardrail of a schedule needs its own name.');
    expect(writes()).toEqual([]);
  });

  it('at 10 guardrails, + Add guardrail is disabled and says why', async () => {
    await openCreate();
    for (let i = 0; i < 10; i += 1) fireEvent.click(screen.getByTestId('rollout-guardrail-add'));
    const add = screen.getByTestId('rollout-guardrail-add');
    expect(add).toBeDisabled();
    expect(document.getElementById(add.getAttribute('aria-describedby') ?? '')).toHaveTextContent(
      'A rollout schedule takes at most 10 guardrails.',
    );
  });

  it('a 422 says the schedule, guardrails included, was not accepted, and shows nothing the server sent', async () => {
    install({ schedules: [] }, [
      {
        method: 'POST',
        path: '/api/v1/rollout-schedules/',
        handler: () => {
          throw apiError(422, PLANTED);
        },
      },
    ]);
    await renderPage();
    fireEvent.click(screen.getByTestId('rollout-schedule-create'));
    change(screen.getByTestId('rollout-schedule-name-input'), 'Gradual rollout');
    fillStage(0, { name: 'Canary', target: '10' });
    fireEvent.click(screen.getByTestId('rollout-schedule-submit'));
    const error = await screen.findByTestId('rollout-schedule-action-error');
    expect(error).toHaveTextContent(SCHEDULE_NOT_ACCEPTED);
    expect(document.body.textContent).not.toContain(PLANTED);
  });
});

describe('the metric-based option', () => {
  it('is absent with no guardrail, and at stage 1 whatever the guardrails', async () => {
    await openCreate();
    fireEvent.click(screen.getByTestId('rollout-stage-add'));
    expect(options(stageBoxes()[0])).toEqual(['manual', 'time_based']);
    expect(options(stageBoxes()[1])).toEqual(['manual', 'time_based']);
    fireEvent.click(screen.getByTestId('rollout-guardrail-add'));
    expect(options(stageBoxes()[0])).toEqual(['manual', 'time_based']);
    expect(options(stageBoxes()[1])).toEqual(['manual', 'time_based', 'metric_based']);
    const option = within(within(stageBoxes()[1]).getByTestId('rollout-stage-trigger-input')).getByRole('option', {
      name: METRIC_TRIGGER_OPTION.label,
    });
    expect(option).toHaveTextContent('When its guardrails show no breach (metric-based)');
  });

  it('the create refuses a metric-based stage once its guardrail is removed, nothing sent', async () => {
    await openCreate();
    fireEvent.click(screen.getByTestId('rollout-guardrail-add'));
    fireEvent.click(screen.getByTestId('rollout-stage-add'));
    fillStage(1, { name: 'Half', target: '50', trigger: 'metric_based' });
    fireEvent.click(screen.getByTestId('rollout-guardrail-remove'));
    // The stage keeps showing what it holds.
    expect(options(stageBoxes()[1])).toEqual(['manual', 'time_based', 'metric_based']);
    fireEvent.click(screen.getByTestId('rollout-schedule-submit'));
    expect(screen.getByTestId('rollout-schedule-form-error')).toHaveTextContent(METRIC_STAGE_NEEDS_GUARDRAIL);
    expect(within(stageBoxes()[1]).getByTestId('rollout-stage-trigger-input')).toHaveFocus();
    expect(writes()).toEqual([]);
  });

  it('the create refuses a metric-based first stage (after stage 1 is removed), nothing sent', async () => {
    await openCreate();
    fireEvent.click(screen.getByTestId('rollout-guardrail-add'));
    fillGuardrail(0, { name: 'Checkout', event: 'purchase', threshold: '2' });
    fireEvent.click(screen.getByTestId('rollout-stage-add'));
    fillStage(1, { name: 'Half', target: '50', trigger: 'metric_based' });
    fireEvent.click(within(stageBoxes()[0]).getByTestId('rollout-stage-remove'));
    fireEvent.click(screen.getByTestId('rollout-schedule-submit'));
    expect(screen.getByTestId('rollout-schedule-form-error')).toHaveTextContent(METRIC_STAGE_FIRST);
    expect(writes()).toEqual([]);
  });

  it('in Edit stages, is offered only with a saved guardrail, never on stage 1', async () => {
    await openEdit(schedule({ stages: [stage('s-1', 1), stage('s-2', 2)] }));
    expect(options(stageBoxes()[0])).toEqual(['manual', 'time_based']);
    expect(options(stageBoxes()[1])).toEqual(['manual', 'time_based', 'metric_based']);
  });

  it('in Edit stages, a guardrail typed but not saved does not offer it', async () => {
    await openEdit(schedule({ guardrails: [], stages: [stage('s-1', 1), stage('s-2', 2)] }));
    fireEvent.click(screen.getByTestId('rollout-guardrail-add'));
    fillGuardrail(0, { name: 'Checkout', event: 'purchase', threshold: '2' });
    expect(options(stageBoxes()[1])).toEqual(['manual', 'time_based']);
  });

  it('a new stage on a schedule with no stage is stage 1: no option', async () => {
    await openEdit(schedule({ stages: [] }));
    fireEvent.click(screen.getByTestId('rollout-stage-add'));
    const box = within(form()).getByTestId('rollout-stage-new');
    expect(options(box)).toEqual(['manual', 'time_based']);
  });

  it('a new stage after the first, with a saved guardrail, offers it and is sent', async () => {
    const state = await openEdit(schedule({ stages: [stage('s-1', 1)] }), [
      { method: 'POST', path: '/api/v1/rollout-schedules/sched-1/stages', handler: () => stage('s-9', 2) },
    ]);
    fireEvent.click(screen.getByTestId('rollout-stage-add'));
    const box = within(form()).getByTestId('rollout-stage-new');
    expect(options(box)).toEqual(['manual', 'time_based', 'metric_based']);
    change(within(box).getByTestId('rollout-stage-name-input'), 'Half');
    change(within(box).getByTestId('rollout-stage-target-input'), '50');
    change(within(box).getByTestId('rollout-stage-trigger-input'), 'metric_based');
    fireEvent.click(screen.getByTestId('rollout-stage-add-save'));
    await waitFor(() => expect(writes()).toHaveLength(1));
    expect(writes()[0][2]).toStrictEqual({ name: 'Half', stage_order: 2, target_percentage: 50, trigger_type: 'metric_based' });
    expect(shapeErrors('RolloutStageCreate', writes()[0][2])).toEqual([]);
    expect(state.schedules).toHaveLength(1);
  });
});

describe('editing stages next to metric-based ones', () => {
  it('a pending metric-based stage edited by name keeps its trigger: only the name is sent', async () => {
    await openEdit(schedule(), [
      { method: 'PUT', path: '/api/v1/rollout-schedules/stages/s-2', handler: () => BASE.stages[1] },
    ]);
    const box = stageBoxes()[1];
    expect(within(box).getByTestId('rollout-stage-trigger-input')).toHaveValue('metric_based');
    change(within(box).getByTestId('rollout-stage-name-input'), 'Half of users');
    fireEvent.click(within(box).getByTestId('rollout-stage-save'));
    await waitFor(() => expect(writes()).toHaveLength(1));
    expect(writes()[0]).toEqual(['PUT', '/api/v1/rollout-schedules/stages/s-2', { name: 'Half of users' }]);
  });

  it('the way past a held metric-based stage: paused, it is changed to manual; active again, Start stage is offered', async () => {
    const held = schedule({
      status: 'paused',
      stages: [stage('s-1', 1, { status: 'completed' }), stage('s-2', 2, { trigger_type: 'metric_based', name: 'Half' })],
    });
    await openEdit(held, [
      { method: 'PUT', path: '/api/v1/rollout-schedules/stages/s-2', handler: () => held.stages[1] },
    ]);
    const box = stageBoxes()[0];
    change(within(box).getByTestId('rollout-stage-trigger-input'), 'manual');
    fireEvent.click(within(box).getByTestId('rollout-stage-save'));
    await waitFor(() => expect(writes()).toHaveLength(1));
    expect(writes()[0]).toEqual(['PUT', '/api/v1/rollout-schedules/stages/s-2', { trigger_type: 'manual' }]);
    cleanupPage();
    install({
      schedules: [
        schedule({
          status: 'active',
          stages: [stage('s-1', 1, { status: 'completed' }), stage('s-2', 2, { trigger_type: 'manual', name: 'Half' })],
        }),
      ],
    });
    await renderPage();
    expect(screen.getByTestId('rollout-stage-start')).toHaveAccessibleName('Start stage 2 (Half)');
  });

  it('a time-based stage with a start time changed to metric-based clears the start time', () => {
    const stored = stage('s-2', 2, { trigger_type: 'time_based', start_date: '2030-01-01T00:00:00' });
    expect(stageChanges(stored, { name: stored.name, target: '20', trigger: 'metric_based', start: '2030-01-01T00:00' })).toEqual({
      trigger_type: 'metric_based',
      start_date: null,
    });
  });

  it('removing stage 1 when stage 2 is metric-based is refused, and no DELETE is sent', async () => {
    await openEdit(schedule(), [
      { method: 'DELETE', path: '/api/v1/rollout-schedules/stages/s-1', handler: () => undefined },
    ]);
    fireEvent.click(within(stageBoxes()[0]).getByTestId('rollout-stage-remove'));
    expect(screen.getByTestId('rollout-schedule-form-error')).toHaveTextContent(METRIC_STAGE_FIRST);
    expect(writes()).toEqual([]);
  });

  it('with no saved guardrail, stage 2 offers two triggers: manual and time-based', async () => {
    await openEdit(schedule({ guardrails: [], stages: [stage('s-1', 1), stage('s-2', 2)] }));
    // Offered only as the stored stage holds it: here it is not, so the select has two options.
    expect(options(stageBoxes()[1])).toEqual(['manual', 'time_based']);
  });

  /**
   * Edit stages open on a draft with one saved guardrail, whose `PUT` answers
   * with none: once the guardrails are emptied and saved while a stage's
   * change to metric-based waits unsaved, the stored list that stage is
   * checked against is empty.
   */
  async function openWithOneGuardrail(stages: RolloutStage[], extra: Route[]) {
    const state = { schedules: [schedule({ guardrails: [guardrail()], stages })] };
    install(state, [
      {
        method: 'PUT',
        path: '/api/v1/rollout-schedules/sched-1',
        handler: () => {
          state.schedules = [schedule({ guardrails: [], stages })];
          return state.schedules[0];
        },
      },
      ...extra,
    ]);
    await renderPage();
    fireEvent.click(screen.getByTestId('rollout-schedule-edit'));
    return state;
  }

  async function emptyAndSaveGuardrails() {
    fireEvent.click(screen.getByTestId('rollout-guardrail-remove'));
    fireEvent.click(screen.getByTestId('rollout-guardrails-save'));
    await waitFor(() => expect(writes()).toEqual([['PUT', '/api/v1/rollout-schedules/sched-1', { guardrails: [] }]]));
    await waitFor(() => expect(guardrailBoxes()).toHaveLength(0));
  }

  it('a stage changed to metric-based, saved once the guardrails were emptied and saved, is refused, nothing sent', async () => {
    await openWithOneGuardrail(
      [stage('s-1', 1), stage('s-2', 2)],
      [{ method: 'PUT', path: '/api/v1/rollout-schedules/stages/s-2', handler: () => stage('s-2', 2) }],
    );
    change(within(stageBoxes()[1]).getByTestId('rollout-stage-trigger-input'), 'metric_based');
    await emptyAndSaveGuardrails();
    fireEvent.click(within(stageBoxes()[1]).getByTestId('rollout-stage-save'));
    expect(screen.getByTestId('rollout-schedule-form-error')).toHaveTextContent(METRIC_STAGE_NEEDS_GUARDRAIL);
    expect(within(stageBoxes()[1]).getByTestId('rollout-stage-trigger-input')).toHaveFocus();
    expect(writes()).toHaveLength(1);
  });

  it('a new metric-based stage, added once the guardrails were emptied and saved, is refused, nothing sent', async () => {
    await openWithOneGuardrail(
      [stage('s-1', 1)],
      [{ method: 'POST', path: '/api/v1/rollout-schedules/sched-1/stages', handler: () => stage('s-9', 2) }],
    );
    fireEvent.click(screen.getByTestId('rollout-stage-add'));
    const box = within(form()).getByTestId('rollout-stage-new');
    change(within(box).getByTestId('rollout-stage-name-input'), 'Half');
    change(within(box).getByTestId('rollout-stage-target-input'), '50');
    change(within(box).getByTestId('rollout-stage-trigger-input'), 'metric_based');
    await emptyAndSaveGuardrails();
    fireEvent.click(screen.getByTestId('rollout-stage-add-save'));
    expect(screen.getByTestId('rollout-schedule-form-error')).toHaveTextContent(METRIC_STAGE_NEEDS_GUARDRAIL);
    expect(within(within(form()).getByTestId('rollout-stage-new')).getByTestId('rollout-stage-trigger-input')).toHaveFocus();
    expect(writes()).toHaveLength(1);
  });
});

describe('Save guardrails', () => {
  const PUT = (handler: Route['handler']) => [{ method: 'PUT', path: '/api/v1/rollout-schedules/sched-1', handler }];

  it('is offered on a draft and on a paused schedule, never on an active one', async () => {
    await openEdit(schedule({ status: 'draft' }));
    expect(screen.getByTestId('rollout-guardrails-save')).toBeInTheDocument();
    expect(screen.getByTestId('rollout-guardrails-note')).toHaveTextContent(SAVE_GUARDRAILS_NOTE);
  });

  it('a paused schedule offers it too', async () => {
    await openEdit(schedule({ status: 'paused' }));
    expect(screen.getByTestId('rollout-guardrails-save')).toBeInTheDocument();
  });

  it('an active schedule has no guardrail fieldset', async () => {
    install({ schedules: [schedule({ status: 'active' })] });
    await renderPage();
    expect(screen.queryByTestId('rollout-schedule-edit')).toBeNull();
    expect(screen.queryByTestId('rollout-guardrails-fieldset')).toBeNull();
    expect(screen.getByTestId('rollout-guardrails-view')).toBeInTheDocument();
  });

  it('an unchanged save sends every guardrail, the stored numbers as stored: exactly {guardrails}', async () => {
    await openEdit(schedule(), PUT(() => schedule()));
    fireEvent.click(screen.getByTestId('rollout-guardrails-save'));
    await waitFor(() => expect(writes()).toHaveLength(1));
    const [method, path, body] = writes()[0];
    expect([method, path]).toEqual(['PUT', '/api/v1/rollout-schedules/sched-1']);
    expect(Object.keys(body as object)).toEqual(['guardrails']);
    expect((body as { guardrails: unknown[] }).guardrails).toStrictEqual([
      {
        name: 'Checkout',
        event_name: 'purchase',
        metric_type: 'conversion',
        lower_is_better: false,
        max_harm_percent: 2,
        action: 'roll_back',
        min_users: 1000,
      },
      {
        name: 'Signups',
        event_name: 'signup',
        metric_type: 'conversion',
        lower_is_better: false,
        max_harm_percent: 0.12345,
        action: 'alert',
        min_users: 1000,
      },
    ]);
    expect(shapeErrors('RolloutScheduleUpdate', body)).toEqual([]);
  });

  it('one changed guardrail still sends them all', async () => {
    await openEdit(schedule(), PUT(() => schedule()));
    fillGuardrail(1, { threshold: '3' });
    fireEvent.click(screen.getByTestId('rollout-guardrails-save'));
    await waitFor(() => expect(writes()).toHaveLength(1));
    const sent = (writes()[0][2] as { guardrails: Array<Record<string, unknown>> }).guardrails;
    expect(sent.map((g) => [g.name, g.max_harm_percent])).toEqual([
      ['Checkout', 2],
      ['Signups', 3],
    ]);
  });

  it('removing the last guardrail while a stage is metric-based is refused, nothing sent', async () => {
    await openEdit(schedule({ guardrails: [guardrail()] }), PUT(() => schedule()));
    fireEvent.click(screen.getByTestId('rollout-guardrail-remove'));
    fireEvent.click(screen.getByTestId('rollout-guardrails-save'));
    expect(screen.getByTestId('rollout-schedule-form-error')).toHaveTextContent(METRIC_STAGE_NEEDS_GUARDRAIL);
    expect(screen.getByTestId('rollout-guardrail-add')).toHaveFocus();
    expect(writes()).toEqual([]);
  });

  it('removing every guardrail with no metric-based stage sends {guardrails: []}', async () => {
    await openEdit(schedule({ guardrails: [guardrail()], stages: [stage('s-1', 1)] }), PUT(() => schedule()));
    fireEvent.click(screen.getByTestId('rollout-guardrail-remove'));
    fireEvent.click(screen.getByTestId('rollout-guardrails-save'));
    await waitFor(() => expect(writes()).toHaveLength(1));
    expect(writes()[0][2]).toStrictEqual({ guardrails: [] });
  });

  it('the two sentences, word for word', () => {
    expect(GUARDRAILS_NEED_PAUSE).toBe('Pause the schedule to change its guardrails.');
    expect(GUARDRAILS_NOT_ACCEPTED).toBe(
      "The guardrails were not accepted. Check each one's name, event name, threshold (0 to 100) and users (100 to 1,000,000).",
    );
  });

  it.each([
    [400, 'Pause the schedule to change its guardrails.'],
    [422, "The guardrails were not accepted. Check each one's name, event name, threshold (0 to 100) and users (100 to 1,000,000)."],
  ])('a %i says a fixed sentence and nothing the server sent', async (status, sentence) => {
    await openEdit(
      schedule(),
      PUT(() => {
        throw apiError(status, PLANTED);
      }),
    );
    fireEvent.click(screen.getByTestId('rollout-guardrails-save'));
    expect(await screen.findByTestId('rollout-schedule-action-error')).toHaveTextContent(sentence);
    expect(document.body.textContent).not.toContain(PLANTED);
  });

  it('asks first when a stored guardrail has acted, and sends only on Save guardrails there', async () => {
    const acted = schedule({
      status: 'paused',
      guardrails: [guardrail({ state: 'breached', reason: null, acted_at: '2026-12-01T09:15:01', action_result: 'rolled_back' })],
    });
    await openEdit(acted, PUT(() => acted));
    fireEvent.click(screen.getByTestId('rollout-guardrails-save'));
    const confirm = screen.getByTestId('rollout-guardrails-confirm');
    expect(confirm).toHaveTextContent(REARM_CONFIRM);
    expect(writes()).toEqual([]);
    fireEvent.click(screen.getByTestId('rollout-guardrails-confirm-no'));
    expect(screen.queryByTestId('rollout-guardrails-confirm')).toBeNull();
    expect(writes()).toEqual([]);
    fireEvent.click(screen.getByTestId('rollout-guardrails-save'));
    fireEvent.click(screen.getByTestId('rollout-guardrails-confirm-yes'));
    await waitFor(() => expect(writes()).toHaveLength(1));
    expect(Object.keys(writes()[0][2] as object)).toEqual(['guardrails']);
  });
});

describe('Activate and Resume refused for a metric-based stage', () => {
  it.each([
    ['draft', 'rollout-schedule-activate'],
    ['paused', 'rollout-schedule-resume'],
  ] as const)('a %s schedule: the 422 has its own sentence', async (status, button) => {
    install({ schedules: [schedule({ status })] }, [
      {
        method: 'POST',
        path: '/api/v1/rollout-schedules/sched-1/activate',
        handler: () => {
          throw apiError(422, PLANTED);
        },
      },
    ]);
    await renderPage();
    fireEvent.click(screen.getByTestId(button));
    fireEvent.click(screen.getByTestId('rollout-schedule-confirm-yes'));
    expect(await screen.findByTestId('rollout-schedule-action-error')).toHaveTextContent(SCHEDULE_NOT_STARTED);
    expect(document.body.textContent).not.toContain(PLANTED);
  });
});

describe('what counts, under the action choice', () => {
  it('the sentences are there and the action group is described by them', async () => {
    await openCreate();
    fireEvent.click(screen.getByTestId('rollout-guardrail-add'));
    const group = within(guardrailBoxes()[0]).getByRole('group', { name: ACTION_LEGEND });
    const ids = (group.getAttribute('aria-describedby') ?? '').split(' ');
    expect(ids.map((id) => document.getElementById(id)?.textContent)).toContain(ROLLOUT_WHAT_COUNTS);
    expect(ROLLOUT_WHAT_COUNTS).toBe(
      'A guardrail counts the evaluations and events of every production key, browser and mobile keys included. ' +
        'It does not replace the error-rate check. ' +
        "“Alert and roll back” rolls the flag back to its safety configuration's rollback percentage (0% by default, " +
        'which turns the flag off) and pauses the schedule, once, while automatic rollbacks are on (Admin → Safety); ' +
        'while they are off it pauses the schedule and keeps the flag.',
    );
    expect(within(group).getAllByRole('radio').map((r) => (r as HTMLInputElement).value)).toEqual(['alert', 'roll_back']);
  });
});

describe('the schedule view', () => {
  it('lists each guardrail with its settings and its state in words', async () => {
    install({ schedules: [schedule()] });
    await renderPage();
    const view = screen.getByTestId('rollout-guardrails-view');
    const items = within(view).getAllByTestId('rollout-guardrail');
    expect(items).toHaveLength(2);
    expect(within(items[0]).getByTestId('rollout-guardrail-line')).toHaveTextContent(
      'Event purchase: Alert and roll back when more than 2% worse with the flag on than off; 1,000 users per group first.',
    );
    expect(within(items[0]).getByTestId('guardrail-state')).toHaveTextContent(
      'Not measured: 312 of 1,000 users in each group so far.',
    );
    expect(within(items[1]).getByTestId('guardrail-state')).toHaveTextContent(
      'Not measured: checked once the schedule is active, every 15 minutes by default.',
    );
  });

  it.each<[string, Partial<RolloutGuardrail>, string]>([
    ['not checked yet, active', { state: 'not_measured', reason: 'not_checked_yet', reading: null }, 'Not measured: the first check runs within 15 minutes.'],
    [
      'evaluated in the app',
      { state: 'not_measured', reason: 'evaluated_locally', reading: null },
      'Not measured: This flag is evaluated in your app (local evaluation or a relay), which reports counts without user ids, so users with and without it cannot be compared.',
    ],
    ['no breach', { state: 'no_breach', reason: null }, 'No breach so far: not worse than the threshold at 312 users per group.'],
    [
      'breached',
      {
        state: 'breached',
        reason: null,
        reading: {
          control_users: 5000,
          control_mean: 0.05,
          treatments: [{ variant_name: 'on', users: 5200, difference: -0.002, relative_difference_percent: -4, breached: true }],
        },
      },
      'Breached: 4% lower with the flag on than off (threshold 2%).',
    ],
  ])('an active schedule, %s', async (_l, g, words) => {
    install({ schedules: [schedule({ status: 'active', guardrails: [guardrail(g)] })] });
    await renderPage();
    expect(within(screen.getByTestId('rollout-guardrails-view')).getByTestId('guardrail-state')).toHaveTextContent(words);
  });

  it.each(Object.entries(ROLLOUT_ACTED_LINES))('acted, %s: its own line', async (result, line) => {
    install({
      schedules: [
        schedule({
          status: 'paused',
          guardrails: [guardrail({ state: 'breached', reason: null, acted_at: '2026-12-01T09:15:01', action_result: result })],
        }),
      ],
    });
    await renderPage();
    const acted = within(screen.getByTestId('rollout-guardrails-view')).getByTestId('guardrail-acted');
    expect(acted).toHaveTextContent(line);
    if (result === 'failed') expect(acted.textContent).not.toMatch(/rolled the flag back|paused the schedule/);
  });

  it('a metric-based stage says what it waits for', async () => {
    install({ schedules: [schedule()] });
    await renderPage();
    const stages = within(screen.getByTestId('rollout-stages')).getAllByTestId('rollout-stage');
    expect(within(stages[0]).queryByTestId('rollout-stage-waits')).toBeNull();
    expect(within(stages[1]).getByTestId('rollout-stage-waits')).toHaveTextContent(
      'Waits for its guardrails: Checkout, not measured (312 of 1,000 users in each group so far); Signups, not measured (checked once the schedule is active, every 15 minutes by default).',
    );
  });
});

describe('who sees what (non-superusers)', () => {
  it.each(['ADMIN', 'DEVELOPER'])('%s gets the guardrail fields in the edit form', async (role) => {
    signIn(role);
    await openEdit(schedule());
    expect(screen.getByTestId('rollout-guardrails-fieldset')).toBeInTheDocument();
  });

  it.each(['ANALYST', 'VIEWER'])('%s sees the guardrails and their states, no control, and nothing is sent', async (role) => {
    signIn(role);
    install({ schedules: [schedule()] });
    await renderPage();
    expect(within(screen.getByTestId('rollout-guardrails-view')).getAllByTestId('guardrail-state')).toHaveLength(2);
    expect(screen.getByTestId('rollout-stage-waits')).toBeInTheDocument();
    expect(screen.queryByTestId('rollout-schedule-edit')).toBeNull();
    expect(screen.queryByTestId('rollout-guardrails-fieldset')).toBeNull();
    for (const el of Array.from(screen.getByTestId('rollout-schedule-section').querySelectorAll('button'))) {
      fireEvent.click(el);
    }
    expect(writes()).toEqual([]);
  });
});

describe('accessibility (axe-core in jsdom; colour contrast is not computable here)', () => {
  const axeOptions: axe.RunOptions = { rules: { 'color-contrast': { enabled: false } } };

  const section = () => screen.getByTestId('rollout-schedule-section');

  it('the create form with two guardrails and a metric-based stage, a refusal shown', async () => {
    await openCreate();
    fireEvent.click(screen.getByTestId('rollout-guardrail-add'));
    fireEvent.click(screen.getByTestId('rollout-guardrail-add'));
    fillGuardrail(0, { name: 'Checkout', event: 'purchase', threshold: '2' });
    fireEvent.click(screen.getByTestId('rollout-stage-add'));
    fillStage(1, { name: 'Half', target: '50', trigger: 'metric_based' });
    fireEvent.click(screen.getByTestId('rollout-schedule-submit'));
    expect(screen.getByTestId('rollout-schedule-form-error')).toBeInTheDocument();
    const result = await axe.run(section(), axeOptions);
    expect(result.violations.map((v) => v.id)).toStrictEqual([]);
  });

  it('each threshold, users box and name has its label', async () => {
    await openCreate();
    fireEvent.click(screen.getByTestId('rollout-guardrail-add'));
    const box = guardrailBoxes()[0];
    expect(within(box).getByLabelText('Name')).toBe(within(box).getByTestId('rollout-guardrail-name'));
    expect(within(box).getByLabelText('Event name')).toBe(within(box).getByTestId('rollout-guardrail-event'));
    expect(
      within(box).getByLabelText('Breached when it is more than this much worse with the flag on than off (%)'),
    ).toBe(within(box).getByTestId('rollout-guardrail-threshold'));
    expect(within(box).getByLabelText('Users each group needs first')).toBe(
      within(box).getByTestId('rollout-guardrail-min-users'),
    );
  });

  it('the edit form and the view, each state', async () => {
    await openEdit(
      schedule({
        status: 'paused',
        guardrails: [
          guardrail({ id: 'g-1' }),
          guardrail({ id: 'g-2', name: 'B', state: 'no_breach', reason: null }),
          guardrail({ id: 'g-3', name: 'C', state: 'breached', reason: null, acted_at: '2026-12-01T09:15:01', action_result: 'automatic_rollbacks_off' }),
        ],
      }),
    );
    const result = await axe.run(section(), axeOptions);
    expect(result.violations.map((v) => v.id)).toStrictEqual([]);
  });
});
