import { useEffect, useRef } from "react";
import { OffSiteWarnings } from "@/components/experiments/OffSiteWarnings";
import { pageChangesText, splitWords } from "@/components/experiments/visualDraft";
import { offSiteWarnings, siteHosts } from "@/utils/offSite";
import { SEGMENT_NOT_FOUND } from "@/utils/targetingWords";
import { AudienceWords } from "./AudienceStep";
import type { PanelController, PanelState } from "./controller";
import { audienceFrom, goalWarnings, idListNames, segmentIds, startBlockers, type StartBlocker } from "./design";
import { StepHeading } from "./StepParts";
import {
  ANALYSIS_TEXT,
  BLOCKERS_HEADING,
  GROUP_LINE,
  hiddenInText,
  holdoutText,
  ID_LIST_PERSON_TEXT,
  idListText,
  METRICS_LINE,
  NO_CHANGES_START,
  NO_METRIC_START,
  notFoundInText,
  PREVIEW_EACH,
  REVIEW_AND_START,
  SPLIT_LINE,
  STEP_NAMES,
  SUCCESS_LINE,
  WARNINGS_HEADING,
  WHO_CAN_JOIN_LINE,
} from "./texts";

type Open = Extract<PanelState, { phase: "open" }>;

const BLOCKER_TEXT: Record<StartBlocker, string> = { no_metric: NO_METRIC_START, no_changes: NO_CHANGES_START };

/**
 * Start (#1545): the design as saved, in the experiment page's words; what
 * would keep it from starting; what to check; and two links to the
 * experiment's page in Controlvar, which previews each variant and starts
 * the experiment. The panel itself never starts it, and offers no preview
 * link of its own.
 */
export function StartStep({ state, controller }: { state: Open; controller: PanelController }) {
  const heading = useRef<HTMLHeadingElement>(null);
  const audience = audienceFrom(state.design.targeting);
  const namesSegments = segmentIds(audience).length > 0;
  useEffect(() => {
    heading.current?.focus();
    // Segment names, and which are customer ID lists, for Who can join.
    if (namesSegments) controller.loadSegments();
  }, [controller, namesSegments]);

  const design = state.design;
  const blockers = startBlockers(design, state.variants);
  const primary = design.metrics.find((metric) => metric.is_primary) ?? design.metrics[0] ?? null;
  const segmentName = (id: string): string =>
    state.segments.items.find((item) => item.id === id)?.name ?? `${id} ${SEGMENT_NOT_FOUND}`;
  const warnings = [
    ...design.goals.flatMap((goal) =>
      goalWarnings(goal, state.variants, (variant) => variant.changes, state.reports).map((warning) =>
        warning.kind === "hidden" ? hiddenInText(warning.variant) : notFoundInText(warning.variant),
      ),
    ),
    ...idListNames(audience, state.segments.items).flatMap((name) => [idListText(name), ID_LIST_PERSON_TEXT]),
  ];
  const experimentPage = `/experiments/${encodeURIComponent(state.experiment.id)}`;
  // Off-site links and images, from the changes as saved (the experiment page's own helper).
  const changed = state.variants.filter((variant) => !variant.isControl).map((variant) => ({ name: variant.name, changes: variant.changes }));
  const offSite = offSiteWarnings(changed, siteHosts(state.pages, design.editorUrl));

  return (
    <section aria-labelledby="visual-editor-start" className="mt-4">
      <StepHeading id="visual-editor-start" ref={heading} text={STEP_NAMES.start} />
      <div className="mt-2 space-y-2 text-sm text-gray-900" data-testid="visual-editor-start-summary">
        <div>
          <p>{WHO_CAN_JOIN_LINE}</p>
          <AudienceWords stored={design.targeting} segmentName={segmentName} />
        </div>
        <p>
          {SPLIT_LINE} {splitWords(state.variants.map((variant) => ({ name: variant.name, traffic_allocation: variant.share })))}
        </p>
        {design.group !== null ? (
          <p>
            {GROUP_LINE} {design.group.name}
          </p>
        ) : null}
        {design.holdout !== null ? <p>{holdoutText(design.holdout)}</p> : null}
        <ul className="list-disc pl-5">
          {state.variants
            .filter((variant) => !variant.isControl)
            .map((variant) => (
              <li key={variant.name}>
                {variant.name}: {pageChangesText(variant.changes.length)}
              </li>
            ))}
        </ul>
        {design.metrics.length > 0 ? (
          <p>
            {METRICS_LINE} {design.metrics.map((metric) => metric.name).join(", ")}
          </p>
        ) : null}
        {primary !== null ? (
          <p>
            {SUCCESS_LINE} {primary.name}
          </p>
        ) : null}
        <p>{ANALYSIS_TEXT}</p>
      </div>
      {blockers.length > 0 ? (
        <section aria-labelledby="visual-editor-blockers" className="mt-3">
          <h4 id="visual-editor-blockers" className="text-sm font-semibold">
            {BLOCKERS_HEADING}
          </h4>
          <ul className="list-disc pl-5 text-sm text-gray-900" data-testid="visual-editor-blockers">
            {blockers.map((blocker) => (
              <li key={blocker}>{BLOCKER_TEXT[blocker]}</li>
            ))}
          </ul>
        </section>
      ) : null}
      {warnings.length > 0 || offSite.length > 0 ? (
        <section aria-labelledby="visual-editor-warnings" className="mt-3">
          <h4 id="visual-editor-warnings" className="text-sm font-semibold">
            {WARNINGS_HEADING}
          </h4>
          <OffSiteWarnings variants={changed} pages={state.pages} editorUrl={design.editorUrl} className="text-sm text-gray-900" />
          {warnings.length > 0 ? (
            <ul className="list-disc pl-5 text-sm text-gray-900" data-testid="visual-editor-start-warnings">
              {warnings.map((warning, index) => (
                <li key={index}>{warning}</li>
              ))}
            </ul>
          ) : null}
        </section>
      ) : null}
      <p className="mt-3 flex flex-wrap gap-3 text-sm">
        <a href={experimentPage} target="_blank" rel="noopener noreferrer" className="text-blue-700 underline">
          {PREVIEW_EACH}
        </a>
        <a href={experimentPage} target="_blank" rel="noopener noreferrer" className="text-blue-700 underline">
          {REVIEW_AND_START}
        </a>
      </p>
    </section>
  );
}
