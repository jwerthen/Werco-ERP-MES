/**
 * PartRevisionDialog — the UI for POST /parts/{id}/revision (Unit Change Log PR 1).
 *
 * Non-optimistic: the JSON body is {new_revision, reason}; a refusal shows the server's
 * detail as an error toast and keeps the dialog (and typed values) up; success hands the
 * SERVER's part to the caller. The history list reads GET /parts/{id}/revisions.
 */
import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { PartRevisionDialog } from './PartRevisionDialog';
import api from '../../services/api';
import { ToastProvider } from '../ui';
import { Part } from '../../types';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: { bumpPartRevision: jest.fn(), getPartRevisions: jest.fn(), getRevisionCarryPreview: jest.fn() },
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

const part: Part = {
  id: 9,
  version: 2,
  part_number: 'UNIT-100-A',
  revision: 'B',
  name: 'Frame',
  part_type: 'assembly',
  unit_of_measure: 'EA',
  standard_cost: 0,
  is_critical: false,
  requires_inspection: true,
  backflush_components: false,
  is_active: true,
  status: 'active',
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
};

const renderDialog = (onRevised = jest.fn(), onClose = jest.fn()) => {
  render(
    <ToastProvider>
      <PartRevisionDialog open part={part} onClose={onClose} onRevised={onRevised} />
    </ToastProvider>
  );
  return { onRevised, onClose };
};

const fill = (revision: string, reason: string) => {
  fireEvent.change(screen.getByRole('textbox', { name: /^new revision/i }), { target: { value: revision } });
  fireEvent.change(screen.getByRole('textbox', { name: /^reason/i }), { target: { value: reason } });
};
const submit = () => fireEvent.click(screen.getByRole('button', { name: /record revision/i }));

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.getRevisionCarryPreview.mockResolvedValue(NO_CARRY);
  mockApi.getPartRevisions.mockResolvedValue([
    {
      id: 2,
      part_id: 9,
      revision: 'B',
      previous_revision: 'A',
      reason: 'Customer ECN 12',
      effective_at: '2026-06-01T15:00:00Z',
      created_by_name: 'Pat Planner',
    },
    {
      id: 1,
      part_id: 9,
      revision: 'A',
      previous_revision: null,
      reason: 'baseline (pre-history)',
      effective_at: '2026-05-01T15:00:00Z',
    },
  ]);
});

describe('PartRevisionDialog', () => {
  it('lists the revision history newest first', async () => {
    renderDialog();
    expect(await screen.findByText('Customer ECN 12')).toBeInTheDocument();
    expect(screen.getByText('baseline (pre-history)')).toBeInTheDocument();
    expect(screen.getByText('by Pat Planner')).toBeInTheDocument();
    expect(mockApi.getPartRevisions).toHaveBeenCalledWith(9);
  });

  it('requires both a revision and a reason before it can submit', async () => {
    renderDialog();
    await screen.findByText('Customer ECN 12');
    const button = screen.getByRole('button', { name: /record revision/i });
    expect(button).toBeDisabled();
    fill('C', '   ');
    expect(button).toBeDisabled();
    fill('C', 'Drawing change');
    expect(button).not.toBeDisabled();
  });

  it('posts {new_revision, reason} and hands back the server part', async () => {
    mockApi.bumpPartRevision.mockResolvedValue({ ...part, revision: 'C', version: 3 });
    const { onRevised } = renderDialog();
    fill(' C ', ' Customer ECN 14 ');
    submit();
    await waitFor(() => expect(onRevised).toHaveBeenCalledWith(expect.objectContaining({ revision: 'C', version: 3 })));
    expect(mockApi.bumpPartRevision).toHaveBeenCalledWith(9, { new_revision: 'C', reason: 'Customer ECN 14' });
  });

  it('shows the server detail on a 409 and stays open with the typed values', async () => {
    mockApi.bumpPartRevision.mockRejectedValue({
      response: { status: 409, data: { detail: 'Revision A is already in this part history' } },
    });
    const { onRevised, onClose } = renderDialog();
    fill('A', 'Back to A');
    submit();
    expect(await screen.findByText('Revision A is already in this part history')).toBeInTheDocument();
    expect(onRevised).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
    expect((screen.getByRole('textbox', { name: /^new revision/i }) as HTMLInputElement).value).toBe('A');
  });

  it('PR 11: re-reads the carry preview after a refused save', async () => {
    mockApi.bumpPartRevision.mockRejectedValue({
      response: { status: 409, data: { detail: 'Changed by another request' } },
    });
    renderDialog();
    await waitFor(() => expect(mockApi.getRevisionCarryPreview).toHaveBeenCalledTimes(1));
    fill('C', 'Rev C');
    submit();
    expect(await screen.findByText('Changed by another request')).toBeInTheDocument();
    await waitFor(() => expect(mockApi.getRevisionCarryPreview).toHaveBeenCalledTimes(2));
  });

  it('PR 11: shows no carry line when the preview says nothing would move', async () => {
    renderDialog();
    await screen.findByText('Customer ECN 12');
    await waitFor(() => expect(mockApi.getRevisionCarryPreview).toHaveBeenCalledWith(9));
    await waitFor(() => expect(screen.queryByTestId('revision-carry-loading')).not.toBeInTheDocument());
    expect(screen.queryByTestId('revision-carry-disclosure')).not.toBeInTheDocument();
  });

  it('PR 11 + 13: discloses the preview count and the old-revision badge before the click', async () => {
    mockApi.getRevisionCarryPreview.mockResolvedValue({
      part_id: 9,
      part_number: 'UNIT-100-A',
      revision: 'B',
      entry_ids: [41],
      count: 1,
      labels: ['CL-0041'],
      token_would_be_refused: false,
    });
    renderDialog();
    fill('c', 'Drawing change');
    const line = await screen.findByTestId('revision-carry-disclosure');
    expect(line).toHaveTextContent(
      '1 open engineering change for all units on UNIT-100-A (CL-0041) will move to \u201cneeds re-confirmation\u201d at Rev C.'
    );
    expect(line).toHaveTextContent(
      'Work orders already running on the old revision keep a \u201cchanged — verify (old-revision job)\u201d badge until the ' +
        'change is verified on one of them; answering Still needed puts the badge back on every running job.'
    );
    expect(line).not.toHaveTextContent('lose their');
    expect(mockApi.bumpPartRevision).not.toHaveBeenCalled();
  });

  it('PR 11: lists at most five labels, then a count of the rest', async () => {
    const ids = [1, 2, 3, 4, 5, 6, 7];
    mockApi.getRevisionCarryPreview.mockResolvedValue({
      part_id: 9,
      part_number: 'UNIT-100-A',
      revision: 'B',
      entry_ids: ids,
      count: 7,
      labels: ids.map(id => `CL-000${id}`),
      token_would_be_refused: false,
    });
    renderDialog();
    expect(await screen.findByTestId('revision-carry-disclosure')).toHaveTextContent(
      '7 open engineering changes for all units on UNIT-100-A (CL-0001, CL-0002, CL-0003, CL-0004, CL-0005 and 2 more)'
    );
  });

  it('PR 11: a WARNING toast when the server reports carried changes', async () => {
    mockApi.bumpPartRevision.mockResolvedValue({
      ...part,
      revision: 'C',
      version: 3,
      carried_forward_entry_ids: [41, 42],
    });
    const { onRevised } = renderDialog();
    fill('C', 'Drawing change');
    submit();
    const toast = await screen.findByText(
      'UNIT-100-A is now Rev C. 2 open changes need re-confirmation: answer them under Re-confirm changes on the Change Log tab.'
    );
    expect(toast.closest('[role="alert"]')).toHaveClass('bg-amber-600');
    expect(onRevised).toHaveBeenCalled();
  });

  it('PR 11: a success toast when the server carried nothing (or an older API omits the key)', async () => {
    mockApi.bumpPartRevision.mockResolvedValue({ ...part, revision: 'C', version: 3, carried_forward_entry_ids: [] });
    renderDialog();
    fill('C', 'Drawing change');
    submit();
    const toast = await screen.findByText('UNIT-100-A is now Rev C');
    expect(toast.closest('[role="status"]')).toHaveClass('bg-green-600');
  });

  it('degrades to a notice when the history read fails', async () => {
    mockApi.getPartRevisions.mockRejectedValue(new Error('404'));
    renderDialog();
    expect(await screen.findByText(/revision history could not be loaded/i)).toBeInTheDocument();
  });
});
