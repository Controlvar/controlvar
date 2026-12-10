import { apiFetch } from '@/services/api';
import type { EnvironmentInfo } from '@/services/featureFlags';
import type { FlagEnvironment } from '@/utils/flagEnvironments';

/**
 * Approval requests (beta, #2013): `/api/v1/approval-requests`.
 *
 * In an environment that requires approval, a change to what it serves (on or
 * off, rollout percentage, targeting rules, split) is not applied: the
 * environment's PUT, or a promotion into it, answers 202 with the request it
 * filed, and the change waits here until another user who may approve there
 * approves it. Who may decide comes only from the answer's `can_approve` and
 * `can_cancel`; the dashboard never works it out itself.
 */

export type ApprovalStatus = 'pending' | 'applied' | 'failed' | 'rejected' | 'cancelled';

/** Targeting rules or a split, as a summary names them: never their content. */
export type ApprovalPresence = 'none' | 'set';

/**
 * `FlagApprovalChangeSummary`: what a request changes, per setting. A setting
 * is null unless the request sends it with a value other than the
 * environment's when it was requested.
 */
export interface ApprovalChangeSummary {
  /** Null on a side when the stored value is not true or false. */
  is_active: { before: boolean | null; after: boolean | null } | null;
  /** Null on a side when the stored value is not a whole number from 0 to 100. */
  rollout_percentage: { before: number | null; after: number | null } | null;
  targeting_rules: { before: ApprovalPresence; after: ApprovalPresence } | null;
  split: { before: ApprovalPresence; after: ApprovalPresence } | null;
}

/**
 * `FlagApprovalRequestItem`: one request, as the caller may see it, with a
 * summary of its change. An answer about one request also carries the
 * settings themselves (`changes`, `base`); the dashboard reads the summary only.
 */
export interface ApprovalRequest {
  id: string;
  feature_flag_id: string;
  flag_key: string;
  environment: FlagEnvironment | string;
  /** The environment a promotion copies from; null otherwise. */
  source_environment: FlagEnvironment | string | null;
  summary: ApprovalChangeSummary;
  status: ApprovalStatus | string;
  /** Null when the caller may not see who asked: the dashboard says "Another user". */
  requested_by: string | null;
  requested_by_email: string | null;
  requested_at: string;
  decided_by: string | null;
  decided_by_email: string | null;
  decided_at: string | null;
  /** The approver's comment, the reason for a rejection, or the server's fixed sentence for a failure. */
  decision_comment: string | null;
  /** Whether the caller may approve or reject it now. */
  can_approve: boolean;
  /** Whether the caller may cancel it now. */
  can_cancel: boolean;
}

/** `FlagApprovalRequestList`: the newest `limit` requests, and how many match. */
export interface ApprovalRequestList {
  items: ApprovalRequest[];
  total: number;
  limit: number;
}

export interface ApprovalRequestQuery {
  /** The API's default is `pending`. */
  status?: ApprovalStatus;
  environment?: FlagEnvironment;
  feature_flag_id?: string;
  /** 1 to 100; the API's default is 50. */
  limit?: number;
}

/**
 * The body of `PUT /api/v1/environments/{environment}`: only the fields sent
 * change; neither may be null.
 */
export interface EnvironmentPolicyChange {
  requires_approval?: boolean;
  /** `ADMIN`, or `DEVELOPER` (developers and admins); superusers always approve. */
  approver_role?: 'ADMIN' | 'DEVELOPER';
}

const BASE = '/api/v1/approval-requests';

export const ApprovalRequestsService = {
  /** Newest first. The list has no paging: it is the newest `limit`, with the matching `total`. */
  async list(query: ApprovalRequestQuery = {}): Promise<ApprovalRequestList> {
    return apiFetch<ApprovalRequestList>(BASE, {
      query: {
        status: query.status,
        environment: query.environment,
        feature_flag_id: query.feature_flag_id,
        limit: query.limit,
      },
    });
  },

  async get(id: string): Promise<ApprovalRequest> {
    return apiFetch<ApprovalRequest>(`${BASE}/${id}`);
  },

  /** Applies the change now; an optional comment is kept with the decision. */
  async approve(id: string, comment?: string): Promise<ApprovalRequest> {
    return apiFetch<ApprovalRequest>(`${BASE}/${id}/approve`, {
      method: 'POST',
      json: comment ? { comment } : {},
    });
  },

  /** A reason of 1 to 2000 characters is required, and shown with the request. */
  async reject(id: string, comment: string): Promise<ApprovalRequest> {
    return apiFetch<ApprovalRequest>(`${BASE}/${id}/reject`, { method: 'POST', json: { comment } });
  },

  /** The requester or a superuser; nothing is applied. */
  async cancel(id: string): Promise<ApprovalRequest> {
    return apiFetch<ApprovalRequest>(`${BASE}/${id}/cancel`, { method: 'POST' });
  },

  /**
   * `PUT /api/v1/environments/{environment}` (beta, superusers only): whether
   * a change to what the environment serves waits for an approver, and who
   * approves there. Only the fields sent change; the answer is the
   * environment as stored. It changes no flag and no request.
   */
  async setEnvironmentPolicy(environment: FlagEnvironment, change: EnvironmentPolicyChange): Promise<EnvironmentInfo> {
    return apiFetch<EnvironmentInfo>(`/api/v1/environments/${environment}`, { method: 'PUT', json: change });
  },
};
