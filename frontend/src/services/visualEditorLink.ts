/**
 * The link that opens a visual draft in the visual editor (#1545, beta). The
 * experiment page asks for one each time the user opens the editor, and the
 * new window goes straight to it. The link works once, within 120 seconds.
 */
import { apiFetch } from '@/services/api';

/** `EditorLinkOpened`: the link, and when it stops working. */
export interface EditorLink {
  open_url: string;
  expires_at: string;
}

/** `POST /api/v1/experiments/{id}/visual/editor-tickets`. */
export function makeEditorLink(experimentId: string): Promise<EditorLink> {
  return apiFetch<EditorLink>(`/api/v1/experiments/${encodeURIComponent(experimentId)}/visual/editor-tickets`, {
    method: 'POST',
  });
}
