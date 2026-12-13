import React, { useCallback, useEffect, useRef, useState } from 'react';
import type { VisualPage } from '@/types/experiments';
import { pageHosts } from '@/components/experiments/visualDraft';
import { checkPageOrigins, type PageOriginsAnswer } from '@/services/visualOrigins';
import { previewErrorText } from '@/services/visualPreview';

/** The words of a visual experiment's site checks (#1545). */
export const SITE_ORIGINS_COPY = {
  heading: 'Sites your Controlvar server accepts',
  checking: 'Checking your sites…',
  checkAgain: 'Check again',
  failed: 'Could not check your sites.',
  scriptToo: 'The script needs this too.',
} as const;

/** "shop.example.com: allowed". */
export function allowedText(host: string): string {
  return `${host}: allowed`;
}

/** "staging.example.com: not allowed yet." with the server's words for it, and that the script needs it too. */
export function notAllowedText(host: string, details: string[]): string {
  return [`${host}: not allowed yet.`, ...details, SITE_ORIGINS_COPY.scriptToo].join(' ');
}

/** A value's host, as the experiment page names its sites; null when it is not an address. */
function hostOf(url: string): string | null {
  return pageHosts([{ match: 'exact', url } as VisualPage])[0] ?? null;
}

export interface SiteRow {
  host: string;
  allowed: boolean;
  /** The server's words for each address of the site it does not accept, each once. */
  details: string[];
}

/**
 * One row per site, in the order first listed. A site is allowed only when
 * every address sent for it is: an http and an https page of one host are one
 * site, and the server answers each.
 */
export function siteRows(values: string[], answer: PageOriginsAnswer): SiteRow[] {
  const rows: SiteRow[] = [];
  values.forEach((value, index) => {
    const host = hostOf(value);
    if (host === null) return;
    let row = rows.find((r) => r.host === host);
    if (row === undefined) {
      row = { host, allowed: true, details: [] };
      rows.push(row);
    }
    const one = answer.origins[index];
    if (one === undefined || one.allowed !== true) {
      row.allowed = false;
      if (one !== undefined && typeof one.detail === 'string' && one.detail !== '' && !row.details.includes(one.detail)) {
        row.details.push(one.detail);
      }
    }
  });
  return rows;
}

/** The answer when it has the shape of the API's, with an answer for each value sent, in order; else null. */
function readAnswer(answer: unknown, values: string[]): PageOriginsAnswer | null {
  if (typeof answer !== 'object' || answer === null) return null;
  const a = answer as Partial<PageOriginsAnswer>;
  if (a.state !== 'ok' && a.state !== 'no_dashboard_origin' && a.state !== 'every_site_allowed') return null;
  if (!Array.isArray(a.origins)) return null;
  if (a.state !== 'ok') return typeof a.detail === 'string' && a.detail !== '' ? (a as PageOriginsAnswer) : null;
  if (a.origins.length !== values.length) return null;
  const each = a.origins.every(
    (o, index) =>
      typeof o === 'object' && o !== null && o.origin === values[index] && typeof o.allowed === 'boolean',
  );
  return each ? (a as PageOriginsAnswer) : null;
}

type Check =
  | { state: 'checking' }
  | { state: 'answered'; answer: PageOriginsAnswer }
  | { state: 'failed'; text: string };

/**
 * Whether the Controlvar server accepts each site of a visual experiment
 * (#1545): one call with the experiment's editor page and each of its
 * pages, as stored, on load and on [Check again]. Shown only to a user who may
 * change the experiment. The answer is held only while it is shown.
 */
export function SiteOrigins({ editorUrl, pages }: { editorUrl: string | null; pages: VisualPage[] }) {
  const values = Array.from(new Set([...(editorUrl !== null ? [editorUrl] : []), ...pages.map((p) => p.url)]));
  const key = JSON.stringify(values);
  const [check, setCheck] = useState<Check>({ state: 'checking' });
  const request = useRef(0);
  const statusRef = useRef<HTMLDivElement>(null);
  const [focusAfter, setFocusAfter] = useState(0);

  const run = useCallback(
    async (sent: string[], focus: boolean) => {
      const mine = ++request.current;
      setCheck({ state: 'checking' });
      let next: Check;
      try {
        const answer = readAnswer(await checkPageOrigins(sent), sent);
        next = answer === null ? { state: 'failed', text: SITE_ORIGINS_COPY.failed } : { state: 'answered', answer };
      } catch (err) {
        next = { state: 'failed', text: previewErrorText(err, SITE_ORIGINS_COPY.failed) };
      }
      if (mine !== request.current) return;
      setCheck(next);
      if (focus) setFocusAfter((n) => n + 1);
    },
    [],
  );

  useEffect(() => {
    void run(JSON.parse(key) as string[], false);
    return () => {
      request.current += 1;
    };
  }, [key, run]);

  useEffect(() => {
    if (focusAfter > 0) statusRef.current?.focus();
  }, [focusAfter]);

  if (values.length === 0) return null;
  return (
    <section aria-labelledby="site-origins-heading" className="mt-4" data-testid="site-origins">
      <h3 id="site-origins-heading" className="text-sm font-semibold text-slate-700">
        {SITE_ORIGINS_COPY.heading}
      </h3>
      <div
        ref={statusRef}
        role="status"
        tabIndex={-1}
        className="mt-1 text-sm text-slate-700 break-words focus:outline-none"
        data-testid="site-origins-status"
      >
        {check.state === 'checking' && <p>{SITE_ORIGINS_COPY.checking}</p>}
        {check.state === 'failed' && <p data-testid="site-origins-failed">{check.text}</p>}
        {check.state === 'answered' && check.answer.state !== 'ok' && (
          <p data-testid="site-origins-state">{check.answer.detail}</p>
        )}
        {check.state === 'answered' && check.answer.state === 'ok' && (
          <ul className="list-disc pl-5" data-testid="site-origins-rows">
            {siteRows(values, check.answer).map((row) => (
              <li key={row.host} data-testid="site-origin">
                {row.allowed ? allowedText(row.host) : notAllowedText(row.host, row.details)}
              </li>
            ))}
          </ul>
        )}
      </div>
      <button
        type="button"
        className="mt-1 px-3 py-1.5 rounded-md text-sm font-medium bg-white text-slate-700 border border-slate-300 hover:bg-slate-50"
        onClick={() => void run(values, true)}
      >
        {SITE_ORIGINS_COPY.checkAgain}
      </button>
    </section>
  );
}
