/**
 * Safety-monitoring types — mirrors `backend/app/schemas/safety.py`.
 *
 * These live in the types layer (not in a service) so both `@/services/admin`
 * and `@/services/featureFlags` can depend on them without a service importing
 * another service's types. `GET /api/v1/safety/feature-flags/{id}/check` has a
 * single client: `FeatureFlagsService.safetyCheck()`.
 */

/** `MetricStatus` — one metric of a safety check. */
export interface SafetyMetricStatus {
  name: string;
  description?: string | null;
  current_value: number;
  threshold: number;
  unit?: string | null;
  is_healthy: boolean;
  details?: Record<string, unknown> | null;
}

/** `SafetyCheckResponse` — `GET /api/v1/safety/feature-flags/{id}/check`. */
export interface SafetyCheckResponse {
  feature_flag_id: string;
  is_healthy: boolean;
  metrics: SafetyMetricStatus[];
  last_checked: string;
  details?: Record<string, unknown> | null;
}

/** `MetricThreshold` — one metric of a flag's safety configuration. */
export interface SafetyMetricThreshold {
  warning_threshold: number | null;
  critical_threshold: number | null;
  /** `greater_than`, `less_than` or `equal_to`; the schema takes any string. */
  comparison_type: string;
}

/**
 * `FeatureFlagSafetyConfigResponse` — `GET` and `POST
 * /api/v1/safety/feature-flags/{id}/config`. A flag without a configuration of
 * its own gets a default built from the global settings, with the nil UUID as `id`.
 */
export interface FlagSafetyConfig {
  id: string;
  feature_flag_id: string;
  enabled: boolean;
  metrics: Record<string, SafetyMetricThreshold>;
  rollback_percentage: number;
  created_at: string;
  updated_at: string;
}

/** `FeatureFlagSafetyConfigUpdate` — every field optional, none may be null. `metrics` replaces the stored map. */
export interface FlagSafetyConfigUpdate {
  enabled?: boolean;
  metrics?: Record<string, SafetyMetricThreshold>;
  rollback_percentage?: number;
}
