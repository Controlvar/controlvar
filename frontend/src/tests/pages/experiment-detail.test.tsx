import React from 'react';
import { act, cleanup, render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import axe from 'axe-core';
import ExperimentDetailPage, { ACTIONS_BY_STATUS, keepOwnerName } from '@/pages/experiments/[id]';
import { UNARCHIVE_REFUSED, offersUnarchive, unarchiveErrorMessage } from '@/utils/experimentUnarchive';
import { ApiError } from '@/services/api';
import { ModulesProvider } from '@/contexts/ModulesContext';
import { apiFetch } from '@/services/api';
import { docsUrl } from '@/services/docs';
import { Experiment } from '@/types/experiments';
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

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;

const BASE_EXPERIMENT: Experiment = {
  id: 'exp-1',
  name: 'Checkout button colour',
  key: 'checkout-button-colour',
  description: 'Blue vs green CTA',
  hypothesis: 'Blue converts better',
  experiment_type: 'a_b',
  status: 'draft',
  targeting_rules: null,
  tags: null,
  owner_id: 'user-1',
  start_date: null,
  end_date: null,
  created_at: '2026-09-01T10:00:00Z',
  updated_at: '2026-09-01T10:00:00Z',
  variants: [
    { id: 'v-1', name: 'Control', is_control: true, traffic_allocation: 50 },
    { id: 'v-2', name: 'Blue CTA', is_control: false, traffic_allocation: 50, description: 'Blue button' },
  ],
  metrics: [
    { id: 'm-1', name: 'Purchase', event_name: 'purchase', metric_type: 'conversion', is_primary: true },
    { id: 'm-2', name: 'Revenue', event_name: 'purchase', metric_type: 'revenue', is_primary: false },
  ],
};

function experiment(overrides: Partial<Experiment> = {}): Experiment {
  return { ...BASE_EXPERIMENT, ...overrides };
}

function install(current: Experiment) {
  let state = current;
  const transition = (status: Experiment['status']) => () => {
    state = { ...state, status };
    return state;
  };
  mockedApiFetch.mockImplementation(
    routedApi([
      { path: '/api/v1/experiments/exp-1', handler: () => state },
      { method: 'POST', path: '/api/v1/experiments/exp-1/start', handler: transition('active') },
      { method: 'POST', path: '/api/v1/experiments/exp-1/pause', handler: transition('paused') },
      { method: 'POST', path: '/api/v1/experiments/exp-1/complete', handler: transition('completed') },
      { method: 'POST', path: '/api/v1/experiments/exp-1/archive', handler: transition('archived') },
      { method: 'POST', path: '/api/v1/experiments/exp-1/unarchive', handler: transition('completed') },
    ]) as unknown as typeof apiFetch,
  );
}

const calledWith = (method: string, path: string) =>
  mockedApiFetch.mock.calls.some(
    ([p, o]) => p === path && ((o?.method ?? 'GET').toUpperCase() === method),
  );

beforeEach(() => {
  mockedApiFetch.mockReset();
  mockUseAuth.mockReturnValue({
    user: { id: 'user-1', email: 'admin@demo.com', username: 'admin', role: 'ADMIN' },
    status: 'authenticated',
  });
});

describe('ExperimentDetailPage: every state has one h1 that names it', () => {
  it('loading', () => {
    mockedApiFetch.mockImplementation(
      routedApi([
        { path: '/api/v1/experiments/exp-1', handler: () => new Promise(() => undefined) },
      ]) as unknown as typeof apiFetch,
    );
    render(<ExperimentDetailPage />);
    expect(screen.getAllByRole('heading', { level: 1 }).map((h) => h.textContent)).toEqual(['Loading experiment…']);
  });

  it.each([
    [404, 'experiment-not-found', 'Experiment not found'],
    [0, 'experiment-error', 'Could not load this experiment'],
  ])('an answer of %s', async (status, testId, text) => {
    mockedApiFetch.mockImplementation(
      routedApi([
        {
          path: '/api/v1/experiments/exp-1',
          handler: () => {
            throw apiError(status, "Can't reach the API");
          },
        },
      ]) as unknown as typeof apiFetch,
    );
    render(<ExperimentDetailPage />);
    await screen.findByTestId(testId);
    expect(screen.getAllByRole('heading', { level: 1 }).map((h) => h.textContent)).toEqual([text]);
  });
});

describe('ACTIONS_BY_STATUS', () => {
  it('mirrors the backend lifecycle guards', () => {
    expect(ACTIONS_BY_STATUS.draft).toEqual(['start']);
    expect(ACTIONS_BY_STATUS.active).toEqual(['pause', 'complete']);
    expect(ACTIONS_BY_STATUS.paused).toEqual(['start', 'complete']);
    expect(ACTIONS_BY_STATUS.completed).toEqual(['archive']);
    expect(ACTIONS_BY_STATUS.archived).toEqual(['unarchive']);
  });
});

describe('ExperimentDetailPage — rendering', () => {
  it('names its scrollable Variants area and reaches it by keyboard', async () => {
    install(experiment());
    render(<ExperimentDetailPage />);
    const region = await screen.findByRole('region', { name: 'Variants' });
    expect(region).toHaveAttribute('tabindex', '0');
    expect(within(region).getByTestId('variants-table')).toBeInTheDocument();
  });

  it('shows the header, variants, metrics and owner', async () => {
    install(experiment());
    render(<ExperimentDetailPage />);

    expect(screen.getByTestId('experiment-loading')).toBeInTheDocument();
    expect(await screen.findByTestId('experiment-detail')).toBeInTheDocument();

    expect(screen.getByTestId('experiment-name')).toHaveTextContent('Checkout button colour');
    expect(screen.getByTestId('experiment-key')).toHaveTextContent('checkout-button-colour');
    expect(screen.getByTestId('experiment-status')).toHaveTextContent('Draft');
    expect(screen.getByTestId('experiment-type')).toHaveTextContent('A/B Test');
    expect(screen.getByTestId('experiment-owner')).toHaveTextContent('You (admin@demo.com)');
    expect(screen.getByTestId('experiment-description')).toHaveTextContent('Blue vs green CTA');
    expect(screen.getByTestId('experiment-hypothesis')).toHaveTextContent('Blue converts better');

    const rows = within(screen.getByTestId('variants-table')).getAllByTestId('variant-row');
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent('Control');
    expect(rows[0]).toHaveTextContent('50%');
    expect(rows[1]).toHaveTextContent('Blue CTA');
    expect(rows[1]).toHaveTextContent('Treatment');

    const metrics = within(screen.getByTestId('metrics-list')).getAllByTestId('metric-row');
    expect(metrics).toHaveLength(2);
    expect(metrics[0]).toHaveTextContent('Purchase');
    expect(metrics[0]).toHaveTextContent('Primary');
    expect(metrics[0]).toHaveTextContent('purchase');
    expect(metrics[1]).not.toHaveTextContent('Primary');

    expect(screen.getByTestId('sdk-hint')).toHaveTextContent('"experiment_key": "checkout-button-colour"');
  });

  it('shows a truncated owner id for experiments owned by someone else', async () => {
    install(experiment({ owner_id: '0f9e8d7c-6b5a-4c3d-2e1f-0a9b8c7d6e5f' }));
    render(<ExperimentDetailPage />);
    expect(await screen.findByTestId('experiment-owner')).toHaveTextContent('0f9e8d7c…');
  });

  it('shows "No owner" when the creator\'s account was removed (owner_id null)', async () => {
    // The API answers `owner_id: null` for such an experiment. The page
    // prints a fixed text rather than a short id, and it is nobody's, not
    // even the signed-in user's.
    install(experiment({ owner_id: null }));
    render(<ExperimentDetailPage />);
    const owner = await screen.findByTestId('experiment-owner');
    expect(owner).toHaveTextContent('No owner');
    expect(owner).not.toHaveTextContent('You (');
    expect(owner).not.toHaveAttribute('title');
  });

  it('renders an empty metrics hint when there are none', async () => {
    install(experiment({ metrics: [] }));
    render(<ExperimentDetailPage />);
    expect(await screen.findByTestId('metrics-empty')).toBeInTheDocument();
  });

  it('disables "View results" for drafts and links it otherwise', async () => {
    install(experiment({ status: 'draft' }));
    const { unmount } = render(<ExperimentDetailPage />);
    expect(await screen.findByTestId('view-results-disabled')).toBeInTheDocument();
    expect(screen.queryByTestId('view-results')).not.toBeInTheDocument();
    unmount();

    install(experiment({ status: 'active' }));
    render(<ExperimentDetailPage />);
    const link = await screen.findByTestId('view-results');
    expect(link).toHaveAttribute('href', '/results/exp-1');
  });
});

describe("ExperimentDetailPage — the owner's name (#921)", () => {
  // Only GET /experiments/{id} names the owner. As on the server, the
  // lifecycle routes and the edit and targeting saves here answer with an
  // experiment that has no `owner_name` key, so the page has to keep the
  // name it read.
  const OWNER_ID = '0f9e8d7c-6b5a-4c3d-2e1f-0a9b8c7d6e5f';
  const BUILDER_RULES = {
    logical_operator: 'AND',
    groups: [
      {
        logical_operator: 'AND',
        conditions: [{ attribute: 'user.country', operator: 'in', value: ['US', 'CA'] }],
      },
    ],
  };

  function withoutName(current: Experiment): Experiment {
    const copy = { ...current };
    delete copy.owner_name;
    return copy;
  }

  /** `afterStart` is what else POST /start changes in the experiment. */
  function installAsServer(current: Experiment, afterStart: Partial<Experiment> = {}) {
    let state = current;
    mockedApiFetch.mockImplementation(
      routedApi([
        { path: '/api/v1/experiments/exp-1', handler: () => state },
        {
          method: 'POST',
          path: '/api/v1/experiments/exp-1/start',
          handler: () => {
            state = { ...state, status: 'active', ...afterStart };
            return withoutName(state);
          },
        },
        {
          method: 'PUT',
          path: '/api/v1/experiments/exp-1',
          handler: (_path, options) => {
            state = { ...state, ...(options.json as Partial<Experiment>) };
            return withoutName(state);
          },
        },
      ]) as unknown as typeof apiFetch,
    );
  }

  async function renderNamed(
    overrides: Partial<Experiment> = {},
    afterStart: Partial<Experiment> = {},
  ) {
    installAsServer(
      experiment({ owner_id: OWNER_ID, owner_name: 'Jane Doe', ...overrides }),
      afterStart,
    );
    render(<ExperimentDetailPage />);
    await screen.findByTestId('experiment-detail');
    return screen.getByTestId('experiment-owner');
  }

  it('shows the name to a reader who is not the owner, with the id on hover', async () => {
    const owner = await renderNamed();
    expect(owner).toHaveTextContent(/^Jane Doe$/);
    expect(owner).toHaveAttribute('title', OWNER_ID);
  });

  it.each([null, ''])('shows the short id when the name is %p', async (name) => {
    const owner = await renderNamed({ owner_name: name });
    expect(owner).toHaveTextContent(/^0f9e8d7c…$/);
    expect(owner).toHaveAttribute('title', OWNER_ID);
  });

  it('shows "No owner" when there is no owner', async () => {
    const owner = await renderNamed({ owner_id: null, owner_name: null });
    expect(owner).toHaveTextContent(/^No owner$/);
    expect(owner).not.toHaveAttribute('title');
  });

  it('still says "You (…)" to the owner', async () => {
    const owner = await renderNamed({ owner_id: 'user-1' });
    expect(owner).toHaveTextContent(/^You \(admin@demo\.com\)$/);
  });

  it('says "You (username)", else "You", to an owner with no email (#2067)', async () => {
    // null from the API; '' is what the Cognito session holds for no email.
    for (const none of [null, '']) {
      for (const [username, shown] of [
        ['admin', /^You \(admin\)$/],
        [none, /^You$/],
      ] as const) {
        mockUseAuth.mockReturnValue({
          user: { id: 'user-1', email: none, username, role: 'ADMIN' },
          status: 'authenticated',
        });
        expect(await renderNamed({ owner_id: 'user-1' })).toHaveTextContent(shown);
        cleanup();
      }
    }
  });

  it('keeps the name after Start', async () => {
    await renderNamed();
    fireEvent.click(screen.getByTestId('action-start'));
    await waitFor(() => expect(screen.getByTestId('experiment-status')).toHaveTextContent('Active'));
    expect(calledWith('POST', '/api/v1/experiments/exp-1/start')).toBe(true);
    expect(screen.getByTestId('experiment-owner')).toHaveTextContent(/^Jane Doe$/);
  });

  it('shows "No owner" when a change answers that the owner\'s account was removed', async () => {
    // The answer has `owner_id: null` and, like every change's, no
    // `owner_name`: the name read earlier belongs to nobody now.
    await renderNamed({}, { owner_id: null });
    fireEvent.click(screen.getByTestId('action-start'));
    await waitFor(() => expect(screen.getByTestId('experiment-status')).toHaveTextContent('Active'));
    const owner = screen.getByTestId('experiment-owner');
    expect(owner).toHaveTextContent(/^No owner$/);
    expect(owner).not.toHaveAttribute('title');
  });

  it('keeps the name after Edit details is saved', async () => {
    await renderNamed();
    fireEvent.click(screen.getByTestId('experiment-edit-details'));
    fireEvent.change(screen.getByTestId('manage-edit-name'), { target: { value: 'Renamed' } });
    fireEvent.click(screen.getByTestId('manage-edit-save'));
    await screen.findByTestId('manage-saved');
    expect(screen.getByTestId('experiment-name')).toHaveTextContent('Renamed');
    expect(screen.getByTestId('experiment-owner')).toHaveTextContent(/^Jane Doe$/);
  });

  it('keeps the name after the targeting rules are saved', async () => {
    await renderNamed({ targeting_rules: BUILDER_RULES });
    const section = screen.getByTestId('targeting-section');
    fireEvent.click(within(section).getByRole('button', { name: 'Edit' }));
    fireEvent.click(within(section).getByRole('button', { name: 'Save rules' }));
    await within(section).findByText('Saved. The new rules apply when the experiment starts.');
    expect(calledWith('PUT', '/api/v1/experiments/exp-1')).toBe(true);
    expect(screen.getByTestId('experiment-owner')).toHaveTextContent(/^Jane Doe$/);
  });
});

describe('keepOwnerName (#921)', () => {
  const OWNER_ID = '0f9e8d7c-6b5a-4c3d-2e1f-0a9b8c7d6e5f';
  const read = experiment({ owner_id: OWNER_ID, owner_name: 'Jane Doe' });
  const answer = (overrides: Partial<Experiment> = {}): Experiment => {
    const copy: Experiment = { ...read, status: 'active', ...overrides };
    if (!('owner_name' in overrides)) delete copy.owner_name;
    return copy;
  };

  it.each([
    ['a name', 'Janet Doe'],
    ['null', null],
  ])('an answer that carries owner_name (%s) wins', (_label, name) => {
    expect(keepOwnerName(read, answer({ owner_name: name })).owner_name).toBe(name);
  });

  it('an answer without owner_name keeps the name when the owner is the same', () => {
    const merged = keepOwnerName(read, answer());
    expect(merged.owner_name).toBe('Jane Doe');
    expect(merged.status).toBe('active');
  });

  it.each([
    ['removed (null)', null],
    ['someone else', '11111111-2222-4333-8444-555555555555'],
  ])('an answer whose owner changed to %s does not keep the name', (_label, ownerId) => {
    const merged = keepOwnerName(read, answer({ owner_id: ownerId }));
    expect(merged.owner_id).toBe(ownerId);
    expect(merged.owner_name).toBeNull();
  });

  it('with nothing read before, an answer without owner_name has none', () => {
    expect(keepOwnerName(null, answer()).owner_name).toBeNull();
  });
});

describe('ExperimentDetailPage — lifecycle actions', () => {
  it('draft → Start calls POST /start and refreshes the status pill', async () => {
    install(experiment({ status: 'draft' }));
    render(<ExperimentDetailPage />);
    await screen.findByTestId('experiment-detail');

    const actions = screen.getByTestId('experiment-actions');
    expect(within(actions).getByTestId('action-start')).toBeInTheDocument();
    expect(within(actions).queryByTestId('action-pause')).not.toBeInTheDocument();

    fireEvent.click(screen.getByTestId('action-start'));
    await waitFor(() => expect(screen.getByTestId('experiment-status')).toHaveTextContent('Active'));
    expect(calledWith('POST', '/api/v1/experiments/exp-1/start')).toBe(true);

    // Now active: Pause and Complete are offered, Start is gone.
    expect(screen.getByTestId('action-pause')).toBeInTheDocument();
    expect(screen.getByTestId('action-complete')).toBeInTheDocument();
    expect(screen.queryByTestId('action-start')).not.toBeInTheDocument();
    expect(screen.getByTestId('view-results')).toHaveAttribute('href', '/results/exp-1');
  });

  it('active → Pause calls POST /pause; paused offers Start + Complete', async () => {
    install(experiment({ status: 'active' }));
    render(<ExperimentDetailPage />);
    await screen.findByTestId('experiment-detail');

    fireEvent.click(screen.getByTestId('action-pause'));
    await waitFor(() => expect(screen.getByTestId('experiment-status')).toHaveTextContent('Paused'));
    expect(calledWith('POST', '/api/v1/experiments/exp-1/pause')).toBe(true);
    expect(screen.getByTestId('action-start')).toBeInTheDocument();
    expect(screen.getByTestId('action-complete')).toBeInTheDocument();
  });

  it('Complete asks for confirmation, then calls POST /complete', async () => {
    install(experiment({ status: 'active' }));
    render(<ExperimentDetailPage />);
    await screen.findByTestId('experiment-detail');

    fireEvent.click(screen.getByTestId('action-complete'));
    expect(screen.getByTestId('confirm-action')).toBeInTheDocument();
    expect(calledWith('POST', '/api/v1/experiments/exp-1/complete')).toBe(false);

    // Cancel keeps the status.
    fireEvent.click(screen.getByTestId('confirm-cancel'));
    expect(screen.queryByTestId('confirm-action')).not.toBeInTheDocument();
    expect(screen.getByTestId('experiment-status')).toHaveTextContent('Active');

    fireEvent.click(screen.getByTestId('action-complete'));
    // White on amber-700 is 5.0:1; on amber-600 it was 3.2:1, under the 4.5:1 button text needs.
    expect(screen.getByTestId('confirm-yes')).toHaveClass('bg-amber-700');
    expect(screen.getByTestId('confirm-yes')).not.toHaveClass('bg-amber-600');
    fireEvent.click(screen.getByTestId('confirm-yes'));
    await waitFor(() => expect(screen.getByTestId('experiment-status')).toHaveTextContent('Completed'));
    expect(calledWith('POST', '/api/v1/experiments/exp-1/complete')).toBe(true);
    expect(screen.getByTestId('action-archive')).toBeInTheDocument();
  });

  it('completed → Archive (confirmed) calls POST /archive and leaves no actions', async () => {
    install(experiment({ status: 'completed' }));
    render(<ExperimentDetailPage />);
    await screen.findByTestId('experiment-detail');

    fireEvent.click(screen.getByTestId('action-archive'));
    fireEvent.click(screen.getByTestId('confirm-yes'));
    await waitFor(() => expect(screen.getByTestId('experiment-status')).toHaveTextContent('Archived'));
    expect(calledWith('POST', '/api/v1/experiments/exp-1/archive')).toBe(true);
    expect(screen.getByTestId('experiment-actions').querySelectorAll('button')).toHaveLength(0);
  });

  it("Archive's confirmation says only what happens, and that Unarchive brings it back as Completed", async () => {
    install(experiment({ status: 'completed' }));
    render(<ExperimentDetailPage />);
    await screen.findByTestId('experiment-detail');

    fireEvent.click(screen.getByTestId('action-archive'));
    const confirmation = screen.getByTestId('confirm-action');
    expect(confirmation).toHaveTextContent(
      'Archive this experiment? Its status becomes Archived. Unarchive brings it back as Completed.',
    );
    // The experiment list shows archived experiments under All: nothing is hidden.
    expect(confirmation).not.toHaveTextContent(/hidden|default list/i);
  });

  it('surfaces the backend error and keeps the old status when a transition fails', async () => {
    mockedApiFetch.mockImplementation(
      routedApi([
        { path: '/api/v1/experiments/exp-1', handler: () => experiment({ status: 'draft' }) },
        {
          method: 'POST',
          path: '/api/v1/experiments/exp-1/start',
          handler: () => {
            throw apiError(400, 'Cannot start experiment with status: draft (no metrics)');
          },
        },
      ]) as unknown as typeof apiFetch,
    );

    render(<ExperimentDetailPage />);
    await screen.findByTestId('experiment-detail');
    fireEvent.click(screen.getByTestId('action-start'));

    expect(await screen.findByTestId('action-error')).toHaveTextContent(
      'Cannot start experiment with status: draft (no metrics)',
    );
    expect(screen.getByTestId('experiment-status')).toHaveTextContent('Draft');
    expect(screen.getByTestId('action-start')).not.toBeDisabled();
  });
});

// #1797: the Complete / Archive question moves focus in, cancels on Escape and
// gives focus back to the button that asked, which stays on the page. Once a
// confirmed change answers, focus goes to the experiment's name (the status
// and the buttons change) or, on a refusal, back to the button.
describe('ExperimentDetailPage — the lifecycle confirmation and the keyboard (#1797)', () => {
  it('focus opens on Cancel, and Escape sends nothing and gives focus back to Complete', async () => {
    install(experiment({ status: 'active' }));
    const user = userEvent.setup();
    render(<ExperimentDetailPage />);
    await screen.findByTestId('experiment-detail');
    screen.getByTestId('action-complete').focus();
    await user.keyboard('{Enter}');

    const panel = screen.getByRole('dialog', { name: 'Confirm Complete' });
    expect(panel).toHaveAccessibleDescription(
      'Complete this experiment? Assignment stops and the status cannot be reverted.',
    );
    expect(screen.getByTestId('confirm-cancel')).toHaveFocus();

    await user.keyboard('{Escape}');
    expect(screen.queryByTestId('confirm-action')).toBeNull();
    expect(screen.getByTestId('action-complete')).toHaveFocus();

    await user.keyboard('{Enter}');
    await user.click(screen.getByTestId('confirm-cancel'));
    expect(screen.getByTestId('action-complete')).toHaveFocus();
    expect(calledWith('POST', '/api/v1/experiments/exp-1/complete')).toBe(false);
    expect(screen.getByTestId('experiment-status')).toHaveTextContent('Active');
  });

  it.each([
    ['Complete', 'active', 'complete', 'Completed'],
    ['Archive', 'completed', 'archive', 'Archived'],
  ] as const)('a confirmed %s moves focus to the experiment name once it lands', async (_label, status, action, after) => {
    install(experiment({ status }));
    const user = userEvent.setup();
    render(<ExperimentDetailPage />);
    await screen.findByTestId('experiment-detail');
    await user.click(screen.getByTestId(`action-${action}`));
    await user.click(screen.getByTestId('confirm-yes'));

    await waitFor(() => expect(screen.getByTestId('experiment-status')).toHaveTextContent(after));
    expect(calledWith('POST', `/api/v1/experiments/exp-1/${action}`)).toBe(true);
    const name = screen.getByRole('heading', { level: 1, name: 'Checkout button colour' });
    expect(name).toHaveAttribute('tabindex', '-1');
    await waitFor(() => expect(name).toHaveFocus());
  });

  it('fallback: while a confirmed Complete runs nothing takes focus, since every lifecycle button is disabled', async () => {
    // The opener-gone case is not reachable here: the button that asked stays
    // rendered and enabled while the question is open, and only runAction
    // disables or removes it, after closing the question. The fallback (the
    // first enabled lifecycle button) acts only at confirm, and finds none.
    let release: (value: unknown) => void = () => undefined;
    mockedApiFetch.mockImplementation(
      routedApi([
        { path: '/api/v1/experiments/exp-1', handler: () => experiment({ status: 'active' }) },
        {
          method: 'POST',
          path: '/api/v1/experiments/exp-1/complete',
          handler: () => new Promise((resolve) => (release = resolve)),
        },
      ]) as unknown as typeof apiFetch,
    );
    const user = userEvent.setup();
    render(<ExperimentDetailPage />);
    await screen.findByTestId('experiment-detail');
    await user.click(screen.getByTestId('action-complete'));
    await user.click(screen.getByTestId('confirm-yes'));

    expect(screen.queryByTestId('confirm-action')).toBeNull();
    expect(screen.getByTestId('action-complete')).toBeDisabled();
    expect(screen.getByTestId('action-pause')).toBeDisabled();
    expect(document.activeElement).toBe(document.body);

    release(experiment({ status: 'completed' }));
    await waitFor(() => expect(screen.getByTestId('experiment-name')).toHaveFocus());
  });

  it('a refused Complete puts focus back on the Complete button, enabled again, beside the alert', async () => {
    mockedApiFetch.mockImplementation(
      routedApi([
        { path: '/api/v1/experiments/exp-1', handler: () => experiment({ status: 'active' }) },
        {
          method: 'POST',
          path: '/api/v1/experiments/exp-1/complete',
          handler: () => {
            throw apiError(409, 'The experiment changed since you opened it.');
          },
        },
      ]) as unknown as typeof apiFetch,
    );
    const user = userEvent.setup();
    render(<ExperimentDetailPage />);
    await screen.findByTestId('experiment-detail');
    await user.click(screen.getByTestId('action-complete'));
    await user.click(screen.getByTestId('confirm-yes'));

    expect(await screen.findByRole('alert')).toHaveTextContent('The experiment changed since you opened it.');
    const complete = screen.getByTestId('action-complete');
    await waitFor(() => expect(complete).toHaveFocus());
    expect(complete).not.toBeDisabled();
    expect(screen.getByTestId('experiment-status')).toHaveTextContent('Active');
  });
});

describe('ExperimentDetailPage — lifecycle actions by role', () => {
  // The API's change routes (start, pause, complete, archive) require a
  // superuser or EXPERIMENT UPDATE -- the ADMIN and DEVELOPER roles, or a
  // custom role or direct grant -- whoever owns the experiment. The page
  // offers exactly those buttons.
  const OTHER_OWNER = 'someone-else';
  const NOTE =
    'Starting, pausing, completing and archiving an experiment needs permission to change experiments, ' +
    'which the ADMIN and DEVELOPER roles have; ';

  function signIn(user: Record<string, unknown> | null) {
    mockUseAuth.mockReturnValue({
      user,
      status: user ? 'authenticated' : 'loading',
    });
  }

  const as = (role: string, extra: Record<string, unknown> = {}) => ({
    id: 'user-1',
    email: `${role.toLowerCase()}@demo.com`,
    username: role.toLowerCase(),
    role,
    is_superuser: false,
    ...extra,
  });

  async function renderActive(owner: string | null = OTHER_OWNER) {
    install(experiment({ status: 'active', owner_id: owner }));
    render(<ExperimentDetailPage />);
    await screen.findByTestId('experiment-detail');
  }

  const lifecycleButtons = () =>
    ['start', 'pause', 'complete', 'archive'].filter(
      (a) => screen.queryByTestId(`action-${a}`) !== null,
    );

  it.each(['ADMIN', 'DEVELOPER'])('%s sees Pause and Complete and no note', async (role) => {
    signIn(as(role));
    await renderActive();
    expect(lifecycleButtons()).toEqual(['pause', 'complete']);
    expect(screen.queryByTestId('experiment-role-note')).toBeNull();
    expect(screen.getByTestId('view-results')).toHaveAttribute('href', '/results/exp-1');
  });

  it.each(['ANALYST', 'VIEWER'])(
    '%s sees no lifecycle button, the role note, and View results',
    async (role) => {
      signIn(as(role));
      await renderActive();
      expect(lifecycleButtons()).toEqual([]);
      expect(screen.getByTestId('experiment-actions').querySelectorAll('button')).toHaveLength(0);
      const note = screen.getByTestId('experiment-role-note');
      expect(note.tagName).toBe('P');
      expect(note).toHaveClass('text-slate-700');
      expect(note).toHaveTextContent(
        `${NOTE}you are ${role}. You can read its results.`,
      );
      expect(screen.getByTestId('view-results')).toHaveAttribute('href', '/results/exp-1');
    },
  );

  it('a superuser whose role is VIEWER sees the buttons and no note', async () => {
    signIn(as('VIEWER', { is_superuser: true }));
    await renderActive();
    expect(lifecycleButtons()).toEqual(['pause', 'complete']);
    expect(screen.queryByTestId('experiment-role-note')).toBeNull();
  });

  it('with no user yet, the buttons stay and no note is shown', async () => {
    signIn(null);
    await renderActive();
    expect(lifecycleButtons()).toEqual(['pause', 'complete']);
    expect(screen.queryByTestId('experiment-role-note')).toBeNull();
  });

  it('an ANALYST who owns the experiment gets the owner sentence and still no button', async () => {
    signIn(as('ANALYST'));
    await renderActive('user-1');
    expect(screen.getByTestId('experiment-owner')).toHaveTextContent('You (analyst@demo.com)');
    expect(lifecycleButtons()).toEqual([]);
    expect(screen.getByTestId('experiment-role-note')).toHaveTextContent(
      'You own this experiment, but starting, pausing, completing and archiving it needs permission ' +
        'to change experiments, which the ADMIN and DEVELOPER roles have; you are ANALYST. You can ' +
        'read its results.',
    );
  });

  it('an ANALYST sees an experiment with no owner as not theirs', async () => {
    signIn(as('ANALYST'));
    await renderActive(null);
    expect(screen.getByTestId('experiment-owner')).toHaveTextContent('No owner');
    expect(lifecycleButtons()).toEqual([]);
    expect(screen.getByTestId('experiment-role-note')).toHaveTextContent(
      `${NOTE}you are ANALYST. You can read its results.`,
    );
  });

  it('a draft says results come once it has started', async () => {
    signIn(as('VIEWER'));
    install(experiment({ status: 'draft', owner_id: OTHER_OWNER }));
    render(<ExperimentDetailPage />);
    await screen.findByTestId('experiment-detail');
    expect(lifecycleButtons()).toEqual([]);
    expect(screen.getByTestId('experiment-role-note')).toHaveTextContent(
      `${NOTE}you are VIEWER. You can read its results once it has started.`,
    );
    expect(screen.getByTestId('view-results-disabled')).toBeInTheDocument();
  });

  it('an archived experiment has no actions, so no note, for any role', async () => {
    for (const role of ['ANALYST', 'VIEWER', 'ADMIN']) {
      signIn(as(role));
      install(experiment({ status: 'archived', owner_id: OTHER_OWNER }));
      const { unmount } = render(<ExperimentDetailPage />);
      await screen.findByTestId('experiment-detail');
      expect(lifecycleButtons()).toEqual([]);
      expect(screen.queryByTestId('experiment-role-note')).toBeNull();
      expect(screen.getByTestId('view-results')).toBeInTheDocument();
      unmount();
    }
  });

  it.each([
    [403, "You don't have permission to update experiments"],
    [400, 'Cannot pause experiment with status: paused'],
  ])('a %s from the API still renders in action-error', async (status, detail) => {
    signIn(as('DEVELOPER'));
    mockedApiFetch.mockImplementation(
      routedApi([
        {
          path: '/api/v1/experiments/exp-1',
          handler: () => experiment({ status: 'active', owner_id: OTHER_OWNER }),
        },
        {
          method: 'POST',
          path: '/api/v1/experiments/exp-1/pause',
          handler: () => {
            throw apiError(status, detail);
          },
        },
      ]) as unknown as typeof apiFetch,
    );
    render(<ExperimentDetailPage />);
    await screen.findByTestId('experiment-detail');
    fireEvent.click(screen.getByTestId('action-pause'));
    expect(await screen.findByTestId('action-error')).toHaveTextContent(detail);
    expect(screen.getByTestId('experiment-status')).toHaveTextContent('Active');
    expect(screen.queryByTestId('experiment-role-note')).toBeNull();
  });
});

describe('ExperimentDetailPage — error states', () => {
  it('renders a 404 view when the experiment does not exist', async () => {
    mockedApiFetch.mockImplementation(
      routedApi([
        {
          path: '/api/v1/experiments/exp-1',
          handler: () => {
            throw apiError(404, 'Experiment not found');
          },
        },
      ]) as unknown as typeof apiFetch,
    );
    render(<ExperimentDetailPage />);
    expect(await screen.findByTestId('experiment-not-found')).toBeInTheDocument();
    expect(screen.getByText('Experiment not found')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /back to experiments/i })).toHaveAttribute('href', '/experiments');
    expect(screen.queryByTestId('experiment-retry')).not.toBeInTheDocument();
  });

  it('renders a generic error with retry for other failures', async () => {
    let calls = 0;
    mockedApiFetch.mockImplementation(
      routedApi([
        {
          path: '/api/v1/experiments/exp-1',
          handler: () => {
            calls += 1;
            if (calls === 1) throw apiError(0, "Can't reach the API");
            return experiment();
          },
        },
      ]) as unknown as typeof apiFetch,
    );
    render(<ExperimentDetailPage />);
    const errorView = await screen.findByTestId('experiment-error');
    expect(errorView).toHaveTextContent("Can't reach the API");

    fireEvent.click(screen.getByTestId('experiment-retry'));
    expect(await screen.findByTestId('experiment-detail')).toBeInTheDocument();
  });
});

describe('ExperimentDetailPage — warehouse analysis section (the `warehouse` module)', () => {
  // A core build (`modules/` deleted, or EXPERIMENTLY_PROFILE=core) resolves
  // `@modules/*` to the stub, which renders nothing. Asked of the resolver
  // itself, so the test follows whichever tree actually answered.
  const full = !require
    .resolve('@modules/components/warehouse/runs/WarehouseAnalysisSection')
    .includes('modules-stub');
  const RUNS = '/api/v1/warehouse/analysis/experiments/exp-1/runs';
  const warehouseCalls = () =>
    mockedApiFetch.mock.calls.filter(([p]) => String(p).startsWith('/api/v1/warehouse/'));

  function renderWith(modules: string[]) {
    return render(
      <ModulesProvider initial={{ profile: 'full', modules, version: 'test' }}>
        <ExperimentDetailPage />
      </ModulesProvider>,
    );
  }

  it('shows the section and asks for the runs only in a full build with the module installed', async () => {
    install(experiment({ status: 'active' }));
    renderWith(['warehouse']);
    expect(await screen.findByTestId('experiment-detail')).toBeInTheDocument();
    if (full) {
      expect(await screen.findByTestId('warehouse-analysis')).toBeInTheDocument();
      await waitFor(() => expect(calledWith('GET', RUNS)).toBe(true));
    } else {
      expect(screen.queryByTestId('warehouse-analysis')).toBeNull();
      expect(warehouseCalls()).toEqual([]);
    }
  });

  it('shows no section and calls no warehouse route when the module is not installed', async () => {
    install(experiment({ status: 'active' }));
    renderWith([]);
    expect(await screen.findByTestId('experiment-detail')).toBeInTheDocument();
    expect(screen.queryByTestId('warehouse-analysis')).toBeNull();
    expect(warehouseCalls()).toEqual([]);
  });
});

describe('ExperimentDetailPage — where the SDK hint sends the reader for an API key (#920)', () => {
  // /admin/api-keys opens only for a superuser (withAdminGuard), so the hint
  // names that page to a superuser alone. Everyone else is given the route
  // any signed-in user may call, with the docs page beside it.
  const signInAs = (role: string, is_superuser: boolean) =>
    mockUseAuth.mockReturnValue({
      user: {
        id: 'user-1',
        email: `${role.toLowerCase()}@demo.com`,
        username: role.toLowerCase(),
        role,
        is_superuser,
      },
      status: 'authenticated',
    });

  async function sdkHint() {
    install(experiment());
    render(<ExperimentDetailPage />);
    await screen.findByTestId('experiment-detail');
    return screen.getByTestId('sdk-hint');
  }

  it('sends a superuser to Admin → API Keys', async () => {
    signInAs('VIEWER', true);
    const box = await sdkHint();
    expect(within(box).getByRole('link', { name: 'Admin → API Keys' })).toHaveAttribute(
      'href',
      '/admin/api-keys',
    );
    expect(within(box).queryByTestId('sdk-hint-api-key-route')).toBeNull();
  });

  it.each(['ADMIN', 'DEVELOPER', 'ANALYST', 'VIEWER'])(
    'points %s, who cannot open that page, to More → Your API keys and the docs page instead',
    async (role) => {
      signInAs(role, false);
      const box = await sdkHint();
      expect(within(box).queryByRole('link', { name: 'Admin → API Keys' })).toBeNull();
      expect(box.querySelector('a[href="/admin/api-keys"]')).toBeNull();
      const route = within(box).getByTestId('sdk-hint-api-key-route');
      expect(route).toHaveTextContent(
        'Create one for yourself under More → Your API keys (see API Key Management).',
      );
      expect(route).not.toHaveTextContent('ask an administrator');
      expect(route).not.toHaveTextContent('POST /api/v1/api-keys');
      expect(within(route).getByRole('link', { name: 'Your API keys' })).toHaveAttribute(
        'href',
        '/account/api-keys',
      );
      expect(within(route).getByRole('link', { name: 'API Key Management' })).toHaveAttribute(
        'href',
        docsUrl('security/api-keys'),
      );
      // The curl sample is still there for everyone.
      expect(box).toHaveTextContent('"experiment_key": "checkout-button-colour"');
    },
  );
});

// #2278: an archived experiment with a start and an end date comes back
// Completed (POST /unarchive, beta), for the people archive admits: a
// superuser, or EXPERIMENT UPDATE (the ADMIN and DEVELOPER roles).
describe('ExperimentDetailPage — Unarchive (#2278)', () => {
  const DAY = 24 * 60 * 60 * 1000;
  const ago = (days: number) => new Date(Date.now() - days * DAY).toISOString();
  const ended = (overrides: Partial<Experiment> = {}) =>
    experiment({ status: 'archived', start_date: ago(20), end_date: ago(2), owner_id: 'someone-else', ...overrides });

  const as = (role: string, extra: Record<string, unknown> = {}) => ({
    id: 'user-1',
    email: `${role.toLowerCase()}@demo.com`,
    username: role.toLowerCase(),
    role,
    is_superuser: false,
    ...extra,
  });

  function signIn(user: Record<string, unknown>) {
    mockUseAuth.mockReturnValue({ user, status: 'authenticated' });
  }

  async function renderPage(current: Experiment) {
    install(current);
    render(<ExperimentDetailPage />);
    await screen.findByTestId('experiment-detail');
  }

  const unarchiveSent = () => calledWith('POST', '/api/v1/experiments/exp-1/unarchive');

  it('offers Unarchive; confirmed, it calls POST /unarchive and the experiment comes back Completed', async () => {
    await renderPage(ended());

    fireEvent.click(screen.getByTestId('experiment-unarchive'));
    expect(screen.getByTestId('confirm-action')).toHaveTextContent(
      'Unarchive this experiment? It comes back Completed: every user gets the control variant, and its results read as before.',
    );
    expect(unarchiveSent()).toBe(false);
    fireEvent.click(screen.getByTestId('confirm-yes'));

    await waitFor(() => expect(screen.getByTestId('experiment-status')).toHaveTextContent('Completed'));
    expect(unarchiveSent()).toBe(true);
    expect(screen.queryByTestId('experiment-unarchive')).toBeNull();
    expect(screen.getByTestId('action-archive')).toBeInTheDocument();
  });

  it('Cancel sends nothing and keeps it archived', async () => {
    await renderPage(ended());
    fireEvent.click(screen.getByTestId('experiment-unarchive'));
    fireEvent.click(screen.getByTestId('confirm-cancel'));
    expect(screen.queryByTestId('confirm-action')).toBeNull();
    expect(unarchiveSent()).toBe(false);
    expect(screen.getByTestId('experiment-status')).toHaveTextContent('Archived');
  });

  // Five people: the route admits a superuser whatever the role, and the
  // ADMIN and DEVELOPER roles; it refuses ANALYST and VIEWER.
  it.each([
    ['a VIEWER who is a superuser', as('VIEWER', { is_superuser: true })],
    ['an ADMIN who is not a superuser', as('ADMIN')],
    ['a DEVELOPER', as('DEVELOPER')],
  ])('%s is offered Unarchive', async (_label, user) => {
    signIn(user);
    await renderPage(ended());
    expect(screen.getByTestId('experiment-unarchive')).toHaveTextContent('Unarchive');
    expect(screen.queryByTestId('experiment-role-note')).toBeNull();
  });

  it.each(['ANALYST', 'VIEWER'])(
    'the %s role is not offered Unarchive, sends nothing to the route, and reads why',
    async (role) => {
      signIn(as(role));
      await renderPage(ended());
      expect(screen.queryByTestId('experiment-unarchive')).toBeNull();
      expect(screen.getByTestId('experiment-actions').querySelectorAll('button')).toHaveLength(0);
      expect(unarchiveSent()).toBe(false);
      expect(screen.getByTestId('experiment-role-note')).toHaveTextContent(
        'Unarchiving an experiment needs permission to change experiments, which the ADMIN and ' +
          `DEVELOPER roles have; you are ${role}. You can read its results.`,
      );
      expect(screen.queryByTestId('experiment-unarchive-refused')).toBeNull();
    },
  );

  it('an ANALYST who owns it gets the owner sentence', async () => {
    signIn(as('ANALYST'));
    await renderPage(ended({ owner_id: 'user-1' }));
    expect(screen.queryByTestId('experiment-unarchive')).toBeNull();
    expect(screen.getByTestId('experiment-role-note')).toHaveTextContent(
      'You own this experiment, but unarchiving it needs permission to change experiments, which the ' +
        'ADMIN and DEVELOPER roles have; you are ANALYST.',
    );
  });

  it.each([
    ['no start date', { start_date: null }],
    ['no end date', { end_date: null }],
  ])('an archived experiment with %s is not offered Unarchive, and says why', async (_label, dates) => {
    signIn(as('ADMIN'));
    await renderPage(ended(dates));
    expect(screen.queryByTestId('experiment-unarchive')).toBeNull();
    expect(screen.getByTestId('experiment-unarchive-refused')).toHaveTextContent(UNARCHIVE_REFUSED);
    expect(screen.queryByTestId('experiment-role-note')).toBeNull();
    expect(unarchiveSent()).toBe(false);
  });

  it('a VIEWER is not told why an experiment that cannot come back is not offered', async () => {
    signIn(as('VIEWER'));
    await renderPage(ended({ start_date: null }));
    expect(screen.queryByTestId('experiment-unarchive-refused')).toBeNull();
    expect(screen.queryByTestId('experiment-role-note')).toBeNull();
  });

  it('offersUnarchive needs archived, a start date and an end date', () => {
    expect(offersUnarchive(ended())).toBe(true);
    expect(offersUnarchive(ended({ status: 'completed' }))).toBe(false);
    expect(offersUnarchive(ended({ start_date: null }))).toBe(false);
    expect(offersUnarchive(ended({ end_date: null }))).toBe(false);
  });

  it('has no axe violations: the control, its confirmation, a refusal, and the note', async () => {
    const noViolations = async () => {
      const result = await axe.run(screen.getByTestId('experiment-detail'), {
        rules: { 'color-contrast': { enabled: false } },
      });
      expect(result.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(', ')}`)).toEqual([]);
    };
    signIn(as('DEVELOPER'));
    mockedApiFetch.mockImplementation(
      routedApi([
        { path: '/api/v1/experiments/exp-1', handler: () => ended() },
        {
          method: 'POST',
          path: '/api/v1/experiments/exp-1/unarchive',
          handler: () => {
            throw apiError(400, 'refused');
          },
        },
      ]) as unknown as typeof apiFetch,
    );
    const { unmount } = render(<ExperimentDetailPage />);
    await screen.findByTestId('experiment-detail');
    await noViolations();
    fireEvent.click(screen.getByTestId('experiment-unarchive'));
    await noViolations();
    fireEvent.click(screen.getByTestId('confirm-yes'));
    await screen.findByTestId('action-error');
    await noViolations();
    unmount();

    await renderPage(ended({ start_date: null }));
    expect(screen.getByTestId('experiment-unarchive-refused')).toBeInTheDocument();
    await noViolations();
  });

  it.each([
    [400, 'server text for a refused unarchive', UNARCHIVE_REFUSED],
    [400, 'Experiment is not archived', 'This experiment is no longer archived. Reload the page to see its status.'],
    [
      403,
      'server text for a refused role',
      'Unarchiving an experiment needs permission to change experiments, which the ADMIN and DEVELOPER roles have.',
    ],
    [404, 'server text for a missing row', 'This experiment no longer exists.'],
    [500, 'server text for a failure', 'Could not unarchive the experiment. Try again.'],
  ])('a %s answers in the page\'s own words (%s)', async (status, detail, sentence) => {
    signIn(as('DEVELOPER'));
    mockedApiFetch.mockImplementation(
      routedApi([
        { path: '/api/v1/experiments/exp-1', handler: () => ended() },
        {
          method: 'POST',
          path: '/api/v1/experiments/exp-1/unarchive',
          handler: () => {
            throw apiError(status, detail);
          },
        },
      ]) as unknown as typeof apiFetch,
    );
    render(<ExperimentDetailPage />);
    await screen.findByTestId('experiment-detail');
    fireEvent.click(screen.getByTestId('experiment-unarchive'));
    fireEvent.click(screen.getByTestId('confirm-yes'));

    const error = await screen.findByTestId('action-error');
    expect(error).toHaveTextContent(sentence);
    expect(error).not.toHaveTextContent(detail);
    expect(screen.getByTestId('experiment-status')).toHaveTextContent('Archived');
    await waitFor(() => expect(screen.getByTestId('experiment-unarchive')).toHaveFocus());
  });

  it('a time-out shows the dashboard\'s own time-out sentence', () => {
    const timeout = new ApiError({ status: 0, message: 'The request timed out.', timedOut: true, outcomeUnknown: true });
    expect(unarchiveErrorMessage(timeout)).toBe('The request timed out.');
  });

  it('while the request is out the control says so and is disabled, so it cannot be sent twice', async () => {
    signIn(as('DEVELOPER'));
    let release: (value: Experiment) => void = () => undefined;
    const answer = new Promise<Experiment>((resolve) => {
      release = resolve;
    });
    mockedApiFetch.mockImplementation(
      routedApi([
        { path: '/api/v1/experiments/exp-1', handler: () => ended() },
        { method: 'POST', path: '/api/v1/experiments/exp-1/unarchive', handler: () => answer },
      ]) as unknown as typeof apiFetch,
    );
    render(<ExperimentDetailPage />);
    await screen.findByTestId('experiment-detail');
    fireEvent.click(screen.getByTestId('experiment-unarchive'));
    fireEvent.click(screen.getByTestId('confirm-yes'));
    await waitFor(() => expect(screen.getByTestId('experiment-unarchive')).toHaveTextContent('Unarchiving…'));
    expect(screen.getByTestId('experiment-unarchive')).toBeDisabled();
    await act(async () => {
      release(ended({ status: 'completed' }));
    });
    await waitFor(() => expect(screen.getByTestId('experiment-status')).toHaveTextContent('Completed'));
  });

  it('a refusal is gone once the next try goes through', async () => {
    signIn(as('DEVELOPER'));
    let calls = 0;
    mockedApiFetch.mockImplementation(
      routedApi([
        { path: '/api/v1/experiments/exp-1', handler: () => ended() },
        {
          method: 'POST',
          path: '/api/v1/experiments/exp-1/unarchive',
          handler: () => {
            calls += 1;
            if (calls === 1) throw apiError(400, 'refused');
            return ended({ status: 'completed' });
          },
        },
      ]) as unknown as typeof apiFetch,
    );
    render(<ExperimentDetailPage />);
    await screen.findByTestId('experiment-detail');
    fireEvent.click(screen.getByTestId('experiment-unarchive'));
    fireEvent.click(screen.getByTestId('confirm-yes'));
    await screen.findByTestId('action-error');
    fireEvent.click(screen.getByTestId('experiment-unarchive'));
    fireEvent.click(screen.getByTestId('confirm-yes'));
    await waitFor(() => expect(screen.getByTestId('experiment-status')).toHaveTextContent('Completed'));
    expect(screen.queryByTestId('action-error')).toBeNull();
  });
});
