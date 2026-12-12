/**
 * Part Nests tab (PR 6b): the nests that cut a part — live links and the link history. A pure
 * read. Fictitious data only.
 */

import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import api from '../../services/api';
import PartNestsTab, { partNestEventText } from './PartNestsTab';
import { ToastProvider } from '../ui';
import type { PartNestEntry, PartNestList } from '../../types/nestParts';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: { getPartNests: jest.fn(), fetchLaserNestDocument: jest.fn() },
}));

const mockedApi = api as jest.Mocked<typeof api>;

const entry = (overrides: Partial<PartNestEntry> = {}): PartNestEntry => ({
  source: 'live',
  laser_nest_id: 11,
  nest_exists: true,
  nest_label: '99001',
  nest_name: '99001',
  cnc_number: '99001',
  revision: 'B',
  status: 'confirmed',
  event: null,
  match_source: 'auto',
  row_index: 1,
  find_number: '7',
  reference_raw: 'ZZ-100-TEST-A ITEM 7',
  sheet_qty: 4,
  qty_per_run: 2,
  total_qty: 8,
  missing_qty: 0,
  planned_runs: 2,
  completed_runs: 1,
  work_order_id: 77,
  work_order_number: 'WO-0077',
  work_order_status: 'in_progress',
  unit_number: 'TU-1000-A',
  unit_part_id: 500,
  unit_part_number: 'ZZ-100-TEST-A',
  document_id: 5,
  has_document: true,
  confirmed_by: 3,
  confirmed_by_name: 'Test Planner',
  confirmed_at: '2026-12-10T15:00:00Z',
  recorded_at: null,
  ...overrides,
});

const page = (items: PartNestEntry[], extra: Partial<PartNestList> = {}): PartNestList => ({
  items,
  total: items.length,
  live_count: items.filter(item => item.source === 'live').length,
  record_count: items.filter(item => item.source === 'record').length,
  ...extra,
});

function renderTab(highlightNestId: number | null = null) {
  return render(
    <ToastProvider>
      <MemoryRouter>
        <PartNestsTab partId={71} highlightNestId={highlightNestId} />
      </MemoryRouter>
    </ToastProvider>
  );
}

beforeEach(() => jest.clearAllMocks());

describe('PartNestsTab', () => {
  it('reads the first page and lists live links with the job and quantities', async () => {
    mockedApi.getPartNests.mockResolvedValue(page([entry()]));
    renderTab();
    expect(await screen.findByText('WO-0077')).toBeInTheDocument();
    expect(mockedApi.getPartNests).toHaveBeenCalledWith(71, expect.objectContaining({ limit: 50, offset: 0 }));
    expect(screen.getByText(/1 live · 0 history/)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'WO-0077' })).toHaveAttribute('href', '/work-orders/77');
  });

  it('shows a history row by its event, with no job link and no PDF for a deleted nest', async () => {
    mockedApi.getPartNests.mockResolvedValue(
      page([
        entry({
          source: 'record',
          status: null,
          event: 'work_order_deleted',
          nest_exists: false,
          has_document: false,
          recorded_at: '2026-12-09T15:00:00Z',
        }),
      ])
    );
    renderTab();
    const record = await screen.findByTestId('part-nest-record');
    expect(record).toHaveTextContent(partNestEventText('work_order_deleted'));
    expect(screen.queryByRole('link', { name: 'WO-0077' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /pdf/i })).not.toBeInTheDocument();
  });

  it('marks the nest the change log pointed at', async () => {
    mockedApi.getPartNests.mockResolvedValue(page([entry(), entry({ laser_nest_id: 12, cnc_number: '99002', nest_label: '99002' })]));
    renderTab(12);
    const badge = await screen.findByTestId('part-nest-highlight');
    expect(badge).toHaveTextContent(/change log/i);
    expect(screen.getAllByTestId('part-nest-highlight')).toHaveLength(1);
  });

  it('shows an empty state when no nest cuts the part', async () => {
    mockedApi.getPartNests.mockResolvedValue(page([]));
    renderTab();
    await waitFor(() => expect(mockedApi.getPartNests).toHaveBeenCalled());
    expect(await screen.findByText('No laser nest names this part')).toBeInTheDocument();
  });
});

describe('PartNestsTab same-as (PR 10a)', () => {
  function SearchProbe() {
    return <output data-testid="search">{useLocation().search}</output>;
  }
  const renderGrouped = (initial = '/parts/71?tab=nests', siblings = 1) =>
    render(
      <ToastProvider>
        <MemoryRouter initialEntries={[initial]}>
          <PartNestsTab partId={71} sameAsSiblingCount={siblings} />
          <SearchProbe />
        </MemoryRouter>
      </ToastProvider>
    );
  const lastParams = () => mockedApi.getPartNests.mock.calls[mockedApi.getPartNests.mock.calls.length - 1][1];

  it('offers no toggle and sends no flag when the part is in no group', async () => {
    mockedApi.getPartNests.mockResolvedValue(page([entry()]));
    renderGrouped('/parts/71?tab=nests&same_as=1', 0);
    await screen.findByText('WO-0077');
    expect(screen.queryByTestId('same-as-toggle')).not.toBeInTheDocument();
    expect(lastParams()).toEqual({ limit: 50, offset: 0 });
  });

  it('the toggle sends include_same_as and writes ?same_as=1', async () => {
    mockedApi.getPartNests.mockResolvedValue(page([entry()]));
    renderGrouped();
    fireEvent.click(await screen.findByRole('checkbox', { name: 'Include same-as parts (1)' }));
    await waitFor(() => expect(lastParams()).toEqual({ limit: 50, offset: 0, include_same_as: true }));
    expect(screen.getByTestId('search')).toHaveTextContent('same_as=1');
  });

  it("chips a sibling's rows with its part, never the part on screen", async () => {
    mockedApi.getPartNests.mockResolvedValue(
      page([
        entry({ member_part_id: 71, member_part_number: 'TU-1000-A-29-2' }),
        entry({ row_index: 2, member_part_id: 72, member_part_number: 'TU-2000-B-31-2', work_order_number: 'WO-0078' }),
      ])
    );
    renderGrouped('/parts/71?tab=nests&same_as=1');
    await screen.findByText('WO-0078');
    expect(lastParams()).toEqual(expect.objectContaining({ include_same_as: true }));
    const chips = screen.getAllByTestId('same-as-sibling-chip');
    expect(new Set(chips.map(chip => chip.textContent))).toEqual(new Set(['from TU-2000-B-31-2']));
  });
});
