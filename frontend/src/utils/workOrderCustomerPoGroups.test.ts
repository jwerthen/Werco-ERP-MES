import { WorkOrderSummary } from '../types';
import {
  NO_CUSTOMER_GROUP,
  NO_PO_GROUP,
  groupWorkOrdersByCustomerPo,
} from './workOrderCustomerPoGroups';

function wo(partial: Partial<WorkOrderSummary> & Pick<WorkOrderSummary, 'id' | 'work_order_number'>): WorkOrderSummary {
  return {
    version: 1,
    part_id: 1,
    work_order_type: 'production',
    status: 'released',
    priority: 3,
    quantity_ordered: 1,
    quantity_complete: 0,
    due_date: '2026-12-20',
    customer_name: 'Acme',
    customer_po: 'PO-1',
    ...partial,
  };
}

describe('groupWorkOrdersByCustomerPo', () => {
  const rows = [
    wo({ id: 1, work_order_number: 'WO-1', customer_name: 'Beta', customer_po: 'B-2', priority: 2 }),
    wo({ id: 2, work_order_number: 'WO-2', customer_name: 'Acme', customer_po: 'A-2', priority: 4 }),
    wo({ id: 3, work_order_number: 'WO-3', customer_name: 'Acme', customer_po: 'A-1', priority: 1 }),
    wo({ id: 4, work_order_number: 'WO-4', customer_name: 'Acme', customer_po: '  ', priority: 3 }),
    wo({ id: 5, work_order_number: 'WO-5', customer_name: undefined, customer_po: 'INT-1', priority: 1 }),
    wo({ id: 6, work_order_number: 'WO-6', customer_name: '', customer_po: null, priority: 5 }),
  ];

  it('nests PO groups under customers and parks fallback groups last', () => {
    const groups = groupWorkOrdersByCustomerPo(rows, 'customer', 'asc');
    expect(groups.map(group => group.key)).toEqual(['Acme', 'Beta', NO_CUSTOMER_GROUP]);
    expect(groups[0].poGroups.map(group => group.key)).toEqual(['A-1', 'A-2', NO_PO_GROUP]);
    expect(groups[0].poCount).toBe(2);
    expect(groups[0].workOrderCount).toBe(3);
    expect(groups[2].poGroups.map(group => group.key)).toEqual(['INT-1', NO_PO_GROUP]);
  });

  it('keeps named customers A–Z when the row sort is not customer name', () => {
    const groups = groupWorkOrdersByCustomerPo(rows, 'priority', 'asc');
    expect(groups.map(group => group.key)).toEqual(['Acme', 'Beta', NO_CUSTOMER_GROUP]);
    expect(groups[0].poGroups[0].orders.map(order => order.work_order_number)).toEqual(['WO-3']);
  });

  it('does not reorder customers when a descending row sort would reverse priority', () => {
    const groups = groupWorkOrdersByCustomerPo(
      [
        wo({ id: 20, work_order_number: 'WO-20', customer_name: 'Beta', customer_po: 'B-1', priority: 1 }),
        wo({ id: 21, work_order_number: 'WO-21', customer_name: 'Acme', customer_po: 'A-1', priority: 5 }),
      ],
      'priority',
      'desc'
    );
    expect(groups.map(group => group.key)).toEqual(['Acme', 'Beta']);
  });

  it('reverses customer names when sorting by customer descending, keeping No Customer last', () => {
    const groups = groupWorkOrdersByCustomerPo(rows, 'customer', 'desc');
    expect(groups.map(group => group.key)).toEqual(['Beta', 'Acme', NO_CUSTOMER_GROUP]);
  });

  it('keeps PO names ascending when the list sort is descending, with No PO last', () => {
    const groups = groupWorkOrdersByCustomerPo(rows, 'priority', 'desc');
    expect(groups[0].poGroups.map(group => group.key)).toEqual(['A-1', 'A-2', NO_PO_GROUP]);
  });

  it('keeps nonblank persisted customer and PO values as distinct group identities', () => {
    const groups = groupWorkOrdersByCustomerPo(
      [
        wo({ id: 10, work_order_number: 'WO-10', customer_name: 'Acme', customer_po: 'PO-1' }),
        wo({ id: 11, work_order_number: 'WO-11', customer_name: 'Acme', customer_po: 'PO-1 ' }),
        wo({ id: 12, work_order_number: 'WO-12', customer_name: 'Acme ', customer_po: 'PO-1' }),
        wo({ id: 13, work_order_number: 'WO-13', customer_name: '  ', customer_po: '   ' }),
      ],
      'customer',
      'asc'
    );
    expect(groups.map(group => group.key)).toEqual(['Acme', 'Acme ', NO_CUSTOMER_GROUP]);
    expect(groups[0].poGroups.map(group => group.key)).toEqual(['PO-1', 'PO-1 ']);
    expect(groups[0].poGroups[0].orders.map(order => order.customer_po)).toEqual(['PO-1']);
    expect(groups[0].poGroups[1].orders.map(order => order.customer_po)).toEqual(['PO-1 ']);
    expect(groups[2].poGroups.map(group => group.key)).toEqual([NO_PO_GROUP]);
  });
});
