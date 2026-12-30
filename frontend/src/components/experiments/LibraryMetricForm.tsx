import React, { useEffect, useRef, useState } from 'react';
import { LibraryMetricField } from '@/services/metricLibrary';
import {
  isKnownMetricType,
  MetricType,
  METRIC_TYPE_LABELS,
  UNKNOWN_LIBRARY_SAVE_REFUSAL,
  unknownMetricLine,
} from '@/types/experiments';
import { WINDOW_LABEL, parseWindowHours } from '@/utils/conversionWindow';
import {
  FieldProblems,
  LIBRARY_COPY,
  LIBRARY_EVENT_MAX,
  LIBRARY_NAME_MAX,
  LibraryDraft,
  draftProblems,
  firstProblem,
  libraryWindowHelp,
  problemStep,
} from '@/utils/metricLibrary';
import { STEPS_LEGEND, stepsShown } from '@/utils/funnel';
import { FunnelStepsFields } from './FunnelStepsFields';
import { METRIC_TYPE_HINTS } from './new/MetricsEditor';

/**
 * The library metric's fields (#2213, beta), shared by "New library metric" on
 * the list page and "Edit" on its own page. It checks the draft before
 * anything is sent; the caller sends the request and passes back what failed:
 * a refusal at a field (`fieldProblems`, from a 422), which the form marks
 * `aria-invalid` and focuses, or one fixed sentence (`error`, the 409's among
 * them) in a focused alert.
 */
export interface LibraryMetricFormProps {
  idPrefix: string;
  heading: string;
  submitLabel: string;
  initial: LibraryDraft;
  busy: boolean;
  /** The fixed copy of the last failed request, if any. */
  error: string | null;
  /** The API's refusals, by field, from the last failed request. */
  fieldProblems?: FieldProblems;
  onSubmit: (draft: LibraryDraft) => void;
  onCancel: () => void;
  /** Called whenever a field is changed, so the caller can drop what it captured from an earlier submit. */
  onChange?: () => void;
}

const FIELD = 'mt-1 w-full rounded-md border border-slate-500 bg-white px-3 py-1.5 text-sm text-slate-900';
const METRIC_TYPES = Object.keys(METRIC_TYPE_LABELS) as MetricType[];

export function LibraryMetricForm({
  idPrefix,
  heading,
  submitLabel,
  initial,
  busy,
  error,
  fieldProblems,
  onSubmit,
  onCancel,
  onChange,
}: LibraryMetricFormProps) {
  const [draft, setDraft] = useState<LibraryDraft>(initial);
  const [problems, setProblems] = useState<FieldProblems>({});
  const refs = useRef<Partial<Record<LibraryMetricField, HTMLElement | null>>>({});
  const errorRef = useRef<HTMLDivElement>(null);
  const stepsRef = useRef<HTMLDivElement>(null);

  // What the form refuses: its own checks, then what the API refused last.
  const shown: FieldProblems = { ...fieldProblems, ...problems };

  useEffect(() => {
    refs.current.name?.focus();
  }, []);

  useEffect(() => {
    if (error) errorRef.current?.focus();
  }, [error]);

  useEffect(() => {
    if (!fieldProblems) return;
    const first = firstProblem(fieldProblems);
    if (first === 'definition') focusStep(0);
    else if (first) refs.current[first]?.focus();
  }, [fieldProblems]);

  /** Focus a funnel's step box, from 0. */
  function focusStep(step: number) {
    stepsRef.current?.querySelectorAll<HTMLInputElement>('input')[step]?.focus();
  }

  const id = (field: string) => `${idPrefix}-${field}`;
  const errorId = (field: string) => `${idPrefix}-${field}-error`;
  const describe = (field: LibraryMetricField, ...more: string[]) =>
    [shown[field] ? errorId(field) : undefined, ...more].filter(Boolean).join(' ') || undefined;
  const set = (changes: Partial<LibraryDraft>) => {
    setDraft({ ...draft, ...changes });
    onChange?.();
  };

  // A type from a newer server: shown as sent, nothing editable, nothing saved.
  const unknownType = !isKnownMetricType(draft.metric_type);

  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    if (unknownType) return;
    const found = draftProblems(draft);
    setProblems(found);
    const first = firstProblem(found);
    if (first) {
      if (first === 'definition') focusStep(problemStep(draft));
      else refs.current[first]?.focus();
      return;
    }
    onSubmit(draft);
  };

  const typed = parseWindowHours(draft.window);
  const windowHelp = !typed.ok
    ? null
    : typed.hours === null
      ? LIBRARY_COPY.windowBlankHelp
      : libraryWindowHelp(typed.hours);

  const fieldError = (field: LibraryMetricField) =>
    shown[field] ? (
      <p id={errorId(field)} className="mt-1 text-xs text-red-700" data-testid={`library-metric-${field}-error`}>
        {shown[field]}
      </p>
    ) : null;

  return (
    <form
      onSubmit={submit}
      aria-labelledby={id('heading')}
      noValidate
      className="rounded-lg border border-slate-200 bg-white p-4 space-y-3"
      data-testid="library-metric-form"
    >
      <h2 id={id('heading')} className="text-base font-semibold text-slate-900">
        {heading}
      </h2>
      {Object.keys(shown).length > 0 && (
        <p role="alert" className="text-sm text-red-700" data-testid="library-metric-form-problem">
          {LIBRARY_COPY.checkField}
        </p>
      )}
      <fieldset disabled={unknownType} className="min-w-0 space-y-3 border-0 p-0 m-0">
      <div>
        <label htmlFor={id('name')} className="block text-sm font-medium text-slate-700">
          Name
        </label>
        <input
          ref={(el) => {
            refs.current.name = el;
          }}
          id={id('name')}
          type="text"
          value={draft.name}
          maxLength={LIBRARY_NAME_MAX}
          aria-invalid={shown.name ? true : undefined}
          aria-describedby={describe('name')}
          onChange={(event) => set({ name: event.target.value })}
          className={FIELD}
          data-testid="library-metric-name"
        />
        {fieldError('name')}
      </div>
      <div>
        <label htmlFor={id('description')} className="block text-sm font-medium text-slate-700">
          Description (optional)
        </label>
        <textarea
          ref={(el) => {
            refs.current.description = el;
          }}
          id={id('description')}
          value={draft.description}
          rows={2}
          aria-invalid={shown.description ? true : undefined}
          aria-describedby={describe('description')}
          onChange={(event) => set({ description: event.target.value })}
          className={FIELD}
          data-testid="library-metric-description"
        />
        {fieldError('description')}
      </div>
      {draft.metric_type !== 'funnel' && <div>
        <label htmlFor={id('event')} className="block text-sm font-medium text-slate-700">
          Event name
        </label>
        <input
          ref={(el) => {
            refs.current.event_name = el;
          }}
          id={id('event')}
          type="text"
          value={draft.event_name}
          maxLength={LIBRARY_EVENT_MAX}
          aria-invalid={shown.event_name ? true : undefined}
          aria-describedby={describe('event_name')}
          onChange={(event) => set({ event_name: event.target.value })}
          className={`${FIELD} font-mono`}
          data-testid="library-metric-event"
        />
        {fieldError('event_name')}
      </div>}
      <div>
        {unknownType ? (
          <span className="block text-sm font-medium text-slate-700">Type</span>
        ) : (
          <label htmlFor={id('type')} className="block text-sm font-medium text-slate-700">
            Type
          </label>
        )}
        {unknownType ? (
          <p className="mt-1 text-sm text-slate-800" data-testid="library-metric-type-unknown">
            {unknownMetricLine(draft.metric_type)}
          </p>
        ) : (
        <select
          ref={(el) => {
            refs.current.metric_type = el;
          }}
          id={id('type')}
          value={draft.metric_type}
          aria-invalid={shown.metric_type ? true : undefined}
          aria-describedby={describe('metric_type', id('type-hint'))}
          onChange={(event) => set({ metric_type: event.target.value as MetricType })}
          className={FIELD}
          data-testid="library-metric-type"
        >
          {METRIC_TYPES.map((value) => (
            <option key={value} value={value}>
              {METRIC_TYPE_LABELS[value]}
            </option>
          ))}
        </select>
        )}
        {fieldError('metric_type')}
        {!unknownType && (
          <p id={id('type-hint')} className="mt-1 text-xs text-slate-600" data-testid="library-metric-type-hint">
            {METRIC_TYPE_HINTS[draft.metric_type]}
          </p>
        )}
      </div>
      {draft.metric_type === 'funnel' && (
        <div ref={stepsRef}>
          <FunnelStepsFields
            steps={stepsShown(draft.steps, draft.event_name)}
            onChange={(steps) => set({ steps })}
            legend={STEPS_LEGEND}
            idBase={id('funnel')}
            testIdBase="library-metric"
            inputClass="w-full rounded-md border border-slate-500 px-3 py-1.5 text-sm text-slate-900"
            invalid={shown.definition ? { step: problemStep(draft), describedBy: errorId('definition') } : null}
          />
          {fieldError('definition')}
        </div>
      )}
      <div>
        <label className="inline-flex items-center gap-1.5 text-sm text-slate-700">
          <input
            ref={(el) => {
              refs.current.lower_is_better = el;
            }}
            type="checkbox"
            checked={draft.lower_is_better}
            aria-invalid={shown.lower_is_better ? true : undefined}
            aria-describedby={describe('lower_is_better')}
            onChange={(event) => set({ lower_is_better: event.target.checked })}
            data-testid="library-metric-lower-is-better"
          />
          Lower is better (for example errors or uninstalls)
        </label>
        {fieldError('lower_is_better')}
      </div>
      <div>
        <label htmlFor={id('window')} className="block text-sm font-medium text-slate-700">
          {WINDOW_LABEL}
        </label>
        <input
          ref={(el) => {
            refs.current.conversion_window_hours = el;
          }}
          id={id('window')}
          type="text"
          inputMode="numeric"
          value={draft.window}
          aria-invalid={shown.conversion_window_hours ? true : undefined}
          aria-describedby={describe('conversion_window_hours', windowHelp ? id('window-help') : '')}
          onChange={(event) => set({ window: event.target.value })}
          className={`${FIELD} sm:max-w-[12rem]`}
          data-testid="library-metric-window"
        />
        {fieldError('conversion_window_hours')}
        {windowHelp && (
          <p
            id={id('window-help')}
            className="mt-1 text-xs text-slate-600"
            data-testid="library-metric-window-help"
          >
            {windowHelp}
          </p>
        )}
      </div>
      </fieldset>
      {error && (
        <div
          ref={errorRef}
          tabIndex={-1}
          role="alert"
          className="rounded-lg bg-red-50 border border-red-200 p-3 text-sm text-red-800"
          data-testid="library-metric-form-error"
        >
          {error}
        </div>
      )}
      {unknownType && (
        <p id={id('unknown-why')} className="text-sm text-slate-800" data-testid="library-metric-unknown-why">
          {UNKNOWN_LIBRARY_SAVE_REFUSAL}
        </p>
      )}
      <div className="flex gap-2">
        <button
          type="submit"
          disabled={busy || unknownType}
          aria-describedby={unknownType ? id('unknown-why') : undefined}
          className="px-3 py-1.5 rounded-md text-sm font-medium bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50"
          data-testid="library-metric-submit"
        >
          {busy ? 'Saving…' : submitLabel}
        </button>
        <button
          type="button"
          onClick={onCancel}
          disabled={busy}
          className="px-3 py-1.5 rounded-md text-sm font-medium text-slate-700 border border-slate-300 bg-white hover:bg-slate-50"
          data-testid="library-metric-cancel"
        >
          Cancel
        </button>
      </div>
    </form>
  );
}
