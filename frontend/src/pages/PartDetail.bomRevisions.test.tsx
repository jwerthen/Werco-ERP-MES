/**
 * PartDetail — wiring of the BOM revisions panel (Unit Change Log PR 7b, D18).
 *
 * New customer revision is Admin / Manager / Supervisor by role, Activate Admin / Manager by role;
 * the Engineering grant alone opens neither (owner decision 5). `?bom=<id>` shows a non-active
 * revision in the BOM tab, and a customer revision lands the user on its new draft. Fictitious
 * data only.
 */
import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Routes, Route, useLocation } from 'react-router-dom';
import api from '../services/api';
import { ToastProvider } from '../components/ui/Toast';
import PartDetail from './PartDetail';
import { Part } from '../types';
import { BOM } from '../types/engineering';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    getPart: jest.fn(),
    getRevisionCarryPreview: jest.fn(),
    getBOMByPart: jest.fn(),
    getBOM: jest.fn(),
    getPartBOMs: jest.fn(),
    getBOMsForPart: jest.fn(),
    exportBOM: jest.fn(),
    getRoutingByPart: jest.fn(),
    getPartReadiness: jest.fn(),
    getPartRevisions: jest.fn(),
    getPartChangeLog: jest.fn(),
    createCustomerRevision: jest.fn(),
    activateBOM: jest.fn(),
    explodeBOM: jest.fn(),
    getParts: jest.fn(),
  },
}));

let mockUser: Record<string, unknown> = {};
jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({ user: mockUser, isAuthenticated: true, isLoading: false }),
}));

jest.mock('../hooks/usePermissions', () => ({
  usePermissions: () => ({ can: () => true }),
}));

const mockedApi = api as jest.Mocked<typeof api>;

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
  id: 7,
  part_number: 'ZZ-100-TEST-A',
  name: 'Test unit',
  part_type: 'assembly',
  status: 'active',
  revision: '0',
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

const line = (id: number, bomId: number, partNumber: string): BOM['items'][number] => ({
  id,
  bom_id: bomId,
  component_part_id: 100 + id,
  item_number: 10 * id,
  quantity: 1,
  item_type: 'make',
  line_type: 'component',
  unit_of_measure: 'EA',
  scrap_factor: 0,
  is_optional: false,
  is_alternate: false,
  find_number: String(id),
  component_part: { id: 100 + id, part_number: partNumber, name: 'Comp', revision: 'A', part_type: 'manufactured' },
});

const rev0: BOM = {
  id: 10,
  part_id: 7,
  revision: '0',
  bom_type: 'standard',
  status: 'released',
  is_active: true,
  items: [line(1, 10, 'ZZ-200-TEST-B')],
};
const rev1: BOM = {
  id: 11,
  part_id: 7,
  revision: '1',
  bom_type: 'standard',
  status: 'released',
  is_active: false,
  items: [line(2, 11, 'ZZ-201-TEST-C')],
};

const user = (role: string, engineering_authorized = false) => ({
  id: 1,
  role,
  is_superuser: false,
  engineering_authorized,
  is_active: true,
});

let lastSearch = '';
function LocationProbe() {
  lastSearch = useLocation().search;
  return null;
}

const renderBomTab = (search = '?tab=bom') =>
  render(
    <MemoryRouter initialEntries={[`/parts/7${search}`]}>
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

beforeEach(() => {
  jest.clearAllMocks();
  mockedApi.getRevisionCarryPreview.mockResolvedValue(NO_CARRY);
  lastSearch = '';
  mockedApi.getPart.mockResolvedValue(part);
  mockedApi.getBOMByPart.mockResolvedValue(rev0);
  mockedApi.getPartBOMs.mockResolvedValue([rev0, rev1]);
  mockedApi.getBOMsForPart.mockResolvedValue([rev0, rev1]);
  mockedApi.getBOM.mockImplementation(async (id: number) => (id === rev1.id ? rev1 : rev0));
  mockedApi.getRoutingByPart.mockRejectedValue(new Error('none'));
  mockedApi.getPartReadiness.mockRejectedValue(new Error('none'));
  mockedApi.getPartRevisions.mockResolvedValue([]);
  mockedApi.getPartChangeLog.mockResolvedValue({ items: [], total: 0, status_counts: {} });
  mockedApi.getParts.mockResolvedValue([]);
});

describe('PartDetail — BOM revision verbs are gated by role', () => {
  it('gives a Manager both verbs', async () => {
    mockUser = user('manager');
    renderBomTab();
    expect(await screen.findByRole('button', { name: 'New customer revision' })).toBeInTheDocument();
    expect(within(screen.getByTestId('bom-revision-11')).getByRole('button', { name: 'Activate' })).toBeInTheDocument();
  });

  it('gives a Supervisor the copy but not Activate', async () => {
    mockUser = user('supervisor');
    renderBomTab();
    expect(await screen.findByRole('button', { name: 'New customer revision' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Activate' })).not.toBeInTheDocument();
  });

  it('gives an Engineering-grant operator neither', async () => {
    mockUser = user('operator', true);
    renderBomTab();
    await screen.findByTestId('bom-revision-11');
    expect(screen.queryByRole('button', { name: 'New customer revision' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Activate' })).not.toBeInTheDocument();
  });
});

describe('PartDetail — which revision the BOM tab shows', () => {
  it('shows the active BOM by default and another revision through ?bom=', async () => {
    mockUser = user('manager');
    renderBomTab();
    expect(await screen.findByText('ZZ-200-TEST-B')).toBeInTheDocument();

    fireEvent.click(within(screen.getByTestId('bom-revision-11')).getByRole('button', { name: 'View' }));
    expect(await screen.findByText('ZZ-201-TEST-C')).toBeInTheDocument();
    expect(lastSearch).toContain('bom=11');
    expect(mockedApi.getBOM).toHaveBeenCalledWith(11);
  });

  it('lands on the new draft after a customer revision, and re-reads the part', async () => {
    mockUser = user('supervisor');
    const draft: BOM = { ...rev1, id: 12, status: 'draft', items: [line(3, 12, 'ZZ-201-TEST-C')] };
    mockedApi.createCustomerRevision.mockResolvedValue({
      part: { ...part, revision: '1' },
      part_id: 7,
      part_number: 'ZZ-100-TEST-A',
      previous_revision: '0',
      revision: '1',
      part_revision_id: 31,
      source_bom_id: 10,
      source_bom_revision: '0',
      new_bom_id: 12,
      copied_line_count: 1,
      carried_forward_entry_ids: [],
    });
    mockedApi.getBOM.mockImplementation(async (id: number) => (id === 12 ? draft : rev0));
    renderBomTab();

    fireEvent.click(await screen.findByRole('button', { name: 'New customer revision' }));
    fireEvent.change(screen.getByRole('textbox', { name: /^new revision/i }), { target: { value: '1' } });
    fireEvent.change(screen.getByRole('textbox', { name: /^reason/i }), {
      target: { value: 'Customer revised drawing' },
    });
    const callsBefore = mockedApi.getPart.mock.calls.length;
    fireEvent.click(screen.getByRole('button', { name: 'Record customer revision' }));

    await waitFor(() => expect(lastSearch).toContain('bom=12'));
    await waitFor(() => expect(mockedApi.getBOM).toHaveBeenCalledWith(12));
    expect(mockedApi.getPart.mock.calls.length).toBeGreaterThan(callsBefore);
  });

  it('returns to the active BOM after an activation', async () => {
    mockUser = user('manager');
    mockedApi.activateBOM.mockResolvedValue({
      bom_id: 11,
      part_id: 7,
      revision: '1',
      is_active: true,
      previous_bom_id: 10,
      previous_bom_revision: '0',
      backflush_armed_parts: [],
    });
    renderBomTab('?tab=bom&bom=11');
    await screen.findByText('ZZ-201-TEST-C');

    fireEvent.click(within(screen.getByTestId('bom-revision-11')).getByRole('button', { name: 'Activate' }));
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Activate' }));

    await waitFor(() => expect(mockedApi.activateBOM).toHaveBeenCalledWith(11));
    await waitFor(() => expect(lastSearch).not.toContain('bom='));
    expect(mockedApi.getPartBOMs.mock.calls.length).toBeGreaterThan(1);
  });
});

describe('PartDetail — the re-confirmation banner reads the page-wide count', () => {
  it('passes the part-wide needs_reconfirmation count to the Change Log tab', async () => {
    mockUser = user('manager');
    mockedApi.getPartChangeLog.mockResolvedValue({
      items: [],
      total: 0,
      status_counts: { needs_reconfirmation: 2, recorded: 1 },
    });
    renderBomTab('?tab=changes');
    expect(await screen.findByTestId('reconfirm-banner')).toHaveTextContent(
      '2 changes from an earlier revision need re-confirmation for Rev 0.'
    );
    // The checklist reads its rows only when opened.
    expect(mockedApi.getPartChangeLog).not.toHaveBeenCalledWith(
      7,
      expect.objectContaining({ status: ['needs_reconfirmation'] })
    );
  });

  it('shows no banner while nothing waits', async () => {
    mockUser = user('manager');
    mockedApi.getPartChangeLog.mockResolvedValue({ items: [], total: 0, status_counts: { recorded: 1 } });
    renderBomTab('?tab=changes');
    await waitFor(() => expect(mockedApi.getPartChangeLog.mock.calls.length).toBeGreaterThan(1));
    expect(screen.queryByTestId('reconfirm-banner')).not.toBeInTheDocument();
  });
});
