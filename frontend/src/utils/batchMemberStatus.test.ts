import {
  batchChildren,
  batchFloorStatusLabel,
  batchGroupLabel,
  batchMemberFloorStatus,
  batchMemberLabel,
  batchUnits,
} from './batchMemberStatus';
import type { WorkOrderBatchMemberStatus, WorkOrderBatchStatus } from '../types';

function member(overrides: Partial<WorkOrderBatchMemberStatus>): WorkOrderBatchMemberStatus {
  return {
    work_order_id: 1,
    work_order_number: 'WO-1',
    member_role: 'batch_child',
    release_group: 'BRAKE',
    status: 'draft',
    unit_number: null,
    operation_count: 4,
    operations_complete: 0,
    operation_progress_percent: 0,
    ...overrides,
  };
}

describe('batch member floor status', () => {
  it('maps stored status and helper counts without inventing progress', () => {
    expect(batchMemberFloorStatus(member({ status: 'draft' }))).toBe('not_started');
    expect(batchMemberFloorStatus(member({ status: 'released' }))).toBe('not_started');
    expect(batchMemberFloorStatus(member({ status: 'in_progress', operations_complete: 1 }))).toBe('in_progress');
    expect(batchMemberFloorStatus(member({ status: 'complete', operations_complete: 4 }))).toBe('complete');
    expect(batchMemberFloorStatus(member({ status: 'released', operation_count: 2, operations_complete: 2 }))).toBe(
      'complete'
    );
    expect(batchMemberFloorStatus(member({ status: 'cancelled', operation_count: 2, operations_complete: 2 }))).toBe(
      'cancelled'
    );
    expect(batchMemberFloorStatus(member({ status: 'cancelled', operations_complete: 1 }))).toBe('cancelled');
    expect(batchFloorStatusLabel('not_started')).toBe('Not started');
    expect(batchFloorStatusLabel('in_progress')).toBe('In progress');
    expect(batchFloorStatusLabel('complete')).toBe('Complete');
    expect(batchFloorStatusLabel('cancelled')).toBe('Cancelled');
  });

  it('labels groups and units', () => {
    expect(batchGroupLabel('BRAKE')).toBe('Brake');
    expect(batchGroupLabel('WELD-SUB')).toBe('Weld-sub');
    expect(batchMemberLabel(member({ release_group: 'ROLL' }))).toBe('Roll');
    expect(batchMemberLabel(member({ member_role: 'unit', release_group: null, unit_number: '3' }))).toBe('Unit 3');
  });

  it('splits children from units', () => {
    const batch: WorkOrderBatchStatus = {
      batch_id: 9,
      member_role: 'unit',
      release_group: null,
      members: [
        member({ work_order_id: 2, release_group: 'BRAKE' }),
        member({ work_order_id: 3, member_role: 'unit', release_group: null, unit_number: '1' }),
      ],
    };
    expect(batchChildren(batch).map(row => row.work_order_id)).toEqual([2]);
    expect(batchUnits(batch).map(row => row.work_order_id)).toEqual([3]);
  });
});
