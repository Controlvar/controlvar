/**
 * Adding a metric from the metric library while creating an experiment
 * (#2213, beta), through both views of `/experiments/new`.
 *
 * What is pinned:
 *  - the form makes no request to the library unless the picker's button is
 *    pressed (the existing suites that mount the editor do not see one);
 *  - a pick copies the library metric into a new row and the create request
 *    sends its fields and `library_metric_id`; a create with no pick is
 *    AB_LITERAL, byte for byte;
 *  - a library metric whose trimmed name equals a row's, exactly, is a disabled
 *    "(already added)" option; `Revenue` and `revenue` are two names;
 *  - "From the library" and "Changed here" on a picked row; a rename adds
 *    nothing;
 *  - a library that cannot be loaded never stops "+ Add Metric".
 *
 * The library metric is away from every default (a direction, a window, a
 * description, a type other than conversion): the create body leaves out a
 * null window and a false direction, so with default values a copy that
 * dropped them would pass.
 */
import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import axe from 'axe-core';
import NewExperimentPage from '@/pages/experiments/new';
import { apiFetch } from '@/services/api';
import { makeRouter, routedApi, apiError } from './helpers/apiMock';
import { AB_LITERAL, AB_NAME } from './helpers/abCreateBody';

jest.mock('@/services/api', () => ({
  ...jest.requireActual('@/services/api'),
  apiFetch: jest.fn(),
}));

let mockRouter = makeRouter();
jest.mock('next/router', () => ({ useRouter: () => mockRouter }));

jest.mock('next/head', () => {
  const Head = ({ children }: { children: React.ReactNode }) => <>{children}</>;
  Head.displayName = 'MockHead';
  return Head;
});

// A resolved, non-superuser DEVELOPER: with no user the page offers creation
// to anyone, so the form would render for the wrong reason.
jest.mock('@/contexts/AuthContext', () => ({
  useOptionalAuth: () => ({ user: { role: 'DEVELOPER', is_superuser: false } }),
}));

jest.mock('@/components/experiments/new/leaveGuard', () => ({
  ...jest.requireActual('@/components/experiments/new/leaveGuard'),
  navigateHard: jest.fn(),
}));

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;

const LIBRARY = '/api/v1/metric-library';

const base = {
  archived: false,
  archived_at: null,
  experiment_count: 0,
  created_at: '2026-10-01T10:00:00',
  updated_at: '2026-10-01T10:00:00',
};
const REVENUE = {
  ...base,
  id: 'lib-rev',
  name: 'Revenue per user',
  description: 'What each user spends',
  event_name: 'purchase',
  metric_type: 'revenue',
  lower_is_better: true,
  conversion_window_hours: 168,
};
const ERRORS = {
  ...base,
  id: 'lib-err',
  name: 'Errors',
  description: null,
  event_name: 'error',
  metric_type: 'count',
  lower_is_better: true,
  conversion_window_hours: null,
};
const CONVERSION = {
  ...base,
  id: 'lib-conv',
  name: 'Conversion',
  description: null,
  event_name: 'conversion',
  metric_type: 'conversion',
  lower_is_better: false,
  conversion_window_hours: null,
};

function routerAt(query: Record<string, string> = {}) {
  const search = new URLSearchParams(query).toString();
  mockRouter = makeRouter({
    pathname: '/experiments/new',
    asPath: `/experiments/new${search ? `?${search}` : ''}`,
    query,
    isReady: true,
  });
}

function api(items: unknown[] = [REVENUE, ERRORS], fail = false) {
  mockedApiFetch.mockImplementation(
    routedApi([
      { method: 'POST', path: '/api/v1/experiments', handler: () => ({ id: 'exp-9', status: 'draft' }) },
      {
        path: LIBRARY,
        handler: () => {
          if (fail) throw apiError(500, 'Traceback PLANTED-500');
          return { items, total: items.length };
        },
      },
    ]) as unknown as typeof apiFetch,
  );
}

const setValue = (testId: string, value: string) =>
  fireEvent.change(screen.getByTestId(testId), { target: { value } });
const next = () => fireEvent.click(screen.getByTestId('wizard-next'));
const posts = () => mockedApiFetch.mock.calls.filter(([, o]) => (o?.method ?? 'GET').toUpperCase() === 'POST');
const libraryCalls = () => mockedApiFetch.mock.calls.filter(([p]) => String(p).includes('metric-library'));

/** The one create request's body. */
async function sentMetrics(): Promise<Record<string, unknown>[]> {
  await waitFor(() => expect(mockRouter.push).toHaveBeenCalledWith('/experiments/exp-9'));
  expect(posts()).toHaveLength(1);
  return (posts()[0][1]?.json as { metrics: Record<string, unknown>[] }).metrics;
}
const sentString = () => JSON.stringify(posts()[0][1]?.json);

function toGuided() {
  routerAt();
  render(<NewExperimentPage />);
  next();
  setValue('experiment-name', AB_NAME);
}

function toAdvanced() {
  routerAt({ advanced: '' });
  render(<NewExperimentPage />);
  setValue('experiment-name', AB_NAME);
}

/** Press the picker's button, wait for the select, choose a library metric and Add. */
async function pick(id: string) {
  fireEvent.click(screen.getByTestId('metric-library-picker-open'));
  const select = await screen.findByTestId('metric-library-picker-select');
  fireEvent.change(select, { target: { value: id } });
  fireEvent.click(screen.getByTestId('metric-library-picker-add'));
}

beforeEach(() => {
  mockedApiFetch.mockReset();
  api();
});

describe('no request until the picker is pressed', () => {
  it.each([
    ['guided setup', toGuided],
    ['the single-page form', toAdvanced],
  ])('%s makes no call to the library on its own', async (_name, open) => {
    open();
    expect(screen.getByTestId('metric-library-picker')).toBeInTheDocument();
    // Let any effect run.
    await waitFor(() => expect(screen.getByTestId('add-metric')).toBeInTheDocument());
    expect(libraryCalls()).toEqual([]);
  });

  it('the first press loads the active library metrics once, pressing again does not', async () => {
    toAdvanced();
    fireEvent.click(screen.getByTestId('metric-library-picker-open'));
    await screen.findByTestId('metric-library-picker-select');
    expect(libraryCalls()).toEqual([[LIBRARY, { query: { include_archived: false, limit: 500 } }]]);
    fireEvent.click(screen.getByTestId('metric-library-picker-open'));
    fireEvent.click(screen.getByTestId('metric-library-picker-open'));
    await screen.findByTestId('metric-library-picker-select');
    expect(libraryCalls()).toHaveLength(1);
  });

  it('moves focus to the select once the list is shown, and labels it', async () => {
    toAdvanced();
    fireEvent.click(screen.getByTestId('metric-library-picker-open'));
    const select = await screen.findByTestId('metric-library-picker-select');
    expect(select).toHaveFocus();
    expect(select).toHaveAccessibleName('Library metric');
  });
});

describe('a pick, then Create', () => {
  const expectPicked = (metrics: Record<string, unknown>[]) => {
    expect(metrics).toHaveLength(2);
    expect(metrics[0]).toStrictEqual({
      name: 'Conversion',
      event_name: 'conversion',
      metric_type: 'conversion',
      is_primary: true,
    });
    expect(metrics[1]).toStrictEqual({
      name: 'Revenue per user',
      event_name: 'purchase',
      metric_type: 'revenue',
      is_primary: false,
      lower_is_better: true,
      conversion_window_hours: 168,
      description: 'What each user spends',
      library_metric_id: 'lib-rev',
    });
  };

  it('the single-page form sends the six copied fields and the link', async () => {
    toAdvanced();
    await pick('lib-rev');
    fireEvent.click(screen.getByTestId('submit-experiment'));
    expectPicked(await sentMetrics());
  });

  it('guided setup sends the same', async () => {
    toGuided();
    await pick('lib-rev');
    next();
    next();
    next();
    fireEvent.click(screen.getByTestId('wizard-create'));
    expectPicked(await sentMetrics());
  });

  it('a library metric with no description sends none, and one with no window sends none', async () => {
    toAdvanced();
    await pick('lib-err');
    fireEvent.click(screen.getByTestId('submit-experiment'));
    const metrics = await sentMetrics();
    expect(metrics[1]).toStrictEqual({
      name: 'Errors',
      event_name: 'error',
      metric_type: 'count',
      is_primary: false,
      lower_is_better: true,
      library_metric_id: 'lib-err',
    });
  });

  it('a create that picked nothing is AB_LITERAL, even after the picker was opened', async () => {
    toAdvanced();
    fireEvent.click(screen.getByTestId('metric-library-picker-open'));
    await screen.findByTestId('metric-library-picker-select');
    fireEvent.click(screen.getByTestId('submit-experiment'));
    await sentMetrics();
    expect(sentString()).toBe(AB_LITERAL);
  });

  it('a picked row keeps its link when only its name is edited, and sends the edited name', async () => {
    toAdvanced();
    await pick('lib-rev');
    setValue('metric-name-1', 'Spend');
    fireEvent.click(screen.getByTestId('submit-experiment'));
    const metrics = await sentMetrics();
    expect(metrics[1]).toMatchObject({ name: 'Spend', library_metric_id: 'lib-rev', conversion_window_hours: 168 });
  });
});

describe('the row a pick adds', () => {
  it('copies the fields into the row, as text and values the editor shows', async () => {
    toAdvanced();
    await pick('lib-rev');
    expect(screen.getByTestId('metric-name-1')).toHaveValue('Revenue per user');
    expect(screen.getByTestId('metric-event-1')).toHaveValue('purchase');
    expect(screen.getByTestId('metric-type-1')).toHaveValue('revenue');
    expect(screen.getByTestId('metric-lower-is-better-1')).toBeChecked();
    expect(screen.getByTestId('metric-window-1')).toHaveValue('168');
    expect(screen.getByTestId('metric-primary-1')).not.toBeChecked();
  });

  it('moves focus to the new row, whose name is described by "From the library"', async () => {
    toAdvanced();
    await pick('lib-rev');
    const name = screen.getByTestId('metric-name-1');
    await waitFor(() => expect(name).toHaveFocus());
    const line = screen.getByTestId('metric-library-line-1');
    expect(line).toHaveTextContent('From the library: Revenue per user.');
    expect((name.getAttribute('aria-describedby') ?? '').split(' ')).toContain(line.id);
    expect(screen.queryByTestId('metric-library-changed-1')).toBeNull();
    // A hand-added row has neither.
    expect(screen.queryByTestId('metric-library-line-0')).toBeNull();
  });

  it.each([
    ['metric-event-1', 'order_completed', 'event name'],
    ['metric-type-1', 'count', 'type'],
    ['metric-window-1', '24', 'conversion window'],
    ['metric-window-1', '', 'conversion window'],
  ])('changing %s to %j says "Changed here: %s."', async (testId, value, words) => {
    toAdvanced();
    await pick('lib-rev');
    setValue(testId, value);
    expect(screen.getByTestId('metric-library-changed-1')).toHaveTextContent(`Changed here: ${words}.`);
  });

  it('unchecking Lower is better says so, and putting it back says nothing', async () => {
    toAdvanced();
    await pick('lib-rev');
    fireEvent.click(screen.getByTestId('metric-lower-is-better-1'));
    expect(screen.getByTestId('metric-library-changed-1')).toHaveTextContent('Changed here: lower is better.');
    fireEvent.click(screen.getByTestId('metric-lower-is-better-1'));
    expect(screen.queryByTestId('metric-library-changed-1')).toBeNull();
  });

  it('names several in the editor order, and a rename adds nothing', async () => {
    toAdvanced();
    await pick('lib-rev');
    setValue('metric-name-1', 'Spend');
    expect(screen.queryByTestId('metric-library-changed-1')).toBeNull();
    expect(screen.getByTestId('metric-library-line-1')).toHaveTextContent('From the library: Revenue per user.');
    setValue('metric-window-1', '24');
    setValue('metric-event-1', 'x');
    expect(screen.getByTestId('metric-library-changed-1')).toHaveTextContent('Changed here: event name, conversion window.');
  });
});

describe('"(already added)"', () => {
  it('disables a library metric whose name equals a row, exactly, and offers the rest', async () => {
    api([CONVERSION, REVENUE]);
    toAdvanced();
    fireEvent.click(screen.getByTestId('metric-library-picker-open'));
    const select = await screen.findByTestId('metric-library-picker-select');
    const options = Array.from(select.querySelectorAll('option')).map((o) => [o.textContent, o.disabled]);
    expect(options).toEqual([
      ['Choose a library metric', false],
      ['Conversion (already added)', true],
      ['Revenue per user', false],
    ]);
  });

  it('compares case exactly: Revenue and revenue are two metrics', async () => {
    api([{ ...REVENUE, id: 'lib-up', name: 'Revenue' }]);
    toAdvanced();
    setValue('metric-name-0', 'revenue');
    fireEvent.click(screen.getByTestId('metric-library-picker-open'));
    // Read the picker's own options: the row's type select has a "Revenue" option too.
    const select = await screen.findByTestId('metric-library-picker-select');
    const options = () => Array.from(select.querySelectorAll('option')).map((o) => [o.textContent, o.disabled]);
    expect(options()).toEqual([
      ['Choose a library metric', false],
      ['Revenue', false],
    ]);
    setValue('metric-name-0', 'Revenue');
    expect(options()).toEqual([
      ['Choose a library metric', false],
      ['Revenue (already added)', true],
    ]);
  });

  it('compares the trimmed names', async () => {
    api([{ ...REVENUE, id: 'lib-sp', name: ' Revenue ' }]);
    toAdvanced();
    setValue('metric-name-0', '  Revenue');
    fireEvent.click(screen.getByTestId('metric-library-picker-open'));
    await screen.findByTestId('metric-library-picker-select');
    expect((screen.getByRole('option', { name: 'Revenue (already added)' }) as HTMLOptionElement).disabled).toBe(true);
  });

  it('a picked library metric becomes already added', async () => {
    toAdvanced();
    await pick('lib-rev');
    expect((screen.getByRole('option', { name: 'Revenue per user (already added)' }) as HTMLOptionElement).disabled).toBe(true);
  });
});

describe('the library, archived, empty or failing', () => {
  it('does not offer an archived library metric', async () => {
    api([REVENUE, { ...ERRORS, archived: true, archived_at: '2026-10-05T10:00:00' }]);
    toAdvanced();
    fireEvent.click(screen.getByTestId('metric-library-picker-open'));
    await screen.findByTestId('metric-library-picker-select');
    expect(screen.queryByRole('option', { name: /Errors/ })).toBeNull();
    expect(screen.getByRole('option', { name: 'Revenue per user' })).toBeInTheDocument();
  });

  it('says so when the library is empty, and links the page', async () => {
    api([]);
    toAdvanced();
    fireEvent.click(screen.getByTestId('metric-library-picker-open'));
    const empty = await screen.findByTestId('metric-library-picker-empty');
    expect(empty).toHaveTextContent('The metric library has no metrics yet.');
    expect(empty.querySelector('a')).toHaveAttribute('href', '/experiments/metric-library');
  });

  it('a library that cannot be loaded says so, and "+ Add Metric" still adds a row', async () => {
    api([], true);
    toAdvanced();
    fireEvent.click(screen.getByTestId('metric-library-picker-open'));
    const failed = await screen.findByTestId('metric-library-picker-failed');
    expect(failed).toHaveTextContent('The metric library could not be loaded. You can still add a metric by hand.');
    expect(document.body.textContent).not.toContain('PLANTED');
    fireEvent.click(screen.getByTestId('add-metric'));
    expect(screen.getByTestId('metric-row-1')).toBeInTheDocument();
  });

  it('pressing again after a failure tries again', async () => {
    api([], true);
    toAdvanced();
    fireEvent.click(screen.getByTestId('metric-library-picker-open'));
    await screen.findByTestId('metric-library-picker-failed');
    api([REVENUE]);
    fireEvent.click(screen.getByTestId('metric-library-picker-open'));
    expect(await screen.findByTestId('metric-library-picker-select')).toBeInTheDocument();
  });
});

describe('accessibility (axe, contrast off: jsdom has no layout)', () => {
  it('the editor with the picker open and a picked row that was changed', async () => {
    toAdvanced();
    await pick('lib-rev');
    setValue('metric-event-1', 'order_completed');
    const section = screen.getByTestId('metric-row-1').closest('section') as HTMLElement;
    const result = await axe.run(
      { include: [section], exclude: [['[data-testid^="remove-metric"]']] },
      { rules: { 'color-contrast': { enabled: false } } },
    );
    expect(result.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.html).join(' | ')}`)).toEqual([]);
  });
});
