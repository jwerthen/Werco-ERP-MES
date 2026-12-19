import { WorkOrderSummary } from '../types';
import { WorkOrderBrowseParams } from '../types/workOrderBrowse';

export const NO_CUSTOMER_GROUP = 'No Customer';
export const NO_PO_GROUP = 'No PO';

export type WorkOrderListSort = NonNullable<WorkOrderBrowseParams['sort']>;
export type WorkOrderListDirection = NonNullable<WorkOrderBrowseParams['direction']>;

export interface WorkOrderPoGroup {
  key: string;
  label: string;
  orders: WorkOrderSummary[];
  earliestDue: string | null;
  statusCounts: Record<string, number>;
}

export interface WorkOrderCustomerGroup {
  key: string;
  label: string;
  poGroups: WorkOrderPoGroup[];
  workOrderCount: number;
  poCount: number;
  overdueCount: number;
  inProgressCount: number;
}

export function customerGroupKey(wo: Pick<WorkOrderSummary, 'customer_name'>): string {
  const name = wo.customer_name?.trim();
  return name ? name : NO_CUSTOMER_GROUP;
}

export function poGroupKey(wo: Pick<WorkOrderSummary, 'customer_po'>): string {
  const po = wo.customer_po?.trim();
  return po ? po : NO_PO_GROUP;
}

function compareText(a: string, b: string, direction: WorkOrderListDirection): number {
  const result = a.localeCompare(b, undefined, { numeric: true, sensitivity: 'base' });
  return direction === 'desc' ? -result : result;
}

function sortValue(wo: WorkOrderSummary, sort: WorkOrderListSort): string | number | null {
  switch (sort) {
    case 'part':
      return wo.part_number ?? null;
    case 'customer':
      return wo.customer_name ?? null;
    case 'due_date':
      return wo.due_date ?? null;
    case 'priority':
      return wo.priority;
    case 'status':
      return wo.status;
    case 'work_order_number':
    default:
      return wo.work_order_number;
  }
}

function compareNullable(
  a: string | number | null,
  b: string | number | null,
  direction: WorkOrderListDirection
): number {
  if (a == null && b == null) return 0;
  if (a == null) return 1;
  if (b == null) return -1;
  const result =
    typeof a === 'number' && typeof b === 'number'
      ? a - b
      : String(a).localeCompare(String(b), undefined, { numeric: true, sensitivity: 'base' });
  return direction === 'desc' ? -result : result;
}

function compareOrders(
  a: WorkOrderSummary,
  b: WorkOrderSummary,
  sort: WorkOrderListSort,
  direction: WorkOrderListDirection
): number {
  const primary = compareNullable(sortValue(a, sort), sortValue(b, sort), direction);
  if (primary !== 0) return primary;
  if (sort === 'priority') {
    const due = compareNullable(a.due_date ?? null, b.due_date ?? null, 'asc');
    if (due !== 0) return due;
  }
  return a.id - b.id;
}

function earliestDue(orders: WorkOrderSummary[]): string | null {
  const dates = orders.map(wo => wo.due_date).filter((value): value is string => Boolean(value));
  if (dates.length === 0) return null;
  return dates.slice().sort()[0];
}

function statusCounts(orders: WorkOrderSummary[]): Record<string, number> {
  const counts: Record<string, number> = {};
  for (const wo of orders) counts[wo.status] = (counts[wo.status] ?? 0) + 1;
  return counts;
}

function representative(
  orders: WorkOrderSummary[],
  sort: WorkOrderListSort,
  direction: WorkOrderListDirection
): WorkOrderSummary {
  return orders.slice().sort((a, b) => compareOrders(a, b, sort, direction))[0];
}

function compareNamedGroups(
  aKey: string,
  bKey: string,
  fallback: string,
  aOrders: WorkOrderSummary[],
  bOrders: WorkOrderSummary[],
  sort: WorkOrderListSort,
  direction: WorkOrderListDirection,
  nameSort: boolean
): number {
  if (aKey === fallback && bKey !== fallback) return 1;
  if (bKey === fallback && aKey !== fallback) return -1;
  if (nameSort) return compareText(aKey, bKey, direction);
  const bySort = compareOrders(
    representative(aOrders, sort, direction),
    representative(bOrders, sort, direction),
    sort,
    direction
  );
  if (bySort !== 0) return bySort;
  return compareText(aKey, bKey, 'asc');
}

/** Two-level Customer → PO grouping. Fallback groups stay last; rows keep the list sort. */
export function groupWorkOrdersByCustomerPo(
  orders: WorkOrderSummary[],
  sort: WorkOrderListSort = 'priority',
  direction: WorkOrderListDirection = 'asc',
  isOverdue: (wo: WorkOrderSummary) => boolean = () => false
): WorkOrderCustomerGroup[] {
  const byCustomer = new Map<string, WorkOrderSummary[]>();
  for (const wo of orders) {
    const key = customerGroupKey(wo);
    const bucket = byCustomer.get(key);
    if (bucket) bucket.push(wo);
    else byCustomer.set(key, [wo]);
  }

  const customers = Array.from(byCustomer.entries()).map(([key, customerOrders]) => {
    const byPo = new Map<string, WorkOrderSummary[]>();
    for (const wo of customerOrders) {
      const poKey = poGroupKey(wo);
      const bucket = byPo.get(poKey);
      if (bucket) bucket.push(wo);
      else byPo.set(poKey, [wo]);
    }
    const poGroups = Array.from(byPo.entries())
      .map(([poKey, poOrders]) => {
        const sorted = poOrders.slice().sort((a, b) => compareOrders(a, b, sort, direction));
        return {
          key: poKey,
          label: poKey,
          orders: sorted,
          earliestDue: earliestDue(sorted),
          statusCounts: statusCounts(sorted),
        };
      })
      .sort((a, b) =>
        compareNamedGroups(a.key, b.key, NO_PO_GROUP, a.orders, b.orders, sort, direction, true)
      );
    return {
      key,
      label: key,
      poGroups,
      workOrderCount: customerOrders.length,
      poCount: poGroups.filter(group => group.key !== NO_PO_GROUP).length,
      overdueCount: customerOrders.filter(isOverdue).length,
      inProgressCount: customerOrders.filter(wo => wo.status === 'in_progress').length,
    };
  });

  return customers.sort((a, b) =>
    compareNamedGroups(
      a.key,
      b.key,
      NO_CUSTOMER_GROUP,
      a.poGroups.flatMap(group => group.orders),
      b.poGroups.flatMap(group => group.orders),
      sort,
      direction,
      sort === 'customer'
    )
  );
}

export function formatStatusBreakdown(counts: Record<string, number>): string {
  return Object.entries(counts)
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([status, count]) => `${count} ${status.replace('_', ' ')}`)
    .join(' · ');
}
