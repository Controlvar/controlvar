/**
 * Variance reduction on `/experiments/new` (#2281): None, CUPED (beta) or
 * Winsorization, and the one value each reads.
 *
 * Both views: guided setup (on its Estimate step) and the single-page form
 * (inside "Analysis settings"). The create request carries
 * `variance_reduction_config` only when a method is chosen; with None it is
 * AB_LITERAL byte for byte (helpers/abCreateBody.ts), so every test that pins
 * that body holds unchanged. The block sits after the analysis fieldset, not
 * inside it: video 9 frames that fieldset's children, and
 * experiment-new-sequential.test.tsx holds the sequential block as its last.
 */
import React from 'react';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import axe from 'axe-core';
import NewExperimentPage from '@/pages/experiments/new';
import { apiFetch } from '@/services/api';
import { docsUrl } from '@/services/docs';
import { STEP_HEADINGS } from '@/components/experiments/new/Wizard';
import {
  CREATE_HISTORY_LINE,
  LOOKBACK_HELP,
  LOOKBACK_LABEL,
  LOOKBACK_PROBLEM,
  PERCENTILE_HELP,
  PERCENTILE_LABEL,
  PERCENTILE_PROBLEM,
  VR_HELP,
  VR_LABEL,
} from '@/components/experiments/varianceReduction';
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

// A resolved, non-superuser DEVELOPER: with no user the page offers creation
// to anyone, so the form would render for the wrong reason.
jest.mock('@/contexts/AuthContext', () => ({
  useOptionalAuth: () => ({ user: { role: 'DEVELOPER', is_superuser: false } }),
}));

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;

const ADVANCED = { advanced: '' };

function routerAt(query: Record<string, string> = {}) {
  const search = new URLSearchParams(query).toString();
  mockRouter = makeRouter({
    pathname: '/experiments/new',
    asPath: `/experiments/new${search ? `?${search}` : ''}`,
    query,
    isReady: true,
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
const method = () => screen.getByTestId('analysis-variance-reduction') as HTMLSelectElement;
const lookback = () => screen.getByTestId('analysis-cuped-lookback');
const percentile = () => screen.getByTestId('analysis-winsorization-percentile');
const posts = () => mockedApiFetch.mock.calls.filter(([, o]) => (o?.method ?? 'GET').toUpperCase() === 'POST');

/** The one create request, as the string that goes over the wire. */
function sentBody(): string {
  expect(posts()).toHaveLength(1);
  expect(posts()[0][0]).toBe('/api/v1/experiments');
  return JSON.stringify(posts()[0][1]?.json);
}

/** AB_LITERAL with a variance reduction setting as its last key. */
const withSetting = (setting: string) => `${AB_LITERAL.slice(0, -1)},"variance_reduction_config":${setting}}`;
const CUPED_14 = withSetting('{"method":"cuped","covariate_lookback_days":14}');
const WINSORIZATION_95 = withSetting('{"method":"winsorization","winsorization_percentile":95}');

/** Guided setup on its Estimate step, the name typed and every other answer at its default. */
function toEstimate(name = AB_NAME) {
  routerAt();
  api();
  const view = render(<NewExperimentPage />);
  next();
  setValue('experiment-name', name);
  next();
  next();
  expect(heading()).toHaveTextContent(STEP_HEADINGS.estimate);
  return view;
}

/** The single-page form with the name typed. */
function singlePage(name = AB_NAME) {
  routerAt(ADVANCED);
  api();
  const view = render(<NewExperimentPage />);
  setValue('experiment-name', name);
  return view;
}

type Choice = (() => void) | undefined;

async function createGuided(choose: Choice): Promise<string> {
  const view = toEstimate();
  choose?.();
  next();
  expect(heading()).toHaveTextContent(STEP_HEADINGS.review);
  fireEvent.click(screen.getByTestId('wizard-create'));
  await waitFor(() => expect(mockRouter.push).toHaveBeenCalledWith('/experiments/exp-9'));
  const body = sentBody();
  view.unmount();
  mockedApiFetch.mockReset();
  return body;
}

async function createSinglePage(choose: Choice): Promise<string> {
  const view = singlePage();
  choose?.();
  fireEvent.click(screen.getByTestId('submit-experiment'));
  await waitFor(() => expect(mockRouter.push).toHaveBeenCalledWith('/experiments/exp-9'));
  const body = sentBody();
  view.unmount();
  mockedApiFetch.mockReset();
  return body;
}

const cuped14 = () => {
  setValue('analysis-variance-reduction', 'cuped');
  setValue('analysis-cuped-lookback', '14');
};
const winsorization95 = () => {
  setValue('analysis-variance-reduction', 'winsorization');
  setValue('analysis-winsorization-percentile', '95');
};

beforeEach(() => {
  mockedApiFetch.mockReset();
  routerAt();
});

describe('the variance reduction field', () => {
  it.each([
    ['guided setup', false],
    ['the single-page form', true],
  ])('%s: None by default, labelled, explains itself, and links to how CUPED works', (_view, advanced) => {
    if (advanced) singlePage();
    else toEstimate();
    const select = screen.getByLabelText(VR_LABEL);
    expect(select).toBe(method());
    expect(method().value).toBe('none');
    expect(Array.from(method().options).map((o) => [o.value, o.textContent])).toEqual([
      ['none', 'None'],
      ['cuped', 'CUPED (beta)'],
      ['winsorization', 'Winsorization'],
    ]);
    expect(select).toHaveAccessibleDescription(`${VR_HELP} How CUPED works`);
    const help = document.getElementById('analysis-variance-reduction-help') as HTMLElement;
    expect(within(help).getByRole('link', { name: 'How CUPED works' })).toHaveAttribute('href', docsUrl('api/cuped'));
    // Under None neither value is asked for.
    expect(screen.queryByTestId('analysis-cuped-lookback')).not.toBeInTheDocument();
    expect(screen.queryByTestId('analysis-winsorization-percentile')).not.toBeInTheDocument();
  });

  it('says what each method does, and that neither changes once the experiment leaves draft', () => {
    expect(VR_LABEL).toBe('Variance reduction (beta)');
    expect(VR_HELP).toBe(
      "CUPED narrows the results' intervals by adjusting for what each user did before they were assigned; " +
        "the results page then has a CUPED (beta) tab. Winsorization caps each user's total of a revenue, count, " +
        'duration or custom metric in every results view; conversion metrics are not capped. Neither can be ' +
        'changed once the experiment leaves draft.',
    );
    expect(LOOKBACK_HELP).toBe(
      "Each user's events in this many days before they were assigned are their history. 1 to 90.",
    );
    expect(PERCENTILE_HELP).toBe(
      "Each user's total above this percentile of the users' totals a results view reads, users with none " +
        'counted as 0, is set to it. 50 to 100; at 100 nothing changes.',
    );
    expect(CREATE_HISTORY_LINE).toBe(
      "Each metric's own events are its history. To read another metric's events instead, choose it on the " +
        "experiment's page while it is a draft.",
    );
  });

  it('CUPED asks for the lookback, 7 by default, and says each metric reads its own history', () => {
    toEstimate();
    setValue('analysis-variance-reduction', 'cuped');
    expect(screen.getByLabelText(LOOKBACK_LABEL)).toBe(lookback());
    expect(lookback()).toHaveValue(7);
    expect(lookback()).toHaveAccessibleDescription(LOOKBACK_HELP);
    expect(screen.getByTestId('analysis-cuped-history-line')).toHaveTextContent(CREATE_HISTORY_LINE);
    expect(screen.queryByTestId('analysis-winsorization-percentile')).not.toBeInTheDocument();
  });

  it('Winsorization asks for the percentile, 99 by default', () => {
    toEstimate();
    setValue('analysis-variance-reduction', 'winsorization');
    expect(screen.getByLabelText(PERCENTILE_LABEL)).toBe(percentile());
    expect(percentile()).toHaveValue(99);
    expect(percentile()).toHaveAccessibleDescription(PERCENTILE_HELP);
    expect(screen.queryByTestId('analysis-cuped-lookback')).not.toBeInTheDocument();
  });

  it('the answer carries over between the views, and a value typed is kept when the method changes', () => {
    routerAt(ADVANCED);
    const view = render(<NewExperimentPage />);
    cuped14();
    setValue('analysis-variance-reduction', 'winsorization');
    setValue('analysis-variance-reduction', 'cuped');
    expect(lookback()).toHaveValue(14);
    routerAt();
    view.rerender(<NewExperimentPage />);
    next();
    setValue('experiment-name', AB_NAME);
    next();
    next();
    expect(method().value).toBe('cuped');
    expect(lookback()).toHaveValue(14);
  });
});

describe('the create request', () => {
  it.each([
    ['guided setup', createGuided],
    ['the single-page form', createSinglePage],
  ])('%s: with None the body is AB_LITERAL, byte for byte', async (_view, create) => {
    expect(await create(undefined)).toBe(AB_LITERAL);
  });

  it.each([
    ['guided setup', createGuided],
    ['the single-page form', createSinglePage],
  ])('%s: CUPED with 14 days and Winsorization at 95 add exactly one key, last', async (_view, create) => {
    expect(await create(cuped14)).toBe(CUPED_14);
    expect(await create(winsorization95)).toBe(WINSORIZATION_95);
  });

  it('a percentile with a fraction is sent as typed', async () => {
    const body = await createGuided(() => {
      setValue('analysis-variance-reduction', 'winsorization');
      setValue('analysis-winsorization-percentile', '97.5');
    });
    expect(body).toBe(withSetting('{"method":"winsorization","winsorization_percentile":97.5}'));
  });

  it.each([
    ['guided setup', createGuided],
    ['the single-page form', createSinglePage],
  ])('%s: back to None sends no key, whatever was typed', async (_view, create) => {
    const body = await create(() => {
      cuped14();
      winsorization95();
      setValue('analysis-variance-reduction', 'none');
    });
    expect(body).toBe(AB_LITERAL);
  });

  it('guided setup and the single-page form send the same body', async () => {
    const guided = await createGuided(winsorization95);
    mockRouter.push.mockClear();
    const single = await createSinglePage(winsorization95);
    expect(single).toBe(guided);
  });

  it('comes after sequential testing, and before a bandit\'s algorithm', async () => {
    const sequential = await createGuided(() => {
      fireEvent.click(screen.getByTestId('analysis-sequential'));
      cuped14();
    });
    expect(Object.keys(JSON.parse(sequential)).slice(-2)).toEqual([
      'sequential_testing_enabled',
      'variance_reduction_config',
    ]);

    routerAt();
    api();
    render(<NewExperimentPage />);
    fireEvent.click(screen.getByTestId('wizard-type-bandit'));
    next();
    setValue('experiment-name', AB_NAME);
    next();
    next();
    cuped14();
    next();
    fireEvent.click(screen.getByTestId('wizard-create'));
    await waitFor(() => expect(posts()).toHaveLength(1));
    const bandit = JSON.parse(sentBody());
    expect(Object.keys(bandit).slice(-2)).toEqual(['variance_reduction_config', 'optimization_type']);
    expect(bandit.variance_reduction_config).toStrictEqual({ method: 'cuped', covariate_lookback_days: 14 });
  });
});

describe('a value the API would refuse', () => {
  const lookbackCases = ['0', '91', '7.5', ''];
  const percentileCases = ['49', '101', ''];

  it.each(lookbackCases)('guided setup: a lookback of "%s" is refused at its field, Next stays, nothing is sent', (value) => {
    toEstimate();
    setValue('analysis-variance-reduction', 'cuped');
    setValue('analysis-cuped-lookback', value);
    expect(screen.getByTestId('analysis-cuped-lookback-error')).toHaveTextContent(LOOKBACK_PROBLEM);
    expect(lookback()).toHaveAttribute('aria-invalid', 'true');
    expect(lookback()).toHaveAccessibleDescription(`${LOOKBACK_HELP} ${LOOKBACK_PROBLEM}`);
    next();
    expect(heading()).toHaveTextContent(STEP_HEADINGS.estimate);
    expect(screen.getByTestId('step-error')).toHaveTextContent(`${VR_LABEL}, ${LOOKBACK_LABEL}: ${LOOKBACK_PROBLEM}`);
    expect(lookback()).toHaveFocus();
    expect(mockedApiFetch.mock.calls).toEqual([]);
  });

  it.each(percentileCases)('guided setup: a percentile of "%s" is refused at its field, Next stays, nothing is sent', (value) => {
    toEstimate();
    setValue('analysis-variance-reduction', 'winsorization');
    setValue('analysis-winsorization-percentile', value);
    expect(screen.getByTestId('analysis-winsorization-percentile-error')).toHaveTextContent(PERCENTILE_PROBLEM);
    expect(percentile()).toHaveAttribute('aria-invalid', 'true');
    next();
    expect(heading()).toHaveTextContent(STEP_HEADINGS.estimate);
    expect(screen.getByTestId('step-error')).toHaveTextContent(
      `${VR_LABEL}, ${PERCENTILE_LABEL}: ${PERCENTILE_PROBLEM}`,
    );
    expect(percentile()).toHaveFocus();
    expect(mockedApiFetch.mock.calls).toEqual([]);
  });

  it.each([
    ['cuped', 'analysis-cuped-lookback', '91', `${VR_LABEL}, ${LOOKBACK_LABEL}: ${LOOKBACK_PROBLEM}`],
    ['winsorization', 'analysis-winsorization-percentile', '49', `${VR_LABEL}, ${PERCENTILE_LABEL}: ${PERCENTILE_PROBLEM}`],
  ])('the single-page form: %s refuses Create, opens Analysis settings and focuses the field', (chosen, field, value, words) => {
    singlePage();
    setValue('analysis-variance-reduction', chosen);
    setValue(field, value);
    const details = screen.getByTestId('analysis-settings-details') as HTMLDetailsElement;
    expect(details.open).toBe(false);
    fireEvent.click(screen.getByTestId('submit-experiment'));
    expect(screen.getByTestId('form-error')).toHaveTextContent(words);
    expect(details.open).toBe(true);
    expect(screen.getByTestId(field)).toHaveFocus();
    expect(screen.getByTestId(field)).toHaveAttribute('aria-invalid', 'true');
    expect(posts()).toEqual([]);
  });

  const bounds: Array<[string, string, string[]]> = [
    ['cuped', 'analysis-cuped-lookback', ['1', '90']],
    ['winsorization', 'analysis-winsorization-percentile', ['50', '100', '97.5']],
  ];
  it.each(bounds)('%s: the bounds themselves are accepted', (chosen, field, values) => {
    toEstimate();
    setValue('analysis-variance-reduction', chosen);
    for (const value of values) {
      setValue(field, value);
      expect(screen.queryByTestId(`${field}-error`)).not.toBeInTheDocument();
      expect(screen.getByTestId(field)).not.toHaveAttribute('aria-invalid');
    }
  });

  it('a hidden value is not checked: under None a bad lookback typed earlier does not stop Next', () => {
    toEstimate();
    setValue('analysis-variance-reduction', 'cuped');
    setValue('analysis-cuped-lookback', '0');
    setValue('analysis-variance-reduction', 'none');
    next();
    expect(heading()).toHaveTextContent(STEP_HEADINGS.review);
  });
});

describe('Review and the Analysis settings summary say what is on', () => {
  function toReview(choose: () => void) {
    toEstimate();
    choose();
    next();
    expect(heading()).toHaveTextContent(STEP_HEADINGS.review);
    return screen.getByTestId('review-analysis').textContent;
  }
  const winsorizationAt = (value: string) => () => {
    setValue('analysis-variance-reduction', 'winsorization');
    setValue('analysis-winsorization-percentile', value);
  };

  it('Review: says nothing about it under None', () => {
    expect(toReview(() => undefined)).toBe('95% confidence · Benjamini-Hochberg correction');
  });

  it('Review: CUPED', () => {
    expect(toReview(cuped14)).toBe('95% confidence · Benjamini-Hochberg correction · CUPED (beta) on');
  });

  it.each([
    ['51', '51st'],
    ['52', '52nd'],
    ['53', '53rd'],
    ['97.5', '97.5th'],
    ['99', '99th'],
  ])('Review: winsorization at %s reads "the %s percentile"', (value, ordinal) => {
    expect(toReview(winsorizationAt(value))).toBe(
      `95% confidence · Benjamini-Hochberg correction · Winsorization at the ${ordinal} percentile`,
    );
  });

  it('Review: after Bayesian analysis and sequential testing', () => {
    const text = toReview(() => {
      fireEvent.click(screen.getByTestId('analysis-bayesian'));
      fireEvent.click(screen.getByTestId('analysis-sequential'));
      cuped14();
    });
    expect(text).toBe(
      '95% confidence · Benjamini-Hochberg correction · Bayesian analysis on · Sequential testing (beta) on · ' +
        'CUPED (beta) on',
    );
  });

  it('the single-page form: the collapsed summary names it, last', () => {
    singlePage();
    const summary = screen.getByTestId('analysis-settings-summary');
    expect(summary.textContent).toBe('Analysis settings: 95% confidence, Benjamini-Hochberg correction');
    fireEvent.click(screen.getByTestId('analysis-sequential'));
    cuped14();
    expect(summary.textContent).toBe(
      'Analysis settings: 95% confidence, Benjamini-Hochberg correction, Sequential testing (beta) on, CUPED (beta) on',
    );
    winsorizationAt('53')();
    expect(summary.textContent).toBe(
      'Analysis settings: 95% confidence, Benjamini-Hochberg correction, Sequential testing (beta) on, ' +
        'Winsorization at the 53rd percentile',
    );
    setValue('analysis-winsorization-percentile', '');
    expect(summary.textContent).toBe(
      'Analysis settings: 95% confidence, Benjamini-Hochberg correction, Sequential testing (beta) on, Winsorization on',
    );
  });
});

describe('the analysis fieldset its readers frame is unchanged', () => {
  it.each([
    ['guided setup', false],
    ['the single-page form', true],
  ])('%s: one direct div.grid, the sequential block last, and the block right after the fieldset', (_view, advanced) => {
    if (advanced) singlePage();
    else toEstimate();
    setValue('analysis-variance-reduction', 'winsorization');
    const fieldset = screen.getByTestId('analysis-settings');
    // Video 9 focuses `fieldset[data-testid=analysis-settings] > div.grid`: exactly one.
    expect(fieldset.querySelectorAll(':scope > div.grid')).toHaveLength(1);
    expect(fieldset.lastElementChild).toBe(screen.getByTestId('analysis-sequential').parentElement);
    expect(within(fieldset).queryByTestId('analysis-variance-reduction')).not.toBeInTheDocument();
    const block = screen.getByTestId('analysis-variance-reduction-block');
    expect(block.querySelector('#analysis-sequential, #analysis-bayesian, #analysis-confidence')).toBeNull();
    expect(block.classList.contains('grid')).toBe(false);
    if (advanced) {
      expect(fieldset.nextElementSibling?.contains(block)).toBe(true);
    } else {
      expect(fieldset.nextElementSibling).toBe(block);
    }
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

  it.each(['none', 'cuped', 'winsorization'])('the Estimate step with %s chosen has no axe violations', async (chosen) => {
    toEstimate();
    setValue('analysis-variance-reduction', chosen);
    expect(await violations()).toEqual([]);
  });

  it.each([
    ['cuped', 'analysis-cuped-lookback', '0'],
    ['winsorization', 'analysis-winsorization-percentile', '101'],
  ])('the Estimate step with a refused %s value has no axe violations', async (chosen, field, value) => {
    toEstimate();
    setValue('analysis-variance-reduction', chosen);
    setValue(field, value);
    next();
    expect(await violations()).toEqual([]);
  });

  it('the single-page form with Analysis settings open and CUPED chosen has no axe violations', async () => {
    singlePage();
    (screen.getByTestId('analysis-settings-details') as HTMLDetailsElement).open = true;
    cuped14();
    expect(await violations()).toEqual([]);
  });
});
