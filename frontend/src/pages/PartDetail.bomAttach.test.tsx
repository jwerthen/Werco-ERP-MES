/**
 * PartDetail — wiring of the BOM tab's "Attach files to BOM" (Unit Change Log PR 3d).
 *
 * The button follows `canUploadDocuments` (role, or the company-wide Engineering grant), the
 * same gate as the Documents tab's upload. All data is fictitious.
 */
import React from 'react';
import { render, screen } from '@testing-library/react';
import { MemoryRouter, Routes, Route } from 'react-router-dom';
import api from '../services/api';
import { ToastProvider } from '../components/ui/Toast';
import PartDetail from './PartDetail';
import { Part } from '../types';
import { BOM } from '../types/engineering';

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

const part: Part = {
  id: 7,
  part_number: 'ACME-100',
  name: 'Frame',
  part_type: 'assembly',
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

const bom: BOM = {
  id: 10,
  part_id: 7,
  revision: 'A',
  bom_type: 'manufacturing',
  status: 'released',
  is_active: true,
  items: [
    {
      id: 1,
      bom_id: 10,
      component_part_id: 101,
      item_number: 10,
      quantity: 1,
      item_type: 'make',
      line_type: 'component',
      unit_of_measure: 'EA',
      scrap_factor: 0,
      is_optional: false,
      is_alternate: false,
      find_number: '10',
      component_part: { id: 101, part_number: 'WP-1001', name: 'Base', revision: 'A', part_type: 'manufactured' },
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
    <MemoryRouter initialEntries={['/parts/7?tab=bom']}>
      <ToastProvider>
        <Routes>
          <Route path="/parts/:id" element={<PartDetail />} />
        </Routes>
      </ToastProvider>
    </MemoryRouter>
  );

beforeEach(() => {
  jest.clearAllMocks();
  mockedApi.getPart.mockResolvedValue(part);
  mockedApi.getBOMByPart.mockResolvedValue(bom);
  mockedApi.getRoutingByPart.mockRejectedValue(new Error('none'));
  mockedApi.getPartReadiness.mockRejectedValue(new Error('none'));
  mockedApi.getPartRevisions.mockResolvedValue([]);
  mockedApi.getDocuments.mockResolvedValue([]);
  mockedApi.getDocumentTypes.mockResolvedValue([]);
  mockedApi.getPartWhereUsed.mockResolvedValue({ part_id: 7, part_number: 'ACME-100', used_in: [] });
  mockedApi.getWorkOrders.mockResolvedValue([]);
  mockedApi.getECOs.mockResolvedValue([]);
  mockedApi.getParts.mockResolvedValue([]);
});

describe('PartDetail — Attach files to BOM gate', () => {
  it.each([
    ['manager', false],
    ['quality', false],
    ['operator', true],
  ])('shows the button to a %s (engineering grant: %p)', async (role, grant) => {
    mockUser = user(role, grant);
    renderBomTab();
    expect(await screen.findByRole('button', { name: 'Attach files to BOM' })).toBeInTheDocument();
  });

  it.each(['operator', 'supervisor', 'viewer'])('hides the button from a %s without the grant', async role => {
    mockUser = user(role);
    renderBomTab();
    await screen.findByText('WP-1001');
    expect(screen.queryByRole('button', { name: 'Attach files to BOM' })).not.toBeInTheDocument();
  });
});
