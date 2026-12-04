/**
 * The visual editor panel's page changes (#1545): building each change from a
 * pick, keeping a variant's list, reading the page's preview report, the
 * page-match line and the contrast check. Pure: nothing here sends, stores or
 * renders anything.
 *
 * A change is stored as the API takes it (format 1): `set_text`,
 * `set_attribute`, `set_image`, `hide` or `set_style`, each naming its element
 * by the pick's selector. Nothing here checks a value against the server's
 * limits: a value the server refuses comes back as its own words on Save.
 */
import type { VisualChange, VisualPage } from "@/types/experiments";
import type { PickedElement } from "./controller";

export type Change = VisualChange;

/** A variant as the panel keeps it: its stored page changes and share of the traffic. */
export interface PanelVariant {
  id: string;
  name: string;
  isControl: boolean;
  changes: Change[];
  /** Its share of the traffic, in percent, as stored. */
  share: number;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** The session experiment's variants, or [] when it carries none the panel can read. */
export function readVariants(experiment: unknown): PanelVariant[] {
  if (!isRecord(experiment) || !Array.isArray(experiment.variants)) return [];
  const out: PanelVariant[] = [];
  for (const variant of experiment.variants) {
    if (!isRecord(variant) || typeof variant.id !== "string" || typeof variant.name !== "string") return [];
    const stored = variant.visual_changes;
    const changes = isRecord(stored) && Array.isArray(stored.changes) ? (stored.changes as Change[]) : [];
    const share = typeof variant.traffic_allocation === "number" ? variant.traffic_allocation : 0;
    out.push({ id: variant.id, name: variant.name, isControl: variant.is_control === true, changes: [...changes], share });
  }
  return out;
}

/** The session experiment's pages, or []. */
export function readPages(experiment: unknown): VisualPage[] {
  if (!isRecord(experiment) || !Array.isArray(experiment.pages)) return [];
  return experiment.pages.filter(
    (page): page is VisualPage =>
      isRecord(page) && typeof page.url === "string" && (page.match === "exact" || page.match === "prefix"),
  );
}

/** What makes two changes the same change: the element, the operation, and an attribute's name. */
export function changeKey(change: Change): string {
  return JSON.stringify([change.selector, change.op, change.op === "set_attribute" ? change.name : ""]);
}

/** `list` with `change` in place of the one with its key, or added at the end. */
export function upsert(list: Change[], change: Change): Change[] {
  const key = changeKey(change);
  const at = list.findIndex((item) => changeKey(item) === key);
  if (at < 0) return [...list, change];
  return list.map((item, index) => (index === at ? change : item));
}

/** `list` without the change with `change`'s key. */
export function without(list: Change[], key: string): Change[] {
  return list.filter((item) => changeKey(item) !== key);
}

export function sameChanges(a: Change[], b: Change[]): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

/** The current change for the pick's element and operation (and attribute), if any. */
export function changeFor(list: Change[], selector: string, op: Change["op"], name?: string): Change | undefined {
  return list.find(
    (item) => item.selector === selector && item.op === op && (op !== "set_attribute" || (item as { name?: string }).name === name),
  );
}

/** Edit text: the text, and the same text as the element's `aria-label` when it has one. */
export function textChanges(pick: PickedElement, text: string): Change[] {
  const changes: Change[] = [{ op: "set_text", selector: pick.selector, text }];
  if (typeof pick.attributes["aria-label"] === "string") {
    changes.push({ op: "set_attribute", selector: pick.selector, name: "aria-label", value: text });
  }
  return changes;
}

/** Replace image: the address, and the description; decorative is an empty description. */
export function imageChange(pick: PickedElement, src: string, description: string | null, decorative: boolean): Change {
  return { op: "set_image", selector: pick.selector, src, alt: decorative ? "" : description };
}

/** Whether an image change has a description or is marked decorative. */
export function imageDescribed(change: Change): boolean {
  return change.op !== "set_image" || typeof change.alt === "string";
}

export function linkChange(pick: PickedElement, href: string): Change {
  return { op: "set_attribute", selector: pick.selector, name: "href", value: href };
}

export function hideChange(pick: PickedElement): Change {
  return { op: "hide", selector: pick.selector };
}

/** The style fields the panel offers, and the property each sets. */
export const STYLE_FIELDS = [
  ["colour", "color"],
  ["background", "background-color"],
  ["size", "font-size"],
  ["weight", "font-weight"],
  ["alignment", "text-align"],
  ["spacing", "padding"],
] as const;

export type StyleField = (typeof STYLE_FIELDS)[number][0];

/** Whether a Spacing value has a negative number in it ("-4px", "0 -1px", "calc(-1 * 8px)"); a subtraction is not one. */
export function negativeSpacing(value: string): boolean {
  return /(^|[\s(,])-(\d|\.\d)/.test(value);
}

/** Whether a change sets Spacing below 0. */
export function spacingRefused(change: Change): boolean {
  return change.op === "set_style" && typeof change.styles.padding === "string" && negativeSpacing(change.styles.padding);
}

/** Style: the fields that have a value; null when none has. */
export function styleChange(pick: PickedElement, values: Partial<Record<StyleField, string>>): Change | null {
  const styles: Record<string, string> = {};
  for (const [field, property] of STYLE_FIELDS) {
    const value = (values[field] ?? "").trim();
    if (value !== "") styles[property] = value;
  }
  return Object.keys(styles).length > 0 ? { op: "set_style", selector: pick.selector, styles } : null;
}

// --- the preview's report -----------------------------------------------------

/** The outcomes the page reports for a preview (sdk/visual editor-preview.ts). */
export const OUTCOMES = [
  "applied",
  "own_ui",
  "invalid",
  "unsupported_operation",
  "not_found",
  "ambiguous",
  "not_allowed",
  "reapply_limit",
  "replaced_after_bound",
] as const;
export type Outcome = (typeof OUTCOMES)[number];

export interface PreviewResult {
  index: number | null;
  outcome: Outcome;
}

export interface PreviewReport {
  path: string;
  results: PreviewResult[];
}

const MAX_PATH = 2048;
const MAX_RESULTS = 100;

function exactKeys(value: Record<string, unknown>, keys: string[]): boolean {
  const own = Object.keys(value).sort();
  return own.length === keys.length && own.every((key, i) => key === [...keys].sort()[i]);
}

/** `applied`'s `report` when it is exactly `{path, results}` as the page sends it, else null. */
export function readReport(value: unknown): PreviewReport | null {
  if (!isRecord(value) || !exactKeys(value, ["path", "results"])) return null;
  const { path, results } = value;
  if (typeof path !== "string" || path.length > MAX_PATH || !Array.isArray(results) || results.length > MAX_RESULTS) return null;
  const read: PreviewResult[] = [];
  for (const result of results) {
    if (!isRecord(result) || !exactKeys(result, ["index", "outcome"])) return null;
    const { index, outcome } = result;
    if (!(index === null || (typeof index === "number" && Number.isInteger(index) && index >= 0 && index < MAX_RESULTS))) return null;
    if (typeof outcome !== "string" || !(OUTCOMES as readonly string[]).includes(outcome)) return null;
    read.push({ index, outcome: outcome as Outcome });
  }
  return { path, results: read };
}

/** What the page showed of each change of `list`, by index: the outcome, or undefined when not known. */
export function outcomesFor(report: PreviewReport | null, length: number): (Outcome | undefined)[] {
  const outcomes: (Outcome | undefined)[] = new Array(length).fill(undefined);
  if (report === null) return outcomes;
  for (const result of report.results) {
    if (result.index === null) return outcomes.fill(result.outcome);
    if (result.index < length) outcomes[result.index] = result.outcome;
  }
  return outcomes;
}

// --- the page-match line --------------------------------------------------------

/** A host as page rules compare it: lower case, without a port; a bracketed host is kept whole. */
export function normalizeHost(host: string): string {
  const value = host.toLowerCase();
  if (value.charAt(0) === "[") {
    const end = value.indexOf("]");
    return end >= 0 ? value.slice(0, end + 1) : value;
  }
  const colon = value.indexOf(":");
  return colon >= 0 ? value.slice(0, colon) : value;
}

/** A path as page rules compare it: no query or fragment, one trailing `/` dropped, empty is `/`. */
export function normalizePath(path: string): string {
  const bare = path.split("#")[0].split("?")[0];
  if (!bare) return "/";
  if (bare.length > 1 && bare.endsWith("/")) return bare.slice(0, -1);
  return bare;
}

/** A page rule's address as host and path; null when it is not an http(s) address. */
function splitPage(url: string): { host: string; path: string } | null {
  const match = /^https?:\/\/([^/?#]*)([^?#]*)/i.exec(url);
  if (match === null) return null;
  const netloc = match[1];
  const at = netloc.lastIndexOf("@");
  return { host: at >= 0 ? netloc.slice(at + 1) : netloc, path: match[2] };
}

/** Whether a page at `host` and `path` is one `page` covers: exact, or the path and below. */
export function matchesPage(host: string, path: string, page: VisualPage): boolean {
  const rule = splitPage(page.url);
  if (rule === null || normalizeHost(rule.host) !== normalizeHost(host)) return false;
  const wanted = normalizePath(rule.path);
  const actual = normalizePath(path);
  if (page.match === "exact") return actual === wanted;
  return actual === wanted || wanted === "/" || actual.startsWith(`${wanted}/`);
}

/** The host of a message's origin (`https://shop.example.com:8443` → `shop.example.com:8443`), or null. */
export function hostOfOrigin(origin: string): string | null {
  const match = /^https?:\/\/([^/?#]+)$/i.exec(origin);
  return match === null ? null : match[1];
}

/** Whether the page the preview ran on is one of the experiment's pages; null when it cannot be told. */
export function onExperimentPage(origin: string, path: string, pages: VisualPage[]): boolean | null {
  const host = hostOfOrigin(origin);
  if (host === null) return null;
  return pages.some((page) => matchesPage(host, path, page));
}

// --- contrast ---------------------------------------------------------------------

/** An opaque colour as [r, g, b] (0-255), from #rgb, #rrggbb, rgb() or rgba() with alpha 1; else null. */
export function parseColour(value: string): [number, number, number] | null {
  const text = value.trim().toLowerCase();
  let match = /^#([0-9a-f])([0-9a-f])([0-9a-f])$/.exec(text);
  if (match) return [match[1], match[2], match[3]].map((h) => parseInt(h + h, 16)) as [number, number, number];
  match = /^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/.exec(text);
  if (match) return [match[1], match[2], match[3]].map((h) => parseInt(h, 16)) as [number, number, number];
  match = /^rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*(?:,\s*([\d.]+)\s*)?\)$/.exec(text);
  if (match) {
    if (match[4] !== undefined && Number(match[4]) !== 1) return null;
    const rgb = [match[1], match[2], match[3]].map(Number);
    return rgb.every((n) => n <= 255) ? (rgb as [number, number, number]) : null;
  }
  return null;
}

/** WCAG 2.x relative luminance. */
export function luminance([r, g, b]: [number, number, number]): number {
  const channel = (c: number) => {
    const s = c / 255;
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b);
}

/** WCAG 2.x contrast ratio of two colours, 1 to 21. */
export function contrastRatio(a: [number, number, number], b: [number, number, number]): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

/** Text needs this much contrast against its background (WCAG 2.1 AA, normal text). */
export const MIN_CONTRAST = 4.5;

/**
 * The contrast check for a chosen text colour: the ratio when it is below
 * 4.5:1, `unknown` when the background is transparent or not a plain
 * colour, or null when there is nothing to say.
 */
export function contrastProblem(colour: string, background: string): { ratio: number } | "unknown" | null {
  const text = parseColour(colour);
  if (text === null) return null;
  const behind = parseColour(background);
  if (behind === null) return "unknown";
  const ratio = contrastRatio(text, behind);
  return ratio < MIN_CONTRAST ? { ratio } : null;
}
