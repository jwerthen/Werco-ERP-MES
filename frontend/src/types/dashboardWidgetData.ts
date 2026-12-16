/**
 * Response shapes the dashboard (`/`) reads, for endpoints whose `api.ts` method is
 * untyped. Each mirrors the backend contract named beside it; fields the dashboard does
 * not render are still listed when the endpoint always sends them, so a fixture
 * annotated with one of these types matches the real payload.
 *
 * Endpoints that already have frontend types reuse them: the wallboard
 * (`types/wallboard.ts`), work-order browse (`types/workOrderBrowse.ts`) and due dates
 * (`types/workOrderDueDates.ts`).
 */

/** `GET /quality/summary`. `ncr_dispositions` counts NCRs CREATED this (server UTC) month by CURRENT disposition. */
export interface QualitySummaryData {
  open_ncrs: number;
  open_cars: number;
  pending_fais: number;
  ncr_dispositions: Record<string, number>;
}

export interface CapacityHeatmapDay {
  date: string;
  scheduled_hours: number;
  capacity_hours: number;
  utilization_pct: number;
  job_count: number;
  overloaded: boolean;
}

export interface CapacityHeatmapRow {
  work_center_id: number;
  work_center_code: string;
  work_center_name: string;
  capacity_hours_per_day: number;
  days: CapacityHeatmapDay[];
}

/** `GET /scheduling/capacity-heatmap` for Central today through today + 6. */
export interface CapacityHeatmapResponse {
  start_date: string;
  end_date: string;
  overload_cells: number;
  overloaded_work_centers: number[];
  work_centers: CapacityHeatmapRow[];
}

/**
 * One row of `GET /downtime/active` (`DowntimeEventResponse`, backend/app/api/endpoints/downtime.py).
 * Inherits `UTCModel` (since P1.1, 2026-11-13): datetimes arrive as UTC with a `Z`. Parse them
 * with `utils/centralTime.toDate`, which also reads an older API's zone-less value as UTC.
 */
export interface ActiveDowntimeEvent {
  id: number;
  work_center_id: number;
  work_order_id: number | null;
  start_time: string;
  end_time: string | null;
  duration_minutes: number | null;
  /** DowntimeCategory value, e.g. `mechanical`, `tooling`, `planned_maintenance`. */
  category: string;
  /** `planned` | `unplanned`. */
  planned_type: string;
  reason_code: string | null;
  description: string | null;
  resolution: string | null;
  reported_by: number;
  resolved_by: number | null;
  created_at: string | null;
  updated_at: string | null;
  work_center: { id: number; code: string; name: string } | null;
  reporter: { id: number; username: string | null; full_name: string | null } | null;
  resolver: { id: number; username: string | null; full_name: string | null } | null;
  /**
   * `wo_number` is the work order's `work_order_number`. Older APIs sent null here (their
   * `WorkOrderInfo` read `wo_number` off an ORM `WorkOrder` that has no such attribute), so
   * link by `work_order_id` and never require the number to be present.
   */
  work_order: { id: number; wo_number: string | null } | null;
}

/** `KPIValue` (backend/app/schemas/analytics.py). `value` is null when uncomputable ("n/a"). */
export interface KpiValue {
  value: number | null;
  target: number | null;
  prior_value: number | null;
  change_pct: number | null;
  trend: 'up' | 'down' | 'flat';
  sparkline: number[];
}

/** `GET /analytics/kpis` (`KPIDashboard`, backend/app/schemas/analytics.py). ADMIN/MANAGER/SUPERVISOR only. */
export interface KpiDashboardResponse {
  oee: KpiValue;
  on_time_delivery: KpiValue;
  first_pass_yield: KpiValue;
  scrap_rate: KpiValue;
  open_ncrs: KpiValue;
  quote_win_rate: KpiValue;
  backlog_hours: KpiValue;
  inventory_turnover: KpiValue;
  /** Optional on the schema; the live endpoint always populates it. */
  on_time_delivery_ship?: KpiValue | null;
  /** Optional on the schema; the live endpoint always populates it. */
  otif?: KpiValue | null;
  period_start: string;
  period_end: string;
  generated_at: string;
}
