/**
 * Roll back to 0% on a flag's page: the emergency off while Production
 * requires approval.
 *
 * Where Production requires approval, the on and off routes refuse everyone,
 * superusers included, and the switch files a request. A superuser's safety
 * rollback is never held: it is `POST /api/v1/safety/feature-flags/{id}/rollback`
 * with `percentage=0`, the route Admin → Safety calls, which turns the flag
 * off (INACTIVE, global percentage 0), pauses every active schedule of it and
 * writes a `safety_rollback` audit entry naming the caller. Admin → Safety
 * offers it only for a flag in warning or critical, and lists only the first
 * 100 flags; here it is offered for this flag, whatever its health.
 *
 * The page decides `offered` (the Production view, Production requiring
 * approval, the flag on, a superuser, no demo); this component draws the note,
 * the button and the confirmation, and stays mounted while its dialog is open,
 * so the answer is shown after the button has gone with the flag's "on".
 *
 *   - `success: true`: the dialog says the flag is off, names the paused
 *     schedules only when `details.paused_schedules` lists some, and the page
 *     reads the flag again (`onAnswered`);
 *   - `success: false`: the server's own message, and the page reads the flag
 *     again (another actor may have turned it off first);
 *   - a refusal (403) or no answer: "Rollback failed: ...", and nothing is
 *     claimed or read again;
 *   - a timeout after which the outcome is unknown (`ApiError.outcomeUnknown`):
 *     the API client's own sentence, which says so, with no "Rollback failed",
 *     and the page reads the flag again to show what the server holds.
 */
import React, { RefObject, useEffect, useId, useRef, useState } from 'react';
import { Dialog } from '@/components/ui/Dialog';
import { AdminService } from '@/services/admin';
import { isApiError } from '@/services/api';
import type { RollbackResponse } from '@/types/admin';
import {
  ROLLED_BACK_PENDING,
  ROLL_BACK_EFFECT,
  ROLL_BACK_LABEL,
  ROLL_BACK_NOTE,
  ROLL_BACK_PENDING,
  ROLL_BACK_TITLE,
  ROLL_BACK_TURN_ON,
  pausedSchedulesText,
  rollBackFailedText,
  rolledBackText,
} from '@/utils/flagApprovals';

export interface EmergencyRollbackProps {
  flagId: string;
  flagName: string;
  /** Whether the note and the button are shown; the page's one decision. */
  offered: boolean;
  /** A request for this flag waits for approval in Production. */
  pending: boolean;
  /** The rollback answered (either way): read the flag, its schedules and its request again. */
  onAnswered: (flagId: string) => void | Promise<void>;
  /** Where focus goes when the dialog closes after the button has gone. */
  fallbackFocus?: RefObject<HTMLElement | null>;
}

type Outcome =
  | { kind: 'rolled-back'; paused: number; pending: boolean }
  | { kind: 'refused'; message: string }
  | { kind: 'failed'; message: string }
  | { kind: 'unknown'; message: string };

/** How many schedules the answer says it paused: `details.paused_schedules`, or none. */
export function pausedCount(answer: Pick<RollbackResponse, 'details'>): number {
  const paused = answer.details?.paused_schedules;
  return Array.isArray(paused) ? paused.length : 0;
}

export function EmergencyRollback({
  flagId,
  flagName,
  offered,
  pending,
  onAnswered,
  fallbackFocus,
}: EmergencyRollbackProps) {
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState('');
  const [rolling, setRolling] = useState(false);
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  // Set at once by a press; `rolling` only changes on the next render, so a
  // second press in the same tick would otherwise send a second rollback.
  const lock = useRef(false);
  const button = useRef<HTMLButtonElement>(null);
  const cancel = useRef<HTMLButtonElement>(null);
  const noteId = useId();
  const reasonId = useId();
  const done = outcome?.kind === 'rolled-back';

  // On success the reason field and the confirming button go; keep focus in the dialog.
  useEffect(() => {
    if (done) cancel.current?.focus();
  }, [done]);

  const openDialog = () => {
    setReason('');
    setOutcome(null);
    setOpen(true);
  };

  const close = () => {
    if (lock.current) return;
    setOpen(false);
    setOutcome(null);
    setReason('');
  };

  const confirm = async () => {
    if (lock.current) return;
    lock.current = true;
    setRolling(true);
    setOutcome(null);
    const pendingNow = pending;
    let answered = false;
    try {
      const answer = await AdminService.rollbackFlag(flagId, reason, 0);
      answered = true;
      setOutcome(
        answer.success
          ? { kind: 'rolled-back', paused: pausedCount(answer), pending: pendingNow }
          : { kind: 'refused', message: answer.message || rollBackFailedText('no reason given') },
      );
    } catch (err) {
      if (isApiError(err) && err.outcomeUnknown) {
        // The POST timed out and may have been carried out: say so in the
        // API client's own words, and read the flag again to show what the
        // server now holds.
        answered = true;
        setOutcome({ kind: 'unknown', message: err.message });
      } else {
        setOutcome({ kind: 'failed', message: rollBackFailedText(err instanceof Error ? err.message : String(err)) });
      }
    } finally {
      lock.current = false;
      setRolling(false);
    }
    if (!answered) return;
    try {
      await onAnswered(flagId);
    } catch {
      // The dialog already says what the server answered; the page keeps
      // what it showed until it is reloaded.
    }
  };

  /** The button when it is still there, else the page's fallback (Request turning on). */
  const returnFocus = (): HTMLElement | null => {
    if (button.current?.isConnected) return button.current;
    return fallbackFocus?.current ?? null;
  };

  return (
    <>
      {offered && (
        <div className="mb-4 flex flex-col items-start gap-2" data-testid="flag-rollback">
          <p id={noteId} className="text-sm text-slate-700" data-testid="flag-rollback-note">
            {ROLL_BACK_NOTE}
          </p>
          <button
            ref={button}
            type="button"
            onClick={openDialog}
            aria-describedby={noteId}
            className="px-3 py-1.5 rounded-md text-sm font-medium bg-red-600 text-white hover:bg-red-700 focus:outline-none focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:ring-red-600"
            data-testid="flag-rollback-button"
          >
            {ROLL_BACK_LABEL}
          </button>
        </div>
      )}
      {open && (
        <Dialog
          open
          onClose={close}
          busy={rolling}
          title={ROLL_BACK_TITLE}
          testId="flag-rollback-dialog"
          initialFocusRef={cancel}
          returnFocus={returnFocus}
          description={
            <>
              <p>
                You are about to roll back flag{' '}
                <span className="font-mono font-semibold text-slate-800 [overflow-wrap:anywhere]">{flagName}</span>.
              </p>
              <p className="mt-4" data-testid="flag-rollback-effect">
                {ROLL_BACK_EFFECT}
              </p>
              <p className="mt-4" data-testid="flag-rollback-turn-on">
                {ROLL_BACK_TURN_ON}
              </p>
              {pending && (
                <p className="mt-4" data-testid="flag-rollback-pending">
                  {ROLL_BACK_PENDING}
                </p>
              )}
            </>
          }
        >
          <div className="flex flex-col gap-4">
            {!done && (
              <div className="flex flex-col gap-1">
                <label htmlFor={reasonId} className="text-sm font-medium text-slate-700">
                  Reason (optional)
                </label>
                <input
                  id={reasonId}
                  type="text"
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                  className="border border-slate-300 rounded px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-red-400"
                  data-testid="flag-rollback-reason"
                />
              </div>
            )}

            {outcome && outcome.kind !== 'rolled-back' && (
              <div
                role="alert"
                className="bg-red-50 border border-red-200 rounded p-3 text-red-700 text-sm [overflow-wrap:anywhere]"
                data-testid="flag-rollback-error"
              >
                {outcome.message}
              </div>
            )}

            {outcome?.kind === 'rolled-back' && (
              <div
                role="status"
                className="bg-green-50 border border-green-200 rounded p-3 text-green-800 text-sm [overflow-wrap:anywhere]"
                data-testid="flag-rollback-success"
              >
                {[
                  rolledBackText(flagName),
                  outcome.paused > 0 ? pausedSchedulesText(outcome.paused) : null,
                  outcome.pending ? ROLLED_BACK_PENDING : null,
                ]
                  .filter(Boolean)
                  .join(' ')}
              </div>
            )}

            <div className="flex justify-end gap-3">
              <button
                ref={cancel}
                type="button"
                onClick={close}
                aria-disabled={rolling ? true : undefined}
                className="px-4 py-2 text-sm font-medium border border-slate-300 rounded hover:bg-slate-50 aria-disabled:opacity-60 aria-disabled:cursor-not-allowed"
                data-testid="flag-rollback-cancel"
              >
                {done ? 'Close' : 'Cancel'}
              </button>
              {!done && (
                <button
                  type="button"
                  onClick={() => void confirm()}
                  aria-disabled={rolling ? true : undefined}
                  className="px-4 py-2 text-sm font-medium bg-red-600 text-white rounded hover:bg-red-700 aria-disabled:opacity-60 aria-disabled:cursor-not-allowed"
                  data-testid="flag-rollback-confirm"
                >
                  {rolling ? 'Rolling back...' : 'Confirm Rollback'}
                </button>
              )}
            </div>
          </div>
        </Dialog>
      )}
    </>
  );
}
