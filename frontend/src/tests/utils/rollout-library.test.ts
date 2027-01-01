/**
 * A rollout schedule's guardrail filled from the metric library (beta): which
 * library metrics are offered, and what a fill copies.
 *
 * What is pinned:
 *  - the types a rollout guardrail takes are the API's own enum for
 *    `RolloutGuardrailSettings.metric_type`, read from the OpenAPI snapshot,
 *    which the server builds from the tuple it refuses every other type with;
 *    the set has one member, and the request sends it;
 *  - only a library metric that is not archived, has no conversion window and
 *    is of that type is offered;
 *  - every field of `LibraryMetricResponse` is in exactly one class: copied
 *    into the guardrail, offered only when null, not copied, or the library's
 *    own record; a fill copies the first and nothing of the others.
 */
import fs from 'fs';
import path from 'path';
import type { LibraryMetric } from '@/services/metricLibrary';
import {
  EMPTY_ROLLOUT_GUARDRAIL,
  ROLLOUT_GUARDRAIL_METRIC_TYPES,
  ROLLOUT_LIBRARY_FIELDS,
  offeredForRollout,
  rolloutGuardrailFromLibrary,
  rolloutGuardrailRequest,
} from '@/utils/guardrails';
import { shapeErrors } from '../helpers/openapiShape';

type Schema = { properties?: Record<string, { enum?: unknown }> };

/** A component schema of the full-profile snapshot, read as openapiShape reads it. */
function component(name: string): Schema {
  const file = path.resolve(__dirname, '..', '..', '..', '..', 'docs', 'api', 'openapi-v1.full.json');
  const spec = JSON.parse(fs.readFileSync(file, 'utf8')) as { components: { schemas: Record<string, Schema> } };
  return spec.components.schemas[name];
}

const base: LibraryMetric = {
  id: 'lib-PLANTED-id',
  name: 'Checkout rate',
  description: 'PLANTED-description',
  event_name: 'checkout_done',
  metric_type: 'conversion',
  lower_is_better: true,
  conversion_window_hours: null,
  archived: false,
  archived_at: null,
  experiment_count: 3,
  created_at: '2026-10-01T10:00:00',
  updated_at: '2026-10-02T10:00:00',
};

describe('the one type a rollout guardrail takes', () => {
  it('is the API enum, read from the snapshot: one member, and the request sends it', () => {
    const fromApi = component('RolloutGuardrailSettings').properties?.metric_type?.enum;
    // A missing key or an empty list must not pass as equal.
    expect(Array.isArray(fromApi)).toBe(true);
    expect(fromApi as unknown[]).toHaveLength(1);
    expect([...ROLLOUT_GUARDRAIL_METRIC_TYPES]).toEqual(fromApi);
    expect(ROLLOUT_GUARDRAIL_METRIC_TYPES).toHaveLength(1);
    const sent = rolloutGuardrailRequest({ ...EMPTY_ROLLOUT_GUARDRAIL, name: 'A', event_name: 'e', threshold: '2' });
    expect(sent.metric_type).toBe(ROLLOUT_GUARDRAIL_METRIC_TYPES[0]);
  });
});

describe('which library metrics are offered', () => {
  const cases: Array<[string, boolean, LibraryMetric]> = [
    ['a conversion metric with no window', true, base],
    ['a conversion metric with a 168 h window', false, { ...base, id: 'lib-week', conversion_window_hours: 168 }],
    ['a revenue metric', false, { ...base, id: 'lib-rev', metric_type: 'revenue' }],
    ['a count metric', false, { ...base, id: 'lib-count', metric_type: 'count' }],
    ['a duration metric', false, { ...base, id: 'lib-dur', metric_type: 'duration' }],
    ['a custom metric', false, { ...base, id: 'lib-custom', metric_type: 'custom' }],
    [
      'a funnel metric',
      false,
      { ...base, id: 'lib-funnel', metric_type: 'funnel', definition: { steps: ['view', 'purchase'] } },
    ],
    [
      'an archived conversion metric',
      false,
      { ...base, id: 'lib-old', archived: true, archived_at: '2026-10-05T10:00:00' },
    ],
  ];

  it.each(cases)('%s is a LibraryMetricResponse', (_label, _offered, metric) => {
    expect(shapeErrors('LibraryMetricResponse', metric)).toEqual([]);
  });

  it.each(cases)('%s: offered %s', (_label, offered, metric) => {
    expect(offeredForRollout(metric)).toBe(offered);
  });
});

describe('what a fill copies', () => {
  const classes = ROLLOUT_LIBRARY_FIELDS as Record<string, readonly string[]>;

  it('every field of LibraryMetricResponse is in exactly one class, and no class names another', () => {
    const fields = Object.keys(component('LibraryMetricResponse').properties ?? {}).sort();
    expect(fields.length).toBeGreaterThan(0);
    const classified = Object.values(classes).flat();
    for (const field of fields) {
      expect([field, classified.filter((f) => f === field).length]).toEqual([field, 1]);
    }
    expect([...classified].sort()).toEqual(fields);
  });

  it('the classes, as written', () => {
    expect(classes).toEqual({
      carried: ['name', 'event_name', 'metric_type', 'lower_is_better'],
      offeredOnlyWhenNull: [
        'conversion_window_hours',
        'delay_hours',
        'lookback_hours',
        'unavailable_reason',
        'definition',
      ],
      notCarried: ['description'],
      record: ['id', 'archived', 'archived_at', 'experiment_count', 'created_at', 'updated_at'],
    });
  });

  it('a fill sends each copied field as the library metric holds it, and nothing of the others', () => {
    const draft = rolloutGuardrailFromLibrary(base);
    const sent = rolloutGuardrailRequest({ ...draft, threshold: '2' }) as unknown as Record<string, unknown>;
    for (const field of classes.carried) {
      expect([field, sent[field]]).toEqual([field, (base as unknown as Record<string, unknown>)[field]]);
    }
    const text = JSON.stringify({ draft, sent });
    for (const field of [...classes.notCarried, ...classes.record, ...classes.offeredOnlyWhenNull]) {
      expect([field, field in sent, field in draft]).toEqual([field, false, false]);
    }
    expect(text).not.toContain('PLANTED');
  });

  it('a fill starts as any new guardrail: threshold blank, Alert only, 1000 users', () => {
    const draft = rolloutGuardrailFromLibrary(base);
    expect(draft).toStrictEqual({
      ...EMPTY_ROLLOUT_GUARDRAIL,
      name: 'Checkout rate',
      event_name: 'checkout_done',
      lower_is_better: true,
      fromLibrary: 'Checkout rate',
    });
    expect(draft.action).toBe('alert');
    expect(draft.threshold).toBe('');
    expect(draft.min_users).toBe('1000');
  });
});
