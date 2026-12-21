import React from 'react';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import api from '../services/api';
import { WorkOrder, WorkOrderOperation } from '../types';
import WorkOrderDetail from './WorkOrderDetail';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    getWorkOrder: jest.fn(),
    getOperationDetails: jest.fn(),
    getMaterialRequirements: jest.fn(),
    getWorkOrderBlockers: jest.fn(),
    getActiveUsers: jest.fn(),
    getUsers: jest.fn(),
    getDocuments: jest.fn(),
    // CommentsPanel (mounted on the page) loads its own thread and watch state.
    listComments: jest.fn().mockResolvedValue([]),
    getWatchState: jest.fn().mockResolvedValue({ watching: false, watcher_count: 0 }),
    getMaterialAllocations: jest.fn(),
    getWorkCenters: jest.fn(),
    getAIRecommendations: jest.fn(),
    getOperationSteps: jest.fn().mockResolvedValue([]),
  },
}));

jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({
    user: { id: 1, role: 'admin', is_superuser: false },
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

function operation(overrides: Partial<WorkOrderOperation>): WorkOrderOperation {
  return {
    id: 601,
    version: 1,
    work_order_id: 106,
    work_center_id: 9,
    sequence: 10,
    operation_number: '10',
    name: 'Press brake',
    operation_group: 'BEND',
    component_part_id: 100,
    component_quantity: 16,
    setup_time_hours: 0,
    run_time_hours: 1,
    run_time_per_piece: 0,
    actual_setup_hours: 0,
    actual_run_hours: 0,
    status: 'ready',
    quantity_complete: 0,
    quantity_scrapped: 0,
    requires_inspection: false,
    inspection_complete: false,
    created_at: '2026-09-23T12:00:00Z',
    updated_at: '2026-09-23T12:00:00Z',
    ...overrides,
  };
}

function workOrder(operations: WorkOrderOperation[]): WorkOrder {
  return {
    id: 106,
    version: 1,
    work_order_number: 'WO-PRESS-BRAKE',
    part_id: 100,
    work_order_type: 'production',
    quantity_ordered: 1,
    quantity_complete: 0,
    quantity_scrapped: 0,
    status: 'in_progress',
    priority: 3,
    estimated_hours: 3,
    actual_hours: 1,
    created_at: '2026-09-23T12:00:00Z',
    updated_at: '2026-09-23T12:00:00Z',
    operations,
  };
}

function renderDetail() {
  return render(
    <MemoryRouter initialEntries={['/work-orders/106']}>
      <Routes>
        <Route path="/work-orders/:id" element={<WorkOrderDetail />} />
      </Routes>
    </MemoryRouter>
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  mockedApi.getOperationDetails.mockResolvedValue({ all_operations: [] });
  mockedApi.getMaterialRequirements.mockResolvedValue(null);
  mockedApi.getWorkOrderBlockers.mockResolvedValue([]);
  mockedApi.getActiveUsers.mockResolvedValue([]);
  mockedApi.getUsers.mockResolvedValue([{ id: 7, first_name: 'Test', last_name: 'Operator' }] as never);
  mockedApi.getDocuments.mockResolvedValue([]);
  mockedApi.getMaterialAllocations.mockResolvedValue([]);
  mockedApi.getWorkCenters.mockResolvedValue([]);
  mockedApi.getAIRecommendations.mockResolvedValue([]);
});

const headers = () => screen.getAllByRole('columnheader').map(th => th.textContent?.trim());

describe('WorkOrderDetail compact operations table', () => {
  it('folds the group under the op number and the who/when pairs into one column each', async () => {
    mockedApi.getWorkOrder.mockResolvedValue(
      workOrder([
        operation({
          id: 601,
          component_part_id: undefined,
          started_by: 7,
          actual_start: '2026-12-05T03:24:00Z',
        }),
      ])
    );
    const { container } = renderDetail();
    await screen.findByRole('columnheader', { name: 'Op #' });

    expect(headers()).toEqual(['Op #', 'Operation', 'Qty', 'Est. Hours', 'Started', 'Completed', 'Status', 'Actions']);
    const row = container.querySelector('tr#operation-601') as HTMLElement;
    const opCell = row.querySelector('td') as HTMLElement;
    expect(opCell).toHaveTextContent('10');
    expect(opCell).toHaveTextContent('BEND');

    // Who over a one-line time; the full value (with its zone) is on hover.
    const stamp = within(row).getByTitle(/Dec 4, 2026, 9:24 PM C[SD]T/);
    expect(stamp.textContent).toMatch(/^Dec 4, (2026, )?9:24 PM$/);
  });

  it('shows the Part column only when some operation is for a component part', async () => {
    mockedApi.getWorkOrder.mockResolvedValue(workOrder([operation({ id: 601 })]));
    const first = renderDetail();
    await screen.findByRole('columnheader', { name: 'Op #' });
    expect(headers()).not.toContain('Part');
    first.unmount();

    mockedApi.getWorkOrder.mockResolvedValue(
      workOrder([
        operation({ id: 601 }),
        operation({
          id: 602,
          operation_number: '20',
          component_part_number: 'BRKT-100',
          component_part_name: 'Bracket',
        }),
      ])
    );
    renderDetail();
    await screen.findByRole('columnheader', { name: 'Part' });
    expect(screen.getByText('BRKT-100')).toBeInTheDocument();
  });

  it('shows the Work Center column on a batch child job', async () => {
    mockedApi.getWorkOrder.mockResolvedValue({
      ...workOrder([
        operation({
          id: 601,
          work_center_id: 9,
          work_center_name: 'Brake cell 1',
          component_part_number: 'BRKT-100',
        }),
      ]),
      work_order_type: 'batch_pool',
    });
    renderDetail();
    await screen.findByRole('columnheader', { name: 'Work Center' });
    expect(headers()).toContain('Work Center');
    expect(screen.getByText('Brake cell 1')).toBeInTheDocument();
  });

  it('renders the row actions as icons that keep their names, and spans the steps row across every column', async () => {
    mockedApi.getWorkOrder.mockResolvedValue(workOrder([operation({ id: 601 })]));
    const { container } = renderDetail();
    await screen.findByRole('columnheader', { name: 'Op #' });
    const row = container.querySelector('tr#operation-601') as HTMLElement;

    const steps = within(row).getByRole('button', { name: 'Steps' });
    expect(steps).toHaveAttribute('title', 'Process steps evidence');
    // The word is for screen readers only; the table shows the icon.
    expect(within(steps).getByText('Steps')).toHaveClass('sr-only');
    expect(within(row).getByRole('button', { name: 'Complete' })).toBeInTheDocument();

    fireEvent.click(steps);
    const panelCell = container.querySelector('tr#operation-601 + tr td') as HTMLElement;
    expect(panelCell).toHaveAttribute('colspan', String(headers().length));
  });
});
