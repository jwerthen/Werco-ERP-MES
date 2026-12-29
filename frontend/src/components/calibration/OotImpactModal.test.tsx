import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import api from '../../services/api';
import OotImpactModal from './OotImpactModal';
import InterlockPolicyModal from './InterlockPolicyModal';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: {
    getEquipmentOotImpact: jest.fn(),
    getShopFloorInterlockPolicy: jest.fn(),
    updateShopFloorInterlockPolicy: jest.fn(),
    getRawVsAdjustedLaborIntegrity: jest.fn(),
  },
}));

const mockedApi = api as jest.Mocked<typeof api>;

describe('OotImpactModal', () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  it('loads and displays direct measurements, station exposure, and NCR coverage', async () => {
    mockedApi.getEquipmentOotImpact.mockResolvedValue({
      equipment: {
        id: 12,
        equipment_id: 'MIC-012',
        name: '0-1 in Micrometer',
        equipment_type: 'Micrometer',
        location: 'CNC-1',
        assigned_to: null,
        effective_status: 'overdue',
        days_overdue: 5,
        last_calibration_date: '2026-01-10',
        next_calibration_date: '2026-07-10',
      },
      exposure_window: {
        start_date: '2026-01-10',
        end_date: '2026-07-15',
        last_passing_calibration_date: '2026-01-10',
        latest_failed_calibration_date: '2026-07-15',
        latest_as_found: '+0.0028 in OOT',
      },
      summary: {
        direct_affected_work_order_count: 1,
        station_exposed_work_order_count: 1,
        total_exposed_work_order_count: 2,
        direct_measurement_count: 3,
        affected_customer_count: 2,
        affected_lot_count: 1,
        affected_serial_count: 1,
        work_orders_with_ncr: 1,
        ncr_coverage_pct: 50.0,
      },
      affected_customers: ['AeroPrime', 'Bell'],
      affected_lots: ['LOT-99'],
      affected_serials: ['SN-001'],
      direct_affected_work_orders: [
        {
          work_order_id: 101,
          work_order_number: 'WO-2026-1001',
          part_number: 'PN-100',
          customer_name: 'AeroPrime',
          lot_number: 'LOT-99',
          status: 'in_progress',
          exposure_type: 'direct_step_record',
          measurement_count: 3,
          serial_numbers: ['SN-001'],
          operations: ['10 (Inspect)'],
          latest_recorded_at: '2026-06-12T14:00:00',
          has_ncr: true,
        },
      ],
      station_exposed_work_orders: [
        {
          work_order_id: 102,
          work_order_number: 'WO-2026-1002',
          part_number: 'PN-200',
          customer_name: 'Bell',
          lot_number: null,
          status: 'released',
          exposure_type: 'station_location_exposure',
          work_center_code: 'CNC-1',
          time_entry_count: 2,
          latest_clock_in: '2026-06-14T09:00:00',
          has_ncr: false,
        },
      ],
    });

    render(
      <OotImpactModal
        equipment={{ id: 12, equipment_id: 'MIC-012', name: '0-1 in Micrometer' }}
        onClose={jest.fn()}
      />
    );

    expect(await screen.findByText('WO-2026-1001')).toBeInTheDocument();
    expect(screen.getByText('WO-2026-1002')).toBeInTheDocument();
    expect(screen.getByText('50.0%')).toBeInTheDocument();
    expect(screen.getByText('+0.0028 in OOT')).toBeInTheDocument();
    expect(screen.getByText('NCR Open')).toBeInTheDocument();
    expect(screen.getByText('Needs Review')).toBeInTheDocument();
  });
});

describe('InterlockPolicyModal', () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  it('loads policy and labor integrity and saves updated interlock flags', async () => {
    mockedApi.getShopFloorInterlockPolicy.mockResolvedValue({
      company_id: 1,
      enforce_qualification_interlock: false,
      enforce_calibration_interlock: false,
    });
    mockedApi.getRawVsAdjustedLaborIntegrity.mockResolvedValue({
      window_days: 30,
      summary: {
        total_time_entries: 40,
        entries_with_raw_punches: 38,
        all_time_raw_punch_count: 120,
        adjusted_entry_count: 4,
        adjusted_rate_pct: 10.5,
        total_abs_drift_hours: 1.75,
        mean_drift_minutes_when_adjusted: 26.3,
        scrap_entry_count: 5,
        scrap_coding_coverage_pct: 100.0,
      },
      large_drift_entries: [
        {
          time_entry_id: 901,
          work_order_id: 10,
          operation_id: 20,
          user_id: 3,
          raw_clock_in: '2026-12-01T08:00:00',
          effective_clock_in: '2026-12-01T08:00:00',
          raw_clock_out: '2026-12-01T10:00:00',
          effective_clock_out: '2026-12-01T10:35:00',
          total_drift_minutes: 35.0,
          clock_out_source: 'supervisor_edit',
        },
      ],
    });
    mockedApi.updateShopFloorInterlockPolicy.mockResolvedValue({
      company_id: 1,
      enforce_qualification_interlock: true,
      enforce_calibration_interlock: false,
    });

    render(<InterlockPolicyModal isOpen={true} onClose={jest.fn()} />);

    const qualCheckbox = await screen.findByLabelText(/Enforce Operator Qualification Interlock/i);
    expect(qualCheckbox).not.toBeChecked();
    expect(screen.getByText('38 / 40')).toBeInTheDocument();
    expect(screen.getByText('#901')).toBeInTheDocument();

    fireEvent.click(qualCheckbox);
    fireEvent.click(screen.getByRole('button', { name: 'Save Policy' }));

    await waitFor(() => {
      expect(mockedApi.updateShopFloorInterlockPolicy).toHaveBeenCalledWith({
        enforce_qualification_interlock: true,
        enforce_calibration_interlock: false,
      });
    });

    expect(await screen.findByRole('status')).toHaveTextContent(/policy updated/i);
  });
});
