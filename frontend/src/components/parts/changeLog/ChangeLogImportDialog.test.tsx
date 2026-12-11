/**
 * ChangeLogImportDialog — the legacy change-log workbook importer (PR 4d): upload → preview (writes
 * nothing; every flag shown, cell comments flagged only) → explicit per-sheet commit echoing the
 * source and plan hashes. Initials are mapped by hand; a changed map makes the preview stale.
 * All values are fictitious.
 */
import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import api from '../../../services/api';
import { ToastProvider } from '../../ui';
import { ChangeLogImportDialog } from './ChangeLogImportDialog';
import { makeUser } from '../../../test-utils/partChangeFixtures';
import { selectComboBoxOption } from '../../../test-utils/comboBox';
import type { ChangeLogImportResponse, ChangeLogImportSheet } from '../../../types/partChangeImport';

jest.mock('../../../services/api', () => ({
  __esModule: true,
  default: {
    getCustomerNames: jest.fn(),
    getUsers: jest.fn(),
    previewPartChangeLogImport: jest.fn(),
    commitPartChangeLogImport: jest.fn(),
  },
}));

const mockApi = api as jest.Mocked<typeof api>;

const okSheet = (overrides: Partial<ChangeLogImportSheet> = {}): ChangeLogImportSheet => ({
  sheet_name: 'ZZ-100-TEST-A Rev. 0',
  status: 'ok',
  plan_hash: 'plan-a',
  drawing_number: 'ZZ-100-TEST-A',
  revision: '0',
  unit_part_id: null,
  unit_part_number: 'ZZ-100-TEST-A',
  unit_part_exists: false,
  counts: {
    lines_to_add: 2,
    lines_on_bom: 0,
    entries_new: 2,
    entries_already_imported: 0,
    entries_already_recorded: 0,
    skipped_reminders: 1,
    flags: 3,
  },
  errors: [],
  warnings: [],
  flags: [
    { kind: 'cell_comment', row: 9, cell: 'B9', message: 'B9 comment: Thicker plate than the print' },
    { kind: 'splice_same_size', row: 7, cell: 'F7', message: '2-1 and 2-2 share the size 10 x 20' },
    { kind: 'sub_item_not_spliced', row: 9, cell: 'E9', message: 'Item 4-a: SPLICED is blank' },
  ],
  lines: [
    { find_number: '1', part_number: 'ZZ-100-TEST-A-1', name: 'Base plate', quantity: 1, outcome: 'add' },
    {
      find_number: '2-1',
      part_number: 'ZZ-100-TEST-A-2-1',
      name: 'Rail',
      quantity: 1,
      splice_group: '2',
      outcome: 'add',
    },
  ],
  entries: [
    {
      row: 6,
      find_number: '1',
      group: 'eng',
      kind: 'engineering_change',
      status: 'verified',
      description: 'Moved hole 0.25 in',
      occurred_on: '2026-03-02',
      author_initials: 'xyz',
      verified_on: '2026-03-09',
      verified_by_initials: 'qrs',
      outcome: 'new',
      import_source_ref: 'ucl1|ZZ-100-TEST-A|1|eng|1',
    },
    {
      row: 7,
      find_number: '2-1',
      group: 'sug',
      kind: 'floor_suggestion',
      status: 'under_review',
      description: 'Add a relief cut',
      occurred_on: '2026-03-05',
      author_initials: 'qrs',
      response_text: 'Looking at it',
      response_on: '2026-03-06',
      response_by_initials: 'xyz',
      outcome: 'new',
      import_source_ref: 'ucl1|ZZ-100-TEST-A|2-1|sug|1',
    },
  ],
  skipped_reminders: [{ row: 12, column: 'L', find_number: '5', text: 'Reminder: log it here' }],
  unmapped_initials: [
    { initials: 'qrs', count: 2 },
    { initials: 'xyz', count: 2 },
  ],
  mapped_initials: [],
  ...overrides,
});

const errorSheet = (): ChangeLogImportSheet =>
  okSheet({
    sheet_name: 'ZZ-200-TEST-B Rev. 1',
    status: 'error',
    plan_hash: null,
    unit_part_number: null,
    drawing_number: 'ZZ-200-TEST-B',
    revision: '1',
    counts: {},
    errors: [{ sheet: 'ZZ-200-TEST-B Rev. 1', row: 5, message: 'Header row does not match the change log layout' }],
    flags: [],
    entries: [],
    lines: [],
    skipped_reminders: [],
    unmapped_initials: [{ initials: 'xyz', count: 1 }],
  });

const previewResponse = (overrides: Partial<ChangeLogImportResponse> = {}): ChangeLogImportResponse => ({
  filename: 'change-log.xlsx',
  source_hash: 'src-1',
  committed: false,
  sheets: [okSheet(), errorSheet()],
  skipped_sheets: [],
  ...overrides,
});

const workbook = () =>
  new File(['PK'], 'change-log.xlsx', {
    type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
  });

function renderDialog(defaultCustomerId: number | null = 3) {
  const onClose = jest.fn();
  const onCommitted = jest.fn();
  render(
    <ToastProvider>
      <ChangeLogImportDialog open defaultCustomerId={defaultCustomerId} onClose={onClose} onCommitted={onCommitted} />
    </ToastProvider>
  );
  return { onClose, onCommitted };
}

async function uploadAndPreview() {
  fireEvent.change(screen.getByLabelText(/workbook \(\.xlsx\)/i), { target: { files: [workbook()] } });
  await waitFor(() => expect(screen.getByRole('button', { name: /preview \(dry run\)/i })).not.toBeDisabled());
  fireEvent.click(screen.getByRole('button', { name: /preview \(dry run\)/i }));
  await screen.findByRole('heading', { name: /review the change log import/i });
}

const sheetSection = (name: string) => screen.getByRole('region', { name: `Sheet ${name}` });
const commitButton = () => screen.getByRole('button', { name: /^commit \d+ sheets?$/i });

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.getCustomerNames.mockResolvedValue([
    { id: 3, name: 'Test Customer One' },
    { id: 4, name: 'Test Customer Two' },
  ]);
  mockApi.getUsers.mockResolvedValue([
    makeUser({ id: 12, first_name: 'Xavier', last_name: 'Young', employee_id: 'E012' }),
    makeUser({ id: 13, first_name: 'Quinn', last_name: 'Ross', employee_id: 'E013', is_active: false }),
  ]);
  mockApi.previewPartChangeLogImport.mockResolvedValue(previewResponse());
});

describe('ChangeLogImportDialog', () => {
  it('needs a file and a customer before it previews; the preview sends an empty map', async () => {
    renderDialog(null);
    const previewButton = screen.getByRole('button', { name: /preview \(dry run\)/i });
    expect(previewButton).toBeDisabled();
    fireEvent.change(screen.getByLabelText(/workbook \(\.xlsx\)/i), { target: { files: [workbook()] } });
    expect(previewButton).toBeDisabled();
    await waitFor(() => expect(mockApi.getCustomerNames).toHaveBeenCalled());
    selectComboBoxOption(screen.getByRole('combobox', { name: /customer/i }), 'Test Customer Two');
    await waitFor(() => expect(previewButton).not.toBeDisabled());
    fireEvent.click(previewButton);
    await screen.findByRole('heading', { name: /review the change log import/i });
    const request = mockApi.previewPartChangeLogImport.mock.calls[0][0];
    expect(request.customer_id).toBe(4);
    expect(request.initials_map).toEqual({});
    expect(request.file.name).toBe('change-log.xlsx');
  });

  it('shows every sheet with its flags (cell comments flagged, never imported), entries and reminders', async () => {
    renderDialog();
    await uploadAndPreview();
    const ok = sheetSection('ZZ-100-TEST-A Rev. 0');
    expect(within(ok).getByText('ZZ-100-TEST-A')).toBeInTheDocument();
    expect(within(ok).getByText(/new part/i)).toBeInTheDocument();
    expect(within(ok).getByText('Cell comment (not imported)')).toBeInTheDocument();
    expect(within(ok).getByText('B9 comment: Thicker plate than the print')).toBeInTheDocument();
    expect(within(ok).getByText('Splice siblings, same size')).toBeInTheDocument();
    expect(within(ok).getByText('Sub-item not marked SPLICED')).toBeInTheDocument();
    expect(within(ok).getByText('Moved hole 0.25 in')).toBeInTheDocument();
    expect(within(ok).getByText('xyz (legacy)')).toBeInTheDocument();
    expect(within(ok).getByText(/verified .* by qrs/i)).toBeInTheDocument();
    expect(within(ok).getByText(/response .* by xyz: looking at it/i)).toBeInTheDocument();
    expect(within(ok).getByText('Reminder: log it here')).toBeInTheDocument();
    expect(within(ok).getByText('ZZ-100-TEST-A-2-1')).toBeInTheDocument();

    const bad = sheetSection('ZZ-200-TEST-B Rev. 1');
    expect(within(bad).getByText('Cannot import')).toBeInTheDocument();
    expect(within(bad).getByText(/header row does not match/i)).toBeInTheDocument();
    expect(within(bad).getByRole('checkbox')).toBeDisabled();
  });

  it('shows the unit-has-no-customer flag on an existing unit the import will not link', async () => {
    const message =
      "Unit ZZ-100-TEST-A has no customer; the import will NOT link it to 'Test Customer'. " +
      'Set it on the part by hand if it should be.';
    mockApi.previewPartChangeLogImport.mockResolvedValue(
      previewResponse({
        sheets: [
          okSheet({
            unit_part_id: 31,
            unit_part_exists: true,
            counts: { lines_to_add: 0, lines_on_bom: 2, flags: 1 },
            flags: [{ kind: 'unit_customer_not_set', message }],
          }),
        ],
      })
    );
    renderDialog();
    await uploadAndPreview();
    const ok = sheetSection('ZZ-100-TEST-A Rev. 0');
    expect(within(ok).getByText('Unit has no customer (not linked)')).toBeInTheDocument();
    expect(within(ok).getByText(message)).toBeInTheDocument();
    expect(within(ok).getByText('Flags to review (1)')).toBeInTheDocument();
  });

  it('lists each raw initials value once across the sheets, with its total uses', async () => {
    renderDialog();
    await uploadAndPreview();
    const table = screen.getByRole('region', { name: /initials \(2\)/i });
    const xyzRow = within(table).getByText('xyz').closest('tr') as HTMLElement;
    expect(within(xyzRow).getByText('3')).toBeInTheDocument();
    const qrsRow = within(table).getByText('qrs').closest('tr') as HTMLElement;
    expect(within(qrsRow).getByText('2')).toBeInTheDocument();
  });

  it('selects no sheet by default, so nothing commits without a choice', async () => {
    renderDialog();
    await uploadAndPreview();
    expect(within(sheetSection('ZZ-100-TEST-A Rev. 0')).getByRole('checkbox')).not.toBeChecked();
    expect(commitButton()).toBeDisabled();
  });

  it('commits only the chosen sheet, echoing the source hash and that sheet’s plan hash', async () => {
    mockApi.commitPartChangeLogImport.mockResolvedValue(
      previewResponse({ committed: true, written: { parts: 3, bom_lines: 2, entries: 2, events: 4 } })
    );
    const { onCommitted } = renderDialog();
    await uploadAndPreview();
    fireEvent.click(within(sheetSection('ZZ-100-TEST-A Rev. 0')).getByRole('checkbox'));
    fireEvent.click(commitButton());
    await screen.findByRole('heading', { name: /change log imported/i });
    const request = mockApi.commitPartChangeLogImport.mock.calls[0][0];
    expect(request.sheet_names).toEqual(['ZZ-100-TEST-A Rev. 0']);
    expect(request.expected_source_hash).toBe('src-1');
    expect(request.expected_plan_hashes).toEqual({ 'ZZ-100-TEST-A Rev. 0': 'plan-a' });
    expect(request.customer_id).toBe(3);
    expect(request.initials_map).toEqual({});
    expect(onCommitted).toHaveBeenCalledTimes(1);
    expect(screen.getByText(/2 entries, 3 parts and 2 bom lines written/i)).toBeInTheDocument();
  });

  it('mapping initials makes the preview stale until it is run again with the map', async () => {
    renderDialog();
    await uploadAndPreview();
    fireEvent.click(within(sheetSection('ZZ-100-TEST-A Rev. 0')).getByRole('checkbox'));
    await waitFor(() => expect(mockApi.getUsers).toHaveBeenCalled());
    const mapInput = screen.getByRole('combobox', { name: 'Map initials xyz' });
    await waitFor(() => expect(mapInput).not.toHaveAttribute('placeholder', 'Loading users…'));
    selectComboBoxOption(mapInput, /Xavier Young/);
    expect(screen.getByText(/changed since this preview/i)).toBeInTheDocument();
    expect(commitButton()).toBeDisabled();

    mockApi.previewPartChangeLogImport.mockResolvedValueOnce(
      previewResponse({
        sheets: [
          okSheet({
            mapped_initials: [{ initials: 'xyz', count: 2, user_id: 12, user_name: 'Xavier Young' }],
            unmapped_initials: [{ initials: 'qrs', count: 2 }],
          }),
          errorSheet(),
        ],
      })
    );
    fireEvent.click(screen.getByRole('button', { name: /preview again/i }));
    await waitFor(() => expect(mockApi.previewPartChangeLogImport).toHaveBeenCalledTimes(2));
    expect(mockApi.previewPartChangeLogImport.mock.calls[1][0].initials_map).toEqual({ xyz: 12 });
    await waitFor(() => expect(screen.queryByText(/changed since this preview/i)).not.toBeInTheDocument());
    // The choice survives a re-preview while the sheet is still committable.
    expect(within(sheetSection('ZZ-100-TEST-A Rev. 0')).getByRole('checkbox')).toBeChecked();
    expect(commitButton()).not.toBeDisabled();
  });

  it('does not offer inactive users for initials', async () => {
    renderDialog();
    await uploadAndPreview();
    await waitFor(() => expect(mockApi.getUsers).toHaveBeenCalled());
    const mapInput = screen.getByRole('combobox', { name: 'Map initials qrs' });
    await waitFor(() => expect(mapInput).not.toHaveAttribute('placeholder', 'Loading users…'));
    fireEvent.click(mapInput);
    const list = document.getElementById(mapInput.getAttribute('aria-controls') || '') as HTMLElement;
    expect(within(list).queryByRole('option', { name: /Quinn Ross/ })).not.toBeInTheDocument();
    expect(within(list).getByRole('option', { name: /Xavier Young/ })).toBeInTheDocument();
  });

  it('shows a structured 409 refusal with its per-row errors and stays on the preview', async () => {
    mockApi.commitPartChangeLogImport.mockRejectedValue({
      response: {
        status: 409,
        data: {
          detail: {
            message: 'The selected sheets have errors.',
            errors: [{ sheet: 'ZZ-100-TEST-A Rev. 0', row: 7, column: 'O', message: 'Unknown status' }],
          },
        },
      },
    });
    renderDialog();
    await uploadAndPreview();
    fireEvent.click(within(sheetSection('ZZ-100-TEST-A Rev. 0')).getByRole('checkbox'));
    fireEvent.click(commitButton());
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('The selected sheets have errors.');
    expect(alert).toHaveTextContent('ZZ-100-TEST-A Rev. 0: Row 7 · col O: Unknown status');
    expect(screen.getByRole('heading', { name: /review the change log import/i })).toBeInTheDocument();
  });

  it('shows a plain 409 (hash changed) verbatim', async () => {
    mockApi.commitPartChangeLogImport.mockRejectedValue({
      response: { status: 409, data: { detail: 'The workbook changed since the preview. Preview it again.' } },
    });
    renderDialog();
    await uploadAndPreview();
    fireEvent.click(within(sheetSection('ZZ-100-TEST-A Rev. 0')).getByRole('checkbox'));
    fireEvent.click(commitButton());
    expect(await screen.findByRole('alert')).toHaveTextContent('The workbook changed since the preview.');
  });

  it('a refused preview (400 / 403) shows the server detail on the upload step', async () => {
    mockApi.previewPartChangeLogImport.mockRejectedValue({
      response: { status: 400, data: { detail: 'The file is not a valid .xlsx workbook.' } },
    });
    renderDialog();
    fireEvent.change(screen.getByLabelText(/workbook \(\.xlsx\)/i), { target: { files: [workbook()] } });
    await waitFor(() => expect(screen.getByRole('button', { name: /preview \(dry run\)/i })).not.toBeDisabled());
    fireEvent.click(screen.getByRole('button', { name: /preview \(dry run\)/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent('The file is not a valid .xlsx workbook.');
    expect(screen.getByRole('heading', { name: /import change log workbook/i })).toBeInTheDocument();
  });
});
