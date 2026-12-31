import React, { useState } from 'react';
import { ApiError, isApiError } from '@/services/api';
import { ExperimentsService } from '@/services/experiments';
import { Experiment } from '@/types/experiments';
import { demoRefusalMessage } from '@/utils/demoMode';
import { errorCopy } from '@/components/experiments/ExperimentManageSection';
import { VR_FIXED } from '@/components/experiments/varianceReduction';
import {
  ACTIVATION_BANDIT_LINE,
  ACTIVATION_HELP,
  ACTIVATION_LABEL,
  ACTIVATION_MAX,
  ACTIVATION_NOT_SAVED,
  ACTIVATION_SUBLINE,
  activationProblem,
  COUNTED_EVERYONE,
  countedFrom,
} from '@/utils/activationEvent';

/**
 * The activation event (beta, #2599) on an experiment's page: read by
 * everyone, set or removed on a draft with `PUT /experiments/{id}` by whoever
 * may change it. A save is "saved" only when the answer carries what was
 * sent; a server older than the field shows nothing.
 */

export const ACTIVATION_HEADING = 'Activation event (beta)';
export const ACTIVATION_SAVE = 'Save activation event';
export const ACTIVATION_SAVED = 'Activation event saved.';
/** The API's own rules for the event that the form does not make itself. */
export const ACTIVATION_REFUSED =
  'The activation event was not accepted. Use another event name, one no metric of this experiment counts.';
export const ACTIVATION_STARTED =
  'This experiment is no longer a draft, so its activation event cannot be changed. Reload the page to see its status.';

function saveErrorCopy(err: unknown): string {
  if (isApiError(err) && !demoRefusalMessage(err)) {
    const { status } = err as ApiError;
    if (status === 422) return ACTIVATION_REFUSED;
    if (status === 400) return ACTIVATION_STARTED;
  }
  return errorCopy('edit', err);
}

const ID = 'activation-settings-event';

export function ExperimentActivationSection({
  experiment,
  mayChange,
  onSaved,
}: {
  experiment: Experiment;
  /** Whether the user may change the experiment (`canChangeExperiment`). */
  mayChange: boolean;
  /** Called with the API's answer after a save. */
  onSaved: (updated: Experiment) => void;
}) {
  const [typed, setTyped] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  const stored = experiment.activation_event_name ?? null;
  const isDraft = experiment.status === 'draft';
  const bandit = experiment.experiment_type === 'bandit';
  const editable = mayChange && isDraft && !bandit;
  const value = typed ?? stored ?? '';
  const problem = activationProblem(value, experiment.metrics ?? []);
  const next = value.trim() === '' ? null : value.trim();

  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    if (saving || next === stored) return;
    if (problem) {
      document.getElementById(ID)?.focus();
      return;
    }
    setSaving(true);
    setError(null);
    setSaved(false);
    try {
      const updated = await ExperimentsService.update(experiment.id, { activation_event_name: next });
      onSaved(updated);
      if ((updated.activation_event_name ?? null) === next) {
        setTyped(null);
        setSaved(true);
      } else {
        setError(ACTIVATION_NOT_SAVED);
      }
    } catch (err) {
      setError(saveErrorCopy(err));
    } finally {
      setSaving(false);
    }
  };

  if (experiment.activation_event_name === undefined && !error) return null;

  const view = stored ? countedFrom(stored) : COUNTED_EVERYONE;
  return (
    <section
      className="mt-6 bg-white rounded-lg border border-slate-200 p-5"
      aria-labelledby="activation-settings-heading"
      data-testid="experiment-activation-section"
    >
      <h2 id="activation-settings-heading" className="text-sm font-semibold text-slate-800">
        {ACTIVATION_HEADING}
      </h2>
      {bandit ? (
        <p className="mt-3 text-sm text-slate-800" data-testid="activation-settings-bandit">
          {ACTIVATION_BANDIT_LINE}
        </p>
      ) : (
        <>
          <p className="mt-3 text-sm text-slate-800 break-words" data-testid="activation-settings-view">
            {editable ? `Saved now: ${view}` : view}
          </p>
          {!editable && stored && <p className="mt-1 text-xs text-slate-600">{ACTIVATION_SUBLINE}</p>}
          {!isDraft && (
            <p className="mt-3 text-sm text-slate-600" data-testid="activation-settings-fixed">
              {VR_FIXED}
            </p>
          )}
          {editable && (
            <form onSubmit={(event) => void save(event)} noValidate className="mt-3 space-y-3">
              <div>
                <label htmlFor={ID} className="block text-sm font-medium text-slate-700">
                  {ACTIVATION_LABEL}
                </label>
                <input
                  id={ID}
                  type="text"
                  value={value}
                  maxLength={ACTIVATION_MAX}
                  autoComplete="off"
                  spellCheck={false}
                  disabled={saving}
                  onChange={(event) => {
                    setTyped(event.target.value);
                    setSaved(false);
                    setError(null);
                  }}
                  aria-invalid={problem ? true : undefined}
                  aria-describedby={problem ? `${ID}-help ${ID}-error` : `${ID}-help`}
                  className={`mt-1 w-full rounded-md border bg-white px-3 py-2 font-mono text-sm text-slate-800 ${
                    problem ? 'border-red-600' : 'border-slate-500'
                  }`}
                  data-testid={ID}
                />
                <div id={`${ID}-help`} className="mt-1 space-y-1 text-xs text-slate-600">
                  <p>{ACTIVATION_SUBLINE}</p>
                  <p>{ACTIVATION_HELP}</p>
                </div>
                {problem && (
                  <p id={`${ID}-error`} className="mt-1 text-xs text-red-700" data-testid={`${ID}-error`}>
                    {problem}
                  </p>
                )}
              </div>
              {error && (
                <p
                  role="alert"
                  className="rounded-lg bg-red-50 border border-red-200 p-3 text-sm text-red-700"
                  data-testid="activation-settings-error"
                >
                  {error}
                </p>
              )}
              {saved && (
                <p role="status" className="text-sm text-green-800" data-testid="activation-settings-saved">
                  {ACTIVATION_SAVED}
                </p>
              )}
              <button
                type="submit"
                disabled={saving || next === stored}
                className="px-3 py-1.5 rounded-md text-sm font-medium bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50"
                data-testid="activation-settings-save"
              >
                {saving ? 'Saving…' : ACTIVATION_SAVE}
              </button>
            </form>
          )}
        </>
      )}
    </section>
  );
}
