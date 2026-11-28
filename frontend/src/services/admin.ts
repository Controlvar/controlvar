import {
  AdminUser,
  AdminUserPatch,
  AdminUserUpdate,
  AdminStats,
  ApiKey,
  AuditLogListResponse,
  CreateUserRequest,
  CreatedUser,
  FlagHealth,
  FlagSafetyStatus,
  NotificationChannel,
  NotificationDeliveryLogListResponse,
  NotificationPreference,
  RollbackResponse,
  SafetySettings,
  SafetySettingsUpdate,
  SchedulerHealth,
  SchedulerRun,
  UserListResponse,
} from '@/types/admin';
import type { SafetyCheckResponse, SafetyMetricStatus } from '@/types/safety';
import { apiDownload, apiFetch, type ApiDownload } from '@/services/api';
import { type FeatureFlag, isFlagOn } from '@/services/featureFlags';

const ERROR_RATE_METRICS = ['error_rate'];
const LATENCY_METRICS = ['latency', 'avg_latency', 'p95_latency', 'max_latency'];

function findMetric(metrics: SafetyMetricStatus[], names: string[]): SafetyMetricStatus | undefined {
  for (const name of names) {
    const hit = metrics.find((m) => m.name === name && m.details?.measured !== false);
    if (hit) return hit;
  }
  return undefined;
}

/** `critical` when the backend says unhealthy, `warning` when any metric breached its warning threshold. */
export function flagHealth(check: SafetyCheckResponse): FlagHealth {
  if (!check.is_healthy) return 'critical';
  if (check.metrics.some((m) => m.details?.warning === true)) return 'warning';
  return 'healthy';
}

/**
 * Join a `GET /safety/feature-flags/{id}/check` response with the flag it
 * describes. `flag` is a `GET /feature-flags/` list item, which carries
 * `status`; a flag whose status is absent counts as on, so the card keeps
 * offering Roll back (the API answers "already off" for an inactive flag).
 */
export function toFlagSafetyStatus(
  flag: Pick<FeatureFlag, 'id' | 'name' | 'key' | 'status' | 'is_active'>,
  check: SafetyCheckResponse,
): FlagSafetyStatus {
  const errorRate = findMetric(check.metrics, ERROR_RATE_METRICS);
  const latency = findMetric(check.metrics, LATENCY_METRICS);
  return {
    flag_id: flag.id,
    flag_name: flag.name,
    flag_key: flag.key,
    health: flagHealth(check),
    is_on: flag.status === undefined && flag.is_active === undefined ? true : isFlagOn(flag),
    error_rate: errorRate ? errorRate.current_value : null,
    latency_ms: latency ? latency.current_value : null,
    last_checked: check.last_checked,
    check,
  };
}

export const AdminService = {
  // Users
  /**
   * `GET /admin/users` pages by `skip`/`limit` (an offset, not a page number)
   * and filters by `search` over username, email, first and last name.
   */
  async listUsers(params?: {
    skip?: number;
    limit?: number;
    search?: string;
  }): Promise<UserListResponse> {
    return apiFetch<UserListResponse>('/api/v1/admin/users', {
      query: {
        skip: params?.skip,
        limit: params?.limit,
        search: params?.search || undefined,
      },
    });
  },

  async getUser(id: string): Promise<AdminUser> {
    return apiFetch<AdminUser>(`/api/v1/admin/users/${id}`);
  },

  /** Superuser only. There is no `POST /admin/users`; users are created via `/users/`. */
  async createUser(data: CreateUserRequest): Promise<CreatedUser> {
    return apiFetch<CreatedUser>('/api/v1/users/', { method: 'POST', json: data });
  },

  /**
   * `PATCH /api/v1/admin/users/{id}`: change another account's role and/or
   * active status. Send only what changed.
   */
  async updateUser(id: string, data: AdminUserPatch): Promise<AdminUser> {
    return apiFetch<AdminUser>(`/api/v1/admin/users/${id}`, { method: 'PATCH', json: data });
  },

  /**
   * `PUT /api/v1/admin/users/{id}`: change another account's name, username,
   * email, superuser flag or password (#2279). The body always carries the
   * username and email; the role and active status are not sent here.
   */
  async updateUserDetails(id: string, data: AdminUserUpdate): Promise<AdminUser> {
    return apiFetch<AdminUser>(`/api/v1/admin/users/${id}`, { method: 'PUT', json: data });
  },

  async deleteUser(id: string): Promise<void> {
    await apiFetch<void>(`/api/v1/admin/users/${id}`, { method: 'DELETE' });
  },

  /**
   * `DELETE /api/v1/admin/users/{id}/2fa`: turn off another account's
   * two-step sign-in (superusers only; your own answers 400). The account then
   * signs in with its password alone; a session it holds stays valid.
   */
  async resetTwoFactor(id: string): Promise<void> {
    await apiFetch<void>(`/api/v1/admin/users/${id}/2fa`, { method: 'DELETE' });
  },

  /**
   * `GET /api/v1/api-keys?all=true`: every user's active keys, newest first
   * (#657). The route has no owner filter, so the caller keeps the rows whose
   * `user_id` is the user it asks about. Any superuser may call it, whatever
   * their role; the Edit user dialog is only reachable by one.
   */
  async listAllApiKeys(): Promise<ApiKey[]> {
    return apiFetch<ApiKey[]>('/api/v1/api-keys', { query: { all: true } });
  },

  // Stats
  async getStats(): Promise<AdminStats> {
    return apiFetch<AdminStats>('/api/v1/admin/stats');
  },

  // Audit logs
  /**
   * `from_date`/`to_date` are ISO instants (see `localDayRange` in
   * `@/utils/auditDates`, which turns the page's date pickers into them).
   */
  async listAuditLogs(params?: {
    page?: number;
    limit?: number;
    user_id?: string;
    action_type?: string;
    entity_type?: string;
    entity_id?: string;
    from_date?: string;
    to_date?: string;
  }): Promise<AuditLogListResponse> {
    return apiFetch<AuditLogListResponse>('/api/v1/audit-logs/', {
      query: {
        page: params?.page,
        limit: params?.limit,
        user_id: params?.user_id || undefined,
        action_type: params?.action_type || undefined,
        entity_type: params?.entity_type || undefined,
        entity_id: params?.entity_id || undefined,
        from_date: params?.from_date || undefined,
        to_date: params?.to_date || undefined,
      },
    });
  },

  /**
   * Download every entry the filters match as one file. `X-Total-Count` in
   * the returned headers is the number of entries the file should hold.
   */
  async exportAuditLogs(
    format: 'csv' | 'json',
    params?: {
      user_id?: string;
      action_type?: string;
      entity_type?: string;
      entity_id?: string;
      from_date?: string;
      to_date?: string;
    },
  ): Promise<ApiDownload> {
    return apiDownload('/api/v1/audit-logs/export', {
      format,
      user_id: params?.user_id || undefined,
      action_type: params?.action_type || undefined,
      entity_type: params?.entity_type || undefined,
      entity_id: params?.entity_id || undefined,
      from_date: params?.from_date || undefined,
      to_date: params?.to_date || undefined,
    });
  },

  // Roles, permission grants and effective permissions (`/api/v1/rbac/*`)
  // belong to the rbac module: see `modules/frontend/src/rbac.ts`, reached
  // through the `@modules/rbac` alias. They used to live here, which shipped
  // core builds with calls to routes their backend does not serve.

  // Safety (`backend/app/api/v1/endpoints/safety.py`)
  async getSafetySettings(): Promise<SafetySettings> {
    return apiFetch<SafetySettings>('/api/v1/safety/settings');
  },

  /** Superuser only. The backend upserts the single global settings row via POST. */
  async updateSafetySettings(data: SafetySettingsUpdate): Promise<SafetySettings> {
    return apiFetch<SafetySettings>('/api/v1/safety/settings', { method: 'POST', json: data });
  },

  // The per-flag safety check lives on `FeatureFlagsService.safetyCheck()` —
  // one implementation of `GET /safety/feature-flags/{id}/check`, used by the
  // flag detail page and this dashboard alike.

  /**
   * Superuser only. Rolls the flag's rollout down to `percentage` (default 0);
   * the backend takes both values as query parameters, not a JSON body.
   */
  async rollbackFlag(flagId: string, reason: string, percentage = 0): Promise<RollbackResponse> {
    return apiFetch<RollbackResponse>(`/api/v1/safety/feature-flags/${flagId}/rollback`, {
      method: 'POST',
      query: { percentage, reason: reason.trim() || undefined },
    });
  },

  // Scheduler
  async getSchedulerHealth(): Promise<SchedulerHealth[]> {
    return apiFetch<SchedulerHealth[]>('/api/v1/scheduler/health');
  },

  async getSchedulerHistory(name: string): Promise<SchedulerRun[]> {
    return apiFetch<SchedulerRun[]>(`/api/v1/scheduler/${name}/history`);
  },

  // Notification preferences
  async getMyNotificationPrefs(): Promise<NotificationPreference> {
    return apiFetch<NotificationPreference>('/api/v1/notifications/preferences');
  },

  async updateMyNotificationPrefs(data: Partial<NotificationPreference>): Promise<NotificationPreference> {
    return apiFetch<NotificationPreference>('/api/v1/notifications/preferences', {
      method: 'PUT',
      json: data,
    });
  },

  /** `GET /api/v1/notifications/admin/preferences`: every user's settings (role ADMIN only). */
  async getAllNotificationPrefs(): Promise<NotificationPreference[]> {
    return apiFetch<NotificationPreference[]>('/api/v1/notifications/admin/preferences');
  },

  /**
   * `POST /api/v1/scheduler/notify/test` (superusers): one test message to the
   * server's configured webhook.
   */
  async sendSchedulerTestNotification(): Promise<{ status: string; message: string; sent: boolean }> {
    return apiFetch<{ status: string; message: string; sent: boolean }>('/api/v1/scheduler/notify/test', {
      method: 'POST',
    });
  },

  async getNotificationDeliveryLog(params?: {
    page?: number;
    limit?: number;
    event_type?: string;
    status?: string;
  }): Promise<NotificationDeliveryLogListResponse> {
    return apiFetch<NotificationDeliveryLogListResponse>('/api/v1/notifications/delivery-log', {
      query: {
        page: params?.page,
        limit: params?.limit,
        event_type: params?.event_type || undefined,
        status: params?.status || undefined,
      },
    });
  },

  async sendTestNotification(channel: NotificationChannel, message: string, recipient?: string): Promise<{ success: boolean; channel: string; message: string }> {
    return apiFetch<{ success: boolean; channel: string; message: string }>('/api/v1/notifications/test', {
      method: 'POST',
      json: { channel, message, recipient },
    });
  },
};
