/**
 * Recording a decision on an experiment (#2598, beta):
 * `POST /api/v1/experiments/{experiment_id}/decision`.
 *
 * The request ships one treatment or keeps the control, with an optional note.
 * The answer is the record the API stored: the decision as sent, with the
 * verdict the results answered at that moment. Recording changes nobody's
 * traffic and not the experiment's status.
 *
 * No experiment answer carries the latest record, so the dashboard has it
 * only from this answer, right after it is recorded.
 */
import { apiFetch } from '@/services/api';
import { DecisionCriteriaRead, DecisionReason, RecommendationAction } from '@/types/results';

const BASE = '/api/v1/experiments';

/**
 * The longest note, in characters as the API counts them: Unicode code points
 * (Python's `len`), so an emoji is one character, not the two UTF-16 units of
 * a JavaScript string's `length`.
 */
export const DECISION_NOTE_MAX = 1000;

/** `ship` the treatment named by `variant_id`, or `keep_control`. */
export type DecisionChoice = 'ship' | 'keep_control';

/** `DecisionRecordRequest`: `variant_id` is required for `ship` and null for `keep_control`. */
export interface DecisionRecordRequest {
  choice: DecisionChoice;
  variant_id: string | null;
  note: string | null;
}

/** `DecisionRecord`: the decision as recorded, with the verdict at that moment. */
export interface DecisionRecord {
  choice: DecisionChoice;
  variant_id: string | null;
  note: string | null;
  /** The results' `summary.recommendation` when the decision was recorded. */
  verdict: RecommendationAction;
  /** For a SHIP_VARIANT verdict, the variant it ships; else null. */
  verdict_variant_id: string | null;
  /** The criteria the verdict was decided against; null without criteria. */
  criteria: DecisionCriteriaRead | null;
  /** Every check behind the verdict; empty without criteria. */
  reasons: DecisionReason[];
  engine_version: string;
  /** When those results were computed (UTC). */
  computed_at: string;
  /** When the decision was recorded (UTC). */
  recorded_at: string;
  /** The id of the user who recorded it. */
  recorded_by: string;
}

/** A note's length as the API counts it: code points, not UTF-16 units. */
export function noteLength(note: string): number {
  return Array.from(note).length;
}

/** Records a decision; the answer is the record as stored. */
export function recordDecision(experimentId: string, body: DecisionRecordRequest): Promise<DecisionRecord> {
  return apiFetch<DecisionRecord>(`${BASE}/${experimentId}/decision`, { method: 'POST', json: body });
}
