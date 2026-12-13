import React from 'react';
import type { ApprovalRequest } from '@/services/approvalRequests';
import { FlagEnvironment } from '@/utils/flagEnvironments';
import {
  ANOTHER_USER,
  changeRows,
  formatUtc,
  waitingForApprovalText,
} from '@/utils/flagApprovals';

/**
 * What a request changes, one line per setting: its value before, then after,
 * from the summary the API answers. Rules and splits are named, never shown.
 * Text only: nothing in a request is rendered as markup.
 */
export function ChangeSummary({ request }: { request: Pick<ApprovalRequest, 'summary'> }) {
  const rows = changeRows(request);
  if (rows.length === 0) return <span data-testid="approval-change-none">No setting changes</span>;
  return (
    <ul className="space-y-0.5" data-testid="approval-change">
      {rows.map((row) => (
        <li key={row.field} data-testid={`approval-change-${row.field}`}>
          <span className="font-medium">{row.label}:</span> {row.before} <span aria-hidden="true">→</span>
          <span className="sr-only"> to</span> {row.after}
        </li>
      ))}
    </ul>
  );
}

/** Who asked: the email the API answered, or "Another user" when it answered none. */
export function requesterText(request: Pick<ApprovalRequest, 'requested_by_email'>): string {
  return request.requested_by_email ?? ANOTHER_USER;
}

interface PendingApprovalBannerProps {
  request: ApprovalRequest;
  environment: FlagEnvironment;
  /** The id of the sentence the request controls point at with `aria-describedby`. */
  reasonId: string;
  onCancel: () => void;
  cancelling: boolean;
  cancelError: string | null;
}

/**
 * On a flag's page while a change to it waits for approval in the
 * environment on screen (#2013): what the change is, who asked and when, and
 * Cancel request for whoever the API says may cancel it.
 */
export function PendingApprovalBanner({
  request,
  environment,
  reasonId,
  onCancel,
  cancelling,
  cancelError,
}: PendingApprovalBannerProps) {
  return (
    <section
      aria-labelledby={reasonId}
      className="mb-4 rounded-lg border border-amber-700 bg-amber-50 p-4 text-sm text-amber-950 space-y-2"
      data-testid="approval-pending"
    >
      <p id={reasonId} className="font-semibold" data-testid="approval-pending-text">
        {waitingForApprovalText(environment)}
      </p>
      <ChangeSummary request={request} />
      <p data-testid="approval-pending-requested">
        Requested by <span data-testid="approval-pending-requester">{requesterText(request)}</span> at{' '}
        {formatUtc(request.requested_at)}.
      </p>
      {request.can_cancel && (
        <button
          type="button"
          onClick={() => {
            if (!cancelling) onCancel();
          }}
          aria-disabled={cancelling ? true : undefined}
          className="px-3 py-1.5 rounded-md text-sm font-medium bg-white text-slate-800 border border-slate-400 hover:bg-slate-50 aria-disabled:opacity-60 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
          data-testid="approval-cancel"
        >
          {cancelling ? 'Cancelling…' : 'Cancel request'}
        </button>
      )}
      {cancelError && (
        <p role="alert" className="text-red-700" data-testid="approval-cancel-error">
          {cancelError}
        </p>
      )}
    </section>
  );
}

export default PendingApprovalBanner;
