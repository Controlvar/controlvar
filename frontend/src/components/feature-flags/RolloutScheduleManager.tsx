import React, { useEffect, useId, useRef, useState } from 'react';
import { UNREACHABLE } from '@/components/experiments/ExperimentManageSection';
import { InlineConfirm } from '@/components/ui/InlineConfirm';
import { isApiError } from '@/services/api';
import { demoRefusalMessage } from '@/utils/demoMode';
import type { RolloutGuardrail, RolloutSchedule, RolloutStage } from '@/services/featureFlags';
import {
  DashboardTrigger,
  RolloutScheduleUpdateRequest,
  RolloutSchedulesService,
  RolloutStageCreateRequest,
  RolloutStageUpdateRequest,
} from '@/services/rolloutSchedules';
import { parseApiTimestamp } from '@/utils/apiTimestamp';
import { PAUSE_APPROVAL_NOTE } from '@/utils/flagApprovals';
import {
  checkRolloutGuardrails,
  GUARDRAILS_NEED_PAUSE,
  GUARDRAILS_NOT_ACCEPTED,
  METRIC_STAGE_FIRST,
  METRIC_STAGE_NEEDS_GUARDRAIL,
  REARM_CONFIRM,
  ROLLOUT_ACTED_LINES,
  ROLLOUT_GUARDRAILS_LEGEND,
  RolloutGuardrailDraft,
  rolloutGuardrailDraft,
  rolloutGuardrailLine,
  rolloutGuardrailRequest,
  SAVE_GUARDRAILS_NOTE,
  SCHEDULE_NOT_ACCEPTED,
  SCHEDULE_NOT_STARTED,
  waitsForLine,
} from '@/utils/guardrails';
import { GuardrailState } from '@/components/guardrails/GuardrailState';
import { addGuardrailId, guardrailInputId, RolloutGuardrailFields } from './RolloutGuardrailFields';

// ---------------------------------------------------------------------------
// Copy. Fixed sentences only: nothing the server sends in an error is shown.
// ---------------------------------------------------------------------------

export const ROLLOUT_ERROR_COPY: Record<number, string> & { fallback: string } = {
  400: 'The schedule has changed since the page loaded. Reload the page to see it.',
  403: "Changing this flag's rollout needs permission to change feature flags, which the ADMIN and DEVELOPER roles have.",
  404: 'This schedule no longer exists. Reload the page to see it.',
  409: "Something changed since the page loaded: a stage has started, or another schedule is now running this flag's rollout. Reload the page to see the rollout as it is now.",
  422: "The schedule was not accepted. Check each stage's name and target, and that targets never go down.",
  fallback: 'Could not change the rollout schedule. Try again.',
};

export const CREATED = 'Schedule created as a draft. Nothing changes for users until you activate it.';

export const FORM_HELP =
  "Each stage sets the flag's rollout percentage when it starts. Targets never go down. " +
  'Time-based stages start by themselves once their time has passed and the stages before them ' +
  'are complete; the scheduler checks every 15 minutes by default, and such a stage lasts at ' +
  'least 24 hours. Manual stages wait for you.';

export const START_HELP = 'Leave blank to start as soon as the stages before it are complete.';
/** The edit form's close button while a stage has unsaved changes ("Done" otherwise). */
export const DISCARD_AND_CLOSE = 'Discard unsaved changes and close';
export const TARGET_RANGE = 'Enter a whole number from 0 to 100.';
export const SCHEDULE_NAME_REQUIRED = 'Give the schedule a name.';

// The schedule's own settings (#442): copy, exact.
export const START_DATE_HELP =
  "Recorded with the schedule. Each time-based stage's own start date decides when that stage starts.";
export const END_DATE_HELP = 'After this date no stage starts or completes by itself, and the schedule stays active.';
export const MAX_HELP = 'No stage may target more than this. Default 100.';
export const MIN_DURATION_HELP =
  'Whole hours from 0 to 8760, measured from when each stage started. Leave it empty for no minimum.';
export const END_BEFORE_START = 'The end date must be after the start date.';
export const MIN_DURATION_RANGE = 'Enter a whole number of hours from 0 to 8760, or leave it empty.';
/** A refused change to the schedule's maximum (409): the only conflict `PUT /{id}` answers. */
export const MAX_BELOW_STAGE = "The maximum cannot be below a stage's target. Lower that stage's target first.";
export const SETTINGS_NOT_ACCEPTED =
  'The settings were not accepted. Check the dates, the maximum (0 to 100) and the minimum stage duration (0 to 8760).';

export const stageNameRequired = (n: number) => `Give stage ${n} a name.`;
export const targetBelowPrevious = (n: number, previous: number) =>
  `Stage ${n}'s target must be at least ${previous}%, stage ${n - 1}'s target.`;
export const targetAboveMaximum = (n: number, max: number) =>
  `Stage ${n}'s target must be at most ${max}%, the schedule's maximum.`;
export const timeAfterManualNote = (n: number) =>
  `Stage ${n} is time-based but follows a manual stage, so it starts only after you complete stage ${n - 1}.`;

export const TRIGGER_OPTIONS: Array<{ value: DashboardTrigger; label: string }> = [
  { value: 'manual', label: 'When you advance it (manual)' },
  { value: 'time_based', label: 'At a set time (time-based)' },
];

/**
 * The third option (#2218), offered from the second stage on and only once
 * the schedule has a guardrail: in the create form, one in the form; in Edit
 * stages, one saved (the API counts the stored ones).
 */
export const METRIC_TRIGGER_OPTION: { value: DashboardTrigger; label: string } = {
  value: 'metric_based',
  label: 'When its guardrails show no breach (metric-based)',
};

/** Under the stages: when the metric-based option is offered. */
export const METRIC_OPTION_HELP =
  'From the second stage on, a stage can also start when its guardrails show no breach (metric-based), ' +
  'once the schedule has a guardrail; in Edit stages, once its guardrails are saved.';

/** A refused create: the 422 names the guardrails too. */
export function createErrorCopy(err: unknown): string {
  if (isApiError(err) && !err.timedOut && err.status === 422) return SCHEDULE_NOT_ACCEPTED;
  return rolloutErrorCopy(err);
}

/** A refused Activate or Resume: the 422 is a metric-based stage's. */
export function activateErrorCopy(err: unknown): string {
  if (isApiError(err) && !err.timedOut && err.status === 422) return SCHEDULE_NOT_STARTED;
  return rolloutErrorCopy(err);
}

/** A refused Save guardrails, by status. */
export function guardrailsErrorCopy(err: unknown): string {
  if (isApiError(err) && !err.timedOut) {
    if (err.status === 400) return GUARDRAILS_NEED_PAUSE;
    if (err.status === 422) return GUARDRAILS_NOT_ACCEPTED;
  }
  return rolloutErrorCopy(err);
}

const TRIGGER_LABELS: Record<string, string> = {
  time_based: 'Time-based',
  metric_based: 'Metric-based',
  manual: 'Manual',
};

const STAGE_STATUS_COLORS: Record<string, string> = {
  pending: 'bg-slate-100 text-slate-600',
  in_progress: 'bg-blue-100 text-blue-800',
  completed: 'bg-green-100 text-green-800',
  failed: 'bg-red-100 text-red-800',
};

/**
 * The fixed sentence for a failed request, chosen by the answer's status only;
 * a time-out shows the dashboard's own time-out sentence (#1040).
 */
export function rolloutErrorCopy(err: unknown): string {
  if (!isApiError(err)) return ROLLOUT_ERROR_COPY.fallback;
  if (err.timedOut) return err.message;
  if (err.status === 0) return UNREACHABLE;
  const demo = demoRefusalMessage(err);
  if (demo) return demo;
  return ROLLOUT_ERROR_COPY[err.status] ?? ROLLOUT_ERROR_COPY.fallback;
}

/** The same, for a save of the schedule's own settings: its 409 and 422 have their own sentences. */
export function settingsErrorCopy(err: unknown): string {
  if (isApiError(err) && !err.timedOut) {
    if (err.status === 409) return MAX_BELOW_STAGE;
    if (err.status === 422) return SETTINGS_NOT_ACCEPTED;
  }
  return rolloutErrorCopy(err);
}

export function activateConfirm(schedule: Pick<RolloutSchedule, 'name'>): string {
  return `Activate “${schedule.name}”? Its stages then set this flag's rollout percentage.`;
}

export function cancelConfirm(schedule: Pick<RolloutSchedule, 'name'>, flagPercentage: number): string {
  return `Cancel “${schedule.name}”? No more stages start, the flag stays at ${flagPercentage}%, and it cannot be resumed.`;
}

export function pausedNote(flagPercentage: number): string {
  return (
    `Paused. No stage starts or completes until you resume it, and the flag stays at ${flagPercentage}%. ` +
    'A safety rollback pauses a schedule this way too, by safety monitoring, an alert hook or a guardrail: ' +
    "the Slack alert and the flag's audit entry say which and why. Find out before you resume."
  );
}

/** Pause's confirm, asked only while Production requires approval (#2013): a paused schedule cannot be resumed then. */
export function pauseConfirm(schedule: Pick<RolloutSchedule, 'name'>): string {
  return `Pause “${schedule.name}”? ${PAUSE_APPROVAL_NOTE}`;
}

/** When a metric-based stage moves: the scheduler's check of the schedule's guardrails. */
const ON_NO_BREACH = "at a check where the schedule's guardrails show no breach";

export function startConfirm(stage: Pick<RolloutStage, 'name' | 'target_percentage'>): string {
  return `Start “${stage.name}” now? The flag goes to ${stage.target_percentage}% of users.`;
}

export function completeConfirm(
  stage: Pick<RolloutStage, 'name'>,
  next: Pick<RolloutStage, 'name' | 'target_percentage' | 'trigger_type'> | null,
  flagPercentage: number,
): string {
  if (!next) {
    return `Complete “${stage.name}” now? This completes the schedule; the flag stays at ${flagPercentage}%.`;
  }
  if (next.trigger_type === 'metric_based') {
    return (
      `Complete “${stage.name}” now? “${next.name}” is metric-based: it starts ${ON_NO_BREACH}, ` +
      `and the flag stays at ${flagPercentage}% until then.`
    );
  }
  const whatever = next.trigger_type === 'time_based' ? `, whatever ${next.name}'s start time` : '';
  return (
    `Complete “${stage.name}” and start “${next.name}” now? ` +
    `The flag goes from ${flagPercentage}% to ${next.target_percentage}% at once${whatever}.`
  );
}

const RISES_OFF = 'After a rollback to 0% the flag stays off while its percentage rises.';

/**
 * What a resume does, as measured (PE 5): nothing at once; at the scheduler's
 * next check the stage the schedule is at moves on if it can. Time spent
 * paused counts towards a running stage's time, because the stage's clock is
 * not reset. A next stage sets the flag to its own target, which can be above
 * what a safety rollback set, and a rollback to 0% turned the flag off, which
 * no stage turns back on.
 */
export function resumeConfirm(schedule: RolloutSchedule): string {
  const head = `Resume “${schedule.name}”? Nothing changes at once.`;
  const { current, next } = stageSummary(schedule);
  const sets = (stage: RolloutStage) =>
    `sets the flag to ${stage.target_percentage}%, which can be above what a rollback set. ${RISES_OFF}`;
  if (current) {
    if (current.trigger_type === 'metric_based') {
      return `${head} “${current.name}” completes ${ON_NO_BREACH}.`;
    }
    if (current.trigger_type !== 'time_based') {
      return `${head} No stage starts by itself: “${current.name}” waits for you to complete it.`;
    }
    const due = `At the next check, if “${current.name}”'s time is up (time paused included)`;
    if (!next) return `${head} ${due}, the schedule completes.`;
    if (next.trigger_type === 'metric_based') {
      return `${head} ${due}, it completes, and “${next.name}” then starts ${ON_NO_BREACH}.`;
    }
    if (next.trigger_type !== 'time_based') {
      return `${head} ${due}, it completes, and “${next.name}” then waits for you to start it.`;
    }
    const startPassed = next.start_date ? ` and “${next.name}”'s start time has passed` : '';
    return `${head} ${due}${startPassed}, “${next.name}” starts and ${sets(next)}`;
  }
  if (!next) return head;
  if (next.trigger_type === 'metric_based') {
    return `${head} “${next.name}” starts ${ON_NO_BREACH}.`;
  }
  if (next.trigger_type !== 'time_based') {
    return `${head} No stage starts by itself: “${next.name}” waits for you to start it.`;
  }
  const when = next.start_date ? `, if “${next.name}”'s start time has passed` : '';
  return `${head} At the next check${when}, “${next.name}” starts and ${sets(next)}`;
}

// ---------------------------------------------------------------------------
// Pure helpers
// ---------------------------------------------------------------------------

/**
 * The schedule's stage in progress (`current`) and the one after it (`next`),
 * by `stage_order`. `next` is the first pending stage after the current one;
 * with no stage in progress it is the first pending stage, the one that starts
 * next. Either is null when there is none: no `next` on the last stage, and
 * neither once every stage is completed.
 */
export function stageSummary(schedule: RolloutSchedule): {
  current: RolloutStage | null;
  next: RolloutStage | null;
} {
  const stages = sortedStages(schedule);
  const currentIndex = stages.findIndex((s) => s.status === 'in_progress');
  const current = currentIndex >= 0 ? stages[currentIndex] : null;
  const next = stages.slice(currentIndex + 1).find((s) => s.status === 'pending') ?? null;
  return { current, next };
}

export function sortedStages(schedule: Pick<RolloutSchedule, 'stages'>): RolloutStage[] {
  return [...schedule.stages].sort((a, b) => a.stage_order - b.stage_order);
}

/**
 * The one stage a person may advance, and how (C8): on an ACTIVE schedule
 * only, the manual stage in progress ("complete", which starts the next
 * pending stage at once) or, with none in progress, the first pending stage
 * when it is manual ("start"). Never any other stage: the API advances any
 * pending manual stage, which would put two stages in progress.
 */
export function advanceTarget(
  schedule: RolloutSchedule,
): { kind: 'start' | 'complete'; stage: RolloutStage; next: RolloutStage | null } | null {
  if (schedule.status !== 'active') return null;
  const { current, next } = stageSummary(schedule);
  if (current) return current.trigger_type === 'manual' ? { kind: 'complete', stage: current, next } : null;
  if (next && next.trigger_type === 'manual') return { kind: 'start', stage: next, next: null };
  return null;
}

const pad = (n: number) => String(n).padStart(2, '0');
const LOCAL_INPUT = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2}))?$/;

/** A `datetime-local` value as the instant it names in the browser's zone, or null. */
export function localInputToDate(value: string): Date | null {
  const m = LOCAL_INPUT.exec(value);
  if (!m) return null;
  // The component constructor reads local time on the date itself, so an
  // offset that changes between now and then (daylight saving) is applied.
  const d = new Date(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], m[6] ? +m[6] : 0, 0);
  return Number.isNaN(d.getTime()) ? null : d;
}

/**
 * A `datetime-local` value as naive UTC, `YYYY-MM-DDTHH:MM:SS`, with no `Z` and
 * no offset. Stage dates are sent as naive UTC; the API takes a value with no
 * zone as UTC (`UTCDateTime`).
 */
export function localInputToNaiveUtc(value: string): string | null {
  const d = localInputToDate(value);
  return d ? d.toISOString().slice(0, 19) : null;
}

/** A stored API time as a `datetime-local` value in the browser's zone ('' if none). */
export function apiTimeToLocalInput(value: string | null | undefined): string {
  if (!value) return '';
  const d = parseApiTimestamp(value);
  if (Number.isNaN(d.getTime())) return '';
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

/** "Saved as Mon, Nov 2, 2026, 9:00 AM PST (17:00 UTC)." for a picker value. */
export function readBack(value: string): string | null {
  const d = localInputToDate(value);
  if (!d) return null;
  const local = new Intl.DateTimeFormat('en-US', {
    weekday: 'short',
    month: 'short',
    day: 'numeric',
    year: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
    timeZoneName: 'short',
  })
    .format(d)
    .replace(/\s/g, ' ');
  return `Saved as ${local} (${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())} UTC).`;
}

function browserZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
  } catch {
    return 'UTC';
  }
}

function formatDateTime(value: string | null | undefined): string {
  if (!value) return '—';
  const d = parseApiTimestamp(value);
  return Number.isNaN(d.getTime()) ? value : d.toLocaleString();
}

function humanize(value: string): string {
  return value.replace(/_/g, ' ').replace(/^\w/, (c) => c.toUpperCase());
}

/** One stage as the form holds it. */
export interface StageDraft {
  name: string;
  target: string;
  trigger: DashboardTrigger;
  /** A `datetime-local` value, or ''. */
  start: string;
}

export const EMPTY_STAGE: StageDraft = { name: '', target: '', trigger: 'manual', start: '' };

export interface StageProblem {
  /** 0-based position in the list. */
  index: number;
  field: 'name' | 'target';
  message: string;
}

function wholePercent(value: string): number | null {
  const t = value.trim();
  if (!/^\d{1,3}$/.test(t)) return null;
  const n = Number(t);
  return n <= 100 ? n : null;
}

/**
 * The whole stage list, as it would be after a change, checked the way the
 * API checks a new schedule and more: every stage named, every target a whole
 * number from 0 to 100, and no target below the one before it, in
 * `stage_order`. The API checks the order only on create, and by list
 * position, so the form runs this before every create, add and update. A
 * target above `max` (the schedule's `max_percentage`) is refused too.
 */
export function checkStages(stages: Array<{ name: string; target: string }>, max: number): StageProblem[] {
  const problems: StageProblem[] = [];
  let previous: number | null = null;
  stages.forEach((stage, index) => {
    const n = index + 1;
    if (stage.name.trim() === '') problems.push({ index, field: 'name', message: stageNameRequired(n) });
    const target = wholePercent(stage.target);
    if (target === null) {
      problems.push({ index, field: 'target', message: TARGET_RANGE });
    } else if (target > max) {
      problems.push({ index, field: 'target', message: targetAboveMaximum(n, max) });
    } else if (previous !== null && target < previous) {
      problems.push({ index, field: 'target', message: targetBelowPrevious(n, previous) });
    }
    previous = target ?? previous;
  });
  return problems;
}

/** The schedule's own settings as the form holds them (#442). The dates are UTC. */
export interface SettingsDraft {
  /** A `datetime-local` value read as UTC, or ''. */
  start: string;
  end: string;
  /** Whole percent, as typed. */
  max: string;
  /** Whole hours, as typed, or '' for none. */
  min: string;
}

export const DEFAULT_SETTINGS: SettingsDraft = { start: '', end: '', max: '100', min: '' };

const UTC_INPUT = /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2})(?::(\d{2}))?$/;

/** A `datetime-local` value, read as UTC, as `YYYY-MM-DDTHH:MM:SSZ`; null when it is not a time. */
export function utcInputToZ(value: string): string | null {
  const m = UTC_INPUT.exec(value);
  if (!m) return null;
  const text = `${m[1]}:${m[2] ?? '00'}Z`;
  return Number.isNaN(new Date(text).getTime()) ? null : text;
}

/** A stored API time as a `datetime-local` value in UTC ('' if none). */
export function apiTimeToUtcInput(value: string | null | undefined): string {
  if (!value) return '';
  const d = parseApiTimestamp(value);
  return Number.isNaN(d.getTime()) ? '' : d.toISOString().slice(0, 16);
}

function settingsFromSchedule(schedule: RolloutSchedule): SettingsDraft {
  return {
    start: apiTimeToUtcInput(schedule.start_date),
    end: apiTimeToUtcInput(schedule.end_date),
    max: String(schedule.max_percentage),
    min: schedule.min_stage_duration == null ? '' : String(schedule.min_stage_duration),
  };
}

export interface SettingsProblem {
  field: keyof SettingsDraft;
  message: string;
}

function wholeHours(value: string): number | null {
  const t = value.trim();
  if (!/^\d{1,4}$/.test(t)) return null;
  const n = Number(t);
  return n <= 8760 ? n : null;
}

/** What the API would refuse in the four settings, found before any request. */
export function checkSettings(draft: SettingsDraft): SettingsProblem[] {
  const problems: SettingsProblem[] = [];
  if (wholePercent(draft.max) === null) problems.push({ field: 'max', message: TARGET_RANGE });
  if (draft.min.trim() !== '' && wholeHours(draft.min) === null) {
    problems.push({ field: 'min', message: MIN_DURATION_RANGE });
  }
  const start = draft.start ? utcInputToZ(draft.start) : null;
  const end = draft.end ? utcInputToZ(draft.end) : null;
  if (start && end && new Date(end).getTime() <= new Date(start).getTime()) {
    problems.push({ field: 'end', message: END_BEFORE_START });
  }
  return problems;
}

const SETTINGS_FIELDS: Array<{
  key: keyof SettingsDraft;
  label: string;
  help: string;
  input: { type: 'datetime-local' } | { type: 'number'; min: number; max: number };
}> = [
  { key: 'start', label: 'Schedule start date (UTC)', help: START_DATE_HELP, input: { type: 'datetime-local' } },
  { key: 'end', label: 'Schedule end date (UTC)', help: END_DATE_HELP, input: { type: 'datetime-local' } },
  { key: 'max', label: 'Maximum percentage', help: MAX_HELP, input: { type: 'number', min: 0, max: 100 } },
  {
    key: 'min',
    label: 'Minimum stage duration (hours)',
    help: MIN_DURATION_HELP,
    input: { type: 'number', min: 0, max: 8760 },
  },
];

function draftFromStage(stage: RolloutStage): StageDraft {
  return {
    name: stage.name,
    target: String(stage.target_percentage),
    // Each trigger as stored: a metric-based stage edited by name keeps its trigger.
    trigger: stage.trigger_type,
    start: apiTimeToLocalInput(stage.start_date),
  };
}

/** The create body's stage: numbered from 1 in list order, a start only on a timed stage. */
export function stageToCreate(draft: StageDraft, stageOrder: number): RolloutStageCreateRequest {
  const body: RolloutStageCreateRequest = {
    name: draft.name.trim(),
    stage_order: stageOrder,
    target_percentage: Number(draft.target.trim()),
    trigger_type: draft.trigger,
  };
  const start = draft.trigger === 'time_based' && draft.start ? localInputToNaiveUtc(draft.start) : null;
  if (start) body.start_date = start;
  return body;
}

/** The update body: exactly the fields that changed. */
export function stageChanges(stored: RolloutStage, draft: StageDraft): RolloutStageUpdateRequest {
  const body: RolloutStageUpdateRequest = {};
  const name = draft.name.trim();
  if (name !== stored.name) body.name = name;
  const target = Number(draft.target.trim());
  if (target !== stored.target_percentage) body.target_percentage = target;
  const storedInput = apiTimeToLocalInput(stored.start_date);
  if (draft.trigger !== stored.trigger_type) {
    body.trigger_type = draft.trigger;
    // Only a time-based stage keeps a start time: manual and metric-based clear a stored one.
    if (draft.trigger !== 'time_based') {
      if (stored.start_date) body.start_date = null;
    } else if (draft.start !== storedInput) {
      body.start_date = draft.start ? localInputToNaiveUtc(draft.start) : null;
    }
  } else if (draft.trigger === 'time_based' && draft.start !== storedInput) {
    body.start_date = draft.start ? localInputToNaiveUtc(draft.start) : null;
  }
  return body;
}

/** A pending stage the dashboard can edit: manual, time-based or metric-based. */
function isEditable(stage: RolloutStage): boolean {
  return (
    stage.status === 'pending' &&
    (stage.trigger_type === 'manual' || stage.trigger_type === 'time_based' || stage.trigger_type === 'metric_based')
  );
}

/**
 * The refusal of a metric-based stage at `position` (1-based) before it is
 * sent, or null: the first stage cannot be one, and the schedule needs a
 * guardrail (`hasGuardrail`: in the form on create, saved on an edit).
 */
export function metricStageProblem(trigger: string, position: number, hasGuardrail: boolean): string | null {
  if (trigger !== 'metric_based') return null;
  if (position === 1) return METRIC_STAGE_FIRST;
  return hasGuardrail ? null : METRIC_STAGE_NEEDS_GUARDRAIL;
}

// ---------------------------------------------------------------------------
// The stage fields, shared by the create form and the edit form
// ---------------------------------------------------------------------------

interface StageFieldsProps {
  idPrefix: string;
  position: number;
  draft: StageDraft;
  invalid: { name?: string; target?: string; trigger?: string };
  disabled: boolean;
  onChange: (draft: StageDraft) => void;
  zone: string;
  /**
   * Offer the metric-based option (`METRIC_TRIGGER_OPTION`). A stage that
   * already is metric-based shows it whatever this says, so the select shows
   * what the stage holds, and the form refuses it before sending.
   */
  offerMetric?: boolean;
}

/**
 * The "Stage N starts" field spans both columns of the stage form, so the select
 * is as wide as its longest option ("When you advance it (manual)"), not half a
 * column that cut it to "When you advance i" (#2614).
 */
export const TRIGGER_FIELD = 'sm:col-span-2';

/**
 * The grid of the schedule settings and of each stage's fields (#2708): one
 * column below `sm` that cannot grow (`grid-cols-1`, `minmax(0, 1fr)`), two
 * from `sm`. Without `grid-cols-1` the one column was an implicit `auto` track,
 * which takes the minimum width of what it holds; a `datetime-local` input keeps
 * its own (224 px in Chrome, where a select or a text input shrinks), so at
 * 320 px the column, the form and the flag page's shared grid column widened
 * and the page was 324 px wide, 350 px with a time-based stage.
 */
export const FORM_GRID = 'grid grid-cols-1 gap-3 sm:grid-cols-2';

function StageFields({ idPrefix, position, draft, invalid, disabled, onChange, zone, offerMetric = false }: StageFieldsProps) {
  const nameId = `${idPrefix}-name`;
  const targetId = `${idPrefix}-target`;
  const triggerId = `${idPrefix}-trigger`;
  const startId = `${idPrefix}-start`;
  const back = draft.trigger === 'time_based' && draft.start ? readBack(draft.start) : null;
  const startDescribedBy = [`${startId}-zone`, `${startId}-help`, back ? `${startId}-readback` : '']
    .filter(Boolean)
    .join(' ');
  return (
    <div className={FORM_GRID} data-testid="rollout-stage-grid">
      <div>
        <label htmlFor={nameId} className="block text-sm font-medium text-slate-700">
          Stage {position} name
        </label>
        <input
          id={nameId}
          type="text"
          value={draft.name}
          maxLength={100}
          disabled={disabled}
          aria-invalid={invalid.name ? true : undefined}
          aria-describedby={invalid.name ? `${nameId}-error` : undefined}
          onChange={(e) => onChange({ ...draft, name: e.target.value })}
          className="mt-1 w-full rounded-md border border-slate-300 px-3 py-1.5 text-sm"
          data-testid="rollout-stage-name-input"
        />
        {invalid.name && (
          <p id={`${nameId}-error`} className="mt-1 text-xs text-red-700">
            {invalid.name}
          </p>
        )}
      </div>
      <div>
        <label htmlFor={targetId} className="block text-sm font-medium text-slate-700">
          Stage {position} target (% of users)
        </label>
        <input
          id={targetId}
          type="number"
          inputMode="numeric"
          min={0}
          max={100}
          step={1}
          value={draft.target}
          disabled={disabled}
          aria-invalid={invalid.target ? true : undefined}
          aria-describedby={invalid.target ? `${targetId}-error` : undefined}
          onChange={(e) => onChange({ ...draft, target: e.target.value })}
          className="mt-1 w-full rounded-md border border-slate-300 px-3 py-1.5 text-sm"
          data-testid="rollout-stage-target-input"
        />
        {invalid.target && (
          <p id={`${targetId}-error`} className="mt-1 text-xs text-red-700">
            {invalid.target}
          </p>
        )}
      </div>
      <div className={TRIGGER_FIELD}>
        <label htmlFor={triggerId} className="block text-sm font-medium text-slate-700">
          Stage {position} starts
        </label>
        <select
          id={triggerId}
          value={draft.trigger}
          disabled={disabled}
          aria-invalid={invalid.trigger ? true : undefined}
          aria-describedby={invalid.trigger ? `${triggerId}-error` : undefined}
          onChange={(e) => onChange({ ...draft, trigger: e.target.value as DashboardTrigger })}
          className="mt-1 w-full rounded-md border border-slate-300 bg-white px-3 py-1.5 text-sm"
          data-testid="rollout-stage-trigger-input"
        >
          {[...TRIGGER_OPTIONS, ...(offerMetric || draft.trigger === 'metric_based' ? [METRIC_TRIGGER_OPTION] : [])].map(
            (option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ),
          )}
        </select>
        {invalid.trigger && (
          <p id={`${triggerId}-error`} className="mt-1 text-xs text-red-700">
            {invalid.trigger}
          </p>
        )}
      </div>
      {draft.trigger === 'time_based' && (
        <div>
          <label htmlFor={startId} className="block text-sm font-medium text-slate-700">
            Stage {position} start time (optional)
          </label>
          <input
            id={startId}
            type="datetime-local"
            value={draft.start}
            disabled={disabled}
            aria-describedby={startDescribedBy}
            onChange={(e) => onChange({ ...draft, start: e.target.value })}
            className="mt-1 w-full rounded-md border border-slate-300 px-3 py-1.5 text-sm"
            data-testid="rollout-stage-start-input"
          />
          <p id={`${startId}-zone`} className="mt-1 text-xs text-slate-600">
            In your time zone, {zone}.
          </p>
          {back && (
            <p id={`${startId}-readback`} className="mt-1 text-xs text-slate-600" data-testid="rollout-stage-readback">
              {back}
            </p>
          )}
          <p id={`${startId}-help`} className="mt-1 text-xs text-slate-600">
            {START_HELP}
          </p>
        </div>
      )}
    </div>
  );
}

/** "Note: Stage 3 is time-based but follows a manual stage, …" for each such stage. */
function OrderNotes({ triggers }: { triggers: string[] }) {
  const notes = triggers
    .map((trigger, i) => (i > 0 && trigger === 'time_based' && triggers[i - 1] === 'manual' ? i + 1 : null))
    .filter((n): n is number => n !== null);
  if (notes.length === 0) return null;
  return (
    <div data-testid="rollout-stage-notes">
      {notes.map((n) => (
        <p key={n} className="text-sm text-amber-800">
          <strong>Note:</strong> {timeAfterManualNote(n)}
        </p>
      ))}
    </div>
  );
}

/**
 * The schedule's guardrails (beta, #2218), under its stages, for everyone
 * who can read the flag: each one's settings, its last check in words, and
 * what it did once it acted.
 */
function GuardrailsView({ guardrails, active }: { guardrails: RolloutGuardrail[]; active: boolean }) {
  return (
    <section aria-label={ROLLOUT_GUARDRAILS_LEGEND} className="mt-3" data-testid="rollout-guardrails-view">
      <h3 className="text-sm font-medium text-slate-800">{ROLLOUT_GUARDRAILS_LEGEND}</h3>
      <ul className="mt-1 space-y-2">
        {guardrails.map((g) => (
          <li key={g.id} className="text-sm" data-testid="rollout-guardrail">
            <span className="text-slate-800">{g.name}</span>
            <p className="text-xs text-slate-700" data-testid="rollout-guardrail-line">
              {rolloutGuardrailLine(g)}
            </p>
            <GuardrailState
              guardrail={g}
              name={g.name ?? ''}
              eventName={g.event_name ?? ''}
              subject="schedule"
              active={active}
            >
              {g.action_result && ROLLOUT_ACTED_LINES[g.action_result] && (
                <p data-testid="guardrail-acted">{ROLLOUT_ACTED_LINES[g.action_result]}</p>
              )}
            </GuardrailState>
          </li>
        ))}
      </ul>
    </section>
  );
}

// ---------------------------------------------------------------------------
// The manager
// ---------------------------------------------------------------------------

type ConfirmKind = 'activate' | 'resume' | 'cancel' | 'start' | 'complete' | 'pause';

interface FormProblem {
  /** The id of the input to mark and focus, when the problem has one on screen. */
  inputId: string | null;
  message: string;
}

export interface RolloutScheduleManagerProps {
  flagId: string;
  /** The flag's stored rollout percentage (not the unsaved slider). */
  flagPercentage: number;
  /** The schedule the section shows (`pickSchedule`), or null. */
  schedule: RolloutSchedule | null;
  /**
   * `canChangeFeatureFlags(user, effective)` (FEATURE_FLAG UPDATE, by role or
   * by a custom role or direct grant): false gives the read-only view and
   * sends nothing.
   */
  canChange: boolean;
  /**
   * The section's heading (focusable, `tabIndex={-1}`). Focus goes there once
   * Activate, Resume, Pause, Cancel schedule, Start stage or Complete stage has
   * landed, because the button that asked for it unmounts or changes.
   */
  headingRef?: React.RefObject<HTMLElement | null>;
  /** Reload after a change; `flagMoved` when the flag's percentage may have changed. */
  onChanged: (change: { flagMoved: boolean }) => Promise<void> | void;
  /**
   * While Production requires approval (#2013), the API's refusal of
   * Activate, Resume and a manual stage advance: those controls then do
   * nothing and show it as their reason, and Pause asks first. Null otherwise.
   */
  approvalRefusal?: string | null;
  /**
   * After a 403: read the approval policy again and answer the refusal it
   * explains, or null when Production does not require approval. A 403 is
   * explained by the policy read, never by its status alone.
   */
  recheckApproval?: () => Promise<string | null>;
}

const BUTTON =
  'px-3 py-1.5 rounded-md text-sm font-medium border transition-colors disabled:opacity-50 disabled:cursor-not-allowed aria-disabled:opacity-50 aria-disabled:cursor-not-allowed';
/**
 * A stored stage's row (#2614): the same line at every width and in every
 * state. The name takes what is left and wraps inside itself; the target and
 * the status have fixed widths, so the percentages line up from one row to the
 * next whether or not a row carries a button. A grid, not a flex line: the name
 * column is `minmax(0,1fr)`, so it adds nothing to the page's minimum width (a
 * flex line counted its longest word and pushed the flag page to 342 px at 320).
 */
export const STAGE_LINE = 'grid grid-cols-[minmax(0,1fr)_3rem_6rem] items-start gap-x-3';
export const STAGE_TARGET = 'text-right tabular-nums text-slate-700';
export const STAGE_STATUS_CELL = 'min-w-0';

const SECONDARY = `${BUTTON} bg-white text-slate-700 border-slate-300 hover:bg-slate-50`;
const PRIMARY = `${BUTTON} bg-blue-600 text-white border-blue-600 hover:bg-blue-700`;
const DANGER = `${BUTTON} bg-white text-red-700 border-red-300 hover:bg-red-50`;

/**
 * A flag's rollout schedule (#1456): what it is, and, for a user who may
 * change the flag (a superuser, ADMIN, DEVELOPER, or the effective
 * `feature_flag: update`), the controls to create one and run it. It offers
 * only what C8 allows:
 * - "Create a rollout schedule" only when no schedule is draft, active or
 *   paused (the API lets two ACTIVE schedules move one flag);
 * - stages added, edited or removed only while PENDING, and only while the
 *   schedule is draft or paused (an edit restarts a running stage's clock);
 * - no delete: Cancel covers a draft;
 * - advance only on the stage the schedule is at (`advanceTarget`);
 * - a metric-based trigger only from the second stage on, and only once the
 *   schedule has a guardrail (in the create form, or saved on an edit);
 * - guardrails (beta) set with the stages on create, and replaced all at once
 *   by Save guardrails while the schedule is draft or paused.
 * Anyone else gets the schedule, its stages and its guardrails, and nothing
 * else.
 */
export function RolloutScheduleManager({
  flagId,
  flagPercentage,
  schedule,
  canChange,
  headingRef,
  onChanged,
  approvalRefusal = null,
  recheckApproval,
}: RolloutScheduleManagerProps) {
  const uid = useId().replace(/[^A-Za-z0-9_-]/g, '');
  const refused = approvalRefusal !== null;
  const approvalReasonId = `${uid}-approval-reason`;
  const zone = browserZone();

  const [mode, setMode] = useState<'create' | 'edit' | null>(null);
  const [createName, setCreateName] = useState('');
  const [createDescription, setCreateDescription] = useState('');
  const [createStages, setCreateStages] = useState<StageDraft[]>([]);
  const [settings, setSettings] = useState<SettingsDraft>(DEFAULT_SETTINGS);
  const [editDrafts, setEditDrafts] = useState<Record<string, StageDraft>>({});
  const [newStage, setNewStage] = useState<StageDraft | null>(null);
  const [createGuardrails, setCreateGuardrails] = useState<RolloutGuardrailDraft[]>([]);
  /** The edit form's guardrails as changed; null while they are the stored ones. */
  const [editGuardrails, setEditGuardrails] = useState<RolloutGuardrailDraft[] | null>(null);
  /** Save guardrails is asking first: a stored guardrail has acted. */
  const [rearmConfirm, setRearmConfirm] = useState(false);
  const saveGuardrailsButton = useRef<HTMLButtonElement>(null);
  const [problems, setProblems] = useState<FormProblem[]>([]);
  const [confirm, setConfirm] = useState<ConfirmKind | null>(null);
  const [pending, setPending] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  /** Where focus goes next: a button that is still there, or `section` (the heading) after a change landed. */
  const [returnFocus, setReturnFocus] = useState<'create' | 'edit' | 'pause' | 'section' | ConfirmKind | `save-${string}` | null>(null);

  const createButton = useRef<HTMLButtonElement>(null);
  const editButton = useRef<HTMLButtonElement>(null);
  const activateButton = useRef<HTMLButtonElement>(null);
  const pauseButton = useRef<HTMLButtonElement>(null);
  const cancelButton = useRef<HTMLButtonElement>(null);
  const advanceButton = useRef<HTMLButtonElement>(null);
  const formHeading = useRef<HTMLHeadingElement>(null);
  const formAlert = useRef<HTMLDivElement>(null);
  const noticeRef = useRef<HTMLParagraphElement>(null);

  const status = schedule?.status ?? null;
  const open = status === 'draft' || status === 'active' || status === 'paused';
  const mayCreate = canChange && !open;
  const mayEdit = canChange && (status === 'draft' || status === 'paused');
  const advance = canChange && schedule ? advanceTarget(schedule) : null;
  const editing = mode === 'edit' && mayEdit;
  const creating = mode === 'create' && mayCreate;
  const busy = pending !== null;

  useEffect(() => {
    if (mode !== null) formHeading.current?.focus();
  }, [mode]);

  useEffect(() => {
    if (notice) noticeRef.current?.focus();
  }, [notice]);

  useEffect(() => {
    if (problems.length === 0) return;
    const first = problems[0];
    const field = first.inputId ? document.getElementById(first.inputId) : null;
    (field ?? formAlert.current)?.focus();
  }, [problems]);

  useEffect(() => {
    if (returnFocus === null || busy) return;
    const target: Record<string, React.RefObject<HTMLElement | null> | undefined> = {
      create: createButton,
      edit: editButton,
      activate: activateButton,
      resume: activateButton,
      pause: pauseButton,
      cancel: cancelButton,
      start: advanceButton,
      complete: advanceButton,
      section: headingRef,
    };
    if (returnFocus.startsWith('save-')) {
      document.getElementById(`${uid}-${returnFocus}`)?.focus();
    } else {
      target[returnFocus]?.current?.focus();
    }
    setReturnFocus(null);
  }, [returnFocus, busy, headingRef, uid]);

  const run = async (
    key: string,
    request: () => Promise<unknown>,
    flagMoved = false,
    copy: (err: unknown) => string = rolloutErrorCopy,
  ): Promise<boolean> => {
    setError(null);
    setNotice(null);
    setPending(key);
    try {
      await request();
    } catch (err) {
      const approval = recheckApproval && isApiError(err) && err.status === 403 ? await recheckApproval() : null;
      setError(approval ?? copy(err));
      setPending(null);
      return false;
    }
    try {
      await onChanged({ flagMoved });
    } finally {
      setPending(null);
    }
    return true;
  };

  // --- create ---------------------------------------------------------------
  const openCreate = () => {
    setError(null);
    setNotice(null);
    setProblems([]);
    setConfirm(null);
    setCreateName('');
    setCreateDescription('');
    setCreateStages([{ ...EMPTY_STAGE }]);
    setCreateGuardrails([]);
    setSettings(DEFAULT_SETTINGS);
    setMode('create');
  };

  const closeForm = (which: 'create' | 'edit') => {
    setMode(null);
    setProblems([]);
    setNewStage(null);
    setEditDrafts({});
    setEditGuardrails(null);
    setRearmConfirm(false);
    setReturnFocus(which);
  };

  /** The schedule's guardrails as stored, and as the edit form holds them. */
  const storedGuardrails: RolloutGuardrail[] = schedule?.guardrails ?? [];
  const guardrailDrafts = editGuardrails ?? storedGuardrails.map(rolloutGuardrailDraft);
  const guardrailPrefix = `${uid}-guardrail`;
  const guardrailProblems = (drafts: RolloutGuardrailDraft[]): FormProblem[] =>
    checkRolloutGuardrails(drafts).map((p) => ({
      inputId: guardrailInputId(guardrailPrefix, Math.min(p.index, drafts.length - 1), p.field),
      message: p.message,
    }));

  const submitCreate = async (event: React.FormEvent) => {
    event.preventDefault();
    const found: FormProblem[] = [];
    if (createName.trim() === '') found.push({ inputId: `${uid}-schedule-name`, message: SCHEDULE_NAME_REQUIRED });
    for (const p of checkSettings(settings)) {
      found.push({ inputId: `${uid}-settings-${p.field}`, message: p.message });
    }
    // Stages are checked against the maximum the field holds; an unreadable
    // maximum is already a problem above, so the default stands in for it.
    const max = wholePercent(settings.max) ?? 100;
    found.push(...guardrailProblems(createGuardrails));
    for (const p of checkStages(createStages, max)) {
      found.push({ inputId: `${uid}-create-${p.index}-${p.field}`, message: p.message });
    }
    createStages.forEach((draft, i) => {
      const problem = metricStageProblem(draft.trigger, i + 1, createGuardrails.length > 0);
      if (problem) found.push({ inputId: `${uid}-create-${i}-trigger`, message: problem });
    });
    setProblems(found);
    if (found.length > 0) return;
    const description = createDescription.trim();
    const start = settings.start ? utcInputToZ(settings.start) : null;
    const end = settings.end ? utcInputToZ(settings.end) : null;
    const ok = await run(
      'create',
      () =>
        RolloutSchedulesService.create({
          name: createName.trim(),
          ...(description ? { description } : {}),
          feature_flag_id: flagId,
          ...(start ? { start_date: start } : {}),
          ...(end ? { end_date: end } : {}),
          max_percentage: max,
          ...(settings.min.trim() !== '' ? { min_stage_duration: Number(settings.min.trim()) } : {}),
          stages: createStages.map((draft, i) => stageToCreate(draft, i + 1)),
          // Sent with the stages in the one request; with none, no key.
          ...(createGuardrails.length > 0 ? { guardrails: createGuardrails.map(rolloutGuardrailRequest) } : {}),
        }),
      false,
      createErrorCopy,
    );
    if (ok) {
      setMode(null);
      setNotice(CREATED);
    }
  };

  // --- edit -----------------------------------------------------------------
  const openEdit = () => {
    setError(null);
    setNotice(null);
    setProblems([]);
    setConfirm(null);
    setEditDrafts({});
    setNewStage(null);
    setEditGuardrails(null);
    setRearmConfirm(false);
    setSettings(schedule ? settingsFromSchedule(schedule) : DEFAULT_SETTINGS);
    setMode('edit');
  };

  const stored = schedule ? sortedStages(schedule) : [];
  const draftOf = (stage: RolloutStage) => editDrafts[stage.id] ?? draftFromStage(stage);
  const storedAsChecked = stored.map((s) => ({ name: s.name, target: String(s.target_percentage) }));
  // What closing the edit form would drop: a stage changed but not saved, or
  // a stage being added. The close button says so instead of "Done".
  const storedSettings = schedule ? settingsFromSchedule(schedule) : DEFAULT_SETTINGS;
  const settingsChanged = (Object.keys(storedSettings) as Array<keyof SettingsDraft>).some(
    (key) => settings[key].trim() !== storedSettings[key],
  );
  const guardrailsChanged =
    editGuardrails !== null &&
    JSON.stringify(editGuardrails) !== JSON.stringify(storedGuardrails.map(rolloutGuardrailDraft));
  const unsaved =
    newStage !== null ||
    settingsChanged ||
    guardrailsChanged ||
    stored.some((s) => isEditable(s) && s.id in editDrafts && Object.keys(stageChanges(s, editDrafts[s.id])).length > 0);

  /** Problems of the whole list with one change applied; stored stages map to their inputs. */
  const editProblems = (
    list: Array<{ name: string; target: string }>,
    newIndex: number | null,
    max: number = schedule?.max_percentage ?? 100,
  ) =>
    checkStages(list, max).map((p): FormProblem => {
      const isNew = newIndex !== null && p.index === newIndex;
      const stage = stored[p.index];
      const inputId = isNew
        ? `${uid}-new-${p.field}`
        : stage && isEditable(stage)
          ? `${uid}-edit-${stage.id}-${p.field}`
          : null;
      return { inputId, message: p.message };
    });

  const saveStage = async (stage: RolloutStage, index: number) => {
    const draft = draftOf(stage);
    const list = storedAsChecked.map((s, i) => (i === index ? { name: draft.name, target: draft.target } : s));
    const found = editProblems(list, null);
    const body = stageChanges(stage, draft);
    // A change to metric-based is checked as the API checks it: against the saved guardrails.
    const metricProblem =
      body.trigger_type !== undefined ? metricStageProblem(draft.trigger, index + 1, storedGuardrails.length > 0) : null;
    if (metricProblem) found.push({ inputId: `${uid}-edit-${stage.id}-trigger`, message: metricProblem });
    setProblems(found);
    if (found.length > 0) return;
    if (Object.keys(body).length === 0) return;
    const ok = await run(`save-${stage.id}`, () => RolloutSchedulesService.updateStage(stage.id, body));
    // Refused: nothing changed, so focus goes back to the button that asked, beside the error.
    if (!ok) setReturnFocus(`save-${stage.id}`);
    if (ok) {
      setEditDrafts((drafts) => {
        const rest = { ...drafts };
        delete rest[stage.id];
        return rest;
      });
    }
  };

  /** Save the schedule's own settings: `PUT /{id}` with exactly the fields that changed. */
  const saveSettings = async () => {
    if (!schedule) return;
    const found: FormProblem[] = checkSettings(settings).map((p) => ({
      inputId: `${uid}-settings-${p.field}`,
      message: p.message,
    }));
    if (found.length === 0) {
      // Every stage, as stored, against the maximum the field holds.
      found.push(...editProblems(storedAsChecked, null, wholePercent(settings.max) ?? 100));
    }
    setProblems(found);
    if (found.length > 0) return;
    const body: RolloutScheduleUpdateRequest = {};
    if (settings.start !== storedSettings.start) body.start_date = settings.start ? utcInputToZ(settings.start) : null;
    if (settings.end !== storedSettings.end) body.end_date = settings.end ? utcInputToZ(settings.end) : null;
    if (settings.max.trim() !== storedSettings.max) body.max_percentage = Number(settings.max.trim());
    if (settings.min.trim() !== storedSettings.min) {
      body.min_stage_duration = settings.min.trim() === '' ? null : Number(settings.min.trim());
    }
    if (Object.keys(body).length === 0) return;
    const ok = await run('settings', () => RolloutSchedulesService.update(schedule.id, body), false, settingsErrorCopy);
    // Refused: nothing changed, so focus goes back to the button that asked, beside the error.
    if (!ok) setReturnFocus('save-settings');
  };

  /**
   * Save guardrails: `PUT /{id}` with exactly `{guardrails: [...]}`, every
   * guardrail in the form, always (an unchanged list is sent too: sending is
   * what makes a guardrail that acted measure again). It asks first when a
   * stored guardrail has acted.
   */
  const saveGuardrails = async (confirmedRearm = false) => {
    if (!schedule) return;
    const drafts = guardrailDrafts;
    const found = guardrailProblems(drafts);
    if (drafts.length === 0 && stored.some((s) => s.trigger_type === 'metric_based')) {
      found.push({ inputId: addGuardrailId(guardrailPrefix), message: METRIC_STAGE_NEEDS_GUARDRAIL });
    }
    setProblems(found);
    if (found.length > 0) return;
    if (!confirmedRearm && storedGuardrails.some((g) => g.acted_at)) {
      setError(null);
      setNotice(null);
      setRearmConfirm(true);
      return;
    }
    setRearmConfirm(false);
    const body: RolloutScheduleUpdateRequest = { guardrails: drafts.map(rolloutGuardrailRequest) };
    const ok = await run('guardrails', () => RolloutSchedulesService.update(schedule.id, body), false, guardrailsErrorCopy);
    // Saved: the form shows the stored guardrails again. Refused: nothing changed; focus goes back to the button.
    if (ok) setEditGuardrails(null);
    else setReturnFocus('save-guardrails');
  };

  const removeStage = async (stage: RolloutStage) => {
    // The API's delete does not check what is left: a metric-based stage left first is refused here.
    const left = stored.filter((s) => s.id !== stage.id);
    if (left.length > 0 && left[0].trigger_type === 'metric_based') {
      setProblems([{ inputId: null, message: METRIC_STAGE_FIRST }]);
      return;
    }
    setProblems([]);
    const ok = await run(`remove-${stage.id}`, () => RolloutSchedulesService.deleteStage(stage.id));
    if (ok) {
      setEditDrafts((drafts) => {
        const rest = { ...drafts };
        delete rest[stage.id];
        return rest;
      });
    }
  };

  const addStage = async () => {
    if (!schedule || !newStage) return;
    const list = [...storedAsChecked, { name: newStage.name, target: newStage.target }];
    const found = editProblems(list, list.length - 1);
    const metricProblem = metricStageProblem(newStage.trigger, stored.length + 1, storedGuardrails.length > 0);
    if (metricProblem) found.push({ inputId: `${uid}-new-trigger`, message: metricProblem });
    setProblems(found);
    if (found.length > 0) return;
    const order = stored.length > 0 ? Math.max(...stored.map((s) => s.stage_order)) + 1 : 1;
    const ok = await run('add', () => RolloutSchedulesService.addStage(schedule.id, stageToCreate(newStage, order)));
    if (ok) setNewStage(null);
  };

  // --- actions --------------------------------------------------------------
  const ask = (kind: ConfirmKind) => {
    setError(null);
    setNotice(null);
    setConfirm(kind);
  };

  const dismissConfirm = () => {
    const kind = confirm;
    setConfirm(null);
    if (kind) setReturnFocus(kind);
  };

  const confirmed = async () => {
    if (!schedule || !confirm) return;
    const kind = confirm;
    setConfirm(null);
    let ok = false;
    if (kind === 'activate' || kind === 'resume') {
      ok = await run(kind, () => RolloutSchedulesService.activate(schedule.id), false, activateErrorCopy);
    } else if (kind === 'pause') {
      ok = await run(kind, () => RolloutSchedulesService.pause(schedule.id));
    } else if (kind === 'cancel') {
      ok = await run(kind, () => RolloutSchedulesService.cancel(schedule.id));
    } else if (advance) {
      ok = await run(kind, () => RolloutSchedulesService.advance(advance.stage.id), true);
    }
    // Landed: the button that asked is gone or changed, so the heading. Refused:
    // nothing changed, so the button that asked, beside the error.
    setReturnFocus(ok ? 'section' : kind);
  };

  const pause = async () => {
    if (!schedule) return;
    const ok = await run('pause', () => RolloutSchedulesService.pause(schedule.id));
    // Pause becomes Resume once it lands.
    setReturnFocus(ok ? 'section' : 'pause');
  };

  const confirmText = (): string => {
    if (!schedule || !confirm) return '';
    if (confirm === 'activate') return activateConfirm(schedule);
    if (confirm === 'resume') return resumeConfirm(schedule);
    if (confirm === 'cancel') return cancelConfirm(schedule, flagPercentage);
    if (confirm === 'pause') return pauseConfirm(schedule);
    if (!advance) return '';
    return advance.kind === 'start'
      ? startConfirm(advance.stage)
      : completeConfirm(advance.stage, advance.next, flagPercentage);
  };

  /** The button that asked: Activate and Resume share one, as do the two stage buttons. */
  const askingButton = (kind: ConfirmKind) =>
    ({
      activate: activateButton,
      resume: activateButton,
      cancel: cancelButton,
      start: advanceButton,
      complete: advanceButton,
      pause: pauseButton,
    })[kind];

  const confirmYes: Record<ConfirmKind, string> = {
    activate: 'Activate',
    resume: 'Resume',
    cancel: 'Cancel schedule',
    start: 'Start stage',
    complete: 'Complete stage',
    pause: 'Pause',
  };

  const invalidFor = (prefix: string) => ({
    name: problems.find((p) => p.inputId === `${prefix}-name`)?.message,
    target: problems.find((p) => p.inputId === `${prefix}-target`)?.message,
    trigger: problems.find((p) => p.inputId === `${prefix}-trigger`)?.message,
  });
  const problemFor = (inputId: string) => problems.find((p) => p.inputId === inputId)?.message;

  const summary = schedule ? stageSummary(schedule) : { current: null, next: null };

  return (
    <div>
      {schedule && (
        <div>
          <p className="text-sm text-slate-700 font-medium" data-testid="rollout-schedule-name">
            {schedule.name}
          </p>
          <p className="text-xs text-slate-500 mt-0.5" data-testid="rollout-schedule-summary">
            Up to {schedule.max_percentage}%
            {summary.current ? ` · current: ${summary.current.name} → ${summary.current.target_percentage}%` : ''}
            {summary.next ? ` · next: ${summary.next.name} → ${summary.next.target_percentage}%` : ''}
          </p>
          {canChange && status === 'paused' && (
            <p className="mt-2 text-sm text-slate-700" data-testid="rollout-schedule-paused-note">
              {pausedNote(flagPercentage)}
            </p>
          )}
          <ol className="mt-3 space-y-2" data-testid="rollout-stages">
            {stored.map((stage, index) => {
              const advanceHere = advance && advance.stage.id === stage.id ? advance : null;
              return (
                <li key={stage.id} className="text-sm" data-testid="rollout-stage">
                  {/* One line layout for every row: the name takes what is left, the target and the
                      status have fixed widths, so the percentages line up whatever a row carries. The
                      advance button sits on its own line below, never in the line (#2614). */}
                  <div className={STAGE_LINE} data-testid="rollout-stage-line">
                    <div className="min-w-0">
                      <span className="text-slate-800">{stage.name}</span>
                      <span className="text-xs text-slate-500 ml-2">
                        {TRIGGER_LABELS[stage.trigger_type] ?? stage.trigger_type}
                        {stage.start_date ? ` · ${formatDateTime(stage.start_date)}` : ''}
                      </span>
                      {stage.trigger_type === 'metric_based' &&
                        (stage.status === 'pending' || stage.status === 'in_progress') && (
                          <p className="text-xs text-slate-700" data-testid="rollout-stage-waits">
                            {waitsForLine(storedGuardrails, status === 'active')}
                          </p>
                        )}
                    </div>
                    <span className={STAGE_TARGET} data-testid="rollout-stage-target">
                      {stage.target_percentage}%
                    </span>
                    <span className={STAGE_STATUS_CELL} data-testid="rollout-stage-status">
                      <span
                        className={`inline-flex items-center px-2 py-0.5 rounded-full text-[11px] font-medium ${
                          STAGE_STATUS_COLORS[stage.status] ?? 'bg-slate-100 text-slate-600'
                        }`}
                      >
                        {humanize(stage.status)}
                      </span>
                    </span>
                  </div>
                  {advanceHere && (
                    <div className="mt-1 flex justify-end">
                      <button
                        ref={advanceButton}
                        type="button"
                        onClick={() => {
                          if (!refused) ask(advanceHere.kind);
                        }}
                        disabled={busy || confirm !== null}
                        aria-disabled={refused ? true : undefined}
                        aria-describedby={refused ? approvalReasonId : undefined}
                        aria-label={`${advanceHere.kind === 'start' ? 'Start' : 'Complete'} stage ${index + 1} (${stage.name})`}
                        className={SECONDARY}
                        data-testid={advanceHere.kind === 'start' ? 'rollout-stage-start' : 'rollout-stage-complete'}
                      >
                        {advanceHere.kind === 'start' ? 'Start stage' : 'Complete stage'}
                      </button>
                    </div>
                  )}
                </li>
              );
            })}
          </ol>
          {storedGuardrails.length > 0 && (
            <GuardrailsView guardrails={storedGuardrails} active={status === 'active'} />
          )}
        </div>
      )}

      {canChange && schedule && open && (
        <div
          role="group"
          aria-label="Run this rollout schedule"
          className="mt-4 flex flex-wrap items-center gap-2"
          data-testid="rollout-schedule-actions"
        >
          {status === 'draft' && (
            <button
              ref={activateButton}
              type="button"
              onClick={() => {
                if (!refused) ask('activate');
              }}
              disabled={busy || confirm !== null}
              aria-disabled={refused ? true : undefined}
              aria-describedby={refused ? approvalReasonId : undefined}
              className={PRIMARY}
              data-testid="rollout-schedule-activate"
            >
              {pending === 'activate' ? 'Activating…' : 'Activate'}
            </button>
          )}
          {status === 'paused' && (
            <button
              ref={activateButton}
              type="button"
              onClick={() => {
                if (!refused) ask('resume');
              }}
              disabled={busy || confirm !== null}
              aria-disabled={refused ? true : undefined}
              aria-describedby={refused ? approvalReasonId : undefined}
              className={PRIMARY}
              data-testid="rollout-schedule-resume"
            >
              {pending === 'resume' ? 'Resuming…' : 'Resume'}
            </button>
          )}
          {status === 'active' && (
            <button
              ref={pauseButton}
              type="button"
              onClick={() => (refused ? ask('pause') : void pause())}
              disabled={busy || confirm !== null}
              className={SECONDARY}
              data-testid="rollout-schedule-pause"
            >
              {pending === 'pause' ? 'Pausing…' : 'Pause'}
            </button>
          )}
          {mayEdit && (
            <button
              ref={editButton}
              type="button"
              onClick={openEdit}
              disabled={busy || editing}
              className={SECONDARY}
              data-testid="rollout-schedule-edit"
            >
              Edit stages
            </button>
          )}
          <button
            ref={cancelButton}
            type="button"
            onClick={() => ask('cancel')}
            disabled={busy || confirm !== null}
            className={DANGER}
            data-testid="rollout-schedule-cancel"
          >
            {pending === 'cancel' ? 'Cancelling…' : 'Cancel schedule'}
          </button>
        </div>
      )}

      {refused && canChange && schedule && (status === 'draft' || status === 'paused' || advance !== null) && (
        <p id={approvalReasonId} className="mt-2 text-sm text-slate-700" data-testid="rollout-schedule-approval-reason">
          {approvalRefusal}
        </p>
      )}

      {confirm && schedule && (
        // Cancel and Escape go back to the button that asked. It is disabled
        // while the request runs, as is every other action button, so after a
        // confirm nothing takes focus until the answer, which the effect above
        // places. The fallback is the first action button still enabled.
        <InlineConfirm
          label={`Confirm ${confirmYes[confirm]}`}
          describedBy={`${uid}-confirm-text`}
          onCancel={dismissConfirm}
          returnFocus={() => askingButton(confirm).current}
          fallbackFocus={() =>
            [pauseButton, cancelButton, editButton, advanceButton, activateButton, createButton]
              .map((ref) => ref.current)
              .find((button) => button && !button.disabled)
          }
          tone="warning"
          className="mt-3 rounded-lg border p-3"
          testId="rollout-schedule-confirm"
        >
          <p id={`${uid}-confirm-text`} className="text-sm text-amber-900" data-testid="rollout-schedule-confirm-text">
            {confirmText()}
          </p>
          <div className="mt-3 flex flex-wrap gap-2">
            <button
              type="button"
              data-autofocus
              onClick={dismissConfirm}
              className={SECONDARY}
              data-testid="rollout-schedule-confirm-no"
            >
              Go back
            </button>
            <button
              type="button"
              onClick={() => void confirmed()}
              className={confirm === 'cancel' ? DANGER : PRIMARY}
              data-testid="rollout-schedule-confirm-yes"
            >
              {confirmYes[confirm]}
            </button>
          </div>
        </InlineConfirm>
      )}

      {mayCreate && !creating && (
        <div className="mt-3">
          <button
            ref={createButton}
            type="button"
            onClick={openCreate}
            disabled={busy}
            className={SECONDARY}
            data-testid="rollout-schedule-create"
          >
            Create a rollout schedule
          </button>
        </div>
      )}

      {notice && (
        <p
          ref={noticeRef}
          role="status"
          tabIndex={-1}
          className="mt-3 text-sm text-green-800 focus:outline-none"
          data-testid="rollout-schedule-notice"
        >
          {notice}
        </p>
      )}

      {error && (
        <div
          role="alert"
          className="mt-3 rounded-lg bg-red-50 border border-red-200 p-3 text-sm text-red-700"
          data-testid="rollout-schedule-action-error"
        >
          {error}
        </div>
      )}

      {(creating || editing) && (
        <form
          onSubmit={(event) => {
            if (creating) {
              void submitCreate(event);
            } else {
              event.preventDefault();
            }
          }}
          aria-labelledby={`${uid}-form-heading`}
          noValidate
          className="mt-4 rounded-lg border border-slate-200 bg-slate-50 p-4 space-y-4"
          data-testid="rollout-schedule-form"
        >
          <h3
            ref={formHeading}
            id={`${uid}-form-heading`}
            tabIndex={-1}
            className="text-sm font-semibold text-slate-800 focus:outline-none"
          >
            {creating ? 'Create a rollout schedule' : 'Edit stages'}
          </h3>

          {problems.length > 0 && (
            <div
              ref={formAlert}
              role="alert"
              tabIndex={-1}
              className="rounded-md bg-red-50 border border-red-200 p-3 text-sm text-red-700 focus:outline-none"
              data-testid="rollout-schedule-form-error"
            >
              {problems[0].message}
            </div>
          )}

          {creating && (
            <>
              <div>
                <label htmlFor={`${uid}-schedule-name`} className="block text-sm font-medium text-slate-700">
                  Schedule name
                </label>
                <input
                  id={`${uid}-schedule-name`}
                  type="text"
                  value={createName}
                  maxLength={100}
                  disabled={busy}
                  aria-invalid={problems.some((p) => p.inputId === `${uid}-schedule-name`) || undefined}
                  aria-describedby={
                    problems.some((p) => p.inputId === `${uid}-schedule-name`) ? `${uid}-schedule-name-error` : undefined
                  }
                  onChange={(e) => setCreateName(e.target.value)}
                  className="mt-1 w-full rounded-md border border-slate-300 px-3 py-1.5 text-sm"
                  data-testid="rollout-schedule-name-input"
                />
                {problems.some((p) => p.inputId === `${uid}-schedule-name`) && (
                  <p id={`${uid}-schedule-name-error`} className="mt-1 text-xs text-red-700">
                    {SCHEDULE_NAME_REQUIRED}
                  </p>
                )}
              </div>
              <div>
                <label htmlFor={`${uid}-schedule-description`} className="block text-sm font-medium text-slate-700">
                  Description (optional)
                </label>
                <textarea
                  id={`${uid}-schedule-description`}
                  value={createDescription}
                  rows={2}
                  disabled={busy}
                  onChange={(e) => setCreateDescription(e.target.value)}
                  className="mt-1 w-full rounded-md border border-slate-300 px-3 py-1.5 text-sm"
                  data-testid="rollout-schedule-description-input"
                />
              </div>
            </>
          )}

          <fieldset className="space-y-3" data-testid="rollout-schedule-settings">
            <legend className="text-sm font-medium text-slate-800">Schedule settings</legend>
            <div className={FORM_GRID} data-testid="rollout-schedule-settings-grid">
              {SETTINGS_FIELDS.map((f) => {
                const id = `${uid}-settings-${f.key}`;
                const problem = problems.find((p) => p.inputId === id);
                return (
                  <div key={f.key}>
                    <label htmlFor={id} className="block text-sm font-medium text-slate-700">
                      {f.label}
                    </label>
                    <input
                      id={id}
                      {...f.input}
                      {...(f.input.type === 'number' ? { inputMode: 'numeric' as const, step: 1 } : {})}
                      value={settings[f.key]}
                      disabled={busy}
                      aria-invalid={problem ? true : undefined}
                      aria-describedby={problem ? `${id}-help ${id}-error` : `${id}-help`}
                      onChange={(e) => setSettings((current) => ({ ...current, [f.key]: e.target.value }))}
                      className="mt-1 w-full rounded-md border border-slate-300 px-3 py-1.5 text-sm"
                      data-testid={`rollout-schedule-${f.key}-input`}
                    />
                    <p id={`${id}-help`} className="mt-1 text-xs text-slate-600">
                      {f.help}
                    </p>
                    {problem && (
                      <p id={`${id}-error`} className="mt-1 text-xs text-red-700">
                        {problem.message}
                      </p>
                    )}
                  </div>
                );
              })}
            </div>
            {editing && (
              <button
                type="button"
                id={`${uid}-save-settings`}
                onClick={() => void saveSettings()}
                disabled={busy}
                className={PRIMARY}
                data-testid="rollout-schedule-settings-save"
              >
                {pending === 'settings' ? 'Saving…' : 'Save schedule settings'}
              </button>
            )}
          </fieldset>

          <RolloutGuardrailFields
            idPrefix={guardrailPrefix}
            drafts={creating ? createGuardrails : guardrailDrafts}
            onChange={(drafts) => {
              if (creating) setCreateGuardrails(drafts);
              else setEditGuardrails(drafts);
              setRearmConfirm(false);
            }}
            problemFor={problemFor}
            disabled={busy}
          >
            {editing && (
              <div className="space-y-2">
                <p id={`${uid}-guardrails-note`} className="text-xs text-slate-600" data-testid="rollout-guardrails-note">
                  {SAVE_GUARDRAILS_NOTE}
                </p>
                <button
                  ref={saveGuardrailsButton}
                  type="button"
                  id={`${uid}-save-guardrails`}
                  onClick={() => void saveGuardrails()}
                  disabled={busy || rearmConfirm}
                  aria-describedby={`${uid}-guardrails-note`}
                  className={PRIMARY}
                  data-testid="rollout-guardrails-save"
                >
                  {pending === 'guardrails' ? 'Saving…' : 'Save guardrails'}
                </button>
                {rearmConfirm && (
                  <InlineConfirm
                    label="Confirm Save guardrails"
                    describedBy={`${uid}-rearm-text`}
                    onCancel={() => setRearmConfirm(false)}
                    returnFocus={saveGuardrailsButton}
                    tone="warning"
                    className="rounded-lg border p-3"
                    testId="rollout-guardrails-confirm"
                  >
                    <p id={`${uid}-rearm-text`} className="text-sm text-amber-900">
                      {REARM_CONFIRM}
                    </p>
                    <div className="mt-3 flex flex-wrap gap-2">
                      <button
                        type="button"
                        data-autofocus
                        onClick={() => setRearmConfirm(false)}
                        className={SECONDARY}
                        data-testid="rollout-guardrails-confirm-no"
                      >
                        Go back
                      </button>
                      <button
                        type="button"
                        onClick={() => void saveGuardrails(true)}
                        className={PRIMARY}
                        data-testid="rollout-guardrails-confirm-yes"
                      >
                        Save guardrails
                      </button>
                    </div>
                  </InlineConfirm>
                )}
              </div>
            )}
          </RolloutGuardrailFields>

          <fieldset className="space-y-4" aria-describedby={`${uid}-help ${uid}-metric-help`}>
            <legend className="text-sm font-medium text-slate-800">Stages, in order</legend>
            <p id={`${uid}-help`} className="text-xs text-slate-600">
              {FORM_HELP}
            </p>
            <p id={`${uid}-metric-help`} className="text-xs text-slate-600" data-testid="rollout-metric-option-help">
              {METRIC_OPTION_HELP}
            </p>

            {creating &&
              createStages.map((draft, i) => (
                <div
                  key={i}
                  className="rounded-md border border-slate-200 bg-white p-3 space-y-2"
                  data-testid="rollout-stage-fields"
                >
                  <StageFields
                    idPrefix={`${uid}-create-${i}`}
                    position={i + 1}
                    draft={draft}
                    invalid={invalidFor(`${uid}-create-${i}`)}
                    disabled={busy}
                    zone={zone}
                    onChange={(next) => setCreateStages((list) => list.map((d, j) => (j === i ? next : d)))}
                    offerMetric={i > 0 && createGuardrails.length > 0}
                  />
                  {createStages.length > 1 && (
                    <button
                      type="button"
                      onClick={() => setCreateStages((list) => list.filter((_, j) => j !== i))}
                      disabled={busy}
                      className={DANGER}
                      data-testid="rollout-stage-remove"
                    >
                      Remove stage {i + 1}
                      {draft.name.trim() ? ` (${draft.name.trim()})` : ''}
                    </button>
                  )}
                </div>
              ))}

            {editing &&
              stored.map((stage, i) =>
                isEditable(stage) ? (
                  <div
                    key={stage.id}
                    className="rounded-md border border-slate-200 bg-white p-3 space-y-2"
                    data-testid="rollout-stage-fields"
                  >
                    <StageFields
                      idPrefix={`${uid}-edit-${stage.id}`}
                      position={i + 1}
                      draft={draftOf(stage)}
                      invalid={invalidFor(`${uid}-edit-${stage.id}`)}
                      disabled={busy}
                      zone={zone}
                      onChange={(next) => setEditDrafts((drafts) => ({ ...drafts, [stage.id]: next }))}
                      offerMetric={i > 0 && storedGuardrails.length > 0}
                    />
                    <div className="flex flex-wrap gap-2">
                      <button
                        type="button"
                        id={`${uid}-save-${stage.id}`}
                        onClick={() => void saveStage(stage, i)}
                        disabled={busy}
                        className={PRIMARY}
                        data-testid="rollout-stage-save"
                      >
                        {pending === `save-${stage.id}` ? 'Saving…' : `Save stage ${i + 1}`}
                      </button>
                      {stored.length > 1 && (
                        <button
                          type="button"
                          onClick={() => void removeStage(stage)}
                          disabled={busy}
                          className={DANGER}
                          data-testid="rollout-stage-remove"
                        >
                          Remove stage {i + 1} ({stage.name})
                        </button>
                      )}
                    </div>
                  </div>
                ) : (
                  <p key={stage.id} className="text-sm text-slate-700" data-testid="rollout-stage-fixed">
                    Stage {i + 1}: {stage.name}, {stage.target_percentage}%, {humanize(stage.status)}
                  </p>
                ),
              )}

            {editing && newStage && (
              <div className="rounded-md border border-slate-200 bg-white p-3 space-y-2" data-testid="rollout-stage-new">
                <StageFields
                  idPrefix={`${uid}-new`}
                  position={stored.length + 1}
                  draft={newStage}
                  invalid={invalidFor(`${uid}-new`)}
                  disabled={busy}
                  zone={zone}
                  onChange={setNewStage}
                  offerMetric={stored.length > 0 && storedGuardrails.length > 0}
                />
                <div className="flex flex-wrap gap-2">
                  <button
                    type="button"
                    onClick={() => void addStage()}
                    disabled={busy}
                    className={PRIMARY}
                    data-testid="rollout-stage-add-save"
                  >
                    {pending === 'add' ? 'Adding…' : `Add stage ${stored.length + 1}`}
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setNewStage(null);
                      setProblems([]);
                    }}
                    disabled={busy}
                    className={SECONDARY}
                    data-testid="rollout-stage-add-cancel"
                  >
                    Remove stage {stored.length + 1}
                    {newStage.name.trim() ? ` (${newStage.name.trim()})` : ''}
                  </button>
                </div>
              </div>
            )}

            <OrderNotes
              triggers={
                creating
                  ? createStages.map((d) => d.trigger)
                  : [
                      ...stored.map((s) => (isEditable(s) ? draftOf(s).trigger : s.trigger_type)),
                      ...(newStage ? [newStage.trigger] : []),
                    ]
              }
            />

            {(creating || !newStage) && (
              <button
                type="button"
                onClick={() =>
                  creating
                    ? setCreateStages((list) => [...list, { ...EMPTY_STAGE }])
                    : setNewStage({ ...EMPTY_STAGE })
                }
                disabled={busy}
                className={SECONDARY}
                data-testid="rollout-stage-add"
              >
                + Add stage
              </button>
            )}
          </fieldset>

          <div className="flex flex-wrap gap-2">
            {creating ? (
              <>
                <button type="submit" disabled={busy} className={PRIMARY} data-testid="rollout-schedule-submit">
                  {pending === 'create' ? 'Creating…' : 'Create schedule'}
                </button>
                <button
                  type="button"
                  onClick={() => closeForm('create')}
                  disabled={busy}
                  className={SECONDARY}
                  data-testid="rollout-schedule-form-cancel"
                >
                  Cancel
                </button>
              </>
            ) : (
              <button
                type="button"
                onClick={() => closeForm('edit')}
                disabled={busy}
                className={SECONDARY}
                data-testid="rollout-schedule-form-done"
              >
                {unsaved ? DISCARD_AND_CLOSE : 'Done'}
              </button>
            )}
          </div>
        </form>
      )}
    </div>
  );
}
