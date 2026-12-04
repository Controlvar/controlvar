/**
 * The visual editor's words, in the panel and on the experiment page (#1545).
 *
 * - None of the words the glossary keeps out of a marketer's view appears in
 *   any of these strings: selector, DOM, CSS, WYSIWYG, payload, inject, null.
 *   "Element" and "pick it again" are the words for what a change applies to.
 * - The glossary's terms are written one way wherever they appear, in these
 *   strings and in the documentation pages listed below: "page changes",
 *   "visual editor" (capitalised only at the start of a sentence), never
 *   "page-changes", "Visual Editor" or the like. These strings say who can
 *   join, never "targeting".
 *
 * Every export of the panel's texts.ts is read, so a new panel string fails
 * here until it is added; the experiment page's strings are the ones listed
 * below.
 */
import fs from 'fs';
import path from 'path';
import * as panelTexts from '@/visual-editor/texts';
import { PANEL_HEADING, WAITING_TEXT } from '@/visual-editor/PanelApp';
import { CHOOSE_ATTRIBUTE_COPY } from '@/components/targeting/ConditionRow';
import {
  VISUAL_SECTION_COPY,
  describeChange,
  describePage,
  pageChangesText,
} from '@/components/experiments/visualDraft';
import { START_CONFIRM_COPY, startQuestion } from '@/components/experiments/VisualStartConfirm';
import { START_HELP, VISUAL_NO_START, VISUAL_STORED_START } from '@/components/experiments/ExperimentScheduleSection';
import { PREVIEW_COPY, codeAlt, previewNotice } from '@/components/experiments/VisualPreviewControls';
import { WEBSITE_KEY_COPY, websiteKeyName } from '@/components/experiments/WebsiteKeys';
import { WARNING_ICON_LABEL, offSiteText } from '@/utils/offSite';
import { visualDraft } from '../pages/helpers/visualExperiment';

const BANNED = /\b(selectors?|dom|css|wysiwyg|payloads?|inject\w*|null)\b/i;

/** Each glossary term, and the only spellings it may take. */
const GLOSSARY: [RegExp, string[]][] = [
  [/page[\s_-]*changes?\b/gi, ['Page changes', 'page changes', 'page change']],
  [/visual[\s_-]*editor\b/gi, ['Visual editor', 'visual editor']],
];
const NOT_IN_THESE_STRINGS = /\btargeting\b/i;

const PICK = { tag: 'button', text: 'Add to cart', attributes: { type: 'button' } };

/** The panel's words: every export of texts.ts, a function called with plain values. */
function panelStrings(): [string, string][] {
  const calls: Record<string, () => string> = {
    editingHeading: () => panelTexts.editingHeading('Homepage headline'),
    pickedText: () => panelTexts.pickedText("Button 'Add to cart'"),
    chosenText: () => panelTexts.chosenText("Button 'Add to cart'"),
    contrastText: () => panelTexts.contrastText(3.2),
    idListText: () => panelTexts.idListText('Beta customers'),
    shareLabel: () => panelTexts.shareLabel('Variant B'),
    splitTotalText: () => panelTexts.splitTotalText(90),
    holdoutText: () => panelTexts.holdoutText(5),
    clickMetricName: () => panelTexts.clickMetricName("Button 'Add to cart'"),
    pageMetricName: () => panelTexts.pageMetricName('https://shop.example.com/thank-you'),
    pageGoalText: () => panelTexts.pageGoalText('https://shop.example.com/thank-you'),
    eventGoalText: () => panelTexts.eventGoalText('purchase'),
    hiddenInText: () => panelTexts.hiddenInText('Variant B'),
    notFoundInText: () => panelTexts.notFoundInText('Variant B'),
    pageGoalNote: () => panelTexts.pageGoalNote('/thank-you', 'shop.example.com'),
    describePick: () =>
      [
        panelTexts.describePick(PICK),
        panelTexts.describePick({ tag: 'a', text: '', attributes: { 'aria-label': 'Sale' } }),
        panelTexts.describePick({ tag: 'img', text: '', attributes: { alt: 'Bag' } }),
        panelTexts.describePick({ tag: 'h2', text: 'Spring', attributes: {} }),
        panelTexts.describePick({ tag: 'input', text: '', attributes: { type: 'email', title: 'Email' } }),
        panelTexts.describePick({ tag: 'p', text: 'Body', attributes: {} }),
        panelTexts.describePick({ tag: 'li', text: 'One', attributes: {} }),
        panelTexts.describePick({ tag: 'section', text: '', attributes: {} }),
      ].join(' | '),
  };
  const out: [string, string][] = [];
  for (const [name, value] of Object.entries(panelTexts)) {
    if (typeof value === 'string') out.push([`texts.ts ${name}`, value]);
    else if (typeof value === 'object' && value !== null) {
      for (const [key, item] of Object.entries(value)) out.push([`texts.ts ${name}.${key}`, String(item)]);
    } else if (typeof value === 'function') {
      const call = calls[name];
      if (!call) throw new Error(`texts.ts ${name}: a function this test does not call; add it above`);
      out.push([`texts.ts ${name}()`, call()]);
    }
  }
  out.push(['PanelApp.tsx PANEL_HEADING', PANEL_HEADING], ['PanelApp.tsx WAITING_TEXT', WAITING_TEXT]);
  // The rule builder's words in the panel's Who can join step.
  for (const [key, item] of Object.entries(CHOOSE_ATTRIBUTE_COPY)) out.push([`ConditionRow.tsx ${key}`, item]);
  return out;
}

/** The experiment page's section: its copy, and what each kind of change and page reads as. */
function sectionStrings(): [string, string][] {
  const out: [string, string][] = Object.entries(VISUAL_SECTION_COPY).map(([k, v]) => [`visualDraft.ts ${k}`, v]);
  const changes = [
    { op: 'set_text', selector: 'h1', text: 'Free shipping' },
    { op: 'set_attribute', selector: 'a', name: 'href', value: 'https://shop.example.com/' },
    { op: 'set_attribute', selector: 'img', name: 'alt', value: 'Bag' },
    { op: 'set_attribute', selector: 'a', name: 'title', value: 'Sale' },
    { op: 'set_attribute', selector: 'a', name: 'aria-label', value: 'Sale' },
    { op: 'set_attribute', selector: 'input', name: 'placeholder', value: 'Email' },
    { op: 'set_image', selector: 'img', src: '/a.png', alt: 'Bag' },
    { op: 'set_image', selector: 'img', src: '/a.png', alt: '' },
    { op: 'set_image', selector: 'img', src: '/a.png' },
    { op: 'hide', selector: 'p' },
    { op: 'set_style', selector: 'p', styles: { color: '#000', 'background-color': '#fff', 'font-size': '1rem', 'font-weight': '700', 'text-align': 'left', margin: '0', padding: '0' } },
  ];
  for (const change of changes) out.push([`describeChange ${change.op}`, describeChange(change)]);
  out.push(['describePage exact', describePage({ match: 'exact', url: 'https://shop.example.com/' })]);
  out.push(['describePage prefix', describePage({ match: 'prefix', url: 'https://shop.example.com/' })]);
  out.push(['pageChangesText 1', pageChangesText(1)], ['pageChangesText 3', pageChangesText(3)]);
  return out;
}

/** A visual draft's Start confirm and its schedule lines. */
function startStrings(): [string, string][] {
  const out: [string, string][] = Object.entries(START_CONFIRM_COPY).map(([k, v]) => [`VisualStartConfirm.tsx ${k}`, v]);
  out.push(['VisualStartConfirm.tsx startQuestion()', startQuestion(visualDraft())]);
  out.push(
    ['ExperimentScheduleSection.tsx VISUAL_NO_START', VISUAL_NO_START],
    ['ExperimentScheduleSection.tsx VISUAL_STORED_START', VISUAL_STORED_START],
    ['ExperimentScheduleSection.tsx START_HELP', START_HELP],
  );
  return out;
}

/** The experiment page's preview controls, website keys and off-site warnings. */
function previewAndKeyStrings(): [string, string][] {
  const out: [string, string][] = [
    ...Object.entries(PREVIEW_COPY).map(([k, v]): [string, string] => [`VisualPreviewControls.tsx ${k}`, v]),
    ...Object.entries(WEBSITE_KEY_COPY).map(([k, v]): [string, string] => [`WebsiteKeys.tsx ${k}`, v]),
  ];
  out.push(['VisualPreviewControls.tsx previewNotice()', previewNotice('2026-12-01T10:00:00Z')]);
  out.push(['VisualPreviewControls.tsx codeAlt()', codeAlt('Variant B')]);
  out.push(['WebsiteKeys.tsx websiteKeyName()', websiteKeyName('shop.example.com')]);
  out.push(['offSite.ts WARNING_ICON_LABEL', WARNING_ICON_LABEL]);
  for (const kind of ['link', 'image'] as const) {
    out.push([`offSite.ts offSiteText(${kind})`, offSiteText({ variant: 'Variant B', kind, host: 'pay.example.net' })]);
  }
  return out;
}

/** The documentation pages this work changes. */
const DOCS = ['docs/guides/user-guide.md'];
const REPO = path.join(__dirname, '..', '..', '..', '..');

function bannedIn(strings: [string, string][]): string[] {
  return strings.filter(([, text]) => BANNED.test(text)).map(([where, text]) => `${where}: ${JSON.stringify(text)}`);
}

function misspelt(strings: [string, string][]): string[] {
  const found: string[] = [];
  for (const [where, text] of strings) {
    for (const [pattern, spellings] of GLOSSARY) {
      for (const match of text.match(pattern) ?? []) {
        if (!spellings.includes(match)) found.push(`${where}: ${JSON.stringify(match)}`);
      }
    }
  }
  return found;
}

const ALL = () => [...panelStrings(), ...sectionStrings(), ...startStrings(), ...previewAndKeyStrings()];

describe('the glossary', () => {
  it('a planted word is named (positive control)', () => {
    expect(bannedIn([['planted', 'Pick the selector again.']])).toEqual(['planted: "Pick the selector again."']);
    expect(misspelt([['planted', 'Your page-changes are saved.']])).toEqual(['planted: "page-changes"']);
  });

  it('the strings are read (the list is not empty)', () => {
    expect(panelStrings().length).toBeGreaterThan(20);
    expect(sectionStrings().length).toBeGreaterThan(20);
    expect(startStrings().length).toBeGreaterThan(8);
    expect(previewAndKeyStrings().length).toBeGreaterThan(15);
  });

  it('no banned word in any of these strings', () => {
    expect(bannedIn(ALL())).toEqual([]);
  });

  it('they say who can join, never "targeting"', () => {
    expect(ALL().filter(([, text]) => NOT_IN_THESE_STRINGS.test(text)).map(([where]) => where)).toEqual([]);
  });

  it('each term is written one way in these strings and in the documentation', () => {
    const docs: [string, string][] = DOCS.map((file) => [file, fs.readFileSync(path.join(REPO, file), 'utf-8')]);
    expect(misspelt([...ALL(), ...docs])).toEqual([]);
  });
});
