import React from 'react';
import { render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import api from '../services/api';
import WorkOrderDetail from './WorkOrderDetail';
import { ToastProvider } from '../components/ui';
import { WorkOrder, WorkOrderBatchStatus } from '../types';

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
    listComments: jest.fn().mockResolvedValue([]),
    getWatchState: jest.fn().mockResolvedValue({ watching: false, watcher_count: 0 }),
    getMaterialAllocations: jest.fn(),
    getWorkCenters: jest.fn(),
    bulkReleaseWorkOrders: jest.fn(),
  },
}));

jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({
    user: { id: 1, role: 'admin', is_superuser: false },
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

const mockedApi = api as jest.Mocked<typeof api>;

const BATCH: WorkOrderBatchStatus = {
  batch_id: 4,
  member_role: 'unit',
  release_group: null,
  members: [
    {
      work_order_id: 21,
      work_order_number: 'WO-BRAKE',
      member_role: 'batch_child',
      release_group: 'BRAKE',
      status: 'complete',
      operation_count: 1,
      operations_complete: 1,
      operation_progress_percent: 100,
    },
    {
      work_order_id: 22,
      work_order_number: 'WO-ROLL',
      member_role: 'batch_child',
      release_group: 'ROLL',
      status: 'in_progress',
      operation_count: 1,
      operations_complete: 0,
      operation_progress_percent: 20,
    },
    {
      work_order_id: 23,
      work_order_number: 'WO-WELD',
      member_role: 'batch_child',
      release_group: 'WELD-SUB',
      status: 'draft',
      operation_count: 1,
      operations_complete: 0,
      operation_progress_percent: 0,
    },
  ],
};

function makeWorkOrder(batch: WorkOrderBatchStatus | null): WorkOrder {
  return {
    id: 42,
    version: 1,
    work_order_number: 'WO-UNIT',
    part_id: 100,
    work_order_type: 'production',
    quantity_ordered: 1,
    quantity_complete: 0,
    quantity_scrapped: 0,
    status: 'released',
    priority: 5,
    estimated_hours: 1,
    actual_hours: 0,
    unit_number: '1',
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    operations: [],
    batch,
  };
}

beforeEach(() => {
  jest.clearAllMocks();
  mockedApi.getOperationDetails.mockResolvedValue({ all_operations: [] } as never);
  mockedApi.getMaterialRequirements.mockResolvedValue(null as never);
  mockedApi.getWorkOrderBlockers.mockResolvedValue([] as never);
  mockedApi.getActiveUsers.mockResolvedValue([] as never);
  mockedApi.getUsers.mockResolvedValue([] as never);
  mockedApi.getDocuments.mockResolvedValue([] as never);
  mockedApi.getMaterialAllocations.mockResolvedValue([] as never);
  mockedApi.getWorkCenters.mockResolvedValue([] as never);
});

async function renderDetail() {
  render(
    <ToastProvider>
      <MemoryRouter initialEntries={['/work-orders/42']}>
        <Routes>
          <Route path="/work-orders/:id" element={<WorkOrderDetail />} />
        </Routes>
      </MemoryRouter>
    </ToastProvider>
  );
  await screen.findByRole('heading', { name: 'WO-UNIT' });
}

describe('WorkOrderDetail batch status', () => {
  it('links Brake, Roll and Weld-sub with their live status on a unit job', async () => {
    mockedApi.getWorkOrder.mockResolvedValue(makeWorkOrder(BATCH));
    await renderDetail();
    expect(screen.getByRole('heading', { name: 'Batch #4' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /Brake/ })).toHaveAttribute('href', '/work-orders/21');
    expect(screen.getByRole('link', { name: /Roll/ })).toHaveAttribute('href', '/work-orders/22');
    expect(screen.getByRole('link', { name: /Weld-sub/ })).toHaveAttribute('href', '/work-orders/23');
    expect(screen.getByRole('link', { name: /Unit 1/ })).toHaveAttribute('href', '/work-orders/42');
    expect(screen.getByText('This job')).toBeInTheDocument();
    expect(screen.getByText('Complete')).toBeInTheDocument();
    expect(screen.getByText('In progress')).toBeInTheDocument();
    expect(screen.getAllByText('Not started').length).toBeGreaterThan(0);
    expect(screen.getByRole('button', { name: 'Release all draft jobs' })).toBeInTheDocument();
  });

  it('labels a cancelled sibling Cancelled even when its operations are complete', async () => {
    mockedApi.getWorkOrder.mockResolvedValue(
      makeWorkOrder({
        ...BATCH,
        members: BATCH.members.map(member =>
          member.release_group === 'BRAKE' ? { ...member, status: 'cancelled' } : member
        ),
      })
    );
    await renderDetail();
    expect(screen.getByText('Cancelled')).toBeInTheDocument();
    expect(screen.queryByText('Complete')).not.toBeInTheDocument();
  });

  it('lists the unit jobs on a batch child', async () => {
    mockedApi.getWorkOrder.mockResolvedValue(
      makeWorkOrder({
        batch_id: 4,
        member_role: 'batch_child',
        release_group: 'BRAKE',
        members: [
          {
            work_order_id: 31,
            work_order_number: 'WO-U1',
            member_role: 'unit',
            release_group: null,
            status: 'released',
            unit_number: '1',
            operation_count: 3,
            operations_complete: 0,
            operation_progress_percent: 0,
          },
          {
            work_order_id: 32,
            work_order_number: 'WO-U2',
            member_role: 'unit',
            release_group: null,
            status: 'in_progress',
            unit_number: '2',
            operation_count: 3,
            operations_complete: 1,
            operation_progress_percent: 33,
          },
        ],
      })
    );
    await renderDetail();
    expect(screen.getByRole('heading', { name: 'Batch #4' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /Unit 1/ })).toHaveAttribute('href', '/work-orders/31');
    expect(screen.getByRole('link', { name: /Unit 2/ })).toHaveAttribute('href', '/work-orders/32');
  });

  it('hides the block when the job is not in a batch', async () => {
    mockedApi.getWorkOrder.mockResolvedValue(makeWorkOrder(null));
    await renderDetail();
    expect(screen.queryByRole('heading', { name: /Batch #/ })).not.toBeInTheDocument();
  });
});
