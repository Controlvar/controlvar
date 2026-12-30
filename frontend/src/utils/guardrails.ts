/**
 * Guardrails (beta, #2218) as the dashboard sets and shows them: a metric's on
 * the experiment forms and page, a rollout schedule's on the flag page.
 *
 * Everything here is fixed text and pure functions. The words of each state
 * and reason are the dashboard's own, worded as the API's alerts word them;
 * nothing the server sends is shown but numbers, names it stores and times.
 */
import { unknownValueText, type GuardrailSettings, type MetricGuardrail } from '@/types/experiments';
import type { RolloutGuardrail } from '@/services/featureFlags';
import type { LibraryMetric } from '@/services/metricLibrary';
import type { RolloutGuardrailSettings } from '@/services/rolloutSchedules';
import { parseApiTimestamp } from '@/utils/apiTimestamp';

// --- the settings --------------------------------------------------------------

/** A metric guardrail's actions, in the order offered; `GuardrailSettings.action` in the API. */
export const METRIC_GUARDRAIL_ACTIONS = ['alert', 'pause'] as const;
/** A rollout guardrail's actions, in the order offered; `RolloutGuardrailSettings.action` in the API. */
export const ROLLOUT_GUARDRAIL_ACTIONS = ['alert', 'roll_back'] as const;
/**
 * The metric types a rollout guardrail takes: equal to the API's
 * `RolloutGuardrailSettings.metric_type` enum, which the server builds from
 * the tuple it refuses every other type with (a test holds the two equal).
 * A request sends its one member; a second would need the form to hold a type.
 */
export const ROLLOUT_GUARDRAIL_METRIC_TYPES = ['conversion'] as const;
/** The action every new guardrail starts with, in both forms. */
export const DEFAULT_GUARDRAIL_ACTION = 'alert';

export type MetricGuardrailAction = (typeof METRIC_GUARDRAIL_ACTIONS)[number];
export type RolloutGuardrailAction = (typeof ROLLOUT_GUARDRAIL_ACTIONS)[number];

export const METRIC_ACTION_LABELS: Record<MetricGuardrailAction, string> = {
  alert: 'Alert only',
  pause: 'Alert and pause the experiment',
};
export const ROLLOUT_ACTION_LABELS: Record<RolloutGuardrailAction, string> = {
  alert: 'Alert only',
  roll_back: 'Alert and roll back',
};

/** The metric types whose guardrail can only alert (the API refuses `pause` on them). */
export const MEAN_METRIC_TYPES = ['revenue', 'count', 'duration', 'custom'];

export function isMeanMetricType(metricType: string): boolean {
  return MEAN_METRIC_TYPES.includes(metricType);
}

/** The API's bounds. */
export const MAX_HARM_PERCENT_MAX = 100;
export const MIN_USERS_MIN = 100;
export const MIN_USERS_MAX = 1_000_000;
/** `min_users` as a new guardrail's box holds it. */
export const MIN_USERS_DEFAULT_TEXT = '1000';
/** At most this many guardrails per rollout schedule. */
export const ROLLOUT_GUARDRAILS_MAX = 10;

// --- the form's words ----------------------------------------------------------

export const GUARDRAIL_BOX_LABEL = 'Guardrail (beta)';
export const ACTION_LEGEND = 'When it is breached';
export const METRIC_THRESHOLD_LABEL = 'Breached when it is more than this much worse than control (%)';
export const ROLLOUT_THRESHOLD_LABEL = 'Breached when it is more than this much worse with the flag on than off (%)';
export const METRIC_MIN_USERS_LABEL = 'Users each variant needs first';
export const ROLLOUT_MIN_USERS_LABEL = 'Users each group needs first';
export const ROLLOUT_GUARDRAILS_LEGEND = 'Guardrails (beta)';
export const ROLLOUT_GUARDRAIL_TYPE_LINE = 'Conversion: the share of users who send the event.';
export const ADD_GUARDRAIL = '+ Add guardrail';

/** Names both rules the threshold box reads with: the range, and digits with at most four after the point. */
export const THRESHOLD_REFUSAL =
  'Enter a number from 0 to 100 in digits, with a digit before any point and at most four after it, such as 2, 0.5 or 2.25.';
export const MIN_USERS_REFUSAL = 'Enter a whole number from 100 to 1,000,000.';
export const MEAN_METRIC_ALERT_ONLY =
  'A guardrail on a revenue, count, duration or custom metric can only alert for now.';
export const BANDIT_NO_GUARDRAIL = 'A bandit experiment cannot have a guardrail.';
export const GUARDRAILS_TOO_MANY = 'A rollout schedule takes at most 10 guardrails.';
export const GUARDRAIL_NAME_REQUIRED = 'Give the guardrail a name.';
export const GUARDRAIL_EVENT_REQUIRED = 'Enter the event a user converts with.';
export const GUARDRAIL_NAME_REFUSED = 'Use a name without < > & or control characters.';
export const GUARDRAIL_NAME_REPEATED = 'Each guardrail of a schedule needs its own name.';
export const METRIC_STAGE_NEEDS_GUARDRAIL = 'A metric-based stage needs a guardrail on its schedule.';
export const METRIC_STAGE_FIRST = "A schedule's first stage cannot be metric-based.";

/** What a metric guardrail counts, under its action choice. */
export const METRIC_WHAT_COUNTS = 'Every event your production keys send counts, browser and mobile keys included.';

/** What a rollout guardrail counts and what its roll back does, under its action choice. */
export const ROLLOUT_WHAT_COUNTS =
  'A guardrail counts the evaluations and events of every production key, browser and mobile keys included. ' +
  'It does not replace the error-rate check. ' +
  "“Alert and roll back” rolls the flag back to its safety configuration's rollback percentage " +
  '(0% by default, which turns the flag off) and pauses the schedule, once, while automatic rollbacks are on ' +
  '(Admin → Safety); while they are off it pauses the schedule and keeps the flag.';

/** Beside Save guardrails. */
export const SAVE_GUARDRAILS_NOTE =
  'Saving replaces every guardrail: each starts again, not checked yet, and one that has acted can act again.';
/** The confirmation of Save guardrails when a stored guardrail has acted. */
export const REARM_CONFIRM =
  "A guardrail that has acted is measured again from the stage's start and can act again at the next check.";
/** A refused Save guardrails, by status. */
export const GUARDRAILS_NEED_PAUSE = 'Pause the schedule to change its guardrails.';
export const GUARDRAILS_NOT_ACCEPTED =
  "The guardrails were not accepted. Check each one's name, event name, threshold (0 to 100) and users (100 to 1,000,000).";
/** A refused create (422), now that it carries guardrails too. */
export const SCHEDULE_NOT_ACCEPTED =
  "The schedule was not accepted. Check each stage's name and target, that targets never go down, " +
  "and each guardrail's name, event name, threshold (0 to 100) and users (100 to 1,000,000).";
/** A refused Activate or Resume (422). */
export const SCHEDULE_NOT_STARTED =
  'The schedule was not started. A metric-based stage needs a guardrail on its schedule, and its first stage ' +
  'cannot be metric-based.';

// --- reading what was typed ----------------------------------------------------

export type NumberParse = { ok: true; value: number } | { ok: false };

/** A threshold: a plain decimal from 0 to 100, at most four places ("2", "2.5", "100"). */
export function parseThreshold(text: string | undefined): NumberParse {
  const t = (text ?? '').trim();
  if (!/^\d{1,3}(\.\d{1,4})?$/.test(t)) return { ok: false };
  const value = Number(t);
  return value <= MAX_HARM_PERCENT_MAX ? { ok: true, value } : { ok: false };
}

/** `min_users`: ASCII digits only, a whole number from 100 to 1,000,000. */
export function parseMinUsers(text: string | undefined): NumberParse {
  const t = (text ?? '').trim();
  if (!/^\d{3,7}$/.test(t)) return { ok: false };
  const value = Number(t);
  return value >= MIN_USERS_MIN && value <= MIN_USERS_MAX ? { ok: true, value } : { ok: false };
}

/** A stored number as its box shows it: the text the form seeds, compared on save. */
export function seedText(value: number): string {
  return String(value);
}

/**
 * The number to send for a box seeded from a stored value: the stored number
 * while the text is the seed (a stored 0.12345 is sent back exactly, never
 * refused), otherwise what the text reads. Null when it was changed to text
 * that does not read.
 */
export function settingFrom(text: string, stored: number | undefined, parse: (t: string) => NumberParse): number | null {
  if (stored !== undefined && text === seedText(stored)) return stored;
  const read = parse(text);
  return read.ok ? read.value : null;
}

// --- read-backs ----------------------------------------------------------------

function users(n: number): string {
  return n.toLocaleString('en-US');
}

/** The direction of harm: lower, or higher for a lower-is-better metric. */
export function worseWord(lowerIsBetter: boolean): 'lower' | 'higher' {
  return lowerIsBetter ? 'higher' : 'lower';
}

/** Under a metric's threshold, once it reads. */
export function metricReadBack(name: string, lowerIsBetter: boolean, threshold: number, minUsers: number | null): string {
  const what = name.trim() || 'this metric';
  const once = minUsers === null ? '' : `, once each variant has ${users(minUsers)} users`;
  return `Breached if ${what} is confidently more than ${threshold}% ${worseWord(lowerIsBetter)} than control in a variant${once}.`;
}

/** Under a rollout guardrail's threshold, once it reads. */
export function rolloutReadBack(eventName: string, lowerIsBetter: boolean, threshold: number, minUsers: number | null): string {
  const what = eventName.trim() ? `the share of users who send “${eventName.trim()}”` : 'its rate';
  const once = minUsers === null ? '' : `, once each group has ${users(minUsers)} users`;
  return `Breached if ${what} is confidently more than ${threshold}% ${worseWord(lowerIsBetter)} with the flag on than off${once}.`;
}

// --- a metric's guardrail in the experiment forms --------------------------------

/** The guardrail fields of a metric row, as the editor shows them (absent fields read from what is stored). */
export interface MetricGuardrailForm {
  on: boolean;
  thresholdText: string;
  action: string;
  minUsersText: string;
}

/** A metric row's guardrail fields, as `MetricFormData` holds them; every one optional. */
export interface MetricGuardrailFields {
  metric_type: string;
  guardrail_on?: boolean;
  guardrail_threshold_text?: string;
  guardrail_action?: string;
  guardrail_min_users_text?: string;
  carried?: { guardrail: GuardrailSettings | null };
}

/**
 * What the row shows: a field it does not hold reads from the stored
 * guardrail (`carried`), else the new guardrail's defaults (blank, alert,
 * 1000). So a row built without these fields shows, and saves, what is stored.
 */
export function metricGuardrailForm(m: MetricGuardrailFields): MetricGuardrailForm {
  const stored = m.carried?.guardrail ?? null;
  return {
    on: m.guardrail_on ?? stored !== null,
    thresholdText: m.guardrail_threshold_text ?? (stored ? seedText(stored.max_harm_percent) : ''),
    action: m.guardrail_action ?? stored?.action ?? DEFAULT_GUARDRAIL_ACTION,
    minUsersText: m.guardrail_min_users_text ?? (stored ? seedText(stored.min_users) : MIN_USERS_DEFAULT_TEXT),
  };
}

export type MetricGuardrailField = 'guardrail_max_harm_percent' | 'guardrail_action' | 'guardrail_min_users';

/**
 * The first problem with a metric row's guardrail, or null. A box still
 * holding its seed is never refused: the stored number goes back as it is.
 */
export function metricGuardrailRowProblem(m: MetricGuardrailFields): { field: MetricGuardrailField; message: string } | null {
  const form = metricGuardrailForm(m);
  if (!form.on) return null;
  const stored = m.carried?.guardrail ?? undefined;
  if (settingFrom(form.thresholdText, stored?.max_harm_percent, parseThreshold) === null) {
    return { field: 'guardrail_max_harm_percent', message: THRESHOLD_REFUSAL };
  }
  if (form.action !== 'alert' && isMeanMetricType(m.metric_type)) {
    return { field: 'guardrail_action', message: MEAN_METRIC_ALERT_ONLY };
  }
  if (settingFrom(form.minUsersText, stored?.min_users, parseMinUsers) === null) {
    return { field: 'guardrail_min_users', message: MIN_USERS_REFUSAL };
  }
  return null;
}

/**
 * The guardrail a metric row sends, or null for none. A setting whose box
 * still holds its seed goes back as stored; one that does not read (only a
 * caller that skipped the check can get here) goes back as stored too, and
 * with nothing stored the row sends what it had: never a guardrail built
 * from text that does not read.
 */
export function metricGuardrailSettings(m: MetricGuardrailFields): GuardrailSettings | null {
  const stored = m.carried?.guardrail ?? null;
  if (m.guardrail_on === undefined) return stored;
  if (!m.guardrail_on) return null;
  const form = metricGuardrailForm(m);
  const threshold = settingFrom(form.thresholdText, stored?.max_harm_percent, parseThreshold) ?? stored?.max_harm_percent;
  const minUsers = settingFrom(form.minUsersText, stored?.min_users, parseMinUsers) ?? stored?.min_users;
  if (threshold === undefined || minUsers === undefined) return stored;
  return { max_harm_percent: threshold, action: form.action as GuardrailSettings['action'], min_users: minUsers };
}

// --- a rollout schedule's guardrails in the schedule form -------------------------

/** One rollout guardrail as the schedule form holds it. */
export interface RolloutGuardrailDraft {
  name: string;
  event_name: string;
  lower_is_better: boolean;
  threshold: string;
  action: string;
  min_users: string;
  /** The stored guardrail it was read from: an untouched box sends its number back. */
  stored?: Pick<RolloutGuardrailSettings, 'max_harm_percent' | 'min_users'>;
  /**
   * The library metric's name, when a pick from the metric library filled it:
   * shown under it while the form is open. It travels with the guardrail, so
   * a removal above it cannot move the line to another one; it is never sent.
   */
  fromLibrary?: string;
}

export const EMPTY_ROLLOUT_GUARDRAIL: RolloutGuardrailDraft = {
  name: '',
  event_name: '',
  lower_is_better: false,
  threshold: '',
  action: DEFAULT_GUARDRAIL_ACTION,
  min_users: MIN_USERS_DEFAULT_TEXT,
};

/** A stored rollout guardrail as the form holds it. */
export function rolloutGuardrailDraft(stored: RolloutGuardrail): RolloutGuardrailDraft {
  return {
    name: stored.name ?? '',
    event_name: stored.event_name ?? '',
    lower_is_better: stored.lower_is_better === true,
    threshold: seedText(stored.max_harm_percent),
    action: stored.action,
    min_users: seedText(stored.min_users),
    stored: { max_harm_percent: stored.max_harm_percent, min_users: stored.min_users },
  };
}

export type RolloutGuardrailField = 'name' | 'event_name' | 'threshold' | 'action' | 'min_users';

export interface RolloutGuardrailProblem {
  index: number;
  field: RolloutGuardrailField;
  message: string;
}

/** A name holds no control character and none of < > &, as the API holds it. */
function nameRefused(name: string): boolean {
  for (const char of name) {
    const code = char.codePointAt(0) ?? 0;
    if (char === '<' || char === '>' || char === '&' || code < 0x20 || (code >= 0x7f && code <= 0x9f)) return true;
  }
  return false;
}

/** Every problem the API would refuse in the list, found before any request. */
export function checkRolloutGuardrails(drafts: RolloutGuardrailDraft[]): RolloutGuardrailProblem[] {
  const problems: RolloutGuardrailProblem[] = [];
  const seen = new Set<string>();
  drafts.forEach((d, index) => {
    const name = d.name.trim();
    if (name === '') problems.push({ index, field: 'name', message: GUARDRAIL_NAME_REQUIRED });
    else if (nameRefused(name)) problems.push({ index, field: 'name', message: GUARDRAIL_NAME_REFUSED });
    else if (seen.has(name)) problems.push({ index, field: 'name', message: GUARDRAIL_NAME_REPEATED });
    seen.add(name);
    if (d.event_name.trim() === '') problems.push({ index, field: 'event_name', message: GUARDRAIL_EVENT_REQUIRED });
    if (settingFrom(d.threshold, d.stored?.max_harm_percent, parseThreshold) === null) {
      problems.push({ index, field: 'threshold', message: THRESHOLD_REFUSAL });
    }
    if (!(ROLLOUT_GUARDRAIL_ACTIONS as readonly string[]).includes(d.action)) {
      problems.push({ index, field: 'action', message: GUARDRAILS_NOT_ACCEPTED });
    }
    if (settingFrom(d.min_users, d.stored?.min_users, parseMinUsers) === null) {
      problems.push({ index, field: 'min_users', message: MIN_USERS_REFUSAL });
    }
  });
  if (drafts.length > ROLLOUT_GUARDRAILS_MAX) {
    problems.push({ index: ROLLOUT_GUARDRAILS_MAX, field: 'name', message: GUARDRAILS_TOO_MANY });
  }
  return problems;
}

/** One guardrail as a create or a `PUT` sends it: all seven settings. Call it on a list the check found nothing in. */
export function rolloutGuardrailRequest(d: RolloutGuardrailDraft): RolloutGuardrailSettings {
  return {
    name: d.name.trim(),
    event_name: d.event_name.trim(),
    metric_type: ROLLOUT_GUARDRAIL_METRIC_TYPES[0],
    lower_is_better: d.lower_is_better,
    max_harm_percent: settingFrom(d.threshold, d.stored?.max_harm_percent, parseThreshold) as number,
    action: d.action as RolloutGuardrailSettings['action'],
    min_users: settingFrom(d.min_users, d.stored?.min_users, parseMinUsers) as number,
  };
}

// --- a rollout guardrail filled from the metric library (beta) --------------------

/**
 * How a rollout guardrail takes each field of a library metric
 * (`LibraryMetricResponse`): copied into the new guardrail; offered only when
 * null; not copied; or the library's own record. A test holds every field of
 * the API's schema in exactly one of these.
 */
export const ROLLOUT_LIBRARY_FIELDS = {
  carried: ['name', 'event_name', 'metric_type', 'lower_is_better'],
  // #2599: a delay, a lookback, a lost definition and a ratio's or a funnel's definition
  // are not a rollout guardrail's either.
  offeredOnlyWhenNull: [
    'conversion_window_hours',
    'delay_hours',
    'lookback_hours',
    'unavailable_reason',
    'definition',
  ],
  notCarried: ['description'],
  record: ['id', 'archived', 'archived_at', 'experiment_count', 'created_at', 'updated_at'],
} as const;

/**
 * Whether the schedule form offers a library metric: not archived, no
 * conversion window, delay or lookback, a definition the server still has,
 * and a type a rollout guardrail takes.
 */
export function offeredForRollout(metric: LibraryMetric): boolean {
  return (
    !metric.archived &&
    metric.conversion_window_hours === null &&
    (metric.delay_hours ?? null) === null &&
    (metric.lookback_hours ?? null) === null &&
    (metric.unavailable_reason ?? null) === null &&
    (metric.definition ?? null) === null &&
    (ROLLOUT_GUARDRAIL_METRIC_TYPES as readonly string[]).includes(metric.metric_type)
  );
}

/**
 * A new guardrail filled from a library metric: its name, event and whether
 * lower is better; the threshold blank, Alert only and 1000 users, as any new
 * guardrail. The description is not copied, and no link to the library
 * metric is kept or sent: the guardrail is a copy.
 */
export function rolloutGuardrailFromLibrary(metric: LibraryMetric): RolloutGuardrailDraft {
  return {
    ...EMPTY_ROLLOUT_GUARDRAIL,
    name: metric.name,
    event_name: metric.event_name,
    lower_is_better: metric.lower_is_better,
    fromLibrary: metric.name,
  };
}

// --- the last check, in words ----------------------------------------------------

export type GuardrailState = 'not_measured' | 'no_breach' | 'breached';

/** Each state's label. No breach is an absence of evidence, never a verdict that the change is fine. */
export const STATE_LABELS: Record<GuardrailState, string> = {
  not_measured: 'Not measured',
  no_breach: 'No breach so far',
  breached: 'Breached',
};

export const EVALUATED_LOCALLY_SENTENCE =
  'This flag is evaluated in your app (local evaluation or a relay), which reports counts without user ids, ' +
  'so users with and without it cannot be compared.';

/** What `reading` holds, as far as the page reads it. */
interface Reading {
  control_users?: number | null;
  control_largest_user_share?: number | null;
  newest_event_at?: string | null;
  treatments?: Array<{
    variant_name?: string;
    users?: number | null;
    mean?: number | null;
    difference?: number | null;
    relative_difference_percent?: number | null;
    breached?: boolean;
    largest_user_share?: number | null;
  }>;
}

/** A number to three significant figures, as the alerts give it ("3.1", "12.3", "5"). */
function threeFigures(value: number): string {
  return String(Number(value.toPrecision(3)));
}

function groups(reading: Reading): Array<{ name: string; users: number | null | undefined; share: number | null | undefined }> {
  return [
    { name: 'control', users: reading.control_users, share: reading.control_largest_user_share },
    ...(reading.treatments ?? []).map((t) => ({ name: t.variant_name ?? '', users: t.users, share: t.largest_user_share })),
  ];
}

function fewestUsers(reading: Reading | null): number | null {
  if (!reading) return null;
  const counts = groups(reading)
    .map((g) => g.users)
    .filter((n): n is number => typeof n === 'number');
  return counts.length > 0 ? Math.min(...counts) : null;
}

/** A newest event time as the alerts give it: `2026-12-01 09:10 UTC`. */
function utcMinute(value: string): string | null {
  const d = parseApiTimestamp(value);
  if (Number.isNaN(d.getTime())) return null;
  return `${d.toISOString().slice(0, 10)} ${d.toISOString().slice(11, 16)} UTC`;
}

/** What a guardrail's check is read with. */
export interface GuardrailCheckView {
  state: string;
  reason: string | null;
  reading: Record<string, unknown> | null;
  min_users: number;
  max_harm_percent: number;
}

/** The sentences of the `not_measured` reasons that the check writes; `not_checked_yet` is `notCheckedYetSentence`. */
export const NOT_MEASURED_SENTENCES: Record<string, (g: GuardrailCheckView, eventName: string) => string> = {
  too_few_users: (g) => {
    const fewest = fewestUsers(g.reading as Reading | null);
    return fewest === null
      ? `Fewer than ${users(g.min_users)} users in a group so far.`
      : `${users(fewest)} of ${users(g.min_users)} users in each group so far.`;
  },
  evaluated_locally: () => EVALUATED_LOCALLY_SENTENCE,
  no_recent_events: (g, eventName) => {
    const newest = (g.reading as Reading | null)?.newest_event_at;
    const when = newest ? utcMinute(newest) : null;
    return when ? `No “${eventName}” event since ${when}.` : `No “${eventName}” event yet.`;
  },
  no_comparison_group: () => 'There is no control or no treatment with users to compare.',
  control_is_zero: (g) => {
    const treatments = ((g.reading as Reading | null)?.treatments ?? [])
      .map((t) => {
        const value = typeof t.mean === 'number' ? String(Number(t.mean.toPrecision(4))) : 'unknown';
        const count = typeof t.users === 'number' ? users(t.users) : 'unknown';
        return `${t.variant_name ?? ''}: ${count} users, value ${value}`;
      })
      .join('; ');
    const head =
      "The control's value is 0, and the threshold is a share of it, so no treatment is compared until the control has some.";
    return treatments ? `${head} ${treatments}.` : head;
  },
  no_variance: () => 'Every user in a group has the same value, so the groups cannot be compared yet.',
  check_failed: () => 'The last check could not be computed; it runs again at the next check.',
};

/** `not_checked_yet`: what happens before the first check. */
export function notCheckedYetSentence(subject: 'experiment' | 'schedule', active: boolean): string {
  return active
    ? 'the first check runs within 15 minutes.'
    : `checked once the ${subject} is active, every 15 minutes by default.`;
}

export interface StateWords {
  state: GuardrailState | null;
  label: string;
  /** The sentence after the label, or null when there is none to give. */
  sentence: string | null;
}

/**
 * A guardrail's last check in words. An experiment's breach is "than control
 * in <variant>", a schedule's "with the flag on than off". A reason with no
 * sentence here gives none: the label alone, never another state's words.
 */
export function stateWords(
  g: GuardrailCheckView,
  opts: { subject: 'experiment' | 'schedule'; active: boolean; eventName: string },
): StateWords {
  if (g.state === 'breached') {
    const reading = (g.reading ?? {}) as Reading;
    const harmed = (reading.treatments ?? []).find((t) => t.breached) ?? null;
    const relative = harmed?.relative_difference_percent;
    if (!harmed || typeof relative !== 'number' || typeof harmed.difference !== 'number') {
      return {
        state: 'breached',
        label: STATE_LABELS.breached,
        sentence: `worse than the threshold of ${g.max_harm_percent}%.`,
      };
    }
    const direction = harmed.difference < 0 ? 'lower' : 'higher';
    const where =
      opts.subject === 'schedule'
        ? `${direction} with the flag on than off`
        : `${direction} than control in ${harmed.variant_name ?? 'a variant'}`;
    return {
      state: 'breached',
      label: STATE_LABELS.breached,
      sentence: `${threeFigures(Math.abs(relative))}% ${where} (threshold ${g.max_harm_percent}%).`,
    };
  }
  if (g.state === 'no_breach') {
    const fewest = fewestUsers(g.reading as Reading | null);
    return {
      state: 'no_breach',
      label: STATE_LABELS.no_breach,
      sentence:
        fewest === null
          ? 'not worse than the threshold.'
          : `not worse than the threshold at ${users(fewest)} users per group.`,
    };
  }
  if (g.state === 'not_measured') {
    if (g.reason === 'not_checked_yet') {
      return { state: 'not_measured', label: STATE_LABELS.not_measured, sentence: notCheckedYetSentence(opts.subject, opts.active) };
    }
    const sentence = g.reason ? NOT_MEASURED_SENTENCES[g.reason] : undefined;
    return {
      state: 'not_measured',
      label: STATE_LABELS.not_measured,
      sentence: sentence ? sentence(g, opts.eventName) : null,
    };
  }
  return { state: null, label: g.state, sentence: null };
}

/** A mean metric's reading: each group's users and its largest single user's share of the group's total. */
export function meanReadingLine(reading: Record<string, unknown> | null): string | null {
  if (!reading) return null;
  const parts = groups(reading as Reading).map(
    (g) =>
      `${g.name} ${typeof g.users === 'number' ? users(g.users) : 'unknown'} ` +
      `(${typeof g.share === 'number' ? `${threeFigures(g.share * 100)}%` : 'no value'})`,
  );
  return `Users, and the largest single user's share of the group's total: ${parts.join(', ')}.`;
}

/** What an experiment guardrail's act did. */
export function experimentActedLine(actionResult: string | null, actedAt: string): string | null {
  if (actionResult !== 'paused') return null;
  return `It paused the experiment on ${actedAt}. It acts once: starting the experiment again does not pause it again.`;
}

/** What a rollout guardrail's act did, by `action_result`. */
export const ROLLOUT_ACTED_LINES: Record<string, string> = {
  rolled_back: 'It rolled the flag back and paused the schedule.',
  nothing_to_roll_back: 'The flag was already at or below its rollback percentage; it paused the schedule.',
  automatic_rollbacks_off: 'Automatic rollbacks are off (Admin → Safety), so it paused the schedule and kept the flag.',
  failed: 'The rollback failed; it is tried again at the next check.',
};

/** What a guardrail does, in words; an action this dashboard does not know says so. */
const ACTION_WORDS: Record<string, string> = {
  alert: 'Alert only',
  pause: 'Alert and pause',
  roll_back: 'Alert and roll back',
};

function actionWords(action: string): string {
  return ACTION_WORDS[action] ?? unknownValueText('action');
}

/** The settings line of a metric's guardrail on the experiment page. */
export function metricGuardrailLine(g: Pick<MetricGuardrail, 'action' | 'max_harm_percent' | 'min_users'>): string {
  return `Guardrail (beta): ${actionWords(g.action)} when more than ${g.max_harm_percent}% worse than control; ${users(g.min_users)} users per variant first.`;
}

/** The settings line of a rollout guardrail in the schedule view. */
export function rolloutGuardrailLine(g: Pick<RolloutGuardrail, 'event_name' | 'action' | 'max_harm_percent' | 'min_users'>): string {
  return (
    `Event ${g.event_name ?? ''}: ${actionWords(g.action)} when more than ${g.max_harm_percent}% worse with the flag on than off; ` +
    `${users(g.min_users)} users per group first.`
  );
}

/** A metric-based stage's line: what it waits for. */
export function waitsForLine(guardrails: RolloutGuardrail[], active: boolean): string {
  if (guardrails.length === 0) return 'Waits for its guardrails: the schedule has none, so it holds.';
  const parts = guardrails.map((g) => {
    const words = stateWords(g, { subject: 'schedule', active, eventName: g.event_name ?? '' });
    const label = words.label.toLowerCase();
    if (words.state === 'not_measured' && words.sentence) {
      return `${g.name ?? ''}, ${label} (${words.sentence.replace(/\.$/, '')})`;
    }
    return `${g.name ?? ''}, ${label}`;
  });
  return `Waits for its guardrails: ${parts.join('; ')}.`;
}
