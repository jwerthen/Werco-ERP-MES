import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import WorkOrderNew from './WorkOrderNew';
import api from '../services/api';
import { ToastProvider } from '../components/ui/Toast';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    getParts: jest.fn(),
    getBOMs: jest.fn(),
    getWorkCenters: jest.fn(),
    getCustomerNames: jest.fn(),
    getBOMByPart: jest.fn(),
  },
}));

const mockedApi = api as jest.Mocked<typeof api>;

beforeEach(() => {
  jest.clearAllMocks();
  sessionStorage.clear();
  mockedApi.getParts.mockResolvedValue([]);
  mockedApi.getBOMs.mockResolvedValue([]);
  mockedApi.getWorkCenters.mockResolvedValue([]);
  mockedApi.getCustomerNames.mockResolvedValue([]);
  mockedApi.getBOMByPart.mockResolvedValue({ items: [] } as never);
  Element.prototype.scrollIntoView = jest.fn();
});

it('prefills customer and PO from the Batch Release query and shows the batch panel', async () => {
  render(
    <ToastProvider>
      <MemoryRouter
        initialEntries={['/work-orders/new?batch=1&customer_name=Acme+%26+Co&customer_po=PO%2F10']}
      >
        <WorkOrderNew />
      </MemoryRouter>
    </ToastProvider>
  );

  expect(await screen.findByLabelText('Customer Name')).toHaveValue('Acme & Co');
  expect(screen.getByRole('combobox', { name: 'Customer PO #' })).toHaveValue('PO/10');
  expect(screen.getByRole('heading', { name: 'Batch release preview' })).toBeInTheDocument();
  expect(document.getElementById('batch-release')).not.toBeNull();
  await waitFor(() => expect(Element.prototype.scrollIntoView).toHaveBeenCalled());
});
