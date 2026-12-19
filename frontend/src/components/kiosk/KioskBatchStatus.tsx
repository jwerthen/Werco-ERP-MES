import React from 'react';
import type { WorkOrderBatchStatus } from '../../types';
import {
  batchChildren,
  batchFloorStatusLabel,
  batchMemberFloorStatus,
  batchMemberLabel,
} from '../../utils/batchMemberStatus';

interface KioskBatchStatusProps {
  batch: WorkOrderBatchStatus | null | undefined;
}

/**
 * Child-job status under the unit badge on a unit traveler card.
 * A brake / roll / weld-sub card does not render the unit list in this slice.
 * Text only: the crew card is a button, so these rows are not links.
 */
export default function KioskBatchStatus({ batch }: KioskBatchStatusProps) {
  if (!batch || batch.member_role !== 'unit') return null;
  const children = batchChildren(batch);
  if (children.length === 0) return null;

  return (
    <ul aria-label="Batch job status" data-testid="kiosk-batch-status" className="mt-3 flex flex-wrap gap-2">
      {children.map(member => {
        const floor = batchMemberFloorStatus(member);
        return (
          <li
            key={member.work_order_id}
            className="rounded border border-fd-line bg-fd-sunken px-2 py-1 text-sm text-fd-body"
          >
            <span className="font-semibold text-fd-ink">{batchMemberLabel(member)}</span>
            <span className="text-fd-mute"> · {batchFloorStatusLabel(floor)}</span>
          </li>
        );
      })}
    </ul>
  );
}
