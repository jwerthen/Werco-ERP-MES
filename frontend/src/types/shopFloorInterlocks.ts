export interface ShopFloorInterlockPolicy {
  company_id: number;
  enforce_qualification_interlock: boolean;
  enforce_calibration_interlock: boolean;
}

export interface LaborIntegrityDriftEntry {
  time_entry_id: number;
  work_order_id: number | null;
  operation_id: number | null;
  user_id: number | null;
  raw_clock_in: string | null;
  effective_clock_in: string | null;
  raw_clock_out: string | null;
  effective_clock_out: string | null;
  total_drift_minutes: number;
  clock_out_source: string | null;
}

export interface LaborIntegrityReport {
  window_days: number;
  summary: {
    total_time_entries: number;
    entries_with_raw_punches: number;
    all_time_raw_punch_count: number;
    adjusted_entry_count: number;
    adjusted_rate_pct: number;
    total_abs_drift_hours: number;
    mean_drift_minutes_when_adjusted: number;
    scrap_entry_count: number;
    scrap_coding_coverage_pct: number;
  };
  large_drift_entries: LaborIntegrityDriftEntry[];
}

export interface OotDirectWorkOrder {
  work_order_id: number;
  work_order_number: string;
  part_number: string | null;
  customer_name: string | null;
  lot_number: string | null;
  status: string;
  exposure_type: 'direct_step_record';
  measurement_count: number;
  serial_numbers: string[];
  operations: string[];
  latest_recorded_at: string | null;
  has_ncr: boolean;
}

export interface OotStationWorkOrder {
  work_order_id: number;
  work_order_number: string;
  part_number: string | null;
  customer_name: string | null;
  lot_number: string | null;
  status: string;
  exposure_type: 'station_location_exposure';
  work_center_code: string | null;
  time_entry_count: number;
  latest_clock_in: string | null;
  has_ncr: boolean;
}

export interface OotImpactReport {
  equipment: {
    id: number;
    equipment_id: string;
    name: string;
    equipment_type: string | null;
    location: string | null;
    assigned_to: string | null;
    effective_status: string;
    days_overdue: number;
    last_calibration_date: string | null;
    next_calibration_date: string | null;
  };
  exposure_window: {
    start_date: string;
    end_date: string;
    last_passing_calibration_date: string | null;
    latest_failed_calibration_date: string | null;
    latest_as_found: string | null;
  };
  summary: {
    direct_affected_work_order_count: number;
    station_exposed_work_order_count: number;
    total_exposed_work_order_count: number;
    direct_measurement_count: number;
    affected_customer_count: number;
    affected_lot_count: number;
    affected_serial_count: number;
    work_orders_with_ncr: number;
    ncr_coverage_pct: number;
  };
  affected_customers: string[];
  affected_lots: string[];
  affected_serials: string[];
  direct_affected_work_orders: OotDirectWorkOrder[];
  station_exposed_work_orders: OotStationWorkOrder[];
}
