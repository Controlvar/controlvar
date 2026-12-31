/**
 * Funnel metrics (beta, #2599) in the dashboard: defining one in the metrics
 * editor and the metric library, what a save sends, what the forms refuse, and
 * how the results show its steps.
 */
import React, { useReducer } from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import '@testing-library/jest-dom';
import { ExperimentDesignForm } from '@/components/experiments/ExperimentDesignForm';
import { LibraryMetricForm } from '@/components/experiments/LibraryMetricForm';
import { CORRECTION_HELP } from '@/components/experiments/new/AnalysisSettingsFields';
import { MetricsEditor } from '@/components/experiments/new/MetricsEditor';
import {
  banditMetricProblem,
  buildCreatePayload,
  buildDesignPayload,
  checkDesign,
  checkMetrics,
  createInitialFormState,
  experimentFormReducer,
  ExperimentFormState,
  formStateFromExperiment,
  metricFieldProblem,
  MetricFormData,
  sequentialConfigProblem,
} from '@/components/experiments/new/formState';
import { MetricComparisonTable, OF_PREVIOUS_FOOTNOTE } from '@/components/results/MetricComparison/MetricComparisonTable';
import { analysisSentence } from '@/components/results/ResultsDashboard/ExperimentSummary';
import { ExperimentsService } from '@/services/experiments';
import { LibraryMetric } from '@/services/metricLibrary';
import { Experiment } from '@/types/experiments';
import { ExperimentResultsResponse, FunnelStepVariantResult, MetricResult, VariantResult } from '@/types/results';
import {
  FUNNEL_NO_GUARDRAIL,
  FUNNEL_NOT_SAVED,
  SEQUENTIAL_NO_FUNNEL,
  stepsProblem,
} from '@/utils/funnel';
import {
  changedHere,
  changesBody,
  createBody,
  draftOf,
  draftProblems,
  fieldRefusals,
  NEW_LIBRARY_DRAFT,
  stepsNotSaved,
  valueWords,
} from '@/utils/metricLibrary';
import { ApiError } from '@/services/api';

const STEPS = ['cart_view', 'add_address', 'purchase'];

const row = (over: Partial<MetricFormData> = {}): MetricFormData => ({
  name: 'Purchase funnel',
  event_name: '',
  metric_type: 'funnel',
  is_primary: true,
  steps: STEPS,
  ...over,
});

const stateWith = (metrics: MetricFormData[], over: Partial<ExperimentFormState> = {}): ExperimentFormState => ({
  ...createInitialFormState(),
  name: 'E',
  metrics,
  ...over,
});

const EXPERIMENT = {
  id: 'e1',
  name: 'E',
  status: 'draft',
  experiment_type: 'a_b',
  variants: [
    { id: 'c', name: 'Control', is_control: true, traffic_allocation: 50 },
    { id: 't', name: 'Treatment', is_control: false, traffic_allocation: 50 },
  ],
  metrics: [
    {
      id: 'm',
      name: 'Purchase funnel',
      event_name: 'cart_view',
      metric_type: 'funnel',
      is_primary: true,
      definition: { steps: STEPS },
    },
  ],
} as unknown as Experiment;

const LIBRARY: LibraryMetric = {
  id: 'l1',
  name: 'Purchase funnel',
  description: null,
  event_name: 'cart_view',
  metric_type: 'funnel',
  lower_is_better: false,
  conversion_window_hours: null,
  definition: { steps: STEPS },
  archived: false,
  archived_at: null,
  experiment_count: 0,
  created_at: '2026-12-30T00:00:00Z',
  updated_at: '2026-12-30T00:00:00Z',
};

describe('the steps a form takes', () => {
  it.each([
    [['a'], 'a funnel takes 2 to 6 steps.'],
    [['a', 'b', 'c', 'd', 'e', 'f', 'g'], 'a funnel takes 2 to 6 steps.'],
    [['a', 'b', ' '], 'step 3 needs an event name.'],
    [['a', 'b', 'b '], 'steps 2 and 3 have the same event name.'],
    [['a', 'x'.repeat(101)], "step 2's event name is over 100 characters."],
    [['a', 'b', 'a'], undefined],
  ])('%j', (steps, message) => {
    expect(stepsProblem(steps)?.message).toBe(message);
  });
});

/** The editor on the real reducer. */
function Editor({ metrics, bandit = false }: { metrics: MetricFormData[]; bandit?: boolean }) {
  const [state, dispatch] = useReducer(experimentFormReducer, stateWith(metrics));
  return (
    <>
      <MetricsEditor metrics={state.metrics} dispatch={dispatch} bandit={bandit} />
      <pre data-testid="sent">{JSON.stringify(buildCreatePayload(state).metrics[0])}</pre>
    </>
  );
}
const sent = () => JSON.parse(screen.getByTestId('sent').textContent ?? '');

describe('the metrics editor', () => {
  it('offers a funnel, starts it at two steps and sends its first step as the event name', () => {
    render(<Editor metrics={[row({ metric_type: 'conversion', event_name: 'cart_view', steps: undefined })]} />);
    fireEvent.change(screen.getByTestId('metric-type-0'), { target: { value: 'funnel' } });
    expect(screen.queryByTestId('metric-event-0')).toBeNull();
    expect(screen.getByLabelText('Step 1 event')).toHaveValue('cart_view');
    expect(screen.queryByLabelText('Step 3 event')).toBeNull();
    expect(screen.queryByText('Remove step 1')).toBeNull();
    fireEvent.change(screen.getByLabelText('Step 2 event'), { target: { value: ' purchase ' } });
    expect(sent()).toMatchObject({
      metric_type: 'funnel',
      event_name: 'cart_view',
      definition: { steps: ['cart_view', 'purchase'] },
    });
  });

  it('keeps the typed steps while another type is chosen, and sends only the chosen type’s fields', () => {
    render(<Editor metrics={[row({ event_name: 'purchase' })]} />);
    const type = screen.getByTestId('metric-type-0');
    fireEvent.change(type, { target: { value: 'conversion' } });
    expect(sent()).not.toHaveProperty('definition');
    expect(sent().event_name).toBe('purchase');
    fireEvent.change(type, { target: { value: 'funnel' } });
    expect(sent().definition).toEqual({ steps: STEPS });
  });

  it('moves focus to an added step, and to the one before a removed step', () => {
    render(<Editor metrics={[row()]} />);
    fireEvent.click(screen.getByText('+ Add step'));
    expect(screen.getByLabelText('Step 4 event')).toHaveFocus();
    fireEvent.click(screen.getByRole('button', { name: 'Remove step 3 (purchase)' }));
    expect(screen.getByLabelText('Step 2 event')).toHaveFocus();
    expect(sent().definition).toEqual({ steps: ['cart_view', 'add_address', ''] });
  });

  it('takes no seventh step', () => {
    render(<Editor metrics={[row({ steps: ['a', 'b', 'c', 'd', 'e', 'f'] })]} />);
    expect(screen.queryByText('+ Add step')).toBeNull();
    expect(screen.getByText('A funnel takes at most 6 steps.')).toBeInTheDocument();
  });

  it('offers no guardrail on a funnel, and says why', () => {
    render(<Editor metrics={[row()]} />);
    expect(screen.queryByTestId('metric-guardrail-0')).toBeNull();
    expect(screen.getByText(FUNNEL_NO_GUARDRAIL)).toBeInTheDocument();
  });
});

describe('what the forms refuse before a request', () => {
  it('names the metric and focuses the step', () => {
    const state = stateWith([row({ steps: ['cart_view', 'purchase', ''] })]);
    expect(checkMetrics(state.metrics)).toBe('“Purchase funnel”: step 3 needs an event name.');
    expect(metricFieldProblem(state)?.field).toBe('step_2');
    expect(
      checkDesign({ ...formStateFromExperiment(EXPERIMENT), metrics: state.metrics })?.field,
    ).toEqual({ list: 'metrics', index: 0, field: 'step_2' });
  });

  it('a guardrail left ticked from another type', () => {
    expect(checkMetrics([row({ guardrail_on: true, guardrail_threshold_text: '5' })])).toBe(FUNNEL_NO_GUARDRAIL);
  });

  it('a bandit’s primary metric, but not its other metrics', () => {
    const other = row({ name: 'P', metric_type: 'conversion', event_name: 'purchase' });
    expect(banditMetricProblem(stateWith([row()], { type: 'bandit' }))?.field).toBe('metric_type');
    expect(banditMetricProblem(stateWith([other, row({ is_primary: false })], { type: 'bandit' }))).toBeNull();
    expect(banditMetricProblem(stateWith([row()]))).toBeNull();
  });

  it('sequential testing on a funnel primary metric', () => {
    expect(sequentialConfigProblem(stateWith([row()], { sequentialEnabled: true }))).toBe(SEQUENTIAL_NO_FUNNEL);
    expect(sequentialConfigProblem(stateWith([row({ is_primary: false })], { sequentialEnabled: true }))).toBeNull();
    expect(sequentialConfigProblem(stateWith([row()]))).toBeNull();
  });

  // The API refuses an absolute target and a ROPE on a funnel lead: neither is
  // ever built from this form, so neither can be sent for one.
  it('never sends an absolute target or a ROPE for a funnel lead', () => {
    const body = buildCreatePayload(
      stateWith([row()], {
        decisionCriteria: { targetText: '5', daysText: '7', kind: 'relative' },
        bayesianEnabled: true,
        bayesianConfig: { ...createInitialFormState().bayesianConfig, alpha: '2' },
      }),
    );
    expect(body.decision_criteria?.target_effect).toEqual({ kind: 'relative', value: 0.05 });
    expect(body.bayesian_config).toBeDefined();
    expect(body.bayesian_config).not.toHaveProperty('rope');
  });
});

describe('a draft’s design edit', () => {
  it('sends the stored steps back unchanged, and none when the type changes', () => {
    const state = formStateFromExperiment(EXPERIMENT);
    expect(buildDesignPayload(state).metrics[0]).toMatchObject({
      event_name: 'cart_view',
      metric_type: 'funnel',
      definition: { steps: STEPS },
    });
    const conversion = { ...state, metrics: [{ ...state.metrics[0], metric_type: 'conversion' as const }] };
    expect(buildDesignPayload(conversion).metrics[0].definition).toBeNull();
  });

  const save = async (definition: unknown) => {
    const onSaved = jest.fn();
    const answer = { ...EXPERIMENT, metrics: [{ ...EXPERIMENT.metrics[0], definition }] } as Experiment;
    const update = jest.spyOn(ExperimentsService, 'updateDesign').mockResolvedValue(answer);
    render(
      <ExperimentDesignForm experiment={EXPERIMENT} onSaved={onSaved} onCancel={jest.fn()} describeError={() => 'x'} />,
    );
    fireEvent.change(screen.getByLabelText('Step 2 event'), { target: { value: 'add_card' } });
    fireEvent.submit(screen.getByTestId('design-form'));
    await waitFor(() => expect(update).toHaveBeenCalledTimes(1));
    update.mockRestore();
    return onSaved;
  };

  it('is saved when the answer carries the steps sent', async () => {
    const onSaved = await save({ steps: ['cart_view', 'add_card', 'purchase'] });
    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1));
  });

  it.each([[undefined], [null], [{ steps: STEPS }]])(
    'says so, and is not saved, when the answer carries %j',
    async (definition) => {
      const onSaved = await save(definition);
      expect(await screen.findByText(FUNNEL_NOT_SAVED)).toBeInTheDocument();
      expect(onSaved).not.toHaveBeenCalled();
    },
  );
});

describe('the metric library', () => {
  it('creates a funnel, and changes only what changed', () => {
    const draft = { ...NEW_LIBRARY_DRAFT, name: 'F', metric_type: 'funnel' as const, steps: STEPS };
    expect(createBody(draft)).toMatchObject({ event_name: 'cart_view', definition: { steps: STEPS } });
    expect(changesBody(LIBRARY, draftOf(LIBRARY))).toEqual({});
    const later = ['cart_view', 'purchase'];
    expect(changesBody(LIBRARY, { ...draftOf(LIBRARY), steps: later })).toEqual({ definition: { steps: later } });
    expect(changesBody(LIBRARY, { ...draftOf(LIBRARY), steps: ['view', 'purchase'] })).toEqual({
      event_name: 'view',
      definition: { steps: ['view', 'purchase'] },
    });
    expect(changesBody(LIBRARY, { ...draftOf(LIBRARY), metric_type: 'conversion' })).toEqual({
      metric_type: 'conversion',
    });
  });

  it('refuses a blank step at the step, and shows the API’s refusal of one', () => {
    const onSubmit = jest.fn();
    render(
      <LibraryMetricForm
        idPrefix="p"
        heading="H"
        submitLabel="Save"
        initial={{ ...draftOf(LIBRARY), steps: ['cart_view', ''] }}
        busy={false}
        error={null}
        onSubmit={onSubmit}
        onCancel={jest.fn()}
      />,
    );
    expect(screen.queryByTestId('library-metric-event')).toBeNull();
    fireEvent.click(screen.getByTestId('library-metric-submit'));
    expect(onSubmit).not.toHaveBeenCalled();
    expect(screen.getByLabelText('Step 2 event')).toHaveFocus();
    expect(screen.getByLabelText('Step 2 event')).toHaveAttribute('aria-invalid', 'true');
    expect(screen.getByTestId('library-metric-definition-error')).toHaveTextContent('Step 2 needs an event name.');
    const refused = new ApiError({
      status: 422,
      detail: [{ loc: ['body', 'definition', 'steps', 1], msg: 'refused', type: 'x' }],
    });
    expect(fieldRefusals(refused)).toEqual({ definition: 'refused' });
    expect(draftProblems(draftOf(LIBRARY))).toEqual({});
  });

  it('says when an answer does not carry the steps sent', () => {
    expect(stepsNotSaved({ definition: { steps: STEPS } }, LIBRARY)).toBeNull();
    expect(stepsNotSaved({ definition: { steps: STEPS } }, { ...LIBRARY, definition: null })).toBe(FUNNEL_NOT_SAVED);
    expect(stepsNotSaved({}, { ...LIBRARY, definition: null })).toBeNull();
  });

  it('a pick copies the steps, and a changed step is named', () => {
    const state = experimentFormReducer(stateWith([]), {
      type: 'pickLibraryMetric',
      pick: { ...LIBRARY, library_metric_id: LIBRARY.id },
    });
    expect(state.metrics[0].steps).toEqual(STEPS);
    expect(changedHere(state.metrics[0])).toEqual([]);
    expect(changedHere({ ...state.metrics[0], steps: ['cart_view', 'purchase'] })).toEqual(['steps']);
    expect(valueWords('definition', { steps: STEPS })).toBe('cart_view, then add_address, then purchase');
  });
});

// --- the results -----------------------------------------------------------------

const USERS = 1000;
const DONE = { Control: [500, 150, 75], Treatment: [500, 200, 90] };

function variantAt(name: 'Control' | 'Treatment', step: number): FunnelStepVariantResult {
  const done = DONE[name];
  const share = done[step] / USERS;
  const control = DONE.Control[step] / USERS;
  const treatment = name === 'Treatment';
  return {
    variant_id: name,
    variant_name: name,
    is_control: !treatment,
    sample_size: USERS,
    conversions: done[step],
    mean: share,
    std_dev: 0.3,
    confidence_interval: [share - 0.01, share + 0.01],
    p_value: treatment ? 0.01 : null,
    adjusted_p_value: treatment ? 0.03 : null,
    is_significant: treatment && step === 1,
    effect_size: treatment ? 0.1 : null,
    effect_size_label: treatment ? 'negligible' : null,
    relative_improvement_pct: treatment ? (share / control - 1) * 100 : null,
    relative_improvement_pct_ci: treatment ? [1, 60] : null,
    absolute_difference: treatment ? share - control : null,
    absolute_difference_ci: treatment ? [0.001, 0.05] : null,
    incremental_impact: treatment ? done[step] - DONE.Control[step] : null,
    incremental_impact_ci: treatment ? [1, 50] : null,
    power: null,
    share_of_previous_step: step === 0 ? null : done[step] / done[step - 1],
  } as FunnelStepVariantResult;
}

const at = (step: number) => [variantAt('Control', step), variantAt('Treatment', step)];
const FUNNEL: MetricResult = {
  metric_id: 'm',
  metric_name: 'Purchase funnel',
  metric_type: 'funnel',
  is_primary: true,
  lower_is_better: false,
  analysis: 'funnel',
  has_significant_result: false,
  winning_variant_id: null,
  variants: at(2) as VariantResult[],
  funnel_steps: STEPS.map((event_name, i) => ({ step: i + 1, event_name, variants: at(i) })),
} as unknown as MetricResult;

const table = () =>
  render(<MetricComparisonTable metrics={[FUNNEL]} confidenceLevel={0.95} correctionMethod="bonferroni" />);

describe('a funnel in the results table', () => {
  it('has one row per step under each variant, in the funnel’s order under every sort', () => {
    table();
    const order = () =>
      screen.getAllByTestId('funnel-step-row').map((tr) => `${tr.dataset.variantId}:${tr.dataset.step}`);
    const buttons = screen.getAllByRole('columnheader').flatMap((th) => within(th).queryAllByRole('button'));
    expect(buttons.length).toBe(6);
    for (const button of buttons) {
      for (let click = 0; click < 2; click += 1) {
        fireEvent.click(button);
        const seen = order();
        const first = seen[0].split(':')[0];
        const second = first === 'Control' ? 'Treatment' : 'Control';
        expect(seen).toEqual([first, second].flatMap((v) => [1, 2, 3].map((n) => `${v}:${n}`)));
      }
    }
  });

  it('names each step in a row header, with its share of the assigned users', () => {
    table();
    expect(screen.getAllByRole('rowheader', { name: 'Purchase funnel, step 2: add_address' })).toHaveLength(2);
    const step = screen
      .getAllByTestId('funnel-step-row')
      .find((tr) => tr.dataset.variantId === 'Treatment' && tr.dataset.step === '2') as HTMLElement;
    expect(step).toHaveTextContent('20.00%');
    expect(step).toHaveTextContent('of assigned users');
  });

  it('shows the share of the previous step in plain grey, with no verdict, and says what it is not', () => {
    table();
    const shares = screen.getAllByTestId('of-previous-step');
    expect(shares.map((s) => s.textContent)).toEqual([
      '30.00% of the previous step',
      '50.00% of the previous step',
      '40.00% of the previous step',
      '45.00% of the previous step',
    ]);
    for (const share of shares) expect(share.className).toBe('text-xs text-slate-600');
    expect(screen.getByTestId('of-previous-footnote')).toHaveTextContent(OF_PREVIOUS_FOOTNOTE);
  });

  it('is never called a conversion rate or a rate', () => {
    const { container } = table();
    expect(within(container).queryByText(/conversion rate/i)).toBeNull();
    const cells = Array.from(container.querySelectorAll('td, tbody th')).map((cell) => cell.textContent ?? '');
    expect(cells.some((text) => /share of users who reached the last step/.test(text))).toBe(true);
    expect(cells.filter((text) => /\brate|convert/i.test(text))).toEqual([]);
  });

  it('counts every step in the correction it names', () => {
    table();
    expect(screen.getByTestId('funnel-adjusted-p-footnote')).toHaveTextContent('every step, for every variant');
    expect(screen.queryByTestId('adjusted-p-footnote')).toBeNull();
    expect(screen.getAllByText('unadjusted 0.0100')).toHaveLength(4);
  });
});

describe('the correction on a two-variant funnel', () => {
  const pOf = (p: number | null) => ({ is_control: false, p_value: p });
  const plain = { metric_id: 'c', variants: [{ is_control: true, p_value: null }, pOf(0.2)], funnel_steps: null };
  const funnel = {
    metric_id: 'f',
    variants: plain.variants,
    funnel_steps: [1, 2, 3].map((step) => ({ step, event_name: `e${step}`, variants: plain.variants })),
  };
  const sentence = (...metrics: unknown[]) =>
    analysisSentence({
      confidence_level: 0.95,
      correction_method: 'benjamini_hochberg',
      metrics,
    } as unknown as ExperimentResultsResponse);

  it('says up to the largest number of comparisons when the metrics differ in it', () => {
    expect(sentence(funnel, plain)).toBe(
      '95% confidence · Benjamini-Hochberg correction for up to 3 comparisons with the control on each metric',
    );
    expect(sentence(funnel, funnel)).toBe(
      '95% confidence · Benjamini-Hochberg correction for the 3 comparisons with the control on each metric',
    );
    expect(sentence(plain, plain)).toBe(
      '95% confidence · one comparison with the control on each metric, so no correction is needed',
    );
  });

  it('the form does not say the correction only matters with three variants', () => {
    expect(CORRECTION_HELP).toContain(
      'only matters with three or more variants, or for a funnel metric, whose steps are corrected together',
    );
  });
});
