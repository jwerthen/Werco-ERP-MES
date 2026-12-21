/**
 * WorkOrderDetail — sibling navigation must not flash a missing job or drop
 * the realtime refresh that belongs to the job now on screen.
 */

import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useNavigate } from 'react-router-dom';
import api from '../services/api';
import WorkOrderDetail from './WorkOrderDetail';
import { ToastProvider } from '../components/ui';
import { useWebSocket } from '../hooks/useWebSocket';
import { WorkOrder } from '../types';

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

function makeWorkOrder(id: number, workOrderNumber: string): WorkOrder {
  return {
    id,
    version: 1,
    work_order_number: workOrderNumber,
    part_id: 100,
    work_order_type: 'production',
    quantity_ordered: 1,
    quantity_complete: 0,
    quantity_scrapped: 0,
    status: 'released',
    priority: 5,
    estimated_hours: 1,
    actual_hours: 0,
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    operations: [],
  };
}

function NavigateToSibling() {
  const navigate = useNavigate();
  return (
    <button type="button" onClick={() => navigate('/work-orders/23')}>
      Open sibling
    </button>
  );
}

function renderDetail() {
  render(
    <ToastProvider>
      <MemoryRouter initialEntries={['/work-orders/42']}>
        <NavigateToSibling />
        <Routes>
          <Route path="/work-orders/:id" element={<WorkOrderDetail />} />
        </Routes>
      </MemoryRouter>
    </ToastProvider>
  );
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

it('does not show a missing-job error when the previous load finishes after navigation', async () => {
  let resolveFirst: (value: WorkOrder) => void = () => undefined;
  let resolveSibling: (value: WorkOrder) => void = () => undefined;
  mockedApi.getWorkOrder.mockImplementation((workOrderId: number) => {
    if (workOrderId === 42) {
      return new Promise<WorkOrder>((resolve) => {
        resolveFirst = resolve;
      });
    }
    return new Promise<WorkOrder>((resolve) => {
      resolveSibling = resolve;
    });
  });

  renderDetail();
  expect(await screen.findByRole('status')).toHaveTextContent('Loading work order');

  fireEvent.click(screen.getByRole('button', { name: 'Open sibling' }));
  await act(async () => {
    resolveFirst(makeWorkOrder(42, 'WO-UNIT'));
  });

  expect(screen.queryByText("Couldn't load work order")).not.toBeInTheDocument();
  expect(screen.queryByText('Work order not found')).not.toBeInTheDocument();
  expect(screen.getByRole('status')).toHaveTextContent('Loading work order');

  await act(async () => {
    resolveSibling(makeWorkOrder(23, 'WO-SIBLING'));
  });
  expect(await screen.findByRole('heading', { name: 'WO-SIBLING' })).toBeInTheDocument();
});

it('refreshes the newly opened job after a realtime update that arrived during navigation', async () => {
  jest.useFakeTimers();
  mockedApi.getWorkOrder.mockImplementation((workOrderId: number) =>
    Promise.resolve(makeWorkOrder(workOrderId, workOrderId === 42 ? 'WO-UNIT' : 'WO-SIBLING'))
  );

  try {
    renderDetail();
    expect(await screen.findByRole('heading', { name: 'WO-UNIT' })).toBeInTheDocument();

    const firstSocket = jest.mocked(useWebSocket).mock.calls.at(-1)?.[0];
    expect(firstSocket?.onMessage).toBeDefined();
    await act(async () => {
      firstSocket?.onMessage?.(
        { type: 'work_order_update', data: { work_order_id: 42 } },
        new MessageEvent('message')
      );
    });

    fireEvent.click(screen.getByRole('button', { name: 'Open sibling' }));
    expect(await screen.findByRole('heading', { name: 'WO-SIBLING' })).toBeInTheDocument();

    const siblingLoadsBefore = mockedApi.getWorkOrder.mock.calls.filter(([id]) => id === 23).length;
    const siblingSocket = jest.mocked(useWebSocket).mock.calls.at(-1)?.[0];
    expect(siblingSocket?.onMessage).toBeDefined();
    await act(async () => {
      siblingSocket?.onMessage?.(
        { type: 'work_order_update', data: { work_order_id: 23 } },
        new MessageEvent('message')
      );
      await jest.advanceTimersByTimeAsync(500);
    });

    await waitFor(() => {
      const siblingLoadsAfter = mockedApi.getWorkOrder.mock.calls.filter(([id]) => id === 23).length;
      expect(siblingLoadsAfter).toBeGreaterThan(siblingLoadsBefore);
    });
  } finally {
    jest.useRealTimers();
  }
});
