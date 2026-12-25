import React, { useCallback, useEffect, useId, useState } from 'react';
import Link from 'next/link';
import { isApiError } from '@/services/api';
import { FeatureFlagsService } from '@/services/featureFlags';
import type { FlagSafetyConfig as StoredConfig, FlagSafetyConfigUpdate, SafetyMetricThreshold } from '@/types/safety';

/** The `id` of the default the API returns for a flag with no configuration of its own. */
export const NIL_CONFIG_ID = '00000000-0000-0000-0000-000000000000';

/** The metrics the safety monitor reads, each with the unit its thresholds are in. */
export const MONITORED_METRICS: ReadonlyArray<{ name: string; unit: string }> = [
  { name: 'error_rate', unit: 'a fraction of evaluations, 0.05 = 5%' },
  { name: 'error_count', unit: 'errors in the last 15 minutes' },
  { name: 'total_evaluations', unit: 'evaluations in the last 15 minutes' },
  { name: 'latency', unit: 'ms' },
  { name: 'avg_latency', unit: 'ms' },
  { name: 'p95_latency', unit: 'ms' },
  { name: 'max_latency', unit: 'ms' },
  { name: 'min_latency', unit: 'ms' },
];

const COMPARISONS = ['greater_than', 'less_than', 'equal_to'];

/**
 * What the Comparison select shows for each stored value (#2614). The stored
 * value is what is saved; the label is only what the reader sees. A value the
 * API holds that is not one of these is shown as stored.
 */
export const COMPARISON_LABELS: Record<string, string> = {
  greater_than: 'greater than',
  less_than: 'less than',
  equal_to: 'equal to',
};

/**
 * The thresholds' grid: the third column (Comparison) keeps at least 10rem, so
 * its select shows "greater than" whole beside two thresholds (#2614).
 */
export const METRIC_GRID = 'mt-2 grid grid-cols-1 gap-3 sm:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_minmax(10rem,1fr)]';
const MONITORED_NAMES = new Set(MONITORED_METRICS.map((m) => m.name));

export const READ_ONLY_REASON = "Only a superuser can change a flag's safety configuration.";
export const ROLLBACK_TEXT =
  "0 turns the flag off for every user, targeting-rule matches included. 1 to 100 lowers only the global rollout; users matched by a targeting rule keep their rule's percentage.";

interface Row {
  checked: boolean;
  warning: string;
  critical: string;
  comparison: string;
}

interface FormState {
  enabled: boolean;
  rollback: string;
  rows: Record<string, Row>;
}

const numText = (value: number | null | undefined): string => (value === null || value === undefined ? '' : String(value));

function fromConfig(config: StoredConfig): FormState {
  const rows: Record<string, Row> = {};
  for (const { name } of MONITORED_METRICS) {
    const stored = config.metrics[name];
    rows[name] = {
      checked: stored !== undefined,
      warning: numText(stored?.warning_threshold),
      critical: numText(stored?.critical_threshold),
      comparison: stored?.comparison_type ?? 'greater_than',
    };
  }
  return { enabled: config.enabled, rollback: String(config.rollback_percentage), rows };
}

/** Stored metric names the monitor does not read: shown as "not measured" and sent back unchanged. */
function unmeasuredMetrics(config: StoredConfig): Array<[string, SafetyMetricThreshold]> {
  return Object.entries(config.metrics).filter(([name]) => !MONITORED_NAMES.has(name));
}

function parseThreshold(text: string): number | null | undefined {
  const trimmed = text.trim();
  if (trimmed === '') return null;
  const value = Number(trimmed);
  return Number.isFinite(value) ? value : undefined;
}

type Built = { update: FlagSafetyConfigUpdate; errors?: undefined } | { update?: undefined; errors: Record<string, string> };

/**
 * What to send. `metrics` replaces the stored map, so when any metric changed
 * the whole map goes (unmeasured names unchanged); a field that did not change
 * is left out. The default a flag without a configuration is read as is only
 * a suggestion: saving it sends every field, or the first save would store
 * `metrics: {}` and check nothing.
 */
function buildUpdate(form: FormState, config: StoredConfig): Built {
  const errors: Record<string, string> = {};
  const rollback = form.rollback.trim();
  const rollbackValue = /^\d+$/.test(rollback) ? Number(rollback) : NaN;
  if (!(rollbackValue >= 0 && rollbackValue <= 100)) {
    errors.rollback_percentage = 'Enter a whole number from 0 to 100.';
  }

  // No prototype, so a stored metric named `__proto__` is kept like any other.
  const metrics: Record<string, SafetyMetricThreshold> = Object.create(null);
  for (const { name } of MONITORED_METRICS) {
    const row = form.rows[name];
    if (!row.checked) continue;
    const warning = parseThreshold(row.warning);
    const critical = parseThreshold(row.critical);
    if (warning === undefined) errors[`${name}.warning_threshold`] = 'Enter a number, or leave it blank.';
    if (critical === undefined) errors[`${name}.critical_threshold`] = 'Enter a number, or leave it blank.';
    metrics[name] = {
      warning_threshold: warning ?? null,
      critical_threshold: critical ?? null,
      comparison_type: row.comparison,
    };
  }
  if (Object.keys(errors).length > 0) return { errors };
  for (const [name, threshold] of unmeasuredMetrics(config)) metrics[name] = threshold;

  const canonical = (m: Record<string, SafetyMetricThreshold>) =>
    JSON.stringify(Object.keys(m).sort().map((k) => [k, m[k].warning_threshold, m[k].critical_threshold, m[k].comparison_type]));
  const fresh = config.id === NIL_CONFIG_ID;
  const update: FlagSafetyConfigUpdate = {};
  if (fresh || form.enabled !== config.enabled) update.enabled = form.enabled;
  if (fresh || rollbackValue !== config.rollback_percentage) update.rollback_percentage = rollbackValue;
  if (fresh || canonical(metrics) !== canonical(config.metrics)) update.metrics = metrics;
  return { update };
}

/** Where a server-side 422 belongs: a field key, or null for the area above the form. */
function fieldKeyFor(loc: unknown): string | null {
  if (!Array.isArray(loc)) return null;
  const parts = loc.filter((p) => p !== 'body').map(String);
  if (parts[0] === 'rollback_percentage' || parts[0] === 'enabled') return parts[0];
  if (parts[0] === 'metrics' && parts.length >= 3 && MONITORED_NAMES.has(parts[1])) return `${parts[1]}.${parts[2]}`;
  if (parts[0] === 'metrics' && parts.length === 2 && MONITORED_NAMES.has(parts[1])) return `${parts[1]}.row`;
  return null;
}

const INPUT =
  'w-full rounded-lg border border-slate-300 px-3 py-2 text-sm text-slate-900 focus:outline-none focus:ring-2 focus:ring-blue-600 disabled:bg-slate-50 disabled:text-slate-700';

interface FlagSafetyConfigProps {
  flagId: string;
  /** Whether the signed-in user may save (a superuser). The API answers 403 to anyone else. */
  canEdit: boolean;
}

/**
 * A flag's safety configuration on its page: whether the monitor checks the
 * flag, each metric's thresholds, and the percentage an automatic rollback
 * goes to. `GET` and `POST /api/v1/safety/feature-flags/{id}/config`.
 */
export function FlagSafetyConfig({ flagId, canEdit }: FlagSafetyConfigProps) {
  const uid = useId();
  const [config, setConfig] = useState<StoredConfig | null>(null);
  const [form, setForm] = useState<FormState | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [topError, setTopError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [saving, setSaving] = useState(false);

  const load = useCallback(async () => {
    setLoadError(null);
    try {
      const loaded = await FeatureFlagsService.getSafetyConfig(flagId);
      setConfig(loaded);
      setForm(fromConfig(loaded));
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : 'Safety configuration unavailable');
    }
  }, [flagId]);

  useEffect(() => {
    void load();
  }, [load]);

  const editable = canEdit && !saving;
  const setRow = (name: string, patch: Partial<Row>) => {
    setSaved(false);
    setForm((f) => (f ? { ...f, rows: { ...f.rows, [name]: { ...f.rows[name], ...patch } } } : f));
  };

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    // Presentation only: the server's rule is the one that holds.
    if (!canEdit || saving || !config || !form) return;
    setSaved(false);
    setTopError(null);
    const built = buildUpdate(form, config);
    if (built.errors) {
      setFieldErrors(built.errors);
      return;
    }
    setFieldErrors({});
    setSaving(true);
    try {
      const response = await FeatureFlagsService.saveSafetyConfig(flagId, built.update);
      setConfig(response);
      setForm(fromConfig(response));
      setSaved(true);
    } catch (err) {
      const detail = isApiError(err) ? err.detail : null;
      if (isApiError(err) && err.status === 422 && Array.isArray(detail)) {
        const mapped: Record<string, string> = {};
        const unmapped: string[] = [];
        for (const item of detail) {
          const rec = (item && typeof item === 'object' ? item : {}) as Record<string, unknown>;
          const msg = typeof rec.msg === 'string' ? rec.msg : 'Not accepted.';
          const key = fieldKeyFor(rec.loc);
          if (key) mapped[key] = msg;
          else unmapped.push(msg);
        }
        setFieldErrors(mapped);
        if (unmapped.length > 0) setTopError(unmapped.join('; '));
      } else {
        setTopError(err instanceof Error ? err.message : 'The configuration was not saved');
      }
    } finally {
      setSaving(false);
    }
  };

  const heading = (
    <h3 className="text-base font-semibold text-slate-800">Safety configuration</h3>
  );

  if (loadError) {
    return (
      <div data-testid="safety-config-editor" className="mt-6 border-t border-slate-200 pt-4 space-y-2">
        {heading}
        <p className="text-sm text-red-700" role="alert" data-testid="safety-config-load-error">{loadError}</p>
        <button
          type="button"
          onClick={() => void load()}
          className="text-sm text-blue-700 underline focus:outline-none focus:ring-2 focus:ring-blue-600"
        >
          Try again
        </button>
      </div>
    );
  }
  if (!config || !form) {
    return (
      <div data-testid="safety-config-editor" className="mt-6 border-t border-slate-200 pt-4 space-y-2">
        {heading}
        <p className="text-sm text-slate-600">Loading…</p>
      </div>
    );
  }

  const fresh = config.id === NIL_CONFIG_ID;
  const unmeasured = unmeasuredMetrics(config);
  const rollbackErrorId = `${uid}-rollback-error`;
  const rollbackHintId = `${uid}-rollback-hint`;

  return (
    <form
      data-testid="safety-config-editor"
      className="mt-6 border-t border-slate-200 pt-4 space-y-4"
      onSubmit={(e) => void submit(e)}
      noValidate
    >
      {heading}

      {fresh ? (
        <p className="text-sm text-slate-700" data-testid="safety-config-defaults">
          This flag has no safety configuration of its own; it is checked against the{' '}
          <Link href="/admin/safety" className="text-blue-700 underline">global defaults</Link>. The values below are
          those defaults; saving gives this flag its own configuration.
        </p>
      ) : (
        <p className="text-sm text-slate-700" data-testid="safety-config-own">
          This flag has its own safety configuration.
        </p>
      )}

      {!canEdit && (
        <p className="text-sm text-slate-700" data-testid="safety-config-read-only">{READ_ONLY_REASON}</p>
      )}
      {topError && (
        <p className="text-sm text-red-700" role="alert" data-testid="safety-config-error">{topError}</p>
      )}

      <div>
        <label className="flex items-center gap-2 text-sm text-slate-800">
          <input
            type="checkbox"
            checked={form.enabled}
            disabled={!editable}
            onChange={(e) => {
              setSaved(false);
              setForm({ ...form, enabled: e.target.checked });
            }}
            className="h-4 w-4 rounded border-slate-300 text-blue-600 focus:ring-2 focus:ring-blue-600"
            data-testid="safety-config-enabled"
          />
          The safety monitor checks this flag
        </label>
        {fieldErrors.enabled && <p className="mt-1 text-sm text-red-700">{fieldErrors.enabled}</p>}
      </div>

      <div className="space-y-3" data-testid="safety-config-metrics">
        {MONITORED_METRICS.map(({ name, unit }) => {
          const row = form.rows[name];
          const id = `${uid}-${name}`;
          const rowError = fieldErrors[`${name}.row`];
          const comparisons = COMPARISONS.includes(row.comparison) ? COMPARISONS : [...COMPARISONS, row.comparison];
          return (
            <fieldset key={name} className="rounded-lg border border-slate-200 p-3" data-testid={`safety-config-row-${name}`}>
              <legend className="px-1 text-sm font-medium text-slate-800">
                <label className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    checked={row.checked}
                    disabled={!editable}
                    onChange={(e) => setRow(name, { checked: e.target.checked })}
                    className="h-4 w-4 rounded border-slate-300 text-blue-600 focus:ring-2 focus:ring-blue-600"
                    data-testid={`safety-config-check-${name}`}
                  />
                  <span className="font-mono">{name}</span>
                </label>
              </legend>
              <p className="text-xs text-slate-700" id={`${id}-unit`}>Thresholds in: {unit}</p>
              {rowError && <p className="text-sm text-red-700">{rowError}</p>}
              <div className={METRIC_GRID} data-testid={`safety-config-grid-${name}`}>
                {(['warning', 'critical'] as const).map((kind) => {
                  const errKey = `${name}.${kind}_threshold`;
                  const err = fieldErrors[errKey];
                  return (
                    <div key={kind}>
                      <label htmlFor={`${id}-${kind}`} className="block text-sm text-slate-800">
                        {kind === 'warning' ? 'Warning threshold' : 'Critical threshold'}
                      </label>
                      <input
                        id={`${id}-${kind}`}
                        type="text"
                        inputMode="decimal"
                        value={row[kind]}
                        disabled={!editable || !row.checked}
                        onChange={(e) => setRow(name, { [kind]: e.target.value } as Partial<Row>)}
                        aria-invalid={err ? true : undefined}
                        aria-describedby={err ? `${id}-${kind}-error ${id}-unit` : `${id}-unit`}
                        className={INPUT}
                        data-testid={`safety-config-${name}-${kind}`}
                      />
                      {err && (
                        <p id={`${id}-${kind}-error`} className="mt-1 text-sm text-red-700" data-testid={`safety-config-${name}-${kind}-error`}>
                          {err}
                        </p>
                      )}
                    </div>
                  );
                })}
                <div>
                  <label htmlFor={`${id}-comparison`} className="block text-sm text-slate-800">Comparison</label>
                  <select
                    id={`${id}-comparison`}
                    value={row.comparison}
                    disabled={!editable || !row.checked}
                    onChange={(e) => setRow(name, { comparison: e.target.value })}
                    className={INPUT}
                    data-testid={`safety-config-${name}-comparison`}
                  >
                    {comparisons.map((c) => (
                      <option key={c} value={c}>{COMPARISON_LABELS[c] ?? c}</option>
                    ))}
                  </select>
                </div>
              </div>
            </fieldset>
          );
        })}

        {unmeasured.map(([name, threshold]) => (
          <div key={name} className="rounded-lg border border-slate-200 p-3 text-sm text-slate-700" data-testid="safety-config-unmeasured">
            <span className="font-mono text-slate-800">{name}</span>: not measured. The monitor does not read this
            metric and reports it as healthy. Its stored thresholds (warning {numText(threshold.warning_threshold) || 'none'},
            critical {numText(threshold.critical_threshold) || 'none'}, {threshold.comparison_type}) are kept when you save.
          </div>
        ))}
      </div>

      <div>
        <label htmlFor={`${uid}-rollback`} className="block text-sm font-medium text-slate-800">
          Rollback percentage (0 to 100)
        </label>
        <input
          id={`${uid}-rollback`}
          type="number"
          min={0}
          max={100}
          step={1}
          value={form.rollback}
          disabled={!editable}
          onChange={(e) => {
            setSaved(false);
            setForm({ ...form, rollback: e.target.value });
          }}
          aria-invalid={fieldErrors.rollback_percentage ? true : undefined}
          aria-describedby={fieldErrors.rollback_percentage ? `${rollbackErrorId} ${rollbackHintId}` : rollbackHintId}
          className={`${INPUT} sm:w-40`}
          data-testid="safety-config-rollback"
        />
        <p id={rollbackHintId} className="mt-1 text-xs text-slate-700">{ROLLBACK_TEXT}</p>
        {fieldErrors.rollback_percentage && (
          <p id={rollbackErrorId} className="mt-1 text-sm text-red-700" data-testid="safety-config-rollback-error">
            {fieldErrors.rollback_percentage}
          </p>
        )}
      </div>

      {canEdit && (
        <div className="flex items-center gap-3">
          <button
            type="submit"
            disabled={saving}
            className="rounded-lg bg-blue-700 px-4 py-2 text-sm font-medium text-white hover:bg-blue-800 focus:outline-none focus:ring-2 focus:ring-blue-600 focus:ring-offset-2 disabled:opacity-60"
            data-testid="safety-config-save"
          >
            {saving ? 'Saving…' : 'Save safety configuration'}
          </button>
          <p role="status" className="text-sm text-green-800" data-testid="safety-config-saved">
            {saved ? 'Saved.' : ''}
          </p>
        </div>
      )}
    </form>
  );
}
