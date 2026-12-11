/**
 * PartDetail — the History tab (Unit Change Log PR 3c).
 *
 * - Visible to anyone who can open the part (owner decision 2026-12-10): no role gate.
 * - Lazy like the other 3a tabs: GET /parts/{id}/history only once the tab is opened.
 * - A real tabpanel labelled by its tab.
 * - `history_*` filter params round-trip and keep `tab=history` and `?document=`.
 */
import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter, Routes, Route, useLocation, useNavigate } from 'react-router-dom';
import api from '../services/api';
import { ToastProvider } from '../components/ui/Toast';
import PartDetail from './PartDetail';
import { Part } from '../types';
import type { Permission } from '../utils/permissions';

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
    getPartHistory: jest.fn(),
  },
}));

jest.mock('../components/operations/DocumentDetail', () => ({
  __esModule: true,
  default: ({ id }: { id: number }) => <div data-testid="document-detail">Document detail {id}</div>,
}));

let mockRole = 'manager';
jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({
    user: { id: 1, role: mockRole, is_superuser: false, engineering_authorized: false, is_active: true },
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

beforeEach(() => {
  jest.clearAllMocks();
  mockDenied = [];
  mockRole = 'manager';
  mockedApi.getPart.mockResolvedValue(part);
  mockedApi.getBOMByPart.mockRejectedValue(new Error('none'));
  mockedApi.getRoutingByPart.mockRejectedValue(new Error('none'));
  mockedApi.getPartReadiness.mockRejectedValue(new Error('none'));
  mockedApi.getPartRevisions.mockResolvedValue([]);
  mockedApi.getPartWhereUsed.mockResolvedValue({ part_id: 7, part_number: 'ACME-100', used_in: [] });
  mockedApi.getWorkOrders.mockResolvedValue([]);
  mockedApi.getECOs.mockResolvedValue([]);
  mockedApi.getPartHistory.mockResolvedValue({
    items: [
      {
        id: 'audit:31',
        occurred_at: '2026-09-07T15:00:00Z',
        category: 'part',
        evidence: 'audit',
        title: 'Part updated',
        detail: 'Updated name',
        actor_id: 4,
        actor_name: 'Robin Example',
        source_label: 'Part',
        source_url: '/parts/7?tab=history#event-audit:31',
      },
    ],
    next_cursor: null,
    coverage: 'Audited changes; field names only.',
  });
});

describe('PartDetail History tab', () => {
  it.each(['operator', 'viewer', 'shipping', 'quality', 'admin'])('is offered to the %s role', async role => {
    mockRole = role;
    renderPage();
    expect(await screen.findByRole('tab', { name: /history/i })).toBeInTheDocument();
  });

  it('reads nothing until opened, then renders a labelled tabpanel from getPartHistory', async () => {
    renderPage();
    const tab = await screen.findByRole('tab', { name: /history/i });
    expect(mockedApi.getPartHistory).not.toHaveBeenCalled();
    fireEvent.click(tab);
    expect(await screen.findByText('Part updated')).toBeInTheDocument();
    expect(screen.getByText('Updated name')).toBeInTheDocument();
    expect(mockedApi.getPartHistory).toHaveBeenCalledTimes(1);
    expect(mockedApi.getPartHistory).toHaveBeenCalledWith(7, expect.objectContaining({ cursor: undefined }));
    const panel = screen.getByRole('tabpanel');
    expect(tab).toHaveAttribute('aria-controls', panel.id);
    expect(panel).toHaveAttribute('aria-labelledby', tab.id);
    expect(panel).toHaveAccessibleName(/history/i);

    // Kept for the part: leaving and coming back does not re-read.
    fireEvent.click(screen.getByRole('tab', { name: /overview/i }));
    fireEvent.click(screen.getByRole('tab', { name: /history/i }));
    expect(mockedApi.getPartHistory).toHaveBeenCalledTimes(1);
  });

  it('round-trips history_* filters and keeps tab=history and ?document=', async () => {
    renderPage(['/parts/7?tab=history&document=42&history_category=bom']);
    await screen.findByText('Part updated');
    expect(mockedApi.getPartHistory).toHaveBeenCalledWith(7, expect.objectContaining({ category: 'bom' }));
    fireEvent.change(screen.getByLabelText('Events'), { target: { value: 'document' } });
    fireEvent.click(await screen.findByRole('button', { name: 'Robin Example' }));
    await waitFor(() =>
      expect(mockedApi.getPartHistory).toHaveBeenLastCalledWith(
        7,
        expect.objectContaining({ category: 'document', actor_id: 4 })
      )
    );
    const params = new URLSearchParams(screen.getByTestId('search').textContent || '');
    expect(params.get('tab')).toBe('history');
    expect(params.get('document')).toBe('42');
    expect(params.get('history_category')).toBe('document');
    expect(params.get('history_actor')).toBe('4');
    expect(screen.getByTestId('document-detail')).toHaveTextContent('Document detail 42');
  });

  it('keeps the History page when switching tabs away and back', async () => {
    mockedApi.getPartHistory.mockResolvedValueOnce({
      items: [
        {
          id: 'audit:40',
          occurred_at: '2026-09-08T15:00:00Z',
          category: 'bom',
          evidence: 'audit',
          title: 'BOM released',
          detail: null,
          actor_id: null,
          actor_name: null,
          source_label: 'BOM',
          source_url: '/parts/7?tab=history#event-audit:40',
        },
      ],
      next_cursor: 'c2',
      coverage: '',
    });
    renderPage(['/parts/7?tab=history']);
    await screen.findByText('BOM released');
    fireEvent.click(screen.getByRole('button', { name: 'Older events' }));
    await screen.findByText('Part updated');
    expect(screen.getByText('Page 2')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('tab', { name: /revisions/i }));
    await screen.findByText(/no revision changes recorded yet/i);
    fireEvent.click(screen.getByRole('tab', { name: /history/i }));
    expect(screen.getByText('Page 2')).toBeInTheDocument();
    expect(mockedApi.getPartHistory).toHaveBeenCalledTimes(2);
  });
});
