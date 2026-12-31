import React from 'react';
import Link from 'next/link';
import { TargetingRuleBuilder } from '@/components/targeting';
import {
  decisionCriteriaOf,
  ExperimentFormAction,
  ExperimentFormState,
  metricFieldProblem,
  sequentialConfigOf,
  varianceReductionOf,
  activationEventProblem,
} from './formState';
import { ActivationEventField } from './ActivationEventField';
import { DecisionCriteriaFields } from './DecisionCriteriaFields';
import { BasicInfoFields } from './BasicInfoFields';
import { BANDIT_ALLOCATION_LINE, ExperimentTypeField } from './ExperimentTypeField';
import { VariantsEditor } from './VariantsEditor';
import { MetricsEditor } from './MetricsEditor';
import { CreateError, footMessage } from './createErrors';
import { TargetingProblems } from './TargetingProblems';
import { BalanceUnavailable, BalanceWithinFields, splitProblemShown } from './BalanceWithinFields';
import { BALANCE_BANDIT_LINE, BALANCE_SPLIT_URL_LINE } from './balanceWithin';
import { SplitUrlFields } from './SplitUrlFields';
import { AnalysisSettingsFields, VarianceReductionFields } from './AnalysisSettingsFields';
import { createVarianceReductionClause } from '@/components/experiments/varianceReduction';
import { correctionName, formatConfidence } from '@/components/results/shared/analysisSettings';
import { formatEffect, plannedEffectFraction, plannedEffectProblem } from './estimate';

/**
 * The minimum detectable effect typed in guided setup, as this form shows it:
 * read-only, because only guided setup asks for it. Nothing when none was typed.
 */
function PlannedEffectLine({ plannedEffectPct }: { plannedEffectPct: string }) {
  if (plannedEffectPct.trim() === '') return null;
  const fraction = plannedEffectFraction(plannedEffectPct);
  return (
    <p className="text-sm text-slate-700" data-testid="advanced-planned-effect">
      {fraction !== undefined
        ? `Minimum detectable effect: ${formatEffect(fraction)} (from guided setup; saved)`
        : `The minimum detectable effect typed in guided setup is not saved: ${plannedEffectProblem(
            plannedEffectPct,
          )} Change it there, or leave it blank.`}
    </p>
  );
}

/** The refusal's element, which a refused conversion window box is described by. */
const FORM_ERROR_ID = 'new-experiment-error';

interface AdvancedFormProps {
  state: ExperimentFormState;
  dispatch: React.Dispatch<ExperimentFormAction>;
  error: CreateError | null;
  isSubmitting: boolean;
  onSubmit: (e: React.FormEvent) => void;
  /** Changed each time a create was refused before sending; see `VariantsEditor`. */
  revealProblems?: number;
  /** Changed each time a create was refused for an Advanced Bayesian or sequential setting; see `AnalysisSettingsFields`. */
  revealBayesianProblems?: number;
  /** True when the API lists the split_url module: the type list then offers Split URL (#1961). */
  splitUrl?: boolean;
}

/** Every field of a new experiment on one page, submitted with one button. */
export function AdvancedForm({
  state,
  dispatch,
  error,
  isSubmitting,
  onSubmit,
  revealProblems = 0,
  revealBayesianProblems = 0,
  splitUrl = false,
}: AdvancedFormProps) {
  // The key field is on this page: take the user straight to it.
  // A targeting problem is shown at the rules; anything else the error says goes here.
  const foot = footMessage(error);
  // The metric field (a window box, a guardrail's) the refusal below is about, while it is shown.
  const fieldProblem = metricFieldProblem(state);
  const windowInvalid =
    fieldProblem && foot && error?.message === fieldProblem.message
      ? { index: fieldProblem.index, field: fieldProblem.field }
      : null;
  // CUPED or winsorization in the summary (#2281); nothing under None.
  const varianceClause = createVarianceReductionClause(varianceReductionOf(state));

  const focusKey = () => {
    const key = document.getElementById('experiment-key');
    if (key instanceof HTMLInputElement) {
      key.focus();
      key.select();
    }
  };

  return (
    <form onSubmit={onSubmit} className="space-y-6" data-testid="new-experiment-form" noValidate>
      {/* Basic info */}
      <section className="bg-white rounded-lg border border-slate-200 p-6 space-y-4">
        <h2 className="text-base font-semibold text-slate-800">Basic Information</h2>
        <BasicInfoFields state={state} dispatch={dispatch} />
        <ExperimentTypeField
          value={state.type}
          optimizationType={state.optimizationType}
          dispatch={dispatch}
          splitUrl={splitUrl}
        />
      </section>

      {/* Variants. A bandit or a split URL experiment cannot balance its split (#1956, #1961): the line says why, and nothing is sent. */}
      <section className="bg-white rounded-lg border border-slate-200 p-6 space-y-4">
        <VariantsEditor
          variants={state.variants}
          dispatch={dispatch}
          revealProblems={revealProblems}
          splitProblem={splitProblemShown(state, error?.balance)}
        />
        {state.type === 'split_url' && <SplitUrlFields variants={state.variants} dispatch={dispatch} />}
        {state.type === 'bandit' ? (
          <>
            <p className="text-sm text-slate-700" data-testid="bandit-allocation-line">
              {BANDIT_ALLOCATION_LINE}
            </p>
            <BalanceUnavailable line={BALANCE_BANDIT_LINE} />
          </>
        ) : state.type === 'split_url' ? (
          <BalanceUnavailable line={BALANCE_SPLIT_URL_LINE} />
        ) : (
          <BalanceWithinFields balance={state.balance} dispatch={dispatch} issue={error?.balance ?? null} />
        )}
      </section>

      {/* Metrics */}
      <section className="bg-white rounded-lg border border-slate-200 p-6 space-y-4" data-testid="metrics-section">
        <MetricsEditor
          metrics={state.metrics}
          dispatch={dispatch}
          invalid={windowInvalid}
          invalidDescribedBy={FORM_ERROR_ID}
          bandit={state.type === 'bandit'}
        />
        <PlannedEffectLine plannedEffectPct={state.plannedEffectPct} />
      </section>

      {/* Analysis settings: collapsed, with the current values in the summary,
          so nothing hidden changes how the results are judged. Not called
          "Advanced": this whole page is the advanced form. */}
      <details className="bg-white rounded-lg border border-slate-200 p-6" data-testid="analysis-settings-details">
        <summary className="cursor-pointer text-base font-semibold text-slate-800" data-testid="analysis-settings-summary">
          Analysis settings: {formatConfidence(state.confidenceLevel)} confidence,{' '}
          {state.correctionMethod === 'none'
            ? 'no correction'
            : `${correctionName(state.correctionMethod)} correction`}
          {state.bayesianEnabled && ', Bayesian analysis on'}
          {state.sequentialEnabled && ', Sequential testing (beta) on'}
          {varianceClause && `, ${varianceClause}`}
        </summary>
        <div className="mt-4">
          <AnalysisSettingsFields
            confidenceLevel={state.confidenceLevel}
            correctionMethod={state.correctionMethod}
            dispatch={dispatch}
            variantCount={state.variants.length}
            bayesianEnabled={state.bayesianEnabled}
            bayesianConfig={state.bayesianConfig}
            sequentialEnabled={state.sequentialEnabled}
            sequentialConfig={sequentialConfigOf(state)}
            revealProblems={revealBayesianProblems}
          />
          <div className="mt-4">
            <VarianceReductionFields value={varianceReductionOf(state)} dispatch={dispatch} />
          </div>
        </div>
      </details>

      {/* Decision criteria (#2598): sent with every create but a bandit's, so never collapsed. */}
      <section className="bg-white rounded-lg border border-slate-200 p-6" data-testid="decision-criteria-section">
        <DecisionCriteriaFields
          value={decisionCriteriaOf(state)}
          dispatch={dispatch}
          metrics={state.metrics}
          bandit={state.type === 'bandit'}
        />
      </section>

      <section className="bg-white rounded-lg border border-slate-200 p-6" data-testid="activation-section">
        <ActivationEventField
          value={state.activationEvent ?? ''}
          problem={activationEventProblem(state)}
          dispatch={dispatch}
          bandit={state.type === 'bandit'}
        />
      </section>

      {/* Targeting Rules */}
      <section className="bg-white rounded-lg border border-slate-200 p-6 space-y-4" data-testid="targeting-section">
        <TargetingRuleBuilder value={state.rules} onChange={(rules) => dispatch({ type: 'setRules', rules })} />
        <TargetingProblems error={error} />
      </section>

      {/* Error message (a targeting problem is shown at the rules; the rest here) */}
      {error && foot && (
        <div
          id={FORM_ERROR_ID}
          role="alert"
          className="rounded-lg bg-red-50 border border-red-200 p-3 text-sm text-red-700"
          data-testid="form-error"
        >
          {foot}
          {error.editDetails && (
            <>
              {' '}
              <button
                type="button"
                onClick={focusKey}
                className="font-medium underline hover:text-red-900 focus:outline-none focus:ring-2 focus:ring-blue-600 rounded"
                data-testid="form-error-edit-details"
              >
                Edit details
              </button>
            </>
          )}
        </div>
      )}

      {/* Submit */}
      <div className="flex gap-3 justify-end">
        <Link
          href="/experiments"
          className="px-4 py-2 rounded-lg border border-slate-300 text-sm font-medium text-slate-600 hover:bg-slate-50 transition-colors"
        >
          Cancel
        </Link>
        <button
          type="submit"
          disabled={isSubmitting}
          className="px-6 py-2 rounded-lg bg-blue-600 text-white text-sm font-medium hover:bg-blue-700 disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
          data-testid="submit-experiment"
        >
          {isSubmitting ? 'Creating...' : 'Create Experiment'}
        </button>
      </div>
    </form>
  );
}
