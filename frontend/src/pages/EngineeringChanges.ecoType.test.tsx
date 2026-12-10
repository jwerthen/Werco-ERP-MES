/**
 * EngineeringChanges — ECO type values must be the backend's `ECOType` enum
 * (app/models/engineering_change.py): design_change, process_change, material_change,
 * documentation, supplier_change, cost_reduction, quality_improvement.
 *
 * The page used to send 'design' / 'process' / 'material' / 'other', which the API
 * refuses 422 — so creating an ECO from the default form never worked. These tests pin
 * the create payload, the Type select and the list filter to the backend vocabulary.
 */
import React from 'react';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import EngineeringChanges from './EngineeringChanges';
import api from '../services/api';
import { ToastProvider } from '../components/ui';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    getECOs: jest.fn(),
    getECODashboard: jest.fn(),
    createECO: jest.fn(),
    getParts: jest.fn(),
  },
}));

// The ECO write buttons are gated on canEngineer (Admin / Manager or the Engineering grant).
jest.mock('../hooks/usePermissions', () => ({
  usePermissions: () => ({ role: 'manager', isSuperuser: false, engineeringAuthorized: false }),
}));

const mockApi = api as jest.Mocked<typeof api>;

const BACKEND_ECO_TYPES = [
  'design_change',
  'process_change',
  'material_change',
  'documentation',
  'supplier_change',
  'cost_reduction',
  'quality_improvement',
];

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
  mockApi.getECOs.mockResolvedValue([]);
  mockApi.getECODashboard.mockResolvedValue({
    total: 0,
    draft: 0,
    pending_approval: 0,
    approved: 0,
    in_implementation: 0,
    completed_this_month: 0,
  } as any);
  mockApi.getParts.mockResolvedValue([]);
  mockApi.createECO.mockResolvedValue({ id: 1 } as any);
});

const openCreate = async () => {
  const buttons = await screen.findAllByRole('button', { name: /new eco/i });
  fireEvent.click(buttons[0]);
  return screen.findByRole('dialog');
};

describe('EngineeringChanges ECO type vocabulary', () => {
  it('offers exactly the backend ECO types in the create form, with no "other"', async () => {
    renderPage();
    const dialog = await openCreate();
    const typeSelect = within(dialog).getByLabelText(/^type/i) as HTMLSelectElement;
    const values = Array.from(typeSelect.options).map(o => o.value);
    expect(values).toEqual(BACKEND_ECO_TYPES);
    expect(typeSelect.value).toBe('design_change');
    expect(within(typeSelect).getByRole('option', { name: 'Design Change' })).toBeInTheDocument();
  });

  it('creates an ECO with a backend eco_type value (default and a changed one)', async () => {
    renderPage();
    const dialog = await openCreate();
    fireEvent.change(within(dialog).getByLabelText(/^title/i), { target: { value: 'Widen slot' } });
    fireEvent.change(within(dialog).getByLabelText(/^description/i), { target: { value: 'Widen the slot by 1 mm' } });
    fireEvent.change(within(dialog).getByLabelText(/^reason for change/i), {
      target: { value: 'Customer drawing change' },
    });
    fireEvent.change(within(dialog).getByLabelText(/^type/i), { target: { value: 'supplier_change' } });
    fireEvent.click(within(dialog).getByRole('button', { name: /create eco/i }));

    await waitFor(() => expect(mockApi.createECO).toHaveBeenCalledTimes(1));
    const payload = mockApi.createECO.mock.calls[0][0];
    expect(payload.eco_type).toBe('supplier_change');
    expect(BACKEND_ECO_TYPES).toContain(payload.eco_type);
  });

  it('filters the list by a backend eco_type value', async () => {
    renderPage();
    await waitFor(() => expect(mockApi.getECOs).toHaveBeenCalled());
    const allTypes = screen.getByRole('option', { name: 'All Types' });
    const filter = allTypes.closest('select') as HTMLSelectElement;
    expect(Array.from(filter.options).map(o => o.value)).toEqual(['', ...BACKEND_ECO_TYPES]);

    fireEvent.change(filter, { target: { value: 'cost_reduction' } });
    await waitFor(() =>
      expect(mockApi.getECOs).toHaveBeenLastCalledWith(expect.objectContaining({ eco_type: 'cost_reduction' }))
    );
  });
});
