/**
 * LaserNestImportWizard — the explicit AI read of a text-less nest PDF's parts table (PR 6d).
 *
 * Pins:
 *   - "Read with AI" is offered only on a nest whose PDF has NO text layer and no rows; a text PDF
 *     never offers it, and nothing calls the AI on preview (explicit action only);
 *   - the read is non-optimistic: a loading state, and rows appear only from the server's answer;
 *   - a refusal (AI reading off for the company) is shown verbatim and leaves the nest unread;
 *   - AI rows render as proposals tagged "AI read" and are read-only in the wizard (the server refuses
 *     a confirmed AI row): the import sends the read's `ai_read_token` and no decisions, accept-all
 *     skips them, and a text-layer nest imports exactly as before;
 *   - a server-folder import (no upload) offers no AI read (the read is bound to the uploaded file).
 *
 * Fictitious data only (ZZ-100-TEST-A, CNC 99001).
 */

import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import LaserNestImportWizard from './LaserNestImportWizard';
import api from '../../services/api';
import type { LaserNestPackagePreview } from '../../types';
import type { NestPartRowPreview, NestPartsAiReadResponse, NestPartsTablePreview } from '../../types/nestParts';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: {
    previewLaserNestPackage: jest.fn(),
    importLaserNestPackage: jest.fn(),
    previewLaserNestPackageStandalone: jest.fn(),
    importLaserNestPackageStandalone: jest.fn(),
    matchLaserNestParts: jest.fn(),
    aiReadLaserNestParts: jest.fn(),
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

const PROPOSED = partRow({
  status: 'proposed',
  part_id: 71,
  bom_item_id: 901,
  part_number: 'ZZ-100-TEST-A-7',
  part_name: 'Side plate',
});
const DUPLICATE = partRow({
  row_index: 2,
  label_no: 2,
  reference_raw: 'ZZ-100-TEST-A ITEM 9',
  find_number: '9',
  reason: 'ambiguous',
});

const TEXT_LESS: NestPartsTablePreview = {
  text_found: false,
  table_found: false,
  job: null,
  cnc_number: null,
  runs: null,
  cnc_mismatch: false,
  rows: [],
  warnings: [],
  unit: null,
  unit_candidates: [],
};

const TEXT_TABLE: NestPartsTablePreview = {
  ...TEXT_LESS,
  text_found: true,
  table_found: true,
  job: 'ZZ-100-TEST-A-CPI000001',
  cnc_number: '99002',
  runs: 2,
  rows: [PROPOSED],
  unit: UNIT,
};

const AI_READ: NestPartsAiReadResponse = {
  read_by: 'ai',
  source_file: 'nest-p001.pdf',
  model: 'test-model',
  ai_read_token: 'test-ai-read-token',
  parts_table: {
    ...TEXT_LESS,
    table_found: true,
    job: 'ZZ-100-TEST-A-CPI000001',
    cnc_number: '99001',
    runs: 2,
    rows: [PROPOSED, DUPLICATE],
    unit: UNIT,
    source: 'ai',
  },
  quantity_warnings: [],
  prompt_version: '1.0.0',
};

const preview = (): LaserNestPackagePreview => ({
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
      parts_table: TEXT_LESS,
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
      parts_table: TEXT_TABLE,
    },
  ],
});

const UPLOAD = new File(['%PDF-1.4'], 'nests.pdf', { type: 'application/pdf' });

async function openReview() {
  render(<LaserNestImportWizard open onClose={jest.fn()} workOrderId={42} onImported={jest.fn()} />);
  fireEvent.change(screen.getByLabelText(/zip package or nest-report pdf/i), { target: { files: [UPLOAD] } });
  fireEvent.click(screen.getByRole('button', { name: /^preview$/i }));
  await screen.findByRole('button', { name: /import 2 nests/i });
}

function aiButtons() {
  return screen.queryAllByRole('button', { name: /read the parts table of .* with ai/i });
}

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.previewLaserNestPackage.mockResolvedValue(preview());
  mockApi.importLaserNestPackage.mockResolvedValue({ child_work_order: { id: 909, work_order_number: 'WO-909' } });
  mockApi.getParts.mockResolvedValue([]);
  mockApi.getBOMByPart.mockResolvedValue({ items: [] });
  mockApi.matchLaserNestParts.mockResolvedValue({ nests: [], quantity_warnings: [] });
});

describe('LaserNestImportWizard — Read with AI (PR 6d)', () => {
  it('offers the AI read only on the text-less nest, and never calls it on preview', async () => {
    await openReview();
    expect(aiButtons()).toHaveLength(1);
    expect(aiButtons()[0]).toHaveAccessibleName(/p\. 1/i);
    expect(mockApi.aiReadLaserNestParts).not.toHaveBeenCalled();
  });

  it('shows the server refusal verbatim and leaves the nest unread', async () => {
    mockApi.aiReadLaserNestParts.mockRejectedValueOnce({
      response: { status: 409, data: { detail: 'AI reading is turned off for this company.' } },
    });
    await openReview();
    fireEvent.click(aiButtons()[0]);
    const cell = screen.getByTestId('nest-parts-ai-read');
    expect(await within(cell).findByRole('alert')).toHaveTextContent('AI reading is turned off for this company.');
    expect(aiButtons()).toHaveLength(1);
    expect(screen.queryByTestId('nest-parts-ai-tag')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: /import 2 nests/i }));
    await waitFor(() => expect(mockApi.importLaserNestPackage).toHaveBeenCalled());
    const [textLess] = mockApi.importLaserNestPackage.mock.calls[0][1].rows ?? [];
    expect(textLess).not.toHaveProperty('parts');
    expect(textLess).not.toHaveProperty('ai_read_token');
  });

  it('reads non-optimistically, tags the AI rows read-only, and imports them by the signed read', async () => {
    let resolveRead: (value: NestPartsAiReadResponse) => void = () => undefined;
    mockApi.aiReadLaserNestParts.mockImplementationOnce(
      () =>
        new Promise(resolve => {
          resolveRead = resolve;
        })
    );
    await openReview();
    fireEvent.click(aiButtons()[0]);
    expect(await screen.findByText('Reading with AI…')).toBeInTheDocument();
    expect(mockApi.aiReadLaserNestParts).toHaveBeenCalledWith({
      file: UPLOAD,
      source_file: 'nest-p001.pdf',
      source_pages: [1],
      unit_part_id: null,
      units: null,
      cnc_number: '99001',
    });
    // Nothing renders until the server answers.
    expect(screen.queryByTestId('nest-parts-ai-tag')).toBeNull();
    await act(async () => {
      resolveRead(AI_READ);
    });

    expect(aiButtons()).toHaveLength(0);
    const sub = screen.getByTestId('nest-parts-subtable');
    expect(within(sub).getAllByTestId('nest-parts-ai-tag').length).toBeGreaterThan(0);
    // Proposals only: no confirm, and the picker is locked (the worklist is where a person confirms).
    expect(within(sub).queryByRole('button', { name: /confirm row/i })).toBeNull();
    expect(within(sub).getByRole('combobox', { name: /part for row 1/i })).toBeDisabled();
    expect(within(sub).getByTestId('nest-parts-ai-note')).toHaveTextContent(/proposals only/i);

    fireEvent.click(screen.getByRole('button', { name: /import 2 nests/i }));
    await waitFor(() => expect(mockApi.importLaserNestPackage).toHaveBeenCalled());
    const [aiNest, textNest] = mockApi.importLaserNestPackage.mock.calls[0][1].rows ?? [];
    expect(aiNest.parts).toEqual([]);
    expect(aiNest.ai_read_token).toBe('test-ai-read-token');
    // A text-layer nest stays exactly as before.
    expect(textNest.parts).toEqual([]);
    expect(textNest).not.toHaveProperty('ai_read_token');
  });

  it('accept-all confirms only the text-layer matches, never an AI row', async () => {
    mockApi.aiReadLaserNestParts.mockResolvedValueOnce(AI_READ);
    await openReview();
    fireEvent.click(aiButtons()[0]);
    await screen.findByTestId('nest-parts-subtable');
    const strip = screen.getByTestId('nest-parts-strip');
    fireEvent.click(within(strip).getByRole('button', { name: /accept 1 exact match/i }));
    const dialog = await screen.findByRole('dialog', { name: /confirm 1 exact part match/i });
    fireEvent.click(within(dialog).getByRole('button', { name: /confirm matches/i }));
    fireEvent.click(screen.getByRole('button', { name: /import 2 nests/i }));
    await waitFor(() => expect(mockApi.importLaserNestPackage).toHaveBeenCalled());
    const [aiNest, textNest] = mockApi.importLaserNestPackage.mock.calls[0][1].rows ?? [];
    expect(aiNest.parts).toEqual([]);
    expect(textNest.parts).toEqual([{ row_index: 1, part_id: 71, confirm: true }]);
  });

  it('a unit-count re-match after the read keeps the rows AI-read, read-only and imported by the token', async () => {
    mockApi.aiReadLaserNestParts.mockResolvedValueOnce(AI_READ);
    mockApi.matchLaserNestParts.mockImplementation(async payload => ({
      nests: payload.nests.map(nest => ({
        key: nest.key,
        unit: UNIT,
        unit_candidates: [],
        // The matcher echoes rows without any AI marker: the wizard must not lose the AI provenance.
        rows: nest.key === 'nest-p001.pdf' ? [PROPOSED, DUPLICATE] : [PROPOSED],
        warnings: [],
      })),
      quantity_warnings: [],
    }));
    await openReview();
    fireEvent.click(aiButtons()[0]);
    await screen.findByTestId('nest-parts-subtable');

    jest.useFakeTimers();
    try {
      fireEvent.change(screen.getByLabelText(/^units$/i), { target: { value: '4' } });
      await act(async () => {
        jest.advanceTimersByTime(500);
      });
    } finally {
      jest.useRealTimers();
    }
    await waitFor(() => expect(mockApi.matchLaserNestParts).toHaveBeenCalledTimes(1));
    // The AI nest's transcribed rows are re-matched like any other nest's.
    const matchedKeys = mockApi.matchLaserNestParts.mock.calls[0][0].nests.map(nest => nest.key);
    expect(matchedKeys).toEqual(expect.arrayContaining(['nest-p001.pdf', 'nest-p002.pdf']));
    await waitFor(() => expect(screen.queryByText(/matching parts/i)).not.toBeInTheDocument());

    const sub = screen.getByTestId('nest-parts-subtable');
    expect(within(sub).getAllByTestId('nest-parts-ai-tag').length).toBeGreaterThan(0);
    expect(within(sub).queryByRole('button', { name: /confirm row/i })).toBeNull();
    expect(within(sub).getByRole('combobox', { name: /part for row 1/i })).toBeDisabled();
    expect(aiButtons()).toHaveLength(0);

    fireEvent.click(screen.getByRole('button', { name: /import 2 nests/i }));
    await waitFor(() => expect(mockApi.importLaserNestPackage).toHaveBeenCalled());
    const [aiNest] = mockApi.importLaserNestPackage.mock.calls[0][1].rows ?? [];
    expect(aiNest.parts).toEqual([]);
    expect(aiNest.ai_read_token).toBe('test-ai-read-token');
    expect(aiNest.units).toBe(4);
  });

  it('offers no AI read for a server-folder import', async () => {
    render(<LaserNestImportWizard open onClose={jest.fn()} workOrderId={42} onImported={jest.fn()} />);
    fireEvent.change(screen.getByLabelText(/server folder path/i), { target: { value: '/srv/nests/test' } });
    fireEvent.click(screen.getByRole('button', { name: /^preview$/i }));
    await screen.findByRole('button', { name: /import 2 nests/i });
    expect(aiButtons()).toHaveLength(0);
  });
});
