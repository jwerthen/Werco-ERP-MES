import React, { useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import api from '../../services/api';
import type {
  WorkOrderBatchMemberStatus,
  WorkOrderBatchStatus as WorkOrderBatchStatusPayload,
  WorkOrderBulkReleaseResponse,
} from '../../types';
import {
  batchFloorStatusLabel,
  batchMemberFloorStatus,
  batchMemberLabel,
} from '../../utils/batchMemberStatus';

interface WorkOrderBatchStatusProps {
  batch: WorkOrderBatchStatusPayload | null | undefined;
  currentWorkOrder?: {
    id: number;
    work_order_number: string;
    status: string;
    unit_number?: string | null;
    operation_count?: number;
    operations_complete?: number;
    operation_progress_percent?: number;
  } | null;
  canRelease?: boolean;
  onReleased?: () => void;
}

const STATUS_CLASS: Record<string, string> = {
  complete: 'border-fd-green/50 text-fd-green',
  in_progress: 'border-fd-amber/50 text-fd-amber',
  not_started: 'border-fd-line text-fd-mute',
  cancelled: 'border-fd-red/50 text-fd-red',
};

function memberSortKey(member: WorkOrderBatchMemberStatus): string {
  const role = member.member_role === 'batch_child' ? '0' : '1';
  return `${role}:${member.release_group || ''}:${member.unit_number || ''}:${member.work_order_id}`;
}

function currentMember(
  batch: WorkOrderBatchStatusPayload,
  workOrder: NonNullable<WorkOrderBatchStatusProps['currentWorkOrder']>
): WorkOrderBatchMemberStatus {
  return {
    work_order_id: workOrder.id,
    work_order_number: workOrder.work_order_number,
    member_role: batch.member_role,
    release_group: batch.release_group,
    status: workOrder.status,
    unit_number: workOrder.unit_number,
    operation_count: workOrder.operation_count ?? 0,
    operations_complete: workOrder.operations_complete ?? 0,
    operation_progress_percent: workOrder.operation_progress_percent ?? 0,
  };
}

/**
 * Batch summary on a batch-release work order. Shows the Batch ID, every child
 * and unit job, and lets a manager release the remaining drafts together.
 */
export default function WorkOrderBatchStatus({
  batch,
  currentWorkOrder,
  canRelease = false,
  onReleased,
}: WorkOrderBatchStatusProps) {
  const [releasing, setReleasing] = useState(false);
  const [confirmRelease, setConfirmRelease] = useState(false);
  const [releaseError, setReleaseError] = useState<string | null>(null);
  const [releaseFailures, setReleaseFailures] = useState<string[]>([]);
  const [releaseNote, setReleaseNote] = useState<string | null>(null);
  const currentWorkOrderIdRef = useRef(currentWorkOrder?.id ?? null);
  currentWorkOrderIdRef.current = currentWorkOrder?.id ?? null;

  const rows = useMemo(() => {
    if (!batch) return [];
    const members = [...(batch.members || [])];
    if (currentWorkOrder && !members.some(member => member.work_order_id === currentWorkOrder.id)) {
      members.push(currentMember(batch, currentWorkOrder));
    }
    return members.sort((left, right) => memberSortKey(left).localeCompare(memberSortKey(right)));
  }, [batch, currentWorkOrder]);

  if (!batch || rows.length === 0) return null;

  const children = rows.filter(member => member.member_role === 'batch_child');
  const units = rows.filter(member => member.member_role === 'unit');
  const draftIds = rows
    .filter(member => String(member.status || '').toLowerCase() === 'draft')
    .map(member => member.work_order_id);

  async function releaseDrafts() {
    if (!batch || !canRelease || draftIds.length === 0 || releasing) return;
    const batchId = batch.batch_id;
    const startedOnId = currentWorkOrder?.id ?? null;
    const numberById = new Map(rows.map((member) => [member.work_order_id, member.work_order_number]));
    setReleasing(true);
    setReleaseError(null);
    setReleaseFailures([]);
    setReleaseNote(null);
    try {
      const result: WorkOrderBulkReleaseResponse = await api.bulkReleaseWorkOrders(draftIds);
      const released = result?.released_count ?? 0;
      const failed = result?.error_count ?? 0;
      const failures = (result?.results || [])
        .filter((row) => row.status === 'error')
        .map((row) => {
          const label =
            row.work_order_number || numberById.get(row.work_order_id) || `Work order #${row.work_order_id}`;
          return `${label}: ${row.detail || 'Not released'}`;
        });
      if (failed > 0) {
        setReleaseError(
          `Released ${released} draft ${released === 1 ? 'job' : 'jobs'}. ${failed} could not be released.`
        );
        setReleaseFailures(failures);
      } else {
        setReleaseNote(`Released ${released} draft ${released === 1 ? 'job' : 'jobs'} in Batch #${batchId}.`);
      }
      setConfirmRelease(false);
      // The detail route stays mounted when the id changes. A late reload of the
      // job that started this release would replace the newly opened sibling.
      if (currentWorkOrderIdRef.current === startedOnId) {
        onReleased?.();
      }
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
      setReleaseError(typeof detail === 'string' ? detail : 'Could not release the draft jobs in this batch.');
    } finally {
      setReleasing(false);
    }
  }

  return (
    <section className="card mt-4 min-w-0" aria-labelledby="work-order-batch-status-heading">
      <div className="mb-3 flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 id="work-order-batch-status-heading" className="text-lg font-semibold text-white">
            Batch #{batch.batch_id}
          </h2>
          <p className="mt-1 text-sm text-fd-mute">
            {children.length} grouped {children.length === 1 ? 'child' : 'children'} and {units.length} unit{' '}
            {units.length === 1 ? 'job' : 'jobs'}. Review the drafts here, then release them together.
          </p>
        </div>
        {canRelease && draftIds.length > 0 && (
          <div className="flex flex-wrap gap-2">
            {confirmRelease ? (
              <>
                <button
                  type="button"
                  className="btn-primary btn-sm"
                  disabled={releasing}
                  onClick={() => void releaseDrafts()}
                >
                  {releasing ? 'Releasing...' : `Confirm release ${draftIds.length}`}
                </button>
                <button
                  type="button"
                  className="btn-secondary btn-sm"
                  disabled={releasing}
                  onClick={() => setConfirmRelease(false)}
                >
                  Cancel
                </button>
              </>
            ) : (
              <button type="button" className="btn-primary btn-sm" onClick={() => setConfirmRelease(true)}>
                Release all draft jobs
              </button>
            )}
          </div>
        )}
      </div>

      {releaseError && (
        <div className="mb-3 text-sm text-amber-300" role="alert">
          <p>{releaseError}</p>
          {releaseFailures.length > 0 && (
            <ul className="mt-1 list-disc pl-5">
              {releaseFailures.map((failure) => (
                <li key={failure}>{failure}</li>
              ))}
            </ul>
          )}
        </div>
      )}
      {releaseNote && (
        <p className="mb-3 text-sm text-emerald-200" role="status">
          {releaseNote}
        </p>
      )}

      <ul className="divide-y divide-fd-line">
        {rows.map(member => {
          const floor = batchMemberFloorStatus(member);
          const draft = String(member.status || '').toLowerCase() === 'draft';
          return (
            <li key={member.work_order_id} className="flex flex-wrap items-center justify-between gap-2 py-2">
              {releasing ? (
                <span className="font-medium text-fd-blue">
                  {batchMemberLabel(member)}
                  <span className="ml-2 font-mono text-sm text-fd-mute">{member.work_order_number}</span>
                  {currentWorkOrder?.id === member.work_order_id && (
                    <span className="ml-2 text-xs uppercase tracking-wide text-fd-mute">This job</span>
                  )}
                </span>
              ) : (
                <Link to={`/work-orders/${member.work_order_id}`} className="font-medium text-fd-blue hover:underline">
                  {batchMemberLabel(member)}
                  <span className="ml-2 font-mono text-sm text-fd-mute">{member.work_order_number}</span>
                  {currentWorkOrder?.id === member.work_order_id && (
                    <span className="ml-2 text-xs uppercase tracking-wide text-fd-mute">This job</span>
                  )}
                </Link>
              )}
              <span className="flex items-center gap-2">
                {draft && (
                  <span className="rounded border border-fd-line px-2 py-0.5 text-xs font-semibold uppercase tracking-wide text-fd-mute">
                    Draft
                  </span>
                )}
                <span
                  className={`rounded border px-2 py-0.5 text-xs font-semibold uppercase tracking-wide ${STATUS_CLASS[floor]}`}
                >
                  {batchFloorStatusLabel(floor)}
                </span>
              </span>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
