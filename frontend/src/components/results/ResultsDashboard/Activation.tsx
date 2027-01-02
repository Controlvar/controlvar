import React from 'react';
import { ActivationResult, MetricResult, SrmResult } from '@/types/results';
import { SRM_BODY, SRM_NO_MISMATCH, SrmNotice, WordedSrmNotice } from './SrmNotice';

// What the results page says for an experiment with an activation event
// (beta, #2599): how many assigned users are left out, in all and per
// variant; which users the shown sample ratio check is about; and, on each
// tab, that it counts the activated users or that it is not computed.

const count = (n: number): string => n.toLocaleString('en-US');

/** The summary card's block. */
export function ActivationSummary({ activation }: { activation: ActivationResult }) {
  const { event_name, assigned_users, activated_users, variants } = activation;
  return (
    <div className="text-sm text-slate-700" data-testid="summary-activation">
      <p className="font-medium text-slate-900" data-testid="summary-activation-counts">
        Activated users (beta): {count(activated_users)} of {count(assigned_users)} assigned
      </p>
      <p className="break-words">
        Counted from each user&apos;s first <code>{event_name}</code>.{' '}
        {count(assigned_users - activated_users)} assigned users never sent it after their assignment and are left
        out of every metric. Guardrails still count every assigned user.
      </p>
      <ul className="mt-1" data-testid="summary-activation-variants">
        {variants.map((v) => (
          <li key={v.variant_id}>
            {v.variant_name}: {count(v.assigned_users - v.activated_users)} of {count(v.assigned_users)} left out
          </li>
        ))}
      </ul>
    </div>
  );
}

/**
 * The sample ratio check of an experiment with an activation event. The API
 * checks the assigned and the activated users and answers one: the assigned
 * users' when it warns, else the activated users'.
 */
export function ActivationSrmNotice({
  srm,
  metrics,
  activation,
}: {
  srm: SrmResult | null | undefined;
  metrics: MetricResult[];
  activation: ActivationResult;
}) {
  if (srm?.population !== 'activated') return <SrmNotice srm={srm} metrics={metrics} />;
  return (
    <WordedSrmNotice
      srm={srm}
      metrics={metrics}
      wording={{
        passed: (p) => (
          <>
            Sample ratio check on the assigned and the activated users: {SRM_NO_MISMATCH} (activated users {p}).
          </>
        ),
        heading: 'Among activated users, the traffic split does not match the allocation.',
        body:
          `${SRM_BODY} With an activation event, a mismatch can also mean the change moved who sends ` +
          `${activation.event_name}.`,
        idPrefix: 'srm',
      }}
    />
  );
}

/** The note at the top of every tab but the Overview that applies the event. */
export function activationTabNote(event: string): string {
  return `This tab counts activated users only, each from their first ${event}.`;
}
/** In place of the tab and of the control that do not apply it. */
export const ACTIVATION_NO_BREAKDOWNS =
  'Breakdowns are not computed for an experiment with an activation event: they would count every assigned user, ' +
  'where the results count activated users.';
export const ACTIVATION_NO_SEGMENTS =
  'Results for a saved segment are not computed for an experiment with an activation event.';
