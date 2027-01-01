/**
 * CUPED and winsorization (#2281): an experiment's `variance_reduction_config`,
 * set in the new-experiment form and on a draft's page.
 *
 * - The methods offered are the ones the results apply: None, CUPED (beta) and
 *   Winsorization. `cuped_plus` is computed as `cuped`, so it is not offered; a
 *   stored `cuped_plus` (set through the API) is shown as its own option and
 *   kept by a save that does not choose another.
 * - The new-experiment form sends the setting only when a method is chosen,
 *   with the one value that method reads (`createVarianceReduction`): with
 *   None the create body is the one sent before.
 * - A draft's page sends all four keys (`draftVarianceReductionBody`), because
 *   `PUT /experiments/{id}` replaces the stored setting whole: each value the
 *   form does not show goes back as stored.
 * - The checks are the API's bounds (`VarianceReductionConfig`): a lookback is
 *   a whole number of days from 1 to 90, a percentile a number from 50 to 100.
 */
import { Experiment, ExperimentMetric, VarianceReductionConfigInput } from '@/types/experiments';
import { VarianceReductionMethod } from '@/types/results';
import { percentileOrdinal } from '@/components/results/MetricComparison/MetricComparisonTable';

// --- words ---------------------------------------------------------------------

export const VR_LABEL = 'Variance reduction (beta)';

export const VR_METHOD_LABELS: Record<VarianceReductionMethod, string> = {
  none: 'None',
  cuped: 'CUPED (beta)',
  cuped_plus: 'CUPED+ (computed as CUPED)',
  winsorization: 'Winsorization',
};

export const VR_HELP =
  "CUPED narrows the results' intervals by adjusting for what each user did before they were " +
  'assigned; the results page then has a CUPED (beta) tab. Winsorization caps each user\'s total of ' +
  'a revenue, count, duration or custom metric in every results view; conversion metrics are not ' +
  'capped. Neither can be changed once the experiment leaves draft.';
export const VR_HELP_LINK = 'How CUPED works';

export const LOOKBACK_LABEL = 'History before assignment (days)';
export const LOOKBACK_HELP =
  "Each user's events in this many days before they were assigned are their history. 1 to 90.";
export const LOOKBACK_PROBLEM = 'Enter a whole number of days from 1 to 90.';

export const PERCENTILE_LABEL = 'Cap at percentile';
export const PERCENTILE_HELP =
  "Each user's total above this percentile of the users' totals a results view reads, users with " +
  'none counted as 0, is set to it. 50 to 100; at 100 nothing changes.';
export const PERCENTILE_PROBLEM = 'Enter a percentile from 50 to 100.';

/** Under CUPED in the new-experiment form, which has no metric ids yet. */
export const CREATE_HISTORY_LINE =
  "Each metric's own events are its history. To read another metric's events instead, choose it " +
  "on the experiment's page while it is a draft.";

/** The draft page's section. */
export const VR_HEADING = 'CUPED and winsorization';
export const HISTORY_LABEL = 'History';
export const HISTORY_OWN = "Each metric's own events";
export const HISTORY_HELP = "Whose events are each user's history: each metric's own, or one metric's for every metric.";
/** The History select's entry for a stored metric id that names none of the experiment's metrics. */
export const HISTORY_NOT_A_METRIC = "Not one of this experiment's metrics";
export const STALE_HISTORY =
  "The metric chosen as history is not one of this experiment's metrics, so the CUPED tab cannot adjust.";
export const STALE_HISTORY_ACTION = 'Choose it again.';
export const VR_SAVE = 'Save CUPED settings';
export const VR_SAVING = 'Saving…';
export const VR_SAVED = 'CUPED settings saved.';
export const VR_FIXED = 'Fixed once the experiment leaves draft. Clone it to use other settings.';

/** The Review row's and the single-page summary's clauses. */
export const CUPED_ON = 'CUPED (beta) on';
export const WINSORIZATION_ON = 'Winsorization on';

export function winsorizationClause(percentile: number): string {
  return `Winsorization at the ${percentileOrdinal(percentile)} percentile`;
}

/** "7 days", "1 day". */
export function lookbackDays(days: number): string {
  return days === 1 ? '1 day' : `${days} days`;
}

// --- the stored setting -------------------------------------------------------

/** The stored setting as the API reads it: every key, each a value the API accepts. */
export interface StoredVarianceReduction {
  method: VarianceReductionMethod;
  covariate_metric_id: string | null;
  covariate_lookback_days: number;
  winsorization_percentile: number;
}

/** The API's defaults (`VarianceReductionConfig`). */
export const VR_DEFAULTS: StoredVarianceReduction = {
  method: 'none',
  covariate_metric_id: null,
  covariate_lookback_days: 7,
  winsorization_percentile: 99,
};

const METHODS: VarianceReductionMethod[] = ['none', 'cuped', 'cuped_plus', 'winsorization'];

/**
 * Whether the stored method is one this dashboard does not know. The section
 * then says so and offers no form: `storedVarianceReduction` reads it as
 * "none", and a save would replace it.
 */
export function hasUnknownMethod(experiment: Pick<Experiment, 'variance_reduction_config'>): boolean {
  const method: unknown = experiment.variance_reduction_config?.method;
  return typeof method === 'string' && !(METHODS as string[]).includes(method);
}

const isLookback = (value: unknown): value is number =>
  typeof value === 'number' && Number.isInteger(value) && value >= 1 && value <= 90;

const isPercentile = (value: unknown): value is number =>
  typeof value === 'number' && Number.isFinite(value) && value >= 50 && value <= 100;

/**
 * An experiment's setting as this page shows it and sends it back: a missing
 * key takes the API's default, and a setting that is null, not an object, or
 * holds any value the API would refuse is shown as the defaults, so the form
 * starts from values the API accepts. A `covariate_metric_id` of "" (the API
 * stores it as sent) is read as null, each metric's own events, so a save
 * never sends "" back.
 */
export function storedVarianceReduction(
  experiment: Pick<Experiment, 'variance_reduction_config'>,
): StoredVarianceReduction {
  const config = experiment.variance_reduction_config;
  if (config === null || config === undefined || typeof config !== 'object' || Array.isArray(config)) {
    return { ...VR_DEFAULTS };
  }
  const read = { ...VR_DEFAULTS };
  if ('method' in config) {
    if (!METHODS.includes(config.method as VarianceReductionMethod)) return { ...VR_DEFAULTS };
    read.method = config.method as VarianceReductionMethod;
  }
  if ('covariate_metric_id' in config) {
    const id = config.covariate_metric_id;
    if (id !== null && typeof id !== 'string') return { ...VR_DEFAULTS };
    read.covariate_metric_id = id === '' ? null : id;
  }
  if ('covariate_lookback_days' in config) {
    if (!isLookback(config.covariate_lookback_days)) return { ...VR_DEFAULTS };
    read.covariate_lookback_days = config.covariate_lookback_days;
  }
  if ('winsorization_percentile' in config) {
    if (!isPercentile(config.winsorization_percentile)) return { ...VR_DEFAULTS };
    read.winsorization_percentile = config.winsorization_percentile;
  }
  return read;
}

/** True for the methods whose analysis reads the history: `cuped` and `cuped_plus`. */
export function readsHistory(method: VarianceReductionMethod): boolean {
  return method === 'cuped' || method === 'cuped_plus';
}

/**
 * True when the stored history names a metric that is not one of the
 * experiment's. A design save moves the id to the new metric with its name,
 * and a clone to its copy, and a design save that leaves that metric out or
 * renames it is refused under cuped or cuped_plus and stores null otherwise,
 * so it names none only when it named none already (an id set through the
 * API, say).
 * No id (null) is each metric's own.
 */
export function historyNamesNoMetric(stored: StoredVarianceReduction, metrics: ExperimentMetric[]): boolean {
  const id = stored.covariate_metric_id;
  return !!id && !metrics.some((m) => String(m.id) === id);
}

// --- the field checks ---------------------------------------------------------

/** The number `text` holds, or null when it holds none (blank, not a number, or infinite). */
function typedNumber(text: string): number | null {
  if (text.trim() === '') return null;
  const value = Number(text);
  return Number.isFinite(value) ? value : null;
}

/** The lookback's problem as typed, or null: a whole number of days from 1 to 90. */
export function lookbackProblem(text: string): string | null {
  return isLookback(typedNumber(text)) ? null : LOOKBACK_PROBLEM;
}

/** The percentile's problem as typed, or null: a number from 50 to 100. */
export function percentileProblem(text: string): string | null {
  return isPercentile(typedNumber(text)) ? null : PERCENTILE_PROBLEM;
}

// --- the new-experiment form --------------------------------------------------

/** The methods the new-experiment form offers, in order; the first is the default. */
export type CreateMethod = 'none' | 'cuped' | 'winsorization';
export const CREATE_METHODS: CreateMethod[] = ['none', 'cuped', 'winsorization'];

/** The new-experiment form's fields, as typed. */
export interface VarianceReductionFormState {
  method: CreateMethod;
  lookback: string;
  percentile: string;
}

export const DEFAULT_VARIANCE_REDUCTION_FORM: VarianceReductionFormState = {
  method: 'none',
  lookback: String(VR_DEFAULTS.covariate_lookback_days),
  percentile: String(VR_DEFAULTS.winsorization_percentile),
};

export type VarianceReductionField = 'lookback' | 'percentile';

/** The field the chosen method shows that has a problem, with its words, or null. Nothing under None. */
export function createVarianceReductionProblem(
  state: VarianceReductionFormState,
): { field: VarianceReductionField; label: string; message: string } | null {
  if (state.method === 'cuped') {
    const message = lookbackProblem(state.lookback);
    return message ? { field: 'lookback', label: LOOKBACK_LABEL, message } : null;
  }
  if (state.method === 'winsorization') {
    const message = percentileProblem(state.percentile);
    return message ? { field: 'percentile', label: PERCENTILE_LABEL, message } : null;
  }
  return null;
}

/**
 * The create's `variance_reduction_config`: undefined for None, otherwise the
 * method and the one value it reads. The API stores the other keys at their
 * defaults. Validation refuses a field with a problem before this is called.
 */
export function createVarianceReduction(state: VarianceReductionFormState): VarianceReductionConfigInput | undefined {
  if (state.method === 'cuped') return { method: 'cuped', covariate_lookback_days: Number(state.lookback) };
  if (state.method === 'winsorization') {
    return { method: 'winsorization', winsorization_percentile: Number(state.percentile) };
  }
  return undefined;
}

/** The Review row's and the summary's clause for the form as it stands, or null under None. */
export function createVarianceReductionClause(state: VarianceReductionFormState): string | null {
  if (state.method === 'cuped') return CUPED_ON;
  if (state.method === 'winsorization') {
    return percentileProblem(state.percentile) ? WINSORIZATION_ON : winsorizationClause(Number(state.percentile));
  }
  return null;
}

// --- a draft's page -----------------------------------------------------------

/**
 * The draft page's fields. `history` is the metric id chosen, "" for each
 * metric's own events, or undefined while the user has not chosen: the stored
 * id is then sent back as it is.
 */
export interface DraftVarianceReductionForm {
  method: VarianceReductionMethod;
  lookback: string;
  percentile: string;
  history: string | undefined;
}

/**
 * The draft page's body: all four keys, in the API's order. The values the
 * chosen method shows are sent as the form has them; the others as stored.
 * A History of "" (each metric's own events) is sent as null: the API would
 * store "" as it is. Validation refuses a field with a problem before this is
 * called.
 */
export function draftVarianceReductionBody(
  stored: StoredVarianceReduction,
  form: DraftVarianceReductionForm,
): Required<VarianceReductionConfigInput> {
  const history = readsHistory(form.method);
  let covariate = stored.covariate_metric_id;
  if (history && form.history !== undefined) covariate = form.history === '' ? null : form.history;
  return {
    method: form.method,
    covariate_metric_id: covariate,
    covariate_lookback_days: history ? Number(form.lookback) : stored.covariate_lookback_days,
    winsorization_percentile:
      form.method === 'winsorization' ? Number(form.percentile) : stored.winsorization_percentile,
  };
}

/** True when a body would store exactly what is stored. */
export function sameAsStored(body: Required<VarianceReductionConfigInput>, stored: StoredVarianceReduction): boolean {
  return (
    body.method === stored.method &&
    body.covariate_metric_id === stored.covariate_metric_id &&
    body.covariate_lookback_days === stored.covariate_lookback_days &&
    body.winsorization_percentile === stored.winsorization_percentile
  );
}
