import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import api from '../../services/api';
import MockRecallPanel from './MockRecallPanel';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: {
    runMockRecall: jest.fn(),
  },
}));

const mockedApi = api as jest.Mocked<typeof api>;

describe('MockRecallPanel', () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  it('executes a heat mock recall and renders containment, shipments, quarantine stock, and unplanned alternate warnings', async () => {
    mockedApi.runMockRecall.mockResolvedValue({
      query: {
        query_type: 'heat',
        query_value: 'HEAT-TI64-99',
        direction: 'both',
        max_depth: 6,
        seed_lots: ['LOT-RAW-TI-01'],
        seed_serials: [],
      },
      summary: {
        affected_lot_count: 3,
        affected_work_order_count: 2,
        affected_shipment_count: 1,
        affected_customer_count: 1,
        upstream_receipt_count: 1,
        unplanned_alternate_count: 1,
        ncr_count: 1,
        ncr_coverage_pct: 50.0,
        total_received_qty: 20,
        on_hand_quarantine_qty: 8,
        net_consumed_qty: 16,
        shipped_qty: 4,
        containment_ratio_pct: 66.7,
        max_depth_reached: 2,
        cycle_detected: false,
        elapsed_ms: 4.2,
      },
      affected_lots: ['LOT-RAW-TI-01', 'LOT-SUB-01', 'LOT-TOP-01'],
      affected_customers: ['AeroPrime Defense'],
      genealogy_edges: [
        {
          direction: 'forward',
          depth: 1,
          source_lot: 'LOT-RAW-TI-01',
          component_part_id: 1,
          component_part_number: 'MAT-TI64-063',
          work_order_id: 10,
          work_order_number: 'WO-SUB-001',
          parent_part_id: 2,
          parent_part_number: 'SUB-RIB-100',
          produced_lot: 'LOT-SUB-01',
          net_qty: 10,
          unplanned_alternate: false,
        },
        {
          direction: 'backward',
          depth: 1,
          source_lot: 'LOT-ALT-99',
          component_part_id: 9,
          component_part_number: 'MAT-AL6061-063',
          work_order_id: 11,
          work_order_number: 'WO-TOP-001',
          parent_part_id: 3,
          parent_part_number: 'ASY-BOX-900',
          produced_lot: 'LOT-TOP-01',
          net_qty: 1,
          unplanned_alternate: true,
        },
      ],
      unplanned_alternates: [],
      affected_work_orders: [],
      quarantine_stock: [
        {
          inventory_item_id: 77,
          part_number: 'MAT-TI64-063',
          part_name: 'Ti-6Al-4V Sheet',
          lot_number: 'LOT-RAW-TI-01',
          heat_lot: 'HEAT-TI64-99',
          serial_number: null,
          location: 'RACK-A4',
          status: 'available',
          quantity_on_hand: 8,
        },
      ],
      shipments: [
        {
          shipment_id: 501,
          shipment_number: 'SHP-2026-9901',
          status: 'shipped',
          customer_name: 'AeroPrime Defense',
          work_order_number: 'WO-TOP-001',
          lot_number: 'LOT-TOP-01',
          coc_number: 'COC-2026-9901',
          quantity_shipped: 4,
          ship_date: '2026-12-20',
          carrier: 'FedEx Freight',
          tracking_number: 'FX-881200',
        },
      ],
      upstream_sources: [],
      ncrs: [],
    });

    render(<MockRecallPanel onClose={jest.fn()} />);

    fireEvent.change(screen.getByLabelText(/Number to Recall/i), { target: { value: 'HEAT-TI64-99' } });
    fireEvent.click(screen.getByRole('button', { name: 'Run Recall' }));

    await waitFor(() => {
      expect(mockedApi.runMockRecall).toHaveBeenCalledWith({
        query_type: 'heat',
        q: 'HEAT-TI64-99',
        direction: 'both',
        max_depth: 6,
      });
    });

    expect(await screen.findByText('SHP-2026-9901')).toBeInTheDocument();
    expect(screen.getByText('COC-2026-9901')).toBeInTheDocument();
    expect(screen.getByText('RACK-A4')).toBeInTheDocument();
    expect(screen.getByText('Unplanned Alt')).toBeInTheDocument();
    expect(screen.getByText('66.7%')).toBeInTheDocument();
  });
});
