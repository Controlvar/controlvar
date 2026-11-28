/**
 * /admin/users end to end in jsdom: the real page, guard, table, dialog,
 * AdminService and apiFetch, with only `fetch` mocked. What the dialog puts on
 * the wire is checked against the PATCH operation in the committed stable
 * OpenAPI snapshot, which the backend smoke suite keeps equal to the API.
 */
import fs from 'fs';
import path from 'path';
import React from 'react';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import UsersPage, { UserManagementPage } from '@/pages/admin/users';
// The edit dialog makes `#__next` inert and portals beside it, so the page is
// mounted the way Next mounts it (#369).
import { APP_ROOT_ID, renderInAppRoot as render } from '@/tests/helpers/renderInAppRoot';
import { watchLiveRegions } from '@/tests/helpers/watchLiveRegions';
import { AuthProvider } from '@/contexts/AuthContext';
import { AuthConfigProvider, __resetAuthConfigCache } from '@/contexts/AuthConfigContext';
import {
  DETAILS_SAVED,
  EMAIL_REFUSED,
  EMAIL_TAKEN,
  FORBIDDEN_MESSAGE,
  NOT_FOUND_MESSAGE,
  OWN_PASSWORD_NOTE,
  PASSWORDS_IN_COGNITO,
  PASSWORD_MISMATCH,
  PASSWORD_REFUSED,
  SAVING_NOTE,
  SUPERUSER_FROM_COGNITO,
  USERNAME_TAKEN,
  superuserQuestion,
} from '@/components/admin/users/EditUserModal';
import { TOKEN_STORAGE_KEY, serverErrorMessage, unreachableMessage } from '@/services/api';
import type { AdminUser, UserRole } from '@/types/admin';
import { shapeErrors } from '../helpers/openapiShape';

jest.mock('next/router', () => ({
  useRouter: () => ({
    push: jest.fn(),
    replace: jest.fn(),
    pathname: '/admin/users',
    asPath: '/admin/users',
    query: {},
    isReady: true,
  }),
}));

jest.mock('next/link', () => {
  const MockLink = ({ children, href, ...rest }: { children: React.ReactNode; href: string }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  );
  MockLink.displayName = 'MockLink';
  return MockLink;
});

jest.mock('@/components/admin/AdminLayout', () => ({
  AdminLayout: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
}));

const REPO_ROOT = path.resolve(__dirname, '..', '..', '..', '..');
const STABLE_SNAPSHOT = path.join(REPO_ROOT, 'docs', 'api', 'openapi-v1.stable.json');
const USER_PATH = '/api/v1/admin/users/{user_id}';

// ---------------------------------------------------------------------------
// The contract: the request body schema of the operation the dialog called
// ---------------------------------------------------------------------------

type Schema = Record<string, unknown>;

function loadOperation(method: string): Schema | undefined {
  const spec = JSON.parse(fs.readFileSync(STABLE_SNAPSHOT, 'utf8'));
  const item = spec.paths?.[USER_PATH] as Record<string, Schema> | undefined;
  const op = item?.[method.toLowerCase()];
  if (!op) return undefined;
  const ref = (op.requestBody as Schema | undefined)?.content as Record<string, Schema> | undefined;
  const schemaRef = (ref?.['application/json']?.schema as Schema | undefined)?.$ref as string | undefined;
  const schema = schemaRef
    ? spec.components.schemas[schemaRef.replace('#/components/schemas/', '')]
    : undefined;
  return { ...op, bodySchema: schema };
}

/** Every way `body` breaks `schema`, as readable strings; `[]` when it conforms. */
function contractProblems(body: Record<string, unknown>, schema: Schema | undefined): string[] {
  if (!schema) return ['no request body schema'];
  const problems: string[] = [];
  const properties = (schema.properties ?? {}) as Record<string, Schema>;
  if (schema.additionalProperties !== false) problems.push('additionalProperties is not false');
  for (const key of (schema.required ?? []) as string[]) {
    if (!(key in body)) problems.push(`missing required: ${key}`);
  }
  for (const [name, prop] of Object.entries(properties)) {
    const anyOf = (prop.anyOf ?? []) as Schema[];
    const types = Array.isArray(prop.type) ? prop.type : [prop.type];
    if (types.includes('null') || anyOf.some((branch) => branch.type === 'null')) {
      problems.push(`${name} has a null branch`);
    }
  }
  for (const [key, value] of Object.entries(body)) {
    const prop = properties[key];
    if (!prop) {
      problems.push(`${key} not in properties`);
      continue;
    }
    if (prop.type === 'boolean' && typeof value !== 'boolean') problems.push(`${key} is not a boolean`);
    if (prop.type === 'string' && typeof value !== 'string') problems.push(`${key} is not a string`);
    if (Array.isArray(prop.enum) && !prop.enum.includes(value)) problems.push(`${key} ${String(value)} not in enum`);
  }
  return problems;
}

// ---------------------------------------------------------------------------
// fetch, routed
// ---------------------------------------------------------------------------

interface FakeResponse {
  status: number;
  body?: unknown;
  /** Send `body` as plain text, not JSON. */
  text?: string;
  headers?: Record<string, string>;
}

function respond({ status, body, text, headers = {} }: FakeResponse): Response {
  const payload = text ?? (body === undefined ? '' : JSON.stringify(body));
  const all: Record<string, string> = {
    'content-type': text !== undefined ? 'text/plain' : 'application/json',
    ...headers,
  };
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: '',
    headers: { get: (name: string) => all[name.toLowerCase()] ?? null },
    json: () => Promise.resolve(JSON.parse(payload)),
    text: () => Promise.resolve(payload),
  } as unknown as Response;
}

interface Captured {
  method: string;
  url: string;
  body: Record<string, unknown>;
}

const ME = {
  id: 'me-1',
  username: 'carol',
  email: 'carol@example.com',
  full_name: null,
  // A superuser whose role is not ADMIN: the guard must let them in.
  role: 'DEVELOPER' as UserRole,
  is_superuser: true,
  is_active: true,
  auth_provider: 'local',
};

let users: AdminUser[];
let patchResponse: FakeResponse | 'network';
/** What `PUT /api/v1/admin/users/{id}` answers (#2279); a 200 saves the body. */
let putResponse: FakeResponse | 'network';
let captured: Captured[];
let listUrls: string[];
/** The ids `DELETE /api/v1/admin/users/{id}/2fa` was sent for. */
let resets: string[];
/** Every `GET /api/v1/api-keys` the page sent, as the full URL. */
let keyUrls: string[];

/**
 * What `GET /api/v1/api-keys` holds: bob's key and carol's. The route answers
 * only the caller's own keys unless `all=true` is sent, as the real one does.
 */
const KEY_ROWS = [
  {
    id: 'k-bob',
    name: 'Checkout server',
    description: null,
    scopes: ['sdk:ruleset'],
    is_active: true,
    user_id: 'u-2',
    created_at: '2026-10-01T00:00:00',
    expires_at: null,
    last_used_at: '2026-11-18T10:00:00',
  },
  {
    id: 'k-carol',
    name: 'Carol personal key',
    description: null,
    scopes: [],
    is_active: true,
    user_id: 'me-1',
    created_at: '2026-10-02T00:00:00',
    expires_at: null,
    last_used_at: null,
  },
];
const mockFetch = jest.fn();

function makeUsers(): AdminUser[] {
  return [
    { id: 'me-1', username: 'carol', email: 'carol@example.com', role: 'DEVELOPER', is_active: true, is_superuser: true, created_at: '2024-01-01T00:00:00Z' },
    { id: 'u-2', username: 'bob', email: 'bob@example.com', role: 'VIEWER', is_active: true, is_superuser: false, created_at: '2024-01-02T00:00:00Z' },
  ];
}

function route(url: string, init: RequestInit = {}): Promise<Response> {
  const method = (init.method ?? 'GET').toString();
  const { pathname } = new URL(url, 'http://localhost');
  if (pathname === '/api/v1/auth/me') return Promise.resolve(respond({ status: 200, body: ME }));
  if (pathname === '/api/v1/admin/users' && method === 'GET') {
    listUrls.push(url);
    return Promise.resolve(
      respond({ status: 200, body: { items: users, total: users.length, skip: 0, limit: 50 } }),
    );
  }
  if (pathname === '/api/v1/api-keys' && method === 'GET') {
    keyUrls.push(url);
    const all = new URL(url, 'http://localhost').searchParams.get('all') === 'true';
    return Promise.resolve(
      respond({ status: 200, body: all ? KEY_ROWS : KEY_ROWS.filter((k) => k.user_id === ME.id) }),
    );
  }
  const reset = /^\/api\/v1\/admin\/users\/([^/]+)\/2fa$/.exec(pathname);
  if (reset && method === 'DELETE') {
    resets.push(reset[1]);
    users = users.map((u) => (u.id === reset[1] ? { ...u, totp_enabled: false } : u));
    return Promise.resolve(respond({ status: 204 }));
  }
  const match = /^\/api\/v1\/admin\/users\/([^/]+)$/.exec(pathname);
  if (match && method !== 'GET' && method !== 'DELETE') {
    const body = JSON.parse(String(init.body ?? '{}'));
    captured.push({ method, url, body });
    const answer = method === 'PUT' ? putResponse : patchResponse;
    if (answer === 'network') return Promise.reject(new TypeError('Failed to fetch'));
    if (answer.status === 200) {
      // A password is hashed by the API and never part of the account it returns.
      const { password: _password, ...fields } = body;
      void _password;
      users = users.map((u) => (u.id === match[1] ? { ...u, ...fields } : u));
      return Promise.resolve(respond({ status: 200, body: users.find((u) => u.id === match[1]) }));
    }
    return Promise.resolve(respond(answer));
  }
  return Promise.resolve(respond({ status: 404, body: { detail: `no route ${method} ${pathname}` } }));
}

async function renderPage() {
  render(
    <AuthProvider>
      <UsersPage />
    </AuthProvider>,
  );
  await screen.findByTestId('user-management-page');
  await screen.findByTestId('edit-user-u-2');
}

async function openBobAndChooseAnalyst() {
  fireEvent.click(screen.getByTestId('edit-user-u-2'));
  const modal = await screen.findByTestId('edit-user-modal');
  fireEvent.change(within(modal).getByTestId('edit-role-select'), { target: { value: 'ANALYST' } });
  return modal;
}

async function save() {
  await act(async () => {
    fireEvent.click(screen.getByTestId('edit-save-button'));
  });
}

let alertSpy: jest.SpyInstance;

beforeEach(() => {
  jest.useFakeTimers();
  localStorage.clear();
  localStorage.setItem(TOKEN_STORAGE_KEY, 'tok');
  users = makeUsers();
  patchResponse = { status: 200 };
  putResponse = { status: 200 };
  captured = [];
  listUrls = [];
  resets = [];
  keyUrls = [];
  mockFetch.mockReset();
  mockFetch.mockImplementation(route);
  global.fetch = mockFetch as unknown as typeof fetch;
  alertSpy = jest.spyOn(window, 'alert').mockImplementation(() => {});
});

afterEach(() => {
  expect(alertSpy).not.toHaveBeenCalled();
  alertSpy.mockRestore();
  jest.useRealTimers();
});

describe('/admin/users guard', () => {
  it('a superuser whose role is DEVELOPER can open the page', async () => {
    render(
      <AuthProvider>
        <UsersPage />
      </AuthProvider>,
    );
    expect(await screen.findByTestId('user-management-page')).toBeInTheDocument();
  });

  it('an ADMIN who is not a superuser cannot', async () => {
    mockFetch.mockImplementation((url: string, init?: RequestInit) =>
      new URL(url, 'http://localhost').pathname === '/api/v1/auth/me'
        ? Promise.resolve(respond({ status: 200, body: { ...ME, role: 'ADMIN', is_superuser: false } }))
        : route(url, init),
    );
    render(
      <AuthProvider>
        <UsersPage />
      </AuthProvider>,
    );
    expect(await screen.findByText(/a superuser account/i)).toBeInTheDocument();
    expect(screen.queryByTestId('user-management-page')).not.toBeInTheDocument();
  });
});

describe('/admin/users editing a user', () => {
  it('what the dialog sends matches the PATCH request body in the stable OpenAPI snapshot', async () => {
    await renderPage();
    const modal = await openBobAndChooseAnalyst();
    fireEvent.click(within(modal).getByTestId('edit-active-toggle'));
    await save();

    expect(captured).toHaveLength(1);
    const [request] = captured;
    expect(request.method).toBe('PATCH');
    expect(request.url).toMatch(/\/api\/v1\/admin\/users\/u-2$/);
    expect(request.body).toStrictEqual({ role: 'ANALYST', is_active: false });

    const op = loadOperation(request.method);
    expect(op).toBeDefined();
    expect(contractProblems(request.body, op?.bodySchema as Schema | undefined)).toStrictEqual([]);
  });

  it('the contract check itself refuses what the old PUT sent and a body PATCH does not accept', () => {
    const patch = loadOperation('PATCH')?.bodySchema as Schema;
    const put = loadOperation('PUT')?.bodySchema as Schema;
    expect(contractProblems({ active: false }, patch)).toContain('active not in properties');
    expect(contractProblems({ role: 'analyst' }, patch)).toContain('role analyst not in enum');
    expect(contractProblems({ role: 'ANALYST' }, put)).toEqual(
      expect.arrayContaining(['missing required: username']),
    );
  });

  it('a save closes the dialog, reloads the same search, announces it and returns focus', async () => {
    await renderPage();
    fireEvent.change(screen.getByTestId('user-search'), { target: { value: 'bo' } });
    act(() => {
      jest.advanceTimersByTime(300);
    });
    await waitFor(() => expect(listUrls[listUrls.length - 1]).toContain('search=bo'));
    await screen.findByTestId('edit-user-u-2');
    const listsBefore = listUrls.length;

    await openBobAndChooseAnalyst();
    await save();

    await waitFor(() => expect(screen.queryByTestId('edit-user-modal')).not.toBeInTheDocument());
    await waitFor(() => expect(listUrls.length).toBe(listsBefore + 1));
    expect(listUrls[listUrls.length - 1]).toContain('search=bo');
    expect(listUrls[listUrls.length - 1]).toContain('skip=0');
    const status = screen.getByTestId('user-save-status');
    expect(status).toHaveAttribute('aria-live', 'polite');
    expect(status).toHaveTextContent('Saved changes to bob.');
    await waitFor(() => expect(document.activeElement).toBe(screen.getByTestId('edit-user-u-2')));
    const row = screen.getByText('bob').closest('tr') as HTMLElement;
    expect(row).toHaveTextContent('Analyst');
  });

  it('the save is announced after the page behind the dialog stops being inert (#369)', async () => {
    await renderPage();
    await openBobAndChooseAnalyst();
    expect(document.getElementById(APP_ROOT_ID)).toHaveAttribute('inert');
    const watch = watchLiveRegions();
    await save();
    await waitFor(() => expect(screen.getByTestId('user-save-status')).toHaveTextContent('Saved changes to bob.'));
    watch.stop();
    expect(document.getElementById(APP_ROOT_ID)).not.toHaveAttribute('inert');
    // The dialog's own saving line first (the dialog is never inert), then the page's.
    expect(watch.changes).toEqual([
      { text: SAVING_NOTE, underInert: false },
      { text: 'Saved changes to bob.', underInert: false },
    ]);
  });

  it.each<[string, FakeResponse | 'network', () => string]>([
    [
      '400 shows the API sentence',
      { status: 400, body: { detail: "You can't change your own role. Ask another administrator to do it." } },
      () => "You can't change your own role. Ask another administrator to do it.",
    ],
    ['403 says who can do this', { status: 403, body: { detail: 'Not enough permissions' } }, () => FORBIDDEN_MESSAGE],
    ['404 says the user is gone', { status: 404, body: { detail: 'User not found' } }, () => NOT_FOUND_MESSAGE],
    [
      '409 shows the API sentence',
      {
        status: 409,
        body: {
          detail:
            "Roles on this deployment come from Cognito groups and are updated on every request. Change this user's group in Cognito instead.",
        },
      },
      () =>
        "Roles on this deployment come from Cognito groups and are updated on every request. Change this user's group in Cognito instead.",
    ],
    [
      '422 shows the field and message',
      {
        status: 422,
        body: { detail: [{ type: 'literal_error', loc: ['body', 'role'], msg: "Input should be 'ADMIN'" }] },
      },
      () => "Couldn't save: role: Input should be 'ADMIN'",
    ],
    [
      '5xx shows the server error with the request ID',
      { status: 500, text: 'Server Error', headers: { 'x-request-id': 'req-607' } },
      () => serverErrorMessage(500, 'req-607'),
    ],
    ['an unreachable API says so', 'network', () => unreachableMessage()],
  ])('%s, inside the dialog, which stays open with the choice kept', async (_name, response, expected) => {
    patchResponse = response;
    await renderPage();
    const modal = await openBobAndChooseAnalyst();
    await save();

    const error = within(modal).getByTestId('edit-error-message');
    expect(error).toHaveAttribute('role', 'alert');
    expect(error).toHaveTextContent(expected());
    expect(screen.getByTestId('edit-user-modal')).toBeInTheDocument();
    expect((within(modal).getByTestId('edit-role-select') as HTMLSelectElement).value).toBe('ANALYST');
    expect(screen.getByTestId('user-save-status')).toHaveTextContent('');
  });

  it('after a 404, closing the dialog reloads the list', async () => {
    patchResponse = { status: 404, body: { detail: 'User not found' } };
    await renderPage();
    await openBobAndChooseAnalyst();
    await save();
    const listsBefore = listUrls.length;
    fireEvent.click(screen.getByTestId('edit-cancel-button'));
    await waitFor(() => expect(listUrls.length).toBe(listsBefore + 1));
    await waitFor(() => expect(screen.queryByTestId('loading-skeleton')).not.toBeInTheDocument());
  });

  it('Escape closes the dialog and focus returns to the row it was opened from', async () => {
    await renderPage();
    const modal = await openBobAndChooseAnalyst();
    fireEvent.keyDown(within(modal).getByTestId('edit-role-select'), { key: 'Escape' });
    expect(screen.queryByTestId('edit-user-modal')).not.toBeInTheDocument();
    await waitFor(() => expect(document.activeElement).toBe(screen.getByTestId('edit-user-u-2')));
    expect(captured).toHaveLength(0);
  });

  it('the signed-in user cannot change their own role or deactivate themselves', async () => {
    await renderPage();
    fireEvent.click(screen.getByTestId('edit-user-me-1'));
    const modal = await screen.findByTestId('edit-user-modal');
    expect(within(modal).getByTestId('edit-role-select')).toBeDisabled();
    expect(within(modal).getByTestId('edit-active-toggle')).toBeDisabled();
    expect(within(modal).getByTestId('edit-self-note')).toBeInTheDocument();
  });

  it("Reset two-step sign-in sends DELETE /admin/users/{id}/2fa, and closing reloads the list (#1812)", async () => {
    users = users.map((u) => (u.id === 'u-2' ? { ...u, totp_enabled: true } : u));
    await renderPage();
    fireEvent.click(screen.getByTestId('edit-user-u-2'));
    const modal = await screen.findByTestId('edit-user-modal');
    fireEvent.click(within(modal).getByTestId('edit-two-factor-reset'));
    await act(async () => {
      fireEvent.click(within(modal).getByTestId('edit-two-factor-reset-confirm'));
    });
    expect(resets).toEqual(['u-2']);
    expect(within(modal).getByTestId('edit-two-factor-reset-done')).toHaveTextContent(
      'Two-step sign-in is off for bob@example.com.',
    );
    // Nothing else was sent: the reset is not a save.
    expect(captured).toHaveLength(0);
    const listsBefore = listUrls.length;
    fireEvent.click(within(modal).getByTestId('edit-cancel-button'));
    await waitFor(() => expect(listUrls.length).toBe(listsBefore + 1));
    await waitFor(() => expect(screen.queryByTestId('loading-skeleton')).not.toBeInTheDocument());

    // Opened again from the reloaded list, the account no longer offers it.
    fireEvent.click(await screen.findByTestId('edit-user-u-2'));
    const again = await screen.findByTestId('edit-user-modal');
    expect(within(again).queryByTestId('edit-two-factor')).not.toBeInTheDocument();
  });

  it('your own row with two-step sign-in on offers no reset', async () => {
    users = users.map((u) => (u.id === 'me-1' ? { ...u, totp_enabled: true } : u));
    await renderPage();
    fireEvent.click(screen.getByTestId('edit-user-me-1'));
    const modal = await screen.findByTestId('edit-user-modal');
    expect(within(modal).queryByTestId('edit-two-factor-reset')).not.toBeInTheDocument();
    expect(within(modal).getByTestId('edit-two-factor-self-note')).toHaveTextContent(
      'Ask another administrator to reset yours.',
    );
  });
});

describe('/admin/users clearing Active lists the keys that stop working (#657)', () => {
  it('sends exactly one GET /api/v1/api-keys?all=true, and lists bob\'s key and not carol\'s', async () => {
    await renderPage();
    fireEvent.click(screen.getByTestId('edit-user-u-2'));
    const modal = await screen.findByTestId('edit-user-modal');
    // Opening the dialog asks for nothing.
    expect(keyUrls).toStrictEqual([]);

    fireEvent.click(within(modal).getByTestId('edit-active-toggle'));
    const list = await within(modal).findByTestId('deactivate-keys-list');
    expect(keyUrls).toHaveLength(1);
    const sent = new URL(keyUrls[0], 'http://localhost');
    expect(sent.pathname).toBe('/api/v1/api-keys');
    expect(sent.search).toBe('?all=true');

    expect(within(list).getAllByTestId('deactivate-key')).toHaveLength(1);
    expect(list).toHaveTextContent('Checkout server · sdk:ruleset · last used ');
    expect(modal).not.toHaveTextContent('Carol personal key');
    expect(within(modal).getByTestId('deactivate-keys-summary').textContent).toBe(
      'The API key that stops working:',
    );
  });

  it('Save still sends exactly {is_active: false}', async () => {
    await renderPage();
    fireEvent.click(screen.getByTestId('edit-user-u-2'));
    const modal = await screen.findByTestId('edit-user-modal');
    fireEvent.click(within(modal).getByTestId('edit-active-toggle'));
    await within(modal).findByTestId('deactivate-keys-list');
    await save();
    expect(captured).toHaveLength(1);
    expect(captured[0].body).toStrictEqual({ is_active: false });
  });

  it('a refused list request (403) shows the error and Save still works', async () => {
    mockFetch.mockImplementation((url: string, init?: RequestInit) =>
      new URL(url, 'http://localhost').pathname === '/api/v1/api-keys'
        ? Promise.resolve(respond({ status: 403, body: { detail: "You don't have permission to list API keys" } }))
        : route(url, init),
    );
    await renderPage();
    fireEvent.click(screen.getByTestId('edit-user-u-2'));
    const modal = await screen.findByTestId('edit-user-modal');
    fireEvent.click(within(modal).getByTestId('edit-active-toggle'));
    const summary = await within(modal).findByTestId('deactivate-keys-summary');
    await waitFor(() => expect(summary.textContent).toMatch(/^Couldn't list this user's API keys: /));
    expect(within(modal).getByTestId('deactivate-keys-retry')).toBeInTheDocument();
    await save();
    expect(captured[0].body).toStrictEqual({ is_active: false });
  });

  it('the stable snapshot reads `all` on that operation and returns the fields the dialog shows (C14)', () => {
    const spec = JSON.parse(fs.readFileSync(STABLE_SNAPSHOT, 'utf8'));
    const operation = spec.paths['/api/v1/api-keys'].get as { parameters: { name: string; in: string }[] };
    expect(operation.parameters.map((p) => `${p.in}:${p.name}`)).toContain('query:all');
    const item = spec.components.schemas.APIKeyRead as {
      required: string[];
      properties: Record<string, unknown>;
    };
    expect(item.required).toEqual(expect.arrayContaining(['user_id', 'name']));
    for (const field of ['user_id', 'name', 'scopes', 'last_used_at', 'expires_at', 'is_active']) {
      expect(Object.keys(item.properties)).toContain(field);
    }
  });
});

// ---------------------------------------------------------------------------
// #2279: the name, username and email; the superuser flag; a new password
// ---------------------------------------------------------------------------

/** Every request the page sent to `/api/v1/admin/users` or below it. */
function adminUserRequests(): string[] {
  return mockFetch.mock.calls
    .map(([url, init]) => `${((init as RequestInit | undefined)?.method ?? 'GET').toString()} ${new URL(url as string, 'http://localhost').pathname}`)
    .filter((line) => line.split(' ')[1].startsWith('/api/v1/admin/users'));
}

async function openBob() {
  fireEvent.click(screen.getByTestId('edit-user-u-2'));
  return screen.findByTestId('edit-user-modal');
}

function type(modal: HTMLElement, testId: string, value: string) {
  fireEvent.change(within(modal).getByTestId(testId), { target: { value } });
}

describe('/admin/users who edits the account details (#2279)', () => {
  // PUT and PATCH /admin/users/{id} depend on get_current_superuser: the flag,
  // no role (permission-table.json, admin_user_edit_route). The page is the
  // superuser's, so the four people the API refuses never reach the form.
  it.each<[string, UserRole, boolean]>([
    ['an ADMIN who is not a superuser', 'ADMIN', false],
    ['a DEVELOPER', 'DEVELOPER', false],
    ['an ANALYST', 'ANALYST', false],
    ['a VIEWER', 'VIEWER', false],
  ])('%s is refused: no form, and no request to /api/v1/admin/users', async (_who, role, isSuperuser) => {
    mockFetch.mockImplementation((url: string, init?: RequestInit) =>
      new URL(url, 'http://localhost').pathname === '/api/v1/auth/me'
        ? Promise.resolve(respond({ status: 200, body: { ...ME, role, is_superuser: isSuperuser } }))
        : route(url, init),
    );
    render(
      <AuthProvider>
        <UsersPage />
      </AuthProvider>,
    );
    expect(await screen.findByText(/a superuser account/i)).toBeInTheDocument();
    expect(screen.queryByTestId('user-management-page')).not.toBeInTheDocument();
    expect(screen.queryByTestId('user-edit-form')).not.toBeInTheDocument();
    expect(adminUserRequests()).toEqual([]);
  });

  it('a VIEWER superuser is accepted: the form is there', async () => {
    mockFetch.mockImplementation((url: string, init?: RequestInit) =>
      new URL(url, 'http://localhost').pathname === '/api/v1/auth/me'
        ? Promise.resolve(respond({ status: 200, body: { ...ME, role: 'VIEWER', is_superuser: true } }))
        : route(url, init),
    );
    await renderPage();
    const modal = await openBob();
    expect(within(modal).getByTestId('user-edit-form')).toBeInTheDocument();
    expect(within(modal).getByTestId('edit-superuser-toggle')).toBeInTheDocument();
    expect(within(modal).getByTestId('edit-password-input')).toBeInTheDocument();
  });

  it('the page itself asks canEditUsers: without the guard, an ADMIN who is not a superuser gets no form', async () => {
    // The guard keeps them out first; this holds the page's own check to the helper.
    mockFetch.mockImplementation((url: string, init?: RequestInit) =>
      new URL(url, 'http://localhost').pathname === '/api/v1/auth/me'
        ? Promise.resolve(respond({ status: 200, body: { ...ME, role: 'ADMIN', is_superuser: false } }))
        : route(url, init),
    );
    render(
      <AuthProvider>
        <UserManagementPage />
      </AuthProvider>,
    );
    await screen.findByTestId('edit-user-u-2');
    const modal = await openBob();
    expect(within(modal).getByTestId('edit-role-select')).toBeInTheDocument();
    expect(within(modal).queryByTestId('user-edit-form')).not.toBeInTheDocument();
    expect(within(modal).queryByTestId('edit-password-input')).not.toBeInTheDocument();
  });
});

describe('/admin/users the account details (#2279)', () => {
  it('the dialog edits the name: one PUT with the username and email, which the snapshot accepts', async () => {
    await renderPage();
    const modal = await openBob();
    const form = within(modal).getByTestId('user-edit-form');
    expect((within(form).getByTestId('edit-username-input') as HTMLInputElement).value).toBe('bob');
    expect((within(form).getByTestId('edit-email-input') as HTMLInputElement).value).toBe('bob@example.com');
    type(modal, 'edit-full-name-input', '  Bob Stone ');
    await save();

    expect(captured.map((c) => c.method)).toEqual(['PUT']);
    expect(captured[0].url).toMatch(/\/api\/v1\/admin\/users\/u-2$/);
    // The route requires the username and email; never the role or is_active.
    expect(captured[0].body).toStrictEqual({ full_name: 'Bob Stone', username: 'bob', email: 'bob@example.com' });
    expect(shapeErrors('UserUpdate', captured[0].body)).toEqual([]);
    await waitFor(() => expect(screen.queryByTestId('edit-user-modal')).not.toBeInTheDocument());
    expect(screen.getByTestId('user-save-status')).toHaveTextContent('Saved changes to bob.');
  });

  it('a new username and email are sent, and the save is announced under the new username', async () => {
    await renderPage();
    const modal = await openBob();
    type(modal, 'edit-username-input', 'robert');
    type(modal, 'edit-email-input', 'robert@example.com');
    await save();
    expect(captured).toHaveLength(1);
    expect(captured[0].body).toStrictEqual({ username: 'robert', email: 'robert@example.com' });
    await waitFor(() => expect(screen.getByTestId('user-save-status')).toHaveTextContent('Saved changes to robert.'));
  });

  it('a role and an email together: PUT for the email first, then PATCH for the role alone', async () => {
    await renderPage();
    const modal = await openBobAndChooseAnalyst();
    type(modal, 'edit-email-input', 'robert@example.com');
    await save();
    expect(captured.map((c) => [c.method, c.body])).toStrictEqual([
      ['PUT', { username: 'bob', email: 'robert@example.com' }],
      ['PATCH', { role: 'ANALYST' }],
    ]);
  });

  it('clearing the name sends null, which the snapshot accepts', async () => {
    users = users.map((u) => (u.id === 'u-2' ? { ...u, full_name: 'Bob Stone' } : u));
    await renderPage();
    const modal = await openBob();
    type(modal, 'edit-full-name-input', '');
    await save();
    expect(captured[0].body).toStrictEqual({ full_name: null, username: 'bob', email: 'bob@example.com' });
    expect(shapeErrors('UserUpdate', captured[0].body)).toEqual([]);
  });

  it('an empty username or email is refused at its field before anything is sent', async () => {
    await renderPage();
    const modal = await openBob();
    type(modal, 'edit-username-input', 'bo');
    type(modal, 'edit-email-input', '   ');
    await save();
    expect(captured).toEqual([]);
    const username = within(modal).getByTestId('edit-username-input');
    expect(username).toHaveAttribute('aria-invalid', 'true');
    expect(within(modal).getByTestId('edit-username-input-error')).toHaveTextContent('Enter a username of 3 to 50 characters.');
    expect(within(modal).getByTestId('edit-email-input-error')).toHaveTextContent('Enter an email address.');
    expect(document.activeElement).toBe(username);
  });

  it('a stored email the API refuses is shown at the email field, and nothing else is saved', async () => {
    // A Cognito-created account can hold an address EmailStr refuses; the PUT
    // resends it, and the API answers 422 naming the field.
    users = users.map((u) => (u.id === 'u-2' ? { ...u, email: 'bob@corp.local' } : u));
    putResponse = {
      status: 422,
      body: {
        detail: [
          {
            type: 'value_error',
            loc: ['body', 'email'],
            msg: 'value is not a valid email address: The part after the @-sign is a special-use or reserved name that cannot be used with email.',
          },
        ],
      },
    };
    await renderPage();
    const modal = await openBobAndChooseAnalyst();
    type(modal, 'edit-full-name-input', 'Bob Stone');
    await save();

    expect(captured.map((c) => c.method)).toEqual(['PUT']);
    expect(captured[0].body.email).toBe('bob@corp.local');
    const email = within(modal).getByTestId('edit-email-input');
    expect(email).toHaveAttribute('aria-invalid', 'true');
    expect(email.getAttribute('aria-describedby')).toBe('edit-email-error');
    expect(within(modal).getByTestId('edit-email-input-error')).toHaveTextContent(EMAIL_REFUSED);
    expect(document.activeElement).toBe(email);
    expect(modal).not.toHaveTextContent('special-use');
    expect(within(modal).queryByTestId('edit-error-message')).not.toBeInTheDocument();

    // Corrected, the same Save sends both.
    putResponse = { status: 200 };
    type(modal, 'edit-email-input', 'bob@corp.example.com');
    expect(within(modal).queryByTestId('edit-email-input-error')).not.toBeInTheDocument();
    await save();
    expect(captured.map((c) => c.method)).toEqual(['PUT', 'PUT', 'PATCH']);
  });

  it.each<[string, string, string, string]>([
    ['email', 'Email already registered', 'edit-email-input-error', EMAIL_TAKEN],
    ['username', 'Username already registered', 'edit-username-input-error', USERNAME_TAKEN],
  ])('409 for the %s is shown at its field', async (_field, detail, errorId, sentence) => {
    putResponse = { status: 409, body: { detail } };
    await renderPage();
    const modal = await openBob();
    type(modal, 'edit-email-input', 'alice@example.com');
    type(modal, 'edit-username-input', 'alice');
    await save();
    expect(within(modal).getByTestId(errorId)).toHaveTextContent(sentence);
    expect(within(modal).queryByTestId('edit-error-message')).not.toBeInTheDocument();
  });

  it('PUT saved and PATCH refused: says the details were saved, and Save then sends only the PATCH', async () => {
    patchResponse = {
      status: 409,
      body: {
        detail:
          "Roles on this deployment come from Cognito groups and are updated on every request. Change this user's group in Cognito instead.",
      },
    };
    await renderPage();
    const modal = await openBobAndChooseAnalyst();
    type(modal, 'edit-full-name-input', 'Bob Stone');
    await save();
    const error = within(modal).getByTestId('edit-error-message');
    expect(error.textContent).toBe(
      `${DETAILS_SAVED} For the role and Active: Roles on this deployment come from Cognito groups and are updated on every request. Change this user's group in Cognito instead.`,
    );
    expect((within(modal).getByTestId('edit-full-name-input') as HTMLInputElement).value).toBe('Bob Stone');

    await save();
    expect(captured.map((c) => c.method)).toEqual(['PUT', 'PATCH', 'PATCH']);
    const listsBefore = listUrls.length;
    fireEvent.click(within(modal).getByTestId('edit-cancel-button'));
    await waitFor(() => expect(listUrls.length).toBe(listsBefore + 1));
    await waitFor(() => expect(screen.queryByTestId('loading-skeleton')).not.toBeInTheDocument());
  });

  /**
   * Opens bob, asks for a new username and the Analyst role, and holds the PUT;
   * Save, then Escape and Cancel are tried while it is out. Returns the dialog
   * and the function that lets the PUT answer `late`.
   */
  async function saveBobAndTryToClose(late: FakeResponse) {
    await renderPage();
    const modal = await openBobAndChooseAnalyst();
    type(modal, 'edit-username-input', 'bobby');
    let settle: () => void = () => {};
    mockFetch.mockImplementation((url: string, init: RequestInit = {}) => {
      const { pathname } = new URL(url, 'http://localhost');
      if ((init.method ?? 'GET') === 'PUT' && pathname === '/api/v1/admin/users/u-2') {
        return new Promise<Response>((resolve) => {
          settle = () => resolve(late.status === 200 ? route(url, init) : respond(late));
        });
      }
      return route(url, init);
    });
    await save();
    expect(within(modal).getByTestId('edit-saving-note')).toHaveTextContent(SAVING_NOTE);
    expect(within(modal).getByTestId('edit-cancel-button')).toBeDisabled();
    fireEvent.keyDown(document, { key: 'Escape' });
    fireEvent.click(within(modal).getByTestId('edit-cancel-button'));
    expect(screen.getByTestId('edit-user-modal')).toBe(modal);
    return { modal, settle };
  }

  it('saved: Escape and Cancel wait while the PUT is out, so the role is saved too and the list shows both', async () => {
    const { settle } = await saveBobAndTryToClose({ status: 200 });
    await act(async () => {
      settle();
    });
    await waitFor(() => expect(screen.queryByTestId('edit-user-modal')).not.toBeInTheDocument());
    expect(adminUserRequests().filter((line) => !line.startsWith('GET'))).toEqual([
      'PUT /api/v1/admin/users/u-2',
      'PATCH /api/v1/admin/users/u-2',
    ]);
    expect(users[1]).toMatchObject({ username: 'bobby', role: 'ANALYST' });
    await waitFor(() => expect(screen.getByTestId('user-save-status')).toHaveTextContent('Saved changes to bobby.'));
    const row = (await screen.findByTestId('edit-user-u-2')).closest('tr') as HTMLElement;
    expect(row).toHaveTextContent('bobby');
    expect(row).toHaveTextContent('Analyst');
  });

  it('refused: Escape and Cancel wait while the PUT is out; then the dialog says why, sends nothing more, and closes', async () => {
    const { modal, settle } = await saveBobAndTryToClose({
      status: 409,
      body: { detail: 'Username already registered' },
    });
    await act(async () => {
      settle();
    });
    expect(within(modal).getByTestId('edit-username-input-error')).toHaveTextContent(USERNAME_TAKEN);
    expect(within(modal).getByTestId('edit-saving-note')).toBeEmptyDOMElement();
    expect(adminUserRequests().filter((line) => !line.startsWith('GET'))).toEqual([
      'PUT /api/v1/admin/users/u-2',
    ]);
    expect(within(modal).getByTestId('edit-cancel-button')).toBeEnabled();
    fireEvent.keyDown(document, { key: 'Escape' });
    await waitFor(() => expect(screen.queryByTestId('edit-user-modal')).not.toBeInTheDocument());
  });
});

describe('/admin/users a new password, local sign-in (#2279)', () => {
  it('a confirmation that does not match is refused at its field, and nothing is sent', async () => {
    await renderPage();
    const modal = await openBob();
    type(modal, 'edit-password-input', 'NewPassw0rd');
    type(modal, 'edit-password-confirm-input', 'NewPassw0rx');
    await save();
    expect(captured).toEqual([]);
    const confirm = within(modal).getByTestId('edit-password-confirm-input');
    expect(confirm).toHaveAttribute('aria-invalid', 'true');
    expect(within(modal).getByTestId('edit-password-confirm-input-error')).toHaveTextContent(PASSWORD_MISMATCH);
    expect(document.activeElement).toBe(confirm);
  });

  it('a matching password is sent with the username and email, never shown, and the fields are new-password', async () => {
    await renderPage();
    const modal = await openBob();
    const input = within(modal).getByTestId('edit-password-input');
    expect(input).toHaveAttribute('type', 'password');
    expect(input).toHaveAttribute('autocomplete', 'new-password');
    expect(within(modal).getByTestId('edit-password-confirm-input')).toHaveAttribute('autocomplete', 'new-password');
    // Not the browser's saved sign-in either.
    expect(within(modal).getByTestId('edit-username-input')).toHaveAttribute('autocomplete', 'off');
    type(modal, 'edit-password-input', 'NewPassw0rd');
    type(modal, 'edit-password-confirm-input', 'NewPassw0rd');
    await save();
    expect(captured).toHaveLength(1);
    expect(captured[0]).toMatchObject({ method: 'PUT' });
    expect(captured[0].body).toStrictEqual({ username: 'bob', email: 'bob@example.com', password: 'NewPassw0rd' });
    expect(shapeErrors('UserUpdate', captured[0].body)).toEqual([]);
    expect(document.body.textContent).not.toContain('NewPassw0rd');
  });

  it("a password the API refuses (422) is shown at its field in the dialog's own words", async () => {
    putResponse = {
      status: 422,
      body: { detail: [{ type: 'value_error', loc: ['body', 'password'], msg: 'Value error, Password must contain at least one digit' }] },
    };
    await renderPage();
    const modal = await openBob();
    type(modal, 'edit-password-input', 'NoDigitsHere');
    type(modal, 'edit-password-confirm-input', 'NoDigitsHere');
    await save();
    expect(within(modal).getByTestId('edit-password-input-error')).toHaveTextContent(PASSWORD_REFUSED);
    expect(modal).not.toHaveTextContent('Value error');
  });

  it('your own row offers no password and no superuser flag, and says where your password changes', async () => {
    await renderPage();
    fireEvent.click(screen.getByTestId('edit-user-me-1'));
    const modal = await screen.findByTestId('edit-user-modal');
    expect(within(modal).getByTestId('user-edit-form')).toBeInTheDocument();
    expect(within(modal).queryByTestId('edit-password-input')).not.toBeInTheDocument();
    expect(within(modal).queryByTestId('edit-superuser-toggle')).not.toBeInTheDocument();
    expect(within(modal).getByTestId('edit-password-note')).toHaveTextContent(OWN_PASSWORD_NOTE);
    type(modal, 'edit-full-name-input', 'Carol Diaz');
    await save();
    expect(captured[0].body).toStrictEqual({ full_name: 'Carol Diaz', username: 'carol', email: 'carol@example.com' });
  });
});

describe('/admin/users the superuser flag, local sign-in (#2279)', () => {
  it('turning it on asks first; Keep as is changes nothing', async () => {
    await renderPage();
    const modal = await openBob();
    const toggle = within(modal).getByTestId('edit-superuser-toggle') as HTMLInputElement;
    fireEvent.click(toggle);
    const ask = within(modal).getByTestId('edit-superuser-confirm');
    expect(ask).toHaveTextContent(superuserQuestion('bob@example.com'));
    expect(toggle.checked).toBe(false);
    expect(within(modal).getByTestId('edit-save-button')).toBeDisabled();
    expect(document.activeElement).toBe(within(modal).getByTestId('edit-superuser-keep'));

    fireEvent.click(within(modal).getByTestId('edit-superuser-keep'));
    expect(within(modal).queryByTestId('edit-superuser-confirm')).not.toBeInTheDocument();
    expect(toggle.checked).toBe(false);
    expect(document.activeElement).toBe(toggle);
    expect(within(modal).getByTestId('edit-save-button')).toBeDisabled();
    expect(captured).toEqual([]);
  });

  it('Make superuser, then Save, sends is_superuser: true with the username and email', async () => {
    await renderPage();
    const modal = await openBob();
    fireEvent.click(within(modal).getByTestId('edit-superuser-toggle'));
    fireEvent.click(within(modal).getByTestId('edit-superuser-make'));
    expect((within(modal).getByTestId('edit-superuser-toggle') as HTMLInputElement).checked).toBe(true);
    await save();
    expect(captured).toHaveLength(1);
    expect(captured[0].body).toStrictEqual({ username: 'bob', email: 'bob@example.com', is_superuser: true });
    expect(shapeErrors('UserUpdate', captured[0].body)).toEqual([]);
  });

  it('turning it off on another superuser says what that does, and sends is_superuser: false', async () => {
    users = users.map((u) => (u.id === 'u-2' ? { ...u, is_superuser: true } : u));
    await renderPage();
    const modal = await openBob();
    fireEvent.click(within(modal).getByTestId('edit-superuser-toggle'));
    expect(within(modal).queryByTestId('edit-superuser-confirm')).not.toBeInTheDocument();
    expect(within(modal).getByTestId('edit-superuser-remove-note')).toBeInTheDocument();
    await save();
    expect(captured[0].body).toStrictEqual({ username: 'bob', email: 'bob@example.com', is_superuser: false });
  });
});

describe('/admin/users under Cognito (#2279)', () => {
  const COGNITO_CONFIG = {
    provider: 'cognito',
    hosted_ui_domain: 'pool-a.auth.eu-west-1.amazoncognito.com',
    client_id: 'clientpoola',
  };

  beforeEach(() => {
    __resetAuthConfigCache();
    mockFetch.mockImplementation((url: string, init?: RequestInit) => {
      const { pathname } = new URL(url, 'http://localhost');
      if (pathname === '/api/v1/auth/config') return Promise.resolve(respond({ status: 200, body: COGNITO_CONFIG }));
      // Under Cognito the dashboard reads the account from /users/me.
      if (pathname === '/api/v1/users/me') {
        const { auth_provider: _provider, ...account } = ME;
        void _provider;
        return Promise.resolve(respond({ status: 200, body: account }));
      }
      return route(url, init);
    });
  });

  afterEach(() => {
    __resetAuthConfigCache();
  });

  async function renderCognitoPage() {
    render(
      <AuthConfigProvider>
        <AuthProvider>
          <UsersPage />
        </AuthProvider>
      </AuthConfigProvider>,
    );
    await screen.findByTestId('user-management-page');
    await screen.findByTestId('edit-user-u-2');
  }

  it('the superuser flag is read-only, and no PUT carries it or a password', async () => {
    await renderCognitoPage();
    const modal = await openBob();
    expect(within(modal).queryByTestId('edit-superuser-toggle')).not.toBeInTheDocument();
    expect(within(modal).getByTestId('edit-superuser-readonly')).toHaveTextContent(`No. ${SUPERUSER_FROM_COGNITO}`);
    expect(within(modal).queryByTestId('edit-password-input')).not.toBeInTheDocument();
    expect(within(modal).getByTestId('edit-password-note')).toHaveTextContent(PASSWORDS_IN_COGNITO);

    type(modal, 'edit-full-name-input', 'Bob Stone');
    await save();
    expect(captured.map((c) => c.method)).toEqual(['PUT']);
    expect(captured[0].body).toStrictEqual({ full_name: 'Bob Stone', username: 'bob', email: 'bob@example.com' });
    expect(captured.some((c) => 'is_superuser' in c.body || 'password' in c.body)).toBe(false);
  });

  it("a superuser's row says Yes, read-only", async () => {
    users = users.map((u) => (u.id === 'u-2' ? { ...u, is_superuser: true } : u));
    await renderCognitoPage();
    const modal = await openBob();
    expect(within(modal).getByTestId('edit-superuser-readonly')).toHaveTextContent(`Yes. ${SUPERUSER_FROM_COGNITO}`);
    expect(within(modal).queryByTestId('edit-superuser-toggle')).not.toBeInTheDocument();
  });
});
