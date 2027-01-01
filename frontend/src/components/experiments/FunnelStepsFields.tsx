import React, { useEffect, useRef, useState } from 'react';
import { ADD_STEP, AT_MOST_STEPS, FUNNEL_EVENT_MAX, FUNNEL_MAX_STEPS, FUNNEL_MIN_STEPS } from '@/utils/funnel';

interface FunnelStepsFieldsProps {
  steps: string[];
  onChange: (steps: string[]) => void;
  /** The group's name: "Steps, in order", with the metric's number where a form has several. */
  legend: string;
  /** Prefix of the elements' ids. */
  idBase: string;
  /** Prefix of the elements' test ids: `<prefix>-step-<n>`, n from 0. */
  testIdBase: string;
  inputClass: string;
  /** The step a refusal is about, from 0, and that refusal's element id. */
  invalid?: { step: number; describedBy: string } | null;
}

/**
 * A funnel's steps (beta, #2599): one box per step, in order. Two boxes are the
 * fewest and six the most. A step added takes focus; when one is removed, the
 * step before it does (the first step's box when the first is removed).
 */
export function FunnelStepsFields({
  steps,
  onChange,
  legend,
  idBase,
  testIdBase,
  inputClass,
  invalid = null,
}: FunnelStepsFieldsProps) {
  const inputs = useRef<Array<HTMLInputElement | null>>([]);
  const [focusStep, setFocusStep] = useState<number | null>(null);
  useEffect(() => {
    if (focusStep === null || focusStep >= steps.length) return;
    inputs.current[focusStep]?.focus();
    setFocusStep(null);
  }, [focusStep, steps.length]);

  return (
    <fieldset className="min-w-0 space-y-2" data-testid={`${testIdBase}-steps`}>
      <legend className="text-xs font-medium text-slate-700">{legend}</legend>
      <ol className="space-y-2">
        {steps.map((step, i) => {
          const refused = invalid?.step === i;
          return (
            <li key={i}>
              <label htmlFor={`${idBase}-step-${i}`} className="block text-xs font-medium text-slate-700">
                Step {i + 1} event
              </label>
              <div className="flex items-center gap-2">
                <input
                  ref={(el) => {
                    inputs.current[i] = el;
                  }}
                  id={`${idBase}-step-${i}`}
                  type="text"
                  value={step}
                  maxLength={FUNNEL_EVENT_MAX}
                  onChange={(event) => onChange(steps.map((s, at) => (at === i ? event.target.value : s)))}
                  className={`bg-white font-mono ${inputClass}`}
                  aria-invalid={refused ? true : undefined}
                  aria-describedby={refused ? invalid?.describedBy : undefined}
                  data-testid={`${testIdBase}-step-${i}`}
                />
                {steps.length > FUNNEL_MIN_STEPS && (
                  <button
                    type="button"
                    onClick={() => {
                      onChange(steps.filter((_, at) => at !== i));
                      setFocusStep(Math.max(i - 1, 0));
                    }}
                    aria-label={`Remove step ${i + 1}${step.trim() ? ` (${step.trim()})` : ''}`}
                    className="shrink-0 text-sm text-red-700 underline"
                    data-testid={`${testIdBase}-remove-step-${i}`}
                  >
                    Remove step {i + 1}
                  </button>
                )}
              </div>
            </li>
          );
        })}
      </ol>
      {steps.length < FUNNEL_MAX_STEPS ? (
        <button
          type="button"
          onClick={() => {
            onChange([...steps, '']);
            setFocusStep(steps.length);
          }}
          className="text-sm font-medium text-blue-700 underline"
          data-testid={`${testIdBase}-add-step`}
        >
          {ADD_STEP}
        </button>
      ) : (
        <p className="text-xs text-slate-600" data-testid={`${testIdBase}-most-steps`}>
          {AT_MOST_STEPS}
        </p>
      )}
    </fieldset>
  );
}
