/**
 * PartEdit — Unit Change Log PR 1.
 *
 *  - Revision is READ-ONLY: PUT /parts/{id} 409s a changed revision (the door is
 *    POST /parts/{id}/revision), but an unchanged one passes, so the form still sends
 *    the stored value untouched.
 *  - Customer is a picker over live customers that sets customer_id (and mirrors the
 *    record's name so the body never disagrees); customer_id is sent only when changed.
 */
import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import PartEdit from './PartEdit';
import api from '../services/api';
import { ToastProvider } from '../components/ui';
import { Part } from '../types';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: { getPart: jest.fn(), updatePart: jest.fn(), getCustomerNames: jest.fn() },
}));

const mockApi = api as jest.Mocked<typeof api>;

const part = (overrides: Partial<Part> = {}): Part => ({
  id: 501,
  version: 3,
  part_number: 'UNIT-100-A',
  revision: 'B',
  name: 'Bracket',
  part_type: 'manufactured',
  unit_of_measure: 'EA',
  standard_cost: 0,
  is_critical: false,
  requires_inspection: true,
  backflush_components: false,
  is_active: true,
  status: 'active',
  customer_name: 'Legacy Free Text Co',
  customer_id: null,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
  ...overrides,
});

const renderEdit = () =>
  render(
    <ToastProvider>
      <MemoryRouter initialEntries={['/parts/501/edit']}>
        <Routes>
          <Route path="/parts/:id/edit" element={<PartEdit />} />
          <Route path="/parts/:id" element={<div>part detail</div>} />
        </Routes>
      </MemoryRouter>
    </ToastProvider>
  );

const save = () => fireEvent.click(screen.getByRole('button', { name: /save changes/i }));

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.updatePart.mockResolvedValue(part());
  mockApi.getCustomerNames.mockResolvedValue([
    { id: 11, name: 'ACME Aero' },
    { id: 12, name: 'Globex Fabrication' },
  ]);
});

describe('PartEdit revision field', () => {
  it('is read-only and still sends the stored revision unchanged', async () => {
    mockApi.getPart.mockResolvedValue(part());
    renderEdit();
    const revision = (await screen.findByDisplayValue('B')) as HTMLInputElement;
    expect(revision.readOnly).toBe(true);
    expect(screen.getByText(/new revision on the part page/i)).toBeInTheDocument();

    fireEvent.change(screen.getByDisplayValue('Bracket'), { target: { value: 'Bracket 2' } });
    save();
    await waitFor(() => expect(mockApi.updatePart).toHaveBeenCalled());
    const payload = mockApi.updatePart.mock.calls[0][1];
    expect(payload.revision).toBe('B');
    expect(payload).not.toHaveProperty('customer_id');
  });
});

describe('PartEdit customer link', () => {
  it('shows an unlinked legacy name as free text', async () => {
    mockApi.getPart.mockResolvedValue(part());
    renderEdit();
    expect(await screen.findByText(/not linked \(free text: legacy free text co\)/i)).toBeInTheDocument();
  });

  it('links a picked customer: sends customer_id and the record name', async () => {
    mockApi.getPart.mockResolvedValue(part());
    renderEdit();
    await screen.findByDisplayValue('Bracket');
    await waitFor(() => expect(mockApi.getCustomerNames).toHaveBeenCalled());

    const combo = screen.getByRole('combobox', { name: /customer/i });
    fireEvent.focus(combo);
    fireEvent.change(combo, { target: { value: 'ACME' } });
    fireEvent.click(await screen.findByRole('option', { name: /ACME Aero/ }));

    save();
    await waitFor(() => expect(mockApi.updatePart).toHaveBeenCalled());
    expect(mockApi.updatePart.mock.calls[0][1]).toMatchObject({ customer_id: 11, customer_name: 'ACME Aero' });
  });

  it('unlinks with an explicit customer_id null and keeps the name as free text', async () => {
    mockApi.getPart.mockResolvedValue(part({ customer_id: 12, customer_name: 'Globex Fabrication' }));
    renderEdit();
    await screen.findByDisplayValue('Bracket');
    fireEvent.click(screen.getByRole('button', { name: /clear selection/i }));
    expect(await screen.findByText(/not linked \(free text: globex fabrication\)/i)).toBeInTheDocument();

    save();
    await waitFor(() => expect(mockApi.updatePart).toHaveBeenCalled());
    const payload = mockApi.updatePart.mock.calls[0][1];
    expect(payload).toHaveProperty('customer_id', null);
    expect(payload.customer_name).toBe('Globex Fabrication');
  });

  it('omits customer_id when an already-linked part is saved untouched', async () => {
    mockApi.getPart.mockResolvedValue(part({ customer_id: 12, customer_name: 'Globex Fabrication' }));
    renderEdit();
    await screen.findByDisplayValue('Bracket');
    save();
    await waitFor(() => expect(mockApi.updatePart).toHaveBeenCalled());
    expect(mockApi.updatePart.mock.calls[0][1]).not.toHaveProperty('customer_id');
  });
});
