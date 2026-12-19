import { workOrderBrowseFixture } from '../testUtils/workOrderBrowseFixture';
/**
 * Work Orders list — the stacked two-line columns.
 *
 * Nine columns were folded into five two-line cells so no column wraps. Three
 * things that rework could silently break, each pinned here:
 *
 * 1. **CSV keeps one field per column.** A stacked cell shows two fields; the
 *    export must still write them as separate spreadsheet columns (`csvColumns`),
 *    in on-screen order, with priority after status even though priority no longer
 *    has a column of its own.
 * 2. **An overdue row says "Late".** The badge text changed from OVERDUE; the
 *    word stays in the DOM (sr-only below xl) so it is announced at every width.
 * 3. **Priority stays a sortable key.** It is the default sort and is in the "Sort
 *    by" dropdown, but is no longer a column. If the table workspace validated sorts
 *    against columns only, choosing "Priority · lowest urgency first" would be
 *    normalized straight back to the default ascending sort.
 */

import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import api from '../services/api';
import WorkOrders from './WorkOrders';
import { formatCentralDate } from '../utils/centralTime';
import { getPriorityLabel } from '../utils/priority';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    browseWorkOrders: jest.fn(),
    deleteWorkOrder: jest.fn(),
    releaseWorkOrder: jest.fn(),
    getWorkOrder: jest.fn(),
    duplicateWorkOrder: jest.fn(),
    listWorkspaceRecords: jest.fn(),
    saveWorkspaceRecord: jest.fn(),
    deleteWorkspaceRecord: jest.fn(),
    listTeamWorkspaceRecords: jest.fn(),
    saveTeamWorkspaceRecord: jest.fn(),
    deleteTeamWorkspaceRecord: jest.fn(),
  },
}));

jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({
    user: { id: 1, role: 'admin', is_superuser: true },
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

const PAST_DUE = '2020-01-15';
const FUTURE_DUE = '2099-06-30';

const lateWorkOrder = {
  id: 1,
  work_order_number: 'WO-1001',
  unit_number: 'U-7',
  part_id: 10,
  work_order_type: 'production',
  part_number: 'PN-AAA',
  part_name: 'Bracket Assembly',
  part_type: 'manufactured',
  status: 'in_progress' as const,
  priority: 2,
  quantity_ordered: 50,
  quantity_complete: 0,
  customer_name: 'Acme Aero',
  customer_po: 'PO-55',
  due_date: PAST_DUE,
};

const onTimeWorkOrder = {
  id: 2,
  work_order_number: 'WO-1002',
  part_id: 20,
  work_order_type: 'production',
  part_number: 'PN-BBB',
  part_name: 'Housing',
  part_type: 'manufactured',
  status: 'released' as const,
  priority: 5,
  quantity_ordered: 20,
  quantity_complete: 0,
  customer_name: 'Beta Defense',
  due_date: FUTURE_DUE,
};

function renderWorkOrders() {
  return render(
    <MemoryRouter initialEntries={['/work-orders?group=none']}>
      <WorkOrders />
    </MemoryRouter>
  );
}

async function getDesktopTable(): Promise<HTMLElement> {
  const woLinks = await screen.findAllByRole('link', { name: 'WO-1001' });
  const table = woLinks.find(el => el.closest('table'))?.closest('table');
  if (!table) throw new Error('expected a WO link inside the desktop <table>');
  return table as HTMLElement;
}

const rowFor = (table: HTMLElement, number: string) =>
  within(table).getByRole('link', { name: number }).closest('tr') as HTMLElement;

function readBlob(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(reader.error);
    reader.readAsText(blob);
  });
}

/** Split one RFC 4180 CSV line (quoted fields, doubled quotes). The cells here hold no newlines. */
function parseCsvLine(line: string): string[] {
  const cells: string[] = [];
  let cell = '';
  let quoted = false;
  for (let i = 0; i < line.length; i += 1) {
    const ch = line[i];
    if (quoted) {
      if (ch === '"' && line[i + 1] === '"') {
        cell += '"';
        i += 1;
      } else if (ch === '"') quoted = false;
      else cell += ch;
    } else if (ch === '"') quoted = true;
    else if (ch === ',') {
      cells.push(cell);
      cell = '';
    } else cell += ch;
  }
  cells.push(cell);
  return cells;
}

beforeEach(() => {
  jest.clearAllMocks();
  sessionStorage.setItem('user', JSON.stringify({ id: 1, company_id: 1 }));
  mockedApi.browseWorkOrders.mockImplementation(async params =>
    workOrderBrowseFixture([lateWorkOrder, onTimeWorkOrder], params)
  );
  mockedApi.listWorkspaceRecords.mockResolvedValue([]);
  mockedApi.listTeamWorkspaceRecords.mockResolvedValue({ items: [], can_manage: false });
});

afterEach(() => {
  sessionStorage.clear();
  jest.restoreAllMocks();
});

describe('WorkOrders stacked columns', () => {
  it('exports each stacked field to its own CSV column, in on-screen order', async () => {
    let exported: Blob | null = null;
    jest.spyOn(URL, 'createObjectURL').mockImplementation(blob => {
      exported = blob as Blob;
      return 'blob:mock';
    });
    jest.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});
    jest.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});

    renderWorkOrders();
    await getDesktopTable();
    // The main list is server-paginated, so its export button exports the page.
    fireEvent.click(screen.getByRole('button', { name: /Export page/i }));

    expect(exported).not.toBeNull();
    const lines = (await readBlob(exported as unknown as Blob)).split('\n');
    expect(lines[0]).toBe('Work Order,Unit,Part,Part Name,Customer,Customer PO,Due Date,Progress,Status,Priority');
    // The late row (priority 2) sorts first under the default priority sort.
    const cells = parseCsvLine(lines[1]);
    expect(cells.slice(0, 7)).toEqual([
      'WO-1001',
      'U-7',
      'PN-AAA',
      'Bracket Assembly',
      'Acme Aero',
      'PO-55',
      formatCentralDate(PAST_DUE),
    ]);
    expect(cells[7]).not.toBe('');
    expect(cells.slice(8)).toEqual(['in_progress', getPriorityLabel(2)]);
    expect(cells).toHaveLength(10);
    // Optional fields export as empty cells, not "undefined" / "null".
    expect(parseCsvLine(lines[2]).slice(0, 2)).toEqual(['WO-1002', '']);
    expect(lines[2]).not.toMatch(/undefined|null/);
  });

  it('tags an overdue open row "Late" and leaves an on-time row untagged', async () => {
    renderWorkOrders();
    const table = await getDesktopTable();

    expect(within(rowFor(table, 'WO-1001')).getByText('Late')).toBeInTheDocument();
    // Below 1400px the visible tag is hidden and screen readers get "(late)" instead.
    expect(within(rowFor(table, 'WO-1001')).getByText('(late)')).toHaveClass('sr-only');
    expect(within(rowFor(table, 'WO-1002')).queryByText(/late/i)).not.toBeInTheDocument();
    // The old badge wording is gone from the list.
    expect(within(table).queryByText(/overdue/i)).not.toBeInTheDocument();
  });

  it('keeps the customer PO a tracking link in the Part cell, where it folds below xl', async () => {
    renderWorkOrders();
    const table = await getDesktopTable();
    const row = rowFor(table, 'WO-1001');

    // Two copies of the link: one in the Customer / PO column (shown from xl) and
    // one leading the Part cell's second line (shown below xl, when that column is
    // hidden). Below xl the second is the ONLY way to open the PO dashboard.
    const poLinks = within(row).getAllByRole('link', { name: 'Track customer PO PO-55' });
    expect(poLinks).toHaveLength(2);
    const folded = poLinks.find(link => link.closest('.xl\\:hidden'));
    expect(folded).toBeDefined();
    expect(folded).toHaveAttribute('href', poLinks[0].getAttribute('href'));
  });

  it('keeps a priority-descending sort chosen from "Sort by" instead of resetting it to ascending', async () => {
    renderWorkOrders();
    await getDesktopTable();
    await waitFor(() => expect(mockedApi.listWorkspaceRecords).toHaveBeenCalled());

    const select = screen.getByRole('combobox', { name: 'Sort work orders' }) as HTMLSelectElement;
    expect(select.value).toBe('priority:asc');

    fireEvent.change(select, { target: { value: 'priority:desc' } });

    await waitFor(() =>
      expect(mockedApi.browseWorkOrders).toHaveBeenLastCalledWith(
        expect.objectContaining({ sort: 'priority', direction: 'desc' })
      )
    );
    expect(select.value).toBe('priority:desc');
    // And the table follows it: lowest urgency (P5) first.
    const table = await getDesktopTable();
    const numbers = within(table)
      .getAllByRole('link', { name: /^WO-/ })
      .map(link => link.textContent);
    expect(numbers).toEqual(['WO-1002', 'WO-1001']);
  });
});
