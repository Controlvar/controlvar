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

// --- Page changes (the Changes step) ---

export const CHANGES_HEADING = "Page changes";
export const VARIANT_LABEL = "Variant";
export const CONTROL_TEXT = "The control is your page as it is. Choose a variant to change it.";
export const NO_CHANGES_TEXT = "No changes yet";

export const EDIT_TEXT = "Edit text";
export const REPLACE_IMAGE = "Replace image";
export const CHANGE_LINK = "Change link";
export const STYLE = "Style";
export const HIDE = "Hide";
export const ACTIONS_LABEL = "Change this element";

/** Shown for a pick whose text holds other parts. */
export const PARTS_TEXT =
  "This contains other parts (a link, an icon). Changing its text would remove them. Pick the text inside it instead.";
/** Shown for a pick that more than one element on the page matches. */
export const NOT_UNIQUE_TEXT = "This element cannot be told apart from others on the page. Pick another.";

export const TEXT_LABEL = "Text";
/** Shown when editing text also changes the element's label for screen readers. */
export const LABEL_PAIRED_TEXT = "Its label for screen readers changes to the same text.";
export const IMAGE_ADDRESS_LABEL = "Image address";
export const IMAGE_DESCRIPTION_LABEL = "Image description";
export const DECORATIVE_LABEL = "Decorative image (no description)";
export const DESCRIBE_IMAGE_TEXT = "Describe the image for people who cannot see it, or mark it as decorative.";
export const LINK_ADDRESS_LABEL = "Link address";
export const STYLE_LABELS = {
  colour: "Colour",
  background: "Background",
  size: "Size",
  weight: "Weight",
  alignment: "Alignment",
  spacing: "Spacing",
} as const;
/** The background behind the element is not a plain colour the panel can read. */
export const BACKGROUND_UNKNOWN_TEXT = "The background colour could not be read, so the contrast is not checked.";

export function contrastText(ratio: number): string {
  return `Low contrast: ${(Math.floor(ratio * 10) / 10).toFixed(1)}:1. Text needs at least 4.5:1 (3:1 for large text) to be easy to read.`;
}

export const NOT_FOUND_TEXT = "Not found on this page. The page may have changed since this change was made.";
export const NOT_SHOWN_TEXT = "The page did not show this change.";
export const PICK_IT_AGAIN = "Pick it again";
export const REMOVE = "Remove";

export const UNDO = "Undo";
export const REDO = "Redo";
export const SEE_AS_VISITOR = "See it as a visitor";
export const BACK_TO_EDITING = "Back to editing";

export const SAVE = "Save";
export const SAVED_TEXT = "All changes saved";
export const SAVING_TEXT = "Saving…";
/** A save that got no answer. Nothing is sent again by itself. */
export const SAVE_FAILED_TEXT = "Not saved: Controlvar could not be reached. Your changes are still here; save again to try once more.";

export const RUNS_HERE_TEXT = "Runs on this page";
export const NOT_HERE_TEXT = "This page is not one of the experiment's pages, so visitors here would not see these changes.";

/** Two minutes before the session's end. */
export const ENDING_TEXT =
  "Your editing session ends in 2 minutes. Saved changes are kept; to go on after that, open the editor again from the experiment's page.";

// --- The steps ---

/** Each step's name: "Who can join" and "Metrics" are the experiment page's own section names. */
export const STEP_NAMES = {
  changes: "Page changes",
  audience: "Who can join",
  split: "Split",
  metrics: "Metrics",
  start: "Start",
} as const;
export const STEPS_LABEL = "Steps";

/** A design step's save refused because the design changed elsewhere: the API's words, then this button. */
export const RELOAD_EDITOR = "Reload the editor";

// --- Who can join ---

/** What the rule builder says with no conditions. */
export const EVERYONE_TEXT = "Everyone on these pages";
/** Stored rules with no conditions, as the experiment page says it. */
export const EVERYONE_ELIGIBLE = "Everyone is eligible.";
export const COUNTRY_OFF_TEXT = "Country is not available: your Controlvar server does not receive it.";
/** Under a campaign condition. */
export const CAMPAIGN_MATCH_TEXT = "Tags match exactly, capital letters included.";
/** A campaign condition with a tag no visit is recorded with; the step does not save it. */
export const CAMPAIGN_REFUSED_TEXT =
  "Campaign tags can use letters, digits and . _ ~ - (no spaces or @), up to 100 characters. Visits with any other tag are recorded with no campaign.";

/** A customer ID list in Who can join. */
export function idListText(name: string): string {
  return `'${name}' is a list of customer IDs. It matches only visitors your site identifies when they sign in.`;
}
export const ID_LIST_PERSON_TEXT = "Use customer ids that do not identify a person, in this list too.";

/** Shown while the editor is read-only. */
export const AUDIENCE_READ_ONLY_TEXT = "Who can join can be changed while the experiment is paused, on its page in Controlvar.";
/** Stored rules the step's builder cannot show as they are. */
export const AUDIENCE_OUTSIDE_TEXT =
  "These rules use conditions the editor does not offer. Change them on the experiment's page in Controlvar.";

/** A phones-only test. */
export const PHONES_ONLY_TEXT = "This test is for phones. Phone previews and the code for your phone are on the experiment's page.";
