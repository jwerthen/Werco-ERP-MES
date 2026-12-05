/**
 * LearnedEstimateChip — marks an operation whose setup / run estimate Labor AI filled from
 * learned history (`estimate_source === 'learned'`). A person's edit flips the source to
 * `manual` on the server, and the chip disappears with it.
 *
 * The basis ("CNC 1234 · 304 SS · 0.25 (7 jobs)") rides the tooltip for sighted users and an
 * sr-only span for screen readers, so it is never hover-only.
 */
import React from 'react';
import type { WorkOrderOperation } from '../../types';

const JOBS_SUFFIX = /\((\d+)\s+jobs?\)\s*$/;

/** "Learned (7 jobs)" from the basis's trailing job count; "Learned" when it has none. */
export function learnedChipLabel(basis: string | null | undefined): string {
  const match = basis ? JOBS_SUFFIX.exec(basis) : null;
  if (!match) return 'Learned';
  const n = Number(match[1]);
  return `Learned (${n} ${n === 1 ? 'job' : 'jobs'})`;
}

export function LearnedEstimateChip({
  operation,
}: {
  operation: Pick<WorkOrderOperation, 'id' | 'estimate_source' | 'estimate_basis'>;
}) {
  if (operation.estimate_source !== 'learned') return null;
  const basis = operation.estimate_basis?.trim() || null;
  const title = basis ? `Estimate filled by Labor AI from ${basis}` : 'Estimate filled by Labor AI from learned times';
  return (
    <span
      className="ml-1 inline-flex items-center rounded-sm border border-fd-blue/50 bg-fd-blue/10 px-1.5 py-0.5 text-[11px] font-medium text-sky-200"
      title={title}
      data-testid={`op-learned-estimate-${operation.id}`}
    >
      {learnedChipLabel(basis)}
      <span className="sr-only">. {title}.</span>
    </span>
  );
}

export default LearnedEstimateChip;
