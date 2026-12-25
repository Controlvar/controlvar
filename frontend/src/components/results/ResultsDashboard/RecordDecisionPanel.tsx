import React, { useEffect, useId, useRef, useState } from 'react';
import Link from 'next/link';
import { ExperimentResultsResponse, RecommendationAction, VariantResult } from '@/types/results';
import { InlineConfirm } from '@/components/ui/InlineConfirm';
import { itemHistoryHref } from '@/components/audit/ItemHistoryLink';
import { computedAtText } from './ConversionWindowNotice';
import { useOptionalAuth } from '@/contexts/AuthContext';
import { useEffectivePermissions } from '@/contexts/EffectivePermissionsContext';
import { isApiError } from '@/services/api';
import {
  DECISION_NOTE_MAX,
  DecisionChoice,
  DecisionRecord,
  noteLength,
  recordDecision,
} from '@/services/experimentDecision';
import { demoRefusalMessage } from '@/utils/demoMode';
import { EffectivePermissions } from '@/utils/effectivePermissions';
import { PermissionUser, canChangeExperiment } from '@/utils/experimentPermissions';

/**
 * "Record a decision" (#2598, beta) on the results page: ship one treatment or
 * keep the control, with an optional "Why", sent to
 * `POST /api/v1/experiments/{experiment_id}/decision`.
 *
 * Recording changes nobody's traffic and not the experiment's status, and the
 * panel says so. It shows the verdict it compares the choice with, never one
 * of its own: the verdict and variant of the results' `summary.decision` when
 * there is one, else the results' recommendation, the same answer the API
 * records beside the decision. It calls that verdict "the checks" only when
 * the decision carries its criteria, which is also when the record does, so
 * the line before a save and the recorded line use the same words. No
 * experiment answer carries the latest
 * record, so the recorded line comes from the POST's answer and is gone after
 * a reload; the panel says where the decisions are kept instead.
 */

export const RECORD_HEADING = 'Record a decision (beta)';
export const RECORD_DECISION = 'Record a decision';
export const RECORD_TRAFFIC_NOTE =
  "Recording a decision changes nobody's traffic and does not change the experiment's status.";
/**
 * What a reload shows, and who sees what in the history (the audit log's own
 * rule, `OWN_SCOPE_NOTE`): the sentences around the history link, as read.
 */
export const RECORD_RELOAD_NOTE =
  "Each decision is kept in the experiment's history: you see the ones you recorded, and the ADMIN and " +
  "ANALYST roles see everyone's. This page shows one only right after it is recorded.";
export const CHOICE_LEGEND = 'What did you decide?';
export const NOTE_LABEL = 'Why (optional)';
export const KEEP_CONTROL_LABEL = 'Keep control';
/** The status line when the API accepted the decision but its answer could not be read. */
export const DECISION_RECORDED = 'Decision recorded.';
export const RECORDED_UNREADABLE =
  "The API's answer could not be read, so the decision is not shown here; the experiment's history has it.";

/** The panel's own sentence for each failure; the server's text is never shown. */
export const DECISION_ERROR_COPY = {
  draft: 'A draft has no results to decide on. Start the experiment first.',
  archived: 'A decision cannot be recorded on an archived experiment. Reload the page to see its status.',
  403: 'Recording a decision needs permission to change experiments, which the ADMIN and DEVELOPER roles have.',
  404: 'This experiment no longer exists.',
  422: 'The decision was not accepted. Choose what you decided, and keep the note to 1,000 characters.',
  unknown:
    'The API did not answer in time, so the decision may or may not have been recorded. ' +
    "Check the experiment's history before you record it again.",
  fallback: 'Could not record the decision. Try again.',
} as const;

/** The value of the "Keep control" radio; every other radio's value is a variant id. */
const KEEP = 'keep_control';

/** The verdict in words, as the decision card says it; a ship names its variant. */
const VERDICT_WORDS: Record<RecommendationAction, string> = {
  SHIP_VARIANT: 'Ship',
  KEEP_CONTROL: 'Keep control',
  CONTINUE_TESTING: 'Continue testing',
  INCONCLUSIVE: 'Inconclusive',
};

export function verdictWords(verdict: RecommendationAction, variantName: string | null): string {
  return verdict === 'SHIP_VARIANT' && variantName ? `Ship ${variantName}` : VERDICT_WORDS[verdict];
}

/**
 * Whether this user may record a decision: the API's rule for any change to
 * an experiment (`canChangeExperiment`: a superuser, ADMIN or DEVELOPER, or a
 * custom role or direct grant giving experiment update in the effective map).
 * Unlike the experiment page's buttons, no session yet offers nothing.
 */
export function mayRecordDecision(user: PermissionUser, effective?: EffectivePermissions): boolean {
  if (!user) return false;
  return canChangeExperiment(user, effective);
}

/** The API refuses a draft and an archived experiment (400); the panel is not offered for them. */
export function recordableStatus(status: string): boolean {
  const s = status.toLowerCase();
  return s !== 'draft' && s !== 'archived';
}

/**
 * The verdict on the page that a choice is compared with, and that the API
 * records beside it: the decision's verdict and variant when there is a
 * decision (its variant, which with several treatments at the target need not
 * be the winning one), else the recommendation and, for a ship, the winning
 * variant.
 */
export interface PageVerdict {
  verdict: RecommendationAction;
  variantId: string | null;
  /**
   * `checks` when the decision carries its criteria; `recommendation` without
   * a decision, or with one whose criteria could not be read (the record's
   * `criteria` is then null too).
   */
  source: 'checks' | 'recommendation';
}

export function pageVerdict(results: ExperimentResultsResponse): PageVerdict {
  const decision = results.summary.decision ?? null;
  if (decision) {
    return {
      verdict: decision.verdict,
      variantId: decision.variant_id,
      source: decision.criteria ? 'checks' : 'recommendation',
    };
  }
  const { recommendation, winning_variant_id } = results.summary;
  return {
    verdict: recommendation,
    variantId: recommendation === 'SHIP_VARIANT' ? winning_variant_id : null,
    source: 'recommendation',
  };
}

/** Whether the choice is the verdict: the same variant shipped, or the control kept. */
function agrees(choice: DecisionChoice, variantId: string | null, page: PageVerdict): boolean {
  if (choice === 'keep_control') return page.verdict === 'KEEP_CONTROL';
  if (page.verdict !== 'SHIP_VARIANT') return false;
  // A ship verdict that names no variant is not said to differ.
  return page.variantId === null || page.variantId === variantId;
}

/** The line shown while the choice differs from the verdict; null while it agrees or nothing is chosen. */
export function disagreementLine(
  choice: DecisionChoice | null,
  variantId: string | null,
  page: PageVerdict,
  names: Record<string, string>,
): string | null {
  if (choice === null || agrees(choice, variantId, page)) return null;
  const words = verdictWords(page.verdict, page.variantId ? (names[page.variantId] ?? null) : null);
  return page.source === 'checks'
    ? `This is not what the checks say: ${words}. It will be recorded as your decision, with their verdict beside it.`
    : `This is not what the results recommend: ${words}. It will be recorded as your decision, with that ` +
        'recommendation beside it.';
}

/** A recorded choice in words. */
export function choiceWords(record: Pick<DecisionRecord, 'choice' | 'variant_id'>, names: Record<string, string>): string {
  if (record.choice === 'keep_control') return KEEP_CONTROL_LABEL;
  const name = record.variant_id ? names[record.variant_id] : undefined;
  return name ? `Ship ${name}` : 'Ship the chosen variant';
}

/** The status line after a save. */
export function statusLine(record: DecisionRecord, names: Record<string, string>): string {
  return `Decision recorded: ${choiceWords(record, names)}.`;
}

/**
 * The recorded line, from the POST's answer: what, by whom, when (in UTC, as
 * "Results computed …" says it), and the verdict at that moment.
 */
export function recordedLine(record: DecisionRecord, names: Record<string, string>, userId: string | null): string {
  const by = userId !== null && record.recorded_by === userId ? ', by you' : '';
  const verdict = verdictWords(
    record.verdict,
    record.verdict_variant_id ? (names[record.verdict_variant_id] ?? null) : null,
  );
  const said = record.criteria ? `The checks said: ${verdict}.` : `The results recommended: ${verdict}.`;
  const when = computedAtText(record.recorded_at, { seconds: true }) ?? record.recorded_at;
  return `Recorded: ${choiceWords(record, names)}${by}, ${when}. ${said}`;
}

/** The live count under "Why", in the API's characters. */
export function noteCountLine(length: number): string {
  const line = `${length.toLocaleString()} of ${DECISION_NOTE_MAX.toLocaleString()} characters`;
  const over = length - DECISION_NOTE_MAX;
  return over > 0 ? `${line}: ${over.toLocaleString()} over the limit` : line;
}

/**
 * The panel's own sentence for a failed save, never the server's text. The
 * read-only demo's refusal shows its own sentence, and a write that timed out
 * says it may have been carried out.
 */
export function decisionErrorCopy(err: unknown): string {
  if (!isApiError(err)) return DECISION_ERROR_COPY.fallback;
  if (err.timedOut) return err.outcomeUnknown ? DECISION_ERROR_COPY.unknown : DECISION_ERROR_COPY.fallback;
  const demo = demoRefusalMessage(err);
  if (demo) return demo;
  if (err.status === 400) {
    const detail = typeof err.detail === 'string' ? err.detail : '';
    if (detail.endsWith('in draft status')) return DECISION_ERROR_COPY.draft;
    if (detail.endsWith('in archived status')) return DECISION_ERROR_COPY.archived;
    return DECISION_ERROR_COPY.fallback;
  }
  if (err.status === 403) return DECISION_ERROR_COPY[403];
  if (err.status === 404) return DECISION_ERROR_COPY[404];
  if (err.status === 422) return DECISION_ERROR_COPY[422];
  return DECISION_ERROR_COPY.fallback;
}

/** The variants as the results list them: the lead metric's (the primary, else the first). */
function variantsOf(results: ExperimentResultsResponse): VariantResult[] | null {
  const lead = results.metrics.find((m) => m.is_primary) ?? results.metrics[0];
  return lead ? lead.variants : null;
}

const BUTTON_PRIMARY =
  'rounded-md bg-blue-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-blue-700 ' +
  'focus:outline-none focus:ring-2 focus:ring-blue-600 focus:ring-offset-2 ' +
  'disabled:cursor-not-allowed disabled:bg-slate-300 disabled:text-slate-700';
const BUTTON_SECONDARY =
  'rounded-md border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-800 hover:bg-slate-50 ' +
  'focus:outline-none focus:ring-2 focus:ring-blue-600 focus:ring-offset-2';

interface RecordDecisionPanelProps {
  experimentId: string;
  /** The results on the page: their verdict, variants and status. */
  results: ExperimentResultsResponse;
}

export function RecordDecisionPanel({ experimentId, results }: RecordDecisionPanelProps) {
  const auth = useOptionalAuth();
  const { effective } = useEffectivePermissions();
  const user = auth?.user ?? null;
  const headingId = useId();
  const introId = useId();
  const noteId = useId();
  const countId = useId();
  const radioName = useId();
  const [open, setOpen] = useState(false);
  // KEEP, a treatment's variant id, or null before a choice.
  const [selected, setSelected] = useState<string | null>(null);
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const [error, setError] = useState<string | null>(null);
  const [record, setRecord] = useState<DecisionRecord | null>(null);
  const [unreadable, setUnreadable] = useState(false);
  const [status, setStatus] = useState('');
  const [saved, setSaved] = useState(0);
  const openerRef = useRef<HTMLButtonElement>(null);
  const firstChoiceRef = useRef<HTMLInputElement>(null);
  const recordedRef = useRef<HTMLDivElement>(null);

  // After a save, focus goes to the recorded line. This runs after the form's
  // own cleanup, which gives focus back to the opener first.
  useEffect(() => {
    if (saved > 0) recordedRef.current?.focus();
  }, [saved]);

  const variants = variantsOf(results);
  if (!mayRecordDecision(user, effective) || !recordableStatus(results.status) || !variants) return null;

  const treatments = variants.filter((v) => !v.is_control);
  const names: Record<string, string> = {};
  for (const v of variants) names[v.variant_id] = v.variant_name;
  const choice: DecisionChoice | null = selected === null ? null : selected === KEEP ? 'keep_control' : 'ship';
  const disagreement = disagreementLine(choice, choice === 'ship' ? selected : null, pageVerdict(results), names);
  const length = noteLength(note);

  const openForm = () => {
    setError(null);
    // Cleared, so a second save with the same words is announced again.
    setStatus('');
    setOpen(true);
  };

  const cancel = () => {
    if (busyRef.current) return;
    setOpen(false);
    setSelected(null);
    setNote('');
    setError(null);
  };

  const done = (answer: DecisionRecord | null) => {
    setRecord(answer);
    setUnreadable(answer === null);
    setStatus(answer ? statusLine(answer, names) : DECISION_RECORDED);
    setOpen(false);
    setSelected(null);
    setNote('');
    setSaved((n) => n + 1);
  };

  const submit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (busyRef.current || selected === null) return;
    busyRef.current = true;
    setBusy(true);
    setError(null);
    const ship = selected !== KEEP;
    try {
      const answer = await recordDecision(experimentId, {
        choice: ship ? 'ship' : 'keep_control',
        variant_id: ship ? selected : null,
        note: note.trim() ? note : null,
      });
      done(answer);
    } catch (err) {
      // A 2xx whose body could not be read: the API accepted the decision.
      if (isApiError(err) && err.unreadableAnswer) done(null);
      else setError(decisionErrorCopy(err));
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  };

  return (
    <section
      aria-labelledby={headingId}
      className="bg-white rounded-xl border border-slate-200 p-4 sm:p-6 space-y-3"
      data-testid="record-decision"
    >
      <h3 id={headingId} className="text-base font-semibold text-slate-900">
        {RECORD_HEADING}
      </h3>
      <p id={introId} className="text-sm text-slate-700" data-testid="record-decision-traffic">
        {RECORD_TRAFFIC_NOTE}
      </p>
      <p className="text-sm text-slate-700" data-testid="record-decision-reload">
        Each decision is kept in the experiment&apos;s{' '}
        <Link
          href={itemHistoryHref('experiment', experimentId)}
          className="font-medium text-blue-700 underline underline-offset-2 rounded focus:outline-none focus:ring-2 focus:ring-blue-600"
          data-testid="record-decision-history"
        >
          history
        </Link>
        : you see the ones you recorded, and the ADMIN and ANALYST roles see everyone&apos;s. This page shows one
        only right after it is recorded.
      </p>

      {/* Empty until a save, so nothing is announced on page load. */}
      <p role="status" className="text-sm font-medium text-slate-900" data-testid="record-decision-status">
        {status}
      </p>

      {record && (
        <div
          ref={recordedRef}
          tabIndex={-1}
          className="rounded-lg border border-slate-200 bg-slate-50 p-3 space-y-1 focus:outline-none focus:ring-2 focus:ring-blue-600"
          data-testid="record-decision-recorded"
        >
          <p className="text-sm text-slate-800 [overflow-wrap:anywhere]" data-testid="record-decision-recorded-line">
            {recordedLine(record, names, user?.id ?? null)}
          </p>
          {/* The note is free text: shown as text, its line breaks kept. */}
          {record.note && (
            <p
              className="text-sm text-slate-700 whitespace-pre-wrap [overflow-wrap:anywhere]"
              data-testid="record-decision-note"
            >
              Why: {record.note}
            </p>
          )}
        </div>
      )}
      {!record && unreadable && (
        <div
          ref={recordedRef}
          tabIndex={-1}
          className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-sm text-slate-800 focus:outline-none focus:ring-2 focus:ring-blue-600"
          data-testid="record-decision-recorded"
        >
          {RECORDED_UNREADABLE}
        </div>
      )}

      {open ? (
        <InlineConfirm
          label={RECORD_DECISION}
          describedBy={introId}
          onCancel={cancel}
          busy={busy}
          initialFocusRef={firstChoiceRef}
          returnFocus={() => openerRef.current}
          className="rounded-lg border border-slate-200 bg-slate-50 p-4"
          testId="record-decision-form"
        >
          <form onSubmit={submit} className="space-y-4" noValidate>
            <fieldset>
              <legend className="text-sm font-medium text-slate-900">{CHOICE_LEGEND}</legend>
              <div className="mt-2 space-y-2">
                {treatments.map((v, index) => (
                  <label key={v.variant_id} className="flex items-start gap-2 text-sm text-slate-800">
                    <input
                      ref={index === 0 ? firstChoiceRef : undefined}
                      type="radio"
                      name={radioName}
                      value={v.variant_id}
                      checked={selected === v.variant_id}
                      onChange={() => setSelected(v.variant_id)}
                      className="mt-0.5 h-4 w-4 shrink-0 focus:outline-none focus:ring-2 focus:ring-blue-600"
                      data-testid="record-decision-choice"
                    />
                    <span className="min-w-0 [overflow-wrap:anywhere]">Ship {v.variant_name}</span>
                  </label>
                ))}
                <label className="flex items-start gap-2 text-sm text-slate-800">
                  <input
                    ref={treatments.length === 0 ? firstChoiceRef : undefined}
                    type="radio"
                    name={radioName}
                    value={KEEP}
                    checked={selected === KEEP}
                    onChange={() => setSelected(KEEP)}
                    className="mt-0.5 h-4 w-4 shrink-0 focus:outline-none focus:ring-2 focus:ring-blue-600"
                    data-testid="record-decision-choice"
                  />
                  <span>{KEEP_CONTROL_LABEL}</span>
                </label>
              </div>
            </fieldset>

            {/* Present while the form is open, so the line is read when it appears. */}
            <p
              aria-live="polite"
              className={
                disagreement
                  ? 'rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-900'
                  : 'text-sm'
              }
              data-testid="record-decision-disagreement"
            >
              {disagreement ?? ''}
            </p>

            <div>
              <label htmlFor={noteId} className="block text-sm font-medium text-slate-900">
                {NOTE_LABEL}
              </label>
              <textarea
                id={noteId}
                value={note}
                onChange={(e) => setNote(e.target.value)}
                rows={3}
                aria-describedby={countId}
                className="mt-1 block w-full max-w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 focus:outline-none focus:ring-2 focus:ring-blue-600"
                data-testid="record-decision-note-input"
              />
              <p
                id={countId}
                className={`mt-1 text-xs ${length > DECISION_NOTE_MAX ? 'text-red-700' : 'text-slate-600'}`}
                data-testid="record-decision-count"
              >
                {noteCountLine(length)}
              </p>
            </div>

            {error && (
              <p role="alert" className="text-sm text-red-700" data-testid="record-decision-error">
                {error}
              </p>
            )}

            <div className="flex flex-wrap gap-2">
              <button
                type="submit"
                disabled={selected === null}
                aria-disabled={busy || undefined}
                className={BUTTON_PRIMARY}
                data-testid="record-decision-save"
              >
                {busy ? 'Recording…' : 'Record decision'}
              </button>
              <button type="button" onClick={cancel} className={BUTTON_SECONDARY} data-testid="record-decision-cancel">
                Cancel
              </button>
            </div>
          </form>
        </InlineConfirm>
      ) : (
        <button
          ref={openerRef}
          type="button"
          onClick={openForm}
          className={BUTTON_PRIMARY}
          data-testid="record-decision-open"
        >
          {RECORD_DECISION}
        </button>
      )}
    </section>
  );
}
