/**
 * Schedule on a visual draft (#1545): a visual draft starts only with Start,
 * so the form has no start picker. A plain line says so in its place, and the
 * end picker stays. A start date stored anyway (a row written outside the
 * API) is shown with Remove only, which sends `{start_date: null}` on save.
 * Every other experiment's form is unchanged.
 */
import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import ExperimentDetailPage from '@/pages/experiments/[id]';
import { apiFetch } from '@/services/api';
import type { Experiment } from '@/types/experiments';
import {
  START_HELP,
  VISUAL_NO_START,
  VISUAL_STORED_START,
  fromLocalInput,
} from '@/components/experiments/ExperimentScheduleSection';
import { makeRouter, routedApi } from './helpers/apiMock';
import { visualDraft } from './helpers/visualExperiment';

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

const mockUseAuth = jest.fn();
jest.mock('@/contexts/AuthContext', () => ({ useAuth: () => mockUseAuth() }));

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;

const SCHEDULE_PATH = '/api/v1/experiments/exp-1/schedule';
/** A start date the API stores (UTC, no zone), written outside the API. */
const STORED_START = '2030-01-10T17:00:00';

async function openSchedule(current: Experiment) {
  mockedApiFetch.mockImplementation(
    routedApi([
      { path: '/api/v1/experiments/exp-1', handler: () => current },
      { path: '/api/v1/holdout', handler: () => null },
      { method: 'PUT', path: SCHEDULE_PATH, handler: () => ({ ...current, start_date: null }) },
    ]) as unknown as typeof apiFetch,
  );
  render(<ExperimentDetailPage />);
  await screen.findByTestId('experiment-detail');
  fireEvent.click(screen.getByTestId('experiment-schedule'));
  return screen.getByTestId('experiment-schedule-form');
}

const puts = () => mockedApiFetch.mock.calls.filter(([, o]) => (o?.method ?? 'GET').toUpperCase() === 'PUT');
const sentBody = () => {
  expect(puts()).toHaveLength(1);
  expect(puts()[0][0]).toBe(SCHEDULE_PATH);
  return puts()[0][1]?.json as Record<string, unknown>;
};

/** Fails when the line that stands in for the start picker is not there. */
function expectTheLine(): void {
  const line = screen.queryByTestId('schedule-visual-no-start');
  if (line === null) throw new Error('the line is missing');
  expect(line.textContent).toBe(VISUAL_NO_START);
}

beforeEach(() => {
  mockedApiFetch.mockReset();
  mockUseAuth.mockReturnValue({
    user: { id: 'user-1', email: 'dev@demo.com', username: 'dev', role: 'DEVELOPER', is_superuser: false },
    status: 'authenticated',
  });
});

describe('a visual draft', () => {
  it('has no start picker: the line stands in its place, and the end picker stays', async () => {
    await openSchedule(visualDraft());
    expectTheLine();
    expect(VISUAL_NO_START).toBe('Visual tests start when you click Start on this page, so they have no scheduled start.');
    expect(screen.queryByTestId('schedule-start')).toBeNull();
    expect(screen.queryByTestId('schedule-start-help')).toBeNull();
    expect(screen.getByTestId('schedule-end')).toBeInTheDocument();
    // The line is plain text, not a disabled field.
    expect(screen.queryByRole('textbox', { name: /start/i })).toBeNull();
    await waitFor(() => expect(document.activeElement).toBe(screen.getByTestId('schedule-end')));
  });

  it('saves an end date alone', async () => {
    await openSchedule(visualDraft());
    fireEvent.change(screen.getByTestId('schedule-end'), { target: { value: '2030-02-01T10:00' } });
    fireEvent.click(screen.getByTestId('schedule-save'));
    await screen.findByTestId('schedule-saved');
    expect(sentBody()).toEqual({ end_date: fromLocalInput('2030-02-01T10:00')?.toISOString() });
  });

  it('a start date stored anyway is shown with Remove only, and Remove sends start_date null', async () => {
    await openSchedule(visualDraft({ start_date: STORED_START }));
    expect(screen.queryByTestId('schedule-start')).toBeNull();
    expect(screen.getByTestId('schedule-visual-stored-start')).toHaveTextContent(VISUAL_STORED_START);
    expect(VISUAL_STORED_START).toBe('This visual test has a start date. Visual tests start only with Start: remove the date.');
    expect(screen.getByTestId('schedule-visual-start-date')).toHaveTextContent(/^Start: /);
    expect(screen.queryByTestId('schedule-visual-no-start')).toBeNull();
    const remove = screen.getByTestId('schedule-start-remove');
    await waitFor(() => expect(document.activeElement).toBe(remove));
    fireEvent.click(remove);
    expectTheLine();
    await waitFor(() => expect(document.activeElement).toBe(screen.getByTestId('schedule-end')));
    fireEvent.click(screen.getByTestId('schedule-save'));
    await screen.findByTestId('schedule-saved');
    expect(sentBody()).toEqual({ start_date: null });
  });
});

describe('every other experiment', () => {
  it('a draft that is not visual keeps its start picker, with no visual line', async () => {
    await openSchedule(visualDraft({ visual_config: null, design_etag: null }));
    expect(screen.getByTestId('schedule-start')).toBeInTheDocument();
    expect(screen.getByTestId('schedule-start-help')).toHaveTextContent(START_HELP);
    expect(screen.queryByTestId('schedule-visual-no-start')).toBeNull();
  });

  it('a paused visual experiment keeps its resume picker', async () => {
    await openSchedule(visualDraft({ status: 'paused', start_date: '2026-10-02T10:00:00', resume_at: null }));
    expect(screen.getByTestId('experiment-schedule-resume')).toBeInTheDocument();
    expect(screen.getByTestId('schedule-start')).toBeInTheDocument();
    expect(screen.queryByTestId('schedule-visual-no-start')).toBeNull();
  });
});
