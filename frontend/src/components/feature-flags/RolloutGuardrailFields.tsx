import React, { useEffect, useState } from 'react';
import { LibraryMetricPicker } from '@/components/experiments/new/LibraryMetricPicker';
import type { LibraryMetric } from '@/services/metricLibrary';
import {
  ACTION_LEGEND,
  ADD_GUARDRAIL,
  EMPTY_ROLLOUT_GUARDRAIL,
  GUARDRAILS_TOO_MANY,
  offeredForRollout,
  parseMinUsers,
  parseThreshold,
  ROLLOUT_ACTION_LABELS,
  ROLLOUT_GUARDRAIL_ACTIONS,
  ROLLOUT_GUARDRAIL_TYPE_LINE,
  ROLLOUT_GUARDRAILS_LEGEND,
  ROLLOUT_GUARDRAILS_MAX,
  ROLLOUT_MIN_USERS_LABEL,
  ROLLOUT_THRESHOLD_LABEL,
  ROLLOUT_WHAT_COUNTS,
  RolloutGuardrailDraft,
  RolloutGuardrailField,
  rolloutGuardrailFromLibrary,
  rolloutReadBack,
  settingFrom,
} from '@/utils/guardrails';
import { ROLLOUT_PICKER_WORDS, fromLibraryLine } from '@/utils/metricLibrary';

/** The id of a guardrail's input in the schedule form, which a problem names to mark and focus it. */
export function guardrailInputId(idPrefix: string, index: number, field: RolloutGuardrailField): string {
  return `${idPrefix}-${index}-${field}`;
}

/** The id of "+ Add guardrail", which a refusal of an empty list focuses. */
export function addGuardrailId(idPrefix: string): string {
  return `${idPrefix}-add`;
}

const INPUT = 'mt-1 w-full rounded-md border border-slate-500 bg-white px-3 py-1.5 text-sm';
const REMOVE =
  'px-3 py-1.5 rounded-md text-sm font-medium border transition-colors disabled:opacity-50 disabled:cursor-not-allowed bg-white text-red-700 border-red-300 hover:bg-red-50';
const ADD =
  'px-3 py-1.5 rounded-md text-sm font-medium border transition-colors disabled:opacity-50 disabled:cursor-not-allowed bg-white text-slate-700 border-slate-300 hover:bg-slate-50';

interface RolloutGuardrailFieldsProps {
  idPrefix: string;
  drafts: RolloutGuardrailDraft[];
  onChange: (drafts: RolloutGuardrailDraft[]) => void;
  /** The refusal shown for an input id, if any. */
  problemFor: (inputId: string) => string | undefined;
  disabled: boolean;
  /** Below the list: the edit form's Save guardrails and its note. */
  children?: React.ReactNode;
}

/**
 * A rollout schedule's guardrails (beta, #2218) in the schedule form, between
 * "Schedule settings" and "Stages, in order": each one's name, event, the
 * one metric type (a fixed line), lower is better, threshold, action (Alert
 * only first and preselected) and the users each group needs (1000), with
 * "+ Add guardrail" up to 10. What counts and what a roll back does are
 * under each action choice. Nothing here sends anything: the create sends
 * the list with its stages, and the edit form's Save guardrails sends it all.
 *
 * Beside "+ Add guardrail", "Fill a guardrail from the library" (beta) lists
 * the metric library's conversion metrics with no conversion window, once it
 * is pressed, and adds a guardrail filled from the one picked (its name,
 * event and whether lower is better), with focus on its name. The guardrail
 * is a copy: "From the library" under it lasts while the form is open.
 */
export function RolloutGuardrailFields({ idPrefix, drafts, onChange, problemFor, disabled, children }: RolloutGuardrailFieldsProps) {
  const full = drafts.length >= ROLLOUT_GUARDRAILS_MAX;
  const change = (index: number, next: Partial<RolloutGuardrailDraft>) =>
    onChange(drafts.map((d, i) => (i === index ? { ...d, ...next } : d)));
  const maxId = `${idPrefix}-max`;
  // The guardrail a pick just added: focus goes to its name once it is rendered.
  const [focusIndex, setFocusIndex] = useState<number | null>(null);
  useEffect(() => {
    if (focusIndex !== null && drafts.length > focusIndex) {
      document.getElementById(guardrailInputId(idPrefix, focusIndex, 'name'))?.focus();
      setFocusIndex(null);
    }
  }, [focusIndex, drafts.length, idPrefix]);
  const fill = (metric: LibraryMetric) => {
    onChange([...drafts, rolloutGuardrailFromLibrary(metric)]);
    setFocusIndex(drafts.length);
  };
  return (
    <fieldset className="space-y-3" data-testid="rollout-guardrails-fieldset">
      <legend className="text-sm font-medium text-slate-800">{ROLLOUT_GUARDRAILS_LEGEND}</legend>
      {drafts.map((draft, index) => {
        const n = index + 1;
        const id = (field: RolloutGuardrailField) => guardrailInputId(idPrefix, index, field);
        const marks = (field: RolloutGuardrailField, also: string[] = []) => {
          const problem = problemFor(id(field));
          return {
            'aria-invalid': problem ? (true as const) : undefined,
            'aria-describedby': [...(problem ? [`${id(field)}-error`] : []), ...also].join(' ') || undefined,
          };
        };
        const error = (field: RolloutGuardrailField) => {
          const problem = problemFor(id(field));
          return problem ? (
            <p id={`${id(field)}-error`} className="mt-1 text-xs text-red-700">
              {problem}
            </p>
          ) : null;
        };
        const threshold = settingFrom(draft.threshold, draft.stored?.max_harm_percent, parseThreshold);
        const minUsers = settingFrom(draft.min_users, draft.stored?.min_users, parseMinUsers);
        const readBackId = `${id('threshold')}-readback`;
        const countsId = `${idPrefix}-${index}-counts`;
        const libraryLineId = `${id('name')}-library`;
        const actionProblem = problemFor(id('action'));
        return (
          <div
            key={index}
            role="group"
            aria-label={`Guardrail ${n}`}
            className="rounded-md border border-slate-200 bg-white p-3 space-y-2"
            data-testid="rollout-guardrail-fields"
          >
            <p className="text-sm font-medium text-slate-800">Guardrail {n}</p>
            {draft.fromLibrary !== undefined && (
              <p id={libraryLineId} className="text-xs text-slate-600" data-testid="rollout-guardrail-library-line">
                {fromLibraryLine(draft.fromLibrary)}
              </p>
            )}
            {/* One column below `sm` that cannot grow, as the schedule form's own grids
                (FORM_GRID in RolloutScheduleManager, #2708). */}
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div>
                <label htmlFor={id('name')} className="block text-sm font-medium text-slate-700">
                  Name
                </label>
                <input
                  id={id('name')}
                  type="text"
                  value={draft.name}
                  maxLength={100}
                  disabled={disabled}
                  onChange={(e) => change(index, { name: e.target.value })}
                  className={INPUT}
                  data-testid="rollout-guardrail-name"
                  {...marks('name', draft.fromLibrary !== undefined ? [libraryLineId] : [])}
                />
                {error('name')}
              </div>
              <div>
                <label htmlFor={id('event_name')} className="block text-sm font-medium text-slate-700">
                  Event name
                </label>
                <input
                  id={id('event_name')}
                  type="text"
                  value={draft.event_name}
                  maxLength={100}
                  disabled={disabled}
                  onChange={(e) => change(index, { event_name: e.target.value })}
                  className={`${INPUT} font-mono`}
                  data-testid="rollout-guardrail-event"
                  {...marks('event_name')}
                />
                {error('event_name')}
              </div>
            </div>
            <p className="text-xs text-slate-600">{ROLLOUT_GUARDRAIL_TYPE_LINE}</p>
            <label className="inline-flex items-center gap-1.5 text-sm text-slate-700">
              <input
                type="checkbox"
                checked={draft.lower_is_better}
                disabled={disabled}
                onChange={(e) => change(index, { lower_is_better: e.target.checked })}
                data-testid="rollout-guardrail-lower-is-better"
              />
              Lower is better
            </label>
            <div>
              <label htmlFor={id('threshold')} className="block text-sm font-medium text-slate-700">
                {ROLLOUT_THRESHOLD_LABEL}
              </label>
              <input
                id={id('threshold')}
                type="text"
                inputMode="decimal"
                value={draft.threshold}
                disabled={disabled}
                onChange={(e) => change(index, { threshold: e.target.value })}
                className={`${INPUT} sm:max-w-[12rem]`}
                data-testid="rollout-guardrail-threshold"
                {...marks('threshold', threshold !== null ? [readBackId] : [])}
              />
              {error('threshold')}
              {threshold !== null && (
                <p id={readBackId} className="mt-1 text-xs text-slate-600" data-testid="rollout-guardrail-readback">
                  {rolloutReadBack(draft.event_name, draft.lower_is_better, threshold, minUsers)}
                </p>
              )}
            </div>
            <fieldset
              className="min-w-0 space-y-1"
              aria-describedby={[actionProblem ? `${id('action')}-error` : '', countsId].filter(Boolean).join(' ')}
              data-testid="rollout-guardrail-actions"
            >
              <legend className="text-sm font-medium text-slate-700">{ACTION_LEGEND}</legend>
              <div className="flex flex-wrap gap-x-4 gap-y-1">
                {ROLLOUT_GUARDRAIL_ACTIONS.map((action) => (
                  <label key={action} className="inline-flex items-center gap-1.5 text-sm text-slate-700">
                    <input
                      type="radio"
                      id={action === 'alert' ? id('action') : undefined}
                      name={`${idPrefix}-${index}-action`}
                      value={action}
                      checked={draft.action === action}
                      disabled={disabled}
                      onChange={() => change(index, { action })}
                      data-testid={`rollout-guardrail-${action}`}
                    />
                    {ROLLOUT_ACTION_LABELS[action]}
                  </label>
                ))}
              </div>
              {error('action')}
              <p id={countsId} className="text-xs text-slate-600" data-testid="rollout-guardrail-counts">
                {ROLLOUT_WHAT_COUNTS}
              </p>
            </fieldset>
            <div>
              <label htmlFor={id('min_users')} className="block text-sm font-medium text-slate-700">
                {ROLLOUT_MIN_USERS_LABEL}
              </label>
              <input
                id={id('min_users')}
                type="text"
                inputMode="numeric"
                value={draft.min_users}
                disabled={disabled}
                onChange={(e) => change(index, { min_users: e.target.value })}
                className={`${INPUT} sm:max-w-[12rem]`}
                data-testid="rollout-guardrail-min-users"
                {...marks('min_users')}
              />
              {error('min_users')}
            </div>
            <button
              type="button"
              onClick={() => onChange(drafts.filter((_, i) => i !== index))}
              disabled={disabled}
              className={REMOVE}
              data-testid="rollout-guardrail-remove"
            >
              Remove guardrail {n}
              {draft.name.trim() ? ` (${draft.name.trim()})` : ''}
            </button>
          </div>
        );
      })}
      <div>
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
          <button
            type="button"
            id={addGuardrailId(idPrefix)}
            onClick={() => onChange([...drafts, { ...EMPTY_ROLLOUT_GUARDRAIL }])}
            disabled={disabled || full}
            aria-describedby={full ? maxId : undefined}
            className={ADD}
            data-testid="rollout-guardrail-add"
          >
            {ADD_GUARDRAIL}
          </button>
          <LibraryMetricPicker
            rows={drafts}
            onPick={fill}
            offered={offeredForRollout}
            words={ROLLOUT_PICKER_WORDS}
            data-testid="rollout-guardrail-library-picker"
            disabled={disabled || full}
            describedBy={full ? maxId : undefined}
          />
        </div>
        {full && (
          <p id={maxId} className="mt-1 text-xs text-slate-600">
            {GUARDRAILS_TOO_MANY}
          </p>
        )}
      </div>
      {children}
    </fieldset>
  );
}
