/**
 * A result whose `analysis` this dashboard does not know (a newer server's,
 * `ratio` here) gets one plain line where the number would be, never the rate
 * wording ("share of users with at least one event", a percentage). Known
 * analyses are unchanged.
 */
import React from 'react';
import { render, screen, within } from '@testing-library/react';
import { MetricComparisonTable } from '@/components/results/MetricComparison/MetricComparisonTable';
import { MetricResult, VariantResult } from '@/types/results';
import { visibleText } from '@/tests/helpers/visibleText';

function variant(overrides: Partial<VariantResult>): VariantResult {
  return {
    variant_id: 'v',
    variant_name: 'V',
    is_control: false,
    sample_size: 100,
    conversions: 75,
    mean: 0.4,
    std_dev: 0.5,
    confidence_interval: [0.3, 0.5],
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

function metric(analysis: string): MetricResult {
  return {
    metric_id: 'm-1',
    metric_name: 'Revenue per order',
    metric_type: 'count',
    is_primary: true,
    lower_is_better: false,
    analysis,
    variants: [
      variant({ variant_id: 'ctrl', variant_name: 'Control', is_control: true }),
      variant({ variant_id: 'b', variant_name: 'treatment', mean: 0.5 }),
    ],
  } as unknown as MetricResult;
}

const LINE = 'ratio analysis (newer than this dashboard)';

describe('a result analysed in a way this dashboard does not know', () => {
  it('shows one plain line in place of the number, with no rate wording', () => {
    render(<MetricComparisonTable metrics={[metric('ratio')]} confidenceLevel={0.95} />);
    const rows = screen.getAllByRole('row').filter((r) => r.textContent?.startsWith('Revenue per order'));
    const valueCell = visibleText(within(rows[0]).getAllByRole('cell')[3]);
    expect(valueCell).toBe(LINE);
    const text = screen.getByTestId('metric-comparison-table').textContent ?? '';
    expect(text).not.toMatch(/share of users|conversion rate/);
    for (const row of rows) expect(visibleText(row)).not.toContain('%');
  });

  it('control: a proportion and a mean keep their own wording', () => {
    const { unmount } = render(<MetricComparisonTable metrics={[metric('proportion')]} confidenceLevel={0.95} />);
    expect(screen.getByTestId('metric-comparison-table')).toHaveTextContent('share of users with at least one event');
    unmount();
    render(<MetricComparisonTable metrics={[metric('mean')]} confidenceLevel={0.95} />);
    expect(screen.getByTestId('metric-comparison-table')).toHaveTextContent('events per user');
    expect(screen.getByTestId('metric-comparison-table')).not.toHaveTextContent('newer than this dashboard');
  });
});
