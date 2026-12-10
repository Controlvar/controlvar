import React, { useCallback, useEffect, useId, useRef, useState } from 'react';
import { AdminLayout } from '@/components/admin/AdminLayout';
import { withAdminGuard } from '@/components/admin/withAdminGuard';
import { InlineConfirm } from '@/components/ui/InlineConfirm';
import { ApprovalRequestsService, EnvironmentPolicyChange } from '@/services/approvalRequests';
import { FeatureFlagsService } from '@/services/featureFlags';
import { ROLLOUT_REFUSED, flagLevelRefusalText } from '@/utils/flagApprovals';
import { FLAG_ENVIRONMENTS, FlagEnvironment, isFlagEnvironment } from '@/utils/flagEnvironments';

/**
 * Admin → Environments (beta, #2013): whether each environment requires
 * approval for flag changes, and who approves there. Superusers only, as the
 * API's `PUT /api/v1/environments/{environment}` is.
 *
 * The settings are read from `GET /api/v1/environments` when the page opens
 * and again after every save, whether it was saved or refused: never kept, so
 * the page always shows what is stored. A save sends only what changed.
 * Turning approval on asks first, naming what is then refused, in the API's
 * own words.
 */

export const ENVIRONMENTS_TITLE = 'Environments';
export const ENVIRONMENTS_INTRO =
  'Where approval is required, a change to what an environment serves waits until another user who may approve there approves it.';
export const REQUIRE_APPROVAL_LABEL = 'Require approval for flag changes';
export const WHO_CAN_APPROVE_LABEL = 'Who can approve';

export type ApproverRole = 'ADMIN' | 'DEVELOPER';

/** The roles a superuser can pick, as the API names them, with what each admits. */
export const APPROVER_ROLE_OPTIONS: readonly { value: ApproverRole; label: string }[] = [
  { value: 'ADMIN', label: 'Admins and superusers' },
  { value: 'DEVELOPER', label: 'Developers, admins and superusers' },
];

export const SAVE_TEXT = 'Save';
export function saveSettingLabel(name: string): string {
  return `Save approval setting for ${name}`;
}
export function turnOnQuestion(name: string): string {
  return `Require approval for flag changes in ${name}?`;
}
export const TURN_ON_CONFIRM_TEXT =
  'A change to what it serves will then wait for an approver, and the API will refuse these:';
export const TURN_ON_CONFIRM_BUTTON = 'Require approval';
export const GO_BACK = 'Go back';
export const SAVED = 'Saved.';
export const SAVE_FAILED = 'Could not save the approval setting.';
export const ENVIRONMENTS_LOADING = 'Loading the environments…';
export const ENVIRONMENTS_LOAD_ERROR = 'Could not load the environments.';

/** One environment as stored. */
interface StoredPolicy {
  key: FlagEnvironment;
  name: string;
  requiresApproval: boolean;
  approverRole: ApproverRole;
}

interface Draft {
  requiresApproval: boolean;
  approverRole: ApproverRole;
}

type Said = { saved: boolean; text: string };

/** The environments in an answer of `GET /api/v1/environments`, or null when it is not that list. */
function readEnvironments(answer: unknown): StoredPolicy[] | null {
  if (!Array.isArray(answer)) return null;
  const found: StoredPolicy[] = [];
  for (const entry of answer) {
    if (!entry || typeof entry !== 'object') return null;
    const { key, name, requires_approval: requires, approver_role: role } = entry as Record<string, unknown>;
    if (!isFlagEnvironment(key) || typeof requires !== 'boolean' || (role !== 'ADMIN' && role !== 'DEVELOPER')) {
      return null;
    }
    found.push({ key, name: typeof name === 'string' ? name : key, requiresApproval: requires, approverRole: role });
  }
  return found;
}

/** What a save sends: only the fields the draft changes. */
function changesOf(stored: StoredPolicy, draft: Draft): EnvironmentPolicyChange {
  const change: EnvironmentPolicyChange = {};
  if (draft.requiresApproval !== stored.requiresApproval) change.requires_approval = draft.requiresApproval;
  if (draft.approverRole !== stored.approverRole) change.approver_role = draft.approverRole;
  return change;
}

const BUTTON =
  'px-3 py-1.5 rounded-md text-sm font-medium border transition-colors aria-disabled:opacity-50 aria-disabled:cursor-not-allowed focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600';
const PRIMARY = `${BUTTON} bg-blue-700 text-white border-blue-700 hover:bg-blue-800`;
const SECONDARY = `${BUTTON} bg-white text-slate-800 border-slate-400 hover:bg-slate-50`;

export function EnvironmentsAdminPage() {
  const uid = useId();
  const [stored, setStored] = useState<StoredPolicy[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [drafts, setDrafts] = useState<Partial<Record<FlagEnvironment, Draft>>>({});
  const [confirming, setConfirming] = useState<FlagEnvironment | null>(null);
  const [busy, setBusy] = useState<FlagEnvironment | null>(null);
  const [said, setSaid] = useState<Partial<Record<FlagEnvironment, Said>>>({});
  const saveButtons = useRef<Partial<Record<FlagEnvironment, HTMLButtonElement | null>>>({});
  // What the last read said, to tell a draft someone changed from one that
  // only shows what was stored.
  const lastRead = useRef<StoredPolicy[]>([]);

  /**
   * Read every environment's setting now. Each draft shows what is stored,
   * except one changed on the page and not yet saved; the drafts of *reset*
   * (the environment just saved, or refused) show what is stored whatever.
   */
  const load = useCallback(async (reset: readonly FlagEnvironment[]) => {
    let environments: StoredPolicy[] | null = null;
    try {
      environments = readEnvironments(await FeatureFlagsService.listEnvironments());
    } catch {
      environments = null;
    }
    if (environments === null) {
      setFailed(true);
      setStored(null);
      return;
    }
    const before = lastRead.current;
    lastRead.current = environments;
    setFailed(false);
    setStored(environments);
    setDrafts((previous) => {
      const next = { ...previous };
      for (const environment of environments ?? []) {
        const draft = next[environment.key];
        const old = before.find((entry) => entry.key === environment.key);
        const edited =
          draft !== undefined &&
          old !== undefined &&
          (draft.requiresApproval !== old.requiresApproval || draft.approverRole !== old.approverRole);
        if (reset.includes(environment.key) || !edited) {
          next[environment.key] = {
            requiresApproval: environment.requiresApproval,
            approverRole: environment.approverRole,
          };
        }
      }
      return next;
    });
  }, []);

  useEffect(() => {
    void load(FLAG_ENVIRONMENTS);
  }, [load]);

  const save = async (environment: StoredPolicy, change: EnvironmentPolicyChange) => {
    setBusy(environment.key);
    setSaid((previous) => ({ ...previous, [environment.key]: undefined }));
    let result: Said;
    try {
      await ApprovalRequestsService.setEnvironmentPolicy(environment.key, change);
      result = { saved: true, text: SAVED };
    } catch (err) {
      result = { saved: false, text: err instanceof Error && err.message ? err.message : SAVE_FAILED };
    }
    // Saved or refused, what the page shows next is what is stored.
    await load([environment.key]);
    setSaid((previous) => ({ ...previous, [environment.key]: result }));
    setBusy(null);
  };

  const onSave = (environment: StoredPolicy) => {
    if (busy) return;
    const draft = drafts[environment.key];
    if (!draft) return;
    const change = changesOf(environment, draft);
    if (Object.keys(change).length === 0) return;
    if (change.requires_approval === true) {
      setConfirming(environment.key);
      return;
    }
    void save(environment, change);
  };

  const setDraft = (key: FlagEnvironment, patch: Partial<Draft>) => {
    setDrafts((previous) => {
      const current = previous[key];
      return current ? { ...previous, [key]: { ...current, ...patch } } : previous;
    });
    setSaid((previous) => ({ ...previous, [key]: undefined }));
    // The question was about the setting as it was: changed, it is asked again.
    setConfirming((open) => (open === key ? null : open));
  };

  return (
    <AdminLayout title={ENVIRONMENTS_TITLE} currentPath="/admin/environments">
      <div data-testid="environments-page" className="flex flex-col gap-6 max-w-3xl">
        <p className="text-sm text-slate-700">{ENVIRONMENTS_INTRO}</p>
        {failed && (
          <p role="alert" data-testid="environments-load-error" className="text-sm text-red-700">
            {ENVIRONMENTS_LOAD_ERROR}
          </p>
        )}
        {!failed && stored === null && (
          <p role="status" data-testid="environments-loading" className="text-sm text-slate-700">
            {ENVIRONMENTS_LOADING}
          </p>
        )}
        {stored?.map((environment) => {
          const draft = drafts[environment.key];
          if (!draft) return null;
          const key = environment.key;
          const checkboxId = `${uid}-${key}-requires`;
          const roleId = `${uid}-${key}-role`;
          const confirmTextId = `${uid}-${key}-confirm-text`;
          const unchanged = Object.keys(changesOf(environment, draft)).length === 0;
          const willRequire = FLAG_ENVIRONMENTS.filter(
            (other) => other === key || stored.some((s) => s.key === other && s.requiresApproval),
          );
          const result = said[key];
          return (
            <fieldset
              key={key}
              data-testid={`environment-${key}`}
              className="rounded-lg border border-slate-300 bg-white p-4"
            >
              <legend className="px-1 text-base font-semibold text-slate-900">{environment.name}</legend>
              <div className="flex flex-col gap-3">
                <div className="flex items-center gap-2">
                  <input
                    id={checkboxId}
                    type="checkbox"
                    checked={draft.requiresApproval}
                    onChange={(event) => setDraft(key, { requiresApproval: event.target.checked })}
                    data-testid={`environment-requires-${key}`}
                    className="h-4 w-4 rounded border-slate-500 text-blue-700 focus-visible:ring-2 focus-visible:ring-blue-600"
                  />
                  <label htmlFor={checkboxId} className="text-sm text-slate-900">
                    {REQUIRE_APPROVAL_LABEL}
                  </label>
                </div>
                <div className="flex flex-col gap-1">
                  <label htmlFor={roleId} className="text-sm font-medium text-slate-900">
                    {WHO_CAN_APPROVE_LABEL}
                  </label>
                  <select
                    id={roleId}
                    value={draft.approverRole}
                    onChange={(event) => setDraft(key, { approverRole: event.target.value as ApproverRole })}
                    data-testid={`environment-role-${key}`}
                    className="w-full max-w-sm rounded-md border border-slate-500 bg-white px-2 py-1.5 text-sm text-slate-900 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
                  >
                    {APPROVER_ROLE_OPTIONS.map((option) => (
                      <option key={option.value} value={option.value}>
                        {option.label}
                      </option>
                    ))}
                  </select>
                </div>
                <div className="flex flex-wrap items-center gap-3">
                  <button
                    type="button"
                    ref={(element) => {
                      saveButtons.current[key] = element;
                    }}
                    aria-label={saveSettingLabel(environment.name)}
                    aria-disabled={unchanged || busy !== null ? true : undefined}
                    onClick={() => onSave(environment)}
                    data-testid={`environment-save-${key}`}
                    className={PRIMARY}
                  >
                    {SAVE_TEXT}
                  </button>
                  <p role="status" data-testid={`environment-saved-${key}`} className="text-sm text-slate-700">
                    {result?.saved ? result.text : ''}
                  </p>
                </div>
                {result && !result.saved && (
                  <p role="alert" data-testid={`environment-error-${key}`} className="text-sm text-red-700">
                    {result.text}
                  </p>
                )}
                {confirming === key && (
                  <InlineConfirm
                    label={turnOnQuestion(environment.name)}
                    describedBy={confirmTextId}
                    onCancel={() => setConfirming(null)}
                    busy={busy !== null}
                    returnFocus={() => saveButtons.current[key] ?? null}
                    tone="warning"
                    className="rounded-lg border p-3"
                    testId={`environment-confirm-${key}`}
                  >
                    <p className="text-sm font-semibold text-amber-950">{turnOnQuestion(environment.name)}</p>
                    <div id={confirmTextId} className="text-sm text-amber-950">
                      <p>{TURN_ON_CONFIRM_TEXT}</p>
                      <ul className="mt-2 list-disc pl-5 space-y-1" data-testid={`environment-confirm-refused-${key}`}>
                        <li>{flagLevelRefusalText(willRequire)}</li>
                        {willRequire.includes('production') && <li>{ROLLOUT_REFUSED}</li>}
                      </ul>
                    </div>
                    <div className="mt-3 flex flex-wrap gap-2">
                      <button
                        type="button"
                        data-autofocus
                        onClick={() => setConfirming(null)}
                        className={SECONDARY}
                        data-testid={`environment-confirm-back-${key}`}
                      >
                        {GO_BACK}
                      </button>
                      <button
                        type="button"
                        aria-disabled={busy !== null ? true : undefined}
                        onClick={() => {
                          if (busy) return;
                          const change = changesOf(environment, draft);
                          // Focus goes back to Save before the question closes.
                          saveButtons.current[key]?.focus();
                          setConfirming(null);
                          void save(environment, change);
                        }}
                        className={PRIMARY}
                        data-testid={`environment-confirm-yes-${key}`}
                      >
                        {TURN_ON_CONFIRM_BUTTON}
                      </button>
                    </div>
                  </InlineConfirm>
                )}
              </div>
            </fieldset>
          );
        })}
      </div>
    </AdminLayout>
  );
}

export default withAdminGuard(EnvironmentsAdminPage);
