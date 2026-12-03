import { BASE64URL_ALPHABET, base64url } from "./base64url";
import type { Captures } from "./captures";
import type { Config } from "./config";
import { KEYS } from "./keys";
import type { Send } from "./send";
import { EDITOR_GLOBAL } from "./editor-global";
import type { Picker } from "./picker";

/**
 * The visual editor's link: the page is opened with
 * `#controlvar-editor=<43 base64url characters>` (a one-time sign-in). Run
 * in the script's first synchronous run, before anything else but the
 * captures. Any other value after `#controlvar-editor=` is ignored.
 */
export const EDITOR_PREFIX = "#controlvar-editor=";
export const TICKET_LENGTH = 43;
export const CLAIM_PATH = "/api/v1/visual-editor/tickets/claim";
export const PANEL_PATH = "/visual-editor/panel";
export const HANDSHAKE_MS = 5000;
export const HANDSHAKE_MESSAGE =
  "The visual editor did not open: its panel did not answer within 5 seconds. " +
  "Your site's Content-Security-Policy may not allow it in a frame (frame-src).";
export const NO_EDITOR_ORIGIN =
  "Controlvar: this page was opened with a visual editor link, but the script tag has no data-editor-origin, so the editor stays closed.";

export interface EditorLinkEnv {
  window: Window & typeof globalThis;
  captures: Captures;
  config: Config;
  send: Send;
}

export interface EditorLink {
  /** The page was opened with the exact editor fragment. */
  opened: boolean;
}

/**
 * The link's value when *hash* is exactly `#controlvar-editor=` and 43
 * base64url characters, else null. Checked with string operations only.
 */
export function editorTicket(hash: string): string | null {
  if (hash.length !== EDITOR_PREFIX.length + TICKET_LENGTH) return null;
  if (hash.slice(0, EDITOR_PREFIX.length) !== EDITOR_PREFIX) return null;
  const ticket = hash.slice(EDITOR_PREFIX.length);
  for (let i = 0; i < ticket.length; i += 1) {
    if (BASE64URL_ALPHABET.indexOf(ticket.charAt(i)) < 0) return null;
  }
  return ticket;
}

function isHello(data: unknown): boolean {
  if (typeof data !== "object" || data === null) return false;
  const message = data as { cv?: unknown; type?: unknown };
  return message.cv === 1 && message.type === "hello";
}

/**
 * Whether *win* shows a document from another origin than the page's: true
 * only when reading its document throws. A read that returns, whatever it
 * returns, is the page's own origin.
 */
function onAnotherOrigin(win: Window): boolean {
  try {
    void win.document;
    return false;
  } catch {
    return true;
  }
}

function showHandshakeMessage(doc: Document): void {
  const box = doc.createElement("div");
  box.setAttribute("role", "alert");
  box.textContent = HANDSHAKE_MESSAGE;
  const style = box.style;
  style.setProperty("position", "fixed", "important");
  style.setProperty("left", "16px", "important");
  style.setProperty("bottom", "16px", "important");
  style.setProperty("max-width", "420px", "important");
  style.setProperty("padding", "12px 16px", "important");
  style.setProperty("background", "#fff", "important");
  style.setProperty("color", "#111", "important");
  style.setProperty("border", "1px solid #b00", "important");
  style.setProperty("font", "14px/1.4 system-ui, sans-serif", "important");
  style.setProperty("z-index", "2147483647", "important");
  style.setProperty("visibility", "visible", "important");
  doc.documentElement.appendChild(box);
}

/** Shown on the page when a tab that had the visual editor open loads a page without its link. */
export const RELOAD_CLOSED_MESSAGE =
  "Reloading or leaving the page closed the visual editor. Your saved changes are kept. " +
  "Open the editor again from the experiment's page in Controlvar.";

function showReloadMessage(doc: Document): void {
  const box = doc.createElement("div");
  box.setAttribute("role", "alert");
  box.textContent = RELOAD_CLOSED_MESSAGE;
  const style = box.style;
  style.setProperty("position", "fixed", "important");
  style.setProperty("left", "16px", "important");
  style.setProperty("bottom", "16px", "important");
  style.setProperty("max-width", "420px", "important");
  style.setProperty("padding", "12px 16px", "important");
  style.setProperty("background", "#fff", "important");
  style.setProperty("color", "#111", "important");
  style.setProperty("border", "1px solid #555", "important");
  style.setProperty("font", "14px/1.4 system-ui, sans-serif", "important");
  style.setProperty("z-index", "2147483647", "important");
  style.setProperty("visibility", "visible", "important");
  doc.documentElement.appendChild(box);
}

/**
 * For a page view without the editor's link: when this tab had the visual
 * editor open (a reload, or a link followed in the same tab), the editor
 * stays closed. Removes the tab's editor key and shows the message once, so
 * the next page in the tab shows nothing. True when it did.
 */
export function closeEditorAfterReload(win: Window & typeof globalThis): boolean {
  try {
    const storage = win.sessionStorage;
    if (storage.getItem(KEYS.editorOpen) === null) return false;
    storage.removeItem(KEYS.editorOpen);
  } catch {
    // Storage can be off: then the key was never written either.
    return false;
  }
  showReloadMessage(win.document);
  return true;
}

/** The page's side of the visual editor once its panel is open. */
export interface EditorPage {
  /** One message from the panel, already checked to come from it. */
  receive(data: unknown): void;
}

/** How many of the panel's messages wait for the picker's file, at most. */
export const EDITOR_WAITING = 16;

/**
 * The panel's `ready` loads the picker from `scriptUrl` (beside this script,
 * config.ts), once; its `mode`, `highlight`, `outline` and `preview` go to the
 * picker, and wait for it while its file loads; its `close` takes the frame
 * and the picker off the page and removes the tab's editor key, so the next
 * page in the tab shows no closed message. Anything else is ignored. The
 * picker answers through `post`, and previews with `captures`.
 */
export function editorPage(
  win: Window & typeof globalThis,
  scriptUrl: string | null,
  frame: HTMLIFrameElement,
  captures: Captures,
  post: (message: unknown) => undefined,
): EditorPage {
  const doc = win.document;
  let picker: Picker | null = null;
  let loading = false;
  let closed = false;
  const waiting: unknown[] = [];
  const owns = (element: Element): boolean => element === frame;

  const load = (): void => {
    if (loading || scriptUrl === null) return;
    loading = true;
    const script = doc.createElement("script");
    script.onload = (): void => {
      const host = win as unknown as Record<string, unknown>;
      const create = host[EDITOR_GLOBAL];
      delete host[EDITOR_GLOBAL];
      if (closed || typeof create !== "function") return;
      try {
        picker = (create as (w: Window & typeof globalThis, p: typeof post, o: typeof owns, c: Captures) => Picker)(
          win,
          post,
          owns,
          captures,
        );
        for (const data of waiting.splice(0)) picker.receive(data);
      } catch {
        // The page keeps working without the picker.
      }
    };
    script.setAttribute("src", scriptUrl);
    doc.documentElement.appendChild(script);
  };

  const close = (): void => {
    closed = true;
    waiting.length = 0;
    if (picker !== null) picker.destroy();
    picker = null;
    if (frame.parentNode !== null) frame.parentNode.removeChild(frame);
    try {
      win.sessionStorage.removeItem(KEYS.editorOpen);
    } catch {
      // Storage can be off: then the key was never written either.
    }
  };

  return {
    receive(data) {
      if (closed || typeof data !== "object" || data === null) return;
      const message = data as { cv?: unknown; type?: unknown };
      if (message.cv !== 1) return;
      if (message.type === "ready") load();
      else if (message.type === "close") close();
      else if (
        message.type === "mode" ||
        message.type === "highlight" ||
        message.type === "outline" ||
        message.type === "preview"
      ) {
        if (picker !== null) picker.receive(data);
        else if (loading && waiting.length < EDITOR_WAITING) waiting.push(data);
      }
    },
  };
}

export function runEditorLink(env: EditorLinkEnv): EditorLink {
  const { window: win, captures, config, send } = env;
  const doc = win.document;
  let ticket = editorTicket(win.location.hash);
  if (ticket === null) return { opened: false };

  captures.replaceState(win.history.state, "", win.location.pathname + win.location.search);

  let claim: string | null = base64url(captures.getRandomValues(new Uint8Array(32)));
  const pending = send(CLAIM_PATH, { ticket, claim }, { editorLink: true });
  ticket = null;
  if (pending === null) {
    claim = null;
    return { opened: true };
  }

  const editorOrigin = config.editorOrigin;
  if (editorOrigin === null) {
    claim = null;
    pending.then(
      () => undefined,
      () => undefined,
    );
    win.console.warn(NO_EDITOR_ORIGIN);
    return { opened: true };
  }

  let settled = false;
  let helloSeen = false;

  // The panel's own request carries no Referer, whatever the page's policy.
  // Set before src, so the first navigation already has it.
  const frame = doc.createElement("iframe");
  frame.setAttribute("referrerpolicy", "no-referrer");
  frame.setAttribute("title", "Controlvar visual editor");
  frame.setAttribute("src", editorOrigin + PANEL_PATH);
  const style = frame.style;
  style.setProperty("position", "fixed", "important");
  style.setProperty("top", "0", "important");
  style.setProperty("right", "0", "important");
  style.setProperty("width", "380px", "important");
  style.setProperty("height", "100%", "important");
  style.setProperty("border", "0", "important");
  style.setProperty("z-index", "2147483647", "important");
  style.setProperty("visibility", "visible", "important");
  doc.documentElement.appendChild(frame);
  const panel = captures.contentWindow(frame);

  const handOver = (): undefined => {
    if (!settled || !helloSeen || claim === null || panel === null) return undefined;
    const message = { cv: 1, type: "claim", claim };
    claim = null;
    // Handed over only to a panel frame on another origin; otherwise dropped.
    if (!onAnotherOrigin(panel)) return undefined;
    panel.postMessage(message, editorOrigin);
    return undefined;
  };
  const onSettled = (): undefined => {
    settled = true;
    return handOver();
  };
  pending.then(onSettled, onSettled);

  captures.addEventListener("message", (event: MessageEvent): undefined => {
    // Only a message the browser delivered counts.
    if (event.isTrusted !== true) return undefined;
    if (helloSeen) return undefined;
    if (captures.messageSource(event) !== panel) return undefined;
    if (captures.messageOrigin(event) !== editorOrigin) return undefined;
    if (!isHello(captures.messageData(event))) return undefined;
    helloSeen = true;
    return handOver();
  });

  // The panel's later messages: only a message the browser delivered, from the panel, on the editor's origin.
  captures.addEventListener(
    "message",
    ((page: EditorPage) =>
      (event: MessageEvent): undefined => {
        if (event.isTrusted !== true) return undefined;
        if (captures.messageSource(event) !== panel) return undefined;
        if (captures.messageOrigin(event) !== editorOrigin) return undefined;
        page.receive(captures.messageData(event));
        return undefined;
      })(
      editorPage(win, config.editorScript, frame, captures, (message: unknown): undefined => {
        if (panel !== null) panel.postMessage(message, editorOrigin);
        return undefined;
      }),
    ),
  );

  try {
    win.sessionStorage.setItem(KEYS.editorOpen, "1");
  } catch {
    // Storage can be off (a private window, blocked site data): the editor still opens.
  }

  captures.setTimeout(() => {
    if (!helloSeen) showHandshakeMessage(doc);
  }, HANDSHAKE_MS);

  return { opened: true };
}
