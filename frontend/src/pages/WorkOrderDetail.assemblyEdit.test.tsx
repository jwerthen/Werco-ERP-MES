/**
 * WorkOrderDetail — the inline Assembly editor on a laser nest work order.
 *
 * Matches the Customer / Customer PO picker: pencil, ComboBox, save and cancel.
 * Saving posts POST /laser-nests/{id}/unit on one live nest; the server stamps
 * every live nest on the job. "No assembly" clears. The pencil is hidden from a
 * role that cannot tag a nest.
 */

import React from 'react';
import { act, render, screen, fireEvent, within } from '@testing-library/react';
import { MemoryRouter, Routes, Route } from 'react-router-dom';
import api from '../services/api';
import WorkOrderDetail from './WorkOrderDetail';
import { ToastProvider } from '../components/ui';
import { useWebSocket } from '../hooks/useWebSocket';
import { WorkOrder } from '../types';
import { typeInComboBox } from '../test-utils/comboBox';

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
    getParts: jest.fn(),
    setLaserNestUnit: jest.fn(),
    updateWorkOrder: jest.fn(),
    startWorkOrder: jest.fn(),
    releaseWorkOrder: jest.fn(),
    deleteWorkOrder: jest.fn(),
  },
}));

let mockUser: { id: number; role: string; is_superuser: boolean } = {
  id: 1,
  role: 'admin',
  is_superuser: false,
};

jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({
    user: mockUser,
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

const nestOp = (
  id: number,
  nestId: number,
  cnc: string,
  nestUnits?: Array<{ part_id: number; part_number: string; part_name: string }>
) => ({
  id,
  version: 1,
  work_order_id: 42,
  work_center_id: 5,
  work_center_name: 'Fiber Laser',
  sequence: id,
  operation_number: String(id),
  name: `Laser: ${cnc}`,
  status: 'ready' as const,
  quantity_complete: 0,
  quantity_scrapped: 0,
  estimated_hours: 1,
  laser_nest: {
    id: nestId,
    nest_name: `Sheet ${cnc}`,
    cnc_number: cnc,
    planned_runs: 2,
    completed_runs: 0,
    remaining_runs: 2,
    material: 'A36',
    thickness: '0.250',
    sheet_size: '60 x 120',
    has_document: false,
    nest_units: nestUnits,
  },
});

function makeWorkOrder(overrides: Partial<WorkOrder> = {}): WorkOrder {
  return {
    id: 42,
    version: 3,
    work_order_number: 'WO-0042',
    part_id: null,
    work_order_type: 'laser_cutting',
    quantity_ordered: 4,
    quantity_complete: 0,
    quantity_scrapped: 0,
    status: 'released',
    priority: 3,
    estimated_hours: 0,
    actual_hours: 0,
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    operations: [nestOp(71, 501, '07348'), nestOp(72, 502, '07347')],
    ...overrides,
  } as WorkOrder;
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

async function openAssemblyEditor(name: string = 'Add assembly') {
  renderDetail();
  fireEvent.click(await screen.findByRole('button', { name }));
  return (await screen.findByRole('combobox', { name: 'Assembly' })) as HTMLInputElement;
}

async function pick(input: HTMLElement, query: string, option: string) {
  const list = typeInComboBox(input, query);
  fireEvent.click(within(list).getByRole('option', { name: option }));
}

async function clickSave() {
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: 'Save assembly' }));
  });
}

beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { id: 1, role: 'admin', is_superuser: false };

  mockedApi.getWorkOrder.mockResolvedValue(makeWorkOrder());
  mockedApi.getOperationDetails.mockResolvedValue({ all_operations: [] });
  mockedApi.getMaterialRequirements.mockResolvedValue({
    work_order_id: 42,
    work_order_number: 'WO-0042',
    quantity_ordered: 4,
    has_bom: false,
    materials: [],
  });
  mockedApi.getWorkOrderBlockers.mockResolvedValue([]);
  mockedApi.getActiveUsers.mockResolvedValue([]);
  mockedApi.getUsers.mockResolvedValue([]);
  mockedApi.getDocuments.mockResolvedValue([]);
  mockedApi.getMaterialAllocations.mockResolvedValue([]);
  mockedApi.getWorkCenters.mockResolvedValue([]);
  mockedApi.getParts.mockResolvedValue([
    { id: 90, part_number: 'ASM-100', name: 'Panel assembly' },
    { id: 91, part_number: 'ASM-200', name: 'Bracket assembly' },
  ] as never);
  mockedApi.setLaserNestUnit.mockResolvedValue({} as never);
});

describe('WorkOrderDetail inline assembly edit', () => {
  it('shows one Assembly picker on a laser nest work order and saves through the nest unit verb', async () => {
    const input = await openAssemblyEditor();
    expect(mockedApi.getParts).toHaveBeenCalledWith({
      part_type: 'assembly',
      active_only: true,
      top_level_only: true,
      limit: 500,
    });

    await pick(input, 'panel', 'ASM-100 — Panel assembly');
    await clickSave();

    expect(mockedApi.setLaserNestUnit).toHaveBeenCalledTimes(1);
    expect(mockedApi.setLaserNestUnit).toHaveBeenCalledWith(501, 90);
    expect(await screen.findByText('Assembly saved for this laser work order.')).toBeInTheDocument();
  });

  it('offers Edit assembly when the job already has one, and can change it', async () => {
    mockedApi.getWorkOrder.mockResolvedValue(
      makeWorkOrder({
        nest_units: [{ part_id: 90, part_number: 'ASM-100', part_name: 'Panel assembly' }],
      })
    );
    const input = await openAssemblyEditor('Edit assembly');
    await pick(input, 'bracket', 'ASM-200 — Bracket assembly');
    await clickSave();
    expect(mockedApi.setLaserNestUnit).toHaveBeenCalledWith(501, 91);
  });

  it('clears the assembly with null when "No assembly" is picked', async () => {
    mockedApi.getWorkOrder.mockResolvedValue(
      makeWorkOrder({
        nest_units: [{ part_id: 90, part_number: 'ASM-100', part_name: 'Panel assembly' }],
      })
    );
    const input = await openAssemblyEditor('Edit assembly');
    await pick(input, '', 'No assembly');
    await clickSave();
    expect(mockedApi.setLaserNestUnit).toHaveBeenCalledWith(501, null);
    expect(await screen.findByText('Assembly cleared for this laser work order.')).toBeInTheDocument();
  });

  it('hides the pencil from a role that cannot tag a nest assembly', async () => {
    mockUser = { id: 2, role: 'operator', is_superuser: false };
    renderDetail();
    expect(await screen.findAllByText('WO-0042')).not.toHaveLength(0);
    expect(screen.queryByRole('button', { name: /^(Edit|Add) assembly$/ })).not.toBeInTheDocument();
    expect(screen.getAllByText('No assembly').length).toBeGreaterThan(0);
  });

  it('opens the Assembly tile editor from a nest-row Set assembly action', async () => {
    const scrollIntoView = jest.fn();
    HTMLElement.prototype.scrollIntoView = scrollIntoView;
    const focus = jest.spyOn(HTMLElement.prototype, 'focus');
    renderDetail();
    fireEvent.click(await screen.findByRole('button', { name: 'More for CNC# 07348' }));
    fireEvent.click(await screen.findByTestId('set-nest-assembly'));
    const combo = await screen.findByRole('combobox', { name: 'Assembly' });
    expect(scrollIntoView).toHaveBeenCalled();
    expect(focus).toHaveBeenCalledWith({ preventScroll: true });
    expect(combo).toHaveFocus();
    focus.mockRestore();
  });

  it('hides nest-row Set assembly on a non-laser work order that still shows nests', async () => {
    mockedApi.getWorkOrder.mockResolvedValue(makeWorkOrder({ work_order_type: 'production' }));
    renderDetail();
    fireEvent.click(await screen.findByRole('button', { name: 'More for CNC# 07348' }));
    expect(await screen.findByTitle('Edit nest')).toBeInTheDocument();
    expect(screen.queryByTestId('set-nest-assembly')).not.toBeInTheDocument();
    expect(screen.queryByTestId('set-work-order-assembly')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^(Edit|Add) assembly$/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('combobox', { name: 'Assembly' })).not.toBeInTheDocument();
  });

  it('raises the conflict dialog when a concurrent change leaves the first unit in place', async () => {
    mockedApi.getWorkOrder.mockResolvedValue(
      makeWorkOrder({
        nest_units: [{ part_id: 90, part_number: 'ASM-100', part_name: 'Panel assembly' }],
      })
    );
    const input = await openAssemblyEditor('Edit assembly');
    await pick(input, 'bracket', 'ASM-200 — Bracket assembly');

    jest.useFakeTimers();
    try {
      mockedApi.getWorkOrder.mockResolvedValue(
        makeWorkOrder({
          version: 7,
          nest_units: [
            { part_id: 90, part_number: 'ASM-100', part_name: 'Panel assembly' },
            { part_id: 91, part_number: 'ASM-200', part_name: 'Bracket assembly' },
          ],
        })
      );
      const options = jest.mocked(useWebSocket).mock.calls.at(-1)?.[0];
      expect(options?.onMessage).toBeDefined();
      await act(async () => {
        options?.onMessage?.({ type: 'work_order_update', data: { work_order_id: 42 } }, new MessageEvent('message'));
        await jest.advanceTimersByTimeAsync(500);
      });
      await clickSave();
    } finally {
      jest.useRealTimers();
    }

    expect(mockedApi.setLaserNestUnit).not.toHaveBeenCalled();
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('Assembly changed by someone else')).toBeInTheDocument();
  });

  it('raises the conflict dialog when one nest is retagged and the job union stays the same', async () => {
    const panel = { part_id: 90, part_number: 'ASM-100', part_name: 'Panel assembly' };
    const bracket = { part_id: 91, part_number: 'ASM-200', part_name: 'Bracket assembly' };
    mockedApi.getWorkOrder.mockResolvedValue(
      makeWorkOrder({
        nest_units: [panel, bracket],
        operations: [
          nestOp(71, 501, '07348', [panel]),
          nestOp(72, 502, '07347', [panel, bracket]),
        ] as WorkOrder['operations'],
      })
    );
    const input = await openAssemblyEditor('Edit assembly');
    await pick(input, 'bracket', 'ASM-200 — Bracket assembly');

    jest.useFakeTimers();
    try {
      mockedApi.getWorkOrder.mockResolvedValue(
        makeWorkOrder({
          version: 7,
          nest_units: [panel, bracket],
          operations: [
            nestOp(71, 501, '07348', [bracket]),
            nestOp(72, 502, '07347', [panel, bracket]),
          ] as WorkOrder['operations'],
        })
      );
      const options = jest.mocked(useWebSocket).mock.calls.at(-1)?.[0];
      expect(options?.onMessage).toBeDefined();
      await act(async () => {
        options?.onMessage?.({ type: 'work_order_update', data: { work_order_id: 42 } }, new MessageEvent('message'));
        await jest.advanceTimersByTimeAsync(500);
      });
      await clickSave();
    } finally {
      jest.useRealTimers();
    }

    expect(mockedApi.setLaserNestUnit).not.toHaveBeenCalled();
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('Assembly changed by someone else')).toBeInTheDocument();
  });

  it('ignores a late assembly-list failure from an earlier edit', async () => {
    let rejectFirst: (reason?: unknown) => void = () => undefined;
    mockedApi.getParts
      .mockImplementationOnce(
        () =>
          new Promise((_, reject) => {
            rejectFirst = reject;
          })
      )
      .mockResolvedValueOnce([
        { id: 90, part_number: 'ASM-100', name: 'Panel assembly' },
        { id: 91, part_number: 'ASM-200', name: 'Bracket assembly' },
      ] as never);

    renderDetail();
    fireEvent.click(await screen.findByRole('button', { name: 'Add assembly' }));
    fireEvent.click(screen.getByRole('button', { name: 'Cancel assembly edit' }));
    fireEvent.click(screen.getByRole('button', { name: 'Add assembly' }));
    expect(await screen.findByRole('combobox', { name: 'Assembly' })).toBeInTheDocument();

    await act(async () => {
      rejectFirst(new Error('late'));
    });

    expect(screen.queryByText('Could not load assemblies.')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Save assembly' })).not.toBeDisabled();
  });

  it('keeps an already tagged sub-assembly visible so it can be changed to a main assembly', async () => {
    mockedApi.getWorkOrder.mockResolvedValue(
      makeWorkOrder({
        nest_units: [
          {
            part_id: 77,
            part_number: 'M3-80S-70S-30PF-J-DOOR-SUP-LH',
            part_name: 'Door support LH',
          },
        ],
      })
    );
    const input = await openAssemblyEditor('Edit assembly');
    fireEvent.click(input);
    expect(
      await screen.findByRole('option', { name: 'M3-80S-70S-30PF-J-DOOR-SUP-LH — Door support LH' })
    ).toBeInTheDocument();
    await pick(input, 'panel', 'ASM-100 — Panel assembly');
    await clickSave();
    expect(mockedApi.setLaserNestUnit).toHaveBeenCalledWith(501, 90);
  });
});
