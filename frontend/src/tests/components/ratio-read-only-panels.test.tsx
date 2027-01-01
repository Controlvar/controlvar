/**
 * A ratio lead's Bayesian and sequential blocks (#2599): the server computes
 * them (`analysis: "ratio"`), and this dashboard does not read a ratio yet. So
 * both panels show it read-only, one line and no numbers, never as a share:
 * revenue per order 33.12 was rendered "3312.0%" by the Bayesian panel, and the
 * sequential monitor showed its sequence and a banner about the share of users
 * who sent the event.
 */
import React from 'react';
import { render, screen } from '@testing-library/react';
import { BayesianPanel } from '@/components/results/Bayesian/BayesianPanel';
import { SequentialMonitor } from '@/components/results/Sequential/SequentialMonitor';
import { NEWER_READ_ONLY } from '@/types/experiments';
import { BayesianResultsResponse } from '@/types/results';
import { SequentialTestingResponse } from '@/types/sequential';

jest.mock('recharts', () => {
  const OriginalModule = jest.requireActual('recharts');
  return {
    ...OriginalModule,
    ResponsiveContainer: ({ children }: { children: React.ReactNode }) => (
      <div data-testid="responsive-container">{children}</div>
    ),
  };
});

/** Revenue per order: 33.12 in the control, 36.40 in the treatment. */
function bayesianBlock(analysis: string): BayesianResultsResponse {
  return {
    is_enabled: true,
    analysis,
    decision: 'STOP_WINNER',
    variant_results: [
      {
        variant_key: 'control',
        posterior: {
          family: 'normal',
          alpha: null,
          beta: null,
          mean: 33.12,
          credible_interval_lower: 31.0,
          credible_interval_upper: 35.2,
        },
        probability_to_be_best: 0.01,
        expected_loss: 3.3,
      },
      {
        variant_key: 'treatment',
        posterior: {
          family: 'normal',
          alpha: null,
          beta: null,
          mean: 36.4,
          credible_interval_lower: 34.1,
          credible_interval_upper: 38.7,
        },
        probability_to_be_best: 0.99,
        expected_loss: 0.0,
      },
    ],
  } as unknown as BayesianResultsResponse;
}

function sequentialBlock(analysis: string): SequentialTestingResponse {
  return {
    method: 'msprt',
    analysis,
    msprt_result: {
      lambda_ratio: 25.0,
      always_valid_p_value: 0.04,
      can_stop: true,
      evidence_strength: 'strong_for_effect',
      boundary: 20.0,
    },
    confidence_sequence: { lower: 1.2, upper: 5.4, width: 4.2, sample_size: 5000 },
    evidence_trajectory: [],
    alpha_spending: [],
    long_running_risk: null,
    recommended_action: 'stop_for_effect',
  } as unknown as SequentialTestingResponse;
}

describe('a ratio lead is shown read-only', () => {
  it('the Bayesian panel shows one line and never a ratio as a share', () => {
    const { container } = render(<BayesianPanel bayesian={bayesianBlock('ratio')} />);
    expect(container.textContent).not.toContain('3312.0%');
    expect(container.textContent).not.toContain('3640.0%');
    expect(container.textContent).not.toContain('%');
    expect(screen.getByTestId('bayesian-unknown-analysis')).toHaveTextContent(
      `ratio analysis ${NEWER_READ_ONLY}`,
    );
    expect(screen.queryByTestId('bayesian-decision')).toBeNull();
  });

  it('the sequential monitor shows one line and no sequence or banner', () => {
    const { container } = render(<SequentialMonitor data={sequentialBlock('ratio')} />);
    expect(screen.queryByTestId('confidence-sequence')).toBeNull();
    expect(screen.queryByTestId('early-stopping-banner')).toBeNull();
    expect(container.textContent).not.toContain('share of users');
    expect(screen.getByTestId('sequential-unknown-analysis')).toHaveTextContent(
      `ratio analysis ${NEWER_READ_ONLY}`,
    );
  });

  it('a mean and a proportion keep their numbers', () => {
    render(<BayesianPanel bayesian={bayesianBlock('mean')} />);
    expect(screen.queryByTestId('bayesian-unknown-analysis')).toBeNull();
    expect(screen.getByTestId('bayesian-decision')).toBeInTheDocument();
    render(<SequentialMonitor data={sequentialBlock('proportion')} />);
    expect(screen.queryByTestId('sequential-unknown-analysis')).toBeNull();
    expect(screen.getByTestId('confidence-sequence')).toBeInTheDocument();
  });
});
