import { SequentialTestingResponse } from './sequential';

// Issue #28: Dimensional breakdown types
export interface SegmentVariantResult {
  variant_id: string;
  variant_name: string;
  is_control: boolean;
  sample_size: number;
  conversions: number | null;
  mean: number;
  confidence_interval: [number, number] | null;
  p_value: number | null;
  is_significant: boolean;
}

export interface SegmentBreakdown {
  segment_value: string;
  sample_size: number;
  variants: SegmentVariantResult[];
}

export interface DimensionalBreakdownResponse {
  dimension: string;
  /** The metric the rows read; absent from a server older than the field. */
  metric_id?: string | null;
  /**
   * How each segment's variants are compared: 'mean' gives each row's mean per
   * assigned user (Welch's t-test), 'proportion' the share of users who
   * converted. Absent from an older server, which compared every metric as a
   * proportion.
   */
  analysis?: 'proportion' | 'mean';
  is_exploratory: boolean;
  adjusted_alpha: number;
  has_heterogeneous_effects: boolean;
  hte_warning: string | null;
  segments: SegmentBreakdown[];
}

/** Why a balanced experiment's estimate over its groups is null (#448). */
export type BalancedGroupsNoEstimateReason = 'mean_metric' | 'sequential_testing' | 'too_few_users';

/** `BalancedGroupsEstimate`: one treatment against the control, over every group. */
export interface BalancedGroupsEstimate {
  variant_id: string;
  variant_name: string;
  /** A difference of shares (0.02 is 2 percentage points); null when the treatment has no users. */
  absolute_difference: number | null;
  /** At the response's confidence_level, not adjusted; null when standard_error is 0 or null. */
  absolute_difference_ci: [number, number] | null;
  standard_error: number | null;
  relative_improvement_pct: number | null;
  /** Null when standard_error is 0 or null, never 0.0. */
  p_value: number | null;
  /** Corrected across the treatments; null with no correction. */
  adjusted_p_value: number | null;
  /** Not a verdict: the experiment's results carry its decision. */
  is_significant: boolean;
}

/** `MergedGroup`: a group with too few users, counted in the estimate with a larger one. */
export interface MergedGroup {
  group: string;
  into: string;
}

/**
 * `GET /results/{id}/balanced-groups` (beta, #448): an experiment that
 * balances its split within groups, by the group each user was balanced in
 * when they were assigned, and one estimate over the groups.
 */
export interface BalancedGroupsResponse {
  experiment_id: string;
  confidence_level: number;
  correction_method: CorrectionMethod;
  /** One row per stored group: the breakdown's rows, `other` and `unknown` last. */
  groups: DimensionalBreakdownResponse;
  /** One entry per treatment; null with `reason`. */
  overall: BalancedGroupsEstimate[] | null;
  reason: BalancedGroupsNoEstimateReason | null;
  merged_groups: MergedGroup[];
  /** Users split without balancing, those whose row stored no group included. */
  users_outside_blocks: number;
  /** The share in `unknown` of the users whose group was stored; null when none was. */
  unknown_share: number | null;
  engine_version: string;
}

export type RecommendationAction =
  | 'SHIP_VARIANT'
  | 'KEEP_CONTROL'
  | 'CONTINUE_TESTING'
  | 'INCONCLUSIVE';

export type EffectSizeLabel = 'negligible' | 'small' | 'medium' | 'large';

/** `DecisionReason`: one check behind the decision of an experiment with criteria (#2598). */
export interface DecisionReason {
  code: 'sample_ratio' | 'guardrail' | 'runtime' | 'sample_size' | 'effect';
  status: 'met' | 'not_met' | 'not_assessed';
  metric_id: string | null;
  /** An effect's treatment, or the variant with the fewest users for sample_size. */
  variant_id: string | null;
  /** In `unit`; for an effect, the difference treatment minus control. */
  observed: number | null;
  required: number | null;
  /** What is missing, in words; null when the check is met. */
  missing: string | null;
  unit: 'relative' | 'absolute' | 'days' | 'users' | 'p_value' | 'percent' | null;
  interval: [number, number] | null;
  interval_source: 'fixed_horizon' | 'always_valid' | null;
  /** runtime: when a running experiment reaches its minimum runtime. */
  ready_at: string | null;
  /** guardrail: when it was last checked. */
  checked_at: string | null;
  sentence: string;
}

/** The decision criteria an experiment was decided against. */
export interface DecisionCriteriaRead {
  target_effect: { kind: 'relative' | 'absolute'; value: number } | null;
  min_runtime_days: number;
}

/**
 * `DecisionBlock`: how an experiment with decision criteria was decided. The
 * verdict is the summary's recommendation; the page shows it and never computes one.
 */
export interface DecisionBlock {
  /** Null when the stored criteria cannot be read (the verdict is then INCONCLUSIVE). */
  criteria: DecisionCriteriaRead | null;
  verdict: RecommendationAction;
  /** The variant to ship, for SHIP_VARIANT. */
  variant_id: string | null;
  /** The index in `reasons` of the check that decided the verdict. */
  deciding_reason: number | null;
  evaluated_at: string;
  reasons: DecisionReason[];
}

export interface ExperimentSummaryData {
  total_users: number;
  total_events: number;
  duration_days: number;
  has_winner: boolean;
  winning_variant_id: string | null;
  recommendation: RecommendationAction;
  /** The engine's one-sentence explanation of the recommendation. */
  recommendation_reason: string;
  /**
   * Null without decision criteria and for a segment's results; absent from a
   * server older than the field.
   */
  decision?: DecisionBlock | null;
}

/** The test that produced a variant's p_value (backend StatisticalTest). */
export type StatisticalTestUsed =
  | 'fisher_exact'
  | 'z_test_proportions'
  | 'welch_t_test'
  | 'permutation_t_test';

/** Multiple-comparison correction (backend CorrectionMethod). Only these three exist. */
export type CorrectionMethod = 'none' | 'bonferroni' | 'benjamini_hochberg';

export interface VariantResult {
  variant_id: string;
  variant_name: string;
  is_control: boolean;
  sample_size: number;
  conversions: number | null;
  mean: number;
  std_dev: number | null;
  confidence_interval: [number, number] | null;
  p_value: number | null;
  adjusted_p_value: number | null;
  is_significant: boolean;
  effect_size: number | null;
  effect_size_label: EffectSizeLabel | null;
  relative_improvement_pct: number | null;
  power: number | null;
  /** The test behind p_value; null for the control variant. */
  statistical_test_used?: StatisticalTestUsed | null;
  /**
   * This variant's mean minus the control's, in the unit of `mean`: for a
   * metric analysed as a proportion a difference of shares (0.012 is 1.2
   * percentage points), for one analysed as a mean a difference per assigned
   * user. Null for the control; for a proportion when either variant has no
   * users; for a mean when either has fewer than 2. Absent from a server
   * older than the field, and null for every proportion from a server older
   * than #1496.
   */
  absolute_difference?: number | null;
  /**
   * The interval of `absolute_difference` at the response's
   * confidence_level, not adjusted for multiple comparisons. Null when
   * `absolute_difference` is, and for a mean when neither variant's per-user
   * values vary.
   */
  absolute_difference_ci?: [number, number] | null;
  /**
   * The interval of `relative_improvement_pct`, in percent, at the
   * response's confidence_level and not adjusted (#1496). A proportion's
   * lower end is never below -100%; it is null when the control has no
   * conversions. A mean's is also null when the control's mean is 0, or when
   * its mean plus or minus its margin reaches 0. Absent from a server older
   * than the field.
   */
  relative_improvement_pct_ci?: [number, number] | null;
  /**
   * `absolute_difference` times this variant's `sample_size`: converting
   * users for a proportion, the total of the users' values (or, for a count,
   * events) for a mean. A plain number, never projected. Null for the control
   * and when `absolute_difference` is. Absent from a server older than #1496:
   * the table then has no Impact column.
   */
  incremental_impact?: number | null;
  /** `absolute_difference_ci` times `sample_size`, not adjusted; null when it is. */
  incremental_impact_ci?: [number, number] | null;
  /**
   * Of this variant's users, how many had less than the metric's conversion
   * window (beta, #1934) when the results were computed, or before a
   * completed experiment ended. Null when the metric has no window, and for a
   * paused experiment or an archived one with no end. Absent from a server
   * older than the field: the page then says nothing about the window.
   */
  open_window_users?: number | null;
}

/**
 * How a metric's variants are compared (backend MetricResult.analysis):
 * 'mean' is a revenue, count, duration or custom metric's value per assigned
 * user (for a count, its number of events; otherwise its events' total
 * value), by Welch's t-test; 'proportion' is a conversion metric's share of
 * users who sent the metric's event.
 */
export type MetricAnalysis = 'proportion' | 'mean';

/** One variant at one step of a funnel (beta, #2599): `mean` is a share of its assigned users. */
export interface FunnelStepVariantResult extends VariantResult {
  /** Its users at this step over those at the step before; null for the first step, or when nobody did that one. */
  share_of_previous_step: number | null;
}

/** One step of a funnel (beta, #2599). */
export interface FunnelStepResult {
  /** From 1. */
  step: number;
  event_name: string;
  variants: FunnelStepVariantResult[];
}

export interface MetricResult {
  metric_id: string;
  metric_name: string;
  metric_type: 'conversion' | 'revenue' | 'count' | 'duration' | 'custom' | 'funnel';
  is_primary: boolean;
  /**
   * True when a decrease is the good direction for this metric. The winner,
   * the recommendation and the table's better/worse read it. Absent from a
   * server older than the field.
   */
  lower_is_better?: boolean;
  /**
   * How the variants were compared. Absent from a server older than the
   * field: read the variants' `statistical_test_used` then
   * (`analysedAsMean`). A funnel's (beta, #2599) is `funnel`: a share of
   * users, that of its last step.
   */
  analysis?: MetricAnalysis | 'funnel';
  /**
   * A funnel's steps (beta, #2599), in order, the last one's variants the
   * metric's own; null for any other metric, absent from a server older than
   * the field.
   */
  funnel_steps?: FunnelStepResult[] | null;
  /**
   * The conversion window (beta, #1934) the numbers were counted with: only
   * events in this many hours from each user's assignment count. Null with no
   * window; absent from a server older than the field.
   */
  conversion_window_hours?: number | null;
  /**
   * How each user's total was capped when the experiment stores
   * `variance_reduction_config.method` `winsorization`. Null for a
   * conversion metric and under any other method; absent from a server older
   * than the field.
   */
  winsorization?: WinsorizationResult | null;
  variants: VariantResult[];
}

/** Why a stored winsorization capped no total (`WinsorizationResult.reason`). */
export type WinsorizationReason =
  | 'cap_below_every_positive_value'
  | 'fewer_than_2_users'
  | 'config_invalid';

/**
 * `WinsorizationResult`: each user's total above `cap` (the `percentile`-th
 * percentile of every assigned user's total, users with none counted as 0)
 * is set to it when `applied`; `reason` says why not otherwise.
 */
export interface WinsorizationResult {
  applied: boolean;
  percentile: number | null;
  cap: number | null;
  reason: WinsorizationReason | null;
  variants: Array<{
    variant_id: string;
    users_with_value: number;
    clipped_users: number;
  }>;
}

/**
 * `SRMResult`: the sample-ratio check of assignment counts against the
 * variants' traffic allocation. `warning` is the server's verdict
 * (p_value < 0.001); the dashboard never applies a threshold of its own.
 */
export interface SrmResult {
  chi2: number;
  p_value: number;
  warning: boolean;
  /** Expected assignment count per variant id. */
  expected: Record<string, number>;
  /** Observed assignment count per variant id. */
  observed: Record<string, number>;
  /**
   * Which users the check is about, for an experiment with an activation
   * event (beta, #2599): the assigned users when their own check warns, else
   * the activated ones. Null or absent without one: the assigned users.
   */
  population?: 'assigned' | 'activated' | null;
}

/** Whom the results of an experiment with an activation event count (beta, #2599). */
export interface ActivationResult {
  event_name: string;
  assigned_users: number;
  activated_users: number;
  variants: Array<{
    variant_id: string;
    variant_name: string;
    is_control: boolean;
    assigned_users: number;
    activated_users: number;
  }>;
}

/** `BayesianDecision`: the Bayesian stopping recommendation. */
export type BayesianDecision = 'CONTINUE' | 'STOP_WINNER' | 'STOP_EQUIVALENT' | 'STOP_FUTILE';

/** Why a Bayesian decision is `CONTINUE` whatever the data show (`decision_reason`). */
export type BayesianDecisionReason = 'control_mean_zero' | 'too_little_data';

/**
 * `BayesianPosteriorResult`: a variant's posterior for the primary metric: a
 * Beta over a conversion rate, or a Student-t over a mean per user (`family`
 * `student_t`, with `alpha` and `beta` null).
 */
export interface BayesianPosteriorResult {
  /** Absent from an older server's answer, which sent a Beta for every metric. */
  family?: 'beta' | 'student_t';
  alpha: number | null;
  beta: number | null;
  mean: number;
  credible_interval_lower: number;
  credible_interval_upper: number;
}

/** `BayesianVariantResult`. `variant_key` is the variant's name. */
export interface BayesianVariantResult {
  variant_key: string;
  posterior: BayesianPosteriorResult;
  probability_to_be_best: number;
  expected_loss: number;
  bayes_factor?: number | null;
}

/** `BayesianResultsResponse`. */
export interface BayesianResultsResponse {
  is_enabled: boolean;
  /** The metric the analysis read. Absent from an older server's answer. */
  metric_id?: string | null;
  /**
   * How the variants are compared: `proportion` (a conversion metric's rate)
   * or `mean` (a revenue, count, duration or custom metric's mean per assigned
   * user; the posterior mean, the interval and the expected loss are then in
   * the metric's unit). Absent from an older server's answer, which compared
   * every metric as the share of users who sent its event.
   */
  analysis?: 'proportion' | 'mean';
  /** How each user's total was capped (see `MetricResult.winsorization`). */
  winsorization?: WinsorizationResult | null;
  decision?: BayesianDecision | null;
  /**
   * Why the decision is `CONTINUE` whatever the data show:
   * `too_little_data` (a conversion metric with a variant that has fewer than
   * 10 users who converted or fewer than 10 who did not, so neither stopping
   * rule is applied) or `control_mean_zero` (the thresholds are fractions of
   * the control's mean, which is 0). Null or absent otherwise; an older
   * server never sends `too_little_data`.
   */
  decision_reason?: BayesianDecisionReason | null;
  variant_results?: BayesianVariantResult[];
  /**
   * Larger than a JavaScript number holds exactly, so it is never shown:
   * JSON.parse rounds it.
   */
  seed?: number | null;
  n_samples?: number | null;
  engine_version?: string;
}

export interface ExperimentResultsResponse {
  experiment_id: string;
  experiment_name: string;
  status: string;
  start_date: string | null;
  end_date: string | null;
  confidence_level: number;
  correction_method: CorrectionMethod;
  sample_size_adequate: boolean;
  computed_at: string;
  summary: ExperimentSummaryData;
  metrics: MetricResult[];
  sequential_testing?: SequentialTestingResponse | null;
  // Issue #28: Dimensional breakdown (null when not requested)
  breakdown?: DimensionalBreakdownResponse | null;
  /** Null when Bayesian analysis is off, or when it could not be computed. */
  bayesian_results?: BayesianResultsResponse | null;
  /**
   * Null for a bandit, fewer than two variants, no assignments yet, or a
   * check that failed on the server. Null is not a pass.
   */
  srm?: SrmResult | null;
  /** Null without an activation event; absent from an older server (beta, #2599). */
  activation?: ActivationResult | null;
}

/** The segment `GET /results/{id}/segments/{segment_id}` counted for (#1933). */
export interface ResultsSegment {
  id: string;
  name: string;
  /** Always `id_list`: a rules segment is refused. */
  kind: 'id_list' | 'rules';
  status: 'active' | 'inactive' | 'archived';
  /** Always `current`: the list when the results were computed. */
  membership: 'current';
  /** How many user ids the list held, members never assigned included. */
  member_count: number;
  /** Users assigned to the experiment, members or not. */
  experiment_users: number;
  /** The whole experiment's sample ratio warning; null when that check is undefined. */
  experiment_srm_warning: boolean | null;
}

/**
 * One experiment's results for one ID-list segment's members (#1933, beta).
 * The fields it shares with `ExperimentResultsResponse` are counted for the
 * members only; it has no sequential, Bayesian or breakdown block.
 */
export interface SegmentResultsResponse {
  experiment_id: string;
  experiment_name: string;
  status: string;
  start_date: string | null;
  end_date: string | null;
  confidence_level: number;
  correction_method: CorrectionMethod;
  sample_size_adequate: boolean;
  computed_at: string;
  summary: ExperimentSummaryData;
  metrics: MetricResult[];
  /** The members' own sample ratio check; null when it is undefined. */
  srm?: SrmResult | null;
  segment: ResultsSegment;
  is_exploratory: boolean;
}

export interface DailyDataPoint {
  date: string;
  sample_size: number;
  conversions: number | null;
  mean: number;
}

export interface VariantTimeSeries {
  variant_id: string;
  variant_name: string;
  is_control: boolean;
  values: DailyDataPoint[];
  cumulative: DailyDataPoint[];
}

export interface DailyResultsResponse {
  experiment_id: string;
  metric_id: string | null;
  /**
   * How the series' metric is read: `mean` (a revenue, count, duration or
   * custom metric, whose points are means per assigned user) or `proportion`
   * (conversion rates). A server older than the field does not send it; the
   * chart then shows rates, as before.
   */
  analysis?: MetricAnalysis;
  series: VariantTimeSeries[];
}

/** Why the planned sample size could not be computed (#666). */
export type SampleSizeUnavailableReason =
  | 'no_metric'
  | 'no_control_data'
  | 'no_control_conversions'
  | 'rate_at_boundary'
  | 'effect_out_of_range'
  | 'effect_too_small'
  | 'control_mean_zero'
  | 'control_std_dev_zero';

/** Why a fixed sample size is only a guide for this experiment. */
export type SampleSizeGuideOnlyReason =
  | 'adaptive_allocation'
  | 'unequal_allocation'
  | 'sequential_testing'
  | 'bayesian';

/**
 * GET /results/{id}/sample-size. Every key here is a property of the schema
 * in the API snapshot, and every property is a key here (pinned by
 * sample-size-types.test.ts).
 */
export interface SampleSizeResult {
  /** null when there is nothing to plan from; unavailable_reason says why. */
  required_sample_size_per_variant: number | null;
  /** The smallest variant's assignments. */
  current_sample_size_per_variant: number;
  is_adequate: boolean;
  /** At the planned MDE; null when the required size is null. */
  achieved_power: number | null;
  days_to_significance: number | null;
  projected_completion_date: string | null;
  baseline_rate: number | null;
  /** Relative: 0.05 means 12% -> 12.6%. */
  mde: number;
  /**
   * Where mde came from: sent with the request, saved with the experiment
   * (the primary metric's expected_effect), or the 0.05 default. An API older
   * than 0.34.3 does not send it; read its absence as 'default'.
   */
  mde_source?: 'request' | 'experiment' | 'default';
  confidence_level: number;
  power_target: number;
  baseline_source: 'observed' | 'request' | null;
  baseline_users: number | null;
  metric_id: string | null;
  metric_name: string | null;
  metric_type: string | null;
  /**
   * `mean` for a revenue, count, duration or custom metric: the plan is for
   * its mean per assigned user, from `baseline_mean` and `baseline_std_dev`.
   * `conversion` otherwise, and from every server older than that plan.
   */
  analysed_as: 'conversion' | 'mean';
  /** A mean's baseline per assigned user; null for a conversion plan. Absent from an older server. */
  baseline_mean?: number | null;
  /** The standard deviation per assigned user of a mean's baseline; null for a conversion plan. */
  baseline_std_dev?: number | null;
  /** How the observed baseline was capped; null for a sent baseline (see `MetricResult.winsorization`). */
  winsorization?: WinsorizationResult | null;
  /** Per comparison, after any correction. */
  alpha: number;
  comparisons: number;
  correction_method: CorrectionMethod;
  mde_absolute: number | null;
  unavailable_reason: SampleSizeUnavailableReason | null;
  guide_only_reasons: SampleSizeGuideOnlyReason[];
}

/** What the user changed on the Sample Size tab; nothing is saved. */
export interface SampleSizeOverrides {
  baseline_conversion_rate?: number;
  /** A mean's baseline: sent together with `baseline_std_dev`. */
  baseline_mean?: number;
  baseline_std_dev?: number;
  mde?: number;
  power_target?: number;
  confidence_level?: number;
  correction_method?: CorrectionMethod;
}

/** The method an experiment's `variance_reduction_config` names. */
export type VarianceReductionMethod = 'none' | 'cuped' | 'cuped_plus' | 'winsorization';

/**
 * `CupedMetricResult` (beta): one treatment against the control on one metric,
 * adjusted for each user's pre-experiment history. A comparison that could not
 * be computed has `unavailable_reason` and null numbers; it is still listed.
 * `adjusted_p_value` is the p-value before any correction (the opposite of
 * `GET /results/{id}`); the corrected one is `corrected_p_value`.
 */
export interface CupedMetricResult {
  metric_id: string;
  metric_name: string;
  /**
   * 'mean' for a revenue, count, duration or custom metric: the means are per
   * assigned user and the effect is in the metric's unit per user. 'proportion'
   * for a conversion metric. Absent from servers older than the field, which
   * compared conversion metrics only.
   */
  analysis?: MetricAnalysis;
  /** Under the method `winsorization`, how a mean metric's totals were capped; null otherwise. */
  winsorization?: WinsorizationResult | null;
  /** Null only when the experiment has no control or no treatment. */
  variant_id: string | null;
  variant_name: string | null;
  control_variant_id: string | null;
  control_sample_size: number | null;
  treatment_sample_size: number | null;
  adjusted_control_mean: number | null;
  adjusted_treatment_mean: number | null;
  adjusted_effect: number | null;
  adjusted_se: number | null;
  adjusted_p_value: number | null;
  adjusted_ci_lower: number | null;
  adjusted_ci_upper: number | null;
  unadjusted_effect: number | null;
  unadjusted_se: number | null;
  /** Null for the correction 'none'. */
  corrected_p_value: number | null;
  is_significant: boolean;
  /** Percent; can be negative. */
  variance_reduction_pct: number | null;
  theta: number | null;
  covariate_event_name: string | null;
  /** Percent, 0-100. */
  covariate_coverage_pct: number | null;
  unavailable_reason: string | null;
  method: VarianceReductionMethod;
}

/** `GET /results/{id}/cuped` (beta): `CupedResultsResponse`. */
export interface CupedResultsResponse {
  experiment_id: string;
  method: VarianceReductionMethod;
  confidence_level: number | null;
  correction_method: string | null;
  covariate_lookback_days: number | null;
  metrics: CupedMetricResult[];
  computed_at: string;
  seed?: number | null;
  n_samples?: number | null;
  engine_version?: string | null;
  analysis_status?: 'ga' | 'beta' | null;
  analysis_notice?: string | null;
}
