/**
 * Experiment types. Field names mirror the backend response/request schemas in
 * `backend/app/schemas/experiment.py` (`ExperimentResponse`, `ExperimentCreate`,
 * `VariantResponse`, `MetricResponse`) — do not rename them client-side.
 */
import { CorrectionMethod, VarianceReductionMethod } from './results';

export type ExperimentStatus = 'draft' | 'active' | 'paused' | 'completed' | 'archived';
export type ExperimentType = 'a_b' | 'mv' | 'split_url' | 'bandit';
export type MetricType = 'conversion' | 'revenue' | 'count' | 'duration' | 'custom' | 'funnel';
export type OptimizationType = 'fixed' | 'thompson_sampling' | 'ucb1' | 'epsilon_greedy';

/**
 * One page change (`SetText`, `SetAttribute`, `SetImage`, `Hide`, `SetStyle`
 * in the OpenAPI snapshot), told apart by `op`. Every change names its
 * element by `selector`; none stores a name for the element.
 */
export type VisualChange =
  | { op: 'set_text'; selector: string; text: string }
  | { op: 'set_attribute'; selector: string; name: 'alt' | 'title' | 'aria-label' | 'placeholder' | 'href'; value: string }
  | { op: 'set_image'; selector: string; src: string; alt?: string | null }
  | { op: 'hide'; selector: string }
  | { op: 'set_style'; selector: string; styles: Record<string, string> };

/** `VisualChanges`: a variant's page changes. */
export interface VisualChanges {
  version: number;
  changes: VisualChange[];
}

/** `VisualPage`: `exact` is one page, `prefix` the page and every page below it. */
export interface VisualPage {
  match: 'exact' | 'prefix';
  url: string;
}

/** `VisualConfig`: a visual experiment's pages, the editor's page and its goals. */
export interface VisualConfig {
  version: number;
  editor_url: string;
  pages: VisualPage[];
  goals?: Record<string, unknown>[];
}

/** `VariantResponse` */
export interface ExperimentVariant {
  id: string;
  name: string;
  description?: string | null;
  is_control: boolean;
  /** Percentage of traffic (0–100). */
  traffic_allocation: number;
  configuration?: Record<string, unknown> | null;
  /**
   * The variant's page changes (#1545), on a visual experiment only. The
   * response types it as any object, so a reader checks its shape.
   */
  visual_changes?: VisualChanges | Record<string, unknown> | null;
  experiment_id?: string;
  created_at?: string;
  updated_at?: string;
}

/** `MetricResponse` */
export interface ExperimentMetric {
  id: string;
  name: string;
  description?: string | null;
  event_name: string;
  metric_type: MetricType | string;
  is_primary: boolean;
  aggregation_method?: string;
  minimum_sample_size?: number;
  expected_effect?: number | null;
  event_value_path?: string | null;
  lower_is_better?: boolean;
  /**
   * Beta (#1934): only events in this many hours from each user's assignment
   * count, 1 to 8,760. Null or absent: no window.
   */
  conversion_window_hours?: number | null;
  /**
   * Beta (#2218): the metric's guardrail and its last check, or null. Set on
   * the metric's row in guided setup, the single-page form and a draft's
   * design edit (which sends the three settings back unchanged unless they are
   * edited), and shown with its last check on the experiment page.
   */
  guardrail?: MetricGuardrail | null;
  /**
   * Beta (#2213): the library metric this metric was copied from, or null. A
   * record only: changing the library metric never changes this metric.
   */
  library_metric_id?: string | null;
  /** Beta (#2599): the metric's delay and lookback in hours, or null. */
  delay_hours?: number | null;
  lookback_hours?: number | null;
  /** Beta (#2599): a ratio's numerator and denominator, or a funnel's steps; null for any other type. */
  definition?: MetricDefinition | null;
  experiment_id?: string;
  created_at?: string;
  updated_at?: string;
}

/** A metric guardrail's settings, as a request sets them (#2218, beta). */
export interface GuardrailSettings {
  max_harm_percent: number;
  action: 'alert' | 'pause';
  min_users: number;
}

/** A metric's guardrail as the API answers it: its settings and last check. */
export interface MetricGuardrail extends GuardrailSettings {
  state: 'not_measured' | 'no_breach' | 'breached';
  reason: string | null;
  checked_at: string | null;
  reading: Record<string, unknown> | null;
  acted_at: string | null;
  action_result: string | null;
}

/**
 * What an experiment balances its split within (beta): an attribute of the
 * assign `context` with the values to keep apart (`values` is left out for a
 * closed `web_*` key), or saved segments by id, in the order listed.
 */
export interface BalanceWithin {
  attribute?: string;
  values?: string[];
  segments?: string[];
}

/** `ExperimentResponse` */
export interface Experiment {
  id: string;
  name: string;
  key: string | null;
  description?: string | null;
  hypothesis?: string | null;
  experiment_type: ExperimentType | string;
  status: ExperimentStatus;
  targeting_rules: Record<string, unknown> | null;
  tags?: string[] | null;
  /** Null once the creator's account has been removed. */
  owner_id: string | null;
  /**
   * The owner's full name, else their username when it contains no `@`, else
   * null; never their email (#921). Only `GET /api/v1/experiments/{id}`
   * carries it: the list and the other experiment routes leave it out.
   */
  owner_name?: string | null;
  start_date: string | null;
  end_date: string | null;
  /** When a PAUSED experiment resumes by itself; null when none is scheduled. */
  resume_at?: string | null;
  created_at: string;
  updated_at: string;
  variants: ExperimentVariant[];
  metrics: ExperimentMetric[];
  sequential_testing_enabled?: boolean;
  sequential_testing_method?: string | null;
  sequential_testing_config?: Record<string, unknown> | null;
  mutual_exclusion_group_id?: string | null;
  variance_reduction_config?: Record<string, unknown> | null;
  optimization_type?: OptimizationType | string;
  experiment_metadata?: Record<string, unknown> | null;
  split_url_config?: Record<string, unknown> | null;
  /**
   * How the results are judged (#580). Set on create, changeable only while
   * the experiment is a draft: a PUT carrying either afterwards is refused.
   */
  confidence_level?: number;
  correction_method?: CorrectionMethod;
  /** Whether results also carry a Bayesian analysis of the primary metric (#216). */
  bayesian_enabled?: boolean;
  /**
   * Null when the experiment balances nothing. Absent when the server is older
   * than the feature and does not answer the field at all.
   */
  balance_within?: BalanceWithin | null;
  /**
   * A visual experiment's settings (#1545): anything but null makes the
   * experiment visual. The response types it as any object, so a reader
   * checks its shape.
   */
  visual_config?: VisualConfig | Record<string, unknown> | null;
  /**
   * The version of a visual experiment's design that this answer shows (#1545);
   * null without `visual_config`. Start sends it back, and the API refuses a
   * start whose version is not the stored one.
   */
  design_etag?: string | null;
  /**
   * Beta (#2598): how the results judge this experiment, as stored, both keys
   * always present; null when it has none. Absent from a server older than
   * the field, which ignores the criteria a create or an update sends, so the
   * forms compare it with what they sent (`sameCriteria`).
   */
  decision_criteria?: DecisionCriteria | null;
  /**
   * Beta (#2599): the event that decides which assigned users the results
   * count, and from when; null when every one counts. Absent from a server
   * older than the field, which ignores the one a request sends.
   */
  activation_event_name?: string | null;
}

/**
 * `decision_criteria` (beta, #2598): a target effect in the lead metric's
 * improvement direction (`relative`: a fraction of the control's value, 0.05
 * is +5%; `absolute`: in the metric's unit, a share of users for a conversion
 * metric), or null for none; and the fewest whole calendar days the
 * experiment runs before it can be decided, 0 to 365.
 */
export interface DecisionCriteria {
  target_effect: { kind: 'relative' | 'absolute'; value: number } | null;
  min_runtime_days: number;
}

/** `VariantBase` (create payload) */
export interface VariantInput {
  name: string;
  description?: string;
  is_control: boolean;
  traffic_allocation: number;
  configuration?: Record<string, unknown>;
}

/** `MetricBase` (create payload) */
export interface MetricInput {
  name: string;
  description?: string;
  event_name: string;
  metric_type: MetricType;
  is_primary: boolean;
  aggregation_method?: string;
  minimum_sample_size?: number;
  expected_effect?: number;
  event_value_path?: string;
  lower_is_better?: boolean;
  /** Sent only when the form has a window; without it the metric has none. */
  conversion_window_hours?: number;
  /** Sent only when the row's guardrail is ticked (beta, #2218); without it the metric has none. */
  guardrail?: GuardrailSettings;
  /** Beta (#2213): sent only for a metric picked from the metric library. */
  library_metric_id?: string;
  /** Beta (#2599): a funnel's steps; sent only for a funnel. */
  definition?: FunnelDefinition;
}

/**
 * `VariantBase` as the dashboard's design edit sends it: all five fields,
 * every time. An Optional field with no value is sent as null.
 */
export interface DesignVariant {
  name: string;
  description: string | null;
  is_control: boolean;
  traffic_allocation: number;
  configuration: Record<string, unknown> | null;
  /**
   * Sent only for a variant of a visual experiment whose name the form
   * changed (#1545), as the page read it, null included. Left out, the API
   * keeps the page changes stored for the variant of the same name, so a
   * renamed variant would lose its own.
   */
  visual_changes?: VisualChanges | Record<string, unknown> | null;
}

/**
 * `MetricBase` as the dashboard's design edit sends it. The Optional fields
 * (`description`, `expected_effect`, `event_value_path`,
 * `conversion_window_hours`, `guardrail`, `library_metric_id`) are sent as null
 * when they have no value;
 * `aggregation_method` and `minimum_sample_size` have non-null defaults and
 * are left out instead, because null is refused there.
 */
export interface DesignMetric {
  name: string;
  description: string | null;
  event_name: string;
  metric_type: MetricType;
  is_primary: boolean;
  aggregation_method?: string;
  minimum_sample_size?: number;
  expected_effect: number | null;
  event_value_path: string | null;
  lower_is_better: boolean;
  conversion_window_hours: number | null;
  guardrail: GuardrailSettings | null;
  library_metric_id: string | null;
  /** Beta (#2599): sent back as read; the design edit has no box for them yet. */
  delay_hours: number | null;
  lookback_hours: number | null;
  /** Beta (#2599): a funnel's steps as typed, or a ratio's definition sent back as read. */
  definition: MetricDefinition | null;
}

/**
 * One side of a ratio metric (beta, #2599): the event it counts, and whether
 * each user's side is the number of those events or the total of their values.
 */
export interface RatioSide {
  event_name: string;
  value: 'count' | 'sum';
}

/** A ratio metric's numerator and denominator (beta, #2599). */
export interface RatioDefinition {
  numerator: RatioSide;
  denominator: RatioSide;
}

/** A funnel metric's steps (beta, #2599): 2 to 6 event names, in order. */
export interface FunnelDefinition {
  steps: string[];
}

/** What a metric of more than one event counts (beta, #2599). */
export type MetricDefinition = RatioDefinition | FunnelDefinition;

/**
 * The body of a design edit (`PUT /api/v1/experiments/{id}`): exactly the two
 * lists, both complete. The update replaces both lists wholesale, so a
 * variant, a metric or a field left out would be deleted or reset.
 */
export interface ExperimentDesignUpdate {
  variants: DesignVariant[];
  metrics: DesignMetric[];
  /**
   * Sent only when the form changed it (null turns balancing off), so a save
   * that does not touch it leaves the stored setting and its server-side state
   * alone.
   */
  balance_within?: BalanceWithin | null;
}

/**
 * `BayesianConfig` as the new-experiment form sends it (#442): its four numbers
 * and `prior_family`, which the form always sends as "beta" (T337), never
 * `rope`. The API refuses alpha, beta or loss_threshold <= 0 and a
 * credible_level outside (0, 1).
 */
export interface BayesianConfigInput {
  prior_family: 'beta' | 'normal' | 'gamma';
  alpha: number;
  beta: number;
  loss_threshold: number;
  credible_level: number;
}

/**
 * `VarianceReductionConfig` as the dashboard sends it (#2281). The new
 * experiment form sends the method and the one setting that method reads; a
 * draft's page sends all four keys, because a PUT replaces the stored setting
 * whole. The API refuses a lookback outside 1 to 90 days and a percentile
 * outside 50 to 100. A type, not an interface, so it is also an
 * `Experiment['variance_reduction_config']`.
 */
export type VarianceReductionConfigInput = {
  method: VarianceReductionMethod;
  covariate_metric_id?: string | null;
  covariate_lookback_days?: number;
  winsorization_percentile?: number;
};

/**
 * `SequentialTestingConfigInput` as the dashboard sends it (#2282). The new
 * experiment form sends only alpha and tau²; a draft's page sends all five
 * keys, because a PUT replaces the stored config whole. The API refuses an
 * alpha outside (0, 0.2] and a tau² outside (0, 1]. A type, not an interface,
 * so it is also an `Experiment['sequential_testing_config']`.
 */
export type SequentialTestingConfigInput = {
  method?: 'msprt' | 'always_valid';
  alpha?: number;
  tau_squared?: number;
  spending_function?: 'obrien_fleming' | 'pocock';
  planned_looks?: number;
};

/** `ExperimentCreate` */
export interface CreateExperimentRequest {
  name: string;
  key?: string;
  description?: string;
  hypothesis?: string;
  experiment_type: ExperimentType;
  targeting_rules?: Record<string, unknown> | null;
  tags?: string[];
  status?: ExperimentStatus;
  variants: VariantInput[];
  metrics: MetricInput[];
  optimization_type?: OptimizationType;
  /** 0.80 to 0.99; the API's default is 0.95. */
  confidence_level?: number;
  /** The API's default is `benjamini_hochberg`. */
  correction_method?: CorrectionMethod;
  /** Sent only when true; with no `bayesian_config` the API then stores its default Bayesian settings. */
  bayesian_enabled?: boolean;
  /** Sent only with `bayesian_enabled`, and only when a field differs from the API's default. */
  bayesian_config?: BayesianConfigInput;
  /** Sent only when true (beta). */
  sequential_testing_enabled?: boolean;
  /**
   * Sent only with `sequential_testing_enabled`, and only when alpha or tau²
   * differs from the API's default, as those two keys: the API stores the
   * other three at their defaults.
   */
  sequential_testing_config?: SequentialTestingConfigInput;
  /** Sent only when a method other than None is chosen: with None the body is the one sent before. */
  variance_reduction_config?: VarianceReductionConfigInput;
  /** Sent only when balancing is on. */
  balance_within?: BalanceWithin;
  /**
   * Sent for, and only for, a `split_url` experiment (#1961): one entry per
   * experiment variant, with the same name and allocation, and the page as typed.
   */
  split_url_config?: { variants: Array<{ name: string; url: string; traffic_allocation: number }> };
  /**
   * Beta (#2598). Sent by both views of the new-experiment form and by guided
   * setup's Visual card (at the defaults), both keys filled; never for a
   * bandit, which the API refuses criteria on.
   */
  decision_criteria?: DecisionCriteria;
  /** Beta (#2599). Sent only when one is typed; never for a bandit, which the API refuses it on. */
  activation_event_name?: string;
}

/** `ExperimentListResponse` (offset pagination: `skip`/`limit`). */
export interface ExperimentListResponse {
  items: Experiment[];
  total: number;
  skip: number;
  limit: number;
}

export const EXPERIMENT_STATUS_LABELS: Record<ExperimentStatus, string> = {
  draft: 'Draft',
  active: 'Active',
  paused: 'Paused',
  completed: 'Completed',
  archived: 'Archived',
};

/** The traffic algorithm of an adaptive experiment, in words; `fixed` is a plain split. */
export const OPTIMIZATION_TYPE_LABELS: Record<OptimizationType, string> = {
  fixed: 'Fixed split',
  thompson_sampling: 'Thompson sampling',
  ucb1: 'UCB1',
  epsilon_greedy: 'Epsilon-greedy',
};

export const EXPERIMENT_TYPE_LABELS: Record<ExperimentType, string> = {
  a_b: 'A/B Test',
  mv: 'Multivariate',
  split_url: 'Split URL',
  bandit: 'Bandit',
};

export const METRIC_TYPE_LABELS: Record<MetricType, string> = {
  conversion: 'Conversion',
  revenue: 'Revenue',
  count: 'Count',
  duration: 'Duration',
  custom: 'Custom',
  funnel: 'Funnel (beta)',
};

/**
 * Whether this dashboard knows a metric type: a key of `METRIC_TYPE_LABELS`,
 * the one list the type's selects and labels are built from. A newer server
 * may send another (`ratio`), and the dashboard must not read it as a
 * conversion.
 */
export function isKnownMetricType(type: string): type is MetricType {
  return Object.prototype.hasOwnProperty.call(METRIC_TYPE_LABELS, type);
}

/** What a stored metric, or a result, says when this dashboard does not know its type or analysis. */
export const NEWER_THAN_DASHBOARD = '(newer than this dashboard: change it through the API)';

/** The read-only line for a type this dashboard does not know: the type as the API sent it, then why it cannot be edited. */
export function unknownMetricLine(type: string): string {
  return `${type} ${NEWER_THAN_DASHBOARD}`;
}

/** The same for a result, which nobody edits: there is nothing to change. */
export const NEWER_READ_ONLY = '(newer than this dashboard)';

/**
 * What stands in for a value of the API's that this dashboard does not know:
 * "Unknown recommendation (newer than this dashboard)". The value itself is
 * not shown, and never reads as another, known one.
 */
export function unknownValueText(what: string): string {
  return `Unknown ${what} ${NEWER_READ_ONLY}`;
}

/** The refusal of a save that would replace a metric this dashboard cannot show. */
export const UNKNOWN_METRIC_SAVE_REFUSAL =
  'This experiment has a metric of a type this dashboard does not know. Saving here would drop it, so Save is off: change it through the API.';

/** The same for a library metric, which has its own form. */
export const UNKNOWN_LIBRARY_SAVE_REFUSAL =
  'This metric has a type this dashboard does not know, so it cannot be changed here: change it through the API.';

export const EXPERIMENT_STATUS_COLORS: Record<ExperimentStatus, string> = {
  draft: 'bg-slate-100 text-slate-700',
  active: 'bg-green-100 text-green-800',
  paused: 'bg-yellow-100 text-yellow-800',
  completed: 'bg-blue-100 text-blue-800',
  archived: 'bg-gray-100 text-gray-600',
};

/** Human label for `experiment_type`; falls back to the raw value for unknown types. */
export function experimentTypeLabel(type: string | null | undefined): string {
  if (!type) return '—';
  return EXPERIMENT_TYPE_LABELS[type as ExperimentType] ?? type;
}

/** Human label for a status; unknown values are shown as-is. */
export function experimentStatusLabel(status: string | null | undefined): string {
  if (!status) return '—';
  return EXPERIMENT_STATUS_LABELS[status as ExperimentStatus] ?? status;
}

export function experimentStatusColor(status: string | null | undefined): string {
  return EXPERIMENT_STATUS_COLORS[status as ExperimentStatus] ?? 'bg-slate-100 text-slate-700';
}
