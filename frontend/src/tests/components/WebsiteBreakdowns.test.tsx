/**
 * A visual experiment's Breakdowns tab (#1545).
 *
 * - It offers exactly the website details the page script records, by their
 *   names, and nothing else; any other experiment's list is unchanged.
 * - The table is headed by the detail's name, a value is shown by its name
 *   ("Phone"), and `unknown` and `other` stay as they are, with the breakdown's
 *   two captions word for word.
 * - When no visitor has the detail, it says so and says how the script
 *   records it.
 * - Each treatment reads "Clear at the corrected threshold", "Not clear yet"
 *   or "Too few visitors"; the control reads nothing.
 * - [Show only this group] shows one group from the breakdown already loaded,
 *   under the exploratory note, and [Show all groups] returns focus to it.
 * - A breakdown of a revenue, count, duration or custom metric heads its
 *   values with the metric's per-user label and shows amounts, as the other
 *   breakdowns do (#2214).
 */
import fs from 'fs';
import path from 'path';
import React from 'react';
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import axe from 'axe-core';
import { ResultsDashboard } from '@/components/results/ResultsDashboard/ResultsDashboard';
import {
  COLLECTED_ONLY_WHEN_ON,
  WEBSITE_BREAKDOWN_COPY,
  WebsiteBreakdownTable,
} from '@/components/results/Breakdowns/WebsiteBreakdownTable';
import {
  ATTRIBUTION_CAPTION,
  MEAN_BREAKDOWN_CAPTION,
  OTHER_CAPTION,
} from '@/components/results/Breakdowns/SegmentComparisonTable';
import { ResultsService } from '@/services/results';
import { ExperimentsService } from '@/services/experiments';
import { ApiError } from '@/services/api';
import { WEB_ATTRIBUTES } from '@/types/targeting';
import type {
  DimensionalBreakdownResponse,
  ExperimentResultsResponse,
  MetricResult,
  SegmentBreakdown,
  SegmentVariantResult,
} from '@/types/results';
import { visualDraft } from '../pages/helpers/visualExperiment';

jest.mock('@/services/results');
jest.mock('@/services/experiments');

const mockGetResults = ResultsService.getResults as jest.Mock;
const mockGetDailyResults = ResultsService.getDailyResults as jest.Mock;
const mockGetSampleSize = ResultsService.getSampleSize as jest.Mock;
const mockGetExperiment = ExperimentsService.get as jest.Mock;

const VOCABULARY = path.join(__dirname, '..', '..', '..', '..', 'tests', 'sdk-contract', 'visitor-attributes.json');

interface VocabularyDetail {
  key: string;
  collect: string;
  default: boolean;
}

function vocabulary(): VocabularyDetail[] {
  return JSON.parse(fs.readFileSync(VOCABULARY, 'utf8')).details;
}

/** Fails naming what is extra and what is missing. */
function sameItems(name: string, actual: string[], expected: string[]): void {
  const extra = actual.filter((item) => !expected.includes(item));
  const missing = expected.filter((item) => !actual.includes(item));
  if (extra.length || missing.length || actual.length !== expected.length) {
    throw new Error(`${name}: extra ${JSON.stringify(extra)}, missing ${JSON.stringify(missing)}`);
  }
}

function count(name: string, actual: number, expected: number): void {
  if (actual !== expected) throw new Error(`${name} ${actual} != ${expected}`);
}

const RESULTS: ExperimentResultsResponse = {
  experiment_id: 'exp-1',
  experiment_name: 'Homepage headline',
  status: 'ACTIVE',
  start_date: '2026-11-01T00:00:00Z',
  end_date: null,
  confidence_level: 0.95,
  correction_method: 'bonferroni',
  sample_size_adequate: true,
  computed_at: '2026-11-20T12:00:00Z',
  summary: {
    total_users: 409,
    total_events: 40,
    duration_days: 7,
    has_winner: false,
    winning_variant_id: null,
    recommendation: 'CONTINUE_TESTING',
    recommendation_reason: 'No statistically significant difference yet.',
  },
  metrics: [],
};

function arm(
  control: boolean,
  users: number,
  conversions: number,
  pValue: number | null,
  significant = false,
): SegmentVariantResult {
  return {
    variant_id: control ? 'v-1' : 'v-2',
    variant_name: control ? 'Control' : 'Variant B',
    is_control: control,
    sample_size: users,
    conversions,
    mean: users ? conversions / users : 0,
    confidence_interval: null,
    p_value: control ? null : pValue,
    is_significant: significant,
  };
}

function group(value: string, control: SegmentVariantResult, treatment: SegmentVariantResult): SegmentBreakdown {
  return { segment_value: value, sample_size: control.sample_size + treatment.sample_size, variants: [control, treatment] };
}

function breakdownOf(dimension: string, segments: SegmentBreakdown[]): DimensionalBreakdownResponse {
  return {
    dimension,
    is_exploratory: true,
    adjusted_alpha: 0.0167,
    has_heterogeneous_effects: false,
    hte_warning: null,
    segments,
  };
}

/** By device: a clear group, a group whose control has no visitor, a group of one visitor per arm. */
const BY_DEVICE = breakdownOf('web_device', [
  group('phone', arm(true, 200, 20, null), arm(false, 200, 45, 0.0004, true)),
  group('tablet', arm(true, 0, 0, null), arm(false, 3, 1, null)),
  group('desktop', arm(true, 1, 0, null), arm(false, 1, 1, 1)),
  group('unknown', arm(true, 2, 0, null), arm(false, 2, 0, 1)),
]);

const BY_BROWSER = breakdownOf('web_browser', [
  group('chrome', arm(true, 50, 5, null), arm(false, 50, 7, 0.76)),
  group('other', arm(true, 4, 0, null), arm(false, 4, 1, 1)),
  group('unknown', arm(true, 1, 0, null), arm(false, 1, 0, 1)),
]);

const NONE_RECORDED = (dimension: string) =>
  breakdownOf(dimension, [group('unknown', arm(true, 20, 2, null), arm(false, 20, 3, 1))]);

let answer: (dimension: string) => Promise<unknown>;

function serve(experiment: unknown) {
  mockGetExperiment.mockResolvedValue(experiment);
  mockGetResults.mockImplementation((_id: string, opts?: { breakdown?: string }) =>
    opts?.breakdown ? answer(opts.breakdown) : Promise.resolve(RESULTS),
  );
  mockGetDailyResults.mockResolvedValue({ experiment_id: 'exp-1', metric_id: null, series: [] });
  mockGetSampleSize.mockResolvedValue(null);
}

const breakdownCalls = () => mockGetResults.mock.calls.filter(([, opts]) => opts && opts.breakdown);

async function openBreakdowns(experiment: unknown = visualDraft({ status: 'active' })) {
  serve(experiment);
  render(
    <main>
      <ResultsDashboard experimentId="exp-1" />
    </main>,
  );
  await waitFor(() => screen.getByRole('tablist'));
  await userEvent.click(screen.getByRole('tab', { name: /breakdowns/i }));
}

async function choose(dimension: string) {
  await userEvent.selectOptions(screen.getByTestId('breakdown-selector'), dimension);
  await waitFor(() => expect(screen.queryByTestId('website-breakdown')).toBeInTheDocument());
}

function offered(): { value: string; label: string }[] {
  const select = screen.getByTestId('breakdown-selector') as HTMLSelectElement;
  return Array.from(select.options)
    .filter((option) => option.value !== '')
    .map((option) => ({ value: option.value, label: option.textContent ?? '' }));
}

beforeEach(() => {
  jest.clearAllMocks();
  answer = (dimension) =>
    Promise.resolve({ ...RESULTS, breakdown: dimension === 'web_browser' ? BY_BROWSER : BY_DEVICE });
});

describe('the options', () => {
  it("a visual experiment offers exactly the website details, by their names, in the dashboard's order", async () => {
    await openBreakdowns();
    const values = offered().map((option) => option.value);
    sameItems('options', values, WEB_ATTRIBUTES.map((detail) => detail.value));
    // WEB_ATTRIBUTES is the vocabulary's set of keys.
    sameItems('vocabulary', WEB_ATTRIBUTES.map((detail) => detail.value), vocabulary().map((detail) => detail.key));
    expect(offered()).toEqual(WEB_ATTRIBUTES.map((detail) => ({ value: detail.value, label: detail.label })));
    for (const other of ['platform', 'country', 'user_tier']) {
      if (values.includes(other)) throw new Error(`'${other}' offered on a visual experiment`);
    }
    expect(screen.getByLabelText('Break down by:')).toBe(screen.getByTestId('breakdown-selector'));
  });

  it('any other experiment offers what it always did, and no website detail', async () => {
    await openBreakdowns({ ...visualDraft(), visual_config: null });
    const values = offered().map((option) => option.value);
    const website = values.filter((value) => value.startsWith('web_'));
    if (website.length) throw new Error(`website details offered on an experiment that is not visual: ${website}`);
    expect(offered()).toEqual([
      { value: 'platform', label: 'Platform' },
      { value: 'country', label: 'Country' },
      { value: 'user_tier', label: 'User Tier' },
    ]);
  });

  it('an experiment that could not be read offers what it always did', async () => {
    serve(undefined);
    mockGetExperiment.mockRejectedValue(new ApiError({ status: 500, detail: 'down' }));
    render(
      <main>
        <ResultsDashboard experimentId="exp-1" />
      </main>,
    );
    await waitFor(() => screen.getByRole('tablist'));
    await userEvent.click(screen.getByRole('tab', { name: /breakdowns/i }));
    expect(offered().map((option) => option.value)).toEqual(['platform', 'country', 'user_tier']);
  });
});

describe('the table', () => {
  it("is headed by the detail's name, shows each value by its name, and keeps unknown and the captions", async () => {
    await openBreakdowns();
    await choose('web_device');
    const table = screen.getByRole('table');
    const head = within(table).getAllByRole('columnheader')[0];
    if (head.textContent?.includes('web_device')) throw new Error("'web_device' shown");
    expect(head.textContent).toBe('Device type');
    const rows = within(table).getAllByRole('rowheader').map((cell) => cell.firstChild?.textContent);
    for (const raw of ['phone', 'tablet', 'desktop']) {
      if (rows.includes(raw)) throw new Error(`'${raw}' shown as it is stored`);
    }
    expect(rows).toEqual(['Phone', 'Tablet', 'Desktop', 'unknown']);
    expect(screen.getByTestId('website-attribution-caption').textContent).toBe(ATTRIBUTION_CAPTION);
    expect(screen.queryByTestId('website-other-caption')).not.toBeInTheDocument();
  });

  it('keeps other as it is, with its caption', async () => {
    await openBreakdowns();
    await userEvent.selectOptions(screen.getByTestId('breakdown-selector'), 'web_browser');
    await waitFor(() => expect(screen.queryByTestId('website-breakdown')).toBeInTheDocument());
    const rows = within(screen.getByRole('table'))
      .getAllByRole('rowheader')
      .map((cell) => cell.firstChild?.textContent);
    expect(rows).toEqual(['Chrome', 'other', 'unknown']);
    expect(screen.getByTestId('website-other-caption').textContent).toBe(OTHER_CAPTION);
  });

  it('says when no visitor has the detail, and how the script records it', async () => {
    answer = (dimension) => Promise.resolve({ ...RESULTS, breakdown: NONE_RECORDED(dimension) });
    await openBreakdowns();
    await choose('web_device');
    const none = screen.getByTestId('website-none-recorded');
    if (none.textContent?.includes('assigned or tracked with')) throw new Error('the app wording on a visual experiment');
    expect(none.textContent).toBe(
      'No visitor in this test has a recorded device type. The Controlvar script records it unless the site turns it off (data-collect).',
    );
    expect(within(none).queryAllByRole('link')).toEqual([]);
    expect(screen.queryByTestId('segment-unknown-only')).not.toBeInTheDocument();
    await userEvent.selectOptions(screen.getByTestId('breakdown-selector'), 'web_landing_path');
    await waitFor(() => expect(screen.getByTestId('website-none-recorded').textContent).toMatch(/landing page/));
    const landing = screen.getByTestId('website-none-recorded').textContent;
    if (landing?.includes('unless the site turns it off')) throw new Error('landing page read as recorded unless turned off');
    expect(landing).toBe(
      'No visitor in this test has a recorded landing page. The Controlvar script records it only when the site turns it on (landing in data-collect).',
    );
  });

  it('the details recorded only when turned on are those the vocabulary sends only on request', () => {
    const off = Object.fromEntries(
      vocabulary()
        .filter((detail) => !detail.default)
        .map((detail) => [detail.key, detail.collect]),
    );
    expect(COLLECTED_ONLY_WHEN_ON).toEqual(off);
  });
});

describe('the readings', () => {
  const readingOf = (row: string) => {
    const cell = within(screen.getByRole('table'))
      .getAllByRole('rowheader')
      .find((header) => header.firstChild?.textContent === row) as HTMLElement;
    const rows = Array.from(cell.closest('tbody')!.querySelectorAll('tr'));
    const first = rows.indexOf(cell.closest('tr') as HTMLTableRowElement);
    return rows.slice(first, first + 2).map((tr) => tr.lastElementChild?.textContent ?? '');
  };

  it('read each treatment at the corrected threshold; the control reads nothing', async () => {
    await openBreakdowns();
    await choose('web_device');
    if (screen.queryAllByText('Significant').length || screen.queryAllByText('Not significant').length) {
      throw new Error("'Significant' shown on a visual experiment");
    }
    const controls = screen
      .getAllByTestId('website-reading')
      .filter((cell) => cell.closest('tr')?.textContent?.includes('(ctrl)'));
    count('readings on the control', controls.length, 0);
    expect(within(screen.getByRole('table')).getAllByRole('columnheader').slice(-1)[0]?.textContent).toBe('Reading');
    expect(readingOf('Phone')).toEqual(['', WEBSITE_BREAKDOWN_COPY.clear]);
    // The control has no visitor in this group, so there is no p-value.
    const tablet = readingOf('Tablet');
    if (tablet[1] === WEBSITE_BREAKDOWN_COPY.notClear) throw new Error('a group with no p-value read as "Not clear yet"');
    expect(tablet).toEqual(['', WEBSITE_BREAKDOWN_COPY.tooFew]);
    // One visitor in each arm: a p-value, nothing clear.
    expect(readingOf('Desktop')).toEqual(['', WEBSITE_BREAKDOWN_COPY.notClear]);
    expect(screen.getByRole('note', { name: 'Exploratory analysis warning' })).toHaveTextContent('α = 0.0167');
  });

  it('are the three words of the design', () => {
    expect(WEBSITE_BREAKDOWN_COPY.clear).toBe('Clear at the corrected threshold');
    expect(WEBSITE_BREAKDOWN_COPY.notClear).toBe('Not clear yet');
    expect(WEBSITE_BREAKDOWN_COPY.tooFew).toBe('Too few visitors');
  });
});

describe('[Show only this group]', () => {
  it('shows one group from the breakdown already loaded, under the note, and [Show all groups] returns focus', async () => {
    await openBreakdowns();
    await choose('web_device');
    const before = mockGetResults.mock.calls.length;
    const button = screen.getByRole('button', { name: 'Show only this group: Phone' });
    await userEvent.click(button);
    count('requests', mockGetResults.mock.calls.length - before, 0);
    const one = screen.getByTestId('website-breakdown-one-group');
    const note = within(one).queryByRole('note', { name: 'Exploratory analysis warning' });
    if (note === null) throw new Error('the exploratory note is missing over one group');
    expect(note).toHaveTextContent('Exploratory only');
    expect(note).toHaveTextContent('α = 0.0167');
    const heading = within(one).getByRole('heading', { name: 'Exploratory: Device type is Phone only' });
    expect(document.activeElement).toBe(heading);
    const rows = within(one).getAllByRole('rowheader').map((cell) => cell.firstChild?.textContent);
    expect(rows).toEqual(['Phone']);
    expect(within(one).getAllByTestId('website-reading').map((cell) => cell.textContent)).toEqual([
      WEBSITE_BREAKDOWN_COPY.clear,
    ]);
    await userEvent.click(within(one).getByRole('button', { name: 'Show all groups' }));
    const again = screen.getByRole('button', { name: 'Show only this group: Phone' });
    if (document.activeElement !== again) throw new Error('focus not returned to the group\'s button');
    count('requests', mockGetResults.mock.calls.length - before, 0);
    count('breakdown requests', breakdownCalls().length, 1);
  });

  it('is offered on every listed group but other', async () => {
    await openBreakdowns();
    await userEvent.selectOptions(screen.getByTestId('breakdown-selector'), 'web_browser');
    await waitFor(() => expect(screen.queryByTestId('website-breakdown')).toBeInTheDocument());
    const names = screen
      .getAllByRole('button', { name: /^Show only this group/ })
      .map((b) => b.getAttribute('aria-label'));
    if (names.includes('Show only this group: other')) throw new Error('[Show only this group] on other');
    expect(names).toEqual(['Show only this group: Chrome', 'Show only this group: unknown']);
  });

  it('a new breakdown shows every group again', async () => {
    await openBreakdowns();
    await choose('web_device');
    await userEvent.click(screen.getByRole('button', { name: 'Show only this group: Phone' }));
    await userEvent.selectOptions(screen.getByTestId('breakdown-selector'), 'web_browser');
    await waitFor(() => expect(screen.queryByTestId('website-breakdown')).toBeInTheDocument());
    expect(screen.queryByTestId('website-breakdown-one-group')).not.toBeInTheDocument();
  });

  it('is not offered on an experiment that is not visual', async () => {
    answer = () =>
      Promise.resolve({
        ...RESULTS,
        breakdown: { ...BY_DEVICE, dimension: 'platform', segments: [group('ios', arm(true, 9, 1, null), arm(false, 9, 2, 0.5))] },
      });
    await openBreakdowns({ ...visualDraft(), visual_config: null });
    await userEvent.selectOptions(screen.getByTestId('breakdown-selector'), 'platform');
    await waitFor(() => expect(screen.getByTestId('segment-comparison-table')).toBeInTheDocument());
    count('buttons', screen.queryAllByRole('button', { name: /show only this group/i }).length, 0);
    expect(screen.getByText('Not significant')).toBeInTheDocument();
  });
});

describe('accessibility', () => {
  async function noIssues(): Promise<void> {
    const results = await axe.run(document.body);
    expect(results.violations.map((v) => v.id)).toEqual([]);
  }

  it('the table has a caption, column and row headers, and the select its label; no axe issues in any state', async () => {
    await openBreakdowns();
    await choose('web_device');
    const table = screen.getByRole('table');
    expect(table.querySelector('caption')?.textContent).toBe('Device type: visitors and readings by variant');
    for (const header of within(table).getAllByRole('columnheader')) expect(header).toHaveAttribute('scope', 'col');
    for (const header of within(table).getAllByRole('rowheader')) expect(header).toHaveAttribute('scope', 'row');
    await noIssues();

    await userEvent.click(screen.getByRole('button', { name: 'Show only this group: Phone' }));
    expect(screen.getByRole('table').querySelector('caption')?.textContent).toBe(
      'Device type is Phone: visitors and readings by variant',
    );
    await noIssues();
  });

  it('none recorded, and a failed breakdown, have no axe issues', async () => {
    answer = (dimension) => Promise.resolve({ ...RESULTS, breakdown: NONE_RECORDED(dimension) });
    await openBreakdowns();
    await choose('web_device');
    await noIssues();
    answer = () => Promise.reject(new ApiError({ status: 500, detail: 'no' }));
    await userEvent.selectOptions(screen.getByTestId('breakdown-selector'), 'web_browser');
    await screen.findByRole('alert');
    await noIssues();
  });

  it('a keyboard alone chooses a detail, shows one group and returns', async () => {
    const user = userEvent.setup();
    await openBreakdowns();
    const select = screen.getByTestId('breakdown-selector');
    select.focus();
    await user.selectOptions(select, 'web_device');
    await waitFor(() => expect(screen.queryByTestId('website-breakdown')).toBeInTheDocument());
    const button = screen.getByRole('button', { name: 'Show only this group: Phone' });
    button.focus();
    await user.keyboard('{Enter}');
    expect(document.activeElement?.textContent).toBe('Exploratory: Device type is Phone only');
    await user.tab();
    await act(async () => {
      for (let i = 0; i < 3; i += 1) await Promise.resolve();
    });
    expect(document.activeElement?.textContent).toBe('Show all groups');
    await user.keyboard(' ');
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Show only this group: Phone' }));
  });
});

describe('the table alone', () => {
  it('a detail outside the website list keeps its key as its heading', () => {
    render(<WebsiteBreakdownTable breakdown={breakdownOf('plan', [group('pro', arm(true, 2, 1, null), arm(false, 2, 1, 1))])} />);
    expect(within(screen.getByRole('table')).getAllByRole('columnheader')[0].textContent).toBe('plan');
  });
});

describe('a revenue primary metric', () => {
  const REVENUE: MetricResult = {
    metric_id: 'm-revenue',
    metric_name: 'Revenue',
    metric_type: 'revenue',
    is_primary: true,
    variants: [],
  };
  /** By device, each row's mean per assigned user: 6.00 and 7.80 on a phone. */
  const BY_DEVICE_MEAN: DimensionalBreakdownResponse = {
    ...breakdownOf('web_device', [
      group('phone', { ...arm(true, 200, 20, null), mean: 6 }, { ...arm(false, 200, 45, 0.0004, true), mean: 7.8 }),
      group('desktop', { ...arm(true, 50, 5, null), mean: 4 }, { ...arm(false, 50, 6, 0.41), mean: 5.2 }),
    ]),
    metric_id: 'm-revenue',
    analysis: 'mean',
  };
  const valueCells = (within_: HTMLElement) =>
    Array.from(within_.querySelectorAll('tbody td')).map((td) => td.textContent ?? '');

  /** The results page of `experiment` with a revenue primary metric, on its Breakdowns tab. */
  async function openMean(experiment: unknown, breakdown: DimensionalBreakdownResponse) {
    serve(experiment);
    const headline = { ...RESULTS, metrics: [REVENUE] };
    mockGetResults.mockImplementation((_id: string, opts?: { breakdown?: string }) =>
      Promise.resolve(opts?.breakdown ? { ...headline, breakdown } : headline),
    );
    render(
      <main>
        <ResultsDashboard experimentId="exp-1" />
      </main>,
    );
    await waitFor(() => screen.getByRole('tablist'));
    await userEvent.click(screen.getByRole('tab', { name: /breakdowns/i }));
  }

  it("heads the values with the metric's per-user label and shows amounts, over every group and one", async () => {
    await openMean(visualDraft({ status: 'active' }), BY_DEVICE_MEAN);
    await choose('web_device');
    const all = screen.getByTestId('website-breakdown');
    expect(within(all).getByRole('columnheader', { name: 'Revenue per user' })).toBeInTheDocument();
    for (const amount of ['6.00', '7.80', '4.00', '5.20']) {
      expect(within(all).getByText(amount)).toBeInTheDocument();
    }
    const shares = valueCells(all).filter((text) => text.includes('%'));
    if (shares.length) throw new Error(`a mean shown as a share on a visual experiment: ${shares.join(', ')}`);
    expect(within(all).getByTestId('website-mean-caption')).toHaveTextContent(MEAN_BREAKDOWN_CAPTION);
    expect(readings(all)).toEqual([WEBSITE_BREAKDOWN_COPY.clear, WEBSITE_BREAKDOWN_COPY.notClear]);

    await userEvent.click(screen.getByRole('button', { name: 'Show only this group: Phone' }));
    const one = screen.getByTestId('website-breakdown-one-group');
    expect(within(one).getByRole('columnheader', { name: 'Revenue per user' })).toBeInTheDocument();
    expect(valueCells(one).filter((text) => text.includes('%'))).toEqual([]);
    expect(within(one).getByText('7.80')).toBeInTheDocument();
    expect(within(one).getByTestId('website-mean-caption')).toHaveTextContent(MEAN_BREAKDOWN_CAPTION);
  });

  it("any other experiment's breakdown of it still heads the values with the metric's per-user label", async () => {
    await openMean({ ...visualDraft(), visual_config: null }, { ...BY_DEVICE_MEAN, dimension: 'platform' });
    await userEvent.selectOptions(screen.getByTestId('breakdown-selector'), 'platform');
    const table = await screen.findByTestId('segment-comparison-table');
    expect(screen.queryByTestId('website-breakdown')).not.toBeInTheDocument();
    expect(within(table).getByText('Revenue per user')).toBeInTheDocument();
    expect(within(table).getByText('7.80')).toBeInTheDocument();
    expect(valueCells(table).filter((text) => text.includes('%'))).toEqual([]);
    expect(within(table).getByTestId('segment-mean-caption')).toHaveTextContent(MEAN_BREAKDOWN_CAPTION);
  });

  const SIGNUP: MetricResult = {
    metric_id: 'm-signup',
    metric_name: 'Signup',
    metric_type: 'conversion',
    is_primary: true,
    variants: [],
  };

  it.each([
    ['without `analysis` (an older server)', BY_DEVICE],
    ["with `analysis` 'proportion' (a conversion metric)", { ...BY_DEVICE, metric_id: 'm-signup', analysis: 'proportion' }],
  ] as [string, DimensionalBreakdownResponse][])(
    'keeps the values as shares %s, over every group and one',
    async (_case, breakdown) => {
      render(<WebsiteBreakdownTable breakdown={breakdown} metrics={[SIGNUP, REVENUE]} />);
      const shares = (root: HTMLElement) => {
        expect(within(root).getByRole('columnheader', { name: 'Mean' })).toBeInTheDocument();
        expect(within(root).queryByRole('columnheader', { name: /per user/i })).not.toBeInTheDocument();
        expect(within(root).getByText('10.00%')).toBeInTheDocument();
        expect(within(root).getByText('22.50%')).toBeInTheDocument();
        expect(within(root).queryByTestId('website-mean-caption')).not.toBeInTheDocument();
      };
      shares(screen.getByTestId('website-breakdown'));
      await userEvent.click(screen.getByRole('button', { name: 'Show only this group: Phone' }));
      shares(screen.getByTestId('website-breakdown-one-group'));
    },
  );

  it('has no axe issues (colour contrast is not computable in jsdom)', async () => {
    const { container } = render(<WebsiteBreakdownTable breakdown={BY_DEVICE_MEAN} metrics={[REVENUE]} />);
    const result = await axe.run(container, { rules: { 'color-contrast': { enabled: false } } });
    expect(result.violations.map((v) => v.id)).toEqual([]);
  });
});

function readings(within_: HTMLElement): string[] {
  return within(within_)
    .getAllByTestId('website-reading')
    .map((cell) => cell.textContent ?? '');
}
