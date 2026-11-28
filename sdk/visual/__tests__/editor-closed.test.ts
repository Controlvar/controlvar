/**
 * A tab that had the visual editor open loads a page without the editor's
 * link (a reload, or a link followed in the same tab): the built classic
 * script removes the tab's editor key, says once on the page that the editor
 * closed, and frames nothing; the page then runs as an ordinary page view.
 */
import { runClassic, type ClassicPage, type FetchCall } from './classic';

const TAG = {
  'data-api-url': 'https://cv.example/',
  'data-api-key': 'test-website-key',
  'data-editor-origin': 'https://dash.example',
};
const PAGE = 'https://shop.example/a/b?x=1';
const EDITOR_KEY = 'controlvar_editor_open';
const CLOSED =
  "Reloading or leaving the page closed the visual editor. Your saved changes are kept. Open the editor again from the experiment's page in Controlvar.";

const answer = () => ({ status: 200, body: { experiments: [], pages: null } });

/** Fails naming the count, as `<name> <actual> != <expected>`. */
function count(name: string, actual: number, expected: number): void {
  if (actual !== expected) throw new Error(`${name} ${actual} != ${expected}`);
}

/** The page's message boxes that say the editor closed. */
function closedMessages(page: ClassicPage): string[] {
  return Array.from(page.window.document.querySelectorAll('[role="alert"]'))
    .map((element) => element.textContent ?? '')
    .filter((text) => text.includes('closed the visual editor'));
}

function claims(fetches: FetchCall[]): FetchCall[] {
  return fetches.filter((call) => new URL(call.url).pathname === '/api/v1/visual-editor/tickets/claim');
}

/** The tab's sessionStorage entries, to start the next page view with. */
function sessionEntries(page: ClassicPage): [string, string][] {
  const storage = page.window.sessionStorage;
  const entries: [string, string][] = [];
  for (let i = 0; i < storage.length; i += 1) {
    const key = storage.key(i) as string;
    entries.push([key, storage.getItem(key) as string]);
  }
  return entries;
}

function load(entries: [string, string][], attributes: Record<string, string> = TAG): ClassicPage {
  return runClassic(
    PAGE,
    attributes,
    (window) => {
      for (const [key, value] of entries) window.sessionStorage.setItem(key, value);
    },
    answer,
  );
}

describe('a page view without the link, in a tab that had the editor open', () => {
  test('removes the key, says once that the editor closed, and frames nothing', () => {
    const first = load([[EDITOR_KEY, '1']]);
    const next = load(sessionEntries(first));

    const shown = closedMessages(first).length + closedMessages(next).length;
    count('closed text shown', shown, 1);
    expect(closedMessages(first)).toEqual([CLOSED]);
    expect(first.window.sessionStorage.getItem(EDITOR_KEY)).toBeNull();
    const frames =
      first.window.document.querySelectorAll('iframe').length + next.window.document.querySelectorAll('iframe').length;
    count('frames', frames, 0);
    count('claim requests', claims(first.fetches).length + claims(next.fetches).length, 0);
    first.close();
    next.close();
  });

  test('then runs as an ordinary page view', () => {
    const page = load([[EDITOR_KEY, '1']]);
    expect(page.fetches.map((call) => new URL(call.url).pathname)).toEqual(['/api/v1/tracking/visual']);
    page.close();
  });

  test('with data-require-consent, before consent: the message and nothing sent', () => {
    const page = load([[EDITOR_KEY, '1']], { ...TAG, 'data-require-consent': '' });
    expect(closedMessages(page)).toEqual([CLOSED]);
    expect(page.fetches).toEqual([]);
    expect(page.window.sessionStorage.length).toBe(0);
    page.close();
  });

  test("keeps the site's own keys", () => {
    const page = load([
      [EDITOR_KEY, '1'],
      ['site_tab', 'kept'],
    ]);
    expect(sessionEntries(page)).toEqual([['site_tab', 'kept']]);
    page.close();
  });
});

test('a tab that never had the editor open shows no message', () => {
  const page = load([]);
  expect(closedMessages(page)).toEqual([]);
  page.close();
});

test('the editor link itself shows no message, and keeps the key for the tab', () => {
  const page = runClassic(`${PAGE}#controlvar-editor=${'A'.repeat(43)}`, TAG, (window) => {
    window.sessionStorage.setItem(EDITOR_KEY, '1');
  });
  expect(closedMessages(page)).toEqual([]);
  expect(page.window.sessionStorage.getItem(EDITOR_KEY)).toBe('1');
  expect(page.window.document.querySelectorAll('iframe').length).toBe(1);
  page.close();
});
