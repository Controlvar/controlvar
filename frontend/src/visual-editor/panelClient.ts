/**
 * The visual editor panel's only API client (#1545). It calls the visual
 * editor's routes on the panel's own origin and nothing else, and keeps the
 * editor session's token in memory, in this module, for the life of the page:
 * it is never stored, never handed to the rest of the panel, and a new page
 * load starts without it.
 */

const SESSIONS = "/api/v1/visual-editor/sessions";
const CURRENT = `${SESSIONS}/current`;
/** The session token as the API sends it: opaque to the panel, base64url characters only. */
const TOKEN = /^[A-Za-z0-9_-]{16,256}$/;

/** Each panel page's session token, by the panel's window. In memory only. */
const tokens = new WeakMap<object, string>();

export interface EditorExperiment {
  id: string;
  name: string;
  [key: string]: unknown;
}

/** An editor session as the API answers it, without its token. */
export interface EditorSession {
  expires_at: string;
  site_origins: string[];
  experiment: EditorExperiment;
}

/**
 * What a call came to: the session; closed, with the API's own `detail` (a
 * 4xx); or failed (a 5xx, a network failure, or an answer the panel cannot
 * read), which says nothing about the session.
 */
export type ClientAnswer =
  | { kind: "ok"; session: EditorSession }
  | { kind: "closed"; status: number; detail: string }
  | { kind: "failed"; status: number | null };

export interface PanelClient {
  /** POST /sessions with the page's claim and the origin that handed it over. */
  exchange(claim: string, pageOrigin: string): Promise<ClientAnswer>;
  /** GET /sessions/current with the token from the exchange. */
  readSession(): Promise<ClientAnswer>;
}

type Fetch = (input: string, init: RequestInit) => Promise<Response>;

function session(body: unknown): EditorSession | null {
  if (typeof body !== "object" || body === null) return null;
  const { expires_at, site_origins, experiment } = body as Record<string, unknown>;
  if (typeof expires_at !== "string") return null;
  if (!Array.isArray(site_origins) || !site_origins.every((origin) => typeof origin === "string")) return null;
  if (typeof experiment !== "object" || experiment === null) return null;
  const { id, name } = experiment as Record<string, unknown>;
  if (typeof id !== "string" || typeof name !== "string") return null;
  return { expires_at, site_origins: [...site_origins], experiment: experiment as EditorExperiment };
}

async function readJson(response: Response): Promise<unknown> {
  try {
    return await response.json();
  } catch {
    return null;
  }
}

/** A refusal's answer: closed with the API's `detail` for a 4xx that carries one, else failed. */
async function refusal(response: Response): Promise<ClientAnswer> {
  if (response.status < 400 || response.status >= 500) return { kind: "failed", status: response.status };
  const body = await readJson(response);
  const detail = typeof body === "object" && body !== null ? (body as { detail?: unknown }).detail : undefined;
  if (typeof detail !== "string" || detail.length === 0) return { kind: "failed", status: response.status };
  return { kind: "closed", status: response.status, detail };
}

/**
 * The client of the panel page whose window is `owner`. `fetchImpl` is the
 * page's fetch.
 */
export function panelClient(owner: object, fetchImpl: Fetch): PanelClient {
  const call = async (path: string, init: RequestInit): Promise<Response | null> => {
    try {
      return await fetchImpl(path, { ...init, credentials: "omit", cache: "no-store", redirect: "error" });
    } catch {
      return null;
    }
  };

  return {
    async exchange(claim, pageOrigin) {
      const response = await call(SESSIONS, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ claim, page_origin: pageOrigin }),
      });
      if (response === null) return { kind: "failed", status: null };
      if (response.status !== 201) return refusal(response);
      const body = await readJson(response);
      const opened = session(body);
      const token = typeof body === "object" && body !== null ? (body as { token?: unknown }).token : undefined;
      if (opened === null || typeof token !== "string" || !TOKEN.test(token)) {
        return { kind: "failed", status: response.status };
      }
      tokens.set(owner, token);
      return { kind: "ok", session: opened };
    },

    async readSession() {
      const token = tokens.get(owner);
      if (token === undefined) return { kind: "failed", status: null };
      const response = await call(CURRENT, { method: "GET", headers: { Authorization: `Bearer ${token}` } });
      if (response === null) return { kind: "failed", status: null };
      if (response.status === 200) {
        const current = session(await readJson(response));
        return current === null ? { kind: "failed", status: 200 } : { kind: "ok", session: current };
      }
      const answer = await refusal(response);
      if (answer.kind === "closed") tokens.delete(owner);
      return answer;
    },
  };
}
