/**
 * The visual editor's selectors survive a rebuild that renames every class
 * (CSS modules): a selector recorded on one build matches the same element,
 * alone, on the next. The fixture marks each element with a data-testid,
 * which the generator never reads.
 */
import { JSDOM } from 'jsdom';
import { cssIdent, selectorFor } from '../src/selector';

/** The same page, with every class name carrying the build's hash. */
function build(hash: string): Document {
  const c = (name: string) => `${name}__${hash}`;
  return new JSDOM(`<!doctype html><html><body>
<header class="${c('Header_root')}">
  <nav class="${c('Nav_list')}">
    <a class="${c('Nav_link')}" href="/a" data-testid="nav-a">Shop</a>
    <a class="${c('Nav_link')}" href="/b" data-testid="nav-b">Help</a>
  </nav>
</header>
<main class="${c('Main_root')}">
  <h1 class="${c('Title_main')}" data-testid="title">Spring sale</h1>
  <section class="${c('Card_root')}"><p class="${c('Card_text')}" data-testid="text-1">Socks</p><button class="${c('Button_primary')}" data-testid="buy-1">Add to cart</button></section>
  <section class="${c('Card_root')}"><p class="${c('Card_text')}" data-testid="text-2">Hats</p><button class="${c('Button_primary')}" data-testid="buy-2">Add to cart</button></section>
  <section class="${c('Card_root')}"><p class="${c('Card_text')}" data-testid="text-3">Shoes</p><button class="${c('Button_primary')}" data-testid="buy-3">Add to cart</button></section>
  <div id="footer-links"><a href="/c" class="${c('Footer_link')}" data-testid="footer-c">Contact</a></div>
</main>
</body></html>`).window.document;
}

const TEST_IDS = ['nav-a', 'nav-b', 'title', 'text-1', 'buy-1', 'buy-2', 'buy-3', 'footer-c'];

function byTestId(doc: Document, id: string): Element {
  const found = doc.querySelector(`[data-testid="${id}"]`);
  if (found === null) throw new Error(`no ${id}`);
  return found;
}

/** Fails naming the count, as `<where>: expected 1, received <n>`. */
function one(where: string, found: NodeListOf<Element>, context: string): void {
  if (found.length !== 1) throw new Error(`${where}: expected 1, received ${found.length} (${context})`);
}

describe('a selector recorded on one build', () => {
  test('matches the same element alone on a build whose classes all changed', () => {
    const first = build('a1b2c');
    const second = build('x9y8z');
    for (const id of TEST_IDS) {
      const selector = selectorFor(byTestId(first, id));
      expect(selector).not.toBeNull();
      const recorded = first.querySelectorAll(selector as string);
      one('build 1', recorded, `${id}: ${selector}`);
      expect(recorded[0].getAttribute('data-testid')).toBe(id);
      const later = second.querySelectorAll(selector as string);
      one('build 2', later, `${id}: ${selector}`);
      expect(later[0].getAttribute('data-testid')).toBe(id);
    }
  });

  test('never names a class or the data-testid', () => {
    const doc = build('a1b2c');
    for (const id of TEST_IDS) {
      const selector = selectorFor(byTestId(doc, id)) as string;
      expect(selector).not.toMatch(/\.|__|testid/);
    }
  });

  test('uses an id written by hand, and not one that looks generated', () => {
    const doc = new JSDOM(
      '<!doctype html><body><div id="checkout"><button>Pay</button></div><div id="r-12345"><button>Back</button></div></body>',
    ).window.document;
    const [pay, back] = Array.from(doc.querySelectorAll('button'));
    expect(selectorFor(pay)).toBe('#checkout > button');
    expect(selectorFor(back)).not.toContain('r-12345');
    expect(doc.querySelectorAll(selectorFor(back) as string)).toHaveLength(1);
  });

  test('escapes what CSS needs escaped', () => {
    expect(cssIdent('a b')).toBe('a\\ b');
    expect(cssIdent('1a')).toBe('\\31 a');
    expect(cssIdent('-')).toBe('\\-');
    expect(cssIdent('x:y')).toBe('x\\:y');
  });
});
