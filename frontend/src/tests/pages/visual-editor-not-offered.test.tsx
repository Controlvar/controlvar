/**
 * Nothing in the dashboard offers the visual editor yet (#1545).
 *
 * The visual draft's page shows its pages and changes, but no surface offers
 * a Visual type to create one or a control that opens the editor: guided
 * setup's type cards, the single-page form's type select, the experiments
 * list and a visual draft's own page each have 0 of either. The change that
 * offers the editor turns these counts to 1 on purpose.
 *
 * A "Visual card" is any choice, button or link whose accessible name holds
 * the word "Visual"; an editor control, any button or link named "Open the
 * visual editor".
 */
import React from 'react';
import { render, screen } from '@testing-library/react';
import NewExperimentPage from '@/pages/experiments/new';
import ExperimentsPage from '@/pages/experiments/index';
import ExperimentDetailPage from '@/pages/experiments/[id]';
import { apiFetch } from '@/services/api';
import { makeRouter, routedApi } from './helpers/apiMock';
import { visualDraft } from './helpers/visualExperiment';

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

const ADMIN = { id: 'user-1', email: 'admin@demo.com', username: 'admin', role: 'ADMIN', is_superuser: false };
jest.mock('@/contexts/AuthContext', () => ({
  useAuth: () => ({ user: ADMIN, status: 'authenticated' }),
  useOptionalAuth: () => ({ user: ADMIN }),
}));

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;

const OFFERING_ROLES = ['radio', 'option', 'button', 'link', 'tab', 'checkbox', 'menuitem', 'menuitemradio'];

function countNamed(name: RegExp): number {
  return OFFERING_ROLES.reduce((n, role) => n + screen.queryAllByRole(role, { name, hidden: true }).length, 0);
}

/** Fails naming the counts, as `<what> <n> != 0`. */
function expectNoEntry(): void {
  const cards = countNamed(/\bvisual\b/i);
  if (cards !== 0) throw new Error(`Visual card before the editor is offered: ${cards} != 0`);
  const controls = countNamed(/open the visual editor/i);
  if (controls !== 0) throw new Error(`Open the visual editor before the editor is offered: ${controls} != 0`);
}

beforeEach(() => {
  mockedApiFetch.mockReset();
  mockedApiFetch.mockImplementation(
    routedApi([
      { path: '/api/v1/experiments', handler: () => ({ items: [visualDraft()], total: 1, skip: 0, limit: 100 }) },
      { path: '/api/v1/experiments/exp-1', handler: () => visualDraft() },
      { path: '/api/v1/holdout', handler: () => null },
      { path: /.*/, handler: () => ({}) },
    ]) as unknown as typeof apiFetch,
  );
});

it('guided setup offers no Visual type', async () => {
  mockRouter = makeRouter({ pathname: '/experiments/new', asPath: '/experiments/new', query: {} });
  render(<NewExperimentPage />);
  // The type cards are there to count.
  expect(await screen.findByTestId('wizard-type-a_b')).toBeInTheDocument();
  expectNoEntry();
});

it('the single-page form offers no Visual type', async () => {
  mockRouter = makeRouter({ pathname: '/experiments/new', asPath: '/experiments/new?advanced', query: { advanced: '' } });
  render(<NewExperimentPage />);
  const select = await screen.findByTestId('experiment-type');
  expect(select.querySelectorAll('option').length).toBeGreaterThan(1);
  expectNoEntry();
});

it('the experiments list, holding a visual draft, offers neither', async () => {
  mockRouter = makeRouter({ pathname: '/experiments', asPath: '/experiments' });
  render(<ExperimentsPage />);
  expect(await screen.findByText('Homepage headline')).toBeInTheDocument();
  expectNoEntry();
});

it("a visual draft's page shows its changes and offers neither", async () => {
  mockRouter = makeRouter({ pathname: '/experiments/[id]', query: { id: 'exp-1' } });
  render(<ExperimentDetailPage />);
  expect(await screen.findByTestId('visual-pages')).toBeInTheDocument();
  expectNoEntry();
});
