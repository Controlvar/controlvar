import { apiFetch } from '@/services/api';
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

/** The four settings a request changes, or the environment's settings it was made against. */
export interface ApprovalSettings {
  is_active?: boolean;
  rollout_percentage?: number;
  targeting_rules?: unknown;
  split?: unknown;
}

/** `FlagApprovalRequestRead`: one request, as the caller may see it. */
export interface ApprovalRequest {
  id: string;
  feature_flag_id: string;
  flag_key: string;
  environment: FlagEnvironment | string;
  /** The environment a promotion copies from; null otherwise. */
  source_environment: FlagEnvironment | string | null;
  /** The settings the change sets: those sent (all four for a promotion). */
  changes: ApprovalSettings;
  /** The environment's settings when the change was requested. */
  base: ApprovalSettings;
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
};
