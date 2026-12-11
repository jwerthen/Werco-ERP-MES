/**
 * PartChangeLogTab — the part's change log: server-filtered list (filters in the URL), rows that
 * open `?entry=` through the page, and the two create buttons gated per person.
 */
import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import api from '../../services/api';
import { ToastProvider } from '../ui';
import { PartChangeLogTab } from './PartChangeLogTab';
import { bomItems, makeEntry, makeSuggestion, makeUser } from '../../test-utils/partChangeFixtures';
import { selectComboBoxOption } from '../../test-utils/comboBox';
import type { User } from '../../types';
import type { BOMItem } from '../../types/engineering';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: {
    getPartChangeLog: jest.fn(),
    getPartRevisions: jest.fn(),
    getWorkOrders: jest.fn(),
    createPartChangeEntry: jest.fn(),
    exportPartChangeLog: jest.fn(),
    getCustomerNames: jest.fn(),
  },
}));

jest.mock('../imports/RecoverableImport', () => ({
  __esModule: true,
  saveImportDownload: jest.fn(),
}));

const mockApi = api as jest.Mocked<typeof api>;
const part = { id: 7, part_number: 'TU-1000-A', revision: 'A' };

function SearchProbe() {
  return <output data-testid="search">{useLocation().search}</output>;
}

const renderTab = (user: User = makeUser(), initial = '/parts/7?tab=changes', items: BOMItem[] = bomItems) => {
  const onOpenEntry = jest.fn();
  render(
    <MemoryRouter initialEntries={[initial]}>
      <ToastProvider>
        <PartChangeLogTab part={part} bomItems={items} user={user} onOpenEntry={onOpenEntry} />
        <SearchProbe />
      </ToastProvider>
    </MemoryRouter>
  );
  return { onOpenEntry };
};

const lastListParams = () => mockApi.getPartChangeLog.mock.calls[mockApi.getPartChangeLog.mock.calls.length - 1][1];
const urlParam = (key: string) => new URLSearchParams(screen.getByTestId('search').textContent || '').get(key);

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.getPartChangeLog.mockResolvedValue({
    items: [makeEntry(), makeSuggestion()],
    total: 2,
    status_counts: { recorded: 1, open: 1 },
  });
  mockApi.getPartRevisions.mockResolvedValue([
    {
      id: 1,
      part_id: 7,
      revision: 'A',
      previous_revision: '0',
      reason: 'Customer rev',
      effective_at: '2026-11-01T00:00:00Z',
    },
  ]);
  mockApi.getWorkOrders.mockResolvedValue([]);
});

describe('PartChangeLogTab', () => {
  it('lists the entries for the current revision and opens one by id', async () => {
    const { onOpenEntry } = renderTab();
    expect(await screen.findByText('Widen slot on item 7-1')).toBeInTheDocument();
    expect(screen.getByText('Add a relief cut on item 7-2')).toBeInTheDocument();
    expect(lastListParams()).toEqual({
      revision: 'A',
      find_number: undefined,
      kind: undefined,
      status: undefined,
      limit: 200,
    });
    fireEvent.click(screen.getByText('Widen slot on item 7-1'));
    expect(onOpenEntry).toHaveBeenCalledWith(11);
  });

  it('the item column shows the component revision snapshot when the server sent one', async () => {
    mockApi.getPartChangeLog.mockResolvedValue({
      items: [makeEntry({ component_revision: 'B', component_part_revision_id: 41 }), makeSuggestion()],
      total: 2,
      status_counts: { recorded: 1, open: 1 },
    });
    renderTab();
    expect((await screen.findAllByText('Item 7-1 · TU-1000-A-7-1 (Rev B)')).length).toBeGreaterThan(0);
    expect(screen.getAllByText('Item 7-2 · TU-1000-A-7-2').length).toBeGreaterThan(0);
  });

  it('revision / kind / status filters go to the server and into the URL', async () => {
    renderTab();
    await screen.findByText('Widen slot on item 7-1');
    const revision = screen.getByRole('combobox', { name: /^revision/i });
    expect(Array.from((revision as HTMLSelectElement).options).map(option => option.value)).toEqual(['0', 'A', 'all']);

    fireEvent.change(revision, { target: { value: 'all' } });
    await waitFor(() => expect(lastListParams()?.revision).toBeUndefined());
    expect(urlParam('cl_rev')).toBe('all');

    fireEvent.change(screen.getByRole('combobox', { name: /^kind/i }), { target: { value: 'floor_suggestion' } });
    await waitFor(() => expect(lastListParams()?.kind).toBe('floor_suggestion'));

    fireEvent.change(screen.getByRole('combobox', { name: /^status/i }), { target: { value: 'open,under_review' } });
    await waitFor(() => expect(lastListParams()?.status).toEqual(['open', 'under_review']));
    expect(urlParam('cl_status')).toBe('open,under_review');
    expect(urlParam('tab')).toBe('changes');
  });

  it('the item filter sends the find #', async () => {
    renderTab();
    await screen.findByText('Widen slot on item 7-1');
    selectComboBoxOption(screen.getByRole('combobox', { name: /^item/i }), /7-2 — TU-1000-A-7-2/);
    await waitFor(() => expect(lastListParams()?.find_number).toBe('7-2'));
    expect(urlParam('cl_item')).toBe('7-2');
  });

  it('a BOM line with no find # filters by its component, not its item number', async () => {
    const items = [
      ...bomItems,
      { ...bomItems[0], id: 799, find_number: undefined, item_number: 9, component_part_id: 999 },
    ];
    items[3] = {
      ...items[3],
      component_part: { ...bomItems[0].component_part!, id: 999, part_number: 'TU-1000-A-NOFIND' },
    };
    renderTab(makeUser(), '/parts/7?tab=changes', items);
    await screen.findByText('Widen slot on item 7-1');
    selectComboBoxOption(screen.getByRole('combobox', { name: /^item/i }), /TU-1000-A-NOFIND/);
    await waitFor(() => expect(lastListParams()?.component_part_id).toBe(999));
    expect(lastListParams()?.find_number).toBeUndefined();
    expect(urlParam('cl_item')).toBe('component:999');
  });

  it('reads filters from the URL (the Overview links land filtered)', async () => {
    renderTab(makeUser(), '/parts/7?tab=changes&cl_rev=all&cl_status=recorded');
    await screen.findByText('Widen slot on item 7-1');
    expect(lastListParams()).toMatchObject({ revision: undefined, status: ['recorded'] });
  });

  it('an Operator may suggest but not record; the Engineering grant adds Record change', async () => {
    renderTab(makeUser({ role: 'operator' }));
    await screen.findByText('Widen slot on item 7-1');
    expect(screen.getByRole('button', { name: /suggest a change/i })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^record change$/i })).not.toBeInTheDocument();
  });

  it('a grant-only Operator sees Record change; a Supervisor without the grant does not', async () => {
    renderTab(makeUser({ role: 'operator', engineering_authorized: true }));
    expect(await screen.findByRole('button', { name: /^record change$/i })).toBeInTheDocument();
  });

  it('a Supervisor without the grant cannot record', async () => {
    renderTab(makeUser({ role: 'supervisor' }));
    await screen.findByText('Widen slot on item 7-1');
    expect(screen.queryByRole('button', { name: /^record change$/i })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: /suggest a change/i })).toBeInTheDocument();
  });

  it('a failed read shows a retryable error, not an empty log', async () => {
    mockApi.getPartChangeLog.mockRejectedValueOnce(new Error('boom'));
    renderTab();
    expect(await screen.findByText(/unable to load the change log/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /retry/i }));
    expect(await screen.findByText('Widen slot on item 7-1')).toBeInTheDocument();
  });

  it('a create opens the saved entry', async () => {
    mockApi.createPartChangeEntry.mockResolvedValue(makeSuggestion({ id: 44, label: 'CL-0044' }));
    const { onOpenEntry } = renderTab(makeUser({ role: 'viewer' }));
    fireEvent.click(await screen.findByRole('button', { name: /suggest a change/i }));
    await waitFor(() => expect(screen.getByRole('combobox', { name: /^work order/i })).not.toBeDisabled());
    fireEvent.change(screen.getByRole('textbox', { name: /^summary/i }), { target: { value: 'Relief cut' } });
    fireEvent.change(screen.getByRole('textbox', { name: /^what should change/i }), { target: { value: 'Bend' } });
    fireEvent.click(screen.getByRole('button', { name: /send suggestion/i }));
    await waitFor(() => expect(onOpenEntry).toHaveBeenCalledWith(44));
  });

  describe('workbook export and import (PR 4d)', () => {
    const exportButton = () => screen.queryByRole('button', { name: /export sheet/i });
    const importButton = () => screen.queryByRole('button', { name: /import workbook/i });

    it.each([
      ['admin', false, true, true],
      ['manager', false, true, true],
      ['quality', false, true, false],
      ['operator', true, true, false],
      ['supervisor', false, false, false],
      ['operator', false, false, false],
      ['viewer', false, false, false],
    ] as const)('%s (grant %s): export %s, import %s', async (role, grant, canExport, canImport) => {
      renderTab(makeUser({ role, engineering_authorized: grant }));
      await screen.findByText('Widen slot on item 7-1');
      expect(!!exportButton()).toBe(canExport);
      expect(!!importButton()).toBe(canImport);
    });

    it('the Engineering grant never opens the import (it creates parts)', async () => {
      renderTab(makeUser({ role: 'supervisor', engineering_authorized: true }));
      await screen.findByText('Widen slot on item 7-1');
      expect(exportButton()).toBeInTheDocument();
      expect(importButton()).not.toBeInTheDocument();
    });

    it('exports the revision on screen and saves the server-named file', async () => {
      const { saveImportDownload } = jest.requireMock('../imports/RecoverableImport');
      const blob = new Blob(['x']);
      mockApi.exportPartChangeLog.mockResolvedValue({ blob, filename: 'TU-1000-A-RevA-change-log.xlsx' });
      renderTab(makeUser({ role: 'quality' }));
      fireEvent.click(await screen.findByRole('button', { name: /export sheet/i }));
      await waitFor(() => expect(saveImportDownload).toHaveBeenCalledWith(blob, 'TU-1000-A-RevA-change-log.xlsx'));
      expect(mockApi.exportPartChangeLog).toHaveBeenCalledWith(7, { revision: 'A' });
    });

    it('All revisions exports without a revision filter', async () => {
      mockApi.exportPartChangeLog.mockResolvedValue({ blob: new Blob(['x']), filename: 'f.xlsx' });
      renderTab(makeUser({ role: 'admin' }), '/parts/7?tab=changes&cl_rev=all');
      fireEvent.click(await screen.findByRole('button', { name: /export sheet/i }));
      await waitFor(() => expect(mockApi.exportPartChangeLog).toHaveBeenCalledWith(7, { revision: undefined }));
    });

    it('a refused export shows the server detail, not a download', async () => {
      const { saveImportDownload } = jest.requireMock('../imports/RecoverableImport');
      mockApi.exportPartChangeLog.mockRejectedValue({
        response: { status: 403, data: { detail: 'Not allowed here' } },
      });
      renderTab(makeUser({ role: 'admin' }));
      fireEvent.click(await screen.findByRole('button', { name: /export sheet/i }));
      expect(await screen.findByText('Not allowed here')).toBeInTheDocument();
      expect(saveImportDownload).not.toHaveBeenCalled();
    });

    it('Import workbook opens the importer', async () => {
      mockApi.getCustomerNames.mockResolvedValue([]);
      renderTab(makeUser({ role: 'manager' }));
      fireEvent.click(await screen.findByRole('button', { name: /import workbook/i }));
      expect(await screen.findByRole('heading', { name: /import change log workbook/i })).toBeInTheDocument();
    });
  });
});
