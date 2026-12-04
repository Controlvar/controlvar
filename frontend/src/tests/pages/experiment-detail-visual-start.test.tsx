/**
 * Starting a visual draft from its page (#1545).
 *
 * - Start opens a confirm (a dialog: focus moves in, Escape and Cancel close
 *   it and put focus back on Start, nothing is sent until its Start): where
 *   the changes will show, each variant's page changes, who can join, the
 *   split and the success metric, all from the one experiment the page shows.
 * - Its Start sends exactly `{design_etag}` of that same object, never one
 *   read again; a save on the page (which answers a new version) replaces the
 *   object, so the confirm and the version move together and the user's own
 *   save never makes their start answer 409.
 * - A 409 shows the API's text as written, in an alert that takes focus, with
 *   Reload: it reads the experiment again and neither opens the confirm nor
 *   starts.
 * - Any other experiment starts as before: no confirm, no body.
 */
import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import axe from 'axe-core';
import ExperimentDetailPage from '@/pages/experiments/[id]';
import { apiFetch } from '@/services/api';
import type { Experiment } from '@/types/experiments';
import { apiError, makeRouter, routedApi } from './helpers/apiMock';
import { B_CHANGES, ETAG_1, ETAG_2, visualDraft, withBChanges } from './helpers/visualExperiment';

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

const START = '/api/v1/experiments/exp-1/start';
/** The API's 409 for a design changed after the page loaded (services/visual.py DESIGN_ETAG_STALE). */
const STALE =
  "This experiment's design changed after this page loaded, so it was not started. Reload to see the change, then start again.";

interface Api {
  get?: () => unknown;
  start?: (body: unknown) => unknown;
  put?: (body: Record<string, unknown>) => unknown;
}

function install(current: Experiment, api: Api = {}) {
  mockedApiFetch.mockImplementation(
    routedApi([
      { path: '/api/v1/experiments/exp-1', handler: () => (api.get ? api.get() : current) },
      {
        method: 'POST',
        path: START,
        handler: (_p, o) => (api.start ? api.start(o.json) : { ...current, status: 'active' }),
      },
      {
        method: 'PUT',
        path: '/api/v1/experiments/exp-1',
        handler: (_p, o) => (api.put ? api.put(o.json as Record<string, unknown>) : current),
      },
      { path: '/api/v1/holdout', handler: () => null },
    ]) as unknown as typeof apiFetch,
  );
}

async function renderPage(current: Experiment, api: Api = {}) {
  install(current, api);
  render(<ExperimentDetailPage />);
  await screen.findByTestId('experiment-detail');
}

const calls = (method: string, path: string) =>
  mockedApiFetch.mock.calls.filter(([p, o]) => (o?.method ?? 'GET').toUpperCase() === method && p.split('?')[0] === path);
const starts = () => calls('POST', START);
const reads = () => calls('GET', '/api/v1/experiments/exp-1');
const startButton = () => screen.getByTestId('action-start');
const dialog = () => screen.queryByRole('dialog', { name: 'Confirm Start' });
const lines = () => {
  const d = dialog();
  if (!d) throw new Error('the confirm is not open');
  return {
    question: within(d).getByTestId('visual-start-question').textContent,
    variants: within(d).getAllByTestId('visual-start-variant').map((li) => li.textContent),
    who: within(d).getByTestId('visual-start-who').textContent,
    split: within(d).getByTestId('visual-start-split').textContent,
    success: within(d).queryByTestId('visual-start-success')?.textContent ?? null,
  };
};

/** Fails naming what has focus, as `focus after <what>: <element> != Start`. */
function expectFocusOnStart(after: string): void {
  const active = document.activeElement as HTMLElement | null;
  if (active !== startButton()) {
    const named = active?.getAttribute('data-testid') ?? active?.tagName.toLowerCase() ?? 'nothing';
    throw new Error(`focus after ${after}: ${named} != Start`);
  }
}

beforeEach(() => {
  mockedApiFetch.mockReset();
  mockUseAuth.mockReturnValue({
    user: { id: 'user-1', email: 'admin@demo.com', username: 'admin', role: 'ADMIN', is_superuser: false },
    status: 'authenticated',
  });
});

describe('the confirm', () => {
  it('Start on a visual draft opens it and sends nothing; focus moves in', async () => {
    await renderPage(visualDraft());
    fireEvent.click(startButton());
    const d = dialog();
    expect(d).not.toBeNull();
    expect(d).toHaveAttribute('role', 'dialog');
    expect(d?.contains(document.activeElement)).toBe(true);
    expect(document.activeElement).toBe(within(d as HTMLElement).getByTestId('confirm-cancel'));
    expect(starts()).toHaveLength(0);
  });

  it('says where the changes show, how many each variant has, who joins, the split and the success metric', async () => {
    await renderPage(visualDraft());
    fireEvent.click(startButton());
    expect(lines()).toEqual({
      question: "Start 'Homepage headline'? From now, visitors who match see these changes on shop.example.com:",
      variants: ['Variant B: 3 page changes'],
      who: 'Who can join: Everyone is eligible.',
      split: 'Split: Control 50%, Variant B 50%',
      success: 'Success: Add to cart',
    });
    expect(within(dialog() as HTMLElement).getByTestId('confirm-yes')).toHaveTextContent('Start');
  });

  it('names every site the pages are on, one change in the singular, and rules in words', async () => {
    const two = withBChanges(
      { version: 1, changes: [B_CHANGES[0]] },
      {
        visual_config: {
          version: 1,
          editor_url: 'https://shop.example.com/',
          pages: [
            { match: 'exact', url: 'https://shop.example.com/' },
            { match: 'prefix', url: 'https://shop.example.com/sale/' },
            { match: 'exact', url: 'https://blog.example.com/' },
          ],
        },
        targeting_rules: {
          logical_operator: 'AND',
          groups: [{ logical_operator: 'AND', conditions: [{ attribute: 'country', operator: 'equals', value: 'US' }] }],
        },
      },
    );
    await renderPage(two);
    fireEvent.click(startButton());
    const shown = lines();
    expect(shown.question).toBe(
      "Start 'Homepage headline'? From now, visitors who match see these changes on shop.example.com and blog.example.com:",
    );
    expect(shown.variants).toEqual(['Variant B: 1 page change']);
    expect(shown.who).toMatch(/^Who can join:People who match all of these conditions:country/);
  });

  it('a paused visual experiment confirms too, and its Start sends the version', async () => {
    await renderPage(visualDraft({ status: 'paused', start_date: '2026-10-02T10:00:00' }));
    fireEvent.click(startButton());
    expect(dialog()).not.toBeNull();
    expect(starts()).toHaveLength(0);
    fireEvent.click(within(dialog() as HTMLElement).getByTestId('confirm-yes'));
    await waitFor(() => expect(starts()).toHaveLength(1));
    expect(starts()[0][1]?.json).toEqual({ design_etag: ETAG_1 });
  });

  it('Escape closes it, sends nothing, and puts focus back on Start', async () => {
    await renderPage(visualDraft());
    startButton().focus();
    fireEvent.click(startButton());
    fireEvent.keyDown(dialog() as HTMLElement, { key: 'Escape' });
    expect(dialog()).toBeNull();
    expectFocusOnStart('Escape');
    expect(starts()).toHaveLength(0);
  });

  it('Cancel closes it, sends nothing, and puts focus back on Start', async () => {
    await renderPage(visualDraft());
    startButton().focus();
    fireEvent.click(startButton());
    fireEvent.click(within(dialog() as HTMLElement).getByTestId('confirm-cancel'));
    expect(dialog()).toBeNull();
    expectFocusOnStart('Cancel');
    expect(starts()).toHaveLength(0);
  });

  it('has no accessibility issue, open and after a 409', async () => {
    await renderPage(visualDraft(), { start: () => Promise.reject(apiError(409, STALE)) });
    fireEvent.click(startButton());
    const region = screen.getByTestId('experiment-detail');
    const open = await axe.run(region, { rules: { 'color-contrast': { enabled: false } } });
    expect(open.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(', ')}`)).toEqual([]);
    fireEvent.click(within(dialog() as HTMLElement).getByTestId('confirm-yes'));
    await screen.findByTestId('start-reload');
    const refused = await axe.run(region, { rules: { 'color-contrast': { enabled: false } } });
    expect(refused.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(', ')}`)).toEqual([]);
  });
});

describe('what Start sends', () => {
  it("exactly the design_etag of the version the page shows, never one read again", async () => {
    // A second read would answer a newer version: the start must not use it.
    let read = 0;
    await renderPage(visualDraft(), {
      get: () => (read++ === 0 ? visualDraft() : visualDraft({ design_etag: ETAG_2 })),
    });
    fireEvent.click(startButton());
    fireEvent.click(within(dialog() as HTMLElement).getByTestId('confirm-yes'));
    await waitFor(() => expect(starts()).toHaveLength(1));
    const body = starts()[0][1]?.json as { design_etag?: unknown };
    if (body?.design_etag !== ETAG_1) throw new Error(`sent ${String(body?.design_etag)} != shown ${ETAG_1}`);
    expect(body).toEqual({ design_etag: ETAG_1 });
    await screen.findByText('Active');
  });

  it("a save on the page replaces the object: the confirm shows the saved changes and Start sends the saved version, with no reload", async () => {
    const saved = withBChanges(
      { version: 1, changes: [...B_CHANGES, { op: 'set_attribute', selector: 'a.cta', name: 'href', value: '/sale' }] },
      { design_etag: ETAG_2 },
    );
    await renderPage(visualDraft(), { put: () => saved, start: () => ({ ...saved, status: 'active' }) });
    // Rendered from e1: 3 changes.
    expect(within(screen.getByTestId('visual-pages')).getAllByTestId('visual-change')).toHaveLength(3);
    fireEvent.click(screen.getByTestId('experiment-edit-variants'));
    fireEvent.change(screen.getByTestId('variant-allocation-0'), { target: { value: '40' } });
    fireEvent.change(screen.getByTestId('variant-allocation-1'), { target: { value: '60' } });
    fireEvent.click(screen.getByTestId('design-save'));
    await screen.findByTestId('design-saved');
    fireEvent.click(startButton());
    const shown = lines().variants;
    fireEvent.click(within(dialog() as HTMLElement).getByTestId('confirm-yes'));
    await waitFor(() => expect(starts()).toHaveLength(1));
    const sent = (starts()[0][1]?.json as { design_etag?: unknown })?.design_etag;
    if (sent !== ETAG_2) throw new Error(`start body ${sent === ETAG_1 ? 'e1' : String(sent)} != e2`);
    if (shown[0] !== 'Variant B: 4 page changes') throw new Error(`confirm ${shown[0]}, sent e2`);
    await screen.findByText('Active');
    expect(reads()).toHaveLength(1);
  });
});

describe('a 409', () => {
  async function refused(api: Api = {}) {
    await renderPage(visualDraft(), { start: () => Promise.reject(apiError(409, STALE)), ...api });
    fireEvent.click(startButton());
    fireEvent.click(within(dialog() as HTMLElement).getByTestId('confirm-yes'));
    return screen.findByTestId('action-error');
  }

  it("shows the API's text as written, in an alert that takes focus, with Reload", async () => {
    const alert = await refused();
    expect(alert).toHaveAttribute('role', 'alert');
    expect(alert.firstChild?.textContent).toBe(STALE);
    await waitFor(() => expect(document.activeElement).toBe(alert));
    expect(within(alert).getByTestId('start-reload')).toHaveTextContent('Reload');
  });

  it('Reload reads the experiment again; it neither opens the confirm nor starts', async () => {
    let release: (value: Experiment) => void = () => undefined;
    let read = 0;
    const alert = await refused({
      get: () =>
        read++ === 0 ? visualDraft() : new Promise<Experiment>((resolve) => (release = resolve)),
    });
    fireEvent.click(within(alert).getByTestId('start-reload'));
    // While it reads, the page changes say so.
    expect(screen.getByTestId('visual-pages')).toHaveAttribute('aria-busy', 'true');
    expect(screen.getByTestId('visual-pages-loading')).toHaveTextContent('Loading page changes…');
    await act(async () => {
      release(withBChanges({ version: 1, changes: [B_CHANGES[0]] }, { design_etag: ETAG_2 }));
    });
    await waitFor(() => expect(screen.queryByTestId('action-error')).toBeNull());
    expect(reads()).toHaveLength(2);
    expect(within(screen.getByTestId('visual-pages')).getAllByTestId('visual-change')).toHaveLength(1);
    if (starts().length !== 1) throw new Error(`started after Reload: ${starts().length} start requests != 1`);
    expect(dialog()).toBeNull();
    expect(document.activeElement).toBe(screen.getByTestId('experiment-name'));
  });

  it('a Reload that fails says the page changes could not be loaded, and keeps the alert', async () => {
    let read = 0;
    const alert = await refused({
      get: () => (read++ === 0 ? visualDraft() : Promise.reject(apiError(503, 'unavailable'))),
    });
    fireEvent.click(within(alert).getByTestId('start-reload'));
    expect(await screen.findByTestId('visual-pages-error')).toHaveTextContent(
      "Could not load this experiment's page changes. Reload the page to try again.",
    );
    expect(screen.getByTestId('action-error')).toBeInTheDocument();
    expect(starts()).toHaveLength(1);
    expect(dialog()).toBeNull();
  });

  it("another refusal shows the API's text in the focused alert, with no Reload", async () => {
    const NO_CHANGES = 'No variant has any page changes, so every visitor would see the same page.';
    await renderPage(withBChanges(null), { start: () => Promise.reject(apiError(400, NO_CHANGES)) });
    fireEvent.click(startButton());
    expect(lines().variants).toEqual(['Variant B: 0 page changes']);
    fireEvent.click(within(dialog() as HTMLElement).getByTestId('confirm-yes'));
    const alert = await screen.findByTestId('action-error');
    expect(alert.textContent).toBe(NO_CHANGES);
    await waitFor(() => expect(document.activeElement).toBe(alert));
    expect(screen.queryByTestId('start-reload')).toBeNull();
  });
});

describe('an experiment that is not visual', () => {
  it.each<[string, Partial<Experiment>]>([
    ['visual_config null', { visual_config: null, design_etag: null }],
    ['no visual_config at all', { visual_config: undefined, design_etag: undefined }],
  ])('%s: Start sends at once, with no body and no confirm', async (_n, overrides) => {
    await renderPage(withBChanges(null, overrides));
    fireEvent.click(startButton());
    const opened = dialog() === null ? 0 : 1;
    if (opened !== 0) throw new Error(`non-visual confirm ${opened} != 0`);
    await waitFor(() => expect(starts()).toHaveLength(1));
    expect(starts()[0][1]).toEqual({ method: 'POST' });
    await screen.findByText('Active');
  });
});
