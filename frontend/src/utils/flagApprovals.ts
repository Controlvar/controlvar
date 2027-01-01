/**
 * Approvals for flag changes (beta, #2013): the policy the dashboard reads,
 * and every sentence it shows about a change that waits for an approver.
 *
 * The server decides. These helpers only choose the route and the words: in
 * an environment whose policy, as last read from `GET /api/v1/environments`,
 * requires approval, a change goes to the environment's own routes and is
 * shown as waiting, never as saved. A policy that could not be read changes
 * nothing: the pages route as they did before approvals, and a held answer
 * (202) is still shown as waiting, because it is told apart by its body.
 */
import type { ApprovalChangeSummary, ApprovalRequest } from '@/services/approvalRequests';
import { unknownValueText } from '@/types/experiments';
import { parseApiTimestamp } from '@/utils/apiTimestamp';
import {
  FLAG_ENVIRONMENTS,
  FLAG_ENVIRONMENT_LABELS,
  FlagEnvironment,
  isFlagEnvironment,
} from '@/utils/flagEnvironments';
import { PROMOTED_FIELDS } from '@/utils/flagPromotion';

// ---------------------------------------------------------------------------
// The policy
// ---------------------------------------------------------------------------

/** One environment's approval setting. */
export interface EnvironmentPolicy {
  requiresApproval: boolean;
  /** Who approves there besides superusers: `ADMIN`, or `DEVELOPER` (developers and admins). */
  approverRole: string;
}

/** Each environment's approval setting, by environment. */
export type EnvironmentPolicies = Partial<Record<FlagEnvironment, EnvironmentPolicy>>;

/**
 * The policy in an answer of `GET /api/v1/environments`, or null when the
 * answer is not the list the API documents (an entry without a known key or
 * a boolean `requires_approval`).
 */
export function readPolicies(answer: unknown): EnvironmentPolicies | null {
  if (!Array.isArray(answer)) return null;
  const policies: EnvironmentPolicies = {};
  for (const entry of answer) {
    if (!entry || typeof entry !== 'object') return null;
    const { key, requires_approval: requires, approver_role: role } = entry as Record<string, unknown>;
    if (!isFlagEnvironment(key) || typeof requires !== 'boolean') return null;
    policies[key] = { requiresApproval: requires, approverRole: typeof role === 'string' ? role : 'ADMIN' };
  }
  return policies;
}

/** Whether *environment* requires approval under *policies*; false when either is unknown. */
export function requiresApproval(
  policies: EnvironmentPolicies | null | undefined,
  environment: FlagEnvironment | null | undefined,
): boolean {
  return Boolean(environment && policies?.[environment]?.requiresApproval === true);
}

/** The environments that require approval, production first (the order the API names them in). */
export function protectedEnvironments(policies: EnvironmentPolicies | null | undefined): FlagEnvironment[] {
  return FLAG_ENVIRONMENTS.filter((environment) => requiresApproval(policies, environment));
}

// ---------------------------------------------------------------------------
// Words: the dashboard's own
// ---------------------------------------------------------------------------

const label = (environment: FlagEnvironment): string => FLAG_ENVIRONMENT_LABELS[environment];

/** Beside the switcher, and on the flag list's rows, in an environment that requires approval. */
export const APPROVAL_REQUIRED = 'Approval required';

/** The switcher's option for an environment that requires approval. */
export function approvalRequiredOption(environment: FlagEnvironment): string {
  return `${label(environment)} (approval required)`;
}

/** The Production banner while Production requires approval. */
export const PRODUCTION_APPROVAL_BANNER =
  'You are editing Production. Changes need approval before they reach live users.';

/** After a change was sent for approval (a 202), in a polite status. */
export function sentForApprovalText(environment: FlagEnvironment): string {
  return `Sent for approval. ${label(environment)} is unchanged until an approver approves it.`;
}

/** The on/off control in an environment that requires approval. */
export function requestToggleText(on: boolean): string {
  return on ? 'Request turning off' : 'Request turning on';
}

/** Save, in an environment that requires approval. */
export function requestChangeText(environment: FlagEnvironment): string {
  return `Request change in ${label(environment)}`;
}

/** Why the request controls do nothing while a request waits. */
export function waitingForApprovalText(environment: FlagEnvironment): string {
  return `A change to this flag is waiting for approval in ${label(environment)}.`;
}

/** A stable route refused a change because approval was turned on after the page loaded. */
export function nowRequiresApprovalText(environment: FlagEnvironment): string {
  return `${label(environment)} now requires approval. Nothing was saved; use Request change.`;
}

/** Promotion into an environment that requires approval: the confirm. */
export function promotionApprovalText(target: FlagEnvironment): string {
  const into = label(target);
  return `${into} requires approval. This sends the promotion for approval; ${into} is unchanged until an approver approves it.`;
}

/** Promotion into an environment that requires approval: the button. */
export function requestPromotionText(target: FlagEnvironment): string {
  return `Request promotion to ${label(target)}`;
}

/** Added to Pause's confirm while Production requires approval. */
export const PAUSE_APPROVAL_NOTE =
  'A paused schedule can be resumed only after a superuser turns approval off for Production.';

/**
 * On the flag page in Production while Production requires approval, for a
 * user who may change flags and is not a superuser: who can turn it off in an emergency.
 */
export const EMERGENCY_OFF_NOTE =
  'To turn this flag off in an emergency, ask a superuser to roll it back to 0% on this page. A rollback needs no approval.';

// ---------------------------------------------------------------------------
// Words: the flag page's emergency rollback (EmergencyRollback). It is the
// manual rollback, `POST /api/v1/safety/feature-flags/{id}/rollback` with
// `percentage=0`: a superuser's, never held for approval. "Recorded" is the
// `safety_rollback` audit entry it writes on the flag, by the caller
// (test_audit_service_sites.py::test_manual_rollback_is_recorded_by_the_calling_user).
// The label below is the only place its name is written in this file, so the
// docs test that holds the guide's bold names to it reads the label itself.
// ---------------------------------------------------------------------------

/**
 * Turning a flag off changes the server's answer; an app keeps an answer it
 * already has (#2747). The 5 minutes are the SDKs' default cache lifetime:
 * backend/tests/unit/sdk/test_kill_switch_numbers.py reads both.
 */
export const APP_KEEPS_ANSWER_NOTE =
  'An app that already has an answer can keep it, usually for up to 5 minutes, and longer on an open screen or an offline device.';

/** On a rollback's confirmation: when the server's answer changes, and the apps'. */
export const ROLL_BACK_REACH = `Once you confirm, the server answers off. ${APP_KEEPS_ANSWER_NOTE}`;

/** Beside the control, for a superuser. */
export const ROLL_BACK_NOTE =
  "To turn this flag off in an emergency, roll it back to 0%. A rollback needs no approval and is recorded in the flag's history.";

/** The control, and the docs' name for it. */
export const ROLL_BACK_LABEL = 'Roll back to 0%';

/** The confirmation's heading (the Safety page's own). */
export const ROLL_BACK_TITLE = 'Confirm Rollback';

/**
 * What a rollback to 0% does (`execute_rollback`): INACTIVE, the global
 * percentage 0, every ACTIVE schedule paused. It says nothing about a
 * schedule the flag may not have.
 */
export const ROLL_BACK_EFFECT =
  `The flag will be turned off for every user, including users matched by a targeting rule. They get the flag's off value. Its global rollout percentage goes to 0%. Any active rollout schedule of the flag is paused. ${ROLL_BACK_REACH}`;

/** Turning it on again, while Production requires approval. */
export const ROLL_BACK_TURN_ON =
  'To serve it again, request turning it on. Once that is approved, the flag comes back at 0%, so at first only users matched by a targeting rule are served.';

/**
 * While a request waits in Production: approving it later fails as stale
 * (409), because the rollback changes `is_active` and `rollout_percentage`.
 */
export const ROLL_BACK_PENDING = 'The change waiting for approval fails if it is approved after this rollback.';

/** The rollback answered `success: true`. */
export function rolledBackText(name: string): string {
  return `${name} is off: the server answers off now. ${APP_KEEPS_ANSWER_NOTE} Turning the flag on again needs an approved request, and it comes back at 0%.`;
}

/** Only when the answer's `details.paused_schedules` names one or more (#2615's rule). */
export function pausedSchedulesText(count: number): string {
  return count === 1
    ? 'Its active rollout schedule is now paused.'
    : `Its ${count} active rollout schedules are now paused.`;
}

/** After a rollback, while a request waits in Production. */
export const ROLLED_BACK_PENDING = 'The change waiting for approval now fails if it is approved.';

/** A 403, a network failure or another error: nothing is claimed about the flag. */
export function rollBackFailedText(message: string): string {
  return `Rollback failed: ${message}`;
}

/** Approve's confirm. */
export function approveConfirmText(environment: FlagEnvironment): string {
  return `Approving applies this change to ${label(environment)} now.`;
}

/** A requester or decider the caller may not see. */
export const ANOTHER_USER = 'Another user';

export const APPROVAL_REQUESTS_TITLE = 'Approval requests';

/** The flag list's link to the queue; the count is the API's `total` of pending requests. */
export function approvalRequestsLink(pending: number | null): string {
  return pending === null ? APPROVAL_REQUESTS_TITLE : `${APPROVAL_REQUESTS_TITLE} (${pending} pending)`;
}

export const APPROVAL_REQUESTS_INTRO =
  'Changes waiting for an approver in an environment that requires approval. Nobody is notified of a new request.';

export const APPROVAL_STATUS_LABELS: Record<string, string> = {
  pending: 'Pending approval',
  applied: 'Applied',
  rejected: 'Rejected',
  cancelled: 'Cancelled',
  failed: 'Failed',
};

export function approvalStatusLabel(status: string): string {
  return APPROVAL_STATUS_LABELS[status] ?? status;
}

export function approveActionLabel(key: string, environment: FlagEnvironment): string {
  return `Approve change to ${key} in ${label(environment)}`;
}

export function rejectActionLabel(key: string, environment: FlagEnvironment): string {
  return `Reject change to ${key} in ${label(environment)}`;
}

export function cancelActionLabel(key: string, environment: FlagEnvironment): string {
  return `Cancel request for ${key} in ${label(environment)}`;
}

export const REJECT_REASON_LABEL = 'Reason for rejecting';
export const REJECT_REASON_MAX = 2000;
export const REJECT_REASON_HINT = 'Required, up to 2,000 characters. It is shown with the request.';
export const REJECT_REASON_REQUIRED = 'Enter a reason for rejecting this change.';

export function approvedText(key: string, environment: FlagEnvironment): string {
  return `Approved. The change to ${key} in ${label(environment)} was applied.`;
}

export function rejectedText(key: string, environment: FlagEnvironment): string {
  return `Rejected the change to ${key} in ${label(environment)}.`;
}

export function cancelledText(key: string, environment: FlagEnvironment): string {
  return `Cancelled the request for ${key} in ${label(environment)}.`;
}

/** The queue shows the newest requests only, and says so when more match. */
export function newestShownText(shown: number, total: number): string {
  return `Showing the newest ${shown} of ${total} requests.`;
}

export const NO_APPROVAL_REQUESTS = 'No approval requests with this status.';

export const APPROVAL_REQUESTS_LOAD_ERROR = 'Could not load the approval requests. Reload the page to try again.';

// ---------------------------------------------------------------------------
// Words: the dashboard's copies of the API's refusals. Each is shown before
// anything is sent, as the reason a control does nothing, so it is the
// server's sentence for the same case, word for word.
// ---------------------------------------------------------------------------

/** `flag_level_refusal_text`: a flag's key, values, archive or delete while any environment requires approval. */
export function flagLevelRefusalText(environments: readonly string[]): string {
  return (
    "A flag's key, values, prerequisites, archiving and deletion apply in every environment " +
    'and cannot be sent for approval yet, so they are refused while an ' +
    `environment requires approval (${environments.join(', ')}). A superuser ` +
    'can turn approval off. Nothing was changed.'
  );
}

/** `ROLLOUT_REFUSED`: a rollout schedule's activate, resume, advance or active edit while Production requires approval. */
export const ROLLOUT_REFUSED =
  'Production requires approval for flag changes, so a rollout schedule cannot ' +
  'be activated, resumed, advanced by hand or changed while it is active. A ' +
  'superuser can turn approval off. Nothing was changed.';

/**
 * `approver_refusal_text`: someone who may not decide a request in *environment*.
 * An approver role this dashboard does not know is said as unknown.
 */
export function approverRefusalText(environment: string, role: string): string {
  if (role !== 'ADMIN' && role !== 'DEVELOPER') {
    return `Only an approver for ${environment} can approve or reject this change. ${unknownValueText('approver role')}.`;
  }
  const who = role === 'DEVELOPER' ? 'the DEVELOPER or ADMIN role' : 'the ADMIN role';
  return `Only an approver for ${environment} can approve or reject this change: a user with ${who}, or a superuser.`;
}

/** `OWN_REQUEST_REFUSED`: the requester deciding their own request. */
export const OWN_REQUEST_REFUSED = 'You requested this change. Another approver must approve it.';

// ---------------------------------------------------------------------------
// A request's change, as text
// ---------------------------------------------------------------------------

/** One setting a request changes: its name, and its value before and after, as short text. */
export interface ChangeRow {
  field: keyof ApprovalChangeSummary;
  label: string;
  before: string;
  after: string;
}

function onOff(value: boolean | null): string {
  return value === true ? 'On' : value === false ? 'Off' : '—';
}

function percent(value: number | null): string {
  return typeof value === 'number' && Number.isFinite(value) ? `${Math.round(value)}%` : '—';
}

/**
 * What a request changes, field by field, from the summary the API answers:
 * only the settings it sends with a value other than the one it was made
 * against. Rules and splits are named, never shown: "None", "Set" or "Changed".
 */
export function changeRows(request: Pick<ApprovalRequest, 'summary'>): ChangeRow[] {
  const summary = request.summary;
  if (!summary) return [];
  const rows: ChangeRow[] = [];
  if (summary.is_active) {
    const { before, after } = summary.is_active;
    rows.push({ field: 'is_active', label: PROMOTED_FIELDS.status, before: onOff(before), after: onOff(after) });
  }
  if (summary.rollout_percentage) {
    const { before, after } = summary.rollout_percentage;
    rows.push({ field: 'rollout_percentage', label: PROMOTED_FIELDS.rollout, before: percent(before), after: percent(after) });
  }
  for (const [field, label] of [
    ['targeting_rules', PROMOTED_FIELDS.rules],
    ['split', PROMOTED_FIELDS.split],
  ] as const) {
    const change = summary[field];
    if (!change) continue;
    rows.push({
      field,
      label,
      before: change.before === 'set' ? 'Set' : 'None',
      after: change.after === 'set' ? 'Changed' : 'None',
    });
  }
  return rows;
}

/** `2026-11-30 14:05 UTC`, or the value as given when it is not a time. */
export function formatUtc(value: string | null | undefined): string {
  if (!value) return '—';
  const d = parseApiTimestamp(value);
  if (Number.isNaN(d.getTime())) return value;
  return `${d.toISOString().slice(0, 16).replace('T', ' ')} UTC`;
}

/** The environment a request names, when it is one the dashboard knows. */
export function requestEnvironment(request: Pick<ApprovalRequest, 'environment'>): FlagEnvironment | null {
  return isFlagEnvironment(request.environment) ? request.environment : null;
}
