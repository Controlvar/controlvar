import { apiFetch } from '@/services/api';
import type { RolloutSchedule, RolloutStage } from '@/services/featureFlags';

/**
 * The rollout-schedule writes the flag page sends (#1456). The list stays
 * `FeatureFlagsService.listRolloutSchedules`.
 *
 * Every route here needs UPDATE on the schedule's flag
 * (`_require_update_on_flag`): ADMIN, DEVELOPER, a superuser, or a custom
 * role or grant of `feature_flag: update`, which is `canChangeFeatureFlags`.
 *
 * Stage dates are sent as naive UTC (`YYYY-MM-DDTHH:MM:SS`); the API takes a
 * value with no zone as UTC (`UTCDateTime`).
 */

/**
 * The triggers the dashboard offers. `metric_based` (a stage that starts or
 * completes when its schedule's guardrails show no breach at a check) is
 * offered from the second stage on, once the schedule has a guardrail.
 */
export type DashboardTrigger = 'manual' | 'time_based' | 'metric_based';

/**
 * `RolloutGuardrailSettings` (#2218, beta): one guardrail of a create or of a
 * `PUT`, every key sent. `metric_type` is `conversion`, the one type taken.
 */
export interface RolloutGuardrailSettings {
  name: string;
  event_name: string;
  metric_type: 'conversion';
  lower_is_better: boolean;
  max_harm_percent: number;
  action: 'alert' | 'roll_back';
  min_users: number;
}

/** A stage of `POST /rollout-schedules/` and `POST /{schedule_id}/stages`. */
export interface RolloutStageCreateRequest {
  name: string;
  stage_order: number;
  target_percentage: number;
  trigger_type: DashboardTrigger;
  /** Naive UTC; absent for a manual stage or a time-based one with no time. */
  start_date?: string;
}

/**
 * `POST /api/v1/rollout-schedules/`. The schedule's own dates are UTC with a
 * `Z` (`YYYY-MM-DDTHH:MM:SSZ`); each is sent only when the person filled it,
 * and `min_stage_duration` (whole hours, 0 to 8760) likewise.
 */
export interface RolloutScheduleCreateRequest {
  name: string;
  description?: string;
  feature_flag_id: string;
  start_date?: string;
  end_date?: string;
  max_percentage: number;
  min_stage_duration?: number;
  stages: RolloutStageCreateRequest[];
  /** Sent only when the form has one; with none the schedule has none. */
  guardrails?: RolloutGuardrailSettings[];
}

/**
 * `PUT /api/v1/rollout-schedules/{schedule_id}`: only the changed settings. A
 * date or the minimum is null to clear it. Never `stages` (the API refuses it)
 * and never `status`. `guardrails` is sent alone, all of them: it replaces
 * every stored guardrail with new ones, not checked yet.
 */
export interface RolloutScheduleUpdateRequest {
  start_date?: string | null;
  end_date?: string | null;
  max_percentage?: number;
  min_stage_duration?: number | null;
  guardrails?: RolloutGuardrailSettings[];
}

/** `PUT /api/v1/rollout-schedules/stages/{stage_id}`: only the changed fields. */
export interface RolloutStageUpdateRequest {
  name?: string;
  target_percentage?: number;
  trigger_type?: DashboardTrigger;
  /** Naive UTC, or null to clear it. */
  start_date?: string | null;
}

const BASE = '/api/v1/rollout-schedules';

export const RolloutSchedulesService = {
  async create(data: RolloutScheduleCreateRequest): Promise<RolloutSchedule> {
    return apiFetch<RolloutSchedule>(`${BASE}/`, { method: 'POST', json: data });
  },

  async update(scheduleId: string, data: RolloutScheduleUpdateRequest): Promise<RolloutSchedule> {
    return apiFetch<RolloutSchedule>(`${BASE}/${scheduleId}`, { method: 'PUT', json: data });
  },

  async addStage(scheduleId: string, data: RolloutStageCreateRequest): Promise<RolloutStage> {
    return apiFetch<RolloutStage>(`${BASE}/${scheduleId}/stages`, { method: 'POST', json: data });
  },

  async updateStage(stageId: string, data: RolloutStageUpdateRequest): Promise<RolloutStage> {
    return apiFetch<RolloutStage>(`${BASE}/stages/${stageId}`, { method: 'PUT', json: data });
  },

  async deleteStage(stageId: string): Promise<void> {
    await apiFetch<void>(`${BASE}/stages/${stageId}`, { method: 'DELETE' });
  },

  /** From draft, or from paused (a resume). */
  async activate(scheduleId: string): Promise<RolloutSchedule> {
    return apiFetch<RolloutSchedule>(`${BASE}/${scheduleId}/activate`, { method: 'POST' });
  },

  async pause(scheduleId: string): Promise<RolloutSchedule> {
    return apiFetch<RolloutSchedule>(`${BASE}/${scheduleId}/pause`, { method: 'POST' });
  },

  async cancel(scheduleId: string): Promise<RolloutSchedule> {
    return apiFetch<RolloutSchedule>(`${BASE}/${scheduleId}/cancel`, { method: 'POST' });
  },

  /**
   * Start a pending manual stage, or complete an in-progress one (which starts
   * the next pending stage at once, whatever its trigger).
   */
  async advance(stageId: string): Promise<RolloutStage> {
    return apiFetch<RolloutStage>(`${BASE}/stages/${stageId}/advance`, { method: 'POST' });
  },
};
