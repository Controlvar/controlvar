/**
 * A visual experiment's site tag (#1545): the install guide's tag,
 * sdk/visual/snippet.html, with this dashboard's addresses and a website key
 * put in. The expected tags are written out by hand; the attribute names, in
 * order, are read from the snippet file.
 */
import fs from 'fs';
import path from 'path';
import { siteTag } from '@/utils/siteTag';

const SNIPPET = path.join(__dirname, '..', '..', '..', '..', 'sdk', 'visual', 'snippet.html');

/** The attribute names of a tag, in order. */
function attributeNames(tag: string): string[] {
  const open = tag.slice(0, tag.indexOf('>'));
  return Array.from(open.matchAll(/\s([a-z-]+)(?==|\s|$)/g)).map((m) => m[1]);
}

/** One attribute's value. */
function attribute(tag: string, name: string): string | null {
  const found = tag.match(new RegExp(`\\s${name}="([^"]*)"`));
  return found === null ? null : found[1];
}

describe('the site tag', () => {
  it('is the snippet with the API on its own address', () => {
    const tag = siteTag({ dashboardOrigin: 'https://dash.shop.test', apiUrl: 'https://api.shop.test', apiKey: 'ek_test' });
    if (!tag.includes('data-editor-origin=')) throw new Error('data-editor-origin missing from the tag');
    expect(tag).toBe(
      '<script src="https://dash.shop.test/controlvar-visual.js" data-api-url="https://api.shop.test" ' +
        'data-api-key="ek_test" data-require-consent data-editor-origin="https://dash.shop.test"></script>',
    );
  });

  it('gives the dashboard address for the API when the API is on the same address', () => {
    const tag = siteTag({ dashboardOrigin: 'http://localhost:3100', apiUrl: '', apiKey: 'ek_same' });
    if (attribute(tag, 'data-api-url') === '') throw new Error('data-api-url is empty when the API shares the address');
    expect(tag).toBe(
      '<script src="http://localhost:3100/controlvar-visual.js" data-api-url="http://localhost:3100" ' +
        'data-api-key="ek_same" data-require-consent data-editor-origin="http://localhost:3100"></script>',
    );
  });

  it("has the snippet file's attributes, in its order, and none of its placeholders", () => {
    const snippet = fs.readFileSync(SNIPPET, 'utf8').trim();
    const tag = siteTag({ dashboardOrigin: 'https://dash.shop.test', apiUrl: 'https://api.shop.test', apiKey: 'ek_test' });
    expect(attributeNames(snippet)).toEqual([
      'src',
      'data-api-url',
      'data-api-key',
      'data-require-consent',
      'data-editor-origin',
    ]);
    const missing = attributeNames(snippet).filter((name) => !attributeNames(tag).includes(name));
    if (missing.length) throw new Error(`the tag lacks the snippet's ${missing.join(', ')}`);
    expect(attributeNames(tag)).toEqual(attributeNames(snippet));
    for (const placeholder of ['example.com', 'YOUR_WEBSITE_KEY']) {
      if (tag.includes(placeholder)) throw new Error(`placeholder '${placeholder}' left in the tag`);
    }
    // The snippet's own values are placeholders the tag replaces.
    expect(snippet).toContain('YOUR_WEBSITE_KEY');
    expect(attribute(snippet, 'data-editor-origin')).toBe('https://controlvar.example.com');
  });
});
