/**
 * The experiment page's "Sequential testing (beta)" (#2282): whether it is on
 * and its alpha, read by everyone, and set on a draft with
 * `PUT /api/v1/experiments/{id}`, which replaces a sent config whole.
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
import { SEQUENTIAL_ERROR_COPY } from '@/components/experiments/ExperimentSequentialSection';
import {
  ALPHA_HELP,
  ALPHA_LABEL,
  ALPHA_PROBLEM,
  SEQUENTIAL_DRAFT_LABEL,
  SEQUENTIAL_FIXED,
  SEQUENTIAL_HEADING,
  SEQUENTIAL_SAVE,
  SEQUENTIAL_SAVED,
  TAU_HELP,
  TAU_LABEL,
  TAU_PROBLEM,
} from '@/components/experiments/sequentialSettings';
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
  ],
  sequential_testing_enabled: false,
  sequential_testing_config: null,
};

const draft = (
  enabled: boolean,
  sequential_testing_config: Record<string, unknown> | null,
  overrides: Partial<Experiment> = {},
): Experiment => ({
  ...DRAFT,
  sequential_testing_enabled: enabled,
  sequential_testing_config,
  ...overrides,
});

/** A config as the API stores it: all five keys. */
const config = (alpha = 0.05, tau_squared = 0.001, method = 'msprt', spending_function = 'obrien_fleming', planned_looks = 10) => ({
  method,
  alpha,
  tau_squared,
  spending_function,
  planned_looks,
});

/** The Local proof's fixture: every key away from its default but alpha and tau². */
const STORED = config(0.05, 0.001, 'always_valid', 'pocock', 4);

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
const PLANTED = 'Traceback (most recent call last): PLANTED-sequential-2282';

type Put = (body: Record<string, unknown>, current: Experiment) => unknown;

/** What the route answers: the experiment with each sent field as sent (a sent config replaces the stored one). */
const replace: Put = (body, current) => ({ ...current, owner_name: undefined, ...body });

function install(current: Experiment, put: Put = replace) {
  mockedApiFetch.mockImplementation(
    routedApi([
      { path: PATH, handler: () => current },
      { path: '/api/v1/holdout', handler: () => null },
      { method: 'PUT', path: PATH, handler: (_p, o) => put(o.json as Record<string, unknown>, current) },
    ]) as unknown as typeof apiFetch,
  );
}

async function renderPage(current: Experiment = draft(false, null), put?: Put) {
  install(current, put);
  const view = render(<ExperimentDetailPage />);
  await screen.findByTestId('experiment-detail');
  return view;
}

const setValue = (testId: string, value: string) => fireEvent.change(screen.getByTestId(testId), { target: { value } });
const box = () => screen.getByTestId('sequential-settings-enabled') as HTMLInputElement;
const alpha = () => screen.getByTestId('sequential-settings-alpha');
const tau = () => screen.getByTestId('sequential-settings-tau-squared');
const saveButton = () => screen.getByTestId('sequential-settings-save');
const save = () => fireEvent.click(saveButton());
const puts = () => mockedApiFetch.mock.calls.filter(([, o]) => (o?.method ?? 'GET').toUpperCase() === 'PUT');
const writes = () => mockedApiFetch.mock.calls.filter(([, o]) => (o?.method ?? 'GET').toUpperCase() !== 'GET');

/** The n-th PUT's body, to the experiment's own path. */
function sent(n = 0): Record<string, unknown> {
  const [url, options] = puts()[n];
  expect(url).toBe(PATH);
  return options?.json as Record<string, unknown>;
}

async function saveAndWait() {
  save();
  await screen.findByTestId('sequential-settings-saved');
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

  it.each(offered)('%s sees the form on a draft, with the box and, while it is ticked, the two values', async (_name, user) => {
    signIn(user);
    await renderPage();
    const form = screen.getByTestId('experiment-sequential-settings');
    expect(form.tagName).toBe('FORM');
    expect(screen.queryByTestId('sequential-settings-view')).toBeNull();
    expect(within(form).getByLabelText(SEQUENTIAL_DRAFT_LABEL)).toBe(box());
    expect(box().checked).toBe(false);
    expect(screen.queryByTestId('sequential-settings-alpha')).toBeNull();
    fireEvent.click(box());
    expect(alpha()).toHaveProperty('value', '0.05');
    expect(tau()).toHaveProperty('value', '0.001');
    expect(writes()).toEqual([]);
  });

  it.each(refused)('%s loads the page, reads the setting, sees no form and sends nothing to the route', async (_name, user) => {
    signIn(user);
    await renderPage(draft(true, config(0.1)));
    expect(screen.getByRole('region', { name: SEQUENTIAL_HEADING })).toBe(
      screen.getByTestId('experiment-sequential-section'),
    );
    expect(screen.getByTestId('sequential-settings-view').textContent).toBe('On, alpha 0.1, tau² 0.001');
    expect(screen.queryByTestId('experiment-sequential-settings')).toBeNull();
    expect(screen.queryByTestId('sequential-settings-enabled')).toBeNull();
    expect(screen.queryByTestId('sequential-settings-save')).toBeNull();
    expect(puts()).toEqual([]);
    expect(writes()).toEqual([]);
  });

  it('a VIEWER whose permissions are still on their way sees the setting and no form; a grant then offers it', async () => {
    signIn(as('VIEWER'));
    mockEffective.mockReturnValue({ effective: undefined, loading: true });
    const view = await renderPage();
    expect(screen.getByTestId('sequential-settings-view').textContent).toBe('Off');
    expect(screen.queryByTestId('experiment-sequential-settings')).toBeNull();
    mockEffective.mockReturnValue({ effective: { experiment: ['read', 'update'] }, loading: false });
    view.rerender(<ExperimentDetailPage />);
    expect(screen.getByTestId('experiment-sequential-settings')).toBeInTheDocument();
    expect(writes()).toEqual([]);
  });

  it('an experiment that does not say whether it is on shows no section, as the header shows no row', async () => {
    await renderPage({ ...DRAFT, sequential_testing_enabled: undefined });
    expect(screen.queryByTestId('experiment-sequential-section')).toBeNull();
    expect(screen.queryByTestId('experiment-sequential-settings')).toBeNull();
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
      const view = await renderPage(draft(true, config(0.01), overrides));
      expect(screen.getByTestId('sequential-settings-view').textContent).toBe('On, alpha 0.01, tau² 0.001');
      expect(screen.getByTestId('sequential-settings-fixed').textContent).toBe(SEQUENTIAL_FIXED);
      expect(screen.queryByTestId('experiment-sequential-settings')).toBeNull();
      expect(puts()).toEqual([]);
      view.unmount();
    }
  });

  it('a draft says nothing about being fixed, and the sentence is the one CUPED and winsorization use', async () => {
    await renderPage();
    expect(screen.queryByTestId('sequential-settings-fixed')).toBeNull();
    expect(SEQUENTIAL_FIXED).toBe('Fixed once the experiment leaves draft. Clone it to use other settings.');
  });
});

describe('the read view', () => {
  beforeEach(() => signIn(as('ANALYST')));

  it.each([
    ['off', draft(false, config(0.1)), 'Off'],
    ['on with no config stored (the API uses its defaults)', draft(true, null), 'On, alpha 0.05, tau² 0.001'],
    ['on with alpha 0.1', draft(true, config(0.1)), 'On, alpha 0.1, tau² 0.001'],
    ['on with tau² 0.02: tau² is read too, so it can be read after the draft', draft(true, config(0.05, 0.02)), 'On, alpha 0.05, tau² 0.02'],
    [
      'on with a stored alpha the API would refuse (the analysis uses 0.05)',
      draft(true, { alpha: 0.5 }),
      'On, alpha 0.05, tau² 0.001',
    ],
  ])('%s', async (_case, experiment, text) => {
    await renderPage(experiment);
    expect(screen.getByTestId('sequential-settings-view').textContent).toBe(text);
  });
});

describe('the save body', () => {
  it('the box alone sends exactly {sequential_testing_enabled: false}, and the stored config is kept', async () => {
    await renderPage(draft(true, STORED));
    fireEvent.click(box());
    expect(screen.queryByTestId('sequential-settings-alpha')).toBeNull();
    await saveAndWait();
    expect(sent()).toStrictEqual({ sequential_testing_enabled: false });
  });

  it('alpha 0.01 alone sends the config whole: the stored method, spending function and planned looks kept', async () => {
    await renderPage(draft(true, STORED));
    setValue('sequential-settings-alpha', '0.01');
    await saveAndWait();
    const body = sent();
    expect(Object.keys(body)).toEqual(['sequential_testing_config']);
    const sentConfig = body.sequential_testing_config as Record<string, unknown>;
    expect(Object.keys(sentConfig)).toEqual(['method', 'alpha', 'tau_squared', 'spending_function', 'planned_looks']);
    expect(sentConfig).toStrictEqual({
      method: 'always_valid',
      alpha: 0.01,
      tau_squared: 0.001,
      spending_function: 'pocock',
      planned_looks: 4,
    });
  });

  it('tau² alone keeps alpha and the other three as stored', async () => {
    await renderPage(draft(true, STORED));
    setValue('sequential-settings-tau-squared', '0.02');
    await saveAndWait();
    expect(sent()).toStrictEqual({ sequential_testing_config: config(0.05, 0.02, 'always_valid', 'pocock', 4) });
  });

  it('turning it on with both values at their defaults sends the box only', async () => {
    await renderPage(draft(false, null));
    fireEvent.click(box());
    await saveAndWait();
    expect(sent()).toStrictEqual({ sequential_testing_enabled: true });
  });

  it('turning it on and changing alpha sends both; with nothing stored the API defaults go with it', async () => {
    await renderPage(draft(false, null));
    fireEvent.click(box());
    setValue('sequential-settings-alpha', '0.1');
    await saveAndWait();
    expect(sent()).toStrictEqual({ sequential_testing_enabled: true, sequential_testing_config: config(0.1) });
  });

  it('a value typed and then the box turned off sends the box only: hidden values are not sent', async () => {
    await renderPage(draft(true, STORED));
    setValue('sequential-settings-alpha', '0');
    fireEvent.click(box());
    await saveAndWait();
    expect(sent()).toStrictEqual({ sequential_testing_enabled: false });
  });

  it('Save is disabled until something changes, and again when it is changed back; "0.050" is no change', async () => {
    await renderPage(draft(true, config()));
    expect(saveButton()).toBeDisabled();
    expect(saveButton()).toHaveTextContent(SEQUENTIAL_SAVE);
    setValue('sequential-settings-alpha', '0.050');
    expect(saveButton()).toBeDisabled();
    setValue('sequential-settings-alpha', '0.1');
    expect(saveButton()).toBeEnabled();
    setValue('sequential-settings-alpha', '0.05');
    expect(saveButton()).toBeDisabled();
    fireEvent.click(box());
    expect(saveButton()).toBeEnabled();
    fireEvent.click(box());
    expect(saveButton()).toBeDisabled();
  });

  it("says it saved, shows the answer in the section and the header's row, and Save is disabled again", async () => {
    await renderPage(draft(false, null), (body, current) => ({
      ...current,
      ...body,
      sequential_testing_config: config(0.15),
    }));
    expect(screen.getByTestId('experiment-sequential')).toHaveTextContent('Off');
    fireEvent.click(box());
    setValue('sequential-settings-alpha', '0.1');
    await saveAndWait();
    expect(screen.getByTestId('sequential-settings-saved').textContent).toBe(SEQUENTIAL_SAVED);
    expect(screen.getByTestId('sequential-settings-saved')).toHaveAttribute('role', 'status');
    expect(alpha()).toHaveProperty('value', '0.15');
    expect(screen.getByTestId('experiment-sequential')).toHaveTextContent('On');
    expect(saveButton()).toBeDisabled();
    setValue('sequential-settings-alpha', '0.12');
    expect(screen.queryByTestId('sequential-settings-saved')).toBeNull();
  });

  it('shows Saving, disables Save and the fields, and a second click sends nothing', async () => {
    let release: () => void = () => undefined;
    await renderPage(draft(true, null), (body, current) =>
      new Promise((resolve) => {
        release = () => resolve(replace(body, current));
      }),
    );
    setValue('sequential-settings-alpha', '0.1');
    save();
    await waitFor(() => expect(saveButton()).toHaveTextContent('Saving…'));
    expect(saveButton()).toBeDisabled();
    expect(alpha()).toBeDisabled();
    expect(box()).toBeDisabled();
    save();
    expect(puts()).toHaveLength(1);
    await act(async () => {
      release();
    });
    await screen.findByTestId('sequential-settings-saved');
    expect(puts()).toHaveLength(1);
  });
});

describe('a value the API would refuse', () => {
  it.each(['0', '0.25', '-1', '', 'abc'])('an alpha of "%s" is refused at its field, and Save sends nothing', async (value) => {
    await renderPage(draft(true, config()));
    setValue('sequential-settings-alpha', value);
    expect(screen.getByTestId('sequential-settings-alpha-error').textContent).toBe(ALPHA_PROBLEM);
    expect(alpha()).toHaveAttribute('aria-invalid', 'true');
    expect(alpha()).toHaveAccessibleDescription(`${ALPHA_HELP} ${ALPHA_PROBLEM}`);
    save();
    expect(alpha()).toHaveFocus();
    expect(puts()).toEqual([]);
  });

  it.each(['0', '1.5', ''])('a tau² of "%s" is refused at its field, and Save sends nothing', async (value) => {
    await renderPage(draft(true, config()));
    setValue('sequential-settings-tau-squared', value);
    expect(screen.getByTestId('sequential-settings-tau-squared-error').textContent).toBe(TAU_PROBLEM);
    expect(tau()).toHaveAttribute('aria-invalid', 'true');
    expect(tau()).toHaveAccessibleDescription(`${TAU_HELP} ${TAU_PROBLEM}`);
    save();
    expect(tau()).toHaveFocus();
    expect(puts()).toEqual([]);
  });

  it('typing "0." on the way to "0.01" announces nothing, while the value it reads as is still refused at its field', async () => {
    await renderPage(draft(true, config()));
    const section = screen.getByTestId('experiment-sequential-section');
    setValue('sequential-settings-alpha', '0.');
    expect(within(section).queryAllByRole('alert')).toEqual([]);
    expect(screen.getByTestId('sequential-settings-alpha-error').textContent).toBe(ALPHA_PROBLEM);
    expect(alpha()).toHaveAttribute('aria-invalid', 'true');
    expect(alpha()).toHaveAccessibleDescription(`${ALPHA_HELP} ${ALPHA_PROBLEM}`);
    setValue('sequential-settings-alpha', '0.01');
    expect(screen.queryByTestId('sequential-settings-alpha-error')).toBeNull();
    expect(alpha()).not.toHaveAttribute('aria-invalid');
    expect(within(section).queryAllByRole('alert')).toEqual([]);
  });

  it('the bounds themselves are accepted: alpha 0.2 and tau² 1', async () => {
    await renderPage(draft(true, config()));
    setValue('sequential-settings-alpha', '0.2');
    setValue('sequential-settings-tau-squared', '1');
    expect(screen.queryByTestId('sequential-settings-alpha-error')).toBeNull();
    expect(screen.queryByTestId('sequential-settings-tau-squared-error')).toBeNull();
    await saveAndWait();
    expect(sent()).toStrictEqual({ sequential_testing_config: config(0.2, 1) });
  });
});

describe('a failed save', () => {
  const timedOut = () =>
    new ApiError({ status: 0, message: 'The request timed out.', detail: 'The request timed out.', timedOut: true, outcomeUnknown: true });
  const demoRefusal = () =>
    new ApiError({ status: 403, detail: { code: DEMO_READ_ONLY_CODE, message: 'This is a read-only demo.' } });

  it.each([
    ['no answer', () => apiError(0, PLANTED), UNREACHABLE],
    ['400', () => apiError(400, PLANTED), SEQUENTIAL_ERROR_COPY[400]],
    ['403', () => apiError(403, PLANTED), SEQUENTIAL_ERROR_COPY[403]],
    ['404', () => apiError(404, PLANTED), SEQUENTIAL_ERROR_COPY[404]],
    ['422 that names no field', () => apiError(422, PLANTED), SEQUENTIAL_ERROR_COPY[422]],
    ['500', () => apiError(500, PLANTED), SEQUENTIAL_ERROR_COPY.fallback],
    ['a time-out', timedOut, 'The request timed out.'],
    ['a read-only demo', demoRefusal, 'This is a read-only demo.'],
  ])('%s shows fixed copy, never the server detail', async (_case, fail, copy) => {
    await renderPage(draft(false, null), () => {
      throw fail();
    });
    fireEvent.click(box());
    save();
    const alert = await screen.findByTestId('sequential-settings-error');
    expect(alert.textContent).toBe(copy);
    expect(alert).toHaveAttribute('role', 'alert');
    expect(document.body.textContent).not.toContain('PLANTED');
    expect(screen.queryByTestId('sequential-settings-saved')).toBeNull();
    // What was chosen is kept, and Save is offered again.
    await waitFor(() => expect(saveButton()).toBeEnabled());
    expect(box().checked).toBe(true);
  });

  it('the fixed sentences, word for word', () => {
    expect(SEQUENTIAL_ERROR_COPY).toStrictEqual({
      400: 'This experiment is no longer a draft, so its sequential settings cannot be changed. Reload the page to see its status.',
      403: 'Changing an experiment needs permission to change experiments, which the ADMIN and DEVELOPER roles have.',
      404: 'This experiment no longer exists.',
      422: 'The settings were not accepted.',
      fallback: 'Could not save the sequential settings. Try again.',
    });
  });

  it.each([
    ['alpha', 'sequential-settings-alpha', ALPHA_PROBLEM, '0.1'],
    ['tau_squared', 'sequential-settings-tau-squared', TAU_PROBLEM, '0.01'],
  ])('a 422 at %s is said at that field', async (loc, field, words, retyped) => {
    await renderPage(draft(true, config()), () => {
      throw new ApiError({
        status: 422,
        detail: [{ loc: ['body', 'sequential_testing_config', loc], msg: PLANTED, type: 'value_error' }],
      });
    });
    setValue(field, '0.15');
    save();
    const error = await screen.findByTestId(`${field}-error`);
    expect(error.textContent).toBe(words);
    expect(screen.getByTestId(field)).toHaveAttribute('aria-invalid', 'true');
    expect(screen.queryByTestId('sequential-settings-error')).toBeNull();
    expect(document.body.textContent).not.toContain('PLANTED');
    // Editing the field answers the refusal.
    setValue(field, retyped);
    expect(screen.queryByTestId(`${field}-error`)).toBeNull();
  });

  it('a 422 that names a field while the box is off (the fields hidden) is said in the 422 sentence', async () => {
    await renderPage(draft(true, config()), () => {
      throw new ApiError({
        status: 422,
        detail: [{ loc: ['body', 'sequential_testing_config', 'alpha'], msg: PLANTED, type: 'value_error' }],
      });
    });
    fireEvent.click(box());
    save();
    const alert = await screen.findByTestId('sequential-settings-error');
    expect(alert.textContent).toBe(SEQUENTIAL_ERROR_COPY[422]);
    expect(screen.queryByTestId('sequential-settings-alpha')).toBeNull();
    expect(document.body.textContent).not.toContain('PLANTED');
  });
});

describe('accessibility', () => {
  const run = async (node: HTMLElement) =>
    (await axe.run(node, { rules: { 'color-contrast': { enabled: false } } })).violations.map((v) => v.id);

  it.each([
    ['off', draft(false, null)],
    ['on', draft(true, STORED)],
  ])('the form %s has no axe violations', async (_case, experiment) => {
    await renderPage(experiment);
    expect(await run(screen.getByTestId('experiment-sequential-section'))).toEqual([]);
  });

  it('the form with a field error and a failed save has no axe violations', async () => {
    await renderPage(draft(true, config()), () => {
      throw apiError(500, PLANTED);
    });
    setValue('sequential-settings-tau-squared', '0.01');
    save();
    await screen.findByTestId('sequential-settings-error');
    setValue('sequential-settings-alpha', '0.3');
    expect(screen.getByTestId('sequential-settings-alpha-error')).toBeInTheDocument();
    expect(await run(screen.getByTestId('experiment-sequential-section'))).toEqual([]);
  });

  it('the read view is a labelled region with no axe violations', async () => {
    signIn(as('VIEWER'));
    await renderPage(draft(true, config(0.1)));
    const region = screen.getByRole('region', { name: SEQUENTIAL_HEADING });
    expect(await run(region)).toEqual([]);
  });

  it('every field has its visible label', async () => {
    await renderPage(draft(true, config()));
    const form = screen.getByTestId('experiment-sequential-settings');
    expect(within(form).getByLabelText(SEQUENTIAL_DRAFT_LABEL)).toBe(box());
    expect(within(form).getByLabelText(ALPHA_LABEL)).toBe(alpha());
    expect(within(form).getByLabelText(TAU_LABEL)).toBe(tau());
    expect(SEQUENTIAL_HEADING).toBe('Sequential testing (beta)');
    expect(SEQUENTIAL_DRAFT_LABEL).toBe('Test the primary metric sequentially (beta)');
    expect(SEQUENTIAL_SAVE).toBe('Save sequential settings');
    expect(SEQUENTIAL_SAVED).toBe('Sequential settings saved.');
  });
});
