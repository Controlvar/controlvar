import React, { Fragment, useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import Link from 'next/link';
import { isApiError } from '@/services/api';
import {
  FeatureFlagsService,
  FlagEnvironmentSettings,
  FlagPrerequisite,
} from '@/services/featureFlags';
import { FlagEnvironment, NonProductionEnvironment, inEnvironmentUrl } from '@/utils/flagEnvironments';
import { flagValueType, isValueFlagType, valuesEqual } from '@/utils/flagValues';
import {
  ADD_PREREQUISITE,
  AT_MOST_TEN,
  CHANGE_IN_PRODUCTION,
  CHOOSE_A_FLAG,
  CHOOSE_A_FLAG_FIRST,
  LOAD_FAILED,
  MAX_PREREQUISITES,
  NOT_SAVED,
  NOT_SHOWN_OLDER_API,
  NO_PREREQUISITES,
  PREREQUISITES_HEADING,
  PREREQUISITES_INTRO,
  PREREQUISITES_SAVED,
  PREREQUISITE_OF,
  Requirement,
  RequiredFlag,
  SAVE_PREREQUISITES,
  entryOf,
  flagSelectLabel,
  heldOffReason,
  heldOffText,
  isRouteMissing,
  placeRefusals,
  removeLabel,
  requirementOf,
  requirementOptions,
  requirementSelectLabel,
  requirementText,
  sameList,
  saveFailureText,
} from '@/utils/flagPrerequisites';

/**
 * A flag's Prerequisites section (#2014): the flags it requires, read with
 * `GET /api/v1/feature-flags/{id}/prerequisites` once per flag load, and
 * changed only in Production, by a user who may change the flag, with a
 * Save of its own that sends the whole list in one `PUT` of that route. The
 * page's own Save never sends it and never clears it.
 *
 * Every view says which prerequisite holds the flag off for every user in
 * the environment shown: off there, not configured there, or archived. The
 * flag list (every page of it) is read only when there is a prerequisite or
 * a flag that requires this one, or on the first Add; outside Production one
 * `feature-flag-settings` read gives the prerequisites' state there.
 *
 * Keys, names and the API's sentences render as text; a link goes only to a
 * flag's page, by the id the flag list returned.
 */
export interface FlagPrerequisitesSectionProps {
  /** The flag on the page. */
  flagId: string;
  /** The environment on screen. */
  environment: FlagEnvironment;
  /** The environment a link to another flag keeps (`?env=`), or null outside a switcher. */
  linkEnvironment: FlagEnvironment | null;
  /** Production, and a user who may change the flag, outside a read-only demo. */
  canEdit: boolean;
  /** Outside Production, to a user who could change them there. */
  changeInProduction: boolean;
  /**
   * While any environment requires approval (#2013), the API's refusal of a
   * change to a flag's prerequisites: Add, Remove and Save then do nothing and
   * show it as their reason. Null otherwise.
   */
  approvalRefusal?: string | null;
}

type Load =
  | { state: 'loading' }
  | { state: 'old-api' }
  | { state: 'failed' }
  | { state: 'loaded'; stored: FlagPrerequisite[]; requiredBy: string[] };

/** A row of the editor. `stored` is its requirement as read, while its key is the one read. */
interface Row {
  uid: number;
  key: string;
  requirement: Requirement;
  stored?: Requirement;
}

interface RowError {
  field: 'key' | 'value';
  message: string;
}

export function FlagPrerequisitesSection({
  flagId,
  environment,
  linkEnvironment,
  canEdit,
  changeInProduction,
  approvalRefusal = null,
}: FlagPrerequisitesSectionProps) {
  const base = useId();
  const refused = approvalRefusal !== null;
  const approvalReasonId = `${base}-approval-reason`;
  const headingId = `${base}-heading`;
  const limitId = `${base}-limit`;
  const notSavedId = `${base}-not-saved`;
  const flagSelectId = (uid: number) => `${base}-${uid}-flag`;
  const requirementSelectId = (uid: number) => `${base}-${uid}-requires`;
  const rowErrorId = (uid: number) => `${base}-${uid}-error`;

  const [load, setLoad] = useState<Load>({ state: 'loading' });
  const [flags, setFlags] = useState<RequiredFlag[] | null>(null);
  const [settings, setSettings] = useState<Record<string, FlagEnvironmentSettings> | null>(null);
  const [rows, setRows] = useState<Row[]>([]);
  const [adding, setAdding] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [rowErrors, setRowErrors] = useState<Record<number, RowError[]>>({});
  const [focusId, setFocusId] = useState<{ id: string } | null>(null);
  const addButton = useRef<HTMLButtonElement>(null);
  const nextUid = useRef(0);
  const mounted = useRef(true);
  // Set at once by a press: `saving` and `adding` only change on the next render.
  const saveLock = useRef(false);
  const addLock = useRef(false);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const rowsOf = useCallback(
    (stored: FlagPrerequisite[]): Row[] =>
      stored.map((entry) => {
        nextUid.current += 1;
        const requirement = requirementOf(entry);
        return { uid: nextUid.current, key: entry.key, requirement, stored: requirement };
      }),
    [],
  );

  // The list, then (when there is anything to name) the flags and their state here.
  useEffect(() => {
    let cancelled = false;
    const read = async () => {
      let stored: FlagPrerequisite[];
      let requiredBy: string[];
      try {
        const answer = await FeatureFlagsService.getPrerequisites(flagId);
        stored = answer.prerequisites ?? [];
        requiredBy = answer.required_by ?? [];
      } catch (err) {
        if (!cancelled) setLoad({ state: isRouteMissing(err) ? 'old-api' : 'failed' });
        return;
      }
      if (cancelled) return;
      if (stored.length === 0 && requiredBy.length === 0) {
        setRows([]);
        setLoad({ state: 'loaded', stored, requiredBy });
        return;
      }
      try {
        const all = await FeatureFlagsService.listAll();
        let here: Record<string, FlagEnvironmentSettings> | null = null;
        if (environment !== 'production' && stored.length > 0) {
          const keys = new Set(stored.map((entry) => entry.key));
          const ids = all.filter((flag) => keys.has(flag.key)).map((flag) => flag.id);
          here = ids.length > 0
            ? await FeatureFlagsService.listEnvironmentSettings(environment as NonProductionEnvironment, ids)
            : {};
        }
        if (cancelled) return;
        setFlags(all);
        setSettings(here);
        setRows(rowsOf(stored));
        setLoad({ state: 'loaded', stored, requiredBy });
      } catch {
        if (!cancelled) setLoad({ state: 'failed' });
      }
    };
    void read();
    return () => {
      cancelled = true;
    };
  }, [flagId, environment, rowsOf]);

  useEffect(() => {
    if (!focusId) return;
    if (focusId.id === 'add') addButton.current?.focus();
    else document.getElementById(focusId.id)?.focus();
  }, [focusId]);

  const flagsByKey = useMemo(() => new Map((flags ?? []).map((flag) => [flag.key, flag])), [flags]);
  const flagChoices = useMemo(
    () =>
      [...(flags ?? [])].sort((a, b) => {
        const byName = a.name.localeCompare(b.name, undefined, { sensitivity: 'base' });
        return byName !== 0 ? byName : a.key < b.key ? -1 : a.key > b.key ? 1 : 0;
      }),
    [flags],
  );

  const sending = rows.map((row) => entryOf(row.key, row.requirement));
  const dirty = load.state === 'loaded' && !sameList(sending, load.stored);
  const atLimit = rows.length >= MAX_PREREQUISITES;

  /** A change to the rows: any "saved" goes, and the row's own refusal with it. */
  const changeRows = (next: Row[], uid?: number) => {
    setRows(next);
    setSaved(false);
    if (uid !== undefined && rowErrors[uid]) {
      const rest = { ...rowErrors };
      delete rest[uid];
      setRowErrors(rest);
    }
  };

  const add = async () => {
    if (!canEdit || refused || load.state !== 'loaded' || saving || adding || atLimit || addLock.current) return;
    if (flags === null) {
      addLock.current = true;
      setAdding(true);
      try {
        const all = await FeatureFlagsService.listAll();
        if (!mounted.current) return;
        setFlags(all);
      } catch {
        if (mounted.current) setLoad({ state: 'failed' });
        return;
      } finally {
        addLock.current = false;
        if (mounted.current) setAdding(false);
      }
    }
    nextUid.current += 1;
    const uid = nextUid.current;
    setRows((current) => [...current, { uid, key: '', requirement: { on: true } }]);
    setSaved(false);
    setFocusId({ id: flagSelectId(uid) });
  };

  const remove = (index: number) => {
    if (saving || refused) return;
    const gone = rows[index];
    const after = rows[index + 1];
    changeRows(
      rows.filter((_, i) => i !== index),
      gone?.uid,
    );
    setFocusId({ id: after ? flagSelectId(after.uid) : 'add' });
  };

  const save = async () => {
    if (!canEdit || refused || load.state !== 'loaded' || !dirty || saving || saveLock.current) return;
    setSaved(false);
    setSaveError(null);
    const missing = rows.filter((row) => !row.key);
    if (missing.length > 0) {
      const errors: Record<number, RowError[]> = {};
      for (const row of missing) errors[row.uid] = [{ field: 'key', message: CHOOSE_A_FLAG_FIRST }];
      setRowErrors(errors);
      setFocusId({ id: flagSelectId(missing[0].uid) });
      return;
    }
    setRowErrors({});
    const sent = rows;
    saveLock.current = true;
    setSaving(true);
    try {
      const answer = await FeatureFlagsService.setPrerequisites(
        flagId,
        sent.map((row) => entryOf(row.key, row.requirement)),
      );
      if (!mounted.current) return;
      const stored = answer.prerequisites ?? [];
      setRows(rowsOf(stored));
      setLoad({ state: 'loaded', stored, requiredBy: answer.required_by ?? [] });
      setSaved(true);
    } catch (err) {
      if (!mounted.current) return;
      const placed = isApiError(err) && err.status === 422 ? placeRefusals(err.detail) : null;
      const placedRows = placed ? Object.keys(placed.rows).map(Number) : [];
      if (placed && (placedRows.length > 0 || placed.other.length > 0)) {
        const errors: Record<number, RowError[]> = {};
        let first: string | null = null;
        for (const index of placedRows.sort((a, b) => a - b)) {
          const row = sent[index];
          if (!row) {
            placed.other.push(...placed.rows[index].map((e) => e.message));
            continue;
          }
          errors[row.uid] = placed.rows[index];
          if (first === null) {
            const onValue = placed.rows[index][0].field === 'value' && showsRequirement(row);
            first = onValue ? requirementSelectId(row.uid) : flagSelectId(row.uid);
          }
        }
        setRowErrors(errors);
        if (placed.other.length > 0) setSaveError(placed.other.join(' '));
        if (first) setFocusId({ id: first });
      } else {
        setSaveError(saveFailureText(err));
      }
    } finally {
      saveLock.current = false;
      if (mounted.current) setSaving(false);
    }
  };

  /** A string, number or json flag's row (or one whose stored requirement is a value) asks what it requires. */
  function showsRequirement(row: Row): boolean {
    if (!row.key) return false;
    const required = flagsByKey.get(row.key);
    return (required !== undefined && isValueFlagType(flagValueType(required))) || !row.requirement.on;
  }

  /** A flag's key, linking to its page (by the id the list returned) in the same environment. */
  function flagLink(flagKey: string) {
    const target = flagsByKey.get(flagKey);
    if (!target) return <span className="font-mono">{flagKey}</span>;
    return (
      <Link
        href={inEnvironmentUrl(`/feature-flags/${encodeURIComponent(target.id)}`, linkEnvironment)}
        className="font-mono text-blue-700 underline hover:text-blue-800"
      >
        {flagKey}
      </Link>
    );
  }

  let body: React.ReactNode;
  if (load.state === 'loading') {
    body = (
      <p className="text-sm text-slate-600" data-testid="flag-prerequisites-loading">
        Loading…
      </p>
    );
  } else if (load.state === 'old-api') {
    body = (
      <p className="text-sm text-slate-700" data-testid="flag-prerequisites-old-api">
        {NOT_SHOWN_OLDER_API}
      </p>
    );
  } else if (load.state === 'failed') {
    body = (
      <p className="text-sm text-slate-700" data-testid="flag-prerequisites-load-error">
        {LOAD_FAILED}
      </p>
    );
  } else {
    const heldOff: { key: string; text: string }[] = [];
    for (const entry of load.stored) {
      const required = flagsByKey.get(entry.key);
      if (!required) continue;
      const reason = heldOffReason(required, environment, settings?.[required.id]);
      if (reason) heldOff.push({ key: entry.key, text: heldOffText(reason, entry.key, environment) });
    }
    body = (
      <>
        {heldOff.length > 0 && (
          <ul className="space-y-1" data-testid="flag-prerequisites-held-off">
            {heldOff.map((line) => (
              <li
                key={line.key}
                className="text-sm font-medium text-amber-900 [overflow-wrap:anywhere]"
                data-testid="flag-prerequisite-held-off"
              >
                {line.text}
              </li>
            ))}
          </ul>
        )}
        <p className="text-sm text-slate-600" data-testid="flag-prerequisites-intro">
          {PREREQUISITES_INTRO}
        </p>
        {canEdit ? (
          <>
            {rows.length === 0 && (
              <p className="text-sm text-slate-700" data-testid="flag-prerequisites-empty">
                {NO_PREREQUISITES}
              </p>
            )}
            {rows.length > 0 && (
              <ul className="space-y-3" data-testid="flag-prerequisites-rows">
                {rows.map((row, index) => {
                  const position = index + 1;
                  const errors = rowErrors[row.uid] ?? [];
                  const asks = showsRequirement(row);
                  const options = asks ? requirementOptions(flagsByKey.get(row.key), row.stored) : [];
                  const chosen =
                    options.find((option) =>
                      option.requirement.on
                        ? row.requirement.on
                        : !row.requirement.on && valuesEqual(option.requirement.value, row.requirement.value),
                    ) ?? options[0];
                  const keyInvalid = errors.some((e) => e.field === 'key' || !asks);
                  const valueInvalid = asks && errors.some((e) => e.field === 'value');
                  const describedBy = errors.length > 0 ? rowErrorId(row.uid) : undefined;
                  return (
                    <li
                      key={row.uid}
                      className="rounded-md border border-slate-200 p-3 space-y-2"
                      data-testid="flag-prerequisite-row"
                    >
                      {row.key && (
                        <p className="text-sm text-slate-800 [overflow-wrap:anywhere]" data-testid="flag-prerequisite-row-text">
                          {flagLink(row.key)} {requirementText(entryOf(row.key, row.requirement))}
                        </p>
                      )}
                      <div className="flex flex-col gap-2 sm:flex-row sm:items-end">
                        <div className="flex-1 min-w-0">
                          <label htmlFor={flagSelectId(row.uid)} className="block text-sm font-medium text-slate-700">
                            {flagSelectLabel(position)}
                          </label>
                          <select
                            id={flagSelectId(row.uid)}
                            value={row.key}
                            onChange={(e) => {
                              if (saving) return;
                              const key = e.target.value;
                              changeRows(
                                rows.map((r) => (r.uid === row.uid ? { uid: r.uid, key, requirement: { on: true } } : r)),
                                row.uid,
                              );
                            }}
                            aria-invalid={keyInvalid ? true : undefined}
                            aria-describedby={keyInvalid ? describedBy : undefined}
                            className="mt-1 w-full min-w-0 rounded-md border border-slate-300 bg-white px-2 py-1.5 text-sm text-slate-800"
                            data-testid="flag-prerequisite-flag"
                          >
                            <option value="">{CHOOSE_A_FLAG}</option>
                            {flagChoices.map((choice) => (
                              <option key={choice.id} value={choice.key} disabled={choice.id === flagId}>
                                {`${choice.name} (${choice.key})`}
                              </option>
                            ))}
                            {row.key && !flagsByKey.has(row.key) && <option value={row.key}>{row.key}</option>}
                          </select>
                        </div>
                        {asks && (
                          <div className="flex-1 min-w-0">
                            <label
                              htmlFor={requirementSelectId(row.uid)}
                              className="block text-sm font-medium text-slate-700"
                            >
                              {requirementSelectLabel(position)}
                            </label>
                            <select
                              id={requirementSelectId(row.uid)}
                              value={chosen?.id ?? 'on'}
                              onChange={(e) => {
                                if (saving) return;
                                const picked = options.find((option) => option.id === e.target.value);
                                if (!picked) return;
                                changeRows(
                                  rows.map((r) => (r.uid === row.uid ? { ...r, requirement: picked.requirement } : r)),
                                  row.uid,
                                );
                              }}
                              aria-invalid={valueInvalid ? true : undefined}
                              aria-describedby={valueInvalid ? describedBy : undefined}
                              className="mt-1 w-full min-w-0 rounded-md border border-slate-300 bg-white px-2 py-1.5 text-sm text-slate-800"
                              data-testid="flag-prerequisite-requirement"
                            >
                              {options.map((option) => (
                                <option key={option.id} value={option.id}>
                                  {option.label}
                                </option>
                              ))}
                            </select>
                          </div>
                        )}
                        <button
                          type="button"
                          onClick={() => remove(index)}
                          aria-label={removeLabel(row.key, position)}
                          aria-disabled={saving || refused ? true : undefined}
                          aria-describedby={refused ? approvalReasonId : undefined}
                          className="self-start sm:self-auto px-3 py-1.5 rounded-md text-sm font-medium text-slate-700 border border-slate-300 bg-white hover:bg-slate-50 aria-disabled:opacity-50 aria-disabled:cursor-not-allowed"
                          data-testid="flag-prerequisite-remove"
                        >
                          Remove
                        </button>
                      </div>
                      {errors.length > 0 && (
                        <p id={rowErrorId(row.uid)} className="text-sm text-red-700" data-testid="flag-prerequisite-error">
                          {errors.map((e) => e.message).join(' ')}
                        </p>
                      )}
                    </li>
                  );
                })}
              </ul>
            )}
            <div className="flex flex-wrap items-center gap-3">
              <button
                ref={addButton}
                type="button"
                onClick={() => void add()}
                aria-disabled={atLimit || adding || saving || refused ? true : undefined}
                aria-describedby={refused ? approvalReasonId : atLimit ? limitId : undefined}
                className="px-3 py-1.5 rounded-md text-sm font-medium text-blue-700 border border-blue-300 bg-white hover:bg-blue-50 aria-disabled:opacity-50 aria-disabled:cursor-not-allowed"
                data-testid="flag-prerequisites-add"
              >
                {ADD_PREREQUISITE}
              </button>
              {atLimit && (
                <p id={limitId} className="text-sm text-slate-700" data-testid="flag-prerequisites-limit">
                  {AT_MOST_TEN}
                </p>
              )}
            </div>
            {saveError && (
              <p
                role="alert"
                className="rounded-lg bg-red-50 border border-red-200 p-3 text-sm text-red-700 [overflow-wrap:anywhere]"
                data-testid="flag-prerequisites-error"
              >
                {saveError}
              </p>
            )}
            {saved && (
              <p
                role="status"
                className="rounded-lg bg-green-50 border border-green-200 p-3 text-sm text-green-800"
                data-testid="flag-prerequisites-saved"
              >
                {PREREQUISITES_SAVED}
              </p>
            )}
            <div className="flex flex-wrap items-center justify-end gap-3">
              {dirty && (
                <span id={notSavedId} className="text-sm font-medium text-amber-900" data-testid="flag-prerequisites-not-saved">
                  {NOT_SAVED}
                </span>
              )}
              <button
                type="button"
                onClick={() => void save()}
                aria-disabled={!dirty || saving || refused ? true : undefined}
                aria-describedby={refused ? approvalReasonId : dirty ? notSavedId : undefined}
                className="px-4 py-2 rounded-lg bg-blue-600 text-white text-sm font-medium hover:bg-blue-700 aria-disabled:opacity-50 aria-disabled:cursor-not-allowed"
                data-testid="flag-prerequisites-save"
              >
                {saving ? 'Saving...' : SAVE_PREREQUISITES}
              </button>
            </div>
            {refused && (
              <p id={approvalReasonId} className="text-sm text-slate-700" data-testid="flag-prerequisites-approval-reason">
                {approvalRefusal}
              </p>
            )}
          </>
        ) : (
          <>
            {load.stored.length === 0 ? (
              <p className="text-sm text-slate-700" data-testid="flag-prerequisites-empty">
                {NO_PREREQUISITES}
              </p>
            ) : (
              <ul className="space-y-1" data-testid="flag-prerequisites-list">
                {load.stored.map((entry) => (
                  <li key={entry.key} className="text-sm text-slate-800 [overflow-wrap:anywhere]" data-testid="flag-prerequisite">
                    {flagLink(entry.key)} {requirementText(entry)}
                  </li>
                ))}
              </ul>
            )}
            {changeInProduction && (
              <p className="text-sm text-slate-700" data-testid="flag-prerequisites-production-only">
                {CHANGE_IN_PRODUCTION}
              </p>
            )}
          </>
        )}
        {load.requiredBy.length > 0 && (
          <p className="text-sm text-slate-700 [overflow-wrap:anywhere]" data-testid="flag-prerequisite-of">
            {PREREQUISITE_OF}{' '}
            {load.requiredBy.map((key, i) => (
              <Fragment key={key}>
                {i > 0 && ', '}
                {flagLink(key)}
              </Fragment>
            ))}
          </p>
        )}
      </>
    );
  }

  return (
    <section
      className="bg-white rounded-lg border border-slate-200 p-6 space-y-4"
      aria-labelledby={headingId}
      data-testid="flag-prerequisites-section"
    >
      <h2 id={headingId} className="text-base font-semibold text-slate-800">
        {PREREQUISITES_HEADING}
      </h2>
      {body}
    </section>
  );
}
