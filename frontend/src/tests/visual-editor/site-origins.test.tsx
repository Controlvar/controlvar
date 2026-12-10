/**
 * Which of a visual experiment's sites the Controlvar server accepts (#1545).
 *
 * - On the experiment's page, for a user who may change the experiment: one
 *   request with the experiment's editor page and each of its pages, as
 *   stored, on load and on [Check again]; nothing else is sent.
 * - One row per site: "<host>: allowed", or "<host>: not allowed yet." with
 *   the server's words and "The script needs this too." A site is allowed only
 *   when every address sent for it is.
 * - A state of the server that answers for every site shows its words in place
 *   of the rows; a refusal shows the API's words.
 * - The answer is text in a status region, held only while it is shown; focus
 *   moves to it only after [Check again].
 */
import React from 'react';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import axe from 'axe-core';
import { ApiError, apiFetch } from '@/services/api';
import { VisualPagesSection } from '@/components/experiments/VisualPagesSection';
import { SITE_ORIGINS_COPY } from '@/components/experiments/SiteOrigins';
import type { VisualPage } from '@/types/experiments';
import { visualDraft } from '../pages/helpers/visualExperiment';

jest.mock('@/services/api', () => ({
  ...jest.requireActual('@/services/api'),
  apiFetch: jest.fn(),
}));
jest.mock('@/services/twoFactor', () => ({
  qrCodeDataUrl: jest.fn(async () => 'data:image/gif;base64,R0lGODlhAQABAAAAACw='),
}));

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;
const READ = '/api/v1/experiments/visual/page-origins';

const NOT_ALLOWED = (origin: string) =>
  `Controlvar cannot open the editor on ${origin}: your Controlvar server does not accept requests from that site. ` +
  'Ask whoever runs Controlvar to add it to CORS_ORIGINS and restart it.';
const EVERY_SITE =
  'The visual editor is off on this server, because CORS_ORIGINS is * (every site). Ask whoever runs Controlvar to list your sites in CORS_ORIGINS instead.';
const NO_DASHBOARD = 'The visual editor needs this dashboard\'s address: set DASHBOARD_ORIGINS or PUBLIC_BASE_URL.';

type Call = { path: string; init: { method?: string; query?: { origin?: string[] } } };
let calls: Call[];
/** The server's answer: by default, each origin whose host is not in `refused` is allowed. */
let answer: (values: string[]) => unknown;
let refused: string[];

function originOf(value: string): string {
  return new URL(value).origin;
}

beforeEach(() => {
  calls = [];
  refused = [];
  answer = (values) => ({
    state: 'ok',
    detail: null,
    origins: values.map((value) =>
      refused.includes(originOf(value))
        ? { origin: value, allowed: false, reason: 'not_allowed', detail: NOT_ALLOWED(originOf(value)) }
        : { origin: value, allowed: true, reason: null, detail: null },
    ),
  });
  mockedApiFetch.mockReset();
  mockedApiFetch.mockImplementation((async (path: string, init: Call['init'] = {}) => {
    calls.push({ path, init });
    if (path === READ) return answer(init.query?.origin ?? []);
    throw new Error(`unexpected ${path}`);
  }) as unknown as typeof apiFetch);
});

const reads = () => calls.filter((call) => call.path === READ);
const sent = (index = 0) => reads()[index].init.query?.origin ?? [];
const rows = () => screen.queryAllByTestId('site-origin').map((li) => li.textContent);

async function settle(): Promise<void> {
  await act(async () => {
    for (let i = 0; i < 10; i += 1) await Promise.resolve();
  });
}

function count(name: string, actual: number, expected: number): void {
  if (actual !== expected) throw new Error(`${name} ${actual} != ${expected}`);
}

function withPages(pages: VisualPage[], editorUrl = pages[0].url) {
  return visualDraft({ visual_config: { version: 1, editor_url: editorUrl, pages, goals: [] } });
}

const SHOP_AND_STAGING = withPages(
  [
    { match: 'exact', url: 'https://shop.example.com/' },
    { match: 'prefix', url: 'https://shop.example.com/products/' },
    { match: 'exact', url: 'https://staging.example.com/' },
  ],
  'https://shop.example.com/?from=dashboard',
);

describe('the request', () => {
  it("is one, on load, with the experiment's editor page and each page as stored, and nothing else", async () => {
    render(<VisualPagesSection experiment={SHOP_AND_STAGING} mayChange />);
    await settle();
    count('read requests', reads().length, 1);
    const mine = [
      'https://shop.example.com/?from=dashboard',
      'https://shop.example.com/',
      'https://shop.example.com/products/',
      'https://staging.example.com/',
    ];
    const outside = sent().filter((value) => !mine.includes(value));
    if (outside.length) throw new Error(`a value outside this experiment's URLs: ${outside.join(', ')}`);
    expect(sent()).toEqual(mine);
    expect(reads()[0].init.method ?? 'GET').toBe('GET');
  });

  it('sends a page that is also the editor page once', async () => {
    render(<VisualPagesSection experiment={visualDraft()} mayChange />);
    await settle();
    expect(sent()).toEqual(['https://shop.example.com/', 'https://shop.example.com/products/']);
  });

  it('holds an experiment with every page it may have in one call', async () => {
    const pages: VisualPage[] = Array.from({ length: 10 }, (_, i) => ({ match: 'exact', url: `https://shop.example.com/p${i}` }));
    render(<VisualPagesSection experiment={withPages(pages, 'https://shop.example.com/p0?editor=1')} mayChange />);
    await settle();
    count('read requests', reads().length, 1);
    if (sent().length > 11) throw new Error(`values in one call ${sent().length} > 11`);
    expect(sent()).toHaveLength(11);
  });

  it('is not made for a user who may not change the experiment, and no row shows', async () => {
    render(<VisualPagesSection experiment={SHOP_AND_STAGING} mayChange={false} />);
    await settle();
    count('read requests', reads().length, 0);
    expect(screen.queryByTestId('site-origins')).not.toBeInTheDocument();
  });

  it('[Check again] asks once more, with the same values', async () => {
    render(<VisualPagesSection experiment={SHOP_AND_STAGING} mayChange />);
    await settle();
    fireEvent.click(screen.getByRole('button', { name: 'Check again' }));
    await settle();
    count('read requests', reads().length, 2);
    expect(sent(1)).toEqual(sent(0));
  });
});

describe('the rows', () => {
  it('one per site: allowed, or not allowed yet with the server\'s words and that the script needs it too', async () => {
    refused = ['https://staging.example.com'];
    render(<VisualPagesSection experiment={SHOP_AND_STAGING} mayChange />);
    await settle();
    const shown = rows();
    if (!shown.some((row) => row?.startsWith('staging.example.com: not allowed yet.'))) {
      throw new Error(`the not_allowed row is missing: ${JSON.stringify(shown)}`);
    }
    expect(shown).toEqual([
      'shop.example.com: allowed',
      `staging.example.com: not allowed yet. ${NOT_ALLOWED('https://staging.example.com')} The script needs this too.`,
    ]);
  });

  it.each([
    ['last', 'https://shop.example.com/', 'http://shop.example.com/old'],
    ['first', 'http://shop.example.com/old', 'https://shop.example.com/'],
  ])('a site is allowed only when each of its addresses is: an http page refused, listed %s, makes the site not allowed yet', async (_order, one, two) => {
    refused = ['http://shop.example.com'];
    render(
      <VisualPagesSection
        experiment={withPages([
          { match: 'exact', url: one },
          { match: 'exact', url: two },
        ])}
        mayChange
      />,
    );
    await settle();
    const [row] = rows();
    if (row === 'shop.example.com: allowed') throw new Error('row allowed while http://shop.example.com is refused');
    expect(rows()).toEqual([
      `shop.example.com: not allowed yet. ${NOT_ALLOWED('http://shop.example.com')} The script needs this too.`,
    ]);
  });

  it('the page of a site whose name is not in ASCII is sent as stored, and its row is named as its pages are', async () => {
    render(<VisualPagesSection experiment={withPages([{ match: 'exact', url: 'https://xn--bcher-kva.example/' }])} mayChange />);
    await settle();
    expect(sent()).toEqual(['https://xn--bcher-kva.example/']);
    expect(rows()).toEqual(['xn--bcher-kva.example: allowed']);
  });

  it("are text: the server's words are never read as markup", async () => {
    answer = (values) => ({
      state: 'ok',
      detail: null,
      origins: values.map((value) => ({ origin: value, allowed: false, reason: 'not_allowed', detail: '<b>Ask</b> an administrator.' })),
    });
    render(<VisualPagesSection experiment={visualDraft()} mayChange />);
    await settle();
    const row = screen.getByTestId('site-origin');
    expect(row.textContent).toBe('shop.example.com: not allowed yet. <b>Ask</b> an administrator. The script needs this too.');
    expect(row.querySelector('b')).toBeNull();
  });
});

describe("the server's states and refusals", () => {
  it.each([
    ['every_site_allowed', EVERY_SITE],
    ['no_dashboard_origin', NO_DASHBOARD],
  ])('%s shows its words in place of the rows', async (state, detail) => {
    answer = () => ({ state, detail, origins: [] });
    render(<VisualPagesSection experiment={SHOP_AND_STAGING} mayChange />);
    await settle();
    count(`rows under ${state}`, rows().length, 0);
    expect(screen.getByTestId('site-origins-state').textContent).toBe(detail);
  });

  it("a refusal shows the API's words as they are", async () => {
    mockedApiFetch.mockImplementation((async (path: string, init: Call['init'] = {}) => {
      calls.push({ path, init });
      throw new ApiError({ status: 403, detail: "You don't have permission to update experiments" });
    }) as unknown as typeof apiFetch);
    render(<VisualPagesSection experiment={SHOP_AND_STAGING} mayChange />);
    await settle();
    const failed = screen.getByTestId('site-origins-failed');
    if (failed.textContent !== "You don't have permission to update experiments") throw new Error('detail not shown');
    count('rows', rows().length, 0);
  });

  it('an answer that is not one for each address sent is not read as rows', async () => {
    answer = () => ({});
    render(<VisualPagesSection experiment={SHOP_AND_STAGING} mayChange />);
    await settle();
    expect(screen.getByTestId('site-origins-failed').textContent).toBe(SITE_ORIGINS_COPY.failed);
    answer = (values) => ({ state: 'ok', detail: null, origins: values.slice(1).map((origin) => ({ origin, allowed: true, reason: null, detail: null })) });
    fireEvent.click(screen.getByRole('button', { name: 'Check again' }));
    await settle();
    expect(screen.getByTestId('site-origins-failed').textContent).toBe(SITE_ORIGINS_COPY.failed);
    count('rows', rows().length, 0);
  });
});

describe('status and focus', () => {
  it('the answer is a status; focus stays where it was on load and moves to the answer after [Check again]', async () => {
    render(<VisualPagesSection experiment={SHOP_AND_STAGING} mayChange />);
    await settle();
    const status = screen.getByRole('status');
    expect(within(status).getAllByTestId('site-origin')).toHaveLength(2);
    if (document.activeElement !== document.body) throw new Error('focus moved when the page loaded');
    const button = screen.getByRole('button', { name: 'Check again' });
    button.focus();
    fireEvent.click(button);
    await settle();
    if (document.activeElement !== status) throw new Error('focus not on the answer after [Check again]');
  });

  it("keeps the answer out of the browser's storage", async () => {
    const proto = Object.getPrototypeOf(window.localStorage) as Storage;
    const used: string[] = [];
    const spies = (['getItem', 'setItem', 'removeItem', 'key', 'clear'] as const).map((name) =>
      jest.spyOn(proto, name).mockImplementation(function (this: Storage) {
        used.push(`${this === window.localStorage ? 'localStorage' : 'sessionStorage'}.${name}`);
        return null as never;
      }),
    );
    try {
      render(<VisualPagesSection experiment={SHOP_AND_STAGING} mayChange />);
      await settle();
      fireEvent.click(screen.getByRole('button', { name: 'Check again' }));
      await settle();
      expect(rows()).toHaveLength(2);
      expect(used).toEqual([]);
    } finally {
      for (const spy of spies) spy.mockRestore();
    }
  });

  it('has no axe issues, answered and refused', async () => {
    refused = ['https://staging.example.com'];
    render(
      <main>
        <VisualPagesSection experiment={SHOP_AND_STAGING} mayChange />
      </main>,
    );
    await settle();
    const results = await axe.run(document.body);
    expect(results.violations.map((v) => v.id)).toEqual([]);
  });
});
