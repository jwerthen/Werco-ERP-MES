/**
 * RecordChangeDialog from a BOM row — the sub-assembly BOM copy (Unit Change Log PR 9).
 *
 * When the bumped component has its own BOM and the user may copy (`canCopyBomRevision`), a
 * ticked-by-default box replaces the "does not create a new BOM" warning. The copy is a SECOND
 * request, sent only after the change saved (201 or a 200 replay), for the COMPONENT, with
 * `expected_revision` = the bump label and no `source_bom_id`. A failure never undoes or hides the
 * saved change: a 409 whose copy already exists is INFO, anything else a WARNING, never an error.
 * Fictitious data only: unit ZZ-100-TEST-A, sub-assembly ZZ-200-TEST-B.
 */
import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import api from '../../../services/api';
import { ToastProvider } from '../../ui';
import { RecordChangeDialog } from './RecordChangeDialog';
import { makeEntry } from '../../../test-utils/partChangeFixtures';
import type { Part } from '../../../types';
import type { BOM, BOMItem, BOMRevisionCopyResult } from '../../../types/engineering';

jest.mock('../../../services/api', () => ({
  __esModule: true,
  default: {
    createPartChangeEntry: jest.fn(),
    recordPartChangeFromBom: jest.fn(),
    copyBomToCurrentRevision: jest.fn(),
    getPartBOMs: jest.fn(),
    getWorkOrders: jest.fn(),
    getPart: jest.fn(),
    getRevisionCarryPreview: jest.fn(),
    getPartWhereUsed: jest.fn(),
    getECOs: jest.fn(),
    getDocuments: jest.fn(),
    getDocumentTypes: jest.fn(),
  },
}));

jest.mock('../../../utils/centralTime', () => ({
  ...jest.requireActual('../../../utils/centralTime'),
  getCentralTodayISODate: () => '2026-12-11',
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
const unit = { id: 1, part_number: 'ZZ-100-TEST-A', revision: 'A' };
const KEY = '44444444-4444-4444-8444-444444444444';

const component: Part = {
  id: 200,
  version: 1,
  part_number: 'ZZ-200-TEST-B',
  revision: 'a',
  name: 'Sub-assembly B',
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

const makeLine = (hasBom: boolean): BOMItem => ({
  id: 31,
  bom_id: 10,
  component_part_id: 200,
  item_number: 3,
  find_number: '3',
  splice_group: null,
  quantity: 1,
  item_type: 'make',
  line_type: 'component',
  unit_of_measure: 'EA',
  scrap_factor: 0,
  is_optional: false,
  is_alternate: false,
  component_part: {
    id: 200,
    part_number: 'ZZ-200-TEST-B',
    name: 'Sub-assembly B',
    revision: 'a',
    part_type: 'assembly',
    has_bom: hasBom,
  },
});

const copyResult: BOMRevisionCopyResult = {
  part_id: 200,
  part_number: 'ZZ-200-TEST-B',
  revision: 'B',
  source_bom_id: 70,
  source_bom_revision: 'A',
  new_bom_id: 71,
  copied_line_count: 3,
  status: 'draft',
  is_active: false,
};

const bomAt = (id: number, revision: string): BOM => ({
  id,
  part_id: 200,
  revision,
  bom_type: 'standard',
  status: 'draft',
  is_active: false,
  items: [],
});

const axiosError = (status: number, detail: unknown) =>
  Object.assign(new Error(`Request failed with status code ${status}`), { response: { status, data: { detail } } });

const renderDialog = ({ hasBom = true, canCopy = true }: { hasBom?: boolean; canCopy?: boolean } = {}) => {
  const onSaved = jest.fn();
  const line = makeLine(hasBom);
  render(
    <ToastProvider>
      <RecordChangeDialog
        open
        kind="engineering_change"
        part={unit}
        bomItems={[line]}
        fromBomItem={line}
        canCopyBomRevision={canCopy}
        onClose={jest.fn()}
        onSaved={onSaved}
      />
    </ToastProvider>
  );
  return { onSaved };
};

const mainDialog = () => screen.getByRole('dialog', { name: 'Record engineering change' });
const submitButton = () => within(mainDialog()).getByRole('button', { name: 'Record change' });
const copyBox = () => within(mainDialog()).queryByRole('checkbox', { name: /also copy ZZ-200-TEST-B's active BOM/i });

const loadAndFill = async ({ bump = true }: { bump?: boolean } = {}) => {
  await waitFor(() => expect(mockApi.getPartWhereUsed).toHaveBeenCalled());
  await waitFor(() => expect(within(mainDialog()).getByLabelText('BOM item')).toHaveTextContent('Rev a'));
  fireEvent.change(within(mainDialog()).getByRole('textbox', { name: /^summary/i }), {
    target: { value: 'Add a gusset' },
  });
  fireEvent.change(within(mainDialog()).getByRole('textbox', { name: /^what changed/i }), {
    target: { value: 'Gusset added at the corner for stiffness.' },
  });
  if (!bump) return;
  fireEvent.click(within(mainDialog()).getByRole('checkbox', { name: /also move ZZ-200-TEST-B/i }));
  // Typed lower case on purpose: the copy's expected_revision is the bump label upper-cased.
  fireEvent.change(within(mainDialog()).getByRole('textbox', { name: /^new revision/i }), {
    target: { value: 'b' },
  });
  fireEvent.change(within(mainDialog()).getByRole('textbox', { name: /^revision reason/i }), {
    target: { value: 'Gusset added' },
  });
};

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.getRevisionCarryPreview.mockResolvedValue(NO_CARRY);
  jest.spyOn(globalThis.crypto, 'randomUUID').mockImplementation(() => KEY);
  mockApi.getWorkOrders.mockResolvedValue([]);
  mockApi.getPart.mockResolvedValue(component);
  mockApi.getPartWhereUsed.mockResolvedValue({ part_id: 200, part_number: 'ZZ-200-TEST-B', used_in: [] });
  mockApi.getECOs.mockResolvedValue([]);
  mockApi.getDocuments.mockResolvedValue([]);
  mockApi.getDocumentTypes.mockResolvedValue([]);
  mockApi.recordPartChangeFromBom.mockResolvedValue(
    makeEntry({
      label: 'CL-0090',
      component_part_id: 200,
      component_part_number: 'ZZ-200-TEST-B',
      component_revision: 'B',
      component_part_revision_id: 77,
    })
  );
  mockApi.copyBomToCurrentRevision.mockResolvedValue(copyResult);
  mockApi.getPartBOMs.mockResolvedValue([]);
});

afterEach(() => jest.restoreAllMocks());

describe('RecordChangeDialog — the sub-assembly BOM copy offer', () => {
  it('replaces the warning with a ticked copy box for a sub-assembly bump by a user who may copy', async () => {
    renderDialog();
    await loadAndFill();
    expect(copyBox()).toBeChecked();
    expect(screen.queryByTestId('sub-assembly-bom-warning')).not.toBeInTheDocument();
  });

  it('keeps the warning, with where the copy is made, for a user who may not copy', async () => {
    renderDialog({ canCopy: false });
    await loadAndFill();
    expect(copyBox()).not.toBeInTheDocument();
    const warning = screen.getByTestId('sub-assembly-bom-warning');
    expect(warning).toHaveTextContent('The new revision does not create a new BOM.');
    expect(warning).toHaveTextContent("A supervisor or manager can copy its BOM from the part's BOM tab.");
  });

  it('offers nothing for a component without its own BOM', async () => {
    renderDialog({ hasBom: false });
    await loadAndFill();
    expect(copyBox()).not.toBeInTheDocument();
    expect(screen.queryByTestId('sub-assembly-bom-warning')).not.toBeInTheDocument();
  });
});

describe('RecordChangeDialog — the follow-up copy request', () => {
  it('after the save, copies the COMPONENT to the bump label (upper-cased) with no source BOM', async () => {
    const { onSaved } = renderDialog();
    await loadAndFill();
    fireEvent.click(submitButton());

    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(mockApi.recordPartChangeFromBom).toHaveBeenCalledTimes(1);
    expect(mockApi.copyBomToCurrentRevision).toHaveBeenCalledWith(200, {
      reason: 'Copied with revision change: Gusset added',
      expected_revision: 'B',
      source_bom_id: null,
    });
    // The copy is the SECOND request, after the change saved.
    expect(mockApi.recordPartChangeFromBom.mock.invocationCallOrder[0]).toBeLessThan(
      mockApi.copyBomToCurrentRevision.mock.invocationCallOrder[0]
    );
    expect(await screen.findByText("ZZ-200-TEST-B's BOM copied to a draft at Rev B (3 lines).")).toBeInTheDocument();
  });

  it('cuts the prefixed reason to the server limit when the bump reason already fills it', async () => {
    const { onSaved } = renderDialog();
    await loadAndFill();
    const longReason = 'R'.repeat(2000);
    fireEvent.change(within(mainDialog()).getByRole('textbox', { name: /^revision reason/i }), {
      target: { value: longReason },
    });
    fireEvent.click(submitButton());
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    const sent = mockApi.copyBomToCurrentRevision.mock.calls[0][1];
    // Over 2000 characters the server answers 422 and the copy would be lost to a warning toast.
    expect(sent.reason).toHaveLength(2000);
    expect(sent.reason.startsWith('Copied with revision change: RRR')).toBe(true);
    expect(mockApi.recordPartChangeFromBom.mock.calls[0][1].bump?.reason).toBe(longReason);
  });

  it('also copies after a 200 replay of the change (the same entry comes back)', async () => {
    mockApi.recordPartChangeFromBom.mockResolvedValue(
      makeEntry({
        label: 'CL-0090',
        component_part_id: 200,
        component_part_number: 'ZZ-200-TEST-B',
        component_revision: 'B',
        component_part_revision_id: 77,
      })
    );
    const { onSaved } = renderDialog();
    await loadAndFill();
    fireEvent.click(submitButton());
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(mockApi.copyBomToCurrentRevision).toHaveBeenCalledTimes(1);
  });

  it('is not called when the replayed entry carries no bump, whatever the form now says', async () => {
    // A retry after a lost response replays the EARLIER entry (same request key): it was saved
    // without a bump, so there is no new revision to copy to even though the form now asks for one.
    mockApi.recordPartChangeFromBom.mockResolvedValue(
      makeEntry({
        label: 'CL-0090',
        component_part_id: 200,
        component_part_number: 'ZZ-200-TEST-B',
        component_revision: 'A',
        component_part_revision_id: null,
      })
    );
    const { onSaved } = renderDialog();
    await loadAndFill();
    fireEvent.click(submitButton());
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(mockApi.copyBomToCurrentRevision).not.toHaveBeenCalled();
    expect(await screen.findByText('CL-0090 recorded')).toBeInTheDocument();
    expect(screen.queryByText(/now Rev/)).not.toBeInTheDocument();
  });

  it('copies to the label the SERVER saved when a replay carries another bump than the form', async () => {
    mockApi.recordPartChangeFromBom.mockResolvedValue(
      makeEntry({
        label: 'CL-0090',
        component_part_id: 200,
        component_part_number: 'ZZ-200-TEST-B',
        component_revision: 'c',
        component_part_revision_id: 78,
      })
    );
    const { onSaved } = renderDialog();
    await loadAndFill();
    fireEvent.click(submitButton());
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(mockApi.copyBomToCurrentRevision).toHaveBeenCalledWith(200, {
      reason: 'Copied with revision change: Gusset added',
      expected_revision: 'C',
      source_bom_id: null,
    });
  });

  it('is not called when the box is unticked', async () => {
    const { onSaved } = renderDialog();
    await loadAndFill();
    fireEvent.click(copyBox()!);
    fireEvent.click(submitButton());
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(mockApi.copyBomToCurrentRevision).not.toHaveBeenCalled();
  });

  it('is not called when there was no bump', async () => {
    const { onSaved } = renderDialog();
    await loadAndFill({ bump: false });
    fireEvent.click(submitButton());
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(mockApi.recordPartChangeFromBom.mock.calls[0][1].bump).toBeNull();
    expect(mockApi.copyBomToCurrentRevision).not.toHaveBeenCalled();
  });

  it('is not called when the change itself is refused', async () => {
    mockApi.recordPartChangeFromBom.mockRejectedValue(axiosError(409, 'ZZ-200-TEST-B is now at revision C.'));
    const { onSaved } = renderDialog();
    await loadAndFill();
    fireEvent.click(submitButton());
    expect(await screen.findByText('ZZ-200-TEST-B is now at revision C.')).toBeInTheDocument();
    expect(onSaved).not.toHaveBeenCalled();
    expect(mockApi.copyBomToCurrentRevision).not.toHaveBeenCalled();
  });

  it('a 409 whose copy already exists (re-read) is an INFO toast, and the change stays saved', async () => {
    mockApi.copyBomToCurrentRevision.mockRejectedValue(
      axiosError(409, 'The active BOM of ZZ-200-TEST-B is already Rev B; there is nothing to copy.')
    );
    mockApi.getPartBOMs.mockResolvedValue([bomAt(70, 'A'), bomAt(71, ' b ')]);
    const { onSaved } = renderDialog();
    await loadAndFill();
    fireEvent.click(submitButton());

    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(mockApi.getPartBOMs).toHaveBeenCalledWith(200);
    const info = await screen.findByText('ZZ-200-TEST-B already has a BOM at Rev B.');
    expect(info.closest('[role="status"]')).not.toBeNull();
    expect(screen.queryByText(/its BOM was not copied/)).not.toBeInTheDocument();
    expect(screen.getByText(/CL-0090 recorded/)).toBeInTheDocument();
  });

  it('a 409 with no BOM at the label is a WARNING naming the server detail, never an error', async () => {
    mockApi.copyBomToCurrentRevision.mockRejectedValue(
      axiosError(409, 'Part ZZ-200-TEST-B already has a BOM at revision B (a deleted one counts: restore it).')
    );
    mockApi.getPartBOMs.mockResolvedValue([bomAt(70, 'A')]);
    const { onSaved } = renderDialog();
    await loadAndFill();
    fireEvent.click(submitButton());

    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    const warning = await screen.findByText(
      'Change recorded and ZZ-200-TEST-B moved to Rev B, but its BOM was not copied: Part ZZ-200-TEST-B already ' +
        "has a BOM at revision B (a deleted one counts: restore it). Copy it from ZZ-200-TEST-B's BOM tab."
    );
    expect(warning.closest('[role="alert"]')).not.toBeNull();
    expect(screen.getByText(/CL-0090 recorded/)).toBeInTheDocument();
  });

  it('any other failure (403 / 503) is a WARNING without a re-read', async () => {
    mockApi.copyBomToCurrentRevision.mockRejectedValue(
      axiosError(503, 'The audit record for this BOM copy could not be saved; nothing was changed. Retry.')
    );
    const { onSaved } = renderDialog();
    await loadAndFill();
    fireEvent.click(submitButton());

    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(await screen.findByText(/its BOM was not copied: The audit record for this BOM copy/)).toBeInTheDocument();
    expect(mockApi.getPartBOMs).not.toHaveBeenCalled();
  });
});
