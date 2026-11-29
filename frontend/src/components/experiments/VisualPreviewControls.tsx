import React, { useEffect, useRef, useState } from 'react';
import { createPreviewLink, previewErrorText, type PreviewLink } from '@/services/visualPreview';
import { qrCodeDataUrl } from '@/services/twoFactor';

/** The preview controls' words (#1545). */
export const PREVIEW_COPY = {
  preview: 'Preview',
  phone: 'Open a phone-sized window',
  code: 'Show a code for your phone',
  copyLink: 'Copy preview link',
  copy: 'Copy',
  copied: 'Copied',
  copyFailed: 'Could not copy. Select the link and copy it.',
  blocked: 'Your browser blocked the window. Allow pop-ups for this site, or open the preview on your phone.',
  making: 'Making a preview link…',
  failed: 'Could not make a preview link.',
  controls: 'Preview',
} as const;

/** "Anyone with this link can see this variant on your page until <date>. Opening it is not counted." */
export function previewNotice(expiresAt: string): string {
  const date = new Date(expiresAt);
  const when = Number.isNaN(date.getTime()) ? expiresAt : date.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
  return `Anyone with this link can see this variant on your page until ${when}. Opening it is not counted.`;
}

/** The code's text alternative, naming the variant. */
export function codeAlt(variant: string): string {
  return `Code that opens the preview of ${variant} on your phone`;
}

/** The phone-sized window: its name and size. */
export const PHONE_WINDOW = { name: 'controlvar-phone', features: 'popup,width=390,height=844' } as const;

/** Sends `win` to `url`, through a link in the window's own page. */
function sendWindow(win: Window, url: string): void {
  try {
    const link = win.document.createElement('a');
    link.href = url;
    link.rel = 'noopener noreferrer';
    win.document.body.appendChild(link);
    link.click();
  } catch {
    win.location.replace(url);
  }
}

interface VisualPreviewControlsProps {
  experimentId: string;
  variant: { id: string; name: string };
}

/**
 * A variant's preview (#1545): [Preview], [Open a phone-sized window], [Show
 * a code for your phone] and [Copy preview link]. The first one used makes
 * the variant's preview link (one request); the page keeps it in memory for
 * its life, and nothing stores it. A preview opens in a new window. A
 * refusal shows the API's words.
 */
export function VisualPreviewControls({ experimentId, variant }: VisualPreviewControlsProps) {
  const [link, setLink] = useState<PreviewLink | null>(null);
  const [making, setMaking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [blocked, setBlocked] = useState(false);
  const [code, setCode] = useState<string | null>(null);
  const [copy, setCopy] = useState<'idle' | 'copied' | 'failed'>('idle');
  const pending = useRef<Promise<PreviewLink | null> | null>(null);
  const alertRef = useRef<HTMLParagraphElement>(null);

  useEffect(() => {
    if (error !== null) alertRef.current?.focus();
  }, [error]);

  /** The variant's link: the one this page made, or a new one (one request, even for two quick clicks). */
  const ensure = (): Promise<PreviewLink | null> => {
    if (link !== null) return Promise.resolve(link);
    if (pending.current !== null) return pending.current;
    setMaking(true);
    setError(null);
    pending.current = createPreviewLink(experimentId, variant.id).then(
      (made) => {
        setLink(made);
        setMaking(false);
        return made;
      },
      (err: unknown) => {
        setError(previewErrorText(err, PREVIEW_COPY.failed));
        setMaking(false);
        pending.current = null;
        return null;
      },
    );
    return pending.current;
  };

  /** A window opened in the click itself (later, a browser may block it), then sent to the link. */
  const openWindow = async (name: string, features?: string) => {
    setBlocked(false);
    const win = window.open('', name, features);
    if (!win) {
      setBlocked(true);
      return;
    }
    win.opener = null;
    const made = await ensure();
    if (made === null) {
      win.close();
      return;
    }
    sendWindow(win, made.url);
  };

  const preview = () => {
    if (link !== null) {
      setBlocked(false);
      window.open(link.url, '_blank', 'noopener,noreferrer');
      return;
    }
    void openWindow('_blank');
  };

  const showCode = async () => {
    const made = await ensure();
    if (made === null) return;
    try {
      setCode(await qrCodeDataUrl(made.url));
    } catch {
      setCode(null);
    }
  };

  const copyLink = async () => {
    const made = await ensure();
    if (made === null) return;
    try {
      if (!navigator.clipboard) throw new Error('No clipboard');
      await navigator.clipboard.writeText(made.url);
      setCopy('copied');
    } catch {
      setCopy('failed');
    }
  };

  const button =
    'px-2.5 py-1 rounded-md text-xs font-medium bg-white text-slate-700 border border-slate-300 hover:bg-slate-50 disabled:opacity-50';
  return (
    <div className="mt-2 text-sm" data-testid="visual-preview">
      <div role="group" aria-label={`${PREVIEW_COPY.controls}: ${variant.name}`} className="flex flex-wrap gap-2">
        <button type="button" className={button} disabled={making} onClick={preview}>
          {PREVIEW_COPY.preview}
        </button>
        <button type="button" className={button} disabled={making} onClick={() => void openWindow(PHONE_WINDOW.name, PHONE_WINDOW.features)}>
          {PREVIEW_COPY.phone}
        </button>
        <button type="button" className={button} disabled={making} onClick={() => void showCode()}>
          {PREVIEW_COPY.code}
        </button>
        <button type="button" className={button} disabled={making} onClick={() => void copyLink()}>
          {PREVIEW_COPY.copyLink}
        </button>
      </div>
      <p aria-live="polite" className="mt-1 text-slate-600" data-testid="visual-preview-status">
        {making ? PREVIEW_COPY.making : copy === 'copied' ? PREVIEW_COPY.copied : copy === 'failed' ? PREVIEW_COPY.copyFailed : ''}
      </p>
      {blocked && (
        <p role="alert" className="mt-1 text-amber-900" data-testid="visual-preview-blocked">
          {PREVIEW_COPY.blocked}
        </p>
      )}
      {error !== null && (
        <p ref={alertRef} role="alert" tabIndex={-1} className="mt-1 text-red-700 focus:outline-none" data-testid="visual-preview-error">
          {error}
        </p>
      )}
      {link !== null && copy === 'failed' && code === null && (
        <code className="mt-1 block select-all break-all text-xs text-slate-800" data-testid="visual-preview-link-to-copy">
          {link.url}
        </code>
      )}
      {link !== null && (
        <p className="mt-1 text-slate-700" data-testid="visual-preview-notice">
          {previewNotice(link.expires_at)}
        </p>
      )}
      {link !== null && code !== null && (
        <div className="mt-2 flex flex-wrap items-start gap-3" data-testid="visual-preview-code">
          <img src={code} alt={codeAlt(variant.name)} width={164} height={164} />
          <div className="min-w-0">
            <code className="block break-all text-xs text-slate-800" data-testid="visual-preview-link">
              {link.url}
            </code>
            <button type="button" className={`mt-1 ${button}`} onClick={() => void copyLink()}>
              {PREVIEW_COPY.copy}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
