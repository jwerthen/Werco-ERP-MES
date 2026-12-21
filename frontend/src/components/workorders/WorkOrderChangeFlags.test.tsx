/**
 * Unit Change Log PR 5b — the work-order page "Changed — verify" panel and "Verify on this WO".
 *
 * The verify reuses the 4a dialog with THIS work order pre-chosen. Non-optimistic: the server
 * decides (role, author/editor, work order qualifying, badge-only sign-in) and its refusal text is
 * shown verbatim with the dialog kept open. Fictitious data only.
 */
import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import api from '../../services/api';
import { ToastProvider } from '../ui';
import { WorkOrderChangeFlags, mergeChangeFlags } from './WorkOrderChangeFlags';
import { makeEntry, makeUser } from '../../test-utils/partChangeFixtures';
import type { User } from '../../types';
import type { FloorChangeFlag } from '../../types/partChange';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: {
    getWorkOrders: jest.fn(),
    getPartChangeEntry: jest.fn(),
    verifyPartChangeEntry: jest.fn(),
  },
}));

const mockApi = api as jest.Mocked<typeof api>;

const FLAG: FloorChangeFlag = { entry_id: 11, label: 'CL-0011', title: 'Widen slot on item 7-1', find_number: '7-1' };

const WORK_ORDER = {
  id: 31,
  work_order_number: 'WO-ZZ-0031',
  unit_number: 'TU-1001-A',
  part_id: 7,
  status: 'in_progress',
  engineering_changes: [FLAG],
};

const renderFlags = (user: User, workOrder: Parameters<typeof WorkOrderChangeFlags>[0]['workOrder'] = WORK_ORDER) => {
  const onChanged = jest.fn();
  render(
    <MemoryRouter>
      <ToastProvider>
        <WorkOrderChangeFlags workOrder={workOrder} user={user} onChanged={onChanged} />
      </ToastProvider>
    </MemoryRouter>
  );
  return { onChanged };
};

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.getWorkOrders.mockResolvedValue([]);
  // Author 5 recorded it; the verifier below is user 9.
  mockApi.getPartChangeEntry.mockResolvedValue(makeEntry());
});

describe('WorkOrderChangeFlags', () => {
  it('renders nothing for a work order with no unverified change', () => {
    const { container } = render(
      <MemoryRouter>
        <WorkOrderChangeFlags
          workOrder={{ ...WORK_ORDER, engineering_changes: [] }}
          user={makeUser()}
          onChanged={jest.fn()}
        />
      </MemoryRouter>
    );
    expect(container).toBeEmptyDOMElement();
  });

  it('shows label + title and links the entry on its own part (the assembly for a component change)', () => {
    renderFlags(makeUser({ role: 'operator' }), {
      ...WORK_ORDER,
      engineering_changes: [FLAG, { entry_id: 12, part_id: 40, label: 'CL-0012', title: 'Nest re-cut' }],
    });
    const panel = screen.getByTestId('wo-change-flags');
    expect(panel).toHaveTextContent('2 unverified changes on this unit');
    expect(screen.getByRole('link', { name: 'CL-0011' })).toHaveAttribute('href', '/parts/7?tab=changes&entry=11');
    expect(screen.getByRole('link', { name: 'CL-0012' })).toHaveAttribute('href', '/parts/40?tab=changes&entry=12');
    expect(panel).toHaveTextContent('Widen slot on item 7-1');
    expect(panel).toHaveTextContent('Item 7-1');
  });

  it("links a part-less laser job's flag through the entry's own part", () => {
    renderFlags(makeUser({ role: 'operator' }), {
      ...WORK_ORDER,
      part_id: null,
      engineering_changes: [{ ...FLAG, part_id: 40 }],
    });
    expect(screen.getByRole('link', { name: 'CL-0011' })).toHaveAttribute('href', '/parts/40?tab=changes&entry=11');
  });

  it('offers no verify on a draft work order and says it is not a shop-floor hold', () => {
    renderFlags(makeUser({ id: 9, role: 'quality' }), { ...WORK_ORDER, status: 'draft' });
    expect(screen.queryByRole('button', { name: /verify/i })).not.toBeInTheDocument();
    expect(screen.getByRole('region', { name: 'Engineering change on this draft' })).toBeInTheDocument();
    expect(screen.getByTestId('wo-change-draft-note')).toHaveTextContent(
      'This job is still Draft. It is not a shop-floor hold. Release the job before verifying the change.'
    );
    expect(screen.getByTestId('wo-change-verify-blocked')).toHaveTextContent(
      'Work order WO-ZZ-0031 is Draft, not on hold. Verify the change after the job is released.'
    );
  });

  it('offers no verify on a cancelled work order and says why', () => {
    renderFlags(makeUser({ id: 9, role: 'quality' }), { ...WORK_ORDER, status: 'cancelled' });
    expect(screen.queryByRole('button', { name: /verify/i })).not.toBeInTheDocument();
    expect(screen.getByTestId('wo-change-verify-blocked')).toHaveTextContent(
      'Work order WO-ZZ-0031 is cancelled: a change is verified on a unit from a released job.'
    );
  });

  it('offers no verify to a role outside the verify roles', () => {
    renderFlags(makeUser({ role: 'operator', engineering_authorized: true }));
    expect(screen.queryByRole('button', { name: /verify/i })).not.toBeInTheDocument();
  });

  it('verifies on THIS work order and unit, then re-reads the page', async () => {
    mockApi.verifyPartChangeEntry.mockResolvedValue(makeEntry({ status: 'verified' }));
    const { onChanged } = renderFlags(makeUser({ id: 9, role: 'quality' }));

    fireEvent.click(screen.getByRole('button', { name: 'Verify CL-0011 on this work order' }));
    await waitFor(() => expect(mockApi.getPartChangeEntry).toHaveBeenCalledWith(11));
    expect(await screen.findByRole('heading', { name: 'Mark verified in production' })).toBeInTheDocument();
    expect(screen.getByLabelText(/^Unit #/)).toHaveValue('TU-1001-A');

    fireEvent.click(screen.getByRole('button', { name: 'Mark verified' }));
    await waitFor(() =>
      expect(mockApi.verifyPartChangeEntry).toHaveBeenCalledWith(11, {
        expected_version: 1,
        work_order_id: 31,
        unit_number: 'TU-1001-A',
        note: null,
      })
    );
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
  });

  it('shows the server refusal verbatim (badge-only sign-in) and keeps the dialog open', async () => {
    mockApi.verifyPartChangeEntry.mockRejectedValue({
      response: { status: 403, data: { detail: 'Sign in with your PIN or password to do this.' } },
    });
    const { onChanged } = renderFlags(makeUser({ id: 9, role: 'supervisor' }));

    fireEvent.click(screen.getByRole('button', { name: 'Verify CL-0011 on this work order' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Mark verified' }));

    expect(await screen.findByText('Sign in with your PIN or password to do this.')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Mark verified in production' })).toBeInTheDocument();
    expect(onChanged).not.toHaveBeenCalled();
  });

  it('refuses the author before opening the form', async () => {
    renderFlags(makeUser({ id: 5, role: 'supervisor' }));
    fireEvent.click(screen.getByRole('button', { name: 'Verify CL-0011 on this work order' }));
    expect(await screen.findByText(/You recorded this change/)).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Mark verified in production' })).not.toBeInTheDocument();
  });

  it('treats an entry settled since the read as stale: no form, page re-read', async () => {
    mockApi.getPartChangeEntry.mockResolvedValue(makeEntry({ status: 'verified' }));
    const { onChanged } = renderFlags(makeUser({ id: 9, role: 'manager' }));
    fireEvent.click(screen.getByRole('button', { name: 'Verify CL-0011 on this work order' }));
    expect(await screen.findByText('CL-0011 no longer needs verifying.')).toBeInTheDocument();
    expect(onChanged).toHaveBeenCalled();
    expect(mockApi.verifyPartChangeEntry).not.toHaveBeenCalled();
  });
});

describe('WorkOrderChangeFlags — PR 13 old-revision flags', () => {
  const OLD: FloorChangeFlag = { ...FLAG, status: 'needs_reconfirmation', revision: 'A' };

  it('says "(rev A job)" and explains it for a needs_reconfirmation flag', () => {
    renderFlags(makeUser({ role: 'operator' }), { ...WORK_ORDER, engineering_changes: [OLD] });
    const panel = screen.getByTestId('wo-change-flags');
    expect(panel).toHaveTextContent('Widen slot on item 7-1(rev A job)');
    expect(screen.getByTestId('wo-change-old-revision')).toHaveTextContent(
      'Recorded at rev A. Engineering is re-confirming it for the new revision; verify this job was built per the change.'
    );
  });

  it.each([
    ['recorded', { ...FLAG, status: 'recorded' as const, revision: 'B' }],
    ['absent (older API)', FLAG],
  ])('keeps today\u2019s wording when status is %s', (_label, flag) => {
    renderFlags(makeUser({ role: 'operator' }), { ...WORK_ORDER, engineering_changes: [flag] });
    expect(screen.getByTestId('wo-change-flags')).not.toHaveTextContent('(rev');
    expect(screen.queryByTestId('wo-change-old-revision')).not.toBeInTheDocument();
  });

  it('opens the verify form for a needs_reconfirmation entry and says the status stays', async () => {
    mockApi.getPartChangeEntry.mockResolvedValue(makeEntry({ status: 'needs_reconfirmation', part_revision: 'A' }));
    mockApi.verifyPartChangeEntry.mockResolvedValue(makeEntry({ status: 'needs_reconfirmation', part_revision: 'A' }));
    const { onChanged } = renderFlags(makeUser({ id: 9, role: 'quality' }), {
      ...WORK_ORDER,
      engineering_changes: [OLD],
    });
    fireEvent.click(screen.getByRole('button', { name: 'Verify CL-0011 on this work order' }));
    expect(await screen.findByTestId('verify-old-revision-help')).toHaveTextContent('Rev A');
    fireEvent.click(screen.getByRole('button', { name: 'Mark verified' }));
    expect(
      await screen.findByText('Verified on this job; re-confirmation still pending — CL-0011')
    ).toBeInTheDocument();
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
  });

  it('shows the server 409 for a new-revision job verbatim and keeps the dialog open', async () => {
    const detail =
      'Work order WO-ZZ-0031 was released after this part moved past rev A; engineering must re-confirm CL-0011 ' +
      'before it can be verified on new work.';
    mockApi.getPartChangeEntry.mockResolvedValue(makeEntry({ status: 'needs_reconfirmation', part_revision: 'A' }));
    mockApi.verifyPartChangeEntry.mockRejectedValue({ response: { status: 409, data: { detail } } });
    const { onChanged } = renderFlags(makeUser({ id: 9, role: 'supervisor' }), {
      ...WORK_ORDER,
      engineering_changes: [OLD],
    });
    fireEvent.click(screen.getByRole('button', { name: 'Verify CL-0011 on this work order' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Mark verified' }));
    expect(await screen.findByText(detail)).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Mark verified in production' })).toBeInTheDocument();
    expect(onChanged).not.toHaveBeenCalled();
  });

  it('still treats a superseded entry as settled', async () => {
    mockApi.getPartChangeEntry.mockResolvedValue(makeEntry({ status: 'superseded' }));
    renderFlags(makeUser({ id: 9, role: 'manager' }), { ...WORK_ORDER, engineering_changes: [OLD] });
    fireEvent.click(screen.getByRole('button', { name: 'Verify CL-0011 on this work order' }));
    expect(await screen.findByText('CL-0011 no longer needs verifying.')).toBeInTheDocument();
    expect(mockApi.verifyPartChangeEntry).not.toHaveBeenCalled();
  });
});

describe('mergeChangeFlags', () => {
  it('unions lists by entry id in first-seen order and skips nulls', () => {
    expect(
      mergeChangeFlags([FLAG], null, [{ entry_id: 12, label: 'CL-0012' }, FLAG]).map(flag => flag.entry_id)
    ).toEqual([11, 12]);
  });
});
