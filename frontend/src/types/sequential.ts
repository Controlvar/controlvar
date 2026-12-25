/**
 * TypeScript types for Sequential Testing & Early Stopping (EP-021).
 * Matches backend schemas in backend/app/schemas/sequential.py
 */

import { AnalysisStatusFields } from './analysis';

export type SequentialTestingMethod = 'msprt' | 'always_valid';

export type SpendingFunction = 'obrien_fleming' | 'pocock';

export type EvidenceStrength =
  | 'strong_for_effect'
  | 'moderate_for_effect'
  | 'inconclusive'
  | 'moderate_for_null'
  | 'strong_for_null';

export type RecommendedAction = 'stop_for_effect' | 'stop_for_futility' | 'continue';

export interface MSPRTResult {
  lambda_ratio: number;
  always_valid_p_value: number;
  can_stop: boolean;
  evidence_strength: EvidenceStrength;
  boundary: number;
}

export interface ConfidenceSequence {
  lower: number;
  upper: number;
  width: number;
  sample_size: number;
}

export interface AlphaSpendingBoundary {
  look_number: number;
  cumulative_alpha: number;
  boundary_z: number;
  boundary_p: number;
}

export interface EvidencePoint {
  sample_size: number;
  lambda_ratio: number;
  always_valid_p_value: number;
  can_stop: boolean;
}

export interface LongRunningRisk {
  is_at_risk: boolean;
  expected_duration_days: number;
  actual_duration_days: number;
  risk_ratio: number;
  recommendation: string;
}

export interface SequentialTestingResponse extends AnalysisStatusFields {
  method: SequentialTestingMethod;
  /** The metric the analysis read. Absent from an older server's answer. */
  metric_id?: string | null;
  /**
   * The control and the treatment the analysis compared, by id and name: the
   * first control, and the variant other than the control created first (an
   * experiment with three or more variants is compared on that one only).
   * Null when the experiment has no such variant. Absent from an older
   * server's answer, and null in a results answer cached before the server
   * named them.
   */
  control_variant_id?: string | null;
  control_variant_name?: string | null;
  treatment_variant_id?: string | null;
  treatment_variant_name?: string | null;
  /**
   * How the arms are compared: `proportion` (a conversion metric's share of
   * users) or `mean` (a revenue, count, duration or custom metric's mean per
   * assigned user; the confidence sequence is then in the metric's unit).
   * Absent from an older server's answer, which compared every metric as the
   * share of users who sent its event.
   */
  analysis?: 'proportion' | 'mean';
  msprt_result: MSPRTResult | null;
  confidence_sequence: ConfidenceSequence | null;
  evidence_trajectory: EvidencePoint[];
  alpha_spending: AlphaSpendingBoundary[];
  long_running_risk: LongRunningRisk | null;
  recommended_action: RecommendedAction;
  /**
   * Advisory: running well past the expected duration or collecting samples
   * slowly. Not a stopping rule and not evidence of no effect.
   */
  at_risk?: boolean | null;
}
