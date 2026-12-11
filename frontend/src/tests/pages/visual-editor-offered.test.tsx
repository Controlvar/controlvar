/**
 * Where the dashboard offers the visual editor (#1545), counted exactly.
 *
 * Guided setup offers one Visual card and no editor control. The single-page
 * form and the experiments list offer neither. A visual draft's page offers a
 * user who may change it exactly one control, [Open the visual editor], and no
 * other offering control there names "visual" ([Copy the tag] and [Check
 * again] included). The same page offers nothing to an ANALYST, nor on an
 * active visual experiment, nor on a draft with a start date.
 *
 * Counted: every choice, button or link whose accessible name holds the word
 * "visual", and every one named "Open the visual editor".
 */
import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import NewExperimentPage from '@/pages/experiments/new';
import ExperimentsPage from '@/pages/experiments/index';
import ExperimentDetailPage from '@/pages/experiments/[id]';
import { apiFetch } from '@/services/api';
import type { Experiment } from '@/types/experiments';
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
const ANALYST = { id: 'user-2', email: 'analyst@demo.com', username: 'analyst', role: 'ANALYST', is_superuser: false };
let mockUser: typeof ADMIN = ADMIN;
jest.mock('@/contexts/AuthContext', () => ({
  useAuth: () => ({ user: mockUser, status: 'authenticated' }),
  useOptionalAuth: () => ({ user: mockUser }),
}));

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;
const READ = '/api/v1/experiments/visual/page-origins';

const OFFERING_ROLES = ['radio', 'option', 'button', 'link', 'tab', 'checkbox', 'menuitem', 'menuitemradio'];

function countNamed(name: RegExp): number {
  return OFFERING_ROLES.reduce((n, role) => n + screen.queryAllByRole(role, { name, hidden: true }).length, 0);
}

/** Fails naming the surface and the count, as `<where>: <what> <n> != <want>`. */
function expectOffered(where: string, visual: number, editor: number): void {
  const named = countNamed(/\bvisual\b/i);
  if (named !== visual) throw new Error(`${where}: controls named "visual" ${named} != ${visual}`);
  const controls = countNamed(/open the visual editor/i);
  if (controls !== editor) throw new Error(`${where}: [Open the visual editor] ${controls} != ${editor}`);
}

let shown: Experiment = visualDraft();
let reads = 0;

beforeEach(() => {
  mockUser = ADMIN;
  shown = visualDraft();
  reads = 0;
  mockedApiFetch.mockReset();
  mockedApiFetch.mockImplementation(
    routedApi([
      { path: '/api/v1/experiments', handler: () => ({ items: [shown], total: 1, skip: 0, limit: 100 }) },
      { path: '/api/v1/experiments/exp-1', handler: () => shown },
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
});

async function settle(): Promise<void> {
  await act(async () => {
    for (let i = 0; i < 10; i += 1) await Promise.resolve();
  });
}

function detailPage(): void {
  mockRouter = makeRouter({ pathname: '/experiments/[id]', query: { id: 'exp-1' } });
  render(<ExperimentDetailPage />);
}

it('guided setup offers one Visual card and no editor control', async () => {
  mockRouter = makeRouter({ pathname: '/experiments/new', asPath: '/experiments/new', query: {} });
  render(<NewExperimentPage />);
  expect(await screen.findByTestId('wizard-type-visual')).toBeInTheDocument();
  expectOffered('guided setup', 1, 0);
});

it('the single-page form offers neither', async () => {
  mockRouter = makeRouter({ pathname: '/experiments/new', asPath: '/experiments/new?advanced', query: { advanced: '' } });
  render(<NewExperimentPage />);
  const select = await screen.findByTestId('experiment-type');
  expect(select.querySelectorAll('option').length).toBeGreaterThan(1);
  expectOffered('the single-page form', 0, 0);
});

it('the experiments list, holding a visual draft, offers neither', async () => {
  mockRouter = makeRouter({ pathname: '/experiments', asPath: '/experiments' });
  render(<ExperimentsPage />);
  expect(await screen.findByText('Homepage headline')).toBeInTheDocument();
  expectOffered('the experiments list', 0, 0);
});

it("a visual draft's page offers its editor once, and nothing else there is named visual", async () => {
  detailPage();
  expect(await screen.findByTestId('visual-pages')).toBeInTheDocument();
  expect(screen.getByTestId('visual-editor-page')).toHaveAccessibleName('Open the visual editor');
  await screen.findAllByTestId('site-origin');
  expectOffered("a visual draft's page", 1, 1);
  fireEvent.click(screen.getByRole('button', { name: 'Check again' }));
  await waitFor(() => expect(reads).toBe(2));
  await settle();
  expectOffered("a visual draft's page, checked again", 1, 1);
  fireEvent.click(await screen.findByRole('button', { name: 'Create a key for your website: shop.example.com' }));
  expect(await screen.findByTestId('website-tag')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Copy the tag' })).toBeInTheDocument();
  expectOffered("a visual draft's page with its tag", 1, 1);
});

it("a visual draft's page offers an ANALYST neither", async () => {
  mockUser = ANALYST;
  detailPage();
  expect(await screen.findByTestId('visual-pages')).toBeInTheDocument();
  await settle();
  expectOffered("a visual draft's page, ANALYST", 0, 0);
});

it('an active visual experiment offers neither', async () => {
  shown = visualDraft({ status: 'active' });
  detailPage();
  expect(await screen.findByTestId('visual-pages')).toBeInTheDocument();
  await settle();
  expectOffered('an active visual experiment', 0, 0);
});

it('a visual draft with a start date offers neither, and says why', async () => {
  shown = visualDraft({ start_date: '2026-12-24T09:00:00Z' });
  detailPage();
  expect(await screen.findByTestId('visual-editor-dated')).toBeInTheDocument();
  await settle();
  expectOffered('a dated visual draft', 0, 0);
});
