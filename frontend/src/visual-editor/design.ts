/**
 * The visual editor panel's design steps (#1545): Who can join, and what the
 * panel reads of the draft's design from the session's answer. Pure: nothing
 * here sends, stores or renders anything. A value the server refuses comes
 * back as its own words on Save; the one check made here is the campaign
 * tags' (`campaignTagKept`), which src/tests/visual-editor/ holds equal to the
 * page script's and the server's own cases.
 */
import { CAMPAIGN_ATTRIBUTES, isSegmentOperator, type OperatorType, type TargetingRules } from "@/types/targeting";
import { jsonToRules, type OperatorOptions } from "@/utils/targeting";
import { isEditableTargeting, isNoRules, isPlainObject, targetingPayload } from "@/utils/targetingWords";

/** The panel's steps, in order. */
export const STEPS = ["changes", "audience", "split", "metrics", "start"] as const;
export type Step = (typeof STEPS)[number];

/** The steps that save a part of the design (the changes step saves page changes). */
export type DesignStep = "audience" | "split" | "metrics";

/** What the panel reads of the draft's design from the session's answer. */
export interface Design {
  /** The design's version, sent with every design save. */
  etag: string | null;
  /** Who can join, as stored. */
  targeting: unknown;
  /** What the server lets the editor offer: neither the split's balance nor country yet. */
  capabilities: { balance_within: boolean; country: boolean };
}

/** The draft's design as the session's experiment carries it. */
export function readDesign(experiment: unknown): Design {
  const source = isPlainObject(experiment) ? experiment : {};
  const capabilities = isPlainObject(source.capabilities) ? source.capabilities : {};
  return {
    etag: typeof source.design_etag === "string" ? source.design_etag : null,
    targeting: source.targeting_rules ?? null,
    capabilities: {
      balance_within: capabilities.balance_within === true,
      country: capabilities.country === true,
    },
  };
}

// --- Who can join -------------------------------------------------------------

/** What Who can join offers: is, is not, is one of, starts with and contains, and a saved segment's two. */
export const AUDIENCE_OPERATORS: OperatorOptions = {
  only: ["equals", "not_equals", "in", "starts_with", "contains", "in_segment", "not_in_segment"] as OperatorType[],
};

/** Whether the step can show the stored rules in its builder and save them back unchanged. */
export function audienceEditable(stored: unknown): boolean {
  return isEditableTargeting(stored, AUDIENCE_OPERATORS);
}

/** The builder's rules for what is stored: no groups for "everyone". */
export function audienceFrom(stored: unknown): TargetingRules {
  return jsonToRules(isNoRules(stored) || !isPlainObject(stored) ? null : stored);
}

/** What Save sends as `targeting_rules`: the experiment page's own `targetingPayload`. */
export function audienceBody(rules: TargetingRules, stored: unknown): Record<string, unknown> {
  return targetingPayload(rules, stored);
}

/** Whether the rules differ from what is stored. */
export function audienceChanged(rules: TargetingRules, stored: unknown): boolean {
  return JSON.stringify(audienceBody(rules, stored)) !== JSON.stringify(audienceBody(audienceFrom(stored), stored));
}

/** A condition's value as the items it holds: a list as it is, a comma-separated text split as the server splits it. */
function items(value: unknown): string[] {
  if (Array.isArray(value)) return value.map(String);
  if (value === null || value === undefined) return [];
  return String(value)
    .split(",")
    .map((item) => item.trim())
    .filter((item) => item !== "");
}

function conditionsOf(rules: TargetingRules): { attribute: string; operator: string; value: unknown }[] {
  return rules.groups.flatMap((group) => group.conditions);
}

/** A campaign tag as the page script records it and the server keeps it: letters, digits and . _ ~ -, 1 to 100 of them. */
const CAMPAIGN_TAG = /^[A-Za-z0-9._~-]{1,100}$/;

export function campaignTagKept(tag: string): boolean {
  return CAMPAIGN_TAG.test(tag);
}

/** Whether any condition names a campaign detail. */
export function usesCampaign(rules: TargetingRules): boolean {
  return conditionsOf(rules).some((condition) => CAMPAIGN_ATTRIBUTES.includes(condition.attribute));
}

/** Whether a campaign condition holds a tag no visit is ever recorded with, so it can never match. */
export function campaignProblem(rules: TargetingRules): boolean {
  return conditionsOf(rules).some(
    (condition) =>
      CAMPAIGN_ATTRIBUTES.includes(condition.attribute) && items(condition.value).some((tag) => !campaignTagKept(tag)),
  );
}

/** The segment ids the rules name. */
export function segmentIds(rules: TargetingRules): string[] {
  const ids = conditionsOf(rules)
    .filter((condition) => isSegmentOperator(condition.operator) && typeof condition.value === "string" && condition.value !== "")
    .map((condition) => condition.value as string);
  return Array.from(new Set(ids));
}

/** The names of the customer ID lists the rules name, each once, in the rules' order. */
export function idListNames(rules: TargetingRules, segments: { id: string; name: string; kind: string }[]): string[] {
  return segmentIds(rules).flatMap((id) => {
    const segment = segments.find((item) => item.id === id);
    return segment && segment.kind === "id_list" ? [segment.name] : [];
  });
}

/** Whether the stored audience is phones only: its one condition is Device type is Phone. */
export function phonesOnly(stored: unknown): boolean {
  if (isNoRules(stored) || !audienceEditable(stored)) return false;
  const rules = audienceFrom(stored);
  const conditions = conditionsOf(rules);
  if (rules.groups.length !== 1 || conditions.length !== 1) return false;
  const [only] = conditions;
  if (only.attribute !== "web_device") return false;
  if (only.operator === "equals") return only.value === "phone";
  return only.operator === "in" && JSON.stringify(items(only.value)) === JSON.stringify(["phone"]);
}
