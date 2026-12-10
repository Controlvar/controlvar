/**
 * Admin → Environments (#2013): a superuser turns approval for flag changes on
 * or off per environment, and picks who approves there.
 *
 * The settings are read when the page opens and again after every save,
 * saved or refused, never from a cache. A save sends only what changed.
 * Turning approval on asks first, and the question names what is then
 * refused in the API's own words (the dashboard's copies of them, imported,
 * never retyped). A refused save shows the API's answer and never "Saved.".
 * Every mocked answer and every body sent is held to the OpenAPI snapshot.
 */
import React from 'react';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import axe from 'axe-core';
import {
  ENVIRONMENTS_LOAD_ERROR,
  EnvironmentsAdminPage,
  SAVED,
  TURN_ON_CONFIRM_TEXT,
  turnOnQuestion,
} from '@/pages/admin/environments';
import { apiFetch, ApiFetchOptions } from '@/services/api';
import { ROLLOUT_REFUSED, flagLevelRefusalText } from '@/utils/flagApprovals';
import { shapeErrors } from '@/tests/helpers/openapiShape';
import { renderInAppRoot } from '@/tests/helpers/renderInAppRoot';
import { apiError, routedApi, Route } from '@/tests/pages/helpers/apiMock';

jest.mock('@/services/api', () => ({
  ...jest.requireActual('@/services/api'),
  apiFetch: jest.fn(),
}));

jest.mock('next/head', () => {
  const Head = ({ children }: { children: React.ReactNode }) => <>{children}</>;
  Head.displayName = 'MockHead';
  return Head;
});

jest.mock('next/link', () => {
  const MockLink = ({ children, href, ...rest }: { children: React.ReactNode; href: string; [key: string]: unknown }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  );
  MockLink.displayName = 'MockLink';
  return MockLink;
});

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;

type Key = 'production' | 'staging' | 'development';
interface Stored {
  requires_approval: boolean;
  approver_role: 'ADMIN' | 'DEVELOPER';
}
const NAMES: Record<Key, string> = { production: 'Production', staging: 'Staging', development: 'Development' };

function answer(state: Record<Key, Stored>) {
  return (['production', 'staging', 'development'] as Key[]).map((key) => ({
    key,
    name: NAMES[key],
    default: key === 'production',
    ...state[key],
  }));
}

function off(): Record<Key, Stored> {
  return {
    production: { requires_approval: false, approver_role: 'ADMIN' },
    staging: { requires_approval: false, approver_role: 'ADMIN' },
    development: { requires_approval: false, approver_role: 'ADMIN' },
  };
}

interface Setup {
  /** What the server stores; a PUT that succeeds changes it. */
  state?: Record<Key, Stored>;
  /** The answer each PUT gets instead of saving. */
  refuse?: { status: number; detail: string };
  /** The list read fails. */
  readFails?: boolean;
  /** Changed by someone else after the first read. */
  meanwhile?: (state: Record<Key, Stored>) => void;
}

function install(o: Setup = {}) {
  const state = o.state ?? off();
  let reads = 0;
  const routes: Route[] = [
    {
      path: '/api/v1/environments',
      handler: () => {
        if (o.readFails) throw apiError(500, 'down');
        reads += 1;
        if (reads === 2) o.meanwhile?.(state);
        return answer(state);
      },
    },
    {
      method: 'PUT',
      path: /^\/api\/v1\/environments\/[a-z]+$/,
      handler: (p, opts) => {
        if (o.refuse) throw apiError(o.refuse.status, o.refuse.detail);
        const key = p.split('/')[4] as Key;
        state[key] = { ...state[key], ...(opts.json as Partial<Stored>) };
        return answer(state).find((entry) => entry.key === key);
      },
    },
  ];
  mockedApiFetch.mockImplementation(routedApi(routes) as unknown as typeof apiFetch);
  return state;
}

function calls(): string[] {
  return mockedApiFetch.mock.calls.map(([p, opts]) => {
    const method = ((opts as ApiFetchOptions | undefined)?.method ?? 'GET').toUpperCase();
    return `${method} ${String(p)}`;
  });
}
const writes = () => mockedApiFetch.mock.calls.filter(([, opts]) => (opts as ApiFetchOptions | undefined)?.method);
const reads = () => calls().filter((c) => c === 'GET /api/v1/environments').length;

async function renderPage() {
  const result = renderInAppRoot(<EnvironmentsAdminPage />);
  await waitFor(() => expect(screen.queryByTestId('environments-loading')).not.toBeInTheDocument());
  return result;
}

const box = (key: Key) => screen.getByTestId(`environment-${key}`);
const save = (key: Key) => screen.getByRole('button', { name: `Save approval setting for ${NAMES[key]}` });

beforeEach(() => {
  mockedApiFetch.mockReset();
});

it('holds the mocked answers and the bodies it sends to the OpenAPI snapshot', () => {
  for (const entry of answer(off())) expect(shapeErrors('FlagEnvironmentRead', entry)).toEqual([]);
  for (const body of [{ requires_approval: true }, { approver_role: 'DEVELOPER' }, { requires_approval: false, approver_role: 'ADMIN' }]) {
    expect(shapeErrors('FlagEnvironmentPolicyUpdate', body)).toEqual([]);
  }
});

it('shows each environment with its two controls, as stored', async () => {
  const state = off();
  state.staging = { requires_approval: true, approver_role: 'DEVELOPER' };
  install({ state });
  await renderPage();
  expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Environments');
  for (const key of ['production', 'staging', 'development'] as Key[]) {
    expect(box(key).tagName).toBe('FIELDSET');
    expect(box(key)).toHaveAccessibleName(NAMES[key]);
    const group = within(box(key));
    const requires = group.getByRole('checkbox', { name: 'Require approval for flag changes' });
    const role = group.getByRole('combobox', { name: 'Who can approve' });
    expect((requires as HTMLInputElement).checked).toBe(key === 'staging');
    expect((role as HTMLSelectElement).value).toBe(key === 'staging' ? 'DEVELOPER' : 'ADMIN');
    expect(within(role).getAllByRole('option').map((o) => o.textContent)).toEqual([
      'Admins and superusers',
      'Developers, admins and superusers',
    ]);
    expect(save(key)).toHaveTextContent('Save');
  }
  expect(writes()).toEqual([]);
});

it('asks before turning approval on, naming what Production then refuses', async () => {
  install();
  await renderPage();
  fireEvent.click(within(box('production')).getByRole('checkbox'));
  fireEvent.click(save('production'));
  const question = screen.getByRole('dialog', { name: turnOnQuestion('Production') });
  expect(question).toHaveTextContent(TURN_ON_CONFIRM_TEXT);
  const refused = within(screen.getByTestId('environment-confirm-refused-production')).getAllByRole('listitem');
  expect(refused.map((item) => item.textContent)).toEqual([flagLevelRefusalText(['production']), ROLLOUT_REFUSED]);
  expect(question).toHaveAccessibleDescription(expect.stringContaining(ROLLOUT_REFUSED));
  // Nothing is sent until the answer is yes; the safe answer has focus.
  expect(writes()).toEqual([]);
  expect(screen.getByTestId('environment-confirm-back-production')).toHaveFocus();
});

it('names every environment that will then require approval, and Production only when it is one', async () => {
  const state = off();
  state.production = { requires_approval: true, approver_role: 'ADMIN' };
  install({ state });
  await renderPage();
  fireEvent.click(within(box('staging')).getByRole('checkbox'));
  fireEvent.click(save('staging'));
  expect(
    within(screen.getByTestId('environment-confirm-refused-staging'))
      .getAllByRole('listitem')
      .map((item) => item.textContent),
  ).toEqual([flagLevelRefusalText(['production', 'staging']), ROLLOUT_REFUSED]);
  expect(writes()).toEqual([]);
});

it('without Production, the question names only the flag-level refusal', async () => {
  install();
  await renderPage();
  fireEvent.click(within(box('development')).getByRole('checkbox'));
  fireEvent.click(save('development'));
  expect(
    within(screen.getByTestId('environment-confirm-refused-development'))
      .getAllByRole('listitem')
      .map((item) => item.textContent),
  ).toEqual([flagLevelRefusalText(['development'])]);
});

it('saves only after yes, sends only what changed, says Saved. and reads the settings again', async () => {
  const state = install();
  await renderPage();
  fireEvent.click(within(box('production')).getByRole('checkbox'));
  fireEvent.click(save('production'));
  await act(async () => {
    fireEvent.click(screen.getByTestId('environment-confirm-yes-production'));
  });
  await waitFor(() => expect(screen.getByTestId('environment-saved-production')).toHaveTextContent(SAVED));
  expect(screen.getByTestId('environment-saved-production')).toHaveAttribute('role', 'status');
  const sent = writes();
  expect(sent.map(([p, opts]) => [p, (opts as ApiFetchOptions).method, (opts as ApiFetchOptions).json])).toEqual([
    ['/api/v1/environments/production', 'PUT', { requires_approval: true }],
  ]);
  expect(shapeErrors('FlagEnvironmentPolicyUpdate', (sent[0][1] as ApiFetchOptions).json)).toEqual([]);
  expect(state.production.requires_approval).toBe(true);
  expect(reads()).toBe(2);
  expect(within(box('production')).getByRole('checkbox')).toBeChecked();
  expect(save('production')).toHaveFocus();
});

it('changes who approves without asking, sending the role alone', async () => {
  install();
  await renderPage();
  fireEvent.change(within(box('staging')).getByRole('combobox'), { target: { value: 'DEVELOPER' } });
  await act(async () => {
    fireEvent.click(save('staging'));
  });
  await waitFor(() => expect(screen.getByTestId('environment-saved-staging')).toHaveTextContent(SAVED));
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect(writes().map(([p, opts]) => [p, (opts as ApiFetchOptions).json])).toEqual([
    ['/api/v1/environments/staging', { approver_role: 'DEVELOPER' }],
  ]);
});

it('turns approval off without asking', async () => {
  const state = off();
  state.production = { requires_approval: true, approver_role: 'DEVELOPER' };
  install({ state });
  await renderPage();
  fireEvent.click(within(box('production')).getByRole('checkbox'));
  await act(async () => {
    fireEvent.click(save('production'));
  });
  await waitFor(() => expect(screen.getByTestId('environment-saved-production')).toHaveTextContent(SAVED));
  expect(writes().map(([p, opts]) => [p, (opts as ApiFetchOptions).json])).toEqual([
    ['/api/v1/environments/production', { requires_approval: false }],
  ]);
  expect(within(box('production')).getByRole('checkbox')).not.toBeChecked();
  expect((within(box('production')).getByRole('combobox') as HTMLSelectElement).value).toBe('DEVELOPER');
});

it('sends nothing when nothing changed', async () => {
  install();
  await renderPage();
  expect(save('production')).toHaveAttribute('aria-disabled', 'true');
  await act(async () => {
    fireEvent.click(save('production'));
  });
  expect(writes()).toEqual([]);
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
});

it.each([
  [403, 'Not enough permissions'],
  [500, 'Could not change the environment\'s approval setting. Request ID: abc'],
])('a refused save (%i) shows the answer, never Saved., and the settings as stored', async (status, detail) => {
  install({ refuse: { status, detail } });
  await renderPage();
  fireEvent.change(within(box('production')).getByRole('combobox'), { target: { value: 'DEVELOPER' } });
  await act(async () => {
    fireEvent.click(save('production'));
  });
  await waitFor(() => expect(screen.getByTestId('environment-error-production')).toHaveTextContent(detail));
  expect(screen.getByTestId('environment-error-production')).toHaveAttribute('role', 'alert');
  expect(screen.queryByText(SAVED)).not.toBeInTheDocument();
  expect(screen.getByTestId('environment-saved-production')).toHaveTextContent('');
  expect(reads()).toBe(2);
  expect((within(box('production')).getByRole('combobox') as HTMLSelectElement).value).toBe('ADMIN');
});

it('shows what is stored after a save, never what it read before', async () => {
  install({
    meanwhile: (state) => {
      state.development = { requires_approval: true, approver_role: 'DEVELOPER' };
    },
  });
  await renderPage();
  expect(within(box('development')).getByRole('checkbox')).not.toBeChecked();
  // Picked on the page and not saved: kept.
  fireEvent.change(within(box('production')).getByRole('combobox'), { target: { value: 'DEVELOPER' } });
  fireEvent.change(within(box('staging')).getByRole('combobox'), { target: { value: 'DEVELOPER' } });
  await act(async () => {
    fireEvent.click(save('staging'));
  });
  await waitFor(() => expect(screen.getByTestId('environment-saved-staging')).toHaveTextContent(SAVED));
  expect(reads()).toBe(2);
  expect(within(box('development')).getByRole('checkbox')).toBeChecked();
  expect((within(box('development')).getByRole('combobox') as HTMLSelectElement).value).toBe('DEVELOPER');
  expect((within(box('production')).getByRole('combobox') as HTMLSelectElement).value).toBe('DEVELOPER');
});

it('a failed read shows that it failed and no controls', async () => {
  install({ readFails: true });
  renderInAppRoot(<EnvironmentsAdminPage />);
  await waitFor(() => expect(screen.getByTestId('environments-load-error')).toHaveTextContent(ENVIRONMENTS_LOAD_ERROR));
  expect(screen.getByTestId('environments-load-error')).toHaveAttribute('role', 'alert');
  expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
  expect(screen.queryByRole('combobox')).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: /^Save approval setting/ })).not.toBeInTheDocument();
});

it('closes the question when its setting is changed again, so it is asked about what is sent', async () => {
  install();
  await renderPage();
  const requires = within(box('production')).getByRole('checkbox');
  fireEvent.click(requires);
  fireEvent.click(save('production'));
  expect(screen.getByRole('dialog')).toBeInTheDocument();
  fireEvent.click(requires);
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect(writes()).toEqual([]);
});

it('Go back closes the question, sends nothing and returns focus to Save', async () => {
  install();
  await renderPage();
  fireEvent.click(within(box('production')).getByRole('checkbox'));
  save('production').focus();
  fireEvent.click(save('production'));
  await act(async () => {
    fireEvent.click(screen.getByTestId('environment-confirm-back-production'));
  });
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect(writes()).toEqual([]);
  expect(save('production')).toHaveFocus();
});

describe('accessibility (axe-core in jsdom; colour contrast is not computable here)', () => {
  const axeOptions: axe.RunOptions = { rules: { 'color-contrast': { enabled: false } } };

  it('has no axe violations as loaded, with the question open, and after a refused save', async () => {
    install({ refuse: { status: 403, detail: 'Not enough permissions' } });
    const { appRoot } = await renderPage();
    expect((await axe.run(appRoot, axeOptions)).violations.map((v) => v.id)).toStrictEqual([]);
    fireEvent.click(within(box('production')).getByRole('checkbox'));
    fireEvent.click(save('production'));
    expect((await axe.run(appRoot, axeOptions)).violations.map((v) => v.id)).toStrictEqual([]);
    await act(async () => {
      fireEvent.click(screen.getByTestId('environment-confirm-yes-production'));
    });
    await waitFor(() => expect(screen.getByTestId('environment-error-production')).toBeInTheDocument());
    expect((await axe.run(appRoot, axeOptions)).violations.map((v) => v.id)).toStrictEqual([]);
  });
});
