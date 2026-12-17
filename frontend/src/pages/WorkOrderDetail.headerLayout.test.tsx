/**
 * WorkOrderDetail — header action row and KPI strip sizing.
 *
 * The KPI strip used to be `lg:grid-cols-9`: nine fixed columns from 1024px up,
 * whatever the strip's real width or the reader's text size. On a narrower
 * window or with enlarged text each tile shrank to ~110px and the shared
 * MiniStat (`critical-text` = `overflow-wrap: anywhere`) broke labels and values
 * mid-word ("QTY ORDERE D", "Mirat ech"), and the tiles ended up different
 * heights. The action row next to the title did not wrap either, so its buttons
 * squeezed and their labels broke onto two and three lines.
 *
 * jsdom does no layout, so this pins the CLASSES that carry the fix; the actual
 * geometry was checked in a browser at 375 / 768 / 1024 / 1440 / 1920px and at
 * 150% root text (every tile one size, every label and value on one line).
 *  - the strip takes its column count from its own width (auto-fit, 11rem
 *    floor, capped at the strip width) and equal row heights — never a fixed,
 *    viewport-keyed column count;
 *  - the action row wraps, and is `whitespace-nowrap` so no label breaks.
 */

import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Routes, Route } from 'react-router-dom';
import api from '../services/api';
import WorkOrderDetail from './WorkOrderDetail';
import { ToastProvider } from '../components/ui';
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

function makeWorkOrder(): WorkOrder {
  return {
    id: 42,
    version: 3,
    work_order_number: 'WO-0042',
    part_id: 100,
    work_order_type: 'production',
    quantity_ordered: 182,
    quantity_complete: 72,
    quantity_scrapped: 0,
    status: 'in_progress',
    priority: 5,
    estimated_hours: 8,
    actual_hours: 9.02,
    customer_name: 'Miratech',
    customer_po: 'A040347',
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    operations: [],
  };
}

beforeEach(() => {
  jest.clearAllMocks();
  mockedApi.getWorkOrder.mockResolvedValue(makeWorkOrder());
  mockedApi.getOperationDetails.mockResolvedValue({ all_operations: [] });
  mockedApi.getMaterialRequirements.mockResolvedValue(null);
  mockedApi.getWorkOrderBlockers.mockResolvedValue([]);
  mockedApi.getActiveUsers.mockResolvedValue([]);
  mockedApi.getUsers.mockResolvedValue([]);
  mockedApi.getDocuments.mockResolvedValue([]);
  mockedApi.getMaterialAllocations.mockResolvedValue([]);
  mockedApi.getWorkCenters.mockResolvedValue([]);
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
  await screen.findByRole('heading', { name: 'WO-0042' });
}

describe('WorkOrderDetail header layout', () => {
  it('sizes the KPI strip from its own width with one uniform tile size', async () => {
    await renderDetail();
    const strip = screen.getByText('Qty Ordered').closest('div.grid') as HTMLElement;
    expect(strip).not.toBeNull();
    // All nine tiles live in the one strip.
    expect(strip.children).toHaveLength(9);
    expect(strip).toHaveClass('grid-cols-[repeat(auto-fit,minmax(min(11rem,100%),1fr))]', 'auto-rows-fr');
    // No viewport-keyed fixed column count may come back alongside it.
    expect(strip.className).not.toMatch(/\b(?:sm|md|lg|xl|2xl):grid-cols-\d+/);
  });

  it('wraps the action row instead of squeezing the buttons', async () => {
    await renderDetail();
    const row = screen.getByRole('button', { name: 'Print Traveler' }).parentElement as HTMLElement;
    expect(row).toHaveClass('flex', 'flex-wrap', 'whitespace-nowrap', 'gap-2');
    // Every header action shares that cluster. Secondary actions are the compact size.
    for (const name of ['Hold Work Order', 'Complete', 'Duplicate', 'Save as template', 'Delete']) {
      expect(screen.getByRole('button', { name }).parentElement).toBe(row);
    }
    expect(screen.getByRole('button', { name: 'Hold Work Order' })).toHaveClass('btn-sm');
    expect(screen.getByRole('button', { name: 'Print Traveler' })).toHaveClass('btn-sm');
    expect(screen.getByRole('button', { name: 'Complete' })).not.toHaveClass('btn-sm');
  });

  it('shows the detail skeleton instead of a full-page spinner', () => {
    mockedApi.getWorkOrder.mockReturnValue(new Promise(() => undefined));
    mockedApi.getUsers.mockReturnValue(new Promise(() => undefined));
    render(
      <ToastProvider>
        <MemoryRouter initialEntries={['/work-orders/42']}>
          <Routes>
            <Route path="/work-orders/:id" element={<WorkOrderDetail />} />
          </Routes>
        </MemoryRouter>
      </ToastProvider>
    );
    expect(screen.getByTestId('skeleton-detail')).toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveTextContent('Loading work order');
    expect(screen.getByRole('status')).toHaveClass('sr-only');
    expect(document.querySelector('.border-werco-primary')).toBeNull();
  });

  it('prints the work order number in foundry mono ink and keeps a normal job neutral', async () => {
    await renderDetail();
    expect(await screen.findByText('No blockers reported')).toBeInTheDocument();
    const heading = screen.getByRole('heading', { name: 'WO-0042' });
    expect(heading).toHaveClass('font-mono', 'tabular-nums', 'text-fd-ink');
    const badge = heading.parentElement?.querySelector('span');
    expect(badge).toHaveTextContent('in progress');
    expect(badge).toHaveClass('bg-fd-sunken', 'text-fd-body', 'border-fd-line');
    expect(badge?.className ?? '').not.toMatch(/blue|fd-red|fd-amber/);
  });

  it('does not paint a failed blocker load as an unblocked job', async () => {
    mockedApi.getWorkOrder.mockResolvedValue({ ...makeWorkOrder(), due_date: '2099-01-01' });
    mockedApi.getWorkOrderBlockers.mockRejectedValue(new Error('Offline'));
    await renderDetail();
    expect(await screen.findByText(/Could not verify blockers/)).toBeInTheDocument();
    const badge = screen.getByRole('heading', { name: 'WO-0042' }).parentElement?.querySelector('span');
    expect(badge).toHaveTextContent('in progress');
    expect(badge).toHaveTextContent('Blockers could not be verified');
    expect(badge).toHaveClass('text-fd-amber', 'bg-fd-amber/15');
    expect(badge).not.toHaveClass('bg-fd-sunken', 'text-fd-body');
    expect(screen.queryByText('No blockers reported')).not.toBeInTheDocument();
  });

  it('colors an overdue job red', async () => {
    mockedApi.getWorkOrder.mockResolvedValue({ ...makeWorkOrder(), due_date: '2020-01-01' });
    await renderDetail();
    const badge = screen.getByRole('heading', { name: 'WO-0042' }).parentElement?.querySelector('span');
    expect(badge).toHaveClass('text-fd-red', 'bg-fd-red/15');
  });

  it('colors a hold amber', async () => {
    mockedApi.getWorkOrder.mockResolvedValue({ ...makeWorkOrder(), status: 'on_hold', due_date: '2099-01-01' });
    await renderDetail();
    const badge = screen.getByRole('heading', { name: 'WO-0042' }).parentElement?.querySelector('span');
    expect(badge).toHaveTextContent('on hold');
    expect(badge).toHaveClass('text-fd-amber', 'bg-fd-amber/15');
  });

  it('colors an open blocker amber on an otherwise normal job', async () => {
    mockedApi.getWorkOrder.mockResolvedValue({ ...makeWorkOrder(), due_date: '2099-01-01' });
    mockedApi.getWorkOrderBlockers.mockResolvedValue([
      {
        id: 9,
        status: 'open',
        title: 'Material missing',
        severity: 'high',
        category: 'material_missing',
      } as never,
    ]);
    await renderDetail();
    await waitFor(() => {
      const badge = screen.getByRole('heading', { name: 'WO-0042' }).parentElement?.querySelector('span');
      expect(badge).toHaveClass('text-fd-amber', 'bg-fd-amber/15');
    });
    const badge = screen.getByRole('heading', { name: 'WO-0042' }).parentElement?.querySelector('span');
    expect(badge).toHaveTextContent('in progress');
  });
});
