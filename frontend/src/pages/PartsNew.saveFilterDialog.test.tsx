/**
 * Parts (PartsNew) — naming a saved filter now goes through the shared
 * InputDialog instead of the native window.prompt().
 *
 * Covers: "Save Filter" opens the dialog, submit persists the filter under the
 * entered trimmed name (localStorage + the Saved chip row render it), and
 * cancel persists nothing.
 */

import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import api from '../services/api';
import { Part } from '../types';
import PartsNew from './PartsNew';
let mockRole = 'admin';
let mockEngineering = false;
import { ToastProvider } from '../components/ui';

// PartsNew reads the signed-in role to decide whether to offer "New Part"
// (POST /parts is admin/manager/supervisor). This suite is about the saved-filter
// dialog, so it just needs a role that renders the page normally.
jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({
    user: { id: 1, role: mockRole, is_superuser: false, engineering_authorized: mockEngineering, is_active: true },
    isAuthenticated: true,
    isLoading: false,
  }),
}));

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    listWorkspaceRecords: jest.fn(), saveWorkspaceRecord: jest.fn(), listTeamWorkspaceRecords: jest.fn(),
    getParts: jest.fn(),
    getBOMs: jest.fn(),
    getCustomerNames: jest.fn(),
    createPart: jest.fn(),
    deletePart: jest.fn(),
    uploadDocument: jest.fn(),
  },
}));

const mockedApi = api as jest.Mocked<typeof api>;

const SAVED_FILTERS_KEY = 'werco.parts.savedFilters.v1';

function renderParts() {
  return render(
    <ToastProvider>
      <MemoryRouter initialEntries={['/parts?view=all']}>
        <PartsNew />
      </MemoryRouter>
    </ToastProvider>
  );
}

async function openSaveFilterDialog() {
  renderParts();
  fireEvent.click(await screen.findByRole('button', { name: /save on device/i }));
  return await screen.findByRole('dialog');
}

beforeEach(() => {
  mockRole = 'admin';
  mockEngineering = false;
  jest.clearAllMocks();
  window.localStorage.clear();
  sessionStorage.clear();
  mockedApi.listWorkspaceRecords.mockResolvedValue([]);
  mockedApi.listTeamWorkspaceRecords.mockResolvedValue({ items: [], can_manage: true });
  mockedApi.getParts.mockResolvedValue([]);
  mockedApi.getBOMs.mockResolvedValue([]);
  mockedApi.getCustomerNames.mockResolvedValue([]);
});

it('states the hidden component count quietly in the Show group, not in a banner', async () => {
  mockedApi.getParts.mockResolvedValue([
    { id: 1, part_number: 'ASM-1', name: 'Assembly', part_type: 'assembly', status: 'active' },
    { id: 2, part_number: 'CMP-2', name: 'Component', part_type: 'manufactured', status: 'active' },
    { id: 3, part_number: 'CMP-3', name: 'Component', part_type: 'manufactured', status: 'active' },
  ] as Part[]);
  mockedApi.getBOMs.mockResolvedValue([{ part_id: 1, items: [{ component_part_id: 2 }, { component_part_id: 3 }] }] as any);
  renderParts();
  expect(await screen.findByRole('heading', { name: 'Parts & Assemblies', level: 1 })).toBeInTheDocument();
  expect(await screen.findByText('2 components shown under their assemblies')).toBeInTheDocument();
  expect(screen.queryByText(/are hidden under assembly rows/)).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('radio', { name: 'Every part' }));
  expect(screen.getByText('2 components also listed on their own')).toBeInTheDocument();
  // One load for the whole catalog: Show is a client-side filter, not a refetch.
  expect(mockedApi.getParts).toHaveBeenCalledTimes(1);
  expect(mockedApi.getParts).toHaveBeenCalledWith({ include_bom_components: true });
});

describe('PartsNew save-filter InputDialog', () => {
  it('opens the naming dialog without persisting anything', async () => {
    await openSaveFilterDialog();

    expect(screen.getByText('Save Parts Filter')).toBeInTheDocument();
    expect(screen.getByLabelText(/filter name/i)).toHaveValue('Parts filter');
    expect(window.localStorage.getItem(SAVED_FILTERS_KEY)).toBeNull();
  });

  it('submit persists the filter under the entered trimmed name and closes', async () => {
    await openSaveFilterDialog();

    fireEvent.change(screen.getByLabelText(/filter name/i), { target: { value: '  Critical turned parts  ' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());

    const stored = JSON.parse(window.localStorage.getItem(SAVED_FILTERS_KEY) ?? '[]');
    expect(stored).toHaveLength(1);
    expect(stored[0].name).toBe('Critical turned parts');

    // The rail's device list renders the new filter (exact name — its delete
    // button is named "Delete Critical turned parts").
    expect(await screen.findByRole('button', { name: 'Critical turned parts' })).toBeInTheDocument();
  });

  it('cancel closes the dialog and persists nothing', async () => {
    await openSaveFilterDialog();

    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));

    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(window.localStorage.getItem(SAVED_FILTERS_KEY)).toBeNull();
  });
});


test('legacy device filter imports privately, migrated to the current shape, and remains on the device', async () => {
  sessionStorage.setItem('user', JSON.stringify({ id: 1, company_id: 1 }));
  const legacy = { id: 'old', name: 'Device fixture', search: 'legacy search', typeFilter: 'manufactured', statusFilter: 'active', showBOMComponents: true, viewMode: 'grid', createdAt: '2026-01-01' };
  localStorage.setItem(SAVED_FILTERS_KEY, JSON.stringify([legacy]));
  mockedApi.saveWorkspaceRecord.mockImplementation(async (namespace, key, value) => ({ namespace, key, ...value, version: 1, updated_at: '2026-09-07' }));
  renderParts();
  const button = await screen.findByRole('button', { name: 'Import Device fixture into my private views' });
  await waitFor(() => expect(button).toBeEnabled());
  fireEvent.click(button);
  await waitFor(() => expect(mockedApi.saveWorkspaceRecord).toHaveBeenCalledWith('parts', expect.any(String), expect.objectContaining({ kind: 'view', data: expect.objectContaining({ filters: { search: 'legacy search', types: 'manufactured', statuses: 'active', flags: '', show: 'all', groupBy: 'none' } }) })));
  expect(JSON.parse(localStorage.getItem(SAVED_FILTERS_KEY)!)).toEqual([legacy]);
  sessionStorage.clear();
});


test('applying saved Parts views filters client-side, keeps the selector, and never refetches', async () => {
  sessionStorage.setItem('user', JSON.stringify({ id: 1, company_id: 1 }));
  // Both views use the legacy single-select shape and must still apply.
  const saved = (key: string, type: string) => ({ namespace: 'parts', key, kind: 'view' as const, name: key, version: 1, updated_at: '2026-09-07', data: { table: 'catalog', layout: {}, filters: { typeFilter: type, search: '', statusFilter: '', showBOMComponents: '1', viewMode: 'grid' } } });
  mockedApi.listWorkspaceRecords.mockResolvedValue([saved('Assembly view', 'assembly'), saved('Made view', 'manufactured')]);
  mockedApi.getParts.mockResolvedValue([
    { id: 90, part_number: 'MADE-LATEST', name: 'Manufactured fixture', part_type: 'manufactured', status: 'active', revision: 'A', standard_cost: 0 },
    { id: 91, part_number: 'ASM-FIXTURE', name: 'Assembly fixture', part_type: 'assembly', status: 'active', revision: 'A', standard_cost: 0 },
  ] as Part[]);
  renderParts();
  const selector = await screen.findByRole('combobox', { name: 'Saved views' });
  await waitFor(() => expect(selector).toBeEnabled());
  fireEvent.change(selector, { target: { value: 'Assembly view' } });
  fireEvent.click(screen.getByRole('button', { name: 'Apply view' }));
  await waitFor(() => expect(screen.queryByText('MADE-LATEST')).not.toBeInTheDocument());
  expect(screen.getByText('ASM-FIXTURE')).toBeInTheDocument();
  expect(screen.getByRole('checkbox', { name: /^Assembly/ })).toBeChecked();
  expect(screen.getByRole('radio', { name: 'Every part' })).toBeChecked();
  expect(selector).toHaveValue('Assembly view');
  fireEvent.change(selector, { target: { value: 'Made view' } });
  fireEvent.click(screen.getByRole('button', { name: 'Apply view' }));
  await screen.findByText('MADE-LATEST');
  expect(screen.queryByText('ASM-FIXTURE')).not.toBeInTheDocument();
  expect(selector).toHaveValue('Made view');
  expect(mockedApi.getParts).toHaveBeenCalledTimes(1);
  sessionStorage.clear();
});


it('a supervisor can open part creation without a controlled drawing upload', async () => {
  mockRole = 'supervisor';
  renderParts();
  fireEvent.click((await screen.findAllByRole('button', { name: /new part/i }))[0]);
  expect(await screen.findByLabelText(/^Part Number/)).toBeInTheDocument();
  expect(screen.queryByLabelText('Drawing PDF')).not.toBeInTheDocument();
  expect(mockedApi.uploadDocument).not.toHaveBeenCalled();
});

it('a supervisor holding the Engineering grant is offered the drawing PDF upload', async () => {
  // POST /documents/upload is require_role_or_engineering(Admin/Manager/Quality).
  mockRole = 'supervisor';
  mockEngineering = true;
  renderParts();
  fireEvent.click((await screen.findAllByRole('button', { name: /new part/i }))[0]);
  expect(await screen.findByLabelText(/^Part Number/)).toBeInTheDocument();
  expect(screen.getByLabelText('Drawing PDF')).toBeInTheDocument();
});
