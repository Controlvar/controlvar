/**
 * The page's side of the visual editor once its panel has opened (#1545),
 * in jsdom: the panel's `ready` loads the picker from beside the script and
 * nowhere else, its picking messages reach the picker, and `close` takes the
 * frame and the picker off the page. The browser specs
 * (frontend/tests/e2e/runtime/editor) run it in the built script, behind the
 * check that each message comes from the panel.
 */
import { JSDOM } from 'jsdom';
import { EDITOR_SCRIPT_NAME, readConfig } from '../src/config';
import { EDITOR_GLOBAL } from '../src/editor-global';
import { editorPage, EDITOR_WAITING } from '../src/editor-link';
import type { Picker } from '../src/picker';
import type { Captures } from '../src/captures';

/** The visual script's captures, as the page side hands them to the picker; only passed on here. */
const CAPTURES = { now: () => 0 } as unknown as Captures;

const SCRIPT = 'https://cdn.shop.example/v1/controlvar-visual-editor.js';
const EDITOR_KEY = 'controlvar_editor_open';

interface Setup {
  win: Window & typeof globalThis;
  frame: HTMLIFrameElement;
  posted: unknown[];
  page: ReturnType<typeof editorPage>;
  /** What the fake picker was given and got. */
  made: { args: unknown[]; received: unknown[]; destroyed: number }[];
  /** Loads the picker's file: leaves the fake factory, then fires the script's load. */
  load(): void;
  scripts(): HTMLScriptElement[];
}

function setup(scriptUrl: string | null = SCRIPT, url = 'https://shop.example/a'): Setup {
  const dom = new JSDOM('<!doctype html><html><head></head><body><p>page</p></body></html>', { url });
  const win = dom.window as unknown as Window & typeof globalThis;
  win.sessionStorage.setItem(EDITOR_KEY, '1');
  const frame = win.document.createElement('iframe');
  win.document.documentElement.appendChild(frame);
  const posted: unknown[] = [];
  const made: Setup['made'] = [];
  const page = editorPage(win, scriptUrl, frame, CAPTURES, (message) => {
    posted.push(message);
    return undefined;
  });
  const scripts = () => Array.from(win.document.querySelectorAll('script'));
  return {
    win,
    frame,
    posted,
    page,
    made,
    scripts,
    load() {
      (win as unknown as Record<string, unknown>)[EDITOR_GLOBAL] = (...args: unknown[]): Picker => {
        const record = { args, received: [] as unknown[], destroyed: 0 };
        made.push(record);
        return {
          receive: (data) => {
            record.received.push(data);
          },
          destroy: () => {
            record.destroyed += 1;
          },
        };
      };
      const [script] = scripts();
      script.dispatchEvent(new win.Event('load'));
    },
  };
}

describe("the panel's ready", () => {
  test('loads the picker once, from the address beside the script', () => {
    const s = setup();
    s.page.receive({ cv: 1, type: 'ready' });
    s.page.receive({ cv: 1, type: 'ready' });
    expect(s.scripts().map((script) => script.getAttribute('src'))).toEqual([SCRIPT]);
    s.load();
    expect(s.made).toHaveLength(1);
    const [win, post, owns, captures] = s.made[0].args as [unknown, (message: unknown) => undefined, (element: Element) => boolean, unknown];
    expect(win).toBe(s.win);
    expect(captures).toBe(CAPTURES);
    expect(owns(s.frame)).toBe(true);
    expect(owns(s.win.document.body)).toBe(false);
    post({ cv: 1, type: 'navigated' });
    expect(s.posted).toEqual([{ cv: 1, type: 'navigated' }]);
    expect(EDITOR_GLOBAL in s.win).toBe(false);
  });

  test('loads nothing for a script with no address of its own', () => {
    const s = setup(null);
    s.page.receive({ cv: 1, type: 'ready' });
    expect(s.scripts()).toEqual([]);
  });

  test('is the only thing that loads the picker', () => {
    const s = setup();
    for (const data of [{ cv: 1, type: 'hello' }, { cv: 1, type: 'mode', mode: 'pick' }, { cv: 1, type: 'outline' }, { cv: 2, type: 'ready' }, { type: 'ready' }, 'ready', null]) {
      s.page.receive(data);
    }
    expect(s.scripts()).toEqual([]);
  });
});

describe('picking messages', () => {
  test('wait for the picker while its file loads, then reach it in order; others are ignored', () => {
    const s = setup();
    s.page.receive({ cv: 1, type: 'ready' });
    const early = [
      { cv: 1, type: 'mode', mode: 'pick' },
      { cv: 1, type: 'highlight', selector: 'h1' },
      { cv: 1, type: 'outline' },
      { cv: 1, type: 'preview', changes: [] },
    ];
    for (const data of early) s.page.receive(data);
    s.page.receive({ cv: 1, type: 'save' });
    s.load();
    expect(s.made[0].received).toEqual(early);
    s.page.receive({ cv: 1, type: 'mode', mode: 'interact' });
    expect(s.made[0].received).toHaveLength(5);
  });

  test(`at most ${EDITOR_WAITING} wait`, () => {
    const s = setup();
    s.page.receive({ cv: 1, type: 'ready' });
    for (let i = 0; i < EDITOR_WAITING + 5; i += 1) s.page.receive({ cv: 1, type: 'outline' });
    s.load();
    expect(s.made[0].received).toHaveLength(EDITOR_WAITING);
  });
});

describe("the panel's close", () => {
  test("removes the frame, the picker and the tab's editor key, and ends the messages", () => {
    const s = setup();
    s.page.receive({ cv: 1, type: 'ready' });
    s.load();
    s.page.receive({ cv: 1, type: 'close' });
    expect(s.frame.isConnected).toBe(false);
    expect(s.made[0].destroyed).toBe(1);
    expect(s.win.sessionStorage.getItem(EDITOR_KEY)).toBeNull();
    s.page.receive({ cv: 1, type: 'outline' });
    s.page.receive({ cv: 1, type: 'ready' });
    expect(s.made[0].received).toEqual([]);
    expect(s.scripts()).toHaveLength(1);
  });

  test('before the picker loads, keeps it from starting', () => {
    const s = setup();
    s.page.receive({ cv: 1, type: 'ready' });
    s.page.receive({ cv: 1, type: 'close' });
    s.load();
    expect(s.made).toEqual([]);
  });
});

describe("the picker's address", () => {
  const script = (src: string | null, page = 'https://shop.example/a') => {
    const doc = new JSDOM('<!doctype html><html><head></head><body></body></html>', { url: page }).window.document;
    const element = doc.createElement('script');
    if (src !== null) element.setAttribute('src', src);
    return element;
  };

  test("is the fixed name beside the script's own address", () => {
    expect(readConfig(script('https://cdn.shop.example/v1/controlvar-visual.js?x=1#y')).editorScript).toBe(SCRIPT);
    expect(readConfig(script('/js/controlvar-visual.js')).editorScript).toBe(`https://shop.example/js/${EDITOR_SCRIPT_NAME}`);
  });

  test("never comes from the page's address", () => {
    const evil = 'https://evil.test/controlvar-visual-editor.js';
    const page = `https://shop.example/a?cv_editor_src=${encodeURIComponent(evil)}&api=https://evil.test#controlvar-editor=x&api=https://evil.test`;
    expect(readConfig(script('/controlvar-visual.js', page)).editorScript).toBe(`https://shop.example/${EDITOR_SCRIPT_NAME}`);
  });

  test('is null for an inline script, a script that is not http(s), or no script', () => {
    expect(readConfig(script(null)).editorScript).toBeNull();
    expect(readConfig(script('data:text/javascript,1')).editorScript).toBeNull();
    expect(readConfig(null).editorScript).toBeNull();
  });
});
