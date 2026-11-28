/** The visual editor panel's own words (#1545). A refusal from the API is shown as its `detail`, never one of these. */

export const OPENING_TEXT = "Opening the editor…";

export const CLOSED_HEADING = "The visual editor closed";

export const NOT_OPENED_HEADING = "The visual editor did not open";

/** Shown when the panel is not directly inside the page that opened it. */
export const NESTED_TEXT =
  "The visual editor opens only directly in your page, not inside another page's frame. Open the editor again from the experiment's page in Controlvar.";

/** The exchange got no answer the panel can read (a network failure or a server error). */
export const UNREACHABLE_TEXT =
  "The visual editor could not reach Controlvar. Open the editor again from the experiment's page in Controlvar.";

/** A later read of the session got no answer twice; the editor stays open. */
export const NO_ANSWER_TEXT = "Controlvar did not answer. Your saved changes are kept. Try again in a moment.";

export const EXPERIMENT_LINK_TEXT = "Open the experiment's page in Controlvar";

export function editingHeading(name: string): string {
  return `Editing: ${name}`;
}

export const PICK_HEADING = "Pick an element";
export const PICK_BUTTON = "Pick an element on the page";
export const PICKING_TEXT = "Click an element on your page to pick it.";
export const STOP_PICKING = "Stop picking";
export const OUTLINE_BUTTON = "Page outline";
export const OUTLINE_LABEL = "Elements on the page";
export const OUTLINE_EMPTY = "No elements to pick were found on this page.";
export const USE_CLICK = "Use this click";
export const PICK_AGAIN = "Pick again";
export const CLOSE_EDITOR = "Close the editor";

/** Shown if the page keeps the panel after the user closed the editor. */
export const EDITOR_CLOSED_TEXT = "You closed the visual editor. Open it again from the experiment's page in Controlvar.";

export function pickedText(label: string): string {
  return `Picked: ${label}.`;
}

export function chosenText(label: string): string {
  return `Chosen: ${label}. Nothing is saved yet.`;
}

/** What a picked element is called, by its tag (and an input's type). */
function kindOf(tag: string, type: string | undefined): string {
  if (tag === "button" || (tag === "input" && (type === "submit" || type === "button" || type === "reset"))) return "Button";
  if (tag === "a") return "Link";
  if (tag === "img") return "Image";
  if (/^h[1-6]$/.test(tag)) return "Heading";
  if (tag === "input" || tag === "textarea" || tag === "select") return "Field";
  if (tag === "p") return "Paragraph";
  if (tag === "li") return "List item";
  return `Element <${tag}>`;
}

/** A picked element as the panel names it: "Button 'Add to cart'". */
export function describePick(pick: { tag: string; text: string; attributes: Record<string, string> }): string {
  const named = pick.text || pick.attributes["aria-label"] || pick.attributes.alt || pick.attributes.title || "";
  const short = named.length > 60 ? `${named.slice(0, 59)}…` : named;
  const kind = kindOf(pick.tag, pick.attributes.type);
  return short ? `${kind} '${short}'` : kind;
}
