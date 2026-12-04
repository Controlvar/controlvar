/**
 * A visual experiment's preview links (#1545, beta): the experiment page
 * makes one per variant, on first use, and keeps it in memory for the page's
 * life. Anyone who has the link can open the preview, so it is shown and
 * copied on request and never stored.
 */
import { apiFetch, isApiError } from '@/services/api';

/** `PreviewLinkCreated`: the link, shown once, and when it stops working. */
export interface PreviewLink {
  url: string;
  expires_at: string;
}

/** `POST /api/v1/experiments/{id}/visual/preview-links` for one variant, with the API's default lifetime. */
export function createPreviewLink(experimentId: string, variantId: string): Promise<PreviewLink> {
  return apiFetch<PreviewLink>(`/api/v1/experiments/${encodeURIComponent(experimentId)}/visual/preview-links`, {
    method: 'POST',
    json: { variant_id: variantId },
  });
}

/** What a failed request shows: the API's own `detail` when it is text, else the client's message. */
export function previewErrorText(err: unknown, fallback: string): string {
  if (isApiError(err) && typeof err.detail === 'string' && err.detail !== '') return err.detail;
  return err instanceof Error && err.message ? err.message : fallback;
}
