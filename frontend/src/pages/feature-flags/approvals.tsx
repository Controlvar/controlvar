import React, { useCallback, useEffect, useId, useRef, useState } from 'react';
import Link from 'next/link';
import { PageTitle } from '@/components/PageTitle';
import { ApprovalRequestsTable } from '@/components/feature-flags/ApprovalRequestsTable';
import { useOptionalAuth } from '@/contexts/AuthContext';
import { FeatureFlagsService } from '@/services/featureFlags';
import {
  ApprovalRequest,
  ApprovalRequestList,
  ApprovalRequestsService,
  ApprovalStatus,
} from '@/services/approvalRequests';
import {
  APPROVAL_REQUESTS_INTRO,
  APPROVAL_REQUESTS_LOAD_ERROR,
  APPROVAL_REQUESTS_TITLE,
  APPROVAL_STATUS_LABELS,
  EnvironmentPolicies,
  NO_APPROVAL_REQUESTS,
  approvedText,
  cancelledText,
  newestShownText,
  readPolicies,
  rejectedText,
  requestEnvironment,
} from '@/utils/flagApprovals';

/**
 * How many requests the page asks for. A request carries the change and the
 * settings it was made against in full, so the page asks for a few, newest
 * first, and says so when more match.
 */
export const APPROVAL_QUEUE_LIMIT = 20;

const STATUSES: ApprovalStatus[] = ['pending', 'applied', 'rejected', 'cancelled', 'failed'];

type Loaded =
  | { kind: 'loading' }
  | { kind: 'error' }
  | { kind: 'ready'; list: ApprovalRequestList; policies: EnvironmentPolicies };

/**
 * `/feature-flags/approvals` (#2013): the approval requests, newest first,
 * with Approve and Reject for whoever the API says may decide each one and
 * Cancel request for whoever may cancel it. It reads the environments'
 * policy too, for the approver role a refusal names. It has no environment
 * switcher: each row names its environment.
 */
export default function ApprovalRequestsPage() {
  const auth = useOptionalAuth();
  const currentUserId = auth?.user?.id ?? null;
  const [status, setStatus] = useState<ApprovalStatus>('pending');
  const [loaded, setLoaded] = useState<Loaded>({ kind: 'loading' });
  const [busyId, setBusyId] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [said, setSaid] = useState('');
  const heading = useRef<HTMLHeadingElement>(null);
  const statusId = useId();
  const reads = useRef(0);

  /** Read the policy and the requests again; `quiet` keeps the rows on screen while it reads. */
  const load = useCallback(
    async (quiet = false) => {
      const mine = ++reads.current;
      if (!quiet) setLoaded({ kind: 'loading' });
      try {
        const [environments, list] = await Promise.all([
          FeatureFlagsService.listEnvironments(),
          ApprovalRequestsService.list({ status, limit: APPROVAL_QUEUE_LIMIT }),
        ]);
        if (mine !== reads.current) return;
        const policies = readPolicies(environments);
        setLoaded(policies && Array.isArray(list?.items) ? { kind: 'ready', list, policies } : { kind: 'error' });
      } catch {
        if (mine === reads.current) setLoaded({ kind: 'error' });
      }
    },
    [status],
  );

  useEffect(() => {
    void load();
  }, [load]);

  /** Send one decision, say what it did, and read the list again; focus goes to the heading. */
  const decide = async (request: ApprovalRequest, send: () => Promise<ApprovalRequest>, done: string) => {
    if (busyId) return;
    setBusyId(request.id);
    setActionError(null);
    setSaid('');
    try {
      await send();
      setSaid(done);
    } catch (err) {
      setActionError(err instanceof Error && err.message ? err.message : 'Could not change the approval request.');
    }
    await load(true);
    setBusyId(null);
    heading.current?.focus();
  };

  const environmentOf = (request: ApprovalRequest) => requestEnvironment(request) ?? 'production';

  return (
    <div className="flex-1 bg-slate-50">
      <PageTitle title={APPROVAL_REQUESTS_TITLE} />
      <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-8">
        <p className="mb-4">
          <Link href="/feature-flags" className="text-sm text-slate-600 hover:text-slate-800">
            &larr; Feature Flags
          </Link>
        </p>
        <h1 ref={heading} tabIndex={-1} className="text-2xl font-bold text-slate-900 focus:outline-none">
          {APPROVAL_REQUESTS_TITLE}
        </h1>
        <p className="text-sm text-slate-700 mt-1 mb-6">{APPROVAL_REQUESTS_INTRO}</p>

        <div className="mb-4 flex flex-wrap items-center gap-2">
          <label htmlFor={statusId} className="text-sm font-medium text-slate-800">
            Status
          </label>
          <select
            id={statusId}
            value={status}
            onChange={(event) => {
              const next = STATUSES.find((value) => value === event.target.value);
              if (next) {
                setSaid('');
                setActionError(null);
                setStatus(next);
              }
            }}
            className="rounded-md border border-slate-400 bg-white py-1 pl-2 pr-8 text-sm text-slate-900 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
            data-testid="approval-status-filter"
          >
            {STATUSES.map((value) => (
              <option key={value} value={value}>
                {APPROVAL_STATUS_LABELS[value]}
              </option>
            ))}
          </select>
        </div>

        {/* On the page from the first render, so what a decision did is announced. */}
        <p role="status" className={said ? 'mb-4 text-sm text-green-800' : undefined} data-testid="approval-said">
          {said}
        </p>
        {actionError && (
          <p role="alert" className="mb-4 rounded-lg bg-red-50 border border-red-200 p-3 text-sm text-red-700" data-testid="approval-action-error">
            {actionError}
          </p>
        )}

        {loaded.kind === 'loading' && (
          <p className="text-sm text-slate-600" data-testid="approval-requests-loading">
            Loading approval requests…
          </p>
        )}
        {loaded.kind === 'error' && (
          <p role="alert" className="rounded-lg bg-red-50 border border-red-200 p-3 text-sm text-red-700" data-testid="approval-requests-error">
            {APPROVAL_REQUESTS_LOAD_ERROR}
          </p>
        )}
        {loaded.kind === 'ready' && loaded.list.items.length === 0 && (
          <p className="text-sm text-slate-700" data-testid="approval-requests-empty">
            {NO_APPROVAL_REQUESTS}
          </p>
        )}
        {loaded.kind === 'ready' && loaded.list.items.length > 0 && (
          <>
            {loaded.list.total > loaded.list.items.length && (
              <p className="mb-3 text-sm text-slate-700" data-testid="approval-requests-limit">
                {newestShownText(loaded.list.items.length, loaded.list.total)}
              </p>
            )}
            <ApprovalRequestsTable
              requests={loaded.list.items}
              policies={loaded.policies}
              currentUserId={currentUserId}
              busyId={busyId}
              onApprove={(request) =>
                void decide(
                  request,
                  () => ApprovalRequestsService.approve(request.id),
                  approvedText(request.flag_key, environmentOf(request)),
                )
              }
              onReject={(request, reason) =>
                void decide(
                  request,
                  () => ApprovalRequestsService.reject(request.id, reason),
                  rejectedText(request.flag_key, environmentOf(request)),
                )
              }
              onCancel={(request) =>
                void decide(
                  request,
                  () => ApprovalRequestsService.cancel(request.id),
                  cancelledText(request.flag_key, environmentOf(request)),
                )
              }
            />
          </>
        )}
      </div>
    </div>
  );
}
