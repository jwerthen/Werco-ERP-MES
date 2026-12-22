/**
 * Laser Nest Parts Backfill (PR 6c) — the review screen over stored nest PDFs.
 *
 * Pins: the preview is the only call on load (no write); a proposed row is never
 * sent until the planner accepts it; "Accept all exact matches" commits only the
 * exact matches; a picked candidate is sent, an unpicked unmatched row is not;
 * the save goes through a confirm and is non-optimistic (a 409 is shown verbatim
 * and the list is re-read); a unit pick / unit count re-runs the pure-read match
 * and its advisory quantity warnings; a text-less PDF is listed for manual work.
 *
 * Fictitious data only (ZZ-100-TEST-A, CNC 99001).
 */

import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import api from '../services/api';
import LaserNestPartsBackfill from './LaserNestPartsBackfill';
import { ToastProvider } from '../components/ui';
import type {
  NestPartsBackfillAiReadResponse,
  NestPartRowPreview,
  NestPartsBackfillNest,
  NestPartsBackfillPreviewResponse,
  NestPartsMatchResponse,
  NestPartsTablePreview,
} from '../types/laserNestPartsBackfill';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    previewLaserNestPartsBackfill: jest.fn(),
    matchBackfillNestParts: jest.fn(),
    commitLaserNestPartsBackfill: jest.fn(),
    commitLaserNestPartsBackfillUnit: jest.fn(),
    aiReadBackfillNestParts: jest.fn(),
  },
}));

const mockedApi = api as jest.Mocked<typeof api>;

const UNIT = { part_id: 900, part_number: 'ZZ-100-TEST-A', part_name: 'Test unit', drawing_number: 'ZZ-100-TEST-A' };

function row(overrides: Partial<NestPartRowPreview> = {}): NestPartRowPreview {
  return {
    row_index: 1,
    label_no: 1,
    reference_raw: 'ZZ-100-TEST-A ITEM 29 SIDE PANEL',
    find_number: '29',
    flags: [],
    sheet_qty: 4,
    total_qty: 8,
    missing_qty: 0,
    status: 'proposed',
    part_id: 501,
    bom_item_id: 71,
    part_number: 'ZZ-100-TEST-A-29',
    part_name: 'Side panel',
    reason: null,
    candidates: [],
    ...overrides,
  };
}

const EXACT = row();
const SPLICE = row({
  row_index: 2,
  label_no: 2,
  reference_raw: 'ZZ-100-TEST-A ITEM 27 RAIL',
  find_number: '27',
  status: 'unmatched',
  part_id: null,
  bom_item_id: null,
  part_number: null,
  part_name: null,
  reason: 'splice_pieces',
  candidates: [
    {
      bom_item_id: 81,
      part_id: 601,
      part_number: 'ZZ-100-TEST-A-27-1',
      part_name: 'Rail piece 1',
      find_number: '27-1',
      quantity_per_unit: 1,
      not_laser_cut: false,
    },
    {
      bom_item_id: 82,
      part_id: 602,
      part_number: 'ZZ-100-TEST-A-27-2',
      part_name: 'Rail piece 2',
      find_number: '27-2',
      quantity_per_unit: 1,
      not_laser_cut: false,
    },
  ],
});
const NO_FIND = row({
  row_index: 3,
  label_no: 3,
  reference_raw: 'BRACKET',
  find_number: null,
  status: 'unmatched',
  part_id: null,
  bom_item_id: null,
  part_number: null,
  part_name: null,
  reason: 'no_find_number',
});

function table(overrides: Partial<NestPartsTablePreview> = {}): NestPartsTablePreview {
  return {
    text_found: true,
    table_found: true,
    job: 'ZZ-100-TEST-A-CPI000001',
    cnc_number: '99001',
    runs: 2,
    cnc_mismatch: false,
    rows: [EXACT, SPLICE, NO_FIND],
    warnings: [],
    unit: UNIT,
    unit_candidates: [],
    ...overrides,
  };
}

function nest(overrides: Partial<NestPartsBackfillNest> = {}): NestPartsBackfillNest {
  return {
    laser_nest_id: 11,
    document_id: 5,
    nest_name: 'Nest 1',
    cnc_number: '99001',
    work_order_id: 77,
    work_order_number: 'WO-0077',
    unit_number: 'U-1',
    can_commit: true,
    parts_table: table(),
    ...overrides,
  };
}

function preview(nests: NestPartsBackfillNest[], total = nests.length): NestPartsBackfillPreviewResponse {
  return { total, limit: 25, offset: 0, nests, quantity_warnings: [] };
}

function renderPage(initial = '/laser-nests/parts-backfill') {
  return render(
    <ToastProvider>
      <MemoryRouter initialEntries={[initial]}>
        <Routes>
          <Route path="/laser-nests/parts-backfill" element={<LaserNestPartsBackfill />} />
        </Routes>
      </MemoryRouter>
    </ToastProvider>
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  mockedApi.previewLaserNestPartsBackfill.mockResolvedValue(preview([nest()]));
  mockedApi.commitLaserNestPartsBackfill.mockResolvedValue({
    nests: [{ laser_nest_id: 11, rows_written: 3, confirmed: 1, unmatched: 2 }],
  });
  mockedApi.commitLaserNestPartsBackfillUnit.mockResolvedValue({
    nests: [{ laser_nest_id: 11, rows_written: 3, confirmed: 0, unmatched: 3, unit_part_id: 900 }],
  });
});

async function openConfirmAndSave() {
  const dialog = await screen.findByRole('dialog');
  // The commit resolves at once; act() flushes the save's follow-up state.
  await act(async () => {
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save links' }));
  });
}

test('loads the pure-read preview and writes nothing on load', async () => {
  renderPage('/laser-nests/parts-backfill?page=2&work_order_id=77');
  expect(await screen.findByText('ZZ-100-TEST-A-29')).toBeInTheDocument();
  expect(mockedApi.previewLaserNestPartsBackfill).toHaveBeenCalledWith({ limit: 25, offset: 25, work_order_id: 77 });
  expect(mockedApi.commitLaserNestPartsBackfill).not.toHaveBeenCalled();
  expect(mockedApi.matchBackfillNestParts).not.toHaveBeenCalled();
  // Nothing accepted yet: the save is disabled.
  expect(screen.getByRole('button', { name: /Save accepted links/ })).toBeDisabled();
  // Unmatched reasons are explained; a row with no candidate needs manual linking.
  expect(screen.getByText('Splice pieces — pick the piece')).toBeInTheDocument();
  expect(screen.getByText('Needs manual linking')).toBeInTheDocument();
});

test('accept all exact matches sends only the exact rows, after a confirm, then re-reads', async () => {
  renderPage();
  await screen.findByText('ZZ-100-TEST-A-29');
  fireEvent.click(screen.getByRole('button', { name: /Accept all exact matches/ }));
  expect(screen.getByRole('checkbox', { name: 'Accept row 1' })).toBeChecked();

  fireEvent.click(screen.getByRole('button', { name: 'Save accepted links (1)' }));
  // The confirm comes first; nothing is sent until it is confirmed.
  expect(mockedApi.commitLaserNestPartsBackfill).not.toHaveBeenCalled();
  await openConfirmAndSave();

  await waitFor(() => expect(mockedApi.commitLaserNestPartsBackfill).toHaveBeenCalledTimes(1));
  expect(mockedApi.commitLaserNestPartsBackfill).toHaveBeenCalledWith({
    nests: [
      {
        laser_nest_id: 11,
        document_id: 5,
        unit_part_id: 900,
        units: null,
        accepted: [{ row_index: 1, part_id: 501 }],
      },
    ],
  });
  expect(
    await screen.findByText('Saved 1 part link on 1 nest; 2 rows left unmatched for manual linking.')
  ).toBeInTheDocument();
  await waitFor(() => expect(mockedApi.previewLaserNestPartsBackfill).toHaveBeenCalledTimes(2));
});

test('a picked splice piece is sent; an unpicked unmatched row is not', async () => {
  renderPage();
  await screen.findByText('ZZ-100-TEST-A-29');
  fireEvent.change(screen.getByRole('combobox', { name: 'Pick a part for row 2' }), { target: { value: '602' } });
  const card = screen.getByTestId('backfill-nest-11');
  fireEvent.click(within(card).getByRole('button', { name: 'Save 1 link' }));
  await openConfirmAndSave();
  await waitFor(() => expect(mockedApi.commitLaserNestPartsBackfill).toHaveBeenCalled());
  const body = mockedApi.commitLaserNestPartsBackfill.mock.calls[0][0];
  expect(body.nests[0].accepted).toEqual([{ row_index: 2, part_id: 602 }]);
  await screen.findByText(/Saved 1 part link on 1 nest/);
  await waitFor(() => expect(mockedApi.previewLaserNestPartsBackfill).toHaveBeenCalledTimes(2));
});

test('a 409 is shown verbatim and the list is re-read (non-optimistic)', async () => {
  mockedApi.commitLaserNestPartsBackfill.mockRejectedValueOnce({
    response: { status: 409, data: { detail: 'Laser nest 99001 already has parts; re-read the backfill.' } },
  });
  renderPage();
  await screen.findByText('ZZ-100-TEST-A-29');
  fireEvent.click(screen.getByRole('checkbox', { name: 'Accept row 1' }));
  fireEvent.click(screen.getByRole('button', { name: 'Save accepted links (1)' }));
  await openConfirmAndSave();
  expect(await screen.findByText('Laser nest 99001 already has parts; re-read the backfill.')).toBeInTheDocument();
  await waitFor(() => expect(mockedApi.previewLaserNestPartsBackfill).toHaveBeenCalledTimes(2));
  expect(screen.queryByText(/Saved \d+ part link/)).not.toBeInTheDocument();
});

test('saving a nest with nothing accepted sends an empty accepted list (rows stored unmatched)', async () => {
  renderPage();
  await screen.findByText('ZZ-100-TEST-A-29');
  // Page-level save needs at least one accepted row.
  expect(screen.getByRole('button', { name: /Save accepted links/ })).toBeDisabled();
  fireEvent.click(within(screen.getByTestId('backfill-nest-11')).getByRole('button', { name: 'Save, none accepted' }));
  await openConfirmAndSave();
  await waitFor(() => expect(mockedApi.commitLaserNestPartsBackfill).toHaveBeenCalled());
  expect(mockedApi.commitLaserNestPartsBackfill.mock.calls[0][0].nests[0].accepted).toEqual([]);
  await waitFor(() => expect(mockedApi.previewLaserNestPartsBackfill).toHaveBeenCalledTimes(2));
});

test('page-level quantity warnings from the preview are shown as advisory notes', async () => {
  mockedApi.previewLaserNestPartsBackfill.mockResolvedValue({
    ...preview([nest()]),
    quantity_warnings: ['ZZ-100-TEST-A-29: the nests of this job print different job totals (8, 10).'],
  });
  renderPage();
  expect(await screen.findByTestId('backfill-quantity-warnings')).toHaveTextContent('different job totals');
  // Advisory only: accepting is still possible.
  expect(screen.getByRole('checkbox', { name: 'Accept row 1' })).not.toBeDisabled();
});

test('picking the unit re-runs the pure-read match; the unit count feeds the advisory quantity check', async () => {
  const noUnit = table({
    unit: null,
    unit_candidates: [UNIT, { ...UNIT, part_id: 901, part_number: 'ZZ-100-TEST-AB', drawing_number: 'ZZ-100-TEST-AB' }],
    warnings: ['Several units match this job equally: pick the unit.'],
    rows: [row({ status: 'unmatched', part_id: null, part_number: null, part_name: null, reason: 'no_unit' })],
  });
  mockedApi.previewLaserNestPartsBackfill.mockResolvedValue(preview([nest({ parts_table: noUnit })]));
  const matched: NestPartsMatchResponse = {
    nests: [{ key: '11', unit: UNIT, unit_candidates: [], rows: [EXACT], warnings: [] }],
    quantity_warnings: ['ZZ-100-TEST-A-29: a job total of 8 over 3 units is not even.'],
  };
  mockedApi.matchBackfillNestParts.mockResolvedValue(matched);

  renderPage();
  expect(await screen.findByText('No unit — pick the unit first')).toBeInTheDocument();
  fireEvent.change(screen.getByRole('combobox', { name: /Unit/ }), { target: { value: '900' } });
  await waitFor(() => expect(mockedApi.matchBackfillNestParts).toHaveBeenCalledTimes(1));
  expect(mockedApi.matchBackfillNestParts.mock.calls[0][0]).toMatchObject({
    unit_part_id: 900,
    units: null,
    nests: [{ key: '11', job: 'ZZ-100-TEST-A-CPI000001', runs: 2 }],
  });
  expect(await screen.findByRole('checkbox', { name: 'Accept row 1' })).toBeInTheDocument();

  fireEvent.change(screen.getByRole('spinbutton', { name: /Units in job/ }), { target: { value: '3' } });
  fireEvent.click(screen.getByRole('button', { name: 'Check quantities' }));
  await waitFor(() => expect(mockedApi.matchBackfillNestParts).toHaveBeenCalledTimes(2));
  expect(mockedApi.matchBackfillNestParts.mock.calls[1][0]).toMatchObject({ unit_part_id: 900, units: 3 });
  expect(await screen.findByText(/over 3 units is not even/)).toBeInTheDocument();
  // Advisory only: the row can still be accepted and saved with the typed count.
  fireEvent.click(screen.getByRole('checkbox', { name: 'Accept row 1' }));
  fireEvent.click(screen.getByRole('button', { name: 'Save accepted links (1)' }));
  await openConfirmAndSave();
  await waitFor(() => expect(mockedApi.commitLaserNestPartsBackfill).toHaveBeenCalled());
  expect(mockedApi.commitLaserNestPartsBackfill.mock.calls[0][0].nests[0]).toMatchObject({
    unit_part_id: 900,
    units: 3,
  });
  await screen.findByText(/Saved 1 part link on 1 nest/);
  await waitFor(() => expect(mockedApi.previewLaserNestPartsBackfill).toHaveBeenCalledTimes(2));
});

test('a text-less PDF is listed for manual linking with no decision controls', async () => {
  mockedApi.previewLaserNestPartsBackfill.mockResolvedValue(
    preview([
      nest({
        laser_nest_id: 12,
        can_commit: false,
        parts_table: table({ text_found: false, table_found: false, rows: [], unit: null }),
      }),
    ])
  );
  renderPage();
  const card = await screen.findByTestId('backfill-nest-12');
  expect(within(card).getByText(/no text layer/)).toBeInTheDocument();
  expect(within(card).queryByRole('checkbox')).not.toBeInTheDocument();
  expect(within(card).queryByRole('button', { name: /Save/ })).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: /Accept all exact matches/ })).toBeDisabled();
  expect(screen.getByText('1 on this page need manual linking')).toBeInTheDocument();
});

test('an empty backfill shows the empty state; a read failure offers a retry', async () => {
  mockedApi.previewLaserNestPartsBackfill.mockResolvedValueOnce(preview([]));
  const { unmount } = renderPage();
  expect(await screen.findByText('Every nest with a stored PDF has parts')).toBeInTheDocument();
  unmount();

  mockedApi.previewLaserNestPartsBackfill.mockRejectedValueOnce({ response: { data: { detail: 'Not allowed' } } });
  renderPage();
  expect(await screen.findByText('Not allowed')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: /retry/i }));
  await waitFor(() => expect(mockedApi.previewLaserNestPartsBackfill).toHaveBeenCalledTimes(3));
});

test('per-nest accept is scoped to that nest; the page save sends only nests with a decision', async () => {
  mockedApi.previewLaserNestPartsBackfill.mockResolvedValue(
    preview([
      nest(),
      nest({
        laser_nest_id: 12,
        document_id: 6,
        nest_name: 'Nest 2',
        cnc_number: '99002',
        parts_table: table({ cnc_number: '99003', cnc_mismatch: true }),
      }),
    ])
  );
  renderPage();
  await screen.findAllByText('ZZ-100-TEST-A-29');
  const first = screen.getByTestId('backfill-nest-11');
  const second = screen.getByTestId('backfill-nest-12');
  // The CNC disagreement between the nest record and its PDF is disclosed on that card only.
  expect(within(second).getByText('PDF prints CNC 99003')).toBeInTheDocument();
  expect(within(first).queryByText(/PDF prints CNC/)).not.toBeInTheDocument();

  fireEvent.click(within(second).getByRole('button', { name: 'Accept exact matches' }));
  expect(within(second).getByRole('checkbox', { name: 'Accept row 1' })).toBeChecked();
  expect(within(first).getByRole('checkbox', { name: 'Accept row 1' })).not.toBeChecked();

  fireEvent.click(screen.getByRole('button', { name: 'Save accepted links (1)' }));
  await openConfirmAndSave();
  await waitFor(() => expect(mockedApi.commitLaserNestPartsBackfill).toHaveBeenCalledTimes(1));
  expect(mockedApi.commitLaserNestPartsBackfill.mock.calls[0][0]).toEqual({
    nests: [
      { laser_nest_id: 12, document_id: 6, unit_part_id: 900, units: null, accepted: [{ row_index: 1, part_id: 501 }] },
    ],
  });
  await waitFor(() => expect(mockedApi.previewLaserNestPartsBackfill).toHaveBeenCalledTimes(2));
});

// --- PR 6d: the explicit "Read with AI" on a text-less stored PDF --------------------------------

function textLessNest(): NestPartsBackfillNest {
  return nest({
    laser_nest_id: 12,
    document_id: 6,
    can_commit: false,
    parts_table: table({ text_found: false, table_found: false, rows: [], unit: UNIT }),
  });
}

function aiTable(): NestPartsTablePreview {
  // What the server returns: the AI read's rows, matched by find number like any text read.
  return table({ text_found: false, table_found: true, rows: [EXACT, NO_FIND] });
}

function aiRead(): NestPartsBackfillAiReadResponse {
  return {
    read_by: 'ai',
    laser_nest_id: 12,
    document_id: 6,
    parts_table: aiTable(),
    quantity_warnings: [],
    ai_read_token: 'test-ai-read-token',
    model: 'test-model',
    prompt_version: '1.0.0',
  };
}

test('Read with AI is offered only on a text-less PDF, and never runs on load', async () => {
  mockedApi.previewLaserNestPartsBackfill.mockResolvedValue(preview([nest(), textLessNest()]));
  renderPage();
  const textLess = await screen.findByTestId('backfill-nest-12');
  expect(within(textLess).getByRole('button', { name: /read the parts table of 99001 with ai/i })).toBeInTheDocument();
  // A PDF with a text layer never offers it.
  expect(within(screen.getByTestId('backfill-nest-11')).queryByRole('button', { name: /with ai/i })).toBeNull();
  expect(mockedApi.aiReadBackfillNestParts).not.toHaveBeenCalled();
});

test('the AI refusal (egress off) is shown verbatim and nothing becomes saveable', async () => {
  mockedApi.previewLaserNestPartsBackfill.mockResolvedValue(preview([textLessNest()]));
  mockedApi.aiReadBackfillNestParts.mockRejectedValueOnce({
    response: { status: 403, data: { detail: 'AI reading is turned off for this company.' } },
  });
  renderPage();
  const card = await screen.findByTestId('backfill-nest-12');
  fireEvent.click(within(card).getByRole('button', { name: /with ai/i }));
  expect(await within(card).findByRole('alert')).toHaveTextContent('AI reading is turned off for this company.');
  expect(mockedApi.aiReadBackfillNestParts).toHaveBeenCalledWith(12, { unit_part_id: 900, units: null });
  expect(within(card).queryByRole('checkbox')).toBeNull();
  expect(within(card).queryByRole('button', { name: /^Save/ })).toBeNull();
  expect(mockedApi.commitLaserNestPartsBackfill).not.toHaveBeenCalled();
});

test('AI rows render tagged and read-only, and save as proposals by the signed read', async () => {
  mockedApi.previewLaserNestPartsBackfill.mockResolvedValue(preview([textLessNest()]));
  let resolveRead: (value: NestPartsBackfillAiReadResponse) => void = () => undefined;
  mockedApi.aiReadBackfillNestParts.mockImplementationOnce(
    () =>
      new Promise(resolve => {
        resolveRead = resolve;
      })
  );
  renderPage();
  const card = await screen.findByTestId('backfill-nest-12');
  fireEvent.click(within(card).getByRole('button', { name: /with ai/i }));
  // Non-optimistic: a loading state, no rows until the server answers.
  expect(await within(card).findByText('Reading with AI…')).toBeInTheDocument();
  expect(screen.queryByText('Saves as a proposal')).toBeNull();
  await act(async () => {
    resolveRead(aiRead());
  });

  const read = screen.getByTestId('backfill-nest-12');
  expect(within(read).getAllByTestId('nest-parts-ai-tag').length).toBeGreaterThan(0);
  expect(within(read).getByTestId('backfill-ai-note')).toHaveTextContent(/proposals only/i);
  // Proposals only: nothing to accept or pick, and page-level accept-all ignores the AI rows.
  expect(within(read).queryByRole('checkbox')).toBeNull();
  expect(within(read).queryByRole('combobox', { name: /Pick a part/ })).toBeNull();
  expect(within(read).queryByTestId('tag-assembly-12')).toBeNull();
  expect(within(read).getByText('Saves as a proposal')).toBeInTheDocument();
  expect(within(read).getByText('Saves unmatched')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: /Accept all exact matches/ })).toBeDisabled();

  fireEvent.click(within(read).getByRole('button', { name: 'Save 2 rows as proposals' }));
  const dialog = await screen.findByRole('dialog');
  expect(dialog).toHaveTextContent(/read by AI as proposals/);
  await act(async () => {
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save links' }));
  });
  await waitFor(() => expect(mockedApi.commitLaserNestPartsBackfill).toHaveBeenCalledTimes(1));
  expect(mockedApi.commitLaserNestPartsBackfill.mock.calls[0][0]).toEqual({
    nests: [
      {
        laser_nest_id: 12,
        document_id: 6,
        unit_part_id: 900,
        units: null,
        accepted: [],
        ai_read_token: 'test-ai-read-token',
      },
    ],
  });
  await waitFor(() => expect(mockedApi.previewLaserNestPartsBackfill).toHaveBeenCalledTimes(2));
});

test('tag assembly only commits the unit without confirming cut parts', async () => {
  renderPage();
  await screen.findByText('ZZ-100-TEST-A-29');
  fireEvent.click(screen.getByTestId('tag-assembly-11'));
  const dialog = await screen.findByRole('dialog');
  expect(dialog).toHaveTextContent(/without confirming cut parts/);
  await act(async () => {
    fireEvent.click(within(dialog).getByRole('button', { name: 'Tag assembly' }));
  });
  await waitFor(() => expect(mockedApi.commitLaserNestPartsBackfillUnit).toHaveBeenCalledTimes(1));
  expect(mockedApi.commitLaserNestPartsBackfillUnit.mock.calls[0][0]).toEqual({
    nests: [{ laser_nest_id: 11, document_id: 5, unit_part_id: 900, units: null }],
  });
  expect(mockedApi.commitLaserNestPartsBackfill).not.toHaveBeenCalled();
  await waitFor(() => expect(mockedApi.previewLaserNestPartsBackfill).toHaveBeenCalledTimes(2));
});
