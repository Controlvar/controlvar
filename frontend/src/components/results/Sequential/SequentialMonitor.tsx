import React from 'react';
import { useCountedUsers } from '@/components/results/shared/countedUsers';
import { SequentialTestingResponse } from '@/types/sequential';
import { EarlyStoppingBanner, sequentialArms } from './EarlyStoppingBanner';
import { EvidenceRatioChart } from './EvidenceRatioChart';
import { AnalysisNotice } from '@/components/results/shared/AnalysisNotice';
import {
  formatAmount,
  formatSignedAmount,
  isKnownAnalysis,
  unknownAnalysisLine,
} from '@/components/results/shared/resultFormat';

interface SequentialMonitorProps {
  data: SequentialTestingResponse;
  /**
   * Whether a lower value is the better one for the primary metric, which the
   * analysis ran on. The banner needs it to tell a better variant from a worse
   * one; undefined when the metric could not be read.
   */
  lowerIsBetter?: boolean;
  /** The server's sample-ratio warning, passed to the stopping banner (#1737). */
  srmWarning?: boolean;
  /**
   * What the metric's mean is ("revenue per user"), when the analysis compares
   * means (`analysis: "mean"`): the interval is then a difference in that
   * value, shown as amounts.
   */
  meanLabel?: string;
  /**
   * How many variants the experiment has (the Overview's). With three or more
   * the tab says that it tests only the treatment it names.
   */
  variantCount?: number;
  /** "The decision also needs: …" for the stopping banner (#2598); null or absent: nothing. */
  decisionAlsoNeeds?: string | null;
}

/** An interval bound: a signed amount for a mean, else as it always was. */
function bound(value: number, asMean: boolean): string {
  return asMean ? formatSignedAmount(value) : value.toFixed(4);
}

export function SequentialMonitor({
  data,
  lowerIsBetter,
  srmWarning,
  meanLabel,
  variantCount,
  decisionAlsoNeeds,
}: SequentialMonitorProps) {
  const users = useCountedUsers();
  // An analysis this dashboard does not know (a ratio, #2599): one read-only
  // line, never its sequence and stopping banner in a share's units.
  if (!isKnownAnalysis(data)) {
    return (
      <div data-testid="sequential-monitor" className="space-y-6">
        <AnalysisNotice status={data.analysis_status} notice={data.analysis_notice} />
        <p className="text-sm text-slate-600" data-testid="sequential-unknown-analysis">
          {unknownAnalysisLine(data)}
        </p>
      </div>
    );
  }

  const boundary = data.msprt_result?.boundary ?? 1 / 0.05; // default 20
  const asMean = data.analysis === 'mean';
  const meanName = meanLabel ?? 'mean per user';
  // The arms the server compared, when it names both. Without them (an older
  // server, an answer cached before it named them) the tab reads as it did.
  const arms = sequentialArms(data);

  // `at_risk` is the top-level advisory flag; older responses carry only
  // `long_running_risk.is_at_risk`.
  const atRisk = data.at_risk ?? data.long_running_risk?.is_at_risk ?? false;

  return (
    <div data-testid="sequential-monitor" className="space-y-6">
      <AnalysisNotice status={data.analysis_status} notice={data.analysis_notice} />

      {/* Static, and outside the banner's live region: it does not change
          when the recommendation does. */}
      {arms && (
        <p className="text-sm text-slate-700" data-testid="sequential-arms-line">
          Compares <strong className="[overflow-wrap:anywhere]">{arms.treatment}</strong> with{' '}
          <strong className="[overflow-wrap:anywhere]">{arms.control}</strong>.
          {variantCount !== undefined && variantCount >= 3 && (
            <>
              {' '}
              This experiment has {variantCount} variants; this tab tests only{' '}
              <strong className="[overflow-wrap:anywhere]">{arms.treatment}</strong>, the
              earliest one other than the control. The Overview compares each variant with the
              control.
            </>
          )}
        </p>
      )}

      {asMean && (
        <p className="text-sm text-slate-600" data-testid="sequential-analysis-line">
          Difference in {meanName},{' '}
          {arms ? `${arms.treatment} minus ${arms.control}` : 'treatment minus control'}, over
          every {users} user (0 for a user with none).
        </p>
      )}

      {/* Stopping banner */}
      <EarlyStoppingBanner
        msprtResult={data.msprt_result}
        recommendedAction={data.recommended_action}
        confidenceSequence={data.confidence_sequence}
        lowerIsBetter={lowerIsBetter}
        srmWarning={srmWarning}
        arms={arms}
        decisionAlsoNeeds={decisionAlsoNeeds}
      />

      {/* Evidence ratio chart */}
      <section aria-label="Evidence trajectory">
        <h4 className="text-sm font-semibold text-slate-700 mb-3">
          Evidence Ratio Over Time
        </h4>
        <EvidenceRatioChart
          trajectory={data.evidence_trajectory}
          boundary={boundary}
        />
      </section>

      {/* Confidence sequence */}
      {data.confidence_sequence && (
        <section
          aria-label="Confidence sequence"
          data-testid="confidence-sequence"
          className="bg-slate-50 rounded-lg p-4"
        >
          <h4 className="text-sm font-semibold text-slate-700 mb-2">
            {asMean
              ? `Always-Valid Confidence Interval — difference in ${meanName}`
              : 'Always-Valid Confidence Interval'}
          </h4>
          <div className="flex gap-8 text-sm">
            <div>
              <span className="text-slate-500">Lower: </span>
              <span className="font-mono font-medium" data-testid="ci-lower">
                {bound(data.confidence_sequence.lower, asMean)}
              </span>
            </div>
            <div>
              <span className="text-slate-500">Upper: </span>
              <span className="font-mono font-medium" data-testid="ci-upper">
                {bound(data.confidence_sequence.upper, asMean)}
              </span>
            </div>
            <div>
              <span className="text-slate-500">Width: </span>
              <span className="font-mono font-medium" data-testid="ci-width">
                {asMean
                  ? formatAmount(data.confidence_sequence.width)
                  : data.confidence_sequence.width.toFixed(4)}
              </span>
            </div>
            <div>
              <span className="text-slate-500">N: </span>
              <span className="font-mono font-medium" data-testid="ci-n">
                {data.confidence_sequence.sample_size.toLocaleString()}
              </span>
            </div>
          </div>
        </section>
      )}

      {/* Long-running risk: an advisory note, not a stop recommendation. The
          stop/continue decision is the banner above (#286). */}
      {atRisk && (
        <div
          data-testid="long-running-risk"
          className="bg-slate-50 border border-slate-300 rounded-lg p-4"
          role="note"
        >
          <p className="text-sm font-semibold text-slate-800">
            Note: running longer than planned
          </p>
          {data.long_running_risk && (
            <p className="text-xs text-slate-700 mt-1">
              Running {data.long_running_risk.actual_duration_days} of{' '}
              {data.long_running_risk.expected_duration_days} expected days (
              {(data.long_running_risk.risk_ratio * 100).toFixed(0)}%).{' '}
              {data.long_running_risk.recommendation}
            </p>
          )}
          <p className="text-xs text-slate-700 mt-1">
            This is advisory: running long is not a reason to stop and not
            evidence of no effect.
          </p>
        </div>
      )}

      {/* Alpha spending boundaries */}
      {data.alpha_spending.length > 0 && (
        <section aria-label="Alpha spending boundaries">
          <h4 className="text-sm font-semibold text-slate-700 mb-2">
            Alpha Spending Schedule
          </h4>
          <div className="overflow-x-auto">
            <table
              className="min-w-full text-sm"
              data-testid="alpha-spending-table"
            >
              <thead>
                <tr className="border-b border-slate-200">
                  <th className="text-left py-2 pr-4 text-slate-600 font-medium">
                    Look
                  </th>
                  <th className="text-right py-2 pr-4 text-slate-600 font-medium">
                    Cumulative Alpha
                  </th>
                  <th className="text-right py-2 pr-4 text-slate-600 font-medium">
                    Boundary Z
                  </th>
                  <th className="text-right py-2 text-slate-600 font-medium">
                    Boundary P
                  </th>
                </tr>
              </thead>
              <tbody>
                {data.alpha_spending.map((row) => (
                  <tr key={row.look_number} className="border-b border-slate-100">
                    <td className="py-1.5 pr-4">{row.look_number}</td>
                    <td className="py-1.5 pr-4 text-right font-mono">
                      {row.cumulative_alpha.toFixed(4)}
                    </td>
                    <td className="py-1.5 pr-4 text-right font-mono">
                      {row.boundary_z.toFixed(3)}
                    </td>
                    <td className="py-1.5 text-right font-mono">
                      {row.boundary_p.toFixed(4)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </div>
  );
}
