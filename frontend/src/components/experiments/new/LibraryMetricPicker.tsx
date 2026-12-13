import React, { useEffect, useId, useRef, useState } from 'react';
import Link from 'next/link';
import { LibraryMetric, MetricLibraryService } from '@/services/metricLibrary';
import { EXPERIMENT_PICKER_WORDS, LibraryPickerWords, alreadyAdded } from '@/utils/metricLibrary';
import { smallInputClass } from './fieldStyles';

type PickerState =
  { kind: 'idle' } | { kind: 'loading' } | { kind: 'failed' } | { kind: 'ready'; items: LibraryMetric[] };

/** The experiment editor's id, and the stem of its parts' ids when no other is given. */
const EXPERIMENT_PICKER_ID = 'metric-library-picker';

const ROOT_CLASS = 'flex flex-wrap items-center gap-2';

interface LibraryMetricPickerProps {
  /** The experiment's rows as they stand: a library metric whose name is one of theirs is not offered again. */
  rows: readonly { name: string }[];
  /** Called with the library metric the user added. */
  onPick: (metric: LibraryMetric) => void;
  /** Which of the library metrics that are not archived it offers; every one when left out. */
  offered?: (metric: LibraryMetric) => boolean;
  /** Its words; the experiment editor's when left out. */
  words?: LibraryPickerWords;
  /**
   * Its id, and the stem of its parts' (`-open`, `-select`, `-add`, ...);
   * `metric-library-picker` when left out. Passed as `data-testid`, so the
   * caller's source holds the id as written.
   */
  'data-testid'?: string;
  /** Nothing can be added: the button and Add are disabled, and described by `describedBy`. */
  disabled?: boolean;
  describedBy?: string;
}

/**
 * "Add a metric from the library" (#2213, beta), beside "+ Add Metric"; with
 * other words and a filter, the rollout schedule form's "Fill a guardrail from
 * the library", beside "+ Add guardrail".
 *
 * Nothing is requested until the button is pressed: the form makes no call to
 * the metric library on its own. The first press loads the library's active
 * metrics (a failed load is tried again by the next press); then a labelled
 * select lists those it offers with an Add button, and focus moves to the
 * select. A library metric whose trimmed name equals a row's trimmed name,
 * exactly, is a disabled option that says so, which heads off the API's
 * refusal of two metrics with one name. A failed or empty library never
 * blocks adding a metric by hand.
 */
export function LibraryMetricPicker({
  rows,
  onPick,
  offered,
  words = EXPERIMENT_PICKER_WORDS,
  'data-testid': testId,
  disabled = false,
  describedBy,
}: LibraryMetricPickerProps) {
  const [state, setState] = useState<PickerState>({ kind: 'idle' });
  const [open, setOpen] = useState(false);
  const [chosen, setChosen] = useState('');
  const select = useRef<HTMLSelectElement>(null);
  const selectId = useId();
  const noteId = useId();
  const stem = testId ?? EXPERIMENT_PICKER_ID;
  const describedWhenDisabled = disabled ? describedBy : undefined;

  const load = async () => {
    setState({ kind: 'loading' });
    try {
      const list = await MetricLibraryService.list(false);
      const items = Array.isArray(list?.items) ? list.items.filter((m) => !m.archived) : [];
      setState({ kind: 'ready', items });
    } catch {
      setState({ kind: 'failed' });
    }
  };

  const press = () => {
    if (open && state.kind !== 'failed') {
      setOpen(false);
      return;
    }
    setOpen(true);
    if (state.kind === 'idle' || state.kind === 'failed') void load();
  };

  // The library metrics it offers, of those not archived.
  const shown = state.kind === 'ready' ? (offered ? state.items.filter(offered) : state.items) : [];
  const ready = shown.length > 0;
  useEffect(() => {
    if (open && ready) select.current?.focus();
  }, [open, ready]);

  const add = () => {
    if (disabled) return;
    const metric = shown.find((m) => m.id === chosen);
    if (!metric || alreadyAdded(metric.name, rows)) return;
    onPick(metric);
    setChosen('');
  };

  const body = (
    <>
      <button
        type="button"
        onClick={press}
        aria-expanded={open}
        disabled={disabled}
        aria-describedby={describedWhenDisabled}
        className={`text-sm text-blue-700 hover:text-blue-900 font-medium${disabled ? ' opacity-50 cursor-not-allowed' : ''}`}
        data-testid={`${stem}-open`}
      >
        {words.open}
      </button>
      {open && state.kind === 'loading' && (
        <p className="text-xs text-slate-600" role="status" data-testid={`${stem}-loading`}>
          Loading…
        </p>
      )}
      {open && state.kind === 'failed' && (
        <p className="text-xs text-slate-700" role="alert" data-testid={`${stem}-failed`}>
          {words.loadFailed}
        </p>
      )}
      {open && state.kind === 'ready' && state.items.length === 0 && (
        <p className="text-xs text-slate-700" data-testid={`${stem}-empty`}>
          {words.empty}{' '}
          <Link href="/experiments/metric-library" className="text-blue-700 underline">
            Open the metric library
          </Link>
          .
        </p>
      )}
      {open && state.kind === 'ready' && state.items.length > 0 && !ready && (
        <p className="text-xs text-slate-700" data-testid={`${stem}-none`}>
          {words.noneOffered}{' '}
          <Link href="/experiments/metric-library" className="text-blue-700 underline">
            Open the metric library
          </Link>
          .
        </p>
      )}
      {open && ready && (
        <div className="flex flex-wrap items-center gap-2">
          <label htmlFor={selectId} className="text-xs font-medium text-slate-700">
            Library metric
          </label>
          <select
            ref={select}
            id={selectId}
            value={chosen}
            onChange={(event) => setChosen(event.target.value)}
            aria-describedby={noteId}
            className={smallInputClass}
            data-testid={`${stem}-select`}
          >
            <option value="">Choose a library metric</option>
            {shown.map((metric) => {
              const added = alreadyAdded(metric.name, rows);
              return (
                <option key={metric.id} value={metric.id} disabled={added}>
                  {added ? `${metric.name} (already added)` : metric.name}
                </option>
              );
            })}
          </select>
          <button
            type="button"
            onClick={add}
            disabled={chosen === '' || disabled}
            aria-describedby={describedWhenDisabled}
            className="px-2 py-1 rounded border border-slate-300 bg-white text-sm text-slate-800 hover:bg-slate-50 disabled:opacity-50"
            data-testid={`${stem}-add`}
          >
            {words.add}
          </button>
          <span id={noteId} className="text-xs text-slate-600">
            {words.note}
          </span>
        </div>
      )}
    </>
  );

  // The experiment editor's id stays written out here: the dashboard and API
  // table's row for it finds the screen by that literal id in the source.
  return testId === undefined ? (
    <div className={ROOT_CLASS} data-testid="metric-library-picker">
      {body}
    </div>
  ) : (
    <div className={ROOT_CLASS} data-testid={testId}>
      {body}
    </div>
  );
}
