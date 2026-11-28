/**
 * The visual editor's picker (#1545), in jsdom: what a pick reports and
 * what the page sees of it, the page outline, the outlines' host, and the
 * messages it sends, against tests/sdk-contract/visual-messages.json.
 */
import { readFileSync } from 'fs';
import { join } from 'path';
import { JSDOM } from 'jsdom';
import { HOST_TAG } from '../src/own-ui';
import {
  createPicker,
  MAX_MESSAGE_BYTES,
  MAX_OUTLINE_ITEMS,
  PICKED_STYLES,
  PICKER_SENDS,
  type Picker,
} from '../src/picker';

const CONTRACT = JSON.parse(
  readFileSync(join(__dirname, '..', '..', '..', 'tests', 'sdk-contract', 'visual-messages.json'), 'utf8'),
) as { page_to_panel: { type: string; keys: string[]; sent: boolean }[] };

const PICKED_KEYS = ['attributes', 'cv', 'in_picture', 'matches', 'selector', 'styles', 'tag', 'text', 'text_only', 'type'];

const BODY = `<h1>Spring sale</h1>
<p id="intro">Two <b>offers</b> today</p>
<a href="/help">Help</a>
<button type="button" class="Button_primary__a1b2" aria-label="Add socks to cart">Add to cart</button>
<picture><source srcset="socks.webp"><img alt="Socks" src="socks.jpg"></picture>
<div hidden><button>Hidden</button></div>
<iframe title="Controlvar visual editor"></iframe>`;

interface Page {
  win: Window & typeof globalThis;
  doc: Document;
  posted: Record<string, unknown>[];
  picker: Picker;
  frame: HTMLIFrameElement;
  /** Every shadow root attached in the page, in order. */
  roots: ShadowRoot[];
  close(): void;
}

function open(body = BODY): Page {
  const dom = new JSDOM(`<!doctype html><html><head></head><body>${body}</body></html>`, {
    url: 'https://shop.example/a',
    pretendToBeVisual: true,
  });
  const win = dom.window as unknown as Window & typeof globalThis;
  const roots: ShadowRoot[] = [];
  const attach = win.Element.prototype.attachShadow;
  win.Element.prototype.attachShadow = function (this: Element, init: ShadowRootInit): ShadowRoot {
    const root = attach.call(this, init);
    roots.push(root);
    return root;
  };
  const posted: Record<string, unknown>[] = [];
  const frame = win.document.querySelector('iframe') as HTMLIFrameElement;
  const picker = createPicker(win, (message) => posted.push(message as Record<string, unknown>), (element) => element === frame);
  return { win, doc: win.document, posted, picker, frame, roots, close: () => dom.window.close() };
}

function click(page: Page, element: Element): boolean {
  return element.dispatchEvent(new page.win.MouseEvent('click', { bubbles: true, cancelable: true }));
}

/** Clicks that reached the page's own listener on `element`. */
function pageClicks(page: Page, element: Element): () => number {
  let count = 0;
  element.addEventListener('click', () => {
    count += 1;
  });
  return () => count;
}

describe('picking', () => {
  test('in pick mode one click reports the element, does nothing else on the page, and ends picking', () => {
    const page = open();
    const button = page.doc.querySelector('button') as HTMLButtonElement;
    const reached = pageClicks(page, button);
    page.picker.receive({ cv: 1, type: 'mode', mode: 'pick' });

    expect(click(page, button)).toBe(false);
    expect(reached()).toBe(0);
    expect(page.posted).toHaveLength(1);
    const picked = page.posted[0];
    expect(Object.keys(picked).sort()).toEqual(PICKED_KEYS);
    expect(picked).toMatchObject({
      cv: 1,
      type: 'picked',
      matches: 1,
      tag: 'button',
      text: 'Add to cart',
      text_only: true,
      attributes: { type: 'button', 'aria-label': 'Add socks to cart' },
      in_picture: false,
    });
    expect(page.doc.querySelectorAll(picked.selector as string)).toHaveLength(1);
    expect(page.doc.querySelector(picked.selector as string)).toBe(button);
    expect(Object.keys(picked.styles as object).sort()).toEqual([...PICKED_STYLES].sort());

    expect(click(page, button)).toBe(true);
    expect(reached()).toBe(1);
    expect(page.posted).toHaveLength(1);
    page.close();
  });

  test('outside pick mode, or after interact, a click reaches the page and reports nothing', () => {
    const page = open();
    const button = page.doc.querySelector('button') as HTMLButtonElement;
    const reached = pageClicks(page, button);
    click(page, button);
    page.picker.receive({ cv: 1, type: 'mode', mode: 'pick' });
    page.picker.receive({ cv: 1, type: 'mode', mode: 'interact' });
    click(page, button);
    expect(reached()).toBe(2);
    expect(page.posted).toEqual([]);
    page.close();
  });

  test('reports text with its markup, and an image inside a picture', () => {
    const page = open();
    page.picker.receive({ cv: 1, type: 'mode', mode: 'pick' });
    click(page, page.doc.getElementById('intro') as Element);
    page.picker.receive({ cv: 1, type: 'mode', mode: 'pick' });
    click(page, page.doc.querySelector('img') as Element);
    expect(page.posted.map((message) => [message.tag, message.text, message.text_only, message.in_picture])).toEqual([
      ['p', 'Two offers today', false, false],
      ['img', '', false, true],
    ]);
    expect((page.posted[0].attributes as Record<string, string>).id).toBe('intro');
    page.close();
  });

  test("never picks <html>, <body> or the editor's frame, and leaves those clicks alone", () => {
    const page = open();
    page.picker.receive({ cv: 1, type: 'mode', mode: 'pick' });
    for (const element of [page.doc.documentElement, page.doc.body, page.frame]) {
      expect(click(page, element)).toBe(true);
    }
    expect(page.posted).toEqual([]);
    page.close();
  });
});

describe('the outlines', () => {
  /** The picker's boxes: the hover outline, then the highlight. */
  function boxes(page: Page): HTMLElement[] {
    const host = page.doc.documentElement.querySelector(HOST_TAG);
    expect(host).not.toBeNull();
    expect((host as HTMLElement).shadowRoot).toBeNull();
    expect(page.roots).toHaveLength(1);
    expect(page.roots[0].mode).toBe('closed');
    expect(page.roots[0].host).toBe(host);
    return Array.from(page.roots[0].children) as HTMLElement[];
  }

  const shown = (box: HTMLElement) => box.style.getPropertyValue('display') === 'block';

  test('live in a closed shadow root of a host on <html>, beside <body>', () => {
    const page = open();
    page.picker.receive({ cv: 1, type: 'highlight', selector: 'h1' });
    const host = page.doc.documentElement.lastElementChild as Element;
    expect(host.localName).toBe(HOST_TAG);
    expect(host.parentElement).toBe(page.doc.documentElement);
    expect(boxes(page).map(shown)).toEqual([false, true]);
    page.picker.receive({ cv: 1, type: 'highlight', selector: null });
    expect(boxes(page).map(shown)).toEqual([false, false]);
    page.close();
  });

  test("never outline the editor's frame, the host, or what no selector matches", () => {
    const page = open();
    page.picker.receive({ cv: 1, type: 'highlight', selector: 'h1' });
    for (const selector of ['iframe', HOST_TAG, 'html', 'body', '#nothing', '>>>']) {
      page.picker.receive({ cv: 1, type: 'highlight', selector });
      expect(boxes(page).map(shown)).toEqual([false, false]);
    }
    page.picker.receive({ cv: 1, type: 'mode', mode: 'pick' });
    page.frame.dispatchEvent(new page.win.MouseEvent('mousemove', { bubbles: true }));
    expect(boxes(page).map(shown)).toEqual([false, false]);
    page.doc.querySelector('a')?.dispatchEvent(new page.win.MouseEvent('mousemove', { bubbles: true }));
    expect(boxes(page).map(shown)).toEqual([true, false]);
    page.close();
  });
});

describe('the page outline', () => {
  test("lists the page's headings, links, buttons and images that show, in order, each as a pick", () => {
    const page = open();
    page.picker.receive({ cv: 1, type: 'outline' });
    expect(page.posted).toHaveLength(1);
    const [message] = page.posted;
    expect(Object.keys(message).sort()).toEqual(['cv', 'items', 'type']);
    const items = message.items as Record<string, unknown>[];
    expect(items.map((item) => [item.tag, item.text])).toEqual([
      ['h1', 'Spring sale'],
      ['a', 'Help'],
      ['button', 'Add to cart'],
      ['img', ''],
    ]);
    for (const item of items) {
      expect(Object.keys(item).sort()).toEqual(PICKED_KEYS.filter((key) => key !== 'cv' && key !== 'type'));
      expect(page.doc.querySelectorAll(item.selector as string)).toHaveLength(1);
    }
    page.close();
  });

  test(`keeps at most ${MAX_OUTLINE_ITEMS} items, within ${MAX_MESSAGE_BYTES} bytes`, () => {
    const long = 'é'.repeat(400);
    const page = open(Array.from({ length: 600 }, (_, i) => `<button aria-label="${long}">${long} ${i}</button>`).join(''));
    page.picker.receive({ cv: 1, type: 'outline' });
    const items = page.posted[0].items as unknown[];
    expect(items.length).toBeLessThanOrEqual(MAX_OUTLINE_ITEMS);
    expect(items.length).toBeGreaterThan(0);
    expect(Buffer.byteLength(JSON.stringify(page.posted[0]), 'utf8')).toBeLessThanOrEqual(MAX_MESSAGE_BYTES);
    page.close();
  });
});

describe('navigation', () => {
  test('a new address reports navigated once; the same address reports nothing', async () => {
    const page = open();
    page.win.history.pushState(null, '', '/b');
    page.win.history.replaceState(null, '', '/b');
    expect(page.posted).toEqual([{ cv: 1, type: 'navigated' }]);
    page.win.location.hash = 'reviews';
    await new Promise((resolve) => page.win.setTimeout(resolve, 20));
    expect(page.posted).toEqual([
      { cv: 1, type: 'navigated' },
      { cv: 1, type: 'navigated' },
    ]);
    page.close();
  });
});

describe('destroy', () => {
  test('removes the host and stops picking and reporting', () => {
    const page = open();
    const button = page.doc.querySelector('button') as HTMLButtonElement;
    page.picker.receive({ cv: 1, type: 'highlight', selector: 'h1' });
    page.picker.receive({ cv: 1, type: 'mode', mode: 'pick' });
    page.picker.destroy();
    expect(page.doc.querySelector(HOST_TAG)).toBeNull();
    expect(click(page, button)).toBe(true);
    page.picker.receive({ cv: 1, type: 'outline' });
    page.win.history.pushState(null, '', '/c');
    expect(page.posted).toEqual([]);
    page.close();
  });

  test("puts back the page's history methods, and keeps one the page replaced after the picker loaded", () => {
    const page = open();
    const { pushState, replaceState } = page.win.History.prototype;
    expect(page.win.history.pushState).not.toBe(pushState);
    const pages = function (this: History): void {};
    page.win.history.replaceState = pages;
    page.picker.destroy();
    expect(page.win.history.pushState).toBe(pushState);
    expect(page.win.history.replaceState).toBe(pages);
    expect(page.win.history.replaceState).not.toBe(replaceState);
    page.close();
  });
});

describe('the messages', () => {
  test('are only the types the contract file marks sent by the script, with their keys', () => {
    const page = open();
    page.picker.receive({ cv: 1, type: 'mode', mode: 'pick' });
    click(page, page.doc.querySelector('button') as Element);
    page.picker.receive({ cv: 1, type: 'outline' });
    page.win.history.pushState(null, '', '/b');
    const sent = CONTRACT.page_to_panel.filter((entry) => entry.sent).map((entry) => entry.type);
    expect(sent.sort()).toEqual(['claim', ...PICKER_SENDS].sort());
    const keys = Object.fromEntries(CONTRACT.page_to_panel.map((entry) => [entry.type, entry.keys]));
    expect(page.posted.map((message) => message.type)).toEqual(['picked', 'outline_result', 'navigated']);
    for (const message of page.posted) {
      expect(Object.keys(message).filter((key) => key !== 'cv' && key !== 'type').sort()).toEqual(
        [...keys[message.type as string]].sort(),
      );
    }
    page.close();
  });

  test('ignore anything that is not a known message', () => {
    const page = open();
    for (const data of [null, 'mode', { type: 'outline' }, { cv: 2, type: 'outline' }, { cv: 1, type: 'save' }, { cv: 1, type: 'mode', mode: 'drag' }]) {
      page.picker.receive(data);
    }
    click(page, page.doc.querySelector('button') as Element);
    expect(page.posted).toEqual([]);
    page.close();
  });
});
