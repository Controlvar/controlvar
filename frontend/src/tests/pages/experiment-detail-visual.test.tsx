/**
 * "Pages and changes" on the experiment page (#1545): a visual experiment's
 * pages and each variant's page changes, in words.
 *
 * - The pages: "This page only: …" or "Every page whose address starts
 *   with …"; the control: "Your page as it is now"; a variant: "No changes
 *   yet", or each change as what it does and its value, never the locator
 *   the change finds its element by.
 * - Active, paused and completed say the changes are fixed.
 * - Loading and error states; a stored value the page cannot read shows the
 *   error text, never part of the list.
 * - Every value renders as text: no element is made from a stored value, and
 *   a link's address is text, never a link.
 * - An experiment without `visual_config` has no such section.
 */
import React from 'react';
import { render, screen, within } from '@testing-library/react';
import ExperimentDetailPage from '@/pages/experiments/[id]';
import { apiFetch } from '@/services/api';
import { VisualPagesSection } from '@/components/experiments/VisualPagesSection';
import { VISUAL_SECTION_COPY } from '@/components/experiments/visualDraft';
import type { Experiment, ExperimentStatus } from '@/types/experiments';
import { makeRouter, routedApi } from './helpers/apiMock';
import { B_CHANGES, visualDraft, withBChanges } from './helpers/visualExperiment';

jest.mock('@/services/api', () => ({
  ...jest.requireActual('@/services/api'),
  apiFetch: jest.fn(),
}));

const mockRouter = makeRouter({ pathname: '/experiments/[id]', query: { id: 'exp-1' } });
jest.mock('next/router', () => ({ useRouter: () => mockRouter }));

jest.mock('next/head', () => {
  const Head = ({ children }: { children: React.ReactNode }) => <>{children}</>;
  Head.displayName = 'MockHead';
  return Head;
});

const mockUseAuth = jest.fn();
jest.mock('@/contexts/AuthContext', () => ({ useAuth: () => mockUseAuth() }));

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;

async function renderPage(current: Experiment) {
  mockedApiFetch.mockImplementation(
    routedApi([
      { path: '/api/v1/experiments/exp-1', handler: () => current },
      { path: '/api/v1/holdout', handler: () => null },
    ]) as unknown as typeof apiFetch,
  );
  render(<ExperimentDetailPage />);
  await screen.findByTestId('experiment-detail');
}

const section = () => screen.getByTestId('visual-pages');
const variantRow = (name: string) => {
  const row = within(section())
    .getAllByTestId('visual-variant')
    .find((li) => li.querySelector('p')?.textContent === name);
  if (!row) throw new Error(`no row for variant ${name}`);
  return row;
};
const changesOf = (name: string) => within(variantRow(name)).queryAllByTestId('visual-change').map((li) => li.textContent);

/** Fails naming the locator a variant's row shows. */
function expectNoLocator(name: string, changes: { selector: string }[]): void {
  const text = variantRow(name).textContent ?? '';
  for (const { selector } of changes) {
    if (text.includes(selector)) throw new Error(`variant ${name.replace(/^Variant /, '')}: '${selector}' shown`);
  }
}

beforeEach(() => {
  mockedApiFetch.mockReset();
  mockUseAuth.mockReturnValue({
    user: { id: 'user-1', email: 'admin@demo.com', username: 'admin', role: 'ADMIN', is_superuser: false },
    status: 'authenticated',
  });
});

describe('a visual draft', () => {
  it('lists its pages in words', async () => {
    await renderPage(visualDraft());
    expect(within(section()).getByRole('heading', { name: VISUAL_SECTION_COPY.heading })).toBeInTheDocument();
    expect(within(section()).getAllByTestId('visual-page').map((li) => li.textContent)).toEqual([
      'This page only: https://shop.example.com/',
      'Every page whose address starts with https://shop.example.com/products/',
    ]);
  });

  it('shows the control as the page as it is, and each change of a variant as what it does', async () => {
    await renderPage(visualDraft());
    expect(within(variantRow('Control')).getByTestId('visual-variant-control')).toHaveTextContent(
      'Your page as it is now',
    );
    expect(changesOf('Variant B')).toEqual(["Text: 'Free shipping today'", 'Style: colour #0b7a3e', 'Hidden']);
  });

  it('never shows the locator a change finds its element by', async () => {
    await renderPage(visualDraft());
    expectNoLocator('Variant B', B_CHANGES);
  });

  it.each<[string, unknown, string]>([
    ['text', { op: 'set_text', selector: '#case-1 > .target', text: 'Free shipping today' }, "Text: 'Free shipping today'"],
    ['link', { op: 'set_attribute', selector: '#case-2 > .target', name: 'href', value: 'https://shop.example.com/sale' }, 'Link: https://shop.example.com/sale'],
    ['image description', { op: 'set_attribute', selector: '#case-3 > .target', name: 'alt', value: 'A red bag' }, "Image description: 'A red bag'"],
    ['title', { op: 'set_attribute', selector: '#case-4 > .target', name: 'title', value: 'Opens the sale' }, "Title: 'Opens the sale'"],
    ['label', { op: 'set_attribute', selector: '#case-5 > .target', name: 'aria-label', value: 'Add to bag' }, "Label read by screen readers: 'Add to bag'"],
    ['placeholder', { op: 'set_attribute', selector: '#case-6 > .target', name: 'placeholder', value: 'Your email' }, "Placeholder: 'Your email'"],
    ['image with a description', { op: 'set_image', selector: '#case-7 > .target', src: 'https://cdn.example.com/spring.jpg', alt: 'Spring sale' }, "Image: https://cdn.example.com/spring.jpg ('Spring sale')"],
    ['decorative image', { op: 'set_image', selector: '#case-8 > .target', src: '/img/spring.jpg', alt: '' }, 'Image: /img/spring.jpg (decorative)'],
    ['image that keeps its description', { op: 'set_image', selector: '#case-9 > .target', src: '/img/spring.jpg' }, 'Image: /img/spring.jpg'],
    ['hide', { op: 'hide', selector: '#case-10 > .target' }, 'Hidden'],
    ['style, several properties', { op: 'set_style', selector: '#case-11 > .target', styles: { 'background-color': '#fff', 'font-size': '18px', 'font-weight': '700', 'text-align': 'center', margin: '0 auto', padding: '8px', 'border-radius': '4px' } }, 'Style: background #fff, size 18px, weight 700, alignment center, space outside 0 auto, space inside 8px, border radius 4px'],
    ['an unknown kind', { op: 'move', selector: '#case-12 > .target' }, 'A change this page cannot describe'],
  ])('%s: one change in words', async (_name, change, words) => {
    await renderPage(withBChanges({ version: 1, changes: [change] }));
    expect(changesOf('Variant B')).toEqual([words]);
    expectNoLocator('Variant B', [change as { selector: string }]);
  });

  it.each([
    ['null', null],
    ['an empty list', { version: 1, changes: [] }],
  ])('a variant whose page changes are %s has no changes yet', async (_name, changes) => {
    await renderPage(withBChanges(changes));
    expect(within(variantRow('Variant B')).getByTestId('visual-variant-none')).toHaveTextContent('No changes yet');
    expect(changesOf('Variant B')).toEqual([]);
  });

  it('says nothing about the changes being fixed while it is a draft', async () => {
    await renderPage(visualDraft());
    expect(screen.queryByTestId('visual-pages-read-only')).toBeNull();
  });
});

describe('once it has started', () => {
  it.each<ExperimentStatus>(['active', 'paused', 'completed'])('%s: the changes are fixed', async (status) => {
    await renderPage(visualDraft({ status, start_date: '2026-10-02T10:00:00' }));
    const line = screen.queryByTestId('visual-pages-read-only');
    if (line === null) throw new Error(`${status}: the read-only line is missing`);
    expect(line.textContent).toBe(
      'Changes are locked while the experiment runs: changing them now would mix two versions in one result. ' +
        'Clone the experiment to try a new version.',
    );
    expect(changesOf('Variant B')).toHaveLength(3);
  });
});

describe('what it renders as text', () => {
  const MARKUP = '<img src=x onerror="window.__ran=1">';

  it('a stored value that is markup shows as written, and makes no element', async () => {
    await renderPage(withBChanges({ version: 1, changes: [{ op: 'set_text', selector: 'h1', text: MARKUP }] }));
    const [item] = within(variantRow('Variant B')).getAllByTestId('visual-change');
    expect(item.textContent).toBe(`Text: '${MARKUP}'`);
    expect(item.childElementCount).toBe(0);
    expect(section().querySelectorAll('img')).toHaveLength(0);
  });

  it("a link's address is text, never a link", async () => {
    await renderPage(
      withBChanges({
        version: 1,
        changes: [
          { op: 'set_attribute', selector: 'a', name: 'href', value: 'javascript:alert(1)' },
          { op: 'set_image', selector: 'img', src: 'https://cdn.example.com/a.png', alt: 'A' },
        ],
      }),
    );
    expect(changesOf('Variant B')).toEqual(['Link: javascript:alert(1)', "Image: https://cdn.example.com/a.png ('A')"]);
    expect(section().querySelectorAll('a, img, [href], [src]')).toHaveLength(0);
  });
});

describe('states', () => {
  it('loading: the text, and the section is busy', () => {
    render(<VisualPagesSection experiment={visualDraft()} status="loading" />);
    expect(section()).toHaveAttribute('aria-busy', 'true');
    expect(screen.getByTestId('visual-pages-loading')).toHaveTextContent('Loading page changes…');
    expect(screen.queryByTestId('visual-variants')).toBeNull();
  });

  it('error: the text, and no list', () => {
    render(<VisualPagesSection experiment={visualDraft()} status="error" />);
    expect(section()).not.toHaveAttribute('aria-busy');
    expect(screen.getByTestId('visual-pages-error')).toHaveTextContent(
      "Could not load this experiment's page changes. Reload the page to try again.",
    );
    expect(screen.queryByTestId('visual-variants')).toBeNull();
  });

  it.each<[string, Experiment]>([
    ['changes that are not a list', withBChanges({ version: 1, changes: 'hide everything' })],
    ['pages that are not a list', visualDraft({ visual_config: { version: 1, editor_url: 'https://shop.example.com/', pages: 'all' } })],
    ['a page with an unknown match', visualDraft({ visual_config: { version: 1, editor_url: 'x', pages: [{ match: 'regex', url: '.*' }] } })],
  ])('%s: the error text, and no list', async (_name, current) => {
    await renderPage(current);
    expect(screen.getByTestId('visual-pages-error')).toHaveTextContent(VISUAL_SECTION_COPY.error);
    expect(screen.queryByTestId('visual-variants')).toBeNull();
    expect(screen.queryByTestId('visual-pages-list')).toBeNull();
  });
});

describe('an experiment that is not visual', () => {
  it.each<[string, Partial<Experiment>]>([
    ['visual_config null', { visual_config: null, design_etag: null }],
    ['no visual_config at all', { visual_config: undefined, design_etag: undefined }],
  ])('%s: no section', async (_name, overrides) => {
    await renderPage(withBChanges(null, overrides));
    expect(screen.getByTestId('experiment-detail')).toBeInTheDocument();
    expect(screen.queryByTestId('visual-pages')).toBeNull();
    expect(screen.queryByText(VISUAL_SECTION_COPY.heading)).toBeNull();
  });
});
