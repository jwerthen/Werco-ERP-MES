/**
 * RecordChangeDialog opened from a BOM row (Unit Change Log PR 4c): the item is locked to the line,
 * the change posts to `POST /parts/{id}/change-log`, and the optional bump moves the COMPONENT.
 *
 * Owner decisions (2026-12-10) pinned here: a shared component is bumped only after the where-used
 * confirmation, a sub-assembly bump carries a warning, a customer-supplied component is never
 * offered a bump. A document uploaded from the dialog is kept, so a retry never uploads twice.
 * Fictitious data only: unit TU-1000-A, component TU-1000-A-29-2.
 */
import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import api from '../../../services/api';
import { ToastProvider } from '../../ui';
import { RecordChangeDialog } from './RecordChangeDialog';
import { prefillComponentRevision } from './BomItemChangeSection';
import { makeEntry } from '../../../test-utils/partChangeFixtures';
import { comboBoxOptions, openComboBox, selectComboBoxOption } from '../../../test-utils/comboBox';
import type { Part } from '../../../types';
import type { BOMItem, PartEcoSummary, PartWhereUsedRow } from '../../../types/engineering';
import type { DocumentUploadResult } from '../../../types/documentAccess';
import type { PartBomChangeRecordResponse } from '../../../types/partChange';

jest.mock('../../../services/api', () => ({
  __esModule: true,
  default: {
    createPartChangeEntry: jest.fn(),
    recordPartChangeFromBom: jest.fn(),
    getWorkOrders: jest.fn(),
    getPart: jest.fn(),
    getRevisionCarryPreview: jest.fn(),
    getPartWhereUsed: jest.fn(),
    getECOs: jest.fn(),
    getDocuments: jest.fn(),
    getDocumentTypes: jest.fn(),
    uploadDocument: jest.fn(),
  },
}));

jest.mock('../../../utils/centralTime', () => ({
  ...jest.requireActual('../../../utils/centralTime'),
  getCentralTodayISODate: () => '2026-12-10',
}));

const mockApi = api as jest.Mocked<typeof api>;

/** PR 11: nothing would carry -- the disclosure renders nothing. */
const NO_CARRY = {
  part_id: 0,
  part_number: '',
  revision: null,
  entry_ids: [],
  count: 0,
  labels: [],
  token_would_be_refused: false,
};
const unit = { id: 1, part_number: 'TU-1000-A', revision: '0' };
const KEY = '33333333-3333-4333-8333-333333333333';

const makeComponent = (overrides: Partial<Part> = {}): Part => ({
  id: 129,
  version: 1,
  part_number: 'TU-1000-A-29-2',
  revision: '0',
  name: 'Plate 29-2',
  part_type: 'manufactured',
  unit_of_measure: 'EA',
  standard_cost: 0,
  is_critical: false,
  requires_inspection: false,
  backflush_components: false,
  is_active: true,
  status: 'active',
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
  ...overrides,
});

const makeLine = (overrides: Partial<BOMItem> = {}): BOMItem => ({
  id: 29,
  bom_id: 10,
  component_part_id: 129,
  item_number: 29,
  find_number: '29-2',
  splice_group: null,
  quantity: 1,
  item_type: 'make',
  line_type: 'component',
  unit_of_measure: 'EA',
  scrap_factor: 0,
  is_optional: false,
  is_alternate: false,
  component_part: {
    id: 129,
    part_number: 'TU-1000-A-29-2',
    name: 'Plate 29-2',
    revision: '0',
    part_type: 'manufactured',
  },
  ...overrides,
});

const usedOn = (parentId: number, parentNumber: string): PartWhereUsedRow => ({
  bom_item_id: 900 + parentId,
  bom_id: 800 + parentId,
  bom_revision: 'A',
  bom_status: 'released',
  parent_part_id: parentId,
  parent_part_number: parentNumber,
  parent_part_name: 'Test Unit',
  parent_part_revision: '0',
  find_number: '29-2',
  item_number: 29,
  splice_group: null,
  sourcing: 'in_house',
  quantity: 1,
  unit_of_measure: 'EA',
  item_type: 'make',
});

const eco = (id: number, number: string, status: string): PartEcoSummary => ({
  id,
  eco_number: number,
  title: `Change ${number}`,
  status,
});

const documents = [
  { id: 501, document_number: 'DOC-0501', revision: 'A', title: 'Flat pattern 29-2', document_type: 'cad' },
  { id: 502, document_number: 'DOC-0502', revision: 'B', title: 'Drawing 29-2', document_type: 'drawing' },
];

const uploaded: DocumentUploadResult = {
  id: 9001,
  document_number: 'DOC-9001',
  revision: 'A',
  title: 'Flat pattern 29-2 rev',
  document_type: 'cad',
  access_level: 'standard',
};

const renderDialog = (line: BOMItem = makeLine(), options: { canUpload?: boolean } = {}) => {
  const onSaved = jest.fn();
  const onClose = jest.fn();
  render(
    <ToastProvider>
      <RecordChangeDialog
        open
        kind="engineering_change"
        part={unit}
        bomItems={[line]}
        fromBomItem={line}
        canViewDocuments
        canUploadDocuments={options.canUpload ?? true}
        onClose={onClose}
        onSaved={onSaved}
      />
    </ToastProvider>
  );
  return { onSaved, onClose };
};

const mainDialog = () => screen.getByRole('dialog', { name: 'Record engineering change' });

const fillChange = () => {
  fireEvent.change(within(mainDialog()).getByRole('textbox', { name: /^summary/i }), {
    target: { value: 'Widen slot' },
  });
  fireEvent.change(within(mainDialog()).getByRole('textbox', { name: /^what changed/i }), {
    target: { value: 'Slot 0.50 to 0.56 for fit-up.' },
  });
};

const submitButton = () => within(mainDialog()).getByRole('button', { name: 'Record change' });

const waitForLoaded = async () => {
  await waitFor(() => expect(mockApi.getPartWhereUsed).toHaveBeenCalled());
  await waitFor(() => expect(mockApi.getDocuments).toHaveBeenCalled());
  await waitFor(() => expect(screen.getByRole('combobox', { name: /^work order/i })).not.toBeDisabled());
};

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.getRevisionCarryPreview.mockResolvedValue(NO_CARRY);
  jest.spyOn(globalThis.crypto, 'randomUUID').mockImplementation(() => KEY);
  mockApi.getWorkOrders.mockResolvedValue([]);
  mockApi.getPart.mockResolvedValue(makeComponent());
  mockApi.getPartWhereUsed.mockResolvedValue({
    part_id: 129,
    part_number: 'TU-1000-A-29-2',
    used_in: [usedOn(1, 'TU-1000-A')],
  });
  mockApi.getECOs.mockResolvedValue([]);
  mockApi.getDocuments.mockResolvedValue(documents);
  mockApi.getDocumentTypes.mockResolvedValue([
    { value: 'cad', label: 'CAD' },
    { value: 'drawing', label: 'Drawing' },
  ]);
  mockApi.recordPartChangeFromBom.mockResolvedValue(
    makeEntry({
      find_number: '29-2',
      component_part_id: 129,
      component_part_number: 'TU-1000-A-29-2',
      component_revision: '0',
    })
  );
});

afterEach(() => jest.restoreAllMocks());

describe('RecordChangeDialog — from a BOM row', () => {
  it('locks the item, shows the component revision and reads its documents', async () => {
    renderDialog();
    await waitForLoaded();
    const header = within(mainDialog()).getByLabelText('BOM item');
    expect(header).toHaveTextContent('29-2');
    expect(header).toHaveTextContent('TU-1000-A-29-2');
    expect(header).toHaveTextContent('Rev 0');
    expect(within(mainDialog()).queryByRole('combobox', { name: /^item/i })).not.toBeInTheDocument();
    expect(mockApi.getDocuments).toHaveBeenCalledWith({ part_id: 129, latest_only: true, limit: 200 });
    expect(mockApi.getECOs).toHaveBeenCalledWith({ part_id: 1 });
    expect(mockApi.getECOs).toHaveBeenCalledWith({ part_id: 129 });
    const picker = within(mainDialog()).getByRole('combobox', { name: /^document/i });
    openComboBox(picker);
    const names = comboBoxOptions(picker).map(option => option.textContent);
    expect(names.some(name => name?.includes('DOC-0501') && name.includes('CAD'))).toBe(true);
  });

  it('posts the composite with the chosen document and no bump', async () => {
    const { onSaved } = renderDialog();
    await waitForLoaded();
    fillChange();
    selectComboBoxOption(within(mainDialog()).getByRole('combobox', { name: /^document/i }), /DOC-0502/);
    fireEvent.click(submitButton());
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(mockApi.createPartChangeEntry).not.toHaveBeenCalled();
    expect(mockApi.recordPartChangeFromBom).toHaveBeenCalledWith(1, {
      bom_item_id: 29,
      title: 'Widen slot',
      description: 'Slot 0.50 to 0.56 for fit-up.',
      document_id: 502,
      eco_id: null,
      work_order_id: null,
      unit_number: null,
      scope: 'all_units',
      occurred_on: '2026-12-10',
      request_key: KEY,
      bump: null,
    });
  });

  it('prefills the next component revision and requires its own reason', async () => {
    renderDialog();
    await waitForLoaded();
    fillChange();
    fireEvent.click(within(mainDialog()).getByRole('checkbox', { name: /also move TU-1000-A-29-2/i }));
    expect(within(mainDialog()).getByRole('textbox', { name: /^new revision/i })).toHaveValue('1');
    // The summary is never copied into the reason.
    expect(within(mainDialog()).getByRole('textbox', { name: /^revision reason/i })).toHaveValue('');
    expect(submitButton()).toBeDisabled();
    fireEvent.change(within(mainDialog()).getByRole('textbox', { name: /^revision reason/i }), {
      target: { value: 'Slot widened' },
    });
    expect(submitButton()).toBeEnabled();
    fireEvent.click(submitButton());
    await waitFor(() => expect(mockApi.recordPartChangeFromBom).toHaveBeenCalledTimes(1));
    expect(mockApi.recordPartChangeFromBom.mock.calls[0][1].bump).toEqual({
      new_revision: '1',
      reason: 'Slot widened',
      expected_current_revision: '0',
      confirm_used_on_part_ids: [],
    });
  });

  it('a shared component lists its other units and needs the confirmation to bump', async () => {
    mockApi.getPartWhereUsed.mockResolvedValue({
      part_id: 129,
      part_number: 'TU-1000-A-29-2',
      used_in: [usedOn(1, 'TU-1000-A'), usedOn(2, 'TU-2000-B')],
    });
    renderDialog();
    await waitForLoaded();
    const list = await within(mainDialog()).findByRole('list', { name: 'Other units using this component' });
    expect(list).toHaveTextContent('TU-2000-B');
    expect(list).not.toHaveTextContent('TU-1000-A ');
    fillChange();
    fireEvent.click(within(mainDialog()).getByRole('checkbox', { name: /also move/i }));
    fireEvent.change(within(mainDialog()).getByRole('textbox', { name: /^revision reason/i }), {
      target: { value: 'Slot widened' },
    });
    expect(submitButton()).toBeDisabled();
    fireEvent.click(within(mainDialog()).getByRole('checkbox', { name: /i confirm the new revision/i }));
    expect(submitButton()).toBeEnabled();
    fireEvent.click(submitButton());
    await waitFor(() => expect(mockApi.recordPartChangeFromBom).toHaveBeenCalledTimes(1));
    expect(mockApi.recordPartChangeFromBom.mock.calls[0][1].bump?.confirm_used_on_part_ids).toEqual([2]);
  });

  it('a failed where-used read blocks the bump', async () => {
    mockApi.getPartWhereUsed.mockRejectedValue(new Error('down'));
    renderDialog();
    await waitForLoaded();
    fillChange();
    fireEvent.click(within(mainDialog()).getByRole('checkbox', { name: /also move/i }));
    fireEvent.change(within(mainDialog()).getByRole('textbox', { name: /^revision reason/i }), {
      target: { value: 'Slot widened' },
    });
    expect(submitButton()).toBeDisabled();
    expect(screen.getByTestId('bump-blocker')).toHaveTextContent(/where-used could not be loaded/i);
  });

  it('warns when the component is a sub-assembly', async () => {
    const line = makeLine({
      component_part: {
        id: 129,
        part_number: 'TU-1000-A-29-2',
        name: 'Sub',
        revision: '0',
        part_type: 'assembly',
        has_bom: true,
      },
    });
    renderDialog(line);
    await waitForLoaded();
    fireEvent.click(within(mainDialog()).getByRole('checkbox', { name: /also move/i }));
    expect(within(mainDialog()).getByRole('note')).toHaveTextContent(/sub-assembly with its own BOM/i);
  });

  it('never offers a bump on a customer-supplied component', async () => {
    renderDialog(makeLine({ sourcing: 'customer_supplied' }));
    await waitForLoaded();
    expect(within(mainDialog()).queryByRole('checkbox', { name: /also move/i })).not.toBeInTheDocument();
    expect(within(mainDialog()).getByText(/customer-supplied/i)).toBeInTheDocument();
  });

  it('hides closed ECOs unless asked, and sends the chosen one', async () => {
    mockApi.getECOs.mockImplementation(async params =>
      params?.part_id === 1 ? [eco(61, 'ECO-0061', 'approved')] : [eco(62, 'ECO-0062', 'cancelled')]
    );
    renderDialog();
    await waitForLoaded();
    const select = within(mainDialog()).getByRole('combobox', { name: /^eco/i });
    await waitFor(() => expect(within(select).getAllByRole('option')).toHaveLength(2));
    expect(within(select).queryByRole('option', { name: /ECO-0062/ })).not.toBeInTheDocument();
    fireEvent.click(within(mainDialog()).getByRole('checkbox', { name: 'Show closed' }));
    expect(within(select).getByRole('option', { name: /ECO-0062/ })).toBeInTheDocument();
    fireEvent.change(select, { target: { value: '61' } });
    fillChange();
    fireEvent.click(submitButton());
    await waitFor(() => expect(mockApi.recordPartChangeFromBom).toHaveBeenCalledTimes(1));
    expect(mockApi.recordPartChangeFromBom.mock.calls[0][1].eco_id).toBe(61);
  });

  it('preselects an uploaded document and a retry re-sends it without a second upload', async () => {
    mockApi.uploadDocument.mockResolvedValue(uploaded);
    mockApi.recordPartChangeFromBom
      .mockRejectedValueOnce({ response: { status: 409, data: { detail: 'TU-1000-A-29-2 is now Rev 1.' } } })
      .mockResolvedValueOnce(makeEntry({ component_revision: '0' }));
    const { onSaved } = renderDialog();
    await waitForLoaded();
    fillChange();
    fireEvent.click(within(mainDialog()).getByRole('button', { name: 'Upload new' }));
    const upload = screen.getAllByRole('dialog').at(-1) as HTMLElement;
    fireEvent.change(within(upload).getByLabelText(/^file/i), {
      target: { files: [new File(['0'], 'flat-29-2.dxf', { type: 'application/dxf' })] },
    });
    fireEvent.change(within(upload).getByRole('textbox', { name: /^title/i }), {
      target: { value: 'Flat pattern 29-2 rev' },
    });
    await act(async () => {
      fireEvent.submit(
        within(upload)
          .getByRole('button', { name: /^upload$/i })
          .closest('form') as HTMLFormElement
      );
    });
    await waitFor(() => expect(mockApi.uploadDocument).toHaveBeenCalledTimes(1));
    expect((mockApi.uploadDocument.mock.calls[0][0] as FormData).get('part_id')).toBe('129');

    fireEvent.click(submitButton());
    expect(await screen.findByText('TU-1000-A-29-2 is now Rev 1.')).toBeInTheDocument();
    expect(onSaved).not.toHaveBeenCalled();
    fireEvent.click(submitButton());
    await waitFor(() => expect(onSaved).toHaveBeenCalled());

    expect(mockApi.uploadDocument).toHaveBeenCalledTimes(1);
    const [first, second] = mockApi.recordPartChangeFromBom.mock.calls.map(([, payload]) => payload);
    expect(first.document_id).toBe(9001);
    expect(second.document_id).toBe(9001);
    expect(second.request_key).toBe(first.request_key);
  });

  it("guards the bump on the component's LIVE revision, not the line's snapshot, and toasts the new one", async () => {
    // The BOM line still says Rev 0; the component has since moved to Rev B.
    mockApi.getPart.mockResolvedValue(makeComponent({ revision: 'B' }));
    mockApi.recordPartChangeFromBom.mockResolvedValue(
      makeEntry({
        label: 'CL-0042',
        component_part_id: 129,
        component_part_number: 'TU-1000-A-29-2',
        component_revision: 'C',
        // Set only when the bump produced a revision row: what the toast reads, never the form.
        component_part_revision_id: 77,
      })
    );
    renderDialog();
    await waitForLoaded();
    await waitFor(() => expect(within(mainDialog()).getByLabelText('BOM item')).toHaveTextContent('Rev B'));
    fillChange();
    fireEvent.click(within(mainDialog()).getByRole('checkbox', { name: /also move/i }));
    expect(within(mainDialog()).getByRole('textbox', { name: /^new revision/i })).toHaveValue('C');
    fireEvent.change(within(mainDialog()).getByRole('textbox', { name: /^revision reason/i }), {
      target: { value: 'Slot widened' },
    });
    fireEvent.click(submitButton());
    await waitFor(() => expect(mockApi.recordPartChangeFromBom).toHaveBeenCalledTimes(1));
    expect(mockApi.recordPartChangeFromBom.mock.calls[0][1].bump).toMatchObject({
      new_revision: 'C',
      expected_current_revision: 'B',
    });
    expect(await screen.findByText(/TU-1000-A-29-2 now Rev C/)).toBeInTheDocument();
  });

  it('a 409 re-reads the component and where-used, and a new user clears the confirmation', async () => {
    mockApi.getPartWhereUsed
      .mockResolvedValueOnce({
        part_id: 129,
        part_number: 'TU-1000-A-29-2',
        used_in: [usedOn(1, 'TU-1000-A'), usedOn(2, 'TU-2000-B')],
      })
      .mockResolvedValue({
        part_id: 129,
        part_number: 'TU-1000-A-29-2',
        used_in: [usedOn(1, 'TU-1000-A'), usedOn(2, 'TU-2000-B'), usedOn(3, 'TU-3000-C')],
      });
    mockApi.recordPartChangeFromBom.mockRejectedValueOnce({
      response: { status: 409, data: { detail: 'Component TU-1000-A-29-2 is also used on TU-3000-C.' } },
    });
    renderDialog();
    await waitForLoaded();
    fillChange();
    fireEvent.click(within(mainDialog()).getByRole('checkbox', { name: /also move/i }));
    fireEvent.change(within(mainDialog()).getByRole('textbox', { name: /^revision reason/i }), {
      target: { value: 'Slot widened' },
    });
    fireEvent.click(within(mainDialog()).getByRole('checkbox', { name: /i confirm the new revision/i }));
    fireEvent.click(submitButton());
    expect(await screen.findByText(/also used on TU-3000-C/)).toBeInTheDocument();

    // Both reads run again, the new unit is listed, and the earlier tick no longer covers it.
    await waitFor(() => expect(mockApi.getPartWhereUsed).toHaveBeenCalledTimes(2));
    expect(mockApi.getPart).toHaveBeenCalledTimes(2);
    const list = await within(mainDialog()).findByRole('list', { name: 'Other units using this component' });
    await waitFor(() => expect(list).toHaveTextContent('TU-3000-C'));
    expect(within(mainDialog()).getByRole('checkbox', { name: /i confirm the new revision/i })).not.toBeChecked();
    expect(submitButton()).toBeDisabled();

    fireEvent.click(within(mainDialog()).getByRole('checkbox', { name: /i confirm the new revision/i }));
    fireEvent.click(submitButton());
    await waitFor(() => expect(mockApi.recordPartChangeFromBom).toHaveBeenCalledTimes(2));
    expect(mockApi.recordPartChangeFromBom.mock.calls[1][1].bump?.confirm_used_on_part_ids).toEqual([2, 3]);
  });

  it('treats a blank component revision as A, as the server does', async () => {
    mockApi.getPart.mockResolvedValue(makeComponent({ revision: '' }));
    renderDialog();
    await waitForLoaded();
    fillChange();
    fireEvent.click(within(mainDialog()).getByRole('checkbox', { name: /also move/i }));
    fireEvent.change(within(mainDialog()).getByRole('textbox', { name: /^new revision/i }), {
      target: { value: 'B' },
    });
    fireEvent.change(within(mainDialog()).getByRole('textbox', { name: /^revision reason/i }), {
      target: { value: 'Slot widened' },
    });
    fireEvent.click(submitButton());
    await waitFor(() => expect(mockApi.recordPartChangeFromBom).toHaveBeenCalledTimes(1));
    expect(mockApi.recordPartChangeFromBom.mock.calls[0][1].bump?.expected_current_revision).toBe('A');
  });

  it('refuses a new revision equal to the current one', async () => {
    renderDialog();
    await waitForLoaded();
    fillChange();
    fireEvent.click(within(mainDialog()).getByRole('checkbox', { name: /also move/i }));
    fireEvent.change(within(mainDialog()).getByRole('textbox', { name: /^new revision/i }), {
      target: { value: '0' },
    });
    fireEvent.change(within(mainDialog()).getByRole('textbox', { name: /^revision reason/i }), {
      target: { value: 'Slot widened' },
    });
    expect(submitButton()).toBeDisabled();
    expect(screen.getByTestId('bump-blocker')).toHaveTextContent(/must differ from the current one/i);
    expect(mockApi.recordPartChangeFromBom).not.toHaveBeenCalled();
  });

  it('never offers a bump when the component part itself is flagged customer-supplied', async () => {
    // The line's own sourcing is in-house; the part record carries the flag.
    mockApi.getPart.mockResolvedValue(makeComponent({ customer_supplied: true }));
    renderDialog();
    await waitForLoaded();
    await waitFor(() =>
      expect(within(mainDialog()).queryByRole('checkbox', { name: /also move/i })).not.toBeInTheDocument()
    );
    expect(within(mainDialog()).getByText(/customer-supplied/i)).toBeInTheDocument();
  });

  it('asks before discarding a ticked bump', async () => {
    const confirm = jest.spyOn(window, 'confirm').mockReturnValue(false);
    const { onClose } = renderDialog();
    await waitForLoaded();
    fireEvent.click(within(mainDialog()).getByRole('checkbox', { name: /also move/i }));
    fireEvent.click(within(mainDialog()).getByRole('button', { name: 'Cancel' }));
    expect(confirm).toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
  });
});

describe('RecordChangeDialog — from a BOM row: PR 11 carry disclosure', () => {
  const COMPONENT_CARRY = {
    part_id: 129,
    part_number: 'TU-1000-A-29-2',
    revision: '0',
    entry_ids: [61, 62],
    count: 2,
    labels: ['CL-0061', 'CL-0062'],
    token_would_be_refused: false,
  };
  const tickBump = () => {
    fireEvent.click(within(mainDialog()).getByRole('checkbox', { name: /also move TU-1000-A-29-2/i }));
    fireEvent.change(within(mainDialog()).getByRole('textbox', { name: /^revision reason/i }), {
      target: { value: 'Slot widened' },
    });
  };

  it("reads the COMPONENT's preview only once a bump is ticked, and shows its count", async () => {
    mockApi.getRevisionCarryPreview.mockResolvedValue(COMPONENT_CARRY);
    renderDialog();
    await waitForLoaded();
    fillChange();
    expect(mockApi.getRevisionCarryPreview).not.toHaveBeenCalled();
    expect(screen.queryByTestId('revision-carry-disclosure')).not.toBeInTheDocument();

    tickBump();
    const line = await within(mainDialog()).findByTestId('revision-carry-disclosure');
    expect(mockApi.getRevisionCarryPreview).toHaveBeenCalledWith(129);
    expect(line).toHaveTextContent(
      '2 open engineering changes for all units on TU-1000-A-29-2 (CL-0061, CL-0062) will move to ' +
        '\u201cneeds re-confirmation\u201d at Rev 1.'
    );
    expect(line).toHaveTextContent('keep a \u201cchanged — verify (old-revision job)\u201d badge');

    // Unticking the bump takes the line away again.
    fireEvent.click(within(mainDialog()).getByRole('checkbox', { name: /also move TU-1000-A-29-2/i }));
    expect(screen.queryByTestId('revision-carry-disclosure')).not.toBeInTheDocument();
  });

  it('shows nothing when the component has nothing to carry', async () => {
    renderDialog();
    await waitForLoaded();
    fillChange();
    tickBump();
    await waitFor(() => expect(mockApi.getRevisionCarryPreview).toHaveBeenCalledWith(129));
    await waitFor(() => expect(screen.queryByTestId('revision-carry-loading')).not.toBeInTheDocument());
    expect(screen.queryByTestId('revision-carry-disclosure')).not.toBeInTheDocument();
  });

  it('a WARNING toast with the carried count when the server reports component_carried_forward_entry_ids', async () => {
    mockApi.getRevisionCarryPreview.mockResolvedValue(COMPONENT_CARRY);
    const saved: PartBomChangeRecordResponse = {
      ...makeEntry({
        label: 'CL-0070',
        component_part_id: 129,
        component_part_number: 'TU-1000-A-29-2',
        component_revision: '1',
        component_part_revision_id: 78,
      }),
      component_carried_forward_entry_ids: [61, 62],
    };
    mockApi.recordPartChangeFromBom.mockResolvedValue(saved);
    const { onSaved } = renderDialog();
    await waitForLoaded();
    fillChange();
    tickBump();
    fireEvent.click(submitButton());
    const toast = await screen.findByText(
      'CL-0070 recorded · TU-1000-A-29-2 now Rev 1. 2 open TU-1000-A-29-2 changes need re-confirmation: ' +
        'answer them under Re-confirm changes on the Change Log tab.'
    );
    expect(toast.closest('[role="alert"]')).toHaveClass('bg-amber-600');
    await waitFor(() => expect(onSaved).toHaveBeenCalledWith(saved));
  });

  it('a success toast when the response carries an empty list (a bump that moved nothing)', async () => {
    mockApi.recordPartChangeFromBom.mockResolvedValue({
      ...makeEntry({
        label: 'CL-0071',
        component_part_id: 129,
        component_part_number: 'TU-1000-A-29-2',
        component_revision: '1',
        component_part_revision_id: 79,
      }),
      component_carried_forward_entry_ids: [],
    });
    renderDialog();
    await waitForLoaded();
    fillChange();
    tickBump();
    fireEvent.click(submitButton());
    const toast = await screen.findByText('CL-0071 recorded · TU-1000-A-29-2 now Rev 1');
    expect(toast.closest('[role="status"]')).toHaveClass('bg-green-600');
  });

  it('re-reads the preview after a 409', async () => {
    mockApi.getRevisionCarryPreview.mockResolvedValue(COMPONENT_CARRY);
    mockApi.recordPartChangeFromBom.mockRejectedValueOnce({
      response: { status: 409, data: { detail: 'TU-1000-A-29-2 moved to Rev 1 since you opened this.' } },
    });
    renderDialog();
    await waitForLoaded();
    fillChange();
    tickBump();
    await within(mainDialog()).findByTestId('revision-carry-disclosure');
    expect(mockApi.getRevisionCarryPreview).toHaveBeenCalledTimes(1);
    fireEvent.click(submitButton());
    expect(await screen.findByText(/moved to Rev 1 since you opened this/)).toBeInTheDocument();
    await waitFor(() => expect(mockApi.getRevisionCarryPreview).toHaveBeenCalledTimes(2));
  });
});

describe('prefillComponentRevision', () => {
  it.each([
    ['0', '1'],
    ['A', 'B'],
    ['Z', 'AA'],
    ['X1', ''],
    ['ZZZZZ', ''],
  ])('%s -> %s', (current, next) => {
    expect(prefillComponentRevision(current)).toBe(next);
  });
});
