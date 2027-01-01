import { isApiError } from '@/services/api';
import {
  LibraryMetric,
  LibraryMetricChanges,
  LibraryMetricCreate,
  LibraryMetricField,
} from '@/services/metricLibrary';
import { MetricType, METRIC_TYPE_LABELS } from '@/types/experiments';
import {
  carriesSteps,
  definitionOf,
  FUNNEL_NOT_SAVED,
  funnelSteps,
  stepsLine,
  stepsProblem,
  stepsShown,
} from '@/utils/funnel';
import { UNREACHABLE } from '@/components/experiments/ExperimentManageSection';
import { MetricFormData } from '@/components/experiments/new/formState';
import {
  WINDOW_MAX_HOURS,
  WINDOW_MIN_HOURS,
  parseWindowHours,
  windowSpan,
  windowText,
} from '@/utils/conversionWindow';
import { demoRefusalMessage } from '@/utils/demoMode';

/**
 * The metric library pages' and picker's fixed copy and rules (#2213, beta).
 * Failures read as one of these sentences, chosen by their status alone; the
 * one sentence of the API's shown is the 409's, which names no metric.
 */
export const LIBRARY_COPY = {
  title: 'Metric library',
  intro:
    'Define a metric once and pick it when you create an experiment. Picking copies the library metric: ' +
    'changing or archiving it here later changes no experiment that already uses it.',
  refused: 'Seeing the metric library needs permission to read experiments.',
  readOnly: 'Only users who may change experiments can change the metric library.',
  readOnlyList: 'Only users who may create experiments can add to the metric library.',
  empty: 'No library metrics yet.',
  emptyArchived: 'No archived library metrics.',
  loadFailed: 'Could not load the metric library. Reload the page to try again.',
  notFound: 'This library metric no longer exists.',
  saveFailed: 'Could not save the library metric. Try again.',
  usesFailed: 'Could not load the experiments that use it.',
  noUses: 'No experiment uses this library metric.',
  nameRequired: 'Enter a name.',
  nameRefused: 'A name cannot contain < > & or a control character.',
  nameTooLong: 'A name is at most 100 characters.',
  eventRequired: 'Enter an event name.',
  eventTooLong: 'An event name is at most 100 characters.',
  windowInvalid: `The conversion window must be a whole number of hours from ${WINDOW_MIN_HOURS.toLocaleString('en-US')} to ${WINDOW_MAX_HOURS.toLocaleString('en-US')}, or blank.`,
  checkField: 'Check the highlighted field.',
  windowBlankHelp: 'Blank: an event counts however long after the assignment it comes.',
  pickerLoadFailed: 'The metric library could not be loaded. You can still add a metric by hand.',
  pickerEmpty: 'The metric library has no metrics yet.',
  linesFailed: 'The library metrics these were copied from could not be read.',
  archivedNote: 'That library metric is archived.',
  startedFixed: 'Its metrics are fixed once it starts: clone it and pick the metric again to use the new version.',
  draftRepick: 'To use the new version, remove this metric and pick it again.',
} as const;

/** The words of a picker of library metrics: the experiment editor's, or the rollout schedule form's. */
export interface LibraryPickerWords {
  /** The button that opens it. */
  open: string;
  /** Its Add button. */
  add: string;
  /** Beside Add; it describes the select. */
  note: string;
  loadFailed: string;
  empty: string;
  /** The library has metrics, and the picker offers none of them. */
  noneOffered: string;
}

/** The experiment editor's picker, which offers every library metric that is not archived. */
export const EXPERIMENT_PICKER_WORDS: LibraryPickerWords = {
  open: 'Add a metric from the library',
  add: 'Add',
  note: 'Adding copies it into this experiment.',
  loadFailed: LIBRARY_COPY.pickerLoadFailed,
  empty: LIBRARY_COPY.pickerEmpty,
  noneOffered: LIBRARY_COPY.pickerEmpty,
};

/** The rollout schedule form's picker, beside "+ Add guardrail". */
export const ROLLOUT_PICKER_WORDS: LibraryPickerWords = {
  open: 'Fill a guardrail from the library',
  add: 'Add from library',
  note: 'Lists conversion metrics with no conversion window. Adding fills a new guardrail: set its threshold.',
  loadFailed: "The metric library could not be loaded. You can still type a guardrail's name and event.",
  empty: LIBRARY_COPY.pickerEmpty,
  noneOffered:
    'No library metric can fill a guardrail: a guardrail takes a conversion metric with no conversion window.',
};

/** The line under a guardrail a pick from the library filled. */
export function fromLibraryLine(name: string): string {
  return `From the library: ${name}.`;
}

/** The `detail.code` of the 409 for a name another library metric has. */
export const NAME_TAKEN_CODE = 'library_metric_name_taken';

/** The API's limits (`LibraryMetricCreate`). */
export const LIBRARY_NAME_MAX = 100;
export const LIBRARY_EVENT_MAX = 100;

/** The Active | Archived filter. */
export type LibraryFilter = 'active' | 'archived';

// --- sentences with a count or a name -----------------------------------------

export function experimentsCount(n: number): string {
  return `${n.toLocaleString('en-US')} ${n === 1 ? 'experiment' : 'experiments'}`;
}

/** The link's text in the list: "Used by 3 experiments", never "3". */
export function usedByText(n: number): string {
  return `Used by ${experimentsCount(n)}`;
}

/** The save confirmation, asked only when an experiment uses the library metric. */
export function saveConfirm(name: string, uses: number): string {
  const keep =
    uses === 1 ? 'The 1 experiment that uses it keeps' : `The ${experimentsCount(uses)} that use it keep`;
  return (
    `Save changes to “${name}”? ${keep} its own copy, and results do not change. ` +
    'Experiments that pick it from now on get the new version.'
  );
}

export function archiveConfirm(name: string, uses: number): string {
  if (uses === 0) return `Archive “${name}”? It leaves the picker. You can restore it.`;
  const keep =
    uses === 1 ? 'The 1 experiment that uses it keeps' : `The ${experimentsCount(uses)} that use it keep`;
  return `Archive “${name}”? It leaves the picker. ${keep} its copy and results. You can restore it.`;
}

export function restoreConfirm(name: string): string {
  return `Restore “${name}”? It returns to the picker.`;
}

// --- the fields -----------------------------------------------------------------

/** The copied fields that decide how a metric is measured: a name or description alone differs nothing. */
export const MEASURING_FIELDS: LibraryMetricField[] = [
  'event_name',
  'metric_type',
  'definition',
  'lower_is_better',
  'conversion_window_hours',
];

const FIELD_WORDS: Record<LibraryMetricField, string> = {
  name: 'name',
  description: 'description',
  event_name: 'event name',
  metric_type: 'type',
  definition: 'definition',
  lower_is_better: 'lower is better',
  conversion_window_hours: 'conversion window',
};

export function fieldWords(field: string): string {
  return FIELD_WORDS[field as LibraryMetricField] ?? field;
}

/** The server's `differing_fields`, narrowed to the measuring fields, in the order the server gave. */
export function measuringDiffs(differing: readonly string[]): LibraryMetricField[] {
  return MEASURING_FIELDS.filter((field) => differing.includes(field));
}

/** A measuring field's value in words, for "library: x, here: y". */
export function valueWords(field: LibraryMetricField, value: unknown): string {
  switch (field) {
    case 'metric_type':
      return METRIC_TYPE_LABELS[value as MetricType] ?? String(value);
    case 'lower_is_better':
      return value === true ? 'yes' : 'no';
    case 'conversion_window_hours':
      return typeof value === 'number' ? windowText(value) : 'none';
    case 'definition': {
      const steps = funnelSteps(value);
      if (steps) return stepsLine(steps);
      // A ratio's, which this dashboard does not show: that there is one, never its parts.
      return value === null || value === undefined ? 'none' : 'set through the API';
    }
    default:
      return value === null || value === undefined || value === '' ? 'none' : String(value);
  }
}

/** The type's hint is the editor's own (`METRIC_TYPE_HINTS`); the window's help ends differently here. */
export function libraryWindowHelp(hours: number): string {
  return `Counts events in the ${windowSpan(hours)} from a user's assignment. Each experiment that picks it keeps its own copy.`;
}

/**
 * What a row of the editor changed since it was picked, as the field words, in
 * the editor's order: the four measuring fields (a rename adds nothing), a
 * funnel's steps in place of its event name. A window that cannot be read as
 * hours is a change.
 */
export function changedHere(row: MetricFormData): string[] {
  const picked = row.fromLibrary;
  if (!picked) return [];
  const changed: string[] = [];
  if (row.metric_type === 'funnel' && picked.metric_type === 'funnel') {
    if (!carriesSteps(definitionOf(stepsShown(row.steps, row.event_name)), picked.definition)) changed.push('steps');
  } else if (row.event_name.trim() !== picked.event_name.trim()) changed.push(FIELD_WORDS.event_name);
  if (row.metric_type !== picked.metric_type) changed.push(FIELD_WORDS.metric_type);
  if ((row.lower_is_better === true) !== picked.lower_is_better) changed.push(FIELD_WORDS.lower_is_better);
  const typed = parseWindowHours(row.conversion_window_text);
  if (!typed.ok || typed.hours !== picked.conversion_window_hours)
    changed.push(FIELD_WORDS.conversion_window_hours);
  return changed;
}

/**
 * Whether a library metric is already a row of the experiment: its trimmed name
 * equals a row's trimmed name, exactly, case included (the API compares an
 * experiment's metric names exactly, so `Revenue` and `revenue` are two).
 */
export function alreadyAdded(libraryName: string, rows: readonly { name: string }[]): boolean {
  const wanted = libraryName.trim();
  return rows.some((row) => row.name.trim() === wanted);
}

// --- the form's draft -----------------------------------------------------------

export interface LibraryDraft {
  name: string;
  description: string;
  event_name: string;
  metric_type: MetricType;
  lower_is_better: boolean;
  /** The window as typed: blank is none. */
  window: string;
  /** A funnel's steps as typed (beta, #2599); absent until some are. Read only while the type is funnel. */
  steps?: string[];
}

export const NEW_LIBRARY_DRAFT: LibraryDraft = {
  name: '',
  description: '',
  event_name: '',
  metric_type: 'conversion',
  lower_is_better: false,
  window: '',
};

export function draftOf(metric: LibraryMetric): LibraryDraft {
  const steps = funnelSteps(metric.definition);
  return {
    ...(steps ? { steps } : {}),
    name: metric.name,
    description: metric.description ?? '',
    event_name: metric.event_name,
    metric_type: metric.metric_type,
    lower_is_better: metric.lower_is_better,
    window: metric.conversion_window_hours === null ? '' : String(metric.conversion_window_hours),
  };
}

/** The form's fields, in the order a refusal focuses them. */
export const LIBRARY_FIELD_ORDER: LibraryMetricField[] = [
  'name',
  'description',
  'event_name',
  'metric_type',
  'definition',
  'lower_is_better',
  'conversion_window_hours',
];

export type FieldProblems = Partial<Record<LibraryMetricField, string>>;

/**
 * What stops a draft before any request. The name rule is the API's (1 to 100
 * characters, no control character, none of `<`, `>` and `&`, not only
 * spaces); the text says only what is refused. A name another library metric
 * has is the API's to refuse: only it knows, and it answers 409.
 */
export function draftProblems(draft: LibraryDraft): FieldProblems {
  const found: FieldProblems = {};
  const name = draft.name;
  if (name.trim() === '') found.name = LIBRARY_COPY.nameRequired;
  else if (name.length > LIBRARY_NAME_MAX) found.name = LIBRARY_COPY.nameTooLong;
  // eslint-disable-next-line no-control-regex
  else if (/[<>&\u0000-\u001f\u007f-\u009f]/.test(name)) found.name = LIBRARY_COPY.nameRefused;
  const funnel = funnelOf(draft);
  if (funnel) {
    // A funnel's event name is its first step's (#2599): the steps are what is checked.
    const problem = stepsProblem(funnel.steps);
    if (problem) found.definition = `${problem.message.charAt(0).toUpperCase()}${problem.message.slice(1)}`;
  } else if (draft.event_name.trim() === '') found.event_name = LIBRARY_COPY.eventRequired;
  else if (draft.event_name.trim().length > LIBRARY_EVENT_MAX) found.event_name = LIBRARY_COPY.eventTooLong;
  if (!parseWindowHours(draft.window).ok) found.conversion_window_hours = LIBRARY_COPY.windowInvalid;
  return found;
}

/** The definition a draft of a funnel sends (#2599), or null for any other type. */
function funnelOf(draft: LibraryDraft): { steps: string[] } | null {
  return draft.metric_type === 'funnel' ? definitionOf(stepsShown(draft.steps, draft.event_name)) : null;
}

/** The step a refused draft's `definition` problem is about, from 0. */
export function problemStep(draft: LibraryDraft): number {
  return stepsProblem(funnelOf(draft)?.steps ?? [])?.step ?? 0;
}

/**
 * The echo check of a funnel's steps (#2599): the sentence to show when the
 * answer does not carry the steps sent, or null.
 */
export function stepsNotSaved(sent: { definition?: { steps: string[] } }, answered: LibraryMetric): string | null {
  return sent.definition && !carriesSteps(sent.definition, answered.definition) ? FUNNEL_NOT_SAVED : null;
}

/** The first refused field, in the form's order. */
export function firstProblem(problems: FieldProblems): LibraryMetricField | null {
  return LIBRARY_FIELD_ORDER.find((field) => problems[field] !== undefined) ?? null;
}

/** The create body: a blank description and a blank window are left out. */
export function createBody(draft: LibraryDraft): LibraryMetricCreate {
  const body: LibraryMetricCreate = {
    name: draft.name.trim(),
    event_name: draft.event_name.trim(),
    metric_type: draft.metric_type,
    lower_is_better: draft.lower_is_better,
  };
  if (draft.description !== '') body.description = draft.description;
  const funnel = funnelOf(draft);
  if (funnel) {
    body.definition = funnel;
    body.event_name = funnel.steps[0];
  }
  const typed = parseWindowHours(draft.window);
  if (typed.ok && typed.hours !== null) body.conversion_window_hours = typed.hours;
  return body;
}

/** The change body: exactly the fields that changed; a blank description or window sends null. */
export function changesBody(metric: LibraryMetric, draft: LibraryDraft): LibraryMetricChanges {
  const changes: LibraryMetricChanges = {};
  if (draft.name.trim() !== metric.name) changes.name = draft.name.trim();
  if (draft.description !== (metric.description ?? ''))
    changes.description = draft.description === '' ? null : draft.description;
  const funnel = funnelOf(draft);
  const eventName = funnel ? funnel.steps[0] : draft.event_name.trim();
  if (eventName !== metric.event_name) changes.event_name = eventName;
  if (funnel && !carriesSteps(funnel, metric.definition)) changes.definition = funnel;
  if (draft.metric_type !== metric.metric_type) changes.metric_type = draft.metric_type;
  if (draft.lower_is_better !== metric.lower_is_better) changes.lower_is_better = draft.lower_is_better;
  const typed = parseWindowHours(draft.window);
  if (typed.ok && typed.hours !== metric.conversion_window_hours) changes.conversion_window_hours = typed.hours;
  return changes;
}

// --- failures ---------------------------------------------------------------------

export type LibraryAction = 'list' | 'load' | 'uses' | 'save' | 'archive' | 'restore';

const ACTION_COPY: Record<LibraryAction, Record<number, string> & { fallback: string }> = {
  list: { 403: LIBRARY_COPY.refused, fallback: LIBRARY_COPY.loadFailed },
  load: {
    403: LIBRARY_COPY.refused,
    404: LIBRARY_COPY.notFound,
    fallback: LIBRARY_COPY.loadFailed,
  },
  uses: {
    403: LIBRARY_COPY.refused,
    404: LIBRARY_COPY.notFound,
    fallback: LIBRARY_COPY.usesFailed,
  },
  save: {
    403: LIBRARY_COPY.readOnly,
    404: LIBRARY_COPY.notFound,
    fallback: LIBRARY_COPY.saveFailed,
  },
  archive: {
    403: LIBRARY_COPY.readOnly,
    404: LIBRARY_COPY.notFound,
    fallback: LIBRARY_COPY.saveFailed,
  },
  restore: {
    403: LIBRARY_COPY.readOnly,
    404: LIBRARY_COPY.notFound,
    fallback: LIBRARY_COPY.saveFailed,
  },
};

/**
 * The fixed sentence for a failed call, chosen by its status. A demo refusal
 * shows the API's own sentence; so does the 409 for a name another library
 * metric has, which the API words without naming it.
 */
export function libraryErrorCopy(action: LibraryAction, err: unknown): string {
  if (!isApiError(err)) return ACTION_COPY[action].fallback;
  if (err.timedOut) return err.message;
  if (err.status === 0) return UNREACHABLE;
  const demo = demoRefusalMessage(err);
  if (demo) return demo;
  if (err.status === 409 && err.code === NAME_TAKEN_CODE && (action === 'save' || action === 'restore'))
    return err.message;
  return ACTION_COPY[action][err.status] ?? ACTION_COPY[action].fallback;
}

/** Whether a failure is the role refusal (403), which the pages show as the refused notice. */
export function isRefusal(err: unknown): boolean {
  return isApiError(err) && err.status === 403 && err.code === undefined;
}

/**
 * A 422's refusals, by the field they name (`loc`'s last item): the API's own
 * sentence for each, which says what is refused. Empty when the answer names
 * no field of the form.
 */
export function fieldRefusals(err: unknown): FieldProblems {
  const found: FieldProblems = {};
  if (!isApiError(err) || err.status !== 422 || !Array.isArray(err.detail)) return found;
  for (const item of err.detail as unknown[]) {
    if (!item || typeof item !== 'object') continue;
    const rec = item as Record<string, unknown>;
    const loc = Array.isArray(rec.loc) ? rec.loc : [];
    // A step's refusal names the step inside the definition (#2599).
    const field = loc.includes('definition') ? 'definition' : loc[loc.length - 1];
    if (typeof field !== 'string' || !LIBRARY_FIELD_ORDER.includes(field as LibraryMetricField)) continue;
    const key = field as LibraryMetricField;
    if (found[key] === undefined && typeof rec.msg === 'string' && rec.msg !== '') found[key] = rec.msg;
  }
  return found;
}
