import React from 'react';
import { Link } from 'react-router-dom';
import type { WorkOrderBatchStatus as WorkOrderBatchStatusPayload } from '../../types';
import {
  batchChildren,
  batchFloorStatusLabel,
  batchMemberFloorStatus,
  batchMemberLabel,
  batchUnits,
} from '../../utils/batchMemberStatus';

interface WorkOrderBatchStatusProps {
  batch: WorkOrderBatchStatusPayload | null | undefined;
}

const STATUS_CLASS: Record<string, string> = {
  complete: 'border-fd-green/50 text-fd-green',
  in_progress: 'border-fd-amber/50 text-fd-amber',
  not_started: 'border-fd-line text-fd-mute',
  cancelled: 'border-fd-red/50 text-fd-red',
};

/**
 * Live sibling status on a batch-release work order. A unit job lists Brake /
 * Roll / Weld-sub; a child job lists the unit jobs. Each row is a link. Status
 * comes from the member table — this panel does not invent progress.
 */
export default function WorkOrderBatchStatus({ batch }: WorkOrderBatchStatusProps) {
  if (!batch) return null;
  const rows = batch.member_role === 'unit' ? batchChildren(batch) : batchUnits(batch);
  if (rows.length === 0) return null;
  const heading = batch.member_role === 'unit' ? 'Batch jobs' : 'Units';

  return (
    <section className="card mt-4 min-w-0" aria-labelledby="work-order-batch-status-heading">
      <h2 id="work-order-batch-status-heading" className="text-lg font-semibold text-white mb-3">
        {heading}
      </h2>
      <ul className="divide-y divide-fd-line">
        {rows.map(member => {
          const floor = batchMemberFloorStatus(member);
          return (
            <li key={member.work_order_id} className="flex flex-wrap items-center justify-between gap-2 py-2">
              <Link to={`/work-orders/${member.work_order_id}`} className="font-medium text-fd-blue hover:underline">
                {batchMemberLabel(member)}
                <span className="ml-2 font-mono text-sm text-fd-mute">{member.work_order_number}</span>
              </Link>
              <span
                className={`rounded border px-2 py-0.5 text-xs font-semibold uppercase tracking-wide ${STATUS_CLASS[floor]}`}
              >
                {batchFloorStatusLabel(floor)}
              </span>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
