/**
 * Fixtures for the Due Dates page tests, shaped exactly like
 * `GET /work-orders/due-dates` (types/workOrderDueDates.ts).
 *
 * "Today" is Tuesday 2026-12-08; the week runs Monday Dec 7 – Sunday Dec 13.
 *
 * The fixture company is on Central time: unless a test passes them explicitly,
 * `planned_start_date` … `actual_end_date` are derived from the matching
 * datetimes on the America/Chicago calendar, as the server would for a Central
 * company. Pass them explicitly to model a company in another zone.
 */
import { getCentralDateStamp } from '../utils/centralTime';
import type {
  WorkOrderDueDateCounts,
  WorkOrderDueDateRow,
  WorkOrderDueDatesResponse,
} from '../types/workOrderDueDates';

export const FIXTURE_TODAY = '2026-12-08';

/** The server's company-local day of a datetime, for a Central company. */
const centralServerDay = (datetime: string | null): string | null => (datetime ? getCentralDateStamp(datetime) : null);

export function makeDueDateRow(overrides: Partial<WorkOrderDueDateRow> & { id: number }): WorkOrderDueDateRow {
  const basis = overrides.basis_date ?? FIXTURE_TODAY;
  const row: WorkOrderDueDateRow = {
    work_order_number: `WO-${overrides.id}`,
    unit_number: null,
    customer_name: 'Acme Aerospace',
    customer_po: 'PO-1',
    part_number: `P-${overrides.id}`,
    part_name: 'Bracket',
    status: 'in_progress',
    priority: 3,
    quantity_ordered: 8,
    quantity_complete: 0,
    due_date: basis,
    must_ship_by: null,
    promise_date: basis,
    basis_date: basis,
    planned_start: null,
    planned_end: null,
    actual_start: null,
    actual_end: null,
    planned_start_date: null,
    planned_end_date: null,
    actual_start_date: null,
    actual_end_date: null,
    progress_percent: 0,
    current_operation: { operation_number: '40', name: 'Machine', work_center_name: 'Machining' },
    risk: 'on_track',
    days_late: 0,
    is_overdue_carryover: false,
    ...overrides,
  };
  return {
    ...row,
    planned_start_date:
      'planned_start_date' in overrides ? row.planned_start_date : centralServerDay(row.planned_start),
    planned_end_date: 'planned_end_date' in overrides ? row.planned_end_date : centralServerDay(row.planned_end),
    actual_start_date: 'actual_start_date' in overrides ? row.actual_start_date : centralServerDay(row.actual_start),
    actual_end_date: 'actual_end_date' in overrides ? row.actual_end_date : centralServerDay(row.actual_end),
  };
}

export function countRisks(rows: readonly WorkOrderDueDateRow[]): WorkOrderDueDateCounts {
  const counts: WorkOrderDueDateCounts = { late: 0, at_risk: 0, on_track: 0, not_released: 0, complete: 0 };
  rows.forEach(row => {
    counts[row.risk] += 1;
  });
  return counts;
}

export const fixtureRows: WorkOrderDueDateRow[] = [
  makeDueDateRow({
    id: 1001,
    risk: 'late',
    days_late: 5,
    basis_date: '2026-12-03',
    due_date: '2026-12-03',
    promise_date: '2026-12-03',
    planned_start: '2026-12-01T14:00:00Z',
    planned_end: '2026-12-06T22:00:00Z',
    progress_percent: 60,
  }),
  makeDueDateRow({
    id: 1002,
    risk: 'at_risk',
    customer_name: 'Bolt Industries',
    planned_start: '2026-12-02T14:00:00Z',
    planned_end: '2026-12-11T22:00:00Z',
    actual_start: null,
    progress_percent: 80,
  }),
  makeDueDateRow({
    id: 1003,
    risk: 'on_track',
    planned_start: '2026-12-07T14:00:00Z',
    planned_end: '2026-12-08T20:00:00Z',
  }),
  makeDueDateRow({
    id: 1004,
    risk: 'not_released',
    status: 'draft',
    customer_name: 'Bolt Industries',
    current_operation: null,
  }),
  makeDueDateRow({ id: 1005, risk: 'complete', status: 'complete', progress_percent: 100, current_operation: null }),
  makeDueDateRow({ id: 1006, risk: 'on_track', customer_name: null, part_number: null, part_name: null }),
  makeDueDateRow({ id: 1007, risk: 'on_track', basis_date: '2026-12-16' }),
  makeDueDateRow({ id: 1008, risk: 'at_risk', basis_date: '2026-12-22', status: 'on_hold' }),
  makeDueDateRow({ id: 1009, risk: 'on_track', basis_date: '2027-01-15' }),
  makeDueDateRow({
    id: 990,
    risk: 'late',
    days_late: 18,
    basis_date: '2026-11-20',
    due_date: '2026-11-20',
    promise_date: '2026-11-20',
    is_overdue_carryover: true,
  }),
];

export function makeDueDatesResponse(
  rows: WorkOrderDueDateRow[] = fixtureRows,
  overrides: Partial<WorkOrderDueDatesResponse> = {}
): WorkOrderDueDatesResponse {
  return {
    today: FIXTURE_TODAY,
    start: '2026-11-29',
    end: '2027-01-02',
    basis: 'promise',
    truncated: false,
    counts: countRisks(rows),
    rows,
    ...overrides,
  };
}
