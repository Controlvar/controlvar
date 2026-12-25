import type { UserMe } from '@/services/api';

/**
 * Who changes a flag's safety configuration:
 * `POST /api/v1/safety/feature-flags/{id}/config` depends on
 * `get_current_superuser`, so it is the superuser flag and no role. Reading it
 * (`GET`) takes any signed-in user. A presentation rule only: the route
 * answers 403 to anyone else.
 *
 * `test_dashboard_permission_table.py` calls the route's dependency for every
 * role, with and without the flag, and `permissionMatrix.test.ts` holds this
 * helper to the answer.
 */
export function canChangeFlagSafetyConfig(user: Pick<UserMe, 'is_superuser'> | null | undefined): boolean {
  return user?.is_superuser === true;
}

/**
 * Who rolls a flag back from its page (**Roll back to 0%**):
 * `POST /api/v1/safety/feature-flags/{id}/rollback` depends on
 * `get_current_superuser`, so it is the superuser flag and no role. A
 * presentation rule only: the route answers 403 to anyone else.
 *
 * `test_dashboard_permission_table.py` calls the route's dependency for every
 * role, with and without the flag (`flag_rollback_route`), and
 * `permissionMatrix.test.ts` holds this helper to the answer.
 */
export function canRollBackFlag(user: Pick<UserMe, 'is_superuser'> | null | undefined): boolean {
  return user?.is_superuser === true;
}
