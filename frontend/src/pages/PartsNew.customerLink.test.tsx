/**
 * PartsNew (New Part modal) — customer link on create (Unit Change Log PR 1).
 *
 * Picking a customer from the typeahead sends its `customer_id`; typing free text clears the
 * link, so the create payload carries no `customer_id` and the name stays unlinked text.
 */
import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import api from '../services/api';
import { Part } from '../types';
import PartsNew from './PartsNew';
import { ToastProvider } from '../components/ui';

jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({
    user: { id: 1, role: 'admin', is_superuser: false },
    isAuthenticated: true,
    isLoading: false,
  }),
}));

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    listWorkspaceRecords: jest.fn(),
    saveWorkspaceRecord: jest.fn(),
    listTeamWorkspaceRecords: jest.fn(),
    getParts: jest.fn(),
    getBOMs: jest.fn(),
    getCustomerNames: jest.fn(),
    createPart: jest.fn(),
    deletePart: jest.fn(),
    uploadDocument: jest.fn(),
  },
}));

const mockedApi = api as jest.Mocked<typeof api>;

const created: Part = {
  id: 42,
  version: 1,
  part_number: 'UNIT-200-B',
  revision: 'A',
  name: 'Gusset',
  part_type: 'manufactured',
  unit_of_measure: 'EA',
  standard_cost: 0,
  is_critical: false,
  requires_inspection: true,
  backflush_components: false,
  is_active: true,
  status: 'active',
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
};

const renderParts = () =>
  render(
    <ToastProvider>
      <MemoryRouter initialEntries={['/parts']}>
        <Routes>
          <Route path="/parts" element={<PartsNew />} />
          <Route path="/parts/:id" element={<div>part detail page</div>} />
        </Routes>
      </MemoryRouter>
    </ToastProvider>
  );

const openAndFill = async () => {
  renderParts();
  fireEvent.click(await screen.findByRole('button', { name: /new part/i }));
  const dialog = await screen.findByRole('dialog');
  fireEvent.change(within(dialog).getByLabelText(/^part number/i), { target: { value: 'UNIT-200-B' } });
  fireEvent.change(within(dialog).getByLabelText(/^name/i), { target: { value: 'Gusset' } });
  return dialog;
};

const customerInput = (dialog: HTMLElement) => within(dialog).getByRole('combobox', { name: /^customer$/i });

beforeEach(() => {
  jest.clearAllMocks();
  window.localStorage.clear();
  sessionStorage.clear();
  mockedApi.listWorkspaceRecords.mockResolvedValue([]);
  mockedApi.listTeamWorkspaceRecords.mockResolvedValue({ items: [], can_manage: true });
  mockedApi.getParts.mockResolvedValue([]);
  mockedApi.getBOMs.mockResolvedValue([]);
  mockedApi.getCustomerNames.mockResolvedValue([
    { id: 11, name: 'ACME Aero' },
    { id: 12, name: 'Globex Fabrication' },
  ]);
  mockedApi.createPart.mockResolvedValue(created);
});

describe('PartsNew customer link', () => {
  it('sends customer_id when a customer is picked from the list', async () => {
    const dialog = await openAndFill();
    await waitFor(() => expect(mockedApi.getCustomerNames).toHaveBeenCalled());
    const input = customerInput(dialog);
    fireEvent.focus(input);
    fireEvent.change(input, { target: { value: 'ACME' } });
    fireEvent.mouseDown(await within(dialog).findByRole('option', { name: 'ACME Aero' }));
    expect(within(dialog).getByText(/linked to customer record/i)).toBeInTheDocument();

    fireEvent.click(within(dialog).getByRole('button', { name: /create part/i }));
    await waitFor(() => expect(mockedApi.createPart).toHaveBeenCalledTimes(1));
    expect(mockedApi.createPart.mock.calls[0][0]).toMatchObject({ customer_id: 11, customer_name: 'ACME Aero' });
  });

  it('drops the link when the name is edited after picking, and sends no customer_id', async () => {
    const dialog = await openAndFill();
    await waitFor(() => expect(mockedApi.getCustomerNames).toHaveBeenCalled());
    const input = customerInput(dialog);
    fireEvent.focus(input);
    fireEvent.change(input, { target: { value: 'ACME' } });
    fireEvent.mouseDown(await within(dialog).findByRole('option', { name: 'ACME Aero' }));
    fireEvent.change(input, { target: { value: 'ACME Aero West' } });
    expect(within(dialog).getByText(/free text, not linked/i)).toBeInTheDocument();

    fireEvent.click(within(dialog).getByRole('button', { name: /create part/i }));
    await waitFor(() => expect(mockedApi.createPart).toHaveBeenCalledTimes(1));
    const payload = mockedApi.createPart.mock.calls[0][0];
    expect(payload).not.toHaveProperty('customer_id');
    expect(payload.customer_name).toBe('ACME Aero West');
  });
});
