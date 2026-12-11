import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import api from '../services/api';
import WorkOrderDetail from './WorkOrderDetail';

/*
 * Who sees the work order's "Upload PDF" / "Attach Existing PDF" panel. Owner decision 2026-12-10:
 * the per-user Engineering grant also attaches a document to a work order
 * (POST /documents/{id}/attach-work-order, and work_order_id on a fresh upload). The laser-nest
 * PDF attach keeps its own route gate (Admin / Manager / Quality), so a grantee does not get it.
 */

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
    attachDocumentToWorkOrder: jest.fn(),
  },
}));

let mockUser: Record<string, unknown> = { id: 1, role: 'admin' };
jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({ user: mockUser, isAuthenticated: true }),
}));
jest.mock('../hooks/useWebSocket', () => ({ useWebSocket: jest.fn() }));
jest.mock('../services/realtime', () => ({ getAccessToken: () => null }));

const mockedApi = api as jest.Mocked<typeof api>;
const unassigned = {
  id: 301,
  title: 'Fictional bracket drawing',
  file_name: 'fictional-bracket.pdf',
  document_number: 'DRA-301',
  revision: 'A',
  document_type: 'drawing',
  mime_type: 'application/pdf',
  status: 'released',
  file_size: 1024,
  work_order_id: null,
  created_at: '2026-12-10T12:00:00Z',
};
const operation = {
  id: 71,
  version: 1,
  work_order_id: 42,
  work_center_id: 5,
  work_center_name: 'Laser',
  sequence: 10,
  operation_number: '10',
  name: 'Laser nest',
  status: 'ready',
  quantity_complete: 0,
  quantity_scrapped: 0,
  estimated_hours: 1,
  laser_nest: {
    id: 501,
    nest_name: 'Sheet 1',
    cnc_number: '06606',
    planned_runs: 3,
    completed_runs: 0,
    remaining_runs: 3,
    has_document: false,
  },
};

function renderDetail() {
  return render(
    <MemoryRouter initialEntries={['/work-orders/42']}>
      <Routes>
        <Route path="/work-orders/:id" element={<WorkOrderDetail />} />
      </Routes>
    </MemoryRouter>
  );
}

beforeEach(() => {
  jest.resetAllMocks();
  mockedApi.getWorkOrder.mockResolvedValue({
    id: 42,
    version: 1,
    work_order_number: 'WO-0042',
    part_id: null,
    work_order_type: 'laser_cutting',
    quantity_ordered: 3,
    quantity_complete: 0,
    quantity_scrapped: 0,
    status: 'released',
    priority: 3,
    estimated_hours: 1,
    actual_hours: 0,
    created_at: '2026-12-10T12:00:00Z',
    updated_at: '2026-12-10T12:00:00Z',
    operations: [operation],
  });
  mockedApi.getOperationDetails.mockResolvedValue({ all_operations: [] });
  mockedApi.getMaterialRequirements.mockResolvedValue(null);
  mockedApi.getWorkOrderBlockers.mockResolvedValue([]);
  mockedApi.getActiveUsers.mockResolvedValue([]);
  mockedApi.getUsers.mockResolvedValue([]);
  mockedApi.getMaterialAllocations.mockResolvedValue([]);
  mockedApi.getWorkCenters.mockResolvedValue([]);
  mockedApi.listComments.mockResolvedValue([]);
  mockedApi.getWatchState.mockResolvedValue({ watching: false, watcher_count: 0 });
  mockedApi.getDocuments.mockImplementation(async params => (params?.work_order_id ? [] : [unassigned]));
  mockedApi.attachDocumentToWorkOrder.mockResolvedValue({ ...unassigned, work_order_id: 42 });
});

it.each(['supervisor', 'operator', 'viewer'])(
  'a %s holding the Engineering grant gets the work-order PDF panel but not the nest attach',
  async role => {
    mockUser = { id: 2, role, engineering_authorized: true, is_active: true };
    renderDetail();
    expect(await screen.findByRole('heading', { name: 'Attach Existing PDF' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Upload PDF' })).toBeInTheDocument();
    expect(screen.queryByLabelText('Attach nest PDF')).not.toBeInTheDocument();

    const select = await screen.findByDisplayValue('Select unassigned PDF');
    await screen.findByRole('option', { name: /Fictional bracket drawing/ });
    fireEvent.change(select, { target: { value: '301' } });
    fireEvent.click(screen.getByRole('button', { name: 'Attach PDF' }));
    await waitFor(() => expect(mockedApi.attachDocumentToWorkOrder).toHaveBeenCalledWith(301, 42));
  }
);

it.each(['supervisor', 'operator', 'viewer'])('a %s without the grant gets no work-order PDF panel', async role => {
  mockUser = { id: 3, role, engineering_authorized: false, is_active: true };
  renderDetail();
  expect(await screen.findByRole('heading', { name: 'Attached PDFs' })).toBeInTheDocument();
  expect(screen.queryByRole('heading', { name: 'Attach Existing PDF' })).not.toBeInTheDocument();
  expect(screen.queryByRole('heading', { name: 'Upload PDF' })).not.toBeInTheDocument();
});

it('a deactivated grantee gets no work-order PDF panel', async () => {
  mockUser = { id: 4, role: 'operator', engineering_authorized: true, is_active: false };
  renderDetail();
  expect(await screen.findByRole('heading', { name: 'Attached PDFs' })).toBeInTheDocument();
  expect(screen.queryByRole('heading', { name: 'Attach Existing PDF' })).not.toBeInTheDocument();
});

it('Quality keeps both the work-order PDF panel and the nest attach', async () => {
  mockUser = { id: 5, role: 'quality' };
  renderDetail();
  expect(await screen.findByRole('heading', { name: 'Attach Existing PDF' })).toBeInTheDocument();
  expect(screen.getByLabelText('Attach nest PDF')).toBeInTheDocument();
});
