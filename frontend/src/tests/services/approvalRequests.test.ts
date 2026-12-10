/**
 * The approval routes (#2013) and how the flag service reads a held answer.
 *
 * `apiFetch` answers the body of any 2xx and never its status, so a held
 * change (202) is told apart from an applied one (200) by its body's
 * `approval_request`: that is pinned here for the environment PUT and for
 * promotion, along with the routes, methods and bodies the approval requests
 * use. Bodies are held to the OpenAPI snapshot.
 */
import { ApprovalRequestsService, ApprovalRequest } from '@/services/approvalRequests';
import { FeatureFlagsService, HeldForApprovalError, environmentChange } from '@/services/featureFlags';
import { shapeErrors } from '@/tests/helpers/openapiShape';

const mockFetch = jest.fn();
global.fetch = mockFetch;

const BASE = 'http://localhost:8000';
const ID = '9d0c8b7a-6f5e-4d3c-8b2a-190807060504';

beforeEach(() => {
  mockFetch.mockReset();
  localStorage.clear();
  process.env.NEXT_PUBLIC_API_URL = BASE;
});

afterAll(() => {
  delete process.env.NEXT_PUBLIC_API_URL;
});

function mockOk(data: unknown, status = 200) {
  mockFetch.mockResolvedValueOnce({ ok: true, status, json: () => Promise.resolve(data) } as Response);
}

function sent(index = 0): { url: string; method: string; body: unknown } {
  const [url, init] = mockFetch.mock.calls[index] as [string, RequestInit];
  return { url, method: init.method ?? 'GET', body: init.body === undefined ? undefined : JSON.parse(String(init.body)) };
}

/** An answer about one request: its summary, and the settings it sets and was made against. */
type RequestRead = ApprovalRequest & { changes: Record<string, unknown>; base: Record<string, unknown> };

function request(overrides: Partial<RequestRead> = {}): RequestRead {
  return {
    id: ID,
    feature_flag_id: '0b9e4c1a-2f3d-4e5f-8a9b-0c1d2e3f4a5b',
    flag_key: 'checkout_v2',
    environment: 'production',
    source_environment: null,
    summary: { is_active: null, rollout_percentage: { before: 25, after: 60 }, targeting_rules: null, split: null },
    changes: { rollout_percentage: 60 },
    base: { is_active: true, rollout_percentage: 25, targeting_rules: null, split: null },
    status: 'pending',
    requested_by: null,
    requested_by_email: null,
    requested_at: '2026-11-30T14:05:00',
    decided_by: null,
    decided_by_email: null,
    decided_at: null,
    decision_comment: null,
    can_approve: false,
    can_cancel: false,
    ...overrides,
  };
}

const SETTINGS = {
  environment: 'production',
  status: 'active',
  is_active: true,
  rollout_percentage: 25,
  targeting_rules: null,
  split: null,
  configured: true,
  updated_at: null,
};

describe('a held answer is told apart by its body', () => {
  it('reads a 202 body as held, and settings as applied', () => {
    expect(environmentChange({ approval_request: request() })).toEqual({ held: true, request: request() });
    expect(environmentChange(SETTINGS)).toEqual({ held: false, settings: SETTINGS });
  });

  it('answers the environment PUT as held, for Production too, sending only the fields given', async () => {
    mockOk({ approval_request: request() }, 202);
    const change = await FeatureFlagsService.changeInEnvironment('f1', 'production', { rollout_percentage: 60 });
    expect(change).toEqual({ held: true, request: request() });
    expect(sent()).toEqual({ url: `${BASE}/api/v1/feature-flags/f1/environments/production`, method: 'PUT', body: { rollout_percentage: 60 } });
    expect(shapeErrors('FlagEnvironmentUpdate', sent().body)).toEqual([]);
  });

  it('throws from updateInEnvironment on a held answer, so its callers never read it as settings', async () => {
    mockOk({ approval_request: request({ environment: 'staging' }) }, 202);
    await expect(FeatureFlagsService.updateInEnvironment('f1', 'staging', { is_active: true })).rejects.toBeInstanceOf(
      HeldForApprovalError,
    );
  });

  it('answers a promotion as held or applied', async () => {
    mockOk({ approval_request: request({ source_environment: 'staging' }) }, 202);
    expect((await FeatureFlagsService.promote('f1', 'production', 'staging')).held).toBe(true);
    expect(sent()).toEqual({
      url: `${BASE}/api/v1/feature-flags/f1/environments/production/promote`,
      method: 'POST',
      body: { from: 'staging' },
    });
    mockOk(SETTINGS);
    expect(await FeatureFlagsService.promote('f1', 'production', 'staging')).toEqual({ held: false, settings: SETTINGS });
  });

  it('reads the environments and their approval settings from GET /api/v1/environments', async () => {
    mockOk([]);
    await FeatureFlagsService.listEnvironments();
    expect(sent()).toEqual({ url: `${BASE}/api/v1/environments`, method: 'GET', body: undefined });
  });
});

describe('ApprovalRequestsService', () => {
  it('lists with only the filters given, never a page offset', async () => {
    mockOk({ items: [], total: 0, limit: 20 });
    await ApprovalRequestsService.list({ status: 'pending', feature_flag_id: 'f1', environment: 'production', limit: 1 });
    const url = new URL(sent().url);
    expect(url.pathname).toBe('/api/v1/approval-requests');
    expect(Object.fromEntries(url.searchParams)).toEqual({
      status: 'pending',
      feature_flag_id: 'f1',
      environment: 'production',
      limit: '1',
    });
    mockFetch.mockReset();
    mockOk({ items: [], total: 0, limit: 50 });
    await ApprovalRequestsService.list();
    expect(sent().url).toBe(`${BASE}/api/v1/approval-requests`);
  });

  it('approves with an empty decision, or a comment', async () => {
    mockOk(request({ status: 'applied' }));
    await ApprovalRequestsService.approve(ID);
    expect(sent()).toEqual({ url: `${BASE}/api/v1/approval-requests/${ID}/approve`, method: 'POST', body: {} });
    expect(shapeErrors('ApprovalDecision', sent().body)).toEqual([]);
    mockOk(request({ status: 'applied' }));
    await ApprovalRequestsService.approve(ID, 'Looks right.');
    expect(sent(1).body).toEqual({ comment: 'Looks right.' });
    expect(shapeErrors('ApprovalDecision', sent(1).body)).toEqual([]);
  });

  it('rejects with the reason, and cancels with no body', async () => {
    mockOk(request({ status: 'rejected' }));
    await ApprovalRequestsService.reject(ID, 'Not during the sale.');
    expect(sent()).toEqual({
      url: `${BASE}/api/v1/approval-requests/${ID}/reject`,
      method: 'POST',
      body: { comment: 'Not during the sale.' },
    });
    expect(shapeErrors('RejectionDecision', sent().body)).toEqual([]);
    mockOk(request({ status: 'cancelled' }));
    await ApprovalRequestsService.cancel(ID);
    expect(sent(1)).toEqual({ url: `${BASE}/api/v1/approval-requests/${ID}/cancel`, method: 'POST', body: undefined });
  });

  it('reads one request', async () => {
    mockOk(request());
    await ApprovalRequestsService.get(ID);
    expect(sent()).toEqual({ url: `${BASE}/api/v1/approval-requests/${ID}`, method: 'GET', body: undefined });
  });
});

describe('the shape check reads additionalProperties as the snapshot means it', () => {
  it('accepts any key where the schema allows any, and still refuses one where it does not', () => {
    // `changes` and `base` are `additionalProperties: true`.
    expect(shapeErrors('FlagApprovalRequestRead', request())).toEqual([]);
    expect(shapeErrors('FlagEnvironmentUpdate', { rollout_percentage: 60, name: 'x' })).toEqual([
      'FlagEnvironmentUpdate: "name" is not a property of the schema',
    ]);
  });
});
