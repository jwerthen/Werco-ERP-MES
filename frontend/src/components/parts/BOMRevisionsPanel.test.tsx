/**
 * BOMRevisionsPanel + CustomerRevisionDialog — the PR 7b verbs on Part Detail → BOM.
 *
 * Both verbs are server-gated, so both are non-optimistic: nothing is handed to the page until the
 * server answers, and a refusal is shown verbatim. Fictitious data only (ZZ-100-TEST-A).
 */
import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { BOMRevisionsPanel } from './BOMRevisionsPanel';
import api from '../../services/api';
import { ToastProvider } from '../ui';
import type {
  BOM,
  BOMActivateResult,
  BOMItem,
  BOMRevisionCopyResult,
  CustomerRevisionResult,
} from '../../types/engineering';
import type { Part } from '../../types';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: {
    activateBOM: jest.fn(),
    createCustomerRevision: jest.fn(),
    copyBomToCurrentRevision: jest.fn(),
    getRevisionCarryPreview: jest.fn(),
  },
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

const PART = { id: 7, part_number: 'ZZ-100-TEST-A', revision: '0' };

const line = (id: number): BOMItem => ({ id, bom_id: 1, component_part_id: 200 + id }) as unknown as BOMItem;

const makeBom = (overrides: Partial<BOM> = {}): BOM => ({
  id: 1,
  part_id: 7,
  revision: '0',
  bom_type: 'standard',
  status: 'released',
  is_active: true,
  items: [line(1), line(2)],
  ...overrides,
});

const REV0 = makeBom();
const REV1_DRAFT = makeBom({ id: 2, revision: '1', status: 'draft', is_active: false, items: [line(3)] });
const REV1_RELEASED = { ...REV1_DRAFT, status: 'released' as const };

const axiosError = (status: number, detail: unknown) =>
  Object.assign(new Error(`Request failed with status code ${status}`), { response: { status, data: { detail } } });

function renderPanel(props: Partial<React.ComponentProps<typeof BOMRevisionsPanel>> = {}) {
  const onView = jest.fn();
  const onCustomerRevision = jest.fn();
  const onActivated = jest.fn();
  const onBomCopied = jest.fn();
  render(
    <ToastProvider>
      <BOMRevisionsPanel
        part={PART}
        boms={[REV0, REV1_RELEASED]}
        viewedBomId={1}
        onView={onView}
        canCopy
        canActivate
        onCustomerRevision={onCustomerRevision}
        onActivated={onActivated}
        onBomCopied={onBomCopied}
        {...props}
      />
    </ToastProvider>
  );
  return { onView, onCustomerRevision, onActivated, onBomCopied };
}

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.getRevisionCarryPreview.mockResolvedValue(NO_CARRY);
});

describe('BOMRevisionsPanel: the revision list', () => {
  it('lists every revision with status, the Active badge and its line count', () => {
    renderPanel({ boms: [REV1_DRAFT, REV0] });
    const active = screen.getByTestId('bom-revision-1');
    expect(active).toHaveTextContent('Rev 0');
    expect(active).toHaveTextContent('Active');
    expect(active).toHaveTextContent('2 lines');
    const draft = screen.getByTestId('bom-revision-2');
    expect(draft).toHaveTextContent('Inactive');
    expect(draft).toHaveTextContent('Edit and release it, then activate it.');
    // Active first, whatever order the server sent.
    const rows = within(screen.getByTestId('bom-revision-list')).getAllByRole('listitem');
    expect(rows[0]).toBe(active);
  });

  it('opens another revision through onView', () => {
    const { onView } = renderPanel();
    fireEvent.click(within(screen.getByTestId('bom-revision-2')).getByRole('button', { name: 'View' }));
    expect(onView).toHaveBeenCalledWith(2);
  });

  it('offers Activate only on a RELEASED, inactive revision, and only to Admin / Manager', () => {
    renderPanel({ boms: [REV0, REV1_DRAFT] });
    expect(screen.queryByRole('button', { name: 'Activate' })).not.toBeInTheDocument();
  });

  it('disables New customer revision while the part has no active BOM (the server would 409)', () => {
    renderPanel({ boms: [REV1_DRAFT] });
    expect(screen.getByRole('button', { name: 'New customer revision' })).toBeDisabled();
    expect(screen.getByText(/Needs an active BOM to copy/)).toBeInTheDocument();
  });

  it('hides Activate and New customer revision when the caller may not', () => {
    renderPanel({ canActivate: false, canCopy: false });
    expect(screen.queryByRole('button', { name: 'Activate' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'New customer revision' })).not.toBeInTheDocument();
  });

  it('renders a failed read as an error with Retry', () => {
    const onRetry = jest.fn();
    renderPanel({ boms: null, error: true, onRetry });
    fireEvent.click(screen.getByRole('button', { name: /retry/i }));
    expect(onRetry).toHaveBeenCalled();
  });
});

describe('BOMRevisionsPanel: Activate is server-gated', () => {
  it('confirms, says in-flight jobs keep their BOM, and hands over the SERVER row', async () => {
    const activated: BOMActivateResult = {
      bom_id: 2,
      part_id: 7,
      revision: '1',
      is_active: true,
      previous_bom_id: 1,
      previous_bom_revision: '0',
      backflush_armed_parts: ['ZZ-100-TEST-A'],
    };
    mockApi.activateBOM.mockResolvedValue(activated);
    const { onActivated } = renderPanel();

    fireEvent.click(within(screen.getByTestId('bom-revision-2')).getByRole('button', { name: 'Activate' }));
    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveTextContent('instead of Rev 0, which stays released but inactive');
    expect(dialog).toHaveTextContent("Work orders already created keep this part's BOM.");
    // PR 9, Q8: a parent assembly's open work orders do NOT pin this sub-assembly's BOM.
    expect(dialog).toHaveTextContent(
      "Parent assemblies' open work orders do not pin this part's BOM; they will use the newly active revision " +
        'for this sub-assembly.'
    );
    expect(dialog).not.toHaveTextContent('keep the BOM they were built from');
    expect(onActivated).not.toHaveBeenCalled();

    fireEvent.click(within(dialog).getByRole('button', { name: 'Activate' }));
    await waitFor(() => expect(onActivated).toHaveBeenCalledWith(activated));
    expect(mockApi.activateBOM).toHaveBeenCalledWith(2);
    expect(
      await screen.findByText('BOM Rev 1 is now the active BOM. Backflush re-checked for ZZ-100-TEST-A.')
    ).toBeInTheDocument();
  });

  it("says so before the click when the BOM is not at the part's recorded revision (a rollback)", async () => {
    renderPanel({
      part: { ...PART, revision: '1' },
      boms: [makeBom({ id: 2, revision: '1', is_active: true }), makeBom({ id: 1, revision: ' 0', is_active: false })],
      viewedBomId: 2,
    });
    fireEvent.click(within(screen.getByTestId('bom-revision-1')).getByRole('button', { name: 'Activate' }));
    expect(await screen.findByRole('dialog')).toHaveTextContent(
      'the part is at Rev 1, so it will build from a BOM at a different revision'
    );
  });

  it("adds no rollback note when the BOM is at the part's revision (compared trimmed, case-folded)", async () => {
    renderPanel({ part: { ...PART, revision: ' a ' }, boms: [REV0, { ...REV1_RELEASED, revision: 'A' }] });
    fireEvent.click(within(screen.getByTestId('bom-revision-2')).getByRole('button', { name: 'Activate' }));
    expect(await screen.findByRole('dialog')).not.toHaveTextContent('different revision');
  });

  it('shows a refusal verbatim and changes nothing', async () => {
    mockApi.activateBOM.mockRejectedValue(axiosError(409, 'Another activation of this part won. Reload.'));
    const { onActivated } = renderPanel();

    fireEvent.click(within(screen.getByTestId('bom-revision-2')).getByRole('button', { name: 'Activate' }));
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Activate' }));

    expect(await screen.findByText('Another activation of this part won. Reload.')).toBeInTheDocument();
    expect(onActivated).not.toHaveBeenCalled();
  });
});

describe('CustomerRevisionDialog: New customer revision', () => {
  const open = () => fireEvent.click(screen.getByRole('button', { name: 'New customer revision' }));
  const fill = (revision: string, reason: string) => {
    fireEvent.change(screen.getByRole('textbox', { name: /^new revision/i }), { target: { value: revision } });
    fireEvent.change(screen.getByRole('textbox', { name: /^reason/i }), { target: { value: reason } });
  };
  const submit = () => fireEvent.click(screen.getByRole('button', { name: 'Record customer revision' }));

  it('says what the copy does before the click', async () => {
    renderPanel();
    open();
    const effects = await screen.findByTestId('customer-revision-effects');
    expect(effects).toHaveTextContent('copies the active BOM (Rev 0, 2 lines) into a draft BOM');
    expect(effects).toHaveTextContent('Changes for one unit only do not carry forward.');
  });

  it('sends {new_revision, reason} trimmed and hands the SERVER result over', async () => {
    const result: CustomerRevisionResult = {
      part: { id: 7, part_number: 'ZZ-100-TEST-A', revision: '1' } as Part,
      part_id: 7,
      part_number: 'ZZ-100-TEST-A',
      previous_revision: '0',
      revision: '1',
      part_revision_id: 31,
      source_bom_id: 1,
      source_bom_revision: '0',
      new_bom_id: 2,
      copied_line_count: 2,
      carried_forward_entry_ids: [11, 12, 13],
    };
    mockApi.createCustomerRevision.mockResolvedValue(result);
    const { onCustomerRevision } = renderPanel({ boms: [REV0] });
    open();
    fill(' 1 ', '  Customer drawing change notice  ');
    submit();

    await waitFor(() => expect(onCustomerRevision).toHaveBeenCalledWith(result));
    expect(mockApi.createCustomerRevision).toHaveBeenCalledWith(7, {
      new_revision: '1',
      reason: 'Customer drawing change notice',
    });
    // PR 11: the server carried changes, so the outcome is a WARNING (amber, role=alert), not success.
    const toast = await screen.findByText(
      'ZZ-100-TEST-A is now Rev 1. A draft BOM at Rev 1 was copied with 2 lines. 3 open changes need ' +
        're-confirmation: answer them under Re-confirm changes on the Change Log tab.'
    );
    expect(toast.closest('[role="alert"]')).toHaveClass('bg-amber-600');
  });

  it('PR 11: a success toast, not a warning, when the server carried nothing', async () => {
    mockApi.createCustomerRevision.mockResolvedValue({
      part: { id: 7, part_number: 'ZZ-100-TEST-A', revision: '1' } as Part,
      part_id: 7,
      part_number: 'ZZ-100-TEST-A',
      previous_revision: '0',
      revision: '1',
      part_revision_id: 31,
      source_bom_id: 1,
      source_bom_revision: '0',
      new_bom_id: 2,
      copied_line_count: 1,
      carried_forward_entry_ids: [],
    });
    renderPanel({ boms: [REV0] });
    open();
    fill('1', 'Drawing change');
    submit();
    const toast = await screen.findByText('ZZ-100-TEST-A is now Rev 1. A draft BOM at Rev 1 was copied with 1 line.');
    expect(toast.closest('[role="status"]')).toHaveClass('bg-green-600');
  });

  it('PR 11: shows the preview count before the click, and no longer names the old revision', async () => {
    mockApi.getRevisionCarryPreview.mockResolvedValue({
      part_id: 7,
      part_number: 'ZZ-100-TEST-A',
      revision: '0',
      entry_ids: [11, 12],
      count: 2,
      labels: ['CL-0011', 'CL-0012'],
      token_would_be_refused: false,
    });
    renderPanel();
    open();
    fill('1', 'Drawing change');
    const line = await screen.findByTestId('revision-carry-disclosure');
    expect(mockApi.getRevisionCarryPreview).toHaveBeenCalledWith(7);
    expect(line).toHaveTextContent(
      '2 open engineering changes for all units on ZZ-100-TEST-A (CL-0011, CL-0012) will move to ' +
        '\u201cneeds re-confirmation\u201d at Rev 1.'
    );
    expect(line).toHaveTextContent(
      'keep a \u201cchanged — verify (old-revision job)\u201d badge until the change is verified on one of them'
    );
    expect(line).toHaveTextContent('answering Still needed puts the badge back on every running job');
    expect(screen.getByTestId('customer-revision-effects')).not.toHaveTextContent('at Rev 0');
  });

  it('PR 11: a failed preview never blocks the revision and still says what open changes will do', async () => {
    mockApi.getRevisionCarryPreview.mockRejectedValue(axiosError(500, 'boom'));
    renderPanel();
    open();
    fill('1', 'Drawing change');
    expect(await screen.findByTestId('revision-carry-disclosure')).toHaveTextContent('could not be checked');
    expect(screen.getByRole('button', { name: 'Record customer revision' })).toBeEnabled();
  });

  it('keeps the dialog and the typed values on a refusal', async () => {
    mockApi.createCustomerRevision.mockRejectedValue(axiosError(409, 'A BOM at revision 1 already exists.'));
    const { onCustomerRevision } = renderPanel();
    open();
    fill('1', 'Drawing change');
    submit();

    expect(await screen.findByText('A BOM at revision 1 already exists.')).toBeInTheDocument();
    expect(onCustomerRevision).not.toHaveBeenCalled();
    expect(screen.getByRole('textbox', { name: /^new revision/i })).toHaveValue('1');
  });

  it('will not submit without a reason', () => {
    renderPanel();
    open();
    fill('1', '   ');
    expect(screen.getByRole('button', { name: 'Record customer revision' })).toBeDisabled();
  });
});

describe("BOMRevisionsPanel: Copy BOM to the part's revision (PR 9)", () => {
  // The part was bumped to Rev 1 (any door); its only BOM is still Rev 0.
  const BUMPED = { ...PART, revision: '1' };
  const prompt = () => screen.queryByTestId('bom-revision-copy-prompt');
  const copyButton = () => screen.queryByRole('button', { name: 'Copy BOM Rev 0 to Rev 1' });

  it('prompts, naming both labels, when the part has an active BOM and no live BOM at its revision', () => {
    renderPanel({ part: BUMPED, boms: [REV0] });
    expect(prompt()).toHaveTextContent('Part is at Rev 1, but its BOM is Rev 0.');
    expect(copyButton()).toBeInTheDocument();
  });

  it('names a backwards-looking legacy copy as it is (BOM Rev B, part Rev A)', () => {
    renderPanel({ part: { ...PART, revision: ' a ' }, boms: [makeBom({ revision: 'B' })] });
    expect(prompt()).toHaveTextContent('Part is at Rev A, but its BOM is Rev B.');
    expect(screen.getByRole('button', { name: 'Copy BOM Rev B to Rev A' })).toBeInTheDocument();
  });

  it.each([
    ['a released one', makeBom({ id: 2, revision: '1', status: 'released', is_active: false })],
    ['a draft one', makeBom({ id: 2, revision: '1', status: 'draft', is_active: false })],
    ['one spelled with padding', makeBom({ id: 2, revision: ' 1 ', status: 'draft', is_active: false })],
  ])('is hidden when a live BOM at the part revision exists (%s)', (_label, atRevision) => {
    renderPanel({ part: BUMPED, boms: [REV0, atRevision] });
    expect(prompt()).not.toBeInTheDocument();
  });

  it('matches the BOM label case-folded (part rev b, BOM Rev B)', () => {
    renderPanel({
      part: { ...PART, revision: 'b' },
      boms: [REV0, makeBom({ id: 2, revision: 'B', is_active: false })],
    });
    expect(prompt()).not.toBeInTheDocument();
  });

  it('is hidden when the part has no active BOM', () => {
    renderPanel({ part: BUMPED, boms: [makeBom({ is_active: false, status: 'draft' })] });
    expect(prompt()).not.toBeInTheDocument();
  });

  it('is hidden while the list is loading or failed to load', () => {
    renderPanel({ part: BUMPED, boms: null, error: true });
    expect(prompt()).not.toBeInTheDocument();
  });

  it.each(['', '   ', 'REV-C1', 'ABCDEF'])(
    'shows the rule as text, with no button, for an invalid recorded revision %p',
    revision => {
      renderPanel({ part: { ...PART, revision }, boms: [REV0] });
      expect(prompt()).toHaveTextContent('is not a valid revision label (1-5 letters or digits)');
      expect(prompt()).toHaveTextContent('Move this part to a valid revision with New revision first.');
      expect(within(prompt()!).queryByRole('button')).not.toBeInTheDocument();
    }
  );

  it('shows the notice to everyone but the button only to a user who may copy', () => {
    renderPanel({ part: BUMPED, boms: [REV0], canCopy: false });
    expect(prompt()).toHaveTextContent('Part is at Rev 1, but its BOM is Rev 0.');
    expect(copyButton()).not.toBeInTheDocument();
  });

  it('says what the copy does before the click', async () => {
    renderPanel({ part: BUMPED, boms: [REV0] });
    fireEvent.click(copyButton()!);
    const dialog = await screen.findByRole('dialog', { name: 'Copy BOM Rev 0 to Rev 1' });
    const effects = within(dialog).getByTestId('bom-revision-copy-effects');
    expect(effects).toHaveTextContent('Copies 2 lines from Rev 0 into a new draft BOM at Rev 1.');
    expect(effects).toHaveTextContent('Rev 0 stays active. Work orders are not changed.');
    expect(effects).toHaveTextContent('Release and activate Rev 1 when it is ready.');
    expect(within(dialog).getByRole('button', { name: 'Copy BOM' })).toBeDisabled();
    // The reason cannot outgrow the server's limit (a longer one would be a 422).
    expect(within(dialog).getByRole('textbox', { name: /^reason/i })).toHaveAttribute('maxLength', '2000');
  });

  it('posts {reason, expected_revision, source_bom_id}, is pending meanwhile, and hands over the SERVER result', async () => {
    const result: BOMRevisionCopyResult = {
      part_id: 7,
      part_number: 'ZZ-100-TEST-A',
      revision: '1',
      source_bom_id: 1,
      source_bom_revision: '0',
      new_bom_id: 2,
      copied_line_count: 2,
      status: 'draft',
      is_active: false,
    };
    let resolve: (value: BOMRevisionCopyResult) => void = () => undefined;
    mockApi.copyBomToCurrentRevision.mockImplementation(
      () => new Promise<BOMRevisionCopyResult>(done => (resolve = done))
    );
    const { onBomCopied } = renderPanel({ part: BUMPED, boms: [REV0] });
    fireEvent.click(copyButton()!);
    const dialog = await screen.findByRole('dialog');
    fireEvent.change(within(dialog).getByRole('textbox', { name: /^reason/i }), {
      target: { value: '  Drawing change notice  ' },
    });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Copy BOM' }));

    expect(mockApi.copyBomToCurrentRevision).toHaveBeenCalledWith(7, {
      reason: 'Drawing change notice',
      expected_revision: '1',
      source_bom_id: 1,
    });
    // Non-optimistic: nothing is handed over, and Cancel is locked, while the server decides.
    await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Cancel' })).toBeDisabled());
    expect(onBomCopied).not.toHaveBeenCalled();

    resolve(result);
    await waitFor(() => expect(onBomCopied).toHaveBeenCalledWith(result));
    expect(
      await screen.findByText('Draft BOM Rev 1 created for ZZ-100-TEST-A with 2 lines. Rev 0 stays active.')
    ).toBeInTheDocument();
  });

  it("shows the server's 409 verbatim (a deleted BOM at the label) and keeps the dialog", async () => {
    mockApi.copyBomToCurrentRevision.mockRejectedValue(
      axiosError(409, 'Part ZZ-100-TEST-A already has a BOM at revision 1 (a deleted one counts: restore it).')
    );
    const { onBomCopied } = renderPanel({ part: BUMPED, boms: [REV0] });
    fireEvent.click(copyButton()!);
    const dialog = await screen.findByRole('dialog');
    fireEvent.change(within(dialog).getByRole('textbox', { name: /^reason/i }), {
      target: { value: 'Drawing change' },
    });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Copy BOM' }));

    expect(
      await screen.findByText('Part ZZ-100-TEST-A already has a BOM at revision 1 (a deleted one counts: restore it).')
    ).toBeInTheDocument();
    expect(onBomCopied).not.toHaveBeenCalled();
    expect(screen.getByRole('dialog', { name: 'Copy BOM Rev 0 to Rev 1' })).toBeInTheDocument();
    expect(within(dialog).getByRole('textbox', { name: /^reason/i })).toHaveValue('Drawing change');
  });
});
