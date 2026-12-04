/**
 * A flag's Prerequisites section (#2014) on its page.
 *
 * Every role reads the flag's list in every environment, with each flag a
 * link to its page; a user who may change flags changes it in Production
 * only, with a Save of its own that sends the whole list in one
 * `PUT /api/v1/feature-flags/{id}/prerequisites`. The page's own Save never
 * sends it and never drops rows not yet saved. Every view says when a
 * prerequisite is off, not configured or archived where it is shown.
 *
 * The routes are the contract: the prerequisites `GET` and `PUT` (beta), the
 * flag list (every page of it, and only when there is a flag to name), and
 * outside Production one `feature-flag-settings` read. Each mocked answer is
 * held to the committed OpenAPI snapshot, and each sent body to it and
 * compared whole.
 */
import React from 'react';
import axe from 'axe-core';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import FeatureFlagDetailPage from '@/pages/feature-flags/[id]';
import { FlagEnvironmentProvider } from '@/contexts/FlagEnvironmentContext';
import { ApiError, ApiFetchOptions, apiFetch } from '@/services/api';
import type { DemoMode } from '@/services/authConfig';
import {
  FeatureFlag,
  FeatureFlagListItem,
  FlagEnvironmentSettings,
  FlagPrerequisite,
} from '@/services/featureFlags';
import {
  ADD_PREREQUISITE,
  AT_MOST_TEN,
  CANNOT_CHANGE,
  CHANGE_IN_PRODUCTION,
  CHOOSE_A_FLAG_FIRST,
  LOAD_FAILED,
  NOT_SAVED,
  NOT_SAVED_OLDER_API,
  NOT_SHOWN_OLDER_API,
  NO_PREREQUISITES,
  PREREQUISITES_INTRO,
  PREREQUISITES_SAVED,
  SAVE_PREREQUISITES,
} from '@/utils/flagPrerequisites';
import { shapeErrors } from '@/tests/helpers/openapiShape';
import { renderInAppRoot } from '@/tests/helpers/renderInAppRoot';
import { makeRouter, routedApi, Route } from './helpers/apiMock';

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

function signIn(role: string, is_superuser = false) {
  mockAuth.mockReturnValue({
    status: 'authenticated',
    user: { id: 'u1', email: 'u1@example.com', username: 'u1', role, is_superuser },
  });
}

const NOW = '2026-11-20T09:00:00Z';
const PREREQUISITES = '/api/v1/feature-flags/flag-1/prerequisites';

/** The flag on the page, in the detail shape: a boolean flag unless overridden. */
function pageFlag(overrides: Partial<FeatureFlag> = {}): FeatureFlag {
  return {
    id: 'flag-1',
    key: 'checkout-v2',
    name: 'Checkout v2',
    status: 'active',
    rollout_percentage: 25,
    rules: null,
    owner_id: null,
    created_at: NOW,
    updated_at: NOW,
    ...overrides,
  };
}

type ListItem = FeatureFlagListItem & Record<string, unknown>;

/** An item of `GET /api/v1/feature-flags`, in the API's `FeatureFlagListItem` shape. */
function item(id: string, key: string, name: string, overrides: Record<string, unknown> = {}): ListItem {
  return {
    id,
    key,
    name,
    description: null,
    status: 'active',
    is_active: true,
    rollout_percentage: 100,
    targeting_rules: null,
    default_value: false,
    value_type: 'boolean',
    on_value: true,
    off_value: false,
    split: null,
    tags: null,
    owner_id: null,
    created_at: NOW,
    updated_at: NOW,
    stale: false,
    stale_reasons: [],
    ...overrides,
  } as ListItem;
}

const SELF = () => item('flag-1', 'checkout-v2', 'Checkout v2');
const NEW_CHECKOUT = (o: Record<string, unknown> = {}) => item('flag-b', 'new-checkout', 'New checkout', o);
/** A string flag: on "pro", off "free"; its split serves "team" too, and its rule "enterprise". */
const PLAN = (o: Record<string, unknown> = {}) =>
  item('flag-p', 'plan', 'Plan', {
    value_type: 'string',
    on_value: 'pro',
    off_value: 'free',
    split: [
      { value: 'pro', weight: 50 },
      { value: 'team', weight: 30 },
      { value: 'free', weight: 20 },
    ],
    targeting_rules: {
      logical_operator: 'AND',
      groups: [{ logical_operator: 'AND', conditions: [{ attribute: 'country', operator: 'equals', value: 'US' }] }],
      value: 'enterprise',
    },
    ...o,
  });
const BANNER = () => item('flag-d', 'checkout-banner', 'Checkout banner');

function settings(environment: string, overrides: Partial<FlagEnvironmentSettings> = {}): FlagEnvironmentSettings {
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
const ON_THERE: Partial<FlagEnvironmentSettings> = { status: 'active', is_active: true, configured: true, updated_at: NOW };

interface World {
  stored: FlagPrerequisite[];
  requiredBy: string[];
  flags: ListItem[];
  /** Staging and Development settings by flag id; a flag left out is not configured there. */
  settings: Partial<Record<'staging' | 'development', Record<string, Partial<FlagEnvironmentSettings>>>>;
  page?: FeatureFlag;
  /** Replaces the read's answer; a throw refuses it. */
  get?: () => unknown;
  /** Replaces the save's answer; a throw refuses it. */
  put?: (body: unknown) => unknown;
  /** The environments that require approval for flag changes; none by default. */
  approval?: string[];
  /** The policy read answers only once this settles; an unread policy protects nothing. */
  policyGate?: Promise<void>;
}

function world(o: Partial<World> = {}): World {
  return { stored: [], requiredBy: [], flags: [SELF(), NEW_CHECKOUT(), PLAN(), BANNER()], settings: {}, ...o };
}

function routes(w: World): Route[] {
  return [
    {
      path: '/api/v1/environments',
      handler: async () => {
        await w.policyGate;
        return [
          { key: 'production', name: 'Production', default: true },
          { key: 'staging', name: 'Staging', default: false },
          { key: 'development', name: 'Development', default: false },
        ].map((env) => ({
          ...env,
          requires_approval: (w.approval ?? []).includes(env.key),
          approver_role: 'ADMIN',
        }));
      },
    },
    { path: '/api/v1/feature-flags/flag-1', handler: () => w.page ?? pageFlag() },
    {
      method: 'PUT',
      path: '/api/v1/feature-flags/flag-1',
      handler: (_p, o) => ({ ...(w.page ?? pageFlag()), ...(o.json as object) }),
    },
    { path: PREREQUISITES, handler: () => (w.get ? w.get() : { prerequisites: w.stored, required_by: w.requiredBy }) },
    {
      method: 'PUT',
      path: PREREQUISITES,
      handler: (_p, o) => {
        if (w.put) return w.put(o.json);
        const sent = (o.json as { prerequisites: FlagPrerequisite[] }).prerequisites;
        w.stored = [...sent].sort((a, b) => (a.key < b.key ? -1 : a.key > b.key ? 1 : 0));
        return { prerequisites: w.stored, required_by: w.requiredBy };
      },
    },
    {
      path: '/api/v1/feature-flags',
      handler: (_p, o) => {
        const query = (o.query ?? {}) as { skip?: number; limit?: number };
        const skip = query.skip ?? 0;
        const limit = query.limit ?? 100;
        return {
          items: w.flags.slice(skip, skip + limit),
          total: w.flags.length,
          skip,
          limit,
          stale_days: 30,
          evaluations_seen: true,
        };
      },
    },
    {
      path: /^\/api\/v1\/environments\/(staging|development)\/feature-flag-settings$/,
      handler: (p, o) => {
        const environment = p.split('/')[4] as 'staging' | 'development';
        const ids = ((o.query ?? {}) as { flag_id?: string[] }).flag_id ?? [];
        const here = w.settings[environment] ?? {};
        const found: Record<string, FlagEnvironmentSettings> = {};
        for (const id of ids) {
          if (w.flags.some((flag) => flag.id === id)) found[id] = settings(environment, here[id]);
        }
        return { environment, settings: found };
      },
    },
    {
      path: /^\/api\/v1\/feature-flags\/flag-1\/environments\/(staging|development)$/,
      handler: (p) => settings(p.split('/')[6], { ...ON_THERE, rollout_percentage: 40 }),
    },
    { path: '/api/v1/rollout-schedules', handler: () => ({ items: [], total: 0, skip: 0, limit: 50 }) },
    {
      path: '/api/v1/safety/feature-flags/flag-1/check',
      handler: () => ({ feature_flag_id: 'flag-1', is_healthy: true, metrics: [], last_checked: NOW }),
    },
  ];
}

function install(w: World): World {
  mockedApiFetch.mockImplementation(routedApi(routes(w)) as unknown as typeof apiFetch);
  return w;
}

/** Every call made so far, as `METHOD path`. */
function calls(): string[] {
  return mockedApiFetch.mock.calls.map(([p, o]) => {
    const method = ((o as ApiFetchOptions | undefined)?.method ?? 'GET').toUpperCase();
    return `${method} ${String(p).split('?')[0]}`;
  });
}
const callsTo = (signature: string) => calls().filter((c) => c === signature).length;
/** The approval policy read the page makes on every flag page, which is not a flag environment route. */
const POLICY_READ = 'GET /api/v1/environments';
const anyEnvironmentRoute = () => calls().filter((c) => c.includes('/environments') && c !== POLICY_READ);
/** Every write so far, as `[METHOD path, body]`. */
function writes(): Array<[string, unknown]> {
  return mockedApiFetch.mock.calls
    .filter(([, o]) => ((o as ApiFetchOptions | undefined)?.method ?? 'GET').toUpperCase() !== 'GET')
    .map(([p, o]) => [`${String((o as ApiFetchOptions).method).toUpperCase()} ${String(p)}`, (o as ApiFetchOptions).json]);
}
const queriesTo = (path: string) =>
  mockedApiFetch.mock.calls
    .filter(([p, o]) => String(p) === path && ((o as ApiFetchOptions | undefined)?.method ?? 'GET') === 'GET')
    .map(([, o]) => (o as ApiFetchOptions | undefined)?.query);

/** The page in `env` (Production when left out), once the section has read what it reads. */
async function renderPage(env?: 'staging' | 'development'): Promise<HTMLElement> {
  mockRouter = makeRouter({ pathname: '/feature-flags/[id]', query: env ? { id: 'flag-1', env } : { id: 'flag-1' } });
  renderInAppRoot(
    <FlagEnvironmentProvider>
      <FeatureFlagDetailPage />
    </FlagEnvironmentProvider>,
  );
  await screen.findByTestId('flag-detail');
  const section = screen.getByTestId('flag-prerequisites-section');
  await waitFor(() => expect(within(section).queryByTestId('flag-prerequisites-loading')).toBeNull());
  return section;
}

const flagSelect = (n: number) => screen.getByLabelText(`Prerequisite ${n} flag`) as HTMLSelectElement;
const requiresSelect = (n: number) => screen.getByLabelText(`Prerequisite ${n} requires`) as HTMLSelectElement;
const addButton = () => screen.getByRole('button', { name: ADD_PREREQUISITE });
const saveButton = () => screen.getByTestId('flag-prerequisites-save');
const optionTexts = (select: HTMLSelectElement) => Array.from(select.options).map((o) => o.textContent);

/** Pick the option whose text is `label`. */
function pick(select: HTMLSelectElement, label: string) {
  const option = Array.from(select.options).find((o) => o.textContent === label);
  if (!option) throw new Error(`no option "${label}" in ${optionTexts(select).join(' | ')}`);
  fireEvent.change(select, { target: { value: option.value } });
}

async function add(): Promise<number> {
  const before = screen.queryAllByTestId('flag-prerequisite-row').length;
  fireEvent.click(addButton());
  await waitFor(() => expect(screen.queryAllByTestId('flag-prerequisite-row')).toHaveLength(before + 1));
  return before + 1;
}

async function save() {
  fireEvent.click(saveButton());
  await waitFor(() => expect(saveButton()).toHaveTextContent(SAVE_PREREQUISITES));
}

beforeEach(() => {
  mockedApiFetch.mockReset();
  mockAuth.mockReset();
  mockDemo = null;
  localStorage.clear();
  signIn('DEVELOPER');
});

// ---------------------------------------------------------------------------
// The mocks are what the API sends
// ---------------------------------------------------------------------------

it("mocks the prerequisites routes, the flag list and the settings read in the API's own shapes", async () => {
  const w = world({ stored: [{ key: 'new-checkout', is: 'on' }], requiredBy: ['checkout-banner'] });
  const api = routedApi(routes(w));
  expect(shapeErrors('FlagPrerequisites', await api(PREREQUISITES))).toEqual([]);
  expect(shapeErrors('FeatureFlagListResponse', await api('/api/v1/feature-flags', { query: { skip: 0, limit: 100 } }))).toEqual([]);
  const here = await api('/api/v1/environments/staging/feature-flag-settings', { query: { flag_id: ['flag-b'] } });
  expect(shapeErrors('EnvironmentFlagSettings', here)).toEqual([]);
  const body = { prerequisites: [{ key: 'new-checkout', is: 'on' }, { key: 'plan', value: 'team' }] };
  expect(shapeErrors('FlagPrerequisitesUpdate', body)).toEqual([]);
  expect(shapeErrors('FlagPrerequisites', await api(PREREQUISITES, { method: 'PUT', json: body }))).toEqual([]);
  // `is` is the constant "on": any other word is not the API's shape, sent or answered.
  expect(shapeErrors('FlagPrerequisitesUpdate', { prerequisites: [{ key: 'new-checkout', is: 'off' }] })).not.toEqual([]);
  expect(shapeErrors('FlagPrerequisites', { prerequisites: [{ key: 'new-checkout', is: 'off' }], required_by: [] })).not.toEqual([]);
  expect(
    shapeErrors('HTTPValidationError', {
      detail: [{ type: 'listed_twice', loc: ['body', 'prerequisites', 1, 'key'], msg: 'listed twice' }],
    }),
  ).toEqual([]);
});

// ---------------------------------------------------------------------------
// Reading
// ---------------------------------------------------------------------------

describe('the section, read', () => {
  it.each([
    ['ADMIN', true],
    ['DEVELOPER', true],
    ['ANALYST', false],
    ['VIEWER', false],
  ])('%s sees each prerequisite above Targeting Rules, each a link to its flag (controls: %s)', async (role, controls) => {
    signIn(role as string);
    install(
      world({
        page: pageFlag({ value_type: 'string', on_value: 'a', off_value: 'b', split: null }),
        stored: [{ key: 'new-checkout', is: 'on' }, { key: 'plan', value: 'team' }],
        requiredBy: ['checkout-banner'],
      }),
    );
    const section = await renderPage();
    // Between Split and Targeting Rules.
    const split = screen.getByTestId('flag-split-section');
    const targeting = screen.getByTestId('flag-targeting-section');
    expect(split.compareDocumentPosition(section) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(section.compareDocumentPosition(targeting) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(within(section).getByRole('heading', { level: 2, name: 'Prerequisites' })).toBeInTheDocument();
    expect(within(section).getByTestId('flag-prerequisites-intro')).toHaveTextContent(PREREQUISITES_INTRO);

    const rows = within(section).getAllByTestId(controls ? 'flag-prerequisite-row-text' : 'flag-prerequisite');
    expect(rows.map((r) => r.textContent)).toEqual(['new-checkout is on', 'plan serves "team"']);
    expect(within(section).getByRole('link', { name: 'new-checkout' })).toHaveAttribute('href', '/feature-flags/flag-b?env=production');
    expect(within(section).getByRole('link', { name: 'plan' })).toHaveAttribute('href', '/feature-flags/flag-p?env=production');
    expect(within(section).getByTestId('flag-prerequisite-of')).toHaveTextContent('Prerequisite of: checkout-banner');
    expect(within(section).getByRole('link', { name: 'checkout-banner' })).toHaveAttribute(
      'href',
      '/feature-flags/flag-d?env=production',
    );

    if (controls) {
      expect(addButton()).toBeInTheDocument();
      expect(saveButton()).toHaveAttribute('aria-disabled', 'true');
      expect(within(section).getAllByRole('combobox').length).toBeGreaterThan(0);
    } else {
      // Text and links only: no select, no button of any kind.
      expect(within(section).queryAllByRole('combobox')).toEqual([]);
      expect(within(section).queryAllByRole('button')).toEqual([]);
      expect(writes()).toEqual([]);
    }
  });

  it('a flag with no prerequisites says so, and reads no flag list', async () => {
    install(world());
    const section = await renderPage();
    expect(within(section).getByTestId('flag-prerequisites-empty')).toHaveTextContent(NO_PREREQUISITES);
    expect(callsTo(`GET ${PREREQUISITES}`)).toBe(1);
    expect(callsTo('GET /api/v1/feature-flags')).toBe(0);
  });

  it('Production, with a prerequisite and a flag that requires this one, reads no environment route', async () => {
    install(world({ stored: [{ key: 'new-checkout', is: 'on' }], requiredBy: ['checkout-banner'] }));
    const section = await renderPage();
    expect(within(section).getByRole('link', { name: 'new-checkout' })).toBeInTheDocument();
    // The list was read (so the line below is not vacuous), and nothing under /environments.
    expect(callsTo('GET /api/v1/feature-flags')).toBe(1);
    expect(callsTo(`GET ${PREREQUISITES}`)).toBe(1);
    expect(anyEnvironmentRoute()).toEqual([]);
  });

  it('Production reads the approval policy, and any other environment route still counts', async () => {
    install(world({ stored: [{ key: 'new-checkout', is: 'on' }] }));
    await renderPage();
    expect(callsTo(POLICY_READ)).toBeGreaterThan(0);
    expect(anyEnvironmentRoute()).toEqual([]);
    // The helper leaves out that one read and nothing else under /environments.
    for (const [method, path] of [
      ['PUT', '/api/v1/environments'],
      ['GET', '/api/v1/environments/staging'],
      ['GET', '/api/v1/feature-flags/flag-1/environments'],
    ]) {
      await Promise.resolve(mockedApiFetch(path, { method } as ApiFetchOptions)).catch(() => undefined);
    }
    expect(anyEnvironmentRoute()).toEqual([
      'PUT /api/v1/environments',
      'GET /api/v1/environments/staging',
      'GET /api/v1/feature-flags/flag-1/environments',
    ]);
  });

  describe('while an environment requires approval', () => {
    const REASON = "A flag's key, values, prerequisites, archiving and deletion apply in every environment and cannot be sent for approval yet, so they are refused while an environment requires approval (production). A superuser can turn approval off. Nothing was changed.";

    it('Add, Remove and Save are aria-disabled with the API\'s reason, and pressing them sends nothing', async () => {
      install(world({ stored: [{ key: 'new-checkout', is: 'on' }], approval: ['production'] }));
      const section = await renderPage();
      const reason = await within(section).findByTestId('flag-prerequisites-approval-reason');
      expect(reason).toHaveTextContent(REASON);
      const remove = within(section).getByTestId('flag-prerequisite-remove');
      for (const button of [addButton(), remove, saveButton()]) {
        expect(button).toHaveAttribute('aria-disabled', 'true');
        expect(button).toHaveAttribute('aria-describedby', reason.id);
      }
      const listReads = callsTo('GET /api/v1/feature-flags');
      fireEvent.click(addButton());
      fireEvent.click(remove);
      fireEvent.click(saveButton());
      await act(async () => {});
      expect(within(section).getAllByTestId('flag-prerequisite-row')).toHaveLength(1);
      expect(callsTo('GET /api/v1/feature-flags')).toBe(listReads);
      expect(writes()).toEqual([]);
    });

    it('a Save pressed after the policy arrives sends nothing, though the rows were made dirty before it was read', async () => {
      let open!: () => void;
      const w = world({ approval: ['production'], policyGate: new Promise<void>((resolve) => (open = resolve)) });
      install(w);
      const section = await renderPage();
      // The policy is still unread, so the section is as it is where nothing requires approval.
      expect(within(section).queryByTestId('flag-prerequisites-approval-reason')).toBeNull();
      expect(addButton()).not.toHaveAttribute('aria-disabled');
      fireEvent.click(addButton());
      await waitFor(() => expect(flagSelect(1)).toBeInTheDocument());
      pick(flagSelect(1), 'Plan (plan)');
      pick(requiresSelect(1), 'serves "team"');
      expect(saveButton()).not.toHaveAttribute('aria-disabled');
      expect(screen.getByTestId('flag-prerequisites-not-saved')).toBeInTheDocument();
      expect(writes()).toEqual([]);

      await act(async () => open());
      const reason = await within(section).findByTestId('flag-prerequisites-approval-reason');
      // The rows stay as the user made them, and Save is now refused: it was dirty, so only the guard stops it.
      expect(screen.getByTestId('flag-prerequisites-not-saved')).toBeInTheDocument();
      expect(saveButton()).toHaveAttribute('aria-disabled', 'true');
      expect(saveButton()).toHaveAttribute('aria-describedby', reason.id);
      fireEvent.click(saveButton());
      await act(async () => {});
      expect(writes()).toEqual([]);
      expect(callsTo(`PUT ${PREREQUISITES}`)).toBe(0);
    });

    it('names the protected environment, though it is not the one on screen', async () => {
      install(world({ approval: ['staging'] }));
      const section = await renderPage();
      expect(await within(section).findByTestId('flag-prerequisites-approval-reason')).toHaveTextContent('(staging)');
      expect(addButton()).toHaveAttribute('aria-disabled', 'true');
    });

    it('no environment requiring approval: no reason, and the controls are as they were', async () => {
      install(world({ stored: [{ key: 'new-checkout', is: 'on' }] }));
      const section = await renderPage();
      expect(within(section).queryByTestId('flag-prerequisites-approval-reason')).toBeNull();
      expect(addButton()).not.toHaveAttribute('aria-disabled');
      expect(within(section).getByTestId('flag-prerequisite-remove')).not.toHaveAttribute('aria-disabled');
    });
  });

  it.each([
    ['DEVELOPER', true],
    ['VIEWER', false],
  ])(
    'in Staging a %s reads the list with one settings read, as text and links (says to change it in Production: %s)',
    async (role, says) => {
      signIn(role as string);
      install(
        world({
          stored: [{ key: 'new-checkout', is: 'on' }, { key: 'plan', value: 'team' }],
          settings: { staging: { 'flag-b': ON_THERE } },
        }),
      );
      const section = await renderPage('staging');
      expect(within(section).getAllByTestId('flag-prerequisite').map((r) => r.textContent)).toEqual([
        'new-checkout is on',
        'plan serves "team"',
      ]);
      expect(within(section).getByRole('link', { name: 'new-checkout' })).toHaveAttribute('href', '/feature-flags/flag-b?env=staging');
      expect(within(section).queryAllByRole('combobox')).toEqual([]);
      expect(within(section).queryAllByRole('button')).toEqual([]);
      if (says) expect(within(section).getByTestId('flag-prerequisites-production-only')).toHaveTextContent(CHANGE_IN_PRODUCTION);
      else expect(within(section).queryByTestId('flag-prerequisites-production-only')).toBeNull();
      const reads = queriesTo('/api/v1/environments/staging/feature-flag-settings');
      expect(reads).toEqual([{ flag_id: ['flag-b', 'flag-p'] }]);
      expect(within(section).getAllByTestId('flag-prerequisite-held-off').map((l) => l.textContent)).toEqual([
        'Off for every user in Staging: its prerequisite plan is not configured there.',
      ]);
    },
  );

  it.each([
    [
      'off in Production',
      undefined,
      { flags: [SELF(), NEW_CHECKOUT({ status: 'inactive', is_active: false }), PLAN(), BANNER()] },
      'Off for every user in Production: its prerequisite new-checkout is off there.',
    ],
    [
      'not configured in Development',
      'development' as const,
      { settings: { development: { 'flag-p': ON_THERE } } },
      'Off for every user in Development: its prerequisite new-checkout is not configured there.',
    ],
    [
      'off in Staging',
      'staging' as const,
      { settings: { staging: { 'flag-b': { ...ON_THERE, status: 'inactive', is_active: false }, 'flag-p': ON_THERE } } },
      'Off for every user in Staging: its prerequisite new-checkout is off there.',
    ],
    [
      'archived, seen from Production',
      undefined,
      { flags: [SELF(), NEW_CHECKOUT({ status: 'archived', is_active: false }), PLAN(), BANNER()] },
      'Off for every user: its prerequisite new-checkout is archived.',
    ],
    [
      'archived, seen from Staging',
      'staging' as const,
      {
        flags: [SELF(), NEW_CHECKOUT({ status: 'archived', is_active: false }), PLAN(), BANNER()],
        settings: { staging: { 'flag-b': ON_THERE, 'flag-p': ON_THERE } },
      },
      'Off for every user: its prerequisite new-checkout is archived.',
    ],
  ])('says in text when a prerequisite is %s, and leaves the flag\'s own state as it is', async (_case, env, o, line) => {
    install(world({ stored: [{ key: 'new-checkout', is: 'on' }, { key: 'plan', value: 'pro' }], ...o }));
    const section = await renderPage(env);
    // One line, for the prerequisite that holds the flag off; plan is on there.
    expect(within(section).getAllByTestId('flag-prerequisite-held-off').map((l) => l.textContent)).toEqual([line]);
    expect(within(section).queryByRole('alert')).toBeNull();
    // The flag's own switch and pill say what it is set to.
    expect(screen.getByTestId('flag-status')).toHaveTextContent('On');
    expect(screen.getByTestId('flag-toggle')).toBeInTheDocument();
  });

  it('reads every page of the flag list: a prerequisite that is the 101st flag still links and is held off', async () => {
    const filler = Array.from({ length: 100 }, (_, i) => item(`flag-${i + 100}`, `filler-${i}`, `Filler ${i}`));
    install(
      world({
        flags: [...filler, NEW_CHECKOUT({ status: 'inactive', is_active: false })],
        stored: [{ key: 'new-checkout', is: 'on' }],
      }),
    );
    const section = await renderPage();
    expect(within(section).getByRole('link', { name: 'new-checkout' })).toHaveAttribute('href', '/feature-flags/flag-b?env=production');
    expect(within(section).getByTestId('flag-prerequisite-held-off')).toHaveTextContent(
      'Off for every user in Production: its prerequisite new-checkout is off there.',
    );
    expect(queriesTo('/api/v1/feature-flags')).toEqual([
      expect.objectContaining({ skip: 0, limit: 100 }),
      expect.objectContaining({ skip: 100, limit: 100 }),
    ]);
  });

  it('an API without prerequisites (the read answers 404 Not Found) hides the list and controls and says why', async () => {
    install(
      world({
        get: () => {
          throw new ApiError({ status: 404, detail: 'Not Found' });
        },
      }),
    );
    const section = await renderPage();
    expect(within(section).getByTestId('flag-prerequisites-old-api')).toHaveTextContent(NOT_SHOWN_OLDER_API);
    expect(within(section).queryByTestId('flag-prerequisites-intro')).toBeNull();
    expect(within(section).queryAllByRole('button')).toEqual([]);
    expect(within(section).queryByText(LOAD_FAILED)).toBeNull();
  });

  it("the flag route's own 404 is not an older API: it is a read that failed", async () => {
    install(
      world({
        get: () => {
          throw new ApiError({ status: 404, detail: 'Feature flag not found' });
        },
      }),
    );
    const section = await renderPage();
    expect(within(section).getByTestId('flag-prerequisites-load-error')).toHaveTextContent(LOAD_FAILED);
    expect(within(section).queryByText(NOT_SHOWN_OLDER_API)).toBeNull();
  });

  it('a read that failed, or has not answered, offers no Add, Remove or Save', async () => {
    install(
      world({
        get: () => {
          throw new ApiError({ status: 500, detail: 'Internal Server Error' });
        },
      }),
    );
    const failed = await renderPage();
    // A save over a list that never loaded would replace the stored one.
    expect(within(failed).queryAllByRole('button').map((b) => b.textContent)).toEqual([]);
    expect(within(failed).getByTestId('flag-prerequisites-load-error')).toHaveTextContent(LOAD_FAILED);
    expect(within(failed).queryByRole('alert')).toBeNull();
  });

  it('a read still pending offers no Add, Remove or Save', async () => {
    install(world({ get: () => new Promise(() => undefined) }));
    mockRouter = makeRouter({ pathname: '/feature-flags/[id]', query: { id: 'flag-1' } });
    renderInAppRoot(
      <FlagEnvironmentProvider>
        <FeatureFlagDetailPage />
      </FlagEnvironmentProvider>,
    );
    await screen.findByTestId('flag-detail');
    const section = screen.getByTestId('flag-prerequisites-section');
    expect(within(section).getByTestId('flag-prerequisites-loading')).toBeInTheDocument();
    expect(within(section).queryAllByRole('button')).toEqual([]);
  });

  it('a read-only demo shows text and links only', async () => {
    signIn('ADMIN');
    mockDemo = { account: null };
    install(world({ stored: [{ key: 'new-checkout', is: 'on' }] }));
    const section = await renderPage();
    expect(within(section).getByRole('link', { name: 'new-checkout' })).toBeInTheDocument();
    expect(within(section).queryAllByRole('combobox')).toEqual([]);
    expect(within(section).queryAllByRole('button')).toEqual([]);
  });
});

// ---------------------------------------------------------------------------
// Changing them in Production
// ---------------------------------------------------------------------------

describe('changing them in Production', () => {
  it('Add reads the flag list, adds a row and focuses its flag select: "name (key)", this flag disabled', async () => {
    install(world());
    await renderPage();
    expect(callsTo('GET /api/v1/feature-flags')).toBe(0);
    await add();
    expect(callsTo('GET /api/v1/feature-flags')).toBe(1);
    const select = flagSelect(1);
    expect(document.activeElement).toBe(select);
    expect(optionTexts(select)).toEqual([
      'Choose a flag',
      'Checkout banner (checkout-banner)',
      'Checkout v2 (checkout-v2)',
      'New checkout (new-checkout)',
      'Plan (plan)',
    ]);
    const disabled = Array.from(select.options).filter((o) => o.disabled).map((o) => o.textContent);
    expect(disabled).toEqual(['Checkout v2 (checkout-v2)']);
  });

  it("a string flag's row asks what it requires: is on, or a value it serves while on, never its off value", async () => {
    install(world());
    await renderPage();
    await add();
    pick(flagSelect(1), 'Plan (plan)');
    expect(optionTexts(requiresSelect(1))).toEqual(['is on', 'serves "pro"', 'serves "team"', 'serves "enterprise"']);
    // A boolean flag can only be required on: no second select.
    await add();
    pick(flagSelect(2), 'New checkout (new-checkout)');
    expect(screen.queryByLabelText('Prerequisite 2 requires')).toBeNull();
  });

  it('Save sends one PUT with the whole list; Not saved until then, Prerequisites saved. after', async () => {
    const w = install(world({ stored: [{ key: 'new-checkout', is: 'on' }] }));
    const section = await renderPage();
    // Nothing to save yet: aria-disabled, and a press sends nothing.
    expect(saveButton()).toHaveAttribute('aria-disabled', 'true');
    expect(within(section).queryByText(NOT_SAVED)).toBeNull();
    fireEvent.click(saveButton());
    expect(writes()).toEqual([]);

    await add();
    pick(flagSelect(2), 'Plan (plan)');
    pick(requiresSelect(2), 'serves "team"');
    expect(within(section).getByTestId('flag-prerequisites-not-saved')).toHaveTextContent(NOT_SAVED);
    expect(saveButton()).not.toHaveAttribute('aria-disabled');
    await save();

    expect(writes()).toHaveLength(1);
    const [[signature, body]] = writes();
    expect(signature).toBe(`PUT ${PREREQUISITES}`);
    expect(body).toEqual({ prerequisites: [{ key: 'new-checkout', is: 'on' }, { key: 'plan', value: 'team' }] });
    expect(shapeErrors('FlagPrerequisitesUpdate', body)).toEqual([]);
    expect(w.stored).toEqual([{ key: 'new-checkout', is: 'on' }, { key: 'plan', value: 'team' }]);
    const status = await within(section).findByRole('status');
    expect(status).toHaveTextContent(PREREQUISITES_SAVED);
    expect(within(section).queryByText(NOT_SAVED)).toBeNull();
    expect(saveButton()).toHaveAttribute('aria-disabled', 'true');
  });

  it('a stored value served only in Staging stays a choice, and a save sends it back as stored', async () => {
    install(world({ stored: [{ key: 'plan', value: 'staging-only' }] }));
    await renderPage();
    const requires = requiresSelect(1);
    expect(requires.selectedOptions[0].textContent).toBe('serves "staging-only"');
    // Unchanged: nothing to save.
    expect(saveButton()).toHaveAttribute('aria-disabled', 'true');
    await add();
    pick(flagSelect(2), 'New checkout (new-checkout)');
    await save();
    expect(writes()).toEqual([
      [
        `PUT ${PREREQUISITES}`,
        { prerequisites: [{ key: 'plan', value: 'staging-only' }, { key: 'new-checkout', is: 'on' }] },
      ],
    ]);
  });

  it('Remove moves focus to the next row, or to Add prerequisite; removing every row saves []', async () => {
    install(world({ stored: [{ key: 'new-checkout', is: 'on' }, { key: 'plan', value: 'team' }] }));
    const section = await renderPage();
    fireEvent.click(screen.getByRole('button', { name: 'Remove prerequisite new-checkout' }));
    expect(document.activeElement).toBe(flagSelect(1));
    expect(flagSelect(1).value).toBe('plan');
    fireEvent.click(screen.getByRole('button', { name: 'Remove prerequisite plan' }));
    expect(document.activeElement).toBe(addButton());
    expect(within(section).getByTestId('flag-prerequisites-empty')).toHaveTextContent(NO_PREREQUISITES);
    expect(within(section).getByText(NOT_SAVED)).toBeInTheDocument();
    await save();
    expect(writes()).toEqual([[`PUT ${PREREQUISITES}`, { prerequisites: [] }]]);
  });

  it('at 10 rows Add is aria-disabled, with the limit described', async () => {
    const flags = Array.from({ length: 11 }, (_, i) => item(`flag-${i + 100}`, `gate-${i}`, `Gate ${i}`));
    const stored: FlagPrerequisite[] = flags.slice(0, 9).map((f) => ({ key: f.key, is: 'on' }));
    install(world({ flags: [SELF(), ...flags], stored }));
    await renderPage();
    expect(addButton()).not.toHaveAttribute('aria-disabled');
    await add();
    pick(flagSelect(10), 'Gate 9 (gate-9)');
    expect(addButton()).toHaveAttribute('aria-disabled', 'true');
    const hint = document.getElementById(addButton().getAttribute('aria-describedby') ?? '');
    expect(hint).toHaveTextContent(AT_MOST_TEN);
    fireEvent.click(addButton());
    await act(async () => undefined);
    expect(screen.getAllByTestId('flag-prerequisite-row')).toHaveLength(10);
  });

  it("the page's Save never sends prerequisites, and keeps rows not yet saved", async () => {
    signIn('ADMIN');
    install(world({ stored: [{ key: 'new-checkout', is: 'on' }] }));
    const section = await renderPage();
    await add();
    pick(flagSelect(2), 'Plan (plan)');
    fireEvent.change(screen.getByTestId('rollout-percentage'), { target: { value: '60' } });
    fireEvent.click(screen.getByTestId('save-flag'));
    await screen.findByTestId('save-success');

    const sent = writes();
    expect(sent.map(([signature]) => signature)).toEqual(['PUT /api/v1/feature-flags/flag-1']);
    expect(sent[0][1]).toEqual({ rollout_percentage: 60 });
    expect(sent[0][1]).not.toHaveProperty('prerequisites');
    // The section's rows are as the user left them, and still not saved.
    expect(within(section).getAllByTestId('flag-prerequisite-row')).toHaveLength(2);
    expect(flagSelect(2).value).toBe('plan');
    expect(within(section).getByText(NOT_SAVED)).toBeInTheDocument();
  });

  it('a row with no flag chosen is refused at its row, and nothing is sent', async () => {
    install(world());
    await renderPage();
    await add();
    fireEvent.click(saveButton());
    const error = await screen.findByTestId('flag-prerequisite-error');
    expect(error).toHaveTextContent(CHOOSE_A_FLAG_FIRST);
    expect(flagSelect(1)).toHaveAttribute('aria-invalid', 'true');
    expect(flagSelect(1).getAttribute('aria-describedby')).toBe(error.id);
    expect(document.activeElement).toBe(flagSelect(1));
    expect(writes()).toEqual([]);
  });
});

// ---------------------------------------------------------------------------
// Refusals: shown, never "saved", the rows kept
// ---------------------------------------------------------------------------

describe('a save the API refuses', () => {
  /** Two new rows (new-checkout on, plan serving "team"), then Save, answered by `refuse`. */
  async function refusedSave(refuse: () => never): Promise<HTMLElement> {
    install(world({ put: refuse }));
    const section = await renderPage();
    await add();
    pick(flagSelect(1), 'New checkout (new-checkout)');
    await add();
    pick(flagSelect(2), 'Plan (plan)');
    pick(requiresSelect(2), 'serves "team"');
    await save();
    expect(writes()).toHaveLength(1);
    // Never "saved", and the rows as the user left them.
    expect(within(section).queryByText(PREREQUISITES_SAVED)).toBeNull();
    expect(within(section).getAllByTestId('flag-prerequisite-row')).toHaveLength(2);
    expect(within(section).getByText(NOT_SAVED)).toBeInTheDocument();
    return section;
  }

  it("a 422 puts each entry's message at its row, with focus on its field", async () => {
    const detail = [
      { type: 'value_not_served', loc: ['body', 'prerequisites', 1, 'value'], msg: 'the flag does not serve this value in any environment now' },
    ];
    expect(shapeErrors('HTTPValidationError', { detail })).toEqual([]);
    const section = await refusedSave(() => {
      throw new ApiError({ status: 422, detail });
    });
    const error = within(section).getByTestId('flag-prerequisite-error');
    expect(error).toHaveTextContent('the flag does not serve this value in any environment now');
    expect(within(section).getAllByTestId('flag-prerequisite-row')[1]).toContainElement(error);
    expect(requiresSelect(2)).toHaveAttribute('aria-invalid', 'true');
    expect(requiresSelect(2).getAttribute('aria-describedby')).toBe(error.id);
    expect(flagSelect(1)).not.toHaveAttribute('aria-invalid');
    expect(document.activeElement).toBe(requiresSelect(2));
  });

  it('a 422 for the list as a whole is shown in the section', async () => {
    const section = await refusedSave(() => {
      throw new ApiError({
        status: 422,
        detail: [{ type: 'too_long', loc: ['body', 'prerequisites'], msg: 'List should have at most 10 items after validation, not 11' }],
      });
    });
    expect(within(section).getByTestId('flag-prerequisites-error')).toHaveTextContent(
      'List should have at most 10 items after validation, not 11',
    );
  });

  it("a 409 shows the answer's message as an alert", async () => {
    const message =
      'These prerequisites would make a cycle (checkout-v2 → new-checkout → checkout-v2): a flag cannot require itself, directly or through other flags.';
    const section = await refusedSave(() => {
      throw new ApiError({
        status: 409,
        detail: { code: 'prerequisite_cycle', message, path: ['checkout-v2', 'new-checkout', 'checkout-v2'] },
      });
    });
    expect(within(section).getByRole('alert')).toHaveTextContent(message);
  });

  it.each([
    [
      'its sentence while an environment requires approval',
      "A flag's key, values, prerequisites, archiving and deletion apply in every environment and cannot be sent for approval yet, so they are refused while an environment requires approval (production). A superuser can turn approval off. Nothing was changed.",
      "A flag's key, values, prerequisites, archiving and deletion apply in every environment and cannot be sent for approval yet, so they are refused while an environment requires approval (production). A superuser can turn approval off. Nothing was changed.",
    ],
    ['its role sentence', 'Not enough permissions to update this feature flag', 'Not enough permissions to update this feature flag'],
    ['no sentence', { reason: 'refused' }, CANNOT_CHANGE],
  ])('a 403 with %s shows that, never "saved"', async (_case, detail, shown) => {
    const section = await refusedSave(() => {
      throw new ApiError({ status: 403, detail });
    });
    expect(within(section).getByRole('alert')).toHaveTextContent(shown as string);
  });

  it.each([
    ['Not Found', NOT_SAVED_OLDER_API],
    ['Feature flag not found', 'Feature flag not found'],
  ])('a 404 %s says %s', async (detail, shown) => {
    const section = await refusedSave(() => {
      throw new ApiError({ status: 404, detail });
    });
    expect(within(section).getByRole('alert')).toHaveTextContent(shown);
  });

  it.each([
    ['a 500', new ApiError({ status: 500, detail: "Could not update the feature flag's prerequisites" })],
    ['no answer', new ApiError({ status: 0, detail: null, message: 'Could not reach the API.' })],
  ])("%s shows the error's message", async (_case, err) => {
    const section = await refusedSave(() => {
      throw err;
    });
    expect(within(section).getByRole('alert')).toHaveTextContent(err.message);
  });
});

// ---------------------------------------------------------------------------
// Never a change the server did not make
// ---------------------------------------------------------------------------

describe('the section never shows a change the server did not make', () => {
  const APPROVALS_SENTENCE =
    "A flag's key, values, prerequisites, archiving and deletion apply in every environment and cannot be sent for approval yet, so they are refused while an environment requires approval (production). A superuser can turn approval off. Nothing was changed.";
  const byKey = (a: FlagPrerequisite, b: FlagPrerequisite) => (a.key < b.key ? -1 : a.key > b.key ? 1 : 0);

  it('a save answered 200, then a change refused with 403: "saved" goes, the sentence shows, the rows stay', async () => {
    let refuse = false;
    const w = world();
    w.put = (body) => {
      expect(shapeErrors('FlagPrerequisitesUpdate', body)).toEqual([]);
      if (refuse) throw new ApiError({ status: 403, detail: APPROVALS_SENTENCE });
      w.stored = [...(body as { prerequisites: FlagPrerequisite[] }).prerequisites].sort(byKey);
      const answer = { prerequisites: w.stored, required_by: [] };
      expect(shapeErrors('FlagPrerequisites', answer)).toEqual([]);
      return answer;
    };
    install(w);
    const section = await renderPage();
    await add();
    pick(flagSelect(1), 'New checkout (new-checkout)');
    await save();
    expect(await within(section).findByRole('status')).toHaveTextContent(PREREQUISITES_SAVED);

    refuse = true;
    await add();
    pick(flagSelect(2), 'Plan (plan)');
    pick(requiresSelect(2), 'serves "team"');
    await save();
    expect(within(section).queryByText(PREREQUISITES_SAVED)).toBeNull();
    expect(within(section).queryByRole('status')).toBeNull();
    expect(within(section).getByRole('alert')).toHaveTextContent(APPROVALS_SENTENCE);
    expect(within(section).getAllByTestId('flag-prerequisite-row')).toHaveLength(2);
    expect(within(section).getByText(NOT_SAVED)).toBeInTheDocument();
    expect(w.stored).toEqual([{ key: 'new-checkout', is: 'on' }]);
    expect(writes().map(([, body]) => body)).toEqual([
      { prerequisites: [{ key: 'new-checkout', is: 'on' }] },
      { prerequisites: [{ key: 'new-checkout', is: 'on' }, { key: 'plan', value: 'team' }] },
    ]);
    // Back to the stored list: nothing to save, and a press sends nothing.
    fireEvent.click(screen.getByRole('button', { name: 'Remove prerequisite plan' }));
    expect(saveButton()).toHaveAttribute('aria-disabled', 'true');
    fireEvent.click(saveButton());
    await act(async () => undefined);
    expect(writes()).toHaveLength(2);
  });

  it('the list answers but the flag list read fails: no control, and nothing is sent', async () => {
    const w = world({ stored: [{ key: 'new-checkout', is: 'on' }], requiredBy: ['checkout-banner'] });
    const failingList: Route = {
      path: '/api/v1/feature-flags',
      handler: () => {
        throw new ApiError({ status: 500, detail: 'Internal Server Error' });
      },
    };
    mockedApiFetch.mockImplementation(routedApi([failingList, ...routes(w)]) as unknown as typeof apiFetch);
    const section = await renderPage();
    expect(within(section).getByTestId('flag-prerequisites-load-error')).toHaveTextContent(LOAD_FAILED);
    expect(within(section).queryAllByRole('button')).toEqual([]);
    expect(within(section).queryAllByRole('combobox')).toEqual([]);
    expect(within(section).queryByText(PREREQUISITES_SAVED)).toBeNull();
    expect(writes()).toEqual([]);
  });

  it('on an empty list, Add whose flag list read gets no answer offers nothing more and sends nothing', async () => {
    let fail = false;
    const w = world();
    const list: Route = {
      path: '/api/v1/feature-flags',
      handler: () => {
        if (fail) throw new ApiError({ status: 0, detail: null, message: 'Could not reach the API.' });
        return { items: w.flags, total: w.flags.length, skip: 0, limit: 100, stale_days: 30, evaluations_seen: true };
      },
    };
    mockedApiFetch.mockImplementation(routedApi([list, ...routes(w)]) as unknown as typeof apiFetch);
    const section = await renderPage();
    fail = true;
    fireEvent.click(addButton());
    await waitFor(() => expect(within(section).getByTestId('flag-prerequisites-load-error')).toBeInTheDocument());
    expect(within(section).queryAllByRole('button')).toEqual([]);
    expect(within(section).queryByText(PREREQUISITES_SAVED)).toBeNull();
    expect(writes()).toEqual([]);
  });

  it('a 422 at a row that was not sent, then a 409 for too deep a chain, show as text; never saved, the row kept', async () => {
    const tooDeep =
      'These prerequisites would make a chain of 4 links (checkout-v2 → new-checkout → plan → gate → beta): a chain of prerequisites has at most 3 links.';
    const answers: Array<() => never> = [
      () => {
        throw new ApiError({
          status: 422,
          detail: [{ type: 'unknown_flag', loc: ['body', 'prerequisites', 7, 'key'], msg: 'no flag has this key' }],
        });
      },
      () => {
        throw new ApiError({
          status: 409,
          detail: {
            code: 'prerequisite_too_deep',
            message: tooDeep,
            path: ['checkout-v2', 'new-checkout', 'plan', 'gate', 'beta'],
          },
        });
      },
    ];
    const w = world();
    w.put = () => (answers.shift() as () => never)();
    install(w);
    const section = await renderPage();
    await add();
    pick(flagSelect(1), 'New checkout (new-checkout)');
    await save();
    expect(within(section).getByRole('alert')).toHaveTextContent('no flag has this key');
    expect(within(section).queryByText(PREREQUISITES_SAVED)).toBeNull();
    await save();
    expect(within(section).getByRole('alert')).toHaveTextContent(tooDeep);
    expect(within(section).queryByText(PREREQUISITES_SAVED)).toBeNull();
    expect(within(section).getAllByTestId('flag-prerequisite-row')).toHaveLength(1);
    expect(within(section).getByText(NOT_SAVED)).toBeInTheDocument();
    expect(writes()).toHaveLength(2);
    expect(w.stored).toEqual([]);
  });
});

// ---------------------------------------------------------------------------
// Accessibility
// ---------------------------------------------------------------------------

describe('accessibility of the section (axe-core in jsdom)', () => {
  const axeOptions: axe.RunOptions = { rules: { 'color-contrast': { enabled: false } } };
  async function expectNoViolations(section: HTMLElement) {
    const result = await axe.run(section, axeOptions);
    expect(result.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(' ')).join(', ')}`)).toEqual([]);
  }

  it('editing, with a refusal at a row', async () => {
    install(
      world({
        stored: [{ key: 'plan', value: 'team' }],
        requiredBy: ['checkout-banner'],
        put: () => {
          throw new ApiError({
            status: 422,
            detail: [{ type: 'listed_twice', loc: ['body', 'prerequisites', 1, 'key'], msg: 'listed twice' }],
          });
        },
      }),
    );
    const section = await renderPage();
    await add();
    pick(flagSelect(2), 'Plan (plan)');
    await save();
    await screen.findByTestId('flag-prerequisite-error');
    await expectNoViolations(section);
  });

  it('read-only, with a line that holds the flag off', async () => {
    signIn('VIEWER');
    install(
      world({
        flags: [SELF(), NEW_CHECKOUT({ status: 'inactive', is_active: false }), PLAN(), BANNER()],
        stored: [{ key: 'new-checkout', is: 'on' }],
        requiredBy: ['checkout-banner'],
      }),
    );
    const section = await renderPage();
    await expectNoViolations(section);
  });
});
