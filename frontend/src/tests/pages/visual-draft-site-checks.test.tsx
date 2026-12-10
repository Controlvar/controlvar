/**
 * A visual draft's page, with its site checks answered and a website key's
 * tag shown, still offers no way into the visual editor (#1545): after the
 * page loads, after [Check again] is answered, and with [Copy the tag] on the
 * page, 0 choices, buttons or links name "visual", and 0 are "Open the visual
 * editor". The counting is the one the not-offered test uses.
 */
import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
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
const READ = '/api/v1/experiments/visual/page-origins';

const OFFERING_ROLES = ['radio', 'option', 'button', 'link', 'tab', 'checkbox', 'menuitem', 'menuitemradio'];

function countNamed(name: RegExp): number {
  return OFFERING_ROLES.reduce((n, role) => n + screen.queryAllByRole(role, { name, hidden: true }).length, 0);
}

function expectNoEntry(): void {
  const cards = countNamed(/\bvisual\b/i);
  if (cards !== 0) throw new Error(`Visual card before the editor is offered: ${cards} != 0`);
  const controls = countNamed(/open the visual editor/i);
  if (controls !== 0) throw new Error(`Open the visual editor before the editor is offered: ${controls} != 0`);
}

let reads = 0;

beforeEach(() => {
  reads = 0;
  mockedApiFetch.mockReset();
  mockedApiFetch.mockImplementation(
    routedApi([
      { path: '/api/v1/experiments/exp-1', handler: () => visualDraft() },
      { path: '/api/v1/holdout', handler: () => null },
      {
        method: 'POST',
        path: '/api/v1/api-keys',
        handler: () => ({
          id: 'k-1',
          name: 'Website: shop.example.com',
          key: 'ek_' + 'k'.repeat(40),
          prefix: 'ek_kkkk',
          created_at: '2026-11-29T00:00:00Z',
          environment: 'production',
        }),
      },
      {
        path: READ,
        handler: (_path, options) => {
          reads += 1;
          const values = (options.query?.origin ?? []) as string[];
          return {
            state: 'ok',
            detail: null,
            origins: values.map((origin) => ({ origin, allowed: true, reason: null, detail: null })),
          };
        },
      },
      { path: /.*/, handler: () => ({}) },
    ]) as unknown as typeof apiFetch,
  );
  mockRouter = makeRouter({ pathname: '/experiments/[id]', query: { id: 'exp-1' } });
});

async function settle(): Promise<void> {
  await act(async () => {
    for (let i = 0; i < 10; i += 1) await Promise.resolve();
  });
}

it("a visual draft's page with its sites checked, and checked again, offers neither", async () => {
  render(<ExperimentDetailPage />);
  const first = await screen.findAllByTestId('site-origin');
  expect(first.map((li) => li.textContent)).toEqual(['shop.example.com: allowed']);
  expectNoEntry();
  fireEvent.click(screen.getByRole('button', { name: 'Check again' }));
  await waitFor(() => expect(reads).toBe(2));
  await screen.findAllByTestId('site-origin');
  await settle();
  expect(screen.getAllByTestId('site-origin')).toHaveLength(1);
  expectNoEntry();
});

it("a visual draft's page with a website key and its tag shown offers neither", async () => {
  render(<ExperimentDetailPage />);
  await screen.findAllByTestId('site-origin');
  fireEvent.click(await screen.findByRole('button', { name: 'Create a key for your website: shop.example.com' }));
  expect(await screen.findByTestId('website-tag')).toBeInTheDocument();
  expectNoEntry();
  expect(screen.getByRole('button', { name: 'Copy the tag' })).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Check again' }));
  await waitFor(() => expect(reads).toBe(2));
  await settle();
  expectNoEntry();
});
