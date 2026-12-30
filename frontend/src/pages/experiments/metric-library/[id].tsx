import React, { useCallback, useEffect, useId, useRef, useState } from 'react';
import Link from 'next/link';
import { useRouter } from 'next/router';
import { DemoNote } from '@/components/DemoNote';
import { PageTitle } from '@/components/PageTitle';
import { readsAllAuditLogs } from '@/components/admin/audit/access';
import { LibraryMetricForm } from '@/components/experiments/LibraryMetricForm';
import { InlineConfirm } from '@/components/ui/InlineConfirm';
import { useOptionalAuth } from '@/contexts/AuthContext';
import { useDemoMode } from '@/contexts/AuthConfigContext';
import { useEffectivePermissions } from '@/contexts/EffectivePermissionsContext';
import { AdminService } from '@/services/admin';
import {
  LibraryMetric,
  LibraryMetricChanges,
  LibraryMetricUses,
  MetricLibraryService,
} from '@/services/metricLibrary';
import { METRIC_TYPE_LABELS, experimentStatusLabel } from '@/types/experiments';
import { funnelSteps } from '@/utils/funnel';
import { parseApiTimestamp } from '@/utils/apiTimestamp';
import { windowText } from '@/utils/conversionWindow';
import { DEMO_EXPERIMENTS_ACTION } from '@/utils/demoMode';
import { canChangeExperiment } from '@/utils/experimentPermissions';
import {
  FieldProblems,
  LIBRARY_COPY,
  LibraryDraft,
  archiveConfirm,
  changesBody,
  draftOf,
  fieldRefusals,
  fieldWords,
  isRefusal,
  libraryErrorCopy,
  measuringDiffs,
  restoreConfirm,
  saveConfirm,
  stepsNotSaved,
} from '@/utils/metricLibrary';

type MetricState =
  | { kind: 'loading' }
  | { kind: 'refused' }
  | { kind: 'error'; message: string }
  | { kind: 'loaded'; metric: LibraryMetric };

type UsesState =
  { kind: 'loading' } | { kind: 'error'; message: string } | { kind: 'loaded'; uses: LibraryMetricUses };

const BUTTON =
  'px-3 py-1.5 rounded-md text-sm font-medium border transition-colors disabled:opacity-50 disabled:cursor-not-allowed';
const SECONDARY = `${BUTTON} bg-white text-slate-700 border-slate-300 hover:bg-slate-50`;
const DANGER = `${BUTTON} bg-white text-red-700 border-red-300 hover:bg-red-50`;
const PRIMARY = `${BUTTON} bg-blue-600 text-white border-blue-600 hover:bg-blue-700`;

/**
 * One library metric (#2213, beta): its fields, who last changed it, the
 * experiments that use it, and, for a user who may change experiments, Edit,
 * Archive and Restore.
 *
 * "Last changed at" is the metric's own `updated_at`, shown to everyone. "by"
 * comes from the newest audit entry, with that entry's own time so the two
 * always belong together, and is shown only to a user whose audit
 * reads cover everyone's entries: for anyone else the audit answers with their
 * own entries only, and a name from it would be false. Saving a library metric
 * that experiments use asks first, in the page; nothing is sent by asking.
 */
export default function MetricLibraryMetricPage() {
  const router = useRouter();
  const rawId = router.query.id;
  const id = typeof rawId === 'string' && rawId !== '' ? rawId : null;
  const auth = useOptionalAuth();
  const { effective } = useEffectivePermissions();
  const demo = useDemoMode();
  const user = auth?.user ?? null;
  const mayChange = user !== null && canChangeExperiment(user, effective);
  const readsEveryone = user !== null && readsAllAuditLogs(user, effective);

  const [state, setState] = useState<MetricState>({ kind: 'loading' });
  const [usesState, setUsesState] = useState<UsesState>({ kind: 'loading' });
  const [changedBy, setChangedBy] = useState<{ email: string; at: string } | null>(null);
  const [editing, setEditing] = useState(false);
  const [pending, setPending] = useState<LibraryMetricChanges | null>(null);
  const [confirm, setConfirm] = useState<'archive' | 'restore' | null>(null);
  const [busy, setBusy] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [fieldProblems, setFieldProblems] = useState<FieldProblems>({});
  const [actionError, setActionError] = useState<string | null>(null);
  const [returnFocus, setReturnFocus] = useState(false);

  const editButton = useRef<HTMLButtonElement>(null);
  const errorRef = useRef<HTMLDivElement>(null);
  const archiveTextId = useId();
  const saveTextId = useId();

  const loadUses = useCallback(async (libraryMetricId: string) => {
    try {
      setUsesState({ kind: 'loaded', uses: await MetricLibraryService.uses({ libraryMetricId }) });
    } catch (err) {
      setUsesState({ kind: 'error', message: libraryErrorCopy('uses', err) });
    }
  }, []);

  useEffect(() => {
    if (user === null || id === null) return;
    let current = true;
    setState({ kind: 'loading' });
    setUsesState({ kind: 'loading' });
    MetricLibraryService.get(id).then(
      (metric) => {
        if (!current) return;
        setState({ kind: 'loaded', metric });
        void loadUses(id);
      },
      (err) => {
        if (!current) return;
        setState(isRefusal(err) ? { kind: 'refused' } : { kind: 'error', message: libraryErrorCopy('load', err) });
      },
    );
    return () => {
      current = false;
    };
  }, [user, id, loadUses]);

  // The newest entry of this library metric's audit trail, for a user who reads everyone's.
  const updatedAt = state.kind === 'loaded' ? state.metric.updated_at : null;
  useEffect(() => {
    if (!readsEveryone || id === null || updatedAt === null) return;
    let current = true;
    AdminService.listAuditLogs({ entity_type: 'library_metric', entity_id: id, limit: 1 }).then(
      (page) => {
        const entry = page?.items?.[0];
        const email = entry?.user_email;
        const at = entry?.timestamp;
        if (current) {
          setChangedBy(typeof email === 'string' && email !== '' && typeof at === 'string' ? { email, at } : null);
        }
      },
      () => undefined,
    );
    return () => {
      current = false;
    };
  }, [readsEveryone, id, updatedAt]);

  useEffect(() => {
    if (actionError) errorRef.current?.focus();
  }, [actionError]);

  useEffect(() => {
    if (returnFocus && !editing) {
      editButton.current?.focus();
      setReturnFocus(false);
    }
  }, [returnFocus, editing]);

  const send = async (metric: LibraryMetric, changes: LibraryMetricChanges): Promise<LibraryMetric | null> => {
    setBusy(true);
    try {
      const updated = await MetricLibraryService.update(metric.id, changes);
      setState({ kind: 'loaded', metric: updated });
      void loadUses(metric.id);
      const notSaved = stepsNotSaved(changes, updated);
      if (notSaved !== null) {
        setFormError(notSaved);
        setPending(null);
        return null;
      }
      return updated;
    } catch (err) {
      if ('archived' in changes) {
        setActionError(libraryErrorCopy(changes.archived ? 'archive' : 'restore', err));
      } else {
        const refused = fieldRefusals(err);
        if (Object.keys(refused).length > 0) setFieldProblems(refused);
        else setFormError(libraryErrorCopy('save', err));
        setPending(null);
      }
      return null;
    } finally {
      setBusy(false);
    }
  };

  const submitEdit = async (metric: LibraryMetric, draft: LibraryDraft) => {
    setFormError(null);
    setFieldProblems({});
    const changes = changesBody(metric, draft);
    if (Object.keys(changes).length === 0) {
      setEditing(false);
      setReturnFocus(true);
      return;
    }
    // Experiments keep their own copy; the question is asked before anything is sent.
    if (metric.experiment_count > 0) {
      setPending(changes);
      return;
    }
    if (await send(metric, changes)) {
      setEditing(false);
      setReturnFocus(true);
    }
  };

  const confirmSave = async (metric: LibraryMetric) => {
    if (busy || pending === null) return;
    const changes = pending;
    if (await send(metric, changes)) {
      setPending(null);
      setEditing(false);
      setReturnFocus(true);
    }
  };

  const setArchived = async (metric: LibraryMetric, archived: boolean) => {
    if (busy) return;
    setActionError(null);
    await send(metric, { archived });
    setConfirm(null);
  };

  const metric = state.kind === 'loaded' ? state.metric : null;
  const steps = funnelSteps(metric?.definition);
  const refused = state.kind === 'refused';

  return (
    <div className="flex-1 bg-slate-50">
      <PageTitle title={metric?.name ?? LIBRARY_COPY.title} />
      <div className="max-w-5xl mx-auto px-4 sm:px-6 lg:px-8 py-8 space-y-6">
        <Link href="/experiments/metric-library" className="text-sm text-blue-700 underline">
          ← {LIBRARY_COPY.title}
        </Link>

        {(user === null || state.kind === 'loading') && (
          <p className="text-sm text-slate-600" role="status" data-testid="library-metric-loading">
            Loading…
          </p>
        )}
        {refused && (
          <p
            className="rounded-lg border border-slate-200 bg-white p-4 text-sm text-slate-700"
            data-testid="library-metric-refused"
          >
            {LIBRARY_COPY.refused}
          </p>
        )}
        {state.kind === 'error' && (
          <div
            role="alert"
            className="rounded-lg bg-red-50 border border-red-200 p-4 text-sm text-red-800"
            data-testid="library-metric-error"
          >
            {state.message}
          </div>
        )}

        {metric && (
          <div className="space-y-6" data-testid="library-metric-page">
            <div className="flex flex-wrap items-center gap-3">
              <h1 className="text-2xl font-bold text-slate-900" data-testid="library-metric-heading">
                {metric.name}
              </h1>
              {metric.archived && (
                <span
                  className="inline-flex items-center px-2 py-0.5 rounded-full text-xs font-medium bg-slate-200 text-slate-800"
                  data-testid="library-metric-archived"
                >
                  Archived
                </span>
              )}
            </div>

            {editing && !demo ? (
              <>
                <LibraryMetricForm
                  idPrefix="edit-library-metric"
                  heading="Edit library metric"
                  submitLabel="Save changes"
                  initial={draftOf(metric)}
                  busy={busy}
                  error={formError}
                  fieldProblems={fieldProblems}
                  onSubmit={(draft) => void submitEdit(metric, draft)}
                  onChange={() => setPending(null)}
                  onCancel={() => {
                    setEditing(false);
                    setPending(null);
                    setFormError(null);
                    setFieldProblems({});
                    setReturnFocus(true);
                  }}
                />
                {pending !== null && (
                  <InlineConfirm
                    label="Confirm save"
                    describedBy={saveTextId}
                    onCancel={() => setPending(null)}
                    busy={busy}
                    tone="warning"
                    className="rounded-lg border p-3 space-y-3"
                    testId="library-metric-save-confirm"
                  >
                    <p id={saveTextId} className="text-sm text-amber-900">
                      {saveConfirm(metric.name, metric.experiment_count)}
                    </p>
                    <div className="flex gap-2">
                      <button
                        type="button"
                        data-autofocus
                        className={SECONDARY}
                        onClick={() => setPending(null)}
                        data-testid="library-metric-save-cancel"
                      >
                        Keep editing
                      </button>
                      <button
                        type="button"
                        className={PRIMARY}
                        aria-disabled={busy || undefined}
                        onClick={() => void confirmSave(metric)}
                        data-testid="library-metric-save-yes"
                      >
                        Save changes
                      </button>
                    </div>
                  </InlineConfirm>
                )}
              </>
            ) : (
              <section className="rounded-lg border border-slate-200 bg-white p-6 space-y-3">
                <dl className="grid gap-x-6 gap-y-3 text-sm sm:grid-cols-2" data-testid="library-metric-fields">
                  <div className="sm:col-span-2">
                    <dt className="font-medium text-slate-700">Description</dt>
                    <dd className="text-slate-800" data-testid="library-metric-description-view">
                      {metric.description ? metric.description : 'None'}
                    </dd>
                  </div>
                  <div>
                    <dt className="font-medium text-slate-700">{steps ? 'Steps' : 'Event'}</dt>
                    <dd className="font-mono text-slate-800">
                      {steps ? (
                        <ol className="list-decimal pl-5" data-testid="library-metric-steps-view">
                          {steps.map((step, i) => (
                            <li key={i}>{step}</li>
                          ))}
                        </ol>
                      ) : (
                        metric.event_name
                      )}
                    </dd>
                  </div>
                  <div>
                    <dt className="font-medium text-slate-700">Type</dt>
                    <dd className="text-slate-800">
                      {METRIC_TYPE_LABELS[metric.metric_type] ?? metric.metric_type}
                    </dd>
                  </div>
                  <div>
                    <dt className="font-medium text-slate-700">Lower is better</dt>
                    <dd className="text-slate-800">{metric.lower_is_better ? 'Yes' : 'No'}</dd>
                  </div>
                  <div>
                    <dt className="font-medium text-slate-700">Conversion window</dt>
                    <dd className="text-slate-800">
                      {metric.conversion_window_hours === null
                        ? 'None'
                        : windowText(metric.conversion_window_hours)}
                    </dd>
                  </div>
                </dl>
                <p className="text-sm text-slate-700" data-testid="library-metric-changed">
                  Last changed at{' '}
                  {parseApiTimestamp(readsEveryone && changedBy ? changedBy.at : metric.updated_at).toLocaleString()}
                  {readsEveryone && changedBy ? ` by ${changedBy.email}` : ''}.
                </p>
              </section>
            )}

            <section
              className="rounded-lg border border-slate-200 bg-white p-6 space-y-2"
              data-testid="library-metric-uses"
            >
              <h2 className="text-lg font-semibold text-slate-900">Used by</h2>
              {usesState.kind === 'loading' && <p className="text-sm text-slate-600">Loading…</p>}
              {usesState.kind === 'error' && (
                <p role="alert" className="text-sm text-red-800" data-testid="library-metric-uses-error">
                  {usesState.message}
                </p>
              )}
              {usesState.kind === 'loaded' && usesState.uses.items.length === 0 && (
                <p className="text-sm text-slate-700" data-testid="library-metric-uses-none">
                  {LIBRARY_COPY.noUses}
                </p>
              )}
              {usesState.kind === 'loaded' && usesState.uses.items.length > 0 && (
                <ul className="text-sm list-disc pl-5 space-y-1" data-testid="library-metric-uses-list">
                  {usesState.uses.items.map((use) => {
                    const differs = measuringDiffs(use.differing_fields);
                    return (
                      <li key={use.metric_id} data-testid="library-metric-use">
                        <Link href={`/experiments/${use.experiment_id}`} className="text-blue-700 underline">
                          {use.experiment_name}
                        </Link>{' '}
                        ({experimentStatusLabel(use.experiment_status)})
                        {differs.length > 0 && (
                          <span className="text-slate-700" data-testid="library-metric-use-differs">
                            {' '}
                            Differs: {differs.map(fieldWords).join(', ')}
                          </span>
                        )}
                      </li>
                    );
                  })}
                </ul>
              )}
              {usesState.kind === 'loaded' && usesState.uses.total > usesState.uses.items.length && (
                <p className="text-sm text-slate-700">
                  Showing {usesState.uses.items.length.toLocaleString('en-US')} of{' '}
                  {usesState.uses.total.toLocaleString('en-US')} uses.
                </p>
              )}
            </section>

            <section className="space-y-3" data-testid="library-metric-manage">
              {demo ? (
                <DemoNote action={DEMO_EXPERIMENTS_ACTION} className="text-sm text-slate-600" />
              ) : mayChange ? (
                <>
                  <div className="flex flex-wrap gap-2">
                    {!editing && !metric.archived && (
                      <button
                        ref={editButton}
                        type="button"
                        className={SECONDARY}
                        onClick={() => {
                          setFormError(null);
                          setFieldProblems({});
                          setConfirm(null);
                          setEditing(true);
                        }}
                        data-testid="library-metric-edit"
                      >
                        Edit
                      </button>
                    )}
                    {!metric.archived && confirm === null && (
                      <button
                        type="button"
                        className={DANGER}
                        onClick={() => {
                          setActionError(null);
                          setConfirm('archive');
                        }}
                        data-testid="library-metric-archive"
                      >
                        Archive
                      </button>
                    )}
                    {metric.archived && confirm === null && (
                      <button
                        type="button"
                        className={SECONDARY}
                        onClick={() => {
                          setActionError(null);
                          setConfirm('restore');
                        }}
                        data-testid="library-metric-restore"
                      >
                        Restore
                      </button>
                    )}
                  </div>
                  {confirm !== null && (
                    <InlineConfirm
                      label={confirm === 'archive' ? 'Confirm Archive' : 'Confirm Restore'}
                      describedBy={archiveTextId}
                      onCancel={() => setConfirm(null)}
                      busy={busy}
                      tone="warning"
                      className="rounded-lg border p-3 space-y-3"
                      testId="library-metric-confirm"
                    >
                      <p id={archiveTextId} className="text-sm text-amber-900">
                        {confirm === 'archive'
                          ? archiveConfirm(metric.name, metric.experiment_count)
                          : restoreConfirm(metric.name)}
                      </p>
                      <div className="flex gap-2">
                        <button
                          type="button"
                          data-autofocus
                          className={SECONDARY}
                          onClick={() => setConfirm(null)}
                          data-testid="library-metric-confirm-cancel"
                        >
                          Cancel
                        </button>
                        <button
                          type="button"
                          className={confirm === 'archive' ? DANGER : PRIMARY}
                          aria-disabled={busy || undefined}
                          onClick={() => void setArchived(metric, confirm === 'archive')}
                          data-testid="library-metric-confirm-yes"
                        >
                          {confirm === 'archive' ? 'Archive' : 'Restore'}
                        </button>
                      </div>
                    </InlineConfirm>
                  )}
                </>
              ) : (
                <p className="text-sm text-slate-700" data-testid="library-metric-read-only">
                  {LIBRARY_COPY.readOnly}
                </p>
              )}
              {actionError && (
                <div
                  ref={errorRef}
                  tabIndex={-1}
                  role="alert"
                  className="rounded-lg bg-red-50 border border-red-200 p-3 text-sm text-red-800"
                  data-testid="library-metric-action-error"
                >
                  {actionError}
                </div>
              )}
            </section>
          </div>
        )}
      </div>
    </div>
  );
}
