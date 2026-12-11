/**
 * Unit Setup (PR 4b) on the BOM import wizard.
 *
 * Fictitious data only — this repository is public: unit TU-1000-A, drawing
 * ZZ-100-TEST-A, customer "Acme Test Co".
 */
import React from 'react';
import { fireEvent, renderWithRouter, screen, waitFor, within } from '../../test-utils';
import { selectComboBoxOption } from '../../test-utils/comboBox';
import api from '../../services/api';
import type { ImportCommitResponse, ImportPreview } from '../../types/engineering';
import { ToastProvider } from '../ui';
import { BOMImportWizard, buildCommitItems, buildItemsFromRaw } from './BOMImportWizard';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: {
    previewBOMImport: jest.fn(),
    commitBOMImport: jest.fn(),
    getBOM: jest.fn(),
    getCustomerNames: jest.fn(),
  },
}));

const mockedApi = api as jest.Mocked<typeof api>;

// An OLD-shape preview (no name / material / customer keys), so the legacy
// commit body can be compared key for key with what the wizard sent before.
const legacyPreview: ImportPreview = {
  document_type: 'bom',
  assembly: {
    part_number: 'TU-1000-A',
    revision: '0',
    name: 'TEST UNIT',
    part_type: 'assembly',
    drawing_number: 'ZZ-100-TEST-A',
  },
  extraction_confidence: 'high',
  warnings: [],
  raw_columns: [],
  raw_rows: [],
  items: [
    {
      line_number: 10,
      part_number: 'ZZ-PLATE-1',
      description: 'PLATE, TEST',
      quantity: 2,
      unit_of_measure: 'each',
      item_type: 'make',
      line_type: 'component',
      find_number: '18a',
    },
    {
      line_number: 20,
      part_number: 'ZZ-SPLICE-1',
      description: 'SPLICE PIECE, TEST',
      quantity: 1,
      unit_of_measure: 'each',
      line_type: 'component',
      find_number: '29-2',
    },
    {
      line_number: 30,
      part_number: 'HW-TEST-BOLT',
      description: 'BOLT, TEST',
      quantity: 8,
      unit_of_measure: 'each',
      item_type: 'buy',
      line_type: 'hardware',
      find_number: '104',
    },
  ],
};

const commitResult = (overrides: Partial<ImportCommitResponse> = {}): ImportCommitResponse => ({
  document_type: 'bom',
  assembly_part_id: 7,
  assembly_part_number: 'TU-1000-A',
  bom_id: null,
  created_parts: 2,
  created_bom_items: 3,
  extraction_confidence: 'high',
  warnings: [],
  ...overrides,
});

async function renderPreview(
  preview: ImportPreview = legacyPreview,
  onComplete = jest.fn().mockResolvedValue(undefined)
) {
  mockedApi.previewBOMImport.mockResolvedValue(preview);
  mockedApi.getCustomerNames.mockResolvedValue([
    { id: 11, name: 'Acme Test Co' },
    { id: 12, name: 'Beta Test Co' },
  ]);
  renderWithRouter(
    <ToastProvider>
      <BOMImportWizard onComplete={onComplete} onClose={jest.fn()} />
    </ToastProvider>
  );
  const fileInput = document.querySelector('input[type="file"]') as HTMLInputElement;
  fireEvent.change(fileInput, { target: { files: [new File(['bom'], 'bom.pdf', { type: 'application/pdf' })] } });
  fireEvent.submit(document.getElementById('upload-form') as HTMLFormElement);
  await screen.findByLabelText('Find number for line 10');
}

// The server's detail reaches the wizard as an Axios error (the interceptor has
// already collapsed it to a string).
const serverRefusal = (status: number, detail: string) => ({ response: { status, data: { detail } } });

async function toggleUnitSetup() {
  fireEvent.click(screen.getByRole('checkbox', { name: 'Number components {drawing}-{find#}' }));
  // The customer list loads when Unit Setup is switched on; settle it.
  await screen.findByPlaceholderText('Search customers');
}

beforeEach(() => {
  jest.clearAllMocks();
});

describe('buildItemsFromRaw (the client twin of the server row reader)', () => {
  it('reads a drawing-BOM header into find #, name and material, never into part # / description', () => {
    // ITEM NO | QTY | SHEET DETAIL | PART NAME | MATERIAL | DESCRIPTION, mapped the
    // way the server's priority aliases map it.
    const mapping = {
      find_number: 0,
      quantity: 1,
      name: 3,
      material: 4,
      description: 5,
      line_number: null,
      part_number: null,
    };
    const rows = [
      ['18a', '2', 'SHT 2', 'PLATE, TEST', 'A36', 'CUT TO SIZE'],
      ['29-2', '1', 'SHT 3', 'SPLICE, TEST', 'A36', ''],
      ['', '', '', '', '', ''],
    ];
    expect(buildItemsFromRaw(rows, mapping)).toEqual([
      expect.objectContaining({
        line_number: 10,
        find_number: '18a',
        name: 'PLATE, TEST',
        material: 'A36',
        description: 'CUT TO SIZE',
        part_number: undefined,
        quantity: 2,
      }),
      expect.objectContaining({ line_number: 20, find_number: '29-2', name: 'SPLICE, TEST', description: undefined }),
    ]);
  });

  it('moves a non-integer line cell into the find # instead of truncating it', () => {
    const items = buildItemsFromRaw(
      [
        ['18a', 'ZZ-1'],
        ['40', 'ZZ-2'],
        ['29-2', 'ZZ-3'],
      ],
      { line_number: 0, part_number: 1 }
    );
    expect(items.map(item => [item.line_number, item.find_number])).toEqual([
      [10, '18a'],
      [40, undefined],
      [50, '29-2'],
    ]);
  });
});

describe('BOMImportWizard with Unit Setup off', () => {
  it('commits the legacy body key for key (byte-identical regression)', async () => {
    mockedApi.commitBOMImport.mockResolvedValue(commitResult());
    await renderPreview();

    fireEvent.click(screen.getByRole('button', { name: 'Create' }));
    await waitFor(() => expect(mockedApi.commitBOMImport).toHaveBeenCalledTimes(1));

    expect(mockedApi.commitBOMImport.mock.calls[0][0]).toEqual({
      document_type: 'bom',
      assembly: legacyPreview.assembly,
      items: legacyPreview.items,
      create_missing_parts: true,
    });
    expect(mockedApi.getCustomerNames).not.toHaveBeenCalled();
  });

  it('sends find # and splice edits, but never a customer-supplied flag', async () => {
    mockedApi.commitBOMImport.mockResolvedValue(commitResult());
    await renderPreview();

    fireEvent.change(screen.getByLabelText('Find number for line 10'), { target: { value: '18b' } });
    fireEvent.change(screen.getByLabelText('Splice group for line 20'), { target: { value: '29' } });
    fireEvent.change(screen.getByLabelText('Sourcing for line 30'), { target: { value: 'customer_supplied' } });
    // The unit-only column is not offered without Unit Setup.
    expect(screen.queryByLabelText('Customer-supplied for line 30')).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Create' }));
    await waitFor(() => expect(mockedApi.commitBOMImport).toHaveBeenCalledTimes(1));
    const body = mockedApi.commitBOMImport.mock.calls[0][0];
    expect(body.items[0].find_number).toBe('18b');
    expect(body.items[1].splice_group).toBe('29');
    expect(body.items[2]).toEqual(expect.objectContaining({ sourcing: 'customer_supplied', item_type: 'buy' }));
    body.items.forEach(item => expect(item).not.toHaveProperty('customer_supplied'));
    expect(body).not.toHaveProperty('number_components_from_drawing');
    expect(body).not.toHaveProperty('dry_run');
  });
});

describe('BOMImportWizard with Unit Setup on', () => {
  it('previews {drawing}-{find#} numbers live and keeps hardware on a shared Werco number', async () => {
    await renderPreview();
    await toggleUnitSetup();

    expect(screen.getByTestId('computed-part-number-0')).toHaveTextContent('ZZ-100-TEST-A-18a');
    expect(screen.getByTestId('computed-part-number-1')).toHaveTextContent('ZZ-100-TEST-A-29-2');
    // Hardware keeps its typed number, labelled as shared.
    expect(screen.getByLabelText('Part number for line 30')).toHaveValue('HW-TEST-BOLT');
    expect(screen.getByText('shared Werco #')).toBeInTheDocument();
    // A blank item type shows (and will send) Make in unit mode.
    expect(screen.getByLabelText('Item type for line 20')).toHaveValue('make');
    // The splice default is the find # prefix.
    expect(screen.getByLabelText('Splice group for line 20')).toHaveAttribute('placeholder', '29');

    // Live: a find # or drawing edit renumbers.
    fireEvent.change(screen.getByLabelText('Find number for line 10'), { target: { value: '18c' } });
    expect(screen.getByTestId('computed-part-number-0')).toHaveTextContent('ZZ-100-TEST-A-18c');
    fireEvent.change(screen.getByLabelText('Drawing #'), { target: { value: 'ZZ-200-TEST-B' } });
    expect(screen.getByTestId('computed-part-number-1')).toHaveTextContent('ZZ-200-TEST-B-29-2');
  });

  it('refuses a duplicate find # before the server does', async () => {
    await renderPreview();
    await toggleUnitSetup();

    fireEvent.change(screen.getByLabelText('Find number for line 20'), { target: { value: '18a' } });

    expect(await screen.findByText('Row 2: find # "18a" is already used on row 1.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Check existing parts' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Create' })).toBeDisabled();
  });

  it('checks existing parts with a dry run, lists reuses, and creates only on the checked plan', async () => {
    mockedApi.commitBOMImport
      .mockResolvedValueOnce(
        commitResult({
          dry_run: true,
          unit_setup: true,
          assembly_part_id: null,
          created_parts: 1,
          reused_parts: [
            {
              find_number: '104',
              role: 'component',
              requested_number: 'HW-TEST-BOLT-OLD',
              part_id: 31,
              part_number: 'HW-TEST-BOLT',
              revision: 'A',
              customer_name: null,
              drawing_number: null,
              customer_supplied: false,
              matched_alias: 'HW-TEST-BOLT-OLD',
              conflict: null,
            },
          ],
        })
      )
      .mockResolvedValueOnce(commitResult({ unit_setup: true }));
    await renderPreview();
    await toggleUnitSetup();

    // Create waits for a check.
    expect(screen.getByRole('button', { name: 'Create' })).toBeDisabled();

    // Customer and component revision.
    const customer = await screen.findByLabelText('Customer');
    await waitFor(() => expect(mockedApi.getCustomerNames).toHaveBeenCalledTimes(1));
    selectComboBoxOption(customer, 'Acme Test Co');
    fireEvent.change(screen.getByLabelText('Name for line 10'), { target: { value: 'PLATE, TEST' } });

    fireEvent.click(screen.getByRole('button', { name: 'Check existing parts' }));
    await waitFor(() => expect(mockedApi.commitBOMImport).toHaveBeenCalledTimes(1));
    const dryRun = mockedApi.commitBOMImport.mock.calls[0][0];
    expect(dryRun).toEqual(
      expect.objectContaining({
        dry_run: true,
        unit_setup: true,
        number_components_from_drawing: true,
        // Defaults to the assembly revision; "0" is valid.
        component_revision: '0',
        reconcile_existing_draft: false,
        assembly: expect.objectContaining({ customer_id: 11, drawing_number: 'ZZ-100-TEST-A' }),
      })
    );
    expect(dryRun.items[0]).toEqual(expect.objectContaining({ name: 'PLATE, TEST', find_number: '18a' }));
    expect(dryRun.items[1].item_type).toBe('make');

    const reuse = await screen.findByRole('table', { name: 'Existing parts that will be reused' });
    expect(within(reuse).getByText('HW-TEST-BOLT')).toBeInTheDocument();
    expect(within(reuse).getByText('Requested HW-TEST-BOLT-OLD (retired number)')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Create' }));
    await waitFor(() => expect(mockedApi.commitBOMImport).toHaveBeenCalledTimes(2));
    const commit = mockedApi.commitBOMImport.mock.calls[1][0];
    expect(commit).not.toHaveProperty('dry_run');
    expect(commit).toEqual(expect.objectContaining({ number_components_from_drawing: true, unit_setup: true }));
  });

  it('blocks Create on a conflict and goes stale after an edit', async () => {
    mockedApi.commitBOMImport.mockResolvedValue(
      commitResult({
        dry_run: true,
        assembly_part_id: null,
        reused_parts: [
          {
            find_number: '18a',
            role: 'component',
            requested_number: 'ZZ-100-TEST-A-18a',
            part_id: 40,
            part_number: 'ZZ-100-TEST-A-18a',
            revision: '0',
            customer_name: 'Beta Test Co',
            drawing_number: 'ZZ-100-TEST-A',
            customer_supplied: false,
            matched_alias: null,
            conflict: 'Part ZZ-100-TEST-A-18a belongs to customer Beta Test Co.',
          },
        ],
      })
    );
    await renderPreview();
    await toggleUnitSetup();

    fireEvent.click(screen.getByRole('button', { name: 'Check existing parts' }));
    expect(await screen.findByText('Part ZZ-100-TEST-A-18a belongs to customer Beta Test Co.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Create' })).toBeDisabled();

    fireEvent.change(screen.getByLabelText('Quantity for line 10'), { target: { value: '3' } });
    expect(
      screen.getByText('The import changed since the last check. Check existing parts again.')
    ).toBeInTheDocument();
    expect(screen.queryByRole('table', { name: 'Existing parts that will be reused' })).not.toBeInTheDocument();
  });

  it('marks a row customer-supplied as one consistent choice and sends the reconcile flag', async () => {
    mockedApi.commitBOMImport.mockResolvedValue(commitResult({ dry_run: true, assembly_part_id: null }));
    await renderPreview();
    await toggleUnitSetup();

    fireEvent.click(screen.getByLabelText('Customer-supplied for line 10'));
    expect(screen.getByLabelText('Sourcing for line 10')).toHaveValue('customer_supplied');
    expect(screen.getByLabelText('Item type for line 10')).toHaveValue('buy');
    fireEvent.click(screen.getByRole('checkbox', { name: 'Add new find numbers to the existing draft BOM' }));

    fireEvent.click(screen.getByRole('button', { name: 'Check existing parts' }));
    await waitFor(() => expect(mockedApi.commitBOMImport).toHaveBeenCalledTimes(1));
    const body = mockedApi.commitBOMImport.mock.calls[0][0];
    expect(body.reconcile_existing_draft).toBe(true);
    expect(body.items[0]).toEqual(
      expect.objectContaining({ sourcing: 'customer_supplied', customer_supplied: true, item_type: 'buy' })
    );

    // Unticking clears both halves.
    fireEvent.click(screen.getByLabelText('Customer-supplied for line 10'));
    expect(screen.getByLabelText('Sourcing for line 10')).toHaveValue('');
  });

  it('labels a blank hardware number as a generated shared Werco # and sends no number for it', async () => {
    const preview: ImportPreview = {
      ...legacyPreview,
      items: legacyPreview.items.map(item =>
        item.line_type === 'hardware' ? { ...item, part_number: undefined } : item
      ),
    };
    mockedApi.commitBOMImport.mockResolvedValue(commitResult({ dry_run: true, assembly_part_id: null }));
    await renderPreview(preview);
    await toggleUnitSetup();

    expect(screen.getByText('shared Werco # (generated)')).toBeInTheDocument();
    // Hardware is never numbered from the drawing.
    expect(screen.queryByTestId('computed-part-number-2')).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Check existing parts' }));
    await waitFor(() => expect(mockedApi.commitBOMImport).toHaveBeenCalledTimes(1));
    const hardware = mockedApi.commitBOMImport.mock.calls[0][0].items[2];
    expect(hardware.part_number).toBeUndefined();
    expect(hardware.line_type).toBe('hardware');
  });

  it('sends an edited component revision instead of the assembly default', async () => {
    mockedApi.commitBOMImport.mockResolvedValue(commitResult({ dry_run: true, assembly_part_id: null }));
    await renderPreview();
    await toggleUnitSetup();

    fireEvent.change(screen.getByLabelText('Component revision'), { target: { value: 'B' } });
    fireEvent.click(screen.getByRole('button', { name: 'Check existing parts' }));
    await waitFor(() => expect(mockedApi.commitBOMImport).toHaveBeenCalledTimes(1));
    expect(mockedApi.commitBOMImport.mock.calls[0][0].component_revision).toBe('B');
    // The assembly keeps its own revision.
    expect(mockedApi.commitBOMImport.mock.calls[0][0].assembly.revision).toBe('0');
  });

  it("shows the server's refusal of a check and keeps Create disabled", async () => {
    const detail = 'BOM for TU-1000-A is released. Unrelease it first: POST /bom/5/unrelease.';
    mockedApi.commitBOMImport.mockRejectedValue(serverRefusal(409, detail));
    await renderPreview();
    await toggleUnitSetup();
    fireEvent.click(screen.getByRole('checkbox', { name: 'Add new find numbers to the existing draft BOM' }));

    fireEvent.click(screen.getByRole('button', { name: 'Check existing parts' }));
    expect(await screen.findByText(detail)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Create' })).toBeDisabled();
    expect(screen.queryByRole('table', { name: 'Existing parts that will be reused' })).not.toBeInTheDocument();
  });

  it('surfaces a refused commit verbatim and does not finish the import', async () => {
    const detail = 'Part ZZ-100-TEST-A-18a belongs to customer Beta Test Co.';
    mockedApi.commitBOMImport
      .mockResolvedValueOnce(commitResult({ dry_run: true, assembly_part_id: null }))
      .mockRejectedValueOnce(serverRefusal(409, detail));
    const onComplete = jest.fn().mockResolvedValue(undefined);
    await renderPreview(legacyPreview, onComplete);
    await toggleUnitSetup();

    fireEvent.click(screen.getByRole('button', { name: 'Check existing parts' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Create' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: 'Create' }));

    expect(await screen.findByText(detail)).toBeInTheDocument();
    expect(onComplete).not.toHaveBeenCalled();
    expect(mockedApi.getBOM).not.toHaveBeenCalled();
  });

  it('switching Unit Setup back off returns to the legacy body, customer link dropped', async () => {
    mockedApi.commitBOMImport.mockResolvedValue(commitResult());
    await renderPreview();
    await toggleUnitSetup();

    const customer = await screen.findByLabelText('Customer');
    await waitFor(() => expect(mockedApi.getCustomerNames).toHaveBeenCalledTimes(1));
    selectComboBoxOption(customer, 'Acme Test Co');
    fireEvent.click(screen.getByRole('checkbox', { name: 'Number components {drawing}-{find#}' }));

    fireEvent.click(screen.getByRole('button', { name: 'Create' }));
    await waitFor(() => expect(mockedApi.commitBOMImport).toHaveBeenCalledTimes(1));
    expect(mockedApi.commitBOMImport.mock.calls[0][0]).toEqual({
      document_type: 'bom',
      assembly: legacyPreview.assembly,
      items: legacyPreview.items,
      create_missing_parts: true,
    });
  });
});

describe('BOMImportWizard on a spreadsheet preview', () => {
  it("reads the server's suggested mapping for a drawing-BOM header into find #, name and material", async () => {
    const spreadsheet: ImportPreview = {
      document_type: 'bom',
      assembly: { part_number: 'TU-1000-A', revision: '0', name: 'TEST UNIT', drawing_number: 'ZZ-100-TEST-A' },
      extraction_confidence: 'high',
      warnings: [],
      items: [],
      raw_columns: ['ITEM NO', 'QTY', 'SHEET DETAIL', 'PART NAME', 'MATERIAL', 'DESCRIPTION'],
      raw_rows: [
        ['18a', '2', 'SHT 2', 'PLATE, TEST', 'A36', 'CUT TO SIZE'],
        ['29-2', '1', 'SHT 3', 'SPLICE, TEST', 'A36', 'SPLICE PIECE'],
      ],
      // What bom.py::_suggest_mapping returns for this header (pinned server-side in
      // tests/api/test_unit_setup_import.py): ITEM NO -> find #, SHEET DETAIL unmapped.
      suggested_mapping: {
        line_number: null,
        part_number: null,
        find_number: 0,
        quantity: 1,
        name: 3,
        material: 4,
        description: 5,
      },
    };
    mockedApi.commitBOMImport.mockResolvedValue(commitResult());
    await renderPreview(spreadsheet);

    expect(screen.getByLabelText('Find number for line 10')).toHaveValue('18a');
    expect(screen.getByLabelText('Find number for line 20')).toHaveValue('29-2');
    expect(screen.getByLabelText('Name for line 10')).toHaveValue('PLATE, TEST');

    fireEvent.click(screen.getByRole('button', { name: 'Create' }));
    await waitFor(() => expect(mockedApi.commitBOMImport).toHaveBeenCalledTimes(1));
    const items = mockedApi.commitBOMImport.mock.calls[0][0].items;
    expect(items[0]).toEqual(
      expect.objectContaining({
        line_number: 10,
        find_number: '18a',
        name: 'PLATE, TEST',
        material: 'A36',
        description: 'CUT TO SIZE',
        quantity: 2,
      })
    );
    expect(items[0].part_number).toBeUndefined();
    expect(items[1]).toEqual(expect.objectContaining({ line_number: 20, find_number: '29-2' }));
    items.forEach(item => expect(item.description).not.toMatch(/^SHT/));
  });
});

describe('buildCommitItems in Unit Setup', () => {
  it("sends a blank item type as the server's own default, never MAKE on a bought line", () => {
    const items = buildCommitItems(
      [
        { line_number: 10, quantity: 1, find_number: '2' },
        { line_number: 20, quantity: 1, find_number: '6', sourcing: 'outsourced' },
        { line_number: 30, quantity: 4, find_number: '40', line_type: 'hardware' },
        { line_number: 40, quantity: 1, find_number: '42', line_type: 'consumable' },
        { line_number: 50, quantity: 1, find_number: '7', item_type: 'make' },
      ],
      true
    );
    expect(items.map(item => item.item_type)).toEqual(['make', 'buy', 'buy', 'buy', 'make']);
  });
});
