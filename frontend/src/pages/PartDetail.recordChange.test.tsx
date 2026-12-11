/**
 * PartDetail — "Record change" from a BOM row (Unit Change Log PR 4c).
 *
 * The action follows `canRecordPartChange` (Admin / Manager, or the Engineering grant on any
 * role); the page hosts the dialog and, on success, re-reads the part and its BOM. All data is
 * fictitious (unit TU-1000-A).
 */
import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Routes, Route } from 'react-router-dom';
import api from '../services/api';
import { ToastProvider } from '../components/ui/Toast';
import PartDetail from './PartDetail';
import { Part } from '../types';
import { BOM } from '../types/engineering';
import { makeEntry } from '../test-utils/partChangeFixtures';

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
    getPartChangeLog: jest.fn(),
    recordPartChangeFromBom: jest.fn(),
    getDocuments: jest.fn(),
    getDocumentTypes: jest.fn(),
    getPartWhereUsed: jest.fn(),
    getWorkOrders: jest.fn(),
    getECOs: jest.fn(),
    getParts: jest.fn(),
    explodeBOM: jest.fn(),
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

const unit: Part = {
  id: 1,
  part_number: 'TU-1000-A',
  name: 'Test Unit',
  part_type: 'assembly',
  status: 'active',
  revision: '0',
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

const component: Part = {
  ...unit,
  id: 129,
  part_number: 'TU-1000-A-29-2',
  name: 'Plate 29-2',
  part_type: 'manufactured',
};

const bom: BOM = {
  id: 10,
  part_id: 1,
  revision: 'A',
  bom_type: 'manufacturing',
  status: 'released',
  is_active: true,
  items: [
    {
      id: 29,
      bom_id: 10,
      component_part_id: 129,
      item_number: 29,
      quantity: 1,
      item_type: 'make',
      line_type: 'component',
      unit_of_measure: 'EA',
      scrap_factor: 0,
      is_optional: false,
      is_alternate: false,
      find_number: '29-2',
      component_part: {
        id: 129,
        part_number: 'TU-1000-A-29-2',
        name: 'Plate 29-2',
        revision: '0',
        part_type: 'manufactured',
      },
    },
  ],
};

const user = (role: string, engineering_authorized = false) => ({
  id: 1,
  role,
  is_superuser: false,
  engineering_authorized,
  is_active: true,
});

const renderBomTab = () =>
  render(
    <MemoryRouter initialEntries={['/parts/1?tab=bom']}>
      <ToastProvider>
        <Routes>
          <Route path="/parts/:id" element={<PartDetail />} />
        </Routes>
      </ToastProvider>
    </MemoryRouter>
  );

beforeEach(() => {
  jest.clearAllMocks();
  mockedApi.getPart.mockImplementation(async id => (id === 129 ? component : unit));
  mockedApi.getBOMByPart.mockResolvedValue(bom);
  mockedApi.getRoutingByPart.mockRejectedValue(new Error('none'));
  mockedApi.getPartReadiness.mockRejectedValue(new Error('none'));
  mockedApi.getPartRevisions.mockResolvedValue([]);
  mockedApi.getPartChangeLog.mockResolvedValue({ items: [], total: 0, status_counts: {} });
  mockedApi.getDocuments.mockResolvedValue([]);
  mockedApi.getDocumentTypes.mockResolvedValue([]);
  mockedApi.getPartWhereUsed.mockResolvedValue({ part_id: 129, part_number: 'TU-1000-A-29-2', used_in: [] });
  mockedApi.getWorkOrders.mockResolvedValue([]);
  mockedApi.getECOs.mockResolvedValue([]);
  mockedApi.getParts.mockResolvedValue([]);
});

describe('PartDetail — Record change from a BOM row', () => {
  it.each([
    ['admin', false],
    ['manager', false],
    ['operator', true],
  ])('offers it to a %s (engineering grant: %p) on a released BOM', async (role, grant) => {
    mockUser = user(role, grant);
    renderBomTab();
    expect(await screen.findByRole('button', { name: 'Record change for item 29-2' })).toBeInTheDocument();
  });

  it.each(['supervisor', 'quality', 'viewer'])('hides it from a %s without the grant', async role => {
    mockUser = user(role);
    renderBomTab();
    await screen.findByText('TU-1000-A-29-2');
    expect(screen.queryByRole('button', { name: /record change/i })).not.toBeInTheDocument();
  });

  it('opens the dialog on that line and re-reads the part and BOM after a save', async () => {
    mockUser = user('manager');
    mockedApi.recordPartChangeFromBom.mockResolvedValue(makeEntry({ label: 'CL-0042' }));
    renderBomTab();
    fireEvent.click(await screen.findByRole('button', { name: 'Record change for item 29-2' }));
    const dialog = screen.getByRole('dialog', { name: 'Record engineering change' });
    expect(within(dialog).getByLabelText('BOM item')).toHaveTextContent('TU-1000-A-29-2');
    await waitFor(() => expect(within(dialog).getByRole('combobox', { name: /^work order/i })).not.toBeDisabled());
    fireEvent.change(within(dialog).getByRole('textbox', { name: /^summary/i }), { target: { value: 'Widen slot' } });
    fireEvent.change(within(dialog).getByRole('textbox', { name: /^what changed/i }), { target: { value: 'x' } });
    const partReads = mockedApi.getPart.mock.calls.filter(([id]) => id === 1).length;
    const bomReads = mockedApi.getBOMByPart.mock.calls.length;
    fireEvent.click(within(dialog).getByRole('button', { name: 'Record change' }));
    await waitFor(() =>
      expect(screen.queryByRole('dialog', { name: 'Record engineering change' })).not.toBeInTheDocument()
    );
    expect(mockedApi.recordPartChangeFromBom).toHaveBeenCalledWith(1, expect.objectContaining({ bom_item_id: 29 }));
    await waitFor(() => expect(mockedApi.getPart.mock.calls.filter(([id]) => id === 1).length).toBe(partReads + 1));
    expect(mockedApi.getBOMByPart.mock.calls.length).toBe(bomReads + 1);
    expect(await screen.findByText('CL-0042 recorded')).toBeInTheDocument();
  });
});
