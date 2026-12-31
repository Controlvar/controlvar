/**
 * The activation event (beta, #2599) in the new-experiment form, both views:
 * sent only when typed, never for a bandit; refused at its field when a
 * metric counts it; said on the Review step; and the echo check, because a
 * server that drops it counts every assigned user.
 */
import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import NewExperimentPage from '@/pages/experiments/new';
import { apiFetch } from '@/services/api';
import { buildCreatePayload, INITIAL_FORM_STATE } from '@/components/experiments/new/formState';
import { STEP_HEADINGS } from '@/components/experiments/new/Wizard';
import { ACTIVATION_BANDIT_LINE, ACTIVATION_NOT_SAVED_CREATE } from '@/utils/activationEvent';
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
const posts = () =>
  mockedApiFetch.mock.calls
    .filter(([, o]) => o?.method === 'POST')
    .map(([, o]) => o?.json as Record<string, unknown>);
const setValue = (testId: string, value: string) =>
  fireEvent.change(screen.getByTestId(testId), { target: { value } });
const next = () => fireEvent.click(screen.getByTestId('wizard-next'));

function open(query: Record<string, string>, echo = true) {
  const search = new URLSearchParams(query).toString();
  mockRouter = makeRouter({
    pathname: '/experiments/new',
    asPath: `/experiments/new${search ? `?${search}` : ''}`,
    query,
    isReady: true,
  });
  mockedApiFetch.mockReset();
  mockedApiFetch.mockImplementation(
    routedApi([
      {
        method: 'POST',
        path: '/api/v1/experiments',
        handler: (_path, options) => {
          const { activation_event_name: event, ...body } = (options?.json ?? {}) as Record<string, unknown>;
          return { ...body, id: 'exp-9', status: 'draft', ...(echo ? { activation_event_name: event ?? null } : {}) };
        },
      },
    ]) as unknown as typeof apiFetch,
  );
  render(<NewExperimentPage />);
}

it('guided setup: refused at its field when a metric counts it, else reviewed and sent', async () => {
  open({});
  next();
  setValue('experiment-name', 'Checkout');
  next();
  next();
  setValue('activation-event', 'conversion');
  next();
  expect(screen.getByTestId('wizard-step-heading')).toHaveTextContent(STEP_HEADINGS.estimate);
  expect(screen.getByTestId('activation-event-error')).toHaveTextContent(/^The metric "Conversion" counts this event/);
  expect(screen.getByTestId('activation-event')).toHaveFocus();
  setValue('activation-event', ' cart_view ');
  next();
  expect(screen.getByTestId('review-activation-event')).toHaveTextContent(
    "Counted from each user's first cart_view.",
  );
  fireEvent.click(screen.getByTestId('wizard-create'));
  await waitFor(() => expect(mockRouter.push).toHaveBeenCalledWith('/experiments/exp-9'));
  expect(posts()[0].activation_event_name).toBe('cart_view');
});

it('the single-page form: an empty field sends no key, and a refused event sends nothing', async () => {
  open({ advanced: '' });
  setValue('experiment-name', 'Checkout');
  setValue('activation-event', 'conversion');
  fireEvent.click(screen.getByTestId('submit-experiment'));
  expect(screen.getByTestId('activation-event')).toHaveFocus();
  expect(posts()).toHaveLength(0);
  setValue('activation-event', '');
  fireEvent.click(screen.getByTestId('submit-experiment'));
  await waitFor(() => expect(mockRouter.push).toHaveBeenCalledWith('/experiments/exp-9'));
  expect(posts()[0]).not.toHaveProperty('activation_event_name');
});

it('says it was not saved, once created, when the answer does not carry it', async () => {
  open({ advanced: '' }, false);
  setValue('experiment-name', 'Checkout');
  setValue('activation-event', 'cart_view');
  fireEvent.click(screen.getByTestId('submit-experiment'));
  expect(await screen.findByText(ACTIVATION_NOT_SAVED_CREATE)).toBeInTheDocument();
  expect(mockRouter.push).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId('submit-experiment'));
  expect(posts()).toHaveLength(1);
});

it('a bandit has none: a line says so, and one typed before is not sent', async () => {
  open({});
  fireEvent.click(screen.getByTestId('wizard-type-bandit'));
  next();
  setValue('experiment-name', 'Checkout');
  next();
  next();
  expect(screen.getByTestId('activation-event-bandit')).toHaveTextContent(ACTIVATION_BANDIT_LINE);
  expect(screen.queryByTestId('activation-event')).toBeNull();
  const typed = { ...INITIAL_FORM_STATE, activationEvent: 'cart_view' };
  expect(buildCreatePayload(typed)).toHaveProperty('activation_event_name', 'cart_view');
  expect(buildCreatePayload({ ...typed, type: 'bandit' })).not.toHaveProperty('activation_event_name');
});
