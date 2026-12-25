import { TargetingRules } from '@/types/targeting';
import type { FlagSafetyConfig, FlagSafetyConfigUpdate, SafetyCheckResponse } from '@/types/safety';
import type { ValueFlagType } from '@/utils/flagValues';
import type { FlagEnvironment, NonProductionEnvironment } from '@/utils/flagEnvironments';
import type { ApprovalRequest } from '@/services/approvalRequests';
import { apiFetch } from '@/services/api';

export type FeatureFlagStatus = 'active' | 'inactive' | 'archived';

/**
 * Feature flag as returned by the API.
 *
 * Two shapes exist on the backend:
 * - `GET /feature-flags/{id}`, activate/deactivate and `PUT` return the service
 *   dict: `{ status: "active"|"inactive", rules, rollout_percentage, ... }`.
 * - `GET /feature-flags/` items are validated by `FeatureFlagReadExtended`:
 *   `{ status: "active"|"inactive"|"archived", is_active, targeting_rules, ... }`
 *   where `is_active` is derived from `status` server-side.
 * Use `isFlagOn()` / `flagRules()` instead of reading either field directly.
 */
export interface FeatureFlag {
  id: string;
  name: string;
  key: string;
  description?: string | null;
  status?: FeatureFlagStatus | string;
  is_active?: boolean;
  rollout_percentage: number;
  targeting_rules?: TargetingRules | Record<string, unknown> | null;
  rules?: TargetingRules | Record<string, unknown> | null;
  tags?: string[] | null;
  /**
   * What the flag serves (#1497): `boolean`, `string`, `number` or `json`,
   * read as any string so a type a later release adds is still shown. Absent
   * from a server without values: read it with `flagValueType()`.
   */
  value_type?: string;
  /** What the users it is on for get; `true` for a boolean flag. */
  on_value?: unknown;
  /** What everyone else gets, and everyone while it is off; `false` for a boolean flag. */
  off_value?: unknown;
  /** Production's split (#2012); null when it has none, and always for a boolean flag. */
  split?: FlagSplitEntry[] | null;
  owner_id: string | null;
  created_at: string;
  updated_at: string;
}

export function isFlagOn(flag: Pick<FeatureFlag, 'status' | 'is_active'>): boolean {
  if (typeof flag.status === 'string') return flag.status.toLowerCase() === 'active';
  return flag.is_active === true;
}

export function flagRules(flag: Pick<FeatureFlag, 'targeting_rules' | 'rules'>): object | null {
  const value = flag.targeting_rules ?? flag.rules ?? null;
  return value && typeof value === 'object' ? (value as object) : null;
}

/** `FeatureFlagCreate` — `is_active` maps to `status` server-side. */
export interface CreateFeatureFlagRequest {
  name: string;
  key: string;
  description?: string;
  is_active?: boolean;
  rollout_percentage?: number;
  targeting_rules?: TargetingRules | Record<string, unknown> | null;
  tags?: string[];
  /** Left out for a boolean flag, which sends neither value. */
  value_type?: ValueFlagType;
  on_value?: unknown;
  off_value?: unknown;
}

/**
 * `FeatureFlagUpdate` — every field optional. It has no `value_type`: the
 * type is set when a flag is created and the dashboard never sends it again
 * (the API answers any other value with 422 `read_only`).
 */
export interface UpdateFeatureFlagRequest {
  name?: string;
  key?: string;
  description?: string;
  is_active?: boolean;
  rollout_percentage?: number;
  targeting_rules?: TargetingRules | Record<string, unknown> | null;
  tags?: string[];
  on_value?: unknown;
  off_value?: unknown;
  /**
   * Production's split (#2012); `null` clears it. Sent only when the page
   * changed it: an API older than the split refuses the field.
   */
  split?: FlagSplitEntry[] | null;
}

/** Why the list marks a flag stale (#1808); a reason a later release adds is read as any string. */
export type StaleReason = 'not_evaluated' | 'on_for_everyone' | 'off_for_everyone' | (string & {});

/** An item of `GET /feature-flags/`: the flag plus the stale marker (#1808). */
export interface FeatureFlagListItem extends FeatureFlag {
  stale?: boolean;
  stale_reasons?: StaleReason[];
}

export interface FeatureFlagListResponse {
  items: FeatureFlagListItem[];
  total: number;
  skip: number;
  limit: number;
  /** N: the days the stale definition uses (`STALE_FLAG_DAYS`). */
  stale_days?: number;
  /** False when the installation recorded no flag evaluation in the last `stale_days` days. */
  evaluations_seen?: boolean;
}

/** `ToggleResponse` from `POST /feature-flags/{id}/toggle|enable|disable`. */
export interface FeatureFlagToggleResponse {
  id: string;
  name: string;
  key: string;
  status: string;
  updated_at: string;
  audit_log_id: string | null;
}

/** One flag's line in a `BulkToggleResponse`. */
export interface BulkToggleResult {
  flag_id: string;
  flag_key: string;
  success: boolean;
  error?: string | null;
  old_status?: string | null;
  new_status?: string | null;
}

/**
 * `BulkToggleResponse` from `POST /feature-flags/bulk-toggle`. A caller whose
 * role may not change flags gets 403 for the whole request. For a caller it
 * admits it is partial success by design: a flag the server refused (not
 * found, say) is a result with `success: false` inside a 200.
 */
export interface BulkToggleResponse {
  total: number;
  succeeded: number;
  failed: number;
  results: BulkToggleResult[];
  audit_log_ids: string[];
}

// ---------------------------------------------------------------------------
// Rollout schedules (`/api/v1/rollout-schedules`)
// ---------------------------------------------------------------------------

export type RolloutScheduleStatus = 'draft' | 'active' | 'paused' | 'completed' | 'cancelled';
export type RolloutStageStatus = 'pending' | 'in_progress' | 'completed' | 'failed';
export type RolloutTriggerType = 'time_based' | 'metric_based' | 'manual';

export interface RolloutStage {
  id: string;
  rollout_schedule_id: string;
  name: string;
  description?: string | null;
  stage_order: number;
  target_percentage: number;
  trigger_type: RolloutTriggerType;
  trigger_configuration?: Record<string, unknown> | null;
  start_date?: string | null;
  status: RolloutStageStatus;
  completed_date?: string | null;
  /** When the stage started (UTC, no zone); null until it starts. Read-only. */
  started_at?: string | null;
  created_at: string;
  updated_at: string;
}

/**
 * `RolloutGuardrailResponse` (#2218, beta): a schedule's guardrail as set, and
 * its last check. `reading`'s control is the users the flag was off for, its
 * one treatment `on`.
 */
export interface RolloutGuardrail {
  id: string;
  name: string | null;
  event_name: string | null;
  metric_type: string | null;
  lower_is_better: boolean | null;
  max_harm_percent: number;
  action: string;
  min_users: number;
  state: string;
  reason: string | null;
  checked_at: string | null;
  measured_stage_id: string | null;
  reading: Record<string, unknown> | null;
  acted_at: string | null;
  /** `rolled_back`, `nothing_to_roll_back`, `automatic_rollbacks_off`, `failed`, or null. */
  action_result: string | null;
}

export interface RolloutSchedule {
  id: string;
  name: string;
  description?: string | null;
  feature_flag_id: string;
  owner_id?: string | null;
  status: RolloutScheduleStatus;
  start_date?: string | null;
  end_date?: string | null;
  max_percentage: number;
  min_stage_duration?: number | null;
  config_data?: Record<string, unknown> | null;
  stages: RolloutStage[];
  /** Every answer carries them, `[]` for none; absent from a server older than the feature. */
  guardrails?: RolloutGuardrail[];
  created_at: string;
  updated_at: string;
}

export interface RolloutScheduleListResponse {
  items: RolloutSchedule[];
  total: number;
  skip: number;
  limit: number;
}

// ---------------------------------------------------------------------------
// Flag environments (beta): `/api/v1/feature-flags/{id}/environments` and
// `/api/v1/environments/{environment}/feature-flag-settings`
// ---------------------------------------------------------------------------

/** One entry of a split: a value of the flag's type and its whole-number share, 0 to 100. */
export interface FlagSplitEntry {
  value: unknown;
  weight: number;
}

/**
 * A flag's settings in one environment. Production's come from the flag row
 * and are always `configured`. A flag with no setting in Staging or
 * Development is off there: `configured: false`, `is_active: false`, 0%, no
 * rules and `updated_at: null`.
 */
export interface FlagEnvironmentSettings {
  environment: FlagEnvironment | string;
  status: FeatureFlagStatus | string;
  is_active: boolean;
  rollout_percentage: number;
  targeting_rules: TargetingRules | Record<string, unknown> | null;
  /** The environment's split (#2012); null when it has none, and always for a boolean flag. */
  split?: FlagSplitEntry[] | null;
  configured: boolean;
  updated_at: string | null;
}

/** `GET /feature-flags/{id}/environments`: the flag in every environment. */
export interface FlagEnvironmentsResponse {
  flag_id: string;
  key: string;
  environments: FlagEnvironmentSettings[];
}

/** `GET /environments/{environment}/feature-flag-settings`: settings by flag id. */
export interface EnvironmentFlagSettingsResponse {
  environment: string;
  settings: Record<string, FlagEnvironmentSettings>;
}

/**
 * The body of `PUT /feature-flags/{id}/environments/{environment}`: only the
 * fields sent change; `targeting_rules: null` clears the rules, and
 * `split: null` the split (#2012), which is sent only when the page changed it.
 */
export interface UpdateFlagEnvironmentRequest {
  is_active?: boolean;
  rollout_percentage?: number;
  targeting_rules?: TargetingRules | Record<string, unknown> | null;
  split?: FlagSplitEntry[] | null;
}

/**
 * One entry of `GET /api/v1/environments` (beta): an environment and whether
 * a change to what it serves waits for an approver (#2013).
 */
export interface EnvironmentInfo {
  key: FlagEnvironment | string;
  name: string;
  default: boolean;
  requires_approval: boolean;
  /** Who approves there besides superusers: `ADMIN`, or `DEVELOPER` (developers and admins). */
  approver_role: string;
}

/**
 * A 202 from the environment's PUT or from a promotion (#2013): the
 * environment requires approval, so the change was filed as an approval
 * request and nothing was applied.
 */
export interface HeldChange {
  approval_request: ApprovalRequest;
}

/** What a change sent to an environment's route did: applied (its settings), or held for approval. */
export type EnvironmentChange =
  | { held: false; settings: FlagEnvironmentSettings }
  | { held: true; request: ApprovalRequest };

/**
 * Tell a held change from an applied one by the answer's body: `apiFetch`
 * answers the body of any 2xx and never its status, and only a held change
 * has `approval_request`.
 */
export function environmentChange(body: FlagEnvironmentSettings | HeldChange): EnvironmentChange {
  if (body && typeof body === 'object' && 'approval_request' in body && body.approval_request) {
    return { held: true, request: body.approval_request };
  }
  return { held: false, settings: body as FlagEnvironmentSettings };
}

/**
 * Thrown by `updateInEnvironment` for a held answer, so a caller that expects
 * settings never reads a waiting change as applied.
 */
export class HeldForApprovalError extends Error {
  readonly request: ApprovalRequest;

  constructor(request: ApprovalRequest) {
    super('The change was sent for approval; nothing was applied.');
    this.name = 'HeldForApprovalError';
    this.request = request;
    // As ApiError does: a transpiled subclass of Error otherwise fails `instanceof`.
    Object.setPrototypeOf(this, HeldForApprovalError.prototype);
  }
}

/** The batch route takes 1 to 100 `flag_id` parameters per request. */
export const ENVIRONMENT_SETTINGS_BATCH = 100;

// ---------------------------------------------------------------------------
// Flag prerequisites (beta, #2014): `/api/v1/feature-flags/{id}/prerequisites`
// ---------------------------------------------------------------------------

/**
 * One flag a flag requires, by key: on (`is: "on"`), or on and serving
 * `value`. Exactly one of the two; a boolean flag can only be required on.
 */
export type FlagPrerequisite = { key: string; is: 'on' } | { key: string; value: unknown };

/**
 * `GET`/`PUT /feature-flags/{id}/prerequisites` (beta): the flags this flag
 * requires, and the keys of the flags that require it, each sorted by key.
 */
export interface FlagPrerequisites {
  prerequisites: FlagPrerequisite[];
  required_by: string[];
}

/** The page size `listAllPages` (and so `listAll`) reads the flag list in. */
export const FLAG_LIST_PAGE = 100;

/** The most pages `listAllPages` reads, so a server that never answers a short page still ends the read. */
const FLAG_LIST_MAX_PAGES = 10000;

/** What the flag list is narrowed to: Production's status, and stale or not (#1808). */
export interface FlagListFilter {
  status?: FeatureFlagStatus;
  stale?: boolean;
}

const BASE = '/api/v1/feature-flags';
const ENVIRONMENTS_BASE = '/api/v1/environments';

export const FeatureFlagsService = {
  /** `status` is matched against the DB enum (`ACTIVE`/`INACTIVE`/`ARCHIVED`). */
  async list(params?: {
    status?: FeatureFlagStatus;
    skip?: number;
    limit?: number;
    search?: string;
    /** `true` lists only stale flags, `false` the rest; leave it out for all (#1808). */
    stale?: boolean;
  }): Promise<FeatureFlagListResponse> {
    return apiFetch<FeatureFlagListResponse>(BASE, {
      query: {
        status: params?.status ? params.status.toUpperCase() : undefined,
        skip: params?.skip,
        limit: params?.limit,
        search: params?.search,
        stale: params?.stale,
      },
    });
  },

  /**
   * Every flag that matches `filter`, as one list response; with no filter,
   * every flag, archived ones included. The list is read in pages of
   * {@link FLAG_LIST_PAGE}, one after another, stopping at the first page
   * shorter than that. `total`, `stale_days` and `evaluations_seen` are the
   * last page's.
   *
   * A page that fails fails the read: the promise rejects with that page's
   * error, and the flags of the pages before it are dropped, never returned
   * as if they were the whole list.
   */
  async listAllPages(filter: FlagListFilter = {}): Promise<FeatureFlagListResponse> {
    const items: FeatureFlagListItem[] = [];
    for (let page = 0; ; page += 1) {
      const res = await FeatureFlagsService.list({ ...filter, skip: page * FLAG_LIST_PAGE, limit: FLAG_LIST_PAGE });
      const got = res.items ?? [];
      items.push(...got);
      if (got.length < FLAG_LIST_PAGE || page + 1 >= FLAG_LIST_MAX_PAGES) {
        return { ...res, items, skip: 0, limit: items.length };
      }
    }
  },

  /** Every flag, archived ones included: {@link listAllPages} with no filter. */
  async listAll(): Promise<FeatureFlagListItem[]> {
    return (await FeatureFlagsService.listAllPages()).items;
  },

  async get(id: string): Promise<FeatureFlag> {
    return apiFetch<FeatureFlag>(`${BASE}/${id}`);
  },

  /** `GET /feature-flags/{id}/prerequisites` (beta). */
  async getPrerequisites(id: string): Promise<FlagPrerequisites> {
    return apiFetch<FlagPrerequisites>(`${BASE}/${id}/prerequisites`);
  },

  /**
   * `PUT /feature-flags/{id}/prerequisites` (beta): the whole list, which
   * replaces the stored one (`[]` clears it); answers the list as stored.
   */
  async setPrerequisites(id: string, prerequisites: FlagPrerequisite[]): Promise<FlagPrerequisites> {
    return apiFetch<FlagPrerequisites>(`${BASE}/${id}/prerequisites`, {
      method: 'PUT',
      json: { prerequisites },
    });
  },

  async create(data: CreateFeatureFlagRequest): Promise<FeatureFlag> {
    return apiFetch<FeatureFlag>(BASE, { method: 'POST', json: data });
  },

  async update(id: string, data: UpdateFeatureFlagRequest): Promise<FeatureFlag> {
    return apiFetch<FeatureFlag>(`${BASE}/${id}`, { method: 'PUT', json: data });
  },

  async delete(id: string): Promise<void> {
    await apiFetch<void>(`${BASE}/${id}`, { method: 'DELETE' });
  },

  /**
   * Explicit on/off. `enable`/`disable` are idempotent and audit-logged
   * (`ToggleRequest { reason? }`), unlike `/toggle` which flips whatever the
   * server currently holds and can race a stale UI.
   */
  async setEnabled(id: string, enabled: boolean, reason?: string): Promise<FeatureFlagToggleResponse> {
    return apiFetch<FeatureFlagToggleResponse>(`${BASE}/${id}/${enabled ? 'enable' : 'disable'}`, {
      method: 'POST',
      json: { reason: reason ?? null },
    });
  },

  /**
   * Archive one flag: the bulk toggle with `action: "archive"`, the only
   * route that archives. It answers 200 even when it refused the flag, so the
   * caller reads `results[0].success`, never the status alone.
   */
  async archive(id: string): Promise<BulkToggleResponse> {
    return apiFetch<BulkToggleResponse>(`${BASE}/bulk-toggle`, {
      method: 'POST',
      json: { flag_ids: [id], action: 'archive' },
    });
  },

  /**
   * `POST /feature-flags/{id}/unarchive` (beta): an archived flag comes back
   * INACTIVE, never ACTIVE; any other flag is returned unchanged.
   */
  async unarchive(id: string): Promise<FeatureFlag> {
    return apiFetch<FeatureFlag>(`${BASE}/${id}/unarchive`, { method: 'POST' });
  },

  async listRolloutSchedules(flagId: string): Promise<RolloutScheduleListResponse> {
    return apiFetch<RolloutScheduleListResponse>('/api/v1/rollout-schedules', {
      query: { feature_flag_id: flagId, limit: 50 },
    });
  },

  /**
   * `GET /api/v1/safety/feature-flags/{id}/check` — the only client for this
   * route (the admin safety dashboard uses it too).
   */
  async safetyCheck(flagId: string): Promise<SafetyCheckResponse> {
    return apiFetch<SafetyCheckResponse>(`/api/v1/safety/feature-flags/${flagId}/check`);
  },

  /** `GET /api/v1/safety/feature-flags/{id}/config`: the flag's own configuration, or the global defaults (nil UUID `id`). */
  async getSafetyConfig(flagId: string): Promise<FlagSafetyConfig> {
    return apiFetch<FlagSafetyConfig>(`/api/v1/safety/feature-flags/${flagId}/config`);
  },

  /**
   * `POST /api/v1/safety/feature-flags/{id}/config` (superuser): creates the
   * configuration or changes the fields sent. `metrics` replaces the stored map.
   */
  async saveSafetyConfig(flagId: string, update: FlagSafetyConfigUpdate): Promise<FlagSafetyConfig> {
    return apiFetch<FlagSafetyConfig>(`/api/v1/safety/feature-flags/${flagId}/config`, {
      method: 'POST',
      json: update,
    });
  },

  /** `GET /feature-flags/{id}/environments` (beta): the flag in all three environments. */
  async getEnvironments(id: string): Promise<FlagEnvironmentsResponse> {
    return apiFetch<FlagEnvironmentsResponse>(`${BASE}/${id}/environments`);
  },

  /**
   * `GET /feature-flags/{id}/environments/{environment}` (beta), for Staging
   * or Development. Production is read from the flag itself (`get`).
   */
  async getInEnvironment(id: string, environment: NonProductionEnvironment): Promise<FlagEnvironmentSettings> {
    return apiFetch<FlagEnvironmentSettings>(`${BASE}/${id}/environments/${environment}`);
  },

  /**
   * `PUT /feature-flags/{id}/environments/{environment}` (beta): change a
   * flag in Staging or Development, and answer its settings there as changed.
   * Production is never changed here: a Production change uses `update` and
   * `setEnabled`, the stable routes, unless Production requires approval
   * (`changeInEnvironment`). A held answer throws {@link HeldForApprovalError}.
   */
  async updateInEnvironment(
    id: string,
    environment: NonProductionEnvironment,
    data: UpdateFlagEnvironmentRequest,
  ): Promise<FlagEnvironmentSettings> {
    const change = await FeatureFlagsService.changeInEnvironment(id, environment, data);
    if (change.held) throw new HeldForApprovalError(change.request);
    return change.settings;
  },

  /**
   * The same route for any environment, answered as applied or held. The
   * flag's page sends a change here when the environment on screen is Staging
   * or Development, or is Production and requires approval (#2013).
   */
  async changeInEnvironment(
    id: string,
    environment: FlagEnvironment,
    data: UpdateFlagEnvironmentRequest,
  ): Promise<EnvironmentChange> {
    const body = await apiFetch<FlagEnvironmentSettings | HeldChange>(`${BASE}/${id}/environments/${environment}`, {
      method: 'PUT',
      json: data,
    });
    return environmentChange(body);
  },

  /**
   * `POST /feature-flags/{id}/environments/{target}/promote` (beta): copy the
   * status, rollout percentage and targeting rules of the flag in `from`
   * into `target`, and answer the flag's settings in `target` as copied, or,
   * when `target` requires approval, the request it filed (nothing copied).
   * Nothing else is copied. Promotion into Production is this route too: the
   * API writes it through the same code as `PUT /feature-flags/{id}`.
   */
  async promote(id: string, target: FlagEnvironment, from: FlagEnvironment): Promise<EnvironmentChange> {
    const body = await apiFetch<FlagEnvironmentSettings | HeldChange>(`${BASE}/${id}/environments/${target}/promote`, {
      method: 'POST',
      json: { from },
    });
    return environmentChange(body);
  },

  /**
   * `GET /api/v1/environments` (beta): every environment, production first,
   * with its approval setting. Read again each time it is asked for, never
   * kept: the policy can change while a page is open.
   */
  async listEnvironments(): Promise<EnvironmentInfo[]> {
    return apiFetch<EnvironmentInfo[]>(ENVIRONMENTS_BASE);
  },

  /**
   * `GET /environments/{environment}/feature-flag-settings` (beta): the
   * settings of the given flags in Staging or Development, as one map. The
   * route takes at most {@link ENVIRONMENT_SETTINGS_BATCH} ids, so a longer
   * list is asked for in parts; no ids asks for nothing.
   */
  async listEnvironmentSettings(
    environment: NonProductionEnvironment,
    flagIds: readonly string[],
  ): Promise<Record<string, FlagEnvironmentSettings>> {
    const settings: Record<string, FlagEnvironmentSettings> = {};
    for (let start = 0; start < flagIds.length; start += ENVIRONMENT_SETTINGS_BATCH) {
      const part = flagIds.slice(start, start + ENVIRONMENT_SETTINGS_BATCH);
      const res = await apiFetch<EnvironmentFlagSettingsResponse>(
        `${ENVIRONMENTS_BASE}/${environment}/feature-flag-settings`,
        { query: { flag_id: part } },
      );
      Object.assign(settings, res.settings ?? {});
    }
    return settings;
  },
};
