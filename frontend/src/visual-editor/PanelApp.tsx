import { useEffect, useRef, useState } from "react";
import { AudienceStep } from "./AudienceStep";
import { ChangesStep } from "./ChangesStep";
import { browserEnv, startPanel, type PanelController, type PanelEnv, type PanelState } from "./controller";
import { phonesOnly, STEPS, type Step } from "./design";
import { MetricsStep } from "./MetricsStep";
import { PickSection } from "./PickSection";
import { SplitStep } from "./SplitStep";
import { StartStep } from "./StartStep";
import { StepNav } from "./StepParts";
import {
  CLOSE_EDITOR,
  CLOSED_HEADING,
  editingHeading,
  ENDING_TEXT,
  EXPERIMENT_LINK_TEXT,
  NESTED_TEXT,
  NOT_OPENED_HEADING,
  OPENING_TEXT,
  PHONES_ONLY_TEXT,
} from "./texts";

/** The panel's steps, in order. */
export const PANEL_STEPS: readonly Step[] = STEPS;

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

/** The step shown. */
function CurrentStep({ state, controller }: { state: Open; controller: PanelController }) {
  switch (state.step) {
    case "audience":
      return <AudienceStep state={state} controller={controller} />;
    case "split":
      return <SplitStep state={state} controller={controller} />;
    case "metrics":
      return <MetricsStep state={state} controller={controller} />;
    case "start":
      return <StartStep state={state} controller={controller} />;
    default:
      return <ChangesStep state={state} controller={controller} picking={<PickSection state={state} controller={controller} goal={false} />} />;
  }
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
          <CurrentStep state={state} controller={controller} />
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
