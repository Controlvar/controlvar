import { AttributedKeys } from './attribution';
import { UserKeyCache } from './cache';
import { ExperimentationError, asExperimentationError } from './errors';
import { DEFER, copyValue, isValueOfType } from './evaluator';
import { callExposureHook, exposureError } from './exposure';
import {
  DEFAULT_REFRESH_INTERVAL_MS,
  LocalEvaluation,
  LocalEvaluationStatus,
  MIN_REFRESH_INTERVAL_MS,
  ReadyResult,
} from './local';
import type {
  Assignment,
  AssignmentRecord,
  AssignResponse,
  BatchResponse,
  BatchResult,
  ClientConfig,
  ErrorReport,
  Exposure,
  FlagEvaluateResponse,
  FlagEvaluation,
  SwallowedOperation,
  TrackBody,
  TrackEvent,
  TrackOptions,
  UserContext,
} from './types';

const DEFAULT_TIMEOUT_MS = 5_000;
const DEFAULT_CACHE_TTL_MS = 300_000;
const DEFAULT_VARIANT = 'control';
/** Used when a 429 carries no parseable `Retry-After`. */
const DEFAULT_RETRY_AFTER_MS = 1_000;
/** Maximum events per `POST /api/v1/tracking/batch` request. */
const BATCH_LIMIT = 100;

/** A request's abort controller and the timer that fires it. */
interface Deadline {
  controller: AbortController;
  timer: ReturnType<typeof setTimeout>;
}

interface RequestInitLite {
  method?: 'GET' | 'POST';
  body?: unknown;
  /** Extra request headers (the ruleset poll sends `If-None-Match`). */
  headers?: Record<string, string>;
  /** Internal: set on the single retry after a 429. */
  retried?: boolean;
}

/** Thrown at construction when `evaluation: 'local'` is used in a browser. */
export const BROWSER_LOCAL_EVALUATION_MESSAGE =
  "evaluation: 'local' downloads every flag's targeting rules, including the values in them, and " +
  "is for server-side code. In a browser, leave evaluation at its default ('server').";

function inBrowser(): boolean {
  const scope = globalThis as { window?: { document?: unknown } };
  return typeof scope.window !== 'undefined' && scope.window !== null && typeof scope.window.document !== 'undefined';
}

function encode(value: string): string {
  return encodeURIComponent(value);
}

/**
 * `&context=<url-encoded JSON>` for a flag query string, or `''` when the
 * attributes are missing or an empty object (nothing is sent then).
 */
function contextQuery(attributes: Record<string, unknown> | undefined): string {
  if (!attributes || typeof attributes !== 'object' || Object.keys(attributes).length === 0) return '';
  return `&context=${encode(JSON.stringify(attributes))}`;
}

/**
 * A request path without its query string, as a request error message names it:
 * `/api/v1/feature-flags/evaluate/my-flag?user_id=…&context=…` gives
 * `/api/v1/feature-flags/evaluate/my-flag`. The query holds the user's id and attributes.
 */
function withoutQuery(path: string): string {
  const question = path.indexOf('?');
  return question === -1 ? path : path.slice(0, question);
}

/** The query of `url` (`?…`) as the URL parser writes it, or `''` when it cannot be parsed. */
function serialisedQuery(url: string): string {
  try {
    return new URL(url).search;
  } catch {
    return '';
  }
}

/** The 200 of `POST /api/v1/tracking/alias`: the two ids as sent, and whether this call stored the link. */
interface AliasResponse {
  anonymous_id: string;
  user_id: string;
  created: boolean;
}

function sleep(ms: number): Promise<void> {
  return new Promise(resolve => setTimeout(resolve, ms));
}

function requireUser(user: UserContext): UserContext {
  if (!user || typeof user.userId !== 'string' || user.userId.length === 0) {
    throw new ExperimentationError('user.userId is required', { code: 'INVALID_RESPONSE' });
  }
  return user;
}

function toIso(timestamp: Date | string): string {
  return timestamp instanceof Date ? timestamp.toISOString() : String(timestamp);
}

/** The JSON type of a value the server sent without a `value_type`. */
function jsonTypeOf(value: unknown): string {
  return value !== null && typeof value === 'object' ? 'json' : typeof value;
}

/** A value type as the typed getters' messages name it. */
function describeType(type: string): string {
  switch (type) {
    case 'boolean':
      return 'a boolean';
    case 'string':
      return 'a string';
    case 'number':
      return 'a number';
    case 'json':
      return 'a JSON value';
    default:
      return `a value of type ${JSON.stringify(type.slice(0, 64))}`;
  }
}

/** One body that names no experiment and no flag: nothing was attributed. */
function isUntagged(bodies: TrackBody[]): boolean {
  return bodies.length === 1 && !bodies[0].experiment_key && !bodies[0].feature_flag_key;
}

/**
 * Client for the Controlvar public API.
 *
 * - By default (`evaluation: 'server'`) flag evaluation and experiment assignment
 *   are decided by the server. With `evaluation: 'local'` (server-side code only)
 *   flags are answered in-process from the server's ruleset whenever the answer is
 *   provably the server's, and by the server otherwise; experiments always stay on
 *   the server. `consistentHash` is exported as a utility only; it is not the flag
 *   bucketing function.
 * - Successful evaluations/assignments are cached per user + key for
 *   `cacheTtlMs`; failures are never cached. Concurrent calls for the same
 *   user + key share one in-flight request.
 * - Every successful answer also records its key for the key-less `track()`
 *   fan-out, for 24 hours, or the cache lifetime if longer (see `attribution.ts`); `clearCache()` keeps that record.
 * - `getAssignment`, `evaluateFlag`, `getAllFlags`, `fetchAssignments` and `alias` throw
 *   `ExperimentationError`; `getVariant` / `isFeatureEnabled` return safe
 *   defaults instead; `getStringValue` / `getNumberValue` / `getJsonValue` return
 *   the caller's default and pass the reason to `onError(err, 'value')`;
 *   `track` / `trackBatch` / `reportError` never reject.
 * - A 429 is retried once after the server's `Retry-After` (capped at `timeoutMs`).
 */
export class ExperimentationClient {
  private readonly apiUrl: string;
  private readonly apiKey: string;
  private readonly timeoutMs: number;
  private readonly defaultVariant: string;
  private readonly customFetch: typeof fetch | undefined;
  private readonly onError: ClientConfig['onError'];
  private readonly onExposure: ((exposure: Exposure) => void) | null;
  private readonly flags: UserKeyCache<FlagEvaluation>;
  private readonly assignments: UserKeyCache<Assignment>;
  /** The keys a key-less `track()` is sent to; outlives the cache entries. */
  private readonly attributed: AttributedKeys;
  /** Requests currently in flight, so concurrent callers share one fetch. */
  private readonly inflight = new Map<string, Promise<unknown>>();
  /** The timeout of each response whose body is still to be read: it runs until the body is in. */
  private readonly deadlines = new WeakMap<Response, Deadline>();
  /** The local-evaluation runtime; `null` in server mode. */
  private readonly local: LocalEvaluation | null = null;

  constructor(config: ClientConfig) {
    if (!config || !config.apiKey) throw new Error('apiKey is required');
    if (!config.apiUrl) throw new Error('apiUrl is required');
    this.apiUrl = config.apiUrl.replace(/\/+$/, '');
    this.apiKey = config.apiKey;
    this.timeoutMs = config.timeoutMs ?? DEFAULT_TIMEOUT_MS;
    this.defaultVariant = config.defaultVariant ?? DEFAULT_VARIANT;
    this.customFetch = config.fetch;
    this.onError = config.onError;
    const onExposure = config.onExposure ?? null;
    if (onExposure !== null && typeof onExposure !== 'function') {
      throw new Error('onExposure must be a function');
    }
    this.onExposure = onExposure;
    const ttl = config.cacheTtlMs ?? DEFAULT_CACHE_TTL_MS;
    this.flags = new UserKeyCache<FlagEvaluation>(ttl);
    this.assignments = new UserKeyCache<Assignment>(ttl);
    this.attributed = new AttributedKeys(ttl);

    const evaluation = config.evaluation ?? 'server';
    if (evaluation !== 'server' && evaluation !== 'local') {
      throw new Error("evaluation must be 'server' or 'local'");
    }
    if (evaluation === 'local') {
      if (inBrowser()) throw new Error(BROWSER_LOCAL_EVALUATION_MESSAGE);
      const interval = config.refreshIntervalMs ?? DEFAULT_REFRESH_INTERVAL_MS;
      if (typeof interval !== 'number' || !Number.isFinite(interval)) {
        throw new Error('refreshIntervalMs must be a number of milliseconds');
      }
      const maxStale = config.maxStaleMs;
      if (maxStale !== undefined && (typeof maxStale !== 'number' || !(maxStale > 0))) {
        throw new Error('maxStaleMs must be a positive number of milliseconds');
      }
      this.local = new LocalEvaluation(
        {
          request: (path, init) => this.request(path, init),
          httpError: (response, path, method) => this.httpError(response, path, method),
          readJson: (response, path, method) => this.readJson(response, method, path),
          release: response => this.release(response),
          report: (error, operation) => this.report(error, operation),
        },
        { refreshIntervalMs: Math.max(interval, MIN_REFRESH_INTERVAL_MS), maxStaleMs: maxStale }
      );
      this.local.start();
    }
  }

  // ─── Local evaluation ──────────────────────────────────────────────────────

  /**
   * Resolves once flags can be answered locally, or the first ruleset fetch failed, or
   * `timeoutMs` passed. Never rejects. In server mode it resolves `{ ok: true }` at once.
   * Evaluation calls never wait for it: until a ruleset is loaded they are made on the server.
   */
  async ready(options: { timeoutMs?: number } = {}): Promise<ReadyResult> {
    if (!this.local) return { ok: true, rulesetVersion: null };
    return this.local.ready(options.timeoutMs);
  }

  /** Where flags are being evaluated, and the state of the ruleset. */
  status(): LocalEvaluationStatus {
    if (!this.local) {
      return {
        evaluation: 'server',
        ready: true,
        rulesetVersion: null,
        lastRefreshAt: null,
        lastError: null,
        serverEvaluatedFlags: [],
      };
    }
    return this.local.status();
  }

  /**
   * Stop refreshing the ruleset and send the evaluation counts not yet sent. After `close()`,
   * flags are evaluated by the server. Never rejects. A no-op in server mode.
   */
  async close(): Promise<void> {
    if (this.local) await this.local.close();
  }

  // ─── Experiments ───────────────────────────────────────────────────────────

  /**
   * Assign the user via `POST /api/v1/tracking/assign` (sticky on the server,
   * records the exposure). `user.attributes` is sent as `context`. When the
   * server answers `assigned: true`, `onExposure` is called before this resolves;
   * a cached answer calls nothing.
   * Throws `ExperimentationError` (404 when no experiment has the key, or for a
   * draft with no control variant). An experiment that is not ACTIVE resolves to
   * its control variant with `assigned: false` and `reason` its status.
   */
  async getAssignment(experimentKey: string, user: UserContext): Promise<Assignment> {
    const { userId, attributes } = requireUser(user);
    const cached = this.assignments.get(userId, experimentKey);
    if (cached) return cached;

    return this.dedupe(`assign\u0000${userId}\u0000${experimentKey}`, async () => {
      const body: Record<string, unknown> = { experiment_key: experimentKey, user_id: userId };
      if (attributes !== undefined) body.context = attributes;
      let data: AssignResponse;
      try {
        data = await this.requestJson<AssignResponse>('/api/v1/tracking/assign', {
          method: 'POST',
          body,
        });
      } catch (err) {
        // A 404: a key-less track() must no longer reach this experiment.
        if (err instanceof ExperimentationError && err.status === 404) {
          this.attributed.forgetExperiment(userId, experimentKey);
        }
        throw err;
      }
      if (!data || typeof data.variant_name !== 'string') {
        throw new ExperimentationError('Assignment response is missing variant_name', {
          code: 'INVALID_RESPONSE',
          body: data,
        });
      }
      const assignment: Assignment = {
        experimentKey: typeof data.experiment_key === 'string' ? data.experiment_key : experimentKey,
        userId,
        variantId: data.variant_id ?? null,
        variantName: data.variant_name,
        isControl: Boolean(data.is_control),
        configuration: data.configuration ?? null,
        // Only copied when the server sent them: a missing `assigned` stays undefined
        // (unknown), never false, so older servers are not mistaken for "not enrolled".
        ...(typeof data.assigned === 'boolean' ? { assigned: data.assigned } : {}),
        ...(typeof data.reason === 'string' ? { reason: data.reason } : {}),
      };
      this.assignments.set(userId, experimentKey, assignment);
      this.attributed.recordExperiment(userId, assignment.experimentKey, assignment.reason);
      // Last, once the answer is stored and recorded. The server recorded an exposure for this
      // request only if it said `assigned: true` (a missing field is not taken as true). This run
      // starts only when the cache check above found no live answer, and concurrent callers share
      // it, so each request that records an exposure reaches this line once.
      if (data.assigned === true) this.exposed(assignment);
      return assignment;
    });
  }

  /** The assigned variant name, or `defaultVariant` when assignment fails. Never throws. */
  async getVariant(experimentKey: string, user: UserContext): Promise<string> {
    try {
      return (await this.getAssignment(experimentKey, user)).variantName;
    } catch {
      return this.defaultVariant;
    }
  }

  /** Cached (successful, unexpired) assignments for the user, in assignment order. */
  getAssignments(userId: string): Assignment[] {
    return this.assignments.entries(userId).map(([, assignment]) => assignment);
  }

  /** The user's assignments as recorded by the server: `GET /api/v1/tracking/assignments/{user_id}`. */
  async fetchAssignments(
    userId: string,
    options: { activeOnly?: boolean } = {}
  ): Promise<AssignmentRecord[]> {
    const activeOnly = options.activeOnly ?? true;
    const data = await this.requestJson<unknown>(
      `/api/v1/tracking/assignments/${encode(userId)}?active_only=${activeOnly ? 'true' : 'false'}`
    );
    return Array.isArray(data) ? (data as AssignmentRecord[]) : [];
  }

  // ─── Linking two ids ───────────────────────────────────────────────────────

  /**
   * Link an anonymous id to the known user id of the same person (#449, beta) with one
   * `POST /api/v1/tracking/alias`. Resolves `created`: `true` when this call stored the link,
   * `false` when it was already stored. Needs a server-side key (the `sdk:ruleset` scope, created
   * by a user who can change feature flags): call it from your backend.
   *
   * Rejects with `ExperimentationError` on any other answer, as `getAssignment` does: `status` and
   * `body` are the server's (404 from a server without the route, 403, 409, 422, a 429 after its
   * one retry); a network failure or a timeout has no `status`. Nothing is kept of a failure: call
   * it again.
   *
   * On success this client also sends a key-less `track(userId)` to the experiments it answered
   * for `anonymousId` (as `keys()` gives them, never its flags: flags are not linked), for 24 hours
   * from now, and drops `userId`'s cached assignments, so its next `getAssignment` asks the server.
   * Events are not changed: the anonymous id's own events keep the anonymous id.
   */
  async alias(anonymousId: string, userId: string): Promise<boolean> {
    const data = await this.requestJson<AliasResponse>('/api/v1/tracking/alias', {
      method: 'POST',
      body: { anonymous_id: anonymousId, user_id: userId },
    });
    if (!data || typeof data.created !== 'boolean') {
      throw new ExperimentationError('Alias response is missing created', {
        code: 'INVALID_RESPONSE',
        body: data,
      });
    }
    this.attributed.copyExperiments(anonymousId, userId);
    this.assignments.forget(userId);
    return data.created;
  }

  // ─── Feature flags ─────────────────────────────────────────────────────────

  /**
   * Evaluate a flag via
   * `GET /api/v1/feature-flags/evaluate/{key}?user_id=…[&context=<url-encoded JSON>]`.
   * `user.attributes` (when non-empty) is sent as `context` so the flag's targeting
   * rules can evaluate against it. The cache key is user + flag only — attributes are
   * assumed stable per user; call `clearCache()` after changing them.
   * Throws `ExperimentationError` (404 for a flag key the server does not know; an
   * inactive flag is `{ enabled: false, reason: 'inactive' }`).
   *
   * With `evaluation: 'local'`, a flag the ruleset can answer is answered in-process from the
   * attributes passed (no request, no cache read) with `source: 'local'`; anything else is
   * evaluated by the server as above, with `source: 'server'`.
   *
   * `value` and `valueType` are copied from the server's `value` and `value_type` when it sends
   * them; a local answer carries the ones the server would send.
   */
  async evaluateFlag(flagKey: string, user: UserContext): Promise<FlagEvaluation> {
    const { userId, attributes } = requireUser(user);
    if (this.local) {
      const answer = this.local.answer(flagKey, userId, attributes);
      if (answer !== DEFER) {
        const evaluation: FlagEvaluation = {
          key: flagKey,
          enabled: answer.enabled,
          config: null,
          reason: answer.reason,
          // A copy: a caller changing it must not change the ruleset every user is answered from.
          value: copyValue(answer.value),
          valueType: answer.valueType,
          source: 'local',
        };
        // Recorded for the key-less track() fan-out, exactly as a server answer is.
        this.flags.set(userId, flagKey, evaluation);
        this.attributed.recordFlag(userId, flagKey);
        return evaluation;
      }
    }
    // Only a server answer is reused here. A local one stays in the cache (getCachedFlags), but
    // it was computed from a ruleset that no longer answers this call (discarded, too stale, closed,
    // the flag now remote or gone, or attributes it cannot compare), so the server is asked (#1709).
    const cached = this.flags.get(userId, flagKey);
    if (cached && cached.source !== 'local') return cached;

    return this.dedupe(`flag\u0000${userId}\u0000${flagKey}`, async () => {
      const data = await this.requestJson<FlagEvaluateResponse>(
        `/api/v1/feature-flags/evaluate/${encode(flagKey)}?user_id=${encode(userId)}${contextQuery(attributes)}`
      );
      const evaluation: FlagEvaluation = {
        key: flagKey,
        enabled: Boolean(data?.enabled),
        config: data?.config === undefined ? null : data.config,
      };
      if (typeof data?.reason === 'string') evaluation.reason = data.reason;
      // Only copied when the server sent them: an older server's answer has neither.
      if (data?.value !== undefined && data.value !== null) evaluation.value = data.value;
      if (typeof data?.value_type === 'string') evaluation.valueType = data.value_type;
      if (this.local) evaluation.source = 'server';
      this.flags.set(userId, flagKey, evaluation);
      this.attributed.recordFlag(userId, flagKey);
      return evaluation;
    });
  }

  /** `true` only when the server says the flag is enabled for this user; `false` on any failure. */
  async isFeatureEnabled(flagKey: string, user: UserContext): Promise<boolean> {
    try {
      return (await this.evaluateFlag(flagKey, user)).enabled;
    } catch {
      return false;
    }
  }

  /**
   * The string a string flag serves this user: its on value when the flag is on for them (or, in
   * its place, the value its split or a matching rule gives them), its off value otherwise.
   * Evaluated as `evaluateFlag` does, locally included, with the same cache.
   *
   * Never rejects. Returns `defaultValue`, and passes the reason to `onError(err, 'value')`, when
   * the request fails, the flag is unknown (404), the server sends no value (a server without
   * flag values), or the flag serves another type (`err.code` `'TYPE_MISMATCH'`).
   */
  async getStringValue(flagKey: string, user: UserContext, defaultValue: string): Promise<string> {
    return this.typedValue(flagKey, user, defaultValue, 'string', 'getStringValue');
  }

  /**
   * The number a number flag serves this user (an integer or a decimal, as saved); see
   * `getStringValue` for when it returns `defaultValue` instead. Never rejects.
   */
  async getNumberValue(flagKey: string, user: UserContext, defaultValue: number): Promise<number> {
    return this.typedValue(flagKey, user, defaultValue, 'number', 'getNumberValue');
  }

  /**
   * The JSON object or array a json flag serves this user, as a new copy on every call: changing
   * it changes nothing the SDK keeps. It is checked to be an object or an array, not to match `T`.
   * See `getStringValue` for when it returns `defaultValue` instead. Never rejects.
   */
  async getJsonValue<T = unknown>(flagKey: string, user: UserContext, defaultValue: T): Promise<T> {
    return this.typedValue(flagKey, user, defaultValue, 'json', 'getJsonValue');
  }

  /**
   * All flags for a user via
   * `GET /api/v1/feature-flags/user/{user_id}[?context=<url-encoded JSON>]` → `{flagKey: enabled}`.
   * `attributes` (when non-empty) is sent as `context` for targeting rules.
   * Not cached and not part of the tracking fan-out (it carries no `config`).
   *
   * With `evaluation: 'local'` the answer is computed in-process when every active flag can be
   * answered locally for these attributes; otherwise the whole call goes to the server.
   */
  async getAllFlags(userId: string, attributes?: Record<string, unknown>): Promise<Record<string, boolean>> {
    if (this.local) {
      const flags = this.local.answerAll(userId, attributes);
      if (flags !== DEFER) return flags;
    }
    const context = contextQuery(attributes);
    const data = await this.requestJson<Record<string, unknown>>(
      `/api/v1/feature-flags/user/${encode(userId)}${context ? `?${context.slice(1)}` : ''}`
    );
    const flags: Record<string, boolean> = {};
    if (data && typeof data === 'object') {
      for (const [key, value] of Object.entries(data)) flags[key] = Boolean(value);
    }
    return flags;
  }

  /** Keys of flags successfully evaluated (and still cached) for the user. */
  getEvaluatedFlags(userId: string): string[] {
    return this.flags.entries(userId).map(([flagKey]) => flagKey);
  }

  /**
   * The successful, unexpired flag evaluations cached for the user (no network); the twin of
   * `getAssignments`. With `evaluation: 'local'` each carries its `source`. A `'local'` entry is
   * never reused as an answer: a call the ruleset answers is computed afresh, and one it defers
   * asks the server. A `'server'` entry is what `evaluateFlag` returns for that user and flag,
   * until it expires, whenever the ruleset does not answer the call.
   */
  getCachedFlags(userId: string): FlagEvaluation[] {
    return this.flags.entries(userId).map(([, evaluation]) => evaluation);
  }

  // ─── Tracking ──────────────────────────────────────────────────────────────

  /**
   * Track an event. Never rejects; a request that fails (network error or a non-2xx status)
   * goes to `config.onError`. The answer to a 2xx is not inspected: an entry the server refuses
   * inside a 200 (the `errors` of a batch answer) does not reach `onError`; `trackBatch` returns
   * those.
   *
   * - With `experimentKey` / `featureFlagKey`: one `POST /api/v1/tracking/track`.
   * - Without keys: one `POST /api/v1/tracking/batch` (chunked at 100) with one
   *   entry per experiment and one per flag this client answered for the user in
   *   the last 24 hours, cached or not. An experiment whose latest answer said it
   *   is a draft, paused, completed or archived gets no entry.
   * - Without keys and with nothing to attribute it to: one `POST /api/v1/tracking/track`
   *   with no key, which the server stores as history.
   */
  async track(userId: string, eventName: string, options: TrackOptions = {}): Promise<void> {
    try {
      const events = this.expand({ userId, eventName, ...options });

      if (options.experimentKey || options.featureFlagKey || isUntagged(events)) {
        await this.requestOk('/api/v1/tracking/track', { method: 'POST', body: events[0] });
        return;
      }

      for (let i = 0; i < events.length; i += BATCH_LIMIT) {
        await this.requestOk('/api/v1/tracking/batch', {
          method: 'POST',
          body: { events: events.slice(i, i + BATCH_LIMIT) },
        });
      }
    } catch (err) {
      this.report(err, 'track');
    }
  }

  /**
   * Send many events via `POST /api/v1/tracking/batch`, chunked at 100.
   * Entries without a key are expanded with the same fan-out rule as `track`; one
   * with nothing to attribute it to is sent once with no key (stored as history).
   * Never rejects: a failed chunk counts all its events as failures.
   */
  async trackBatch(events: TrackEvent[]): Promise<BatchResult> {
    const result: BatchResult = { successCount: 0, failureCount: 0, errors: [] };
    const bodies: TrackBody[] = [];
    for (const event of events) bodies.push(...this.expand(event));

    for (let i = 0; i < bodies.length; i += BATCH_LIMIT) {
      const chunk = bodies.slice(i, i + BATCH_LIMIT);
      try {
        const data = await this.requestJson<BatchResponse>('/api/v1/tracking/batch', {
          method: 'POST',
          body: { events: chunk },
        });
        result.successCount += Number(data?.success_count ?? 0);
        result.failureCount += Number(data?.failure_count ?? 0);
        if (Array.isArray(data?.errors)) result.errors.push(...data.errors);
      } catch (err) {
        const error = asExperimentationError(err);
        result.failureCount += chunk.length;
        result.errors.push({ message: error.message, status: error.status });
        this.report(error, 'trackBatch');
      }
    }
    return result;
  }

  // ─── Error reports ─────────────────────────────────────────────────────────

  /**
   * Report an error that happened while a flag or experiment was active, with one
   * `POST /api/v1/tracking/errors`. Works in both evaluation modes.
   *
   * Resolves `true` exactly when the server answered 201: the report is stored. It counts toward
   * the flag's error rate and automatic rollback only when this client's key is a server-side key
   * (a production key with the `sdk:ruleset` scope, created by a user who can change flags); the
   * flag's safety check shows the other production reports as `uncounted_error_count`, and a
   * report sent with a staging or development key is in neither. Resolves `false` on any other answer (401, 404,
   * 422, a 429 after its one retry, 5xx) or a network failure, and passes the failure to
   * `onError(err, 'reportError')`. Never rejects. The server checks the report; the SDK does not.
   */
  async reportError(report: ErrorReport): Promise<boolean> {
    const path = '/api/v1/tracking/errors';
    try {
      const body: Record<string, unknown> = { error_type: report.errorType, message: report.message };
      if (report.featureFlagKey !== undefined) body.feature_flag_key = report.featureFlagKey;
      if (report.experimentKey !== undefined) body.experiment_key = report.experimentKey;
      if (report.userId !== undefined) body.user_id = report.userId;
      if (report.stackTrace !== undefined) body.stack_trace = report.stackTrace;
      if (report.metadata !== undefined) body.metadata = report.metadata;
      if (report.timestamp !== undefined) body.timestamp = toIso(report.timestamp);

      const response = await this.request(path, { method: 'POST', body });
      if (response.status === 201) {
        this.release(response);
        return true;
      }
      this.report(await this.httpError(response, path, 'POST'), 'reportError');
      return false;
    } catch (err) {
      this.report(err, 'reportError');
      return false;
    }
  }

  // ─── Cache ─────────────────────────────────────────────────────────────────

  /**
   * Drop every cached assignment and evaluation, so the next calls ask the server again.
   * The keys a key-less `track()` is sent to are kept.
   */
  clearCache(): void {
    this.flags.clear();
    this.assignments.clear();
  }

  // ─── Internals ─────────────────────────────────────────────────────────────

  /**
   * Build the wire bodies for one event: a single keyed body, the fan-out list, or,
   * with nothing to attribute it to, the single body with no key.
   */
  private expand(event: TrackEvent): TrackBody[] {
    const base: TrackBody = {
      event_type: event.eventType ?? event.eventName,
      event_name: event.eventName,
      user_id: event.userId,
    };
    if (event.value !== undefined) base.value = event.value;
    if (event.properties !== undefined) base.metadata = event.properties;
    if (event.timestamp !== undefined) base.timestamp = toIso(event.timestamp);
    // The caller's id, copied into every fan-out entry below. None is made here.
    if (event.eventId !== undefined && event.eventId !== null && event.eventId !== '') {
      base.event_id = event.eventId;
    }

    if (event.experimentKey || event.featureFlagKey) {
      const body: TrackBody = { ...base };
      if (event.experimentKey) body.experiment_key = event.experimentKey;
      if (event.featureFlagKey) body.feature_flag_key = event.featureFlagKey;
      return [body];
    }

    const { experiments, flags } = this.attributed.keys(event.userId);
    const bodies: TrackBody[] = [
      ...experiments.map(experimentKey => ({ ...base, experiment_key: experimentKey })),
      ...flags.map(flagKey => ({ ...base, feature_flag_key: flagKey })),
    ];
    return bodies.length > 0 ? bodies : [base];
  }

  /**
   * The typed getters' one body: the value the flag serves this user when it is of `type` (a
   * copy), and otherwise `defaultValue`, with the reason passed to `onError(err, 'value')`.
   */
  private async typedValue<T>(
    flagKey: string,
    user: UserContext,
    defaultValue: T,
    type: 'string' | 'number' | 'json',
    method: string
  ): Promise<T> {
    try {
      const { value, valueType } = await this.evaluateFlag(flagKey, user);
      const flag = JSON.stringify(String(flagKey));
      if (value === undefined || value === null) {
        throw new ExperimentationError(
          `Flag ${flag} came back without a value (from a server without flag values, or one that ` +
            `cannot serve this flag's stored value); ${method} returned your default`,
          { code: 'INVALID_RESPONSE' }
        );
      }
      const served = typeof valueType === 'string' ? valueType : jsonTypeOf(value);
      if (served !== type) {
        throw new ExperimentationError(
          `Flag ${flag} serves ${describeType(served)}; ${method} returned your default`,
          { code: 'TYPE_MISMATCH' }
        );
      }
      if (!isValueOfType(value, type)) {
        throw new ExperimentationError(
          `Flag ${flag} serves ${describeType(type)}, but the server's value is not one; ` +
            `${method} returned your default`,
          { code: 'INVALID_RESPONSE' }
        );
      }
      return copyValue(value) as T;
    } catch (err) {
      this.report(err, 'value');
      return defaultValue;
    }
  }

  /** Give `onExposure` a new object holding the four values; its failures go to `onError`. */
  private exposed(assignment: Assignment): void {
    const hook = this.onExposure;
    if (!hook) return;
    const exposure: Exposure = {
      experimentKey: assignment.experimentKey,
      userId: assignment.userId,
      variantId: assignment.variantId,
      variantName: assignment.variantName,
    };
    callExposureHook(hook, exposure, thrown => this.report(exposureError(thrown), 'exposure'));
  }

  private report(err: unknown, operation: SwallowedOperation): void {
    if (!this.onError) return;
    try {
      this.onError(asExperimentationError(err), operation);
    } catch {
      // a throwing error handler must not break fire-and-forget semantics
    }
  }

  /** Share a single pending promise between concurrent calls for the same key. */
  private dedupe<T>(key: string, run: () => Promise<T>): Promise<T> {
    const pending = this.inflight.get(key) as Promise<T> | undefined;
    if (pending) return pending;
    const promise = run().then(
      value => {
        this.inflight.delete(key);
        return value;
      },
      err => {
        this.inflight.delete(key);
        throw err;
      }
    );
    this.inflight.set(key, promise);
    return promise;
  }

  private async request(path: string, init: RequestInitLite = {}): Promise<Response> {
    const method = init.method ?? 'GET';
    const url = `${this.apiUrl}${path}`;
    const shown = withoutQuery(path);
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), this.timeoutMs);
    let response: Response;
    let failed = true;
    try {
      // Call fetch unbound: binding it to the client breaks browsers ("Illegal invocation").
      const fetchImpl = this.customFetch ?? globalThis.fetch;
      if (typeof fetchImpl !== 'function') {
        throw new ExperimentationError('No fetch implementation available; pass config.fetch', {
          code: 'NETWORK_ERROR',
        });
      }
      response = await fetchImpl(url, {
        method,
        headers: {
          ...(init.headers ?? {}),
          'X-API-Key': this.apiKey,
          'Content-Type': 'application/json',
          Accept: 'application/json',
        },
        body: init.body === undefined ? undefined : JSON.stringify(init.body),
        signal: controller.signal,
      });
      failed = false;
    } catch (err) {
      if (err instanceof ExperimentationError) throw err;
      if (controller.signal.aborted) {
        throw new ExperimentationError(
          `Request timed out after ${this.timeoutMs} ms (${method} ${shown})`,
          { code: 'TIMEOUT', cause: err }
        );
      }
      let message = err instanceof Error ? err.message : String(err);
      // A fetch implementation may name the URL in its own message, as passed or as the URL
      // parser writes it (`'` as `%27`, for one). The query is removed in both forms.
      for (const query of [path.slice(shown.length), serialisedQuery(url)]) {
        if (query.length > 1) message = message.split(query).join('');
      }
      throw new ExperimentationError(`Network error (${method} ${shown}): ${message}`, {
        code: 'NETWORK_ERROR',
        cause: err,
      });
    } finally {
      // The timer outlives the headers: the body is read under it (`readBody`, `release`).
      if (failed) clearTimeout(timer);
    }

    this.deadlines.set(response, { controller, timer });
    if (response.status === 429 && !init.retried) {
      this.release(response);
      await sleep(this.retryAfterMs(response));
      return this.request(path, { ...init, retried: true });
    }
    return response;
  }

  /** Stop the timeout of a response whose body is not (or no longer) to be read. */
  private release(response: Response): void {
    const deadline = this.deadlines.get(response);
    if (!deadline) return;
    clearTimeout(deadline.timer);
    this.deadlines.delete(response);
  }

  /**
   * Read a response's body under the request's timeout. Past it the read ends with a `TIMEOUT`
   * error, whether or not the body reader honours the abort.
   */
  private async readBody<T>(response: Response, method: string, path: string, read: () => Promise<T>): Promise<T> {
    const deadline = this.deadlines.get(response);
    if (!deadline) return read();
    const { signal } = deadline.controller;
    const timedOut = () =>
      new ExperimentationError(`Request timed out after ${this.timeoutMs} ms (${method} ${withoutQuery(path)})`, {
        code: 'TIMEOUT',
      });
    let onAbort: (() => void) | undefined;
    try {
      return await Promise.race([
        read(),
        new Promise<never>((_, reject) => {
          onAbort = () => reject(timedOut());
          if (signal.aborted) onAbort();
          else signal.addEventListener('abort', onAbort, { once: true });
        }),
      ]);
    } catch (err) {
      if (signal.aborted && !(err instanceof ExperimentationError)) throw timedOut();
      throw err;
    } finally {
      if (onAbort) signal.removeEventListener('abort', onAbort);
      this.release(response);
    }
  }

  /** The body of a response as JSON, under the request's timeout. Rejects `TIMEOUT` or the parse error. */
  private readJson(response: Response, method: string, path: string): Promise<unknown> {
    return this.readBody(response, method, path, () => response.json());
  }

  /** Perform a request and throw on a non-2xx status; the body is ignored. */
  private async requestOk(path: string, init: RequestInitLite = {}): Promise<void> {
    const response = await this.request(path, init);
    if (!response.ok) throw await this.httpError(response, path, init.method ?? 'GET');
    this.release(response);
  }

  private async requestJson<T>(path: string, init: RequestInitLite = {}): Promise<T> {
    const response = await this.request(path, init);
    if (!response.ok) throw await this.httpError(response, path, init.method ?? 'GET');
    try {
      return (await this.readJson(response, init.method ?? 'GET', path)) as T;
    } catch (err) {
      if (err instanceof ExperimentationError && err.code === 'TIMEOUT') throw err;
      throw new ExperimentationError(`Invalid JSON in response (${init.method ?? 'GET'} ${withoutQuery(path)})`, {
        code: 'INVALID_RESPONSE',
        status: response.status,
        cause: err,
      });
    }
  }

  private async httpError(response: Response, path: string, method: string): Promise<ExperimentationError> {
    let body: unknown;
    try {
      body = await this.readJson(response, method, path);
    } catch {
      body = undefined;
    }
    const detail =
      body && typeof body === 'object' && 'detail' in body
        ? String((body as { detail: unknown }).detail)
        : undefined;
    return new ExperimentationError(
      `API error ${response.status}${detail ? `: ${detail}` : ''} (${method} ${withoutQuery(path)})`,
      { code: 'HTTP_ERROR', status: response.status, body }
    );
  }

  /** Delay before the single 429 retry: `Retry-After` seconds or HTTP-date, capped at `timeoutMs`. */
  private retryAfterMs(response: Response): number {
    let ms = DEFAULT_RETRY_AFTER_MS;
    const header = typeof response.headers?.get === 'function' ? response.headers.get('Retry-After') : null;
    if (header) {
      const seconds = Number(header);
      if (Number.isFinite(seconds)) {
        ms = seconds * 1000;
      } else {
        const date = Date.parse(header);
        if (!Number.isNaN(date)) ms = date - Date.now();
      }
    }
    return Math.min(Math.max(ms, 0), this.timeoutMs);
  }
}
