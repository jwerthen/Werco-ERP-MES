/**
 * WorkOrderNew entry guardrails: field hints, near-match warnings, and draft cleanup.
 */

import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import WorkOrderNew from './WorkOrderNew';
import api from '../services/api';
import { ToastProvider } from '../components/ui/Toast';
import { Part } from '../types';

const mockClear = jest.fn(async () => true);

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    getParts: jest.fn(),
    getBOMs: jest.fn(),
    getWorkCenters: jest.fn(),
    getCustomerNames: jest.fn(),
    getCustomerPOSuggestions: jest.fn(),
    getCustomerIdentityNearMatches: jest.fn(),
    getPartReadiness: jest.fn(),
    getRoutingByPart: jest.fn(),
    previewWorkOrderOperations: jest.fn(),
    createWorkOrder: jest.fn(),
    createCustomer: jest.fn(),
  },
}));

jest.mock('../hooks/useResumableDraft', () => ({
  useResumableDraft: () => ({ blocked: false, clear: mockClear }),
}));
jest.mock('../components/ui/DraftRecovery', () => ({ DraftRecovery: () => null }));

const mockedApi = api as jest.Mocked<typeof api>;

const PART: Part = {
  id: 1,
  version: 1,
  part_number: 'PN-7731',
  revision: 'A',
  name: 'Weldment, frame',
  part_type: 'manufactured',
  unit_of_measure: 'EA',
  standard_cost: 0,
  is_critical: false,
  requires_inspection: false,
  backflush_components: false,
  is_active: true,
  status: 'active',
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
};

beforeEach(() => {
  jest.clearAllMocks();
  mockClear.mockResolvedValue(true);
  mockedApi.getParts.mockResolvedValue([PART]);
  mockedApi.getBOMs.mockResolvedValue([]);
  mockedApi.getWorkCenters.mockResolvedValue([]);
  mockedApi.getCustomerNames.mockResolvedValue([{ id: 10, name: 'ACME Corp' }]);
  mockedApi.getCustomerPOSuggestions.mockResolvedValue({ items: [], has_more: false });
  mockedApi.getCustomerIdentityNearMatches.mockResolvedValue({ customer_matches: [], po_matches: [] });
  mockedApi.getPartReadiness.mockResolvedValue({ ready: true, blockers: [], warnings: [], checks: {} });
  mockedApi.getRoutingByPart.mockResolvedValue(null);
  mockedApi.previewWorkOrderOperations.mockResolvedValue({
    bom_found: false,
    operations_preview: [],
  });
  mockedApi.createWorkOrder.mockResolvedValue({ id: 42 });
  mockedApi.createCustomer.mockResolvedValue({ id: 11, name: 'acme  corp' });
});

async function renderPage() {
  render(
    <ToastProvider>
      <MemoryRouter initialEntries={['/work-orders/new']}>
        <WorkOrderNew />
      </MemoryRouter>
    </ToastProvider>
  );
  await screen.findByLabelText(/unit #/i);
}

async function selectPart() {
  fireEvent.change(screen.getByRole('combobox', { name: /^Part/ }), { target: { value: 'PN-7731' } });
  fireEvent.mouseDown(await screen.findByRole('option', { name: /PN-7731/i }));
  await waitFor(() => expect(mockedApi.getPartReadiness).toHaveBeenCalledWith(1));
}

it('shows unit, customer PO, and notes placeholders and helper text', async () => {
  await renderPage();
  expect(screen.getByLabelText(/unit #/i)).toHaveAttribute('placeholder', '3');
  expect(screen.getByText(/Bare number like 3, not Unit 3/)).toBeInTheDocument();
  expect(screen.getByLabelText('Customer PO #')).toHaveAttribute(
    'placeholder',
    'Customer PO, not a W- job number'
  );
  expect(screen.getByText(/customer's purchase order, not a Werco W- job number/)).toBeInTheDocument();
  expect(screen.getByLabelText('Notes')).toHaveAttribute('placeholder', 'Serial TU-J-3125-A01');
  expect(screen.getByText(/Serial only, like Serial TU-J-3125-A01/)).toBeInTheDocument();
});

it('warns on a near-matching customer name and does not rewrite it until the suggestion is chosen', async () => {
  mockedApi.getCustomerIdentityNearMatches.mockResolvedValue({
    customer_matches: ['ACME Corp'],
    po_matches: [],
  });
  await renderPage();
  await selectPart();
  fireEvent.change(screen.getByLabelText('Customer Name'), { target: { value: 'acme  corp' } });
  expect(await screen.findByText(/Nearly matches/)).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'ACME Corp' })).toBeInTheDocument();

  fireEvent.click(screen.getByRole('button', { name: /create work order/i }));
  expect(mockedApi.createWorkOrder).not.toHaveBeenCalled();

  fireEvent.click(screen.getByRole('button', { name: 'Keep typed name' }));
  fireEvent.click(screen.getByRole('button', { name: /create work order/i }));
  await waitFor(() => expect(mockedApi.createCustomer).toHaveBeenCalled());
});

it('clears the autosaved draft after a successful create', async () => {
  await renderPage();
  await selectPart();
  fireEvent.click(screen.getByRole('button', { name: /create work order/i }));
  await waitFor(() => expect(mockedApi.createWorkOrder).toHaveBeenCalled());
  await waitFor(() => expect(mockClear).toHaveBeenCalled());
});
