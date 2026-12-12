/**
 * ReconfirmChecklist (Unit Change Log PR 7b) — Still needed / Obsolete on the changes a revision
 * change carried forward (any of the three bump doors since PR 11). Each decision is its own server-gated call with a reason and
 * the entry's version; nothing leaves the list until the server answers. Fictitious data only.
 */
import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { ReconfirmChecklist } from './ReconfirmChecklist';
import api from '../../../services/api';
import { ToastProvider } from '../../ui';
import type { User } from '../../../types';
import type { PartChangeEntry, PartChangeListResponse } from '../../../types/partChange';

jest.mock('../../../services/api', () => ({
  __esModule: true,
  default: { getPartChangeLog: jest.fn(), reconfirmPartChangeEntry: jest.fn() },
}));

const mockApi = api as jest.Mocked<typeof api>;

const PART = { id: 7, part_number: 'ZZ-100-TEST-A', revision: '1' };

const entry = (id: number, overrides: Partial<PartChangeEntry> = {}): PartChangeEntry => ({
  id,
  label: `CL-${String(id).padStart(4, '0')}`,
  part_id: 7,
  part_revision: '0',
  kind: 'engineering_change',
  status: 'needs_reconfirmation',
  title: `Change ${id}`,
  description: `Use ZZ-201-TEST-C at find ${id}`,
  find_number: String(id),
  scope: 'all_units',
  occurred_on: '2026-12-01',
  source: 'app',
  created_at: '2026-12-01T12:00:00Z',
  updated_at: '2026-12-01T12:00:00Z',
  version: 3,
  ...overrides,
});

const list = (items: PartChangeEntry[]): PartChangeListResponse => ({
  items,
  total: items.length,
  status_counts: { needs_reconfirmation: items.length },
});

const ENGINEER = { id: 5, role: 'operator', engineering_authorized: true, is_active: true } as unknown as User;
const VIEWER = { id: 6, role: 'supervisor', is_active: true } as unknown as User;

const axiosError = (status: number, detail: unknown) =>
  Object.assign(new Error(`Request failed with status code ${status}`), { response: { status, data: { detail } } });

function renderChecklist(user: User = ENGINEER, count = 2) {
  const onChanged = jest.fn();
  const onOpenEntry = jest.fn();
  render(
    <ToastProvider>
      <ReconfirmChecklist part={PART} count={count} user={user} onChanged={onChanged} onOpenEntry={onOpenEntry} />
    </ToastProvider>
  );
  return { onChanged, onOpenEntry };
}

const openReview = async (count: number) => {
  fireEvent.click(await screen.findByRole('button', { name: `Review (${count})` }));
  return screen.findByTestId('reconfirm-list');
};

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.getPartChangeLog.mockResolvedValue(list([entry(11), entry(12)]));
});

describe('ReconfirmChecklist: the banner', () => {
  it('shows the part-wide count and reads nothing until opened', async () => {
    renderChecklist();
    expect(screen.getByTestId('reconfirm-banner')).toHaveTextContent(
      '2 changes from an earlier revision need re-confirmation for Rev 1.'
    );
    // PR 11: every bump door carries, so the banner names no single door.
    expect(screen.getByTestId('reconfirm-banner')).not.toHaveTextContent(/customer/i);
    expect(mockApi.getPartChangeLog).not.toHaveBeenCalled();
  });

  it('reads needs_reconfirmation across EVERY revision when opened', async () => {
    renderChecklist();
    await openReview(2);
    // No revision filter: the entries sit at the old revision.
    expect(mockApi.getPartChangeLog).toHaveBeenCalledWith(7, { status: ['needs_reconfirmation'], limit: 200 });
  });

  it('renders nothing when nothing waits', () => {
    renderChecklist(ENGINEER, 0);
    expect(screen.queryByTestId('reconfirm-banner')).not.toBeInTheDocument();
  });

  it('shows a failed read with Retry inside the checklist', async () => {
    mockApi.getPartChangeLog.mockRejectedValueOnce(new Error('boom'));
    renderChecklist();
    fireEvent.click(screen.getByRole('button', { name: 'Review (2)' }));
    fireEvent.click(await screen.findByRole('button', { name: /retry/i }));
    expect(await screen.findByTestId('reconfirm-list')).toBeInTheDocument();
  });
});

describe('ReconfirmChecklist: decisions are server-gated', () => {
  it('Still needed sends the reason, decision and expected version, then re-reads', async () => {
    mockApi.reconfirmPartChangeEntry.mockResolvedValue({ ...entry(11), status: 'superseded', events: [] });
    const { onChanged } = renderChecklist();
    const rows = await openReview(2);

    fireEvent.click(within(within(rows).getByTestId('reconfirm-row-11')).getByRole('button', { name: 'Still needed' }));
    const reasonDialog = await screen.findByRole('dialog', { name: /Still needed: CL-0011/ });
    expect(reasonDialog).toHaveTextContent('Records this change again at Rev 1, linked to the original.');

    mockApi.getPartChangeLog.mockResolvedValue(list([entry(12)]));
    fireEvent.change(within(reasonDialog).getByRole('textbox', { name: /reason/i }), {
      target: { value: '  Still applies to the new drawing  ' },
    });
    fireEvent.click(within(reasonDialog).getByRole('button', { name: 'Still needed' }));

    await waitFor(() =>
      expect(mockApi.reconfirmPartChangeEntry).toHaveBeenCalledWith(11, {
        expected_version: 3,
        decision: 'still_needed',
        reason: 'Still applies to the new drawing',
      })
    );
    expect(await screen.findByText('CL-0011 carried to Rev 1.')).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByTestId('reconfirm-row-11')).not.toBeInTheDocument());
    expect(onChanged).toHaveBeenCalled();
  });

  it('Obsolete keeps the reason dialog open on a refusal and the row stays', async () => {
    mockApi.reconfirmPartChangeEntry.mockRejectedValue(axiosError(409, 'The entry changed since you opened it.'));
    const { onChanged } = renderChecklist();
    const rows = await openReview(2);

    fireEvent.click(within(within(rows).getByTestId('reconfirm-row-12')).getByRole('button', { name: 'Obsolete' }));
    const reasonDialog = await screen.findByRole('dialog', { name: /Obsolete: CL-0012/ });
    fireEvent.change(within(reasonDialog).getByRole('textbox', { name: /reason/i }), {
      target: { value: 'Rev 1 drawing already shows it' },
    });
    fireEvent.click(within(reasonDialog).getByRole('button', { name: 'Obsolete' }));

    expect(await screen.findByText('The entry changed since you opened it.')).toBeInTheDocument();
    expect(mockApi.reconfirmPartChangeEntry).toHaveBeenCalledWith(12, {
      expected_version: 3,
      decision: 'obsolete',
      reason: 'Rev 1 drawing already shows it',
    });
    expect(screen.getByRole('dialog', { name: /Obsolete: CL-0012/ })).toBeInTheDocument();
    expect(screen.getByTestId('reconfirm-row-12')).toBeInTheDocument();
    expect(onChanged).not.toHaveBeenCalled();
  });

  it('is read-only for anyone without the engineering gate', async () => {
    renderChecklist(VIEWER);
    const rows = await openReview(2);
    expect(within(rows).queryByRole('button', { name: 'Still needed' })).not.toBeInTheDocument();
    expect(within(rows).queryByRole('button', { name: 'Obsolete' })).not.toBeInTheDocument();
    expect(screen.getByText(/Only engineering can answer them/)).toBeInTheDocument();
  });

  it('opens an entry by id from its label', async () => {
    const { onOpenEntry } = renderChecklist();
    const rows = await openReview(2);
    fireEvent.click(within(rows).getByRole('button', { name: 'CL-0011' }));
    expect(onOpenEntry).toHaveBeenCalledWith(11);
  });
});

describe('ReconfirmChecklist: PR 13 old-revision disclosures (owner Q5/Q6, option C)', () => {
  it('each row says how many old-revision jobs the change was verified on since the bump', async () => {
    mockApi.getPartChangeLog.mockResolvedValue(
      list([entry(11, { old_revision_verifications: 1 }), entry(12, { old_revision_verifications: 0 }), entry(13)])
    );
    renderChecklist(ENGINEER, 3);
    await openReview(3);
    expect(screen.getByTestId('reconfirm-old-jobs-11')).toHaveTextContent(
      'Verified on 1 rev 0 job since the revision change.'
    );
    expect(screen.getByTestId('reconfirm-old-jobs-12')).toHaveTextContent(
      'Not yet verified on a rev 0 job since the revision change.'
    );
    // An older API sends no count: the line is left out, never guessed.
    expect(screen.queryByTestId('reconfirm-old-jobs-13')).not.toBeInTheDocument();
  });

  it('Still needed discloses that the badge comes back on every running job', async () => {
    mockApi.getPartChangeLog.mockResolvedValue(list([entry(11, { old_revision_verifications: 2 }), entry(12)]));
    renderChecklist();
    const rows = await openReview(2);
    fireEvent.click(within(within(rows).getByTestId('reconfirm-row-11')).getByRole('button', { name: 'Still needed' }));
    const reasonDialog = await screen.findByRole('dialog', { name: /Still needed: CL-0011/ });
    expect(reasonDialog).toHaveTextContent('Verified on 2 rev 0 jobs since the revision change.');
    expect(reasonDialog).toHaveTextContent(
      'Answering still needed puts a “changed — verify” badge back on every running job of this part.'
    );
  });

  it('Obsolete discloses that the badge comes off old-revision jobs', async () => {
    renderChecklist();
    const rows = await openReview(2);
    fireEvent.click(within(within(rows).getByTestId('reconfirm-row-12')).getByRole('button', { name: 'Obsolete' }));
    const reasonDialog = await screen.findByRole('dialog', { name: /Obsolete: CL-0012/ });
    expect(reasonDialog).toHaveTextContent('Withdraws this change; it no longer applies at the new revision.');
    expect(reasonDialog).toHaveTextContent(
      'Obsolete also removes the “changed — verify” badge from any rev 0 job still running.'
    );
  });
});
