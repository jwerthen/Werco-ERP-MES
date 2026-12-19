import { workOrderBrowseFixture } from '../testUtils/workOrderBrowseFixture';
/**
 * Batch 10 — perceived performance: WorkOrders optimistic delete.
 *
 * The list delete is now optimistic (via useOptimisticMutation): the row is
 * dropped from the table synchronously, and only the rare server refusal rolls
 * it back. This file locks the compliance-relevant invariants of that change —
 * the user must never see a delete that did not actually happen, and a refusal
 * must restore the exact row in its original place:
 *
 *   1. SUCCESS — the row disappears immediately (while the API call is still in
 *      flight, before it resolves), and STAYS gone after it resolves. The page
 *      refreshes the bounded server page after confirmation so exact counts
 *      and the remaining row window reflect the deletion.
 *   2. FAILURE — the row is RESTORED at its original position (a rejected delete
 *      of the first of two rows brings it back ahead of the second), and the
 *      server's verbatim `response.data.detail` surfaces as an error toast.
 *      Crucially, NO success toast is ever shown for the failed delete.
 *
 * WorkOrders mounts a websocket + visibility/focus/interval refresh loop; those
 * are mocked/inert so the only api.getWorkOrders calls are the explicit mount
 * load (and any the code under test makes), keeping the call-count assertions
 * deterministic. Assertions are scoped to the desktop <table> (the mobile card
 * list also mounts in jsdom).
 */

import React from 'react';
import { render, screen, fireEvent, waitFor, within, act } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import api from '../services/api';
import WorkOrders from './WorkOrders';
import { ToastProvider } from '../components/ui/Toast';
import { chooseRowAction } from '../test-utils/rowActionMenu';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    browseWorkOrders: jest.fn(),
    deleteWorkOrder: jest.fn(),
    releaseWorkOrder: jest.fn(),
  },
}));

jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({
    // admin + superuser so delete controls render
    user: { id: 1, role: 'admin', is_superuser: true },
    isAuthenticated: true,
    isLoading: false,
  }),
}));

// Silence the realtime refresh loop so api.getWorkOrders is only called by the
// explicit mount load — nothing else perturbs the counts.
jest.mock('../hooks/useWebSocket', () => ({
  useWebSocket: jest.fn(),
}));

jest.mock('../services/realtime', () => ({
  getAccessToken: () => 'test-token',
  buildWsUrl: () => 'ws://localhost/ws/test',
}));

const mockRows = jest.fn();
const mockedApi = api as jest.Mocked<typeof api>;

const firstWorkOrder = {
  id: 1,
  work_order_number: 'WO-1001',
  part_id: 10,
  work_order_type: 'production',
  part_number: 'PN-AAA',
  part_name: 'Bracket Assembly',
  part_type: 'manufactured',
  status: 'draft' as const,
  priority: 2,
  quantity_ordered: 50,
  quantity_complete: 0,
  customer_name: 'Acme Aero',
};

const secondWorkOrder = {
  id: 2,
  work_order_number: 'WO-1002',
  part_id: 20,
  work_order_type: 'production',
  part_number: 'PN-BBB',
  part_name: 'Housing',
  part_type: 'manufactured',
  status: 'in_progress' as const,
  priority: 3,
  quantity_ordered: 20,
  quantity_complete: 10,
  customer_name: 'Beta Defense',
};

/**
 * Wait for the loaded desktop table (the WO number renders in both the desktop
 * <table> and a mobile card; pick the one inside a <table>, after the loading
 * skeleton clears).
 */
async function getDesktopTable(): Promise<HTMLElement> {
  const woLinks = await screen.findAllByRole('link', { name: 'WO-1001' });
  const tableLink = woLinks.find((el) => el.closest('table'));
  const table = tableLink?.closest('table');
  if (!table) throw new Error('expected a WO link inside the desktop <table>');
  return table as HTMLElement;
}

/** The WO-#### links of the desktop table's data rows, in DOM (visual) order. */
function tableRowOrder(table: HTMLElement): string[] {
  return within(table)
    .getAllByRole('row')
    .map((row) => within(row).queryByRole('link', { name: /^WO-/ })?.textContent ?? null)
    .filter((label): label is string => label != null);
}

function renderWorkOrders() {
  return render(
    <ToastProvider>
      <MemoryRouter initialEntries={['/work-orders?group=none']}>
        <WorkOrders />
      </MemoryRouter>
    </ToastProvider>
  );
}

describe('WorkOrders optimistic delete (Batch 10)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockedApi.browseWorkOrders.mockImplementation(async params => {
      const sourceParams: Record<string,string> = {};
      if (params?.status) sourceParams.status = params.status;
      if (params?.search) sourceParams.search = params.search;
      return workOrderBrowseFixture(await mockRows(sourceParams), params);
    });
    mockRows.mockResolvedValue([firstWorkOrder, secondWorkOrder]);
    mockedApi.releaseWorkOrder.mockResolvedValue({});
  });

  afterEach(() => {
    jest.restoreAllMocks();
  });

  /**
   * Open the row's Delete control, assert the shared ConfirmDialog appears
   * (no native window.confirm anymore), and return its Delete button.
   */
  async function openDeleteDialog(table: HTMLElement, rowIndex = 0): Promise<HTMLElement> {
    // Delete lives in the row's "⋯" menu, labelled by work order number.
    const number = [firstWorkOrder, secondWorkOrder][rowIndex].work_order_number;
    chooseRowAction(table, number, 'Delete');
    const dialog = await screen.findByRole('dialog');
    return within(dialog).getByRole('button', { name: 'Delete' });
  }

  it('confirm dialog: drops the row immediately on confirm, blocks re-click while pending, closes on settle, refreshes authoritative totals', async () => {
    // A delete that stays in flight through the first assertion window: the row
    // must vanish from the OPTIMISTIC update alone, before the API resolves.
    let resolveDelete: (value: unknown) => void = () => {};
    mockedApi.deleteWorkOrder.mockReturnValue(
      new Promise((resolve) => {
        resolveDelete = resolve;
      }) as ReturnType<typeof api.deleteWorkOrder>
    );

    renderWorkOrders();
    const table = await getDesktopTable();
    expect(mockRows).toHaveBeenCalledTimes(1); // mount load only

    // Delete the first row — the row control only OPENS the dialog.
    const confirmButton = await openDeleteDialog(table, 0);
    expect(mockedApi.deleteWorkOrder).not.toHaveBeenCalled();

    // Confirm fires the optimistic mutation.
    fireEvent.click(confirmButton);

    // Gone immediately, while the delete is still pending — the sibling stays.
    await waitFor(() =>
      expect(within(table).queryByRole('link', { name: 'WO-1001' })).not.toBeInTheDocument()
    );
    expect(mockedApi.deleteWorkOrder).toHaveBeenCalledWith(1);
    expect(within(table).getByRole('link', { name: 'WO-1002' })).toBeInTheDocument();

    // Mid-flight the dialog stays open in the pending state: the confirm button
    // is disabled (LoadingButton double-fire guard), so a second click is inert.
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    expect(confirmButton).toBeDisabled();
    fireEvent.click(confirmButton);
    expect(mockedApi.deleteWorkOrder).toHaveBeenCalledTimes(1);

    // The confirmed delete changes the server population and its exact totals.
    mockRows.mockResolvedValue([secondWorkOrder]);
    await act(async () => {
      resolveDelete({});
    });

    // The dialog closes on settle.
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());

    // Stays gone after the bounded authoritative refresh
    // the list to confirm the delete (no second api.getWorkOrders call).
    expect(within(table).queryByRole('link', { name: 'WO-1001' })).not.toBeInTheDocument();
    expect(mockRows).toHaveBeenCalledTimes(2);
    // No error toast on the happy path.
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('restores the row at its original position and toasts the verbatim detail when the delete fails', async () => {
    mockedApi.deleteWorkOrder.mockRejectedValueOnce({
      response: { data: { detail: 'Cannot delete a released work order' } },
    });

    renderWorkOrders();
    const table = await getDesktopTable();
    // Baseline order: WO-1001 then WO-1002.
    expect(tableRowOrder(table)).toEqual(['WO-1001', 'WO-1002']);

    // Delete the FIRST row (the harder restoration case — it must come back
    // ahead of WO-1002, not appended at the end), confirming via the dialog.
    fireEvent.click(await openDeleteDialog(table, 0));

    // Optimistically removed first…
    await waitFor(() =>
      expect(within(table).queryByRole('link', { name: 'WO-1001' })).not.toBeInTheDocument()
    );
    expect(mockedApi.deleteWorkOrder).toHaveBeenCalledWith(1);

    // …then the rejection rolls it back to its ORIGINAL index (before WO-1002).
    await waitFor(() =>
      expect(within(table).getByRole('link', { name: 'WO-1001' })).toBeInTheDocument()
    );
    expect(tableRowOrder(table)).toEqual(['WO-1001', 'WO-1002']);

    // The server's verbatim detail surfaces as an error toast. The Toast UI gives
    // error toasts role="alert" and success/info toasts role="status".
    const errorToast = await screen.findByText('Cannot delete a released work order');
    expect(errorToast.closest('[role="alert"]')).toBeInTheDocument();

    // And NO success toast was shown for the delete that did not happen — a
    // success toast would render with role="status"; none exists.
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
    // The row was never confirmed-removed by a refetch either.
    expect(mockRows).toHaveBeenCalledTimes(1);
  });

  it('stale-target guard: confirming after a background refresh removed the row skips the API and never inserts a phantom row', async () => {
    // Unlike window.confirm, the dialog doesn't block the event loop — the
    // 30s poll / websocket / focus refetch keep running underneath it. If
    // another session deletes the WO while our dialog is open, confirm must
    // NOT fire the API: the refusal would make the optimistic rollback
    // re-insert a phantom row.
    mockRows
      .mockResolvedValueOnce([firstWorkOrder, secondWorkOrder]) // mount load
      .mockResolvedValue([secondWorkOrder]); // background refresh: WO-1001 gone

    renderWorkOrders();
    const table = await getDesktopTable();
    expect(tableRowOrder(table)).toEqual(['WO-1001', 'WO-1002']);

    // Open the delete dialog for WO-1001…
    const confirmButton = await openDeleteDialog(table, 0);

    // …then a background refresh (focus refetch) replaces the list WITHOUT
    // the target while the dialog is still open.
    await act(async () => {
      fireEvent(window, new Event('focus'));
    });
    await waitFor(() =>
      expect(within(table).queryByRole('link', { name: 'WO-1001' })).not.toBeInTheDocument()
    );
    expect(screen.getByRole('dialog')).toBeInTheDocument();

    // Confirming the now-stale dialog: no API call, no optimistic run.
    fireEvent.click(confirmButton);
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(mockedApi.deleteWorkOrder).not.toHaveBeenCalled();

    // A neutral info toast explains the no-op (role="status", not an alert).
    const infoToast = await screen.findByText('Work order was already removed');
    expect(infoToast.closest('[role="status"]')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();

    // And no phantom row was appended — the list reflects the server, only.
    expect(tableRowOrder(table)).toEqual(['WO-1002']);
  });
});
