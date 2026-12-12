/**
 * The metric library's client, copy and rules (#2213, beta).
 *
 * The client's calls are pinned exactly, path, verb, body and query, with
 * exact objects: `query-params.test.ts` only warns on an unread key of a beta
 * operation, so a misspelt key (`include_archive`) would pass it.
 */
import { ApiError, apiFetch } from '@/services/api';
import { MetricLibraryService, LibraryMetric } from '@/services/metricLibrary';
import { MetricFormData } from '@/components/experiments/new/formState';
import { DEMO_READ_ONLY_CODE } from '@/utils/demoMode';
import {
  LIBRARY_COPY,
  NAME_TAKEN_CODE,
  alreadyAdded,
  archiveConfirm,
  changedHere,
  changesBody,
  createBody,
  draftOf,
  draftProblems,
  fieldRefusals,
  firstProblem,
  isRefusal,
  libraryErrorCopy,
  measuringDiffs,
  saveConfirm,
  usedByText,
  valueWords,
} from '@/utils/metricLibrary';

jest.mock('@/services/api', () => ({
  ...jest.requireActual('@/services/api'),
  apiFetch: jest.fn(),
}));

const mocked = apiFetch as jest.MockedFunction<typeof apiFetch>;
const ID = '7c1d2e3f-4a5b-4c6d-8e9f-0a1b2c3d4e5f';
const BASE = '/api/v1/metric-library';

beforeEach(() => {
  mocked.mockReset();
  mocked.mockResolvedValue({} as never);
});

describe('MetricLibraryService sends exactly the calls the API reads', () => {
  it('lists the active ones with include_archived false and the largest page', async () => {
    await MetricLibraryService.list(false);
    expect(mocked.mock.calls).toEqual([[BASE, { query: { include_archived: false, limit: 500 } }]]);
  });

  it('lists with the archived ones with include_archived true', async () => {
    await MetricLibraryService.list(true);
    expect(mocked.mock.calls).toEqual([[BASE, { query: { include_archived: true, limit: 500 } }]]);
  });

  it('reads one on its own path, with no query', async () => {
    await MetricLibraryService.get(ID);
    expect(mocked.mock.calls).toEqual([[`${BASE}/${ID}`]]);
  });

  it('creates with the body it is given, on the collection with no trailing slash', async () => {
    const body = { name: 'Revenue', event_name: 'purchase', metric_type: 'revenue' as const, lower_is_better: false };
    await MetricLibraryService.create(body);
    expect(mocked.mock.calls).toEqual([[BASE, { method: 'POST', json: body }]]);
  });

  it('changes with PATCH, the changed fields only, and archives and restores with {archived}', async () => {
    await MetricLibraryService.update(ID, { event_name: 'order_completed' });
    await MetricLibraryService.update(ID, { archived: true });
    await MetricLibraryService.update(ID, { archived: false });
    expect(mocked.mock.calls).toEqual([
      [`${BASE}/${ID}`, { method: 'PATCH', json: { event_name: 'order_completed' } }],
      [`${BASE}/${ID}`, { method: 'PATCH', json: { archived: true } }],
      [`${BASE}/${ID}`, { method: 'PATCH', json: { archived: false } }],
    ]);
  });

  it('reads the uses of a library metric with library_metric_id, and of an experiment with experiment_id', async () => {
    await MetricLibraryService.uses({ libraryMetricId: ID });
    await MetricLibraryService.uses({ experimentId: 'exp-1' });
    expect(mocked.mock.calls).toEqual([
      [`${BASE}/uses`, { query: { library_metric_id: ID, experiment_id: undefined } }],
      [`${BASE}/uses`, { query: { library_metric_id: undefined, experiment_id: 'exp-1' } }],
    ]);
  });
});

describe('the name and the draft', () => {
  const draft = { ...draftOf({ name: 'A', description: null, event_name: 'a', metric_type: 'conversion', lower_is_better: false, conversion_window_hours: null } as LibraryMetric) };

  it.each([
    ['', LIBRARY_COPY.nameRequired],
    ['   ', LIBRARY_COPY.nameRequired],
    ['a'.repeat(101), LIBRARY_COPY.nameTooLong],
    ['a<b', LIBRARY_COPY.nameRefused],
    ['a>b', LIBRARY_COPY.nameRefused],
    ['a&b', LIBRARY_COPY.nameRefused],
    ['a\tb', LIBRARY_COPY.nameRefused],
    ['a\u0085b', LIBRARY_COPY.nameRefused],
  ])('refuses the name %j', (name, message) => {
    expect(draftProblems({ ...draft, name }).name).toBe(message);
  });

  it.each(['Revenue per user', 'a'.repeat(100), 'Café ✓', "O'Brien (EU)"])('accepts the name %j', (name) => {
    expect(draftProblems({ ...draft, name }).name).toBeUndefined();
  });

  it('refuses an event name that is blank, and a window the API refuses, naming the first field', () => {
    const problems = draftProblems({ ...draft, event_name: ' ', window: '8761' });
    expect(Object.keys(problems)).toEqual(['event_name', 'conversion_window_hours']);
    expect(firstProblem(problems)).toBe('event_name');
    expect(draftProblems({ ...draft, window: '1.5' }).conversion_window_hours).toBe(LIBRARY_COPY.windowInvalid);
    expect(draftProblems({ ...draft, window: '' })).toEqual({});
  });

  it('createBody trims, and leaves out a blank description and a blank window', () => {
    expect(createBody({ ...draft, name: ' Rev ', event_name: ' p ' })).toEqual({
      name: 'Rev',
      event_name: 'p',
      metric_type: 'conversion',
      lower_is_better: false,
    });
    expect(createBody({ ...draft, description: 'd', window: ' 24 ' })).toMatchObject({
      description: 'd',
      conversion_window_hours: 24,
    });
  });

  it('changesBody sends exactly what changed, and null for a cleared description or window', () => {
    const stored = {
      id: ID,
      name: 'Revenue',
      description: 'Spend',
      event_name: 'purchase',
      metric_type: 'revenue',
      lower_is_better: false,
      conversion_window_hours: 168,
    } as LibraryMetric;
    expect(changesBody(stored, draftOf(stored))).toEqual({});
    expect(changesBody(stored, { ...draftOf(stored), name: ' Revenue ' })).toEqual({});
    expect(changesBody(stored, { ...draftOf(stored), description: '', window: '' })).toEqual({
      description: null,
      conversion_window_hours: null,
    });
    expect(
      changesBody(stored, { ...draftOf(stored), metric_type: 'count', lower_is_better: true, window: '24' }),
    ).toEqual({ metric_type: 'count', lower_is_better: true, conversion_window_hours: 24 });
  });
});

describe('what differs, and what changed here', () => {
  it('narrows the server list to the measuring fields, in the editor order, and never counts a name', () => {
    expect(measuringDiffs(['name', 'description'])).toEqual([]);
    expect(measuringDiffs(['name', 'event_name', 'conversion_window_hours', 'lower_is_better'])).toEqual([
      'event_name',
      'lower_is_better',
      'conversion_window_hours',
    ]);
  });

  it('writes a value in words', () => {
    expect(valueWords('metric_type', 'revenue')).toBe('Revenue');
    expect(valueWords('lower_is_better', true)).toBe('yes');
    expect(valueWords('lower_is_better', false)).toBe('no');
    expect(valueWords('conversion_window_hours', 168)).toBe('7 days');
    expect(valueWords('conversion_window_hours', null)).toBe('none');
    expect(valueWords('event_name', 'purchase')).toBe('purchase');
  });

  const row = (overrides: Partial<MetricFormData> = {}): MetricFormData => ({
    name: 'Revenue per user',
    event_name: 'purchase',
    metric_type: 'revenue',
    is_primary: false,
    lower_is_better: true,
    conversion_window_text: '168',
    fromLibrary: {
      library_metric_id: ID,
      name: 'Revenue per user',
      description: null,
      event_name: 'purchase',
      metric_type: 'revenue',
      lower_is_better: true,
      conversion_window_hours: 168,
    },
    ...overrides,
  });

  it('changedHere names each changed measuring field, and a rename none', () => {
    expect(changedHere(row())).toEqual([]);
    expect(changedHere(row({ name: 'Spend' }))).toEqual([]);
    expect(changedHere(row({ event_name: 'x', metric_type: 'count', lower_is_better: false, conversion_window_text: '' }))).toEqual([
      'event name',
      'type',
      'lower is better',
      'conversion window',
    ]);
    expect(changedHere(row({ conversion_window_text: ' 168 ' }))).toEqual([]);
    expect(changedHere(row({ conversion_window_text: 'abc' }))).toEqual(['conversion window']);
  });

  it('changedHere is empty for a row that was not picked', () => {
    expect(changedHere({ ...row(), fromLibrary: undefined })).toEqual([]);
  });
});

describe('already added', () => {
  it('compares the trimmed names exactly, case included', () => {
    expect(alreadyAdded('Revenue', [{ name: 'Revenue' }])).toBe(true);
    expect(alreadyAdded(' Revenue ', [{ name: '  Revenue' }])).toBe(true);
    expect(alreadyAdded('Revenue', [{ name: 'revenue' }])).toBe(false);
    expect(alreadyAdded('Revenue', [{ name: 'Revenue per user' }])).toBe(false);
    expect(alreadyAdded('Revenue', [])).toBe(false);
  });
});

describe('sentences', () => {
  it('counts in words, singular and plural', () => {
    expect(usedByText(0)).toBe('Used by 0 experiments');
    expect(usedByText(1)).toBe('Used by 1 experiment');
    expect(usedByText(3)).toBe('Used by 3 experiments');
    expect(saveConfirm('Revenue', 1)).toContain('The 1 experiment that uses it keeps its own copy');
    expect(saveConfirm('Revenue', 2)).toContain('The 2 experiments that use it keep its own copy');
    expect(archiveConfirm('Revenue', 0)).toBe('Archive “Revenue”? It leaves the picker. You can restore it.');
    expect(archiveConfirm('Revenue', 2)).toContain('The 2 experiments that use it keep its copy and results.');
  });
});

describe('failures', () => {
  const failure = (status: number, detail?: unknown, extra: Record<string, unknown> = {}) =>
    new ApiError({ status, detail, ...extra });

  it('a status chooses one fixed sentence, never the server text', () => {
    expect(libraryErrorCopy('list', failure(500, 'Traceback PLANTED'))).toBe(LIBRARY_COPY.loadFailed);
    expect(libraryErrorCopy('load', failure(404, 'No library metric has this id.'))).toBe(LIBRARY_COPY.notFound);
    expect(libraryErrorCopy('uses', failure(500, 'PLANTED'))).toBe(LIBRARY_COPY.usesFailed);
    expect(libraryErrorCopy('save', failure(500, 'PLANTED'))).toBe(LIBRARY_COPY.saveFailed);
    expect(libraryErrorCopy('archive', failure(403, 'Not enough permissions'))).toBe(LIBRARY_COPY.readOnly);
    expect(libraryErrorCopy('list', failure(403, 'Not enough permissions'))).toBe(LIBRARY_COPY.refused);
    expect(libraryErrorCopy('save', new Error('PLANTED'))).toBe(LIBRARY_COPY.saveFailed);
  });

  it('the 409 for a taken name shows the API sentence, on save and on restore; any other 409 does not', () => {
    const taken = failure(409, { code: NAME_TAKEN_CODE, message: 'A library metric that is not archived already has this name.' });
    expect(libraryErrorCopy('save', taken)).toBe('A library metric that is not archived already has this name.');
    expect(libraryErrorCopy('restore', taken)).toBe('A library metric that is not archived already has this name.');
    expect(libraryErrorCopy('save', failure(409, 'PLANTED conflict'))).toBe(LIBRARY_COPY.saveFailed);
  });

  it('a demo refusal shows the API sentence before any status copy', () => {
    const demo = failure(403, { code: DEMO_READ_ONLY_CODE, message: 'Read-only demo.' });
    expect(libraryErrorCopy('save', demo)).toBe('Read-only demo.');
    expect(isRefusal(demo)).toBe(false);
    expect(isRefusal(failure(403, 'Not enough permissions'))).toBe(true);
    expect(isRefusal(failure(500))).toBe(false);
  });

  it('a 422 is read by the field it names, the API sentence for each, and the first sentence wins', () => {
    const refused = fieldRefusals(
      failure(422, [
        { loc: ['body', 'name'], msg: 'first', type: 'x' },
        { loc: ['body', 'name'], msg: 'second', type: 'x' },
        { loc: ['body', 'conversion_window_hours'], msg: 'window', type: 'x' },
        { loc: ['body', 'is_primary'], msg: 'not a field here', type: 'x' },
      ]),
    );
    expect(refused).toEqual({ name: 'first', conversion_window_hours: 'window' });
    expect(fieldRefusals(failure(500, []))).toEqual({});
    expect(fieldRefusals(failure(422, 'text'))).toEqual({});
  });
});
