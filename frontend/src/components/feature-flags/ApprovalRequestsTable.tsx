import React, { useEffect, useId, useState } from 'react';
import Link from 'next/link';
import { InlineConfirm } from '@/components/ui/InlineConfirm';
import { ChangeSummary, requesterText } from '@/components/feature-flags/PendingApprovalBanner';
import type { ApprovalRequest } from '@/services/approvalRequests';
import { FLAG_ENVIRONMENT_LABELS, inEnvironmentUrl } from '@/utils/flagEnvironments';
import {
  EnvironmentPolicies,
  OWN_REQUEST_REFUSED,
  REJECT_REASON_HINT,
  REJECT_REASON_LABEL,
  REJECT_REASON_MAX,
  REJECT_REASON_REQUIRED,
  approveActionLabel,
  approveConfirmText,
  approvalStatusLabel,
  approverRefusalText,
  cancelActionLabel,
  formatUtc,
  rejectActionLabel,
  requestEnvironment,
} from '@/utils/flagApprovals';

const BUTTON =
  'px-3 py-1.5 rounded-md text-sm font-medium border transition-colors aria-disabled:opacity-50 aria-disabled:cursor-not-allowed focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600';
const PRIMARY = `${BUTTON} bg-blue-700 text-white border-blue-700 hover:bg-blue-800`;
const SECONDARY = `${BUTTON} bg-white text-slate-800 border-slate-400 hover:bg-slate-50`;
const DANGER = `${BUTTON} bg-white text-red-700 border-red-300 hover:bg-red-50`;

/**
 * How a cell's text wraps (#2695): at spaces, and inside a word only when the
 * word cannot fit at all. `[overflow-wrap:anywhere]` let the table's layout
 * count every letter as a place to break, so opening Approve's question in the
 * Actions column squeezed the flag key and the requester until they broke
 * mid-word ("beta_feature" / "s"). `break-words` keeps each word's width as the
 * column's minimum; a table wider than the page scrolls inside its own box.
 */
export const CELL_TEXT = 'break-words';

/**
 * Why the caller has no Approve: they asked for it, or they are not an
 * approver there. The API's own sentence for each case, word for word, chosen
 * from what the API answered (`requested_by`) and the environment's stored
 * approver role; `can_approve` alone decides whether the button is shown.
 */
export function noDecisionReason(
  request: Pick<ApprovalRequest, 'requested_by' | 'environment'>,
  currentUserId: string | null,
  policies: EnvironmentPolicies,
): string {
  if (request.requested_by !== null && currentUserId !== null && request.requested_by === currentUserId) {
    return OWN_REQUEST_REFUSED;
  }
  const environment = requestEnvironment(request);
  const role = (environment && policies[environment]?.approverRole) || 'ADMIN';
  return approverRefusalText(String(request.environment), role);
}

interface ApprovalRequestsTableProps {
  requests: ApprovalRequest[];
  policies: EnvironmentPolicies;
  currentUserId: string | null;
  /** The request whose decision is being sent, if any: its controls do nothing until it lands. */
  busyId: string | null;
  onApprove: (request: ApprovalRequest) => void;
  onReject: (request: ApprovalRequest, reason: string) => void;
  onCancel: (request: ApprovalRequest) => void;
}

/**
 * The approval requests, one row each: the flag, the environment, what
 * changes, who asked and when (UTC), the status, and what the caller may do.
 * Approve asks first; Reject needs a reason. Everything a request carries is
 * shown as text.
 */
export function ApprovalRequestsTable({
  requests,
  policies,
  currentUserId,
  busyId,
  onApprove,
  onReject,
  onCancel,
}: ApprovalRequestsTableProps) {
  const uid = useId().replace(/[^A-Za-z0-9_-]/g, '');
  const [confirming, setConfirming] = useState<string | null>(null);
  const [rejecting, setRejecting] = useState<string | null>(null);
  const [reason, setReason] = useState('');
  const [reasonError, setReasonError] = useState<string | null>(null);

  // Reject opens its form below the row's buttons: focus goes to the reason,
  // as Approve's question takes it, not on to the next button.
  useEffect(() => {
    if (rejecting) document.getElementById(`${uid}-reason-${rejecting}`)?.focus();
  }, [rejecting, uid]);

  const openReject = (id: string) => {
    setConfirming(null);
    setReason('');
    setReasonError(null);
    setRejecting(id);
  };

  const closeReject = (id: string) => {
    setRejecting(null);
    setReasonError(null);
    document.getElementById(`${uid}-reject-${id}`)?.focus();
  };

  return (
    <div className="overflow-x-auto bg-white rounded-lg border border-slate-200" data-testid="approval-requests-table">
      <table className="w-full text-sm">
        <caption className="sr-only">Approval requests</caption>
        <thead className="bg-slate-50 border-b border-slate-200">
          <tr>
            <th scope="col" className="text-left px-4 py-3 text-slate-700 font-medium">Flag</th>
            <th scope="col" className="text-left px-4 py-3 text-slate-700 font-medium">Environment</th>
            <th scope="col" className="text-left px-4 py-3 text-slate-700 font-medium">Change</th>
            <th scope="col" className="text-left px-4 py-3 text-slate-700 font-medium">Requested by</th>
            <th scope="col" className="text-left px-4 py-3 text-slate-700 font-medium">Requested (UTC)</th>
            <th scope="col" className="text-left px-4 py-3 text-slate-700 font-medium">Status</th>
            <th scope="col" className="text-left px-4 py-3 text-slate-700 font-medium">Actions</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-slate-100">
          {requests.map((request) => {
            const environment = requestEnvironment(request);
            const environmentLabel = environment ? FLAG_ENVIRONMENT_LABELS[environment] : String(request.environment);
            const pending = request.status === 'pending';
            const busy = busyId === request.id;
            const confirmTextId = `${uid}-confirm-${request.id}`;
            const reasonId = `${uid}-reason-${request.id}`;
            const reasonHintId = `${reasonId}-hint`;
            const reasonErrorId = `${reasonId}-error`;
            const flagUrl = inEnvironmentUrl(`/feature-flags/${encodeURIComponent(request.feature_flag_id)}`, environment);
            return (
              <tr key={request.id} data-testid="approval-request-row" data-request-id={request.id}>
                <td className="px-4 py-3 align-top">
                  <Link href={flagUrl} className={`font-mono text-xs text-blue-700 underline ${CELL_TEXT}`} data-testid="approval-request-flag">
                    {request.flag_key}
                  </Link>
                </td>
                <td className="px-4 py-3 align-top text-slate-800">{environmentLabel}</td>
                <td className="px-4 py-3 align-top text-slate-800">
                  <ChangeSummary request={request} />
                </td>
                <td className={`px-4 py-3 align-top text-slate-800 ${CELL_TEXT}`} data-testid="approval-request-requester">
                  {requesterText(request)}
                </td>
                <td className="px-4 py-3 align-top text-slate-800 whitespace-nowrap">{formatUtc(request.requested_at)}</td>
                <td className="px-4 py-3 align-top text-slate-800" data-testid="approval-request-status">
                  {approvalStatusLabel(request.status)}
                  {(request.status === 'failed' || request.status === 'rejected') && request.decision_comment && (
                    <p className={`mt-1 text-xs text-slate-700 ${CELL_TEXT}`} data-testid="approval-request-comment">
                      {request.decision_comment}
                    </p>
                  )}
                </td>
                <td className="px-4 py-3 align-top">
                  {!pending ? (
                    <span className="text-slate-600">—</span>
                  ) : (
                    <div className="space-y-2">
                      {request.can_approve ? (
                        <div className="flex flex-wrap gap-2">
                          <button
                            id={`${uid}-approve-${request.id}`}
                            type="button"
                            onClick={() => {
                              if (busy) return;
                              setRejecting(null);
                              setConfirming(request.id);
                            }}
                            aria-label={approveActionLabel(request.flag_key, environment ?? 'production')}
                            aria-disabled={busy ? true : undefined}
                            className={PRIMARY}
                            data-testid="approval-approve"
                          >
                            Approve
                          </button>
                          <button
                            id={`${uid}-reject-${request.id}`}
                            type="button"
                            onClick={() => {
                              if (!busy) openReject(request.id);
                            }}
                            aria-label={rejectActionLabel(request.flag_key, environment ?? 'production')}
                            aria-disabled={busy ? true : undefined}
                            className={DANGER}
                            data-testid="approval-reject"
                          >
                            Reject
                          </button>
                        </div>
                      ) : (
                        <p className="text-slate-700" data-testid="approval-no-decision">
                          {noDecisionReason(request, currentUserId, policies)}
                        </p>
                      )}
                      {request.can_cancel && (
                        <button
                          type="button"
                          onClick={() => {
                            if (!busy) onCancel(request);
                          }}
                          aria-label={cancelActionLabel(request.flag_key, environment ?? 'production')}
                          aria-disabled={busy ? true : undefined}
                          className={SECONDARY}
                          data-testid="approval-request-cancel"
                        >
                          Cancel request
                        </button>
                      )}
                      {confirming === request.id && request.can_approve && (
                        <InlineConfirm
                          label={approveActionLabel(request.flag_key, environment ?? 'production')}
                          describedBy={confirmTextId}
                          onCancel={() => setConfirming(null)}
                          busy={busy}
                          returnFocus={() => document.getElementById(`${uid}-approve-${request.id}`)}
                          tone="warning"
                          className="rounded-lg border p-3"
                          testId="approval-approve-confirm"
                        >
                          <p id={confirmTextId} className="text-sm text-amber-950" data-testid="approval-approve-confirm-text">
                            {approveConfirmText(environment ?? 'production')}
                          </p>
                          <div className="mt-3 flex flex-wrap gap-2">
                            <button
                              type="button"
                              data-autofocus
                              onClick={() => setConfirming(null)}
                              className={SECONDARY}
                              data-testid="approval-approve-back"
                            >
                              Go back
                            </button>
                            <button
                              type="button"
                              onClick={() => {
                                if (busy) return;
                                setConfirming(null);
                                onApprove(request);
                              }}
                              aria-disabled={busy ? true : undefined}
                              className={PRIMARY}
                              data-testid="approval-approve-yes"
                            >
                              Approve
                            </button>
                          </div>
                        </InlineConfirm>
                      )}
                      {rejecting === request.id && request.can_approve && (
                        <form
                          noValidate
                          onSubmit={(event) => {
                            event.preventDefault();
                            if (busy) return;
                            const text = reason.trim();
                            if (text === '' || reason.length > REJECT_REASON_MAX) {
                              setReasonError(REJECT_REASON_REQUIRED);
                              document.getElementById(reasonId)?.focus();
                              return;
                            }
                            setRejecting(null);
                            onReject(request, reason);
                          }}
                          className="rounded-lg border border-slate-300 p-3 space-y-2"
                          data-testid="approval-reject-form"
                        >
                          <label htmlFor={reasonId} className="block text-sm font-medium text-slate-800">
                            {REJECT_REASON_LABEL}
                          </label>
                          <textarea
                            id={reasonId}
                            value={reason}
                            onChange={(event) => {
                              setReason(event.target.value);
                              if (reasonError) setReasonError(null);
                            }}
                            required
                            aria-required="true"
                            maxLength={REJECT_REASON_MAX}
                            rows={3}
                            aria-invalid={reasonError ? true : undefined}
                            aria-describedby={reasonError ? `${reasonErrorId} ${reasonHintId}` : reasonHintId}
                            className="w-full rounded-md border border-slate-400 px-2 py-1 text-sm text-slate-900 focus:outline-none focus:ring-2 focus:ring-blue-600"
                            data-testid="approval-reject-reason"
                          />
                          <p id={reasonHintId} className="text-xs text-slate-700">
                            {REJECT_REASON_HINT}
                          </p>
                          {reasonError && (
                            <p id={reasonErrorId} className="text-xs text-red-700" data-testid="approval-reject-reason-error">
                              {reasonError}
                            </p>
                          )}
                          <div className="flex flex-wrap gap-2">
                            <button type="submit" aria-disabled={busy ? true : undefined} className={DANGER} data-testid="approval-reject-yes">
                              Reject change
                            </button>
                            <button
                              type="button"
                              onClick={() => closeReject(request.id)}
                              className={SECONDARY}
                              data-testid="approval-reject-back"
                            >
                              Go back
                            </button>
                          </div>
                        </form>
                      )}
                    </div>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export default ApprovalRequestsTable;
