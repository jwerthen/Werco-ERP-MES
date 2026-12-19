/**
 * WorkOrders — bulk "Change part" (POST /work-orders/bulk-change-part).
 *
 * The real run is ALL-OR-NOTHING, so the list-side flow is check-then-commit:
 *   - offered only to ADMIN / MANAGER; their selection also covers RELEASED rows
 *     (a supervisor keeps the drafts-only release selection);
 *   - Check runs a dry run with the selected ids, part, reason and rebuild flag,
 *     and lists eligible / blocked rows with the server's reasons and warnings;
 *   - "Change N work orders" is enabled only when nothing is blocked; otherwise
 *     "Deselect blocked" drops the blocked ids from the selection;
 *   - the commit toasts changed_count, clears the selection and re-reads the list;
 *   - a 409 whose detail carries `results` redisplays them;
 *   - record correction is Admin-only: an Admin may also select IN_PROGRESS rows,
 *     and Check then waits for the correction checkbox, which sends
 *     `correct_recorded_work: true` and disables rebuild. A Manager never sees it.
 *
 * Fixture names are fictional (public repo).
 */

import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import api from '../services/api';
import WorkOrders from './WorkOrders';
import { ToastProvider } from '../components/ui/Toast';
import { workOrderBrowseFixture } from '../testUtils/workOrderBrowseFixture';
import type { Part, WorkOrderBulkChangePartResponse, WorkOrderBulkChangePartResult, WorkOrderSummary } from '../types';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    browseWorkOrders: jest.fn(),
    releaseWorkOrder: jest.fn(),
    bulkReleaseWorkOrders: jest.fn(),
    deleteWorkOrder: jest.fn(),
    getParts: jest.fn(),
    bulkChangeWorkOrderPart: jest.fn(),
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

const numberOf = (id: number) => `WO-30${String(id).padStart(2, '0')}`;

function wo(id: number, status: WorkOrderSummary['status']): WorkOrderSummary {
  return {
    id,
    work_order_number: numberOf(id),
    part_id: 100,
    part_number: 'BRK-1000',
    part_name: `Bracket ${id}`,
    part_type: 'manufactured',
    work_order_type: 'production',
    status,
    priority: id,
    quantity_ordered: 5,
    quantity_complete: 0,
    customer_name: 'Northwind Fabrication',
  };
}

const NEW_PART: Part = {
  id: 200,
  version: 1,
  part_number: 'BRK-2000',
  revision: 'B',
  name: 'Wide bracket',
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
};

let rows: WorkOrderSummary[];

function result(id: number, blockers: string[] = [], changed = false): WorkOrderBulkChangePartResult {
  return {
    work_order_id: id,
    work_order_number: numberOf(id),
    old_part_id: 100,
    old_part_number: 'BRK-1000',
    eligible: blockers.length === 0,
    blockers,
    warnings: [],
    changed,
  };
}

function response(results: WorkOrderBulkChangePartResult[], dryRun = true): WorkOrderBulkChangePartResponse {
  const blocked = results.filter(r => !r.eligible).length;
  return {
    dry_run: dryRun,
    new_part_id: 200,
    new_part_number: 'BRK-2000',
    warnings: [],
    results,
    eligible_count: results.length - blocked,
    blocked_count: blocked,
    changed_count: dryRun ? 0 : results.length,
  };
}

function renderAt() {
  return render(
    <ToastProvider>
      <MemoryRouter initialEntries={['/work-orders?group=none']}>
        <WorkOrders />
      </MemoryRouter>
    </ToastProvider>
  );
}

const rowCheckbox = (id: number) => screen.queryByRole('checkbox', { name: `Select ${numberOf(id)}` });
const bulkBar = () => screen.getByTestId('bulk-release-bar');

async function openDialog(user: ReturnType<typeof userEvent.setup>, ids: number[]) {
  await screen.findByRole('checkbox', { name: `Select ${numberOf(ids[0])}` });
  ids.forEach(id => fireEvent.click(rowCheckbox(id)!));
  await user.click(within(bulkBar()).getByRole('button', { name: 'Change part' }));
  const dialog = await screen.findByRole('dialog');
  await waitFor(() => expect(within(dialog).getByRole('combobox')).toBeEnabled());
  return dialog;
}

async function fillForm(user: ReturnType<typeof userEvent.setup>, dialog: HTMLElement, reason = 'Drawing revised') {
  await user.click(within(dialog).getByRole('combobox'));
  await user.type(within(dialog).getByRole('combobox'), 'BRK-2000');
  await user.click(await screen.findByRole('option', { name: /BRK-2000/ }));
  await user.type(within(dialog).getByRole('textbox', { name: /Reason/ }), reason);
}

const checkButton = (dialog: HTMLElement) => within(dialog).getByRole('button', { name: 'Check' });
const commitButton = (dialog: HTMLElement) => within(dialog).getByRole('button', { name: /^Change \d+ work orders?$/ });

beforeEach(() => {
  jest.resetAllMocks();
  mockUser = { id: 1, role: 'manager', is_superuser: false };
  window.innerWidth = 1440;
  rows = [wo(1, 'draft'), wo(2, 'released'), wo(3, 'in_progress'), wo(4, 'released')];
  mockedApi.browseWorkOrders.mockImplementation(async params => workOrderBrowseFixture(rows, params));
  mockedApi.getParts.mockResolvedValue([NEW_PART]);
});

describe('bulk change part — who', () => {
  it.each(['admin', 'manager'])('gives %s draft AND released checkboxes and the Change part action', async role => {
    mockUser = { id: 1, role, is_superuser: false };
    renderAt();
    await screen.findByRole('checkbox', { name: `Select ${numberOf(1)}` });
    expect(rowCheckbox(2)).toBeInTheDocument();
    expect(rowCheckbox(4)).toBeInTheDocument();
    // In progress: only an Admin (record correction) may select it.
    if (role === 'admin') expect(rowCheckbox(3)).toBeInTheDocument();
    else expect(rowCheckbox(3)).not.toBeInTheDocument();
    fireEvent.click(rowCheckbox(2)!);
    expect(within(bulkBar()).getByRole('button', { name: 'Change part' })).toBeInTheDocument();
    // Only drafts are released: no Release button for a released-only selection.
    expect(within(bulkBar()).queryByRole('button', { name: /^Release/ })).not.toBeInTheDocument();
  });

  it('does not offer it to a supervisor (release stays drafts-only)', async () => {
    mockUser = { id: 1, role: 'supervisor', is_superuser: false };
    renderAt();
    await screen.findByRole('checkbox', { name: `Select ${numberOf(1)}` });
    expect(rowCheckbox(2)).not.toBeInTheDocument();
    fireEvent.click(rowCheckbox(1)!);
    expect(within(bulkBar()).queryByRole('button', { name: 'Change part' })).not.toBeInTheDocument();
    expect(within(bulkBar()).getByRole('button', { name: 'Release 1' })).toBeInTheDocument();
  });

  it.each(['operator', 'viewer'])('gives %s no selection at all', async role => {
    mockUser = { id: 1, role, is_superuser: false };
    renderAt();
    await screen.findAllByRole('link', { name: numberOf(1) });
    expect(screen.queryAllByRole('checkbox', { name: /^Select / })).toHaveLength(0);
  });
});

describe('bulk change part — check then commit', () => {
  it('needs a part and a reason before Check, and sends the dry run body', async () => {
    mockedApi.bulkChangeWorkOrderPart.mockResolvedValue(response([result(1), result(2)]));
    const user = userEvent.setup();
    renderAt();
    const dialog = await openDialog(user, [1, 2]);
    expect(checkButton(dialog)).toBeDisabled();
    expect(commitButton(dialog)).toBeDisabled();
    await fillForm(user, dialog, '  Drawing revised  ');
    await user.click(within(dialog).getByRole('checkbox', { name: /Rebuild operations/ }));
    await user.click(checkButton(dialog));
    await waitFor(() => expect(mockedApi.bulkChangeWorkOrderPart).toHaveBeenCalledTimes(1));
    expect(mockedApi.bulkChangeWorkOrderPart).toHaveBeenCalledWith({
      work_order_ids: [1, 2],
      new_part_id: 200,
      reason: 'Drawing revised',
      rebuild_operations: true,
      dry_run: true,
    });
    expect(await within(dialog).findByTestId('bulk-change-part-summary')).toHaveTextContent('2 eligible · 0 blocked');
    expect(commitButton(dialog)).toBeEnabled();
  });

  it('commits, toasts the changed count, clears the selection and reloads', async () => {
    mockedApi.bulkChangeWorkOrderPart
      .mockResolvedValueOnce(response([result(1), result(2)]))
      .mockResolvedValueOnce(response([result(1, [], true), result(2, [], true)], false));
    const user = userEvent.setup();
    renderAt();
    const dialog = await openDialog(user, [1, 2]);
    await fillForm(user, dialog);
    await user.click(checkButton(dialog));
    await waitFor(() => expect(commitButton(dialog)).toBeEnabled());
    const loadsBefore = mockedApi.browseWorkOrders.mock.calls.length;
    await user.click(commitButton(dialog));
    expect(mockedApi.bulkChangeWorkOrderPart).toHaveBeenLastCalledWith({
      work_order_ids: [1, 2],
      new_part_id: 200,
      reason: 'Drawing revised',
      rebuild_operations: false,
      dry_run: false,
    });
    const toast = await screen.findByText('Changed 2 work orders to BRK-2000.');
    expect(toast.closest('[role="status"]')).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    await waitFor(() => expect(mockedApi.browseWorkOrders.mock.calls.length).toBeGreaterThan(loadsBefore));
    expect(screen.queryByTestId('bulk-release-bar')).not.toBeInTheDocument();
  });

  it('lists blocked rows, disables the commit, and Deselect blocked drops them', async () => {
    mockedApi.bulkChangeWorkOrderPart.mockResolvedValue(
      response([
        result(1),
        result(2, ['Operation 10 has recorded work']),
        {
          ...result(4),
          warnings: [{ code: 'uom_differs', message: 'BRK-2000 is stocked in ft; BRK-1000 in each.' }],
        },
      ])
    );
    const user = userEvent.setup();
    renderAt();
    const dialog = await openDialog(user, [1, 2, 4]);
    await fillForm(user, dialog);
    await user.click(checkButton(dialog));
    expect(await within(dialog).findByTestId('bulk-change-part-summary')).toHaveTextContent('2 eligible · 1 blocked');
    expect(within(dialog).getByTestId('bulk-change-part-row-2')).toHaveTextContent('Operation 10 has recorded work');
    expect(within(dialog).getByTestId('bulk-change-part-row-4')).toHaveTextContent(
      'BRK-2000 is stocked in ft; BRK-1000 in each.'
    );
    expect(commitButton(dialog)).toBeDisabled();
    expect(within(dialog).getByTestId('bulk-change-part-blocked-note')).toHaveTextContent(/deselect the blocked ones/);

    await user.click(within(dialog).getByRole('button', { name: 'Deselect blocked' }));
    await waitFor(() => expect(rowCheckbox(2)).not.toBeChecked());
    expect(rowCheckbox(1)).toBeChecked();
    expect(rowCheckbox(4)).toBeChecked();
    // The check still covers the remaining (eligible) rows.
    expect(within(dialog).getByTestId('bulk-change-part-summary')).toHaveTextContent('2 eligible · 0 blocked');
    expect(within(dialog).queryByTestId('bulk-change-part-row-2')).not.toBeInTheDocument();
    expect(commitButton(dialog)).toBeEnabled();
    expect(commitButton(dialog)).toHaveTextContent('Change 2 work orders');
  });

  it('changing the part choice invalidates the check', async () => {
    mockedApi.bulkChangeWorkOrderPart.mockResolvedValue(response([result(1)]));
    const user = userEvent.setup();
    renderAt();
    const dialog = await openDialog(user, [1]);
    await fillForm(user, dialog);
    await user.click(checkButton(dialog));
    await waitFor(() => expect(commitButton(dialog)).toBeEnabled());
    await user.click(within(dialog).getByRole('checkbox', { name: /Rebuild operations/ }));
    expect(commitButton(dialog)).toBeDisabled();
    expect(within(dialog).queryByTestId('bulk-change-part-summary')).not.toBeInTheDocument();
  });

  it('redisplays the rows of a 409 whose detail carries results', async () => {
    mockedApi.bulkChangeWorkOrderPart.mockResolvedValueOnce(response([result(1), result(2)])).mockRejectedValueOnce({
      response: {
        status: 409,
        data: {
          detail: {
            message: 'No work orders were changed: 1 of 2 are not eligible',
            results: [result(1), result(2, ['Material is tied to this work order'])],
          },
        },
      },
    });
    const user = userEvent.setup();
    renderAt();
    const dialog = await openDialog(user, [1, 2]);
    await fillForm(user, dialog);
    await user.click(checkButton(dialog));
    await waitFor(() => expect(commitButton(dialog)).toBeEnabled());
    await user.click(commitButton(dialog));
    expect(await within(dialog).findByTestId('bulk-change-part-error')).toHaveTextContent(
      'No work orders were changed: 1 of 2 are not eligible'
    );
    expect(within(dialog).getByTestId('bulk-change-part-row-2')).toHaveTextContent(
      'Material is tied to this work order'
    );
    expect(commitButton(dialog)).toBeDisabled();
    expect(within(dialog).getByRole('button', { name: 'Deselect blocked' })).toBeInTheDocument();
    expect(screen.getByRole('dialog')).toBeInTheDocument();
  });
});

describe('bulk change part — record correction', () => {
  const correctionBox = (dialog: HTMLElement) =>
    within(dialog).getByRole('checkbox', { name: /correct the part number only/ });

  it('is never shown to a manager, who never sends the flag', async () => {
    mockedApi.bulkChangeWorkOrderPart.mockResolvedValue(response([result(1)]));
    const user = userEvent.setup();
    renderAt();
    const dialog = await openDialog(user, [1]);
    expect(within(dialog).queryByRole('checkbox', { name: /correct the part number only/ })).not.toBeInTheDocument();
    await fillForm(user, dialog);
    await user.click(checkButton(dialog));
    await waitFor(() => expect(mockedApi.bulkChangeWorkOrderPart).toHaveBeenCalledTimes(1));
    expect(mockedApi.bulkChangeWorkOrderPart.mock.calls[0][0]).not.toHaveProperty('correct_recorded_work');
  });

  it('lets an admin select an in-progress job, requires the correction, and sends the flag', async () => {
    mockUser = { id: 1, role: 'admin', is_superuser: false };
    mockedApi.bulkChangeWorkOrderPart
      .mockResolvedValueOnce(
        response([
          result(2),
          {
            ...result(3),
            warnings: [
              {
                code: 'recorded_work_kept',
                message: 'Recorded work stays as it is: 2 time entries. It was recorded under the old part number.',
              },
            ],
          },
        ])
      )
      .mockResolvedValueOnce(response([result(2, [], true), result(3, [], true)], false));
    const user = userEvent.setup();
    renderAt();
    const dialog = await openDialog(user, [2, 3]);
    await fillForm(user, dialog);
    expect(within(dialog).getByTestId('bulk-change-part-in-progress-note')).toHaveTextContent(
      '1 work order in progress'
    );
    // An in-progress job can only be corrected: Check waits for the box.
    expect(checkButton(dialog)).toBeDisabled();

    const rebuild = within(dialog).getByRole('checkbox', { name: /Rebuild operations/ });
    await user.click(rebuild);
    expect(rebuild).toBeChecked();
    await user.click(correctionBox(dialog));
    expect(rebuild).not.toBeChecked();
    expect(rebuild).toBeDisabled();
    expect(checkButton(dialog)).toBeEnabled();

    await user.click(checkButton(dialog));
    await waitFor(() => expect(mockedApi.bulkChangeWorkOrderPart).toHaveBeenCalledTimes(1));
    expect(mockedApi.bulkChangeWorkOrderPart).toHaveBeenCalledWith({
      work_order_ids: [2, 3],
      new_part_id: 200,
      reason: 'Drawing revised',
      rebuild_operations: false,
      dry_run: true,
      correct_recorded_work: true,
    });
    expect(within(dialog).getByTestId('bulk-change-part-row-3')).toHaveTextContent('Recorded work stays as it is');
    await waitFor(() => expect(commitButton(dialog)).toBeEnabled());
    await user.click(commitButton(dialog));
    expect(mockedApi.bulkChangeWorkOrderPart).toHaveBeenLastCalledWith({
      work_order_ids: [2, 3],
      new_part_id: 200,
      reason: 'Drawing revised',
      rebuild_operations: false,
      dry_run: false,
      correct_recorded_work: true,
    });
  });

  it('flipping the correction invalidates the check', async () => {
    mockUser = { id: 1, role: 'admin', is_superuser: false };
    mockedApi.bulkChangeWorkOrderPart.mockResolvedValue(response([result(1)]));
    const user = userEvent.setup();
    renderAt();
    const dialog = await openDialog(user, [1]);
    expect(within(dialog).queryByTestId('bulk-change-part-in-progress-note')).not.toBeInTheDocument();
    await fillForm(user, dialog);
    await user.click(checkButton(dialog));
    await waitFor(() => expect(commitButton(dialog)).toBeEnabled());
    await user.click(correctionBox(dialog));
    expect(commitButton(dialog)).toBeDisabled();
    expect(within(dialog).queryByTestId('bulk-change-part-summary')).not.toBeInTheDocument();
  });

  it('never sends an in-progress row to bulk release', async () => {
    mockUser = { id: 1, role: 'admin', is_superuser: false };
    renderAt();
    await screen.findByRole('checkbox', { name: `Select ${numberOf(3)}` });
    fireEvent.click(rowCheckbox(3)!);
    expect(within(bulkBar()).getByRole('button', { name: 'Change part' })).toBeInTheDocument();
    expect(within(bulkBar()).queryByRole('button', { name: /^Release/ })).not.toBeInTheDocument();
  });
});
