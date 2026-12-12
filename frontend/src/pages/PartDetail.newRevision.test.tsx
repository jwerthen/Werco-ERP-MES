/**
 * PartDetail — the New revision action (Unit Change Log PR 1) is gated on
 * `parts:revise` (admin / manager / platform admin), mirroring require_role([ADMIN, MANAGER])
 * on POST /parts/{id}/revision. A supervisor keeps Edit Part but gets no revision action,
 * because PUT /parts/{id} now refuses a changed revision.
 *
 * Engineering authorization (PR 2) widens the route to require_role_or_engineering: any role
 * holding the per-user grant gets the action too (canEngineer), and a deactivated grantee does not.
 */
import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter, Routes, Route } from 'react-router-dom';
import api from '../services/api';
import { ToastProvider } from '../components/ui/Toast';
import PartDetail from './PartDetail';
import { Part } from '../types';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    getPart: jest.fn(),
    getRevisionCarryPreview: jest.fn(),
    getBOMByPart: jest.fn(),
    // PR 7c: the BOM tab's revision picker lists the part's BOMs.
    getBOMsForPart: jest.fn(() => Promise.resolve([])),
    getRoutingByPart: jest.fn(),
    getPartReadiness: jest.fn(),
    updatePart: jest.fn(),
    getPartBackflushReadiness: jest.fn(),
    setPartBackflush: jest.fn(),
    bumpPartRevision: jest.fn(),
    getPartRevisions: jest.fn(),
  },
}));

let mockRole = 'admin';
let mockEngineering = false;
let mockActive = true;
jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({
    user: {
      id: 1,
      role: mockRole,
      is_superuser: false,
      engineering_authorized: mockEngineering,
      is_active: mockActive,
    },
    isAuthenticated: true,
    isLoading: false,
  }),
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
  part_number: 'UNIT-100-A',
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

const renderPage = () =>
  render(
    <MemoryRouter initialEntries={['/parts/7']}>
      <ToastProvider>
        <Routes>
          <Route path="/parts/:id" element={<PartDetail />} />
        </Routes>
      </ToastProvider>
    </MemoryRouter>
  );

beforeEach(() => {
  jest.clearAllMocks();
  mockedApi.getRevisionCarryPreview.mockResolvedValue(NO_CARRY);
  mockEngineering = false;
  mockActive = true;
  mockedApi.getPart.mockResolvedValue(part);
  mockedApi.getBOMByPart.mockRejectedValue(new Error('none'));
  mockedApi.getRoutingByPart.mockRejectedValue(new Error('none'));
  mockedApi.getPartReadiness.mockRejectedValue(new Error('none'));
  mockedApi.getPartRevisions.mockResolvedValue([]);
});

describe('PartDetail New revision action', () => {
  it('opens the revision dialog for a manager and refreshes the part after a bump', async () => {
    mockRole = 'manager';
    mockedApi.bumpPartRevision.mockResolvedValue({ ...part, revision: 'C', version: 2 });
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: /new revision/i }));
    fireEvent.change(screen.getByRole('textbox', { name: /^new revision/i }), { target: { value: 'C' } });
    fireEvent.change(screen.getByRole('textbox', { name: /^reason/i }), { target: { value: 'Customer ECN 3' } });
    mockedApi.getPart.mockResolvedValue({ ...part, revision: 'C', version: 2 });
    fireEvent.click(screen.getByRole('button', { name: /record revision/i }));

    await waitFor(() =>
      expect(mockedApi.bumpPartRevision).toHaveBeenCalledWith(7, { new_revision: 'C', reason: 'Customer ECN 3' })
    );
    await waitFor(() => expect(mockedApi.getPart).toHaveBeenCalledTimes(2));
    expect(await screen.findByText('Rev C')).toBeInTheDocument();
  });

  it('hides the action from a supervisor', async () => {
    mockRole = 'supervisor';
    renderPage();
    await screen.findByRole('button', { name: /edit part/i });
    expect(screen.queryByRole('button', { name: /new revision/i })).not.toBeInTheDocument();
  });

  it.each(['supervisor', 'operator', 'quality'])(
    'shows the action to a %s holding the Engineering grant',
    async role => {
      mockRole = role;
      mockEngineering = true;
      renderPage();
      expect(await screen.findByRole('button', { name: /new revision/i })).toBeInTheDocument();
    }
  );

  it('hides the action from a deactivated grantee', async () => {
    mockRole = 'supervisor';
    mockEngineering = true;
    mockActive = false;
    renderPage();
    await screen.findByRole('button', { name: /edit part/i });
    expect(screen.queryByRole('button', { name: /new revision/i })).not.toBeInTheDocument();
  });
});
