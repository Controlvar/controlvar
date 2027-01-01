/**
 * /warehouse/connections/new: ADMIN only; a disabled connector cannot be
 * chosen; the BigQuery key and the Databricks client secret are sent in the
 * body and kept nowhere after a save.
 */
import React from 'react';
import axe from 'axe-core';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ModulesProvider } from '@/contexts/ModulesContext';
import { ApiError } from '@/services/api';
import type { UserMe } from '@/services/api';
import { shapeErrors } from '@/tests/helpers/openapiShape';
import NewConnectionPage from '@modules/pages/warehouse/connections/new';
import { warehouseService } from '@modules/services/warehouse';
import { DATABRICKS_TEST_COST_NOTE } from '@modules/components/warehouse/common';
import {
  DATABRICKS_AWS_ONLY,
  DATABRICKS_CLIENT_ID_HELP,
  DATABRICKS_CLIENT_SECRET_HELP,
  DATABRICKS_WAREHOUSE_ID_HELP,
  KEY_NOT_SERVICE_ACCOUNT,
  REDSHIFT_DB_USER_HELP,
  ROLE_ARN_HELP,
  SNOWFLAKE_ROLE_REFUSED,
} from '@modules/components/warehouse/validation';
import {
  CLIENT_SECRET_SENTINEL,
  DATABRICKS_CLIENT_ID,
  DATABRICKS_HOST,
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
  useRouter: () => ({ pathname: '/warehouse/connections/new', asPath: '/warehouse/connections/new', query: {}, isReady: true, push: mockPush, replace: jest.fn() }),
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
    listConnectors: jest.fn(),
    createConnection: jest.fn(),
    testUnsavedConnection: jest.fn(),
  },
}));

const svc = warehouseService as jest.Mocked<typeof warehouseService>;

function renderPage() {
  return render(
    <ModulesProvider initial={WAREHOUSE_INFO}>
      <NewConnectionPage />
    </ModulesProvider>,
  );
}

function type(label: RegExp | string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
}

async function fillBigQuery() {
  await screen.findByTestId('warehouse-connection-form');
  type(/^Name/, 'Prod analytics');
  type(/^Billing project/, 'acme-billing');
  type(/^Location/, 'EU');
  type(/^Most data a query may read/, '50');
  fireEvent.change(screen.getByTestId('wh-conn-service-account-json'), { target: { value: SERVICE_ACCOUNT_JSON } });
}

const consoleSpies: jest.SpyInstance[] = [];

beforeEach(() => {
  jest.clearAllMocks();
  mockUser = user('ADMIN');
  svc.listConnectors.mockResolvedValue(connectors({ bigquery: true, snowflake: true }));
  svc.testUnsavedConnection.mockResolvedValue({ ok: true, warehouse_type: 'bigquery', promoted_pending_key: false });
  svc.createConnection.mockResolvedValue({ ...connection(), public_key: null });
  sessionStorage.clear();
  localStorage.clear();
  for (const method of ['log', 'info', 'warn', 'error', 'debug'] as const) {
    consoleSpies.push(jest.spyOn(console, method));
  }
});

afterEach(() => {
  // The key and the client secret never reach the console, whatever happened in the test.
  for (const spy of consoleSpies) {
    expect(JSON.stringify(spy.mock.calls)).not.toContain(KEY_SENTINEL);
    expect(JSON.stringify(spy.mock.calls)).not.toContain(CLIENT_SECRET_SENTINEL);
    spy.mockRestore();
  }
  consoleSpies.length = 0;
});

describe('who may create', () => {
  it.each(['DEVELOPER', 'ANALYST', 'VIEWER'] as const)('shows %s the refusal and no form', async (role) => {
    mockUser = user(role);
    renderPage();
    expect(await screen.findByTestId('warehouse-role-notice')).toHaveTextContent(
      `Creating a warehouse connection requires the ADMIN role; you are ${role}.`,
    );
    expect(screen.queryByTestId('warehouse-connection-form')).not.toBeInTheDocument();
    expect(svc.listConnectors).not.toHaveBeenCalled();
  });
});

describe('connectors that are not available', () => {
  it('shows no form at all when none is enabled', async () => {
    svc.listConnectors.mockResolvedValue(connectors());
    renderPage();
    expect(await screen.findByTestId('warehouse-no-connector')).toBeInTheDocument();
    expect(screen.queryByTestId('warehouse-connection-form')).not.toBeInTheDocument();
    expect(screen.queryByRole('radio')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /save/i })).not.toBeInTheDocument();
  });

  it('with BigQuery and Snowflake enabled: they can be chosen, and Amazon Athena, Amazon Redshift and Databricks cannot be', async () => {
    svc.listConnectors.mockResolvedValue(connectors({ snowflake: true, bigquery: true }));
    renderPage();
    const bigquery = await screen.findByRole('radio', { name: 'BigQuery' });
    expect(bigquery).toBeEnabled();
    expect(bigquery).toBeChecked();
    expect(screen.getByTestId('wh-conn-service-account-json')).toBeInTheDocument();
    const athena = screen.getByRole('radio', { name: 'Amazon Athena' });
    expect(athena).toBeDisabled();
    expect(athena).toHaveAccessibleDescription('Not yet available');
    const redshift = screen.getByRole('radio', { name: 'Amazon Redshift' });
    expect(redshift).toBeDisabled();
    expect(redshift).toHaveAccessibleDescription('Not yet available');
    const databricks = screen.getByRole('radio', { name: 'Databricks' });
    expect(databricks).toBeDisabled();
    expect(databricks).toHaveAccessibleDescription('Not yet available');
    const snowflake = screen.getByRole('radio', { name: 'Snowflake' });
    expect(snowflake).toBeEnabled();
    fireEvent.click(snowflake);
    expect(snowflake).toBeChecked();
    expect(screen.getByLabelText(/^Account/)).toBeInTheDocument();
    expect(screen.queryByTestId('wh-conn-service-account-json')).not.toBeInTheDocument();
  });

  it('lists a disabled connector as not yet available and does not let it be chosen', async () => {
    renderPage();
    const athena = await screen.findByRole('radio', { name: 'Amazon Athena' });
    expect(athena).toBeDisabled();
    expect(athena).toHaveAccessibleDescription('Not yet available');
    expect(screen.getByRole('radio', { name: 'BigQuery' })).toBeEnabled();
    await userEvent.setup().click(athena);
    expect(athena).not.toBeChecked();
    expect(screen.getByRole('radio', { name: 'BigQuery' })).toBeChecked();
  });

  it('refuses to send a type the deployment has not enabled, even if one is selected', async () => {
    // Only Athena is disabled; force its radio on (as a stale page might).
    renderPage();
    const athena = (await screen.findByRole('radio', { name: 'Amazon Athena' })) as HTMLInputElement;
    athena.disabled = false;
    fireEvent.click(athena);
    expect(athena).toBeChecked();
    // Save is disabled for a type that is not enabled ...
    expect(screen.getByRole('button', { name: 'Save connection' })).toBeDisabled();
    // ... and a submit that gets through anyway (Enter in a field) sends nothing.
    fireEvent.submit(screen.getByTestId('warehouse-connection-form'));
    expect(await screen.findByRole('alert')).toHaveTextContent("Amazon Athena isn't available on this deployment yet.");
    expect(svc.createConnection).not.toHaveBeenCalled();
    expect(svc.testUnsavedConnection).not.toHaveBeenCalled();
  });
});

describe('BigQuery (with the connector enabled)', () => {
  it('saves only after a test has passed with exactly these values', async () => {
    renderPage();
    await fillBigQuery();
    const save = screen.getByRole('button', { name: 'Save connection' });
    fireEvent.click(save);
    expect(await screen.findByRole('alert')).toHaveTextContent('Test the connection first');
    expect(svc.createConnection).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Test connection' }));
    const result = screen.getByTestId('wh-conn-test-result');
    await waitFor(() => expect(result).toHaveTextContent('Passed.'));
    expect(result).toHaveAttribute('aria-live', 'polite');
    expect(result).toHaveFocus();

    // An edit after the test makes it out of date; Save is refused again.
    type(/^Location/, 'US');
    expect(result).toHaveTextContent('Out of date: test again.');
    fireEvent.click(save);
    expect(await screen.findByRole('alert')).toHaveTextContent('Test the connection first');
    expect(svc.createConnection).not.toHaveBeenCalled();
  });

  it('sends the key in the body, then keeps it nowhere: not in the page, the field, storage or the console', async () => {
    renderPage();
    await fillBigQuery();
    fireEvent.click(screen.getByRole('button', { name: 'Test connection' }));
    await waitFor(() => expect(screen.getByTestId('wh-conn-test-result')).toHaveTextContent('Passed.'));
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Save connection' }));
    });
    await waitFor(() => expect(mockPush).toHaveBeenCalledWith('/warehouse/connections/c-1'));

    const sent = svc.createConnection.mock.calls[0][0];
    expect(sent).toMatchObject({
      warehouse_type: 'bigquery',
      name: 'Prod analytics',
      billing_project: 'acme-billing',
      location: 'EU',
      max_bytes_per_query: 50_000_000_000,
      query_timeout_seconds: 300,
      max_runs_per_day: 20,
      service_account_json: SERVICE_ACCOUNT_JSON,
    });
    expect(svc.testUnsavedConnection.mock.calls[0][0]).toMatchObject({ service_account_json: SERVICE_ACCOUNT_JSON });

    // After the save: the textarea is empty and the key is nowhere in the DOM.
    expect(screen.getByTestId('wh-conn-service-account-json')).toHaveValue('');
    expect(document.body.innerHTML).not.toContain(KEY_SENTINEL);
    for (const el of Array.from(document.querySelectorAll('input, textarea'))) {
      expect((el as HTMLInputElement).value).not.toContain(KEY_SENTINEL);
    }
    expect(JSON.stringify({ ...sessionStorage })).not.toContain(KEY_SENTINEL);
    expect(JSON.stringify({ ...localStorage })).not.toContain(KEY_SENTINEL);
    expect(window.location.href).not.toContain(KEY_SENTINEL);
  });

  it('shows the API refusal next to the field it names, without the key', async () => {
    svc.createConnection.mockRejectedValue(
      apiError(422, 'invalid_billing_project', 'Use the billing project’s ID.', 'billing_project'),
    );
    renderPage();
    await fillBigQuery();
    fireEvent.click(screen.getByRole('button', { name: 'Test connection' }));
    await waitFor(() => expect(screen.getByTestId('wh-conn-test-result')).toHaveTextContent('Passed.'));
    fireEvent.click(screen.getByRole('button', { name: 'Save connection' }));
    const field = screen.getByLabelText(/^Billing project/);
    await waitFor(() => expect(field).toHaveAttribute('aria-invalid', 'true'));
    expect(field).toHaveAccessibleDescription(expect.stringContaining('Use the billing project’s ID.'));
    expect(field).toHaveFocus();
  });

  it('refuses a user credential before sending anything', async () => {
    renderPage();
    await fillBigQuery();
    fireEvent.change(screen.getByTestId('wh-conn-service-account-json'), {
      target: { value: JSON.stringify({ type: 'authorized_user', client_id: 'x' }) },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Test connection' }));
    const box = screen.getByTestId('wh-conn-service-account-json');
    expect(box).toHaveAttribute('aria-invalid', 'true');
    expect(box).toHaveAccessibleDescription(expect.stringContaining(KEY_NOT_SERVICE_ACCOUNT));
    expect(box).toHaveAttribute('autocomplete', 'off');
    expect(box).toHaveAttribute('spellcheck', 'false');
    expect(svc.testUnsavedConnection).not.toHaveBeenCalled();
  });

  it('reports a failed test with the API’s coded message', async () => {
    svc.testUnsavedConnection.mockRejectedValue(
      apiError(502, 'auth_failed', 'BigQuery did not accept the connection’s credentials.'),
    );
    renderPage();
    await fillBigQuery();
    fireEvent.click(screen.getByRole('button', { name: 'Test connection' }));
    await waitFor(() =>
      expect(screen.getByTestId('wh-conn-test-result')).toHaveTextContent(
        'Failed. Test failed: BigQuery did not accept the connection’s credentials.',
      ),
    );
  });

  it('reads the key from a chosen file, keyboard-operable alternative to pasting', async () => {
    renderPage();
    await fillBigQuery();
    fireEvent.change(screen.getByTestId('wh-conn-service-account-json'), { target: { value: '' } });
    const file = new File([SERVICE_ACCOUNT_JSON], 'key.json', { type: 'application/json' });
    await act(async () => {
      fireEvent.change(screen.getByLabelText('Or choose the key file'), { target: { files: [file] } });
    });
    await waitFor(() => expect(screen.getByTestId('wh-conn-service-account-json')).toHaveValue(SERVICE_ACCOUNT_JSON));
  });
});

describe('Snowflake (with the connector enabled)', () => {
  it('refuses an administrative role before sending anything', async () => {
    renderPage();
    fireEvent.click(await screen.findByRole('radio', { name: 'Snowflake' }));
    type(/^Name/, 'SF');
    type(/^Account/, 'MYORG-MYACCOUNT');
    type(/^User/, 'CONTROLVAR_SVC');
    type(/^Role/, 'ACCOUNTADMIN');
    type(/^Warehouse/, 'ANALYTICS_XS');
    fireEvent.click(screen.getByRole('button', { name: 'Save connection' }));
    const role = screen.getByLabelText(/^Role/);
    expect(role).toHaveAttribute('aria-invalid', 'true');
    expect(role).toHaveAccessibleDescription(expect.stringContaining(SNOWFLAKE_ROLE_REFUSED));
    expect(role).toHaveFocus();
    expect(svc.createConnection).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: 'Test connection' })).not.toBeInTheDocument();
  });

  it('saves without a password and shows the statement that registers the generated key', async () => {
    svc.createConnection.mockResolvedValue({
      ...snowflakeConnection(),
      public_key: {
        public_key: 'MIIBIjANBgkq',
        public_key_fingerprint: 'SHA256:abc123=',
        statement: "ALTER USER CONTROLVAR_SVC SET RSA_PUBLIC_KEY='MIIBIjANBgkq';",
      },
    });
    renderPage();
    fireEvent.click(await screen.findByRole('radio', { name: 'Snowflake' }));
    expect(screen.queryByLabelText(/password/i)).not.toBeInTheDocument();
    type(/^Name/, 'Snowflake prod');
    type(/^Account/, 'MYORG-MYACCOUNT');
    type(/^User/, 'CONTROLVAR_SVC');
    type(/^Role/, 'CONTROLVAR_READER');
    type(/^Warehouse/, 'ANALYTICS_XS');
    fireEvent.click(screen.getByRole('button', { name: 'Save connection' }));
    const sql = await screen.findByTestId('warehouse-key-statement-sql');
    expect(sql).toHaveTextContent("ALTER USER CONTROLVAR_SVC SET RSA_PUBLIC_KEY='MIIBIjANBgkq';");
    expect(sql).toHaveAttribute('tabindex', '0');
    expect(sql).toHaveAccessibleName('Snowflake statement');
    expect(screen.getByRole('button', { name: 'Copy Snowflake statement' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /Go to the connection/ })).toHaveAttribute('href', '/warehouse/connections/c-sf');
    expect(mockPush).not.toHaveBeenCalled();
    expect(svc.createConnection.mock.calls[0][0]).toEqual({
      warehouse_type: 'snowflake',
      name: 'Snowflake prod',
      account: 'MYORG-MYACCOUNT',
      user: 'CONTROLVAR_SVC',
      role: 'CONTROLVAR_READER',
      warehouse: 'ANALYTICS_XS',
      query_timeout_seconds: 300,
      max_runs_per_day: 20,
    });
  });
});

describe('Amazon Athena (with the connector enabled)', () => {
  it('is saved first and tested afterwards: its external ID is generated on save', async () => {
    svc.listConnectors.mockResolvedValue(connectors({ athena: true }));
    renderPage();
    expect(await screen.findByRole('radio', { name: 'Amazon Athena' })).toBeChecked();
    expect(screen.queryByRole('button', { name: 'Test connection' })).not.toBeInTheDocument();
    expect(screen.getByText(/Saving generates the external ID/)).toBeInTheDocument();
    expect(screen.queryByLabelText(/output|results location/i)).not.toBeInTheDocument();
    expect(screen.queryByLabelText(/external id/i)).not.toBeInTheDocument();
  });
});

const REDSHIFT_ROLE = 'arn:aws:iam::123456789012:role/controlvar-warehouse/controlvar-reader';

async function chooseRedshift() {
  svc.listConnectors.mockResolvedValue(connectors({ redshift: true }));
  renderPage();
  expect(await screen.findByRole('radio', { name: 'Amazon Redshift' })).toBeChecked();
  type(/^Name/, 'Redshift prod');
  type(/^Region/, 'eu-west-1');
  type(/^Role ARN/, REDSHIFT_ROLE);
  // Serverless is the default shape, so "Database" is the only field that starts so.
  type(/^Database/, 'dev');
}

function save() {
  fireEvent.click(screen.getByRole('button', { name: 'Save connection' }));
}

describe('Amazon Redshift (with the connector enabled)', () => {
  it('has a time limit and no byte limit, and is saved first and tested afterwards', async () => {
    await chooseRedshift();
    expect(screen.queryByLabelText(/^Most data a query may read/)).not.toBeInTheDocument();
    expect(screen.getByLabelText(/^Query time limit/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Test connection' })).not.toBeInTheDocument();
    expect(screen.getByText(/Saving generates the external ID your role's trust policy must require/)).toBeInTheDocument();
    expect(screen.queryByLabelText(/password|secret|external id|endpoint/i)).not.toBeInTheDocument();
    expect(screen.getByLabelText(/^Role ARN/)).toHaveAccessibleDescription(
      'The role Controlvar assumes in your account, under the IAM path /controlvar-warehouse/. Its trust policy must require the external ID generated when you save.',
    );
  });

  it('sends a Serverless body with the workgroup only', async () => {
    svc.createConnection.mockResolvedValue({ ...connection({ warehouse_type: 'redshift' }), public_key: null });
    await chooseRedshift();
    expect(screen.getByRole('radio', { name: 'Serverless workgroup' })).toBeChecked();
    expect(screen.queryByLabelText(/^Cluster identifier/)).not.toBeInTheDocument();
    expect(screen.queryByLabelText(/^Database user/)).not.toBeInTheDocument();
    type(/^Workgroup/, 'analytics');
    save();
    await waitFor(() => expect(svc.createConnection).toHaveBeenCalledTimes(1));
    expect(svc.createConnection.mock.calls[0][0]).toEqual({
      warehouse_type: 'redshift',
      name: 'Redshift prod',
      region: 'eu-west-1',
      role_arn: REDSHIFT_ROLE,
      workgroup_name: 'analytics',
      database: 'dev',
      query_timeout_seconds: 300,
      max_runs_per_day: 20,
    });
  });

  it('the radios clear the other shape, so a body never carries both', async () => {
    svc.createConnection.mockResolvedValue({ ...connection({ warehouse_type: 'redshift' }), public_key: null });
    await chooseRedshift();
    type(/^Workgroup/, 'analytics');
    fireEvent.click(screen.getByRole('radio', { name: 'Provisioned cluster' }));
    expect(screen.queryByLabelText(/^Workgroup/)).not.toBeInTheDocument();
    type(/^Cluster identifier/, 'prod-cluster-1');
    type(/^Database user/, 'controlvar_reader');
    save();
    await waitFor(() => expect(svc.createConnection).toHaveBeenCalledTimes(1));
    const provisioned = svc.createConnection.mock.calls[0][0];
    expect(provisioned).toEqual({
      warehouse_type: 'redshift',
      name: 'Redshift prod',
      region: 'eu-west-1',
      role_arn: REDSHIFT_ROLE,
      cluster_identifier: 'prod-cluster-1',
      db_user: 'controlvar_reader',
      database: 'dev',
      query_timeout_seconds: 300,
      max_runs_per_day: 20,
    });

    // Back to Serverless: the workgroup typed before is gone, and so are the cluster's fields.
    fireEvent.click(screen.getByRole('radio', { name: 'Serverless workgroup' }));
    expect(screen.getByLabelText(/^Workgroup/)).toHaveValue('');
    fireEvent.click(screen.getByRole('radio', { name: 'Provisioned cluster' }));
    expect(screen.getByLabelText(/^Cluster identifier/)).toHaveValue('');
    expect(screen.getByLabelText(/^Database user/)).toHaveValue('');
    fireEvent.click(screen.getByRole('radio', { name: 'Serverless workgroup' }));
    type(/^Workgroup/, 'other-wg');
    save();
    await waitFor(() => expect(svc.createConnection).toHaveBeenCalledTimes(2));
    const serverless = svc.createConnection.mock.calls[1][0];
    expect(serverless).toMatchObject({ workgroup_name: 'other-wg' });
    expect(serverless).not.toHaveProperty('cluster_identifier');
    expect(serverless).not.toHaveProperty('db_user');
    expect(serverless).not.toHaveProperty('max_bytes_per_query');
  });

  it('refuses a role outside /controlvar-warehouse/ and a bad database user before sending anything', async () => {
    await chooseRedshift();
    type(/^Role ARN/, 'arn:aws:iam::123456789012:role/controlvar-reader');
    fireEvent.click(screen.getByRole('radio', { name: 'Provisioned cluster' }));
    type(/^Cluster identifier/, 'prod-cluster-1');
    type(/^Database user/, 'Reader');
    save();
    const role = screen.getByLabelText(/^Role ARN/);
    expect(role).toHaveAttribute('aria-invalid', 'true');
    expect(role).toHaveAccessibleDescription(expect.stringContaining(ROLE_ARN_HELP));
    expect(role).toHaveFocus();
    expect(screen.getByLabelText(/^Database user/)).toHaveAccessibleDescription(expect.stringContaining(REDSHIFT_DB_USER_HELP));
    expect(svc.createConnection).not.toHaveBeenCalled();
  });

  it('puts the shape radios in a fieldset with a legend', async () => {
    await chooseRedshift();
    const group = screen.getByRole('group', { name: 'Redshift deployment' });
    expect(group).toContainElement(screen.getByRole('radio', { name: 'Serverless workgroup' }));
    expect(group).toContainElement(screen.getByRole('radio', { name: 'Provisioned cluster' }));
  });
});

describe('Databricks with the connector not enabled', () => {
  it('is listed as not yet available and cannot be chosen', async () => {
    renderPage();
    const databricks = await screen.findByRole('radio', { name: 'Databricks' });
    expect(databricks).toBeDisabled();
    expect(databricks).toHaveAccessibleDescription('Not yet available');
    await userEvent.setup().click(databricks);
    expect(databricks).not.toBeChecked();
    expect(screen.getByRole('radio', { name: 'BigQuery' })).toBeChecked();
    expect(screen.queryByLabelText(/^Workspace host/)).not.toBeInTheDocument();
  });

  it('sends nothing for a Databricks radio forced on, even with valid values: no test and no save', async () => {
    renderPage();
    const databricks = (await screen.findByRole('radio', { name: 'Databricks' })) as HTMLInputElement;
    databricks.disabled = false;
    fireEvent.click(databricks);
    expect(databricks).toBeChecked();
    fillDatabricks();
    expect(screen.getByRole('button', { name: 'Save connection' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'Test connection' }));
    expect(await screen.findByRole('alert')).toHaveTextContent("Databricks isn't available on this deployment yet.");
    fireEvent.submit(screen.getByTestId('warehouse-connection-form'));
    expect(screen.getByRole('alert')).toHaveTextContent("Databricks isn't available on this deployment yet.");
    expect(svc.testUnsavedConnection).not.toHaveBeenCalled();
    expect(svc.createConnection).not.toHaveBeenCalled();
  });
});

async function chooseDatabricks() {
  svc.listConnectors.mockResolvedValue(connectors({ databricks: true }));
  svc.testUnsavedConnection.mockResolvedValue({ ok: true, warehouse_type: 'databricks', promoted_pending_key: false });
  svc.createConnection.mockResolvedValue({ ...databricksConnection(), public_key: null });
  const view = renderPage();
  expect(await screen.findByRole('radio', { name: 'Databricks' })).toBeChecked();
  return view;
}

function fillDatabricks() {
  type(/^Name/, 'Lakehouse');
  type(/^Workspace host/, DATABRICKS_HOST);
  type(/^SQL warehouse ID/, DATABRICKS_WAREHOUSE_ID);
  type(/^Client ID/, DATABRICKS_CLIENT_ID);
  type(/^Client secret/, CLIENT_SECRET_SENTINEL);
}

async function testDatabricks() {
  fireEvent.click(screen.getByRole('button', { name: 'Test connection' }));
  await waitFor(() => expect(screen.getByTestId('wh-conn-test-result')).toHaveTextContent('Passed.'));
}

/** The 422 the API answers for a personal access token given as the secret (list-shaped, as FastAPI sends it). */
const PERSONAL_ACCESS_TOKEN_MESSAGE =
  'client_secret is a personal access token. Enter the OAuth secret of the service principal the connection signs in as.';

describe('Databricks (with the connector enabled)', () => {
  it('asks for the host, the SQL warehouse, the client ID and a write-only secret, and has no byte limit', async () => {
    await chooseDatabricks();
    expect(screen.getByLabelText(/^Workspace host/)).toHaveAccessibleDescription(
      'The Server hostname on the SQL warehouse’s Connection details tab. Only workspaces hosted on AWS can be connected: the host ends in .cloud.databricks.com.',
    );
    expect(screen.getByLabelText(/^SQL warehouse ID/)).toBeInTheDocument();
    expect(screen.getByLabelText(/^Client ID/)).toBeInTheDocument();
    const secret = screen.getByLabelText(/^Client secret/);
    expect(secret).toHaveAttribute('type', 'password');
    expect(secret).toHaveAttribute('autocomplete', 'new-password');
    expect(secret).toHaveAttribute('spellcheck', 'false');
    expect(secret).toHaveAccessibleDescription(expect.stringContaining('It is stored encrypted and never shown again.'));
    expect(screen.queryByLabelText(/^Most data a query may read/)).not.toBeInTheDocument();
    expect(screen.queryByLabelText(/password|token|external id/i)).not.toBeInTheDocument();
  });

  it('starts at a 20-second limit and says each statement must finish within it, on a serverless or running warehouse', async () => {
    await chooseDatabricks();
    const limit = screen.getByLabelText(/^Query time limit/);
    expect(limit).toHaveValue('20');
    expect(limit).toHaveAccessibleDescription(expect.stringContaining('each statement must finish within 20 seconds'));
    expect(limit).toHaveAccessibleDescription(expect.stringContaining('use a serverless or already-running SQL warehouse'));
    expect(limit).toHaveAccessibleDescription(expect.stringContaining('Controlvar asks Databricks to cancel'));
    // Never "the warehouse stops" a query, and never the other types' 300.
    expect(limit).not.toHaveAccessibleDescription(expect.stringMatching(/warehouse stops/i));
    expect(document.body.textContent).not.toContain('300');
  });

  it('keeps a type’s default time limit with the type, and a typed one as typed', async () => {
    svc.listConnectors.mockResolvedValue(connectors({ bigquery: true, databricks: true }));
    renderPage();
    expect(await screen.findByRole('radio', { name: 'BigQuery' })).toBeChecked();
    expect(screen.getByLabelText(/^Query time limit/)).toHaveValue('300');
    fireEvent.click(screen.getByRole('radio', { name: 'Databricks' }));
    expect(screen.getByLabelText(/^Query time limit/)).toHaveValue('20');
    fireEvent.click(screen.getByRole('radio', { name: 'BigQuery' }));
    expect(screen.getByLabelText(/^Query time limit/)).toHaveValue('300');
    type(/^Query time limit/, '600');
    fireEvent.click(screen.getByRole('radio', { name: 'Databricks' }));
    expect(screen.getByLabelText(/^Query time limit/)).toHaveValue('600');
  });

  it('refuses a time limit above 20 seconds before sending anything, and sends 20', async () => {
    await chooseDatabricks();
    fillDatabricks();
    type(/^Query time limit/, '21');
    fireEvent.click(screen.getByRole('button', { name: 'Test connection' }));
    const limit = screen.getByLabelText(/^Query time limit/);
    expect(limit).toHaveAttribute('aria-invalid', 'true');
    expect(limit).toHaveAccessibleDescription(expect.stringContaining('Query time limit must be between 10 and 20.'));
    expect(limit).toHaveFocus();
    expect(svc.testUnsavedConnection).not.toHaveBeenCalled();

    type(/^Query time limit/, '20');
    await testDatabricks();
    expect(svc.testUnsavedConnection.mock.calls[0][0]).toMatchObject({ query_timeout_seconds: 20 });
  });

  it('saves only after a test has passed with exactly these values', async () => {
    await chooseDatabricks();
    fillDatabricks();
    expect(screen.getByRole('button', { name: 'Test connection' })).toHaveAccessibleDescription(DATABRICKS_TEST_COST_NOTE);
    expect(screen.getByText('A Databricks connection is saved once a test has passed with exactly these values.')).toBeInTheDocument();
    const save = screen.getByRole('button', { name: 'Save connection' });
    fireEvent.click(save);
    expect(await screen.findByRole('alert')).toHaveTextContent('Test the connection first');
    expect(svc.createConnection).not.toHaveBeenCalled();

    await testDatabricks();
    expect(screen.getByTestId('wh-conn-test-result')).toHaveTextContent(
      'signed in to Databricks and ran a query that reads no table.',
    );
    // An edit after the test makes it out of date; Save is refused again.
    type(/^SQL warehouse ID/, 'ffffffffffffffff');
    expect(screen.getByTestId('wh-conn-test-result')).toHaveTextContent('Out of date: test again.');
    fireEvent.click(save);
    expect(await screen.findByRole('alert')).toHaveTextContent('Test the connection first');
    expect(svc.createConnection).not.toHaveBeenCalled();
  });

  it('sends the API’s own test and create bodies, then keeps the secret nowhere', async () => {
    await chooseDatabricks();
    fillDatabricks();
    await testDatabricks();
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Save connection' }));
    });
    await waitFor(() => expect(mockPush).toHaveBeenCalledWith('/warehouse/connections/c-dbx'));

    const expected = {
      warehouse_type: 'databricks',
      name: 'Lakehouse',
      workspace_host: DATABRICKS_HOST,
      warehouse_id: DATABRICKS_WAREHOUSE_ID,
      client_id: DATABRICKS_CLIENT_ID,
      client_secret: CLIENT_SECRET_SENTINEL,
      query_timeout_seconds: 20,
      max_runs_per_day: 20,
    };
    const tested = svc.testUnsavedConnection.mock.calls[0][0];
    const created = svc.createConnection.mock.calls[0][0];
    // Each is exactly what the API's schema takes (the committed OpenAPI snapshot) ...
    expect(shapeErrors('DatabricksConnectionTest', tested)).toEqual([]);
    expect(shapeErrors('DatabricksConnectionCreate', created)).toEqual([]);
    // ... and carries exactly what was typed.
    expect(tested).toEqual(expected);
    expect(created).toEqual(expected);

    // After the save: the field is empty and the secret is nowhere in the page, storage or the URL.
    expect(screen.getByLabelText(/^Client secret/)).toHaveValue('');
    expect(document.body.innerHTML).not.toContain(CLIENT_SECRET_SENTINEL);
    for (const el of Array.from(document.querySelectorAll('input, textarea'))) {
      expect((el as HTMLInputElement).value).not.toContain(CLIENT_SECRET_SENTINEL);
    }
    expect(JSON.stringify({ ...sessionStorage })).not.toContain(CLIENT_SECRET_SENTINEL);
    expect(JSON.stringify({ ...localStorage })).not.toContain(CLIENT_SECRET_SENTINEL);
    expect(window.location.href).not.toContain(CLIENT_SECRET_SENTINEL);
  });

  it('names each field’s mistake next to it, without repeating the value, and sends nothing', async () => {
    await chooseDatabricks();
    type(/^Name/, 'Lakehouse');
    const azure = 'adb-1234567890123456.7.azuredatabricks.net';
    type(/^Workspace host/, azure);
    type(/^SQL warehouse ID/, DATABRICKS_WAREHOUSE_ID.toUpperCase());
    type(/^Client ID/, `{${DATABRICKS_CLIENT_ID}}`);
    type(/^Client secret/, 'too-short');
    fireEvent.click(screen.getByRole('button', { name: 'Test connection' }));
    const host = screen.getByLabelText(/^Workspace host/);
    expect(host).toHaveAttribute('aria-invalid', 'true');
    expect(host).toHaveAccessibleDescription(expect.stringContaining(DATABRICKS_AWS_ONLY));
    expect(host).toHaveFocus();
    expect(screen.getByLabelText(/^SQL warehouse ID/)).toHaveAccessibleDescription(
      expect.stringContaining(DATABRICKS_WAREHOUSE_ID_HELP),
    );
    expect(screen.getByLabelText(/^Client ID/)).toHaveAccessibleDescription(expect.stringContaining(DATABRICKS_CLIENT_ID_HELP));
    expect(screen.getByLabelText(/^Client secret/)).toHaveAccessibleDescription(
      expect.stringContaining(DATABRICKS_CLIENT_SECRET_HELP),
    );
    for (const value of [azure, DATABRICKS_WAREHOUSE_ID.toUpperCase(), DATABRICKS_CLIENT_ID, 'too-short']) {
      for (const el of Array.from(document.querySelectorAll('[id$="-error"], [role="alert"]'))) {
        expect(el.textContent).not.toContain(value);
      }
    }
    expect(svc.testUnsavedConnection).not.toHaveBeenCalled();
    expect(svc.createConnection).not.toHaveBeenCalled();
  });

  it('shows the API’s refusal of a personal access token as the API sends it, without the secret', async () => {
    await chooseDatabricks();
    // Copied from the API's own test (test_connections_api.py): the refusal names the
    // Databricks member and the field, with the schema's fixed message.
    svc.createConnection.mockRejectedValue(
      new ApiError({
        status: 422,
        detail: [
          {
            type: 'literal_error',
            loc: ['body', 'SnowflakeConnectionCreate', 'warehouse_type'],
            msg: "Input should be 'snowflake'",
          },
          {
            type: 'personal_access_token',
            loc: ['body', 'DatabricksConnectionCreate', 'client_secret'],
            msg: PERSONAL_ACCESS_TOKEN_MESSAGE,
          },
        ],
      }),
    );
    fillDatabricks();
    await testDatabricks();
    fireEvent.click(screen.getByRole('button', { name: 'Save connection' }));
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(PERSONAL_ACCESS_TOKEN_MESSAGE);
    expect(alert.textContent).not.toContain(CLIENT_SECRET_SENTINEL);
  });
});

/** axe-core over the rendered form; colour contrast is not computed in jsdom. */
async function axeViolations(container: HTMLElement): Promise<string[]> {
  const result = await axe.run(container, { rules: { 'color-contrast': { enabled: false } } });
  return result.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(' ')).join(', ')}`);
}

describe('accessibility of the form', () => {
  it('with Amazon Athena, Amazon Redshift and Databricks not enabled, has no axe violations', async () => {
    const { container } = renderPage();
    await screen.findByTestId('warehouse-connection-form');
    for (const name of ['Amazon Athena', 'Amazon Redshift', 'Databricks']) {
      expect(screen.getByRole('radio', { name })).toHaveAccessibleDescription('Not yet available');
    }
    expect(await axeViolations(container)).toEqual([]);
  });

  it.each(['Serverless workgroup', 'Provisioned cluster'])(
    'the Amazon Redshift form (%s) has no axe violations',
    async (shape) => {
      svc.listConnectors.mockResolvedValue(connectors({ redshift: true }));
      const { container } = renderPage();
      await screen.findByTestId('warehouse-connection-form');
      fireEvent.click(screen.getByRole('radio', { name: shape }));
      expect(screen.getByRole('group', { name: 'Redshift deployment' })).toBeInTheDocument();
      expect(await axeViolations(container)).toEqual([]);
    },
  );

  it('the Databricks form has no axe violations', async () => {
    const { container } = await chooseDatabricks();
    fillDatabricks();
    expect(screen.getByLabelText(/^Client secret/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Test connection' })).toBeInTheDocument();
    expect(await axeViolations(container)).toEqual([]);
  });

  it('labels every field and ties help text to it', async () => {
    renderPage();
    await screen.findByTestId('warehouse-connection-form');
    for (const el of Array.from(document.querySelectorAll('input:not([type=radio]), textarea, select'))) {
      expect(el).toHaveAccessibleName();
    }
    expect(screen.getByLabelText(/^Billing project/)).toHaveAccessibleDescription('Query jobs run and are billed in this project.');
    expect(screen.getByRole('group', { name: 'Warehouse' })).toBeInTheDocument();
    expect(screen.getByRole('group', { name: 'Limits' })).toBeInTheDocument();
  });

  it('moves focus to the first field in error on submit', async () => {
    renderPage();
    await screen.findByTestId('warehouse-connection-form');
    fireEvent.click(screen.getByRole('button', { name: 'Save connection' }));
    expect(screen.getByLabelText(/^Name/)).toHaveFocus();
    expect(screen.getByLabelText(/^Name/)).toHaveAccessibleDescription(expect.stringContaining('Name is required.'));
  });
});
