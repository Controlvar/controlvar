/**
 * The visual editor's live preview on the page (#1545), in jsdom: the
 * picker's `preview {changes}` undoes the last preview, applies one variant's
 * page changes with the script's own validator and applier, and answers
 * `applied {report: {path, results}}` once, with each change's final outcome.
 * A list the validator refuses applies nothing. Nothing is recorded or sent:
 * no request, no timer.
 */
import { readFileSync } from 'fs';
import { join } from 'path';
import { JSDOM } from 'jsdom';
import type { Captures } from '../src/captures';
import { createPicker, type Picker } from '../src/picker';

const CONTRACT = JSON.parse(
  readFileSync(join(__dirname, '..', '..', '..', 'tests', 'sdk-contract', 'visual-messages.json'), 'utf8'),
) as { page_to_panel: { type: string; keys: string[]; sent: boolean }[] };

const BODY = `<h1 id="hero">Original</h1>
<p class="lead">Two offers</p>
<p class="item">One</p><p class="item">Two</p>
<a id="help" href="/help">Help</a>
<img id="bag" src="/bag.jpg" alt="Bag">
<iframe title="Controlvar visual editor"></iframe>`;

interface Page {
  win: Window & typeof globalThis;
  doc: Document;
  posted: Record<string, unknown>[];
  picker: Picker;
  calls: { fetch: number; setTimeout: number; windowFetch: number; xhr: number };
}

function fakeCaptures(win: Window & typeof globalThis, calls: Page['calls']): Captures {
  const style = win.CSSStyleDeclaration.prototype;
  return {
    setProperty: (s: CSSStyleDeclaration, n: string, v: string, p: string) => style.setProperty.call(s, n, v, p),
    removeProperty: (s: CSSStyleDeclaration, n: string) => style.removeProperty.call(s, n),
    getPropertyValue: (s: CSSStyleDeclaration, n: string) => style.getPropertyValue.call(s, n),
    getPropertyPriority: (s: CSSStyleDeclaration, n: string) => style.getPropertyPriority.call(s, n),
    now: () => 0,
    setTimeout: () => {
      calls.setTimeout += 1;
      return 0;
    },
    fetch: () => {
      calls.fetch += 1;
      return new Promise<Response>(() => undefined);
    },
  } as unknown as Captures;
}

function open(url = 'https://shop.example/a/b?q=secret#frag', withCaptures = true): Page {
  const dom = new JSDOM(`<!doctype html><html><head></head><body>${BODY}</body></html>`, { url, pretendToBeVisual: true });
  const win = dom.window as unknown as Window & typeof globalThis;
  const calls = { fetch: 0, setTimeout: 0, windowFetch: 0, xhr: 0 };
  (win as unknown as { fetch: unknown }).fetch = () => {
    calls.windowFetch += 1;
    return new Promise<Response>(() => undefined);
  };
  const open = win.XMLHttpRequest.prototype.open;
  win.XMLHttpRequest.prototype.open = function (this: XMLHttpRequest, ...args: unknown[]) {
    calls.xhr += 1;
    return (open as (...a: unknown[]) => void).apply(this, args);
  };
  const posted: Record<string, unknown>[] = [];
  const frame = win.document.querySelector('iframe') as HTMLIFrameElement;
  const picker = createPicker(
    win,
    (message) => posted.push(message as Record<string, unknown>),
    (element) => element === frame,
    withCaptures ? fakeCaptures(win, calls) : undefined,
  );
  return { win, doc: win.document, posted, picker, calls };
}

const preview = (p: Page, changes: unknown) => p.picker.receive({ cv: 1, type: 'preview', changes });
const applied = (p: Page) => p.posted.filter((message) => message.type === 'applied');
const lastReport = (p: Page) => {
  const all = applied(p);
  return all[all.length - 1].report as { path: string; results: { index: number | null; outcome: string }[] };
};
const text = (p: Page, selector: string) => (p.doc.querySelector(selector) as Element).textContent;

/** Fails naming the count, as `<name> <actual> != <expected>`. */
function count(name: string, actual: number, expected: number): void {
  if (actual !== expected) throw new Error(`${name} ${actual} != ${expected}`);
}

const TEXT = { op: 'set_text', selector: '#hero', text: 'CHANGED' };
const HIDE = { op: 'hide', selector: '.lead' };
const LINK = { op: 'set_attribute', selector: '#help', name: 'href', value: 'https://shop.example/sale' };

describe('a preview', () => {
  test('applies each change as the script does and answers once, with the path and each outcome', () => {
    const p = open();
    preview(p, [TEXT, HIDE, LINK]);
    expect(text(p, '#hero')).toBe('CHANGED');
    expect((p.doc.querySelector('.lead') as HTMLElement).style.getPropertyValue('display')).toBe('none');
    expect(p.doc.querySelector('#help')?.getAttribute('href')).toBe('https://shop.example/sale');
    count('applied messages', applied(p).length, 1);
    expect(applied(p)[0]).toEqual({
      cv: 1,
      type: 'applied',
      report: {
        path: '/a/b',
        results: [
          { index: 0, outcome: 'applied' },
          { index: 1, outcome: 'applied' },
          { index: 2, outcome: 'applied' },
        ],
      },
    });
  });

  test("the report is exactly {path, results}: the page's path, never its query or fragment, and no change's values", () => {
    const p = open();
    preview(p, [TEXT, { op: 'set_text', selector: '#missing', text: 'Elsewhere' }]);
    const report = lastReport(p) as unknown as Record<string, unknown>;
    const keys = Object.keys(report).sort();
    if (keys.join(',') !== 'path,results') throw new Error(`report keys {${keys.join(', ')}} != {path, results}`);
    for (const result of report.results as Record<string, unknown>[]) expect(Object.keys(result).sort()).toEqual(['index', 'outcome']);
    const sent = JSON.stringify(applied(p));
    for (const kept of ['secret', 'frag', '#hero', '#missing', 'CHANGED', 'Elsewhere']) {
      expect(sent.includes(kept)).toBe(false);
    }
    expect(report.path).toBe('/a/b');
  });

  test("each outcome is the script's own: not found, several matches, not allowed, the editor's own frame", () => {
    const p = open();
    preview(p, [
      { op: 'set_text', selector: '#nowhere', text: 'x' },
      { op: 'set_text', selector: '.item', text: 'x' },
      { op: 'set_image', selector: '.lead', src: '/x.jpg', alt: 'x' },
      { op: 'hide', selector: 'iframe' },
      { op: 'set_image', selector: '#bag', src: '/sale.jpg', alt: 'Sale bag' },
    ]);
    expect(lastReport(p).results).toEqual([
      { index: 0, outcome: 'not_found' },
      { index: 1, outcome: 'ambiguous' },
      { index: 2, outcome: 'not_allowed' },
      { index: 3, outcome: 'own_ui' },
      { index: 4, outcome: 'applied' },
    ]);
    expect(Array.from(p.doc.querySelectorAll('.item')).map((el) => el.textContent)).toEqual(['One', 'Two']);
    expect(p.doc.querySelector('#bag')?.getAttribute('src')).toBe('/sale.jpg');
  });

  test('one change the validator refuses: nothing is applied, and the reason has index null', () => {
    const p = open();
    preview(p, [TEXT, { op: 'set_text', selector: '#hero', text: 'x', label: 'Hero' }, HIDE]);
    const appliedCount = [text(p, '#hero') === 'CHANGED', (p.doc.querySelector('.lead') as HTMLElement).style.display === 'none'].filter(Boolean).length;
    count('applied', appliedCount, 0);
    expect(lastReport(p).results).toEqual([{ index: null, outcome: 'invalid' }]);
  });

  test('a list that is not a list is refused the same way', () => {
    const p = open();
    preview(p, { changes: [TEXT] });
    expect(lastReport(p).results).toEqual([{ index: null, outcome: 'invalid' }]);
    expect(text(p, '#hero')).toBe('Original');
  });

  test('a later preview first undoes the one before, and an empty one gives back the page as it was', () => {
    const p = open();
    const before = p.doc.documentElement.outerHTML;
    preview(p, [TEXT, HIDE, LINK]);
    preview(p, []);
    const after = text(p, '#hero');
    if (after !== 'Original') throw new Error(`after empty preview: '${after}' != 'Original'`);
    expect(p.doc.documentElement.outerHTML).toBe(before);
    expect(lastReport(p).results).toEqual([]);
    preview(p, [TEXT, HIDE, LINK]);
    preview(p, [HIDE]);
    expect(text(p, '#hero')).toBe('Original');
    expect((p.doc.querySelector('.lead') as HTMLElement).style.getPropertyValue('display')).toBe('none');
  });

  test('records nothing and sends nothing: no request of any kind, and no timer', () => {
    const p = open();
    preview(p, [TEXT, { op: 'set_text', selector: '#nowhere', text: 'x' }, { op: 'set_text', selector: '.item', text: 'x' }]);
    preview(p, [{ op: 'set_text', selector: '#hero', text: 'x', extra: 1 }]);
    const requests = p.calls.fetch + p.calls.windowFetch + p.calls.xhr;
    count('requests', requests, 0);
    count('timers', p.calls.setTimeout, 0);
  });

  test("the picker's close undoes the preview", () => {
    const p = open();
    preview(p, [TEXT]);
    p.picker.destroy();
    expect(text(p, '#hero')).toBe('Original');
  });

  test('without the visual script it shows nothing and answers nothing', () => {
    const p = open(undefined, false);
    preview(p, [TEXT]);
    expect(text(p, '#hero')).toBe('Original');
    expect(applied(p)).toEqual([]);
  });

  test("applied carries only the contract's keys", () => {
    const p = open();
    preview(p, [TEXT]);
    const entry = CONTRACT.page_to_panel.find((item) => item.type === 'applied');
    expect(entry?.sent).toBe(true);
    for (const message of applied(p)) {
      expect(Object.keys(message).filter((key) => key !== 'cv' && key !== 'type')).toEqual(entry?.keys);
    }
  });
});
