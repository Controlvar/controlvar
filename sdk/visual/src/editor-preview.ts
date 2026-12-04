/**
 * The visual editor's live preview on the page (#1545), for the picker. The
 * panel's `preview {changes}` carries one variant's whole list of page
 * changes (format 1, as stored); the page answers `applied {report}` once,
 * with each change's final outcome.
 *
 * Each preview first undoes the one before, so the page shows its own
 * content again (an element that had no style attribute gets none back),
 * then checks the list with the script's own validator and
 * applies it with the script's own applier (apply.ts), as a visitor's page
 * would. It records nothing: no exposure, no goal, no error report and no
 * request of any kind.
 *
 * `report` is `{path, results}`:
 *
 * - `path` is the page's path (`location.pathname`), never its query or
 *   fragment.
 * - When the list fails the validator, nothing is applied (as on a visitor's
 *   page) and `results` is `[{index: null, outcome: <reason>}]`, the
 *   validator's own reason (`invalid` or `unsupported_operation`).
 * - Otherwise `results` has one `{index, outcome}` per change, in order, the
 *   outcome being `applied`, `own_ui`, or the applier's own reason
 *   (`not_found`, `ambiguous`, `not_allowed`, `invalid`). The preview waits
 *   for nothing: a change whose element is not on the page now is
 *   `not_found` at once.
 */
import type { Bound } from "./bound";
import type { Captures } from "./captures";
import { createApplier, type Applier } from "./apply";
import type { NotApplied, Reporter } from "./reports";
import { FORMAT_VERSION } from "./rules";
import { validateChanges } from "./validate";

/** One change's outcome; `index` is null when the whole list was refused. */
export interface PreviewResult {
  index: number | null;
  outcome: "applied" | "own_ui" | NotApplied;
}

/** `applied`'s `report`. */
export interface PreviewReport {
  path: string;
  results: PreviewResult[];
}

export interface Previewer {
  /** Undoes the last preview, applies `changes`, and answers its report. */
  show(changes: unknown): PreviewReport;
  /** Undoes the last preview. */
  clear(): void;
}

/** A bound that has already passed: the applier decides every outcome now and keeps nothing. */
const PASSED: Bound = {
  passed: true,
  whenPassed(callback) {
    callback();
  },
};

export function createPreviewer(
  win: Window & typeof globalThis,
  captures: Captures,
  owns: (element: Element) => boolean,
): Previewer {
  const written = new WeakSet<Element>();
  let current: Applier | null = null;
  /** The elements of the shown preview that had no style attribute before it. */
  let unstyled: Element[] = [];

  const clear = (): void => {
    if (current !== null) current.stop();
    current = null;
    for (const element of unstyled) {
      if (element.getAttribute("style") === "") element.removeAttribute("style");
    }
    unstyled = [];
  };

  return {
    clear,
    show(changes) {
      clear();
      const path = win.location.pathname;
      const verdict = validateChanges({ version: FORMAT_VERSION, changes });
      if (!verdict.ok) return { path, results: [{ index: null, outcome: verdict.reason }] };
      const outcomes: PreviewResult["outcome"][] = verdict.changes.map(() => "applied");
      // Each outcome the applier reports is written down here, and goes nowhere else.
      const reporter: Reporter = {
        notApplied(_key, index, reason) {
          if (index !== null && index >= 0 && index < outcomes.length) outcomes[index] = reason;
        },
        ownUi(_key, index) {
          if (index >= 0 && index < outcomes.length) outcomes[index] = "own_ui";
        },
        goalMissed() {
          // Goals are not part of a preview.
        },
      };
      for (const change of verdict.changes) {
        try {
          const found = win.document.querySelectorAll(change.selector);
          if (found.length === 1 && !found[0].hasAttribute("style")) unstyled.push(found[0]);
        } catch {
          // The applier reports a selector the page cannot read.
        }
      }
      const applier = createApplier({ window: win, captures, reporter, written, owns });
      applier.add("", verdict.changes);
      current = applier;
      applier.start(() => undefined, PASSED);
      return { path, results: outcomes.map((outcome, index) => ({ index, outcome })) };
    },
  };
}
