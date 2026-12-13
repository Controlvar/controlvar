/**
 * The mean footnotes say how each user's total was capped, from the metric's
 * `winsorization` (an experiment that stores the method `winsorization`).
 *
 * What is pinned:
 *  - applied: the "no order/value is capped" clause becomes "each user's
 *    total is capped at <cap>, the <p>th percentile of every assigned user's
 *    total (users with none count as 0)", and the count footnote gains the
 *    same sentence;
 *  - not applied because the cap is below every positive total: the
 *    sentence that says so, and that a clone can take a higher percentile;
 *  - not applied for another reason: "Not capped:" and what the reason
 *    means;
 *  - `winsorization` null or absent (another method, an older server):
 *    today's footnote, word for word;
 *  - a conversion metric shows no footnote, with or without the field;
 *  - with two metrics of one type, each one's cap is named;
 *  - no axe violations with the new sentences.
 */
import React from 'react';
import { render, screen } from '@testing-library/react';
import axe from 'axe-core';
import {
  MetricComparisonTable,
  notCappedSentence,
  percentileOrdinal,
} from '@/components/results/MetricComparison/MetricComparisonTable';
import { MetricResult, VariantResult, WinsorizationResult } from '@/types/results';

type MeanType = 'revenue' | 'count' | 'duration' | 'custom';

function variant(overrides: Partial<VariantResult>): VariantResult {
  return {
    variant_id: 'v',
    variant_name: 'V',
    is_control: false,
    sample_size: 2000,
    conversions: 200,
    mean: 0,
    std_dev: null,
    confidence_interval: null,
    p_value: null,
    adjusted_p_value: null,
    is_significant: false,
    effect_size: null,
    effect_size_label: null,
    relative_improvement_pct: null,
    power: null,
    ...overrides,
  };
}

/** The 95th percentile of 2,000 users per arm, 200 buyers each: 52.4. */
const APPLIED: WinsorizationResult = {
  applied: true,
  percentile: 95,
  cap: 52.4,
  reason: null,
  variants: [
    { variant_id: 'ctrl', users_with_value: 200, clipped_users: 100 },
    { variant_id: 'treat', users_with_value: 200, clipped_users: 100 },
  ],
};

/** The 90th percentile of the same users: 4.0, below every buyer's total. */
const BELOW_EVERY_BUYER: WinsorizationResult = {
  applied: false,
  percentile: 90,
  cap: 4,
  reason: 'cap_below_every_positive_value',
  variants: [
    { variant_id: 'ctrl', users_with_value: 200, clipped_users: 0 },
    { variant_id: 'treat', users_with_value: 200, clipped_users: 0 },
  ],
};

function meanMetric(
  type: MeanType,
  winsorization?: WinsorizationResult | null,
  overrides: Partial<MetricResult> = {},
): MetricResult {
  const metric: MetricResult = {
    metric_id: `m-${type}`,
    metric_name: `My ${type}`,
    metric_type: type,
    is_primary: true,
    lower_is_better: false,
    analysis: 'mean',
    variants: [
      variant({
        variant_id: 'ctrl',
        variant_name: 'Control',
        is_control: true,
        mean: 4.62,
        std_dev: 14.1,
        confidence_interval: [4.0, 5.24],
      }),
      variant({
        variant_id: 'treat',
        variant_name: 'Treatment',
        mean: 5.22,
        std_dev: 15.9,
        confidence_interval: [4.52, 5.92],
        p_value: 0.2,
        relative_improvement_pct: 12.99,
        statistical_test_used: 'permutation_t_test',
        absolute_difference: 0.6,
        absolute_difference_ci: [-0.33, 1.53],
      }),
    ],
    ...overrides,
  };
  if (winsorization !== undefined) metric.winsorization = winsorization;
  return metric;
}

const conversionMetric = (winsorization?: null): MetricResult => {
  const metric: MetricResult = {
    metric_id: 'm-conv',
    metric_name: 'Purchase',
    metric_type: 'conversion',
    is_primary: false,
    lower_is_better: false,
    analysis: 'proportion',
    variants: [
      variant({ variant_id: 'ctrl', variant_name: 'Control', is_control: true, mean: 0.1 }),
      variant({ variant_id: 'treat', variant_name: 'Treatment', mean: 0.1, p_value: 1 }),
    ],
  };
  if (winsorization !== undefined) metric.winsorization = winsorization;
  return metric;
};

/** Each footnote as it reads with no `winsorization`: today's, word for word. */
const TODAY: Record<MeanType, string> = {
  revenue:
    "Revenue per user: each user's total value on the metric's event, averaged over every user " +
    'assigned to the variant; a user with no such event counts as 0. Values are added as sent: ' +
    'no currency is read or converted, and no order is capped.',
  count:
    "Events per user: how many times each user sent the metric's event, averaged over every user " +
    "assigned to the variant; a user with none counts as 0. The events' value is not read.",
  duration:
    "Duration per user: each user's total value on the metric's event, averaged over every user " +
    'assigned to the variant; a user with none counts as 0, so a variant whose users send the event ' +
    'less often reads as less time. Values are added in the unit they were sent in: no unit is read ' +
    'or converted, and no value is capped.',
  custom:
    "Value per user: each user's total value on the metric's event, averaged over every user " +
    'assigned to the variant; a user with none counts as 0. Values are added as sent, and no value ' +
    'is capped.',
};

/** Each footnote's words before what it says about capping. */
const LEAD: Record<MeanType, string> = {
  revenue: TODAY.revenue.replace(', and no order is capped.', ''),
  count: TODAY.count,
  duration: TODAY.duration.replace(', and no value is capped.', ''),
  custom: TODAY.custom.replace(', and no value is capped.', ''),
};

const CAPPED_CLAUSE =
  "each user's total is capped at 52.40, the 95th percentile of every assigned user's total " +
  '(users with none count as 0).';

const NOT_CAPPED =
  "Not capped: the 90th percentile of each user's total, counting users with none as 0, is " +
  "4.00, below every user's positive total, so capping would set them all to one value. A " +
  'higher percentile can be set on a clone of the experiment.';

function footnote(type: MeanType): HTMLElement {
  return screen.getByTestId(`${type}-per-user-footnote`);
}

describe.each(['revenue', 'duration', 'custom'] as const)('the %s footnote', (type) => {
  it('says each total is capped at the cap and its percentile when applied', () => {
    render(<MetricComparisonTable metrics={[meanMetric(type, APPLIED)]} confidenceLevel={0.95} />);
    expect(footnote(type)).toHaveTextContent(`${LEAD[type]}, and ${CAPPED_CLAUSE}`, {
      normalizeWhitespace: true,
    });
    expect(footnote(type).textContent).not.toMatch(/no (order|value) is capped/);
  });

  it('says why nothing is capped when the cap is below every positive total', () => {
    render(
      <MetricComparisonTable metrics={[meanMetric(type, BELOW_EVERY_BUYER)]} confidenceLevel={0.95} />,
    );
    expect(footnote(type)).toHaveTextContent(`${LEAD[type]}. ${NOT_CAPPED}`);
  });

  it.each([null, undefined])('is word for word today\'s with winsorization %s', (w) => {
    render(<MetricComparisonTable metrics={[meanMetric(type, w)]} confidenceLevel={0.95} />);
    expect(footnote(type).textContent?.replace(/\s+/g, ' ').trim()).toBe(TODAY[type]);
  });
});

describe('the count footnote', () => {
  it('gains the capping sentence when applied', () => {
    render(<MetricComparisonTable metrics={[meanMetric('count', APPLIED)]} confidenceLevel={0.95} />);
    expect(footnote('count')).toHaveTextContent(
      `${TODAY.count} Each user's total is capped at 52.40, the 95th percentile of every ` +
        "assigned user's total (users with none count as 0).",
    );
  });

  it('gains the not-capped sentence when the cap is below every positive total', () => {
    render(
      <MetricComparisonTable metrics={[meanMetric('count', BELOW_EVERY_BUYER)]} confidenceLevel={0.95} />,
    );
    expect(footnote('count')).toHaveTextContent(`${TODAY.count} ${NOT_CAPPED}`);
  });

  it.each([null, undefined])("is word for word today's with winsorization %s", (w) => {
    render(<MetricComparisonTable metrics={[meanMetric('count', w)]} confidenceLevel={0.95} />);
    expect(footnote('count').textContent?.replace(/\s+/g, ' ').trim()).toBe(TODAY.count);
  });
});

describe('another reason', () => {
  it.each([
    ['fewer_than_2_users', 'Not capped: fewer than 2 users are assigned so far, all variants together.'],
    ['config_invalid', "Not capped: the experiment's stored variance reduction setting is not valid."],
  ] as const)('%s reads "Not capped:" and what it means', (reason, sentence) => {
    const w: WinsorizationResult = {
      applied: false,
      percentile: reason === 'config_invalid' ? null : 99,
      cap: null,
      reason,
      variants: [],
    };
    render(<MetricComparisonTable metrics={[meanMetric('revenue', w)]} confidenceLevel={0.95} />);
    expect(footnote('revenue')).toHaveTextContent(`${LEAD.revenue}. ${sentence}`);
    expect(notCappedSentence(w)).toBe(sentence);
  });
});

describe('a conversion metric', () => {
  it('has no footnote, and its table reads the same with or without the field', () => {
    const { container: without } = render(
      <MetricComparisonTable metrics={[conversionMetric()]} confidenceLevel={0.95} />,
    );
    const before = without.textContent;
    const { container: withNull } = render(
      <MetricComparisonTable metrics={[conversionMetric(null)]} confidenceLevel={0.95} />,
    );
    expect(withNull.textContent).toBe(before);
    expect(screen.queryAllByTestId(/-per-user-footnote$/)).toHaveLength(0);
  });
});

describe('two metrics of one type', () => {
  it('names each one\'s cap', () => {
    const second = meanMetric('revenue', BELOW_EVERY_BUYER, {
      metric_id: 'm-rev-2',
      metric_name: 'Refund value',
      is_primary: false,
    });
    render(
      <MetricComparisonTable
        metrics={[meanMetric('revenue', APPLIED), second]}
        confidenceLevel={0.95}
      />,
    );
    expect(footnote('revenue')).toHaveTextContent(
      `${LEAD.revenue}. My revenue: ${CAPPED_CLAUSE} Refund value: ${NOT_CAPPED}`,
    );
  });
});

describe('percentileOrdinal', () => {
  it.each([
    [50, '50th'],
    [51, '51st'],
    [52, '52nd'],
    [53, '53rd'],
    [61, '61st'],
    [90, '90th'],
    [95, '95th'],
    [99, '99th'],
    [99.5, '99.5th'],
    [100, '100th'],
  ])('%s is %s', (p, words) => {
    expect(percentileOrdinal(p)).toBe(words);
  });
});

describe('accessibility', () => {
  it('has no axe violations with a capped and a not-capped footnote', async () => {
    const { container } = render(
      <MetricComparisonTable
        metrics={[
          conversionMetric(null),
          meanMetric('revenue', APPLIED),
          meanMetric('count', BELOW_EVERY_BUYER, { metric_id: 'm-count', is_primary: false }),
        ]}
        confidenceLevel={0.95}
      />,
    );
    const result = await axe.run(container, { rules: { 'color-contrast': { enabled: false } } });
    expect(result.violations).toEqual([]);
  });
});
