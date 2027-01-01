/**
 * Decision criteria (beta, #2598): how an experiment's results are judged, set
 * in the new-experiment form (guided setup's Estimate step and the single-page
 * form) and on a draft's page, and shown beside the decision on the results
 * page.
 *
 * - `decision_criteria` is `{target_effect, min_runtime_days}`
 *   (`backend/app/schemas/decision_criteria.py`). The forms set a target as a
 *   relative lift, typed in percent (5 is +5%, sent as 0.05). A target stored
 *   as an absolute difference (through the API) is shown and kept as one: a
 *   draft's form then types it in the metric's unit, and never turns it into a
 *   relative one.
 * - The new-experiment form always sends both keys, at the API's defaults
 *   unless changed (no target, 7 days), for every type but a bandit, which the
 *   API refuses criteria on.
 * - The API echoes what it stored in every experiment answer
 *   (`ExperimentResponse.decision_criteria`); an older server ignores the
 *   field and answers none. Each form compares the answer with what it sent
 *   (`sameCriteria`) and says so when they differ, so criteria are never lost
 *   without a word.
 * - The checks are the API's bounds: days a whole number from 0 to 365; a
 *   target above 0, at most 10 (+1,000%) when relative, and when absolute at
 *   most 1 for a conversion lead metric (a share of users), else at most 1e9.
 */
import { NEWER_READ_ONLY, unknownValueText, type DecisionCriteria } from '@/types/experiments';

// --- the API's defaults and bounds ---------------------------------------------

/** `GET /api/v1/experiments/decision-defaults`: no target, and this many days. */
export const DEFAULT_MIN_RUNTIME_DAYS = 7;
export const MAX_RUNTIME_DAYS = 365;
/** A relative target is a fraction of the control's value: at most 10 (+1,000%). */
export const MAX_RELATIVE_TARGET = 10;
/** An absolute target is in the lead metric's unit: a share of users for a conversion metric. */
export const MAX_ABSOLUTE_PROPORTION_TARGET = 1;
export const MAX_ABSOLUTE_TARGET = 1e9;

export const DEFAULT_CRITERIA: DecisionCriteria = {
  target_effect: null,
  min_runtime_days: DEFAULT_MIN_RUNTIME_DAYS,
};

// --- words ---------------------------------------------------------------------

export const CRITERIA_LEGEND = 'Decision criteria (beta)';
export const CRITERIA_SUBLINE =
  'Saved with the experiment and fixed once it starts. The results page decides from them and lists each check.';

export const TARGET_LABEL = 'Smallest lift worth shipping (%)';
export const TARGET_ABSOLUTE_LABEL = "Smallest lift worth shipping (absolute, in the primary metric's unit)";
/** The help, in substance as the plan gives it (EM2598-2). */
export const TARGET_HELP =
  'Optional. Empty: any significant improvement can ship once the other checks are met. Set: a ' +
  'variant ships when it is significant and its measured lift reaches this. A variant whose true ' +
  'lift is exactly this ships about half the time however long the test runs, so set it below the ' +
  'lift you expect. The planned sample is sized to detect the planned effect, not to clear this.';
export const TARGET_RELATIVE_EXAMPLE = "A relative lift: 5% means the control's 12% → 12.6%, not 17%.";
export const TARGET_ABSOLUTE_EXAMPLE =
  'Set through the API as an absolute difference. For a conversion metric it is a share of users: 0.02 is 2 percentage points.';

export const DAYS_LABEL = 'Run for at least (days)';
export const DAYS_HELP =
  'Whole calendar days from the start, pauses included: 0 to 365. No variant ships before then.';

export const GUARDRAILS_TERM = 'Guardrails';
export const GUARDRAILS_HELP =
  "Set on each metric's row. A breached guardrail keeps the control; one not measured yet holds the decision.";
export const NO_GUARDRAILS = 'None.';

export const BANDIT_CRITERIA_LINE =
  'A bandit moves traffic as it learns, so it has no decision criteria and none are saved.';

export const TARGET_RELATIVE_PROBLEM = 'Enter a lift above 0% and at most 1,000%, or leave it empty.';
export const TARGET_ABSOLUTE_PROPORTION_PROBLEM =
  'Enter a share above 0 and at most 1 (0.02 is 2 percentage points), or leave it empty.';
export const TARGET_ABSOLUTE_PROBLEM = 'Enter a number above 0 and at most 1,000,000,000, or leave it empty.';
export const DAYS_PROBLEM = 'Enter a whole number of days from 0 to 365.';

/** Said when an answer does not carry the criteria sent (an older server ignores them). */
export const CRITERIA_NOT_SAVED_CREATE =
  "The experiment was created, but its decision criteria were not saved: the server's answer did not " +
  'carry the ones sent. Set them below before you start it.';
export const CRITERIA_NOT_SAVED =
  "The decision criteria were not saved: the server's answer did not carry the ones sent. Reload the " +
  'page to see what is stored.';

// --- the form ------------------------------------------------------------------

/** The two fields as typed, and the kind a typed target is sent as. */
export interface CriteriaFormState {
  targetText: string;
  daysText: string;
  kind: 'relative' | 'absolute';
}

export const DEFAULT_CRITERIA_FORM: CriteriaFormState = {
  targetText: '',
  daysText: String(DEFAULT_MIN_RUNTIME_DAYS),
  kind: 'relative',
};

/** A number without float noise: 0.07 * 100 -> "7", not "7.000000000000001". */
function plain(value: number): string {
  return String(Number(value.toPrecision(12)));
}

/**
 * Whether the stored target is of a kind this dashboard does not know. The
 * section then shows the criteria and offers no form: a save sends them
 * whole, so it would replace the target with one of another kind.
 */
export function hasUnknownTargetKind(stored: DecisionCriteria | null | undefined): boolean {
  const kind: unknown = stored?.target_effect?.kind;
  return kind !== undefined && kind !== 'relative' && kind !== 'absolute';
}

/** The form a stored value starts from; the defaults when there is none. */
export function criteriaFormFromStored(stored: DecisionCriteria | null | undefined): CriteriaFormState {
  if (!stored) return { ...DEFAULT_CRITERIA_FORM };
  const target = stored.target_effect;
  return {
    targetText: target ? plain(target.kind === 'relative' ? target.value * 100 : target.value) : '',
    daysText: String(stored.min_runtime_days),
    kind: target?.kind === 'absolute' ? 'absolute' : 'relative',
  };
}

/** A finite number from a typed field, or null for blank or unreadable input. */
function readNumber(text: string): number | null {
  const trimmed = text.trim();
  if (trimmed === '') return null;
  const value = Number(trimmed);
  return Number.isFinite(value) ? value : null;
}

export interface CriteriaProblems {
  target: string | null;
  days: string | null;
}

/**
 * What the API would refuse in the form, field by field. `proportionLead`:
 * the primary metric (else the first) is a conversion metric, so an absolute
 * target is a share of users, at most 1. Null: a metric type this dashboard
 * does not know (a newer server's); no bound that depends on it is guessed,
 * and the server judges the value.
 */
export function criteriaProblems(form: CriteriaFormState, proportionLead: boolean | null): CriteriaProblems {
  const daysText = form.daysText.trim();
  const days = /^\d+$/.test(daysText) ? Number(daysText) : null;
  const daysProblem = days === null || days > MAX_RUNTIME_DAYS ? DAYS_PROBLEM : null;

  let targetProblem: string | null = null;
  if (form.targetText.trim() !== '') {
    const typed = readNumber(form.targetText);
    if (form.kind === 'relative') {
      const fraction = typed === null ? null : typed / 100;
      if (fraction === null || fraction <= 0 || fraction > MAX_RELATIVE_TARGET) {
        targetProblem = TARGET_RELATIVE_PROBLEM;
      }
    } else {
      const ceiling = proportionLead ? MAX_ABSOLUTE_PROPORTION_TARGET : MAX_ABSOLUTE_TARGET;
      if (typed === null || typed <= 0 || typed > ceiling) {
        targetProblem = proportionLead ? TARGET_ABSOLUTE_PROPORTION_PROBLEM : TARGET_ABSOLUTE_PROBLEM;
      }
    }
  }
  return { target: targetProblem, days: daysProblem };
}

/** The first problem, the target's before the days', or null. */
export function criteriaProblem(form: CriteriaFormState, proportionLead: boolean | null): string | null {
  const problems = criteriaProblems(form, proportionLead);
  return problems.target ?? problems.days;
}

/**
 * The criteria the form sends, both keys filled, or null while a field has a
 * problem. A relative lift typed in percent is sent as a fraction, rounded to
 * 12 significant digits (5 -> 0.05, 28.6 -> 0.286).
 */
export function buildCriteria(form: CriteriaFormState, proportionLead: boolean | null): DecisionCriteria | null {
  if (criteriaProblem(form, proportionLead) !== null) return null;
  const typed = form.targetText.trim();
  const value = typed === '' ? null : Number(typed);
  return {
    target_effect:
      value === null
        ? null
        : form.kind === 'relative'
          ? { kind: 'relative', value: Number((value / 100).toPrecision(12)) }
          : { kind: 'absolute', value },
    min_runtime_days: Number(form.daysText.trim()),
  };
}

/**
 * Whether an answer carries exactly the criteria sent: both keys, the same
 * number of days, and no target or the same kind and value. Anything else,
 * an absent field included, is not the same.
 */
export function sameCriteria(sent: DecisionCriteria | null, answered: unknown): boolean {
  if (sent === null) return answered === null;
  if (!answered || typeof answered !== 'object') return false;
  const echo = answered as { target_effect?: unknown; min_runtime_days?: unknown };
  if (echo.min_runtime_days !== sent.min_runtime_days) return false;
  const target = echo.target_effect;
  if (sent.target_effect === null) return target === null;
  if (!target || typeof target !== 'object') return false;
  const { kind, value } = target as { kind?: unknown; value?: unknown };
  return kind === sent.target_effect.kind && value === sent.target_effect.value;
}

// --- the criteria in words --------------------------------------------------------

/** "at least 7 days", "at least 1 day", or "no minimum runtime" for 0. */
export function runtimeWords(days: number): string {
  if (days === 0) return 'no minimum runtime';
  return `at least ${days} ${days === 1 ? 'day' : 'days'}`;
}

/**
 * The target in words, on the lead metric. `proportion`: the lead metric is a
 * conversion metric, so an absolute target is a share of users. Null: a lead
 * this dashboard does not know (#2611's rule: say so, never guess a unit).
 */
export function targetWords(
  target: DecisionCriteria['target_effect'],
  metricName: string | null,
  proportion: boolean | null,
): string {
  const on = metricName ? ` on ${metricName}` : '';
  if (target === null) {
    return `no target: any significant improvement${on} can ship once the other checks are met`;
  }
  if (target.kind !== 'relative' && target.kind !== 'absolute') return unknownValueText('target kind');
  if (target.kind === 'relative') {
    return `a variant ships at a lift of at least +${plain(target.value * 100)}%${on}`;
  }
  if (proportion === null) {
    return `a variant ships at a lift of at least ${plain(target.value)}${on} ${NEWER_READ_ONLY}`;
  }
  if (proportion) {
    return `a variant ships at a lift of at least ${plain(target.value * 100)} percentage points${on}`;
  }
  return `a variant ships at a lift of at least ${plain(target.value)}${on}, in the metric's own unit`;
}

/** "At least 7 days; no target: …" — the criteria in one sentence. */
export function criteriaSentence(
  criteria: DecisionCriteria,
  metricName: string | null,
  proportion: boolean | null,
): string {
  const runtime = runtimeWords(criteria.min_runtime_days);
  return `${runtime.charAt(0).toUpperCase()}${runtime.slice(1)}; ${targetWords(
    criteria.target_effect,
    metricName,
    proportion,
  )}.`;
}
