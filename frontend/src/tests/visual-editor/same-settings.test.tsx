/**
 * The visual editor and the experiment page show the same settings in the
 * same words (#1545).
 *
 * - Settings saved through the editor's steps (Who can join, the split, the
 *   group, a metric) are what the experiment then holds, and the experiment
 *   page says each of them as the editor's Start step does.
 * - The steps that have a section on the experiment page carry its name.
 * - Every rule Who can join can save opens in the experiment page's rule
 *   builder, and reads in words.
 * - A design save on a visual draft keeps the metric a goal records.
 */
import fs from 'fs';
import path from 'path';
import React from 'react';
import { fireEvent, render, screen, within } from '@testing-library/react';
import ExperimentDetailPage from '@/pages/experiments/[id]';
import { apiFetch } from '@/services/api';
import { RulesSummary } from '@/components/experiments/RulesSummary';
import { TargetingSection } from '@/components/experiments/TargetingSection';
import { splitText, successMetricName, VisualStartConfirm } from '@/components/experiments/VisualStartConfirm';
import { buildDesignPayload, formStateFromExperiment } from '@/components/experiments/new/formState';
import type { Experiment } from '@/types/experiments';
import { WEB_ATTRIBUTES } from '@/types/targeting';
import { isEditableTargeting, targetingPayload } from '@/utils/experimentTargeting';
import { jsonToRules } from '@/utils/targeting';
import { AUDIENCE_OPERATORS } from '@/visual-editor/design';
import { STEP_NAMES } from '@/visual-editor/texts';
import { makeRouter, routedApi } from '../pages/helpers/apiMock';
import { visualDraft } from '../pages/helpers/visualExperiment';
import { TOKEN, type Call } from './panel-env';
import { designEnv, designExperiment, ETAG_1, goTo, openPanel, settle } from './panel-design-env';

jest.mock('@/hooks/useSegmentList', () => ({
  useSegmentList: () => ({ state: 'idle', segments: [], retry: () => undefined }),
}));

// The experiment page, rendered for the words it shows: its reads come from here.
jest.mock('@/services/api', () => ({
  ...jest.requireActual('@/services/api'),
  apiFetch: jest.fn(),
}));
const mockRouter = makeRouter({ pathname: '/experiments/[id]', query: { id: 'exp-1' } });
jest.mock('next/router', () => ({ useRouter: () => mockRouter }));
jest.mock('next/head', () => {
  const Head = ({ children }: { children: React.ReactNode }) => <>{children}</>;
  Head.displayName = 'MockHead';
  return Head;
});
const mockUseAuth = jest.fn(() => ({
  user: { id: 'user-1', email: 'admin@demo.com', username: 'admin', role: 'ADMIN', is_superuser: false },
  status: 'authenticated',
}));
jest.mock('@/contexts/AuthContext', () => ({ useAuth: () => mockUseAuth() }));
const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;

const GROUP = { id: 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', name: 'Homepage tests' };
const SRC = path.join(__dirname, '..', '..');

/** The server, as far as the editor's saves go: each PATCH applied to the one stored experiment. */
function server() {
  let version = 1;
  let stored: Record<string, unknown> = designExperiment({
    pages: [{ match: 'prefix', url: 'https://shop.example.com/' }],
    metrics: [{ id: 'm-0', name: 'Signups', event_name: 'signup', metric_type: 'conversion', is_primary: false, description: null }],
    holdout: { percentage: 5 },
  });
  const answer = () => ({ status: 200, body: { expires_at: '2099-01-01T00:00:00Z', site_origins: ['https://shop.example'], experiment: stored } });
  const patch = (call: Call) => {
    const body = call.body as Record<string, unknown>;
    version += 1;
    const next: Record<string, unknown> = { ...stored, design_etag: String(version).repeat(64) };
    if ('targeting_rules' in body) next.targeting_rules = body.targeting_rules;
    if (Array.isArray(body.variants)) {
      const shares = body.variants as { id: string; traffic_allocation: number }[];
      next.variants = (stored.variants as Record<string, unknown>[]).map((variant) => ({
        ...variant,
        id: `${String(variant.id)}-${version}`,
        traffic_allocation: shares.find((share) => share.id === variant.id)?.traffic_allocation,
      }));
    }
    if ('mutual_exclusion_group_id' in body) next.mutual_exclusion_group = body.mutual_exclusion_group_id === GROUP.id ? GROUP : null;
    if (Array.isArray(body.metrics)) next.metrics = (body.metrics as Record<string, unknown>[]).map((m, i) => ({ ...m, id: `m-${version}-${i}` }));
    if (Array.isArray(body.goals)) next.goals = body.goals;
    stored = next;
    return answer();
  };
  return { answer, patch, stored: () => stored, groups: () => ({ status: 200, body: [GROUP] }) };
}

/** The stored experiment as GET /experiments/{id} would give it to the experiment page. */
function asExperiment(stored: Record<string, unknown>): Experiment {
  return visualDraft({
    targeting_rules: stored.targeting_rules as Experiment['targeting_rules'],
    variants: (stored.variants as Record<string, unknown>[]).map((v) => ({ ...v, description: null, configuration: null })) as unknown as Experiment['variants'],
    metrics: stored.metrics as Experiment['metrics'],
    design_etag: stored.design_etag as string,
    mutual_exclusion_group_id: (stored.mutual_exclusion_group as { id: string } | null)?.id ?? null,
  });
}

describe('the settings saved in the editor, said the same way on the experiment page', () => {
  it('Who can join, the split, the group and the metrics', async () => {
    const api = server();
    const t = designEnv({ ...api.answer().body, token: TOKEN }, { patch: api.patch, groups: api.groups, read: api.answer });
    await openPanel(t);
    // Who can join: Device type is Phone.
    goTo('Who can join');
    fireEvent.click(screen.getAllByTestId('add-group')[0]);
    fireEvent.change(screen.getByLabelText(/condition 1 detail$/), { target: { value: 'web_device' } });
    fireEvent.change(screen.getByLabelText(/condition 1 value$/), { target: { value: 'phone' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await settle();
    // Split: 40/60, in the group.
    goTo('Split');
    await settle();
    fireEvent.change(screen.getByLabelText('Control: share of visitors (%)'), { target: { value: '40' } });
    fireEvent.change(screen.getByLabelText('Variant B: share of visitors (%)'), { target: { value: '60' } });
    fireEvent.change(screen.getByLabelText('Exclusion group'), { target: { value: GROUP.id } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await settle();
    // Metrics: an event the site sends, beside the stored one.
    goTo('Metrics');
    fireEvent.change(screen.getByLabelText('An event your site already sends'), { target: { value: 'purchase' } });
    fireEvent.submit(screen.getByLabelText('An event your site already sends').closest('form') as HTMLFormElement);
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await settle();
    expect(t.calls.filter((call) => call.method === 'PATCH').map((call) => (call.body as { design_etag: string }).design_etag)).toEqual([
      ETAG_1,
      '2'.repeat(64),
      '3'.repeat(64),
    ]);

    goTo('Start');
    await settle();
    const panel = {
      who: screen.getByTestId('visual-editor-audience-words').textContent,
      split: screen.getByText(/^Split:/).textContent,
      group: screen.getByText(/^Exclusion group:/).textContent,
      success: screen.getByText(/^Success:/).textContent,
      metrics: screen.getByText(/^Metrics:/).textContent,
    };

    const experiment = asExperiment(api.stored());
    const page = render(<VisualStartConfirm experiment={experiment} questionId="q" />);
    // The experiment page itself, for the group and the metrics as it shows them.
    mockedApiFetch.mockImplementation(
      routedApi([
        { path: '/api/v1/experiments/exp-1', handler: () => experiment },
        { path: '/api/v1/holdout', handler: () => null },
        { path: `/api/v1/mutual-exclusion-groups/${GROUP.id}`, handler: () => ({ ...GROUP, description: null, status: 'active', experiments: [] }) },
      ]) as unknown as typeof apiFetch,
    );
    const detail = within(render(<ExperimentDetailPage />).container);
    const groupRow = await detail.findByTestId('experiment-exclusion-group');
    const dashboard = {
      who: (page.container.querySelector('[data-testid="targeting-summary"]') as HTMLElement).textContent,
      split: `Split: ${splitText(experiment)}`,
      group: `Exclusion group: ${groupRow.textContent}`,
      success: `Success: ${successMetricName(experiment)}`,
      metrics: `Metrics: ${detail
        .getAllByTestId('metric-row')
        .map((row) => row.querySelector('span')?.textContent)
        .join(', ')}`,
    };
    for (const key of Object.keys(panel) as (keyof typeof panel)[]) {
      if (panel[key] !== dashboard[key]) throw new Error(`${key}: panel ${JSON.stringify(panel[key])} != page ${JSON.stringify(dashboard[key])}`);
    }
    expect(panel.who).toBe('People who match all of these conditions:Device type is Phone');
    expect(panel.split).toBe('Split: Control 40%, Variant B 60%');
    // The stored metric was not the primary one, so the first metric added became it.
    expect(panel.success).toBe('Success: purchase');
    expect(screen.getByTestId('visual-start-who')).toHaveTextContent('Device type is Phone');
  });
});

describe('the step names', () => {
  it("Who can join and Metrics are the experiment page's own section names; Split is the page's Variants section", () => {
    render(
      <TargetingSection experiment={visualDraft()} mayChange role="ADMIN" onPause={() => undefined} pauseBusy={false} onSaved={() => undefined} />,
    );
    expect(screen.getByRole('heading', { level: 2 }).textContent).toBe(STEP_NAMES.audience);
    const page = fs.readFileSync(path.join(SRC, 'pages', 'experiments', '[id].tsx'), 'utf-8');
    expect(page).toContain(`<h2 className="text-base font-semibold text-slate-800">${STEP_NAMES.metrics}</h2>`);
    expect(page).toContain('<h2 className="text-base font-semibold text-slate-800">Variants</h2>');
    expect(STEP_NAMES.split).toBe('Split');
  });
});

describe('every rule Who can join can save', () => {
  const SEGMENT_ID = '11111111-1111-4111-8111-111111111111';
  const conditions: { attribute: string; operator: string; value: unknown }[] = [];
  for (const attr of WEB_ATTRIBUTES) {
    for (const operator of (AUDIENCE_OPERATORS.only ?? []).filter((op) => op !== 'in_segment' && op !== 'not_in_segment')) {
      const one = attr.values ? attr.values[0].value : 'news';
      conditions.push({ attribute: attr.value, operator, value: operator === 'in' ? (attr.values ? attr.values.map((v) => v.value) : 'a, b') : one });
    }
  }
  conditions.push({ attribute: 'segment', operator: 'in_segment', value: SEGMENT_ID });
  conditions.push({ attribute: 'segment', operator: 'not_in_segment', value: SEGMENT_ID });
  conditions.push({ attribute: 'plan', operator: 'equals', value: 'pro' });

  it('opens in the experiment page\'s rule builder and reads in words, never by its key', () => {
    expect(conditions.length).toBeGreaterThan(40);
    const refused: string[] = [];
    for (const condition of conditions) {
      const saved = targetingPayload(jsonToRules({ logical_operator: 'AND', groups: [{ logical_operator: 'AND', conditions: [condition] }] }));
      if (!isEditableTargeting(saved)) refused.push(`${condition.attribute} ${condition.operator}`);
      const words = render(<RulesSummary value={saved} />);
      if (condition.attribute.startsWith('web_') && (words.container.textContent ?? '').includes(condition.attribute)) {
        refused.push(`${condition.attribute} read by its key`);
      }
      words.unmount();
    }
    expect(refused).toEqual([]);
  });
});

describe("a design save on a visual draft keeps a goal's metric", () => {
  it('the metric a goal records is in the save, so the API takes it', () => {
    const goal = { kind: 'click', selector: '#buy', page: { match: 'exact', url: 'https://shop.example.com/' }, event_name: 'buy' };
    const draft = visualDraft({
      visual_config: { version: 1, editor_url: 'https://shop.example.com/', pages: [{ match: 'exact', url: 'https://shop.example.com/' }], goals: [goal] },
      metrics: [
        { id: 'm-1', name: 'Clicks on Button', event_name: 'buy', metric_type: 'conversion', is_primary: true },
        { id: 'm-2', name: 'Signups', event_name: 'signup', metric_type: 'count', is_primary: false },
      ],
    });
    const body = buildDesignPayload(formStateFromExperiment(draft));
    // The API's answer to a design whose goal records an event no metric measures (services/visual.py).
    const missing = (draft.visual_config as { goals: { event_name: string }[] }).goals.filter(
      (g) => !body.metrics.some((m) => m.event_name === g.event_name),
    );
    const answer = missing.map(
      (g) => `The goal '${g.event_name}' records an event that none of this experiment's metrics measures, so it cannot start. Add a metric with that event_name, or remove the goal.`,
    );
    expect(answer).toEqual([]);
    expect(body.metrics.map((m) => m.event_name)).toEqual(['buy', 'signup']);
  });
});
