/**
 * The new-experiment form's state, validation and request payload.
 *
 * Pure TypeScript with no React: the page (`pages/experiments/new.tsx`) owns
 * one `useReducer` over `ExperimentFormState`, the field components render
 * slices of it, and `buildCreatePayload` turns it into the exact
 * `CreateExperimentRequest` the page sends. Keeping all of that here lets more
 * than one view of the form share it without drifting apart.
 */
import { TargetingRules } from '@/types/targeting';
import { createEmptyRules, validateRules } from '@/utils/targeting';
import {
  BalanceWithin,
  BayesianConfigInput,
  DesignMetric,
  DesignVariant,
  Experiment,
  ExperimentDesignUpdate,
  ExperimentMetric,
  ExperimentType,
  ExperimentVariant,
  GuardrailSettings,
  MetricType,
  OptimizationType,
  CreateExperimentRequest,
  MetricDefinition,
  VisualConfig,
  isKnownMetricType,
  UNKNOWN_METRIC_SAVE_REFUSAL,
} from '@/types/experiments';
import { CorrectionMethod } from '@/types/results';
import {
  DEFAULT_CONFIDENCE_LEVEL,
  DEFAULT_CORRECTION_METHOD,
} from '@/components/results/shared/analysisSettings';
import { parseWindowHours, windowRefusal } from '@/utils/conversionWindow';
import {
  createVarianceReduction,
  createVarianceReductionProblem,
  CreateMethod,
  DEFAULT_VARIANCE_REDUCTION_FORM,
  VarianceReductionFormState,
  VR_LABEL,
} from '@/components/experiments/varianceReduction';
import {
  createSequentialConfig,
  DEFAULT_SEQUENTIAL_CONFIG_FORM,
  SEQUENTIAL_CONFIG_FIELDS,
  SEQUENTIAL_CONFIG_TOGGLE,
  SEQUENTIAL_FIELD_LABELS,
  SequentialConfigField,
  SequentialConfigFormState,
  sequentialConfigProblems,
} from '@/components/experiments/sequentialSettings';
import {
  buildCriteria,
  criteriaProblems,
  CriteriaFormState,
  DAYS_LABEL,
  DEFAULT_CRITERIA,
  DEFAULT_CRITERIA_FORM,
  TARGET_LABEL,
} from '@/components/experiments/decisionCriteria';
import { activationProblem } from '@/utils/activationEvent';
import {
  BANDIT_NO_GUARDRAIL,
  MetricGuardrailField,
  metricGuardrailForm,
  metricGuardrailRowProblem,
  metricGuardrailSettings,
  seedText,
} from '@/utils/guardrails';
import {
  BANDIT_NO_FUNNEL_LEAD,
  definitionOf,
  FUNNEL_NO_GUARDRAIL,
  funnelSteps,
  SEQUENTIAL_NO_FUNNEL,
  stepsProblem,
  stepsShown,
} from '@/utils/funnel';
import { plannedEffectFraction, plannedEffectProblem } from './estimate';
import {
  balanceStateFromStored,
  BalanceFormState,
  buildBalancePayload,
  initialBalanceState,
  sameBalance,
  splitProblem,
} from './balanceWithin';

export function generateKey(name: string): string {
  return name
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '_')
    .replace(/^_+|_+$/g, '')
    .substring(0, 64);
}

export interface VariantFormData {
  name: string;
  description: string;
  traffic_allocation: number;
  is_control: boolean;
  /**
   * The variant's configuration as typed: a JSON object, sent as
   * `configuration`. Absent or blank means the variant has none, and the key
   * is left out of the request.
   */
  configuration_text?: string;
  /**
   * The variant's page as typed (#1961): sent as this variant's entry in
   * `split_url_config`, only while the type is `split_url`. Absent means none
   * has been typed. It lives on the row, so it moves with the row when a
   * variant is renamed, removed, added or made the control.
   */
  url?: string;
  /**
   * The variant as the experiment page read it, on a visual experiment only
   * (#1545): its stored name and page changes. It lives on the row, so it
   * moves with the row. A design save sends `visual_changes` for a row whose
   * name differs from `stored.name`: the API keeps page changes by name, so a
   * renamed variant would otherwise lose them. Absent on a new row.
   */
  stored?: { name: string; visual_changes: ExperimentVariant['visual_changes'] };
}

export interface MetricFormData {
  name: string;
  event_name: string;
  metric_type: MetricType;
  is_primary: boolean;
  /**
   * A decrease is the good direction (errors, uninstalls): the winner and the
   * recommendation then read a significant fall as the improvement. Absent
   * means false, the API's default.
   */
  lower_is_better?: boolean;
  /**
   * The conversion window in hours (beta, #1934), as typed. Absent or blank
   * means none: a create then carries no `conversion_window_hours` key, and the
   * design edit sends null. Otherwise it must be a whole number from 1 to
   * 8,760 (`parseWindowHours`), sent as a number.
   */
  conversion_window_text?: string;
  /**
   * A funnel's steps as typed (beta, #2599), read only while `metric_type` is
   * `funnel`, whose event name is the first step's: `event_name` is then
   * neither shown nor sent. Kept when the type changes, so choosing Funnel
   * again finds them. Absent: none typed yet (`stepsShown`).
   */
  steps?: string[];
  /**
   * The metric's guardrail (beta, #2218), as the row's controls hold it. Each
   * is optional: a row without them shows and saves the stored guardrail
   * (`carried.guardrail`) unchanged, so a writer that builds rows of its own
   * never erases one. Ticked, the threshold box must read as a number from 0
   * to 100 and the users box as a whole number from 100 to 1,000,000; a box
   * still holding the stored number's text sends that number back as stored.
   * Unticked: a create sends no `guardrail` key, the design edit null.
   */
  guardrail_on?: boolean;
  guardrail_threshold_text?: string;
  guardrail_action?: GuardrailSettings['action'];
  guardrail_min_users_text?: string;
  /**
   * The stored fields this form does not show, kept as they were read so the
   * design edit sends them back unchanged (`buildDesignPayload`). Set only by
   * `formStateFromExperiment`, or by a pick from the metric library
   * (`pickLibraryMetric`, which sets `description` and `library_metric_id`
   * and nothing else); a metric added by hand has none. The reducer's
   * `changeMetric` and `setPrimary` spread the row, so it survives every edit
   * of the row.
   */
  carried?: MetricCarried;
  /**
   * The library metric this row was picked from in this form, as it was when
   * it was picked (#2213, beta). Only a pick sets it: the editor reads it for
   * "From the library" and "Changed here", and `buildCreatePayload` sends the
   * link only for a row that has it. A stored metric has none.
   */
  fromLibrary?: LibraryPick;
}

/**
 * A library metric as the picker hands it to the form: what a pick copies,
 * and the id the row is linked by.
 */
export interface LibraryPick {
  library_metric_id: string;
  name: string;
  description: string | null;
  event_name: string;
  metric_type: MetricType;
  lower_is_better: boolean;
  /** Whole hours, or null for none. */
  conversion_window_hours: number | null;
  /** A funnel's steps (beta, #2599); null or absent for a type without them. */
  definition?: MetricDefinition | null;
}

/**
 * A stored metric's fields that no editor shows. Null means the experiment
 * answered with no value.
 */
export interface MetricCarried {
  description: string | null;
  aggregation_method: string | null;
  minimum_sample_size: number | null;
  /**
   * The metric's own `expected_effect`. On the metric that was primary when
   * the form was seeded it is null: that value is the experiment's planned
   * effect, held in `designPlannedEffect`, and goes to whichever metric is
   * primary on save.
   */
  expected_effect: number | null;
  event_value_path: string | null;
  /**
   * The metric's guardrail settings (beta, #2218), as read, or null. The row's
   * guardrail controls start from them, and a PUT replaces the metrics: a row
   * whose controls were never set sends these back, so a guardrail is erased
   * only by unticking it. Clone copies it on the server.
   */
  guardrail: GuardrailSettings | null;
  /**
   * The library metric the stored metric was copied from (#2213, beta), or
   * null. Sent back as read, so a save keeps the record.
   */
  library_metric_id: string | null;
  /**
   * The metric's delay and lookback in hours (#2599, beta), or null. This
   * form has no box for them yet: sent back as read, so a save keeps them.
   */
  delay_hours?: number | null;
  lookback_hours?: number | null;
  /**
   * A ratio's numerator and denominator (#2599, beta), or null. This form
   * has no box for them: sent back as read, so a save keeps them. A funnel's
   * steps are the row's own (`MetricFormData.steps`), never here.
   */
  definition?: MetricDefinition | null;
}

export interface ExperimentFormState {
  name: string;
  key: string;
  /** True once the user has typed in the key field; the name then stops rewriting it. */
  keyEdited: boolean;
  description: string;
  hypothesis: string;
  type: ExperimentType;
  /**
   * The bandit's algorithm (#1956), sent as `optimization_type` only while
   * `type` is `bandit`. Kept when the type changes, so choosing Bandit again
   * finds it, but an A/B or multivariate request never carries it.
   */
  optimizationType: BanditOptimizationType;
  rules: TargetingRules;
  variants: VariantFormData[];
  metrics: MetricFormData[];
  /** How the results will be judged (#580); saved with the experiment. */
  confidenceLevel: number;
  correctionMethod: CorrectionMethod;
  /** Also analyse the primary metric with Bayesian statistics (#216); saved with the experiment. */
  bayesianEnabled: boolean;
  /**
   * Advanced Bayesian settings (#442), as typed. Read only while
   * `bayesianEnabled` is on, and sent as `bayesian_config` only when a field
   * has left its default (`buildBayesianConfig`).
   */
  bayesianConfig: BayesianConfigFormState;
  /** Also test the primary metric sequentially (beta, #1454); saved with the experiment. */
  sequentialEnabled: boolean;
  /**
   * Advanced sequential settings (#2282): alpha and tau², as typed
   * (`sequentialSettings.ts`). Absent until the user changes one, and removed
   * when both are back at their defaults, so the starting state is the one
   * before it existed. Read it with `sequentialConfigOf`. Read only while
   * `sequentialEnabled` is on, and sent as `sequential_testing_config` only
   * when a value has left its default (`createSequentialConfig`).
   */
  sequentialConfig?: SequentialConfigFormState;
  /**
   * Variance reduction (beta, #2281): CUPED or winsorization, and the one value
   * each reads, as typed (`varianceReduction.ts`). Absent until the user
   * changes it, and removed when it is back at its defaults, so the starting
   * state and the A/B create body are the ones before it existed. Read it with
   * `varianceReductionOf`; it is sent as `variance_reduction_config` only when
   * a method is chosen.
   */
  varianceReduction?: VarianceReductionFormState;
  /**
   * Decision criteria (beta, #2598): the target lift and the minimum runtime,
   * as typed (`decisionCriteria.ts`). Absent until the user changes one, and
   * removed when both are back at their defaults (no target, 7 days), so the
   * starting state is the one before it existed. Read it with
   * `decisionCriteriaOf`. Sent as `decision_criteria`, both keys filled, for
   * every type but a bandit.
   */
  decisionCriteria?: CriteriaFormState;
  /**
   * The activation event (beta, #2599) as typed. Absent while the field is
   * empty, so the starting state and the create body are the ones before it
   * existed. Sent, trimmed, for every type but a bandit.
   */
  activationEvent?: string;
  /**
   * The minimum detectable effect typed on guided setup's Estimate step, in
   * percent and RELATIVE (10 means 5% -> 5.5%), as typed. When usable it is
   * saved as the primary metric's `expected_effect` (10 -> 0.1), and the
   * results page plans the sample for it (#1257). Blank saves nothing. It is
   * here, not in the estimate panel, so switching views keeps it.
   */
  plannedEffectPct: string;
  /**
   * The design edit's planned effect: the stored primary metric's
   * `expected_effect`, exactly as stored (null when it has none). Set only by
   * `formStateFromExperiment`, and absent when no stored metric is primary.
   * `buildDesignPayload` puts it on whichever metric is primary on save, so
   * the planned sample does not change when the primary does, as
   * `buildCreatePayload` does with `plannedEffectPct`.
   */
  designPlannedEffect?: number | null;
  /** Balance the split within groups of users (beta, #448); see `balanceWithin.ts`. */
  balance: BalanceFormState;
  /**
   * The design edit's stored setting, as read (null: off). Set only by
   * `formStateFromExperiment`; `buildDesignPayload` sends `balance_within`
   * only when the form's differs from it.
   */
  balanceStored?: BalanceWithin | null;
  /**
   * Guided setup's Visual card is chosen (#1545): its one step then asks for
   * the name and the page, and creates the experiment with
   * `buildVisualCreatePayload`. Absent until chosen; choosing any type clears
   * it. `type` is left as it was, so no other type's request changes.
   */
  visual?: boolean;
  /** The page a visual experiment is created for, as typed. */
  visualPage?: string;
}

// --- Advanced Bayesian settings (#442) ---------------------------------------
//
// The four numbers of the API's `BayesianConfig` that the create form offers
// (`backend/app/schemas/bayesian.py`). `prior_family` is not offered: the
// analysis reads only alpha and beta, so every family gives the same results
// (T337), and the form always sends "beta". `rope` is never sent. They are set
// only when an experiment is created: the design edit does not send them, and
// the API refuses a change once the experiment has left draft.

/**
 * The fields as typed. The numbers are kept as text, so a value that is half
 * typed shows as it is; `bayesianConfigProblems` reads them as the API's
 * `BayesianConfig` does.
 */
export interface BayesianConfigFormState {
  alpha: string;
  beta: string;
  lossThreshold: string;
  credibleLevel: string;
}

export type BayesianNumberField = keyof BayesianConfigFormState;
export const BAYESIAN_NUMBER_FIELDS: BayesianNumberField[] = ['alpha', 'beta', 'lossThreshold', 'credibleLevel'];

/** The fields as they start: the API's defaults. */
export const DEFAULT_BAYESIAN_CONFIG: BayesianConfigFormState = {
  alpha: '1.0',
  beta: '1.0',
  lossThreshold: '0.001',
  credibleLevel: '0.95',
};

export const BAYESIAN_FIELD_LABELS: Record<BayesianNumberField, string> = {
  alpha: 'Prior alpha',
  beta: 'Prior beta',
  lossThreshold: 'Loss threshold',
  credibleLevel: 'Credible level',
};

/** The API's own bounds: alpha, beta and the loss threshold > 0; 0 < credible level < 1. */
export const MUST_BE_POSITIVE = 'Must be greater than 0.';
export const MUST_BE_BETWEEN_0_AND_1 = 'Must be more than 0 and less than 1.';

/** The number `text` holds, or null when it holds none (blank, not a number, or infinite). */
function typedNumber(text: string): number | null {
  if (text.trim() === '') return null;
  const value = Number(text);
  return Number.isFinite(value) ? value : null;
}

/** Each number field's problem, or null where there is none. */
export function bayesianConfigProblems(
  config: BayesianConfigFormState,
): Record<BayesianNumberField, string | null> {
  const positive = (text: string) => {
    const value = typedNumber(text);
    return value !== null && value > 0 ? null : MUST_BE_POSITIVE;
  };
  const level = typedNumber(config.credibleLevel);
  return {
    alpha: positive(config.alpha),
    beta: positive(config.beta),
    lossThreshold: positive(config.lossThreshold),
    credibleLevel: level !== null && level > 0 && level < 1 ? null : MUST_BE_BETWEEN_0_AND_1,
  };
}

/**
 * The first problem with Advanced Bayesian settings, in the words shown where
 * Next or Create is refused, or null. Nothing while Bayesian analysis is off:
 * the fields are hidden then, and not sent.
 */
export function bayesianConfigProblem(
  state: Pick<ExperimentFormState, 'bayesianEnabled' | 'bayesianConfig'>,
): string | null {
  if (!state.bayesianEnabled) return null;
  const problems = bayesianConfigProblems(state.bayesianConfig);
  const first = BAYESIAN_NUMBER_FIELDS.find((field) => problems[field] !== null);
  return first ? `Advanced Bayesian settings, ${BAYESIAN_FIELD_LABELS[first]}: ${problems[first]}` : null;
}

/**
 * The `bayesian_config` to send, or undefined when all four numbers hold the
 * API's defaults: the API then stores the defaults itself. Otherwise the five
 * fields, `prior_family` always "beta", so the stored config is complete.
 * Compared by value, so "1" is alpha's default as much as "1.0" is.
 * Validation refuses a field with a problem before this is called.
 */
export function buildBayesianConfig(config: BayesianConfigFormState): BayesianConfigInput | undefined {
  const sent: BayesianConfigInput = {
    prior_family: 'beta',
    alpha: Number(config.alpha),
    beta: Number(config.beta),
    loss_threshold: Number(config.lossThreshold),
    credible_level: Number(config.credibleLevel),
  };
  const atDefaults =
    sent.alpha === Number(DEFAULT_BAYESIAN_CONFIG.alpha) &&
    sent.beta === Number(DEFAULT_BAYESIAN_CONFIG.beta) &&
    sent.loss_threshold === Number(DEFAULT_BAYESIAN_CONFIG.lossThreshold) &&
    sent.credible_level === Number(DEFAULT_BAYESIAN_CONFIG.credibleLevel);
  return atDefaults ? undefined : sent;
}

// --- Advanced sequential settings (#2282) -------------------------------------

/** Alpha and tau² as they stand: the defaults until the user changes one. */
export function sequentialConfigOf(state: Pick<ExperimentFormState, 'sequentialConfig'>): SequentialConfigFormState {
  return state.sequentialConfig ?? DEFAULT_SEQUENTIAL_CONFIG_FORM;
}

/**
 * The first problem with sequential testing, in the words shown where Next or
 * Create is refused, or null: a funnel as the primary metric (#2599), which it
 * cannot analyse, then an Advanced sequential setting. Nothing while
 * sequential testing is off: the fields are hidden then, and not sent.
 */
export function sequentialConfigProblem(
  state: Pick<ExperimentFormState, 'sequentialEnabled' | 'sequentialConfig'> &
    Partial<Pick<ExperimentFormState, 'metrics'>>,
): string | null {
  if (!state.sequentialEnabled) return null;
  if (state.metrics?.some((m) => m.is_primary && m.metric_type === 'funnel')) return SEQUENTIAL_NO_FUNNEL;
  const problems = sequentialConfigProblems(sequentialConfigOf(state));
  const first = SEQUENTIAL_CONFIG_FIELDS.find((field) => problems[field] !== null);
  return first ? `${SEQUENTIAL_CONFIG_TOGGLE}, ${SEQUENTIAL_FIELD_LABELS[first]}: ${problems[first]}` : null;
}

/** A changed pair of values, or none at all when both are back at the defaults (as typed). */
function withSequentialConfig(state: ExperimentFormState, next: SequentialConfigFormState): ExperimentFormState {
  const { sequentialConfig: _previous, ...rest } = state;
  const atDefaults =
    next.alpha === DEFAULT_SEQUENTIAL_CONFIG_FORM.alpha && next.tauSquared === DEFAULT_SEQUENTIAL_CONFIG_FORM.tauSquared;
  return atDefaults ? rest : { ...rest, sequentialConfig: next };
}

// --- variance reduction (#2281) ------------------------------------------------

/** The variance reduction fields as they stand: the defaults until the user changes one. */
export function varianceReductionOf(state: Pick<ExperimentFormState, 'varianceReduction'>): VarianceReductionFormState {
  return state.varianceReduction ?? DEFAULT_VARIANCE_REDUCTION_FORM;
}

/**
 * The problem with the field the chosen method shows, in the words shown where
 * Next or Create is refused, or null. Nothing under None: the fields are
 * hidden then, and not sent.
 */
export function varianceReductionProblem(state: Pick<ExperimentFormState, 'varianceReduction'>): string | null {
  const problem = createVarianceReductionProblem(varianceReductionOf(state));
  return problem ? `${VR_LABEL}, ${problem.label}: ${problem.message}` : null;
}

/** A changed set of fields, or none at all when it is back at the defaults. */
function withVarianceReduction(state: ExperimentFormState, next: VarianceReductionFormState): ExperimentFormState {
  const { varianceReduction: _previous, ...rest } = state;
  const atDefaults =
    next.method === DEFAULT_VARIANCE_REDUCTION_FORM.method &&
    next.lookback === DEFAULT_VARIANCE_REDUCTION_FORM.lookback &&
    next.percentile === DEFAULT_VARIANCE_REDUCTION_FORM.percentile;
  return atDefaults ? rest : { ...rest, varianceReduction: next };
}

// --- decision criteria (beta, #2598) ------------------------------------------

/** The criteria fields as they stand: the defaults (no target, 7 days) until the user changes one. */
export function decisionCriteriaOf(state: Pick<ExperimentFormState, 'decisionCriteria'>): CriteriaFormState {
  return state.decisionCriteria ?? DEFAULT_CRITERIA_FORM;
}

/**
 * The first problem with the decision criteria, in the words shown where Next
 * or Create is refused, or null. Nothing for a bandit: it has no criteria,
 * and none are sent. The form types a relative lift, which has no bound that
 * depends on the metric.
 */
export function decisionCriteriaProblem(
  state: Pick<ExperimentFormState, 'decisionCriteria' | 'type'>,
): string | null {
  if (state.type === 'bandit') return null;
  const problems = criteriaProblems(decisionCriteriaOf(state), false);
  if (problems.target) return `${TARGET_LABEL}: ${problems.target}`;
  if (problems.days) return `${DAYS_LABEL}: ${problems.days}`;
  return null;
}

/** A changed pair of fields, or none at all when both are back at the defaults (as typed). */
function withDecisionCriteria(state: ExperimentFormState, next: CriteriaFormState): ExperimentFormState {
  const { decisionCriteria: _previous, ...rest } = state;
  const atDefaults =
    next.targetText === DEFAULT_CRITERIA_FORM.targetText &&
    next.daysText === DEFAULT_CRITERIA_FORM.daysText &&
    next.kind === DEFAULT_CRITERIA_FORM.kind;
  return atDefaults ? rest : { ...rest, decisionCriteria: next };
}

// --- the activation event (beta, #2599) ----------------------------------------

/**
 * Why the typed activation event cannot be sent, in the words shown at its
 * field and where Next or Create is refused, or null. Nothing for a bandit.
 */
export function activationEventProblem(
  state: Pick<ExperimentFormState, 'activationEvent' | 'type' | 'metrics'>,
): string | null {
  if (state.type === 'bandit') return null;
  return activationProblem(
    state.activationEvent ?? '',
    state.metrics.map((m) => ({
      name: m.name,
      event_name: m.event_name,
      definition: m.metric_type === 'funnel' ? definitionOf(stepsShown(m.steps, m.event_name)) : undefined,
    })),
  );
}

// --- a bandit's algorithm (#1956) --------------------------------------------

/** A bandit's algorithm: every `optimization_type` but `fixed`, which is a plain split. */
export type BanditOptimizationType = Exclude<OptimizationType, 'fixed'>;

/** The algorithms the form offers for a bandit, in order; the first is the default. */
export const BANDIT_OPTIMIZATION_TYPES: BanditOptimizationType[] = ['thompson_sampling', 'ucb1', 'epsilon_greedy'];

export const DEFAULT_OPTIMIZATION_TYPE: BanditOptimizationType = 'thompson_sampling';

const DEFAULT_VARIANTS: VariantFormData[] = [
  { name: 'Control', description: '', traffic_allocation: 50, is_control: true },
  { name: 'Treatment', description: '', traffic_allocation: 50, is_control: false },
];

const DEFAULT_METRICS: MetricFormData[] = [
  { name: 'Conversion', event_name: 'conversion', metric_type: 'conversion', is_primary: true },
];

/** A fresh copy of the form's starting values. */
export function createInitialFormState(): ExperimentFormState {
  return {
    name: '',
    key: '',
    keyEdited: false,
    description: '',
    hypothesis: '',
    type: 'a_b',
    optimizationType: DEFAULT_OPTIMIZATION_TYPE,
    rules: createEmptyRules(),
    variants: DEFAULT_VARIANTS,
    metrics: DEFAULT_METRICS,
    confidenceLevel: DEFAULT_CONFIDENCE_LEVEL,
    correctionMethod: DEFAULT_CORRECTION_METHOD,
    bayesianEnabled: false,
    bayesianConfig: { ...DEFAULT_BAYESIAN_CONFIG },
    sequentialEnabled: false,
    plannedEffectPct: '',
    balance: initialBalanceState(),
  };
}

export const INITIAL_FORM_STATE: ExperimentFormState = createInitialFormState();

/**
 * The types every install offers, in the order both views offer them: the core
 * list. `bandit` (#1956) is offered last of these: the form asks for its
 * algorithm and always sends one, because with the API's default
 * `optimization_type` of `fixed` the bandit scheduler skips the experiment for
 * ever and traffic never adapts. Use `formExperimentTypes` for what a view
 * offers: it adds `split_url` where the API has that module.
 */
export const FORM_EXPERIMENT_TYPES: ExperimentType[] = ['a_b', 'mv', 'bandit'];

/**
 * The types a view offers (#1961): the core list, plus `split_url` last when
 * the API's `/modules` lists it (`useModule(MODULES.SPLIT_URL)`). On core the
 * API answers a split_url create with 501, so the type is not offered there.
 * A split_url create always carries a `split_url_config`, which the Pages block
 * (`SplitUrlFields`) asks for; without one the API accepts the create and the
 * experiment cannot start.
 */
export function formExperimentTypes(splitUrl: boolean): ExperimentType[] {
  return splitUrl ? [...FORM_EXPERIMENT_TYPES, 'split_url'] : [...FORM_EXPERIMENT_TYPES];
}

/** Sum of the variants' traffic allocations, counting a blank or invalid entry as 0. */
export function allocationTotalOf(variants: VariantFormData[]): number {
  return variants.reduce((sum, v) => sum + (Number(v.traffic_allocation) || 0), 0);
}

// --- variant configuration ---------------------------------------------------

/**
 * The most a configuration may be, in UTF-8 bytes, in this form. The API takes
 * larger ones (it limits only the whole request), so this is the dashboard's
 * own limit for a payload sent to every assigned user, not the API's.
 */
export const CONFIGURATION_MAX_BYTES = 16_384;

export const CONFIGURATION_NOT_JSON =
  'This is not valid JSON. Check for a missing quote, comma or brace.';
export const CONFIGURATION_NOT_OBJECT =
  'The configuration must be a JSON object in braces, like {"color": "blue"}.';

/** The words for a configuration over `CONFIGURATION_MAX_BYTES`. */
export function configurationTooLong(bytes: number): string {
  return (
    `This configuration is ${bytes.toLocaleString('en-US')} bytes. The dashboard accepts up to ` +
    `${CONFIGURATION_MAX_BYTES.toLocaleString('en-US')} bytes; the API accepts larger ones.`
  );
}

/**
 * The length of `text` in UTF-8 bytes, as it is sent. Counted by code point:
 * `.length` counts UTF-16 units, so "é" would count 1 instead of 2 and an
 * emoji 2 instead of 4. A lone surrogate counts 3, as the encoder sends
 * U+FFFD in its place.
 */
export function utf8ByteLength(text: string): number {
  let bytes = 0;
  for (let i = 0; i < text.length; i += 1) {
    const unit = text.charCodeAt(i);
    if (unit < 0x80) bytes += 1;
    else if (unit < 0x800) bytes += 2;
    else if (unit >= 0xd800 && unit <= 0xdbff && i + 1 < text.length) {
      const low = text.charCodeAt(i + 1);
      if (low >= 0xdc00 && low <= 0xdfff) {
        bytes += 4;
        i += 1;
      } else {
        bytes += 3;
      }
    } else bytes += 3;
  }
  return bytes;
}

export type ConfigurationParse =
  | { ok: true; value: Record<string, unknown> | undefined }
  | { ok: false; problem: string };

/**
 * A variant's configuration text read the way the API will: blank is none
 * (`value` undefined); otherwise it must be a JSON object within
 * `CONFIGURATION_MAX_BYTES`. Arrays, strings, numbers, booleans and `null`
 * are refused here because the API refuses them too (422).
 */
export function parseConfiguration(text: string | undefined): ConfigurationParse {
  if (text === undefined || text.trim() === '') return { ok: true, value: undefined };
  const bytes = utf8ByteLength(text);
  if (bytes > CONFIGURATION_MAX_BYTES) return { ok: false, problem: configurationTooLong(bytes) };
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    return { ok: false, problem: CONFIGURATION_NOT_JSON };
  }
  if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
    return { ok: false, problem: CONFIGURATION_NOT_OBJECT };
  }
  return { ok: true, value: parsed as Record<string, unknown> };
}

/** Each variant's configuration problem, or null where there is none. */
export function configurationProblems(variants: VariantFormData[]): (string | null)[] {
  return variants.map((v) => {
    const result = parseConfiguration(v.configuration_text);
    return result.ok ? null : result.problem;
  });
}

// --- validation --------------------------------------------------------------
//
// `validateForm` is the client-side mirror of the `ExperimentCreate`
// validators and reports the FIRST problem, in the order name, variants,
// metrics. The three checks below are that function split at its seams, with
// the same messages in the same order, so a view that validates one part at a
// time reports exactly the words the whole-form check would.

export function checkName(name: string): string | null {
  if (!name.trim()) return 'Name is required.';
  return null;
}

/** Shown on a version left at 0%: the API accepts it, but no user is ever assigned to it. */
export const ZERO_SHARE = 'This version gets 0% of traffic. Give it a share, or remove it.';

/** True when a variant's allocation is 0 (a blank or invalid entry counts as 0). */
export function hasNoShare(variant: VariantFormData): boolean {
  return !(Number(variant.traffic_allocation) > 0);
}

export function checkVariants(variants: VariantFormData[]): string | null {
  if (variants.length === 0) return 'Add at least one variant.';
  if (variants.some((v) => !v.name.trim())) return 'Every variant needs a name.';
  if (!variants.some((v) => v.is_control)) return 'One variant must be marked as control.';
  const total = allocationTotalOf(variants);
  if (total !== 100) return `Variant allocations must add up to 100% (currently ${total}%).`;
  const empty = variants.findIndex(hasNoShare);
  if (empty >= 0) return `“${variants[empty].name.trim()}”: ${ZERO_SHARE}`;
  const problems = configurationProblems(variants);
  const first = problems.findIndex((p) => p !== null);
  if (first >= 0) {
    return `The configuration of “${variants[first].name.trim()}” needs fixing: ${problems[first]}`;
  }
  return null;
}

/**
 * The first metric whose type this dashboard does not know (a newer server's),
 * or -1. A form holding one is read-only for that row and cannot be saved: a
 * save replaces the metrics, so it would drop what this dashboard cannot see.
 */
export function unknownMetricIndex(metrics: MetricFormData[]): number {
  return metrics.findIndex((m) => !isKnownMetricType(m.metric_type));
}

export function checkMetrics(metrics: MetricFormData[]): string | null {
  if (unknownMetricIndex(metrics) >= 0) return UNKNOWN_METRIC_SAVE_REFUSAL;
  if (metrics.length === 0) return 'Add at least one metric.';
  if (metrics.some(lacksNameOrEvent)) {
    return 'Every metric needs a name and an event name.';
  }
  const funnel = metricFunnelProblem(metrics);
  if (funnel) return funnel.message;
  // The API stores one metric per name per experiment and refuses a repeat.
  const names = metrics.map((m) => m.name.trim());
  if (new Set(names).size !== names.length) return 'Metric names must be unique.';
  if (!metrics.some((m) => m.is_primary)) return 'Choose a primary metric.';
  return metricWindowProblem(metrics)?.message ?? metricGuardrailProblem(metrics)?.message ?? null;
}

/** Whether a metric has no name or no event name; a funnel's events are its steps (`metricFunnelProblem`). */
function lacksNameOrEvent(m: MetricFormData): boolean {
  return !m.name.trim() || (m.metric_type !== 'funnel' && !m.event_name.trim());
}

/** The first funnel (beta, #2599) whose steps the API would refuse, the step's field and the refusal, or null. */
export function metricFunnelProblem(
  metrics: MetricFormData[],
): { index: number; field: FunnelStepField; message: string } | null {
  for (let index = 0; index < metrics.length; index += 1) {
    const m = metrics[index];
    const problem = m.metric_type === 'funnel' ? stepsProblem(stepsShown(m.steps, m.event_name)) : null;
    if (problem) return { index, field: `step_${problem.step}`, message: `“${m.name.trim()}”: ${problem.message}` };
  }
  return null;
}

/**
 * The first metric whose conversion window cannot be saved, and the refusal
 * that names it, or null. `checkMetrics` returns the same words after every
 * other metric check but the guardrail's, so a view that focuses the box
 * compares its message with this one.
 */
export function metricWindowProblem(metrics: MetricFormData[]): { index: number; message: string } | null {
  const index = metrics.findIndex((m) => !parseWindowHours(m.conversion_window_text).ok);
  return index < 0 ? null : { index, message: windowRefusal(metrics[index].name.trim()) };
}

/**
 * The first metric whose guardrail cannot be saved (beta, #2218): its field
 * and the fixed sentence, or null. `checkMetrics` returns the sentence last;
 * a view that focuses the field compares its message with this one.
 */
export function metricGuardrailProblem(
  metrics: MetricFormData[],
): { index: number; field: MetricGuardrailField | 'guardrail_on'; message: string } | null {
  for (let index = 0; index < metrics.length; index += 1) {
    if (metrics[index].metric_type === 'funnel' && metricGuardrailForm(metrics[index]).on) {
      return { index, field: 'guardrail_on', message: FUNNEL_NO_GUARDRAIL };
    }
    const problem = metricGuardrailRowProblem(metrics[index]);
    if (problem) return { index, ...problem };
  }
  return null;
}

/**
 * The metric field the form's metric refusal is about, when it is a field a
 * view marks and focuses: a funnel's step, then a conversion window, then a
 * guardrail's field, then what a bandit refuses. Compare `message` with the
 * refusal shown.
 */
export function metricFieldProblem(
  state: Pick<ExperimentFormState, 'metrics'> & Partial<Pick<ExperimentFormState, 'type'>>,
): { index: number; field: MetricField; message: string } | null {
  const funnel = metricFunnelProblem(state.metrics);
  if (funnel) return funnel;
  const window = metricWindowProblem(state.metrics);
  if (window) return { ...window, field: 'conversion_window_hours' };
  const guardrail = metricGuardrailProblem(state.metrics);
  if (guardrail) return guardrail;
  return banditMetricProblem(state);
}

/**
 * What the API refuses in a bandit's metrics: a ticked guardrail, then a
 * funnel as its primary metric (#2599). The first such metric, its field and
 * the sentence, or null. A state without `type` is not a bandit.
 */
export function banditMetricProblem(
  state: Pick<ExperimentFormState, 'metrics'> & Partial<Pick<ExperimentFormState, 'type'>>,
): { index: number; field: MetricField; message: string } | null {
  if (state.type !== 'bandit') return null;
  const guarded = state.metrics.findIndex((m) => metricGuardrailForm(m).on);
  if (guarded >= 0) return { index: guarded, field: 'guardrail_on', message: BANDIT_NO_GUARDRAIL };
  const funnel = state.metrics.findIndex((m) => m.is_primary && m.metric_type === 'funnel');
  return funnel < 0 ? null : { index: funnel, field: 'metric_type', message: BANDIT_NO_FUNNEL_LEAD };
}

/** Client-side mirror of the `ExperimentCreate` validators; returns the first problem. */
export function validateForm(
  name: string,
  variants: VariantFormData[],
  metrics: MetricFormData[],
): string | null {
  return checkName(name) ?? checkVariants(variants) ?? checkMetrics(metrics);
}

/**
 * The API's refusal of the split for a balanced experiment (every share must
 * be a multiple of 5), or null: nothing while the switch is off, nothing
 * until the shares add up to 100, and nothing for a bandit (#1956) or a split
 * URL experiment (#1961), which send no balance setting. A state without
 * `type` (the design edit's callers) is read as before.
 */
export function balanceSplitProblem(
  state: Pick<ExperimentFormState, 'balance' | 'variants'> & Partial<Pick<ExperimentFormState, 'type'>>,
): string | null {
  if (!state.balance.on || state.type === 'bandit' || state.type === 'split_url') return null;
  return splitProblem(state.variants.map((v) => Number(v.traffic_allocation) || 0));
}

// --- split URL pages (#1961) ---------------------------------------------------

export const SPLIT_URL_NEEDS_TWO = 'A split URL experiment needs at least two variants, one page each.';

export function splitUrlDuplicateName(name: string): string {
  return `Each variant of a split URL experiment needs its own name, because each page is matched to its variant by name: “${name}” is used more than once.`;
}

export function splitUrlBlank(name: string): string {
  return `Enter the page for “${name}”.`;
}

export function splitUrlNotAddress(name: string): string {
  return `The page for “${name}” must be a full address that starts with http:// or https://.`;
}

/** What every address the API accepts starts with: an http or https scheme, in any case. */
const SPLIT_URL_PREFIX = /^https?:\/\//i;

/**
 * The first problem with the pages of a split URL experiment, or null (also
 * null for any other type). First match wins, in this order: fewer than two
 * variants; a repeated variant name; a blank page; a page that does not start
 * with http:// or https://. Everything else is the API's to refuse
 * (`url_problem`, `split_url_config.py`), and its answer names the variant.
 *
 * The last rule is a prefix check on the trimmed value and nothing more: no
 * `new URL()` and no hostname test, because a WHATWG parser refuses addresses
 * the API accepts (`https://a<b.example/x`, `https://1.2.3.256/x`), and this
 * check must never refuse one the API accepts
 * (`tests/fixtures/split-url-create.json`, `accepted_urls`).
 */
export function splitUrlProblem(state: Pick<ExperimentFormState, 'type' | 'variants'>): string | null {
  if (state.type !== 'split_url') return null;
  const { variants } = state;
  if (variants.length < 2) return SPLIT_URL_NEEDS_TWO;
  const seen = new Set<string>();
  for (const v of variants) {
    const name = v.name.trim();
    if (seen.has(name)) return splitUrlDuplicateName(name);
    seen.add(name);
  }
  const blank = variants.find((v) => (v.url ?? '').trim() === '');
  if (blank) return splitUrlBlank(blank.name.trim());
  const bad = variants.find((v) => !SPLIT_URL_PREFIX.test((v.url ?? '').trim()));
  if (bad) return splitUrlNotAddress(bad.name.trim());
  return null;
}

/**
 * Every problem with the targeting rules, in the builder's words, or [] when
 * they can be sent. No groups means no targeting and is always fine.
 *
 * `validateRules` finds a blank attribute, operator or value (the empty
 * condition "+ Add Group" starts with); a group whose conditions have all been
 * removed is caught here, because the API refuses that too. The API is the
 * real check: anything it refuses beyond these comes back as a 422 and is
 * shown in the same place (`describeCreateError`).
 */
export function checkTargeting(rules: TargetingRules): string[] {
  if (rules.groups.length === 0) return [];
  const empty = rules.groups.flatMap((group, gi) =>
    group.conditions.length === 0 ? [`Group ${gi + 1}: add a condition or remove the group`] : [],
  );
  return [...empty, ...validateRules(rules).errors];
}

/** The parts of the form, in the order a step-by-step view asks for them. */
export const FORM_STEPS = ['type', 'details', 'variants', 'estimate', 'review'] as const;
export type FormStep = (typeof FORM_STEPS)[number];

/**
 * The first problem with the part of the form one step asks for, or null.
 *
 * `type` always has a valid value and cannot fail. `estimate` fails on an
 * Advanced Bayesian setting the API would refuse (#442), on an Advanced
 * sequential setting the API would refuse (#2282), on a variance
 * reduction value the API would refuse (#2281), on a decision criterion or
 * an activation event the API would refuse (#2598, #2599), and on a minimum detectable
 * effect that is typed but cannot be saved (blank is fine; the rest of the
 * estimate is not sent). `review` is the whole-form check, and every
 * other message is one `validateForm` can return. The single-page form does
 * not ask for the effect, so `validateForm` does not check it, and
 * `buildCreatePayload` sends only a usable one.
 */
export function validateStep(step: FormStep, state: ExperimentFormState): string | null {
  switch (step) {
    case 'type':
      return null;
    case 'details':
      return checkName(state.name) ?? checkMetrics(state.metrics) ?? banditMetricProblem(state)?.message ?? null;
    case 'variants':
      return checkVariants(state.variants) ?? splitUrlProblem(state) ?? balanceSplitProblem(state);
    case 'estimate':
      return (
        bayesianConfigProblem(state) ??
        sequentialConfigProblem(state) ??
        varianceReductionProblem(state) ??
        decisionCriteriaProblem(state) ??
        activationEventProblem(state) ??
        plannedEffectProblem(state.plannedEffectPct)
      );
    case 'review':
      return (
        validateForm(state.name, state.variants, state.metrics) ??
        banditMetricProblem(state)?.message ??
        splitUrlProblem(state) ??
        balanceSplitProblem(state) ??
        bayesianConfigProblem(state) ??
        sequentialConfigProblem(state) ??
        varianceReductionProblem(state) ??
        decisionCriteriaProblem(state) ??
        activationEventProblem(state)
      );
  }
}

/**
 * The furthest step (an index into `FORM_STEPS`) a step-by-step view may show:
 * the first step that still has a problem, or `review` when none has. A fresh
 * form reaches `details`, because a new experiment has no name yet.
 */
export function maxReachableStep(state: ExperimentFormState): number {
  const review = FORM_STEPS.indexOf('review');
  for (let i = 0; i < review; i += 1) {
    if (validateStep(FORM_STEPS[i], state) !== null) return i;
  }
  return review;
}

// --- payload -----------------------------------------------------------------

/**
 * The `POST /api/v1/experiments` body for the form as it stands.
 *
 * A usable planned effect goes on the primary metric only, as
 * `expected_effect`; with none, no metric carries the key at all.
 *
 * A bandit (#1956) is the same body with `experiment_type: "bandit"`, no
 * `balance_within` (the API refuses balancing for a bandit, whatever the
 * switch says) and its algorithm appended as `optimization_type`. A split URL
 * experiment (#1961) is the same body with `experiment_type: "split_url"`, no
 * `balance_within`, no `optimization_type`, and `split_url_config` last. No other
 * type carries `optimization_type`, not even "fixed": the A/B and
 * multivariate bodies are the ones sent before plus `decision_criteria`
 * (#2598), which every type but a bandit carries, both keys filled
 * (experiment-new-ab-body.test.tsx).
 */
export function buildCreatePayload(state: ExperimentFormState): CreateExperimentRequest {
  const { name, key, description, hypothesis, type, rules, variants, metrics } = state;
  const plannedEffect = plannedEffectFraction(state.plannedEffectPct);
  const payload: CreateExperimentRequest = {
    name: name.trim(),
    key: (key || generateKey(name)).trim() || undefined,
    description: description.trim() || undefined,
    hypothesis: hypothesis.trim() || undefined,
    experiment_type: type,
    targeting_rules: rules.groups.length > 0 ? (rules as unknown as Record<string, unknown>) : null,
    variants: variants.map((v) => {
      const variant: CreateExperimentRequest['variants'][number] = {
        name: v.name.trim(),
        description: v.description.trim() || undefined,
        is_control: v.is_control,
        traffic_allocation: Number(v.traffic_allocation) || 0,
      };
      // Validation refuses a bad configuration before this is called; blank is none.
      const configuration = parseConfiguration(v.configuration_text);
      if (configuration.ok && configuration.value !== undefined) {
        variant.configuration = configuration.value;
      }
      return variant;
    }),
    metrics: metrics.map((m) => {
      const metric: CreateExperimentRequest['metrics'][number] = {
        name: m.name.trim(),
        event_name: m.event_name.trim(),
        metric_type: m.metric_type,
        is_primary: m.is_primary,
      };
      // A funnel (#2599) sends its steps, and the first as its event name.
      if (m.metric_type === 'funnel') {
        metric.definition = definitionOf(stepsShown(m.steps, m.event_name));
        metric.event_name = metric.definition.steps[0];
      }
      if (m.is_primary && plannedEffect !== undefined) metric.expected_effect = plannedEffect;
      // Sent only when true; without it the API stores false.
      if (m.lower_is_better === true) metric.lower_is_better = true;
      // Sent only when set, as a number; blank is no window, and no key.
      const typed = parseWindowHours(m.conversion_window_text);
      if (typed.ok && typed.hours !== null) metric.conversion_window_hours = typed.hours;
      // Sent only when ticked, its three settings as numbers; unticked is no guardrail, and no key.
      const guardrail = metricGuardrailForm(m).on ? metricGuardrailSettings({ ...m, guardrail_on: true }) : null;
      if (guardrail) metric.guardrail = guardrail;
      // Only a row picked from the metric library (#2213) carries its copy's description and link.
      if (m.fromLibrary && m.carried?.library_metric_id) {
        if (m.carried.description) metric.description = m.carried.description;
        metric.library_metric_id = m.carried.library_metric_id;
      }
      return metric;
    }),
    confidence_level: state.confidenceLevel,
    correction_method: state.correctionMethod,
  };
  // Decision criteria (#2598): always, both keys filled, right after the two
  // settings above, except for a bandit, which the API refuses them on.
  // Validation refuses a field with a problem before this is called.
  const criteria = type === 'bandit' ? null : buildCriteria(decisionCriteriaOf(state), false);
  if (criteria) payload.decision_criteria = criteria;
  // The activation event (#2599): only when one is typed.
  const activation = type === 'bandit' ? '' : (state.activationEvent ?? '').trim();
  if (activation) payload.activation_event_name = activation;
  if (state.bayesianEnabled) {
    payload.bayesian_enabled = true;
    // Only a change is sent: with all five at their defaults the API stores the defaults itself.
    const bayesianConfig = buildBayesianConfig(state.bayesianConfig);
    if (bayesianConfig) payload.bayesian_config = bayesianConfig;
  }
  if (state.sequentialEnabled) {
    payload.sequential_testing_enabled = true;
    // Only a change is sent (#2282): with alpha and tau² at their defaults no config goes, and the analysis uses its defaults.
    const sequentialConfig = createSequentialConfig(sequentialConfigOf(state));
    if (sequentialConfig) payload.sequential_testing_config = sequentialConfig;
  }
  // Sent only when a method is chosen, for every type (#2281): with None the body is the one sent before.
  const varianceReduction = createVarianceReduction(varianceReductionOf(state));
  if (varianceReduction) payload.variance_reduction_config = varianceReduction;
  if (type === 'bandit') {
    payload.optimization_type = state.optimizationType;
    return payload;
  }
  if (type === 'split_url') {
    // Always sent, one entry per variant in variant order: the API accepts a
    // split_url create without it, and that experiment cannot start. Name and
    // allocation are the values sent in `variants` above, so the API's
    // cross-field rules hold by construction; the address is trimmed and
    // otherwise exactly as typed (never `new URL().href`, which changes it).
    payload.split_url_config = {
      variants: payload.variants.map((v, i) => ({
        name: v.name,
        url: (variants[i].url ?? '').trim(),
        traffic_allocation: v.traffic_allocation,
      })),
    };
    return payload;
  }
  // Sent only when on: a draft that does not balance is created as before.
  const balance = buildBalancePayload(state.balance);
  if (balance) payload.balance_within = balance;
  return payload;
}

// --- guided setup's Visual card (#1545) -------------------------------------

/** A create request that makes a visual experiment. */
export interface VisualCreateRequest extends CreateExperimentRequest {
  visual_config: VisualConfig;
}

/** The refusal of a blank page address on the Visual card's step. */
export const VISUAL_PAGE_REQUIRED =
  'Enter the full address of a page, starting with https:// (or http:// for a local site).';

/** The Visual card's step: the name, then the page; the first problem, or null. */
export function visualStepProblem(state: Pick<ExperimentFormState, 'name' | 'visualPage'>): string | null {
  return checkName(state.name) ?? ((state.visualPage ?? '').trim() === '' ? VISUAL_PAGE_REQUIRED : null);
}

/**
 * The `POST /api/v1/experiments` body of the Visual card: an A/B experiment
 * with a control and Variant B at 50% each, no targeting and no metric (the
 * editor asks for who can join, the split and the metrics, on the page), and
 * one page, which is also the page the editor opens. The page is sent as
 * typed, trimmed: the API decides whether it can be one. No key is sent, so
 * the API makes one from the name. Like every create of guided setup but a
 * bandit's, it carries `decision_criteria` (#2598), at the defaults (no
 * target, 7 days): the step asks nothing about judging, and the draft's page
 * offers the fields.
 */
export function buildVisualCreatePayload(
  state: Pick<ExperimentFormState, 'name' | 'visualPage'>,
): VisualCreateRequest {
  const page = (state.visualPage ?? '').trim();
  return {
    name: state.name.trim(),
    experiment_type: 'a_b',
    variants: [
      { name: 'Control', is_control: true, traffic_allocation: 50 },
      { name: 'Variant B', is_control: false, traffic_allocation: 50 },
    ],
    metrics: [],
    visual_config: { version: 1, editor_url: page, pages: [{ match: 'exact', url: page }] },
    decision_criteria: { ...DEFAULT_CRITERIA },
  };
}

// --- design edit: a draft's variants and metrics (#1453) ---------------------
//
// `PUT /api/v1/experiments/{id}` REPLACES both lists in one commit: a variant
// or a metric left out is deleted, and a field left out of an item is reset to
// its default, with a 200. So the experiment page's design edit always sends
// every item, and every stored field of each, including the ones no editor
// shows (`MetricFormData.carried`).

/** A stored configuration as the variant editor shows it: indented JSON, or blank for none. */
export function configurationText(configuration: Record<string, unknown> | null | undefined): string {
  return configuration == null ? '' : JSON.stringify(configuration, null, 2);
}

function variantFromStored(variant: ExperimentVariant, visual: boolean): VariantFormData {
  const row: VariantFormData = {
    name: variant.name,
    description: variant.description ?? '',
    traffic_allocation: variant.traffic_allocation,
    is_control: variant.is_control,
    configuration_text: configurationText(variant.configuration),
  };
  if (visual) row.stored = { name: variant.name, visual_changes: variant.visual_changes ?? null };
  return row;
}

function metricFromStored(metric: ExperimentMetric, holdsPlannedEffect: boolean): MetricFormData {
  const guardrail = metric.guardrail ?? null;
  const steps = metric.metric_type === 'funnel' ? funnelSteps(metric.definition) : null;
  return {
    name: metric.name,
    event_name: metric.event_name,
    metric_type: metric.metric_type as MetricType,
    is_primary: metric.is_primary,
    lower_is_better: metric.lower_is_better === true,
    // Shown in its box, so a save sends it back unless it is changed there.
    conversion_window_text: metric.conversion_window_hours == null ? '' : String(metric.conversion_window_hours),
    ...(steps ? { steps } : {}),
    // Likewise the guardrail's controls (#2218): a box left as read sends the stored number.
    guardrail_on: guardrail !== null,
    guardrail_threshold_text: guardrail ? seedText(guardrail.max_harm_percent) : '',
    guardrail_action: guardrail ? guardrail.action : 'alert',
    guardrail_min_users_text: guardrail ? seedText(guardrail.min_users) : '1000',
    carried: {
      description: metric.description ?? null,
      aggregation_method: metric.aggregation_method ?? null,
      minimum_sample_size: metric.minimum_sample_size ?? null,
      expected_effect: holdsPlannedEffect ? null : (metric.expected_effect ?? null),
      event_value_path: metric.event_value_path ?? null,
      // Its settings only: the last check is the server's, never sent.
      guardrail: metric.guardrail
        ? {
            max_harm_percent: metric.guardrail.max_harm_percent,
            action: metric.guardrail.action,
            min_users: metric.guardrail.min_users,
          }
        : null,
      library_metric_id: metric.library_metric_id ?? null,
      delay_hours: metric.delay_hours ?? null,
      lookback_hours: metric.lookback_hours ?? null,
      definition: steps ? null : (metric.definition ?? null),
    },
  };
}

/**
 * The form state the design edit starts from: the experiment's variants and
 * metrics as stored, in the order the API listed them. The first primary
 * metric's `expected_effect` becomes `designPlannedEffect`. On a visual
 * experiment each row also keeps its stored name and page changes (`stored`).
 */
export function formStateFromExperiment(experiment: Experiment): ExperimentFormState {
  const planned = experiment.metrics.findIndex((m) => m.is_primary);
  const visual = experiment.visual_config != null;
  const state: ExperimentFormState = {
    ...createInitialFormState(),
    name: experiment.name,
    variants: experiment.variants.map((v) => variantFromStored(v, visual)),
    metrics: experiment.metrics.map((m, i) => metricFromStored(m, i === planned)),
    balance: balanceStateFromStored(experiment.balance_within),
    balanceStored: experiment.balance_within ?? null,
  };
  if (planned >= 0) state.designPlannedEffect = experiment.metrics[planned].expected_effect ?? null;
  return state;
}

/**
 * The design edit's body: exactly `{variants, metrics}`, both complete.
 *
 * - A variant carries all five `VariantBase` fields. A blank description and
 *   no configuration are sent as null. A variant of a visual experiment whose
 *   name changed also carries `visual_changes` as the page read it, null
 *   included (#1545); every other variant leaves it out, and the API keeps
 *   the page changes stored for the variant of the same name.
 * - A metric carries what the editor shows, plus `carried` as it was read.
 *   `aggregation_method` and `minimum_sample_size` are left out when they
 *   have no value (the API refuses null there and stores its default); the
 *   Optional fields are sent as null, `conversion_window_hours` (#1934)
 *   among them when its box is blank, `guardrail` (#2218) when the metric
 *   has none, and `library_metric_id` (#2213) when the metric has none.
 * - The primary metric's `expected_effect` is `designPlannedEffect`, so it
 *   moves to a new primary, as `buildCreatePayload` puts the planned effect on
 *   the primary only. With no stored primary, each metric keeps its own.
 *
 * Names and event names are trimmed, as on create. Validation
 * (`checkDesign`) refuses a configuration that does not parse before this is
 * called.
 */
export function buildDesignPayload(state: ExperimentFormState): ExperimentDesignUpdate {
  const variants = state.variants.map((v): DesignVariant => {
    const configuration = parseConfiguration(v.configuration_text);
    const variant: DesignVariant = {
      name: v.name.trim(),
      description: v.description === '' ? null : v.description,
      is_control: v.is_control,
      traffic_allocation: Number(v.traffic_allocation) || 0,
      configuration: configuration.ok && configuration.value !== undefined ? configuration.value : null,
    };
    if (v.stored && variant.name !== v.stored.name) variant.visual_changes = v.stored.visual_changes ?? null;
    return variant;
  });
  const metrics = state.metrics.map((m): DesignMetric => {
    const carried = m.carried;
    const takesPlan = m.is_primary && state.designPlannedEffect !== undefined;
    // Validation (`checkDesign`) refuses a window that does not parse before this is called.
    const typed = parseWindowHours(m.conversion_window_text);
    const metric: DesignMetric = {
      name: m.name.trim(),
      description: carried?.description ?? null,
      event_name: m.event_name.trim(),
      metric_type: m.metric_type,
      is_primary: m.is_primary,
      expected_effect: takesPlan ? (state.designPlannedEffect ?? null) : (carried?.expected_effect ?? null),
      event_value_path: carried?.event_value_path ?? null,
      lower_is_better: m.lower_is_better === true,
      // Every save carries it: a PUT that leaves it out clears the stored window.
      conversion_window_hours: typed.ok ? typed.hours : null,
      // Likewise the guardrail (#2218): as the row's controls hold it, its
      // untouched boxes as read; a row without the controls sends it as read.
      guardrail: metricGuardrailSettings(m),
      // The same for the library link (#2213): a metric added here has none.
      library_metric_id: carried?.library_metric_id ?? null,
      // And the delay and the lookback (#2599): no box here yet, so as read.
      delay_hours: carried?.delay_hours ?? null,
      lookback_hours: carried?.lookback_hours ?? null,
      // And a ratio's definition (#2599), as read; null for any other type but a funnel.
      definition: carried?.definition ?? null,
    };
    if (m.metric_type === 'funnel') {
      const funnel = definitionOf(stepsShown(m.steps, m.event_name));
      metric.definition = funnel;
      metric.event_name = funnel.steps[0];
    }
    if (carried?.aggregation_method != null) metric.aggregation_method = carried.aggregation_method;
    if (carried?.minimum_sample_size != null) metric.minimum_sample_size = carried.minimum_sample_size;
    return metric;
  });
  const body: ExperimentDesignUpdate = { variants, metrics };
  // Only a change to the setting is sent: a save that leaves it alone sends the two lists, as before.
  const balance = buildBalancePayload(state.balance);
  if (!sameBalance(balance, state.balanceStored ?? null)) body.balance_within = balance;
  return body;
}

/** The design edit's own refusals; every other one is guided setup's (`checkVariants`, `checkMetrics`). */
export const TWO_VARIANTS = 'An experiment needs at least two variants to start.';
export const ONE_CONTROL = 'Only one variant can be the control.';
export const ONE_PRIMARY = 'Only one metric can be the primary metric.';

/** The control a refusal is about, so the form can move focus there. */
export type DesignField =
  | { list: 'variants' | 'metrics'; index: -1; field: 'add' }
  | { list: 'variants'; index: number; field: 'name' | 'traffic_allocation' | 'is_control' | 'configuration' }
  | { list: 'metrics'; index: number; field: MetricField };

/** A funnel's step box (beta, #2599), counted from 0. */
export type FunnelStepField = `step_${number}`;

/** A metric row's controls a refusal can be about. */
export type MetricField =
  | FunnelStepField
  | 'name'
  | 'event_name'
  | 'metric_type'
  | 'is_primary'
  | 'conversion_window_hours'
  | 'guardrail_on'
  | MetricGuardrailField;

export interface DesignProblem {
  message: string;
  field: DesignField;
}

function indexesWhere<T>(items: T[], test: (item: T) => boolean): number[] {
  return items.flatMap((item, i) => (test(item) ? [i] : []));
}

/** The field `checkVariants`' first problem is about, found in the order it checks. */
function variantProblemField(variants: VariantFormData[]): DesignField {
  const unnamed = variants.findIndex((v) => !v.name.trim());
  if (unnamed >= 0) return { list: 'variants', index: unnamed, field: 'name' };
  if (!variants.some((v) => v.is_control)) return { list: 'variants', index: 0, field: 'is_control' };
  if (allocationTotalOf(variants) !== 100) return { list: 'variants', index: 0, field: 'traffic_allocation' };
  const empty = variants.findIndex(hasNoShare);
  if (empty >= 0) return { list: 'variants', index: empty, field: 'traffic_allocation' };
  const configuration = configurationProblems(variants).findIndex((p) => p !== null);
  return { list: 'variants', index: Math.max(configuration, 0), field: 'configuration' };
}

/** The field `checkMetrics`' first problem is about, found in the order it checks. */
function metricProblemField(metrics: MetricFormData[]): DesignField {
  const unknown = unknownMetricIndex(metrics);
  if (unknown >= 0) return { list: 'metrics', index: unknown, field: 'metric_type' };
  if (metrics.length === 0) return { list: 'metrics', index: -1, field: 'add' };
  const blank = metrics.findIndex(lacksNameOrEvent);
  if (blank >= 0) {
    return { list: 'metrics', index: blank, field: metrics[blank].name.trim() ? 'event_name' : 'name' };
  }
  const funnelProblem = metricFunnelProblem(metrics);
  if (funnelProblem) return { list: 'metrics', index: funnelProblem.index, field: funnelProblem.field };
  const names = metrics.map((m) => m.name.trim());
  const repeat = names.findIndex((name, i) => names.indexOf(name) !== i);
  if (repeat >= 0) return { list: 'metrics', index: repeat, field: 'name' };
  if (!metrics.some((m) => m.is_primary)) return { list: 'metrics', index: 0, field: 'is_primary' };
  const windowProblem = metricWindowProblem(metrics);
  if (windowProblem) return { list: 'metrics', index: windowProblem.index, field: 'conversion_window_hours' };
  const guardrailProblem = metricGuardrailProblem(metrics);
  if (guardrailProblem) return { list: 'metrics', index: guardrailProblem.index, field: guardrailProblem.field };
  return { list: 'metrics', index: 0, field: 'is_primary' };
}

/**
 * The design edit's first problem, or null when it can be sent. In order:
 * at least two variants (Start refuses fewer, and a scheduled draft would be
 * started without that check), guided setup's variant checks, exactly one
 * control, guided setup's metric checks, exactly one primary, and, on a bandit
 * (`bandit`), no ticked guardrail and no funnel as the primary. The API accepts one variant, no metric, two
 * controls and two primaries, so only this stops them.
 */
export function checkDesign(state: ExperimentFormState, bandit = false): DesignProblem | null {
  const { variants, metrics } = state;
  if (variants.length < 2) return { message: TWO_VARIANTS, field: { list: 'variants', index: -1, field: 'add' } };
  const variantProblem = checkVariants(variants);
  if (variantProblem !== null) return { message: variantProblem, field: variantProblemField(variants) };
  const controls = indexesWhere(variants, (v) => v.is_control);
  if (controls.length > 1) {
    return { message: ONE_CONTROL, field: { list: 'variants', index: controls[0], field: 'is_control' } };
  }
  const splitRefusal = balanceSplitProblem(state);
  if (splitRefusal !== null) {
    return { message: splitRefusal, field: { list: 'variants', index: 0, field: 'traffic_allocation' } };
  }
  const metricProblem = checkMetrics(metrics);
  if (metricProblem !== null) return { message: metricProblem, field: metricProblemField(metrics) };
  const primaries = indexesWhere(metrics, (m) => m.is_primary);
  if (primaries.length > 1) {
    return { message: ONE_PRIMARY, field: { list: 'metrics', index: primaries[0], field: 'is_primary' } };
  }
  const onBandit = bandit ? banditMetricProblem({ metrics, type: 'bandit' }) : null;
  if (onBandit) return { message: onBandit.message, field: { list: 'metrics', index: onBandit.index, field: onBandit.field } };
  return null;
}

// --- reducer -----------------------------------------------------------------

export type ExperimentFormAction =
  | { type: 'setName'; name: string }
  | { type: 'setKey'; key: string }
  | { type: 'setDescription'; description: string }
  | { type: 'setHypothesis'; hypothesis: string }
  | { type: 'setType'; experimentType: ExperimentType }
  /** Guided setup's Visual card (#1545). */
  | { type: 'setVisual' }
  | { type: 'setVisualPage'; page: string }
  | { type: 'setOptimizationType'; optimizationType: BanditOptimizationType }
  | { type: 'setRules'; rules: TargetingRules }
  | { type: 'setConfidenceLevel'; confidenceLevel: number }
  | { type: 'setCorrectionMethod'; correctionMethod: CorrectionMethod }
  | { type: 'setBayesianEnabled'; bayesianEnabled: boolean }
  | { type: 'setBayesianField'; field: BayesianNumberField; value: string }
  | { type: 'setSequentialEnabled'; sequentialEnabled: boolean }
  | { type: 'setSequentialField'; field: SequentialConfigField; value: string }
  | { type: 'setVarianceReductionMethod'; method: CreateMethod }
  | { type: 'setVarianceReductionField'; field: 'lookback' | 'percentile'; value: string }
  | { type: 'setPlannedEffect'; plannedEffectPct: string }
  | { type: 'setDecisionCriteriaField'; field: 'targetText' | 'daysText'; value: string }
  | { type: 'setActivationEvent'; value: string }
  | { type: 'setBalanceOn'; on: boolean }
  | { type: 'setBalanceGroupBy'; groupBy: BalanceFormState['groupBy'] }
  | { type: 'setBalanceCustomKey'; customKey: string }
  /** `from` is the key as it stood when the text field was entered. */
  | { type: 'commitBalanceCustomKey'; from: string }
  | { type: 'addBalanceValue'; value: string }
  | { type: 'removeBalanceValue'; index: number }
  | { type: 'addBalanceSegment'; segmentId: string }
  | { type: 'removeBalanceSegment'; index: number }
  | { type: 'moveBalanceSegment'; index: number; by: -1 | 1 }
  | { type: 'addVariant' }
  | { type: 'removeVariant'; index: number }
  | {
      type: 'changeVariant';
      index: number;
      field: keyof VariantFormData;
      value: string | number | boolean;
    }
  | { type: 'setControl'; index: number }
  | { type: 'addMetric' }
  /** A row copied from the metric library (#2213, beta), appended like `addMetric`'s. */
  | { type: 'pickLibraryMetric'; pick: LibraryPick }
  | { type: 'removeMetric'; index: number }
  | { type: 'changeMetric'; index: number; field: keyof MetricFormData; value: string | boolean | string[] }
  | { type: 'setPrimary'; index: number };

export function experimentFormReducer(
  state: ExperimentFormState,
  action: ExperimentFormAction,
): ExperimentFormState {
  switch (action.type) {
    case 'setName':
      return {
        ...state,
        name: action.name,
        key: state.keyEdited ? state.key : generateKey(action.name),
      };
    case 'setKey':
      return { ...state, key: action.key, keyEdited: true };
    case 'setDescription':
      return { ...state, description: action.description };
    case 'setHypothesis':
      return { ...state, hypothesis: action.hypothesis };
    case 'setType':
      // Choosing a type leaves the Visual card; the page typed there is kept for a return to it.
      return state.visual === undefined
        ? { ...state, type: action.experimentType }
        : { ...state, type: action.experimentType, visual: undefined };
    case 'setVisual':
      return { ...state, visual: true };
    case 'setVisualPage':
      return { ...state, visualPage: action.page };
    case 'setOptimizationType':
      return { ...state, optimizationType: action.optimizationType };
    case 'setRules':
      return { ...state, rules: action.rules };
    case 'setConfidenceLevel':
      return { ...state, confidenceLevel: action.confidenceLevel };
    case 'setCorrectionMethod':
      return { ...state, correctionMethod: action.correctionMethod };
    case 'setBayesianEnabled':
      return { ...state, bayesianEnabled: action.bayesianEnabled };
    case 'setBayesianField':
      return { ...state, bayesianConfig: { ...state.bayesianConfig, [action.field]: action.value } };
    case 'setSequentialEnabled':
      // The values typed stay: ticking the box again finds them.
      return { ...state, sequentialEnabled: action.sequentialEnabled };
    case 'setSequentialField':
      return withSequentialConfig(state, { ...sequentialConfigOf(state), [action.field]: action.value });
    case 'setVarianceReductionMethod':
      // The values typed stay: choosing the method again finds them.
      return withVarianceReduction(state, { ...varianceReductionOf(state), method: action.method });
    case 'setVarianceReductionField':
      return withVarianceReduction(state, { ...varianceReductionOf(state), [action.field]: action.value });
    case 'setDecisionCriteriaField':
      return withDecisionCriteria(state, { ...decisionCriteriaOf(state), [action.field]: action.value });
    case 'setActivationEvent': {
      const { activationEvent: _previous, ...rest } = state;
      return action.value === '' ? rest : { ...rest, activationEvent: action.value };
    }
    case 'setPlannedEffect':
      return { ...state, plannedEffectPct: action.plannedEffectPct };

    case 'setBalanceOn':
      return { ...state, balance: { ...state.balance, on: action.on } };
    case 'setBalanceGroupBy':
      // The values belong to the key they were listed for.
      return { ...state, balance: { ...state.balance, groupBy: action.groupBy, values: [] } };
    case 'setBalanceCustomKey':
      // Typing only changes the text: a typo fixed mid-word keeps the values listed so far.
      return { ...state, balance: { ...state.balance, customKey: action.customKey } };
    case 'commitBalanceCustomKey':
      // The key is settled (blur or Enter): values listed for another key do not go with this one.
      if (state.balance.customKey === action.from) return state;
      return { ...state, balance: { ...state.balance, values: [] } };
    case 'addBalanceValue':
      // A value is matched exactly, so it is kept as typed; only nothing is not added.
      if (action.value.trim() === '') return state;
      return { ...state, balance: { ...state.balance, values: [...state.balance.values, action.value] } };
    case 'removeBalanceValue':
      return {
        ...state,
        balance: { ...state.balance, values: state.balance.values.filter((_, i) => i !== action.index) },
      };
    case 'addBalanceSegment':
      if (action.segmentId === '' || state.balance.segments.includes(action.segmentId)) return state;
      return { ...state, balance: { ...state.balance, segments: [...state.balance.segments, action.segmentId] } };
    case 'removeBalanceSegment':
      return {
        ...state,
        balance: { ...state.balance, segments: state.balance.segments.filter((_, i) => i !== action.index) },
      };
    case 'moveBalanceSegment': {
      const to = action.index + action.by;
      if (to < 0 || to >= state.balance.segments.length) return state;
      const segments = [...state.balance.segments];
      [segments[action.index], segments[to]] = [segments[to], segments[action.index]];
      return { ...state, balance: { ...state.balance, segments } };
    }

    case 'addVariant':
      return {
        ...state,
        variants: [
          ...state.variants,
          {
            name: `Variant ${state.variants.length}`,
            description: '',
            traffic_allocation: 0,
            is_control: false,
          },
        ],
      };
    case 'removeVariant':
      return { ...state, variants: state.variants.filter((_, i) => i !== action.index) };
    case 'changeVariant':
      return {
        ...state,
        variants: state.variants.map((v, i) =>
          i === action.index ? { ...v, [action.field]: action.value } : v,
        ),
      };
    case 'setControl':
      return {
        ...state,
        variants: state.variants.map((v, i) => ({ ...v, is_control: i === action.index })),
      };

    case 'addMetric':
      return {
        ...state,
        metrics: [
          ...state.metrics,
          {
            name: '',
            event_name: '',
            metric_type: 'conversion',
            is_primary: state.metrics.length === 0,
          },
        ],
      };
    case 'pickLibraryMetric': {
      const { pick } = action;
      const row: MetricFormData = {
        name: pick.name,
        event_name: pick.event_name,
        metric_type: pick.metric_type,
        is_primary: state.metrics.length === 0,
        lower_is_better: pick.lower_is_better,
        carried: {
          description: pick.description,
          aggregation_method: null,
          minimum_sample_size: null,
          expected_effect: null,
          event_value_path: null,
          guardrail: null,
          library_metric_id: pick.library_metric_id,
        },
        fromLibrary: pick,
      };
      if (pick.conversion_window_hours !== null) row.conversion_window_text = String(pick.conversion_window_hours);
      const steps = funnelSteps(pick.definition);
      if (steps) row.steps = steps;
      return { ...state, metrics: [...state.metrics, row] };
    }
    case 'removeMetric': {
      const next = state.metrics.filter((_, i) => i !== action.index);
      if (next.length > 0 && !next.some((m) => m.is_primary)) {
        next[0] = { ...next[0], is_primary: true };
      }
      return { ...state, metrics: next };
    }
    case 'changeMetric':
      return {
        ...state,
        metrics: state.metrics.map((m, i) =>
          i === action.index ? { ...m, [action.field]: action.value } : m,
        ),
      };
    case 'setPrimary':
      return {
        ...state,
        metrics: state.metrics.map((m, i) => ({ ...m, is_primary: i === action.index })),
      };
  }
}
