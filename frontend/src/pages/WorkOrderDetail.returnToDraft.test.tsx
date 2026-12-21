/**
 * WorkOrderDetail — Return to Draft on an unstarted job.
 */

import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import api from '../services/api';
import WorkOrderDetail from './WorkOrderDetail';
import { ToastProvider } from '../components/ui';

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
    startWorkOrder: jest.fn(),
    resumeWorkOrder: jest.fn(),
    releaseWorkOrder: jest.fn(),
    updateWorkOrder: jest.fn(),
    completeWOOperation: jest.fn(),
  },
}));

jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({ user: { id: 1, role: 'supervisor', is_superuser: false }, isAuthenticated: true, isLoading: false }),
}));

jest.mock('../hooks/useWebSocket', () => ({
  useWebSocket: jest.fn(),
}));

jest.mock('../services/realtime', () => ({
  getAccessToken: () => 'test-token',
  buildWsUrl: () => 'ws://localhost/ws/test',
}));

const mockedApi = api as jest.Mocked<typeof api>;

const READY_OP = {
  id: 71,
  work_order_id: 42,
  sequence: 10,
  operation_number: '10',
  name: 'Laser Cut',
  status: 'ready',
  quantity_complete: 0,
  quantity_scrapped: 0,
  estimated_hours: 1,
};

const STARTED_OP = {
  ...READY_OP,
  status: 'in_progress',
  actual_start: '2026-01-02T00:00:00Z',
};

function fixture(operations: unknown[]) {
  return {
    id: 42,
    version: 3,
    work_order_number: 'WO-0042',
    part_id: 100,
    work_order_type: 'production',
    quantity_ordered: 10,
    quantity_complete: 0,
    quantity_scrapped: 0,
    status: 'released',
    priority: 3,
    estimated_hours: 8,
    actual_hours: 0,
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    operations,
  };
}

function renderDetail() {
  return render(
    <ToastProvider>
      <MemoryRouter initialEntries={['/work-orders/42']}>
        <Routes>
          <Route path="/work-orders/:id" element={<WorkOrderDetail />} />
        </Routes>
      </MemoryRouter>
    </ToastProvider>
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  mockedApi.getOperationDetails.mockResolvedValue({ all_operations: [] });
  mockedApi.getMaterialRequirements.mockResolvedValue(null);
  mockedApi.getWorkOrderBlockers.mockResolvedValue([]);
  mockedApi.getActiveUsers.mockResolvedValue([]);
  mockedApi.getUsers.mockResolvedValue([]);
  mockedApi.getDocuments.mockResolvedValue([]);
  mockedApi.getMaterialAllocations.mockResolvedValue([]);
  mockedApi.updateWorkOrder.mockResolvedValue({});
});

it('returns an unstarted released job to draft through the version-gated PUT', async () => {
  mockedApi.getWorkOrder.mockResolvedValue(fixture([READY_OP]));
  renderDetail();
  await screen.findAllByText(/Laser Cut/);

  fireEvent.click(screen.getByRole('button', { name: /return to draft/i }));
  const dialog = await screen.findByRole('dialog');
  fireEvent.click(within(dialog).getByRole('button', { name: /^Return to Draft$/ }));

  await waitFor(() =>
    expect(mockedApi.updateWorkOrder).toHaveBeenCalledWith(42, { status: 'draft', version: 3 })
  );
});

it('hides Return to Draft once an operation has started', async () => {
  mockedApi.getWorkOrder.mockResolvedValue(fixture([STARTED_OP]));
  renderDetail();
  await screen.findAllByText(/Laser Cut/);
  expect(screen.queryByRole('button', { name: /return to draft/i })).not.toBeInTheDocument();
});
