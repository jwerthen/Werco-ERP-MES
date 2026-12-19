import type { WorkOrderBatchMemberStatus, WorkOrderBatchStatus } from '../types';

export type BatchFloorStatus = 'complete' | 'in_progress' | 'not_started' | 'cancelled';

const COMPLETE_STATUSES = new Set(['complete', 'closed']);
const STARTED_STATUSES = new Set(['in_progress', 'on_hold']);

/** Floor label from the stored work-order status and the progress helper counts. */
export function batchMemberFloorStatus(member: WorkOrderBatchMemberStatus): BatchFloorStatus {
  const status = String(member.status || '').toLowerCase();
  if (status === 'cancelled') return 'cancelled';
  if (COMPLETE_STATUSES.has(status)) return 'complete';
  if (member.operation_count > 0 && member.operations_complete >= member.operation_count) {
    return 'complete';
  }
  if (STARTED_STATUSES.has(status)) return 'in_progress';
  if ((member.operations_complete || 0) > 0 || (member.operation_progress_percent || 0) > 0) {
    return 'in_progress';
  }
  return 'not_started';
}

export function batchFloorStatusLabel(status: BatchFloorStatus): string {
  if (status === 'complete') return 'Complete';
  if (status === 'in_progress') return 'In progress';
  if (status === 'cancelled') return 'Cancelled';
  return 'Not started';
}

/** BRAKE → Brake, WELD-SUB → Weld-sub. */
export function batchGroupLabel(group: string | null | undefined): string {
  const raw = (group || '').trim();
  if (!raw) return 'Batch';
  return raw
    .toLowerCase()
    .split('-')
    .map((part, index) => (index === 0 ? part.charAt(0).toUpperCase() + part.slice(1) : part))
    .join('-');
}

export function batchMemberLabel(member: WorkOrderBatchMemberStatus): string {
  if (member.member_role === 'batch_child') {
    return batchGroupLabel(member.release_group);
  }
  const unit = (member.unit_number || '').trim();
  return unit ? `Unit ${unit}` : member.work_order_number;
}

export function batchChildren(batch: WorkOrderBatchStatus | null | undefined): WorkOrderBatchMemberStatus[] {
  return (batch?.members || []).filter(member => member.member_role === 'batch_child');
}

export function batchUnits(batch: WorkOrderBatchStatus | null | undefined): WorkOrderBatchMemberStatus[] {
  return (batch?.members || []).filter(member => member.member_role === 'unit');
}
