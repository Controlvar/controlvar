/**
 * Text from a page or from the server renders as text (#1545): a picked
 * element's text, segment, group and metric names in the editor's steps, and
 * on the experiment page a preview link, a variant's name in an off-site
 * warning and a website key, each holding markup, show as the literal text,
 * with no element made from them.
 */
import React from 'react';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { apiFetch } from '@/services/api';
import { VisualPagesSection } from '@/components/experiments/VisualPagesSection';
import { withBChanges } from '../pages/helpers/visualExperiment';
import { message, SITE } from './panel-env';
import { designEnv, designSession, goTo, openPanel, settle } from './panel-design-env';

jest.mock('@/services/api', () => ({
  ...jest.requireActual('@/services/api'),
  apiFetch: jest.fn(),
}));
jest.mock('@/services/twoFactor', () => ({ qrCodeDataUrl: jest.fn(async () => 'data:image/gif;base64,R0lGODlhAQABAAAAACw=') }));
jest.mock('@/hooks/useSegmentList', () => ({
  useSegmentList: () => ({ state: 'idle', segments: [], retry: () => undefined }),
}));

const MARKUP = (word: string) => `<b>${word}</b><img src=x onerror=alert(1)>`;

/** Fails naming what an element was made from. */
function noElementsFrom(where: string): void {
  const made = document.querySelectorAll('b, img[src="x"]');
  if (made.length > 0) throw new Error(`elements made in ${where}: ${made.length} != 0`);
}

describe('in the editor', () => {
  it('a segment name, a group name, a metric name and a picked element\'s text', async () => {
    const segment = { id: '11111111-1111-4111-8111-111111111111', name: MARKUP('segment'), kind: 'id_list', rules_valid: true };
    const t = designEnv(
      designSession({
        pages: [{ match: 'prefix', url: `${SITE}/` }],
        targeting_rules: { logical_operator: 'AND', groups: [{ logical_operator: 'AND', conditions: [{ attribute: 'segment', operator: 'in_segment', value: segment.id }] }] },
        metrics: [{ id: 'm-1', name: MARKUP('metric'), event_name: 'buy', metric_type: 'conversion', is_primary: true }],
        mutual_exclusion_group: { id: 'g-1', name: MARKUP('group') },
      }),
      { segments: () => ({ status: 200, body: [segment] }), groups: () => ({ status: 200, body: [{ id: 'g-1', name: MARKUP('group') }] }) },
    );
    await openPanel(t);
    goTo('Who can join');
    await settle();
    expect((screen.getByLabelText(/condition 1 segment$/) as HTMLSelectElement).textContent).toContain(MARKUP('segment'));
    expect(screen.getByTestId('visual-editor-id-list').textContent).toContain(MARKUP('segment'));
    noElementsFrom('Who can join');
    goTo('Split');
    await settle();
    expect((screen.getByLabelText('Exclusion group') as HTMLSelectElement).textContent).toContain(MARKUP('group'));
    noElementsFrom('Split');
    goTo('Metrics');
    act(() => {
      t.self.dispatchEvent(
        message({ cv: 1, type: 'picked', selector: '#x', matches: 1, tag: 'button', text: MARKUP('pick'), text_only: true, attributes: {}, styles: {}, in_picture: false }, SITE, t.parent),
      );
    });
    expect(screen.getByRole('status').textContent).toContain(MARKUP('pick'));
    expect((screen.getAllByLabelText('Name')[0] as HTMLInputElement).value).toBe(MARKUP('metric'));
    noElementsFrom('Metrics');
    goTo('Start');
    await settle();
    expect(screen.getByText(/^Metrics:/).textContent).toContain(MARKUP('metric'));
    expect(screen.getByText(/^Exclusion group:/).textContent).toContain(MARKUP('group'));
    expect(screen.getByTestId('visual-editor-audience-words').textContent).toContain(MARKUP('segment'));
    noElementsFrom('Start');
  });
});

describe('on the experiment page', () => {
  beforeEach(() => {
    (apiFetch as jest.Mock).mockReset();
    (apiFetch as jest.Mock).mockImplementation(async (path: string) => {
      if (path.endsWith('/visual/preview-links')) return { url: `https://shop.example.com/${MARKUP('link')}#controlvar-preview=x`, expires_at: '2026-12-01T10:00:00Z' };
      return { id: 'k', name: 'Website: shop.example.com', key: MARKUP('key'), prefix: 'k', created_at: '', environment: 'production' };
    });
  });

  it('a preview link, a variant name in an off-site warning, and a website key', async () => {
    const experiment = withBChanges({ version: 1, changes: [{ op: 'set_attribute', selector: 'a', name: 'href', value: 'https://pay.example.net/' }] });
    experiment.variants[1] = { ...experiment.variants[1], name: MARKUP('variant') };
    render(<VisualPagesSection experiment={experiment} mayChange />);
    expect(screen.getByTestId('off-site-warning').textContent).toContain(MARKUP('variant'));
    const row = screen.getAllByTestId('visual-variant')[1];
    fireEvent.click(within(row).getByRole('button', { name: 'Show a code for your phone' }));
    await settle();
    expect(screen.getByTestId('visual-preview-link').textContent).toContain(MARKUP('link'));
    fireEvent.click(within(screen.getByTestId('website-keys')).getByRole('button'));
    await settle();
    expect(screen.getByTestId('website-key-value').textContent).toBe(MARKUP('key'));
    noElementsFrom('the experiment page');
  });
});
