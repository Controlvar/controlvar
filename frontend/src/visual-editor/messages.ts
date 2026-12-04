/**
 * The visual editor's page-panel messages (#1545): JSON objects
 * `{cv: 1, type, …}` of at most 256 KiB, posted between the panel and the
 * Controlvar script on the customer's page. Unknown types are ignored.
 *
 * tests/sdk-contract/visual-messages.json lists the same types and keys, and
 * which ones this version sends; src/tests/visual-editor/messages.test.ts pins
 * the two equal.
 */

export const MESSAGE_VERSION = 1;
export const MAX_MESSAGE_BYTES = 256 * 1024;

/** Panel to page: each type, with the keys it carries besides `cv` and `type`. */
export const PANEL_TO_PAGE = {
  hello: [],
  ready: [],
  mode: ["mode"],
  preview: ["changes"],
  highlight: ["selector"],
  outline: [],
  close: [],
} as const satisfies Record<string, readonly string[]>;

/** Page to panel: each type, with the keys it carries besides `cv` and `type`. */
export const PAGE_TO_PANEL = {
  claim: ["claim"],
  picked: ["selector", "matches", "tag", "text", "text_only", "attributes", "styles", "in_picture"],
  navigated: [],
  applied: ["report"],
  outline_result: ["items"],
} as const satisfies Record<string, readonly string[]>;

export type PanelToPageType = keyof typeof PANEL_TO_PAGE;
export type PageToPanelType = keyof typeof PAGE_TO_PANEL;

/** The panel-to-page types this version of the panel sends. */
export const PANEL_SENDS: readonly PanelToPageType[] = ["hello", "ready", "mode", "preview", "highlight", "outline", "close"];

/** What the panel posts to: its parent window. */
export interface MessageTarget {
  postMessage(message: unknown, targetOrigin: string): void;
}

/** A page-to-panel message the panel accepts, by type. */
export interface PageMessage {
  type: Exclude<PageToPanelType, "claim">;
  data: Record<string, unknown>;
}

const BASE64URL_43 = /^[A-Za-z0-9_-]{43}$/;

/** UTF-8 bytes of `text`. */
export function utf8Bytes(text: string): number {
  let bytes = 0;
  for (let i = 0; i < text.length; i += 1) {
    const code = text.charCodeAt(i);
    if (code < 0x80) bytes += 1;
    else if (code < 0x800) bytes += 2;
    else if (code >= 0xd800 && code <= 0xdbff && i + 1 < text.length) {
      const next = text.charCodeAt(i + 1);
      if (next >= 0xdc00 && next <= 0xdfff) {
        bytes += 4;
        i += 1;
      } else {
        bytes += 3;
      }
    } else bytes += 3;
  }
  return bytes;
}

/** The message's size as JSON, in UTF-8 bytes; Infinity when it is not JSON. */
export function messageBytes(message: unknown): number {
  try {
    const text = JSON.stringify(message);
    return typeof text === "string" ? utf8Bytes(text) : Infinity;
  } catch {
    return Infinity;
  }
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return false;
  const proto = Object.getPrototypeOf(value);
  return proto === Object.prototype || proto === null;
}

function sameKeys(data: Record<string, unknown>, expected: readonly string[]): boolean {
  const keys = Object.keys(data).sort();
  const want = [...expected].sort();
  return keys.length === want.length && keys.every((key, i) => key === want[i]);
}

/**
 * The claim when `data` is exactly `{cv: 1, type: "claim", claim: <43
 * base64url characters>}`, else null.
 */
export function claimFrom(data: unknown): string | null {
  if (!isPlainObject(data) || !sameKeys(data, ["cv", "type", "claim"])) return null;
  if (data.cv !== MESSAGE_VERSION || data.type !== "claim") return null;
  const claim = data.claim;
  return typeof claim === "string" && BASE64URL_43.test(claim) ? claim : null;
}

/**
 * A page-to-panel message other than the claim: a known type with only its
 * own keys, at most 256 KiB. Anything else is null and ignored.
 */
export function pageMessage(data: unknown): PageMessage | null {
  if (!isPlainObject(data) || data.cv !== MESSAGE_VERSION || typeof data.type !== "string") return null;
  const type = data.type;
  if (type === "claim" || !Object.prototype.hasOwnProperty.call(PAGE_TO_PANEL, type)) return null;
  const allowed: readonly string[] = PAGE_TO_PANEL[type as PageToPanelType];
  if (Object.keys(data).some((key) => key !== "cv" && key !== "type" && !allowed.includes(key))) return null;
  if (messageBytes(data) > MAX_MESSAGE_BYTES) return null;
  return { type: type as PageMessage["type"], data };
}

function isDevelopment(): boolean {
  return process.env.NODE_ENV !== "production";
}

/**
 * Post `{cv: 1, type, …payload}` to the page. Only the keys PANEL_TO_PAGE
 * lists for `type`, at most 256 KiB, and to an exact origin (`"*"` only for
 * `hello`, which carries nothing). Anything else throws in development and is
 * dropped in production. True when posted.
 */
export function sendToPage(
  target: MessageTarget,
  targetOrigin: string,
  type: PanelToPageType,
  payload: Record<string, unknown> = {},
): boolean {
  const allowed: readonly string[] | undefined = Object.prototype.hasOwnProperty.call(PANEL_TO_PAGE, type)
    ? PANEL_TO_PAGE[type]
    : undefined;
  const message = { ...payload, cv: MESSAGE_VERSION, type };
  let problem: string | null = null;
  if (allowed === undefined) problem = `unknown message type ${JSON.stringify(type)}`;
  else {
    const extra = Object.keys(payload).filter((key) => !allowed.includes(key));
    if (extra.length > 0) problem = `${type}: unexpected key ${extra.join(", ")}`;
    else if (targetOrigin === "*" && type !== "hello") problem = `${type}: posted to every origin`;
    else if (messageBytes(message) > MAX_MESSAGE_BYTES) problem = `${type}: over ${MAX_MESSAGE_BYTES} bytes`;
  }
  if (problem !== null) {
    if (isDevelopment()) throw new Error(`sendToPage: ${problem}`);
    return false;
  }
  target.postMessage(message, targetOrigin);
  return true;
}
