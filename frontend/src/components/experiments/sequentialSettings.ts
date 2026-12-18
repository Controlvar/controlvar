/**
 * Sequential testing's settings (#2282): an experiment's
 * `sequential_testing_enabled` and the two values of its
 * `sequential_testing_config` that change the analysis, alpha and tau², set in
 * the new-experiment form and on a draft's page.
 *
 * - Of the five fields the API stores, only `alpha` and `tau_squared` change
 *   the analysis: `method` has one value (`always_valid` is an alias of
 *   `msprt`), and `spending_function` and `planned_looks` change nothing yet.
 *   So only those two are offered, and a stored value of each of the other
 *   three is kept.
 * - The new-experiment form sends the config only with the switch on, and only
 *   when alpha or tau² has left its default, as those two keys
 *   (`createSequentialConfig`): the API stores the other three at their
 *   defaults, and with both at their defaults the body is the one sent before.
 * - A draft's page sends only what changed (`draftSequentialBody`). A change of
 *   alpha or tau² sends all five keys, because `PUT /experiments/{id}` replaces
 *   the stored config whole: each value the form does not show goes back as
 *   stored. Turning the switch off sends the switch alone, and keeps the config.
 * - The checks are the API's bounds (`SequentialTestingConfigInput`): alpha
 *   above 0 and at most 0.2, tau² above 0 and at most 1.
 */
import { Experiment, SequentialTestingConfigInput } from '@/types/experiments';
import { VR_FIXED } from '@/components/experiments/varianceReduction';

// --- words ---------------------------------------------------------------------

/** The new-experiment form's disclosure, shown while the sequential box is ticked. */
export const SEQUENTIAL_CONFIG_TOGGLE = 'Advanced sequential settings';

export const ALPHA_LABEL = 'Significance level (alpha)';
export const ALPHA_HELP =
  'The chance of stopping for a difference that is not there. Above 0 and at most 0.2; the ' +
  'stopping boundary is 1/alpha (20 at 0.05).';
export const ALPHA_PROBLEM = 'Enter a significance level above 0 and at most 0.2.';

export const TAU_LABEL = 'Mixing parameter (tau²)';
export const TAU_HELP =
  'How large a difference the test is tuned to find: for a conversion metric, how widely the true ' +
  'difference in conversion rates may vary between experiments (the variance of the mixing ' +
  'distribution); for a revenue, count, duration or custom metric, a multiple of the per-user ' +
  'variance. Above 0 and at most 1.' +
  ' A conversion metric is analysed at no more than 0.01, and any other metric at no more ' +
  'than 0.001; a larger value is kept as you typed it but analysed at that limit.';
export const TAU_PROBLEM = 'Enter a value above 0 and at most 1.';

/** The draft page's section. */
export const SEQUENTIAL_HEADING = 'Sequential testing (beta)';
export const SEQUENTIAL_DRAFT_LABEL = 'Test the primary metric sequentially (beta)';
export const SEQUENTIAL_SAVE = 'Save sequential settings';
export const SEQUENTIAL_SAVING = 'Saving…';
export const SEQUENTIAL_SAVED = 'Sequential settings saved.';
/** Outside a draft: the same sentence as CUPED and winsorization's. */
export const SEQUENTIAL_FIXED = VR_FIXED;

// --- the stored settings ------------------------------------------------------

/** The stored config as the API reads it: every key, each a value the API accepts. */
export type StoredSequentialConfig = {
  method: 'msprt' | 'always_valid';
  alpha: number;
  tau_squared: number;
  spending_function: 'obrien_fleming' | 'pocock';
  planned_looks: number;
};

/** The API's defaults (`SequentialTestingConfigInput`). */
export const SEQUENTIAL_DEFAULTS: StoredSequentialConfig = {
  method: 'msprt',
  alpha: 0.05,
  tau_squared: 0.001,
  spending_function: 'obrien_fleming',
  planned_looks: 10,
};

/** The switch and the config, as this page reads them. */
export interface StoredSequential {
  enabled: boolean;
  config: StoredSequentialConfig;
}

const isNumber = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value);

const isAlpha = (value: unknown): value is number => isNumber(value) && value > 0 && value <= 0.2;

const isTauSquared = (value: unknown): value is number => isNumber(value) && value > 0 && value <= 1;

const isPlannedLooks = (value: unknown): value is number =>
  isNumber(value) && Number.isInteger(value) && value >= 1 && value <= 100;

/**
 * An experiment's sequential settings as this page shows them and sends them
 * back. The switch is off unless the API says true. A config that is null (a
 * create that sent none stores null), or not an object, is the API's
 * defaults; otherwise each key the API would refuse, or that is missing,
 * takes its default, and every other key is kept as stored.
 */
export function storedSequential(
  experiment: Pick<Experiment, 'sequential_testing_enabled' | 'sequential_testing_config'>,
): StoredSequential {
  const enabled = experiment.sequential_testing_enabled === true;
  const config = experiment.sequential_testing_config;
  const read = { ...SEQUENTIAL_DEFAULTS };
  if (config === null || config === undefined || typeof config !== 'object' || Array.isArray(config)) {
    return { enabled, config: read };
  }
  if (config.method === 'msprt' || config.method === 'always_valid') read.method = config.method;
  if (isAlpha(config.alpha)) read.alpha = config.alpha;
  if (isTauSquared(config.tau_squared)) read.tau_squared = config.tau_squared;
  if (config.spending_function === 'obrien_fleming' || config.spending_function === 'pocock') {
    read.spending_function = config.spending_function;
  }
  if (isPlannedLooks(config.planned_looks)) read.planned_looks = config.planned_looks;
  return { enabled, config: read };
}

/** The read view: "On, alpha 0.05, tau² 0.001" or "Off". */
export function sequentialSummary(stored: StoredSequential): string {
  return stored.enabled ? `On, alpha ${stored.config.alpha}, tau² ${stored.config.tau_squared}` : 'Off';
}

// --- the field checks ---------------------------------------------------------

export type SequentialConfigField = 'alpha' | 'tauSquared';
export const SEQUENTIAL_CONFIG_FIELDS: SequentialConfigField[] = ['alpha', 'tauSquared'];

export const SEQUENTIAL_FIELD_LABELS: Record<SequentialConfigField, string> = {
  alpha: ALPHA_LABEL,
  tauSquared: TAU_LABEL,
};

export const SEQUENTIAL_FIELD_HELPS: Record<SequentialConfigField, string> = {
  alpha: ALPHA_HELP,
  tauSquared: TAU_HELP,
};

/** The number `text` holds, or null when it holds none (blank, not a number, or infinite). */
function typedNumber(text: string): number | null {
  if (text.trim() === '') return null;
  const value = Number(text);
  return Number.isFinite(value) ? value : null;
}

/** Alpha's problem as typed, or null: above 0 and at most 0.2. */
export function alphaProblem(text: string): string | null {
  return isAlpha(typedNumber(text)) ? null : ALPHA_PROBLEM;
}

/** Tau²'s problem as typed, or null: above 0 and at most 1. */
export function tauSquaredProblem(text: string): string | null {
  return isTauSquared(typedNumber(text)) ? null : TAU_PROBLEM;
}

/** The two fields as typed, the same in the new-experiment form and on a draft's page. */
export interface SequentialConfigFormState {
  alpha: string;
  tauSquared: string;
}

export const DEFAULT_SEQUENTIAL_CONFIG_FORM: SequentialConfigFormState = {
  alpha: String(SEQUENTIAL_DEFAULTS.alpha),
  tauSquared: String(SEQUENTIAL_DEFAULTS.tau_squared),
};

/** Each field's problem, or null where there is none. */
export function sequentialConfigProblems(
  form: SequentialConfigFormState,
): Record<SequentialConfigField, string | null> {
  return { alpha: alphaProblem(form.alpha), tauSquared: tauSquaredProblem(form.tauSquared) };
}

// --- the new-experiment form --------------------------------------------------

/**
 * The create's `sequential_testing_config`: undefined when alpha and tau² hold
 * the API's defaults (compared by value, so "0.050" is the default as much as
 * "0.05"), otherwise exactly `{alpha, tau_squared}`; the API stores the other
 * three keys at their defaults. Sent only while the switch is on. Validation
 * refuses a field with a problem before this is called.
 */
export function createSequentialConfig(form: SequentialConfigFormState): SequentialTestingConfigInput | undefined {
  const alpha = Number(form.alpha);
  const tauSquared = Number(form.tauSquared);
  if (alpha === SEQUENTIAL_DEFAULTS.alpha && tauSquared === SEQUENTIAL_DEFAULTS.tau_squared) return undefined;
  return { alpha, tau_squared: tauSquared };
}

// --- a draft's page -----------------------------------------------------------

/** The draft page's fields: the switch, and the two values as typed. */
export interface DraftSequentialForm extends SequentialConfigFormState {
  enabled: boolean;
}

/** The draft page's body: only what changed. Empty when nothing has. */
export type DraftSequentialBody = {
  sequential_testing_enabled?: boolean;
  sequential_testing_config?: StoredSequentialConfig;
};

/**
 * The draft page's body: the switch when it changed; the config when alpha or
 * tau² changed (by value) while the switch is on, as all five keys in the
 * API's order, the three the form does not show as stored. While the switch is
 * off the two fields are hidden and not sent, so turning it off keeps the
 * stored config. Validation refuses a field with a problem before this is
 * called.
 */
export function draftSequentialBody(stored: StoredSequential, form: DraftSequentialForm): DraftSequentialBody {
  const body: DraftSequentialBody = {};
  if (form.enabled !== stored.enabled) body.sequential_testing_enabled = form.enabled;
  if (form.enabled) {
    const alpha = Number(form.alpha);
    const tauSquared = Number(form.tauSquared);
    if (alpha !== stored.config.alpha || tauSquared !== stored.config.tau_squared) {
      body.sequential_testing_config = {
        method: stored.config.method,
        alpha,
        tau_squared: tauSquared,
        spending_function: stored.config.spending_function,
        planned_looks: stored.config.planned_looks,
      };
    }
  }
  return body;
}
