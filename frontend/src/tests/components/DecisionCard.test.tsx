/**
 * The decision card (#2598): the summary card of an experiment with decision
 * criteria, from server-computed answers (`fixtures/decision-blocks.json`,
 * written by `python -m backend.scripts.generate_decision_fixtures` from
 * `decide()`; a backend test fails when the file drifts from it).
 *
 *  - The page shows the API's words, one verdict: every reason's sentence is
 *    on the card word for word, the line under "Decision" names the reason
 *    the API says decided, and the pill (with its "Ship Variant ✓") is gone.
 *  - Nothing is counted from the browser's clock: rendered on another day,
 *    the runtime row still reads the server's sentence, and `ready_at` is a
 *    time.
 *  - Each check's state is in words: Met, Not met, Not assessed.
 *  - An experiment without criteria, and a saved segment, keep today's card.
 */
import React from 'react';
import { render, screen, within } from '@testing-library/react';
import axe from 'axe-core';
import { ExperimentSummary } from '@/components/results/ResultsDashboard/ExperimentSummary';
import {
  countLine,
  decisionAlsoNeeds,
  leadingLine,
  STATE_WORDS,
  verdictLine,
  zeroArmLine,
} from '@/components/results/ResultsDashboard/DecisionCard';
import { PLANNED_SAMPLE_FOR_EFFECT } from '@/components/results/ResultsDashboard/SampleSizeMeter';
import { EarlyStoppingBanner } from '@/components/results/Sequential/EarlyStoppingBanner';
import { SEGMENT_NO_RECOMMENDATION } from '@/components/results/ResultsDashboard/ExperimentSummary';
import { DecisionBlock, ExperimentResultsResponse } from '@/types/results';
import fixtures from '@/tests/fixtures/decision-blocks.json';

type CaseId = keyof typeof fixtures.cases;

interface ServerCase {
  results: ExperimentResultsResponse;
  zero_arms: string[];
}

const CASE_IDS = Object.keys(fixtures.cases) as CaseId[];

function serverCase(id: CaseId): ServerCase {
  return JSON.parse(JSON.stringify(fixtures.cases[id])) as ServerCase;
}

function decisionOf(c: ServerCase): DecisionBlock {
  const decision = c.results.summary.decision;
  if (!decision) throw new Error('the fixture has no decision');
  return decision;
}

function renderCase(id: CaseId) {
  const c = serverCase(id);
  render(<ExperimentSummary experiment={c.results} plannedSample={null} zeroArms={c.zero_arms} />);
  return c;
}

/** Another day than the one the fixtures were decided on (2026-11-09T12:00Z). */
const ANOTHER_DAY = new Date('2031-03-17T09:30:00Z');

describe('the page shows the API’s words, one verdict', () => {
  beforeEach(() => {
    jest.useFakeTimers({ now: ANOTHER_DAY });
  });
  afterEach(() => {
    jest.useRealTimers();
  });

  it.each(CASE_IDS)('%s: every reason’s sentence, word for word, and no pill', (id) => {
    const c = renderCase(id);
    const decision = decisionOf(c);
    const card = screen.getByTestId('decision-card');
    const shown = within(card)
      .queryAllByTestId('decision-reason-sentence')
      .map((el) => el.textContent);
    expect(shown.sort()).toEqual(decision.reasons.map((r) => r.sentence).sort());
    expect(screen.getByTestId('decision-verdict')).toHaveTextContent(verdictLine(decision, c.results));
    expect(screen.queryByTestId('recommendation-pill')).toBeNull();
    expect(screen.getByTestId('experiment-summary')).not.toHaveTextContent('Ship Variant');
    // Its sentence opens the card; it is not said again below.
    expect(screen.queryByTestId('recommendation-reason')).toBeNull();
  });

  it.each(CASE_IDS)('%s: the card reads the same on two days, so nothing on it counts from the clock', (id) => {
    // Whatever its wording, a count made from Date.now() differs between these.
    const textOn = (day: Date) => {
      jest.setSystemTime(day);
      const c = serverCase(id);
      const view = render(<ExperimentSummary experiment={c.results} plannedSample={null} zeroArms={c.zero_arms} />);
      const text = screen.getByTestId('decision-card').textContent;
      view.unmount();
      return text;
    };
    const first = textOn(ANOTHER_DAY);
    const second = textOn(new Date('2027-02-03T18:15:00Z'));
    expect(first).not.toBeNull();
    expect(second).toBe(first);
  });

  it('names the reason the API says decided, with its number, first', () => {
    const c = renderCase('enough_users');
    expect(screen.getByTestId('decision-verdict')).toHaveTextContent(
      /^Continue testing: Enough users: video_hero 1,973 of 2,000 per variant \(27 more\)\.$/,
    );
    expect(screen.getByTestId('decision-count')).toHaveTextContent(/^3 of 4 checks met$/);
    const first = within(screen.getByTestId('decision-unmet')).getAllByTestId('decision-reason')[0];
    expect(first).toHaveTextContent(
      'Not met: Enough users: video_hero 1,973 of 2,000 per variant (27 more).Missing: 27 more users in video_hero',
    );
    expect(screen.getByTestId('decision-leading')).toHaveTextContent(leadingLine('video_hero'));
    expect(screen.queryByTestId('winner-indicator')).toBeNull();
    expect(c.results.summary.recommendation).toBe('CONTINUE_TESTING');
  });

  it('counts the other checks not met: "and 1 more"', () => {
    renderCase('zero_arm');
    expect(screen.getByTestId('decision-verdict')).toHaveTextContent(
      /^Continue testing: Enough users: v2 0 of 100 per variant \(100 more\), and 1 more\.$/,
    );
    expect(screen.getByTestId('decision-count')).toHaveTextContent(/^3 of 5 checks met$/);
  });

  it('with keep, the verdict is Keep control and nothing says ship', () => {
    renderCase('keep_below_target');
    expect(screen.getByTestId('decision-verdict')).toHaveTextContent(/^Keep control: treatment is below the target/);
    const card = screen.getByTestId('experiment-summary');
    expect(card).not.toHaveTextContent('Ship Variant ✓');
    expect(screen.queryByTestId('winner-indicator')).toBeNull();
    // Significant, but below the target: not "leading" towards a win either.
    expect(screen.queryByTestId('decision-leading')).toBeNull();
  });

  it('a ship names its variant, shows the winner, and counts nothing more', () => {
    renderCase('ship');
    expect(screen.getByTestId('decision-verdict')).toHaveTextContent(
      /^Ship treatment: treatment reaches the target: \+3\.00 points .*against the target of \+0\.50 points\.$/,
    );
    expect(screen.getByTestId('decision-count')).toHaveTextContent(/^4 of 4 checks met$/);
    expect(screen.getByTestId('winner-indicator')).toHaveTextContent('treatment');
    expect(screen.queryByTestId('decision-unmet')).toBeNull();
    expect(screen.queryByTestId('decision-leading')).toBeNull();
  });

  it('rendered on another day, the runtime row is the server’s sentence and ready_at is a time', () => {
    renderCase('runtime_pending');
    expect(Date.now()).toBe(ANOTHER_DAY.getTime());
    const row = within(screen.getByTestId('decision-unmet')).getAllByTestId('decision-reason')[0];
    expect(within(row).getByTestId('decision-reason-sentence')).toHaveTextContent(
      /^Runtime: 3 of 7 days; 4 more days, from 2026-11-13 00:00 UTC\.$/,
    );
    expect(within(row).getByTestId('decision-reason-ready-at')).toHaveTextContent(
      `Runtime met from ${new Date('2026-11-13T00:00:00Z').toLocaleString()}`,
    );
    expect(screen.getByTestId('decision-verdict')).toHaveTextContent(
      /^Continue testing: Runtime: 3 of 7 days; 4 more days, from 2026-11-13 00:00 UTC\.$/,
    );
    // No other count of days anywhere on the card.
    expect(screen.getByTestId('decision-card').textContent?.match(/more days?/g)).toEqual([
      'more days',
      'more days',
      'more days',
    ]);
  });

  it('an ended experiment reads "ran 3 of 7 days", never days left', () => {
    renderCase('ended_short');
    expect(screen.getByTestId('decision-verdict')).toHaveTextContent(
      /^Inconclusive: Runtime: this experiment ran 3 of 7 days before it ended\.$/,
    );
    expect(screen.getByTestId('decision-card')).not.toHaveTextContent(/more days?/);
  });

  it('guardrail rows show when they were checked', () => {
    renderCase('guardrail_breached');
    // The API's sentence opens with the verdict's words: said once.
    expect(screen.getByTestId('decision-verdict')).toHaveTextContent(
      /^Keep control \(roll back\): the guardrail on Refunds is breached/,
    );
    expect(screen.getByTestId('decision-verdict')).not.toHaveTextContent(/Keep control: Keep control/);
    expect(screen.getByTestId('decision-reason-checked-at')).toHaveTextContent(
      `Checked ${new Date('2026-11-09T11:50:00Z').toLocaleString()}`,
    );
  });

  it('criteria that cannot be read: the summary’s reason, no checks, no criteria line', () => {
    const c = renderCase('unreadable');
    expect(screen.getByTestId('decision-verdict')).toHaveTextContent(
      `Inconclusive: ${c.results.summary.recommendation_reason}`,
    );
    expect(screen.queryByTestId('decision-count')).toBeNull();
    expect(screen.queryByTestId('decision-reason')).toBeNull();
    expect(screen.queryByTestId('decision-criteria-line')).toBeNull();
  });

  it('a lead analysed in a way this dashboard does not know: the criteria guess no unit (#2611)', () => {
    const c = serverCase('ship');
    c.results.metrics = c.results.metrics.map((m) => ({ ...m, analysis: 'ratio' as unknown as 'proportion' }));
    render(<ExperimentSummary experiment={c.results} plannedSample={null} zeroArms={c.zero_arms} />);
    const line = screen.getByTestId('decision-criteria-line');
    expect(line).toHaveTextContent(
      /^Criteria: At least 7 days; a variant ships at a lift of at least 0\.005 on Checkout \(newer than this dashboard\)\.$/,
    );
    expect(line).not.toHaveTextContent(/percentage points|own unit/);
  });

  it('shows the criteria beside the metric they judge', () => {
    renderCase('ship');
    expect(screen.getByTestId('decision-criteria-line')).toHaveTextContent(
      /^Criteria: At least 7 days; a variant ships at a lift of at least 0\.5 percentage points on Checkout\.$/,
    );
  });

  it('says why a variant given 0% of the traffic keeps the decision from being reached', () => {
    renderCase('zero_arm');
    expect(screen.getByTestId('decision-zero-arm')).toHaveTextContent(zeroArmLine(['v2']));
    expect(zeroArmLine(['v2'])).toBe(
      'v2 is given 0% of the traffic, so it gets no users and the decision cannot be reached while this ' +
        'experiment runs. To decide, clone it and give every variant a share.',
    );
  });

  it('says nothing of the 0% variant once a verdict is reached (a breached guardrail keeps the control)', () => {
    const c = renderCase('zero_arm_and_breach');
    expect(c.zero_arms).toEqual(['v2']);
    expect(screen.queryByTestId('decision-zero-arm')).toBeNull();
    expect(screen.getByTestId('decision-verdict')).toHaveTextContent(
      /^Keep control \(roll back\): the guardrail on Refunds is breached: .*, and 2 more\.$/,
    );
  });

  it('the sample ratio that cannot be checked reads the API’s own causes', () => {
    renderCase('sample_ratio_not_checked');
    expect(screen.getByTestId('decision-verdict')).toHaveTextContent(
      'Continue testing: Sample ratio: not checked, so no variant is shipped: the check could not be computed, ' +
        'or fewer than two variants have a traffic allocation above 0, and 2 more.',
    );
  });

  it('labels the planned sample for the effect it plans', () => {
    renderCase('enough_users');
    expect(within(screen.getByTestId('planned-sample')).getByText(PLANNED_SAMPLE_FOR_EFFECT)).toBeInTheDocument();
  });
});

describe('words, not colour', () => {
  it.each(CASE_IDS)('%s: each check’s state is said in words', (id) => {
    const c = renderCase(id);
    const rows = screen.queryAllByTestId('decision-reason');
    expect(rows).toHaveLength(decisionOf(c).reasons.length);
    const words = { met: 'Met', not_met: 'Not met', not_assessed: 'Not assessed' } as const;
    for (const row of rows) {
      const status = row.getAttribute('data-status') as keyof typeof words;
      expect(within(row).getByTestId('decision-reason-state').textContent).toBe(words[status]);
    }
  });

  it('the three words', () => {
    // `not_assessed`: a check not made, which may never be (the second treatment here).
    expect(STATE_WORDS).toEqual({ met: 'Met', not_met: 'Not met', not_assessed: 'Not assessed' });
    renderCase('sequential_three_variants');
    const states = screen.getAllByTestId('decision-reason-state').map((el) => el.textContent);
    expect(states).toEqual(['Not assessed', 'Met', 'Met', 'Met', 'Met']);
    expect(screen.getByTestId('decision-count')).toHaveTextContent('4 of 5 checks met');
  });

  it('a guardrail not measured yet is a check not met, in words', () => {
    renderCase('guardrail_not_measured');
    const first = within(screen.getByTestId('decision-unmet')).getAllByTestId('decision-reason')[0];
    expect(within(first).getByTestId('decision-reason-state')).toHaveTextContent(/^Not met$/);
    expect(first).toHaveTextContent('Guardrail on Refunds: not measured yet (610 of 1,000 users in each group so far).');
  });
});

describe('the card’s structure', () => {
  it('a "Decision" heading, the checks as lists, the met ones in a details the keyboard reaches', () => {
    renderCase('enough_users');
    const card = screen.getByTestId('decision-card');
    expect(within(card).getByRole('heading', { level: 3, name: 'Decision' })).toBeInTheDocument();
    expect(within(card).getAllByRole('list')).toHaveLength(2);
    const details = screen.getByTestId('decision-met');
    expect(details.tagName).toBe('DETAILS');
    expect(details.hasAttribute('open')).toBe(false);
    const summary = details.querySelector('summary');
    expect(summary).toHaveTextContent('The 3 checks met');
    // A summary is in the tab order by default; nothing here takes it out.
    expect(summary?.getAttribute('tabindex')).toBeNull();
  });

  it('has no axe violations on any case (colour contrast is not computable in jsdom)', async () => {
    for (const id of CASE_IDS) {
      const c = serverCase(id);
      const { container, unmount } = render(
        <ExperimentSummary experiment={c.results} plannedSample={null} zeroArms={c.zero_arms} />,
      );
      const result = await axe.run(container, { rules: { 'color-contrast': { enabled: false } } });
      expect([id, result.violations]).toEqual([id, []]);
      unmount();
    }
  });
});

describe('without criteria, and for a segment, today’s card', () => {
  it('a results answer with decision null keeps the pill and the reason', () => {
    const c = serverCase('keep_below_target');
    const results = { ...c.results, summary: { ...c.results.summary, decision: null } };
    render(<ExperimentSummary experiment={results} plannedSample={null} />);
    expect(screen.queryByTestId('decision-card')).toBeNull();
    expect(screen.getByTestId('recommendation-pill')).toHaveTextContent('Keep Control');
    expect(screen.getByTestId('recommendation-reason')).toBeInTheDocument();
    expect(within(screen.getByTestId('planned-sample')).getByText('Planned sample')).toBeInTheDocument();
  });

  it('a server older than the field (no decision key) keeps the pill', () => {
    const c = serverCase('ship');
    const summary = { ...c.results.summary };
    delete summary.decision;
    render(<ExperimentSummary experiment={{ ...c.results, summary }} plannedSample={null} />);
    expect(screen.queryByTestId('decision-card')).toBeNull();
    expect(screen.getByTestId('recommendation-pill')).toHaveTextContent('Ship Variant ✓');
  });

  it('a saved segment keeps its own line, even if an answer carried a decision', () => {
    const c = serverCase('ship');
    render(
      <ExperimentSummary experiment={c.results} plannedSample={null} segment={{ name: 'VIP', srmWarning: false }} />,
    );
    expect(screen.queryByTestId('decision-card')).toBeNull();
    expect(screen.getByTestId('recommendation-reason')).toHaveTextContent(SEGMENT_NO_RECOMMENDATION);
  });
});

describe('what the Sequential banner adds', () => {
  it('the checks other than the effect that are not met, in the API’s words', () => {
    expect(decisionAlsoNeeds(decisionOf(serverCase('runtime_pending')))).toBe(
      'The decision also needs: 4 more days.',
    );
    expect(decisionAlsoNeeds(decisionOf(serverCase('sample_ratio_not_checked')))).toBe(
      'The decision also needs: a sample-ratio check; 100 more users in treatment.',
    );
    expect(decisionAlsoNeeds(decisionOf(serverCase('ship')))).toBeNull();
    expect(decisionAlsoNeeds(null)).toBeNull();
    expect(decisionAlsoNeeds(undefined)).toBeNull();
  });

  it('the banner says it, after its own call; without criteria it says nothing more', () => {
    const needs = decisionAlsoNeeds(decisionOf(serverCase('runtime_pending')));
    const { rerender } = render(
      <EarlyStoppingBanner msprtResult={null} recommendedAction="stop_for_effect" decisionAlsoNeeds={needs} />,
    );
    expect(screen.getByTestId('sequential-decision-also-needs')).toHaveTextContent(
      /^The decision also needs: 4 more days\.$/,
    );
    expect(screen.getByTestId('early-stopping-banner')).toContainElement(
      screen.getByTestId('sequential-decision-also-needs'),
    );
    rerender(<EarlyStoppingBanner msprtResult={null} recommendedAction="stop_for_effect" decisionAlsoNeeds={null} />);
    expect(screen.queryByTestId('sequential-decision-also-needs')).toBeNull();
  });

  it('countLine is singular for one check', () => {
    const reason = decisionOf(serverCase('ship')).reasons[0];
    expect(countLine([reason])).toBe('1 of 1 check met');
  });
});
