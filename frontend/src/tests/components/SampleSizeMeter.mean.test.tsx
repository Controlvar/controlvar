/**
 * The Sample Size tab of a revenue, count, duration or custom metric plans its
 * mean per user (#2214): the server answers `analysed_as: "mean"` with
 * `baseline_mean` and `baseline_std_dev`, and the tab's inputs are those two,
 * in the metric's own units. A plan without `analysed_as: "mean"` (a
 * conversion metric, or a server older than the mean plan) keeps the
 * conversion rate's text exactly: the literals below were read from the tab
 * before the mean plan existed.
 */
import React from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import axe from 'axe-core';
import {
  MEAN_PROBLEMS,
  SampleSizeMeter,
} from '@/components/results/ResultsDashboard/SampleSizeMeter';
import { SampleSizeResult } from '@/types/results';

/** A conversion plan from an observed control rate (SampleSizeMeter.test.tsx's). */
const conversion: SampleSizeResult = {
  required_sample_size_per_variant: 5000,
  current_sample_size_per_variant: 2000,
  is_adequate: false,
  achieved_power: 0.45,
  days_to_significance: null,
  projected_completion_date: null,
  baseline_rate: 0.0234,
  mde: 0.137,
  confidence_level: 0.9,
  power_target: 0.95,
  baseline_source: 'observed',
  baseline_users: 2140,
  metric_id: 'm-1',
  metric_name: 'Checkout',
  metric_type: 'conversion',
  analysed_as: 'conversion',
  alpha: 0.1,
  comparisons: 1,
  correction_method: 'none',
  mde_absolute: 0.0032058,
  unavailable_reason: null,
  guide_only_reasons: [],
};

/** A revenue metric's mean plan, from the control's 12.40 per user. */
const mean: SampleSizeResult = {
  ...conversion,
  required_sample_size_per_variant: 69520,
  current_sample_size_per_variant: 4812,
  achieved_power: 0.11,
  baseline_rate: null,
  mde: 0.05,
  mde_source: 'default',
  confidence_level: 0.95,
  power_target: 0.8,
  alpha: 0.05,
  baseline_users: 4812,
  metric_name: 'Revenue',
  metric_type: 'revenue',
  analysed_as: 'mean',
  baseline_mean: 12.4,
  baseline_std_dev: 58.2,
  mde_absolute: 0.62,
};

/** The conversion tab's whole text before the mean plan, for `conversion`. */
const CONVERSION_TEXT =
  'Calculated fromThese inputs are not saved with the experiment. Change them to see a different plan.Baseline conversion rate (%)Observed in control so far: 2.34% (2,140 users). It can be up to five minutes newer than the rate on the Overview.Minimum detectable effect, relative (%)Default — no effect was saved with this experiment. Change it to see the plan for another effect. 5% means 12% → 12.6%, not 17%.Power80%90%95%Default.Significance (two-sided)5%1%10%From the experiment\'s settings.Planned for Checkout, analysed as a conversion rate (a two-proportion test). Variants: 2 (from this experiment).RecalculatePlanned sample (for the planned effect)5,000 users per variant (10,000 in total across 2 variants) at 95% power and 10% significance, two-sided.Smallest variant: 2,000 of 5,000 (40%)40% of planned samplePower to detect a 13.7% lift at the current sample: 45%';

/** The same for a revenue metric planned as a conversion by an older server. */
const OLDER_SERVER_REVENUE_TEXT =
  'Calculated fromThese inputs are not saved with the experiment. Change them to see a different plan.Baseline conversion rate (%)Observed in control so far: 2.34% (2,140 users). It can be up to five minutes newer than the rate on the Overview.Minimum detectable effect, relative (%)Default — no effect was saved with this experiment. Change it to see the plan for another effect. 5% means 12% → 12.6%, not 17%.Power80%90%95%Default.Significance (two-sided)5%1%10%From the experiment\'s settings.Planned for Revenue, analysed as a conversion rate (a two-proportion test). Variants: 2 (from this experiment).Revenue is analysed as revenue per user, but this plan is for the share of users who send purchase (a two-proportion test). With an older server, this tab plans conversion rates only. To plan revenue per user itself, send metric_type mean to POST /api/v1/power/sample-size: see Planning a mean in the Statistical Power Analysis guide.RecalculatePlanned sample (for the planned effect)5,000 users per variant (10,000 in total across 2 variants) at 95% power and 10% significance, two-sided.Smallest variant: 2,000 of 5,000 (40%)40% of planned samplePower to detect a 13.7% lift at the current sample: 45%';

/** A conversion plan with nothing to plan from, read-only. */
const CONVERSION_NO_DATA_TEXT =
  "Calculated fromThese inputs are not saved with the experiment. Change them to see a different plan.Baseline conversion rate (%)No control user has converted yet, so there is no rate to plan from. Enter the rate you expect.Minimum detectable effect, relative (%)Default — no effect was saved with this experiment. Change it to see the plan for another effect. 5% means 12% → 12.6%, not 17%.Power80%90%95%Default.Significance (two-sided)5%1%10%From the experiment's settings.Planned for Checkout, analysed as a conversion rate (a two-proportion test). Variants: 2 (from this experiment).No control user has converted yet, so there is no rate to plan from. Enter the rate you expect.";

const axeOptions: axe.RunOptions = { rules: { 'color-contrast': { enabled: false } } };

describe('the Sample Size tab of a mean metric', () => {
  it('asks for the baseline per user and the standard deviation, each with its label', () => {
    render(<SampleSizeMeter data={mean} onRecalculate={jest.fn()} />);
    expect(screen.getByLabelText('Baseline revenue per user')).toHaveValue('12.4');
    expect(screen.getByLabelText('Standard deviation per user')).toHaveValue('58.2');
    expect(screen.queryByLabelText('Baseline conversion rate (%)')).toBeNull();
  });

  it('says what the plan was calculated from, in the metric’s units (C1: no percentage)', () => {
    render(<SampleSizeMeter data={mean} onRecalculate={jest.fn()} />);
    const source = screen.getByTestId('sample-size-baseline-source');
    expect(source).toHaveTextContent(
      'Observed in control so far: 12.40 per user, standard deviation 58.20, over 4,812 users (users with none count as 0). It can be up to five minutes newer than the mean on the Overview.',
    );
    expect(source.textContent).not.toContain('%');
    expect(screen.getByTestId('sample-size-mde-source')).toHaveTextContent('5% means 12.40 → 13.02.');
    const metric = screen.getByTestId('sample-size-metric');
    expect(metric).toHaveTextContent(
      'Planned for Revenue, analysed as revenue per user (a two-sample test of means). Variants: 2 (from this experiment).',
    );
    expect(metric.textContent).not.toContain('%');
    // The note that the plan is for the share of users is gone.
    expect(screen.queryByTestId('sample-size-metric-type-note')).toBeNull();
  });

  it('describes each input by its help', () => {
    render(<SampleSizeMeter data={mean} onRecalculate={jest.fn()} />);
    const source = screen.getByTestId('sample-size-baseline-source');
    expect(screen.getByLabelText('Baseline revenue per user')).toHaveAttribute(
      'aria-describedby',
      source.id,
    );
    const std = screen.getByLabelText('Standard deviation per user');
    const described = (std.getAttribute('aria-describedby') ?? '').split(' ');
    expect(described).toContain(source.id);
    expect(document.getElementById(described[0])).toHaveTextContent(
      "In the metric's units, above 0.",
    );
  });

  it('names a count metric by what it counts', () => {
    render(<SampleSizeMeter data={{ ...mean, metric_type: 'count', metric_name: 'Searches' }} />);
    expect(screen.getByLabelText('Baseline events per user')).toBeInTheDocument();
    expect(screen.getByTestId('sample-size-metric')).toHaveTextContent(
      'Planned for Searches, analysed as events per user (a two-sample test of means).',
    );
  });

  it('sends the two together once either is changed, from the keyboard', async () => {
    const onRecalculate = jest.fn();
    render(<SampleSizeMeter data={mean} onRecalculate={onRecalculate} />);
    const baseline = screen.getByLabelText('Baseline revenue per user');
    await userEvent.click(baseline);
    await userEvent.clear(baseline);
    await userEvent.type(baseline, '15{enter}');
    expect(onRecalculate).toHaveBeenCalledWith({ baseline_mean: 15, baseline_std_dev: 58.2 });
  });

  it('sends neither when nothing was changed', async () => {
    const onRecalculate = jest.fn();
    render(<SampleSizeMeter data={mean} onRecalculate={onRecalculate} />);
    await userEvent.click(screen.getByRole('button', { name: 'Recalculate' }));
    expect(onRecalculate).toHaveBeenCalledWith({});
  });

  it.each([
    ['one of the two empty', '', '58.2', MEAN_PROBLEMS.pair],
    ['a baseline of 0', '0', '58.2', MEAN_PROBLEMS.mean],
    ['a baseline that is not a number', 'abc', '58.2', MEAN_PROBLEMS.mean],
    ['a negative standard deviation', '12.4', '-1', MEAN_PROBLEMS.stdDev],
    ['a standard deviation of 0', '12.4', '0', MEAN_PROBLEMS.stdDev],
  ])('refuses %s in the alert region, and sends nothing', async (_name, m, s, problem) => {
    const onRecalculate = jest.fn();
    render(<SampleSizeMeter data={mean} onRecalculate={onRecalculate} />);
    const baseline = screen.getByLabelText('Baseline revenue per user');
    const std = screen.getByLabelText('Standard deviation per user');
    await userEvent.clear(baseline);
    if (m) await userEvent.type(baseline, m);
    await userEvent.clear(std);
    if (s) await userEvent.type(std, s);
    await userEvent.click(screen.getByRole('button', { name: 'Recalculate' }));
    expect(screen.getByRole('alert')).toHaveTextContent(problem);
    expect(onRecalculate).not.toHaveBeenCalled();
  });

  it('clears both to go back to the control’s values', async () => {
    const onRecalculate = jest.fn();
    render(
      <SampleSizeMeter
        data={{ ...mean, baseline_source: 'request', baseline_users: null }}
        overrides={{ baseline_mean: 12.4, baseline_std_dev: 58.2 }}
        onRecalculate={onRecalculate}
      />,
    );
    expect(screen.getByTestId('sample-size-baseline-source')).toHaveTextContent('Entered by you.');
    await userEvent.click(screen.getByRole('button', { name: "Use the control's values so far" }));
    expect(onRecalculate).toHaveBeenCalledWith({});
  });

  it.each([
    [
      'control_mean_zero',
      "The control's mean so far is 0, so no effect can be relative to it. Enter the mean and standard deviation you expect.",
    ],
    [
      'control_std_dev_zero',
      "The control's values so far do not vary, or there is only one control user so far, so there is no spread to plan from. Enter the mean and standard deviation you expect.",
    ],
    ['no_control_data', 'Not enough control data yet — enter the mean and standard deviation you expect.'],
  ] as const)('says why there is no plan: %s', (reason, text) => {
    render(
      <SampleSizeMeter
        data={{
          ...mean,
          required_sample_size_per_variant: null,
          achieved_power: null,
          baseline_mean: null,
          baseline_std_dev: null,
          baseline_source: null,
          mde_absolute: null,
          unavailable_reason: reason,
        }}
      />,
    );
    expect(screen.getByTestId('sample-size-unavailable')).toHaveTextContent(text);
    expect(screen.getByTestId('sample-size-baseline-source')).toHaveTextContent(text);
    expect(screen.getByTestId('sample-size-mde-source')).toHaveTextContent('5% means 12.40 → 13.02.');
  });

  it('has no axe violations, with a problem shown too (colour contrast is not computable in jsdom)', async () => {
    const { container } = render(<SampleSizeMeter data={mean} onRecalculate={jest.fn()} />);
    expect((await axe.run(container, axeOptions)).violations).toEqual([]);
    await userEvent.clear(screen.getByLabelText('Standard deviation per user'));
    await userEvent.type(screen.getByLabelText('Standard deviation per user'), '-1');
    await userEvent.click(screen.getByRole('button', { name: 'Recalculate' }));
    expect(screen.getByRole('alert')).toBeInTheDocument();
    expect((await axe.run(container, axeOptions)).violations).toEqual([]);
  });
});

describe('the Sample Size tab of a conversion plan is unchanged', () => {
  it('a conversion metric’s text is byte-identical (C11)', () => {
    const { container } = render(<SampleSizeMeter data={conversion} onRecalculate={jest.fn()} />);
    expect(container.textContent).toBe(CONVERSION_TEXT);
  });

  it('a conversion metric with nothing to plan from is byte-identical (C11)', () => {
    const { container } = render(
      <SampleSizeMeter
        data={{
          ...conversion,
          required_sample_size_per_variant: null,
          achieved_power: null,
          baseline_rate: null,
          baseline_source: null,
          baseline_users: null,
          unavailable_reason: 'no_control_conversions',
        }}
      />,
    );
    expect(container.textContent).toBe(CONVERSION_NO_DATA_TEXT);
  });

  it('a revenue metric planned without analysed_as "mean" keeps today’s text (C2)', () => {
    const { container } = render(
      <SampleSizeMeter
        data={{ ...conversion, metric_type: 'revenue', metric_name: 'Revenue' }}
        onRecalculate={jest.fn()}
        eventName="purchase"
      />,
    );
    expect(container.textContent).toBe(OLDER_SERVER_REVENUE_TEXT);
  });
});
