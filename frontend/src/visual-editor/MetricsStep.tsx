import { useEffect, useRef, useState } from "react";
import { describePage } from "@/components/experiments/visualDraft";
import { isKnownMetricType, METRIC_TYPE_LABELS, type MetricType, UNKNOWN_METRIC_SAVE_REFUSAL, unknownMetricLine } from "@/types/experiments";
import { stepsLine, stepsShown } from "@/utils/funnel";
import type { PanelController, PanelState } from "./controller";
import { goalOf, goalWarnings, metricsChanged, metricsHaveUnknownType, pageParts, STEP_METRIC_TYPES, type Goal } from "./design";
import { PickSection } from "./PickSection";
import { BUTTON, DesignAlerts, FIELD, LABEL, SaveRow, StepHeading } from "./StepParts";
import {
  ADD,
  ADD_METRIC_LABEL,
  CLICK_GOAL_TEXT,
  CLICK_TYPE_WORDS,
  EVENT_METRIC,
  EVENT_TYPE_WORDS,
  eventGoalText,
  hiddenInText,
  METRIC_NAME_LABEL,
  NO_METRICS_TEXT,
  notFoundInText,
  PAGE_GOAL,
  PAGE_TYPE_WORDS,
  pageGoalNote,
  pageGoalText,
  PRIMARY_METRIC,
  REMOVE,
  STEP_NAMES,
} from "./texts";

type Open = Extract<PanelState, { phase: "open" }>;

/** What each type counts, in the words for what the metric's goal records. */
function typeWords(goal: Goal | null): Record<"conversion" | "count", string> {
  if (goal === null) return EVENT_TYPE_WORDS;
  return goal.kind === "click" ? CLICK_TYPE_WORDS : PAGE_TYPE_WORDS;
}

/**
 * Metrics (#1545): what counts as success. A metric is a click on the page
 * (picked on the page, then [Use this click]), a page someone visits, or an
 * event the site already sends. Each click goal says when a variant hides
 * its element or its last preview did not find it. Save sends the metrics
 * and goals together, every stored field the step does not show included,
 * and nothing else.
 */
export function MetricsStep({ state, controller }: { state: Open; controller: PanelController }) {
  const heading = useRef<HTMLHeadingElement>(null);
  const [page, setPage] = useState(0);
  const [eventName, setEventName] = useState("");
  useEffect(() => {
    heading.current?.focus();
  }, []);

  const disabled = state.readOnly !== null || state.designSaving !== null || state.conflict !== null;
  const form = state.metrics;
  const changed = metricsChanged(form, state.design);
  const lists = (variant: Open["variants"][number]) => state.drafts[variant.id] ?? variant.changes;

  return (
    <section aria-labelledby="visual-editor-metrics" className="mt-4">
      <StepHeading id="visual-editor-metrics" ref={heading} text={STEP_NAMES.metrics} />
      <section aria-labelledby="visual-editor-add-metric" className="mt-2">
        <h4 id="visual-editor-add-metric" className="text-sm font-semibold">
          {ADD_METRIC_LABEL}
        </h4>
        <PickSection state={state} controller={controller} goal />
        {state.pages.length > 0 ? (
          <form
            className="mt-3"
            onSubmit={(event) => {
              event.preventDefault();
              const chosen = state.pages[page];
              if (chosen) controller.addPageGoal(chosen);
            }}
          >
            <label className={LABEL}>
              {PAGE_GOAL}
              <select className={FIELD} value={page} disabled={disabled} onChange={(event) => setPage(Number(event.target.value))}>
                {state.pages.map((item, index) => (
                  <option key={`${index}-${item.url}`} value={index}>
                    {describePage(item)}
                  </option>
                ))}
              </select>
            </label>
            <button type="submit" className={`mt-2 ${BUTTON}`} disabled={disabled}>
              {ADD}
            </button>
          </form>
        ) : null}
        <form
          className="mt-3"
          onSubmit={(event) => {
            event.preventDefault();
            controller.addEventMetric(eventName);
            if (eventName.trim() !== "") setEventName("");
          }}
        >
          <label className={LABEL}>
            {EVENT_METRIC}
            <input type="text" className={FIELD} value={eventName} readOnly={disabled} onChange={(event) => setEventName(event.target.value)} />
          </label>
          <button type="submit" className={`mt-2 ${BUTTON}`} disabled={disabled || eventName.trim() === ""}>
            {ADD}
          </button>
        </form>
      </section>
      <form onSubmit={(event) => event.preventDefault()} noValidate aria-labelledby="visual-editor-metrics" className="mt-4">
        {form.rows.length === 0 ? <p className="text-sm text-gray-700">{NO_METRICS_TEXT}</p> : null}
        <ul className="space-y-3" aria-label={STEP_NAMES.metrics}>
          {form.rows.map((row, index) => {
            const goal = goalOf(form, row);
            const words = typeWords(goal);
            const warnings = goal === null ? [] : goalWarnings(goal, state.variants, lists, state.reports);
            const where = goal?.kind === "page_view" ? pageParts(goal.page) : null;
            return (
              <li key={`${index}-${row.event_name}`} className="rounded border border-gray-300 p-2 text-sm text-gray-900" data-testid="visual-editor-metric">
                <label className="block">
                  {METRIC_NAME_LABEL}
                  <input
                    type="text"
                    className={FIELD}
                    value={row.name}
                    readOnly={disabled || !isKnownMetricType(row.metric_type)}
                    onChange={(event) => controller.editMetric(index, { name: event.target.value })}
                  />
                </label>
                <p className="mt-1 text-gray-700">
                  {row.metric_type === "funnel" ? stepsLine(stepsShown(row.steps, row.event_name)) : goal === null ? eventGoalText(row.event_name) : goal.kind === "click" ? CLICK_GOAL_TEXT : pageGoalText(goal.page.url)}
                </p>
                {row.is_primary ? <p className="mt-1 font-medium">{PRIMARY_METRIC}</p> : null}
                {!isKnownMetricType(row.metric_type) ? (
                  <p className="mt-1" data-testid="visual-editor-metric-unknown">
                    {unknownMetricLine(row.metric_type)}
                  </p>
                ) : STEP_METRIC_TYPES.includes(row.metric_type) ? (
                  <fieldset className="mt-1">
                    <legend className="sr-only">{`${row.name}: what it counts`}</legend>
                    {(STEP_METRIC_TYPES as ("conversion" | "count")[]).map((type) => (
                      <label key={type} className="mt-1 flex items-center gap-2">
                        <input
                          type="radio"
                          name={`metric-type-${index}`}
                          checked={row.metric_type === type}
                          disabled={disabled}
                          onChange={() => controller.editMetric(index, { metric_type: type as MetricType })}
                        />
                        {words[type]}
                      </label>
                    ))}
                  </fieldset>
                ) : (
                  <p className="mt-1">{METRIC_TYPE_LABELS[row.metric_type] ?? row.metric_type}</p>
                )}
                {warnings.map((warning) => (
                  <p key={`${warning.variant}-${warning.kind}`} className="mt-1 text-gray-900" data-testid="visual-editor-goal-warning">
                    {warning.kind === "hidden" ? hiddenInText(warning.variant) : notFoundInText(warning.variant)}
                  </p>
                ))}
                {where !== null ? <p className="mt-1 text-gray-700">{pageGoalNote(where.path, where.host)}</p> : null}
                <button
                  type="button"
                  className={`mt-2 ${BUTTON}`}
                  aria-label={`${REMOVE}: ${row.name}`}
                  disabled={disabled || !isKnownMetricType(row.metric_type)}
                  onClick={() => controller.removeMetric(index)}
                >
                  {REMOVE}
                </button>
              </li>
            );
          })}
        </ul>
        <SaveRow
          state={state}
          controller={controller}
          step="metrics"
          changed={changed}
          blocked={metricsHaveUnknownType(state.metrics)}
          blockedWhy={UNKNOWN_METRIC_SAVE_REFUSAL}
        />
      </form>
      <DesignAlerts state={state} controller={controller} step="metrics" />
    </section>
  );
}
