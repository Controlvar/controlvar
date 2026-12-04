/**
 * A flag's safety configuration on its page: in the safety section, in
 * Production only, a superuser's to save and everyone else's to read.
 */
import React from 'react';
import { fireEvent, screen, within } from '@testing-library/react';
import FeatureFlagDetailPage from '@/pages/feature-flags/[id]';
import { apiFetch } from '@/services/api';
import { renderInAppRoot } from '@/tests/helpers/renderInAppRoot';
import { makeRouter, routedApi, Route } from './helpers/apiMock';

jest.mock('@/services/api', () => ({
  ...jest.requireActual('@/services/api'),
  apiFetch: jest.fn(),
}));

const mockRouter = makeRouter({ pathname: '/feature-flags/[id]', query: { id: 'flag-1' } });
jest.mock('next/router', () => ({ useRouter: () => mockRouter }));

const mockAuth = jest.fn();
jest.mock('@/contexts/AuthContext', () => ({ useOptionalAuth: () => mockAuth() }));

jest.mock('next/head', () => {
  const Head = ({ children }: { children: React.ReactNode }) => <>{children}</>;
  Head.displayName = 'MockHead';
  return Head;
});

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;

function signIn(role: string, is_superuser: boolean) {
  mockAuth.mockReturnValue({
    status: 'authenticated',
    user: { id: 'u1', email: 'u@example.com', username: 'u', role, is_superuser },
  });
}

const STORED = {
  id: 'cfg-1',
  feature_flag_id: 'flag-1',
  enabled: true,
  metrics: { error_rate: { warning_threshold: 0.02, critical_threshold: 0.05, comparison_type: 'greater_than' } },
  rollback_percentage: 10,
  created_at: '2026-11-01T00:00:00Z',
  updated_at: '2026-11-01T00:00:00Z',
};

const routes = (): Route[] => [
  {
    path: '/api/v1/feature-flags/flag-1',
    handler: () => ({
      id: 'flag-1', key: 'checkout_v2', name: 'Checkout v2', description: '', status: 'active',
      rollout_percentage: 25, rules: null, owner_id: 'user-1',
      created_at: '2026-09-01T10:00:00Z', updated_at: '2026-09-05T10:00:00Z',
    }),
  },
  { path: '/api/v1/rollout-schedules', handler: () => ({ items: [], total: 0, skip: 0, limit: 50 }) },
  {
    path: '/api/v1/safety/feature-flags/flag-1/check',
    handler: () => ({ feature_flag_id: 'flag-1', is_healthy: true, metrics: [], last_checked: '2026-11-01T00:00:00Z' }),
  },
  { path: '/api/v1/safety/feature-flags/flag-1/config', handler: () => STORED },
  {
    method: 'POST',
    path: '/api/v1/safety/feature-flags/flag-1/config',
    handler: (_p, opts) => ({ ...STORED, ...(opts.json as object) }),
  },
];

beforeEach(() => {
  mockedApiFetch.mockReset();
  mockAuth.mockReset();
  mockedApiFetch.mockImplementation(routedApi(routes()) as unknown as typeof apiFetch);
});

describe('a flag page: the safety configuration', () => {
  it('a superuser saves it from the safety section in Production', async () => {
    signIn('ADMIN', true);
    renderInAppRoot(<FeatureFlagDetailPage />);
    const section = await screen.findByTestId('safety-section');
    const editor = await within(section).findByTestId('safety-config-editor');
    expect(await within(editor).findByTestId('safety-config-save')).toBeInTheDocument();

    fireEvent.change(screen.getByTestId('safety-config-rollback'), { target: { value: '25' } });
    fireEvent.click(screen.getByTestId('safety-config-save'));
    await screen.findByText('Saved.');
    const post = mockedApiFetch.mock.calls.find(([, o]) => (o as { method?: string } | undefined)?.method === 'POST');
    expect((post![1] as { json: unknown }).json).toEqual({ rollback_percentage: 25 });
  });

  it('a viewer reads it, without a save', async () => {
    signIn('VIEWER', false);
    renderInAppRoot(<FeatureFlagDetailPage />);
    expect(await screen.findByTestId('safety-config-read-only')).toBeInTheDocument();
    expect(screen.queryByTestId('safety-config-save')).not.toBeInTheDocument();
  });
});
