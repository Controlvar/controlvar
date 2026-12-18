/**
 * Split URL testing on ShopLab's server: decide, for one request of a split URL test's
 * control page, whether to send the visitor to their variant. It follows the rules of
 * docs/api/split-url.md ("Set it up in your server or edge") and ports the reference
 * integration's SplitUrl.answer(); src/proxy.ts applies the answer to a Next.js request.
 *
 * Pure: the HTTP call, the clock and the new visitor id are passed in, so every rule is
 * tested without a server or a wall clock. It redirects only within ShopLab's own
 * origin: the request's protocol and Host header. The Location it sends is built from
 * that origin and the variant's path and query, and the redirect path begins with a
 * single slash. A log line names a reason, never the key, a visitor id or a location.
 */

export const COOKIE_NAME = 'controlvar_uid';
export const COOKIE_MAX_AGE_SECONDS = 30 * 86400;
export const ROUTES_PATH = '/api/v1/tracking/split-url/routes';
export const ASSIGN_PATH = '/api/v1/tracking/split-url/assign';
export const ROUTES_TIMEOUT_MS = 1000;
export const ASSIGN_TIMEOUT_MS = 1500;
/** After a failure, no call for this many seconds. */
export const SKIP_SECONDS = 30;
export const MIN_MAX_AGE = 10;
export const MAX_MAX_AGE = 300;
export const MAX_QUERY_LENGTH = 8192;
export const MAX_USER_AGENT_LENGTH = 1024;
export const MAX_ID_LENGTH = 255;
const NOT_ENROLLED = new Set(['holdout', 'mutual_exclusion', 'targeting', 'coverage', 'not_entry']);

export type Header = [string, string];

export interface HttpAnswer {
  status: number;
  body: string;
}

/** One HTTP request: its status and body. Rejects with HttpFailure when there is none. */
export type Http = (
  method: 'GET' | 'POST',
  url: string,
  headers: Record<string, string>,
  body: string | null,
  timeoutMs: number,
) => Promise<HttpAnswer>;

/** No answer: `timeout` or `unreachable`. */
export class HttpFailure extends Error {
  constructor(readonly reason: 'timeout' | 'unreachable') {
    super(reason);
  }
}

/** What the server knows of one request. */
export interface SplitRequest {
  method: string;
  /** `http:` or `https:`. */
  protocol: string;
  /** The Host header as sent. */
  host: string;
  /** The path as sent, not percent-decoded. */
  path: string;
  /** The query string, without the `?`. */
  query: string;
  /** Every Cookie header, joined with "; ". */
  cookie: string;
  userAgent: string | null;
  /** A `Sec-Purpose` or `Purpose` header names a prefetch. */
  prefetch: boolean;
  /** A Next.js data request (`x-nextjs-data`), which loads no page. */
  dataRequest: boolean;
}

export type Outcome = 'redirected' | 'served' | 'not-enrolled' | 'skipped' | 'failed' | 'not-routed';

/** A redirect (status 302 and its headers), or the page with headers added. */
export interface SplitAnswer {
  outcome: Outcome;
  status: 302 | null;
  headers: Header[];
  /** The page served is a split URL test's entry: it is sent with Cache-Control: private. */
  entry: boolean;
}

export interface Route {
  experiment_key: string;
  host: string;
  path: string;
}

export interface SplitUrlOptions {
  apiUrl: string;
  apiKey: string;
  http: Http;
  /** Seconds, never going back. */
  clock: () => number;
  newId: () => string;
  log: (line: string) => void;
}

/** A request's host and path as the routes table writes them. */
export function entryOf(host: string, rawPath: string): string {
  let name = host.toLowerCase();
  name = name.startsWith('[') ? name.slice(0, name.indexOf(']') + 1) : name.split(':')[0];
  const path = rawPath.length > 1 && rawPath.endsWith('/') ? rawPath.slice(0, -1) : rawPath;
  return `${name} ${path}`;
}

/** Whether the API accepts the text: no NUL and no lone surrogate. */
export function storable(text: string): boolean {
  for (let i = 0; i < text.length; i += 1) {
    const c = text.charCodeAt(i);
    if (c === 0) return false;
    if (c >= 0xd800 && c <= 0xdbff) {
      const next = text.charCodeAt(i + 1);
      if (next >= 0xdc00 && next <= 0xdfff) {
        i += 1;
        continue;
      }
      return false;
    }
    if (c >= 0xdc00 && c <= 0xdfff) return false;
  }
  return true;
}

/** The query string when the API accepts it, else null: the visitor is still routed. */
export function queryToSend(query: string): string | null {
  if (!query || query.length > MAX_QUERY_LENGTH || !storable(query)) return null;
  for (const c of query) {
    const code = c.charCodeAt(0);
    if (c === '#' || /\s/.test(c) || code < 32 || code === 127) return null;
  }
  return query;
}

/** The User-Agent's first 1024 characters when the API accepts them, else null. */
export function userAgentToSend(userAgent: string | null): string | null {
  const first = Array.from(userAgent ?? '').slice(0, MAX_USER_AGENT_LENGTH).join('');
  return first && storable(first) ? first : null;
}

const NOT_PRINTABLE = new RegExp('[\\p{C}\\p{Z}]', 'u');

/** A visitor id the cookie may hold: 1-255 printable characters. */
export function usableId(id: string): boolean {
  const characters = Array.from(id);
  if (characters.length === 0 || characters.length > MAX_ID_LENGTH) return false;
  return characters.every((c) => c === ' ' || !NOT_PRINTABLE.test(c));
}

/** The first value of the cookie *name* in a Cookie header, or undefined. */
export function readCookie(header: string, name: string): string | undefined {
  for (const part of header.split(';')) {
    const piece = part.trim();
    const at = piece.indexOf('=');
    const key = at === -1 ? piece : piece.slice(0, at);
    if (key === name) return at === -1 ? '' : piece.slice(at + 1);
  }
  return undefined;
}

export function visitorCookie(id: string): string {
  return `${COOKIE_NAME}=${id}; Max-Age=${COOKIE_MAX_AGE_SECONDS}; Path=/; SameSite=Lax; Secure`;
}

/**
 * ShopLab's own origin for a request: its protocol and Host header. Null unless the Host
 * header is a host and an optional port that parse back to themselves (a default port
 * may be written or not).
 */
export function ownOrigin(protocol: string, host: string): string | null {
  const given = host.toLowerCase();
  let url: URL;
  try {
    url = new URL(`${protocol}//${given}`);
  } catch {
    return null;
  }
  const defaultPort = url.protocol === 'https:' ? '443' : '80';
  if (url.host !== given && `${url.host}:${defaultPort}` !== given) return null;
  return url.origin;
}

/**
 * Where to send a visitor the API redirects: the own origin, then the API location's
 * path and query, when the location is an http or https URL on that origin whose path
 * begins with a single slash. Otherwise the reason it is not followed.
 */
export function redirectTarget(
  location: unknown,
  origin: string,
): { target: string } | { refused: 'unparseable' | 'cross-origin' } {
  if (typeof location !== 'string' || location.includes('\r') || location.includes('\n')) {
    return { refused: 'unparseable' };
  }
  let url: URL;
  try {
    url = new URL(location);
  } catch {
    return { refused: 'unparseable' };
  }
  if (url.protocol !== 'http:' && url.protocol !== 'https:') return { refused: 'cross-origin' };
  if (url.origin !== origin) return { refused: 'cross-origin' };
  if (!url.pathname.startsWith('/') || url.pathname.startsWith('//')) return { refused: 'cross-origin' };
  return { target: `${origin}${url.pathname}${url.search}` };
}

class Failed extends Error {
  constructor(readonly reason: string) {
    super(reason);
  }
}

/** A 4xx about one request (not 401, 403 or 429): logged, and the next visitor is still asked about. */
function oneRequest(reason: string): boolean {
  const status = Number(reason);
  return Number.isInteger(status) && status >= 400 && status < 500 && ![401, 403, 429].includes(status);
}

const NOT_ROUTED: SplitAnswer = { outcome: 'not-routed', status: null, headers: [], entry: false };

export interface Splitter {
  answer(request: SplitRequest): Promise<SplitAnswer>;
}

/** Keeps the routes table and decides each request. */
export class SplitUrl implements Splitter {
  private table: Map<string, Route> | null = null;
  private expires = 0;
  private skipUntil = 0;
  private pending: Promise<Map<string, Route>> | null = null;

  constructor(private readonly options: SplitUrlOptions) {}

  private async call(method: 'GET' | 'POST', path: string, payload: unknown, timeoutMs: number): Promise<unknown> {
    const headers: Record<string, string> = { 'X-API-Key': this.options.apiKey, Accept: 'application/json' };
    let body: string | null = null;
    if (payload !== null) {
      headers['Content-Type'] = 'application/json';
      body = JSON.stringify(payload);
    }
    let answer: HttpAnswer;
    try {
      answer = await this.options.http(method, this.options.apiUrl + path, headers, body, timeoutMs);
    } catch (error) {
      throw new Failed(error instanceof HttpFailure ? error.reason : 'unreachable');
    }
    if (answer.status !== 200) throw new Failed(String(answer.status));
    try {
      return JSON.parse(answer.body);
    } catch {
      throw new Failed('unparseable');
    }
  }

  private failed(reason: string, skip = true): void {
    this.options.log(`split_url_failed status=${reason}`);
    if (skip) this.skipUntil = this.options.clock() + SKIP_SECONDS;
  }

  /** The routes table, fetched again after its max_age; the last one kept when a fetch fails. */
  async routes(): Promise<Map<string, Route>> {
    const now = this.options.clock();
    if (this.table !== null && now < this.expires) return this.table;
    if (now < this.skipUntil) return this.table ?? new Map();
    if (this.pending === null) {
      this.pending = this.fetchRoutes(now).finally(() => {
        this.pending = null;
      });
    }
    return this.pending;
  }

  private async fetchRoutes(now: number): Promise<Map<string, Route>> {
    let reply: unknown;
    try {
      reply = await this.call('GET', ROUTES_PATH, null, ROUTES_TIMEOUT_MS);
    } catch (error) {
      if (!(error instanceof Failed)) throw error;
      this.failed(error.reason);
      return this.table ?? new Map();
    }
    const parsed = parseRoutes(reply);
    if (parsed === null) {
      this.failed('unparseable');
      return this.table ?? new Map();
    }
    this.table = parsed.table;
    this.expires = now + parsed.maxAge;
    return parsed.table;
  }

  async answer(request: SplitRequest): Promise<SplitAnswer> {
    const route = (await this.routes()).get(entryOf(request.host, request.path));
    if (route === undefined) return NOT_ROUTED;
    const skipped: SplitAnswer = {
      outcome: 'skipped',
      status: null,
      headers: [['X-Split-URL', 'skipped']],
      entry: request.method === 'GET',
    };
    if (request.method !== 'GET' || request.prefetch || request.dataRequest) return skipped;
    let id = readCookie(request.cookie, COOKIE_NAME);
    if (id !== undefined && !usableId(id)) return skipped;
    const cookie: Header[] = [];
    if (id === undefined) {
      id = this.options.newId();
      cookie.push(['Set-Cookie', visitorCookie(id)]);
    }
    const failed: SplitAnswer = {
      outcome: 'failed',
      status: null,
      headers: [...cookie, ['X-Split-URL', 'failed']],
      entry: true,
    };
    if (this.options.clock() < this.skipUntil) return failed;
    const origin = ownOrigin(request.protocol, request.host);
    if (origin === null) {
      // No own origin to redirect within: nothing is asked, so nothing is recorded.
      this.failed('cross-origin', false);
      return failed;
    }
    const payload = {
      experiment_key: route.experiment_key,
      user_id: id,
      host: route.host,
      path: request.path,
      query: queryToSend(request.query),
      user_agent: userAgentToSend(request.userAgent),
    };
    let reply: unknown;
    try {
      reply = await this.call('POST', ASSIGN_PATH, payload, ASSIGN_TIMEOUT_MS);
    } catch (error) {
      if (!(error instanceof Failed)) throw error;
      this.failed(error.reason, !oneRequest(error.reason));
      return failed;
    }
    if (reply === null || typeof reply !== 'object' || !('action' in reply) || !('location' in reply) || !('reason' in reply)) {
      this.failed('unparseable');
      return failed;
    }
    const { action, location, reason } = reply as { action: unknown; location: unknown; reason: unknown };
    if (action === 'redirect') {
      const where = redirectTarget(location, origin);
      if ('refused' in where) {
        this.failed(where.refused, false);
        return failed;
      }
      return {
        outcome: 'redirected',
        status: 302,
        headers: [['Location', where.target], ['Cache-Control', 'no-store'], ...cookie, ['X-Split-URL', 'redirected']],
        entry: false,
      };
    }
    const outcome = typeof reason === 'string' && NOT_ENROLLED.has(reason) ? 'not-enrolled' : 'served';
    return { outcome, status: null, headers: [...cookie, ['X-Split-URL', outcome]], entry: true };
  }
}

function parseRoutes(reply: unknown): { table: Map<string, Route>; maxAge: number } | null {
  if (reply === null || typeof reply !== 'object') return null;
  const { routes, max_age: maxAge } = reply as { routes?: unknown; max_age?: unknown };
  if (!Array.isArray(routes) || typeof maxAge !== 'number' || !Number.isFinite(maxAge)) return null;
  const table = new Map<string, Route>();
  for (const item of routes) {
    if (item === null || typeof item !== 'object') return null;
    const { experiment_key: key, host, path } = item as Record<string, unknown>;
    if (typeof key !== 'string' || typeof host !== 'string' || typeof path !== 'string') return null;
    table.set(`${host} ${path}`, { experiment_key: key, host, path });
  }
  return { table, maxAge: Math.min(Math.max(Math.trunc(maxAge), MIN_MAX_AGE), MAX_MAX_AGE) };
}

/** Without the server's API key: nothing is asked, every request is served with
 * `X-Split-URL: failed`, and the log says so once. */
export class NoKey implements Splitter {
  private warned = false;

  constructor(private readonly log: (line: string) => void) {}

  async answer(): Promise<SplitAnswer> {
    if (!this.warned) {
      this.warned = true;
      this.log('split_url_failed status=no-key');
    }
    return { outcome: 'failed', status: null, headers: [['X-Split-URL', 'failed']], entry: false };
  }
}

export function createSplitter(options: SplitUrlOptions): Splitter {
  return options.apiKey ? new SplitUrl(options) : new NoKey(options.log);
}

/** The Http that ShopLab's server uses: fetch, with a timeout. */
export const fetchHttp: Http = async (method, url, headers, body, timeoutMs) => {
  const controller = new AbortController();
  let timedOut = false;
  const timer = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);
  try {
    const response = await fetch(url, { method, headers, body, signal: controller.signal, redirect: 'manual', cache: 'no-store' });
    return { status: response.status, body: await response.text() };
  } catch {
    throw new HttpFailure(timedOut ? 'timeout' : 'unreachable');
  } finally {
    clearTimeout(timer);
  }
};
