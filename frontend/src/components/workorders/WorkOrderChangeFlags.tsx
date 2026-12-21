import React, { useState } from 'react';
import { Link } from 'react-router-dom';
import { ExclamationTriangleIcon } from '@heroicons/react/24/outline';
import { Button } from '../ui';
import type { User } from '../../types';
import type { FloorChangeFlag } from '../../types/partChange';
import { canVerifyPartChange } from '../../utils/recordWriteAccess';
import { isOldRevisionFlag, oldRevisionFlagNote, oldRevisionJobTag } from '../../utils/partChangeLabels';
import { VerifyChangeOnWorkOrderDialog } from '../parts/changeLog/VerifyChangeOnWorkOrderDialog';

/** Union of flag lists, deduped by entry, in first-seen order. */
export function mergeChangeFlags(...lists: Array<FloorChangeFlag[] | null | undefined>): FloorChangeFlag[] {
  const seen = new Set<number>();
  const merged: FloorChangeFlag[] = [];
  for (const list of lists) {
    for (const flag of Array.isArray(list) ? list : []) {
      if (!flag || flag.entry_id == null || seen.has(flag.entry_id)) continue;
      seen.add(flag.entry_id);
      merged.push(flag);
    }
  }
  return merged;
}

interface WorkOrderChangeFlagsProps {
  workOrder: {
    id: number;
    work_order_number: string;
    unit_number?: string | null;
    part_id: number | null;
    status?: string | null;
    engineering_changes?: FloorChangeFlag[] | null;
  };
  user: User | null | undefined;
  /** After a verification (or a stale flag), so the page re-reads its flags. */
  onChanged: () => void;
}

/** Work-order statuses the verify verb refuses whatever the change (409): no unit was built. */
const UNBUILT_STATUSES = new Set(['draft', 'cancelled']);

/**
 * Why this work order cannot carry a verification, or null. Mirrors the server's
 * `unbuilt_work_order_detail` text, which still decides (the verb answers 409).
 */
export function verifyBlockedReason(workOrder: { work_order_number: string; status?: string | null }): string | null {
  const status = (workOrder.status ?? '').toLowerCase();
  if (!UNBUILT_STATUSES.has(status)) return null;
  if (status === 'draft') {
    return `Work order ${workOrder.work_order_number} is Draft, not on hold. Verify the change after the job is released.`;
  }
  return `Work order ${workOrder.work_order_number} is ${status}: a change is verified on a unit from a released job.`;
}

/**
 * The work-order page's "Changed — verify" panel (Unit Change Log PR 5b, D19): the unverified
 * engineering changes that apply to this unit, server-computed, label + title only.
 *
 * "Verify on this WO" opens the 4a verify dialog with this work order chosen. It shows for the
 * verify roles only (Supervisor / Quality / Admin / Manager, by role); the server still refuses the
 * author or an editor, a work order that does not qualify, and a badge-only sign-in.
 *
 * PR 13: a `needs_reconfirmation` flag (a change a revision bump carried) appears only on a job of
 * the OLD revision and says so — "(rev A job)" plus one line — because verifying it here records
 * that this job was built per the change without closing engineering's re-confirmation. A flag
 * with no `status` (an older API) reads as before.
 */
export function WorkOrderChangeFlags({ workOrder, user, onChanged }: WorkOrderChangeFlagsProps) {
  const [verifyEntryId, setVerifyEntryId] = useState<number | null>(null);
  const flags = mergeChangeFlags(workOrder.engineering_changes);
  if (flags.length === 0) return null;
  const blockedReason = verifyBlockedReason(workOrder);
  const canVerify = canVerifyPartChange(user) && blockedReason === null;
  const isDraft = (workOrder.status ?? '').toLowerCase() === 'draft';

  return (
    <section
      data-testid="wo-change-flags"
      aria-label={isDraft ? 'Engineering change on this draft' : 'Changed, verify on this unit'}
      className="border border-fd-cyan/40 bg-fd-cyan/5 px-3 py-2"
    >
      <p className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-[0.08em] text-fd-cyan">
        <ExclamationTriangleIcon className="h-4 w-4" aria-hidden="true" />
        {isDraft ? 'Engineering change on this draft' : 'Changed — verify'}
        <span className="font-normal normal-case tracking-normal text-slate-400">
          {flags.length === 1 ? '1 unverified change' : `${flags.length} unverified changes`} on this unit
        </span>
      </p>
      {isDraft && (
        <p data-testid="wo-change-draft-note" className="mt-1 text-xs text-slate-300">
          This job is still Draft. It is not a shop-floor hold. Release the job before verifying the change.
        </p>
      )}
      {blockedReason && canVerifyPartChange(user) && (
        <p data-testid="wo-change-verify-blocked" className="mt-1 text-xs text-slate-400">
          {blockedReason}
        </p>
      )}
      <ul className="mt-1.5 divide-y divide-fd-line">
        {flags.map(flag => {
          // The entry lives on its own part's log (the parent assembly for a component change).
          const entryPartId = flag.part_id ?? workOrder.part_id;
          return (
            <li key={flag.entry_id} className="flex flex-wrap items-center gap-x-3 gap-y-1 py-1.5 text-sm">
              {entryPartId != null ? (
                <Link
                  to={`/parts/${entryPartId}?tab=changes&entry=${flag.entry_id}`}
                  className="font-mono font-semibold tabular-nums text-fd-link hover:underline"
                >
                  {flag.label}
                </Link>
              ) : (
                <span className="font-mono font-semibold tabular-nums text-white">{flag.label}</span>
              )}
              <span className="min-w-0 flex-1 truncate text-slate-200">
                {flag.title || 'Untitled change'}
                {isOldRevisionFlag(flag) && (
                  <span className="ml-1.5 font-mono text-xs text-fd-amber">({oldRevisionJobTag(flag.revision)})</span>
                )}
              </span>
              {(flag.find_number || flag.component_part_number) && (
                <span className="font-mono text-xs text-slate-400">
                  {[
                    flag.find_number ? `Item ${flag.find_number}` : null,
                    flag.component_part_number ? `Component ${flag.component_part_number}` : null,
                  ]
                    .filter(Boolean)
                    .join(' · ')}
                </span>
              )}
              {canVerify && (
                <Button
                  size="sm"
                  variant="secondary"
                  aria-label={`Verify ${flag.label} on this work order`}
                  onClick={() => setVerifyEntryId(flag.entry_id)}
                >
                  Verify on this WO
                </Button>
              )}
              {isOldRevisionFlag(flag) && (
                <p data-testid="wo-change-old-revision" className="basis-full text-xs text-slate-400">
                  {oldRevisionFlagNote(flag.revision)}
                </p>
              )}
            </li>
          );
        })}
      </ul>
      <VerifyChangeOnWorkOrderDialog
        entryId={verifyEntryId}
        workOrder={{
          id: workOrder.id,
          work_order_number: workOrder.work_order_number,
          unit_number: workOrder.unit_number ?? null,
        }}
        user={user}
        onClose={() => setVerifyEntryId(null)}
        onDone={() => {
          setVerifyEntryId(null);
          onChanged();
        }}
      />
    </section>
  );
}

export default WorkOrderChangeFlags;
