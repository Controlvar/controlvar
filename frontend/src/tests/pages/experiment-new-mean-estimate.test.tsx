/**
 * Guided setup's Estimate step when the primary metric is a revenue, count,
 * duration or custom metric.
 *
 * The estimate plans a conversion rate. The results page's Sample Size tab
 * plans such a metric from the control's mean and standard deviation per
 * assigned user, so the intro says that, naming the metric's mean ("revenue
 * per user"), and a note says this estimate plans a conversion rate. The
 * metric the results plan is the primary one, or the first when none is
 * primary. With a conversion primary metric the intro is the conversion text,
 * word for word (experiment-new-guided.test.tsx holds the same literal), and
 * there is no note, whatever the other metrics are. The inputs and the request
 * do not change.
 */
import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import axe from 'axe-core';
import NewExperimentPage from '@/pages/experiments/new';
import { apiFetch } from '@/services/api';
import { STEP_HEADINGS } from '@/components/experiments/new/Wizard';
import { FUNNEL_STEPS_NOT_PLANNED, plannedMeanLabel } from '@/components/experiments/new/SampleSizeEstimate';
import { makeRouter, routedApi } from './helpers/apiMock';

jest.mock('@/services/api', () => ({
  ...jest.requireActual('@/services/api'),
  apiFetch: jest.fn(),
}));

let mockRouter = makeRouter();
jest.mock('next/router', () => ({ useRouter: () => mockRouter }));

jest.mock('next/head', () => {
  const Head = ({ children }: { children: React.ReactNode }) => <>{children}</>;
  Head.displayName = 'MockHead';
  return Head;
});

jest.mock('@/contexts/AuthContext', () => ({
  useOptionalAuth: () => null,
}));

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;

const SAMPLE_SIZE_PATH = '/api/v1/experiments/analysis/sample-size';
const ESTIMATE = {
  baseline_rate: 0.12,
  minimum_detectable_effect: 0.05,
  statistical_power: 0.8,
  significance_level: 0.05,
  is_one_sided: false,
  samples_per_variant: 47036,
  total_samples: 94072,
  estimated_duration_days: null,
  notes: null,
};

/** The intro with a conversion primary metric, as experiment-new-guided.test.tsx pins it. */
const CONVERSION_INTRO =
  'The minimum detectable effect you enter is saved with the experiment, and its results page plans the ' +
  'sample for it. The rest of this estimate is a guide and is not saved: the results page plans from the ' +
  "control variant's own conversion rate, at 80% power. This estimate plans at 5% significance, from the " +
  'confidence level above, before any correction.';

const meanIntro = (label: string) =>
  'The minimum detectable effect you enter is saved with the experiment, and its results page plans the ' +
  'sample for it. The rest of this estimate is a guide and is not saved: the results page plans from the ' +
  `control variant's own ${label} and its standard deviation, at 80% power. This estimate plans at 5% ` +
  'significance, from the confidence level above, before any correction.';

const meanNote = (label: string) =>
  `This estimate plans a conversion rate; the Sample Size tab plans ${label} once users arrive.`;

const setValue = (testId: string, value: string) =>
  fireEvent.change(screen.getByTestId(testId), { target: { value } });
const heading = () => screen.getByTestId('wizard-step-heading');
const next = () => fireEvent.click(screen.getByTestId('wizard-next'));
const back = () => fireEvent.click(screen.getByTestId('wizard-back'));
const intro = () => screen.getByTestId('estimate-intro').textContent;
const note = () => screen.queryByTestId('estimate-mean-note');
const estimateCalls = () => mockedApiFetch.mock.calls.filter(([p]) => p.split('?')[0] === SAMPLE_SIZE_PATH);

/** Guided setup to the Estimate step; `details` sets up the metrics on the Details step. */
function toEstimate(details: () => void) {
  render(<NewExperimentPage />);
  next();
  setValue('experiment-name', 'Basket size');
  details();
  next();
  next();
  expect(heading()).toHaveTextContent(STEP_HEADINGS.estimate);
}

/** A second metric of this type, which is not primary. */
function addMetric(type: string) {
  fireEvent.click(screen.getByTestId('add-metric'));
  setValue('metric-name-1', 'Second');
  setValue('metric-event-1', 'second_event');
  setValue('metric-type-1', type);
}

beforeEach(() => {
  mockedApiFetch.mockReset();
  mockedApiFetch.mockImplementation(
    routedApi([{ method: 'GET', path: SAMPLE_SIZE_PATH, handler: () => ESTIMATE }]) as unknown as typeof apiFetch,
  );
  mockRouter = makeRouter({ pathname: '/experiments/new', asPath: '/experiments/new', query: {}, isReady: true });
});

// #2599: the results page plans no sample for a funnel, so the step does not say it does.
const funnelLead = () => {
  setValue('metric-type-0', 'funnel');
  setValue('metric-0-step-0', 'cart_view');
  setValue('metric-0-step-1', 'purchase');
};

it('a funnel primary metric: says what it plans, and that the results page plans none', () => {
  toEstimate(funnelLead);
  expect(intro()).toBe(
    'The minimum detectable effect you enter is saved with the experiment. The rest of this estimate is a guide, ' +
      'for the share of users who reach the last step, and is not saved: the results page plans no sample for a ' +
      "funnel metric for now. It is at 80% power. It does not allow for the correction across the funnel's steps, " +
      'so a funnel can need more users than shown. This estimate plans at 5% significance, from the confidence ' +
      'level above, before any correction.',
  );
  expect(screen.getByLabelText('Baseline share reaching the last step (%)')).toBeInTheDocument();
  expect(note()).toBeNull();
});

it("a funnel under a correction: the intro says the steps' correction is left out; under none it does not", () => {
  toEstimate(funnelLead);
  expect(intro()).toContain(FUNNEL_STEPS_NOT_PLANNED);
  setValue('analysis-correction', 'none');
  expect(intro()).not.toContain(FUNNEL_STEPS_NOT_PLANNED);
  setValue('analysis-correction', 'bonferroni');
  expect(intro()).toContain(FUNNEL_STEPS_NOT_PLANNED);
});

describe('the Estimate step with a revenue, count, duration or custom primary metric', () => {
  it.each([
    ['revenue', 'revenue per user'],
    ['count', 'events per user'],
    ['duration', 'duration per user'],
    ['custom', 'value per user'],
  ])('a %s primary metric: the intro says the results plan %s, and a note says this estimate plans a conversion rate', (type, label) => {
    toEstimate(() => setValue('metric-type-0', type));
    expect(intro()).toBe(meanIntro(label));
    expect(note()?.textContent).toBe(meanNote(label));
  });

  it('a conversion primary metric with a revenue metric beside it: the intro is the conversion one and there is no note', () => {
    toEstimate(() => addMetric('revenue'));
    expect(intro()).toBe(CONVERSION_INTRO);
    expect(note()).not.toBeInTheDocument();
  });

  it('follows the primary metric: a revenue metric made primary adds the note, the conversion one made primary again removes it', () => {
    toEstimate(() => addMetric('revenue'));
    expect(note()).not.toBeInTheDocument();
    back();
    back();
    fireEvent.click(screen.getByTestId('metric-primary-1'));
    next();
    next();
    expect(note()?.textContent).toBe(meanNote('revenue per user'));
    back();
    back();
    fireEvent.click(screen.getByTestId('metric-primary-0'));
    next();
    next();
    expect(intro()).toBe(CONVERSION_INTRO);
    expect(note()).not.toBeInTheDocument();
  });

  it('keeps the inputs and sends the same request as for a conversion primary metric', async () => {
    toEstimate(() => setValue('metric-type-0', 'revenue'));
    expect(screen.getByLabelText('Baseline conversion rate (%)')).toBeInTheDocument();
    setValue('estimate-baseline', '12');
    setValue('estimate-mde', '5');
    fireEvent.click(screen.getByTestId('estimate-calculate'));
    expect(await screen.findByTestId('estimate-per-variant')).toHaveTextContent('47,036 users per variant');
    expect(estimateCalls()).toHaveLength(1);
    expect(estimateCalls()[0][1]).toEqual({
      query: {
        baseline_rate: 0.12,
        minimum_detectable_effect: 0.05,
        statistical_power: 0.8,
        significance_level: 0.05,
        variant_count: 2,
        correction_method: 'benjamini_hochberg',
      },
      redirectOn401: false,
    });
  });

  it('with the note showing, the Estimate step has no axe violations', async () => {
    toEstimate(() => setValue('metric-type-0', 'count'));
    expect(note()).toBeInTheDocument();
    const container = document.querySelector('body > div');
    if (!container) throw new Error('nothing rendered');
    // Colour contrast is not computable in jsdom.
    const result = await axe.run(container, { rules: { 'color-contrast': { enabled: false } } });
    expect(result.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(', ')}`)).toEqual([]);
  });
});

describe('plannedMeanLabel', () => {
  it.each([
    ['revenue', 'revenue per user'],
    ['count', 'events per user'],
    ['duration', 'duration per user'],
    ['custom', 'value per user'],
  ])('names a %s metric\'s mean: %s', (type, label) => {
    expect(plannedMeanLabel(type)).toBe(label);
  });

  it.each([['conversion'], ['ratio'], [''], [undefined]])('is null for %p: the conversion text stays', (type) => {
    expect(plannedMeanLabel(type)).toBeNull();
  });
});
