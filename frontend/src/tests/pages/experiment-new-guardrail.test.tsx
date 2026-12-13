/**
 * A metric's guardrail (beta, #2218) on `/experiments/new`, in both views.
 *
 * What is pinned:
 *  - each metric row has a "Guardrail (beta)" box beside Lower is better;
 *    unticked, the create body is the one sent before (AB_LITERAL);
 *  - ticked, the box reveals the threshold (blank, required), the action
 *    (Alert only first and preselected) and the users each variant needs
 *    (1000), straight after the box in the tab order; the body's metric then
 *    carries `guardrail` with the three settings as numbers, and the body is
 *    an `ExperimentCreate` of the OpenAPI snapshot;
 *  - a threshold or users the API would refuse is refused before sending,
 *    its box focused, marked invalid and described by the refusal;
 *  - a revenue, count, duration or custom metric's pause is disabled and
 *    described; a bandit offers no box, and a bandit with one ticked is
 *    refused at Next and at Create;
 *  - what counts is under the action choice, linked by aria-describedby;
 *  - only those who may create see the form (a non-superuser of each role).
 */
import React from 'react';
import axe from 'axe-core';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import NewExperimentPage from '@/pages/experiments/new';
import { apiFetch } from '@/services/api';
import { STEP_HEADINGS } from '@/components/experiments/new/Wizard';
import {
  ACTION_LEGEND,
  BANDIT_NO_GUARDRAIL,
  GUARDRAIL_BOX_LABEL,
  MEAN_METRIC_ALERT_ONLY,
  METRIC_MIN_USERS_LABEL,
  METRIC_THRESHOLD_LABEL,
  METRIC_WHAT_COUNTS,
  MIN_USERS_REFUSAL,
  THRESHOLD_REFUSAL,
  metricReadBack,
} from '@/utils/guardrails';
import { shapeErrors } from '../helpers/openapiShape';
import { makeRouter, routedApi } from './helpers/apiMock';
import { AB_LITERAL, AB_NAME } from './helpers/abCreateBody';

jest.mock('@/services/api', () => ({
  ...jest.requireActual('@/services/api'),
  apiFetch: jest.fn(),
}));

let mockRouter = makeRouter();
jest.mock('next/router', () => ({ useRouter: () => mockRouter }));

jest.mock('next/head', () => {
  const Head = ({ children }: { children: React.ReactNode }) => <>{children}</>;
  Head.displayName = 'MockHead';
  return Head;
});

// A resolved non-superuser: with no user the page offers creation to anyone.
const mockAuth = jest.fn();
jest.mock('@/contexts/AuthContext', () => ({ useOptionalAuth: () => mockAuth() }));

jest.mock('@/components/experiments/new/leaveGuard', () => ({
  ...jest.requireActual('@/components/experiments/new/leaveGuard'),
  navigateHard: jest.fn(),
}));

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;

type View = 'guided' | 'advanced';

function signIn(role: string) {
  mockAuth.mockReturnValue({ user: { role, is_superuser: false } });
}

function renderView(view: View) {
  mockRouter = makeRouter({
    pathname: '/experiments/new',
    asPath: view === 'advanced' ? '/experiments/new?advanced=' : '/experiments/new',
    query: view === 'advanced' ? { advanced: '' } : {},
    isReady: true,
  });
  return render(<NewExperimentPage />);
}

const setValue = (testId: string, value: string) => fireEvent.change(screen.getByTestId(testId), { target: { value } });
const click = (testId: string) => fireEvent.click(screen.getByTestId(testId));
const next = () => click('wizard-next');
const posts = () => mockedApiFetch.mock.calls.filter(([, o]) => (o?.method ?? 'GET').toUpperCase() === 'POST');
const describedBy = (el: HTMLElement) => (el.getAttribute('aria-describedby') ?? '').split(' ').filter(Boolean);
const descriptionText = (el: HTMLElement) => describedBy(el).map((id) => document.getElementById(id)?.textContent ?? '');

/** The view open where the metric rows are, with a name typed. */
function toMetrics(view: View) {
  renderView(view);
  if (view === 'guided') next();
  setValue('experiment-name', AB_NAME);
}

/** Create from where `toMetrics` left the view. */
function create(view: View) {
  if (view === 'advanced') {
    click('submit-experiment');
    return;
  }
  next();
  next();
  next();
  expect(screen.getByTestId('wizard-step-heading')).toHaveTextContent(STEP_HEADINGS.review);
  click('wizard-create');
}

async function sentBody(): Promise<Record<string, unknown>> {
  await waitFor(() => expect(mockRouter.push).toHaveBeenCalledWith('/experiments/exp-9'));
  expect(posts()).toHaveLength(1);
  return JSON.parse(JSON.stringify(posts()[0][1]?.json));
}

/** The refusal each view shows, and whether the view stayed put. */
function refusal(view: View): HTMLElement {
  return screen.getByTestId(view === 'advanced' ? 'form-error' : 'step-error');
}

beforeEach(() => {
  mockedApiFetch.mockReset();
  mockedApiFetch.mockImplementation(
    routedApi([
      { method: 'POST', path: '/api/v1/experiments', handler: () => ({ id: 'exp-9', status: 'draft' }) },
    ]) as unknown as typeof apiFetch,
  );
  signIn('DEVELOPER');
});

describe.each<View>(['guided', 'advanced'])('the %s view', (view) => {
  it('unticked: no guardrail key, the body is the one sent before', async () => {
    toMetrics(view);
    const box = screen.getByTestId('metric-guardrail-0') as HTMLInputElement;
    expect(box.checked).toBe(false);
    expect(screen.getByLabelText(GUARDRAIL_BOX_LABEL)).toBe(box);
    expect(screen.queryByTestId('metric-guardrail-fields-0')).toBeNull();
    create(view);
    await waitFor(() => expect(posts()).toHaveLength(1));
    expect(JSON.stringify(posts()[0][1]?.json)).toBe(AB_LITERAL);
  });

  it('ticked: the metric carries the three settings as numbers, and the body is an ExperimentCreate', async () => {
    toMetrics(view);
    click('metric-guardrail-0');
    expect(screen.getByTestId('metric-guardrail-threshold-0')).toHaveValue('');
    expect(screen.getByTestId('metric-guardrail-min-users-0')).toHaveValue('1000');
    expect(screen.getByTestId('metric-guardrail-alert-0')).toBeChecked();
    expect(screen.getByTestId('metric-guardrail-pause-0')).not.toBeChecked();
    setValue('metric-guardrail-threshold-0', '2.5');
    click('metric-guardrail-pause-0');
    setValue('metric-guardrail-min-users-0', '400');
    create(view);
    const body = await sentBody();
    const metric = (body.metrics as Record<string, unknown>[])[0];
    expect(metric.guardrail).toStrictEqual({ max_harm_percent: 2.5, action: 'pause', min_users: 400 });
    expect(shapeErrors('ExperimentCreate', body)).toEqual([]);
  });

  it('ticked and left at its defaults but the threshold: action alert, 1000 users', async () => {
    toMetrics(view);
    click('metric-guardrail-0');
    setValue('metric-guardrail-threshold-0', '0');
    create(view);
    const body = await sentBody();
    expect((body.metrics as Record<string, unknown>[])[0].guardrail).toStrictEqual({
      max_harm_percent: 0,
      action: 'alert',
      min_users: 1000,
    });
    expect(shapeErrors('ExperimentCreate', body)).toEqual([]);
  });

  it.each([
    ['a blank threshold', 'metric-guardrail-threshold-0', '', THRESHOLD_REFUSAL],
    ['a threshold of -1', 'metric-guardrail-threshold-0', '-1', THRESHOLD_REFUSAL],
    ['a threshold of 100.5', 'metric-guardrail-threshold-0', '100.5', THRESHOLD_REFUSAL],
    ['a threshold of 1e2', 'metric-guardrail-threshold-0', '1e2', THRESHOLD_REFUSAL],
    ['a threshold of abc', 'metric-guardrail-threshold-0', 'abc', THRESHOLD_REFUSAL],
    ['a threshold of .5', 'metric-guardrail-threshold-0', '.5', THRESHOLD_REFUSAL],
    ['a threshold of 0.00001', 'metric-guardrail-threshold-0', '0.00001', THRESHOLD_REFUSAL],
    ['99 users', 'metric-guardrail-min-users-0', '99', MIN_USERS_REFUSAL],
    ['1,000,001 users', 'metric-guardrail-min-users-0', '1000001', MIN_USERS_REFUSAL],
    ['1000.5 users', 'metric-guardrail-min-users-0', '1000.5', MIN_USERS_REFUSAL],
    ['"1,000" users', 'metric-guardrail-min-users-0', '1,000', MIN_USERS_REFUSAL],
  ])('refuses %s before sending: the box is focused, marked and described', (_label, testId, typed, sentence) => {
    toMetrics(view);
    click('metric-guardrail-0');
    setValue('metric-guardrail-threshold-0', '2');
    setValue(testId, typed);
    if (view === 'advanced') click('submit-experiment');
    else next();
    const error = refusal(view);
    expect(error).toHaveTextContent(sentence);
    const box = screen.getByTestId(testId);
    expect(box).toHaveFocus();
    expect(box).toHaveAttribute('aria-invalid', 'true');
    expect(describedBy(box)[0]).toBe(error.id);
    expect(posts()).toEqual([]);
    if (view === 'guided') expect(screen.getByTestId('wizard-step-heading')).toHaveTextContent(STEP_HEADINGS.details);
  });

  it.each(['revenue', 'count', 'duration', 'custom'])(
    'a %s metric: pause is disabled and described by the sentence',
    (type) => {
      toMetrics(view);
      setValue('metric-type-0', type);
      click('metric-guardrail-0');
      const pause = screen.getByTestId('metric-guardrail-pause-0') as HTMLInputElement;
      expect(pause.disabled).toBe(true);
      expect(screen.getByTestId('metric-guardrail-alert-0')).not.toBeDisabled();
      const group = screen.getByRole('group', { name: ACTION_LEGEND });
      expect(descriptionText(group)).toContain(MEAN_METRIC_ALERT_ONLY);
    },
  );

  it('a conversion metric: pause is offered', () => {
    toMetrics(view);
    click('metric-guardrail-0');
    expect(screen.getByTestId('metric-guardrail-pause-0')).not.toBeDisabled();
    expect(screen.queryByTestId('metric-guardrail-mean-0')).toBeNull();
  });

  it('a pause chosen on a conversion metric, then the type changed to revenue: refused, nothing sent', () => {
    toMetrics(view);
    click('metric-guardrail-0');
    setValue('metric-guardrail-threshold-0', '2');
    click('metric-guardrail-pause-0');
    setValue('metric-type-0', 'revenue');
    // Shown as chosen, never switched silently.
    expect(screen.getByTestId('metric-guardrail-pause-0')).toBeChecked();
    if (view === 'advanced') click('submit-experiment');
    else next();
    expect(refusal(view)).toHaveTextContent(MEAN_METRIC_ALERT_ONLY);
    expect(screen.getByTestId('metric-guardrail-alert-0')).toHaveFocus();
    expect(posts()).toEqual([]);
  });

  it('what counts is under the action choice, linked by aria-describedby, and the group is named', () => {
    toMetrics(view);
    click('metric-guardrail-0');
    const group = screen.getByRole('group', { name: ACTION_LEGEND });
    expect(group).toBe(screen.getByTestId('metric-guardrail-actions-0'));
    expect(descriptionText(group)).toContain(METRIC_WHAT_COUNTS);
    expect(screen.getByTestId('metric-guardrail-counts-0')).toHaveTextContent(METRIC_WHAT_COUNTS);
    expect(within(group).getByLabelText('Alert only')).toBe(screen.getByTestId('metric-guardrail-alert-0'));
    expect(within(group).getByLabelText('Alert and pause the experiment')).toBe(
      screen.getByTestId('metric-guardrail-pause-0'),
    );
  });

  it('the threshold has its label and, once it reads, its read-back; worse follows Lower is better', () => {
    toMetrics(view);
    click('metric-guardrail-0');
    const box = screen.getByLabelText(METRIC_THRESHOLD_LABEL);
    expect(box).toBe(screen.getByTestId('metric-guardrail-threshold-0'));
    expect(box).toHaveAttribute('inputmode', 'decimal');
    expect(screen.getByLabelText(METRIC_MIN_USERS_LABEL)).toBe(screen.getByTestId('metric-guardrail-min-users-0'));
    expect(screen.queryByTestId('metric-guardrail-readback-0')).toBeNull();
    setValue('metric-guardrail-threshold-0', '2');
    expect(descriptionText(box)).toEqual([metricReadBack('Conversion', false, 2, 1000)]);
    expect(metricReadBack('Conversion', false, 2, 1000)).toBe(
      'Breached if Conversion is confidently more than 2% lower than control in a variant, once each variant has 1,000 users.',
    );
    click('metric-lower-is-better-0');
    expect(screen.getByTestId('metric-guardrail-readback-0')).toHaveTextContent('2% higher than control');
  });

  it('the tick box reveals the fields straight after it in the tab order', async () => {
    toMetrics(view);
    const user = userEvent.setup();
    const box = screen.getByTestId('metric-guardrail-0');
    box.focus();
    await user.click(box);
    expect(box).toHaveFocus();
    await user.tab();
    expect(screen.getByTestId('metric-guardrail-threshold-0')).toHaveFocus();
    await user.tab();
    expect(screen.getByTestId('metric-guardrail-alert-0')).toHaveFocus();
    await user.tab();
    expect(screen.getByTestId('metric-guardrail-min-users-0')).toHaveFocus();
  });
});

describe('guided setup’s Review', () => {
  it('lists a metric’s guardrail on its line, and nothing for one without', () => {
    renderView('guided');
    next();
    setValue('experiment-name', AB_NAME);
    click('metric-guardrail-0');
    setValue('metric-guardrail-threshold-0', '2');
    click('metric-guardrail-pause-0');
    click('add-metric');
    setValue('metric-name-1', 'Refund');
    setValue('metric-event-1', 'refund');
    next();
    next();
    next();
    expect(screen.getByTestId('wizard-step-heading')).toHaveTextContent(STEP_HEADINGS.review);
    const rows = within(screen.getByTestId('review-metrics')).getAllByRole('listitem');
    expect(within(rows[0]).getByTestId('review-metric-guardrail-0')).toHaveTextContent(
      'Guardrail (beta): Alert and pause when more than 2% worse than control; 1,000 users per variant first.',
    );
    expect(within(rows[1]).queryByTestId('review-metric-guardrail-1')).toBeNull();
    expect(rows[1].textContent).not.toMatch(/Guardrail/);
  });
});

describe('a bandit', () => {
  it('guided setup: no box, one line', () => {
    renderView('guided');
    click('wizard-type-bandit');
    next();
    expect(screen.queryByTestId('metric-guardrail-0')).toBeNull();
    expect(screen.getByTestId('metric-guardrail-bandit-0')).toHaveTextContent(BANDIT_NO_GUARDRAIL);
  });

  it('the single-page form: no box, one line', () => {
    renderView('advanced');
    setValue('experiment-type', 'bandit');
    expect(screen.queryByTestId('metric-guardrail-0')).toBeNull();
    expect(screen.getByTestId('metric-guardrail-bandit-0')).toHaveTextContent(BANDIT_NO_GUARDRAIL);
  });

  it('guided setup: switching to bandit with one ticked is refused at Next, and the box can be unticked', () => {
    renderView('guided');
    next();
    setValue('experiment-name', AB_NAME);
    click('metric-guardrail-0');
    setValue('metric-guardrail-threshold-0', '2');
    click('wizard-back');
    click('wizard-type-bandit');
    next();
    next();
    expect(screen.getByTestId('step-error')).toHaveTextContent(BANDIT_NO_GUARDRAIL);
    expect(screen.getByTestId('wizard-step-heading')).toHaveTextContent(STEP_HEADINGS.details);
    const box = screen.getByTestId('metric-guardrail-0');
    expect(box).toHaveFocus();
    expect(screen.queryByTestId('metric-guardrail-fields-0')).toBeNull();
    click('metric-guardrail-0');
    next();
    expect(screen.getByTestId('wizard-step-heading')).toHaveTextContent(STEP_HEADINGS.variants);
    expect(posts()).toEqual([]);
  });

  it('the single-page form: a bandit with one ticked is refused at Create, nothing sent', () => {
    renderView('advanced');
    setValue('experiment-name', AB_NAME);
    click('metric-guardrail-0');
    setValue('metric-guardrail-threshold-0', '2');
    setValue('experiment-type', 'bandit');
    click('submit-experiment');
    expect(screen.getByTestId('form-error')).toHaveTextContent(BANDIT_NO_GUARDRAIL);
    expect(posts()).toEqual([]);
  });
});

describe('who sees the form (non-superusers)', () => {
  it.each(['ADMIN', 'DEVELOPER'])('%s sees the guardrail box', (role) => {
    signIn(role);
    renderView('advanced');
    expect(screen.getByTestId('metric-guardrail-0')).toBeInTheDocument();
  });

  it.each(['ANALYST', 'VIEWER'])('%s sees no form and no box, and nothing is sent', (role) => {
    signIn(role);
    renderView('advanced');
    expect(screen.queryByTestId('new-experiment-form')).toBeNull();
    expect(screen.queryByTestId('metric-guardrail-0')).toBeNull();
    expect(posts()).toEqual([]);
  });
});

describe('accessibility (axe-core in jsdom; colour contrast is not computable here)', () => {
  const axeOptions: axe.RunOptions = { rules: { 'color-contrast': { enabled: false } } };

  it('the single-page form with a ticked guardrail refused', async () => {
    const { container } = renderView('advanced');
    setValue('experiment-name', AB_NAME);
    setValue('metric-type-0', 'revenue');
    click('metric-guardrail-0');
    click('submit-experiment');
    expect(screen.getByTestId('form-error')).toHaveTextContent(THRESHOLD_REFUSAL);
    const result = await axe.run(container, axeOptions);
    expect(result.violations.map((v) => v.id)).toStrictEqual([]);
  });

  it('guided setup with a ticked guardrail refused', async () => {
    const { container } = renderView('guided');
    next();
    setValue('experiment-name', AB_NAME);
    click('metric-guardrail-0');
    setValue('metric-guardrail-threshold-0', '1e2');
    next();
    expect(screen.getByTestId('step-error')).toHaveTextContent(THRESHOLD_REFUSAL);
    const result = await axe.run(container, axeOptions);
    expect(result.violations.map((v) => v.id)).toStrictEqual([]);
  });
});
