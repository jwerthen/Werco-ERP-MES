import React from 'react';
import { DocumentTextIcon, PaperClipIcon } from '@heroicons/react/24/outline';
import type { LaserNestInfo, WorkOrderOperation } from '../../types';
import LearnedEstimateChip from './LearnedEstimateChip';
import OperationHoursSource from './OperationHoursSource';

/**
 * The operation-group badge palette, shared by the work order detail page's
 * Operations table (desktop) and this card (below `lg`), so a group reads the same
 * color in both layouts.
 */
export const OPERATION_GROUP_COLORS: Record<string, string> = {
  LASER: 'bg-fd-red/15 text-fd-red',
  MACHINE: 'bg-fd-blue/15 text-fd-blue',
  BEND: 'bg-fd-amber/15 text-fd-amber',
  WELD: 'bg-amber-500/15 text-amber-300',
  FINISH: 'bg-fd-cyan/15 text-fd-cyan',
  ASSEMBLY: 'bg-fd-green/15 text-fd-green',
  INSPECT: 'bg-fd-blue/15 text-fd-blue',
};

export const operationGroupClass = (group: string): string =>
  OPERATION_GROUP_COLORS[group] || 'bg-slate-800 text-slate-100';

/**
 * "A36 · 0.25 · 120 x 60" -- the nest's sheet descriptors, missing ones skipped.
 * Values are shown verbatim: the server canonicalizes them on write
 * (`laser_nest_text.py`), and re-spelling them here would make the card disagree
 * with the Laser Nest Package card and the kiosk.
 */
export function laserNestSpecLine(nest: Pick<LaserNestInfo, 'material' | 'thickness' | 'sheet_size'>): string {
  return [nest.material, nest.thickness, nest.sheet_size]
    .filter((value): value is string => Boolean(value))
    .join(' · ');
}

/** "Test Operator A · Aug 11, 2026, 2:14 PM CDT", or the table's bare "-" when neither is known. */
const actorAndTime = (actor: string, at: string): string => [actor, at].filter(part => part !== '-').join(' · ') || '-';

export interface OperationCardAdminMeta {
  startedBy: string;
  startedAt: string;
  completedBy: string;
  completedAt: string;
}

export interface OperationCardProps {
  operation: WorkOrderOperation;
  /** "Op 10" / "Nest 3" -- the card has no "Op" column header to lean on. */
  label: string;
  /** The operation's run target (same figure as the table's Qty column). */
  target: number;
  /** True when the Laser Nest Package card is on the page: the nest chip links to it. */
  nestPanelShown: boolean;
  /** Shared status pill (same rule as the table's Status cell). */
  statusPill: React.ReactNode;
  /** Shared inspection sign-off control, or null when the operation has none. */
  inspection: React.ReactNode;
  /** Shared skipped / cancelled-nest / hold disclosures. */
  notices: React.ReactNode;
  /** Shared "n unaccounted" chip (carries the id the Complete button describes by). */
  unaccountedChip: React.ReactNode;
  estHours: string;
  /** Present only for the admin view (same audience as the table's four admin columns). */
  adminMeta: OperationCardAdminMeta | null;
  /** Shared action buttons -- the SAME set the table's Actions cell renders. */
  actions: React.ReactNode;
  /** The process-steps evidence panel while it is open for this operation. */
  stepsPanel: React.ReactNode;
}

/**
 * One operation as a card, for the work order detail page below the `lg`
 * breakpoint, where the Operations table cannot fit (phones, iPad portrait).
 *
 * Layout only. Every derived value and every action arrives from the page, computed
 * by the same code the table renders from, so the two layouts cannot drift apart in
 * what they offer -- the actions are server-gated and must mirror the server.
 */
export function OperationCard({
  operation: op,
  label,
  target,
  nestPanelShown,
  statusPill,
  inspection,
  notices,
  unaccountedChip,
  estHours,
  adminMeta,
  actions,
  stepsPanel,
}: OperationCardProps) {
  const titleId = `operation-card-title-${op.id}`;
  const nest = op.laser_nest;
  const complete = Number(op.quantity_complete || 0);
  const percent = target > 0 ? Math.min(100, Math.max(0, (complete / target) * 100)) : 0;

  let nestRow: React.ReactNode = null;
  if (nest) {
    const spec = laserNestSpecLine(nest);
    const chipBody = (
      <>
        <DocumentTextIcon className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
        {nest.cnc_number ? (
          <span className="truncate font-mono">CNC# {nest.cnc_number}</span>
        ) : (
          <span className="truncate">{nest.nest_name}</span>
        )}
        {nest.has_document && (
          <PaperClipIcon className="h-3 w-3 shrink-0 text-fd-blue" title="Reference PDF attached" />
        )}
      </>
    );
    const chipClass =
      'inline-flex h-6 min-w-0 max-w-full items-center gap-1 rounded-sm border border-fd-line bg-slate-900/50 px-1.5 text-[11px] font-medium text-fd-red';
    nestRow = (
      <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
        {spec && <span className="min-w-0 break-words text-xs text-slate-300">{spec}</span>}
        {nestPanelShown ? (
          // Same destination as the table's chip: the nest's full detail lives once,
          // in the Laser Nest Package card, by stable nest id.
          <a
            href={`#nest-${nest.id}`}
            className={`${chipClass} hover:border-fd-line-bright`}
            title="View nest detail in Laser Nest Package"
          >
            {chipBody}
          </a>
        ) : (
          <span className={chipClass}>{chipBody}</span>
        )}
      </div>
    );
  }

  return (
    <li
      id={`operation-${op.id}`}
      aria-labelledby={titleId}
      className="flex min-w-0 scroll-mt-20 flex-col rounded-sm border border-fd-line bg-fd-panel"
    >
      <div className="flex min-w-0 flex-1 flex-col gap-2 p-3">
        <div className="flex min-w-0 items-start justify-between gap-2">
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="font-mono text-xs font-semibold text-fd-mute">{label}</span>
              {op.operation_group && (
                <span
                  className={`inline-flex rounded-sm px-1.5 py-0.5 text-[11px] font-bold ${operationGroupClass(op.operation_group)}`}
                >
                  {op.operation_group}
                </span>
              )}
            </div>
            <h3 id={titleId} className="mt-1 break-words text-sm font-medium text-fd-ink">
              {op.name}
            </h3>
          </div>
          <div className="shrink-0">{statusPill}</div>
        </div>

        {/* A nest's server-built description repeats the CNC file, planned runs and
            sheet in one long string; the card shows the sheet spec and the chip
            instead, and progress below carries the runs. */}
        {nest
          ? nestRow
          : op.description && <p className="line-clamp-2 break-words text-xs text-slate-400">{op.description}</p>}

        {op.component_part_number && (
          <div className="min-w-0 text-xs">
            <span className="break-all font-medium text-blue-600">{op.component_part_number}</span>
            {op.component_part_name && (
              <span className="ml-1.5 break-words text-slate-400">{op.component_part_name}</span>
            )}
          </div>
        )}

        <div>
          <div className="text-sm tabular-nums">
            <span className="font-medium">{op.quantity_complete}</span>
            <span className="text-slate-400">
              /{target}
              {nest ? ' runs' : ''}
            </span>
          </div>
          <div className="mt-1 h-1 w-full overflow-hidden rounded-sm bg-slate-800" aria-hidden="true">
            <div
              className={`h-full ${percent >= 100 ? 'bg-fd-green' : 'bg-fd-blue'}`}
              style={{ width: `${percent}%` }}
            />
          </div>
          {unaccountedChip}
        </div>

        {inspection && <div>{inspection}</div>}
        {/* Hold and skip notices carry free text (a pasted URL, a joined drawing/NCR
            reference) that the shared renderer leaves unwrapped, because the table
            scrolls sideways. The card list does not, and html/body clip overflow-x, so
            an unbroken token would be cut off at the screen edge. `anywhere` (unlike
            Tailwind's break-words) also lowers min-content width, so the flex-item
            headline can shrink. `empty:hidden` keeps an operation with no notices from
            gaining an extra flex gap. Card-only: the table markup is unchanged. */}
        <div className="min-w-0 [overflow-wrap:anywhere] empty:hidden" data-testid={`op-card-notices-${op.id}`}>
          {notices}
        </div>

        <div className="text-xs text-fd-mute">
          <div className="flex flex-wrap items-center">
            <span>
              Est. <span className="tabular-nums text-slate-300">{estHours}</span> h
            </span>
            <LearnedEstimateChip operation={op} />
          </div>
          <OperationHoursSource operation={op} />
          {adminMeta && (
            <div className="mt-0.5 flex flex-wrap gap-x-3 gap-y-0.5">
              <span>Started: {actorAndTime(adminMeta.startedBy, adminMeta.startedAt)}</span>
              <span>Completed: {actorAndTime(adminMeta.completedBy, adminMeta.completedAt)}</span>
            </div>
          )}
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-x-1 border-t border-fd-line px-1.5 py-0.5">{actions}</div>

      {stepsPanel && <div className="border-t border-fd-line bg-slate-900/40">{stepsPanel}</div>}
    </li>
  );
}

export default OperationCard;
