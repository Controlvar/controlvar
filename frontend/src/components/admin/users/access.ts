import type { UserMe } from '@/services/api';

/**
 * Who changes another account from the Edit user dialog (#2279): its name,
 * username, email, superuser flag and password go to
 * `PUT /api/v1/admin/users/{user_id}`, its role and active status to
 * `PATCH` on the same path. Both depend on `get_current_superuser`, so it is
 * the superuser flag and no role: an ADMIN who is not a superuser is refused.
 *
 * `test_dashboard_permission_table.py` reads each route's dependency and calls
 * it for every role, with and without the flag, and `permissionMatrix.test.ts`
 * holds this helper to the answer.
 */
export function canEditUsers(user: Pick<UserMe, 'is_superuser'> | null | undefined): boolean {
  return user?.is_superuser === true;
}
