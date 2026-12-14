/**
 * WorkOrderDetail — "Change part" (POST /work-orders/{id}/change-part).
 *
 * Pins the detail-page half of the contract:
 *   - offered only to ADMIN / MANAGER (require_role on the route), and only on a
 *     draft / released job that builds a part (not a laser nest pool);
 *   - picking a part runs the BULK route as a dry run for this one id, and the
 *     rebuild checkbox re-runs it; warnings and blockers render verbatim;
 *   - Confirm is disabled while the preview loads, while blocked, and while the
 *     reason is blank;
 *   - Confirm sends the work order's current version through the single route,
 *     toasts (warning when the answer carried warnings) and re-reads the job;
 *   - a refusal's structured `{message, blockers}` detail renders as text + list;
 *   - the record-correction checkbox is Admin-only, sends `correct_recorded_work`
 *     on the dry run and the commit, disables rebuild, and is locked on for an
 *     in-progress job (the only way an Admin is offered Change part there).
 *
 * Part numbers and names are fictional (public repo).
 */

import React from 'react';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Routes, Route } from 'react-router-dom';
import api from '../services/api';
import WorkOrderDetail from './WorkOrderDetail';
import { ToastProvider } from '../components/ui';
import type {
  Part,
  WorkOrder,
  WorkOrderBulkChangePartResponse,
  WorkOrderChangePartResponse,
  WorkOrderChangePartWarning,
} from '../types';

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
    getAIRecommendations: jest.fn(),
    getScrapReasonCodes: jest.fn(),
    getParts: jest.fn(),
    changeWorkOrderPart: jest.fn(),
    bulkChangeWorkOrderPart: jest.fn(),
    updateWorkOrder: jest.fn(),
    releaseWorkOrder: jest.fn(),
    deleteWorkOrder: jest.fn(),
  },
}));

let mockUser: { id: number; role: string; is_superuser: boolean } = { id: 1, role: 'manager', is_superuser: false };

jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({ user: mockUser, isAuthenticated: true, isLoading: false }),
}));
jest.mock('../hooks/useWebSocket', () => ({ useWebSocket: jest.fn() }));
jest.mock('../services/realtime', () => ({
  getAccessToken: () => 'test-token',
  buildWsUrl: () => 'ws://localhost/ws/test',
}));

const mockedApi = api as jest.Mocked<typeof api>;

function makePart(overrides: Partial<Part> = {}): Part {
  return {
    id: 100,
    version: 1,
    part_number: 'BRK-1000',
    revision: 'A',
    name: 'Mounting bracket',
    part_type: 'manufactured',
    unit_of_measure: 'each',
    standard_cost: 0,
    is_critical: false,
    requires_inspection: false,
    backflush_components: false,
    is_active: true,
    status: 'active',
    created_at: '2026-12-01T00:00:00Z',
    updated_at: '2026-12-01T00:00:00Z',
    ...overrides,
  };
}

const CURRENT_PART = makePart();
const NEW_PART = makePart({ id: 200, part_number: 'BRK-2000', name: 'Wide bracket' });
const ASSEMBLY = makePart({ id: 300, part_number: 'ASM-3000', name: 'Frame assembly', part_type: 'assembly' });

function makeWorkOrder(overrides: Partial<WorkOrder> = {}): WorkOrder {
  return {
    id: 42,
    version: 7,
    work_order_number: 'WO-20261214-001',
    part_id: 100,
    work_order_type: 'production',
    quantity_ordered: 4,
    quantity_complete: 0,
    quantity_scrapped: 0,
    status: 'released',
    priority: 3,
    estimated_hours: 0,
    actual_hours: 0,
    created_at: '2026-12-01T00:00:00Z',
    updated_at: '2026-12-01T00:00:00Z',
    operations: [],
    ...overrides,
  };
}

function preview(
  opts: {
    blockers?: string[];
    warnings?: WorkOrderChangePartWarning[];
    targetWarnings?: WorkOrderChangePartWarning[];
  } = {}
): WorkOrderBulkChangePartResponse {
  const blockers = opts.blockers ?? [];
  return {
    dry_run: true,
    new_part_id: NEW_PART.id,
    new_part_number: NEW_PART.part_number,
    warnings: opts.targetWarnings ?? [],
    results: [
      {
        work_order_id: 42,
        work_order_number: 'WO-20261214-001',
        old_part_id: 100,
        old_part_number: 'BRK-1000',
        eligible: blockers.length === 0,
        blockers,
        warnings: opts.warnings ?? [],
        changed: false,
      },
    ],
    eligible_count: blockers.length === 0 ? 1 : 0,
    blocked_count: blockers.length === 0 ? 0 : 1,
    changed_count: 0,
  };
}

function changed(warnings: WorkOrderChangePartWarning[] = []): WorkOrderChangePartResponse {
  return {
    work_order: makeWorkOrder({ part_id: 200, version: 8 }),
    old_part_id: 100,
    old_part_number: 'BRK-1000',
    new_part_id: 200,
    new_part_number: 'BRK-2000',
    old_bom_id: 5,
    new_bom_id: null,
    operations_rebuilt: false,
    warnings,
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

async function loaded() {
  await screen.findByRole('heading', { name: 'Operations / Routing' });
}

async function openDialog(user: ReturnType<typeof userEvent.setup>) {
  await loaded();
  await user.click(screen.getByRole('button', { name: 'Change part' }));
  const dialog = await screen.findByRole('dialog');
  // Parts load on open.
  await waitFor(() => expect(within(dialog).getByRole('combobox')).toBeEnabled());
  return dialog;
}

async function pickPart(user: ReturnType<typeof userEvent.setup>, dialog: HTMLElement, text: string) {
  await user.click(within(dialog).getByRole('combobox'));
  await user.type(within(dialog).getByRole('combobox'), text);
  await user.click(await screen.findByRole('option', { name: new RegExp(text) }));
}

const confirmButton = (dialog: HTMLElement) => within(dialog).getByRole('button', { name: 'Confirm change' });

beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { id: 1, role: 'manager', is_superuser: false };
  mockedApi.getWorkOrder.mockResolvedValue(makeWorkOrder());
  mockedApi.getOperationDetails.mockResolvedValue({ all_operations: [] });
  mockedApi.getMaterialRequirements.mockResolvedValue(null);
  mockedApi.getWorkOrderBlockers.mockResolvedValue([]);
  mockedApi.getActiveUsers.mockResolvedValue([]);
  mockedApi.getUsers.mockResolvedValue([]);
  mockedApi.getDocuments.mockResolvedValue([]);
  mockedApi.getMaterialAllocations.mockResolvedValue([]);
  mockedApi.getWorkCenters.mockResolvedValue([]);
  mockedApi.getAIRecommendations.mockResolvedValue([]);
  mockedApi.getScrapReasonCodes.mockResolvedValue([]);
  mockedApi.getParts.mockResolvedValue([CURRENT_PART, NEW_PART, ASSEMBLY]);
  mockedApi.bulkChangeWorkOrderPart.mockResolvedValue(preview());
});

describe('Change part — who and where', () => {
  it.each(['admin', 'manager'])('is offered to %s on a released work order', async role => {
    mockUser = { id: 1, role, is_superuser: false };
    renderDetail();
    await loaded();
    expect(screen.getByRole('button', { name: 'Change part' })).toBeInTheDocument();
  });

  it.each(['supervisor', 'operator', 'quality', 'viewer'])('is hidden from %s', async role => {
    mockUser = { id: 1, role, is_superuser: false };
    renderDetail();
    await loaded();
    expect(screen.queryByRole('button', { name: 'Change part' })).not.toBeInTheDocument();
  });

  it.each(['in_progress', 'on_hold', 'complete'] as const)(
    'is hidden from a manager on a %s work order',
    async status => {
      mockedApi.getWorkOrder.mockResolvedValue(makeWorkOrder({ status }));
      renderDetail();
      await loaded();
      expect(screen.queryByRole('button', { name: 'Change part' })).not.toBeInTheDocument();
    }
  );

  it.each(['on_hold', 'complete'] as const)('is hidden from an admin on a %s work order', async status => {
    mockUser = { id: 1, role: 'admin', is_superuser: false };
    mockedApi.getWorkOrder.mockResolvedValue(makeWorkOrder({ status }));
    renderDetail();
    await loaded();
    expect(screen.queryByRole('button', { name: 'Change part' })).not.toBeInTheDocument();
  });

  it('is offered to an admin on an in-progress work order', async () => {
    mockUser = { id: 1, role: 'admin', is_superuser: false };
    mockedApi.getWorkOrder.mockResolvedValue(makeWorkOrder({ status: 'in_progress' }));
    renderDetail();
    await loaded();
    expect(screen.getByRole('button', { name: 'Change part' })).toBeInTheDocument();
  });

  it('is hidden on a laser nest work order', async () => {
    mockedApi.getWorkOrder.mockResolvedValue(makeWorkOrder({ work_order_type: 'laser_cutting', part_id: null }));
    renderDetail();
    await loaded();
    expect(screen.queryByRole('button', { name: 'Change part' })).not.toBeInTheDocument();
  });
});

describe('Change part — the dialog', () => {
  it('offers active manufactured and assembly parts, never the current part', async () => {
    const user = userEvent.setup();
    renderDetail();
    const dialog = await openDialog(user);
    expect(mockedApi.getParts).toHaveBeenCalledWith(
      expect.objectContaining({ item_group: 'engineering', active_only: true })
    );
    await user.click(within(dialog).getByRole('combobox'));
    expect(await screen.findByRole('option', { name: /BRK-2000/ })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: /ASM-3000/ })).toBeInTheDocument();
    expect(screen.queryByRole('option', { name: /BRK-1000/ })).not.toBeInTheDocument();
    expect(within(dialog).getByText(/BRK-1000 rev A/)).toBeInTheDocument();
  });

  it('dry-runs on pick and on the rebuild toggle, with this one id', async () => {
    const user = userEvent.setup();
    renderDetail();
    const dialog = await openDialog(user);
    expect(mockedApi.bulkChangeWorkOrderPart).not.toHaveBeenCalled();
    await pickPart(user, dialog, 'BRK-2000');
    await waitFor(() => expect(mockedApi.bulkChangeWorkOrderPart).toHaveBeenCalledTimes(1));
    expect(mockedApi.bulkChangeWorkOrderPart).toHaveBeenLastCalledWith(
      expect.objectContaining({ work_order_ids: [42], new_part_id: 200, rebuild_operations: false, dry_run: true })
    );
    expect(within(dialog).getByText(/existing operations on this work order are kept/)).toBeInTheDocument();
    await user.click(within(dialog).getByRole('checkbox', { name: /Rebuild operations from new part routing/ }));
    await waitFor(() => expect(mockedApi.bulkChangeWorkOrderPart).toHaveBeenCalledTimes(2));
    expect(mockedApi.bulkChangeWorkOrderPart).toHaveBeenLastCalledWith(
      expect.objectContaining({ work_order_ids: [42], new_part_id: 200, rebuild_operations: true, dry_run: true })
    );
    expect(mockedApi.changeWorkOrderPart).not.toHaveBeenCalled();
  });

  it('requires a reason, and is disabled while the preview loads', async () => {
    let resolvePreview: (value: WorkOrderBulkChangePartResponse) => void = () => {};
    mockedApi.bulkChangeWorkOrderPart.mockReturnValue(
      new Promise(resolve => {
        resolvePreview = resolve;
      })
    );
    const user = userEvent.setup();
    renderDetail();
    const dialog = await openDialog(user);
    expect(confirmButton(dialog)).toBeDisabled();
    await pickPart(user, dialog, 'BRK-2000');
    await user.type(within(dialog).getByRole('textbox', { name: /Reason/ }), 'Customer revised the drawing');
    // Still loading the preview.
    expect(confirmButton(dialog)).toBeDisabled();
    resolvePreview(preview());
    await waitFor(() => expect(confirmButton(dialog)).toBeEnabled());
    // Blank (whitespace-only) reason disables it again.
    await user.clear(within(dialog).getByRole('textbox', { name: /Reason/ }));
    await user.type(within(dialog).getByRole('textbox', { name: /Reason/ }), '   ');
    expect(confirmButton(dialog)).toBeDisabled();
  });

  it('shows the dry run warnings and keeps Confirm enabled', async () => {
    mockedApi.bulkChangeWorkOrderPart.mockResolvedValue(
      preview({
        warnings: [{ code: 'uom_differs', message: 'BRK-2000 is stocked in ft; BRK-1000 in each.' }],
        targetWarnings: [{ code: 'no_active_bom', message: 'BRK-2000 has no active BOM.' }],
      })
    );
    const user = userEvent.setup();
    renderDetail();
    const dialog = await openDialog(user);
    await pickPart(user, dialog, 'BRK-2000');
    const warnings = await within(dialog).findByTestId('change-part-warnings');
    expect(warnings).toHaveTextContent('BRK-2000 is stocked in ft; BRK-1000 in each.');
    expect(warnings).toHaveTextContent('BRK-2000 has no active BOM.');
    await user.type(within(dialog).getByRole('textbox', { name: /Reason/ }), 'Engineering change');
    expect(confirmButton(dialog)).toBeEnabled();
  });

  it('shows the blockers and disables Confirm while blocked', async () => {
    mockedApi.bulkChangeWorkOrderPart.mockResolvedValue(
      preview({ blockers: ['Operation 10 has recorded work', 'Material is tied to this work order'] })
    );
    const user = userEvent.setup();
    renderDetail();
    const dialog = await openDialog(user);
    await pickPart(user, dialog, 'BRK-2000');
    const blockers = await within(dialog).findByTestId('change-part-blockers');
    expect(blockers).toHaveTextContent('Operation 10 has recorded work');
    expect(blockers).toHaveTextContent('Material is tied to this work order');
    await user.type(within(dialog).getByRole('textbox', { name: /Reason/ }), 'Engineering change');
    expect(confirmButton(dialog)).toBeDisabled();
  });

  it('confirms with the current version, toasts and re-reads the work order', async () => {
    mockedApi.changeWorkOrderPart.mockResolvedValue(changed());
    const user = userEvent.setup();
    renderDetail();
    const dialog = await openDialog(user);
    await pickPart(user, dialog, 'BRK-2000');
    await user.type(within(dialog).getByRole('textbox', { name: /Reason/ }), '  Customer revised the drawing  ');
    await waitFor(() => expect(confirmButton(dialog)).toBeEnabled());
    const readsBefore = mockedApi.getWorkOrder.mock.calls.length;
    await user.click(confirmButton(dialog));
    await waitFor(() => expect(mockedApi.changeWorkOrderPart).toHaveBeenCalledTimes(1));
    expect(mockedApi.changeWorkOrderPart).toHaveBeenCalledWith(42, {
      version: 7,
      new_part_id: 200,
      reason: 'Customer revised the drawing',
      rebuild_operations: false,
    });
    const toast = await screen.findByText(/WO-20261214-001 now builds BRK-2000 \(was BRK-1000\)\./);
    expect(toast.closest('[role="status"]')).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    await waitFor(() => expect(mockedApi.getWorkOrder.mock.calls.length).toBeGreaterThan(readsBefore));
  });

  it('uses a warning toast when the change carried warnings', async () => {
    mockedApi.changeWorkOrderPart.mockResolvedValue(
      changed([{ code: 'no_active_bom', message: 'BRK-2000 has no active BOM.' }])
    );
    const user = userEvent.setup();
    renderDetail();
    const dialog = await openDialog(user);
    await pickPart(user, dialog, 'BRK-2000');
    await user.type(within(dialog).getByRole('textbox', { name: /Reason/ }), 'Engineering change');
    await waitFor(() => expect(confirmButton(dialog)).toBeEnabled());
    await user.click(confirmButton(dialog));
    const toast = await screen.findByText(/now builds BRK-2000.*BRK-2000 has no active BOM\./);
    expect(toast.closest('[role="alert"]')).toBeInTheDocument();
  });

  it('renders a 409 {message, blockers} detail and stays open', async () => {
    mockedApi.changeWorkOrderPart.mockRejectedValue({
      response: {
        status: 409,
        data: {
          detail: {
            message: "This work order's part cannot be changed",
            blockers: ['Operation 20 has recorded work'],
          },
        },
      },
    });
    const user = userEvent.setup();
    renderDetail();
    const dialog = await openDialog(user);
    await pickPart(user, dialog, 'BRK-2000');
    await user.type(within(dialog).getByRole('textbox', { name: /Reason/ }), 'Engineering change');
    await waitFor(() => expect(confirmButton(dialog)).toBeEnabled());
    await user.click(confirmButton(dialog));
    const error = await within(dialog).findByTestId('change-part-error');
    expect(error).toHaveTextContent("This work order's part cannot be changed");
    expect(within(error).getByText('Operation 20 has recorded work')).toBeInTheDocument();
    expect(screen.getByRole('dialog')).toBeInTheDocument();
  });

  it('renders a plain-string refusal verbatim', async () => {
    mockedApi.changeWorkOrderPart.mockRejectedValue({
      response: { status: 409, data: { detail: 'This work order was changed by someone else. Reload and try again.' } },
    });
    const user = userEvent.setup();
    renderDetail();
    const dialog = await openDialog(user);
    await pickPart(user, dialog, 'BRK-2000');
    await user.type(within(dialog).getByRole('textbox', { name: /Reason/ }), 'Engineering change');
    await waitFor(() => expect(confirmButton(dialog)).toBeEnabled());
    await user.click(confirmButton(dialog));
    expect(await within(dialog).findByTestId('change-part-error')).toHaveTextContent(
      'This work order was changed by someone else. Reload and try again.'
    );
  });
});

describe('Change part — record correction', () => {
  const correctionBox = (dialog: HTMLElement) =>
    within(dialog).getByRole('checkbox', { name: /correct the part number only/ });
  const rebuildBox = (dialog: HTMLElement) =>
    within(dialog).getByRole('checkbox', { name: /Rebuild operations from new part routing/ });

  it('is never shown to a manager, who never sends the flag', async () => {
    mockedApi.changeWorkOrderPart.mockResolvedValue(changed());
    const user = userEvent.setup();
    renderDetail();
    const dialog = await openDialog(user);
    expect(within(dialog).queryByRole('checkbox', { name: /correct the part number only/ })).not.toBeInTheDocument();
    await pickPart(user, dialog, 'BRK-2000');
    await user.type(within(dialog).getByRole('textbox', { name: /Reason/ }), 'Engineering change');
    await waitFor(() => expect(confirmButton(dialog)).toBeEnabled());
    await user.click(confirmButton(dialog));
    await waitFor(() => expect(mockedApi.changeWorkOrderPart).toHaveBeenCalledTimes(1));
    mockedApi.bulkChangeWorkOrderPart.mock.calls.forEach(([body]) =>
      expect(body).not.toHaveProperty('correct_recorded_work')
    );
    expect(mockedApi.changeWorkOrderPart.mock.calls[0][1]).not.toHaveProperty('correct_recorded_work');
  });

  it('lets an admin correct: re-checks with the flag, disables rebuild, commits with the flag', async () => {
    mockUser = { id: 1, role: 'admin', is_superuser: false };
    mockedApi.bulkChangeWorkOrderPart.mockResolvedValue(
      preview({
        warnings: [
          {
            code: 'recorded_work_kept',
            message: 'Recorded work stays as it is: 1 step(s) with work. It was recorded under the old part number.',
          },
        ],
      })
    );
    mockedApi.changeWorkOrderPart.mockResolvedValue(changed());
    const user = userEvent.setup();
    renderDetail();
    const dialog = await openDialog(user);
    expect(correctionBox(dialog)).not.toBeChecked();
    expect(correctionBox(dialog)).toBeEnabled();
    await pickPart(user, dialog, 'BRK-2000');
    await user.click(rebuildBox(dialog));
    await waitFor(() => expect(mockedApi.bulkChangeWorkOrderPart).toHaveBeenCalledTimes(2));
    expect(mockedApi.bulkChangeWorkOrderPart.mock.calls[1][0]).not.toHaveProperty('correct_recorded_work');

    // Ticking it clears + disables rebuild and re-runs the dry run with the flag.
    await user.click(correctionBox(dialog));
    expect(rebuildBox(dialog)).not.toBeChecked();
    expect(rebuildBox(dialog)).toBeDisabled();
    await waitFor(() => expect(mockedApi.bulkChangeWorkOrderPart).toHaveBeenCalledTimes(3));
    expect(mockedApi.bulkChangeWorkOrderPart).toHaveBeenLastCalledWith(
      expect.objectContaining({ dry_run: true, rebuild_operations: false, correct_recorded_work: true })
    );
    expect(await within(dialog).findByTestId('change-part-warnings')).toHaveTextContent('Recorded work stays as it is');

    await user.type(within(dialog).getByRole('textbox', { name: /Reason/ }), 'Floor built BRK-2000');
    await waitFor(() => expect(confirmButton(dialog)).toBeEnabled());
    await user.click(confirmButton(dialog));
    await waitFor(() => expect(mockedApi.changeWorkOrderPart).toHaveBeenCalledTimes(1));
    expect(mockedApi.changeWorkOrderPart).toHaveBeenCalledWith(42, {
      version: 7,
      new_part_id: 200,
      reason: 'Floor built BRK-2000',
      rebuild_operations: false,
      correct_recorded_work: true,
    });
  });

  it('unticking the correction re-checks without the flag', async () => {
    mockUser = { id: 1, role: 'admin', is_superuser: false };
    const user = userEvent.setup();
    renderDetail();
    const dialog = await openDialog(user);
    await pickPart(user, dialog, 'BRK-2000');
    await user.click(correctionBox(dialog));
    await waitFor(() => expect(mockedApi.bulkChangeWorkOrderPart).toHaveBeenCalledTimes(2));
    await user.click(correctionBox(dialog));
    await waitFor(() => expect(mockedApi.bulkChangeWorkOrderPart).toHaveBeenCalledTimes(3));
    expect(mockedApi.bulkChangeWorkOrderPart.mock.calls[2][0]).not.toHaveProperty('correct_recorded_work');
    expect(rebuildBox(dialog)).toBeEnabled();
  });

  it('pre-checks and locks the correction on an in-progress job for an admin', async () => {
    mockUser = { id: 1, role: 'admin', is_superuser: false };
    mockedApi.getWorkOrder.mockResolvedValue(makeWorkOrder({ status: 'in_progress' }));
    mockedApi.changeWorkOrderPart.mockResolvedValue(changed());
    const user = userEvent.setup();
    renderDetail();
    const dialog = await openDialog(user);
    expect(correctionBox(dialog)).toBeChecked();
    expect(correctionBox(dialog)).toBeDisabled();
    expect(rebuildBox(dialog)).toBeDisabled();
    await pickPart(user, dialog, 'BRK-2000');
    await waitFor(() => expect(mockedApi.bulkChangeWorkOrderPart).toHaveBeenCalledTimes(1));
    expect(mockedApi.bulkChangeWorkOrderPart).toHaveBeenLastCalledWith(
      expect.objectContaining({ work_order_ids: [42], dry_run: true, correct_recorded_work: true })
    );
    await user.type(within(dialog).getByRole('textbox', { name: /Reason/ }), 'Floor built BRK-2000');
    await waitFor(() => expect(confirmButton(dialog)).toBeEnabled());
    await user.click(confirmButton(dialog));
    await waitFor(() => expect(mockedApi.changeWorkOrderPart).toHaveBeenCalledTimes(1));
    expect(mockedApi.changeWorkOrderPart.mock.calls[0][1]).toEqual(
      expect.objectContaining({ correct_recorded_work: true, rebuild_operations: false })
    );
  });
});
