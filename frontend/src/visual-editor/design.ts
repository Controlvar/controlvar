/**
 * The visual editor panel's design steps (#1545): what the panel reads of the
 * draft's design from the session's answer; Who can join, the split, the
 * metrics and goals, and what the Start step checks. Pure: nothing here
 * sends, stores or renders anything. A value the server refuses comes back
 * as its own words on Save; the checks made here are the campaign tags'
 * (`campaignTagKept`, held equal to the page script's and the server's own
 * cases by the panel's tests) and the split's total.
 */
import { isKnownMetricType, type Experiment, type ExperimentMetric, type MetricType, type VisualPage } from "@/types/experiments";
import { CAMPAIGN_ATTRIBUTES, isSegmentOperator, type OperatorType, type TargetingRules } from "@/types/targeting";
import { jsonToRules, type OperatorOptions } from "@/utils/targeting";
import { isEditableTargeting, isNoRules, isPlainObject, targetingPayload } from "@/utils/targetingWords";
import {
  buildDesignPayload,
  createInitialFormState,
  formStateFromExperiment,
  type MetricFormData,
} from "@/components/experiments/new/formState";
import type { Change, PanelVariant, PreviewReport } from "./changes";

/** The panel's steps, in order. */
export const STEPS = ["changes", "audience", "split", "metrics", "start"] as const;
export type Step = (typeof STEPS)[number];

/** The steps that save a part of the design (the changes step saves page changes). */
export type DesignStep = "audience" | "split" | "metrics";

/** A goal as the draft stores it: a click on one element, or a visit to a page; each records its metric's event. */
export type Goal = { event_name: string; page: VisualPage } & ({ kind: "click"; selector: string } | { kind: "page_view" });

/** What the panel reads of the draft's design from the session's answer. */
export interface Design {
  /** The design's version, sent with every design save. */
  etag: string | null;
  /** Who can join, as stored. */
  targeting: unknown;
  /** The exclusion group the draft is in. */
  group: { id: string; name: string } | null;
  /** The active global holdout's share, in percent; null when none is active or it is not shown to this user. */
  holdout: number | null;
  /** The metrics as stored, whole. */
  metrics: ExperimentMetric[];
  /** The goals as stored. */
  goals: Goal[];
  /** The page the editor opens. */
  editorUrl: string | null;
  /** What the server lets the editor offer: neither the split's balance nor country yet. */
  capabilities: { balance_within: boolean; country: boolean };
}

function readGoal(value: unknown): Goal | null {
  if (!isPlainObject(value) || typeof value.event_name !== "string" || !isPlainObject(value.page)) return null;
  const page = value.page;
  if (typeof page.url !== "string" || (page.match !== "exact" && page.match !== "prefix")) return null;
  const at: VisualPage = { match: page.match, url: page.url };
  if (value.kind === "click" && typeof value.selector === "string") {
    return { kind: "click", selector: value.selector, event_name: value.event_name, page: at };
  }
  if (value.kind === "page_view") return { kind: "page_view", event_name: value.event_name, page: at };
  return null;
}

/** The draft's design as the session's experiment carries it. */
export function readDesign(experiment: unknown): Design {
  const source = isPlainObject(experiment) ? experiment : {};
  const capabilities = isPlainObject(source.capabilities) ? source.capabilities : {};
  const group = isPlainObject(source.mutual_exclusion_group) ? source.mutual_exclusion_group : null;
  const holdout = isPlainObject(source.holdout) ? source.holdout : null;
  return {
    etag: typeof source.design_etag === "string" ? source.design_etag : null,
    targeting: source.targeting_rules ?? null,
    group: group && typeof group.id === "string" && typeof group.name === "string" ? { id: group.id, name: group.name } : null,
    holdout: holdout && typeof holdout.percentage === "number" ? holdout.percentage : null,
    metrics: Array.isArray(source.metrics) ? (source.metrics.filter(isPlainObject) as unknown as ExperimentMetric[]) : [],
    goals: Array.isArray(source.goals) ? source.goals.map(readGoal).filter((goal): goal is Goal => goal !== null) : [],
    editorUrl: typeof source.editor_url === "string" ? source.editor_url : null,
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

// --- Split ----------------------------------------------------------------------

/**
 * The split as edited: each variant's share as typed, by the variant's name
 * (a variant's id changes with every save of the experiment's variants), and
 * the exclusion group's id, null for none.
 */
export interface SplitForm {
  shares: Record<string, string>;
  group: string | null;
}

export function splitFrom(variants: PanelVariant[], design: Design): SplitForm {
  return {
    shares: Object.fromEntries(variants.map((variant) => [variant.name, String(variant.share)])),
    group: design.group?.id ?? null,
  };
}

/** A share as typed, as a number: blank is 0. */
function share(text: string | undefined): number {
  const value = Number((text ?? "").trim() === "" ? 0 : text);
  return Number.isFinite(value) ? value : NaN;
}

/** What the shares add up to (NaN when one is not a number). */
export function splitTotal(form: SplitForm, variants: PanelVariant[]): number {
  return variants.reduce((sum, variant) => sum + share(form.shares[variant.name]), 0);
}

/** What Save sends for the split: the shares, by the variants' current ids, and the group, each only when it changed. */
export function splitBody(form: SplitForm, variants: PanelVariant[], design: Design): Record<string, unknown> | null {
  const body: Record<string, unknown> = {};
  if (variants.some((variant) => share(form.shares[variant.name]) !== variant.share)) {
    body.variants = variants.map((variant) => ({ id: variant.id, traffic_allocation: share(form.shares[variant.name]) }));
  }
  if (form.group !== (design.group?.id ?? null)) body.mutual_exclusion_group_id = form.group;
  return Object.keys(body).length > 0 ? body : null;
}

/** "Half" for 50, else "<n>%". */
function shareWords(value: number): string {
  return value === 50 ? "Half" : `${value}%`;
}

/** Who takes part, and who sees each variant: what can be said from the holdout, the split and the group. */
export function splitSummary(variants: PanelVariant[], shares: (variant: PanelVariant) => number, holdout: number | null, groupName: string | null): string {
  const parts = [
    holdout !== null && holdout > 0
      ? `Of visitors who match, about ${100 - holdout}% take part (${holdout}% holdout).`
      : "Every visitor who matches takes part.",
    ...variants.filter((variant) => !variant.isControl).map((variant) => `${shareWords(shares(variant))} of them see ${variant.name}.`),
  ];
  if (groupName !== null) parts.push(`The tests in '${groupName}' share them.`);
  return parts.join(" ");
}

/** The summary for the split as edited. */
export function splitFormSummary(form: SplitForm, variants: PanelVariant[], design: Design, groups: { id: string; name: string }[]): string {
  const group = form.group === null ? null : (groups.find((item) => item.id === form.group)?.name ?? (design.group?.id === form.group ? design.group.name : null));
  return splitSummary(variants, (variant) => share(form.shares[variant.name]), design.holdout, group);
}

// --- Metrics and goals -------------------------------------------------------------

/**
 * The metrics as edited, in the experiment page's own form (`MetricFormData`,
 * which keeps every stored field the panel does not show), the planned effect
 * the primary metric carries, and the goals.
 */
export interface MetricsForm {
  rows: MetricFormData[];
  plannedEffect: number | null | undefined;
  goals: Goal[];
}

/** The form for the stored metrics and goals: the experiment page's `formStateFromExperiment`. */
export function metricsFrom(design: Design): MetricsForm {
  const state = formStateFromExperiment({
    name: "",
    variants: [],
    metrics: design.metrics,
    visual_config: null,
    balance_within: null,
  } as unknown as Experiment);
  return { rows: state.metrics, plannedEffect: state.designPlannedEffect, goals: design.goals };
}

/** What Save sends for the metrics and goals: the experiment page's `buildDesignPayload` metrics, and the goals. */
export function metricsBody(form: MetricsForm): { metrics: unknown[]; goals: Goal[] } {
  const state = { ...createInitialFormState(), metrics: form.rows, designPlannedEffect: form.plannedEffect };
  return { metrics: buildDesignPayload(state).metrics, goals: form.goals };
}

/**
 * Whether the form holds a metric whose type this dashboard does not know (a
 * newer server's). Its Save is refused: a save replaces the metrics, so it
 * would drop what this dashboard cannot show.
 */
export function metricsHaveUnknownType(form: MetricsForm): boolean {
  return form.rows.some((row) => !isKnownMetricType(row.metric_type));
}

export function metricsChanged(form: MetricsForm, design: Design): boolean {
  return JSON.stringify(metricsBody(form)) !== JSON.stringify(metricsBody(metricsFrom(design)));
}

const EXPOSURE_EVENTS = new Set(["exposure", "experiment_exposure"]);

/**
 * A new goal's event name, made from its metric's name: lower-case letters,
 * digits and underscores, unique among the draft's metrics, never an
 * exposure's, at most 100 characters.
 */
export function eventNameFor(name: string, taken: string[]): string {
  const base =
    name
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "_")
      .replace(/^_+|_+$/g, "")
      .slice(0, 90)
      .replace(/_+$/, "") || "goal";
  let candidate = base;
  for (let n = 2; taken.includes(candidate) || EXPOSURE_EVENTS.has(candidate); n += 1) candidate = `${base}_${n}`;
  return candidate;
}

function newRow(name: string, eventName: string, primary: boolean): MetricFormData {
  return { name, event_name: eventName, metric_type: "conversion", is_primary: primary, lower_is_better: false, conversion_window_text: "" };
}

/** The form with a metric added (the first becomes the primary one), and its goal when it has one. */
export function withMetric(form: MetricsForm, name: string, goal: { kind: "click"; selector: string; page: VisualPage } | { kind: "page_view"; page: VisualPage } | null, eventName?: string): MetricsForm {
  const event = eventName ?? eventNameFor(name, form.rows.map((row) => row.event_name));
  const primary = !form.rows.some((row) => row.is_primary);
  return {
    ...form,
    rows: [...form.rows, newRow(name, event, primary)],
    goals: goal === null ? form.goals : [...form.goals, { ...goal, event_name: event } as Goal],
  };
}

/** The form without the metric at `index` and its goals; the first metric left becomes primary if that one was. */
export function withoutMetric(form: MetricsForm, index: number): MetricsForm {
  const gone = form.rows[index];
  if (gone === undefined) return form;
  const rows = form.rows.filter((_, i) => i !== index);
  if (gone.is_primary && rows.length > 0 && !rows.some((row) => row.is_primary)) rows[0] = { ...rows[0], is_primary: true };
  const stillMeasured = rows.some((row) => row.event_name === gone.event_name);
  return { ...form, rows, goals: stillMeasured ? form.goals : form.goals.filter((goal) => goal.event_name !== gone.event_name) };
}

export function withRow(form: MetricsForm, index: number, change: Partial<Pick<MetricFormData, "name" | "metric_type">>): MetricsForm {
  return { ...form, rows: form.rows.map((row, i) => (i === index ? { ...row, ...change } : row)) };
}

/** The metric types the step offers. */
export const STEP_METRIC_TYPES: MetricType[] = ["conversion", "count"];

/** The goal a metric records, by its event name. */
export function goalOf(form: MetricsForm, row: MetricFormData): Goal | null {
  return form.goals.find((goal) => goal.event_name === row.event_name) ?? null;
}

/** A page rule's host and path ("shop.example.com", "/thank-you"), or null. */
export function pageParts(page: VisualPage): { host: string; path: string } | null {
  const match = /^https?:\/\/(?:[^/?#@]*@)?([^/?#]*)([^?#]*)/i.exec(page.url);
  return match === null ? null : { host: match[1].toLowerCase(), path: match[2] || "/" };
}

/** Where a click goal is counted: the experiment's page the last preview ran on, else its first page. */
export function clickGoalPage(pages: VisualPage[], at: { host: string; path: string; matches: (page: VisualPage) => boolean } | null): VisualPage | null {
  if (at !== null) {
    const found = pages.find((page) => at.matches(page));
    if (found) return found;
  }
  return pages[0] ?? null;
}

/** What may keep a click goal from being clicked in a variant: the variant hides its element, or its last preview did not find it. */
export interface GoalWarning {
  variant: string;
  kind: "hidden" | "not_found";
}

export function goalWarnings(
  goal: Goal,
  variants: PanelVariant[],
  lists: (variant: PanelVariant) => Change[],
  reports: Record<string, PreviewReport>,
): GoalWarning[] {
  if (goal.kind !== "click") return [];
  const found: GoalWarning[] = [];
  for (const variant of variants.filter((item) => !item.isControl)) {
    const list = lists(variant);
    if (list.some((change) => change.op === "hide" && change.selector === goal.selector)) {
      found.push({ variant: variant.name, kind: "hidden" });
      continue;
    }
    const report = reports[variant.name];
    const missed = report?.results.some(
      (result) => result.outcome === "not_found" && result.index !== null && list[result.index]?.selector === goal.selector,
    );
    if (missed) found.push({ variant: variant.name, kind: "not_found" });
  }
  return found;
}

// --- Start -------------------------------------------------------------------------

/** What keeps the draft, as saved, from starting, in the order the step lists them. */
export type StartBlocker = "no_metric" | "no_changes";

export function startBlockers(design: Design, variants: PanelVariant[]): StartBlocker[] {
  const found: StartBlocker[] = [];
  if (design.metrics.length === 0) found.push("no_metric");
  if (!variants.some((variant) => !variant.isControl && variant.changes.length > 0)) found.push("no_changes");
  return found;
}
