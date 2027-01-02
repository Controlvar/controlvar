import { funnelSteps } from '@/utils/funnel';

/**
 * An experiment's activation event (beta, #2599): its results count only the
 * assigned users who sent it, each from their first one. The words, and the
 * checks the forms make; the API makes them again.
 */

export const ACTIVATION_MAX = 100;
export const ACTIVATION_LABEL = 'Activation event (optional, beta)';
export const ACTIVATION_SUBLINE =
  'Results count only the assigned users who sent this event, each from their first one after assignment. ' +
  'Leave it empty to count every assigned user. Guardrails always count every assigned user.';
export const ACTIVATION_HELP =
  'Pick an event users send before they can see the change, such as opening the page it is on. If the change ' +
  'makes users more or less likely to send it, the comparison is no longer fair, and the sample-ratio check on ' +
  'activated users can fail.';
export const ACTIVATION_BANDIT_LINE =
  'A bandit has no activation event: its weights learn from every assigned user.';

/** Said when an answer does not carry the event sent. */
export const ACTIVATION_NOT_SAVED =
  "The activation event was not saved: the server's answer did not carry the one sent. Reload the page to see " +
  'what is stored.';
export const ACTIVATION_NOT_SAVED_CREATE =
  "It was created, but its activation event was not saved: the server's answer did not carry the one sent. " +
  'Open it from its list to see what is stored.';

/** What the check reads of a metric, from a form or from an answer. */
export interface MetricEventsOf {
  name: string;
  event_name: string;
  definition?: unknown;
}

/** The events a metric counts: its own, a ratio's two, or a funnel's steps. */
function eventsOf(metric: MetricEventsOf): string[] {
  const steps = funnelSteps(metric.definition);
  if (steps) return steps;
  const sides = (metric.definition ?? {}) as Record<string, { event_name?: unknown } | undefined>;
  const named = [sides.numerator?.event_name, sides.denominator?.event_name].filter(
    (name): name is string => typeof name === 'string',
  );
  return named.length > 0 ? named : [metric.event_name];
}

/** Why the typed event cannot be the activation event, or null. Empty is none. */
export function activationProblem(typed: string, metrics: MetricEventsOf[]): string | null {
  const event = typed.trim();
  if (event === '') return null;
  if (event.length > ACTIVATION_MAX) return `Use ${ACTIVATION_MAX} characters or fewer.`;
  const metric = metrics.find((m) => eventsOf(m).some((name) => name.trim() === event));
  return metric
    ? `The metric "${metric.name.trim() || 'Unnamed metric'}" counts this event. Use an event no metric counts.`
    : null;
}

/** "Counted from `cart_view`", as the Review step and the draft's page say it. */
export function countedFrom(event: string): string {
  return `Counted from each user's first ${event}.`;
}
export const COUNTED_EVERYONE = 'None: every assigned user is counted.';
