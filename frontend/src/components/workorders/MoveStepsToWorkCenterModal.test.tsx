/**
 * Move steps to work center — the bulk move from the routing editor.
 *
 * Server-GATED and NON-optimistic: the request carries each ticked step's `version` as seen
 * when the dialog opened, the work order is re-read only after the server accepted, and a
 * refusal is shown verbatim with the dialog left open. Fixtures are typed so tsconfig.test.json
 * catches a drifted contract.
 */
import React from 'react';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import api from '../../services/api';
import { ToastProvider } from '../ui';
import RoutingEditor from './RoutingEditor';
import type { OperationsMoveWorkCenterResponse, WorkCenter, WorkOrder, WorkOrderOperation } from '../../types';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: {
    skipOperation: jest.fn(),
    unskipOperation: jest.fn(),
    resequenceOperations: jest.fn(),
    addOperation: jest.fn(),
    updateOperation: jest.fn(),
    getWorkCenters: jest.fn(),
    moveOperationsToWorkCenter: jest.fn(),
  },
}));

const mockedApi = api as jest.Mocked<typeof api>;

function op(overrides: Partial<WorkOrderOperation> = {}): WorkOrderOperation {
  return {
    id: 1,
    version: 1,
    work_order_id: 42,
    work_center_id: 1,
    work_center_name: 'Fit-Up Station #1',
    sequence: 10,
    operation_number: '10',
    name: 'Fit Up',
    setup_time_hours: 0,
    run_time_hours: 1,
    run_time_per_piece: 0,
    actual_setup_hours: 0,
    actual_run_hours: 0,
    status: 'pending',
    quantity_complete: 0,
    quantity_scrapped: 0,
    requires_inspection: false,
    inspection_complete: false,
    created_at: '2026-12-02T00:00:00Z',
    updated_at: '2026-12-02T00:00:00Z',
    ...overrides,
  };
}

const OPERATIONS: WorkOrderOperation[] = [
  op({ id: 11, version: 4, sequence: 10, operation_number: '10', name: 'Skid Fit', status: 'complete' }),
  op({ id: 12, version: 2, sequence: 20, operation_number: '20', name: 'Fit Up', status: 'ready' }),
  op({ id: 13, version: 7, sequence: 30, operation_number: '30', name: 'Weld Out', status: 'pending' }),
  op({ id: 14, version: 3, sequence: 40, operation_number: '40', name: 'Grind', status: 'in_progress' }),
];

function workOrder(overrides: Partial<WorkOrder> = {}): WorkOrder {
  return {
    id: 42,
    version: 3,
    work_order_number: 'WO-20261123-065',
    part_id: 100,
    work_order_type: 'production',
    sequential_operations: true,
    quantity_ordered: 1,
    quantity_complete: 0,
    quantity_scrapped: 0,
    status: 'in_progress',
    priority: 5,
    estimated_hours: 4,
    actual_hours: 0,
    created_at: '2026-12-02T00:00:00Z',
    updated_at: '2026-12-02T00:00:00Z',
    operations: OPERATIONS,
    ...overrides,
  };
}

function workCenter(id: number, name: string): WorkCenter {
  return {
    id,
    version: 1,
    code: `FU-${id}`,
    name,
    work_center_type: 'welding',
    hourly_rate: 80,
    capacity_hours_per_day: 8,
    efficiency_factor: 1,
    is_active: true,
    current_status: 'available',
    created_at: '2026-12-02T00:00:00Z',
  } as WorkCenter;
}

const WORK_CENTERS = [workCenter(1, 'Fit-Up Station #1'), workCenter(2, 'Fit-Up Station #2')];

function moved(ids: number[]): OperationsMoveWorkCenterResponse {
  return { operations: OPERATIONS, moved_operation_ids: ids, unchanged_operation_ids: [] };
}

function renderEditor(onChanged = jest.fn().mockResolvedValue(undefined)) {
  render(
    <ToastProvider>
      <RoutingEditor workOrder={workOrder()} onChanged={onChanged} onClose={jest.fn()} />
    </ToastProvider>
  );
  return { onChanged };
}

async function openDialog() {
  await userEvent.click(screen.getByRole('button', { name: /move steps to work center/i }));
  const dialog = await screen.findByRole('dialog');
  await waitFor(() => expect(within(dialog).getAllByRole('option')).toHaveLength(3));
  return dialog;
}

beforeEach(() => {
  jest.clearAllMocks();
  mockedApi.getWorkCenters.mockResolvedValue(WORK_CENTERS);
});

describe('Move steps to work center', () => {
  it('ticks every not-started step, offers a running step unticked, and locks finished ones', async () => {
    renderEditor();
    const dialog = await openDialog();
    const box = (name: RegExp) => within(dialog).getByRole('checkbox', { name });
    expect(box(/Skid Fit/)).not.toBeChecked();
    expect(box(/Skid Fit/)).toBeDisabled();
    // Partly run: movable (the server refuses only while someone is clocked in) but not pre-ticked.
    expect(box(/Grind/)).not.toBeChecked();
    expect(box(/Grind/)).toBeEnabled();
    expect(box(/Fit Up/)).toBeChecked();
    expect(box(/Weld Out/)).toBeChecked();
    expect(within(dialog).getByRole('button', { name: 'Move 2 steps' })).toBeDisabled();
  });

  it('moves the ticked steps with the versions it was opened with, then re-reads the work order', async () => {
    mockedApi.moveOperationsToWorkCenter.mockResolvedValue(moved([12, 13]));
    const { onChanged } = renderEditor();
    const dialog = await openDialog();
    await userEvent.selectOptions(within(dialog).getByLabelText(/Move to/), '2');
    await userEvent.type(within(dialog).getByLabelText(/Note/), 'Fit-Up #1 is down');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Move 2 steps' }));

    await waitFor(() => expect(mockedApi.moveOperationsToWorkCenter).toHaveBeenCalledTimes(1));
    expect(mockedApi.moveOperationsToWorkCenter).toHaveBeenCalledWith(42, {
      work_center_id: 2,
      operations: [
        { id: 12, version: 2 },
        { id: 13, version: 7 },
      ],
      reason: 'Fit-Up #1 is down',
    });
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(await screen.findByText('Moved 2 steps to Fit-Up Station #2')).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  });

  it('lets a person untick a step and sends only the ticked ones, without a note', async () => {
    mockedApi.moveOperationsToWorkCenter.mockResolvedValue(moved([13]));
    renderEditor();
    const dialog = await openDialog();
    await userEvent.selectOptions(within(dialog).getByLabelText(/Move to/), '2');
    await userEvent.click(within(dialog).getByRole('checkbox', { name: /Fit Up/ }));
    await userEvent.click(within(dialog).getByRole('button', { name: 'Move 1 step' }));
    await waitFor(() =>
      expect(mockedApi.moveOperationsToWorkCenter).toHaveBeenCalledWith(42, {
        work_center_id: 2,
        operations: [{ id: 13, version: 7 }],
      })
    );
  });

  it('does not offer steps already at the chosen work center', async () => {
    renderEditor();
    const dialog = await openDialog();
    await userEvent.selectOptions(within(dialog).getByLabelText(/Move to/), '1');
    expect(within(dialog).getByRole('checkbox', { name: /Weld Out/ })).toBeDisabled();
    expect(within(dialog).getAllByText('Already there').length).toBeGreaterThan(0);
    expect(within(dialog).getByRole('button', { name: 'Move steps' })).toBeDisabled();
  });

  it('shows a refusal verbatim and keeps the dialog open without re-reading', async () => {
    const detail = 'Nothing was moved. These steps cannot change work center: Op 20 (Fit Up): Clock out first';
    mockedApi.moveOperationsToWorkCenter.mockRejectedValue({ response: { status: 409, data: { detail } } });
    const { onChanged } = renderEditor();
    const dialog = await openDialog();
    await userEvent.selectOptions(within(dialog).getByLabelText(/Move to/), '2');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Move 2 steps' }));
    expect(await screen.findByText(detail)).toBeInTheDocument();
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    expect(onChanged).not.toHaveBeenCalled();
  });

  it('re-reads the work order after a stale-version refusal so the retry can succeed', async () => {
    mockedApi.moveOperationsToWorkCenter.mockRejectedValue({
      response: { status: 409, data: { detail: 'Operation was modified by someone else. Refresh and try again.' } },
    });
    const { onChanged } = renderEditor();
    const dialog = await openDialog();
    await userEvent.selectOptions(within(dialog).getByLabelText(/Move to/), '2');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Move 2 steps' }));
    await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
    expect(screen.getByRole('dialog')).toBeInTheDocument();
  });
});
