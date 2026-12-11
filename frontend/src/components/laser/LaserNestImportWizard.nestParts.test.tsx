/**
 * LaserNestImportWizard — the nest PDFs' parts tables (PR 6b).
 *
 * Pins the proposal-vs-commitment contract on the wire:
 *   - an exact find-number match is a SUGGESTION and is sent as no decision (the server stores it
 *     proposed); a confirm / pick is `{part_id, confirm: true}`; a clear is `{part_id: null}`;
 *   - "accept all" confirms only the exact matches, through a confirm dialog;
 *   - a picked unit and a typed unit count re-run the matcher (a pure read), and both ride on the
 *     import; a blank unit count sends no `units` (owner decision Q2: blank skips the check);
 *   - a nest with no parts table imports byte-identical to before (no `parts` key).
 *
 * Fictitious data only (ZZ-100-TEST-A, CNC 99001).
 */

import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import LaserNestImportWizard from './LaserNestImportWizard';
import api from '../../services/api';
import type { LaserNestPackagePreview } from '../../types';
import type { NestPartRowPreview, NestPartsTablePreview } from '../../types/nestParts';
import { selectComboBoxOption } from '../../test-utils/comboBox';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: {
    previewLaserNestPackage: jest.fn(),
    importLaserNestPackage: jest.fn(),
    previewLaserNestPackageStandalone: jest.fn(),
    importLaserNestPackageStandalone: jest.fn(),
    matchLaserNestParts: jest.fn(),
    getParts: jest.fn(),
    getBOMByPart: jest.fn(),
  },
}));

const mockApi = api as jest.Mocked<typeof api>;

const UNIT = { part_id: 500, part_number: 'ZZ-100-TEST-A', part_name: 'Test unit', drawing_number: 'ZZ-100-TEST-A' };

const partRow = (overrides: Partial<NestPartRowPreview>): NestPartRowPreview => ({
  row_index: 1,
  label_no: 1,
  reference_raw: 'ZZ-100-TEST-A ITEM 7',
  find_number: '7',
  flags: [],
  sheet_qty: 4,
  total_qty: 8,
  missing_qty: 0,
  qty_per_run: 2,
  status: 'unmatched',
  candidates: [],
  ...overrides,
});

const table = (rows: NestPartRowPreview[], overrides: Partial<NestPartsTablePreview> = {}): NestPartsTablePreview => ({
  text_found: true,
  table_found: true,
  job: 'ZZ-100-TEST-A-CPI000001',
  cnc_number: '99001',
  runs: 2,
  cnc_mismatch: false,
  rows,
  warnings: [],
  unit: UNIT,
  unit_candidates: [],
  ...overrides,
});

const PROPOSED = partRow({
  row_index: 1,
  label_no: 1,
  status: 'proposed',
  part_id: 71,
  bom_item_id: 901,
  part_number: 'ZZ-100-TEST-A-7',
  part_name: 'Side plate',
});
const UNMATCHED = partRow({
  row_index: 2,
  label_no: 2,
  reference_raw: 'ZZ-100-TEST-A ITEM 27',
  find_number: '27',
  status: 'unmatched',
  reason: 'splice_pieces',
  candidates: [
    { bom_item_id: 902, part_id: 72, part_number: 'ZZ-100-TEST-A-27-1', part_name: 'Rail piece 1', find_number: '27-1' },
    { bom_item_id: 903, part_id: 73, part_number: 'ZZ-100-TEST-A-27-2', part_name: 'Rail piece 2', find_number: '27-2' },
  ],
});

const preview = (parts: NestPartsTablePreview | null): LaserNestPackagePreview => ({
  package_name: 'nests.pdf',
  nest_count: 2,
  total_planned_runs: 4,
  parts_quantity_warnings: [],
  nests: [
    {
      source_file: 'nest-p001.pdf',
      nest_name: '99001',
      cnc_number: '99001',
      planned_runs: 2,
      material: 'A36',
      thickness: '0.25',
      sheet_size: '60x120',
      confidence: 'high',
      source_pages: [1],
      parts_table: parts,
    },
    {
      source_file: 'nest-p002.pdf',
      nest_name: '99002',
      cnc_number: '99002',
      planned_runs: 2,
      material: 'A36',
      thickness: '0.25',
      sheet_size: '60x120',
      confidence: 'high',
      source_pages: [2],
      parts_table: null,
    },
  ],
});

async function openReview() {
  render(<LaserNestImportWizard open onClose={jest.fn()} workOrderId={42} onImported={jest.fn()} />);
  fireEvent.change(screen.getByLabelText(/zip package or nest-report pdf/i), {
    target: { files: [new File(['%PDF-1.4'], 'nests.pdf', { type: 'application/pdf' })] },
  });
  fireEvent.click(screen.getByRole('button', { name: /^preview$/i }));
  await screen.findByRole('button', { name: /import 2 nests/i });
}

function importRows() {
  return mockApi.importLaserNestPackage.mock.calls[0][1].rows ?? [];
}

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.previewLaserNestPackage.mockResolvedValue(preview(table([PROPOSED, UNMATCHED])));
  mockApi.importLaserNestPackage.mockResolvedValue({ child_work_order: { id: 909, work_order_number: 'WO-909' } });
  mockApi.getParts.mockResolvedValue([]);
  mockApi.getBOMByPart.mockResolvedValue({ items: [] });
  mockApi.matchLaserNestParts.mockImplementation(async payload => ({
    nests: payload.nests.map(nest => ({
      key: nest.key,
      unit: UNIT,
      unit_candidates: [],
      rows: [PROPOSED, UNMATCHED],
      warnings: [],
    })),
    quantity_warnings: payload.units ? ['ZZ-100-TEST-A-7: the nest says 3 per unit; the BOM says 2.'] : [],
  }));
});

describe('LaserNestImportWizard — nest parts', () => {
  it('shows a parts toggle only for a nest with a parts table, and counts what is still owed', async () => {
    await openReview();
    const toggles = screen.getAllByTestId('nest-parts-toggle');
    expect(toggles).toHaveLength(1);
    expect(toggles[0]).toHaveTextContent('2 parts · 1 unmatched · 1 to confirm');
    expect(screen.getByTestId('nest-parts-strip')).toHaveTextContent('1 exact match to confirm');
  });

  it('sends an unconfirmed exact match as no decision, and leaves a nest without a table untouched', async () => {
    await openReview();
    fireEvent.click(screen.getByRole('button', { name: /import 2 nests/i }));
    await waitFor(() => expect(mockApi.importLaserNestPackage).toHaveBeenCalled());
    const [withTable, withoutTable] = importRows();
    expect(withTable.parts).toEqual([]);
    expect(withTable).not.toHaveProperty('unit_part_id');
    expect(withTable).not.toHaveProperty('units');
    expect(withoutTable).not.toHaveProperty('parts');
  });

  it('confirms a row, picks a splice piece by hand, and clears nothing it was not asked to', async () => {
    await openReview();
    fireEvent.click(screen.getByRole('button', { name: /show parts for p\. 1/i }));
    const sub = screen.getByTestId('nest-parts-subtable');
    fireEvent.click(within(sub).getByRole('button', { name: /confirm row 1/i }));
    selectComboBoxOption(within(sub).getByRole('combobox', { name: /part for row 2/i }), /27-2/);

    fireEvent.click(screen.getByRole('button', { name: /import 2 nests/i }));
    await waitFor(() => expect(mockApi.importLaserNestPackage).toHaveBeenCalled());
    expect(importRows()[0].parts).toEqual([
      { row_index: 1, part_id: 71, confirm: true },
      { row_index: 2, part_id: 73, confirm: true },
    ]);
  });

  it('accept-all confirms only the exact matches, behind a confirm', async () => {
    await openReview();
    fireEvent.click(within(screen.getByTestId('nest-parts-strip')).getByRole('button', { name: /accept 1 exact match/i }));
    const dialog = await screen.findByRole('dialog', { name: /confirm 1 exact part match/i });
    expect(dialog).toHaveTextContent('#7 — ZZ-100-TEST-A-7 — Side plate');
    fireEvent.click(within(dialog).getByRole('button', { name: /confirm matches/i }));

    fireEvent.click(screen.getByRole('button', { name: /import 2 nests/i }));
    await waitFor(() => expect(mockApi.importLaserNestPackage).toHaveBeenCalled());
    expect(importRows()[0].parts).toEqual([{ row_index: 1, part_id: 71, confirm: true }]);
  });

  it('re-matches when the planner types the unit count, shows the amber check, and sends units', async () => {
    jest.useFakeTimers();
    try {
      await openReview();
      fireEvent.change(screen.getByLabelText(/^units$/i), { target: { value: '4' } });
      await act(async () => {
        jest.advanceTimersByTime(500);
      });
      await waitFor(() => expect(mockApi.matchLaserNestParts).toHaveBeenCalledTimes(1));
      expect(mockApi.matchLaserNestParts.mock.calls[0][0]).toEqual(
        expect.objectContaining({
          units: 4,
          unit_part_id: null,
          nests: [expect.objectContaining({ key: 'nest-p001.pdf', job: 'ZZ-100-TEST-A-CPI000001' })],
        })
      );
      expect(await screen.findByTestId('nest-parts-quantity-warning')).toHaveTextContent('the BOM says 2');
    } finally {
      jest.useRealTimers();
    }
    fireEvent.click(screen.getByRole('button', { name: /import 2 nests/i }));
    await waitFor(() => expect(mockApi.importLaserNestPackage).toHaveBeenCalled());
    expect(importRows()[0].units).toBe(4);
  });

  it('a picked unit re-runs the matcher and rides on the import', async () => {
    await openReview();
    selectComboBoxOption(screen.getByRole('combobox', { name: /unit \(assembly\)/i }), /ZZ-100-TEST-A — Test unit/);
    await waitFor(() => expect(mockApi.matchLaserNestParts).toHaveBeenCalled());
    expect(mockApi.matchLaserNestParts.mock.calls[0][0].unit_part_id).toBe(500);
    await waitFor(() => expect(screen.queryByText(/matching parts/i)).not.toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: /import 2 nests/i }));
    await waitFor(() => expect(mockApi.importLaserNestPackage).toHaveBeenCalled());
    expect(importRows()[0].unit_part_id).toBe(500);
  });

  it('flags a CNC number the parts table prints differently', async () => {
    mockApi.previewLaserNestPackage.mockResolvedValue(
      preview(table([PROPOSED], { cnc_mismatch: true, cnc_number: '99009', warnings: ['CNC differs'] }))
    );
    await openReview();
    expect(screen.getByTestId('nest-parts-cnc-mismatch')).toHaveTextContent('Report prints CNC 99009');
  });
});
