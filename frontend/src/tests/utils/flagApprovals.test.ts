/**
 * The approval helpers (#2013): the policy read, a request's change as text,
 * and the dashboard's copies of the API's refusals.
 *
 * Four of the dashboard's sentences are the API's own, shown before anything
 * is sent as the reason a control does nothing. Each is held here to the text
 * of `backend/app/api/flag_approval_gate.py`, read as a file, so a change to
 * either side fails until the other follows.
 */
import fs from 'fs';
import path from 'path';
import {
  OWN_REQUEST_REFUSED,
  ROLLOUT_REFUSED,
  approverRefusalText,
  changeRows,
  flagLevelRefusalText,
  formatUtc,
  protectedEnvironments,
  readPolicies,
  requiresApproval,
} from '@/utils/flagApprovals';

const GATE = fs.readFileSync(
  path.resolve(__dirname, '..', '..', '..', '..', 'backend', 'app', 'api', 'flag_approval_gate.py'),
  'utf8',
);

/** The Python source from `marker` to the end of the parenthesised block that follows it. */
function block(marker: string, close: string): string {
  const start = GATE.indexOf(marker);
  if (start < 0) throw new Error(`flag_approval_gate.py has no ${marker}`);
  const end = GATE.indexOf(close, start);
  if (end < 0) throw new Error(`no ${JSON.stringify(close)} after ${marker}`);
  return GATE.slice(start, end);
}

/** The string literals of a block, joined as Python joins adjacent literals. */
function joined(text: string): string {
  // Array.from, not a spread: the transpiled spread of an iterator is empty.
  return Array.from(text.matchAll(/f?"((?:[^"\\\n]|\\.)*)"/g), (m) => m[1]).join('');
}

function returned(def: string): string {
  const body = block(`def ${def}(`, '\n\n');
  const at = body.indexOf('return (');
  if (at < 0) throw new Error(`${def} has no return (`);
  return joined(body.slice(at));
}

describe("the dashboard's copies of the API's refusals are the API's words", () => {
  it('the rollout refusal', () => {
    expect(joined(block('ROLLOUT_REFUSED = (', '\n)'))).toBe(ROLLOUT_REFUSED);
  });

  it('the refusal of a change that applies in every environment, with its environments', () => {
    const template = returned('flag_level_refusal_text');
    expect(template).toContain("{', '.join(environments)}");
    expect(flagLevelRefusalText(['production', 'staging'])).toBe(
      template.replace("{', '.join(environments)}", 'production, staging'),
    );
  });

  it('the refusal of someone who may not decide, for each approver role', () => {
    const template = returned('approver_refusal_text');
    const who = /who = "([^"]*)" if role == "DEVELOPER" else "([^"]*)"/.exec(GATE);
    expect(who).not.toBeNull();
    const [, developer, admin] = who!;
    const fill = (environment: string, roles: string) =>
      template.replace('{environment}', environment).replace('{who}', roles);
    expect(approverRefusalText('production', 'ADMIN')).toBe(fill('production', admin));
    expect(approverRefusalText('staging', 'DEVELOPER')).toBe(fill('staging', developer));
  });

  it("the requester's own request", () => {
    expect(/OWN_REQUEST_REFUSED = "([^"]*)"/.exec(GATE)?.[1]).toBe(OWN_REQUEST_REFUSED);
  });
});

describe('the policy read', () => {
  const answer = [
    { key: 'production', name: 'Production', default: true, requires_approval: true, approver_role: 'DEVELOPER' },
    { key: 'staging', name: 'Staging', default: false, requires_approval: false, approver_role: 'ADMIN' },
    { key: 'development', name: 'Development', default: false, requires_approval: true, approver_role: 'ADMIN' },
  ];

  it('reads each environment and the ones that require approval, production first', () => {
    const policies = readPolicies(answer);
    expect(policies).toEqual({
      production: { requiresApproval: true, approverRole: 'DEVELOPER' },
      staging: { requiresApproval: false, approverRole: 'ADMIN' },
      development: { requiresApproval: true, approverRole: 'ADMIN' },
    });
    expect(protectedEnvironments(policies)).toEqual(['production', 'development']);
    expect(requiresApproval(policies, 'staging')).toBe(false);
    expect(requiresApproval(policies, 'production')).toBe(true);
  });

  it('reads anything but the documented list as unread, and an unread policy protects nothing', () => {
    for (const bad of [null, {}, 'x', [{ key: 'qa', requires_approval: true }], [{ key: 'production', requires_approval: 'yes' }], [null]]) {
      expect(readPolicies(bad)).toBeNull();
    }
    expect(requiresApproval(null, 'production')).toBe(false);
    expect(protectedEnvironments(null)).toEqual([]);
    expect(requiresApproval(readPolicies(answer), null)).toBe(false);
  });
});

describe("a request's change, as text", () => {
  const RULES = {
    logical_operator: 'AND',
    groups: [{ logical_operator: 'AND', conditions: [{ attribute: 'email', operator: 'ends_with', value: '@corp.example' }] }],
  };

  it('lists only the settings sent that differ, and never shows rules or a split', () => {
    const rows = changeRows({
      changes: { is_active: true, rollout_percentage: 25, targeting_rules: RULES, split: [{ value: 'a', weight: 100 }] },
      base: { is_active: false, rollout_percentage: 25, targeting_rules: null, split: [{ value: 'b', weight: 100 }] },
    });
    expect(rows).toEqual([
      { field: 'is_active', label: 'Status', before: 'Off', after: 'On' },
      { field: 'targeting_rules', label: 'Targeting rules', before: 'None', after: 'Changed' },
      { field: 'split', label: 'Split', before: 'Set', after: 'Changed' },
    ]);
    expect(JSON.stringify(rows)).not.toContain('corp.example');
  });

  it('says a cleared rule set is none, and ignores a field it does not know', () => {
    expect(
      changeRows({
        changes: { targeting_rules: null, rollout_percentage: 60, unknown: 'x' } as never,
        base: { targeting_rules: RULES, rollout_percentage: 10 },
      }),
    ).toEqual([
      { field: 'rollout_percentage', label: 'Rollout percentage', before: '10%', after: '60%' },
      { field: 'targeting_rules', label: 'Targeting rules', before: 'Set', after: 'None' },
    ]);
    expect(changeRows({ changes: { rollout_percentage: 'lots' as never }, base: {} })).toEqual([
      { field: 'rollout_percentage', label: 'Rollout percentage', before: '—', after: '—' },
    ]);
  });
});

it('writes a time in UTC whether or not the API named the zone', () => {
  expect(formatUtc('2026-11-30T14:05:09')).toBe('2026-11-30 14:05 UTC');
  expect(formatUtc('2026-11-30T14:05:09Z')).toBe('2026-11-30 14:05 UTC');
  expect(formatUtc('2026-11-30T15:05:09+01:00')).toBe('2026-11-30 14:05 UTC');
  expect(formatUtc(null)).toBe('—');
  expect(formatUtc('not a time')).toBe('not a time');
});
