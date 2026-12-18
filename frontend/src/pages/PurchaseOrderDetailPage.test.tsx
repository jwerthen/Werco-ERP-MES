import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import PurchaseOrderDetailPage from './PurchaseOrderDetailPage';
import api from '../services/api';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    getPurchaseOrder: jest.fn(),
    getPOQualityClauses: jest.fn(),
    getPOForReceiving: jest.fn(),
    updatePurchaseOrder: jest.fn(),
    updateSupplierConfirmation: jest.fn(),
  },
}));
jest.mock('../hooks/usePermissions', () => ({ __esModule: true, default: () => ({ can: () => true }) }));
jest.mock('../components/operations/EntityPicker', () => ({
  __esModule: true,
  default: ({ id }: { id: string }) => <input id={id} />,
}));

const mockedApi = api as jest.Mocked<typeof api>;

const receivedPO = {
  id: 12,
  po_number: 'PO-20261218-002',
  status: 'received',
  version: 1,
  updated_at: '2026-12-18T18:00:00Z',
  vendor: { code: 'VND-001', name: 'Acme Steel Supply' },
  required_date: '2026-12-22',
  expected_date: null,
  ship_to: '',
  shipping_method: '',
  notes: 'Check what was received.',
  supplier_approval_warnings: [],
  quality_clause_codes: [],
  flowdown_frozen: true,
  flowdown_snapshot: { enabled: false },
  lines: [
    {
      id: 21,
      line_number: 1,
      part_id: 5,
      quantity_ordered: 12,
      quantity_received: 12,
      unit_price: 1.25,
      required_date: '',
      notes: '',
      part: { part_number: 'HW-001', name: 'Bolt M10x30' },
    },
    {
      id: 22,
      line_number: 2,
      part_id: 7,
      quantity_ordered: 2,
      quantity_received: 2,
      unit_price: 85,
      required_date: '',
      notes: '',
      part: { part_number: 'RAW-001', name: 'Steel Plate 0.25 x 48 x 96' },
    },
  ],
};

const renderAt = (path: string) =>
  render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/purchasing/:poId" element={<PurchaseOrderDetailPage />} />
        <Route path="/purchasing" element={<div>Purchase order list</div>} />
      </Routes>
    </MemoryRouter>,
  );

beforeEach(() => {
  jest.clearAllMocks();
  mockedApi.getPurchaseOrder.mockResolvedValue(receivedPO as any);
  mockedApi.getPOQualityClauses.mockResolvedValue([]);
  mockedApi.getPOForReceiving.mockResolvedValue({
    lines: [
      {
        line_id: 21,
        receipts: [
          {
            receipt_id: 3,
            receipt_number: 'RCV-20261218-003',
            quantity_received: 12,
            lot_number: 'LOT-C',
            status: 'accepted',
            received_at: '2026-12-18T18:10:00Z',
          },
        ],
      },
      {
        line_id: 22,
        receipts: [
          {
            receipt_id: 4,
            receipt_number: 'RCV-20261218-004',
            quantity_received: 2,
            lot_number: 'LOT-D',
            status: 'accepted',
            received_at: '2026-12-18T18:11:00Z',
          },
        ],
      },
    ],
  } as any);
});

test('a received PO notification lands on the full page with received lines in view', async () => {
  renderAt('/purchasing/12');

  expect(await screen.findByRole('heading', { name: 'PO-20261218-002' })).toBeInTheDocument();
  expect(screen.getByRole('heading', { name: 'Received lines' })).toBeInTheDocument();
  expect(screen.getAllByText(/HW-001 — Bolt M10x30/).length).toBeGreaterThan(0);
  expect(screen.getAllByText(/RAW-001 — Steel Plate/).length).toBeGreaterThan(0);
  await waitFor(() => expect(screen.getByText(/RCV-20261218-003/)).toBeInTheDocument());
  expect(screen.getByText(/RCV-20261218-004/)).toBeInTheDocument();
  expect(screen.queryByRole('dialog', { name: 'Purchase order details' })).not.toBeInTheDocument();
  expect(mockedApi.getPurchaseOrder).toHaveBeenCalledWith(12);
});

test('a non-numeric id returns to the purchase-order list', async () => {
  renderAt('/purchasing/abc');
  expect(await screen.findByText('Purchase order list')).toBeInTheDocument();
  expect(mockedApi.getPurchaseOrder).not.toHaveBeenCalled();
});

test('a failed receipt-history load is shown as an error, not as an empty history', async () => {
  mockedApi.getPOForReceiving.mockRejectedValue(new Error('receiving unavailable'));
  renderAt('/purchasing/12');

  expect(await screen.findByRole('heading', { name: 'PO-20261218-002' })).toBeInTheDocument();
  expect(await screen.findByText("Couldn't load receipt history")).toBeInTheDocument();
  expect(screen.getAllByText('Unavailable')).toHaveLength(2);
  expect(screen.queryByText('None yet')).not.toBeInTheDocument();
  expect(screen.queryByText(/RCV-20261218-003/)).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument();
});

test('receipt-history retry reloads receipts without resetting the purchase order', async () => {
  mockedApi.getPurchaseOrder.mockResolvedValue({ ...receivedPO, status: 'draft' } as any);
  mockedApi.getPOForReceiving.mockRejectedValueOnce(new Error('receiving unavailable'));
  renderAt('/purchasing/12');

  expect(await screen.findByText("Couldn't load receipt history")).toBeInTheDocument();
  const notes = await screen.findByLabelText('Notes');
  fireEvent.change(notes, { target: { value: 'Keep this unsaved note.' } });
  expect(notes).toHaveValue('Keep this unsaved note.');

  fireEvent.click(screen.getByRole('button', { name: 'Retry' }));

  expect(await screen.findByText(/RCV-20261218-003/)).toBeInTheDocument();
  expect(screen.getByLabelText('Notes')).toHaveValue('Keep this unsaved note.');
  expect(screen.getByRole('heading', { name: 'PO-20261218-002' })).toBeInTheDocument();
  expect(mockedApi.getPurchaseOrder).toHaveBeenCalledTimes(1);
  expect(mockedApi.getPOForReceiving).toHaveBeenCalledTimes(2);
});

test('receipt history stays in a loading state until the receiving read returns', async () => {
  let resolveReceiving: (value: unknown) => void = () => undefined;
  mockedApi.getPOForReceiving.mockReturnValue(
    new Promise(resolve => {
      resolveReceiving = resolve;
    }) as any,
  );
  renderAt('/purchasing/12');

  expect(await screen.findByRole('heading', { name: 'PO-20261218-002' })).toBeInTheDocument();
  expect(screen.getAllByText('Loading receipts…')).toHaveLength(2);
  expect(screen.queryByText('None yet')).not.toBeInTheDocument();

  resolveReceiving({
    lines: [
      {
        line_id: 21,
        receipts: [
          {
            receipt_id: 3,
            receipt_number: 'RCV-20261218-003',
            quantity_received: 12,
            lot_number: 'LOT-C',
            status: 'accepted',
            received_at: '2026-12-18T18:10:00Z',
          },
        ],
      },
      { line_id: 22, receipts: [] },
    ],
  });

  expect(await screen.findByText(/RCV-20261218-003/)).toBeInTheDocument();
  expect(screen.queryByText('Loading receipts…')).not.toBeInTheDocument();
});
