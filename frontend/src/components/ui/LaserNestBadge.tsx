import React from 'react';

/**
 * Compact "Laser Nest" pill for a `laser_cutting` work order.
 *
 * The Work Orders list used to identify a nest package by the part-cell fallback
 * "Nest package" / "Laser sheet runs". Once an assembly is tagged, those strings
 * are replaced by the assembly part number and name, so the row needs its own
 * visible marker. Render this on every laser-cutting list row — linked or not —
 * and never on a production work order.
 */
export function LaserNestBadge({ className = '' }: { className?: string }) {
  return (
    <span
      data-testid="laser-nest-badge"
      className={`inline-flex shrink-0 items-center rounded-[3px] border border-fd-amber/45 bg-fd-amber/10 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-[0.08em] leading-none text-fd-amber ${className}`}
    >
      Laser Nest
    </span>
  );
}

export default LaserNestBadge;
