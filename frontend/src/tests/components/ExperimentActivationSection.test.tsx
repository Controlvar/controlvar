/**
 * The activation event (beta, #2599) on an experiment's page: set, changed
 * and removed on a draft by whoever may change it; read-only after the start
 * and for everyone else; and "saved" only when the answer carries it.
 */
import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import axe from 'axe-core';
import { apiFetch } from '@/services/api';
import {
  ACTIVATION_REFUSED,
  ACTIVATION_SAVED,
  ExperimentActivationSection,
} from '@/components/experiments/ExperimentActivationSection';
import {
  ACTIVATION_BANDIT_LINE,
  ACTIVATION_HELP,
  ACTIVATION_NOT_SAVED,
  activationProblem,
} from '@/utils/activationEvent';
import { Experiment } from '@/types/experiments';
import { apiError } from '../pages/helpers/apiMock';

jest.mock('@/services/api', () => ({
  ...jest.requireActual('@/services/api'),
  apiFetch: jest.fn(),
}));

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;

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
    metrics: [
      { id: 'm-1', name: 'Checkout', event_name: 'checkout', metric_type: 'conversion', is_primary: true },
    ],
    activation_event_name: 'cart_view',
    ...overrides,
  };
}

function show(overrides: Partial<Experiment> = {}, mayChange = true) {
  const onSaved = jest.fn();
  const view = render(
    <ExperimentActivationSection experiment={experiment(overrides)} mayChange={mayChange} onSaved={onSaved} />,
  );
  return { ...view, onSaved };
}

const type = (value: string) =>
  fireEvent.change(screen.getByTestId('activation-settings-event'), { target: { value } });
const save = () => fireEvent.click(screen.getByTestId('activation-settings-save'));

beforeEach(() => mockedApiFetch.mockReset());

it('shows what is stored, with the warning about which event to pick', async () => {
  const { container } = show();
  expect(screen.getByTestId('activation-settings-view')).toHaveTextContent(
    "Saved now: Counted from each user's first cart_view.",
  );
  expect(screen.getByLabelText('Activation event (optional, beta)')).toHaveValue('cart_view');
  expect(screen.getByText(ACTIVATION_HELP)).toBeInTheDocument();
  expect(screen.getByTestId('activation-settings-save')).toBeDisabled();
  const found = await axe.run(container, { rules: { 'color-contrast': { enabled: false } } });
  expect(found.violations).toEqual([]);
});

it.each([
  ['a changed event, trimmed', ' page_view ', 'page_view'],
  ['an empty field, as null', '', null],
])('saves %s', async (_name, typed, sent) => {
  mockedApiFetch.mockResolvedValue(experiment({ activation_event_name: sent }));
  const { onSaved } = show();
  type(typed);
  save();
  expect(await screen.findByTestId('activation-settings-saved')).toHaveTextContent(ACTIVATION_SAVED);
  expect(mockedApiFetch).toHaveBeenCalledWith('/api/v1/experiments/exp-1', {
    method: 'PUT',
    json: { activation_event_name: sent },
  });
  expect(onSaved).toHaveBeenCalledTimes(1);
});

it('an answer without the event sent is an error, never "saved"', async () => {
  const answer = experiment();
  delete answer.activation_event_name;
  mockedApiFetch.mockResolvedValue(answer);
  show();
  type('page_view');
  save();
  expect(await screen.findByTestId('activation-settings-error')).toHaveTextContent(ACTIVATION_NOT_SAVED);
  expect(screen.queryByTestId('activation-settings-saved')).toBeNull();
});

it('an event a metric counts is refused at the field, and nothing is sent', () => {
  show();
  type('checkout');
  expect(screen.getByTestId('activation-settings-event-error')).toHaveTextContent(
    'The metric "Checkout" counts this event.',
  );
  save();
  expect(mockedApiFetch).not.toHaveBeenCalled();
});

it("the API's refusal is said in the page's words", async () => {
  mockedApiFetch.mockRejectedValue(apiError(422, 'server text'));
  show();
  type('page_view');
  save();
  await waitFor(() =>
    expect(screen.getByTestId('activation-settings-error')).toHaveTextContent(ACTIVATION_REFUSED),
  );
  expect(screen.queryByText(/server text/)).toBeNull();
});

it.each([
  ['after the start', { status: 'active' as const }, true],
  ['for someone who may not change it', {}, false],
])('is read-only %s', (_name, overrides, mayChange) => {
  show(overrides, mayChange);
  expect(screen.getByTestId('activation-settings-view')).toHaveTextContent(
    /^Counted from each user's first cart_view\.$/,
  );
  expect(screen.queryByTestId('activation-settings-event')).toBeNull();
});

it('says that every user is counted when there is none, that a bandit has none, and nothing for an older server', () => {
  const none = show({ status: 'active', activation_event_name: null });
  expect(screen.getByTestId('activation-settings-view')).toHaveTextContent('None: every assigned user is counted.');
  none.unmount();
  const bandit = show({ experiment_type: 'bandit', activation_event_name: null });
  expect(screen.getByTestId('activation-settings-bandit')).toHaveTextContent(ACTIVATION_BANDIT_LINE);
  bandit.unmount();
  const { container } = show({ activation_event_name: undefined });
  expect(container).toBeEmptyDOMElement();
});

it('compares the event with every event of every metric', () => {
  const metrics = [
    { name: 'Funnel', event_name: 'a', definition: { steps: ['a', 'b'] } },
    {
      name: 'Ratio',
      event_name: 'reserved',
      definition: {
        numerator: { event_name: 'paid', value: 'sum' },
        denominator: { event_name: 'order', value: 'count' },
      },
    },
    { name: '', event_name: 'plain' },
  ];
  const named = (event: string) => /^The metric "(.*?)"/.exec(activationProblem(event, metrics) ?? '')?.[1];
  expect(['a', ' b ', 'paid', 'order', 'plain'].map(named)).toEqual([
    'Funnel',
    'Funnel',
    'Ratio',
    'Ratio',
    'Unnamed metric',
  ]);
  expect(activationProblem('cart_view', metrics)).toBeNull();
  expect(activationProblem('  ', metrics)).toBeNull();
  expect(activationProblem('x'.repeat(101), metrics)).toMatch(/100 characters/);
});
