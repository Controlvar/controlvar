/**
 * A visual experiment's breakdown by a website detail (#1545): the rows of
 * GET /results/{id}?breakdown=web_*, headed by the detail's name, each value
 * by the name the dashboard gives it, and each treatment's reading at the
 * corrected threshold. [Show only this group] shows one group's rows from the
 * breakdown already loaded, under the same exploratory note; nothing is asked
 * for again. A breakdown that compared means (a revenue, count, duration or
 * custom metric) heads its value column with the metric's per-user label and
 * shows amounts, as the other breakdowns do.
 */
import React, { useEffect, useRef, useState } from 'react';
import {
  DimensionalBreakdownResponse,
  MetricResult,
  SegmentBreakdown,
  SegmentVariantResult,
} from '@/types/results';
import { isFiniteNumber } from '@/components/results/shared/resultFormat';
import { websiteDetail, websiteValueName } from '@/utils/targetingWords';
import {
  ATTRIBUTION_CAPTION,
  ExploratoryNote,
  HteWarning,
  MEAN_BREAKDOWN_CAPTION,
  NO_ASSIGNED_USERS,
  OTHER_CAPTION,
  SegmentRows,
  SegmentTableHead,
  breakdownMeanLabel,
} from './SegmentComparisonTable';

/** The rows the API puts a visitor in when no listed value fits, or none is recorded. */
const OTHER_SEGMENT = 'other';
const UNKNOWN_SEGMENT = 'unknown';

export const WEBSITE_BREAKDOWN_COPY = {
  readingHeader: 'Reading',
  clear: 'Clear at the corrected threshold',
  notClear: 'Not clear yet',
  tooFew: 'Too few visitors',
  showOnly: 'Show only this group',
  showAll: 'Show all groups',
} as const;

/**
 * The details the script sends only when the site turns them on, with the
 * data-collect word that does it. Every other detail is sent unless the site
 * turns it off. tests/sdk-contract/visitor-attributes.json is the source; a
 * test holds this list equal to its details that are off by default.
 */
export const COLLECTED_ONLY_WHEN_ON: Record<string, string> = {
  web_landing_path: 'landing',
};

/** A website detail's name ("Device type"), or the key itself for any other. */
export function detailName(key: string): string {
  return websiteDetail(key)?.label ?? key;
}

/** A row's value as shown: `unknown` and `other` as they are, a closed value by its name. */
export function groupName(key: string, value: string): string {
  if (value === UNKNOWN_SEGMENT || value === OTHER_SEGMENT) return value;
  return websiteValueName(key, value);
}

/** What the breakdown says when no visitor has the detail. */
export function noneRecordedText(key: string): string {
  const name = detailName(key).toLowerCase();
  const word = COLLECTED_ONLY_WHEN_ON[key];
  return word === undefined
    ? `No visitor in this test has a recorded ${name}. The Controlvar script records it unless the site turns it off (data-collect).`
    : `No visitor in this test has a recorded ${name}. The Controlvar script records it only when the site turns it on (${word} in data-collect).`;
}

/** One group's heading: "Exploratory: Device type is Phone only". */
export function oneGroupHeading(key: string, value: string): string {
  return `Exploratory: ${detailName(key)} is ${groupName(key, value)} only`;
}

/** A treatment's reading at the corrected threshold; the control has none. */
export function readingText(variant: SegmentVariantResult): string {
  if (variant.is_significant) return WEBSITE_BREAKDOWN_COPY.clear;
  return isFiniteNumber(variant.p_value) ? WEBSITE_BREAKDOWN_COPY.notClear : WEBSITE_BREAKDOWN_COPY.tooFew;
}

function readingCell(variant: SegmentVariantResult): React.ReactNode {
  return (
    <span className="text-sm text-slate-800" data-testid="website-reading">
      {readingText(variant)}
    </span>
  );
}

const BUTTON =
  'ml-2 rounded border border-slate-300 bg-white px-2 py-0.5 text-xs font-medium text-slate-800 hover:bg-slate-50 focus:border-blue-500 focus:outline-none focus:ring-1 focus:ring-blue-500';

function Table({
  caption,
  dimension,
  segments,
  meanLabel,
  after,
}: {
  caption: string;
  dimension: string;
  segments: SegmentBreakdown[];
  meanLabel: string | null;
  after?: (segment: SegmentBreakdown) => React.ReactNode;
}) {
  return (
    <div className="overflow-x-auto rounded-lg border border-slate-200">
      <table className="min-w-full divide-y divide-slate-200">
        <caption className="px-4 py-2 text-left text-sm font-medium text-slate-700">{caption}</caption>
        <SegmentTableHead
          first={detailName(dimension)}
          meanLabel={meanLabel}
          scoped
          last={WEBSITE_BREAKDOWN_COPY.readingHeader}
        />
        <tbody className="divide-y divide-slate-100 bg-white">
          <SegmentRows
            segments={segments}
            rowHeaders
            label={(value) => groupName(dimension, value)}
            asMean={meanLabel !== null}
            reading={readingCell}
            after={after}
          />
        </tbody>
      </table>
    </div>
  );
}

/** The sentence under a mean breakdown's table, as the other breakdowns have it. */
function MeanCaption({ meanLabel }: { meanLabel: string | null }) {
  if (meanLabel === null) return null;
  return (
    <p className="text-xs text-slate-500" data-testid="website-mean-caption">
      {MEAN_BREAKDOWN_CAPTION}
    </p>
  );
}

export function WebsiteBreakdownTable({
  breakdown,
  metrics,
}: {
  breakdown: DimensionalBreakdownResponse;
  /** The results' metrics, to name a mean breakdown's values by the metric's type. */
  metrics?: MetricResult[];
}) {
  const { dimension, segments, is_exploratory, has_heterogeneous_effects, hte_warning } = breakdown;
  const meanLabel = breakdownMeanLabel(breakdown, metrics);
  // The index of the group shown alone, or null for every group.
  const [only, setOnly] = useState<number | null>(null);
  // The group whose button takes focus back when every group is shown again.
  const [returnTo, setReturnTo] = useState<number | null>(null);
  const headingRef = useRef<HTMLHeadingElement>(null);
  const buttons = useRef<(HTMLButtonElement | null)[]>([]);

  useEffect(() => {
    if (only !== null) headingRef.current?.focus();
  }, [only]);
  useEffect(() => {
    if (only === null && returnTo !== null) buttons.current[returnTo]?.focus();
  }, [only, returnTo]);

  const onlyUnknown = segments.length > 0 && segments.every((s) => s.segment_value === UNKNOWN_SEGMENT);
  const hasOther = segments.some((s) => s.segment_value === OTHER_SEGMENT);
  const name = detailName(dimension);
  const shown = only !== null ? segments[only] : undefined;

  if (shown !== undefined) {
    return (
      <div className="space-y-4" data-testid="website-breakdown-one-group">
        <ExploratoryNote adjustedAlpha={breakdown.adjusted_alpha} />
        <h4 ref={headingRef} tabIndex={-1} className="text-sm font-semibold text-slate-800 focus:outline-none">
          {oneGroupHeading(dimension, shown.segment_value)}
        </h4>
        <Table
          caption={`${name} is ${groupName(dimension, shown.segment_value)}: visitors and readings by variant`}
          dimension={dimension}
          segments={[shown]}
          meanLabel={meanLabel}
        />
        <MeanCaption meanLabel={meanLabel} />
        <p className="text-xs text-slate-500">{ATTRIBUTION_CAPTION}</p>
        <button
          type="button"
          className="rounded border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-800 hover:bg-slate-50 focus:border-blue-500 focus:outline-none focus:ring-1 focus:ring-blue-500"
          onClick={() => {
            setReturnTo(only);
            setOnly(null);
          }}
        >
          {WEBSITE_BREAKDOWN_COPY.showAll}
        </button>
      </div>
    );
  }

  return (
    <div className="space-y-4" data-testid="website-breakdown">
      {is_exploratory && <ExploratoryNote adjustedAlpha={breakdown.adjusted_alpha} />}
      {has_heterogeneous_effects && hte_warning && <HteWarning warning={hte_warning} />}
      {segments.length === 0 ? (
        <p className="text-sm text-slate-500">{NO_ASSIGNED_USERS}</p>
      ) : (
        <>
          {onlyUnknown && (
            <p className="text-sm text-slate-700" data-testid="website-none-recorded">
              {noneRecordedText(dimension)}
            </p>
          )}
          <Table
            caption={`${name}: visitors and readings by variant`}
            dimension={dimension}
            segments={segments}
            meanLabel={meanLabel}
            after={(segment) => {
              if (segment.segment_value === OTHER_SEGMENT) return null;
              const index = segments.indexOf(segment);
              return (
                <button
                  type="button"
                  ref={(el) => {
                    buttons.current[index] = el;
                  }}
                  className={BUTTON}
                  aria-label={`${WEBSITE_BREAKDOWN_COPY.showOnly}: ${groupName(dimension, segment.segment_value)}`}
                  onClick={() => setOnly(index)}
                >
                  {WEBSITE_BREAKDOWN_COPY.showOnly}
                </button>
              );
            }}
          />
          <MeanCaption meanLabel={meanLabel} />
          <p className="text-xs text-slate-500" data-testid="website-attribution-caption">
            {ATTRIBUTION_CAPTION}
          </p>
          {hasOther && (
            <p className="text-xs text-slate-500" data-testid="website-other-caption">
              {OTHER_CAPTION}
            </p>
          )}
        </>
      )}
    </div>
  );
}
