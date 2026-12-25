/**
 * Decision criteria (#2598) in the new-experiment form: guided setup's
 * Estimate step and the single-page form.
 *
 *  - The fields: "Smallest lift worth shipping (%)", empty by default (no
 *    target); "Run for at least (days)", 7; the guardrails set on the metrics,
 *    listed read-only. After the analysis settings' fieldset, never inside it.
 *  - The create request always carries `decision_criteria`, both keys, except
 *    for a bandit; the Review step says exactly what is sent.
 *  - A value the API would refuse blocks Next and Create, at its field.
 *  - The echo check: an answer that does not carry the criteria sent leaves a
 *    notice on the draft's page, which says so; nothing is lost without a word.
 */
import React from 'react';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import axe from 'axe-core';
import NewExperimentPage from '@/pages/experiments/new';
import { apiFetch } from '@/services/api';
import { STEP_HEADINGS } from '@/components/experiments/new/Wizard';
import {
  ExperimentDecisionCriteriaSection,
  CRITERIA_HEADING,
} from '@/components/experiments/ExperimentDecisionCriteriaSection';
import {
  CRITERIA_LEGEND,
  CRITERIA_NOT_SAVED_CREATE,
  DEFAULT_CRITERIA,
  DEFAULT_CRITERIA_FORM,
  DAYS_HELP,
  DAYS_LABEL,
  DAYS_PROBLEM,
  NO_GUARDRAILS,
  TARGET_HELP,
  TARGET_LABEL,
  TARGET_RELATIVE_PROBLEM,
} from '@/components/experiments/decisionCriteria';
import { Experiment } from '@/types/experiments';
import { makeRouter, routedApi } from './helpers/apiMock';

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

jest.mock('@/contexts/AuthContext', () => ({
  useOptionalAuth: () => ({ user: { role: 'DEVELOPER', is_superuser: false } }),
}));

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;

function routerAt(query: Record<string, string> = {}) {
  const search = new URLSearchParams(query).toString();
  mockRouter = makeRouter({
    pathname: '/experiments/new',
    asPath: `/experiments/new${search ? `?${search}` : ''}`,
    query,
    isReady: true,
  });
}

/** The create answers as a server of this version does: it echoes the criteria it stored. */
const ECHOES = (body: { decision_criteria?: unknown }) => ({
  id: 'exp-9',
  status: 'draft',
  decision_criteria: body.decision_criteria ?? null,
});

function api(answer: (body: { decision_criteria?: unknown }) => Record<string, unknown> = ECHOES) {
  mockedApiFetch.mockImplementation(
    routedApi([
      {
        method: 'POST',
        path: '/api/v1/experiments',
        handler: (_path, options) => answer((options?.json ?? {}) as { decision_criteria?: unknown }),
      },
    ]) as unknown as typeof apiFetch,
  );
}

const setValue = (testId: string, value: string) =>
  fireEvent.change(screen.getByTestId(testId), { target: { value } });
const next = () => fireEvent.click(screen.getByTestId('wizard-next'));
const heading = () => screen.getByTestId('wizard-step-heading');

function postedBody(): Record<string, unknown> {
  const posts = mockedApiFetch.mock.calls.filter(([, o]) => (o?.method ?? 'GET').toUpperCase() === 'POST');
  expect(posts).toHaveLength(1);
  return JSON.parse(JSON.stringify(posts[0][1]?.json));
}

/** Guided setup on the Estimate step; `guardrail` ticks the first metric's guardrail at 2.5%. */
function toEstimate(options: { guardrail?: boolean; type?: string } = {}) {
  routerAt();
  render(<NewExperimentPage />);
  if (options.type) fireEvent.click(screen.getByTestId(`wizard-type-${options.type}`));
  next();
  setValue('experiment-name', 'Checkout redesign');
  if (options.guardrail) {
    fireEvent.click(screen.getByTestId('metric-guardrail-0'));
    setValue('metric-guardrail-threshold-0', '2.5');
  }
  next();
  next();
  expect(heading()).toHaveTextContent(STEP_HEADINGS.estimate);
}

async function createFromReview() {
  next();
  expect(heading()).toHaveTextContent(STEP_HEADINGS.review);
  fireEvent.click(screen.getByTestId('wizard-create'));
  await waitFor(() => expect(mockRouter.push).toHaveBeenCalledWith('/experiments/exp-9'));
}

beforeEach(() => {
  mockedApiFetch.mockReset();
  api();
});

describe('the Estimate step', () => {
  it('offers the two fields at their defaults, after the analysis settings and outside their fieldset', () => {
    toEstimate();
    const group = screen.getByRole('group', { name: CRITERIA_LEGEND });
    expect(within(group).getByLabelText(TARGET_LABEL)).toHaveValue(null);
    expect(within(group).getByLabelText(DAYS_LABEL)).toHaveValue(7);
    expect(screen.getByTestId('analysis-settings')).not.toContainElement(group);
    // After the analysis settings, before the estimate.
    const settings = screen.getByTestId('analysis-settings');
    expect(settings.compareDocumentPosition(group) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    const estimate = screen.getByRole('heading', { name: 'Sample size estimate (optional)' });
    expect(group.compareDocumentPosition(estimate) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('explains the target as the plan says, and the days', () => {
    toEstimate();
    expect(TARGET_LABEL).toBe('Smallest lift worth shipping (%)');
    expect(DAYS_LABEL).toBe('Run for at least (days)');
    expect(TARGET_HELP).toBe(
      'Optional. Empty: any significant improvement can ship once the other checks are met. Set: a variant ' +
        'ships when it is significant and its measured lift reaches this. A variant whose true lift is exactly ' +
        'this ships about half the time however long the test runs, so set it below the lift you expect. The ' +
        'planned sample is sized to detect the planned effect, not to clear this.',
    );
    expect(screen.getByLabelText(TARGET_LABEL)).toHaveAccessibleDescription(
      `${TARGET_HELP} A relative lift: 5% means the control's 12% → 12.6%, not 17%.`,
    );
    expect(screen.getByLabelText(DAYS_LABEL)).toHaveAccessibleDescription(DAYS_HELP);
  });

  it('lists the guardrails set on the metrics, read-only', () => {
    toEstimate({ guardrail: true });
    const list = screen.getByTestId('decision-criteria-guardrails');
    expect(list).toHaveTextContent(
      'Conversion: Guardrail (beta): Alert only when more than 2.5% worse than control; 1,000 users per variant first.',
    );
    expect(within(list).queryByRole('textbox')).toBeNull();
    expect(within(list).queryByRole('spinbutton')).toBeNull();
  });

  it('says None when no metric has a guardrail', () => {
    toEstimate();
    expect(within(screen.getByTestId('decision-criteria-guardrails')).getByText(NO_GUARDRAILS)).toBeInTheDocument();
  });

  it('refuses a target the API would refuse at its field, and Next stays', () => {
    toEstimate();
    setValue('decision-target', '0');
    expect(screen.getByTestId('decision-target-error')).toHaveTextContent(TARGET_RELATIVE_PROBLEM);
    next();
    expect(heading()).toHaveTextContent(STEP_HEADINGS.estimate);
    expect(screen.getByTestId('step-error')).toHaveTextContent(`${TARGET_LABEL}: ${TARGET_RELATIVE_PROBLEM}`);
    expect(document.activeElement).toBe(screen.getByTestId('decision-target'));
    setValue('decision-target', '1001');
    expect(screen.getByTestId('decision-target-error')).toHaveTextContent(TARGET_RELATIVE_PROBLEM);
    setValue('decision-target', '1000');
    expect(screen.queryByTestId('decision-target-error')).toBeNull();
  });

  it('refuses days that are not a whole number from 0 to 365', () => {
    toEstimate();
    for (const typed of ['', '3.5', '366', '-1']) {
      setValue('decision-min-days', typed);
      expect(screen.getByTestId('decision-min-days-error')).toHaveTextContent(DAYS_PROBLEM);
    }
    next();
    expect(heading()).toHaveTextContent(STEP_HEADINGS.estimate);
    expect(document.activeElement).toBe(screen.getByTestId('decision-min-days'));
    setValue('decision-min-days', '0');
    expect(screen.queryByTestId('decision-min-days-error')).toBeNull();
  });

  it('a bandit has none: a line says so, and no field is offered', () => {
    toEstimate({ type: 'bandit' });
    expect(screen.getByTestId('decision-criteria-bandit')).toHaveTextContent(
      'A bandit moves traffic as it learns, so it has no decision criteria and none are saved.',
    );
    expect(screen.queryByTestId('decision-target')).toBeNull();
  });

  it('has no axe violations (colour contrast is not computable in jsdom)', async () => {
    toEstimate({ guardrail: true });
    setValue('decision-target', '0');
    const result = await axe.run(screen.getByTestId('guided-setup'), {
      rules: { 'color-contrast': { enabled: false } },
    });
    expect(result.violations).toEqual([]);
  });
});

describe('the create request and the Review step', () => {
  it('defaults: no target, 7 days, said on Review and sent', async () => {
    toEstimate();
    next();
    expect(screen.getByTestId('review-decision-criteria')).toHaveTextContent(
      'At least 7 days; no target: any significant improvement on Conversion can ship once the other checks are met.',
    );
    fireEvent.click(screen.getByTestId('wizard-create'));
    await waitFor(() => expect(mockRouter.push).toHaveBeenCalledWith('/experiments/exp-9'));
    expect(postedBody().decision_criteria).toEqual({ target_effect: null, min_runtime_days: 7 });
  });

  it('a typed lift and days: a relative target as a fraction, said on Review', async () => {
    toEstimate();
    setValue('decision-target', '2.5');
    setValue('decision-min-days', '14');
    next();
    expect(screen.getByTestId('review-decision-criteria')).toHaveTextContent(
      'At least 14 days; a variant ships at a lift of at least +2.5% on Conversion.',
    );
    fireEvent.click(screen.getByTestId('review-edit-decision-criteria'));
    expect(heading()).toHaveTextContent(STEP_HEADINGS.estimate);
    expect(screen.getByTestId('decision-target')).toHaveValue(2.5);
    await createFromReview();
    expect(postedBody().decision_criteria).toEqual({
      target_effect: { kind: 'relative', value: 0.025 },
      min_runtime_days: 14,
    });
  });

  it('the single-page form shows the fields in a section of their own and sends them', async () => {
    routerAt({ advanced: '' });
    render(<NewExperimentPage />);
    const section = screen.getByTestId('decision-criteria-section');
    expect(within(section).getByRole('group', { name: CRITERIA_LEGEND })).toBeInTheDocument();
    expect(screen.getByTestId('analysis-settings-details')).not.toContainElement(section);
    setValue('experiment-name', 'Plain');
    setValue('decision-min-days', '10');
    fireEvent.click(screen.getByTestId('submit-experiment'));
    await waitFor(() => expect(mockRouter.push).toHaveBeenCalledWith('/experiments/exp-9'));
    expect(postedBody().decision_criteria).toEqual({ target_effect: null, min_runtime_days: 10 });
  });

  it('the single-page form refuses a bad value before sending, at its field', () => {
    routerAt({ advanced: '' });
    render(<NewExperimentPage />);
    setValue('experiment-name', 'Plain');
    setValue('decision-min-days', '400');
    fireEvent.click(screen.getByTestId('submit-experiment'));
    expect(screen.getByTestId('form-error')).toHaveTextContent(`${DAYS_LABEL}: ${DAYS_PROBLEM}`);
    expect(document.activeElement).toBe(screen.getByTestId('decision-min-days'));
    expect(mockedApiFetch.mock.calls.filter(([, o]) => o?.method === 'POST')).toHaveLength(0);
  });
});

describe('the defaults', () => {
  it('the form starts from DEFAULT_CRITERIA, which a backend test holds to the server’s', () => {
    // backend/tests/unit/scripts/test_decision_fixtures.py reads
    // decisionCriteria.ts and compares DEFAULT_CRITERIA with default_criteria().
    expect(DEFAULT_CRITERIA_FORM).toEqual({
      targetText: '',
      daysText: String(DEFAULT_CRITERIA.min_runtime_days),
      kind: 'relative',
    });
    expect(DEFAULT_CRITERIA.target_effect).toBeNull();
  });
});

function draftFrom(answer: Record<string, unknown>): Experiment {
  return {
    id: 'exp-9',
    name: 'Checkout redesign',
    key: 'checkout_redesign',
    experiment_type: 'a_b',
    status: 'draft',
    targeting_rules: null,
    owner_id: 'u-1',
    start_date: null,
    end_date: null,
    created_at: '2026-11-01T00:00:00Z',
    updated_at: '2026-11-01T00:00:00Z',
    variants: [],
    metrics: [],
    ...answer,
  } as Experiment;
}

describe('the echo check on create', () => {
  it('an answer without the criteria: the draft’s page says they were not saved', async () => {
    api(() => ({ id: 'exp-9', status: 'draft' }));
    toEstimate();
    await createFromReview();
    // The create is not reported as failed: the page went to the draft.
    expect(screen.queryByTestId('form-error')).toBeNull();
    render(<ExperimentDecisionCriteriaSection experiment={draftFrom({})} mayChange onSaved={jest.fn()} />);
    const section = screen.getByTestId('experiment-decision-criteria-section');
    expect(within(section).getByRole('heading', { name: CRITERIA_HEADING })).toBeInTheDocument();
    expect(within(section).getByRole('alert')).toHaveTextContent(CRITERIA_NOT_SAVED_CREATE);
  });

  it('an answer with other criteria than sent is not the same either', async () => {
    api(() => ({ id: 'exp-9', status: 'draft', decision_criteria: { target_effect: null, min_runtime_days: 7 } }));
    toEstimate();
    setValue('decision-min-days', '14');
    await createFromReview();
    render(
      <ExperimentDecisionCriteriaSection
        experiment={draftFrom({ decision_criteria: { target_effect: null, min_runtime_days: 7 } })}
        mayChange
        onSaved={jest.fn()}
      />,
    );
    expect(screen.getByTestId('decision-settings-not-saved-on-create')).toHaveTextContent(CRITERIA_NOT_SAVED_CREATE);
  });

  it('an answer that echoes them leaves no notice', async () => {
    toEstimate();
    await createFromReview();
    render(
      <ExperimentDecisionCriteriaSection
        experiment={draftFrom({ decision_criteria: { target_effect: null, min_runtime_days: 7 } })}
        mayChange
        onSaved={jest.fn()}
      />,
    );
    expect(screen.queryByTestId('decision-settings-not-saved-on-create')).toBeNull();
    expect(within(screen.getByTestId('experiment-decision-criteria-section')).queryByRole('alert')).toBeNull();
  });
});
