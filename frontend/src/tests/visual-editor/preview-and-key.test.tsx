/**
 * A visual experiment's page, its preview controls and website keys (#1545).
 *
 * - Each variant row offers [Preview], [Open a phone-sized window], [Show a
 *   code for your phone] and [Copy preview link] to a user who may change the
 *   experiment. The first one used makes the variant's preview link, one
 *   request; the page keeps it in memory, never in storage. A preview opens
 *   in a new window; a blocked one says so. A refusal shows the API's words,
 *   focused.
 * - Each site the pages are on offers [Create a key for your website]: a key
 *   with no scopes named "Website: <host>", shown once, with what it can do.
 */
import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import axe from 'axe-core';
import { ApiError, apiFetch } from '@/services/api';
import { VisualPagesSection } from '@/components/experiments/VisualPagesSection';
import { PHONE_WINDOW } from '@/components/experiments/VisualPreviewControls';
import { WEBSITE_KEY_COPY } from '@/components/experiments/WebsiteKeys';
import { visualDraft } from '../pages/helpers/visualExperiment';
import { count } from './panel-env';

jest.mock('@/services/api', () => ({
  ...jest.requireActual('@/services/api'),
  apiFetch: jest.fn(),
}));
jest.mock('@/services/twoFactor', () => ({
  qrCodeDataUrl: jest.fn(async () => 'data:image/gif;base64,R0lGODlhAQABAAAAACw='),
}));

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;
const LINK = { url: 'https://shop.example.com/#controlvar-preview=' + 'p'.repeat(43), expires_at: '2026-12-01T10:00:00Z' };
const KEY = { id: 'k-1', name: 'Website: shop.example.com', key: 'ek_' + 'k'.repeat(40), prefix: 'ek_kkkk', created_at: '2026-11-29T00:00:00Z', environment: 'production' };

/**
 * What the key can do, copied by hand from the design it was built to, word for word. Each sentence is a
 * claim the pull request pins to a test; the constant the page shows must not drift from these words.
 */
const DESIGNED_KEY_WORDS =
  'This key goes in your page, so anyone who opens the page can read it. It can do anything a browser SDK key can do. ' +
  'It has no scopes, so the routes that need sdk:ruleset or mcp:read refuse it. It answers for whichever visitor id it is ' +
  'sent: which variant that id gets, whether it is in a segment, and which experiments it is assigned to. The key is yours: ' +
  'if your Controlvar account is turned off it stops working, and visitors see your pages as they are.';

type Call = { path: string; init: { method?: string; json?: unknown } };
let calls: Call[];
let refuse: ApiError | null;

beforeEach(() => {
  calls = [];
  refuse = null;
  mockedApiFetch.mockReset();
  mockedApiFetch.mockImplementation((async (path: string, init: Call['init'] = {}) => {
    calls.push({ path, init });
    if (refuse) throw refuse;
    if (path.endsWith('/visual/preview-links')) return LINK;
    if (path === '/api/v1/api-keys') return KEY;
    throw new Error(`unexpected ${path}`);
  }) as unknown as typeof apiFetch);
});

const posts = () => calls.filter((call) => call.path.endsWith('/visual/preview-links'));
const variantRow = (name: string) =>
  within(screen.getByTestId('visual-pages'))
    .getAllByTestId('visual-variant')
    .find((li) => li.querySelector('p')?.textContent === name) as HTMLElement;
const control = (row: HTMLElement, name: string) => within(row).getByRole('button', { name });

async function settle(): Promise<void> {
  await act(async () => {
    for (let i = 0; i < 10; i += 1) await Promise.resolve();
  });
}

/** A window as window.open answers: a page of its own, which records where it was sent. */
function fakeWindow() {
  const doc = document.implementation.createHTMLDocument('');
  const sent: { href: string; rel: string }[] = [];
  const win = { opener: {} as unknown, document: doc, close: jest.fn(), location: { replace: jest.fn() } };
  doc.addEventListener('click', (event) => {
    const link = event.target as HTMLAnchorElement;
    sent.push({ href: link.href, rel: link.rel });
    event.preventDefault();
  });
  return { win, sent };
}

describe('the preview controls', () => {
  it('offer the four controls in each row; the first use makes one link, which the others reuse', async () => {
    const opened = fakeWindow();
    const open = jest.spyOn(window, 'open').mockImplementation(() => opened.win as unknown as Window);
    const writeText = jest.fn(async () => undefined);
    Object.assign(navigator, { clipboard: { writeText } });
    render(<VisualPagesSection experiment={visualDraft()} mayChange />);
    const row = variantRow('Variant B');
    expect(within(row).getAllByRole('button').map((b) => b.textContent)).toEqual([
      'Preview',
      'Open a phone-sized window',
      'Show a code for your phone',
      'Copy preview link',
    ]);
    fireEvent.click(control(row, 'Copy preview link'));
    await settle();
    fireEvent.click(control(row, 'Open a phone-sized window'));
    await settle();
    fireEvent.click(control(row, 'Show a code for your phone'));
    await settle();
    count('posts', posts().length, 1);
    expect(posts()[0].init.json).toEqual({ variant_id: 'v-2' });
    expect(writeText).toHaveBeenCalledWith(LINK.url);
    // The date is the link's own expiry, as this browser writes a date and time.
    const until = new Date(LINK.expires_at).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
    expect(until).toMatch(/2026/);
    expect(within(row).getByTestId('visual-preview-notice').textContent).toBe(
      `Anyone with this link can see this variant on your page until ${until}. Opening it is not counted.`,
    );
    open.mockRestore();
  });

  it('a copy that fails shows the link as text, to select and copy', async () => {
    const clipboard = navigator.clipboard;
    Object.assign(navigator, { clipboard: undefined });
    try {
      render(<VisualPagesSection experiment={visualDraft()} mayChange />);
      const row = variantRow('Variant B');
      fireEvent.click(control(row, 'Copy preview link'));
      await settle();
      expect(within(row).getByTestId('visual-preview-status')).toHaveTextContent('Could not copy. Select the link and copy it.');
      const shown = within(row).queryByText(LINK.url);
      if (shown === null) throw new Error('the link to copy is not on screen');
      expect(shown.closest('a')).toBeNull();
    } finally {
      Object.assign(navigator, { clipboard });
    }
  });

  it('the phone-sized window opens in the click, at phone size, and is sent to the link', async () => {
    const opened = fakeWindow();
    const open = jest.spyOn(window, 'open').mockImplementation(() => opened.win as unknown as Window);
    render(<VisualPagesSection experiment={visualDraft()} mayChange />);
    fireEvent.click(control(variantRow('Variant B'), 'Open a phone-sized window'));
    expect(open).toHaveBeenCalledWith('', PHONE_WINDOW.name, 'popup,width=390,height=844');
    expect(PHONE_WINDOW.name).toBe('controlvar-phone');
    await settle();
    expect(opened.win.opener).toBeNull();
    expect(opened.sent).toEqual([{ href: LINK.url, rel: 'noopener noreferrer' }]);
    open.mockRestore();
  });

  it('[Preview] opens the link in a new window, the first time and after', async () => {
    const opened = fakeWindow();
    const open = jest.spyOn(window, 'open').mockImplementation(() => opened.win as unknown as Window);
    render(<VisualPagesSection experiment={visualDraft()} mayChange />);
    const row = variantRow('Variant B');
    fireEvent.click(control(row, 'Preview'));
    await settle();
    expect(open).toHaveBeenLastCalledWith('', '_blank', undefined);
    expect(opened.win.opener).toBeNull();
    expect(opened.sent.map((s) => s.href)).toEqual([LINK.url]);
    fireEvent.click(control(row, 'Preview'));
    expect(open).toHaveBeenLastCalledWith(LINK.url, '_blank', 'noopener,noreferrer');
    count('posts', posts().length, 1);
    open.mockRestore();
  });

  it('a blocked window says so, and makes no link', async () => {
    const open = jest.spyOn(window, 'open').mockImplementation(() => null);
    render(<VisualPagesSection experiment={visualDraft()} mayChange />);
    fireEvent.click(control(variantRow('Variant B'), 'Open a phone-sized window'));
    await settle();
    const blocked = screen.queryByTestId('visual-preview-blocked');
    if (blocked === null) throw new Error('blocked text missing');
    expect(blocked).toHaveTextContent('Your browser blocked the window. Allow pop-ups for this site, or open the preview on your phone.');
    count('posts', posts().length, 0);
    open.mockRestore();
  });

  it('the code is the link drawn here, with the link and [Copy] beside it, and named for the variant', async () => {
    render(<VisualPagesSection experiment={visualDraft()} mayChange />);
    fireEvent.click(control(variantRow('Variant B'), 'Show a code for your phone'));
    await settle();
    const code = screen.getByTestId('visual-preview-code');
    expect(within(code).getByRole('img')).toHaveAttribute('alt', 'Code that opens the preview of Variant B on your phone');
    expect(within(code).getByRole('img').getAttribute('src')).toMatch(/^data:image\/gif;base64,/);
    expect(within(code).getByTestId('visual-preview-link').textContent).toBe(LINK.url);
    expect(within(code).queryAllByRole('link')).toEqual([]);
    expect(within(code).getByRole('button', { name: 'Copy' })).toBeInTheDocument();
  });

  it("a refusal shows the API's words as they are, focused", async () => {
    refuse = new ApiError({ status: 422, detail: "A page of this experiment is on a site this server does not accept." });
    render(<VisualPagesSection experiment={visualDraft()} mayChange />);
    fireEvent.click(control(variantRow('Variant B'), 'Show a code for your phone'));
    await settle();
    const alert = screen.getByTestId('visual-preview-error');
    expect(alert).toHaveTextContent("A page of this experiment is on a site this server does not accept.");
    expect(document.activeElement).toBe(alert);
  });

  it('are not offered to a user who may not change the experiment', () => {
    render(<VisualPagesSection experiment={visualDraft()} mayChange={false} />);
    count('preview controls', screen.queryAllByTestId('visual-preview').length, 0);
  });

  it('keep the link out of the browser\'s storage', async () => {
    const proto = Object.getPrototypeOf(window.localStorage) as Storage;
    const used: string[] = [];
    const spies = (['getItem', 'setItem', 'removeItem', 'key', 'clear'] as const).map((name) =>
      jest.spyOn(proto, name).mockImplementation(function (this: Storage) {
        used.push(`${this === window.localStorage ? 'localStorage' : 'sessionStorage'}.${name}`);
        return null as never;
      }),
    );
    try {
      render(<VisualPagesSection experiment={visualDraft()} mayChange />);
      fireEvent.click(control(variantRow('Variant B'), 'Show a code for your phone'));
      await settle();
      expect(screen.getByTestId('visual-preview-code')).toBeInTheDocument();
      expect(used).toEqual([]);
    } finally {
      for (const spy of spies) spy.mockRestore();
    }
  });
});

describe('the website key', () => {
  it('one button per site; the key has no scopes, is named for the site, and says what it can do', async () => {
    const experiment = visualDraft({
      visual_config: {
        version: 1,
        editor_url: 'https://shop.example.com/',
        pages: [
          { match: 'exact', url: 'https://shop.example.com/' },
          { match: 'prefix', url: 'https://shop.example.com/products/' },
          { match: 'exact', url: 'https://help.example.com/' },
        ],
        goals: [],
      },
    });
    render(<VisualPagesSection experiment={experiment} />);
    const keys = screen.getByTestId('website-keys');
    expect(within(keys).getAllByRole('button').map((b) => b.getAttribute('aria-label'))).toEqual([
      'Create a key for your website: shop.example.com',
      'Create a key for your website: help.example.com',
    ]);
    expect(keys).toHaveTextContent(WEBSITE_KEY_COPY.about);
    expect(WEBSITE_KEY_COPY.about).toBe(DESIGNED_KEY_WORDS);
    fireEvent.click(within(keys).getAllByRole('button')[0]);
    await settle();
    const created = calls.filter((call) => call.path === '/api/v1/api-keys');
    count('keys created', created.length, 1);
    const body = created[0].init.json as Record<string, unknown>;
    if (!('scopes' in body)) throw new Error('scopes missing != []');
    if (JSON.stringify(body.scopes) !== '[]') throw new Error(`${JSON.stringify(body.scopes)} != []`);
    expect(body).toEqual({ name: 'Website: shop.example.com', environment: 'production', scopes: [] });
    const shown = screen.getByTestId('website-key-shown');
    expect(shown).toHaveTextContent("Copy this key now. It won't be shown again.");
    expect(within(shown).getByTestId('website-key-value').textContent).toBe(KEY.key);
    expect(document.activeElement).toBe(shown);
  });

  it('is shown once: gone after Done, and not shown again when the page renders the section anew', async () => {
    const page = render(<VisualPagesSection experiment={visualDraft()} />);
    fireEvent.click(within(screen.getByTestId('website-keys')).getByRole('button'));
    await settle();
    expect(screen.getByTestId('website-key-value')).toBeInTheDocument();
    page.unmount();
    render(<VisualPagesSection experiment={visualDraft()} />);
    if (screen.queryByTestId('website-key-value') !== null) throw new Error('key shown again after a re-render');
    fireEvent.click(within(screen.getByTestId('website-keys')).getByRole('button'));
    await settle();
    fireEvent.click(screen.getByRole('button', { name: 'Done' }));
    if (screen.queryByTestId('website-key-value') !== null) throw new Error('key shown again after Done');
  });

  it("a refusal shows the API's words as they are, focused", async () => {
    refuse = new ApiError({ status: 422, detail: 'The name is at most 100 characters.' });
    render(<VisualPagesSection experiment={visualDraft()} />);
    fireEvent.click(within(screen.getByTestId('website-keys')).getByRole('button'));
    await settle();
    const alert = screen.getByTestId('website-key-error');
    expect(alert).toHaveTextContent('The name is at most 100 characters.');
    expect(document.activeElement).toBe(alert);
  });

  it('shows the key and its site tag, and the tag only in its own place', async () => {
    render(<VisualPagesSection experiment={visualDraft()} />);
    fireEvent.click(within(screen.getByTestId('website-keys')).getByRole('button'));
    await settle();
    const tag = screen.getByTestId('website-tag').textContent ?? '';
    const text = (screen.getByTestId('website-keys').textContent ?? '').replace(tag, '');
    for (const word of ['<script', 'data-api-key', 'data-api-url', 'snippet']) {
      if (text.toLowerCase().includes(word)) throw new Error(`'${word}' shown`);
    }
    expect(tag).toContain(KEY.key);
  });
});

describe('accessibility', () => {
  it('has no axe issues: the controls, the code, a blocked window, and a key shown', async () => {
    const open = jest.spyOn(window, 'open').mockImplementation(() => null);
    render(<VisualPagesSection experiment={visualDraft()} mayChange />);
    const row = variantRow('Variant B');
    fireEvent.click(control(row, 'Show a code for your phone'));
    await settle();
    fireEvent.click(control(row, 'Open a phone-sized window'));
    fireEvent.click(within(screen.getByTestId('website-keys')).getByRole('button'));
    await settle();
    await waitFor(() => expect(screen.getByTestId('website-key-shown')).toBeInTheDocument());
    const results = await axe.run(document.body);
    expect(results.violations.map((v) => v.id)).toEqual([]);
    open.mockRestore();
  });
});
