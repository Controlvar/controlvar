/**
 * The flag list where an environment requires approval (#2013).
 *
 * In such an environment a row has no switch: it says "Approval required" and
 * links to the flag's page, where a change is requested. While any environment
 * requires approval the list links to the requests, with the API's count of
 * those pending. A Staging switch whose answer is held (the policy changed
 * since it was read) is said to be sent for approval and the row goes back.
 */
import React from 'react';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import axe from 'axe-core';
import FeatureFlagsPage from '@/pages/feature-flags/index';
import { EnvironmentSwitcher } from '@/components/feature-flags/EnvironmentSwitcher';
import { FlagEnvironmentProvider } from '@/contexts/FlagEnvironmentContext';
import { ApiError, apiFetch, ApiFetchOptions } from '@/services/api';
import demoRefusal from '@/tests/fixtures/demo-read-only-refusal.json';
import type { ApprovalRequest } from '@/services/approvalRequests';
import { FeatureFlagListItem, FlagEnvironmentSettings } from '@/services/featureFlags';
import { PRODUCTION_APPROVAL_BANNER } from '@/utils/flagApprovals';
import { PRODUCTION_BANNER } from '@/utils/flagEnvironments';
import { renderInAppRoot } from '@/tests/helpers/renderInAppRoot';
import { apiError, makeRouter, routedApi, Route } from './helpers/apiMock';

jest.mock('@/services/api', () => ({
  ...jest.requireActual('@/services/api'),
  apiFetch: jest.fn(),
}));

let mockRouter = makeRouter({ pathname: '/feature-flags', asPath: '/feature-flags' });
jest.mock('next/router', () => ({ useRouter: () => mockRouter }));

const mockAuth = jest.fn();
jest.mock('@/contexts/AuthContext', () => ({ useOptionalAuth: () => mockAuth() }));

jest.mock('next/head', () => {
  const Head = ({ children }: { children: React.ReactNode }) => <>{children}</>;
  Head.displayName = 'MockHead';
  return Head;
});

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;

function item(id: string, key: string): FeatureFlagListItem {
  return {
    id,
    key,
    name: key,
    is_active: true,
    status: 'active',
    rollout_percentage: 100,
    targeting_rules: null,
    owner_id: null,
    created_at: '2026-09-01T10:00:00Z',
    updated_at: '2026-09-05T10:00:00Z',
  };
}

const FLAGS = [item('f1', 'checkout_v2'), item('f2', 'dark_mode')];

function setting(environment: string, overrides: Partial<FlagEnvironmentSettings> = {}): FlagEnvironmentSettings {
  return {
    environment,
    status: 'inactive',
    is_active: false,
    rollout_percentage: 0,
    targeting_rules: null,
    split: null,
    configured: false,
    updated_at: null,
    ...overrides,
  };
}

function policy(protectedEnvironments: string[]) {
  return ['production', 'staging', 'development'].map((key) => ({
    key,
    name: key[0].toUpperCase() + key.slice(1),
    default: key === 'production',
    requires_approval: protectedEnvironments.includes(key),
    approver_role: 'ADMIN',
  }));
}

/** A 202: the request it filed, whole (its summary and its settings). */
function held(environment: string): {
  approval_request: ApprovalRequest & { changes: Record<string, unknown>; base: Record<string, unknown> };
} {
  return {
    approval_request: {
      id: '9d0c8b7a-6f5e-4d3c-8b2a-190807060504',
      feature_flag_id: 'f2',
      flag_key: 'dark_mode',
      environment,
      source_environment: null,
      summary: { is_active: { before: false, after: true }, rollout_percentage: null, targeting_rules: null, split: null },
      changes: { is_active: true },
      base: { is_active: false, rollout_percentage: 0, targeting_rules: null, split: null },
      status: 'pending',
      requested_by: 'u1',
      requested_by_email: 'u1@example.com',
      requested_at: '2026-11-30T14:05:00',
      decided_by: null,
      decided_by_email: null,
      decided_at: null,
      decision_comment: null,
      can_approve: false,
      can_cancel: true,
    },
  };
}

function install(protectedEnvironments: string[], pending = 3, first: Route[] = []) {
  mockedApiFetch.mockImplementation(
    routedApi([
      ...first,
      { path: '/api/v1/environments', handler: () => policy(protectedEnvironments) },
      { path: '/api/v1/approval-requests', handler: () => ({ items: [], total: pending, limit: 1 }) },
      { path: '/api/v1/feature-flags', handler: () => ({ items: FLAGS, total: FLAGS.length, skip: 0, limit: 100 }) },
      {
        path: /^\/api\/v1\/environments\/(staging|development)\/feature-flag-settings$/,
        handler: (p, opts) => {
          const env = p.split('/')[4];
          const ids = (opts.query?.flag_id as string[]) ?? [];
          return { environment: env, settings: Object.fromEntries(ids.map((id) => [id, setting(env)])) };
        },
      },
      {
        method: 'PUT',
        path: /^\/api\/v1\/feature-flags\/[^/]+\/environments\/(staging|development)$/,
        handler: (p) => held(p.split('/')[6]),
      },
    ]) as unknown as typeof apiFetch,
  );
}

function calls(): string[] {
  return mockedApiFetch.mock.calls.map(([p, opts]) => {
    const method = ((opts as ApiFetchOptions | undefined)?.method ?? 'GET').toUpperCase();
    return `${method} ${String(p).split('?')[0]}`;
  });
}

function renderList(env?: string) {
  mockRouter = makeRouter({
    pathname: '/feature-flags',
    asPath: env ? `/feature-flags?env=${env}` : '/feature-flags',
    query: env ? { env } : {},
  });
  return renderInAppRoot(
    <FlagEnvironmentProvider>
      <EnvironmentSwitcher />
      <FeatureFlagsPage />
    </FlagEnvironmentProvider>,
  );
}

const row = (key: string) => screen.getAllByTestId('flag-row').find((r) => r.getAttribute('data-flag-key') === key)!;

beforeEach(() => {
  mockedApiFetch.mockReset();
  mockAuth.mockReset();
  localStorage.clear();
  mockAuth.mockReturnValue({
    status: 'authenticated',
    user: { id: 'u1', email: 'u1@example.com', username: 'u1', role: 'ADMIN', is_superuser: false },
  });
});

it('in Production that requires approval: no switches, each row links to its page, and the list links the requests', async () => {
  install(['production']);
  renderList();
  await screen.findByTestId('flags-table');
  const link = await screen.findByRole('link', { name: 'Approval requests (3 pending)' });
  expect(link).toHaveAttribute('href', '/feature-flags/approvals');
  expect(screen.getByTestId('production-banner')).toHaveTextContent(PRODUCTION_APPROVAL_BANNER);
  expect(screen.queryAllByRole('switch')).toEqual([]);
  const marker = within(row('checkout_v2')).getByRole('link', { name: 'Approval required: open checkout_v2' });
  expect(marker).toHaveTextContent('Approval required');
  expect(marker).toHaveAttribute('href', '/feature-flags/f1?env=production');
  expect(calls().filter((c) => !c.startsWith('GET '))).toEqual([]);
  // The count comes from `total`: the list asks for one request, never the page of them.
  const countReads = mockedApiFetch.mock.calls
    .filter(([p]) => String(p) === '/api/v1/approval-requests')
    .map(([, opts]) => (opts as ApiFetchOptions).query);
  expect(countReads).toEqual([{ status: undefined, environment: undefined, feature_flag_id: undefined, limit: 1 }]);
});

it('in Production while only Staging requires approval: the switches as before, and the link to the requests', async () => {
  install(['staging'], 0);
  renderList();
  await screen.findByTestId('flags-table');
  expect(await screen.findByRole('link', { name: 'Approval requests (0 pending)' })).toBeInTheDocument();
  expect(screen.getByTestId('production-banner')).toHaveTextContent(PRODUCTION_BANNER);
  expect(within(row('checkout_v2')).getByRole('switch', { name: 'Turn checkout_v2 off' })).toBeInTheDocument();
});

it('with nothing requiring approval: no link, no count read, and the switches as before', async () => {
  install([]);
  renderList();
  await screen.findByTestId('flags-table');
  await waitFor(() => expect(calls()).toContain('GET /api/v1/environments'));
  expect(screen.queryByTestId('approval-requests-link')).not.toBeInTheDocument();
  expect(calls()).not.toContain('GET /api/v1/approval-requests');
  expect(within(row('dark_mode')).getByRole('switch', { name: 'Turn dark_mode off' })).toBeInTheDocument();
});

it('says a held Staging switch was sent for approval, and the row goes back', async () => {
  // The policy read says nothing is protected; the API holds the change anyway.
  install([]);
  renderList('staging');
  await screen.findByTestId('flags-table');
  fireEvent.click(within(row('dark_mode')).getByRole('switch', { name: 'Turn dark_mode on in Staging' }));
  await waitFor(() =>
    expect(screen.getByTestId('flags-approval-status')).toHaveTextContent(
      'Sent for approval. Staging is unchanged until an approver approves it.',
    ),
  );
  expect(screen.getByTestId('flags-approval-status')).toHaveAttribute('role', 'status');
  expect(within(row('dark_mode')).getByTestId('flag-status-pill')).toHaveTextContent('Off');
  expect(screen.queryByTestId('flag-toggle-error')).not.toBeInTheDocument();
});

it('reads the policy again when a Production switch is refused, and says why from that read', async () => {
  const answers = [policy([]), policy(['production'])];
  install([], 0, [
    { path: '/api/v1/environments', handler: () => (answers.length > 1 ? answers.shift() : answers[0]) },
    {
      method: 'POST',
      path: /^\/api\/v1\/feature-flags\/[^/]+\/(enable|disable)$/,
      handler: () => {
        throw apiError(403, 'Refused, in words the list has never seen.');
      },
    },
  ]);
  renderList();
  await screen.findByTestId('flags-table');
  fireEvent.click(within(row('dark_mode')).getByRole('switch', { name: 'Turn dark_mode off' }));
  await waitFor(() =>
    expect(screen.getByTestId('flag-toggle-error-f2')).toHaveTextContent(
      'Production now requires approval. Nothing was saved; use Request change.',
    ),
  );
  expect(calls().filter((c) => c === 'GET /api/v1/environments')).toHaveLength(2);
  expect(within(row('dark_mode')).getByTestId('flag-status-pill')).toHaveTextContent('On');
  expect(within(row('dark_mode')).getByRole('link', { name: 'Approval required: open dark_mode' })).toBeInTheDocument();
});

it("says a read-only demo's refusal in the API's words, and reads no policy for it", async () => {
  install([], 0, [
    {
      method: 'POST',
      path: /^\/api\/v1\/feature-flags\/[^/]+\/(enable|disable)$/,
      handler: () => {
        throw new ApiError({ status: 403, detail: demoRefusal.body.detail });
      },
    },
  ]);
  renderList();
  await screen.findByTestId('flags-table');
  fireEvent.click(within(row('dark_mode')).getByRole('switch', { name: 'Turn dark_mode off' }));
  await waitFor(() => expect(screen.getByTestId('flag-toggle-error-f2')).toHaveTextContent(demoRefusal.body.detail.message));
  expect(calls().filter((c) => c === 'GET /api/v1/environments')).toHaveLength(1);
});

it('has no axe violations where approval is required (colour contrast is not computable in jsdom)', async () => {
  install(['production']);
  const { container } = renderList();
  await screen.findByTestId('flags-table');
  await screen.findByRole('link', { name: 'Approval requests (3 pending)' });
  const result = await axe.run(container, { rules: { 'color-contrast': { enabled: false } } });
  expect(result.violations.map((v) => v.id)).toStrictEqual([]);
});
