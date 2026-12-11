/**
 * Who can join, read and written without the API client (#1545): whether
 * stored `targeting_rules` can be edited in the rule builder, what the
 * builder's rules are sent as, and a website detail's condition in words.
 * Pure: the experiment page (through utils/experimentTargeting.ts) and the
 * visual editor's panel, which may not import the API client, use these same
 * functions. The panel's `describeCondition` and `combineWord` are copies of
 * experimentTargeting.ts's, held equal to them by the panel's tests.
 *
 * The rule builder reads and writes one shape, the dashboard's
 * `{logical_operator, groups: [{logical_operator, conditions: [{attribute,
 * operator, value}]}]}`, and `jsonToRules` drops anything else. So a stored
 * value is offered for editing only when the builder can show it exactly as
 * stored and save it back without losing anything; any other value is shown
 * as JSON, and the only change offered is to replace it.
 */
import {
  AttributeSuggestion,
  OPERATOR_LABELS,
  OperatorType,
  TargetingRules,
  WEB_ATTRIBUTES,
  WEBSITE_OPERATOR_WORDS,
  isSegmentOperator,
} from '@/types/targeting';
import { getOperatorsForAttribute, OperatorOptions, SEGMENT_ID_PATTERN, rulesToJson } from '@/utils/targeting';

/** A stored `targeting_rules` value, as the API returned it: any JSON. */
type Stored = unknown;

/**
 * `id` is the rule's id: a rule admitting only part of the users it matches
 * picks them by it, and the server gives a starting experiment's rule its own
 * id (#533). The builder does not show it and sends it back unchanged.
 */
const TOP_KEYS = new Set(['logical_operator', 'groups', 'id']);
const GROUP_KEYS = new Set(['id', 'logical_operator', 'conditions']);
const CONDITION_KEYS = new Set(['id', 'attribute', 'operator', 'value']);
const BUILDER_LOGICAL_OPERATORS = new Set(['AND', 'OR']);

export function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function keysWithin(obj: Record<string, unknown>, allowed: Set<string>): boolean {
  return Object.keys(obj).every((key) => allowed.has(key));
}

/** The stored rule id the builder carries through a save: absent, or non-empty text. */
function builderRuleId(value: unknown): boolean {
  return value === undefined || (typeof value === 'string' && value.length > 0);
}

/** A logical operator the builder's AND/OR toggle can show: absent, AND or OR. */
function builderLogicalOperator(value: unknown): boolean {
  return value === undefined || (typeof value === 'string' && BUILDER_LOGICAL_OPERATORS.has(value));
}

/** The operators that take no value; the builder hides the value input and stores null. */
const NO_VALUE_OPERATORS = new Set(['is_null', 'is_not_null']);

/**
 * A value the builder keeps exactly as stored, for this operator.
 *
 * `is_null` / `is_not_null`: only null (the builder stores null for them and
 * `targetingPayload` sends null back). Any other operator: a string, number,
 * boolean or list of strings, never null, because `jsonToRules` turns null
 * into "" and the engine does not treat the two alike (`equals` with a
 * missing attribute matches null and not ""; `contains` and the other text
 * operators never match null and match everything with "").
 * `in_segment` / `not_in_segment`: a segment id (the picker offers nothing else).
 */
function builderValue(operator: string, value: unknown): boolean {
  if (NO_VALUE_OPERATORS.has(operator)) return value === null;
  if (isSegmentOperator(operator)) return typeof value === 'string' && SEGMENT_ID_PATTERN.test(value);
  if (['string', 'number', 'boolean'].includes(typeof value)) return true;
  return Array.isArray(value) && value.every((item) => typeof item === 'string');
}

/**
 * True for the values that mean "no rules, everyone is eligible": `null`,
 * `{}`, and a dashboard value whose `groups` is empty (`{"groups": []}`, with
 * or without a top-level `logical_operator`).
 */
export function isNoRules(value: Stored): boolean {
  if (value === null || value === undefined) return true;
  if (!isPlainObject(value)) return false;
  const keys = Object.keys(value);
  if (keys.length === 0) return true;
  return (
    keysWithin(value, TOP_KEYS) &&
    Array.isArray(value.groups) &&
    value.groups.length === 0 &&
    builderLogicalOperator(value.logical_operator)
  );
}

/**
 * Whether the rule builder can edit `value` without changing what it means.
 *
 * Editable: "no rules" (see `isNoRules`), or a dashboard value whose top-level
 * keys are within {logical_operator, groups, id} (an `id` being non-empty
 * text, which `targetingPayload` sends back unchanged), group keys within {id,
 * logical_operator, conditions} and condition keys within {id, attribute,
 * operator, value}; where every logical operator is AND or OR (the builder
 * has no NOT), every operator is one the builder offers for that attribute,
 * and every value is one it keeps exactly (see `builderValue`).
 *
 * `options` are the page's builder options (`OperatorOptions`): the same ones
 * its dropdown is given, so "an operator the builder offers" means the same
 * thing in both places.
 *
 * Not editable, among others: a top-level `rollout_percentage` (the API
 * accepts it, the builder has no control for it and would drop it), the
 * native `{"rules": [...]}` shape, and a flat `{"country": ["US"]}`.
 */
export function isEditableTargeting(value: Stored, options: OperatorOptions = {}): boolean {
  if (isNoRules(value)) return true;
  if (!isPlainObject(value) || !keysWithin(value, TOP_KEYS)) return false;
  if (!builderRuleId(value.id)) return false;
  if (!builderLogicalOperator(value.logical_operator) || !Array.isArray(value.groups)) return false;
  return value.groups.every((group) => {
    if (!isPlainObject(group) || !keysWithin(group, GROUP_KEYS)) return false;
    if (!builderLogicalOperator(group.logical_operator) || !Array.isArray(group.conditions)) return false;
    if (group.conditions.length === 0) return false;
    return group.conditions.every((condition) => {
      if (!isPlainObject(condition) || !keysWithin(condition, CONDITION_KEYS)) return false;
      const { attribute, operator, value: conditionValue } = condition;
      if (typeof attribute !== 'string' || typeof operator !== 'string') return false;
      if (!getOperatorsForAttribute(attribute, options).includes(operator as OperatorType)) return false;
      return builderValue(operator, conditionValue);
    });
  });
}

/** Shown after a segment id the segment list does not contain. */
export const SEGMENT_NOT_FOUND = '(segment not found)';

/** A website detail by its key (`web_device`), or undefined for any other key. */
export function websiteDetail(key: string): AttributeSuggestion | undefined {
  return WEB_ATTRIBUTES.find((item) => item.value === key);
}

/**
 * A website detail's value by the name the dashboard gives it ("Phone" for
 * `phone`); a value outside the detail's closed set, or of a detail without
 * one, as it is.
 */
export function websiteValueName(key: string, value: string): string {
  return websiteDetail(key)?.values?.find((choice) => choice.value === value)?.label ?? value;
}

/**
 * A website detail's condition in words (#1545): its name, "is" / "is not"
 * or the operator's label, and each value by the name the dashboard gives it:
 * "Device type is Phone", never `web_device equals phone`.
 */
export function describeWebsiteCondition(attribute: string, operator: string, value: unknown): string | null {
  const detail = websiteDetail(attribute);
  if (detail === undefined) return null;
  const label = WEBSITE_OPERATOR_WORDS[operator as OperatorType] ?? OPERATOR_LABELS[operator as OperatorType] ?? operator;
  if (operator === 'is_null' || operator === 'is_not_null') return `${detail.label} ${label}`;
  const named = (item: unknown): string => websiteValueName(attribute, String(item ?? ''));
  const shown = Array.isArray(value) ? value.map(named).join(', ') : named(value);
  return `${detail.label} ${label} ${shown}`;
}

/**
 * One condition in words, for the visual editor's panel: a copy of
 * experimentTargeting.ts's `describeCondition` (which the panel cannot
 * import), held equal to it by the panel's tests.
 */
export function describeCondition(
  condition: Record<string, unknown>,
  segmentName?: (segmentId: string) => string,
): string {
  const attribute = String(condition.attribute ?? '');
  const operator = String(condition.operator ?? '');
  const website = describeWebsiteCondition(attribute, operator, condition.value);
  if (website !== null) return website;
  const label = OPERATOR_LABELS[operator as OperatorType] ?? operator;
  if (operator === 'is_null' || operator === 'is_not_null') return `${attribute} ${label}`;
  const value = condition.value;
  if (segmentName && isSegmentOperator(operator) && typeof value === 'string') {
    return `${attribute} ${label} ${segmentName(value)}`;
  }
  const shown = Array.isArray(value) ? value.join(', ') : String(value ?? '');
  return `${attribute} ${label} ${shown}`;
}

/** "all" for AND (or absent), "any" for OR: for the panel, a copy of experimentTargeting.ts's `combineWord`. */
export function combineWord(logicalOperator: unknown): 'all' | 'any' {
  return logicalOperator === 'OR' ? 'any' : 'all';
}

/**
 * What the page sends as `targeting_rules` for the builder's rules: the
 * dashboard shape without the builder's ids, or `{}` when there are no
 * groups (no rules, everyone is eligible). The stored value's top-level `id`,
 * when it has one, is sent back unchanged: it is the rule's id, which decides
 * who a partial rollout admits (#533).
 *
 * `is_null` / `is_not_null` conditions are sent with `value: null`, as stored:
 * `jsonToRules` reads null as "" for the text input, and this puts it back.
 * So opening and saving untouched rules sends what was stored, apart from two
 * normalisations the API reads identically: the builder's group and condition
 * ids are dropped (nothing below the top level reads an id), and an absent
 * logical operator is written as AND (the API's default).
 */
export function targetingPayload(rules: TargetingRules, stored?: Stored): Record<string, unknown> {
  if (rules.groups.length === 0) return {};
  const json = rulesToJson(rules);
  const ruleId = isPlainObject(stored) && typeof stored.id === 'string' && stored.id ? { id: stored.id } : {};
  return {
    ...ruleId,
    ...json,
    groups: json.groups.map((group) => ({
      ...group,
      conditions: group.conditions.map((condition) =>
        NO_VALUE_OPERATORS.has(condition.operator) ? { ...condition, value: null } : condition,
      ),
    })),
  };
}
