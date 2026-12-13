import React, { useEffect, useRef, useState } from 'react';
import { createApiKey, DEFAULT_KEY_ENVIRONMENT, type CreatedKey } from '@/components/admin/api-keys/keyEnvironment';
import { apiBase } from '@/services/api';
import { previewErrorText } from '@/services/visualPreview';
import { siteTag } from '@/utils/siteTag';

/** The website key's words (#1545). */
export const WEBSITE_KEY_COPY = {
  heading: 'Website keys',
  create: 'Create a key for your website',
  shownOnce: "Copy this key now. It won't be shown again.",
  copy: 'Copy',
  copied: 'Copied',
  copyFailed: 'Could not copy. Select the key and copy it.',
  done: 'Done',
  failed: 'Could not create the key.',
  /** What the key can do: each sentence is pinned by a test named in the pull request. */
  about:
    'This key goes in your page, so anyone who opens the page can read it. It can do anything a browser SDK key can do. ' +
    'It has no scopes, so the routes that need sdk:ruleset or mcp:read refuse it. It answers for whichever visitor id it ' +
    'is sent: which variant that id gets, whether it is in a segment, and which experiments it is assigned to. The key is ' +
    'yours: if your Controlvar account is turned off it stops working, and visitors see your pages as they are.',
  tagIntro: 'Put this tag first in the <head> of each page on this site:',
  copyTag: 'Copy the tag',
  tagCopied: 'Tag copied',
  tagCopyFailed: 'Could not copy. Select the tag and copy it.',
  noKeyTag: 'Create a key for this site to get its tag, with the key in it.',
} as const;

/** The tag for a key just created: this dashboard's addresses and the key. */
export function tagForKey(apiKey: string): string {
  return siteTag({ dashboardOrigin: window.location.origin, apiUrl: apiBase(), apiKey });
}

/** A website key's name: "Website: shop.example.com". */
export function websiteKeyName(host: string): string {
  return `Website: ${host}`;
}

/** One site's key and its tag: created on request, shown once, held only while they are shown. */
function SiteKey({ host }: { host: string }) {
  const [key, setKey] = useState<CreatedKey | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [copy, setCopy] = useState<'idle' | 'copied' | 'failed'>('idle');
  const [tagCopy, setTagCopy] = useState<'idle' | 'copied' | 'failed'>('idle');
  const alertRef = useRef<HTMLParagraphElement>(null);
  const shownRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (error !== null) alertRef.current?.focus();
  }, [error]);
  useEffect(() => {
    if (key !== null) shownRef.current?.focus();
  }, [key]);

  const create = async () => {
    setBusy(true);
    setError(null);
    setCopy('idle');
    setTagCopy('idle');
    try {
      // No scopes; the API's default environment (production) and no expiry.
      setKey(await createApiKey({ name: websiteKeyName(host), environment: DEFAULT_KEY_ENVIRONMENT, scopes: [] }));
    } catch (err) {
      setError(previewErrorText(err, WEBSITE_KEY_COPY.failed));
    } finally {
      setBusy(false);
    }
  };

  const copyKey = async () => {
    if (key === null) return;
    try {
      if (!navigator.clipboard) throw new Error('No clipboard');
      await navigator.clipboard.writeText(key.key);
      setCopy('copied');
    } catch {
      setCopy('failed');
    }
  };

  // Made from the key shown: there is no tag without it.
  const tag = key === null ? null : tagForKey(key.key);
  const copyTag = async () => {
    if (tag === null) return;
    try {
      if (!navigator.clipboard) throw new Error('No clipboard');
      await navigator.clipboard.writeText(tag);
      setTagCopy('copied');
    } catch {
      setTagCopy('failed');
    }
  };

  const button = 'px-3 py-1.5 rounded-md text-sm font-medium bg-white text-slate-700 border border-slate-300 hover:bg-slate-50 disabled:opacity-50';
  return (
    <li className="py-2" data-testid="website-key">
      <p className="font-medium text-slate-800 break-words">{host}</p>
      {key === null ? (
        <>
          <button
            type="button"
            className={`mt-1 ${button}`}
            aria-label={`${WEBSITE_KEY_COPY.create}: ${host}`}
            disabled={busy}
            onClick={() => void create()}
          >
            {WEBSITE_KEY_COPY.create}
          </button>
          <p className="mt-1 text-slate-700" data-testid="website-tag-none">
            {WEBSITE_KEY_COPY.noKeyTag}
          </p>
        </>
      ) : (
        <div ref={shownRef} tabIndex={-1} className="mt-1 rounded-md border border-amber-200 bg-amber-50 p-3 focus:outline-none" data-testid="website-key-shown">
          <p className="text-amber-900">{WEBSITE_KEY_COPY.shownOnce}</p>
          <code className="mt-1 block break-all text-xs text-slate-900" data-testid="website-key-value">
            {key.key}
          </code>
          <div className="mt-2 flex flex-wrap gap-2">
            <button type="button" className={button} onClick={() => void copyKey()}>
              {WEBSITE_KEY_COPY.copy}
            </button>
            <button type="button" className={button} onClick={() => setKey(null)}>
              {WEBSITE_KEY_COPY.done}
            </button>
          </div>
          <p aria-live="polite" className="mt-1 text-slate-700">
            {copy === 'copied' ? WEBSITE_KEY_COPY.copied : copy === 'failed' ? WEBSITE_KEY_COPY.copyFailed : ''}
          </p>
          <p className="mt-3 text-amber-900">{WEBSITE_KEY_COPY.tagIntro}</p>
          <code className="mt-1 block select-all break-all text-xs text-slate-900" data-testid="website-tag">
            {tag}
          </code>
          <div className="mt-2 flex flex-wrap gap-2">
            <button type="button" className={button} onClick={() => void copyTag()}>
              {WEBSITE_KEY_COPY.copyTag}
            </button>
          </div>
          <p aria-live="polite" className="mt-1 text-slate-700" data-testid="website-tag-status">
            {tagCopy === 'copied' ? WEBSITE_KEY_COPY.tagCopied : tagCopy === 'failed' ? WEBSITE_KEY_COPY.tagCopyFailed : ''}
          </p>
        </div>
      )}
      {error !== null && (
        <p ref={alertRef} role="alert" tabIndex={-1} className="mt-1 text-sm text-red-700 focus:outline-none" data-testid="website-key-error">
          {error}
        </p>
      )}
    </li>
  );
}

/**
 * "Website keys" (#1545): one [Create a key for your website] per site the
 * experiment's pages are on. Any signed-in user may create their own key.
 * The key has no scopes, and it is shown once, with the site's tag.
 */
export function WebsiteKeys({ hosts }: { hosts: string[] }) {
  if (hosts.length === 0) return null;
  return (
    <section aria-labelledby="website-keys-heading" className="mt-4" data-testid="website-keys">
      <h3 id="website-keys-heading" className="text-sm font-semibold text-slate-700">
        {WEBSITE_KEY_COPY.heading}
      </h3>
      <p className="mt-1 text-sm text-slate-700">{WEBSITE_KEY_COPY.about}</p>
      <ul className="mt-1 divide-y divide-slate-100 text-sm">
        {hosts.map((host) => (
          <SiteKey key={host} host={host} />
        ))}
      </ul>
    </section>
  );
}
