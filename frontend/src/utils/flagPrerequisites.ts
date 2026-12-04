/**
 * A flag's prerequisites on its page (#2014): the words, the choices a row
 * offers, the body a save sends, and the lines that say a prerequisite holds
 * the flag off. Pure, so the page's tests and the unit tests read the same
 * functions.
 *
 * The list belongs to the flag and applies in every environment; the API
 * (`GET`/`PUT /api/v1/feature-flags/{id}/prerequisites`, beta) takes and
 * answers keys. A requirement is `is: "on"`, or a value the required flag
 * serves while it is on: never its off value.
 */
import { isApiError } from '@/services/api';
import type { FeatureFlag, FlagEnvironmentSettings, FlagPrerequisite } from '@/services/featureFlags';
import { isFlagOn } from '@/services/featureFlags';
import { demoRefusalMessage } from '@/utils/demoMode';
import { FLAG_ENVIRONMENT_LABELS, FlagEnvironment } from '@/utils/flagEnvironments';
import { flagValueType, isValueFlagType, valuesEqual } from '@/utils/flagValues';

/** The most entries a list may have; the API refuses more. */
export const MAX_PREREQUISITES = 10;

// ---------------------------------------------------------------------------
// Words
// ---------------------------------------------------------------------------

export const PREREQUISITES_HEADING = 'Prerequisites';
export const PREREQUISITES_INTRO =
  'This flag is on for a user only while each flag below gives that user what it requires. ' +
  'Prerequisites apply in every environment.';
export const NO_PREREQUISITES = 'No prerequisites.';
/** Outside Production, to a user who may change the flag. */
export const CHANGE_IN_PRODUCTION = 'Change prerequisites in Production.';
export const ADD_PREREQUISITE = 'Add prerequisite';
export const CHOOSE_A_FLAG = 'Choose a flag';
/** A row saved with no flag chosen. */
export const CHOOSE_A_FLAG_FIRST = 'Choose a flag.';
export const AT_MOST_TEN = `A flag can require at most ${MAX_PREREQUISITES} flags.`;
export const SAVE_PREREQUISITES = 'Save prerequisites';
/** Beside Save while the rows differ from the stored list. */
export const NOT_SAVED = 'Not saved';
export const PREREQUISITES_SAVED = 'Prerequisites saved.';
/** A 403 whose detail is not a sentence. */
export const CANNOT_CHANGE = "You cannot change this flag's prerequisites.";
/** A save answered 404 `Not Found`: the API has no such route. */
export const NOT_SAVED_OLDER_API =
  'Prerequisites were not saved: the API that answered is a version without them. ' +
  'Nothing was changed; try again once the upgrade has finished.';
/** The read answered 404 `Not Found`: the API has no such route. */
export const NOT_SHOWN_OLDER_API = 'Prerequisites are not shown: the API that answered is a version without them.';
export const LOAD_FAILED = 'Could not load prerequisites.';
export const PREREQUISITE_OF = 'Prerequisite of:';
export const IS_ON = 'is on';

export function flagSelectLabel(position: number): string {
  return `Prerequisite ${position} flag`;
}

export function requirementSelectLabel(position: number): string {
  return `Prerequisite ${position} requires`;
}

/** Remove's accessible name: the key chosen, or the row's position while none is. */
export function removeLabel(key: string, position: number): string {
  return `Remove prerequisite ${key || position}`;
}

/** A value as a row shows it: JSON, so `"pro"`, `3` and `{...}` read as what they are. */
export function valueText(value: unknown): string {
  return JSON.stringify(value) ?? String(value);
}

/** What a requirement reads as after the key: `is on`, or `serves "pro"`. */
export function requirementText(prerequisite: FlagPrerequisite): string {
  return 'value' in prerequisite ? `serves ${valueText(prerequisite.value)}` : IS_ON;
}

/** `new-checkout is on`, or `new-checkout serves "pro"`. */
export function prerequisiteText(prerequisite: FlagPrerequisite): string {
  return `${prerequisite.key} ${requirementText(prerequisite)}`;
}

/** The API's 404 when the route itself does not exist (a release without prerequisites). */
export function isRouteMissing(err: unknown): boolean {
  return (
    typeof err === 'object' &&
    err !== null &&
    (err as { status?: unknown }).status === 404 &&
    (err as { detail?: unknown }).detail === 'Not Found'
  );
}

/**
 * What a save that failed (other than a 422 placed at its rows) says, as
 * text. The answer's own sentence wherever it sent one: a 403's detail, a
 * 409's `message`, another 404's detail; the fixed sentences only where it
 * sent none, and for the 404 of an API without the routes. Anything else
 * (a 500, no answer, a time-out) is the error's own message.
 */
export function saveFailureText(err: unknown): string {
  const demo = demoRefusalMessage(err);
  if (demo) return demo;
  if (isApiError(err)) {
    const detail = err.detail;
    if (err.status === 403) return typeof detail === 'string' && detail.trim() ? detail : CANNOT_CHANGE;
    if (err.status === 404) {
      if (isRouteMissing(err)) return NOT_SAVED_OLDER_API;
      return typeof detail === 'string' && detail.trim() ? detail : err.message;
    }
    if (err.status === 409 && detail && typeof detail === 'object' && !Array.isArray(detail)) {
      const message = (detail as Record<string, unknown>).message;
      if (typeof message === 'string' && message) return message;
    }
    return err.message;
  }
  return err instanceof Error && err.message ? err.message : 'Failed to save changes';
}

// ---------------------------------------------------------------------------
// Held off
// ---------------------------------------------------------------------------

/** Why a prerequisite holds the flag off for every user in the environment shown. */
export type HeldOffReason = 'archived' | 'not_configured' | 'off';

export function heldOffText(reason: HeldOffReason, key: string, environment: FlagEnvironment): string {
  const label = FLAG_ENVIRONMENT_LABELS[environment];
  if (reason === 'archived') return `Off for every user: its prerequisite ${key} is archived.`;
  if (reason === 'not_configured') return `Off for every user in ${label}: its prerequisite ${key} is not configured there.`;
  return `Off for every user in ${label}: its prerequisite ${key} is off there.`;
}

function isArchived(flag: Pick<FeatureFlag, 'status'>): boolean {
  return typeof flag.status === 'string' && flag.status.toLowerCase() === 'archived';
}

/**
 * Why `required` holds a flag off in `environment`, or null when it does not
 * for everyone. Archiving is the flag's in every environment. Production is
 * read from the flag itself; Staging and Development from its settings
 * there (`settings`), where a flag never set is not configured.
 */
export function heldOffReason(
  required: Pick<FeatureFlag, 'status' | 'is_active'>,
  environment: FlagEnvironment,
  settings: Pick<FlagEnvironmentSettings, 'status' | 'is_active' | 'configured'> | undefined,
): HeldOffReason | null {
  if (isArchived(required)) return 'archived';
  if (environment === 'production') return isFlagOn(required) ? null : 'off';
  if (!settings || !settings.configured) return 'not_configured';
  if (isArchived(settings)) return 'archived';
  return isFlagOn(settings) ? null : 'off';
}

// ---------------------------------------------------------------------------
// Rows and the body a save sends
// ---------------------------------------------------------------------------

/** What a row requires: on, or a value. */
export type Requirement = { on: true } | { on: false; value: unknown };

/** One choice of a row's requirement select. */
export interface RequirementOption {
  /** The select's value: `on`, or `value-<n>`. */
  id: string;
  requirement: Requirement;
  label: string;
}

/** The flag fields the choices are read from: an item of the flag list. */
export type RequiredFlag = Pick<
  FeatureFlag,
  'id' | 'key' | 'name' | 'status' | 'is_active' | 'value_type' | 'on_value' | 'off_value' | 'split' | 'targeting_rules'
>;

/** The rules' own values, where the API reads them: the dashboard shape's `value`, the native shape's rules and default. */
function ruleValues(rules: unknown): unknown[] {
  if (!rules || typeof rules !== 'object' || Array.isArray(rules)) return [];
  const stored = rules as Record<string, unknown>;
  if ('groups' in stored) return 'value' in stored ? [stored.value] : [];
  if (!('rules' in stored)) return [];
  const values: unknown[] = [];
  if (Array.isArray(stored.rules)) {
    for (const rule of stored.rules) {
      if (rule && typeof rule === 'object' && !Array.isArray(rule) && 'value' in rule) {
        values.push((rule as Record<string, unknown>).value);
      }
    }
  }
  const fallback = stored.default_rule;
  if (fallback && typeof fallback === 'object' && !Array.isArray(fallback) && 'value' in fallback) {
    values.push((fallback as Record<string, unknown>).value);
  }
  return values;
}

/**
 * The choices for a row that requires `required`: `is on`, then (for a
 * string, number or json flag) `serves <value>` for each value it serves
 * while on in Production: its on value, its split's values and its rules'
 * own values. Never its off value: a flag serves that while it is off. A
 * boolean flag offers only `is on`.
 *
 * `stored` is the row's stored requirement. A stored value stays a choice,
 * exactly as stored, even when Production does not serve it (the API also
 * accepts a value served in Staging or Development), so a list saved
 * unchanged sends what it read.
 */
export function requirementOptions(required: RequiredFlag | undefined, stored?: Requirement): RequirementOption[] {
  const options: RequirementOption[] = [{ id: 'on', requirement: { on: true }, label: IS_ON }];
  const values: unknown[] = [];
  const add = (value: unknown) => {
    if (value === undefined || value === null) return;
    if (values.some((known) => valuesEqual(known, value))) return;
    values.push(value);
  };
  if (required && isValueFlagType(flagValueType(required))) {
    const candidates: unknown[] = [required.on_value];
    if (Array.isArray(required.split)) {
      for (const part of required.split) candidates.push(part?.value);
    }
    candidates.push(...ruleValues(required.targeting_rules));
    for (const value of candidates) {
      if (required.off_value !== undefined && valuesEqual(value, required.off_value)) continue;
      add(value);
    }
  }
  if (stored && !stored.on) {
    const at = values.findIndex((known) => valuesEqual(known, stored.value));
    if (at >= 0) values[at] = stored.value;
    else values.push(stored.value);
  }
  values.forEach((value, index) =>
    options.push({ id: `value-${index}`, requirement: { on: false, value }, label: `serves ${valueText(value)}` }),
  );
  return options;
}

/** The requirement of a stored entry. */
export function requirementOf(prerequisite: FlagPrerequisite): Requirement {
  return 'value' in prerequisite ? { on: false, value: prerequisite.value } : { on: true };
}

/** The entry a row sends: the key chosen, and `is: "on"` or its value. */
export function entryOf(key: string, requirement: Requirement): FlagPrerequisite {
  return requirement.on ? { key, is: 'on' } : { key, value: requirement.value };
}

/**
 * Whether two lists say the same: the same keys, each with an equal
 * requirement, in any order (the API stores them sorted by key).
 */
export function sameList(a: readonly FlagPrerequisite[], b: readonly FlagPrerequisite[]): boolean {
  if (a.length !== b.length) return false;
  const byKey = (x: FlagPrerequisite, y: FlagPrerequisite) => (x.key < y.key ? -1 : x.key > y.key ? 1 : 0);
  const left = [...a].sort(byKey);
  const right = [...b].sort(byKey);
  return left.every((item, i) => {
    const other = right[i];
    if (item.key !== other.key) return false;
    if ('value' in item) return 'value' in other && valuesEqual(item.value, other.value);
    return !('value' in other);
  });
}

/**
 * A 422's entries placed at their rows: `loc` `["body", "prerequisites", i,
 * field]` goes to row `i`; anything else (the list as a whole) to `other`.
 */
export function placeRefusals(detail: unknown): {
  rows: Record<number, { field: 'key' | 'value'; message: string }[]>;
  other: string[];
} | null {
  if (!Array.isArray(detail)) return null;
  const rows: Record<number, { field: 'key' | 'value'; message: string }[]> = {};
  const other: string[] = [];
  for (const item of detail) {
    if (!item || typeof item !== 'object') continue;
    const { loc, msg } = item as { loc?: unknown; msg?: unknown };
    const message = typeof msg === 'string' ? msg : '';
    if (!message) continue;
    const path = Array.isArray(loc) ? loc : [];
    const index = path[2];
    if (path[0] === 'body' && path[1] === 'prerequisites' && typeof index === 'number' && Number.isInteger(index)) {
      const field = path[3] === 'value' ? 'value' : 'key';
      (rows[index] = rows[index] ?? []).push({ field, message });
    } else {
      other.push(message);
    }
  }
  return { rows, other };
}
