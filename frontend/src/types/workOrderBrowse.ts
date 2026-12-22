import { WorkOrderSummary } from './index';

export type WorkOrderTypeFilter = 'production' | 'laser_cutting';
export interface WorkOrderBrowseParams {
  skip?: number;
  limit?: number;
  status?: string;
  search?: string;
  customer?: string;
  hide_cots?: boolean;
  /** `late` = the daily late-jobs summary's rule: released, in progress or held, past `must_ship_by`, else `due_date`. */
  /** `held_or_blocked` = not finished, and on hold or carrying an unresolved blocker; each work order once. */
  scope?: 'overdue' | 'due_today' | 'late' | 'held_or_blocked';
  /** `laser_cutting` = nest packages; `production` = every other work order. */
  work_order_type?: WorkOrderTypeFilter;
  sort?: 'work_order_number' | 'part' | 'customer' | 'due_date' | 'priority' | 'status';
  direction?: 'asc' | 'desc';
  group?: 'none' | 'customer' | 'customer_po' | 'part' | 'status' | 'assembly';
  assembly_part_id?: number;
}
export interface WorkOrderBrowseResponse {
  items: WorkOrderSummary[];
  total: number;
  skip: number;
  limit: number;
  has_next: boolean;
  /** `on_hold`: rows under the same filters that are ON_HOLD (absent from an API older than the field). */
  stats: { overdue: number; in_progress: number; due_today: number; on_hold?: number };
  customers: string[];
  customers_truncated: boolean;
  group_totals: Record<string, number>;
  /**
   * Rows per work-order type under every OTHER filter (the type filter itself is
   * excluded), so each quick-filter chip can show its own count. Both types are
   * always present, zero-filled.
   */
  type_counts: Record<string, number>;
}
