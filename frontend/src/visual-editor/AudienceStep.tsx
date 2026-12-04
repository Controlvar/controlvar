import { useEffect, useRef } from "react";
import { TargetingRuleBuilderCore } from "@/components/targeting/TargetingRuleBuilderCore";
import type { SegmentSource } from "@/components/targeting/SegmentPicker";
import type { Segment } from "@/services/segments";
import { WEB_ATTRIBUTES } from "@/types/targeting";
import { combineWord, describeCondition, isNoRules, isPlainObject, SEGMENT_NOT_FOUND } from "@/utils/targetingWords";
import type { PanelController, PanelState } from "./controller";
import {
  AUDIENCE_OPERATORS,
  audienceChanged,
  audienceEditable,
  campaignProblem,
  idListNames,
  usesCampaign,
} from "./design";
import { DesignAlerts, SaveRow, StepHeading } from "./StepParts";
import {
  AUDIENCE_OUTSIDE_TEXT,
  AUDIENCE_READ_ONLY_TEXT,
  CAMPAIGN_MATCH_TEXT,
  CAMPAIGN_REFUSED_TEXT,
  COUNTRY_OFF_TEXT,
  EVERYONE_ELIGIBLE,
  EVERYONE_TEXT,
  ID_LIST_PERSON_TEXT,
  idListText,
  STEP_NAMES,
} from "./texts";

type Open = Extract<PanelState, { phase: "open" }>;

/**
 * The segments the rule builder offers in the panel: the session's own read
 * (`GET …/current/segments`), made once a condition uses a segment. Each
 * comes without its rules, so whether it may be chosen is the server's
 * `rules_valid`.
 */
function sessionSegments(state: Open, controller: PanelController): (enabled: boolean) => SegmentSource {
  return function useSessionSegments(enabled: boolean): SegmentSource {
    useEffect(() => {
      if (enabled) controller.loadSegments();
    }, [enabled]);
    // `controller` is the page load's one controller: it never changes.
    const valid = new Set(state.segments.items.filter((item) => item.rules_valid).map((item) => item.id));
    return {
      state: state.segments.state,
      segments: state.segments.items.map(
        (item): Segment => ({
          id: item.id,
          name: item.name,
          kind: item.kind === "id_list" ? "id_list" : "rules",
          rules: null,
          status: "active",
          created_at: "",
          updated_at: "",
        }),
      ),
      retry: () => controller.loadSegments(),
      usable: (segment) => valid.has(segment.id),
    };
  };
}

/**
 * Who can join in words, in the experiment page's sentences (RulesSummary)
 * and with the same `describeCondition` and `combineWord`; the panel's tests
 * hold the two texts equal.
 */
export function AudienceWords({ stored, segmentName }: { stored: unknown; segmentName: (id: string) => string }) {
  if (isNoRules(stored) || !isPlainObject(stored)) return <p className="mt-2 text-sm text-gray-900">{EVERYONE_ELIGIBLE}</p>;
  const groups = Array.isArray(stored.groups) ? (stored.groups as Record<string, unknown>[]) : [];
  const conditionList = (group: Record<string, unknown>) => (
    <ul className="mt-1 list-disc pl-5">
      {(Array.isArray(group.conditions) ? (group.conditions as Record<string, unknown>[]) : []).map((condition, ci) => (
        <li key={ci}>{describeCondition(condition, segmentName)}</li>
      ))}
    </ul>
  );
  if (groups.length === 1) {
    return (
      <div className="mt-2 text-sm text-gray-900" data-testid="visual-editor-audience-words">
        <p>People who match {combineWord(groups[0].logical_operator)} of these conditions:</p>
        {conditionList(groups[0])}
      </div>
    );
  }
  return (
    <div className="mt-2 text-sm text-gray-900" data-testid="visual-editor-audience-words">
      <p>People who match {combineWord(stored.logical_operator)} of these groups:</p>
      <ol className="mt-1">
        {groups.map((group, gi) => (
          <li key={gi}>
            <p className="font-medium">
              Group {gi + 1}: {combineWord(group.logical_operator)} of these conditions
            </p>
            {conditionList(group)}
          </li>
        ))}
      </ol>
    </div>
  );
}

/**
 * Who can join (#1545): everyone on the experiment's pages, or visitors who
 * match conditions on the website details, a saved segment or a name the
 * site sends, built with the dashboard's own rule builder. Save sends this
 * step's part of the design and nothing else; the server decides who matches.
 */
export function AudienceStep({ state, controller }: { state: Open; controller: PanelController }) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    heading.current?.focus();
  }, []);

  const stored = state.design.targeting;
  const editable = audienceEditable(stored);
  const disabled = state.readOnly !== null || state.designSaving !== null || state.conflict !== null;
  const changed = audienceChanged(state.audience, stored);
  const refused = campaignProblem(state.audience);
  const lists = idListNames(state.audience, state.segments.items);
  const segmentName = (id: string): string =>
    state.segments.items.find((item) => item.id === id)?.name ?? `${id} ${SEGMENT_NOT_FOUND}`;

  return (
    <section aria-labelledby="visual-editor-audience" className="mt-4">
      <StepHeading id="visual-editor-audience" ref={heading} text={STEP_NAMES.audience} />
      {editable ? (
        <form onSubmit={(event) => event.preventDefault()} noValidate aria-labelledby="visual-editor-audience">
          <TargetingRuleBuilderCore
            value={state.audience}
            onChange={(rules) => controller.setAudience(rules)}
            readOnly={disabled}
            operatorOptions={AUDIENCE_OPERATORS}
            suggestions={WEB_ATTRIBUTES}
            chooseAttribute
            heading={null}
            emptyText={EVERYONE_TEXT}
            useSegments={sessionSegments(state, controller)}
            className="mt-2"
          />
          {usesCampaign(state.audience) ? <p className="mt-2 text-sm text-gray-700">{CAMPAIGN_MATCH_TEXT}</p> : null}
          {refused ? (
            <p className="mt-2 text-sm text-red-800" data-testid="visual-editor-campaign-refused">
              {CAMPAIGN_REFUSED_TEXT}
            </p>
          ) : null}
          {lists.map((name) => (
            <div key={name} className="mt-2 text-sm text-gray-900" data-testid="visual-editor-id-list">
              <p>{idListText(name)}</p>
              <p>{ID_LIST_PERSON_TEXT}</p>
            </div>
          ))}
          {!state.design.capabilities.country ? <p className="mt-2 text-sm text-gray-700">{COUNTRY_OFF_TEXT}</p> : null}
          <SaveRow state={state} controller={controller} step="audience" changed={changed} blocked={refused} />
        </form>
      ) : (
        <>
          <AudienceWords stored={stored} segmentName={segmentName} />
          <p className="mt-2 text-sm text-gray-900">{AUDIENCE_OUTSIDE_TEXT}</p>
        </>
      )}
      {state.readOnly !== null ? <p className="mt-2 text-sm text-gray-900">{AUDIENCE_READ_ONLY_TEXT}</p> : null}
      <DesignAlerts state={state} controller={controller} step="audience" />
    </section>
  );
}
