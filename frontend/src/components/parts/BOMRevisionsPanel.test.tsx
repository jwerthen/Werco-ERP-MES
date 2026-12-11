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
import type { BOM, BOMActivateResult, BOMItem, CustomerRevisionResult } from '../../types/engineering';
import type { Part } from '../../types';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: { activateBOM: jest.fn(), createCustomerRevision: jest.fn() },
}));

const mockApi = api as jest.Mocked<typeof api>;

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
        {...props}
      />
    </ToastProvider>
  );
  return { onView, onCustomerRevision, onActivated };
}

beforeEach(() => jest.clearAllMocks());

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
    expect(dialog).toHaveTextContent('Work orders already created keep the BOM they were built from.');
    expect(onActivated).not.toHaveBeenCalled();

    fireEvent.click(within(dialog).getByRole('button', { name: 'Activate' }));
    await waitFor(() => expect(onActivated).toHaveBeenCalledWith(activated));
    expect(mockApi.activateBOM).toHaveBeenCalledWith(2);
    expect(
      await screen.findByText('BOM Rev 1 is now the active BOM. Backflush re-checked for ZZ-100-TEST-A.')
    ).toBeInTheDocument();
  });

  it('says so before the click when the BOM is not at the part\'s recorded revision (a rollback)', async () => {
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

  it('adds no rollback note when the BOM is at the part\'s revision (compared trimmed, case-folded)', async () => {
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
    expect(
      await screen.findByText(
        'ZZ-100-TEST-A is now Rev 1. A draft BOM at Rev 1 was copied with 2 lines. 3 changes need re-confirmation.'
      )
    ).toBeInTheDocument();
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
