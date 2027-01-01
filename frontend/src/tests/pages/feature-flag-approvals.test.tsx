/**
 * A flag's page where an environment requires approval (#2013).
 *
 * The server decides; these tests pin what the page does with its answers:
 *   - where the policy it read says the environment on screen requires
 *     approval, a change goes to that environment's PUT, Production included,
 *     and nothing goes to the stable flag routes;
 *   - a held answer (202, told apart by its body) is said in a polite status,
 *     never as saved, and the form goes back to the values being served;
 *   - nothing flips before an approver approves;
 *   - while a request waits, the request controls do nothing and say why;
 *   - a stable route's 403 makes the page read the policy again, and the
 *     sentence it shows is chosen from that read, never from the error text;
 *   - a refused control names the API's reason, not the role sentence;
 *   - a policy that could not be read changes nothing, and a held answer is
 *     still shown as held.
 * Every answer mocked here is held to the committed OpenAPI snapshot.
 */
import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import axe from 'axe-core';
import FeatureFlagDetailPage from '@/pages/feature-flags/[id]';
import { EnvironmentSwitcher } from '@/components/feature-flags/EnvironmentSwitcher';
import { PromoteFlag } from '@/components/feature-flags/PromoteFlag';
import { FlagEnvironmentProvider } from '@/contexts/FlagEnvironmentContext';
import { apiFetch, ApiFetchOptions } from '@/services/api';
import type { ApprovalRequest } from '@/services/approvalRequests';
import { FeatureFlag, FlagEnvironmentSettings, RolloutSchedule } from '@/services/featureFlags';
import {
  EMERGENCY_OFF_NOTE,
  PAUSE_APPROVAL_NOTE,
  PRODUCTION_APPROVAL_BANNER,
  ROLLOUT_REFUSED,
  flagLevelRefusalText,
} from '@/utils/flagApprovals';
import { shapeErrors } from '@/tests/helpers/openapiShape';
import { renderInAppRoot } from '@/tests/helpers/renderInAppRoot';
import { apiError, makeRouter, routedApi, Route } from './helpers/apiMock';

jest.mock('@/services/api', () => ({
  ...jest.requireActual('@/services/api'),
  apiFetch: jest.fn(),
}));

let mockRouter = makeRouter({ pathname: '/feature-flags/[id]', query: { id: 'flag-1' } });
jest.mock('next/router', () => ({ useRouter: () => mockRouter }));

const mockAuth = jest.fn();
jest.mock('@/contexts/AuthContext', () => ({ useOptionalAuth: () => mockAuth() }));

jest.mock('next/head', () => {
  const Head = ({ children }: { children: React.ReactNode }) => <>{children}</>;
  Head.displayName = 'MockHead';
  return Head;
});

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;

const FLAG_ID = '0b9e4c1a-2f3d-4e5f-8a9b-0c1d2e3f4a5b';
const ME = 'a1a1a1a1-0000-4000-8000-000000000001';
const SENT = 'Sent for approval. Production is unchanged until an approver approves it.';
const WAITING = 'A change to this flag is waiting for approval in Production.';
const POLICY_READ = 'GET /api/v1/environments';

function signIn(role = 'ADMIN') {
  mockAuth.mockReturnValue({
    status: 'authenticated',
    user: { id: ME, email: 'me@example.com', username: 'me', role, is_superuser: false },
  });
}

const US_RULES = {
  logical_operator: 'AND',
  groups: [{ logical_operator: 'AND', conditions: [{ attribute: 'country', operator: 'equals', value: 'US' }] }],
};

function flag(overrides: Partial<FeatureFlag> = {}): FeatureFlag {
  return {
    id: FLAG_ID,
    key: 'checkout_v2',
    name: 'Checkout v2',
    description: 'New checkout flow',
    status: 'active',
    rollout_percentage: 25,
    rules: US_RULES,
    owner_id: null,
    created_at: '2026-09-01T10:00:00Z',
    updated_at: '2026-09-05T10:00:00Z',
    ...overrides,
  };
}

function settings(environment: string, overrides: Partial<FlagEnvironmentSettings> = {}): FlagEnvironmentSettings {
  return {
    environment,
    status: 'active',
    is_active: true,
    rollout_percentage: 40,
    targeting_rules: null,
    split: null,
    configured: true,
    updated_at: '2026-11-20T09:00:00Z',
    ...overrides,
  };
}

/** `GET /api/v1/environments`: each environment's approval setting. */
function policy(protectedEnvironments: string[], role = 'ADMIN') {
  return [
    { key: 'production', name: 'Production', default: true },
    { key: 'staging', name: 'Staging', default: false },
    { key: 'development', name: 'Development', default: false },
  ].map((env) => ({ ...env, requires_approval: protectedEnvironments.includes(env.key), approver_role: role }));
}

/** An answer about one request: its summary, and the settings it sets and was made against. */
type RequestRead = ApprovalRequest & { changes: Record<string, unknown>; base: Record<string, unknown> };

/** A request as the API answers it on its own (a 202, a decision). */
function request(overrides: Partial<RequestRead> = {}): RequestRead {
  return {
    id: '9d0c8b7a-6f5e-4d3c-8b2a-190807060504',
    feature_flag_id: FLAG_ID,
    flag_key: 'checkout_v2',
    environment: 'production',
    source_environment: null,
    summary: { is_active: null, rollout_percentage: { before: 25, after: 60 }, targeting_rules: null, split: null },
    changes: { rollout_percentage: 60 },
    base: { is_active: true, rollout_percentage: 25, targeting_rules: US_RULES, split: null },
    status: 'pending',
    requested_by: ME,
    requested_by_email: 'me@example.com',
    requested_at: '2026-11-30T14:05:00',
    decided_by: null,
    decided_by_email: null,
    decided_at: null,
    decision_comment: null,
    can_approve: false,
    can_cancel: true,
    ...overrides,
  };
}

/** The same request as a list item: its summary, without the settings. */
function listed(overrides: Partial<ApprovalRequest> = {}): ApprovalRequest {
  const { changes, base, ...item } = request(overrides);
  return item;
}

const DRAFT_SCHEDULE: RolloutSchedule = {
  id: 'sched-1',
  name: 'Ramp',
  feature_flag_id: FLAG_ID,
  status: 'draft',
  max_percentage: 100,
  stages: [],
  created_at: '2026-11-01T00:00:00Z',
  updated_at: '2026-11-01T00:00:00Z',
};

interface Setup {
  flag?: FeatureFlag;
  /** Each read of the policy answers the next entry; the last one repeats. */
  policies?: Array<unknown[] | Error>;
  pending?: ApprovalRequest | null;
  schedules?: RolloutSchedule[];
  first?: Route[];
}

let policyAnswers: Array<unknown[] | Error> = [];

function install(o: Setup = {}) {
  policyAnswers = o.policies ?? [policy(['production'])];
  const current = () => o.flag ?? flag();
  const routes: Route[] = [
    ...(o.first ?? []),
    {
      path: '/api/v1/environments',
      handler: () => {
        const answer = policyAnswers.length > 1 ? policyAnswers.shift()! : policyAnswers[0];
        if (answer instanceof Error) throw answer;
        return answer;
      },
    },
    {
      path: '/api/v1/approval-requests',
      handler: () => ({ items: o.pending ? [o.pending] : [], total: o.pending ? 1 : 0, limit: 1 }),
    },
    { path: `/api/v1/feature-flags/${FLAG_ID}`, handler: current },
    {
      method: 'PUT',
      path: `/api/v1/feature-flags/${FLAG_ID}`,
      handler: (_p, opts) => ({ ...current(), ...(opts.json as object) }),
    },
    {
      method: 'POST',
      path: new RegExp(`^/api/v1/feature-flags/${FLAG_ID}/(enable|disable)$`),
      handler: (p) => ({
        id: FLAG_ID, name: 'Checkout v2', key: 'checkout_v2',
        status: p.endsWith('/enable') ? 'active' : 'inactive',
        updated_at: '2026-11-21T00:00:00Z', audit_log_id: null,
      }),
    },
    { path: `/api/v1/feature-flags/${FLAG_ID}/environments/staging`, handler: () => settings('staging') },
    // Every environment PUT is held here: what the page does with a 202 is what is tested.
    {
      method: 'PUT',
      path: new RegExp(`^/api/v1/feature-flags/${FLAG_ID}/environments/[a-z]+$`),
      handler: (p, opts) => ({
        approval_request: request({
          environment: p.split('/').pop() as string,
          changes: opts.json as Record<string, unknown>,
          can_approve: false,
          can_cancel: true,
        }),
      }),
    },
    {
      method: 'POST',
      path: new RegExp(`^/api/v1/feature-flags/${FLAG_ID}/environments/[a-z]+/promote$`),
      handler: (p) => ({
        approval_request: request({
          environment: p.split('/')[6],
          source_environment: 'staging',
          summary: {
            is_active: null,
            rollout_percentage: { before: 25, after: 40 },
            targeting_rules: { before: 'set', after: 'none' },
            split: null,
          },
          changes: { is_active: true, rollout_percentage: 40, targeting_rules: null, split: null },
        }),
      }),
    },
    {
      path: `/api/v1/feature-flags/${FLAG_ID}/environments`,
      handler: () => ({
        flag_id: FLAG_ID,
        key: 'checkout_v2',
        environments: [settings('production', { rollout_percentage: 25 }), settings('staging'), settings('development')],
      }),
    },
    {
      path: '/api/v1/rollout-schedules',
      handler: () => ({ items: o.schedules ?? [], total: (o.schedules ?? []).length, skip: 0, limit: 50 }),
    },
    {
      path: `/api/v1/safety/feature-flags/${FLAG_ID}/check`,
      handler: () => ({ feature_flag_id: FLAG_ID, is_healthy: true, metrics: [], last_checked: '2026-11-21T00:00:00Z' }),
    },
  ];
  mockedApiFetch.mockImplementation(routedApi(routes) as unknown as typeof apiFetch);
}

function calls(): string[] {
  return mockedApiFetch.mock.calls.map(([p, opts]) => {
    const method = ((opts as ApiFetchOptions | undefined)?.method ?? 'GET').toUpperCase();
    return `${method} ${String(p).split('?')[0]}`;
  });
}
const callsTo = (signature: string) => calls().filter((c) => c === signature).length;
const writes = () => calls().filter((c) => !c.startsWith('GET '));
const bodyOf = (signature: string) => {
  const found = mockedApiFetch.mock.calls.find(
    ([p, opts]) => `${((opts as ApiFetchOptions | undefined)?.method ?? 'GET').toUpperCase()} ${String(p)}` === signature,
  );
  return (found?.[1] as ApiFetchOptions | undefined)?.json;
};

const PROD_PUT = `PUT /api/v1/feature-flags/${FLAG_ID}/environments/production`;
const STABLE_PUT = `PUT /api/v1/feature-flags/${FLAG_ID}`;

function renderPage(env?: string) {
  mockRouter = makeRouter({ pathname: '/feature-flags/[id]', query: env ? { id: FLAG_ID, env } : { id: FLAG_ID } });
  return renderInAppRoot(
    <FlagEnvironmentProvider>
      <EnvironmentSwitcher />
      <FeatureFlagDetailPage />
    </FlagEnvironmentProvider>,
  );
}

/** Everything already answered has been read and rendered. */
const settle = () => act(() => new Promise<void>((resolve) => setTimeout(resolve, 0)));

/** The page has its flag and the policy it read applies. */
async function loaded() {
  await screen.findByTestId('flag-detail');
  await waitFor(() => expect(callsTo(POLICY_READ)).toBeGreaterThan(0));
  await act(() => new Promise<void>((resolve) => setTimeout(resolve, 0)));
}

async function setSlider(value: number) {
  fireEvent.change(screen.getByTestId('rollout-percentage'), { target: { value: String(value) } });
  await waitFor(() => expect(screen.getByTestId('rollout-value')).toHaveTextContent(`${value}%`));
}

beforeEach(() => {
  mockedApiFetch.mockReset();
  mockAuth.mockReset();
  localStorage.clear();
  signIn('ADMIN');
});

describe('the mocked answers are the API’s', () => {
  it('holds every mocked answer and body to the OpenAPI snapshot', () => {
    for (const entry of policy(['production'], 'DEVELOPER')) expect(shapeErrors('FlagEnvironmentRead', entry)).toEqual([]);
    expect(shapeErrors('FlagApprovalRequestRead', request())).toEqual([]);
    expect(shapeErrors('HeldChange', { approval_request: request() })).toEqual([]);
    expect(shapeErrors('FlagApprovalRequestList', { items: [listed()], total: 1, limit: 1 })).toEqual([]);
    expect(shapeErrors('FlagEnvironmentUpdate', { rollout_percentage: 60 })).toEqual([]);
  });
});

describe('Production requires approval', () => {
  it('says so in the switcher, the banner, and names the emergency off', async () => {
    install();
    renderPage();
    await loaded();
    const select = screen.getByLabelText('Environment') as HTMLSelectElement;
    expect(within(select).getByRole('option', { name: 'Production (approval required)' })).toBeInTheDocument();
    expect(within(select).getByRole('option', { name: 'Staging' })).toBeInTheDocument();
    expect(screen.getByTestId('production-marker')).toHaveTextContent('Live');
    expect(screen.getByTestId('approval-required-marker')).toHaveTextContent('Approval required');
    expect(screen.getByTestId('production-banner')).toHaveTextContent(PRODUCTION_APPROVAL_BANNER);
    // Pinned as words, not constant against constant: an ADMIN who is not a
    // superuser is told who turns the flag off in an emergency, and where.
    expect(screen.getByTestId('approval-emergency-off').textContent).toBe(
      'To turn this flag off in an emergency, ask a superuser to roll it back to 0% on this page. A rollback needs no approval.',
    );
    expect(screen.getByTestId('approval-emergency-off').textContent).toBe(EMERGENCY_OFF_NOTE);
    expect(screen.queryByTestId('flag-rollback-button')).not.toBeInTheDocument();
    expect(screen.getByTestId('save-flag')).toHaveTextContent('Request change in Production');
    expect(screen.getByTestId('flag-request-toggle')).toHaveTextContent('Request turning off');
    expect(screen.queryByRole('switch')).not.toBeInTheDocument();
  });

  it('sends a save to the Production environment PUT, says it was sent for approval, and puts the form back', async () => {
    install();
    renderPage();
    await loaded();
    await setSlider(60);
    fireEvent.click(screen.getByTestId('save-flag'));
    await waitFor(() => expect(writes()).not.toEqual([]));
    await settle();
    // The route first: a save sent anywhere else fails here, naming where it went.
    expect(writes()).toEqual([PROD_PUT]);
    await waitFor(() => expect(screen.getByTestId('approval-status')).toHaveTextContent(SENT));

    const body = bodyOf(PROD_PUT);
    expect(body).toEqual({ rollout_percentage: 60 });
    expect(shapeErrors('FlagEnvironmentUpdate', body)).toEqual([]);
    // Said in a polite status, never as saved; the form is back to what is served.
    expect(screen.getByTestId('approval-status')).toHaveAttribute('role', 'status');
    expect(screen.queryByTestId('save-success')).not.toBeInTheDocument();
    expect(screen.queryByText('Changes saved successfully.')).not.toBeInTheDocument();
    expect(screen.getByTestId('rollout-value')).toHaveTextContent('25%');
    expect(screen.getByTestId('approval-pending')).toHaveTextContent(WAITING);
    // The change as the held answer's summary says it.
    expect(within(screen.getByTestId('approval-pending')).getByTestId('approval-change-rollout_percentage')).toHaveTextContent(
      'Rollout percentage: 25% → to 60%',
    );
  });

  it('sends no serving field to the stable flag PUT', async () => {
    install();
    renderPage();
    await loaded();
    await setSlider(70);
    fireEvent.click(screen.getByTestId('save-flag'));
    await waitFor(() => expect(writes()).not.toEqual([]));
    await settle();
    const stable = mockedApiFetch.mock.calls.filter(
      ([p, opts]) => (opts as ApiFetchOptions | undefined)?.method === 'PUT' && String(p) === `/api/v1/feature-flags/${FLAG_ID}`,
    );
    const serving = stable.flatMap(([, opts]) =>
      Object.keys(((opts as ApiFetchOptions).json ?? {}) as object).filter((k) =>
        ['is_active', 'rollout_percentage', 'targeting_rules', 'split'].includes(k),
      ),
    );
    expect(serving).toEqual([]);
    expect(callsTo(STABLE_PUT)).toBe(0);
    await screen.findByText(SENT);
  });

  it('sends a split change to the Production environment PUT and says it was sent for approval', async () => {
    const before = [
      { value: 'red', weight: 34 },
      { value: 'green', weight: 33 },
      { value: 'blue', weight: 33 },
    ];
    install({ flag: flag({ value_type: 'string', on_value: 'A', off_value: 'Z', split: before }) });
    renderPage();
    await loaded();
    [50, 25, 25].forEach((weight, i) =>
      fireEvent.change(screen.getByLabelText(`Weight of value ${i + 1} (%)`), { target: { value: String(weight) } }),
    );
    fireEvent.click(screen.getByTestId('save-flag'));
    await waitFor(() => expect(writes()).not.toEqual([]));
    await settle();
    expect(writes()).toEqual([PROD_PUT]);
    await screen.findByText(SENT);
    expect(bodyOf(PROD_PUT)).toEqual({
      rollout_percentage: 25,
      split: [
        { value: 'red', weight: 50 },
        { value: 'green', weight: 25 },
        { value: 'blue', weight: 25 },
      ],
    });
    expect(shapeErrors('FlagEnvironmentUpdate', bodyOf(PROD_PUT))).toEqual([]);
    // Back to the split being served.
    expect(screen.getByLabelText('Weight of value 1 (%)')).toHaveValue('34');
  });

  it('never flips the switch before an approver approves', async () => {
    let answer!: (value: unknown) => void;
    install({
      first: [
        {
          method: 'PUT',
          path: `/api/v1/feature-flags/${FLAG_ID}/environments/production`,
          handler: () => new Promise((resolve) => (answer = resolve)),
        },
      ],
    });
    renderPage();
    await loaded();
    fireEvent.click(screen.getByTestId('flag-request-toggle'));
    await waitFor(() => expect(callsTo(PROD_PUT)).toBe(1));
    expect(bodyOf(PROD_PUT)).toEqual({ is_active: false });
    expect(screen.getByTestId('flag-status')).toHaveTextContent('On');
    await act(async () =>
      answer({
        approval_request: request({
          summary: { is_active: { before: true, after: false }, rollout_percentage: null, targeting_rules: null, split: null },
          changes: { is_active: false },
        }),
      }),
    );
    await screen.findByText(SENT);
    expect(screen.getByTestId('flag-status')).toHaveTextContent('On');
    expect(calls().filter((c) => /\/(enable|disable)$/.test(c))).toEqual([]);
  });

  it('shows the waiting request, and the request controls do nothing and say why', async () => {
    install({ pending: listed({ requested_by_email: 'dev@example.com', requested_by: 'b2b2b2b2-0000-4000-8000-000000000002' }) });
    renderPage();
    await loaded();
    const banner = await screen.findByTestId('approval-pending');
    expect(banner).toHaveTextContent(WAITING);
    expect(within(banner).getByTestId('approval-change-rollout_percentage')).toHaveTextContent('Rollout percentage: 25% → to 60%');
    expect(within(banner).getByTestId('approval-pending-requester')).toHaveTextContent('dev@example.com');
    expect(banner).toHaveTextContent('2026-11-30 14:05 UTC');
    // One request for this flag here: the page asks for exactly that, not a page of them.
    const pendingReads = mockedApiFetch.mock.calls
      .filter(([p]) => String(p) === '/api/v1/approval-requests')
      .map(([, opts]) => (opts as ApiFetchOptions).query);
    expect(pendingReads).toEqual([{ status: undefined, environment: 'production', feature_flag_id: FLAG_ID, limit: 1 }]);

    for (const testId of ['save-flag', 'flag-request-toggle']) {
      const control = screen.getByTestId(testId);
      // Focusable, with its reason: aria-disabled, never disabled.
      expect(control).not.toBeDisabled();
      expect(control).toHaveAttribute('aria-disabled', 'true');
      control.focus();
      expect(document.activeElement).toBe(control);
      const reason = document.getElementById(control.getAttribute('aria-describedby') ?? '');
      expect(reason).toHaveTextContent(WAITING);
      fireEvent.click(control);
    }
    await act(() => new Promise<void>((resolve) => setTimeout(resolve, 0)));
    expect(writes()).toEqual([]);
  });

  it('names a requester the API did not answer as Another user', async () => {
    install({ pending: listed({ requested_by: null, requested_by_email: null, can_cancel: false }) });
    renderPage();
    await loaded();
    const banner = await screen.findByTestId('approval-pending');
    expect(within(banner).getByTestId('approval-pending-requester')).toHaveTextContent('Another user');
    expect(within(banner).queryByTestId('approval-cancel')).not.toBeInTheDocument();
  });

  it('cancels the waiting request for whoever the API says may', async () => {
    install({
      pending: listed(),
      first: [
        {
          method: 'POST',
          path: '/api/v1/approval-requests/9d0c8b7a-6f5e-4d3c-8b2a-190807060504/cancel',
          handler: () => request({ status: 'cancelled', decided_at: '2026-11-30T14:10:00', decided_by: ME, decided_by_email: 'me@example.com', can_cancel: false }),
        },
      ],
    });
    renderPage();
    await loaded();
    fireEvent.click(await screen.findByTestId('approval-cancel'));
    await waitFor(() => expect(screen.queryByTestId('approval-pending')).not.toBeInTheDocument());
    expect(writes()).toEqual(['POST /api/v1/approval-requests/9d0c8b7a-6f5e-4d3c-8b2a-190807060504/cancel']);
    expect(screen.getByTestId('approval-status')).toHaveTextContent('Cancelled the request for checkout_v2 in Production.');
    expect(screen.getByTestId('flag-request-toggle')).not.toHaveAttribute('aria-disabled');
  });

  it('refuses the values, archive and delete with the API’s reason, never the role sentence', async () => {
    install({ flag: flag({ value_type: 'string', on_value: 'A', off_value: 'Z', split: null }) });
    renderPage();
    await loaded();
    const reason = flagLevelRefusalText(['production']);
    expect(screen.getByTestId('flag-values-approval-reason')).toHaveTextContent(reason);
    expect(screen.queryByTestId('flag-value-fields')).not.toBeInTheDocument();
    for (const testId of ['flag-archive-button', 'flag-delete-button']) {
      const button = screen.getByTestId(testId);
      expect(button).toHaveAttribute('aria-disabled', 'true');
      expect(button).not.toBeDisabled();
      expect(document.getElementById(button.getAttribute('aria-describedby') ?? '')).toHaveTextContent(reason);
      fireEvent.click(button);
    }
    expect(screen.queryByTestId('flag-archive-dialog')).not.toBeInTheDocument();
    expect(screen.queryByTestId('flag-delete-dialog')).not.toBeInTheDocument();
    expect(screen.queryByText(/which the ADMIN and DEVELOPER roles have/)).not.toBeInTheDocument();
  });

  it('refuses a schedule’s Activate with the API’s reason', async () => {
    install({ schedules: [DRAFT_SCHEDULE] });
    renderPage();
    await loaded();
    const activate = await screen.findByTestId('rollout-schedule-activate');
    expect(activate).toHaveAttribute('aria-disabled', 'true');
    expect(document.getElementById(activate.getAttribute('aria-describedby') ?? '')).toHaveTextContent(ROLLOUT_REFUSED);
    fireEvent.click(activate);
    expect(screen.queryByTestId('rollout-schedule-confirm')).not.toBeInTheDocument();
  });

  it('asks before a pause, and says a paused schedule cannot be resumed while approval is on', async () => {
    install({
      schedules: [{ ...DRAFT_SCHEDULE, status: 'active' }],
      first: [{ method: 'POST', path: '/api/v1/rollout-schedules/sched-1/pause', handler: () => ({ ...DRAFT_SCHEDULE, status: 'paused' }) }],
    });
    renderPage();
    await loaded();
    fireEvent.click(await screen.findByTestId('rollout-schedule-pause'));
    expect(screen.getByTestId('rollout-schedule-confirm-text')).toHaveTextContent(PAUSE_APPROVAL_NOTE);
    expect(writes()).toEqual([]);
    fireEvent.click(screen.getByTestId('rollout-schedule-confirm-yes'));
    await waitFor(() => expect(writes()).toEqual(['POST /api/v1/rollout-schedules/sched-1/pause']));
  });

  it('has no axe violations with a request waiting (colour contrast is not computable in jsdom)', async () => {
    install({ pending: listed(), schedules: [DRAFT_SCHEDULE] });
    const { container } = renderPage();
    await loaded();
    await screen.findByTestId('approval-pending');
    const result = await axe.run(container, { rules: { 'color-contrast': { enabled: false } } });
    expect(result.violations.map((v) => v.id)).toStrictEqual([]);
  });
});

describe('Staging requires approval', () => {
  it('sends a Staging toggle to Staging’s route, and nothing flips', async () => {
    install({ policies: [policy(['staging'])] });
    renderPage('staging');
    await loaded();
    fireEvent.click(screen.getByTestId('flag-request-toggle'));
    await screen.findByText('Sent for approval. Staging is unchanged until an approver approves it.');
    expect(writes()).toEqual([`PUT /api/v1/feature-flags/${FLAG_ID}/environments/staging`]);
    expect(screen.getByTestId('flag-status')).toHaveTextContent('On');
  });

  it('leaves Production as it was before approvals, and refuses the values there', async () => {
    install({ policies: [policy(['staging'])] });
    renderPage();
    await loaded();
    expect(screen.getByRole('switch', { name: 'Turn checkout_v2 off' })).toBeInTheDocument();
    expect(screen.getByTestId('save-flag')).toHaveTextContent('Save Changes');
    expect(screen.getByTestId('flag-archive-button')).toHaveAttribute('aria-disabled', 'true');
    expect(screen.queryByTestId('rollout-schedule-approval-reason')).not.toBeInTheDocument();
    await setSlider(60);
    fireEvent.click(screen.getByTestId('save-flag'));
    await screen.findByTestId('save-success');
    expect(writes()).toEqual([STABLE_PUT]);
  });
});

describe('approval turned on after the page loaded', () => {
  const now = 'Production now requires approval. Nothing was saved; use Request change.';

  it('reads the policy again after the stable PUT refuses, and says so in its own words', async () => {
    install({
      policies: [policy([]), policy(['production'])],
      first: [
        {
          method: 'PUT',
          path: `/api/v1/feature-flags/${FLAG_ID}`,
          handler: () => {
            throw apiError(403, 'Refused, in words the page has never seen.');
          },
        },
      ],
    });
    renderPage();
    await loaded();
    expect(callsTo(POLICY_READ)).toBe(1);
    await setSlider(60);
    fireEvent.click(screen.getByTestId('save-flag'));
    expect(await screen.findByTestId('save-error')).toHaveTextContent(now);
    expect(callsTo(POLICY_READ)).toBe(2);
    expect(screen.getByTestId('save-flag')).toHaveTextContent('Request change in Production');
    expect(screen.queryByTestId('save-success')).not.toBeInTheDocument();
  });

  it('keeps the API’s answer when the policy read again says nothing requires approval', async () => {
    install({
      policies: [policy([])],
      first: [
        {
          method: 'PUT',
          path: `/api/v1/feature-flags/${FLAG_ID}`,
          handler: () => {
            throw apiError(403, 'Production requires approval for flag changes. Nothing was changed.');
          },
        },
      ],
    });
    renderPage();
    await loaded();
    await setSlider(60);
    fireEvent.click(screen.getByTestId('save-flag'));
    const error = await screen.findByTestId('save-error');
    expect(error).toHaveTextContent('Production requires approval for flag changes. Nothing was changed.');
    expect(error).not.toHaveTextContent(now);
    expect(callsTo(POLICY_READ)).toBe(2);
  });

  it('says so after a refused switch too, and the switch goes back', async () => {
    install({
      policies: [policy([]), policy(['production'])],
      first: [
        {
          method: 'POST',
          path: `/api/v1/feature-flags/${FLAG_ID}/disable`,
          handler: () => {
            throw apiError(403, 'No.');
          },
        },
      ],
    });
    renderPage();
    await loaded();
    fireEvent.click(screen.getByRole('switch', { name: 'Turn checkout_v2 off' }));
    expect(await screen.findByTestId('flag-toggle-error')).toHaveTextContent(now);
    expect(screen.getByTestId('flag-status')).toHaveTextContent('On');
  });

  it('names the API’s reason for a refused delete, read from the policy, not the role sentence', async () => {
    install({
      policies: [policy([]), policy(['production', 'staging'])],
      first: [
        {
          method: 'DELETE',
          path: `/api/v1/feature-flags/${FLAG_ID}`,
          handler: () => {
            throw apiError(403, 'Refused.');
          },
        },
      ],
    });
    renderPage();
    await loaded();
    fireEvent.click(screen.getByTestId('flag-delete-button'));
    fireEvent.change(await screen.findByTestId('flag-delete-key-input'), { target: { value: 'checkout_v2' } });
    fireEvent.click(screen.getByTestId('flag-delete-confirm'));
    expect(await screen.findByTestId('flag-delete-error')).toHaveTextContent(
      flagLevelRefusalText(['production', 'staging']),
    );
    expect(screen.getByTestId('flag-delete-error')).not.toHaveTextContent('which the ADMIN and DEVELOPER roles have');
  });
});

describe('a policy that could not be read', () => {
  it('routes as before approvals, and still shows a held answer as held', async () => {
    install({ policies: [new Error('unreachable')] });
    renderPage('staging');
    await screen.findByTestId('flag-detail');
    await waitFor(() => expect(callsTo(POLICY_READ)).toBe(1));
    // Today's control and route: the Staging switch and Staging's PUT.
    fireEvent.click(screen.getByRole('switch', { name: 'Turn checkout_v2 off in Staging' }));
    await screen.findByText('Sent for approval. Staging is unchanged until an approver approves it.');
    expect(writes()).toEqual([`PUT /api/v1/feature-flags/${FLAG_ID}/environments/staging`]);
    expect(screen.getByTestId('flag-status')).toHaveTextContent('On');
    expect(screen.queryByTestId('flag-toggle-error')).not.toBeInTheDocument();
  });

  it('saves Production through the stable PUT, as before approvals', async () => {
    install({ policies: [new Error('unreachable')] });
    renderPage();
    await screen.findByTestId('flag-detail');
    await waitFor(() => expect(callsTo(POLICY_READ)).toBe(1));
    await setSlider(60);
    fireEvent.click(screen.getByTestId('save-flag'));
    await screen.findByTestId('save-success');
    expect(writes()).toEqual([STABLE_PUT]);
  });
});

describe('promoting into an environment that requires approval', () => {
  it('asks to request it, says it was sent for approval, and does not report it as promoted', async () => {
    install();
    mockRouter = makeRouter({ pathname: '/feature-flags/[id]', query: { id: FLAG_ID, env: 'staging' } });
    const onPromoted = jest.fn();
    render(
      <FlagEnvironmentProvider>
        <PromoteFlag flagId={FLAG_ID} flagKey="checkout_v2" source="staging" target="production" onPromoted={onPromoted} />
      </FlagEnvironmentProvider>,
    );
    await waitFor(() => expect(callsTo(POLICY_READ)).toBe(1));
    fireEvent.click(screen.getByTestId('promote-button'));
    fireEvent.click(await screen.findByTestId('promote-continue'));
    expect(screen.getByTestId('promote-confirm-warning')).toHaveTextContent(
      'Production requires approval. This sends the promotion for approval; Production is unchanged until an approver approves it.',
    );
    const confirm = screen.getByTestId('promote-confirm');
    expect(confirm).toHaveTextContent('Request promotion to Production');
    fireEvent.click(confirm);
    await waitFor(() => expect(screen.getByTestId('promote-result')).toHaveTextContent(SENT));
    expect(writes()).toEqual([`POST /api/v1/feature-flags/${FLAG_ID}/environments/production/promote`]);
    expect(onPromoted).not.toHaveBeenCalled();
    expect(screen.queryByTestId('promote-show')).not.toBeInTheDocument();
  });
});
