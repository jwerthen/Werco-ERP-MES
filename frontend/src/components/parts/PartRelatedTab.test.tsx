/**
 * PartRelatedTab — Where Used, Work Orders and ECOs, each loading, failing and emptying on its
 * own. Fictitious part numbers only.
 */
import React from 'react';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import api from '../../services/api';
import { PartRelatedTab, PART_WORK_ORDERS_PAGE_SIZE } from './PartRelatedTab';
import type { Part, WorkOrderSummary } from '../../types';
import type { PartEcoSummary, PartWhereUsedResponse } from '../../types/engineering';
import type { Permission } from '../../utils/permissions';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: {
    getPartWhereUsed: jest.fn(),
    getWorkOrders: jest.fn(),
    getECOs: jest.fn(),
    getPartSameAs: jest.fn(),
  },
}));

let mockDenied: Permission[] = [];
jest.mock('../../hooks/usePermissions', () => ({
  usePermissions: () => ({ can: (permission: Permission) => !mockDenied.includes(permission) }),
}));

const mockedApi = api as jest.Mocked<typeof api>;

const part: Part = {
  id: 7,
  part_number: 'ACME-100',
  name: 'Bracket',
  part_type: 'purchased',
  status: 'active',
  revision: 'B',
  unit_of_measure: 'EA',
  is_critical: false,
  requires_inspection: false,
  backflush_components: false,
  is_active: true,
  standard_cost: 0,
  version: 1,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
};

const whereUsed: PartWhereUsedResponse = {
  part_id: 7,
  part_number: 'ACME-100',
  used_in: [
    {
      bom_item_id: 501,
      bom_id: 90,
      bom_revision: 'C',
      bom_status: 'released',
      parent_part_id: 12,
      parent_part_number: 'ACME-900',
      parent_part_name: 'Frame assembly',
      parent_part_revision: 'D',
      find_number: '29-2',
      item_number: 29,
      splice_group: '29',
      sourcing: 'outsourced',
      quantity: 4,
      unit_of_measure: 'EA',
      item_type: 'buy',
    },
  ],
};

const workOrder = (id: number): WorkOrderSummary =>
  ({
    id,
    work_order_number: `WO-${1000 + id}`,
    part_id: 7,
    work_order_type: 'production',
    status: 'complete',
    priority: 3,
    quantity_ordered: 10,
    quantity_complete: 10,
    due_date: '2026-05-01',
    customer_name: 'Example Co',
  }) as WorkOrderSummary;

const eco: PartEcoSummary = {
  id: 3,
  eco_number: 'ECO-0003',
  title: 'Move hole pattern',
  status: 'approved',
  eco_type: 'design_change',
  created_at: '2026-03-01T15:00:00Z',
};

const renderTab = () =>
  render(
    <MemoryRouter>
      <PartRelatedTab part={part} />
    </MemoryRouter>
  );

const section = (name: RegExp) => screen.getByRole('region', { name });

beforeEach(() => {
  jest.clearAllMocks();
  mockDenied = [];
  mockedApi.getPartWhereUsed.mockResolvedValue(whereUsed);
  mockedApi.getWorkOrders.mockResolvedValue([workOrder(1)]);
  mockedApi.getECOs.mockResolvedValue([eco]);
  mockedApi.getPartSameAs.mockResolvedValue({ part_id: 7, group: null });
});

describe('PartRelatedTab', () => {
  it('renders the three sections with their rows and links', async () => {
    renderTab();
    const parentLinks = await screen.findAllByRole('link', { name: 'ACME-900' });
    expect(parentLinks[0]).toHaveAttribute('href', '/parts/12?tab=related');
    const whereUsedSection = section(/where used/i);
    expect(within(whereUsedSection).getAllByText('29-2').length).toBeGreaterThan(0);
    expect(within(whereUsedSection).getAllByText('Outsourced').length).toBeGreaterThan(0);

    const woLinks = await screen.findAllByRole('link', { name: 'WO-1001' });
    expect(woLinks[0]).toHaveAttribute('href', '/work-orders/1');
    expect(mockedApi.getWorkOrders).toHaveBeenCalledWith({
      part_id: 7,
      all_statuses: true,
      limit: PART_WORK_ORDERS_PAGE_SIZE,
      skip: 0,
    });

    expect((await screen.findAllByText('ECO-0003')).length).toBeGreaterThan(0);
    expect(mockedApi.getECOs).toHaveBeenCalledWith({ part_id: 7 });
    expect(screen.getByRole('link', { name: /open engineering changes/i })).toHaveAttribute(
      'href',
      '/engineering-changes'
    );
  });

  it('pages work orders 50 at a time', async () => {
    mockedApi.getWorkOrders.mockResolvedValue(
      Array.from({ length: PART_WORK_ORDERS_PAGE_SIZE }, (_, index) => workOrder(index + 1))
    );
    renderTab();
    await screen.findAllByRole('link', { name: 'WO-1001' });
    const workOrders = section(/work orders/i);
    fireEvent.click(within(workOrders).getAllByRole('button', { name: /next/i })[0]);
    await waitFor(() =>
      expect(mockedApi.getWorkOrders).toHaveBeenLastCalledWith({
        part_id: 7,
        all_statuses: true,
        limit: PART_WORK_ORDERS_PAGE_SIZE,
        skip: PART_WORK_ORDERS_PAGE_SIZE,
      })
    );
  });

  it('offers no next page when a page comes back short', async () => {
    renderTab();
    await screen.findAllByRole('link', { name: 'WO-1001' });
    const workOrders = section(/work orders/i);
    const nextButtons = within(workOrders).getAllByRole('button', { name: /next page/i });
    expect(nextButtons.length).toBeGreaterThan(0);
    nextButtons.forEach(button => expect(button).toBeDisabled());
    expect(mockedApi.getWorkOrders).toHaveBeenCalledTimes(1);
  });

  it('shows each empty state on its own', async () => {
    mockedApi.getPartWhereUsed.mockResolvedValue({ ...whereUsed, used_in: [] });
    mockedApi.getWorkOrders.mockResolvedValue([]);
    mockedApi.getECOs.mockResolvedValue([]);
    renderTab();
    expect(await screen.findByText('Not used on any BOM')).toBeInTheDocument();
    expect(await screen.findByText('No work orders')).toBeInTheDocument();
    expect(await screen.findByText('No engineering changes')).toBeInTheDocument();
  });

  it('keeps the other sections when one read fails, and retries only that one', async () => {
    mockedApi.getPartWhereUsed.mockRejectedValueOnce(new Error('boom'));
    renderTab();
    const whereUsedSection = section(/where used/i);
    fireEvent.click(await within(whereUsedSection).findByRole('button', { name: /retry/i }));
    expect((await screen.findAllByRole('link', { name: 'ACME-900' })).length).toBeGreaterThan(0);
    expect(mockedApi.getPartWhereUsed).toHaveBeenCalledTimes(2);
    expect(mockedApi.getWorkOrders).toHaveBeenCalledTimes(1);
    expect((await screen.findAllByText('ECO-0003')).length).toBeGreaterThan(0);
  });

  it('renders work order and ECO links as text when the routes are closed to the viewer', async () => {
    mockDenied = ['work_orders:view', 'parts:view', 'boms:view', 'routings:view'];
    renderTab();
    expect((await screen.findAllByText('WO-1001')).length).toBeGreaterThan(0);
    expect(screen.queryByRole('link', { name: 'WO-1001' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'ACME-900' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /open engineering changes/i })).not.toBeInTheDocument();
  });

  it('renders a where-used row whose BOM and parent carry no revision, status or name', async () => {
    mockedApi.getPartWhereUsed.mockResolvedValue({
      ...whereUsed,
      used_in: [
        {
          ...whereUsed.used_in[0],
          bom_revision: null,
          bom_status: null,
          parent_part_name: null,
          parent_part_revision: null,
        },
      ],
    });
    renderTab();
    const whereUsedSection = section(/where used/i);
    expect(await within(whereUsedSection).findByText('ACME-900')).toBeInTheDocument();
    expect(within(whereUsedSection).queryByText(/^Rev\s*$/)).not.toBeInTheDocument();
    expect(within(whereUsedSection).getAllByText('—').length).toBeGreaterThanOrEqual(2);
  });
});

describe('PartRelatedTab same-as section (PR 10a)', () => {
  it('renders the Same as section beside the others and reads the group', async () => {
    renderTab();
    expect((await screen.findAllByText('Not linked to any part')).length).toBeGreaterThan(0);
    expect(section(/same as/i)).toBeInTheDocument();
    expect(mockedApi.getPartSameAs).toHaveBeenCalledWith(7);
    // No user handed in: Link is not offered (the server would refuse anyway).
    expect(screen.queryByRole('button', { name: /link same-as part/i })).not.toBeInTheDocument();
  });
});
