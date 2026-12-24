import { appendFileSync, mkdirSync } from "node:fs";
import { dirname } from "node:path";
import type { APIRequestContext, APIResponse, Page } from "@playwright/test";
import { API_URL, TOKEN_STORAGE_KEY } from "../env";

/**
 * The oracles of the persona days (tests/personas, #1950).
 *
 * A persona card names, for every step of a day, the oracle that decides it:
 * an id and one of eight kinds. A spec decides that step by calling the
 * helper of that kind with that id. Each call appends one line to the oracle
 * log, `{id, kind, pass, expected, actual}`, and throws `OracleError` when the
 * check fails. tests/personas/check_run.py reads the log after the run and
 * fails a day whose card names an oracle the log does not hold, so a step
 * that "passes" without running its oracle is red.
 *
 * The log is a file (PERSONAS_ORACLE_LOG), never stdout: what it holds stays
 * on the machine that ran the day.
 */

export type OracleKind =
  | "api_state"
  | "api_refused"
  | "ui_matches_api"
  | "count_delta"
  | "hash_vector"
  | "audit_entry"
  | "text_exact"
  | "network_allowlist";

export const ORACLE_LOG = process.env.PERSONAS_ORACLE_LOG ?? "persona-results/oracle-log.jsonl";

/** The longest expected or actual value a log line keeps, in characters. */
const KEEP = 2000;

export class OracleError extends Error {
  constructor(id: string, message: string) {
    super(`ORACLE[${id}] ${message}`);
    this.name = "OracleError";
  }
}

function brief(value: unknown): string {
  const text = typeof value === "string" ? value : JSON.stringify(value);
  return text === undefined ? "undefined" : text.slice(0, KEEP);
}

/** Append one line to the oracle log (also the watcher's noise lines). */
export function writeLogLine(entry: Record<string, unknown>): void {
  mkdirSync(dirname(ORACLE_LOG), { recursive: true });
  appendFileSync(ORACLE_LOG, `${JSON.stringify(entry)}\n`);
}

/** JSON with object keys sorted, so two equal values have one spelling. */
export function canonical(value: unknown): string {
  return JSON.stringify(value, (_key, v: unknown) =>
    v && typeof v === "object" && !Array.isArray(v)
      ? Object.keys(v as Record<string, unknown>)
          .sort()
          .reduce<Record<string, unknown>>((out, k) => {
            out[k] = (v as Record<string, unknown>)[k];
            return out;
          }, {})
      : v,
  );
}

/**
 * Decide one oracle: `actual` must equal `expected` (as canonical JSON).
 * Logs the result, then throws `OracleError` with `message` on a mismatch.
 */
export function decide(
  id: string,
  kind: OracleKind,
  expected: unknown,
  actual: unknown,
  message = "",
): void {
  const pass = canonical(actual) === canonical(expected);
  writeLogLine({ id, kind, pass, expected: brief(expected), actual: brief(actual) });
  if (!pass) {
    throw new OracleError(id, `${message ? `${message}: ` : ""}expected ${brief(expected)}, got ${brief(actual)}`);
  }
}

export const apiState = (id: string, expected: unknown, actual: unknown, message?: string) =>
  decide(id, "api_state", expected, actual, message);
export const countDelta = (id: string, expected: unknown, actual: unknown, message?: string) =>
  decide(id, "count_delta", expected, actual, message);
export const hashVector = (id: string, expected: unknown, actual: unknown, message?: string) =>
  decide(id, "hash_vector", expected, actual, message);
export const uiMatchesApi = (id: string, api: unknown, ui: unknown, message?: string) =>
  decide(id, "ui_matches_api", api, ui, message);

/**
 * The API as the signed-in persona: the bearer token the dashboard stored
 * (TOKEN_STORAGE_KEY), sent straight to the API origin, not through the page.
 */
export class PersonaApi {
  constructor(
    private readonly request: APIRequestContext,
    private readonly token: string,
  ) {}

  static async of(page: Page): Promise<PersonaApi> {
    const token = await page.evaluate((key) => window.localStorage.getItem(key), TOKEN_STORAGE_KEY);
    if (!token) throw new Error("the persona's page holds no session token");
    return new PersonaApi(page.request, token);
  }

  private headers(): Record<string, string> {
    return { Authorization: `Bearer ${this.token}` };
  }

  get(path: string): Promise<APIResponse> {
    return this.request.get(`${API_URL}${path}`, { headers: this.headers() });
  }

  post(path: string, data: unknown): Promise<APIResponse> {
    return this.request.post(`${API_URL}${path}`, { headers: this.headers(), data });
  }

  /** Send `method path` as the persona, with `data` as the JSON body: how the candidate helpers below reach the API. */
  send(method: ApiMethod, path: string, data?: unknown): Promise<APIResponse> {
    return this.request.fetch(`${API_URL}${path}`, { method, headers: this.headers(), data });
  }

  /** GET `path`, requiring 200, and return the parsed body. */
  async json<T>(path: string): Promise<T> {
    const response = await this.get(path);
    if (response.status() !== 200) {
      throw new Error(`GET ${path}: ${response.status()}`);
    }
    return (await response.json()) as T;
  }
}

/*
 * The candidate gate's helpers (tests/personas/agent/reproduce.py).
 *
 * A candidate test decides its oracle only through these. Each takes a
 * declarative request and the expected value, makes the request itself as the
 * persona, computes `actual` from the answer itself, and, for a read, asks
 * again (bounded at POLL_MS) until `actual` equals `expected` before it
 * decides, so a value that settles a moment after a write is not a finding. A
 * write is sent once. A 429, a 5xx or a network error is the stack's fault,
 * not the product's: the helper throws StackError at once and decides nothing.
 *
 * Their oracle-log lines carry `helper` (the helper's name), and the API
 * helpers' also `auth: true` (the request carried the persona's token). The
 * gate reproduces a finding only from such a FAIL line, after at least one
 * such `api_state` PASS in the same run.
 *
 * The helpers above (`decide`, `apiState`, ...) are unchanged and write
 * neither field.
 */

/** The stack, not the product, failed a helper's request: a 429, a 5xx or no answer. */
export class StackError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "StackError";
  }
}

export type ApiMethod = "GET" | "POST" | "PUT" | "PATCH" | "DELETE";

/** One API request, as data. */
export interface ApiRequest {
  /** GET when absent. Only a GET is asked again while the value settles. */
  method?: ApiMethod;
  /** Under the API origin, e.g. "/api/v1/experiments". */
  path: string;
  /** The JSON body of a write. */
  body?: unknown;
  /**
   * Where the value is in the JSON answer: "" or absent for the whole body,
   * else dotted keys and array indexes ("variants.0.name"); "length" of an
   * array is its length. "$status" is the HTTP status instead.
   */
  pick?: string;
}

/** How long a read is asked again before the helper decides, in ms. */
export const POLL_MS = 10_000;
const POLL_STEPS_MS = [100, 250, 500, 1000];

function picked(value: unknown, pick: string | undefined): unknown {
  if (!pick) return value;
  let here: unknown = value;
  for (const key of pick.split(".")) {
    if (Array.isArray(here)) {
      here = key === "length" ? here.length : /^[0-9]+$/.test(key) ? here[Number(key)] : undefined;
    } else if (here !== null && typeof here === "object") {
      here = (here as Record<string, unknown>)[key];
    } else {
      return undefined;
    }
  }
  return here;
}

/** Send `request` once as the persona: its status, and its picked value (or `HTTP <status>` when not 2xx). */
async function observe(api: PersonaApi, request: ApiRequest): Promise<{ status: number; value: unknown }> {
  const method = request.method ?? "GET";
  let response: APIResponse;
  try {
    response = await api.send(method, request.path, request.body);
  } catch (error) {
    const first = String((error as Error)?.message ?? error).split("\n")[0];
    throw new StackError(`network error from ${method} ${request.path}: ${first}`);
  }
  const status = response.status();
  if (status === 429 || status >= 500) {
    throw new StackError(`${status} from ${method} ${request.path}`);
  }
  if (request.pick === "$status") return { status, value: status };
  if (status < 200 || status > 299) return { status, value: `HTTP ${status}` };
  const text = await response.text();
  let body: unknown;
  try {
    body = text === "" ? null : JSON.parse(text);
  } catch {
    return { status, value: "a body that is not JSON" };
  }
  return { status, value: picked(body, request.pick) };
}

/** Read until `settled` says so or POLL_MS has passed; a write is sent once. Returns the last reading. */
async function settle<T>(once: () => Promise<T>, settled: (value: T) => boolean, repeat: boolean): Promise<T> {
  const deadline = Date.now() + POLL_MS;
  for (let step = 0; ; step += 1) {
    const value = await once();
    if (!repeat || settled(value) || Date.now() >= deadline) return value;
    const wait = POLL_STEPS_MS[Math.min(step, POLL_STEPS_MS.length - 1)];
    await new Promise((resolve) => setTimeout(resolve, Math.min(wait, Math.max(0, deadline - Date.now()))));
  }
}

function decideAs(helper: string, auth: boolean, id: string, kind: OracleKind, expected: unknown, actual: unknown): void {
  const pass = canonical(actual) === canonical(expected);
  writeLogLine({ id, kind, pass, expected: brief(expected), actual: brief(actual), helper, ...(auth ? { auth } : {}) });
  if (!pass) {
    throw new OracleError(id, `expected ${brief(expected)}, got ${brief(actual)}`);
  }
}

const same = (expected: unknown) => (actual: unknown) => canonical(actual) === canonical(expected);
const isRead = (request: ApiRequest) => (request.method ?? "GET") === "GET";

/** api_state: the picked value of `request`'s answer is `expected`. */
export async function checkApiState(api: PersonaApi, id: string, request: ApiRequest, expected: unknown): Promise<void> {
  const seen = await settle(() => observe(api, request), (o) => same(expected)(o.value), isRead(request));
  decideAs("checkApiState", true, id, "api_state", expected, seen.value);
}

/** api_refused: `request` is answered with `status` (401, 403, 404, 422, ...). */
export async function checkApiRefused(api: PersonaApi, id: string, request: ApiRequest, status: number): Promise<void> {
  const asked = { ...request, pick: "$status" };
  const seen = await settle(() => observe(api, asked), (o) => o.status === status, isRead(request));
  decideAs("checkApiRefused", true, id, "api_refused", status, seen.status);
}

/** count_delta: after `action` (sent once, answered 2xx), the number `count` picks has moved by `delta`. */
export async function checkCountDelta(
  api: PersonaApi,
  id: string,
  count: ApiRequest,
  action: ApiRequest,
  delta: number,
): Promise<void> {
  const before = (await observe(api, count)).value;
  if (typeof before !== "number") {
    throw new Error(`checkCountDelta ${id}: the count is ${brief(before)}, not a number`);
  }
  const done = await observe(api, { ...action, pick: "$status" });
  if (done.status < 200 || done.status > 299) {
    throw new Error(`checkCountDelta ${id}: the action answered ${done.status}`);
  }
  const moved = async () => {
    const after = (await observe(api, count)).value;
    return typeof after === "number" ? after - before : brief(after);
  };
  const seen = await settle(moved, same(delta), isRead(count));
  decideAs("checkCountDelta", true, id, "count_delta", delta, seen);
}

/** The text of the first element with test id `testId` on `page` (a test id, never a CSS or XPath selector). */
async function shownText(page: Page, testId: string): Promise<string> {
  const found = page.getByTestId(testId);
  if ((await found.count()) === 0) return "(no element)";
  return (await found.first().innerText()).trim();
}

/** text_exact: the first element with test id `testId` on `page` shows exactly `expected`. */
export async function checkTextExact(page: Page, id: string, testId: string, expected: string): Promise<void> {
  const seen = await settle(() => shownText(page, testId), same(expected), true);
  decideAs("checkTextExact", false, id, "text_exact", expected, seen);
}

/** ui_matches_api: the first element with test id `testId` shows the value `request` picks, as text. */
export async function checkUiMatchesApi(
  page: Page,
  api: PersonaApi,
  id: string,
  testId: string,
  request: ApiRequest,
): Promise<void> {
  if (!isRead(request)) throw new Error(`checkUiMatchesApi ${id}: the request is not a GET`);
  const both = async () => {
    const answer = await observe(api, request);
    const value = typeof answer.value === "string" ? answer.value : brief(answer.value);
    return { api: value, ui: await shownText(page, testId) };
  };
  const seen = await settle(both, (b) => b.api === b.ui, true);
  decideAs("checkUiMatchesApi", true, id, "ui_matches_api", seen.api, seen.ui);
}
