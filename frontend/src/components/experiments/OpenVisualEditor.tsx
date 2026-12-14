import React, { useEffect, useRef, useState } from 'react';
import type { Experiment } from '@/types/experiments';
import { makeEditorLink } from '@/services/visualEditorLink';
import { previewErrorText } from '@/services/visualPreview';
import { openEmptyWindow, sendWindow } from '@/utils/newWindow';
import { readEditorUrl } from '@/components/experiments/visualDraft';

/** The words of [Open the visual editor] (#1545). */
export const OPEN_EDITOR_COPY = {
  open: 'Open the visual editor',
  failed: 'Could not open the visual editor.',
  blocked: 'Your browser blocked the window. Allow pop-ups for this site, then open the visual editor again.',
  /**
   * A visual draft with a start date: the API's own words for it
   * (`DATED_DRAFT` in backend/app/services/visual_editor.py, which a test
   * holds this equal to).
   */
  dated:
    'A visual draft with a start date cannot be opened in the editor: it starts on its own with the design it ' +
    'has then. Remove the start date to edit it.',
} as const;

/** "Opening https://shop.example.com/ in the editor…". */
export function openingText(editorUrl: string | null): string {
  return editorUrl === null ? 'Opening the editor…' : `Opening ${editorUrl} in the editor…`;
}

/** What the experiment page shows after an attempt to open the editor. */
export type EditorNotice =
  | { kind: 'opening'; editorUrl: string | null }
  | { kind: 'refused'; text: string }
  | { kind: 'blocked' };

/**
 * A notice left by guided setup for the page of the experiment it has just
 * created, which shows it once. Held in memory only.
 */
let leftNotice: { experimentId: string; notice: EditorNotice } | null = null;

export function leaveEditorNotice(experimentId: string, notice: EditorNotice): void {
  leftNotice = { experimentId, notice };
}

function noticeFor(experimentId: string): EditorNotice | null {
  return leftNotice !== null && leftNotice.experimentId === experimentId ? leftNotice.notice : null;
}

/**
 * Asks the API for the experiment's editor link and sends `win`, a window
 * opened by `openEmptyWindow` in the click, to it. On a refusal, or a link
 * that is not an http or https address, the window is closed. Answers what
 * the page then says.
 */
export async function sendToEditor(
  win: Window,
  experimentId: string,
  editorUrl: string | null,
): Promise<EditorNotice> {
  let url: string | null = null;
  let refusal: string = OPEN_EDITOR_COPY.failed;
  try {
    const link = await makeEditorLink(experimentId);
    if (typeof link?.open_url === 'string' && link.open_url !== '') url = link.open_url;
  } catch (err) {
    refusal = previewErrorText(err, OPEN_EDITOR_COPY.failed);
  }
  if (url === null || !sendWindow(win, url)) {
    win.close();
    return { kind: 'refused', text: refusal };
  }
  return { kind: 'opening', editorUrl };
}

interface OpenVisualEditorProps {
  experiment: Pick<Experiment, 'id' | 'status' | 'start_date' | 'visual_config'>;
}

/**
 * [Open the visual editor] (#1545), on a visual draft's page, for a user who
 * may change the experiment. The click opens a new window, asks the API for
 * the editor link and sends the window to it; a refusal closes the window and
 * shows the API's words. A draft with a start date cannot be opened: the
 * button is replaced by the API's sentence saying so.
 */
export function OpenVisualEditor({ experiment }: OpenVisualEditorProps) {
  const [notice, setNotice] = useState<EditorNotice | null>(() => noticeFor(experiment.id));
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const alertRef = useRef<HTMLParagraphElement>(null);
  const editorUrl = readEditorUrl(experiment);

  useEffect(() => {
    if (leftNotice !== null && leftNotice.experimentId === experiment.id) leftNotice = null;
  }, [experiment.id]);

  useEffect(() => {
    if (notice?.kind !== 'refused') return undefined;
    const alert = alertRef.current;
    alert?.focus();
    // In Firefox the window closed a moment ago can still hold the focus, so the call above may not take:
    // try once more on the next task.
    const again = setTimeout(() => {
      if (alert !== null && document.activeElement !== alert) alert.focus();
    }, 0);
    return () => clearTimeout(again);
  }, [notice]);

  if (experiment.start_date) {
    return (
      <p className="mt-3 text-sm text-slate-700" data-testid="visual-editor-dated">
        {OPEN_EDITOR_COPY.dated}
      </p>
    );
  }

  const open = async () => {
    if (busyRef.current) return;
    const win = openEmptyWindow();
    if (win === null) {
      setNotice({ kind: 'blocked' });
      return;
    }
    busyRef.current = true;
    setBusy(true);
    setNotice(null);
    const shown = await sendToEditor(win, experiment.id, editorUrl);
    setNotice(shown);
    busyRef.current = false;
    setBusy(false);
  };

  return (
    <div className="mt-3 text-sm">
      <button
        type="button"
        className="px-3 py-1.5 rounded-md text-sm font-medium bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50 focus:outline-none focus:ring-2 focus:ring-blue-600 focus:ring-offset-2"
        disabled={busy}
        onClick={() => void open()}
        data-testid="visual-editor-page"
      >
        {OPEN_EDITOR_COPY.open}
      </button>
      {notice?.kind === 'opening' && (
        <p role="status" className="mt-1 text-slate-700 break-words" data-testid="visual-editor-status">
          {openingText(notice.editorUrl)}
        </p>
      )}
      {notice?.kind === 'blocked' && (
        <p role="alert" className="mt-1 text-amber-900" data-testid="visual-editor-blocked">
          {OPEN_EDITOR_COPY.blocked}
        </p>
      )}
      {notice?.kind === 'refused' && (
        <p
          ref={alertRef}
          role="alert"
          tabIndex={-1}
          className="mt-1 text-red-700 break-words focus:outline-none"
          data-testid="visual-editor-error"
        >
          {notice.text}
        </p>
      )}
    </div>
  );
}
