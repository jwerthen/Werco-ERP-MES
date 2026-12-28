import { workOrderBrowseFixture } from '../testUtils/workOrderBrowseFixture';
/**
 * Work Orders list — Laser Nest badge.
 *
 * A part-less laser_cutting job used to be identifiable by the "Nest package" /
 * "Laser sheet runs" fallback. Once an assembly is tagged, those strings are
 * replaced by the assembly part number and name, so every laser_cutting row
 * needs a compact "Laser Nest" badge that stays visible on the flat table,
 * grouped rows, and mobile cards. Production rows must not show it.
 *
 * jsdom mounts both the desktop table (`hidden lg:block`) and the mobile list
 * (`lg:hidden`), so assertions scope to the surface under test.
 */

import React from 'react';
import { render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import api from '../services/api';
import WorkOrders from './WorkOrders';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    browseWorkOrders: jest.fn(),
    deleteWorkOrder: jest.fn(),
    releaseWorkOrder: jest.fn(),
    getWorkOrders: jest.fn(),
    getParts: jest.fn().mockResolvedValue([]),
  },
}));

jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({
    user: { id: 1, role: 'admin', is_superuser: true },
    isAuthenticated: true,
    isLoading: false,
  }),
}));

jest.mock('../hooks/useWebSocket', () => ({
  useWebSocket: jest.fn(),
}));

jest.mock('../services/realtime', () => ({
  getAccessToken: () => 'test-token',
  buildWsUrl: () => 'ws://localhost/ws/test',
}));

const mockRows = jest.fn();
const mockedApi = api as jest.Mocked<typeof api>;

const productionWorkOrder = {
  id: 1,
  work_order_number: 'WO-1001',
  part_id: 10,
  work_order_type: 'production',
  part_number: 'PN-AAA',
  part_name: 'Bracket Assembly',
  part_type: 'manufactured',
  status: 'in_progress' as const,
  priority: 3,
  quantity_ordered: 50,
  quantity_complete: 10,
  customer_name: 'Acme Aero',
};

const unlinkedLaserWorkOrder = {
  id: 2,
  work_order_number: 'WO-1002',
  part_id: null,
  work_order_type: 'laser_cutting',
  part_number: null,
  part_name: null,
  part_type: null,
  status: 'released' as const,
  priority: 3,
  quantity_ordered: 12,
  quantity_complete: 0,
  customer_name: 'Miratech',
};

const linkedLaserWorkOrder = {
  ...unlinkedLaserWorkOrder,
  id: 3,
  work_order_number: 'WO-20261228-001',
  nest_units: [
    {
      part_id: 11,
      part_number: 'M3-80S-70S-30PF-J',
      part_name: 'M3-80S-70S-30PF-J-HSG',
    },
  ],
};

function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <WorkOrders />
    </MemoryRouter>
  );
}

async function getDesktopTable(woNumber: string): Promise<HTMLElement> {
  const woLinks = await screen.findAllByRole('link', { name: woNumber });
  const tableLink = woLinks.find(el => el.closest('table'));
  const table = tableLink?.closest('table');
  if (!table) throw new Error(`expected a ${woNumber} link inside the desktop <table>`);
  return table as HTMLElement;
}

function rowFor(table: HTMLElement, woNumber: string): HTMLElement {
  const link = within(table).getByRole('link', { name: woNumber });
  const row = link.closest('tr');
  if (!row) throw new Error(`expected ${woNumber} to sit in a table row`);
  return row as HTMLElement;
}

function mobileCard(woNumber: string): HTMLElement {
  const links = screen.getAllByRole('link', { name: woNumber });
  const cardLink = links.find(el => el.closest('article.mobile-card'));
  const card = cardLink?.closest('article.mobile-card');
  if (!card) throw new Error(`expected a mobile card for ${woNumber}`);
  return card as HTMLElement;
}

describe('WorkOrders — Laser Nest badge', () => {
  const originalWidth = window.innerWidth;

  beforeEach(() => {
    jest.clearAllMocks();
    window.innerWidth = 1440;
    mockedApi.browseWorkOrders.mockImplementation(async params => workOrderBrowseFixture(await mockRows(), params));
    mockRows.mockResolvedValue([productionWorkOrder, unlinkedLaserWorkOrder, linkedLaserWorkOrder]);
  });

  afterEach(() => {
    window.innerWidth = originalWidth;
  });

  it('shows the badge on unlinked and assembly-linked laser rows, and keeps the assembly labels visible', async () => {
    renderAt('/work-orders?group=none');
    const table = await getDesktopTable('WO-1001');

    const productionRow = rowFor(table, 'WO-1001');
    expect(within(productionRow).queryByTestId('laser-nest-badge')).not.toBeInTheDocument();
    expect(within(productionRow).getByText('PN-AAA')).toBeInTheDocument();

    const unlinkedRow = rowFor(table, 'WO-1002');
    expect(within(unlinkedRow).getByTestId('laser-nest-badge')).toHaveTextContent('Laser Nest');
    expect(within(unlinkedRow).getByText('Nest package')).toBeInTheDocument();
    expect(within(unlinkedRow).getByText('Laser sheet runs')).toBeInTheDocument();

    const linkedRow = rowFor(table, 'WO-20261228-001');
    expect(within(linkedRow).getByTestId('laser-nest-badge')).toHaveTextContent('Laser Nest');
    expect(within(linkedRow).getByText('M3-80S-70S-30PF-J')).toBeInTheDocument();
    expect(within(linkedRow).getByText('M3-80S-70S-30PF-J-HSG')).toBeInTheDocument();
    expect(within(linkedRow).queryByText('Nest package')).not.toBeInTheDocument();
  });

  it('keeps the badge on grouped-by-part rows where the Part column is hidden', async () => {
    renderAt('/work-orders?group=part');
    const table = await getDesktopTable('WO-20261228-001');
    expect(within(table).queryByRole('columnheader', { name: 'Part' })).not.toBeInTheDocument();

    const linkedRow = rowFor(table, 'WO-20261228-001');
    expect(within(linkedRow).getByTestId('laser-nest-badge')).toHaveTextContent('Laser Nest');

    const productionTable = await getDesktopTable('WO-1001');
    expect(within(productionTable).queryByRole('columnheader', { name: 'Part' })).not.toBeInTheDocument();
    const productionRow = rowFor(productionTable, 'WO-1001');
    expect(within(productionRow).queryByTestId('laser-nest-badge')).not.toBeInTheDocument();
  });

  it('shows the badge on customer/PO grouped rows', async () => {
    renderAt('/work-orders?group=customer_po');
    expect(await screen.findByRole('heading', { name: 'Miratech' })).toBeInTheDocument();
    const tables = screen.getAllByRole('table');
    const linkedTable = tables.find(table => within(table).queryByRole('link', { name: 'WO-20261228-001' }));
    if (!linkedTable) throw new Error('expected the linked laser WO in a grouped table');
    const linkedRow = rowFor(linkedTable, 'WO-20261228-001');
    expect(within(linkedRow).getByTestId('laser-nest-badge')).toBeInTheDocument();
    expect(within(linkedRow).getByText('M3-80S-70S-30PF-J')).toBeInTheDocument();
    expect(within(linkedRow).getByText('M3-80S-70S-30PF-J-HSG')).toBeInTheDocument();
  });

  it('shows the badge on mobile cards for laser rows only, with the assembly labels intact', async () => {
    window.innerWidth = 390;
    renderAt('/work-orders?group=none');
    expect(await screen.findByRole('link', { name: 'WO-1001' })).toBeInTheDocument();

    const productionCard = mobileCard('WO-1001');
    expect(within(productionCard).queryByTestId('laser-nest-badge')).not.toBeInTheDocument();

    const unlinkedCard = mobileCard('WO-1002');
    expect(within(unlinkedCard).getByTestId('laser-nest-badge')).toHaveTextContent('Laser Nest');
    expect(within(unlinkedCard).getByText('Nest package')).toBeInTheDocument();

    const linkedCard = mobileCard('WO-20261228-001');
    expect(within(linkedCard).getByTestId('laser-nest-badge')).toHaveTextContent('Laser Nest');
    expect(within(linkedCard).getByText('M3-80S-70S-30PF-J')).toBeInTheDocument();
    expect(within(linkedCard).getByText('M3-80S-70S-30PF-J-HSG')).toBeInTheDocument();
  });
});
