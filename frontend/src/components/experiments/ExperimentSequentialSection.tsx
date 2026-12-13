import React, { useState } from 'react';
import { isApiError } from '@/services/api';
import { ExperimentsService } from '@/services/experiments';
import { Experiment } from '@/types/experiments';
import { demoRefusalMessage } from '@/utils/demoMode';
import { ERROR_COPY, errorCopy } from '@/components/experiments/ExperimentManageSection';
import {
  ALPHA_PROBLEM,
  draftSequentialBody,
  DraftSequentialForm,
  SEQUENTIAL_CONFIG_FIELDS,
  SEQUENTIAL_DRAFT_LABEL,
  SEQUENTIAL_FIELD_HELPS,
  SEQUENTIAL_FIELD_LABELS,
  SEQUENTIAL_FIXED,
  SEQUENTIAL_HEADING,
  SEQUENTIAL_SAVE,
  SEQUENTIAL_SAVED,
  SEQUENTIAL_SAVING,
  SequentialConfigField,
  sequentialConfigProblems,
  sequentialSummary,
  storedSequential,
  TAU_PROBLEM,
} from '@/components/experiments/sequentialSettings';

/**
 * Sequential testing (beta) on an experiment's page (#2282): whether it is on
 * and its alpha, read by everyone, and set on a draft with
 * `PUT /experiments/{id}`.
 *
 * - The form is offered on a draft to `canChangeExperiment` (`mayChange`), the
 *   check the route makes; everyone else, and everyone outside a draft, reads
 *   the setting. Outside a draft the API refuses every change, for every role.
 * - It offers the switch, alpha and tau²; a save sends only what changed
 *   (`draftSequentialBody`). A change of alpha or tau² sends all five keys of
 *   the config, the three the form does not show as stored, because the PUT
 *   replaces the stored config whole. The two fields are shown only while the
 *   switch is on, and turning it off keeps the stored config.
 * - What the user has not changed is read from the experiment as it stands,
 *   so an answer from another save on the page shows at once.
 * - Like the header's "Sequential testing (beta)" row, the section is left out
 *   when the experiment does not say whether sequential testing is on.
 * - Every failure is fixed copy chosen by the answer's status, never the
 *   server's `detail`.
 */

/** The fixed sentence for each status this section words itself. */
export const SEQUENTIAL_ERROR_COPY: Record<number, string> & { fallback: string } = {
  400: 'This experiment is no longer a draft, so its sequential settings cannot be changed. Reload the page to see its status.',
  403: 'Changing an experiment needs permission to change experiments, which the ADMIN and DEVELOPER roles have.',
  404: 'This experiment no longer exists.',
  422: 'The settings were not accepted.',
  fallback: 'Could not save the sequential settings. Try again.',
};

/**
 * The words for a failed save. A status above is said in this section's words;
 * no answer, a time-out (whose outcome is unknown) and a read-only demo's
 * refusal are said as every other edit on the page says them (`errorCopy`).
 */
export function sequentialErrorCopy(err: unknown): string {
  if (isApiError(err) && !demoRefusalMessage(err)) {
    const own = SEQUENTIAL_ERROR_COPY[err.status];
    if (own !== undefined) return own;
  }
  const page = errorCopy('edit', err);
  return page === ERROR_COPY.edit.fallback ? SEQUENTIAL_ERROR_COPY.fallback : page;
}

/** The field a 422's validation list names (its `loc`), or null. Its text is never shown. */
export function refusedSequentialField(err: unknown): SequentialConfigField | null {
  if (!isApiError(err) || !Array.isArray(err.detail)) return null;
  for (const item of err.detail as unknown[]) {
    const loc = item && typeof item === 'object' ? (item as { loc?: unknown }).loc : undefined;
    if (!Array.isArray(loc) || !loc.includes('sequential_testing_config')) continue;
    if (loc.includes('alpha')) return 'alpha';
    if (loc.includes('tau_squared')) return 'tauSquared';
  }
  return null;
}

const FIELD_PROBLEM: Record<SequentialConfigField, string> = {
  alpha: ALPHA_PROBLEM,
  tauSquared: TAU_PROBLEM,
};

/** Element ids (and test ids); a field's help and error add `-help` and `-error`. */
const IDS = {
  heading: 'sequential-settings-heading',
  enabled: 'sequential-settings-enabled',
  alpha: 'sequential-settings-alpha',
  tauSquared: 'sequential-settings-tau-squared',
  error: 'sequential-settings-error',
} as const;

const FIELD = 'mt-1 w-full rounded-md border border-slate-500 bg-white px-3 py-2 text-sm text-slate-800';

type Edits = Partial<DraftSequentialForm>;

interface SaveError {
  message: string;
  /** A 422 that names a field: the message is said there. */
  field: SequentialConfigField | null;
}

interface ExperimentSequentialSectionProps {
  experiment: Experiment;
  /** Whether the user may change the experiment (`canChangeExperiment`). */
  mayChange: boolean;
  /** Called with the API's answer after a save. */
  onSaved: (updated: Experiment) => void;
}

export function ExperimentSequentialSection({ experiment, mayChange, onSaved }: ExperimentSequentialSectionProps) {
  const [edits, setEdits] = useState<Edits>({});
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<SaveError | null>(null);
  const [saved, setSaved] = useState(false);

  const stored = storedSequential(experiment);
  const isDraft = experiment.status === 'draft';
  const editable = mayChange && isDraft;

  const form: DraftSequentialForm = {
    enabled: edits.enabled ?? stored.enabled,
    alpha: edits.alpha ?? String(stored.config.alpha),
    tauSquared: edits.tauSquared ?? String(stored.config.tau_squared),
  };
  // The two values are shown, checked and sent only while the switch is on.
  const shown = form.enabled;
  const typedProblems = sequentialConfigProblems(form);
  const problems: Record<SequentialConfigField, string | null> = {
    alpha: shown ? typedProblems.alpha : null,
    tauSquared: shown ? typedProblems.tauSquared : null,
  };
  const body = draftSequentialBody(stored, form);
  const changed = Object.keys(body).length > 0;

  const edit = (next: Edits) => {
    setEdits((previous) => ({ ...previous, ...next }));
    setSaved(false);
    setError(null);
  };

  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    if (saving) return;
    const refused = SEQUENTIAL_CONFIG_FIELDS.find((field) => problems[field] !== null);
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
      const updated = await ExperimentsService.update(experiment.id, body);
      setEdits({});
      onSaved(updated);
      setSaved(true);
    } catch (err) {
      // A 422 is said at the field it names only while that field is shown; otherwise in its sentence.
      const named = isApiError(err) && err.status === 422 ? refusedSequentialField(err) : null;
      const field = named && shown ? named : null;
      setError({ message: field ? FIELD_PROBLEM[field] : sequentialErrorCopy(err), field });
    } finally {
      setSaving(false);
    }
  };

  const fieldProblem = (field: SequentialConfigField) =>
    problems[field] ?? (error?.field === field ? error.message : null);

  // As the header's row: an answer that does not say whether it is on shows nothing.
  if (typeof experiment.sequential_testing_enabled !== 'boolean') return null;

  return (
    <section
      className="mt-6 bg-white rounded-lg border border-slate-200 p-5"
      aria-labelledby={IDS.heading}
      data-testid="experiment-sequential-section"
    >
      <h2 id={IDS.heading} className="text-sm font-semibold text-slate-800">
        {SEQUENTIAL_HEADING}
      </h2>

      {!editable && (
        <p className="mt-3 text-sm text-slate-800" data-testid="sequential-settings-view">
          {sequentialSummary(stored)}
        </p>
      )}
      {!isDraft && (
        <p className="mt-3 text-sm text-slate-600" data-testid="sequential-settings-fixed">
          {SEQUENTIAL_FIXED}
        </p>
      )}

      {editable && (
        <form
          onSubmit={(event) => void save(event)}
          noValidate
          className="mt-3 space-y-4"
          data-testid="experiment-sequential-settings"
        >
          <div className="flex items-start gap-2">
            <input
              id={IDS.enabled}
              type="checkbox"
              checked={form.enabled}
              onChange={(event) => edit({ enabled: event.target.checked })}
              disabled={saving}
              className="mt-1"
              data-testid={IDS.enabled}
            />
            <label htmlFor={IDS.enabled} className="text-sm font-medium text-slate-700">
              {SEQUENTIAL_DRAFT_LABEL}
            </label>
          </div>

          {shown && (
            <div className="pl-6 grid gap-4 sm:grid-cols-2">
              {SEQUENTIAL_CONFIG_FIELDS.map((field) => {
                const id = IDS[field];
                const problem = fieldProblem(field);
                return (
                  <div key={field}>
                    <label htmlFor={id} className="block text-sm font-medium text-slate-700">
                      {SEQUENTIAL_FIELD_LABELS[field]}
                    </label>
                    <input
                      id={id}
                      type="number"
                      step="any"
                      inputMode="decimal"
                      value={form[field]}
                      onChange={(event) => edit({ [field]: event.target.value })}
                      disabled={saving}
                      aria-invalid={problem ? true : undefined}
                      aria-describedby={problem ? `${id}-help ${id}-error` : `${id}-help`}
                      className={`${FIELD} ${problem ? 'border-red-600' : ''}`}
                      data-testid={id}
                    />
                    <p id={`${id}-help`} className="mt-1 text-xs text-slate-600">
                      {SEQUENTIAL_FIELD_HELPS[field]}
                    </p>
                    {problem && (
                      // As in the create form: no alert role, so a value checked on each keystroke
                      // ("0." on the way to "0.01") is not announced; the input's description carries it.
                      <p id={`${id}-error`} className="mt-1 text-xs text-red-700" data-testid={`${id}-error`}>
                        {problem}
                      </p>
                    )}
                  </div>
                );
              })}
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
            <p role="status" className="text-sm text-green-800" data-testid="sequential-settings-saved">
              {SEQUENTIAL_SAVED}
            </p>
          )}
          <button
            type="submit"
            disabled={saving || !changed}
            className="px-3 py-1.5 rounded-md text-sm font-medium bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50"
            data-testid="sequential-settings-save"
          >
            {saving ? SEQUENTIAL_SAVING : SEQUENTIAL_SAVE}
          </button>
        </form>
      )}
    </section>
  );
}
