import React from 'react';
import { render, screen } from '@testing-library/react';
import { StatisticalBadge } from '@/components/results/shared/StatisticalBadge';

describe('StatisticalBadge', () => {
  it('shows significant badge when p_value < alpha', () => {
    render(<StatisticalBadge pValue={0.03} confidenceLevel={0.95} />);
    expect(screen.getByText(/significant/i)).toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveClass('bg-green-100');
  });

  it('includes the p-value in the label when significant', () => {
    render(<StatisticalBadge pValue={0.03} confidenceLevel={0.95} />);
    expect(screen.getByRole('status')).toHaveTextContent('p=0.030');
  });

  it('shows not significant when p_value >= alpha', () => {
    render(<StatisticalBadge pValue={0.12} confidenceLevel={0.95} />);
    expect(screen.getByText(/not significant/i)).toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveClass('bg-gray-100');
  });

  it('shows not significant when p_value equals alpha exactly', () => {
    render(<StatisticalBadge pValue={0.05} confidenceLevel={0.95} />);
    expect(screen.getByText(/not significant/i)).toBeInTheDocument();
  });

  it('renders N/A when p_value is null', () => {
    render(<StatisticalBadge pValue={null} confidenceLevel={0.95} />);
    expect(screen.getByText('N/A')).toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveClass('bg-gray-100');
  });

  it('respects different confidence levels (99%)', () => {
    // alpha = 0.01, so p=0.02 is NOT significant at 99% confidence
    render(<StatisticalBadge pValue={0.02} confidenceLevel={0.99} />);
    expect(screen.getByText(/not significant/i)).toBeInTheDocument();
  });

  // #2699: three decimals printed any p below 0.0005 as "p=0.000", as if it were
  // exactly 0. Below 0.001 the badge says "< 0.001", as the rest of the dashboard does.
  it.each([
    [0.0003, 'p', 'Significant (p < 0.001)'],
    [0, 'p', 'Significant (p < 0.001)'],
    [0.0007, 'p', 'Significant (p < 0.001)'],
    [0.0002, 'corrected p', 'Significant (corrected p < 0.001)'],
    [0.001, 'p', 'Significant (p=0.001)'],
  ])('a p of %s with the label "%s" reads "%s", never "0.000"', (pValue, pLabel, text) => {
    render(<StatisticalBadge pValue={pValue} confidenceLevel={0.95} pLabel={pLabel} />);
    expect(screen.getByRole('status')).toHaveTextContent(new RegExp(`^${text.replace(/[()]/g, '\\$&')}$`));
    expect(screen.getByRole('status')).not.toHaveTextContent('0.000');
  });

  it('a p below 0.001 that the engine did not call significant says so, with "< 0.001"', () => {
    render(<StatisticalBadge pValue={0.0004} confidenceLevel={0.95} isSignificant={false} pLabel="corrected p" />);
    expect(screen.getByRole('status')).toHaveTextContent(/^Not Significant \(corrected p < 0\.001\)$/);
  });

  it('respects different confidence levels (90%)', () => {
    // alpha = 0.10, so p=0.08 IS significant at 90% confidence
    render(<StatisticalBadge pValue={0.08} confidenceLevel={0.90} />);
    expect(screen.getByText(/^significant/i)).toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveClass('bg-green-100');
  });
});
