/**
 * Unmatched Nest Parts worklist (PR 6b). The list is a pure read; the one write is Assign /
 * Confirm on a row — non-optimistic, the server's refusal shown verbatim, the list re-read after a
 * success. Fictitious data only.
 */

import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import api from '../services/api';
import UnmatchedNestParts, { unmatchedRowOptions } from './UnmatchedNestParts';
import { ToastProvider } from '../components/ui';
import { selectComboBoxOption } from '../test-utils/comboBox';
import type { UnmatchedNestPartListResponse, UnmatchedNestPartRow } from '../types/nestParts';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    getUnmatchedNestParts: jest.fn(),
    updateLaserNestPart: jest.fn(),
  },
}));

const mockedApi = api as jest.Mocked<typeof api>;

const LINE_7 = { bom_item_id: 901, part_id: 71, part_number: 'ZZ-100-TEST-A-7', part_name: 'Side plate', find_number: '7' };
const LINE_27_1 = { bom_item_id: 902, part_id: 72, part_number: 'ZZ-100-TEST-A-27-1', part_name: 'Rail 1', find_number: '27-1' };
const LINE_27_2 = { bom_item_id: 903, part_id: 73, part_number: 'ZZ-100-TEST-A-27-2', part_name: 'Rail 2', find_number: '27-2' };

function row(overrides: Partial<UnmatchedNestPartRow> = {}): UnmatchedNestPartRow {
  return {
    id: 1,
    laser_nest_id: 11,
    row_index: 2,
    status: 'unmatched',
    match_source: 'auto',
    version: 3,
    nest_label: '99001',
    nest_name: '99001',
    cnc_number: '99001',
    revision: 'A',
    work_order_id: 77,
    work_order_number: 'WO-0077',
    work_order_status: 'released',
    parent_work_order_id: null,
    unit_number: 'TU-1000-A',
    unit_part_id: 500,
    unit_part_number: 'ZZ-100-TEST-A',
    unit_part_name: 'Test unit',
    find_number: '27',
    flags: [],
    reference_raw: 'ZZ-100-TEST-A ITEM 27',
    sheet_qty: 4,
    total_qty: 8,
    missing_qty: 0,
    runs_at_parse: 2,
    part_id: null,
    part_number: null,
    part_name: null,
    reason: 'splice_pieces',
    candidates: [LINE_27_1, LINE_27_2],
    has_document: true,
    created_at: '2026-12-10T15:00:00Z',
    ...overrides,
  };
}

const list = (items: UnmatchedNestPartRow[], total = items.length): UnmatchedNestPartListResponse => ({
  items,
  total,
  limit: 50,
  offset: 0,
  unit_lines: { '500': [LINE_7, LINE_27_1, LINE_27_2] },
});

function renderPage(path = '/laser-nests/unmatched-parts') {
  return render(
    <ToastProvider>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/laser-nests/unmatched-parts" element={<UnmatchedNestParts />} />
        </Routes>
      </MemoryRouter>
    </ToastProvider>
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  mockedApi.getUnmatchedNestParts.mockResolvedValue(list([row()]));
});

describe('unmatchedRowOptions', () => {
  it('puts the proposed part first, then candidates, then the unit BOM, without duplicates', () => {
    const options = unmatchedRowOptions(row({ part_id: 71, part_number: 'ZZ-100-TEST-A-7', find_number: '7' }), [
      LINE_7,
      LINE_27_1,
    ]);
    expect(options.map(option => [option.value, option.group])).toEqual([
      ['71', 'Proposed'],
      ['72', 'Candidates'],
      ['73', 'Candidates'],
    ]);
  });
});

describe('UnmatchedNestParts', () => {
  it('reads the unmatched view by default with the URL filters, and shows why each row is here', async () => {
    renderPage('/laser-nests/unmatched-parts?work_order_id=77');
    await screen.findByText('WO-0077');
    expect(mockedApi.getUnmatchedNestParts).toHaveBeenCalledWith(
      expect.objectContaining({ status: 'unmatched', work_order_id: 77, limit: 50, offset: 0 })
    );
    expect(screen.getAllByText(/splice/i).length).toBeGreaterThan(0);
    expect(screen.getByText('ZZ-100-TEST-A ITEM 27')).toBeInTheDocument();
  });

  it('switches to the proposals view', async () => {
    renderPage();
    await screen.findByText('WO-0077');
    fireEvent.click(screen.getByRole('tab', { name: /to confirm/i }));
    await waitFor(() =>
      expect(mockedApi.getUnmatchedNestParts).toHaveBeenLastCalledWith(expect.objectContaining({ status: 'proposed' }))
    );
  });

  it('assigns a picked part with the row version, then re-reads the list', async () => {
    mockedApi.updateLaserNestPart.mockResolvedValue({
      id: 1,
      laser_nest_id: 11,
      row_index: 2,
      status: 'confirmed',
      part_id: 73,
      part_number: 'ZZ-100-TEST-A-27-2',
      version: 4,
    });
    renderPage();
    await screen.findByText('WO-0077');
    const assign = screen.getByRole('button', { name: /assign the part for row 2/i });
    expect(assign).toBeDisabled();
    selectComboBoxOption(screen.getByRole('combobox', { name: /part for row 2 of CNC 99001/i }), /27-2 — ZZ-100-TEST-A-27-2/);
    fireEvent.click(assign);
    await waitFor(() =>
      expect(mockedApi.updateLaserNestPart).toHaveBeenCalledWith(1, { part_id: 73, confirm: true, version: 3 })
    );
    await waitFor(() => expect(mockedApi.getUnmatchedNestParts).toHaveBeenCalledTimes(2));
    expect(await screen.findByText(/ZZ-100-TEST-A-27-2 confirmed for CNC# 99001/)).toBeInTheDocument();
  });

  it('confirms a proposal as is, and shows a refusal verbatim without re-reading', async () => {
    mockedApi.getUnmatchedNestParts.mockResolvedValue(
      list([row({ status: 'proposed', part_id: 71, part_number: 'ZZ-100-TEST-A-7', find_number: '7', reason: null })])
    );
    mockedApi.updateLaserNestPart.mockRejectedValue({
      response: { status: 409, data: { detail: 'This row changed since you loaded it.' } },
    });
    renderPage('/laser-nests/unmatched-parts?status=proposed');
    await screen.findByText('WO-0077');
    fireEvent.click(screen.getByRole('button', { name: /confirm the part for row 2/i }));
    expect(await screen.findByText('This row changed since you loaded it.')).toBeInTheDocument();
    expect(mockedApi.updateLaserNestPart).toHaveBeenCalledWith(1, { part_id: 71, confirm: true, version: 3 });
    expect(mockedApi.getUnmatchedNestParts).toHaveBeenCalledTimes(1);
  });

  it('shows an empty state when every nest part has a part', async () => {
    mockedApi.getUnmatchedNestParts.mockResolvedValue(list([]));
    renderPage();
    expect(await screen.findByText('Every nest part has a part')).toBeInTheDocument();
    const table = screen.queryByRole('table');
    if (table) expect(within(table).queryByText('WO-0077')).not.toBeInTheDocument();
  });
});
