import React from 'react';
import {
  ACTIVATION_BANDIT_LINE,
  ACTIVATION_HELP,
  ACTIVATION_LABEL,
  ACTIVATION_MAX,
  ACTIVATION_SUBLINE,
} from '@/utils/activationEvent';
import { ExperimentFormAction } from './formState';
import { wizardInputClass } from './fieldStyles';

export const ACTIVATION_FIELD_ID = 'activation-event';

/** Moves focus to the field when it refused Next or Create. */
export function focusActivationField(): void {
  document.getElementById(ACTIVATION_FIELD_ID)?.focus();
}

/**
 * The activation event (beta, #2599) in the new-experiment form, in both
 * views. A problem is shown under the field and blocks Next and Create. A
 * bandit has none: a line says so, and nothing is sent.
 */
export function ActivationEventField({
  value,
  problem,
  dispatch,
  bandit,
}: {
  value: string;
  problem: string | null;
  dispatch: React.Dispatch<ExperimentFormAction>;
  bandit: boolean;
}) {
  const id = ACTIVATION_FIELD_ID;
  if (bandit) {
    return (
      <p className="text-sm text-slate-700" data-testid="activation-event-bandit">
        {ACTIVATION_BANDIT_LINE}
      </p>
    );
  }
  return (
    <div data-testid="activation-event-field">
      <label htmlFor={id} className="block text-sm font-medium text-slate-700 mb-1">
        {ACTIVATION_LABEL}
      </label>
      <input
        id={id}
        type="text"
        value={value}
        maxLength={ACTIVATION_MAX}
        autoComplete="off"
        spellCheck={false}
        onChange={(e) => dispatch({ type: 'setActivationEvent', value: e.target.value })}
        aria-invalid={problem ? true : undefined}
        aria-describedby={problem ? `${id}-help ${id}-error` : `${id}-help`}
        className={`font-mono ${wizardInputClass} ${problem ? 'border-red-600' : ''}`}
        data-testid={id}
      />
      <div id={`${id}-help`} className="mt-1 space-y-1 text-xs text-slate-600">
        <p>{ACTIVATION_SUBLINE}</p>
        <p>{ACTIVATION_HELP}</p>
      </div>
      {problem && (
        <p id={`${id}-error`} className="text-xs text-red-700 mt-1" data-testid={`${id}-error`}>
          {problem}
        </p>
      )}
    </div>
  );
}
