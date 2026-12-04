/**
 * A visual experiment's pages and page changes in words (#1545), for the
 * experiment page. Nothing here is sent anywhere: it reads the experiment the
 * page loaded.
 *
 * A change stores what it does and its value. It finds its element by a
 * locator meant for the page, which is never shown, and it stores no name for
 * the element. So a change reads as what it does: "Text: 'Free shipping
 * today'", "Hidden". Every value is returned as plain text for React to
 * render as text; a link's address is text too, never a link.
 */
import type { Experiment, ExperimentVariant, VisualChange, VisualPage } from '@/types/experiments';

/** The section's words. */
export const VISUAL_SECTION_COPY = {
  heading: 'Pages and changes',
  pagesHeading: 'Pages',
  changesHeading: 'Page changes',
  control: 'Your page as it is now',
  noChanges: 'No changes yet',
  loading: 'Loading page changes…',
  error: "Could not load this experiment's page changes. Reload the page to try again.",
  readOnly:
    'Changes are locked while the experiment runs: changing them now would mix two versions in one ' +
    'result. Clone the experiment to try a new version.',
  unknownChange: 'A change this page cannot describe',
} as const;

/** The statuses in which the section says its changes are fixed. */
const READ_ONLY_STATUSES = new Set(['active', 'paused', 'completed']);

/** Whether an experiment is visual: its `visual_config` is anything but null. */
export function isVisualExperiment(experiment: Pick<Experiment, 'visual_config'>): boolean {
  return experiment.visual_config !== null && experiment.visual_config !== undefined;
}

/** Whether the section shows the read-only line for this status. */
export function pageChangesReadOnly(status: string): boolean {
  return READ_ONLY_STATUSES.has(status);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/**
 * The experiment's pages, or null when its `visual_config` does not hold a
 * list of pages this page can read.
 */
export function readPages(experiment: Pick<Experiment, 'visual_config'>): VisualPage[] | null {
  const config = experiment.visual_config;
  if (!isRecord(config) || !Array.isArray(config.pages)) return null;
  const pages: VisualPage[] = [];
  for (const page of config.pages) {
    if (!isRecord(page) || typeof page.url !== 'string') return null;
    if (page.match !== 'exact' && page.match !== 'prefix') return null;
    pages.push({ match: page.match, url: page.url });
  }
  return pages;
}

/** The page the editor opens, from `visual_config`, or null. */
export function readEditorUrl(experiment: Pick<Experiment, 'visual_config'>): string | null {
  const config = experiment.visual_config;
  return isRecord(config) && typeof config.editor_url === 'string' ? config.editor_url : null;
}

/**
 * A variant's page changes: [] when it has none, null when what is stored is
 * not a list of changes this page can read.
 */
export function readChanges(variant: Pick<ExperimentVariant, 'visual_changes'>): unknown[] | null {
  const stored = variant.visual_changes;
  if (stored === null || stored === undefined) return [];
  if (!isRecord(stored) || !Array.isArray(stored.changes)) return null;
  return stored.changes;
}

/** How many page changes a variant has (0 when none can be read). */
export function changeCount(variant: Pick<ExperimentVariant, 'visual_changes'>): number {
  return readChanges(variant)?.length ?? 0;
}

/** "1 page change", "3 page changes". */
export function pageChangesText(count: number): string {
  return count === 1 ? '1 page change' : `${count} page changes`;
}

/** A page rule in words. */
export function describePage(page: VisualPage): string {
  return page.match === 'exact' ? `This page only: ${page.url}` : `Every page whose address starts with ${page.url}`;
}

/**
 * The hosts of the experiment's pages, in the order first listed, each once.
 * A page whose address is not a URL is left out.
 */
export function pageHosts(pages: VisualPage[]): string[] {
  const hosts: string[] = [];
  for (const page of pages) {
    let host: string;
    try {
      host = new URL(page.url).host;
    } catch {
      continue;
    }
    if (host && !hosts.includes(host)) hosts.push(host);
  }
  return hosts;
}

/**
 * The split in words: "Control 50%, Variant B 50%". The Start confirm and the
 * visual editor's Start step both say it so.
 */
export function splitWords(variants: { name: string; traffic_allocation: number }[]): string {
  return variants.map((v) => `${v.name} ${v.traffic_allocation}%`).join(', ');
}

/** "a", "a and b", "a, b and c". */
export function joinWords(words: string[]): string {
  if (words.length <= 1) return words.join('');
  return `${words.slice(0, -1).join(', ')} and ${words[words.length - 1]}`;
}

/** A style property in words; one with no word of its own is named with spaces for hyphens. */
const STYLE_WORDS: Record<string, string> = {
  color: 'colour',
  'background-color': 'background',
  'font-size': 'size',
  'font-weight': 'weight',
  'text-align': 'alignment',
  margin: 'space outside',
  padding: 'space inside',
};

function styleWord(property: string): string {
  return STYLE_WORDS[property] ?? property.replace(/-/g, ' ');
}

/** What each attribute change does, by the attribute it sets. */
const ATTRIBUTE_WORDS: Record<string, (value: string) => string> = {
  href: (value) => `Link: ${value}`,
  alt: (value) => `Image description: '${value}'`,
  title: (value) => `Title: '${value}'`,
  'aria-label': (value) => `Label read by screen readers: '${value}'`,
  placeholder: (value) => `Placeholder: '${value}'`,
};

/**
 * One change in words: what it does and its value, never the element's
 * address. A change of a kind this page does not know says so.
 */
export function describeChange(change: unknown): string {
  if (!isRecord(change)) return VISUAL_SECTION_COPY.unknownChange;
  const c = change as Partial<VisualChange> & Record<string, unknown>;
  switch (c.op) {
    case 'set_text':
      return typeof c.text === 'string' ? `Text: '${c.text}'` : VISUAL_SECTION_COPY.unknownChange;
    case 'set_attribute': {
      const words = typeof c.name === 'string' ? ATTRIBUTE_WORDS[c.name] : undefined;
      return words && typeof c.value === 'string' ? words(c.value) : VISUAL_SECTION_COPY.unknownChange;
    }
    case 'set_image': {
      if (typeof c.src !== 'string') return VISUAL_SECTION_COPY.unknownChange;
      if (c.alt === '') return `Image: ${c.src} (decorative)`;
      return typeof c.alt === 'string' ? `Image: ${c.src} ('${c.alt}')` : `Image: ${c.src}`;
    }
    case 'hide':
      return 'Hidden';
    case 'set_style': {
      if (!isRecord(c.styles)) return VISUAL_SECTION_COPY.unknownChange;
      const parts = Object.entries(c.styles).map(([property, value]) => `${styleWord(property)} ${String(value)}`);
      return parts.length > 0 ? `Style: ${parts.join(', ')}` : VISUAL_SECTION_COPY.unknownChange;
    }
    default:
      return VISUAL_SECTION_COPY.unknownChange;
  }
}
