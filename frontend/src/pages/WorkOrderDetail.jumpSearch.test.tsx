/**
 * Work order detail jump search: find a nest or operation, scroll to it, highlight it.
 * Guards the nest list, CNC PDF button, and that a short routing stays without the box.
 */

import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import api from '../services/api';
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
    listComments: jest.fn().mockResolvedValue([]),
    getWatchState: jest.fn().mockResolvedValue({ watching: false, watcher_count: 0 }),
    getMaterialAllocations: jest.fn(),
    getWorkCenters: jest.fn(),
    downloadDocument: jest.fn(),
    fetchLaserNestDocument: jest.fn(),
    getAIRecommendations: jest.fn(),
  },
}));
jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({ user: { id: 1, role: 'admin', is_superuser: true }, isAuthenticated: true }),
}));
jest.mock('../hooks/useWebSocket', () => ({ useWebSocket: jest.fn() }));
jest.mock('../services/realtime', () => ({ getAccessToken: () => null }));
jest.mock('../components/ui/PdfPreview', () => ({
  __esModule: true,
  default: ({ url, fileName }: { url: string; fileName: string }) => (
    <a href={url} download={fileName}>
      Download PDF
    </a>
  ),
}));

const mockedApi = api as jest.Mocked<typeof api>;

function nestOp(
  id: number,
  nestId: number,
  cnc: string,
  nestName: string,
  extras: Record<string, unknown> = {},
  status = 'ready'
) {
  return {
    id,
    version: 1,
    work_order_id: 42,
    work_center_id: 5,
    work_center_name: 'Laser',
    sequence: id,
    operation_number: `Nest ${id}`,
    name: `Laser Cut - ${nestName}`,
    status,
    quantity_complete: 0,
    quantity_scrapped: 0,
    estimated_hours: 1,
    laser_nest: {
      id: nestId,
      nest_name: nestName,
      cnc_number: cnc,
      cnc_file_name: `${nestName}.nc`,
      planned_runs: 4,
      completed_runs: 0,
      remaining_runs: 4,
      has_document: true,
      document_file_name: `${cnc}-nest.pdf`,
      ...extras,
    },
  };
}

const laserWorkOrder = {
  id: 42,
  version: 1,
  work_order_number: 'WO-0042',
  part_id: null,
  work_order_type: 'laser_cutting',
  quantity_ordered: 8,
  quantity_complete: 0,
  quantity_scrapped: 0,
  status: 'released',
  priority: 3,
  estimated_hours: 1,
  actual_hours: 0,
  created_at: '2026-09-16T12:00:00Z',
  updated_at: '2026-09-16T12:00:00Z',
  operations: [
    nestOp(71, 501, '4101', 'Housing-A', { parts: [{ part_id: 9, part_number: 'PN-HOUSING' }] }),
    nestOp(72, 502, '4102', 'Bracket-L'),
    nestOp(73, 503, '4103', 'Cover-A', { remaining_runs: 0, completed_runs: 4 }, 'complete'),
  ],
};

function productionWorkOrder(opCount: number) {
  return {
    id: 7,
    version: 1,
    work_order_number: 'WO-PRESS',
    part_id: 1,
    work_order_type: 'production',
    quantity_ordered: 1,
    quantity_complete: 0,
    quantity_scrapped: 0,
    status: 'released',
    priority: 3,
    estimated_hours: 1,
    actual_hours: 0,
    created_at: '2026-09-16T12:00:00Z',
    updated_at: '2026-09-16T12:00:00Z',
    operations: Array.from({ length: opCount }, (_, i) => ({
      id: 200 + i,
      version: 1,
      work_order_id: 7,
      sequence: (i + 1) * 10,
      operation_number: String((i + 1) * 10),
      name: i === 3 ? 'Weld housing' : `Step ${i + 1}`,
      status: 'ready',
      quantity_complete: 0,
      quantity_scrapped: 0,
      estimated_hours: 1,
      component_part_number: i === 3 ? 'PN-WELD' : undefined,
    })),
  };
}

function renderDetail(path = '/work-orders/42') {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/work-orders/:id" element={<WorkOrderDetail />} />
      </Routes>
    </MemoryRouter>
  );
}

let scrollIntoView: jest.Mock;

beforeEach(() => {
  jest.clearAllMocks();
  scrollIntoView = jest.fn();
  Element.prototype.scrollIntoView = scrollIntoView;
  mockedApi.getWorkOrder.mockResolvedValue(laserWorkOrder as never);
  mockedApi.getOperationDetails.mockResolvedValue({ all_operations: [] });
  mockedApi.getMaterialRequirements.mockResolvedValue(null);
  mockedApi.getWorkOrderBlockers.mockResolvedValue([]);
  mockedApi.getActiveUsers.mockResolvedValue([]);
  mockedApi.getUsers.mockResolvedValue([]);
  mockedApi.getDocuments.mockResolvedValue([]);
  mockedApi.getMaterialAllocations.mockResolvedValue([]);
  mockedApi.getWorkCenters.mockResolvedValue([]);
  mockedApi.listComments.mockResolvedValue([]);
  mockedApi.getWatchState.mockResolvedValue({ watching: false, watcher_count: 0 });
  mockedApi.getAIRecommendations.mockResolvedValue([]);
  mockedApi.fetchLaserNestDocument.mockResolvedValue('blob:nest');
});

afterEach(() => {
  delete (Element.prototype as Partial<Element>).scrollIntoView;
});

describe('WorkOrderDetail jump search', () => {
  it('finds a nest by name, jumps to it, and keeps the CNC PDF button', async () => {
    renderDetail();
    const input = await screen.findByLabelText('Find a nest or operation');
    fireEvent.change(input, { target: { value: 'Housing-A' } });
    const matches = screen.getByRole('list', { name: 'Matching nests and operations' });
    expect(within(matches).getByRole('button', { name: /4101 · Housing-A/ })).toBeInTheDocument();
    expect(within(matches).queryByRole('button', { name: /4102 · Bracket-L/ })).not.toBeInTheDocument();

    fireEvent.click(within(matches).getByRole('button', { name: /4101 · Housing-A/ }));
    expect(input).toHaveValue('Housing-A');
    expect(screen.queryByRole('list', { name: 'Matching nests and operations' })).not.toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getByTestId('nest-row-501')).toHaveAttribute('data-highlighted', 'true');
    });
    expect(screen.getByTestId('nest-row-502')).not.toHaveAttribute('data-highlighted');
    expect(scrollIntoView).toHaveBeenCalled();

    const list = screen.getByTestId('laser-nest-cut-list');
    expect(within(list).getByRole('button', { name: 'View PDF for CNC# 4101' })).toBeInTheDocument();
    expect(within(list).getByRole('button', { name: 'Open nest PDF for CNC# 4101' })).toBeInTheDocument();
  });

  it('Enter jumps to the first match and Esc clears the search and highlight', async () => {
    renderDetail();
    const input = await screen.findByLabelText('Find a nest or operation');
    fireEvent.change(input, { target: { value: '4102' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    await waitFor(() => {
      expect(screen.getByTestId('nest-row-502')).toHaveAttribute('data-highlighted', 'true');
    });
    fireEvent.keyDown(input, { key: 'Escape' });
    expect(input).toHaveValue('');
    expect(screen.getByTestId('nest-row-502')).not.toHaveAttribute('data-highlighted');
  });

  it('Esc clears after clicking a match, even if focus left the input', async () => {
    renderDetail();
    const input = await screen.findByLabelText('Find a nest or operation');
    fireEvent.change(input, { target: { value: 'Housing-A' } });
    fireEvent.click(
      within(screen.getByRole('list', { name: 'Matching nests and operations' })).getByRole('button', {
        name: /4101 · Housing-A/,
      })
    );
    await waitFor(() => {
      expect(screen.getByTestId('nest-row-501')).toHaveAttribute('data-highlighted', 'true');
    });
    input.blur();
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(input).toHaveValue('');
    expect(screen.getByTestId('nest-row-501')).not.toHaveAttribute('data-highlighted');
  });

  it('jumps to the same finished nest again after its fold was closed', async () => {
    renderDetail();
    const input = await screen.findByLabelText('Find a nest or operation');
    fireEvent.change(input, { target: { value: 'Cover-A' } });
    fireEvent.click(
      within(screen.getByRole('list', { name: 'Matching nests and operations' })).getByRole('button', {
        name: /4103 · Cover-A/,
      })
    );
    expect(await screen.findByTestId('nest-row-503')).toHaveAttribute('data-highlighted', 'true');

    fireEvent.click(screen.getByRole('button', { name: /1 finished nest/ }));
    expect(screen.queryByTestId('nest-row-503')).not.toBeInTheDocument();

    fireEvent.change(input, { target: { value: 'Cover' } });
    fireEvent.change(input, { target: { value: 'Cover-A' } });
    fireEvent.click(
      within(screen.getByRole('list', { name: 'Matching nests and operations' })).getByRole('button', {
        name: /4103 · Cover-A/,
      })
    );
    expect(await screen.findByTestId('nest-row-503')).toHaveAttribute('data-highlighted', 'true');
  });

  it('finds a nest by part number', async () => {
    renderDetail();
    fireEvent.change(await screen.findByLabelText('Find a nest or operation'), { target: { value: 'PN-HOUSING' } });
    const matches = screen.getByRole('list', { name: 'Matching nests and operations' });
    expect(within(matches).getByRole('button', { name: /4101 · Housing-A/ })).toBeInTheDocument();
    expect(within(matches).queryByRole('button', { name: /4102 · Bracket-L/ })).not.toBeInTheDocument();
  });

  it('hides the search on a short routing and shows it when there are many operations', async () => {
    mockedApi.getWorkOrder.mockResolvedValue(productionWorkOrder(2) as never);
    const short = renderDetail('/work-orders/7');
    expect(await screen.findByRole('heading', { name: 'WO-PRESS' })).toBeInTheDocument();
    expect(screen.queryByTestId('wo-jump-search')).not.toBeInTheDocument();
    short.unmount();

    mockedApi.getWorkOrder.mockResolvedValue(productionWorkOrder(5) as never);
    renderDetail('/work-orders/7');
    const input = await screen.findByLabelText('Find an operation');
    fireEvent.change(input, { target: { value: 'PN-WELD' } });
    fireEvent.click(
      within(screen.getByRole('list', { name: 'Matching operations' })).getByRole('button', { name: /Weld housing/ })
    );
    await waitFor(() => {
      expect(document.getElementById('operation-203')).toHaveAttribute('data-highlighted', 'true');
    });
  });
});
