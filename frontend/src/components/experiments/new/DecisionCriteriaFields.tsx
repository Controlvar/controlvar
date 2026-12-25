import React from 'react';
import {
  BANDIT_CRITERIA_LINE,
  CRITERIA_LEGEND,
  CRITERIA_SUBLINE,
  criteriaProblems,
  CriteriaFormState,
  DAYS_HELP,
  DAYS_LABEL,
  GUARDRAILS_HELP,
  GUARDRAILS_TERM,
  NO_GUARDRAILS,
  TARGET_HELP,
  TARGET_LABEL,
  TARGET_RELATIVE_EXAMPLE,
} from '@/components/experiments/decisionCriteria';
import { metricGuardrailForm, metricGuardrailLine, metricGuardrailSettings } from '@/utils/guardrails';
import { ExperimentFormAction, MetricFormData } from './formState';
import { wizardInputClass } from './fieldStyles';

/** Each field's element id (and test id); its help and error add `-help` and `-error`. */
export const DECISION_CRITERIA_FIELD_IDS = {
  targetText: 'decision-target',
  daysText: 'decision-min-days',
} as const;

export type DecisionCriteriaField = keyof typeof DECISION_CRITERIA_FIELD_IDS;

/**
 * Moves focus to a decision criteria field that refused Next or Create: the
 * target's when it has a problem, else the days'. The single-page form keeps
 * the fields in a section of their own, always open.
 */
export function focusDecisionCriteriaField(form: CriteriaFormState): void {
  const problems = criteriaProblems(form, false);
  const field: DecisionCriteriaField = problems.target ? 'targetText' : 'daysText';
  const element = document.getElementById(DECISION_CRITERIA_FIELD_IDS[field]);
  const section = element?.closest('details');
  if (section && !section.open) section.open = true;
  element?.focus();
}

/** A metric's guardrail as the form will send it, or null. */
function guardrailOf(metric: MetricFormData) {
  return metricGuardrailForm(metric).on ? metricGuardrailSettings({ ...metric, guardrail_on: true }) : null;
}

interface DecisionCriteriaFieldsProps {
  value: CriteriaFormState;
  dispatch: React.Dispatch<ExperimentFormAction>;
  /** The form's metrics: their guardrails are listed here, read-only. */
  metrics: MetricFormData[];
  /** A bandit has no criteria: a line says so, and nothing is sent. */
  bandit: boolean;
}

/**
 * Decision criteria (beta, #2598) in the new-experiment form: the smallest
 * lift worth shipping (empty by default: no target), the minimum runtime in
 * days (7 by default), and the guardrails set on the metrics, listed
 * read-only. Guided setup shows it on its Estimate step after the analysis
 * settings, outside their fieldset (video 9 frames that fieldset's children);
 * the single-page form in a section of its own. A value is checked as it is
 * typed; a problem is shown under its field and blocks Next and Create.
 */
export function DecisionCriteriaFields({ value, dispatch, metrics, bandit }: DecisionCriteriaFieldsProps) {
  const problems = criteriaProblems(value, false);
  const guardrails = metrics
    .map((metric) => ({ name: metric.name.trim() || 'Unnamed metric', guardrail: guardrailOf(metric) }))
    .filter((row) => row.guardrail !== null);
  const ids = DECISION_CRITERIA_FIELD_IDS;

  return (
    <fieldset className="space-y-4" data-testid="decision-criteria">
      <legend className="text-base font-semibold text-slate-900">{CRITERIA_LEGEND}</legend>
      {bandit ? (
        <p className="text-sm text-slate-700" data-testid="decision-criteria-bandit">
          {BANDIT_CRITERIA_LINE}
        </p>
      ) : (
        <>
          <p className="text-sm text-slate-600" data-testid="decision-criteria-subline">
            {CRITERIA_SUBLINE}
          </p>
          <div className="grid gap-4 sm:grid-cols-2">
            <CriteriaNumber
              id={ids.targetText}
              label={TARGET_LABEL}
              help={`${TARGET_HELP} ${TARGET_RELATIVE_EXAMPLE}`}
              value={value.targetText}
              problem={problems.target}
              decimal
              onChange={(text) => dispatch({ type: 'setDecisionCriteriaField', field: 'targetText', value: text })}
            />
            <CriteriaNumber
              id={ids.daysText}
              label={DAYS_LABEL}
              help={DAYS_HELP}
              value={value.daysText}
              problem={problems.days}
              decimal={false}
              onChange={(text) => dispatch({ type: 'setDecisionCriteriaField', field: 'daysText', value: text })}
            />
          </div>
          <div data-testid="decision-criteria-guardrails">
            <p className="text-sm font-medium text-slate-700">{GUARDRAILS_TERM}</p>
            <p className="text-xs text-slate-600 mt-1">{GUARDRAILS_HELP}</p>
            {guardrails.length === 0 ? (
              <p className="text-sm text-slate-700 mt-1">{NO_GUARDRAILS}</p>
            ) : (
              <ul className="mt-1 list-disc pl-5 text-sm text-slate-700">
                {guardrails.map((row, index) => (
                  <li key={index}>
                    {row.name}: {row.guardrail ? metricGuardrailLine(row.guardrail) : ''}
                  </li>
                ))}
              </ul>
            )}
          </div>
        </>
      )}
    </fieldset>
  );
}

function CriteriaNumber({
  id,
  label,
  help,
  value,
  problem,
  decimal,
  onChange,
}: {
  id: string;
  label: string;
  help: string;
  value: string;
  problem: string | null;
  decimal: boolean;
  onChange: (text: string) => void;
}) {
  return (
    <div>
      <label htmlFor={id} className="block text-sm font-medium text-slate-700 mb-1">
        {label}
      </label>
      <input
        id={id}
        type="number"
        step={decimal ? 'any' : '1'}
        inputMode={decimal ? 'decimal' : 'numeric'}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        aria-invalid={problem ? true : undefined}
        aria-describedby={problem ? `${id}-help ${id}-error` : `${id}-help`}
        className={`${wizardInputClass} ${problem ? 'border-red-600' : ''}`}
        data-testid={id}
      />
      <p id={`${id}-help`} className="text-xs text-slate-600 mt-1">
        {help}
      </p>
      {problem && (
        // No alert role, as the other fields of the form: a value checked on each keystroke is not
        // announced; the input's description carries it, and a refused Next or Create says it again.
        <p id={`${id}-error`} className="text-xs text-red-700 mt-1" data-testid={`${id}-error`}>
          {problem}
        </p>
      )}
    </div>
  );
}
