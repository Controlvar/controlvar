import React, { useEffect, useRef, useState } from 'react';
import { ApiError } from '@/services/api';
import { computedAtText } from './ConversionWindowNotice';

/*
 * The results page's Refresh results button and the line beside it, which
 * says when the results on screen were computed.
 *
 * Fixed words, the same for every role: the server's text is never shown.
 */
export const REFRESH_LABEL = 'Refresh results';
export const REFRESHING_LABEL = 'Refreshing…';
export const REFRESHING_STATUS = 'Computing results now.';

/**
 * How long the button rests after an attempt, from the moment it settles
 * (whether it succeeded or failed), and after a 429 whose `Retry-After` is 0
 * or could not be read. The Live tab sends its snapshots at the same interval.
 */
export const REFRESH_REST_SECONDS = 30;

/** "Results computed 1 Dec 2026, 16:31:05 UTC"; null for a time that cannot be read. */
export function computedLine(computedAt: string | null | undefined): string | null {
  const at = computedAtText(computedAt, { seconds: true });
  return at ? `Results computed ${at}` : null;
}

/** A refresh that failed: the results on screen stay, and the line says which they are. */
export function refreshFailedText(computedAt: string | null | undefined): string {
  const at = computedAtText(computedAt, { seconds: true });
  return at
    ? `The results could not be refreshed. Showing results computed ${at}.`
    : 'The results could not be refreshed.';
}

/** A 429: the wait is the `Retry-After` the API sent, or the rest above. */
export function tooManyRequestsText(seconds: number): string {
  return `Too many requests. Try again in ${seconds} ${seconds === 1 ? 'second' : 'seconds'}.`;
}

type Outcome = { kind: 'none' } | { kind: 'failed' } | { kind: 'limited'; seconds: number };

interface ResultsRefreshProps {
  /** The `computed_at` of the results on screen. */
  computedAt: string | null | undefined;
  /**
   * Computes the results again and puts them on the page. It rejects when
   * they could not be computed; the page then keeps the results it shows.
   */
  onRefresh: () => Promise<void>;
}

export function ResultsRefresh({ computedAt, onRefresh }: ResultsRefreshProps) {
  const [busy, setBusy] = useState(false);
  const [resting, setResting] = useState(false);
  const [outcome, setOutcome] = useState<Outcome>({ kind: 'none' });
  // The guard is a ref, not the state above: two clicks in the same tick
  // both run before React renders the button as unavailable.
  const blocked = useRef(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const mounted = useRef(false);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      if (timer.current !== null) clearTimeout(timer.current);
    };
  }, []);

  const refresh = async () => {
    if (blocked.current) return;
    blocked.current = true;
    setBusy(true);
    setOutcome({ kind: 'none' });
    let rest = REFRESH_REST_SECONDS;
    try {
      await onRefresh();
    } catch (e) {
      if (e instanceof ApiError && e.status === 429) {
        // A wait of 0, or none it can read, rests as long as any attempt.
        rest = e.retryAfter && e.retryAfter > 0 ? e.retryAfter : REFRESH_REST_SECONDS;
        setOutcome({ kind: 'limited', seconds: rest });
      } else {
        setOutcome({ kind: 'failed' });
      }
    }
    // A 403 or 404 replaces the page, which unmounts the button: nothing is left to rest.
    if (!mounted.current) return;
    setBusy(false);
    setResting(true);
    timer.current = setTimeout(() => {
      timer.current = null;
      blocked.current = false;
      setResting(false);
      // "Try again in N seconds" is over; a failure's line stays true until the next try.
      setOutcome((o) => (o.kind === 'limited' ? { kind: 'none' } : o));
    }, rest * 1000);
  };

  const line = computedLine(computedAt);
  const unavailable = busy || resting;

  return (
    <div className="space-y-2" data-testid="results-refresh">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        {/* `aria-disabled`, not `disabled`: the button keeps focus while it works. */}
        <button
          type="button"
          onClick={() => void refresh()}
          aria-disabled={unavailable ? true : undefined}
          className="px-3 py-1.5 text-sm font-medium text-slate-700 bg-white border border-slate-300 rounded hover:bg-slate-50 focus:outline-none focus:ring-2 focus:ring-blue-500 aria-disabled:opacity-60 aria-disabled:cursor-not-allowed aria-disabled:hover:bg-white transition-colors"
        >
          {busy ? REFRESHING_LABEL : REFRESH_LABEL}
        </button>
        {line && (
          <p className="text-sm text-slate-700" data-testid="results-computed-at">
            {line}
          </p>
        )}
      </div>
      <p role="status" aria-live="polite" className="sr-only" data-testid="results-refresh-status">
        {busy ? REFRESHING_STATUS : ''}
      </p>
      {outcome.kind === 'failed' && (
        <p
          role="alert"
          className="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700"
          data-testid="results-refresh-failed"
        >
          {refreshFailedText(computedAt)}
        </p>
      )}
      {outcome.kind === 'limited' && (
        <p
          role="alert"
          className="rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-800"
          data-testid="results-refresh-limited"
        >
          {tooManyRequestsText(outcome.seconds)}
        </p>
      )}
    </div>
  );
}
