/**
 * Funnel metrics (beta, #2599) as the dashboard's forms and pages hold them: a
 * funnel is 2 to 6 events, in order, and a user counts at a step when they sent
 * its event after every step before it. The metric's own value is its last
 * step's.
 */
import { FunnelDefinition } from '@/types/experiments';

/** The API's bounds (`FunnelDefinition.steps`). */
export const FUNNEL_MIN_STEPS = 2;
export const FUNNEL_MAX_STEPS = 6;
export const FUNNEL_EVENT_MAX = 100;

export const ADD_STEP = '+ Add step';
export const AT_MOST_STEPS = `A funnel takes at most ${FUNNEL_MAX_STEPS} steps.`;
export const STEPS_LEGEND = 'Steps, in order';

/** The API refuses a guardrail on a funnel. */
export const FUNNEL_NO_GUARDRAIL = 'A funnel metric cannot have a guardrail for now.';
/** The API refuses a funnel as a bandit's lead metric. */
export const BANDIT_NO_FUNNEL_LEAD =
  "A bandit's primary metric cannot be a funnel: make another metric primary.";
/** The sequential analysis does not take a funnel, so the decision would wait for ever. */
export const SEQUENTIAL_NO_FUNNEL =
  'Sequential testing cannot analyse a funnel: turn it off, or make another metric primary.';

/** Said when an answer does not carry the steps sent. */
export const FUNNEL_NOT_SAVED =
  "The funnel's steps were not saved: the server's answer did not carry the ones sent. Reload the page to " +
  'see what is stored.';
export const FUNNEL_NOT_SAVED_CREATE =
  "It was created, but the funnel's steps were not saved: the server's answer did not carry the ones sent. " +
  'Open it from its list to see what is stored.';

/** The steps of a stored definition, or null when it is not a funnel's. */
export function funnelSteps(definition: unknown): string[] | null {
  if (!definition || typeof definition !== 'object') return null;
  const { steps } = definition as { steps?: unknown };
  return Array.isArray(steps) && steps.every((step) => typeof step === 'string') ? (steps as string[]) : null;
}

/** The step boxes to show: the ones held, else two, the first holding the event already typed. */
export function stepsShown(steps: string[] | undefined, eventName: string): string[] {
  return steps ?? [eventName, ''];
}

/** The definition the typed steps make. Event names are trimmed, as a metric's own is. */
export function definitionOf(steps: string[]): FunnelDefinition {
  return { steps: steps.map((step) => step.trim()) };
}

/** The first thing the API would refuse in the steps: the step's index and why, or null. */
export function stepsProblem(steps: string[]): { step: number; message: string } | null {
  if (steps.length < FUNNEL_MIN_STEPS || steps.length > FUNNEL_MAX_STEPS) {
    return { step: 0, message: `a funnel takes ${FUNNEL_MIN_STEPS} to ${FUNNEL_MAX_STEPS} steps.` };
  }
  const typed = definitionOf(steps).steps;
  const blank = typed.indexOf('');
  if (blank >= 0) return { step: blank, message: `step ${blank + 1} needs an event name.` };
  const long = typed.findIndex((step) => step.length > FUNNEL_EVENT_MAX);
  if (long >= 0) {
    return { step: long, message: `step ${long + 1}'s event name is over ${FUNNEL_EVENT_MAX} characters.` };
  }
  const repeat = typed.findIndex((step, i) => i > 0 && step === typed[i - 1]);
  if (repeat >= 0) {
    return { step: repeat, message: `steps ${repeat} and ${repeat + 1} have the same event name.` };
  }
  return null;
}

/** Whether an answer's definition carries exactly the steps sent. */
export function carriesSteps(sent: FunnelDefinition, answered: unknown): boolean {
  const steps = funnelSteps(answered);
  return steps !== null && steps.length === sent.steps.length && steps.every((step, i) => step === sent.steps[i]);
}

/** Whether an answer's metrics carry the steps of every funnel sent, matched by name. */
export function carriesFunnels(
  sent: ReadonlyArray<{ name: string; definition?: unknown }>,
  answered: ReadonlyArray<{ name: string; definition?: unknown }> | undefined,
): boolean {
  return sent.every((metric) => {
    const steps = funnelSteps(metric.definition);
    if (steps === null) return true;
    const same = answered?.find((other) => other.name === metric.name);
    return same !== undefined && carriesSteps({ steps }, same.definition);
  });
}

/** "Funnel: 4 steps", or null when the definition is not a funnel's. */
export function funnelLabel(definition: unknown): string | null {
  const steps = funnelSteps(definition);
  return steps === null ? null : `Funnel: ${steps.length} steps`;
}

/** "checkout, then payment, then purchase". */
export function stepsLine(steps: string[]): string {
  return steps.join(', then ');
}
