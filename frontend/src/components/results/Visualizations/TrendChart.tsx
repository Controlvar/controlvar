import React, { useState } from 'react';
import {
  LineChart,
  Line,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  ResponsiveContainer,
  Legend,
} from 'recharts';
import { MetricAnalysis, VariantTimeSeries } from '@/types/results';
import { formatAmount } from '@/components/results/shared/resultFormat';
import { CountedUsers, useCountedUsers } from '@/components/results/shared/countedUsers';

interface TrendChartProps {
  series: VariantTimeSeries[];
  /**
   * How the series' metric is read (`DailyResultsResponse.analysis`). For a
   * mean the points are amounts per user; without it they are rates, as from
   * a server older than the field.
   */
  analysis?: MetricAnalysis;
  /** What a mean is per user ("revenue per user"), for the caption. */
  meanLabel?: string;
}

type ViewMode = 'cumulative' | 'daily';

const CONTROL_COLOR = '#3b82f6';
const VARIANT_COLORS = ['#10b981', '#f59e0b', '#ef4444', '#8b5cf6'];

/** The axis label of a point: an amount for a mean, a percentage for a rate. */
export function trendAxisValue(analysis: MetricAnalysis | undefined, v: number): string {
  return analysis === 'mean' ? formatAmount(v) : `${(v * 100).toFixed(1)}%`;
}

/** The tooltip's value of a point: an amount for a mean, a percentage for a rate. */
export function trendTooltipValue(analysis: MetricAnalysis | undefined, v: number): string {
  return analysis === 'mean' ? formatAmount(v) : `${(v * 100).toFixed(2)}%`;
}

/**
 * What Cumulative and Daily are for a mean, in the words of the user guide's
 * Trend Chart section.
 */
export function meanTrendCaption(label: string, users: CountedUsers = 'assigned'): string {
  const who = users === 'activated' ? 'who activated' : 'assigned';
  return (
    `Cumulative: the ${label} of the users ${who} so far, from their events so far, ` +
    'users with none counted as 0; its last point is the mean on the Overview. ' +
    `Daily: the day's increase in their total, over the users ${who} that day.`
  );
}

export function TrendChart({ series, analysis, meanLabel }: TrendChartProps) {
  const users = useCountedUsers();
  const [viewMode, setViewMode] = useState<ViewMode>('cumulative');
  const asMean = analysis === 'mean';

  if (!series.length) {
    return (
      <div
        className="flex items-center justify-center h-48 text-slate-500"
        data-testid="trend-empty"
      >
        No trend data available
      </div>
    );
  }

  // Collect all unique dates across all series
  const allDates = Array.from(
    new Set(
      series.flatMap((s) =>
        (viewMode === 'cumulative' ? s.cumulative : s.values).map((d) => d.date)
      )
    )
  ).sort();

  // Merge into one array: { date, [variantId]: mean }
  const chartData = allDates.map((date) => {
    const point: Record<string, string | number> = { date };
    series.forEach((s) => {
      const dataPoints = viewMode === 'cumulative' ? s.cumulative : s.values;
      const dp = dataPoints.find((d) => d.date === date);
      if (dp !== undefined) {
        point[s.variant_id] = dp.mean;
      }
    });
    return point;
  });

  return (
    <div className="w-full" data-testid="trend-chart">
      <div className="flex justify-end mb-2 gap-2">
        <button
          onClick={() => setViewMode('cumulative')}
          className={`px-3 py-1 text-sm rounded ${
            viewMode === 'cumulative'
              ? 'bg-blue-600 text-white'
              : 'bg-slate-100 text-slate-700 hover:bg-slate-200'
          }`}
          aria-pressed={viewMode === 'cumulative'}
        >
          Cumulative
        </button>
        <button
          onClick={() => setViewMode('daily')}
          className={`px-3 py-1 text-sm rounded ${
            viewMode === 'daily'
              ? 'bg-blue-600 text-white'
              : 'bg-slate-100 text-slate-700 hover:bg-slate-200'
          }`}
          aria-pressed={viewMode === 'daily'}
        >
          Daily
        </button>
      </div>
      <div className="h-72">
        <ResponsiveContainer width="100%" height="100%">
          <LineChart
            data={chartData}
            margin={{ top: 20, right: 30, left: 20, bottom: 5 }}
          >
            <CartesianGrid strokeDasharray="3 3" />
            <XAxis dataKey="date" tick={{ fontSize: 11 }} />
            <YAxis tickFormatter={(v: number) => trendAxisValue(analysis, v)} />
            <Tooltip
              formatter={(v) => [trendTooltipValue(analysis, v as number), '']}
            />
            <Legend />
            {series.map((s, idx) => (
              <Line
                key={s.variant_id}
                dataKey={s.variant_id}
                name={s.variant_name}
                stroke={
                  s.is_control
                    ? CONTROL_COLOR
                    : VARIANT_COLORS[(idx - 1) % VARIANT_COLORS.length]
                }
                dot={false}
                connectNulls
              />
            ))}
          </LineChart>
        </ResponsiveContainer>
      </div>
      {asMean && (
        <>
          <p className="mt-2 text-xs text-slate-600" data-testid="trend-mean-caption">
            {meanTrendCaption(meanLabel ?? 'mean per user', users)}
          </p>
          {/* The chart's text alternative: each variant's last cumulative point. */}
          <p className="sr-only" data-testid="trend-last-points">
            {`Last cumulative ${meanLabel ?? 'mean per user'}: `}
            {series
              .map((s) => {
                const last = s.cumulative[s.cumulative.length - 1];
                return `${s.variant_name} ${last ? formatAmount(last.mean) : 'none'}`;
              })
              .join(', ')}
            .
          </p>
        </>
      )}
    </div>
  );
}
