/**
 * Off-site links and images (#1545): where a change's address leads, read
 * the way a browser reads it, compared with the experiment's sites as page
 * rules compare hosts; and the same warnings, from the one helper, in the
 * experiment page's change list, the Start confirm and the visual editor's
 * Start step, each as text with a named warning icon.
 */
import React from 'react';
import { render, screen, within } from '@testing-library/react';
import { VisualPagesSection } from '@/components/experiments/VisualPagesSection';
import { VisualStartConfirm } from '@/components/experiments/VisualStartConfirm';
import { addressHost, offSiteText, offSiteWarnings, siteHosts } from '@/utils/offSite';
import { withBChanges } from '../pages/helpers/visualExperiment';
import { designEnv, designSession, goTo, openPanel } from './panel-design-env';

jest.mock('@/hooks/useSegmentList', () => ({
  useSegmentList: () => ({ state: 'idle', segments: [], retry: () => undefined }),
}));

const SITES = ['shop.example.com'];

/** Whether an address is flagged against `SITES`, as a link change. */
function flagged(address: string): boolean {
  return offSiteWarnings([{ name: 'Variant B', changes: [{ op: 'set_attribute', selector: 'a', name: 'href', value: address }] }], SITES).length === 1;
}

describe('where an address leads', () => {
  const FLAGGED = [
    'https://elsewhere.test/x',
    '//elsewhere.test',
    'https://shop.example.com.elsewhere.test',
    'https://shop.example.com@elsewhere.test/',
    'https:\\\\elsewhere.test',
    'HTTPS://ELSEWHERE.TEST',
  ];
  const NOT_FLAGGED = ['/checkout', 'https://shop.example.com/x'];

  it.each(FLAGGED)('%s is off-site', (address) => {
    if (!flagged(address)) throw new Error(`'${address}' not flagged`);
  });

  it.each(NOT_FLAGGED)('%s is on the site', (address) => {
    if (flagged(address)) throw new Error(`'${address}' flagged`);
  });

  it('reads the host as page rules compare it: no case, no port, no user name, a bracketed address whole', () => {
    expect(addressHost('https://SHOP.example.com:8443/x')).toBe('shop.example.com');
    expect(addressHost('https://someone@shop.example.com/')).toBe('shop.example.com');
    expect(addressHost('http://[::1]:8080/a')).toBe('[::1]');
    expect(addressHost('/relative/path')).toBeNull();
    expect(addressHost('mailto:help@shop.example.com')).toBeNull();
    expect(siteHosts([{ match: 'exact', url: 'http://[::1]/' }], null)).toEqual(['[::1]']);
  });

  it("counts the editor's page and every page as the experiment's sites", () => {
    const sites = siteHosts([{ match: 'prefix', url: 'https://shop.example.com/' }], 'https://www.example.com/start?x=1');
    expect(sites).toEqual(['shop.example.com', 'www.example.com']);
  });

  it('warns once per host, for links and images, and not for other changes', () => {
    const warnings = offSiteWarnings(
      [
        {
          name: 'Variant B',
          changes: [
            { op: 'set_attribute', selector: 'a', name: 'href', value: 'https://pay.example.net/' },
            { op: 'set_attribute', selector: 'b', name: 'href', value: 'https://pay.example.net/other' },
            { op: 'set_image', selector: 'img', src: 'https://cdn.other.net/a.png' },
            { op: 'set_attribute', selector: 'c', name: 'title', value: 'https://elsewhere.test/' },
            { op: 'set_text', selector: 'p', text: 'https://elsewhere.test/' },
          ],
        },
      ],
      SITES,
    );
    expect(warnings.map(offSiteText)).toEqual([
      "Variant B links to pay.example.net, which is not one of this experiment's sites. Check that you meant to send visitors there.",
      "Variant B shows an image from cdn.other.net, which is not one of this experiment's sites.",
    ]);
  });
});

describe('the warnings in each place', () => {
  /** The editor's page is on another host than the pages: a link there is on one of the experiment's sites. */
  const EDITOR_PAGE = 'https://landing.example.com/start';
  const PAGES = [{ match: 'prefix' as const, url: 'https://shop.example.com/' }];
  const CHANGES = [
    { op: 'set_attribute', selector: '#pay', name: 'href', value: 'https://pay.example.net/checkout' },
    { op: 'set_image', selector: '#hero', src: 'https://cdn.other.net/hero.png', alt: 'Hero' },
    { op: 'set_attribute', selector: '#home', name: 'href', value: '/' },
    { op: 'set_attribute', selector: '#landing', name: 'href', value: 'https://landing.example.com/offer' },
  ];
  const experiment = () =>
    withBChanges({ version: 1, changes: CHANGES }, { visual_config: { version: 1, editor_url: EDITOR_PAGE, pages: PAGES, goals: [] } });
  const EXPECTED = [
    "Variant B links to pay.example.net, which is not one of this experiment's sites. Check that you meant to send visitors there.",
    "Variant B shows an image from cdn.other.net, which is not one of this experiment's sites.",
  ];

  /** Fails naming the place whose warnings differ from the helper's. */
  function sameWarnings(place: string, container: HTMLElement): void {
    const items = within(container).queryAllByTestId('off-site-warning');
    const texts = items.map((li) => li.querySelectorAll('span')[1]?.textContent ?? '');
    if (JSON.stringify(texts) !== JSON.stringify(EXPECTED)) throw new Error(`${place}: ${JSON.stringify(texts)}`);
    for (const li of items) expect(within(li).getByRole('img', { name: 'Warning' })).toBeInTheDocument();
  }

  it("the experiment page's change list", () => {
    render(<VisualPagesSection experiment={experiment()} />);
    sameWarnings('the change list', screen.getByTestId('visual-pages'));
  });

  it('the Start confirm', () => {
    render(<VisualStartConfirm experiment={experiment()} questionId="q" />);
    sameWarnings('the Start confirm', screen.getByTestId('visual-start-confirm'));
  });

  it("the visual editor's Start step", async () => {
    const t = designEnv(
      designSession({
        pages: PAGES,
        editor_url: EDITOR_PAGE,
        variants: [
          { id: 'v-control', name: 'Control', is_control: true, traffic_allocation: 50, visual_changes: null },
          { id: 'v-b', name: 'Variant B', is_control: false, traffic_allocation: 50, visual_changes: { version: 1, changes: CHANGES } },
        ],
      }),
    );
    await openPanel(t);
    goTo('Start');
    sameWarnings("the editor's Start step", screen.getByRole('heading', { name: 'Start' }).closest('section') as HTMLElement);
  });
});
