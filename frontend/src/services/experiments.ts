import {
  Experiment,
  ExperimentDesignUpdate,
  ExperimentListResponse,
  CreateExperimentRequest,
  ExperimentStatus,
} from '@/types/experiments';
import { CorrectionMethod } from '@/types/results';
import { apiFetch } from '@/services/api';

/**
 * Query parameters accepted by `GET /api/v1/experiments/`
 * (`status_filter`, `skip`, `limit`, `search`, `sort_by`, `sort_order`).
 */
export interface ExperimentListParams {
  status?: ExperimentStatus;
  skip?: number;
  limit?: number;
  search?: string;
  sort_by?: 'created_at' | 'updated_at' | 'name' | 'status';
  sort_order?: 'asc' | 'desc';
}

/**
 * Query for `GET /api/v1/experiments/analysis/sample-size`. Rates are
 * fractions (0.12, not 12) and `minimum_detectable_effect` is RELATIVE: 0.05
 * compares 12% with 12.6%, not with 17%.
 */
export interface SampleSizeQuery {
  baseline_rate: number;
  minimum_detectable_effect: number;
  statistical_power: number;
  significance_level: number;
  variant_count: number;
  /**
   * The experiment's correction, always sent (`none` included). With
   * `bonferroni` or `benjamini_hochberg` the endpoint plans each comparison
   * with the control at `significance_level / (variant_count - 1)`.
   */
  correction_method: CorrectionMethod;
  /** Users per day; the duration is estimated only when this and `traffic_allocation` are both sent. */
  daily_traffic?: number;
  /** Fraction (0, 1] of `daily_traffic` that enters the experiment. */
  traffic_allocation?: number;
}

export interface SampleSizeEstimate {
  baseline_rate: number;
  minimum_detectable_effect: number;
  statistical_power: number;
  /** The significance level sent (1 - the confidence level), before any correction. */
  significance_level: number;
  is_one_sided: boolean;
  /**
   * The correction as sent, the number of comparisons with the control, and
   * the significance each comparison is planned at (#820). Optional: an older
   * API ignores `correction_method` and answers without them.
   */
  correction_method?: CorrectionMethod;
  comparisons?: number;
  alpha?: number;
  samples_per_variant: number;
  total_samples: number;
  estimated_duration_days: { days: number; weeks: number; months: number } | null;
  notes: string | null;
}

/**
 * The body of a details edit: the changed subset of these three fields and
 * nothing else. The update route replaces variants and metrics wholesale when
 * a request carries them, so this type has no room for either.
 */
export interface ExperimentDetailsUpdate {
  name?: string;
  description?: string | null;
  hypothesis?: string | null;
}

/** Options for `ExperimentsService.create`. */
export interface CreateOptions {
  /** Default true: a 401 sends the browser to the login page. */
  redirectOn401?: boolean;
}

/**
 * The body of a draft's schedule change (#1454): only the dates that changed.
 * Each is an instant with a `Z` (`Date.toISOString()`), or null to clear it.
 * A date the body leaves out is kept as stored. `time_zone` is never sent:
 * an instant with an offset does not need it, and the API refuses a zone
 * name it does not know.
 */
export interface ExperimentScheduleUpdate {
  start_date?: string | null;
  end_date?: string | null;
}

/** The page size `listAllPages` reads the experiment list in. */
export const EXPERIMENT_LIST_PAGE = 100;

/** The most pages `listAllPages` reads, so a server that never answers a short page still ends the read. */
const EXPERIMENT_LIST_MAX_PAGES = 10000;

const BASE = '/api/v1/experiments';

export const ExperimentsService = {
  async list(params?: ExperimentListParams): Promise<ExperimentListResponse> {
    return apiFetch<ExperimentListResponse>(BASE, {
      query: {
        status_filter: params?.status,
        skip: params?.skip,
        limit: params?.limit,
        search: params?.search,
        sort_by: params?.sort_by,
        sort_order: params?.sort_order,
      },
    });
  },

  /**
   * Every experiment that matches `params`, as one list response, in the
   * API's order (newest first unless `sort_by`/`sort_order` say otherwise).
   * The list is read in pages of {@link EXPERIMENT_LIST_PAGE}, one after
   * another, stopping at the first page shorter than that. `total` is the
   * last page's.
   *
   * A page that fails fails the read: the promise rejects with that page's
   * error, and the experiments of the pages before it are dropped, never
   * returned as if they were the whole list.
   */
  async listAllPages(params: Omit<ExperimentListParams, 'skip' | 'limit'> = {}): Promise<ExperimentListResponse> {
    const items: Experiment[] = [];
    for (let page = 0; ; page += 1) {
      const res = await ExperimentsService.list({ ...params, skip: page * EXPERIMENT_LIST_PAGE, limit: EXPERIMENT_LIST_PAGE });
      const got = res.items ?? [];
      items.push(...got);
      if (got.length < EXPERIMENT_LIST_PAGE || page + 1 >= EXPERIMENT_LIST_MAX_PAGES) {
        return { ...res, items, skip: 0, limit: items.length };
      }
    }
  },

  async get(id: string): Promise<Experiment> {
    return apiFetch<Experiment>(`${BASE}/${id}`);
  },

  /**
   * `POST /api/v1/experiments`. Pass `redirectOn401: false` to get the 401 as
   * an error instead of being sent to the login page; `/experiments/new` does,
   * so an expired session never costs the answers on screen.
   */
  async create(data: CreateExperimentRequest, options: CreateOptions = {}): Promise<Experiment> {
    return apiFetch<Experiment>(BASE, { method: 'POST', json: data, ...options });
  },

  /**
   * The users needed per variant, and the days that takes when daily traffic
   * is given. Advisory: nothing is stored. A 401 here does not send the user
   * to the login page, so an estimate never costs them the answers on screen.
   */
  async estimateSampleSize(query: SampleSizeQuery): Promise<SampleSizeEstimate> {
    return apiFetch<SampleSizeEstimate>(`${BASE}/analysis/sample-size`, {
      query: {
        baseline_rate: query.baseline_rate,
        minimum_detectable_effect: query.minimum_detectable_effect,
        statistical_power: query.statistical_power,
        significance_level: query.significance_level,
        variant_count: query.variant_count,
        correction_method: query.correction_method,
        daily_traffic: query.daily_traffic,
        traffic_allocation: query.traffic_allocation,
      },
      redirectOn401: false,
    });
  },

  async update(id: string, data: Partial<Experiment>): Promise<Experiment> {
    return apiFetch<Experiment>(`${BASE}/${id}`, { method: 'PUT', json: data });
  },

  /**
   * `PUT /api/v1/experiments/{id}` with only name, description and hypothesis.
   * The API accepts it on a DRAFT experiment; outside DRAFT it answers 400
   * to everyone but a superuser.
   */
  async updateDetails(id: string, body: ExperimentDetailsUpdate): Promise<Experiment> {
    return apiFetch<Experiment>(`${BASE}/${id}`, { method: 'PUT', json: body });
  },

  /**
   * `PUT /api/v1/experiments/{id}` with exactly `{variants, metrics}`, both
   * complete. The API replaces both lists in one commit, on a DRAFT
   * experiment only (400 otherwise, for every role); `buildDesignPayload`
   * builds the body.
   */
  async updateDesign(id: string, body: ExperimentDesignUpdate): Promise<Experiment> {
    return apiFetch<Experiment>(`${BASE}/${id}`, { method: 'PUT', json: body });
  },

  /**
   * `POST /api/v1/experiments/{id}/clone`, with no body. The answer is the new
   * experiment: a DRAFT named "Copy of …", with a key of its own, owned by the
   * caller. It needs READ on the source and CREATE on experiments (ADMIN or
   * DEVELOPER, or a custom role or grant).
   */
  async clone(id: string): Promise<Experiment> {
    return apiFetch<Experiment>(`${BASE}/${id}/clone`, { method: 'POST' });
  },

  // The route requires `experiment_key`, which must equal the experiment id
  // (a confirmation that the caller means this experiment). Only a DRAFT
  // experiment can be deleted.
  async delete(id: string): Promise<void> {
    await apiFetch<void>(`${BASE}/${id}`, {
      method: 'DELETE',
      query: { experiment_key: id },
    });
  },

  // Lifecycle transitions — each returns the updated experiment.
  // start: draft|paused → active; pause: active → paused;
  // complete: active|paused → completed; archive: any non-archived → archived;
  // unarchive (beta): archived, with a start date and a past end date → completed.
  //
  // start's `designEtag` (#1545): a visual draft starts only as the version
  // the page showed, so the page sends that version's `design_etag` and the
  // API answers 409 if the stored design has changed since. With no etag the
  // request has no body, as for every other experiment.
  async start(id: string, designEtag?: string): Promise<Experiment> {
    if (designEtag === undefined) return apiFetch<Experiment>(`${BASE}/${id}/start`, { method: 'POST' });
    return apiFetch<Experiment>(`${BASE}/${id}/start`, { method: 'POST', json: { design_etag: designEtag } });
  },

  async pause(id: string): Promise<Experiment> {
    return apiFetch<Experiment>(`${BASE}/${id}/pause`, { method: 'POST' });
  },

  async complete(id: string): Promise<Experiment> {
    return apiFetch<Experiment>(`${BASE}/${id}/complete`, { method: 'POST' });
  },

  async archive(id: string): Promise<Experiment> {
    return apiFetch<Experiment>(`${BASE}/${id}/archive`, { method: 'POST' });
  },

  async unarchive(id: string): Promise<Experiment> {
    return apiFetch<Experiment>(`${BASE}/${id}/unarchive`, { method: 'POST' });
  },

  /**
   * `PUT /api/v1/experiments/{id}/schedule`. On a DRAFT, `start_date` and
   * `end_date` are when the scheduler starts and completes it; a date the
   * body leaves out is kept, and null clears it. The answer is the
   * experiment. On a PAUSED experiment the API reads `start_date` as a
   * resume time instead, stored as `resume_at`; a null one cancels it.
   */
  async schedule(id: string, body: ExperimentScheduleUpdate): Promise<Experiment> {
    return apiFetch<Experiment>(`${BASE}/${id}/schedule`, { method: 'PUT', json: body });
  },

  /**
   * `POST /api/v1/experiments/{id}/metadata` (#2274). The body is a JSON
   * object whose keys are merged into the stored metadata: a key the body
   * leaves out is kept. The dashboard sends `notes` and `learnings`. The
   * answer is the experiment, without its owner's name.
   */
  async updateMetadata(id: string, body: Record<string, unknown>): Promise<Experiment> {
    return apiFetch<Experiment>(`${BASE}/${id}/metadata`, { method: 'POST', json: body });
  },
};
