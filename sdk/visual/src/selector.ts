/**
 * The CSS selector the visual editor records for a picked element. It is
 * built to find the same element after the site is built again: it never
 * uses a class name (CSS modules and similar tools rename classes on every
 * build), only an id that looks written by hand, the tag, and the element's
 * place among its siblings of that tag, from the element up to the first
 * ancestor that makes the selector match it alone.
 */

/** How many ancestors a selector may climb. */
export const MAX_DEPTH = 16;

/** An id that looks written by hand: a letter first, then letters, digits, - or _, and no run of 4 digits. */
const STABLE_ID = /^[A-Za-z][A-Za-z0-9_-]{0,63}$/;
const GENERATED = /[0-9]{4}/;

/** `value` escaped as a CSS identifier (CSS.escape's rules, which jsdom lacks). */
export function cssIdent(value: string): string {
  let out = "";
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i);
    const char = value.charAt(i);
    if (code === 0) out += "�";
    else if (
      (code >= 0x1 && code <= 0x1f) ||
      code === 0x7f ||
      (i === 0 && code >= 0x30 && code <= 0x39) ||
      (i === 1 && code >= 0x30 && code <= 0x39 && value.charCodeAt(0) === 0x2d)
    ) {
      out += `\\${code.toString(16)} `;
    } else if (i === 0 && value.length === 1 && code === 0x2d) out += `\\${char}`;
    else if (
      code >= 0x80 ||
      code === 0x2d ||
      code === 0x5f ||
      (code >= 0x30 && code <= 0x39) ||
      (code >= 0x41 && code <= 0x5a) ||
      (code >= 0x61 && code <= 0x7a)
    ) {
      out += char;
    } else out += `\\${char}`;
  }
  return out;
}

function stableId(element: Element): string | null {
  const id = element.getAttribute("id");
  if (id === null || !STABLE_ID.test(id) || GENERATED.test(id)) return null;
  return element.ownerDocument.querySelectorAll(`#${cssIdent(id)}`).length === 1 ? id : null;
}

/** The element's tag, with :nth-of-type when a sibling has the same tag. */
function step(element: Element): string {
  const tag = cssIdent(element.localName);
  const parent = element.parentElement;
  if (parent === null) return tag;
  let index = 0;
  let same = 0;
  for (let i = 0; i < parent.children.length; i += 1) {
    const sibling = parent.children[i];
    if (sibling.localName !== element.localName) continue;
    same += 1;
    if (sibling === element) index = same;
  }
  return same > 1 ? `${tag}:nth-of-type(${index})` : tag;
}

function matchesOnly(element: Element, selector: string): boolean {
  try {
    const found = element.ownerDocument.querySelectorAll(selector);
    return found.length === 1 && found[0] === element;
  } catch {
    return false;
  }
}

/**
 * A selector that matches `element` and nothing else in its document, or
 * null when none is found within MAX_DEPTH ancestors.
 */
export function selectorFor(element: Element): string | null {
  const root = element.ownerDocument.documentElement;
  const parts: string[] = [];
  let current: Element | null = element;
  for (let depth = 0; current !== null && depth < MAX_DEPTH; depth += 1) {
    if (current === root) {
      parts.unshift(":root");
    } else {
      const id = stableId(current);
      parts.unshift(id !== null ? `#${cssIdent(id)}` : step(current));
    }
    const selector = parts.join(" > ");
    if (matchesOnly(element, selector)) return selector;
    if (current === root) return null;
    current = current.parentElement;
  }
  return null;
}
