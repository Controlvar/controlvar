/**
 * The visual editor's picker (#1545): the edit-mode file the visual script
 * loads from beside itself once the editor's panel has opened on the page,
 * never on a visitor's page view (dist/controlvar-visual-editor.js, built from
 * editor-classic.ts; dist/editor.mjs for a site that bundles the script). It
 * acts only on the panel's messages, which the visual script passes on, and
 * answers through the function it is given:
 *
 * - `mode {mode: "pick"}`: the element under the pointer is outlined, and the
 *   next click picks it and does nothing else on the page; `mode {mode:
 *   "interact"}` stops. A pick answers `picked {…}` and ends picking.
 * - `highlight {selector}` outlines the element the selector matches; null
 *   clears it.
 * - `outline {}` answers `outline_result {items}`: the page's headings, links,
 *   buttons and images, each described as a pick, for picking by keyboard.
 * - A change of address (history.pushState or replaceState, popstate, a hash
 *   change) answers `navigated {}`.
 * - `preview {changes}` undoes the last preview, shows one variant's page
 *   changes as a visitor's page would, and answers `applied {report}`
 *   (editor-preview.ts). It needs the visual script's captures; without them
 *   a preview is ignored.
 *
 * The outlines are drawn inside a host element of its own on <html>, with a
 * closed shadow root, styled through the CSSOM so a strict
 * Content-Security-Policy allows them. The picker never picks or outlines
 * <html>, <body>, its host, or anything `owns` says belongs to the editor.
 */
import type { Captures } from "./captures";
import { utf8Bytes } from "./config";
import { createPreviewer, type Previewer } from "./editor-preview";
import { HOST_TAG } from "./own-ui";
import { selectorFor } from "./selector";

/** The page-to-panel types the picker sends (the visual script sends `claim`). */
export const PICKER_SENDS = ["picked", "navigated", "applied", "outline_result"] as const;

/** A message's limit: its JSON in UTF-8. */
export const MAX_MESSAGE_BYTES = 256 * 1024;
/** The attributes a pick reports, when the element has them. */
export const PICKED_ATTRIBUTES = ["id", "name", "type", "role", "aria-label", "alt", "title", "placeholder"] as const;
/** The computed styles a pick reports. */
export const PICKED_STYLES = ["color", "background-color", "font-size", "font-weight", "display"] as const;
/** The elements the page outline lists. */
export const OUTLINE_SELECTOR =
  'h1, h2, h3, h4, h5, h6, a[href], button, input[type="submit"], input[type="button"], [role="button"], [role="link"], img[alt]';
export const MAX_OUTLINE_ITEMS = 100;
/** A pick's text and each attribute value are cut to this many characters. */
export const MAX_TEXT = 200;

/** What a pick reports: `picked`'s keys, and each item of `outline_result`. */
export interface Picked {
  selector: string;
  matches: number;
  tag: string;
  text: string;
  text_only: boolean;
  attributes: Record<string, string>;
  styles: Record<string, string>;
  in_picture: boolean;
}

export interface Picker {
  /** One message from the panel. */
  receive(data: unknown): void;
  /** Stops picking, removes the outlines and the host, and stops reporting. */
  destroy(): void;
}

type Post = (message: unknown) => void;
type Owns = (element: Element) => boolean;

function cut(text: string): string {
  if (text.length <= MAX_TEXT) return text;
  let end = MAX_TEXT;
  const last = text.charCodeAt(end - 1);
  if (last >= 0xd800 && last <= 0xdbff) end -= 1;
  return text.slice(0, end);
}

/** The pick for `element`, or null when no selector matches it alone. */
export function pickedOf(win: Window & typeof globalThis, element: Element): Picked | null {
  const selector = selectorFor(element);
  if (selector === null) return null;
  const attributes: Record<string, string> = {};
  for (const name of PICKED_ATTRIBUTES) {
    const value = element.getAttribute(name);
    if (value !== null) attributes[name] = cut(value);
  }
  const styles: Record<string, string> = {};
  const computed = win.getComputedStyle(element);
  for (const name of PICKED_STYLES) styles[name] = computed.getPropertyValue(name);
  let textOnly = element.childNodes.length > 0;
  for (let i = 0; i < element.childNodes.length; i += 1) {
    if (element.childNodes[i].nodeType !== 3) textOnly = false;
  }
  const parent = element.parentElement;
  return {
    selector,
    matches: element.ownerDocument.querySelectorAll(selector).length,
    tag: element.localName,
    text: cut((element.textContent || "").replace(/\s+/g, " ").trim()),
    text_only: textOnly,
    attributes,
    styles,
    in_picture: parent !== null && parent.localName === "picture",
  };
}

function shown(win: Window & typeof globalThis, element: Element): boolean {
  if (element.closest("[hidden]") !== null) return false;
  for (let current: Element | null = element; current !== null; current = current.parentElement) {
    const style = win.getComputedStyle(current);
    if (style.display === "none") return false;
    if (current === element && style.visibility === "hidden") return false;
  }
  return true;
}

function bytes(message: unknown): number {
  return utf8Bytes(JSON.stringify(message));
}

const HOST_STYLE: Record<string, string> = {
  display: "block",
  position: "fixed",
  left: "0",
  top: "0",
  width: "0",
  height: "0",
  margin: "0",
  padding: "0",
  border: "0",
  "pointer-events": "none",
  "z-index": "2147483646",
  visibility: "visible",
  opacity: "1",
};

const BOX_STYLE: Record<string, string> = {
  display: "none",
  position: "fixed",
  "box-sizing": "border-box",
  "pointer-events": "none",
  margin: "0",
  padding: "0",
  visibility: "visible",
  opacity: "1",
  background: "rgba(26, 115, 232, 0.08)",
};

export function createPicker(win: Window & typeof globalThis, post: Post, owns: Owns, captures?: Captures): Picker {
  const doc = win.document;
  let active = true;
  let previewer: Previewer | null = null;
  let picking = false;
  let host: HTMLElement | null = null;
  let hoverBox: HTMLElement | null = null;
  let markBox: HTMLElement | null = null;
  let hovered: Element | null = null;
  let marked: Element | null = null;
  let address = win.location.href;

  const styled = (element: HTMLElement, styles: Record<string, string>): HTMLElement => {
    for (const name of Object.keys(styles)) element.style.setProperty(name, styles[name], "important");
    return element;
  };

  const boxes = (): void => {
    if (host !== null) return;
    host = styled(doc.createElement(HOST_TAG), HOST_STYLE);
    const shadow = host.attachShadow({ mode: "closed" });
    hoverBox = styled(doc.createElement("div"), { ...BOX_STYLE, outline: "2px dashed #1a73e8" });
    markBox = styled(doc.createElement("div"), { ...BOX_STYLE, outline: "2px solid #1a73e8" });
    shadow.appendChild(hoverBox);
    shadow.appendChild(markBox);
    doc.documentElement.appendChild(host);
  };

  const place = (box: HTMLElement | null, element: Element | null): void => {
    if (box === null) return;
    if (element === null || !element.isConnected) {
      box.style.setProperty("display", "none", "important");
      return;
    }
    const rect = element.getBoundingClientRect();
    box.style.setProperty("left", `${rect.left}px`, "important");
    box.style.setProperty("top", `${rect.top}px`, "important");
    box.style.setProperty("width", `${rect.width}px`, "important");
    box.style.setProperty("height", `${rect.height}px`, "important");
    box.style.setProperty("display", "block", "important");
  };

  const placeAll = (): void => {
    place(hoverBox, hovered);
    place(markBox, marked);
  };

  /** Whether the picker may pick or outline `element`. */
  const pickable = (element: Element): boolean =>
    element !== doc.documentElement &&
    element !== doc.body &&
    (host === null || (element !== host && !host.contains(element))) &&
    element.closest(HOST_TAG) === null &&
    !owns(element);

  const targetOf = (event: Event): Element | null => {
    const target = event.target;
    return target !== null && (target as Node).nodeType === 1 ? (target as Element) : null;
  };

  const onMove = (event: Event): void => {
    const target = targetOf(event);
    hovered = target !== null && pickable(target) ? target : null;
    boxes();
    placeAll();
  };

  const swallow = (event: Event): void => {
    const target = targetOf(event);
    if (target === null || !pickable(target)) return;
    event.preventDefault();
    event.stopPropagation();
    event.stopImmediatePropagation();
  };

  const onClick = (event: Event): void => {
    const target = targetOf(event);
    if (target === null || !pickable(target)) return;
    swallow(event);
    const picked = pickedOf(win, target);
    if (picked === null) return;
    stopPicking();
    marked = target;
    boxes();
    placeAll();
    post({ cv: 1, type: "picked", ...picked });
  };

  const onKey = (event: Event): void => {
    if ((event as KeyboardEvent).key === "Escape") stopPicking();
  };

  const SWALLOWED = ["pointerdown", "pointerup", "mousedown", "mouseup", "dblclick", "auxclick", "contextmenu"];
  const startPicking = (): void => {
    if (picking) return;
    picking = true;
    win.addEventListener("mousemove", onMove, true);
    win.addEventListener("click", onClick, true);
    win.addEventListener("keydown", onKey, true);
    for (const type of SWALLOWED) win.addEventListener(type, swallow, true);
  };

  function stopPicking(): void {
    if (!picking) return;
    picking = false;
    win.removeEventListener("mousemove", onMove, true);
    win.removeEventListener("click", onClick, true);
    win.removeEventListener("keydown", onKey, true);
    for (const type of SWALLOWED) win.removeEventListener(type, swallow, true);
    hovered = null;
    placeAll();
  }

  const highlight = (selector: unknown): void => {
    marked = null;
    if (typeof selector === "string") {
      try {
        const found = doc.querySelector(selector);
        if (found !== null && pickable(found)) marked = found;
      } catch {
        // Not a selector: nothing is outlined.
      }
    }
    if (marked !== null) boxes();
    placeAll();
  };

  const outline = (): void => {
    const items: Picked[] = [];
    const found = doc.querySelectorAll(OUTLINE_SELECTOR);
    for (let i = 0; i < found.length && items.length < MAX_OUTLINE_ITEMS; i += 1) {
      const element = found[i];
      if (!pickable(element) || !shown(win, element)) continue;
      const picked = pickedOf(win, element);
      if (picked !== null) items.push(picked);
    }
    const message = { cv: 1, type: "outline_result", items };
    while (items.length > 0 && bytes(message) > MAX_MESSAGE_BYTES) items.pop();
    post(message);
  };

  /** Shows one variant's page changes and answers what each came to. */
  const preview = (changes: unknown): void => {
    if (captures === undefined) return;
    if (previewer === null) {
      // <html>, the outlines' host and the editor's frame are never changed (own_ui), as on a visitor's page.
      previewer = createPreviewer(
        win,
        captures,
        (element) =>
          element === doc.documentElement ||
          (host !== null && (element === host || host.contains(element))) ||
          element.closest(HOST_TAG) !== null ||
          owns(element),
      );
    }
    post({ cv: 1, type: "applied", report: previewer.show(changes) });
  };

  const navigated = (): void => {
    if (!active || win.location.href === address) return;
    address = win.location.href;
    marked = null;
    hovered = null;
    placeAll();
    post({ cv: 1, type: "navigated" });
  };

  const history = win.history;
  const wrapped: [name: "pushState" | "replaceState", original: History["pushState"], wrapper: History["pushState"]][] = [];
  for (const name of ["pushState", "replaceState"] as const) {
    const original = history[name];
    const wrapper = function (this: History, ...args: Parameters<History["pushState"]>): void {
      original.apply(this, args);
      navigated();
    };
    history[name] = wrapper;
    wrapped.push([name, original, wrapper]);
  }
  win.addEventListener("popstate", navigated);
  win.addEventListener("hashchange", navigated);
  win.addEventListener("scroll", placeAll, true);
  win.addEventListener("resize", placeAll);

  return {
    receive(data) {
      if (!active || typeof data !== "object" || data === null) return;
      const message = data as { cv?: unknown; type?: unknown; mode?: unknown; selector?: unknown; changes?: unknown };
      if (message.cv !== 1) return;
      if (message.type === "mode") {
        if (message.mode === "pick") startPicking();
        else if (message.mode === "interact") stopPicking();
      } else if (message.type === "highlight") {
        highlight(message.selector);
      } else if (message.type === "outline") {
        outline();
      } else if (message.type === "preview") {
        preview(message.changes);
      }
    },
    destroy() {
      if (!active) return;
      stopPicking();
      active = false;
      if (previewer !== null) previewer.clear();
      previewer = null;
      win.removeEventListener("popstate", navigated);
      win.removeEventListener("hashchange", navigated);
      win.removeEventListener("scroll", placeAll, true);
      win.removeEventListener("resize", placeAll);
      // Each history method goes back to what it was, unless the page has
      // replaced it since.
      for (const [name, original, wrapper] of wrapped) {
        if (history[name] === wrapper) history[name] = original;
      }
      if (host !== null && host.parentNode !== null) host.parentNode.removeChild(host);
      host = null;
      hoverBox = null;
      markBox = null;
    },
  };
}
