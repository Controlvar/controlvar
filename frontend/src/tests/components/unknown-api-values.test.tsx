/**
 * A value of the API's that this dashboard does not know (the API is newer
 * than the dashboard, during an upgrade say) never crashes a page and never
 * reads as another, known value. The neutral text stands in for it, and the
 * value itself is not shown.
 */
import React from 'react';
import { render, screen, within } from '@testing-library/react';
import { UserTable } from '@/components/admin/users/UserTable';
import { EditUserModal } from '@/components/admin/users/EditUserModal';
import { ExperimentVarianceReductionSection } from '@/components/experiments/ExperimentVarianceReductionSection';
import { BayesianPanel } from '@/components/results/Bayesian/BayesianPanel';
import { CupedResultsPanel } from '@/components/results/Cuped/CupedResultsPanel';
import { MetricComparisonTable } from '@/components/results/MetricComparison/MetricComparisonTable';
import { analysisSentence, ExperimentSummary } from '@/components/results/ResultsDashboard/ExperimentSummary';
import { verdictWords } from '@/components/results/ResultsDashboard/RecordDecisionPanel';
import { SampleSizeMeter } from '@/components/results/ResultsDashboard/SampleSizeMeter';
import { EarlyStoppingBanner } from '@/components/results/Sequential/EarlyStoppingBanner';
import { correctionName } from '@/components/results/shared/analysisSettings';
import { AdminService } from '@/services/admin';
import { renderInAppRoot } from '@/tests/helpers/renderInAppRoot';
import fixtures from '@/tests/fixtures/decision-blocks.json';
import type { AdminUser } from '@/types/admin';
import type { Experiment } from '@/types/experiments';
import type {
  BayesianResultsResponse,
  CupedResultsResponse,
  ExperimentResultsResponse,
  MetricResult,
  SampleSizeResult,
  VariantResult,
} from '@/types/results';
import type { MSPRTResult } from '@/types/sequential';

jest.mock('@/services/admin');

const RAW = 'zz_new_value';
/** RAW, typed as whatever known value the field declares. */
const unknown = <T,>(): T => RAW as unknown as T;
const newer = (what: string) => `Unknown ${what} (newer than this dashboard)`;

afterEach(() => {
  expect(document.body.textContent).not.toContain(RAW);
  expect(document.body.textContent).not.toContain('undefined');
});

/** An experiment with a decision, from the server-computed cases. */
function decided(): ExperimentResultsResponse {
  const found = Object.values(fixtures.cases).find(
    (c) => (c.results.summary as { decision?: { reasons: unknown[] } | null }).decision?.reasons.length,
  );
  if (!found) throw new Error('the fixture has no decision with reasons');
  return JSON.parse(JSON.stringify(found.results)) as ExperimentResultsResponse;
}

const arm = (id: string, over: Partial<VariantResult> = {}): VariantResult => ({
  variant_id: id,
  variant_name: id,
  is_control: false,
  sample_size: 1000,
  conversions: 100,
  mean: 0.1,
  std_dev: 0.3,
  confidence_interval: null,
  p_value: 0.03,
  adjusted_p_value: 0.06,
  is_significant: false,
  effect_size: null,
  effect_size_label: null,
  relative_improvement_pct: null,
  power: null,
  ...over,
});

const threeArms: MetricResult = {
  metric_id: 'm1',
  metric_name: 'Purchase',
  metric_type: 'conversion',
  is_primary: true,
  variants: [arm('control', { is_control: true, p_value: null, adjusted_p_value: null }), arm('b'), arm('c')],
};

describe('results', () => {
  it('the summary: an unknown recommendation', () => {
    const results = decided();
    results.summary.decision = null;
    results.summary.recommendation = unknown();
    render(<ExperimentSummary experiment={results} plannedSample={null} />);
    expect(screen.getByTestId('recommendation-pill')).toHaveTextContent(newer('recommendation'));
  });

  it('the decision card: an unknown verdict', () => {
    const results = decided();
    results.summary.decision!.verdict = unknown();
    render(<ExperimentSummary experiment={results} plannedSample={null} />);
    expect(screen.getByTestId('decision-verdict').textContent).toMatch(
      /^Unknown verdict \(newer than this dashboard\): /,
    );
  });

  it("the decision card: a check's unknown state", () => {
    const results = decided();
    results.summary.decision!.reasons[0].status = unknown();
    render(<ExperimentSummary experiment={results} plannedSample={null} />);
    expect(screen.getAllByTestId('decision-reason-state')[0]).toHaveTextContent(newer('state'));
  });

  it('the recorded decision: an unknown verdict', () => {
    expect(verdictWords(unknown(), null)).toBe(newer('verdict'));
  });

  it('the early-stopping banner: an unknown recommended action', () => {
    render(<EarlyStoppingBanner msprtResult={null} recommendedAction={unknown()} />);
    expect(screen.getByTestId('action-label')).toHaveTextContent(newer('recommendation'));
  });

  it('the early-stopping banner: an unknown evidence strength', () => {
    const msprt: MSPRTResult = {
      lambda_ratio: 1,
      always_valid_p_value: 0.5,
      can_stop: false,
      evidence_strength: unknown(),
      boundary: 20,
    };
    render(<EarlyStoppingBanner msprtResult={msprt} recommendedAction="continue" />);
    expect(screen.getByTestId('evidence-detail')).toHaveTextContent(`${newer('evidence strength')} — p-value: 0.5000`);
  });

  it('the analysis line: an unknown correction is not "None"', () => {
    expect(correctionName('none')).toBe('None');
    expect(correctionName(unknown())).toBe('Unknown (newer than this dashboard)');
    const results = { ...decided(), correction_method: unknown<'none'>(), metrics: [threeArms] };
    expect(analysisSentence(results)).toContain(
      'Unknown (newer than this dashboard) correction for the 2 comparisons with the control',
    );
  });

  it('the metric table: an unknown correction shows the adjusted p-values the verdicts use', () => {
    render(<MetricComparisonTable metrics={[threeArms]} correctionMethod={unknown()} confidenceLevel={0.95} />);
    expect(screen.getAllByText('0.0600')).toHaveLength(2);
    expect(document.body.textContent).toContain('(Unknown (newer than this dashboard)). A variant is significant');
  });

  it('CUPED: an unknown correction is still said', () => {
    const data = {
      experiment_id: 'e',
      method: 'cuped',
      correction_method: RAW,
      confidence_level: 0.95,
      metrics: [
        {
          metric_id: 'm1',
          metric_name: 'Purchase',
          variant_id: 'b',
          variant_name: 'b',
          control_variant_id: 'control',
          unavailable_reason: 'result_invalid',
          method: 'cuped',
        },
      ],
      computed_at: '2026-01-01T00:00:00Z',
    } as unknown as CupedResultsResponse;
    render(<CupedResultsPanel state={{ status: 'ready', data }} onRetry={jest.fn()} controlNames={{}} />);
    expect(document.body.textContent).toContain('p-values are corrected with Unknown (newer than this dashboard)');
  });

  it('Bayesian: an unknown decision is not "No decision"', () => {
    const bayesian: BayesianResultsResponse = { is_enabled: true, decision: unknown(), variant_results: [] };
    render(<BayesianPanel bayesian={bayesian} />);
    expect(screen.getByTestId('bayesian-decision')).toHaveTextContent(newer('decision'));
  });
});

describe('the sample size tab', () => {
  const plan: SampleSizeResult = {
    current_sample_size_per_variant: 500,
    required_sample_size_per_variant: 1000,
    is_adequate: false,
    achieved_power: 0.4,
    baseline_rate: 0.1,
    baseline_source: 'observed',
    baseline_users: 500,
    mde: 0.05,
    power_target: 0.8,
    confidence_level: 0.95,
    correction_method: 'bonferroni',
    comparisons: 2,
    alpha: 0.025,
    metric_name: 'Purchase',
    metric_type: 'conversion',
    unavailable_reason: null,
    guide_only_reasons: [],
  } as unknown as SampleSizeResult;

  it('an unknown correction: the select does not show None', () => {
    render(<SampleSizeMeter data={{ ...plan, correction_method: unknown() }} onRecalculate={jest.fn()} />);
    const select = screen.getByTestId<HTMLSelectElement>('sample-size-correction-input');
    expect(select.selectedOptions[0]).toHaveTextContent('Unknown (newer than this dashboard)');
    expect(screen.getByTestId('sample-size-correction-note')).toHaveTextContent('(Unknown (newer than this dashboard))');
  });

  it('an unknown reason for no plan', () => {
    render(
      <SampleSizeMeter
        data={{
          ...plan,
          required_sample_size_per_variant: null,
          achieved_power: null,
          baseline_rate: null,
          baseline_source: null,
          unavailable_reason: unknown(),
        }}
        onRecalculate={jest.fn()}
      />,
    );
    expect(screen.getByTestId('sample-size-unavailable')).toHaveTextContent(`No plan yet. ${newer('reason')}.`);
  });

  it('an unknown reason why the plan is a guide only', () => {
    render(<SampleSizeMeter data={{ ...plan, guide_only_reasons: [unknown()] }} onRecalculate={jest.fn()} />);
    expect(screen.getByTestId('sample-size-guide-only')).toHaveTextContent(`experiment: ${newer('reason')}.`);
  });
});

describe('the experiment page', () => {
  it('an unknown variance reduction method is not "None", and no form offers to replace it', () => {
    const experiment = {
      id: 'e',
      status: 'draft',
      metrics: [],
      variance_reduction_config: { method: RAW },
    } as unknown as Experiment;
    render(<ExperimentVarianceReductionSection experiment={experiment} mayChange onSaved={jest.fn()} />);
    expect(screen.getByTestId('cuped-settings-view-method')).toHaveTextContent(newer('method'));
    expect(screen.queryByRole('button')).toBeNull();
  });
});

describe('users', () => {
  const user: AdminUser = {
    id: 'u1',
    username: 'sam',
    email: 'sam@example.com',
    role: unknown(),
    is_active: true,
    is_superuser: false,
    created_at: '2026-01-01T00:00:00Z',
  };

  it('the user list: an unknown role', async () => {
    (AdminService.listUsers as jest.Mock).mockResolvedValue({ items: [user], total: 1, skip: 0, limit: 50 });
    render(<UserTable />);
    const row = (await screen.findByText('sam')).closest('tr') as HTMLElement;
    const role = within(row).getByText(newer('role'));
    expect(role.className).not.toContain('undefined');
  });

  it('the edit dialog: an unknown role is not shown as Admin', () => {
    renderInAppRoot(<EditUserModal isOpen user={user} currentUserId="admin-1" onClose={jest.fn()} onSave={jest.fn()} />);
    const select = screen.getByTestId<HTMLSelectElement>('edit-role-select');
    expect(select.selectedOptions[0]).toHaveTextContent(newer('role'));
  });
});
