import React, { useCallback, useEffect, useId, useRef, useState } from 'react';
import Link from 'next/link';
import { ItemHistoryLink } from '@/components/audit/ItemHistoryLink';
import { useRouter } from 'next/router';
import { PageTitle } from '@/components/PageTitle';
import { InlineConfirm } from '@/components/ui/InlineConfirm';
import { BanditWeightHistory } from '@/components/experiments/BanditWeightHistory';
import { BanditWeightsSection } from '@/components/experiments/BanditWeightsSection';
import { ExperimentManageSection } from '@/components/experiments/ExperimentManageSection';
import { ExperimentNotesSection } from '@/components/experiments/ExperimentNotesSection';
import { ExperimentVarianceReductionSection } from '@/components/experiments/ExperimentVarianceReductionSection';
import { ExperimentSequentialSection } from '@/components/experiments/ExperimentSequentialSection';
import { ExperimentActivationSection } from '@/components/experiments/ExperimentActivationSection';
import { ExperimentDecisionCriteriaSection } from '@/components/experiments/ExperimentDecisionCriteriaSection';
import { LibraryMetricLines, useLibraryLinks } from '@/components/experiments/LibraryMetricLines';
import { TargetingSection } from '@/components/experiments/TargetingSection';
import { VisualPagesSection, type VisualSectionStatus } from '@/components/experiments/VisualPagesSection';
import { START_CONFIRM_COPY, VisualStartConfirm } from '@/components/experiments/VisualStartConfirm';
import { isVisualExperiment } from '@/components/experiments/visualDraft';
import { ApiKeyRouteHint } from '@/components/experiments/ApiKeyRouteHint';
import WarehouseAnalysisSection from '@modules/components/warehouse/runs/WarehouseAnalysisSection';
import { useAuth } from '@/contexts/AuthContext';
import { EligibilityUser, useExperimentEligibility } from '@/hooks/useExperimentEligibility';
import { useSegmentList } from '@/hooks/useSegmentList';
import { BALANCE_RESULTS_LINK, balanceSummary } from '@/components/experiments/new/balanceWithin';
import { isApiError } from '@/services/api';
import { ExperimentsService } from '@/services/experiments';
import { MutualExclusionGroup } from '@/types/eligibility';
import { holdoutLabel } from '@/utils/holdouts';
import {
  Experiment,
  ExperimentStatus,
  METRIC_TYPE_LABELS,
  MetricType,
  OPTIMIZATION_TYPE_LABELS,
  OptimizationType,
  experimentStatusColor,
  experimentStatusLabel,
  experimentTypeLabel,
} from '@/types/experiments';
import { canChangeExperiment, canCreateExperiment } from '@/utils/experimentPermissions';
import { UNARCHIVE_REFUSED, offersUnarchive, unarchiveErrorMessage } from '@/utils/experimentUnarchive';
import { useEffectivePermissions } from '@/contexts/EffectivePermissionsContext';
import { useDemoMode } from '@/contexts/AuthConfigContext';
import { DemoNote } from '@/components/DemoNote';
import { DEMO_EXPERIMENTS_ACTION } from '@/utils/demoMode';
import { correctionName, formatConfidence } from '@/components/results/shared/analysisSettings';
import { parseApiTimestamp } from '@/utils/apiTimestamp';
import { windowPageLine } from '@/utils/conversionWindow';
import { GuardrailState, shownTime } from '@/components/guardrails/GuardrailState';
import { funnelLabel, funnelSteps, stepsLine } from '@/utils/funnel';
import { experimentActedLine, isMeanMetricType, meanReadingLine, metricGuardrailLine } from '@/utils/guardrails';

/** Lifecycle transitions exposed per status (mirrors the backend guards). */
export type LifecycleAction = 'start' | 'pause' | 'complete' | 'archive' | 'unarchive';

export const ACTIONS_BY_STATUS: Record<ExperimentStatus, LifecycleAction[]> = {
  draft: ['start'],
  active: ['pause', 'complete'],
  paused: ['start', 'complete'],
  completed: ['archive'],
  archived: ['unarchive'],
};


const ACTION_BUTTON =
  'px-4 py-2 rounded-lg text-sm font-medium transition-colors disabled:opacity-50 disabled:cursor-not-allowed';

const ACTION_META: Record<
  LifecycleAction,
  { label: string; pending: string; className: string; confirm?: string }
> = {
  start: {
    label: 'Start',
    pending: 'Starting…',
    className: 'bg-green-700 text-white hover:bg-green-800',
  },
  pause: {
    label: 'Pause',
    pending: 'Pausing…',
    className: 'bg-white text-slate-700 border border-slate-300 hover:bg-slate-50',
  },
  complete: {
    label: 'Complete',
    pending: 'Completing…',
    className: 'bg-blue-600 text-white hover:bg-blue-700',
    confirm: 'Complete this experiment? Assignment stops and the status cannot be reverted.',
  },
  archive: {
    label: 'Archive',
    pending: 'Archiving…',
    className: 'bg-white text-slate-700 border border-slate-300 hover:bg-slate-50',
    confirm: 'Archive this experiment? Its status becomes Archived. Unarchive brings it back as Completed.',
  },
  unarchive: {
    label: 'Unarchive',
    pending: 'Unarchiving…',
    className: 'bg-white text-slate-700 border border-slate-300 hover:bg-slate-50',
    confirm:
      'Unarchive this experiment? It comes back Completed: every user gets the control variant, and its results read as before.',
  },
};

function formatDate(value: string | null | undefined): string {
  if (!value) return '—';
  const d = parseApiTimestamp(value);
  return Number.isNaN(d.getTime()) ? value : d.toLocaleString();
}

/**
 * The traffic algorithm of an adaptive experiment in words, or null for a
 * fixed split (or none given). An algorithm this page does not know is shown
 * as the API names it rather than hidden.
 */
export function algorithmLabel(optimizationType: string | null | undefined): string | null {
  if (!optimizationType || optimizationType === 'fixed') return null;
  return OPTIMIZATION_TYPE_LABELS[optimizationType as OptimizationType] ?? optimizationType;
}

/**
 * The header's "Balance" row: what the split is balanced within ("within
 * Platform (ios, android, web)", or the segments by name) or "off". Read-only:
 * a draft changes it in "Edit variants and metrics", and it is fixed once the
 * experiment has started. Saved segments are loaded only when it lists some.
 * Once there are results, a balanced experiment's row links to its balanced
 * groups on Results › Breakdowns (`resultsHref`).
 */
function BalanceRow({ setting, resultsHref }: { setting: Experiment['balance_within']; resultsHref?: string }) {
  const segmentList = useSegmentList(Boolean(setting?.segments?.length));
  const names =
    segmentList.state === 'ready' ? new Map(segmentList.segments.map((s) => [s.id, s.name] as const)) : null;
  return (
    <div className="flex items-center gap-1.5">
      <dt className="text-slate-500">Balance</dt>
      <dd data-testid="experiment-balance">{balanceSummary(setting ?? null, names)}</dd>
      {setting && resultsHref && (
        <dd>
          <Link href={resultsHref} className={NOTE_LINK} data-testid="experiment-balance-results">
            {BALANCE_RESULTS_LINK}
          </Link>
        </dd>
      )}
    </div>
  );
}

/** The header's term for an experiment's start or end date. */
export type ScheduleTerm = 'Starts' | 'Started' | 'Start date' | 'Ends' | 'Ended' | 'End date';

/**
 * How the header names an experiment's start or end date (#1443), and whether
 * that date has come without the experiment starting or ending ("due").
 *
 * The status decides first, never the browser's clock, so a clock that is
 * wrong can never write "Started" or "Ended":
 *
 * - start: active, paused or completed → "Started"; archived → "Start date";
 *   anything else (a draft) → "Starts".
 * - end: completed → "Ended"; archived → "End date"; anything else → "Ends".
 *
 * An archived experiment gets the neutral terms because the API archives a
 * draft too, so archived does not mean it ever started (plan-1449 C1). Only
 * "Starts" and "Ends" can be due: the date is at or before `nowMs`, the
 * scheduler's own `<=`, which starts a draft and ends an active experiment on
 * its next pass and never ends a paused one. A value that is not a time is
 * never due. The value is the API's, so it is read with `parseApiTimestamp`:
 * one without a zone is UTC (#1134).
 *
 * The caller passes the clock. Nothing re-renders the page on a timer; any
 * re-render reads the clock again.
 */
export function scheduleLabel(
  which: 'start' | 'end',
  value: string,
  status: string,
  nowMs: number,
): { term: ScheduleTerm; due: boolean } {
  if (status === 'archived') {
    return { term: which === 'start' ? 'Start date' : 'End date', due: false };
  }
  const happened =
    which === 'start'
      ? status === 'active' || status === 'paused' || status === 'completed'
      : status === 'completed';
  if (happened) return { term: which === 'start' ? 'Started' : 'Ended', due: false };
  return {
    term: which === 'start' ? 'Starts' : 'Ends',
    due: parseApiTimestamp(value).getTime() <= nowMs,
  };
}

const DUE_NOTE: Record<'start' | 'end', string> = {
  start: ' (due, not started yet)',
  end: ' (due, not ended yet)',
};

/**
 * The words of the "Exclusion group" and "Global holdout" rows (#1449). Fixed
 * copy: nothing the server sends in an error is shown, nor the group's
 * description or its experiments, nor the holdout's id.
 */
export const ELIGIBILITY_COPY = {
  loading: 'Loading…',
  groupNone: 'None',
  groupArchived: ' (archived; it no longer applies)',
  groupRefused: 'In a group. Seeing its name needs permission to create experiments, which the ADMIN and DEVELOPER roles have.',
  groupError: 'In a group. Its name could not be loaded; reload the page to try again.',
  holdoutNone: 'None active',
  /** What the holdout row shows a role that may not read the holdout (#2615); the sentence below explains it. */
  holdoutRefusedValue: 'Not shown to your role',
  holdoutRefused: 'Seeing this needs permission to create experiments, which the ADMIN and DEVELOPER roles have.',
  holdoutError: 'Could not be loaded; reload the page to try again.',
} as const;

/** An exclusion group as its row shows it: the name, marked when archived. */
export function groupLabel(group: MutualExclusionGroup): string {
  return group.status === 'archived' ? `${group.name}${ELIGIBILITY_COPY.groupArchived}` : group.name;
}

/**
 * The header's "Exclusion group" and "Global holdout" items. A component of
 * its own so that its reads start only once the experiment has loaded (the
 * page renders the header only then), and in this file so that the header's
 * term pin (a11y/grey-text-contrast.test.ts) reads its dt's too.
 *
 * Each state has its own test id; `experiment-exclusion-group` and
 * `experiment-holdout`, the capability table's witnesses, mark only the
 * answered state, never loading, refused or error.
 */
function EligibilityRows({
  groupId,
  user,
}: {
  groupId: string | null | undefined;
  user: EligibilityUser | null;
}) {
  const { group, holdout } = useExperimentEligibility(groupId, user);
  return (
    <>
      <div className="flex items-baseline gap-1.5">
        <dt className="text-slate-500">Exclusion group</dt>
        {group.kind === 'absent' && <dd data-testid="experiment-exclusion-group">{ELIGIBILITY_COPY.groupNone}</dd>}
        {group.kind === 'present' && (
          <dd data-testid="experiment-exclusion-group">
            {/* Membership is changed on the group's page (#1455, PLAN C5). */}
            <Link href={`/experiments/exclusion-groups/${groupId}`} className={NOTE_LINK}>
              {groupLabel(group.value)}
            </Link>
          </dd>
        )}
        {group.kind === 'loading' && (
          <dd data-testid="experiment-exclusion-group-loading">{ELIGIBILITY_COPY.loading}</dd>
        )}
        {group.kind === 'refused' && (
          <dd data-testid="experiment-exclusion-group-refused">{ELIGIBILITY_COPY.groupRefused}</dd>
        )}
        {group.kind === 'error' && (
          <dd data-testid="experiment-exclusion-group-error">{ELIGIBILITY_COPY.groupError}</dd>
        )}
      </div>
      <div className="flex items-baseline gap-1.5">
        <dt className="text-slate-500">Global holdout</dt>
        {/* Created, activated and ended on the global-holdout page (#1455). */}
        {holdout.kind === 'absent' && (
          <dd data-testid="experiment-holdout">
            <Link href="/experiments/holdouts" className={NOTE_LINK}>
              {ELIGIBILITY_COPY.holdoutNone}
            </Link>
          </dd>
        )}
        {holdout.kind === 'present' && (
          <dd data-testid="experiment-holdout">
            <Link href="/experiments/holdouts" className={NOTE_LINK}>
              {holdoutLabel(holdout.value)}
            </Link>
          </dd>
        )}
        {holdout.kind === 'loading' && (
          <dd data-testid="experiment-holdout-loading">{ELIGIBILITY_COPY.loading}</dd>
        )}
        {holdout.kind === 'refused' && (
          // A short value, never the permission sentence (#2615). The experiment's own answer carries
          // no holdout (only its exclusion group's id), so the name cannot be shown without a request
          // this role may not make. The explanation is plain text in the flow under the value: it wraps
          // inside the row (a tooltip ran off a phone's edge) and there is nothing to press.
          <dd data-testid="experiment-holdout-refused" className="min-w-0">
            <span data-testid="experiment-holdout-refused-value">{ELIGIBILITY_COPY.holdoutRefusedValue}</span>
            <span
              className="block text-xs text-slate-600"
              data-testid="experiment-holdout-refused-explanation"
            >
              {ELIGIBILITY_COPY.holdoutRefused}
            </span>
          </dd>
        )}
        {holdout.kind === 'error' && (
          <dd data-testid="experiment-holdout-error">{ELIGIBILITY_COPY.holdoutError}</dd>
        )}
      </div>
    </>
  );
}

/** A link in the header's rows: always underlined, never on hover only (WCAG 1.4.1). */
const NOTE_LINK = 'text-blue-700 underline';

/**
 * A variant's configuration as the page shows it: indented JSON, rendered as
 * text (never as markup), or null when the variant has none.
 */
export function formatConfiguration(configuration: unknown): string | null {
  if (configuration === null || configuration === undefined) return null;
  return JSON.stringify(configuration, null, 2);
}

function shortId(id: string): string {
  return id.length > 12 ? `${id.slice(0, 8)}…` : id;
}

/**
 * The experiment a change answered with, keeping the owner's name from the
 * read (#921). Only `GET /experiments/{id}` names the owner; the lifecycle
 * routes and the edit and targeting saves answer without `owner_name`, so
 * taking their answer as it is would turn the name back into a short id.
 */
export function keepOwnerName(previous: Experiment | null, updated: Experiment): Experiment {
  if (updated.owner_name !== undefined) return updated;
  const sameOwner = previous !== null && previous.owner_id === updated.owner_id;
  return { ...updated, owner_name: sameOwner ? (previous.owner_name ?? null) : null };
}

export default function ExperimentDetailPage() {
  const router = useRouter();
  const { user } = useAuth();
  const { effective, loading: permissionsLoading } = useEffectivePermissions();
  // A read-only demo shows the demo note in place of the role note.
  const demo = useDemoMode();
  const rawId = router.query.id;
  const id = typeof rawId === 'string' ? rawId : undefined;

  const [experiment, setExperiment] = useState<Experiment | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<{ status: number; message: string } | null>(null);
  const [pendingAction, setPendingAction] = useState<LifecycleAction | null>(null);
  const [confirming, setConfirming] = useState<LifecycleAction | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  // Where focus goes once a confirmed Complete, Archive or Unarchive answers (#1797):
  // the heading on success (the status and the buttons change), the button
  // that asked on a refusal. Applied in an effect, after that commit.
  // A refused visual Start (#1545) puts focus on the alert, which says why in the API's words.
  const [focusAfterAction, setFocusAfterAction] = useState<
    { target: 'heading' } | { target: 'alert' } | { target: 'opener'; action: LifecycleAction } | null
  >(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const actionAlert = useRef<HTMLDivElement>(null);
  const actionButtons = useRef(new Map<LifecycleAction, HTMLButtonElement>());
  const confirmTextId = useId();
  // A visual Start answered 409 (#1545): the alert offers Reload, which reads
  // the experiment again and does nothing else. While it reads, and if it
  // fails, the page changes section says so.
  const [startConflict, setStartConflict] = useState(false);
  const [sectionStatus, setSectionStatus] = useState<VisualSectionStatus>('ready');
  const [copied, setCopied] = useState(false);
  // While "Edit variants and metrics" is open its form stands in for the
  // read-only Variants and Metrics cards. The form exists on a draft only.
  const [designOpen, setDesignOpen] = useState(false);
  // The library metrics the experiment's metrics were copied from (#2213): no request without a link.
  const libraryLinks = useLibraryLinks(experiment);

  const load = useCallback(async () => {
    if (!id) return;
    setLoading(true);
    setLoadError(null);
    try {
      const data = await ExperimentsService.get(id);
      setExperiment(data);
    } catch (err) {
      const status = isApiError(err) ? err.status : 0;
      setLoadError({
        status,
        message: err instanceof Error ? err.message : 'Failed to load experiment',
      });
    } finally {
      setLoading(false);
    }
  }, [id]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    if (!focusAfterAction) return;
    if (focusAfterAction.target === 'heading') heading.current?.focus();
    else if (focusAfterAction.target === 'alert') actionAlert.current?.focus();
    else actionButtons.current.get(focusAfterAction.action)?.focus();
  }, [focusAfterAction]);

  // Every change answers without the owner's name, so it is merged, not set.
  const onSaved = useCallback((updated: Experiment) => {
    setExperiment((previous) => keepOwnerName(previous, updated));
  }, []);

  /** `confirmed`: sent from the confirmation panel, whose answer then owns focus. */
  const runAction = async (action: LifecycleAction, confirmed = false) => {
    if (!experiment) return;
    // A visual experiment starts as the version the confirm showed (#1545):
    // the etag of the same object that rendered it, never one read again.
    const visualStart = action === 'start' && isVisualExperiment(experiment);
    setConfirming(null);
    setActionError(null);
    setStartConflict(false);
    setPendingAction(action);
    try {
      const updated = visualStart
        ? await ExperimentsService.start(experiment.id, experiment.design_etag ?? undefined)
        : await ExperimentsService[action](experiment.id);
      onSaved(updated);
      if (confirmed) setFocusAfterAction({ target: 'heading' });
    } catch (err) {
      if (action === 'unarchive') setActionError(unarchiveErrorMessage(err));
      else setActionError(err instanceof Error ? err.message : `Failed to ${action} experiment`);
      if (visualStart) {
        // The API's own words, read first: a 409 is a design changed since the page loaded.
        setStartConflict(isApiError(err) && err.status === 409);
        setFocusAfterAction({ target: 'alert' });
      } else if (confirmed) setFocusAfterAction({ target: 'opener', action });
    } finally {
      setPendingAction(null);
    }
  };

  const onActionClick = (action: LifecycleAction) => {
    if (ACTION_META[action].confirm || (action === 'start' && experiment && isVisualExperiment(experiment))) {
      setActionError(null);
      setStartConflict(false);
      setConfirming(action);
      return;
    }
    void runAction(action);
  };

  /**
   * Reload after a visual Start's 409: reads the experiment again so the page
   * shows the stored design. It never opens the confirm and never starts;
   * the user reads the change and clicks Start again.
   */
  const reloadAfterConflict = async () => {
    if (!id) return;
    setSectionStatus('loading');
    try {
      const data = await ExperimentsService.get(id);
      setExperiment(data);
      setSectionStatus('ready');
      setActionError(null);
      setStartConflict(false);
      setFocusAfterAction({ target: 'heading' });
    } catch {
      setSectionStatus('error');
    }
  };

  const copyKey = async () => {
    if (!experiment?.key) return;
    try {
      await navigator.clipboard?.writeText(experiment.key);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      /* clipboard unavailable */
    }
  };

  if (!id || loading) {
    return (
      <div className="flex-1 bg-slate-50 flex items-center justify-center">
        <PageTitle title="Experiment" />
        <div className="text-center" data-testid="experiment-loading">
          <div className="inline-block w-6 h-6 border-2 border-blue-600 border-t-transparent rounded-full animate-spin" />
          <h1 className="text-slate-500 mt-2 text-sm font-normal">Loading experiment…</h1>
        </div>
      </div>
    );
  }

  if (loadError || !experiment) {
    const notFound = loadError?.status === 404;
    return (
      <div className="flex-1 bg-slate-50 flex items-center justify-center">
        <PageTitle title={notFound ? 'Experiment not found' : 'Experiment'} />
        <div className="text-center max-w-md px-4" data-testid={notFound ? 'experiment-not-found' : 'experiment-error'}>
          <p className="text-xs font-semibold uppercase tracking-wide text-slate-600 mb-2">
            {notFound ? '404' : 'Error'}
          </p>
          <h1 className="text-slate-800 text-lg font-normal mb-2">
            {notFound ? 'Experiment not found' : 'Could not load this experiment'}
          </h1>
          {!notFound && loadError?.message && (
            <p className="text-sm text-red-600 mb-4">{loadError.message}</p>
          )}
          <div className="flex items-center justify-center gap-4">
            {!notFound && (
              <button
                type="button"
                onClick={() => void load()}
                className="px-3 py-1.5 rounded-md text-sm font-medium bg-blue-600 text-white hover:bg-blue-700"
                data-testid="experiment-retry"
              >
                Retry
              </button>
            )}
            <Link href="/experiments" className="text-blue-600 hover:underline text-sm">
              &larr; Back to Experiments
            </Link>
          </div>
        </div>
      </div>
    );
  }

  const status = experiment.status;
  // Unarchive is listed for an archived experiment only when it can come back.
  const statusActions = (ACTIONS_BY_STATUS[status] ?? []).filter(
    (action) => action !== 'unarchive' || offersUnarchive(experiment),
  );
  const mayChange = canChangeExperiment(user, effective);
  // The Clone button's own rule (ExperimentManageSection), so the note under the header
  // names Clone only where Clone is offered.
  const mayClone = canCreateExperiment(user, effective);
  // Not refused yet: the effective map may still add EXPERIMENT UPDATE (#891).
  // Until it answers the page shows neither the buttons nor the note.
  const mayChangePending = !mayChange && permissionsLoading;
  // Offer only what the API would accept: a user without EXPERIMENT UPDATE
  // (by role, custom role or direct grant) is refused every lifecycle change,
  // including on an experiment they own.
  const actions = mayChange ? statusActions : [];
  // A null owner (the creator's account was removed) is nobody, so it is
  // never you.
  const isOwner =
    user !== null && experiment.owner_id !== null && user.id === experiment.owner_id;
  const ownName = user?.email || user?.username;
  const resultsAvailable = status !== 'draft';
  const showRoleNote = !mayChange && !mayChangePending && statusActions.length > 0;
  // An archived experiment that cannot come back says why, to whoever could
  // otherwise unarchive it.
  const showUnarchiveRefused = status === 'archived' && mayChange && !offersUnarchive(experiment);
  // The server lists `metrics` by name in code-point order, as GET /results
  // orders them after the primary, so the primary, else the first, is the
  // metric the results lead with and the server analyses.
  const primaryMetric = experiment.metrics.find((m) => m.is_primary) ?? experiment.metrics[0];
  const algorithm = algorithmLabel(experiment.optimization_type);
  // Read at render, after the experiment has loaded in the browser (#1443).
  const nowMs = Date.now();
  const startLabel = experiment.start_date
    ? scheduleLabel('start', experiment.start_date, status, nowMs)
    : null;
  const endLabel = experiment.end_date
    ? scheduleLabel('end', experiment.end_date, status, nowMs)
    : null;

  return (
    <div className="flex-1 bg-slate-50" data-testid="experiment-detail">
      <PageTitle title={experiment.name} />
      <div className="max-w-6xl mx-auto px-4 sm:px-6 lg:px-8 py-8">
        <div className="mb-4">
          <Link href="/experiments" className="text-slate-500 hover:text-slate-700 text-sm">
            &larr; Experiments
          </Link>
        </div>

        {/* Header */}
        <div className="bg-white rounded-lg border border-slate-200 p-6 mb-6">
          <div className="flex flex-col lg:flex-row lg:items-start lg:justify-between gap-4">
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-3">
                <h1
                  ref={heading}
                  tabIndex={-1}
                  className="text-2xl font-bold text-slate-900 break-words focus:outline-none"
                  data-testid="experiment-name"
                >
                  {experiment.name}
                </h1>
                <span
                  className={`inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-medium ${experimentStatusColor(status)}`}
                  data-testid="experiment-status"
                  data-status={status}
                >
                  {experimentStatusLabel(status)}
                </span>
                <ItemHistoryLink entityType="experiment" entityId={experiment.id} name={experiment.name} />
              </div>
              {/* Every dt is slate-500 (4.76:1 on white), never slate-400 (2.56:1): a11y/grey-text-contrast.test.ts. */}
              <dl className="mt-3 flex flex-wrap gap-x-6 gap-y-1 text-sm text-slate-600">
                <div className="flex min-w-0 items-center gap-1.5">
                  <dt className="text-slate-500">Key</dt>
                  {/* The Copy button sits inside the dd: a dl may hold only dt and dd groups. */}
                  <dd className="flex min-w-0 items-center gap-1.5">
                    <span className="min-w-0 break-all font-mono text-slate-800" data-testid="experiment-key">
                      {experiment.key ?? '—'}
                    </span>
                    {experiment.key && (
                      <button
                        type="button"
                        onClick={() => void copyKey()}
                        className="text-xs text-blue-600 hover:underline"
                        data-testid="copy-experiment-key"
                      >
                        {copied ? 'Copied' : 'Copy'}
                      </button>
                    )}
                  </dd>
                </div>
                <div className="flex items-center gap-1.5">
                  <dt className="text-slate-500">Type</dt>
                  <dd data-testid="experiment-type">{experimentTypeLabel(experiment.experiment_type)}</dd>
                </div>
                {experiment.correction_method && typeof experiment.confidence_level === 'number' && (
                  <div className="flex items-center gap-1.5">
                    <dt className="text-slate-500">Analysis</dt>
                    <dd data-testid="experiment-analysis">
                      {formatConfidence(experiment.confidence_level)} confidence ·{' '}
                      {experiment.correction_method === 'none'
                        ? 'no correction'
                        : correctionName(experiment.correction_method)}
                    </dd>
                  </div>
                )}
                {typeof experiment.bayesian_enabled === 'boolean' && (
                  <div className="flex items-center gap-1.5">
                    <dt className="text-slate-500">Bayesian analysis</dt>
                    <dd data-testid="experiment-bayesian">{experiment.bayesian_enabled ? 'On' : 'Off'}</dd>
                  </div>
                )}
                {typeof experiment.sequential_testing_enabled === 'boolean' && (
                  <div className="flex items-center gap-1.5">
                    <dt className="text-slate-500">Sequential testing (beta)</dt>
                    <dd data-testid="experiment-sequential">
                      {experiment.sequential_testing_enabled ? 'On' : 'Off'}
                    </dd>
                  </div>
                )}
                {algorithm && (
                  <div className="flex items-center gap-1.5">
                    <dt className="text-slate-500">Traffic algorithm</dt>
                    <dd data-testid="experiment-algorithm">{algorithm}</dd>
                  </div>
                )}
                {experiment.balance_within !== undefined && (
                  <BalanceRow
                    setting={experiment.balance_within}
                    resultsHref={resultsAvailable ? `/results/${experiment.id}?tab=breakdowns` : undefined}
                  />
                )}
                <div className="flex items-center gap-1.5">
                  <dt className="text-slate-500">Owner</dt>
                  <dd data-testid="experiment-owner" title={experiment.owner_id ?? undefined}>
                    {isOwner
                      ? ownName
                        ? `You (${ownName})`
                        : 'You'
                      : experiment.owner_name ||
                        (experiment.owner_id === null ? 'No owner' : shortId(experiment.owner_id))}
                  </dd>
                </div>
                <div className="flex items-center gap-1.5">
                  <dt className="text-slate-500">Created</dt>
                  <dd>{formatDate(experiment.created_at)}</dd>
                </div>
                {startLabel && (
                  <div className="flex items-center gap-1.5">
                    <dt className="text-slate-500">{startLabel.term}</dt>
                    <dd data-testid="experiment-start-date">
                      {formatDate(experiment.start_date)}
                      {startLabel.due && DUE_NOTE.start}
                    </dd>
                  </div>
                )}
                {endLabel && (
                  <div className="flex items-center gap-1.5">
                    <dt className="text-slate-500">{endLabel.term}</dt>
                    <dd data-testid="experiment-end-date">
                      {formatDate(experiment.end_date)}
                      {endLabel.due && DUE_NOTE.end}
                    </dd>
                  </div>
                )}
                {experiment.status === 'paused' && (
                  <div className="flex items-center gap-1.5">
                    <dt className="text-slate-500">Resumes</dt>
                    <dd data-testid="experiment-resume-at">
                      {experiment.resume_at ? formatDate(experiment.resume_at) : 'Not scheduled'}
                    </dd>
                  </div>
                )}
                <EligibilityRows groupId={experiment.mutual_exclusion_group_id} user={user} />
              </dl>
              {/* "Clone it to use others." only when the Clone button is offered (#2615): the same
                  `canCreateExperiment` that decides the button. The with-Clone branch is first, and its
                  text is the one the showcase unit test and the video storyboard read. */}
              {mayClone ? (
                <p className="mt-2 text-xs text-slate-600" data-testid="experiment-api-settings-note">
                  Once the experiment starts, nobody can change its analysis settings. Clone it to use others.
                </p>
              ) : (
                <p className="mt-2 text-xs text-slate-600" data-testid="experiment-api-settings-note">
                  Once the experiment starts, nobody can change its analysis settings.
                </p>
              )}
            </div>

            {/* Actions */}
            <div className="flex flex-wrap items-center gap-2 shrink-0" data-testid="experiment-actions">
              {actions
                .filter((action) => action !== 'unarchive')
                .map((action) => {
                  const meta = ACTION_META[action];
                  const busy = pendingAction === action;
                  return (
                    <button
                      key={action}
                      ref={(el) => {
                        if (el) actionButtons.current.set(action, el);
                        else actionButtons.current.delete(action);
                      }}
                      type="button"
                      onClick={() => onActionClick(action)}
                      disabled={pendingAction !== null}
                      className={`${ACTION_BUTTON} ${meta.className}`}
                      data-testid={`action-${action}`}
                    >
                      {busy ? meta.pending : meta.label}
                    </button>
                  );
                })}
              {actions.includes('unarchive') && (
                <button
                  ref={(el) => {
                    if (el) actionButtons.current.set('unarchive', el);
                    else actionButtons.current.delete('unarchive');
                  }}
                  type="button"
                  onClick={() => onActionClick('unarchive')}
                  disabled={pendingAction !== null}
                  className={`${ACTION_BUTTON} ${ACTION_META.unarchive.className}`}
                  data-testid="experiment-unarchive"
                >
                  {pendingAction === 'unarchive' ? ACTION_META.unarchive.pending : ACTION_META.unarchive.label}
                </button>
              )}
              {resultsAvailable ? (
                <Link
                  href={`/results/${experiment.id}`}
                  className="px-4 py-2 rounded-lg text-sm font-medium bg-slate-900 text-white hover:bg-slate-800 transition-colors"
                  data-testid="view-results"
                >
                  View results
                </Link>
              ) : (
                <span
                  className="px-4 py-2 rounded-lg text-sm font-medium bg-slate-100 text-slate-600 cursor-not-allowed"
                  title="Results are available once the experiment has started"
                  data-testid="view-results-disabled"
                >
                  View results
                </span>
              )}
            </div>
          </div>

          {demo && <DemoNote action={DEMO_EXPERIMENTS_ACTION} className="mt-4 text-sm text-slate-700" />}
          {showRoleNote && !demo && (
            <p className="mt-4 text-sm text-slate-700" data-testid="experiment-role-note">
              {status === 'archived'
                ? isOwner
                  ? 'You own this experiment, but unarchiving it needs permission to change experiments, which the ADMIN and DEVELOPER roles have; '
                  : 'Unarchiving an experiment needs permission to change experiments, which the ADMIN and DEVELOPER roles have; '
                : isOwner
                  ? 'You own this experiment, but starting, pausing, completing and archiving it needs permission to change experiments, which the ADMIN and DEVELOPER roles have; '
                  : 'Starting, pausing, completing and archiving an experiment needs permission to change experiments, which the ADMIN and DEVELOPER roles have; '}
              you are {user?.role || 'signed in without a role'}.{' '}
              {resultsAvailable
                ? 'You can read its results.'
                : 'You can read its results once it has started.'}
            </p>
          )}

          {showUnarchiveRefused && !demo && (
            <p className="mt-4 text-sm text-slate-700" data-testid="experiment-unarchive-refused">
              {UNARCHIVE_REFUSED}
            </p>
          )}

          {confirming && (
            // The button that asked stays on the page, so Cancel and Escape
            // return to it. Confirm disables every action button while the
            // request runs, so nothing takes focus until the answer, which
            // the effect above places.
            <InlineConfirm
              label={`Confirm ${ACTION_META[confirming].label}`}
              describedBy={confirmTextId}
              onCancel={() => setConfirming(null)}
              returnFocus={() => actionButtons.current.get(confirming)}
              fallbackFocus={() =>
                Array.from(actionButtons.current.values()).find((button) => !button.disabled)
              }
              tone="warning"
              className="mt-4 rounded-lg border p-3 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3"
              testId="confirm-action"
            >
              {confirming === 'start' && isVisualExperiment(experiment) ? (
                // A visual experiment's Start (#1545): what will show where, from this same object.
                <VisualStartConfirm experiment={experiment} questionId={confirmTextId} />
              ) : (
                <p id={confirmTextId} className="text-sm text-amber-900">
                  {ACTION_META[confirming].confirm}
                </p>
              )}
              <div className="flex gap-2 shrink-0">
                <button
                  type="button"
                  data-autofocus
                  onClick={() => setConfirming(null)}
                  className="px-3 py-1.5 rounded-md text-sm font-medium text-slate-600 border border-slate-300 bg-white hover:bg-slate-50"
                  data-testid="confirm-cancel"
                >
                  Cancel
                </button>
                <button
                  type="button"
                  onClick={() => void runAction(confirming, true)}
                  className="px-3 py-1.5 rounded-md text-sm font-medium bg-amber-700 text-white hover:bg-amber-800"
                  data-testid="confirm-yes"
                >
                  {confirming === 'start' ? START_CONFIRM_COPY.start : 'Confirm'}
                </button>
              </div>
            </InlineConfirm>
          )}

          {actionError && (
            <div
              ref={actionAlert}
              role="alert"
              tabIndex={-1}
              className="mt-4 rounded-lg bg-red-50 border border-red-200 p-3 text-sm text-red-700 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
              data-testid="action-error"
            >
              {actionError}
              {startConflict && (
                <button
                  type="button"
                  onClick={() => void reloadAfterConflict()}
                  disabled={sectionStatus === 'loading'}
                  className="ml-3 px-3 py-1 rounded-md text-sm font-medium bg-white text-slate-700 border border-slate-300 hover:bg-slate-50 disabled:opacity-50"
                  data-testid="start-reload"
                >
                  Reload
                </button>
              )}
            </div>
          )}

          <ExperimentManageSection
            experiment={experiment}
            user={user}
            onSaved={onSaved}
            onDesignOpenChange={setDesignOpen}
          />

          {(experiment.description || experiment.hypothesis) && (
            <div className="mt-5 pt-5 border-t border-slate-100 grid gap-4 sm:grid-cols-2">
              {experiment.description && (
                <div>
                  <h2 className="text-xs font-semibold uppercase tracking-wide text-slate-500 mb-1">
                    Description
                  </h2>
                  <p className="text-sm text-slate-700 whitespace-pre-line" data-testid="experiment-description">
                    {experiment.description}
                  </p>
                </div>
              )}
              {experiment.hypothesis && (
                <div>
                  <h2 className="text-xs font-semibold uppercase tracking-wide text-slate-500 mb-1">
                    Hypothesis
                  </h2>
                  <p className="text-sm text-slate-700 whitespace-pre-line" data-testid="experiment-hypothesis">
                    {experiment.hypothesis}
                  </p>
                </div>
              )}
            </div>
          )}
        </div>

        {!(designOpen && status === 'draft') && (
          <div className="grid gap-6 lg:grid-cols-5" data-testid="experiment-design-cards">
            {/* Variants. `relative` makes the section the containing block of the
                absolutely positioned `sr-only` "None" of a variant with no
                configuration, so its own `overflow-x-auto` clips it; without it the
                span was placed against an outer box and made the page 344 px wide at
                320 (#2707). */}
            <section
              role="region"
              aria-label="Variants"
              tabIndex={0}
              className="relative lg:col-span-3 bg-white rounded-lg border border-slate-200 overflow-x-auto focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-600"
            >
              <div className="px-5 py-4 border-b border-slate-200 flex items-center justify-between">
                <h2 className="text-base font-semibold text-slate-800">Variants</h2>
                <span className="text-xs text-slate-500">{experiment.variants.length} total</span>
              </div>
              {experiment.variants.length === 0 ? (
                <p className="px-5 py-6 text-sm text-slate-500">No variants defined.</p>
              ) : (
                <table className="w-full text-sm" data-testid="variants-table">
                  <thead className="bg-slate-50 border-b border-slate-200">
                    <tr>
                      <th scope="col" className="text-left px-5 py-2.5 text-slate-600 font-medium">Name</th>
                      <th scope="col" className="text-right px-5 py-2.5 text-slate-600 font-medium">Allocation</th>
                      <th scope="col" className="text-left px-5 py-2.5 text-slate-600 font-medium">Role</th>
                      <th scope="col" className="text-left px-5 py-2.5 text-slate-600 font-medium">Configuration</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {experiment.variants.map((variant, index) => {
                      const configuration = formatConfiguration(variant.configuration);
                      return (
                        <tr key={variant.id} data-testid="variant-row">
                          <td className="px-5 py-3">
                            <div className="font-medium text-slate-800">{variant.name}</div>
                            {variant.description && (
                              <div className="text-xs text-slate-500 mt-0.5">{variant.description}</div>
                            )}
                          </td>
                          <td className="px-5 py-3 text-right text-slate-700 tabular-nums">
                            {variant.traffic_allocation}%
                          </td>
                          <td className="px-5 py-3">
                            {variant.is_control ? (
                              <span className="inline-flex items-center px-2 py-0.5 rounded-full text-xs font-medium bg-green-100 text-green-800">
                                Control
                              </span>
                            ) : (
                              <span className="text-xs text-slate-500">Treatment</span>
                            )}
                          </td>
                          <td className="px-5 py-3 align-top">
                            {configuration === null ? (
                              <span className="text-slate-500" data-testid={`variant-configuration-none-${index}`}>
                                <span aria-hidden="true">—</span>
                                <span className="sr-only">None</span>
                              </span>
                            ) : (
                              // Text only: React escapes it, so a configuration holding markup shows as written.
                              <pre
                                tabIndex={0}
                                role="group"
                                aria-label={`Configuration of ${variant.name}`}
                                className="max-h-40 min-w-[14rem] max-w-xs overflow-auto whitespace-pre-wrap break-normal rounded bg-slate-50 p-2 font-mono text-xs text-slate-800 focus:outline-none focus:ring-2 focus:ring-blue-600"
                                data-testid={`variant-configuration-view-${index}`}
                              >
                                {configuration}
                              </pre>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              )}
            </section>

            {/* Metrics */}
            <section className="lg:col-span-2 bg-white rounded-lg border border-slate-200 overflow-x-auto">
              <div className="px-5 py-4 border-b border-slate-200 flex items-center justify-between">
                <h2 className="text-base font-semibold text-slate-800">Metrics</h2>
                <span className="text-xs text-slate-500">{experiment.metrics.length} total</span>
              </div>
              {experiment.metrics.length === 0 ? (
                <p className="px-5 py-6 text-sm text-slate-500" data-testid="metrics-empty">
                  No metrics defined. Results need at least one metric.
                </p>
              ) : (
                <ul className="divide-y divide-slate-100" data-testid="metrics-list">
                  {experiment.metrics.map((metric) => (
                    <li key={metric.id} className="px-5 py-3" data-testid="metric-row">
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-medium text-slate-800">{metric.name}</span>
                        {metric.is_primary && (
                          <span className="inline-flex items-center px-2 py-0.5 rounded-full text-xs font-medium bg-blue-100 text-blue-800">
                            Primary
                          </span>
                        )}
                      </div>
                      <div className="text-xs text-slate-500 mt-0.5 flex flex-wrap gap-x-3">
                        {funnelSteps(metric.definition) ? (
                          <span data-testid="metric-steps-line">
                            steps{' '}
                            <code className="font-mono text-slate-700">
                              {stepsLine(funnelSteps(metric.definition) ?? [])}
                            </code>
                          </span>
                        ) : (
                          <span>
                            event <code className="font-mono text-slate-700">{metric.event_name}</code>
                          </span>
                        )}
                        <span>
                          {funnelLabel(metric.definition) ??
                            METRIC_TYPE_LABELS[metric.metric_type as MetricType] ??
                            metric.metric_type}
                        </span>
                        {typeof metric.conversion_window_hours === 'number' && (
                          <span data-testid="metric-window-line">
                            {windowPageLine(metric.conversion_window_hours)}
                          </span>
                        )}
                      </div>
                      {metric.guardrail && (
                        <div className="mt-1">
                          <p className="text-xs text-slate-700" data-testid="metric-guardrail-line">
                            {metricGuardrailLine(metric.guardrail)}
                          </p>
                          <GuardrailState
                            guardrail={metric.guardrail}
                            name={metric.name}
                            eventName={metric.event_name}
                            subject="experiment"
                            active={status === 'active'}
                          >
                            {isMeanMetricType(String(metric.metric_type)) && metric.guardrail.reading && (
                              <p data-testid="guardrail-mean-reading">{meanReadingLine(metric.guardrail.reading)}</p>
                            )}
                            {metric.guardrail.acted_at &&
                              experimentActedLine(metric.guardrail.action_result, shownTime(metric.guardrail.acted_at)) && (
                                <p data-testid="guardrail-acted">
                                  {experimentActedLine(metric.guardrail.action_result, shownTime(metric.guardrail.acted_at))}
                                </p>
                              )}
                          </GuardrailState>
                        </div>
                      )}
                      <LibraryMetricLines metric={metric} experiment={experiment} links={libraryLinks} />
                    </li>
                  ))}
                </ul>
              )}
            </section>
          </div>
        )}

        {/* A visual experiment's pages and page changes (#1545); nothing for any other. */}
        <VisualPagesSection experiment={experiment} status={sectionStatus} mayChange={mayChange} />

        <ExperimentVarianceReductionSection experiment={experiment} mayChange={mayChange} onSaved={onSaved} />

        <ExperimentSequentialSection experiment={experiment} mayChange={mayChange} onSaved={onSaved} />

        <ExperimentDecisionCriteriaSection experiment={experiment} mayChange={mayChange} onSaved={onSaved} />

        <ExperimentActivationSection experiment={experiment} mayChange={mayChange} onSaved={onSaved} />

        <TargetingSection
          experiment={experiment}
          mayChange={mayChange}
          mayChangePending={mayChangePending}
          role={user?.role}
          onPause={() => onActionClick('pause')}
          pauseBusy={pendingAction === 'pause'}
          onSaved={onSaved}
        />

        <BanditWeightsSection experiment={experiment} user={user} />
        <BanditWeightHistory experiment={experiment} />

        {/* Warehouse analysis (beta): the `warehouse` module; renders nothing without it. */}
        <WarehouseAnalysisSection experiment={experiment} />

        <ExperimentNotesSection experiment={experiment} mayChange={mayChange} onSaved={onSaved} />

        {/* SDK hint */}
        {experiment.key && (
          <section className="mt-6 bg-white rounded-lg border border-slate-200 p-5" data-testid="sdk-hint">
            <h2 className="text-sm font-semibold text-slate-800 mb-1">Assign a user from your app</h2>
            <p className="text-xs text-slate-500 mb-3">
              {/* Admin → API Keys opens only for a superuser; everyone else gets the route (#920). */}
              {user?.is_superuser ? (
                <>
                  Use the experiment key with an API key from{' '}
                  <Link
                    href="/admin/api-keys"
                    className="text-blue-600 underline"
                    data-testid="sdk-hint-admin-api-keys"
                  >
                    Admin → API Keys
                  </Link>
                  .
                </>
              ) : (
                <>
                  Use the experiment key with an API key.{' '}
                  <ApiKeyRouteHint testId="sdk-hint-api-key-route" />
                </>
              )}{' '}
              Track conversions by sending the metric event name
              {primaryMetric ? (
                <>
                  {' '}
                  (<code className="font-mono">{primaryMetric.event_name}</code>)
                </>
              ) : null}{' '}
              to <code className="font-mono">/api/v1/tracking/track</code>.
            </p>
            <pre
              tabIndex={0}
              role="group"
              aria-label="Example request"
              className="bg-slate-900 text-slate-100 text-xs rounded-md p-3 overflow-x-auto focus:outline-none focus:ring-2 focus:ring-blue-600"
            >
              {`curl -X POST "$API_URL/api/v1/tracking/assign" \\
  -H "X-API-Key: $API_KEY" -H "Content-Type: application/json" \\
  -d '{"experiment_key": "${experiment.key}", "user_id": "user-123"}'`}
            </pre>
          </section>
        )}
      </div>
    </div>
  );
}
