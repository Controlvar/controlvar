/**
 * No HTML sinks, and page text renders as text (#1545).
 *
 * - The count: React's raw-HTML property appears 0 times in the dashboard's
 *   sources, core and modules, tests included, and 0 times in the visual
 *   editor's own directories. The pattern is built from two halves, so this
 *   file does not count itself, and it is run against a planted line first
 *   (it must find exactly 1), so a pattern that matches nothing cannot pass.
 * - The render: text from a page (a picked element's text) and a stored
 *   change's value, each holding markup, show as the literal text in the
 *   panel's pick view and in the experiment page's change list, with no
 *   element made from them.
 */
import fs from 'fs';
import path from 'path';
import React from 'react';
import { act, render, screen, waitFor } from '@testing-library/react';
import { PanelApp } from '@/visual-editor/PanelApp';
import { VisualPagesSection } from '@/components/experiments/VisualPagesSection';
import { claimMessage, makeEnv, message, sessionBody, SITE, type TestEnv } from './panel-env';
import { withBChanges } from '../pages/helpers/visualExperiment';

const RAW_HTML_PROP = new RegExp('dangerously' + 'SetInnerHTML', 'g');

const FRONTEND_SRC = path.join(__dirname, '..', '..');
const MODULES_SRC = path.join(FRONTEND_SRC, '..', '..', 'modules', 'frontend', 'src');
const EDITOR_DIRS = [path.join(FRONTEND_SRC, 'visual-editor'), path.join(FRONTEND_SRC, 'pages', 'visual-editor')];
const SUFFIX = /\.(ts|tsx|js|jsx|mjs)$/;

function files(dir: string): string[] {
  if (!fs.existsSync(dir)) return [];
  const out: string[] = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      if (entry.name !== 'node_modules') out.push(...files(full));
    } else if (SUFFIX.test(entry.name)) {
      out.push(full);
    }
  }
  return out;
}

function occurrences(source: string): number {
  return (source.match(RAW_HTML_PROP) ?? []).length;
}

/** Fails naming the count and where, as `count <n> != 0: <files>`. */
function expectNone(paths: string[]): void {
  const found = paths
    .map((file) => [path.relative(FRONTEND_SRC, file), occurrences(fs.readFileSync(file, 'utf-8'))] as const)
    .filter(([, n]) => n > 0);
  const total = found.reduce((sum, [, n]) => sum + n, 0);
  if (total !== 0) throw new Error(`count ${total} != 0: ${found.map(([f, n]) => `${f} (${n})`).join(', ')}`);
}

describe('no raw HTML property', () => {
  it('the pattern finds a planted line (positive control)', () => {
    const planted = 'export const Row = ({ html }) => <div ' + 'dangerously' + 'SetInnerHTML={{ __html: html }} />;';
    const n = occurrences(planted);
    if (n !== 1) throw new Error(`positive control ${n} != 1`);
  });

  it('the scan reads the dashboard and the editor (it is not empty)', () => {
    const scanned = files(FRONTEND_SRC);
    expect(scanned.length).toBeGreaterThan(500);
    expect(scanned).toContain(path.join(FRONTEND_SRC, 'visual-editor', 'PanelApp.tsx'));
    expect(scanned).toContain(path.join(FRONTEND_SRC, 'components', 'experiments', 'VisualPagesSection.tsx'));
    expect(scanned).toContain(__filename);
    for (const dir of EDITOR_DIRS) expect(files(dir).length).toBeGreaterThan(0);
  });

  it("the visual editor's directories: 0", () => {
    expectNone(EDITOR_DIRS.flatMap(files));
  });

  it('the dashboard, core and modules, tests included: 0', () => {
    expectNone([...files(FRONTEND_SRC), ...files(MODULES_SRC)]);
  });
});

const MARKUP = '<img src=x onerror="window.__ranFromText=1">';

describe('page text renders as text', () => {
  afterEach(() => {
    delete (window as unknown as Record<string, unknown>).__ranFromText;
  });

  it("the panel's pick view shows a picked element's text as written", async () => {
    const t: TestEnv = makeEnv(() => ({ status: 201, body: sessionBody() }));
    render(<PanelApp env={t.env} />);
    act(() => {
      t.self.dispatchEvent(message(claimMessage(), SITE, t.parent));
    });
    await waitFor(() => expect(screen.getByRole('heading', { name: /^Editing: / })).toBeInTheDocument());
    act(() => {
      t.self.dispatchEvent(
        message(
          {
            cv: 1,
            type: 'picked',
            selector: 'h1',
            matches: 1,
            tag: 'h1',
            text: MARKUP,
            text_only: true,
            attributes: { title: MARKUP },
            styles: {},
            in_picture: false,
          },
          SITE,
          t.parent,
        ),
      );
    });
    const status = screen.getAllByRole('status').find((el) => el.textContent?.startsWith('Picked: '));
    if (!status) throw new Error('the pick view shows no pick');
    const made = status.querySelectorAll('*').length;
    if (made !== 0) throw new Error(`elements in the pick view ${made} != 0`);
    expect(status.textContent).toBe(`Picked: Heading '${MARKUP}'.`);
    expect(screen.getByTestId('visual-editor-panel').querySelectorAll('img')).toHaveLength(0);
    expect((window as unknown as Record<string, unknown>).__ranFromText).toBeUndefined();
  });

  it("the experiment page's change list shows a stored value as written", () => {
    render(
      <VisualPagesSection
        experiment={withBChanges({
          version: 1,
          changes: [
            { op: 'set_text', selector: 'h1', text: MARKUP },
            { op: 'set_image', selector: 'img', src: '/a.png', alt: MARKUP },
          ],
        })}
      />,
    );
    const items = screen.getAllByTestId('visual-change');
    const made = items.reduce((n, li) => n + li.querySelectorAll('*').length, 0);
    if (made !== 0) throw new Error(`elements in the change list ${made} != 0`);
    expect(items.map((li) => li.textContent)).toEqual([`Text: '${MARKUP}'`, `Image: /a.png ('${MARKUP}')`]);
    expect(screen.getByTestId('visual-pages').querySelectorAll('img')).toHaveLength(0);
    expect((window as unknown as Record<string, unknown>).__ranFromText).toBeUndefined();
  });
});
