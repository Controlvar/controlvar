/**
 * Metric library API client (#2213, beta): a metric defined once, to be
 * copied into experiments. Picking a library metric copies it; nothing here
 * changes an experiment.
 *
 * The routes use the EXPERIMENT permissions, as segments do: every role that
 * reads experiments lists and reads them, ADMIN and DEVELOPER (or a custom
 * role or grant) create and change them. There is no DELETE: a library metric
 * is archived and restored with PATCH. Collection URLs have no trailing slash
 * (`/api/v1/metric-library`); with one the API answers 307.
 */
import { apiFetch } from '@/services/api';
import { FunnelDefinition, MetricDefinition, MetricType } from '@/types/experiments';

/** `LibraryMetricResponse`. */
export interface LibraryMetric {
  id: string;
  name: string;
  description: string | null;
  event_name: string;
  metric_type: MetricType;
  lower_is_better: boolean;
  /** Whole hours, 1 to 8,760, or null for none. */
  conversion_window_hours: number | null;
  /** Beta (#2599): the delay and the lookback, whole hours, or null; absent from an older server. */
  delay_hours?: number | null;
  lookback_hours?: number | null;
  /** Beta (#2599): `metric_definition_lost`, or null. */
  unavailable_reason?: string | null;
  /** Beta (#2599): a ratio's numerator and denominator, or a funnel's steps; null for any other type. */
  definition?: MetricDefinition | null;
  archived: boolean;
  archived_at: string | null;
  /** How many experiments, in any status, have a metric copied from it. */
  experiment_count: number;
  created_at: string;
  updated_at: string;
}

/** `LibraryMetricList`: `total` is how many match, which can exceed `items`. */
export interface LibraryMetricList {
  items: LibraryMetric[];
  total: number;
}

/** The fields an experiment's metric copies from a library metric, in the API's order. */
export type LibraryMetricField =
  | 'name'
  | 'description'
  | 'event_name'
  | 'metric_type'
  | 'definition'
  | 'lower_is_better'
  | 'conversion_window_hours';

/** `LibraryMetricUse`: an experiment's metric copied from a library metric. */
export interface LibraryMetricUse {
  experiment_id: string;
  experiment_name: string;
  experiment_status: string;
  metric_id: string;
  metric_name: string;
  library_metric_id: string;
  /** The copied fields whose value the metric no longer shares with the library metric. */
  differing_fields: string[];
}

/** `LibraryMetricUses`: at most 1000, and how many there are. */
export interface LibraryMetricUses {
  items: LibraryMetricUse[];
  total: number;
}

/** `LibraryMetricCreate`. */
export interface LibraryMetricCreate {
  name: string;
  description?: string;
  event_name: string;
  metric_type: MetricType;
  lower_is_better: boolean;
  conversion_window_hours?: number;
  /** Beta (#2599): a funnel's steps; sent only for a funnel. */
  definition?: FunnelDefinition;
}

/**
 * `LibraryMetricUpdate`: a field left out is kept; null clears `description`
 * and `conversion_window_hours` and is refused for the others.
 */
export interface LibraryMetricChanges {
  name?: string;
  description?: string | null;
  event_name?: string;
  metric_type?: MetricType;
  lower_is_better?: boolean;
  conversion_window_hours?: number | null;
  /** Beta (#2599): a funnel's steps, all of them. A change of type drops the stored ones. */
  definition?: FunnelDefinition;
  archived?: boolean;
}

/** The most the API answers for one list (`limit` is 1 to 500). */
export const LIBRARY_PAGE = 500;

const BASE = '/api/v1/metric-library';

export const MetricLibraryService = {
  /** `GET /api/v1/metric-library`, by name; archived ones only when asked for. */
  async list(includeArchived: boolean): Promise<LibraryMetricList> {
    return apiFetch<LibraryMetricList>(BASE, {
      query: { include_archived: includeArchived, limit: LIBRARY_PAGE },
    });
  },

  /** `GET /api/v1/metric-library/{id}`: archived or not. */
  async get(id: string): Promise<LibraryMetric> {
    return apiFetch<LibraryMetric>(`${BASE}/${id}`);
  },

  /** `POST /api/v1/metric-library`. */
  async create(body: LibraryMetricCreate): Promise<LibraryMetric> {
    return apiFetch<LibraryMetric>(BASE, { method: 'POST', json: body });
  },

  /** `PATCH /api/v1/metric-library/{id}` with the changed fields only. */
  async update(id: string, changes: LibraryMetricChanges): Promise<LibraryMetric> {
    return apiFetch<LibraryMetric>(`${BASE}/${id}`, {
      method: 'PATCH',
      json: changes,
    });
  },

  /**
   * `GET /api/v1/metric-library/uses` with exactly one of the two ids: the
   * experiments' metrics copied from a library metric, or one experiment's
   * metrics copied from any.
   */
  async uses(which: { libraryMetricId: string } | { experimentId: string }): Promise<LibraryMetricUses> {
    return apiFetch<LibraryMetricUses>(`${BASE}/uses`, {
      query: {
        library_metric_id: 'libraryMetricId' in which ? which.libraryMetricId : undefined,
        experiment_id: 'experimentId' in which ? which.experimentId : undefined,
      },
    });
  },
};
