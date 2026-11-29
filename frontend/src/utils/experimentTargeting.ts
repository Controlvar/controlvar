/**
 * Reading an experiment's stored `targeting_rules` on its page.
 *
 * The rule builder reads and writes one shape, the dashboard's
 * `{logical_operator, groups: [{logical_operator, conditions: [{attribute,
 * operator, value}]}]}`, and `jsonToRules` drops anything else. So a stored
 * value is offered for editing only when the builder can show it exactly as
 * stored and save it back without losing anything; any other value is shown
 * as JSON, and the only change offered is to replace it.
 *
 * What can be edited and what is sent are in utils/targetingWords.ts, which
 * imports no API client, so the visual editor's panel uses the same functions
 * (#1545); they are exported from here too, for the dashboard's imports.
 */
import { ApiError } from '@/services/api';
import { describeTargetingIssue } from '@/components/experiments/new/createErrors';
import { OPERATOR_LABELS, OperatorType, isSegmentOperator } from '@/types/targeting';
import { describeWebsiteCondition, isPlainObject } from '@/utils/targetingWords';

export {
  SEGMENT_NOT_FOUND,
  isEditableTargeting,
  isNoRules,
  isPlainObject,
  targetingPayload,
} from '@/utils/targetingWords';

/**
 * One condition in words: `country is one of US, CA`; a website detail as
 * "Device type is Phone" (`describeWebsiteCondition`).
 *
 * `segmentName` turns a segment condition's id into what to show for it (the
 * segment's name); without it the id is shown, as it is until names arrive.
 * The visual editor's panel has the same function in utils/targetingWords.ts,
 * held equal to this one by the panel's tests (panel-audience.test.tsx).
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

/** How a condition still in the rule builder names a part not filled in yet. */
export const ATTRIBUTE_NOT_SET = '(attribute not set)';
export const VALUE_NOT_SET = '(value not set)';

/**
 * A condition still in the rule builder, in words: `describeCondition`, with
 * a blank attribute or value named as not set. Blank means what
 * `validateRules` refuses (an attribute of spaces; a value of null or "" for
 * an operator that takes one), so the creation that follows says what to fix.
 * Rules already stored are described as stored, by `describeCondition`.
 */
export function describeDraftCondition(
  condition: Record<string, unknown>,
  segmentName?: (segmentId: string) => string,
): string {
  const attribute = String(condition.attribute ?? '');
  const value = condition.value;
  const blank = value === null || value === undefined || value === '';
  return describeCondition(
    {
      ...condition,
      attribute: attribute.trim() === '' ? ATTRIBUTE_NOT_SET : attribute,
      value: blank ? VALUE_NOT_SET : value,
    },
    // A value not set is not a segment id to look up.
    blank ? undefined : segmentName,
  );
}

/** "all" for AND (or absent), "any" for OR: how a list of things combines, in words. */
export function combineWord(logicalOperator: unknown): 'all' | 'any' {
  return logicalOperator === 'OR' ? 'any' : 'all';
}

/** What a failed save shows: a heading, and one line per targeting problem when the API named them. */
export interface TargetingSaveError {
  message: string;
  problems?: string[];
}

/** Heading for problems found before the save was sent. */
export const TARGETING_SAVE_INCOMPLETE = 'Finish or remove these conditions before saving:';

/** Heading for rules the API refused (422 on `targeting_rules`). */
export const TARGETING_SAVE_REFUSED = 'The rules were not accepted:';

function targetingProblems(detail: unknown): string[] {
  if (!Array.isArray(detail)) return [];
  return detail
    .filter((item) => {
      const loc = isPlainObject(item) ? item.loc : undefined;
      return Array.isArray(loc) && loc[loc.length - 1] === 'targeting_rules';
    })
    .map((item) => {
      const msg = (item as { msg?: unknown }).msg;
      return describeTargetingIssue(typeof msg === 'string' ? msg : 'not valid');
    });
}

/**
 * The error a failed targeting save shows.
 *
 * - 422 naming `targeting_rules`: each problem in the builder's words
 *   ("Group 1, Condition 2: unknown operator").
 * - 400, 403 and 409: the API's own reason. A refusal for the experiment's
 *   state (400) names the state, one for the role (403) names the role, so
 *   the page does not guess which it was.
 * - anything else: the message the API client built.
 *
 * Deliberately separate from `describeCreateError`, whose 403 and 409 copy is
 * about creating an experiment (the role to create, a key already taken).
 */
export function describeTargetingSaveError(err: unknown): TargetingSaveError {
  if (err instanceof ApiError && err.status === 422) {
    const problems = targetingProblems(err.detail);
    if (problems.length > 0) return { message: TARGETING_SAVE_REFUSED, problems };
  }
  return { message: err instanceof Error && err.message ? err.message : 'Could not save the rules.' };
}
