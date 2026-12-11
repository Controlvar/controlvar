/**
 * The Live tab of a revenue, count, duration or custom metric shows amounts
 * per user (#2214): the snapshot says `analysis: "mean"` and names its metric,
 * each variant carries its `mean` per assigned user, and the p-value is
 * Welch's t-test on the means. The tab finds the metric among the results'
 * metrics by name and labels its values by type ("revenue per user"), with
 * "mean per user" when none matches. Without `analysis` (a conversion metric,
 * or a server older than the field) the tab is as before; the literal below
 * was read from it before.
 */
import React from 'react';
import { render, screen } from '@testing-library/react';
import axe from 'axe-core';
import { LiveResultsPanel, liveMeanLabel } from '@/components/experiments/LiveResultsPanel';
import * as streamHook from '@/hooks/useExperimentStream';
import { MetricResult } from '@/types/results';

jest.mock('@/hooks/useExperimentStream');

const mockUseExperimentStream = streamHook.useExperimentStream as jest.MockedFunction<
  typeof streamHook.useExperimentStream
>;

function mockStream(snapshot: streamHook.ExperimentSnapshot) {
  mockUseExperimentStream.mockReturnValue({
    snapshot,
    status: 'connected',
    error: null,
    connect: jest.fn(),
    disconnect: jest.fn(),
    refresh: jest.fn(),
    ping: jest.fn(),
  });
}

const variant = (
  key: string,
  name: string,
  isControl: boolean,
  conversionRate: number,
  extra: Partial<streamHook.VariantResult>,
): streamHook.VariantResult => ({
  key,
  name,
  participantCount: 2000,
  conversionCount: Math.round(conversionRate * 2000),
  conversionRate,
  relativeLift: 0,
  pValue: null,
  isControl,
  ...extra,
});

/** The same share of buyers in both arms, means of 5.00 and 6.50. */
const meanSnapshot: streamHook.ExperimentSnapshot = {
  event: 'results_update',
  experimentId: 'exp-1',
  timestamp: '2026-01-08T09:00:00Z',
  status: 'active',
  metricName: 'Revenue',
  analysis: 'mean',
  variants: [
    variant('control', 'Control', true, 0.1, { mean: 5 }),
    variant('treatment', 'Treatment', false, 0.1, {
      mean: 6.5,
      relativeLift: 0.3,
      pValue: 0.007677,
    }),
  ],
  totalParticipants: 4000,
  daysRunning: 3,
  isSignificant: true,
};

/** A conversion snapshot as the server sent it before `analysis`. */
const conversionSnapshot: streamHook.ExperimentSnapshot = {
  event: 'results_update',
  experimentId: 'exp-1',
  timestamp: '2026-01-08T09:00:00Z',
  status: 'active',
  variants: [
    variant('control', 'Control', true, 0.1, {}),
    variant('treatment', 'Treatment', false, 0.12, { relativeLift: 0.2, pValue: 0.03 }),
  ],
  totalParticipants: 4000,
  daysRunning: 3,
  isSignificant: true,
};

const metric = (name: string, metricType: MetricResult['metric_type']) =>
  ({ metric_id: `m-${name}`, metric_name: name, metric_type: metricType }) as MetricResult;

const METRICS = [metric('Signed up', 'conversion'), metric('Revenue', 'revenue')];

/**
 * The tab's whole text for `conversionSnapshot`, read from the tab before the
 * mean snapshot existed (the timestamp is the runner's local time).
 */
function conversionText(): string {
  const time = new Date('2026-01-08T09:00:00Z').toLocaleTimeString();
  return (
    'Live ResultsLIVELiveRefreshLive estimate: z-test, unadjusted, conversion only' +
    'StatusactiveTotal Participants4,000Days Running3Live z-test p < 0.05 (unadjusted)Yes' +
    'VariantParticipantsConversionsRateLift vs Controlp-value (unadjusted)Live z-test' +
    'ControlControl2,00020010.00%——' +
    'Treatment2,00024012.00%+20.0%0.030p < 0.05 (unadjusted)' +
    `Last updated: ${time}`
  );
}

describe('the Live tab of a mean metric', () => {
  it('says which test and which values, and shows amounts per user (C1)', () => {
    mockStream(meanSnapshot);
    render(<LiveResultsPanel experimentId="exp-1" metrics={METRICS} />);
    expect(screen.getByTestId('live-method-label')).toHaveTextContent(
      "Live estimate: Welch's t-test, unadjusted, revenue per user",
    );
    expect(screen.getByText('Revenue per user')).toBeInTheDocument();
    expect(screen.getByText('Change vs control')).toBeInTheDocument();
    expect(screen.getByTestId('mean-control')).toHaveTextContent(/^5\.00$/);
    expect(screen.getByTestId('mean-treatment')).toHaveTextContent(/^6\.50$/);
    expect(screen.getByTestId('lift-treatment')).toHaveTextContent('+1.50 per user (+30.0%)');
    expect(screen.queryByText('Rate')).not.toBeInTheDocument();
    expect(screen.queryByText('Conversions')).not.toBeInTheDocument();
    for (const cell of screen.getAllByTestId(/^mean-/)) {
      expect(cell.textContent).not.toContain('%');
    }
    expect(screen.getByText(/Live t-test p/)).toBeInTheDocument();
  });

  it('labels a count metric by its events per user', () => {
    mockStream({ ...meanSnapshot, metricName: 'Page views' });
    render(<LiveResultsPanel experimentId="exp-1" metrics={[metric('Page views', 'count')]} />);
    expect(screen.getByTestId('live-method-label')).toHaveTextContent(
      "Live estimate: Welch's t-test, unadjusted, events per user",
    );
    expect(screen.getByText('Events per user')).toBeInTheDocument();
  });

  it('says "mean per user" when no metric of the results has the stream\'s name', () => {
    mockStream({ ...meanSnapshot, metricName: 'A metric renamed since' });
    render(<LiveResultsPanel experimentId="exp-1" metrics={METRICS} />);
    expect(screen.getByTestId('live-method-label')).toHaveTextContent(
      "Live estimate: Welch's t-test, unadjusted, mean per user",
    );
    expect(screen.getByText('Mean per user')).toBeInTheDocument();
    expect(screen.getByTestId('mean-treatment')).toHaveTextContent(/^6\.50$/);
    expect(liveMeanLabel(meanSnapshot, undefined)).toBe('mean per user');
  });

  it('gives no percentage when the control mean is 0', () => {
    mockStream({
      ...meanSnapshot,
      variants: [
        variant('control', 'Control', true, 0, { mean: 0 }),
        variant('treatment', 'Treatment', false, 0.1, { mean: 6.5, pValue: 0.01 }),
      ],
    });
    render(<LiveResultsPanel experimentId="exp-1" metrics={METRICS} />);
    expect(screen.getByTestId('lift-treatment')).toHaveTextContent(/^\+6\.50 per user$/);
  });

  it('keeps the tab as it was without `analysis` (C2) and for a conversion (C11)', () => {
    mockStream(conversionSnapshot);
    const { container } = render(<LiveResultsPanel experimentId="exp-1" metrics={METRICS} />);
    expect(container.textContent).toBe(conversionText());
    expect(liveMeanLabel(conversionSnapshot, METRICS)).toBeNull();
    expect(liveMeanLabel({ ...conversionSnapshot, analysis: 'proportion' }, METRICS)).toBeNull();
  });

  it('has no axe violations (colour contrast is not computable in jsdom)', async () => {
    mockStream(meanSnapshot);
    const { container } = render(<LiveResultsPanel experimentId="exp-1" metrics={METRICS} />);
    const result = await axe.run(container, { rules: { 'color-contrast': { enabled: false } } });
    expect(result.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(', ')}`)).toStrictEqual(
      [],
    );
  });
});
