import { useEffect, useRef } from "react";
import type { PanelController, PanelState, PickedElement } from "./controller";
import { BUTTON, PRIMARY } from "./StepParts";
import {
  chosenText,
  describePick,
  NOT_UNIQUE_TEXT,
  OUTLINE_BUTTON,
  OUTLINE_EMPTY,
  OUTLINE_LABEL,
  PICK_AGAIN,
  PICK_BUTTON,
  PICK_GOAL,
  PICK_HEADING,
  pickedText,
  PICKING_TEXT,
  STOP_PICKING,
  USE_CLICK,
} from "./texts";

type Open = Extract<PanelState, { phase: "open" }>;

/**
 * Picking on the page: pick mode, the page outline, and the pick. In the Page
 * changes step the pick is the element to change (focus moves to what was
 * picked after a pick from the outline); in the Metrics step it is a click
 * goal: "Picked: Button 'Add to cart'. [Use this click] [Pick again]", with
 * focus on [Use this click] after a pick from the outline. A pick only fills
 * the panel; nothing is saved here.
 */
export function PickSection({ state, controller, goal }: { state: Open; controller: PanelController; goal: boolean }) {
  const useButton = useRef<HTMLButtonElement>(null);
  const status = useRef<HTMLParagraphElement>(null);
  const picked: PickedElement | null = goal ? state.goalPick : state.picked;
  const fromOutline = goal ? state.goalFromOutline : state.fromOutline;
  useEffect(() => {
    if (!fromOutline || picked === null) return;
    if (goal) useButton.current?.focus();
    else status.current?.focus();
  }, [goal, fromOutline, picked]);
  const id = goal ? "visual-editor-goal-pick" : "visual-editor-pick";
  // Inside the Metrics step's heading; the Page changes step's section keeps its own level.
  const Heading = goal ? "h4" : "h3";

  return (
    <section aria-labelledby={id} className="mt-4">
      <Heading id={id} className="text-sm font-semibold">
        {goal ? PICK_GOAL : PICK_HEADING}
      </Heading>
      {state.picking ? (
        <>
          <p role="status" className="mt-1 text-sm text-gray-700">
            {PICKING_TEXT}
          </p>
          <button type="button" className={`mt-2 ${BUTTON}`} onClick={() => controller.stopPicking()}>
            {STOP_PICKING}
          </button>
        </>
      ) : (
        <button type="button" className={`mt-2 ${PRIMARY}`} disabled={goal && state.readOnly !== null} onClick={() => controller.pick()}>
          {goal ? PICK_GOAL : PICK_BUTTON}
        </button>
      )}
      <button
        type="button"
        className={`ml-2 mt-2 ${BUTTON}`}
        aria-expanded={state.outline !== null}
        onClick={() => controller.showOutline()}
      >
        {OUTLINE_BUTTON}
      </button>
      {state.outline !== null ? (
        state.outline.length > 0 ? (
          <ul aria-label={OUTLINE_LABEL} className="mt-2 max-h-64 overflow-y-auto">
            {state.outline.map((item, index) => (
              <li key={`${index}-${item.selector}`}>
                <button
                  type="button"
                  className="w-full truncate px-2 py-1 text-left text-sm text-gray-900 hover:bg-gray-100 focus:bg-gray-100"
                  onFocus={() => controller.highlight(item.selector)}
                  onMouseEnter={() => controller.highlight(item.selector)}
                  onClick={() => controller.choose(item)}
                >
                  {describePick(item)}
                </button>
              </li>
            ))}
          </ul>
        ) : (
          <p className="mt-2 text-sm text-gray-700">{OUTLINE_EMPTY}</p>
        )
      ) : null}
      {picked !== null ? (
        <div className="mt-3">
          <p ref={status} role="status" tabIndex={-1} className="text-sm text-gray-900 focus:outline-none">
            {pickedText(describePick(picked))}
          </p>
          {goal && picked.matches !== 1 ? <p className="mt-2 text-sm text-gray-900">{NOT_UNIQUE_TEXT}</p> : null}
          {goal ? (
            <div className="mt-2">
              <button
                ref={useButton}
                type="button"
                className={PRIMARY}
                disabled={
                  state.readOnly !== null ||
                  state.designSaving !== null ||
                  state.conflict !== null ||
                  picked.matches !== 1 ||
                  state.chosen === picked
                }
                onClick={() => controller.useClick()}
              >
                {USE_CLICK}
              </button>
              <button type="button" className={`ml-2 ${BUTTON}`} onClick={() => controller.pick()}>
                {PICK_AGAIN}
              </button>
            </div>
          ) : null}
        </div>
      ) : null}
      {goal && state.chosen !== null ? <p className="mt-2 text-sm text-gray-700">{chosenText(describePick(state.chosen))}</p> : null}
    </section>
  );
}
