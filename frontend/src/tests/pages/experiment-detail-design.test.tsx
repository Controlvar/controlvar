/**
 * The experiment page's "Edit variants and metrics" (#1453): a draft's
 * variants and metrics, saved with one `PUT /api/v1/experiments/{id}` of
 * exactly `{variants, metrics}`.
 *
 * The update REPLACES both lists in one commit: a variant or a metric left
 * out is deleted, and a field left out of an item is reset to its default,
 * with a 200 (`minimum_sample_size` to 100, `expected_effect` to null, ...).
 * So the gates here are on the exact body: every item, every time (QA #5),
 * and every field, held to the OpenAPI snapshot's own schema (QA #6). The one
 * exception is `visual_changes` (#1545): a variant sent without it keeps the
 * page changes stored for the variant of the same name, so the dashboard sends
 * it only for a renamed variant of a visual experiment (as the page read it,
 * null included), which would otherwise lose its own; every other variant
 * leaves it out, so a copy read with the page cannot overwrite a later save.
 *
 * Every case renders the page module itself, with `apiFetch` mocked and a
 * RESOLVED user (a null user is offered everything, so a role case rendered
 * without one would pass for the wrong reason).
 */
import React from 'react';
import fs from 'fs';
import path from 'path';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import axe from 'axe-core';
import ExperimentDetailPage from '@/pages/experiments/[id]';
import { ApiError, ApiFetchOptions, apiFetch } from '@/services/api';
import { Experiment, ExperimentStatus } from '@/types/experiments';
import {
  DESIGN_SAVED,
  EDIT_NOTE,
  ERROR_COPY,
  UNREACHABLE,
} from '@/components/experiments/ExperimentManageSection';
import {
  DESIGN_HEADING,
  DESIGN_NOTE,
  DESIGN_SEQUENTIAL_NOTE,
} from '@/components/experiments/ExperimentDesignForm';
import {
  checkMetrics,
  checkVariants,
  formStateFromExperiment,
  ONE_CONTROL,
  ONE_PRIMARY,
  TWO_VARIANTS,
} from '@/components/experiments/new/formState';
import { apiError, makeRouter, routedApi } from './helpers/apiMock';

jest.mock('@/services/api', () => ({
  ...jest.requireActual('@/services/api'),
  apiFetch: jest.fn(),
}));

const mockRouter = makeRouter({ pathname: '/experiments/[id]', query: { id: 'exp-1' } });
jest.mock('next/router', () => ({ useRouter: () => mockRouter }));

jest.mock('next/head', () => {
  const Head = ({ children }: { children: React.ReactNode }) => <>{children}</>;
  Head.displayName = 'MockHead';
  return Head;
});

const mockUseAuth = jest.fn();
jest.mock('@/contexts/AuthContext', () => ({ useAuth: () => mockUseAuth() }));

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;

const STAMPS = { experiment_id: 'exp-1', created_at: '2026-10-01T10:00:00', updated_at: '2026-10-01T10:00:00' };

/**
 * Three variants and two metrics, with every `VariantBase` and `MetricBase`
 * field away from its default (`is_control` and `is_primary` can be only on
 * one item each).
 */
const FULL: Experiment = {
  id: 'exp-1',
  name: 'Checkout button colour',
  key: 'checkout-button-colour',
  description: 'Blue vs green CTA',
  hypothesis: 'Blue converts better',
  experiment_type: 'a_b',
  status: 'draft',
  targeting_rules: null,
  tags: null,
  owner_id: 'someone-else',
  start_date: null,
  end_date: null,
  created_at: '2026-09-01T10:00:00Z',
  updated_at: '2026-09-01T10:00:00Z',
  sequential_testing_enabled: false,
  variants: [
    {
      id: 'v-1',
      name: 'Control',
      description: 'The page as it is',
      is_control: true,
      traffic_allocation: 34,
      configuration: { color: 'grey', layout: { columns: 2 } },
      ...STAMPS,
    },
    {
      id: 'v-2',
      name: 'Blue CTA',
      description: 'A blue button',
      is_control: false,
      traffic_allocation: 33,
      configuration: { color: 'blue' },
      ...STAMPS,
    },
    {
      id: 'v-3',
      name: 'Green CTA',
      description: 'A green button',
      is_control: false,
      traffic_allocation: 33,
      configuration: { color: 'green', label: 'Été ✓' },
      ...STAMPS,
    },
  ],
  metrics: [
    {
      id: 'm-1',
      name: 'Revenue',
      description: 'Order value',
      event_name: 'purchase',
      metric_type: 'revenue',
      is_primary: true,
      aggregation_method: 'sum',
      minimum_sample_size: 500,
      expected_effect: 0.1,
      event_value_path: 'amount',
      lower_is_better: true,
      conversion_window_hours: 168,
      guardrail: {
        max_harm_percent: 2,
        action: 'alert',
        min_users: 500,
        state: 'no_breach',
        reason: null,
        checked_at: '2026-12-01T06:00:00+00:00',
        reading: { margin: 0.2 },
        acted_at: null,
        action_result: null,
      },
      library_metric_id: 'lib-revenue',
      delay_hours: null,
      lookback_hours: null,
      definition: null,
      ...STAMPS,
    },
    {
      id: 'm-2',
      name: 'Errors',
      description: 'Client errors',
      event_name: 'error',
      metric_type: 'count',
      is_primary: false,
      aggregation_method: 'median',
      minimum_sample_size: 250,
      expected_effect: 0.03,
      event_value_path: 'count',
      lower_is_better: true,
      conversion_window_hours: 36,
      guardrail: null,
      library_metric_id: null,
      delay_hours: null,
      lookback_hours: null,
      definition: null,
      ...STAMPS,
    },
  ],
};

const experiment = (overrides: Partial<Experiment> = {}): Experiment => ({ ...FULL, ...overrides });

/** The library metric FULL's first metric links to. */
const LIBRARY_REVENUE = {
  id: 'lib-revenue',
  name: 'Revenue per user',
  description: 'Order value',
  event_name: 'purchase',
  metric_type: 'revenue',
  lower_is_better: true,
  conversion_window_hours: 168,
  archived: false,
  archived_at: null,
  experiment_count: 1,
  created_at: '2026-09-01T10:00:00Z',
  updated_at: '2026-09-01T10:00:00Z',
};

/**
 * A stored item as the body sends it back: the server's own fields gone, and
 * a metric's guardrail as its three settings (its last check is the server's).
 */
function asSent<
  T extends { id: string; experiment_id?: string; created_at?: string; updated_at?: string; guardrail?: unknown },
>(item: T) {
  const { id, experiment_id, created_at, updated_at, ...rest } = item;
  if (!('guardrail' in item)) return rest;
  const guardrail = item.guardrail as { max_harm_percent: number; action: string; min_users: number } | null;
  return {
    ...rest,
    guardrail: guardrail
      ? { max_harm_percent: guardrail.max_harm_percent, action: guardrail.action, min_users: guardrail.min_users }
      : null,
  };
}

const as = (role: string, extra: Record<string, unknown> = {}) => ({
  id: 'user-1',
  email: `${role.toLowerCase()}@demo.com`,
  username: role.toLowerCase(),
  role,
  is_superuser: false,
  ...extra,
});

function signIn(user: Record<string, unknown>) {
  mockUseAuth.mockReturnValue({ user, status: 'authenticated' });
}

/** Text the server might send, which must never reach the page. */
const PLANTED = 'Traceback (most recent call last): sqlalchemy.exc.PLANTED-1453';

type Put = (body: Record<string, unknown>) => unknown;

/** The answer a real PUT gives: the lists as sent, with new ids. */
const stored = (current: Experiment, body: Record<string, unknown>): Experiment => ({
  ...current,
  variants: ((body.variants as object[]) ?? []).map((v, i) => ({ ...(v as object), id: `v-new-${i}`, ...STAMPS })) as Experiment['variants'],
  metrics: ((body.metrics as object[]) ?? []).map((m, i) => ({ ...(m as object), id: `m-new-${i}`, ...STAMPS })) as Experiment['metrics'],
});

function install(current: Experiment, put?: Put, get?: () => unknown) {
  mockedApiFetch.mockImplementation(
    routedApi([
      { path: '/api/v1/experiments/exp-1', handler: () => (get ? get() : current) },
      {
        method: 'PUT',
        path: '/api/v1/experiments/exp-1',
        handler: (_p, o) => {
          const body = o.json as Record<string, unknown>;
          return put ? put(body) : stored(current, body);
        },
      },
      // #1452's rows on the same page: the eligibility reads, for a user who may create experiments.
      { path: '/api/v1/holdout', handler: () => null },
      // #2213's lines on the same page: FULL links one metric, so the page reads the library once for it.
      {
        path: '/api/v1/metric-library/uses',
        handler: () => ({
          items: [
            {
              experiment_id: 'exp-1',
              experiment_name: current.name,
              experiment_status: current.status,
              metric_id: 'm-1',
              metric_name: 'Revenue',
              library_metric_id: 'lib-revenue',
              delay_hours: null,
              lookback_hours: null,
              differing_fields: [],
            },
          ],
          total: 1,
        }),
      },
      { path: '/api/v1/metric-library/lib-revenue', handler: () => LIBRARY_REVENUE },
    ]) as unknown as typeof apiFetch,
  );
}

async function renderPage(current: Experiment = experiment(), put?: Put) {
  install(current, put);
  const view = render(<ExperimentDetailPage />);
  await screen.findByTestId('experiment-detail');
  return view;
}

const callsTo = (method: string) =>
  mockedApiFetch.mock.calls.filter(([, o]) => (o?.method ?? 'GET').toUpperCase() === method);
const puts = () => callsTo('PUT');
const putBody = (n = 0) => puts()[n][1]?.json as { variants: Record<string, unknown>[]; metrics: Record<string, unknown>[] };

async function openDesign(current: Experiment = experiment(), put?: Put) {
  await renderPage(current, put);
  fireEvent.click(screen.getByTestId('experiment-edit-variants'));
  return screen.getByTestId('design-form');
}

const type = (id: string, value: string) => fireEvent.change(screen.getByTestId(id), { target: { value } });
const save = () => fireEvent.click(screen.getByTestId('design-save'));

let confirmSpy: jest.SpyInstance;

beforeEach(() => {
  mockedApiFetch.mockReset();
  mockRouter.push.mockClear();
  signIn(as('ADMIN'));
  confirmSpy = jest.spyOn(window, 'confirm').mockImplementation(() => true);
});

afterEach(() => {
  expect(confirmSpy).not.toHaveBeenCalled();
  confirmSpy.mockRestore();
});

// ---------------------------------------------------------------------------
// Who is offered it, on which experiment (QA #1, #2, #9, #27)
// ---------------------------------------------------------------------------

describe('who is offered Edit variants and metrics', () => {
  it.each<[string, Record<string, unknown>]>([
    ['ADMIN', as('ADMIN')],
    ['DEVELOPER', as('DEVELOPER')],
    ['superuser VIEWER', as('VIEWER', { is_superuser: true })],
  ])('%s gets it on a draft, after Edit details', async (_n, user) => {
    signIn(user);
    await renderPage();
    const button = screen.getByTestId('experiment-edit-variants');
    expect(button).toHaveTextContent(DESIGN_HEADING);
    const ids = Array.from(
      within(screen.getByTestId('experiment-manage')).getAllByRole('button'),
    ).map((b) => b.dataset.testid);
    // Schedule (#1454) sits before Edit details.
    expect(ids).toEqual([
      'experiment-clone',
      'experiment-schedule',
      'experiment-edit-details',
      'experiment-edit-variants',
      'experiment-delete',
    ]);
  });

  it.each(['ANALYST', 'VIEWER'])('%s is offered nothing, and the page sends no change', async (role) => {
    signIn(as(role));
    await renderPage();
    expect(screen.queryByTestId('experiment-edit-variants')).toBeNull();
    expect(screen.queryByTestId('design-form')).toBeNull();
    // The read-only cards are what they read.
    expect(screen.getByTestId('variants-table')).toBeInTheDocument();
    expect(mockedApiFetch.mock.calls.filter(([, o]) => (o?.method ?? 'GET') !== 'GET')).toEqual([]);
    // The experiment, and the library once for FULL's one linked metric (#2213): a read, never a change.
    expect(callsTo('GET').map(([p]) => p)).toEqual([
      '/api/v1/experiments/exp-1',
      '/api/v1/metric-library/uses',
      '/api/v1/metric-library/lib-revenue',
    ]);
  });

  const LATER: ExperimentStatus[] = ['active', 'paused', 'completed', 'archived'];
  it.each(LATER)('a superuser is not offered it on a %s experiment', async (status) => {
    signIn(as('ADMIN', { is_superuser: true }));
    await renderPage(experiment({ status }));
    expect(screen.queryByTestId('experiment-edit-variants')).toBeNull();
    expect(screen.getByTestId('variants-table')).toBeInTheDocument();
  });

  it('is absent while the experiment loads, and when it cannot be loaded', async () => {
    let release: (value: Experiment) => void = () => undefined;
    mockedApiFetch.mockImplementation(
      routedApi([
        {
          path: '/api/v1/experiments/exp-1',
          handler: () => new Promise<Experiment>((resolve) => (release = resolve)),
        },
        { path: '/api/v1/holdout', handler: () => null },
      ]) as unknown as typeof apiFetch,
    );
    const view = render(<ExperimentDetailPage />);
    expect(await screen.findByTestId('experiment-loading')).toBeInTheDocument();
    expect(screen.queryByTestId('experiment-edit-variants')).toBeNull();
    release(experiment());
    expect(await screen.findByTestId('experiment-edit-variants')).toBeInTheDocument();
    view.unmount();

    install(experiment(), undefined, () => {
      throw apiError(500, PLANTED);
    });
    render(<ExperimentDetailPage />);
    expect(await screen.findByTestId('experiment-error')).toBeInTheDocument();
    expect(screen.queryByTestId('experiment-edit-variants')).toBeNull();
  });

  it('a draft that starts while the form is open loses the form, and the cards come back', async () => {
    await renderPage();
    mockedApiFetch.mockImplementation(
      routedApi([
        { path: '/api/v1/experiments/exp-1', handler: () => experiment() },
        { method: 'POST', path: '/api/v1/experiments/exp-1/start', handler: () => experiment({ status: 'active' }) },
        { path: '/api/v1/holdout', handler: () => null },
      ]) as unknown as typeof apiFetch,
    );
    fireEvent.click(screen.getByTestId('experiment-edit-variants'));
    expect(screen.queryByTestId('experiment-design-cards')).toBeNull();
    // The page takes the answer of a lifecycle action as the experiment.
    fireEvent.click(screen.getByTestId('action-start'));
    await waitFor(() => expect(screen.getByTestId('experiment-status')).toHaveTextContent('Active'));
    expect(screen.queryByTestId('design-form')).toBeNull();
    expect(screen.getByTestId('experiment-design-cards')).toBeInTheDocument();
    expect(puts()).toEqual([]);
  });
});

// ---------------------------------------------------------------------------
// The form
// ---------------------------------------------------------------------------

describe('the form', () => {
  it('stands in for the read-only cards, seeded with every variant and metric', async () => {
    await openDesign();
    expect(screen.queryByTestId('experiment-design-cards')).toBeNull();
    expect(screen.queryByTestId('variants-table')).toBeNull();
    const form = screen.getByTestId('design-form');
    expect(within(form).getByRole('heading', { level: 2, name: DESIGN_HEADING })).toBeInTheDocument();
    expect(screen.getByTestId('design-note')).toHaveTextContent(DESIGN_NOTE);
    expect([0, 1, 2].map((i) => (screen.getByTestId(`variant-name-${i}`) as HTMLInputElement).value)).toEqual([
      'Control',
      'Blue CTA',
      'Green CTA',
    ]);
    expect([0, 1, 2].map((i) => (screen.getByTestId(`variant-allocation-${i}`) as HTMLInputElement).value)).toEqual([
      '34',
      '33',
      '33',
    ]);
    expect(screen.getByTestId('variant-control-0')).toBeChecked();
    // A stored configuration opens as indented JSON.
    expect(screen.getByTestId('variant-configuration-1')).toHaveValue('{\n  "color": "blue"\n}');
    expect((screen.getByTestId('metric-name-1') as HTMLInputElement).value).toBe('Errors');
    expect(screen.getByTestId('metric-type-0')).toHaveValue('revenue');
    expect(screen.getByTestId('metric-primary-0')).toBeChecked();
    expect(screen.getByTestId('metric-lower-is-better-1')).toBeChecked();
    expect(screen.queryByTestId('design-sequential-note')).toBeNull();
    expect(puts()).toEqual([]);
  });

  it('says which treatment sequential testing compares, when it is on', async () => {
    await openDesign(experiment({ sequential_testing_enabled: true }));
    expect(screen.getByTestId('design-sequential-note')).toHaveTextContent(DESIGN_SEQUENTIAL_NOTE);
  });

  it('Cancel sends nothing, brings the cards back and returns focus to the button', async () => {
    await openDesign();
    type('variant-name-1', 'Changed');
    fireEvent.click(screen.getByTestId('design-cancel'));
    expect(screen.queryByTestId('design-form')).toBeNull();
    expect(screen.getByTestId('variants-table')).toBeInTheDocument();
    expect(screen.getByTestId('experiment-edit-variants')).toHaveFocus();
    expect(puts()).toEqual([]);
  });

  it('nothing changed sends nothing and closes the form', async () => {
    await openDesign();
    save();
    await waitFor(() => expect(screen.queryByTestId('design-form')).toBeNull());
    expect(puts()).toEqual([]);
    expect(screen.getByTestId('experiment-edit-variants')).toHaveFocus();
  });

  it('saves, says so, and the cards show the answer', async () => {
    await openDesign(experiment(), (body) => ({
      ...stored(FULL, body),
      variants: stored(FULL, body).variants.map((v, i) => (i === 1 ? { ...v, name: 'As the server stored it' } : v)),
    }));
    type('variant-name-1', 'Blue button');
    save();
    expect(screen.getByTestId('design-save')).toHaveTextContent('Saving…');
    const status = await screen.findByTestId('design-saved');
    expect(status).toHaveTextContent(DESIGN_SAVED);
    expect(status).toHaveAttribute('role', 'status');
    expect(screen.queryByTestId('design-form')).toBeNull();
    expect(screen.getByTestId('variants-table')).toHaveTextContent('As the server stored it');
    expect(screen.getByTestId('experiment-edit-variants')).toHaveFocus();
    expect(puts()).toHaveLength(1);
  });

  it('the details form now points to this one', async () => {
    await renderPage();
    fireEvent.click(screen.getByTestId('experiment-edit-details'));
    const form = screen.getByTestId('manage-edit-form');
    expect(form).toHaveTextContent(EDIT_NOTE);
    expect(form.textContent).not.toMatch(/delete this draft|create it again|cannot/i);
  });
});

// ---------------------------------------------------------------------------
// The body: exactly {variants, metrics}, every item, every field (QA #5, #6)
// ---------------------------------------------------------------------------

describe('the body', () => {
  it('is exactly the two lists, both complete, every time (QA #5)', async () => {
    await openDesign();
    // One variant of three renamed; neither metric touched.
    type('variant-name-1', 'Blue button');
    save();
    await screen.findByTestId('design-saved');
    expect(puts()).toHaveLength(1);
    const [url, options] = puts()[0];
    expect(url).toBe('/api/v1/experiments/exp-1');
    expect(Object.keys(options as ApiFetchOptions)).toEqual(['method', 'json']);
    const body = putBody();
    expect(Object.keys(body)).toEqual(['variants', 'metrics']);
    expect(body.variants.map((v) => v.name)).toEqual(['Control', 'Blue button', 'Green CTA']);
    expect(body.variants).toEqual(
      FULL.variants.map((v, i) => (i === 1 ? { ...asSent(v), name: 'Blue button' } : asSent(v))),
    );
    expect(body.metrics).toEqual(FULL.metrics.map(asSent));
  });

  it('a second save sends both lists whole again', async () => {
    await openDesign();
    type('variant-name-2', 'Green button');
    save();
    await screen.findByTestId('design-saved');
    fireEvent.click(screen.getByTestId('experiment-edit-variants'));
    type('metric-name-1', 'Client errors');
    save();
    await waitFor(() => expect(puts()).toHaveLength(2));
    expect(putBody(1).variants).toHaveLength(3);
    expect(putBody(1).metrics.map((m) => m.name)).toEqual(['Revenue', 'Client errors']);
  });

  it('a save that only renames a variant keeps each metric’s stored conversion window', async () => {
    // A PUT whose metric leaves out conversion_window_hours clears the window
    // with a 200, so the design edit sends every stored one back.
    await openDesign();
    type('variant-name-1', 'Blue button');
    save();
    await screen.findByTestId('design-saved');
    expect(putBody().metrics.map((m) => [m.name, m.conversion_window_hours])).toEqual([
      ['Revenue', 168],
      ['Errors', 36],
    ]);
  });

  it('a save that only renames a variant keeps each metric’s library link', async () => {
    // The same for library_metric_id (#2213): left out, the PUT clears it.
    await openDesign();
    type('variant-name-1', 'Blue button');
    save();
    await screen.findByTestId('design-saved');
    expect(putBody().metrics.map((m) => [m.name, m.library_metric_id])).toEqual([
      ['Revenue', 'lib-revenue'],
      ['Errors', null],
    ]);
  });

  describe('every field of each item, against the OpenAPI snapshots (QA #6)', () => {
    const properties = (file: string, schema: string): string[] => {
      const doc = JSON.parse(
        fs.readFileSync(path.join(__dirname, '../../../../docs/api', file), 'utf-8'),
      ) as { components: { schemas: Record<string, { properties: Record<string, unknown> }> } };
      return Object.keys(doc.components.schemas[schema].properties).sort();
    };
    // Left out unless the variant was renamed: the server keeps a variant's
    // stored page changes when the key is absent (#1545), so sending a copy
    // read with the page would overwrite changes saved since.
    const sentVariantFields = (file: string) =>
      properties(file, 'VariantBase').filter((k) => k !== 'visual_changes');
    // A visual draft: the page read them, as the API's GET returns them; with
    // no variant renamed they still stay out.
    const withPageChanges = experiment({
      visual_config: { version: 1, editor_url: 'https://shop.example.com/', pages: [{ match: 'exact', url: 'https://shop.example.com/' }] },
      variants: FULL.variants.map((v, i) =>
        i === 1 ? { ...v, visual_changes: { version: 1, changes: [{ op: 'hide', selector: '#banner' }] } } : v,
      ),
    });

    it.each(['openapi-v1.full.json', 'openapi-v1.stable.json'])(
      'each item carries exactly the %s VariantBase and MetricBase properties, as stored',
      async (file) => {
        await openDesign(withPageChanges);
        type('variant-allocation-1', '32');
        type('variant-allocation-2', '34');
        save();
        await screen.findByTestId('design-saved');
        const body = putBody();
        for (const v of body.variants) expect(v).not.toHaveProperty('visual_changes');
        for (const v of body.variants) expect(Object.keys(v).sort()).toEqual(sentVariantFields(file));
        for (const m of body.metrics) expect(Object.keys(m).sort()).toEqual(properties(file, 'MetricBase'));
        expect(body.variants).toEqual(
          FULL.variants.map((v, i) =>
            i === 0 ? asSent(v) : { ...asSent(v), traffic_allocation: i === 1 ? 32 : 34 },
          ),
        );
        expect(body.metrics).toEqual(FULL.metrics.map(asSent));
      },
    );
  });

  it('a new primary metric takes the planned effect, and the old one gives it up (C7)', async () => {
    await openDesign();
    fireEvent.click(screen.getByTestId('metric-primary-1'));
    save();
    await screen.findByTestId('design-saved');
    expect(putBody().metrics).toEqual([
      { ...asSent(FULL.metrics[0]), is_primary: false, expected_effect: null },
      { ...asSent(FULL.metrics[1]), is_primary: true, expected_effect: 0.1 },
    ]);
  });
});

// ---------------------------------------------------------------------------
// A rename keeps the variant's page changes (#1545)
// ---------------------------------------------------------------------------

describe("a rename keeps a visual variant's page changes (#1545)", () => {
  const HIDE_BANNER = { version: 1, changes: [{ op: 'hide', selector: '#banner' }] };
  const NEW_TEXT = { version: 1, changes: [{ op: 'set_text', selector: 'h1', text: 'Free shipping today' }] };
  const VISUAL_CONFIG = {
    version: 1,
    editor_url: 'https://shop.example.com/',
    pages: [{ match: 'exact' as const, url: 'https://shop.example.com/' }],
  };
  /** FULL as a visual draft: the control has none, Blue and Green each their own. */
  const visual = (changes: [unknown, unknown] = [HIDE_BANNER, NEW_TEXT]) =>
    experiment({
      visual_config: VISUAL_CONFIG,
      design_etag: 'e'.repeat(64),
      variants: FULL.variants.map((v, i) => ({
        ...v,
        visual_changes: (i === 0 ? null : changes[i - 1]) as Experiment['variants'][number]['visual_changes'],
      })),
    });

  /**
   * The answer the API gives: a variant sent without `visual_changes` keeps
   * the changes stored for the variant of the same name, as
   * `carry_over_visual_changes` does; one sent with the key keeps what it sent.
   */
  const carriedOver = (current: Experiment) => (body: Record<string, unknown>) => {
    const byName = new Map(current.variants.map((v) => [v.name, v.visual_changes ?? null] as const));
    const variants = (body.variants as Record<string, unknown>[]).map((v) =>
      'visual_changes' in v ? v : { ...v, visual_changes: byName.get(v.name as string) ?? null },
    );
    return stored(current, { ...body, variants });
  };

  /** Fails naming a renamed variant that was sent without its page changes. */
  function expectSent(body: { variants: Record<string, unknown>[] }, index: number, changes: unknown): void {
    const sent = body.variants[index];
    if (!('visual_changes' in sent)) throw new Error("renamed variant's page changes: sent none");
    expect(sent.visual_changes).toEqual(changes);
  }

  it('a renamed variant carries the page changes read with the page; the others carry none', async () => {
    const current = visual();
    await openDesign(current, carriedOver(current));
    type('variant-name-1', 'Blue button');
    save();
    await screen.findByTestId('design-saved');
    const body = putBody();
    expect(body.variants.map((v) => v.name)).toEqual(['Control', 'Blue button', 'Green CTA']);
    expectSent(body, 1, HIDE_BANNER);
    expect(body.variants[0]).not.toHaveProperty('visual_changes');
    expect(body.variants[2]).not.toHaveProperty('visual_changes');
  });

  it('two variants that swap names each keep their own page changes', async () => {
    const current = visual();
    await openDesign(current, carriedOver(current));
    type('variant-name-1', 'Green CTA');
    type('variant-name-2', 'Blue CTA');
    save();
    await screen.findByTestId('design-saved');
    expectSent(putBody(), 1, HIDE_BANNER);
    expectSent(putBody(), 2, NEW_TEXT);
    // The page now shows the answer: each row under its new name, with its own changes.
    const rows = within(screen.getByTestId('visual-pages')).getAllByTestId('visual-variant');
    const changesOf = (name: string) =>
      within(rows.find((row) => row.querySelector('p')?.textContent === name) as HTMLElement)
        .queryAllByTestId('visual-change')
        .map((li) => li.textContent);
    expect(changesOf('Green CTA')).toEqual(['Hidden']);
    expect(changesOf('Blue CTA')).toEqual(["Text: 'Free shipping today'"]);
  });

  it('a renamed variant with no page changes sends null, so it takes none from the old name', async () => {
    const current = visual([null, NEW_TEXT]);
    await openDesign(current, carriedOver(current));
    // Blue (no changes) takes Green's name, and Green a new one.
    type('variant-name-1', 'Green CTA');
    type('variant-name-2', 'Green button');
    save();
    await screen.findByTestId('design-saved');
    expectSent(putBody(), 1, null);
    expectSent(putBody(), 2, NEW_TEXT);
  });

  it('a variant that keeps its name carries none, so a later editor save is never overwritten', async () => {
    const current = visual();
    await openDesign(current, carriedOver(current));
    type('variant-allocation-1', '32');
    type('variant-allocation-2', '34');
    save();
    await screen.findByTestId('design-saved');
    for (const v of putBody().variants) expect(v).not.toHaveProperty('visual_changes');
  });

  it.each<[string, Partial<Experiment>]>([
    ['no visual_config', {}],
    ['visual_config null, and each variant answered with visual_changes null', {
      visual_config: null,
      variants: FULL.variants.map((v) => ({ ...v, visual_changes: null })),
    }],
  ])('an experiment that is not visual (%s): a rename sends the body it sent before', async (_n, overrides) => {
    await openDesign(experiment(overrides));
    type('variant-name-1', 'Blue button');
    save();
    await screen.findByTestId('design-saved');
    const body = puts()[0][1]?.json as { variants: unknown[]; metrics: unknown[] };
    expect(Object.keys(body)).toEqual(['variants', 'metrics']);
    // The variants exactly as before #1545, byte for byte: the five fields, in order, and nothing else.
    const before = JSON.stringify(
      FULL.variants.map((v, i) => {
        const { name, description, is_control, traffic_allocation, configuration } = v;
        return { name: i === 1 ? 'Blue button' : name, description, is_control, traffic_allocation, configuration };
      }),
    );
    expect(JSON.stringify(body.variants)).toBe(before);
    expect(body.metrics).toEqual(FULL.metrics.map(asSent));
  });
});

// ---------------------------------------------------------------------------
// Refused before sending: zero PUTs, guided setup's words, focus on the field (QA #8)
// ---------------------------------------------------------------------------

describe('refused before sending', () => {
  async function expectRefused(message: string, focused: string) {
    save();
    const alert = await screen.findByTestId('design-error');
    expect(alert).toHaveTextContent(message);
    expect(alert).toHaveAttribute('role', 'alert');
    await waitFor(() => expect(screen.getByTestId(focused)).toHaveFocus());
    expect(puts()).toEqual([]);
    expect(screen.getByTestId('design-form')).toBeInTheDocument();
  }

  const seeded = (current: Experiment) => formStateFromExperiment(current);

  it('one variant: an experiment needs two to start', async () => {
    const two = experiment({ variants: [{ ...FULL.variants[0], traffic_allocation: 50 }, { ...FULL.variants[1], traffic_allocation: 50 }] });
    await openDesign(two);
    fireEvent.click(screen.getByTestId('remove-variant-1'));
    type('variant-allocation-0', '100');
    await expectRefused(TWO_VARIANTS, 'add-variant');
  });

  it('a draft stored with one variant is refused the same way', async () => {
    await openDesign(experiment({ variants: [{ ...FULL.variants[0], traffic_allocation: 100 }] }));
    await expectRefused(TWO_VARIANTS, 'add-variant');
  });

  it('a split that does not add up to 100', async () => {
    await openDesign();
    type('variant-allocation-2', '30');
    const state = seeded(FULL);
    state.variants[2].traffic_allocation = 30;
    await expectRefused(checkVariants(state.variants) as string, 'variant-allocation-0');
    expect(screen.getByTestId('design-error')).toHaveTextContent('Variant allocations must add up to 100% (currently 97%).');
  });

  it('a blank variant name', async () => {
    await openDesign();
    type('variant-name-2', '  ');
    await expectRefused('Every variant needs a name.', 'variant-name-2');
  });

  it('no control, as stored', async () => {
    await openDesign(experiment({ variants: FULL.variants.map((v) => ({ ...v, is_control: false })) }));
    await expectRefused('One variant must be marked as control.', 'variant-control-0');
  });

  it('two controls, as stored', async () => {
    await openDesign(experiment({ variants: FULL.variants.map((v, i) => ({ ...v, is_control: i < 2 })) }));
    await expectRefused(ONE_CONTROL, 'variant-control-0');
  });

  it('a configuration that is not a JSON object', async () => {
    await openDesign();
    type('variant-configuration-2', '["green"]');
    save();
    expect(await screen.findByTestId('design-error')).toHaveTextContent(
      'The configuration of “Green CTA” needs fixing: The configuration must be a JSON object in braces',
    );
    await waitFor(() => expect(screen.getByTestId('variant-configuration-2')).toHaveFocus());
    expect(puts()).toEqual([]);
  });

  it('no metric, as stored', async () => {
    await openDesign(experiment({ metrics: [] }));
    await expectRefused(checkMetrics([]) as string, 'add-metric');
    expect(screen.getByTestId('design-error')).toHaveTextContent('Add at least one metric.');
  });

  it('a blank event name', async () => {
    await openDesign();
    type('metric-event-1', '');
    await expectRefused('Every metric needs a name and an event name.', 'metric-event-1');
  });

  it('a repeated metric name', async () => {
    await openDesign();
    type('metric-name-1', 'Revenue ');
    await expectRefused('Metric names must be unique.', 'metric-name-1');
  });

  it('no primary metric, as stored', async () => {
    await openDesign(experiment({ metrics: FULL.metrics.map((m) => ({ ...m, is_primary: false })) }));
    await expectRefused('Choose a primary metric.', 'metric-primary-0');
  });

  it('two primary metrics, as stored', async () => {
    await openDesign(experiment({ metrics: FULL.metrics.map((m) => ({ ...m, is_primary: true })) }));
    await expectRefused(ONE_PRIMARY, 'metric-primary-0');
  });

  it('fixing the field clears its mark, and the save then goes through', async () => {
    await openDesign();
    type('variant-name-2', '');
    save();
    await screen.findByTestId('design-error');
    expect(screen.getByTestId('variant-name-2')).toHaveAttribute('aria-invalid', 'true');
    type('variant-name-2', 'Green button');
    expect(screen.queryByTestId('design-error')).toBeNull();
    expect(screen.getByTestId('variant-name-2')).not.toHaveAttribute('aria-invalid');
    save();
    await screen.findByTestId('design-saved');
    expect(puts()).toHaveLength(1);
  });
});

// ---------------------------------------------------------------------------
// Refused by the server: fixed copy per status, never its detail
// ---------------------------------------------------------------------------

describe('a refused save shows fixed copy, never the server text', () => {
  const failing = (err: unknown) => () => {
    throw err;
  };

  type Case = [string, unknown, string];
  const cases: Case[] = [
    ...[400, 403, 404, 422].map((s): Case => [`${s}`, apiError(s, PLANTED), ERROR_COPY.design[s]]),
    ['500 with a JSON body', new ApiError({ status: 500, detail: PLANTED }), ERROR_COPY.design.fallback],
    ['status 0', new ApiError({ status: 0, detail: PLANTED, message: PLANTED }), UNREACHABLE],
    ['a browser exception', new TypeError(`Cannot read properties of undefined (reading 'x') ${PLANTED}`), ERROR_COPY.design.fallback],
  ];

  it.each(cases)('%s keeps what was typed and focuses Save', async (_n, err, copy) => {
    await openDesign(experiment(), failing(err));
    type('variant-name-1', 'Typed name');
    save();
    const alert = await screen.findByTestId('design-error');
    expect(alert).toHaveTextContent(copy);
    expect(alert).toHaveAttribute('role', 'alert');
    expect(document.body.textContent).not.toContain('PLANTED');
    expect(document.body.textContent).not.toContain('Cannot read');
    expect(screen.getByTestId('variant-name-1')).toHaveValue('Typed name');
    expect(screen.queryByTestId('design-saved')).toBeNull();
    await waitFor(() => expect(screen.getByTestId('design-save')).toHaveFocus());
    expect(screen.getByTestId('design-save')).not.toBeDisabled();
  });

  it('the copy for each status is the one the plan fixed', () => {
    expect(ERROR_COPY.design).toEqual({
      400:
        'This experiment is no longer a draft, so its variants and metrics cannot be changed. ' +
        'Reload the page to see its status.',
      403: 'Changing an experiment needs permission to change experiments, which the ADMIN and DEVELOPER roles have.',
      404: 'This experiment no longer exists.',
      422:
        'The variants and metrics were not accepted. Check that the split adds up to 100%, one ' +
        'variant is the control, and every metric has a name and an event name.',
      fallback: 'Could not save the variants and metrics. Try again.',
    });
  });
});

// ---------------------------------------------------------------------------
// #1562: a split URL draft's variants are refused at ["body","variants"] with
// the type `split_url_config` when they no longer match its split_url_config.
// The generic 422 copy names none of that, so the type picks its own copy.
// ---------------------------------------------------------------------------

describe('a split URL draft whose variant edit the API refuses (#1562)', () => {
  const SPLIT_URL_COPY =
    'The variants were not accepted. This is a split URL experiment: its variants and its ' +
    'split_url_config change together, through PUT /api/v1/experiments/{id}, and the dashboard ' +
    'cannot edit split_url_config.';

  const refusal = (items: Array<{ type: string; loc?: unknown[] }>) => () => {
    throw new ApiError({
      status: 422,
      detail: items.map(({ type, loc }) => ({ loc: loc ?? ['body', 'variants'], msg: PLANTED, type })),
    });
  };

  const splitUrlDraft = () =>
    experiment({
      experiment_type: 'split_url',
      split_url_config: {
        variants: [
          { name: 'Control', url: 'https://example.com/a', traffic_allocation: 34 },
          { name: 'Blue CTA', url: 'https://example.com/b', traffic_allocation: 33 },
          { name: 'Green CTA', url: 'https://example.com/c', traffic_allocation: 33 },
        ],
      },
    });

  it('says the variants and split_url_config change together through the API, never the server text', async () => {
    await openDesign(splitUrlDraft(), refusal([{ type: 'split_url_config' }]));
    type('variant-name-1', 'Blue button');
    save();
    const alert = await screen.findByTestId('design-error');
    expect(alert).toHaveTextContent(SPLIT_URL_COPY);
    expect(alert).not.toHaveTextContent(ERROR_COPY.design[422]);
    expect(document.body.textContent).not.toContain('PLANTED');
    expect(screen.getByTestId('variant-name-1')).toHaveValue('Blue button');
  });

  it.each<[string, unknown]>([
    ['a 422 whose detail is text', apiError(422, PLANTED)],
    ['a 422 whose first item has another type', new ApiError({
      status: 422,
      detail: [
        { loc: ['body', 'variants'], msg: PLANTED, type: 'value_error' },
        { loc: ['body', 'variants'], msg: PLANTED, type: 'split_url_config' },
      ],
    })],
    ['a 422 with an empty list', new ApiError({ status: 422, detail: [] })],
  ])('%s keeps the generic copy', async (_name, err) => {
    await openDesign(splitUrlDraft(), () => {
      throw err;
    });
    type('variant-name-1', 'Blue button');
    save();
    const alert = await screen.findByTestId('design-error');
    expect(alert).toHaveTextContent(ERROR_COPY.design[422]);
    expect(alert).not.toHaveTextContent(/split_url_config/);
    expect(document.body.textContent).not.toContain('PLANTED');
  });

  it('another status with that type keeps its own copy', async () => {
    await openDesign(splitUrlDraft(), () => {
      throw new ApiError({
        status: 400,
        detail: [{ loc: ['body', 'variants'], msg: PLANTED, type: 'split_url_config' }],
      });
    });
    type('variant-name-1', 'Blue button');
    save();
    expect(await screen.findByTestId('design-error')).toHaveTextContent(ERROR_COPY.design[400]);
  });
});

// ---------------------------------------------------------------------------
// #2415: a design save that leaves out or renames the metric CUPED reads its
// history from is refused at ["body","metrics"] with the type
// `covariate_metric_removed` while the method is cuped or cuped_plus. The
// generic 422 copy (split, control, names) is the wrong advice, so the type
// picks its own copy.
// ---------------------------------------------------------------------------

describe('a design save the API refuses because it removes the CUPED history metric (#2415)', () => {
  const COVARIATE_COPY =
    'The metrics were not accepted: CUPED reads its history from a metric you removed or renamed. ' +
    "Keep that metric under the same name, or first change CUPED's history or turn CUPED off, " +
    'then save again.';

  const cupedDraft = () =>
    experiment({
      variance_reduction_config: {
        method: 'cuped',
        covariate_metric_id: 'm-2',
        covariate_lookback_days: 7,
        winsorization_percentile: 99,
      },
    });

  const refusal = (items: Array<{ type: string }>) => () => {
    throw new ApiError({
      status: 422,
      detail: items.map(({ type }) => ({ loc: ['body', 'metrics'], msg: PLANTED, type })),
    });
  };

  it('says to keep the metric or change CUPED first, never the server text', async () => {
    await openDesign(cupedDraft(), refusal([{ type: 'covariate_metric_removed' }]));
    type('metric-name-1', 'Client errors');
    save();
    const alert = await screen.findByTestId('design-error');
    expect(alert).toHaveTextContent(COVARIATE_COPY);
    expect(alert).not.toHaveTextContent(ERROR_COPY.design[422]);
    expect(alert).toHaveAttribute('role', 'alert');
    expect(document.body.textContent).not.toContain('PLANTED');
    expect(screen.getByTestId('metric-name-1')).toHaveValue('Client errors');
    expect(screen.queryByTestId('design-saved')).toBeNull();
    await waitFor(() => expect(screen.getByTestId('design-save')).toHaveFocus());
    expect(screen.getByTestId('design-save')).not.toBeDisabled();
  });

  it('names no metric and no field', () => {
    for (const metric of FULL.metrics) {
      expect(COVARIATE_COPY).not.toContain(metric.name);
      expect(COVARIATE_COPY).not.toContain(metric.id);
    }
    expect(COVARIATE_COPY).not.toContain('covariate_metric_id');
    expect(COVARIATE_COPY).not.toContain('Client errors');
  });

  it.each<[string, unknown]>([
    ['a 422 whose detail is text', apiError(422, PLANTED)],
    ['a 422 whose first item has another type', new ApiError({
      status: 422,
      detail: [
        { loc: ['body', 'metrics'], msg: PLANTED, type: 'value_error' },
        { loc: ['body', 'metrics'], msg: PLANTED, type: 'covariate_metric_removed' },
      ],
    })],
    ['a 422 with an empty list', new ApiError({ status: 422, detail: [] })],
  ])('%s keeps the generic copy', async (_name, err) => {
    await openDesign(cupedDraft(), () => {
      throw err;
    });
    type('metric-name-1', 'Client errors');
    save();
    const alert = await screen.findByTestId('design-error');
    expect(alert).toHaveTextContent(ERROR_COPY.design[422]);
    expect(alert).not.toHaveTextContent(/CUPED/);
    expect(document.body.textContent).not.toContain('PLANTED');
  });

  it('another status with that type keeps its own copy', async () => {
    await openDesign(cupedDraft(), () => {
      throw new ApiError({
        status: 400,
        detail: [{ loc: ['body', 'metrics'], msg: PLANTED, type: 'covariate_metric_removed' }],
      });
    });
    type('metric-name-1', 'Client errors');
    save();
    const alert = await screen.findByTestId('design-error');
    expect(alert).toHaveTextContent(ERROR_COPY.design[400]);
    expect(alert).not.toHaveTextContent(/CUPED/);
  });
});

// ---------------------------------------------------------------------------
// Accessibility (QA #28). Scoped to the region that holds the form.
// ---------------------------------------------------------------------------

describe('accessibility', () => {
  async function noViolations() {
    const region = screen.getByTestId('experiment-manage');
    const result = await axe.run(region, { rules: { 'color-contrast': { enabled: false } } });
    expect(result.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(', ')}`)).toEqual([]);
  }

  it('in every state: open, changed, refused, saving, refused by the server, saved', async () => {
    let fail = true;
    let finish: (value: unknown) => void = () => undefined;
    await openDesign(experiment(), (body) =>
      fail
        ? (() => {
            throw apiError(500, PLANTED);
          })()
        : new Promise((resolve) => (finish = () => resolve(stored(FULL, body)))),
    );
    expect(screen.getByRole('heading', { name: DESIGN_HEADING })).toHaveFocus();
    await noViolations();

    type('variant-name-1', 'Blue button');
    await noViolations();

    type('variant-name-2', '');
    save();
    await screen.findByTestId('design-error');
    await noViolations();

    type('variant-name-2', 'Green button');
    save();
    await screen.findByTestId('design-error');
    await noViolations();

    fail = false;
    save();
    await waitFor(() => expect(screen.getByTestId('design-save')).toHaveTextContent('Saving…'));
    await noViolations();
    finish(undefined);
    await screen.findByTestId('design-saved');
    await noViolations();
  }, 20_000);

  it('a refused text field is invalid and described by the alert', async () => {
    await openDesign();
    type('metric-event-0', ' ');
    save();
    const alert = await screen.findByTestId('design-error');
    const field = screen.getByTestId('metric-event-0');
    expect(field).toHaveAttribute('aria-invalid', 'true');
    expect(field.getAttribute('aria-describedby')?.split(' ')).toContain(alert.id);
    expect(alert.id).not.toBe('');
  });

  it('a refused radio is described by the alert, and is not marked invalid', async () => {
    await openDesign(experiment({ metrics: FULL.metrics.map((m) => ({ ...m, is_primary: false })) }));
    save();
    const alert = await screen.findByTestId('design-error');
    const radio = screen.getByTestId('metric-primary-0');
    expect(radio.getAttribute('aria-describedby')).toBe(alert.id);
    expect(radio).not.toHaveAttribute('aria-invalid');
  });

  /** Every variant field the refusal marks, other than `except`, carries neither attribute. */
  function noOtherVariantMarked(except: string) {
    for (const field of ['variant-name', 'variant-allocation', 'variant-control']) {
      for (const i of [0, 1, 2]) {
        const id = `${field}-${i}`;
        if (id === except) continue;
        expect(screen.getByTestId(id)).not.toHaveAttribute('aria-invalid');
        expect(screen.getByTestId(id)).not.toHaveAttribute('aria-describedby');
      }
    }
  }

  it.each<[string, () => void]>([
    ['variant-name-2', () => type('variant-name-2', ' ')],
    ['variant-allocation-0', () => type('variant-allocation-2', '30')],
  ])('a refused variant text field, %s, is invalid and described by the alert', async (id, refuse) => {
    await openDesign();
    refuse();
    save();
    const alert = await screen.findByTestId('design-error');
    const field = screen.getByTestId(id);
    expect(field).toHaveAttribute('aria-invalid', 'true');
    expect(field.getAttribute('aria-describedby')?.split(' ')).toContain(alert.id);
    expect(alert.id).not.toBe('');
    noOtherVariantMarked(id);
  });

  it('a refused control radio is described by the alert, and is not marked invalid', async () => {
    await openDesign(experiment({ variants: FULL.variants.map((v) => ({ ...v, is_control: false })) }));
    save();
    const alert = await screen.findByTestId('design-error');
    const radio = screen.getByTestId('variant-control-0');
    expect(radio.getAttribute('aria-describedby')).toBe(alert.id);
    expect(radio).not.toHaveAttribute('aria-invalid');
    expect(alert.id).not.toBe('');
    noOtherVariantMarked('variant-control-0');
  });

  it('the control and the primary radios sit in a fieldset with a legend', async () => {
    await openDesign();
    const legendOf = (id: string) => screen.getByTestId(id).closest('fieldset')?.querySelector('legend')?.textContent;
    expect(legendOf('variant-control-0')).toBe('Variants');
    expect(legendOf('metric-primary-0')).toBe('Metrics');
  });
});
