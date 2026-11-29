/**
 * The visual editor panel's sign-in and its side of the page-panel messages
 * (#1545). One controller per page load: React may run the panel's effect
 * twice, and both runs get the same controller, so the claim is exchanged at
 * most once.
 *
 * - On start, inside a page, the panel says hello to its parent (to any
 *   origin: it carries nothing, and the panel does not know the page's origin
 *   before the exchange).
 * - It accepts one claim message, from its parent, and only when its parent
 *   is the top window. It then sends one exchange with that message's origin.
 * - After a 201 it keeps the session in memory and posts `ready` to that
 *   origin; it then accepts messages only from its parent on one of the
 *   session's sites, and they only fill the panel. A refusal shows the API's
 *   `detail`.
 * - When the panel's tab comes back into view or the panel takes focus, it
 *   reads the session once (twice after a server error), so it learns that the
 *   editor closed on its next call; nothing polls.
 * - Picking: the panel's controls post `mode`, `highlight`, `outline` and
 *   `close` to the page; the page's `picked`, `outline_result` and
 *   `navigated` fill the panel.
 * - Page changes: each variant's list of changes, kept in memory with its
 *   undo history. After every edit, undo, redo, variant switch and change of
 *   page address the panel posts `preview` with the chosen variant's whole
 *   list; the page's `applied` only fills the panel (what each change came
 *   to, and whether the page is one of the experiment's pages).
 * - Saving: `save(event)` is the only write. It runs only for a click on the
 *   panel's Save button (`PanelEnv.trustedClick`) and sends one PUT of the
 *   chosen variant's whole list; the answer's variants, with their new ids,
 *   replace the panel's. A refusal shows the API's `detail`; after a 400,
 *   401, 403 or 404 the panel turns read-only and sends nothing more.
 * - The session's end: two minutes before `expires_at` the panel says so,
 *   once. When the API answers that the session has ended, unsaved changes
 *   stay on screen, read-only.
 * - The design steps (Who can join, Split, Metrics): each step's form is kept
 *   here, in memory, until it is saved. `save(event, step)` saves one step's
 *   part of the design, with the design's version, as one PATCH, under the
 *   same rule as page changes: only for a click on that step's Save button.
 *   The answer's version (and, after a split, the variants' new ids) is taken
 *   at once. A 409 shows the API's words with [Reload the editor], which
 *   reads the session again (a GET) and starts the forms from what it says.
 */
import type { TargetingRules } from "@/types/targeting";
import type { MetricType, VisualPage } from "@/types/experiments";
import {
  hostOfOrigin,
  matchesPage,
  readPages,
  readReport,
  readVariants,
  sameChanges,
  upsert,
  without,
  type Change,
  type PanelVariant,
  type PreviewReport,
} from "./changes";
import {
  audienceBody,
  audienceFrom,
  clickGoalPage,
  metricsBody,
  metricsFrom,
  readDesign,
  splitBody,
  splitFrom,
  splitTotal,
  withMetric,
  withoutMetric,
  withRow,
  type Design,
  type DesignStep,
  type MetricsForm,
  type SplitForm,
  type Step,
} from "./design";
import { claimFrom, pageMessage, sendToPage, type MessageTarget, type PageMessage } from "./messages";
import {
  panelClient,
  type ClientAnswer,
  type EditorGroup,
  type EditorSegment,
  type EditorSession,
  type ListAnswer,
  type PanelClient,
  type SaveAnswer,
} from "./panelClient";
import { clickMetricName, EDITOR_CLOSED_TEXT, NO_ANSWER_TEXT, pageMetricName, UNREACHABLE_TEXT, describePick } from "./texts";

/** An element picked on the page, as the page reports it (`picked`, or an outline item). */
export interface PickedElement {
  selector: string;
  matches: number;
  tag: string;
  text: string;
  text_only: boolean;
  attributes: Record<string, string>;
  styles: Record<string, string>;
  in_picture: boolean;
  [key: string]: unknown;
}

export type PanelState =
  | { phase: "waiting" }
  | { phase: "nested" }
  | { phase: "opening" }
  | {
      phase: "open";
      experiment: { id: string; name: string };
      notice: string | null;
      /** The page is in pick mode. */
      picking: boolean;
      picked: PickedElement | null;
      /** The pick came from the page outline, so focus moves to its first control. */
      fromOutline: boolean;
      /** The page outline's items, once the page has sent them. */
      outline: PickedElement[] | null;
      /** The Metrics step's pick (`picked` is the Page changes step's). */
      goalPick: PickedElement | null;
      /** The goal pick came from the page outline, so focus moves to [Use this click]. */
      goalFromOutline: boolean;
      /** The pick the user chose with "Use this click", now a metric in the Metrics step; nothing is saved. */
      chosen: PickedElement | null;
      /** The experiment's variants as last saved (their ids change with each save). */
      variants: PanelVariant[];
      /** The experiment's pages. */
      pages: VisualPage[];
      /** The variant being changed, by id; null for none. */
      selected: string | null;
      /** Each variant's list of changes as edited, by id; in memory only. */
      drafts: Record<string, Change[]>;
      /** Each variant's undo and redo history, by id. */
      past: Record<string, Change[][]>;
      future: Record<string, Change[][]>;
      /** The change whose element is being picked again, by its index in the list. */
      repick: number | null;
      saving: boolean;
      /** The last save got no answer the panel can read. */
      saveFailed: boolean;
      /** The API's words for the last refused save, while the panel stays editable. */
      error: string | null;
      /** Read-only, with the words that say why; nothing more is sent. */
      readOnly: string | null;
      /** What the page made of the last preview, and the origin of the page that ran it. */
      report: (PreviewReport & { origin: string }) | null;
      /** [See it as a visitor] is on. */
      visitor: boolean;
      /** The two-minute warning is showing. */
      ending: boolean;
      /** The step shown. */
      step: Step;
      /** The draft's design as last saved or read. */
      design: Design;
      /** Who can join as edited, in the rule builder's form; in memory only. */
      audience: TargetingRules;
      /** The segments Who can join may use, once read. */
      segments: Loaded<EditorSegment>;
      /** The split as edited; in memory only. */
      split: SplitForm;
      /** The exclusion groups Split may use, once read. */
      groups: Loaded<EditorGroup>;
      /** The metrics and goals as edited; in memory only. */
      metrics: MetricsForm;
      /** Each variant's last preview report, by the variant's name. */
      reports: Record<string, PreviewReport>;
      /** The design step being saved, if any. */
      designSaving: DesignStep | null;
      /** The design step whose last save got no answer the panel can read. */
      designFailed: DesignStep | null;
      /** The API's words for a design step's last refused save, while the panel stays editable. */
      designError: { step: DesignStep; text: string } | null;
      /** The API's words for a save refused because the design changed elsewhere; design saves wait for Reload. */
      conflict: string | null;
    }
  | { phase: "closed"; text: string };

/** A list the panel reads from the session: not yet, on its way, read, or not read (with the API's words, if any). */
export interface Loaded<T> {
  state: "idle" | "loading" | "ready" | "error";
  items: T[];
  detail: string | null;
}

const NOT_READ: Loaded<never> = { state: "idle", items: [], detail: null };

/** What the panel runs in: its own window and document, its parent and top, and fetch. */
export interface PanelEnv {
  self: EventTarget;
  doc: EventTarget & { readonly visibilityState: string };
  parent: MessageTarget | null;
  top: unknown;
  fetch: (input: string, init: RequestInit) => Promise<Response>;
  /**
   * Whether `event` is a click the browser made on this panel page's Save
   * button. Without it, nothing is ever saved.
   */
  trustedClick?: (event: Event) => boolean;
}

export interface PanelController {
  state(): PanelState;
  subscribe(listener: (state: PanelState) => void): () => void;
  /** Puts the page in pick mode. */
  pick(): void;
  stopPicking(): void;
  /** Asks the page for its outline. */
  showOutline(): void;
  /** Outlines the element on the page, or none for null. */
  highlight(selector: string | null): void;
  /** Takes an outline item as the pick. */
  choose(item: PickedElement): void;
  /** In the Metrics step, makes the pick a click goal with its metric (in the panel only; nothing is saved). */
  useClick(): void;
  /** Closes the editor: the page takes the panel off. */
  closeEditor(): void;
  /** Chooses the variant to change. */
  selectVariant(id: string): void;
  /** Puts each change in the chosen variant's list, in place of the one for the same element and operation. */
  edit(changes: Change[], options?: { coalesce?: string }): void;
  /** Takes the change with this key out of the chosen variant's list. */
  remove(key: string): void;
  undo(): void;
  redo(): void;
  /** Picks the element of the change at `index` again. */
  pickAgain(index: number): void;
  /** [See it as a visitor]: the page stops picking and shows the variant without outlines. */
  seeAsVisitor(on: boolean): void;
  /**
   * Saves the chosen variant's list, or with `step` that design step's part:
   * only for a click on that step's Save button.
   */
  save(event: Event, step?: "changes" | DesignStep): void;
  /** Shows a step. */
  goTo(step: Step): void;
  /** Who can join as edited. */
  setAudience(rules: TargetingRules): void;
  /** Reads the segments Who can join may use, unless they are read or on their way. */
  loadSegments(): void;
  /** A variant's share as typed, by the variant's name. */
  setShare(name: string, text: string): void;
  /** The exclusion group, by id; null for none. */
  setGroup(id: string | null): void;
  /** Reads the exclusion groups Split may use, unless they are read or on their way. */
  loadGroups(): void;
  /** A metric's name or type, by its place in the list. */
  editMetric(index: number, change: { name?: string; metric_type?: MetricType }): void;
  removeMetric(index: number): void;
  /** Adds a page-view goal with its metric. */
  addPageGoal(page: VisualPage): void;
  /** Adds a metric on an event the site already sends. */
  addEventMetric(eventName: string): void;
  /** [Reload the editor]: reads the session again and starts the design steps from what it says. */
  reload(): void;
}

/** The browser's: the panel page's window. */
export function browserEnv(): PanelEnv {
  return {
    self: window,
    doc: document,
    parent: window.parent,
    top: window.top,
    fetch: (input, init) => window.fetch(input, init),
    trustedClick: (event) => event.isTrusted && event.type === "click" && (event as MouseEvent).view === window,
  };
}

const controllers = new WeakMap<object, PanelController>();

/** The page load's controller, started on the first call. */
export function startPanel(env: PanelEnv): PanelController {
  const existing = controllers.get(env.self);
  if (existing !== undefined) return existing;
  const controller = createController(env, panelClient(env.self, env.fetch));
  controllers.set(env.self, controller);
  return controller;
}

const MAX_SELECTOR = 2000;
/** The two-minute warning comes this long before the session's end. */
export const WARNING_MS = 2 * 60 * 1000;
/** The longest delay setTimeout keeps. */
const MAX_TIMER_MS = 2147483647;
/** Undo keeps at most this many steps per variant. */
const MAX_HISTORY = 100;
/** Statuses after which a save turns the panel read-only. */
const READ_ONLY_STATUSES = new Set([400, 401, 403, 404]);
const MAX_TEXT = 500;
const MAX_ENTRIES = 32;
const MAX_OUTLINE = 200;

function stringMap(value: unknown): value is Record<string, string> {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return false;
  const entries = Object.entries(value);
  return entries.length <= MAX_ENTRIES && entries.every(([, item]) => typeof item === "string" && item.length <= MAX_TEXT);
}

/** `data` when it describes a picked element as the page reports one, else null. */
export function pickedFrom(data: unknown): PickedElement | null {
  if (typeof data !== "object" || data === null || Array.isArray(data)) return null;
  const pick = data as Record<string, unknown>;
  if (typeof pick.selector !== "string" || pick.selector.length === 0 || pick.selector.length > MAX_SELECTOR) return null;
  if (typeof pick.matches !== "number" || !Number.isInteger(pick.matches) || pick.matches < 0) return null;
  if (typeof pick.tag !== "string" || !/^[a-z][a-z0-9-]{0,63}$/.test(pick.tag)) return null;
  if (typeof pick.text !== "string" || pick.text.length > MAX_TEXT) return null;
  if (typeof pick.text_only !== "boolean" || typeof pick.in_picture !== "boolean") return null;
  if (!stringMap(pick.attributes) || !stringMap(pick.styles)) return null;
  return pick as PickedElement;
}

interface Session {
  pageOrigin: string;
  siteOrigins: string[];
  expiresAt: string;
  experiment: EditorSession["experiment"];
}


type Open = Extract<PanelState, { phase: "open" }>;

/** Whether the design steps' forms may change now: not read-only, not saving, no save refused for a changed design. */
function designEditable(open: Open): boolean {
  return open.readOnly === null && open.designSaving === null && open.conflict === null;
}

/** A list read's answer as the panel keeps it. */
function loaded<T>(answer: ListAnswer<T>): Loaded<T> {
  if (answer.kind === "ok") return { state: "ready", items: answer.items, detail: null };
  return { state: "error", items: [], detail: answer.kind === "refused" ? answer.detail : null };
}

/** The panel's variants and their lists, keyed by the ids of `variants`, carried over by name from `before`. */
function carryOver(
  variants: PanelVariant[],
  before: Open | null,
): Pick<Open, "drafts" | "past" | "future" | "selected"> {
  const byName = (id: string | null): string | undefined => before?.variants.find((v) => v.id === id)?.name;
  const oldId = (name: string): string | undefined => before?.variants.find((v) => v.name === name)?.id;
  const drafts: Record<string, Change[]> = {};
  const past: Record<string, Change[][]> = {};
  const future: Record<string, Change[][]> = {};
  for (const variant of variants) {
    const previous = oldId(variant.name);
    drafts[variant.id] = previous !== undefined && before ? (before.drafts[previous] ?? variant.changes) : variant.changes;
    past[variant.id] = previous !== undefined && before ? (before.past[previous] ?? []) : [];
    future[variant.id] = previous !== undefined && before ? (before.future[previous] ?? []) : [];
  }
  const selectedName = byName(before?.selected ?? null);
  const kept = variants.find((v) => v.name === selectedName);
  const first = variants.find((v) => !v.isControl);
  return { drafts, past, future, selected: kept ? kept.id : (first?.id ?? null) };
}

function createController(env: PanelEnv, client: PanelClient): PanelController {
  const listeners = new Set<(state: PanelState) => void>();
  let state: PanelState = { phase: "waiting" };
  let exchangeStarted = false;
  let session: Session | null = null;
  let reading = false;
  const timers: ReturnType<typeof setTimeout>[] = [];
  const trusted = env.trustedClick ?? (() => false);

  const set = (next: PanelState): void => {
    state = next;
    listeners.forEach((listener) => listener(state));
  };
  const clearTimers = (): void => {
    for (const timer of timers.splice(0)) clearTimeout(timer);
  };
  const close = (text: string): void => {
    session = null;
    clearTimers();
    set({ phase: "closed", text });
  };

  const parent = env.parent;
  const framed = parent !== null && (parent as unknown) !== env.self;

  /** Posts one of the panel's messages to the page that opened the session. */
  const toPage = (
    type: "mode" | "highlight" | "outline" | "close" | "preview",
    payload: Record<string, unknown> = {},
  ): void => {
    if (parent !== null && session !== null) sendToPage(parent, session.pageOrigin, type, payload);
  };

  /** The chosen variant's list as edited; [] on the control or with none chosen. */
  const shown = (open: Open): Change[] => {
    const variant = open.variants.find((v) => v.id === open.selected);
    if (!variant || variant.isControl) return [];
    return open.drafts[variant.id] ?? [];
  };

  /** Asks the page to show the chosen variant's list. */
  const preview = (open: Open): void => {
    toPage("preview", { changes: shown(open) });
  };

  /** Whether any variant's list differs from what was last saved. */
  const dirty = (open: Open): boolean =>
    open.variants.some((v) => !v.isControl && !sameChanges(open.drafts[v.id] ?? v.changes, v.changes));

  /** Read-only from now: the words say why; nothing is sent after this. */
  const readOnly = (open: Open, text: string): void => {
    set({ ...open, readOnly: text, saving: false, picking: false, repick: null });
  };

  /**
   * The two-minute warning, once. A session whose end has already passed by
   * this browser's clock gets none: the clock may be wrong, and the API's next
   * answer says whether the session has ended.
   */
  const startClock = (expiresAt: string): void => {
    const end = Date.parse(expiresAt);
    const now = Date.now();
    // setTimeout runs at once for a delay past 2^31 - 1 ms: a session that far off gets no warning.
    if (Number.isNaN(end) || end <= now || end - WARNING_MS - now > MAX_TIMER_MS) return;
    timers.push(
      setTimeout(
        () => {
          if (state.phase === "open" && state.readOnly === null) set({ ...state, ending: true });
        },
        Math.max(0, end - WARNING_MS - now),
      ),
    );
  };

  const onOpened = (pageOrigin: string, answer: ClientAnswer): void => {
    if (answer.kind === "closed") return close(answer.detail);
    if (answer.kind === "failed") return close(UNREACHABLE_TEXT);
    const opened = answer.session;
    session = {
      pageOrigin,
      siteOrigins: opened.site_origins,
      expiresAt: opened.expires_at,
      experiment: opened.experiment,
    };
    const variants = readVariants(opened.experiment);
    const design = readDesign(opened.experiment);
    const open: Open = {
      phase: "open",
      experiment: { id: opened.experiment.id, name: opened.experiment.name },
      notice: null,
      picking: false,
      picked: null,
      fromOutline: false,
      outline: null,
      goalPick: null,
      goalFromOutline: false,
      chosen: null,
      variants,
      pages: readPages(opened.experiment),
      ...carryOver(variants, null),
      repick: null,
      saving: false,
      saveFailed: false,
      error: null,
      readOnly: null,
      report: null,
      visitor: false,
      ending: false,
      step: "changes",
      design,
      audience: audienceFrom(design.targeting),
      segments: NOT_READ,
      split: splitFrom(variants, design),
      groups: NOT_READ,
      metrics: metricsFrom(design),
      reports: {},
      designSaving: null,
      designFailed: null,
      designError: null,
      conflict: null,
    };
    set(open);
    if (parent !== null) sendToPage(parent, pageOrigin, "ready");
    preview(open);
    startClock(opened.expires_at);
  };

  /** Replaces the change being picked again with the new pick's element. */
  const repicked = (open: Open, picked: PickedElement): Open => {
    const list = shown(open);
    const index = open.repick;
    if (index === null || index >= list.length || picked.matches !== 1 || open.selected === null) {
      return { ...open, repick: null };
    }
    const next = list.map((change, i) => (i === index ? { ...change, selector: picked.selector } : change));
    return record(open, next, null);
  };

  /** `open` with the chosen variant's list set to `next`, the old one kept for undo. */
  const record = (open: Open, next: Change[], coalesce: string | null): Open => {
    const id = open.selected as string;
    const current = open.drafts[id] ?? [];
    const past = coalesce !== null && lastCoalesce === coalesce ? open.past[id] ?? [] : [...(open.past[id] ?? []), current].slice(-MAX_HISTORY);
    lastCoalesce = coalesce;
    return {
      ...open,
      drafts: { ...open.drafts, [id]: next },
      past: { ...open.past, [id]: past },
      future: { ...open.future, [id]: [] },
      repick: null,
      saveFailed: false,
      error: null,
    };
  };
  let lastCoalesce: string | null = null;

  const onPageMessage = (message: PageMessage, origin: string): void => {
    if (state.phase !== "open") return;
    if (message.type === "picked") {
      const picked = pickedFrom(message.data);
      if (picked === null) return;
      if (state.repick !== null && state.readOnly === null) {
        const next = repicked({ ...state, picking: false, picked, fromOutline: false, chosen: null }, picked);
        set(next);
        preview(next);
        return;
      }
      // A pick fills the step that is shown: the Metrics step's goal, or the page changes' element.
      if (state.step === "metrics") return set({ ...state, picking: false, goalPick: picked, goalFromOutline: false, chosen: null });
      set({ ...state, picking: false, picked, fromOutline: false, chosen: null });
    } else if (message.type === "navigated") {
      set({ ...state, picked: null, goalPick: null, outline: null, chosen: null, report: null, repick: null });
      if (state.phase === "open") preview(state);
    } else if (message.type === "outline_result") {
      const items = Array.isArray(message.data.items) ? message.data.items.slice(0, MAX_OUTLINE) : [];
      set({ ...state, outline: items.map(pickedFrom).filter((item): item is PickedElement => item !== null) });
    } else if (message.type === "applied") {
      const report = readReport(message.data.report);
      if (report === null) return;
      const open: Open = state;
      const name = open.variants.find((variant) => variant.id === open.selected)?.name;
      set({ ...open, report: { ...report, origin }, reports: name === undefined ? open.reports : { ...open.reports, [name]: report } });
    }
  };

  const onMessage = (event: Event): void => {
    const { data, origin, source } = event as MessageEvent;
    if (parent === null || source !== parent) return;
    if (!exchangeStarted) {
      const claim = claimFrom(data);
      if (claim === null) return;
      exchangeStarted = true;
      set({ phase: "opening" });
      void client.exchange(claim, origin).then((answer) => onOpened(origin, answer));
      return;
    }
    if (session === null || !session.siteOrigins.includes(origin)) return;
    const message = pageMessage(data);
    if (message !== null) onPageMessage(message, origin);
  };

  const apply = (answer: ClientAnswer): void => {
    if (state.phase !== "open" || session === null) return;
    if (answer.kind === "closed") {
      // Unsaved changes stay on screen, read-only, so they can be copied.
      if (dirty(state)) return readOnly(state, answer.detail);
      return close(answer.detail);
    }
    if (answer.kind === "failed") return set({ ...state, notice: NO_ANSWER_TEXT });
    session = { ...session, siteOrigins: answer.session.site_origins, expiresAt: answer.session.expires_at };
    set({ ...state, experiment: { id: answer.session.experiment.id, name: answer.session.experiment.name }, notice: null });
  };

  const readAgain = async (): Promise<void> => {
    if (reading || state.phase !== "open" || state.readOnly !== null) return;
    reading = true;
    try {
      let answer = await client.readSession();
      // A server error is passing: one more read, then show what that one says.
      if (answer.kind === "failed") answer = await client.readSession();
      apply(answer);
    } finally {
      reading = false;
    }
  };

  const saved = (sent: Change[], answer: SaveAnswer): void => {
    if (state.phase !== "open") return;
    const open: Open = { ...state, saving: false };
    if (answer.kind === "ok") {
      const variants = readVariants(answer.session.experiment);
      const carried = carryOver(variants, open);
      // The saved variant's list is now what the server stored, unless it was edited while saving.
      const savedVariant = variants.find((v) => v.id === carried.selected);
      if (savedVariant && sameChanges(carried.drafts[savedVariant.id] ?? [], sent)) {
        carried.drafts[savedVariant.id] = savedVariant.changes;
      }
      if (session !== null) session = { ...session, experiment: answer.session.experiment };
      set({
        ...open,
        variants,
        pages: readPages(answer.session.experiment),
        ...carried,
        saveFailed: false,
        error: null,
        // The design's new version; the design steps' forms are kept as edited.
        design: readDesign(answer.session.experiment),
      });
      return;
    }
    if (answer.kind === "refused") {
      if (READ_ONLY_STATUSES.has(answer.status)) return readOnly(open, answer.detail);
      return set({ ...open, error: answer.detail, saveFailed: false });
    }
    set({ ...open, saveFailed: true, error: null });
  };

  /** The panel's state for a session experiment the API answered: its variants (carried over by name) and design. */
  const adopt = (open: Open, experiment: EditorSession["experiment"]): Open => {
    if (session !== null) session = { ...session, experiment };
    const variants = readVariants(experiment);
    return {
      ...open,
      experiment: { id: experiment.id, name: experiment.name },
      variants,
      pages: readPages(experiment),
      ...carryOver(variants, open),
      design: readDesign(experiment),
    };
  };

  /** One design step's part of the design, as the PATCH takes it; null when there is nothing to send. */
  const designPart = (open: Open, step: DesignStep): Record<string, unknown> | null => {
    if (step === "audience") return { targeting_rules: audienceBody(open.audience, open.design.targeting) };
    if (step === "split") {
      if (splitTotal(open.split, open.variants) !== 100) return null;
      return splitBody(open.split, open.variants, open.design);
    }
    return metricsBody(open.metrics);
  };

  /** The design steps' forms, started again from what is stored. */
  const freshForms = (open: Open): Pick<Open, "audience" | "split" | "metrics"> => ({
    audience: audienceFrom(open.design.targeting),
    split: splitFrom(open.variants, open.design),
    metrics: metricsFrom(open.design),
  });

  const designSaved = (step: DesignStep, answer: SaveAnswer): void => {
    if (state.phase !== "open") return;
    const open: Open = { ...state, designSaving: null };
    if (answer.kind === "ok") {
      const next = adopt(open, answer.session.experiment);
      // The saved step's form starts again from what was stored; the others are kept as edited.
      const fresh = freshForms(next);
      if (step === "audience") next.audience = fresh.audience;
      if (step === "split") next.split = fresh.split;
      if (step === "metrics") next.metrics = fresh.metrics;
      return set({ ...next, designFailed: null, designError: null });
    }
    if (answer.kind === "refused") {
      if (answer.status === 409) return set({ ...open, conflict: answer.detail, designFailed: null, designError: null });
      if (READ_ONLY_STATUSES.has(answer.status)) return readOnly(open, answer.detail);
      return set({ ...open, designError: { step, text: answer.detail }, designFailed: null });
    }
    set({ ...open, designFailed: step, designError: null });
  };

  if (framed && parent !== env.top) {
    // Not directly inside the page: nothing is sent and nothing is accepted.
    state = { phase: "nested" };
  } else if (framed && parent !== null) {
    env.self.addEventListener("message", onMessage);
    env.self.addEventListener("focus", () => void readAgain());
    env.doc.addEventListener("visibilitychange", () => {
      if (env.doc.visibilityState === "visible") void readAgain();
    });
    sendToPage(parent, "*", "hello");
  }

  /** The open state, when the chosen variant may be changed now. */
  const editable = (): Open | null => {
    if (state.phase !== "open" || state.readOnly !== null || state.saving) return null;
    const open: Open = state;
    const variant = open.variants.find((v) => v.id === open.selected);
    return variant && !variant.isControl ? open : null;
  };

  return {
    state: () => state,
    subscribe(listener) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    pick() {
      if (state.phase !== "open") return;
      toPage("mode", { mode: "pick" });
      if (state.step === "metrics") {
        return set({ ...state, picking: true, goalPick: null, goalFromOutline: false, chosen: null, repick: null, visitor: false });
      }
      set({ ...state, picking: true, picked: null, fromOutline: false, chosen: null, repick: null, visitor: false });
    },
    stopPicking() {
      if (state.phase !== "open") return;
      toPage("mode", { mode: "interact" });
      set({ ...state, picking: false, repick: null });
    },
    showOutline() {
      if (state.phase !== "open") return;
      toPage("outline");
    },
    highlight(selector) {
      if (state.phase !== "open") return;
      toPage("highlight", { selector });
    },
    choose(item) {
      if (state.phase !== "open") return;
      if (state.picking) toPage("mode", { mode: "interact" });
      toPage("highlight", { selector: item.selector });
      if (state.repick !== null && state.readOnly === null) {
        const next = repicked({ ...state, picking: false, picked: item, fromOutline: true, chosen: null }, item);
        set(next);
        preview(next);
        return;
      }
      if (state.step === "metrics") return set({ ...state, picking: false, goalPick: item, goalFromOutline: true, chosen: null });
      set({ ...state, picking: false, picked: item, fromOutline: true, chosen: null });
    },
    useClick() {
      if (state.phase !== "open" || state.goalPick === null || state.chosen === state.goalPick || !designEditable(state)) return;
      const pick = state.goalPick;
      // Counted on the experiment's page the last preview ran on, else its first page.
      const host = state.report === null ? null : hostOfOrigin(state.report.origin);
      const at = host === null || state.report === null ? null : { host, path: state.report.path, matches: (page: VisualPage) => matchesPage(host, (state as Open).report?.path ?? "", page) };
      const page = clickGoalPage(state.pages, at);
      if (page === null || pick.matches !== 1) return;
      const metrics = withMetric(state.metrics, clickMetricName(describePick(pick)), { kind: "click", selector: pick.selector, page });
      // The pick stays shown, with [Pick again]; it is used once.
      set({ ...state, metrics, chosen: pick, designFailed: null, designError: null });
    },
    closeEditor() {
      if (state.phase !== "open") return;
      toPage("close");
      close(EDITOR_CLOSED_TEXT);
    },
    selectVariant(id) {
      if (state.phase !== "open" || !state.variants.some((v) => v.id === id) || state.selected === id) return;
      lastCoalesce = null;
      const next: Open = { ...state, selected: id, repick: null, error: null, saveFailed: false, report: null };
      set(next);
      preview(next);
    },
    edit(changes, options = {}) {
      const open = editable();
      if (open === null || changes.length === 0) return;
      const next = changes.reduce(upsert, shown(open));
      const recorded = record(open, next, options.coalesce ?? null);
      set(recorded);
      preview(recorded);
    },
    remove(key) {
      const open = editable();
      if (open === null) return;
      const recorded = record(open, without(shown(open), key), null);
      set(recorded);
      preview(recorded);
    },
    undo() {
      const open = editable();
      if (open === null) return;
      const id = open.selected as string;
      const past = open.past[id] ?? [];
      if (past.length === 0) return;
      lastCoalesce = null;
      const next: Open = {
        ...open,
        drafts: { ...open.drafts, [id]: past[past.length - 1] },
        past: { ...open.past, [id]: past.slice(0, -1) },
        future: { ...open.future, [id]: [shown(open), ...(open.future[id] ?? [])] },
        error: null,
        saveFailed: false,
      };
      set(next);
      preview(next);
    },
    redo() {
      const open = editable();
      if (open === null) return;
      const id = open.selected as string;
      const future = open.future[id] ?? [];
      if (future.length === 0) return;
      lastCoalesce = null;
      const next: Open = {
        ...open,
        drafts: { ...open.drafts, [id]: future[0] },
        past: { ...open.past, [id]: [...(open.past[id] ?? []), shown(open)] },
        future: { ...open.future, [id]: future.slice(1) },
        error: null,
        saveFailed: false,
      };
      set(next);
      preview(next);
    },
    pickAgain(index) {
      const open = editable();
      if (open === null || index < 0 || index >= shown(open).length) return;
      toPage("mode", { mode: "pick" });
      set({ ...open, picking: true, picked: null, fromOutline: false, chosen: null, repick: index, visitor: false });
    },
    seeAsVisitor(on) {
      if (state.phase !== "open") return;
      if (on) {
        toPage("mode", { mode: "interact" });
        toPage("highlight", { selector: null });
        set({ ...state, visitor: true, picking: false, repick: null });
        preview(state);
      } else {
        set({ ...state, visitor: false });
      }
    },
    save(event, step = "changes") {
      if (!trusted(event)) return;
      if (step !== "changes") {
        if (state.phase !== "open" || session === null) return;
        const open: Open = state;
        if (open.readOnly !== null || open.saving || open.designSaving !== null || open.conflict !== null) return;
        const part = designPart(open, step);
        if (part === null || open.design.etag === null) return;
        set({ ...open, designSaving: step, designFailed: null, designError: null });
        void client.saveDesign({ design_etag: open.design.etag, ...part }).then((answer) => designSaved(step, answer));
        return;
      }
      const open = editable();
      if (open === null || session === null || open.designSaving !== null) return;
      const id = open.selected as string;
      const sent = shown(open);
      lastCoalesce = null;
      set({ ...open, saving: true, saveFailed: false, error: null });
      void client.saveChanges(id, sent).then((answer) => saved(sent, answer));
    },
    goTo(step) {
      if (state.phase !== "open" || state.step === step) return;
      // A pick in progress belongs to the step it started in.
      if (state.picking) toPage("mode", { mode: "interact" });
      set({ ...state, step, picking: false, repick: null });
    },
    setAudience(rules) {
      if (state.phase !== "open" || !designEditable(state)) return;
      set({ ...state, audience: rules, designFailed: null, designError: null });
    },
    setShare(name, text) {
      if (state.phase !== "open" || !designEditable(state)) return;
      set({ ...state, split: { ...state.split, shares: { ...state.split.shares, [name]: text } }, designFailed: null, designError: null });
    },
    setGroup(id) {
      if (state.phase !== "open" || !designEditable(state)) return;
      set({ ...state, split: { ...state.split, group: id }, designFailed: null, designError: null });
    },
    loadGroups() {
      if (state.phase !== "open" || state.groups.state === "loading" || state.groups.state === "ready") return;
      set({ ...state, groups: { state: "loading", items: [], detail: null } });
      void client.readGroups().then((answer) => {
        if (state.phase !== "open") return;
        set({ ...state, groups: loaded(answer) });
      });
    },
    editMetric(index, change) {
      if (state.phase !== "open" || !designEditable(state)) return;
      set({ ...state, metrics: withRow(state.metrics, index, change), designFailed: null, designError: null });
    },
    removeMetric(index) {
      if (state.phase !== "open" || !designEditable(state)) return;
      set({ ...state, metrics: withoutMetric(state.metrics, index), chosen: null, designFailed: null, designError: null });
    },
    addPageGoal(page) {
      if (state.phase !== "open" || !designEditable(state)) return;
      const metrics = withMetric(state.metrics, pageMetricName(page.url), { kind: "page_view", page });
      set({ ...state, metrics, designFailed: null, designError: null });
    },
    addEventMetric(eventName) {
      const name = eventName.trim();
      if (state.phase !== "open" || !designEditable(state) || name === "") return;
      set({ ...state, metrics: withMetric(state.metrics, name, null, name), designFailed: null, designError: null });
    },
    loadSegments() {
      if (state.phase !== "open" || state.segments.state === "loading" || state.segments.state === "ready") return;
      set({ ...state, segments: { state: "loading", items: [], detail: null } });
      void client.readSegments().then((answer) => {
        if (state.phase !== "open") return;
        if (answer.kind === "ok") return set({ ...state, segments: { state: "ready", items: answer.items, detail: null } });
        set({ ...state, segments: loaded(answer) });
      });
    },
    reload() {
      if (state.phase !== "open" || reading || state.saving || state.designSaving !== null) return;
      reading = true;
      void client
        .readSession()
        .then((answer) => {
          if (state.phase !== "open" || session === null) return;
          if (answer.kind !== "ok") return apply(answer);
          session = { ...session, siteOrigins: answer.session.site_origins, expiresAt: answer.session.expires_at };
          const next = adopt({ ...state, notice: null }, answer.session.experiment);
          set({
            ...next,
            ...freshForms(next),
            conflict: null,
            designError: null,
            designFailed: null,
          });
        })
        .finally(() => {
          reading = false;
        });
    },
  };
}
