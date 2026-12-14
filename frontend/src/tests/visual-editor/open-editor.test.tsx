/**
 * [Open the visual editor] on a visual draft's page (#1545).
 *
 * - The click opens an empty window, then asks for the editor link (one
 *   `POST /api/v1/experiments/{id}/visual/editor-tickets`), then sends the
 *   window to exactly the link the API answered, and the page says
 *   "Opening <page> in the editor…".
 * - A refusal closes the window, which is sent nowhere, and shows the API's
 *   words, focused. A blocked window says so and asks for no link. A second
 *   click while a link is being made does nothing.
 * - The link is used for the window only: it is not stored, put in the
 *   page's address or shown.
 * - A draft with a start date shows the API's sentence instead of the button;
 *   the sentence is read from the server's source here, so the two cannot
 *   drift. A user who may not change the experiment, or an experiment that is
 *   not a draft, gets no button.
 */
import fs from 'fs';
import path from 'path';
import React from 'react';
import { act, fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import axe from 'axe-core';
import { ApiError, apiFetch } from '@/services/api';
import { VisualPagesSection } from '@/components/experiments/VisualPagesSection';
import { OPEN_EDITOR_COPY } from '@/components/experiments/OpenVisualEditor';
import { visualDraft } from '../pages/helpers/visualExperiment';
import { count } from './panel-env';

jest.mock('@/services/api', () => ({
  ...jest.requireActual('@/services/api'),
  apiFetch: jest.fn(),
}));
jest.mock('@/services/twoFactor', () => ({
  qrCodeDataUrl: jest.fn(async () => 'data:image/gif;base64,R0lGODlhAQABAAAAACw='),
}));

const SERVICE = path.join(__dirname, '..', '..', '..', '..', 'backend', 'app', 'services', 'visual_editor.py');
const MINT = '/api/v1/experiments/exp-1/visual/editor-tickets';
const OPEN_URL = 'https://shop.example.com/#controlvar-editor=' + 't'.repeat(43);
const LINK = { open_url: OPEN_URL, expires_at: '2026-12-01T10:02:00Z' };
const EDITOR_URL = 'https://shop.example.com/';

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;

/** What happened, in order: each window opened and each link asked for. */
let events: string[];
let mints: { path: string; init: { method?: string; json?: unknown } }[];
let answer: () => Promise<unknown>;

beforeEach(() => {
  events = [];
  mints = [];
  answer = async () => LINK;
  mockedApiFetch.mockReset();
  mockedApiFetch.mockImplementation((async (requested: string, init: { method?: string; json?: unknown } = {}) => {
    if (requested === MINT) {
      events.push('link');
      mints.push({ path: requested, init });
      return answer();
    }
    if (requested === '/api/v1/experiments/visual/page-origins') return { state: 'ok', detail: null, origins: [] };
    throw new Error(`unexpected ${requested}`);
  }) as unknown as typeof apiFetch);
});

afterEach(() => {
  jest.restoreAllMocks();
});

async function settle(): Promise<void> {
  await act(async () => {
    for (let i = 0; i < 10; i += 1) await Promise.resolve();
  });
}

/**
 * A window as window.open answers: a page of its own. It records every
 * address it is sent to, by a link clicked in its page or through its
 * location (set, `href`, `assign`, `replace`).
 */
function recordingWindow() {
  const doc = document.implementation.createHTMLDocument('');
  const sent: string[] = [];
  doc.addEventListener('click', (event) => {
    const link = (event.target as Element).closest('a');
    if (link !== null) {
      sent.push(link.getAttribute('href') ?? '');
      event.preventDefault();
    }
  });
  const location = {
    assign: (url: string) => sent.push(String(url)),
    replace: (url: string) => sent.push(String(url)),
  };
  Object.defineProperty(location, 'href', {
    get: () => 'about:blank',
    set: (url: string) => sent.push(String(url)),
  });
  const win = { opener: {} as unknown, document: doc, close: jest.fn() };
  Object.defineProperty(win, 'location', {
    get: () => location,
    set: (url: string) => sent.push(String(url)),
  });
  return { win, sent };
}

function opening(win: unknown) {
  return jest.spyOn(window, 'open').mockImplementation(() => {
    events.push('window');
    return win as Window;
  });
}

const button = () => screen.getByRole('button', { name: OPEN_EDITOR_COPY.open });

/** The API's sentence for a visual draft with a start date, as the server's source writes it. */
function serverDatedDraft(): string {
  const source = fs.readFileSync(SERVICE, 'utf8');
  const found = source.match(/^DATED_DRAFT = \(\n((?:[ \t]+"[^"\n]*"\n)+)\)/m);
  if (found === null) throw new Error('DATED_DRAFT not found in backend/app/services/visual_editor.py');
  return Array.from(found[1].matchAll(/"([^"\n]*)"/g))
    .map((m) => m[1])
    .join('');
}

describe('opening the editor', () => {
  it('opens a window in the click, asks for the link, and sends the window to exactly that link', async () => {
    const opened = recordingWindow();
    const open = opening(opened.win);
    render(<VisualPagesSection experiment={visualDraft()} mayChange />);
    fireEvent.click(button());
    expect(open).toHaveBeenCalledWith('', '_blank');
    await settle();
    expect(events).toEqual(['window', 'link']);
    count('link requests', mints.length, 1);
    expect(mints[0].init.method).toBe('POST');
    expect(mints[0].init.json).toBeUndefined();
    expect(opened.sent).toEqual([OPEN_URL]);
    if (opened.win.opener !== null) throw new Error('the new window still points back at this page');
    expect(opened.win.close).not.toHaveBeenCalled();
    const status = screen.getByTestId('visual-editor-status');
    expect(status).toHaveAttribute('role', 'status');
    expect(status.textContent).toBe(`Opening ${EDITOR_URL} in the editor…`);
  });

  it.each([
    [422, 'Controlvar cannot open the editor on https://shop.example.com: your Controlvar server does not accept requests from that site. Ask whoever runs Controlvar to add it to CORS_ORIGINS and restart it.'],
    [403, 'Your Controlvar server does not know this dashboard\'s address (https://dash.example.com), so it will not open the editor. Ask whoever runs Controlvar to add it to DASHBOARD_ORIGINS.'],
    [400, 'This experiment is no longer a draft, so the visual editor cannot open it.'],
  ])('a %i closes the window, sends it nowhere, and shows the API\'s words, focused', async (status, detail) => {
    answer = async () => {
      throw new ApiError({ status, detail });
    };
    const opened = recordingWindow();
    opening(opened.win);
    render(<VisualPagesSection experiment={visualDraft()} mayChange />);
    fireEvent.click(button());
    await settle();
    if (opened.sent.length !== 0) throw new Error(`window sent after ${status}: ${JSON.stringify(opened.sent)}`);
    count('windows closed', opened.win.close.mock.calls.length, 1);
    const alert = screen.getByTestId('visual-editor-error');
    expect(alert).toHaveAttribute('role', 'alert');
    expect(alert.textContent).toBe(detail);
    expect(alert).toHaveFocus();
    expect(screen.queryByTestId('visual-editor-status')).toBeNull();
  });

  it('focuses the refusal again on the next task when the first focus does not take (Firefox)', async () => {
    jest.useFakeTimers();
    try {
      answer = async () => {
        throw new ApiError({ status: 422, detail: 'Refused.' });
      };
      opening(recordingWindow().win);
      const realFocus = HTMLElement.prototype.focus;
      let ignored = 0;
      jest.spyOn(HTMLElement.prototype, 'focus').mockImplementation(function (this: HTMLElement, options) {
        if (this.dataset.testid === 'visual-editor-error' && ignored === 0) {
          ignored += 1;
          return;
        }
        realFocus.call(this, options);
      });
      render(<VisualPagesSection experiment={visualDraft()} mayChange />);
      fireEvent.click(button());
      await settle();
      const alert = screen.getByTestId('visual-editor-error');
      count('focus calls not taken', ignored, 1);
      expect(document.activeElement).toBe(document.body);
      act(() => {
        jest.advanceTimersByTime(0);
      });
      expect(alert).toHaveFocus();
    } finally {
      jest.useRealTimers();
    }
  });

  it.each(['data:text/html,hello', 'ftp://shop.example.com/', 'not an address'])(
    'a link that is not an http or https address (%s) closes the window, sends it nowhere, and shows the refusal',
    async (openUrl) => {
      answer = async () => ({ open_url: openUrl, expires_at: LINK.expires_at });
      const opened = recordingWindow();
      opening(opened.win);
      render(<VisualPagesSection experiment={visualDraft()} mayChange />);
      fireEvent.click(button());
      await settle();
      if (opened.sent.length !== 0) throw new Error(`window sent to ${JSON.stringify(opened.sent)}`);
      count('windows closed', opened.win.close.mock.calls.length, 1);
      expect(screen.getByTestId('visual-editor-error').textContent).toBe(OPEN_EDITOR_COPY.failed);
      expect(screen.queryByTestId('visual-editor-status')).toBeNull();
    },
  );

  it('a blocked window says so and asks for no link', async () => {
    jest.spyOn(window, 'open').mockImplementation(() => null);
    render(<VisualPagesSection experiment={visualDraft()} mayChange />);
    fireEvent.click(button());
    await settle();
    count('link requests', mints.length, 0);
    expect(screen.getByTestId('visual-editor-blocked')).toHaveTextContent(OPEN_EDITOR_COPY.blocked);
  });

  it('a second click while the link is being made opens no window and asks for no link', async () => {
    let release: (value: unknown) => void = () => undefined;
    answer = () => new Promise((resolve) => (release = resolve));
    const opened = recordingWindow();
    const open = opening(opened.win);
    render(<VisualPagesSection experiment={visualDraft()} mayChange />);
    fireEvent.click(button());
    fireEvent.click(button());
    await settle();
    count('windows opened', open.mock.calls.length, 1);
    count('link requests', mints.length, 1);
    await act(async () => release(LINK));
    await settle();
    expect(opened.sent).toEqual([OPEN_URL]);
  });

  it('keeps the link out of storage, out of the page address, off the page and out of the console', async () => {
    const proto = Object.getPrototypeOf(window.localStorage) as Storage;
    const used: string[] = [];
    for (const name of ['setItem', 'getItem'] as const) {
      jest.spyOn(proto, name).mockImplementation(function (this: Storage, ...args: unknown[]) {
        used.push(`${name}(${args.map(String).join(', ')})`);
        return null as never;
      });
    }
    const logged: string[] = [];
    for (const name of ['log', 'info', 'warn', 'error', 'debug'] as const) {
      jest.spyOn(console, name).mockImplementation((...args: unknown[]) => {
        logged.push(`console.${name}(${args.map(String).join(', ')})`);
      });
    }
    const push = jest.spyOn(window.history, 'pushState');
    const replace = jest.spyOn(window.history, 'replaceState');
    const before = window.location.href;
    opening(recordingWindow().win);
    render(<VisualPagesSection experiment={visualDraft()} mayChange />);
    fireEvent.click(button());
    await settle();
    expect(screen.getByTestId('visual-editor-status')).toBeInTheDocument();
    count('storage calls', used.length, 0);
    if (logged.length !== 0) throw new Error(`console calls ${logged.length} != 0: ${logged.join(' ')}`);
    count('history changes', push.mock.calls.length + replace.mock.calls.length, 0);
    expect(window.location.href).toBe(before);
    if (document.body.innerHTML.includes(OPEN_URL)) throw new Error('the editor link is shown on the page');
  });
});

describe('when the button is not offered', () => {
  it("a draft with a start date shows the API's own sentence instead", async () => {
    const draft = visualDraft({ start_date: '2026-12-24T09:00:00Z' });
    render(<VisualPagesSection experiment={draft} mayChange />);
    expect(screen.queryByTestId('visual-editor-page')).toBeNull();
    expect(screen.getByTestId('visual-editor-dated').textContent).toBe(serverDatedDraft());
    expect(OPEN_EDITOR_COPY.dated).toBe(serverDatedDraft());
  });

  it.each([
    ['a user who may not change it', visualDraft(), false],
    ['an active experiment', visualDraft({ status: 'active' }), true],
    ['a paused experiment', visualDraft({ status: 'paused' }), true],
    ['a completed experiment', visualDraft({ status: 'completed' }), true],
  ] as const)('%s gets no button and no sentence', (_label, experiment, mayChange) => {
    render(<VisualPagesSection experiment={experiment} mayChange={mayChange} />);
    expect(screen.queryByTestId('visual-editor-page')).toBeNull();
    expect(screen.queryByTestId('visual-editor-dated')).toBeNull();
  });
});

describe('the keyboard alone', () => {
  it.each(['{Enter}', ' '])('reaches the button first and opens the editor with %s', async (key) => {
    const user = userEvent.setup();
    const opened = recordingWindow();
    opening(opened.win);
    render(<VisualPagesSection experiment={visualDraft()} mayChange />);
    await user.tab();
    expect(button()).toHaveFocus();
    await user.keyboard(key);
    await settle();
    expect(opened.sent).toEqual([OPEN_URL]);
    expect(screen.getByTestId('visual-editor-status').textContent).toBe(`Opening ${EDITOR_URL} in the editor…`);
  });
});

describe('accessibility', () => {
  async function violations(): Promise<string[]> {
    const results = await axe.run(document.body);
    return results.violations.map((v) => v.id);
  }

  it('has no axe issues: idle, opening, refused and dated', async () => {
    const view = render(
      <main>
        <VisualPagesSection experiment={visualDraft()} mayChange />
      </main>,
    );
    await settle();
    expect(await violations()).toEqual([]);
    opening(recordingWindow().win);
    fireEvent.click(button());
    await settle();
    expect(screen.getByTestId('visual-editor-status')).toBeInTheDocument();
    expect(await violations()).toEqual([]);
    view.unmount();
    jest.restoreAllMocks();

    answer = async () => {
      throw new ApiError({ status: 422, detail: 'Refused.' });
    };
    opening(recordingWindow().win);
    const refused = render(
      <main>
        <VisualPagesSection experiment={visualDraft()} mayChange />
      </main>,
    );
    fireEvent.click(button());
    await settle();
    expect(screen.getByTestId('visual-editor-error')).toBeInTheDocument();
    expect(await violations()).toEqual([]);
    refused.unmount();

    render(
      <main>
        <VisualPagesSection experiment={visualDraft({ start_date: '2026-12-24T09:00:00Z' })} mayChange />
      </main>,
    );
    await settle();
    expect(await violations()).toEqual([]);
  });
});
