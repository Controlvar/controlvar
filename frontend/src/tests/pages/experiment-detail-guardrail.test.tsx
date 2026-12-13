/**
 * A metric's guardrail (beta, #2218) on the experiment page: its line and its
 * last check on the Metrics card, for everyone who can read the experiment,
 * and its controls in a draft's "Edit variants and metrics".
 *
 * What is pinned:
 *  - every state and every not-measured reason gives its own words; not
 *    measured never reads as no breach, in words or in colour, and no label
 *    gives a word of approval;
 *  - a pause that acted says so, once; a mean metric's reading gives each
 *    group's users and its largest single user's share;
 *  - the design edit sends each stored guardrail back exactly as stored when
 *    only a name changes (0.12345, 1e-07 and 33.333333333333336 included),
 *    the edited settings when they change, and null when unticked; every
 *    body is an `ExperimentUpdate` of the OpenAPI snapshot;
 *  - a stored pause on a revenue metric is shown as stored and refused at
 *    Save, nothing sent;
 *  - ANALYST and VIEWER (non-superusers) see the line and the state and no
 *    control; ADMIN and DEVELOPER get the controls.
 */
import React from 'react';
import axe from 'axe-core';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import ExperimentDetailPage from '@/pages/experiments/[id]';
import { apiFetch } from '@/services/api';
import { Experiment, MetricGuardrail } from '@/types/experiments';
import {
  EVALUATED_LOCALLY_SENTENCE,
  MEAN_METRIC_ALERT_ONLY,
  STATE_LABELS,
  THRESHOLD_REFUSAL,
  metricGuardrailLine,
} from '@/utils/guardrails';
import EXPERIMENT from '@/tests/fixtures/guardrails/experiment.json';
import { shapeErrors } from '../helpers/openapiShape';
import { makeRouter, routedApi } from './helpers/apiMock';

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

const BASE = EXPERIMENT as unknown as Experiment;

/** The four words of approval, spelled with classes so this file's own lines do not carry them. */
const APPROVAL = /\b(h[e]althy|p[a]ssed|s[a]fe|O[K])\b/i;

function signIn(role: string) {
  mockUseAuth.mockReturnValue({
    user: { id: 'user-1', email: 'u@example.com', username: 'u', role, is_superuser: false },
    status: 'authenticated',
  });
}

/** The fixture with its first metric's guardrail changed, and the experiment's status. */
function withGuardrail(guardrail: Partial<MetricGuardrail>, status: Experiment['status'] = 'active', index = 0): Experiment {
  return {
    ...BASE,
    status,
    metrics: BASE.metrics.map((m, i) =>
      i === index && m.guardrail ? { ...m, guardrail: { ...m.guardrail, ...guardrail } } : m,
    ),
  };
}

function install(current: Experiment) {
  mockedApiFetch.mockImplementation(
    routedApi([
      { path: '/api/v1/experiments/exp-1', handler: () => current },
      {
        method: 'PUT',
        path: '/api/v1/experiments/exp-1',
        handler: () => current,
      },
      { path: '/api/v1/holdout', handler: () => null },
    ]) as unknown as typeof apiFetch,
  );
}

async function renderPage(current: Experiment) {
  install(current);
  const view = render(<ExperimentDetailPage />);
  await screen.findByTestId('experiment-detail');
  return view;
}

const writes = () => mockedApiFetch.mock.calls.filter(([, o]) => (o?.method ?? 'GET').toUpperCase() !== 'GET');
const puts = () => mockedApiFetch.mock.calls.filter(([, o]) => (o?.method ?? 'GET').toUpperCase() === 'PUT');
const putBody = () => puts()[0][1]?.json as { metrics: Record<string, unknown>[] };
const type = (id: string, value: string) => fireEvent.change(screen.getByTestId(id), { target: { value } });
const save = () => fireEvent.click(screen.getByTestId('design-save'));

/** The first metric row's state block. */
function stateOfFirst() {
  const row = within(screen.getByTestId('metrics-list')).getAllByTestId('metric-row')[0];
  return within(row).getByTestId('guardrail-state');
}

const READING = {
  margin: 0.001,
  control_users: 312,
  control_mean: 0.05,
  control_largest_user_share: null,
  newest_event_at: '2026-12-01T09:10:00+00:00',
  treatments: [
    {
      variant_name: 'Variant B',
      users: 340,
      mean: 0.04845,
      difference: -0.00155,
      lower: -0.003,
      upper: -0.0012,
      relative_difference_percent: -3.1,
      breached: true,
      largest_user_share: null,
    },
  ],
};

beforeEach(() => {
  mockedApiFetch.mockReset();
  signIn('DEVELOPER');
});

it('the fixtures are what the API answers', () => {
  expect(shapeErrors('ExperimentResponse', EXPERIMENT)).toEqual([]);
});

describe('the Metrics card: the guardrail line and its last check', () => {
  it('a metric with a guardrail has its line; one without has none', async () => {
    await renderPage(withGuardrail({}));
    const rows = within(screen.getByTestId('metrics-list')).getAllByTestId('metric-row');
    expect(within(rows[0]).getByTestId('metric-guardrail-line')).toHaveTextContent(
      'Guardrail (beta): Alert and pause when more than 2% worse than control; 1,000 users per variant first.',
    );
    expect(within(rows[1]).getByTestId('metric-guardrail-line')).toHaveTextContent(
      metricGuardrailLine(BASE.metrics[1].guardrail as MetricGuardrail),
    );
    expect(within(rows[2]).queryByTestId('metric-guardrail-line')).toBeNull();
    expect(within(rows[2]).queryByTestId('guardrail-state')).toBeNull();
  });

  const NOT_MEASURED: Array<[string, Partial<MetricGuardrail>, Experiment['status'], string]> = [
    ['not checked yet, on a draft', { reason: 'not_checked_yet' }, 'draft', 'checked once the experiment is active, every 15 minutes by default.'],
    ['not checked yet, while active', { reason: 'not_checked_yet' }, 'active', 'the first check runs within 15 minutes.'],
    [
      'too few users',
      { reason: 'too_few_users', reading: READING, checked_at: '2026-12-01T09:15:00+00:00' },
      'active',
      '312 of 1,000 users in each group so far.',
    ],
    [
      'no recent events',
      { reason: 'no_recent_events', reading: READING, checked_at: '2026-12-01T09:15:00+00:00' },
      'active',
      'No “purchase” event since 2026-12-01 09:10 UTC.',
    ],
    [
      'no event yet',
      { reason: 'no_recent_events', reading: { ...READING, newest_event_at: null }, checked_at: '2026-12-01T09:15:00+00:00' },
      'active',
      'No “purchase” event yet.',
    ],
    [
      'no comparison group',
      { reason: 'no_comparison_group', reading: READING, checked_at: '2026-12-01T09:15:00+00:00' },
      'active',
      'There is no control or no treatment with users to compare.',
    ],
    [
      'control is zero',
      { reason: 'control_is_zero', reading: READING, checked_at: '2026-12-01T09:15:00+00:00' },
      'active',
      "The control's value is 0, and the threshold is a share of it, so no treatment is compared until the control has some. Variant B: 340 users, value 0.04845.",
    ],
    [
      'no variance',
      { reason: 'no_variance', reading: READING, checked_at: '2026-12-01T09:15:00+00:00' },
      'active',
      'Every user in a group has the same value, so the groups cannot be compared yet.',
    ],
    [
      'check failed',
      { reason: 'check_failed', reading: null, checked_at: '2026-12-01T09:15:00+00:00' },
      'active',
      'The last check could not be computed; it runs again at the next check.',
    ],
  ];

  it.each(NOT_MEASURED)('not measured, %s: its own sentence, never the no-breach words or colour', async (_l, g, status, sentence) => {
    await renderPage(withGuardrail({ state: 'not_measured', ...g }, status));
    const block = stateOfFirst();
    expect(block).toHaveAttribute('data-state', 'not_measured');
    const label = within(block).getByTestId('guardrail-state-label');
    expect(label).toHaveTextContent(/^Not measured$/);
    expect(within(block).getByTestId('guardrail-state-sentence')).toHaveTextContent(`: ${sentence}`);
    expect(block.textContent).not.toContain(STATE_LABELS.no_breach);
    expect(block.textContent).not.toMatch(/worse than the threshold/);
    expect(label.className).not.toMatch(/green/);
    expect(block.textContent).not.toMatch(APPROVAL);
  });

  it('the rollout-only reason is not one an experiment shows, but has its sentence for a schedule', () => {
    expect(EVALUATED_LOCALLY_SENTENCE).toMatch(/^This flag is evaluated in your app/);
  });

  it('no breach so far: the fewest users per group, never a word of approval', async () => {
    await renderPage(
      withGuardrail({ state: 'no_breach', reason: null, reading: { ...READING, treatments: [{ ...READING.treatments[0], breached: false }] }, checked_at: '2026-12-01T09:15:00+00:00' }),
    );
    const block = stateOfFirst();
    expect(block).toHaveAttribute('data-state', 'no_breach');
    expect(within(block).getByTestId('guardrail-state-label')).toHaveTextContent(/^No breach so far$/);
    expect(block).toHaveTextContent('No breach so far: not worse than the threshold at 312 users per group.');
    expect(block.textContent).not.toMatch(APPROVAL);
  });

  it('breached: how much worse, in which variant, against the threshold', async () => {
    await renderPage(withGuardrail({ state: 'breached', reason: null, reading: READING, checked_at: '2026-12-01T09:15:00+00:00' }));
    const block = stateOfFirst();
    expect(block).toHaveAttribute('data-state', 'breached');
    expect(block).toHaveTextContent('Breached: 3.1% lower than control in Variant B (threshold 2%).');
    expect(within(block).queryByTestId('guardrail-acted')).toBeNull();
  });

  it('breached and acted: it paused the experiment, once', async () => {
    await renderPage(
      withGuardrail(
        { state: 'breached', reason: null, reading: READING, checked_at: '2026-12-01T09:15:00+00:00', acted_at: '2026-12-01T09:15:01+00:00', action_result: 'paused' },
        'paused',
      ),
    );
    const acted = within(stateOfFirst()).getByTestId('guardrail-acted');
    expect(acted).toHaveTextContent(/^It paused the experiment on .+\. It acts once: starting the experiment again does not pause it again\.$/);
  });

  it('an act that did not pause says nothing of a pause', async () => {
    await renderPage(
      withGuardrail({ state: 'breached', reason: null, reading: READING, acted_at: '2026-12-01T09:15:01+00:00', action_result: 'failed' }),
    );
    expect(within(stateOfFirst()).queryByTestId('guardrail-acted')).toBeNull();
  });

  it('a state not checked yet says so', async () => {
    await renderPage(withGuardrail({ state: 'not_measured', reason: 'not_checked_yet', checked_at: null }, 'draft'));
    expect(within(stateOfFirst()).getByTestId('guardrail-checked')).toHaveTextContent(/^Not checked yet$/);
  });

  it('a checked state says when, in the page’s date format', async () => {
    await renderPage(withGuardrail({ state: 'no_breach', reason: null, checked_at: '2026-12-01T09:15:00+00:00' }));
    const checked = within(stateOfFirst()).getByTestId('guardrail-checked');
    expect(checked).toHaveTextContent(`Checked ${new Date('2026-12-01T09:15:00+00:00').toLocaleString()}`);
  });

  it('a mean metric with a reading gives each group’s users and its largest single user’s share', async () => {
    const reading = {
      ...READING,
      control_largest_user_share: 0.123,
      treatments: [{ ...READING.treatments[0], largest_user_share: null, breached: false }],
    };
    await renderPage(withGuardrail({ state: 'no_breach', reason: null, reading }, 'active', 1));
    const row = within(screen.getByTestId('metrics-list')).getAllByTestId('metric-row')[1];
    expect(within(row).getByTestId('guardrail-mean-reading')).toHaveTextContent(
      "Users, and the largest single user's share of the group's total: control 312 (12.3%), Variant B 340 (no value).",
    );
    const conversionRow = within(screen.getByTestId('metrics-list')).getAllByTestId('metric-row')[0];
    expect(within(conversionRow).queryByTestId('guardrail-mean-reading')).toBeNull();
  });

  it('the state block is a labelled group, with no live region and no alert', async () => {
    await renderPage(withGuardrail({ state: 'breached', reason: null, reading: READING }));
    const block = stateOfFirst();
    expect(block).toHaveAttribute('role', 'group');
    expect(block).toHaveAccessibleName('Guardrail of Checkout: last check');
    expect(block.querySelector('[aria-live],[role="alert"],[role="status"]')).toBeNull();
    expect(block).not.toHaveAttribute('aria-live');
  });
});

describe('the draft edit (Edit variants and metrics)', () => {
  async function openDesign(current: Experiment) {
    await renderPage(current);
    fireEvent.click(screen.getByTestId('experiment-edit-variants'));
    return screen.getByTestId('design-form');
  }

  it('opens each guardrail as stored', async () => {
    await openDesign(withGuardrail({}, 'draft'));
    expect(screen.getByTestId('metric-guardrail-0')).toBeChecked();
    expect(screen.getByTestId('metric-guardrail-threshold-0')).toHaveValue('2');
    expect(screen.getByTestId('metric-guardrail-pause-0')).toBeChecked();
    expect(screen.getByTestId('metric-guardrail-min-users-0')).toHaveValue('1000');
    expect(screen.getByTestId('metric-guardrail-threshold-1')).toHaveValue('33.333333333333336');
    expect(screen.getByTestId('metric-guardrail-2')).not.toBeChecked();
  });

  it.each([0.12345, 1e-7, 33.333333333333336])(
    'a save that changes only a name sends a stored %p back exactly, and the body is an ExperimentUpdate',
    async (stored) => {
      await openDesign(withGuardrail({ max_harm_percent: stored, min_users: 250 }, 'draft'));
      type('metric-name-0', 'Checkout completed');
      save();
      await waitFor(() => expect(puts()).toHaveLength(1));
      const body = putBody();
      expect(body.metrics[0].guardrail).toStrictEqual({ max_harm_percent: stored, action: 'pause', min_users: 250 });
      expect(body.metrics[1].guardrail).toStrictEqual({ max_harm_percent: 33.333333333333336, action: 'alert', min_users: 400 });
      expect(body.metrics[2].guardrail).toBeNull();
      expect(shapeErrors('ExperimentUpdate', body)).toEqual([]);
    },
  );

  it('a changed threshold is sent as the new number', async () => {
    await openDesign(withGuardrail({}, 'draft'));
    type('metric-guardrail-threshold-0', '5.25');
    save();
    await waitFor(() => expect(puts()).toHaveLength(1));
    expect(putBody().metrics[0].guardrail).toStrictEqual({ max_harm_percent: 5.25, action: 'pause', min_users: 1000 });
    expect(shapeErrors('ExperimentUpdate', putBody())).toEqual([]);
  });

  it('unticked: the metric is sent with guardrail null', async () => {
    await openDesign(withGuardrail({}, 'draft'));
    fireEvent.click(screen.getByTestId('metric-guardrail-0'));
    save();
    await waitFor(() => expect(puts()).toHaveLength(1));
    expect(putBody().metrics[0].guardrail).toBeNull();
    expect(putBody().metrics[1].guardrail).toStrictEqual({ max_harm_percent: 33.333333333333336, action: 'alert', min_users: 400 });
    expect(shapeErrors('ExperimentUpdate', putBody())).toEqual([]);
  });

  it('a guardrail ticked on a metric that had none is sent; a threshold that does not read is refused', async () => {
    await openDesign(withGuardrail({}, 'draft'));
    fireEvent.click(screen.getByTestId('metric-guardrail-2'));
    save();
    expect(screen.getByTestId('design-error')).toHaveTextContent(THRESHOLD_REFUSAL);
    expect(screen.getByTestId('metric-guardrail-threshold-2')).toHaveFocus();
    expect(screen.getByTestId('metric-guardrail-threshold-2')).toHaveAttribute('aria-invalid', 'true');
    expect(puts()).toEqual([]);
    type('metric-guardrail-threshold-2', '10');
    save();
    await waitFor(() => expect(puts()).toHaveLength(1));
    expect(putBody().metrics[2].guardrail).toStrictEqual({ max_harm_percent: 10, action: 'alert', min_users: 1000 });
  });

  it('a stored pause on a revenue metric is shown as stored and refused at Save, nothing sent', async () => {
    await openDesign(withGuardrail({ action: 'pause' }, 'draft', 1));
    const pause = screen.getByTestId('metric-guardrail-pause-1') as HTMLInputElement;
    expect(pause.checked).toBe(true);
    expect(pause.disabled).toBe(true);
    save();
    expect(screen.getByTestId('design-error')).toHaveTextContent(MEAN_METRIC_ALERT_ONLY);
    expect(screen.getByTestId('metric-guardrail-alert-1')).toHaveFocus();
    expect(puts()).toEqual([]);
  });

  it('a bandit draft offers no guardrail', async () => {
    const bandit = { ...withGuardrail({}, 'draft'), optimization_type: 'thompson_sampling', metrics: BASE.metrics.map((m) => ({ ...m, guardrail: null })) };
    await openDesign(bandit as Experiment);
    expect(screen.queryByTestId('metric-guardrail-0')).toBeNull();
    expect(screen.getByTestId('metric-guardrail-bandit-0')).toHaveTextContent('A bandit experiment cannot have a guardrail.');
  });
});

describe('who sees what (non-superusers)', () => {
  it.each(['ADMIN', 'DEVELOPER'])('%s gets the controls in the draft edit', async (role) => {
    signIn(role);
    await renderPage(withGuardrail({}, 'draft'));
    expect(screen.getAllByTestId('metric-guardrail-line')).toHaveLength(2);
    fireEvent.click(screen.getByTestId('experiment-edit-variants'));
    expect(screen.getByTestId('metric-guardrail-0')).toBeInTheDocument();
  });

  it.each(['ANALYST', 'VIEWER'])('%s sees the line and the state, and no control; nothing is sent', async (role) => {
    signIn(role);
    await renderPage(withGuardrail({ state: 'breached', reason: null, reading: READING }, 'draft'));
    expect(screen.getAllByTestId('metric-guardrail-line')).toHaveLength(2);
    expect(screen.getAllByTestId('guardrail-state')).toHaveLength(2);
    expect(screen.queryByTestId('experiment-edit-variants')).toBeNull();
    expect(screen.queryByTestId('metric-guardrail-0')).toBeNull();
    for (const el of Array.from(document.querySelectorAll('button'))) fireEvent.click(el);
    expect(writes()).toEqual([]);
  });
});

describe('accessibility (axe-core in jsdom; colour contrast is not computable here)', () => {
  const axeOptions: axe.RunOptions = { rules: { 'color-contrast': { enabled: false } } };

  it.each<[string, Partial<MetricGuardrail>]>([
    ['not measured', { state: 'not_measured', reason: 'too_few_users', reading: READING }],
    ['no breach', { state: 'no_breach', reason: null, reading: READING }],
    ['breached and acted', { state: 'breached', reason: null, reading: READING, acted_at: '2026-12-01T09:15:01+00:00', action_result: 'paused' }],
  ])('the Metrics card, %s', async (_label, g) => {
    const { container } = await renderPage(withGuardrail(g));
    const result = await axe.run(container, axeOptions);
    expect(result.violations.map((v) => v.id)).toStrictEqual([]);
  });

  it('the draft edit with the guardrails open', async () => {
    const { container } = await renderPage(withGuardrail({}, 'draft'));
    fireEvent.click(screen.getByTestId('experiment-edit-variants'));
    const result = await axe.run(container, axeOptions);
    expect(result.violations.map((v) => v.id)).toStrictEqual([]);
  });
});
