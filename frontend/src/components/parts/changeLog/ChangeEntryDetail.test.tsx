/**
 * ChangeEntryDetail — one change-log entry opened by id (`?entry=`), with the verbs this person
 * and this status allow. The server is the authority; these tests pin that the buttons agree.
 */
import React from 'react';
import { act, render, screen, fireEvent, waitFor } from '@testing-library/react';
import api from '../../../services/api';
import { ToastProvider } from '../../ui';
import { ChangeEntryDetail, availableChangeActions, canCarryToSameAs } from './ChangeEntryDetail';
import { makeEntry, makeEvent, makeSuggestion, makeUser } from '../../../test-utils/partChangeFixtures';
import type { User } from '../../../types';
import type { PartSameAsGroup, PartSameAsMember } from '../../../types/partSameAs';

jest.mock('../../../services/api', () => ({
  __esModule: true,
  default: {
    getPartChangeEntry: jest.fn(),
    getPartChangeLog: jest.fn(),
    getPartSameAs: jest.fn(),
    getPartWhereUsed: jest.fn(),
    carryPartChangeEntry: jest.fn(),
    getWorkOrders: jest.fn(),
    respondPartChangeEntry: jest.fn(),
    verifyPartChangeEntry: jest.fn(),
    listComments: jest.fn(),
    getWatchState: jest.fn(),
    createComment: jest.fn(),
    watchRecord: jest.fn(),
    unwatchRecord: jest.fn(),
    searchMentionableUsers: jest.fn(),
  },
}));

const mockApi = api as jest.Mocked<typeof api>;

const renderDetail = (user: User, entryId = 11, onChanged = jest.fn()) => {
  render(
    <ToastProvider>
      <ChangeEntryDetail entryId={entryId} user={user} onClose={jest.fn()} onChanged={onChanged} />
    </ToastProvider>
  );
  return { onChanged };
};

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.getWorkOrders.mockResolvedValue([]);
  mockApi.getPartChangeLog.mockResolvedValue({ items: [], total: 0, status_counts: {} });
  mockApi.listComments.mockResolvedValue([]);
  mockApi.getWatchState.mockResolvedValue({ watching: false, watcher_count: 0 });
  mockApi.searchMentionableUsers.mockResolvedValue([]);
  mockApi.getPartSameAs.mockImplementation(async partId => ({ part_id: partId, group: null }));
  mockApi.getPartWhereUsed.mockResolvedValue({ part_id: 0, part_number: '', used_in: [] });
});

describe('ChangeEntryDetail', () => {
  it('reads the entry by id and shows its event history', async () => {
    mockApi.getPartChangeEntry.mockResolvedValue(
      makeEntry({ events: [makeEvent(), makeEvent({ id: 3, kind: 'edited', body: 'Slot width corrected' })] })
    );
    renderDetail(makeUser());
    expect(await screen.findByText('Widen slot on item 7-1')).toBeInTheDocument();
    expect(mockApi.getPartChangeEntry).toHaveBeenCalledWith(11);
    const history = screen.getByRole('list', { name: /change history/i });
    expect(history).toHaveTextContent('Recorded');
    expect(history).toHaveTextContent('Edited');
    expect(history).toHaveTextContent('Slot width corrected');
  });

  it('shows the component revision snapshot and a kiosk source when present', async () => {
    mockApi.getPartChangeEntry.mockResolvedValue(
      makeEntry({ component_revision: 'B', component_part_revision_id: 41, source: 'kiosk' })
    );
    renderDetail(makeUser());
    await screen.findByText('Widen slot on item 7-1');
    const subtitle = screen.getByText(/Item 7-1 · TU-1000-A-7-1 \(Rev B\)/);
    expect(subtitle).toHaveTextContent('from the kiosk');
  });

  it('omits the component revision when none was snapshotted', async () => {
    mockApi.getPartChangeEntry.mockResolvedValue(makeEntry({ component_revision: null }));
    renderDetail(makeUser());
    await screen.findByText('Widen slot on item 7-1');
    expect(screen.getByText(/Item 7-1 · TU-1000-A-7-1/)).not.toHaveTextContent('(Rev');
  });

  it('an unknown id renders an error state, not a blank modal', async () => {
    mockApi.getPartChangeEntry.mockRejectedValue({ response: { status: 404, data: { detail: 'Not found' } } });
    renderDetail(makeUser());
    expect(await screen.findByText(/does not exist or you cannot open it/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /retry/i })).toBeInTheDocument();
  });

  it('the author does not see Mark verified and is told why', async () => {
    mockApi.getPartChangeEntry.mockResolvedValue(makeEntry());
    renderDetail(makeUser({ id: 5, role: 'supervisor' }));
    await screen.findByText('Widen slot on item 7-1');
    expect(screen.queryByRole('button', { name: /mark verified/i })).not.toBeInTheDocument();
    expect(screen.getByText(/you recorded this change/i)).toBeInTheDocument();
  });

  it('an editor of the entry does not see Mark verified', async () => {
    mockApi.getPartChangeEntry.mockResolvedValue(
      makeEntry({ events: [makeEvent(), makeEvent({ id: 3, kind: 'edited', actor_id: 9 })] })
    );
    renderDetail(makeUser({ id: 9, role: 'quality' }));
    await screen.findByText('Widen slot on item 7-1');
    expect(screen.queryByRole('button', { name: /mark verified/i })).not.toBeInTheDocument();
    expect(screen.getByText(/you edited this change/i)).toBeInTheDocument();
  });

  it('a Supervisor who did not write it sees Mark verified; an Operator does not', async () => {
    mockApi.getPartChangeEntry.mockResolvedValue(makeEntry());
    renderDetail(makeUser({ id: 9, role: 'supervisor' }));
    expect(await screen.findByRole('button', { name: /mark verified/i })).toBeInTheDocument();

    expect(availableChangeActions(makeEntry(), makeUser({ id: 9, role: 'operator' }))).not.toContain('verify');
    expect(
      availableChangeActions(makeEntry(), makeUser({ id: 9, role: 'operator', engineering_authorized: true }))
    ).not.toContain('verify');
  });

  it('a verified or withdrawn change offers no verify', () => {
    const supervisor = makeUser({ id: 9, role: 'supervisor' });
    expect(availableChangeActions(makeEntry({ status: 'verified' }), supervisor)).not.toContain('verify');
    expect(availableChangeActions(makeEntry({ status: 'withdrawn' }), supervisor)).toEqual([]);
    // The server's VERIFY_ROLES list: a superuser flag on a non-listed role adds nothing.
    expect(
      availableChangeActions(makeEntry(), makeUser({ id: 9, role: 'operator', is_superuser: true }))
    ).not.toContain('verify');
  });

  it('PR 13: a needs-re-confirmation change offers verify (on an old-revision job) to an independent verifier', () => {
    const supervisor = makeUser({ id: 9, role: 'supervisor' });
    const carried = makeEntry({ status: 'needs_reconfirmation', part_revision: 'A' });
    expect(availableChangeActions(carried, supervisor)).toContain('verify');
    // Separation of duties is unchanged: the author still may not verify it.
    expect(availableChangeActions(carried, makeUser({ id: 5, role: 'supervisor' }))).not.toContain('verify');
    // Superseded / withdrawn re-confirmations are closed.
    expect(availableChangeActions(makeEntry({ status: 'superseded' }), supervisor)).not.toContain('verify');
  });

  it('PR 13: the verify button names the old revision, and the dialog says the status stays', async () => {
    mockApi.getPartChangeEntry.mockResolvedValue(makeEntry({ status: 'needs_reconfirmation', part_revision: 'A' }));
    renderDetail(makeUser({ id: 9, role: 'supervisor' }));
    const button = await screen.findByRole('button', { name: 'Verify on a rev A job' });
    fireEvent.click(button);
    const help = await screen.findByTestId('verify-old-revision-help');
    expect(help).toHaveTextContent('Verify it on a job built at Rev A, released before the revision change.');
    expect(help).toHaveTextContent('The change stays \u201cneeds re-confirmation\u201d');
  });

  it('a grant-only Operator sees Respond on a suggestion; a Supervisor without the grant does not', async () => {
    mockApi.getPartChangeEntry.mockResolvedValue(makeSuggestion());
    renderDetail(makeUser({ id: 9, role: 'operator', engineering_authorized: true }));
    expect(await screen.findByRole('button', { name: /respond/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /mark implemented/i })).toBeInTheDocument();

    expect(availableChangeActions(makeSuggestion(), makeUser({ id: 9, role: 'supervisor' }))).toEqual([]);
  });

  it('engineering decisions on a change: withdraw / supersede for the grant, never verify for it', () => {
    const engineer = makeUser({ id: 9, role: 'operator', engineering_authorized: true });
    expect(availableChangeActions(makeEntry(), engineer)).toEqual(['withdraw', 'supersede']);
    expect(availableChangeActions(makeEntry({ status: 'verified' }), engineer)).toEqual(['withdraw', 'supersede']);
    expect(availableChangeActions(makeSuggestion({ status: 'rejected' }), engineer)).toEqual(['respond']);
    expect(availableChangeActions(makeSuggestion({ status: 'implemented' }), engineer)).toEqual([]);
  });

  it('after a verb, shows the SERVER entry and tells the page to re-read', async () => {
    mockApi.getPartChangeEntry.mockResolvedValue(makeSuggestion());
    mockApi.respondPartChangeEntry.mockResolvedValue(
      makeSuggestion({
        status: 'approved',
        version: 2,
        events: [
          makeEvent({ id: 2, entry_id: 12, to_status: 'open', actor_id: 6, actor_name: 'Lee Sample' }),
          makeEvent({
            id: 4,
            entry_id: 12,
            kind: 'responded',
            from_status: 'open',
            to_status: 'approved',
            body: 'Good idea',
            actor_id: 1,
            actor_name: 'Pat Example',
          }),
        ],
      })
    );
    const { onChanged } = renderDetail(makeUser({ id: 1, role: 'manager' }), 12);
    fireEvent.click(await screen.findByRole('button', { name: /respond/i }));
    fireEvent.change(screen.getByRole('combobox', { name: /decision/i }), { target: { value: 'approved' } });
    fireEvent.change(screen.getByRole('textbox', { name: /^response/i }), { target: { value: 'Good idea' } });
    fireEvent.click(screen.getByRole('button', { name: /save response/i }));
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(mockApi.respondPartChangeEntry).toHaveBeenCalledWith(12, {
      expected_version: 1,
      response_text: 'Good idea',
      decision: 'approved',
    });
    expect(await screen.findByText('Good idea', { selector: 'p' })).toBeInTheDocument();
  });

  it('shows a kiosk suggestion photo as its own evidence link, apart from the CAD document', async () => {
    mockApi.getPartChangeEntry.mockResolvedValue(
      makeSuggestion({ source: 'kiosk', photo_document_id: 77, photo_document_title: 'Floor photo QR-0077' })
    );
    renderDetail(makeUser(), 12);
    expect(await screen.findByText('Floor photo QR-0077')).toBeInTheDocument();
    expect(screen.getByText('Floor photo', { selector: 'dt' })).toBeInTheDocument();
    expect(screen.queryByText('Document', { selector: 'dt' })).not.toBeInTheDocument();
  });

  describe('comments (PR 5c, office)', () => {
    it('mounts the thread for THIS entry once it has loaded', async () => {
      mockApi.getPartChangeEntry.mockResolvedValue(makeEntry({ id: 11 }));
      mockApi.listComments.mockResolvedValue([
        {
          id: 70,
          entity_type: 'part_change_entry',
          entity_id: 11,
          author: { id: 4, display_name: 'Pat Example' },
          body: 'Checked the slot on TU-1000-A unit 1.',
          created_at: '2026-12-10T15:00:00Z',
          edited_at: null,
          mentions: [],
          can_edit: false,
          can_delete: false,
        },
      ]);
      renderDetail(makeUser());
      expect(await screen.findByText('Checked the slot on TU-1000-A unit 1.')).toBeInTheDocument();
      expect(mockApi.listComments).toHaveBeenCalledWith('part_change_entry', 11);
      expect(mockApi.getWatchState).toHaveBeenCalledWith('part_change_entry', 11);
      expect(screen.getByText(/discuss this change-log entry/i)).toBeInTheDocument();
    });

    it('posts a comment against the entry, non-optimistically', async () => {
      mockApi.getPartChangeEntry.mockResolvedValue(makeEntry({ id: 11 }));
      mockApi.createComment.mockResolvedValue({
        id: 71,
        entity_type: 'part_change_entry',
        entity_id: 11,
        author: { id: 1, display_name: 'Pat Example' },
        body: 'Verify on the next unit, please.',
        created_at: '2026-12-10T16:00:00Z',
        edited_at: null,
        mentions: [],
        can_edit: true,
        can_delete: true,
      });
      renderDetail(makeUser());
      const composer = await screen.findByRole('combobox', { name: /add a comment/i });
      fireEvent.change(composer, { target: { value: 'Verify on the next unit, please.' } });
      fireEvent.click(screen.getByRole('button', { name: /post comment/i }));
      await waitFor(() =>
        expect(mockApi.createComment).toHaveBeenCalledWith({
          entity_type: 'part_change_entry',
          entity_id: 11,
          body: 'Verify on the next unit, please.',
          mentioned_user_ids: [],
        })
      );
      expect(await screen.findByText('Verify on the next unit, please.', { selector: 'p' })).toBeInTheDocument();
    });

    it('shows no thread for an entry that could not be opened', async () => {
      mockApi.getPartChangeEntry.mockRejectedValue({ response: { status: 404 } });
      renderDetail(makeUser(), 999);
      expect(await screen.findByText(/does not exist or you cannot open it/i)).toBeInTheDocument();
      expect(mockApi.listComments).not.toHaveBeenCalled();
      expect(screen.queryByText(/discuss this change-log entry/i)).not.toBeInTheDocument();
    });
  });
});

// PR 6b: the entry's laser nest, resolved live or through its revision when the nest row is gone.
describe('ChangeEntryDetail — laser nest link', () => {
  const link = {
    laser_nest_id: 301,
    nest_exists: true,
    resolved_via: 'nest',
    nest_label: '99001',
    cnc_number: '99001',
    current_revision: 'B',
    revision_label: 'B',
    work_order_number: 'WO-0042',
  };

  it('opens a live nest through onOpenNest', async () => {
    const onOpenNest = jest.fn();
    mockApi.getPartChangeEntry.mockResolvedValue(makeEntry({ laser_nest_id: 301, laser_nest_link: link }));
    render(
      <ToastProvider>
        <ChangeEntryDetail
          entryId={11}
          user={makeUser()}
          onClose={jest.fn()}
          onChanged={jest.fn()}
          onOpenNest={onOpenNest}
        />
      </ToastProvider>
    );
    fireEvent.click(await screen.findByRole('button', { name: 'CNC# 99001 · Rev B · WO-0042' }));
    expect(onOpenNest).toHaveBeenCalledWith(expect.objectContaining({ id: 11 }));
  });

  it('shows a nest found only through its revision as text, saying it is gone', async () => {
    mockApi.getPartChangeEntry.mockResolvedValue(
      makeEntry({
        laser_nest_id: null,
        laser_nest_revision_id: 77,
        laser_nest_link: {
          ...link,
          laser_nest_id: null,
          nest_exists: false,
          resolved_via: 'revision',
          current_revision: null,
        },
      })
    );
    render(
      <ToastProvider>
        <ChangeEntryDetail
          entryId={11}
          user={makeUser()}
          onClose={jest.fn()}
          onChanged={jest.fn()}
          onOpenNest={jest.fn()}
        />
      </ToastProvider>
    );
    const text = await screen.findByTestId('change-entry-nest-text');
    expect(text).toHaveTextContent('CNC# 99001 · Rev B · WO-0042');
    expect(text).toHaveTextContent('found through its revision');
    expect(screen.queryByRole('button', { name: /CNC# 99001/ })).not.toBeInTheDocument();
  });

  it('renders no nest field for an entry without a link', async () => {
    mockApi.getPartChangeEntry.mockResolvedValue(makeEntry());
    renderDetail(makeUser());
    await screen.findByText('Widen slot on item 7-1');
    expect(screen.queryByText('Laser nest')).not.toBeInTheDocument();
  });
});

// PR 10b: carry to same-as parts, and the carried-from / carried-to fields.
describe('ChangeEntryDetail — carry to same-as parts (PR 10b)', () => {
  const engineer = makeUser({ id: 9, role: 'manager' });
  const member = (part_id: number, part_number: string, extra: Partial<PartSameAsMember> = {}): PartSameAsMember => ({
    member_id: part_id,
    part_id,
    part_number,
    name: 'Plate',
    part_type: 'manufactured',
    is_active: true,
    is_deleted: false,
    reason: 'Same drawing',
    added_by: 5,
    added_at: '2026-12-01T15:00:00Z',
    ...extra,
  });
  const group = (members: PartSameAsMember[]): PartSameAsGroup => ({
    id: 3,
    version: 1,
    created_by: 5,
    created_at: '2026-12-01T15:00:00Z',
    updated_at: '2026-12-01T15:00:00Z',
    members,
  });

  const carryInDetail = async () => {
    mockApi.getPartChangeEntry.mockResolvedValue(makeEntry());
    mockApi.getPartSameAs.mockImplementation(async partId =>
      partId === 71
        ? { part_id: 71, group: group([member(71, 'TU-1000-A-7-1'), member(81, 'TU-2000-B-31-2')]) }
        : { part_id: partId, group: null }
    );
    mockApi.getPartWhereUsed.mockResolvedValue({
      part_id: 81,
      part_number: 'TU-2000-B-31-2',
      used_in: [
        {
          bom_item_id: 31,
          bom_id: 3,
          bom_revision: 'A',
          bom_status: 'released',
          bom_is_active: true,
          parent_part_id: 20,
          parent_part_number: 'TU-2000-B',
          parent_part_name: 'Unit B',
          parent_part_revision: 'C',
          find_number: '31',
          item_number: 31,
          splice_group: null,
          sourcing: 'in_house',
          quantity: 1,
          unit_of_measure: 'EA',
          item_type: 'make',
        },
      ],
    });
    const rendered = renderDetail(engineer);
    fireEvent.click(await screen.findByRole('button', { name: /carry to same-as parts/i }));
    await waitFor(() =>
      expect((screen.getByLabelText('Record on unit', { selector: '#carry-unit-81' }) as HTMLSelectElement).value).toBe(
        '20'
      )
    );
    fireEvent.click(screen.getByLabelText('TU-2000-B-31-2'));
    fireEvent.change(screen.getByLabelText(/reason/i), { target: { value: 'Same DXF on unit B' } });
    fireEvent.click(screen.getByRole('button', { name: 'Carry…' }));
    const confirm = await screen.findByRole('button', { name: 'Carry' });
    // The request settles inside act, so the toast / dialog / detail updates it causes are wrapped.
    await act(async () => {
      fireEvent.click(confirm);
    });
    return rendered;
  };

  it('a successful carry shows the server-read source with its copy and tells the page to re-read', async () => {
    mockApi.carryPartChangeEntry.mockResolvedValue({
      source: makeEntry({
        carried_to: [
          {
            entry_id: 45,
            label: 'CL-0045',
            component_part_id: 81,
            component_part_number: 'TU-2000-B-31-2',
            unit_part_id: 20,
            unit_part_number: 'TU-2000-B',
            status: 'recorded',
          },
        ],
      }),
      outcomes: [
        {
          component_part_id: 81,
          component_part_number: 'TU-2000-B-31-2',
          unit_part_id: 20,
          unit_part_number: 'TU-2000-B',
          outcome: 'created',
          entry_id: 45,
          label: 'CL-0045',
          status: 'recorded',
          verifiable_now: true,
        },
      ],
    });
    const { onChanged } = await carryInDetail();
    await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
    expect(mockApi.carryPartChangeEntry).toHaveBeenCalledWith(11, {
      expected_version: 1,
      reason: 'Same DXF on unit B',
      targets: [{ component_part_id: 81, unit_part_id: 20 }],
    });
    const carriedTo = await screen.findByRole('list', { name: 'Carried to' });
    expect(carriedTo).toHaveTextContent('CL-0045');
    expect(carriedTo).toHaveTextContent('TU-2000-B');
  });

  it('a refused carry tells the page nothing and keeps the dialog open', async () => {
    mockApi.carryPartChangeEntry.mockRejectedValue({
      response: { status: 409, data: { detail: 'CL-0011 is withdrawn and cannot be carried.' } },
    });
    const { onChanged } = await carryInDetail();
    expect(await screen.findByText('CL-0011 is withdrawn and cannot be carried.')).toBeInTheDocument();
    expect(onChanged).not.toHaveBeenCalled();
    expect(screen.getByLabelText('TU-2000-B-31-2')).toBeChecked();
  });

  it('the action matrix: kind, scope, status, copy and access', () => {
    expect(canCarryToSameAs(makeEntry(), engineer)).toBe(true);
    expect(canCarryToSameAs(makeEntry({ status: 'verified' }), engineer)).toBe(true);
    expect(canCarryToSameAs(makeEntry({ status: 'needs_reconfirmation' }), engineer)).toBe(false);
    expect(canCarryToSameAs(makeEntry({ status: 'withdrawn' }), engineer)).toBe(false);
    expect(canCarryToSameAs(makeEntry({ status: 'superseded' }), engineer)).toBe(false);
    expect(canCarryToSameAs(makeEntry({ scope: 'this_unit_only' }), engineer)).toBe(false);
    expect(canCarryToSameAs(makeSuggestion(), engineer)).toBe(false);
    expect(canCarryToSameAs(makeEntry({ carried_from_entry_id: 4 }), engineer)).toBe(false);
    expect(canCarryToSameAs(makeEntry(), makeUser({ id: 9, role: 'supervisor' }))).toBe(false);
    expect(canCarryToSameAs(makeEntry(), makeUser({ id: 9, role: 'quality' }))).toBe(false);
    expect(canCarryToSameAs(makeEntry(), makeUser({ id: 9, role: 'operator', engineering_authorized: true }))).toBe(
      true
    );
  });

  it('offers the action only when the member is grouped (component first, then the part)', async () => {
    mockApi.getPartChangeEntry.mockResolvedValue(makeEntry());
    mockApi.getPartSameAs.mockImplementation(async partId =>
      partId === 71
        ? { part_id: 71, group: group([member(71, 'TU-1000-A-7-1'), member(81, 'TU-2000-B-31-2')]) }
        : { part_id: partId, group: null }
    );
    renderDetail(engineer);
    expect(await screen.findByRole('button', { name: /carry to same-as parts/i })).toBeInTheDocument();
    expect(mockApi.getPartSameAs).toHaveBeenCalledWith(71);
    expect(mockApi.getPartSameAs).not.toHaveBeenCalledWith(7);
  });

  it('falls back to the part when the component is not grouped, and hides the action when neither is', async () => {
    mockApi.getPartChangeEntry.mockResolvedValue(makeEntry());
    renderDetail(engineer);
    await screen.findByText('Widen slot on item 7-1');
    await waitFor(() => expect(mockApi.getPartSameAs).toHaveBeenCalledWith(7));
    expect(mockApi.getPartSameAs).toHaveBeenCalledWith(71);
    expect(screen.queryByRole('button', { name: /carry to same-as parts/i })).not.toBeInTheDocument();
  });

  it('never reads the group for a Supervisor (no carry access)', async () => {
    mockApi.getPartChangeEntry.mockResolvedValue(makeEntry());
    renderDetail(makeUser({ id: 9, role: 'supervisor' }));
    await screen.findByText('Widen slot on item 7-1');
    expect(mockApi.getPartSameAs).not.toHaveBeenCalled();
  });

  it('a copy shows Carried from with a link to the source and a retired-source chip', async () => {
    const onOpenEntry = jest.fn();
    mockApi.getPartChangeEntry.mockResolvedValue(
      makeEntry({
        id: 45,
        label: 'CL-0045',
        part_id: 20,
        part_number: 'TU-2000-B',
        component_part_id: 81,
        component_part_number: 'TU-2000-B-31-2',
        carried_from_entry_id: 11,
        carried_from_label: 'CL-0011',
        carried_from: {
          entry_id: 11,
          label: 'CL-0011',
          part_id: 7,
          part_number: 'TU-1000-A',
          component_part_id: 71,
          component_part_number: 'TU-1000-A-7-1',
          status: 'withdrawn',
        },
      })
    );
    render(
      <ToastProvider>
        <ChangeEntryDetail
          entryId={45}
          user={engineer}
          onClose={jest.fn()}
          onChanged={jest.fn()}
          onOpenEntry={onOpenEntry}
        />
      </ToastProvider>
    );
    const field = await screen.findByTestId('change-entry-carried-from');
    expect(field).toHaveTextContent('TU-1000-A-7-1');
    expect(screen.getByTestId('carried-source-retired-chip')).toHaveTextContent('Source withdrawn');
    fireEvent.click(screen.getByRole('button', { name: 'CL-0011' }));
    expect(onOpenEntry).toHaveBeenCalledWith(7, 11);
    // A copy is never carried again.
    expect(mockApi.getPartSameAs).not.toHaveBeenCalled();
  });

  it('a live source shows no retired chip, and a label-only copy renders as text', async () => {
    mockApi.getPartChangeEntry.mockResolvedValue(
      makeEntry({ carried_from_entry_id: 4, carried_from_label: 'CL-0004' })
    );
    renderDetail(engineer);
    expect(await screen.findByTestId('change-entry-carried-from')).toHaveTextContent('CL-0004');
    expect(screen.queryByTestId('carried-source-retired-chip')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'CL-0004' })).not.toBeInTheDocument();
  });

  it('a source lists its Carried to copies', async () => {
    const onOpenEntry = jest.fn();
    mockApi.getPartChangeEntry.mockResolvedValue(
      makeEntry({
        carried_to: [
          {
            entry_id: 45,
            label: 'CL-0045',
            component_part_id: 81,
            component_part_number: 'TU-2000-B-31-2',
            unit_part_id: 20,
            unit_part_number: 'TU-2000-B',
            status: 'verified',
          },
        ],
      })
    );
    render(
      <ToastProvider>
        <ChangeEntryDetail
          entryId={11}
          user={engineer}
          onClose={jest.fn()}
          onChanged={jest.fn()}
          onOpenEntry={onOpenEntry}
        />
      </ToastProvider>
    );
    const list = await screen.findByRole('list', { name: /carried to/i });
    expect(list).toHaveTextContent('TU-2000-B-31-2');
    expect(list).toHaveTextContent('on TU-2000-B');
    fireEvent.click(screen.getByRole('button', { name: 'CL-0045' }));
    expect(onOpenEntry).toHaveBeenCalledWith(20, 45);
  });

  it("hides Mark verified on a copy for the source's writers, from the server-sent list (Q12)", async () => {
    mockApi.getPartChangeEntry.mockResolvedValue(
      makeEntry({
        author_id: 9,
        events: [makeEvent({ actor_id: 9 })],
        carried_from_entry_id: 4,
        carried_from_writer_ids: [12],
      })
    );
    renderDetail(makeUser({ id: 12, role: 'quality' }));
    await screen.findByText('Widen slot on item 7-1');
    expect(screen.queryByRole('button', { name: /mark verified/i })).not.toBeInTheDocument();
    expect(screen.getByText(/carried from; someone who did not write it/i)).toBeInTheDocument();
  });
});
