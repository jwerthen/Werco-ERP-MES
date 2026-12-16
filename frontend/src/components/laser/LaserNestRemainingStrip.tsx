import React, { useEffect, useId, useMemo, useRef, useState } from 'react';
import { ChevronDownIcon } from '@heroicons/react/24/outline';
import { summarizeLaserNests, type LaserNestEntry, type LaserNestRemainingSummary } from './laserNestRemaining';

/** The app's sticky top bar is `h-14` (Layout.tsx): the strip pins right under it. */
const PINNED_TOP_PX = 56;

export interface LaserNestRemainingStripProps {
  entries: readonly LaserNestEntry[];
  className?: string;
}

/** Hysteresis: once pinned, stay pinned until the strip's spot is this far below the top bar. */
const UNPIN_SLACK_PX = 24;

/**
 * "What's left to cut" for a laser work order.
 *
 * Two pieces, siblings on the page so only the small one pins:
 * - the TILE ROW (runs left, nests open, cutting now, on hold) is sticky under the
 *   app's `h-14` top bar. On a phone, once pinned it collapses to one line, with a
 *   tap-to-expand for the per-sheet rollup; from `lg` up the tile row stays.
 * - the per-sheet rollup ("Left by sheet") sits below it and scrolls away.
 * Nothing pins when nothing is left to cut.
 *
 * Pinned state is read from a zero-height sentinel just above the tiles, with
 * hysteresis, so the collapse near the bottom of a short page cannot flicker.
 * Nest rows use `scroll-mt-32` to land below whatever stays pinned.
 *
 * Pure display: every figure comes from `summarizeLaserNests`, the one helper the
 * nest list uses too.
 */
export function LaserNestRemainingStrip({ entries, className = '' }: LaserNestRemainingStripProps) {
  const summary = useMemo(() => summarizeLaserNests(entries), [entries]);
  const pinnable = summary.runsLeft > 0;
  const sentinelRef = useRef<HTMLDivElement>(null);
  const stuckRef = useRef(false);
  const [stuck, setStuck] = useState(false);
  const [sheetsOpen, setSheetsOpen] = useState(false);
  const sheetsId = useId();
  const headingId = useId();

  useEffect(() => {
    if (!pinnable) {
      stuckRef.current = false;
      setStuck(false);
      return undefined;
    }
    let frame = 0;
    const measure = () => {
      frame = 0;
      const sentinel = sentinelRef.current;
      if (!sentinel) return;
      const top = sentinel.getBoundingClientRect().top;
      const next = stuckRef.current ? top <= PINNED_TOP_PX + UNPIN_SLACK_PX : top <= PINNED_TOP_PX;
      if (next !== stuckRef.current) {
        stuckRef.current = next;
        setStuck(next);
      }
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
  }, [pinnable]);

  useEffect(() => {
    if (!stuck) setSheetsOpen(false);
  }, [stuck]);

  return (
    <>
      <div ref={sentinelRef} aria-hidden="true" data-testid="laser-nest-strip-sentinel" className="!mb-0 h-0" />
      <section
        aria-labelledby={headingId}
        data-testid="laser-nest-remaining-strip"
        data-stuck={stuck ? 'true' : 'false'}
        className={`!mb-0 rounded-t-sm border border-fd-line bg-fd-panel ${
          pinnable ? 'sticky top-14 z-20' : ''
        } ${stuck ? 'shadow-md' : ''} ${className}`}
      >
        <h2 id={headingId} className="sr-only">
          Laser nests left to cut
        </h2>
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

        {/* Tile row: always from lg up, and on a phone until it pins. */}
        <div
          className={`grid grid-cols-4 divide-x divide-fd-line ${stuck ? 'hidden lg:grid' : ''}`}
          data-testid="laser-nest-strip-tiles"
        >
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
      </section>

      {/* Per-sheet rollup: not pinned, scrolls away with the page. */}
      <div className="!mt-0 rounded-b-sm border border-t-0 border-fd-line bg-fd-panel px-3 py-2">
        <h3 className="mb-1 font-mono text-[10px] font-semibold uppercase tracking-[0.12em] text-fd-mute">
          Left by sheet
        </h3>
        <SheetList summary={summary} />
      </div>
    </>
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
