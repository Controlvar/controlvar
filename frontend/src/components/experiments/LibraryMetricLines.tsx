import React, { useEffect, useMemo, useState } from 'react';
import Link from 'next/link';
import { LibraryMetric, LibraryMetricUse, MetricLibraryService } from '@/services/metricLibrary';
import { Experiment, ExperimentMetric } from '@/types/experiments';
import { LIBRARY_COPY, fieldWords, isRefusal, measuringDiffs, valueWords } from '@/utils/metricLibrary';

/** What the experiment page learned about the library metrics its metrics were copied from. */
export type LibraryLinks =
  | { kind: 'none' }
  | { kind: 'failed' }
  | { kind: 'loaded'; uses: LibraryMetricUse[]; library: Record<string, LibraryMetric> };

/** The experiment's metrics that carry a link. */
function linkedMetrics(experiment: Experiment | null): ExperimentMetric[] {
  return (experiment?.metrics ?? []).filter((metric) => !!metric.library_metric_id);
}

/**
 * Reads the library once for the whole experiment page (#2213, beta): one
 * `GET /uses?experiment_id=` and one `GET /{id}` per distinct library metric
 * its metrics link to. An experiment with no linked metric makes no request.
 * A failed read shows nothing but one quiet sentence, and a refused read (a
 * role that may not read the library) shows nothing at all.
 */
export function useLibraryLinks(experiment: Experiment | null): LibraryLinks {
  const [links, setLinks] = useState<LibraryLinks>({ kind: 'none' });
  const experimentId = experiment?.id ?? null;
  // What decides a read: which metrics are linked to what, not the experiment object.
  const key = linkedMetrics(experiment)
    .map((metric) => `${metric.id}:${metric.library_metric_id}`)
    .join(',');

  useEffect(() => {
    if (experimentId === null || key === '') {
      setLinks({ kind: 'none' });
      return;
    }
    const ids = Array.from(new Set(key.split(',').map((pair) => pair.slice(pair.indexOf(':') + 1))));
    let current = true;
    Promise.all([
      MetricLibraryService.uses({ experimentId }),
      ...ids.map((id) => MetricLibraryService.get(id)),
    ]).then(
      ([uses, ...found]) => {
        if (!current) return;
        const library: Record<string, LibraryMetric> = {};
        for (const metric of found) library[metric.id] = metric;
        setLinks({ kind: 'loaded', uses: Array.isArray(uses?.items) ? uses.items : [], library });
      },
      (err) => {
        if (current) setLinks(isRefusal(err) ? { kind: 'none' } : { kind: 'failed' });
      },
    );
    return () => {
      current = false;
    };
  }, [experimentId, key]);

  return links;
}

/**
 * The library lines of one metric row on the experiment page: "From the
 * library: <current name>" (a link) and, when the library metric has since
 * changed in a field that decides how a metric is measured, which fields and
 * both values. Shown only for a metric that has a link; the differing fields
 * are the server's `differing_fields`, never a comparison made here.
 */
export function LibraryMetricLines({
  metric,
  experiment,
  links,
}: {
  metric: ExperimentMetric;
  experiment: Experiment;
  links: LibraryLinks;
}) {
  const linkId = metric.library_metric_id;
  const firstLinked = useMemo(() => linkedMetrics(experiment)[0]?.id, [experiment]);
  if (!linkId) return null;
  if (links.kind === 'none') return null;
  if (links.kind === 'failed') {
    // One quiet sentence for the page, on its first linked row.
    return metric.id === firstLinked ? (
      <p className="mt-1 text-xs text-slate-600" data-testid="library-lines-failed">
        {LIBRARY_COPY.linesFailed}
      </p>
    ) : null;
  }
  const library = links.library[linkId];
  if (!library) return null;
  const use = links.uses.find((u) => u.metric_id === metric.id);
  const differs = use ? measuringDiffs(use.differing_fields) : [];
  const own: Record<string, unknown> = {
    event_name: metric.event_name,
    metric_type: metric.metric_type,
    definition: metric.definition,
    lower_is_better: metric.lower_is_better === true,
    conversion_window_hours: metric.conversion_window_hours ?? null,
  };
  const theirs: Record<string, unknown> = {
    event_name: library.event_name,
    metric_type: library.metric_type,
    definition: library.definition,
    lower_is_better: library.lower_is_better,
    conversion_window_hours: library.conversion_window_hours,
  };
  return (
    <div className="mt-1 space-y-0.5 text-xs text-slate-600" data-testid="library-metric-lines">
      <p data-testid="library-metric-provenance">
        From the library:{' '}
        <Link href={`/experiments/metric-library/${library.id}`} className="text-blue-700 underline">
          {library.name}
        </Link>
        {library.archived && <span data-testid="library-metric-archived-note"> {LIBRARY_COPY.archivedNote}</span>}
      </p>
      {differs.length > 0 && (
        <p data-testid="library-metric-differs">
          The library metric has changed since:{' '}
          {differs
            .map(
              (field) =>
                `${fieldWords(field)} (library: ${valueWords(field, theirs[field])}, here: ${valueWords(field, own[field])})`,
            )
            .join('; ')}
          . {experiment.status === 'draft' ? LIBRARY_COPY.draftRepick : LIBRARY_COPY.startedFixed}
        </p>
      )}
    </div>
  );
}
