import { useEffect, useRef } from "react";
import { GROUP_COPY } from "@/utils/exclusionGroupCopy";
import type { PanelController, PanelState } from "./controller";
import { splitBody, splitFormSummary, splitTotal } from "./design";
import { DesignAlerts, FIELD, LABEL, SaveRow, StepHeading } from "./StepParts";
import {
  GROUP_LABEL,
  GROUP_NONE,
  GROUPS_FAILED,
  GROUPS_LOADING,
  holdoutText,
  shareLabel,
  splitTotalText,
  STEP_NAMES,
} from "./texts";

type Open = Extract<PanelState, { phase: "open" }>;

/**
 * Split (#1545): each variant's share, which must add up to 100; the global
 * holdout, read-only; the exclusion group, from the session's read, or none;
 * and what can be said of who takes part. Save sends this step's part of the
 * design (the shares and the group, each only when changed) and nothing else.
 */
export function SplitStep({ state, controller }: { state: Open; controller: PanelController }) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    heading.current?.focus();
    controller.loadGroups();
  }, [controller]);

  const disabled = state.readOnly !== null || state.designSaving !== null || state.conflict !== null;
  const total = splitTotal(state.split, state.variants);
  const off = total !== 100;
  const changed = splitBody(state.split, state.variants, state.design) !== null;
  const current = state.design.group;
  const groups = state.groups.items;
  const listed = current !== null && !groups.some((group) => group.id === current.id) ? [current, ...groups] : groups;

  return (
    <section aria-labelledby="visual-editor-split" className="mt-4">
      <StepHeading id="visual-editor-split" ref={heading} text={STEP_NAMES.split} />
      <form onSubmit={(event) => event.preventDefault()} noValidate aria-labelledby="visual-editor-split">
        {state.variants.map((variant) => (
          <label key={variant.name} className={LABEL}>
            {shareLabel(variant.name)}
            <input
              type="text"
              inputMode="numeric"
              className={FIELD}
              value={state.split.shares[variant.name] ?? ""}
              readOnly={disabled}
              onChange={(event) => controller.setShare(variant.name, event.target.value)}
            />
          </label>
        ))}
        <p aria-live="polite" className="mt-2 text-sm text-red-800" data-testid="visual-editor-split-total">
          {off ? splitTotalText(total) : ""}
        </p>
        {state.design.holdout !== null ? (
          <p className="mt-2 text-sm text-gray-900" data-testid="visual-editor-holdout">
            {holdoutText(state.design.holdout)}
          </p>
        ) : null}
        <label className={LABEL}>
          {GROUP_LABEL}
          <select
            className={FIELD}
            value={state.split.group ?? ""}
            disabled={disabled || state.groups.state !== "ready"}
            onChange={(event) => controller.setGroup(event.target.value === "" ? null : event.target.value)}
          >
            <option value="">{GROUP_NONE}</option>
            {listed.map((group) => (
              <option key={group.id} value={group.id}>
                {group.name}
              </option>
            ))}
          </select>
        </label>
        {state.groups.state === "loading" ? <p className="mt-1 text-sm text-gray-700">{GROUPS_LOADING}</p> : null}
        {state.groups.state === "error" ? (
          <p className="mt-1 text-sm text-gray-900" data-testid="visual-editor-groups-error">
            {state.groups.detail ?? GROUPS_FAILED}
          </p>
        ) : null}
        <p className="mt-1 text-sm text-gray-700">{GROUP_COPY.membership}</p>
        {!off ? (
          <p className="mt-3 text-sm text-gray-900" data-testid="visual-editor-split-summary">
            {splitFormSummary(state.split, state.variants, state.design, groups)}
          </p>
        ) : null}
        <SaveRow state={state} controller={controller} step="split" changed={changed} blocked={off} />
      </form>
      <DesignAlerts state={state} controller={controller} step="split" />
    </section>
  );
}
