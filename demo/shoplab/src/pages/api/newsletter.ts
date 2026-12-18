/**
 * The landing pages' newsletter signup, on ShopLab's server. It counts the signup for
 * the landing page test: POST /api/v1/tracking/track with the server's API key, the
 * visitor-id cookie's id and the test's key, which is how a split URL test counts a
 * conversion (docs/api/split-url.md, "Count conversions"). Nothing the browser sends in
 * the request body is read or sent on: the address stays in the browser.
 */
import type { NextApiRequest, NextApiResponse } from 'next';
import { API_URL } from '@/lib/env';
import { LANDING_EXPERIMENT_KEY, SIGNUP_EVENT, serverApiKey } from '@/lib/server/controlvar';
import { COOKIE_NAME, readCookie, usableId } from '@/lib/server/splitUrl';

const TRACK_TIMEOUT_MS = 5000;

// The body is never parsed: nothing in it is used.
export const config = { api: { bodyParser: false } };

async function track(key: string, visitorId: string): Promise<{ ok: boolean; counted: boolean }> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), TRACK_TIMEOUT_MS);
  try {
    const answer = await fetch(`${API_URL}/api/v1/tracking/track`, {
      method: 'POST',
      headers: { 'X-API-Key': key, 'Content-Type': 'application/json', Accept: 'application/json' },
      body: JSON.stringify({ event_type: SIGNUP_EVENT, user_id: visitorId, experiment_key: LANDING_EXPERIMENT_KEY }),
      signal: controller.signal,
    });
    if (!answer.ok) return { ok: false, counted: false };
    let parsed: unknown = null;
    try {
      parsed = await answer.json();
    } catch {
      parsed = null;
    }
    const variantId = parsed !== null && typeof parsed === 'object' ? (parsed as { variant_id?: unknown }).variant_id : null;
    return { ok: true, counted: variantId !== null && variantId !== undefined };
  } catch {
    return { ok: false, counted: false };
  } finally {
    clearTimeout(timer);
  }
}

export default async function newsletter(req: NextApiRequest, res: NextApiResponse): Promise<void> {
  res.setHeader('Cache-Control', 'no-store');
  if (req.method !== 'POST') {
    res.setHeader('Allow', 'POST');
    res.status(405).json({ error: 'method not allowed' });
    return;
  }
  const visitorId = readCookie(req.headers.cookie ?? '', COOKIE_NAME);
  if (visitorId === undefined || !usableId(visitorId)) {
    res.status(400).json({ error: 'no visitor id' });
    return;
  }
  const key = serverApiKey();
  if (!key) {
    res.status(503).json({ error: 'not configured' });
    return;
  }
  const { ok, counted } = await track(key, visitorId);
  if (!ok) {
    res.status(502).json({ error: 'not recorded' });
    return;
  }
  res.status(200).json({ counted });
}
