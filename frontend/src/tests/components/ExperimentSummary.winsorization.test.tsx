/**
 * The summary card's Analysis line when the experiment stores the method
 * `winsorization`: it ends with how the summary's metric had each user's
 * total capped, from that metric's `winsorization` (the metric marked
 * primary, else the first, as the impact picks it).
 *
 *  - applied: " · each user's total capped at 52.40 (95th percentile,
 *    winsorization)";
 *  - not applied, whatever the reason: " · not capped (winsorization; the
 *    note under the Overview's metric table says why)": the footnote there
 *    gives the reason;
 *  - null (a conversion metric, or another method) or absent (a server older
 *    than the field): nothing, and the card's Analysis text is the one it had
 *    before the line existed (BASE_ANALYSIS, read from it);
 *  - a saved segment's card reads the object of the segment's own answer.
 */
import React from 'react';
import { render, screen } from '@testing-library/react';
import axe from 'axe-core';
import {
  ExperimentSummary,
  winsorizationLine,
} from '@/components/results/ResultsDashboard/ExperimentSummary';
import { withoutEmptyArmChanges } from '@/components/results/ResultsDashboard/SavedSegment';
import {
  ExperimentResultsResponse,
  MetricResult,
  WinsorizationReason,
  WinsorizationResult,
} from '@/types/results';

/** The card's Analysis text for EXPERIMENT before the winsorization line existed. */
const BASE_ANALYSIS =
  'Analysis: 95% confidence · one comparison with the control on each metric, so no correction is needed';

const APPLIED_LINE = " · each user's total capped at 52.40 (95th percentile, winsorization)";
const NOT_CAPPED_LINE =
  " · not capped (winsorization; the note under the Overview's metric table says why)";

/** F1 at p95: the pooled cap is 52.4 and 100 users of each arm are set to it. */
const APPLIED: WinsorizationResult = {
  applied: true,
  percentile: 95,
  cap: 52.39999999999782,
  reason: null,
  variants: [
    { variant_id: '11111111-1111-4111-8111-111111111111', users_with_value: 200, clipped_users: 100 },
    { variant_id: '22222222-2222-4222-8222-222222222222', users_with_value: 200, clipped_users: 100 },
  ],
};

function notApplied(reason: WinsorizationReason): WinsorizationResult {
  return {
    applied: false,
    percentile: reason === 'config_invalid' ? null : 90,
    cap: reason === 'cap_below_every_positive_value' ? 4 : null,
    reason,
    variants: APPLIED.variants.map((v) => ({ ...v, clipped_users: 0 })),
  };
}

function metric(
  name: string,
  type: MetricResult['metric_type'],
  isPrimary: boolean,
  winsorization?: WinsorizationResult | null,
): MetricResult {
  const variant = (id: string, control: boolean, mean: number) => ({
    variant_id: id,
    variant_name: control ? 'control' : 'treatment',
    is_control: control,
    sample_size: 2000,
    conversions: 200,
    mean,
    std_dev: 20,
    confidence_interval: null,
    p_value: control ? null : 0.2,
    adjusted_p_value: null,
    is_significant: false,
    effect_size: null,
    effect_size_label: null,
    relative_improvement_pct: control ? null : 13,
    power: null,
    statistical_test_used: control ? null : ('permutation_t_test' as const),
  });
  return {
    metric_id: `m-${name}`,
    metric_name: name,
    metric_type: type,
    is_primary: isPrimary,
    analysis: type === 'conversion' ? 'proportion' : 'mean',
    ...(winsorization === undefined ? {} : { winsorization }),
    variants: [
      variant('11111111-1111-4111-8111-111111111111', true, 4.62),
      variant('22222222-2222-4222-8222-222222222222', false, 5.22),
    ],
  };
}

function experiment(metrics: MetricResult[]): ExperimentResultsResponse {
  return {
    experiment_id: 'exp-1',
    experiment_name: 'Checkout',
    status: 'ACTIVE',
    start_date: '2026-11-01T00:00:00Z',
    end_date: null,
    confidence_level: 0.95,
    correction_method: 'none',
    sample_size_adequate: true,
    computed_at: '2026-11-30T00:00:00Z',
    summary: {
      total_users: 4000,
      total_events: 900,
      duration_days: 14,
      has_winner: false,
      winning_variant_id: null,
      recommendation: 'CONTINUE_TESTING',
      recommendation_reason: 'Not significant yet.',
    },
    metrics,
  };
}

const analysisText = () => screen.getByTestId('analysis-summary').textContent;
const capSpan = () => screen.queryByTestId('analysis-summary-winsorization');

describe('the Analysis line when the experiment stores winsorization', () => {
  it('a cap that applied: the line ends with the cap, its percentile and the method', () => {
    render(<ExperimentSummary experiment={experiment([metric('Order value', 'revenue', true, APPLIED)])} />);
    expect(capSpan()?.textContent).toBe(APPLIED_LINE);
    expect(analysisText()).toBe(BASE_ANALYSIS + APPLIED_LINE);
  });

  it.each(['cap_below_every_positive_value', 'fewer_than_2_users', 'config_invalid'] as const)(
    'a cap that did not apply (%s): the line says so and points to the note',
    (reason) => {
      render(
        <ExperimentSummary experiment={experiment([metric('Order value', 'revenue', true, notApplied(reason))])} />,
      );
      expect(capSpan()?.textContent).toBe(NOT_CAPPED_LINE);
      expect(analysisText()).toBe(BASE_ANALYSIS + NOT_CAPPED_LINE);
    },
  );

  it.each([
    ['null', null],
    ['absent', undefined],
  ] as const)('no object (%s): the line is as it was', (_label, winsorization) => {
    render(<ExperimentSummary experiment={experiment([metric('Order value', 'revenue', true, winsorization)])} />);
    expect(capSpan()).not.toBeInTheDocument();
    expect(analysisText()).toBe(BASE_ANALYSIS);
  });

  it('reads the metric marked primary, not the first one listed', () => {
    const first = { ...APPLIED, cap: 10, percentile: 80 };
    render(
      <ExperimentSummary
        experiment={experiment([
          metric('Items', 'count', false, first),
          metric('Order value', 'revenue', true, APPLIED),
        ])}
      />,
    );
    expect(capSpan()?.textContent).toBe(APPLIED_LINE);
  });

  it('reads the first metric when none is primary', () => {
    render(
      <ExperimentSummary
        experiment={experiment([
          metric('Order value', 'revenue', false, APPLIED),
          metric('Items', 'count', false, notApplied('fewer_than_2_users')),
        ])}
      />,
    );
    expect(capSpan()?.textContent).toBe(APPLIED_LINE);
  });

  it("follows the primary metric only: a conversion primary has no line, whatever the others' objects", () => {
    render(
      <ExperimentSummary
        experiment={experiment([
          metric('Order value', 'revenue', false, APPLIED),
          metric('Checkout', 'conversion', true, null),
        ])}
      />,
    );
    expect(capSpan()).not.toBeInTheDocument();
  });

  it('writes a percentile that is not whole as it is, and a cap to 2 places', () => {
    const w = { ...APPLIED, percentile: 99.5, cap: 812 };
    expect(winsorizationLine(experiment([metric('Order value', 'revenue', true, w)]))).toBe(
      " · each user's total capped at 812.00 (99.5th percentile, winsorization)",
    );
  });

  it("a saved segment's card reads the segment's own object", () => {
    const own = { ...APPLIED, cap: 60.9 };
    const segmentMetrics = withoutEmptyArmChanges([metric('Order value', 'revenue', true, own)]);
    expect(segmentMetrics[0].winsorization).toEqual(own);
    render(
      <ExperimentSummary
        experiment={experiment(segmentMetrics)}
        segment={{ name: 'Beta testers', srmWarning: false }}
      />,
    );
    expect(capSpan()?.textContent).toBe(
      " · each user's total capped at 60.90 (95th percentile, winsorization)",
    );
  });

  it('with the line showing, the card has no axe violations', async () => {
    const { container } = render(
      <ExperimentSummary experiment={experiment([metric('Order value', 'revenue', true, APPLIED)])} />,
    );
    expect(capSpan()).toBeInTheDocument();
    // Colour contrast is not computable in jsdom.
    const result = await axe.run(container, { rules: { 'color-contrast': { enabled: false } } });
    expect(result.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(', ')}`)).toEqual([]);
  });
});
