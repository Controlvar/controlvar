/**
 * Every dashboard permission helper against the server's own table (#891,
 * check #41).
 *
 * `fixtures/permission-table.json` is generated from the backend
 * (`ROLE_PERMISSIONS`, `AUDIT_LOG_READ_ALL_ROLES`, `_require_admin`,
 * `GRANTABLE`) and pinned to it by
 * `backend/tests/unit/core/test_dashboard_permission_table.py`, so this file
 * holds the helpers to what the API decides, not to a second hand-typed copy.
 *
 * For each helper, the pair its route checks, and for every user in
 * {ADMIN, DEVELOPER, ANALYST, VIEWER, a superuser, no role} and every
 * effective map in {none, empty, each of the eleven grantable pairs alone}:
 *
 *     expected = is_superuser || role_permissions[resource][action] has role || map holds the pair
 *
 * `canAdministerEligibility`, `canOverrideBanditWeights` (#1957, from
 * `override_bandit_weights`) and `canAnalyseInteractions` (#1960) answer a
 * question no grant can change: the answer is the role's alone, whatever the
 * map holds. Runs in both profiles' Jest.
 */
import fs from 'fs';
import path from 'path';
import { canCreateRulesetKey } from '@/components/admin/api-keys/CreateApiKeyModal';
import { readsAllAuditLogs } from '@/components/admin/audit/access';
import { canChangeFlagSafetyConfig, canRollBackFlag } from '@/components/admin/safety/access';
import { canTestSchedulerWebhook, readsAllNotificationSettings } from '@/components/admin/notifications/access';
import { canEditUsers } from '@/components/admin/users/access';
import type { Role, UserMe } from '@/services/api';
import type { EffectivePermissions } from '@/utils/effectivePermissions';
import * as experimentPermissions from '@/utils/experimentPermissions';
import * as segmentPermissions from '@/utils/segmentPermissions';

interface PermissionTable {
  roles: Role[];
  role_permissions: Record<string, Record<string, Role[]>>;
  unarchive_experiment_route: { role: Role[]; superuser: Role[] };
  audit_log_read_roles: Role[];
  administer_eligibility_roles: Role[];
  override_bandit_weights_roles: Role[];
  analyse_interactions_roles: Role[];
  change_experiment_route: { role: Role[]; superuser: Role[] };
  holdout_check_route: { role: Role[]; superuser: Role[] };
  experiment_metadata_route: { role: Role[]; superuser: Role[] };
  notification_settings_route: { role: Role[]; superuser: Role[] };
  scheduler_webhook_test_route: { role: Role[]; superuser: Role[] };
  flag_safety_config_route: { role: Role[]; superuser: Role[] };
  flag_rollback_route: { role: Role[]; superuser: Role[] };
  admin_user_edit_route: { role: Role[]; superuser: Role[] };
  grantable: Array<[string, string]>;
}

const TABLE: PermissionTable = JSON.parse(
  fs.readFileSync(path.join(__dirname, '..', 'fixtures', 'permission-table.json'), 'utf8'),
);

/**
 * The table keys each describe below tests, one owner per key. Describe
 * bodies run when Jest collects the file, before any test, so the last test
 * sees every claim: a describe lost in a merge takes its claim with it, and
 * the count no longer matches the table's keys.
 */
const TESTED_KEYS: string[] = [];
function testsKeys(...keys: Array<keyof PermissionTable>): void {
  TESTED_KEYS.push(...keys);
}

interface MatrixUser {
  label: string;
  role: Role | null;
  is_superuser: boolean;
}

const USERS: MatrixUser[] = [
  ...TABLE.roles.map((role) => ({ label: role, role, is_superuser: false })),
  { label: 'superuser', role: 'VIEWER', is_superuser: true },
  { label: 'no role', role: null, is_superuser: false },
];

/** A whole `UserMe`, for the helpers that take one. */
function me(user: MatrixUser): UserMe {
  return {
    id: 'u1',
    email: 'u@example.com',
    username: 'u',
    full_name: null,
    role: user.role as Role,
    is_superuser: user.is_superuser,
    is_active: true,
    auth_provider: 'local',
  };
}

type Answer = (user: MatrixUser, effective: EffectivePermissions | undefined) => boolean;

interface HelperRow {
  name: string;
  /** The pair the helper's route checks; `null` for one no grant can give. */
  pair: [string, string] | null;
  /** The built-in roles that pass without a grant. */
  roles: Role[];
  answer: Answer;
}

const rolesFor = (resource: string, action: string): Role[] => TABLE.role_permissions[resource][action];

const HELPERS: HelperRow[] = [
  {
    name: 'canCreateExperiment',
    pair: ['experiment', 'create'],
    roles: rolesFor('experiment', 'create'),
    answer: (u, e) => experimentPermissions.canCreateExperiment(u, e),
  },
  {
    name: 'canReadEligibility',
    pair: ['experiment', 'create'],
    roles: rolesFor('experiment', 'create'),
    answer: (u, e) => experimentPermissions.canReadEligibility(u, e),
  },
  {
    name: 'canChangeExperiment',
    pair: ['experiment', 'update'],
    roles: rolesFor('experiment', 'update'),
    answer: (u, e) => experimentPermissions.canChangeExperiment(u, e),
  },
  {
    name: 'canDeleteExperiment',
    pair: ['experiment', 'delete'],
    roles: rolesFor('experiment', 'delete'),
    answer: (u, e) => experimentPermissions.canDeleteExperiment(u, e),
  },
  {
    name: 'canCreateFeatureFlags',
    pair: ['feature_flag', 'create'],
    roles: rolesFor('feature_flag', 'create'),
    answer: (u, e) => experimentPermissions.canCreateFeatureFlags(u, e),
  },
  {
    name: 'canChangeFeatureFlags',
    pair: ['feature_flag', 'update'],
    roles: rolesFor('feature_flag', 'update'),
    answer: (u, e) => experimentPermissions.canChangeFeatureFlags(u, e),
  },
  {
    name: 'canDeleteFeatureFlags',
    pair: ['feature_flag', 'delete'],
    roles: rolesFor('feature_flag', 'delete'),
    answer: (u, e) => experimentPermissions.canDeleteFeatureFlags(u, e),
  },
  {
    name: 'canCreateSegments',
    pair: ['experiment', 'create'],
    roles: rolesFor('experiment', 'create'),
    answer: (u, e) => segmentPermissions.canCreateSegments(u, e),
  },
  {
    name: 'canChangeSegments',
    pair: ['experiment', 'update'],
    roles: rolesFor('experiment', 'update'),
    answer: (u, e) => segmentPermissions.canChangeSegments(u, e),
  },
  {
    name: 'canArchiveSegments',
    pair: ['experiment', 'delete'],
    roles: rolesFor('experiment', 'delete'),
    answer: (u, e) => segmentPermissions.canArchiveSegments(u, e),
  },
  {
    name: 'readsAllAuditLogs',
    pair: ['audit_log', 'read'],
    roles: TABLE.audit_log_read_roles,
    answer: (u, e) => readsAllAuditLogs(me(u), e),
  },
  {
    // Option B: a server-side key needs only FEATURE_FLAG UPDATE.
    name: 'canCreateRulesetKey',
    pair: ['feature_flag', 'update'],
    roles: rolesFor('feature_flag', 'update'),
    answer: (u, e) => canCreateRulesetKey(me(u), e),
  },
  {
    name: 'canAdministerEligibility',
    pair: null,
    roles: TABLE.administer_eligibility_roles,
    // Takes no map: a grant can never give it.
    answer: (u) => experimentPermissions.canAdministerEligibility(u),
  },
  {
    name: 'canOverrideBanditWeights',
    pair: null,
    roles: TABLE.override_bandit_weights_roles,
    // Takes no map: PUT /api/v1/bandit/{id}/weights checks the role itself.
    answer: (u) => experimentPermissions.canOverrideBanditWeights(u),
  },
  {
    // `interactions._require_developer` names its roles: no grant gives it.
    name: 'canAnalyseInteractions',
    pair: null,
    roles: TABLE.analyse_interactions_roles,
    answer: (u) => experimentPermissions.canAnalyseInteractions(u),
  },
];

const STATES: Array<{ label: string; effective: EffectivePermissions | undefined }> = [
  { label: 'no map', effective: undefined },
  { label: 'an empty map', effective: {} },
  ...TABLE.grantable.map(([resource, action]) => ({
    label: `${resource}:${action}`,
    effective: { [resource]: [action] },
  })),
];

function expected(row: HelperRow, user: MatrixUser, effective: EffectivePermissions | undefined): boolean {
  if (user.is_superuser) return true;
  if (user.role !== null && row.roles.includes(user.role)) return true;
  if (row.pair === null) return false;
  const [resource, action] = row.pair;
  return Boolean(effective?.[resource]?.includes(action));
}

const CASES = HELPERS.flatMap((row) =>
  USERS.flatMap((user) =>
    STATES.map((state) => ({
      row,
      user,
      state,
      want: expected(row, user, state.effective),
    })),
  ),
);

describe('unarchiving an experiment (#2278)', () => {
  testsKeys('unarchive_experiment_route');

  // The table holds what POST /experiments/{id}/unarchive answered for each
  // role, with and without the superuser flag; canChangeExperiment, which
  // shows Unarchive, must give the same answer with no effective map.
  it.each(TABLE.roles)('canChangeExperiment answers as the route does for %s, with and without the flag', (role) => {
    expect(experimentPermissions.canChangeExperiment({ role, is_superuser: false }, undefined)).toBe(
      TABLE.unarchive_experiment_route.role.includes(role),
    );
    expect(experimentPermissions.canChangeExperiment({ role, is_superuser: true }, undefined)).toBe(
      TABLE.unarchive_experiment_route.superuser.includes(role),
    );
  });

  it('reads both lists from the table: a table that lost them would pass an empty loop', () => {
    expect(TABLE.unarchive_experiment_route.role).toEqual(['ADMIN', 'DEVELOPER']);
    expect(TABLE.unarchive_experiment_route.superuser).toEqual(TABLE.roles);
  });
});

describe('the table the matrix reads', () => {
  testsKeys('roles', 'grantable');

  it('holds the eleven grantable pairs and the four built-in roles', () => {
    expect(TABLE.grantable).toHaveLength(11);
    expect(TABLE.roles).toEqual(['ADMIN', 'DEVELOPER', 'ANALYST', 'VIEWER']);
  });

  it("names each helper's pair among the grantable ones, and none for the three role-only helpers", () => {
    const grantable = new Set(TABLE.grantable.map(([r, a]) => `${r}:${a}`));
    for (const row of HELPERS) {
      if (row.pair === null) continue;
      expect(grantable.has(row.pair.join(':'))).toBe(true);
    }
    expect(HELPERS.filter((row) => row.pair === null).map((row) => row.name)).toEqual([
      'canAdministerEligibility',
      'canOverrideBanditWeights',
      'canAnalyseInteractions',
    ]);
    // Read from the table, not typed here: a list that lost its key would be empty.
    expect(TABLE.analyse_interactions_roles).toEqual(['ADMIN', 'DEVELOPER', 'ANALYST']);
  });

  it('covers every exported can… helper of the two permission modules', () => {
    // A helper added to either module without a row here would never be held
    // to the server's table.
    const exported = [...Object.keys(experimentPermissions), ...Object.keys(segmentPermissions)]
      .filter((name) => name.startsWith('can'))
      .sort();
    const covered = HELPERS.map((row) => row.name).filter((name) => exported.includes(name));
    expect(exported).toHaveLength(13);
    expect(exported).toEqual(Array.from(new Set(covered)).sort());
  });
});

describe("a paused experiment's resume time (#2283)", () => {
  testsKeys('change_experiment_route');

  // PUT /experiments/{id}/schedule calls get_experiment_change_access; the
  // table holds what it answered for each role, with and without the
  // superuser flag, and canChangeExperiment (which the Schedule resume button
  // uses) must give the same answer with no effective map.
  it.each(TABLE.roles)('canChangeExperiment answers as the route does for %s, with and without the flag', (role) => {
    const plain = { role, is_superuser: false };
    const flagged = { role, is_superuser: true };
    expect(experimentPermissions.canChangeExperiment(plain, undefined)).toBe(
      TABLE.change_experiment_route.role.includes(role),
    );
    expect(experimentPermissions.canChangeExperiment(flagged, undefined)).toBe(
      TABLE.change_experiment_route.superuser.includes(role),
    );
  });

  it('reads both lists from the table: a table that lost them would pass an empty loop', () => {
    expect(TABLE.change_experiment_route.role).toEqual(['ADMIN', 'DEVELOPER']);
    expect(TABLE.change_experiment_route.superuser).toEqual(TABLE.roles);
  });
});

describe('checking one user id against the global holdout (#2276)', () => {
  testsKeys('holdout_check_route');

  // GET /holdout/check/{user_id} calls _require_developer; the table holds what
  // it answered for each role, with and without the superuser flag, and
  // canReadEligibility (which shows the check) must give the same answer with
  // no effective map.
  it.each(TABLE.roles)('canReadEligibility answers as the route does for %s, with and without the flag', (role) => {
    expect(experimentPermissions.canReadEligibility({ role, is_superuser: false }, undefined)).toBe(
      TABLE.holdout_check_route.role.includes(role),
    );
    expect(experimentPermissions.canReadEligibility({ role, is_superuser: true }, undefined)).toBe(
      TABLE.holdout_check_route.superuser.includes(role),
    );
  });

  it('reads both lists from the table: a table that lost them would pass an empty loop', () => {
    expect(TABLE.holdout_check_route.role).toEqual(['ADMIN', 'DEVELOPER']);
    expect(TABLE.holdout_check_route.superuser).toEqual(TABLE.roles);
  });
});

describe("an experiment's notes and learnings (#2274)", () => {
  testsKeys('experiment_metadata_route');

  // POST /experiments/{id}/metadata calls get_experiment_change_access; the
  // table holds what it answered for each role, with and without the
  // superuser flag, and canChangeExperiment (which shows the notes fields)
  // must give the same answer with no effective map.
  it.each(TABLE.roles)('canChangeExperiment answers as the metadata route does for %s, with and without the flag', (role) => {
    expect(experimentPermissions.canChangeExperiment({ role, is_superuser: false }, undefined)).toBe(
      TABLE.experiment_metadata_route.role.includes(role),
    );
    expect(experimentPermissions.canChangeExperiment({ role, is_superuser: true }, undefined)).toBe(
      TABLE.experiment_metadata_route.superuser.includes(role),
    );
  });

  it('reads both lists from the table: a table that lost them would pass an empty loop', () => {
    expect(TABLE.experiment_metadata_route.role).toEqual(['ADMIN', 'DEVELOPER']);
    expect(TABLE.experiment_metadata_route.superuser).toEqual(TABLE.roles);
  });
});

describe("everyone's notification settings and the scheduler's test webhook (#2277)", () => {
  testsKeys('notification_settings_route', 'scheduler_webhook_test_route');

  // The preferences and delivery-log routes check role == ADMIN and nothing
  // else; the webhook test route checks the superuser flag and nothing else.
  // The table holds what each answered for each role, with and without the
  // flag, and the two helpers must give the same answers.
  it.each(TABLE.roles)('readsAllNotificationSettings answers as the routes do for %s, with and without the flag', (role) => {
    // The helper takes no superuser flag, which is the finding: it cannot be wrong about it.
    const expectedPlain = TABLE.notification_settings_route.role.includes(role);
    const expectedFlagged = TABLE.notification_settings_route.superuser.includes(role);
    expect(readsAllNotificationSettings({ role, is_superuser: false } as UserMe)).toBe(expectedPlain);
    expect(readsAllNotificationSettings({ role, is_superuser: true } as UserMe)).toBe(expectedFlagged);
  });

  it.each(TABLE.roles)('canTestSchedulerWebhook answers as the route does for %s, with and without the flag', (role) => {
    expect(canTestSchedulerWebhook({ role, is_superuser: false } as UserMe)).toBe(
      TABLE.scheduler_webhook_test_route.role.includes(role),
    );
    expect(canTestSchedulerWebhook({ role, is_superuser: true } as UserMe)).toBe(
      TABLE.scheduler_webhook_test_route.superuser.includes(role),
    );
  });

  it('reads the lists from the table: a table that lost them would pass an empty loop', () => {
    // Measured: the VIEWER superuser is refused, and the ADMIN who is not a superuser is accepted.
    expect(TABLE.notification_settings_route).toEqual({ role: ['ADMIN'], superuser: ['ADMIN'] });
    expect(TABLE.scheduler_webhook_test_route).toEqual({ role: [], superuser: TABLE.roles });
  });
});

describe("a flag's safety configuration on its page", () => {
  testsKeys('flag_safety_config_route');

  // POST /safety/feature-flags/{id}/config depends on get_current_superuser;
  // the table holds what it answered for each role, with and without the flag.
  it.each(TABLE.roles)('canChangeFlagSafetyConfig answers as the route does for %s, with and without the flag', (role) => {
    expect(canChangeFlagSafetyConfig({ role, is_superuser: false } as UserMe)).toBe(
      TABLE.flag_safety_config_route.role.includes(role),
    );
    expect(canChangeFlagSafetyConfig({ role, is_superuser: true } as UserMe)).toBe(
      TABLE.flag_safety_config_route.superuser.includes(role),
    );
  });

  it('reads both lists from the table: a table that lost them would pass an empty loop', () => {
    expect(TABLE.flag_safety_config_route).toEqual({ role: [], superuser: TABLE.roles });
    expect(canChangeFlagSafetyConfig(null)).toBe(false);
  });
});

describe("Roll back to 0% on a flag's page", () => {
  testsKeys('flag_rollback_route');

  // POST /safety/feature-flags/{id}/rollback depends on get_current_superuser;
  // the table holds what it answered for each role, with and without the flag.
  it.each(TABLE.roles)('canRollBackFlag answers as the route does for %s, with and without the flag', (role) => {
    expect(canRollBackFlag({ role, is_superuser: false } as UserMe)).toBe(TABLE.flag_rollback_route.role.includes(role));
    expect(canRollBackFlag({ role, is_superuser: true } as UserMe)).toBe(
      TABLE.flag_rollback_route.superuser.includes(role),
    );
  });

  it('reads both lists from the table: a table that lost them would pass an empty loop', () => {
    // The flag and no role: an ADMIN or DEVELOPER who is not a superuser is refused.
    expect(TABLE.flag_rollback_route).toEqual({ role: [], superuser: TABLE.roles });
    expect(canRollBackFlag(null)).toBe(false);
    expect(canRollBackFlag(undefined)).toBe(false);
  });
});

describe("another account's details in the Edit user dialog (#2279)", () => {
  testsKeys('admin_user_edit_route');

  // PUT and PATCH /admin/users/{id} depend on get_current_superuser; the table
  // holds what that answered for each role, with and without the flag, and
  // canEditUsers (which offers the account details) must give the same answer.
  it.each(TABLE.roles)('canEditUsers answers as the routes do for %s, with and without the flag', (role) => {
    expect(canEditUsers({ role, is_superuser: false } as UserMe)).toBe(TABLE.admin_user_edit_route.role.includes(role));
    expect(canEditUsers({ role, is_superuser: true } as UserMe)).toBe(
      TABLE.admin_user_edit_route.superuser.includes(role),
    );
  });

  it('reads both lists from the table: a table that lost them would pass an empty loop', () => {
    // The flag and no role: an ADMIN who is not a superuser is refused.
    expect(TABLE.admin_user_edit_route).toEqual({ role: [], superuser: TABLE.roles });
    expect(canEditUsers(null)).toBe(false);
  });
});

describe('every helper x user x effective map (#891, check #41)', () => {
  testsKeys(
    'role_permissions',
    'audit_log_read_roles',
    'administer_eligibility_roles',
    'override_bandit_weights_roles',
    'analyse_interactions_roles',
  );

  it('evaluates exactly 15 helpers x 6 users x 13 maps = 1170 cases', () => {
    expect(HELPERS).toHaveLength(15);
    expect(USERS).toHaveLength(6);
    expect(STATES).toHaveLength(13);
    expect(CASES).toHaveLength(1170);
  });

  it('answers as the server decides, in every case', () => {
    const wrong = CASES.filter(({ row, user, state, want }) => row.answer(user, state.effective) !== want).map(
      ({ row, user, state, want }) => `${row.name}(${user.label}, ${state.label}): expected ${want}`,
    );
    expect(wrong).toEqual([]);
  });

  it('a grant admits a user the role refuses, and only its own pair does (positive control)', () => {
    const viewer = USERS.find((u) => u.label === 'VIEWER') as MatrixUser;
    expect(experimentPermissions.canCreateExperiment(viewer, undefined)).toBe(false);
    expect(experimentPermissions.canCreateExperiment(viewer, { experiment: ['create'] })).toBe(true);
    expect(experimentPermissions.canCreateExperiment(viewer, { experiment: ['update'] })).toBe(false);
    expect(experimentPermissions.canCreateExperiment(viewer, { feature_flag: ['create'] })).toBe(false);
    expect(readsAllAuditLogs(me(viewer), { audit_log: ['read'] })).toBe(true);
    expect(experimentPermissions.canAdministerEligibility(viewer)).toBe(false);
    expect(experimentPermissions.canOverrideBanditWeights(viewer)).toBe(false);
    expect(experimentPermissions.canAnalyseInteractions(viewer)).toBe(false);
  });

  it('a map that is not a map of lists admits nothing', () => {
    const viewer = USERS.find((u) => u.label === 'VIEWER') as MatrixUser;
    const odd = { experiment: 'create' } as unknown as EffectivePermissions;
    expect(experimentPermissions.canCreateExperiment(viewer, odd)).toBe(false);
    const inherited = Object.create({ experiment: ['create'] }) as EffectivePermissions;
    expect(experimentPermissions.canCreateExperiment(viewer, inherited)).toBe(false);
  });
});

describe('every key of the table is tested above', () => {
  it('each key of permission-table.json is claimed by exactly one describe', () => {
    // A new key needs a describe that tests it, and a describe dropped in a
    // merge drops its keys, so the two lists differ.
    const keys = Object.keys(TABLE).filter((key) => key !== '_generated_by');
    expect(TESTED_KEYS).toHaveLength(keys.length);
    expect([...TESTED_KEYS].sort()).toEqual(keys.sort());
  });
});
