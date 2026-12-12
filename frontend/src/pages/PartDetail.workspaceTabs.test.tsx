/**
 * PartDetail — the part workspace tabs (Unit Change Log PR 3a).
 *
 * - Tab order is the owner's: Overview, BOM, Routing, Documents, Revisions, Change Log, History,
 *   Related.
 * - `?entry=<id>` opens one change-log entry by id from any tab (Unit Change Log PR 4a).
 * - Switching tabs keeps every other query param (`?document=` above all); the old handler
 *   replaced the whole query string with `{ tab }`.
 * - The URL is the tab's source of truth, so history navigation lands on the tab it names.
 * - Documents / Revisions / Change Log / History / Related read nothing until first opened, and keep their data for
 *   the part after that (switching back does not re-read).
 * - The Documents tab follows the /documents route gate (work_orders:view), not /parts.
 */
import React from 'react';
import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Routes, Route, useLocation, useNavigate } from 'react-router-dom';
import api from '../services/api';
import { ToastProvider } from '../components/ui/Toast';
import PartDetail from './PartDetail';
import { Part } from '../types';
import type { Permission } from '../utils/permissions';
import type { PartSameAsMember, PartSameAsRead } from '../types/partSameAs';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    getPart: jest.fn(),
    getBOMByPart: jest.fn(),
    // PR 7c: the BOM tab's revision picker lists the part's BOMs.
    getBOMsForPart: jest.fn(() => Promise.resolve([])),
    getRoutingByPart: jest.fn(),
    getPartReadiness: jest.fn(),
    getPartRevisions: jest.fn(),
    getDocuments: jest.fn(),
    getDocumentTypes: jest.fn(),
    getPartWhereUsed: jest.fn(),
    getWorkOrders: jest.fn(),
    getECOs: jest.fn(),
    getPartChangeLog: jest.fn(),
    getPartChangeEntry: jest.fn(),
    // PR 10a: the page reads the part's same-as group once (ungrouped unless a test says otherwise).
    getPartSameAs: jest.fn(),
    getPartNests: jest.fn(),
    getPartHistory: jest.fn(),
    listComments: jest.fn(),
    getWatchState: jest.fn(),
    searchMentionableUsers: jest.fn(),
  },
}));

jest.mock('../components/operations/DocumentDetail', () => ({
  __esModule: true,
  default: ({ id }: { id: number }) => <div data-testid="document-detail">Document detail {id}</div>,
}));

jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({
    user: { id: 1, role: 'manager', is_superuser: false, engineering_authorized: false, is_active: true },
    isAuthenticated: true,
    isLoading: false,
  }),
}));

let mockDenied: Permission[] = [];
jest.mock('../hooks/usePermissions', () => ({
  usePermissions: () => ({ can: (permission: Permission) => !mockDenied.includes(permission) }),
}));

const mockedApi = api as jest.Mocked<typeof api>;

const part: Part = {
  id: 7,
  part_number: 'ACME-100',
  name: 'Frame',
  part_type: 'purchased',
  status: 'active',
  revision: 'B',
  unit_of_measure: 'EA',
  is_critical: false,
  requires_inspection: true,
  backflush_components: false,
  is_active: true,
  standard_cost: 0,
  version: 1,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
};

function LocationProbe() {
  const location = useLocation();
  const navigate = useNavigate();
  return (
    <>
      <output data-testid="search">{location.search}</output>
      <button type="button" onClick={() => navigate(-1)}>
        history back
      </button>
      <button type="button" onClick={() => navigate(1)}>
        history forward
      </button>
      <button type="button" onClick={() => navigate('/parts/12?tab=related')}>
        go to parent part
      </button>
    </>
  );
}

const renderPage = (entries: string[] = ['/parts/7'], initialIndex?: number) =>
  render(
    <MemoryRouter initialEntries={entries} initialIndex={initialIndex}>
      <ToastProvider>
        <Routes>
          <Route
            path="/parts/:id"
            element={
              <>
                <PartDetail />
                <LocationProbe />
              </>
            }
          />
        </Routes>
      </ToastProvider>
    </MemoryRouter>
  );

const tabLabels = () => screen.getAllByRole('tab').map(tab => tab.textContent?.trim());

beforeEach(() => {
  jest.clearAllMocks();
  mockDenied = [];
  mockedApi.getPart.mockResolvedValue(part);
  mockedApi.getBOMByPart.mockRejectedValue(new Error('none'));
  mockedApi.getRoutingByPart.mockRejectedValue(new Error('none'));
  mockedApi.getPartReadiness.mockRejectedValue(new Error('none'));
  mockedApi.getPartRevisions.mockResolvedValue([]);
  mockedApi.getDocuments.mockResolvedValue([]);
  mockedApi.getDocumentTypes.mockResolvedValue([]);
  mockedApi.getPartWhereUsed.mockResolvedValue({ part_id: 7, part_number: 'ACME-100', used_in: [] });
  mockedApi.getWorkOrders.mockResolvedValue([]);
  mockedApi.getECOs.mockResolvedValue([]);
  mockedApi.getPartChangeLog.mockResolvedValue({ items: [], total: 0, status_counts: {} });
  mockedApi.getPartChangeEntry.mockRejectedValue({ response: { status: 404, data: { detail: 'Not found' } } });
  mockedApi.getPartHistory.mockResolvedValue({ items: [], next_cursor: null, coverage: '' });
  mockedApi.listComments.mockResolvedValue([]);
  mockedApi.getWatchState.mockResolvedValue({ watching: false, watcher_count: 0 });
  mockedApi.searchMentionableUsers.mockResolvedValue([]);
  mockedApi.getPartSameAs.mockResolvedValue({ part_id: 7, group: null });
  mockedApi.getPartNests.mockResolvedValue({ items: [], total: 0, live_count: 0, record_count: 0 });
});

describe('PartDetail workspace tabs', () => {
  it('shows the tabs in the owner-decided order', async () => {
    renderPage();
    await screen.findByRole('tab', { name: /overview/i });
    expect(tabLabels()).toEqual([
      'Overview',
      'Bill of Materials',
      'Routing',
      'Documents',
      'Revisions',
      'Change Log',
      // PR 6b: the nests that cut the part, right after the change log.
      'Nests',
      'History',
      'Related',
    ]);
  });

  it('keeps the other query params when switching tabs', async () => {
    renderPage(['/parts/7?tab=overview&document=42&foo=bar']);
    fireEvent.click(await screen.findByRole('tab', { name: /revisions/i }));
    await screen.findByText(/no revision changes recorded yet/i);
    const params = new URLSearchParams(screen.getByTestId('search').textContent || '');
    expect(params.get('tab')).toBe('revisions');
    expect(params.get('document')).toBe('42');
    expect(params.get('foo')).toBe('bar');
    expect(screen.getByTestId('document-detail')).toHaveTextContent('Document detail 42');
  });

  it('follows the URL on history navigation', async () => {
    renderPage(['/parts/7?tab=related', '/parts/7?tab=revisions'], 1);
    expect(await screen.findByRole('tab', { name: /revisions/i })).toHaveAttribute('aria-selected', 'true');
    await screen.findByText(/no revision changes recorded yet/i);
    fireEvent.click(screen.getByRole('button', { name: 'history back' }));
    await waitFor(() => expect(screen.getByRole('tab', { name: /related/i })).toHaveAttribute('aria-selected', 'true'));
    await screen.findByText('Not used on any BOM');
    await screen.findByText('No engineering changes');
    await screen.findByText('No work orders');
  });

  it('reads nothing for the new tabs until they are opened, then only once', async () => {
    renderPage();
    await screen.findByRole('tab', { name: /overview/i });
    expect(mockedApi.getPartRevisions).not.toHaveBeenCalled();
    expect(mockedApi.getDocuments).not.toHaveBeenCalled();
    expect(mockedApi.getPartWhereUsed).not.toHaveBeenCalled();
    expect(mockedApi.getWorkOrders).not.toHaveBeenCalled();
    expect(mockedApi.getECOs).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('tab', { name: /revisions/i }));
    await screen.findByText(/no revision changes recorded yet/i);
    expect(mockedApi.getPartRevisions).toHaveBeenCalledTimes(1);
    expect(mockedApi.getPartRevisions).toHaveBeenCalledWith(7);

    fireEvent.click(screen.getByRole('tab', { name: /related/i }));
    await screen.findByText('No work orders');
    await screen.findByText('Not used on any BOM');
    await screen.findByText('No engineering changes');
    expect(mockedApi.getPartWhereUsed).toHaveBeenCalledTimes(1);
    expect(mockedApi.getWorkOrders).toHaveBeenCalledTimes(1);
    expect(mockedApi.getECOs).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole('tab', { name: /overview/i }));
    fireEvent.click(screen.getByRole('tab', { name: /revisions/i }));
    fireEvent.click(screen.getByRole('tab', { name: /related/i }));
    fireEvent.click(screen.getByRole('tab', { name: /documents/i }));
    await waitFor(() => expect(mockedApi.getDocuments).toHaveBeenCalledTimes(1));
    expect(mockedApi.getDocuments).toHaveBeenCalledWith({ part_id: 7, latest_only: true, limit: 200 });
    expect(mockedApi.getPartRevisions).toHaveBeenCalledTimes(1);
    expect(mockedApi.getPartWhereUsed).toHaveBeenCalledTimes(1);
    expect(mockedApi.getWorkOrders).toHaveBeenCalledTimes(1);
    expect(mockedApi.getECOs).toHaveBeenCalledTimes(1);
    await screen.findByText('No documents');
  });

  it('mounts Change Log and History lazily, side by side, and keeps both once opened', async () => {
    const tabReads = () =>
      mockedApi.getPartChangeLog.mock.calls.filter(([, params]) => (params as { limit?: number })?.limit !== 1).length;
    renderPage();
    await screen.findByRole('tab', { name: /overview/i });
    // Only the summary card's count read (limit 1) runs eagerly; neither tab has read anything.
    await waitFor(() =>
      expect(mockedApi.getPartChangeLog).toHaveBeenCalledWith(7, { limit: 1, include_component: true })
    );
    expect(tabReads()).toBe(0);
    expect(mockedApi.getPartHistory).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('tab', { name: /history/i }));
    await waitFor(() => expect(mockedApi.getPartHistory).toHaveBeenCalledTimes(1));
    expect(mockedApi.getPartHistory.mock.calls[0][0]).toBe(7);
    expect(tabReads()).toBe(0);

    fireEvent.click(screen.getByRole('tab', { name: /change log/i }));
    await waitFor(() => expect(tabReads()).toBe(1));
    expect(screen.getByRole('tab', { name: /change log/i })).toHaveAttribute('aria-selected', 'true');

    fireEvent.click(screen.getByRole('tab', { name: /history/i }));
    fireEvent.click(screen.getByRole('tab', { name: /change log/i }));
    fireEvent.click(screen.getByRole('tab', { name: /history/i }));
    expect(screen.getByRole('tab', { name: /history/i })).toHaveAttribute('aria-selected', 'true');
    expect(mockedApi.getPartHistory).toHaveBeenCalledTimes(1);
    expect(tabReads()).toBe(1);
    const params = new URLSearchParams(screen.getByTestId('search').textContent || '');
    expect(params.get('tab')).toBe('history');
  });

  it('follows the URL forward again after going back', async () => {
    renderPage(['/parts/7?tab=related', '/parts/7?tab=revisions'], 1);
    await screen.findByText(/no revision changes recorded yet/i);
    fireEvent.click(screen.getByRole('button', { name: 'history back' }));
    await waitFor(() => expect(screen.getByRole('tab', { name: /related/i })).toHaveAttribute('aria-selected', 'true'));
    fireEvent.click(screen.getByRole('button', { name: 'history forward' }));
    await waitFor(() =>
      expect(screen.getByRole('tab', { name: /revisions/i })).toHaveAttribute('aria-selected', 'true')
    );
    // Both lazy tabs were opened once each; the round trip re-reads neither.
    expect(mockedApi.getPartRevisions).toHaveBeenCalledTimes(1);
    expect(mockedApi.getPartWhereUsed).toHaveBeenCalledTimes(1);
  });

  it('falls back to Overview for an unknown ?tab= value and reads no lazy tab', async () => {
    renderPage(['/parts/7?tab=changelog']);
    expect(await screen.findByRole('tab', { name: /overview/i })).toHaveAttribute('aria-selected', 'true');
    expect(screen.queryByRole('tab', { name: /changelog/i })).not.toBeInTheDocument();
    expect(mockedApi.getPartHistory).not.toHaveBeenCalled();
    expect(mockedApi.getPartRevisions).not.toHaveBeenCalled();
    expect(mockedApi.getPartWhereUsed).not.toHaveBeenCalled();
    expect(mockedApi.getDocuments).not.toHaveBeenCalled();
  });

  it('starts fresh on another part: a where-used hop re-reads the Related tab for the new id', async () => {
    const parent: Part = { ...part, id: 12, part_number: 'ACME-900', name: 'Frame assembly' };
    mockedApi.getPart.mockImplementation(async (id: number) => (id === 12 ? parent : part));
    mockedApi.getPartWhereUsed.mockImplementation(async (id: number) => ({
      part_id: id,
      part_number: id === 12 ? 'ACME-900' : 'ACME-100',
      used_in: [],
    }));
    renderPage(['/parts/7?tab=revisions']);
    await screen.findByText(/no revision changes recorded yet/i);
    fireEvent.click(screen.getByRole('tab', { name: /related/i }));
    await screen.findByText('Not used on any BOM');
    expect(mockedApi.getPartWhereUsed).toHaveBeenLastCalledWith(7);

    fireEvent.click(screen.getByRole('button', { name: 'go to parent part' }));
    await waitFor(() => expect(mockedApi.getPartWhereUsed).toHaveBeenLastCalledWith(12));
    expect(mockedApi.getWorkOrders).toHaveBeenLastCalledWith(expect.objectContaining({ part_id: 12 }));
    expect(mockedApi.getECOs).toHaveBeenLastCalledWith({ part_id: 12 });
    expect(screen.getByRole('tab', { name: /related/i })).toHaveAttribute('aria-selected', 'true');
    // Part 7's visited Revisions tab is not carried over to part 12.
    expect(mockedApi.getPartRevisions).toHaveBeenCalledTimes(1);
    expect(mockedApi.getPartRevisions).not.toHaveBeenCalledWith(12);
  });

  it("opens a revision's source drawing by id from the Revisions tab", async () => {
    mockedApi.getPartRevisions.mockResolvedValue([
      {
        id: 2,
        part_id: 7,
        revision: 'C',
        previous_revision: 'B',
        reason: 'Hole pattern moved',
        effective_at: '2026-04-02T15:00:00Z',
        source_document_id: 55,
      },
    ]);
    renderPage(['/parts/7?tab=revisions']);
    fireEvent.click(await screen.findByRole('button', { name: 'Drawing #55' }));
    await waitFor(() => expect(screen.getByTestId('document-detail')).toHaveTextContent('Document detail 55'));
    const params = new URLSearchParams(screen.getByTestId('search').textContent || '');
    expect(params.get('document')).toBe('55');
    expect(params.get('tab')).toBe('revisions');
  });

  it('hides the Documents tab (and any ?document= detail) without /documents access', async () => {
    mockDenied = ['work_orders:view'];
    renderPage(['/parts/7?tab=documents&document=42']);
    await screen.findByRole('tab', { name: /overview/i });
    expect(screen.queryByRole('tab', { name: /documents/i })).not.toBeInTheDocument();
    // A ?tab=documents deep link falls back to Overview, and nothing reads documents.
    expect(screen.getByRole('tab', { name: /overview/i })).toHaveAttribute('aria-selected', 'true');
    expect(screen.queryByTestId('document-detail')).not.toBeInTheDocument();
    expect(mockedApi.getDocuments).not.toHaveBeenCalled();
  });

  it("shows a revision's drawing id as plain text without /documents access", async () => {
    mockDenied = ['work_orders:view'];
    mockedApi.getPartRevisions.mockResolvedValue([
      {
        id: 2,
        part_id: 7,
        revision: 'C',
        previous_revision: 'B',
        reason: 'Hole pattern moved',
        effective_at: '2026-04-02T15:00:00Z',
        source_document_id: 55,
      },
    ]);
    renderPage(['/parts/7?tab=revisions']);
    expect(await screen.findByText('Drawing #55')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Drawing #55' })).not.toBeInTheDocument();
  });

  describe('Change Log (Unit Change Log PR 4a)', () => {
    const entry = {
      id: 11,
      label: 'CL-0011',
      part_id: 7,
      part_revision: 'B',
      kind: 'engineering_change' as const,
      status: 'recorded' as const,
      title: 'Widen slot on item 7-1',
      description: 'Customer 0.50; Werco 0.56',
      scope: 'all_units' as const,
      occurred_on: '2026-12-01',
      source: 'app' as const,
      created_at: '2026-12-01T15:00:00Z',
      updated_at: '2026-12-01T15:00:00Z',
      version: 1,
      events: [],
    };

    it('reads only the counts on page open; the list waits for the tab', async () => {
      renderPage();
      await screen.findByRole('tab', { name: /overview/i });
      await waitFor(() =>
        expect(mockedApi.getPartChangeLog).toHaveBeenCalledWith(7, { limit: 1, include_component: true })
      );
      expect(mockedApi.getPartChangeLog).toHaveBeenCalledTimes(1);

      fireEvent.click(screen.getByRole('tab', { name: /change log/i }));
      await screen.findByText('No changes recorded for this part');
      expect(mockedApi.getPartChangeLog).toHaveBeenLastCalledWith(7, expect.objectContaining({ revision: 'B' }));
    });

    it('shows the open counts on Overview and the tab badge, and links to the filtered tab', async () => {
      mockedApi.getPartChangeLog.mockResolvedValue({
        items: [],
        total: 4,
        status_counts: { open: 1, under_review: 1, recorded: 2, verified: 3 },
      });
      renderPage();
      const openSuggestions = await screen.findByRole('button', { name: 'Open suggestions: 2' });
      expect(screen.getByRole('button', { name: 'Changes awaiting verification: 2' })).toBeInTheDocument();
      expect(screen.getByRole('tab', { name: /change log/i })).toHaveTextContent('4');

      fireEvent.click(openSuggestions);
      await waitFor(() =>
        expect(screen.getByRole('tab', { name: /change log/i })).toHaveAttribute('aria-selected', 'true')
      );
      const params = new URLSearchParams(screen.getByTestId('search').textContent || '');
      expect(params.get('cl_status')).toBe('open,under_review');
      expect(params.get('cl_rev')).toBe('all');
    });

    it('?entry= opens the entry BY ID and survives a tab switch', async () => {
      mockedApi.getPartChangeEntry.mockResolvedValue(entry);
      renderPage(['/parts/7?tab=overview&entry=11']);
      expect(await screen.findByText('Widen slot on item 7-1')).toBeInTheDocument();
      expect(mockedApi.getPartChangeEntry).toHaveBeenCalledWith(11);
      fireEvent.click(screen.getByRole('tab', { name: /revisions/i, hidden: true }));
      await screen.findByText(/no revision changes recorded yet/i);
      const params = new URLSearchParams(screen.getByTestId('search').textContent || '');
      expect(params.get('entry')).toBe('11');
      expect(params.get('tab')).toBe('revisions');
    });

    it('a notification link (?tab=changes&entry=) opens the entry and highlights its row, also after close', async () => {
      const other = { ...entry, id: 12, label: 'CL-0012', title: 'Add chamfer to bracket' };
      mockedApi.getPartChangeEntry.mockResolvedValue(entry);
      mockedApi.getPartChangeLog.mockResolvedValue({ items: [entry, other], total: 2, status_counts: { recorded: 2 } });
      renderPage(['/parts/7?tab=changes&entry=11']);
      const dialog = await screen.findByRole('dialog');
      expect(await within(dialog).findByText('Widen slot on item 7-1')).toBeInTheDocument();
      await screen.findByText('Add chamfer to bracket');
      const highlighted = () => Array.from(document.querySelectorAll('tr.part-change-row-highlight'));
      await waitFor(() => expect(highlighted()).toHaveLength(1));
      expect(highlighted()[0]).toHaveTextContent('CL-0011');

      fireEvent.click(within(dialog).getByRole('button', { name: /^close$/i }));
      await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
      const params = new URLSearchParams(screen.getByTestId('search').textContent || '');
      expect(params.get('entry')).toBeNull();
      expect(params.get('tab')).toBe('changes');
      expect(highlighted()).toHaveLength(1);
      expect(highlighted()[0]).toHaveTextContent('CL-0011');
    });

    it('an unknown ?entry= shows an error, not a blank', async () => {
      renderPage(['/parts/7?entry=999']);
      expect(await screen.findByText(/does not exist or you cannot open it/i)).toBeInTheDocument();
      expect(mockedApi.getPartChangeEntry).toHaveBeenCalledWith(999);
    });
  });
});

describe('PartDetail same-as scope (Unit Change Log PR 10a)', () => {
  const member = (partId: number, partNumber: string): PartSameAsMember => ({
    member_id: partId * 10,
    part_id: partId,
    part_number: partNumber,
    revision: 'A',
    name: 'Gusset',
    part_type: 'manufactured',
    is_active: true,
    is_deleted: false,
    units: [],
    reason: 'Same DXF, rev 2 drawing',
    added_by: 1,
    added_at: '2026-12-11T15:00:00Z',
  });
  const grouped: PartSameAsRead = {
    part_id: 7,
    group: {
      id: 3,
      version: 2,
      created_by: 1,
      created_at: '2026-12-11T15:00:00Z',
      updated_at: '2026-12-11T15:00:00Z',
      members: [member(7, 'ACME-100'), member(8, 'TU-2000-B-31-2')],
    },
  };
  const tabReads = () =>
    mockedApi.getPartChangeLog.mock.calls
      .map(([, params]) => params)
      .filter(params => (params as { limit?: number })?.limit !== 1);
  const countReads = () =>
    mockedApi.getPartChangeLog.mock.calls
      .map(([, params]) => params)
      .filter(params => (params as { limit?: number })?.limit === 1);

  it('sends the tab scope on the count read: include_same_as only when flagged AND grouped', async () => {
    mockedApi.getPartSameAs.mockResolvedValue(grouped);
    renderPage(['/parts/7?tab=changes&same_as=1']);
    await waitFor(() =>
      expect(mockedApi.getPartChangeLog).toHaveBeenCalledWith(7, {
        limit: 1,
        include_component: true,
        include_same_as: true,
      })
    );
    await waitFor(() =>
      expect(tabReads()).toContainEqual(expect.objectContaining({ include_component: true, include_same_as: true }))
    );
    // The last count read and the last tab read carry the same scope.
    const scope = (params: unknown) => {
      const p = params as { include_component?: boolean; include_same_as?: boolean };
      return { include_component: p.include_component, include_same_as: p.include_same_as };
    };
    expect(scope(countReads().at(-1))).toEqual(scope(tabReads().at(-1)));
  });

  it('an older, narrower count read answering last never overwrites the newer one', async () => {
    mockedApi.getPartSameAs.mockResolvedValue(grouped);
    let releaseNarrow: (() => void) | undefined;
    mockedApi.getPartChangeLog.mockImplementation(async (_id, params) => {
      const p = (params ?? {}) as { limit?: number; include_same_as?: boolean };
      if (p.limit !== 1) return { items: [], total: 0, status_counts: {} };
      if (p.include_same_as) return { items: [], total: 0, status_counts: { open: 5 } };
      await new Promise<void>(resolve => {
        releaseNarrow = resolve;
      });
      return { items: [], total: 0, status_counts: { open: 2 } };
    });
    renderPage(['/parts/7?tab=changes&same_as=1']);
    await waitFor(() => expect(screen.getByRole('tab', { name: /change log/i })).toHaveTextContent('5'));
    expect(releaseNarrow).toBeDefined();
    await act(async () => {
      releaseNarrow?.();
    });
    expect(screen.getByRole('tab', { name: /change log/i })).toHaveTextContent('5');
    expect(screen.getByRole('tab', { name: /change log/i })).not.toHaveTextContent('2');
  });

  it('ignores a stale same_as flag on an ungrouped part and offers no toggle', async () => {
    renderPage(['/parts/7?tab=changes&same_as=1']);
    await screen.findByText('No changes recorded for this part');
    expect(countReads().every(params => !(params as { include_same_as?: boolean }).include_same_as)).toBe(true);
    expect(tabReads().every(params => !(params as { include_same_as?: boolean }).include_same_as)).toBe(true);
    expect(screen.queryByTestId('same-as-toggle')).not.toBeInTheDocument();
  });

  it('turning the Change Log toggle on writes ?same_as=1 and re-reads both the tab and the counts', async () => {
    mockedApi.getPartSameAs.mockResolvedValue(grouped);
    renderPage(['/parts/7?tab=changes']);
    const toggle = await screen.findByRole('checkbox', { name: 'Include same-as parts (1)' });
    expect(toggle).not.toBeChecked();
    fireEvent.click(toggle);
    await waitFor(() => expect(screen.getByTestId('search')).toHaveTextContent('same_as=1'));
    await waitFor(() =>
      expect(countReads().at(-1)).toEqual({ limit: 1, include_component: true, include_same_as: true })
    );
    await waitFor(() => expect(tabReads().at(-1)).toEqual(expect.objectContaining({ include_same_as: true })));
  });

  it('passes the sibling count to the Nests tab, which sends include_same_as when on', async () => {
    mockedApi.getPartSameAs.mockResolvedValue(grouped);
    renderPage(['/parts/7?tab=nests&same_as=1']);
    await waitFor(() =>
      expect(mockedApi.getPartNests).toHaveBeenLastCalledWith(7, expect.objectContaining({ include_same_as: true }))
    );
    expect(screen.getByRole('checkbox', { name: 'Include same-as parts (1)' })).toBeChecked();
  });
});
