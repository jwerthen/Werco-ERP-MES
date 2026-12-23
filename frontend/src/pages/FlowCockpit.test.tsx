/**
 * Flow Cockpit — stale draft triage and late-risk.
 *
 * Pins the page contract:
 *   - Default age filter is 14 days; age / search / customer / assembly live in the URL.
 *   - KPI strip shows stale drafts, overdue, at-risk, blocked.
 *   - Late-risk rows drill into the work order.
 *   - Bulk Release / Cancel / Archive ask for confirmation and report per-WO failures.
 *   - Operator sees the lists but not the write actions.
 */
import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import api from '../services/api';
import FlowCockpit from './FlowCockpit';
import { ToastProvider } from '../components/ui/Toast';
import type { FlowCockpitResponse } from '../types/flowCockpit';
import type { WorkOrderBulkReleaseResponse } from '../types';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    getFlowCockpit: jest.fn(),
    releaseWorkOrder: jest.fn(),
    bulkReleaseWorkOrders: jest.fn(),
    bulkCancelWorkOrders: jest.fn(),
    bulkArchiveWorkOrders: jest.fn(),
  },
}));

let mockUser: { id: number; role: string; is_superuser: boolean } = {
  id: 1,
  role: 'manager',
  is_superuser: false,
};
jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({ user: mockUser, isAuthenticated: true, isLoading: false }),
}));

const mockedApi = api as jest.Mocked<typeof api>;

function LocationProbe() {
  const location = useLocation();
  return <output data-testid="location">{location.search}</output>;
}

function fixture(overrides: Partial<FlowCockpitResponse> = {}): FlowCockpitResponse {
  return {
    today: '2026-12-22',
    stale_age: '14',
    kpis: { stale_drafts: 2, overdue: 1, at_risk: 1, blocked: 1 },
    stale_drafts: [
      {
        id: 11,
        version: 1,
        work_order_number: 'WO-STALE-1',
        part_id: 5,
        part_number: 'PN-5',
        part_name: 'Bracket',
        customer_name: 'OldCo',
        customer_po: null,
        status: 'draft',
        priority: 3,
        quantity_ordered: 4,
        due_date: '2027-01-06',
        created_at: '2026-11-20T00:00:00Z',
        age_days: 32,
        operation_count: 1,
      },
      {
        id: 12,
        version: 1,
        work_order_number: 'WO-STALE-2',
        part_id: 6,
        part_number: 'PN-6',
        part_name: 'Plate',
        customer_name: 'NewCo',
        customer_po: null,
        status: 'draft',
        priority: 3,
        quantity_ordered: 2,
        due_date: null,
        created_at: '2026-11-28T00:00:00Z',
        age_days: 24,
        operation_count: 1,
      },
    ],
    stale_drafts_total: 2,
    stale_drafts_skip: 0,
    stale_drafts_limit: 50,
    late_risk: [
      {
        id: 21,
        work_order_number: 'WO-LATE-1',
        part_number: 'PN-5',
        part_name: 'Bracket',
        customer_name: 'LateCo',
        status: 'in_progress',
        priority: 2,
        due_date: '2026-12-18',
        promise_date: '2026-12-18',
        days_late: 4,
        days_until_due: -4,
        risk: 'overdue',
        current_operation: 'Bend',
        current_operation_status: 'in_progress',
        work_center_id: 3,
        work_center_code: 'BRK-01',
        work_center_name: 'Brake',
        blocker_status: null,
        blocker_title: null,
        on_hold: false,
      },
      {
        id: 22,
        work_order_number: 'WO-HOLD-1',
        part_number: 'PN-6',
        part_name: 'Plate',
        customer_name: 'HoldCo',
        status: 'on_hold',
        priority: 3,
        due_date: '2027-01-10',
        promise_date: '2027-01-10',
        days_late: 0,
        days_until_due: 19,
        risk: 'blocked',
        current_operation: 'Wait',
        current_operation_status: 'on_hold',
        work_center_id: 3,
        work_center_code: 'BRK-01',
        work_center_name: 'Brake',
        blocker_status: 'open',
        blocker_title: 'Waiting on plate',
        on_hold: true,
      },
    ],
    customers: ['NewCo', 'OldCo'],
    assemblies: [{ id: 5, part_number: 'PN-5', name: 'Bracket' }],
    ...overrides,
  };
}

function renderPage(entry = '/flow-cockpit') {
  return render(
    <ToastProvider>
      <MemoryRouter initialEntries={[entry]}>
        <Routes>
          <Route
            path="/flow-cockpit"
            element={
              <>
                <FlowCockpit />
                <LocationProbe />
              </>
            }
          />
        </Routes>
      </MemoryRouter>
    </ToastProvider>
  );
}

const lastParams = () => mockedApi.getFlowCockpit.mock.calls.at(-1)?.[0];
const search = () => new URLSearchParams(screen.getByTestId('location').textContent ?? '');

beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { id: 1, role: 'manager', is_superuser: false };
  mockedApi.getFlowCockpit.mockResolvedValue(fixture());
});

describe('FlowCockpit page', () => {
  it('loads with the default 14-day stale filter and shows KPI, drafts, and late-risk', async () => {
    renderPage();
    expect(await screen.findByRole('heading', { level: 1, name: 'Flow Cockpit' })).toBeInTheDocument();
    expect(await screen.findByRole('link', { name: 'WO-STALE-1' })).toHaveAttribute('href', '/work-orders/11');
    expect(lastParams()).toMatchObject({ stale_age: '14', skip: 0, limit: 50 });
    expect(screen.getByText('Stale drafts')).toBeInTheDocument();
    expect(screen.getByText('Overdue')).toBeInTheDocument();
    expect(screen.getByText('At risk')).toBeInTheDocument();
    expect(screen.getAllByText('Blocked').length).toBeGreaterThan(0);
    expect(screen.getByRole('link', { name: 'WO-LATE-1' })).toHaveAttribute('href', '/work-orders/21');
    expect(screen.getByText('4d late')).toBeInTheDocument();
    expect(screen.getByText('Bend')).toBeInTheDocument();
    expect(screen.getAllByText('BRK-01').length).toBeGreaterThan(0);
    expect(screen.getByText(/Waiting on plate/)).toBeInTheDocument();
  });

  it('keeps age, search, and customer filters in the URL', async () => {
    renderPage();
    await screen.findByRole('link', { name: 'WO-STALE-1' });

    fireEvent.change(screen.getByLabelText('Draft age'), { target: { value: '7' } });
    expect(search().get('age')).toBe('7');
    await waitFor(() => expect(lastParams()).toMatchObject({ stale_age: '7' }));

    fireEvent.change(screen.getByLabelText('Search drafts'), { target: { value: 'WO-STALE-2' } });
    fireEvent.keyDown(screen.getByLabelText('Search drafts'), { key: 'Enter' });
    expect(search().get('search')).toBe('WO-STALE-2');
    await waitFor(() => expect(lastParams()).toMatchObject({ search: 'WO-STALE-2' }));

    fireEvent.change(screen.getByLabelText('Customer'), { target: { value: 'OldCo' } });
    expect(search().get('customer')).toBe('OldCo');
    await waitFor(() => expect(lastParams()).toMatchObject({ customer: 'OldCo' }));
  });

  it('confirms bulk release and reports per-work-order failures', async () => {
    mockedApi.bulkReleaseWorkOrders.mockResolvedValue({
      results: [
        { work_order_id: 11, work_order_number: 'WO-STALE-1', status: 'released', detail: null },
        {
          work_order_id: 12,
          work_order_number: 'WO-STALE-2',
          status: 'error',
          detail: 'Work order must have at least one operation',
        },
      ],
      released_count: 1,
      error_count: 1,
    } as WorkOrderBulkReleaseResponse);

    renderPage();
    await screen.findByRole('link', { name: 'WO-STALE-1' });
    fireEvent.click(screen.getByRole('checkbox', { name: 'Select WO-STALE-1' }));
    fireEvent.click(screen.getByRole('checkbox', { name: 'Select WO-STALE-2' }));
    fireEvent.click(within(screen.getByTestId('flow-bulk-bar')).getByRole('button', { name: 'Release 2' }));

    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('Release 2 work orders?')).toBeInTheDocument();
    expect(mockedApi.bulkReleaseWorkOrders).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Release' }));

    await waitFor(() => expect(mockedApi.bulkReleaseWorkOrders).toHaveBeenCalledWith([11, 12]));
    expect(await screen.findByText(/Released 1; 1 not released/)).toBeInTheDocument();
    expect(screen.getByText(/WO-STALE-2: Work order must have at least one operation/)).toBeInTheDocument();
  });

  it('confirms bulk cancel and archive before writing', async () => {
    mockedApi.bulkCancelWorkOrders.mockResolvedValue({
      results: [{ work_order_id: 11, work_order_number: 'WO-STALE-1', status: 'cancelled', detail: null }],
      succeeded_count: 1,
      error_count: 0,
    });
    mockedApi.bulkArchiveWorkOrders.mockResolvedValue({
      results: [{ work_order_id: 12, work_order_number: 'WO-STALE-2', status: 'archived', detail: null }],
      succeeded_count: 1,
      error_count: 0,
    });

    renderPage();
    await screen.findByRole('link', { name: 'WO-STALE-1' });

    fireEvent.click(screen.getByRole('checkbox', { name: 'Select WO-STALE-1' }));
    fireEvent.click(within(screen.getByTestId('flow-bulk-bar')).getByRole('button', { name: 'Cancel 1' }));
    let dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('Cancel 1 work order?')).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel work orders' }));
    await waitFor(() => expect(mockedApi.bulkCancelWorkOrders).toHaveBeenCalledWith([11]));
    expect(await screen.findByText('Cancelled 1 work order(s)')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('checkbox', { name: 'Select WO-STALE-2' }));
    fireEvent.click(within(screen.getByTestId('flow-bulk-bar')).getByRole('button', { name: 'Archive 1' }));
    dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('Archive 1 work order?')).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Archive' }));
    await waitFor(() => expect(mockedApi.bulkArchiveWorkOrders).toHaveBeenCalledWith([12]));
    expect(await screen.findByText('Archived 1 work order(s)')).toBeInTheDocument();
  });

  it('hides write actions from an operator', async () => {
    mockUser = { id: 9, role: 'operator', is_superuser: false };
    renderPage();
    await screen.findByRole('link', { name: 'WO-STALE-1' });
    expect(screen.queryByRole('checkbox', { name: 'Select WO-STALE-1' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Release' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Cancel' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Archive' })).not.toBeInTheDocument();
  });

  it('lets a supervisor cancel but not archive', async () => {
    mockUser = { id: 4, role: 'supervisor', is_superuser: false };
    renderPage();
    await screen.findByRole('link', { name: 'WO-STALE-1' });
    expect(screen.getAllByRole('button', { name: 'Release' }).length).toBeGreaterThan(0);
    expect(screen.getAllByRole('button', { name: 'Cancel' }).length).toBeGreaterThan(0);
    expect(screen.queryByRole('button', { name: 'Archive' })).not.toBeInTheDocument();
  });

  it('ignores a stale cockpit response after a newer filter loads', async () => {
    let resolveSlow: (value: FlowCockpitResponse) => void = () => undefined;
    const initial = fixture();
    const slow = fixture({
      stale_drafts: [{ ...initial.stale_drafts[0], work_order_number: 'WO-SLOW' }],
      stale_drafts_total: 1,
    });
    const latest = fixture({
      stale_drafts: [{ ...initial.stale_drafts[1], work_order_number: 'WO-LATEST' }],
      stale_drafts_total: 1,
    });
    mockedApi.getFlowCockpit
      .mockResolvedValueOnce(initial)
      .mockImplementationOnce(
        () =>
          new Promise(resolve => {
            resolveSlow = resolve;
          })
      )
      .mockResolvedValueOnce(latest);

    renderPage();
    await screen.findByRole('link', { name: 'WO-STALE-1' });

    fireEvent.change(screen.getByLabelText('Draft age'), { target: { value: '7' } });
    await waitFor(() => expect(mockedApi.getFlowCockpit).toHaveBeenCalledTimes(2));

    fireEvent.change(screen.getByLabelText('Customer'), { target: { value: 'OldCo' } });
    expect(await screen.findByRole('link', { name: 'WO-LATEST' })).toBeInTheDocument();

    resolveSlow(slow);
    await waitFor(() => expect(screen.queryByRole('link', { name: 'WO-SLOW' })).not.toBeInTheDocument());
    expect(screen.getByRole('link', { name: 'WO-LATEST' })).toBeInTheDocument();
    expect(mockedApi.getFlowCockpit.mock.calls[1]?.[1]).toBeInstanceOf(AbortSignal);
  });
});
