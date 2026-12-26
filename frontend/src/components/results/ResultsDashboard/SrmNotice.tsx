import React from 'react';
import { MetricResult, SrmResult } from '@/types/results';
import { docsUrl } from '@/services/docs';
import { isFiniteNumber } from '@/components/results/shared/resultFormat';

interface SrmNoticeProps {
  srm: SrmResult | null | undefined;
  /** Used only to name the variants the check keys by id. */
  metrics: MetricResult[];
}

export const SRM_HEADING = 'The traffic split does not match the allocation.';
export const SRM_BODY =
  'When this happens, assignment or tracking is usually broken, so these results should not ' +
  'be trusted, including the recommendation. Find the cause before you decide.';
/**
 * The qualifier the "Leading" chip, the Bayesian panel and the Sequential
 * tab's stopping banner carry under a mismatch.
 */
export const SRM_QUALIFIER =
  'The traffic split does not match the allocation, so treat this with caution.';
/**
 * What the line says when the server gives no warning (#2710): the check
 * found no mismatch at its threshold. Not "passed" or "matches": a split
 * that is off can still give a p-value above the threshold, the more easily
 * the fewer users. The threshold is the server's
 * (srm_service.SRM_P_VALUE_THRESHOLD), as the user guide gives it; nothing
 * here applies it.
 */
export const SRM_NO_MISMATCH = 'no mismatch at the p < 0.001 threshold';

/**
 * A p-value as the notice shows it: "p < 0.001" below the server's threshold,
 * otherwise two significant figures ("p = 0.39", "p = 1").
 */
export function formatSrmP(p: number): string {
  if (!isFiniteNumber(p)) return 'p unavailable';
  if (p < 0.001) return 'p < 0.001';
  return `p = ${Number(p.toPrecision(2))}`;
}

function formatCount(n: number): string {
  return isFiniteNumber(n) ? Math.round(n).toLocaleString('en-US') : '—';
}

/** Variant ids in the results' order (control first), then any the check adds. */
function orderedIds(srm: SrmResult, metrics: MetricResult[]): string[] {
  const known = (metrics[0]?.variants ?? []).map((v) => v.variant_id);
  const fromCheck = Object.keys({ ...srm.expected, ...srm.observed });
  return [
    ...known.filter((id) => fromCheck.includes(id)),
    ...fromCheck.filter((id) => !known.includes(id)),
  ];
}

function variantName(id: string, metrics: MetricResult[]): string {
  for (const metric of metrics) {
    const v = metric.variants.find((vr) => vr.variant_id === id);
    if (v) return v.variant_name;
  }
  return id;
}

/**
 * The sample-ratio check, above the tabs because a mismatch qualifies every
 * tab. It follows the server's `warning` and applies no threshold of its own.
 *
 * - `srm` null (a bandit, no assignments yet, or a check that failed on the
 *   server): nothing. Absence is not a pass, so nothing says "passed".
 * - `warning` false: one quiet line, so a reader can see the split is checked.
 *   It says no mismatch was found at the threshold, never that the split
 *   matches.
 * - `warning` true: a region with the observed and expected counts.
 *
 * Visible text in a region, not an alert: it qualifies the numbers.
 */
export function SrmNotice({ srm, metrics }: SrmNoticeProps) {
  if (!srm) return null;

  if (!srm.warning) {
    return (
      <p className="text-sm text-slate-600" data-testid="srm-check-passed">
        Sample ratio check: {SRM_NO_MISMATCH} (
        <span data-testid="srm-p">{formatSrmP(srm.p_value)}</span>).
      </p>
    );
  }

  const ids = orderedIds(srm, metrics);
  return (
    <section
      aria-labelledby="srm-notice-heading"
      data-testid="srm-notice"
      className="rounded-lg border border-amber-400 bg-amber-50 p-4 space-y-2"
    >
      <h3 id="srm-notice-heading" className="text-sm font-semibold text-amber-900">
        <span aria-hidden="true">⚠ </span>
        {SRM_HEADING}
      </h3>
      <ul className="text-sm text-amber-900" data-testid="srm-counts">
        {ids.map((id) => (
          <li key={id} data-testid="srm-count">
            {variantName(id, metrics)}: {formatCount(srm.observed[id])} users (expected{' '}
            {formatCount(srm.expected[id])})
          </li>
        ))}
      </ul>
      <p className="text-sm text-amber-900">
        Chi-square {isFiniteNumber(srm.chi2) ? srm.chi2.toFixed(1) : '—'},{' '}
        <span data-testid="srm-p">{formatSrmP(srm.p_value)}</span>.
      </p>
      <p className="text-sm text-amber-900">{SRM_BODY}</p>
      <a
        href={docsUrl('guides/user-guide', 'sample-ratio-check')}
        target="_blank"
        rel="noopener noreferrer"
        className="text-sm text-amber-900 underline"
        data-testid="srm-docs-link"
      >
        What a sample ratio mismatch is
      </a>
    </section>
  );
}

/** What a sample ratio notice says about whose split it checked (#1933). */
export interface SrmWording {
  /** The line when the check gives no warning; `p` is the formatted p-value. */
  passed: (p: React.ReactNode) => React.ReactNode;
  heading: string;
  body: string;
  /** Said when there is no check; nothing when absent. */
  missing?: string;
  /** Prefix of the test ids and of the heading's id. */
  idPrefix: string;
}

/**
 * The same notice, worded for one population: all users, or a saved segment's
 * users (#1933). The plain `SrmNotice` is unchanged for the page without a
 * segment.
 */
export function WordedSrmNotice({
  srm,
  metrics,
  wording,
}: SrmNoticeProps & { wording: SrmWording }) {
  const prefix = wording.idPrefix;
  if (!srm) {
    return wording.missing ? (
      <p className="text-sm text-slate-600" data-testid={`${prefix}-check-missing`}>
        {wording.missing}
      </p>
    ) : null;
  }

  if (!srm.warning) {
    return (
      <p className="text-sm text-slate-600" data-testid={`${prefix}-check-passed`}>
        {wording.passed(<span data-testid={`${prefix}-p`}>{formatSrmP(srm.p_value)}</span>)}
      </p>
    );
  }

  const ids = orderedIds(srm, metrics);
  return (
    <section
      aria-labelledby={`${prefix}-notice-heading`}
      data-testid={`${prefix}-notice`}
      className="rounded-lg border border-amber-400 bg-amber-50 p-4 space-y-2"
    >
      <h3 id={`${prefix}-notice-heading`} className="text-sm font-semibold text-amber-900">
        <span aria-hidden="true">⚠ </span>
        {wording.heading}
      </h3>
      <ul className="text-sm text-amber-900" data-testid={`${prefix}-counts`}>
        {ids.map((id) => (
          <li key={id} data-testid={`${prefix}-count`}>
            {variantName(id, metrics)}: {formatCount(srm.observed[id])} users (expected{' '}
            {formatCount(srm.expected[id])})
          </li>
        ))}
      </ul>
      <p className="text-sm text-amber-900">
        Chi-square {isFiniteNumber(srm.chi2) ? srm.chi2.toFixed(1) : '—'},{' '}
        <span data-testid={`${prefix}-p`}>{formatSrmP(srm.p_value)}</span>.
      </p>
      <p className="text-sm text-amber-900">{wording.body}</p>
      <a
        href={docsUrl('guides/user-guide', 'sample-ratio-check')}
        target="_blank"
        rel="noopener noreferrer"
        className="text-sm text-amber-900 underline"
        data-testid={`${prefix}-docs-link`}
      >
        What a sample ratio mismatch is
      </a>
    </section>
  );
}
