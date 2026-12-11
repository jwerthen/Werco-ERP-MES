/**
 * PartDetail — BOM revision picker URL state (Unit Change Log PR 7c).
 *
 * `?tab=bom&bom=<id>` shows that BOM revision of the part; picking the active revision drops
 * the param; a `bom` naming another part's BOM is ignored (the active BOM shows instead).
 * Fictitious data: ZZ-100-TEST-A rev 0 / rev 1, component ZZ-200-TEST-B.
 */
import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Routes, Route, useLocation } from 'react-router-dom';
import api from '../services/api';
import { ToastProvider } from '../components/ui/Toast';
import PartDetail from './PartDetail';
import { Part } from '../types';
import { BOM, BOMItem } from '../types/engineering';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    getPart: jest.fn(),
    getBOM: jest.fn(),
    getBOMByPart: jest.fn(),
    getBOMsForPart: jest.fn(),
    getPartBOMs: jest.fn(),
    exportBOM: jest.fn(),
    getRoutingByPart: jest.fn(),
    getPartReadiness: jest.fn(),
    getPartRevisions: jest.fn(),
    getPartChangeLog: jest.fn(),
    getDocuments: jest.fn(),
    getDocumentTypes: jest.fn(),
    getPartWhereUsed: jest.fn(),
    getWorkOrders: jest.fn(),
    getECOs: jest.fn(),
    getParts: jest.fn(),
    explodeBOM: jest.fn(),
  },
}));

jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({
    user: { id: 1, role: 'manager', is_superuser: false, engineering_authorized: false, is_active: true },
    isAuthenticated: true,
    isLoading: false,
  }),
}));

jest.mock('../hooks/usePermissions', () => ({
  usePermissions: () => ({ can: () => true }),
}));

const mockedApi = api as jest.Mocked<typeof api>;

const unit: Part = {
  id: 100,
  part_number: 'ZZ-100-TEST-A',
  name: 'Test Weldment',
  part_type: 'assembly',
  status: 'active',
  revision: '1',
  unit_of_measure: 'EA',
  is_critical: false,
  requires_inspection: false,
  backflush_components: false,
  is_active: true,
  standard_cost: 0,
  version: 1,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
};

const line = (bomId: number, qty: number): BOMItem => ({
  id: bomId * 10,
  bom_id: bomId,
  component_part_id: 200,
  item_number: 10,
  quantity: qty,
  item_type: 'make',
  line_type: 'component',
  unit_of_measure: 'EA',
  scrap_factor: 0,
  is_optional: false,
  is_alternate: false,
  find_number: '1',
  component_part: { id: 200, part_number: 'ZZ-200-TEST-B', name: 'Bracket', revision: 'A', part_type: 'manufactured' },
});

const rev0: BOM = {
  id: 31,
  part_id: 100,
  revision: '0',
  bom_type: 'standard',
  status: 'released',
  is_active: false,
  items: [line(31, 2)],
};
const rev1: BOM = {
  id: 32,
  part_id: 100,
  revision: '1',
  bom_type: 'standard',
  status: 'released',
  is_active: true,
  items: [line(32, 4)],
};
const foreign: BOM = { ...rev0, id: 99, part_id: 555 };

function LocationProbe() {
  const loc = useLocation();
  return <output data-testid="location">{loc.search}</output>;
}

const renderAt = (search: string) =>
  render(
    <MemoryRouter initialEntries={[`/parts/100${search}`]}>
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

const urlParam = (key: string) => new URLSearchParams(screen.getByTestId('location').textContent || '').get(key);

beforeEach(() => {
  jest.clearAllMocks();
  mockedApi.getPart.mockResolvedValue(unit);
  mockedApi.getBOMByPart.mockResolvedValue(rev1);
  mockedApi.getBOM.mockImplementation(
    async (id: number) => (({ 31: rev0, 32: rev1, 99: foreign }) as Record<number, BOM>)[id]
  );
  mockedApi.getBOMsForPart.mockResolvedValue([rev0, rev1]);
  mockedApi.getPartBOMs.mockResolvedValue([rev0, rev1]);
  mockedApi.getRoutingByPart.mockRejectedValue(new Error('none'));
  mockedApi.getPartReadiness.mockRejectedValue(new Error('none'));
  mockedApi.getPartRevisions.mockResolvedValue([]);
  mockedApi.getPartChangeLog.mockResolvedValue({ items: [], total: 0, status_counts: {} });
  mockedApi.getDocuments.mockResolvedValue([]);
  mockedApi.getDocumentTypes.mockResolvedValue([]);
  mockedApi.getWorkOrders.mockResolvedValue([]);
  mockedApi.getECOs.mockResolvedValue([]);
  mockedApi.getParts.mockResolvedValue([]);
});

it('shows the active BOM when no bom is in the URL', async () => {
  renderAt('?tab=bom');
  const picker = (await screen.findByLabelText('BOM revision')) as HTMLSelectElement;
  await waitFor(() => expect(picker.value).toBe(String(rev1.id)));
  expect(mockedApi.getBOM).not.toHaveBeenCalled();
});

it('shows the revision named by bom, and picking the active one drops the param', async () => {
  renderAt(`?tab=bom&bom=${rev0.id}`);
  expect(await screen.findByText(/which is not the active BOM/)).toBeInTheDocument();
  expect(mockedApi.getBOM).toHaveBeenCalledWith(rev0.id);
  const picker = screen.getByLabelText('BOM revision') as HTMLSelectElement;
  expect(picker.value).toBe(String(rev0.id));

  fireEvent.change(picker, { target: { value: String(rev1.id) } });
  await waitFor(() => expect(urlParam('bom')).toBeNull());
  await waitFor(() => expect(picker.value).toBe(String(rev1.id)));
  expect(urlParam('tab')).toBe('bom');
});

it('picking an inactive revision writes bom and loads that BOM', async () => {
  renderAt('?tab=bom');
  const picker = (await screen.findByLabelText('BOM revision')) as HTMLSelectElement;
  await waitFor(() => expect(picker.options).toHaveLength(2));
  fireEvent.change(picker, { target: { value: String(rev0.id) } });
  await waitFor(() => expect(urlParam('bom')).toBe(String(rev0.id)));
  await waitFor(() => expect(mockedApi.getBOM).toHaveBeenCalledWith(rev0.id));
  expect(await screen.findByText(/which is not the active BOM/)).toBeInTheDocument();
});

it("ignores a bom that names another part's BOM", async () => {
  renderAt(`?tab=bom&bom=${foreign.id}`);
  const picker = (await screen.findByLabelText('BOM revision')) as HTMLSelectElement;
  await waitFor(() => expect(picker.value).toBe(String(rev1.id)));
  expect(mockedApi.getBOMByPart).toHaveBeenCalledWith(100);
  expect(screen.queryByText(/which is not the active BOM/)).not.toBeInTheDocument();
});
