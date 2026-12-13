/**
 * The Trends chart of a revenue, count, duration or custom metric shows
 * amounts per user (#2214): the daily series says `analysis: "mean"`, its
 * points are means per assigned user, and the chart reads them as amounts on
 * the axis and in the tooltip, with a caption that says what Cumulative and
 * Daily are. Without `analysis: "mean"` (a conversion metric, or a server
 * older than the field) the chart is as before; the literal below was read
 * from it before.
 */
import React from 'react';
import { render, screen } from '@testing-library/react';
import axe from 'axe-core';
import {
  TrendChart,
  meanTrendCaption,
  trendAxisValue,
  trendTooltipValue,
} from '@/components/results/Visualizations/TrendChart';
import { VariantTimeSeries } from '@/types/results';

const point = (date: string, mean: number) => ({ date, sample_size: 100, conversions: 10, mean });

/** The hand-worked three days of a revenue metric (test_daily_mean_series.py). */
const revenue: VariantTimeSeries[] = [
  {
    variant_id: 'c',
    variant_name: 'Control',
    is_control: true,
    values: [point('2026-03-02', 5), point('2026-03-03', 27), point('2026-03-04', 70)],
    cumulative: [point('2026-03-02', 5), point('2026-03-03', 37 / 3), point('2026-03-04', 26.75)],
  },
  {
    variant_id: 't',
    variant_name: 'Treatment',
    is_control: false,
    values: [point('2026-03-02', 0), point('2026-03-03', 35), point('2026-03-04', 60)],
    cumulative: [point('2026-03-02', 0), point('2026-03-03', 70 / 3), point('2026-03-04', 32.5)],
  },
];

const rates: VariantTimeSeries[] = [
  {
    variant_id: 'c',
    variant_name: 'Control',
    is_control: true,
    values: [point('2024-01-01', 0.1)],
    cumulative: [point('2024-01-01', 0.1)],
  },
  {
    variant_id: 't',
    variant_name: 'Treatment',
    is_control: false,
    values: [point('2024-01-01', 0.13)],
    cumulative: [point('2024-01-01', 0.13)],
  },
];

/** The chart's whole text before the mean series, for `rates`. */
const RATES_TEXT = 'CumulativeDailyControlTreatment';

describe('the Trends chart of a mean', () => {
  it('reads a point as an amount on the axis and in the tooltip, never a percentage (C1)', () => {
    expect(trendAxisValue('mean', 26.75)).toBe('26.75');
    expect(trendTooltipValue('mean', 1240)).toBe('1240.00');
    expect(trendTooltipValue('mean', -0.47)).toBe('−0.47');
    for (const v of [0, 0.1, 12.4, 1240]) {
      expect(trendAxisValue('mean', v)).not.toContain('%');
      expect(trendTooltipValue('mean', v)).not.toContain('%');
    }
  });

  it('defines Cumulative and Daily under the chart', () => {
    render(<TrendChart series={revenue} analysis="mean" meanLabel="revenue per user" />);
    expect(screen.getByTestId('trend-mean-caption')).toHaveTextContent(
      meanTrendCaption('revenue per user'),
    );
    expect(meanTrendCaption('revenue per user')).toBe(
      'Cumulative: the revenue per user of the users assigned so far, from their events so far, ' +
        'users with none counted as 0; its last point is the mean on the Overview. ' +
        "Daily: the day's increase in their total, over the users assigned that day.",
    );
  });

  it('says each variant’s last cumulative point in text', () => {
    render(<TrendChart series={revenue} analysis="mean" meanLabel="revenue per user" />);
    expect(screen.getByTestId('trend-last-points')).toHaveTextContent(
      'Last cumulative revenue per user: Control 26.75, Treatment 32.50.',
    );
    expect(screen.getByTestId('trend-chart').textContent).not.toContain('%');
  });

  it('has no axe violations (colour contrast is not computable in jsdom)', async () => {
    const { container } = render(
      <TrendChart series={revenue} analysis="mean" meanLabel="revenue per user" />,
    );
    const result = await axe.run(container, {
      rules: { 'color-contrast': { enabled: false } },
    });
    expect(result.violations).toEqual([]);
  });
});

describe('the Trends chart of rates is unchanged', () => {
  it('reads a rate as a percentage, as before', () => {
    expect(trendAxisValue('proportion', 0.124)).toBe('12.4%');
    expect(trendTooltipValue(undefined, 0.124)).toBe('12.40%');
  });

  it.each([
    ['without analysis (C2)', undefined],
    ['for a conversion metric (C11)', 'proportion' as const],
  ])('its text is byte-identical %s', (_name, analysis) => {
    const { container } = render(<TrendChart series={rates} analysis={analysis} />);
    expect(container.textContent).toBe(RATES_TEXT);
    expect(screen.queryByTestId('trend-mean-caption')).toBeNull();
  });
});
