/**
 * The Breakdowns tab of a revenue, count, duration or custom metric shows
 * amounts per user (#2214): the breakdown says `analysis: "mean"` and names
 * its metric (`metric_id`), and each row's `mean` is the mean per assigned
 * user. The table finds the metric among the results' metrics by id and heads
 * the column with its per-user label ("Revenue per user"), with "Mean per
 * user" when none matches. Without `analysis` (a conversion metric, or a
 * server older than the field) the table is as before; the literal below was
 * read from it before.
 */
import React from 'react';
import { render, screen } from '@testing-library/react';
import axe from 'axe-core';
import {
  MEAN_BREAKDOWN_CAPTION,
  SegmentComparisonTable,
  breakdownMeanLabel,
} from '@/components/results/Breakdowns/SegmentComparisonTable';
import { DimensionalBreakdownResponse, MetricResult, SegmentVariantResult } from '@/types/results';

const row = (
  id: string,
  name: string,
  isControl: boolean,
  mean: number,
  extra: Partial<SegmentVariantResult> = {},
): SegmentVariantResult => ({
  variant_id: id,
  variant_name: name,
  is_control: isControl,
  sample_size: 1000,
  conversions: 100,
  mean,
  confidence_interval: null,
  p_value: null,
  is_significant: false,
  ...extra,
});

/** The same share of buyers everywhere; ios means 6.00 and 7.80, web 4.00 and 5.20. */
const meanBreakdown: DimensionalBreakdownResponse = {
  dimension: 'platform',
  metric_id: 'm-revenue',
  analysis: 'mean',
  is_exploratory: true,
  adjusted_alpha: 0.025,
  has_heterogeneous_effects: false,
  hte_warning: null,
  segments: [
    {
      segment_value: 'ios',
      sample_size: 2000,
      variants: [
        row('c', 'Control', true, 6, { confidence_interval: [4.72, 7.28] }),
        row('t', 'Treatment', false, 7.8, { p_value: 0.0541, confidence_interval: [6.14, 9.46] }),
      ],
    },
    {
      segment_value: 'web',
      sample_size: 2000,
      variants: [
        row('c', 'Control', true, 4),
        row('t', 'Treatment', false, 5.2, { p_value: 0.0541 }),
      ],
    },
  ],
};

/** A conversion breakdown as the server sent it before `analysis`. */
const shareBreakdown: DimensionalBreakdownResponse = {
  dimension: 'platform',
  is_exploratory: true,
  adjusted_alpha: 0.025,
  has_heterogeneous_effects: false,
  hte_warning: null,
  segments: [
    {
      segment_value: 'ios',
      sample_size: 2000,
      variants: [
        row('c', 'Control', true, 0.1),
        row('t', 'Treatment', false, 0.12, { conversions: 120, p_value: 0.21 }),
      ],
    },
  ],
};

const metric = (id: string, metricType: MetricResult['metric_type']) =>
  ({ metric_id: id, metric_name: id, metric_type: metricType }) as MetricResult;

const METRICS = [metric('m-signup', 'conversion'), metric('m-revenue', 'revenue')];

/** The table's whole text for `shareBreakdown`, read from it before the mean breakdown. */
const SHARE_TEXT =
  'Exploratory onlySegment breakdowns are exploratory analyses. Results use ' +
  'Bonferroni-corrected significance thresholds (α = 0.0250) and should not be the sole ' +
  'basis for shipping decisions.SegmentSampleVariantMeanp-value (unadjusted)Significance ' +
  'at adjusted (Bonferroni) αios(n=2,000)1,000Control(ctrl)10.00%—1,000Treatment12.00%' +
  '0.2100Not significantEach user is counted once, in the segment of the value the user ' +
  'was first assigned with, or else the first value tracked for them; unknown is users ' +
  'with none.';

describe('the Breakdowns tab of a mean metric', () => {
  it('heads the column with the metric\'s per-user label and shows amounts (C1)', () => {
    const { container } = render(
      <SegmentComparisonTable breakdown={meanBreakdown} metrics={METRICS} />,
    );
    expect(screen.getByText('Revenue per user')).toBeInTheDocument();
    expect(screen.queryByText('Mean')).not.toBeInTheDocument();
    for (const amount of ['6.00', '7.80', '4.00', '5.20']) {
      expect(screen.getByText(amount)).toBeInTheDocument();
    }
    const cells = Array.from(container.querySelectorAll('tbody td')).map((td) => td.textContent ?? '');
    expect(cells.filter((text) => text.includes('%'))).toStrictEqual([]);
    expect(screen.getByTestId('segment-mean-caption')).toHaveTextContent(MEAN_BREAKDOWN_CAPTION);
  });

  it('labels a duration metric by its duration per user', () => {
    render(
      <SegmentComparisonTable
        breakdown={{ ...meanBreakdown, metric_id: 'm-time' }}
        metrics={[metric('m-time', 'duration')]}
      />,
    );
    expect(screen.getByText('Duration per user')).toBeInTheDocument();
  });

  it('says "Mean per user" when no metric of the results has the breakdown\'s id', () => {
    render(
      <SegmentComparisonTable
        breakdown={{ ...meanBreakdown, metric_id: 'm-deleted' }}
        metrics={METRICS}
      />,
    );
    expect(screen.getByText('Mean per user')).toBeInTheDocument();
    expect(screen.getByText('7.80')).toBeInTheDocument();
    expect(breakdownMeanLabel(meanBreakdown, undefined)).toBe('mean per user');
  });

  it('keeps the table as it was without `analysis` (C2) and for a conversion (C11)', () => {
    const { container } = render(
      <SegmentComparisonTable breakdown={shareBreakdown} metrics={METRICS} />,
    );
    expect(container.textContent).toBe(SHARE_TEXT);
    expect(
      breakdownMeanLabel({ ...shareBreakdown, analysis: 'proportion', metric_id: 'm-revenue' }, METRICS),
    ).toBeNull();
  });

  it('has no axe violations (colour contrast is not computable in jsdom)', async () => {
    const { container } = render(
      <SegmentComparisonTable breakdown={meanBreakdown} metrics={METRICS} />,
    );
    const result = await axe.run(container, { rules: { 'color-contrast': { enabled: false } } });
    expect(result.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(', ')}`)).toStrictEqual(
      [],
    );
  });
});
