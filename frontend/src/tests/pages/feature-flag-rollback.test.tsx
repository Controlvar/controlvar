/**
 * Roll back to 0% on a flag's page while Production requires approval.
 *
 * Where Production requires approval the switch can only file a request, and
 * the on and off routes refuse everyone. The emergency off is a superuser's
 * safety rollback, which is never held. Admin → Safety offers it only for a
 * flag in warning or critical, among the first 100 flags; the flag page
 * offers it for its own flag, whatever its health. These tests pin:
 *   - who sees it: a superuser, on the Production view, Production requiring
 *     approval, the flag on, no demo; nobody else, and a user who may change
 *     flags but is not a superuser gets a note instead;
 *   - what it sends: exactly one `POST .../rollback` with `percentage=0`, then
 *     the page reads the flag again;
 *   - what it says, as literal strings: the confirmation, the success (paused
 *     schedules only when the answer lists some), the server's message on
 *     `success: false`, "Rollback failed: ..." on a refusal or no answer, and
 *     the API client's own words, with the flag read again, when a timeout
 *     leaves the outcome unknown.
 * Every answer mocked here is held to the committed OpenAPI snapshot.
 */
import React from 'react';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import axe from 'axe-core';
import FeatureFlagDetailPage from '@/pages/feature-flags/[id]';
import { EnvironmentSwitcher } from '@/components/feature-flags/EnvironmentSwitcher';
import { FlagEnvironmentProvider } from '@/contexts/FlagEnvironmentContext';
import { ApiError, apiFetch, ApiFetchOptions } from '@/services/api';
import type { ApprovalRequest } from '@/services/approvalRequests';
import type { DemoMode } from '@/services/authConfig';
import { FeatureFlag } from '@/services/featureFlags';
import type { RollbackResponse } from '@/types/admin';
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

let mockDemo: DemoMode | null = null;
jest.mock('@/contexts/AuthConfigContext', () => ({
  ...jest.requireActual('@/contexts/AuthConfigContext'),
  useDemoMode: () => mockDemo,
}));

jest.mock('next/head', () => {
  const Head = ({ children }: { children: React.ReactNode }) => <>{children}</>;
  Head.displayName = 'MockHead';
  return Head;
});

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;

/** The newest of 208 flags: created after the 100 that Admin → Safety lists. */
const FLAG_ID = '7c6d5e4f-3a2b-4c1d-9e8f-a0b1c2d3e4f5';
const ME = 'a1a1a1a1-0000-4000-8000-000000000001';
const SCHEDULE_ID = '5e4d3c2b-1a09-4f8e-9d7c-6b5a49382716';
const ROLLBACK = `POST /api/v1/safety/feature-flags/${FLAG_ID}/rollback`;
const FLAG_READ = `GET /api/v1/feature-flags/${FLAG_ID}`;

// The words, as literal strings (never constant against constant).
const ROLL_BACK_NOTE =
  "To turn this flag off in an emergency, roll it back to 0%. A rollback needs no approval and is recorded in the flag's history.";
const ASK_A_SUPERUSER =
  'To turn this flag off in an emergency, ask a superuser to roll it back to 0% on this page. A rollback needs no approval.';
const EFFECT =
  "The flag will be turned off for every user, including users matched by a targeting rule. They get the flag's off value. Its global rollout percentage goes to 0%. Any active rollout schedule of the flag is paused. Once you confirm, the server answers off. An app that already has an answer can keep it, usually for up to 5 minutes, and longer on an open screen or an offline device.";
const TURN_ON =
  'To serve it again, request turning it on. Once that is approved, the flag comes back at 0%, so at first only users matched by a targeting rule are served.';
const PENDING_LINE = 'The change waiting for approval fails if it is approved after this rollback.';
const ROLLED_BACK = 'Launch banner is off: the server answers off now. An app that already has an answer can keep it, usually for up to 5 minutes, and longer on an open screen or an offline device. Turning the flag on again needs an approved request, and it comes back at 0%.';
const ONE_PAUSED = 'Its active rollout schedule is now paused.';
const TWO_PAUSED = 'Its 2 active rollout schedules are now paused.';
const PENDING_NOW = 'The change waiting for approval now fails if it is approved.';

function signIn(role: string, superuser: boolean) {
  mockAuth.mockReturnValue({
    status: 'authenticated',
    user: { id: ME, email: 'me@example.com', username: 'me', role, is_superuser: superuser },
  });
}

function flag(overrides: Partial<FeatureFlag> = {}): FeatureFlag {
  return {
    id: FLAG_ID,
    key: 'launch_banner',
    name: 'Launch banner',
    description: null,
    status: 'active',
    rollout_percentage: 40,
    rules: null,
    owner_id: null,
    created_at: '2026-12-20T10:00:00Z',
    updated_at: '2026-12-20T10:00:00Z',
    ...overrides,
  };
}

/** `GET /api/v1/environments`: each environment's approval setting. */
function policy(protectedEnvironments: string[]) {
  return [
    { key: 'production', name: 'Production', default: true },
    { key: 'staging', name: 'Staging', default: false },
    { key: 'development', name: 'Development', default: false },
  ].map((env) => ({ ...env, requires_approval: protectedEnvironments.includes(env.key), approver_role: 'ADMIN' }));
}

function pendingRequest(): ApprovalRequest {
  return {
    id: '9d0c8b7a-6f5e-4d3c-8b2a-190807060504',
    feature_flag_id: FLAG_ID,
    flag_key: 'launch_banner',
    environment: 'production',
    source_environment: null,
    summary: { is_active: null, rollout_percentage: { before: 40, after: 60 }, targeting_rules: null, split: null },
    status: 'pending',
    requested_by: ME,
    requested_by_email: 'me@example.com',
    requested_at: '2026-12-21T14:05:00',
    decided_by: null,
    decided_by_email: null,
    decided_at: null,
    decision_comment: null,
    can_approve: false,
    can_cancel: true,
  };
}

/** The rollback route's answer when it turned the flag off (`execute_rollback`). */
function rolledBack(paused: string[] = []): RollbackResponse {
  return {
    success: true,
    feature_flag_id: FLAG_ID,
    message: "Feature flag 'launch_banner' turned off and rolled back from 40% to 0%",
    trigger_type: 'manual',
    previous_percentage: 40,
    new_percentage: 0,
    rollback_record_id: '0f1e2d3c-4b5a-4968-8776-655443322110',
    timestamp: '2026-12-24T15:00:00',
    details: {
      reason: 'Manual rollback',
      trigger_value: null,
      threshold_value: null,
      metrics_data: null,
      deactivated: true,
      paused_schedules: paused,
    },
  };
}

/** Its answer when another actor turned the flag off first. */
function alreadyOff(): RollbackResponse {
  return {
    success: false,
    feature_flag_id: FLAG_ID,
    message: "Feature flag 'launch_banner' is already off; nothing to roll back",
    trigger_type: 'manual',
    previous_percentage: 40,
    new_percentage: 40,
    rollback_record_id: null,
    timestamp: '2026-12-24T15:00:00',
    details: null,
  };
}

interface Setup {
  flag?: FeatureFlag;
  policies?: unknown[];
  pending?: ApprovalRequest | null;
  /** What the rollback route does: answer, or throw. */
  rollback?: () => RollbackResponse | Promise<RollbackResponse>;
}

let served: FeatureFlag;

function install(o: Setup = {}) {
  served = o.flag ?? flag();
  const routes: Route[] = [
    { path: '/api/v1/environments', handler: () => o.policies ?? policy(['production']) },
    {
      path: '/api/v1/approval-requests',
      handler: () => ({ items: o.pending ? [o.pending] : [], total: o.pending ? 1 : 0, limit: 1 }),
    },
    { path: `/api/v1/feature-flags/${FLAG_ID}`, handler: () => served },
    {
      path: `/api/v1/feature-flags/${FLAG_ID}/environments/staging`,
      handler: () => ({
        environment: 'staging',
        status: 'active',
        is_active: true,
        rollout_percentage: 40,
        targeting_rules: null,
        split: null,
        configured: true,
        updated_at: '2026-12-20T10:00:00Z',
      }),
    },
    // The flag list holds the oldest 100 of 208 flags, and not this one. The
    // flag page never reads it: the control is on the flag's own page.
    {
      path: '/api/v1/feature-flags',
      handler: () => ({ items: [], total: 208, skip: 0, limit: 100 }),
    },
    {
      method: 'POST',
      path: `/api/v1/safety/feature-flags/${FLAG_ID}/rollback`,
      handler: async () => {
        const answer = await (o.rollback ?? (() => rolledBack()))();
        if (answer.success) served = { ...served, status: 'inactive', rollout_percentage: 0 };
        else served = { ...served, status: 'inactive' };
        return answer;
      },
    },
    { path: '/api/v1/rollout-schedules', handler: () => ({ items: [], total: 0, skip: 0, limit: 50 }) },
    {
      path: `/api/v1/safety/feature-flags/${FLAG_ID}/check`,
      handler: () => ({ feature_flag_id: FLAG_ID, is_healthy: true, metrics: [], last_checked: '2026-12-24T14:00:00Z' }),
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
const writes = () => calls().filter((c) => !c.startsWith('GET '));
const optionsOf = (signature: string) =>
  mockedApiFetch.mock.calls
    .filter(([p, opts]) => `${((opts as ApiFetchOptions | undefined)?.method ?? 'GET').toUpperCase()} ${String(p)}` === signature)
    .map(([, opts]) => opts as ApiFetchOptions);

function renderPage(env?: string) {
  mockRouter = makeRouter({ pathname: '/feature-flags/[id]', query: env ? { id: FLAG_ID, env } : { id: FLAG_ID } });
  return renderInAppRoot(
    <FlagEnvironmentProvider>
      <EnvironmentSwitcher />
      <FeatureFlagDetailPage />
    </FlagEnvironmentProvider>,
  );
}

const settle = () => act(() => new Promise<void>((resolve) => setTimeout(resolve, 0)));

async function loaded() {
  await screen.findByTestId('flag-detail');
  await waitFor(() => expect(calls()).toContain('GET /api/v1/environments'));
  await settle();
}

/** Open the confirmation from the page's button. */
async function openConfirm() {
  fireEvent.click(screen.getByRole('button', { name: 'Roll back to 0%' }));
  return screen.findByRole('dialog', { name: 'Confirm Rollback' });
}

/** Confirm, and wait for the answer to be shown. */
async function confirm(dialog: HTMLElement) {
  fireEvent.click(within(dialog).getByRole('button', { name: 'Confirm Rollback' }));
  await waitFor(() => expect(writes()).toEqual([ROLLBACK]));
  await settle();
}

beforeEach(() => {
  mockedApiFetch.mockReset();
  mockAuth.mockReset();
  localStorage.clear();
  mockDemo = null;
  signIn('ADMIN', true);
});

describe('the mocked answers are the API’s', () => {
  it('holds every rollback answer and listed request to the OpenAPI snapshot', () => {
    expect(shapeErrors('RollbackResponse', rolledBack())).toEqual([]);
    expect(shapeErrors('RollbackResponse', rolledBack([SCHEDULE_ID]))).toEqual([]);
    expect(shapeErrors('RollbackResponse', alreadyOff())).toEqual([]);
    expect(shapeErrors('FlagApprovalRequestList', { items: [pendingRequest()], total: 1, limit: 1 })).toEqual([]);
    for (const entry of policy(['production'])) expect(shapeErrors('FlagEnvironmentRead', entry)).toEqual([]);
  });

  it('the shape check sees a misnamed field (positive control)', () => {
    const misnamed = { ...rolledBack(), rolled_back_percentage: 0 } as unknown as RollbackResponse;
    expect(shapeErrors('RollbackResponse', misnamed)).not.toEqual([]);
  });
});

describe('who is offered Roll back to 0%', () => {
  it.each([
    ['ADMIN', false],
    ['DEVELOPER', false],
  ])('a %s who is not a superuser sees the note and no control', async (role, superuser) => {
    signIn(role, superuser);
    install();
    renderPage();
    await loaded();
    expect(screen.getByTestId('approval-emergency-off')).toHaveTextContent(ASK_A_SUPERUSER);
    expect(screen.queryByRole('button', { name: 'Roll back to 0%' })).not.toBeInTheDocument();
    expect(screen.queryByTestId('flag-rollback-button')).not.toBeInTheDocument();
    expect(screen.queryByTestId('flag-rollback-note')).not.toBeInTheDocument();
  });

  it('an ANALYST or VIEWER who is not a superuser sees neither', async () => {
    for (const role of ['ANALYST', 'VIEWER']) {
      signIn(role, false);
      install();
      const { unmount } = renderPage();
      await loaded();
      expect(screen.queryByTestId('flag-rollback-button')).not.toBeInTheDocument();
      expect(screen.queryByTestId('approval-emergency-off')).not.toBeInTheDocument();
      unmount();
    }
  });

  it('a superuser sees Roll back to 0%, described by its note, and not the note for others', async () => {
    install();
    renderPage();
    await loaded();
    const button = screen.getByRole('button', { name: 'Roll back to 0%' });
    expect(screen.getByTestId('flag-rollback-note')).toHaveTextContent(ROLL_BACK_NOTE);
    expect(button).toHaveAccessibleDescription(ROLL_BACK_NOTE);
    expect(screen.queryByTestId('approval-emergency-off')).not.toBeInTheDocument();
    // The switch still only files a request.
    expect(screen.getByTestId('flag-request-toggle')).toHaveTextContent('Request turning off');
  });

  it('the newest of 208 flags, past the 100 Admin → Safety lists, is offered it on its own page', async () => {
    install();
    renderPage();
    await loaded();
    expect(screen.getByRole('button', { name: 'Roll back to 0%' })).toBeInTheDocument();
    // Whatever the flag list holds: the page never asked for it.
    expect(calls()).not.toContain('GET /api/v1/feature-flags');
    const dialog = await openConfirm();
    await confirm(dialog);
    expect(writes()).toEqual([ROLLBACK]);
  });

  it('a superuser on the Staging view, with Production requiring approval, is offered nothing', async () => {
    for (const protectedEnvironments of [['production'], ['production', 'staging']]) {
      install({ policies: policy(protectedEnvironments) });
      const { unmount } = renderPage('staging');
      await loaded();
      // The page shows Staging: its settings were read, and its switch is Staging's.
      expect(calls()).toContain(`GET /api/v1/feature-flags/${FLAG_ID}/environments/staging`);
      expect(screen.getByTestId('flag-detail')).toBeInTheDocument();
      expect(screen.queryByTestId('flag-rollback-button')).not.toBeInTheDocument();
      expect(screen.queryByRole('button', { name: 'Roll back to 0%' })).not.toBeInTheDocument();
      unmount();
    }
  });

  it('nothing is offered while Production does not require approval: the switch turns it off', async () => {
    install({ policies: policy([]) });
    renderPage();
    await loaded();
    expect(screen.queryByTestId('flag-rollback-button')).not.toBeInTheDocument();
    expect(screen.queryByTestId('approval-emergency-off')).not.toBeInTheDocument();
    expect(screen.getByRole('switch')).toBeInTheDocument();
  });

  it('a DEVELOPER is not told to ask a superuser about a flag that is off or archived', async () => {
    signIn('DEVELOPER', false);
    for (const status of ['inactive', 'archived']) {
      install({ flag: flag({ status }) });
      const { unmount } = renderPage();
      await loaded();
      expect(screen.queryByTestId('approval-emergency-off')).not.toBeInTheDocument();
      expect(screen.queryByText(ASK_A_SUPERUSER)).not.toBeInTheDocument();
      expect(screen.queryByTestId('flag-rollback-button')).not.toBeInTheDocument();
      unmount();
    }
  });

  it('nothing is offered for a flag that is off or archived', async () => {
    for (const status of ['inactive', 'archived']) {
      install({ flag: flag({ status }) });
      const { unmount } = renderPage();
      await loaded();
      expect(screen.queryByTestId('flag-rollback-button')).not.toBeInTheDocument();
      unmount();
    }
  });

  it('nothing is offered in a read-only demo', async () => {
    mockDemo = { account: null };
    install();
    renderPage();
    await loaded();
    expect(screen.queryByTestId('flag-rollback-button')).not.toBeInTheDocument();
    expect(screen.queryByTestId('approval-emergency-off')).not.toBeInTheDocument();
  });
});

describe('Roll back to 0%', () => {
  it('asks first, in the words of what a rollback to 0% does, opening on Cancel', async () => {
    install();
    renderPage();
    await loaded();
    const dialog = await openConfirm();
    expect(dialog).toHaveTextContent('You are about to roll back flag Launch banner.');
    expect(within(dialog).getByTestId('flag-rollback-effect')).toHaveTextContent(EFFECT);
    expect(within(dialog).getByTestId('flag-rollback-turn-on')).toHaveTextContent(TURN_ON);
    // No request waits, so no line about one.
    expect(within(dialog).queryByTestId('flag-rollback-pending')).not.toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: 'Cancel' })).toHaveFocus();
    expect(writes()).toEqual([]);
  });

  it('Escape and Cancel close it and send nothing', async () => {
    install();
    renderPage();
    await loaded();
    let dialog = await openConfirm();
    fireEvent.keyDown(document, { key: 'Escape' });
    await waitFor(() => expect(dialog).not.toBeInTheDocument());
    dialog = await openConfirm();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(dialog).not.toBeInTheDocument());
    expect(writes()).toEqual([]);
    expect(screen.getByRole('button', { name: 'Roll back to 0%' })).toHaveFocus();
  });

  it('sends exactly one POST with percentage=0, then reads the flag again, which reads Off', async () => {
    install();
    renderPage();
    await loaded();
    const dialog = await openConfirm();
    fireEvent.change(within(dialog).getByLabelText('Reason (optional)'), { target: { value: 'wrong copy live' } });
    const before = calls().length;
    // A double click sends one rollback.
    const confirmButton = within(dialog).getByRole('button', { name: 'Confirm Rollback' });
    fireEvent.click(confirmButton);
    fireEvent.click(confirmButton);
    await waitFor(() => expect(within(dialog).getByTestId('flag-rollback-success')).toBeInTheDocument());
    await settle();

    expect(writes()).toEqual([ROLLBACK]);
    expect(optionsOf(ROLLBACK)).toEqual([{ method: 'POST', query: { percentage: 0, reason: 'wrong copy live' } }]);
    const after = calls().slice(before);
    // The POST first, then the flag read again.
    expect(after.indexOf(ROLLBACK)).toBe(0);
    expect(after.indexOf(FLAG_READ)).toBeGreaterThan(0);
    expect(screen.getByTestId('flag-status')).toHaveTextContent('Off');
    expect(screen.getByTestId('flag-request-toggle')).toHaveTextContent('Request turning on');
    expect(screen.queryByTestId('flag-rollback-button')).not.toBeInTheDocument();

    const success = within(dialog).getByTestId('flag-rollback-success');
    expect(success).toHaveAttribute('role', 'status');
    // No schedule in details.paused_schedules: the success says none was paused.
    expect(success.textContent).toBe(ROLLED_BACK);
    expect(within(dialog).getByRole('button', { name: 'Close' })).toHaveFocus();
  });

  it('names a paused schedule only when the answer lists one (#2615)', async () => {
    for (const [paused, sentence] of [
      [[SCHEDULE_ID], ONE_PAUSED],
      [[SCHEDULE_ID, '6f5e4d3c-2b1a-4098-8e7d-6c5b4a392817'], TWO_PAUSED],
    ] as const) {
      mockedApiFetch.mockReset();
      install({ rollback: () => rolledBack([...paused]) });
      const { unmount } = renderPage();
      await loaded();
      const dialog = await openConfirm();
      await confirm(dialog);
      expect(within(dialog).getByTestId('flag-rollback-success').textContent).toBe(`${ROLLED_BACK} ${sentence}`);
      unmount();
    }
  });

  it('with a request waiting, says that approving it then fails, before and after', async () => {
    install({ pending: pendingRequest() });
    renderPage();
    await loaded();
    await screen.findByTestId('approval-pending');
    const dialog = await openConfirm();
    expect(within(dialog).getByTestId('flag-rollback-pending')).toHaveTextContent(PENDING_LINE);
    await confirm(dialog);
    expect(within(dialog).getByTestId('flag-rollback-success').textContent).toBe(`${ROLLED_BACK} ${PENDING_NOW}`);
    // The request is read again, and still waits.
    expect(calls().filter((c) => c === 'GET /api/v1/approval-requests').length).toBeGreaterThan(1);
    expect(screen.getByTestId('approval-pending')).toBeInTheDocument();
  });

  it('success: false shows the server’s own message as an alert, and the page reads the flag again', async () => {
    install({ rollback: () => alreadyOff() });
    renderPage();
    await loaded();
    const dialog = await openConfirm();
    const reads = calls().filter((c) => c === FLAG_READ).length;
    await confirm(dialog);
    const alert = within(dialog).getByRole('alert');
    expect(alert).toHaveTextContent("Feature flag 'launch_banner' is already off; nothing to roll back");
    expect(alert.textContent).toBe("Feature flag 'launch_banner' is already off; nothing to roll back");
    expect(within(dialog).queryByTestId('flag-rollback-success')).not.toBeInTheDocument();
    await waitFor(() => expect(calls().filter((c) => c === FLAG_READ).length).toBe(reads + 1));
    expect(screen.getByTestId('flag-status')).toHaveTextContent('Off');
  });

  it('a 403 shows "Rollback failed: ..." and claims nothing: the flag is not read again and still reads On', async () => {
    install({
      rollback: () => {
        throw apiError(403, 'The user does not have enough privileges');
      },
    });
    renderPage();
    await loaded();
    const dialog = await openConfirm();
    const reads = calls().filter((c) => c === FLAG_READ).length;
    await confirm(dialog);
    expect(within(dialog).getByRole('alert').textContent).toBe(
      'Rollback failed: The user does not have enough privileges',
    );
    expect(within(dialog).queryByTestId('flag-rollback-success')).not.toBeInTheDocument();
    expect(calls().filter((c) => c === FLAG_READ).length).toBe(reads);
    expect(screen.getByTestId('flag-status')).toHaveTextContent('On');
    // It can be tried again.
    expect(within(dialog).getByRole('button', { name: 'Confirm Rollback' })).toBeInTheDocument();
  });

  it('no answer (the network) shows "Rollback failed: ..." and claims nothing', async () => {
    install({
      rollback: () => {
        throw new ApiError({ status: 0, detail: 'The server could not be reached.' });
      },
    });
    renderPage();
    await loaded();
    const dialog = await openConfirm();
    await confirm(dialog);
    expect(within(dialog).getByRole('alert').textContent).toBe('Rollback failed: The server could not be reached.');
    expect(screen.getByTestId('flag-status')).toHaveTextContent('On');
  });

  it('a timeout with the outcome unknown says so without "Rollback failed", and the page reads the flag again', async () => {
    const unknown =
      'The API did not answer within 30 seconds, and the request may or may not have been carried out. ' +
      'Reload the page and check before you try again.';
    install({
      rollback: () => {
        // The server applied it; the answer never arrived.
        served = { ...served, status: 'inactive', rollout_percentage: 0 };
        throw new ApiError({ status: 0, detail: unknown, message: unknown, timedOut: true, outcomeUnknown: true });
      },
    });
    renderPage();
    await loaded();
    const dialog = await openConfirm();
    const reads = calls().filter((c) => c === FLAG_READ).length;
    await confirm(dialog);
    expect(within(dialog).getByRole('alert').textContent).toBe(unknown);
    expect(within(dialog).queryByTestId('flag-rollback-success')).not.toBeInTheDocument();
    // Read again, so the page shows what the server holds: here, Off.
    await waitFor(() => expect(calls().filter((c) => c === FLAG_READ).length).toBe(reads + 1));
    expect(screen.getByTestId('flag-status')).toHaveTextContent('Off');
    expect(writes()).toEqual([ROLLBACK]);
  });

  it('after a rollback, Close lands focus on Request turning on, the button having gone', async () => {
    install();
    renderPage();
    await loaded();
    const dialog = await openConfirm();
    await confirm(dialog);
    await waitFor(() => expect(screen.queryByTestId('flag-rollback-button')).not.toBeInTheDocument());
    fireEvent.click(within(dialog).getByRole('button', { name: 'Close' }));
    await waitFor(() => expect(dialog).not.toBeInTheDocument());
    expect(screen.getByTestId('flag-request-toggle')).toHaveFocus();
  });

  it('has no axe violations with the control and with the dialog open (colour contrast is not computable in jsdom)', async () => {
    install({ pending: pendingRequest() });
    const { container } = renderPage();
    await loaded();
    await screen.findByTestId('approval-pending');
    const rules = { rules: { 'color-contrast': { enabled: false } } };
    expect((await axe.run(container, rules)).violations.map((v) => v.id)).toStrictEqual([]);
    const dialog = await openConfirm();
    expect((await axe.run(dialog, rules)).violations.map((v) => v.id)).toStrictEqual([]);
  });
});
