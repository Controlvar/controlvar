import React from 'react';
import { GuardrailCheckView, stateWords } from '@/utils/guardrails';
import { parseApiTimestamp } from '@/utils/apiTimestamp';

/** Each state's label colours; the label's words carry the state, the colour only repeats it. */
const STATE_CLASSES: Record<string, string> = {
  not_measured: 'bg-slate-100 text-slate-800',
  no_breach: 'bg-green-100 text-green-800',
  breached: 'bg-red-100 text-red-800',
};

/** A time as the page shows its other dates. */
export function shownTime(value: string): string {
  const d = parseApiTimestamp(value);
  return Number.isNaN(d.getTime()) ? value : d.toLocaleString();
}

interface GuardrailStateProps {
  /** The guardrail as the API answers it. */
  guardrail: GuardrailCheckView & { checked_at: string | null };
  /** Its name, for the group's label. */
  name: string;
  /** The event it reads, for the no-recent-events sentence. */
  eventName: string;
  subject: 'experiment' | 'schedule';
  /** Whether the experiment or schedule is active (the first check is then within 15 minutes). */
  active: boolean;
  /** Lines below the state: the mean metric's groups, what an act did. */
  children?: React.ReactNode;
}

/**
 * A guardrail's last check (beta, #2218), as the experiment page and the flag
 * page's schedule view show it: the state in words, its sentence, and when it
 * was checked. A labelled group, not an alert, and no live region: it is read
 * when reached, never announced on load.
 */
export function GuardrailState({ guardrail, name, eventName, subject, active, children }: GuardrailStateProps) {
  const words = stateWords(guardrail, { subject, active, eventName });
  return (
    <div
      role="group"
      aria-label={`Guardrail of ${name}: last check`}
      className="mt-1 space-y-0.5 text-xs text-slate-700"
      data-testid="guardrail-state"
      data-state={words.state ?? 'unknown'}
    >
      <p>
        <span
          className={`inline-flex items-center px-1.5 py-0.5 rounded font-medium ${
            STATE_CLASSES[words.state ?? ''] ?? 'bg-slate-100 text-slate-800'
          }`}
          data-testid="guardrail-state-label"
        >
          {words.label}
        </span>
        {words.sentence ? (
          <span data-testid="guardrail-state-sentence">: {words.sentence}</span>
        ) : (
          <span>.</span>
        )}
      </p>
      {children}
      <p className="text-slate-600" data-testid="guardrail-checked">
        {guardrail.checked_at ? `Checked ${shownTime(guardrail.checked_at)}` : 'Not checked yet'}
      </p>
    </div>
  );
}
