/**
 * EngineeringChanges — every ECO write (create, submit, approve, reject, implement, complete) is
 * require_role_or_engineering([ADMIN, MANAGER]) server-side. The page used to render every
 * workflow button to every role, so a Supervisor or Operator saw buttons that only 403'd. These
 * tests pin the client gate to canEngineer: Admin / Manager / platform admin by role, or any role
 * holding the per-user Engineering grant.
 */
import React from 'react';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import EngineeringChanges from './EngineeringChanges';
import api from '../services/api';
import { ToastProvider } from '../components/ui';
import type { UserRole } from '../types';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    getECOs: jest.fn(),
    getECODashboard: jest.fn(),
    createECO: jest.fn(),
    getParts: jest.fn(),
  },
}));

let mockRole: UserRole = 'viewer';
let mockEngineering = false;
jest.mock('../hooks/usePermissions', () => ({
  usePermissions: () => ({ role: mockRole, isSuperuser: false, engineeringAuthorized: mockEngineering }),
}));

const mockApi = api as jest.Mocked<typeof api>;

const eco = (id: number, status: string) => ({
  id,
  eco_number: `ECO-00${id}`,
  title: `Change ${id}`,
  eco_type: 'design_change',
  priority: 'medium',
  status,
  requester: { id: 1, first_name: 'Pat', last_name: 'Example' },
  created_at: '2026-12-01T12:00:00Z',
});

const renderPage = () =>
  render(
    <ToastProvider>
      <MemoryRouter>
        <EngineeringChanges />
      </MemoryRouter>
    </ToastProvider>
  );

beforeEach(() => {
  jest.clearAllMocks();
  mockRole = 'viewer';
  mockEngineering = false;
  mockApi.getECOs.mockResolvedValue([
    eco(1, 'draft'),
    eco(2, 'submitted'),
    eco(3, 'approved'),
    eco(4, 'in_implementation'),
  ]);
  mockApi.getECODashboard.mockResolvedValue({
    total_active: 4,
    pending_approval: 1,
    in_implementation: 1,
    completed_this_month: 0,
  });
  mockApi.getParts.mockResolvedValue([]);
});

const WRITE_BUTTONS = [/new eco/i, /^submit$/i, /^approve$/i, /^reject$/i, /^implement$/i, /^complete$/i];

describe('EngineeringChanges write gating', () => {
  it.each<UserRole>(['admin', 'manager', 'platform_admin'])('%s sees every workflow button by role', async role => {
    mockRole = role;
    renderPage();
    for (const name of WRITE_BUTTONS)
      expect((await screen.findAllByRole('button', { name })).length).toBeGreaterThan(0);
  });

  it.each<UserRole>(['supervisor', 'operator', 'quality', 'viewer'])(
    '%s without the grant sees the list but no write buttons',
    async role => {
      mockRole = role;
      renderPage();
      expect((await screen.findAllByText('ECO-001')).length).toBeGreaterThan(0);
      for (const name of WRITE_BUTTONS) expect(screen.queryByRole('button', { name })).not.toBeInTheDocument();
    }
  );

  it.each<UserRole>(['supervisor', 'operator', 'quality'])('%s holding the Engineering grant sees them', async role => {
    mockRole = role;
    mockEngineering = true;
    renderPage();
    for (const name of WRITE_BUTTONS)
      expect((await screen.findAllByRole('button', { name })).length).toBeGreaterThan(0);
  });

  it('the empty state offers New ECO only to someone who can write', async () => {
    mockApi.getECOs.mockResolvedValue([]);
    mockRole = 'supervisor';
    renderPage();
    expect((await screen.findAllByText('No engineering change orders')).length).toBeGreaterThan(0);
    expect(screen.queryByRole('button', { name: /new eco/i })).not.toBeInTheDocument();
  });
});
