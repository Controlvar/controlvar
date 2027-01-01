import React from 'react';
import {
  DecisionBlock,
  DecisionReason,
  ExperimentResultsResponse,
  RecommendationAction,
} from '@/types/results';
import { unknownValueText } from '@/types/experiments';
import { WinnerIndicator } from '@/components/results/shared/WinnerIndicator';
import { shownTime } from '@/components/guardrails/GuardrailState';
import { criteriaSentence } from '@/components/experiments/decisionCriteria';
import { isKnownAnalysis } from '@/components/results/shared/resultFormat';

/**
 * The decision of an experiment with decision criteria (#2598), at the top of
 * the results page's summary card, where the recommendation pill is for an
 * experiment without them.
 *
 * It shows the API's `summary.decision` and computes nothing: the verdict is
 * the block's, the line under the heading names the reason the block says
 * decided it (`deciding_reason`, the first rule that held, so the first check
 * not met in the order sample ratio, guardrail breached, runtime, users,
 * interval), and every reason's sentence is the server's, word for word. No
 * count of days is made here: a runtime not yet met shows `ready_at` as a
 * time. Each check's state is said in words, never by colour alone.
 */

export const DECISION_HEADING = 'Decision';

/**
 * Each check's state, in words: the API's three states. `not_assessed` is a
 * check that was not made, and some never will be (a second treatment under
 * sequential testing, a sample ratio with one variant given traffic), so it
 * does not promise a measurement.
 */
export const STATE_WORDS: Record<DecisionReason['status'], string> = {
  met: 'Met',
  not_met: 'Not met',
  not_assessed: 'Not assessed',
};

/** The verdict, in words; a ship names its variant. */
export const VERDICT_WORDS: Record<RecommendationAction, string> = {
  SHIP_VARIANT: 'Ship',
  KEEP_CONTROL: 'Keep control',
  CONTINUE_TESTING: 'Continue testing',
  INCONCLUSIVE: 'Inconclusive',
};

/** The verdict's words; one this dashboard does not know says so. */
export function verdictWord(verdict: RecommendationAction): string {
  return VERDICT_WORDS[verdict] ?? unknownValueText('verdict');
}

/** The win sentence for a significant variant the decision does not ship. */
export function leadingLine(name: string): string {
  return `Leading: ${name} (not a winner until every check is met)`;
}

/** The count line: "4 of 5 checks met". */
export function countLine(reasons: DecisionReason[]): string {
  const met = reasons.filter((r) => r.status === 'met').length;
  return `${met} of ${reasons.length} ${reasons.length === 1 ? 'check' : 'checks'} met`;
}

/** The sentence for variants given no traffic: they never reach the decision's checks. */
export function zeroArmLine(names: string[]): string {
  const list =
    names.length <= 1 ? (names[0] ?? '') : `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`;
  const one = names.length <= 1;
  return (
    `${list} ${one ? 'is' : 'are'} given 0% of the traffic, so ${one ? 'it gets' : 'they get'} no users and ` +
    'the decision cannot be reached while this experiment runs. To decide, clone it and give every variant a share.'
  );
}

/** A variant's name in the results, by id. */
function variantName(results: ExperimentResultsResponse, id: string | null): string | null {
  if (!id) return null;
  for (const metric of results.metrics) {
    const variant = metric.variants.find((v) => v.variant_id === id);
    if (variant) return variant.variant_name;
  }
  return null;
}

/**
 * The line under the heading: the verdict, then the sentence of the reason
 * that decided it, then how many other checks are not met ("and 2 more"). A
 * ship names its variant and counts nothing more. With no deciding reason (the
 * criteria could not be read, or the decision could not be computed) the
 * summary's own reason is said. A sentence that already opens with the
 * verdict's words ("Keep control (roll back): …") is said once, not after
 * them again.
 */
export function verdictLine(decision: DecisionBlock, results: ExperimentResultsResponse): string {
  const shipped = decision.verdict === 'SHIP_VARIANT' ? variantName(results, decision.variant_id) : null;
  const label = shipped ? `Ship ${shipped}` : verdictWord(decision.verdict);
  const at = decision.deciding_reason;
  const deciding = at !== null && at >= 0 && at < decision.reasons.length ? decision.reasons[at] : null;
  const sentence = (deciding ? deciding.sentence : results.summary.recommendation_reason).replace(/\.\s*$/, '');
  const more =
    decision.verdict === 'SHIP_VARIANT'
      ? 0
      : decision.reasons.filter((r, i) => i !== at && r.status !== 'met').length;
  const said = sentence.toLowerCase().startsWith(label.toLowerCase()) ? sentence : `${label}: ${sentence}`;
  return `${said}${more > 0 ? `, and ${more} more` : ''}.`;
}

/** The metric the checks were made on, by the reasons' metric id; else the results' first. */
function leadMetric(decision: DecisionBlock, results: ExperimentResultsResponse) {
  const id = decision.reasons.find((r) => (r.code === 'sample_size' || r.code === 'effect') && r.metric_id)
    ?.metric_id;
  return results.metrics.find((m) => m.metric_id === id) ?? results.metrics[0];
}

interface DecisionCardProps {
  decision: DecisionBlock;
  results: ExperimentResultsResponse;
  /** Variants the experiment gives 0% of its traffic, by name; empty when none, or not known. */
  zeroArms?: string[];
}

export function DecisionCard({ decision, results, zeroArms = [] }: DecisionCardProps) {
  const unmet = decision.reasons.filter((r) => r.status !== 'met');
  const met = decision.reasons.filter((r) => r.status === 'met');
  const shipped = decision.verdict === 'SHIP_VARIANT' ? variantName(results, decision.variant_id) : null;
  const { summary } = results;
  // Only while the decision is pending: a variant kept from shipping, or one
  // of an experiment that can no longer be decided, is not about to win.
  const leading =
    decision.verdict === 'CONTINUE_TESTING' && summary.has_winner
      ? variantName(results, summary.winning_variant_id)
      : null;
  const lead = leadMetric(decision, results);

  return (
    <section aria-labelledby="decision-heading" className="space-y-3" data-testid="decision-card">
      <h3 id="decision-heading" className="text-base font-semibold text-slate-900">
        {DECISION_HEADING}
      </h3>
      <p className="text-sm font-semibold text-slate-900" data-testid="decision-verdict">
        {verdictLine(decision, results)}
      </p>
      {decision.reasons.length > 0 && (
        <p className="text-sm text-slate-700" data-testid="decision-count">
          {countLine(decision.reasons)}
        </p>
      )}
      {unmet.length > 0 && (
        <ul className="space-y-2" data-testid="decision-unmet">
          {unmet.map((reason, index) => (
            <ReasonRow key={`unmet-${index}`} reason={reason} />
          ))}
        </ul>
      )}
      {met.length > 0 && (
        <details className="text-sm text-slate-700" data-testid="decision-met">
          <summary className="cursor-pointer font-medium text-slate-800 focus:outline-none focus:ring-2 focus:ring-blue-600 rounded">
            {met.length === 1 ? 'The check met' : `The ${met.length} checks met`}
          </summary>
          <ul className="mt-2 space-y-2">
            {met.map((reason, index) => (
              <ReasonRow key={`met-${index}`} reason={reason} />
            ))}
          </ul>
        </details>
      )}
      {shipped && (
        <div>
          <p className="text-sm text-slate-600 mb-1">Winner</p>
          <WinnerIndicator variantName={shipped} show />
        </div>
      )}
      {leading && (
        <p className="text-sm font-medium text-slate-700" data-testid="decision-leading">
          {leadingLine(leading)}
        </p>
      )}
      {decision.criteria && (
        <p className="text-sm text-slate-700" data-testid="decision-criteria-line">
          <span className="font-medium text-slate-900">Criteria:</span>{' '}
          {criteriaSentence(
            decision.criteria,
            lead?.metric_name ?? null,
            // An analysis this dashboard does not know: no unit is guessed (#2611).
            lead && !isKnownAnalysis(lead) ? null : lead?.analysis !== 'mean',
          )}
        </p>
      )}
      {/* Only while the decision waits: a verdict already reached (a breached
          guardrail keeps the control) is not held back by the empty arm. */}
      {zeroArms.length > 0 && decision.verdict === 'CONTINUE_TESTING' && (
        <p className="text-sm text-slate-700" data-testid="decision-zero-arm">
          {zeroArmLine(zeroArms)}
        </p>
      )}
    </section>
  );
}

function ReasonRow({ reason }: { reason: DecisionReason }) {
  return (
    <li className="text-sm text-slate-700" data-testid="decision-reason" data-status={reason.status}>
      <span className="font-semibold text-slate-900" data-testid="decision-reason-state">
        {STATE_WORDS[reason.status] ?? unknownValueText('state')}
      </span>
      {': '}
      <span className="[overflow-wrap:anywhere]" data-testid="decision-reason-sentence">
        {reason.sentence}
      </span>
      {reason.missing && (
        <span className="block text-slate-600" data-testid="decision-reason-missing">
          Missing: {reason.missing}
        </span>
      )}
      {reason.ready_at && (
        <span className="block text-slate-600" data-testid="decision-reason-ready-at">
          Runtime met from {shownTime(reason.ready_at)}
        </span>
      )}
      {reason.code === 'guardrail' && reason.checked_at && (
        <span className="block text-slate-600" data-testid="decision-reason-checked-at">
          Checked {shownTime(reason.checked_at)}
        </span>
      )}
    </li>
  );
}

/**
 * What the Sequential tab's banner adds: what else the decision needs besides
 * the effect the banner is about, each the API's own words (`missing`), or
 * null when nothing else is missing or the experiment has no criteria.
 */
export function decisionAlsoNeeds(decision: DecisionBlock | null | undefined): string | null {
  if (!decision) return null;
  const needs = decision.reasons
    .filter((r) => r.code !== 'effect' && r.status !== 'met' && r.missing)
    .map((r) => r.missing as string);
  return needs.length > 0 ? `The decision also needs: ${needs.join('; ')}.` : null;
}
