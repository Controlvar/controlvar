import React, { useEffect, useId, useRef, useState } from 'react';
import { LibraryMetric } from '@/services/metricLibrary';
import { isKnownMetricType, MetricType, METRIC_TYPE_LABELS, unknownMetricLine } from '@/types/experiments';
import { changedHere } from '@/utils/metricLibrary';
import { parseWindowHours, WINDOW_HELP_BLANK, WINDOW_LABEL, windowHelp } from '@/utils/conversionWindow';
import {
  ACTION_LEGEND,
  BANDIT_NO_GUARDRAIL,
  GUARDRAIL_BOX_LABEL,
  isMeanMetricType,
  MEAN_METRIC_ALERT_ONLY,
  METRIC_ACTION_LABELS,
  METRIC_GUARDRAIL_ACTIONS,
  METRIC_MIN_USERS_LABEL,
  METRIC_THRESHOLD_LABEL,
  METRIC_WHAT_COUNTS,
  metricGuardrailForm,
  metricReadBack,
  parseMinUsers,
  parseThreshold,
  settingFrom,
} from '@/utils/guardrails';
import { ExperimentFormAction, FunnelStepField, MetricField, MetricFormData } from './formState';
import { FunnelStepsFields } from '../FunnelStepsFields';
import { FUNNEL_NO_GUARDRAIL, STEPS_LEGEND, stepsShown } from '@/utils/funnel';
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
  funnel: 'The share of users who complete each step in order. Its value is the share who reach the last step.',
};

function isStepField(field: MetricField): field is FunnelStepField {
  return field.startsWith('step_');
}

/** The test id (and so the element) of a metric row's field a refusal is about, to focus it. */
export function metricFieldTestId(field: MetricField, index: number): string {
  if (isStepField(field)) return `metric-${index}-${field.replace('_', '-')}`;
  const ids: Record<Exclude<MetricField, FunnelStepField>, string> = {
    name: 'metric-name',
    event_name: 'metric-event',
    metric_type: 'metric-type',
    is_primary: 'metric-primary',
    conversion_window_hours: 'metric-window',
    guardrail_on: 'metric-guardrail',
    guardrail_max_harm_percent: 'metric-guardrail-threshold',
    // The pause radio may be disabled; Alert only is what answers the refusal.
    guardrail_action: 'metric-guardrail-alert',
    guardrail_min_users: 'metric-guardrail-min-users',
  };
  return `${ids[field]}-${index}`;
}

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
  /**
   * A bandit experiment (#2218: the API refuses a guardrail on one): a row
   * offers no guardrail, only the line saying so; a row whose guardrail is
   * ticked keeps its box, so it can be unticked.
   */
  bandit?: boolean;
}

/** The metrics heading and one row per metric. The caller supplies the section. */
export function MetricsEditor({ metrics, dispatch, invalid = null, invalidDescribedBy, bandit = false }: MetricsEditorProps) {
  // One id per editor; each row's type hint suffixes its index.
  const hintBase = useId();
  const hintId = (index: number) => `${hintBase}-metric-type-hint-${index}`;
  const windowId = (index: number) => `${hintBase}-metric-window-${index}`;
  const windowHelpId = (index: number) => `${hintBase}-metric-window-help-${index}`;
  const guardrailBase = (index: number) => `${hintBase}-metric-guardrail-${index}`;
  // Why this metric can have no guardrail, or null: the experiment is a bandit, or the metric a funnel.
  const noGuardrail = (metric: MetricFormData) =>
    bandit ? BANDIT_NO_GUARDRAIL : metric.metric_type === 'funnel' ? FUNNEL_NO_GUARDRAIL : null;
  const refusedStep = (index: number) =>
    invalid !== null && invalidDescribedBy !== undefined && invalid.index === index && isStepField(invalid.field)
      ? { step: Number(invalid.field.slice('step_'.length)), describedBy: invalidDescribedBy }
      : null;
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
        definition: metric.definition ?? null,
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
        {metrics.map((metric, index) =>
          !isKnownMetricType(metric.metric_type) ? (
            // A type from a newer server: shown as the API sent it and not editable
            // (no select, no field), so it cannot be read as a conversion or saved over.
            <div
              key={index}
              className="p-3 rounded-lg border border-slate-200 bg-slate-50 space-y-1"
              data-testid={`metric-row-${index}`}
            >
              <p className="text-sm font-medium text-slate-800" data-testid={`metric-name-${index}`}>
                {metric.name}
              </p>
              <p className="font-mono text-xs text-slate-700" data-testid={`metric-event-${index}`}>
                {metric.event_name}
              </p>
              <p
                tabIndex={-1}
                className="text-sm text-slate-800"
                data-testid={`metric-type-${index}`}
                aria-describedby={refused(index, 'metric_type') ? invalidDescribedBy : undefined}
              >
                {unknownMetricLine(metric.metric_type)}
              </p>
            </div>
          ) : (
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
                {metric.metric_type !== 'funnel' && <input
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
                />}
                <select
                  name={`metric_type_${index}`}
                  value={metric.metric_type}
                  onChange={(e) =>
                    dispatch({ type: 'changeMetric', index, field: 'metric_type', value: e.target.value })
                  }
                  aria-label={`Metric ${index + 1} type`}
                  aria-invalid={refused(index, 'metric_type') ? true : undefined}
                  aria-describedby={
                    [METRIC_TYPE_HINTS[metric.metric_type] ? hintId(index) : '', refused(index, 'metric_type') ? invalidDescribedBy : '']
                      .filter(Boolean)
                      .join(' ') || undefined
                  }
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
              {metric.metric_type === 'funnel' && (
                <FunnelStepsFields
                  steps={stepsShown(metric.steps, metric.event_name)}
                  onChange={(steps) => dispatch({ type: 'changeMetric', index, field: 'steps', value: steps })}
                  legend={`Metric ${index + 1}: ${STEPS_LEGEND.toLowerCase()}`}
                  idBase={`${hintBase}-metric-${index}`}
                  testIdBase={`metric-${index}`}
                  inputClass={wizardInputClass}
                  invalid={refusedStep(index)}
                />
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
                {(noGuardrail(metric) === null || metricGuardrailForm(metric).on) && (
                  <label className="inline-flex items-center gap-1.5 text-xs text-slate-600">
                    <input
                      type="checkbox"
                      name={`metric_guardrail_${index}`}
                      checked={metricGuardrailForm(metric).on}
                      onChange={(e) =>
                        dispatch({ type: 'changeMetric', index, field: 'guardrail_on', value: e.target.checked })
                      }
                      aria-describedby={
                        [refused(index, 'guardrail_on') ? invalidDescribedBy : '', noGuardrail(metric) ? `${guardrailBase(index)}-none` : '']
                          .filter(Boolean)
                          .join(' ') || undefined
                      }
                      data-testid={`metric-guardrail-${index}`}
                    />
                    {GUARDRAIL_BOX_LABEL}
                  </label>
                )}
              </div>
              {noGuardrail(metric) !== null && (
                <p
                  id={`${guardrailBase(index)}-none`}
                  className="text-xs text-slate-600"
                  data-testid={bandit ? `metric-guardrail-bandit-${index}` : `metric-guardrail-none-${index}`}
                >
                  {noGuardrail(metric)}
                </p>
              )}
              {/* Revealed by the box, straight after it in the tab order. */}
              {noGuardrail(metric) === null && metricGuardrailForm(metric).on && (
                <GuardrailFields
                  index={index}
                  metric={metric}
                  dispatch={dispatch}
                  idBase={guardrailBase(index)}
                  refusalFor={(field) => (refused(index, field) ? invalidDescribedBy : undefined)}
                />
              )}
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
          ),
        )}
      </div>
    </>
  );
}

/**
 * A metric's guardrail (beta, #2218), shown while its box is ticked: the
 * threshold (blank until typed: required), the action (Alert only first and
 * preselected; Alert and pause disabled on a revenue, count, duration or
 * custom metric, and a stored pause there shown as stored and refused at
 * Save), the users each variant needs (1000), and a read-back of the rule
 * once the threshold reads. What counts is under the action choice. A refusal
 * marks its field as the window's does; a radio takes no aria-invalid.
 */
function GuardrailFields({
  index,
  metric,
  dispatch,
  idBase,
  refusalFor,
}: {
  index: number;
  metric: MetricFormData;
  dispatch: React.Dispatch<ExperimentFormAction>;
  idBase: string;
  /** The refusal's element id, when the refusal is about that field. */
  refusalFor: (field: MetricField) => string | undefined;
}) {
  const form = metricGuardrailForm(metric);
  const stored = metric.carried?.guardrail ?? undefined;
  const threshold = settingFrom(form.thresholdText, stored?.max_harm_percent, parseThreshold);
  const minUsers = settingFrom(form.minUsersText, stored?.min_users, parseMinUsers);
  const mean = isMeanMetricType(metric.metric_type);
  const thresholdId = `${idBase}-threshold`;
  const readBackId = `${idBase}-readback`;
  const countsId = `${idBase}-counts`;
  const meanId = `${idBase}-mean`;
  const usersId = `${idBase}-users`;
  const thresholdRefusal = refusalFor('guardrail_max_harm_percent');
  const actionRefusal = refusalFor('guardrail_action');
  const usersRefusal = refusalFor('guardrail_min_users');
  const readBack = threshold === null ? null : metricReadBack(metric.name, metric.lower_is_better === true, threshold, minUsers);
  return (
    <div className="space-y-2 rounded-md border border-slate-300 bg-white p-2" data-testid={`metric-guardrail-fields-${index}`}>
      <div className="space-y-1">
        <label htmlFor={thresholdId} className="block text-xs font-medium text-slate-700">
          {METRIC_THRESHOLD_LABEL}
        </label>
        <input
          id={thresholdId}
          type="text"
          inputMode="decimal"
          name={`metric_guardrail_threshold_${index}`}
          value={form.thresholdText}
          onChange={(e) =>
            dispatch({ type: 'changeMetric', index, field: 'guardrail_threshold_text', value: e.target.value })
          }
          className={`sm:max-w-[12rem] bg-white ${wizardInputClass}`}
          aria-describedby={[thresholdRefusal, readBack ? readBackId : ''].filter(Boolean).join(' ') || undefined}
          aria-invalid={thresholdRefusal ? true : undefined}
          data-testid={`metric-guardrail-threshold-${index}`}
        />
        {readBack && (
          <p id={readBackId} className="text-xs text-slate-600" data-testid={`metric-guardrail-readback-${index}`}>
            {readBack}
          </p>
        )}
      </div>
      <fieldset
        className="min-w-0 space-y-1"
        aria-describedby={[actionRefusal, mean ? meanId : '', countsId].filter(Boolean).join(' ')}
        data-testid={`metric-guardrail-actions-${index}`}
      >
        <legend className="text-xs font-medium text-slate-700">{ACTION_LEGEND}</legend>
        <div className="flex flex-wrap gap-x-4 gap-y-1">
          {METRIC_GUARDRAIL_ACTIONS.map((action) => (
            <label key={action} className="inline-flex items-center gap-1.5 text-xs text-slate-700">
              <input
                type="radio"
                name={`metric_guardrail_action_${index}`}
                value={action}
                checked={form.action === action}
                disabled={action !== 'alert' && mean}
                onChange={() => dispatch({ type: 'changeMetric', index, field: 'guardrail_action', value: action })}
                data-testid={`metric-guardrail-${action}-${index}`}
              />
              {METRIC_ACTION_LABELS[action]}
            </label>
          ))}
        </div>
        {mean && (
          <p id={meanId} className="text-xs text-slate-600" data-testid={`metric-guardrail-mean-${index}`}>
            {MEAN_METRIC_ALERT_ONLY}
          </p>
        )}
        <p id={countsId} className="text-xs text-slate-600" data-testid={`metric-guardrail-counts-${index}`}>
          {METRIC_WHAT_COUNTS}
        </p>
      </fieldset>
      <div className="space-y-1">
        <label htmlFor={usersId} className="block text-xs font-medium text-slate-700">
          {METRIC_MIN_USERS_LABEL}
        </label>
        <input
          id={usersId}
          type="text"
          inputMode="numeric"
          name={`metric_guardrail_min_users_${index}`}
          value={form.minUsersText}
          onChange={(e) =>
            dispatch({ type: 'changeMetric', index, field: 'guardrail_min_users_text', value: e.target.value })
          }
          className={`sm:max-w-[12rem] bg-white ${wizardInputClass}`}
          aria-describedby={usersRefusal}
          aria-invalid={usersRefusal ? true : undefined}
          data-testid={`metric-guardrail-min-users-${index}`}
        />
      </div>
    </div>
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
