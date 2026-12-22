import React from 'react';
import type { NestUnit } from '../../utils/nestUnits';
import { formatNestUnits } from '../../utils/nestUnits';

/** Compact assembly / unit badge for a nest row. Renders nothing when empty. */
export function NestUnitChip({ units }: { units?: NestUnit[] | null }) {
  const display = formatNestUnits(units);
  if (!display) return null;
  return (
    <span
      className="inline-flex max-w-full items-center truncate rounded-sm border border-fd-line bg-fd-sunken px-1.5 py-0.5 text-[11px] font-medium text-fd-body"
      title={display.title}
      data-testid="nest-unit-chip"
    >
      {display.label}
    </span>
  );
}

export default NestUnitChip;
