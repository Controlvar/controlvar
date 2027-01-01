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
import { SourceForm } from '@modules/components/warehouse/SourceForm';
import ConnectionPage from '@modules/pages/warehouse/connections/[id]';
import WarehousePage from '@modules/pages/warehouse/index';
import SourcePage from '@modules/pages/warehouse/sources/[id]';
import NewSourcePage from '@modules/pages/warehouse/sources/new';
import { warehouseService } from '@modules/services/warehouse';
import type { Connection, Connector, Source } from '@modules/services/warehouse';
import { WAREHOUSE_INFO, connection, connectors, metricSource, user } from './fixtures';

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
    getSource: jest.fn(),
    updateSource: jest.fn(),
    createSource: jest.fn(),
    updateConnection: jest.fn(),
  },
}));

const svc = warehouseService as jest.Mocked<typeof warehouseService>;
const RAW = 'zz_new_value';
const UNKNOWN_TYPE = "Unknown warehouse type (newer than this dashboard), so this form can't be saved here.";
const UNKNOWN_STATUS = 'Unknown credentials status (newer than this dashboard)';
const newType = connection({ warehouse_type: RAW as Connection['warehouse_type'] });
const newMetricType = metricSource({
  metric_type: RAW as Source['metric_type'],
  columns: {
    unit_id: { name: 'user_id', type: 'STRING' },
    event_at: { name: 'purchased_at', type: 'TIMESTAMP' },
    value: { name: 'amount', type: 'FLOAT64' },
  },
  cap_value: 500,
});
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

it('the metric source list: an unknown metric type is not "Proportion"', async () => {
  mockQuery = { tab: 'metric' };
  svc.listSources.mockResolvedValue([newMetricType]);
  renderPage(<WarehousePage />);
  const table = await screen.findByTestId('warehouse-metric-table');
  expect(table).toHaveTextContent('Unknown metric type (newer than this dashboard)');
  expect(table).not.toHaveTextContent('Proportion');
});

it('the source page: an unknown metric type is not "Proportion"', async () => {
  mockQuery = { id: newMetricType.id };
  svc.getSource.mockResolvedValue(newMetricType);
  renderPage(<SourcePage />);
  const details = await screen.findByTestId('warehouse-source-details');
  expect(details).toHaveTextContent('Unknown metric type (newer than this dashboard)');
  expect(details).not.toHaveTextContent('Proportion');
});

it.each([null, 'Proportion', 'Mean'])(
  'a source of an unknown metric type: an edit is not sent, so its settings are not replaced (picked: %s)',
  (picked) => {
  render(
    <SourceForm
      mode="edit"
      kind="metric"
      connections={[connection()]}
      source={{ ...newMetricType, connection_id: connection().id }}
      onSaved={jest.fn()}
      onCancel={jest.fn()}
    />,
  );
  if (picked) fireEvent.click(screen.getByLabelText(picked));
  fireEvent.submit(screen.getByTestId('warehouse-source-form'));
  expect(
    screen.getByText("Unknown metric type (newer than this dashboard), so this form can't be saved here."),
  ).toBeInTheDocument();
  expect(svc.updateSource).not.toHaveBeenCalled();
  },
);
