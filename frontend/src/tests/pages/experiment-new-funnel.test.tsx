/**
 * Creating an experiment with a funnel metric (beta, #2599) through
 * `/experiments/new`: what is sent, and the echo check on the answer. A server
 * that does not know a funnel's steps answers without them: the page says so
 * and does not offer to create the experiment again.
 */
import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import NewExperimentPage from '@/pages/experiments/new';
import { apiFetch } from '@/services/api';
import { FUNNEL_NOT_SAVED_CREATE } from '@/utils/funnel';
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

// A resolved, non-superuser DEVELOPER: with no user the page offers creation
// to anyone.
jest.mock('@/contexts/AuthContext', () => ({
  useOptionalAuth: () => ({ user: { role: 'DEVELOPER', is_superuser: false } }),
}));

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;
const posts = () => mockedApiFetch.mock.calls.filter(([, o]) => o?.method === 'POST');
const setValue = (testId: string, value: string) =>
  fireEvent.change(screen.getByTestId(testId), { target: { value } });

function open(metrics?: unknown) {
  mockRouter = makeRouter({
    pathname: '/experiments/new',
    asPath: '/experiments/new?advanced=',
    query: { advanced: '' },
    isReady: true,
  });
  mockedApiFetch.mockReset();
  mockedApiFetch.mockImplementation(
    routedApi([
      { method: 'POST', path: '/api/v1/experiments', handler: () => ({ id: 'exp-9', status: 'draft', metrics }) },
    ]) as unknown as typeof apiFetch,
  );
  render(<NewExperimentPage />);
  setValue('experiment-name', 'Checkout');
  setValue('metric-name-0', 'Purchase funnel');
  setValue('metric-event-0', 'cart_view');
  setValue('metric-type-0', 'funnel');
}

const DEFINITION = { steps: ['cart_view', 'purchase'] };

it('sends the steps, and opens the experiment when the answer carries them', async () => {
  open([{ name: 'Purchase funnel', metric_type: 'funnel', definition: DEFINITION }]);
  setValue('metric-0-step-1', 'purchase');
  fireEvent.click(screen.getByTestId('submit-experiment'));
  await waitFor(() => expect(mockRouter.push).toHaveBeenCalledWith('/experiments/exp-9'));
  expect((posts()[0][1] as { json: { metrics: unknown[] } }).json.metrics[0]).toMatchObject({
    event_name: 'cart_view',
    metric_type: 'funnel',
    definition: DEFINITION,
  });
});

it.each([[undefined], [[{ name: 'Purchase funnel', metric_type: 'conversion' }]], [[{ name: 'Purchase funnel', metric_type: 'funnel', definition: null }]]])(
  'says the steps were not saved, once created, when the answer carries %j',
  async (metrics) => {
    open(metrics);
    setValue('metric-0-step-1', 'purchase');
    fireEvent.click(screen.getByTestId('submit-experiment'));
    expect(await screen.findByText(FUNNEL_NOT_SAVED_CREATE)).toBeInTheDocument();
    expect(mockRouter.push).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId('submit-experiment'));
    expect(posts()).toHaveLength(1);
  },
);

it('a step with no event name is refused at its box, and nothing is sent', () => {
  open();
  fireEvent.click(screen.getByTestId('submit-experiment'));
  expect(screen.getByTestId('metric-0-step-1')).toHaveFocus();
  expect(screen.getByTestId('metric-0-step-1')).toHaveAttribute('aria-invalid', 'true');
  expect(posts()).toHaveLength(0);
});
