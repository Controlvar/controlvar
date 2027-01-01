/**
 * A warehouse type or credentials status this dashboard does not know (the API
 * is newer) gets neutral text: a form says why it is not sent, where it used
 * to throw and say nothing, and the value itself is not in that text.
 */
import React from 'react';
import { fireEvent, screen } from '@testing-library/react';
import { renderInAppRoot as render } from '@/tests/helpers/renderInAppRoot';
import { ModulesProvider } from '@/contexts/ModulesContext';
import type { UserMe } from '@/services/api';
import { ConnectionForm } from '@modules/components/warehouse/ConnectionForm';
import ConnectionPage from '@modules/pages/warehouse/connections/[id]';
import WarehousePage from '@modules/pages/warehouse/index';
import NewSourcePage from '@modules/pages/warehouse/sources/new';
import { warehouseService } from '@modules/services/warehouse';
import type { Connection, Connector } from '@modules/services/warehouse';
import { WAREHOUSE_INFO, connection, connectors, user } from './fixtures';

let mockUser: UserMe | null = null;
let mockQuery: Record<string, string> = {};

jest.mock('@/contexts/AuthContext', () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock('next/router', () => ({
  useRouter: () => ({ pathname: '/warehouse', asPath: '/warehouse', query: mockQuery, isReady: true, push: jest.fn(), replace: jest.fn() }),
}));
jest.mock('next/head', () => {
  const MockHead = ({ children }: { children: React.ReactNode }) => <>{children}</>;
  MockHead.displayName = 'MockHead';
  return MockHead;
});
jest.mock('@modules/services/warehouse', () => ({
  ...jest.requireActual('@modules/services/warehouse'),
  warehouseService: {
    listConnectors: jest.fn(),
    listConnections: jest.fn(),
    listSources: jest.fn(),
    getConnection: jest.fn(),
    createSource: jest.fn(),
    updateConnection: jest.fn(),
  },
}));

const svc = warehouseService as jest.Mocked<typeof warehouseService>;
const RAW = 'zz_new_value';
const UNKNOWN_TYPE = "Unknown warehouse type (newer than this dashboard), so this form can't be saved here.";
const UNKNOWN_STATUS = 'Unknown credentials status (newer than this dashboard)';
const newType = connection({ warehouse_type: RAW as Connection['warehouse_type'] });
const newStatus = connection({ credentials_status: RAW as Connection['credentials_status'] });

function renderPage(page: React.ReactElement) {
  return render(<ModulesProvider initial={WAREHOUSE_INFO}>{page}</ModulesProvider>);
}

beforeEach(() => {
  jest.clearAllMocks();
  mockUser = user('ADMIN');
  mockQuery = {};
  svc.listConnectors.mockResolvedValue(connectors({ bigquery: true }));
  svc.listConnections.mockResolvedValue([newStatus]);
  svc.listSources.mockResolvedValue([]);
  svc.getConnection.mockResolvedValue(newStatus);
});

it('a source on a connection of an unknown type: the form says why it is not sent', async () => {
  svc.listConnections.mockResolvedValue([newType]);
  mockQuery = { kind: 'metric' };
  renderPage(<NewSourcePage />);
  fireEvent.change(await screen.findByLabelText(/^Connection/), { target: { value: newType.id } });
  fireEvent.change(screen.getByLabelText(/^Table or view/), { target: { value: 'a.b.c' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save source' }));
  expect(screen.getByText(UNKNOWN_TYPE)).toBeInTheDocument();
  expect(svc.createSource).not.toHaveBeenCalled();
});

it('a connection of an unknown type: the edit form says why it is not saved', () => {
  render(
    <ConnectionForm
      mode="edit"
      connectors={[{ warehouse_type: RAW, name: 'New', enabled: true } as unknown as Connector]}
      connection={newType}
      onSaved={jest.fn()}
      onCancel={jest.fn()}
    />,
  );
  fireEvent.submit(screen.getByTestId('warehouse-connection-form'));
  expect(screen.getByText(UNKNOWN_TYPE)).toBeInTheDocument();
  expect(svc.updateConnection).not.toHaveBeenCalled();
});

it('the connection list: an unknown credentials status', async () => {
  renderPage(<WarehousePage />);
  expect(await screen.findByText(UNKNOWN_STATUS)).toBeInTheDocument();
});

it('the connection page: an unknown credentials status', async () => {
  mockQuery = { id: newStatus.id };
  renderPage(<ConnectionPage />);
  expect(await screen.findByText(UNKNOWN_STATUS)).toBeInTheDocument();
});
