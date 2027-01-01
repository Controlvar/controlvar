import React, { useEffect, useRef, useState } from 'react';
import {
  AdminUser,
  AdminUserPatch,
  AdminUserUpdate,
  ApiKey,
  UserRole,
  USER_ROLE_LABELS,
  userRoleLabel,
} from '@/types/admin';
import { isApiError } from '@/services/api';
import { PASSWORD_RULES } from '@/services/password';
import { demoRefusalMessage } from '@/utils/demoMode';
import { RequiresModule } from '@/contexts/ModulesContext';
import { MODULES } from '@/services/modules';
import { Dialog } from '@/components/ui/Dialog';
import { keyState } from '@/components/admin/api-keys/ApiKeyTable';
import { parseApiTimestamp } from '@/utils/apiTimestamp';

export interface EditUserCloseOptions {
  /** The list is out of date (the user was not found, or part of an edit was saved); reload it. */
  reload?: boolean;
}

interface EditUserModalProps {
  isOpen: boolean;
  user: AdminUser | null;
  /** The signed-in user's id. Their own row cannot change its role or be deactivated. */
  currentUserId?: string | null;
  /**
   * How this deployment signs in: the signed-in user's `auth_provider`
   * (`'local'` or `'cognito'`). The superuser flag and a new password are
   * offered only with `'local'`; with `'cognito'` the flag is shown
   * read-only, because Cognito groups set it again on the user's next request.
   */
  authProvider?: string | null;
  onClose: (options?: EditUserCloseOptions) => void;
  /**
   * Save `changes` (only the role and active status that differ from `user`).
   * Resolve on success; reject with the request's error and the modal shows
   * it. `changes` is empty when only the account details changed: those were
   * saved through `onUpdate` first, nothing more is to be sent, and the edit
   * is done.
   */
  onSave: (userId: string, changes: AdminUserPatch) => Promise<void>;
  /**
   * Save the account details (#2279): `PUT /api/v1/admin/users/{id}` with
   * `body`, which carries the username and email every time and otherwise
   * only what changed. Resolve with the saved account; reject with the
   * request's error, which the modal shows at its field where it can. Called
   * before `onSave`. Without it the dialog edits only the role and active
   * status.
   */
  onUpdate?: (userId: string, body: AdminUserUpdate) => Promise<AdminUser>;
  /**
   * Turn off the user's two-step sign-in (#1812). Resolve on success; reject
   * with the request's error and the modal shows it. Without it the dialog
   * offers no reset.
   */
  onResetTwoFactor?: (userId: string) => Promise<void>;
  /**
   * Every user's active API keys (#657), asked for when Active is cleared on
   * someone else's account. The route has no owner filter, so the dialog keeps
   * the rows whose `user_id` is this user's. Without it the dialog shows only
   * the general warning.
   */
  listUserKeys?: (userId: string) => Promise<ApiKey[]>;
}

/** What the dialog knows of the user's active API keys while Active is cleared. */
type KeysState =
  | { kind: 'idle' }
  | { kind: 'loading' }
  | { kind: 'ok'; keys: ApiKey[] }
  | { kind: 'error'; message: string; busy: boolean };

const ROLES: UserRole[] = ['ADMIN', 'DEVELOPER', 'ANALYST', 'VIEWER'];

export const SELF_EDIT_NOTE =
  "You can't change your own role or deactivate yourself. Ask another administrator.";
export const DEACTIVATE_WARNING =
  "This user won't be able to sign in. Requests with a token they already hold are refused, " +
  'and API keys they created stop working — including keys your applications use.';
export const DEACTIVATE_KEYS_ADVICE =
  'To keep an application running, cancel, switch it to a key created by an account that is staying, ' +
  'then deactivate this user. Reactivating this user makes these keys work again, unless they ' +
  'have expired.';
export const KEYS_LOADING = 'Checking which API keys this user has…';
export const KEYS_NONE = 'This user has no active API keys.';
export const FORBIDDEN_MESSAGE =
  "You don't have permission to change users. Only a superuser can do this. If you were one a " +
  'moment ago, your access may have changed: sign in again to check.';
export const NOT_FOUND_MESSAGE =
  'This user no longer exists. Close this dialog to refresh the list.';

/** Your own row: someone else resets your two-step sign-in (the API answers 400). */
export const TWO_FACTOR_RESET_SELF_NOTE = 'Ask another administrator to reset yours.';
/** The reset route under a provider other than local. */
export const TWO_FACTOR_NOT_LOCAL_MESSAGE =
  'This server does not manage sign-in, so two-step sign-in cannot be reset here.';

// The account details and the superuser flag (#2279). Every refusal of the
// PUT is one of these fixed sentences, shown at its field; the server's own
// text is never shown for them.
export const SUPERUSER_HELP = 'Opens the admin area, whatever the role.';
export const SUPERUSER_FROM_COGNITO = 'Superuser access comes from Cognito groups.';
export const SUPERUSER_REMOVE_NOTE = 'They lose access to the admin area when you save.';
export const PASSWORDS_IN_COGNITO = 'Passwords are kept in Cognito.';
export const OWN_PASSWORD_NOTE = 'Change your own password on the Change password page, under More.';
export const PASSWORD_HELP = `${PASSWORD_RULES} Saving it signs them out of every session.`;
export const PASSWORD_MISMATCH = 'The new password and its confirmation do not match.';
export const PASSWORD_REFUSED = `The new password does not meet the rules. ${PASSWORD_RULES}`;
export const USERNAME_REFUSED = 'Enter a username of 3 to 50 characters.';
export const USERNAME_TAKEN = 'Another account already has this username.';
export const EMAIL_MISSING = 'Enter an email address.';
export const EMAIL_REFUSED = 'This email address is not accepted. Enter a valid one to save these changes.';
export const EMAIL_TAKEN = 'Another account already uses this email address.';
export const NAME_REFUSED = 'This name is not accepted. Use at most 100 characters.';
/** Starts the error line when the account details were saved and the role or Active change was not. */
export const DETAILS_SAVED = 'The account details were saved.';
/** Shown while a save is in flight, when Escape and Cancel do nothing. */
export const SAVING_NOTE = 'Saving. A save cannot be cancelled once it is sent.';

/** What turning the superuser flag on asks before it takes effect. */
export function superuserQuestion(name: string): string {
  return `Make ${name} a superuser? A superuser opens every admin page, changes any account and can erase data.`;
}

/**
 * What a reset does, said before it is confirmed. Deliberately says that the
 * session stays: a reset is not a way to sign someone out. The dialog does
 * not know which roles the server requires it for, so it names both cases.
 */
export function twoFactorResetWarning(name: string): string {
  return (
    `${name} will sign in with their password alone until they set two-step sign-in up again, ` +
    'or, if their role requires it, set it up at their next sign-in. ' +
    'Their current session stays valid until it expires.'
  );
}

export function twoFactorResetDone(name: string): string {
  return `Two-step sign-in is off for ${name}.`;
}

/** What the modal shows when a reset fails. */
export function resetErrorMessage(err: unknown): string {
  if (isApiError(err) && err.status === 404) {
    return err.detail === 'User not found' ? NOT_FOUND_MESSAGE : TWO_FACTOR_NOT_LOCAL_MESSAGE;
  }
  return editErrorMessage(err);
}

/**
 * What the modal shows when a save fails. 400 and 409 carry the API's own
 * sentence (the self-change and Cognito refusals); 403 and 404 get copy that
 * says what to do; 422, 5xx and an unreachable API use the message `apiFetch`
 * already built for them.
 */
export function editErrorMessage(err: unknown): string {
  if (isApiError(err)) {
    const demo = demoRefusalMessage(err);
    if (demo) return demo;
    if (err.status === 403) return FORBIDDEN_MESSAGE;
    if (err.status === 404) return NOT_FOUND_MESSAGE;
    if (err.status === 422) return `Couldn't save: ${err.message}`;
    return err.message;
  }
  return (err as Error)?.message || "Couldn't save the changes.";
}

/** The fields of the account details form that a refusal can belong to. */
export type DetailField = 'full_name' | 'username' | 'email' | 'password';
/** A sentence per field, plus `confirm` for the password's confirmation. */
export type DetailErrors = Partial<Record<DetailField | 'confirm', string>>;

const REFUSED_AT: Record<DetailField, string> = {
  full_name: NAME_REFUSED,
  username: USERNAME_REFUSED,
  email: EMAIL_REFUSED,
  password: PASSWORD_REFUSED,
};

// The 409 details of the PUT route (EMAIL_TAKEN_DETAIL and
// USERNAME_TAKEN_DETAIL in backend/app/api/v1/endpoints/users.py).
const DETAIL_EMAIL_TAKEN = 'Email already registered';
const DETAIL_USERNAME_TAKEN = 'Username already registered';

/**
 * Where a refused `PUT` belongs: one sentence per field, or `null` when it
 * belongs to the dialog's own error line. Reads the two 409 details and the
 * fields a 422 names (`loc: ["body", <field>]`); a 422 that names anything
 * else is the dialog's.
 */
export function detailErrors(err: unknown): DetailErrors | null {
  if (!isApiError(err)) return null;
  if (err.status === 409 && err.detail === DETAIL_EMAIL_TAKEN) return { email: EMAIL_TAKEN };
  if (err.status === 409 && err.detail === DETAIL_USERNAME_TAKEN) return { username: USERNAME_TAKEN };
  if (err.status !== 422 || !Array.isArray(err.detail) || err.detail.length === 0) return null;
  const found: DetailErrors = {};
  for (const item of err.detail) {
    const loc = item && typeof item === 'object' ? (item as { loc?: unknown }).loc : undefined;
    if (!Array.isArray(loc) || loc.length !== 2 || loc[0] !== 'body') return null;
    const field = loc[1];
    if (typeof field !== 'string' || !Object.prototype.hasOwnProperty.call(REFUSED_AT, field)) return null;
    found[field as DetailField] = REFUSED_AT[field as DetailField];
  }
  return found;
}

/** The line above the list of keys that stop working, and the sentence read out when it settles. */
function keysSummary(state: KeysState): string {
  switch (state.kind) {
    case 'loading':
      return KEYS_LOADING;
    case 'ok':
      if (state.keys.length === 0) return KEYS_NONE;
      return state.keys.length === 1
        ? 'The API key that stops working:'
        : `The ${state.keys.length} API keys that stop working:`;
    case 'error':
      return `Couldn't list this user's API keys: ${state.message}`;
    default:
      return '';
  }
}

/** `last used 11/19/2026, 3:04:05 PM`, or `never used`. */
function keyLastUsed(key: ApiKey): string {
  if (!key.last_used_at) return 'never used';
  const when = parseApiTimestamp(key.last_used_at);
  return `last used ${Number.isNaN(when.getTime()) ? key.last_used_at : when.toLocaleString()}`;
}

const INPUT_CLASS =
  'w-full px-3 py-2 border rounded-md text-sm focus:outline-none focus:ring-2 focus:ring-blue-500';

interface TextFieldProps {
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
  testId: string;
  type?: 'text' | 'email' | 'password';
  /** Never the browser's saved sign-in: `off`, or `new-password` for a password. */
  autoComplete: 'off' | 'new-password';
  maxLength?: number;
  help?: string;
  error?: string;
  inputRef?: React.Ref<HTMLInputElement>;
}

/** A labelled input with its help and its error, both linked by `aria-describedby`. */
function TextField({
  id,
  label,
  value,
  onChange,
  testId,
  type = 'text',
  autoComplete,
  maxLength,
  help,
  error,
  inputRef,
}: TextFieldProps) {
  const helpId = `${id}-help`;
  const errorId = `${id}-error`;
  const describedBy = [help ? helpId : null, error ? errorId : null].filter(Boolean).join(' ');
  return (
    <div className="mb-3">
      <label htmlFor={id} className="block text-sm font-medium text-slate-700 mb-1">
        {label}
      </label>
      <input
        id={id}
        ref={inputRef}
        data-testid={testId}
        type={type}
        value={value}
        autoComplete={autoComplete}
        spellCheck={false}
        maxLength={maxLength}
        aria-invalid={error ? true : undefined}
        aria-describedby={describedBy || undefined}
        onChange={(e) => onChange(e.target.value)}
        className={`${INPUT_CLASS} ${error ? 'border-red-600' : 'border-slate-300'}`}
      />
      {help && (
        <p id={helpId} className="mt-1 text-xs text-slate-600">
          {help}
        </p>
      )}
      {error && (
        <p id={errorId} data-testid={`${testId}-error`} className="mt-1 text-sm text-red-700">
          {error}
        </p>
      )}
    </div>
  );
}

/**
 * Focus, the Tab trap, Escape, giving focus back and making the page inert are
 * the shared Dialog's (#369). Focus opens on Role, or on Cancel on the
 * signed-in user's own row, where Role and Active are disabled.
 *
 * With `onUpdate` the dialog also edits the account details (#2279): name,
 * username and email for every account; the superuser flag and a new password
 * for another account under local sign-in. Save sends those with `PUT` first,
 * then the role and active status with `PATCH` (`onSave`), each only when
 * something in it changed. The superuser flag is never sent under Cognito.
 * While a save is in flight, Escape and Cancel do nothing: closing then would
 * leave the PATCH unsent after the PUT had saved.
 */
export function EditUserModal({
  isOpen,
  user,
  currentUserId,
  authProvider,
  onClose,
  onSave,
  onUpdate,
  onResetTwoFactor,
  listUserKeys,
}: EditUserModalProps) {
  const [role, setRole] = useState<UserRole | null>(null);
  const [isActive, setIsActive] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notFound, setNotFound] = useState(false);
  // Two-step sign-in reset (#1812): offered, asked to confirm, or done.
  const [reset, setReset] = useState<'offered' | 'confirming' | 'resetting' | 'done'>('offered');
  // The account details (#2279). `saved` is the account as the last PUT of this
  // opening returned it, so a retry after a failed PATCH sends only the PATCH.
  const [saved, setSaved] = useState<AdminUser | null>(null);
  const [fullName, setFullName] = useState('');
  const [username, setUsername] = useState('');
  const [email, setEmail] = useState('');
  const [superuser, setSuperuser] = useState(false);
  const [askSuperuser, setAskSuperuser] = useState(false);
  const [password, setPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [fieldErrors, setFieldErrors] = useState<DetailErrors>({});
  const roleRef = useRef<HTMLSelectElement>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);
  const keepRef = useRef<HTMLButtonElement>(null);
  const resetDoneRef = useRef<HTMLParagraphElement>(null);
  const superuserRef = useRef<HTMLInputElement>(null);
  const superuserKeepRef = useRef<HTMLButtonElement>(null);
  const nameRef = useRef<HTMLInputElement>(null);
  const usernameRef = useRef<HTMLInputElement>(null);
  const emailRef = useRef<HTMLInputElement>(null);
  const passwordRef = useRef<HTMLInputElement>(null);
  const confirmRef = useRef<HTMLInputElement>(null);
  // The user's active API keys (#657). Kept while the dialog stays open: a
  // success is not asked for twice, a failure is asked for again.
  const [keys, setKeys] = useState<KeysState>({ kind: 'idle' });
  const summaryRef = useRef<HTMLParagraphElement>(null);
  // Counts openings, so an answer that settles after the dialog was closed and
  // opened again is not shown in the new one.
  const openingRef = useRef(0);
  const focusSummaryRef = useRef(false);

  const isSelf = !!user && !!currentUserId && user.id === currentUserId;

  // Reset the form whenever a (different) user is opened.
  useEffect(() => {
    if (user && isOpen) {
      setRole(user.role);
      setIsActive(user.is_active);
      setSaving(false);
      setError(null);
      setNotFound(false);
      setReset('offered');
      setSaved(null);
      setFullName(user.full_name ?? '');
      setUsername(user.username);
      setEmail(user.email ?? '');
      setSuperuser(user.is_superuser === true);
      setAskSuperuser(false);
      setPassword('');
      setConfirmPassword('');
      setFieldErrors({});
      openingRef.current += 1;
      focusSummaryRef.current = false;
      setKeys({ kind: 'idle' });
    }
  }, [user, isOpen]);

  useEffect(() => {
    if (reset === 'confirming') keepRef.current?.focus();
    if (reset === 'done') resetDoneRef.current?.focus();
  }, [reset]);

  useEffect(() => {
    if (askSuperuser) superuserKeepRef.current?.focus();
  }, [askSuperuser]);

  // After "Try again" succeeds, focus moves to the line that now says what was found.
  useEffect(() => {
    if (keys.kind === 'ok' && focusSummaryRef.current) {
      focusSummaryRef.current = false;
      summaryRef.current?.focus();
    }
  }, [keys]);

  if (!isOpen || !user) return null;

  // The account as last saved in this opening, or as the list had it.
  const current = saved && saved.id === user.id ? saved : user;

  const changes: AdminUserPatch = {};
  if (role !== null && role !== current.role) changes.role = role;
  if (isActive !== current.is_active) changes.is_active = isActive;

  const editsDetails = !!onUpdate;
  const local = authProvider === 'local';
  const cognito = authProvider === 'cognito';
  // Your own superuser flag and password are not changed here: the API
  // refuses both for your own account.
  const offersSuperuser = editsDetails && local && !isSelf;
  const offersPassword = editsDetails && local && !isSelf;

  const name = fullName.trim();
  const login = username.trim();
  const address = email.trim();
  const details: Partial<AdminUserUpdate> = {};
  if (editsDetails) {
    if (name !== (current.full_name ?? '')) details.full_name = name === '' ? null : name;
    if (login !== current.username) details.username = login;
    if (address !== (current.email ?? '')) details.email = address;
    if (offersSuperuser && superuser !== (current.is_superuser === true)) details.is_superuser = superuser;
    if (offersPassword && password !== '') details.password = password;
  }
  const sendsDetails = Object.keys(details).length > 0;
  const passwordTyped = offersPassword && (password !== '' || confirmPassword !== '');
  const hasChanges = Object.keys(changes).length > 0 || sendsDetails || passwordTyped;
  const showDeactivateWarning = current.is_active && !isActive;
  const removesSuperuser = offersSuperuser && current.is_superuser === true && !superuser;
  const displayName = current.email ?? current.username;
  // Only for an account that has it on, and only where the page can reset it.
  const showTwoFactor = !!onResetTwoFactor && (current.totp_enabled === true || reset === 'done');

  // After a reset, or once the account details are saved, the list's copy of
  // the user is out of date: reload it on the way out.
  const close = () => {
    setPassword('');
    setConfirmPassword('');
    onClose(notFound || reset === 'done' || saved !== null ? { reload: true } : undefined);
  };

  const clearFieldError = (field: keyof DetailErrors) =>
    setFieldErrors((errors) => (errors[field] ? { ...errors, [field]: undefined } : errors));

  /** Focus the first field with an error, in the order the form shows them. */
  const focusFirstError = (errors: DetailErrors) => {
    const order: Array<[keyof DetailErrors, React.RefObject<HTMLInputElement | null>]> = [
      ['full_name', nameRef],
      ['username', usernameRef],
      ['email', emailRef],
      ['password', passwordRef],
      ['confirm', confirmRef],
    ];
    const first = order.find(([field]) => errors[field]);
    first?.[1].current?.focus();
  };

  /** What is refused before anything is sent. */
  const checkDetails = (): DetailErrors => {
    const found: DetailErrors = {};
    if (sendsDetails) {
      if (login.length < 3 || login.length > 50) found.username = USERNAME_REFUSED;
      if (address === '') found.email = EMAIL_MISSING;
    }
    if (passwordTyped && password !== confirmPassword) found.confirm = PASSWORD_MISMATCH;
    return found;
  };

  const handleReset = async () => {
    if (!onResetTwoFactor || reset === 'resetting') return;
    setReset('resetting');
    setError(null);
    try {
      await onResetTwoFactor(user.id);
      setReset('done');
    } catch (err) {
      setReset('confirming');
      setError(resetErrorMessage(err));
      if (isApiError(err) && err.status === 404 && err.detail === 'User not found') setNotFound(true);
    }
  };

  // Asks for the keys. Nothing the administrator does waits for it: Save is not
  // blocked while it runs (an emergency deactivation must not queue behind it).
  const requestKeys = async (retry: boolean) => {
    if (!listUserKeys) return;
    const opening = openingRef.current;
    const userId = user.id;
    if (retry) setKeys((s) => (s.kind === 'error' ? { ...s, busy: true } : s));
    else setKeys({ kind: 'loading' });
    try {
      const rows = await listUserKeys(userId);
      if (opening !== openingRef.current) return;
      focusSummaryRef.current = retry;
      setKeys({
        kind: 'ok',
        keys: rows.filter((k) => k.user_id === userId && keyState(k) === 'active'),
      });
    } catch (err) {
      if (opening !== openingRef.current) return;
      setKeys({
        kind: 'error',
        message: (err as Error)?.message || 'the request failed.',
        busy: false,
      });
    }
  };

  const handleActiveChange = () => {
    const next = !isActive;
    setIsActive(next);
    // Clearing Active on an active account: find out which keys that stops. A
    // success is kept for this opening; a failure, or nothing yet, is asked for.
    if (!next && current.is_active && listUserKeys && !isSelf) {
      if (keys.kind === 'idle' || (keys.kind === 'error' && !keys.busy)) void requestKeys(false);
    }
  };

  // Turning the flag on asks first; turning it off, or back on to what is
  // stored, does not.
  const handleSuperuserChange = () => {
    if (superuser) {
      setSuperuser(false);
      setAskSuperuser(false);
    } else if (current.is_superuser === true) {
      setSuperuser(true);
    } else {
      setAskSuperuser(true);
    }
  };

  const answerSuperuser = (make: boolean) => {
    if (make) setSuperuser(true);
    setAskSuperuser(false);
    superuserRef.current?.focus();
  };

  const handleSave = async () => {
    if (!hasChanges || saving || askSuperuser) return;
    const refused = checkDetails();
    if (Object.keys(refused).length > 0) {
      setError(null);
      setFieldErrors(refused);
      focusFirstError(refused);
      return;
    }
    // An answer that settles after the dialog was closed and opened again
    // belongs to the old opening and is not shown in the new one.
    const opening = openingRef.current;
    setSaving(true);
    setError(null);
    setFieldErrors({});
    let detailsSaved = false;
    if (sendsDetails && onUpdate) {
      try {
        const answer = await onUpdate(user.id, { ...details, username: login, email: address });
        if (opening !== openingRef.current) return;
        setSaved(answer);
        setFullName(answer.full_name ?? '');
        setUsername(answer.username);
        setEmail(answer.email ?? '');
        setSuperuser(answer.is_superuser === true);
        setPassword('');
        setConfirmPassword('');
        detailsSaved = true;
      } catch (err) {
        if (opening !== openingRef.current) return;
        const atFields = detailErrors(err);
        if (atFields) {
          setFieldErrors(atFields);
          focusFirstError(atFields);
        } else {
          setError(editErrorMessage(err));
        }
        if (isApiError(err) && err.status === 404) setNotFound(true);
        setSaving(false);
        return;
      }
    }
    try {
      await onSave(user.id, changes);
    } catch (err) {
      if (opening !== openingRef.current) return;
      const message = editErrorMessage(err);
      setError(detailsSaved ? `${DETAILS_SAVED} For the role and Active: ${message}` : message);
      if (isApiError(err) && err.status === 404) setNotFound(true);
    } finally {
      if (opening === openingRef.current) setSaving(false);
    }
  };

  const roleDescribedBy = isSelf ? 'edit-role-help edit-self-note' : 'edit-role-help';
  const passwordNote = offersPassword
    ? null
    : editsDetails && cognito
      ? PASSWORDS_IN_COGNITO
      : editsDetails && local && isSelf
        ? OWN_PASSWORD_NOTE
        : null;

  return (
    <Dialog
      open
      onClose={close}
      busy={saving}
      title="Edit user"
      testId="edit-user-modal"
      initialFocusRef={isSelf ? cancelRef : roleRef}
    >
      <p className="text-sm text-slate-600 mb-4">
        <span className="font-medium text-slate-800">{current.username}</span>
        {' · '}
        {current.email ?? <span className="italic">No email</span>}
      </p>

      {/* Role */}
      <div className="mb-4">
        <label htmlFor="edit-role" className="block text-sm font-medium text-slate-700 mb-1">
          Role
        </label>
        <select
          id="edit-role"
          ref={roleRef}
          data-testid="edit-role-select"
          value={role ?? ''}
          disabled={isSelf}
          aria-describedby={roleDescribedBy}
          onChange={(e) => setRole(e.target.value as UserRole)}
          className="w-full px-3 py-2 border border-slate-300 rounded-md text-sm focus:outline-none focus:ring-2 focus:ring-blue-500 disabled:bg-slate-100 disabled:text-slate-500"
        >
          {role === null && (
            <option value="" disabled>
              No role set: choose one
            </option>
          )}
          {/* Without its own entry the select would show the first role as the user's. */}
          {role !== null && !ROLES.includes(role) && (
            <option value={role} disabled>
              {userRoleLabel(role)}
            </option>
          )}
          {ROLES.map((r) => (
            <option key={r} value={r}>
              {USER_ROLE_LABELS[r]}
            </option>
          ))}
        </select>
        <div id="edit-role-help" data-testid="edit-role-help" className="mt-1 text-xs text-slate-600">
          <p>Opening this admin area needs superuser access, shown in the Superuser column.</p>
          <RequiresModule name={MODULES.RBAC}>
            <p data-testid="edit-role-help-custom">
              Custom roles and direct permission grants (full profile) add to the role set here.
              Assign them through the RBAC API.
            </p>
          </RequiresModule>
          <RequiresModule name={MODULES.SSO}>
            <p data-testid="edit-role-help-sso">
              If this user signs in with SSO and one of their groups is mapped to a role, that
              sign-in replaces the role set here.
            </p>
          </RequiresModule>
        </div>
      </div>

      {/* Active toggle */}
      <div className="mb-4">
        <div className="flex items-center gap-3">
          <input
            id="edit-active"
            data-testid="edit-active-toggle"
            type="checkbox"
            checked={isActive}
            disabled={isSelf}
            aria-describedby={
              isSelf ? 'edit-self-note' : showDeactivateWarning ? 'edit-deactivate-warning' : undefined
            }
            onChange={handleActiveChange}
            className="h-4 w-4 text-blue-600 border-slate-300 rounded focus:ring-blue-500"
          />
          <label htmlFor="edit-active" className="text-sm font-medium text-slate-700">
            Active
          </label>
        </div>

        {isSelf && (
          <p id="edit-self-note" data-testid="edit-self-note" className="mt-2 text-sm text-slate-600">
            {SELF_EDIT_NOTE}
          </p>
        )}

        {/* Read out once, when the request settles; mounted empty with the dialog. */}
        {listUserKeys && !isSelf && (
          <div role="status" className="sr-only" data-testid="deactivate-keys-status">
            {showDeactivateWarning && (keys.kind === 'ok' || keys.kind === 'error')
              ? keysSummary(keys).replace(/:$/, '.')
              : ''}
          </div>
        )}

        {showDeactivateWarning && (
          <div
            data-testid="deactivate-warning"
            className="mt-2 p-3 bg-amber-50 border border-amber-200 rounded-md text-sm text-amber-800"
          >
            <p id="edit-deactivate-warning">{DEACTIVATE_WARNING}</p>
            {listUserKeys && keys.kind !== 'idle' && (
              <div data-testid="deactivate-keys" className="mt-2">
                <p
                  id="edit-deactivate-keys-summary"
                  ref={summaryRef}
                  tabIndex={-1}
                  data-testid="deactivate-keys-summary"
                  className="font-medium text-amber-900 focus:outline-none"
                >
                  {keysSummary(keys)}
                </p>
                {keys.kind === 'error' && (
                  <button
                    type="button"
                    data-testid="deactivate-keys-retry"
                    aria-disabled={keys.busy}
                    onClick={() => {
                      if (!keys.busy) void requestKeys(true);
                    }}
                    className="mt-2 px-3 py-1.5 text-sm font-medium text-amber-900 bg-white border border-amber-200 rounded-md hover:bg-amber-50"
                  >
                    {keys.busy ? 'Checking…' : 'Try again'}
                  </button>
                )}
                {keys.kind === 'ok' && keys.keys.length > 0 && (
                  <>
                    <ul
                      aria-labelledby="edit-deactivate-keys-summary"
                      data-testid="deactivate-keys-list"
                      className="mt-1 list-disc pl-5"
                    >
                      {keys.keys.map((k) => (
                        <li key={k.id} data-testid="deactivate-key">
                          <span className="font-medium break-words">{k.name}</span>
                          {' · '}
                          <span className="font-mono text-xs">
                            {k.scopes.length > 0 ? k.scopes.join(', ') : 'no scopes'}
                          </span>
                          {' · '}
                          <span>{keyLastUsed(k)}</span>
                        </li>
                      ))}
                    </ul>
                    <p className="mt-2" data-testid="deactivate-keys-advice">
                      {DEACTIVATE_KEYS_ADVICE}
                    </p>
                  </>
                )}
              </div>
            )}
          </div>
        )}
      </div>

      {/* Superuser (#2279): a control under local sign-in, read-only under Cognito. */}
      {offersSuperuser && (
        <div className="mb-4">
          <div className="flex items-center gap-3">
            <input
              id="edit-superuser"
              ref={superuserRef}
              data-testid="edit-superuser-toggle"
              type="checkbox"
              checked={superuser}
              aria-describedby={
                removesSuperuser ? 'edit-superuser-help edit-superuser-remove-note' : 'edit-superuser-help'
              }
              onChange={handleSuperuserChange}
              className="h-4 w-4 text-blue-600 border-slate-300 rounded focus:ring-blue-500"
            />
            <label htmlFor="edit-superuser" className="text-sm font-medium text-slate-700">
              Superuser
            </label>
          </div>
          <p id="edit-superuser-help" className="mt-1 text-xs text-slate-600">
            {SUPERUSER_HELP}
          </p>
          {askSuperuser && (
            <div
              className="mt-2 p-3 bg-amber-50 border border-amber-200 rounded-md"
              data-testid="edit-superuser-confirm"
            >
              <p id="edit-superuser-question" className="text-sm text-amber-900">
                {superuserQuestion(displayName)}
              </p>
              <div className="mt-3 flex justify-end gap-3">
                <button
                  type="button"
                  ref={superuserKeepRef}
                  data-testid="edit-superuser-keep"
                  onClick={() => answerSuperuser(false)}
                  aria-describedby="edit-superuser-question"
                  className="px-3 py-1.5 text-sm font-medium text-slate-700 bg-white border border-slate-300 rounded-md hover:bg-slate-50"
                >
                  Keep as is
                </button>
                <button
                  type="button"
                  data-testid="edit-superuser-make"
                  onClick={() => answerSuperuser(true)}
                  aria-describedby="edit-superuser-question"
                  className="px-3 py-1.5 text-sm font-medium text-white bg-blue-600 rounded-md hover:bg-blue-700"
                >
                  Make superuser
                </button>
              </div>
            </div>
          )}
          {removesSuperuser && (
            <p
              id="edit-superuser-remove-note"
              data-testid="edit-superuser-remove-note"
              className="mt-2 text-sm text-amber-800"
            >
              {SUPERUSER_REMOVE_NOTE}
            </p>
          )}
        </div>
      )}
      {editsDetails && cognito && (
        <div className="mb-4" data-testid="edit-superuser-readonly">
          <p className="text-sm font-medium text-slate-700">Superuser</p>
          <p className="mt-1 text-sm text-slate-600">
            {current.is_superuser === true ? 'Yes.' : 'No.'} {SUPERUSER_FROM_COGNITO}
          </p>
        </div>
      )}

      {/* The account details (#2279). */}
      {editsDetails && (
        <fieldset className="mb-4 border-t border-slate-200 pt-4" data-testid="user-edit-form">
          <legend className="sr-only">Account details</legend>
          <p aria-hidden="true" className="text-sm font-medium text-slate-700 mb-2">
            Account details
          </p>
          <TextField
            id="edit-full-name"
            label="Name"
            testId="edit-full-name-input"
            value={fullName}
            onChange={(value) => {
              setFullName(value);
              clearFieldError('full_name');
            }}
            autoComplete="off"
            maxLength={100}
            error={fieldErrors.full_name}
            inputRef={nameRef}
          />
          <TextField
            id="edit-username"
            label="Username"
            testId="edit-username-input"
            value={username}
            onChange={(value) => {
              setUsername(value);
              clearFieldError('username');
            }}
            autoComplete="off"
            maxLength={50}
            error={fieldErrors.username}
            inputRef={usernameRef}
          />
          <TextField
            id="edit-email"
            label="Email"
            type="email"
            testId="edit-email-input"
            value={email}
            onChange={(value) => {
              setEmail(value);
              clearFieldError('email');
            }}
            autoComplete="off"
            maxLength={100}
            error={fieldErrors.email}
            inputRef={emailRef}
          />
        </fieldset>
      )}

      {/* A new password (#2279): another account, local sign-in only. */}
      {offersPassword && (
        <fieldset className="mb-4 border-t border-slate-200 pt-4" data-testid="edit-password">
          <legend className="sr-only">Set a new password</legend>
          <p aria-hidden="true" className="text-sm font-medium text-slate-700 mb-2">
            Set a new password
          </p>
          <TextField
            id="edit-password"
            label="New password"
            type="password"
            testId="edit-password-input"
            value={password}
            onChange={(value) => {
              setPassword(value);
              clearFieldError('password');
              clearFieldError('confirm');
            }}
            autoComplete="new-password"
            help={PASSWORD_HELP}
            error={fieldErrors.password}
            inputRef={passwordRef}
          />
          <TextField
            id="edit-password-confirm"
            label="Confirm new password"
            type="password"
            testId="edit-password-confirm-input"
            value={confirmPassword}
            onChange={(value) => {
              setConfirmPassword(value);
              clearFieldError('confirm');
            }}
            autoComplete="new-password"
            error={fieldErrors.confirm}
            inputRef={confirmRef}
          />
        </fieldset>
      )}
      {passwordNote && (
        <div className="mb-4 border-t border-slate-200 pt-4" data-testid="edit-password-note">
          <p className="text-sm font-medium text-slate-700">Password</p>
          <p className="mt-1 text-sm text-slate-600">{passwordNote}</p>
        </div>
      )}

      {/* Two-step sign-in (#1812): shown only while the account has it on. */}
      {showTwoFactor && (
        <div className="mb-4 border-t border-slate-200 pt-4" data-testid="edit-two-factor">
          <p className="text-sm font-medium text-slate-700">Two-step sign-in</p>
          {reset === 'done' ? (
            <p
              ref={resetDoneRef}
              tabIndex={-1}
              role="status"
              data-testid="edit-two-factor-reset-done"
              className="mt-2 text-sm text-green-800 focus:outline-none"
            >
              {twoFactorResetDone(displayName)}
            </p>
          ) : isSelf ? (
            <p data-testid="edit-two-factor-self-note" className="mt-2 text-sm text-slate-600">
              On. {TWO_FACTOR_RESET_SELF_NOTE}
            </p>
          ) : reset === 'offered' ? (
            <div className="mt-2 flex items-center justify-between gap-3">
              <p className="text-sm text-slate-600">On.</p>
              <button
                type="button"
                data-testid="edit-two-factor-reset"
                onClick={() => {
                  setError(null);
                  setReset('confirming');
                }}
                className="px-3 py-1.5 text-sm font-medium text-red-700 bg-white border border-red-300 rounded-md hover:bg-red-50"
              >
                Reset two-step sign-in
              </button>
            </div>
          ) : (
            <div className="mt-2 p-3 bg-amber-50 border border-amber-200 rounded-md" data-testid="edit-two-factor-confirm">
              <p id="edit-two-factor-warning" className="text-sm text-amber-900">
                {twoFactorResetWarning(displayName)}
              </p>
              <div className="mt-3 flex justify-end gap-3">
                <button
                  type="button"
                  ref={keepRef}
                  data-testid="edit-two-factor-keep"
                  onClick={() => {
                    setError(null);
                    setReset('offered');
                  }}
                  disabled={reset === 'resetting'}
                  aria-describedby="edit-two-factor-warning"
                  className="px-3 py-1.5 text-sm font-medium text-slate-700 bg-white border border-slate-300 rounded-md hover:bg-slate-50 disabled:opacity-60"
                >
                  Keep it
                </button>
                <button
                  type="button"
                  data-testid="edit-two-factor-reset-confirm"
                  onClick={() => void handleReset()}
                  disabled={reset === 'resetting'}
                  aria-busy={reset === 'resetting'}
                  aria-describedby="edit-two-factor-warning"
                  className="px-3 py-1.5 text-sm font-medium text-white bg-red-600 rounded-md hover:bg-red-700 disabled:opacity-60"
                >
                  {reset === 'resetting' ? 'Resetting…' : 'Reset two-step sign-in'}
                </button>
              </div>
            </div>
          )}
        </div>
      )}

      {error && (
        <div
          role="alert"
          data-testid="edit-error-message"
          className="mb-4 p-3 bg-red-50 border border-red-200 rounded-md text-sm text-red-700"
        >
          {error}
        </div>
      )}

      {/* Mounted empty with the dialog, so the line is read out when a save starts. */}
      <p role="status" data-testid="edit-saving-note" className="text-sm text-slate-600">
        {saving ? SAVING_NOTE : ''}
      </p>

      {/* Actions */}
      <div className="flex justify-end gap-3 mt-6">
        <button
          type="button"
          ref={cancelRef}
          data-testid="edit-cancel-button"
          onClick={close}
          disabled={saving}
          className="px-4 py-2 text-sm font-medium text-slate-700 bg-white border border-slate-300 rounded-md hover:bg-slate-50 disabled:opacity-50 disabled:cursor-not-allowed"
        >
          Cancel
        </button>
        <button
          type="button"
          data-testid="edit-save-button"
          onClick={handleSave}
          disabled={!hasChanges || saving || askSuperuser}
          aria-busy={saving}
          aria-describedby={
            showDeactivateWarning
              ? listUserKeys && keys.kind !== 'idle'
                ? 'edit-deactivate-warning edit-deactivate-keys-summary'
                : 'edit-deactivate-warning'
              : undefined
          }
          className="px-4 py-2 text-sm font-medium text-white bg-blue-600 rounded-md hover:bg-blue-700 disabled:opacity-50 disabled:cursor-not-allowed"
        >
          {saving ? 'Saving…' : 'Save changes'}
        </button>
      </div>
    </Dialog>
  );
}
