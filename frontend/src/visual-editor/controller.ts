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
 *   `navigated` fill the panel. A pick is only shown; nothing is saved.
 */
import { claimFrom, pageMessage, sendToPage, type MessageTarget, type PageMessage } from "./messages";
import { panelClient, type ClientAnswer, type EditorSession, type PanelClient } from "./panelClient";
import { EDITOR_CLOSED_TEXT, NO_ANSWER_TEXT, UNREACHABLE_TEXT } from "./texts";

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
      /** The pick the user chose with "Use this click"; nothing is saved. */
      chosen: PickedElement | null;
    }
  | { phase: "closed"; text: string };

/** What the panel runs in: its own window and document, its parent and top, and fetch. */
export interface PanelEnv {
  self: EventTarget;
  doc: EventTarget & { readonly visibilityState: string };
  parent: MessageTarget | null;
  top: unknown;
  fetch: (input: string, init: RequestInit) => Promise<Response>;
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
  /** Keeps the pick as the chosen click (in the panel only). */
  useClick(): void;
  /** Closes the editor: the page takes the panel off. */
  closeEditor(): void;
}

/** The browser's: the panel page's window. */
export function browserEnv(): PanelEnv {
  return {
    self: window,
    doc: document,
    parent: window.parent,
    top: window.top,
    fetch: (input, init) => window.fetch(input, init),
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

function createController(env: PanelEnv, client: PanelClient): PanelController {
  const listeners = new Set<(state: PanelState) => void>();
  let state: PanelState = { phase: "waiting" };
  let exchangeStarted = false;
  let session: Session | null = null;
  let reading = false;

  const set = (next: PanelState): void => {
    state = next;
    listeners.forEach((listener) => listener(state));
  };
  const close = (text: string): void => {
    session = null;
    set({ phase: "closed", text });
  };

  const parent = env.parent;
  const framed = parent !== null && (parent as unknown) !== env.self;

  /** Posts one of the panel's messages to the page that opened the session. */
  const toPage = (type: "mode" | "highlight" | "outline" | "close", payload: Record<string, unknown> = {}): void => {
    if (parent !== null && session !== null) sendToPage(parent, session.pageOrigin, type, payload);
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
    set({
      phase: "open",
      experiment: { id: opened.experiment.id, name: opened.experiment.name },
      notice: null,
      picking: false,
      picked: null,
      fromOutline: false,
      outline: null,
      chosen: null,
    });
    if (parent !== null) sendToPage(parent, pageOrigin, "ready");
  };

  const onPageMessage = (message: PageMessage): void => {
    if (state.phase !== "open") return;
    if (message.type === "picked") {
      const picked = pickedFrom(message.data);
      if (picked !== null) set({ ...state, picking: false, picked, fromOutline: false, chosen: null });
    } else if (message.type === "navigated") {
      set({ ...state, picked: null, outline: null, chosen: null });
    } else if (message.type === "outline_result") {
      const items = Array.isArray(message.data.items) ? message.data.items.slice(0, MAX_OUTLINE) : [];
      set({ ...state, outline: items.map(pickedFrom).filter((item): item is PickedElement => item !== null) });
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
    if (message !== null) onPageMessage(message);
  };

  const apply = (answer: ClientAnswer): void => {
    if (state.phase !== "open" || session === null) return;
    if (answer.kind === "closed") return close(answer.detail);
    if (answer.kind === "failed") return set({ ...state, notice: NO_ANSWER_TEXT });
    session = { ...session, siteOrigins: answer.session.site_origins, expiresAt: answer.session.expires_at };
    set({ ...state, experiment: { id: answer.session.experiment.id, name: answer.session.experiment.name }, notice: null });
  };

  const readAgain = async (): Promise<void> => {
    if (reading || state.phase !== "open") return;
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
      set({ ...state, picking: true, picked: null, fromOutline: false, chosen: null });
    },
    stopPicking() {
      if (state.phase !== "open") return;
      toPage("mode", { mode: "interact" });
      set({ ...state, picking: false });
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
      set({ ...state, picking: false, picked: item, fromOutline: true, chosen: null });
    },
    useClick() {
      if (state.phase !== "open" || state.picked === null) return;
      set({ ...state, chosen: state.picked });
    },
    closeEditor() {
      if (state.phase !== "open") return;
      toPage("close");
      close(EDITOR_CLOSED_TEXT);
    },
  };
}
