import { apiFetch } from '@/services/api';
import { HoldoutChanges, HoldoutCheck, HoldoutCreate, HoldoutDetail, HoldoutList, HoldoutResults } from '@/types/eligibility';

/**
 * The global-holdout page's calls (#1455), `/api/v1/holdout`.
 *
 * `/all`, `POST` and `PUT` are `_require_admin`: an ADMIN or a superuser. The
 * active holdout (`GET /api/v1/holdout`, `EligibilityService.activeHoldout`)
 * needs DEVELOPER or above; the results (beta) any role that reads experiment
 * results. A name another holdout has, or an activation that races another,
 * answers 409; a new percentage on a holdout that has been active, or
 * activating one that has ended, answers 422.
 */
const BASE = '/api/v1/holdout';

/** The page size `listAll` reads `/holdout/all` in. */
export const HOLDOUT_LIST_PAGE = 100;

/** The most pages `listAll` reads, so a server that never answers a short page still ends the read. */
const HOLDOUT_LIST_MAX_PAGES = 10000;

export const HoldoutsService = {
  /**
   * `GET /api/v1/holdout/all`: every holdout, active and ended (ADMIN). The
   * route answers one page (100 when no `limit` is sent), so the list is read
   * in pages of {@link HOLDOUT_LIST_PAGE}, one after another, stopping at the
   * first page shorter than that. `total` is the last page's.
   *
   * A page that fails fails the read: the promise rejects with that page's
   * error, and the holdouts of the pages before it are dropped, never
   * returned as if they were the whole list.
   */
  async listAll(): Promise<HoldoutList> {
    const items: HoldoutList['items'] = [];
    for (let page = 0; ; page += 1) {
      const res = await apiFetch<HoldoutList>(`${BASE}/all`, {
        query: { skip: page * HOLDOUT_LIST_PAGE, limit: HOLDOUT_LIST_PAGE },
      });
      const got = Array.isArray(res?.items) ? res.items : [];
      items.push(...got);
      if (got.length < HOLDOUT_LIST_PAGE || page + 1 >= HOLDOUT_LIST_MAX_PAGES) {
        return { ...res, items };
      }
    }
  },

  /**
   * `GET /api/v1/holdout/check/{user_id}` (#2276): whether one user id falls in
   * the active holdout. The id goes in the path as typed, percent-encoded; a
   * `/` in it never matches the route, so the caller refuses one first.
   */
  async check(userId: string): Promise<HoldoutCheck> {
    return apiFetch<HoldoutCheck>(`${BASE}/check/${encodeURIComponent(userId)}`);
  },

  /** `POST /api/v1/holdout`. With `is_active: true` it ends the active one. */
  async create(body: HoldoutCreate): Promise<HoldoutDetail> {
    return apiFetch<HoldoutDetail>(BASE, { method: 'POST', json: body });
  },

  /** `PUT /api/v1/holdout/{holdout_id}` with the changed fields only; `is_active` activates or ends it. */
  async update(holdoutId: string, changes: HoldoutChanges): Promise<HoldoutDetail> {
    return apiFetch<HoldoutDetail>(`${BASE}/${holdoutId}`, { method: 'PUT', json: changes });
  },

  /** `GET /api/v1/holdout/{holdout_id}/results?metric=` (beta): one event name, matched exactly. */
  async results(holdoutId: string, metric: string): Promise<HoldoutResults> {
    return apiFetch<HoldoutResults>(`${BASE}/${holdoutId}/results`, { query: { metric } });
  },
};
