/**
 * `GET /work-orders/due-dates` — the read-only Due Dates page (calendar,
 * timeline, due board). Pure read on the server: it never reconciles or writes.
 *
 * Date-only fields (`today`, `start`, `end`, `due_date`, `must_ship_by`,
 * `promise_date`, `basis_date`) are company-local calendar dates as plain
 * `YYYY-MM-DD`. Never pass them to `new Date(...)` (that is UTC midnight, the
 * previous evening in Central) — compare them as strings or through
 * `components/dueDates/dueDateMath.ts`. Datetimes (`planned_start`,
 * `planned_end`, `actual_start`, `actual_end`) are UTC with a trailing `Z`;
 * render them through `utils/centralTime.ts`. Their calendar DAYS come from the
 * server as `planned_start_date` … `actual_end_date` (company-local, the same
 * day the `at_risk` rule judged) — place anything on a day by those, never by
 * re-deriving a day from the datetime in the browser.
 */

/** Which date places a row: promise = `must_ship_by ?? due_date`, due = `due_date`, ship = `must_ship_by`. */
export type DueDateBasis = 'promise' | 'due' | 'ship';

/** One server definition, always judged on the PROMISE date whatever `basis` is. */
export type DueDateRisk = 'late' | 'at_risk' | 'on_track' | 'not_released' | 'complete';

export interface WorkOrderDueDateParams {
  /** Inclusive company-local date, `YYYY-MM-DD`. */
  start: string;
  /** Inclusive; the server refuses a span over 120 days (422). */
  end: string;
  basis?: DueDateBasis;
  /**
   * Also return carryover rows: every LATE work order dated outside the window
   * (either side) and every open, not-complete one dated before `start`.
   */
  include_overdue?: boolean;
  include_complete?: boolean;
  /** Exact match on `customer_name`, case-insensitive, surrounding spaces ignored. */
  customer?: string;
  hide_cots?: boolean;
}

export interface WorkOrderDueDateOperation {
  operation_number: string | null;
  name: string;
  work_center_name: string | null;
}

export interface WorkOrderDueDateRow {
  id: number;
  work_order_number: string;
  unit_number: string | null;
  customer_name: string | null;
  customer_po: string | null;
  part_number: string | null;
  part_name: string | null;
  status: string;
  priority: number | null;
  quantity_ordered: number;
  quantity_complete: number;
  due_date: string | null;
  must_ship_by: string | null;
  promise_date: string | null;
  /** The date that placed this row under the requested `basis`; never null. */
  basis_date: string;
  planned_start: string | null;
  planned_end: string | null;
  actual_start: string | null;
  actual_end: string | null;
  /** Company-local calendar day of `planned_start`, `YYYY-MM-DD`. */
  planned_start_date: string | null;
  /** Company-local calendar day of `planned_end` — the day the `at_risk` rule compares to the promise date. */
  planned_end_date: string | null;
  /** Company-local calendar day of `actual_start`. */
  actual_start_date: string | null;
  /** Company-local calendar day of `actual_end`. */
  actual_end_date: string | null;
  progress_percent: number;
  current_operation: WorkOrderDueDateOperation | null;
  risk: DueDateRisk;
  /** > 0 only for `late`: today − promise date, in calendar days. */
  days_late: number;
  /** True when the basis date is outside the window: a row only `include_overdue` returns. */
  is_overdue_carryover: boolean;
}

export type WorkOrderDueDateCounts = Record<DueDateRisk, number>;

export interface WorkOrderDueDatesResponse {
  /** The company-local "today" every relative label is computed against. */
  today: string;
  start: string;
  end: string;
  basis: DueDateBasis;
  /** True when the server's row bound cut the result short. */
  truncated: boolean;
  counts: WorkOrderDueDateCounts;
  rows: WorkOrderDueDateRow[];
}
