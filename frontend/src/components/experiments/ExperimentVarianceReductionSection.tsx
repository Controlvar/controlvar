import React, { useState } from 'react';
import { isApiError } from '@/services/api';
import { docsUrl } from '@/services/docs';
import { ExperimentsService } from '@/services/experiments';
import { Experiment, unknownValueText } from '@/types/experiments';
import { VarianceReductionMethod } from '@/types/results';
import { demoRefusalMessage } from '@/utils/demoMode';
import { percentileOrdinal } from '@/components/results/MetricComparison/MetricComparisonTable';
import { ERROR_COPY, errorCopy } from '@/components/experiments/ExperimentManageSection';
import {
  draftVarianceReductionBody,
  hasUnknownMethod,
  historyNamesNoMetric,
  HISTORY_HELP,
  HISTORY_LABEL,
  HISTORY_NOT_A_METRIC,
  HISTORY_OWN,
  LOOKBACK_HELP,
  LOOKBACK_LABEL,
  LOOKBACK_PROBLEM,
  lookbackDays,
  lookbackProblem,
  PERCENTILE_HELP,
  PERCENTILE_LABEL,
  PERCENTILE_PROBLEM,
  percentileProblem,
  readsHistory,
  sameAsStored,
  STALE_HISTORY,
  STALE_HISTORY_ACTION,
  storedVarianceReduction,
  VarianceReductionField,
  VR_FIXED,
  VR_HEADING,
  VR_HELP,
  VR_HELP_LINK,
  VR_LABEL,
  VR_METHOD_LABELS,
  VR_SAVE,
  VR_SAVED,
  VR_SAVING,
} from '@/components/experiments/varianceReduction';

/**
 * CUPED and winsorization on an experiment's page (#2281): its
 * `variance_reduction_config`, read by everyone, and set on a draft with
 * `PUT /experiments/{id}`.
 *
 * - The form is offered on a draft to `canChangeExperiment` (`mayChange`), the
 *   check the route makes; everyone else, and everyone outside a draft, reads
 *   the setting. Outside a draft the API refuses every change, for every role.
 * - A save sends all four keys (`draftVarianceReductionBody`): the PUT replaces
 *   the stored setting whole.
 * - History is chosen here only: the new-experiment form has no metric ids.
 *   A design save moves the stored id to the new metric with its name, and a
 *   clone to its copy; a design save that leaves that metric out or renames
 *   it is refused under cuped or cuped_plus and stores null otherwise. So only
 *   an id that named none already still names none of the experiment's
 *   metrics. The section then says so, and a save keeps that id until another
 *   History is chosen.
 * - What the user has not changed is read from the experiment as it stands,
 *   so an answer from another save on the page (a design save, say) shows at
 *   once.
 * - Every failure is fixed copy chosen by the answer's status, never the
 *   server's `detail`.
 */

/** The fixed sentence for each status this section words itself. */
export const VR_ERROR_COPY: Record<number, string> & { fallback: string } = {
  400: 'This experiment is no longer a draft, so its CUPED settings cannot be changed. Reload the page to see its status.',
  403: 'Changing an experiment needs permission to change experiments, which the ADMIN and DEVELOPER roles have.',
  404: 'This experiment no longer exists.',
  422: 'The settings were not accepted.',
  fallback: 'Could not save the CUPED settings. Try again.',
};

/**
 * The words for a failed save. A status above is said in this section's words;
 * no answer, a time-out (whose outcome is unknown) and a read-only demo's
 * refusal are said as every other edit on the page says them (`errorCopy`).
 */
export function varianceReductionErrorCopy(err: unknown): string {
  if (isApiError(err) && !demoRefusalMessage(err)) {
    const own = VR_ERROR_COPY[err.status];
    if (own !== undefined) return own;
  }
  const page = errorCopy('edit', err);
  return page === ERROR_COPY.edit.fallback ? VR_ERROR_COPY.fallback : page;
}

/** The field a 422's validation list names (its `loc`), or null. Its text is never shown. */
export function refusedField(err: unknown): VarianceReductionField | null {
  if (!isApiError(err) || !Array.isArray(err.detail)) return null;
  for (const item of err.detail as unknown[]) {
    const loc = item && typeof item === 'object' ? (item as { loc?: unknown }).loc : undefined;
    if (!Array.isArray(loc)) continue;
    if (loc.includes('covariate_lookback_days')) return 'lookback';
    if (loc.includes('winsorization_percentile')) return 'percentile';
  }
  return null;
}

const FIELD_PROBLEM: Record<VarianceReductionField, string> = {
  lookback: LOOKBACK_PROBLEM,
  percentile: PERCENTILE_PROBLEM,
};

/** Element ids (and test ids); a field's help and error add `-help` and `-error`. */
const IDS = {
  heading: 'cuped-settings-heading',
  method: 'cuped-settings-method',
  history: 'cuped-settings-history',
  stale: 'cuped-settings-history-stale',
  lookback: 'cuped-settings-lookback',
  percentile: 'cuped-settings-percentile',
  error: 'cuped-settings-error',
} as const;

/** The History select's value for a stored id that names none of the metrics. */
const NOT_A_METRIC = 'not-a-metric';

const FIELD = 'mt-1 w-full rounded-md border border-slate-500 bg-white px-3 py-2 text-sm text-slate-800';

interface Edits {
  method?: VarianceReductionMethod;
  lookback?: string;
  percentile?: string;
  /** A metric id, or "" for each metric's own events. */
  history?: string;
}

interface SaveError {
  message: string;
  /** A 422 that names a field: the message is said there. */
  field: VarianceReductionField | null;
}

interface ExperimentVarianceReductionSectionProps {
  experiment: Experiment;
  /** Whether the user may change the experiment (`canChangeExperiment`). */
  mayChange: boolean;
  /** Called with the API's answer after a save. */
  onSaved: (updated: Experiment) => void;
}

export function ExperimentVarianceReductionSection({
  experiment,
  mayChange,
  onSaved,
}: ExperimentVarianceReductionSectionProps) {
  const [edits, setEdits] = useState<Edits>({});
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<SaveError | null>(null);
  const [saved, setSaved] = useState(false);

  const stored = storedVarianceReduction(experiment);
  const metrics = experiment.metrics ?? [];
  const isDraft = experiment.status === 'draft';
  const unknownMethod = hasUnknownMethod(experiment);
  const editable = mayChange && isDraft && !unknownMethod;
  const storedStale = historyNamesNoMetric(stored, metrics);

  // A History chosen before another save replaced the metrics names none of them: it is dropped.
  const chosenHistory =
    edits.history !== undefined && (edits.history === '' || metrics.some((m) => String(m.id) === edits.history))
      ? edits.history
      : undefined;
  const form = {
    method: edits.method ?? stored.method,
    lookback: edits.lookback ?? String(stored.covariate_lookback_days),
    percentile: edits.percentile ?? String(stored.winsorization_percentile),
    history: chosenHistory,
  };
  const showsHistory = readsHistory(form.method);
  const showsPercentile = form.method === 'winsorization';
  const problems: Record<VarianceReductionField, string | null> = {
    lookback: showsHistory ? lookbackProblem(form.lookback) : null,
    percentile: showsPercentile ? percentileProblem(form.percentile) : null,
  };
  const body = draftVarianceReductionBody(stored, form);
  const changed = !sameAsStored(body, stored);
  const historyValue =
    chosenHistory !== undefined ? chosenHistory : storedStale ? NOT_A_METRIC : (stored.covariate_metric_id ?? '');
  const staleShown = showsHistory && chosenHistory === undefined && storedStale;
  // The methods offered, and a stored cuped_plus as its own entry, kept until another is chosen.
  const methods: VarianceReductionMethod[] =
    stored.method === 'cuped_plus' ? ['none', 'cuped', 'cuped_plus', 'winsorization'] : ['none', 'cuped', 'winsorization'];

  const edit = (next: Edits) => {
    setEdits((previous) => ({ ...previous, ...next }));
    setSaved(false);
    setError(null);
  };

  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    if (saving) return;
    const refused = (['lookback', 'percentile'] as const).find((field) => problems[field] !== null);
    if (refused) {
      setError(null);
      setSaved(false);
      document.getElementById(IDS[refused])?.focus();
      return;
    }
    if (!changed) return;
    setSaving(true);
    setError(null);
    setSaved(false);
    try {
      const updated = await ExperimentsService.update(experiment.id, { variance_reduction_config: body });
      setEdits({});
      onSaved(updated);
      setSaved(true);
    } catch (err) {
      // A 422 is said at the field it names only while that field is shown; otherwise in its sentence.
      const named = isApiError(err) && err.status === 422 ? refusedField(err) : null;
      const shown = { lookback: showsHistory, percentile: showsPercentile };
      const field = named && shown[named] ? named : null;
      setError({ message: field ? FIELD_PROBLEM[field] : varianceReductionErrorCopy(err), field });
    } finally {
      setSaving(false);
    }
  };

  const metricName = (id: string | null) => metrics.find((m) => String(m.id) === id)?.name;
  const fieldProblem = (field: VarianceReductionField) =>
    problems[field] ?? (error?.field === field ? error.message : null);

  return (
    <section
      className="mt-6 bg-white rounded-lg border border-slate-200 p-5"
      aria-labelledby={IDS.heading}
      data-testid="experiment-variance-reduction"
    >
      <h2 id={IDS.heading} className="text-sm font-semibold text-slate-800">
        {VR_HEADING}
      </h2>

      {/* A list, not a dl: the page's header is its one description list. */}
      {!editable && (
        <ul className="mt-3 space-y-1 text-sm text-slate-600" data-testid="cuped-settings-view">
          <li>
            {VR_LABEL}:{' '}
            <span className="text-slate-800" data-testid="cuped-settings-view-method">
              {unknownMethod ? unknownValueText('method') : VR_METHOD_LABELS[stored.method]}
            </span>
          </li>
          {readsHistory(stored.method) && (
            <>
              <li>
                {HISTORY_LABEL}:{' '}
                <span className="text-slate-800" data-testid="cuped-settings-view-history">
                  {storedStale ? HISTORY_NOT_A_METRIC : (metricName(stored.covariate_metric_id) ?? HISTORY_OWN)}
                </span>
              </li>
              <li>
                {LOOKBACK_LABEL}:{' '}
                <span className="text-slate-800" data-testid="cuped-settings-view-lookback">
                  {lookbackDays(stored.covariate_lookback_days)}
                </span>
              </li>
            </>
          )}
          {stored.method === 'winsorization' && (
            <li>
              {PERCENTILE_LABEL}:{' '}
              <span className="text-slate-800" data-testid="cuped-settings-view-percentile">
                {`the ${percentileOrdinal(stored.winsorization_percentile)} percentile`}
              </span>
            </li>
          )}
        </ul>
      )}
      {!editable && readsHistory(stored.method) && storedStale && (
        <p className="mt-2 text-sm text-amber-800" data-testid="cuped-settings-stale">
          {STALE_HISTORY}
        </p>
      )}
      {!isDraft && (
        <p className="mt-3 text-sm text-slate-600" data-testid="cuped-settings-fixed">
          {VR_FIXED}
        </p>
      )}

      {editable && (
        <form onSubmit={(event) => void save(event)} noValidate className="mt-3 space-y-4" data-testid="cuped-settings-form">
          <div>
            <label htmlFor={IDS.method} className="block text-sm font-medium text-slate-700">
              {VR_LABEL}
            </label>
            <select
              id={IDS.method}
              value={form.method}
              onChange={(event) => edit({ method: event.target.value as VarianceReductionMethod })}
              disabled={saving}
              aria-describedby={`${IDS.method}-help`}
              className={FIELD}
              data-testid={IDS.method}
            >
              {methods.map((method) => (
                <option key={method} value={method}>
                  {VR_METHOD_LABELS[method]}
                </option>
              ))}
            </select>
            <p id={`${IDS.method}-help`} className="mt-1 text-xs text-slate-600">
              {VR_HELP}{' '}
              <a href={docsUrl('api/cuped')} className="text-blue-700 underline hover:text-blue-900">
                {VR_HELP_LINK}
              </a>
            </p>
          </div>

          {showsHistory && (
            <div className="pl-6 space-y-4">
              <div>
                <label htmlFor={IDS.history} className="block text-sm font-medium text-slate-700">
                  {HISTORY_LABEL}
                </label>
                <select
                  id={IDS.history}
                  value={historyValue}
                  onChange={(event) => edit({ history: event.target.value })}
                  disabled={saving}
                  aria-describedby={staleShown ? `${IDS.history}-help ${IDS.stale}` : `${IDS.history}-help`}
                  className={FIELD}
                  data-testid={IDS.history}
                >
                  {storedStale && chosenHistory === undefined && (
                    <option value={NOT_A_METRIC} disabled>
                      {HISTORY_NOT_A_METRIC}
                    </option>
                  )}
                  <option value="">{HISTORY_OWN}</option>
                  {metrics.map((metric) => (
                    <option key={metric.id} value={String(metric.id)}>
                      {metric.name}
                    </option>
                  ))}
                </select>
                <p id={`${IDS.history}-help`} className="mt-1 text-xs text-slate-600">
                  {HISTORY_HELP}
                </p>
                {staleShown && (
                  <p id={IDS.stale} className="mt-1 text-xs text-amber-800" data-testid="cuped-settings-stale">
                    {STALE_HISTORY} {STALE_HISTORY_ACTION}
                  </p>
                )}
              </div>
              <NumberField
                id={IDS.lookback}
                label={LOOKBACK_LABEL}
                help={LOOKBACK_HELP}
                step="1"
                value={form.lookback}
                problem={fieldProblem('lookback')}
                disabled={saving}
                onChange={(lookback) => edit({ lookback })}
              />
            </div>
          )}

          {showsPercentile && (
            <div className="pl-6" data-testid="winsorization-settings-form">
              <NumberField
                id={IDS.percentile}
                label={PERCENTILE_LABEL}
                help={PERCENTILE_HELP}
                step="any"
                value={form.percentile}
                problem={fieldProblem('percentile')}
                disabled={saving}
                onChange={(percentile) => edit({ percentile })}
              />
            </div>
          )}

          {error && error.field === null && (
            <p
              id={IDS.error}
              role="alert"
              className="rounded-lg bg-red-50 border border-red-200 p-3 text-sm text-red-700"
              data-testid={IDS.error}
            >
              {error.message}
            </p>
          )}
          {saved && (
            <p role="status" className="text-sm text-green-800" data-testid="cuped-settings-saved">
              {VR_SAVED}
            </p>
          )}
          <button
            type="submit"
            disabled={saving || !changed}
            className="px-3 py-1.5 rounded-md text-sm font-medium bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50"
            data-testid="cuped-settings-save"
          >
            {saving ? VR_SAVING : VR_SAVE}
          </button>
        </form>
      )}
    </section>
  );
}

function NumberField({
  id,
  label,
  help,
  step,
  value,
  problem,
  disabled,
  onChange,
}: {
  id: string;
  label: string;
  help: string;
  step: string;
  value: string;
  problem: string | null;
  disabled: boolean;
  onChange: (value: string) => void;
}) {
  return (
    <div>
      <label htmlFor={id} className="block text-sm font-medium text-slate-700">
        {label}
      </label>
      <input
        id={id}
        type="number"
        step={step}
        inputMode={step === '1' ? 'numeric' : 'decimal'}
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
        <p id={`${id}-error`} role="alert" className="mt-1 text-xs text-red-700" data-testid={`${id}-error`}>
          {problem}
        </p>
      )}
    </div>
  );
}
