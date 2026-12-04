export interface SdkConfig {
  apiKey: string;
  baseUrl: string;
  /** Per-request timeout (default 5000 ms). */
  timeoutMs?: number;
  /** TTL for the per-user flag/assignment caches (default 300 000 ms). */
  cacheTtlMs?: number;
  /**
   * Called once each time the server enrols the user in an experiment
   * (`POST /api/v1/tracking/assign` answers `assigned: true`) and the answer
   * did not come from the client's cache: the moment the server records the
   * exposure. Not called for a cached answer, a request another caller
   * already started, an `assigned: false` answer, an answer without
   * `assigned`, a failed call or a flag, and never from a Provider rendered
   * on the server (`useExperiment` assigns in an effect); a `ServerClient`
   * calls its own for the assignments it makes, wherever it runs. What it throws, and a rejection of
   * a Promise it returns, is dropped: the answer is unchanged. `null` or
   * `undefined` sets none; any other value that is not a function is refused
   * with `onExposure must be a function`.
   */
  onExposure?: ((exposure: Exposure) => void) | null;
}

/**
 * What `onExposure` receives: a new object for each call, holding only these
 * four values (not the user's attributes, not the variant's configuration).
 */
export interface Exposure {
  readonly experimentKey: string;
  readonly userId: string;
  /** `null` when the server sends none. */
  readonly variantId: string | null;
  readonly variantName: string;
}

export interface UserContext {
  userId: string;
  /**
   * Sent as `context` on experiment assignment (POST body) and, when
   * non-empty, as the `context=<url-encoded JSON>` query parameter on flag
   * evaluation so targeting rules can evaluate against it. Assumed stable per
   * user: the caches are keyed by user + key, so call `clearCache()` after
   * changing attributes.
   */
  attributes?: Record<string, unknown>;
}

/**
 * Result of evaluating a feature flag for a user.
 *
 * `variant` is derived from the server response: `null` when the flag is off,
 * otherwise `config.variant` when that is a string, else `'on'`. The evaluate
 * route returns `config: null` for every flag, so an enabled flag's variant is
 * `'on'`.
 */
export interface FeatureFlagEvaluation {
  flagKey: string;
  variant: string | null; // null = off
  isEnabled: boolean;
  config: unknown | null;
  loading: boolean;
  error: Error | null;
  /**
   * Why the server decided as it did — `'targeting_rule'`, `'rollout'`,
   * `'inactive'`, `'prerequisite'` (a flag it requires held it off) or
   * `'error'`. `undefined` while loading, on error, or when the server did
   * not send one.
   */
  reason?: string;
  /**
   * The value the server served the user (`value` in its answer): the flag's on value when it is on
   * for them (or, in its place, the value its split or a matching rule gives them), its off value
   * otherwise; for a boolean flag, `isEnabled` itself. `undefined` while loading, on error, or when
   * the server sent none (a server without flag values, or one that cannot serve the flag's stored
   * value). It is the cached answer's own value, shared by every reader of this evaluation;
   * `useFlagValue` reads it by type and returns a copy.
   */
  value?: unknown;
  /**
   * The type the server says the flag serves (`value_type` in its answer): `'boolean'`,
   * `'string'`, `'number'` or `'json'`. `undefined` when it sent none.
   */
  valueType?: string;
}

/**
 * Result of assigning a user to an experiment variant.
 *
 * While loading or on error the defaults are
 * `variantKey: 'control', variantName: 'Control', variantId: null, isControl: true, configuration: null`.
 */
export interface ExperimentAssignment {
  experimentKey: string;
  variantKey: string;
  variantName: string;
  variantId: string | null;
  isControl: boolean;
  configuration: Record<string, unknown> | null;
  loading: boolean;
  error: Error | null;
  /**
   * `false` when the server did not enrol the user (global holdout, mutual
   * exclusion group or targeting rules) and returned the control variant
   * instead. `true` for a real assignment, also for older servers that do not
   * send the field. `undefined` while loading or on error.
   */
  assigned?: boolean;
  /**
   * Why the server decided as it did — `'assigned'`, `'holdout'`,
   * `'mutual_exclusion'` or `'targeting'`, or the status of an experiment that
   * is not ACTIVE (`'draft'`, `'paused'`, `'completed'` or `'archived'`).
   * `undefined` while loading, on error, or when the server did not send one.
   */
  reason?: string;
}

export interface TrackEventOptions {
  /** Attach the event to this experiment (sends `experiment_key`). */
  experimentKey?: string;
  /** Attach the event to this feature flag (sends `feature_flag_key`). */
  featureFlagKey?: string;
  /** Numeric value, e.g. an order total. */
  value?: number;
  /** Server `event_type`; defaults to the event name. */
  eventType?: string;
  /** Client-side timestamp; sent as an ISO-8601 string. */
  timestamp?: Date;
  /**
   * Your id for this event (sent as `event_id`). The server stores an event sent again with the
   * same `event_id`, user, experiment, flag and event name only once. The SDK makes an id for
   * each call when you give none (the same one on every entry the call fans out to), so give
   * your own when your code may call `trackEvent` again for the same event. `undefined`, `null`
   * and `''` mean none. The server refuses an id longer than 255 characters.
   */
  eventId?: string | null;
}

// ─── Raw backend response shapes (see backend/app/schemas/tracking.py) ──────

/** `GET /api/v1/feature-flags/evaluate/{flag_key}?user_id=…[&context=<url-encoded JSON>]` */
export interface FeatureFlagEvaluateResponse {
  key: string;
  enabled: boolean;
  config: unknown | null;
  /** `targeting_rule` | `rollout` | `inactive` | `prerequisite` | `error`; absent on older servers. */
  reason?: string;
  /**
   * The value served to this user: the on value when `enabled` (or, in its place, the value its
   * split or a matching rule gives them), else the off value. Absent on servers without flag
   * values, and when the flag's stored value cannot be served.
   */
  value?: unknown;
  /** `boolean` | `string` | `number` | `json`; absent on servers without flag values. */
  value_type?: string;
}

/**
 * Answers the server already has for one user, to pass to
 * `ExperimentationProvider` as `bootstrap`: what `ServerClient.bootstrap()`
 * returns. Plain JSON, keyed by the flag and experiment keys asked for. The
 * Provider uses it only when `userId` is its `user.userId`.
 */
export interface ExperimentationBootstrap {
  userId: string;
  /** Flag key -> the body of `GET /api/v1/feature-flags/evaluate/{key}` for this user. */
  flags?: Record<string, FeatureFlagEvaluateResponse>;
  /** Experiment key -> the body of `POST /api/v1/tracking/assign` for this user. */
  experiments?: Record<string, ExperimentAssignResponse>;
}

/** `POST /api/v1/tracking/assign` */
export interface ExperimentAssignResponse {
  experiment_key: string;
  user_id: string;
  variant_id: string;
  variant_name: string;
  is_control?: boolean;
  configuration?: Record<string, unknown> | null;
  /** `false` when the user was not enrolled (control returned); absent on older servers. */
  assigned?: boolean;
  /**
   * `assigned` | `holdout` | `mutual_exclusion` | `targeting`, or the status of an
   * experiment that is not ACTIVE (`draft` | `paused` | `completed` | `archived`);
   * absent on older servers.
   */
  reason?: string;
}
