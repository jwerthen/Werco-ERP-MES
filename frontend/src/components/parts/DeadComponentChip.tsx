/**
 * The per-line "Deleted part" / "Inactive part" / "Part unavailable" chip and the BOM header
 * count banner (Unit Change Log PR 12b). Read-only: the server's release / activate 409 is the gate.
 */

import React from 'react';
import { ExclamationTriangleIcon } from '@heroicons/react/24/outline';
import type { BOMItemPart } from '../../types/engineering';
import { variantClass } from '../../utils/statusColors';
import {
  DEAD_COMPONENT_LABELS,
  DEAD_COMPONENT_TITLES,
  countDeadComponentLines,
  deadComponentBannerText,
  deadComponentReason,
} from '../../utils/deadComponent';

type LineWithPart = { component_part?: Pick<BOMItemPart, 'is_deleted' | 'is_active'> | null };

/** Renders nothing for a live line. */
export function DeadComponentChip({ line }: { line: LineWithPart }) {
  const reason = deadComponentReason(line);
  if (!reason) return null;
  const variant = reason === 'inactive' ? 'amber' : 'red';
  return (
    <span
      data-testid="dead-component-chip"
      data-reason={reason}
      title={DEAD_COMPONENT_TITLES[reason]}
      className={`inline-flex items-center whitespace-nowrap rounded-sm px-1.5 py-px text-[10px] font-semibold uppercase tracking-wide ${variantClass[variant]}`}
    >
      {DEAD_COMPONENT_LABELS[reason]}
    </span>
  );
}

/** The header count banner; renders nothing when every line is live. */
export function DeadComponentBanner({
  lines,
  isActive = false,
  className = '',
}: {
  lines: ReadonlyArray<LineWithPart> | null | undefined;
  /** An active BOM keeps building; the banner says so rather than implying it will be refused. */
  isActive?: boolean;
  className?: string;
}) {
  const count = countDeadComponentLines(lines);
  if (count === 0) return null;
  // Amber when every dead line is merely inactive (matching the per-line chip); red once any is
  // deleted or unavailable.
  const allInactive = (lines ?? []).every(line => {
    const reason = deadComponentReason(line);
    return reason === null || reason === 'inactive';
  });
  const tone = allInactive
    ? 'border-fd-amber/30 bg-fd-amber/10 text-amber-300'
    : 'border-fd-red/30 bg-fd-red/10 text-red-300';
  return (
    <div
      role="note"
      data-testid="dead-component-banner"
      data-tone={allInactive ? 'amber' : 'red'}
      className={`flex items-start gap-2 border px-2 py-1.5 text-xs ${tone} ${className}`}
    >
      <ExclamationTriangleIcon className="mt-px h-4 w-4 flex-shrink-0" aria-hidden="true" />
      <span>{deadComponentBannerText(count, { isActive })}</span>
    </div>
  );
}

export default DeadComponentChip;
