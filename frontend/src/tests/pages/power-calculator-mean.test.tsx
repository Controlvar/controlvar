/**
 * The Power Calculator plans a mean per user (#2284).
 *
 * Metric Type "Mean per user (revenue, count or duration)" replaces the
 * Baseline Conversion Rate slider with Baseline Mean per User and Standard
 * Deviation per User, typed in the metric's own units; the effect stays
 * relative, and MDE (absolute) is in those units. The page computes in the
 * browser and sends nothing. Its figures are held to the vectors the server
 * generates (`power-sample-size-vectors.json`), not to numbers typed here.
 */
import React from 'react';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import axe from 'axe-core';
import PowerCalculatorPage from '@/pages/power-calculator';
import { computePowerCurve, computeSampleSize } from '@/utils/power';
import vectors from '@/tests/fixtures/power-sample-size-vectors.json';

jest.mock('next/head', () => { const H=({children}:{children:React.ReactNode})=><>{children}</>; H.displayName='H'; return H; });
jest.mock('next/router', () => ({ useRouter: () => ({ pathname:'/power-calculator', query:{}, push:jest.fn(), replace:jest.fn(), isReady:true }) }));
// jsdom cannot lay out a recharts chart, so this stand-in puts the sizes the
// page plots in an attribute, where a test can read the curve.
jest.mock('recharts', () => {
  const actual = jest.requireActual('recharts');
  const LineChart = ({ data, children }: { data: Array<{ sampleSize: number }>; children?: React.ReactNode }) => (
    <div data-testid="power-curve" data-sizes={data.map((p) => p.sampleSize).join(',')}>{children}</div>
  );
  return { ...actual, LineChart };
});

interface Vector {
  name: string;
  inputs: {
    baseline_rate: number;
    minimum_detectable_effect: number;
    alpha: number;
    power: number;
    n_variants: number;
    metric_type: string;
    baseline_std?: number;
  };
  per_variant?: number;
  total?: number;
}

const CASES = vectors.cases as Vector[];

/** The server's sizes for a mean planned on the page. */
function serverPlan(mean: number, std: number, mde: number, alpha = 0.05, power = 0.8, variants = 2) {
  const found = CASES.find(
    (c) =>
      c.per_variant !== undefined &&
      c.inputs.metric_type === 'mean' &&
      c.inputs.baseline_rate === mean &&
      c.inputs.baseline_std === std &&
      c.inputs.minimum_detectable_effect === mde &&
      c.inputs.alpha === alpha &&
      c.inputs.power === power &&
      c.inputs.n_variants === variants,
  );
  if (!found) throw new Error(`no server vector for ${mean}, ${std}, ${mde}, ${alpha}, ${power}, ${variants}`);
  return { perVariant: (found.per_variant as number).toLocaleString(), total: (found.total as number).toLocaleString() };
}

const fetchSpy = jest.fn(() => Promise.reject(new Error('no API')));

beforeEach(() => {
  jest.useFakeTimers();
  fetchSpy.mockClear();
  global.fetch = fetchSpy as unknown as typeof fetch;
});

afterEach(() => {
  jest.useRealTimers();
});

/** Let the page's 400 ms debounce run its calculation. */
function settle() {
  act(() => {
    jest.advanceTimersByTime(450);
  });
}

function figure(name: string): string {
  return screen.getByRole('status', { name }).textContent ?? '';
}

function total(): string {
  return (screen.getByText(/^Total:/).textContent ?? '').replace('Total: ', '');
}

function change(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
  settle();
}

function renderMean() {
  render(<PowerCalculatorPage />);
  settle();
  change('Metric Type', 'mean');
}

describe('the power calculator plans a mean', () => {
  it('asks for the mean and standard deviation per user in place of the baseline rate', () => {
    render(<PowerCalculatorPage />);
    // Conversion rate is the default: the slider, and no mean fields.
    expect(screen.getByLabelText('Metric Type')).toHaveValue('proportion');
    expect(screen.getByRole('slider', { name: 'Baseline Conversion Rate' })).toBeInTheDocument();
    expect(screen.queryByTestId('power-calculator-mean')).toBeNull();

    change('Metric Type', 'mean');
    const fields = screen.getByTestId('power-calculator-mean');
    const mean = within(fields).getByRole('spinbutton', { name: 'Baseline Mean per User' });
    const std = within(fields).getByRole('spinbutton', { name: 'Standard Deviation per User' });
    expect(mean).toHaveValue(45);
    expect(std).toHaveValue(12);
    expect(mean).toHaveAccessibleDescription(
      "The metric's average per assigned user before the change, in its own units; users with none count as 0.",
    );
    expect(std).toHaveAccessibleDescription('How much that value varies between users, in the same units.');
    expect(screen.queryByRole('slider', { name: 'Baseline Conversion Rate' })).toBeNull();
    // The effect is still relative.
    expect(screen.getByRole('slider', { name: 'Minimum Detectable Effect (relative)' })).toHaveValue('0.1');
  });

  it('plans the default mean as the server does, with the effect in the metric units', () => {
    renderMean();
    const plan = serverPlan(45, 12, 0.1);
    expect(figure('Sample Size per Variant')).toBe(plan.perVariant);
    expect(plan.perVariant).toBe('112');
    expect(total()).toBe(plan.total);
    expect(figure('MDE (absolute)')).toBe('+4.5');
    expect(screen.getByText('45 → 49.5')).toBeInTheDocument();
    expect(figure('MDE (absolute)')).not.toContain('%');
  });

  it.each([
    [0.01, 0.9, 3, '0.01 (99% confidence)', '0.90 (90%)', '3 (A/B/C test)'],
    [0.1, 0.7, 5, '0.10 (90% confidence)', '0.70 (70%)', '5 variants'],
    [0.05, 0.95, 4, '0.05 (95% confidence)', '0.95 (95%)', '4 (A/B/C/D test)'],
  ])('follows alpha %s, power %s and %s variants as the server does', (alpha, power, variants, a, p, v) => {
    renderMean();
    fireEvent.change(screen.getByLabelText('Significance Level (alpha)'), { target: { value: String(alpha) } });
    fireEvent.change(screen.getByLabelText('Statistical Power'), { target: { value: String(power) } });
    change('Number of Variants (including control)', String(variants));
    expect(screen.getByRole('option', { name: a })).toHaveProperty('selected', true);
    expect(screen.getByRole('option', { name: p })).toHaveProperty('selected', true);
    expect(screen.getByRole('option', { name: v })).toHaveProperty('selected', true);
    const plan = serverPlan(45, 12, 0.1, alpha, power, variants);
    expect(figure('Sample Size per Variant')).toBe(plan.perVariant);
    expect(total()).toBe(plan.total);
  });

  it("plans the guide's example and the API journey's mean as the server does", () => {
    renderMean();
    change('Minimum Detectable Effect (relative)', '0.05');
    expect(figure('Sample Size per Variant')).toBe(serverPlan(45, 12, 0.05).perVariant);
    expect(figure('Sample Size per Variant')).toBe('447');
    expect(total()).toBe('894');
    expect(figure('MDE (absolute)')).toBe('+2.25');

    change('Minimum Detectable Effect (relative)', '0.1');
    change('Baseline Mean per User', '0.2');
    change('Standard Deviation per User', '0.1');
    expect(figure('Sample Size per Variant')).toBe(serverPlan(0.2, 0.1, 0.1).perVariant);
    expect(figure('Sample Size per Variant')).toBe('393');
    // 0.2 * 0.1 is 0.020000000000000004 in floating point; the page shows 0.02.
    expect(figure('MDE (absolute)')).toBe('+0.02');
    expect(screen.getByText('0.2 → 0.22')).toBeInTheDocument();
  });

  it('draws the curve of the mean, each point a mean plan', () => {
    renderMean();
    const expected = computePowerCurve({
      baselineRate: 45, metricType: 'mean', baselineStd: 12, currentMde: 0.1,
    });
    expect(expected.length).toBeGreaterThan(10);
    const sizes = screen.getByTestId('power-curve').getAttribute('data-sizes');
    expect(sizes).toBe(expected.map((p) => p.sample_size_per_variant).join(','));
    // The marked point is the mean plan at the effect nearest the chosen one.
    const target = expected.find((p) => p.is_current_target);
    expect(target?.effect_size_relative).toBeCloseTo(0.0917, 3);
    const direct = computeSampleSize({
      baselineRate: 45, mde: target?.effect_size_relative as number, metricType: 'mean', baselineStd: 12,
    });
    expect(target?.sample_size_per_variant).toBe(direct.per_variant);
  });

  it('keeps the conversion rate plan as it was', () => {
    render(<PowerCalculatorPage />);
    settle();
    expect(screen.queryByTestId('power-calculator-mean')).toBeNull();
    expect(figure('Sample Size per Variant')).toBe('31,234');
    expect(figure('MDE (absolute)')).toBe('+0.50%');
    expect(screen.getByText('5.00% → 5.50%')).toBeInTheDocument();

    change('Metric Type', 'mean');
    expect(screen.getByTestId('power-calculator-mean')).toBeInTheDocument();
    change('Metric Type', 'proportion');
    expect(screen.queryByTestId('power-calculator-mean')).toBeNull();
    expect(screen.getByRole('slider', { name: 'Baseline Conversion Rate' })).toHaveValue('0.05');
    expect(figure('Sample Size per Variant')).toBe('31,234');
  });

  it('sends no request in either mode', () => {
    render(<PowerCalculatorPage />);
    settle();
    change('Metric Type', 'mean');
    change('Baseline Mean per User', '30');
    change('Metric Type', 'proportion');
    expect(fetchSpy).not.toHaveBeenCalled();
  });
});

describe('the mean fields refuse what cannot be planned', () => {
  const MEAN_ERROR = 'Enter a mean above 0: a mean of 0 or below cannot be planned with a relative effect.';
  const STD_ERROR = 'Enter a standard deviation above 0.';

  it.each([
    ['Baseline Mean per User', '0', MEAN_ERROR],
    ['Baseline Mean per User', '-1', MEAN_ERROR],
    ['Baseline Mean per User', '', MEAN_ERROR],
    ['Standard Deviation per User', '0', STD_ERROR],
    ['Standard Deviation per User', '', STD_ERROR],
  ])('"%s" of "%s" says so at the field and clears the figures', (label, value, message) => {
    renderMean();
    expect(figure('Sample Size per Variant')).toBe('112');

    change(label, value);
    const field = screen.getByLabelText(label);
    expect(field).toHaveAttribute('aria-invalid', 'true');
    expect(field).toHaveAccessibleDescription(expect.stringContaining(message));
    // The only alert is the field's: no banner, and no figure from before.
    expect(screen.getAllByRole('alert').map((a) => a.textContent)).toEqual([message]);
    expect(figure('Sample Size per Variant')).toBe('--');
    expect(total()).toBe('--');
    expect(figure('MDE (absolute)')).toBe('--');
    expect(screen.getByTestId('power-calculator-mean').textContent).not.toMatch(/NaN|Infinity|∞/);
    expect(document.body.textContent).not.toMatch(/NaN|Infinity|∞/);

    // A valid value again: the error goes, the plan comes back.
    change(label, label === 'Baseline Mean per User' ? '45' : '12');
    expect(field).not.toHaveAttribute('aria-invalid');
    expect(screen.queryAllByRole('alert')).toEqual([]);
    expect(figure('Sample Size per Variant')).toBe('112');
  });

  it.each([
    ['Standard Deviation per User', '1e200'],
    ['Standard Deviation per User', '1e-200'],
    ['Baseline Mean per User', '1e300'],
    ['Baseline Mean per User', '1e-200'],
  ])('"%s" of %s shows the API sentence and no figure', (label, value) => {
    renderMean();
    expect(figure('Sample Size per Variant')).toBe('112');

    change(label, value);
    expect(screen.getByRole('alert').textContent).toBe(vectors.out_of_range_message);
    expect(screen.getByLabelText(label)).not.toHaveAttribute('aria-invalid');
    expect(figure('Sample Size per Variant')).toBe('--');
    expect(figure('MDE (absolute)')).toBe('--');
    expect(document.body.textContent).not.toMatch(/NaN|Infinity|∞/);
  });
});

describe('the power calculator is accessible in both modes (axe-core in jsdom; colour contrast is not computable here)', () => {
  const axeOptions: axe.RunOptions = { rules: { 'color-contrast': { enabled: false } } };

  async function violations(node: Element) {
    jest.useRealTimers();
    const result = await axe.run(node, axeOptions);
    return result.violations.map((v) => `${v.id} (${v.impact}): ${v.nodes.map((n) => n.target).join(', ')}`);
  }

  it('has no axe violations for a conversion rate', async () => {
    const { container } = render(<PowerCalculatorPage />);
    settle();
    expect(await violations(container)).toEqual([]);
  });

  it('has no axe violations for a mean', async () => {
    const { container } = render(<PowerCalculatorPage />);
    settle();
    change('Metric Type', 'mean');
    expect(screen.getByTestId('power-calculator-mean')).toBeInTheDocument();
    expect(await violations(container)).toEqual([]);
  });

  it('has no axe violations with a field error', async () => {
    const { container } = render(<PowerCalculatorPage />);
    settle();
    change('Metric Type', 'mean');
    change('Standard Deviation per User', '0');
    expect(screen.getByRole('alert')).toHaveTextContent('Enter a standard deviation above 0.');
    expect(await violations(container)).toEqual([]);
  });
});
