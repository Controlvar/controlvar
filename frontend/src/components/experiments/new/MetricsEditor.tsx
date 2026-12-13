import React, { useEffect, useId, useRef, useState } from 'react';
import { LibraryMetric } from '@/services/metricLibrary';
import { MetricType, METRIC_TYPE_LABELS } from '@/types/experiments';
import { changedHere } from '@/utils/metricLibrary';
import { parseWindowHours, WINDOW_HELP_BLANK, WINDOW_LABEL, windowHelp } from '@/utils/conversionWindow';
import { ExperimentFormAction, MetricField, MetricFormData } from './formState';
import { smallInputClass, wizardInputClass } from './fieldStyles';
import { LibraryMetricPicker } from './LibraryMetricPicker';

const METRIC_TYPES: Array<{ value: MetricType; label: string }> = (
  Object.keys(METRIC_TYPE_LABELS) as MetricType[]
).map((value) => ({ value, label: METRIC_TYPE_LABELS[value] }));

/**
 * What the results report for each metric type, under its select (#439).
 * The duration line names the trap: a duration is time per assigned user, so
 * it is not the time one event takes.
 */
export const METRIC_TYPE_HINTS: Record<MetricType, string> = {
  conversion: 'The share of users who send the event.',
  revenue:
    "Revenue per user: each user's event values added up, 0 for a user with none. No currency is read.",
  count:
    "Events per user: how many times each user sends the event, 0 for a user with none. The event's value is not read.",
  duration:
    "Duration per user: each user's event values added up (time spent, say), 0 for a user with none. " +
    'Not the time one event takes, such as page load: a variant whose users send the event less ' +
    'often reads as less time.',
  custom: "Value per user: each user's event values added up, 0 for a user with none.",
};

interface MetricsEditorProps {
  metrics: MetricFormData[];
  dispatch: React.Dispatch<ExperimentFormAction>;
  /**
   * The field a refusal shown elsewhere is about, and that refusal's element
   * id. The field then carries `aria-describedby` pointing at it, and a text
   * field `aria-invalid` too. Unset in guided setup, which renders as before,
   * except for a refused conversion window (#1934), which every view marks.
   */
  invalid?: { index: number; field: MetricField } | null;
  invalidDescribedBy?: string;
}

/** The metrics heading and one row per metric. The caller supplies the section. */
export function MetricsEditor({ metrics, dispatch, invalid = null, invalidDescribedBy }: MetricsEditorProps) {
  // One id per editor; each row's type hint suffixes its index.
  const hintBase = useId();
  const hintId = (index: number) => `${hintBase}-metric-type-hint-${index}`;
  const windowId = (index: number) => `${hintBase}-metric-window-${index}`;
  const windowHelpId = (index: number) => `${hintBase}-metric-window-help-${index}`;
  const nameInputs = useRef<Record<number, HTMLInputElement | null>>({});
  // The row a pick just added: focus goes to its name once it is rendered.
  const [focusRow, setFocusRow] = useState<number | null>(null);
  useEffect(() => {
    if (focusRow !== null && metrics.length > focusRow) {
      nameInputs.current[focusRow]?.focus();
      setFocusRow(null);
    }
  }, [focusRow, metrics.length]);
  const pick = (metric: LibraryMetric) => {
    dispatch({
      type: 'pickLibraryMetric',
      pick: {
        library_metric_id: metric.id,
        name: metric.name,
        description: metric.description,
        event_name: metric.event_name,
        metric_type: metric.metric_type,
        lower_is_better: metric.lower_is_better,
        conversion_window_hours: metric.conversion_window_hours,
      },
    });
    setFocusRow(metrics.length);
  };
  const libraryId = (index: number) => `${hintBase}-metric-library-${index}`;
  const refused = (index: number, field: MetricField) =>
    invalid !== null && invalidDescribedBy !== undefined && invalid.index === index && invalid.field === field;
  // A radio takes no aria-invalid; it is described by the refusal only.
  const marks = (index: number, field: 'name' | 'event_name' | 'is_primary') =>
    invalid && invalidDescribedBy && invalid.index === index && invalid.field === field
      ? {
          ...(field === 'is_primary' ? {} : { 'aria-invalid': true as const }),
          'aria-describedby': invalidDescribedBy,
        }
      : {};
  return (
    <>
      <div className="flex items-center justify-between">
        <div>
          <h2 className="text-base font-semibold text-slate-800">Metrics</h2>
          <p className="text-xs text-slate-500 mt-0.5">
            Conversions are matched by <span className="font-mono">event_name</span> from{' '}
            <span className="font-mono">/tracking/track</span>. One metric is primary.
          </p>
        </div>
        <div className="flex flex-wrap items-center justify-end gap-x-4 gap-y-2">
          <LibraryMetricPicker rows={metrics} onPick={pick} />
          <button
            type="button"
            onClick={() => dispatch({ type: 'addMetric' })}
            className="text-sm text-blue-600 hover:text-blue-800 font-medium"
            data-testid="add-metric"
          >
            + Add Metric
          </button>
        </div>
      </div>

      <div className="space-y-3">
        {metrics.map((metric, index) => (
          <div
            key={index}
            className="flex gap-3 items-start p-3 rounded-lg border border-slate-200 bg-slate-50"
            data-testid={`metric-row-${index}`}
          >
            <div className="flex-1 space-y-2">
              <div className="flex flex-col sm:flex-row gap-2">
                <input
                  ref={(el) => {
                    nameInputs.current[index] = el;
                  }}
                  type="text"
                  name={`metric_name_${index}`}
                  value={metric.name}
                  onChange={(e) =>
                    dispatch({ type: 'changeMetric', index, field: 'name', value: e.target.value })
                  }
                  placeholder="Metric name"
                  aria-label={`Metric ${index + 1} name`}
                  className={`flex-1 ${smallInputClass}`}
                  data-testid={`metric-name-${index}`}
                  {...marks(index, 'name')}
                  aria-describedby={
                    [metric.fromLibrary ? libraryId(index) : undefined, refused(index, 'name') ? invalidDescribedBy : undefined]
                      .filter(Boolean)
                      .join(' ') || undefined
                  }
                />
                <input
                  type="text"
                  name={`metric_event_${index}`}
                  value={metric.event_name}
                  onChange={(e) =>
                    dispatch({ type: 'changeMetric', index, field: 'event_name', value: e.target.value })
                  }
                  placeholder="event_name (e.g. purchase)"
                  aria-label={`Metric ${index + 1} event name`}
                  className={`flex-1 font-mono ${smallInputClass}`}
                  data-testid={`metric-event-${index}`}
                  {...marks(index, 'event_name')}
                />
                <select
                  name={`metric_type_${index}`}
                  value={metric.metric_type}
                  onChange={(e) =>
                    dispatch({ type: 'changeMetric', index, field: 'metric_type', value: e.target.value })
                  }
                  aria-label={`Metric ${index + 1} type`}
                  aria-describedby={METRIC_TYPE_HINTS[metric.metric_type] ? hintId(index) : undefined}
                  className={smallInputClass}
                  data-testid={`metric-type-${index}`}
                >
                  {METRIC_TYPES.map((t) => (
                    <option key={t.value} value={t.value}>
                      {t.label}
                    </option>
                  ))}
                </select>
              </div>
              {metric.fromLibrary && (
                <p
                  id={libraryId(index)}
                  className="text-xs text-slate-600"
                  data-testid={`metric-library-line-${index}`}
                >
                  From the library: {metric.fromLibrary.name}.
                  {changedHere(metric).length > 0 && (
                    <span data-testid={`metric-library-changed-${index}`}>
                      {' '}
                      Changed here: {changedHere(metric).join(', ')}.
                    </span>
                  )}
                </p>
              )}
              {METRIC_TYPE_HINTS[metric.metric_type] && (
                <p
                  id={hintId(index)}
                  className="text-xs text-slate-600"
                  data-testid={`metric-type-hint-${index}`}
                >
                  {METRIC_TYPE_HINTS[metric.metric_type]}
                </p>
              )}
              <div className="flex flex-wrap gap-x-4 gap-y-1">
                <label className="inline-flex items-center gap-1.5 text-xs text-slate-600">
                  <input
                    type="radio"
                    name="primary_metric"
                    checked={metric.is_primary}
                    onChange={() => dispatch({ type: 'setPrimary', index })}
                    data-testid={`metric-primary-${index}`}
                    {...marks(index, 'is_primary')}
                  />
                  Primary metric
                </label>
                {/* A fall is the improvement for errors or uninstalls: the
                    winner and the recommendation read it from this. */}
                <label className="inline-flex items-center gap-1.5 text-xs text-slate-600">
                  <input
                    type="checkbox"
                    name={`metric_lower_is_better_${index}`}
                    checked={metric.lower_is_better === true}
                    onChange={(e) =>
                      dispatch({
                        type: 'changeMetric',
                        index,
                        field: 'lower_is_better',
                        value: e.target.checked,
                      })
                    }
                    data-testid={`metric-lower-is-better-${index}`}
                  />
                  Lower is better (for example errors or uninstalls)
                </label>
              </div>
              <WindowField
                index={index}
                metric={metric}
                dispatch={dispatch}
                id={windowId(index)}
                helpId={windowHelpId(index)}
                refusalId={refused(index, 'conversion_window_hours') ? invalidDescribedBy : undefined}
              />
            </div>
            {metrics.length > 1 && (
              <button
                type="button"
                onClick={() => dispatch({ type: 'removeMetric', index })}
                className="text-red-400 hover:text-red-600 text-sm mt-1"
                data-testid={`remove-metric-${index}`}
                aria-label="Remove metric"
              >
                &times;
              </button>
            )}
          </div>
        ))}
      </div>
    </>
  );
}

/**
 * A metric's conversion window in hours (beta, #1934): blank by default, which
 * sends none. The help under it says what the number means in days, so 7
 * typed for seven days reads as 7 hours; it is not a live region. A refusal
 * marks it `aria-invalid` and describes it first. The border and focus ring
 * are guided setup's (`wizardInputClass`): the row's `smallInputClass` border
 * is under 3:1 on the row's slate-50.
 */
function WindowField({
  index,
  metric,
  dispatch,
  id,
  helpId,
  refusalId,
}: {
  index: number;
  metric: MetricFormData;
  dispatch: React.Dispatch<ExperimentFormAction>;
  id: string;
  helpId: string;
  /** The refusal's element id, when the refusal is about this box. */
  refusalId?: string;
}) {
  const typed = parseWindowHours(metric.conversion_window_text);
  // Nothing while the text cannot be saved: Next or Save says why.
  const help = !typed.ok ? null : typed.hours === null ? WINDOW_HELP_BLANK : windowHelp(typed.hours);
  const describedBy = [refusalId, help ? helpId : undefined].filter(Boolean).join(' ');
  return (
    <div className="space-y-1">
      <label htmlFor={id} className="block text-xs font-medium text-slate-700">
        {WINDOW_LABEL}
      </label>
      <input
        id={id}
        type="text"
        inputMode="numeric"
        name={`metric_window_${index}`}
        value={metric.conversion_window_text ?? ''}
        onChange={(e) =>
          dispatch({ type: 'changeMetric', index, field: 'conversion_window_text', value: e.target.value })
        }
        className={`sm:max-w-[12rem] bg-white ${wizardInputClass}`}
        data-testid={`metric-window-${index}`}
        aria-describedby={describedBy || undefined}
        aria-invalid={refusalId ? true : undefined}
      />
      {help && (
        <p id={helpId} className="text-xs text-slate-600" data-testid={`metric-window-help-${index}`}>
          {help}
        </p>
      )}
    </div>
  );
}
