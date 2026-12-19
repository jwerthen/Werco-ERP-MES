import { workOrderBrowseFixture } from '../testUtils/workOrderBrowseFixture';
import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import api from '../services/api';
import WorkOrders from './WorkOrders';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    browseWorkOrders: jest.fn(),
    deleteWorkOrder: jest.fn(),
    releaseWorkOrder: jest.fn(),
    listWorkspaceRecords: jest.fn(),
    saveWorkspaceRecord: jest.fn(),
    deleteWorkspaceRecord: jest.fn(),
    listTeamWorkspaceRecords: jest.fn(),
    saveTeamWorkspaceRecord: jest.fn(),
    deleteTeamWorkspaceRecord: jest.fn(),
  },
}));

jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({
    user: { id: 1, role: 'admin', is_superuser: true },
    isAuthenticated: true,
    isLoading: false,
  }),
}));

jest.mock('../hooks/useWebSocket', () => ({ useWebSocket: jest.fn() }));
jest.mock('../services/realtime', () => ({
  getAccessToken: () => 'test-token',
  buildWsUrl: () => 'ws://localhost/ws/test',
}));

const mockedApi = api as jest.Mocked<typeof api>;

const rows = [
  {
    id: 1,
    work_order_number: 'WO-1001',
    part_id: 10,
    work_order_type: 'production',
    part_number: 'PN-AAA',
    part_name: 'Bracket',
    part_type: 'manufactured',
    status: 'released' as const,
    priority: 2,
    quantity_ordered: 4,
    quantity_complete: 0,
    customer_name: 'Miratech',
    customer_po: 'PO-4410',
    due_date: '2026-12-24',
  },
  {
    id: 2,
    work_order_number: 'WO-1002',
    part_id: 11,
    work_order_type: 'production',
    part_number: 'PN-BBB',
    part_name: 'Housing',
    part_type: 'manufactured',
    status: 'in_progress' as const,
    priority: 1,
    quantity_ordered: 2,
    quantity_complete: 1,
    customer_name: 'Miratech',
    customer_po: 'PO-4488',
    due_date: '2026-12-27',
  },
  {
    id: 3,
    work_order_number: 'WO-1003',
    part_id: 12,
    work_order_type: 'production',
    part_number: 'PN-CCC',
    part_name: 'Plate',
    part_type: 'manufactured',
    status: 'draft' as const,
    priority: 3,
    quantity_ordered: 6,
    quantity_complete: 0,
    customer_name: 'Helios Dynamics',
    customer_po: null,
    due_date: '2026-12-30',
  },
  {
    id: 4,
    work_order_number: 'WO-1004',
    part_id: 13,
    work_order_type: 'production',
    part_number: 'PN-DDD',
    part_name: 'Gusset',
    part_type: 'manufactured',
    status: 'released' as const,
    priority: 4,
    quantity_ordered: 8,
    quantity_complete: 0,
    customer_name: null,
    customer_po: null,
    due_date: '2027-01-03',
  },
];

describe('WorkOrders Customer → PO grouping', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockedApi.browseWorkOrders.mockImplementation(async params => workOrderBrowseFixture(rows, params));
    mockedApi.listWorkspaceRecords.mockResolvedValue([]);
    mockedApi.listTeamWorkspaceRecords.mockResolvedValue({ items: [], can_manage: false });
  });

  afterEach(() => {
    sessionStorage.clear();
  });

  it('defaults to customer then PO groups, with fallback groups last', async () => {
    render(
      <MemoryRouter initialEntries={['/work-orders']}>
        <WorkOrders />
      </MemoryRouter>
    );

    expect(await screen.findByRole('heading', { name: 'Miratech' })).toBeInTheDocument();
    const headings = screen.getAllByRole('heading').map(node => node.textContent || '');
    const indexOf = (label: string) => headings.findIndex(text => text.includes(label));
    expect(indexOf('Helios Dynamics')).toBeLessThan(indexOf('Miratech'));
    expect(indexOf('No Customer')).toBeGreaterThan(indexOf('Miratech'));
    expect(screen.getByRole('heading', { name: /PO PO-4410/ })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: /PO PO-4488/ })).toBeInTheDocument();
    expect(screen.getAllByRole('heading', { name: 'No PO' }).length).toBeGreaterThan(0);
    expect(mockedApi.browseWorkOrders).toHaveBeenCalledWith(expect.objectContaining({ group: 'customer_po', limit: 100 }));
  });

  it('collapses a customer and can collapse or expand every group', async () => {
    render(
      <MemoryRouter initialEntries={['/work-orders']}>
        <WorkOrders />
      </MemoryRouter>
    );
    await screen.findByRole('heading', { name: 'Miratech' });
    expect(screen.getAllByRole('link', { name: 'WO-1001' }).length).toBeGreaterThan(0);

    fireEvent.click(screen.getByRole('button', { name: 'Collapse Miratech' }));
    await waitFor(() => expect(screen.queryByRole('link', { name: 'WO-1001' })).not.toBeInTheDocument());

    fireEvent.click(screen.getByRole('button', { name: 'Collapse all' }));
    expect(screen.queryByRole('link', { name: 'WO-1003' })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Expand all' }));
    expect((await screen.findAllByRole('link', { name: 'WO-1003' })).length).toBeGreaterThan(0);
  });

  it('warns when By Part grouping hits the grouped load cap', async () => {
    mockedApi.browseWorkOrders.mockImplementation(async params => ({
      ...workOrderBrowseFixture(rows, params),
      total: 2001,
      has_next: false,
    }));
    render(
      <MemoryRouter initialEntries={['/work-orders?group=part']}>
        <WorkOrders />
      </MemoryRouter>
    );
    expect(await screen.findByRole('status')).toHaveTextContent(/Showing the first 4 of 2,001 matching/);
    expect(screen.getByLabelText('Group work orders')).toHaveValue('part');
  });

  it('switches to the flat list without grouping headers', async () => {
    render(
      <MemoryRouter initialEntries={['/work-orders?group=none']}>
        <WorkOrders />
      </MemoryRouter>
    );
    await screen.findAllByRole('link', { name: 'WO-1001' });
    expect(screen.queryByRole('heading', { name: 'Miratech' })).not.toBeInTheDocument();
    expect(screen.getByLabelText('Group work orders')).toHaveValue('none');
  });

  it('reopens a saved view that stored the previous flat default as List', async () => {
    sessionStorage.setItem('user', JSON.stringify({ id: 1, company_id: 1 }));
    mockedApi.listWorkspaceRecords.mockResolvedValue([
      {
        key: 'old-flat',
        namespace: 'work-orders',
        kind: 'view',
        name: 'Old flat list',
        data: {
          table: 'orders',
          layout: { order: [], hidden: [], dense: false, sort: { key: 'priority', dir: 'asc' } },
          filters: { search: '', status: '', customer: '', type: '', scope: '', cots: '', group: '' },
        },
        version: 1,
        updated_at: '2026-12-01T12:00:00Z',
      },
    ]);
    render(
      <MemoryRouter initialEntries={['/work-orders']}>
        <WorkOrders />
      </MemoryRouter>
    );
    expect(await screen.findByRole('heading', { name: 'Miratech' })).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole('combobox', { name: 'Saved views' })).not.toBeDisabled());
    fireEvent.change(screen.getByRole('combobox', { name: 'Saved views' }), { target: { value: 'old-flat' } });
    fireEvent.click(screen.getByRole('button', { name: 'Apply view' }));
    await waitFor(() => expect(screen.getByLabelText('Group work orders')).toHaveValue('none'));
    expect(screen.queryByRole('heading', { name: 'Miratech' })).not.toBeInTheDocument();
  });

  it('reopens a saved Customer / PO view as grouped', async () => {
    sessionStorage.setItem('user', JSON.stringify({ id: 1, company_id: 1 }));
    mockedApi.listWorkspaceRecords.mockResolvedValue([
      {
        key: 'grouped',
        namespace: 'work-orders',
        kind: 'view',
        name: 'Grouped',
        data: {
          table: 'orders',
          layout: { order: [], hidden: [], dense: false, sort: { key: 'priority', dir: 'asc' } },
          filters: {
            search: '',
            status: '',
            customer: '',
            type: '',
            scope: '',
            cots: '',
            group: 'customer_po',
          },
        },
        version: 1,
        updated_at: '2026-12-19T12:00:00Z',
      },
    ]);
    render(
      <MemoryRouter initialEntries={['/work-orders?group=none']}>
        <WorkOrders />
      </MemoryRouter>
    );
    await screen.findAllByRole('link', { name: 'WO-1001' });
    expect(screen.getByLabelText('Group work orders')).toHaveValue('none');
    await waitFor(() => expect(screen.getByRole('combobox', { name: 'Saved views' })).not.toBeDisabled());
    fireEvent.change(screen.getByRole('combobox', { name: 'Saved views' }), { target: { value: 'grouped' } });
    fireEvent.click(screen.getByRole('button', { name: 'Apply view' }));
    expect(await screen.findByRole('heading', { name: 'Miratech' })).toBeInTheDocument();
    expect(screen.getByLabelText('Group work orders')).toHaveValue('customer_po');
  });
});
