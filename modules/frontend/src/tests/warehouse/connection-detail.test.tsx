/**
 * /warehouse/connections/[id]: every reader sees the non-secret settings;
 * only ADMIN edits, tests, regenerates a key or deletes.
 */
import React from 'react';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import axe from 'axe-core';
// The delete confirm makes `#__next` inert and portals beside it, so every
// render is mounted the way Next mounts the page (#369).
import { APP_ROOT_ID, renderInAppRoot as render } from '@/tests/helpers/renderInAppRoot';
import { ModulesProvider } from '@/contexts/ModulesContext';
import { ApiError, type UserMe } from '@/services/api';
import ConnectionPage from '@modules/pages/warehouse/connections/[id]';
import { type Connection, warehouseService } from '@modules/services/warehouse';
import { shapeErrors } from '@/tests/helpers/openapiShape';
import { DATABRICKS_TEST_COST_NOTE } from '@modules/components/warehouse/common';
import { DATABRICKS_SAVED_TOGETHER } from '@modules/components/warehouse/validation';
import {
  CLIENT_SECRET_SENTINEL,
  DATABRICKS_CLIENT_ID,
  DATABRICKS_HOST,
  DATABRICKS_OTHER_HOST,
  DATABRICKS_WAREHOUSE_ID,
  KEY_SENTINEL,
  SERVICE_ACCOUNT_JSON,
  WAREHOUSE_INFO,
  apiError,
  connection,
  connectors,
  databricksConnection,
  snowflakeConnection,
  user,
} from './fixtures';

let mockUser: UserMe | null = null;
const mockPush = jest.fn();

jest.mock('@/contexts/AuthContext', () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock('next/router', () => ({
  useRouter: () => ({
    pathname: '/warehouse/connections/[id]',
    asPath: '/warehouse/connections/c-1',
    query: { id: 'c-1' },
    isReady: true,
    push: mockPush,
    replace: jest.fn(),
  }),
}));
jest.mock('next/head', () => {
  const MockHead = ({ children }: { children: React.ReactNode }) => <>{children}</>;
  MockHead.displayName = 'MockHead';
  return MockHead;
});
jest.mock('next/link', () => {
  const MockLink = ({ children, href, ...rest }: { children: React.ReactNode; href: string }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  );
  MockLink.displayName = 'MockLink';
  return MockLink;
});
jest.mock('@modules/services/warehouse', () => ({
  ...jest.requireActual('@modules/services/warehouse'),
  warehouseService: {
    getConnection: jest.fn(),
    listConnectors: jest.fn(),
    updateConnection: jest.fn(),
    deleteConnection: jest.fn(),
    testConnection: jest.fn(),
    regenerateKey: jest.fn(),
  },
}));

const svc = warehouseService as jest.Mocked<typeof warehouseService>;

function renderPage() {
  return render(
    <ModulesProvider initial={WAREHOUSE_INFO}>
      <ConnectionPage />
    </ModulesProvider>,
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  mockUser = user('ADMIN');
  svc.getConnection.mockResolvedValue(connection());
  svc.listConnectors.mockResolvedValue(connectors({ bigquery: true, snowflake: true }));
  svc.testConnection.mockResolvedValue({ ok: true, warehouse_type: 'bigquery', promoted_pending_key: false });
});

it('shows the non-secret settings and the credential status', async () => {
  renderPage();
  const details = await screen.findByTestId('warehouse-connection-details');
  expect(details).toHaveTextContent('Billing project');
  expect(details).toHaveTextContent('acme-billing');
  expect(details).toHaveTextContent('controlvar@acme-billing.iam.gserviceaccount.com');
  expect(details).toHaveTextContent('Credentials stored');
  expect(details).toHaveTextContent('50 GB');
  expect(details).toHaveTextContent('20 (UTC day, previews included)');
  expect(details.querySelector('time')).toHaveAttribute('datetime', '2026-09-28T10:00:00.000Z');
});

it.each(['DEVELOPER', 'ANALYST'] as const)('shows %s the settings and the refusal instead of the controls', async (role) => {
  mockUser = user(role);
  renderPage();
  await screen.findByTestId('warehouse-connection-details');
  expect(screen.getByTestId('warehouse-role-notice')).toHaveTextContent(
    `Changing a warehouse connection requires the ADMIN role; you are ${role}.`,
  );
  for (const name of ['Edit', 'Test connection', 'Delete']) {
    expect(screen.queryByRole('button', { name })).not.toBeInTheDocument();
  }
});

it('shows VIEWER the refusal and loads nothing', async () => {
  mockUser = user('VIEWER');
  renderPage();
  expect(await screen.findByTestId('warehouse-role-notice')).toHaveTextContent('you are VIEWER.');
  expect(svc.getConnection).not.toHaveBeenCalled();
});

it('shows a load error with retry', async () => {
  svc.getConnection.mockRejectedValueOnce(apiError(404, 'not_found', 'Warehouse connection not found.'));
  renderPage();
  expect(await screen.findByTestId('warehouse-load-error')).toHaveTextContent('Warehouse connection not found.');
  fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
  expect(await screen.findByTestId('warehouse-connection-details')).toBeInTheDocument();
});

it('tests the connection and announces the result, moving focus to it', async () => {
  renderPage();
  fireEvent.click(await screen.findByRole('button', { name: 'Test connection' }));
  const result = screen.getByTestId('warehouse-connection-test-result');
  await waitFor(() => expect(result).toHaveTextContent('Test passed at'));
  expect(result).toHaveAttribute('aria-live', 'polite');
  expect(result).toHaveFocus();
  expect(svc.testConnection).toHaveBeenCalledWith('c-1');
});

it('reports a failed test with the coded message, never a vendor text', async () => {
  svc.testConnection.mockRejectedValue(apiError(502, 'permission_denied', 'The warehouse role does not have permission for this query.'));
  renderPage();
  fireEvent.click(await screen.findByRole('button', { name: 'Test connection' }));
  await waitFor(() =>
    expect(screen.getByTestId('warehouse-connection-test-result')).toHaveTextContent(
      'Test failed: The warehouse role does not have permission for this query.',
    ),
  );
});

describe('a connection whose connector is not available', () => {
  it('says so and does not offer test, edit or a new key; delete stays', async () => {
    svc.getConnection.mockResolvedValue(snowflakeConnection({ enabled: false }));
    svc.listConnectors.mockResolvedValue(connectors());
    renderPage();
    expect(await screen.findByTestId('warehouse-connection-unavailable')).toHaveTextContent(
      "Snowflake isn't available on this deployment yet.",
    );
    expect(screen.getByRole('button', { name: 'Test connection' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Edit' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Generate a new key' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Delete' })).toBeEnabled();
  });
});

describe('Snowflake keys', () => {
  it('generates a pending key and shows its statement; a passing test switches to it', async () => {
    svc.getConnection.mockResolvedValue(snowflakeConnection());
    svc.regenerateKey.mockResolvedValue({
      ...snowflakeConnection({ credentials_status: 'pending_key', pending_public_key_fingerprint: 'SHA256:new=' }),
      public_key: {
        public_key: 'MIIBnew',
        public_key_fingerprint: 'SHA256:new=',
        statement: "ALTER USER CONTROLVAR_SVC SET RSA_PUBLIC_KEY_2='MIIBnew';",
      },
    });
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: 'Generate a new key' }));
    const sql = await screen.findByTestId('warehouse-key-statement-sql');
    expect(sql).toHaveTextContent('RSA_PUBLIC_KEY_2');
    expect(screen.getByTestId('warehouse-key-statement')).toHaveTextContent(
      'The current key keeps working until a test with the new key passes.',
    );
    expect(screen.getByTestId('warehouse-connection-details')).toHaveTextContent('New key waiting');

    svc.testConnection.mockResolvedValue({ ok: true, warehouse_type: 'snowflake', promoted_pending_key: true });
    svc.getConnection.mockResolvedValue(snowflakeConnection({ public_key_fingerprint: 'SHA256:new=' }));
    fireEvent.click(screen.getByRole('button', { name: 'Test connection' }));
    await waitFor(() =>
      expect(screen.getByTestId('warehouse-connection-test-result')).toHaveTextContent('The new key is now in use.'),
    );
    expect(screen.queryByTestId('warehouse-key-statement')).not.toBeInTheDocument();
  });

  describe('a test that fails while the page shows a new key', () => {
    const message = 'The connection changed while it was being tested. Test it again.';
    const changed = new ApiError({ status: 409, detail: { code: 'connection_changed', message } });

    async function testWithKeyShown(failure: Error, reload?: Promise<Connection>) {
      svc.getConnection.mockResolvedValueOnce(snowflakeConnection());
      if (reload) svc.getConnection.mockReturnValueOnce(reload);
      svc.regenerateKey.mockResolvedValue({
        ...snowflakeConnection({ credentials_status: 'pending_key', pending_public_key_fingerprint: 'SHA256:new=' }),
        public_key: { public_key: 'MIIBnew', public_key_fingerprint: 'SHA256:new=', statement: 'ALTER USER …;' },
      });
      svc.testConnection.mockRejectedValue(failure);
      renderPage();
      fireEvent.click(await screen.findByRole('button', { name: 'Generate a new key' }));
      await screen.findByTestId('warehouse-key-statement');
      fireEvent.click(screen.getByRole('button', { name: 'Test connection' }));
    }

    it('shows the connection as it is now if someone else changed it, and Edit starts from it', async () => {
      const now = snowflakeConnection({ name: 'Snow 2', credentials_status: 'pending_key', pending_public_key_fingerprint: 'SHA256:newer=' });
      svc.updateConnection.mockResolvedValue(now);
      await testWithKeyShown(changed, Promise.resolve(now));
      const result = screen.getByTestId('warehouse-connection-test-result');
      await waitFor(() => expect(result).toHaveTextContent(`Test failed: ${message}`));
      expect(result).toHaveFocus();
      expect(screen.getByTestId('warehouse-connection-details')).toHaveTextContent('SHA256:newer=');
      expect(screen.queryByTestId('warehouse-key-statement')).not.toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
      fireEvent.click(screen.getByRole('button', { name: 'Save changes' }));
      await waitFor(() => expect(svc.updateConnection).toHaveBeenCalledTimes(1));
      expect(svc.updateConnection.mock.calls[0][1]).toMatchObject({ name: 'Snow 2' });
    });

    it('does not offer a changed connection for editing when it cannot be loaded again', async () => {
      const gone = Promise.reject(apiError(404, 'not_found', 'Warehouse connection not found.'));
      gone.catch(() => undefined);
      await testWithKeyShown(changed, gone);
      expect(await screen.findByTestId('warehouse-load-error')).toHaveTextContent('Warehouse connection not found.');
      expect(screen.queryByRole('button', { name: 'Edit' })).not.toBeInTheDocument();
    });

    it('keeps the key statement after any other failure', async () => {
      await testWithKeyShown(apiError(502, 'auth_failed', 'The warehouse refused the sign-in.'));
      await waitFor(() =>
        expect(screen.getByTestId('warehouse-connection-test-result')).toHaveTextContent('The warehouse refused the sign-in.'),
      );
      expect(screen.getByTestId('warehouse-key-statement')).toBeInTheDocument();
      expect(svc.getConnection).toHaveBeenCalledTimes(1);
    });
  });
});

describe('edit', () => {
  it('keeps the stored BigQuery key unless a new one is given, and clears a new one after saving', async () => {
    svc.updateConnection.mockImplementation(async (_id, body) => connection({ name: body.name }));
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: 'Edit' }));
    const key = screen.getByTestId('wh-conn-service-account-json');
    expect(key).toHaveValue('');
    expect(key).toHaveAccessibleDescription(expect.stringContaining('Leave empty to keep the stored key.'));
    fireEvent.change(screen.getByLabelText(/^Name/), { target: { value: 'Renamed' } });

    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }));
    await waitFor(() => expect(svc.updateConnection).toHaveBeenCalledTimes(1));
    expect(svc.updateConnection.mock.calls[0][1]).not.toHaveProperty('service_account_json');
    expect(await screen.findByText('Changes saved.')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
    fireEvent.change(screen.getByTestId('wh-conn-service-account-json'), { target: { value: SERVICE_ACCOUNT_JSON } });
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Save changes' }));
    });
    await waitFor(() => expect(svc.updateConnection).toHaveBeenCalledTimes(2));
    expect(svc.updateConnection.mock.calls[1][1]).toMatchObject({ service_account_json: SERVICE_ACCOUNT_JSON });
    await screen.findByTestId('warehouse-connection-details');
    expect(document.body.innerHTML).not.toContain(KEY_SENTINEL);
  });
});

describe('a Databricks connection', () => {
  beforeEach(() => {
    svc.getConnection.mockResolvedValue(databricksConnection());
    svc.listConnectors.mockResolvedValue(connectors({ databricks: true }));
    svc.testConnection.mockResolvedValue({ ok: true, warehouse_type: 'databricks', promoted_pending_key: false });
    svc.updateConnection.mockImplementation(async (_id, body) =>
      databricksConnection({
        name: body.name,
        parameters: {
          workspace_host: (body as { workspace_host: string }).workspace_host,
          warehouse_id: (body as { warehouse_id: string }).warehouse_id,
          client_id: (body as { client_id: string }).client_id,
        },
      }),
    );
  });

  async function edit() {
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: 'Edit' }));
    return screen.getByLabelText(/^Replace the client secret/);
  }

  function saveChanges() {
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }));
  }

  it('shows its workspace host, SQL warehouse ID and client ID, and what a test costs', async () => {
    renderPage();
    const details = await screen.findByTestId('warehouse-connection-details');
    for (const [label, value] of [
      ['Workspace host', DATABRICKS_HOST],
      ['SQL warehouse ID', DATABRICKS_WAREHOUSE_ID],
      ['Client ID', DATABRICKS_CLIENT_ID],
    ]) {
      const term = within(details).getByText(label);
      expect(term.nextElementSibling).toHaveTextContent(value);
    }
    expect(details).not.toHaveTextContent('Most data per query');
    expect(screen.getByRole('button', { name: 'Test connection' })).toHaveAccessibleDescription(DATABRICKS_TEST_COST_NOTE);
  });

  it('keeps Edit and Test disabled while the deployment has not enabled Databricks', async () => {
    svc.getConnection.mockResolvedValue(databricksConnection({ enabled: false }));
    svc.listConnectors.mockResolvedValue(connectors());
    renderPage();
    expect(await screen.findByRole('button', { name: 'Edit' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Test connection' })).toBeDisabled();
  });

  it.each([
    ['workspace host', /^Workspace host/, DATABRICKS_OTHER_HOST],
    ['client ID', /^Client ID/, '9f8e7d6c-5b4a-4c3d-8e2f-1a0b9c8d7e6f'],
  ])('refuses a changed %s without the secret, at the secret, before sending anything', async (_what, label, value) => {
    const secret = await edit();
    expect(secret).toHaveValue('');
    expect(secret).toHaveAccessibleDescription(expect.stringContaining('Leave empty to keep the stored secret.'));
    fireEvent.change(screen.getByLabelText(label), { target: { value } });
    saveChanges();
    expect(secret).toHaveAttribute('aria-invalid', 'true');
    expect(secret).toHaveAccessibleDescription(expect.stringContaining(DATABRICKS_SAVED_TOGETHER));
    expect(secret).toHaveFocus();
    expect(svc.updateConnection).not.toHaveBeenCalled();
  });

  it('sends a changed host together with the new secret, as the API’s update body', async () => {
    const secret = await edit();
    fireEvent.change(screen.getByLabelText(/^Workspace host/), { target: { value: DATABRICKS_OTHER_HOST } });
    fireEvent.change(secret, { target: { value: CLIENT_SECRET_SENTINEL } });
    await act(async () => saveChanges());
    await waitFor(() => expect(svc.updateConnection).toHaveBeenCalledTimes(1));
    const sent = svc.updateConnection.mock.calls[0][1];
    expect(sent).toMatchObject({ workspace_host: DATABRICKS_OTHER_HOST, client_secret: CLIENT_SECRET_SENTINEL });
    expect(shapeErrors('DatabricksConnectionUpdate', sent)).toEqual([]);
    expect(await screen.findByText('Changes saved.')).toBeInTheDocument();
    expect(document.body.innerHTML).not.toContain(CLIENT_SECRET_SENTINEL);
  });

  it('sends a secret alone, with the host and client ID unchanged', async () => {
    const secret = await edit();
    fireEvent.change(secret, { target: { value: CLIENT_SECRET_SENTINEL } });
    await act(async () => saveChanges());
    await waitFor(() => expect(svc.updateConnection).toHaveBeenCalledTimes(1));
    const sent = svc.updateConnection.mock.calls[0][1];
    expect(sent).toEqual({
      warehouse_type: 'databricks',
      name: 'Lakehouse',
      workspace_host: DATABRICKS_HOST,
      warehouse_id: DATABRICKS_WAREHOUSE_ID,
      client_id: DATABRICKS_CLIENT_ID,
      client_secret: CLIENT_SECRET_SENTINEL,
      query_timeout_seconds: 20,
      max_runs_per_day: 20,
    });
    expect(shapeErrors('DatabricksConnectionUpdate', sent)).toEqual([]);
    expect(await screen.findByText('Changes saved.')).toBeInTheDocument();
    expect(document.body.innerHTML).not.toContain(CLIENT_SECRET_SENTINEL);
  });

  it('sends no client_secret when the secret is left empty and the host and client ID are unchanged', async () => {
    await edit();
    fireEvent.change(screen.getByLabelText(/^Name/), { target: { value: 'Renamed' } });
    saveChanges();
    await waitFor(() => expect(svc.updateConnection).toHaveBeenCalledTimes(1));
    const sent = svc.updateConnection.mock.calls[0][1];
    expect(sent).not.toHaveProperty('client_secret');
    expect(sent).not.toHaveProperty('max_bytes_per_query');
    expect(shapeErrors('DatabricksConnectionUpdate', sent)).toEqual([]);
  });

  it('shows the API’s client_secret_required at the secret field', async () => {
    // The API's body, copied from its own test (test_connections_api.py).
    svc.updateConnection.mockRejectedValue(
      apiError(
        422,
        'client_secret_required',
        'Changing the workspace host or client ID needs the new client secret in the same request.',
        'client_secret',
      ),
    );
    const secret = await edit();
    fireEvent.change(screen.getByLabelText(/^Name/), { target: { value: 'Renamed' } });
    saveChanges();
    await waitFor(() => expect(secret).toHaveAttribute('aria-invalid', 'true'));
    expect(secret).toHaveAccessibleDescription(
      expect.stringContaining('Changing the workspace host or client ID needs the new client secret in the same request.'),
    );
    expect(secret).toHaveFocus();
  });
});

describe('delete', () => {
  it('asks first in a dialog that closes on Escape and returns focus to its trigger', async () => {
    renderPage();
    const trigger = await screen.findByRole('button', { name: 'Delete' });
    trigger.focus();
    fireEvent.click(trigger);
    const dialog = screen.getByRole('dialog', { name: 'Delete “Prod analytics”?' });
    expect(dialog).toHaveAttribute('aria-modal', 'true');
    expect(dialog).toHaveAccessibleDescription(expect.stringContaining('sources that use it'));
    expect(within(dialog).getByRole('button', { name: 'Cancel' })).toHaveFocus();
    fireEvent.keyDown(dialog, { key: 'Escape' });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(trigger).toHaveFocus();
    expect(svc.deleteConnection).not.toHaveBeenCalled();
  });

  it('keeps Tab inside the dialog', async () => {
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: 'Delete' }));
    const dialog = screen.getByRole('dialog');
    const confirm = within(dialog).getByRole('button', { name: 'Delete connection' });
    const cancel = within(dialog).getByRole('button', { name: 'Cancel' });
    confirm.focus();
    fireEvent.keyDown(dialog, { key: 'Tab' });
    expect(cancel).toHaveFocus();
    fireEvent.keyDown(dialog, { key: 'Tab', shiftKey: true });
    expect(confirm).toHaveFocus();
  });

  it('deletes on confirmation and goes back to the list', async () => {
    svc.deleteConnection.mockResolvedValue(undefined);
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: 'Delete' }));
    fireEvent.click(screen.getByRole('button', { name: 'Delete connection' }));
    await waitFor(() => expect(mockPush).toHaveBeenCalledWith('/warehouse'));
    expect(svc.deleteConnection).toHaveBeenCalledWith('c-1');
  });

  it('shows a refused delete inside the dialog as an alert', async () => {
    svc.deleteConnection.mockRejectedValue(apiError(403, 'role_required', 'Deleting a warehouse connection requires the ADMIN role; you are DEVELOPER.'));
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: 'Delete' }));
    fireEvent.click(screen.getByRole('button', { name: 'Delete connection' }));
    expect(await within(screen.getByRole('dialog')).findByRole('alert')).toHaveTextContent('requires the ADMIN role');
  });
});

describe('the delete confirm on the shared Dialog (#369)', () => {
  const appRoot = () => document.getElementById(APP_ROOT_ID) as HTMLElement;
  const BODY =
    'The connection and its stored credentials are deleted, and so are the sources that use it. Past analyses keep their results.';

  async function openConfirm() {
    renderPage();
    const trigger = await screen.findByRole('button', { name: 'Delete' });
    trigger.focus();
    fireEvent.click(trigger);
    // By role alone, so that a lost name fails the test that checks it (and
    // the axe scan), not every test that opens the dialog.
    const dialog = screen.getByRole('dialog');
    return { trigger, dialog };
  }

  it('is a modal dialog described exactly by its body, outside the page, which is inert while it is open', async () => {
    const { dialog } = await openConfirm();
    expect(dialog).toBe(screen.getByRole('dialog', { name: 'Delete “Prod analytics”?' }));
    expect(dialog).toHaveAttribute('aria-modal', 'true');
    expect(dialog).toHaveAccessibleDescription(BODY);
    expect(appRoot()).toHaveAttribute('inert');
    expect(appRoot().contains(dialog)).toBe(false);
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(appRoot()).not.toHaveAttribute('inert');
  });

  it('Escape dispatched on document is Cancel: it closes without deleting and focus returns to Delete', async () => {
    const { trigger, dialog } = await openConfirm();
    expect(within(dialog).getByRole('button', { name: 'Cancel' })).toHaveFocus();
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(trigger).toHaveFocus();
    expect(svc.deleteConnection).not.toHaveBeenCalled();
  });

  it('Tab from outside the dialog goes into it', async () => {
    const user = userEvent.setup();
    const { dialog } = await openConfirm();
    (document.activeElement as HTMLElement).blur();
    expect(document.activeElement).toBe(document.body);
    await user.tab();
    expect(within(dialog).getByRole('button', { name: 'Cancel' })).toHaveFocus();
  });

  it('while the delete is in flight, Escape still closes it, as Cancel does, and does not delete again', async () => {
    svc.deleteConnection.mockReturnValue(new Promise<void>(() => undefined));
    const { dialog } = await openConfirm();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete connection' }));
    expect(within(dialog).getByRole('button', { name: 'Working…' })).toBeDisabled();
    expect(within(dialog).getByRole('button', { name: 'Cancel' })).toBeEnabled();
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(svc.deleteConnection).toHaveBeenCalledTimes(1);
  });

  it.each([false, true])('the dialog has no axe violations (refused: %s), and the rule that names it ran on it', async (refused) => {
    if (refused) {
      svc.deleteConnection.mockRejectedValue(apiError(403, 'role_required', 'Deleting a warehouse connection requires the ADMIN role; you are DEVELOPER.'));
    }
    const { dialog } = await openConfirm();
    if (refused) {
      fireEvent.click(within(dialog).getByRole('button', { name: 'Delete connection' }));
      await within(dialog).findByRole('alert');
    }
    expect(document.body).toContainElement(dialog);
    const result = await axe.run(dialog, { rules: { 'color-contrast': { enabled: false } } });
    expect(result.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(', ')}`)).toStrictEqual([]);
    expect(result.passes.map((p) => p.id)).toContain('aria-dialog-name');
  });
});

it('shows an Athena connection’s external ID with a specific copy button', async () => {
  svc.getConnection.mockResolvedValue(
    connection({
      warehouse_type: 'athena',
      parameters: { region: 'eu-west-1', role_arn: 'arn:aws:iam::123456789012:role/X', workgroup: 'wg', database: 'db' },
      external_id: 'exp-0123456789abcdef0123456789abcdef',
    }),
  );
  const writeText = jest.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
  renderPage();
  fireEvent.click(await screen.findByRole('button', { name: 'Copy external ID' }));
  await waitFor(() => expect(screen.getByText('Copied')).toBeInTheDocument());
  expect(writeText).toHaveBeenCalledWith('exp-0123456789abcdef0123456789abcdef');
});
