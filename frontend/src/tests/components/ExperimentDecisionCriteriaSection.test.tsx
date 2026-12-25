/**
 * Decision criteria (#2598) on an experiment's page: the same fields on a
 * draft, for whoever may change it; read-only after the start and for everyone
 * else; and the echo check on save (an answer that does not carry the
 * criteria sent is an error, never "saved").
 */
import React from 'react';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import axe from 'axe-core';
import { apiFetch } from '@/services/api';
import {
  CRITERIA_ERROR_COPY,
  CRITERIA_FIXED,
  CRITERIA_HEADING,
  CRITERIA_NONE,
  CRITERIA_SAVED,
  ExperimentDecisionCriteriaSection,
  leadMetricOf,
} from '@/components/experiments/ExperimentDecisionCriteriaSection';
import {
  BANDIT_CRITERIA_LINE,
  CRITERIA_NOT_SAVED,
  DAYS_LABEL,
  TARGET_ABSOLUTE_LABEL,
  TARGET_ABSOLUTE_PROPORTION_PROBLEM,
  TARGET_LABEL,
} from '@/components/experiments/decisionCriteria';
import { DecisionCriteria, Experiment, ExperimentMetric } from '@/types/experiments';
import { apiError } from '../pages/helpers/apiMock';

jest.mock('@/services/api', () => ({
  ...jest.requireActual('@/services/api'),
  apiFetch: jest.fn(),
}));

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;

const CONVERSION: ExperimentMetric = {
  id: 'm-1',
  name: 'Checkout',
  event_name: 'checkout',
  metric_type: 'conversion',
  is_primary: true,
};

const GUARDED: ExperimentMetric = {
  id: 'm-2',
  name: 'Refunds',
  event_name: 'refund',
  metric_type: 'conversion',
  is_primary: false,
  guardrail: {
    max_harm_percent: 5,
    action: 'alert',
    min_users: 1000,
    state: 'not_measured',
    reason: 'not_checked_yet',
    checked_at: null,
    reading: null,
    acted_at: null,
    action_result: null,
  },
};

function experiment(overrides: Partial<Experiment> = {}): Experiment {
  return {
    id: 'exp-1',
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
    metrics: [CONVERSION, GUARDED],
    decision_criteria: { target_effect: { kind: 'relative', value: 0.05 }, min_runtime_days: 7 },
    ...overrides,
  };
}

function answering(criteria: DecisionCriteria | null | undefined) {
  mockedApiFetch.mockImplementation((async (_path: string, options?: { json?: unknown }) => {
    const answer = experiment({ decision_criteria: criteria });
    if (criteria === undefined) delete answer.decision_criteria;
    void options;
    return answer;
  }) as unknown as typeof apiFetch);
}

const setValue = (testId: string, value: string) =>
  fireEvent.change(screen.getByTestId(testId), { target: { value } });

function sentBodies(): unknown[] {
  return mockedApiFetch.mock.calls.map(([, o]) => o?.json);
}

beforeEach(() => {
  mockedApiFetch.mockReset();
});

describe('on a draft, for whoever may change it', () => {
  it('the same fields, from what is stored, with the guardrails listed read-only', () => {
    render(<ExperimentDecisionCriteriaSection experiment={experiment()} mayChange onSaved={jest.fn()} />);
    const section = screen.getByTestId('experiment-decision-criteria-section');
    expect(within(section).getByRole('heading', { level: 2, name: CRITERIA_HEADING })).toBeInTheDocument();
    expect(within(section).getByLabelText(TARGET_LABEL)).toHaveValue(5);
    expect(within(section).getByLabelText(DAYS_LABEL)).toHaveValue(7);
    expect(screen.getByTestId('decision-settings-stored')).toHaveTextContent(
      'Saved now: At least 7 days; a variant ships at a lift of at least +5% on Checkout.',
    );
    expect(screen.getByTestId('decision-settings-guardrails')).toHaveTextContent(
      'Refunds: Guardrail (beta): Alert only when more than 5% worse than control; 1,000 users per variant first.',
    );
    expect(screen.getByTestId('decision-settings-save')).toBeDisabled();
  });

  it('a save sends decision_criteria whole, and says so once the answer carries them', async () => {
    answering({ target_effect: { kind: 'relative', value: 0.03 }, min_runtime_days: 14 });
    const onSaved = jest.fn();
    render(<ExperimentDecisionCriteriaSection experiment={experiment()} mayChange onSaved={onSaved} />);
    setValue('decision-settings-target', '3');
    setValue('decision-settings-days', '14');
    fireEvent.click(screen.getByTestId('decision-settings-save'));
    await waitFor(() => expect(screen.getByTestId('decision-settings-saved')).toHaveTextContent(CRITERIA_SAVED));
    expect(mockedApiFetch).toHaveBeenCalledWith('/api/v1/experiments/exp-1', {
      method: 'PUT',
      json: { decision_criteria: { target_effect: { kind: 'relative', value: 0.03 }, min_runtime_days: 14 } },
    });
    expect(onSaved).toHaveBeenCalledTimes(1);
  });

  it('an empty target is no target', async () => {
    answering({ target_effect: null, min_runtime_days: 7 });
    render(<ExperimentDecisionCriteriaSection experiment={experiment()} mayChange onSaved={jest.fn()} />);
    setValue('decision-settings-target', '');
    fireEvent.click(screen.getByTestId('decision-settings-save'));
    await waitFor(() => expect(screen.getByTestId('decision-settings-saved')).toBeInTheDocument());
    expect(sentBodies()).toEqual([{ decision_criteria: { target_effect: null, min_runtime_days: 7 } }]);
  });

  it('the echo check: an answer without the criteria is an error, never "saved"', async () => {
    answering(undefined);
    render(<ExperimentDecisionCriteriaSection experiment={experiment()} mayChange onSaved={jest.fn()} />);
    setValue('decision-settings-days', '10');
    fireEvent.click(screen.getByTestId('decision-settings-save'));
    await waitFor(() => expect(screen.getByTestId('decision-settings-error')).toHaveTextContent(CRITERIA_NOT_SAVED));
    expect(screen.getByTestId('decision-settings-error')).toHaveAttribute('role', 'alert');
    expect(screen.queryByTestId('decision-settings-saved')).toBeNull();
  });

  it('the echo check, wired as the page wires it: the answer replaces the experiment, and the error stays', async () => {
    // [id].tsx: `onSaved` puts the answer in the page's state, which renders the
    // section again with it. An answer without the field (an older server
    // behind a rolling deploy) must not take the section, and its error, away.
    function PageLike({ initial }: { initial: Experiment }) {
      const [current, setCurrent] = React.useState(initial);
      const onSaved = React.useCallback((updated: Experiment) => setCurrent(updated), []);
      return <ExperimentDecisionCriteriaSection experiment={current} mayChange onSaved={onSaved} />;
    }
    answering(undefined);
    render(<PageLike initial={experiment()} />);
    setValue('decision-settings-days', '10');
    fireEvent.click(screen.getByTestId('decision-settings-save'));
    await waitFor(() => expect(screen.getByTestId('decision-settings-error')).toHaveTextContent(CRITERIA_NOT_SAVED));
    expect(screen.getByTestId('decision-settings-error')).toHaveAttribute('role', 'alert');
    expect(screen.queryByTestId('decision-settings-saved')).toBeNull();
    expect(screen.getByTestId('decision-settings-stored')).toHaveTextContent(`Saved now: ${CRITERIA_NONE}`);
  });

  it('the echo check: an answer with other criteria than sent is an error too', async () => {
    answering({ target_effect: { kind: 'relative', value: 0.05 }, min_runtime_days: 7 });
    render(<ExperimentDecisionCriteriaSection experiment={experiment()} mayChange onSaved={jest.fn()} />);
    setValue('decision-settings-days', '10');
    fireEvent.click(screen.getByTestId('decision-settings-save'));
    await waitFor(() => expect(screen.getByTestId('decision-settings-error')).toHaveTextContent(CRITERIA_NOT_SAVED));
  });

  it('a refused save is said in fixed words', async () => {
    mockedApiFetch.mockRejectedValue(apiError(400, 'Cannot update experiments in active status'));
    render(<ExperimentDecisionCriteriaSection experiment={experiment()} mayChange onSaved={jest.fn()} />);
    setValue('decision-settings-days', '10');
    fireEvent.click(screen.getByTestId('decision-settings-save'));
    await waitFor(() => expect(screen.getByTestId('decision-settings-error')).toHaveTextContent(CRITERIA_ERROR_COPY[400]));
    expect(screen.getByTestId('decision-settings-error')).not.toHaveTextContent('active status');
  });

  it('a draft with none starts from the defaults, and can save them', async () => {
    answering({ target_effect: null, min_runtime_days: 7 });
    render(
      <ExperimentDecisionCriteriaSection experiment={experiment({ decision_criteria: null })} mayChange onSaved={jest.fn()} />,
    );
    expect(screen.getByTestId('decision-settings-stored')).toHaveTextContent(`Saved now: ${CRITERIA_NONE}`);
    expect(screen.getByLabelText(TARGET_LABEL)).toHaveValue(null);
    expect(screen.getByLabelText(DAYS_LABEL)).toHaveValue(7);
    fireEvent.click(screen.getByTestId('decision-settings-save'));
    await waitFor(() => expect(screen.getByTestId('decision-settings-saved')).toBeInTheDocument());
    expect(sentBodies()).toEqual([{ decision_criteria: { target_effect: null, min_runtime_days: 7 } }]);
  });

  it('a target stored as an absolute difference is typed and sent as one', async () => {
    answering({ target_effect: { kind: 'absolute', value: 0.01 }, min_runtime_days: 7 });
    render(
      <ExperimentDecisionCriteriaSection
        experiment={experiment({ decision_criteria: { target_effect: { kind: 'absolute', value: 0.02 }, min_runtime_days: 7 } })}
        mayChange
        onSaved={jest.fn()}
      />,
    );
    expect(screen.getByLabelText(TARGET_ABSOLUTE_LABEL)).toHaveValue(0.02);
    expect(screen.getByTestId('decision-settings-stored')).toHaveTextContent(
      'At least 7 days; a variant ships at a lift of at least 2 percentage points on Checkout.',
    );
    setValue('decision-settings-target', '2');
    expect(screen.getByTestId('decision-settings-target-error')).toHaveTextContent(TARGET_ABSOLUTE_PROPORTION_PROBLEM);
    setValue('decision-settings-target', '0.01');
    fireEvent.click(screen.getByTestId('decision-settings-save'));
    await waitFor(() => expect(screen.getByTestId('decision-settings-saved')).toBeInTheDocument());
    expect(sentBodies()).toEqual([
      { decision_criteria: { target_effect: { kind: 'absolute', value: 0.01 }, min_runtime_days: 7 } },
    ]);
  });

  it('a lead of a type this dashboard does not know: no unit and no bound guessed (#2611)', () => {
    render(
      <ExperimentDecisionCriteriaSection
        experiment={experiment({
          metrics: [{ ...CONVERSION, metric_type: 'ratio' }, GUARDED],
          decision_criteria: { target_effect: { kind: 'absolute', value: 0.02 }, min_runtime_days: 7 },
        })}
        mayChange
        onSaved={jest.fn()}
      />,
    );
    expect(screen.getByTestId('decision-settings-stored')).toHaveTextContent(
      'Saved now: At least 7 days; a variant ships at a lift of at least 0.02 on Checkout (newer than this dashboard).',
    );
    expect(screen.getByTestId('decision-settings-stored')).not.toHaveTextContent(/percentage points/);
    setValue('decision-settings-target', '2');
    expect(screen.queryByTestId('decision-settings-target-error')).toBeNull();
  });

  it('has no axe violations (colour contrast is not computable in jsdom)', async () => {
    const { container } = render(
      <ExperimentDecisionCriteriaSection experiment={experiment()} mayChange onSaved={jest.fn()} />,
    );
    setValue('decision-settings-days', '400');
    const result = await axe.run(container, { rules: { 'color-contrast': { enabled: false } } });
    expect(result.violations).toEqual([]);
  });
});

describe('read-only', () => {
  it.each(['active', 'paused', 'completed', 'archived'] as const)('once %s: the criteria in words, fixed', (status) => {
    render(<ExperimentDecisionCriteriaSection experiment={experiment({ status })} mayChange onSaved={jest.fn()} />);
    expect(screen.getByTestId('decision-settings-view')).toHaveTextContent(
      'At least 7 days; a variant ships at a lift of at least +5% on Checkout.',
    );
    expect(screen.getByTestId('decision-settings-fixed')).toHaveTextContent(CRITERIA_FIXED);
    expect(screen.queryByRole('spinbutton')).toBeNull();
    expect(screen.queryByTestId('decision-settings-save')).toBeNull();
  });

  it('a draft, for someone who may not change it: read, not edited', () => {
    render(<ExperimentDecisionCriteriaSection experiment={experiment()} mayChange={false} onSaved={jest.fn()} />);
    expect(screen.getByTestId('decision-settings-view')).toBeInTheDocument();
    expect(screen.queryByTestId('decision-settings-fixed')).toBeNull();
    expect(screen.queryByRole('spinbutton')).toBeNull();
  });

  it('none stored: said so', () => {
    render(
      <ExperimentDecisionCriteriaSection
        experiment={experiment({ status: 'active', decision_criteria: null })}
        mayChange
        onSaved={jest.fn()}
      />,
    );
    expect(screen.getByTestId('decision-settings-view')).toHaveTextContent(CRITERIA_NONE);
  });

  it('a bandit has none', () => {
    render(
      <ExperimentDecisionCriteriaSection
        experiment={experiment({ experiment_type: 'bandit', decision_criteria: null })}
        mayChange
        onSaved={jest.fn()}
      />,
    );
    expect(screen.getByTestId('decision-settings-bandit')).toHaveTextContent(BANDIT_CRITERIA_LINE);
    expect(screen.queryByRole('spinbutton')).toBeNull();
  });

  it('an answer without the field (a server older than it) shows nothing', () => {
    const old = experiment();
    delete old.decision_criteria;
    const { container } = render(<ExperimentDecisionCriteriaSection experiment={old} mayChange onSaved={jest.fn()} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe('the lead metric', () => {
  it('is the primary one, else the first by name', () => {
    expect(leadMetricOf([GUARDED, CONVERSION])?.name).toBe('Checkout');
    const unmarked = [
      { ...CONVERSION, name: 'b', is_primary: false },
      { ...CONVERSION, name: 'a', is_primary: false },
    ];
    expect(leadMetricOf(unmarked)?.name).toBe('a');
    expect(leadMetricOf([])).toBeUndefined();
  });
});
