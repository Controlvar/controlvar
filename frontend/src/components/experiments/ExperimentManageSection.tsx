import React, { useEffect, useId, useRef, useState } from 'react';
import { useRouter } from 'next/router';
import { InlineConfirm } from '@/components/ui/InlineConfirm';
import {
  ExperimentScheduleSection,
  RESUME_HEADING,
  RESUME_SAVED,
  SCHEDULE_HEADING,
  SCHEDULE_SAVED,
} from '@/components/experiments/ExperimentScheduleSection';
import { isApiError } from '@/services/api';
import { demoRefusalMessage } from '@/utils/demoMode';
import { ExperimentDetailsUpdate, ExperimentsService } from '@/services/experiments';
import { Experiment } from '@/types/experiments';
import { useEffectivePermissions } from '@/contexts/EffectivePermissionsContext';
import { canChangeExperiment, canCreateExperiment, canDeleteExperiment } from '@/utils/experimentPermissions';
import { DESIGN_HEADING, ExperimentDesignForm } from './ExperimentDesignForm';

/** The API's limits on these fields (`ExperimentUpdate`). */
export const NAME_MAX = 100;
export const TEXT_MAX = 2000;

export type ManageAction = 'clone' | 'edit' | 'delete' | 'design';

/**
 * Fixed copy for every failure. Nothing the server sends in an error is shown:
 * a detail can be stale, or a stack trace, and the page says what it knows in
 * its own words instead.
 */
export const UNREACHABLE = 'Could not reach the server. Check your connection and try again.';

export const ERROR_COPY: Record<ManageAction, Record<number, string> & { fallback: string }> = {
  clone: {
    403: 'Cloning an experiment needs permission to create experiments, which the ADMIN and DEVELOPER roles have.',
    404: 'This experiment no longer exists, so it cannot be cloned.',
    409: "This experiment's targeting uses a segment that is not active, so it cannot be cloned.",
    501: 'This server cannot run split-URL experiments, so this one cannot be cloned.',
    fallback: 'Could not clone this experiment. Try again.',
  },
  edit: {
    400: 'This experiment is no longer a draft, so its details cannot be changed. Reload the page to see its status.',
    403: 'Changing an experiment needs permission to change experiments, which the ADMIN and DEVELOPER roles have.',
    404: 'This experiment no longer exists.',
    422:
      'The details were not accepted. The name must be 1 to 100 characters, and the description ' +
      'and hypothesis at most 2,000 each.',
    fallback: 'Could not save the details. Try again.',
  },
  delete: {
    400: 'This experiment has started and can no longer be deleted. Archive it once it is complete.',
    403: 'Deleting an experiment needs permission to delete experiments, which the ADMIN and DEVELOPER roles have.',
    404: 'This experiment no longer exists.',
    fallback: 'Could not delete this draft. Try again.',
  },
  design: {
    400:
      'This experiment is no longer a draft, so its variants and metrics cannot be changed. ' +
      'Reload the page to see its status.',
    403: 'Changing an experiment needs permission to change experiments, which the ADMIN and DEVELOPER roles have.',
    404: 'This experiment no longer exists.',
    422:
      'The variants and metrics were not accepted. Check that the split adds up to 100%, one ' +
      'variant is the control, and every metric has a name and an event name.',
    fallback: 'Could not save the variants and metrics. Try again.',
  },
};

/**
 * A design save on a split URL experiment whose variants no longer match its
 * `split_url_config` (#1560) answers 422 with the type `split_url_config`
 * (`SPLIT_URL_CONFIG_ERROR` in backend/app/schemas/split_url_config.py). The
 * generic 422 copy names none of that, and the dashboard cannot edit the
 * configuration, so this says where the change is made (#1562). It is chosen
 * by the type of the error's first item; its text is still never shown.
 */
export const DESIGN_SPLIT_URL_COPY =
  'The variants were not accepted. This is a split URL experiment: its variants and its ' +
  'split_url_config change together, through PUT /api/v1/experiments/{id}, and the dashboard ' +
  'cannot edit split_url_config.';

/**
 * A design save that leaves out or renames the metric CUPED reads its history
 * from, while the method is `cuped` or `cuped_plus`, answers 422 with the type
 * `covariate_metric_removed` (`COVARIATE_METRIC_REMOVED` in
 * backend/app/services/experiment_service.py, #2415). The generic 422 copy
 * names none of that, so this says what to do instead. It is chosen by the
 * type of the error's first item; its text is still never shown.
 */
export const DESIGN_COVARIATE_COPY =
  'The metrics were not accepted: CUPED reads its history from a metric you removed or renamed. ' +
  "Keep that metric under the same name, or first change CUPED's history or turn CUPED off, " +
  'then save again.';

/** The `type` of the first item of a validation list, or undefined. */
function firstErrorType(detail: unknown): unknown {
  if (!Array.isArray(detail) || detail.length === 0) return undefined;
  const first: unknown = detail[0];
  return first && typeof first === 'object' ? (first as Record<string, unknown>).type : undefined;
}

export const DELETE_CONFIRM =
  'Delete this draft? It has never run, so no data is lost. This cannot be undone.';

export const EDIT_NOTE =
  'Only the name, description and hypothesis are changed here; use Edit variants and metrics for the rest.';

export const NAME_REQUIRED = 'Enter a name.';

export const SAVED = 'Details saved.';

export const DESIGN_SAVED = 'Variants and metrics saved.';

/**
 * The fixed sentence for a failed action, chosen by the answer's status, and
 * for a design save's 422 also by the type of its first item (#1562).
 * A time-out shows the dashboard's own time-out sentence instead (#1040): the
 * API may still carry out the change, and "could not reach" invites a repeat.
 */
export function errorCopy(action: ManageAction, err: unknown): string {
  if (!isApiError(err)) return ERROR_COPY[action].fallback;
  if (err.timedOut) return err.message;
  if (err.status === 0) return UNREACHABLE;
  const demo = demoRefusalMessage(err);
  if (demo) return demo;
  if (action === 'design' && err.status === 422 && firstErrorType(err.detail) === 'split_url_config') {
    return DESIGN_SPLIT_URL_COPY;
  }
  if (action === 'design' && err.status === 422 && firstErrorType(err.detail) === 'covariate_metric_removed') {
    return DESIGN_COVARIATE_COPY;
  }
  return ERROR_COPY[action][err.status] ?? ERROR_COPY[action].fallback;
}

export interface DetailsDraft {
  name: string;
  description: string;
  hypothesis: string;
}

/** A text field as the API stores it: trimmed, and null when empty. */
function optionalText(value: string): string | null {
  const trimmed = value.trim();
  return trimmed === '' ? null : trimmed;
}

/**
 * The body of a details edit: exactly the fields that changed, out of name,
 * description and hypothesis. Never variants or metrics, which the update
 * route would replace wholesale, and never any other field.
 */
export function detailsChanges(experiment: Experiment, draft: DetailsDraft): ExperimentDetailsUpdate {
  const body: ExperimentDetailsUpdate = {};
  const name = draft.name.trim();
  if (name !== experiment.name) body.name = name;
  const description = optionalText(draft.description);
  if (description !== (experiment.description ?? null)) body.description = description;
  const hypothesis = optionalText(draft.hypothesis);
  if (hypothesis !== (experiment.hypothesis ?? null)) body.hypothesis = hypothesis;
  return body;
}

interface ExperimentManageSectionProps {
  experiment: Experiment;
  user: { role?: string; is_superuser?: boolean } | null | undefined;
  /** Called with the API's answer after a details or a design edit. */
  onSaved: (updated: Experiment) => void;
  /**
   * Told, in the same render, when the variants and metrics form opens or
   * closes, so the page can take its read-only Variants and Metrics cards
   * away while it is open. The form is shown on a DRAFT only, so the page
   * shows its cards again once the experiment is not one, without a call.
   */
  onDesignOpenChange?: (open: boolean) => void;
}

const BUTTON =
  'px-3 py-1.5 rounded-md text-sm font-medium border transition-colors disabled:opacity-50 disabled:cursor-not-allowed';
const SECONDARY = `${BUTTON} bg-white text-slate-700 border-slate-300 hover:bg-slate-50`;
const DANGER = `${BUTTON} bg-white text-red-700 border-red-300 hover:bg-red-50`;

/**
 * Clone an experiment, and edit or delete a draft. It sits apart from the
 * lifecycle buttons, and offers only what the API would accept:
 * - Clone: any status, to a user who may create experiments.
 * - Schedule resume: a PAUSED experiment, to a user who may change experiments.
 * - Schedule, Edit details and Edit variants and metrics: a DRAFT
 *   experiment, to a user who may change experiments.
 * - Delete draft: a DRAFT experiment, to a user who may delete experiments.
 * "May" is the built-in role or, in the full profile, the user's custom roles
 * and direct grants (the effective map). Who created the experiment is not
 * considered. A user who may do none of it gets nothing, so the section
 * renders nothing for them (and nothing while the effective map is on its
 * way).
 */
export function ExperimentManageSection({
  experiment,
  user,
  onSaved,
  onDesignOpenChange,
}: ExperimentManageSectionProps) {
  const router = useRouter();
  const isDraft = experiment.status === 'draft';
  const { effective } = useEffectivePermissions();
  const mayClone = canCreateExperiment(user, effective);
  const isPaused = experiment.status === 'paused';
  const mayChangeDraft = isDraft && canChangeExperiment(user, effective);
  // A paused experiment's resume time is the one thing besides a draft's dates
  // the schedule route takes (#2283).
  const mayScheduleResume = isPaused && canChangeExperiment(user, effective);
  const mayDeleteDraft = isDraft && canDeleteExperiment(user, effective);

  const [pending, setPending] = useState<ManageAction | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState<'details' | 'design' | null>(null);
  const [draft, setDraft] = useState<DetailsDraft | null>(null);
  const [nameError, setNameError] = useState(false);
  const [confirmingDelete, setConfirmingDelete] = useState(false);
  const [designOpen, setDesignOpen] = useState(false);
  // Where focus returns once a form or confirmation closes. Set here and
  // applied after the render, when the button is enabled again.
  const [returnFocus, setReturnFocus] = useState<'edit' | 'design' | 'delete' | null>(null);

  const editButton = useRef<HTMLButtonElement>(null);
  const designButton = useRef<HTMLButtonElement>(null);
  const deleteButton = useRef<HTMLButtonElement>(null);
  const cloneButton = useRef<HTMLButtonElement>(null);
  const nameInput = useRef<HTMLInputElement>(null);
  const confirmTextId = useId();

  // The schedule form (#1454): a DRAFT only, so it goes once the experiment
  // starts. Focus returns to its button when it closes.
  const [scheduleOpen, setScheduleOpen] = useState(false);
  const [scheduleSaved, setScheduleSaved] = useState(false);
  const [scheduleFocus, setScheduleFocus] = useState(false);
  const scheduleButton = useRef<HTMLButtonElement>(null);
  const scheduling = scheduleOpen && (mayChangeDraft || mayScheduleResume);

  const editing = draft !== null;
  // Only a draft is ever edited: once it starts, the form goes.
  const designing = designOpen && mayChangeDraft;

  useEffect(() => {
    if (editing) nameInput.current?.focus();
  }, [editing]);

  useEffect(() => {
    if (!scheduleFocus || scheduling) return;
    scheduleButton.current?.focus();
    setScheduleFocus(false);
  }, [scheduleFocus, scheduling]);

  useEffect(() => {
    if (returnFocus === null || pending !== null) return;
    const button = { edit: editButton, design: designButton, delete: deleteButton }[returnFocus];
    button.current?.focus();
    setReturnFocus(null);
  }, [returnFocus, pending]);

  if (!mayClone && !mayChangeDraft && !mayScheduleResume && !mayDeleteDraft) return null;

  // The page hears it in the same render, so its cards and the form never
  // show together or both go missing.
  const setDesign = (open: boolean) => {
    setDesignOpen(open);
    onDesignOpenChange?.(open);
  };

  const clone = async () => {
    setError(null);
    setSaved(null);
    setPending('clone');
    try {
      const created = await ExperimentsService.clone(experiment.id);
      await router.push(`/experiments/${created.id}`);
    } catch (err) {
      setError(errorCopy('clone', err));
    } finally {
      setPending(null);
    }
  };

  const openEdit = () => {
    setError(null);
    setSaved(null);
    setNameError(false);
    resetSchedule();
    setConfirmingDelete(false);
    setDesign(false);
    setDraft({
      name: experiment.name,
      description: experiment.description ?? '',
      hypothesis: experiment.hypothesis ?? '',
    });
  };

  const closeEdit = () => {
    setDraft(null);
    setNameError(false);
    setReturnFocus('edit');
  };

  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!draft) return;
    setError(null);
    if (draft.name.trim() === '') {
      setNameError(true);
      nameInput.current?.focus();
      return;
    }
    setNameError(false);
    const body = detailsChanges(experiment, draft);
    if (Object.keys(body).length === 0) {
      closeEdit();
      return;
    }
    setPending('edit');
    try {
      const updated = await ExperimentsService.updateDetails(experiment.id, body);
      onSaved(updated);
      setDraft(null);
      setSaved('details');
      setReturnFocus('edit');
    } catch (err) {
      setError(errorCopy('edit', err));
    } finally {
      setPending(null);
    }
  };

  const openDesign = () => {
    setError(null);
    setSaved(null);
    setConfirmingDelete(false);
    setDraft(null);
    setNameError(false);
    resetSchedule();
    setDesign(true);
  };

  const closeDesign = () => {
    setDesign(false);
    setReturnFocus('design');
  };

  const designSaved = (updated: Experiment) => {
    onSaved(updated);
    setDesign(false);
    setSaved('design');
    setReturnFocus('design');
  };

  const askDelete = () => {
    setError(null);
    setSaved(null);
    setDraft(null);
    setDesign(false);
    setConfirmingDelete(true);
    resetSchedule();
  };

  const cancelDelete = () => {
    setConfirmingDelete(false);
    setReturnFocus('delete');
  };

  const runDelete = async () => {
    setConfirmingDelete(false);
    setError(null);
    setPending('delete');
    try {
      await ExperimentsService.delete(experiment.id);
      await router.push('/experiments');
    } catch (err) {
      setError(errorCopy('delete', err));
      setPending(null);
      // The question closed at Delete, so focus is lost: back to the button,
      // beside the error, once it is enabled again.
      setReturnFocus('delete');
    }
  };

  // Schedule (#1454). Opening it closes the other forms, as they close it.
  const resetSchedule = () => {
    setScheduleOpen(false);
    setScheduleSaved(false);
  };

  const openSchedule = () => {
    setError(null);
    setSaved(null);
    setDraft(null);
    setNameError(false);
    setConfirmingDelete(false);
    setDesign(false);
    setScheduleSaved(false);
    setScheduleOpen(true);
  };

  const closeSchedule = () => {
    setScheduleOpen(false);
    setScheduleFocus(true);
  };

  const scheduleDone = (updated: Experiment) => {
    onSaved(updated);
    setScheduleOpen(false);
    setScheduleSaved(true);
    setScheduleFocus(true);
  };

  const busy = pending !== null;
  const nameErrorId = 'manage-edit-name-error';

  return (
    <div className="mt-4" data-testid="experiment-manage">
      <div role="group" aria-label="Manage this experiment" className="flex flex-wrap items-center gap-2">
        {mayClone && (
          <button
            ref={cloneButton}
            type="button"
            onClick={() => void clone()}
            disabled={busy}
            className={SECONDARY}
            data-testid="experiment-clone"
          >
            {pending === 'clone' ? 'Cloning…' : 'Clone'}
          </button>
        )}
        {mayScheduleResume && (
          <button
            ref={scheduleButton}
            type="button"
            onClick={openSchedule}
            disabled={busy || scheduling}
            className={SECONDARY}
            data-testid="experiment-schedule"
          >
            {RESUME_HEADING}
          </button>
        )}
        {mayChangeDraft && (
          <>
            <button
              ref={scheduleButton}
              type="button"
              onClick={openSchedule}
              disabled={busy || scheduling}
              className={SECONDARY}
              data-testid="experiment-schedule"
            >
              {SCHEDULE_HEADING}
            </button>
            <button
              ref={editButton}
              type="button"
              onClick={openEdit}
              disabled={busy || editing}
              className={SECONDARY}
              data-testid="experiment-edit-details"
            >
              Edit details
            </button>
            <button
              ref={designButton}
              type="button"
              onClick={openDesign}
              disabled={busy || designing}
              className={SECONDARY}
              data-testid="experiment-edit-variants"
            >
              {DESIGN_HEADING}
            </button>
          </>
        )}
        {mayDeleteDraft && (
          <button
            ref={deleteButton}
            type="button"
            onClick={askDelete}
            disabled={busy || confirmingDelete}
            className={DANGER}
            data-testid="experiment-delete"
          >
            {pending === 'delete' ? 'Deleting…' : 'Delete draft'}
          </button>
        )}
      </div>

      {saved === 'details' && (
        <p role="status" className="mt-3 text-sm text-green-700" data-testid="manage-saved">
          {SAVED}
        </p>
      )}

      {saved === 'design' && (
        <p role="status" className="mt-3 text-sm text-green-700" data-testid="design-saved">
          {DESIGN_SAVED}
        </p>
      )}

      {designing && (
        <ExperimentDesignForm
          experiment={experiment}
          onSaved={designSaved}
          onCancel={closeDesign}
          describeError={(err) => errorCopy('design', err)}
        />
      )}

      {confirmingDelete && (
        <InlineConfirm
          label="Confirm Delete draft"
          describedBy={confirmTextId}
          onCancel={cancelDelete}
          returnFocus={deleteButton}
          fallbackFocus={cloneButton}
          tone="warning"
          className="mt-3 rounded-lg border p-3 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3"
          testId="manage-delete-confirm"
        >
          <p id={confirmTextId} className="text-sm text-amber-900">
            {DELETE_CONFIRM}
          </p>
          <div className="flex gap-2 shrink-0">
            <button
              type="button"
              data-autofocus
              onClick={cancelDelete}
              className="px-3 py-1.5 rounded-md text-sm font-medium text-slate-600 border border-slate-300 bg-white hover:bg-slate-50"
              data-testid="manage-delete-cancel"
            >
              Cancel
            </button>
            <button
              type="button"
              onClick={() => void runDelete()}
              className="px-3 py-1.5 rounded-md text-sm font-medium bg-red-600 text-white hover:bg-red-700"
              data-testid="manage-delete-yes"
            >
              Delete
            </button>
          </div>
        </InlineConfirm>
      )}

      {draft && (
        <form
          onSubmit={(event) => void save(event)}
          aria-labelledby="manage-edit-heading"
          noValidate
          className="mt-3 rounded-lg border border-slate-200 bg-slate-50 p-4 space-y-3"
          data-testid="manage-edit-form"
        >
          <h2 id="manage-edit-heading" className="text-sm font-semibold text-slate-800">
            Edit details
          </h2>
          <p className="text-xs text-slate-600">{EDIT_NOTE}</p>
          <div>
            <label htmlFor="manage-edit-name" className="block text-sm font-medium text-slate-700">
              Name
            </label>
            <input
              ref={nameInput}
              id="manage-edit-name"
              type="text"
              value={draft.name}
              maxLength={NAME_MAX}
              aria-invalid={nameError || undefined}
              aria-describedby={nameError ? nameErrorId : undefined}
              onChange={(event) => setDraft({ ...draft, name: event.target.value })}
              className="mt-1 w-full rounded-md border border-slate-300 px-3 py-1.5 text-sm"
              data-testid="manage-edit-name"
            />
            {nameError && (
              <p id={nameErrorId} className="mt-1 text-xs text-red-700" data-testid="manage-edit-name-error">
                {NAME_REQUIRED}
              </p>
            )}
          </div>
          <div>
            <label htmlFor="manage-edit-description" className="block text-sm font-medium text-slate-700">
              Description
            </label>
            <textarea
              id="manage-edit-description"
              value={draft.description}
              maxLength={TEXT_MAX}
              rows={3}
              onChange={(event) => setDraft({ ...draft, description: event.target.value })}
              className="mt-1 w-full rounded-md border border-slate-300 px-3 py-1.5 text-sm"
              data-testid="manage-edit-description"
            />
          </div>
          <div>
            <label htmlFor="manage-edit-hypothesis" className="block text-sm font-medium text-slate-700">
              Hypothesis
            </label>
            <textarea
              id="manage-edit-hypothesis"
              value={draft.hypothesis}
              maxLength={TEXT_MAX}
              rows={3}
              onChange={(event) => setDraft({ ...draft, hypothesis: event.target.value })}
              className="mt-1 w-full rounded-md border border-slate-300 px-3 py-1.5 text-sm"
              data-testid="manage-edit-hypothesis"
            />
          </div>
          <div className="flex gap-2">
            <button
              type="submit"
              disabled={busy}
              className="px-3 py-1.5 rounded-md text-sm font-medium bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50"
              data-testid="manage-edit-save"
            >
              {pending === 'edit' ? 'Saving…' : 'Save changes'}
            </button>
            <button
              type="button"
              onClick={closeEdit}
              disabled={busy}
              className="px-3 py-1.5 rounded-md text-sm font-medium text-slate-600 border border-slate-300 bg-white hover:bg-slate-50"
              data-testid="manage-edit-cancel"
            >
              Cancel
            </button>
          </div>
        </form>
      )}

      {scheduleSaved && (
        <p role="status" className="mt-3 text-sm text-green-700" data-testid="schedule-saved">
          {isPaused ? RESUME_SAVED : SCHEDULE_SAVED}
        </p>
      )}

      {scheduling && (
        <ExperimentScheduleSection experiment={experiment} onSaved={scheduleDone} onClose={closeSchedule} />
      )}

      {error && (
        <div
          role="alert"
          className="mt-3 rounded-lg bg-red-50 border border-red-200 p-3 text-sm text-red-700"
          data-testid="manage-error"
        >
          {error}
        </div>
      )}
    </div>
  );
}
