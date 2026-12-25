import { forwardRef, useEffect, useRef } from "react";
import type { PanelController, PanelState } from "./controller";
import type { DesignStep, Step } from "./design";
import { RELOAD_EDITOR, SAVE, SAVE_FAILED_TEXT, SAVED_TEXT, SAVING_TEXT, STEP_NAMES, STEPS_LABEL } from "./texts";

type Open = Extract<PanelState, { phase: "open" }>;

export const BUTTON = "rounded border border-gray-500 bg-white px-3 py-1 text-sm text-gray-900 hover:bg-gray-100 disabled:opacity-50";
export const PRIMARY = "rounded bg-blue-700 px-3 py-1 text-sm text-white hover:bg-blue-800 disabled:opacity-50";
export const FIELD = "mt-1 block w-full rounded border border-gray-500 px-2 py-1 text-sm text-gray-900";
export const LABEL = "mt-2 block text-sm text-gray-900";

/** A step's heading: it takes focus when the step is shown. */
export const StepHeading = forwardRef<HTMLHeadingElement, { id: string; text: string }>(function StepHeading({ id, text }, ref) {
  return (
    <h3 id={id} ref={ref} tabIndex={-1} className="text-sm font-semibold focus:outline-none">
      {text}
    </h3>
  );
});

/** The steps, in order: the one shown is the current step. */
export function StepNav({ state, controller, steps }: { state: Open; controller: PanelController; steps: readonly Step[] }) {
  return (
    <nav aria-label={STEPS_LABEL} className="mt-3">
      <ol className="flex flex-wrap gap-2">
        {steps.map((step, index) => (
          <li key={step}>
            <button
              type="button"
              className={state.step === step ? PRIMARY : BUTTON}
              aria-current={state.step === step ? "step" : undefined}
              onClick={() => controller.goTo(step)}
            >
              {`${index + 1}. ${STEP_NAMES[step]}`}
            </button>
          </li>
        ))}
      </ol>
    </nav>
  );
}

/**
 * A design step's Save button and status. Save is the form's submit button:
 * pressing Enter in a field clicks it, and only that click saves
 * (`controller.save`); the form's own submit does nothing.
 */
export function SaveRow({
  state,
  controller,
  step,
  changed,
  blocked = false,
  blockedWhy,
}: {
  state: Open;
  controller: PanelController;
  step: DesignStep;
  changed: boolean;
  blocked?: boolean;
  /** Visible words saying why Save is off while `blocked`. */
  blockedWhy?: string;
}) {
  const status = useRef<HTMLParagraphElement>(null);
  const statusId = `visual-editor-${step}-status`;
  const saving = state.designSaving === step;
  useEffect(() => {
    if (saving) status.current?.focus();
  }, [saving]);
  const disabled = state.readOnly !== null || state.designSaving !== null || state.saving || state.conflict !== null;
  const words = saving
    ? SAVING_TEXT
    : blocked && blockedWhy
      ? blockedWhy
      : state.designFailed === step
        ? SAVE_FAILED_TEXT
        : !changed
          ? SAVED_TEXT
          : "";
  return (
    <div className="mt-3">
      <button
        type="submit"
        className={PRIMARY}
        disabled={disabled || !changed || blocked}
        aria-describedby={blocked && blockedWhy ? statusId : undefined}
        onClick={(event) => controller.save(event.nativeEvent, step)}
      >
        {SAVE}
      </button>
      <p
        id={statusId}
        ref={status}
        tabIndex={-1}
        aria-live="polite"
        className="mt-2 text-sm text-gray-700 focus:outline-none"
        data-testid={`visual-editor-${step}-status`}
      >
        {words}
      </p>
    </div>
  );
}

/**
 * A design step's alert: the API's words for a refused save, or for one
 * refused because the design changed elsewhere (then with [Reload the
 * editor]), or why the editor is read-only. It takes focus when it appears.
 */
export function DesignAlerts({ state, controller, step }: { state: Open; controller: PanelController; step: DesignStep }) {
  const alert = useRef<HTMLDivElement>(null);
  const text = state.conflict ?? (state.designError?.step === step ? state.designError.text : null) ?? state.readOnly;
  useEffect(() => {
    if (text !== null) alert.current?.focus();
  }, [text]);
  if (text === null) return null;
  return (
    <div ref={alert} role="alert" tabIndex={-1} className="mt-2 text-sm text-red-800 focus:outline-none" data-testid="visual-editor-design-alert">
      <p>{text}</p>
      {state.conflict !== null ? (
        <button type="button" className={`mt-2 ${BUTTON}`} onClick={() => controller.reload()}>
          {RELOAD_EDITOR}
        </button>
      ) : null}
    </div>
  );
}
