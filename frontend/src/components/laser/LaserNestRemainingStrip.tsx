import React, { useEffect, useId, useMemo, useRef, useState } from 'react';
import { ChevronDownIcon } from '@heroicons/react/24/outline';
import { summarizeLaserNests, type LaserNestEntry, type LaserNestRemainingSummary } from './laserNestRemaining';

/** The app's sticky top bar is `h-14` (Layout.tsx): the strip pins right under it. */
const PINNED_TOP_PX = 56;

export interface LaserNestRemainingStripProps {
  entries: readonly LaserNestEntry[];
  className?: string;
}

/**
 * "What's left to cut" for a laser work order, pinned under the app's top bar.
 *
 * The page's sticky top bar is `h-14` (Layout.tsx), so the strip sticks at
 * `top-14`. On a phone, once it is stuck it collapses to a single line (runs
 * left, nests open, cutting, held) with a tap-to-expand for the per-sheet
 * rollup, so it does not eat the screen; from `lg` up the full strip stays.
 *
 * Pure display: every figure comes from `summarizeLaserNests`, the one helper the
 * nest list uses too.
 */
export function LaserNestRemainingStrip({ entries, className = '' }: LaserNestRemainingStripProps) {
  const summary = useMemo(() => summarizeLaserNests(entries), [entries]);
  const stripRef = useRef<HTMLElement>(null);
  const [stuck, setStuck] = useState(false);
  const [sheetsOpen, setSheetsOpen] = useState(false);
  const sheetsId = useId();

  useEffect(() => {
    // A sticky element is pinned when it sits at its sticky offset (the 56px top
    // bar) after the page has scrolled. Measured on scroll, one frame at a time.
    let frame = 0;
    const measure = () => {
      frame = 0;
      const el = stripRef.current;
      if (!el) return;
      setStuck(window.scrollY > 0 && el.getBoundingClientRect().top <= PINNED_TOP_PX + 0.5);
    };
    const schedule = () => {
      if (frame === 0) frame = window.requestAnimationFrame(measure);
    };
    measure();
    window.addEventListener('scroll', schedule, { passive: true });
    window.addEventListener('resize', schedule);
    return () => {
      if (frame !== 0) window.cancelAnimationFrame(frame);
      window.removeEventListener('scroll', schedule);
      window.removeEventListener('resize', schedule);
    };
  }, []);

  useEffect(() => {
    if (!stuck) setSheetsOpen(false);
  }, [stuck]);

  return (
    <section
      ref={stripRef}
      aria-label="Laser nests left to cut"
      data-testid="laser-nest-remaining-strip"
      data-stuck={stuck ? 'true' : 'false'}
      className={`sticky top-14 z-20 rounded-sm border border-fd-line bg-fd-panel ${stuck ? 'shadow-md' : ''} ${className}`}
    >
      {/* Phone, pinned: one slim line. */}
      <div className={stuck ? 'lg:hidden' : 'hidden'}>
        <button
          type="button"
          onClick={() => setSheetsOpen(open => !open)}
          aria-expanded={sheetsOpen}
          aria-controls={sheetsId}
          className="flex min-h-11 w-full items-center gap-2 px-3 text-left text-xs text-fd-body"
        >
          <span className="min-w-0 flex-1 truncate" data-testid="laser-nest-strip-line">
            {compactLine(summary)}
          </span>
          <span className="sr-only">{sheetsOpen ? 'Hide runs left by sheet' : 'Show runs left by sheet'}</span>
          <ChevronDownIcon
            aria-hidden="true"
            className={`h-4 w-4 flex-shrink-0 text-fd-mute transition-transform ${sheetsOpen ? 'rotate-180' : ''}`}
          />
        </button>
        {sheetsOpen && (
          <div id={sheetsId} className="max-h-[40vh] overflow-y-auto border-t border-fd-line px-3 py-2">
            <SheetList summary={summary} />
          </div>
        )}
      </div>

      {/* Full strip: always from lg up, and on a phone until it pins. */}
      <div className={stuck ? 'hidden lg:block' : ''} data-testid="laser-nest-strip-full">
        <div className="grid grid-cols-4 divide-x divide-fd-line border-b border-fd-line">
          <StatTile
            label="Runs left"
            value={summary.runsLeft}
            of={summary.runsPlanned}
            accent={summary.runsLeft > 0 ? 'text-fd-ink' : 'text-emerald-400'}
          />
          <StatTile label="Nests open" value={summary.nestsOpen} of={summary.nestsTotal} accent="text-fd-ink" />
          <StatTile
            label="Cutting now"
            value={summary.cutting}
            accent={summary.cutting > 0 ? 'text-fd-blue' : 'text-fd-mute'}
          />
          <StatTile
            label="On hold"
            value={summary.held}
            accent={summary.held > 0 ? 'text-amber-400' : 'text-fd-mute'}
          />
        </div>
        <div className="px-3 py-2">
          <h3 className="mb-1 font-mono text-[10px] font-semibold uppercase tracking-[0.12em] text-fd-mute">
            Left by sheet
          </h3>
          <SheetList summary={summary} />
        </div>
      </div>
    </section>
  );
}

function compactLine(summary: LaserNestRemainingSummary): string {
  return [
    `${summary.runsLeft} of ${summary.runsPlanned} runs left`,
    `${summary.nestsOpen} ${summary.nestsOpen === 1 ? 'nest' : 'nests'} open`,
    `${summary.cutting} cutting`,
    `${summary.held} held`,
  ].join(' · ');
}

function StatTile({ label, value, of, accent }: { label: string; value: number; of?: number; accent: string }) {
  return (
    <div className="min-w-0 px-1.5 py-1.5 sm:px-3">
      <div className="truncate font-mono text-[10px] uppercase tracking-normal text-fd-mute sm:tracking-[0.08em]">
        {label}
      </div>
      <div className="flex items-baseline gap-1 tabular-nums">
        <span className={`text-lg font-bold leading-tight sm:text-xl ${accent}`}>{value}</span>
        {of !== undefined && <span className="truncate text-[11px] text-fd-mute">/ {of}</span>}
      </div>
    </div>
  );
}

function SheetList({ summary }: { summary: LaserNestRemainingSummary }) {
  if (summary.bySheet.length === 0) {
    return <p className="text-xs text-fd-mute">Nothing left to cut.</p>;
  }
  return (
    <ul className="grid grid-cols-1 gap-x-4 gap-y-0.5 sm:grid-cols-2 xl:grid-cols-3" aria-label="Runs left by sheet">
      {summary.bySheet.map(group => (
        <li key={group.label} className="flex min-w-0 items-baseline gap-2 text-xs">
          <span className="min-w-0 flex-1 truncate text-fd-body" title={group.label}>
            {group.label}
          </span>
          <span className="flex-shrink-0 tabular-nums text-fd-ink">
            <span className="font-semibold">{group.runsLeft}</span> {group.runsLeft === 1 ? 'run' : 'runs'}
          </span>
          <span className="flex-shrink-0 tabular-nums text-fd-mute">
            {group.openNests} {group.openNests === 1 ? 'nest' : 'nests'}
          </span>
        </li>
      ))}
    </ul>
  );
}

export default LaserNestRemainingStrip;
