import React, { useEffect, useId, useRef, useState } from 'react';
import { TargetingRuleBuilder } from '@/components/targeting';
import { InlineConfirm } from '@/components/ui/InlineConfirm';
import { docsUrl } from '@/services/docs';
import { ExperimentsService } from '@/services/experiments';
import { Experiment } from '@/types/experiments';
import { AttributeSuggestion, COMMON_ATTRIBUTES, TargetingRules, WEB_ATTRIBUTES } from '@/types/targeting';
import { checkTargeting } from '@/components/experiments/new/formState';
import { isVisualExperiment } from '@/components/experiments/visualDraft';
import { createEmptyRules, jsonToRules } from '@/utils/targeting';
import { RulesSummary } from '@/components/experiments/RulesSummary';
import {
  TARGETING_SAVE_INCOMPLETE,
  TargetingSaveError,
  describeTargetingSaveError,
  isEditableTargeting,
  isNoRules,
  targetingPayload,
} from '@/utils/experimentTargeting';

/** The states in which the API accepts a change to who can join. */
const EDITABLE_STATES = new Set(['draft', 'paused']);

/** Shown before a save while the experiment is paused (PE C12, EM condition 8). */
export const PAUSED_SAVE_NOTICE =
  'People already in the experiment keep their variant. People not yet in it, including anyone turned away before, ' +
  'are checked against the new rules after you resume. Apps using an SDK may keep an earlier answer for up to ' +
  '5 minutes. Results will combine people admitted under the old and the new rules.';

export const OUTSIDE_BUILDER_NOTE =
  'These rules were not created in the dashboard and may not be applied as written.';

export const ACTIVE_REASON = 'Pause the experiment to change who can join.';

const STATE_REASONS: Record<string, string> = {
  completed: 'Who can join cannot be changed after an experiment is completed.',
  archived: 'Who can join cannot be changed after an experiment is archived.',
};

/**
 * The website details as this section's builder suggests them on a visual
 * experiment (#1545), after the app attributes and named apart from them:
 * "Website: Device type" (`web_device`) is not "Device Type" (`device_type`).
 */
export const WEBSITE_SUGGESTIONS: AttributeSuggestion[] = WEB_ATTRIBUTES.map((attr) => ({
  ...attr,
  label: `Website: ${attr.label}`,
}));

export function roleReason(role: string | null | undefined): string {
  return `Changing who can join needs permission to change experiments, which the ADMIN and DEVELOPER roles have; you are ${role || 'signed in without a role'}.`;
}

interface TargetingSectionProps {
  experiment: Experiment;
  /**
   * `canChangeExperiment(user, effective)`: whether the user may change the
   * experiment at all (the built-in role, or a custom role or direct grant).
   */
  mayChange: boolean;
  /** True while the effective map is on its way: no reason is shown yet. */
  mayChangePending?: boolean;
  role: string | null | undefined;
  /** The page's own pause action, offered beside the ACTIVE reason. */
  onPause: () => void;
  pauseBusy: boolean;
  onSaved: (updated: Experiment) => void;
}

/** A failure, announced and focused so a keyboard or screen-reader user lands on it. */
export function SaveAlert({ error }: { error: TargetingSaveError }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    ref.current?.focus();
  }, [error]);
  return (
    <div
      ref={ref}
      role="alert"
      tabIndex={-1}
      className="mt-3 rounded-lg bg-red-50 border border-red-200 p-3 text-sm text-red-700 focus:outline-none focus:ring-2 focus:ring-blue-600"
      data-testid="targeting-save-error"
    >
      <p>{error.message}</p>
      {error.problems && (
        <ul className="mt-1 list-disc pl-5">
          {error.problems.map((problem, i) => (
            <li key={i}>{problem}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

/**
 * "Who can join": the experiment's targeting rules, shown to every reader,
 * and changed in place by a user who may change the experiment while it is
 * draft or paused. The save sends `targeting_rules` and nothing else, which is
 * what the API accepts on a paused experiment.
 */
export function TargetingSection({
  experiment,
  mayChange,
  mayChangePending = false,
  role,
  onPause,
  pauseBusy,
  onSaved,
}: TargetingSectionProps) {
  const stored = experiment.targeting_rules;
  const empty = isNoRules(stored);
  const editable = isEditableTargeting(stored);
  const stateAllows = EDITABLE_STATES.has(experiment.status);
  const paused = experiment.status === 'paused';

  const [rules, setRules] = useState<TargetingRules | null>(null);
  const [confirmingReplace, setConfirmingReplace] = useState(false);
  const [confirmingSave, setConfirmingSave] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<TargetingSaveError | null>(null);
  const [saved, setSaved] = useState<string | null>(null);
  // Where focus goes after a confirmed answer (#1797). Set with the state
  // change, applied in an effect: the target renders in that same commit.
  const [focusAfter, setFocusAfter] = useState<{ target: 'add-group' | 'edit' } | null>(null);

  const editButton = useRef<HTMLButtonElement>(null);
  const replaceButton = useRef<HTMLButtonElement>(null);
  const rawDocsLink = useRef<HTMLAnchorElement>(null);
  const editor = useRef<HTMLDivElement>(null);
  const saveButton = useRef<HTMLButtonElement>(null);
  const editCancelButton = useRef<HTMLButtonElement>(null);
  const replaceTextId = useId();
  const pausedTextId = useId();

  useEffect(() => {
    if (!focusAfter) return;
    if (focusAfter.target === 'edit') editButton.current?.focus();
    // An empty builder (createEmptyRules has no groups) has one control.
    else editor.current?.querySelector<HTMLElement>('[data-testid="add-group"]')?.focus();
  }, [focusAfter]);

  const editing = rules !== null;

  const startEdit = (initial: TargetingRules) => {
    setSaved(null);
    setError(null);
    setConfirmingReplace(false);
    setConfirmingSave(false);
    setRules(initial);
  };

  const cancelEdit = () => {
    setRules(null);
    setError(null);
    setConfirmingSave(false);
  };

  /** `confirmed`: sent from the paused-save question, whose answer then owns focus. */
  const send = async (confirmed = false) => {
    if (!rules) return;
    setConfirmingSave(false);
    setSaving(true);
    setError(null);
    try {
      const updated = await ExperimentsService.update(experiment.id, {
        targeting_rules: targetingPayload(rules, stored),
      });
      setRules(null);
      setSaved(
        paused
          ? 'Saved. The new rules apply when you resume the experiment.'
          : 'Saved. The new rules apply when the experiment starts.',
      );
      // The editor closes: Edit is where the next change starts. A refusal
      // needs nothing here, since SaveAlert takes focus itself.
      if (confirmed) setFocusAfter({ target: 'edit' });
      onSaved(updated);
    } catch (err) {
      setError(describeTargetingSaveError(err));
    } finally {
      setSaving(false);
    }
  };

  const onSave = () => {
    if (!rules) return;
    const problems = checkTargeting(rules);
    if (problems.length > 0) {
      setError({ message: TARGETING_SAVE_INCOMPLETE, problems });
      return;
    }
    setError(null);
    if (paused) {
      setConfirmingSave(true);
      return;
    }
    void send();
  };

  let reason: React.ReactNode = null;
  if (!mayChange && mayChangePending) {
    // The effective map is on its way: neither the reason nor the controls.
    reason = null;
  } else if (!mayChange) {
    reason = (
      <p className="text-sm text-slate-600" data-testid="targeting-role-reason">
        {roleReason(role)}
      </p>
    );
  } else if (!stateAllows) {
    reason =
      experiment.status === 'active' ? (
        <div className="flex flex-wrap items-center gap-3" data-testid="targeting-state-reason">
          <p className="text-sm text-slate-600">{ACTIVE_REASON}</p>
          <button
            type="button"
            onClick={onPause}
            disabled={pauseBusy}
            className="px-3 py-1.5 rounded-md text-sm font-medium bg-white text-slate-700 border border-slate-300 hover:bg-slate-50 disabled:opacity-50"
            data-testid="targeting-pause"
          >
            {pauseBusy ? 'Pausing…' : 'Pause experiment'}
          </button>
        </div>
      ) : (
        <p className="text-sm text-slate-600" data-testid="targeting-state-reason">
          {STATE_REASONS[experiment.status] ?? 'Who can join cannot be changed in this state.'}
        </p>
      );
  }

  const canAct = mayChange && stateAllows;

  return (
    <section
      className="mt-6 bg-white rounded-lg border border-slate-200 p-5"
      aria-labelledby="targeting-heading"
      data-testid="targeting-section"
    >
      <div className="flex flex-wrap items-center justify-between gap-3 mb-3">
        <h2 id="targeting-heading" className="text-base font-semibold text-slate-800">
          Who can join
        </h2>
        {canAct && editable && !editing && (
          <button
            ref={editButton}
            type="button"
            onClick={() => startEdit(jsonToRules(empty ? null : (stored as object)))}
            className="px-3 py-1.5 rounded-md text-sm font-medium bg-blue-600 text-white hover:bg-blue-700"
            data-testid="targeting-edit"
          >
            Edit
          </button>
        )}
        {canAct && !editable && !editing && !confirmingReplace && (
          <button
            ref={replaceButton}
            type="button"
            onClick={() => {
              setSaved(null);
              setConfirmingReplace(true);
            }}
            className="px-3 py-1.5 rounded-md text-sm font-medium bg-white text-slate-700 border border-slate-300 hover:bg-slate-50"
            data-testid="targeting-replace"
          >
            Replace rules
          </button>
        )}
      </div>

      {!editing && (
        <div data-testid="targeting-read">
          {empty ? (
            <p className="text-sm text-slate-700" data-testid="targeting-everyone">
              Everyone is eligible.
            </p>
          ) : editable ? (
            <RulesSummary value={stored as Record<string, unknown>} />
          ) : (
            <div data-testid="targeting-raw">
              <p className="text-sm text-amber-900 mb-2" data-testid="targeting-raw-note">
                {OUTSIDE_BUILDER_NOTE}{' '}
                <a
                  ref={rawDocsLink}
                  href={docsUrl('api/endpoints', 'targeting-rules')}
                  className="text-blue-600 underline"
                  target="_blank"
                  rel="noreferrer"
                >
                  Read about targeting rules
                </a>
                .
              </p>
              <pre className="bg-slate-50 border border-slate-200 text-xs text-slate-800 rounded-md p-3 overflow-x-auto">
                {JSON.stringify(stored, null, 2)}
              </pre>
            </div>
          )}
        </div>
      )}

      {reason && <div className="mt-3">{reason}</div>}

      {confirmingReplace && (
        // Replace rules goes while this is open and comes back on Cancel, so
        // focus returns through its ref. "Start with no rules" opens the
        // editor, which then owns focus (the effect above, + Add Group).
        <InlineConfirm
          label="Replace rules"
          describedBy={replaceTextId}
          onCancel={() => setConfirmingReplace(false)}
          returnFocus={replaceButton}
          fallbackFocus={rawDocsLink}
          tone="warning"
          className="mt-3 rounded-lg border p-3"
          testId="targeting-replace-confirm"
        >
          <p id={replaceTextId} className="text-sm text-amber-900">
            These rules will be discarded when you save new ones. Until you save, nothing changes.
          </p>
          <pre className="mt-2 bg-white border border-amber-200 text-xs text-slate-800 rounded-md p-3 overflow-x-auto">
            {JSON.stringify(stored, null, 2)}
          </pre>
          <div className="mt-3 flex gap-2">
            <button
              type="button"
              data-autofocus
              onClick={() => setConfirmingReplace(false)}
              className="px-3 py-1.5 rounded-md text-sm font-medium text-slate-600 border border-slate-300 bg-white hover:bg-slate-50"
              data-testid="targeting-replace-cancel"
            >
              Cancel
            </button>
            <button
              type="button"
              onClick={() => {
                startEdit(createEmptyRules());
                setFocusAfter({ target: 'add-group' });
              }}
              className="px-3 py-1.5 rounded-md text-sm font-medium bg-amber-700 text-white hover:bg-amber-800"
              data-testid="targeting-replace-yes"
            >
              Start with no rules
            </button>
          </div>
        </InlineConfirm>
      )}

      {editing && rules && (
        <div ref={editor} data-testid="targeting-editor">
          <TargetingRuleBuilder
            value={rules}
            onChange={setRules}
            suggestions={isVisualExperiment(experiment) ? [...COMMON_ATTRIBUTES, ...WEBSITE_SUGGESTIONS] : undefined}
          />
          {confirmingSave ? (
            // This stands in for the Save rules row, which comes back on Keep
            // editing: focus returns through Save rules' ref. While the save
            // runs both of that row's buttons are disabled, so nothing takes
            // focus until the answer: Edit (above) or SaveAlert (its own).
            <InlineConfirm
              label="Save rules while paused"
              describedBy={pausedTextId}
              onCancel={() => setConfirmingSave(false)}
              returnFocus={saveButton}
              fallbackFocus={editCancelButton}
              tone="warning"
              className="mt-3 rounded-lg border p-3"
              testId="targeting-paused-confirm"
            >
              <p id={pausedTextId} className="text-sm text-amber-900">
                {PAUSED_SAVE_NOTICE}
              </p>
              <div className="mt-3 flex gap-2">
                <button
                  type="button"
                  data-autofocus
                  onClick={() => setConfirmingSave(false)}
                  className="px-3 py-1.5 rounded-md text-sm font-medium text-slate-600 border border-slate-300 bg-white hover:bg-slate-50"
                  data-testid="targeting-paused-cancel"
                >
                  Keep editing
                </button>
                <button
                  type="button"
                  onClick={() => void send(true)}
                  className="px-3 py-1.5 rounded-md text-sm font-medium bg-amber-700 text-white hover:bg-amber-800"
                  data-testid="targeting-paused-yes"
                >
                  Save rules
                </button>
              </div>
            </InlineConfirm>
          ) : (
            <div className="mt-4 flex gap-2">
              <button
                ref={editCancelButton}
                type="button"
                onClick={cancelEdit}
                disabled={saving}
                className="px-3 py-1.5 rounded-md text-sm font-medium text-slate-600 border border-slate-300 bg-white hover:bg-slate-50 disabled:opacity-50"
                data-testid="targeting-cancel"
              >
                Cancel
              </button>
              <button
                ref={saveButton}
                type="button"
                onClick={onSave}
                disabled={saving}
                className="px-3 py-1.5 rounded-md text-sm font-medium bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50"
                data-testid="targeting-save"
              >
                {saving ? 'Saving…' : 'Save rules'}
              </button>
            </div>
          )}
        </div>
      )}

      {error && <SaveAlert error={error} />}

      {/* Always present, so the announcement is not lost to a live region that appears with its text. */}
      <p role="status" className={saved ? 'mt-3 text-sm text-green-700' : 'sr-only'} data-testid="targeting-saved">
        {saved}
      </p>
    </section>
  );
}
