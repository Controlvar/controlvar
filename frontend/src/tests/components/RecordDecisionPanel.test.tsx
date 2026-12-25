/**
 * "Record a decision" on the results page (#2598, beta): who sees it, what it
 * offers, the line when the choice differs from the verdict, what a save
 * shows, the fixed error copy, focus and the keyboard, and a note shown as
 * text. `POST /api/v1/experiments/{id}/decision` answers the record; nothing
 * serves it on page load, so a reload shows no recorded line.
 *
 * The words are asserted literally: a reworded line is a decision, not a refactor.
 */
import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import axe from 'axe-core';
import {
  CHOICE_LEGEND,
  DECISION_ERROR_COPY,
  DECISION_RECORDED,
  NOTE_LABEL,
  RECORDED_UNREADABLE,
  RECORD_DECISION,
  RECORD_RELOAD_NOTE,
  RECORD_TRAFFIC_NOTE,
  RecordDecisionPanel,
  decisionErrorCopy,
  verdictWords,
} from '@/components/results/ResultsDashboard/RecordDecisionPanel';
import { VERDICT_WORDS } from '@/components/results/ResultsDashboard/DecisionCard';
import { ApiError, apiFetch } from '@/services/api';
import type { DecisionBlock, ExperimentResultsResponse } from '@/types/results';
import type { DecisionRecord } from '@/services/experimentDecision';

jest.mock('@/services/api', () => ({
  ...jest.requireActual('@/services/api'),
  apiFetch: jest.fn(),
}));

const mockAuth = jest.fn();
jest.mock('@/contexts/AuthContext', () => ({
  ...jest.requireActual('@/contexts/AuthContext'),
  useOptionalAuth: () => mockAuth(),
}));

const mockEffective = jest.fn();
jest.mock('@/contexts/EffectivePermissionsContext', () => ({
  ...jest.requireActual('@/contexts/EffectivePermissionsContext'),
  useEffectivePermissions: () => mockEffective(),
}));

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;

const EXPERIMENT_ID = 'exp-1';
const POST_PATH = `/api/v1/experiments/${EXPERIMENT_ID}/decision`;
const RECORDED_AT = '2026-12-25T10:00:00Z';
/** The recorded time as the page says it, in UTC like "Results computed …". */
const RECORDED_AT_SHOWN = '25 Dec 2026, 10:00:00 UTC';
const USER_ID = 'user-1';

function variant(id: string, name: string, isControl: boolean) {
  return { variant_id: id, variant_name: name, is_control: isControl, sample_size: 1000, conversions: 100 };
}

const CRITERIA = { target_effect: null, min_runtime_days: 7 };

function decision(verdict: DecisionBlock['verdict'], variantId: string | null = null): DecisionBlock {
  return {
    criteria: CRITERIA,
    verdict,
    variant_id: variantId,
    deciding_reason: 0,
    evaluated_at: '2026-12-25T09:00:00Z',
    reasons: [
      {
        code: 'runtime',
        status: verdict === 'CONTINUE_TESTING' ? 'not_met' : 'met',
        metric_id: null,
        variant_id: null,
        observed: 4,
        required: 7,
        missing: verdict === 'CONTINUE_TESTING' ? '3 more days' : null,
        unit: 'days',
        interval: null,
        interval_source: null,
        ready_at: null,
        checked_at: null,
        sentence: 'Runtime: 4 of 7 days.',
      },
    ],
  };
}

interface Answer {
  status?: string;
  decision?: DecisionBlock | null;
  /** Leave `decision` out of the summary, as a server older than the field does. */
  omitDecision?: boolean;
  recommendation?: ExperimentResultsResponse['summary']['recommendation'];
  winning?: string | null;
}

function results({
  status = 'active',
  decision: block = decision('CONTINUE_TESTING'),
  omitDecision = false,
  recommendation,
  winning = null,
}: Answer = {}): ExperimentResultsResponse {
  const summary: Record<string, unknown> = {
    total_users: 3000,
    total_events: 4000,
    duration_days: 4,
    has_winner: winning !== null,
    winning_variant_id: winning,
    recommendation: recommendation ?? (block ? block.verdict : 'CONTINUE_TESTING'),
    recommendation_reason: 'Not enough data yet.',
  };
  if (!omitDecision) summary.decision = block;
  return {
    experiment_id: EXPERIMENT_ID,
    experiment_name: 'Hero banner',
    status,
    start_date: '2026-12-21T00:00:00Z',
    end_date: null,
    confidence_level: 0.95,
    correction_method: 'none',
    sample_size_adequate: false,
    computed_at: '2026-12-25T09:00:00Z',
    summary,
    metrics: [
      {
        metric_id: 'm1',
        metric_name: 'Purchase',
        metric_type: 'conversion',
        is_primary: true,
        variants: [variant('ctrl', 'Control', true), variant('hero', 'video_hero', false), variant('alt', 'Short copy', false)],
      },
    ],
  } as unknown as ExperimentResultsResponse;
}

function record(overrides: Partial<DecisionRecord> = {}): DecisionRecord {
  return {
    choice: 'ship',
    variant_id: 'hero',
    note: null,
    verdict: 'CONTINUE_TESTING',
    verdict_variant_id: null,
    criteria: CRITERIA,
    reasons: [],
    engine_version: '1.25.0',
    computed_at: '2026-12-25T09:00:00Z',
    recorded_at: RECORDED_AT,
    recorded_by: USER_ID,
    ...overrides,
  };
}

function signIn(role: string, extra: Record<string, unknown> = {}) {
  mockAuth.mockReturnValue({ user: { id: USER_ID, role, is_superuser: false, ...extra } });
}

function renderPanel(answer: Answer = {}) {
  return render(<RecordDecisionPanel experimentId={EXPERIMENT_ID} results={results(answer)} />);
}

const opener = () => screen.getByRole('button', { name: RECORD_DECISION });
const form = () => screen.getByTestId('record-decision-form');
const radio = (name: string) => screen.getByRole('radio', { name });
const save = () => screen.getByTestId('record-decision-save');
const disagreement = () => screen.getByTestId('record-decision-disagreement');

async function openForm() {
  fireEvent.click(opener());
  await waitFor(() => expect(form()).toBeInTheDocument());
}

async function submitWith(choice: string, note?: string) {
  await openForm();
  fireEvent.click(radio(choice));
  if (note !== undefined) {
    fireEvent.change(screen.getByLabelText(NOTE_LABEL), { target: { value: note } });
  }
  fireEvent.click(save());
}

const axeOptions: axe.RunOptions = { rules: { 'color-contrast': { enabled: false } } };
async function violations(node: Element) {
  const result = await axe.run(node, axeOptions);
  return result.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(' ')).join('; ')}`);
}

beforeEach(() => {
  mockedApiFetch.mockReset();
  mockAuth.mockReset();
  mockEffective.mockReset();
  mockEffective.mockReturnValue({ effective: undefined, loading: false });
});

describe('who is offered the panel', () => {
  it.each(['ADMIN', 'DEVELOPER'])('%s sees "Record a decision"', (role) => {
    signIn(role);
    renderPanel();
    expect(screen.getByTestId('record-decision')).toBeInTheDocument();
    expect(opener()).toBeInTheDocument();
  });

  it('a superuser sees it whatever the role', () => {
    signIn('VIEWER', { is_superuser: true });
    renderPanel();
    expect(opener()).toBeInTheDocument();
  });

  it.each(['ANALYST', 'VIEWER'])('%s does not see the panel at all', (role) => {
    signIn(role);
    renderPanel();
    expect(screen.queryByTestId('record-decision')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: RECORD_DECISION })).not.toBeInTheDocument();
  });

  it('nobody signed in sees nothing', () => {
    mockAuth.mockReturnValue(null);
    renderPanel();
    expect(screen.queryByTestId('record-decision')).not.toBeInTheDocument();
  });

  it('a custom role or grant with experiment update sees it; one without does not', () => {
    signIn('ANALYST');
    mockEffective.mockReturnValue({ effective: { experiment: ['read', 'update'] }, loading: false });
    const { unmount } = renderPanel();
    expect(opener()).toBeInTheDocument();
    unmount();

    mockEffective.mockReturnValue({ effective: { experiment: ['read'] }, loading: false });
    renderPanel();
    expect(screen.queryByTestId('record-decision')).not.toBeInTheDocument();
  });
});

describe('the experiment status', () => {
  it.each(['draft', 'archived'])('a %s experiment offers no panel (the API refuses it)', (status) => {
    signIn('ADMIN');
    renderPanel({ status });
    expect(screen.queryByTestId('record-decision')).not.toBeInTheDocument();
  });

  it.each(['active', 'paused', 'completed'])('a %s experiment offers it', (status) => {
    signIn('ADMIN');
    renderPanel({ status });
    expect(opener()).toBeInTheDocument();
  });
});

describe('the form', () => {
  beforeEach(() => signIn('DEVELOPER'));

  it('says recording changes nobody\'s traffic, and what a reload shows, before it is opened', () => {
    renderPanel();
    expect(screen.getByTestId('record-decision-traffic')).toHaveTextContent(RECORD_TRAFFIC_NOTE);
    expect(RECORD_TRAFFIC_NOTE).toBe(
      "Recording a decision changes nobody's traffic and does not change the experiment's status.",
    );
    expect(screen.getByTestId('record-decision-reload').textContent).toBe(RECORD_RELOAD_NOTE);
    expect(screen.getByRole('link', { name: 'history' })).toHaveAttribute(
      'href',
      '/admin/audit?entity_type=experiment&entity_id=exp-1',
    );
    // No live region speaks on page load.
    expect(screen.getByRole('status')).toHaveTextContent('');
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('offers "Ship <variant>" for each treatment and "Keep control", in a fieldset, none chosen', async () => {
    renderPanel();
    await openForm();
    const group = screen.getByRole('group', { name: CHOICE_LEGEND });
    const names = within(group)
      .getAllByRole('radio')
      .map((r) => r.closest('label')?.textContent);
    expect(names).toEqual(['Ship video_hero', 'Ship Short copy', 'Keep control']);
    within(group)
      .getAllByRole('radio')
      .forEach((r) => expect(r).not.toBeChecked());
    expect(save()).toBeDisabled();
    expect(within(form()).getByRole('textbox', { name: NOTE_LABEL })).toBeInTheDocument();
    expect(form()).toHaveAccessibleName(RECORD_DECISION);
    expect(form()).toHaveAccessibleDescription(RECORD_TRAFFIC_NOTE);
  });

  it('counts the note as the API does: in characters, an emoji being one', async () => {
    renderPanel();
    await openForm();
    const count = screen.getByTestId('record-decision-count');
    expect(count).toHaveTextContent('0 of 1,000 characters');
    const note = screen.getByLabelText(NOTE_LABEL);
    expect(note).toHaveAttribute('aria-describedby', count.id);

    fireEvent.change(note, { target: { value: 'abc' } });
    expect(count.textContent).toBe('3 of 1,000 characters');

    // 1,000 emoji: 2,000 UTF-16 units, 1,000 characters to the API.
    fireEvent.change(note, { target: { value: '😀'.repeat(1000) } });
    expect(count.textContent).toBe('1,000 of 1,000 characters');

    fireEvent.change(note, { target: { value: 'a'.repeat(1001) } });
    expect(count.textContent).toBe('1,001 of 1,000 characters: 1 over the limit');
  });
});

describe('the line when the choice differs from the verdict', () => {
  beforeEach(() => signIn('ADMIN'));

  it('with criteria, it names the checks\' verdict for any choice while they say continue testing', async () => {
    renderPanel({ decision: decision('CONTINUE_TESTING') });
    await openForm();
    expect(disagreement()).toHaveTextContent('');
    fireEvent.click(radio('Ship video_hero'));
    expect(disagreement().textContent).toBe(
      'This is not what the checks say: Continue testing. It will be recorded as your decision, with their verdict beside it.',
    );
    fireEvent.click(radio('Keep control'));
    expect(disagreement()).toHaveTextContent('This is not what the checks say: Continue testing.');
  });

  it('with criteria and a ship verdict, only the other choices differ', async () => {
    renderPanel({ decision: decision('SHIP_VARIANT', 'hero'), winning: 'hero' });
    await openForm();
    fireEvent.click(radio('Ship video_hero'));
    expect(disagreement().textContent).toBe('');
    fireEvent.click(radio('Ship Short copy'));
    expect(disagreement()).toHaveTextContent('This is not what the checks say: Ship video_hero.');
    fireEvent.click(radio('Keep control'));
    expect(disagreement()).toHaveTextContent('This is not what the checks say: Ship video_hero.');
  });

  it('with criteria, a ship is compared with the decision\'s variant, not the winning one', async () => {
    // Several treatments reach the target and the winner is not the one the
    // decision ships: the API records the decision's variant, so the page
    // compares with it.
    renderPanel({ decision: decision('SHIP_VARIANT', 'alt'), winning: 'hero' });
    await openForm();
    fireEvent.click(radio('Ship Short copy'));
    expect(disagreement().textContent).toBe('');
    fireEvent.click(radio('Ship video_hero'));
    expect(disagreement().textContent).toBe(
      'This is not what the checks say: Ship Short copy. It will be recorded as your decision, with their verdict beside it.',
    );
  });

  it('with criteria and keep control, a ship differs and keeping does not', async () => {
    renderPanel({ decision: decision('KEEP_CONTROL') });
    await openForm();
    fireEvent.click(radio('Keep control'));
    expect(disagreement().textContent).toBe('');
    fireEvent.click(radio('Ship Short copy'));
    expect(disagreement()).toHaveTextContent('This is not what the checks say: Keep control.');
  });

  it.each([
    ['null', { decision: null }],
    ['absent (an older server)', { omitDecision: true }],
  ])(
    'without criteria (decision %s), it compares with the results\' recommendation, the verdict the API records',
    async (_name, answer) => {
      renderPanel({ ...answer, recommendation: 'SHIP_VARIANT', winning: 'hero' });
      await openForm();
      fireEvent.click(radio('Ship video_hero'));
      expect(disagreement().textContent).toBe('');
      fireEvent.click(radio('Keep control'));
      expect(disagreement().textContent).toBe(
        'This is not what the results recommend: Ship video_hero. It will be recorded as your decision, with ' +
          'that recommendation beside it.',
      );
    },
  );
});

describe('saving', () => {
  beforeEach(() => signIn('DEVELOPER'));

  it('sends the choice and note, then shows the status line and the recorded line from the answer', async () => {
    mockedApiFetch.mockResolvedValueOnce(record({ note: 'Lift held for a week.' }));
    renderPanel();
    await submitWith('Ship video_hero', 'Lift held for a week.');

    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Decision recorded: Ship video_hero.'));
    expect(mockedApiFetch).toHaveBeenCalledTimes(1);
    expect(mockedApiFetch).toHaveBeenCalledWith(POST_PATH, {
      method: 'POST',
      json: { choice: 'ship', variant_id: 'hero', note: 'Lift held for a week.' },
    });
    expect(screen.getByTestId('record-decision-recorded-line').textContent).toBe(
      `Recorded: Ship video_hero, by you, ${RECORDED_AT_SHOWN}. The checks said: Continue testing.`,
    );
    expect(screen.getByTestId('record-decision-note').textContent).toBe('Why: Lift held for a week.');
    // The form closed, the opener is back, and focus is on the recorded line.
    expect(screen.queryByTestId('record-decision-form')).not.toBeInTheDocument();
    expect(opener()).toBeInTheDocument();
    await waitFor(() => expect(screen.getByTestId('record-decision-recorded')).toHaveFocus());
  });

  it('keeping the control sends no variant, and an empty or blank note as null', async () => {
    mockedApiFetch.mockResolvedValueOnce(record({ choice: 'keep_control', variant_id: null }));
    renderPanel();
    await submitWith('Keep control', '   ');
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Decision recorded: Keep control.'));
    expect(mockedApiFetch).toHaveBeenCalledWith(POST_PATH, {
      method: 'POST',
      json: { choice: 'keep_control', variant_id: null, note: null },
    });
    expect(screen.queryByTestId('record-decision-note')).not.toBeInTheDocument();
  });

  it('the recorded line says the verdict the API recorded, not the one the page showed', async () => {
    mockedApiFetch.mockResolvedValueOnce(record({ verdict: 'SHIP_VARIANT', verdict_variant_id: 'alt' }));
    renderPanel({ decision: decision('CONTINUE_TESTING') });
    await submitWith('Ship video_hero');
    await waitFor(() =>
      expect(screen.getByTestId('record-decision-recorded-line')).toHaveTextContent(
        'The checks said: Ship Short copy.',
      ),
    );
  });

  it('without criteria the recorded line names the recommendation', async () => {
    mockedApiFetch.mockResolvedValueOnce(
      record({ choice: 'keep_control', variant_id: null, criteria: null, verdict: 'KEEP_CONTROL' }),
    );
    renderPanel({ decision: null, recommendation: 'KEEP_CONTROL' });
    await submitWith('Keep control');
    await waitFor(() =>
      expect(screen.getByTestId('record-decision-recorded-line').textContent).toBe(
        `Recorded: Keep control, by you, ${RECORDED_AT_SHOWN}. The results recommended: Keep control.`,
      ),
    );
  });

  it('criteria that could not be read: the line before the save and the recorded line use the same words', async () => {
    // The API answers a decision whose criteria are null and an INCONCLUSIVE
    // verdict; the record it stores then has criteria null as well.
    mockedApiFetch.mockResolvedValueOnce(
      record({ choice: 'keep_control', variant_id: null, criteria: null, verdict: 'INCONCLUSIVE' }),
    );
    renderPanel({ decision: { ...decision('INCONCLUSIVE'), criteria: null, reasons: [] } });
    await openForm();
    fireEvent.click(radio('Keep control'));
    expect(disagreement().textContent).toBe(
      'This is not what the results recommend: Inconclusive. It will be recorded as your decision, with that ' +
        'recommendation beside it.',
    );
    fireEvent.click(save());
    await waitFor(() =>
      expect(screen.getByTestId('record-decision-recorded-line').textContent).toBe(
        `Recorded: Keep control, by you, ${RECORDED_AT_SHOWN}. The results recommended: Inconclusive.`,
      ),
    );
  });

  it('shows a note holding markup as literal text, never as HTML', async () => {
    const markup = '<img src=x onerror="alert(1)"><b>bold</b><script>alert(2)</script>';
    mockedApiFetch.mockResolvedValueOnce(record({ note: markup }));
    renderPanel();
    await submitWith('Ship video_hero', markup);
    const shown = await screen.findByTestId('record-decision-note');
    expect(shown.textContent).toBe(`Why: ${markup}`);
    const recorded = screen.getByTestId('record-decision-recorded');
    expect(recorded.querySelector('img, b, script')).toBeNull();
    expect(shown.children).toHaveLength(0);
  });

  it('sends once while the request is out, and Cancel and Escape do nothing then', async () => {
    let answer: (value: DecisionRecord) => void = () => undefined;
    mockedApiFetch.mockReturnValueOnce(new Promise<DecisionRecord>((resolve) => (answer = resolve)));
    renderPanel();
    await submitWith('Ship video_hero');
    expect(save()).toHaveTextContent('Recording…');
    expect(save()).toHaveAttribute('aria-disabled', 'true');
    fireEvent.click(save());
    fireEvent.click(screen.getByTestId('record-decision-cancel'));
    fireEvent.keyDown(form(), { key: 'Escape' });
    expect(form()).toBeInTheDocument();
    expect(mockedApiFetch).toHaveBeenCalledTimes(1);
    await act(async () => answer(record()));
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Decision recorded: Ship video_hero.'));
  });

  it('a reload shows no recorded line: nothing serves the latest decision on page load', async () => {
    mockedApiFetch.mockResolvedValueOnce(record());
    const { unmount } = renderPanel();
    await submitWith('Ship video_hero');
    await screen.findByTestId('record-decision-recorded');
    unmount();

    renderPanel();
    expect(screen.queryByTestId('record-decision-recorded')).not.toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveTextContent('');
    expect(screen.getByTestId('record-decision-reload').textContent).toBe(RECORD_RELOAD_NOTE);
  });

  it('a second save with the same choice is announced again', async () => {
    mockedApiFetch.mockResolvedValueOnce(record()).mockResolvedValueOnce(record());
    renderPanel();
    await submitWith('Ship video_hero');
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Decision recorded: Ship video_hero.'));
    await openForm();
    expect(screen.getByRole('status')).toHaveTextContent('');
    fireEvent.click(radio('Ship video_hero'));
    fireEvent.click(save());
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Decision recorded: Ship video_hero.'));
    expect(mockedApiFetch).toHaveBeenCalledTimes(2);
  });
});

describe('the fixed error copy', () => {
  beforeEach(() => signIn('DEVELOPER'));

  const demoSentence = 'This is a read-only demo: creating and changing things is turned off.';
  const CASES: Array<[string, ApiError, string]> = [
    ['403', new ApiError({ status: 403, detail: 'Not enough permissions' }), DECISION_ERROR_COPY[403]],
    [
      '400, a draft',
      new ApiError({ status: 400, detail: 'Cannot record a decision for experiments in draft status' }),
      DECISION_ERROR_COPY.draft,
    ],
    [
      '400, archived',
      new ApiError({ status: 400, detail: 'Cannot record a decision for experiments in archived status' }),
      DECISION_ERROR_COPY.archived,
    ],
    ['404', new ApiError({ status: 404, detail: 'Experiment not found' }), DECISION_ERROR_COPY[404]],
    [
      '422',
      new ApiError({
        status: 422,
        detail: [{ loc: ['body', 'note'], msg: 'String should have at most 1000 characters', type: 'string_too_long' }],
      }),
      DECISION_ERROR_COPY[422],
    ],
    ['500', new ApiError({ status: 500, detail: 'Could not record the decision' }), DECISION_ERROR_COPY.fallback],
    ['no answer', new ApiError({ status: 0, detail: 'unreachable' }), DECISION_ERROR_COPY.fallback],
    [
      'a time-out',
      new ApiError({ status: 0, message: 'timed out', timedOut: true, outcomeUnknown: true }),
      DECISION_ERROR_COPY.unknown,
    ],
    [
      'the read-only demo',
      new ApiError({ status: 403, detail: { code: 'demo_read_only', message: demoSentence } }),
      demoSentence,
    ],
  ];

  it.each(CASES)('%s: the panel\'s own sentence as an alert, nothing claimed recorded', async (_name, err, copy) => {
    mockedApiFetch.mockRejectedValueOnce(err);
    renderPanel();
    await submitWith('Ship video_hero', 'Why not');
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toBe(copy);
    expect(screen.getByRole('status')).toHaveTextContent('');
    expect(screen.queryByTestId('record-decision-recorded')).not.toBeInTheDocument();
    // The form stays, with what was typed, to fix and send again.
    expect(radio('Ship video_hero')).toBeChecked();
    expect(screen.getByLabelText(NOTE_LABEL)).toHaveValue('Why not');
  });

  it('pins the copy the plan fixes', () => {
    expect(DECISION_ERROR_COPY[422]).toBe(
      'The decision was not accepted. Choose what you decided, and keep the note to 1,000 characters.',
    );
    expect(DECISION_ERROR_COPY[403]).toBe(
      'Recording a decision needs permission to change experiments, which the ADMIN and DEVELOPER roles have.',
    );
    expect(DECISION_ERROR_COPY.draft).toBe('A draft has no results to decide on. Start the experiment first.');
    expect(DECISION_ERROR_COPY[404]).toBe('This experiment no longer exists.');
    expect(DECISION_ERROR_COPY.fallback).toBe('Could not record the decision. Try again.');
    // True right after an earlier save in the same visit, whose line is still shown.
    expect(DECISION_ERROR_COPY.unknown).toBe(
      'The API did not answer in time, so the decision may or may not have been recorded. ' +
        "Check the experiment's history before you record it again.",
    );
    // Who sees what in the history: the audit log's own rule.
    expect(RECORD_RELOAD_NOTE).toBe(
      "Each decision is kept in the experiment's history: you see the ones you recorded, and the ADMIN and " +
        "ANALYST roles see everyone's. This page shows one only right after it is recorded.",
    );
  });

  it('never shows the server\'s text: an unknown 400 gets the fallback', () => {
    expect(decisionErrorCopy(new ApiError({ status: 400, detail: 'Something else entirely' }))).toBe(
      DECISION_ERROR_COPY.fallback,
    );
    expect(decisionErrorCopy(new Error('boom'))).toBe(DECISION_ERROR_COPY.fallback);
  });

  it('an answer that cannot be read is a decision recorded, and says it cannot be shown', async () => {
    mockedApiFetch.mockRejectedValueOnce(new ApiError({ status: 200, detail: 'x', unreadableAnswer: true }));
    renderPanel();
    await submitWith('Ship video_hero');
    await waitFor(() => expect(screen.getByRole('status').textContent).toBe(DECISION_RECORDED));
    expect(screen.getByTestId('record-decision-recorded').textContent).toBe(RECORDED_UNREADABLE);
    expect(screen.queryByTestId('record-decision-recorded-line')).not.toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });
});

describe('focus and the keyboard', () => {
  beforeEach(() => signIn('ADMIN'));

  it('opening moves focus to the first choice; Cancel closes, sends nothing and gives focus back', async () => {
    renderPanel();
    opener().focus();
    await openForm();
    await waitFor(() => expect(radio('Ship video_hero')).toHaveFocus());
    fireEvent.click(radio('Keep control'));
    fireEvent.click(screen.getByTestId('record-decision-cancel'));
    expect(screen.queryByTestId('record-decision-form')).not.toBeInTheDocument();
    await waitFor(() => expect(opener()).toHaveFocus());
    expect(mockedApiFetch).not.toHaveBeenCalled();
  });

  it('Escape cancels and gives focus back too', async () => {
    renderPanel();
    opener().focus();
    await openForm();
    fireEvent.keyDown(radio('Ship video_hero'), { key: 'Escape' });
    expect(screen.queryByTestId('record-decision-form')).not.toBeInTheDocument();
    await waitFor(() => expect(opener()).toHaveFocus());
  });

  it('records with the keyboard alone', async () => {
    mockedApiFetch.mockResolvedValueOnce(record({ choice: 'keep_control', variant_id: null, note: 'Rolled back' }));
    const user = userEvent.setup();
    renderPanel();
    // The history link, then the opener.
    await user.tab();
    expect(screen.getByRole('link', { name: 'history' })).toHaveFocus();
    await user.tab();
    expect(opener()).toHaveFocus();
    await user.keyboard('{Enter}');
    await waitFor(() => expect(radio('Ship video_hero')).toHaveFocus());
    radio('Keep control').focus();
    await user.keyboard(' ');
    expect(radio('Keep control')).toBeChecked();
    const note = screen.getByLabelText(NOTE_LABEL);
    for (let i = 0; i < 5 && document.activeElement !== note; i += 1) await user.tab();
    expect(note).toHaveFocus();
    await user.keyboard('Rolled back');
    await user.tab();
    expect(save()).toHaveFocus();
    await user.keyboard('{Enter}');
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Decision recorded: Keep control.'));
    expect(mockedApiFetch).toHaveBeenCalledWith(POST_PATH, {
      method: 'POST',
      json: { choice: 'keep_control', variant_id: null, note: 'Rolled back' },
    });
    await waitFor(() => expect(screen.getByTestId('record-decision-recorded')).toHaveFocus());
  });
});

describe('axe', () => {
  beforeEach(() => signIn('ADMIN'));

  it('finds nothing closed, open with a disagreement and an error, and after a save', async () => {
    mockedApiFetch
      .mockRejectedValueOnce(new ApiError({ status: 403, detail: 'Not enough permissions' }))
      .mockResolvedValueOnce(record({ note: 'Because' }));
    renderPanel();
    const panel = screen.getByTestId('record-decision');
    expect(await violations(panel)).toEqual([]);

    await submitWith('Keep control', 'Because');
    await screen.findByRole('alert');
    expect(disagreement().textContent).not.toBe('');
    expect(await violations(panel)).toEqual([]);

    fireEvent.click(radio('Ship video_hero'));
    fireEvent.click(save());
    await screen.findByTestId('record-decision-recorded');
    expect(await violations(panel)).toEqual([]);
  });
});

describe('the verdict in words', () => {
  it('is the decision card’s own, so the panel and the card cannot drift apart', () => {
    for (const verdict of ['KEEP_CONTROL', 'CONTINUE_TESTING', 'INCONCLUSIVE'] as const) {
      expect(verdictWords(verdict, null)).toBe(VERDICT_WORDS[verdict]);
    }
    expect(verdictWords('SHIP_VARIANT', 'video_hero')).toBe(`${VERDICT_WORDS.SHIP_VARIANT} video_hero`);
  });
});
