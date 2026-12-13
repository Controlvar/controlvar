/**
 * Whether the Controlvar server accepts a visual experiment's sites (#1545,
 * beta): `GET /api/v1/experiments/visual/page-origins`, with the experiment's
 * own page addresses as stored. The server reads each as its origin and
 * answers each one as sent, in order. Nothing is stored.
 */
import { apiFetch } from '@/services/api';

/** `VisualPageOrigin`: the answer for one value sent. */
export interface PageOriginAnswer {
  origin: string;
  allowed: boolean;
  reason: 'dashboard_origin' | 'not_allowed' | null;
  detail: string | null;
}

/** `VisualPageOrigins`: an answer per value, or a state of the server that answers for all of them. */
export interface PageOriginsAnswer {
  state: 'ok' | 'no_dashboard_origin' | 'every_site_allowed';
  detail: string | null;
  origins: PageOriginAnswer[];
}

/** One call for every value, in the order given. */
export function checkPageOrigins(values: string[]): Promise<PageOriginsAnswer> {
  return apiFetch<PageOriginsAnswer>('/api/v1/experiments/visual/page-origins', { query: { origin: values } });
}
