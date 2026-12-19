import { isApiError } from '@/services/api';
import type { Experiment } from '@/types/experiments';
import { demoRefusalMessage } from '@/utils/demoMode';

/** What the page says when Unarchive is not offered, and when the API refuses it (#2278). */
export const UNARCHIVE_REFUSED =
  'Only an experiment with a start date and a past end date can be unarchived. Clone it to run it again.';

/** The page's own sentence for each refusal of `POST /experiments/{id}/unarchive`. */
export const UNARCHIVE_ERROR_COPY = {
  notArchived: 'This experiment is no longer archived. Reload the page to see its status.',
  403: 'Unarchiving an experiment needs permission to change experiments, which the ADMIN and DEVELOPER roles have.',
  404: 'This experiment no longer exists.',
  fallback: 'Could not unarchive the experiment. Try again.',
} as const;

/**
 * Whether Unarchive is offered: the experiment is archived and has both a
 * start date and an end date. The API also asks that the end date has passed;
 * the page does not read the browser's clock for that. Archiving a running or
 * paused experiment sets its end date to that moment, so what is offered and
 * refused (400) is a draft archived with an end date still ahead, or an
 * experiment an earlier version archived while it ran, before its end date.
 */
export function offersUnarchive(experiment: Pick<Experiment, 'status' | 'start_date' | 'end_date'>): boolean {
  return experiment.status === 'archived' && Boolean(experiment.start_date) && Boolean(experiment.end_date);
}

/**
 * The page's own sentence for a refused unarchive, never the server's text. A
 * time-out shows the dashboard's own time-out sentence, and the read-only
 * demo's refusal its own sentence.
 */
export function unarchiveErrorMessage(err: unknown): string {
  if (!isApiError(err)) return UNARCHIVE_ERROR_COPY.fallback;
  if (err.timedOut) return err.message;
  const demo = demoRefusalMessage(err);
  if (demo) return demo;
  if (err.status === 400) {
    return err.detail === 'Experiment is not archived' ? UNARCHIVE_ERROR_COPY.notArchived : UNARCHIVE_REFUSED;
  }
  if (err.status === 403) return UNARCHIVE_ERROR_COPY[403];
  if (err.status === 404) return UNARCHIVE_ERROR_COPY[404];
  return UNARCHIVE_ERROR_COPY.fallback;
}
