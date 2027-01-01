import React, { useState } from 'react';
import { isApiError } from '@/services/api';
import { ExperimentsService } from '@/services/experiments';
import { Experiment, ExperimentMetric, isKnownMetricType } from '@/types/experiments';
import { demoRefusalMessage } from '@/utils/demoMode';
import { isMeanMetricType, metricGuardrailLine } from '@/utils/guardrails';
import { ERROR_COPY, errorCopy } from '@/components/experiments/ExperimentManageSection';
import { VR_FIXED } from '@/components/experiments/varianceReduction';
import {
  BANDIT_CRITERIA_LINE,
  buildCriteria,
  CRITERIA_LEGEND,
  CRITERIA_NOT_SAVED,
  CRITERIA_NOT_SAVED_CREATE,
  criteriaFormFromStored,
  hasUnknownTargetKind,
  criteriaProblems,
  CriteriaFormState,
  criteriaSentence,
  DAYS_HELP,
  DAYS_LABEL,
  GUARDRAILS_HELP,
  GUARDRAILS_TERM,
  NO_GUARDRAILS,
  sameCriteria,
  TARGET_ABSOLUTE_EXAMPLE,
  TARGET_ABSOLUTE_LABEL,
  TARGET_HELP,
  TARGET_LABEL,
  TARGET_RELATIVE_EXAMPLE,
} from '@/components/experiments/decisionCriteria';

/**
 * Decision criteria (beta, #2598) on an experiment's page: read by everyone,
 * set on a draft with `PUT /experiments/{id}` by whoever may change it.
 *
 * - The form is offered on a draft to `canChangeExperiment` (`mayChange`), the
 *   check the route makes; everyone else, and everyone outside a draft, reads
 *   the criteria. Outside a draft the API refuses a change, for every role.
 * - It offers the same two fields as the new-experiment form, and lists the
 *   metrics' guardrails read-only. A save sends `decision_criteria` whole,
 *   both keys. A target stored as an absolute difference is typed and sent as
 *   one; a draft without criteria starts from the defaults (no target, 7 days).
 * - The echo check: the answer must carry the criteria sent; when it does not,
 *   the section says so and nothing reads "saved". A create whose answer did
 *   not carry them leaves a notice here (`leaveCriteriaNotice`).
 * - A bandit has none: a line says so. An answer that does not carry the field
 *   (a server older than it) shows nothing, unless a notice is waiting.
 * - Every failure is fixed copy chosen by the answer's status, never the
 *   server's `detail`.
 */

// --- the create's notice --------------------------------------------------------

let leftNotice: string | null = null;

/**
 * Called by the new-experiment page after each create: the id of the
 * experiment whose answer did not carry the criteria sent, or null when it
 * did (any earlier notice is then dropped).
 */
export function leaveCriteriaNotice(experimentId: string | null): void {
  leftNotice = experimentId;
}

function noticeFor(experimentId: string): boolean {
  return leftNotice !== null && leftNotice === experimentId;
}

function clearNotice(experimentId: string): void {
  if (leftNotice === experimentId) leftNotice = null;
}

// --- words ---------------------------------------------------------------------

export const CRITERIA_HEADING = CRITERIA_LEGEND;
export const CRITERIA_NONE =
  'None. Its results recommend as they do for any experiment without criteria.';
export const CRITERIA_SAVE = 'Save decision criteria';
export const CRITERIA_SAVING = 'Saving…';
export const CRITERIA_SAVED = 'Decision criteria saved.';
/** Outside a draft: the same sentence as the other settings fixed at the start. */
export const CRITERIA_FIXED = VR_FIXED;

/** The fixed sentence for each status this section words itself. */
export const CRITERIA_ERROR_COPY: Record<number, string> & { fallback: string } = {
  400: 'This experiment is no longer a draft, so its decision criteria cannot be changed. Reload the page to see its status.',
  403: 'Changing an experiment needs permission to change experiments, which the ADMIN and DEVELOPER roles have.',
  404: 'This experiment no longer exists.',
  422: 'The decision criteria were not accepted.',
  fallback: 'Could not save the decision criteria. Try again.',
};

/**
 * The words for a failed save. A status above is said in this section's words;
 * no answer, a time-out (whose outcome is unknown) and a read-only demo's
 * refusal are said as every other edit on the page says them (`errorCopy`).
 */
export function criteriaErrorCopy(err: unknown): string {
  if (isApiError(err) && !demoRefusalMessage(err)) {
    const own = CRITERIA_ERROR_COPY[err.status];
    if (own !== undefined) return own;
  }
  const page = errorCopy('edit', err);
  return page === ERROR_COPY.edit.fallback ? CRITERIA_ERROR_COPY.fallback : page;
}

/**
 * The metric the results decide on: the primary one, else the first by name
 * in code-point order, as `GET /results` lists them (the server's lead metric).
 */
export function leadMetricOf(metrics: ExperimentMetric[]): ExperimentMetric | undefined {
  const primary = metrics.find((m) => m.is_primary);
  if (primary) return primary;
  return [...metrics].sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0))[0];
}

/** Element ids (and test ids); a field's help and error add `-help` and `-error`. */
const IDS = {
  heading: 'decision-settings-heading',
  targetText: 'decision-settings-target',
  daysText: 'decision-settings-days',
  error: 'decision-settings-error',
} as const;

const FIELD = 'mt-1 w-full rounded-md border border-slate-500 bg-white px-3 py-2 text-sm text-slate-800';

type Edits = Partial<Pick<CriteriaFormState, 'targetText' | 'daysText'>>;

interface ExperimentDecisionCriteriaSectionProps {
  experiment: Experiment;
  /** Whether the user may change the experiment (`canChangeExperiment`). */
  mayChange: boolean;
  /** Called with the API's answer after a save. */
  onSaved: (updated: Experiment) => void;
}

export function ExperimentDecisionCriteriaSection({
  experiment,
  mayChange,
  onSaved,
}: ExperimentDecisionCriteriaSectionProps) {
  const [edits, setEdits] = useState<Edits>({});
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [notice, setNotice] = useState(() => noticeFor(experiment.id));
  // Whether an answer carried the field: a save whose answer drops it (an
  // older server behind a rolling deploy) replaces the page's experiment, and
  // the section must stay to say so.
  const [seen] = useState(() => experiment.decision_criteria !== undefined);

  const stored = experiment.decision_criteria ?? null;
  const isDraft = experiment.status === 'draft';
  const bandit = experiment.experiment_type === 'bandit';
  const editable = mayChange && isDraft && !bandit && !hasUnknownTargetKind(stored);
  const lead = leadMetricOf(experiment.metrics ?? []);
  // A metric type this dashboard does not know (a newer server's): no unit,
  // and no bound that depends on it, is guessed (#2611).
  const proportion =
    lead === undefined
      ? false
      : isKnownMetricType(String(lead.metric_type))
        ? !isMeanMetricType(String(lead.metric_type))
        : null;

  const start = criteriaFormFromStored(stored);
  const form: CriteriaFormState = {
    targetText: edits.targetText ?? start.targetText,
    daysText: edits.daysText ?? start.daysText,
    kind: start.kind,
  };
  const problems = criteriaProblems(form, proportion);
  const body = buildCriteria(form, proportion);
  const changed = body !== null && !sameCriteria(body, stored);
  const guardrails = (experiment.metrics ?? []).filter((m) => m.guardrail);

  const edit = (next: Edits) => {
    setEdits((previous) => ({ ...previous, ...next }));
    setSaved(false);
    setError(null);
  };

  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    if (saving) return;
    if (body === null) {
      setError(null);
      setSaved(false);
      document.getElementById(problems.target ? IDS.targetText : IDS.daysText)?.focus();
      return;
    }
    if (!changed) return;
    setSaving(true);
    setError(null);
    setSaved(false);
    try {
      const updated = await ExperimentsService.update(experiment.id, { decision_criteria: body });
      onSaved(updated);
      if (sameCriteria(body, updated.decision_criteria)) {
        setEdits({});
        setSaved(true);
        setNotice(false);
        clearNotice(experiment.id);
      } else {
        setError(CRITERIA_NOT_SAVED);
      }
    } catch (err) {
      setError(criteriaErrorCopy(err));
    } finally {
      setSaving(false);
    }
  };

  // A server older than the field shows nothing, unless a create's notice or
  // a save's error waits, or an earlier answer carried the field.
  if (experiment.decision_criteria === undefined && !notice && !error && !seen) return null;

  const view = stored ? criteriaSentence(stored, lead?.name ?? null, proportion) : CRITERIA_NONE;

  return (
    <section
      className="mt-6 bg-white rounded-lg border border-slate-200 p-5"
      aria-labelledby={IDS.heading}
      data-testid="experiment-decision-criteria-section"
    >
      <h2 id={IDS.heading} className="text-sm font-semibold text-slate-800">
        {CRITERIA_HEADING}
      </h2>

      {notice && (
        <p
          role="alert"
          className="mt-3 rounded-lg bg-red-50 border border-red-200 p-3 text-sm text-red-700"
          data-testid="decision-settings-not-saved-on-create"
        >
          {CRITERIA_NOT_SAVED_CREATE}
        </p>
      )}

      {bandit ? (
        <p className="mt-3 text-sm text-slate-800" data-testid="decision-settings-bandit">
          {BANDIT_CRITERIA_LINE}
        </p>
      ) : (
        <>
          {!editable && (
            <p className="mt-3 text-sm text-slate-800" data-testid="decision-settings-view">
              {view}
            </p>
          )}
          {!isDraft && (
            <p className="mt-3 text-sm text-slate-600" data-testid="decision-settings-fixed">
              {CRITERIA_FIXED}
            </p>
          )}

          {editable && (
            <form
              onSubmit={(event) => void save(event)}
              noValidate
              className="mt-3 space-y-4"
              data-testid="experiment-decision-settings"
            >
              <p className="text-sm text-slate-700" data-testid="decision-settings-stored">
                Saved now: {view}
              </p>
              <div className="grid gap-4 sm:grid-cols-2">
                <CriteriaField
                  id={IDS.targetText}
                  label={form.kind === 'absolute' ? TARGET_ABSOLUTE_LABEL : TARGET_LABEL}
                  help={`${TARGET_HELP} ${form.kind === 'absolute' ? TARGET_ABSOLUTE_EXAMPLE : TARGET_RELATIVE_EXAMPLE}`}
                  value={form.targetText}
                  problem={problems.target}
                  decimal
                  disabled={saving}
                  onChange={(text) => edit({ targetText: text })}
                />
                <CriteriaField
                  id={IDS.daysText}
                  label={DAYS_LABEL}
                  help={DAYS_HELP}
                  value={form.daysText}
                  problem={problems.days}
                  decimal={false}
                  disabled={saving}
                  onChange={(text) => edit({ daysText: text })}
                />
              </div>
              <GuardrailList guardrails={guardrails} />

              {error && (
                <p
                  id={IDS.error}
                  role="alert"
                  className="rounded-lg bg-red-50 border border-red-200 p-3 text-sm text-red-700"
                  data-testid={IDS.error}
                >
                  {error}
                </p>
              )}
              {saved && (
                <p role="status" className="text-sm text-green-800" data-testid="decision-settings-saved">
                  {CRITERIA_SAVED}
                </p>
              )}
              <button
                type="submit"
                disabled={saving || !changed}
                className="px-3 py-1.5 rounded-md text-sm font-medium bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50"
                data-testid="decision-settings-save"
              >
                {saving ? CRITERIA_SAVING : CRITERIA_SAVE}
              </button>
            </form>
          )}
          {!editable && <GuardrailList guardrails={guardrails} />}
        </>
      )}
    </section>
  );
}

function GuardrailList({ guardrails }: { guardrails: ExperimentMetric[] }) {
  return (
    <div className="mt-3" data-testid="decision-settings-guardrails">
      <p className="text-sm font-medium text-slate-700">{GUARDRAILS_TERM}</p>
      <p className="text-xs text-slate-600 mt-1">{GUARDRAILS_HELP}</p>
      {guardrails.length === 0 ? (
        <p className="text-sm text-slate-700 mt-1">{NO_GUARDRAILS}</p>
      ) : (
        <ul className="mt-1 list-disc pl-5 text-sm text-slate-700">
          {guardrails.map((metric) => (
            <li key={metric.id}>
              {metric.name}: {metric.guardrail ? metricGuardrailLine(metric.guardrail) : ''}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function CriteriaField({
  id,
  label,
  help,
  value,
  problem,
  decimal,
  disabled,
  onChange,
}: {
  id: string;
  label: string;
  help: string;
  value: string;
  problem: string | null;
  decimal: boolean;
  disabled: boolean;
  onChange: (text: string) => void;
}) {
  return (
    <div>
      <label htmlFor={id} className="block text-sm font-medium text-slate-700">
        {label}
      </label>
      <input
        id={id}
        type="number"
        step={decimal ? 'any' : '1'}
        inputMode={decimal ? 'decimal' : 'numeric'}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        disabled={disabled}
        aria-invalid={problem ? true : undefined}
        aria-describedby={problem ? `${id}-help ${id}-error` : `${id}-help`}
        className={`${FIELD} ${problem ? 'border-red-600' : ''}`}
        data-testid={id}
      />
      <p id={`${id}-help`} className="mt-1 text-xs text-slate-600">
        {help}
      </p>
      {problem && (
        <p id={`${id}-error`} className="mt-1 text-xs text-red-700" data-testid={`${id}-error`}>
          {problem}
        </p>
      )}
    </div>
  );
}
