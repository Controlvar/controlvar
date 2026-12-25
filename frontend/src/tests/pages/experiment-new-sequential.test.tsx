/**
 * The sequential-testing switch on `/experiments/new` (#1454).
 *
 * Both views: guided setup (on its Estimate step) and the single-page form
 * (inside "Analysis settings"). The switch adds `sequential_testing_enabled:
 * true` to the create request only when it is ticked. Unticked, the request is
 * the one pinned in experiment-new-guided.test.tsx ("sends the eleven keys of
 * the create request and nothing else") and experiment-new.test.tsx (the exact
 * body), which this change leaves untouched.
 *
 * While it is ticked, Advanced sequential settings (#2282) sets alpha and tau²;
 * `sequential_testing_config` is sent only when one has left its default, as
 * those two keys, so ticked with the defaults the request is the one sent
 * before.
 */
import fs from 'fs';
import path from 'path';
import React from 'react';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import axe from 'axe-core';
import NewExperimentPage from '@/pages/experiments/new';
import { apiFetch } from '@/services/api';
import { docsUrl } from '@/services/docs';
import { STEP_HEADINGS } from '@/components/experiments/new/Wizard';
import {
  BAYESIAN_HELP,
  BAYESIAN_LABEL,
  SEQUENTIAL_HELP,
  SEQUENTIAL_LABEL,
} from '@/components/experiments/new/AnalysisSettingsFields';
import {
  ALPHA_HELP,
  ALPHA_LABEL,
  ALPHA_PROBLEM,
  SEQUENTIAL_CONFIG_TOGGLE,
  TAU_HELP,
  TAU_LABEL,
  TAU_PROBLEM,
} from '@/components/experiments/sequentialSettings';
import { makeRouter, routedApi } from './helpers/apiMock';
import { AB_LITERAL, AB_NAME } from './helpers/abCreateBody';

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

type TestUser = { role: string; is_superuser?: boolean };
// A resolved user in every test: with no user the page offers creation to
// anyone, so a role test without one would pass for the wrong reason.
let mockUser: TestUser = { role: 'DEVELOPER', is_superuser: false };
jest.mock('@/contexts/AuthContext', () => ({
  useOptionalAuth: () => ({ user: mockUser }),
}));

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;

const ADVANCED = { advanced: '' };

function routerAt(query: Record<string, string> = {}, isReady = true) {
  const search = new URLSearchParams(query).toString();
  mockRouter = makeRouter({
    pathname: '/experiments/new',
    asPath: `/experiments/new${search ? `?${search}` : ''}`,
    query,
    isReady,
  });
}

function api() {
  mockedApiFetch.mockImplementation(
    routedApi([
      { method: 'POST', path: '/api/v1/experiments', handler: () => ({ id: 'exp-9', status: 'draft' }) },
    ]) as unknown as typeof apiFetch,
  );
}

const setValue = (testId: string, value: string) =>
  fireEvent.change(screen.getByTestId(testId), { target: { value } });
const next = () => fireEvent.click(screen.getByTestId('wizard-next'));
const heading = () => screen.getByTestId('wizard-step-heading');
const sequential = () => screen.getByTestId('analysis-sequential');

/** The one POST's body as it goes over the wire (undefined dropped). */
function postedBody(): Record<string, unknown> {
  const posts = mockedApiFetch.mock.calls.filter(
    ([, o]) => (o?.method ?? 'GET').toUpperCase() === 'POST',
  );
  expect(posts).toHaveLength(1);
  expect(posts[0][0]).toBe('/api/v1/experiments');
  return JSON.parse(JSON.stringify(posts[0][1]?.json));
}

/** Guided setup, on the Estimate step, with a name, a description and a hypothesis. */
function toEstimate() {
  routerAt();
  api();
  const view = render(<NewExperimentPage />);
  next();
  setValue('experiment-name', 'Checkout redesign');
  setValue('experiment-description', 'New layout');
  setValue('experiment-hypothesis', 'Shorter checkout raises purchases');
  next();
  next();
  expect(heading()).toHaveTextContent(STEP_HEADINGS.estimate);
  return view;
}

/** Guided setup to Review and Create, with the two analysis boxes as given; the body sent. */
async function createThroughGuided(bayesian: boolean, seq: boolean): Promise<Record<string, unknown>> {
  const view = toEstimate();
  if (bayesian) fireEvent.click(screen.getByTestId('analysis-bayesian'));
  if (seq) fireEvent.click(sequential());
  next();
  expect(heading()).toHaveTextContent(STEP_HEADINGS.review);
  fireEvent.click(screen.getByTestId('wizard-create'));
  await waitFor(() => expect(mockRouter.push).toHaveBeenCalledWith('/experiments/exp-9'));
  const body = postedBody();
  view.unmount();
  mockedApiFetch.mockReset();
  return body;
}

/**
 * The keys experiment-new-guided.test.tsx pins for this request: eleven, and
 * `decision_criteria`, which every create but a bandit's sends since #2598.
 */
const ELEVEN_KEYS = [
  'name',
  'key',
  'description',
  'hypothesis',
  'experiment_type',
  'targeting_rules',
  'variants',
  'metrics',
  'confidence_level',
  'correction_method',
  'decision_criteria',
  'bayesian_enabled',
];

beforeEach(() => {
  mockedApiFetch.mockReset();
  mockUser = { role: 'DEVELOPER', is_superuser: false };
  routerAt();
});

describe('the sequential testing checkbox', () => {
  it.each([
    ['guided setup', false],
    ['the single-page form', true],
  ])('%s: is off by default, labelled, explains itself, and links to how it works', (_view, advanced) => {
    if (advanced) {
      routerAt(ADVANCED);
      render(<NewExperimentPage />);
    } else {
      toEstimate();
    }
    const box = screen.getByLabelText(SEQUENTIAL_LABEL);
    expect(box).toBe(sequential());
    expect(box).toHaveAttribute('type', 'checkbox');
    expect(box).not.toBeChecked();
    expect(box).toHaveAccessibleDescription(`${SEQUENTIAL_HELP} How sequential testing works`);
    const help = document.getElementById('analysis-sequential-help');
    expect(help).not.toBeNull();
    expect(within(help as HTMLElement).getByRole('link', { name: 'How sequential testing works' })).toHaveAttribute(
      'href',
      docsUrl('api/sequential-testing', 'turning-it-on'),
    );
  });

  it('says it is beta, compares the control with the first treatment on the primary metric, and has its own level, 5% unless changed', () => {
    expect(SEQUENTIAL_LABEL).toBe('Also test the primary metric sequentially (beta)');
    expect(SEQUENTIAL_HELP).toBe(
      'Check results as often as you like, and stop early once the evidence is strong. It compares ' +
        'the control with the first treatment only, on the primary metric, at its own significance ' +
        'level (5% unless you change it under Advanced sequential settings), not the confidence level ' +
        'above. Saved with the experiment.',
    );
  });

  it('sits after the Bayesian block and leaves that block as it was', () => {
    toEstimate();
    const bayesianBlock = screen.getByTestId('analysis-bayesian').parentElement as HTMLElement;
    // Video 9 frames `div:has(> #analysis-bayesian)`: that div holds only the
    // Bayesian checkbox and its words.
    expect(bayesianBlock.tagName).toBe('DIV');
    expect(bayesianBlock.children).toHaveLength(2);
    expect(bayesianBlock.textContent).toBe(`${BAYESIAN_LABEL}${BAYESIAN_HELP} How Bayesian analysis works`);
    expect(within(bayesianBlock).queryByTestId('analysis-sequential')).not.toBeInTheDocument();
    const sequentialBlock = bayesianBlock.nextElementSibling as HTMLElement;
    expect(sequentialBlock).not.toBeNull();
    expect(within(sequentialBlock).getByTestId('analysis-sequential')).toBe(sequential());
    expect(sequentialBlock.nextElementSibling).toBeNull();
  });
});

describe('the create request', () => {
  it('guided setup sends a twelfth key, sequential_testing_enabled: true, only when it is ticked, and no config', async () => {
    const off = await createThroughGuided(true, false);
    expect(Object.keys(off).sort()).toEqual([...ELEVEN_KEYS].sort());

    const on = await createThroughGuided(true, true);
    expect(Object.keys(on).sort()).toEqual([...ELEVEN_KEYS, 'sequential_testing_enabled'].sort());
    expect(on.sequential_testing_enabled).toBe(true);
    expect('sequential_testing_config' in on).toBe(false);
    const { sequential_testing_enabled: _added, ...rest } = on;
    expect(rest).toStrictEqual(off);
  });

  it('ticked then unticked sends no sequential key', async () => {
    toEstimate();
    fireEvent.click(sequential());
    fireEvent.click(sequential());
    expect(sequential()).not.toBeChecked();
    next();
    fireEvent.click(screen.getByTestId('wizard-create'));
    await waitFor(() => expect(mockRouter.push).toHaveBeenCalledWith('/experiments/exp-9'));
    expect('sequential_testing_enabled' in postedBody()).toBe(false);
  });

  it('the single-page form sends sequential_testing_enabled: true when it is ticked, and no config', async () => {
    routerAt(ADVANCED);
    api();
    render(<NewExperimentPage />);
    setValue('experiment-name', 'Checkout redesign');
    fireEvent.click(sequential());
    fireEvent.click(screen.getByTestId('submit-experiment'));
    await waitFor(() => expect(mockRouter.push).toHaveBeenCalledWith('/experiments/exp-9'));
    const body = postedBody();
    expect(body.sequential_testing_enabled).toBe(true);
    expect('sequential_testing_config' in body).toBe(false);
    expect('bayesian_enabled' in body).toBe(false);
  });

  it('the answer carries over between the views', () => {
    routerAt(ADVANCED);
    const view = render(<NewExperimentPage />);
    fireEvent.click(sequential());
    routerAt();
    view.rerender(<NewExperimentPage />);
    next();
    setValue('experiment-name', 'Checkout redesign');
    next();
    next();
    expect(sequential()).toBeChecked();
  });
});

describe('Review and the Analysis settings summary say when it is on', () => {
  async function toReview(bayesian: boolean, seq: boolean) {
    toEstimate();
    if (bayesian) fireEvent.click(screen.getByTestId('analysis-bayesian'));
    if (seq) fireEvent.click(sequential());
    next();
    expect(heading()).toHaveTextContent(STEP_HEADINGS.review);
  }

  it('Review: the Analysis row ends "Sequential testing (beta) on"', async () => {
    await toReview(false, true);
    expect(screen.getByTestId('review-analysis').textContent).toBe(
      '95% confidence · Benjamini-Hochberg correction · Sequential testing (beta) on',
    );
  });

  it('Review: with Bayesian analysis on too, both are named, Bayesian first', async () => {
    await toReview(true, true);
    expect(screen.getByTestId('review-analysis').textContent).toBe(
      '95% confidence · Benjamini-Hochberg correction · Bayesian analysis on · Sequential testing (beta) on',
    );
  });

  it('Review: says nothing about sequential testing when it is off', async () => {
    await toReview(true, false);
    expect(screen.getByTestId('review-analysis').textContent).toBe(
      '95% confidence · Benjamini-Hochberg correction · Bayesian analysis on',
    );
  });

  it('the single-page form: the collapsed summary says "Sequential testing (beta) on" when it is on', () => {
    routerAt(ADVANCED);
    render(<NewExperimentPage />);
    const summary = screen.getByTestId('analysis-settings-summary');
    expect(summary).not.toHaveTextContent(/sequential/i);
    fireEvent.click(sequential());
    expect(summary.textContent).toBe(
      'Analysis settings: 95% confidence, Benjamini-Hochberg correction, Sequential testing (beta) on',
    );
    fireEvent.click(screen.getByTestId('analysis-bayesian'));
    expect(summary.textContent).toBe(
      'Analysis settings: 95% confidence, Benjamini-Hochberg correction, Bayesian analysis on, ' +
        'Sequential testing (beta) on',
    );
  });
});

describe('who sees the switch', () => {
  const cases: Array<[string, TestUser, boolean]> = [
    ['ADMIN', { role: 'ADMIN', is_superuser: false }, true],
    ['DEVELOPER', { role: 'DEVELOPER', is_superuser: false }, true],
    ['ANALYST', { role: 'ANALYST', is_superuser: false }, false],
    ['VIEWER', { role: 'VIEWER', is_superuser: false }, false],
    ['superuser VIEWER', { role: 'VIEWER', is_superuser: true }, true],
  ];

  it.each(cases)('the single-page form: %s', (_label, user, allowed) => {
    mockUser = user;
    routerAt(ADVANCED);
    render(<NewExperimentPage />);
    if (allowed) {
      expect(screen.getByTestId('analysis-sequential')).not.toBeChecked();
      expect(screen.queryByTestId('create-not-allowed')).not.toBeInTheDocument();
    } else {
      expect(screen.getByTestId('require-auth-forbidden')).toHaveTextContent('This page requires permission to create experiments.');
      expect(screen.queryByTestId('create-not-allowed')).not.toBeInTheDocument();
      expect(screen.queryByTestId('analysis-sequential')).not.toBeInTheDocument();
    }
    // Showing (or refusing) the switch sends nothing.
    expect(mockedApiFetch.mock.calls).toEqual([]);
  });

  it.each(cases)('guided setup: %s', (_label, user, allowed) => {
    mockUser = user;
    routerAt();
    render(<NewExperimentPage />);
    if (allowed) {
      next();
      setValue('experiment-name', 'Checkout redesign');
      next();
      next();
      expect(heading()).toHaveTextContent(STEP_HEADINGS.estimate);
      fireEvent.click(screen.getByTestId('analysis-sequential'));
      expect(sequential()).toBeChecked();
    } else {
      expect(screen.getByTestId('require-auth-forbidden')).toHaveTextContent('This page requires permission to create experiments.');
      expect(screen.queryByTestId('create-not-allowed')).not.toBeInTheDocument();
      expect(screen.queryByTestId('guided-setup')).not.toBeInTheDocument();
      expect(screen.queryByTestId('analysis-sequential')).not.toBeInTheDocument();
    }
    // Reaching the switch and ticking it sends nothing: only Create does.
    expect(mockedApiFetch.mock.calls).toEqual([]);
  });

  it.each([
    ['guided setup', {}],
    ['the single-page form', ADVANCED],
  ])('%s: not shown while the page is loading', (_view, query) => {
    routerAt(query, false);
    render(<NewExperimentPage />);
    expect(screen.getByTestId('new-experiment-loading')).toBeInTheDocument();
    expect(screen.queryByTestId('analysis-sequential')).not.toBeInTheDocument();
  });
});

describe('accessibility (axe-core in jsdom; colour contrast is not computable here)', () => {
  const axeOptions: axe.RunOptions = { rules: { 'color-contrast': { enabled: false } } };

  async function violations() {
    const container = document.querySelector('body > div');
    if (!container) throw new Error('nothing rendered');
    const result = await axe.run(container, axeOptions);
    return result.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(', ')}`);
  }

  it('the Estimate step with both boxes ticked has no axe violations', async () => {
    toEstimate();
    fireEvent.click(screen.getByTestId('analysis-bayesian'));
    fireEvent.click(sequential());
    expect(await violations()).toEqual([]);
  });

  it('the single-page form with Analysis settings open and the box ticked has no axe violations', async () => {
    routerAt(ADVANCED);
    render(<NewExperimentPage />);
    (screen.getByTestId('analysis-settings-details') as HTMLDetailsElement).open = true;
    fireEvent.click(sequential());
    expect(await violations()).toEqual([]);
  });

  it('the help is tied to the box, and the box is inside the fieldset with its legend', () => {
    toEstimate();
    expect(sequential()).toHaveAttribute('aria-describedby', 'analysis-sequential-help');
    const fieldset = screen.getByTestId('analysis-settings');
    expect(fieldset.tagName).toBe('FIELDSET');
    expect(within(fieldset).getByTestId('analysis-sequential')).toBe(sequential());
  });

  it('AnalysisSettingsFields.tsx uses no low-contrast text colour', () => {
    const source = fs.readFileSync(
      path.join(__dirname, '..', '..', 'components', 'experiments', 'new', 'AnalysisSettingsFields.tsx'),
      'utf8',
    );
    expect(source.match(/\btext-(slate-[1-4]00|red-400|red-500)\b/g)).toBeNull();
  });
});

// --- Advanced sequential settings (#2282) ---------------------------------------

const toggle = () => screen.getByTestId('sequential-config-toggle');
const alpha = () => screen.getByTestId('sequential-alpha');
const tau = () => screen.getByTestId('sequential-tau-squared');
const posts = () => mockedApiFetch.mock.calls.filter(([, o]) => (o?.method ?? 'GET').toUpperCase() === 'POST');

/** The one create request, as the string that goes over the wire. */
function sentBody(): string {
  expect(posts()).toHaveLength(1);
  expect(posts()[0][0]).toBe('/api/v1/experiments');
  return JSON.stringify(posts()[0][1]?.json);
}

/** AB_LITERAL with the given keys appended, as the form appends them. */
const abWith = (tail: string) => `${AB_LITERAL.slice(0, -1)},${tail}}`;
/** What a ticked box sent before Advanced sequential settings existed. */
const TICKED = abWith('"sequential_testing_enabled":true');

/** Guided setup on its Estimate step with AB_LITERAL's answers. */
function toEstimateAb() {
  routerAt();
  api();
  const view = render(<NewExperimentPage />);
  next();
  setValue('experiment-name', AB_NAME);
  next();
  next();
  expect(heading()).toHaveTextContent(STEP_HEADINGS.estimate);
  return view;
}

/** The single-page form with AB_LITERAL's answers. */
function singlePageAb() {
  routerAt(ADVANCED);
  api();
  const view = render(<NewExperimentPage />);
  setValue('experiment-name', AB_NAME);
  return view;
}

type Answer = (() => void) | undefined;

async function createGuidedAb(answer: Answer): Promise<string> {
  const view = toEstimateAb();
  answer?.();
  next();
  expect(heading()).toHaveTextContent(STEP_HEADINGS.review);
  fireEvent.click(screen.getByTestId('wizard-create'));
  await waitFor(() => expect(mockRouter.push).toHaveBeenCalledWith('/experiments/exp-9'));
  const body = sentBody();
  view.unmount();
  mockedApiFetch.mockReset();
  return body;
}

async function createSinglePageAb(answer: Answer): Promise<string> {
  const view = singlePageAb();
  answer?.();
  fireEvent.click(screen.getByTestId('submit-experiment'));
  await waitFor(() => expect(mockRouter.push).toHaveBeenCalledWith('/experiments/exp-9'));
  const body = sentBody();
  view.unmount();
  mockedApiFetch.mockReset();
  return body;
}

const CREATE_VIEWS: Array<[string, (answer: Answer) => Promise<string>]> = [
  ['guided setup', createGuidedAb],
  ['the single-page form', createSinglePageAb],
];

/** Tick the box and open Advanced sequential settings. */
const tickAndOpen = () => {
  fireEvent.click(sequential());
  fireEvent.click(toggle());
};

/**
 * Each element of the analysis fieldset, in order, as tag, id and test id: the
 * Estimate step's analysis block with the box unticked, as it was before
 * Advanced sequential settings existed. The docs journeys match this group by
 * its legend and its two comboboxes.
 */
const UNTICKED_FIELDSET = [
  'legend',
  'p[analysis-settings-subline]',
  'div',
  'div',
  'label',
  'select#analysis-confidence[analysis-confidence]',
  'option',
  'option',
  'option',
  'p#analysis-confidence-help',
  'div',
  'label',
  'select#analysis-correction[analysis-correction]',
  'option',
  'option',
  'option',
  'p#analysis-correction-help',
  'div',
  'input#analysis-bayesian[analysis-bayesian]',
  'div',
  'label',
  'p#analysis-bayesian-help',
  'a',
  'div',
  'input#analysis-sequential[analysis-sequential]',
  'div',
  'label',
  'p#analysis-sequential-help',
  'a',
];

function signature(root: Element): string[] {
  return Array.from(root.querySelectorAll('*')).map((el) => {
    const id = el.getAttribute('id');
    const testId = el.getAttribute('data-testid');
    return `${el.tagName.toLowerCase()}${id ? `#${id}` : ''}${testId ? `[${testId}]` : ''}`;
  });
}

describe('Advanced sequential settings: what it says', () => {
  it('the button, the two fields, their help and their refusals, word for word', () => {
    expect(SEQUENTIAL_CONFIG_TOGGLE).toBe('Advanced sequential settings');
    expect(ALPHA_LABEL).toBe('Significance level (alpha)');
    expect(ALPHA_HELP).toBe(
      'The chance of stopping for a difference that is not there. Above 0 and at most 0.2; the stopping ' +
        'boundary is 1/alpha (20 at 0.05).',
    );
    expect(TAU_LABEL).toBe('Mixing parameter (tau²)');
    expect(TAU_HELP).toBe(
      'How large a difference the test is tuned to find: for a conversion metric, how widely the true ' +
        'difference in conversion rates may vary between experiments (the variance of the mixing ' +
        'distribution); for a revenue, count, duration or custom metric, a multiple of the per-user ' +
        'variance. Above 0 and at most 1. A conversion metric is analysed at no more than 0.01, and ' +
        'any other metric at no more than 0.001; a larger value is kept as you typed it but analysed ' +
        'at that limit.',
    );
    expect(ALPHA_PROBLEM).toBe('Enter a significance level above 0 and at most 0.2.');
    expect(TAU_PROBLEM).toBe('Enter a value above 0 and at most 1.');
  });

  it.each([
    ['guided setup', false],
    ['the single-page form', true],
  ])('%s: shown only while the box is ticked, closed by default, alpha 0.05 and tau² 0.001', (_view, advanced) => {
    if (advanced) singlePageAb();
    else toEstimateAb();
    expect(screen.queryByTestId('sequential-config-toggle')).not.toBeInTheDocument();
    fireEvent.click(sequential());
    expect(toggle()).toHaveTextContent(SEQUENTIAL_CONFIG_TOGGLE);
    expect(toggle()).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByTestId('sequential-alpha')).not.toBeInTheDocument();
    fireEvent.click(toggle());
    expect(toggle()).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByLabelText(ALPHA_LABEL)).toBe(alpha());
    expect(screen.getByLabelText(TAU_LABEL)).toBe(tau());
    expect(alpha()).toHaveProperty('value', '0.05');
    expect(tau()).toHaveProperty('value', '0.001');
    expect(alpha()).toHaveAccessibleDescription(ALPHA_HELP);
    expect(tau()).toHaveAccessibleDescription(TAU_HELP);
    expect(screen.getByRole('group', { name: SEQUENTIAL_CONFIG_TOGGLE })).toBe(
      screen.getByTestId('sequential-config-fields'),
    );
    // Unticked again: hidden.
    fireEvent.click(sequential());
    expect(screen.queryByTestId('sequential-config-toggle')).not.toBeInTheDocument();
    expect(screen.queryByTestId('sequential-alpha')).not.toBeInTheDocument();
  });

  it('a value that left its default starts the section open, also after switching views', () => {
    routerAt(ADVANCED);
    const view = render(<NewExperimentPage />);
    tickAndOpen();
    setValue('sequential-alpha', '0.1');
    routerAt();
    view.rerender(<NewExperimentPage />);
    next();
    setValue('experiment-name', AB_NAME);
    next();
    next();
    expect(heading()).toHaveTextContent(STEP_HEADINGS.estimate);
    expect(toggle()).toHaveAttribute('aria-expanded', 'true');
    expect(alpha()).toHaveProperty('value', '0.1');
  });
});

describe('Advanced sequential settings: the create request', () => {
  it.each(CREATE_VIEWS)('%s: ticked with both at their defaults sends what a ticked box sent before', async (_view, create) => {
    expect(await create(() => fireEvent.click(sequential()))).toBe(TICKED);
    expect(await create(tickAndOpen)).toBe(TICKED);
  });

  it.each(CREATE_VIEWS)('%s: alpha 0.1 adds exactly sequential_testing_config {alpha, tau_squared}', async (_view, create) => {
    const body = await create(() => {
      tickAndOpen();
      setValue('sequential-alpha', '0.1');
    });
    expect(body).toBe(
      abWith('"sequential_testing_enabled":true,"sequential_testing_config":{"alpha":0.1,"tau_squared":0.001}'),
    );
  });

  it.each(CREATE_VIEWS)('%s: tau² 0.01 alone sends alpha at its default beside it', async (_view, create) => {
    const body = await create(() => {
      tickAndOpen();
      setValue('sequential-tau-squared', '0.01');
    });
    expect(body).toBe(
      abWith('"sequential_testing_enabled":true,"sequential_testing_config":{"alpha":0.05,"tau_squared":0.01}'),
    );
  });

  it.each(CREATE_VIEWS)('%s: unticked after typing alpha 0.1 sends neither key: AB_LITERAL', async (_view, create) => {
    const body = await create(() => {
      tickAndOpen();
      setValue('sequential-alpha', '0.1');
      fireEvent.click(sequential());
    });
    expect(body).toBe(AB_LITERAL);
  });

  it.each(CREATE_VIEWS)('%s: a value equal to its default, or changed back to it, sends no config', async (_view, create) => {
    expect(
      await create(() => {
        tickAndOpen();
        setValue('sequential-alpha', '0.050');
      }),
    ).toBe(TICKED);
    expect(
      await create(() => {
        tickAndOpen();
        setValue('sequential-tau-squared', '0.5');
        setValue('sequential-tau-squared', '0.001');
      }),
    ).toBe(TICKED);
  });

  it('a value typed and unticked carries no problem: Next and Create go on', async () => {
    const body = await createGuidedAb(() => {
      tickAndOpen();
      setValue('sequential-alpha', '0');
      fireEvent.click(sequential());
    });
    expect(body).toBe(AB_LITERAL);
  });

  it('the Review row and the summary are unchanged by a changed alpha', () => {
    routerAt(ADVANCED);
    render(<NewExperimentPage />);
    tickAndOpen();
    setValue('sequential-alpha', '0.1');
    expect(screen.getByTestId('analysis-settings-summary').textContent).toBe(
      'Analysis settings: 95% confidence, Benjamini-Hochberg correction, Sequential testing (beta) on',
    );
  });
});

describe('Advanced sequential settings: a value the API would refuse', () => {
  const ALPHA_BAD = ['0', '0.25', '-1', '', 'abc'];
  const TAU_BAD = ['0', '1.5', ''];

  it.each(ALPHA_BAD)('guided setup: alpha "%s" is refused at its field, and Next stays on the step', (value) => {
    toEstimateAb();
    tickAndOpen();
    setValue('sequential-alpha', value);
    expect(screen.getByTestId('sequential-alpha-error').textContent).toBe(ALPHA_PROBLEM);
    expect(alpha()).toHaveAttribute('aria-invalid', 'true');
    expect(alpha()).toHaveAccessibleDescription(`${ALPHA_HELP} ${ALPHA_PROBLEM}`);
    next();
    expect(heading()).toHaveTextContent(STEP_HEADINGS.estimate);
    expect(screen.getByTestId('step-error')).toHaveTextContent(
      `${SEQUENTIAL_CONFIG_TOGGLE}, ${ALPHA_LABEL}: ${ALPHA_PROBLEM}`,
    );
    expect(alpha()).toHaveFocus();
    expect(mockedApiFetch.mock.calls).toEqual([]);
  });

  it.each(TAU_BAD)('guided setup: tau² "%s" is refused at its field, and Next stays on the step', (value) => {
    toEstimateAb();
    tickAndOpen();
    setValue('sequential-tau-squared', value);
    expect(screen.getByTestId('sequential-tau-squared-error').textContent).toBe(TAU_PROBLEM);
    expect(tau()).toHaveAttribute('aria-invalid', 'true');
    next();
    expect(heading()).toHaveTextContent(STEP_HEADINGS.estimate);
    expect(screen.getByTestId('step-error')).toHaveTextContent(`${SEQUENTIAL_CONFIG_TOGGLE}, ${TAU_LABEL}: ${TAU_PROBLEM}`);
    expect(tau()).toHaveFocus();
    expect(mockedApiFetch.mock.calls).toEqual([]);
  });

  it.each([
    ['alpha', 'sequential-alpha', '0.25', ALPHA_PROBLEM],
    ['tau²', 'sequential-tau-squared', '1.5', TAU_PROBLEM],
  ])('the single-page form: %s out of range refuses Create, at its field, and sends nothing', async (_name, id, value, words) => {
    singlePageAb();
    tickAndOpen();
    setValue(id, value);
    fireEvent.click(screen.getByTestId('submit-experiment'));
    await waitFor(() => expect(screen.getByTestId(id)).toHaveFocus());
    expect(screen.getByTestId(`${id}-error`).textContent).toBe(words);
    expect(screen.getByTestId('form-error')).toHaveTextContent(words);
    expect(posts()).toHaveLength(0);
  });

  it.each([
    ['guided setup', false],
    ['the single-page form', true],
  ])('%s: a problem in the closed section opens it and focuses the field', async (_view, advanced) => {
    if (advanced) singlePageAb();
    else toEstimateAb();
    tickAndOpen();
    setValue('sequential-alpha', '0');
    fireEvent.click(toggle());
    expect(screen.queryByTestId('sequential-alpha')).not.toBeInTheDocument();
    if (advanced) {
      (screen.getByTestId('analysis-settings-details') as HTMLDetailsElement).open = false;
      fireEvent.click(screen.getByTestId('submit-experiment'));
    } else {
      next();
    }
    await waitFor(() => expect(alpha()).toHaveFocus());
    expect(toggle()).toHaveAttribute('aria-expanded', 'true');
    if (advanced) expect(screen.getByTestId('analysis-settings-details')).toHaveAttribute('open');
    expect(posts()).toHaveLength(0);
  });

  it('with an Advanced Bayesian problem too, the Bayesian one is named and focused, and both sections open', async () => {
    toEstimateAb();
    fireEvent.click(screen.getByTestId('analysis-bayesian'));
    fireEvent.click(screen.getByTestId('bayesian-config-toggle'));
    setValue('bayesian-alpha', '0');
    fireEvent.click(screen.getByTestId('bayesian-config-toggle'));
    tickAndOpen();
    setValue('sequential-alpha', '0');
    fireEvent.click(toggle());
    next();
    await waitFor(() => expect(screen.getByTestId('bayesian-alpha')).toHaveFocus());
    expect(screen.getByTestId('step-error')).toHaveTextContent(/^Advanced Bayesian settings, /);
    expect(toggle()).toHaveAttribute('aria-expanded', 'true');
    expect(alpha()).toHaveAttribute('aria-invalid', 'true');
  });
});

describe('Advanced sequential settings: what video 9 and the docs journeys read', () => {
  it("unticked, the Estimate step's analysis fieldset holds exactly the elements it held before", () => {
    toEstimateAb();
    expect(signature(screen.getByTestId('analysis-settings'))).toEqual(UNTICKED_FIELDSET);
    expect(screen.queryByText(SEQUENTIAL_CONFIG_TOGGLE)).not.toBeInTheDocument();
  });

  it('ticked and open: the sequential block keeps its two children, the section is the next block, and one grid stays', () => {
    toEstimateAb();
    tickAndOpen();
    const fieldset = screen.getByTestId('analysis-settings');
    const sequentialBlock = sequential().parentElement as HTMLElement;
    // Video 9 frames `div:has(> #analysis-sequential)`: still the box and its words only.
    expect(Array.from(sequentialBlock.children).map((c) => c.tagName)).toEqual(['INPUT', 'DIV']);
    expect(sequentialBlock.textContent).toBe(`${SEQUENTIAL_LABEL}${SEQUENTIAL_HELP} How sequential testing works`);
    expect(sequentialBlock.contains(toggle())).toBe(false);
    expect(sequentialBlock.contains(alpha())).toBe(false);
    const section = sequentialBlock.nextElementSibling as HTMLElement;
    expect(section).toBe(screen.getByTestId('sequential-config-block'));
    expect(section.parentElement).toBe(fieldset);
    expect(section.nextElementSibling).toBeNull();
    expect(section.classList.contains('grid')).toBe(false);
    // Video 9 frames `fieldset[data-testid=analysis-settings] > div.grid`: one such child.
    expect(Array.from(fieldset.children).filter((c) => c.tagName === 'DIV' && c.classList.contains('grid'))).toHaveLength(1);
  });
});

describe('Advanced sequential settings: accessibility (axe-core in jsdom; colour contrast is not computable here)', () => {
  const axeOptions: axe.RunOptions = { rules: { 'color-contrast': { enabled: false } } };
  const run = async () => {
    const container = document.querySelector('body > div');
    if (!container) throw new Error('nothing rendered');
    return (await axe.run(container, axeOptions)).violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(', ')}`);
  };

  it.each([
    ['guided setup', false],
    ['the single-page form', true],
  ])('%s: the open section, then with a refusal showing, has no axe violations', async (_view, advanced) => {
    if (advanced) {
      singlePageAb();
      (screen.getByTestId('analysis-settings-details') as HTMLDetailsElement).open = true;
    } else {
      toEstimateAb();
    }
    tickAndOpen();
    expect(await run()).toEqual([]);
    setValue('sequential-alpha', '0.3');
    setValue('sequential-tau-squared', '');
    expect(await run()).toEqual([]);
  });
});
