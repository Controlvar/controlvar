import React, { useEffect, useId, useRef, useState } from 'react';
import Link from 'next/link';
import { LibraryMetric, MetricLibraryService } from '@/services/metricLibrary';
import { LIBRARY_COPY, alreadyAdded } from '@/utils/metricLibrary';
import { smallInputClass } from './fieldStyles';

type PickerState =
  { kind: 'idle' } | { kind: 'loading' } | { kind: 'failed' } | { kind: 'ready'; items: LibraryMetric[] };

interface LibraryMetricPickerProps {
  /** The experiment's rows as they stand: a library metric whose name is one of theirs is not offered again. */
  rows: readonly { name: string }[];
  /** Called with the library metric the user added. */
  onPick: (metric: LibraryMetric) => void;
}

/**
 * "Add a metric from the library" (#2213, beta), beside "+ Add Metric".
 *
 * Nothing is requested until the button is pressed: the form makes no call to
 * the metric library on its own. The first press loads the library's active
 * metrics (a failed load is tried again by the next press); then a labelled
 * select lists them with an Add button, and focus moves to the select. A
 * library metric whose trimmed name equals a row's trimmed name, exactly, is
 * a disabled option that says so, which heads off the API's refusal of two
 * metrics with one name. A failed or empty library never blocks adding a
 * metric by hand.
 */
export function LibraryMetricPicker({ rows, onPick }: LibraryMetricPickerProps) {
  const [state, setState] = useState<PickerState>({ kind: 'idle' });
  const [open, setOpen] = useState(false);
  const [chosen, setChosen] = useState('');
  const select = useRef<HTMLSelectElement>(null);
  const selectId = useId();
  const noteId = useId();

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

  const ready = state.kind === 'ready' && state.items.length > 0;
  useEffect(() => {
    if (open && ready) select.current?.focus();
  }, [open, ready]);

  const add = () => {
    if (state.kind !== 'ready') return;
    const metric = state.items.find((m) => m.id === chosen);
    if (!metric || alreadyAdded(metric.name, rows)) return;
    onPick(metric);
    setChosen('');
  };

  return (
    <div className="flex flex-wrap items-center gap-2" data-testid="metric-library-picker">
      <button
        type="button"
        onClick={press}
        aria-expanded={open}
        className="text-sm text-blue-700 hover:text-blue-900 font-medium"
        data-testid="metric-library-picker-open"
      >
        Add a metric from the library
      </button>
      {open && state.kind === 'loading' && (
        <p className="text-xs text-slate-600" role="status" data-testid="metric-library-picker-loading">
          Loading…
        </p>
      )}
      {open && state.kind === 'failed' && (
        <p className="text-xs text-slate-700" role="alert" data-testid="metric-library-picker-failed">
          {LIBRARY_COPY.pickerLoadFailed}
        </p>
      )}
      {open && state.kind === 'ready' && state.items.length === 0 && (
        <p className="text-xs text-slate-700" data-testid="metric-library-picker-empty">
          {LIBRARY_COPY.pickerEmpty}{' '}
          <Link href="/experiments/metric-library" className="text-blue-700 underline">
            Open the metric library
          </Link>
          .
        </p>
      )}
      {open && ready && state.kind === 'ready' && (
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
            data-testid="metric-library-picker-select"
          >
            <option value="">Choose a library metric</option>
            {state.items.map((metric) => {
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
            disabled={chosen === ''}
            className="px-2 py-1 rounded border border-slate-300 bg-white text-sm text-slate-800 hover:bg-slate-50 disabled:opacity-50"
            data-testid="metric-library-picker-add"
          >
            Add
          </button>
          <span id={noteId} className="text-xs text-slate-600">
            Adding copies it into this experiment.
          </span>
        </div>
      )}
    </div>
  );
}
