/**
 * Guided setup's Visual card (#1545).
 *
 * - The card is the last choice of the Type step, in both profiles, and its
 *   name carries a Beta badge (the visual editor is beta). Choosing
 *   it replaces the later steps with one, "Name it and choose the page": the
 *   name, the page and a note, then [Create and open the editor].
 * - The create request is an A/B experiment with a control and Variant B at
 *   50% each, no targeting, no metric, and the page as the experiment's one
 *   page and the editor's page. Choosing another type afterwards sends that
 *   type's request exactly as before.
 * - When the page box is left holding an address, the server is asked once
 *   whether it accepts the site; its words show as a warning, and the
 *   experiment can still be created.
 * - [Create and open the editor] opens a window in the click, creates the
 *   experiment, asks for the editor link and sends the window to it, then
 *   goes to the new experiment's page, which says how the opening went. A
 *   refused create closes the window and keeps the step.
 */
import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import axe from 'axe-core';
import NewExperimentPage from '@/pages/experiments/new';
import { ApiError, apiFetch } from '@/services/api';
import { ModulesProvider } from '@/contexts/ModulesContext';
import type { ModulesInfo } from '@/services/modules';
import { STEP_HEADINGS } from '@/components/experiments/new/Wizard';
import { VISUAL_STEP_COPY } from '@/components/experiments/new/VisualStep';
import { VISUAL_PAGE_REQUIRED } from '@/components/experiments/new/formState';
import { VisualPagesSection } from '@/components/experiments/VisualPagesSection';
import { OPEN_EDITOR_COPY } from '@/components/experiments/OpenVisualEditor';
import { makeRouter } from './helpers/apiMock';
import { AB_LITERAL, AB_NAME } from './helpers/abCreateBody';
import { visualDraft } from './helpers/visualExperiment';
import { ExperimentDecisionCriteriaSection } from '@/components/experiments/ExperimentDecisionCriteriaSection';
import { CRITERIA_NOT_SAVED_CREATE } from '@/components/experiments/decisionCriteria';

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

jest.mock('@/services/twoFactor', () => ({
  qrCodeDataUrl: jest.fn(async () => 'data:image/gif;base64,R0lGODlhAQABAAAAACw='),
}));

// A resolved, non-superuser DEVELOPER by default: may create and change experiments.
let mockUser: { role: string; is_superuser: boolean } = { role: 'DEVELOPER', is_superuser: false };
jest.mock('@/contexts/AuthContext', () => ({
  useOptionalAuth: () => ({ user: mockUser }),
  useAuth: () => ({ user: mockUser, status: 'authenticated' }),
}));

let mockEffective: { effective: Record<string, string[]> | undefined; loading: boolean } = {
  effective: undefined,
  loading: false,
};
jest.mock('@/contexts/EffectivePermissionsContext', () => ({
  ...jest.requireActual('@/contexts/EffectivePermissionsContext'),
  useEffectivePermissions: () => mockEffective,
}));

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;

const FULL: ModulesInfo = { profile: 'full', modules: ['split_url'], version: 't' };
const NAME = 'Homepage headline';
const PAGE = 'https://shop.example.com/';
const CREATED = 'exp-new';
const OPEN_URL = 'https://shop.example.com/#controlvar-editor=' + 'e'.repeat(43);
const READ = '/api/v1/experiments/visual/page-origins';
const MINT = `/api/v1/experiments/${CREATED}/visual/editor-tickets`;
const NOTE = 'You choose who can join, the split and what to measure in the editor, on your page.';

/**
 * The Visual card's create request, written out by hand. Since #2598 it ends
 * with the decision criteria at their defaults, as every create of guided
 * setup but a bandit's does.
 */
const VISUAL_LITERAL =
  '{"name":"Homepage headline","experiment_type":"a_b","variants":[{"name":"Control","is_control":true,' +
  '"traffic_allocation":50},{"name":"Variant B","is_control":false,"traffic_allocation":50}],"metrics":[],' +
  '"visual_config":{"version":1,"editor_url":"https://shop.example.com/","pages":[{"match":"exact",' +
  '"url":"https://shop.example.com/"}]},"decision_criteria":{"target_effect":null,"min_runtime_days":7}}';

type Call = { path: string; method: string; json?: unknown; query?: Record<string, unknown> };
let calls: Call[];
let events: string[];
let createAnswer: () => Promise<unknown>;
let mintAnswer: () => Promise<unknown>;
let readAnswer: (values: string[]) => unknown;

beforeEach(() => {
  mockUser = { role: 'DEVELOPER', is_superuser: false };
  mockEffective = { effective: undefined, loading: false };
  calls = [];
  events = [];
  createAnswer = async () => ({ id: CREATED, status: 'draft' });
  mintAnswer = async () => ({ open_url: OPEN_URL, expires_at: '2026-12-01T10:02:00Z' });
  readAnswer = (values) => ({
    state: 'ok',
    detail: null,
    origins: values.map((origin) => ({ origin, allowed: true, reason: null, detail: null })),
  });
  mockedApiFetch.mockReset();
  mockedApiFetch.mockImplementation((async (path: string, init: { method?: string; json?: unknown; query?: Record<string, unknown> } = {}) => {
    const method = (init.method ?? 'GET').toUpperCase();
    calls.push({ path, method, json: init.json, query: init.query });
    if (method === 'POST' && path === '/api/v1/experiments') {
      events.push('create');
      return createAnswer();
    }
    if (method === 'POST' && path === MINT) {
      events.push('link');
      return mintAnswer();
    }
    if (path === READ) return readAnswer((init.query?.origin ?? []) as string[]);
    return {};
  }) as unknown as typeof apiFetch);
});

afterEach(() => {
  jest.restoreAllMocks();
});

function open(profile: ModulesInfo | null = null) {
  mockRouter = makeRouter({ pathname: '/experiments/new', asPath: '/experiments/new', query: {}, isReady: true });
  return render(
    <main>
      {profile === null ? (
        <NewExperimentPage />
      ) : (
        <ModulesProvider initial={profile}>
          <NewExperimentPage />
        </ModulesProvider>
      )}
    </main>,
  );
}

const setValue = (testId: string, value: string) =>
  fireEvent.change(screen.getByTestId(testId), { target: { value } });
const click = (testId: string) => fireEvent.click(screen.getByTestId(testId));
const radioValues = () => (screen.getAllByRole('radio') as HTMLInputElement[]).map((r) => r.value);
const creates = () => calls.filter((c) => c.method === 'POST' && c.path === '/api/v1/experiments');
const mints = () => calls.filter((c) => c.method === 'POST' && c.path === MINT);
const reads = () => calls.filter((c) => c.path === READ);

async function settle(): Promise<void> {
  await act(async () => {
    for (let i = 0; i < 10; i += 1) await Promise.resolve();
  });
}

/** A window as window.open answers, recording every address it is sent to. */
function recordingWindow() {
  const doc = document.implementation.createHTMLDocument('');
  const sent: string[] = [];
  doc.addEventListener('click', (event) => {
    const link = (event.target as Element).closest('a');
    if (link !== null) {
      sent.push(link.getAttribute('href') ?? '');
      event.preventDefault();
    }
  });
  const location = {
    assign: (url: string) => sent.push(String(url)),
    replace: (url: string) => sent.push(String(url)),
  };
  Object.defineProperty(location, 'href', { get: () => 'about:blank', set: (url: string) => sent.push(String(url)) });
  const win = { opener: {} as unknown, document: doc, close: jest.fn() };
  Object.defineProperty(win, 'location', { get: () => location, set: (url: string) => sent.push(String(url)) });
  return { win, sent };
}

function opening(win: unknown) {
  return jest.spyOn(window, 'open').mockImplementation(() => {
    events.push('window');
    return win as Window;
  });
}

/** Choose the Visual card and go to its step. */
function toVisualStep() {
  click('wizard-type-visual');
  click('wizard-next');
  expect(screen.getByTestId('wizard-step-heading')).toHaveTextContent(STEP_HEADINGS.page);
}

function fillStep(name = NAME, page = PAGE) {
  setValue('visual-name', name);
  setValue('visual-page', page);
}

describe('the Visual card', () => {
  it('is the last choice in the core profile', () => {
    open();
    expect(radioValues()).toEqual(['a_b', 'mv', 'bandit', 'visual']);
    expect(screen.getByTestId('wizard-type-a_b')).toBeChecked();
    expect(screen.getByTestId('wizard-type-visual')).not.toBeChecked();
  });

  it('is not offered to a user who may create experiments but not change them', () => {
    mockUser = { role: 'ANALYST', is_superuser: false };
    mockEffective = { effective: { experiment: ['create', 'read', 'list'] }, loading: false };
    open();
    expect(screen.getByTestId('wizard-type-a_b')).toBeChecked();
    expect(radioValues()).toEqual(['a_b', 'mv', 'bandit']);
    expect(screen.queryByTestId('wizard-type-visual')).toBeNull();
  });

  it('is the last choice in the full profile, after Split URL, with its description', () => {
    open(FULL);
    expect(radioValues()).toEqual(['a_b', 'mv', 'bandit', 'split_url', 'visual']);
    const card = screen.getByTestId('wizard-type-visual').closest('label') as HTMLElement;
    expect(card.textContent).toBe(`${VISUAL_STEP_COPY.label}${VISUAL_STEP_COPY.beta}${VISUAL_STEP_COPY.description}`);
    expect(card.textContent?.toLowerCase()).not.toMatch(/selector|dom|css|wysiwyg|payload|inject/);
  });

  it('carries a Beta badge beside its name, the badge of the CUPED results heading', () => {
    open();
    const card = screen.getByTestId('wizard-type-visual').closest('label') as HTMLElement;
    const badge = screen.getByTestId('wizard-type-visual-beta');
    expect(card).toContainElement(badge);
    expect(badge.textContent).toBe('Beta');
    expect(badge.parentElement?.textContent).toBe(`${VISUAL_STEP_COPY.label}Beta`);
    expect(badge.className).toBe('rounded-full bg-amber-100 px-2 py-0.5 text-xs font-medium text-amber-900');
  });

  it('replaces the later steps with one: the name, the page and the note', () => {
    open();
    toVisualStep();
    expect(screen.getByTestId('wizard-step-count')).toHaveTextContent('Step 2 of 2');
    expect(screen.getAllByTestId(/^wizard-step-(type|page|details|variants|estimate|review)$/).map((li) => li.dataset.testid)).toEqual([
      'wizard-step-type',
      'wizard-step-page',
    ]);
    expect(screen.getByRole('textbox', { name: 'Name *' })).toBe(screen.getByTestId('visual-name'));
    expect(screen.getByRole('textbox', { name: 'Page address *' })).toBe(screen.getByTestId('visual-page'));
    expect(screen.getByTestId('visual-step-note').textContent).toBe(NOTE);
    expect(screen.getByRole('button', { name: VISUAL_STEP_COPY.create })).toBeInTheDocument();
    expect(screen.queryByTestId('wizard-next')).toBeNull();
  });

  it('sends exactly the visual request: A/B, two variants at 50%, no targeting, no metric, the page', async () => {
    open();
    opening(recordingWindow().win);
    toVisualStep();
    fillStep();
    click('wizard-create-visual');
    await settle();
    expect(creates()).toHaveLength(1);
    expect(JSON.stringify(creates()[0].json)).toBe(VISUAL_LITERAL);
  });

  it('after choosing Visual and typing a page, A/B sends the A/B request byte for byte', async () => {
    open();
    toVisualStep();
    fillStep(AB_NAME, PAGE);
    click('wizard-back');
    click('wizard-type-a_b');
    expect(screen.getByTestId('wizard-type-visual')).not.toBeChecked();
    click('wizard-next');
    expect((screen.getByTestId('experiment-name') as HTMLInputElement).value).toBe(AB_NAME);
    click('wizard-next');
    click('wizard-next');
    click('wizard-next');
    expect(screen.getByTestId('wizard-step-heading')).toHaveTextContent(STEP_HEADINGS.review);
    click('wizard-create');
    await waitFor(() => expect(mockRouter.push).toHaveBeenCalledWith(`/experiments/${CREATED}`));
    expect(creates()).toHaveLength(1);
    expect(JSON.stringify(creates()[0].json)).toBe(AB_LITERAL);
  });

  it('sends exactly the visual request after Bayesian, sequential testing and CUPED were turned on for A/B', async () => {
    open();
    opening(recordingWindow().win);
    click('wizard-next');
    setValue('experiment-name', AB_NAME);
    click('wizard-next');
    click('wizard-next');
    expect(screen.getByTestId('wizard-step-heading')).toHaveTextContent(STEP_HEADINGS.estimate);
    click('analysis-bayesian');
    click('analysis-sequential');
    setValue('analysis-variance-reduction', 'cuped');
    expect(screen.getByTestId('analysis-bayesian')).toBeChecked();
    expect(screen.getByTestId('analysis-sequential')).toBeChecked();
    expect((screen.getByTestId('analysis-variance-reduction') as HTMLSelectElement).value).toBe('cuped');
    click('wizard-back');
    click('wizard-back');
    click('wizard-back');
    toVisualStep();
    fillStep();
    click('wizard-create-visual');
    await settle();
    expect(creates()).toHaveLength(1);
    expect(JSON.stringify(creates()[0].json)).toBe(VISUAL_LITERAL);
  });

  it('refuses a blank name or page on the step, opening no window and sending nothing', () => {
    open();
    const open_ = jest.spyOn(window, 'open');
    toVisualStep();
    click('wizard-create-visual');
    expect(screen.getByTestId('step-error')).toHaveTextContent('Name is required.');
    expect(screen.getByTestId('visual-name')).toHaveFocus();
    setValue('visual-name', NAME);
    click('wizard-create-visual');
    expect(screen.getByTestId('step-error')).toHaveTextContent(VISUAL_PAGE_REQUIRED);
    expect(screen.getByTestId('visual-page')).toHaveFocus();
    expect(open_).not.toHaveBeenCalled();
    expect(creates()).toHaveLength(0);
  });
});

describe("the page's site", () => {
  it('asks once when the box is left, with the page alone, and shows the server\'s words for a site it does not accept', async () => {
    const detail =
      'staging.example.com is not allowed by your Controlvar server yet. Ask whoever runs it to add https://staging.example.com to CORS_ORIGINS and restart it.';
    readAnswer = (values) => ({
      state: 'ok',
      detail: null,
      origins: values.map((origin) => ({ origin, allowed: false, reason: 'not_allowed', detail })),
    });
    open();
    toVisualStep();
    fillStep(NAME, 'https://staging.example.com/landing');
    fireEvent.blur(screen.getByTestId('visual-page'));
    await settle();
    fireEvent.blur(screen.getByTestId('visual-page'));
    await settle();
    expect(reads()).toHaveLength(1);
    expect(reads()[0].query).toEqual({ origin: ['https://staging.example.com/landing'] });
    const warning = screen.getByTestId('visual-page-warning');
    expect(warning.textContent).toBe(detail);
    expect(warning).toHaveAttribute('role', 'status');
  });

  it('an edit clears the warning, and the box is asked about again when left, even for the same address', async () => {
    readAnswer = (values) => ({
      state: 'ok',
      detail: null,
      origins: values.map((origin) => ({ origin, allowed: false, reason: 'not_allowed', detail: 'Not allowed yet.' })),
    });
    open();
    toVisualStep();
    fillStep();
    fireEvent.blur(screen.getByTestId('visual-page'));
    await settle();
    expect(screen.getByTestId('visual-page-warning').textContent).toBe('Not allowed yet.');
    setValue('visual-page', `${PAGE}x`);
    expect(screen.getByTestId('visual-page-warning').textContent).toBe('');
    setValue('visual-page', PAGE);
    fireEvent.blur(screen.getByTestId('visual-page'));
    await settle();
    expect(reads()).toHaveLength(2);
    expect(screen.getByTestId('visual-page-warning').textContent).toBe('Not allowed yet.');
  });

  it.each(['every_site_allowed', 'no_dashboard_origin'] as const)("under %s, shows the server's words", async (state) => {
    const detail = `The server says ${state}.`;
    readAnswer = () => ({ state, detail, origins: [] });
    open();
    toVisualStep();
    fillStep();
    fireEvent.blur(screen.getByTestId('visual-page'));
    await settle();
    expect(screen.getByTestId('visual-page-warning').textContent).toBe(detail);
  });

  it('an accepted site shows nothing, and a failed check shows nothing', async () => {
    open();
    toVisualStep();
    fillStep();
    fireEvent.blur(screen.getByTestId('visual-page'));
    await settle();
    expect(screen.getByTestId('visual-page-warning').textContent).toBe('');
    readAnswer = () => {
      throw new ApiError({ status: 422, detail: 'Not an address.' });
    };
    setValue('visual-page', 'https://other.example.com/');
    fireEvent.blur(screen.getByTestId('visual-page'));
    await settle();
    expect(reads()).toHaveLength(2);
    expect(screen.getByTestId('visual-page-warning').textContent).toBe('');
  });

  it('a site the server does not accept still creates the experiment', async () => {
    readAnswer = (values) => ({
      state: 'ok',
      detail: null,
      origins: values.map((origin) => ({ origin, allowed: false, reason: 'not_allowed', detail: 'Not allowed.' })),
    });
    open();
    opening(recordingWindow().win);
    toVisualStep();
    fillStep();
    fireEvent.blur(screen.getByTestId('visual-page'));
    await settle();
    expect(screen.getByTestId('visual-page-warning').textContent).toBe('Not allowed.');
    click('wizard-create-visual');
    await settle();
    expect(creates()).toHaveLength(1);
    expect(mockRouter.push).toHaveBeenCalledWith(`/experiments/${CREATED}`);
  });
});

describe('[Create and open the editor]', () => {
  it('opens a window in the click, creates, asks for the link, sends the window to it, and goes to the new page', async () => {
    open();
    const opened = recordingWindow();
    const open_ = opening(opened.win);
    toVisualStep();
    fillStep();
    click('wizard-create-visual');
    expect(open_).toHaveBeenCalledWith('', '_blank');
    await settle();
    expect(events).toEqual(['window', 'create', 'link']);
    expect(opened.sent).toEqual([OPEN_URL]);
    expect(opened.win.close).not.toHaveBeenCalled();
    expect(mockRouter.push).toHaveBeenCalledWith(`/experiments/${CREATED}`);
    // The new experiment's page says the editor is opening on the page.
    render(<VisualPagesSection experiment={visualDraft({ id: CREATED })} mayChange />);
    expect(screen.getByTestId('visual-editor-status').textContent).toBe(`Opening ${PAGE} in the editor…`);
  });

  it('a refused create closes the window, asks for no link, and keeps the step with the API\'s words', async () => {
    createAnswer = async () => {
      throw new ApiError({
        status: 422,
        detail: [{ loc: ['body', 'visual_config', 'pages', 0, 'url'], msg: 'Value error, Not a page address.', type: 'value_error' }],
      });
    };
    open();
    const opened = recordingWindow();
    opening(opened.win);
    toVisualStep();
    fillStep();
    click('wizard-create-visual');
    await settle();
    expect(opened.win.close).toHaveBeenCalledTimes(1);
    expect(opened.sent).toEqual([]);
    expect(mints()).toHaveLength(0);
    expect(mockRouter.push).not.toHaveBeenCalledWith(`/experiments/${CREATED}`);
    expect(screen.getByTestId('wizard-step-heading')).toHaveTextContent(STEP_HEADINGS.page);
    const error = screen.getByTestId('visual-create-error');
    expect(error.textContent).toBe('visual_config.pages.0.url: Value error, Not a page address.');
    expect(error).toHaveFocus();
  });

  it("a refused link after the create closes the window and shows the API's words on the new page", async () => {
    const detail = 'Your Controlvar server does not know this dashboard\'s address (https://dash.example.com), so it will not open the editor. Ask whoever runs Controlvar to add it to DASHBOARD_ORIGINS.';
    mintAnswer = async () => {
      throw new ApiError({ status: 403, detail });
    };
    open();
    const opened = recordingWindow();
    opening(opened.win);
    toVisualStep();
    fillStep();
    click('wizard-create-visual');
    await settle();
    expect(events).toEqual(['window', 'create', 'link']);
    expect(opened.win.close).toHaveBeenCalledTimes(1);
    if (opened.sent.length !== 0) throw new Error(`window sent after 403: ${JSON.stringify(opened.sent)}`);
    expect(mockRouter.push).toHaveBeenCalledWith(`/experiments/${CREATED}`);
    render(<VisualPagesSection experiment={visualDraft({ id: CREATED })} mayChange />);
    const alert = screen.getByTestId('visual-editor-error');
    expect(alert.textContent).toBe(detail);
    expect(alert).toHaveFocus();
  });

  it('a blocked window still creates the experiment and goes to its page, which says so; no link is asked for', async () => {
    jest.spyOn(window, 'open').mockImplementation(() => null);
    open();
    toVisualStep();
    fillStep();
    click('wizard-create-visual');
    await settle();
    expect(creates()).toHaveLength(1);
    expect(mints()).toHaveLength(0);
    expect(mockRouter.push).toHaveBeenCalledWith(`/experiments/${CREATED}`);
    render(<VisualPagesSection experiment={visualDraft({ id: CREATED })} mayChange />);
    expect(screen.getByTestId('visual-editor-blocked').textContent).toBe(OPEN_EDITOR_COPY.blocked);
    expect(screen.getByTestId('visual-editor-page')).toBeInTheDocument();
  });
});

describe('the keyboard alone', () => {
  it('chooses Visual, fills the step, and creates and opens the editor', async () => {
    const user = userEvent.setup();
    open();
    const opened = recordingWindow();
    opening(opened.win);
    const tabTo = async (testId: string) => {
      for (let i = 0; i < 40 && document.activeElement !== screen.getByTestId(testId); i += 1) await user.tab();
      expect(screen.getByTestId(testId)).toHaveFocus();
    };
    await tabTo('wizard-type-a_b');
    await user.keyboard('{ArrowDown}{ArrowDown}{ArrowDown}');
    expect(screen.getByTestId('wizard-type-visual')).toBeChecked();
    await tabTo('wizard-next');
    await user.keyboard('{Enter}');
    expect(screen.getByTestId('wizard-step-heading')).toHaveTextContent(STEP_HEADINGS.page);
    expect(screen.getByTestId('wizard-step-heading')).toHaveFocus();
    await user.tab();
    expect(screen.getByTestId('visual-name')).toHaveFocus();
    await user.keyboard(NAME);
    await user.tab();
    expect(screen.getByTestId('visual-page')).toHaveFocus();
    await user.keyboard(PAGE);
    await tabTo('wizard-create-visual');
    await user.keyboard('{Enter}');
    await settle();
    expect(JSON.stringify(creates()[0].json)).toBe(VISUAL_LITERAL);
    expect(opened.sent).toEqual([OPEN_URL]);
  });
});

describe('accessibility', () => {
  async function violations(): Promise<string[]> {
    const results = await axe.run(document.body);
    return results.violations.map((v) => v.id);
  }

  it('has no axe issues: the Type step with the card, and the step empty, warned and refused', async () => {
    const view = open();
    expect(await violations()).toEqual([]);
    toVisualStep();
    expect(await violations()).toEqual([]);
    readAnswer = (values) => ({
      state: 'ok',
      detail: null,
      origins: values.map((origin) => ({ origin, allowed: false, reason: 'not_allowed', detail: 'Not allowed yet.' })),
    });
    fillStep();
    fireEvent.blur(screen.getByTestId('visual-page'));
    await settle();
    expect(screen.getByTestId('visual-page-warning').textContent).toBe('Not allowed yet.');
    expect(await violations()).toEqual([]);
    createAnswer = async () => {
      throw new ApiError({ status: 422, detail: 'Refused.' });
    };
    opening(recordingWindow().win);
    click('wizard-create-visual');
    await settle();
    expect(screen.getByTestId('visual-create-error')).toBeInTheDocument();
    expect(await violations()).toEqual([]);
    view.unmount();
  });
});

// --- #2598: the decision criteria and their echo check -------------------------

describe('the decision criteria of a visual experiment', () => {
  const DEFAULTS = { target_effect: null, min_runtime_days: 7 };

  async function createVisual() {
    open();
    opening(recordingWindow().win);
    toVisualStep();
    fillStep();
    click('wizard-create-visual');
    await settle();
    expect(creates()).toHaveLength(1);
  }

  it('sends the defaults, and an answer without them leaves the notice on the draft page', async () => {
    await createVisual();
    expect((creates()[0].json as { decision_criteria?: unknown }).decision_criteria).toEqual(DEFAULTS);
    render(<ExperimentDecisionCriteriaSection experiment={visualDraft({ id: CREATED })} mayChange onSaved={jest.fn()} />);
    expect(screen.getByTestId('decision-settings-not-saved-on-create').textContent).toBe(CRITERIA_NOT_SAVED_CREATE);
  });

  it('an answer that echoes them leaves no notice', async () => {
    createAnswer = async () => ({ id: CREATED, status: 'draft', decision_criteria: { ...DEFAULTS } });
    await createVisual();
    render(
      <ExperimentDecisionCriteriaSection
        experiment={visualDraft({ id: CREATED, decision_criteria: { ...DEFAULTS } })}
        mayChange
        onSaved={jest.fn()}
      />,
    );
    expect(screen.getByTestId('experiment-decision-criteria-section')).toBeInTheDocument();
    expect(screen.queryByTestId('decision-settings-not-saved-on-create')).toBeNull();
  });
});
