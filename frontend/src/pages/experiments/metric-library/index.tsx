import React, { useCallback, useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import { useRouter } from 'next/router';
import { DemoNote } from '@/components/DemoNote';
import { PageTitle } from '@/components/PageTitle';
import { LibraryMetricForm } from '@/components/experiments/LibraryMetricForm';
import { useOptionalAuth } from '@/contexts/AuthContext';
import { useDemoMode } from '@/contexts/AuthConfigContext';
import { useEffectivePermissions } from '@/contexts/EffectivePermissionsContext';
import { LibraryMetric, MetricLibraryService } from '@/services/metricLibrary';
import { METRIC_TYPE_LABELS } from '@/types/experiments';
import { FUNNEL_NOT_SAVED_CREATE, funnelLabel } from '@/utils/funnel';
import { windowText } from '@/utils/conversionWindow';
import { DEMO_EXPERIMENTS_ACTION } from '@/utils/demoMode';
import { canCreateExperiment } from '@/utils/experimentPermissions';
import {
  FieldProblems,
  LIBRARY_COPY,
  LibraryDraft,
  LibraryFilter,
  NEW_LIBRARY_DRAFT,
  createBody,
  stepsNotSaved,
  fieldRefusals,
  isRefusal,
  libraryErrorCopy,
  usedByText,
} from '@/utils/metricLibrary';

type ListState =
  | { kind: 'loading' }
  | { kind: 'refused' }
  | { kind: 'error'; message: string }
  | { kind: 'loaded'; items: LibraryMetric[]; total: number };

const FILTERS: Array<{ value: LibraryFilter; label: string }> = [
  { value: 'active', label: 'Active' },
  { value: 'archived', label: 'Archived' },
];

const CELL = 'px-4 py-3 text-slate-700';
const HEAD = 'text-left px-4 py-3 text-slate-700 font-medium';

/**
 * The metric library (#2213, beta): the list, and "New library metric".
 *
 * Every role that reads experiments reads the list; a user who may create
 * experiments (`canCreateExperiment`: the role, a custom role or a grant) also
 * creates one. Anyone else is told who can change it. No request is sent
 * before the session has resolved. `metric-library-page`, the capability
 * table's witness, marks only the loaded list (empty or not), never loading,
 * refused or error.
 */
export default function MetricLibraryPage() {
  const router = useRouter();
  const auth = useOptionalAuth();
  const { effective } = useEffectivePermissions();
  const demo = useDemoMode();
  const user = auth?.user ?? null;
  const mayCreate = user !== null && canCreateExperiment(user, effective);

  const [state, setState] = useState<ListState>({ kind: 'loading' });
  const [filter, setFilter] = useState<LibraryFilter>('active');
  const [creating, setCreating] = useState(false);
  const [busy, setBusy] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);
  const [fieldProblems, setFieldProblems] = useState<FieldProblems>({});
  const newButton = useRef<HTMLButtonElement>(null);
  const [returnFocus, setReturnFocus] = useState(false);

  const load = useCallback(async () => {
    setState({ kind: 'loading' });
    try {
      const list = await MetricLibraryService.list(true);
      const items = Array.isArray(list?.items) ? list.items : [];
      setState({ kind: 'loaded', items, total: typeof list?.total === 'number' ? list.total : items.length });
    } catch (err) {
      setState(isRefusal(err) ? { kind: 'refused' } : { kind: 'error', message: libraryErrorCopy('list', err) });
    }
  }, []);

  useEffect(() => {
    if (user !== null) void load();
  }, [user, load]);

  useEffect(() => {
    if (returnFocus && !creating) {
      newButton.current?.focus();
      setReturnFocus(false);
    }
  }, [returnFocus, creating]);

  const create = async (draft: LibraryDraft) => {
    setBusy(true);
    setCreateError(null);
    setFieldProblems({});
    try {
      const body = createBody(draft);
      const created = await MetricLibraryService.create(body);
      if (stepsNotSaved(body, created)) {
        setCreateError(FUNNEL_NOT_SAVED_CREATE);
        setBusy(false);
        return;
      }
      await router.push(`/experiments/metric-library/${created.id}`);
    } catch (err) {
      const refused = fieldRefusals(err);
      if (Object.keys(refused).length > 0) setFieldProblems(refused);
      else setCreateError(libraryErrorCopy('save', err));
      setBusy(false);
    }
  };

  const loaded = state.kind === 'loaded';
  const items = state.kind === 'loaded' ? state.items : [];
  const shown = items.filter((metric) => (filter === 'archived' ? metric.archived : !metric.archived));

  return (
    <div className="flex-1 bg-slate-50">
      <PageTitle title={LIBRARY_COPY.title} />
      <div className="max-w-5xl mx-auto px-4 sm:px-6 lg:px-8 py-8 space-y-6">
        <Link href="/experiments" className="text-sm text-blue-700 underline">
          ← Experiments
        </Link>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h1 id="metric-library-heading" className="text-2xl font-bold text-slate-900">
            {LIBRARY_COPY.title}
          </h1>
          {loaded &&
            !creating &&
            (demo ? (
              <DemoNote action={DEMO_EXPERIMENTS_ACTION} className="text-sm text-slate-600 max-w-md" />
            ) : (
              mayCreate && (
                <button
                  ref={newButton}
                  type="button"
                  onClick={() => {
                    setCreateError(null);
                    setFieldProblems({});
                    setCreating(true);
                  }}
                  className="inline-flex items-center gap-2 px-4 py-2 bg-blue-600 text-white text-sm font-medium rounded-lg hover:bg-blue-700"
                  data-testid="new-library-metric-btn"
                >
                  New library metric
                </button>
              )
            ))}
        </div>
        <p className="text-sm text-slate-700" data-testid="metric-library-intro">
          {LIBRARY_COPY.intro}
        </p>

        {(user === null || state.kind === 'loading') && (
          <p className="text-sm text-slate-600" role="status" data-testid="metric-library-loading">
            Loading…
          </p>
        )}

        {user !== null && state.kind === 'refused' && (
          <p
            className="rounded-lg border border-slate-200 bg-white p-4 text-sm text-slate-700"
            data-testid="metric-library-refused"
          >
            {LIBRARY_COPY.refused}
          </p>
        )}

        {user !== null && state.kind === 'error' && (
          <div
            role="alert"
            className="rounded-lg bg-red-50 border border-red-200 p-4 text-sm text-red-800"
            data-testid="metric-library-error"
          >
            {state.message}
          </div>
        )}

        {state.kind === 'loaded' && (
          <div className="space-y-4" data-testid="metric-library-page">
            {creating && (
              <LibraryMetricForm
                idPrefix="new-library-metric"
                heading="New library metric"
                submitLabel="Create library metric"
                initial={NEW_LIBRARY_DRAFT}
                busy={busy}
                error={createError}
                fieldProblems={fieldProblems}
                onSubmit={(draft) => void create(draft)}
                onCancel={() => {
                  setCreating(false);
                  setCreateError(null);
                  setFieldProblems({});
                  setReturnFocus(true);
                }}
              />
            )}

            <div
              className="flex flex-wrap gap-2"
              role="group"
              aria-label="Show"
              data-testid="metric-library-filter"
            >
              {FILTERS.map((f) => (
                <button
                  key={f.value}
                  type="button"
                  aria-pressed={filter === f.value}
                  onClick={() => setFilter(f.value)}
                  className={`px-3 py-1.5 rounded-full text-sm font-medium transition-colors ${
                    filter === f.value
                      ? 'bg-blue-600 text-white'
                      : 'bg-white text-slate-700 border border-slate-300 hover:bg-slate-50'
                  }`}
                  data-testid={`metric-library-filter-${f.value}`}
                >
                  {f.label}
                </button>
              ))}
            </div>

            {shown.length === 0 ? (
              <p
                className="rounded-lg border border-slate-200 bg-white p-6 text-center text-sm text-slate-700"
                data-testid="metric-library-empty"
              >
                {filter === 'archived' ? LIBRARY_COPY.emptyArchived : LIBRARY_COPY.empty}
              </p>
            ) : (
              <div
                role="region"
                aria-labelledby="metric-library-heading"
                tabIndex={0}
                className="overflow-x-auto rounded-lg border border-slate-200 bg-white focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
              >
                <table className="w-full text-sm" data-testid="metric-library-table">
                  <thead className="border-b border-slate-200">
                    <tr>
                      <th scope="col" className={HEAD}>
                        Name
                      </th>
                      <th scope="col" className={HEAD}>
                        Event
                      </th>
                      <th scope="col" className={HEAD}>
                        Type
                      </th>
                      <th scope="col" className={HEAD}>
                        Lower is better
                      </th>
                      <th scope="col" className={HEAD}>
                        Window
                      </th>
                      <th scope="col" className={HEAD}>
                        Used by
                      </th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {shown.map((metric) => (
                      <tr key={metric.id} data-testid="library-metric-row">
                        <td className="px-4 py-3">
                          <Link
                            href={`/experiments/metric-library/${metric.id}`}
                            className="font-medium text-blue-700 underline"
                            data-testid="library-metric-link"
                          >
                            {metric.name}
                          </Link>
                        </td>
                        <td className={`${CELL} font-mono`}>{metric.event_name}</td>
                        <td className={CELL}>
                          {funnelLabel(metric.definition) ?? METRIC_TYPE_LABELS[metric.metric_type] ?? metric.metric_type}
                        </td>
                        <td className={CELL}>{metric.lower_is_better ? 'Yes' : 'No'}</td>
                        <td className={CELL}>
                          {metric.conversion_window_hours === null
                            ? 'None'
                            : windowText(metric.conversion_window_hours)}
                        </td>
                        <td className="px-4 py-3">
                          <Link
                            href={`/experiments/metric-library/${metric.id}`}
                            className="text-blue-700 underline"
                            data-testid="library-metric-used-by"
                          >
                            {usedByText(metric.experiment_count)}
                          </Link>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            {state.total > items.length && (
              <p className="text-sm text-slate-700" data-testid="metric-library-truncated">
                Showing {items.length.toLocaleString('en-US')} of {state.total.toLocaleString('en-US')} library
                metrics.
              </p>
            )}

            {!demo && !mayCreate && (
              <p className="text-sm text-slate-700" data-testid="metric-library-read-only">
                {LIBRARY_COPY.readOnlyList}
              </p>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
