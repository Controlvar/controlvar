import { useEffect, useRef, useState } from "react";
import { AudienceStep } from "./AudienceStep";
import { ChangesStep } from "./ChangesStep";
import { browserEnv, startPanel, type PanelController, type PanelEnv, type PanelState } from "./controller";
import { phonesOnly, type Step } from "./design";
import { StepNav } from "./StepParts";
import {
  chosenText,
  CLOSE_EDITOR,
  CLOSED_HEADING,
  describePick,
  editingHeading,
  ENDING_TEXT,
  EXPERIMENT_LINK_TEXT,
  NESTED_TEXT,
  NOT_OPENED_HEADING,
  OPENING_TEXT,
  OUTLINE_BUTTON,
  OUTLINE_EMPTY,
  OUTLINE_LABEL,
  PHONES_ONLY_TEXT,
  PICK_AGAIN,
  PICK_BUTTON,
  PICK_HEADING,
  pickedText,
  PICKING_TEXT,
  STOP_PICKING,
  USE_CLICK,
} from "./texts";

/** The panel's steps, in order. */
export const PANEL_STEPS: readonly Step[] = ["changes", "audience"];

/** A link to the experiment's page in Controlvar, in a new tab. */
function ExperimentLink({ id }: { id: string }) {
  return (
    <a href={`/experiments/${encodeURIComponent(id)}`} target="_blank" rel="noopener noreferrer" className="text-blue-700 underline">
      {EXPERIMENT_LINK_TEXT}
    </a>
  );
}

/** The panel's root element: rendered on the server and in the browser. */
export const PANEL_TEST_ID = "visual-editor-panel";

/**
 * Rendered only once React runs in the browser, never in the exported HTML,
 * so a test can tell a panel that hydrated from its server markup.
 */
export const PANEL_READY_TEST_ID = "visual-editor-panel-ready";

export const PANEL_HEADING = "Controlvar visual editor";
export const WAITING_TEXT = "Waiting for your page.";

const BUTTON = "rounded border border-gray-500 bg-white px-3 py-1 text-sm text-gray-900 hover:bg-gray-100";
const PRIMARY = "rounded bg-blue-700 px-3 py-1 text-sm text-white hover:bg-blue-800";

/** A heading that takes focus when shown, with its text in a live region. */
function Notice({ heading, text }: { heading: string; text: string }) {
  const ref = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    ref.current?.focus();
  }, [heading, text]);
  return (
    <section className="mt-3">
      <h2 ref={ref} tabIndex={-1} className="text-sm font-semibold focus:outline-none">
        {heading}
      </h2>
      <p role="status" className="mt-1 text-sm text-gray-700">
        {text}
      </p>
    </section>
  );
}

type Open = Extract<PanelState, { phase: "open" }>;

/** Picking: pick mode, the page outline, and the pick. The pick fills the panel; picking saves nothing. */
function Picking({ state, controller }: { state: Open; controller: PanelController }) {
  const clickButton = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (state.fromOutline && state.picked !== null) clickButton.current?.focus();
  }, [state.fromOutline, state.picked]);

  return (
    <section aria-labelledby="visual-editor-pick" className="mt-4">
      <h3 id="visual-editor-pick" className="text-sm font-semibold">
        {PICK_HEADING}
      </h3>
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
        <button type="button" className={`mt-2 ${PRIMARY}`} onClick={() => controller.pick()}>
          {PICK_BUTTON}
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
      {state.picked !== null ? (
        <div className="mt-3">
          <p role="status" className="text-sm text-gray-900">
            {pickedText(describePick(state.picked))}
          </p>
          <div className="mt-2">
            <button ref={clickButton} type="button" className={PRIMARY} onClick={() => controller.useClick()}>
              {USE_CLICK}
            </button>
            <button type="button" className={`ml-2 ${BUTTON}`} onClick={() => controller.pick()}>
              {PICK_AGAIN}
            </button>
          </div>
          {state.chosen !== null ? (
            <p className="mt-2 text-sm text-gray-700">{chosenText(describePick(state.chosen))}</p>
          ) : null}
        </div>
      ) : null}
    </section>
  );
}

function View({ state, controller }: { state: PanelState; controller: PanelController }) {
  switch (state.phase) {
    case "waiting":
      return <p className="mt-2 text-sm text-gray-700">{WAITING_TEXT}</p>;
    case "opening":
      return (
        <p role="status" className="mt-2 text-sm text-gray-700">
          {OPENING_TEXT}
        </p>
      );
    case "nested":
      return <Notice heading={NOT_OPENED_HEADING} text={NESTED_TEXT} />;
    case "closed":
      return <Notice heading={CLOSED_HEADING} text={state.text} />;
    case "open":
      return (
        <section className="mt-3">
          <h2 className="text-sm font-semibold">{editingHeading(state.experiment.name)}</h2>
          {state.notice !== null ? (
            <p role="status" className="mt-1 text-sm text-gray-700">
              {state.notice}
            </p>
          ) : null}
          {state.ending ? (
            <p role="alert" className="mt-1 text-sm text-gray-900">
              {ENDING_TEXT}
            </p>
          ) : null}
          {phonesOnly(state.design.targeting) ? (
            <p className="mt-2 text-sm text-gray-900" data-testid="visual-editor-phones">
              {PHONES_ONLY_TEXT} <ExperimentLink id={state.experiment.id} />
            </p>
          ) : null}
          <StepNav state={state} controller={controller} steps={PANEL_STEPS} />
          {state.step === "audience" ? (
            <AudienceStep state={state} controller={controller} />
          ) : (
            <ChangesStep state={state} controller={controller} picking={<Picking state={state} controller={controller} />} />
          )}
          <p className="mt-4 text-sm">
            <ExperimentLink id={state.experiment.id} />
          </p>
          <button type="button" className={`mt-3 ${BUTTON}`} onClick={() => controller.closeEditor()}>
            {CLOSE_EDITOR}
          </button>
        </section>
      );
  }
}

/**
 * The visual editor's panel, shown inside the customer's page. It renders
 * outside the dashboard's providers (src/utils/routes.ts, `isolated`) and
 * imports nothing from the dashboard's API client, contexts or router; its
 * only client is ./panelClient.ts, through ./controller.ts.
 */
export function PanelApp({ env }: { env?: PanelEnv }) {
  const [view, setView] = useState<{ state: PanelState; controller: PanelController } | null>(null);
  useEffect(() => {
    const controller = startPanel(env ?? browserEnv());
    setView({ state: controller.state(), controller });
    return controller.subscribe((state) => setView({ state, controller }));
  }, [env]);

  return (
    <main data-testid={PANEL_TEST_ID} className="min-h-screen bg-white p-4 text-gray-900">
      <h1 className="text-base font-semibold">{PANEL_HEADING}</h1>
      {view !== null ? (
        <div data-testid={PANEL_READY_TEST_ID}>
          <View state={view.state} controller={view.controller} />
        </div>
      ) : null}
    </main>
  );
}
