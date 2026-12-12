/**
 * Dead BOM component lines (Unit Change Log PR 12b).
 *
 * A line whose component part is deleted, inactive or not in this company is flagged on every BOM
 * view (chip + header count), the release / activate refusal is the server's sentence verbatim, and
 * the three copy callers turn their toast into a WARNING when the server lists dead lines on the new
 * draft. Flags are optional on the wire: an older API sends neither, and the line reads as live.
 * Fictitious data only.
 */
import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import api from '../../services/api';
import { ToastProvider } from '../ui';
import { PartBOMTab } from './PartBOMTab';
import { BOMRevisionsPanel } from './BOMRevisionsPanel';
import { BOMItemEditor } from './BOMItemEditor';
import { copyBumpedSubAssemblyBom } from './changeLog/RecordChangeDialog';
import type { Part } from '../../types';
import type {
  BOM,
  BOMItem,
  BOMItemPart,
  BOMRevisionCopyResult,
  CustomerRevisionResult,
  DeadComponentLine,
} from '../../types/engineering';
import { countDeadComponentLines, deadComponentCopyNote, deadComponentReason } from '../../utils/deadComponent';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: {
    activateBOM: jest.fn(),
    addBOMItem: jest.fn(),
    copyBomToCurrentRevision: jest.fn(),
    createBOM: jest.fn(),
    createCustomerRevision: jest.fn(),
    createMaterial: jest.fn(),
    createPart: jest.fn(),
    deleteBOM: jest.fn(),
    deleteBOMItem: jest.fn(),
    explodeBOM: jest.fn(),
    getPartBOMs: jest.fn(),
    getParts: jest.fn(),
    getRevisionCarryPreview: jest.fn(),
    releaseBOM: jest.fn(),
    unreleaseBOM: jest.fn(),
    updateBOMItem: jest.fn(),
  },
}));

const mockApi = api as jest.Mocked<typeof api>;

const axiosError = (status: number, detail: unknown) =>
  Object.assign(new Error(`Request failed with status code ${status}`), { response: { status, data: { detail } } });

const part: Part = {
  id: 7,
  version: 1,
  part_number: 'ZZ-100-TEST-A',
  revision: '0',
  name: 'Test Assembly',
  part_type: 'assembly',
  unit_of_measure: 'EA',
  standard_cost: 0,
  is_critical: false,
  requires_inspection: false,
  backflush_components: false,
  is_active: true,
  status: 'active',
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
};

const component = (id: number, partNumber: string, flags: Partial<BOMItemPart> = {}): BOMItemPart => ({
  id,
  part_number: partNumber,
  name: `Name of ${partNumber}`,
  revision: 'A',
  part_type: 'purchased',
  ...flags,
});

const line = (id: number, componentPart: BOMItemPart | null | undefined, bomId = 1): BOMItem => ({
  id,
  bom_id: bomId,
  component_part_id: 200 + id,
  item_number: id * 10,
  quantity: 1,
  item_type: 'buy',
  line_type: 'component',
  unit_of_measure: 'EA',
  scrap_factor: 0,
  is_optional: false,
  is_alternate: false,
  // The API renders a foreign line's component as null; the static type only says optional.
  component_part: componentPart as BOMItemPart | undefined,
});

const LIVE = line(1, component(201, 'ZZ-201-TEST-C', { is_deleted: false, is_active: true }));
const LEGACY = line(2, component(202, 'ZZ-202-TEST-L')); // an API that predates the flags
const DELETED = line(3, component(203, 'ZZ-203-TEST-D', { is_deleted: true, is_active: false }));
const INACTIVE = line(4, component(204, 'ZZ-204-TEST-E', { is_deleted: false, is_active: false }));
const FOREIGN = line(5, null);

const bomWith = (items: BOMItem[], overrides: Partial<BOM> = {}): BOM => ({
  id: 1,
  part_id: 7,
  revision: '0',
  bom_type: 'standard',
  status: 'draft',
  is_active: false,
  items,
  ...overrides,
});

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.getRevisionCarryPreview.mockResolvedValue({
    part_id: 0,
    part_number: '',
    revision: null,
    entry_ids: [],
    count: 0,
    labels: [],
    token_would_be_refused: false,
  });
});

describe('deadComponentReason', () => {
  it('reads deleted first, then inactive, and null as not in this company', () => {
    expect(deadComponentReason(LIVE)).toBeNull();
    expect(deadComponentReason(LEGACY)).toBeNull();
    expect(deadComponentReason(DELETED)).toBe('deleted');
    expect(deadComponentReason(INACTIVE)).toBe('inactive');
    expect(deadComponentReason(FOREIGN)).toBe('not_in_company');
    // `undefined` (a fixture or a view that never carried the part) is not read as foreign.
    expect(deadComponentReason(line(6, undefined))).toBeNull();
    expect(countDeadComponentLines([LIVE, LEGACY, DELETED, INACTIVE, FOREIGN])).toBe(3);
    expect(countDeadComponentLines(undefined)).toBe(0);
  });

  it('names lines in the copy note but never a foreign part, and caps the list', () => {
    const lines: DeadComponentLine[] = [
      {
        bom_item_id: 1,
        item_number: 20,
        component_part_id: 203,
        component_part_number: 'ZZ-203-TEST-D',
        reason: 'deleted',
      },
      {
        bom_item_id: 2,
        item_number: 40,
        component_part_id: null,
        component_part_number: null,
        reason: 'not_in_company',
      },
    ];
    expect(deadComponentCopyNote(lines)).toBe(
      '2 copied lines name a deleted, inactive or out-of-company part (line 20 (ZZ-203-TEST-D), line 40). ' +
        'Replace them before releasing the new BOM.'
    );
    expect(deadComponentCopyNote([])).toBe('');
    expect(deadComponentCopyNote(undefined)).toBe('');
    const many = Array.from(
      { length: 7 },
      (_, i): DeadComponentLine => ({
        bom_item_id: i,
        item_number: (i + 1) * 10,
        component_part_number: `ZZ-${i}-TEST`,
        reason: 'inactive',
      })
    );
    expect(deadComponentCopyNote(many)).toContain(', and 2 more).');
  });
});

function renderTab(bom: BOM) {
  return render(
    <ToastProvider>
      <MemoryRouter>
        <PartBOMTab part={part} bom={bom} onBOMChanged={jest.fn().mockResolvedValue(undefined)} />
      </MemoryRouter>
    </ToastProvider>
  );
}

const rowFor = (partNumber: string) => screen.getByText(partNumber).closest('tr') as HTMLElement;

describe('PartBOMTab: dead component chips and header count', () => {
  it('chips each dead line, counts them in the header, and leaves live and legacy lines bare', () => {
    renderTab(bomWith([LIVE, LEGACY, DELETED, INACTIVE, FOREIGN]));

    expect(within(rowFor('ZZ-201-TEST-C')).queryByTestId('dead-component-chip')).toBeNull();
    expect(within(rowFor('ZZ-202-TEST-L')).queryByTestId('dead-component-chip')).toBeNull();
    expect(within(rowFor('ZZ-203-TEST-D')).getByTestId('dead-component-chip')).toHaveTextContent('Deleted part');
    expect(within(rowFor('ZZ-204-TEST-E')).getByTestId('dead-component-chip')).toHaveTextContent('Inactive part');
    const foreignChip = screen
      .getAllByTestId('dead-component-chip')
      .find(chip => chip.getAttribute('data-reason') === 'not_in_company');
    expect(foreignChip).toHaveTextContent('Part unavailable');

    expect(screen.getByTestId('dead-component-banner')).toHaveTextContent(
      '3 lines name a deleted, inactive or out-of-company part. Replace or remove them (or reactivate the part) ' +
        'before this BOM can be released or activated.'
    );
  });

  it('renders no chip and no banner when the API predates the flags', () => {
    renderTab(bomWith([LEGACY]));
    expect(screen.queryByTestId('dead-component-chip')).toBeNull();
    expect(screen.queryByTestId('dead-component-banner')).toBeNull();
  });

  it('on an ACTIVE released BOM says it stays active rather than implying a refusal', () => {
    renderTab(bomWith([INACTIVE], { status: 'released', is_active: true }));
    expect(screen.getByTestId('dead-component-banner')).toHaveTextContent(
      '1 line names a deleted, inactive or out-of-company part. This BOM stays active'
    );
  });

  it('tones the banner amber when every dead line is only inactive, red once one is deleted', () => {
    const { unmount } = renderTab(bomWith([INACTIVE]));
    expect(screen.getByTestId('dead-component-banner')).toHaveAttribute('data-tone', 'amber');
    unmount();
    renderTab(bomWith([INACTIVE, DELETED]));
    expect(screen.getByTestId('dead-component-banner')).toHaveAttribute('data-tone', 'red');
  });

  it('shows the release 409 verbatim and changes nothing on screen', async () => {
    const detail =
      'BOM rev 0 cannot be released: line 30 (ZZ-203-TEST-D) is a deleted part. ' +
      'Replace or remove these lines (or reactivate the part) first.';
    mockApi.releaseBOM.mockRejectedValue(axiosError(409, detail));
    renderTab(bomWith([LIVE, DELETED]));

    fireEvent.click(screen.getByRole('button', { name: /release/i }));
    expect(await screen.findByText(detail)).toBeInTheDocument();
    expect(mockApi.releaseBOM).toHaveBeenCalledWith(1);
    expect(screen.getByRole('button', { name: /release/i })).toBeInTheDocument();
  });
});

describe('BOMItemEditor: a dead line is flagged, not blocked', () => {
  it('shows the chip for a deleted component and nothing for a live one', () => {
    const { unmount } = render(
      <ToastProvider>
        <BOMItemEditor item={DELETED} onClose={jest.fn()} onSaved={jest.fn().mockResolvedValue(undefined)} />
      </ToastProvider>
    );
    expect(screen.getByTestId('dead-component-chip')).toHaveTextContent('Deleted part');
    expect(screen.getByRole('button', { name: 'Save component' })).toBeEnabled();
    unmount();

    render(
      <ToastProvider>
        <BOMItemEditor item={LIVE} onClose={jest.fn()} onSaved={jest.fn().mockResolvedValue(undefined)} />
      </ToastProvider>
    );
    expect(screen.queryByTestId('dead-component-chip')).toBeNull();
  });
});

describe('BOMRevisionsPanel: dead line count, activate refusal, copy warnings', () => {
  const PART = { id: 7, part_number: 'ZZ-100-TEST-A', revision: '0' };
  const ACTIVE = bomWith([LIVE, INACTIVE], { status: 'released', is_active: true });
  const NEXT = bomWith([line(7, component(207, 'ZZ-207-TEST-F', { is_deleted: true, is_active: false }), 2)], {
    id: 2,
    revision: '1',
    status: 'released',
    is_active: false,
  });

  function renderPanel(props: Partial<React.ComponentProps<typeof BOMRevisionsPanel>> = {}) {
    const onBomCopied = jest.fn();
    const onCustomerRevision = jest.fn();
    render(
      <ToastProvider>
        <BOMRevisionsPanel
          part={PART}
          boms={[ACTIVE, NEXT]}
          viewedBomId={1}
          onView={jest.fn()}
          canCopy
          canActivate
          onCustomerRevision={onCustomerRevision}
          onActivated={jest.fn()}
          onBomCopied={onBomCopied}
          {...props}
        />
      </ToastProvider>
    );
    return { onBomCopied, onCustomerRevision };
  }

  it('counts dead lines per revision, the active one included', () => {
    renderPanel();
    expect(screen.getByTestId('bom-revision-dead-1')).toHaveTextContent('1 line to replace');
    expect(screen.getByTestId('bom-revision-dead-2')).toHaveTextContent('1 line to replace');
  });

  it('shows the activate 409 verbatim and leaves the active BOM as it was', async () => {
    const detail =
      'BOM rev 1 cannot become the active BOM of part ZZ-100-TEST-A: line 70 (ZZ-207-TEST-F) is a deleted part. ' +
      'Replace or remove these lines (or reactivate the part) first.';
    mockApi.activateBOM.mockRejectedValue(axiosError(409, detail));
    renderPanel();
    fireEvent.click(within(screen.getByTestId('bom-revision-2')).getByRole('button', { name: 'Activate' }));
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Activate' }));

    expect(await screen.findByText(detail)).toBeInTheDocument();
    expect(within(screen.getByTestId('bom-revision-1')).getByText('Active')).toBeInTheDocument();
  });

  it('CustomerRevisionDialog: a warning toast naming the dead lines of the new draft', async () => {
    const result: CustomerRevisionResult = {
      part: { id: 7, part_number: 'ZZ-100-TEST-A', revision: '1' } as Part,
      part_id: 7,
      part_number: 'ZZ-100-TEST-A',
      previous_revision: '0',
      revision: '1',
      part_revision_id: 31,
      source_bom_id: 1,
      source_bom_revision: '0',
      new_bom_id: 3,
      copied_line_count: 2,
      carried_forward_entry_ids: [],
      dead_component_lines: [
        {
          bom_item_id: 9,
          item_number: 40,
          component_part_id: 204,
          component_part_number: 'ZZ-204-TEST-E',
          reason: 'inactive',
        },
      ],
    };
    mockApi.createCustomerRevision.mockResolvedValue(result);
    const { onCustomerRevision } = renderPanel({ boms: [ACTIVE] });
    fireEvent.click(screen.getByRole('button', { name: 'New customer revision' }));
    fireEvent.change(screen.getByRole('textbox', { name: /^new revision/i }), { target: { value: '1' } });
    fireEvent.change(screen.getByRole('textbox', { name: /^reason/i }), { target: { value: 'Drawing change' } });
    fireEvent.click(screen.getByRole('button', { name: 'Record customer revision' }));

    await waitFor(() => expect(onCustomerRevision).toHaveBeenCalledWith(result));
    const toast = await screen.findByText(
      'ZZ-100-TEST-A is now Rev 1. A draft BOM at Rev 1 was copied with 2 lines. 1 copied line names a deleted, ' +
        'inactive or out-of-company part (line 40 (ZZ-204-TEST-E)). Replace it before releasing the new BOM.'
    );
    expect(toast.closest('[role="alert"]')).toHaveAttribute('data-toast-type', 'warning');
  });

  it('BOMRevisionCopyDialog: a warning toast when the copy carries a foreign line, never naming it', async () => {
    const result: BOMRevisionCopyResult = {
      part_id: 7,
      part_number: 'ZZ-100-TEST-A',
      revision: '1',
      source_bom_id: 1,
      source_bom_revision: '0',
      new_bom_id: 3,
      copied_line_count: 2,
      dead_component_lines: [
        {
          bom_item_id: 9,
          item_number: 50,
          component_part_id: null,
          component_part_number: null,
          reason: 'not_in_company',
        },
      ],
    };
    mockApi.copyBomToCurrentRevision.mockResolvedValue(result);
    const { onBomCopied } = renderPanel({ part: { ...PART, revision: '1' }, boms: [ACTIVE] });
    fireEvent.click(screen.getByRole('button', { name: 'Copy BOM Rev 0 to Rev 1' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.change(within(dialog).getByRole('textbox', { name: /^reason/i }), {
      target: { value: 'Drawing change' },
    });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Copy BOM' }));

    await waitFor(() => expect(onBomCopied).toHaveBeenCalledWith(result));
    const toast = await screen.findByText(
      'Draft BOM Rev 1 created for ZZ-100-TEST-A with 2 lines. Rev 0 stays active. 1 copied line names a deleted, ' +
        'inactive or out-of-company part (line 50). Replace it before releasing the new BOM.'
    );
    expect(toast.closest('[role="alert"]')).toHaveAttribute('data-toast-type', 'warning');
  });

  it('BOMRevisionCopyDialog: still a success toast when the server lists no dead lines', async () => {
    mockApi.copyBomToCurrentRevision.mockResolvedValue({
      part_id: 7,
      part_number: 'ZZ-100-TEST-A',
      revision: '1',
      source_bom_id: 1,
      source_bom_revision: '0',
      new_bom_id: 3,
      copied_line_count: 2,
      dead_component_lines: [],
    });
    renderPanel({ part: { ...PART, revision: '1' }, boms: [ACTIVE] });
    fireEvent.click(screen.getByRole('button', { name: 'Copy BOM Rev 0 to Rev 1' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.change(within(dialog).getByRole('textbox', { name: /^reason/i }), {
      target: { value: 'Drawing change' },
    });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Copy BOM' }));
    const toast = await screen.findByText(
      'Draft BOM Rev 1 created for ZZ-100-TEST-A with 2 lines. Rev 0 stays active.'
    );
    expect(toast.closest('[role="status"], [role="alert"]')).toHaveAttribute('data-toast-type', 'success');
  });
});

describe('RecordChangeDialog: the sub-assembly copy follow-up', () => {
  const request = { componentPartId: 9, partNumber: 'ZZ-300-TEST-S', label: 'B', reason: 'Bump' };

  it('warns when the copied draft carries dead lines', async () => {
    mockApi.copyBomToCurrentRevision.mockResolvedValue({
      part_id: 9,
      part_number: 'ZZ-300-TEST-S',
      revision: 'B',
      source_bom_id: 4,
      new_bom_id: 5,
      copied_line_count: 3,
      dead_component_lines: [
        {
          bom_item_id: 1,
          item_number: 10,
          component_part_id: 203,
          component_part_number: 'ZZ-203-TEST-D',
          reason: 'deleted',
        },
      ],
    });
    const showToast = jest.fn();
    await copyBumpedSubAssemblyBom(request, showToast);
    expect(showToast).toHaveBeenCalledWith(
      'warning',
      "ZZ-300-TEST-S's BOM copied to a draft at Rev B (3 lines). 1 copied line names a deleted, inactive or " +
        'out-of-company part (line 10 (ZZ-203-TEST-D)). Replace it before releasing the new BOM.'
    );
  });

  it('stays a success when the field is absent (an API that predates it)', async () => {
    mockApi.copyBomToCurrentRevision.mockResolvedValue({
      part_id: 9,
      part_number: 'ZZ-300-TEST-S',
      revision: 'B',
      source_bom_id: 4,
      new_bom_id: 5,
      copied_line_count: 1,
    });
    const showToast = jest.fn();
    await copyBumpedSubAssemblyBom(request, showToast);
    expect(showToast).toHaveBeenCalledWith('success', "ZZ-300-TEST-S's BOM copied to a draft at Rev B (1 line).");
  });
});
