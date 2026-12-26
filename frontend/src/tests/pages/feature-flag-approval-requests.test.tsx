/**
 * `/feature-flags/approvals` (#2013): the approval requests.
 *
 * Who may decide comes from the API's `can_approve` and `can_cancel` only.
 * Without `can_approve` there is no Approve and no Reject, and the reason is
 * the API's own sentence: "You requested this change..." when the caller asked
 * for it, else the approver sentence for that environment's stored role. A
 * requester the API did not name is "Another user". A change is summarised per
 * setting, and rules and splits are never shown. Every mocked answer and every
 * body sent is held to the OpenAPI snapshot.
 */
import React from 'react';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import axe from 'axe-core';
import ApprovalRequestsPage, { APPROVAL_QUEUE_LIMIT } from '@/pages/feature-flags/approvals';
import { apiFetch, ApiFetchOptions } from '@/services/api';
import type { ApprovalRequest } from '@/services/approvalRequests';
import { OWN_REQUEST_REFUSED, approverRefusalText } from '@/utils/flagApprovals';
import { shapeErrors } from '@/tests/helpers/openapiShape';
import { renderInAppRoot } from '@/tests/helpers/renderInAppRoot';
import { apiError, makeRouter, routedApi, Route } from './helpers/apiMock';

jest.mock('@/services/api', () => ({
  ...jest.requireActual('@/services/api'),
  apiFetch: jest.fn(),
}));

const mockRouter = makeRouter({ pathname: '/feature-flags/approvals', asPath: '/feature-flags/approvals' });
jest.mock('next/router', () => ({ useRouter: () => mockRouter }));

const mockAuth = jest.fn();
jest.mock('@/contexts/AuthContext', () => ({ useOptionalAuth: () => mockAuth() }));

jest.mock('next/head', () => {
  const Head = ({ children }: { children: React.ReactNode }) => <>{children}</>;
  Head.displayName = 'MockHead';
  return Head;
});

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;

const ME = 'a1a1a1a1-0000-4000-8000-000000000001';
const OTHER = 'b2b2b2b2-0000-4000-8000-000000000002';
const FLAG_ID = '0b9e4c1a-2f3d-4e5f-8a9b-0c1d2e3f4a5b';
const RULES = {
  logical_operator: 'AND',
  groups: [{ logical_operator: 'AND', conditions: [{ attribute: 'country', operator: 'equals', value: 'US' }] }],
};

function policy(role = 'ADMIN') {
  return [
    { key: 'production', name: 'Production', default: true, requires_approval: true, approver_role: role },
    { key: 'staging', name: 'Staging', default: false, requires_approval: false, approver_role: 'ADMIN' },
    { key: 'development', name: 'Development', default: false, requires_approval: false, approver_role: 'ADMIN' },
  ];
}

/** What the request sets and was made against: in an answer about one request, never in a list item. */
const CHANGES = { is_active: true, rollout_percentage: 60, targeting_rules: RULES };
const BASE = { is_active: false, rollout_percentage: 25, targeting_rules: null, split: null };

let serial = 0;
/** A list item: the summary of CHANGES against BASE. */
function request(overrides: Partial<ApprovalRequest> = {}): ApprovalRequest {
  serial += 1;
  return {
    id: `9d0c8b7a-6f5e-4d3c-8b2a-${String(serial).padStart(12, '0')}`,
    feature_flag_id: FLAG_ID,
    flag_key: 'checkout_v2',
    environment: 'production',
    source_environment: null,
    summary: {
      is_active: { before: false, after: true },
      rollout_percentage: { before: 25, after: 60 },
      targeting_rules: { before: 'none', after: 'set' },
      split: null,
    },
    status: 'pending',
    requested_by: OTHER,
    requested_by_email: 'dev@example.com',
    requested_at: '2026-11-30T14:05:00',
    decided_by: null,
    decided_by_email: null,
    decided_at: null,
    decision_comment: null,
    can_approve: true,
    can_cancel: false,
    ...overrides,
  };
}

interface Setup {
  items?: ApprovalRequest[];
  total?: number;
  role?: string;
  policyFails?: boolean;
  first?: Route[];
}

function install(o: Setup = {}) {
  const items = o.items ?? [request()];
  const routes: Route[] = [
    ...(o.first ?? []),
    {
      path: '/api/v1/environments',
      handler: () => {
        if (o.policyFails) throw apiError(500, 'down');
        return policy(o.role);
      },
    },
    {
      path: '/api/v1/approval-requests',
      handler: (_p, opts) => {
        const status = (opts.query?.status as string | undefined) ?? 'pending';
        const matching = items.filter((item) => item.status === status);
        return { items: matching, total: o.total ?? matching.length, limit: Number(opts.query?.limit ?? 50) };
      },
    },
    {
      method: 'POST',
      path: /^\/api\/v1\/approval-requests\/[^/]+\/(approve|reject|cancel)$/,
      handler: (p) => {
        const id = p.split('/')[4];
        const found = items.find((item) => item.id === id)!;
        const status = p.endsWith('/approve') ? 'applied' : p.endsWith('/reject') ? 'rejected' : 'cancelled';
        found.status = status;
        // A decision answers the whole request.
        return {
          ...found,
          changes: CHANGES,
          base: BASE,
          status,
          decided_at: '2026-11-30T15:00:00',
          can_approve: false,
          can_cancel: false,
        };
      },
    },
  ];
  mockedApiFetch.mockImplementation(routedApi(routes) as unknown as typeof apiFetch);
}

function signIn(id = ME, role = 'ADMIN') {
  mockAuth.mockReturnValue({ status: 'authenticated', user: { id, email: 'me@example.com', username: 'me', role, is_superuser: false } });
}

function calls(): string[] {
  return mockedApiFetch.mock.calls.map(([p, opts]) => {
    const method = ((opts as ApiFetchOptions | undefined)?.method ?? 'GET').toUpperCase();
    return `${method} ${String(p).split('?')[0]}`;
  });
}
const writes = () => calls().filter((c) => !c.startsWith('GET '));
const listQueries = () =>
  mockedApiFetch.mock.calls
    .filter(([p, opts]) => String(p) === '/api/v1/approval-requests' && !(opts as ApiFetchOptions | undefined)?.method)
    .map(([, opts]) => (opts as ApiFetchOptions).query);

async function renderQueue() {
  const result = renderInAppRoot(<ApprovalRequestsPage />);
  await waitFor(() => expect(screen.queryByTestId('approval-requests-loading')).not.toBeInTheDocument());
  return result;
}

const rows = () => screen.getAllByTestId('approval-request-row');

beforeEach(() => {
  mockedApiFetch.mockReset();
  mockAuth.mockReset();
  signIn();
});

it('holds the mocked answers to the OpenAPI snapshot', () => {
  for (const entry of policy('DEVELOPER')) expect(shapeErrors('FlagEnvironmentRead', entry)).toEqual([]);
  expect(shapeErrors('FlagApprovalRequestList', { items: [request(), request({ requested_by: null, requested_by_email: null })], total: 2, limit: 20 })).toEqual([]);
  expect(shapeErrors('FlagApprovalRequestRead', { ...request(), changes: CHANGES, base: BASE })).toEqual([]);
});

it('lists the newest requests in a table with headers, each with what changes, who asked and when (UTC)', async () => {
  install({ items: [request()] });
  await renderQueue();
  const table = screen.getByRole('table');
  expect(within(table).getAllByRole('columnheader').map((h) => h.textContent)).toEqual([
    'Flag', 'Environment', 'Change', 'Requested by', 'Requested (UTC)', 'Status', 'Actions',
  ]);
  const [row] = rows();
  expect(within(row).getByTestId('approval-request-flag')).toHaveAttribute('href', `/feature-flags/${FLAG_ID}?env=production`);
  expect(row).toHaveTextContent('Production');
  expect(within(row).getByTestId('approval-change-is_active')).toHaveTextContent('Status: Off → to On');
  expect(within(row).getByTestId('approval-change-rollout_percentage')).toHaveTextContent('Rollout percentage: 25% → to 60%');
  expect(within(row).getByTestId('approval-change-targeting_rules')).toHaveTextContent('Targeting rules: None → to Changed');
  // The rules are named, never shown.
  expect(row).not.toHaveTextContent('country');
  expect(within(row).getByTestId('approval-request-requester')).toHaveTextContent('dev@example.com');
  expect(row).toHaveTextContent('2026-11-30 14:05 UTC');
  expect(within(row).getByTestId('approval-request-status')).toHaveTextContent('Pending approval');
  // The newest 20, written out: the constant it is read from could change unnoticed.
  expect(APPROVAL_QUEUE_LIMIT).toBe(20);
  expect(listQueries()).toEqual([{ status: 'pending', environment: undefined, feature_flag_id: undefined, limit: 20 }]);
});

it('names a requester the API did not answer as Another user, and gives the approver reason', async () => {
  install({ items: [request({ requested_by: null, requested_by_email: null, can_approve: false })] });
  await renderQueue();
  const [row] = rows();
  expect(within(row).getByTestId('approval-request-requester')).toHaveTextContent('Another user');
  // Not the caller's own request: an unnamed requester is never read as "you".
  expect(within(row).getByTestId('approval-no-decision')).toHaveTextContent(approverRefusalText('production', 'ADMIN'));
  expect(within(row).getByTestId('approval-no-decision')).not.toHaveTextContent(OWN_REQUEST_REFUSED);
});

it('says when more requests match than it shows', async () => {
  install({ items: [request(), request()], total: 35 });
  await renderQueue();
  expect(screen.getByTestId('approval-requests-limit')).toHaveTextContent('Showing the newest 2 of 35 requests.');
});

it('approves only after asking, then says what it did and reads the list again', async () => {
  const item = request();
  install({ items: [item] });
  await renderQueue();
  const approve = screen.getByRole('button', { name: 'Approve change to checkout_v2 in Production' });
  fireEvent.click(approve);
  expect(screen.getByTestId('approval-approve-confirm-text')).toHaveTextContent('Approving applies this change to Production now.');
  expect(writes()).toEqual([]);
  fireEvent.click(screen.getByTestId('approval-approve-yes'));
  await waitFor(() => expect(screen.getByTestId('approval-said')).toHaveTextContent('Approved. The change to checkout_v2 in Production was applied.'));
  expect(writes()).toEqual([`POST /api/v1/approval-requests/${item.id}/approve`]);
  const sent = mockedApiFetch.mock.calls.find(([p]) => String(p).endsWith('/approve'))?.[1] as ApiFetchOptions;
  expect(shapeErrors('ApprovalDecision', sent.json)).toEqual([]);
  expect(screen.getByTestId('approval-said')).toHaveAttribute('role', 'status');
  expect(listQueries()).toHaveLength(2);
  expect(screen.getByTestId('approval-requests-empty')).toBeInTheDocument();
});

// #2695: Approve's question opens in the Actions cell and widens that column. With
// `[overflow-wrap:anywhere]` the table counted every letter as a place to break, so
// the flag key and the requester were squeezed until they broke mid-word
// ("beta_feature" / "s"). jsdom lays nothing out; this pins the wrapping: at spaces
// (`break-words`), so a column never gets narrower than its longest word.
it('opening Approve keeps the flag key and the requester whole: their cells wrap at spaces only', async () => {
  install({ items: [request({ flag_key: 'beta_features', requested_by_email: 'release.manager@example.com' })] });
  await renderQueue();
  fireEvent.click(screen.getByTestId('approval-approve'));
  expect(screen.getByTestId('approval-approve-confirm')).toBeInTheDocument();
  const [row] = rows();
  expect(within(row).getByTestId('approval-request-flag')).toHaveClass('break-words');
  expect(within(row).getByTestId('approval-request-requester')).toHaveClass('break-words');
  const table = screen.getByTestId('approval-requests-table');
  expect(Array.from(table.querySelectorAll('*')).filter((el) => /overflow-wrap:anywhere|break-all/.test(el.getAttribute('class') ?? ''))).toEqual([]);
});

it('rejects only with a reason, and sends it', async () => {
  const item = request();
  install({ items: [item] });
  await renderQueue();
  fireEvent.click(screen.getByRole('button', { name: 'Reject change to checkout_v2 in Production' }));
  const reason = screen.getByLabelText('Reason for rejecting');
  expect(reason).toBeRequired();
  fireEvent.click(screen.getByTestId('approval-reject-yes'));
  expect(screen.getByTestId('approval-reject-reason-error')).toHaveTextContent('Enter a reason for rejecting this change.');
  expect(reason).toHaveAttribute('aria-invalid', 'true');
  expect(writes()).toEqual([]);
  fireEvent.change(reason, { target: { value: 'Not during the sale.' } });
  fireEvent.click(screen.getByTestId('approval-reject-yes'));
  await waitFor(() => expect(writes()).toEqual([`POST /api/v1/approval-requests/${item.id}/reject`]));
  const sent = mockedApiFetch.mock.calls.find(([p]) => String(p).endsWith('/reject'))?.[1] as ApiFetchOptions;
  expect(sent.json).toEqual({ comment: 'Not during the sale.' });
  expect(shapeErrors('RejectionDecision', sent.json)).toEqual([]);
});

it('moves focus to the reason when Reject is opened, as Approve moves it to its question', async () => {
  // A superuser may both decide and cancel: the reason, not Cancel request, comes next.
  mockAuth.mockReturnValue({ status: 'authenticated', user: { id: ME, email: 'me@example.com', username: 'me', role: 'ADMIN', is_superuser: true } });
  install({ items: [request({ can_approve: true, can_cancel: true })] });
  await renderQueue();
  const reject = screen.getByRole('button', { name: 'Reject change to checkout_v2 in Production' });
  reject.focus();
  fireEvent.click(reject);
  await waitFor(() => expect(screen.getByLabelText('Reason for rejecting')).toHaveFocus());
});

it('offers no Approve to the requester, and says why in the API’s words', async () => {
  install({ items: [request({ requested_by: ME, requested_by_email: 'me@example.com', can_approve: false, can_cancel: true })] });
  await renderQueue();
  const [row] = rows();
  expect(within(row).queryByTestId('approval-approve')).not.toBeInTheDocument();
  expect(within(row).queryByTestId('approval-reject')).not.toBeInTheDocument();
  expect(within(row).getByTestId('approval-no-decision')).toHaveTextContent(OWN_REQUEST_REFUSED);
  expect(within(row).getByRole('button', { name: 'Cancel request for checkout_v2 in Production' })).toBeInTheDocument();
});

it('offers no Approve to a caller who may not approve, naming the stored approver role', async () => {
  install({ items: [request({ can_approve: false })], role: 'DEVELOPER' });
  await renderQueue();
  const [row] = rows();
  expect(within(row).queryByTestId('approval-approve')).not.toBeInTheDocument();
  expect(within(row).getByTestId('approval-no-decision')).toHaveTextContent(approverRefusalText('production', 'DEVELOPER'));
  expect(within(row).getByTestId('approval-no-decision')).toHaveTextContent(
    'Only an approver for production can approve or reject this change: a user with the DEVELOPER or ADMIN role, or a superuser.',
  );
});

it('cancels for whoever the API says may', async () => {
  const item = request({ requested_by: ME, can_approve: false, can_cancel: true });
  install({ items: [item] });
  await renderQueue();
  fireEvent.click(screen.getByRole('button', { name: 'Cancel request for checkout_v2 in Production' }));
  await waitFor(() => expect(screen.getByTestId('approval-said')).toHaveTextContent('Cancelled the request for checkout_v2 in Production.'));
  expect(writes()).toEqual([`POST /api/v1/approval-requests/${item.id}/cancel`]);
});

it('shows a rejected request’s reason and a failed request’s sentence on its row', async () => {
  install({
    items: [
      request({ status: 'rejected', decision_comment: 'Not during the sale.', can_approve: false }),
      request({
        status: 'failed',
        decision_comment: "This flag's settings in production changed after the request was made, so the request failed and nothing was applied. Request the change again.",
        can_approve: false,
      }),
    ],
  });
  await renderQueue();
  fireEvent.change(screen.getByLabelText('Status'), { target: { value: 'rejected' } });
  await waitFor(() => expect(within(rows()[0]).getByTestId('approval-request-status')).toHaveTextContent('Rejected'));
  expect(within(rows()[0]).getByTestId('approval-request-comment')).toHaveTextContent('Not during the sale.');
  expect(within(rows()[0]).queryByTestId('approval-approve')).not.toBeInTheDocument();
  fireEvent.change(screen.getByLabelText('Status'), { target: { value: 'failed' } });
  await waitFor(() => expect(within(rows()[0]).getByTestId('approval-request-status')).toHaveTextContent('Failed'));
  expect(within(rows()[0]).getByTestId('approval-request-comment')).toHaveTextContent('request failed and nothing was applied');
  expect(listQueries().map((q) => q?.status)).toEqual(['pending', 'rejected', 'failed']);
});

it('says the page could not load when the policy cannot be read', async () => {
  install({ policyFails: true });
  await renderQueue();
  expect(screen.getByTestId('approval-requests-error')).toHaveTextContent(
    'Could not load the approval requests. Reload the page to try again.',
  );
  expect(screen.queryByRole('table')).not.toBeInTheDocument();
});

it('shows a refused decision and reads the list again', async () => {
  const item = request();
  install({
    items: [item],
    first: [
      {
        method: 'POST',
        path: `/api/v1/approval-requests/${item.id}/approve`,
        handler: () => {
          throw apiError(409, 'This approval request is already applied.');
        },
      },
    ],
  });
  await renderQueue();
  fireEvent.click(screen.getByTestId('approval-approve'));
  fireEvent.click(screen.getByTestId('approval-approve-yes'));
  expect(await screen.findByTestId('approval-action-error')).toHaveTextContent('This approval request is already applied.');
  expect(listQueries()).toHaveLength(2);
});

it('has no axe violations (colour contrast is not computable in jsdom)', async () => {
  install({ items: [request(), request({ requested_by: ME, can_approve: false, can_cancel: true })] });
  const { container } = await renderQueue();
  fireEvent.click(screen.getAllByTestId('approval-reject')[0]);
  await act(() => new Promise<void>((resolve) => setTimeout(resolve, 0)));
  const result = await axe.run(container, { rules: { 'color-contrast': { enabled: false } } });
  expect(result.violations.map((v) => v.id)).toStrictEqual([]);
});
