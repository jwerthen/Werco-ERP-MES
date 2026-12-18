/**
 * Purchasing — `?po=<id>` compatibility redirect onto the full PO page.
 *
 * Received / sent notifications now emit `/purchasing/<id>`. Older inbox rows
 * and in-app links still carry `/purchasing?po=<id>`. The list page must send
 * that query to the detail route rather than opening the old header-fields
 * modal, including for CLOSED / CANCELLED POs that the list window omits.
 */
import React from 'react';
import { render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Routes, Route, useLocation } from 'react-router-dom';
import api from '../services/api';
import { ToastProvider } from '../components/ui/Toast';
import Purchasing from './Purchasing';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    getVendors: jest.fn(),
    getPurchaseOrders: jest.fn(),
    getParts: jest.fn(),
    getPurchaseOrder: jest.fn(),
    getPOQualityClauses: jest.fn(),
    getDocuments: jest.fn().mockResolvedValue([]),
    getDocumentTypes: jest.fn().mockResolvedValue([]),
  },
}));

jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({ user: { id: 1, role: 'manager' }, isAuthenticated: true, isLoading: false }),
}));

const mockedApi = api as jest.Mocked<typeof api>;

const vendors = [{ id: 5, code: 'VND-005', name: 'Acme Aerospace', is_approved: true, is_active: true, version: 0 }];

const inactiveVendor = {
  id: 8,
  code: 'VND-008',
  name: 'Dormant Plating Inc',
  is_approved: true,
  is_active: false,
  version: 0,
};

function LocationProbe() {
  const location = useLocation();
  return <div data-testid="location">{`${location.pathname}${location.search}`}</div>;
}

const renderAt = (url: string) =>
  render(
    <MemoryRouter initialEntries={[url]}>
      <ToastProvider>
        <LocationProbe />
        <Routes>
          <Route path="/purchasing" element={<Purchasing />} />
          <Route path="/purchasing/:poId" element={<div data-testid="po-detail">PO detail</div>} />
        </Routes>
      </ToastProvider>
    </MemoryRouter>,
  );

beforeEach(() => {
  jest.clearAllMocks();
  mockedApi.getVendors.mockImplementation(async (params: any) =>
    (params?.active_only === false ? [...vendors, inactiveVendor] : vendors) as any,
  );
  mockedApi.getPurchaseOrders.mockResolvedValue([] as any);
  mockedApi.getParts.mockResolvedValue([] as any);
  mockedApi.getPOQualityClauses.mockResolvedValue([]);
});

describe('?po= lands on the full purchase-order page', () => {
  test('redirects a live PO query onto the detail route', async () => {
    renderAt('/purchasing?po=10');
    await waitFor(() => expect(screen.getByTestId('location').textContent).toBe('/purchasing/10'));
    expect(screen.getByTestId('po-detail')).toBeInTheDocument();
    expect(screen.queryByRole('dialog', { name: 'Purchase order details' })).not.toBeInTheDocument();
  });

  test('redirects a closed / out-of-window PO the same way', async () => {
    renderAt('/purchasing?po=77');
    await waitFor(() => expect(screen.getByTestId('location').textContent).toBe('/purchasing/77'));
    expect(screen.getByTestId('po-detail')).toBeInTheDocument();
  });

  test('a non-numeric po query stays on the list', async () => {
    renderAt('/purchasing?po=abc');
    expect(await screen.findByLabelText('Search purchase orders')).toBeInTheDocument();
    expect(screen.getByTestId('location').textContent).toBe('/purchasing?po=abc');
  });
});

describe('no ?po= param', () => {
  test('the list stays on Purchasing', async () => {
    renderAt('/purchasing');
    expect(await screen.findByLabelText('Search purchase orders')).toBeInTheDocument();
    expect(screen.getByTestId('location').textContent).toBe('/purchasing');
  });
});

describe('?vendor= for a deactivated vendor', () => {
  test('widens the read, lands on the Inactive view, and opens the edit form', async () => {
    renderAt('/purchasing?vendor=8');

    await waitFor(() => expect(mockedApi.getVendors).toHaveBeenCalledWith({ active_only: false }));

    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByDisplayValue('Dormant Plating Inc')).toBeInTheDocument();
  });

  test('the fallback fetch fires EXACTLY ONCE (no infinite loop)', async () => {
    renderAt('/purchasing?vendor=8');
    await screen.findByRole('dialog');

    const widenedReads = mockedApi.getVendors.mock.calls.filter(
      ([params]: any[]) => params?.active_only === false,
    );
    expect(widenedReads).toHaveLength(1);
  });

  test('an id that is live nowhere gets an error toast, not a silent no-op', async () => {
    renderAt('/purchasing?vendor=4242');

    expect(await screen.findByText(/Vendor not found/i)).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  test('a vendor already on the active list does NOT trigger the widened read', async () => {
    renderAt('/purchasing?vendor=5');
    await screen.findByRole('dialog');

    expect(
      mockedApi.getVendors.mock.calls.some(([params]: any[]) => params?.active_only === false),
    ).toBe(false);
  });
});
