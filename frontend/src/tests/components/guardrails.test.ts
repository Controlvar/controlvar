/**
 * Guardrails (beta, #2218) as the dashboard reads, words and sends them, as
 * pure functions. The page tests (experiment-new-guardrail,
 * experiment-detail-guardrail, feature-flag-rollout-guardrails) hold the
 * screens; these hold the rules under them.
 */
import {
  buildCreatePayload,
  buildDesignPayload,
  createInitialFormState,
  MetricFormData,
} from '@/components/experiments/new/formState';
import {
  DEFAULT_GUARDRAIL_ACTION,
  EMPTY_ROLLOUT_GUARDRAIL,
  METRIC_ACTION_LABELS,
  METRIC_GUARDRAIL_ACTIONS,
  METRIC_WHAT_COUNTS,
  NOT_MEASURED_SENTENCES,
  ROLLOUT_ACTED_LINES,
  ROLLOUT_ACTION_LABELS,
  ROLLOUT_GUARDRAIL_ACTIONS,
  ROLLOUT_WHAT_COUNTS,
  STATE_LABELS,
  THRESHOLD_REFUSAL,
  metricGuardrailSettings,
  parseMinUsers,
  parseThreshold,
  stateWords,
} from '@/utils/guardrails';
import * as guardrails from '@/utils/guardrails';
import { shapeErrors } from '../helpers/openapiShape';

/**
 * The `action` values a component of the OpenAPI snapshot accepts, read from
 * the shape checker's own refusal of a value outside them.
 */
function actionEnum(schemaName: string, others: Record<string, unknown>): string[] {
  const errors = shapeErrors(schemaName, { ...others, action: '?' });
  const match = /\.action: "\?" is not one of (\[.*\])$/.exec(errors[0] ?? '');
  if (!match) throw new Error(`no action enum in ${JSON.stringify(errors)}`);
  return JSON.parse(match[1]);
}
const ROLLOUT_OTHERS = { name: 'n', event_name: 'e', max_harm_percent: 1 };

/** Every reason a check writes; `not_checked_yet` has its own two sentences. */
const REASONS = [
  'too_few_users',
  'evaluated_locally',
  'no_recent_events',
  'no_comparison_group',
  'control_is_zero',
  'no_variance',
  'check_failed',
];

const check = (overrides: Record<string, unknown> = {}) => ({
  state: 'not_measured',
  reason: 'not_checked_yet',
  reading: null as Record<string, unknown> | null,
  min_users: 1000,
  max_harm_percent: 2,
  ...overrides,
});

describe('the threshold and the users, read as the API reads them', () => {
  it.each(['0', '2.5', '100', '100.0', ' 7 ', '0.1234'])('a threshold of "%s" is accepted', (typed) => {
    expect(parseThreshold(typed).ok).toBe(true);
  });

  it.each(['', '-1', '100.5', '1e2', 'abc', '101', '0.12345', '2,5', 'Infinity', 'NaN'])(
    'a threshold of "%s" is refused',
    (typed) => {
      expect(parseThreshold(typed)).toEqual({ ok: false });
    },
  );

  it('the refusal names both rules: .5 lacks a digit before the point, 0.00001 has five after it', () => {
    expect(parseThreshold('.5')).toEqual({ ok: false });
    expect(parseThreshold('0.00001')).toEqual({ ok: false });
    expect(parseThreshold('0.5')).toEqual({ ok: true, value: 0.5 });
    expect(THRESHOLD_REFUSAL).toBe(
      'Enter a number from 0 to 100 in digits, with a digit before any point and at most four after it, such as 2, 0.5 or 2.25.',
    );
  });

  it('100 and 0 are the bounds, and 100.0001 is out', () => {
    expect(parseThreshold('100')).toEqual({ ok: true, value: 100 });
    expect(parseThreshold('0')).toEqual({ ok: true, value: 0 });
    expect(parseThreshold('100.0001')).toEqual({ ok: false });
  });

  it.each([
    ['100', 100],
    ['1000000', 1_000_000],
    ['1000', 1000],
  ])('users of "%s" are accepted as %p', (typed, value) => {
    expect(parseMinUsers(typed)).toEqual({ ok: true, value });
  });

  it.each(['99', '1000001', '1000.5', '1,000', '', 'abc', '-100', '1e3'])('users of "%s" are refused', (typed) => {
    expect(parseMinUsers(typed)).toEqual({ ok: false });
  });
});

describe('the actions are the API’s, alert first and preselected', () => {
  it('a metric’s actions equal GuardrailSettings.action', () => {
    expect([...METRIC_GUARDRAIL_ACTIONS]).toEqual(actionEnum('GuardrailSettings', { max_harm_percent: 1 }));
    expect(Object.keys(METRIC_ACTION_LABELS)).toEqual([...METRIC_GUARDRAIL_ACTIONS]);
  });

  it('a schedule’s actions equal RolloutGuardrailSettings.action', () => {
    expect([...ROLLOUT_GUARDRAIL_ACTIONS]).toEqual(actionEnum('RolloutGuardrailSettings', ROLLOUT_OTHERS));
    expect(Object.keys(ROLLOUT_ACTION_LABELS)).toEqual([...ROLLOUT_GUARDRAIL_ACTIONS]);
  });

  it('each action is accepted by its schema, and the other form’s is not', () => {
    for (const action of METRIC_GUARDRAIL_ACTIONS) {
      expect(shapeErrors('GuardrailSettings', { max_harm_percent: 1, action })).toEqual([]);
    }
    for (const action of ROLLOUT_GUARDRAIL_ACTIONS) {
      expect(shapeErrors('RolloutGuardrailSettings', { ...ROLLOUT_OTHERS, action })).toEqual([]);
    }
    expect(shapeErrors('GuardrailSettings', { max_harm_percent: 1, action: 'roll_back' })).not.toEqual([]);
    expect(shapeErrors('RolloutGuardrailSettings', { ...ROLLOUT_OTHERS, action: 'pause' })).not.toEqual([]);
  });

  it('every new guardrail starts with alert, in both forms', () => {
    expect(DEFAULT_GUARDRAIL_ACTION).toBe('alert');
    expect(METRIC_GUARDRAIL_ACTIONS[0]).toBe('alert');
    expect(ROLLOUT_GUARDRAIL_ACTIONS[0]).toBe('alert');
    expect(EMPTY_ROLLOUT_GUARDRAIL.action).toBe('alert');
    const row: MetricFormData = { name: 'A', event_name: 'a', metric_type: 'conversion', is_primary: true, guardrail_on: true, guardrail_threshold_text: '1' };
    expect(metricGuardrailSettings(row)?.action).toBe('alert');
  });

  it('no metric guardrail offers roll back, and no schedule guardrail offers pause', () => {
    expect(METRIC_GUARDRAIL_ACTIONS as readonly string[]).not.toContain('roll_back');
    expect(ROLLOUT_GUARDRAIL_ACTIONS as readonly string[]).not.toContain('pause');
  });
});

describe('the words of a check', () => {
  it('every reason a check writes has its own sentence', () => {
    expect(Object.keys(NOT_MEASURED_SENTENCES).sort()).toEqual([...REASONS].sort());
  });

  it.each(REASONS)('not measured, %s: "Not measured" and a sentence, never the no-breach words', (reason) => {
    const words = stateWords(check({ reason }), { subject: 'schedule', active: true, eventName: 'purchase' });
    expect(words.state).toBe('not_measured');
    expect(words.label).toBe('Not measured');
    expect(words.sentence).toBeTruthy();
    expect(words.sentence).not.toMatch(/worse than the threshold/);
    expect(words.label).not.toBe(STATE_LABELS.no_breach);
  });

  it('not checked yet: before activation and after, for an experiment and a schedule', () => {
    const at = (subject: 'experiment' | 'schedule', active: boolean) =>
      stateWords(check(), { subject, active, eventName: 'e' }).sentence;
    expect(at('experiment', false)).toBe('checked once the experiment is active, every 15 minutes by default.');
    expect(at('experiment', true)).toBe('the first check runs within 15 minutes.');
    expect(at('schedule', false)).toBe('checked once the schedule is active, every 15 minutes by default.');
  });

  it('a reason with no sentence gives the label alone, not another state’s words', () => {
    const words = stateWords(check({ reason: 'something_new' }), { subject: 'experiment', active: true, eventName: 'e' });
    expect(words).toEqual({ state: 'not_measured', label: 'Not measured', sentence: null });
  });

  // The four words of approval, spelled with classes so this file's own lines do not carry them.
  const APPROVAL = /\b(h[e]althy|p[a]ssed|s[a]fe|O[K])\b/i;

  it('no label or sentence gives a word of approval', () => {
    const texts: string[] = [
      ...Object.values(STATE_LABELS),
      ...Object.values(ROLLOUT_ACTED_LINES),
      ...REASONS.map((reason) => stateWords(check({ reason }), { subject: 'experiment', active: true, eventName: 'e' }).sentence ?? ''),
      stateWords(check({ state: 'no_breach', reason: null }), { subject: 'experiment', active: true, eventName: 'e' }).sentence ?? '',
    ];
    for (const value of Object.values(guardrails)) if (typeof value === 'string') texts.push(value);
    for (const text of texts) expect(text).not.toMatch(APPROVAL);
    // The probe fires: each of the four words is caught, and "safety" is not.
    for (const word of ['Heal' + 'thy', 'pas' + 'sed', 'sa' + 'fe', 'O' + 'K']) expect(`a ${word} b`).toMatch(APPROVAL);
    expect('safety configuration').not.toMatch(APPROVAL);
  });

  it('what counts: the two fixed texts, word for word', () => {
    expect(METRIC_WHAT_COUNTS).toBe('Every event your production keys send counts, browser and mobile keys included.');
    expect(ROLLOUT_WHAT_COUNTS).toMatch(/^A guardrail counts the evaluations and events of every production key/);
  });

  it('a failed rollback is not told as one that acted', () => {
    expect(ROLLOUT_ACTED_LINES.failed).toBe('The rollback failed; it is tried again at the next check.');
    expect(ROLLOUT_ACTED_LINES.failed).not.toMatch(/rolled the flag back|paused/);
  });
});

describe('a metric row’s guardrail in a request', () => {
  const stored = { max_harm_percent: 33.333333333333336, action: 'pause' as const, min_users: 400 };
  const carried = {
    description: null,
    aggregation_method: null,
    minimum_sample_size: null,
    expected_effect: null,
    event_value_path: null,
    guardrail: stored,
    library_metric_id: null,
  };
  const row = (overrides: Partial<MetricFormData>): MetricFormData => ({
    name: 'Checkout',
    event_name: 'purchase',
    metric_type: 'conversion',
    is_primary: true,
    ...overrides,
  });

  it('a row without the guardrail fields keeps its stored guardrail', () => {
    expect(metricGuardrailSettings(row({ carried }))).toEqual(stored);
  });

  it('a row with no stored guardrail and no fields has none', () => {
    expect(metricGuardrailSettings(row({}))).toBeNull();
  });

  it('a seeded, untouched box sends the stored number back, never its text read again', () => {
    expect(
      metricGuardrailSettings(
        row({ carried, guardrail_on: true, guardrail_threshold_text: String(stored.max_harm_percent), guardrail_min_users_text: '400' }),
      ),
    ).toEqual(stored);
  });

  it('a box changed to text that does not read sends the stored number, never null or NaN', () => {
    const sent = metricGuardrailSettings(row({ carried, guardrail_on: true, guardrail_threshold_text: 'abc' }));
    expect(sent).toEqual(stored);
  });

  it('unticked sends null', () => {
    expect(metricGuardrailSettings(row({ carried, guardrail_on: false }))).toBeNull();
  });

  it('a create body with one ticked is an ExperimentCreate; unticked has no key', () => {
    const state = {
      ...createInitialFormState(),
      name: 'Checkout copy',
      metrics: [
        row({ guardrail_on: true, guardrail_threshold_text: '2', guardrail_action: 'pause', guardrail_min_users_text: '500' }),
        row({ name: 'Signup', event_name: 'signup', is_primary: false }),
      ],
    };
    const body = buildCreatePayload(state);
    expect(body.metrics[0].guardrail).toStrictEqual({ max_harm_percent: 2, action: 'pause', min_users: 500 });
    expect(body.metrics[1]).not.toHaveProperty('guardrail');
    // As it goes over the wire: an undefined field is left out.
    expect(shapeErrors('ExperimentCreate', JSON.parse(JSON.stringify(body)))).toEqual([]);
  });

  it('a design body is an ExperimentUpdate, a row without the fields included', () => {
    const state = {
      ...createInitialFormState(),
      metrics: [row({ carried }), row({ name: 'Signup', event_name: 'signup', is_primary: false, guardrail_on: false })],
    };
    const body = buildDesignPayload(state);
    expect(body.metrics.map((m) => m.guardrail)).toEqual([stored, null]);
    expect(shapeErrors('ExperimentUpdate', body)).toEqual([]);
  });
});
