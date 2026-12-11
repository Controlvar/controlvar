/**
 * A visual experiment's site tag on its page (#1545).
 *
 * - After [Create a key for your website], the key's box also shows the tag
 *   for that site: this dashboard's address for the script and for the
 *   editor, the API's address, and the new key. [Copy the tag] copies exactly
 *   that text; a copy that fails says so, and the tag stays on screen to select.
 * - Without a key there is no tag, and a sentence says how to get one.
 * - The tag is text: no element inside it, and nothing on the page loads it
 *   (no-html-sinks.test.tsx holds that no dashboard source sets raw HTML).
 * - It is shown once, with the key, and kept out of the browser's storage.
 */
import React from 'react';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import axe from 'axe-core';
import { apiFetch } from '@/services/api';
import { VisualPagesSection } from '@/components/experiments/VisualPagesSection';
import { WEBSITE_KEY_COPY } from '@/components/experiments/WebsiteKeys';
import { siteTag } from '@/utils/siteTag';
import { visualDraft } from '../pages/helpers/visualExperiment';

jest.mock('@/services/api', () => ({
  ...jest.requireActual('@/services/api'),
  apiFetch: jest.fn(),
}));
jest.mock('@/services/twoFactor', () => ({
  qrCodeDataUrl: jest.fn(async () => 'data:image/gif;base64,R0lGODlhAQABAAAAACw='),
}));

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;
const KEY = { id: 'k-1', name: 'Website: shop.example.com', key: 'ek_' + 'k'.repeat(40), prefix: 'ek_kkkk', created_at: '2026-11-29T00:00:00Z', environment: 'production' };

let paths: string[];
const savedApiUrl = process.env.NEXT_PUBLIC_API_URL;

beforeEach(() => {
  paths = [];
  delete process.env.NEXT_PUBLIC_API_URL;
  mockedApiFetch.mockReset();
  mockedApiFetch.mockImplementation((async (requested: string) => {
    paths.push(requested);
    if (requested === '/api/v1/api-keys') return KEY;
    throw new Error(`unexpected ${requested}`);
  }) as unknown as typeof apiFetch);
});

afterAll(() => {
  if (savedApiUrl === undefined) delete process.env.NEXT_PUBLIC_API_URL;
  else process.env.NEXT_PUBLIC_API_URL = savedApiUrl;
});

async function settle(): Promise<void> {
  await act(async () => {
    for (let i = 0; i < 10; i += 1) await Promise.resolve();
  });
}

function count(name: string, actual: number, expected: number): void {
  if (actual !== expected) throw new Error(`${name} ${actual} != ${expected}`);
}

async function createKey(): Promise<void> {
  fireEvent.click(within(screen.getByTestId('website-keys')).getByRole('button', { name: /^Create a key for your website/ }));
  await settle();
}

/** One attribute's value in the shown tag. */
function attribute(tag: string, name: string): string | null {
  const found = tag.match(new RegExp(`\\s${name}="([^"]*)"`));
  return found === null ? null : found[1];
}

describe('the tag', () => {
  it("is the site tag for this dashboard, its API on the same address, and the new key", async () => {
    render(<VisualPagesSection experiment={visualDraft()} />);
    await createKey();
    const shown = screen.getByTestId('website-tag').textContent ?? '';
    const origin = window.location.origin;
    expect(shown).toBe(siteTag({ dashboardOrigin: origin, apiUrl: '', apiKey: KEY.key }));
    expect(attribute(shown, 'src')?.startsWith(`${origin}/`)).toBe(true);
    if (attribute(shown, 'data-api-url') === '') throw new Error('data-api-url is empty when the API shares the address');
    expect(attribute(shown, 'data-api-url')).toBe(origin);
    expect(attribute(shown, 'data-editor-origin')).toBe(origin);
    expect(attribute(shown, 'data-api-key')).toBe(KEY.key);
    for (const placeholder of ['example.com', 'YOUR_WEBSITE_KEY']) {
      if (shown.includes(placeholder)) throw new Error(`placeholder '${placeholder}' left in the tag`);
    }
    expect(screen.getByTestId('website-key-shown')).toHaveTextContent(WEBSITE_KEY_COPY.tagIntro);
  });

  it("carries the API's own address when it has one", async () => {
    process.env.NEXT_PUBLIC_API_URL = 'https://api.shop.test/';
    render(<VisualPagesSection experiment={visualDraft()} />);
    await createKey();
    const shown = screen.getByTestId('website-tag').textContent ?? '';
    expect(attribute(shown, 'data-api-url')).toBe('https://api.shop.test');
    expect(attribute(shown, 'data-editor-origin')).toBe(window.location.origin);
  });

  it('is not shown without a key; a sentence says how to get it', async () => {
    render(<VisualPagesSection experiment={visualDraft()} />);
    count('tags', screen.queryAllByTestId('website-tag').length, 0);
    expect(screen.getByTestId('website-tag-none').textContent).toBe(
      'Create a key for this site to get its tag, with the key in it.',
    );
    expect(screen.getByTestId('website-keys').textContent).not.toContain('<script');
  });

  it('[Copy the tag] copies exactly the tag shown', async () => {
    const writeText = jest.fn(async () => undefined);
    const clipboard = navigator.clipboard;
    Object.assign(navigator, { clipboard: { writeText } });
    try {
      render(<VisualPagesSection experiment={visualDraft()} />);
      await createKey();
      fireEvent.click(screen.getByRole('button', { name: 'Copy the tag' }));
      await settle();
      expect(writeText).toHaveBeenCalledTimes(1);
      expect(writeText).toHaveBeenCalledWith(screen.getByTestId('website-tag').textContent);
      expect(screen.getByTestId('website-tag-status').textContent).toBe('Tag copied');
    } finally {
      Object.assign(navigator, { clipboard });
    }
  });

  it('a copy that fails says so, and the tag stays on screen as text to select', async () => {
    const clipboard = navigator.clipboard;
    Object.assign(navigator, { clipboard: undefined });
    try {
      render(<VisualPagesSection experiment={visualDraft()} />);
      await createKey();
      fireEvent.click(screen.getByRole('button', { name: 'Copy the tag' }));
      await settle();
      expect(screen.getByTestId('website-tag-status').textContent).toBe('Could not copy. Select the tag and copy it.');
      const tag = screen.getByTestId('website-tag');
      expect(tag.closest('a')).toBeNull();
      expect(tag.className).toContain('select-all');
    } finally {
      Object.assign(navigator, { clipboard });
    }
  });
});

describe('text only, and loaded by nothing', () => {
  it('the tag is text: no element inside it, no script on the page, nothing asked for but the key', async () => {
    const created: string[] = [];
    const createElement = document.createElement.bind(document);
    const spy = jest.spyOn(document, 'createElement').mockImplementation(((tag: string, options?: ElementCreationOptions) => {
      created.push(tag.toLowerCase());
      return createElement(tag, options);
    }) as typeof document.createElement);
    try {
      render(<VisualPagesSection experiment={visualDraft()} />);
      await createKey();
      const tag = screen.getByTestId('website-tag');
      count('elements inside the tag', tag.children.length, 0);
      count('script elements on the page', document.querySelectorAll('script').length, 0);
      count('script elements made', created.filter((name) => name === 'script').length, 0);
      expect(paths).toEqual(['/api/v1/api-keys']);
    } finally {
      spy.mockRestore();
    }
  });
});

describe('shown once', () => {
  it('is gone after Done, and not shown again when the page renders the section anew', async () => {
    const page = render(<VisualPagesSection experiment={visualDraft()} />);
    await createKey();
    expect(screen.getByTestId('website-tag')).toBeInTheDocument();
    page.unmount();
    render(<VisualPagesSection experiment={visualDraft()} />);
    if (screen.queryByTestId('website-tag') !== null) throw new Error('the tag shown again after a re-render');
    await createKey();
    fireEvent.click(screen.getByRole('button', { name: 'Done' }));
    if (screen.queryByTestId('website-tag') !== null) throw new Error('the tag shown again after Done');
  });

  it("keeps the key and the tag out of the browser's storage", async () => {
    const proto = Object.getPrototypeOf(window.localStorage) as Storage;
    const used: string[] = [];
    const spies = (['getItem', 'setItem', 'removeItem', 'key', 'clear'] as const).map((name) =>
      jest.spyOn(proto, name).mockImplementation(function (this: Storage) {
        used.push(`${this === window.localStorage ? 'localStorage' : 'sessionStorage'}.${name}`);
        return null as never;
      }),
    );
    try {
      render(<VisualPagesSection experiment={visualDraft()} />);
      await createKey();
      fireEvent.click(screen.getByRole('button', { name: 'Copy the tag' }));
      await settle();
      expect(screen.getByTestId('website-tag')).toBeInTheDocument();
      count('storage calls', used.length, 0);
    } finally {
      for (const spy of spies) spy.mockRestore();
    }
  });
});

describe('accessibility', () => {
  it('has no axe issues with a key and its tag shown', async () => {
    render(
      <main>
        <VisualPagesSection experiment={visualDraft()} />
      </main>,
    );
    await createKey();
    const results = await axe.run(document.body);
    expect(results.violations.map((v) => v.id)).toEqual([]);
  });
});
