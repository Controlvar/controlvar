/**
 * The pure side of a flag's Prerequisites section (#2014): the words a row
 * reads as, the requirement choices, the held-off reasons, when the rows
 * differ from the stored list, and where a 422's entries go.
 */
import {
  AT_MOST_TEN,
  CANNOT_CHANGE,
  NOT_SAVED_OLDER_API,
  heldOffReason,
  heldOffText,
  isRouteMissing,
  placeRefusals,
  prerequisiteText,
  removeLabel,
  requirementOptions,
  RequiredFlag,
  sameList,
  saveFailureText,
} from '@/utils/flagPrerequisites';
import { ApiError } from '@/services/api';
import refusal from '@/tests/fixtures/demo-read-only-refusal.json';

function flag(overrides: Partial<RequiredFlag> = {}): RequiredFlag {
  return {
    id: 'flag-p',
    key: 'plan',
    name: 'Plan',
    status: 'active',
    is_active: true,
    value_type: 'string',
    on_value: 'pro',
    off_value: 'free',
    split: null,
    targeting_rules: null,
    ...overrides,
  };
}

const labels = (required: RequiredFlag | undefined, stored?: Parameters<typeof requirementOptions>[1]) =>
  requirementOptions(required, stored).map((option) => option.label);

describe('a row as text', () => {
  it('reads "<key> is on" or "<key> serves <value as JSON>"', () => {
    expect(prerequisiteText({ key: 'new-checkout', is: 'on' })).toBe('new-checkout is on');
    expect(prerequisiteText({ key: 'plan', value: 'pro' })).toBe('plan serves "pro"');
    expect(prerequisiteText({ key: 'level', value: 3 })).toBe('level serves 3');
    expect(prerequisiteText({ key: 'theme', value: { dark: true } })).toBe('theme serves {"dark":true}');
  });

  it('names Remove by the key chosen, or by the row while none is', () => {
    expect(removeLabel('new-checkout', 2)).toBe('Remove prerequisite new-checkout');
    expect(removeLabel('', 2)).toBe('Remove prerequisite 2');
  });

  it('says the limit in words', () => {
    expect(AT_MOST_TEN).toBe('A flag can require at most 10 flags.');
  });
});

describe('the requirement choices', () => {
  it('a boolean flag, or one not known, offers only "is on"', () => {
    expect(labels(flag({ value_type: 'boolean', on_value: true, off_value: false }))).toEqual(['is on']);
    expect(labels(flag({ value_type: undefined }))).toEqual(['is on']);
    expect(labels(undefined)).toEqual(['is on']);
  });

  it('a string flag offers its on value, its split and its rule value, once each, never its off value', () => {
    const required = flag({
      split: [
        { value: 'pro', weight: 40 },
        { value: 'team', weight: 40 },
        { value: 'free', weight: 20 },
      ],
      targeting_rules: { logical_operator: 'AND', groups: [], value: 'enterprise' },
    });
    expect(labels(required)).toEqual(['is on', 'serves "pro"', 'serves "team"', 'serves "enterprise"']);
  });

  it("reads a native rule set's own values and its default", () => {
    const required = flag({
      targeting_rules: { rules: [{ id: 'r1', value: 'gold' }, { id: 'r2' }], default_rule: { value: 'silver' } },
    });
    expect(labels(required)).toEqual(['is on', 'serves "pro"', 'serves "gold"', 'serves "silver"']);
  });

  it('compares numbers as numbers and never offers a number as a boolean', () => {
    const required = flag({ value_type: 'number', on_value: 3, off_value: 0, split: [{ value: 3.0, weight: 50 }, { value: 7, weight: 50 }] });
    expect(labels(required)).toEqual(['is on', 'serves 3', 'serves 7']);
  });

  it('keeps a stored value as a choice, exactly as stored, when Production does not serve it', () => {
    const options = requirementOptions(flag(), { on: false, value: 'staging-only' });
    expect(options.map((o) => o.label)).toEqual(['is on', 'serves "pro"', 'serves "staging-only"']);
    expect(options[2].requirement).toEqual({ on: false, value: 'staging-only' });
  });

  it('keeps a stored json value in its own form where Production serves an equal one', () => {
    const options = requirementOptions(
      flag({ value_type: 'json', on_value: { a: 1, b: 2 }, off_value: {} }),
      { on: false, value: { b: 2, a: 1 } },
    );
    expect(options).toHaveLength(2);
    expect(JSON.stringify(options[1].requirement)).toBe(JSON.stringify({ on: false, value: { b: 2, a: 1 } }));
  });
});

describe('held off', () => {
  it('in Production: archived, then off; on holds nothing', () => {
    expect(heldOffReason({ status: 'archived', is_active: false }, 'production', undefined)).toBe('archived');
    expect(heldOffReason({ status: 'inactive', is_active: false }, 'production', undefined)).toBe('off');
    expect(heldOffReason({ status: 'active', is_active: true }, 'production', undefined)).toBeNull();
  });

  it('outside Production: archived anywhere, then not configured there, then off there', () => {
    const on = { status: 'active', is_active: true, configured: true };
    expect(heldOffReason({ status: 'archived' }, 'staging', on)).toBe('archived');
    expect(heldOffReason({ status: 'active' }, 'staging', undefined)).toBe('not_configured');
    expect(heldOffReason({ status: 'active' }, 'staging', { ...on, configured: false })).toBe('not_configured');
    expect(heldOffReason({ status: 'active' }, 'development', { ...on, status: 'inactive', is_active: false })).toBe('off');
    expect(heldOffReason({ status: 'inactive' }, 'staging', on)).toBeNull();
  });

  it('says each reason in words, naming the environment', () => {
    expect(heldOffText('off', 'new-checkout', 'production')).toBe(
      'Off for every user in Production: its prerequisite new-checkout is off there.',
    );
    expect(heldOffText('not_configured', 'new-checkout', 'staging')).toBe(
      'Off for every user in Staging: its prerequisite new-checkout is not configured there.',
    );
    expect(heldOffText('archived', 'new-checkout', 'development')).toBe(
      'Off for every user: its prerequisite new-checkout is archived.',
    );
  });
});

describe('the rows against the stored list', () => {
  it('are the same in any order, with values compared as the API does', () => {
    const stored = [{ key: 'a', is: 'on' as const }, { key: 'b', value: 3 }];
    expect(sameList([{ key: 'b', value: 3.0 }, { key: 'a', is: 'on' }], stored)).toBe(true);
    expect(sameList([{ key: 'a', is: 'on' }], stored)).toBe(false);
    expect(sameList([{ key: 'a', is: 'on' }, { key: 'b', is: 'on' }], stored)).toBe(false);
    expect(sameList([{ key: 'a', is: 'on' }, { key: 'b', value: '3' }], stored)).toBe(false);
    expect(sameList([], [])).toBe(true);
  });
});

describe("a 422's entries", () => {
  it('go to their row by index and field; anything else to the section', () => {
    const placed = placeRefusals([
      { type: 'listed_twice', loc: ['body', 'prerequisites', 1, 'key'], msg: 'listed twice' },
      { type: 'off_value', loc: ['body', 'prerequisites', 0, 'value'], msg: 'off value' },
      { type: 'too_long', loc: ['body', 'prerequisites'], msg: 'List should have at most 10 items' },
    ]);
    expect(placed).toEqual({
      rows: { 0: [{ field: 'value', message: 'off value' }], 1: [{ field: 'key', message: 'listed twice' }] },
      other: ['List should have at most 10 items'],
    });
    expect(placeRefusals('not a list')).toBeNull();
  });
});

describe('an API without the routes', () => {
  it("is told by its own 404, never by the flag route's", () => {
    expect(isRouteMissing(new ApiError({ status: 404, detail: 'Not Found' }))).toBe(true);
    expect(isRouteMissing(new ApiError({ status: 404, detail: 'Feature flag not found' }))).toBe(false);
    expect(isRouteMissing(new ApiError({ status: 500, detail: 'Not Found' }))).toBe(false);
  });
});

describe('what a failed save says', () => {
  it("is the answer's own sentence wherever it sent one", () => {
    expect(saveFailureText(new ApiError({ status: 403, detail: 'Not enough permissions to update this feature flag' }))).toBe(
      'Not enough permissions to update this feature flag',
    );
    expect(saveFailureText(new ApiError({ status: 404, detail: 'Feature flag not found' }))).toBe('Feature flag not found');
    expect(
      saveFailureText(
        new ApiError({ status: 409, detail: { code: 'prerequisite_too_deep', message: 'Too deep.', path: ['a', 'b'] } }),
      ),
    ).toBe('Too deep.');
    expect(saveFailureText(new ApiError({ status: 500, detail: "Could not update the feature flag's prerequisites" }))).toBe(
      "Could not update the feature flag's prerequisites",
    );
  });

  it('is a fixed sentence only where the answer has none, or the API has no such route', () => {
    expect(saveFailureText(new ApiError({ status: 403, detail: { reason: 'x' } }))).toBe(CANNOT_CHANGE);
    expect(saveFailureText(new ApiError({ status: 404, detail: 'Not Found' }))).toBe(NOT_SAVED_OLDER_API);
  });

  it("asks for the read-only demo's refusal first", () => {
    const err = new ApiError({ status: refusal.status, detail: refusal.body.detail });
    expect(saveFailureText(err)).toBe(refusal.body.detail.message);
  });
});
